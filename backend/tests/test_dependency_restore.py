import json
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from uuid import uuid4

from app.services.dependency_restore import (
    DependencyRestoreError,
    UPLOAD_DIR,
    UV_VERSION,
    _node_plan,
    _python_plan,
    _docker_setup,
    disposable_repository,
    prepare_dependencies,
)


class DependencyRestoreTests(unittest.TestCase):
    def test_python_requirements_lock_uses_locked_install_command(self):
        with tempfile.TemporaryDirectory() as temporary_directory:
            root = Path(temporary_directory)
            (root / "requirements.lock").write_text(
                "requests==2.32.0\n",
                encoding="utf-8",
            )

            files, command, locked = _python_plan(root)

            self.assertEqual(files, ["requirements.lock"])
            self.assertIn("-r requirements.lock", command)
            self.assertIn("--target /workspace/.codeforge-dependencies/python", command)
            self.assertTrue(locked)

    def test_tool_only_pyproject_does_not_trigger_package_installation(self):
        with tempfile.TemporaryDirectory() as temporary_directory:
            root = Path(temporary_directory)
            (root / "pyproject.toml").write_text(
                "[tool.pytest.ini_options]\naddopts = \"-q\"\n",
                encoding="utf-8",
            )

            files, command, locked = _python_plan(root)

            self.assertEqual(files, ["pyproject.toml"])
            self.assertIsNone(command)
            self.assertFalse(locked)

    def test_uv_lock_exports_only_locked_test_group(self):
        with tempfile.TemporaryDirectory() as temporary_directory:
            root = Path(temporary_directory)
            (root / "pyproject.toml").write_text(
                "[project]\nname = 'sample'\n",
                encoding="utf-8",
            )
            (root / "uv.lock").write_text("version = 1\n", encoding="utf-8")

            files, command, locked = _python_plan(root)

            self.assertEqual(files, ["pyproject.toml", "uv.lock"])
            self.assertIn(f"uv=={UV_VERSION}", command)
            self.assertIn("uv export --locked", command)
            self.assertIn("--no-default-groups --group tests", command)
            self.assertIn("--no-emit-project", command)
            self.assertIn("-r /tmp/codeforge-requirements.txt", command)
            self.assertIn("--no-deps", command)
            self.assertTrue(locked)

    def test_uv_lock_without_pyproject_is_rejected(self):
        with tempfile.TemporaryDirectory() as temporary_directory:
            root = Path(temporary_directory)
            (root / "uv.lock").write_text("version = 1\n", encoding="utf-8")

            with self.assertRaisesRegex(ValueError, "requires a matching pyproject.toml"):
                _python_plan(root)

    def test_uv_lock_rejects_conflicting_python_lockfiles(self):
        with tempfile.TemporaryDirectory() as temporary_directory:
            root = Path(temporary_directory)
            (root / "pyproject.toml").write_text("[project]\nname='sample'\n", encoding="utf-8")
            (root / "uv.lock").write_text("version = 1\n", encoding="utf-8")
            (root / "requirements.txt").write_text("pytest\n", encoding="utf-8")

            with self.assertRaisesRegex(ValueError, "Multiple Python dependency lockfiles"):
                _python_plan(root)

    def test_uv_bootstrap_uses_narrow_executable_tmpfs(self):
        with tempfile.TemporaryDirectory() as temporary_directory:
            command = _docker_setup(
                Path(temporary_directory),
                "python-test-image",
                "uv export",
                exec_tmpfs=True,
            )

        self.assertIn("--tmpfs=/tmp:rw,noexec,nosuid,size=128m,mode=1777", command)
        self.assertIn(
            "--tmpfs=/codeforge-uv:rw,exec,nosuid,nodev,size=64m,mode=1777",
            command,
        )

    def test_npm_lock_uses_clean_lockfile_restore_without_scripts(self):
        with tempfile.TemporaryDirectory() as temporary_directory:
            root = Path(temporary_directory)
            (root / "package.json").write_text(
                json.dumps({"dependencies": {"left-pad": "1.3.0"}}),
                encoding="utf-8",
            )
            (root / "package-lock.json").write_text("{}", encoding="utf-8")

            files, command, locked = _node_plan(root)

            self.assertEqual(files, ["package.json", "package-lock.json"])
            self.assertIn("npm ci", command)
            self.assertIn("--ignore-scripts", command)
            self.assertTrue(locked)

    def test_yarn_lock_without_pinned_package_manager_is_rejected(self):
        with tempfile.TemporaryDirectory() as temporary_directory:
            root = Path(temporary_directory)
            (root / "package.json").write_text(
                json.dumps({"dependencies": {"left-pad": "1.3.0"}}),
                encoding="utf-8",
            )
            (root / "yarn.lock").write_text("# yarn lockfile\n", encoding="utf-8")

            with self.assertRaisesRegex(ValueError, "pinned yarn version"):
                _node_plan(root)

    def test_restore_failure_is_explicit_and_retains_installer_output(self):
        with tempfile.TemporaryDirectory() as temporary_directory:
            root = Path(temporary_directory)
            (root / "requirements.txt").write_text(
                "missing-example-package==1.0\n",
                encoding="utf-8",
            )
            result = subprocess.CompletedProcess(
                args=["docker"],
                returncode=1,
                stdout="install output",
                stderr="package resolution failed",
            )

            with patch(
                "app.services.dependency_restore.run_bounded",
                return_value=result,
            ) as docker_run:
                with self.assertRaises(DependencyRestoreError) as raised:
                    prepare_dependencies(root, "python", "python-test-image")

            command = docker_run.call_args.args[0]
            self.assertIn("--read-only", command)
            self.assertIn("--user=65534:65534", command)
            self.assertTrue(
                any("target=/workspace,readonly" in item for item in command)
            )
            self.assertTrue(
                any(
                    "target=/workspace/.codeforge-dependencies" in item
                    for item in command
                )
            )
            self.assertEqual(raised.exception.dependency_info["status"], "failed")
            self.assertIn(
                "package resolution failed",
                raised.exception.dependency_info["setup_stderr"],
            )

    def test_uploaded_repository_dependency_prep_uses_a_disposable_copy(self):
        repository = UPLOAD_DIR / str(uuid4())
        repository.mkdir(parents=True)
        source = repository / "requirements.txt"
        source.write_text("requests==2.32.0\n", encoding="utf-8")
        try:
            with disposable_repository(repository, "test_dependency_copy_") as copy:
                self.assertNotEqual(copy, repository)
                (copy / "requirements.txt").write_text(
                    "changed==1.0\n",
                    encoding="utf-8",
                )

            self.assertEqual(source.read_text(encoding="utf-8"), "requests==2.32.0\n")
        finally:
            source.unlink(missing_ok=True)
            repository.rmdir()


if __name__ == "__main__":
    unittest.main()
