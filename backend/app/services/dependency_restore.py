import hashlib
import json
import os
import re
import shutil
import subprocess
import tempfile
from contextlib import contextmanager
from pathlib import Path
from app.services.output_limits import run_bounded
from uuid import UUID


BACKEND_DIR = Path(__file__).resolve().parents[2]
UPLOAD_DIR = (BACKEND_DIR / "uploads").resolve()
PREPARE_TIMEOUT = 300
DEPENDENCY_DIRECTORY = ".codeforge-dependencies"
UV_VERSION = "0.9.30"
_PREPARED_WORKSPACES = {}
IGNORED_COPY_DIRS = {
    ".codeforge-cache",
    ".codeforge-dependencies",
    ".git",
    ".pytest_cache",
    ".venv",
    "__pycache__",
    "build",
    "coverage",
    "dist",
    "node_modules",
    "target",
    "venv",
}


class DependencyRestoreError(RuntimeError):
    def __init__(self, message, dependency_info):
        super().__init__(message)
        self.dependency_info = dependency_info


@contextmanager
def disposable_repository(repository_path: Path, prefix: str):
    repository_path = Path(repository_path).resolve()
    try:
        relative = repository_path.relative_to(UPLOAD_DIR)
    except ValueError as error:
        raise ValueError("Invalid repository path.") from error

    is_original_upload = False
    if relative.parts:
        try:
            UUID(relative.parts[0])
            is_original_upload = True
        except ValueError:
            pass

    if not is_original_upload:
        yield repository_path
        return

    with tempfile.TemporaryDirectory(dir=str(UPLOAD_DIR), prefix=prefix) as temporary:
        working_copy = Path(temporary) / "repository"
        shutil.copytree(
            repository_path,
            working_copy,
            ignore=shutil.ignore_patterns(*IGNORED_COPY_DIRS),
        )
        yield working_copy


def _python_plan(repository_path: Path):
    pyproject = repository_path / "pyproject.toml"
    uv_lock = repository_path / "uv.lock"
    if uv_lock.is_file():
        other_lockfiles = [
            name for name in (
                "requirements.lock",
                "requirements.txt",
                "poetry.lock",
                "Pipfile.lock",
            )
            if (repository_path / name).is_file()
        ]
        if other_lockfiles:
            raise ValueError(
                "Multiple Python dependency lockfiles were found; keep only the active lockfile."
            )
        if not pyproject.is_file():
            raise ValueError("uv.lock requires a matching pyproject.toml.")
        command = (
            "python -m pip install --disable-pip-version-check --no-input "
            f"--target /codeforge-uv/bootstrap uv=={UV_VERSION} && "
            "/codeforge-uv/bootstrap/bin/uv export --locked --format requirements.txt "
            "--no-default-groups --group tests --no-emit-project "
            "--output-file /tmp/codeforge-requirements.txt && "
            "python -m pip install --disable-pip-version-check --no-input "
            "--no-warn-script-location --target "
            "/workspace/.codeforge-dependencies/python "
            "-r /tmp/codeforge-requirements.txt && "
            "python -m pip install --disable-pip-version-check --no-input "
            "--no-deps --no-warn-script-location --target "
            "/workspace/.codeforge-dependencies/python ."
        )
        return ["pyproject.toml", "uv.lock"], command, True

    unsupported_locks = [
        name for name in ("poetry.lock", "Pipfile.lock")
        if (repository_path / name).is_file()
    ]
    if unsupported_locks:
        raise ValueError(
            "Python lockfile format is not supported by the isolated installer: "
            + ", ".join(unsupported_locks)
            + ". Use a pip-compatible requirements.lock or requirements.txt."
        )

    requirements = next(
        (
            name for name in ("requirements.lock", "requirements.txt")
            if (repository_path / name).is_file()
        ),
        None,
    )
    if requirements:
        command = (
            "mkdir -p .codeforge-dependencies/python && "
            "python -m pip install --disable-pip-version-check --no-input "
            "--no-warn-script-location --target "
            "/workspace/.codeforge-dependencies/python "
        )
        constraints = repository_path / "constraints.txt"
        if constraints.is_file():
            command += "-c constraints.txt "
        command += f"-r {requirements}"
        return [requirements] + (["constraints.txt"] if constraints.is_file() else []), command, requirements.endswith(".lock")

    if pyproject.is_file():
        configuration = pyproject.read_text(encoding="utf-8")
        project_section = re.search(
            r"(?ms)^\[project\]\s*(.*?)(?=^\[|\Z)",
            configuration,
        )
        declares_dependencies = bool(
            project_section
            and re.search(
                r"(?m)^\s*(dependencies|dynamic)\s*=",
                project_section.group(1),
            )
            or "[tool.poetry.dependencies]" in configuration
        )
        if not declares_dependencies:
            return ["pyproject.toml"], None, False
        command = (
            "mkdir -p .codeforge-dependencies/python && "
            "python -m pip install --disable-pip-version-check --no-input "
            "--no-warn-script-location --target "
            "/workspace/.codeforge-dependencies/python ."
        )
        return ["pyproject.toml"], command, False

    if (repository_path / "Pipfile").is_file():
        raise ValueError(
            "Pipfile projects are not supported by the isolated installer yet."
        )
    return [], None, False


def _node_plan(repository_path: Path):
    package_json = repository_path / "package.json"
    if not package_json.is_file():
        return [], None, False

    try:
        package = json.loads(package_json.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as error:
        raise ValueError(f"Unable to read package.json: {error}") from error

    lock_files = [
        name for name in (
            "package-lock.json",
            "npm-shrinkwrap.json",
            "yarn.lock",
            "pnpm-lock.yaml",
        )
        if (repository_path / name).is_file()
    ]
    if len(lock_files) > 1:
        raise ValueError(
            "Multiple Node.js lockfiles were found; keep only the active package-manager lockfile."
        )

    manager = str(package.get("packageManager", "")).split("@", 1)[0].lower()
    lock_file = lock_files[0] if lock_files else None
    if lock_file in {"package-lock.json", "npm-shrinkwrap.json"}:
        if manager and manager != "npm":
            raise ValueError("package.json packageManager does not match the npm lockfile.")
        command = (
            "mkdir -p .codeforge-cache/npm && "
            "npm ci --ignore-scripts --no-audit --no-fund "
            "--cache /workspace/.codeforge-cache/npm"
        )
        return ["package.json", lock_file], command, True

    if lock_file in {"yarn.lock", "pnpm-lock.yaml"}:
        expected_manager = "yarn" if lock_file == "yarn.lock" else "pnpm"
        if manager != expected_manager:
            raise ValueError(
                f"Set package.json packageManager to a pinned {expected_manager} version "
                "before restoring this lockfile."
            )
        version = str(package.get("packageManager", "")).split("@", 1)[-1]
        if not version or not any(character.isdigit() for character in version):
            raise ValueError("packageManager must include an exact package-manager version.")
        if expected_manager == "yarn":
            major = version.split(".", 1)[0]
            install_flag = "--frozen-lockfile" if major == "1" else "--immutable"
            command = f"corepack yarn install {install_flag} --ignore-scripts"
        else:
            command = "corepack pnpm install --frozen-lockfile --ignore-scripts"
        return ["package.json", lock_file], command, True

    dependencies = package.get("dependencies", {})
    dev_dependencies = package.get("devDependencies", {})
    if not dependencies and not dev_dependencies:
        return ["package.json"], None, False

    if manager and manager != "npm":
        raise ValueError(
            "Only npm can restore an unlocked package.json. Add the matching lockfile "
            "for yarn or pnpm."
        )
    command = (
        "mkdir -p .codeforge-cache/npm && "
        "npm install --ignore-scripts --no-audit --no-fund --package-lock=false "
        "--cache /workspace/.codeforge-cache/npm"
    )
    return ["package.json"], command, False


def _manifest_fingerprint(repository_path: Path, files):
    digest = hashlib.sha256()
    for name in files:
        digest.update(name.encode("utf-8"))
        digest.update(b"\0")
        digest.update((repository_path / name).read_bytes())
        digest.update(b"\0")
    return digest.hexdigest()


def _docker_setup(repository_path: Path, image: str, command: str, exec_tmpfs=False):
    docker_command = [
        "docker", "run", "--rm",
        "--network=bridge",
        f"--storage-opt={os.getenv('CODEFORGE_DOCKER_STORAGE_OPT', 'size=2g')}",
        "--cap-drop=ALL",
        "--security-opt=no-new-privileges",
        "--pids-limit=96",
        "--memory=1g",
        "--cpus=1",
        "--user=65534:65534",
        "--read-only",
        "--tmpfs=/tmp:rw,noexec,nosuid,size=128m,mode=1777",
        "--workdir=/workspace",
        "-e",
        "HOME=/tmp",
        "--mount",
        f"type=bind,source={repository_path.as_posix()},target=/workspace,readonly",
    ]
    if exec_tmpfs:
        docker_command.append(
            "--tmpfs=/codeforge-uv:rw,exec,nosuid,nodev,size=64m,mode=1777"
        )
    writable_paths = [
        DEPENDENCY_DIRECTORY,
        ".codeforge-cache",
    ]
    if image == "codeforge-node-runner:latest":
        writable_paths.append("node_modules")
    for relative_path in writable_paths:
        writable_path = repository_path / relative_path
        docker_command.extend(
            [
                "--mount",
                f"type=bind,source={writable_path.as_posix()},"
                f"target=/workspace/{relative_path}",
            ]
        )
    docker_command.extend(
        [
            image,
            "sh", "-c", command,
        ]
    )
    return docker_command


def prepare_dependencies(repository_path: Path, language: str, image: str):
    repository_path = Path(repository_path).resolve()
    if not repository_path.is_dir():
        raise ValueError("Repository directory does not exist.")

    try:
        if language == "python":
            files, command, locked = _python_plan(repository_path)
        elif language == "node":
            files, command, locked = _node_plan(repository_path)
        else:
            return {
                "language": language,
                "status": "not_applicable",
                "manifest_files": [],
                "locked": False,
            }
    except ValueError as error:
        raise DependencyRestoreError(
            str(error),
            {
                "language": language,
                "status": "unsupported",
                "manifest_files": [],
                "locked": False,
            },
        ) from error

    info = {
        "language": language,
        "runtime_image": image,
        "status": "not_required" if command is None else "pending",
        "manifest_files": files,
        "manifest_sha256": _manifest_fingerprint(repository_path, files) if files else None,
        "lock_file": next((name for name in files if name.endswith((".lock", ".json", ".yaml", ".yml"))), None),
        "locked": locked,
        "setup_network": "bridge" if command else "none",
        "test_network": "none",
    }
    if command is None:
        return info

    writable_paths = [
        repository_path / DEPENDENCY_DIRECTORY,
        repository_path / ".codeforge-cache",
    ]
    if language == "node":
        writable_paths.append(repository_path / "node_modules")
    try:
        for writable_path in writable_paths:
            if writable_path.is_symlink():
                raise ValueError(
                    f"Dependency output path is a symlink: {writable_path.name}."
                )
            writable_path.mkdir(parents=True, exist_ok=True)
            if writable_path.is_symlink():
                raise ValueError(
                    f"Dependency output path is a symlink: {writable_path.name}."
                )
            os.chmod(writable_path, 0o777)
    except (OSError, ValueError) as error:
        info["status"] = "failed"
        info["setup_stderr"] = str(error)
        raise DependencyRestoreError(
            f"Unable to prepare writable dependency output directories: {error}",
            info,
        ) from error

    cache_key = (
        str(repository_path),
        language,
        info["manifest_sha256"],
        image,
    )
    if cache_key in _PREPARED_WORKSPACES:
        return {**info, "status": "restored", "cached": True}

    try:
        result = run_bounded(
            _docker_setup(repository_path, image, command, exec_tmpfs="uv.lock" in files),
            timeout=PREPARE_TIMEOUT,
        )
    except subprocess.TimeoutExpired as error:
        info["status"] = "timeout"
        info["setup_stdout"] = str(error.stdout or "")[-3000:]
        info["setup_stderr"] = str(error.stderr or "")[-3000:]
        raise DependencyRestoreError(
            f"{language} dependency restoration exceeded {PREPARE_TIMEOUT} seconds.",
            info,
        ) from error
    except OSError as error:
        info["status"] = "failed"
        info["setup_stderr"] = str(error)
        raise DependencyRestoreError(
            f"Unable to start the {language} dependency restore container: {error}",
            info,
        ) from error
    info["setup_stdout"] = (result.stdout or "")[-3000:]
    info["setup_stderr"] = (result.stderr or "")[-3000:]
    if result.returncode:
        info["status"] = "failed"
        raise DependencyRestoreError(
            f"{language} dependency restoration failed: "
            f"{(result.stderr or result.stdout).strip()[-2000:]}",
            info,
        )

    info["status"] = "restored"
    info["cached"] = False
    _PREPARED_WORKSPACES[cache_key] = True
    return info
