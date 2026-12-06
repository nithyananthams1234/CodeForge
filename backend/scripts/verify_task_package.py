import argparse
import hashlib
import json
import sys
from pathlib import Path, PurePosixPath

from jsonschema import Draft202012Validator
from jsonschema.exceptions import SchemaError, ValidationError


REQUIRED_FILES = (
    "task-package.json",
    "reference.patch",
    "challenge_specification.md",
    "validation/validation_report.json",
    "environment/runtime.json",
    "environment/source_manifest.json",
    "environment/codeforge.task.v1.schema.json",
)


def _read_json(path: Path):
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as error:
        raise ValueError(f"Unable to read JSON file {path.name}: {error}") from error


def _safe_file(root: Path, relative_path: str):
    if not isinstance(relative_path, str) or not relative_path:
        raise ValueError("A package manifest contains an empty file path.")
    path = PurePosixPath(relative_path)
    if (
        path.is_absolute()
        or ".." in path.parts
        or "\\" in relative_path
        or ":" in relative_path
        or "\x00" in relative_path
    ):
        raise ValueError(f"Unsafe package path: {relative_path}")
    target = root.joinpath(*path.parts)
    if (
        not target.is_file()
        or target.is_symlink()
        or any(parent.is_symlink() for parent in target.parents if parent != root.parent)
    ):
        raise ValueError(f"Package file is missing or unsafe: {relative_path}")
    return target


def _safe_directory(root: Path, relative_path: str):
    if relative_path == ".":
        return root
    if not isinstance(relative_path, str) or not relative_path:
        raise ValueError("The package manifest contains an invalid project root.")
    path = PurePosixPath(relative_path)
    if (
        path.is_absolute()
        or ".." in path.parts
        or "\\" in relative_path
        or ":" in relative_path
        or "\x00" in relative_path
    ):
        raise ValueError("The package manifest contains an unsafe project root.")
    target = root.joinpath(*path.parts)
    if not target.is_dir() or target.is_symlink() or any(
        parent.is_symlink() for parent in target.parents if parent != root.parent
    ):
        raise ValueError("The task project root is missing or unsafe.")
    return target


def _sha256(path: Path):
    digest = hashlib.sha256()
    with path.open("rb") as source:
        for chunk in iter(lambda: source.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _verify_hash_map(root: Path, prefix: str, expected_hashes: dict):
    if not isinstance(expected_hashes, dict):
        raise ValueError("The source manifest file-hash map is invalid.")
    for relative_path, expected_digest in expected_hashes.items():
        packaged_file = _safe_file(root, f"{prefix}/{relative_path}")
        if _sha256(packaged_file) != expected_digest:
            raise ValueError(f"File hash mismatch: {prefix}/{relative_path}")


def verify_task_package(package_root: Path):
    package_root = Path(package_root).resolve()
    if not package_root.is_dir():
        raise ValueError("The extracted task package directory does not exist.")

    for relative_path in REQUIRED_FILES:
        _safe_file(package_root, relative_path)

    manifest = _read_json(package_root / "task-package.json")
    if not isinstance(manifest, dict):
        raise ValueError("The task package manifest must be a JSON object.")
    schema = _read_json(
        package_root / "environment" / "codeforge.task.v1.schema.json"
    )
    if not isinstance(schema, dict):
        raise ValueError("The included task package schema must be a JSON object.")
    Draft202012Validator.check_schema(schema)
    Draft202012Validator(schema).validate(manifest)

    validation = manifest.get("validation")
    if not isinstance(validation, dict):
        raise ValueError("Validation metadata is missing from the task package.")
    report_path = validation.get("report_file")
    report = _read_json(_safe_file(package_root, report_path))
    if not isinstance(report, dict):
        raise ValueError("Validation evidence must be a JSON object.")
    if (
        report.get("status") != "passed"
        or report.get("task_id") != manifest.get("task_id")
    ):
        raise ValueError("Validation evidence does not approve this task package.")

    runtime = _read_json(package_root / "environment" / "runtime.json")
    if not isinstance(runtime, dict):
        raise ValueError("Runtime metadata must be a JSON object.")
    if runtime.get("runtime") != manifest.get("runtime"):
        raise ValueError("Runtime manifest does not match task-package.json.")
    source_manifest = _read_json(
        package_root / "environment" / "source_manifest.json"
    )
    repository = manifest.get("repository", {})
    if not isinstance(source_manifest, dict) or not isinstance(repository, dict):
        raise ValueError("Repository identity metadata is invalid.")
    if (
        source_manifest.get("source_version") != repository.get("version")
        or source_manifest.get("source_snapshot_sha256")
        != repository.get("snapshot_sha256")
    ):
        raise ValueError("Source manifest does not identify this starting snapshot.")

    omitted_files = source_manifest.get("omitted_files")
    if not isinstance(omitted_files, list):
        raise ValueError("The source manifest omission list is invalid.")
    omitted_paths = set()
    starter_root = package_root / "starting_repository"
    for item in omitted_files:
        if not isinstance(item, dict):
            raise ValueError("A source manifest omission entry is invalid.")
        relative_path = item.get("path")
        category = item.get("category")
        if (
            not isinstance(relative_path, str)
            or not isinstance(category, str)
            or not relative_path
        ):
            raise ValueError("A source manifest omission entry is incomplete.")
        relative = PurePosixPath(relative_path)
        if (
            relative.is_absolute()
            or ".." in relative.parts
            or "\\" in relative_path
            or ":" in relative_path
            or "\x00" in relative_path
        ):
            raise ValueError(f"Unsafe omitted source path: {relative_path}")
        if starter_root.joinpath(*relative.parts).exists():
            raise ValueError(f"Omitted source path is still packaged: {relative_path}")
        omitted_paths.add(relative_path)
    redacted_paths = source_manifest.get("redacted_paths")
    if not isinstance(redacted_paths, list) or any(
        not isinstance(path, str) for path in redacted_paths
    ):
        raise ValueError("The source manifest redacted-path list is invalid.")
    if (
        source_manifest.get("sanitized_export") != bool(omitted_files)
        or not set(redacted_paths).issubset(omitted_paths)
    ):
        raise ValueError("The source manifest omission summary is inconsistent.")

    source_hashes = source_manifest.get("packaged_file_sha256")
    _verify_hash_map(package_root, "starting_repository", source_hashes)
    actual_source_files = {
        path.relative_to(package_root / "starting_repository").as_posix()
        for path in (package_root / "starting_repository").rglob("*")
        if path.is_file()
    }
    if any(
        path.is_symlink()
        for path in (package_root / "starting_repository").rglob("*")
    ):
        raise ValueError("The starter repository contains an unexpected symbolic link.")
    if actual_source_files != set(source_hashes):
        raise ValueError("Source manifest does not cover the complete starter repository.")

    dependency_hashes = runtime.get("dependency_manifest_sha256")
    if not isinstance(dependency_hashes, list):
        raise ValueError("Runtime dependency-manifest hashes are invalid.")
    for item in dependency_hashes:
        if not isinstance(item, dict):
            raise ValueError("Runtime dependency-manifest hash entry is invalid.")
        path = _safe_file(
            package_root / "starting_repository",
            item.get("path"),
        )
        if _sha256(path) != item.get("sha256"):
            raise ValueError(f"Dependency manifest hash mismatch: {item.get('path')}")

    tests = manifest.get("tests", {})
    project_path = _safe_directory(
        package_root / "starting_repository",
        repository.get("project_root", "."),
    )

    if not isinstance(tests, dict):
        raise ValueError("The task test contract is invalid.")
    artifacts = tests.get("artifacts", {})
    if not isinstance(artifacts, dict):
        raise ValueError("Canonical test artifact declarations are invalid.")
    for suite, key in (("feature", "feature_files"), ("regression", "regression_files")):
        declared_files = tests.get(key, [])
        artifact_files = artifacts.get(suite, [])
        if len(declared_files) != 1 or len(artifact_files) != 1:
            raise ValueError(f"The {suite} test artifact declaration is invalid.")
        canonical = _safe_file(package_root, artifact_files[0])
        runnable = _safe_file(project_path, declared_files[0])
        if canonical.read_bytes() != runnable.read_bytes():
            raise ValueError(f"Canonical and runnable {suite} tests differ.")

    implementation = manifest.get("implementation")
    if not isinstance(implementation, dict):
        raise ValueError("Implementation metadata is invalid.")
    _safe_file(package_root, implementation.get("reference_patch"))
    return {
        "task_id": manifest["task_id"],
        "task_title": manifest["task"]["title"],
        "starting_version": repository["version"],
        "verified_source_files": len(source_hashes),
        "status": "verified",
    }


def main():
    parser = argparse.ArgumentParser(
        description="Verify the integrity and interface of an extracted CodeForge task package."
    )
    parser.add_argument(
        "package_directory",
        nargs="?",
        default=".",
        help="Directory containing task-package.json (default: current directory).",
    )
    arguments = parser.parse_args()
    try:
        result = verify_task_package(Path(arguments.package_directory))
    except (
        OSError,
        ValueError,
        json.JSONDecodeError,
        SchemaError,
        ValidationError,
    ) as error:
        print(f"Package verification failed: {error}", file=sys.stderr)
        return 1
    print(
        "Package verification passed: "
        f"{result['task_title']} ({result['verified_source_files']} starter files)."
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
