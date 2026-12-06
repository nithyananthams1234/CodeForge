
import json
from pathlib import Path
from collections import Counter

IGNORED_DIRECTORIES = {
    ".git",
    "node_modules",
    "venv",
    ".venv",
    "__pycache__",
    ".idea",
    ".vscode",
    "dist",
    "build",
    ".next",
    "coverage",
}

LANGUAGE_EXTENSIONS = {
    ".py": "Python",
    ".js": "JavaScript",
    ".mjs": "JavaScript",
    ".cjs": "JavaScript",
    ".jsx": "React",
    ".ts": "TypeScript",
    ".tsx": "React/TypeScript",
    ".java": "Java",
    ".cpp": "C++",
    ".cc": "C++",
    ".cxx": "C++",
    ".c": "C",
    ".h": "C/C++",
    ".hpp": "C++",
    ".hh": "C++",
    ".hxx": "C++",
    ".cs": "C#",
    ".html": "HTML",
    ".css": "CSS",
    ".php": "PHP",
    ".go": "Go",
    ".rs": "Rust",
    ".kt": "Kotlin",
    ".rb": "Ruby",
    ".sql": "SQL",
    ".dart": "Dart",
    ".swift": "Swift",
}

IMPORTANT_FILES = {
    "package.json",
    "requirements.txt",
    "pyproject.toml",
    "Pipfile",
    "pom.xml",
    "build.gradle",
    "build.gradle.kts",
    "settings.gradle",
    "Cargo.toml",
    "go.mod",
    "Dockerfile",
    "docker-compose.yml",
    "docker-compose.yaml",
    "README.md",
    "manage.py",
    "app.py",
    "main.py",
    "index.html",
    "tsconfig.json",
    "vite.config.js",
    "vite.config.ts",
    "next.config.js",
    "next.config.ts",
    "AndroidManifest.xml",
}


def detect_project_types(root: Path, important_files: set) -> list:
    project_types = []

    if "package.json" in important_files:
        project_types.append("Node.js")

        package_file = root / "package.json"

        try:
            if package_file.stat().st_size <= 1_000_000:
                package_data = json.loads(
                    package_file.read_text(encoding="utf-8")
                )

                dependencies = {}
                dependencies.update(package_data.get("dependencies", {}))
                dependencies.update(package_data.get("devDependencies", {}))

                if "react" in dependencies:
                    project_types.append("React")

                if "vite" in dependencies:
                    project_types.append("Vite")

                if "next" in dependencies:
                    project_types.append("Next.js")

                if "express" in dependencies:
                    project_types.append("Express.js")

        except (OSError, json.JSONDecodeError, AttributeError, TypeError):
            pass

    if any(name in important_files for name in (
        "requirements.txt", "pyproject.toml", "Pipfile", "manage.py"
    )):
        project_types.append("Python")

    if "pom.xml" in important_files or any(
        name.startswith("build.gradle") for name in important_files
    ):
        project_types.append("Java / Gradle")

    if "Cargo.toml" in important_files:
        project_types.append("Rust")

    if "go.mod" in important_files:
        project_types.append("Go")

    if "AndroidManifest.xml" in important_files:
        project_types.append("Android")

    if "index.html" in important_files and not project_types:
        project_types.append("Static Web Project")

    if not project_types:
        project_types.append("General Software Project")

    return list(dict.fromkeys(project_types))


def analyze_repository(repository_path: Path) -> dict:
    if not repository_path.exists() or not repository_path.is_dir():
        raise FileNotFoundError("Repository folder was not found.")

    language_counts = Counter()
    important_files = set()
    folder_names = set()
    file_structure = []

    total_files = 0
    total_folders = 0

    for current_path, directories, files in __import__("os").walk(repository_path):
        # Do not inspect generated or dependency folders.
        directories[:] = [
            directory for directory in directories
            if directory not in IGNORED_DIRECTORIES
        ]

        current = Path(current_path)

        for directory in directories:
            total_folders += 1
            folder_names.add(directory)

        for filename in files:
            file_path = current / filename

            if file_path.is_symlink() or not file_path.is_file():
                continue

            total_files += 1
            relative_path = file_path.relative_to(repository_path).as_posix()

            if len(file_structure) < 100:
                file_structure.append(relative_path)

            extension = file_path.suffix.lower()

            if extension in LANGUAGE_EXTENSIONS:
                language_counts[LANGUAGE_EXTENSIONS[extension]] += 1

            if filename in IMPORTANT_FILES:
                important_files.add(filename)

    project_types = detect_project_types(repository_path, important_files)

    return {
        "total_files": total_files,
        "total_folders": total_folders,
        "languages": dict(language_counts.most_common()),
        "project_types": project_types,
        "important_files": sorted(important_files),
        "folder_names": sorted(folder_names),
        "file_structure": file_structure,
        "structure_note": (
            "Showing the first 100 files."
            if total_files > 100
            else "Showing all files."
        ),
    }
