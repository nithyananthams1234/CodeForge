import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from app.services.git_repository import (
    clone_git_repository,
    normalize_git_repository_url,
)


COMMIT = "a" * 40


class GitRepositoryTests(unittest.TestCase):
    def test_normalizes_allowed_https_repository_urls(self):
        self.assertEqual(
            normalize_git_repository_url("https://github.com/example/project"),
            "https://github.com/example/project.git",
        )
        self.assertEqual(
            normalize_git_repository_url("https://gitlab.com/group/project.git"),
            "https://gitlab.com/group/project.git",
        )

    def test_rejects_credentials_non_https_hosts_and_invalid_ports(self):
        invalid_urls = (
            "http://github.com/example/project",
            "https://user:password@github.com/example/project",
            "https://127.0.0.1/example/project",
            "https://github.com:444/example/project",
            "https://github.com:invalid/example/project",
        )
        for repository_url in invalid_urls:
            with self.subTest(repository_url=repository_url):
                with self.assertRaises(ValueError):
                    normalize_git_repository_url(repository_url)

    def test_clone_checks_out_the_exact_pinned_commit(self):
        results = [
            SimpleNamespace(returncode=0, stdout="", stderr="")
            for _ in range(3)
        ]
        results.append(SimpleNamespace(returncode=0, stdout=f"{COMMIT}\n", stderr=""))
        with tempfile.TemporaryDirectory() as temporary_directory:
            destination = Path(temporary_directory) / "project"
            with patch(
                "app.services.git_repository.subprocess.run",
                side_effect=results,
            ) as run:
                provenance = clone_git_repository(
                    "https://github.com/example/project",
                    COMMIT,
                    destination,
                )

        self.assertEqual(provenance["base_commit"], COMMIT)
        self.assertEqual(provenance["repository_url"], "https://github.com/example/project.git")
        self.assertEqual(provenance["filename"], "project")
        self.assertEqual(run.call_count, 4)
        self.assertIn(COMMIT, run.call_args_list[1].args[0])
        clone_environment = run.call_args_list[0].kwargs["env"]
        self.assertEqual(clone_environment["GIT_CONFIG_VALUE_0"], "false")

    def test_invalid_commit_is_rejected_before_running_git(self):
        with patch("app.services.git_repository.subprocess.run") as run:
            with self.assertRaisesRegex(ValueError, "full 40- or 64-character"):
                clone_git_repository(
                    "https://github.com/example/project",
                    "main",
                    Path("project"),
                )
        run.assert_not_called()


if __name__ == "__main__":
    unittest.main()
