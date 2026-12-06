import json
import subprocess
import sys
import tempfile
import unittest
import zipfile
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch
from uuid import uuid4

from app.services.task_factory import (
    _repository_context,
    _read_model_json,
    _verified_evidence,
    generate_task_candidates,
    generate_task_package,
    preview_task_source,
    repository_identity,
)
from app.services.openrouter_service import OpenRouterResponseError
from app.services.task_package_exporter import (
    _task_test_instructions,
    _validate_archive_contents,
    create_task_package_export,
)
from app.services.task_validation import (
    UPLOAD_DIR,
    ReferencePatchFormatError,
    _has_behavior_assertion,
    _validate_patch_hunks,
    _failure_reasons,
    _has_assertion_failures,
    validate_task_package,
)


def fake_client(response):
    message = SimpleNamespace(content=json.dumps(response))
    choice = SimpleNamespace(message=message)
    completion = SimpleNamespace(choices=[choice])
    completions = SimpleNamespace(create=lambda **_: completion)
    return SimpleNamespace(chat=SimpleNamespace(completions=completions))


def fake_raw_client(content):
    message = SimpleNamespace(content=content)
    choice = SimpleNamespace(message=message)
    completion = SimpleNamespace(choices=[choice])
    completions = SimpleNamespace(create=lambda **_: completion)
    return SimpleNamespace(chat=SimpleNamespace(completions=completions))


class TaskFactoryTests(unittest.TestCase):
    def setUp(self):
        self.temporary_directory = tempfile.TemporaryDirectory(
            dir=str(UPLOAD_DIR),
            prefix="factory_test_",
        )
        self.repository = Path(self.temporary_directory.name)
        (self.repository / "calculator.py").write_text(
            "def add(left, right):\n    return left + right\n",
            encoding="utf-8",
        )
        (self.repository / "test_calculator.py").write_text(
            "import unittest\n\nclass CalculatorTests(unittest.TestCase):\n"
            "    def test_add(self):\n        self.assertEqual(2, 1 + 1)\n",
            encoding="utf-8",
        )

    def tearDown(self):
        self.temporary_directory.cleanup()

    def test_only_assertion_failures_count_as_feature_missing_evidence(self):
        expected_red = {
            "status": "failed",
            "language": "python",
            "test_results": {"failed": 1, "errors": 0},
            "stdout": "E       assert 0 == 1",
            "stderr": "",
        }
        missing_dependency = {
            "status": "failed",
            "language": "python",
            "test_results": {"failed": 1, "errors": 0},
            "stdout": "ModuleNotFoundError: No module named 'unavailable'",
            "stderr": "",
        }
        setup_error = {
            "status": "setup_failed",
            "test_results": {"failed": 0, "errors": 1},
            "stdout": "",
            "stderr": "dependency restoration failed",
        }

        self.assertTrue(_has_assertion_failures(expected_red))
        self.assertFalse(_has_assertion_failures(missing_dependency))
        self.assertFalse(_has_assertion_failures(setup_error))
        self.assertTrue(
            _has_assertion_failures(
                {
                    "status": "failed",
                    "language": "python",
                    "test_results": {"failed": 1, "errors": 0},
                    "stdout": "E       assert 0 == 1",
                    "stderr": "mkdir: cannot create directory /root: Permission denied",
                }
            )
        )
        self.assertIn("ModuleNotFoundError", _failure_reasons(missing_dependency)[0])

    def test_feature_test_must_assert_behavior_not_symbol_presence(self):
        examples = {
            "python": (
                "import calculator\n"
                "def test_multiply():\n"
                "    multiply = getattr(calculator, 'multiply', None)\n"
                "    assert callable(multiply)\n"
                "    assert multiply(3, 4) == 12\n",
                "import calculator\n"
                "def test_multiply():\n"
                "    assert callable(getattr(calculator, 'multiply', None))\n",
            ),
            "node": (
                'assert.equal(calculator.multiply(3, 4), 12);\n',
                "assert.equal(typeof calculator.multiply, 'function');\n",
            ),
            "java": (
                "if (Calculator.multiply(3, 4) != 12) { "
                "throw new AssertionError(\"wrong product\"); }\n",
                "if (Calculator.class.getMethod(\"multiply\") == null) { "
                "throw new AssertionError(\"missing\"); }\n",
            ),
            "go": (
                "if got := Multiply(3, 4); got != 12 { "
                "t.Fatalf(\"Multiply = %d, want 12\", got) }\n",
                "if !hasMultiply() { t.Fatal(\"missing\") }\n",
            ),
        }
        for language, (behavior_test, existence_only_test) in examples.items():
            with self.subTest(language=language):
                self.assertTrue(_has_behavior_assertion(language, behavior_test))
                self.assertFalse(_has_behavior_assertion(language, existence_only_test))
        self.assertTrue(
            _has_behavior_assertion(
                "python",
                "self.assertEqual(12, calculator.multiply(3, 4))",
            )
        )
        self.assertTrue(
            _has_behavior_assertion(
                "python",
                "result = calculator.multiply(3, 4)\n"
                "self.assertEqual(12, result)",
            )
        )
        self.assertFalse(
            _has_behavior_assertion(
                "python",
                "self.assertEqual(True, callable(getattr(calculator, 'multiply', None)))",
            )
        )
        self.assertFalse(
            _has_behavior_assertion(
                "python",
                "expected = 12\nself.assertEqual(12, expected)",
            )
        )
        self.assertFalse(_has_behavior_assertion("python", "def test_feature(:\n"))

    def test_feature_assertion_accepts_captured_runtime_output(self):
        feature_test = (
            "formatter.write_table([('name', 'value')])\n"
            "output = formatter.getvalue()\n"
            "self.assertEqual('name  value\\n', output)\n"
        )

        self.assertTrue(_has_behavior_assertion("python", feature_test))

    def test_counterfactual_failure_must_be_a_runtime_assertion(self):
        examples = {
            "python": ("E       assert 0 == 12", "E       TypeError: wrong signature"),
            "node": ("AssertionError [ERR_ASSERTION]", "TypeError: wrong signature"),
            "java": (
                "java.lang.AssertionError: expected 12",
                "java.lang.NoSuchMethodError: missing",
            ),
            "go": (
                "codeforge_feature_abcd_test.go:8: Multiply = 0, want 12",
                "panic: runtime error",
            ),
        }
        for language, (assertion_output, error_output) in examples.items():
            with self.subTest(language=language):
                result = {
                    "status": "failed",
                    "language": language,
                    "test_results": {"failed": 1, "errors": 0},
                    "stdout": assertion_output,
                    "stderr": "",
                }
                self.assertTrue(_has_assertion_failures(result))
                result["stdout"] = error_output
                self.assertFalse(_has_assertion_failures(result))

    def test_repository_identity_changes_when_source_changes(self):
        first = repository_identity(self.repository)
        (self.repository / "calculator.py").write_text(
            "def add(left, right):\n    return left + right + 0\n",
            encoding="utf-8",
        )
        second = repository_identity(self.repository)

        self.assertEqual(first["version"], f"snapshot:sha256:{first['snapshot_sha256']}")
        self.assertNotEqual(first["snapshot_sha256"], second["snapshot_sha256"])

    def test_source_preview_excludes_sensitive_and_user_excluded_files(self):
        private_directory = self.repository / "private"
        private_directory.mkdir()
        (self.repository / ".env.local").write_text(
            "API_KEY=never-send-this\n",
            encoding="utf-8",
        )
        (private_directory / "settings.py").write_text(
            "password = 'example-sensitive-value'\n",
            encoding="utf-8",
        )
        (self.repository / "excluded.py").write_text(
            "def private_feature():\n    return True\n",
            encoding="utf-8",
        )

        preview = preview_task_source(self.repository, ["excluded.py"])
        preview_paths = [item["path"] for item in preview["files"]]
        preview_content = "\n".join(item["preview"] for item in preview["files"])

        self.assertIn("calculator.py", preview_paths)
        self.assertNotIn("excluded.py", preview_paths)
        self.assertNotIn("private/settings.py", preview_paths)
        self.assertNotIn(".env.local", preview_content)
        self.assertNotIn("never-send-this", preview_content)

    def test_source_preview_rejects_parent_directory_exclusions(self):
        with self.assertRaisesRegex(ValueError, "Invalid exclusion path"):
            preview_task_source(self.repository, ["../outside.py"])

    def test_nested_project_applies_repository_relative_exclusions(self):
        with tempfile.TemporaryDirectory() as temporary_directory:
            repository = Path(temporary_directory)
            project = repository / "frontend"
            project.mkdir()
            (project / "package.json").write_text(
                json.dumps({"dependencies": {"safe-library": "^1.0.0"}}),
                encoding="utf-8",
            )
            (project / "app.js").write_text(
                "export function app() { return true; }\n",
                encoding="utf-8",
            )
            (project / "private.js").write_text(
                "export function privateFeature() { return false; }\n",
                encoding="utf-8",
            )

            context = _repository_context(
                repository,
                ["frontend/private.js", "frontend/package.json"],
            )

        self.assertEqual(context["repository"]["project_root"], "frontend")
        self.assertEqual([source["path"] for source in context["source_files"]], ["app.js"])
        self.assertNotIn("safe-library", " ".join(context["dependencies"]))
        self.assertNotIn(
            "private.js",
            context["analysis"]["file_structure"],
        )
        self.assertNotIn(
            "package.json",
            context["analysis"]["file_structure"],
        )

    def test_candidates_require_existing_repository_evidence(self):
        candidate = {
            "title": "Add subtraction",
            "problem": "Users can add but cannot subtract.",
            "why_here": "The calculator module only exposes addition.",
            "existing_behavior_check": "The only defined operation is add.",
            "evidence": [{
                "path": "calculator.py",
                "reason": "Current add function.",
                "symbols": ["add"],
            }],
            "expected_implementation_changes": ["Add a subtract function."],
            "testability": "Call subtract with positive and negative inputs.",
            "acceptance_criteria": ["Subtract two integers."],
            "difficulty": "Easy",
            "distinctive_angle": "A focused arithmetic extension.",
        }
        operations = (
            "subtraction",
            "multiplication",
            "division",
            "remainder",
            "exponentiation",
        )
        response = {
            "candidates": [
                {
                    **candidate,
                    "title": f"Add {operation}",
                    "problem": f"The calculator cannot calculate {operation} values.",
                    "expected_implementation_changes": [
                        f"Implement {operation} with signed integers."
                    ],
                    "acceptance_criteria": [
                        f"The {operation} output must equal example {index}."
                    ],
                    "distinctive_angle": f"A {operation} operation.",
                }
                for index, operation in enumerate(operations, start=1)
            ]
        }
        with patch("app.services.task_factory.client", fake_client(response)):
            result = generate_task_candidates(self.repository)

        self.assertEqual(result["candidates"][0]["evidence"], ["calculator.py"])
        self.assertEqual(
            result["candidates"][0]["evidence_details"][0]["symbols"][0]["name"],
            "add",
        )
        self.assertEqual(
            result["candidates"][0]["expected_implementation_changes"],
            ["Implement subtraction with signed integers."],
        )
        self.assertEqual(result["repository"]["language"], "python")

    def test_candidate_generation_rejects_reworded_duplicates(self):
        template = {
            "problem": "Users cannot group command options into a shared reusable rule.",
            "why_here": "The existing command class owns option registration.",
            "existing_behavior_check": "There is no shared grouping behavior.",
            "evidence": [{"path": "calculator.py", "symbols": ["add"]}],
            "expected_implementation_changes": [
                "Add a reusable option group rule."
            ],
            "testability": "Register multiple options and inspect their group.",
            "acceptance_criteria": ["Grouped options expose their shared rule."],
            "difficulty": "Medium",
            "distinctive_angle": "Shared command option behavior.",
        }
        response = {
            "candidates": [
                {**template, "title": f"Option grouping direction {index}"}
                for index in range(1, 6)
            ]
        }
        with patch("app.services.task_factory.client", fake_client(response)):
            with self.assertRaisesRegex(
                OpenRouterResponseError,
                "overlapping task candidates",
            ):
                generate_task_candidates(self.repository)

    def test_candidate_generation_requires_five_usable_directions(self):
        response = {
            "candidates": [{
                "title": "Add subtraction",
                "problem": "Add a subtraction operation.",
                "why_here": "The calculator currently adds values.",
                "existing_behavior_check": "Only addition exists.",
                "evidence": [{"path": "calculator.py", "symbols": ["add"]}],
                "expected_implementation_changes": ["Add subtraction."],
                "testability": "Call subtraction.",
                "acceptance_criteria": ["5 - 2 returns 3."],
                "difficulty": "Easy",
                "distinctive_angle": "A focused arithmetic feature.",
            }]
        }
        with patch("app.services.task_factory.client", fake_client(response)):
            with self.assertRaisesRegex(OpenRouterResponseError, "five distinct"):
                generate_task_candidates(self.repository)

    def test_candidates_reject_fabricated_evidence_symbols_and_paths(self):
        response = {
            "candidates": [{
                "title": "Add subtraction",
                "problem": "Users can add but cannot subtract.",
                "why_here": "The calculator module only exposes addition.",
                "existing_behavior_check": "The only defined operation is add.",
                "evidence": [{
                    "path": "calculator.py",
                    "symbols": ["invented_function"],
                }],
                "expected_implementation_changes": ["Add subtract."],
                "testability": "Call subtract with sample inputs.",
                "acceptance_criteria": ["Subtract two integers."],
            }]
        }
        with patch("app.services.task_factory.client", fake_client(response)):
            with self.assertRaisesRegex(
                OpenRouterResponseError,
                "reviewed repository context",
            ):
                generate_task_candidates(self.repository)

        response["candidates"][0]["evidence"] = [{"path": "missing.py"}]
        with patch("app.services.task_factory.client", fake_client(response)):
            with self.assertRaisesRegex(
                OpenRouterResponseError,
                "reviewed repository context",
            ):
                generate_task_candidates(self.repository)

    def test_ai_json_parser_rejects_fences_and_trailing_content(self):
        for content in (
            '```json\n{"candidates": []}\n```',
            '{"candidates": []}\nextra response text',
        ):
            with self.subTest(content=content):
                with patch(
                    "app.services.task_factory.client",
                    fake_raw_client(content),
                ):
                    with self.assertRaises(OpenRouterResponseError):
                        _read_model_json("system", "user", 100)

    def test_ai_json_requests_use_json_object_response_format(self):
        requests = []
        client = fake_client({"result": "ok"})
        original_create = client.chat.completions.create
        client.chat.completions.create = (
            lambda **request: requests.append(request) or original_create(**request)
        )

        with patch("app.services.task_factory.client", client):
            result = _read_model_json("system", "user", 100)

        self.assertEqual(result, {"result": "ok"})
        self.assertEqual(
            requests[0]["response_format"],
            {"type": "json_object"},
        )

    def test_patch_hunk_validation_requires_valid_declared_line_counts(self):
        malformed_patches = (
            (
                "diff --git a/calculator.py b/calculator.py\n"
                "--- a/calculator.py\n"
                "+++ b/calculator.py\n"
                "+def subtract(left, right):\n"
            ),
            (
                "diff --git a/calculator.py b/calculator.py\n"
                "--- a/calculator.py\n"
                "+++ b/calculator.py\n"
                "@@ -1 +1 @@\n"
                " def add(left, right):\n"
                "+    return left + right\n"
            ),
        )
        diagnostics = (
            "no unified `@@` hunk",
            "declares 1 old and 1 new lines but contains 1 old and 2 new lines",
        )
        for malformed_patch, diagnostic in zip(malformed_patches, diagnostics):
            with self.subTest(diagnostic=diagnostic):
                with self.assertRaisesRegex(ReferencePatchFormatError, diagnostic):
                    _validate_patch_hunks(malformed_patch)

    def test_task_package_corrects_only_a_patch_rejected_by_deterministic_validation(self):
        invalid_patch = (
            "diff --git a/calculator.py b/calculator.py\n"
            "--- a/calculator.py\n"
            "+++ b/calculator.py\n"
            "+def subtract(left, right):\n"
            "+    return left - right\n"
        )
        corrected_patch = (
            "diff --git a/calculator.py b/calculator.py\n"
            "--- a/calculator.py\n"
            "+++ b/calculator.py\n"
            "@@ -1,2 +1,5 @@\n"
            " def add(left, right):\n"
            "     return left + right\n"
            "+\n"
            "+def subtract(left, right):\n"
            "+    return left - right\n"
        )
        generated_response = {
            "title": "Add subtraction",
            "summary": "Add integer subtraction.",
            "difficulty": "Easy",
            "requirements": ["Add subtract(left, right)."],
            "acceptance_criteria": ["subtract(5, 3) returns 2."],
            "affected_files": ["calculator.py"],
            "reference_patch": invalid_patch,
            "feature_test_code": (
                "import unittest\nimport calculator\n\n"
                "class FeatureTests(unittest.TestCase):\n"
                "    def test_subtract(self):\n"
                "        self.assertEqual(calculator.subtract(5, 3), 2)\n"
            ),
            "regression_test_code": (
                "import unittest\nimport calculator\n\n"
                "class RegressionTests(unittest.TestCase):\n"
                "    def test_add(self):\n"
                "        self.assertEqual(calculator.add(2, 3), 5)\n"
            ),
        }
        candidate = {
            "title": "Add subtraction",
            "evidence": ["calculator.py"],
            "evidence_details": [{
                "path": "calculator.py",
                "reason": "Only add exists.",
                "symbols": [{
                    "name": "add",
                    "kind": "function",
                    "line": 1,
                    "end_line": 2,
                }],
            }],
            "expected_implementation_changes": ["Define subtract."],
        }
        correction_prompts = []

        def fake_generation(prompt):
            if "Repair only the reference patch" in prompt:
                correction_prompts.append(prompt)
                return {"reference_patch": corrected_patch}
            return generated_response

        with (
            patch(
                "app.services.task_factory._read_model_json",
                side_effect=lambda _system, prompt, *_args, **_kwargs: fake_generation(prompt),
            ) as model_request,
            patch(
                "app.services.task_validation.preflight_generated_task_package",
            ) as preflight,
        ):
            package = generate_task_package(self.repository, candidate)

        self.assertEqual(package["schema_version"], "codeforge.task.v1")
        self.assertEqual(package["reference_patch"], corrected_patch)
        self.assertEqual(model_request.call_count, 2)
        self.assertEqual(len(correction_prompts), 1)
        self.assertIn("no unified `@@` hunk", correction_prompts[0])
        self.assertIn("calculator.py", correction_prompts[0])
        preflight.assert_called_once()

    def test_patch_correction_attempts_are_bounded_and_report_last_diagnostic(self):
        invalid_patch = (
            "diff --git a/calculator.py b/calculator.py\n"
            "--- a/calculator.py\n"
            "+++ b/calculator.py\n"
            "+def subtract(left, right):\n"
        )
        response = {
            "title": "Add subtraction",
            "summary": "Add integer subtraction.",
            "difficulty": "Easy",
            "requirements": ["Add subtract(left, right)."],
            "acceptance_criteria": ["subtract(5, 3) returns 2."],
            "affected_files": ["calculator.py"],
            "reference_patch": invalid_patch,
            "feature_test_code": (
                "import unittest\nimport calculator\n\n"
                "class FeatureTests(unittest.TestCase):\n"
                "    def test_subtract(self):\n"
                "        self.assertEqual(calculator.subtract(5, 3), 2)\n"
            ),
            "regression_test_code": (
                "import unittest\nimport calculator\n\n"
                "class RegressionTests(unittest.TestCase):\n"
                "    def test_add(self):\n"
                "        self.assertEqual(calculator.add(2, 3), 5)\n"
            ),
        }
        candidate = {
            "title": "Add subtraction",
            "evidence": ["calculator.py"],
            "evidence_details": [{
                "path": "calculator.py",
                "reason": "Only add exists.",
                "symbols": [{
                    "name": "add",
                    "kind": "function",
                    "line": 1,
                    "end_line": 2,
                }],
            }],
        }
        request_count = 0

        def repeat_invalid_patch(_system, prompt, *_args, **_kwargs):
            nonlocal request_count
            request_count += 1
            if "Repair only the reference patch" in prompt:
                return {"reference_patch": invalid_patch}
            return response

        with patch(
            "app.services.task_factory._read_model_json",
            side_effect=repeat_invalid_patch,
        ):
            with self.assertRaisesRegex(
                OpenRouterResponseError,
                "remained invalid after 2 bounded correction attempts.*no unified",
            ) as raised:
                generate_task_package(self.repository, candidate)

        self.assertEqual(request_count, 3)
        self.assertEqual(
            raised.exception.error_code,
            "openrouter_task_package_patch_correction_exhausted",
        )

    def test_evidence_must_be_in_reviewed_context_and_use_relative_paths(self):
        source_files = [{"path": "calculator.py", "symbols": []}]
        (self.repository / "unshared.py").write_text(
            "def hidden():\n    return True\n",
            encoding="utf-8",
        )

        with self.assertRaisesRegex(ValueError, "not included in the reviewed source"):
            _verified_evidence(
                ["unshared.py"],
                self.repository,
                source_files,
            )
        with self.assertRaisesRegex(ValueError, "unsafe"):
            _verified_evidence(
                ["C:/outside.py"],
                self.repository,
                source_files,
            )

    def test_task_package_uses_executable_language_specific_test_contract(self):
        patch_text = (
            "diff --git a/calculator.py b/calculator.py\n"
            "--- a/calculator.py\n"
            "+++ b/calculator.py\n"
            "@@ -1,2 +1,5 @@\n"
            " def add(left, right):\n"
            "     return left + right\n"
            "+\n"
            "+def subtract(left, right):\n"
            "+    return left - right\n"
        )
        response = {
            "title": "Add subtraction",
            "summary": "Add an integer subtraction operation.",
            "difficulty": "Easy",
            "requirements": ["Add subtract(left, right)."],
            "acceptance_criteria": ["subtract(5, 3) returns 2."],
            "affected_files": ["calculator.py"],
            "reference_patch": patch_text,
            "feature_test_code": (
                "import unittest\nimport calculator\n\n"
                "class FeatureTests(unittest.TestCase):\n"
                "    def test_subtract(self):\n"
                "        self.assertEqual(calculator.subtract(5, 3), 2)\n"
            ),
            "regression_test_code": (
                "import unittest\nimport calculator\n\n"
                "class RegressionTests(unittest.TestCase):\n"
                "    def test_add(self):\n"
                "        self.assertEqual(calculator.add(2, 3), 5)\n"
            ),
        }
        candidate = {
            "title": "Add subtraction",
            "evidence": ["calculator.py"],
            "evidence_details": [{
                "path": "calculator.py",
                "reason": "Only add exists.",
                "symbols": [{"name": "add", "kind": "function", "line": 1, "end_line": 2}],
            }],
            "expected_implementation_changes": ["Define subtract."],
            "testability": "Test positive and negative inputs.",
            "existing_behavior_check": "Only add is defined.",
            "difficulty": "Easy",
            "distinctive_angle": "A focused arithmetic extension.",
        }
        captured_request = {}
        fake_completion = SimpleNamespace(choices=[
            SimpleNamespace(message=SimpleNamespace(content=json.dumps(response))),
        ])
        fake_completions = SimpleNamespace(
            create=lambda **kwargs: (
                captured_request.update(kwargs) or fake_completion
            ),
        )
        fake_generation_client = SimpleNamespace(
            chat=SimpleNamespace(completions=fake_completions),
        )
        with (
            patch("app.services.task_factory.client", fake_generation_client),
            patch(
                "app.services.task_validation.preflight_generated_task_package",
            ) as preflight,
        ):
            package = generate_task_package(self.repository, candidate)

        self.assertEqual(package["schema_version"], "codeforge.task.v1")
        self.assertEqual(package["tests"]["commands"], ["python -m pytest -q"])
        self.assertEqual(len(package["tests"]["feature_files"]), 1)
        self.assertIn("diff --git", package["reference_patch"])
        generation_prompt = captured_request["messages"][1]["content"]
        self.assertIn('getattr(module, "new_name", None)', generation_prompt)
        self.assertIn("not ImportError or AttributeError", generation_prompt)
        preflight.assert_called_once()

    def test_validation_requires_feature_red_regression_green_and_reference_green(self):
        task_id = str(uuid4())
        token = task_id.replace("-", "")[:10]
        package = {
            "schema_version": "codeforge.task.v1",
            "task_id": task_id,
            "repository": repository_identity(self.repository),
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
                "feature_files": [f"test_codeforge_feature_{token}.py"],
                "regression_files": [f"test_codeforge_regression_{token}.py"],
                "feature_code": "import unittest\nclass FeatureTests(unittest.TestCase): pass\n",
                "regression_code": "import unittest\nclass RegressionTests(unittest.TestCase): pass\n",
                "commands": ["python -m pytest -q"],
            },
            "reference_patch": (
                "diff --git a/calculator.py b/calculator.py\n"
                "--- a/calculator.py\n"
                "+++ b/calculator.py\n"
                "@@ -1,2 +1,5 @@\n"
                " def add(left, right):\n"
                "     return left + right\n"
                "+\n"
                "+def subtract(left, right):\n"
                "+    return left - right\n"
            ),
        }
        passed = {
            "status": "passed",
            "test_results": {"passed": 1, "failed": 0, "errors": 0},
            "stdout": "1 passed",
            "stderr": "",
        }
        failed_assertion = {
            "status": "failed",
            "language": "python",
            "test_results": {"passed": 0, "failed": 1, "errors": 0},
            "stdout": "E       assert 0 == 1",
            "stderr": "",
        }

        with (
            patch(
                "app.services.task_validation._run_tests",
                side_effect=[
                    passed,
                    failed_assertion,
                    passed,
                    passed,
                    passed,
                    passed,
                ],
            ),
            patch(
                "app.services.task_validation.run_optional_feature_mutation_tests",
                return_value={
                    "status": "completed",
                    "total_mutants": 1,
                    "killed": 1,
                    "survived": 0,
                    "untested": 0,
                    "mutation_score": 100,
                    "results": [],
                },
            ) as mutation_tests,
        ):
            report = validate_task_package(
                self.repository,
                package,
                include_mutation_evidence=True,
            )

        self.assertEqual(report["status"], "passed")
        self.assertEqual(report["score"], 100)
        self.assertEqual(
            report["optional_mutation_evidence"]["mutation_score"],
            100,
        )
        mutation_tests.assert_called_once()

    def test_package_export_contains_version_interface_and_tests(self):
        task_id = str(uuid4())
        token = task_id.replace("-", "")[:10]
        (self.repository / ".env").write_text(
            "API_KEY='export-must-never-contain-this-value'\n",
            encoding="utf-8",
        )
        (self.repository / "private_settings.py").write_text(
            "password = 'also-never-export-this-value'\n",
            encoding="utf-8",
        )
        package = {
            "schema_version": "codeforge.task.v1",
            "task_id": task_id,
            "repository": repository_identity(self.repository),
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
                "acceptance_criteria": ["5 - 3 returns 2."],
                "evidence": ["calculator.py"],
            },
            "implementation": {
                "patch_file": "reference.patch",
                "affected_files": ["calculator.py"],
            },
            "tests": {
                "feature_files": [f"test_codeforge_feature_{token}.py"],
                "regression_files": [f"test_codeforge_regression_{token}.py"],
                "feature_code": "import unittest\n",
                "regression_code": "import unittest\n",
                "commands": ["python -m pytest -q"],
            },
            "reference_patch": "diff --git a/calculator.py b/calculator.py\n",
        }
        report = {"task_id": task_id, "status": "passed", "score": 100}

        with tempfile.TemporaryDirectory() as output_directory:
            with patch(
                "app.services.task_package_exporter.EXPORT_DIR",
                Path(output_directory),
            ):
                with self.assertRaisesRegex(ValueError, "passing validation evidence"):
                    create_task_package_export(
                        self.repository,
                        package,
                        {**report, "status": "failed"},
                    )
                with self.assertRaisesRegex(ValueError, "cannot omit files required"):
                    create_task_package_export(
                        self.repository,
                        package,
                        report,
                        export_excluded_paths=["calculator.py"],
                    )
                exported = create_task_package_export(
                    self.repository,
                    package,
                    report,
                    export_excluded_paths=["test_calculator.py"],
                )
                with zipfile.ZipFile(Path(output_directory) / exported["filename"]) as archive:
                    manifest = json.loads(archive.read("task-package.json"))
                    readme = archive.read("README.md").decode("utf-8")
                    source_manifest = json.loads(
                        archive.read("environment/source_manifest.json")
                    )
                    entries = archive.namelist()
                    exported_files = [
                        archive.read(entry)
                        for entry in entries
                        if not entry.endswith("/")
                    ]
                    extracted_package = Path(output_directory) / "extracted"
                    archive.extractall(extracted_package)
                verifier = extracted_package / "tools" / "verify_task_package.py"
                verified = subprocess.run(
                    [sys.executable, str(verifier), str(extracted_package)],
                    capture_output=True,
                    text=True,
                    check=False,
                )
                self.assertEqual(
                    verified.returncode,
                    0,
                    verified.stderr or verified.stdout,
                )
                self.assertIn("Package verification passed", verified.stdout)

                (extracted_package / "starting_repository" / "calculator.py").write_text(
                    "tampered source\n",
                    encoding="utf-8",
                )
                tampered = subprocess.run(
                    [sys.executable, str(verifier), str(extracted_package)],
                    capture_output=True,
                    text=True,
                    check=False,
                )
                self.assertNotEqual(tampered.returncode, 0)
                self.assertIn("File hash mismatch", tampered.stderr)

        self.assertEqual(manifest["interface_version"], "codeforge.task.v1")
        self.assertTrue(manifest["repository"]["version"].startswith("snapshot:sha256:"))
        self.assertIn(
            f"starting_repository/test_codeforge_feature_{token}.py",
            entries,
        )
        self.assertIn(f"tests/feature/{Path(package['tests']['feature_files'][0]).name}", entries)
        self.assertIn(
            f"tests/regression/{Path(package['tests']['regression_files'][0]).name}",
            entries,
        )
        self.assertIn("validation/validation_report.json", entries)
        self.assertIn("environment/runtime.json", entries)
        self.assertIn("environment/codeforge.task.v1.schema.json", entries)
        self.assertIn("tools/verify_task_package.py", entries)
        self.assertIn("python -m pytest -q test_codeforge_feature_", readme)
        self.assertIn("git apply --check ..\\reference.patch", readme)
        self.assertIn("python tools/verify_task_package.py .", readme)
        self.assertNotIn("test-classpath", readme)
        self.assertTrue(source_manifest["sanitized_export"])
        self.assertEqual(set(source_manifest["redacted_paths"]), {".env", "private_settings.py"})
        self.assertNotIn(
            "starting_repository/test_calculator.py",
            entries,
        )
        self.assertIn(
            {"path": "test_calculator.py", "category": "user_exclusion"},
            source_manifest["omitted_files"],
        )
        self.assertEqual(exported["omitted_path_count"], 3)
        self.assertFalse(any(b"export-must-never-contain-this-value" in content for content in exported_files))
        self.assertFalse(any(b"also-never-export-this-value" in content for content in exported_files))
        self.assertIn("reference.patch", entries)

    def test_java_export_instructions_use_standalone_test_main_classpath(self):
        feature_command, regression_command, suite_command, setup = (
            _task_test_instructions(
                {
                    "task_id": "12345678-1234-5678-1234-567812345678",
                    "runtime": {"language": "java"},
                    "tests": {
                        "feature_files": ["src/test/java/example/FeatureTest.java"],
                        "regression_files": [
                            "src/test/java/example/RegressionTest.java"
                        ],
                        "feature_code": "package example;\nclass FeatureTest {}\n",
                        "regression_code": (
                            "package example;\nclass RegressionTest {}\n"
                        ),
                    },
                }
            )
        )

        self.assertIn("PowerShell: java -cp $classpath example.FeatureTest", feature_command)
        self.assertIn('Bash: java -cp "$CLASSPATH" example.FeatureTest', feature_command)
        self.assertIn(
            "PowerShell: java -cp $classpath example.RegressionTest",
            regression_command,
        )
        self.assertIn("dependency:build-classpath", setup)
        self.assertIn("mvn -B -ntp test", suite_command)
        self.assertNotIn("<test-classpath>", feature_command + regression_command + setup)

    def test_final_archive_scan_rejects_secret_content(self):
        with tempfile.TemporaryDirectory() as temporary_directory:
            archive_path = Path(temporary_directory) / "unsafe.zip"
            with zipfile.ZipFile(archive_path, "w") as archive:
                archive.writestr(
                    "starting_repository/config.py",
                    ("x" * 70000)
                    + '\nAPI_KEY="this-is-a-test-secret-value"\n',
                )

            with self.assertRaisesRegex(ValueError, "secret filter"):
                _validate_archive_contents(archive_path)


if __name__ == "__main__":
    unittest.main()
