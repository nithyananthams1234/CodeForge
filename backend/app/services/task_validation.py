import ast
import hashlib
import json
import re
import shutil
import subprocess
import tempfile
from datetime import datetime, timezone
from pathlib import Path, PurePosixPath
from uuid import UUID

from app.services.task_factory import RUNTIME_CONTRACTS, repository_identity
from app.services.openrouter_service import OpenRouterResponseError
from app.services.task_schema import validate_task_package as validate_task_schema
from app.services.unified_test_runner import run_unified_tests
from app.services.task_mutation_validation import run_optional_feature_mutation_tests


UPLOAD_DIR = Path(__file__).resolve().parents[2] / "uploads"
IGNORED_COPY_DIRS = {
    ".codeforge-cache",
    ".codeforge-dependencies",
    ".git",
    ".idea",
    ".next",
    ".pytest_cache",
    ".venv",
    ".vscode",
    "__pycache__",
    "build",
    "coverage",
    "dist",
    "node_modules",
    "venv",
}
TEST_IMPORT_ERRORS = (
    "cannot find module",
    "err_module_not_found",
    "importerror",
    "modulenotfounderror",
    "syntaxerror",
    "no module named",
    "cannot find package",
    "connection refused",
    "build failed",
    "compilation failed",
    "dependency restoration failed",
    "attributeerror",
    "nameerror",
    "referenceerror",
    "typeerror",
    "panic:",
)

NODE_BEHAVIOR_ASSERTION = re.compile(
    r"\bassert\s*\.\s*(?:strictEqual|equal|deepStrictEqual|deepEqual)\s*"
    r"\(\s*(?:await\s+)?[\w$.]+\s*\([^()\n]*\)\s*,\s*"
    r"(?:[-+]?\d+(?:\.\d+)?|true\b|false\b|null\b|undefined\b|"
    r"['\"`][^'\"`]*['\"`]|"
    r"\[[^\]\n]*\]|\{[^}\n]*\})",
    re.IGNORECASE | re.DOTALL,
)
JAVA_BEHAVIOR_ASSERTION = re.compile(
    r"\bif\s*\(\s*(?:[\w$.]+\s*\([^()]*\)\s*(?:==|!=)\s*"
    r"(?:[-+]?\d+(?:\.\d+)?|true\b|false\b|null\b|\"[^\"]*\"|'[^']*')|"
    r"(?:[-+]?\d+(?:\.\d+)?|true\b|false\b|null\b|\"[^\"]*\"|'[^']*')"
    r"\s*(?:==|!=)\s*[\w$.]+\s*\([^()]*\))\s*\)\s*\{?\s*"
    r"throw\s+new\s+AssertionError\b|"
    r"\bif\s*\(\s*!?(?:java\.util\.)?Objects\.equals\s*\(\s*"
    r"[\w$.]+\s*\([^()]*\)\s*,\s*"
    r"(?:[-+]?\d+(?:\.\d+)?|true\b|false\b|null\b|\"[^\"]*\"|'[^']*')"
    r"\s*\)\s*\)\s*\{?\s*throw\s+new\s+AssertionError\b",
    re.IGNORECASE | re.DOTALL,
)
GO_BEHAVIOR_ASSERTION = re.compile(
    r"\bif\s+\w+\s*:=\s*[\w$.]+\s*\([^()\n]*\)\s*;\s*"
    r"\w+\s*(?:==|!=)\s*"
    r"(?:[-+]?\d+(?:\.\d+)?|true\b|false\b|null\b|\"[^\"]*\")\s*\{"
    r"[^}]*\bt\.(?:Error|Fatal)f\s*\(",
    re.IGNORECASE | re.DOTALL,
)


def _validate_test_files(project_root: Path, task_package: dict):
    task_id = str(task_package.get("task_id", ""))
    token = task_id.replace("-", "")[:10]
    tests = task_package.get("tests")
    runtime = task_package.get("runtime")

    if not isinstance(tests, dict) or not isinstance(runtime, dict):
        raise ValueError("The task package is missing its runtime or test contract.")

    language = runtime.get("language")
    contract = RUNTIME_CONTRACTS.get(language)
    if contract is None:
        raise ValueError(f"No task validation contract exists for '{language}'.")
    feature_name = contract["feature_path"].format(token=token)
    regression_name = contract["regression_path"].format(token=token)

    if (
        tests.get("feature_files") != [feature_name]
        or tests.get("regression_files") != [regression_name]
    ):
        raise ValueError("Task test paths do not match the task-package interface.")

    feature_code = tests.get("feature_code")
    regression_code = tests.get("regression_code")
    if (
        not isinstance(feature_code, str)
        or not feature_code.strip()
        or not isinstance(regression_code, str)
        or not regression_code.strip()
    ):
        raise ValueError("The task package must include executable feature and regression tests.")

    return {
        feature_name: feature_code,
        regression_name: regression_code,
    }


class ReferencePatchFormatError(ValueError):
    pass


class ReferencePatchApplyError(ReferencePatchFormatError):
    pass


def _patch_paths(patch: str):
    if "new file mode 120000" in patch or "old mode 120000" in patch:
        raise ValueError("The reference patch must not create or modify symbolic links.")

    paths = []
    for line in patch.splitlines():
        if not line.startswith("diff --git "):
            continue
        parts = line[len("diff --git "):].split(" b/", 1)
        if len(parts) != 2 or not parts[0].startswith("a/"):
            raise ReferencePatchFormatError(
                "The reference patch contains an invalid `diff --git` file header."
            )
        paths.extend((parts[0][2:], parts[1]))

    if not paths:
        raise ReferencePatchFormatError(
            "The reference patch does not contain any `diff --git` file headers."
        )

    for path in paths:
        normalized = PurePosixPath(path)
        if (
            normalized.is_absolute()
            or ".." in normalized.parts
            or ".git" in normalized.parts
            or not path
        ):
            raise ValueError("The reference patch contains an unsafe file path.")
    return paths


_HUNK_HEADER = re.compile(
    r"^@@ -(\d+)(?:,(\d+))? \+(\d+)(?:,(\d+))? @@(?: .*)?$"
)


def _validate_patch_hunks(patch: str):
    lines = patch.splitlines()
    sections = []
    current = None
    for line_number, line in enumerate(lines, start=1):
        if line.startswith("diff --git "):
            if current is not None:
                sections.append(current)
            current = {"header_line": line_number, "lines": []}
        elif current is not None:
            current["lines"].append((line_number, line))
    if current is not None:
        sections.append(current)

    for section in sections:
        entries = section["lines"]
        hunks = [
            index
            for index, (_, line) in enumerate(entries)
            if line.startswith("@@")
        ]
        binary_patch = any(
            line == "GIT binary patch" or line.startswith("Binary files ")
            for _, line in entries
        )
        old_header = next(
            (index for index, (_, line) in enumerate(entries) if line.startswith("--- ")),
            None,
        )
        new_header = next(
            (index for index, (_, line) in enumerate(entries) if line.startswith("+++ ")),
            None,
        )

        if not hunks:
            if not binary_patch and (old_header is not None or new_header is not None):
                raise ReferencePatchFormatError(
                    "The reference patch file section at line "
                    f"{section['header_line']} has `---`/`+++` headers but no "
                    "unified `@@` hunk."
                )
            continue
        if (
            old_header is None
            or new_header is None
            or old_header >= new_header
            or new_header >= hunks[0]
        ):
            raise ReferencePatchFormatError(
                "The reference patch file section at line "
                f"{section['header_line']} must contain ordered `---`, `+++`, "
                "and `@@` headers."
            )

        for hunk_offset, hunk_index in enumerate(hunks):
            hunk_line_number, hunk_line = entries[hunk_index]
            match = _HUNK_HEADER.fullmatch(hunk_line)
            if match is None:
                raise ReferencePatchFormatError(
                    "The reference patch has an invalid unified hunk header at "
                    f"line {hunk_line_number}: {hunk_line!r}."
                )
            old_count = int(match.group(2) or 1)
            new_count = int(match.group(4) or 1)
            next_hunk = (
                hunks[hunk_offset + 1]
                if hunk_offset + 1 < len(hunks)
                else len(entries)
            )
            actual_old = 0
            actual_new = 0
            for line_number, body_line in entries[hunk_index + 1:next_hunk]:
                if body_line == r"\ No newline at end of file":
                    continue
                if body_line.startswith(" "):
                    actual_old += 1
                    actual_new += 1
                elif body_line.startswith("-"):
                    actual_old += 1
                elif body_line.startswith("+"):
                    actual_new += 1
                else:
                    raise ReferencePatchFormatError(
                        "The reference patch has invalid hunk content at line "
                        f"{line_number}: expected a space, `+`, `-`, or "
                        "`\\ No newline` marker."
                    )
            if actual_old != old_count or actual_new != new_count:
                raise ReferencePatchFormatError(
                    "The reference patch hunk at line "
                    f"{hunk_line_number} declares {old_count} old and "
                    f"{new_count} new lines but contains {actual_old} old and "
                    f"{actual_new} new lines."
                )


def _check_patch_application(project_root: Path, patch: str):
    checked = subprocess.run(
        ["git", "apply", "--check", "--whitespace=nowarn", "-"],
        input=patch.encode("utf-8"),
        capture_output=True,
        cwd=project_root,
        timeout=15,
        check=False,
    )
    if checked.returncode:
        details = (checked.stderr or checked.stdout).decode(
            "utf-8",
            errors="replace",
        ).strip()
        raise ReferencePatchApplyError(
            "git apply --check rejected the reference patch: "
            f"{details[:2000] or 'the patch could not be applied'}"
        )


def _verify_patch(project_root: Path, task_package: dict):
    patch = task_package.get("reference_patch")
    if not isinstance(patch, str) or not patch.strip():
        raise ValueError("The task package does not contain a reference patch.")

    tests = _validate_test_files(project_root, task_package)
    test_names = set(tests)
    paths = _patch_paths(patch)
    _validate_patch_hunks(patch)
    implementation = task_package.get("implementation")
    if isinstance(implementation, dict) and implementation.get("affected_files"):
        declared_files = set(implementation["affected_files"])
        patched_files = set(paths)
        if patched_files != declared_files:
            raise ValueError(
                "The affected_files list must exactly match the files changed by the reference patch."
            )
    for path in paths:
        if path in test_names:
            raise ValueError("The reference patch must not modify generated task tests.")
        target = (project_root / Path(*PurePosixPath(path).parts)).resolve()
        if not target.is_relative_to(project_root.resolve()):
            raise ValueError("The reference patch targets a path outside the repository.")
        if target.is_symlink():
            raise ValueError("The reference patch must not modify symbolic links.")
    _check_patch_application(project_root, patch)
    return patch, tests


def _copy_repository(source: Path, destination: Path):
    shutil.copytree(
        source,
        destination,
        ignore=shutil.ignore_patterns(*IGNORED_COPY_DIRS),
    )


def _install_tests(project_root: Path, test_files: dict):
    for filename, content in test_files.items():
        destination = project_root / filename
        if destination.exists():
            raise ValueError(
                f"Generated test path already exists in the working copy: {filename}"
            )
        destination.parent.mkdir(parents=True, exist_ok=True)
        destination.write_text(content, encoding="utf-8")


def _apply_patch(project_root: Path, patch: str):
    patch_bytes = patch.encode("utf-8")
    checked = subprocess.run(
        ["git", "apply", "--check", "--whitespace=nowarn", "-"],
        input=patch_bytes,
        capture_output=True,
        cwd=project_root,
        timeout=15,
        check=False,
    )
    if checked.returncode:
        details = (checked.stderr or checked.stdout).decode("utf-8", errors="replace").strip()
        raise ValueError(f"The reference patch does not apply cleanly: {details[:2000]}")

    applied = subprocess.run(
        ["git", "apply", "--whitespace=nowarn", "-"],
        input=patch_bytes,
        capture_output=True,
        cwd=project_root,
        timeout=15,
        check=False,
    )
    if applied.returncode:
        details = (applied.stderr or applied.stdout).decode("utf-8", errors="replace").strip()
        raise RuntimeError(f"Unable to apply the validated reference patch: {details[:2000]}")
    reversed_check = subprocess.run(
        ["git", "apply", "--reverse", "--check", "--whitespace=nowarn", "-"],
        input=patch_bytes,
        capture_output=True,
        cwd=project_root,
        timeout=15,
        check=False,
    )
    if reversed_check.returncode:
        details = (reversed_check.stderr or reversed_check.stdout).decode(
            "utf-8",
            errors="replace",
        ).strip()
        raise RuntimeError(
            f"The applied reference patch could not be verified: {details[:2000]}"
        )


def _run_tests(repository_path: Path, test_files=None):
    try:
        return run_unified_tests(repository_path, test_files)
    except (OSError, RuntimeError, ValueError) as error:
        message = str(error)
        status = (
            "runtime_unavailable"
            if "docker" in message.lower()
            else "infrastructure_error"
        )
        return {
            "success": False,
            "status": status,
            "message": message,
            "failure_explanation": message,
            "command": None,
            "exit_code": None,
            "duration_seconds": None,
            "test_results": {
                "total": None,
                "passed": 0,
                "failed": 0,
                "errors": 0,
                "skipped": 0,
                "counts_available": False,
            },
        }


def _validation_check(
    check_id,
    label,
    passed,
    expected,
    actual,
    explanation,
    evidence,
    duration_seconds=None,
    status=None,
):
    return {
        "id": check_id,
        "label": label,
        "passed": passed,
        "status": status or ("passed" if passed else "failed"),
        "expected": expected,
        "actual": actual,
        "explanation": explanation,
        "duration_seconds": duration_seconds,
        "evidence": evidence,
    }


def _has_assertion_failures(result: dict):
    if result.get("status") != "failed":
        return False
    counts = result.get("test_results", {})
    if counts.get("failed", 0) < 1 or counts.get("errors", 0) > 0:
        return False
    output = f"{result.get('stdout', '')}\n{result.get('stderr', '')}".lower()
    if any(marker in output for marker in TEST_IMPORT_ERRORS):
        return False

    language = result.get("language")
    if language == "python":
        return bool(
            re.search(r"(?m)^\s*e\s+assert\b", output)
            or "assertionerror:" in output
        )
    if language in {"node", "java"}:
        return "assertionerror" in output
    if language == "go":
        return bool(
            re.search(
                r"(?m)^.*_test\.go:\d+:\s*.*\b(?:expected|want|got)\b",
                output,
            )
        )
    return False


def _contains_runtime_call(node):
    helper_names = {
        "assert",
        "assertEqual",
        "assertNotEqual",
        "assertTrue",
        "assertFalse",
        "assertGreater",
        "assertLess",
        "assertAlmostEqual",
        "callable",
        "getattr",
    }
    return any(
        isinstance(item, ast.Call)
        and not (
            isinstance(item.func, ast.Name)
            and item.func.id in helper_names
        )
        and not (
            isinstance(item.func, ast.Attribute)
            and item.func.attr in helper_names
        )
        for item in ast.walk(node)
    )


def _contains_expected_value(node):
    return any(
        isinstance(item, (ast.Constant, ast.List, ast.Tuple, ast.Dict, ast.Set))
        for item in ast.walk(node)
    )


def _assigned_runtime_result_names(tree):
    def target_names(target):
        if isinstance(target, ast.Name):
            return {target.id}
        if isinstance(target, (ast.Tuple, ast.List)):
            return set().union(*(target_names(item) for item in target.elts))
        return set()

    names = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Assign):
            value = node.value
            targets = node.targets
        elif isinstance(node, ast.AnnAssign):
            value = node.value
            targets = [node.target]
        else:
            continue
        if value is None or not _contains_runtime_call(value):
            continue
        for target in targets:
            names.update(target_names(target))
    return names


def _contains_runtime_result(node, assigned_names):
    return _contains_runtime_call(node) or any(
        isinstance(item, ast.Name) and item.id in assigned_names
        for item in ast.walk(node)
    )


def _has_behavior_assertion(language: str, feature_code: str):
    if language == "python":
        try:
            tree = ast.parse(feature_code)
        except SyntaxError:
            return False

        assigned_names = _assigned_runtime_result_names(tree)
        for node in ast.walk(tree):
            if isinstance(node, ast.Assert):
                if (
                    isinstance(node.test, ast.Compare)
                    and _contains_runtime_result(node.test, assigned_names)
                    and _contains_expected_value(node.test)
                ):
                    return True
            if not isinstance(node, ast.Call) or not isinstance(node.func, ast.Attribute):
                continue
            if node.func.attr not in {
                "assertEqual",
                "assertNotEqual",
                "assertAlmostEqual",
                "assertGreater",
                "assertGreaterEqual",
                "assertLess",
                "assertLessEqual",
                "assertIn",
                "assertNotIn",
            }:
                continue
            if len(node.args) < 2:
                continue
            for actual_index, actual in enumerate(node.args):
                if not _contains_runtime_result(actual, assigned_names):
                    continue
                if any(
                    _contains_expected_value(expected)
                    for expected_index, expected in enumerate(node.args)
                    if expected_index != actual_index
                ):
                    return True
        return False
    if language == "node":
        return bool(NODE_BEHAVIOR_ASSERTION.search(feature_code))
    if language == "java":
        reflection_probe = re.sub(
            r"\b[\w$.]+\.get(?:Declared)?Method\s*\([^;]*?\)",
            "",
            feature_code,
        )
        return bool(JAVA_BEHAVIOR_ASSERTION.search(reflection_probe))
    if language == "go":
        return bool(GO_BEHAVIOR_ASSERTION.search(feature_code))
    return False


def _quality_error(message: str):
    raise OpenRouterResponseError(
        f"The generated task tests failed quality preflight: {message} "
        "Regenerate the task package.",
        "openrouter_task_package_tests_invalid",
    )


def _test_failure_cause(result: dict):
    output = f"{result.get('stdout', '')}\n{result.get('stderr', '')}".lower()
    if result.get("status") == "setup_failed" or "dependency restore" in output:
        return "dependency setup failed"
    if result.get("status") == "timeout":
        return "test execution timed out"
    if "syntaxerror" in output or "syntax error" in output:
        return "test syntax is invalid"
    if any(
        marker in output
        for marker in (
            "importerror",
            "modulenotfounderror",
            "no module named",
            "cannot find module",
            "cannot find package",
            "err_module_not_found",
        )
    ):
        return "a test import or module is missing"
    if any(
        marker in output
        for marker in (
            "typeerror",
            "wrong number of arguments",
            "too many arguments",
            "not enough arguments",
            "argument mismatch",
        )
    ):
        return "a function signature does not match the test call"
    if any(
        marker in output
        for marker in (
            "nameerror",
            "attributeerror",
            "undefined:",
            "no such method",
            "cannot find symbol",
            "build failed",
            "compilation failed",
        )
    ):
        return "a referenced symbol is missing or invalid"
    return "a test failed for a reason other than the expected feature assertion"


def _require_test_pass(result: dict, description: str):
    if result.get("status") in {"runtime_unavailable", "infrastructure_error"}:
        raise RuntimeError(
            "Docker test infrastructure is unavailable for generated-task "
            "quality preflight."
        )
    counts = result.get("test_results", {})
    if result.get("status") != "passed" or counts.get("passed", 0) < 1:
        _quality_error(
            f"{description} did not pass ({_test_failure_cause(result)})."
        )


def preflight_generated_task_package(repository_path: Path, task_package: dict):
    task_package = validate_task_schema(task_package)
    repository_path = Path(repository_path).resolve()
    try:
        repository_path.relative_to(UPLOAD_DIR.resolve())
    except ValueError as error:
        raise ValueError("Invalid uploaded repository path.") from error
    if not repository_path.is_dir():
        raise ValueError("Uploaded repository directory does not exist.")

    current_identity = repository_identity(repository_path)
    package_identity = task_package["repository"]
    if any(
        package_identity.get(field) != current_identity[field]
        for field in ("snapshot_sha256", "project_root", "language")
    ):
        _quality_error("the repository changed while the task package was generated.")

    language = task_package["runtime"]["language"]
    feature_code = task_package["tests"]["feature_code"]
    if language == "python":
        try:
            ast.parse(feature_code)
        except SyntaxError as error:
            location = (
                f" at line {error.lineno}, column {error.offset}"
                if error.lineno is not None
                else ""
            )
            detail = str(error.msg) if getattr(error, "msg", None) else str(error)
            _quality_error(
                f"the generated Python feature test has invalid syntax{location}: "
                f"{detail}"
            )
    if not _has_behavior_assertion(language, feature_code):
        _quality_error(
            "the feature test must assert an expected result from calling the "
            "requested behavior, not only check that a symbol exists."
        )

    project_root = repository_path / current_identity["project_root"]
    try:
        patch, generated_tests = _verify_patch(project_root, task_package)
    except ValueError as error:
        _quality_error(
            "the generated test paths or reference patch are invalid: "
            f"{error}"
        )
    feature_files = task_package["tests"]["feature_files"]
    regression_files = task_package["tests"]["regression_files"]

    with tempfile.TemporaryDirectory(
        dir=str(UPLOAD_DIR),
        prefix="task_package_preflight_",
    ) as temporary_directory:
        workspace_root = Path(temporary_directory)
        baseline_root = workspace_root / "starting"
        reference_root = workspace_root / "reference"
        _copy_repository(project_root, baseline_root)
        _install_tests(baseline_root, generated_tests)

        regression_before = _run_tests(baseline_root, regression_files)
        _require_test_pass(regression_before, "Generated regression tests")

        feature_before = _run_tests(baseline_root, feature_files)
        if not _has_assertion_failures(feature_before):
            if feature_before.get("status") in {
                "runtime_unavailable",
                "infrastructure_error",
            }:
                raise RuntimeError(
                    "Docker test infrastructure is unavailable for generated-task "
                    "quality preflight."
                )
            if feature_before.get("status") == "passed":
                _quality_error(
                    "the feature already passes on the starting repository, so it "
                    "does not describe missing behavior."
                )
            _quality_error(
                "the feature test did not fail exclusively through an assertion "
                f"on the starting repository ({_test_failure_cause(feature_before)})."
            )

        _copy_repository(project_root, reference_root)
        try:
            _apply_patch(reference_root, patch)
        except ValueError as error:
            _quality_error(
                f"the generated reference patch does not apply cleanly: {error}"
            )
        _install_tests(reference_root, generated_tests)

        feature_after = _run_tests(reference_root, feature_files)
        regression_after = _run_tests(reference_root, regression_files)
        _require_test_pass(feature_after, "Reference feature tests")
        _require_test_pass(regression_after, "Reference regression tests")

    return {
        "status": "passed",
        "feature_before": feature_before,
        "regression_before": regression_before,
        "feature_after": feature_after,
        "regression_after": regression_after,
    }


def _failure_reasons(result: dict):
    if result.get("status") not in {
        "failed",
        "error",
        "setup_failed",
        "timeout",
        "runtime_unavailable",
        "infrastructure_error",
    }:
        return []
    output = f"{result.get('stdout', '')}\n{result.get('stderr', '')}"
    reasons = []
    for raw_line in output.splitlines():
        line = raw_line.strip()
        lowered = line.lower()
        if not line:
            continue
        if (
            "assertionerror" in lowered
            or "assertion error" in lowered
            or lowered.startswith("e ")
            or lowered.startswith("not ok ")
            or "--- fail:" in lowered
            or "undefined:" in lowered
            or "cannot find module" in lowered
            or "no module named" in lowered
            or "dependency restore" in lowered
            or "build failed" in lowered
        ):
            if line not in reasons:
                reasons.append(line)
        if len(reasons) >= 12:
            break
    message = result.get("message") or result.get("stderr")
    if message and not reasons:
        reasons.append(str(message)[:500])
    return reasons


def _summary(result: dict, runtime=None):
    counts = result.get("test_results", {})
    return {
        "status": result.get("status", "unknown"),
        "runtime": result.get("runtime", runtime),
        "command": result.get("command"),
        "exit_code": result.get("exit_code"),
        "total": counts.get("total"),
        "passed": counts.get("passed", 0),
        "failed": counts.get("failed", 0),
        "errors": counts.get("errors", 0),
        "skipped": counts.get("skipped", 0),
        "counts_available": counts.get("counts_available", False),
        "message": result.get("message"),
        "failure_explanation": result.get("failure_explanation"),
        "duration_seconds": result.get("duration_seconds"),
        "dependency_info": result.get("dependency_info"),
        "failure_reasons": _failure_reasons(result),
        "stdout": (result.get("stdout") or "")[-6000:],
        "stderr": (result.get("stderr") or "")[-3000:],
    }


def validate_task_package(
    repository_path: Path,
    task_package: dict,
    include_mutation_evidence: bool = False,
):
    task_package = validate_task_schema(task_package)
    repository_path = Path(repository_path).resolve()
    try:
        repository_path.relative_to(UPLOAD_DIR.resolve())
    except ValueError as error:
        raise ValueError("Invalid uploaded repository path.") from error

    if not repository_path.is_dir():
        raise ValueError("Uploaded repository directory does not exist.")

    current_identity = repository_identity(repository_path)
    package_identity = task_package.get("repository", {})
    if any(
        package_identity.get(field) != current_identity[field]
        for field in ("snapshot_sha256", "project_root", "language")
    ):
        raise ValueError(
            "The uploaded repository has changed since this task was generated. "
            "Regenerate the task against the current starting version."
        )

    project_root = repository_path / current_identity["project_root"]
    patch, generated_tests = _verify_patch(project_root, task_package)
    feature_files = task_package["tests"]["feature_files"]
    regression_files = task_package["tests"]["regression_files"]

    with tempfile.TemporaryDirectory(
        dir=str(UPLOAD_DIR),
        prefix="task_validation_",
    ) as temporary_directory:
        workspace_root = Path(temporary_directory)
        baseline_root = workspace_root / "starting"
        reference_root = workspace_root / "reference"
        _copy_repository(project_root, baseline_root)
        _install_tests(baseline_root, generated_tests)

        baseline_suite = _run_tests(project_root)
        feature_before = _run_tests(baseline_root, feature_files)
        regression_before = _run_tests(baseline_root, regression_files)

        _copy_repository(project_root, reference_root)
        _apply_patch(reference_root, patch)
        _install_tests(reference_root, generated_tests)

        feature_after = _run_tests(reference_root, feature_files)
        regression_after = _run_tests(reference_root, regression_files)
        full_suite_after = _run_tests(reference_root)
        mutation_evidence = None
        if include_mutation_evidence:
            if feature_after.get("status") != "passed":
                mutation_evidence = {
                    "status": "not_run",
                    "reason": "The reference implementation did not pass feature tests.",
                    "total_mutants": 0,
                    "killed": 0,
                    "survived": 0,
                    "untested": 0,
                    "mutation_score": None,
                    "results": [],
                }
            else:
                try:
                    mutation_evidence = run_optional_feature_mutation_tests(
                        reference_root,
                        task_package,
                        _patch_paths(patch),
                    )
                except (OSError, RuntimeError, ValueError) as error:
                    mutation_evidence = {
                        "status": "error",
                        "message": str(error),
                        "total_mutants": 0,
                        "killed": 0,
                        "survived": 0,
                        "untested": 0,
                        "mutation_score": None,
                        "results": [],
                    }

    feature_is_counterfactual = _has_assertion_failures(feature_before)
    baseline_is_usable = baseline_suite.get("status") in {"passed", "no_tests"}
    regression_protected = (
        regression_before.get("status") == "passed"
        and regression_after.get("status") == "passed"
    )
    feature_implemented = feature_after.get("status") == "passed"
    full_suite_passes = full_suite_after.get("status") == "passed"

    runtime_info = task_package["runtime"]

    def summarize(result):
        return _summary(result, runtime_info)

    baseline_summary = summarize(baseline_suite)
    feature_before_summary = summarize(feature_before)
    regression_before_summary = summarize(regression_before)
    feature_after_summary = summarize(feature_after)
    regression_after_summary = summarize(regression_after)
    full_suite_summary = summarize(full_suite_after)

    checks = [
        _validation_check(
            "starting-suite-baseline",
            "Starting test suite passes or its absence is documented",
            baseline_is_usable,
            "passed or no_tests",
            baseline_summary["status"],
            (
                "No existing suite was discovered; generated regression tests "
                "provide limited compatibility evidence."
                if baseline_summary["status"] == "no_tests"
                else f"Starting suite status: {baseline_summary['status']}."
            ),
            {
                **baseline_summary,
                "coverage": (
                    "complete"
                    if baseline_summary["status"] == "passed"
                    else "limited"
                    if baseline_summary["status"] == "no_tests"
                    else "unusable"
                ),
            },
            baseline_summary["duration_seconds"],
            "warning" if baseline_summary["status"] == "no_tests" else None,
        ),
        _validation_check(
            "feature-detects-missing-behavior",
            "Feature tests fail on the untouched starting version",
            feature_is_counterfactual,
            "assertion failure without setup or compilation errors",
            {
                "status": feature_before_summary["status"],
                "failed": feature_before_summary["failed"],
                "errors": feature_before_summary["errors"],
            },
            (
                "Feature tests produced assertion failures on the starting version."
                if feature_is_counterfactual
                else "Feature tests did not produce only assertion failures on the starting version."
            ),
            feature_before_summary,
            feature_before_summary["duration_seconds"],
        ),
        _validation_check(
            "reference-satisfies-feature-tests",
            "Reference patch passes the feature tests",
            feature_implemented,
            "passed",
            feature_after_summary["status"],
            f"Reference feature-test status: {feature_after_summary['status']}.",
            feature_after_summary,
            feature_after_summary["duration_seconds"],
        ),
        _validation_check(
            "regression-tests-protect-existing-behavior",
            "Regression tests pass before and after the reference patch",
            regression_protected,
            "passed on starting and reference versions",
            {
                "starting_version": regression_before_summary["status"],
                "reference_version": regression_after_summary["status"],
            },
            (
                "Regression tests passed on both repository versions."
                if regression_protected
                else "Regression tests must pass on both repository versions."
            ),
            {
                "starting_version": regression_before_summary,
                "reference_version": regression_after_summary,
            },
            (
                regression_before_summary["duration_seconds"]
                + regression_after_summary["duration_seconds"]
                if isinstance(regression_before_summary["duration_seconds"], (int, float))
                and isinstance(regression_after_summary["duration_seconds"], (int, float))
                else None
            ),
        ),
        _validation_check(
            "repository-suite-remains-green",
            "The complete test suite passes with the reference patch",
            full_suite_passes,
            "passed",
            full_suite_summary["status"],
            f"Reference full-suite status: {full_suite_summary['status']}.",
            {
                "starting_version": baseline_summary,
                "reference_version": full_suite_summary,
            },
            full_suite_summary["duration_seconds"],
        ),
        _validation_check(
            "reference-patch-applies",
            "Reference implementation applies cleanly",
            True,
            "applied cleanly",
            "applied cleanly",
            "The patch was checked and applied to an isolated repository copy.",
            {"changed_files": list(dict.fromkeys(_patch_paths(patch)))},
        ),
    ]

    passed_checks = sum(1 for check in checks if check["passed"])
    status = "passed" if passed_checks == len(checks) and baseline_is_usable else "failed"
    warnings = []
    if baseline_suite.get("status") == "no_tests":
        warnings.append(
            "The starting repository has no discoverable test suite; "
            "the generated regression tests provide the compatibility checks."
        )
    if not baseline_is_usable:
        warnings.append(
            "The original repository test suite must pass before this task can be trusted."
        )

    package_digest = hashlib.sha256(
        json.dumps(
            task_package,
            sort_keys=True,
            separators=(",", ":"),
            ensure_ascii=False,
        ).encode("utf-8")
    ).hexdigest()
    validated_at = datetime.now(timezone.utc).isoformat()
    report = {
        "schema_version": "codeforge.validation.v1",
        "task_id": task_package["task_id"],
        "task_package_sha256": package_digest,
        "validated_at": validated_at,
        "status": status,
        "score": round(passed_checks / len(checks) * 100),
        "passed_checks": passed_checks,
        "total_checks": len(checks),
        "repository": current_identity,
        "runtime": runtime_info,
        "checks": checks,
        "execution_stages": {
            "starting_suite": baseline_summary,
            "feature_on_starting_version": feature_before_summary,
            "regression_on_starting_version": regression_before_summary,
            "feature_after_reference_patch": feature_after_summary,
            "regression_after_reference_patch": regression_after_summary,
            "complete_suite_after_reference_patch": full_suite_summary,
        },
        "suite_comparison": {
            "starting_status": baseline_suite.get("status", "unknown"),
            "reference_status": full_suite_after.get("status", "unknown"),
            "starting_failures": (
                baseline_suite.get("test_results", {}).get("failed", 0)
                + baseline_suite.get("test_results", {}).get("errors", 0)
            ),
            "reference_failures": (
                full_suite_after.get("test_results", {}).get("failed", 0)
                + full_suite_after.get("test_results", {}).get("errors", 0)
            ),
            "new_failures": max(
                0,
                (
                    full_suite_after.get("test_results", {}).get("failed", 0)
                    + full_suite_after.get("test_results", {}).get("errors", 0)
                )
                - (
                    baseline_suite.get("test_results", {}).get("failed", 0)
                    + baseline_suite.get("test_results", {}).get("errors", 0)
                ),
            ),
        },
        "environment": {
            "runtime": task_package.get("runtime", {}),
            "dependencies": (
                baseline_suite.get("dependency_info")
                or feature_before.get("dependency_info")
                or feature_after.get("dependency_info")
            ),
        },
        "warnings": warnings,
        "errors": [
            {
                "check_id": check["id"],
                "message": check["explanation"],
            }
            for check in checks
            if check["status"] == "failed"
        ],
        "generated_at": validated_at,
    }
    try:
        report["repository_id"] = str(UUID(repository_path.name))
    except ValueError:
        pass
    if mutation_evidence is not None:
        report["optional_mutation_evidence"] = mutation_evidence
    return report
