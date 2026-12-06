
import re
import os
import shutil
import subprocess
import time
from pathlib import Path

from app.services.dependency_restore import (
    DependencyRestoreError,
    disposable_repository,
    prepare_dependencies,
)
from app.services.output_limits import run_bounded


DOCKER_IMAGE = "codeforge-node-runner:latest"
TEST_TIMEOUT = 60

BACKEND_DIR = Path(__file__).resolve().parents[2]
UPLOAD_DIR = (BACKEND_DIR / "uploads").resolve()


def run_node_tests(repository_path: Path, test_files=None):
    repository_path = Path(repository_path).resolve()

    # Ensure the repository is inside the uploads directory.
    try:
        repository_path.relative_to(UPLOAD_DIR)
    except ValueError:
        raise ValueError("Invalid repository path.")

    if not repository_path.is_dir():
        raise ValueError("Repository directory does not exist.")

    if shutil.which("docker") is None:
        raise RuntimeError("Docker is not installed or unavailable.")

    with disposable_repository(repository_path, "node_runner_") as workspace:
        if workspace != repository_path:
            return run_node_tests(workspace, test_files)

    # Check whether this repository contains Node.js test files.
    test_patterns = [
        "**/*.test.js",
        "**/*.test.mjs",
        "**/*.test.cjs",
        "**/*.spec.js",
        "**/*.spec.mjs",
        "**/*.spec.cjs"
    ]

    ignored_directories = {
        "node_modules", ".git", "venv", ".venv",
        "__pycache__", "dist", "build"
    }

    if test_files is None:
        discovered_files = []
        for pattern in test_patterns:
            for file_path in repository_path.glob(pattern):
                if any(part in ignored_directories for part in file_path.parts):
                    continue
                if file_path.is_file():
                    discovered_files.append(file_path)
        test_paths = sorted(set(discovered_files))
    else:
        test_paths = []
        for test_file in test_files:
            relative_path = Path(test_file)
            if (
                relative_path.is_absolute()
                or ".." in relative_path.parts
                or relative_path.suffix.lower() not in {".js", ".mjs", ".cjs"}
            ):
                raise ValueError("Invalid generated Node.js test path.")

            file_path = (repository_path / relative_path).resolve()
            if (
                not file_path.is_relative_to(repository_path)
                or not file_path.is_file()
                or any(part in ignored_directories for part in relative_path.parts)
            ):
                raise ValueError("Invalid generated Node.js test path.")
            test_paths.append(file_path)

    if not test_paths:
        return {
            "success": False,
            "status": "no_tests",
            "duration_seconds": 0,
            "exit_code": None,
            "command": ["node", "--test"],
            "test_results": {
                "passed": 0,
                "failed": 0,
                "errors": 0,
                "skipped": 0
            },
            "stdout": "",
            "stderr": "No supported Node.js test files were found."
        }

    try:
        dependency_info = prepare_dependencies(
            repository_path,
            "node",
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
            },
            "dependency_info": error.dependency_info,
            "stdout": error.dependency_info.get("setup_stdout", ""),
            "stderr": str(error),
        }

    test_command = [
        "node",
        "--test",
        *[str(file.relative_to(repository_path).as_posix()) for file in test_paths],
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
        "--workdir=/workspace",
        "-e", "HOME=/tmp",
        "--mount",
        f"type=bind,source={repository_path.as_posix()},target=/workspace,readonly",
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

        # Count Node.js TAP test results.
        counts = {
            "passed": 0,
            "failed": 0,
            "errors": 0,
            "skipped": 0
        }

        tap_patterns = {
            "passed": r"(?m)^# pass (\d+)\s*$",
            "failed": r"(?m)^# fail (\d+)\s*$",
            "skipped": r"(?m)^# skipped (\d+)\s*$",
            "errors": r"(?m)^# cancelled (\d+)\s*$"
        }

        for key, pattern in tap_patterns.items():
            match = re.search(pattern, output)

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
                "passed" if result.returncode == 0 else "failed"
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
                "skipped": 0
            },
            "dependency_info": dependency_info,
            "stdout": "",
            "stderr": f"Test execution exceeded {TEST_TIMEOUT} seconds."
        }

    except Exception as error:
        raise RuntimeError(
            f"Node.js test execution failed: {error}"
        )
