"""Reassemble the frozen BACE1 transport archives without a GPU or local copies."""

import hashlib
from contextlib import contextmanager
import json
import os
from pathlib import Path
import re
import uuid


LOCKED_ARCHIVES = {
    "bace1-linux-runtime.tar.gz": {
        "bytes": 4265550768,
        "sha256": "b8f840d8035d890094eda02a31f0273c03272ccabc31bbb2e4f22d07a1825d30",
    },
    "bace1-models.tar": {
        "bytes": 6204375040,
        "sha256": "d226ad1912eda64603dd1687af73f7507af27c9b70da183f7f94b5ded73bcd2c",
    },
}
CHUNK_SIZE = 8 * 1024 * 1024
PART_NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,159}")
SHA256 = re.compile(r"[a-f0-9]{64}")
WRITER_ID = re.compile(r"[a-f0-9]{32}")


def unique_keys(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError(f"Duplicate JSON key: {key}")
        result[key] = value
    return result


def read_manifest(path):
    manifest_bytes = path.read_bytes()
    manifest = json.loads(manifest_bytes, object_pairs_hook=unique_keys)
    if (not isinstance(manifest, dict) or type(manifest.get("schema")) is not int or
            manifest["schema"] != 1 or not isinstance(manifest.get("files"), list)):
        raise ValueError("Expected a schema 1 transfer manifest with a files list")
    files = {}
    names = {path.name.casefold()}
    for entry in manifest["files"]:
        if not isinstance(entry, dict):
            raise ValueError("Expected an archive object")
        name = entry.get("name")
        if not isinstance(name, str) or name not in LOCKED_ARCHIVES or name in files:
            raise ValueError(f"Unknown or repeated archive: {name!r}")
        locked = LOCKED_ARCHIVES[name]
        if (type(entry.get("bytes")) is not int or entry["bytes"] != locked["bytes"] or
                entry.get("sha256") != locked["sha256"]):
            raise ValueError(f"Archive differs from the frozen BACE1 declaration: {name}")
        parts = entry.get("parts")
        if not isinstance(parts, list) or not parts:
            raise ValueError(f"Expected an ordered parts list: {name}")
        for part in parts:
            if not isinstance(part, dict):
                raise ValueError(f"Expected a part object: {name}")
            part_name = part.get("name")
            if (not isinstance(part_name, str) or not PART_NAME.fullmatch(part_name) or
                    part_name.casefold() in names):
                raise ValueError(f"Unsafe or repeated part name: {part_name!r}")
            names.add(part_name.casefold())
            if (type(part.get("bytes")) is not int or part["bytes"] <= 0 or
                    not isinstance(part.get("sha256"), str) or not SHA256.fullmatch(part["sha256"])):
                raise ValueError(f"Invalid size or SHA-256: {part_name}")
        if sum(part["bytes"] for part in parts) != locked["bytes"]:
            raise ValueError(f"Part sizes do not sum to the frozen archive size: {name}")
        files[name] = parts
    if files.keys() != LOCKED_ARCHIVES.keys():
        raise ValueError("Expected both frozen BACE1 archives in the transfer manifest")
    return files, hashlib.sha256(manifest_bytes).hexdigest()


def safe_size(path):
    if path.is_symlink() or not path.is_file():
        raise ValueError(f"Expected a regular file: {path}")
    return path.stat().st_size


def hash_region(source, size, archive_hash, target=None):
    part_hash = hashlib.sha256()
    remaining = size
    while remaining:
        block = source.read(min(CHUNK_SIZE, remaining))
        if not block:
            raise ValueError("File ended inside a declared part")
        if target is not None:
            target.write(block)
        part_hash.update(block)
        archive_hash.update(block)
        remaining -= len(block)
    return part_hash.hexdigest()


def resume_prefix(target, parts):
    """Recheck each complete staged segment and discard any incomplete suffix."""
    size = target.seek(0, os.SEEK_END)
    target.seek(0)
    cursor = 0
    count = 0
    whole = hashlib.sha256()
    for part in parts:
        if cursor + part["bytes"] > size:
            break
        candidate_hash = whole.copy()
        if hash_region(target, part["bytes"], candidate_hash) != part["sha256"]:
            break
        whole = candidate_hash
        cursor += part["bytes"]
        count += 1
    if cursor != size:
        target.truncate(cursor)
    target.seek(cursor)
    return count, whole


def verify_existing(destination, expected):
    if safe_size(destination) != expected["bytes"]:
        raise ValueError(f"Existing archive has the wrong size. Move it aside before retrying: {destination}")
    with destination.open("rb") as stream:
        actual = hashlib.file_digest(stream, "sha256").hexdigest()
    if actual != expected["sha256"]:
        raise ValueError(f"Existing archive has the wrong SHA-256. Move it aside before retrying: {destination}")


def write_archive(directory, destination, parts, expected, writer_id):
    if destination.exists() or destination.is_symlink():
        verify_existing(destination, expected)
        print(f"Already verified {destination.name}", flush=True)
        return
    scratch = destination.with_name(destination.name + ".reassembling-" + writer_id)
    if scratch.exists() or scratch.is_symlink():
        safe_size(scratch)
        mode = "r+b"
    else:
        mode = "x+b"
    with scratch.open(mode) as target:
        completed, whole = resume_prefix(target, parts)
        if completed:
            print(f"Resuming {destination.name} from {completed}/{len(parts)} verified parts", flush=True)
        for ordinal, part in enumerate(parts[completed:], completed + 1):
            source_path = directory / part["name"]
            if safe_size(source_path) != part["bytes"]:
                raise ValueError(f"Part size differs from manifest: {source_path}")
            start = target.tell()
            with source_path.open("rb") as source:
                observed = hash_region(source, part["bytes"], whole, target)
                if observed != part["sha256"] or source.read(1):
                    target.truncate(start)
                    raise ValueError(f"Part contents differ from manifest: {source_path}")
            target.flush()
            print(f"Verified {destination.name} part {ordinal}/{len(parts)}", flush=True)
        if target.tell() != expected["bytes"] or whole.hexdigest() != expected["sha256"]:
            raise ValueError(f"Reassembled archive differs from the original frozen SHA-256: {destination.name}")
        target.flush()
        os.fsync(target.fileno())
    if destination.exists() or destination.is_symlink():
        verify_existing(destination, expected)
        scratch.unlink()
        print(f"Another writer published the verified archive {destination.name}", flush=True)
        return
    scratch.rename(destination)
    print(f"Published {destination.name}", flush=True)


@contextmanager
def writer_lock(judge_root, writer_id):
    marker = judge_root / ".reassembly-writer.lock"
    try:
        handle = marker.open("x", encoding="ascii")
    except FileExistsError as error:
        active = marker.read_text(encoding="ascii").strip() if marker.is_file() and not marker.is_symlink() else ""
        raise RuntimeError(
            f"Another writer owns this directory ({active or 'starting'}). "
            f"Use one notebook per directory. After confirming the previous runtime is stopped, "
            f"move {marker.name} aside and set RESUME_WRITER_ID to its saved ID to resume."
        ) from error
    try:
        with handle:
            handle.write(writer_id + "\n")
            handle.flush()
            os.fsync(handle.fileno())
        yield
    finally:
        if marker.is_file() and not marker.is_symlink() and marker.read_text(encoding="ascii").strip() == writer_id:
            marker.unlink()


def reassemble(judge_root, writer_id=None):
    judge_root = Path(judge_root)
    writer_id = writer_id or uuid.uuid4().hex
    if not WRITER_ID.fullmatch(writer_id):
        raise ValueError("Expected a 32-character hexadecimal writer ID")
    directory = judge_root / "transfer-parts-v1"
    files, manifest_sha = read_manifest(directory / "transfer-manifest.json")
    with writer_lock(judge_root, writer_id):
        print(f"Reassembly writer ID {writer_id}", flush=True)
        for name, expected in LOCKED_ARCHIVES.items():
            write_archive(directory, judge_root / name, files[name], expected, writer_id)
        receipt = {"schema": 1, "transfer_manifest_sha256": manifest_sha, "archives": LOCKED_ARCHIVES}
        receipt_path = judge_root / "transfer-reassembly-receipt.json"
        staging = receipt_path.with_suffix(".json.writing-" + writer_id)
        staging.write_text(json.dumps(receipt, indent=2) + "\n", encoding="utf-8")
        staging.replace(receipt_path)
        print(f"Verified both frozen archives. Receipt: {receipt_path}", flush=True)
        return receipt
