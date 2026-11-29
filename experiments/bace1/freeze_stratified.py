"""Owner-only freeze of the preregistered second-round stratified BACE1 pools."""

import argparse
import csv
import io
import json
import os
from pathlib import Path
import subprocess
import tempfile

import freeze_pool as original


RUN_ID = "20261129-v0001-stratified-r02"
DRAW_DOMAIN = "bace1-r02-20261129|draw|"
FRAME_N = 5609
OLD_N = 600
PANEL_SHA = "215f99f5604eaeb80678e08b8c0135c764c6641e7ac2552acce7c13f00ab8d01"
PREREG_COMMIT = "7eab613d6459037158219be1befe7e110b75baa9"
PREREG_SHA = "6a6f7ac7eef7796b38f43ea077cf5c1f7498efc6bfd1fd65def8ade281a2357e"
MAP_FIELDS = ("blind_id", "inchikey", "source_record", "reference_key", "maximum_tanimoto", "stratum")


def stratify(eligible, calibration_keys):
    keys = [row["inchikey"] for row in eligible]
    if len(set(keys)) != len(keys):
        raise ValueError("Duplicate structure in eligible frame")
    legacy_keys = set(keys[:OLD_N])
    remaining = [r for r in eligible[OLD_N:] if r["inchikey"] not in calibration_keys]
    remaining.sort(key=lambda r: (-r["maximum_tanimoto"], r["inchikey"]))
    cutoff = len(remaining) // 10
    groups = {"focused": remaining[:cutoff], "background": remaining[cutoff:]}
    stages = {"pilot": [], "formal": []}
    counts = {}
    for name, group in groups.items():
        if len(group) < 300:
            raise ValueError(f"Too few eligible molecules for stratum {name}")
        ordered = sorted(group, key=lambda r: (original.sha((DRAW_DOMAIN + r["inchikey"]).encode("utf-8")),
                                              r["inchikey"]))
        for stage, selection in (("pilot", ordered[:50]), ("formal", ordered[50:300])):
            stages[stage].extend({**r, "stratum": name} for r in selection)
        counts[name] = {"eligible": len(group), "pilot": 50, "formal": 250}
    selected = {r["inchikey"] for stage in stages.values() for r in stage}
    if len(selected) != 600 or selected & (legacy_keys | calibration_keys):
        raise ValueError("New roster is not unique or overlaps an exclusion")
    return stages, {
        "remaining_eligible_n": len(remaining), "excluded_legacy_n": len(legacy_keys),
        "excluded_calibration_n": len(calibration_keys),
        "additional_calibration_exclusions": len(eligible) - OLD_N - len(remaining),
        "selected_legacy_overlap": len(selected & legacy_keys),
        "selected_calibration_overlap": len(selected & calibration_keys), "strata": counts,
    }


def calibration_identities(panel):
    from rdkit import Chem
    from rdkit.Chem.MolStandardize import rdMolStandardize

    # Match the checksum-locked archived sampler's normalize() exactly.
    uncharger = rdMolStandardize.Uncharger()
    keys = set()
    for row in panel:
        mol = Chem.MolFromSmiles(row["smiles"])
        if mol is None or Chem.MolToInchiKey(mol) != row["inchikey"]:
            raise ValueError("Calibration panel input identity changed")
        mol = rdMolStandardize.FragmentParent(rdMolStandardize.Cleanup(mol), skipStandardize=True)
        mol = uncharger.uncharge(mol)
        Chem.SanitizeMol(mol)
        Chem.AssignStereochemistry(mol, cleanIt=True, force=True)
        keys.add(Chem.MolToInchiKey(mol))
    if len(panel) != 13 or len(keys) != 13:
        raise ValueError("Expected 13 distinct normalized calibration exclusions")
    return keys


def blind(stages, secret):
    from rdkit import Chem

    def token(domain, key):
        return original.sha(secret + b"|" + ("bace1-r02|" + domain + "|" + key).encode("ascii"))

    identifiers = set()
    public = []
    for stage, rows in stages.items():
        prefix = "P" if stage == "pilot" else "B"
        rows.sort(key=lambda r: token(stage + "-order", r["inchikey"]))
        for row in rows:
            key = row["inchikey"]
            bid = prefix + token(stage + "-id", key)[:16]
            if bid in identifiers:
                raise ValueError("Blind ID collision")
            identifiers.add(bid)
            row["blind_id"] = bid
            if stage == "formal":
                mol = Chem.MolFromSmiles(row["canonical_smiles"])
                seed = int(token("public-smiles", key)[:7], 16) or 1
                smiles, = Chem.MolToRandomSmilesVect(mol, 1, randomSeed=seed, isomericSmiles=True)
                if Chem.MolToInchiKey(Chem.MolFromSmiles(smiles)) != key:
                    raise ValueError("Public ligand identity round trip failed")
                public.append({"blind_id": bid, "smiles": smiles})
    return sorted(public, key=lambda r: token("public-order", r["blind_id"]))


def chemistry(request):
    draw = original.archived_draw(request["sampler"])
    draw.PILOT_SIZE = FRAME_N
    screen = draw.chemistry(request["inputs"])
    eligible = screen.pop("pilot")
    keys = sorted(r["inchikey"] for r in eligible)
    if (len(eligible) != FRAME_N or screen["reference_unique_structures"] != 14
            or screen["eligible_keys_sha256"] != original.ELIGIBLE_SHA
            or original.sha("\n".join(keys).encode("ascii")) != original.ELIGIBLE_SHA
            or original.sha(original.encode_csv(original.PRIVATE_FIELDS, eligible[:100])) !=
            original.FROZEN["evaluator/pilot_01/pilot_batch_01.csv"]):
        raise ValueError("Archived chemistry draw, exclusions or original pilot did not reproduce")
    # draw.chemistry computes BulkTanimotoSimilarity on raw chiral Morgan bitvectors.
    # Its maximum_tanimoto in memory has never been rounded or serialized.
    stages, counts = stratify(eligible, calibration_identities(request["panel"]))
    public = blind(stages, bytes.fromhex(request["secret"]))
    return {"stages": stages, "public": public, "counts": counts}


def worker(request, distro):
    if not distro:
        return chemistry(request)
    # The archived WSL environment may have no Windows mounts. Pass both source modules
    # and hashed inputs over stdin and receive private rows only through a captured pipe.
    bootstrap = """import json, sys, types
p = json.load(sys.stdin)
for name in ("freeze_pool", "freeze_stratified"):
    module = types.ModuleType(name)
    sys.modules[name] = module
    exec(compile(p[name], name + ".py", "exec"), module.__dict__)
print(json.dumps(module.chemistry(p["request"]), allow_nan=False))"""
    payload = {"freeze_pool": Path(original.__file__).read_text(encoding="utf-8"),
               "freeze_stratified": Path(__file__).read_text(encoding="utf-8"), "request": request}
    result = subprocess.run(["wsl.exe", "-d", distro, "--", original.WSL_PYTHON, "-I", "-B", "-c", bootstrap],
                            input=json.dumps(payload).encode("utf-8"), stdout=subprocess.PIPE, check=True)
    return json.loads(result.stdout)


def json_bytes(value):
    return (json.dumps(value, indent=2, sort_keys=True, allow_nan=False) + "\n").encode("utf-8")


def files_for(batch, secret, provenance):
    pilot, formal = (batch["stages"][s] for s in ("pilot", "formal"))
    files = {"candidates.csv": original.encode_csv(("blind_id", "smiles"), batch["public"]),
             "blind-seed.hex": (secret + "\n").encode("ascii")}
    for stage, rows, mapping, roster in (("pilot", pilot, "pilot-mapping.csv", "pilot-roster.txt"),
                                         ("formal", formal, "mapping.csv", "roster.txt")):
        files[stage + ".csv"] = original.encode_csv(original.PRIVATE_FIELDS, rows)
        files[mapping] = original.encode_csv(MAP_FIELDS, rows)
        files[roster] = "".join(r["blind_id"] + "\n" for r in rows).encode("ascii")
    hashes = {name: original.sha(data) for name, data in files.items()}
    pilot_keys = {r["inchikey"] for r in pilot}
    formal_keys = {r["inchikey"] for r in formal}
    manifest = {
        "experiment": RUN_ID, "run_id": RUN_ID, "draw_domain": DRAW_DOMAIN,
        "source": "ZINC250K", "eligible_n": FRAME_N, "eligible_keys_sha256": original.ELIGIBLE_SHA,
        "rdkit": "2025.03.6", "references_sha256": original.FROZEN["evaluator/source/bace1_reference_freeze.csv"],
        **provenance, **batch["counts"], "pilot_n": len(pilot), "formal_n": len(formal),
        "formal_unique_full_inchikeys": len(formal_keys), "pilot_overlap_full_inchikey": len(pilot_keys & formal_keys),
        "reference_max_observed": max(r["maximum_tanimoto"] for r in formal),
        "pilot_csv_sha256": hashes["pilot.csv"], "formal_sha256": hashes["formal.csv"],
        "public_sha256": hashes["candidates.csv"], "mapping_sha256": hashes["mapping.csv"],
        "pilot_roster_sha256": hashes["pilot-roster.txt"], "roster_sha256": hashes["roster.txt"],
        "blind_seed_sha256": original.sha(bytes.fromhex(secret)), "file_sha256": hashes,
    }
    files["manifest.json"] = json_bytes(manifest)
    registration = {k: manifest[k] for k in ("run_id", "pilot_n", "formal_n", "pilot_csv_sha256", "formal_sha256",
                                             "public_sha256", "preregistration_sha256")}
    registration["manifest_sha256"] = original.sha(files["manifest.json"])
    files["registration.json"] = json_bytes(registration)
    return files


def freeze(legacy, sealed, preregistration, distro):
    os.umask(0o077)
    output = sealed / RUN_ID / "pools"
    source = legacy / "boltz2-p2-bace1"
    prereg = preregistration.read_bytes()
    if original.sha(prereg) != PREREG_SHA:
        raise ValueError("The preregistration differs from the recorded r02 Git version")
    for name, expected in original.FROZEN.items():
        if original.sha((source / name).read_bytes()) != expected:
            raise ValueError(f"Archived input differs: {name}")
    sampler = (source / "prep/prepare_pilot.py").read_bytes().decode("utf-8")
    draw = original.archived_draw(sampler)
    panel = (sealed / "calibration/panel.csv").read_bytes()
    if original.sha(panel) != PANEL_SHA:
        raise ValueError("Unregistered calibration panel")
    secret = (output / "blind-seed.hex").read_text(encoding="ascii").strip() if output.exists() else os.urandom(32).hex()
    if len(bytes.fromhex(secret)) != 32:
        raise ValueError("Invalid private blinding seed")
    inputs = draw.read_inputs(legacy, source / "evaluator/source/bace1_reference_freeze.csv")
    batch = worker({"inputs": inputs, "sampler": sampler, "secret": secret,
                    "panel": list(csv.DictReader(io.StringIO(panel.decode("utf-8-sig"))))}, distro)
    files = files_for(batch, secret, {
        "preregistration_sha256": original.sha(prereg), "preregistration_commit": PREREG_COMMIT,
        "source_sha256": draw.SOURCE_SHA,
        "previous_library_sha256": draw.PRIOR_SHA, "sampler_sha256": original.FROZEN["prep/prepare_pilot.py"],
        "pool_builder_sha256": original.sha(Path(__file__).read_bytes()),
        "original_builder_sha256": original.sha(Path(original.__file__).read_bytes()), "calibration_panel_sha256": PANEL_SHA,
    })
    if output.exists():
        if any((output / name).read_bytes() != data for name, data in files.items()):
            raise ValueError("Existing freeze differs; refusing to replace it")
    else:
        output.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory(dir=output.parent) as temporary:
            stage = Path(temporary) / "pools"
            stage.mkdir(mode=0o700)
            for name, data in files.items():
                (stage / name).write_bytes(data)
            stage.rename(output)
    print(files["registration.json"].decode("utf-8").strip())


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--legacy-workspace", type=Path, default=Path(r"C:\RSI\workspace"))
    parser.add_argument("--sealed-root", type=Path, default=Path(__file__).resolve().parents[2] / "sealed/bace1")
    parser.add_argument("--preregistration", type=Path, required=True)
    parser.add_argument("--wsl", metavar="DISTRO", help="Use the archived Linux RDKit via WSL")
    args = parser.parse_args()
    freeze(args.legacy_workspace, args.sealed_root, args.preregistration, args.wsl)
