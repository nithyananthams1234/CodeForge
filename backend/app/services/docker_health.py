import os
import shutil
import subprocess
from pathlib import Path

from app.services.native_test_runner import RUNNER_CONFIG
from app.services.node_test_runner import DOCKER_IMAGE as NODE_RUNNER_IMAGE
from app.services.test_runner import DOCKER_IMAGE as PYTHON_RUNNER_IMAGE


RUNNER_IMAGES = {
    "python": PYTHON_RUNNER_IMAGE,
    "node": NODE_RUNNER_IMAGE,
    "java": RUNNER_CONFIG["java"]["image"],
    "go": RUNNER_CONFIG["go"]["image"],
}


def _docker_desktop_executable():
    if os.name != "nt":
        return None

    candidates = []
    configured_path = os.getenv("DOCKER_DESKTOP_PATH")
    if configured_path:
        candidates.append(Path(configured_path))
    for base in (
        os.getenv("ProgramFiles"),
        os.getenv("ProgramFiles(x86)"),
        os.getenv("LOCALAPPDATA"),
    ):
        if base:
            candidates.append(Path(base) / "Docker" / "Docker" / "Docker Desktop.exe")
            candidates.append(
                Path(base) / "Programs" / "Docker" / "Docker" / "Docker Desktop.exe"
            )
    return next((path for path in candidates if path.is_file()), None)


def _docker_desktop_running():
    if os.name != "nt":
        return None
    tasklist = shutil.which("tasklist")
    if not tasklist:
        return None
    try:
        result = subprocess.run(
            [tasklist, "/FI", "IMAGENAME eq Docker Desktop.exe", "/FO", "CSV", "/NH"],
            capture_output=True,
            text=True,
            timeout=3,
            check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    return (
        result.returncode == 0
        and "docker desktop.exe" in result.stdout.lower()
    )


def _run_docker(executable, arguments, timeout=5):
    try:
        return subprocess.run(
            [executable, *arguments],
            capture_output=True,
            text=True,
            timeout=timeout,
            check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return None


def inspect_docker_readiness():
    executable = shutil.which("docker")
    desktop_path = _docker_desktop_executable()
    desktop_installed = desktop_path is not None
    desktop_running = _docker_desktop_running() if desktop_installed else False

    result = {
        "state": "docker_cli_missing",
        "message": "Docker CLI is not on PATH. Install Docker Desktop or a compatible Docker engine, then reopen PowerShell.",
        "docker_cli_available": executable is not None,
        "docker_desktop_installed": desktop_installed,
        "docker_desktop_running": desktop_running,
        "docker_engine_available": False,
        "engine_version": None,
        "operating_system": None,
        "runner_images": {
            language: {
                "image": image,
                "available": None,
            }
            for language, image in RUNNER_IMAGES.items()
        },
        "missing_runner_images": list(RUNNER_IMAGES.values()),
        "ready": False,
    }

    if executable is None:
        if desktop_installed:
            result["message"] = (
                "Docker Desktop is installed, but its CLI is not on PATH. "
                "Repair the Docker Desktop installation or add its CLI directory to PATH."
            )
        elif os.name == "nt":
            result["state"] = "docker_not_installed"
            result["message"] = (
                "Docker CLI and Docker Desktop were not detected. Install Docker Desktop, "
                "start it, and reopen PowerShell."
            )
        return result

    info = _run_docker(
        executable,
        ["info", "--format", "{{.ServerVersion}}|{{.OSType}}"],
    )
    if info is None or info.returncode != 0:
        if desktop_installed and desktop_running is False:
            result["state"] = "docker_desktop_not_running"
            result["message"] = (
                "Docker Desktop is installed but not running. Start Docker Desktop and "
                "wait until its engine is ready."
            )
        elif desktop_installed:
            result["state"] = "docker_engine_unavailable"
            result["message"] = (
                "Docker Desktop is running, but its engine is unavailable. Check the "
                "selected Docker context and Docker Desktop diagnostics."
            )
        elif os.name == "nt":
            result["state"] = "docker_desktop_not_installed"
            result["message"] = (
                "The Docker CLI is installed, but no engine is responding and Docker "
                "Desktop was not detected. Install/start Docker Desktop or configure a "
                "compatible engine."
            )
        else:
            result["state"] = "docker_engine_unavailable"
            result["message"] = (
                "The Docker CLI is installed, but no Docker engine is responding. "
                "Start the configured engine and verify the active Docker context."
            )
        return result

    fields = info.stdout.strip().split("|", 1)
    result["docker_engine_available"] = True
    result["engine_version"] = fields[0] or None
    result["operating_system"] = fields[1] if len(fields) > 1 else None

    images_result = _run_docker(
        executable,
        ["image", "ls", "--format", "{{.Repository}}:{{.Tag}}"],
    )
    if images_result is None or images_result.returncode != 0:
        result["state"] = "runner_images_unavailable"
        result["message"] = (
            "The Docker engine is running, but runner images could not be inspected. "
            "Check Docker permissions and retry."
        )
        return result

    available_images = set(images_result.stdout.splitlines())
    missing_images = []
    for language, image in RUNNER_IMAGES.items():
        available = image in available_images
        result["runner_images"][language]["available"] = available
        if not available:
            missing_images.append(image)
    result["missing_runner_images"] = missing_images
    if missing_images:
        result["state"] = "runner_images_missing"
        result["message"] = (
            "Docker is running, but one or more task runner images are missing. "
            "Build the CodeForge Python and Node images and pull the Java and Go images."
        )
        return result

    result["state"] = "ready"
    result["message"] = "Docker engine and all supported runtime images are ready."
    result["ready"] = True
    return result
