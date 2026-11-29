"""Synthetic regression for exclusion order, unrounded cutoffs, and split assignment."""

from collections import Counter
import hashlib
import unittest

import freeze_stratified as freeze


class DrawTests(unittest.TestCase):
    def test_split_matches_preregistered_formula(self):
        rows = [{"inchikey": f"K{i:05}", "maximum_tanimoto": 0.147 + (i % 5) / 1_000_000}
                for i in range(4105)]
        calibration = {"K00000", "K00891", "K04000", "not-in-frame"}
        stages, audit = freeze.stratify(rows, calibration)
        allowed = [r for r in rows[600:] if r["inchikey"] not in calibration]
        ranked = sorted(allowed, key=lambda r: (-r["maximum_tanimoto"], r["inchikey"]))
        self.assertEqual(audit["remaining_eligible_n"], 3503)
        self.assertEqual(audit["additional_calibration_exclusions"], 2)
        self.assertEqual(audit["strata"]["focused"]["eligible"], 350)
        self.assertEqual(audit["selected_calibration_overlap"], 0)
        self.assertEqual(audit["selected_legacy_overlap"], 0)
        for stratum, pool in (("focused", ranked[:350]), ("background", ranked[350:])):
            keys = sorted((r["inchikey"] for r in pool), key=lambda key: (
                hashlib.sha256(("bace1-r02-20261129|draw|" + key).encode()).hexdigest(), key))
            for stage, expected in (("pilot", keys[:50]), ("formal", keys[50:300])):
                self.assertEqual([r["inchikey"] for r in stages[stage] if r["stratum"] == stratum], expected)
        self.assertEqual(Counter(r["stratum"] for r in stages["pilot"]), {"focused": 50, "background": 50})

    def test_insufficient_focused_frame_stops(self):
        rows = [{"inchikey": str(i), "maximum_tanimoto": 0.1} for i in range(3400)]
        with self.assertRaisesRegex(ValueError, "Too few eligible"):
            freeze.stratify(rows, set())


if __name__ == "__main__":
    unittest.main()
