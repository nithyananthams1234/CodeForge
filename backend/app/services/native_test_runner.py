import re
import shutil
import subprocess
import tempfile
import time
import hashlib
import os
from pathlib import Path

from app.services.output_limits import run_bounded


BACKEND_DIR = Path(__file__).resolve().parents[2]
UPLOAD_DIR = (BACKEND_DIR / "uploads").resolve()
PREPARE_TIMEOUT = 300
TEST_TIMEOUT = 120

RUNNER_CONFIG = {
    "java": {
        "image": "maven:3.9-eclipse-temurin-21",
        "marker": "pom.xml",
        "prepare": (
            "mkdir -p .codeforge-cache/m2 .codeforge-cache/tmp && "
            "MAVEN_OPTS='-Dmaven.repo.local=/workspace/.codeforge-cache/m2 "
            "-Djansi.tmpdir=/workspace/.codeforge-cache/tmp -Djansi.mode=off' "
            "mvn -B -ntp dependency:go-offline"
        ),
        "env": [
            "-e",
            "MAVEN_OPTS=-Dmaven.repo.local=/workspace/.codeforge-cache/m2 -Djansi.tmpdir=/workspace/.codeforge-cache/tmp -Djansi.mode=off",
            "-e",
            "MAVEN_CONFIG=/workspace/.codeforge-cache/m2",
        ],
        "suite": ["mvn", "-o", "-B", "-ntp", "test"],
    },
    "go": {
        "image": "golang:1.24-bookworm",
        "marker": "go.mod",
        "prepare": (
            "mkdir -p .codeforge-cache/go/pkg/mod .codeforge-cache/go/cache "
            ".codeforge-cache/go/tmp "
            "&& "
            "GOMODCACHE=/workspace/.codeforge-cache/go/pkg/mod "
            "GOCACHE=/workspace/.codeforge-cache/go/cache go mod download"
        ),
        "env": [
            "-e", "GOMODCACHE=/workspace/.codeforge-cache/go/pkg/mod",
            "-e", "GOCACHE=/workspace/.codeforge-cache/go/cache",
            "-e", "GOTMPDIR=/workspace/.codeforge-cache/go/tmp",
            "-e", "GOPROXY=off",
        ],
        "suite": ["go", "test", "-v", "./..."],
    },
}
_PREPARED_WORKSPACES = {}


def _safe_test_paths(repository_path: Path, test_files):
    paths = []
    for name in test_files:
        relative = Path(name)
        if (
            relative.is_absolute()
            or ".." in relative.parts
            or relative.suffix.lower() not in {".java", ".go"}
        ):
            raise ValueError("Invalid generated native-language test path.")
        target = (repository_path / relative).resolve()
        if (
            not target.is_relative_to(repository_path)
            or not target.is_file()
            or target.is_symlink()
        ):
            raise ValueError("Invalid generated native-language test path.")
        paths.append(target)
    if not paths:
        raise ValueError("At least one generated test file is required.")
    return paths


def _docker_base(
    repository_path: Path,
    image: str,
    network: str,
    environment=(),
    setup=False,
):
    command = [
        "docker", "run", "--rm",
        f"--network={network}",
        f"--storage-opt={os.getenv('CODEFORGE_DOCKER_STORAGE_OPT', 'size=2g')}",
        "--cap-drop=ALL",
        "--security-opt=no-new-privileges",
        "--pids-limit=128",
        "--memory=1g",
        "--cpus=1",
        "--user=65534:65534",
        "--read-only",
        "--tmpfs=/tmp:rw,noexec,nosuid,size=128m,mode=1777",
        "-e", "HOME=/tmp",
        "--workdir=/workspace",
    ]
    if setup:
        command.extend(
            [
                "--mount",
                f"type=bind,source={repository_path.as_posix()},"
                "target=/workspace,readonly",
            ]
        )
        for relative_path in (".codeforge-cache", "target"):
            writable_path = repository_path / relative_path
            command.extend(
                [
                    "--mount",
                    f"type=bind,source={writable_path.as_posix()},"
                    f"target=/workspace/{relative_path}",
                ]
            )
    else:
        command.extend(
            [
                "--mount",
                f"type=bind,source={repository_path.as_posix()},target=/workspace",
            ]
        )
    command.extend([*environment, image])
    return command


def _prepare(repository_path: Path, language: str, config: dict):
    for writable_path in (
        repository_path / ".codeforge-cache",
        repository_path / "target",
    ):
        if writable_path.is_symlink():
            raise ValueError(
                f"Native dependency output path is a symlink: {writable_path.name}."
            )
        writable_path.mkdir(parents=True, exist_ok=True)
        if writable_path.is_symlink():
            raise ValueError(
                f"Native dependency output path is a symlink: {writable_path.name}."
            )
        os.chmod(writable_path, 0o777)

    manifest_files = [config["marker"]]
    if language == "go" and (repository_path / "go.sum").is_file():
        manifest_files.append("go.sum")
    manifest_digest = hashlib.sha256()
    for name in manifest_files:
        manifest_digest.update(name.encode("utf-8"))
        manifest_digest.update(b"\0")
        manifest_digest.update((repository_path / name).read_bytes())
        manifest_digest.update(b"\0")
    manifest_sha256 = manifest_digest.hexdigest()
    cache_key = (str(repository_path), language, manifest_sha256)
    if cache_key in _PREPARED_WORKSPACES:
        return {
            "status": "restored",
            "runtime_image": config["image"],
            "manifest_files": manifest_files,
            "manifest_sha256": manifest_sha256,
            "cached": True,
            "setup_network": "bridge",
            "test_network": "none",
        }

    setup_command = config["prepare"]
    result = run_bounded(
        [
            *_docker_base(
                repository_path,
                config["image"],
                "bridge",
                setup=True,
            ),
            "sh", "-c", setup_command,
        ],
        timeout=PREPARE_TIMEOUT,
    )
    if result.returncode:
        detail = (result.stderr or result.stdout).strip()
        raise RuntimeError(
            f"{language} dependency restore failed: {detail[-3000:]}"
        )
    _PREPARED_WORKSPACES[cache_key] = True
    return {
        "status": "restored",
        "runtime_image": config["image"],
        "manifest_files": manifest_files,
        "manifest_sha256": manifest_sha256,
        "cached": False,
        "setup_network": "bridge",
        "test_network": "none",
    }


def _parse_results(language: str, result: subprocess.CompletedProcess):
    output = (result.stdout or "").strip()
    errors = (result.stderr or "").strip()
    counts = {"passed": 0, "failed": 0, "errors": 0, "skipped": 0}
    if language == "java":
        matches = re.findall(
            r"Tests run: (\d+), Failures: (\d+), Errors: (\d+), Skipped: (\d+)",
            output + "\n" + errors,
        )
        if matches:
            totals = [tuple(map(int, match)) for match in matches]
            total = sum(item[0] for item in totals)
            failed = sum(item[1] for item in totals)
            error_count = sum(item[2] for item in totals)
            skipped = sum(item[3] for item in totals)
            counts.update(
                passed=max(0, total - failed - error_count - skipped),
                failed=failed,
                errors=error_count,
                skipped=skipped,
            )
        counts["passed"] += len(
            re.findall(r"(?m)^CODEFORGE_TEST_PASSED: .+$", output)
        )
        if result.returncode and "AssertionError" in f"{output}\n{errors}":
            counts["failed"] = max(1, counts["failed"])
        elif result.returncode and not counts["failed"]:
            counts["errors"] = max(1, counts["errors"])
    else:
        counts["passed"] = len(re.findall(r"(?m)^--- PASS:", output))
        counts["failed"] = len(re.findall(r"(?m)^--- FAIL:", output))
        if result.returncode and "FAIL\t" in output and not counts["failed"]:
            counts["errors"] = 1

    launch_error = result.returncode in {125, 126, 127} or any(
        marker in errors.lower()
        for marker in (
            "cannot connect to the docker daemon",
            "docker daemon is not running",
            "no such image",
        )
    )
    status = (
        "error" if launch_error else
        "passed" if result.returncode == 0 else
        "failed"
    )
    return {
        "success": status == "passed",
        "status": status,
        "exit_code": result.returncode,
        "test_results": counts,
        "stdout": output,
        "stderr": errors,
    }


def run_native_tests(repository_path: Path, language: str, test_files=None):
    started = time.monotonic()
    repository_path = Path(repository_path).resolve()
    try:
        repository_path.relative_to(UPLOAD_DIR)
    except ValueError as error:
        raise ValueError("Invalid repository path.") from error
    if not repository_path.is_dir():
        raise ValueError("Repository directory does not exist.")
    if shutil.which("docker") is None:
        raise RuntimeError("Docker is not installed or unavailable.")

    config = RUNNER_CONFIG.get(language)
    if config is None:
        return {
            "success": False,
            "status": "unsupported",
            "language": language,
            "message": f"No execution adapter is available for {language}.",
            "command": None,
            "exit_code": None,
            "test_results": {},
        }

    if not (repository_path / config["marker"]).is_file():
        return {
            "success": False,
            "status": "unsupported",
            "language": language,
            "message": (
                f"{language} execution currently requires "
                f"{config['marker']} at the project root."
            ),
            "command": None,
            "exit_code": None,
            "test_results": {},
        }

    relative_path = repository_path.relative_to(UPLOAD_DIR)
    if relative_path.parts:
        try:
            from uuid import UUID

            UUID(relative_path.parts[0])
            is_original_upload = len(relative_path.parts) >= 1
        except ValueError:
            is_original_upload = False
    else:
        is_original_upload = False

    if is_original_upload:
        with tempfile.TemporaryDirectory(
            dir=str(UPLOAD_DIR),
            prefix="native_test_",
        ) as temporary_directory:
            working_copy = Path(temporary_directory) / "project"
            shutil.copytree(
                repository_path,
                working_copy,
                ignore=shutil.ignore_patterns(
                    ".git", ".venv", "__pycache__", "build", "dist",
                    "node_modules", "target", "venv",
                ),
            )
            return run_native_tests(working_copy, language, test_files)

    paths = _safe_test_paths(repository_path, test_files) if test_files is not None else []
    command = None
    try:
        dependency_info = _prepare(repository_path, language, config)
        if test_files is None:
            command = config["suite"]
        elif language == "go":
            names = []
            for path in paths:
                token = path.stem.removesuffix("_test")
                if token.startswith("codeforge_feature_"):
                    names.append("TestCodeforgeFeature_" + token.removeprefix("codeforge_feature_"))
                elif token.startswith("codeforge_regression_"):
                    names.append("TestCodeforgeRegression_" + token.removeprefix("codeforge_regression_"))
                else:
                    names.append(token)
            pattern = "|".join(re.escape(name) for name in names)
            command = [*config["suite"], "-run", pattern]
        else:
            names = [path.stem for path in paths]
            if any(not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", name) for name in names):
                raise ValueError("Invalid generated Java test class name.")
            classpath = (
                "target/classes:target/test-classes:"
                "$(find .codeforge-cache/m2 -type f -name '*.jar' | paste -sd: -)"
            )
            test_classes = []
            for path, name in zip(paths, names):
                source = path.read_text(encoding="utf-8")
                package_match = re.search(
                    r"(?m)^\s*package\s+([A-Za-z_][A-Za-z0-9_.]*)\s*;",
                    source,
                )
                qualified_name = (
                    f"{package_match.group(1)}.{name}"
                    if package_match
                    else name
                )
                test_classes.append(qualified_name)
            test_commands = [
                f"java -cp \"{classpath}\" {name} "
                f"&& printf 'CODEFORGE_TEST_PASSED: {name}\\n'"
                for name in test_classes
            ]
            command = [
                "sh", "-c",
                "mvn -o -B -ntp test-compile && " + " && ".join(test_commands),
            ]
        result = run_bounded(
            [
                *_docker_base(
                    repository_path,
                    config["image"],
                    "none",
                    config.get("env", ()),
                ),
                *command,
            ],
            timeout=TEST_TIMEOUT,
        )
        parsed = _parse_results(language, result)
        parsed["duration_seconds"] = round(time.monotonic() - started, 2)
        parsed["dependency_info"] = dependency_info
        parsed["command"] = command
        return parsed
    except subprocess.TimeoutExpired as error:
        phase = "dependency restoration" if error.timeout == PREPARE_TIMEOUT else "test execution"
        return {
            "success": False,
            "status": "timeout",
            "duration_seconds": round(time.monotonic() - started, 2),
            "command": command,
            "exit_code": None,
            "test_results": {"passed": 0, "failed": 0, "errors": 1, "skipped": 0},
            "stdout": "",
            "stderr": f"{language} {phase} exceeded {error.timeout} seconds.",
        }
