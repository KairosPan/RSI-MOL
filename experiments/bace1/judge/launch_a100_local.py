"""Launch the frozen BACE1 pilot from native Colab Files uploads, without Drive."""

import argparse
import hashlib
import json
import os
from pathlib import Path
from subprocess import CalledProcessError
from uuid import uuid4


CONTENT = Path("/content")
ROOT = CONTENT / "RSI-BACE1-Judge"
NOTEBOOK = "bace1_a100_judge.ipynb"
REASSEMBLER = "reassemble_transfer.py"
PARTS = "transfer-parts-v1"
MANIFEST = "transfer-manifest.json"
FROZEN = {
    NOTEBOOK: "3b491cc07ca4f4dcf245babe177abb4813e6e15ed9bda018c2f2a3ccbf029ee2",
    REASSEMBLER: "865c03c4ed6cc0333680870a588ac73d7272bf884fe0e38a15294c8ad8609d9f",
    MANIFEST: "5ee4d00e2bdce1a6e800d581a08e7c554b3b272b4531c0299ffeaa6e2294b438",
}
ARCHIVE_BYTES = {"bace1-linux-runtime.tar.gz": 4265550768, "bace1-models.tar": 6204375040}


def frozen_read(path, name):
    data = path.read_bytes()
    if hashlib.sha256(data).hexdigest() != FROZEN[name]:
        raise ValueError(f"Frozen {name} SHA-256 mismatch: {path}")
    return data


def locate(name, *directories):
    for directory in directories:
        path = directory / name
        if path.is_file() and not path.is_symlink():
            return path
    raise FileNotFoundError(f"Missing {name} in: {', '.join(map(str, directories))}")


def load_notebook(path):
    cells = {
        cell["id"]: "".join(cell["source"])
        for cell in json.loads(frozen_read(path, NOTEBOOK))["cells"] if cell["cell_type"] == "code"
    }
    if list(cells) != ["settings", "bootstrap", "execute"]:
        raise ValueError("Unexpected code cells in the frozen notebook")
    for name, source in cells.items():
        compile(source, f"{NOTEBOOK}:{name}", "exec")
    return cells


def publish_link(source, target):
    if target.exists() or target.is_symlink():
        if not target.is_file() or target.is_symlink():
            raise ValueError(f"Expected a regular file: {target}")
        return
    os.link(source, target)


def stage_complete_archive(source, target, expected_bytes):
    if target.exists() or target.is_symlink():
        if not target.is_file() or target.is_symlink():
            raise ValueError(f"Expected a regular archive: {target}")
        observed = target.stat().st_size
        if observed == expected_bytes:
            return True
        saved = target.with_name(f"{target.name}.incomplete-{observed}-{uuid4().hex}")
        target.rename(saved)
        print(f"Preserved incomplete judge archive ({observed}/{expected_bytes} bytes): {saved}", flush=True)
    if source.is_file() and not source.is_symlink():
        observed = source.stat().st_size
        if observed == expected_bytes:
            publish_link(source, target)
            return True
        print(f"Skipping incomplete upload ({observed}/{expected_bytes} bytes): {source}", flush=True)
    return False


def stage_inputs(root, content, reassembler_path=None):
    root.mkdir(parents=True, exist_ok=True)
    payload = "bace1-judge-payload.zip"
    publish_link(locate(payload, root, content), root / payload)
    present = {
        name for name, size in ARCHIVE_BYTES.items()
        if stage_complete_archive(content / name, root / name, size)
    }
    if present == set(ARCHIVE_BYTES):
        # The frozen bootstrap verifies both complete archive hashes before use.
        return

    parts = root / PARTS
    parts.mkdir(exist_ok=True)
    search = (parts, content / PARTS, content / "transfer-parts-96m", content)
    manifest = locate(MANIFEST, *search)
    frozen_read(manifest, MANIFEST)
    source = reassembler_path or locate(REASSEMBLER, root, content)
    helper = {}
    exec(compile(frozen_read(source, REASSEMBLER), str(source), "exec"), helper)
    ordered, digest = helper["read_manifest"](manifest)
    publish_link(manifest, parts / MANIFEST)
    for name, components in ordered.items():
        if name in present:
            continue
        for part in components:
            label = part["name"]
            publish_link(locate(label, *search), parts / label)
    helper["reassemble"](root, digest[:32])


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--notebook", type=Path)
    parser.add_argument("--reassembler", type=Path)
    parser.add_argument("--max-new", type=int, default=0, help="Rows per batch, 0 runs all pending rows")
    parser.add_argument("--verify-source", action="store_true", help="Check hashes and syntax without touching GPU or data")
    args = parser.parse_args()
    if args.max_new < 0:
        parser.error("--max-new must be nonnegative")
    cells = load_notebook(args.notebook or locate(NOTEBOOK, ROOT, CONTENT))
    if args.verify_source:
        if args.reassembler:
            compile(frozen_read(args.reassembler, REASSEMBLER), str(args.reassembler), "exec")
        print("Frozen notebook source verified", flush=True)
        return

    guard, separator, execution = cells["execute"].partition("\nHASHES = ")
    if not separator:
        raise ValueError("Cannot locate the frozen A100 gate")
    scope = {"MERGE_ONLY": False}
    try:
        exec(compile(guard, f"{NOTEBOOK}:A100 gate", "exec"), scope)
    except (FileNotFoundError, CalledProcessError, RuntimeError) as error:
        parser.exit(2, f"A full NVIDIA A100 is required. No inputs were staged. {error}\n")

    stage_inputs(ROOT, CONTENT, args.reassembler)
    settings = cells["settings"].replace("USE_PRIVATE_DRIVE = True", "USE_PRIVATE_DRIVE = False", 1)
    settings = settings.replace("MAX_NEW = 0", f"MAX_NEW = {args.max_new}", 1)
    exec(compile(settings, f"{NOTEBOOK}:settings", "exec"), scope)
    exec(compile(cells["bootstrap"], f"{NOTEBOOK}:bootstrap", "exec"), scope)
    exec(compile("HASHES = " + execution, f"{NOTEBOOK}:execute", "exec"), scope)


if __name__ == "__main__":
    main()
