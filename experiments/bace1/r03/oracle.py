"""Build R03 truth on Betty from sealed R02 receipts and exactly 100 new predictions."""

import argparse
import csv
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
from types import SimpleNamespace


RUN_ID = "20261129-v0001-mixed-r03"
R02_ID = "20261129-v0001-stratified-r02"
R02_POOL = "018de14d3f09c07a128bfaaae80c0f02ffe47389d5568bcf3143a563b58d81d6"
R02_MANIFEST = "cfabd8276ffee2343ef55a96bf5fca53889062d55bd5a3fa980265267297e6f3"
R02_RECEIPTS = "bca71876c44aa5eecb252ff84433a503f809146e3afd205cc3634bf538b8185a"
R02_RUNNER = "fa45421c8f1ecb22e558c2a505d4d7bf674e032828f69f4c51ff8e13d1627f36"
R02_REGISTRATION = "7468b2a8696961d8950802f7723651e77d70c01bd33387c3b167d0bb76945d5c"
PRIVATE_FIELDS = ["blind_id", "canonical_smiles", "inchikey"]


def verified(path, expected):
    raw = path.read_bytes()
    if hashlib.sha256(raw).hexdigest() != expected:
        raise ValueError(f"SHA-256 differs from registration: {path.name}")
    return raw


def rows(path, expected, fields, count):
    import io

    table = csv.DictReader(io.StringIO(verified(path, expected).decode("utf-8-sig"), newline=""))
    data = list(table)
    ids = {r["blind_id"] for r in data}
    if (table.fieldnames != fields or len(data) != count or len(ids) != count or
            any(not i or any(c.isspace() for c in i) for i in ids) or
            any(set(r) != set(fields) or not all(r.values()) for r in data)):
        raise ValueError(f"Invalid columns, count or IDs: {path.name}")
    return data


def structure(smiles):
    from rdkit import Chem

    molecule = Chem.MolFromSmiles(smiles)
    if molecule is None:
        raise ValueError("Unreadable frozen molecule")
    return Chem.MolToInchiKey(molecule), Chem.MolToSmiles(molecule, isomericSmiles=True)


def load_pools(directory, freeze_sha, old_pool):
    reg = json.loads(verified(directory / "manifest.json", freeze_sha))
    if reg.get("round") != "r03" or reg.get("run_id") != RUN_ID:
        raise ValueError("R03 freeze is for a different round")
    old = rows(old_pool, R02_POOL, PRIVATE_FIELDS, 500)
    formal = rows(directory / "formal.csv", reg["formal_sha256"], PRIVATE_FIELDS, 600)
    new = rows(directory / "new.csv", reg["new_sha256"], PRIVATE_FIELDS, 100)
    public = rows(directory / "candidates.csv", reg["public_sha256"], ["blind_id", "smiles"], 600)
    by_key = {r["inchikey"]: r for r in formal}
    old_keys = {r["inchikey"] for r in old}
    new_keys = {r["inchikey"] for r in new}
    if (len(by_key) != 600 or len(old_keys) != 500 or len(new_keys) != 100 or old_keys & new_keys or
            old_keys | new_keys != set(by_key) or any(by_key[r["inchikey"]] != r for r in new) or
            {r["blind_id"] for r in old} & {r["blind_id"] for r in formal}):
        raise ValueError("R03 must reblind all 500 R02 identities and add 100 distinct new identities")
    public_structure = {r["blind_id"]: structure(r["smiles"]) for r in public}
    normalized = {}
    for row in formal:
        key, smiles = structure(row["canonical_smiles"])
        if key != row["inchikey"] or public_structure.get(row["blind_id"]) != (key, smiles):
            raise ValueError("R03 public or private ligand differs in identity or stereochemistry")
        normalized[key] = smiles
    for row in old:
        key, smiles = structure(row["canonical_smiles"])
        if key != row["inchikey"] or normalized[key] != smiles:
            raise ValueError("A reused R02 structure changed")
    return reg, formal, new, old


def read_old(directory, old, read_receipt):
    manifest = json.loads(verified(directory / "manifest.json", R02_MANIFEST))
    raw = verified(directory / "receipts.jsonl", R02_RECEIPTS)
    complete = json.loads((directory / "completion.json").read_bytes())
    expected = dict(complete_n=500, manifest_sha256=R02_MANIFEST, receipts_sha256=R02_RECEIPTS)
    cfg = manifest["configuration"]
    if (complete != expected or manifest["stage"] != "formal" or manifest["pool_sha256"] != R02_POOL or
            cfg["run_id"] != R02_ID or cfg["partition"] != "dgx-b200" or cfg["runner_sha256"] != R02_RUNNER or
            cfg["round_registration_sha256"] != R02_REGISTRATION):
        raise ValueError("R02 formal evidence came from a different judge or pool")
    by_key = {}
    for row, line in zip(old, raw.decode("utf-8").splitlines(), strict=True):
        if read_receipt(line)["blind_id"] != row["blind_id"]:
            raise ValueError("R02 stream order differs from the frozen pool")
        by_key[row["inchikey"]] = line
    return manifest, by_key


def mixed_lines(formal, old_by_key, new_lines, read_receipt):
    new_by_id = {}
    for line in new_lines:
        bid = read_receipt(line)["blind_id"]
        if bid in new_by_id:
            raise ValueError("Duplicate external receipt")
        new_by_id[bid] = line
    expected_new = {r["blind_id"] for r in formal if r["inchikey"] not in old_by_key}
    if len(old_by_key) != 500 or len(expected_new) != 100 or set(new_by_id) != expected_new:
        raise ValueError("Combined output needs exactly 500 historical and 100 external receipts")
    mixed = []
    for row in formal:
        key, bid = row["inchikey"], row["blind_id"]
        if key in old_by_key:
            line = old_by_key[key]
            receipt = read_receipt(line)
            token = json.dumps(receipt["blind_id"])
            if line.count(token) != 1:
                raise ValueError("R02 ID must occur exactly once")
            # Preserve the entire old serialized receipt, including original decimal digits.
            line = line.replace(token, json.dumps(bid), 1)
            if read_receipt(line) != dict(receipt, blind_id=bid):
                raise ValueError("Remapping changed an R02 score or structure status")
        else:
            line = new_by_id[bid]
        mixed.append(line)
    return mixed


def bootstrap(args):
    # The R02 bootstrap re-execs its own entry point. Enter the same verified interpreter
    # here so its original_runtime() can verify the input hashes without redirecting R03.
    verified(args.r02 / "run_judge_r02.py", R02_RUNNER)
    runtime = args.judge / "cache/bace1-linux-runtime-b8f840d8035d"
    python = runtime / "python/bin/python3.11"
    if Path(sys.executable).resolve() != python.resolve() or os.environ.get("BACE1_R02_ENV") != str(args.judge):
        env = {k: v for k, v in os.environ.items() if not k.startswith("PYTHON")}
        env.update(BACE1_R02_ENV=str(args.judge), PYTHONDONTWRITEBYTECODE="1", PYTHONNOUSERSITE="1",
                   PYTHONPATH=os.pathsep.join(str(runtime / n) for n in ("addon", "packages")),
                   HF_HUB_OFFLINE="1", WANDB_MODE="offline", WANDB_DISABLED="true", TMPDIR="/tmp", TEMP="/tmp", TMP="/tmp",
                   OMP_NUM_THREADS="1", MKL_NUM_THREADS="1", OPENBLAS_NUM_THREADS="1")
        os.execve(str(python), [str(python), "-u", str(Path(__file__).resolve()), *sys.argv[1:]], env)
    sys.path.insert(0, str(args.r02))
    import run_judge_r02 as r02

    judge, calibration = r02.original_runtime(args.judge)
    return r02, judge, calibration


def execute(args):
    from contextlib import ExitStack
    import fcntl

    r02, judge, calibration = bootstrap(args)
    from score_trace import read_receipt

    freeze, formal, new, old = load_pools(args.freeze, args.freeze_sha256, args.r02 / "formal.csv")
    old_manifest, old_lines = read_old(args.old_results, old, read_receipt)
    old_cfg = old_manifest["configuration"]
    old_reg = r02.read_registration(args.r02 / "registration-dgx-b200.json", R02_REGISTRATION)
    if r02.expected_configuration(old_reg, R02_REGISTRATION, judge) != old_cfg:
        raise ValueError("R02 frozen judge, assets, helpers, or inference options differ")
    cache = args.judge / "cache/bace1-models-d226ad1912ed"
    run_dir = args.output / RUN_ID
    if any(p == run_dir or p in run_dir.parents for p in (args.judge, args.old_results, args.r02, args.freeze)):
        raise ValueError("Use an independent R03 output directory")
    with ExitStack() as stack:
        scratch = stack.enter_context(tempfile.TemporaryDirectory(dir="/tmp", prefix="br-"))
        os.environ.update(TMPDIR=scratch, TMP=scratch, TEMP=scratch, XDG_CACHE_HOME=scratch + "/cache", MPLCONFIGDIR=scratch + "/mpl")
        tempfile.tempdir = scratch
        ipc = calibration.check_ipc(scratch)
        if args.preflight:
            calibration.verify_model_cache(cache, judge)
            print("CPU preflight passed: all 600 structures, 500 locked receipts, 100 new identities, and R02 judge verified.")
            return
        import torch

        run_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
        if run_dir.stat().st_mode & 0o077:
            raise ValueError("R03 evaluator output must be private")
        lock = stack.enter_context((run_dir / ".judge.lock").open("a"))
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        env = calibration.verify_full_environment(cache, judge, torch)
        device = env.pop("gpu_uuid")
        r02.validate_hardware_identity(old_reg, env)
        if env != old_manifest["environment"]:
            raise ValueError("Observed judge environment differs from R02 formal evidence")
        subprocess.run([sys.executable, "-c", "from boltz.main import cli; from boltz.data.parse.schema import standardize; "
                        "from rdkit import Chem; from scipy.spatial.distance import cdist; from posebusters import PoseBusters; import gemmi,yaml"],
                       check=True)
        config = {**old_cfg, "run_id": RUN_ID, "r03_freeze_sha256": args.freeze_sha256,
                  "r03_oracle_sha256": r02.digest(Path(__file__)), "reused_r02_manifest_sha256": R02_MANIFEST}
        for field in ("pilot_policy", "initial_arms", "pilot_plan_sha256", "round_registration_sha256"):
            config.pop(field, None)
        config["r02_registration_sha256"] = R02_REGISTRATION
        allocation = {"job_id": os.environ["SLURM_JOB_ID"], "device_uuid": device, "environment": env,
                      "freeze_sha256": args.freeze_sha256, "ipc": ipc, "utc": judge.frozen.utc()}
        allocations = run_dir / "allocations"
        allocations.mkdir(exist_ok=True)
        judge.frozen.commit(allocations / (allocation["job_id"] + ".json"), judge.frozen.encode(allocation) + "\n")
        # The registered R02 worker has an explicit path for stages other than pilot
        # and formal. That path provides the identical GPU, retry, QC and completion logic.
        stage_args = SimpleNamespace(output=args.output, judge=args.judge, stage="external", jobs=4, max_new=None)
        stage_reg = {"run_id": RUN_ID, "external_sha256": freeze["new_sha256"]}
        r02.run_stage(stage_args, stage_reg, config, env, new, [], judge)
        external = run_dir / "external"
        external_seal = r02.read_json(external / "completion.json")
        if external_seal != judge.frozen.completion_record(external, 100):
            raise ValueError("The 100 new predictions have no valid completion seal")
        added = (external / "receipts.jsonl").read_bytes().decode("utf-8").splitlines()
        combined = mixed_lines(formal, old_lines, added, read_receipt)
        final = run_dir / "final"
        final.mkdir(exist_ok=True)
        roster = [r["blind_id"] for r in formal]
        identity = {"schema": "bace1-r03-mixed-truth-v1", "run_id": RUN_ID, "freeze_sha256": args.freeze_sha256,
                    "formal_sha256": freeze["formal_sha256"], "public_sha256": freeze["public_sha256"],
                    "new_sha256": freeze["new_sha256"], "roster_sha256": judge.frozen.roster_hash(roster),
                    "r02_pool_sha256": R02_POOL, "r02_manifest_sha256": R02_MANIFEST, "r02_receipts_sha256": R02_RECEIPTS,
                    "external_completion": external_seal, "reused_n": 500, "new_n": 100}
        judge.attach_checkpoint(final, identity)
        judge.frozen.commit(final / "roster.txt", "\n".join(roster) + "\n")
        judge.frozen.commit(final / "receipts.jsonl", "\n".join(combined) + "\n")
        judge.frozen.write_completion(final, 600)
        print("600 sealed receipts: 500 unchanged R02 scores and 100 new R03 scores.")
        from oracle_evidence import publish
        path, digest = publish(run_dir, args.freeze_sha256)
        print(f"{digest}  {path}")


if __name__ == "__main__":
    cli = argparse.ArgumentParser(description=__doc__)
    for name in ("judge", "r02", "old-results", "freeze", "output"):
        cli.add_argument("--" + name, type=lambda p: Path(p).resolve(), required=True)
    cli.add_argument("--freeze-sha256", required=True)
    cli.add_argument("--preflight", action="store_true")
    args = cli.parse_args()
    if not args.preflight and (not os.environ.get("SLURM_JOB_ID") or os.environ.get("SLURM_JOB_PARTITION") != "dgx-b200"):
        cli.error("Run the registered four-worker stage in one full dgx-b200 allocation")
    os.umask(0o077)
    execute(args)
