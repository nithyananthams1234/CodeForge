import ast
import hashlib
import json
import os
import re
import subprocess
import uuid
from pathlib import Path
from pathlib import PurePosixPath

from app.services.openrouter_service import (
    CANDIDATE_MAX_TOKENS,
    MODEL_NAME,
    OpenRouterResponseError,
    TASK_PACKAGE_MAX_TOKENS,
    client,
    completion_text,
    request_chat_completion,
)
from app.services.repository_analyzer import analyze_repository
from app.services.unified_test_runner import (
    detect_project_language,
    find_project_root,
)
from app.services.task_schema import validate_task_package as validate_task_schema
from app.services.source_privacy import (
    matches_exclusion,
    filter_repository_analysis_paths,
    normalize_excluded_paths,
    secret_categories,
    scan_file_secret_categories,
    sensitive_path_category,
)


IGNORED_DIRS = {
    ".codeforge-cache",
    ".codeforge-dependencies",
    ".git",
    ".idea",
    ".next",
    ".pytest_cache",
    ".venv",
    ".vscode",
    "__pycache__",
    "build",
    "coverage",
    "dist",
    "node_modules",
    "venv",
}

SOURCE_EXTENSIONS = {
    ".c",
    ".cc",
    ".cpp",
    ".cxx",
    ".css",
    ".cs",
    ".go",
    ".html",
    ".h",
    ".hh",
    ".hpp",
    ".hxx",
    ".java",
    ".js",
    ".mjs",
    ".cjs",
    ".jsx",
    ".kt",
    ".php",
    ".py",
    ".rb",
    ".rs",
    ".sql",
    ".ts",
    ".tsx",
}

try:
    MAX_PATCH_CORRECTION_ATTEMPTS = max(
        0,
        min(int(os.getenv("CODEFORGE_PATCH_CORRECTION_ATTEMPTS", "2")), 5),
    )
except (TypeError, ValueError):
    MAX_PATCH_CORRECTION_ATTEMPTS = 2
PATCH_CORRECTION_MAX_TOKENS = 6_000


def _read_model_json(
    system_prompt: str,
    user_prompt: str,
    max_tokens: int,
    *,
    operation: str = "task generation",
    budget_name: str = "CODEFORGE_AI_TASK_PACKAGE_MAX_TOKENS",
):
    response = request_chat_completion(
        client,
        operation=operation,
        model=MODEL_NAME,
        messages=[
            {"role": "system", "content": system_prompt},
            {"role": "user", "content": user_prompt},
        ],
        temperature=0.2,
        max_tokens=max_tokens,
        response_format={"type": "json_object"},
    )
    content = completion_text(
        response,
        operation=operation,
        budget_name=budget_name,
        max_tokens=max_tokens,
    )
    if content.startswith("```") or content.endswith("```"):
        raise OpenRouterResponseError(
            "The AI response used Markdown fences instead of raw JSON. "
            "Regenerate the task and check the configured model.",
            "openrouter_invalid_json_format",
        )
    try:
        value = json.loads(content)
    except json.JSONDecodeError as error:
        raise OpenRouterResponseError(
            "The AI response was not complete valid JSON. The response may have "
            "been truncated; review the model's finish reason and output limit.",
            "openrouter_invalid_json",
        ) from error
    if not isinstance(value, dict):
        raise OpenRouterResponseError(
            "The AI response must be a JSON object. Check the configured model "
            "and regenerate.",
            "openrouter_invalid_json_shape",
        )
    return value


def _included_files(repository_path: Path):
    for file_path in sorted(repository_path.rglob("*")):
        relative = file_path.relative_to(repository_path)
        if (
            file_path.is_file()
            and not file_path.is_symlink()
            and not any(part in IGNORED_DIRS for part in relative.parts)
        ):
            yield file_path, relative.as_posix()


def _project_relative_exclusions(project_root: str, exclusions):
    if project_root == ".":
        return tuple(exclusions)
    if matches_exclusion(project_root, exclusions):
        raise ValueError(
            "The selected exclusions remove the detected project root."
        )

    root_key = project_root.casefold().rstrip("/")
    prefix = root_key + "/"
    return tuple(
        excluded[len(prefix):]
        for excluded in exclusions
        if excluded.casefold().startswith(prefix)
    )


def _repository_relative_path(value, description):
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"{description} must be a non-empty repository-relative path.")
    normalized = PurePosixPath(value.replace("\\", "/"))
    path = normalized.as_posix()
    if (
        normalized.is_absolute()
        or ".." in normalized.parts
        or ":" in path
        or "\x00" in path
        or path in {"", "."}
    ):
        raise ValueError(f"{description} is unsafe: {value}")
    return path, normalized


def repository_identity(repository_path: Path):
    repository_path = Path(repository_path).resolve()
    project_root = find_project_root(repository_path).resolve()
    digest = hashlib.sha256()

    for file_path, relative_path in _included_files(repository_path):
        digest.update(relative_path.encode("utf-8"))
        digest.update(b"\0")
        with file_path.open("rb") as source:
            while True:
                chunk = source.read(1024 * 1024)
                if not chunk:
                    break
                digest.update(chunk)
        digest.update(b"\0")

    fingerprint = digest.hexdigest()
    revision = None
    if (repository_path / ".git").exists():
        try:
            result = subprocess.run(
                ["git", "-C", str(repository_path), "rev-parse", "HEAD"],
                capture_output=True,
                check=True,
                text=True,
                timeout=5,
            )
            revision = result.stdout.strip()
        except (OSError, subprocess.SubprocessError):
            revision = None

    return {
        "version": f"git:{revision}" if revision else f"snapshot:sha256:{fingerprint}",
        "snapshot_sha256": fingerprint,
        "project_root": project_root.relative_to(repository_path).as_posix()
        if project_root != repository_path
        else ".",
        "language": detect_project_language(project_root),
    }


def _dependencies(project_root: Path, excluded_paths=None):
    dependencies = []
    exclusions = normalize_excluded_paths(excluded_paths)
    package_json = project_root / "package.json"

    if package_json.is_file() and not matches_exclusion("package.json", exclusions):
        try:
            package_data = json.loads(package_json.read_text(encoding="utf-8"))
            for group in ("dependencies", "devDependencies"):
                        dependencies.extend(
                            f"{name}@{version}"
                            for name, version in package_data.get(group, {}).items()
                            if not secret_categories(f"{name}@{version}")
                        )
        except (OSError, json.JSONDecodeError, AttributeError):
            dependencies.append("package.json (could not parse)")

    dependency_files = (
        "requirements.txt", "requirements.lock", "pyproject.toml", "Pipfile",
        "package-lock.json", "pom.xml", "go.mod", "go.sum",
    )
    dependencies.extend(
        name
        for name in dependency_files
        if (project_root / name).is_file()
        and not matches_exclusion(name, exclusions)
    )

    return dependencies[:80]


def _source_symbols(file_name: str, content: str):
    symbols = []
    if file_name.endswith(".py"):
        try:
            tree = ast.parse(content)
        except SyntaxError:
            return symbols
        for node in ast.walk(tree):
            if isinstance(node, ast.ClassDef):
                kind = "class"
            elif isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                kind = "function"
            else:
                continue
            symbols.append(
                {
                    "name": node.name,
                    "kind": kind,
                    "line": node.lineno,
                    "end_line": getattr(node, "end_lineno", node.lineno),
                }
            )
        return sorted(symbols, key=lambda symbol: (symbol["line"], symbol["name"]))

    patterns = (
        ("class", r"\bclass\s+([A-Za-z_$][\w$]*)"),
        ("function", r"\bfunction\s+([A-Za-z_$][\w$]*)"),
        (
            "function",
            r"\b(?:const|let|var)\s+([A-Za-z_$][\w$]*)\s*=\s*(?:async\s*)?\(",
        ),
        ("function", r"\bfunc\s+(?:\([^)]*\)\s*)?([A-Za-z_]\w*)\s*\("),
        (
            "function",
            r"\b(?:public|private|protected|static|final|abstract|async|\s)+"
            r"[\w<>\[\],.?]+\s+([A-Za-z_]\w*)\s*\(",
        ),
    )
    for kind, pattern in patterns:
        for match in re.finditer(pattern, content):
            line = content.count("\n", 0, match.start()) + 1
            symbol = {
                "name": match.group(1),
                "kind": kind,
                "line": line,
                "end_line": line,
            }
            if symbol not in symbols:
                symbols.append(symbol)
    return sorted(symbols, key=lambda symbol: (symbol["line"], symbol["name"]))


RUNTIME_CONTRACTS = {
    "python": {
        "version": "3.12",
        "framework": "pytest",
        "feature_path": "test_codeforge_feature_{token}.py",
        "regression_path": "test_codeforge_regression_{token}.py",
        "commands": ["python -m pytest -q"],
    },
    "node": {
        "version": "22",
        "framework": "node:test",
        "feature_path": "codeforge_feature_{token}.test.js",
        "regression_path": "codeforge_regression_{token}.test.js",
        "commands": ["node --test"],
    },
    "java": {
        "version": "21",
        "framework": "Maven/JDK test harness",
        "feature_path": "src/test/java/CodeForgeFeature_{token}.java",
        "regression_path": "src/test/java/CodeForgeRegression_{token}.java",
        "commands": ["mvn -o -B -ntp test"],
    },
    "go": {
        "version": "1.24",
        "framework": "go test",
        "feature_path": "codeforge_feature_{token}_test.go",
        "regression_path": "codeforge_regression_{token}_test.go",
        "commands": ["go test ./..."],
    },
}


def _repository_context(repository_path: Path, excluded_paths=None):
    identity = repository_identity(repository_path)
    root = Path(repository_path).resolve() / identity["project_root"]
    exclusions = normalize_excluded_paths(excluded_paths)
    project_exclusions = _project_relative_exclusions(
        identity["project_root"],
        exclusions,
    )
    analysis = filter_repository_analysis_paths(
        analyze_repository(root),
        project_exclusions,
    )
    source_files = []
    omitted_files = []

    for file_path, relative_path in _included_files(root):
        if file_path.suffix.lower() not in SOURCE_EXTENSIONS:
            continue
        repository_relative_path = (
            relative_path
            if identity["project_root"] == "."
            else f"{identity['project_root']}/{relative_path}"
        )
        path_category = sensitive_path_category(repository_relative_path)
        if path_category:
            omitted_files.append(
                {"path": repository_relative_path, "category": path_category}
            )
            continue
        if matches_exclusion(repository_relative_path, exclusions):
            omitted_files.append(
                {"path": repository_relative_path, "category": "user_exclusion"}
            )
            continue
        try:
            content = file_path.read_text(encoding="utf-8")
            secret_categories_found = scan_file_secret_categories(file_path)
        except (OSError, UnicodeError):
            omitted_files.append(
                {"path": repository_relative_path, "category": "unreadable_file"}
            )
            continue
        content = content.replace("\x00", "")
        if secret_categories_found:
            omitted_files.append(
                {
                    "path": repository_relative_path,
                    "category": secret_categories_found[0],
                }
            )
            continue
        source_files.append(
            {
                "path": relative_path,
                "content": content[:5000],
                "symbols": _source_symbols(relative_path, content)[:80],
            }
        )
        if len(source_files) >= 20:
            break

    if not source_files:
        raise ValueError(
            "No eligible readable source files remain after applying privacy filters."
        )

    return {
        "repository": identity,
        "project_root": root,
        "analysis": analysis,
        "source_files": source_files,
        "dependencies": _dependencies(root, list(project_exclusions)),
        "omitted_files": omitted_files,
    }


def preview_task_source(repository_path: Path, excluded_paths=None):
    context = _repository_context(repository_path, excluded_paths)
    return {
        "repository": context["repository"],
        "files": [
            {"path": source["path"], "preview": source["content"]}
            for source in context["source_files"]
        ],
        "file_count": len(context["source_files"]),
        "max_files": 20,
        "max_characters_per_file": 5000,
        "omitted_files": context["omitted_files"],
    }


def _evidence_paths(value, project_root: Path):
    if not isinstance(value, list) or not value:
        raise ValueError("Each task needs at least one repository evidence file.")

    evidence = []
    for item in value:
        path = item.get("path") if isinstance(item, dict) else item
        normalized, normalized_path = _repository_relative_path(
            path,
            "Evidence path",
        )
        if not project_root.joinpath(*normalized_path.parts).is_file():
            raise ValueError(f"Evidence file does not exist: {normalized}")
        evidence.append(normalized)

    if not evidence:
        raise ValueError("The generated task did not cite any existing source files.")
    return list(dict.fromkeys(evidence))


def _verified_evidence(value, project_root: Path, source_files):
    paths = _evidence_paths(value, project_root)
    source_by_path = {source["path"]: source for source in source_files}
    details = []
    for item in value:
        path = item.get("path") if isinstance(item, dict) else item
        normalized = PurePosixPath(path.replace("\\", "/")).as_posix()
        if normalized not in source_by_path:
            raise ValueError(
                f"Evidence for {normalized} was not included in the reviewed source context."
            )
        if normalized not in paths or any(
            evidence["path"] == normalized for evidence in details
        ):
            continue
        requested = item.get("symbols", []) if isinstance(item, dict) else []
        if not isinstance(requested, list):
            raise ValueError(f"Evidence symbols for {normalized} must be a list.")
        if all(isinstance(symbol, dict) for symbol in requested):
            requested = [symbol.get("name") for symbol in requested]

        available = source_by_path.get(normalized, {}).get("symbols", [])
        by_name = {symbol["name"]: symbol for symbol in available}
        if any(not isinstance(name, str) or name not in by_name for name in requested):
            raise ValueError(
                f"Evidence for {normalized} references a function or class "
                "that was not found in the source."
            )
        selected = requested or list(by_name)
        details.append(
            {
                "path": normalized,
                "reason": (
                    str(item.get("reason", "")).strip()
                    if isinstance(item, dict)
                    else ""
                ),
                "symbols": [by_name[name] for name in selected],
            }
        )
    return details


def generate_task_candidates(repository_path: Path, excluded_paths=None):
    context = _repository_context(repository_path, excluded_paths)
    language = context["repository"]["language"]
    if language not in RUNTIME_CONTRACTS:
        raise ValueError(
            f"Task generation has no execution contract for detected language '{language}'."
        )
    if language == "java" and not (context["project_root"] / "pom.xml").is_file():
        raise ValueError("Java task validation currently requires a Maven pom.xml.")
    if language == "go" and not (context["project_root"] / "go.mod").is_file():
        raise ValueError("Go task validation currently requires a go.mod file.")

    prompt = f"""
Design exactly five substantively different feature-development tasks for an AI
coding evaluation. Use only behavior evidenced by the repository. Every task must
change a different observable behavior, rule, or interaction; rewording, renaming,
or changing only test data does not make a new task. Prefer additive user-visible
features over generic cleanup, and make the set meaningfully varied.

Return ONLY JSON with this shape:
{{
  "candidates": [
    {{
      "title": "short feature title",
      "problem": "the user or developer problem being solved",
      "why_here": "repository-specific reason this is a good feature",
      "existing_behavior_check": "why this behavior is not already implemented",
      "evidence": [{{
        "path": "existing/path.py",
        "reason": "observed code that grounds it",
        "symbols": ["existing_function_or_class"]
      }}],
      "expected_implementation_changes": ["specific repository change"],
      "testability": "how the behavior can be verified",
      "acceptance_criteria": ["observable, testable requirement"],
      "difficulty": "Easy|Medium|Hard",
      "distinctive_angle": "what makes this task more than a generic feature request"
    }}
  ]
}}

Requirements:
- Return exactly five usable candidates; all five must be distinct in behavior,
  not merely in title or wording.
- Do not propose bug fixes, defect corrections, or restoring behavior that is
  currently broken. Each task must add a capability or behavior absent from
  the starting repository.
- Every evidence path must be a real path from the supplied source files.
- Every named function or class must appear in that file's symbol inventory.
- Explain the concrete behavior that is missing and verify it against the supplied
  source; avoid proposing features already implemented. If an overlap is uncertain,
  state the risk in existing_behavior_check.
- Do not assume APIs, dependencies, or files that are not shown.
- Each task must be achievable as one focused change and have measurable acceptance criteria.
- State the expected implementation changes and how the behavior can be tested.
- Avoid security exploitation or tasks that require external services to validate.

REPOSITORY ANALYSIS:
{json.dumps(context["analysis"], ensure_ascii=False)}

PROJECT ROOT: {context["repository"]["project_root"]}
LANGUAGE: {language}
DEPENDENCIES: {json.dumps(context["dependencies"], ensure_ascii=False)}
SOURCE FILES:
{json.dumps(context["source_files"], ensure_ascii=False)}
"""
    response = _read_model_json(
        "You are a repository-grounded software task architect. Be precise and evidence-led.",
        prompt,
        CANDIDATE_MAX_TOKENS,
        operation="candidate generation",
        budget_name="CODEFORGE_AI_CANDIDATE_MAX_TOKENS",
    )
    candidates = response.get("candidates")
    if not isinstance(candidates, list) or not candidates:
        raise OpenRouterResponseError(
            "The AI returned no task candidates. Check the configured model and regenerate.",
            "openrouter_candidates_missing",
        )

    normalized = []
    seen_signatures = set()
    behavior_terms = []
    generic_terms = {
        "a", "an", "and", "are", "as", "at", "be", "by", "can", "for", "from",
        "in", "into", "is", "it", "of", "on", "or", "that", "the", "their",
        "this", "to", "with", "user", "users", "feature", "behavior", "support",
        "add", "new", "existing", "implement", "click", "command", "option",
        "value", "values", "function", "task", "test", "calculate", "calculator",
        "operation", "result", "results", "example", "input", "inputs",
    }
    for index, candidate in enumerate(candidates[:5], start=1):
        if not isinstance(candidate, dict):
            continue
        title = candidate.get("title")
        problem = candidate.get("problem")
        existing_behavior_check = candidate.get("existing_behavior_check")
        criteria = candidate.get("acceptance_criteria")
        changes = candidate.get("expected_implementation_changes")
        testability = candidate.get("testability")
        if (
            not isinstance(title, str)
            or not title.strip()
            or not isinstance(problem, str)
            or not problem.strip()
            or not isinstance(existing_behavior_check, str)
            or not existing_behavior_check.strip()
            or not isinstance(testability, str)
            or not testability.strip()
        ):
            continue
        if (
            not isinstance(criteria, list)
            or not criteria
            or any(not isinstance(item, str) or not item.strip() for item in criteria)
            or not isinstance(changes, list)
            or not changes
            or any(not isinstance(item, str) or not item.strip() for item in changes)
        ):
            continue
        signature = re.sub(r"\W+", " ", title.lower()).strip()
        if signature in seen_signatures:
            continue
        seen_signatures.add(signature)
        try:
            evidence_details = _verified_evidence(
                candidate.get("evidence"),
                context["project_root"],
                context["source_files"],
            )
        except ValueError as error:
            raise OpenRouterResponseError(
                "The AI cited source evidence that could not be verified against "
                "the reviewed repository context.",
                "openrouter_candidate_evidence_invalid",
            ) from error
        normalized.append(
            {
                "candidate_id": f"feature-{index}",
                "title": title.strip(),
                "problem": problem.strip(),
                "why_here": str(candidate.get("why_here", "")).strip(),
                "existing_behavior_check": existing_behavior_check.strip(),
                "evidence": [item["path"] for item in evidence_details],
                "evidence_details": evidence_details,
                "expected_implementation_changes": [
                    item.strip() for item in changes
                ],
                "testability": testability.strip(),
                "acceptance_criteria": [item.strip() for item in criteria],
                "difficulty": str(candidate.get("difficulty", "Medium")),
                "distinctive_angle": str(candidate.get("distinctive_angle", "")).strip(),
            }
        )
        behavior_text = " ".join(
            [
                problem,
                *changes,
                *criteria,
            ]
        ).lower()
        terms = set(re.findall(r"[a-z0-9_]+", behavior_text)) - generic_terms
        if len(terms) >= 4:
            for previous_terms in behavior_terms:
                overlap = len(terms & previous_terms) / min(
                    len(terms),
                    len(previous_terms),
                )
                if overlap >= 0.8:
                    raise OpenRouterResponseError(
                        "The AI returned overlapping task candidates. Regenerate "
                        "the five tasks with different observable behaviors.",
                        "openrouter_overlapping_candidates",
                    )
        behavior_terms.append(terms)

    if not normalized:
        raise OpenRouterResponseError(
            "The AI response contained no usable, evidence-backed tasks. Check "
            "the model output and regenerate.",
            "openrouter_candidates_invalid",
        )
    if len(normalized) != 5:
        raise OpenRouterResponseError(
            "The AI must return five distinct, evidence-backed feature tasks. "
            "Regenerate candidates and review the source preview.",
            "openrouter_candidates_incomplete",
        )

    return {
        "model": MODEL_NAME,
        "repository": context["repository"],
        "candidates": normalized,
    }


def generate_task_package(repository_path: Path, candidate: dict, excluded_paths=None):
    context = _repository_context(repository_path, excluded_paths)
    language = context["repository"]["language"]
    if language not in RUNTIME_CONTRACTS:
        raise ValueError(
            f"Task packages are not supported for detected language '{language}'."
        )
    if language == "java" and not (context["project_root"] / "pom.xml").is_file():
        raise ValueError("Java task validation currently requires a Maven pom.xml.")
    if language == "go" and not (context["project_root"] / "go.mod").is_file():
        raise ValueError("Go task validation currently requires a go.mod file.")

    if (
        not isinstance(candidate, dict)
        or not isinstance(candidate.get("title"), str)
        or not candidate["title"].strip()
    ):
        raise ValueError("Choose a generated task candidate first.")
    for field in (
        "problem",
        "existing_behavior_check",
        "testability",
        "distinctive_angle",
    ):
        value = candidate.get(field)
        if value is not None and not isinstance(value, str):
            raise ValueError(f"The selected candidate's {field} must be a string.")
    for field in ("expected_implementation_changes",):
        value = candidate.get(field)
        if value is not None and (
            not isinstance(value, list)
            or any(not isinstance(item, str) for item in value)
        ):
            raise ValueError(f"The selected candidate's {field} must be a list of strings.")
    candidate_evidence_details = _verified_evidence(
        candidate.get("evidence_details") or candidate.get("evidence"),
        context["project_root"],
        context["source_files"],
    )
    candidate_evidence = [item["path"] for item in candidate_evidence_details]

    task_id = str(uuid.uuid4())
    task_token = task_id.replace("-", "")[:10]
    runtime_contract = RUNTIME_CONTRACTS[language]
    feature_test_path = runtime_contract["feature_path"].format(token=task_token)
    regression_test_path = runtime_contract["regression_path"].format(token=task_token)

    prompt = f"""
Create one complete task package for a coding-agent benchmark using the repository and
the selected task below. Return ONLY one JSON object with exactly these fields:
{{
  "title": "string",
  "summary": "string",
  "problem_statement": "clear statement of the unmet user or developer need",
  "difficulty": "Easy|Medium|Hard",
  "requirements": ["clear implementation requirement"],
  "acceptance_criteria": ["measurable behavior"],
  "affected_files": ["existing or new repository-relative path"],
  "reference_patch": "complete unified git diff beginning with diff --git a/... b/...",
  "feature_test_code": "complete executable test file source",
  "regression_test_code": "complete executable test file source"
}}

Hard constraints:
- The patch must apply to the supplied starting repository without modifying task test files.
- The reference_patch must contain Git diff headers for every changed file:
  `diff --git a/relative/path b/relative/path`, followed by `--- a/...`,
  `+++ b/...`, and valid unified `@@` hunks. Do not return a GitHub suggestion
  patch, a bare `---`/`+++` diff, or prose instead of a Git patch.
- Create a real implementation, not pseudocode. Do not claim it was tested.
- Both test files must use only the repository's existing dependencies and standard runtime.
- The feature test must fail against the untouched repository because the requested behavior
  is absent, and pass after the reference patch is applied.
- The regression test must pass before and after the patch and assert existing behavior.
- A feature test is invalid if it only checks symbol presence, callability, or type.
  Invoke the requested behavior and compare its result or captured output to a
  concrete expected value. For Python, use an `assert actual == expected` or
  `self.assertEqual(actual, expected)` comparison; for output-buffer methods,
  assert the exact captured output after calling the method.
- Do not make a test pass by catching all exceptions or by checking implementation text.
- Python: use unittest and place imports relative to the project root.
- Return each test as raw Python source only; do not include Markdown fences,
  placeholder ellipses, incomplete lines, or escaped JSON sequences in the source.
- For Python generated source, every class, method, and string must be complete,
  syntactically valid Python. Before returning, mentally validate `ast.parse`.
- Node.js: use node:test and node:assert/strict; use imports relative to the project root.
- When a requested feature adds a new Python callable, import its existing module,
  retrieve the new callable with getattr(module, "new_name", None), and assert it
  is callable before invoking it. Do not import an absent symbol directly; the
  starting-version test must fail with an assertion, not ImportError or AttributeError.
- After checking that a new callable exists, assert concrete outputs for ordinary
  and meaningful edge-case inputs. The feature test must verify results, not only
  the callable's presence. Import the module and use the exact source-backed module
  path and function signature in both the test and patch.
- For Node.js, inspect a possibly new export from an existing module and assert its
  type before calling it; do not use a missing named import. Assert expected return
  values as well as export presence.
- Java/Maven: create standalone test classes with public static void main(String[] args)
  methods named CodeForgeFeature_{task_token} and CodeForgeRegression_{task_token}.
  Throw AssertionError for incorrect behavior; when probing an API intentionally absent
  from the starting version, convert NoSuchMethodException to AssertionError so the
  missing behavior is reported as a test failure rather than a harness error. Do not rely
  on JUnit being installed. Assert concrete outputs from the reflected method.
- Go: use the standard testing package. Name test functions
  TestCodeforgeFeature_{task_token} and TestCodeforgeRegression_{task_token}. Do not
  reference a new function absent from the starting package because that will fail
  compilation; choose observable missing behavior through an existing API. Use
  t.Errorf/t.Fatalf with an expected-versus-got message for failed comparisons.
- Keep each test focused on externally observable behavior and include meaningful edge cases.
- Do not modify dependency manifests or lockfiles.
- The feature tests will be saved as {feature_test_path}; regression tests as {regression_test_path}.
- The final package runner executes from the project root.

SELECTED TASK:
{json.dumps(candidate, ensure_ascii=False)}

PROJECT ROOT: {context["repository"]["project_root"]}
LANGUAGE: {language}
RUNTIME DEPENDENCIES: {json.dumps(context["dependencies"], ensure_ascii=False)}
REPOSITORY ANALYSIS:
{json.dumps(context["analysis"], ensure_ascii=False)}
SOURCE FILES:
{json.dumps(context["source_files"], ensure_ascii=False)}
"""
    response = _read_model_json(
        "You are a senior engineer producing patch-backed, executable benchmark tasks.",
        prompt,
        TASK_PACKAGE_MAX_TOKENS,
        operation="task-package generation",
        budget_name="CODEFORGE_AI_TASK_PACKAGE_MAX_TOKENS",
    )

    required_strings = (
        "title",
        "summary",
        "reference_patch",
        "feature_test_code",
        "regression_test_code",
    )
    for field in required_strings:
        if not isinstance(response.get(field), str) or not response[field].strip():
            raise OpenRouterResponseError(
                f"The AI task package is incomplete: {field} is missing.",
                "openrouter_task_package_incomplete",
            )

    for field in ("requirements", "acceptance_criteria", "affected_files"):
        values = response.get(field)
        if (
            not isinstance(values, list)
            or not values
            or any(not isinstance(item, str) or not item.strip() for item in values)
        ):
            raise OpenRouterResponseError(
                f"The AI task package is incomplete: {field} is missing.",
                "openrouter_task_package_incomplete",
            )
    affected_files = []
    for value in response["affected_files"]:
        try:
            normalized, _ = _repository_relative_path(value, "Affected file path")
        except ValueError as error:
            raise OpenRouterResponseError(
                "The AI task package contains an invalid affected-file path.",
                "openrouter_task_package_invalid_path",
            ) from error
        affected_files.append(normalized)
    if len(set(affected_files)) != len(affected_files):
        raise OpenRouterResponseError(
            "The AI task package contains duplicate affected-file paths.",
            "openrouter_task_package_duplicate_paths",
        )

    tests = {
        feature_test_path: response["feature_test_code"],
        regression_test_path: response["regression_test_code"],
    }
    if any(len(content) > 80_000 for content in tests.values()):
        raise OpenRouterResponseError(
            "The AI generated tests exceed the 80 KB task-package limit.",
            "openrouter_task_package_tests_too_large",
        )
    if any("```" in content for content in (*tests.values(), response["reference_patch"])):
        raise OpenRouterResponseError(
            "The AI included Markdown fences in source code or the reference patch.",
            "openrouter_task_package_markdown_fences",
        )

    problem_statement = response.get("problem_statement")
    if problem_statement is not None and not isinstance(problem_statement, str):
        raise OpenRouterResponseError(
            "The AI-generated problem statement must be text.",
            "openrouter_task_package_invalid_statement",
        )
    if problem_statement is not None and not problem_statement.strip():
        raise OpenRouterResponseError(
            "The AI-generated problem statement must not be empty.",
            "openrouter_task_package_invalid_statement",
        )
    candidate_problem = candidate.get("problem")
    if candidate_problem is not None and not isinstance(candidate_problem, str):
        raise ValueError("The selected candidate's problem must be a string.")

    project_root = context["project_root"]
    if any((project_root / name).exists() for name in tests):
        raise OpenRouterResponseError(
            "The generated task-test path already exists in the repository. "
            "Regenerate the package.",
            "openrouter_task_test_path_collision",
        )

    if not re.search(r"(?m)^diff --git a/.+ b/.+$", response["reference_patch"]):
        raise OpenRouterResponseError(
            "The AI reference implementation is not a valid unified Git patch.",
            "openrouter_task_package_invalid_patch",
        )

    task_package = {
        "schema_version": "codeforge.task.v1",
        "task_id": task_id,
        "repository": context["repository"],
        "runtime": {
            "language": language,
            "project_root": context["repository"]["project_root"],
            "version": runtime_contract["version"],
            "framework": runtime_contract["framework"],
            "dependencies": context["dependencies"],
        },
        "task": {
            "title": response["title"].strip(),
            "summary": response["summary"].strip(),
            "problem_statement": (
                problem_statement
                or candidate.get("problem")
                or response["summary"]
            ).strip(),
            "difficulty": response.get(
                "difficulty",
                candidate.get("difficulty", "Medium"),
            ),
            "requirements": [item.strip() for item in response["requirements"]],
            "acceptance_criteria": [
                item.strip() for item in response["acceptance_criteria"]
            ],
            "evidence": candidate_evidence,
            "evidence_details": candidate_evidence_details,
            "expected_implementation_changes": candidate.get(
                "expected_implementation_changes",
                [],
            ),
            "testability": candidate.get("testability", ""),
            "existing_behavior_check": candidate.get(
                "existing_behavior_check",
                "",
            ),
            "distinctive_angle": candidate.get("distinctive_angle", ""),
        },
        "implementation": {
            "patch_file": "reference.patch",
            "affected_files": affected_files,
        },
        "tests": {
            "feature_files": [feature_test_path],
            "regression_files": [regression_test_path],
            "feature_code": response["feature_test_code"],
            "regression_code": response["regression_test_code"],
            "commands": runtime_contract["commands"],
        },
        "reference_patch": response["reference_patch"],
        "model": MODEL_NAME,
    }
    try:
        task_package = validate_task_schema(task_package)
    except ValueError as error:
        raise OpenRouterResponseError(
            "The AI-generated task package failed the codeforge.task.v1 schema. "
            "Review the model output and regenerate.",
            "openrouter_task_package_schema_invalid",
        ) from error

    from app.services.task_validation import (
        ReferencePatchFormatError,
        _verify_patch,
    )

    project_root = context["project_root"]
    for correction_number in range(MAX_PATCH_CORRECTION_ATTEMPTS + 1):
        try:
            _verify_patch(project_root, task_package)
            break
        except ReferencePatchFormatError as error:
            if correction_number == MAX_PATCH_CORRECTION_ATTEMPTS:
                raise OpenRouterResponseError(
                    "The reference patch remained invalid after "
                    f"{MAX_PATCH_CORRECTION_ATTEMPTS} bounded correction attempts. "
                    f"Last deterministic diagnostic: {error}",
                    "openrouter_task_package_patch_correction_exhausted",
                ) from error
            attempt = correction_number + 1
            source_for_affected_files = [
                {
                    "path": source["path"],
                    "content": source["content"],
                }
                for source in context["source_files"]
                if source["path"] in affected_files
            ]
            correction_prompt = f"""
Repair only the reference patch for this generated coding task. Return ONLY a JSON
object with exactly one field, "reference_patch", containing a complete unified Git
diff. Do not change the task, tests, requirements, acceptance criteria, or affected
file list. The patch must apply to the supplied starting source and pass `git apply
--check`. Keep all changes within these declared affected files:
{json.dumps(affected_files, ensure_ascii=False)}

Deterministic validation diagnostic:
{error}

Task summary: {task_package["task"]["summary"]}
Requirements: {json.dumps(task_package["task"]["requirements"], ensure_ascii=False)}
Acceptance criteria: {json.dumps(task_package["task"]["acceptance_criteria"], ensure_ascii=False)}
Starting source for the affected files:
{json.dumps(source_for_affected_files, ensure_ascii=False)}

Invalid patch to repair:
{task_package["reference_patch"]}
"""
            correction = _read_model_json(
                "You are a precise unified-diff repairer. Correct only the reported "
                "patch defect; do not broaden the change.",
                correction_prompt,
                min(TASK_PACKAGE_MAX_TOKENS, PATCH_CORRECTION_MAX_TOKENS),
                operation=f"reference-patch correction {attempt}",
                budget_name="CODEFORGE_AI_TASK_PACKAGE_MAX_TOKENS",
            )
            if (
                set(correction) != {"reference_patch"}
                or not isinstance(correction.get("reference_patch"), str)
                or not correction["reference_patch"].strip()
                or "```" in correction["reference_patch"]
            ):
                raise OpenRouterResponseError(
                    "The AI patch-correction response must contain only a non-empty "
                    "raw `reference_patch` string.",
                    "openrouter_task_package_patch_correction_invalid",
                )
            task_package["reference_patch"] = correction["reference_patch"]
        except ValueError as error:
            raise OpenRouterResponseError(
                f"The generated task package failed deterministic validation: {error}",
                "openrouter_task_package_patch_invalid",
            ) from error

    from app.services.task_validation import preflight_generated_task_package

    for correction_number in range(MAX_PATCH_CORRECTION_ATTEMPTS + 1):
        try:
            preflight_generated_task_package(repository_path, task_package)
            return task_package
        except OpenRouterResponseError as error:
            if correction_number == MAX_PATCH_CORRECTION_ATTEMPTS:
                raise OpenRouterResponseError(
                    "The task package remained invalid after "
                    f"{MAX_PATCH_CORRECTION_ATTEMPTS} bounded preflight correction "
                    f"attempts. Last diagnostic: {error}",
                    "openrouter_task_package_preflight_correction_exhausted",
                ) from error
            attempt = correction_number + 1
            correction = _read_model_json(
                "You are a patch-and-test correction engineer. Preserve the task scope.",
                (
                    "Correct only the artifacts named below based on this exact preflight "
                    f"diagnostic: {error}\n"
                    "Return raw JSON with exactly these fields: reference_patch, "
                    "feature_test_code, regression_test_code.\n"
                    "The patch must contain complete valid Git diff headers and hunks.\n"
                    "The tests must be executable and behavioral; do not weaken assertions.\n"
                    "Starting source context:\n"
                    f"{json.dumps(context['source_files'], ensure_ascii=False)}\n"
                    "Previous patch:\n"
                    f"{task_package['reference_patch']}\n"
                    "Previous feature test:\n"
                    f"{task_package['tests']['feature_code']}\n"
                    "Previous regression test:\n"
                    f"{task_package['tests']['regression_code']}"
                ),
                min(TASK_PACKAGE_MAX_TOKENS, PATCH_CORRECTION_MAX_TOKENS),
                operation=f"task-preflight correction {attempt}",
                budget_name="CODEFORGE_AI_TASK_PACKAGE_MAX_TOKENS",
            )
            required_fields = (
                "reference_patch",
                "feature_test_code",
                "regression_test_code",
            )
            if any(
                not isinstance(correction.get(field), str)
                or not correction[field].strip()
                or "```" in correction[field]
                for field in required_fields
            ):
                raise OpenRouterResponseError(
                    "The preflight correction response is incomplete or contains "
                    "Markdown-fenced source.",
                    "openrouter_task_package_preflight_correction_invalid",
                ) from error
            task_package["reference_patch"] = correction["reference_patch"].strip()
            task_package["tests"]["feature_code"] = correction[
                "feature_test_code"
            ].strip()
            task_package["tests"]["regression_code"] = correction[
                "regression_test_code"
            ].strip()
            task_package = validate_task_schema(task_package)
