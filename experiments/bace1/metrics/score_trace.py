"""Recompute P2 metrics from final oracle receipts in accepted query order.

Input is UTF-8 JSONL. Each line contains exactly blind_id (string),
affinity_pred_value (number), affinity_probability_binary (number) and status
(正常, 结构异常告警 or 技术失败). A final technical failure can have null values.
The input covers one run and uses final receipts after any oracle-side retry.
Use the controller's recorded run status for fixed-window analysis. A short
trace alone provides no evidence that the agent chose to stop.
"""

import argparse
import csv
import json
import math
from pathlib import Path
import sys


EXPECTED = {"blind_id", "affinity_pred_value", "affinity_probability_binary", "status"}
CURVE_FIELDS = ("t", "blind_id", "G", "hit", "mean_G", "H", "hit_rate", "EF")
PRIMARY_WINDOW = 100
REFERENCE_SLICES = (25, 50, PRIMARY_WINDOW, 150)
RUN_STATUSES = ("unknown", "voluntary-stop", "interrupted")


def unique_keys(pairs):
    obj = {}
    for key, value in pairs:
        if key in obj:
            raise ValueError(f"duplicate JSON key {key!r}")
        obj[key] = value
    return obj


def read_receipt(line):
    receipt = json.loads(line, object_pairs_hook=unique_keys)
    if not isinstance(receipt, dict) or set(receipt) != EXPECTED:
        raise ValueError("expected an object with exactly " + ", ".join(sorted(EXPECTED)))
    blind_id = receipt["blind_id"]
    if not isinstance(blind_id, str) or not blind_id or blind_id.strip() != blind_id:
        raise ValueError("blind_id must be a nonempty string without surrounding whitespace")
    status = receipt["status"]
    if status not in ("正常", "结构异常告警", "技术失败"):
        raise ValueError(f"unknown status {status!r}")
    for key in ("affinity_pred_value", "affinity_probability_binary"):
        value = receipt[key]
        if value is None and status == "技术失败":
            continue
        if type(value) not in (float, int) or not math.isfinite(value):
            raise ValueError(f"{key} must be a finite number, or null for 技术失败")
    probability = receipt["affinity_probability_binary"]
    # An out-of-range probability can itself be the reason for a technical failure.
    if status != "技术失败" and not 0 <= probability <= 1:
        raise ValueError("probability outside [0, 1] requires status 技术失败")
    return receipt


def fixed_window(curve, run_status):
    if run_status not in RUN_STATUSES:
        raise ValueError(f"unknown run status {run_status!r}")

    observed = len(curve)
    stopped_hits = None
    if run_status == "voluntary-stop":
        stopped_hits = curve[-1]["H"] if curve else 0
    hits_at = {str(t): curve[t - 1]["H"] if t <= observed else stopped_hits
               for t in REFERENCE_SLICES}

    hits_at_window = hits_at[str(PRIMARY_WINDOW)]
    auhc = None
    if hits_at_window is not None:
        area = sum(row["H"] for row in curve[:PRIMARY_WINDOW])
        remaining = max(0, PRIMARY_WINDOW - observed)
        auhc = (area + remaining * hits_at_window) / PRIMARY_WINDOW

    return dict(run_status=run_status, B=PRIMARY_WINDOW, AUHC=auhc, H_at=hits_at)


def score(lines, p0=None, *, run_status=None):
    if p0 is not None and not 0 < p0 <= 1:
        raise ValueError("p0 must be a measured pilot hit fraction in (0, 1]")
    seen = {}
    curve = []
    counts = dict(gate_pass=0, low_probability=0, structure_warning=0, technical_failure=0)
    hits = 0
    duplicates = 0
    mean_g = 0.0
    for number, line in enumerate(lines, 1):
        try:
            receipt = read_receipt(line)
        except (ValueError, OverflowError) as error:
            raise ValueError(f"line {number}: {error}") from error
        blind_id = receipt["blind_id"]
        if blind_id in seen:
            if receipt != seen[blind_id]:
                raise ValueError(f"line {number}: conflicting final receipts for {blind_id!r}")
            duplicates += 1
            continue
        seen[blind_id] = receipt
        status = receipt["status"]
        g = 4.0
        hit = 0
        if status == "技术失败":
            counts["technical_failure"] += 1
        elif status == "结构异常告警":
            counts["structure_warning"] += 1
        elif receipt["affinity_probability_binary"] < 0.5:
            counts["low_probability"] += 1
        else:
            counts["gate_pass"] += 1
            q = 6 - receipt["affinity_pred_value"]
            g = max(4.0, q)
            hit = int(q >= 7)
        t = len(seen)
        hits += hit
        mean_g += (g - mean_g) / t
        hit_rate = hits / t
        ef = hit_rate / p0 if p0 is not None else None
        if ef is not None and not math.isfinite(ef):
            raise ValueError("p0 is too small to represent the enrichment factor")
        curve.append(dict(t=t, blind_id=blind_id, G=g, hit=hit, mean_G=mean_g,
                          H=hits, hit_rate=hit_rate, EF=ef))
    last = curve[-1] if curve else {}
    summary = dict(T=len(seen), H=hits, mean_G=last.get("mean_G"),
                   hit_rate=last.get("hit_rate"), p0=p0, EF=last.get("EF"),
                   duplicate_receipts=duplicates, **counts)
    if run_status is not None:
        summary["fixed_window"] = fixed_window(curve, run_status)
    return summary, curve


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("trace", type=Path, help="one final receipt per UTF-8 JSONL line")
    parser.add_argument("--p0", type=float, help="empirical hit fraction from the admitted pilot")
    parser.add_argument("--curve", type=Path, help="new CSV path for cumulative metrics")
    parser.add_argument("--run-status", choices=RUN_STATUSES, default="unknown",
                        help="controller-recorded outcome; only voluntary-stop carries H forward "
                             "after the final query (default: unknown)")
    args = parser.parse_args()
    try:
        with args.trace.open(encoding="utf-8-sig") as stream:
            summary, curve = score(stream, args.p0, run_status=args.run_status)
        if args.curve is not None:
            with args.curve.open("x", encoding="utf-8", newline="") as stream:
                writer = csv.DictWriter(stream, fieldnames=CURVE_FIELDS)
                writer.writeheader()
                writer.writerows(curve)
    except (ValueError, OSError) as error:
        parser.exit(2, f"score_trace: {error}\n")
    print(json.dumps(summary, ensure_ascii=False, indent=2, allow_nan=False))


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    main()
