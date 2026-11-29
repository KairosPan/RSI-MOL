"""Run the frozen BACE1 judge on one Betty B200 MIG 90 GB slice."""

import argparse
from concurrent.futures import ThreadPoolExecutor
from functools import partial
from importlib.metadata import version
import json
import os
from pathlib import Path
import platform
import re
import subprocess
import sys

if __package__:
    from . import gpu_policy_b200, run_judge_l4 as frozen
else:
    import gpu_policy_b200
    import run_judge_l4 as frozen


HERE = Path(__file__).resolve().parent
LOCK_FILE = HERE / "environment-lock-b200-mig90.json"
ASSETS = frozen.ASSETS
MODELS = frozen.MODELS
OPTIONS = frozen.OPTIONS
HELPERS = {
    **frozen.HELPERS,
    "run_judge_l4.py": "b0cfc94aa041db6b03dad8d7377fcdba3379231687bb67172842ac039c41f052",
    "gpu_policy_b200.py": "66193784e003c0b353741852e6cde16d4030adae6264dc327dffbdacee32cd77",
}
POOL_HASHES = {
    "pilot": frozen.POOL_SHA256,
    "formal": "491c0beb867249a05005b9c1b8f8747be0906749523ae064802c12fbc43070c9",
}


def cuda_instance_uuid():
    """cuDeviceGetUuid_v2 identifies the visible compute instance if PyTorch exposed the parent UUID."""
    import ctypes
    from uuid import UUID

    cuda = ctypes.CDLL("libcuda.so.1")
    device = ctypes.c_int()
    uuid = (ctypes.c_ubyte * 16)()
    if (cuda.cuInit(0) or cuda.cuDeviceGet(ctypes.byref(device), 0)
            or cuda.cuDeviceGetUuid_v2(ctypes.byref(uuid), device)):
        raise RuntimeError("Could not identify CUDA device 0 via cuDeviceGetUuid_v2")
    return str(UUID(bytes=bytes(uuid)))


def verify_environment(args):
    import torch

    frozen.verify(args.assets, ASSETS)
    frozen.verify(args.helpers, HELPERS)
    if args.helpers != HERE:
        frozen.verify(HERE, {name: HELPERS[name] for name in
                             ("run_judge_l4.py", "gpu_policy.py", "gpu_policy_b200.py")})
    frozen.verify(args.cache, MODELS)
    dictionary = args.cache / "mols"
    if ((dictionary / ".rsi-verified-sha256").read_text().strip() != MODELS["mols.tar"] or
            not all((dictionary / f"{aa}.pkl").is_file() for aa in ("ALA", "ASP"))):
        raise ValueError("Verified molecule dictionary has not been prepared")
    lock = json.loads(LOCK_FILE.read_bytes())
    partition = os.environ.get("SLURM_JOB_PARTITION")
    if partition != lock["gpu_profile"]["partition"] or torch.cuda.device_count() != 1:
        raise ValueError("Expected one visible CUDA device in Betty's b200-mig90 partition")
    gpu = torch.cuda.get_device_properties(0)
    capability = [gpu.major, gpu.minor]
    if not gpu_policy_b200.gpu_matches(lock["gpu_profile"], gpu.name, gpu.total_memory, capability):
        raise ValueError(f"Expected B200 MIG90, got {gpu.name}, {gpu.total_memory} bytes, SM {capability}")
    # Numeric, GPU-UUID and MIG-UUID Slurm masks refer to CUDA ordinal zero inside the job.
    # Resolve the actual CUDA device to its child entry; merely observing other MIGs is insufficient.
    listed = subprocess.check_output(["nvidia-smi", "-L"], text=True)
    instances = gpu_policy_b200.mig_devices(listed)
    raw = str(gpu.uuid).lower()
    cuda_uuid = raw.removeprefix("gpu-").removeprefix("mig-")
    if not re.fullmatch(gpu_policy_b200.UUID, cuda_uuid):
        raise ValueError("Unexpected PyTorch CUDA device UUID")
    if cuda_uuid not in instances:
        child = cuda_instance_uuid()
        if child not in instances or instances[child][0].lower() != "gpu-" + cuda_uuid:
            raise ValueError("CUDA device does not identify a listed B200 MIG instance")
        cuda_uuid = child
    parent_uuid, shape = instances[cuda_uuid]
    details = subprocess.check_output([
        "nvidia-smi", "--id=" + parent_uuid, "--query-gpu=uuid,driver_version,mig.mode.current",
        "--format=csv,noheader",
    ], text=True).strip()
    fields = [field.strip() for field in details.split(",")]
    if len(fields) != 3 or fields[0].lower() != parent_uuid.lower():
        raise ValueError("MIG parent UUID differs from its driver record")
    env = {
        "versions": {pkg: version(pkg) for pkg in lock["packages"]},
        "torch_cuda": torch.version.cuda, "torch_build": str(torch.__version__),
        "gpu": gpu.name, "gpu_family": "B200", "gpu_memory_bytes": gpu.total_memory,
        "compute_capability": capability, "driver": fields[1], "mig_mode": fields[2],
        "slurm_partition": partition, "mig_profile": shape, "sm_count": gpu.multi_processor_count,
        "python": platform.python_version(), "system": platform.system(),
        "architecture": platform.machine(), "libc": list(platform.libc_ver()),
    }
    if not gpu_policy_b200.environment_matches(lock["gpu_profile"], env):
        raise ValueError("Assigned B200 partition, parent MIG state or slice shape differs from the MIG90 lock")
    if (env["versions"] != lock["packages"] or env["torch_cuda"] != lock["torch_cuda"]
            or env["torch_build"] != lock["torch_build"] or env["python"] != lock["python"]
            or env["architecture"] != lock["architecture"] or env["system"] != "Linux"):
        raise ValueError("Runtime differs from the frozen B200 environment")
    if "sm_100" not in torch.cuda.get_arch_list() or (torch.ones(1, device="cuda") + 1).item() != 2:
        raise ValueError("PyTorch cannot execute its native sm_100 build on the allocated B200")
    print(f"B200 MIG {shape} verified: MIG-{cuda_uuid}, driver {fields[1]}, CUDA {env['torch_cuda']}", flush=True)
    return env


def attach_checkpoint(output, identity):
    marker = output / "manifest.json"
    if marker.exists():
        if json.loads(marker.read_bytes()) != identity:
            raise ValueError("Checkpoint belongs to a different run, judge, environment or candidate pool")
    elif any(output.iterdir()):
        raise ValueError("A nonempty checkpoint directory needs its original manifest")
    else:
        frozen.commit(marker, frozen.encode(identity) + "\n")


INFRA_ERRORS = re.compile(
    r"ModuleNotFoundError:|ImportError: (?:cannot import name|lib\S+)|undefined symbol:|"
    r"(?:GLIBC(?:XX)?|CXXABI)_[\d.]+['`]? not found|error while loading shared libraries|"
    r"no kernel image is available|invalid device function|no suitable kernel image|"
    r"CUDA error: (?:initialization error|system not yet initialized)|"
    r"no space left on device|disk quota exceeded",
    re.IGNORECASE,
)


def check_technical_attempt(directory):
    """Keep failures of the runtime out of the chemical failure/retry count."""
    completed = directory / "completed.json"
    record = json.loads(completed.read_bytes())
    if record["receipt"]["status"] != frozen.FAIL:
        return
    for name in ("boltz.log", "checker.log", "qc/audit.json"):
        log = directory / name
        if not log.is_file():
            continue
        with log.open("rb") as stream:
            stream.seek(max(0, log.stat().st_size - 65536))
            match = INFRA_ERRORS.search(stream.read().decode(errors="replace"))
        if match:
            completed.rename(directory / "infrastructure_failure.json")
            raise RuntimeError(f"Judge runtime failed ({match.group(0)}); see {log}")


def evaluate_row(args, index, row, read_receipt):
    directory = args.output / f"{index:03d}"
    directory.mkdir(exist_ok=True)
    launches = sorted(directory.glob("launch-*"))
    # A preemption may occur after the frozen worker wrote its record but before classification.
    for previous in launches:
        if (previous / "completed.json").is_file():
            check_technical_attempt(previous)
    history = frozen.attempt_history(directory, row["blind_id"], read_receipt)
    while len(history) < 2 and (not history or history[-1]["status"] == frozen.FAIL):
        launch = directory / f"launch-{len(launches) + 1:04d}"
        launch.mkdir()
        launches.append(launch)
        print(f"{args.stage} row {index}, attempt {len(history) + 1}: {frozen.utc()}", flush=True)
        receipt = frozen.attempt(args, row, launch, read_receipt)
        if receipt is None:
            return None
        check_technical_attempt(launch)
        history.append(receipt)
    final = history[-1]
    if final["blind_id"] != row["blind_id"]:
        raise ValueError(f"Unexpected receipt at row {index}")
    frozen.commit(directory / "final.json", frozen.encode(final) + "\n")
    return final


def run(args):
    expected = POOL_HASHES[args.stage]
    if args.pool_sha256 not in (None, expected) or frozen.digest(args.pool) != expected:
        raise ValueError(f"Pool differs from the registered {args.stage} CSV")
    if args.stage == "formal" and frozen.digest(args.pilot_pool) != POOL_HASHES["pilot"]:
        raise ValueError("Pilot pool differs from the registered CSV")
    env = verify_environment(args)
    # Exercise both subprocess import paths before any molecule can acquire a technical receipt.
    subprocess.run([sys.executable, "-c",
                    "from boltz.main import cli; from boltz.data.parse.schema import standardize; "
                    "from rdkit import Chem; from scipy.spatial.distance import cdist; "
                    "from posebusters import PoseBusters; import gemmi, yaml"], check=True)
    sys.path.insert(0, str(args.helpers))
    from check_pilot import check_pilot
    from score_trace import read_receipt, score

    rows = frozen.load_pool(args.pool, args.stage)
    roster = [row["blind_id"] for row in rows]
    identity = {
        "scope": "P2 BACE1 4DJX A Boltz-2 rank-0", "stage": args.stage,
        "pool_sha256": expected, "roster_sha256": frozen.roster_hash(roster), "environment": env,
        "configuration": {
            "runner_sha256": frozen.digest(Path(__file__)), "lock_sha256": frozen.digest(LOCK_FILE),
            "run_id": args.run_id, "assets": ASSETS, "models": MODELS, "options": OPTIONS, "helpers": HELPERS,
        },
    }
    p0 = frozen.admit_formal(args, rows, identity, check_pilot) if args.stage == "formal" else None
    attach_checkpoint(args.output, identity)
    frozen.commit(args.output / "roster.txt", "\n".join(roster) + "\n")
    scorer = partial(score, p0=p0)
    receipts = {}
    pending = []
    for index, row in enumerate(rows, 1):
        final = args.output / f"{index:03d}" / "final.json"
        if final.exists():
            receipt = read_receipt(final.read_text(encoding="utf-8"))
            if receipt["blind_id"] != row["blind_id"]:
                raise ValueError(f"Checkpoint receipt differs from roster at row {index}")
            receipts[index] = frozen.encode(receipt)
        else:
            pending.append((index, row))
    pending = pending[:args.max_new]
    evaluate = partial(evaluate_row, args, read_receipt=read_receipt)
    with ThreadPoolExecutor(max_workers=args.jobs) as executor:
        for start in range(0, len(pending), args.jobs):
            batch = pending[start:start + args.jobs]
            futures = [executor.submit(evaluate, index, row) for index, row in batch]
            results = [future.result() for future in futures]
            for (index, row), receipt in zip(batch, results, strict=True):
                if receipt is None and args.jobs > 1:
                    receipt = evaluate(index, row)
                if receipt is None:
                    raise RuntimeError(f"Incomplete after resource interruption at row {index}")
                receipts[index] = frozen.encode(receipt)
            frozen.save_progress(args.output, [receipts[i] for i in sorted(receipts)], scorer)
    lines = [receipts[i] for i in sorted(receipts)]
    if lines:
        frozen.save_progress(args.output, lines, scorer)
    print(f"{args.stage} checkpoint: {len(lines)}/{len(rows)}", flush=True)
    if len(lines) == len(rows):
        frozen.write_completion(args.output, len(rows))
        if args.stage == "pilot":
            gate = check_pilot(roster, lines)
            frozen.commit(args.output / "pilot_gate.json", frozen.encode(gate) + "\n")
            print("PILOT GATE " + frozen.encode(gate), flush=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("assets", "cache", "helpers", "pool", "output", "pilot-output", "pilot-pool"):
        parser.add_argument("--" + name, type=lambda value: Path(value).resolve(),
                            required=name not in ("pilot-output", "pilot-pool"))
    parser.add_argument("--stage", choices=tuple(POOL_HASHES), required=True)
    parser.add_argument("--pool-sha256")
    parser.add_argument("--run-id", required=True)
    parser.add_argument("--max-new", type=int)
    parser.add_argument("--jobs", type=int, choices=range(1, 5), default=2)
    args = parser.parse_args()
    if not re.fullmatch(r"[A-Za-z0-9_.-]{1,128}", args.run_id):
        parser.error("--run-id must be a stable run identifier of 1–128 letters, digits, dots, dashes or underscores")
    if args.stage == "formal" and (not args.pilot_pool or not args.pilot_output):
        parser.error("formal mode requires --pilot-pool and --pilot-output")
    if args.max_new is not None and args.max_new < 1:
        parser.error("--max-new must be positive")
    import fcntl

    args.output.mkdir(parents=True, exist_ok=True)
    # The checkpoint and its lock live on the same shared filesystem across Slurm allocations.
    with (args.output.parent / f".{args.output.name}.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        run(args)


if __name__ == "__main__":
    main()
