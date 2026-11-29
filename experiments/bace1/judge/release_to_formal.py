"""Private Colab watcher. Verify the completed pilot, then run/resume the frozen L4 formal judge."""

import argparse
from contextlib import contextmanager
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
import time


ROOT = Path("/content/RSI-BACE1-Judge")
NOTEBOOK = "bace1_l4_judge.ipynb"
NOTEBOOK_SHA = "19662f8b9fb681f1a6d7601d10032fc1c93f0618c79ea3e748b704fb2f8c64a2"
FORMAL_SHA = "491c0beb867249a05005b9c1b8f8747be0906749523ae064802c12fbc43070c9"
PILOT_SHA = "cc03adb74765e5995c6fd4fdc1cfda7079f56d814b6fa04a2868b88bc66a8c13"
ROSTERS = {"pilot": "09c6dc6ee8258fe22bc84b21236a9bb9ff74c1b564b7e9f3219d1b5d4860a7aa",
           "formal": "9e8ed0879a63b00364bc29acc31ebae1db0a1574a2cceedd8a2e11a7ce48b999"}
RUNNER_SHA = "b0cfc94aa041db6b03dad8d7377fcdba3379231687bb67172842ac039c41f052"
LOCK_SHA = "d055239bcc31953189c5f7dfb60130d0349ea607acadbaae94f078e2df565177"
HELPERS = {"score_trace.py": "bf288940d0eb31538e9f7aef14d76ef0877dff863d25b520482d1d9fbc003c55",
           "check_pilot.py": "fb5c3ff6704ad653166d18e04da57c51c4d403f36b0ce3afb25d184145efda04"}
CACHE = Path("/content/rsi-bace1-offline-cache/payload-3e464b642a87")


class InvalidEvidence(ValueError):
    """Only aggregate diagnostics belong in a watcher log."""


def require(condition, message):
    if not condition:
        raise InvalidEvidence(message)


def digest(data):
    return hashlib.sha256(data).hexdigest()


def checkpoint(folder, stage):
    n = 100 if stage == "pilot" else 500
    manifest = (folder / "manifest.json").read_bytes()
    receipts = (folder / "receipts.jsonl").read_bytes()
    sealed = json.loads((folder / "completion.json").read_bytes())
    require(sealed == {"complete_n": n, "manifest_sha256": digest(manifest), "receipts_sha256": digest(receipts)},
            "stage completion seal differs")
    roster = (folder / "roster.txt").read_bytes()
    meta = json.loads(manifest)
    require(meta["stage"] == stage and "shard" not in meta and meta["environment"]["gpu_family"] == "L4"
            and meta["configuration"]["runner_sha256"] == RUNNER_SHA and meta["configuration"]["lock_sha256"] == LOCK_SHA
            and meta["pool_sha256"] == (PILOT_SHA if stage == "pilot" else FORMAL_SHA)
            and meta["roster_sha256"] == digest(roster) == ROSTERS[stage], "stage identity differs")
    ids = roster.decode().splitlines()
    lines = [json.loads(line) for line in receipts.splitlines()]
    require(len(ids) == len(set(ids)) == len(lines) == n and [row["blind_id"] for row in lines] == ids,
            "stage receipt count or order differs")
    for i, row in enumerate(lines, 1):
        require(json.loads((folder / f"{i:03d}" / "final.json").read_bytes()) == row, "final receipt differs")
    return sealed, meta


def pilot_gate(pilot, cache):
    for name, expected in HELPERS.items():
        require(digest((cache / name).read_bytes()) == expected, "frozen scoring helper differs")
    check = subprocess.run([sys.executable, "-I", "-B", str(cache / "check_pilot.py"),
                            str(pilot / "roster.txt"), str(pilot / "receipts.jsonl")], capture_output=True)
    require(check.returncode in (0, 1), "frozen pilot scorer rejected evidence")
    gate = json.loads(check.stdout)
    require(gate == json.loads((pilot / "pilot_gate.json").read_bytes()) and gate["duplicate_receipts"] == 0,
            "stored and recomputed gates differ")
    return gate


def judge_active(folder):
    # The frozen judge holds this exact exclusive flock for the duration of the run.
    import fcntl
    import tempfile
    lock = Path(tempfile.gettempdir()) / ("rsi-bace1-pilot-" + digest(str(folder.resolve()).encode()) + ".lock")
    try:
        stream = lock.open("rb")
    except FileNotFoundError:
        return False
    with stream:
        try:
            fcntl.flock(stream, fcntl.LOCK_SH | fcntl.LOCK_NB)
        except BlockingIOError:
            return True
        fcntl.flock(stream, fcntl.LOCK_UN)
    return False


def counts(folder):
    return {"started": sum(1 for row in folder.glob("[0-9][0-9][0-9]") if any(row.glob("launch-*/started.json"))),
            "final": sum(1 for _ in folder.glob("[0-9][0-9][0-9]/final.json")),
            "resource_pauses": sum(1 for _ in folder.glob("[0-9][0-9][0-9]/launch-*/resource_pause.json"))}


def record(root, state, **data):
    value = dict(utc=datetime.now(timezone.utc).isoformat(), state=state, **data)
    line = json.dumps(value, sort_keys=True)
    tmp = root / "release_to_formal.status.tmp"
    tmp.write_text(line + "\n", encoding="utf-8")
    tmp.replace(root / "release_to_formal.status.json")
    print(line, flush=True)


@contextmanager
def singleton(root):
    import fcntl
    with (root / "release_to_formal.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        yield


def launch(notebook, root, formal_csv, jobs, interval, p0):
    raw = notebook.read_bytes()
    require(digest(raw) == NOTEBOOK_SHA, "L4 notebook checksum differs")
    cells = {c["id"]: "".join(c["source"]) for c in json.loads(raw)["cells"] if c["cell_type"] == "code"}
    require(list(cells) == ["settings", "bootstrap", "execute"], "unexpected L4 notebook layout")
    # The frozen judge prints molecular IDs. Its private log is separate from the aggregate watcher status.
    program = """
import json, sys
from pathlib import Path
doc = json.load(sys.stdin)
cells = doc['cells']
scope = {}
exec(compile(cells['settings'], 'settings', 'exec'), scope)
scope.update(STAGE='formal', JOBS=doc['jobs'], MAX_NEW=0, MERGE_ONLY=False, USE_PRIVATE_DRIVE=False,
             SHARD_COUNT=1, SHARD_INDEX=0, BUNDLE_ROOT=Path(doc['root']), FORMAL_CSV=doc['csv'],
             FORMAL_SHA256=doc['sha'], PILOT_CHECKPOINT=str(Path(doc['root'])/'checkpoints-l4'/'pilot'),
             CHECKPOINT_ROOT=Path(doc['root'])/'checkpoints-l4')
exec(compile(cells['bootstrap'], 'bootstrap', 'exec'), scope)
exec(compile(cells['execute'], 'execute', 'exec'), scope)
"""
    data = json.dumps(dict(cells=cells, jobs=jobs, root=str(root), csv=str(formal_csv), sha=FORMAL_SHA)).encode()
    fd = os.open(root / "formal-worker.log", os.O_WRONLY | os.O_APPEND | os.O_CREAT | os.O_NOFOLLOW, 0o600)
    with os.fdopen(fd, "ab") as log, subprocess.Popen([sys.executable, "-I", "-B", "-u", "-c", program],
            stdin=subprocess.PIPE, stdout=log, stderr=subprocess.STDOUT) as child:
        child.stdin.write(data)
        child.stdin.close()
        while True:
            try:
                return child.wait(timeout=interval)
            except subprocess.TimeoutExpired:
                record(root, "formal_running", jobs=jobs, p0=p0, **counts(root / "checkpoints-l4" / "formal"))


def run(root, notebook, formal_csv, jobs, interval, check_only, cache=CACHE):
    pilot, formal = (root / "checkpoints-l4" / stage for stage in ("pilot", "formal"))
    idle = 0
    while not all((pilot / name).is_file() for name in ("completion.json", "pilot_gate.json")):
        active = judge_active(pilot)
        idle = idle + 1 if (pilot / "manifest.json").exists() and not active else 0
        state = "pilot_stopped_incomplete" if idle >= 2 else "waiting_pilot"
        record(root, state, active=active, **counts(pilot))
        if idle >= 2 or check_only:
            return 3
        time.sleep(interval)
    pilot_seal, pilot_meta = checkpoint(pilot, "pilot")
    gate = pilot_gate(pilot, cache)
    if gate["decision"] != "release":
        record(root, "pilot_redraw", pilot_n=100, hits=gate["H"], p0=None)
        return 4
    require(formal_csv.stat().st_size == 45042 and digest(formal_csv.read_bytes()) == FORMAL_SHA,
            "formal CSV length or checksum differs")
    require(digest(notebook.read_bytes()) == NOTEBOOK_SHA, "L4 notebook checksum differs")
    if not (formal / "completion.json").exists():
        if judge_active(formal):
            record(root, "formal_already_running", p0=gate["p0"], **counts(formal))
            return 0
        record(root, "ready" if check_only else "starting_formal", p0=gate["p0"], jobs=jobs, **counts(formal))
        if check_only:
            return 0
        code = launch(notebook, root, formal_csv, jobs, interval, gate["p0"])
        if code or not (formal / "completion.json").exists():
            record(root, "formal_stopped_incomplete", exit_code=code, **counts(formal))
            return 5
    _, formal_meta = checkpoint(formal, "formal")
    require(formal_meta["configuration"] == pilot_meta["configuration"]
            and formal_meta["environment"] == pilot_meta["environment"]
            and formal_meta["pilot_manifest_sha256"] == pilot_seal["manifest_sha256"]
            and formal_meta["pilot_receipts_sha256"] == pilot_seal["receipts_sha256"]
            and formal_meta["pilot_gate_sha256"] == digest((pilot / "pilot_gate.json").read_bytes()),
            "formal completion does not bind the admitted pilot")
    record(root, "formal_complete", pilot_n=100, p0=gate["p0"], formal_n=500)
    return 0


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--notebook", type=Path)
    parser.add_argument("--formal-csv", type=Path, default=Path("/content/formal.csv"))
    parser.add_argument("--jobs", type=int, choices=(1, 2), default=1)
    parser.add_argument("--poll-seconds", type=int, default=45)
    parser.add_argument("--check-only", action="store_true", help="One observation; do not start inference")
    args = parser.parse_args()
    if args.poll_seconds <= 0:
        parser.error("--poll-seconds must be positive")
    notebook = args.notebook or next((p for p in (Path("/content")/NOTEBOOK, ROOT/NOTEBOOK) if p.is_file()),
                                    Path("/content")/NOTEBOOK)
    try:
        with singleton(ROOT):
            try:
                return run(ROOT, notebook, args.formal_csv, args.jobs, args.poll_seconds, args.check_only)
            except (OSError, ValueError, KeyError, TypeError) as exc:
                reason = str(exc) if isinstance(exc, InvalidEvidence) else type(exc).__name__
                record(ROOT, "blocked", reason=reason)
                return 2
    except BlockingIOError:
        print('{"state":"watcher_already_running"}', flush=True)
        return 0


if __name__ == "__main__":
    raise SystemExit(main())
