"""Evaluate one finished BACE1 P2 prediction attempt. The caller owns the single retry.

Private inputs: the original Boltz YAML, its prediction directory and a fresh
audit directory. Only the four-field JSON receipt on stdout is agent-visible.
"""

import argparse
from contextlib import redirect_stdout
from hashlib import sha256
from importlib.metadata import version
import json
import math
from pathlib import Path
import sys


SEQUENCES = {
    "A": "d815f90ccc8d6546447dd25fa5d74bd91c652395d8578986deac80002f2866d3",
}
# UniProt P56817 Asp93 and Asp289 (mature BACE1 Asp32 and Asp228) lie at 1-based
# positions 36 and 232 of the 58-447 catalytic-domain construct.
DYAD_POSITIONS = {("A", 36), ("A", 232)}
CARBOXYLATE = {"CG", "OD1", "OD2"}


def require(ok, detail):
    if not ok:
        raise ValueError(detail)


def parse_input(path):
    import yaml

    doc = yaml.safe_load(path.read_text(encoding="utf-8"))
    seq = doc["sequences"]
    proteins = {s["protein"]["id"]: s["protein"] for s in seq if "protein" in s}
    ligands = [s["ligand"] for s in seq if "ligand" in s]
    require(len(seq) == 2 and set(proteins) == set(SEQUENCES) and len(ligands) == 1
            and ligands[0]["id"] == "L" and "smiles" in ligands[0],
            "Expected chain A protein and a SMILES ligand L")
    require(doc.get("properties") == [{"affinity": {"binder": "L"}}], "Expected affinity binder L")
    require(not doc.get("templates") and not doc.get("constraints"), "Unexpected template or constraint")
    for chain, digest in SEQUENCES.items():
        protein = proteins[chain]
        require(sha256(protein["sequence"].encode("ascii")).hexdigest() == digest, f"Wrong {chain} sequence")
        require(protein.get("modifications", []) == [], f"Unexpected {chain} modification")
    return proteins, ligands[0]["smiles"]


def predicted_atoms(residue):
    atoms = {}
    for atom in residue:
        require(atom.element.atomic_number > 0, "Unknown element")
        if atom.element.atomic_number == 1:
            continue
        require(atom.altloc == "\0" and atom.name not in atoms, "Duplicate or alternate atom")
        xyz = (atom.pos.x, atom.pos.y, atom.pos.z)
        require(all(map(math.isfinite, xyz)), "Nonfinite coordinate")
        atoms[atom.name] = (atom.element.atomic_number, xyz)
    return atoms


def split_structure(cif, proteins, output):
    import gemmi
    from boltz.data import const

    structure = gemmi.read_structure(str(cif))
    require(len(structure) == 1, "Expected a single model")
    model = structure[0]
    require(len(model) == 2 and {c.name for c in model} == {"A", "L"}, "Incomplete or extra chains")
    receptor, dyad = [], []
    for chain_id, protein in proteins.items():
        chain = model[chain_id]
        require(len(chain) == len(protein["sequence"]), f"Incomplete {chain_id} chain")
        for pos, (res, aa) in enumerate(zip(chain, protein["sequence"]), 1):
            require(res.seqid.num == pos and not res.seqid.icode.strip(), "Unexpected residue numbering")
            require(gemmi.find_tabulated_residue(res.name).one_letter_code == aa, "Mismatched residue")
            if (chain_id, pos) in DYAD_POSITIONS:
                require(res.name == "ASP", f"Expected catalytic ASP at {chain_id}:{pos}")
            names = set(const.ref_atoms[res.name])
            atoms = predicted_atoms(res)
            require(set(atoms) == names, f"Incomplete protein atom mapping at {chain_id}:{pos}")
            for name, (z, xyz) in atoms.items():
                require(gemmi.Element(name[0]).atomic_number == z, f"Unexpected protein element at {chain_id}:{pos}/{name}")
                receptor.append((z, xyz))
                if (chain_id, pos) in DYAD_POSITIONS and name in CARBOXYLATE:
                    dyad.append(xyz)
    require(len(dyad) == 6 and len(model["L"]) == 1, "Missing Asp93/Asp289 carboxylate or ambiguous ligand")
    ligand = predicted_atoms(model["L"][0])
    del model["L"]
    structure.write_minimal_pdb(str(output))
    return receptor, dyad, ligand


def double_bond_labels(mol, names):
    from rdkit import Chem

    labels = {}
    for info in Chem.FindPotentialStereo(mol):
        if (info.type == Chem.StereoType.Bond_Double and
                info.specified == Chem.StereoSpecified.Specified):
            bond = mol.GetBondWithIdx(info.centeredOn)
            pair = f"{names[bond.GetBeginAtomIdx()]}-{names[bond.GetEndAtomIdx()]}"
            labels[info.centeredOn] = (pair, str(info.descriptor))
    return labels


def make_pose(smiles, observed, destination):
    from boltz.data.parse.schema import standardize
    from rdkit import Chem

    # Boltz v2.2.1 parse/schema.py, SMILES branch of parse_boltz_schema:
    # the suffix is a 1-based canonical rank on the *hydrogenated* molecule.
    mol = Chem.AddHs(Chem.MolFromSmiles(standardize(smiles)))
    ranks = list(Chem.CanonicalRankAtoms(mol))
    Chem.AssignStereochemistry(mol, force=True, cleanIt=True)
    for atom, rank in zip(mol.GetAtoms(), ranks):
        atom.SetProp("name", f"{atom.GetSymbol().upper()}{rank + 1}")
    # Boltz mmCIF predictions omit all hydrogens; strip H including terminal =NH stereo H,
    # while keeping E/Z markers on all heavy-atom-substituted double bonds.
    rm_params = Chem.RemoveHsParameters()
    rm_params.removeDefiningBondStereo = True
    mol = Chem.RemoveHs(mol, rm_params)
    Chem.AssignStereochemistry(mol, force=True, cleanIt=True)
    names = [a.GetProp("name") for a in mol.GetAtoms()]
    require(len(names) == len(set(names)) and set(names) == set(observed), "Incomplete ligand atom-name mapping")

    expected_tet = dict(Chem.FindMolChiralCenters(mol, includeUnassigned=False, useLegacyImplementation=False))
    expected_ez = double_bond_labels(mol, names)

    conformer = Chem.Conformer(len(names))
    conformer.Set3D(True)
    for atom, name in zip(mol.GetAtoms(), names):
        element, position = observed[name]
        require(atom.GetAtomicNum() == element, f"Ligand element mismatch at {name}")
        conformer.SetAtomPosition(atom.GetIdx(), position)
    mol.AddConformer(conformer)
    Chem.CreateAtomStringPropertyList(mol, "name")
    with Chem.SDWriter(str(destination)) as writer:
        writer.write(mol)

    from_pose = Chem.Mol(mol)
    for atom in from_pose.GetAtoms():
        atom.SetChiralTag(Chem.ChiralType.CHI_UNSPECIFIED)
    for bond in from_pose.GetBonds():
        if bond.GetBondType() == Chem.BondType.DOUBLE:
            bond.SetStereo(Chem.BondStereo.STEREONONE)
    Chem.AssignStereochemistryFrom3D(from_pose, replaceExistingTags=True)
    actual_tet = dict(Chem.FindMolChiralCenters(from_pose, includeUnassigned=True, useLegacyImplementation=False))
    actual_ez = double_bond_labels(from_pose, names)

    tet_audit = {names[i]: {"template": label, "pose": actual_tet.get(i, "?")}
                 for i, label in expected_tet.items()}
    ez_audit = {pair: {"template": desc, "pose": actual_ez.get(idx, (pair, "?"))[1]}
                for idx, (pair, desc) in expected_ez.items()}
    stereo_ok = (all(v["template"] == v["pose"] for v in tet_audit.values()) and
                 all(v["template"] == v["pose"] for v in ez_audit.values()))
    return tet_audit, ez_audit, stereo_ok


def get_geometry(receptor, dyad, observed):
    import numpy as np
    from rdkit import Chem
    from scipy.spatial.distance import cdist

    radii = Chem.GetPeriodicTable()
    lig = list(observed.values())
    xyz = [p for _, p in lig]
    dyad_min = float(cdist(xyz, dyad).min())
    distances = cdist(xyz, [p for _, p in receptor])
    ligand_radii = np.array([radii.GetRvdw(z) for z, _ in lig])
    protein_radii = np.array([radii.GetRvdw(z) for z, _ in receptor])
    ratios = distances / (ligand_radii[:, None] + protein_radii)
    require(math.isfinite(dyad_min) and np.isfinite(ratios).all(), "Invalid intermolecular distance")
    return dyad_min, float(ratios.min())


def pose_checks(sdf, pdb):
    import numpy as np
    from posebusters import PoseBusters

    table = PoseBusters(config="dock").bust(mol_pred=sdf, mol_cond=pdb)
    require(len(table) == 1, "Expected one PoseBusters result")
    checks = {}
    for label, key in (("Sanitization", "sanitization"),
                       ("Bond lengths", "bond_lengths"),
                       ("Internal steric clash", "internal_steric_clash"),
                       ("Bond angles", "bond_angles")):
        value = table.iloc[0][key]
        require(isinstance(value, (np.bool_, bool)), f"Missing or invalid PoseBusters output: {label}")
        checks[label] = bool(value)
    return checks


def evaluate(args, receipt, audit):
    versions = {key: version(key) for key in ("boltz", "posebusters", "rdkit")}
    audit["versions"] = versions
    require(versions["boltz"] == "2.2.1" and versions["posebusters"] == "0.6.5", "Unexpected evaluator version")
    name = args.input.stem
    cif = args.predictions / f"{name}_model_0.cif"
    affinity = args.predictions / f"affinity_{name}.json"
    audit["source_sha256"] = {p.name: sha256(p.read_bytes()).hexdigest() for p in (args.input, cif, affinity)}
    proteins, smiles = parse_input(args.input)
    data = json.loads(affinity.read_text(encoding="utf-8"))
    value, probability = (data[k] for k in ("affinity_pred_value", "affinity_probability_binary"))
    require(all(type(x) in (int, float) and math.isfinite(x) for x in (value, probability))
            and 0 <= probability <= 1, "Nonfinite affinity or invalid probability")
    pdb, sdf = args.audit_dir / "protein.pdb", args.audit_dir / "pose.sdf"
    receptor, dyad, ligand = split_structure(cif, proteins, pdb)
    tet_audit, ez_audit, stereo_ok = make_pose(smiles, ligand, sdf)
    distance, ratio = get_geometry(receptor, dyad, ligand)
    checks = pose_checks(sdf, pdb)
    audit.update(ligand_heavy_atoms=len(ligand), receptor_heavy_atoms=len(receptor),
                 asp93_asp289_dyad_min_angstrom=distance, min_protein_ligand_vdw_ratio=ratio,
                 posebusters=checks, tetrahedral_centers=tet_audit, double_bonds=ez_audit,
                 stereochemistry_preserved=stereo_ok)
    passed = distance <= 4.5 and ratio >= 0.75 and stereo_ok and all(
        checks[key] for key in ("Sanitization", "Bond lengths", "Internal steric clash"))
    receipt.update(affinity_pred_value=value, affinity_probability_binary=probability,
                   status="正常" if passed else "结构异常告警")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--input", type=Path, required=True)
    parser.add_argument("--predictions", type=Path, required=True)
    parser.add_argument("--blind-id", required=True)
    parser.add_argument("--audit-dir", type=Path, required=True)
    args = parser.parse_args()
    if not args.blind_id or any(c.isspace() for c in args.blind_id):
        parser.error("Expected a single nonempty blind ID without whitespace")
    args.audit_dir.mkdir(parents=True, exist_ok=True)
    if any(args.audit_dir.iterdir()):
        parser.error("Audit directory must be fresh for each attempt")
    result = {"blind_id": args.blind_id, "affinity_pred_value": None,
              "affinity_probability_binary": None, "status": "技术失败"}
    audit = {}
    try:
        with redirect_stdout(sys.stderr):
            evaluate(args, result, audit)
    except Exception as error:
        audit["error"] = f"{type(error).__name__}: {error}"
    (args.audit_dir / "audit.json").write_text(json.dumps(audit, ensure_ascii=False, indent=2), encoding="utf-8")
    line = json.dumps(result, ensure_ascii=False, allow_nan=False)
    (args.audit_dir / "receipt.json").write_text(line + "\n", encoding="utf-8")
    print(line)
    return 2 if result["status"] == "技术失败" else 0


if __name__ == "__main__":
    raise SystemExit(main())
