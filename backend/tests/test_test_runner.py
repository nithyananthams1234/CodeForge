import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from app.services.test_runner import _run_repository_tests


class PythonTestRunnerTests(unittest.TestCase):
    def test_pytest_uses_bounded_executable_temp_mount(self):
        with tempfile.TemporaryDirectory() as temporary_directory:
            result = subprocess.CompletedProcess(
                args=["docker"],
                returncode=0,
                stdout="1 passed",
                stderr="",
            )
            with (
                patch("app.services.test_runner.prepare_dependencies", return_value={}),
                patch("app.services.test_runner.run_bounded", return_value=result) as run,
            ):
                report = _run_repository_tests(Path(temporary_directory))

        command = run.call_args.args[0]
        self.assertIn("--basetemp=/codeforge-pytest-tmp/run", report["command"])
        self.assertIn(
            "--tmpfs=/codeforge-pytest-tmp:rw,exec,nosuid,nodev,size=64m,mode=1777",
            command,
        )
        self.assertIn("--tmpfs=/tmp:rw,noexec,nosuid,size=64m,mode=1777", command)
        self.assertTrue(report["success"])


if __name__ == "__main__":
    unittest.main()
