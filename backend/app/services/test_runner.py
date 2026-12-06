import re
import os
import shutil
import subprocess
import time
from pathlib import Path

from app.services.dependency_restore import (
    DEPENDENCY_DIRECTORY,
    DependencyRestoreError,
    disposable_repository,
    prepare_dependencies,
)
from app.services.output_limits import run_bounded


# Docker configuration
DOCKER_IMAGE = "codeforge-python-runner:latest"
TEST_TIMEOUT = 60

BACKEND_DIR = Path(__file__).resolve().parents[2]
UPLOAD_DIR = (BACKEND_DIR / "uploads").resolve()


def run_repository_tests(repository_path: Path, test_files=None):
    """
    Restore declared dependencies in a disposable copy, then execute pytest
    in a network-disabled, read-only Docker container.
    """

    repository_path = Path(repository_path).resolve()

    # Ensure the repository is inside CodeForge's uploads folder.
    try:
        repository_path.relative_to(UPLOAD_DIR)
    except ValueError:
        raise ValueError("Invalid repository path.")

    if not repository_path.is_dir():
        raise ValueError("Repository directory does not exist.")

    if shutil.which("docker") is None:
        raise RuntimeError("Docker is not installed or not available in PATH.")

    with disposable_repository(repository_path, "python_runner_") as workspace:
        return _run_repository_tests(workspace, test_files)


def _run_repository_tests(repository_path: Path, test_files=None):
    # Convert Windows path to a Docker-compatible path.
    mount_source = repository_path.as_posix()

    selected_test_paths = []
    if test_files is not None:
        for test_file in test_files:
            relative_path = Path(test_file)
            if (
                relative_path.is_absolute()
                or ".." in relative_path.parts
                or not (repository_path / relative_path).is_file()
            ):
                raise ValueError("Invalid generated Python test path.")
            selected_test_paths.append(relative_path.as_posix())

        if not selected_test_paths:
            raise ValueError("At least one Python test file is required.")

    try:
        dependency_info = prepare_dependencies(
            repository_path,
            "python",
            DOCKER_IMAGE,
        )
    except DependencyRestoreError as error:
        return {
            "success": False,
            "status": "setup_failed",
            "duration_seconds": None,
            "exit_code": None,
            "command": None,
            "test_results": {
                "passed": 0,
                "failed": 0,
                "errors": 1,
                "skipped": 0,
                "xfailed": 0,
            },
            "dependency_info": error.dependency_info,
            "stdout": error.dependency_info.get("setup_stdout", ""),
            "stderr": str(error),
        }

    test_command = [
        "python", "-m", "pytest", "-q", "-p", "no:cacheprovider",
        "--basetemp=/codeforge-pytest-tmp/run",
        *selected_test_paths,
    ]
    command = [
        "docker", "run", "--rm",
        f"--storage-opt={os.getenv('CODEFORGE_DOCKER_STORAGE_OPT', 'size=2g')}",
        "--network=none",
        "--read-only",
        "--cap-drop=ALL",
        "--security-opt=no-new-privileges",
        "--pids-limit=128",
        "--memory=512m",
        "--cpus=1",
        "--user=65534:65534",
        "--tmpfs=/tmp:rw,noexec,nosuid,size=64m,mode=1777",
        "--tmpfs=/codeforge-pytest-tmp:rw,exec,nosuid,nodev,size=64m,mode=1777",
        "--workdir=/workspace",
        "-e", "PYTHONDONTWRITEBYTECODE=1",
        "-e", "PYTEST_DISABLE_PLUGIN_AUTOLOAD=1",
        "-e", f"PYTHONPATH=/workspace/src:/workspace/{DEPENDENCY_DIRECTORY}/python",
        "--mount",
        f"type=bind,source={mount_source},target=/workspace,readonly",
        DOCKER_IMAGE,
        *test_command,
    ]

    start_time = time.time()

    try:
        result = run_bounded(
            command,
            timeout=TEST_TIMEOUT,
        )

        duration = round(time.time() - start_time, 2)
        output = result.stdout.strip()
        errors = result.stderr.strip()

        # Extract test counts from pytest's summary.
        counts = {
            "passed": 0,
            "failed": 0,
            "errors": 0,
            "skipped": 0,
            "xfailed": 0
        }

        for key in counts:
            match = re.search(rf"(\d+)\s+{key}", output)
            if match:
                counts[key] = int(match.group(1))

        launch_error = result.returncode in {125, 126, 127} or any(
            marker in errors.lower()
            for marker in (
                "cannot connect to the docker daemon",
                "docker daemon is not running",
                "no such image",
            )
        )

        return {
            "success": result.returncode == 0,
            "status": "error" if launch_error else (
                "passed" if result.returncode == 0
                else "no_tests" if result.returncode == 5
                else "failed"
            ),
            "duration_seconds": duration,
            "exit_code": result.returncode,
            "command": test_command,
            "test_results": counts,
            "dependency_info": dependency_info,
            "stdout": output,
            "stderr": errors
        }

    except subprocess.TimeoutExpired:
        return {
            "success": False,
            "status": "timeout",
            "duration_seconds": TEST_TIMEOUT,
            "exit_code": None,
            "command": test_command,
            "test_results": {
                "passed": 0,
                "failed": 0,
                "errors": 0,
                "skipped": 0,
                "xfailed": 0
            },
            "dependency_info": dependency_info,
            "stdout": "",
            "stderr": f"Test execution exceeded {TEST_TIMEOUT} seconds."
        }

    except Exception as error:
        raise RuntimeError(f"Docker test execution failed: {error}")