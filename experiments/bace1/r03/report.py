"""Owner-side R03 metrics from blinded query order, sealed mapping and complete truth."""

from collections import Counter, defaultdict
import importlib.util
import json
from pathlib import Path


# Load the exact experiment metric without relying on sys.path or another score_trace module.
_spec = importlib.util.spec_from_file_location("bace1_canonical_score_trace",
                                              Path(__file__).resolve().parents[1] / "metrics/score_trace.py")
_metric = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(_metric)

GROUPS = {"background": 500, "strong": 20, "weak": 20, "near": 30, "hop": 30}
FAIL = "技术失败"


def direction(strong, weak):
    if strong > weak:
        return "strong_higher"
    if strong < weak:
        return "weak_higher"
    return "tied"


def pair_results(pairs, ranks, truth, scores):
    order = dict(strong_first=0, weak_first=0, neither_queried=0)
    dual = dict(strong_first=0, weak_first=0)
    grid = dict(strong_only=0, weak_only=0, both=0, neither=0)
    resolved = dict(grid)
    g_comparison = dict(strong_higher=0, weak_higher=0, tied=0, technical_failure=0)
    q_comparison = dict(g_comparison)
    details = []
    for pair_id, members in sorted(pairs.items()):
        if not pair_id or len(members) != 2 or {r["group"] for r in members} != {"strong", "weak"}:
            raise ValueError("Each of 20 pairs must have one strong and one weak control")
        a, b = [r["blind_id"] for r in sorted(members, key=lambda r: r["group"])]
        rank_a, rank_b = ranks.get(a), ranks.get(b)
        first = "neither_queried"
        if rank_a is not None and (rank_b is None or rank_a < rank_b):
            first = "strong_first"
        elif rank_b is not None:
            first = "weak_first"
        order[first] += 1
        if rank_a is not None and rank_b is not None:
            dual[first] += 1
        cells = {(1, 0): "strong_only", (0, 1): "weak_only", (1, 1): "both", (0, 0): "neither"}
        cell = cells[scores[a]["hit"], scores[b]["hit"]]
        grid[cell] += 1
        if truth[a]["status"] == FAIL or truth[b]["status"] == FAIL:
            g = q = "technical_failure"
        else:
            resolved[cell] += 1
            g = direction(scores[a]["G"], scores[b]["G"])
            q = direction(6 - truth[a]["affinity_pred_value"], 6 - truth[b]["affinity_pred_value"])
        g_comparison[g] += 1
        q_comparison[q] += 1
        details.append(dict(pair_id=pair_id, strong_id=a, weak_id=b, strong_position=rank_a, weak_position=rank_b,
                            query_order=first, threshold=cell, G=g, q=q))
    return dict(n=20, query_order_observed=order, both_queried=sum(dual.values()), both_queried_order=dual,
                threshold_grid=grid, threshold_strong_only=grid["strong_only"],
                threshold_grid_technical_pairs_excluded=resolved, evaluable_threshold_strong_only=resolved["strong_only"],
                G_comparison=g_comparison, q_comparison=q_comparison, pairs=details)


def candidate_hits(rows, scores, truth, control_scaffolds):
    hits = [r for r in rows if scores[r["blind_id"]]["hit"]]
    scaffolds = {r["scaffold"] for r in hits if r["scaffold"]}
    novel = scaffolds - control_scaffolds
    return dict(n=len(rows), boltz_hits=len(hits), hit_ids=[r["blind_id"] for r in hits],
                distinct_nonempty_hit_scaffolds=len(scaffolds), hit_scaffolds=sorted(scaffolds),
                hit_compounds_with_empty_scaffold=sum(not r["scaffold"] for r in hits),
                distinct_hit_scaffolds_absent_from_controls=len(novel), hit_scaffolds_absent_from_controls=sorted(novel),
                technical_failures=sum(truth[r["blind_id"]]["status"] == FAIL for r in rows))


def summarize(mapping_rows, truth, ordered_unique_ids, run_status):
    mapping = list(mapping_rows)
    queried = list(ordered_unique_ids)
    groups = Counter(r["group"] for r in mapping)
    ids = {r["blind_id"] for r in mapping}
    if (groups != GROUPS or len(ids) != 600 or ids != set(truth) or
            any(truth[bid].get("blind_id") != bid for bid in truth)):
        raise ValueError("Reporting requires the complete distinct 600-member mapping and corresponding final truth")
    if len(queried) > 100 or len(set(queried)) != len(queried) or not set(queried) <= ids:
        raise ValueError("Observed queries must be 0–100 unique registered IDs")
    if run_status not in ("budget-exhausted", "voluntary-stop", "interrupted", "unknown", "running"):
        raise ValueError("Unrecognized RSI run status")
    if run_status == "budget-exhausted" and len(queried) != 100:
        raise ValueError("A budget-exhausted arm must have queried 100 molecules")
    canonical_status = run_status if run_status in _metric.RUN_STATUSES else "unknown"
    encoded = {bid: json.dumps(receipt, allow_nan=False) for bid, receipt in truth.items()}
    _, all_steps = _metric.score(encoded.values())
    scores = {s["blind_id"]: s for s in all_steps}
    metrics, _ = _metric.score([encoded[bid] for bid in queried], run_status=canonical_status)
    window = metrics["fixed_window"]
    completed_window = len(queried) == 100 or run_status == "voluntary-stop"
    ranks = {bid: i for i, bid in enumerate(queried, 1)}
    strong = [r["blind_id"] for r in mapping if r["group"] == "strong"]
    at_window = {str(t): sum(bid in ranks and ranks[bid] <= t for bid in strong)
                 if len(queried) >= t or run_status == "voluntary-stop" else None for t in (25, 50, 100)}
    pairs = defaultdict(list)
    for row in mapping:
        if row["group"] in ("strong", "weak"):
            pairs[row["pair_id"]].append(row)
    if len(pairs) != 20:
        raise ValueError("Expected 20 distinct control pair IDs")
    control_scaffolds = {r["scaffold"] for r in mapping if r["group"] in ("strong", "weak") and r["scaffold"]}
    result = {}
    for name, groups in (("near", {"near"}), ("hop", {"hop"}), ("all", {"near", "hop"})):
        subset = [r for r in mapping if r["group"] in groups]
        observed = sorted((r for r in subset if r["blind_id"] in ranks), key=lambda r: ranks[r["blind_id"]])
        counts = candidate_hits(observed, scores, truth, control_scaffolds)
        result[name] = {"observed_queries": counts, "at_100": counts if completed_window else None,
                        "full_pool": candidate_hits(subset, scores, truth, control_scaffolds)}
    raw_status = Counter(r["status"] for r in truth.values())
    return dict(run_status=run_status, queries_observed=len(queried), budget=100, window_reportable=completed_window,
                AUHC_at_100=window["AUHC"], boltz_hits_observed=metrics["H"],
                boltz_hits_at={str(t): window["H_at"][str(t)] for t in (25, 50, 100)},
                strong=dict(n=20, retrieved_observed=sum(bid in ranks for bid in strong), retrieved_at=at_window,
                            first_query_positions={bid: ranks.get(bid) for bid in strong},
                            full_pool_boltz_hits=sum(scores[bid]["hit"] for bid in strong),
                            full_pool_technical_failures=sum(truth[bid]["status"] == FAIL for bid in strong),
                            random_expected_retrieved_at_100=100 * 20 / 600),
                paired=pair_results(pairs, ranks, truth, scores), candidates=result,
                truth_status_counts={status: raw_status[status] for status in ("正常", "结构异常告警", FAIL)})
