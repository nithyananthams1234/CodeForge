import shutil
import stat
import subprocess
import sys
import tempfile
import zipfile
from pathlib import Path, PurePosixPath

from app.services.output_limits import limit_output, run_bounded


MAX_ARCHIVE_BYTES = 50 * 1024 * 1024
MAX_EXTRACTED_BYTES = 200 * 1024 * 1024
MAX_ARCHIVE_FILES = 5000
_PYTHON_ENTRYPOINT_COMMAND = (
    "import sys; from importlib.metadata import entry_points; "
    "sys.argv[0] = 'harbor'; "
    "next(ep for ep in entry_points(group='console_scripts') "
    "if ep.name == 'harbor').load()()"
)


def harbor_cli_command(arguments):
    executable = shutil.which("harbor")
    if not executable:
        executable_name = "harbor.exe" if sys.platform == "win32" else "harbor"
        adjacent_executable = Path(sys.executable).with_name(executable_name)
        if not adjacent_executable.is_file():
            return None
        executable = str(adjacent_executable)

    executable_path = Path(executable)
    python_executable = executable_path.with_name("python.exe")
    if executable_path.suffix.lower() == ".exe" and python_executable.is_file():
        return [
            str(python_executable),
            "-c",
            _PYTHON_ENTRYPOINT_COMMAND,
            *arguments,
        ]
    return [executable, *arguments]


def _extract_task_archive(archive_path: Path, destination: Path):
    if archive_path.stat().st_size > MAX_ARCHIVE_BYTES:
        raise ValueError("The Harbor archive exceeds the 50 MB lint limit.")

    try:
        archive = zipfile.ZipFile(archive_path)
    except (OSError, zipfile.BadZipFile) as error:
        raise ValueError("The Harbor export is not a valid ZIP archive.") from error

    with archive:
        members = archive.infolist()
        if len(members) > MAX_ARCHIVE_FILES:
            raise ValueError("The Harbor archive contains too many files.")

        total_size = sum(member.file_size for member in members)
        if total_size > MAX_EXTRACTED_BYTES:
            raise ValueError("The Harbor archive exceeds the 200 MB extraction limit.")

        task_configs = []
        normalized_entries = set()
        extracted_size = 0
        for member in members:
            relative = PurePosixPath(member.filename)
            if (
                not member.filename
                or relative.is_absolute()
                or ".." in relative.parts
                or "." in relative.parts
                or "\\" in member.filename
                or ":" in member.filename
                or "\x00" in member.filename
                or any(ord(character) < 32 for character in member.filename)
            ):
                raise ValueError("The Harbor archive contains an unsafe path.")
            mode = (member.external_attr >> 16) & 0xFFFF
            if stat.S_ISLNK(mode):
                raise ValueError("The Harbor archive contains an unsupported symbolic link.")
            file_type = stat.S_IFMT(mode)
            if file_type not in (0, stat.S_IFREG, stat.S_IFDIR):
                raise ValueError("The Harbor archive contains an unsupported special file.")

            normalized_name = relative.as_posix().casefold()
            if normalized_name in normalized_entries:
                raise ValueError("The Harbor archive contains duplicate file paths.")
            normalized_entries.add(normalized_name)

            target = destination.joinpath(*relative.parts).resolve()
            try:
                target.relative_to(destination.resolve())
            except ValueError as error:
                raise ValueError("The Harbor archive contains an unsafe path.") from error

            if member.is_dir():
                target.mkdir(parents=True, exist_ok=True)
                continue
            target.parent.mkdir(parents=True, exist_ok=True)
            try:
                with archive.open(member) as source, target.open("wb") as output:
                    while True:
                        chunk = source.read(1024 * 1024)
                        if not chunk:
                            break
                        extracted_size += len(chunk)
                        if extracted_size > MAX_EXTRACTED_BYTES:
                            raise ValueError(
                                "The Harbor archive exceeds the 200 MB extraction limit."
                            )
                        output.write(chunk)
            except (RuntimeError, zipfile.BadZipFile, EOFError) as error:
                raise ValueError("The Harbor archive is corrupt or encrypted.") from error
            if relative.name == "task.toml":
                task_configs.append(target)

    if len(task_configs) != 1:
        raise ValueError("The Harbor archive must contain exactly one task.toml.")
    task_root = task_configs[0].parent
    required = (
        task_root / "instruction.md",
        task_root / "environment" / "Dockerfile",
        task_root / "tests" / "test.sh",
    )
    if any(not path.is_file() for path in required):
        raise ValueError("The Harbor archive is missing a required task file.")
    return task_root


def lint_harbor_archive(archive_path: Path):
    if not harbor_cli_command([]):
        raise RuntimeError(
            'Harbor CLI is not installed. Install the required release with: '
            'python -m pip install "harbor==0.25.*"'
        )

    with tempfile.TemporaryDirectory(prefix="codeforge_harbor_lint_") as temporary:
        task_root = _extract_task_archive(
            Path(archive_path).resolve(),
            Path(temporary),
        )
        command = harbor_cli_command(["lint", "--json", str(task_root)])
        try:
            result = run_bounded(
                command,
                timeout=120,
                cwd=Path(tempfile.gettempdir()),
            )
        except subprocess.TimeoutExpired as error:
            raise RuntimeError("Harbor lint exceeded its 120-second time limit.") from error
        except OSError as error:
            raise RuntimeError("Harbor lint could not be started.") from error

    return {
        "status": "passed" if result.returncode == 0 else "failed",
        "exit_code": result.returncode,
        "command": "harbor lint --json",
        "stdout": limit_output(result.stdout),
        "stderr": limit_output(result.stderr),
    }
