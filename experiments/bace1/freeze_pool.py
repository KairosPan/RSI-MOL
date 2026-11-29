"""Owner-only. Replay the archived chemistry draw, reserve pilot_01, and freeze formal-500."""

import argparse
import csv
import hashlib
import io
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import types


FORMAL_N = 500
PILOT_N = 100
FROZEN = {
    "prep/prepare_pilot.py": "38aacef489b69a9f59ff7eaa575d3df9d8ab92447cb908f44b5ccd020990d0f9",
    "evaluator/pilot_01/pilot_batch_01.csv": "cc03adb74765e5995c6fd4fdc1cfda7079f56d814b6fa04a2868b88bc66a8c13",
    "evaluator/pilot_01/roster.txt": "09c6dc6ee8258fe22bc84b21236a9bb9ff74c1b564b7e9f3219d1b5d4860a7aa",
    "evaluator/source/bace1_reference_freeze.csv": "3f7842dbf42b590acc0ce52e4a464966bd72bf34335e1083905374b7894290d9",
}
ELIGIBLE_SHA = "d3f8cf58df71ec2e6593276a80dea23cf08ccdc399b64d6cefd544ddc7da3963"
PRIVATE_FIELDS = ("blind_id", "canonical_smiles", "inchikey")
WSL_PYTHON = "/var/tmp/rsi-wzz-bench-20261126/env-work/venv/bin/python"


def sha(data):
    return hashlib.sha256(data).hexdigest()


def encode_csv(fields, rows):
    buffer = io.StringIO(newline="")
    writer = csv.DictWriter(buffer, fieldnames=fields, extrasaction="ignore", lineterminator="\n")
    writer.writeheader()
    writer.writerows(rows)
    return buffer.getvalue().encode("utf-8")


def archived_draw(code):
    if sha(code.encode("utf-8")) != FROZEN["prep/prepare_pilot.py"]:
        raise ValueError("unrecognized sampling implementation")
    module = types.ModuleType("archived_bace1_draw")
    exec(compile(code, "archived_bace1_draw.py", "exec"), module.__dict__)
    return module


def prepare_in_rdkit(request):
    from rdkit import Chem

    draw = archived_draw(request["sampler"])
    # The archived sampler ranks the entire eligible frame before slicing it.
    # Extending that slice preserves the exact pre-registered first 100.
    draw.PILOT_SIZE = PILOT_N + FORMAL_N
    screen = draw.chemistry(request["inputs"])
    rows = screen.pop("pilot")
    pilot = rows[:PILOT_N]
    if (sha(encode_csv(PRIVATE_FIELDS, pilot)) != FROZEN["evaluator/pilot_01/pilot_batch_01.csv"]
            or screen["eligible_keys_sha256"] != ELIGIBLE_SHA):
        raise ValueError("archived pilot or eligible compound identities did not reproduce")
    reserved = {row["inchikey"] for row in pilot}
    secret = bytes.fromhex(request["blind_seed"])

    def token(domain, key):
        return sha(secret + b"|" + domain.encode("ascii") + b"|" + key.encode("ascii"))

    formal = rows[PILOT_N:]
    public = []
    for row in formal:
        key = row["inchikey"]
        if key in reserved or row["maximum_tanimoto"] > 0.85:
            raise ValueError("pilot/reference exclusion failed")
        reserved.add(key)
        row["blind_id"] = "B" + token("id", key)[:16]
        mol = Chem.MolFromSmiles(row["canonical_smiles"])
        seed = int(token("smiles", key)[:7], 16) or 1
        smiles, = Chem.MolToRandomSmilesVect(mol, 1, randomSeed=seed, isomericSmiles=True)
        if Chem.MolToInchiKey(Chem.MolFromSmiles(smiles)) != key:
            raise ValueError("randomized SMILES failed identity round trip")
        public.append({"blind_id": row["blind_id"], "smiles": smiles})
    if len({row["blind_id"] for row in public}) != FORMAL_N:
        raise ValueError("formal blind ID collision")
    public.sort(key=lambda row: token("presentation", row["blind_id"]))
    return {"formal": formal, "public": public, "screen": screen}


def worker(request, distro):
    if distro is None:
        return prepare_in_rdkit(request)
    # The archived distro has no Windows drive mounted. Transfer this script and the
    # hashed inputs via pipes; the chemistry process does not need host file access.
    bootstrap = ("import json,sys; data=json.load(sys.stdin); "
                 "s={'__name__':'pool_worker'}; exec(compile(data['worker'],'pool.py','exec'),s); "
                 "print(json.dumps(s['prepare_in_rdkit'](data['request'])))")
    command = ["wsl.exe", "-d", distro, "--", WSL_PYTHON, "-I", "-B", "-c", bootstrap]
    payload = {"worker": Path(__file__).read_text(encoding="utf-8"), "request": request}
    result = subprocess.run(command, input=json.dumps(payload).encode(), stdout=subprocess.PIPE, check=True)
    return json.loads(result.stdout)


def freeze(legacy, output, distro):
    source = legacy / "boltz2-p2-bace1"
    for name, expected in FROZEN.items():
        if sha((source / name).read_bytes()) != expected:
            raise ValueError(f"archived artifact differs: {name}")
    sampler = (source / "prep/prepare_pilot.py").read_bytes().decode("utf-8")
    draw = archived_draw(sampler)
    inputs = draw.read_inputs(legacy, source / "evaluator/source/bace1_reference_freeze.csv")
    if output.exists():
        blind_seed = (output / "blind-seed.hex").read_text(encoding="ascii").strip()
    else:
        blind_seed = os.urandom(32).hex()
    batch = worker({"sampler": sampler, "inputs": inputs, "blind_seed": blind_seed}, distro)
    formal = batch["formal"]
    public = encode_csv(("blind_id", "smiles"), batch["public"])
    private = encode_csv(PRIVATE_FIELDS, formal)
    roster = "".join(row["blind_id"] + "\n" for row in formal).encode("ascii")
    audit = encode_csv(("blind_id", "inchikey", "source_record", "reference_key", "maximum_tanimoto"), formal)
    manifest = {
        "experiment": "BACE1-4DJX-formal-500-v1", "selection": "eligible pilot draw ranks 101..600 inclusive",
        "pilot_n": PILOT_N, "formal_n": FORMAL_N, "allowed_protocol_range": [500, 1000],
        "draw_seed": draw.SEED, "source_sha256": draw.SOURCE_SHA, "previous_library_sha256": draw.PRIOR_SHA,
        "sampler_sha256": FROZEN["prep/prepare_pilot.py"], "rdkit": draw.FROZEN_RDKIT,
        "references_sha256": FROZEN["evaluator/source/bace1_reference_freeze.csv"],
        "pilot_csv_sha256": FROZEN["evaluator/pilot_01/pilot_batch_01.csv"], "pool_builder_sha256": sha(Path(__file__).read_bytes()),
        "formal_sha256": sha(private), "public_sha256": sha(public), "roster_sha256": sha(roster),
        "mapping_sha256": sha(audit), "blind_seed_sha256": sha(bytes.fromhex(blind_seed)),
        "reference_max_observed": max(row["maximum_tanimoto"] for row in formal),
        "pilot_overlap_full_inchikey": 0, "formal_unique_full_inchikeys": len({r["inchikey"] for r in formal}),
        "eligible_frame": batch["screen"], "pilot_gate": "pending independent Colab receipts",
    }
    files = {"formal.csv": private, "candidates.csv": public, "roster.txt": roster, "mapping.csv": audit,
             "blind-seed.hex": (blind_seed + "\n").encode("ascii"),
             "manifest.json": (json.dumps(manifest, indent=2) + "\n").encode("utf-8")}
    if output.exists():
        if any((output / name).read_bytes() != data for name, data in files.items()):
            raise ValueError("existing freeze differs; refusing to replace it")
    else:
        output.parent.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory(dir=output.parent) as tmp:
            stage = Path(tmp) / "formal"
            stage.mkdir()
            for name, data in files.items():
                (stage / name).write_bytes(data)
            stage.rename(output)
    print(json.dumps({k: manifest[k] for k in ("formal_n", "pilot_n", "public_sha256", "formal_sha256",
                                                "reference_max_observed", "pilot_overlap_full_inchikey")}))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("legacy_workspace", type=Path)
    parser.add_argument("output", type=Path)
    parser.add_argument("--wsl", metavar="DISTRO", help="use the archived WSL RDKit instead of the current Python")
    args = parser.parse_args()
    freeze(args.legacy_workspace, args.output, args.wsl)
