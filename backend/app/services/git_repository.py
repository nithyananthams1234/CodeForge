import os
import re
import subprocess
from pathlib import Path
from urllib.parse import urlsplit, urlunsplit


COMMIT_PATTERN = re.compile(r"^(?:[0-9a-fA-F]{40}|[0-9a-fA-F]{64})$")
DEFAULT_ALLOWED_HOSTS = {"bitbucket.org", "github.com", "gitlab.com"}


def _allowed_hosts():
    configured = os.getenv("CODEFORGE_GIT_ALLOWED_HOSTS")
    if not configured:
        return DEFAULT_ALLOWED_HOSTS
    return {
        host.strip().lower().rstrip(".")
        for host in configured.split(",")
        if host.strip()
    }


def normalize_git_repository_url(repository_url):
    if not isinstance(repository_url, str) or len(repository_url) > 2048:
        raise ValueError("repository_url must be a valid HTTPS Git URL.")
    try:
        parsed = urlsplit(repository_url.strip())
        port = parsed.port
    except ValueError as error:
        raise ValueError("repository_url is not a valid HTTPS Git URL.") from error
    hostname = (parsed.hostname or "").lower().rstrip(".")
    if (
        parsed.scheme.lower() != "https"
        or not hostname
        or hostname not in _allowed_hosts()
        or parsed.username is not None
        or parsed.password is not None
        or port not in (None, 443)
        or parsed.query
        or parsed.fragment
        or not parsed.path.strip("/")
        or "\\" in parsed.path
        or any(ord(character) < 32 for character in repository_url)
    ):
        raise ValueError(
            "Use an HTTPS Git URL on an allowed host without embedded credentials."
        )

    path_parts = parsed.path.strip("/").split("/")
    if any(part in {"", ".", ".."} for part in path_parts):
        raise ValueError("repository_url contains an invalid repository path.")

    normalized_path = "/" + "/".join(path_parts)
    if normalized_path.endswith(".git.git"):
        raise ValueError("repository_url has an invalid Git suffix.")
    if not normalized_path.endswith(".git"):
        normalized_path += ".git"
    return urlunsplit(("https", hostname, normalized_path, "", ""))


def _git_environment():
    environment = {
        key: value
        for key, value in os.environ.items()
        if not key.startswith("GIT_")
    }
    environment.update(
        {
            "GIT_CONFIG_GLOBAL": os.devnull,
            "GIT_CONFIG_NOSYSTEM": "1",
            "GIT_LFS_SKIP_SMUDGE": "1",
            "GIT_TERMINAL_PROMPT": "0",
            "GIT_CONFIG_COUNT": "1",
            "GIT_CONFIG_KEY_0": "http.followRedirects",
            "GIT_CONFIG_VALUE_0": "false",
        }
    )
    return environment


def clone_git_repository(repository_url, commit, destination: Path):
    normalized_url = normalize_git_repository_url(repository_url)
    if not isinstance(commit, str) or not COMMIT_PATTERN.fullmatch(commit):
        raise ValueError("commit must be a full 40- or 64-character Git commit hash.")

    destination = Path(destination).resolve()
    if destination.exists():
        raise ValueError("The destination for the Git clone already exists.")

    commands = (
        [
            "git",
            "clone",
            "--no-checkout",
            "--filter=blob:none",
            "--no-tags",
            "--depth=1",
            normalized_url,
            str(destination),
        ],
        ["git", "-C", str(destination), "fetch", "--depth=1", "origin", commit],
        ["git", "-C", str(destination), "checkout", "--detach", "FETCH_HEAD"],
        ["git", "-C", str(destination), "rev-parse", "HEAD"],
    )
    environment = _git_environment()
    for command in commands:
        timeout = 180 if command[1] == "clone" else 60
        try:
            result = subprocess.run(
                command,
                capture_output=True,
                text=True,
                timeout=timeout,
                check=False,
                env=environment,
            )
        except (OSError, subprocess.SubprocessError) as error:
            raise RuntimeError(
                f"Unable to import the requested Git repository: {type(error).__name__}."
            ) from error
        if result.returncode:
            raise ValueError(
                "Unable to check out the requested Git commit. Verify the URL and "
                "that the commit is reachable from the remote."
            )

    actual_commit = result.stdout.strip().lower()
    expected_commit = commit.lower()
    if actual_commit != expected_commit:
        raise ValueError("Git checked out a different commit than the requested baseline.")

    return {
        "repository_url": normalized_url,
        "base_commit": actual_commit,
        "filename": Path(urlsplit(normalized_url).path).stem,
    }
