
import os
from pathlib import Path

from app.services.openrouter_service import (
    MODEL_NAME,
    client,
    completion_text,
    request_chat_completion,
)
from app.services.repository_analyzer import analyze_repository
from app.services.source_privacy import (
    filter_repository_analysis_paths,
    matches_exclusion,
    normalize_excluded_paths,
    safe_excerpt,
    scan_file_secret_categories,
    sensitive_path_category,
)


IGNORED_DIRS = {
    ".codeforge-cache", ".codeforge-dependencies",
    ".git", "node_modules", "venv", ".venv",
    "__pycache__", ".idea", ".vscode",
    "dist", "build", ".next", "coverage"
}

ALLOWED_EXTENSIONS = {
    ".py", ".js", ".jsx", ".ts", ".tsx",
    ".java", ".cpp", ".c", ".cs", ".html",
    ".css", ".php", ".go", ".rs", ".kt",
    ".rb", ".sql"
}

MAX_FILES = 15
MAX_CHARS_PER_FILE = 4000


def collect_source_code(repository_path: Path, excluded_paths=None):
    source_files = []
    exclusions = normalize_excluded_paths(excluded_paths)
    repository_path = Path(repository_path).resolve()

    for root, dirs, files in os.walk(repository_path):
        relative_directory = Path(root).relative_to(repository_path).as_posix()
        dirs[:] = [
            folder for folder in dirs
            if folder not in IGNORED_DIRS
            and not sensitive_path_category(
                (Path(relative_directory) / folder).as_posix()
            )
            and not matches_exclusion(
                (Path(relative_directory) / folder).as_posix(),
                exclusions,
            )
        ]

        for filename in files:
            file_path = Path(root) / filename

            if file_path.suffix.lower() not in ALLOWED_EXTENSIONS:
                continue
            relative_path = file_path.relative_to(repository_path).as_posix()
            if (
                sensitive_path_category(relative_path)
                or matches_exclusion(relative_path, exclusions)
            ):
                continue

            if len(source_files) >= MAX_FILES:
                break

            try:
                if scan_file_secret_categories(file_path):
                    continue
                content = safe_excerpt(file_path, MAX_CHARS_PER_FILE)

                source_files.append(
                    f"\nFILE: {relative_path}\n{content}"
                )

            except (OSError, UnicodeError):
                continue

        if len(source_files) >= MAX_FILES:
            break

    return "\n".join(source_files)


def generate_challenge_ideas(repository_path: Path, excluded_paths=None):

    exclusions = normalize_excluded_paths(excluded_paths)
    repository_analysis = filter_repository_analysis_paths(
        analyze_repository(repository_path),
        exclusions,
    )

    source_code = collect_source_code(repository_path, excluded_paths)

    if not source_code.strip():
        raise RuntimeError(
            "No supported source-code files were found."
        )

    prompt = f"""
You are an expert software engineer and coding challenge designer.

Your task is to examine an existing software repository and
identify realistic coding challenges that developers can solve.

REPOSITORY SUMMARY:
{repository_analysis}

SOURCE CODE:
{source_code}

Generate 3 to 5 useful coding challenge ideas.

Focus on:
1. Missing or incomplete features.
2. Potential bugs or weaknesses visible in the code.
3. Improvements to existing functionality.
4. Error handling and validation.
5. Security or performance improvements where supported by evidence.

IMPORTANT RULES:
- Do not invent features that are not relevant to this project.
- Do not claim a bug exists unless the provided code supports it.
- Clearly distinguish confirmed observations from possible improvements.
- Make each challenge practical and implementable.
- Do not provide a complete solution yet.

For every challenge, include:
- Challenge title
- Problem statement
- Why it is relevant to this repository
- Expected implementation
- Difficulty (Easy, Medium, or Hard)
- Relevant file paths

Return the result in clear, readable Markdown.
"""

    response = request_chat_completion(
        client,
        operation="legacy challenge candidate generation",
        model=MODEL_NAME,
        messages=[
            {
                "role": "system",
                "content": (
                    "You are CodeForge, an expert coding "
                    "challenge generation assistant."
                )
            },
            {
                "role": "user",
                "content": prompt
            }
        ],
        temperature=0.3,
        max_tokens=3000
    )

    result = completion_text(
        response,
        operation="legacy challenge candidates",
        budget_name="legacy challenge output limit",
        max_tokens=3000,
    )

    return {
        "model": MODEL_NAME,
        "repository_analysis": repository_analysis,
        "challenge_ideas": result
    }
