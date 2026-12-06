
import re
import shutil
import tempfile
from pathlib import Path

from app.services.node_test_runner import run_node_tests


UPLOAD_DIR = (
    Path(__file__).resolve().parents[2] / "uploads"
).resolve()

MAX_MUTANTS = 20

MUTATIONS = {
    "===": "!==",
    "!==": "===",
    "==": "!=",
    "!=": "==",
    ">=": "<",
    "<=": ">",
    ">": "<=",
    "<": ">=",
    "+": "-",
    "-": "+",
    "*": "/",
    "/": "*",
}

IGNORED_DIRS = {
    "node_modules",
    ".git",
    "dist",
    "build",
    "coverage",
    "tests",
    "test",
}


def find_js_mutations(repository_path: Path):
    candidates = []

    for file_path in repository_path.rglob("*.js"):
        relative_path = file_path.relative_to(repository_path)

        if any(part in IGNORED_DIRS for part in relative_path.parts):
            continue

        if (
            ".test." in file_path.name
            or ".spec." in file_path.name
        ):
            continue

        try:
            source = file_path.read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError):
            continue

        pattern = re.compile(
            r"===|!==|==|!=|>=|<=|[+\-*/<>]"
        )

        for match in pattern.finditer(source):
            original = match.group()

            candidates.append({
                "file": str(relative_path),
                "line": source.count("\n", 0, match.start()) + 1,
                "column": match.start() - source.rfind(
                    "\n", 0, match.start()
                ) - 1,
                "original": original,
                "replacement": MUTATIONS[original],
                "position": match.start()
            })

            if len(candidates) >= MAX_MUTANTS:
                return candidates

    return candidates


def run_node_mutation_testing(repository_path: Path):
    repository_path = Path(repository_path).resolve()

    try:
        repository_path.relative_to(UPLOAD_DIR)
    except ValueError:
        raise ValueError("Invalid repository path.")

    if not repository_path.is_dir():
        raise ValueError("Repository directory does not exist.")

    candidates = find_js_mutations(repository_path)

    if not candidates:
        return {
            "success": False,
            "status": "no_mutations",
            "message": "No supported JavaScript operators were found.",
            "mutation_score": 0,
            "total_mutants": 0,
            "killed": 0,
            "survived": 0,
            "untested": 0,
            "results": []
        }

    # Run original tests first.
    baseline = run_node_tests(repository_path)

    if baseline.get("status") != "passed":
        return {
            "success": False,
            "status": "baseline_failed",
            "message": (
                "Original Node.js tests must pass "
                "before mutation testing."
            ),
            "baseline": baseline,
            "mutation_score": 0,
            "total_mutants": 0,
            "killed": 0,
            "survived": 0,
            "untested": 0,
            "results": []
        }

    results = []
    killed = 0
    survived = 0
    untested = 0

    for index, mutation in enumerate(candidates, start=1):
        try:
            with tempfile.TemporaryDirectory(
                dir=str(UPLOAD_DIR),
                prefix="node_mutation_"
            ) as temporary_directory:

                workspace = Path(temporary_directory) / "repository"

                shutil.copytree(
    repository_path,
    workspace,
    ignore=shutil.ignore_patterns(
        "node_modules",
        ".git",
        "dist",
        "build",
        "coverage"
    )
)

                target_file = workspace / mutation["file"]

                source = target_file.read_text(encoding="utf-8")

                position = mutation["position"]
                original = mutation["original"]

                mutated_source = (
                    source[:position]
                    + mutation["replacement"]
                    + source[position + len(original):]
                )

                target_file.write_text(
                    mutated_source,
                    encoding="utf-8"
                )

                # Execute tests against the mutated repository.
                test_result = run_node_tests(workspace)

                test_status = test_result.get("status")

                if test_status == "failed":
                    status = "killed"
                    killed += 1

                elif test_status == "passed":
                    status = "survived"
                    survived += 1

                else:
                    status = "untested"
                    untested += 1

                results.append({
                    "mutant_id": index,
                    "file": mutation["file"],
                    "line": mutation["line"],
                    "original_operator": original,
                    "mutated_operator": mutation["replacement"],
                    "status": status,

                    # Additional debugging information
                    "test_runner_status": test_status,
                    "test_runner_message": test_result.get("message"),
                    "exit_code": test_result.get("exit_code"),
                    "stdout": test_result.get("stdout"),
                    "stderr": test_result.get("stderr")
                })

        except Exception as error:
            untested += 1

            results.append({
                "mutant_id": index,
                "file": mutation["file"],
                "line": mutation["line"],
                "original_operator": mutation["original"],
                "mutated_operator": mutation["replacement"],
                "status": "error",
                "message": str(error)
            })

    total_mutants = len(results)
    denominator = killed + survived

    mutation_score = (
        round((killed / denominator) * 100, 2)
        if denominator > 0
        else 0
    )

    return {
        "success": untested == 0,
        "status": "completed" if untested == 0 else "partially_completed",
        "baseline": "passed",
        "total_mutants": total_mutants,
        "killed": killed,
        "survived": survived,
        "untested": untested,
        "mutation_score": mutation_score,
        "results": results
    }
