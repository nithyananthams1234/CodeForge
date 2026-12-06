import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from app.services.task_mutation_validation import (
    run_optional_feature_mutation_tests,
)


class TaskMutationValidationTests(unittest.TestCase):
    def test_feature_tests_kill_mutant_and_original_source_is_restored(self):
        source = "def add(left, right):\n    return left + right\n"
        plus_column = source.splitlines()[1].index("+")
        with tempfile.TemporaryDirectory() as temporary_directory:
            project_root = Path(temporary_directory)
            source_path = project_root / "calculator.py"
            source_path.write_text(source, encoding="utf-8")
            package = {
                "runtime": {"language": "python"},
                "tests": {"feature_files": ["test_feature.py"]},
            }
            test_result = {
                "status": "failed",
                "test_results": {"failed": 1, "errors": 0},
            }
            with (
                patch(
                    "app.services.task_mutation_validation.find_mutation_candidates",
                    return_value=[
                        {
                            "file": "calculator.py",
                            "line": 2,
                            "column": plus_column,
                            "original": "+",
                            "replacement": "-",
                        }
                    ],
                ),
                patch(
                    "app.services.task_mutation_validation.run_unified_tests",
                    return_value=test_result,
                ) as run_tests,
            ):
                report = run_optional_feature_mutation_tests(
                    project_root,
                    package,
                    ["calculator.py"],
                )

            restored_source = source_path.read_text(encoding="utf-8")

        self.assertEqual(report["status"], "completed")
        self.assertEqual(report["killed"], 1)
        self.assertEqual(report["mutation_score"], 100)
        self.assertEqual(run_tests.call_args.args[1], ["test_feature.py"])
        self.assertEqual(restored_source, source)

    def test_unsupported_runtime_reports_mutation_as_not_applicable(self):
        report = run_optional_feature_mutation_tests(
            Path("."),
            {"runtime": {"language": "java"}, "tests": {"feature_files": []}},
            [],
        )

        self.assertEqual(report["status"], "not_applicable")
        self.assertIsNone(report["mutation_score"])


if __name__ == "__main__":
    unittest.main()
