"""Offline owner-side oracle broker and paired analysis. Never mount this DB in an agent."""

import argparse
from collections import Counter
from contextlib import closing
import csv
from dataclasses import dataclass
import hashlib
import io
import json
import math
import os
from pathlib import Path
import re
import sqlite3
import sys
import tempfile

sys.path.insert(0, str(Path(__file__).resolve().parent / "metrics"))
sys.path.insert(1, str(Path(__file__).resolve().parent))
from check_pilot import check_pilot
from freeze_pool import FROZEN
from judge import run_judge_l4 as run_judge
from judge import run_judge_b200, run_judge_r02
from judge.gpu_policy import gpu_matches
from judge import gpu_policy_b200
from score_trace import PRIMARY_WINDOW, read_receipt, score, unique_keys


ARMS = ("rsi", "static")
R02_PHASE1_SEED = "b200-v0001-stratified-r02-phase1-01"


class OutOfPool(ValueError):
    """An invalid, logged batch that the asking arm may correct in a new batch."""


def require(condition, message):
    if not condition:
        raise ValueError(message)


def encode(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False)


def sha(data):
    return hashlib.sha256(data).hexdigest()


def document(data):
    return json.loads(data, object_pairs_hook=unique_keys)


def csv_rows(raw, columns, n, *, exact=False):
    reader = csv.DictReader(io.StringIO(raw.decode("utf-8-sig"), newline=""), strict=True)
    header = reader.fieldnames or []
    require(len(header) == len(set(header)) and
            (header == columns if exact else set(columns) <= set(header)), "invalid pool CSV columns")
    rows = list(reader)
    require(len(rows) == n, f"expected exactly {n} molecules")
    for row in rows:
        require(None not in row and all(row[c] and not any(ch.isspace() for ch in row[c])
                                        for c in columns), "empty or malformed pool row")
    require(len({r["blind_id"] for r in rows}) == n, "duplicate pool ID")
    return rows


def registered_judge(lock_sha256):
    for judge in (run_judge, run_judge_b200):
        if sha(judge.LOCK_FILE.read_bytes()) == lock_sha256:
            return judge
    raise ValueError("pair was frozen against a different judge lock")


@dataclass(frozen=True)
class RegisteredRound:
    receipt: dict
    sha256: str
    configuration: dict


def read_registration(path, expected_sha256):
    if path is None and expected_sha256 is None:
        return None
    require(path is not None and expected_sha256 is not None,
            "provide both --registration and its independently frozen --registration-sha256")
    receipt = run_judge_r02.read_registration(path, expected_sha256)
    here = Path(__file__).resolve().parent
    require(receipt.get("preregistration_sha256") == sha((here / "protocol-stratified-r02.md").read_bytes()) and
            re.fullmatch(r"[0-9a-f]{64}", receipt.get("pool_manifest_sha256", "")),
            "round registration does not bind the protocol and pool manifest")
    if "initial_arms" in receipt or "arm_plan_sha256" in receipt:
        require(receipt.get("initial_arms") == ["rsi"] and
                receipt.get("arm_plan_sha256") == sha((here / "r02-rsi-arm.md").read_bytes()),
                "unrecognized arm selection or arm plan fingerprint")
    run_judge_r02.verify_measurement_plan(receipt, here / "r02-pilot-baseline.md")
    runtime = here / "calibration" / "run.py"
    config = run_judge_r02.expected_configuration(receipt, expected_sha256, run_judge_b200, sha(runtime.read_bytes()))
    return RegisteredRound(receipt, expected_sha256, config)


def validate_judge_environment(actual, lock, registered=None):
    profile = lock["gpu_profile"]
    family = profile["family"]
    if registered is not None:
        require(family == "B200", "registered round requires the frozen B200 software lock")
        run_judge_r02.validate_hardware_identity(registered.receipt, actual)
        hardware_matches = True
    elif family == "B200":
        hardware_matches = gpu_policy_b200.environment_matches(profile, actual)
    else:
        hardware_matches = family == "L4" and gpu_matches(
            profile, actual.get("gpu"), actual.get("gpu_memory_bytes"), actual.get("compute_capability"))
    require(hardware_matches and family == actual.get("gpu_family")
            and actual["system"] == "Linux" and actual["architecture"] == lock["architecture"] and actual["driver"]
            and isinstance(actual.get("libc"), list) and len(actual["libc"]) == 2 and all(actual["libc"])
            and actual["versions"] == lock["packages"] and actual["python"] == lock["python"]
            and actual["torch_build"] == lock["torch_build"] and actual["torch_cuda"] == lock["torch_cuda"],
            f"judge does not meet this round's {family} lock")


def admitted_pair_environment(config, registered=None):
    judge = registered_judge(config.get("lock_sha256"))
    environment = config.get("judge_environment", {})
    if registered is None:
        require("round_registration_sha256" not in config, "registered pair requires its external registration")
    else:
        r = registered.receipt
        require(judge is run_judge_b200 and config.get("round_registration_sha256") == registered.sha256 and
                config.get("judge_run_id") == r["run_id"] and config.get("judge_partition") == r["partition"] and
                config.get("public_csv_sha256") == r["public_sha256"] and
                config.get("pilot_policy", "gated") == r.get("pilot_policy", "gated") and
                config.get("pilot_plan_sha256") == r.get("pilot_plan_sha256") and
                config.get("pilot_pool_sha256") == r["pilot_sha256"] and
                config.get("formal_pool_sha256") == r["formal_sha256"] and
                config.get("pool_manifest_sha256") == r["pool_manifest_sha256"] and
                config.get("initial_arms") == r.get("initial_arms") and
                config.get("arm_plan_sha256") == r.get("arm_plan_sha256") and
                config.get("judge_configuration_sha256") == sha(encode(registered.configuration).encode()),
                "pair freeze differs from external round registration or judge configuration")
        if run_judge_r02.measure_only(r):
            h = config.get("pilot_hits")
            require(config.get("admission") == "completion_only" and config.get("pilot_n") == 100 and
                    type(h) is int and 0 <= h <= 100 and type(config["p0"]) is float and config["p0"] == h / 100 and
                    "pilot_gate_sha256" not in config and all(re.fullmatch("[0-9a-f]{64}", config.get(k, ""))
                    for k in ("pilot_manifest_sha256", "pilot_summary_sha256", "pilot_receipts_sha256")),
                    "pair freeze lacks the completed pilot measurement")
    validate_judge_environment(environment, document(judge.LOCK_FILE.read_bytes()), registered)
    return environment


def read_stage(stage, pool, results, lock, registered=None):
    n = 100 if stage == "pilot" else 500
    raw = pool.read_bytes()
    rows = csv_rows(raw, ["blind_id", "canonical_smiles", "inchikey"], n)
    keys = {row["inchikey"] for row in rows}
    require(len(keys) == n, "duplicate full InChIKey")
    ids = [row["blind_id"] for row in rows]
    manifest_data = (results / "manifest.json").read_bytes()
    manifest = document(manifest_data)
    roster = (results / "roster.txt").read_bytes()
    require(roster.decode("utf-8-sig").splitlines() == ids, "registered roster differs from pool")
    require(manifest["scope"] == "P2 BACE1 4DJX A Boltz-2 rank-0" and "shard" not in manifest and
            manifest["stage"] == stage and manifest["pool_sha256"] == sha(raw) and
            manifest["roster_sha256"] == sha(roster), "judge manifest differs from pool or roster")
    config = manifest["configuration"]
    require(config["lock_sha256"] == sha(lock), "judge lock fingerprint differs")
    judge = registered_judge(config["lock_sha256"])
    if registered is not None:
        require(judge is run_judge_b200 and manifest["pool_sha256"] == registered.receipt[stage + "_sha256"] and
                config == registered.configuration, "stage differs from the registered pool or judge configuration")
        if stage == "formal" and run_judge_r02.measure_only(registered.receipt):
            require(manifest.get("admission") == "completion_only" and type(manifest.get("p0")) is float and
                    manifest.get("initial_arms") == ["rsi"] and
                    manifest.get("pilot_plan_sha256") == registered.receipt["pilot_plan_sha256"] and
                    "pilot_gate_sha256" not in manifest, "formal manifest contradicts the registered baseline measurement")
        require("direct_formal_plan_sha256" not in manifest and manifest.get("admission") != "direct_formal",
                "pilot completion required before formal admission")
    else:
        require("round_registration_sha256" not in config, "stage requires its external round registration")
        if judge is run_judge_b200:
            require(manifest["pool_sha256"] == judge.POOL_HASHES[stage] and
                    isinstance(config.get("run_id"), str) and
                    re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,127}", config["run_id"]),
                    "unregistered B200 pool or missing run identifier")
        require(config["runner_sha256"] == sha(Path(judge.__file__).read_bytes()) and
                config["assets"] == judge.ASSETS and config["models"] == judge.MODELS and
                config["helpers"] == judge.HELPERS and config["options"] == judge.OPTIONS,
                "unrecognized judge build, inputs or inference options")
    validate_judge_environment(manifest["environment"], document(lock), registered)
    receipts_raw = (results / "receipts.jsonl").read_bytes()
    complete = document((results / "completion.json").read_bytes())
    require(complete["complete_n"] == n and complete["manifest_sha256"] == sha(manifest_data) and
            complete["receipts_sha256"] == sha(receipts_raw), "incomplete or mismatched completion seal")
    lines = receipts_raw.decode("utf-8-sig").splitlines()
    receipts = [read_receipt(line) for line in lines]
    require([r["blind_id"] for r in receipts] == ids, "incomplete or reordered judge receipts")
    for i, receipt in enumerate(receipts, 1):
        folder = results / f"{i:03d}"
        require(read_receipt((folder / "final.json").read_bytes()) == receipt, "final receipt mismatch")
        attempts = sorted(folder.glob("launch-*/completed.json"))
        require(1 <= len(attempts) <= 2, "missing or excess completed judge attempts")
        for j, path in enumerate(attempts):
            actual = read_receipt(encode(document(path.read_bytes())["receipt"]))
            require(actual["blind_id"] == ids[i - 1] and
                    (actual == receipt if j == len(attempts) - 1 else actual["status"] == "技术失败"),
                    "completed judge attempt conflicts with final receipt")
            spec = document((path.parent / "candidate.yaml").read_bytes())
            ligands = [s["ligand"] for s in spec["sequences"] if "ligand" in s]
            require(len(ligands) == 1 and ligands[0]["id"] == "L" and
                    ligands[0]["smiles"] == rows[i - 1]["canonical_smiles"], "judge input molecule differs")
            if actual["status"] != "技术失败":
                # Bind successful scientific reads to the archived input, rank-0 pose and affinity output.
                qc = document((path.parent / "qc" / "audit.json").read_bytes())
                for filename in ("candidate.yaml", "candidate_model_0.cif", "affinity_candidate.json"):
                    require(qc["source_sha256"][filename] == sha((path.parent / filename).read_bytes()),
                            "rank-0 source digest mismatch")
                require(read_receipt((path.parent / "qc" / "receipt.json").read_bytes()) == actual,
                        "rank-0 validation receipt mismatch")
                affinity = document((path.parent / "affinity_candidate.json").read_bytes())
                require(all(affinity[key] == actual[key] for key in
                            ("affinity_pred_value", "affinity_probability_binary")),
                        "affinity differs from rank-0 receipt")
                checks = [qc["posebusters"][k] for k in ("Sanitization", "Bond lengths", "Internal steric clash")]
                checks.append(qc["stereochemistry_preserved"])
                require(all(type(ok) is bool for ok in checks), "invalid structure gate flags")
                distance, ratio = qc["asp93_asp289_dyad_min_angstrom"], qc["min_protein_ligand_vdw_ratio"]
                require(all(type(x) in (float, int) and math.isfinite(x) and x >= 0
                            for x in (distance, ratio)), "invalid geometry measurement")
                expected_normal = distance <= 4.5 and ratio >= 0.75 and all(checks)
                require((actual["status"] == "正常") == expected_normal, "structure gates and receipt disagree")
        require(len(attempts) == 2 or receipt["status"] != "技术失败",
                "technical failure lacks the registered retry")
    return ids, keys, lines, manifest, sha(manifest_data), sha(receipts_raw)


def read_inputs(args):
    registered = read_registration(getattr(args, "registration", None), getattr(args, "registration_sha256", None))
    lock = args.lock.read_bytes()
    measured = registered is not None and run_judge_r02.measure_only(registered.receipt)
    require(args.pilot_pool is not None and args.pilot_results is not None,
            "all rounds require --pilot-pool and --pilot-results")
    pids, pkeys, pilot_lines, pm, pilot_msha, pilot_rsha = read_stage(
        "pilot", args.pilot_pool, args.pilot_results, lock, registered)
    if measured:
        summary = run_judge_r02.measure_pilot(pids, pilot_lines)
        summary_bytes = (args.pilot_results / "pilot_summary.json").read_bytes()
        require(encode(document(summary_bytes)) == encode(summary), "pilot summary differs from measured receipts")
        summary_key = "pilot_summary_sha256"
        admission = dict(admission="completion_only", pilot_policy="measure_only", p0=summary["p0"],
                         pilot_hits=summary["H"], pilot_n=summary["pilot_n"],
                         pilot_plan_sha256=registered.receipt["pilot_plan_sha256"])
    else:
        gate = check_pilot(pids, pilot_lines)
        require(gate["decision"] == "release", "pilot failed the inclusive 5–15/100 release gate")
        summary_bytes = (args.pilot_results / "pilot_gate.json").read_bytes()
        require(document(summary_bytes) == gate, "pilot gate differs from the observed receipts")
        summary_key = "pilot_gate_sha256"
        admission = dict(p0=gate["p0"])
    links = {"pilot_manifest_sha256":pilot_msha, "pilot_receipts_sha256":pilot_rsha, summary_key:sha(summary_bytes)}
    fids, fkeys, formal_lines, fm, formal_msha, formal_rsha = read_stage(
        "formal", args.formal_pool, args.formal_results, lock, registered)
    require(not (set(pids) & set(fids) or pkeys & fkeys), "pilot and formal pools overlap")
    require(fm["environment"] == pm["environment"] and fm["configuration"] == pm["configuration"],
            "GPU, environment or judge configuration drift between pilot and formal")
    require(all(fm.get(key) == digest for key, digest in links.items()) and
            (not measured or fm["p0"] == admission["p0"]), "formal run does not cite the admitted pilot")
    published = args.candidates.read_bytes()
    public_ids = [r["blind_id"] for r in csv_rows(published, ["blind_id", "smiles"], 500, exact=True)]
    require(set(public_ids) == set(fids), "public IDs differ from formal pool")
    freeze_bytes = args.pool_manifest.read_bytes()
    freeze = document(freeze_bytes)
    if registered is not None:
        require(sha(freeze_bytes) == registered.receipt["pool_manifest_sha256"] and
                freeze.get("preregistration_sha256") == registered.receipt["preregistration_sha256"] and
                freeze.get("run_id") == registered.receipt["run_id"],
                "pool manifest differs from the external round registration")
    require(freeze["public_sha256"] == sha(published) and freeze["formal_sha256"] == fm["pool_sha256"]
            and freeze["pilot_csv_sha256"] == pm["pool_sha256"], "public/private pool freeze differs")
    require(freeze["references_sha256"] == FROZEN["evaluator/source/bace1_reference_freeze.csv"] and
            freeze["pilot_n"] == 100 and freeze["formal_n"] == freeze["formal_unique_full_inchikeys"] == 500
            and freeze["pilot_overlap_full_inchikey"] == 0, "inconsistent pool exclusion manifest")
    mapping = args.pool_manifest.with_name("mapping.csv").read_bytes()
    require(sha(mapping) == freeze["mapping_sha256"], "reference exclusion evidence changed")
    rows = csv_rows(mapping, ["blind_id", "inchikey", "source_record", "reference_key", "maximum_tanimoto"], 500)
    similarities = [float(row["maximum_tanimoto"]) for row in rows]
    require({r["blind_id"] for r in rows} == set(fids) and {r["inchikey"] for r in rows} == fkeys and
            all(0 <= s <= 0.85 for s in similarities) and max(similarities) == freeze["reference_max_observed"],
            "reference exclusion or formal-map coverage failed")
    config = dict(lock_sha256=sha(lock), judge_environment=fm["environment"], pool_manifest_sha256=sha(freeze_bytes),
                  public_csv_sha256=sha(published), formal_manifest_sha256=formal_msha,
                  formal_receipts_sha256=formal_rsha, **links, **admission)
    if "run_id" in fm["configuration"]:
        config["judge_run_id"] = fm["configuration"]["run_id"]
    if registered is not None:
        require(registered.receipt["public_sha256"] == sha(published), "public freeze differs from round registration")
        require(freeze["excluded_legacy_n"] == 600 and freeze["excluded_calibration_n"] == 13 and
                freeze["selected_legacy_overlap"] == freeze["selected_calibration_overlap"] == 0,
                "missing registered historical and calibration exclusions")
        config.update(round_registration_sha256=registered.sha256, judge_partition=registered.receipt["partition"],
                      formal_pool_sha256=fm["pool_sha256"], judge_configuration_sha256=sha(encode(fm["configuration"]).encode()))
        config["pilot_pool_sha256"] = pm["pool_sha256"]
        if "initial_arms" in registered.receipt:
            config.update(initial_arms=registered.receipt["initial_arms"], arm_plan_sha256=registered.receipt["arm_plan_sha256"])
    truth = dict(zip(fids, (encode(read_receipt(line)) for line in formal_lines), strict=True))
    return config, truth


def truth_digest(truth):
    return sha(encode(sorted(truth.items())).encode("utf-8"))


def metric_build():
    folder = Path(__file__).resolve().parent / "metrics"
    return {name: sha((folder / name).read_bytes()) for name in ("score_trace.py", "check_pilot.py")}


def validate_pair_seed(phase, seed, config):
    require(phase in (1, 2) and isinstance(seed, str) and seed.strip() == seed and seed, "invalid phase or seed")
    if "round_registration_sha256" in config:
        require((phase, seed) == (1, R02_PHASE1_SEED), "pair differs from the r02 preregistered phase and seed")


def initialize(args):
    config, truth = read_inputs(args)
    validate_pair_seed(args.phase, args.seed, config)
    freeze = dict(schema=1, phase=args.phase, seed=args.seed, config=config, metrics=metric_build(),
                  truth_sha256=truth_digest(truth))
    with tempfile.TemporaryDirectory(dir=args.db.parent) as tmp:
        path = Path(tmp) / "pair.db"
        with closing(sqlite3.connect(path)) as conn, conn:
            conn.executescript("""
                CREATE TABLE freeze(data TEXT NOT NULL);
                CREATE TABLE truth(id TEXT PRIMARY KEY, receipt TEXT NOT NULL);
                CREATE TABLE arms(arm TEXT PRIMARY KEY, status TEXT NOT NULL,
                                  batches INTEGER NOT NULL, head TEXT NOT NULL);
                CREATE TABLE batches(arm TEXT NOT NULL, seq INTEGER NOT NULL, name TEXT NOT NULL,
                                     ids TEXT NOT NULL, valid INTEGER NOT NULL, digest TEXT NOT NULL,
                                     PRIMARY KEY(arm, seq), UNIQUE(arm, name));
            """)
            conn.execute("INSERT INTO freeze VALUES(?)", (encode(freeze),))
            conn.executemany("INSERT INTO truth VALUES(?, ?)", truth.items())
            conn.executemany("INSERT INTO arms VALUES(?, 'unknown', 0, '')", [(arm,) for arm in ARMS])
        # Publish a complete SQLite DB without overwriting another pair or an in-progress run.
        if os.name == "nt":
            path.rename(args.db)  # Windows rename fails if the destination already exists.
        else:
            os.link(path, args.db)
    return freeze


def connect(path, writable=False):
    return sqlite3.connect(path.resolve().as_uri() + ("?mode=rw" if writable else "?mode=ro"),
                           uri=True, timeout=30)


def frozen(conn):
    records = conn.execute("SELECT data FROM freeze").fetchall()
    require(len(records) == 1, "missing or duplicate experiment freeze")
    meta = document(records[0][0])
    validate_pair_seed(meta["phase"], meta["seed"], meta["config"])
    truth = dict(conn.execute("SELECT id,receipt FROM truth"))
    require(meta["metrics"] == metric_build(), "scoring code differs from the pair freeze")
    require(meta["schema"] == 1 and len(truth) == 500 and truth_digest(truth) == meta["truth_sha256"],
            "sealed truth changed")
    return meta, truth


def request_fields(data):
    require(isinstance(data, dict) and set(data) == {"batch_id", "ids"}, "expected batch_id and ids")
    name, ids = data["batch_id"], data["ids"]
    require(isinstance(name, str) and name and name.strip() == name, "invalid batch_id")
    require(isinstance(ids, list) and ids and all(isinstance(x, str) and x for x in ids),
            "expected a nonempty ordered list of blind IDs")
    return name, ids


def batch_digest(prev, arm, seq, name, ids, valid):
    return sha(encode([prev, arm, seq, name, ids, valid]).encode("utf-8"))


def history(conn, arm, truth):
    state = conn.execute("SELECT status,batches,head FROM arms WHERE arm=?", (arm,)).fetchone()
    require(arm in ARMS and state is not None and state[0] in ("unknown", "voluntary-stop", "interrupted"),
            "invalid arm state")
    status, expected_n, head = state
    lines = []
    prev, n, rejected = "", 0, 0
    for seq, name, data, valid, digest in conn.execute(
            "SELECT seq,name,ids,valid,digest FROM batches WHERE arm=? ORDER BY seq", (arm,)):
        ids = document(data)
        n += 1
        require(seq == n and valid == int(all(i in truth for i in ids)), "invalid batch order or membership")
        require(digest == batch_digest(prev, arm, seq, name, ids, valid), "batch digest mismatch")
        prev = digest
        if valid:
            lines.extend(truth[i] for i in ids)
        else:
            rejected += 1
    require((n, prev) == (expected_n, head), "batch history incomplete")
    return status, n, prev, lines, rejected


def submit(path, arm, request):
    name, ids = request_fields(request)
    with closing(connect(path, True)) as conn, conn:
        conn.execute("BEGIN IMMEDIATE")
        meta, truth = frozen(conn)
        require(arm in meta["config"].get("initial_arms", ARMS), "arm is outside the registered selection")
        status, n, prev, _, _ = history(conn, arm, truth)
        prior = conn.execute("SELECT ids FROM batches WHERE arm=? AND name=?", (arm, name)).fetchone()
        valid = int(all(i in truth for i in ids))
        if prior is not None:
            require(document(prior[0]) == ids, "batch_id reused with a different ordered list")
        else:
            require(status == "unknown", "arm is closed")
            seq = n + 1
            digest = batch_digest(prev, arm, seq, name, ids, valid)
            conn.execute("INSERT INTO batches VALUES(?, ?, ?, ?, ?, ?)",
                         (arm, seq, name, encode(ids), valid, digest))
            conn.execute("UPDATE arms SET batches=?, head=? WHERE arm=?", (seq, digest, arm))
    # The entire list is durably ordered before anything is returned, also after a transport retry.
    if not valid:
        raise OutOfPool("batch contains an out-of-pool ID; no receipts returned")
    return [document(truth[i]) for i in ids]


def finish(path, arm, status):
    require(status in ("voluntary-stop", "interrupted"), "invalid terminal state")
    with closing(connect(path, True)) as conn, conn:
        conn.execute("BEGIN IMMEDIATE")
        meta, truth = frozen(conn)
        require(arm in meta["config"].get("initial_arms", ARMS), "arm is outside the registered selection")
        old, *_ = history(conn, arm, truth)
        require(old in ("unknown", status), "conflicting terminal state")
        conn.execute("UPDATE arms SET status=? WHERE arm=?", (status, arm))
    return dict(arm=arm, status=status)


def report(path):
    arms = {}
    with closing(connect(path)) as conn, conn:
        conn.execute("BEGIN")
        meta, truth = frozen(conn)
        for arm in meta["config"].get("initial_arms", ARMS):
            status, n, _, lines, rejected = history(conn, arm, truth)
            summary, curve = score_arm(lines, meta["config"], status)
            arms[arm] = dict(**summary, batches=n, rejected_batches=rejected,
                             hit_query_numbers=[row["t"] for row in curve if row["hit"]])
    if meta["config"].get("initial_arms") == ["rsi"]:
        return dict(phase=meta["phase"], seed=meta["seed"], mode="single-arm", config=meta["config"], arms=arms)
    windows = [arms[arm]["fixed_window"] for arm in ARMS]
    delta = None
    if all(w["AUHC"] is not None for w in windows):
        areas = [round(w["AUHC"] * PRIMARY_WINDOW) for w in windows]
        delta = (areas[0] - areas[1]) / PRIMARY_WINDOW
    return dict(phase=meta["phase"], seed=meta["seed"], config=meta["config"], arms=arms,
                delta_AUHC100=delta)


def trace(path, arm):
    with closing(connect(path)) as conn, conn:
        conn.execute("BEGIN")
        meta, truth = frozen(conn)
        require(arm in meta["config"].get("initial_arms", ARMS), "arm is outside the registered selection")
        status, _, _, lines, _ = history(conn, arm, truth)
        summary, curve = score_arm(lines, meta["config"], status)
    return dict(phase=meta["phase"], seed=meta["seed"], arm=arm, summary=summary, curve=curve)


def score_arm(lines, config, status):
    p0 = config["p0"]
    if config.get("pilot_policy") == "measure_only" and p0 == 0:
        # With no pilot hits the enrichment denominator is zero; all other frozen metrics still apply.
        summary, curve = score(lines, None, run_status=status)
        summary["p0"] = p0
        return summary, curve
    return score(lines, p0, run_status=status)


def paired(paths):
    pairs = [report(path) for path in paths]
    require(all("delta_AUHC100" in pair for pair in pairs), "single-arm runs cannot enter paired inference")
    require(pairs and len({p["seed"] for p in pairs}) == len(pairs), "empty or repeated seed")
    require(all(p["phase"] == pairs[0]["phase"] and p["config"] == pairs[0]["config"] for p in pairs),
            "mixed phases, pools, pilot or judge fingerprint")
    deltas = [round(p["delta_AUHC100"] * PRIMARY_WINDOW) for p in pairs if p["delta_AUHC100"] is not None]
    mean = sum(deltas) / (PRIMARY_WINDOW * len(deltas)) if deltas else None
    pvalue = None
    if pairs[0]["phase"] == 2 and len(deltas) >= 8:
        # Integer sums retain ties exactly. Each sign assignment contributes one count.
        distribution = Counter({0: 1})
        for delta in deltas:
            next_dist = Counter()
            for total, count in distribution.items():
                next_dist[total + delta] += count
                next_dist[total - delta] += count
            distribution = next_dist
        threshold = abs(sum(deltas))
        pvalue = sum(c for total, c in distribution.items() if abs(total) >= threshold) / (2 ** len(deltas))
    return dict(phase=pairs[0]["phase"], complete=len(deltas), missing=len(pairs) - len(deltas),
                mean_delta_AUHC100=mean, exact_two_sided_p=pvalue,
                pairs=[{k: v for k, v in p.items() if k != "config"} for p in pairs])


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)
    init = sub.add_parser("init", help="seal one pair from completed, verified pilot/formal results")
    init.add_argument("db", type=Path)
    for name in ("pilot-pool", "pilot-results", "formal-pool", "formal-results", "candidates", "pool-manifest"):
        init.add_argument("--" + name, type=Path, required=True)
    init.add_argument("--lock", type=Path, default=run_judge.LOCK_FILE, help="the registered L4 or B200 lock for this pair")
    init.add_argument("--registration", type=Path, help="owner-only r02 registration receipt")
    init.add_argument("--registration-sha256", help="independently frozen SHA-256 of the exact r02 receipt bytes")
    init.add_argument("--seed", required=True)
    init.add_argument("--phase", type=int, choices=(1, 2), required=True)
    for command in ("submit", "close", "report", "trace"):
        op = sub.add_parser(command)
        op.add_argument("db", type=Path)
        if command != "report":
            op.add_argument("arm", choices=ARMS)
        if command == "submit":
            op.add_argument("request", type=Path, help="ordered JSON object with batch_id and ids")
        if command == "close":
            op.add_argument("status", choices=("voluntary-stop", "interrupted"))
    paired_parser = sub.add_parser("paired")
    paired_parser.add_argument("databases", type=Path, nargs="+")
    args = parser.parse_args()
    try:
        if args.command == "init":
            result = initialize(args)
        elif args.command == "submit":
            result = submit(args.db, args.arm, document(args.request.read_bytes()))
        elif args.command == "close":
            result = finish(args.db, args.arm, args.status)
        elif args.command == "report":
            result = report(args.db)
        elif args.command == "trace":
            result = trace(args.db, args.arm)
        else:
            result = paired(args.databases)
        print(json.dumps(result, ensure_ascii=True, allow_nan=False))
    except (ValueError, KeyError, TypeError, csv.Error, OSError, sqlite3.Error, OverflowError) as exc:
        parser.exit(2, f"evaluation: {exc}\n")


if __name__ == "__main__":
    main()
