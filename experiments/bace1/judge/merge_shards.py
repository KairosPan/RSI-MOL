"""Merge completed private Colab workers in registered molecule order. Works offline."""

import argparse
import csv
from io import StringIO
import json
from pathlib import Path
import shutil
import sys
import tempfile

sys.path.insert(0, str(Path(__file__).resolve().parent))
from check_pilot import check_pilot
from run_judge import POOL_SHA256, commit, digest, encode, roster_hash, write_completion
from score_trace import read_receipt, score, unique_keys


def require(condition, message):
    if not condition:
        raise ValueError(message)


def load(path):
    return json.loads(path.read_bytes(), object_pairs_hook=unique_keys)


def inspect_source(source, pool_hash, rows, count):
    manifest_path = source / "manifest.json"
    manifest = load(manifest_path)
    shard = manifest.pop("shard", {"index": 0, "count": 1})
    require(type(shard["index"]) is int and type(shard["count"]) is int and
            shard["count"] == count and 0 <= shard["index"] < count, "wrong number or index of shards")
    ids = [row["blind_id"] for row in rows]
    stage = manifest["stage"]
    require(stage in ("pilot", "formal") and len(ids) == (100 if stage == "pilot" else 500),
            "incorrect stage or pool size")
    require(stage != "pilot" or pool_hash == POOL_SHA256, "unregistered pilot")
    require(manifest["pool_sha256"] == pool_hash and manifest["roster_sha256"] == roster_hash(ids) and
            (source / "roster.txt").read_bytes() == ("\n".join(ids) + "\n").encode(),
            "roster or pool mismatch")
    require("A100" in manifest["environment"]["gpu"], "expected A100")
    indices = list(range(shard["index"], len(ids), count))
    receipts = source / "receipts.jsonl"
    completion = load(source / "completion.json")
    require(completion == dict(complete_n=len(indices), manifest_sha256=digest(manifest_path),
                               receipts_sha256=digest(receipts)), "shard is incomplete or changed")
    lines = receipts.read_text(encoding="utf-8").splitlines()
    require([read_receipt(line)["blind_id"] for line in lines] == [ids[i] for i in indices],
            "shard receipts do not match the assigned ordinal list")
    actual_folders = {p.name for p in source.iterdir() if p.name.isdigit()}
    require(actual_folders == {f"{i+1:03d}" for i in indices}, "missing or extra row folders")
    return shard["index"], manifest, list(zip(indices, lines, strict=True))


def stage_row(src, dest, line, row):
    # Never follow a link from a transferred checkpoint into a different worker or host file.
    require(not src.is_symlink() and not getattr(src, "is_junction", lambda: False)(), "linked row folder")
    for path in src.rglob("*"):
        require(not path.is_symlink() and not getattr(path, "is_junction", lambda: False)()
                and (path.is_dir() or path.is_file()), "unexpected entry in transferred row")
    shutil.copytree(src, dest)
    receipt = read_receipt(line)
    require(read_receipt((dest / "final.json").read_bytes()) == receipt, "final receipt mismatch")
    attempts = sorted(dest.glob("launch-*/completed.json"))
    require(1 <= len(attempts) <= 2 and (receipt["status"] != "技术失败" or len(attempts) == 2),
            "missing or excess completed attempts")
    for i, path in enumerate(attempts):
        completed = read_receipt(encode(load(path)["receipt"]))
        ligands = [s["ligand"] for s in load(path.parent / "candidate.yaml")["sequences"] if "ligand" in s]
        require(len(ligands) == 1 and ligands[0]["id"] == "L" and
                ligands[0]["smiles"] == row["canonical_smiles"], "attempt molecule differs")
        require(completed["blind_id"] == row["blind_id"] and
                (completed == receipt if i == len(attempts) - 1 else completed["status"] == "技术失败"),
                "attempt history conflicts with final receipt")
        if completed["status"] != "技术失败":
            audit = load(path.parent / "qc" / "audit.json")
            require(read_receipt((path.parent / "qc" / "receipt.json").read_bytes()) == completed
                    and all(digest(path.parent / name) == audit["source_sha256"][name]
                            for name in ("candidate.yaml", "candidate_model_0.cif", "affinity_candidate.json")),
                    "rank-0 validation evidence differs")


def merge(pool, sources, output, pilot_output=None):
    require(not output.exists(), "destination already exists")
    pool_hash = digest(pool)
    rows = list(csv.DictReader(StringIO(pool.read_text(encoding="utf-8-sig"))))
    require(len({row["blind_id"] for row in rows}) == len({row["inchikey"] for row in rows}) == len(rows),
            "pool contains duplicate identities")
    by_ordinal = {}
    common = None
    workers = {}
    for source in sources:
        shard_index, manifest, ordered = inspect_source(source, pool_hash, rows, len(sources))
        require(shard_index not in workers and (common is None or manifest == common),
                "repeated shard or drift in judge/GPU/environment")
        common = manifest
        workers[shard_index] = digest(source / "completion.json")
        for i, line in ordered:
            by_ordinal[i] = (source, line)
    require(common and set(by_ordinal) == set(range(len(rows))), "incomplete merged roster")
    p0 = None
    if common["stage"] == "formal":
        require(pilot_output is not None and common["pilot_gate_sha256"] == digest(pilot_output / "pilot_gate.json")
                and common["pilot_manifest_sha256"] == digest(pilot_output / "manifest.json")
                and common["pilot_receipts_sha256"] == digest(pilot_output / "receipts.jsonl"),
                "wrong admitted pilot")
        gate = check_pilot((pilot_output / "roster.txt").read_text().splitlines(),
                           (pilot_output / "receipts.jsonl").read_text(encoding="utf-8").splitlines())
        require(gate == load(pilot_output / "pilot_gate.json") and gate["decision"] == "release", "pilot gate")
        p0 = gate["p0"]
    roster = [row["blind_id"] for row in rows]
    lines = []
    output.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=output.parent) as tmp:
        stage = Path(tmp) / "merged"
        stage.mkdir()
        for i, row in enumerate(rows):
            source, line = by_ordinal[i]
            name = f"{i+1:03d}"
            stage_row(source / name, stage / name, line, row)
            lines.append(encode(read_receipt(line)))
        summary, _ = score(lines, p0)
        for name, content in (("manifest.json", encode(common)), ("summary.json", encode(summary)),
                              ("roster.txt", "\n".join(roster)), ("receipts.jsonl", "\n".join(lines)),
                              ("worker_completions.json", encode(workers))):
            commit(stage / name, content + "\n")
        if common["stage"] == "pilot":
            commit(stage / "pilot_gate.json", encode(check_pilot(roster, lines)) + "\n")
        write_completion(stage, len(rows))
        stage.rename(output)
    return {"stage": common["stage"], "workers": len(workers), "complete_n": len(rows)}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--pool", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--pilot-output", type=Path)
    parser.add_argument("workers", type=Path, nargs="+")
    args = parser.parse_args()
    try:
        print(encode(merge(args.pool, args.workers, args.output, args.pilot_output)))
    except (ValueError, KeyError, OSError, TypeError) as exc:
        parser.exit(2, f"merge refused: {exc}\n")
