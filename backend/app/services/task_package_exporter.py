import hashlib
import json
import re
import shutil
import tempfile
import zipfile
from pathlib import Path
from pathlib import PurePosixPath
from uuid import UUID

from app.services.task_factory import (
    IGNORED_DIRS,
    repository_identity,
)
from app.services.task_schema import validate_task_package as validate_task_schema
from app.services.source_privacy import (
    matches_exclusion,
    normalize_excluded_paths,
    scan_file_secret_categories,
    scan_stream_secret_categories,
    sensitive_path_category,
)


EXPORT_DIR = Path(__file__).resolve().parents[2] / "exports"
EXPORT_DIR.mkdir(parents=True, exist_ok=True)


def _write_json(path: Path, value):
    path.write_text(
        json.dumps(value, indent=2, ensure_ascii=False) + "\n",
        encoding="utf-8",
    )


def _file_sha256(path: Path):
    digest = hashlib.sha256()
    with path.open("rb") as source:
        while True:
            chunk = source.read(1024 * 1024)
            if not chunk:
                break
            digest.update(chunk)
    return digest.hexdigest()


def _required_repository_paths(task_package, project_relative):
    root = PurePosixPath(project_relative)
    if str(root) == ".":
        root = PurePosixPath()

    required = set()
    for path in (
        *task_package["task"]["evidence"],
        *task_package["implementation"]["affected_files"],
        *task_package["tests"]["feature_files"],
        *task_package["tests"]["regression_files"],
    ):
        if not isinstance(path, str) or not path:
            raise ValueError("The task contains an invalid repository-relative path.")
        normalized = PurePosixPath(path.replace("\\", "/"))
        if (
            normalized.is_absolute()
            or ".." in normalized.parts
            or ":" in path
            or "\x00" in path
        ):
            raise ValueError("The task contains an unsafe repository-relative path.")
        required.add((root / normalized).as_posix())

    required_dependency_manifests = {
        "go.mod",
        "package.json",
        "pom.xml",
        "pyproject.toml",
        "requirements.txt",
        "requirements.lock",
        "package-lock.json",
        "npm-shrinkwrap.json",
        "yarn.lock",
        "pnpm-lock.yaml",
        "go.sum",
    }
    return required, required_dependency_manifests


def _validate_archive_contents(zip_path: Path):
    with zipfile.ZipFile(zip_path) as archive:
        for info in archive.infolist():
            path = PurePosixPath(info.filename)
            if (
                path.is_absolute()
                or ".." in path.parts
                or "\\" in info.filename
                or ":" in info.filename
                or "\x00" in info.filename
            ):
                raise ValueError("The generated archive contains an unsafe path.")
            if info.is_dir():
                continue
            if path.parts and path.parts[0] == "starting_repository":
                source_path = PurePosixPath(*path.parts[1:]).as_posix()
                if sensitive_path_category(source_path):
                    raise ValueError(
                        f"The export contains a credential-sensitive path: {source_path}."
                    )

            with archive.open(info) as member:
                categories = scan_stream_secret_categories(member)
            if categories:
                raise ValueError(
                    "The final task archive contains content matching a secret "
                    f"filter ({', '.join(sorted(categories))}): {info.filename}."
                )


def _java_test_class(test_file: str, source: str):
    class_name = PurePosixPath(test_file).stem
    package_match = re.search(
        r"(?m)^\s*package\s+([A-Za-z_][A-Za-z0-9_.]*)\s*;",
        source,
    )
    return (
        f"{package_match.group(1)}.{class_name}"
        if package_match
        else class_name
    )


def _task_test_instructions(task_package):
    tests = task_package["tests"]
    feature_file = tests["feature_files"][0]
    regression_file = tests["regression_files"][0]
    language = task_package["runtime"]["language"]

    if language == "python":
        return (
            f"python -m pytest -q {feature_file}",
            f"python -m pytest -q {regression_file}",
            "python -m pytest -q",
            "Install the project's declared Python dependencies and pytest first.",
        )
    if language == "node":
        return (
            f"node --test {feature_file}",
            f"node --test {regression_file}",
            "node --test",
            (
                "Use the package manager indicated by the repository lockfile "
                "(npm ci, corepack yarn install, or corepack pnpm install). "
                "Without a lockfile, use the project's documented install command."
            ),
        )
    if language == "go":
        token = task_package["task_id"].replace("-", "")[:10]
        return (
            f"go test ./... -run '^TestCodeforgeFeature_{token}$'",
            f"go test ./... -run '^TestCodeforgeRegression_{token}$'",
            "go test ./...",
            "Run go mod download if project modules have not been restored.",
        )
    if language == "java":
        feature_class = _java_test_class(feature_file, tests["feature_code"])
        regression_class = _java_test_class(
            regression_file,
            tests["regression_code"],
        )
        classpath_setup = (
            "mvn -B -ntp test-compile dependency:build-classpath "
            "-DincludeScope=test "
            "-Dmdep.outputFile=target/codeforge-test-classpath.txt"
        )
        setup = (
            "First compile the standalone generated test classes and resolve the "
            "test classpath:\n\n"
            f"```text\n{classpath_setup}\n```\n\n"
            "PowerShell: set `$classpath` to "
            '`"target/classes;target/test-classes;" + '
            '(Get-Content target/codeforge-test-classpath.txt -Raw).Trim()`; then run '
            "`java -cp $classpath <class-name>`.\n\n"
            "Bash: set `CLASSPATH=\"target/classes:target/test-classes:"
            "$(cat target/codeforge-test-classpath.txt)\"`; then run "
            "`java -cp \"$CLASSPATH\" <class-name>`."
        )
        return (
            (
                f"PowerShell: java -cp $classpath {feature_class}\n"
                f'Bash: java -cp "$CLASSPATH" {feature_class}'
            ),
            (
                f"PowerShell: java -cp $classpath {regression_class}\n"
                f'Bash: java -cp "$CLASSPATH" {regression_class}'
            ),
            "mvn -B -ntp test",
            setup,
        )
    raise ValueError(f"No standalone test instructions exist for '{language}'.")


def create_task_package_export(
    repository_path: Path,
    task_package: dict,
    validation_report: dict,
    export_excluded_paths=None,
):
    repository_path = Path(repository_path).resolve()
    task_package = validate_task_schema(task_package)
    if not repository_path.is_dir():
        raise ValueError("The starting repository is no longer available.")
    if validation_report.get("status") != "passed":
        raise ValueError("Only tasks with passing validation evidence can be exported.")
    if validation_report.get("task_id") != task_package.get("task_id"):
        raise ValueError("Validation evidence belongs to a different task.")
    try:
        task_id = str(UUID(task_package["task_id"]))
    except (KeyError, TypeError, ValueError) as error:
        raise ValueError("The task package has an invalid task ID.") from error

    identity = repository_identity(repository_path)
    package_identity = task_package.get("repository", {})
    if any(
        package_identity.get(field) != identity[field]
        for field in ("snapshot_sha256", "project_root", "language")
    ):
        raise ValueError("The repository changed after this task was validated.")

    project_relative = identity["project_root"]
    project_root = repository_path / project_relative
    exclusions = normalize_excluded_paths(export_excluded_paths)
    required_paths, required_dependency_manifests = _required_repository_paths(
        task_package,
        project_relative,
    )
    blocked_required_paths = sorted(
        path
        for path in required_paths
        if matches_exclusion(path, exclusions)
    )
    blocked_manifests = sorted(
        f"{project_relative}/{name}" if project_relative != "." else name
        for name in required_dependency_manifests
        if (project_root / name).is_file()
        and matches_exclusion(
            f"{project_relative}/{name}" if project_relative != "." else name,
            exclusions,
        )
    )
    if blocked_required_paths or blocked_manifests:
        blocked = sorted(set(blocked_required_paths + blocked_manifests))
        raise ValueError(
            "Export exclusions cannot omit files required by the task or runtime: "
            + ", ".join(blocked)
        )

    tests = task_package.get("tests", {})
    feature_files = tests.get("feature_files", [])
    regression_files = tests.get("regression_files", [])
    if (
        len(feature_files) != 1
        or len(regression_files) != 1
        or any(
            not isinstance(name, str)
            or not name
            or PurePosixPath(name).is_absolute()
            or ".." in PurePosixPath(name).parts
            or "\\" in name
            or ":" in name
            or "\x00" in name
            for name in [*feature_files, *regression_files]
        )
    ):
        raise ValueError("The package must include one feature test and one regression test.")
    if not tests.get("feature_code") or not tests.get("regression_code"):
        raise ValueError("The package is missing executable test source.")

    package_manifest = {
        "schema_version": "codeforge.task.v1",
        "interface_version": "codeforge.task.v1",
        "task_id": task_package["task_id"],
        "title": task_package["task"]["title"],
        "repository": {
            "version": identity["version"],
            "snapshot_sha256": identity["snapshot_sha256"],
            "project_root": project_relative,
            "language": identity["language"],
        },
        "runtime": task_package["runtime"],
        "task": task_package["task"],
        "implementation": {
            **task_package["implementation"],
            "reference_patch": "reference.patch",
        },
        "tests": {
            "feature_files": feature_files,
            "regression_files": regression_files,
            "artifacts": {
                "feature": [f"tests/feature/{PurePosixPath(feature_files[0]).name}"],
                "regression": [
                    f"tests/regression/{PurePosixPath(regression_files[0]).name}"
                ],
            },
            "commands": tests["commands"],
            "strategy": (
                "Feature tests must fail on the starting version and pass on the "
                "reference patch; regression tests must pass on both."
            ),
        },
        "validation": {
            "status": validation_report["status"],
            "score": validation_report["score"],
            "report_file": "validation/validation_report.json",
        },
    }
    package_manifest = validate_task_schema(package_manifest)

    export_id = task_id
    zip_path = EXPORT_DIR / f"codeforge_task_{export_id}.zip"

    with tempfile.TemporaryDirectory(
        dir=str(EXPORT_DIR),
        prefix=f"task_{export_id}_",
    ) as temporary_directory:
        package_root = Path(temporary_directory)
        starting_repository = package_root / "starting_repository"
        redacted_source_paths = []
        omitted_files = []

        def ignore_sensitive_files(directory, names):
            ignored = set()
            current_directory = Path(directory)
            for name in names:
                candidate = current_directory / name
                relative_path = candidate.relative_to(repository_path).as_posix()
                if name in IGNORED_DIRS:
                    ignored.add(name)
                    omitted_files.append(
                        {
                            "path": relative_path,
                            "category": "default_ignored_directory",
                        }
                    )
                    continue
                if matches_exclusion(relative_path, exclusions):
                    ignored.add(name)
                    omitted_files.append(
                        {"path": relative_path, "category": "user_exclusion"}
                    )
                    continue
                if candidate.is_symlink():
                    ignored.add(name)
                    omitted_files.append(
                        {"path": relative_path, "category": "symlink_omitted"}
                    )
                    continue
                path_category = sensitive_path_category(relative_path)
                if path_category:
                    ignored.add(name)
                    redacted_source_paths.append(relative_path)
                    omitted_files.append(
                        {"path": relative_path, "category": path_category}
                    )
                    continue
                if candidate.is_file():
                    try:
                        categories = scan_file_secret_categories(candidate)
                    except OSError:
                        categories = ["unreadable_file"]
                    if categories:
                        ignored.add(name)
                        redacted_source_paths.append(relative_path)
                        omitted_files.append(
                            {
                                "path": relative_path,
                                "category": categories[0],
                            }
                        )
            return ignored

        shutil.copytree(
            repository_path,
            starting_repository,
            ignore=ignore_sensitive_files,
        )
        task_project_root = starting_repository / project_relative
        feature_path = task_project_root / Path(*PurePosixPath(feature_files[0]).parts)
        regression_path = task_project_root / Path(*PurePosixPath(regression_files[0]).parts)
        feature_path.parent.mkdir(parents=True, exist_ok=True)
        regression_path.parent.mkdir(parents=True, exist_ok=True)
        feature_path.write_text(
            tests["feature_code"],
            encoding="utf-8",
        )
        regression_path.write_text(
            tests["regression_code"],
            encoding="utf-8",
        )

        feature_artifact = (
            package_root / "tests" / "feature" / PurePosixPath(feature_files[0]).name
        )
        regression_artifact = (
            package_root
            / "tests"
            / "regression"
            / PurePosixPath(regression_files[0]).name
        )
        feature_artifact.parent.mkdir(parents=True, exist_ok=True)
        regression_artifact.parent.mkdir(parents=True, exist_ok=True)
        feature_artifact.write_text(tests["feature_code"], encoding="utf-8")
        regression_artifact.write_text(tests["regression_code"], encoding="utf-8")

        validation_directory = package_root / "validation"
        environment_directory = package_root / "environment"
        validation_directory.mkdir()
        environment_directory.mkdir()
        _write_json(package_root / "task-package.json", package_manifest)
        _write_json(
            validation_directory / "validation_report.json",
            validation_report,
        )
        schema_path = Path(__file__).resolve().parents[1] / "schemas" / "codeforge.task.v1.schema.json"
        shutil.copy2(schema_path, environment_directory / schema_path.name)
        verifier_path = (
            Path(__file__).resolve().parents[2]
            / "scripts"
            / "verify_task_package.py"
        )
        verifier_destination = package_root / "tools" / verifier_path.name
        verifier_destination.parent.mkdir()
        shutil.copy2(verifier_path, verifier_destination)
        (package_root / "reference.patch").write_text(
            task_package["reference_patch"],
            encoding="utf-8",
        )
        (package_root / "challenge_specification.md").write_text(
            "# " + task_package["task"]["title"] + "\n\n"
            + task_package["task"]["summary"]
            + "\n\n## Requirements\n"
            + "\n".join(f"- {item}" for item in task_package["task"]["requirements"])
            + "\n\n## Acceptance criteria\n"
            + "\n".join(
                f"- {item}" for item in task_package["task"]["acceptance_criteria"]
            )
            + "\n",
            encoding="utf-8",
        )

        dependency_manifest_names = {
            "requirements.txt",
            "requirements.lock",
            "constraints.txt",
            "pyproject.toml",
            "package.json",
            "package-lock.json",
            "npm-shrinkwrap.json",
            "yarn.lock",
            "pnpm-lock.yaml",
            "pom.xml",
            "go.mod",
            "go.sum",
        }
        manifest_hashes = []
        for manifest_path in sorted(starting_repository.rglob("*")):
            if (
                manifest_path.is_file()
                and manifest_path.name in dependency_manifest_names
                and not manifest_path.is_symlink()
            ):
                manifest_hashes.append(
                    {
                        "path": manifest_path.relative_to(starting_repository).as_posix(),
                        "sha256": _file_sha256(manifest_path),
                    }
                )
        packaged_file_hashes = {
            path.relative_to(starting_repository).as_posix(): _file_sha256(path)
            for path in sorted(starting_repository.rglob("*"))
            if path.is_file() and not path.is_symlink()
        }
        _write_json(
            environment_directory / "runtime.json",
            {
                "runtime": task_package["runtime"],
                "dependency_manifest_sha256": manifest_hashes,
            },
        )
        _write_json(
            environment_directory / "source_manifest.json",
            {
                "source_version": identity["version"],
                "source_snapshot_sha256": identity["snapshot_sha256"],
                "sanitized_export": bool(omitted_files),
                "redacted_paths": sorted(set(redacted_source_paths)),
                "omitted_files": sorted(
                    omitted_files,
                    key=lambda item: (item["path"], item["category"]),
                ),
                "packaged_file_sha256": packaged_file_hashes,
            },
        )

        (
            feature_command,
            regression_command,
            suite_command,
            setup_instructions,
        ) = _task_test_instructions(task_package)
        project_location = (
            "starting_repository"
            if project_relative == "."
            else f"starting_repository/{project_relative}"
        )
        project_depth = (
            1
            if project_relative == "."
            else len(PurePosixPath(project_relative).parts) + 1
        )
        package_relative_patch = "../" * project_depth + "reference.patch"
        windows_patch_path = package_relative_patch.replace("/", "\\")
        windows_project_location = project_location.replace("/", "\\")

        readme = f"""# CodeForge task package

## Task

{task_package["task"]["title"]}

{task_package["task"]["summary"]}

## Starting version

`{identity["version"]}`

Snapshot SHA-256: `{identity["snapshot_sha256"]}`

## Requirements

Use the runtime version declared in `task-package.json`. From PowerShell, run
`Set-Location '{windows_project_location}'`; from a Bash-compatible shell, run
`cd '{project_location}'`. Install the project's declared dependencies first.

{setup_instructions}

## Run the feature tests

The feature test is expected to fail on the starting version before the task
is implemented.

```text
{feature_command}
```

## Run the regression tests

The regression test should pass both before and after the reference patch.

```text
{regression_command}
```

## Run the complete repository suite

```text
{suite_command}
```

## Apply the reference patch

Do not apply the evaluator patch while attempting the task. To reproduce the
reference implementation, run from the project directory:

```powershell
git apply --check {windows_patch_path}
git apply {windows_patch_path}
```

```sh
git apply --check {package_relative_patch}
git apply {package_relative_patch}
```

`validation/validation_report.json` records the feature red/green and regression
evidence. Canonical copies of the test files are in
`tests/feature/` and `tests/regression/`; runnable copies are also placed at the
paths declared in `task-package.json` inside `starting_repository/`.

`environment/runtime.json` records the runtime contract and dependency-manifest
hashes. `environment/source_manifest.json` lists packaged file hashes and any
source files omitted because they appeared to contain credentials or secrets.

## Verify the package

From the extracted task package directory, verify the schema, validation
approval, source snapshot, starter-file hashes, dependency hashes, and canonical
test copies. The verifier inspects the package without executing repository code
or generated tests. Install the CodeForge backend requirements first so the
JSON Schema validator is available.

```powershell
python tools/verify_task_package.py .
```

```sh
python tools/verify_task_package.py .
```

## Runtime compatibility

CodeForge's isolated runners support Python, Node.js, Java/Maven, and Go.
Dependency restoration is attempted from supported project manifests before
tests run. Unsupported or incomplete dependency configurations are reported as
setup failures rather than feature-test failures.

Generated by CodeForge's Evidence-Locked Feature Task strategy.
"""
        (package_root / "README.md").write_text(readme, encoding="utf-8")

        with zipfile.ZipFile(zip_path, "w", zipfile.ZIP_DEFLATED) as archive:
            for file_path in package_root.rglob("*"):
                if file_path.is_file():
                    archive.write(
                        file_path,
                        file_path.relative_to(package_root).as_posix(),
                    )

    try:
        _validate_archive_contents(zip_path)
    except (OSError, ValueError, zipfile.BadZipFile, EOFError):
        zip_path.unlink(missing_ok=True)
        raise

    return {
        "success": True,
        "filename": zip_path.name,
        "file_size_bytes": zip_path.stat().st_size,
        "task_id": export_id,
        "repository_version": identity["version"],
        "omitted_path_count": len(omitted_files),
    }
