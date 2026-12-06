import re
from pathlib import Path, PurePosixPath


SENSITIVE_DIRECTORY_NAMES = {
    ".aws",
    ".azure",
    ".docker",
    ".gnupg",
    ".kube",
    ".ssh",
}

SENSITIVE_FILE_NAMES = {
    ".git-credentials",
    ".netrc",
    ".npmrc",
    ".pypirc",
    ".yarnrc",
    ".yarnrc.yml",
    "application_default_credentials.json",
    "auth.json",
    "client_secret.json",
    "credentials",
    "credentials.json",
    "credentials.yml",
    "credentials.yaml",
    "id_dsa",
    "id_ecdsa",
    "id_ed25519",
    "id_rsa",
    "oauth.json",
    "oauth2.json",
    "service-account.json",
    "service_account.json",
    "serviceaccount.json",
    "token.json",
    "secrets.json",
    "secrets.yaml",
    "secrets.yml",
    "secret.json",
    "secret.yaml",
    "secret.yml",
}

SECRET_PATTERNS = (
    (
        "private_key",
        re.compile(r"-----BEGIN (?:[A-Z0-9 ]+ )?PRIVATE KEY-----"),
    ),
    (
        "credential_url",
        re.compile(
            r"(?i)\b(?:https?|ftp)://[^\s:@/]{1,256}:[^\s@/]{1,256}@"
        ),
    ),
    (
        "aws_access_key",
        re.compile(r"\b(?:AKIA|ASIA)[0-9A-Z]{16}\b"),
    ),
    (
        "aws_secret_access_key",
        re.compile(
            r"(?i)\bAWS_SECRET_ACCESS_KEY\s*[:=]\s*['\"]?[A-Za-z0-9/+=]{32,}"
        ),
    ),
    (
        "github_token",
        re.compile(r"\bgh[pousr]_[A-Za-z0-9_]{20,}\b"),
    ),
    (
        "gitlab_token",
        re.compile(r"\bglpat-[A-Za-z0-9_-]{20,}\b"),
    ),
    (
        "npm_token",
        re.compile(r"\bnpm_[A-Za-z0-9]{36}\b"),
    ),
    (
        "slack_token",
        re.compile(r"\bxox[baprs]-[A-Za-z0-9-]{10,}\b"),
    ),
    (
        "stripe_secret_key",
        re.compile(r"\b(?:sk|rk)_(?:live|test)_[A-Za-z0-9]{16,}\b"),
    ),
    (
        "google_api_key",
        re.compile(r"\bAIza[0-9A-Za-z_-]{35}\b"),
    ),
    (
        "bearer_token",
        re.compile(r"(?i)\bauthorization\s*[:=]\s*bearer\s+[A-Za-z0-9._~+/-]{16,}"),
    ),
    (
        "secret_assignment",
        re.compile(
            r"""(?ix)
            \b[A-Z0-9_.-]*
            (?:API[_-]?KEY|SECRET(?:[_-]?(?:KEY|TOKEN))?|ACCESS[_-]?TOKEN|
               TOKEN|PASSWORD|PASSWD|CREDENTIALS?|AUTHORIZATION)
            [A-Z0-9_.-]*\s*[:=]\s*
            (?:
                ["'][^"'\r\n]{8,}["']
                |
                [A-Za-z0-9_./+=@-]{12,}
            )
            """
        ),
    ),
    (
        "jwt",
        re.compile(
            r"\beyJ[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}\b"
        ),
    ),
)


def normalize_excluded_paths(excluded_paths):
    if excluded_paths is None:
        return ()
    if not isinstance(excluded_paths, list) or len(excluded_paths) > 100:
        raise ValueError("Provide at most 100 repository-relative exclusion paths.")

    normalized = {}
    for path in excluded_paths:
        if not isinstance(path, str) or not path.strip():
            raise ValueError("Every exclusion must be a non-empty repository path.")
        value = path.strip().replace("\\", "/")
        parsed = PurePosixPath(value)
        if (
            parsed.is_absolute()
            or re.match(r"^[A-Za-z]:", value)
            or ".." in parsed.parts
            or any(character in value for character in "*?[]:")
            or "\x00" in value
        ):
            raise ValueError(f"Invalid exclusion path: {path}")
        value = parsed.as_posix().strip("/")
        if not value or value == ".":
            raise ValueError("Exclusion paths cannot refer to the repository root.")
        normalized[value.casefold()] = value
    return tuple(normalized.values())


def matches_exclusion(relative_path, excluded_paths):
    path = PurePosixPath(str(relative_path).replace("\\", "/")).as_posix()
    path_key = path.casefold()
    return any(
        path_key == excluded.casefold()
        or path_key.startswith(excluded.casefold().rstrip("/") + "/")
        for excluded in excluded_paths
    )


def filter_repository_analysis_paths(analysis, excluded_paths):
    visible_files = [
        path
        for path in analysis.get("file_structure", [])
        if isinstance(path, str)
        and not sensitive_path_category(path)
        and not matches_exclusion(path, excluded_paths)
    ]
    visible_folders = {
        part
        for path in visible_files
        for part in PurePosixPath(path).parts[:-1]
    }
    filtered = dict(analysis)
    filtered["file_structure"] = visible_files
    filtered["folder_names"] = sorted(visible_folders)
    filtered["important_files"] = [
        name
        for name in analysis.get("important_files", [])
        if not sensitive_path_category(name)
        and not matches_exclusion(name, excluded_paths)
    ]
    return filtered


def sensitive_path_category(relative_path):
    path = PurePosixPath(str(relative_path).replace("\\", "/"))
    parts = [part.casefold() for part in path.parts]
    basename = parts[-1] if parts else ""

    if any(part in SENSITIVE_DIRECTORY_NAMES for part in parts):
        return "credential_directory"
    if basename.startswith(".env"):
        return "environment_file"
    if basename in SENSITIVE_FILE_NAMES:
        return "credential_file"
    if basename.startswith("credentials."):
        return "credential_file"
    if basename.endswith(
        (
            ".pem",
            ".key",
            ".p12",
            ".pfx",
            ".keystore",
            ".ppk",
            ".tfstate",
            ".tfstate.backup",
            ".tfvars",
        )
    ):
        return "private_key_file"
    if basename in {"id_token", "oauth_token"}:
        return "credential_file"
    return None


def secret_categories(content):
    content = content.replace("\x00", "")
    findings = {
        category
        for category, pattern in SECRET_PATTERNS
        if pattern.search(content)
    }
    return sorted(findings)


def scan_stream_secret_categories(source):
    findings = set()
    overlap = ""
    while True:
        raw_chunk = source.read(64 * 1024)
        if not raw_chunk:
            break
        content = overlap + raw_chunk.decode("utf-8", errors="ignore")
        findings.update(secret_categories(content))
        overlap = content[-8192:]
    return sorted(findings)


def scan_file_secret_categories(path: Path):
    with Path(path).open("rb") as source:
        return scan_stream_secret_categories(source)


def safe_excerpt(path: Path, max_characters: int):
    with Path(path).open("r", encoding="utf-8", errors="ignore") as source:
        return source.read(max_characters).replace("\x00", "")
