import tempfile
import unittest
import zipfile
from pathlib import Path
from unittest.mock import patch
from uuid import uuid4

from app.services.harbor_task_exporter import create_harbor_task_export
from app.services.harbor_task_linter import harbor_cli_command, lint_harbor_archive


BASE_COMMIT = "b" * 40
REPOSITORY_URL = "https://github.com/example/project.git"


class HarborTaskExportTests(unittest.TestCase):
    def setUp(self):
        self.task_id = str(uuid4())
        self.token = self.task_id.replace("-", "")[:10]
        self.repository = {
            "version": f"git:{BASE_COMMIT}",
            "snapshot_sha256": "a" * 64,
            "project_root": ".",
            "language": "python",
        }
        self.task_package = {
            "schema_version": "codeforge.task.v1",
            "task_id": self.task_id,
            "repository": self.repository,
            "runtime": {
                "language": "python",
                "project_root": ".",
                "version": "3.12",
                "framework": "pytest",
                "dependencies": [],
            },
            "task": {
                "title": "Add a structured command option",
                "summary": "Add a new option behavior to the project.",
                "problem_statement": "Support the new option behavior.",
                "difficulty": "Medium",
                "requirements": ["Implement the option behavior."],
                "acceptance_criteria": ["The option returns the expected value."],
                "evidence": ["src/project/core.py"],
            },
            "implementation": {
                "patch_file": "reference.patch",
                "affected_files": ["src/project/core.py"],
            },
            "tests": {
                "feature_files": [f"test_codeforge_feature_{self.token}.py"],
                "regression_files": [f"test_codeforge_regression_{self.token}.py"],
                "feature_code": "def test_feature():\n    assert True\n",
                "regression_code": "def test_regression():\n    assert True\n",
                "commands": ["python -m pytest -q"],
            },
            "reference_patch": (
                "diff --git a/src/project/core.py b/src/project/core.py\n"
                "--- a/src/project/core.py\n"
                "+++ b/src/project/core.py\n"
                "@@ -1 +1 @@\n"
                "-old\n"
                "+new\n"
            ),
        }
        self.validation_report = {
            "task_id": self.task_id,
            "status": "passed",
            "score": 100,
            "checks": [],
        }

    def test_export_contains_harbor_contract_and_pinned_baseline(self):
        with tempfile.TemporaryDirectory() as temporary_directory:
            repository_path = Path(temporary_directory) / "repo"
            (repository_path / "tests").mkdir(parents=True)
            (repository_path / "tests" / "test_existing.py").write_text(
                "def test_existing():\n    assert True\n",
                encoding="utf-8",
            )
            (repository_path / "pyproject.toml").write_text(
                '[project]\nname = "example-project"\nlicense = "BSD-3-Clause"\n',
                encoding="utf-8",
            )
            with (
                patch(
                    "app.services.harbor_task_exporter.repository_identity",
                    return_value=self.repository,
                ),
                patch(
                    "app.services.harbor_task_exporter._git_output",
                    side_effect=[
                        BASE_COMMIT,
                        REPOSITORY_URL,
                        "",
                    ],
                ),
                patch("app.services.harbor_task_exporter.EXPORT_DIR", repository_path),
            ):
                result = create_harbor_task_export(
                    repository_path,
                    self.task_package,
                    self.validation_report,
                )

            archive_path = repository_path / result["filename"]
            with zipfile.ZipFile(archive_path) as archive:
                names = set(archive.namelist())
                toml = archive.read(
                    next(name for name in names if name.endswith("/task.toml"))
                ).decode("utf-8")
                dockerfile = archive.read(
                    next(name for name in names if name.endswith("/environment/Dockerfile"))
                ).decode("utf-8")
                verifier = archive.read(
                    next(name for name in names if name.endswith("/tests/test.sh"))
                ).decode("utf-8")
                test_runner = archive.read(
                    next(name for name in names if name.endswith("/tests/test_runner.sh"))
                ).decode("utf-8")
                fail_to_pass = archive.read(
                    next(name for name in names if name.endswith("/tests/fail_to_pass.json"))
                ).decode("utf-8")
                pass_to_pass = archive.read(
                    next(name for name in names if name.endswith("/tests/pass_to_pass.json"))
                ).decode("utf-8")
                solution_entry = next(
                    entry for entry in archive.infolist()
                    if entry.filename.endswith("/solution/solve.sh")
                )
                runner_entry = next(
                    entry for entry in archive.infolist()
                    if entry.filename.endswith("/tests/test_runner.sh")
                )

        self.assertEqual(result["base_commit"], BASE_COMMIT)
        self.assertTrue(any(name.endswith("/instruction.md") for name in names))
        self.assertTrue(
            any(name.endswith(f"/tests/feature_tests/test_codeforge_feature_{self.token}.py")
                for name in names)
        )
        self.assertTrue(
            any(name.endswith(f"/tests/regression_tests/test_codeforge_regression_{self.token}.py")
                for name in names)
        )
        self.assertIn('schema_version = "1.4"', toml)
        self.assertIn(f'base_commit = "{BASE_COMMIT}"', toml)
        self.assertIn('environment_mode = "separate"', toml)
        self.assertIn('authors = [{ name = "CodeForge task factory" }]', toml)
        self.assertIn('license = "BSD-3-Clause"', toml)
        self.assertIn('user = "harbor"', toml)
        self.assertIn(f"checkout --detach {BASE_COMMIT}", dockerfile)
        self.assertIn("bash git ca-certificates less", dockerfile)
        self.assertIn("USER harbor", dockerfile)
        self.assertIn("pytest -q /app/tests", verifier)
        self.assertIn("feature_tests", test_runner)
        self.assertIn("reward.txt", verifier)
        self.assertIn(
            f"tests/feature_tests/test_codeforge_feature_{self.token}.py",
            fail_to_pass,
        )
        self.assertIn("tests/test_existing.py", pass_to_pass)
        self.assertEqual(solution_entry.external_attr >> 16 & 0o777, 0o755)
        self.assertEqual(runner_entry.external_attr >> 16 & 0o777, 0o755)

    def test_export_supports_an_allowed_pinned_repository_without_competition_branding(self):
        with tempfile.TemporaryDirectory() as temporary_directory:
            repository_path = Path(temporary_directory)
            tests_directory = repository_path / "tests"
            tests_directory.mkdir()
            (tests_directory / "test_existing.py").write_text(
                "def test_existing():\n    assert True\n",
                encoding="utf-8",
            )
            with (
                patch(
                    "app.services.harbor_task_exporter.repository_identity",
                    return_value=self.repository,
                ),
                patch(
                    "app.services.harbor_task_exporter._git_output",
                    side_effect=[
                        BASE_COMMIT,
                        REPOSITORY_URL,
                        "",
                    ],
                ),
                patch("app.services.harbor_task_exporter.EXPORT_DIR", repository_path),
            ):
                result = create_harbor_task_export(
                    repository_path,
                    self.task_package,
                    self.validation_report,
                )

            with zipfile.ZipFile(repository_path / result["filename"]) as archive:
                task_toml = archive.read(
                    next(name for name in archive.namelist() if name.endswith("/task.toml"))
                ).decode("utf-8")
                dockerfile = archive.read(
                    next(
                        name for name in archive.namelist()
                        if name.endswith("/environment/Dockerfile")
                    )
                ).decode("utf-8")

        self.assertEqual(result["repository"], REPOSITORY_URL)
        self.assertIn('repository_url = "https://github.com/example/project"', task_toml)
        self.assertIn("https://github.com/example/project.git", dockerfile)
        self.assertNotIn("innodata", task_toml.lower())
        self.assertNotIn("pallets/click", task_toml.lower())
    def test_export_requires_passing_validation(self):
        with self.assertRaisesRegex(ValueError, "Only validated tasks"):
            create_harbor_task_export(
                Path("."),
                self.task_package,
                {**self.validation_report, "status": "failed"},
            )

    @unittest.skipUnless(harbor_cli_command([]), "Harbor CLI is not installed")
    def test_export_passes_installed_harbor_linter(self):
        with tempfile.TemporaryDirectory() as temporary_directory:
            repository_path = Path(temporary_directory) / "repo"
            (repository_path / "tests").mkdir(parents=True)
            (repository_path / "tests" / "test_existing.py").write_text(
                "def test_existing():\n    assert True\n",
                encoding="utf-8",
            )
            (repository_path / "pyproject.toml").write_text(
                '[project]\nname = "example-project"\nlicense = "BSD-3-Clause"\n',
                encoding="utf-8",
            )
            with (
                patch(
                    "app.services.harbor_task_exporter.repository_identity",
                    return_value=self.repository,
                ),
                patch(
                    "app.services.harbor_task_exporter._git_output",
                    side_effect=[BASE_COMMIT, REPOSITORY_URL, ""],
                ),
                patch(
                    "app.services.harbor_task_exporter.EXPORT_DIR",
                    repository_path,
                ),
            ):
                result = create_harbor_task_export(
                    repository_path,
                    self.task_package,
                    self.validation_report,
                )

            lint = lint_harbor_archive(repository_path / result["filename"])

        self.assertEqual(lint["status"], "passed", lint)


if __name__ == "__main__":
    unittest.main()
