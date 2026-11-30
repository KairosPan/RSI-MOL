"""Owner-only one-time mixed pool freeze. This program never reads Boltz scores."""
import argparse
from collections import Counter, defaultdict
import csv
import hashlib
import hmac
import io
import json
import math
import os
from pathlib import Path
import secrets
import tempfile

from rdkit import Chem, rdBase
from rdkit.Chem.MolStandardize import rdMolStandardize

HERE = Path(__file__).resolve().parent
SEALED = HERE.parents[2] / "sealed/bace1"
RUN = "20261129-v0001-mixed-r03"
R02 = SEALED / "20261129-v0001-stratified-r02/pools"
OLD_SHA = "018de14d3f09c07a128bfaaae80c0f02ffe47389d5568bcf3143a563b58d81d6"
PRIVATE = ["blind_id", "canonical_smiles", "inchikey"]


def sha(data):
    return hashlib.sha256(data).hexdigest()


def csv_bytes(rows, columns):
    out = io.StringIO(newline="")
    writer = csv.DictWriter(out, columns, extrasaction="ignore", lineterminator="\n")
    writer.writeheader()
    writer.writerows(rows)
    return out.getvalue().encode("utf-8")


def read_csv(path):
    with path.open(encoding="utf-8-sig", newline="") as f:
        return list(csv.DictReader(f))


def identity(smiles):
    mol = Chem.MolFromSmiles(smiles)
    if mol is None:
        raise ValueError("Cannot parse source structure")
    mol = rdMolStandardize.FragmentParent(rdMolStandardize.Cleanup(mol), skipStandardize=True)
    mol = rdMolStandardize.Uncharger().uncharge(mol)
    Chem.SanitizeMol(mol)
    Chem.AssignStereochemistry(mol, cleanIt=True, force=True)
    return mol, Chem.MolToInchiKey(mol)


def audit_sources(controls, prospects):
    if Counter(r["group"] for r in controls) != {"strong": 20, "weak": 20}:
        raise ValueError("Need 20 strong and 20 weak controls")
    if Counter(r["group"] for r in prospects) != {"near": 30, "hop": 30}:
        raise ValueError("Need 30 near neighbors and 30 scaffold hops")
    pairs = defaultdict(list)
    for row in controls:
        for col in ("pair_id", "series", "doi", "assay_id", "smiles"):
            if not row[col].strip():
                raise ValueError(f"Missing control evidence: {col}")
        nm = float(row["ic50_nm"])
        if not math.isfinite(nm) or nm <= 0 or (nm > 100 if row["group"] == "strong" else nm < 1000):
            raise ValueError("IC50 outside the control tier")
        pairs[row["pair_id"]].append(row)
    if len(pairs) != 20 or len({r["series"] for r in controls if r["group"] == "strong"}) < 5:
        raise ValueError("Control pairs or series are incomplete")
    for pair in pairs.values():
        if sorted(r["group"] for r in pair) != ["strong", "weak"]:
            raise ValueError("Paired control membership changed")
        if any(len({r[k] for r in pair}) != 1 for k in ("series", "doi", "assay_id")):
            if not all(r.get("pair_exception", "").strip() for r in pair):
                raise ValueError("Unexplained cross-series, paper or assay pairing")
    for row in prospects:
        for col in ("catalog_id", "catalog_url", "anchor", "pharmacophore", "chembl_check", "bindingdb_check"):
            if not row[col].strip():
                raise ValueError(f"Missing candidate evidence: {col}")


def build(old, controls, prospects, excluded, secret):
    audit_sources(controls, prospects)
    def token(domain, key):
        return hmac.digest(secret, (RUN + "|" + domain + "|" + key).encode("ascii"), "sha256").hex()

    rows, keys = [], set()
    old_ids = {r["blind_id"] for r in old}
    for source in [*old, *controls, *prospects]:
        carried = "group" not in source
        smiles = source["canonical_smiles"] if carried else source["smiles"]
        mol, key = identity(smiles)
        if key in keys or (not carried and key in excluded):
            raise ValueError(f"Duplicate or excluded identity {key}")
        if carried:
            if key != source["inchikey"]:
                raise ValueError("Frozen R02 identity differs")
        else:
            if any(s.specified == Chem.StereoSpecified.Unspecified for s in Chem.FindPotentialStereo(mol)):
                raise ValueError(f"Unspecified potential stereo in {key}")
            if source.get("inchikey") and source["inchikey"] != key:
                raise ValueError(f"Source normalization differs for {key}")
        canonical = Chem.MolToSmiles(mol, isomericSmiles=True)
        # Feed the same canonical serialization into the randomizer for every group.
        mol = Chem.MolFromSmiles(canonical)
        public, = Chem.MolToRandomSmilesVect(mol, 1, randomSeed=int(token("smiles", key)[:7], 16) or 1,
                                            isomericSmiles=True)
        if Chem.MolToInchiKey(Chem.MolFromSmiles(public)) != key:
            raise ValueError("SMILES round trip failed")
        scaffold = Chem.MolToSmiles(Chem.MurckoDecompose(mol), isomericSmiles=False)
        rows.append({**source, "group": "background" if carried else source["group"],
                     "old_id": source["blind_id"] if carried else "",
                     "blind_id": "B" + token("id", key)[:16], "inchikey": key,
                     "canonical_smiles": smiles if carried else canonical,
                     "smiles": public, "scaffold": scaffold})
        keys.add(key)
    ids = {r["blind_id"] for r in rows}
    if len(old_ids) != 500 or len(ids) != 600 or ids & old_ids:
        raise ValueError("The mixed roster or its blinding failed")
    rows.sort(key=lambda r: token("order", r["inchikey"]))
    return rows, sorted(rows, key=lambda r: token("public", r["inchikey"]))


def freeze(args):
    if rdBase.rdkitVersion != "2025.03.6":
        raise ValueError("Use the R02 structure-preparation RDKit version 2025.03.6")
    if sha((R02 / "formal.csv").read_bytes()) != OLD_SHA:
        raise ValueError("Wrong R02 formal pool")
    source = {"controls.csv": args.controls, "candidate-sources.csv": args.prospects}
    exclude_files = [args.references, SEALED / "calibration/panel.csv", SEALED / "formal/formal.csv",
                     SEALED / "pilot_01/pilot_batch_01.csv", R02 / "pilot.csv"]
    excluded = set()
    for file in exclude_files:
        for r in read_csv(file):
            excluded.add(identity(r.get("canonical_smiles") or r["smiles"])[1])
    output = SEALED / RUN / "pools"
    output.parent.mkdir(exist_ok=True, mode=0o700)
    if output.exists():
        raise FileExistsError("R03 pool already frozen")
    secret = secrets.token_bytes(32)
    files = {n: p.read_bytes() for n, p in source.items()}
    sources = {n: list(csv.DictReader(io.StringIO(b.decode("utf-8-sig"), newline=""))) for n, b in files.items()}
    rows, public = build(read_csv(R02 / "formal.csv"), sources["controls.csv"],
                         sources["candidate-sources.csv"], excluded, secret)
    for path in args.source_evidence:
        name = "evidence-" + path.name
        if name in files:
            raise ValueError("Duplicate evidence file name")
        files[name] = path.read_bytes()
    files.update({"blind-seed.hex": (secret.hex() + "\n").encode(),
                  "formal.csv": csv_bytes(rows, PRIVATE),
                  "new.csv": csv_bytes([r for r in rows if r["group"] != "background"], PRIVATE),
                  "mapping.csv": csv_bytes(rows, ["blind_id", "inchikey", "old_id", "group", "pair_id", "series",
                                                  "scaffold", "catalog_id"]),
                  "candidates.csv": csv_bytes(public, ["blind_id", "smiles"])})
    hashes = {n: sha(v) for n, v in files.items()}
    manifest = {"round": "r03", "run_id": RUN, "counts": dict(Counter(r["group"] for r in rows)),
                "formal_n": 600, "query_budget": 100, "initial_arms": ["rsi"], "rdkit": rdBase.rdkitVersion,
                "r02_formal_sha256": OLD_SHA, "file_sha256": hashes, "new_sha256": hashes["new.csv"],
                "formal_sha256": hashes["formal.csv"], "public_sha256": hashes["candidates.csv"],
                "protocol_sha256": sha((HERE / "protocol.md").read_bytes()),
                "task_sha256": sha((HERE / "task.md").read_bytes()), "builder_sha256": sha(Path(__file__).read_bytes()),
                "exclusion_sha256": {str(p): sha(p.read_bytes()) for p in exclude_files}}
    files["manifest.json"] = (json.dumps(manifest, sort_keys=True, indent=2) + "\n").encode()
    with tempfile.TemporaryDirectory(dir=output.parent) as tmp:
        stage = Path(tmp) / "pools"
        stage.mkdir(mode=0o700)
        for name, data in files.items():
            (stage / name).write_bytes(data)
        os.rename(stage, output)
    print(sha(files["manifest.json"]))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--controls", required=True, type=Path)
    parser.add_argument("--prospects", required=True, type=Path)
    parser.add_argument("--source-evidence", action="append", type=Path, default=[])
    parser.add_argument("--references", type=Path, default=Path(
        "C:/RSI/workspace/boltz2-p2-bace1/evaluator/source/bace1_reference_freeze.csv"))
    freeze(parser.parse_args())
