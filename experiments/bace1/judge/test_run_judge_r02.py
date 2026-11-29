"""CPU fixture tests for the registered redraw wrapper and frozen scientific worker."""

from contextlib import redirect_stdout
import csv
import io
import json
from pathlib import Path
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent))
import run_judge_b200 as original
import run_judge_r02 as redraw
from check_pilot import check_pilot
from score_trace import read_receipt


def registration():
    return {"schema": "bace1-round-registration-v1", "round": "r02", "run_id": "test-r02",
            "partition": "dgx-b200", **{k + "_sha256": c * 64 for k, c in (("pilot", "a"), ("formal", "b"), ("public", "c"))}}


def hardware():
    return dict(gpu_family="B200", gpu="NVIDIA B200", slurm_partition="dgx-b200", compute_capability=[10, 0],
                sm_count=148, gpu_memory_bytes=183359 * 1024**2, nvidia_smi_memory_mib=183359, mig_profile=None, mig_mode="Disabled")


class RegisteredJudgeTests(unittest.TestCase):
    def test_registration_and_hardware(self):
        reg = registration()
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / "registration.json"
            path.write_text(json.dumps(reg))
            pinned = redraw.digest(path)
            self.assertEqual(redraw.read_registration(path, pinned), reg)
            path.write_text(json.dumps(dict(reg, partition="b200-mig90")))
            with self.assertRaises(ValueError):
                redraw.read_registration(path, pinned)
        redraw.validate_hardware_identity(reg, hardware())
        with self.assertRaises(ValueError):
            redraw.validate_hardware_identity(reg, dict(hardware(), mig_mode="Enabled"))
        mig = dict(hardware(), gpu="NVIDIA B200 MIG 4g.90gb", gpu_memory_bytes=89 * 1024**3, mig_mode="Enabled",
                   mig_profile="4g.90gb", slurm_partition="b200-mig90")
        redraw.validate_hardware_identity(dict(reg, partition="b200-mig90"), mig)
        with self.assertRaises(ValueError):
            redraw.validate_hardware_identity(reg, mig)
        config = redraw.expected_configuration(reg, pinned, original)
        self.assertEqual(config["options"], original.OPTIONS)
        self.assertNotIn("--use_potentials", config["options"])
        self.assertEqual(config["round_registration_sha256"], pinned)

    def test_pool_hashes_and_molecule_mapping(self):
        def emit(path, fields, records):
            with path.open("w", newline="") as f:
                writer = csv.DictWriter(f, fields)
                writer.writeheader()
                writer.writerows(records)
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            args = SimpleNamespace(pilot_pool=root / "p", formal_pool=root / "f", public_pool=root / "c")
            reg = registration()
            for stage, n in (("pilot", 100), ("formal", 500)):
                rows = [dict(blind_id=f"{stage}{i}", canonical_smiles=f"{stage}{i}", inchikey=f"{stage}{i}") for i in range(n)]
                path = getattr(args, stage + "_pool")
                emit(path, rows[0].keys(), rows)
                reg[stage + "_sha256"] = redraw.digest(path)
            public = [dict(blind_id=r["blind_id"], smiles=r["canonical_smiles"]) for r in rows]
            emit(args.public_pool, public[0].keys(), public)
            reg["public_sha256"] = redraw.digest(args.public_pool)
            chem = SimpleNamespace(MolFromSmiles=lambda s: s, MolToInchiKey=lambda m: m)
            with patch.dict(sys.modules, {"rdkit": SimpleNamespace(Chem=chem)}):
                self.assertEqual([len(r) for r in redraw.load_pools(args, reg, original)], [100, 500])
                measured = dict(reg, pilot_policy="measure_only", initial_arms=["rsi"], pilot_plan_sha256="f" * 64)
                self.assertEqual([len(r) for r in redraw.load_pools(args, measured, original)], [100, 500])
                with self.assertRaises(ValueError):
                    redraw.load_pools(args, dict(reg, pilot_policy="skip"), original)
                public[0]["smiles"] = public[1]["smiles"]
                emit(args.public_pool, public[0].keys(), public)
                with self.assertRaisesRegex(ValueError, "changed"):
                    redraw.load_pools(args, reg, original)
                reg["public_sha256"] = redraw.digest(args.public_pool)
                with self.assertRaisesRegex(ValueError, "private identity"):
                    redraw.load_pools(args, reg, original)

    def test_measure_only_registration(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            plan = root / "r02-pilot-baseline.md"
            plan.write_bytes(b"Registered pilot measurement")
            reg = dict(registration(), pilot_policy="measure_only", initial_arms=["rsi"], pilot_plan_sha256=redraw.digest(plan))
            path = root / "registration.json"
            path.write_text(json.dumps(reg))
            pinned = redraw.digest(path)
            self.assertEqual(redraw.read_registration(path, pinned), reg)
            redraw.verify_measurement_plan(reg, plan)
            redraw.verify_measurement_plan(registration(), root / "absent-plan")
            with self.assertRaises(ValueError):
                redraw.verify_measurement_plan(dict(reg, pilot_plan_sha256="e" * 64), plan)
            for change in (dict(pilot_policy="skip"), dict(pilot_policy="gated"), dict(initial_arms=["control", "rsi"]),
                           dict(pilot_plan_sha256="short"), dict(pilot_sha256=None), dict(direct_formal_plan_sha256="a" * 64)):
                path.write_text(json.dumps(dict(reg, **change)))
                with self.assertRaises(ValueError):
                    redraw.read_registration(path, redraw.digest(path))
            config = redraw.expected_configuration(reg, pinned, original)
            for field in ("pilot_policy", "initial_arms", "pilot_plan_sha256"):
                self.assertEqual(config[field], reg[field])

    def test_pilot_measurement_extremes_and_incomplete_evidence(self):
        roster = [f"P{i:03d}" for i in range(100)]
        for hits in (0, 4, 5, 15, 16, 100):
            with self.subTest(hits=hits):
                lines = [json.dumps(dict(blind_id=key, status="正常", affinity_pred_value=-1 if i < hits else 0,
                                         affinity_probability_binary=0.5)) for i, key in enumerate(roster)]
                if hits < 100:
                    lines[-1] = json.dumps(dict(blind_id=roster[-1], status="技术失败", affinity_pred_value=None,
                                                affinity_probability_binary=None))
                report = redraw.measure_pilot(roster, lines)
                self.assertEqual((report["admission"], report["pilot_n"], report["H"], report["p0"], report["technical_failure"]),
                                 ("completion_only", 100, hits, hits / 100, int(hits < 100)))
                self.assertEqual(check_pilot(roster, lines)["decision"], "release" if 5 <= hits <= 15 else "redraw")
                result, curve = redraw.score_with_baseline(lines, report["p0"])
                self.assertEqual(result["p0"], hits / 100)
                self.assertEqual(result["EF"], 1.0 if hits else None)
                if not hits:
                    self.assertTrue(all(point["EF"] is None for point in curve))
        for invalid in (lines[:-1], lines + lines[:1], lines[::-1]):
            with self.assertRaisesRegex(ValueError, "one final receipt"):
                redraw.measure_pilot(roster, invalid)

    def test_real_retry_measurement_and_formal_admission(self):
        reg = dict(registration(), pilot_policy="measure_only", initial_arms=["rsi"], pilot_plan_sha256="f" * 64)
        self.exercise_stages(reg, hits=0)

    def test_real_retry_gate_resume_and_formal_admission(self):
        self.exercise_stages(registration(), hits=5)

    def exercise_stages(self, reg, hits):
        env = hardware()
        measured = redraw.measure_only(reg)
        config = redraw.expected_configuration(reg, "d" * 64, original)
        pilot = [dict(blind_id=f"P{i:03d}", canonical_smiles=f"C{i}", inchikey=f"K{i}") for i in range(1, 101)]
        formal = [dict(blind_id=f"F{i:03d}", canonical_smiles=f"F{i}", inchikey=f"F{i}") for i in range(1, 501)]
        frozen = original.frozen

        def attempt(args, row, folder, _reader):
            key = row["blind_id"]
            spec = frozen.candidate_input(args.assets, row["canonical_smiles"])
            (folder / "candidate.yaml").write_text(json.dumps(spec))
            # Model the zero-exit OOM logged inside a Boltz example, plus an unrelated genuine technical failure.
            resource = key == "P007" and folder.name in ("launch-0001", "launch-0002")
            fail = key == "P006" or resource
            if resource:
                (folder / "boltz.log").write_text("CUDA out of memory")
            value = -1.1 if key.startswith("P") and int(key[1:]) <= hits else 1.1
            raw = dict(affinity_pred_value=None if fail else value, affinity_probability_binary=None if fail else 0.9)
            receipt = dict(blind_id=key, **raw, status=frozen.FAIL if fail else "正常")
            if not fail:
                (folder / "qc").mkdir()
                (folder / "candidate_model_0.cif").write_text("pose-" + key)
                (folder / "affinity_candidate.json").write_text(json.dumps(raw))
                sums = {n: redraw.digest(folder / n) for n in ("candidate.yaml", "candidate_model_0.cif", "affinity_candidate.json")}
                (folder / "qc/audit.json").write_text(json.dumps(dict(source_sha256=sums)))
                (folder / "qc/receipt.json").write_text(json.dumps(receipt))
            (folder / "completed.json").write_text(json.dumps({"receipt": receipt}))
            return receipt

        with tempfile.TemporaryDirectory() as temp, patch.object(frozen, "attempt", attempt), redirect_stdout(io.StringIO()):
            root = Path(temp)
            assets = root / "judge/input"
            assets.mkdir(parents=True)
            (assets / "0kq.yaml").write_text('{"sequences":[{"ligand":{"smiles":"O"}}]}')
            args = SimpleNamespace(judge=root / "judge", output=root / "results", stage="pilot", jobs=2, max_new=3)
            run = args.output / reg["run_id"]
            run.mkdir(parents=True)
            folder = run / "pilot"
            redraw.run_stage(args, reg, config, env, pilot, pilot, original)
            report_path = "pilot_summary.json" if measured else "pilot_gate.json"
            self.assertFalse((folder / report_path).exists())
            with self.assertRaises(FileNotFoundError):
                redraw.admit_pilot(folder, pilot, assets, reg, config, env, original, read_receipt, check_pilot)
            args.stage = "formal"
            with self.assertRaises(FileNotFoundError):
                redraw.run_stage(args, reg, config, env, formal, pilot, original)
            self.assertFalse((run / "formal").exists())
            args.stage = "pilot"
            args.max_new = None
            redraw.run_stage(args, reg, config, env, pilot, pilot, original)
            report = redraw.read_json(folder / report_path)
            self.assertEqual((report["p0"], report["H"], report["technical_failure"]), (hits / 100, hits, 1))
            if measured:
                self.assertEqual(report["admission"], "completion_only")
                self.assertFalse((folder / "pilot_gate.json").exists())
            else:
                self.assertEqual(report["decision"], "release")
            self.assertEqual(len(list((folder / "007").glob("launch-*/resource_failure.json"))), 2)
            self.assertEqual(len(list((folder / "007").glob("launch-*/completed.json"))), 1)
            args.stage, args.max_new = "formal", 1
            redraw.run_stage(args, reg, config, env, formal, pilot, original)
            formal_manifest = redraw.read_json(run / "formal/manifest.json")
            self.assertEqual(formal_manifest["pilot_manifest_sha256"], redraw.digest(folder / "manifest.json"))
            self.assertEqual(formal_manifest["pilot_receipts_sha256"], redraw.digest(folder / "receipts.jsonl"))
            if measured:
                self.assertEqual(formal_manifest["pilot_summary_sha256"], redraw.digest(folder / report_path))
                self.assertEqual((formal_manifest["admission"], formal_manifest["p0"]), ("completion_only", hits / 100))
                self.assertNotIn("pilot_gate_sha256", formal_manifest)
                formal_metrics = redraw.read_json(run / "formal/summary.json")
                self.assertEqual((formal_metrics["p0"], formal_metrics["EF"]), (0, None))
            else:
                self.assertEqual(formal_manifest["pilot_gate_sha256"], redraw.digest(folder / report_path))
            self.assertFalse((run / "formal/completion.json").exists())
            for alternate in (dict(config, run_id="another"), dict(config, round_registration_sha256="e" * 64)):
                with self.assertRaises(ValueError):
                    redraw.admit_pilot(folder, pilot, assets, reg, alternate, env, original, read_receipt, check_pilot)
            (folder / "001/launch-0001/candidate_model_0.cif").write_text("tamper")
            with self.assertRaisesRegex(ValueError, "artifacts"):
                redraw.admit_pilot(folder, pilot, assets, reg, config, env, original, read_receipt, check_pilot)


if __name__ == "__main__":
    unittest.main()
