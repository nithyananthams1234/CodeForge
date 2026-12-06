import subprocess
import stat
import tempfile
import unittest
import zipfile
from pathlib import Path
from unittest.mock import patch
from uuid import uuid4

from app.services.harbor_task_linter import harbor_cli_command, lint_harbor_archive
from fastapi import HTTPException


class HarborTaskLinterTests(unittest.TestCase):
    def test_windows_harbor_launcher_uses_adjacent_python_entrypoint(self):
        with tempfile.TemporaryDirectory() as temporary:
            scripts = Path(temporary) / "Scripts"
            scripts.mkdir()
            harbor = scripts / "harbor.exe"
            python = scripts / "python.exe"
            harbor.touch()
            python.touch()
            with patch(
                "app.services.harbor_task_linter.shutil.which",
                return_value=str(harbor),
            ):
                command = harbor_cli_command(["--version"])

        self.assertEqual(command[0], str(python))
        self.assertEqual(command[1], "-c")
        self.assertIn("entry_points", command[2])
        self.assertEqual(command[-1], "--version")

    def test_finds_harbor_beside_python_when_venv_is_not_on_path(self):
        with tempfile.TemporaryDirectory() as temporary:
            scripts = Path(temporary) / "Scripts"
            scripts.mkdir()
            harbor = scripts / "harbor.exe"
            python = scripts / "python.exe"
            harbor.touch()
            python.touch()
            with (
                patch("app.services.harbor_task_linter.sys.platform", "win32"),
                patch("app.services.harbor_task_linter.sys.executable", str(python)),
                patch(
                    "app.services.harbor_task_linter.shutil.which",
                    return_value=None,
                ),
            ):
                command = harbor_cli_command(["--version"])

        self.assertEqual(command[0], str(python))
        self.assertEqual(command[1], "-c")
        self.assertIn("entry_points", command[2])
        self.assertEqual(command[-1], "--version")

    def _archive(self, root: Path, members=None):
        archive_path = root / "task.zip"
        files = members or {
            "click-task/task.toml": '[task]\nname = "codeforge/click-task"\n',
            "click-task/instruction.md": "# Feature\n",
            "click-task/environment/Dockerfile": "FROM python:3.12-slim\n",
            "click-task/tests/test.sh": "#!/bin/bash\n",
        }
        with zipfile.ZipFile(archive_path, "w") as archive:
            for name, content in files.items():
                archive.writestr(name, content)
        return archive_path

    def test_runs_harbor_lint_against_the_extracted_task(self):
        with tempfile.TemporaryDirectory() as temporary:
            archive_path = self._archive(Path(temporary))
            with (
                patch("app.services.harbor_task_linter.shutil.which", return_value="harbor"),
                patch(
                    "app.services.harbor_task_linter.run_bounded",
                    return_value=subprocess.CompletedProcess(
                        ["harbor", "lint"], 0, '{"status":"passed"}', ""
                    ),
                ) as run,
            ):
                report = lint_harbor_archive(archive_path)

        self.assertEqual(report["status"], "passed")
        self.assertEqual(report["exit_code"], 0)
        self.assertEqual(run.call_args.args[0][1:3], ["lint", "--json"])

    def test_reports_linter_failure_without_converting_it_to_success(self):
        with tempfile.TemporaryDirectory() as temporary:
            archive_path = self._archive(Path(temporary))
            with (
                patch("app.services.harbor_task_linter.shutil.which", return_value="harbor"),
                patch(
                    "app.services.harbor_task_linter.run_bounded",
                    return_value=subprocess.CompletedProcess(
                        ["harbor", "lint"], 2, "", "invalid task configuration"
                    ),
                ),
            ):
                report = lint_harbor_archive(archive_path)

        self.assertEqual(report["status"], "failed")
        self.assertEqual(report["exit_code"], 2)
        self.assertIn("invalid task configuration", report["stderr"])

    def test_rejects_archive_path_traversal_before_invoking_harbor(self):
        with tempfile.TemporaryDirectory() as temporary:
            archive_path = self._archive(
                Path(temporary),
                {"../outside.txt": "not safe"},
            )
            with (
                patch("app.services.harbor_task_linter.shutil.which", return_value="harbor"),
                patch("app.services.harbor_task_linter.run_bounded") as run,
                self.assertRaisesRegex(ValueError, "unsafe path"),
            ):
                lint_harbor_archive(archive_path)
            run.assert_not_called()

    def test_rejects_backslash_paths_and_special_files_in_harbor_archive(self):
        for unsafe_name, external_attr in (
            ("..\\outside.txt", None),
            ("task/task.toml", (stat.S_IFIFO | 0o644) << 16),
        ):
            with self.subTest(name=unsafe_name):
                with tempfile.TemporaryDirectory() as temporary:
                    archive_path = Path(temporary) / "task.zip"
                    with zipfile.ZipFile(archive_path, "w") as archive:
                        info = zipfile.ZipInfo(unsafe_name)
                        if external_attr is not None:
                            info.external_attr = external_attr
                        archive.writestr(info, "synthetic")

                    with self.assertRaisesRegex(ValueError, "unsafe path|special file"):
                        from app.services.harbor_task_linter import _extract_task_archive

                        _extract_task_archive(
                            archive_path,
                            Path(temporary) / "extracted",
                        )

    def test_requires_harbor_cli(self):
        with tempfile.TemporaryDirectory() as temporary:
            archive_path = self._archive(Path(temporary))
            with (
                patch("app.services.harbor_task_linter.shutil.which", return_value=None),
                patch(
                    "app.services.harbor_task_linter.sys.executable",
                    str(Path(temporary) / "missing-python.exe"),
                ),
                self.assertRaisesRegex(RuntimeError, "Harbor CLI is not installed"),
            ):
                lint_harbor_archive(archive_path)

    def test_api_lints_only_an_export_with_a_current_validation_approval(self):
        repository_id = str(uuid4())
        task_id = str(uuid4())
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            archive_path = root / f"harbor_task_{task_id}.zip"
            archive_path.write_bytes(b"validated export")
            with (
                patch("app.main._uploaded_repository", return_value=(repository_id, root)),
                patch(
                    "app.main.repository_identity",
                    return_value={"snapshot_sha256": "a" * 64},
                ),
                patch(
                    "app.main.get_validation_approval",
                    return_value={"status": "passed"},
                ),
                patch("app.main.EXPORT_DIR", root),
                patch(
                    "app.main.lint_harbor_archive",
                    return_value={"status": "passed", "exit_code": 0},
                ) as lint,
            ):
                from app.main import task_factory_harbor_lint_api

                report = task_factory_harbor_lint_api(
                    repository_id,
                    {"task_package": {"task_id": task_id}},
                )

        self.assertEqual(report["status"], "passed")
        lint.assert_called_once_with(archive_path)

    def test_api_rejects_lint_without_current_approval(self):
        repository_id = str(uuid4())
        with (
            patch("app.main._uploaded_repository", return_value=(repository_id, Path("."))),
            patch(
                "app.main.repository_identity",
                return_value={"snapshot_sha256": "a" * 64},
            ),
            patch("app.main.get_validation_approval", return_value=None),
            patch("app.main.lint_harbor_archive") as lint,
            self.assertRaises(HTTPException) as error,
        ):
            from app.main import task_factory_harbor_lint_api

            task_factory_harbor_lint_api(
                repository_id,
                {"task_package": {"task_id": str(uuid4())}},
            )

        self.assertEqual(error.exception.status_code, 409)
        lint.assert_not_called()


if __name__ == "__main__":
    unittest.main()
