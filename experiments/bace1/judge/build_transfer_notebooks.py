"""Generate two transfer notebooks while preserving the frozen A100 notebook."""

import hashlib
import json
from pathlib import Path
from textwrap import indent


HERE = Path(__file__).resolve().parent


def code_cell(cell_id, source):
    compile(source, cell_id, "exec")
    return {
        "cell_type": "code", "id": cell_id, "metadata": {},
        "source": source.splitlines(keepends=True), "execution_count": None, "outputs": [],
    }


def main():
    source = (HERE / "reassemble_transfer.py").read_text(encoding="utf-8").rstrip()
    writer = (
        'RESUME_WRITER_ID = ""  #@param {type:"string"}\n'
        'writer_id = RESUME_WRITER_ID.strip() or globals().setdefault("REASSEMBLY_WRITER_ID", uuid.uuid4().hex)\n'
    )
    original_path = HERE / "bace1_a100_judge.ipynb"
    original = original_path.read_bytes()
    receipt = json.loads((HERE / "launch_preparation_receipt.json").read_bytes())
    if hashlib.sha256(original).hexdigest() != receipt["notebook_sha256"]:
        raise ValueError("Frozen A100 notebook differs from its preparation receipt")
    frozen = json.loads(original)
    if [cell["id"] for cell in frozen["cells"]] != ["intro", "settings", "bootstrap", "execute"]:
        raise ValueError("Frozen A100 notebook no longer has the expected cells")
    source_a100 = (
        "#@title 校验分卷并重组冻结归档\n" + source +
        "\n\n" + writer + "if not MERGE_ONLY:\n    reassemble(BUNDLE_ROOT, writer_id)\n"
    )
    transfer_cell = code_cell("reassemble-transfer", source_a100)
    # Insert at a byte boundary so the original metadata and cells are retained verbatim.
    anchor = b'    {\n      "cell_type": "code",\n      "id": "bootstrap",'
    if original.count(anchor) != 1:
        raise ValueError("Could not locate the byte boundary for the new transfer cell")
    offset = original.index(anchor)
    insertion = (indent(json.dumps(transfer_cell, ensure_ascii=False, indent=2), "    ") + ",\n").encode()
    combined = original[:offset] + insertion + original[offset:]
    candidate = json.loads(combined)
    del candidate["cells"][2]
    if candidate != frozen:
        raise ValueError("Insertion modified the original notebook's content")
    a100_path = HERE / "bace1_a100_from_parts.ipynb"
    a100_path.write_bytes(combined)

    intro = """# BACE1 裁判离线包 · CPU 分卷重组

在 Colab 选择 CPU 运行时，将 `transfer-manifest.json` 和全部分卷放到评估者私有 Drive 的 `MyDrive/RSI-BACE1-Judge/transfer-parts-v1`，然后运行全部单元。分卷按照清单顺序流式重组到上一层目录。上传小包 `bace1-judge-payload.zip` 后，可打开冻结的 `bace1_a100_judge.ipynb` 启动裁判。

每个目录同时只运行一个重组 notebook。同一运行时中断后重新运行即可。若运行时终止，确认旧运行时停止后，将可能残留的 `.reassembly-writer.lock` 移到一旁，再把输出中记录的 ID 填入 `RESUME_WRITER_ID`，从已核验的完整分卷边界恢复。"""
    settings = """#@title 挂载评估者私有 Drive
from pathlib import Path
from google.colab import drive

drive.mount("/content/drive")
JUDGE_ROOT = Path("/content/drive/MyDrive/RSI-BACE1-Judge")
"""
    cpu = {
        "cells": [
            {"cell_type": "markdown", "id": "intro", "metadata": {},
             "source": intro.splitlines(keepends=True)},
            code_cell("settings", settings),
            code_cell("reassemble-transfer",
                      "#@title 校验分卷并重组冻结归档\n" + source + "\n\n" +
                      writer + "reassemble(JUDGE_ROOT, writer_id)\n"),
        ],
        "metadata": {"kernelspec": frozen["metadata"]["kernelspec"]},
        "nbformat": frozen["nbformat"], "nbformat_minor": frozen["nbformat_minor"],
    }
    cpu_path = HERE / "bace1_reassemble_transfer.ipynb"
    cpu_path.write_text(json.dumps(cpu, ensure_ascii=False, indent=2) + "\n",
                        encoding="utf-8", newline="\n")

    for path in (cpu_path, a100_path):
        data = path.read_bytes()
        for cell in json.loads(data)["cells"]:
            if cell["cell_type"] == "code":
                compile("".join(cell["source"]), cell["id"], "exec")
        print(hashlib.sha256(data).hexdigest(), path.name)


if __name__ == "__main__":
    main()
