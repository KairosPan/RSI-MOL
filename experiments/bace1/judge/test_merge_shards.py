"""Order, coverage and GPU lock regression tests on disposable synthetic shards."""

from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import merge_shards as merger


def save_json(path, obj):
    path.write_bytes((merger.encode(obj) + "\n").encode())


class MergeTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.pool = self.root / "input.csv"
        self.ids = [f"sim{i:03d}" for i in range(100)]
        self.pool.write_bytes(("blind_id,canonical_smiles,inchikey\n" + "".join(
            f"{bid},test,{bid}-KEY\n" for bid in self.ids)).encode())
        self.workers = [self.root / "worker-0", self.root / "worker-1"]
        pool_hash = merger.digest(self.pool)
        self.enterContext(patch.object(merger, "POOL_SHA256", pool_hash))
        for index, worker in enumerate(self.workers):
            worker.mkdir()
            save_json(worker / "manifest.json", {
                "scope": "synthetic", "pool_sha256": pool_hash, "stage": "pilot",
                "environment": {"gpu": "NVIDIA A100", "driver": "fixture"},
                "shard": {"count": 2, "index": index}, "roster_sha256": merger.roster_hash(self.ids),
            })
            (worker / "roster.txt").write_bytes(("\n".join(self.ids) + "\n").encode())
            lines = []
            for i in range(index, len(self.ids), 2):
                r = {"blind_id": self.ids[i], "affinity_pred_value": None,
                     "affinity_probability_binary": None, "status": "技术失败"}
                lines.append(merger.encode(r))
                folder = worker / f"{i + 1:03d}"
                folder.mkdir()
                save_json(folder / "final.json", r)
                for attempt in ("launch-0001", "launch-0002"):
                    step = folder / attempt
                    step.mkdir()
                    save_json(step / "completed.json", {"receipt": r})
                    save_json(step / "candidate.yaml", {"sequences": [{"ligand": {"id": "L", "smiles": "test"}}]})
            (worker / "receipts.jsonl").write_bytes(("\n".join(lines) + "\n").encode())
            merger.write_completion(worker, len(lines))

    def test_shards_reverse_arrival_order_and_failure_gate(self):
        out = self.root / "merged"
        result = merger.merge(self.pool, list(reversed(self.workers)), out)
        self.assertEqual(result["complete_n"], 100)
        self.assertEqual([merger.read_receipt(s)["blind_id"] for s in
                          (out / "receipts.jsonl").read_text(encoding="utf-8").splitlines()], self.ids)
        self.assertEqual(merger.load(out / "pilot_gate.json")["decision"], "redraw")
        self.assertNotIn("shard", merger.load(out / "manifest.json"))
        self.assertTrue((out / "100/launch-0002/completed.json").is_file())

    def test_gpu_drift_duplicate_shards_and_missing_attempt(self):
        out = self.root / "merged"
        with self.assertRaisesRegex(ValueError, "repeated shard"):
            merger.merge(self.pool, [self.workers[0]] * 2, out)
        path = self.workers[0] / "manifest.json"
        original = path.read_bytes()
        manifest = merger.load(path)
        manifest["environment"]["driver"] = "changed"
        save_json(path, manifest)
        merger.write_completion(self.workers[0], 50)
        with self.assertRaisesRegex(ValueError, "drift"):
            merger.merge(self.pool, self.workers, out)
        path.write_bytes(original)
        merger.write_completion(self.workers[0], 50)
        (self.workers[0] / "001/launch-0001/completed.json").unlink()
        with self.assertRaisesRegex(ValueError, "completed attempts"):
            merger.merge(self.pool, self.workers, out)
        self.assertFalse(out.exists())
