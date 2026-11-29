"""Evaluate the P2 pilot hit-rate gate using its pre-registered 100 blind IDs.

This evaluator-side gate covers the pilot hit rate only. The evaluator must
separately verify molecule-level disjointness between all pilots and the pool.
Exit codes: 0 = passed, 1 = redraw required, 2 = invalid or incomplete evidence.
"""

import argparse
import json
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parent))
from score_trace import score


PILOT_SIZE = 100


def check_pilot(roster, receipts):
    expected = set()
    for number, line in enumerate(roster, 1):
        blind_id = line.rstrip("\r\n")
        if not blind_id or blind_id.strip() != blind_id:
            raise ValueError(f"roster line {number}: expected one nonempty blind ID")
        if blind_id in expected:
            raise ValueError(f"roster line {number}: duplicate ID {blind_id!r}")
        expected.add(blind_id)
    if len(expected) != PILOT_SIZE:
        raise ValueError(f"expected {PILOT_SIZE} registered IDs, found {len(expected)}")

    summary, curve = score(receipts)
    actual = {row["blind_id"] for row in curve}
    missing = expected - actual
    extra = actual - expected
    if missing or extra:
        raise ValueError(f"receipt IDs differ from roster: {len(missing)} missing, "
                         f"{len(extra)} unexpected")

    hits = summary["H"]
    rate = hits / PILOT_SIZE
    passed = 5 <= hits <= 15
    return {
        "scope": "pilot_hit_rate_only",
        "decision": "release" if passed else "redraw",
        "pilot_n": PILOT_SIZE,
        "H": hits,
        "pilot_hit_rate": rate,
        "p0": rate if passed else None,
        "technical_failure": summary["technical_failure"],
        "duplicate_receipts": summary["duplicate_receipts"],
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("roster", type=Path, help="UTF-8 file of the 100 pre-registered blind IDs")
    parser.add_argument("receipts", type=Path, help="UTF-8 JSONL of final oracle receipts")
    args = parser.parse_args()
    try:
        with args.roster.open(encoding="utf-8-sig") as roster:
            with args.receipts.open(encoding="utf-8-sig") as receipts:
                report = check_pilot(roster, receipts)
    except (OSError, ValueError) as error:
        parser.exit(2, f"check_pilot: {error}\n")
    print(json.dumps(report, indent=2, allow_nan=False))
    return 0 if report["decision"] == "release" else 1


if __name__ == "__main__":
    raise SystemExit(main())
