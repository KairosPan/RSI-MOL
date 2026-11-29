"""Run the verified BACE1 pilot and, only on release, its formal judge on Betty."""

import argparse
import fcntl
import json
import os
from pathlib import Path
import re
import subprocess

from colab_bootstrap import prepare_dictionary, stage_archive


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("run_id", help="Unique run ID. Reuse only to resume that same experiment.")
    parser.add_argument("jobs", nargs="?", type=int, default=2, choices=range(1, 5))
    parser.add_argument("--archives", type=Path, default=Path.cwd(), help="Directory containing the frozen runtime and model tarballs.")
    args = parser.parse_args()
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,127}", args.run_id):
        parser.error("Run ID must start with a letter or digit and contain only letters, digits, ._-.")
    if not os.environ.get("SLURM_JOB_ID") or os.environ.get("SLURM_JOB_PARTITION") != "b200-mig90":
        parser.error("Submit the batch script to the 90 GB B200 MIG partition b200-mig90")
    root = Path(__file__).resolve().parent
    if root.stat().st_mode & 0o077:
        parser.error("Use a private (mode 0700) evaluator directory")
    os.umask(0o077)
    cache = root / "cache"
    cache.mkdir(exist_ok=True)
    out = root / "runs" / args.run_id
    out.mkdir(parents=True, exist_ok=True)
    with (out / ".run.lock").open("a") as run_lock:
        fcntl.flock(run_lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        assets = root / "input"
        sums = (root / "SHA256SUMS").read_text().splitlines()
        archives = args.archives.resolve()
        archive_names = {"bace1-linux-runtime.tar.gz", "bace1-models.tar"}
        for folder, external in ((root, False), (archives, True)):
            lines = [line for line in sums if (line.partition("  ")[2] in archive_names) == external]
            subprocess.run(["sha256sum", "--strict", "--check", "-"], input="\n".join(lines) + "\n",
                           text=True, cwd=folder, check=True)
        lock = json.loads((assets / "environment-lock-b200-mig90.json").read_text())
        with (cache / ".stage.lock").open("a") as stage_lock:
            fcntl.flock(stage_lock, fcntl.LOCK_EX)
            runtime_name = "bace1-linux-runtime.tar.gz"
            model_name = "bace1-models.tar"
            runtime = stage_archive(archives / runtime_name, cache, lock["archives"][runtime_name],
                                    {"python", "packages", "addon"})
            models = stage_archive(archives / model_name, cache, lock["archives"][model_name], set(lock["models"]))
            prepare_dictionary(models, lock["models"]["mols.tar"])
        env = {k: v for k, v in os.environ.items() if not k.startswith("PYTHON")}
        env.update(PYTHONDONTWRITEBYTECODE="1", PYTHONNOUSERSITE="1",
                   PYTHONPATH=os.pathsep.join(str(runtime / n) for n in ("addon", "packages")),
                   HF_HUB_OFFLINE="1", WANDB_MODE="offline", WANDB_DISABLED="true",
                   OMP_NUM_THREADS="1", MKL_NUM_THREADS="1", OPENBLAS_NUM_THREADS="1")
        python = runtime / "python" / "bin" / "python3.11"
        common = [str(python), "-u", str(assets / "run_judge_b200.py"), "--assets", str(assets),
                  "--helpers", str(assets), "--cache", str(models), "--jobs", str(args.jobs),
                  "--run-id", args.run_id]
        pilot_pool = str(assets / "pilot_batch_01.csv")
        pilot = out / "pilot"
        subprocess.run([*common, "--stage", "pilot", "--pool", pilot_pool, "--pool-sha256",
                        lock["pilot_csv_sha256"], "--output", str(pilot)], env=env, check=True)
        gate = json.loads((pilot / "pilot_gate.json").read_text())
        if gate["decision"] == "redraw":
            print(f"Pilot stopped at preregistered gate: {gate['H']}/{gate['pilot_n']} hits.", flush=True)
            return
        if gate["decision"] != "release":
            raise ValueError("Unrecognized pilot decision")
        provenance = json.loads((root / "provenance.json").read_text())
        subprocess.run([*common, "--stage", "formal", "--pool", str(assets / "formal.csv"), "--pool-sha256",
                        provenance["formal_csv_sha256"], "--output", str(out / "formal"), "--pilot-pool",
                        pilot_pool, "--pilot-output", str(pilot)], env=env, check=True)


if __name__ == "__main__":
    main()
