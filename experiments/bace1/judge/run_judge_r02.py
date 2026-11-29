"""Owner-only, registered BACE1 redraw judge. Each invocation runs one stage."""

import argparse
from concurrent.futures import ThreadPoolExecutor
import csv
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile
from types import SimpleNamespace


HERE = Path(__file__).resolve().parent
CALIBRATION_SHA256 = "d4fdfdac9a163cec203e7644b33ab39546e524d6df00a79d0aaa24238307eebb"
JUDGE_SHA256 = "6a76fad35b1ba2e01c6f6f07534df09255ffdc687764390edfe351ecaa3ad01d"
LOCK_SHA256 = "986bea15d0ee5c90087958fe2422dc65296e43c0e3f55a26ac1d6afc402d6b1d"
ORIGINAL_SUMS = "013011b5d176d9d7db413e9b59d50831451b9528d096f614a1998565cfb19376"
SCOPE = "P2 BACE1 4DJX A Boltz-2 rank-0"
PARTITIONS = ("dgx-b200", "b200-mig90")


def read_json(path):
    return json.loads(path.read_bytes())


def digest(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def measure_only(reg):
    policy = reg.get("pilot_policy", "gated")
    if policy not in ("gated", "measure_only") or "direct_formal_plan_sha256" in reg:
        raise ValueError("Unsupported or obsolete pilot admission policy")
    if policy == "measure_only":
        plan = reg.get("pilot_plan_sha256")
        if reg.get("initial_arms") != ["rsi"] or not isinstance(plan, str) or not re.fullmatch("[0-9a-f]{64}", plan):
            raise ValueError("Pilot measurement requires a registered baseline plan and only the RSI initial arm")
        return True
    if "pilot_plan_sha256" in reg:
        raise ValueError("Pilot measurement plan requires the explicit measure_only policy")
    return False


def verify_measurement_plan(reg, plan):
    if measure_only(reg) and digest(plan) != reg["pilot_plan_sha256"]:
        raise ValueError("Pilot baseline plan file differs from the independent registration")


def read_registration(path, expected_sha256):
    raw = path.read_bytes()
    if hashlib.sha256(raw).hexdigest() != expected_sha256:
        raise ValueError("Private registration differs from its independently supplied SHA-256")
    reg = json.loads(raw)
    if (not isinstance(reg, dict) or reg.get("schema") != "bace1-round-registration-v1" or reg.get("round") != "r02"
            or reg.get("partition") not in PARTITIONS
            or not isinstance(reg.get("run_id"), str)
            or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]{0,127}", reg.get("run_id", ""))
            or reg["run_id"] == "20261128-v0001-mig90-r01"):
        raise ValueError("Invalid registered redraw round, partition or run ID")
    measure_only(reg)
    required = ["formal_sha256", "public_sha256", "pilot_sha256"]
    if any(not isinstance(reg.get(k), str) or not re.fullmatch("[0-9a-f]{64}", reg[k]) for k in required):
        raise ValueError("Registration lacks a valid SHA-256 for a registered dataset")
    return reg


def expected_configuration(registration, registration_sha256, original_judge_module, calibration_runtime_sha256=CALIBRATION_SHA256):
    judge = original_judge_module
    if (calibration_runtime_sha256 != CALIBRATION_SHA256 or digest(Path(judge.__file__)) != JUDGE_SHA256
            or digest(judge.LOCK_FILE) != LOCK_SHA256):
        raise ValueError("Original judge, environment lock or calibration helper differs")
    config = {"runner_sha256": digest(Path(__file__)), "lock_sha256": LOCK_SHA256, "run_id": registration["run_id"],
            "assets": judge.ASSETS, "models": judge.MODELS, "helpers": judge.HELPERS, "options": judge.OPTIONS,
            "round_registration_sha256": registration_sha256, "partition": registration["partition"],
            "calibration_runtime_sha256": CALIBRATION_SHA256, "frozen_judge_sha256": JUDGE_SHA256}
    if measure_only(registration):
        config.update(pilot_policy="measure_only", initial_arms=["rsi"], pilot_plan_sha256=registration["pilot_plan_sha256"])
    return config


def validate_hardware_identity(registration, environment):
    env, partition = environment, registration["partition"]
    name = r"(?:NVIDIA\s+)?B200(?:[- ](?:SXM\d+|180GB|HBM3E))*"
    if (env.get("gpu_family") != "B200" or env.get("slurm_partition") != partition
            or env.get("compute_capability") != [10, 0] or type(env.get("sm_count")) is not int
            or env["sm_count"] <= 0 or type(env.get("gpu_memory_bytes")) is not int):
        raise ValueError("Observed GPU differs from the registered B200 partition")
    mib = env["gpu_memory_bytes"] / 1024 ** 2
    if partition == "dgx-b200":
        if (not re.fullmatch(name, env.get("gpu", ""), re.I) or env.get("mig_profile") is not None
                or env.get("mig_mode") != "Disabled" or not 170000 <= mib <= 195000
                or not 170000 <= env.get("nvidia_smi_memory_mib", 0) <= 195000):
            raise ValueError("Expected a full B200 with MIG disabled")
    elif partition == "b200-mig90":
        shape = env.get("mig_profile", "")
        if (shape not in ("3g.90gb", "4g.90gb") or env.get("mig_mode") != "Enabled"
                or not 78000 <= mib <= 96000 or not re.fullmatch(name + "(?: MIG " + re.escape(shape) + ")?", env.get("gpu", ""), re.I)):
            raise ValueError("Expected a verified B200 90 GB MIG instance")
    else:
        raise ValueError("Unsupported partition")


def original_runtime(root):
    if digest(root / "SHA256SUMS") != ORIGINAL_SUMS:
        raise ValueError("Original Betty input checksum list differs")
    for entry in (root / "SHA256SUMS").read_text().splitlines():
        expected, name = entry.split("  ", 1)
        if name.startswith("input/") and digest(root / name) != expected:
            raise ValueError("Frozen input differs: " + name)
    runtime = root / "cache/bace1-linux-runtime-b8f840d8035d"
    python = runtime / "python/bin/python3.11"
    if Path(sys.executable).resolve() != python.resolve() or os.environ.get("BACE1_R02_ENV") != str(root):
        env = {k: v for k, v in os.environ.items() if not k.startswith("PYTHON")}
        env.update(BACE1_R02_ENV=str(root), PYTHONDONTWRITEBYTECODE="1", PYTHONNOUSERSITE="1",
                   PYTHONPATH=os.pathsep.join(str(runtime / n) for n in ("addon", "packages")),
                   HF_HUB_OFFLINE="1", WANDB_MODE="offline", WANDB_DISABLED="true", TMPDIR="/tmp", TEMP="/tmp", TMP="/tmp",
                   OMP_NUM_THREADS="1", MKL_NUM_THREADS="1", OPENBLAS_NUM_THREADS="1")
        os.execve(str(python), [str(python), "-u", str(Path(__file__).resolve()), *sys.argv[1:]], env)
    helper = HERE / "calibration_runtime.py"
    if digest(helper) != CALIBRATION_SHA256:
        raise ValueError("Packaged calibration helper differs from the validated full-B200 and IPC implementation")
    spec = importlib.util.spec_from_file_location("r02_calibration_runtime", helper)
    calibration = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(calibration)
    sys.path.insert(0, str(root / "input"))
    import run_judge_b200 as judge
    return judge, calibration


def csv_rows(path):
    with path.open(encoding="utf-8-sig", newline="") as f:
        return list(csv.DictReader(f))


def load_pools(args, reg, judge):
    from rdkit import Chem

    measure_only(reg)
    paths = {"formal": args.formal_pool, "public": args.public_pool, "pilot": args.pilot_pool}
    for stage, path in paths.items():
        if digest(path) != reg[stage + "_sha256"]:
            raise ValueError(f"Registered {stage} file has changed")
    # The historical loader has a hard-coded r01 pilot hash. Its formal branch applies the same
    # chemistry and ID checks with the registered 500-row cardinality.
    formal = judge.frozen.load_pool(args.formal_pool, "formal")
    pilot = csv_rows(args.pilot_pool)
    private_ids = {r["blind_id"] for r in pilot}
    private_keys = {r["inchikey"] for r in pilot}
    if len(pilot) != 100 or len(private_ids) != 100 or len(private_keys) != 100:
        raise ValueError("Expected exactly 100 distinct pilot IDs and structures")
    for row in pilot:
        mol = Chem.MolFromSmiles(row["canonical_smiles"])
        if (not row["blind_id"] or any(c.isspace() for c in row["blind_id"]) or not mol
                or Chem.MolToInchiKey(mol) != row["inchikey"] or row["inchikey"] == judge.frozen.EXCLUDED_0KQ):
            raise ValueError("Invalid pilot chemistry or blind ID")
    mapping = {r["blind_id"]: r["inchikey"] for r in formal}
    if private_ids.intersection(mapping) or private_keys.intersection(mapping.values()):
        raise ValueError("Pilot and formal molecules or blind IDs overlap")
    public = csv_rows(args.public_pool)
    if (len(public) != 500 or set(public[0]) != {"blind_id", "smiles"}
            or {row["blind_id"] for row in public} != set(mapping)):
        raise ValueError("Public pool must have exactly the registered 500 formal IDs")
    for row in public:
        mol = Chem.MolFromSmiles(row["smiles"])
        if not mol or Chem.MolToInchiKey(mol) != mapping[row["blind_id"]]:
            raise ValueError("Public molecule differs from its private identity")
    return pilot, formal


def validate_row(folder, row, assets, judge, read_receipt):
    frozen = judge.frozen
    final = read_receipt((folder / "final.json").read_bytes())
    history = frozen.attempt_history(folder, row["blind_id"], read_receipt)
    if not history or final != history[-1] or (final["status"] == frozen.FAIL and len(history) != 2):
        raise ValueError("Final receipt does not agree with its attempt history: " + str(folder))
    for completed, receipt in zip(sorted(folder.glob("launch-*/completed.json")), history, strict=True):
        launch = completed.parent
        if read_json(launch / "candidate.yaml") != frozen.candidate_input(assets, row["canonical_smiles"]):
            raise ValueError("Saved candidate differs from the registered molecule")
        if receipt["status"] != frozen.FAIL:
            audit = read_json(launch / "qc/audit.json")
            if (read_receipt((launch / "qc/receipt.json").read_bytes()) != receipt
                    or any(digest(launch / name) != audit["source_sha256"][name]
                           for name in ("candidate.yaml", "candidate_model_0.cif", "affinity_candidate.json"))):
                raise ValueError("Frozen QC or rank-0 artifacts differ")
            raw = read_json(launch / "affinity_candidate.json")
            if any(receipt[k] != raw[k] for k in ("affinity_pred_value", "affinity_probability_binary")):
                raise ValueError("Raw affinity differs from the final receipt")
    return final


def measure_pilot(roster, lines):
    from score_trace import score

    roster = list(roster)
    metrics, curve = score(lines)
    if (len(roster) != 100 or len(set(roster)) != 100 or metrics["duplicate_receipts"]
            or [entry["blind_id"] for entry in curve] != roster):
        raise ValueError("Pilot baseline requires exactly one final receipt per registered ID in roster order")
    rate = metrics["H"] / 100
    return dict(scope="pilot_baseline", admission="completion_only", pilot_n=100, H=metrics["H"],
                pilot_hit_rate=rate, p0=rate, technical_failure=metrics["technical_failure"], duplicate_receipts=0)


def score_with_baseline(lines, p0):
    from score_trace import score

    if p0 == 0:
        summary, curve = score(lines)
        summary["p0"] = 0.0
        return summary, curve
    return score(lines, p0=p0)


def admit_pilot(directory, rows, assets, reg, config, env, judge, read_receipt, check_pilot):
    frozen = judge.frozen
    manifest = read_json(directory / "manifest.json")
    roster = [r["blind_id"] for r in rows]
    if (manifest["stage"] != "pilot" or manifest["scope"] != SCOPE or "shard" in manifest
            or manifest["configuration"] != config or manifest["pool_sha256"] != reg["pilot_sha256"]
            or manifest["roster_sha256"] != frozen.roster_hash(roster) or (env is not None and manifest["environment"] != env)
            or (directory / "roster.txt").read_text().splitlines() != roster
            or read_json(directory / "completion.json") != frozen.completion_record(directory, len(rows))):
        raise ValueError("Historical pilot is incomplete or differs from this round, roster, hardware or judge")
    validate_hardware_identity(reg, manifest["environment"])
    lines = (directory / "receipts.jsonl").read_text(encoding="utf-8").splitlines()
    if measure_only(reg):
        report = measure_pilot(roster, lines)
        report_key, report_path = "pilot_summary_sha256", "pilot_summary.json"
        if report != read_json(directory / report_path):
            raise ValueError("Pilot baseline report differs from its verified receipts")
    else:
        report = check_pilot(roster, lines)
        report_key, report_path = "pilot_gate_sha256", "pilot_gate.json"
        if report["decision"] != "release" or report["duplicate_receipts"] or report != read_json(directory / report_path):
            raise ValueError("Formal stage requires the original inclusive 5–15 hit release")
    for index, (row, line) in enumerate(zip(rows, lines, strict=True), 1):
        if read_receipt(line) != validate_row(directory / f"{index:03d}", row, assets, judge, read_receipt):
            raise ValueError("Pilot receipt stream differs from the saved artifacts")
    return report["p0"], {name: digest(directory / file) for name, file in (
        ("pilot_manifest_sha256", "manifest.json"), (report_key, report_path), ("pilot_receipts_sha256", "receipts.jsonl"))}


def purge_resource_receipts(folder, judge):
    # Boltz can catch CUDA OOM internally and return zero without output. An invalid
    # QC result from that launch must not consume a molecule's two scientific attempts.
    interrupted = False
    for complete in sorted(folder.glob("launch-*/completed.json")):
        if read_json(complete)["receipt"]["status"] != judge.frozen.FAIL:
            continue
        for name in ("boltz.log", "checker.log"):
            log = complete.parent / name
            if not log.is_file():
                continue
            with log.open("rb") as f:
                f.seek(max(0, log.stat().st_size - 65536))
                tail = f.read().decode(errors="replace").lower()
            if any(marker in tail for marker in (*judge.frozen.RESOURCE_MARKERS, "af_unix path too long")):
                complete.rename(complete.with_name("resource_failure.json"))
                interrupted = True
                break
    final = folder / "final.json"
    if (final.is_file() and read_json(final)["status"] == judge.frozen.FAIL and any(folder.glob("launch-*/resource_failure.json"))
            and len(list(folder.glob("launch-*/completed.json"))) < 2):
        # Preserve the invalid intermediate record, including across an interrupted cleanup.
        final.rename(folder / ("resource-final-" + str(len(list(folder.glob("launch-*")))) + ".json"))
        interrupted = True
    return interrupted


def run_stage(args, reg, config, environment, rows, pilot, judge):
    from check_pilot import check_pilot
    from score_trace import read_receipt

    measurement = measure_only(reg)
    frozen = judge.frozen
    output = args.output / reg["run_id"] / args.stage
    stage_args = SimpleNamespace(output=output, stage=args.stage, assets=args.judge / "input", helpers=args.judge / "input",
                                 cache=args.judge / "cache/bace1-models-d226ad1912ed")
    roster = [r["blind_id"] for r in rows]
    identity = {"scope": SCOPE, "stage": args.stage, "pool_sha256": reg[args.stage + "_sha256"],
                "roster_sha256": frozen.roster_hash(roster), "environment": environment, "configuration": config}
    p0 = None
    if args.stage == "formal":
        p0, links = admit_pilot(output.parent / "pilot", pilot, stage_args.assets, reg, config, environment, judge, read_receipt, check_pilot)
        identity.update(links)
        if measurement:
            identity.update(admission="completion_only", p0=p0, initial_arms=["rsi"], pilot_plan_sha256=reg["pilot_plan_sha256"])
    output.mkdir(mode=0o700, exist_ok=True)
    judge.attach_checkpoint(output, identity)
    frozen.commit(output / "roster.txt", "\n".join(roster) + "\n")
    receipts, pending = {}, []
    for i, row in enumerate(rows, 1):
        folder = output / f"{i:03d}"
        purge_resource_receipts(folder, judge)
        if (folder / "final.json").is_file():
            receipts[i] = frozen.encode(validate_row(folder, row, stage_args.assets, judge, read_receipt))
        else:
            pending.append((i, row))

    def evaluate(item):
        i, row = item
        result = judge.evaluate_row(stage_args, i, row, read_receipt)
        interrupted = purge_resource_receipts(output / f"{i:03d}", judge)
        return None if interrupted and (result is None or result["status"] == frozen.FAIL) else result

    def save():
        lines = [receipts[i] for i in sorted(receipts)]
        if lines:
            frozen.save_progress(output, lines, lambda rs: score_with_baseline(rs, p0))
        return lines

    pending = pending[:args.max_new]
    with ThreadPoolExecutor(max_workers=args.jobs) as workers:
        for start in range(0, len(pending), args.jobs):
            batch = pending[start:start + args.jobs]
            results = list(workers.map(evaluate, batch))
            for item, result in zip(batch, results, strict=True):
                if result is None and args.jobs > 1:
                    result = evaluate(item)
                if result is None:
                    save()
                    raise RuntimeError(f"Unresolved resource interruption at row {item[0]}; no technical outcome recorded")
                receipts[item[0]] = frozen.encode(validate_row(output / f"{item[0]:03d}", item[1], stage_args.assets, judge, read_receipt))
            save()
    lines = save()
    if len(lines) == len(rows):
        if args.stage == "pilot":
            report = measure_pilot(roster, lines) if measurement else check_pilot(roster, lines)
            report_path = "pilot_summary.json" if measurement else "pilot_gate.json"
            frozen.commit(output / report_path, frozen.encode(report) + "\n")
            print(report_path + " " + frozen.encode(report), flush=True)
        frozen.write_completion(output, len(rows))
    print(f"{args.stage}: {len(lines)}/{len(rows)} verified receipts", flush=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("judge", "registration", "pilot-pool", "formal-pool", "public-pool", "output"):
        parser.add_argument("--" + name, type=lambda p: Path(p).resolve(), required=True)
    parser.add_argument("--registration-sha256", required=True)
    parser.add_argument("--stage", choices=("pilot", "formal"), required=True)
    parser.add_argument("--preflight", action="store_true")
    parser.add_argument("--jobs", type=int, choices=range(1, 5))
    parser.add_argument("--max-new", type=int, help="Maximum number of pending rows to evaluate in this invocation")
    args = parser.parse_args()
    os.umask(0o077)
    reg = read_registration(args.registration, args.registration_sha256)
    verify_measurement_plan(reg, HERE / "r02-pilot-baseline.md")
    if not args.preflight and (not os.environ.get("SLURM_JOB_ID") or os.environ.get("SLURM_JOB_PARTITION") != reg["partition"]):
        parser.error("GPU job must run on the preregistered partition")
    args.jobs = args.jobs or (4 if reg["partition"] == "dgx-b200" else 2)
    if args.max_new is not None and args.max_new < 1:
        parser.error("--max-new must be positive")
    if args.output == args.judge or args.judge in args.output.parents:
        parser.error("Use a dedicated redraw output tree outside the original judge")
    judge, calibration = original_runtime(args.judge)
    config = expected_configuration(reg, args.registration_sha256, judge)
    with tempfile.TemporaryDirectory(dir="/tmp", prefix="br-") as tmp:
        os.environ.update(TMPDIR=tmp, TEMP=tmp, TMP=tmp, XDG_CACHE_HOME=tmp + "/cache", MPLCONFIGDIR=tmp + "/mpl")
        tempfile.tempdir = tmp
        ipc = calibration.check_ipc(tmp)
        pilot, formal = load_pools(args, reg, judge)
        models = args.judge / "cache/bace1-models-d226ad1912ed"
        run_dir = args.output / reg["run_id"]
        if args.preflight:
            calibration.verify_model_cache(models, judge)
            if args.stage == "formal":
                from check_pilot import check_pilot
                from score_trace import read_receipt
                admit_pilot(run_dir / "pilot", pilot, args.judge / "input", reg, config, None, judge, read_receipt, check_pilot)
            print(f"CPU preflight passed: 100 registered pilot molecules, 500 formal, verified public structures, "
                  f"{reg['partition']}, {reg.get('pilot_policy', 'gated')}, {args.stage}", flush=True)
            return
        import fcntl
        import torch
        run_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
        if run_dir.stat().st_mode & 0o077:
            raise ValueError("Redraw output run directory must be private, mode 0700")
        with (run_dir / ".judge.lock").open("a") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            if reg["partition"] == "dgx-b200":
                env = calibration.verify_full_environment(models, judge, torch)
                device = env.pop("gpu_uuid")
            else:
                env = judge.verify_environment(SimpleNamespace(assets=args.judge / "input", helpers=args.judge / "input", cache=models))
                device = "MIG-" + judge.cuda_instance_uuid()
            validate_hardware_identity(reg, env)
            subprocess.run([sys.executable, "-c", "from boltz.main import cli; from boltz.data.parse.schema import standardize; "
                            "from rdkit import Chem; from scipy.spatial.distance import cdist; from posebusters import PoseBusters; import gemmi,yaml"],
                           check=True)
            allocation = {"job_id": os.environ["SLURM_JOB_ID"], "stage": args.stage, "device_uuid": device,
                          "environment": env, "registration_sha256": args.registration_sha256, "ipc": ipc, "utc": judge.frozen.utc()}
            evidence = run_dir / "allocations"
            evidence.mkdir(exist_ok=True)
            judge.frozen.commit(evidence / f"{args.stage}-{os.environ['SLURM_JOB_ID']}.json", judge.frozen.encode(allocation) + "\n")
            run_stage(args, reg, config, env, pilot if args.stage == "pilot" else formal, pilot, judge)


if __name__ == "__main__":
    main()
