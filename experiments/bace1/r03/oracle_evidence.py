"""Publish compact R03 return evidence after verifying both stage completion seals."""

import argparse
import hashlib
import json
import os
from pathlib import Path
import tempfile
import zipfile


def sha(data):
    return hashlib.sha256(data).hexdigest()


def stage(directory, name, count):
    files = {f"{name}/{f}": (directory / name / f).read_bytes()
             for f in ("manifest.json", "completion.json", "roster.txt", "receipts.jsonl")}
    manifest, seal = [json.loads(files[f"{name}/{f}.json"]) for f in ("manifest", "completion")]
    raw = files[f"{name}/receipts.jsonl"]
    if seal != dict(complete_n=count, manifest_sha256=sha(files[f"{name}/manifest.json"]), receipts_sha256=sha(raw)):
        raise ValueError(f"{name} completion seal differs")
    roster = files[f"{name}/roster.txt"]
    ids = roster.decode().splitlines()
    lines = raw.decode().splitlines()
    if (len(ids) != count or len(set(ids)) != count or [json.loads(line)["blind_id"] for line in lines] != ids
            or sha(roster) != manifest["roster_sha256"]):
        raise ValueError(f"{name} receipt roster differs")
    return files, manifest, seal, dict(zip(ids, lines, strict=True))


def publish(directory, freeze_sha256):
    final, fm, _, full = stage(directory, "final", 600)
    external, em, ec, new = stage(directory, "external", 100)
    cfg = em["configuration"]
    if (fm["schema"] != "bace1-r03-mixed-truth-v1" or fm["run_id"] != "20261129-v0001-mixed-r03"
            or cfg["run_id"] != fm["run_id"] or fm["external_completion"] != ec or fm["new_n"] != 100
            or fm["reused_n"] != 500 or fm["freeze_sha256"] != freeze_sha256
            or cfg["r03_freeze_sha256"] != freeze_sha256 or em["stage"] != "external"
            or em["pool_sha256"] != fm["new_sha256"] or any(full.get(k) != line for k, line in new.items())):
        raise ValueError("R03 mixed truth and external stage are not from the same freeze")
    files = {**final, **external}
    files["SHA256SUMS"] = "".join(f"{sha(data)}  {name}\n" for name, data in sorted(files.items())).encode()
    output = directory / "return"
    output.mkdir(mode=0o700, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=output) as td:
        tmp = Path(td)
        name = "r03-final-evidence.zip"
        with zipfile.ZipFile(tmp / name, "w") as z:
            for key, data in sorted(files.items()):
                info = zipfile.ZipInfo(key, date_time=(2026, 11, 29, 0, 0, 0))
                info.external_attr = 0o600 << 16
                z.writestr(info, data, compress_type=zipfile.ZIP_DEFLATED)
        digest = sha((tmp / name).read_bytes())
        (tmp / "SHA256SUMS").write_bytes(f"{digest}  {name}\n".encode("ascii"))
        for f in (name, "SHA256SUMS"):
            try:
                if os.name == "nt":
                    (tmp / f).rename(output / f)
                else:
                    os.link(tmp / f, output / f)
            except FileExistsError:
                if (tmp / f).read_bytes() != (output / f).read_bytes():
                    raise ValueError("Existing evidence differs; published files remain intact")
    return output / name, digest


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("run_directory", type=Path)
    parser.add_argument("freeze_sha256")
    args = parser.parse_args()
    os.umask(0o077)
    path, digest = publish(args.run_directory, args.freeze_sha256)
    print(f"{digest}  {path}")
