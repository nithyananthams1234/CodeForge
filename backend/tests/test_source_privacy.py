import tempfile
import unittest
from pathlib import Path

from app.services.challenge_generator import collect_source_code
from app.services.reference_solution_generator import collect_relevant_files
from app.services.source_privacy import (
    filter_repository_analysis_paths,
    normalize_excluded_paths,
    scan_file_secret_categories,
    secret_categories,
    sensitive_path_category,
)


class SourcePrivacyTests(unittest.TestCase):
    def test_detects_audited_credentials_without_returning_values(self):
        examples = {
            "aws_secret_access_key": "AWS_SECRET_ACCESS_KEY=ABCDEF1234567890ABCDEF1234567890",
            "credential_url": "PIP_EXTRA_INDEX_URL=https://user:secret-value@example.invalid/simple",
            "secret_assignment": 'DATABASE_PASSWORD = "a-long-database-password-value"',
            "private_key": "-----BEGIN OPENSSH PRIVATE KEY-----",
            "slack_token": "SLACK_TOKEN=xoxb-1234567890-abcdefgh",
            "stripe_secret_key": "PAYMENT=sk_live_1234567890abcdefghijkl",
        }

        for expected_category, content in examples.items():
            with self.subTest(category=expected_category):
                categories = secret_categories(content)
                self.assertIn(expected_category, categories)
                self.assertNotIn("secret-value", " ".join(categories))

    def test_short_password_assignments_are_filtered(self):
        self.assertIn(
            "secret_assignment",
            secret_categories('password = "password123"'),
        )

    def test_sensitive_filenames_and_nested_directories_are_case_insensitive(self):
        sensitive_paths = (
            ".NETRC",
            ".Docker/config.json",
            ".ssh/config",
            "nested/.AWS/credentials",
            "private/Server.PEM",
        )

        for path in sensitive_paths:
            with self.subTest(path=path):
                self.assertIsNotNone(sensitive_path_category(path))

    def test_exclusion_paths_are_normalized_and_reject_traversal_or_drive_paths(self):
        self.assertEqual(
            normalize_excluded_paths(["private\\configs/"]),
            ("private/configs",),
        )
        for unsafe in ("../outside", "C:\\outside", "/absolute/path", "src/*"):
            with self.subTest(path=unsafe):
                with self.assertRaises(ValueError):
                    normalize_excluded_paths([unsafe])

    def test_legacy_collectors_apply_exclusions_and_secret_filters(self):
        with tempfile.TemporaryDirectory() as temporary_directory:
            repository = Path(temporary_directory)
            (repository / "safe.py").write_text(
                "def safe_function():\n    return True\n",
                encoding="utf-8",
            )
            (repository / "private.py").write_text(
                'TOKEN = "must-not-reach-provider-secret-value"\n',
                encoding="utf-8",
            )
            (repository / "excluded.js").write_text(
                "function excludedFeature() { return true; }\n",
                encoding="utf-8",
            )
            (repository / ".netrc").write_text(
                "machine example.invalid login private password secret\n",
                encoding="utf-8",
            )

            challenge_context = collect_source_code(repository, ["excluded.js"])
            solution_context = collect_relevant_files(repository, ["excluded.js"])

        for context in (challenge_context, solution_context):
            self.assertIn("safe.py", context)
            self.assertNotIn("private.py", context)
            self.assertNotIn("excluded.js", context)
            self.assertNotIn("must-not-reach-provider-secret-value", context)
            self.assertNotIn(".netrc", context)

    def test_file_scan_reports_categories_only(self):
        with tempfile.TemporaryDirectory() as temporary_directory:
            source = Path(temporary_directory) / "settings.py"
            secret = "PIP_EXTRA_INDEX_URL=https://user:never-report-this@example.invalid/simple"
            source.write_text(secret, encoding="utf-8")

            categories = scan_file_secret_categories(source)

        self.assertIn("credential_url", categories)
        self.assertNotIn("never-report-this", " ".join(categories))

    def test_file_scan_detects_utf16_encoded_secrets(self):
        with tempfile.TemporaryDirectory() as temporary_directory:
            source = Path(temporary_directory) / "settings.txt"
            source.write_text(
                'API_KEY="utf16-secret-value-should-not-leak"\n',
                encoding="utf-16",
            )

            categories = scan_file_secret_categories(source)

        self.assertIn("secret_assignment", categories)

    def test_analysis_metadata_does_not_disclose_sensitive_or_excluded_paths(self):
        analysis = {
            "file_structure": [
                "src/public.py",
                ".env",
                "private/credential.py",
            ],
            "folder_names": [".", "private", "src"],
            "important_files": ["package.json", ".env"],
        }

        filtered = filter_repository_analysis_paths(
            analysis,
            normalize_excluded_paths(["private"]),
        )

        self.assertEqual(filtered["file_structure"], ["src/public.py"])
        self.assertEqual(filtered["folder_names"], ["src"])
        self.assertEqual(filtered["important_files"], ["package.json"])

    def test_dependency_metadata_drops_credential_bearing_package_urls(self):
        with tempfile.TemporaryDirectory() as temporary_directory:
            repository = Path(temporary_directory)
            (repository / "package.json").write_text(
                (
                    '{"dependencies":{"safe-library":"^1.2.3",'
                    '"private-library":"https://user:must-not-leak@example.invalid/pkg"}}'
                ),
                encoding="utf-8",
            )

            from app.services.task_factory import _dependencies

            dependencies = _dependencies(repository)
            excluded_dependencies = _dependencies(
                repository,
                ["package.json"],
            )

        self.assertIn("safe-library@^1.2.3", dependencies)
        self.assertNotIn("must-not-leak", " ".join(dependencies))
        self.assertNotIn("safe-library", " ".join(excluded_dependencies))
        self.assertNotIn("package.json", excluded_dependencies)

