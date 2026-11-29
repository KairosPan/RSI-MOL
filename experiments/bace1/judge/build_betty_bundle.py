"""Build the evaluator-only Betty kit from the frozen private inputs."""

import argparse
import hashlib
import io
import json
from pathlib import Path
import subprocess
import tempfile
import zipfile


HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[2]
SEALED = ROOT / "sealed" / "bace1"
PARENT = "bace1-judge-l4-payload.zip"
PARENT_SHA = "3e464b642a87097fa67d7877c24640168e433d2a62a38cb372240f2862641958"
FORMAL_SHA = "491c0beb867249a05005b9c1b8f8747be0906749523ae064802c12fbc43070c9"
V0001_COMMIT = "57c671568047f7f4483bb78494a9ad79795452ae"


def sha(data):
    return hashlib.sha256(data).hexdigest()


def frozen(path, expected):
    data = path.read_bytes()
    if sha(data) != expected:
        raise ValueError(f"Frozen checksum differs for {path.name}")
    return data


def build(output):
    commit = subprocess.check_output(["git", f"--git-dir={ROOT / 'versions' / 'lab.git'}",
                                      "rev-parse", "refs/tags/V0001^{commit}"], text=True).strip()
    if commit != V0001_COMMIT:
        raise ValueError("Version V0001 differs from the registered baseline")
    members = {}
    with zipfile.ZipFile(io.BytesIO(frozen(SEALED / 'judge' / PARENT, PARENT_SHA))) as parent:
        for name in ("0kq.yaml", "A.csv", "pilot_batch_01.csv", "run_judge.py", "gpu_policy.py",
                     "check_pilot.py", "score_trace.py", "check_rank0.py"):
            destination = "run_judge_l4.py" if name == "run_judge.py" else name
            members[f"input/{destination}"] = parent.read(name)
    members["input/formal.csv"] = frozen(SEALED / "formal" / "formal.csv", FORMAL_SHA)
    for name in ("run_judge_b200.py", "environment-lock-b200-mig90.json", "gpu_policy_b200.py"):
        members[f"input/{name}"] = (HERE / name).read_bytes()
    for name in ("colab_bootstrap.py", "betty_b200.py", "betty_b200.sbatch"):
        members[name] = (HERE / name).read_bytes()
    members["reassemble_transfer.py"] = frozen(HERE / "reassemble_transfer.py",
        "865c03c4ed6cc0333680870a588ac73d7272bf884fe0e38a15294c8ad8609d9f")
    members["transfer-parts-v1/transfer-manifest.json"] = frozen(
        SEALED / "judge" / "transfer-parts-96m" / "transfer-manifest.json",
        "5ee4d00e2bdce1a6e800d581a08e7c554b3b272b4531c0299ffeaa6e2294b438")
    for name, data in members.items():
        if name.endswith(".py"):
            compile(data, name, "exec")
    lock = json.loads(members["input/environment-lock-b200-mig90.json"])
    registered_archives = json.loads((HERE / "l4_launch_preparation_receipt.json").read_bytes())["bundle_sha256"]
    if lock["archives"] != {n: d for n, d in registered_archives.items() if n != PARENT}:
        raise ValueError("Large archives differ between the frozen L4 and B200 locks")
    for name, expected in lock["archives"].items():
        with (SEALED / "judge" / name).open("rb") as stream:
            if hashlib.file_digest(stream, "sha256").hexdigest() != expected:
                raise ValueError(f"Large archive differs: {name}")
    if sha(members["input/pilot_batch_01.csv"]) != lock["pilot_csv_sha256"]:
        raise ValueError("Frozen pilot differs from the B200 lock")
    provenance = {"agent_version": "V0001", "agent_commit": commit, "partition": "b200-mig90", "parent_payload_sha256": PARENT_SHA,
                  "pilot_csv_sha256": lock["pilot_csv_sha256"], "formal_csv_sha256": FORMAL_SHA}
    members["provenance.json"] = (json.dumps(provenance, indent=2) + "\n").encode()
    sums = {**lock["archives"], **{name: sha(data) for name, data in members.items()}}
    members["SHA256SUMS"] = "".join(f"{digest}  {name}\n" for name, digest in sorted(sums.items())).encode()
    output.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=output.parent) as staging:
        tmp = Path(staging) / "kit.zip"
        with zipfile.ZipFile(tmp, "w") as archive:
            for name, data in sorted(members.items()):
                item = zipfile.ZipInfo(name, (2026, 1, 1, 0, 0, 0))
                item.compress_type = zipfile.ZIP_DEFLATED
                archive.writestr(item, data)
        with zipfile.ZipFile(tmp) as archive:
            if archive.testzip() or any(archive.read(n) != data for n, data in members.items()):
                raise ValueError("Kit readback failed")
        digest = sha(tmp.read_bytes())
        if output.exists():
            if sha(output.read_bytes()) != digest:
                raise FileExistsError(f"Use a new output path for the changed kit: {output}")
        else:
            tmp.rename(output)
    print(f"{digest}  {output}")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, default=SEALED / "judge" / "bace1-v0001-b200-mig90-kit.zip")
    build(parser.parse_args().output)
