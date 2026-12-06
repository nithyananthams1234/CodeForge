import json
import unittest
from pathlib import Path
from uuid import uuid4

from pydantic import ValidationError

from app.services.task_schema import (
    TASK_PACKAGE_JSON_SCHEMA,
    validate_task_package,
)


class TaskSchemaTests(unittest.TestCase):
    def setUp(self):
        self.package = {
            "schema_version": "codeforge.task.v1",
            "task_id": str(uuid4()),
            "repository": {
                "version": "starting-commit",
                "snapshot_sha256": "a" * 64,
                "project_root": ".",
                "language": "python",
            },
            "runtime": {
                "language": "python",
                "project_root": ".",
                "version": "3.12",
                "framework": "pytest",
                "dependencies": [],
            },
            "task": {
                "title": "Add subtraction",
                "summary": "Add an integer subtraction operation.",
                "difficulty": "Easy",
                "requirements": ["Implement subtraction."],
                "acceptance_criteria": ["subtract(5, 3) returns 2."],
                "evidence": ["calculator.py"],
            },
            "implementation": {
                "patch_file": "reference.patch",
                "affected_files": ["calculator.py"],
            },
            "tests": {
                "feature_files": ["test_feature.py"],
                "regression_files": ["test_regression.py"],
                "commands": ["python -m pytest -q"],
            },
            "reference_patch": "diff --git a/calculator.py b/calculator.py",
        }

    def test_schema_is_versioned_and_package_is_normalized(self):
        self.assertEqual(
            TASK_PACKAGE_JSON_SCHEMA["$schema"],
            "https://json-schema.org/draft/2020-12/schema",
        )
        self.assertIn("allOf", TASK_PACKAGE_JSON_SCHEMA)
        schema_path = (
            Path(__file__).resolve().parents[1]
            / "app"
            / "schemas"
            / "codeforge.task.v1.schema.json"
        )
        self.assertEqual(
            json.loads(schema_path.read_text(encoding="utf-8")),
            TASK_PACKAGE_JSON_SCHEMA,
        )
        self.assertEqual(
            validate_task_package(self.package)["schema_version"],
            "codeforge.task.v1",
        )

    def test_schema_validation_rejects_missing_acceptance_criteria(self):
        self.package["task"]["acceptance_criteria"] = []

        with self.assertRaises(ValidationError):
            validate_task_package(self.package)

    def test_schema_validation_requires_a_reference_patch(self):
        self.package["reference_patch"] = None
        self.package["implementation"] = {
            "affected_files": ["calculator.py"],
        }

        with self.assertRaises(ValidationError):
            validate_task_package(self.package)
