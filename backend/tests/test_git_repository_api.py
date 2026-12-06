import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from uuid import uuid4

from fastapi.testclient import TestClient

from app.main import app


COMMIT = "b" * 40


class GitRepositoryApiTests(unittest.TestCase):
    def test_imports_a_pinned_repository_without_a_competition_baseline_gate(self):
        repository_id = str(uuid4())
        with tempfile.TemporaryDirectory() as temporary_directory:
            uploads = Path(temporary_directory)

            def clone(repository_url, commit, destination):
                destination.mkdir()
                (destination / "main.py").write_text("print('safe')\n", encoding="utf-8")
                return {
                    "repository_url": repository_url,
                    "base_commit": commit,
                    "filename": "project",
                }

            with (
                patch.dict(os.environ, {"CODEFORGE_AUTH_MODE": "local"}),
                patch("app.main.UPLOAD_DIR", uploads),
                patch("app.main.uuid4", return_value=repository_id),
                patch("app.main.consume_usage", return_value=(True, 0)),
                patch("app.main.clone_git_repository", side_effect=clone),
                patch(
                    "app.main.repository_identity",
                    return_value={
                        "version": f"git:{COMMIT}",
                        "snapshot_sha256": "a" * 64,
                        "project_root": ".",
                        "language": "python",
                    },
                ),
                patch("app.main.run_unified_tests") as baseline_tests,
            ):
                response = TestClient(app).post(
                    "/api/repository/clone",
                    json={
                        "repository_url": "https://github.com/example/project",
                        "base_commit": COMMIT,
                    },
                )

        self.assertEqual(response.status_code, 200, response.text)
        body = response.json()
        self.assertEqual(body["repository_id"], repository_id)
        self.assertEqual(body["repository_url"], "https://github.com/example/project")
        self.assertEqual(body["base_commit"], COMMIT)
        self.assertEqual(body["repository"]["version"], f"git:{COMMIT}")
        self.assertNotIn("baseline_validation", body)
        baseline_tests.assert_not_called()

    def test_rejects_an_oversized_git_checkout_and_cleans_it_up(self):
        with tempfile.TemporaryDirectory() as temporary_directory:
            uploads = Path(temporary_directory)

            def clone(_repository_url, commit, destination):
                destination.mkdir()
                (destination / "large.bin").write_bytes(b"12345")
                return {
                    "repository_url": "https://github.com/example/project.git",
                    "base_commit": commit,
                    "filename": "project",
                }

            with (
                patch.dict(os.environ, {"CODEFORGE_AUTH_MODE": "local"}),
                patch("app.main.UPLOAD_DIR", uploads),
                patch("app.main.consume_usage", return_value=(True, 0)),
                patch("app.main.clone_git_repository", side_effect=clone),
                patch("app.main.MAX_EXTRACTION_DEPTH", 32),
                patch("app.main.MAX_FILES", 10),
                patch("app.main.MAX_EXTRACTED_SIZE", 4),
            ):
                response = TestClient(app).post(
                    "/api/repository/clone",
                    json={
                        "repository_url": "https://github.com/example/project",
                        "base_commit": COMMIT,
                    },
                )

            self.assertEqual(response.status_code, 413, response.text)
            self.assertEqual(list(uploads.iterdir()), [])


if __name__ == "__main__":
    unittest.main()
