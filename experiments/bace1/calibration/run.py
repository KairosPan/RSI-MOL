"""Run the ordered BACE1 calibration panel once, within an existing Betty allocation."""

import argparse
from concurrent.futures import ThreadPoolExecutor, wait, FIRST_COMPLETED
import csv
import hashlib
import json
import os
from pathlib import Path
import platform
import re
import shutil
import signal
import subprocess
import sys
import tempfile
from threading import Event
import time
from types import SimpleNamespace


PILOT = "20261128-v0001-mig90-r01"
SUMS = "013011b5d176d9d7db413e9b59d50831451b9528d096f614a1998565cfb19376"
RUNTIME = "bace1-linux-runtime-b8f840d8035d"
MODELS = "bace1-models-d226ad1912ed"
FILES = ("candidate.yaml", "candidate_model_0.cif", "affinity_candidate.json")
IPC_ERROR = b"af_unix path too long"
ORIGINAL_RUNNER = "dccb9593e07be1954e992dd24cbdcbcf8c428baff7d5484d9fb63640373a281a"
IPC_REPAIR_RUNNER = "e05139943f481de83be8d9924190be5a85efdc60cb3d5d8f61c40d0551d5358a"


def sha(path):
    with path.open("rb") as stream:
        digest = hashlib.sha256()
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def read(path):
    return json.loads(path.read_bytes())


def write(path, data):
    tmp = path.with_suffix(path.suffix + ".part")
    tmp.write_text(json.dumps(data, ensure_ascii=False, allow_nan=False) + "\n", encoding="utf-8")
    os.replace(tmp, path)


def load_panel(path):
    with path.open(encoding="utf-8-sig", newline="") as stream:
        reader = csv.DictReader(stream)
        required = {"key", "smiles", "pilot_row", "role", "ic50_nm", "source"}
        if not required.issubset(reader.fieldnames or []):
            raise ValueError("Panel CSV is missing required columns")
        rows = list(reader)
    keys = set()
    pilot_rows = set()
    for row in rows:
        key, index = row["key"], row["pilot_row"].strip()
        if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,80}", key) or key in keys or not row["smiles"].strip():
            raise ValueError("Invalid or duplicate panel key, or empty SMILES")
        if index and (not index.isdecimal() or not 1 <= int(index) <= 100 or int(index) in pilot_rows):
            raise ValueError("Invalid or duplicate pilot row")
        keys.add(key)
        row["pilot_row"] = int(index) if index else None
        if index:
            pilot_rows.add(int(index))
    if not rows:
        raise ValueError("Panel has no molecules")
    return rows


def bootstrap(args):
    root = args.judge
    runtime = root / "cache" / RUNTIME
    python = runtime / "python/bin/python3.11"
    if sha(root / "SHA256SUMS") != SUMS:
        raise ValueError("Expected the original verified Betty B200 MIG90 judge kit")
    for line in (root / "SHA256SUMS").read_text().splitlines():
        digest, name = line.split("  ", 1)
        if name.startswith("input/") and sha(root / name) != digest:
            raise ValueError("Frozen input differs: " + name)
    partition = "dgx-b200" if args.full_b200 else "b200-mig90"
    if not (args.qc_only or args.preflight) and (not os.environ.get("SLURM_JOB_ID") or os.environ.get("SLURM_JOB_PARTITION") != partition):
        raise ValueError(f"Requires an active {partition} allocation")
    if args.output == root or any(p == args.output or p in args.output.parents
                                   for p in (root / "cache", root / "input", root / "runs" / PILOT)):
        raise ValueError("Output overlaps frozen source data")
    if Path(sys.executable).resolve() != python.resolve() or os.environ.get("BACE1_CAL_ENV") != str(args.output):
        scratch = args.output / ".work"
        if args.qc_only:
            if not (args.output / "manifest.json").is_file() or not scratch.is_dir():
                raise ValueError("CPU QC requires the results of this calibration run")
        elif not args.preflight:
            args.output.mkdir(mode=0o700, parents=True, exist_ok=False)
            scratch.mkdir(mode=0o700)
        env = {k: v for k, v in os.environ.items() if not k.startswith("PYTHON")}
        env.update(BACE1_CAL_ENV=str(args.output), PYTHONDONTWRITEBYTECODE="1", PYTHONNOUSERSITE="1",
                   PYTHONPATH=os.pathsep.join(str(runtime / n) for n in ("addon", "packages")),
                   HF_HUB_OFFLINE="1", WANDB_MODE="offline", WANDB_DISABLED="true",
                   OMP_NUM_THREADS="1", MKL_NUM_THREADS="1", OPENBLAS_NUM_THREADS="1")
        env.update(TMPDIR="/tmp", TMP="/tmp", TEMP="/tmp")
        os.execve(str(python), [str(python), "-u", str(Path(__file__).resolve()), *sys.argv[1:]], env)


def verify_model_cache(cache, judge):
    judge.frozen.verify(cache, judge.MODELS)
    dictionary = cache / "mols"
    if ((dictionary / ".rsi-verified-sha256").read_text().strip() != judge.MODELS["mols.tar"]
            or not all((dictionary / f"{aa}.pkl").is_file() for aa in ("ALA", "ASP"))):
        raise ValueError("Verified molecule dictionary has not been prepared")


def full_device_record(prop, cuda_uuid, smi_line):
    b200 = r"(?:NVIDIA\s+)?B200(?:[- ](?:SXM\d+|180GB|HBM3E))*"
    # The CUDA driver resolves ordinal zero after Slurm remapping. Physical GPU indices can differ.
    uuid = r"[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}"
    if not re.fullmatch(uuid, cuda_uuid, re.I):
        raise ValueError("CUDA driver returned an invalid GPU UUID")
    if re.fullmatch(r"(?:GPU-)?" + uuid, str(getattr(prop, "uuid", "")), re.I):
        if str(prop.uuid).lower().removeprefix("gpu-") != cuda_uuid.lower():
            raise ValueError("PyTorch and the CUDA driver identify different physical GPUs")
    name, parent, driver, mig, physical_mib = [s.strip() for s in smi_line.strip().split(",")]
    if (not re.fullmatch(b200, name, re.I) or not re.fullmatch(b200, prop.name.strip(), re.I)
            or parent.lower() != "gpu-" + cuda_uuid.lower() or mig.lower() != "disabled"
            or [prop.major, prop.minor] != [10, 0] or prop.multi_processor_count <= 0
            or not 170000 <= prop.total_memory / 1024**2 <= 195000
            or not 170000 <= float(physical_mib) <= 195000):
        raise ValueError(f"Expected a full B200 with disabled MIG: {prop.name}, {smi_line.strip()}")
    return {"gpu": prop.name, "gpu_family": "B200", "gpu_uuid": parent, "driver": driver,
            "mig_mode": mig, "mig_profile": None, "slurm_partition": "dgx-b200", "sm_count": prop.multi_processor_count,
            "compute_capability": [prop.major, prop.minor], "gpu_memory_bytes": prop.total_memory,
            "nvidia_smi_memory_mib": int(physical_mib)}


def verify_full_environment(cache, judge, torch):
    from importlib.metadata import version

    if os.environ["SLURM_JOB_PARTITION"] != "dgx-b200" or torch.cuda.device_count() != 1:
        raise ValueError("Expected exactly one visible CUDA device on dgx-b200")
    verify_model_cache(cache, judge)
    lock = read(judge.LOCK_FILE)
    env = {"versions": {pkg: version(pkg) for pkg in lock["packages"]}, "python": platform.python_version(),
           "architecture": platform.machine(), "libc": list(platform.libc_ver()), "system": platform.system(),
           "torch_build": str(torch.__version__), "torch_cuda": torch.version.cuda}
    if (env["system"] != "Linux" or env["versions"] != lock["packages"]
            or any(env[key] != lock[key] for key in ("python", "architecture", "torch_build", "torch_cuda"))
            or "sm_100" not in torch.cuda.get_arch_list()):
        raise ValueError("Frozen software, CUDA, or native SM100 PyTorch build differs")
    cuda_uuid = judge.cuda_instance_uuid()
    smi = subprocess.check_output(["nvidia-smi", "--id=GPU-" + cuda_uuid,
        "--query-gpu=name,uuid,driver_version,mig.mode.current,memory.total", "--format=csv,noheader,nounits"], text=True)
    env.update(full_device_record(torch.cuda.get_device_properties(0), cuda_uuid, smi))
    if (torch.ones(1, device="cuda") + 1).item() != 2:
        raise ValueError("Native SM100 CUDA test failed")
    print(f"Full B200 verified: {env['gpu_uuid']}, MIG {env['mig_mode']}, {env['nvidia_smi_memory_mib']} MiB", flush=True)
    return env


def read_probe_fd(wrapped):
    # detach() requests the descriptor from the parent over the resource_sharer socket.
    with os.fdopen(wrapped.detach(), "rb") as stream:
        if stream.read() != b"BACE1":
            raise ValueError("Unexpected data received through the transferred descriptor")


def probe_fd_transfer():
    import multiprocessing as mp
    from multiprocessing.reduction import DupFd

    read_fd, write_fd = os.pipe()
    with os.fdopen(write_fd, "wb") as writer:
        writer.write(b"BACE1")
    with os.fdopen(read_fd, "rb") as reader:
        wrapped = DupFd(reader.fileno())
    child = mp.get_context("fork").Process(target=read_probe_fd, args=(wrapped,))
    child.start()
    child.join(6)
    if child.is_alive():
        child.kill()
        child.join()
        raise TimeoutError("Timed out transferring a file descriptor")
    if child.exitcode != 0:
        raise RuntimeError(f"File descriptor recipient exited with {child.exitcode}")


def check_ipc(tmp):
    # Isolate multiprocessing's cached temporary directory and its listener lifetime.
    cmd = [sys.executable, "-c", "import runpy,sys; runpy.run_path(sys.argv[1])['probe_fd_transfer']()",
           str(Path(__file__).resolve())]
    subprocess.run(cmd, check=True, timeout=12)
    result = {"check": "multiprocessing.reduction.DupFd cross-process detach", "passed": True,
              "python": sys.version.split()[0], "tmpdir": tmp, "directory_mode": oct(os.stat(tmp).st_mode & 0o777)}
    print("IPC preflight " + json.dumps(result), flush=True)
    return result


def stop_group(proc):
    for sig in (signal.SIGTERM, signal.SIGKILL):
        try:
            os.killpg(proc.pid, sig)
        except ProcessLookupError:
            break
        if sig == signal.SIGTERM:
            try:
                proc.wait(timeout=2)
            except subprocess.TimeoutExpired:
                pass
    proc.wait()


class IPCFailure(RuntimeError):
    pass


def run_logged(cmd, folder, logfile, stop):
    if stop.is_set():
        raise IPCFailure("Another arm reported AF_UNIX path too long")
    with logfile.open("ab") as log, logfile.open("rb") as monitor:
        monitor.seek(0, os.SEEK_END)
        proc = subprocess.Popen(cmd, cwd=folder, stdout=log, stderr=subprocess.STDOUT, start_new_session=True)
        tail = b""
        try:
            while True:
                status = proc.poll()
                block = monitor.read(131072)
                if block:
                    data = tail + block.lower()
                    if IPC_ERROR in data:
                        stop.set()
                        raise IPCFailure(f"AF_UNIX path too long in {logfile}")
                    tail = data[-(len(IPC_ERROR) - 1):]
                if stop.is_set():
                    raise IPCFailure("Another arm reported AF_UNIX path too long")
                if block:
                    continue
                if status is not None:
                    if status:
                        raise subprocess.CalledProcessError(status, cmd)
                    return
                stop.wait(0.5)
        except BaseException:
            stop_group(proc)
            raise


def verify_pilot(root, judge, env, pool):
    pilot = root / "runs" / PILOT / "pilot"
    manifest = read(pilot / "manifest.json")
    frozen = judge.frozen
    config = {"runner_sha256": sha(Path(judge.__file__)), "lock_sha256": sha(judge.LOCK_FILE),
              "run_id": PILOT, "assets": judge.ASSETS, "models": judge.MODELS, "options": judge.OPTIONS,
              "helpers": judge.HELPERS}
    archived = manifest["environment"]
    lock = read(judge.LOCK_FILE)
    if (manifest["configuration"] != config or (env is not None and archived != env) or manifest["stage"] != "pilot"
            or not judge.gpu_policy_b200.environment_matches(lock["gpu_profile"], archived)
            or archived["versions"] != lock["packages"] or archived["torch_build"] != lock["torch_build"]
            or manifest["pool_sha256"] != frozen.POOL_SHA256
            or manifest["roster_sha256"] != frozen.roster_hash([row["blind_id"] for row in pool])
            or read(pilot / "completion.json") != frozen.completion_record(pilot, len(pool))):
        raise ValueError("Historical pilot manifest, environment or completion differs")
    return pilot


def validate_evidence(directory, receipt):
    audit = read(directory / "qc/audit.json")
    if (read(directory / "qc/receipt.json") != receipt or receipt["status"] == "技术失败"
            or any(sha(directory / name) != audit["source_sha256"].get(name) for name in FILES)):
        raise ValueError("QC, receipt or source hashes differ: " + str(directory))
    affinity = read(directory / "affinity_candidate.json")
    if any(affinity[key] != receipt[key] for key in ("affinity_pred_value", "affinity_probability_binary")):
        raise ValueError("Affinity evidence differs from receipt")


def check_prediction(args, folder, blind_id, stop=None):
    checker = [sys.executable, str(args.judge / "input/check_rank0.py"), "--input", str(folder / "candidate.yaml"),
               "--predictions", str(folder), "--blind-id", blind_id, "--audit-dir", str(folder / "qc")]
    run_logged(checker, folder, folder / "checker.log", stop if stop is not None else Event())
    receipt = read(folder / "qc/receipt.json")
    if receipt["blind_id"] != blind_id:
        raise ValueError("Frozen QC returned a different blind ID")
    validate_evidence(folder, receipt)
    write(folder / "receipt.json", receipt)


def finish_cpu_qc(args):
    manifest = read(args.output / "manifest.json")
    if (manifest["panel_sha256"] != sha(args.panel)
            or manifest["runner_sha256"] not in (sha(Path(__file__)), IPC_REPAIR_RUNNER, ORIGINAL_RUNNER)):
        raise ValueError("Calibration runner or panel differs from the original")
    for row in load_panel(args.panel):
        for mode in ("default", "potentials"):
            folder = args.output / row["key"] / mode
            if ((folder / "receipt.json").exists() or (folder / "failure.json").exists()
                    or not (folder / "prediction-complete.json").exists()):
                continue
            provenance = read(folder / "provenance.json")
            # Retain any partially written QC directory from the time-limited GPU job.
            if (folder / "qc").exists():
                (folder / "qc").rename(folder / ("qc-interrupted-" + str(time.time_ns())))
            check_prediction(args, folder, provenance["blind_id"])
    return 0


def copy_pilot(args, frozen, pilot, pool, lines, row, verify_only=False):
    idx = row["pilot_row"]
    old = pool[idx - 1]
    source = pilot / f"{idx:03d}"
    receipt = read(source / "final.json")
    if (receipt != json.loads(lines[idx - 1]) or receipt["blind_id"] != old["blind_id"]
            or row["smiles"] != old["canonical_smiles"]):
        raise ValueError(f"Panel row does not match frozen pilot row {idx}")
    matches = [p.parent for p in sorted(source.glob("launch-*/completed.json"))
               if read(p)["receipt"] == receipt]
    if not matches:
        raise ValueError(f"Missing original successful launch for row {idx}")
    launch = matches[-1]
    spec = frozen.candidate_input(args.judge / "input", row["smiles"])
    if read(launch / "candidate.yaml") != spec:
        raise ValueError("Pilot YAML differs from calibration input")
    validate_evidence(launch, receipt)
    if verify_only:
        return
    dest = args.output / row["key"] / "default"
    dest.mkdir(parents=True)
    write(dest / "started.json", {"source": "pilot", "pilot_row": idx})
    for name in FILES:
        shutil.copyfile(launch / name, dest / name)
    shutil.copytree(launch / "qc", dest / "qc")
    write(dest / "provenance.json", {"source": "pilot", "run_id": PILOT, "pilot_row": idx,
          "launch": launch.name, "blind_id": old["blind_id"], "options": frozen.OPTIONS})
    validate_evidence(dest, receipt)
    write(dest / "receipt.json", receipt)


def predict(args, frozen, cache, row, mode, blind_id, stop):
    folder = args.output / row["key"] / mode
    folder.mkdir(parents=True, exist_ok=False)
    started = time.monotonic()
    options = [*frozen.OPTIONS, *(["--use_potentials"] if mode == "potentials" else [])]
    write(folder / "started.json", {"utc": frozen.utc(), "mode": mode, "blind_id": blind_id})
    write(folder / "provenance.json", {"source": "calibration", "blind_id": blind_id,
          "mode": mode, "options": options, "job_id": os.environ["SLURM_JOB_ID"]})
    spec = frozen.candidate_input(args.judge / "input", row["smiles"])
    candidate = folder / "candidate.yaml"
    candidate.write_text(frozen.encode(spec), encoding="utf-8")
    (folder / "A.csv").symlink_to(args.judge / "input/A.csv")
    model = folder / "model"
    cmd = [sys.executable, "-c", "from boltz.main import cli; cli()", "predict", str(candidate),
           "--out_dir", str(model), "--cache", str(cache), *options]
    try:
        run_logged(cmd, folder, folder / "boltz.log", stop)
        pred = model / "boltz_results_candidate/predictions/candidate"
        for name in FILES[1:]:
            shutil.copyfile(pred / name, folder / name)
        write(folder / "prediction-complete.json", {"utc": frozen.utc(), "wall_seconds": time.monotonic() - started})
        check_prediction(args, folder, blind_id, stop)
        return True
    except (OSError, subprocess.CalledProcessError, KeyError, ValueError, IPCFailure) as error:
        write(folder / "failure.json", {"utc": frozen.utc(), "error": str(error), "wall_seconds": time.monotonic() - started,
              "infrastructure_stop": isinstance(error, IPCFailure)})
        return False


def run(args, ipc):
    if args.qc_only:
        return finish_cpu_qc(args)
    assets = args.judge / "input"
    sys.path.insert(0, str(assets))
    import run_judge_b200 as judge

    rows = load_panel(args.panel)
    frozen = judge.frozen
    pool = frozen.load_pool(assets / "pilot_batch_01.csv", "pilot")
    models = args.judge / "cache" / MODELS
    if args.preflight:
        from rdkit import Chem
        pilot = verify_pilot(args.judge, judge, None, pool)
        lines = (pilot / "receipts.jsonl").read_text(encoding="utf-8").splitlines()
        for row in rows:
            if Chem.MolFromSmiles(row["smiles"]) is None:
                raise ValueError("Invalid panel SMILES: " + row["key"])
            if row["pilot_row"]:
                copy_pilot(args, frozen, pilot, pool, lines, row, verify_only=True)
        historical_keys = [r["key"] for r in rows if r["pilot_row"]]
        if args.full_b200:
            verify_model_cache(models, judge)
            print(f"Full B200 CPU preflight passed: {len(rows)} rows, {2 * len(rows)} fresh arms, no reused defaults, "
                  f"archive identities verified {historical_keys}, ordered panel {[r['key'] for r in rows]}, "
                  f"panel {sha(args.panel)}", flush=True)
        else:
            print(f"CPU preflight passed: {len(rows)} rows, {len(historical_keys)} archive defaults, panel {sha(args.panel)}", flush=True)
        return 0
    import torch
    env = (verify_full_environment(models, judge, torch) if args.full_b200
           else judge.verify_environment(SimpleNamespace(assets=assets, helpers=assets, cache=models)))
    # Boltz may write additional files in its cache. Only expose verified dependencies by links.
    cache = args.output / ".work/model-cache"
    cache.mkdir()
    for name in (*judge.MODELS, "mols"):
        (cache / name).symlink_to(models / name, target_is_directory=name == "mols")
    pilot = verify_pilot(args.judge, judge, None if args.full_b200 else env, pool) if any(r["pilot_row"] for r in rows) else None
    lines = (pilot / "receipts.jsonl").read_text(encoding="utf-8").splitlines() if pilot else []
    shutil.copyfile(args.panel, args.output / "panel.csv")
    tasks = []
    for row in rows:
        modes = ["default", "potentials"]
        if row["pilot_row"]:
            copy_pilot(args, frozen, pilot, pool, lines, row, verify_only=args.full_b200)
            if not args.full_b200:
                modes = ["potentials"]
            blind_id = pool[row["pilot_row"] - 1]["blind_id"]
        else:
            blind_id = row["key"]
        tasks.extend((row, mode, blind_id) for mode in modes)
    write(args.output / "manifest.json", {"source_run": None if args.full_b200 else PILOT,
          "archive_identity_run": PILOT if pilot else None, "pilot_defaults_reused": not args.full_b200,
          "environment": env, "panel_sha256": sha(args.panel), "runner_sha256": sha(Path(__file__)),
          "pilot_manifest_sha256": sha(pilot / "manifest.json") if pilot else None,
          "options": frozen.OPTIONS, "jobs": args.jobs, "slurm_job_id": os.environ["SLURM_JOB_ID"], "ipc_preflight": ipc,
          "planned_new_arms": len(tasks), "arm_priority": [{"key": row["key"], "mode": mode} for row, mode, _ in tasks]})
    print(f"Planned {len(tasks)} new arms. Hardware: {env['gpu']}. Maximum concurrency: {args.jobs}.", flush=True)

    # The pilot established two concurrent single-molecule processes on this slice.
    # Admit additional work only after that pair has had time to allocate memory.
    running = {}
    last_launch = 0.0
    failures = 0
    stop = Event()
    with ThreadPoolExecutor(max_workers=args.jobs) as workers:
        while (tasks and not stop.is_set()) or running:
            if tasks and not stop.is_set() and len(running) < args.jobs:
                extra_slot = len(running) >= 2
                free = torch.cuda.mem_get_info()[0] if extra_slot else 0
                if not extra_slot or (time.monotonic() - last_launch >= 45 and free >= 36 * 1024 ** 3):
                    row, mode, blind_id = tasks.pop(0)
                    print(f"Starting {row['key']} {mode}", flush=True)
                    future = workers.submit(predict, args, frozen, cache, row, mode, blind_id, stop)
                    running[future] = (row["key"], mode)
                    last_launch = time.monotonic()
                    continue
            done, _ = wait(running, timeout=2, return_when=FIRST_COMPLETED)
            for future in done:
                key, mode = running.pop(future)
                ok = future.result()
                failures += int(not ok)
                print(f"Finished {key} {mode}: {'complete' if ok else 'failed'}", flush=True)
    write(args.output / "finished.json", {"utc": frozen.utc(), "failed_new_arms": failures, "unstarted_new_arms": len(tasks),
          "stop_reason": "AF_UNIX path too long" if stop.is_set() else None})
    return int(bool(failures))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--judge", type=Path, required=True)
    parser.add_argument("--panel", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--jobs", type=int, choices=(1, 2, 3, 4), default=None)
    parser.add_argument("--full-b200", action="store_true", help="Run both modes afresh on one unpartitioned Betty B200.")
    modes = parser.add_mutually_exclusive_group()
    modes.add_argument("--qc-only", action="store_true", help="Finish interrupted QC on already saved predictions using CPU.")
    modes.add_argument("--preflight", action="store_true", help="Validate the panel and original pilot evidence on CPU without writing output.")
    args = parser.parse_args()
    if args.jobs is None:
        args.jobs = 4 if args.full_b200 else 3
    if args.jobs == 4 and not args.full_b200:
        parser.error("Four workers require --full-b200")
    for name in ("judge", "panel", "output"):
        setattr(args, name, getattr(args, name).resolve())
    os.umask(0o077)
    bootstrap(args)
    with tempfile.TemporaryDirectory(dir="/tmp", prefix="bc-") as tmp:
        os.environ.update(TMPDIR=tmp, TMP=tmp, TEMP=tmp, XDG_CACHE_HOME=tmp + "/cache", MPLCONFIGDIR=tmp + "/mpl")
        return run(args, check_ipc(tmp))


if __name__ == "__main__":
    raise SystemExit(main())
