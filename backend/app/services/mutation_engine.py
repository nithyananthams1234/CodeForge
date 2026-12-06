
import io
import shutil
import tempfile
import tokenize
from pathlib import Path

from app.services.test_runner import run_repository_tests


UPLOAD_DIR = (
    Path(__file__).resolve().parents[2] / "uploads"
).resolve()

MAX_MUTANTS = 20

# Each operator is replaced with an alternative operator.
MUTATION_MAP = {
    "+": "-",
    "-": "+",
    "*": "/",
    "/": "*",
    "==": "!=",
    "!=": "==",
    ">": "<=",
    "<": ">=",
    ">=": "<",
    "<=": ">"
}

IGNORED_DIRS = {
    ".git",
    "node_modules",
    "venv",
    ".venv",
    "__pycache__",
    "dist",
    "build",
    "tests",
    "test"
}


def find_mutation_candidates(repository_path: Path):
    """Find replaceable operators in Python source files."""

    candidates = []

    for file_path in repository_path.rglob("*.py"):

        relative_path = file_path.relative_to(repository_path)

        if any(part in IGNORED_DIRS for part in relative_path.parts):
            continue

        if (
            file_path.name.startswith("test_")
            or ".test." in file_path.name
            or ".spec." in file_path.name
        ):
            continue

        try:
            source = file_path.read_text(encoding="utf-8")
            tokens = tokenize.generate_tokens(
                io.StringIO(source).readline
            )

            for token in tokens:
                if (
                    token.type == tokenize.OP
                    and token.string in MUTATION_MAP
                ):
                    candidates.append({
                        "file": str(relative_path),
                        "line": token.start[0],
                        "column": token.start[1],
                        "original": token.string,
                        "replacement": MUTATION_MAP[token.string]
                    })

        except (SyntaxError, tokenize.TokenError, UnicodeDecodeError):
            continue

    return candidates[:MAX_MUTANTS]


def apply_mutation(source: str, mutation: dict):
    """Replace exactly one operator in the source code."""

    lines = source.splitlines(keepends=True)

    line_index = mutation["line"] - 1
    start_column = mutation["column"]

    line = lines[line_index]

    original = mutation["original"]
    replacement = mutation["replacement"]

    lines[line_index] = (
        line[:start_column]
        + replacement
        + line[start_column + len(original):]
    )

    return "".join(lines)


def run_mutation_testing(repository_path: Path):
    """
    Create isolated copies of the repository, introduce
    one mutation at a time, and execute tests in Docker.
    """

    repository_path = Path(repository_path).resolve()

    try:
        repository_path.relative_to(UPLOAD_DIR)
    except ValueError:
        raise ValueError("Invalid repository path.")

    if not repository_path.is_dir():
        raise ValueError("Repository directory does not exist.")

    candidates = find_mutation_candidates(repository_path)

    if not candidates:
        return {
            "success": False,
            "status": "no_mutations",
            "message": "No supported Python operators were found.",
            "mutation_score": 0,
            "total_mutants": 0,
            "killed": 0,
            "survived": 0,
            "results": []
        }

    # First verify that the original tests pass.
    baseline = run_repository_tests(repository_path)

    if baseline["status"] != "passed":
        return {
            "success": False,
            "status": "baseline_failed",
            "message": "Original repository tests must pass before mutation testing.",
            "baseline": baseline,
            "mutation_score": 0,
            "total_mutants": 0,
            "killed": 0,
            "survived": 0,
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
                prefix="mutation_"
            ) as temporary_directory:

                workspace = Path(temporary_directory) / "repository"

                shutil.copytree(
                    repository_path,
                    workspace,
                    ignore=shutil.ignore_patterns(*IGNORED_DIRS)
                )

                target_file = workspace / mutation["file"]

                source = target_file.read_text(encoding="utf-8")

                mutated_source = apply_mutation(source, mutation)

                target_file.write_text(
                    mutated_source,
                    encoding="utf-8"
                )

                test_result = run_repository_tests(workspace)

                if test_result["status"] == "failed":
                    status = "killed"
                    killed += 1

                elif test_result["status"] == "passed":
                    status = "survived"
                    survived += 1

                else:
                    status = "untested"
                    untested += 1

                results.append({
                    "mutant_id": index,
                    "file": mutation["file"],
                    "line": mutation["line"],
                    "original_operator": mutation["original"],
                    "mutated_operator": mutation["replacement"],
                    "status": status,
                    "test_results": test_result.get(
                        "test_results", {}
                    )
                })

        except Exception as error:
            untested += 1

            results.append({
                "mutant_id": index,
                "file": mutation["file"],
                "line": mutation["line"],
                "status": "error",
                "message": str(error)
            })

    total_mutants = len(results)
    score_denominator = killed + survived

    mutation_score = (
        round((killed / score_denominator) * 100, 2)
        if score_denominator > 0
        else 0
    )

    return {
        "success": True,
        "status": "completed",
        "baseline": "passed",
        "total_mutants": total_mutants,
        "killed": killed,
        "survived": survived,
        "untested": untested,
        "mutation_score": mutation_score,
        "results": results
    }
