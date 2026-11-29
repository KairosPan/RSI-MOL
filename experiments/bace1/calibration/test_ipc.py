"""Linux regressions for Betty's file-descriptor transport and stalled-worker shutdown."""

from concurrent.futures import ThreadPoolExecutor
from importlib.util import module_from_spec, spec_from_file_location
import os
from pathlib import Path
import subprocess
import sys
import tempfile
from threading import Event
import unittest
from unittest.mock import patch


spec = spec_from_file_location("bace_calibration", Path(__file__).with_name("run.py"))
calibration = module_from_spec(spec)
spec.loader.exec_module(calibration)


@unittest.skipUnless(sys.platform.startswith("linux"), "Betty uses Linux AF_UNIX descriptor passing")
class CalibrationIPCTest(unittest.TestCase):
    def test_long_path_reproduction_and_private_descriptor_transfer(self):
        with tempfile.TemporaryDirectory(dir="/tmp", prefix="bc-") as tmp:
            long_path = Path(tmp) / ("x" * 100)
            long_path.mkdir()
            with patch.dict(os.environ, {"TMPDIR": str(long_path)}):
                broken = subprocess.run([sys.executable, "-c",
                    "import os; from multiprocessing.reduction import DupFd; DupFd(os.open('/dev/null', os.O_RDONLY))"],
                    capture_output=True, timeout=12)
            self.assertNotEqual(broken.returncode, 0)
            self.assertIn(b"AF_UNIX path too long", broken.stderr)
            with patch.dict(os.environ, {"TMPDIR": tmp, "TEMP": tmp, "TMP": tmp}):
                proof = calibration.check_ipc(tmp)
            self.assertTrue(proof["passed"])
            self.assertEqual(proof["directory_mode"], "0o700")
        self.assertFalse(Path(tmp).exists())

    def test_live_error_stops_concurrent_jobs(self):
        with tempfile.TemporaryDirectory(dir="/tmp", prefix="bc-") as tmp:
            folder, stop = Path(tmp), Event()
            trigger = ("import time; print('AF_UNIX path', end='', flush=True); time.sleep(0.65); "
                       "print(' too long', flush=True); time.sleep(15)")
            with ThreadPoolExecutor(2) as pool:
                results = [pool.submit(calibration.run_logged, [sys.executable, "-c", command],
                                       folder, folder / name, stop)
                           for command, name in ((trigger, "trigger.log"), ("import time; time.sleep(15)", "sibling.log"))]
                for result in results:
                    with self.assertRaises(calibration.IPCFailure):
                        result.result(timeout=7)
            self.assertTrue(stop.is_set())
            calibration.run_logged([sys.executable, "-c", "print('healthy')"], folder, folder / "ok.log", Event())
            self.assertEqual((folder / "ok.log").read_text().strip(), "healthy")


if __name__ == "__main__":
    unittest.main()
