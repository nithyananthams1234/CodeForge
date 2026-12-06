
from pathlib import Path

from app.services.language_support import (
    detect_project_language,
    find_project_root,
)
from app.services.native_test_runner import run_native_tests
from app.services.test_runner import run_repository_tests
from app.services.node_test_runner import run_node_tests
from app.services.output_limits import limit_output


RUNTIME_INFO = {
    "python": {"name": "Python", "version": "3.12"},
    "node": {"name": "Node.js", "version": "22"},
    "java": {"name": "Java", "version": "21"},
    "go": {"name": "Go", "version": "1.24"},
}


def _normalize_runner_result(result, language):
    normalized = dict(result)
    test_results = result.get("test_results")
    if not isinstance(test_results, dict):
        test_results = {}

    counts = {
        key: test_results.get(key, 0)
        for key in ("passed", "failed", "errors", "skipped")
    }
    known_total = sum(
        counts[key]
        for key in ("passed", "failed", "skipped")
        if isinstance(counts[key], int) and not isinstance(counts[key], bool)
    )
    total = test_results.get("total")
    if total is None:
        total = known_total if known_total > 0 or result.get("status") == "no_tests" else None
    counts["total"] = total
    counts["counts_available"] = total is not None
    normalized["test_results"] = {**test_results, **counts}
    normalized["runtime"] = RUNTIME_INFO.get(
        language,
        {"name": language or "unknown", "version": None},
    )
    normalized.setdefault("command", None)
    normalized.setdefault("duration_seconds", None)
    normalized.setdefault("exit_code", None)
    normalized.setdefault("stdout", "")
    normalized.setdefault("stderr", "")
    normalized["failure_explanation"] = (
        None
        if result.get("status") == "passed"
        else result.get("message")
        or result.get("stderr")
        or {
            "no_tests": "No supported test files were found.",
            "setup_failed": "Dependency setup failed before tests could run.",
            "timeout": "The test execution exceeded its time limit.",
            "unsupported": "No execution adapter is available for this runtime.",
            "error": "The test runner could not complete.",
            "failed": "The test command exited with a failure.",
        }.get(result.get("status"), "The test runner did not report a successful result.")
    )
    normalized["stdout"] = limit_output(normalized["stdout"])
    normalized["stderr"] = limit_output(normalized["stderr"])
    normalized["failure_explanation"] = limit_output(
        normalized["failure_explanation"]
    )
    dependency_info = normalized.get("dependency_info")
    if isinstance(dependency_info, dict):
        normalized["dependency_info"] = {
            key: limit_output(value) if key in {"setup_stdout", "setup_stderr"} else value
            for key, value in dependency_info.items()
        }
    return normalized


def run_unified_tests(repository_path: Path, test_files=None):

    project_root = find_project_root(repository_path)

    language = detect_project_language(project_root)

    if language == "python":
        result = run_repository_tests(project_root, test_files)

    elif language == "node":
        result = run_node_tests(project_root, test_files)

    elif language in {"java", "go"}:
        result = run_native_tests(project_root, language, test_files)

    else:
        return _normalize_runner_result({
            "success": False,
            "language": language,
            "status": "unsupported",
            "message": (
                f"Repository language '{language}' is recognized, but its "
                "isolated test runner is not installed yet."
            ),
            "test_results": {},
        }, language)

    result["language"] = language

    return _normalize_runner_result(result, language)
