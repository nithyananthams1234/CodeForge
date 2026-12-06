import json
import re
import shlex
import subprocess
import tempfile
import zipfile
from pathlib import Path
from urllib.parse import urlsplit
from uuid import UUID

try:
    import tomllib
except ModuleNotFoundError:
    import tomli as tomllib

from app.services.git_repository import COMMIT_PATTERN, normalize_git_repository_url
from app.services.source_privacy import scan_stream_secret_categories
from app.services.task_factory import repository_identity
from app.services.task_schema import validate_task_package


EXPORT_DIR = Path(__file__).resolve().parents[2] / "exports"
EXPORT_DIR.mkdir(parents=True, exist_ok=True)


def _git_output(repository_path: Path, *arguments: str):
    try:
        result = subprocess.run(
            ["git", "-C", str(repository_path), *arguments],
            capture_output=True,
            text=True,
            timeout=10,
            check=False,
        )
    except (OSError, subprocess.SubprocessError) as error:
        raise RuntimeError(
            f"Unable to verify the Git checkout: {type(error).__name__}."
        ) from error
    if result.returncode:
        detail = (result.stderr or result.stdout).strip()
        raise ValueError(f"Unable to verify the Git checkout: {detail[:1000]}")
    return result.stdout.strip()


def _repository_provenance(repository_path: Path):
    commit = _git_output(repository_path, "rev-parse", "HEAD")
    remote = _git_output(repository_path, "remote", "get-url", "origin")
    status = _git_output(repository_path, "status", "--porcelain")
    if not COMMIT_PATTERN.fullmatch(commit):
        raise ValueError("The Git baseline must be a full commit hash.")
    normalized_remote = normalize_git_repository_url(remote)
    if status:
        raise ValueError("The Git checkout has uncommitted changes.")
    return commit, normalized_remote


def _test_files(repository_path: Path):
    tests_root = repository_path / "tests"
    if not tests_root.is_dir():
        raise ValueError("The selected Git commit has no tests directory.")
    paths = sorted(
        path.relative_to(repository_path).as_posix()
        for path in tests_root.rglob("*.py")
        if path.is_file()
        and (path.name.startswith("test_") or path.name.endswith("_test.py"))
        and not any(part.startswith(".") for part in path.relative_to(repository_path).parts)
    )
    if not paths:
        raise ValueError("No existing Python regression test files were found.")
    return paths


def _task_slug(title: str):
    slug = re.sub(r"[^a-z0-9]+", "-", title.lower()).strip("-")
    return slug[:48].strip("-") or "feature-task"


def _toml_string(value: str):
    return json.dumps(value, ensure_ascii=True)


def _repository_license(repository_path: Path):
    pyproject_path = repository_path / "pyproject.toml"
    if not pyproject_path.is_file():
        return "NOASSERTION"
    try:
        pyproject = tomllib.loads(pyproject_path.read_text(encoding="utf-8"))
    except (OSError, tomllib.TOMLDecodeError) as error:
        raise ValueError("Unable to read repository license metadata.") from error

    project = pyproject.get("project")
    license_value = project.get("license") if isinstance(project, dict) else None
    if isinstance(license_value, str) and license_value.strip():
        return license_value.strip()
    if isinstance(license_value, dict):
        license_text = license_value.get("text")
        if isinstance(license_text, str) and license_text.strip():
            return license_text.strip()
    return "NOASSERTION"


def _task_toml(
    task_package: dict,
    base_commit: str,
    repository_url: str,
    task_id: str,
    license_expression: str,
):
    task = task_package["task"]
    slug = f"{_task_slug(task['title'])}-{task_id[:8]}"
    tags = ["codeforge", "feature-development"]
    return f"""schema_version = "1.4"

[task]
name = {_toml_string(f"codeforge/{slug}")}
version = "1.0.0"
authors = [{{ name = "CodeForge task factory" }}]
keywords = {json.dumps(tags)}

[metadata]
author_name = "CodeForge task factory"
difficulty = {_toml_string(task["difficulty"].lower())}
difficulty_explanation = {_toml_string(task["summary"])}
category = "programming"
tags = {json.dumps(tags)}
repository_url = {_toml_string(repository_url.removesuffix(".git"))}
base_commit = {_toml_string(base_commit)}
license = {_toml_string(license_expression)}

[verifier]
timeout_sec = 600.0
environment_mode = "separate"
network_mode = "no-network"
user = "harbor"

[agent]
timeout_sec = 3600.0
user = "harbor"

[environment]
build_timeout_sec = 1200.0
network_mode = "no-network"
cpus = 2
memory_mb = 4096
storage_mb = 10240
"""


def _dockerfile(repository_url: str, base_commit: str):
    quoted_repository_url = shlex.quote(repository_url)
    quoted_commit = shlex.quote(base_commit)
    return f"""FROM python:3.12-slim

ENV PIP_DISABLE_PIP_VERSION_CHECK=1 \\
    PYTHONDONTWRITEBYTECODE=1 \\
    PYTHONUNBUFFERED=1

RUN apt-get update \\
    && apt-get install -y --no-install-recommends bash git ca-certificates less passwd \\
    && rm -rf /var/lib/apt/lists/*

RUN groupadd --gid 10001 harbor \\
    && useradd --uid 10001 --gid 10001 --create-home harbor

WORKDIR /app
RUN git clone {quoted_repository_url} /app \\
    && git -C /app checkout --detach {quoted_commit} \\
    && python -m pip install --no-cache-dir pytest==8.4.1 \\
    && python -m pip install --no-cache-dir -e /app \\
    && chown -R harbor:harbor /app /home/harbor

USER harbor
"""


def _verifier_script(feature_path: str, regression_path: str):
    return f"""#!/bin/bash
set +e

mkdir -p /logs/verifier
feature_status=1
regression_status=1
suite_status=1

if cd /app; then
  python -m pytest -q /tests/feature_tests/{feature_path}
  feature_status=$?

  python -m pytest -q /tests/regression_tests/{regression_path}
  regression_status=$?

  python -m pytest -q /app/tests
  suite_status=$?
fi

if [ "$feature_status" -eq 0 ] && [ "$regression_status" -eq 0 ] && [ "$suite_status" -eq 0 ]; then
  printf '1\\n' > /logs/verifier/reward.txt
else
  printf '0\\n' > /logs/verifier/reward.txt
fi
"""


def _write_archive_file(archive: zipfile.ZipFile, filename: str, content: str, executable=False):
    info = zipfile.ZipInfo(filename)
    info.compress_type = zipfile.ZIP_DEFLATED
    info.external_attr = (0o755 if executable else 0o644) << 16
    archive.writestr(info, content.encode("utf-8"))


def create_harbor_task_export(
    repository_path: Path,
    task_package: dict,
    validation_report: dict,
):
    repository_path = Path(repository_path).resolve()
    task_package = validate_task_package(task_package)
    task_id = str(UUID(task_package["task_id"]))
    if validation_report.get("status") != "passed":
        raise ValueError("Only validated tasks can be exported for Harbor.")
    if validation_report.get("task_id") != task_id:
        raise ValueError("Validation evidence belongs to a different task.")
    if not repository_path.is_dir():
        raise ValueError("The starting repository is no longer available.")

    identity = repository_identity(repository_path)
    if (
        identity["language"] != "python"
        or identity["project_root"] != "."
        or task_package["runtime"]["language"] != "python"
    ):
        raise ValueError(
            "Harbor compatibility exports require a Python project rooted at the repository."
        )

    base_commit, repository_url = _repository_provenance(repository_path)
    if task_package["repository"]["version"] != f"git:{base_commit}":
        raise ValueError("The task was not generated from the current pinned Git commit.")
    if any(
        task_package["repository"].get(field) != identity[field]
        for field in ("snapshot_sha256", "project_root", "language")
    ):
        raise ValueError("The Git source changed after task validation.")

    feature_files = task_package["tests"]["feature_files"]
    regression_files = task_package["tests"]["regression_files"]
    if len(feature_files) != 1 or len(regression_files) != 1:
        raise ValueError("Harbor export requires one feature test and one regression test.")
    feature_name = Path(feature_files[0]).name
    regression_name = Path(regression_files[0]).name
    if (
        not re.fullmatch(r"test_codeforge_feature_[a-f0-9]{10}\.py", feature_name)
        or not re.fullmatch(
            r"test_codeforge_regression_[a-f0-9]{10}\.py",
            regression_name,
        )
    ):
        raise ValueError("Harbor export requires the validated Python test contract.")

    existing_tests = _test_files(repository_path)
    feature_code = task_package["tests"]["feature_code"]
    regression_code = task_package["tests"]["regression_code"]
    task = task_package["task"]
    instruction = (
        f"# {task['title']}\n\n"
        f"{task.get('problem_statement') or task['summary']}\n\n"
        "## Requirements\n\n"
        + "\n".join(f"- {item}" for item in task["requirements"])
        + "\n\n## Acceptance criteria\n\n"
        + "\n".join(f"- {item}" for item in task["acceptance_criteria"])
        + "\n\n"
        f"Implement this feature in the `{Path(urlsplit(repository_url).path).stem}` "
        "repository. Preserve current "
        "behavior and keep the existing test suite passing. Do not modify the "
        "benchmark tests or task metadata.\n"
    )
    solution = (
        "#!/bin/bash\n"
        "set -euo pipefail\n"
        "cd /app\n"
        "git apply --check /solution/reference.patch\n"
        "git apply /solution/reference.patch\n"
    )
    package_files = {
        "instruction.md": instruction,
        "task.toml": _task_toml(
            task_package,
            base_commit,
            repository_url,
            task_id,
            _repository_license(repository_path),
        ),
        "environment/Dockerfile": _dockerfile(repository_url, base_commit),
        "solution/solve.sh": solution,
        "solution/reference.patch": task_package["reference_patch"],
        f"tests/feature_tests/{feature_name}": feature_code,
        f"tests/regression_tests/{regression_name}": regression_code,
        "tests/fail_to_pass.json": json.dumps(
            [f"tests/feature_tests/{feature_name}"],
            indent=2,
        )
        + "\n",
        "tests/pass_to_pass.json": json.dumps(existing_tests, indent=2) + "\n",
        "tests/test.sh": _verifier_script(feature_name, regression_name),
        "tests/test_runner.sh": _verifier_script(feature_name, regression_name),
        "evidence/codeforge_validation_report.json": (
            json.dumps(validation_report, indent=2, ensure_ascii=False) + "\n"
        ),
    }

    export_path = EXPORT_DIR / f"harbor_task_{task_id}.zip"
    with tempfile.TemporaryDirectory(
        dir=str(EXPORT_DIR),
        prefix=f"harbor_{task_id}_",
    ) as temporary_directory:
        temporary_path = Path(temporary_directory)
        task_root = temporary_path / _task_slug(task["title"])
        task_root.mkdir()
        for relative_path, content in package_files.items():
            path = task_root / relative_path
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(content, encoding="utf-8")

        with zipfile.ZipFile(export_path, "w", zipfile.ZIP_DEFLATED) as archive:
            for path in sorted(task_root.rglob("*")):
                if path.is_file():
                    relative = path.relative_to(temporary_path).as_posix()
                    _write_archive_file(
                        archive,
                        relative,
                        path.read_text(encoding="utf-8"),
                        executable=path.name in {"solve.sh", "test.sh", "test_runner.sh"},
                    )

    try:
        with zipfile.ZipFile(export_path) as archive:
            for member in archive.infolist():
                with archive.open(member) as content:
                    categories = scan_stream_secret_categories(content)
                if categories:
                    raise ValueError(
                        "The Harbor task archive contains content matching a secret "
                        f"filter: {member.filename}."
                    )
    except (OSError, ValueError, zipfile.BadZipFile):
        export_path.unlink(missing_ok=True)
        raise

    return {
        "success": True,
        "filename": export_path.name,
        "file_size_bytes": export_path.stat().st_size,
        "task_id": task_id,
        "base_commit": base_commit,
        "repository": repository_url,
        "test_file_count": len(existing_tests),
    }
