import csv
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

from score_trace import score
from check_pilot import check_pilot


def receipt(blind_id, value=-1, probability=0.5, status="正常"):
    return json.dumps(dict(blind_id=blind_id, affinity_pred_value=value,
                           affinity_probability_binary=probability, status=status))


class ScoreTraceTests(unittest.TestCase):
    def test_boundary_scores_and_first_seen_order(self):
        lines = [
            receipt("a"),
            receipt("b", 0, 1),
            receipt("a"),
            receipt("c", 3, 1),
            receipt("d", -4, 0.49999),
            receipt("e", -4, 1, "结构异常告警"),
            receipt("f", None, None, "技术失败"),
        ]
        summary, curve = score(lines, 0.1)
        self.assertNotIn("fixed_window", summary)
        self.assertEqual([row["blind_id"] for row in curve], list("abcdef"))
        self.assertEqual([row["G"] for row in curve], [7, 6, 4, 4, 4, 4])
        self.assertEqual([row["hit"] for row in curve], [1, 0, 0, 0, 0, 0])
        self.assertEqual([row["H"] for row in curve], [1] * 6)
        self.assertEqual([row["t"] for row in curve], list(range(1, 7)))
        self.assertEqual(curve[0]["EF"], 10.0)
        self.assertEqual(summary["H"], 1)
        self.assertEqual(summary["T"], 6)
        self.assertEqual(summary["duplicate_receipts"], 1)
        self.assertEqual(summary["gate_pass"], 3)
        self.assertEqual(summary["structure_warning"], 1)
        self.assertEqual(summary["low_probability"], 1)
        self.assertEqual(summary["technical_failure"], 1)
        self.assertAlmostEqual(summary["mean_G"], 29 / 6)
        self.assertAlmostEqual(summary["hit_rate"], 1 / 6)
        self.assertAlmostEqual(summary["EF"], (1 / 6) / 0.1)

    def test_failure_can_report_reason_as_out_of_range_probability(self):
        summary, _ = score([receipt("f", None, 1.2, "技术失败")])
        self.assertEqual(summary["technical_failure"], 1)
        self.assertEqual(summary["mean_G"], 4)
        self.assertEqual(summary["hit_rate"], 0)
        self.assertIsNone(summary["EF"])

    def test_empty_trace_and_missing_pilot(self):
        summary, curve = score([], 0.1)
        self.assertEqual(curve, [])
        self.assertEqual((summary["T"], summary["H"]), (0, 0))
        for field in ("mean_G", "hit_rate", "EF"):
            self.assertIsNone(summary[field])
        summary, _ = score([receipt("a")])
        self.assertIsNone(summary["EF"])
        self.assertIsNone(summary["p0"])

    def test_short_voluntary_stop_carries_hits_only(self):
        lines = [receipt("miss", 0), receipt("miss", 0), receipt("hit")]
        summary, curve = score(lines, run_status="voluntary-stop")
        window = summary["fixed_window"]
        self.assertEqual(window["B"], 100)
        self.assertEqual(window["AUHC"], 99 / 100)
        self.assertEqual(window["H_at"], {"25": 1, "50": 1, "100": 1, "150": 1})
        self.assertEqual((len(curve), summary["T"], summary["hit_rate"]), (2, 2, 0.5))
        empty, _ = score([], run_status="voluntary-stop")
        self.assertEqual(empty["fixed_window"]["AUHC"], 0)
        self.assertIsNone(empty["hit_rate"])

    def test_short_interrupted_or_unknown_trace_has_only_observed_slices(self):
        lines = [receipt(str(i)) for i in range(50)]
        for status in ["unknown", "interrupted"]:
            with self.subTest(status=status):
                summary, _ = score(lines, run_status=status)
                window = summary["fixed_window"]
                self.assertIsNone(window["AUHC"])
                self.assertEqual(window["H_at"], {"25": 25, "50": 50, "100": None,
                                                 "150": None})

    def test_observed_window_excludes_later_hits(self):
        lines = [receipt(str(t), -1 if t in (1, 70, 101) else 0) for t in range(1, 102)]
        for trace in [lines[:100], lines]:
            with self.subTest(T=len(trace)):
                summary, _ = score(trace, run_status="interrupted")
                window = summary["fixed_window"]
                self.assertEqual(window["AUHC"], (100 + 31) / 100)
                self.assertEqual(window["H_at"], {"25": 1, "50": 1, "100": 2, "150": None})

    def test_invalid_receipts_conflicts_and_pilot(self):
        bad_lines = ["", "[]", "{}", receipt(""), receipt(" a"),
                     receipt("x", True), receipt("x", None), receipt("x", probability=1.1),
                     receipt("x", probability=-0.1, status="结构异常告警"),
                     receipt("x", float("inf")), receipt("x", float("nan"), status="技术失败"),
                     receipt("x", status="unknown"),
                     receipt("x")[:-1] + ', "blind_id":"y"}',
                     receipt("x")[:-1] + ', "extra":0}']
        for bad in bad_lines:
            with self.subTest(bad=bad), self.assertRaisesRegex(ValueError, "line 2"):
                score([receipt("first"), bad])
        with self.assertRaisesRegex(ValueError, "line 2: conflicting"):
            score([receipt("a"), receipt("a", 0)])
        for p0 in [0, -0.1, 1.1, float("nan")]:
            with self.subTest(p0=p0), self.assertRaisesRegex(ValueError, "p0"):
                score([], p0)

    def test_cli_json_and_new_curve_file(self):
        with tempfile.TemporaryDirectory() as tmp:
            trace = Path(tmp, "test.jsonl")
            curve = Path(tmp, "test.csv")
            trace.write_text(receipt("a") + "\n" + receipt("a") + "\n", encoding="utf-8")
            script = Path(__file__).with_name("score_trace.py")
            command = [sys.executable, "-B", str(script), str(trace), "--p0", "0.1",
                       "--curve", str(curve), "--run-status", "voluntary-stop"]
            result = subprocess.run(command, capture_output=True, text=True, check=True)
            summary = json.loads(result.stdout)
            self.assertEqual(summary["H"], 1)
            self.assertEqual(summary["fixed_window"]["AUHC"], 1)
            with curve.open(encoding="utf-8", newline="") as stream:
                rows = list(csv.DictReader(stream))
            self.assertEqual(len(rows), 1)
            self.assertEqual(float(rows[0]["EF"]), 10)
            before = curve.read_bytes()
            result = subprocess.run(command, capture_output=True, text=True)
            self.assertNotEqual(result.returncode, 0)
            self.assertEqual(before, curve.read_bytes())


class PilotTests(unittest.TestCase):
    def setUp(self):
        self.ids = [f"fixture_{i:03d}" for i in range(100)]

    def batch(self, hits):
        return [receipt(blind_id) if i < hits else receipt(blind_id, None, None, "技术失败")
                for i, blind_id in enumerate(self.ids)]

    def test_release_at_inclusive_thresholds_and_redraw_outside(self):
        for hits, decision in [(0, "redraw"), (4, "redraw"), (5, "release"),
                               (15, "release"), (16, "redraw")]:
            with self.subTest(hits=hits):
                batch = self.batch(hits)
                report = check_pilot(self.ids, list(reversed(batch)) + batch[:1])
                self.assertEqual(report["decision"], decision)
                self.assertEqual(report["pilot_hit_rate"], hits / 100)
                self.assertEqual(report["p0"], hits / 100 if decision == "release" else None)
                self.assertEqual(report["technical_failure"], 100 - hits)
                self.assertEqual(report["duplicate_receipts"], 1)

    def test_roster_and_receipts_must_match(self):
        batch = self.batch(5)
        cases = [
            (self.ids[:-1], batch, "registered IDs"),
            (self.ids + [self.ids[0]], batch, "duplicate ID"),
            (self.ids[:-1] + [" "], batch, "nonempty"),
            (self.ids, batch[:-1], "1 missing, 0 unexpected"),
            (self.ids, batch + [receipt("extra")], "0 missing, 1 unexpected"),
            (self.ids, batch[:-1] + [receipt("extra")], "1 missing, 1 unexpected"),
            (self.ids, batch + [receipt(self.ids[0], 6)], "conflicting"),
        ]
        for roster, receipts, pattern in cases:
            with self.subTest(pattern=pattern), self.assertRaisesRegex(ValueError, pattern):
                check_pilot(roster, receipts)

    def test_cli_exit_codes_and_no_metrics_for_incomplete_batch(self):
        with tempfile.TemporaryDirectory() as tmp:
            roster = Path(tmp, "roster.txt")
            trace = Path(tmp, "receipts.jsonl")
            roster.write_text("\n".join(self.ids), encoding="utf-8-sig")
            script = Path(__file__).with_name("check_pilot.py")
            command = [sys.executable, "-B", str(script), str(roster), str(trace)]
            for batch, code in [(self.batch(5), 0), (self.batch(4), 1), (self.batch(5)[:-1], 2)]:
                with self.subTest(code=code):
                    trace.write_text("\n".join(batch), encoding="utf-8-sig")
                    result = subprocess.run(command, capture_output=True, text=True)
                    self.assertEqual(result.returncode, code)
                    if code == 2:
                        self.assertEqual(result.stdout, "")
                    else:
                        self.assertEqual(json.loads(result.stdout)["pilot_n"], 100)


if __name__ == "__main__":
    unittest.main()
