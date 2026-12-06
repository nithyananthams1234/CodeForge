import os
import shutil
import tempfile
import unittest
from pathlib import Path
from uuid import uuid4

from app.services.task_factory import repository_identity
from app.services.openrouter_service import OpenRouterResponseError
from app.services.task_validation import (
    UPLOAD_DIR,
    preflight_generated_task_package,
    validate_task_package,
)


DOCKER_E2E_ENABLED = os.getenv("CODEFORGE_DOCKER_E2E") == "1"


def _write_project(root, files):
    for filename, contents in files.items():
        target = root / filename
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(contents, encoding="utf-8")


def _package(root, language, implementation_file, feature_code, regression_code, patch):
    task_id = str(uuid4())
    token = task_id.replace("-", "")[:10]
    runtime_contracts = {
        "python": (
            f"test_codeforge_feature_{token}.py",
            f"test_codeforge_regression_{token}.py",
            "3.12",
            "pytest",
            ["python -m pytest -q"],
        ),
        "node": (
            f"codeforge_feature_{token}.test.js",
            f"codeforge_regression_{token}.test.js",
            "22",
            "node:test",
            ["node --test"],
        ),
        "java": (
            f"src/test/java/CodeForgeFeature_{token}.java",
            f"src/test/java/CodeForgeRegression_{token}.java",
            "21",
            "Maven/JDK test harness",
            ["mvn -o -B -ntp test"],
        ),
        "go": (
            f"codeforge_feature_{token}_test.go",
            f"codeforge_regression_{token}_test.go",
            "1.24",
            "go test",
            ["go test ./..."],
        ),
    }
    feature_path, regression_path, version, framework, commands = runtime_contracts[
        language
    ]
    return {
        "schema_version": "codeforge.task.v1",
        "task_id": task_id,
        "repository": repository_identity(root),
        "runtime": {
            "language": language,
            "project_root": ".",
            "version": version,
            "framework": framework,
            "dependencies": [],
        },
        "task": {
            "title": "Correct subtraction results",
            "summary": "Make the calculator return correct subtraction results.",
            "difficulty": "Easy",
            "requirements": ["Implement subtraction for integer inputs."],
            "acceptance_criteria": ["subtract(5, 3) returns 2."],
            "evidence": [implementation_file],
        },
        "implementation": {
            "patch_file": "reference.patch",
            "affected_files": [implementation_file],
        },
        "tests": {
            "feature_files": [feature_path],
            "regression_files": [regression_path],
            "feature_code": feature_code.replace("{token}", token),
            "regression_code": regression_code.replace("{token}", token),
            "commands": commands,
        },
        "reference_patch": patch,
    }


@unittest.skipUnless(
    DOCKER_E2E_ENABLED and shutil.which("docker"),
    "Set CODEFORGE_DOCKER_E2E=1 and install Docker to run full container validation.",
)
class DockerTaskValidationTests(unittest.TestCase):
    def test_missing_callable_feature_passes_red_green_preflight_and_full_validation(self):
        project = {
            "calculator.py": (
                "def add(left, right):\n"
                "    return left + right\n"
            ),
            "test_calculator.py": (
                "from calculator import add\n\n"
                "def test_existing_addition():\n"
                "    assert add(1, 2) == 3\n"
            ),
        }
        feature = (
            "import unittest\nimport calculator\n\n"
            "class FeatureTests(unittest.TestCase):\n"
            "    def test_multiply(self):\n"
            "        multiply = getattr(calculator, 'multiply', None)\n"
            "        self.assertTrue(callable(multiply), 'multiply must exist')\n"
            "        self.assertEqual(multiply(3, 4), 12)\n"
        )
        regression = (
            "import unittest\nimport calculator\n\n"
            "class RegressionTests(unittest.TestCase):\n"
            "    def test_add(self):\n"
            "        self.assertEqual(calculator.add(1, 2), 3)\n"
        )
        patch = (
            "diff --git a/calculator.py b/calculator.py\n"
            "--- a/calculator.py\n"
            "+++ b/calculator.py\n"
            "@@ -1,2 +1,5 @@\n"
            " def add(left, right):\n"
            "     return left + right\n"
            "+\n"
            "+def multiply(left, right):\n"
            "+    return left * right\n"
        )

        with tempfile.TemporaryDirectory(
            dir=str(UPLOAD_DIR),
            prefix="missing_callable_preflight_",
        ) as temporary:
            root = Path(temporary)
            _write_project(root, project)
            self.assertNotIn(
                "def multiply",
                (root / "calculator.py").read_text(encoding="utf-8"),
            )
            task_package = _package(
                root,
                "python",
                "calculator.py",
                feature,
                regression,
                patch,
            )

            preflight = preflight_generated_task_package(root, task_package)
            self.assertEqual(preflight["status"], "passed")
            self.assertEqual(preflight["feature_before"]["status"], "failed")
            self.assertEqual(preflight["regression_before"]["status"], "passed")
            self.assertEqual(preflight["feature_after"]["status"], "passed")
            self.assertEqual(preflight["regression_after"]["status"], "passed")

            report = validate_task_package(root, task_package)

        self.assertEqual(report["status"], "passed", report)
        self.assertTrue(all(check["passed"] for check in report["checks"]))

    def test_preflight_rejects_feature_already_implemented(self):
        feature = (
            "import unittest\nimport calculator\n\n"
            "class FeatureTests(unittest.TestCase):\n"
            "    def test_multiply(self):\n"
            "        multiply = getattr(calculator, 'multiply', None)\n"
            "        self.assertTrue(callable(multiply))\n"
            "        self.assertEqual(multiply(3, 4), 12)\n"
        )
        regression = (
            "import unittest\nimport calculator\n\n"
            "class RegressionTests(unittest.TestCase):\n"
            "    def test_add(self):\n"
            "        self.assertEqual(calculator.add(1, 2), 3)\n"
        )
        patch = (
            "diff --git a/calculator.py b/calculator.py\n"
            "--- a/calculator.py\n"
            "+++ b/calculator.py\n"
            "@@ -1,5 +1,5 @@\n"
            " def add(left, right):\n"
            "-    return left + right\n"
            "+    return left + right + 0\n"
            " \n"
            " def multiply(left, right):\n"
            "     return left * right\n"
        )

        with tempfile.TemporaryDirectory(
            dir=str(UPLOAD_DIR),
            prefix="existing_callable_preflight_",
        ) as temporary:
            root = Path(temporary)
            _write_project(
                root,
                {
                    "calculator.py": (
                        "def add(left, right):\n"
                        "    return left + right\n\n"
                        "def multiply(left, right):\n"
                        "    return left * right\n"
                    ),
                },
            )
            package = _package(
                root,
                "python",
                "calculator.py",
                feature,
                regression,
                patch,
            )
            with self.assertRaisesRegex(
                OpenRouterResponseError,
                "already passes on the starting repository",
            ):
                preflight_generated_task_package(root, package)

    def test_preflight_rejects_missing_test_import_and_wrong_reference_signature(self):
        regression = (
            "import unittest\nimport calculator\n\n"
            "class RegressionTests(unittest.TestCase):\n"
            "    def test_add(self):\n"
            "        self.assertEqual(calculator.add(1, 2), 3)\n"
        )
        missing_import_feature = (
            "import unittest\nfrom calculator import multiply\n\n"
            "class FeatureTests(unittest.TestCase):\n"
            "    def test_multiply(self):\n"
            "        self.assertEqual(multiply(3, 4), 12)\n"
        )
        valid_patch = (
            "diff --git a/calculator.py b/calculator.py\n"
            "--- a/calculator.py\n"
            "+++ b/calculator.py\n"
            "@@ -1,2 +1,5 @@\n"
            " def add(left, right):\n"
            "     return left + right\n"
            "+\n"
            "+def multiply(left, right):\n"
            "+    return left * right\n"
        )
        wrong_signature_patch = valid_patch.replace(
            "+def multiply(left, right):\n+    return left * right",
            "+def multiply(value):\n+    return value * value",
        )

        with tempfile.TemporaryDirectory(
            dir=str(UPLOAD_DIR),
            prefix="invalid_test_preflight_",
        ) as temporary:
            root = Path(temporary)
            _write_project(root, {"calculator.py": "def add(left, right):\n    return left + right\n"})
            invalid_import_package = _package(
                root,
                "python",
                "calculator.py",
                missing_import_feature,
                regression,
                valid_patch,
            )
            with self.assertRaisesRegex(
                OpenRouterResponseError,
                "did not fail exclusively through an assertion",
            ):
                preflight_generated_task_package(root, invalid_import_package)

            wrong_signature_feature = (
                "import unittest\nimport calculator\n\n"
                "class FeatureTests(unittest.TestCase):\n"
                "    def test_multiply(self):\n"
                "        multiply = getattr(calculator, 'multiply', None)\n"
                "        self.assertTrue(callable(multiply))\n"
                "        self.assertEqual(multiply(3, 4), 12)\n"
            )
            wrong_signature_package = _package(
                root,
                "python",
                "calculator.py",
                wrong_signature_feature,
                regression,
                wrong_signature_patch,
            )
            with self.assertRaisesRegex(
                OpenRouterResponseError,
                "Reference feature tests did not pass",
            ):
                preflight_generated_task_package(root, wrong_signature_package)

    def test_supported_packages_pass_the_complete_red_green_workflow(self):
        selected_runtimes = {
            language.strip()
            for language in os.getenv(
                "CODEFORGE_DOCKER_E2E_RUNTIMES",
                "python,node,java,go",
            ).split(",")
            if language.strip()
        }
        self.assertTrue(selected_runtimes)
        self.assertLessEqual(
            selected_runtimes,
            {"python", "node", "java", "go"},
        )
        projects = (
            {
                "language": "python",
                "implementation_file": "calculator.py",
                "files": {
                    "calculator.py": (
                        "def add(left, right):\n"
                        "    return left + right\n\n"
                        "def subtract(left, right):\n"
                        "    return 0\n"
                    ),
                    "test_calculator.py": (
                        "from calculator import add\n\n"
                        "def test_existing_addition():\n"
                        "    assert add(1, 2) == 3\n"
                    ),
                },
                "feature": (
                    "from calculator import subtract\n\n"
                    "def test_subtraction_feature():\n"
                    "    assert subtract(5, 3) == 2\n"
                ),
                "regression": (
                    "from calculator import add\n\n"
                    "def test_existing_addition_regression():\n"
                    "    assert add(1, 2) == 3\n"
                ),
                "patch": (
                    "diff --git a/calculator.py b/calculator.py\n"
                    "--- a/calculator.py\n"
                    "+++ b/calculator.py\n"
                    "@@ -1,5 +1,5 @@\n"
                    " def add(left, right):\n"
                    "     return left + right\n"
                    " \n"
                    " def subtract(left, right):\n"
                    "-    return 0\n"
                    "+    return left - right\n"
                ),
            },
            {
                "language": "node",
                "implementation_file": "calculator.js",
                "files": {
                    "package.json": '{"type":"module"}\n',
                    "calculator.js": (
                        "export function add(left, right) {\n"
                        "  return left + right;\n"
                        "}\n"
                        "\n"
                        "export function subtract(left, right) {\n"
                        "  return 0;\n"
                        "}\n"
                    ),
                    "calculator.test.js": (
                        'import { test } from "node:test";\n'
                        'import assert from "node:assert/strict";\n'
                        'import { add } from "./calculator.js";\n\n'
                        'test("existing addition remains correct", () => {\n'
                        "  assert.equal(add(1, 2), 3);\n"
                        "});\n"
                    ),
                },
                "feature": (
                    'import { test } from "node:test";\n'
                    'import assert from "node:assert/strict";\n'
                    'import { subtract } from "./calculator.js";\n\n'
                    'test("subtraction feature works", () => {\n'
                    "  assert.equal(subtract(5, 3), 2);\n"
                    "});\n"
                ),
                "regression": (
                    'import { test } from "node:test";\n'
                    'import assert from "node:assert/strict";\n'
                    'import { add } from "./calculator.js";\n\n'
                    'test("existing addition remains correct", () => {\n'
                    "  assert.equal(add(1, 2), 3);\n"
                    "});\n"
                ),
                "patch": (
                    "diff --git a/calculator.js b/calculator.js\n"
                    "--- a/calculator.js\n"
                    "+++ b/calculator.js\n"
                    "@@ -1,7 +1,7 @@\n"
                    " export function add(left, right) {\n"
                    "   return left + right;\n"
                    " }\n"
                    " \n"
                    " export function subtract(left, right) {\n"
                    "-  return 0;\n"
                    "+  return left - right;\n"
                    " }\n"
                ),
            },
            {
                "language": "java",
                "implementation_file": "src/main/java/Calculator.java",
                "files": {
                    "pom.xml": (
                        "<project xmlns=\"http://maven.apache.org/POM/4.0.0\">\n"
                        "  <modelVersion>4.0.0</modelVersion>\n"
                        "  <groupId>example</groupId><artifactId>calculator</artifactId>\n"
                        "  <version>1.0</version>\n"
                        "  <properties><maven.compiler.source>21</maven.compiler.source>"
                        "<maven.compiler.target>21</maven.compiler.target></properties>\n"
                        "</project>\n"
                    ),
                    "src/main/java/Calculator.java": (
                        "public class Calculator {\n"
                        "    public static int add(int left, int right) {\n"
                        "        return left + right;\n"
                        "    }\n\n"
                        "    public static int subtract(int left, int right) {\n"
                        "        return 0;\n"
                        "    }\n"
                        "}\n"
                    ),
                },
                "feature": (
                    "public class CodeForgeFeature_{token} {\n"
                    "    public static void main(String[] args) {\n"
                    "        if (Calculator.subtract(5, 3) != 2) {\n"
                    "            throw new AssertionError(\"subtract should return 2\");\n"
                    "        }\n"
                    "    }\n"
                    "}\n"
                ),
                "regression": (
                    "public class CodeForgeRegression_{token} {\n"
                    "    public static void main(String[] args) {\n"
                    "        if (Calculator.add(1, 2) != 3) {\n"
                    "            throw new AssertionError(\"add should return 3\");\n"
                    "        }\n"
                    "    }\n"
                    "}\n"
                ),
                "patch": (
                    "diff --git a/src/main/java/Calculator.java b/src/main/java/Calculator.java\n"
                    "--- a/src/main/java/Calculator.java\n"
                    "+++ b/src/main/java/Calculator.java\n"
                    "@@ -6,3 +6,3 @@\n"
                    "     public static int subtract(int left, int right) {\n"
                    "-        return 0;\n"
                    "+        return left - right;\n"
                    "     }\n"
                ),
            },
            {
                "language": "go",
                "implementation_file": "calculator.go",
                "files": {
                    "go.mod": "module example.com/calculator\n\ngo 1.24\n",
                    "calculator.go": (
                        "package calculator\n\n"
                        "func Add(left, right int) int { return left + right }\n\n"
                        "func Subtract(left, right int) int { return 0 }\n"
                    ),
                },
                "feature": (
                    "package calculator\n\n"
                    "import \"testing\"\n\n"
                    "func TestCodeforgeFeature_{token}(t *testing.T) {\n"
                    "    if got := Subtract(5, 3); got != 2 {\n"
                    "        t.Fatalf(\"Subtract(5, 3) = %d, want 2\", got)\n"
                    "    }\n"
                    "}\n"
                ),
                "regression": (
                    "package calculator\n\n"
                    "import \"testing\"\n\n"
                    "func TestCodeforgeRegression_{token}(t *testing.T) {\n"
                    "    if got := Add(1, 2); got != 3 {\n"
                    "        t.Fatalf(\"Add(1, 2) = %d, want 3\", got)\n"
                    "    }\n"
                    "}\n"
                ),
                "patch": (
                    "diff --git a/calculator.go b/calculator.go\n"
                    "--- a/calculator.go\n"
                    "+++ b/calculator.go\n"
                    "@@ -5,1 +5,1 @@\n"
                    "-func Subtract(left, right int) int { return 0 }\n"
                    "+func Subtract(left, right int) int { return left - right }\n"
                ),
            },
        )

        for project in projects:
            if project["language"] not in selected_runtimes:
                continue
            with self.subTest(language=project["language"]):
                with tempfile.TemporaryDirectory(
                    dir=str(UPLOAD_DIR),
                    prefix="docker_validation_",
                ) as temporary_directory:
                    root = Path(temporary_directory)
                    _write_project(root, project["files"])
                    task_package = _package(
                        root,
                        project["language"],
                        project["implementation_file"],
                        project["feature"],
                        project["regression"],
                        project["patch"],
                    )

                    preflight = preflight_generated_task_package(root, task_package)
                    self.assertEqual(preflight["status"], "passed")
                    self.assertEqual(preflight["feature_before"]["status"], "failed")
                    self.assertEqual(preflight["regression_before"]["status"], "passed")
                    self.assertEqual(preflight["feature_after"]["status"], "passed")
                    self.assertEqual(preflight["regression_after"]["status"], "passed")

                    report = validate_task_package(
                        root,
                        task_package,
                        include_mutation_evidence=False,
                    )

                self.assertEqual(report["status"], "passed", report)
                self.assertEqual(report["score"], 100)
                self.assertTrue(all(check["passed"] for check in report["checks"]))


if __name__ == "__main__":
    unittest.main()
