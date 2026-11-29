"""Offline regressions for the B200-specific admission and frozen inputs."""

from contextlib import ExitStack
import json
from pathlib import Path
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import MagicMock, Mock, patch

import run_judge_b200 as judge


class B200Tests(unittest.TestCase):
    def test_changes_only_the_registered_gpu(self):
        old = json.loads(judge.frozen.LOCK_FILE.read_bytes())
        new = json.loads(judge.LOCK_FILE.read_bytes())
        self.assertEqual(new, {**old, "gpu_profile": judge.gpu_policy_b200.MIG90,
                               "allowed_gpu": ["NVIDIA B200 MIG 90GB"]})
        judge.frozen.verify(judge.HERE, judge.HELPERS)

    def test_checkpoint_requires_original_run_and_gpu(self):
        with tempfile.TemporaryDirectory() as name:
            output = Path(name)
            manifest = {"configuration": {"run_id": "b200-first"}, "environment": {"gpu_family": "B200"}}
            (output / "receipts.jsonl").touch()
            with self.assertRaisesRegex(ValueError, "nonempty"):
                judge.attach_checkpoint(output, manifest)
            (output / "receipts.jsonl").unlink()
            judge.attach_checkpoint(output, manifest)
            judge.attach_checkpoint(output, manifest)
            for other in ({**manifest, "configuration": {"run_id": "b200-rerun"}},
                          {**manifest, "environment": {"gpu_family": "L4"}}):
                with self.subTest(other=other), self.assertRaisesRegex(ValueError, "different run"):
                    judge.attach_checkpoint(output, other)

    def test_formal_rejects_unregistered_pool_before_gpu_use(self):
        with tempfile.TemporaryDirectory() as name:
            csv = Path(name) / "formal.csv"
            csv.write_bytes(b"other pool")
            with self.assertRaisesRegex(ValueError, "registered formal"):
                judge.run(SimpleNamespace(stage="formal", pool_sha256=judge.frozen.digest(csv), pool=csv))

    def test_dependency_failure_is_preserved_and_not_a_molecule_attempt(self):
        with tempfile.TemporaryDirectory() as name:
            directory = Path(name) / "001"
            launch = directory / "launch-0001"
            audit = launch / "qc"
            audit.mkdir(parents=True)
            record = {"receipt": {"status": judge.frozen.FAIL}}
            (launch / "completed.json").write_text(json.dumps(record, ensure_ascii=False), encoding="utf-8")
            (audit / "audit.json").write_text('{"error":"ModuleNotFoundError: missing wheel"}')
            with self.assertRaisesRegex(RuntimeError, "Judge runtime failed"):
                judge.check_technical_attempt(launch)
            self.assertEqual(json.loads((launch / "infrastructure_failure.json").read_bytes()), record)
            self.assertEqual(judge.frozen.attempt_history(directory, "any", json.loads), [])

    def test_hardware_probe_uses_the_assigned_device_and_executes_cuda(self):
        lock = json.loads(judge.LOCK_FILE.read_bytes())
        uuid = "01234567-89ab-4def-8abc-0123456789ab"
        parent = "99999999-89ab-4def-8abc-0123456789ab"
        listing = (f"GPU 0: NVIDIA B200 (UUID: GPU-{parent})\n"
                   f"  MIG 3g.90gb   Device 0: (UUID: MIG-{uuid})\n")
        gpu = SimpleNamespace(name="NVIDIA B200", major=10, minor=0, total_memory=89 * 1024**3,
                              multi_processor_count=64, uuid=uuid)
        torch = Mock()
        torch.__version__ = lock["torch_build"]
        torch.version.cuda = lock["torch_cuda"]
        torch.cuda.device_count.return_value = 1
        torch.cuda.get_device_properties.return_value = gpu
        torch.cuda.get_arch_list.return_value = ["sm_100"]
        tensor = MagicMock()
        tensor.__add__.return_value.item.return_value = 2
        torch.ones.return_value = tensor
        with tempfile.TemporaryDirectory() as name, ExitStack() as stack:
            root = Path(name)
            dictionary = root / "mols"
            dictionary.mkdir()
            (dictionary / ".rsi-verified-sha256").write_text(judge.MODELS["mols.tar"])
            for aa in ("ALA", "ASP"):
                (dictionary / f"{aa}.pkl").touch()
            args = SimpleNamespace(assets=root, helpers=judge.HERE, cache=root)
            stack.enter_context(patch.dict(sys.modules, torch=torch))
            stack.enter_context(patch.dict(judge.os.environ, SLURM_JOB_PARTITION="b200-mig90"))
            stack.enter_context(patch.object(judge.frozen, "verify"))
            stack.enter_context(patch.object(judge, "version", side_effect=lock["packages"].__getitem__))
            for field, result in (("python_version", lock["python"]), ("system", "Linux"), ("machine", "x86_64")):
                stack.enter_context(patch.object(judge.platform, field, return_value=result))
            query = stack.enter_context(patch.object(judge.subprocess, "check_output"))
            query.side_effect = lambda command, **kwargs: listing if "-L" in command else f"GPU-{parent}, 590, Enabled"
            self.assertEqual(judge.verify_environment(args)["mig_profile"], "3g.90gb")
            self.assertIn("--id=GPU-" + parent, query.call_args.args[0])
            torch.ones.assert_called_once_with(1, device="cuda")
            gpu.uuid = "MIG-" + uuid
            self.assertEqual(judge.verify_environment(args)["gpu_family"], "B200")
            gpu.uuid = "GPU-" + parent
            with patch.object(judge, "cuda_instance_uuid", return_value=uuid):
                self.assertEqual(judge.verify_environment(args)["sm_count"], gpu.multi_processor_count)
            gpu.uuid = uuid
            for wrong in (f"GPU-{parent}, 590, Disabled", "GPU-incorrect, 590, Enabled"):
                query.side_effect = lambda cmd, **kw: listing if "-L" in cmd else wrong
                with self.subTest(wrong=wrong), self.assertRaises(ValueError):
                    judge.verify_environment(args)
            for model, memory in (("NVIDIA L4", gpu.total_memory), ("NVIDIA B200", 45 * 1024**3),
                                  ("NVIDIA B200", 178 * 1024**3)):
                gpu.name, gpu.total_memory = model, memory
                with self.subTest(model=model), self.assertRaisesRegex(ValueError, "Expected B200 MIG90"):
                    judge.verify_environment(args)

    def test_name_and_shape_match_and_visible_parent(self):
        policy = judge.gpu_policy_b200
        instance = dict(gpu="NVIDIA B200 MIG 4g.90gb", gpu_memory_bytes=89 * 1024**3,
                        gpu_family="B200", compute_capability=[10, 0], mig_profile="4g.90gb",
                        slurm_partition="b200-mig90", mig_mode="Enabled", sm_count=80)
        self.assertTrue(policy.environment_matches(policy.MIG90, instance))
        for diff in (dict(mig_profile="3g.90gb"), dict(mig_profile="7g.180gb"), dict(gpu="NVIDIA A100"),
                     dict(slurm_partition="dgx-b200"), dict(mig_mode="Disabled"), dict(sm_count=None)):
            with self.subTest(diff=diff):
                self.assertFalse(policy.environment_matches(policy.MIG90, {**instance, **diff}))


if __name__ == "__main__":
    unittest.main()
