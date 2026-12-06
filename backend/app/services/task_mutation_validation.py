import subprocess
from pathlib import Path, PurePosixPath

from app.services.mutation_engine import apply_mutation, find_mutation_candidates
from app.services.node_mutation_engine import find_js_mutations
from app.services.unified_test_runner import run_unified_tests


MAX_TASK_MUTANTS = 10


def _candidate_mutations(project_root: Path, language: str, changed_files):
    changed = {
        PurePosixPath(path.replace("\\", "/")).as_posix()
        for path in changed_files
    }
    if language == "python":
        candidates = find_mutation_candidates(project_root)
    elif language == "node":
        candidates = find_js_mutations(project_root)
    else:
        return []
    return [
        candidate
        for candidate in candidates
        if PurePosixPath(candidate["file"].replace("\\", "/")).as_posix() in changed
    ][:MAX_TASK_MUTANTS]


def _apply_candidate(source: str, candidate: dict, language: str):
    if language == "python":
        return apply_mutation(source, candidate)
    position = candidate["position"]
    original = candidate["original"]
    return (
        source[:position]
        + candidate["replacement"]
        + source[position + len(original):]
    )


def run_optional_feature_mutation_tests(
    project_root: Path,
    task_package: dict,
    changed_files,
):
    project_root = Path(project_root).resolve()
    language = task_package["runtime"]["language"]
    if language not in {"python", "node"}:
        return {
            "status": "not_applicable",
            "reason": f"Optional mutation evidence is not implemented for {language}.",
            "total_mutants": 0,
            "killed": 0,
            "survived": 0,
            "untested": 0,
            "mutation_score": None,
            "results": [],
        }

    candidates = _candidate_mutations(project_root, language, changed_files)
    if not candidates:
        return {
            "status": "no_mutants",
            "reason": "No supported operators were found in reference-patch files.",
            "total_mutants": 0,
            "killed": 0,
            "survived": 0,
            "untested": 0,
            "mutation_score": None,
            "results": [],
        }

    results = []
    killed = 0
    survived = 0
    untested = 0
    for index, candidate in enumerate(candidates, start=1):
        relative_path = PurePosixPath(candidate["file"].replace("\\", "/"))
        candidate_path = project_root / Path(*relative_path.parts)
        target = candidate_path.resolve()
        if (
            not target.is_relative_to(project_root)
            or not target.is_file()
            or candidate_path.is_symlink()
        ):
            untested += 1
            results.append(
                {
                    "mutant_id": index,
                    "file": relative_path.as_posix(),
                    "status": "untested",
                    "reason": "Mutation target is missing or unsafe.",
                }
            )
            continue

        original_source = None
        restoration_error = None
        try:
            original_source = target.read_text(encoding="utf-8")
            target.write_text(
                _apply_candidate(original_source, candidate, language),
                encoding="utf-8",
            )
            result = run_unified_tests(
                project_root,
                task_package["tests"]["feature_files"],
            )
        except (
            OSError,
            RuntimeError,
            ValueError,
            IndexError,
            UnicodeError,
            subprocess.SubprocessError,
        ) as error:
            result = {
                "status": "error",
                "message": str(error),
                "test_results": {},
            }
        finally:
            if original_source is not None:
                try:
                    target.write_text(original_source, encoding="utf-8")
                except OSError as error:
                    restoration_error = error

        if restoration_error:
            result = {
                "status": "error",
                "message": f"Unable to restore the mutation target: {restoration_error}",
                "test_results": {},
            }

        counts = result.get("test_results", {})
        if (
            result.get("status") == "failed"
            and counts.get("failed", 0) > 0
            and counts.get("errors", 0) == 0
        ):
            status = "killed"
            killed += 1
        elif result.get("status") == "passed":
            status = "survived"
            survived += 1
        else:
            status = "untested"
            untested += 1

        results.append(
            {
                "mutant_id": index,
                "file": relative_path.as_posix(),
                "line": candidate["line"],
                "original_operator": candidate["original"],
                "mutated_operator": candidate["replacement"],
                "status": status,
                "test_results": counts,
                "message": result.get("message"),
            }
        )

    scored_mutants = killed + survived
    return {
        "status": "completed" if untested == 0 else "partially_completed",
        "total_mutants": len(results),
        "killed": killed,
        "survived": survived,
        "untested": untested,
        "mutation_score": (
            round(killed / scored_mutants * 100, 2)
            if scored_mutants
            else None
        ),
        "results": results,
    }
