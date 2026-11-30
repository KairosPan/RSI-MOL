"""Run or resume the independently blinded R03 RSI arm on the native controller."""
import argparse
import csv
import io
import json
import os
from pathlib import Path
import re
import sys
from types import SimpleNamespace

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))
import runner
from rsi_first_batch import atomic_json, events_and_output, validated_decision, writer_lock

sys.path.insert(0, str(HERE))
from report import summarize

RUN = "20261129-v0001-mixed-r03"
SEED = "b200-v0001-mixed-r03-phase1-01"
LIMIT = 100
require = runner.oracle.require
sha = runner.oracle.sha


def checked(path, digest):
    data = runner.regular(path).read_bytes()
    require(sha(data) == digest, f"Hash mismatch for {path.name}")
    return data


def read_pool(root, freeze_sha):
    pools = root / "pools"
    freeze = json.loads(checked(pools / "manifest.json", freeze_sha))
    require(freeze["run_id"] == RUN and freeze["initial_arms"] == ["rsi"] and
            freeze["formal_n"] == 600 and freeze["query_budget"] == LIMIT, "Wrong freeze")
    checked(HERE / "protocol.md", freeze["protocol_sha256"])
    public = {"task.md": checked(HERE / "task.md", freeze["task_sha256"]),
              "candidates.csv": checked(pools / "candidates.csv", freeze["public_sha256"])}
    for name, digest in runner.TARGETS.items():
        public[name] = checked(HERE.parent / "target" / name, digest)
    published = runner.oracle.csv_rows(public["candidates.csv"], ["blind_id", "smiles"], 600, exact=True)
    ids = {row["blind_id"] for row in published}
    mapping = list(csv.DictReader(io.StringIO(checked(pools / "mapping.csv", freeze["file_sha256"]["mapping.csv"])
                                             .decode("utf-8"))))
    require(len(mapping) == 600 and {r["blind_id"] for r in mapping} == ids, "Roster mismatch")
    return public, mapping


def read_truth(final, mapping, freeze_sha):
    complete = json.loads(runner.regular(final / "completion.json").read_bytes())
    manifest = json.loads(checked(final / "manifest.json", complete["manifest_sha256"]))
    require(complete["complete_n"] == 600 and manifest["freeze_sha256"] == freeze_sha and
            manifest["run_id"] == RUN and manifest["schema"] == "bace1-r03-mixed-truth-v1", "Wrong final truth")
    truth = {}
    for line in checked(final / "receipts.jsonl", complete["receipts_sha256"]).decode("utf-8").splitlines():
        row = runner.oracle.read_receipt(line)
        bid = row["blind_id"]
        require(bid not in truth, "Duplicate truth")
        truth[bid] = row
    require({r["blind_id"] for r in mapping} == set(truth), "Truth roster mismatch")
    return truth, complete


def accept(ids, truth, history):
    seen = {r["blind_id"] for r in history}
    rows = []
    for i in ids:
        if len(seen) == LIMIT:
            break
        if i not in truth:
            return [], True
        rows.append(truth[i])
        seen.add(i)
    return rows, False


def run_role(role, turn, evidence, history, prior, public, args, rejected, base):
    stem = f"{turn:05d}-{role}"
    for attempt in range(1, 1000):
        call = evidence / f"{stem}-{attempt:03d}"
        if call.exists():
            # A recorded completed model decision always wins, including after a
            # controller crash before committing it to the oracle transcript.
            text, _, completed, _ = events_and_output(call)
            if completed and text.strip():
                require((call / "isolation.json").is_file(), "Missing offline isolation evidence")
            elif text.strip():
                raise ValueError(f"Ambiguous incomplete model turn: {call}")
            else:
                continue
        else:
            strategy = runner.prepare(public, call, history, prior, "rsi", base)
            text = runner.round_call("rsi", role, SEED, call, evidence, evidence.parent / "unavailable-arm",
                                     strategy, public, args, rejected, runner.BASELINE_VERSION)
        if role == "lab":
            try:
                validated_decision(text)
            except ValueError:
                marker = call / "invalid-response.json"
                if not marker.exists():
                    atomic_json(marker, {"reason": "malformed submission", "receipts": 0})
                continue
        return text, call / "strategy"
    raise RuntimeError("Too many interrupted model attempts")


def drive(args):
    require(os.name == "nt" and sys.flags.isolated and sys.flags.dont_write_bytecode and
            "RSI_TEST_MODEL_ENDPOINT" not in os.environ, "Use trusted native Windows Python -I -B")
    root = runner.physical(runner.SEALED / RUN)
    public, mapping = read_pool(root, args.freeze_sha256)
    base_info, base_files = runner.load_v0001()
    require(base_info["commit"] == "57c671568047f7f4483bb78494a9ad79795452ae", "Wrong V0001 commit")
    folder = root / "arm"
    folder.mkdir(exist_ok=True)
    with writer_lock(folder):
        evidence = folder / "rsi"
        evidence.mkdir(exist_ok=True)
        (folder / "unavailable-arm").mkdir(exist_ok=True)
        ident = {"run_id": RUN, "freeze_sha256": args.freeze_sha256,
                 "baseline": base_info, "models": {k:list(v) for k,v in runner.sandbox.MODELS.items()},
                 "seed": SEED, "query_budget": LIMIT,
                 "public_hashes": {k:sha(v) for k,v in public.items()}, "code": runner.source_hashes(),
                 "r03_arm_sha256": sha(Path(__file__).read_bytes()),
                 "r03_report_sha256": sha((HERE / "report.py").read_bytes())}
        registration = folder / "registration.json"
        if registration.exists():
            require(json.loads(registration.read_bytes()) == ident, "Resume binding changed")
        else:
            atomic_json(registration, ident)
        truth = None
        if args.final:
            truth, completion = read_truth(args.final.resolve(), mapping, args.freeze_sha256)
            seal = folder / "truth-registration.json"
            if seal.exists():
                require(json.loads(seal.read_bytes()) == completion, "Oracle changed on resume")
            else:
                atomic_json(seal, completion)
        history, prior, turn, rejected = [], None, 0, False
        status = "interrupted"
        try:
            while True:
                turn += 1
                receipt_path = evidence / f"{turn:05d}-batch.json"
                decision_path = evidence / f"{turn:05d}-decision.json"
                if decision_path.exists():
                    record = json.loads(runner.regular(decision_path).read_bytes())
                    require(re.fullmatch(fr"{turn:05d}-lab-[0-9]{{3}}", record["lab"]) is not None,
                            "Invalid persisted Lab decision")
                    prior = runner.physical(evidence / record["lab"] / "strategy")
                    require(prior.is_dir(), "Missing persisted strategy")
                    decision = validated_decision(runner.oracle.encode(record["decision"]))
                else:
                    if turn > 1:
                        _, prior = run_role("meta", turn, evidence, history, prior, public, args, rejected, base_files)
                    text, prior = run_role("lab", turn, evidence, history, prior, public, args, rejected, base_files)
                    decision = validated_decision(text)
                    atomic_json(decision_path, {"decision": decision, "lab": prior.parent.name})
                if truth is None:
                    print(json.dumps({"state": "initial-decision-sealed", "action": decision["action"],
                                      "selected": len(decision.get("ids", [])), "checkpoint_sha256":
                                      sha(decision_path.read_bytes())}))
                    return
                if decision["action"] == "stop":
                    status = "voluntary-stop"
                    break
                rows, rejected = accept(decision["ids"], truth, history)
                batch = {"receipts": rows, "rejected": rejected}
                if receipt_path.exists():
                    require(json.loads(runner.regular(receipt_path).read_bytes()) == batch,
                            "Recorded receipts disagree with the frozen oracle")
                else:
                    atomic_json(receipt_path, batch)
                history.extend(rows)
                if len({r["blind_id"] for r in history}) == LIMIT:
                    status = "budget-exhausted"
                    break
        finally:
            order = list(dict.fromkeys(r["blind_id"] for r in history))
            if truth is not None:
                atomic_json(folder / "report.json", summarize(mapping, truth, order, status))
        print(json.dumps({"run_status": status, "T": len(order), "report": str(folder / "report.json")}))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--final", type=Path)
    mode.add_argument("--first-only", action="store_true", help="Seal the first decision before truth is available")
    parser.add_argument("--freeze-sha256", required=True)
    params = parser.parse_args()
    drive(SimpleNamespace(**vars(params), endpoint=None, call_seconds=1800))
