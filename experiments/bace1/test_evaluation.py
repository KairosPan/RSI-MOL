"""Isolated fixtures for owner-side evidence checks, query ordering, and paired inference."""

from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from pathlib import Path
import sqlite3
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

import evaluation as ev


def receipt(blind_id, hit=True):
    return dict(blind_id=blind_id, affinity_probability_binary=1,
                affinity_pred_value=-1 if hit else 0, status="正常")


class BrokerTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.truth = {str(i): ev.encode(receipt(str(i), i < 100)) for i in range(500)}
        self.db = self.pair("first")

    def pair(self, seed, phase=2):
        db = self.root / (seed + ".sqlite")
        args = SimpleNamespace(db=db, seed=seed, phase=phase)
        with patch.object(ev, "read_inputs", return_value=({"p0": 0.1}, self.truth)):
            ev.initialize(args)
        return db

    def test_batch_cache_and_first_seen_order(self):
        req = dict(batch_id="01", ids=["490", "0", "0"])
        with ThreadPoolExecutor(2) as pool:
            replies = list(pool.map(lambda _: ev.submit(self.db, "rsi", req), range(2)))
        self.assertEqual(replies[0], [receipt("490", False), receipt("0"), receipt("0")])
        self.assertEqual(replies[0], replies[1])
        with self.assertRaisesRegex(ValueError, "different ordered list"):
            ev.submit(self.db, "rsi", dict(batch_id="01", ids=["0", "490"]))
        with self.assertRaisesRegex(ValueError, "out-of-pool"):
            ev.submit(self.db, "rsi", dict(batch_id="02", ids=["5", "unknown"]))
        ev.submit(self.db, "static", dict(batch_id="01", ids=["0", "490"]))
        ev.finish(self.db, "rsi", "voluntary-stop")
        ev.finish(self.db, "static", "voluntary-stop")
        stats = ev.report(self.db)
        rsi = stats["arms"]["rsi"]
        self.assertEqual((rsi["T"], rsi["H"], rsi["duplicate_receipts"], rsi["batches"],
                          rsi["rejected_batches"]), (2, 1, 1, 2, 1))
        self.assertAlmostEqual(stats["delta_AUHC100"], -0.01)
        self.assertEqual(ev.submit(self.db, "rsi", req), replies[0])
        with self.assertRaisesRegex(ValueError, "closed"):
            ev.submit(self.db, "rsi", dict(batch_id="03", ids=["100"]))
        with self.assertRaisesRegex(ValueError, "conflicting"):
            ev.finish(self.db, "rsi", "interrupted")

    def test_parallel_arms_are_independent_and_interruption_is_missing(self):
        with ThreadPoolExecutor(2) as pool:
            futures = [pool.submit(ev.submit, self.db, arm, dict(batch_id="x", ids=[bid]))
                       for arm, bid in zip(ev.ARMS, ("12", "489"))]
            for future in futures:
                future.result()
        ev.finish(self.db, "rsi", "interrupted")
        ev.finish(self.db, "static", "voluntary-stop")
        pair = ev.paired([self.db])
        self.assertEqual((pair["complete"], pair["missing"], pair["exact_two_sided_p"]), (0, 1, None))
        self.assertEqual(ev.report(self.db)["arms"]["rsi"]["H"], 1)
        self.assertEqual(ev.report(self.db)["arms"]["static"]["H"], 0)

    def test_exact_test_on_independent_seed_pairs_and_incomplete_pair(self):
        paths = [self.pair("s" + str(i)) for i in range(8)]
        for path in paths:
            ev.submit(path, "rsi", dict(batch_id="x", ids=["0"]))
            for arm in ev.ARMS:
                ev.finish(path, arm, "voluntary-stop")
        result = ev.paired(paths + [self.db])
        self.assertEqual((result["mean_delta_AUHC100"], result["complete"], result["missing"]), (1, 8, 1))
        self.assertEqual(result["exact_two_sided_p"], 2/256)
        self.assertIsNone(ev.paired(paths[:7])["exact_two_sided_p"])
        with self.assertRaisesRegex(ValueError, "seed"):
            ev.paired(paths + paths)
        with self.assertRaisesRegex(ValueError, "mixed phases"):
            ev.paired([paths[0], self.pair("other-phase", phase=1)])

    def test_missing_db_truth_tamper_and_truncated_history(self):
        with self.assertRaises(sqlite3.OperationalError):
            ev.report(self.root / "missing")
        ev.submit(self.db, "rsi", dict(batch_id="x", ids=["0"]))
        with closing(ev.connect(self.db, True)) as conn, conn:
            conn.execute("DELETE FROM batches")
        with self.assertRaisesRegex(ValueError, "incomplete"):
            ev.report(self.db)
        with closing(ev.connect(self.db, True)) as conn, conn:
            conn.execute("DELETE FROM truth WHERE id='0'")
        with self.assertRaisesRegex(ValueError, "truth changed"):
            ev.submit(self.db, "static", dict(batch_id="x", ids=["10"]))
        with self.assertRaises(FileExistsError):
            self.pair("first")


class EvidenceTests(unittest.TestCase):
    def test_b200_pair_accepts_only_its_registered_hardware_and_lock(self):
        judge = ev.run_judge_b200
        lock = judge.LOCK_FILE.read_bytes()
        spec = ev.document(lock)
        actual = dict(gpu="NVIDIA B200 MIG 3g.90gb", gpu_family="B200", compute_capability=[10, 0],
                      mig_mode="Enabled", mig_profile="3g.90gb", slurm_partition="b200-mig90", sm_count=60,
                      gpu_memory_bytes=90000 * 1024**2, system="Linux", driver="fixture",
                      architecture=spec["architecture"], libc=["glibc", "2.35"],
                      versions=spec["packages"], python=spec["python"],
                      torch_cuda=spec["torch_cuda"], torch_build=spec["torch_build"])
        config = dict(lock_sha256=ev.sha(lock), judge_environment=actual)
        self.assertIs(ev.registered_judge(config["lock_sha256"]), judge)
        self.assertEqual(ev.admitted_pair_environment(config), actual)
        for change in ({"gpu": "NVIDIA L4"}, {"compute_capability": [8, 9]}, {"mig_mode": "Disabled"},
                       {"gpu_memory_bytes": 45000 * 1024**2}, {"gpu_memory_bytes": 180000 * 1024**2},
                       {"slurm_partition": "dgx-b200"}, {"mig_profile": "4g.90gb"}, {"gpu_family": "L4"}):
            with self.subTest(change=change), self.assertRaisesRegex(ValueError, "B200 lock"):
                ev.admitted_pair_environment(dict(config, judge_environment={**actual, **change}))
        with self.assertRaisesRegex(ValueError, "L4 lock"):
            ev.admitted_pair_environment(dict(config, lock_sha256=ev.sha(ev.run_judge.LOCK_FILE.read_bytes())))

    def test_reads_completed_judge_layout_and_rejects_corrupted_rank_zero(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            ids = ["p" + str(i) for i in range(100)]
            pool = root / "pilot.csv"
            pool.write_bytes(("blind_id,canonical_smiles,inchikey\n" +
                              "".join(f"{x},fixture,{x}\n" for x in ids)).encode())
            roster = ("\n".join(ids) + "\n").encode()
            (root / "roster.txt").write_bytes(roster)
            lock = ev.run_judge.LOCK_FILE.read_bytes()
            env = ev.document(lock)
            actual = dict(gpu="NVIDIA L4", gpu_family="L4", compute_capability=[8, 9], gpu_memory_bytes=23034 * 1024**2,
                          system="Linux", architecture=env["architecture"], driver="fixture", libc=["glibc", "2.35"],
                          python=env["python"], versions=env["packages"], torch_cuda=env["torch_cuda"],
                          torch_build=env["torch_build"])
            config = dict(lock_sha256=ev.sha(lock), runner_sha256=ev.sha(Path(ev.run_judge.__file__).read_bytes()),
                          assets=ev.run_judge.ASSETS, models=ev.run_judge.MODELS, helpers=ev.run_judge.HELPERS,
                          options=ev.run_judge.OPTIONS)
            manifest = ev.encode(dict(stage="pilot", scope="P2 BACE1 4DJX A Boltz-2 rank-0",
                                      pool_sha256=ev.sha(pool.read_bytes()), roster_sha256=ev.sha(roster),
                                      environment=actual, configuration=config)).encode()
            (root / "manifest.json").write_bytes(manifest)
            lines = []
            for i, x in enumerate(ids, 1):
                output = root / f"{i:03d}"
                attempt = output / "launch-0001"
                qc = attempt / "qc"
                qc.mkdir(parents=True)
                r = receipt(x, i <= 5)
                line = ev.encode(r)
                lines.append(line)
                for p in (output / "final.json", qc / "receipt.json"):
                    p.write_bytes(line.encode())
                (attempt / "completed.json").write_bytes(ev.encode({"receipt":r}).encode())
                sources = {"candidate.yaml":ev.encode({"sequences":[{"ligand":{"id":"L", "smiles":"fixture"}}]}),
                           "candidate_model_0.cif":"test bytes",
                           "affinity_candidate.json": ev.encode({k:v for k, v in r.items() if k.startswith("affinity")})}
                for name, data in sources.items():
                    (attempt / name).write_bytes(data.encode())
                audit = dict(source_sha256={n:ev.sha(v.encode()) for n,v in sources.items()},
                             asp93_asp289_dyad_min_angstrom=4.5, min_protein_ligand_vdw_ratio=0.75,
                             stereochemistry_preserved=True, posebusters={"Sanitization":True,
                                 "Bond lengths":True, "Internal steric clash":True})
                (qc / "audit.json").write_bytes(ev.encode(audit).encode())
            raw = ("\n".join(lines) + "\n").encode()
            (root / "receipts.jsonl").write_bytes(raw)
            (root / "completion.json").write_bytes(ev.encode(dict(complete_n=100,
                manifest_sha256=ev.sha(manifest), receipts_sha256=ev.sha(raw))).encode())
            stage = ev.read_stage("pilot", pool, root, lock)
            self.assertEqual(ev.check_pilot(stage[0], stage[2])["p0"], 0.05)
            pair_config = dict(lock_sha256=ev.sha(lock), judge_environment=actual)
            self.assertEqual(ev.admitted_pair_environment(pair_config), actual)
            historical = ev.run_judge.LOCK_FILE.with_name("environment-lock.json").read_bytes()
            with self.assertRaisesRegex(ValueError, "different judge lock"):
                ev.admitted_pair_environment(dict(pair_config, lock_sha256=ev.sha(historical)))
            with self.assertRaisesRegex(ValueError, "L4 lock"):
                ev.admitted_pair_environment(dict(lock_sha256=ev.sha(lock)))
            for change in ({"gpu": "NVIDIA L40S"}, {"gpu": "NVIDIA A100-SXM4-40GB"},
                           {"gpu_family": "A100"}, {"compute_capability": [8, 0]},
                           {"gpu_memory_bytes": 21999 * 1024**2}, {"torch_build": "different build"}):
                altered = ev.document(manifest)
                altered["environment"].update(change)
                (root / "manifest.json").write_bytes(ev.encode(altered).encode())
                with self.subTest(change=change), self.assertRaisesRegex(ValueError, "L4 lock"):
                    ev.read_stage("pilot", pool, root, lock)
            (root / "manifest.json").write_bytes(manifest)
            (root / "001/launch-0001/candidate_model_0.cif").write_bytes(b"tampered")
            with self.assertRaisesRegex(ValueError, "source digest mismatch"):
                ev.read_stage("pilot", pool, root, lock)

    def test_cross_stage_bindings_and_public_csv(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            args = SimpleNamespace(lock=root/"lock", pilot_pool=root/"pilot.csv", formal_pool=root/"formal.csv",
                                   pilot_results=root, formal_results=root, candidates=root/"candidates.csv",
                                   pool_manifest=root/"freeze")
            raw = lambda x: ev.encode(x).encode()
            lock = raw({"test_only": True})
            args.lock.write_bytes(lock)
            pids = ["p" + str(i) for i in range(100)]
            fids = ["f" + str(i) for i in range(500)]
            plines = [ev.encode(receipt(x, i < 5)) for i, x in enumerate(pids)]
            flines = [ev.encode(receipt(x)) for x in fids]
            gate = raw(ev.check_pilot(pids, plines))
            (root / "pilot_gate.json").write_bytes(gate)
            args.candidates.write_text("blind_id,smiles\n" + "".join(x + ",dummy\n" for x in fids))
            pm = {"pool_sha256": "pilot", "environment": {"gpu": "NVIDIA L4", "driver": "first"},
                  "configuration": {"lock_sha256": ev.sha(lock)}}
            fm = {**pm, "pool_sha256": "formal", "pilot_manifest_sha256":"p-manifest",
                  "pilot_receipts_sha256":"p-receipts", "pilot_gate_sha256":ev.sha(gate)}
            mapping = ("blind_id,inchikey,source_record,reference_key,maximum_tanimoto\n" +
                       "".join(f"{x},{x},source,ref,0.25\n" for x in fids)).encode()
            (root / "mapping.csv").write_bytes(mapping)
            freeze = {"public_sha256":ev.sha(args.candidates.read_bytes()), "formal_sha256":"formal",
                      "pilot_csv_sha256":"pilot", "references_sha256":ev.FROZEN["evaluator/source/bace1_reference_freeze.csv"],
                      "pilot_n":100, "formal_n":500, "formal_unique_full_inchikeys":500, "pilot_overlap_full_inchikey":0,
                      "mapping_sha256":ev.sha(mapping), "reference_max_observed":0.25}
            args.pool_manifest.write_bytes(raw(freeze))
            pstage = (pids, set(pids), plines, pm, "p-manifest", "p-receipts")
            fstage = (fids, set(fids), flines, fm, "f-manifest", "f-receipts")
            with patch.object(ev, "read_stage", side_effect=[pstage, fstage]):
                config, _ = ev.read_inputs(args)
                self.assertEqual(config["p0"], 0.05)
                self.assertEqual(config["judge_environment"], pm["environment"])
            args.candidates.write_text(args.candidates.read_text().replace("dummy", "changed", 1))
            with patch.object(ev, "read_stage", side_effect=[pstage, fstage]), self.assertRaisesRegex(
                    ValueError, "freeze differs"):
                ev.read_inputs(args)
            fm["environment"] = {"gpu": "NVIDIA L4", "driver": "different"}
            with patch.object(ev, "read_stage", side_effect=[pstage, fstage]), self.assertRaisesRegex(
                    ValueError, "drift"):
                ev.read_inputs(args)


if __name__ == "__main__":
    unittest.main()
