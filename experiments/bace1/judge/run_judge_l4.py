"""Run the BACE1 Boltz-2 judge from a prepared, private Linux evaluator.

Run with the frozen environment's Python. Use a persistent --output to resume
across runtime replacements. --max-new limits one invocation, not the pilot.
Each final four-field receipt is printed on stdout; progress goes to stderr.
"""

import argparse
import csv
import hashlib
from importlib.metadata import version
import json
import os
from pathlib import Path
import platform
import shutil
import subprocess
import sys
import tempfile
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone

if __package__:
    from .gpu_policy import gpu_matches
else:
    from gpu_policy import gpu_matches


ASSETS = {
    "0kq.yaml": "52535fbe73aa943964dad0074b7929e4e150b5554224a2f3418aab84f5582720",
    "A.csv": "255aa930adbf709ebba48b086c5e84a9a50044af432ddabdde32d503e4958235",
}
MODELS = {
    "boltz2_conf.ckpt": "090e82ac8c92f5e943fa1b39e7410a44027bea7243c0bbb3caa67a77fc1428e1",
    "boltz2_aff.ckpt": "dcc5cd3722b1c9eaa34267e4ae32f55cbbf1963f4c19319381ccfa30fdd2ca9e",
    "mols.tar": "39e076d96dbec6b4e86982bbda16f3a53a2a60c9bdc17828d88f6f9a0c7d1fd7",
}
HELPERS = {
    "gpu_policy.py": "f0794895cc8b501244cb5f65473e4eb2db63169a29e2a903ff13672b53f78f22",
    "check_rank0.py": "81152a22b1a47c67620f16dda50f56822ed4e9dffd342f9208f8012a3cf6989e",
    "score_trace.py": "bf288940d0eb31538e9f7aef14d76ef0877dff863d25b520482d1d9fbc003c55",
    "check_pilot.py": "fb5c3ff6704ad653166d18e04da57c51c4d403f36b0ce3afb25d184145efda04",
}
OPTIONS = [
    "--model", "boltz2", "--accelerator", "gpu", "--devices", "1", "--seed", "42",
    "--recycling_steps", "3", "--sampling_steps", "200", "--diffusion_samples", "1",
    "--sampling_steps_affinity", "200", "--diffusion_samples_affinity", "5",
    "--max_parallel_samples", "5", "--num_workers", "2", "--max_msa_seqs", "8192",
    "--output_format", "mmcif", "--no_kernels",
]
FAIL = "技术失败"
RESOURCE_MARKERS = ("out of memory", "cublas_status_alloc_failed", "cuda_error_out_of_memory",
                    "cuda_error_device_lost", "cuda_error_unknown", "device is lost",
                    "cuda-capable device is busy or unavailable", "no cuda gpus are available",
                    "cuda driver version is insufficient", "gpu has fallen off the bus")
POOL_SHA256 = "cc03adb74765e5995c6fd4fdc1cfda7079f56d814b6fa04a2868b88bc66a8c13"
EXCLUDED_0KQ = "SZDQNTKTWBPIBH-GOSISDBHSA-N"
LOCK_FILE = Path(__file__).with_name("environment-lock-l4.json")


def utc():
    return datetime.now(timezone.utc).isoformat()


def digest(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def encode(data):
    return json.dumps(data, ensure_ascii=False, allow_nan=False)


def commit(path, content):
    temp = path.with_suffix(path.suffix + ".part")
    with temp.open("w", encoding="utf-8", newline="\n") as stream:
        stream.write(content)
        stream.flush()
        os.fsync(stream.fileno())
    os.replace(temp, path)


def verify(directory, hashes):
    for name, expected in hashes.items():
        if digest(directory / name) != expected:
            raise ValueError(f"Frozen asset differs: {name}")


def load_pool(path, stage):
    from rdkit import Chem

    if stage == "pilot" and digest(path) != POOL_SHA256:
        raise ValueError("Candidate CSV differs from the registered BACE1 pilot 01")
    with path.open(encoding="utf-8-sig", newline="") as stream:
        reader = csv.DictReader(stream)
        if not {"blind_id", "canonical_smiles", "inchikey"} <= set(reader.fieldnames or []):
            raise ValueError("Expected private CSV columns blind_id,canonical_smiles,inchikey")
        rows = list(reader)
    expected = 100 if stage == "pilot" else 500
    if len(rows) != expected:
        raise ValueError(f"Expected {expected} registered {stage} molecules, found {len(rows)}")
    for col in ("blind_id", "inchikey"):
        if len({r[col] for r in rows}) != len(rows):
            raise ValueError(f"Duplicate {col}")
    for i, row in enumerate(rows, 1):
        bid = row["blind_id"]
        if not bid or any(c.isspace() for c in bid):
            raise ValueError(f"Invalid blind ID at row {i}")
        smiles = row["canonical_smiles"]
        mol = Chem.MolFromSmiles(smiles)
        if (not mol or Chem.MolToInchiKey(mol) != row["inchikey"] or
                row["inchikey"] == EXCLUDED_0KQ):
            raise ValueError(f"Invalid structure, mismatched key, or excluded 0KQ reference at row {i}")
    return rows


def verify_environment(args):
    import torch

    verify(args.assets, ASSETS)
    verify(args.helpers, HELPERS)
    verify(args.cache, MODELS)
    dictionary = args.cache / "mols"
    if ((dictionary / ".rsi-verified-sha256").read_text().strip() != MODELS["mols.tar"] or
            not all((dictionary / f"{aa}.pkl").is_file() for aa in ("ALA", "ASP"))):
        raise ValueError("Verified molecule dictionary has not been prepared")
    if torch.cuda.device_count() != 1:
        raise RuntimeError("Expected exactly one visible Colab GPU")
    lock = json.loads(LOCK_FILE.read_text(encoding="utf-8"))
    profile = lock["gpu_profile"]
    driver = subprocess.check_output(["nvidia-smi", "--query-gpu=driver_version",
                                      "--format=csv,noheader"], text=True).strip()
    gpu = torch.cuda.get_device_properties(0)
    versions = {package: version(package) for package in lock["packages"]}
    environment = {"versions": versions, "torch_cuda": torch.version.cuda, "torch_build": str(torch.__version__),
                   "gpu": gpu.name, "gpu_family": profile["family"],
                   "gpu_memory_bytes": gpu.total_memory, "compute_capability": [gpu.major, gpu.minor],
                   "driver": driver, "python": platform.python_version(), "system": platform.system(),
                   "architecture": platform.machine(), "libc": list(platform.libc_ver())}
    if (versions != lock["packages"] or torch.version.cuda != lock["torch_cuda"] or
            environment["torch_build"] != lock["torch_build"] or
            environment["python"] != lock["python"] or environment["system"] != "Linux" or
            environment["architecture"] != "x86_64" or not gpu_matches(
                profile, gpu.name, gpu.total_memory, environment["compute_capability"])):
        raise ValueError(f"Environment differs from the BACE1 {profile['family']} lock: {environment}")
    return environment


def roster_hash(roster):
    return hashlib.sha256(("\n".join(roster) + "\n").encode()).hexdigest()


def expected_manifest(args, roster, environment):
    return {"scope": "P2 BACE1 4DJX A Boltz-2 rank-0", "stage": args.stage,
            "pool_sha256": digest(args.pool), "roster_sha256": roster_hash(roster),
            "environment": environment,
            "configuration": {"runner_sha256": digest(Path(__file__)),
                              "lock_sha256": digest(LOCK_FILE), "assets": ASSETS,
                              "models": MODELS, "helpers": HELPERS, "options": OPTIONS}}


def admit_formal(args, pool, identity, check_pilot):
    from score_trace import read_receipt

    pilot_rows = load_pool(args.pilot_pool, "pilot")
    pilot_roster = [row["blind_id"] for row in pilot_rows]
    for column in ("inchikey", "blind_id"):
        if {row[column] for row in pool} & {row[column] for row in pilot_rows}:
            raise ValueError(f"Pilot and formal set overlap on {column}")
    pilot_path = args.pilot_output / "manifest.json"
    gate_path = args.pilot_output / "pilot_gate.json"
    receipts_path = args.pilot_output / "receipts.jsonl"
    pilot = json.loads(pilot_path.read_text(encoding="utf-8"))
    gate = json.loads(gate_path.read_text(encoding="utf-8"))
    completion_path = args.pilot_output / "completion.json"
    completion = json.loads(completion_path.read_text(encoding="utf-8"))
    lines = receipts_path.read_text(encoding="utf-8").splitlines()
    computed = check_pilot(pilot_roster, lines)
    if (pilot["stage"] != "pilot" or pilot["scope"] != identity["scope"] or "shard" in pilot or
            pilot["pool_sha256"] != digest(args.pilot_pool) or pilot["roster_sha256"] != roster_hash(pilot_roster) or
            pilot["configuration"] != identity["configuration"] or pilot["environment"] != identity["environment"] or
            gate != computed or gate["decision"] != "release" or gate["duplicate_receipts"] or
            completion != completion_record(args.pilot_output, len(pilot_roster))):
        raise ValueError("Formal judge requires a complete admitted pilot with the same configuration and environment")
    for index, (row, line) in enumerate(zip(pilot_rows, lines, strict=True), 1):
        final = read_receipt(line)
        folder = args.pilot_output / f"{index:03d}"
        stored = read_receipt((folder / "final.json").read_text(encoding="utf-8"))
        saved = attempt_history(folder, row["blind_id"], read_receipt)
        if (not saved or final != stored or stored != saved[-1] or
                (stored["status"] == FAIL and len(saved) != 2)):
            raise ValueError(f"Pilot final record cannot be traced to attempts at row {index}")
        for path, receipt in zip(sorted(folder.glob("launch-*/completed.json")), saved, strict=True):
            spec = candidate_input(args.assets, row["canonical_smiles"])
            if json.loads((path.parent / "candidate.yaml").read_bytes()) != spec:
                raise ValueError(f"Pilot input differs from the frozen candidate at row {index}")
            if receipt["status"] != FAIL:
                audit = json.loads((path.parent / "qc" / "audit.json").read_bytes())
                raw_receipt = read_receipt((path.parent / "qc" / "receipt.json").read_bytes())
                names = ("candidate.yaml", "candidate_model_0.cif", "affinity_candidate.json")
                if (raw_receipt != receipt or any(
                        digest(path.parent / name) != audit["source_sha256"][name] for name in names)):
                    raise ValueError(f"Pilot rank-0 evidence differs at row {index}")
    identity.update(pilot_manifest_sha256=digest(pilot_path), pilot_gate_sha256=digest(gate_path),
                    pilot_receipts_sha256=digest(receipts_path))
    return gate["p0"]


def candidate_input(assets, smiles):
    spec = json.loads((assets / "0kq.yaml").read_text(encoding="utf-8"))
    next(sequence["ligand"] for sequence in spec["sequences"] if "ligand" in sequence)["smiles"] = smiles
    return spec


def attempt(args, row, dst, read_receipt):
    started = utc()
    clock = time.monotonic()
    commit(dst / "started.json", encode({"started_utc": started, "blind_id": row["blind_id"]}))
    env = {**os.environ, "HF_HUB_OFFLINE": "1", "WANDB_MODE": "offline", "WANDB_DISABLED": "true",
           "PYTHONUNBUFFERED": "1"}
    receipt = {"blind_id": row["blind_id"], "affinity_pred_value": None,
               "affinity_probability_binary": None, "status": FAIL}
    with tempfile.TemporaryDirectory(prefix="p2-bace1-pilot-") as root:
        work = Path(root)
        (work / "A.csv").symlink_to(args.assets / "A.csv")
        spec = candidate_input(args.assets, row["canonical_smiles"])
        inp = work / "candidate.yaml"
        inp.write_text(encode(spec), encoding="utf-8")
        shutil.copyfile(inp, dst / "candidate.yaml")
        model_out = work / "model"
        cmd = [sys.executable, "-c", "from boltz.main import cli; cli()", "predict", str(inp), "--out_dir",
               str(model_out), "--cache", str(args.cache), *OPTIONS]
        with (dst / "boltz.log").open("w", encoding="utf-8") as log:
            result = subprocess.run(cmd, cwd=work, env=env, stdout=log, stderr=subprocess.STDOUT)
        if result.returncode:
            with (dst / "boltz.log").open("rb") as log:
                log.seek(max(0, log.seek(0, os.SEEK_END) - 65536))
                tail = log.read().decode(errors="replace").lower()
            if (result.returncode < 0 or result.returncode in (130, 137, 143) or
                    any(marker in tail for marker in RESOURCE_MARKERS)):
                commit(dst / "resource_pause.json", encode({"blind_id": row["blind_id"],
                       "reason": "runtime interrupted or resources unavailable",
                       "boltz_exit_code": result.returncode}) + "\n")
                return None
        detail = f"Boltz exit {result.returncode}"
        if result.returncode == 0:
            pred = model_out / "boltz_results_candidate" / "predictions" / "candidate"
            cmd = [sys.executable, str(args.helpers / "check_rank0.py"), "--input", str(inp),
                   "--predictions", str(pred), "--blind-id", row["blind_id"], "--audit-dir", str(dst / "qc")]
            qc = subprocess.run(cmd, capture_output=True, text=True, env=env)
            (dst / "checker.log").write_text(qc.stdout + qc.stderr, encoding="utf-8")
            if qc.returncode < 0 or qc.returncode in (130, 137, 143):
                commit(dst / "resource_pause.json", encode({"blind_id": row["blind_id"],
                       "reason": "validator interrupted", "checker_exit_code": qc.returncode}) + "\n")
                return None
            try:
                checked = read_receipt(qc.stdout)
                if (checked["blind_id"] != row["blind_id"] or
                        qc.returncode != (2 if checked["status"] == FAIL else 0)):
                    raise ValueError("Unexpected validator exit status or ID")
                receipt = checked
                detail = "See qc/audit.json"
            except ValueError as err:
                detail = str(err)
            for name in ("candidate_model_0.cif", "affinity_candidate.json"):
                if (pred / name).is_file():
                    shutil.copyfile(pred / name, dst / name)
    stats = {"started_utc": started, "finished_utc": utc(), "wall_seconds": time.monotonic() - clock,
             "boltz_exit_code": result.returncode, "detail": detail, "receipt": receipt}
    commit(dst / "completed.json", encode(stats) + "\n")
    return receipt


def save_progress(output, lines, scorer):
    commit(output / "receipts.jsonl", "\n".join(lines) + "\n")
    summary, _ = scorer(lines)
    commit(output / "summary.json", encode(summary) + "\n")


def attempt_history(folder, blind_id, read_receipt):
    completed = [read_receipt(encode(json.loads(path.read_text(encoding="utf-8"))["receipt"]))
                 for path in sorted(folder.glob("launch-*/completed.json"))]
    if (len(completed) > 2 or any(row["status"] != FAIL for row in completed[:-1]) or
            any(row["blind_id"] != blind_id for row in completed)):
        raise ValueError(f"Invalid attempt history in {folder}")
    return completed


def evaluate_row(args, index, row, read_receipt):
    folder = args.output / f"{index:03d}"
    folder.mkdir(exist_ok=True)
    final = folder / "final.json"
    if final.exists():
        return read_receipt(final.read_text(encoding="utf-8"))
    history = sorted(folder.glob("launch-*"))
    completed = attempt_history(folder, row["blind_id"], read_receipt)
    while len(completed) < 2 and (not completed or completed[-1]["status"] == FAIL):
        dst = folder / f"launch-{len(history) + 1:04d}"
        dst.mkdir()
        history.append(dst)
        print(f"{args.stage.upper()} START {index} {row['blind_id']} attempt {len(completed) + 1} {utc()}",
              file=sys.stderr, flush=True)
        receipt = attempt(args, row, dst, read_receipt)
        if receipt is None:
            return None
        completed.append(receipt)
    receipt = completed[-1]
    if receipt["blind_id"] != row["blind_id"]:
        raise ValueError(f"Wrong final ID at row {index}")
    commit(final, encode(receipt) + "\n")
    return receipt


def completion_record(output, count):
    return {
        "complete_n": count, "manifest_sha256": digest(output / "manifest.json"),
        "receipts_sha256": digest(output / "receipts.jsonl"),
    }


def write_completion(output, count):
    commit(output / "completion.json", encode(completion_record(output, count)) + "\n")


def run(args):
    from functools import partial

    environment = verify_environment(args)
    if digest(args.pool) != args.pool_sha256:
        raise ValueError("Candidate CSV differs from expected frozen SHA-256")
    pool = load_pool(args.pool, args.stage)
    sys.path.insert(0, str(args.helpers))
    from check_pilot import check_pilot
    from score_trace import read_receipt, score

    roster = [r["blind_id"] for r in pool]
    identity = expected_manifest(args, roster, environment)
    p0 = admit_formal(args, pool, identity, check_pilot) if args.stage == "formal" else None
    if args.shard_count > 1:
        identity["shard"] = {"index": args.shard_index, "count": args.shard_count}
    scorer = partial(score, p0=p0)
    marker = args.output / "manifest.json"
    if marker.exists() and json.loads(marker.read_text(encoding="utf-8")) != identity:
        raise ValueError("Checkpoint input, environment or evaluator differs from its original manifest")
    if not marker.exists():
        if any(args.output.iterdir()):
            raise ValueError("A nonempty checkpoint directory needs its original manifest")
        commit(marker, encode(identity) + "\n")
    commit(args.output / "roster.txt", "\n".join(roster) + "\n")
    assigned = [(index, row) for index, row in enumerate(pool, 1)
                if (index - 1) % args.shard_count == args.shard_index]
    receipts = {}
    pending = []
    for index, row in assigned:
        final = args.output / f"{index:03d}" / "final.json"
        if final.exists():
            receipt = read_receipt(final.read_text(encoding="utf-8"))
            if receipt["blind_id"] != row["blind_id"]:
                raise ValueError(f"Wrong cached ID at row {index}")
            receipts[index] = encode(receipt)
        else:
            pending.append((index, row))
    resource_pauses = []
    pending = pending[:args.max_new]
    with ThreadPoolExecutor(max_workers=args.jobs) as executor:
        for start in range(0, len(pending), args.jobs):
            batch = pending[start:start + args.jobs]
            futures = [executor.submit(evaluate_row, args, index, row, read_receipt) for index, row in batch]
            retry_serially = []
            for (index, row), future in zip(batch, futures):
                receipt = future.result()
                if receipt is None:
                    retry_serially.append((index, row))
                else:
                    receipts[index] = encode(receipt)
            if retry_serially and args.jobs > 1:
                print("Resource pressure detected; retrying the affected rows serially.", file=sys.stderr, flush=True)
                for index, row in retry_serially:
                    receipt = evaluate_row(args, index, row, read_receipt)
                    if receipt is None:
                        resource_pauses.append(index)
                    else:
                        receipts[index] = encode(receipt)
            else:
                resource_pauses.extend(index for index, _ in retry_serially)
            if receipts:
                save_progress(args.output, [receipts[index] for index in sorted(receipts)], scorer)
            if resource_pauses:
                break
    lines = [receipts[index] for index in sorted(receipts)]
    if lines:
        save_progress(args.output, lines, scorer)
    print(f"{args.stage.upper()} CHECKPOINT completed={len(lines)}/{len(assigned)} assigned", file=sys.stderr, flush=True)
    if resource_pauses:
        raise RuntimeError(f"Incomplete after resource failure at rows {resource_pauses}; return with a fresh matching GPU")
    if len(lines) == len(assigned):
        write_completion(args.output, len(lines))
    if args.stage == "pilot" and len(lines) == len(pool):
        gate = check_pilot(roster, lines)
        commit(args.output / "pilot_gate.json", encode(gate) + "\n")
        print("PILOT GATE " + encode(gate), file=sys.stderr, flush=True)


def main():
    import fcntl

    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("pool", "assets", "cache", "helpers", "output"):
        parser.add_argument("--" + name, type=lambda p: Path(p).resolve(), required=True)
    parser.add_argument("--max-new", type=int)
    parser.add_argument("--stage", choices=("pilot", "formal"), default="pilot")
    parser.add_argument("--pool-sha256", default=POOL_SHA256)
    parser.add_argument("--pilot-output", type=lambda p: Path(p).resolve())
    parser.add_argument("--pilot-pool", type=lambda p: Path(p).resolve())
    parser.add_argument("--jobs", type=int, default=2)
    parser.add_argument("--shard-index", type=int, default=0)
    parser.add_argument("--shard-count", type=int, default=1)
    args = parser.parse_args()
    if args.max_new is not None and args.max_new <= 0:
        parser.error("--max-new must be positive")
    if not 1 <= args.jobs <= 4:
        parser.error("--jobs must be between 1 and 4")
    if not 0 <= args.shard_index < args.shard_count <= (100 if args.stage == "pilot" else 500):
        parser.error("invalid 0-based shard assignment")
    if args.stage == "formal" and (not args.pilot_output or not args.pilot_pool or
                                    args.pool_sha256 == POOL_SHA256):
        parser.error("formal mode needs --pilot-output, --pilot-pool and the formal --pool-sha256")
    args.output.mkdir(parents=True, exist_ok=True)
    lockname = hashlib.sha256(str(args.output).encode()).hexdigest()
    with (Path(tempfile.gettempdir()) / f"rsi-bace1-pilot-{lockname}.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        run(args)


if __name__ == "__main__":
    main()
