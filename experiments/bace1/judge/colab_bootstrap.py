"""Bootstrap a BACE1 private A100 evaluator entirely from frozen file bundles."""

import hashlib
import json
import os
from pathlib import Path, PurePosixPath
import signal
import shutil
import subprocess
import tarfile
import tempfile
import zipfile


def sha256(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def check_hash(path, expected):
    if not path.is_file() or sha256(path) != expected:
        raise ValueError(f"Missing file or frozen SHA-256 mismatch: {path}")


def extract_tar(path, destination, names):
    seen = set()
    with tarfile.open(path, "r|*") as archive:
        for member in archive:
            relative = PurePosixPath(member.name)
            if (relative.is_absolute() or not relative.parts or relative.parts[0] not in names or
                    ".." in relative.parts or "\\" in member.name or relative in seen or
                    not (member.isfile() or member.isdir())):
                raise ValueError(f"Unexpected tar member: {member.name!r}")
            seen.add(relative)
            target = destination.joinpath(*relative.parts)
            if member.isdir():
                target.mkdir(parents=True, exist_ok=True)
            else:
                target.parent.mkdir(parents=True, exist_ok=True)
                with archive.extractfile(member) as source, target.open("xb") as stream:
                    shutil.copyfileobj(source, stream, length=4 * 1024 * 1024)
                target.chmod(0o755 if member.mode & 0o111 else 0o644)


def stage_payload(path, cache, expected):
    target = cache / ("payload-" + expected[:12])
    with zipfile.ZipFile(path) as archive:
        manifest = json.loads(archive.read("payload-manifest.json"))
        hashes = manifest["files"]
        if (sorted(archive.namelist()) != sorted([*hashes, "payload-manifest.json"]) or
                any(PurePosixPath(name).name != name or "\\" in name for name in hashes)):
            raise ValueError("Unexpected payload members")
        if not target.exists():
            with tempfile.TemporaryDirectory(dir=cache) as folder:
                stage = Path(folder) / "verified"
                stage.mkdir()
                for name in hashes:
                    (stage / name).write_bytes(archive.read(name))
                for name, digest in hashes.items():
                    check_hash(stage / name, digest)
                stage.rename(target)
    for name, digest in hashes.items():
        check_hash(target / name, digest)
    return target


def stage_archive(path, cache, expected, members):
    target = cache / (path.name.split(".")[0] + "-" + expected[:12])
    if target.exists():
        return target
    with tempfile.TemporaryDirectory(dir=cache) as folder:
        stage = Path(folder) / "verified"
        stage.mkdir()
        extract_tar(path, stage, members)
        stage.rename(target)
    return target


def prepare_dictionary(models, expected):
    dictionary = models / "mols"
    marker = dictionary / ".rsi-verified-sha256"
    if marker.is_file() and marker.read_text().strip() == expected:
        return
    if dictionary.exists():
        raise ValueError(f"Partial or mismatched model dictionary at {dictionary}")
    with tempfile.TemporaryDirectory(dir=models) as folder:
        stage = Path(folder)
        extract_tar(models / "mols.tar", stage, {"mols"})
        candidate = stage / "mols"
        for name in ("ALA.pkl", "ASP.pkl"):
            if not (candidate / name).is_file():
                raise ValueError(f"Expected model dictionary entry {name}")
        (candidate / marker.name).write_text(expected + "\n")
        candidate.rename(dictionary)


def run_process(command, env):
    with subprocess.Popen(command, env=env, start_new_session=True) as process:
        try:
            result = process.wait()
        except KeyboardInterrupt:
            os.killpg(process.pid, signal.SIGINT)
            process.wait()
            raise
    if result:
        raise subprocess.CalledProcessError(result, command)


def main(*, bundle_root, checkpoint_root, hashes, stage, formal_csv, formal_sha256,
         jobs, shard_index, shard_count, max_new, pilot_checkpoint, merge_only):
    names = ("bace1-judge-payload.zip", "bace1-linux-runtime.tar.gz", "bace1-models.tar")
    if stage not in ("pilot", "formal") or not formal_sha256 and stage == "formal":
        raise ValueError("Formal mode requires the frozen formal CSV and its SHA-256")
    cache = Path("/content/rsi-bace1-offline-cache")
    cache.mkdir(exist_ok=True)
    for name in names[:1] if merge_only else names:
        print(f"Checking SHA-256 {name}", flush=True)
        check_hash(bundle_root / name, hashes[name])
    payload = stage_payload(bundle_root / names[0], cache, hashes[names[0]])
    checkpoints = checkpoint_root / stage
    if merge_only:
        if shard_count <= 1:
            raise ValueError("A single-worker checkpoint is already canonical")
        import sys
        workers = [checkpoints.with_name(f"{stage}-shard-{index:03d}-of-{shard_count:03d}")
                   for index in range(shard_count)]
        pool = payload / "pilot_batch_01.csv" if stage == "pilot" else Path(formal_csv).expanduser()
        merge = [sys.executable, str(payload / "merge_shards.py"), "--pool", str(pool),
                 "--output", str(checkpoints)]
        if stage == "formal":
            check_hash(pool, formal_sha256.lower())
            merge.extend(["--pilot-output", str(pilot_checkpoint or checkpoint_root / "pilot")])
        run_process([*merge, *map(str, workers)], os.environ.copy())
        return
    runtime = stage_archive(bundle_root / names[1], cache, hashes[names[1]], {"python", "packages", "addon"})
    models = stage_archive(bundle_root / names[2], cache, hashes[names[2]],
                           {"boltz2_aff.ckpt", "boltz2_conf.ckpt", "mols.tar"})
    lock = json.loads((payload / "environment-lock.json").read_text(encoding="utf-8"))
    for name, expected in lock["models"].items():
        check_hash(models / name, expected)
    prepare_dictionary(models, lock["models"]["mols.tar"])
    pilot_pool = payload / "pilot_batch_01.csv"
    pool = pilot_pool if stage == "pilot" else Path(formal_csv).expanduser()
    pool_sha = lock["pilot_csv_sha256"] if stage == "pilot" else formal_sha256.lower()
    check_hash(pool, pool_sha)
    out = checkpoints if shard_count == 1 else checkpoints.with_name(
        f"{stage}-shard-{shard_index:03d}-of-{shard_count:03d}")
    python = runtime / "python" / "bin" / "python3.11"
    env = {key: value for key, value in os.environ.items() if not key.startswith("PYTHON")}
    env.update(PYTHONNOUSERSITE="1", PYTHONDONTWRITEBYTECODE="1",
               PYTHONPATH=os.pathsep.join(str(runtime / name) for name in ("addon", "packages")),
               HF_HUB_OFFLINE="1", WANDB_MODE="offline", WANDB_DISABLED="true",
               OMP_NUM_THREADS="1", MKL_NUM_THREADS="1", OPENBLAS_NUM_THREADS="1")
    cmd = [str(python), "-u", str(payload / "run_judge.py"), "--stage", stage, "--pool", str(pool),
           "--pool-sha256", pool_sha, "--assets", str(payload), "--helpers", str(payload),
           "--cache", str(models), "--output", str(out), "--jobs", str(jobs),
           "--shard-index", str(shard_index), "--shard-count", str(shard_count)]
    if max_new:
        cmd.extend(["--max-new", str(max_new)])
    if stage == "formal":
        cmd.extend(["--pilot-pool", str(pilot_pool), "--pilot-output", str(pilot_checkpoint or checkpoint_root / "pilot")])
    run_process(cmd, env)
    print(f"Evaluator-only checkpoint: {out}", flush=True)
