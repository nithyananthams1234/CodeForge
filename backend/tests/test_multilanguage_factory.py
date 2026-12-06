import json
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from app.services.native_test_runner import (
    RUNNER_CONFIG,
    _docker_base,
    _parse_results,
    _prepare,
)
from app.services.native_test_runner import UPLOAD_DIR as NATIVE_UPLOAD_DIR
from app.services.task_factory import generate_task_package


def fake_client(response):
    message = SimpleNamespace(content=json.dumps(response))
    choice = SimpleNamespace(message=message)
    completion = SimpleNamespace(choices=[choice])
    completions = SimpleNamespace(create=lambda **_: completion)
    return SimpleNamespace(chat=SimpleNamespace(completions=completions))


class MultilanguageFactoryTests(unittest.TestCase):
    def test_native_test_and_setup_containers_are_nonroot_and_isolated(self):
        with tempfile.TemporaryDirectory(dir=str(NATIVE_UPLOAD_DIR)) as temporary:
            root = Path(temporary)
            test_command = _docker_base(root, "native-image", "none")
            setup_command = _docker_base(
                root,
                "native-image",
                "bridge",
                setup=True,
            )

        self.assertIn("--read-only", test_command)
        self.assertIn("--user=65534:65534", test_command)
        self.assertIn("--network=none", test_command)
        self.assertIn("--memory=1g", test_command)
        self.assertIn("--cpus=1", test_command)
        self.assertIn("--pids-limit=128", test_command)
        self.assertIn("--storage-opt=size=2g", test_command)
        self.assertIn("--read-only", setup_command)
        self.assertIn("--user=65534:65534", setup_command)
        self.assertIn("--network=bridge", setup_command)
        self.assertTrue(
            any("target=/workspace,readonly" in item for item in setup_command)
        )
        self.assertTrue(
            any("target=/workspace/.codeforge-cache" in item for item in setup_command)
        )
        self.assertTrue(any("target=/workspace/target" in item for item in setup_command))

    def test_go_runner_keeps_executable_build_files_out_of_noexec_tmpfs(self):
        configuration = RUNNER_CONFIG["go"]

        self.assertIn(".codeforge-cache/go/tmp", configuration["prepare"])
        self.assertIn(
            "GOTMPDIR=/workspace/.codeforge-cache/go/tmp",
            configuration["env"],
        )
        self.assertNotIn("GOTMPDIR=/tmp", configuration["env"])

    def test_native_dependency_setup_does_not_change_source_permissions(self):
        with tempfile.TemporaryDirectory(dir=str(NATIVE_UPLOAD_DIR)) as temporary:
            root = Path(temporary)
            (root / "pom.xml").write_text("<project/>", encoding="utf-8")
            result = SimpleNamespace(returncode=0, stdout="", stderr="")

            with patch(
                "app.services.native_test_runner.run_bounded",
                return_value=result,
            ) as docker_run:
                _prepare(root, "java", RUNNER_CONFIG["java"])

        command = docker_run.call_args.args[0]
        self.assertIn("--read-only", command)
        self.assertIn("--user=65534:65534", command)
        self.assertTrue(
            any("target=/workspace,readonly" in item for item in command)
        )
        self.assertFalse(any("find /workspace" in item for item in command))

    def test_java_and_go_packages_use_native_test_contracts(self):
        projects = {
            "java": {
                "files": {
                    "pom.xml": "<project/>",
                    "src/main/java/Example.java": "class Example {}\n",
                },
                "feature_path": "src/test/java/CodeForgeFeature_{token}.java",
                "regression_path": "src/test/java/CodeForgeRegression_{token}.java",
                "version": "21",
            },
            "go": {
                "files": {
                    "go.mod": "module example\n",
                    "example.go": "package example\n",
                },
                "feature_path": "codeforge_feature_{token}_test.go",
                "regression_path": "codeforge_regression_{token}_test.go",
                "version": "1.24",
            },
        }

        for language, spec in projects.items():
            with tempfile.TemporaryDirectory() as temporary_directory:
                root = Path(temporary_directory)
                for filename, contents in spec["files"].items():
                    target = root / filename
                    target.parent.mkdir(parents=True, exist_ok=True)
                    target.write_text(contents, encoding="utf-8")
                source_file = next(
                    name for name in spec["files"] if name.endswith((".java", ".go"))
                )
                source_line = spec["files"][source_file].rstrip("\n")
                response = {
                    "title": "Add feature",
                    "summary": "Add one feature.",
                    "requirements": ["Implement the behavior."],
                    "acceptance_criteria": ["The behavior is observable."],
                    "affected_files": [source_file],
                    "reference_patch": (
                        f"diff --git a/{source_file} b/{source_file}\n"
                        f"--- a/{source_file}\n"
                        f"+++ b/{source_file}\n"
                        "@@ -1 +1,2 @@\n"
                        f" {source_line}\n"
                        "+// Feature implementation.\n"
                    ),
                    "feature_test_code": "feature test source",
                    "regression_test_code": "regression test source",
                }
                with (
                    patch(
                        "app.services.task_factory.client",
                        fake_client(response),
                    ),
                    patch(
                        "app.services.task_validation.preflight_generated_task_package",
                    ),
                ):
                    package = generate_task_package(
                        root,
                        {"title": "Add feature", "evidence": [source_file]},
                    )

                token = package["task_id"].replace("-", "")[:10]
                self.assertEqual(package["runtime"]["language"], language)
                self.assertEqual(package["runtime"]["version"], spec["version"])
                self.assertEqual(
                    package["tests"]["feature_files"],
                    [spec["feature_path"].format(token=token)],
                )
                self.assertEqual(
                    package["tests"]["regression_files"],
                    [spec["regression_path"].format(token=token)],
                )

    def test_go_assertion_failures_differ_from_compile_errors(self):
        assertion_result = SimpleNamespace(
            returncode=1,
            stdout="--- FAIL: TestCodeforgeFeature_abcd (0.00s)\n",
            stderr="",
        )
        compile_result = SimpleNamespace(
            returncode=1,
            stdout="# example\nexample_test.go: undefined: NewFeature\nFAIL\texample [build failed]\n",
            stderr="",
        )

        assertion = _parse_results("go", assertion_result)
        compile_error = _parse_results("go", compile_result)
        self.assertEqual(assertion["test_results"]["failed"], 1)
        self.assertEqual(assertion["test_results"]["errors"], 0)
        self.assertEqual(compile_error["test_results"]["errors"], 1)

    def test_java_assertion_failures_report_as_assertions(self):
        result = SimpleNamespace(
            returncode=1,
            stdout="[INFO] BUILD SUCCESS\n",
            stderr="Exception in thread \"main\" java.lang.AssertionError: missing behavior\n",
        )

        parsed = _parse_results("java", result)
        self.assertEqual(parsed["test_results"]["failed"], 1)
        self.assertEqual(parsed["test_results"]["errors"], 0)

    def test_go_packages_without_test_files_are_not_reported_as_errors(self):
        result = SimpleNamespace(
            returncode=0,
            stdout="?   \texample.com/calc\t[no test files]\n",
            stderr="",
        )

        parsed = _parse_results("go", result)
        self.assertEqual(parsed["status"], "passed")
        self.assertEqual(parsed["test_results"]["errors"], 0)


if __name__ == "__main__":
    unittest.main()
