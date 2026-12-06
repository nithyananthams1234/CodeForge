from pathlib import Path


LANGUAGE_EXTENSIONS = {
    ".py": "python",
    ".js": "node",
    ".jsx": "node",
    ".mjs": "node",
    ".cjs": "node",
    ".ts": "node",
    ".tsx": "node",
    ".java": "java",
    ".c": "c",
    ".h": "c",
    ".cpp": "cpp",
    ".cc": "cpp",
    ".cxx": "cpp",
    ".hpp": "cpp",
    ".hh": "cpp",
    ".hxx": "cpp",
    ".cs": "csharp",
    ".go": "go",
    ".rs": "rust",
    ".php": "php",
    ".rb": "ruby",
    ".kt": "kotlin",
}

SUPPORTED_LANGUAGES = {
    "python",
    "node",
    "java",
    "c",
    "cpp",
    "csharp",
    "go",
    "rust",
    "php",
    "ruby",
    "kotlin",
}

IGNORED_DIRECTORIES = {
    ".git",
    ".next",
    ".pytest_cache",
    ".venv",
    "__pycache__",
    "build",
    "dist",
    "node_modules",
    "target",
    "venv",
}


def _has_source_file(root: Path, language: str):
    return any(
        file_path.is_file()
        and not file_path.is_symlink()
        and file_path.suffix.lower() in LANGUAGE_EXTENSIONS
        and LANGUAGE_EXTENSIONS[file_path.suffix.lower()] == language
        for file_path in root.iterdir()
    )


def detect_project_language(repository_path: Path):
    root = Path(repository_path)

    if (root / "package.json").is_file() or _has_source_file(root, "node"):
        return "node"
    if (root / "Cargo.toml").is_file() or _has_source_file(root, "rust"):
        return "rust"
    if (root / "go.mod").is_file() or _has_source_file(root, "go"):
        return "go"
    if (root / "composer.json").is_file() or _has_source_file(root, "php"):
        return "php"
    if (root / "Gemfile").is_file() or _has_source_file(root, "ruby"):
        return "ruby"
    if (
        any(root.glob("*.sln"))
        or any(root.glob("*.csproj"))
        or _has_source_file(root, "csharp")
    ):
        return "csharp"
    if (
        any(root.glob("*.kt"))
        or any(root.glob("*.kts"))
        or (root / "build.gradle.kts").is_file()
    ):
        return "kotlin"
    if (
        (root / "pom.xml").is_file()
        or (root / "build.gradle").is_file()
        or _has_source_file(root, "java")
    ):
        return "java"
    if (
        (root / "CMakeLists.txt").is_file()
        or (root / "Makefile").is_file()
        or _has_source_file(root, "cpp")
    ):
        return "cpp"
    if (
        (root / "requirements.txt").is_file()
        or (root / "pyproject.toml").is_file()
        or (root / "setup.py").is_file()
        or _has_source_file(root, "python")
    ):
        return "python"
    if _has_source_file(root, "c"):
        return "c"
    return "unknown"


def find_project_root(repository_path: Path):
    root = Path(repository_path)
    for current in (root, *root.rglob("*")):
        if not current.is_dir():
            continue
        relative = current.relative_to(root)
        if any(part in IGNORED_DIRECTORIES for part in relative.parts):
            continue
        if detect_project_language(current) != "unknown":
            return current
    return root
