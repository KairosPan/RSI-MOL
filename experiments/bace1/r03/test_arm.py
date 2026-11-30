"""The 100-query budget counts unique accepted molecules at the receipt boundary."""
import sys
from pathlib import Path
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))
import arm


class QueryBudgetTest(unittest.TestCase):
    def setUp(self):
        self.truth = {str(i): {"blind_id": str(i)} for i in range(105)}
        self.history = list(self.truth.values())[:98]

    def test_repeats_and_order_across_the_cap(self):
        rows, rejected = arm.accept(["0", "98", "98", "99", "100", "101"], self.truth, self.history)
        self.assertFalse(rejected)
        self.assertEqual([r["blind_id"] for r in rows], ["0", "98", "98", "99"])
        self.assertEqual(len({r["blind_id"] for r in self.history + rows}), 100)

    def test_invalid_batch_reveals_nothing(self):
        self.assertEqual(arm.accept(["98", "missing"], self.truth, self.history), ([], True))

    def test_ignored_tail_cannot_reject_the_last_legal_query(self):
        rows, rejected = arm.accept(["98", "99", "missing"], self.truth, self.history)
        self.assertFalse(rejected)
        self.assertEqual([row["blind_id"] for row in rows], ["98", "99"])

    def test_duplicate_only_batch_does_not_spend_budget(self):
        rows, _ = arm.accept(["0", "1", "0"], self.truth, self.history)
        self.assertEqual(len({r["blind_id"] for r in self.history + rows}), 98)
