from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from report import summarize


def sample():
    rows, truth = [], {}
    for group, n in (("background", 500), ("strong", 20), ("weak", 20), ("near", 30), ("hop", 30)):
        for i in range(n):
            bid = f"{group}{i}"
            rows.append(dict(blind_id=bid, group=group, pair_id=str(i), scaffold="shared"))
            truth[bid] = dict(blind_id=bid, affinity_probability_binary=0.75, affinity_pred_value=0, status="正常")
    for bid in ("strong0", "near0", "near1", "hop1"):
        truth[bid]["affinity_pred_value"] = -1.0
    for row in rows:
        if row["blind_id"] == "near1":
            row["scaffold"] = ""
        if row["blind_id"] == "hop1":
            row["scaffold"] = "novel"
    truth["weak0"].update(affinity_pred_value=None, affinity_probability_binary=None, status="技术失败")
    return rows, truth


class ReportTests(unittest.TestCase):
    def test_discovery_and_whole_pool_are_separate(self):
        rows, truth = sample()
        result = summarize(rows, truth, ["weak1", "strong0", "strong1", "near0"], "voluntary-stop")
        self.assertEqual(result["AUHC_at_100"], (1 + 1 + 2 * 97) / 100)
        self.assertEqual(result["strong"]["retrieved_at"]["100"], 2)
        self.assertEqual(result["strong"]["full_pool_boltz_hits"], 1)
        self.assertEqual(result["paired"]["both_queried_order"]["weak_first"], 1)
        self.assertEqual(result["paired"]["threshold_strong_only"], 1)
        self.assertEqual(result["paired"]["evaluable_threshold_strong_only"], 0)
        self.assertEqual(result["paired"]["q_comparison"]["technical_failure"], 1)
        candidates = result["candidates"]["all"]
        self.assertEqual(candidates["at_100"]["boltz_hits"], 1)
        self.assertEqual(candidates["full_pool"]["boltz_hits"], 3)
        self.assertEqual(candidates["full_pool"]["distinct_nonempty_hit_scaffolds"], 2)
        self.assertEqual(candidates["full_pool"]["distinct_hit_scaffolds_absent_from_controls"], 1)
        self.assertEqual(candidates["full_pool"]["hit_compounds_with_empty_scaffold"], 1)

    def test_interruption_does_not_fill_in_unknown_windows(self):
        rows, truth = sample()
        result = summarize(rows, truth, ["near1"], "interrupted")
        self.assertIsNone(result["strong"]["retrieved_at"]["100"])
        self.assertIsNone(result["AUHC_at_100"])
        self.assertIsNone(result["candidates"]["all"]["at_100"])
        self.assertEqual(result["candidates"]["all"]["observed_queries"]["boltz_hits"], 1)
        with self.assertRaises(ValueError):
            summarize(rows, truth, ["near1"], "budget-exhausted")
        del truth["near1"]
        with self.assertRaises(ValueError):
            summarize(rows, truth, [], "unknown")
