"""Freeze the Colab executable payload and generate its portable launch notebook."""

import argparse
import hashlib
import json
from pathlib import Path
import zipfile

import run_judge

HERE = Path(__file__).resolve().parent


def sha(data):
    return hashlib.sha256(data).hexdigest()


def json_bytes(value):
    return (json.dumps(value, ensure_ascii=False, indent=2) + "\n").encode()


def archive_hashes(directory):
    return {
        name: digest for digest, name in (
            line.split() for line in (directory / "SHA256SUMS").read_text().splitlines()
        )
    }


def make_payload(reference, output, locked_archives):
    frozen = json.loads((HERE / "environment-lock.json").read_text(encoding="utf-8"))
    frozen.update(torch_build="2.8.0+cu128", models=run_judge.MODELS, archives=locked_archives,
                  pilot_csv_sha256=run_judge.POOL_SHA256)
    lock = json_bytes(frozen)
    (HERE / "environment-lock.json").write_bytes(lock)
    members = {name: (HERE / name).read_bytes() for name in [
        "run_judge.py", "check_rank0.py", "check_pilot.py", "score_trace.py", "merge_shards.py",
        "colab_0kq_manifest.json", "construct.fasta", "target_qc.json", "0kq_crystal_qc.json",
    ]}
    for name, digest in run_judge.HELPERS.items():
        if sha(members[name]) != digest:
            raise ValueError(f"Frozen helper hash differs: {name}")
    members["environment-lock.json"] = lock
    evaluator = reference / "evaluator"
    with zipfile.ZipFile(evaluator / "colab_0kq_inputs.zip") as source:
        for name, digest in run_judge.ASSETS.items():
            data = source.read(name)
            if sha(data) != digest:
                raise ValueError(f"Frozen target input hash differs: {name}")
            members[name] = data
    pilot_root = evaluator / "pilot_01"
    pilot_manifest = json.loads((pilot_root / "manifest.json").read_bytes())
    for name, manifest_field in (("pilot_batch_01.csv", "pilot_csv_sha256"),
                                 ("roster.txt", "roster_sha256")):
        data = (pilot_root / name).read_bytes()
        if sha(data) != pilot_manifest[manifest_field]:
            raise ValueError(f"Frozen pilot input hash differs: {name}")
        members[name] = data
    if sha(members["pilot_batch_01.csv"]) != run_judge.POOL_SHA256:
        raise ValueError("Pilot input has diverged from the runner")
    members["pilot-preparation.json"] = (pilot_root / "manifest.json").read_bytes()
    manifest = {"scope": "private BACE1 evaluator payload",
                "files": {name: sha(data) for name, data in sorted(members.items())}}
    members["payload-manifest.json"] = json_bytes(manifest)
    path = output / "bace1-judge-payload.zip"
    with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED, compresslevel=6) as bundle:
        for name, data in sorted(members.items()):
            entry = zipfile.ZipInfo(name, date_time=(2026, 11, 28, 0, 0, 0))
            entry.compress_type = zipfile.ZIP_DEFLATED
            bundle.writestr(entry, data)
    return sha(path.read_bytes()), manifest


def cell(kind, text, cell_id):
    result = {"cell_type": kind, "id": cell_id, "metadata": {}, "source": text.splitlines(keepends=True)}
    if kind == "code":
        result.update(execution_count=None, outputs=[])
    return result


def make_notebook(hashes):
    instructions = """# 人源 BACE1 4DJX · A100 私有裁判

把三个离线包放在评估者专用 Google Drive 的 `MyDrive/RSI-BACE1-Judge`，在 Colab 选择 **A100** 并运行全部单元。首次挂载可能要求授权。单卡默认每次并行两个分子。先导冻结为 100 个分子。

使用多台 A100 时，在各自打开的笔记本副本中填写相同的 `SHARD_COUNT`，并从 `0` 起分别填入 `SHARD_INDEX`。显卡的具体型号、显存、驱动和软件栈必须一致。所有分片完成后，设 `MERGE_ONLY = True` 并运行全部单元。恢复时保留原分片数、索引和检查点目录。

正式阶段设 `STAGE = "formal"` 并填写 500 行的私有 CSV 与已冻结 SHA-256。通过先导的完整检查点须在默认位置，或在下方填写其路径。布置文件、检查点和原始回执均留在评估者侧。"""
    settings = """#@title BACE1 A100 裁判设置
from pathlib import Path

STAGE = "pilot"  #@param ["pilot", "formal"]
JOBS = 2  #@param {type:"integer"}
SHARD_COUNT = 1  #@param {type:"integer"}
SHARD_INDEX = 0  #@param {type:"integer"}
MAX_NEW = 0  #@param {type:"integer"}
MERGE_ONLY = False  #@param {type:"boolean"}
USE_PRIVATE_DRIVE = True  #@param {type:"boolean"}
FORMAL_CSV = ""  #@param {type:"string"}
FORMAL_SHA256 = ""  #@param {type:"string"}
PILOT_CHECKPOINT = ""  #@param {type:"string"}

if MAX_NEW < 0:
    raise ValueError("MAX_NEW must be nonnegative; 0 processes all pending rows")
if USE_PRIVATE_DRIVE:
    from google.colab import drive
    drive.mount("/content/drive")
    BUNDLE_ROOT = Path("/content/drive/MyDrive/RSI-BACE1-Judge")
else:
    BUNDLE_ROOT = Path("/content/RSI-BACE1-Judge")
CHECKPOINT_ROOT = BUNDLE_ROOT / "checkpoints"
"""
    call = """#@title 校验离线包并运行或合并检查点
import subprocess

if not MERGE_ONLY:
    card = subprocess.check_output(
        ["nvidia-smi", "--query-gpu=name,memory.total", "--format=csv,noheader,nounits"], text=True
    ).strip().splitlines()
    if len(card) != 1 or "A100" not in card[0] or int(card[0].rsplit(",", 1)[1]) < 38912:
        raise RuntimeError(f"Select a full NVIDIA A100 (40 GB or 80 GB) Colab runtime: {card}")
    print(card[0])

HASHES = """ + repr(hashes) + """
main(bundle_root=BUNDLE_ROOT, checkpoint_root=CHECKPOINT_ROOT, hashes=HASHES,
     stage=STAGE, formal_csv=FORMAL_CSV, formal_sha256=FORMAL_SHA256,
     jobs=JOBS, shard_index=SHARD_INDEX, shard_count=SHARD_COUNT, max_new=MAX_NEW,
     pilot_checkpoint=Path(PILOT_CHECKPOINT) if PILOT_CHECKPOINT else None, merge_only=MERGE_ONLY)
"""
    notebook = {"cells": [
        cell("markdown", instructions, "intro"), cell("code", settings, "settings"),
        cell("code", "#@title 裁判启动程序\n" + (HERE / "colab_bootstrap.py").read_text(encoding="utf-8"), "bootstrap"),
        cell("code", call, "execute"),
    ], "metadata": {"accelerator": "GPU", "gpuClass": "premium", "colab": {"gpuType": "A100"},
                    "kernelspec": {"display_name": "Python 3", "language": "python", "name": "python3"}},
        "nbformat": 4, "nbformat_minor": 5}
    for entry in notebook["cells"]:
        if entry["cell_type"] == "code":
            compile("".join(entry["source"]), entry["id"], "exec")
    destination = HERE / "bace1_a100_judge.ipynb"
    destination.write_bytes(json_bytes(notebook))
    return sha(destination.read_bytes())


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--reference", required=True, type=Path)
    parser.add_argument("--bundle-directory", required=True, type=Path)
    args = parser.parse_args()
    hashes = archive_hashes(args.bundle_directory)
    payload_hash, manifest = make_payload(args.reference, args.bundle_directory, hashes)
    bundles = {**hashes, "bace1-judge-payload.zip": payload_hash}
    notebook_hash = make_notebook(bundles)
    receipt = {
        "scope": "BACE1 4DJX A100 offline launch package preparation",
        "status": "not_launched",
        "notebook_sha256": notebook_hash,
        "bundle_sha256": bundles,
        "bundle_bytes": {name: (args.bundle_directory / name).stat().st_size for name in bundles},
        "payload_manifest": manifest,
    }
    (HERE / "launch_preparation_receipt.json").write_bytes(json_bytes(receipt))


if __name__ == "__main__":
    main()
