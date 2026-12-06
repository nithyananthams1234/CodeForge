
import os
from pathlib import Path

from app.services.openrouter_service import (
    MODEL_NAME,
    client,
    completion_text,
    request_chat_completion,
)
from app.services.source_privacy import (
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
    ".java", ".cpp", ".c", ".cs", ".php",
    ".go", ".rs", ".kt", ".rb"
}


def collect_relevant_files(repository_path: Path, excluded_paths=None):
    files_content = []
    max_files = 12
    max_chars = 5000
    exclusions = normalize_excluded_paths(excluded_paths)
    repository_path = Path(repository_path).resolve()

    for root, dirs, filenames in os.walk(repository_path):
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

        for filename in filenames:
            file_path = Path(root) / filename

            if file_path.suffix.lower() not in ALLOWED_EXTENSIONS:
                continue
            relative_path = file_path.relative_to(repository_path).as_posix()
            if (
                sensitive_path_category(relative_path)
                or matches_exclusion(relative_path, exclusions)
            ):
                continue

            if len(files_content) >= max_files:
                break

            try:
                if scan_file_secret_categories(file_path):
                    continue
                content = safe_excerpt(file_path, max_chars)

                files_content.append(
                    f"\nFILE: {relative_path}\n"
                    f"{content}"
                )

            except OSError:
                continue

        if len(files_content) >= max_files:
            break

    return "\n".join(files_content)


def generate_reference_solution(
    repository_path: Path,
    challenge_description: str,
    excluded_paths=None,
):

    if not challenge_description.strip():
        raise ValueError("Challenge description is required.")

    source_code = collect_relevant_files(repository_path, excluded_paths)

    if not source_code.strip():
        raise RuntimeError("No relevant source files found.")

    prompt = f"""
You are an expert software engineer working on CodeForge.

Your task is to generate a reference solution for an existing
software repository.

CODING CHALLENGE:
{challenge_description}

EXISTING REPOSITORY SOURCE CODE:
{source_code}

INSTRUCTIONS:

1. Understand the existing code and its coding conventions.
2. Identify the relevant files that need modification.
3. Generate a reference implementation that solves the challenge.
4. Preserve existing functionality.
5. Avoid unrelated modifications.
6. Include appropriate input validation and error handling.
7. Do not invent functions, models or APIs that are not supported
   by the supplied source code.
8. If important source code is missing, clearly state what is
   missing instead of inventing an implementation.

OUTPUT FORMAT:

A. SOLUTION SUMMARY
Explain the proposed solution.

B. FILES TO MODIFY
List the relevant file paths.

C. REFERENCE IMPLEMENTATION
Provide complete proposed code for each modified file,
or a clearly labelled unified diff.

D. EXPLANATION
Explain the important changes.

E. ASSUMPTIONS
List any assumptions or missing information.

IMPORTANT:
Return readable Markdown.
Do not claim that the solution has been tested.
Do not execute or modify repository files.
"""

    response = request_chat_completion(
        client,
        operation="legacy reference-solution generation",
        model=MODEL_NAME,
        messages=[
            {
                "role": "system",
                "content": (
                    "You are a senior software engineer. "
                    "Generate careful, repository-aware reference solutions."
                )
            },
            {
                "role": "user",
                "content": prompt
            }
        ],
        temperature=0.2,
        max_tokens=5000
    )

    result = completion_text(
        response,
        operation="legacy reference solution",
        budget_name="legacy reference-solution output limit",
        max_tokens=5000,
    )

    return {
        "model": MODEL_NAME,
        "reference_solution": result
    }
