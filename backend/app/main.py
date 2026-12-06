
import os
import re
import hashlib
import logging
import sqlite3
import sys
import threading
from contextlib import asynccontextmanager
from urllib.parse import unquote

from fastapi import Body, FastAPI, UploadFile, File, HTTPException, Request
from fastapi.encoders import jsonable_encoder
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from pathlib import Path, PurePosixPath
from zipfile import ZipFile, BadZipFile
from uuid import uuid4
from uuid import UUID
from app.services.repository_analyzer import analyze_repository
from app.services.challenge_generator import generate_challenge_ideas
from app.services.openrouter_service import (
    AIProviderError,
    runtime_environment_details,
    test_ai_connection as test_ai_provider_connection,
)
from app.services.docker_health import inspect_docker_readiness
from app.services.challenge_builder import build_complete_challenge
from app.services.reference_solution_generator import generate_reference_solution
from app.services.test_case_generator import generate_test_cases
from app.services.unified_test_runner import run_unified_tests
from app.services.mutation_engine import run_mutation_testing
from app.services.node_mutation_engine import run_node_mutation_testing
from app.services.quality_report_generator import generate_quality_report
from app.services.task_factory import (
    generate_task_candidates,
    generate_task_package,
    preview_task_source,
    repository_identity,
)
from app.services.demo_mode import (
    demo_candidate_batch,
    demo_task_package,
    is_demo_repository,
)
from app.services.task_validation import validate_task_package
from app.services.task_package_exporter import create_task_package_export
from app.services.harbor_task_exporter import create_harbor_task_export
from app.services.harbor_task_linter import harbor_cli_command, lint_harbor_archive
from app.services.file_cleanup import remove_tree
from app.services.git_repository import clone_git_repository
from app.services.task_approval_store import (
    clear_repository_approvals,
    get_validation_approval,
    save_validation_approval,
)
from app.services.auth_store import (
    LOCAL_USER_ID,
    auth_mode,
    auth_secret,
    authenticate_user,
    create_access_token,
    create_user,
    delete_resource_owner,
    owns_resource,
    registration_enabled,
    set_resource_owner,
    verify_access_token,
)
from app.services.retention import (
    cleanup_expired_resources,
    configured_retention_days,
)
from app.services.usage_store import consume_usage
from app.services.task_schema import TASK_PACKAGE_JSON_SCHEMA
from fastapi.responses import FileResponse, JSONResponse
from starlette.exceptions import HTTPException as StarletteHTTPException

import shutil
import stat
import subprocess

logger = logging.getLogger("codeforge.api")


class SafeHTTPException(HTTPException):
    def __init__(self, status_code: int, detail: str, error_code: str):
        super().__init__(status_code=status_code, detail=detail)
        self.error_code = error_code


def _safe_openrouter_error(error: AIProviderError):
    return SafeHTTPException(
        status_code=error.status_code,
        detail=str(error),
        error_code=error.error_code,
    )


@asynccontextmanager
async def lifespan(_app):
    runtime = runtime_environment_details()
    logger.info(
        "backend_runtime_diagnostics",
        extra={
            "event": "backend_runtime_diagnostics",
            "python_executable": sys.executable,
            **runtime,
        },
    )
    if not runtime["openai_sdk_available"]:
        logger.warning(
            "openai_sdk_missing",
            extra={"event": "openai_sdk_missing"},
        )
    retention_days = configured_retention_days()
    if retention_days:
        result = cleanup_expired_resources(
            UPLOAD_DIR,
            EXPORT_DIR,
            retention_days,
        )
        logger.info(
            "expired_resources_removed",
            extra={"event": "expired_resources_removed", **result},
        )
    yield


app = FastAPI(
    title="CodeForge Task Factory",
    description="Evidence-locked feature task generation and validation.",
    version="1.0.0",
    lifespan=lifespan,
)

PUBLIC_PATHS = {
    "/",
    "/api/health",
    "/api/task-factory/schema",
    "/api/auth/login",
    "/api/auth/register",
    "/openapi.json",
    "/docs",
    "/docs/oauth2-redirect",
    "/redoc",
}
REPOSITORY_RESOURCE_PATH = re.compile(r"^/api/repository/([^/]+)(?:/|$)")
EXPORT_RESOURCE_PATH = re.compile(r"^/api/exports/([^/]+)(?:/download)?$")
def _positive_limit(environment_name, default, maximum=2**40):
    try:
        value = int(os.getenv(environment_name, str(default)))
    except ValueError as error:
        raise ValueError(f"{environment_name} must be an integer.") from error
    if not 1 <= value <= maximum:
        raise ValueError(f"{environment_name} must be between 1 and {maximum}.")
    return value


MAX_ZIP_SIZE = _positive_limit("CODEFORGE_MAX_UPLOAD_BYTES", 50 * 1024 * 1024)
MAX_EXTRACTED_SIZE = _positive_limit(
    "CODEFORGE_MAX_EXTRACTED_BYTES",
    200 * 1024 * 1024,
)
MAX_FILES = _positive_limit("CODEFORGE_MAX_FILES", 5000)
MAX_EXTRACTION_DEPTH = _positive_limit("CODEFORGE_MAX_EXTRACTION_DEPTH", 32, 256)
MAX_INDIVIDUAL_FILE_SIZE = _positive_limit(
    "CODEFORGE_MAX_INDIVIDUAL_FILE_BYTES",
    100 * 1024 * 1024,
)
MAX_COMPRESSION_RATIO = _positive_limit(
    "CODEFORGE_MAX_COMPRESSION_RATIO",
    200,
)
AI_REQUESTS_PER_MINUTE = _positive_limit("CODEFORGE_AI_PER_MINUTE_LIMIT", 5)
AI_REQUESTS_PER_DAY = _positive_limit("CODEFORGE_AI_PER_DAY_LIMIT", 100)
UPLOADS_PER_HOUR = _positive_limit("CODEFORGE_UPLOADS_PER_HOUR", 10)
UPLOADS_PER_DAY = _positive_limit("CODEFORGE_UPLOADS_PER_DAY", 30)
EXPORTS_PER_HOUR = _positive_limit("CODEFORGE_EXPORTS_PER_HOUR", 10)
EXPORTS_PER_DAY = _positive_limit("CODEFORGE_EXPORTS_PER_DAY", 50)
MAX_CONCURRENT_JOBS = _positive_limit("CODEFORGE_MAX_CONCURRENT_JOBS", 2, 128)
MAX_CONCURRENT_UPLOADS = _positive_limit("CODEFORGE_MAX_CONCURRENT_UPLOADS", 2, 128)
MAX_CONCURRENT_EXPORTS = _positive_limit("CODEFORGE_MAX_CONCURRENT_EXPORTS", 2, 128)
_JOB_SEMAPHORE = threading.BoundedSemaphore(MAX_CONCURRENT_JOBS)
_UPLOAD_SEMAPHORE = threading.BoundedSemaphore(MAX_CONCURRENT_UPLOADS)
_EXPORT_SEMAPHORE = threading.BoundedSemaphore(MAX_CONCURRENT_EXPORTS)


def _request_category(path):
    if path in {
        "/api/repository/upload",
        "/api/repository/clone",
    }:
        return "upload", UPLOADS_PER_HOUR, 60 * 60, UPLOADS_PER_DAY
    if path == "/api/ai/test":
        return "ai", AI_REQUESTS_PER_MINUTE, 60, AI_REQUESTS_PER_DAY
    if path.endswith(("/task-factory/export", "/task-factory/export-harbor")):
        return "export", EXPORTS_PER_HOUR, 60 * 60, EXPORTS_PER_DAY
    if path in {"/api/auth/login", "/api/auth/register"}:
        return "auth", 10, 60, 100
    return None


def _request_semaphore(path):
    if path in {
        "/api/repository/upload",
        "/api/repository/clone",
    }:
        return _UPLOAD_SEMAPHORE, "Upload capacity is busy. Retry shortly."
    if path.endswith(("/task-factory/export", "/task-factory/export-harbor")):
        return _EXPORT_SEMAPHORE, "Export capacity is busy. Retry shortly."
    if (
        path.endswith("/task-factory/validate")
        or path.endswith("/run-tests")
        or path.endswith("/mutation-test")
        or path.endswith("/node-mutation-test")
        or path.endswith("/harbor-lint")
    ):
        return _JOB_SEMAPHORE, "All test execution slots are busy. Retry shortly."
    return None, None


def _request_subject(request):
    user_id = getattr(request.state, "user_id", None)
    if user_id:
        return user_id
    remote_host = request.client.host if request.client else "unknown"
    digest = hashlib.sha256(remote_host.encode("utf-8")).hexdigest()[:32]
    return f"anonymous:{digest}"


def _http_error_code(status_code):
    return {
        400: "bad_request",
        401: "unauthorized",
        403: "forbidden",
        404: "not_found",
        409: "conflict",
        410: "gone",
        413: "payload_too_large",
        415: "unsupported_media_type",
        422: "validation_error",
        502: "upstream_error",
        503: "service_unavailable",
        500: "internal_error",
        429: "too_many_requests",
    }.get(status_code, "http_error")


@app.exception_handler(StarletteHTTPException)
async def handle_http_error(_, error):
    status_code = error.status_code
    if status_code >= 500:
        logger.error(
            "http_server_error",
            extra={
                "event": "http_server_error",
                "status_code": status_code,
                "exception_type": type(error).__name__,
                "error_code": getattr(error, "error_code", None),
            },
        )
        detail = (
            error.detail
            if isinstance(error, SafeHTTPException)
            else "The server could not complete the request."
        )
    else:
        detail = error.detail
    message = detail if isinstance(detail, str) else "The request could not be completed."
    return JSONResponse(
        status_code=status_code,
        content=jsonable_encoder(
            {
                "success": False,
                "message": message,
                "error_code": getattr(
                    error,
                    "error_code",
                    _http_error_code(error.status_code),
                ),
                "details": detail,
                "detail": detail,
            }
        ),
        headers=error.headers,
    )


@app.exception_handler(RequestValidationError)
async def handle_request_validation_error(_, error):
    details = [
        {
            "loc": item.get("loc", []),
            "location": item.get("loc", []),
            "msg": "Invalid value for this request field.",
            "message": "Invalid value for this request field.",
            "type": item.get("type", "validation_error"),
            "code": item.get("type", "validation_error"),
        }
        for item in error.errors()
    ]
    return JSONResponse(
        status_code=422,
        content=jsonable_encoder(
            {
                "success": False,
                "message": "Request validation failed. Check the request fields and types.",
                "error_code": "validation_error",
                "details": details,
                "detail": details,
            }
        ),
    )


def _auth_error(status_code, message, error_code):
    headers = {"WWW-Authenticate": "Bearer"} if status_code == 401 else None
    return JSONResponse(
        status_code=status_code,
        content={
            "success": False,
            "message": message,
            "error_code": error_code,
            "details": None,
            "detail": message,
        },
        headers=headers,
    )


async def _enforce_request_limits(request: Request, call_next):
    path = request.url.path
    category = _request_category(path)
    if category:
        category_name, window_limit, window_seconds, day_limit = category
        try:
            allowed, retry_after = consume_usage(
                _request_subject(request),
                category_name,
                window_limit,
                window_seconds,
                day_limit,
            )
        except sqlite3.Error:
            logger.error(
                "request_quota_store_unavailable",
                extra={"event": "request_quota_store_unavailable", "category": category_name},
            )
            return _auth_error(
                503,
                "Request capacity is temporarily unavailable.",
                "quota_store_unavailable",
            )
        if not allowed:
            logger.warning(
                "request_quota_exceeded",
                extra={"event": "request_quota_exceeded", "category": category_name},
            )
            return JSONResponse(
                status_code=429,
                content={
                    "success": False,
                    "message": f"{category_name.title()} request limit reached. Retry later.",
                    "error_code": "too_many_requests",
                    "details": None,
                    "detail": f"{category_name.title()} request limit reached. Retry later.",
                },
                headers={"Retry-After": str(retry_after)},
            )

    semaphore, busy_message = _request_semaphore(path)
    acquired = semaphore.acquire(blocking=False) if semaphore else False
    if semaphore and not acquired:
        return JSONResponse(
            status_code=429,
            content={
                "success": False,
                "message": busy_message,
                "error_code": "execution_capacity_reached",
                "details": None,
                "detail": busy_message,
            },
            headers={"Retry-After": "5"},
        )
    try:
        try:
            return await call_next(request)
        except Exception as error:
            logger.error(
                "unhandled_request_error",
                extra={
                    "event": "unhandled_request_error",
                    "endpoint_group": "/".join(
                        request.url.path.strip("/").split("/")[:2]
                    ),
                    "exception_type": type(error).__name__,
                },
            )
            return _auth_error(
                500,
                "An unexpected server error occurred.",
                "internal_error",
            )
    finally:
        if acquired:
            semaphore.release()


@app.middleware("http")
async def authenticate_requests(request: Request, call_next):
    path = request.url.path
    if request.method == "OPTIONS":
        return await call_next(request)
    try:
        mode = auth_mode()
    except ValueError:
        return _auth_error(
            503,
            "Authentication is misconfigured; check the backend configuration.",
            "auth_misconfigured",
        )

    if path in PUBLIC_PATHS and path not in {
        "/api/auth/login",
        "/api/auth/register",
    }:
        return await call_next(request)

    if mode == "local":
        request.state.user_id = LOCAL_USER_ID
        return await _enforce_request_limits(request, call_next)

    if path in {"/api/auth/login", "/api/auth/register"}:
        request.state.user_id = None
        return await _enforce_request_limits(request, call_next)

    try:
        secret = auth_secret()
    except ValueError:
        return _auth_error(
            503,
            "Authentication is unavailable; configure a signing secret.",
            "auth_unavailable",
        )

    authorization = request.headers.get("Authorization", "")
    scheme, separator, token = authorization.partition(" ")
    if not separator or scheme.lower() != "bearer" or not token.strip():
        return _auth_error(
            401,
            "Sign in to access this resource.",
            "authentication_required",
        )
    user = verify_access_token(token.strip(), secret=secret)
    if user is None:
        return _auth_error(
            401,
            "The access token is invalid or expired. Sign in again.",
            "invalid_token",
        )
    request.state.user_id = user["user_id"]

    repository_match = REPOSITORY_RESOURCE_PATH.match(path)
    if repository_match and repository_match.group(1) not in {"upload", "clone"}:
        if not owns_resource(
            "repository",
            repository_match.group(1),
            user["user_id"],
        ):
            return _auth_error(
                404,
                "Repository not found.",
                "not_found",
            )

    export_match = EXPORT_RESOURCE_PATH.match(path)
    if export_match and not owns_resource(
        "export",
        export_match.group(1),
        user["user_id"],
    ):
        return _auth_error(404, "Export not found.", "not_found")

    return await _enforce_request_limits(request, call_next)


app.add_middleware(
    CORSMiddleware,
    allow_origins=[
        origin.strip()
        for origin in os.getenv(
            "CODEFORGE_CORS_ORIGINS",
            "http://localhost:5173,http://127.0.0.1:5173,"
            "http://localhost:5174,http://127.0.0.1:5174",
        ).split(",")
        if origin.strip()
    ],
    allow_credentials=False,
    allow_methods=["*"],
    allow_headers=["*"],
)


UPLOAD_DIR = Path(__file__).resolve().parent.parent / "uploads"
UPLOAD_DIR.mkdir(parents=True, exist_ok=True)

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
}


@app.get("/")
def home():
    return {"success": True, "message": "Welcome to CodeForge!"}


@app.get("/api/health")
def health_check():
    mode = auth_mode()
    try:
        auth_secret()
        auth_configuration_valid = True
    except ValueError:
        auth_configuration_valid = mode == "local"

    docker = inspect_docker_readiness()

    harbor_command = harbor_cli_command(["--version"])
    harbor_version = None
    if harbor_command:
        try:
            result = subprocess.run(
                harbor_command,
                capture_output=True,
                text=True,
                timeout=3,
                check=False,
            )
            if result.returncode == 0:
                version_match = re.search(
                    r"\b(\d+\.\d+\.\d+)\b",
                    f"{result.stdout}\n{result.stderr}",
                )
                if version_match:
                    harbor_version = version_match.group(1)
        except (OSError, subprocess.SubprocessError):
            harbor_version = None

    runtime = runtime_environment_details()
    return {
        "success": True,
        "message": "CodeForge backend is working!",
        "docker_cli_available": docker["docker_cli_available"],
        "docker_desktop_installed": docker["docker_desktop_installed"],
        "docker_desktop_running": docker["docker_desktop_running"],
        "docker_engine_available": docker["docker_engine_available"],
        "docker_available": docker["docker_engine_available"],
        "docker_ready": docker["ready"],
        "docker_state": docker["state"],
        "docker_message": docker["message"],
        "docker_engine_version": docker["engine_version"],
        "docker_operating_system": docker["operating_system"],
        "docker_runner_images": docker["runner_images"],
        "docker_missing_runner_images": docker["missing_runner_images"],
        "harbor_cli_available": harbor_version is not None,
        "harbor_cli_version": harbor_version,
        "harbor_cli_compatible": bool(
            harbor_version and harbor_version.startswith("0.25.")
        ),
        "ai_configured": runtime["ai_configured"],
        "ai_sdk_available": runtime["openai_sdk_available"],
        "ai_provider": runtime["ai_provider"],
        "ai_model": runtime["ai_model"],
        "groq_key_configured": runtime["groq_key_configured"],
        "groq_model": runtime["groq_model"],
        "openrouter_key_configured": runtime["openrouter_key_configured"],
        "openrouter_fallback_configured": runtime[
            "openrouter_fallback_configured"
        ],
        "openrouter_model": runtime["openrouter_model"],
        "ai_generation_limits": runtime["generation_limits"],
        "python_version": runtime["python_version"],
        "python_executable": runtime["python_executable"],
        "python_environment": runtime["python_environment"],
        "virtual_environment_active": runtime["virtual_environment_active"],
        "auth_mode": mode,
        "authentication_required": mode == "required",
        "authentication_configured": auth_configuration_valid,
        "registration_enabled": mode == "required" and registration_enabled(),
    }


@app.post("/api/auth/register")
def register_api(payload: dict):
    if auth_mode() != "required":
        raise HTTPException(
            status_code=404,
            detail="Account registration is available only in authenticated mode.",
        )
    if not registration_enabled():
        raise HTTPException(
            status_code=403,
            detail="Account registration is disabled by the server.",
        )
    try:
        secret = auth_secret()
        user = create_user(payload.get("username"), payload.get("password"))
        token = create_access_token(user, secret=secret)
    except ValueError as error:
        if str(error) == "Username is already registered.":
            raise HTTPException(status_code=409, detail=str(error)) from error
        raise HTTPException(status_code=400, detail=str(error)) from error

    return {
        "success": True,
        "message": "Account created.",
        "user": user,
        "access_token": token,
        "token_type": "bearer",
    }


@app.post("/api/auth/login")
def login_api(payload: dict):
    if auth_mode() != "required":
        raise HTTPException(
            status_code=404,
            detail="Authentication is disabled in local-development mode.",
        )
    try:
        secret = auth_secret()
        user = authenticate_user(payload.get("username"), payload.get("password"))
    except ValueError:
        raise HTTPException(
            status_code=503,
            detail="Authentication is unavailable; check the backend configuration.",
        )
    if user is None:
        raise HTTPException(
            status_code=401,
            detail="Invalid username or password.",
        )
    return {
        "success": True,
        "message": "Signed in.",
        "user": user,
        "access_token": create_access_token(user, secret=secret),
        "token_type": "bearer",
    }


@app.get("/api/task-factory/schema")
def task_factory_schema_api():
    return TASK_PACKAGE_JSON_SCHEMA


def _validate_cloned_repository(repository_path: Path):
    file_count = 0
    total_size = 0
    root = repository_path.resolve()
    for path in repository_path.rglob("*"):
        relative = path.relative_to(repository_path)
        if ".git" in relative.parts:
            continue
        if len(relative.parts) > MAX_EXTRACTION_DEPTH:
            raise ValueError("The Git repository contains a path nested too deeply.")
        if path.is_symlink():
            raise ValueError("The Git repository contains an unsupported symbolic link.")
        if not path.is_file():
            continue
        if not path.resolve().is_relative_to(root):
            raise ValueError("The Git repository contains an unsafe file path.")
        file_count += 1
        total_size += path.stat().st_size
        if file_count > MAX_FILES:
            raise ValueError("The Git repository contains too many files.")
        if total_size > MAX_EXTRACTED_SIZE:
            raise HTTPException(
                status_code=413,
                detail="The Git repository is too large to import.",
            )
    return file_count


@app.post("/api/repository/clone")
def clone_repository_api(payload: dict, request: Request):
    repository_url = payload.get("repository_url")
    base_commit = payload.get("base_commit")
    repository_id = str(uuid4())
    repository_path = UPLOAD_DIR / repository_id

    try:
        provenance = clone_git_repository(
            repository_url,
            base_commit,
            repository_path,
        )
        file_count = _validate_cloned_repository(repository_path)
        identity = repository_identity(repository_path)
        user_id = getattr(getattr(request, "state", None), "user_id", LOCAL_USER_ID)
        if user_id != LOCAL_USER_ID and not set_resource_owner(
            "repository",
            repository_id,
            user_id,
        ):
            raise HTTPException(
                status_code=409,
                detail="Unable to assign the imported repository to this account.",
            )
        return {
            "success": True,
            "repository_id": repository_id,
            "filename": provenance["filename"],
            "repository_url": provenance["repository_url"],
            "base_commit": provenance["base_commit"],
            "file_count": file_count,
            "repository": identity,
        }
    except HTTPException:
        if repository_path.exists():
            remove_tree(repository_path)
        raise
    except ValueError as error:
        if repository_path.exists():
            remove_tree(repository_path)
        raise HTTPException(status_code=400, detail=str(error)) from error
    except RuntimeError as error:
        if repository_path.exists():
            remove_tree(repository_path)
        raise HTTPException(status_code=503, detail=str(error)) from error


def _require_ai_consent(payload):
    if not isinstance(payload, dict) or payload.get("source_consent") is not True:
        raise HTTPException(
            status_code=400,
            detail="Explicit consent is required before AI processing.",
        )


def _consume_ai_request(request):
    if request is None:
        return
    try:
        allowed, retry_after = consume_usage(
            _request_subject(request),
            "ai",
            AI_REQUESTS_PER_MINUTE,
            60,
            AI_REQUESTS_PER_DAY,
        )
    except sqlite3.Error:
        logger.error(
            "ai_quota_store_unavailable",
            extra={"event": "ai_quota_store_unavailable"},
        )
        raise HTTPException(
            status_code=503,
            detail="AI request capacity is temporarily unavailable.",
        )
    if not allowed:
        logger.warning(
            "ai_quota_exceeded",
            extra={"event": "ai_quota_exceeded"},
        )
        raise HTTPException(
            status_code=429,
            detail="AI request limit reached. Retry later.",
            headers={"Retry-After": str(retry_after)},
        )



@app.get("/api/ai/test")
def test_ai_connection():
    try:
        result = test_ai_provider_connection()

        return {
            "success": True,
            "message": f"{result['provider'].title()} API connected successfully.",
            "provider": result["provider"],
            "model": result["model"],
            "response": result["response"]
        }

    except AIProviderError as error:
        raise _safe_openrouter_error(error) from error

    except Exception as error:
        logger.error(
            "ai_connection_check_failed",
            extra={
                "event": "ai_connection_check_failed",
                "exception_type": type(error).__name__,
            },
        )

        raise HTTPException(
            status_code=502,
            detail=f"AI provider connection failed: {type(error).__name__}. Check the backend terminal."
        )


@app.get("/api/repository/{repository_id}/analyze")
def analyze_uploaded_repository(repository_id: str):
    # Check that the supplied ID is a valid UUID.
    try:
        UUID(repository_id)
    except ValueError:
        raise HTTPException(
            status_code=400,
            detail="Invalid repository ID."
        )

    repository_path = UPLOAD_DIR / repository_id

    if not repository_path.exists() or not repository_path.is_dir():
        raise HTTPException(
            status_code=404,
            detail="Repository not found. Upload a ZIP file first."
        )

    try:
        analysis = analyze_repository(repository_path)

        return {
            "success": True,
            "message": "Repository analysis completed.",
            "repository_id": repository_id,
            "analysis": analysis
        }

    except FileNotFoundError as error:
        raise HTTPException(
            status_code=404,
            detail="Repository content could not be read.",
        ) from error

    except Exception as error:
        raise HTTPException(
            status_code=500,
            detail=f"Repository analysis failed: {str(error)}"
        )


def _uploaded_repository(repository_id: str):
    try:
        normalized_id = str(UUID(repository_id))
    except ValueError as error:
        raise HTTPException(status_code=400, detail="Invalid repository ID.") from error

    repository_path = UPLOAD_DIR / normalized_id
    if not repository_path.is_dir():
        raise HTTPException(status_code=404, detail="Uploaded repository not found.")
    return normalized_id, repository_path


@app.post("/api/repository/{repository_id}/task-factory/source-preview")
def task_factory_source_preview_api(
    repository_id: str,
    payload: dict = Body(default={}),
):
    _, repository_path = _uploaded_repository(repository_id)
    try:
        return preview_task_source(repository_path, payload.get("excluded_paths"))
    except ValueError as error:
        raise HTTPException(status_code=400, detail=str(error)) from error


@app.post("/api/repository/{repository_id}/task-factory/candidates")
def task_factory_candidates_api(
    repository_id: str,
    payload: dict = Body(default={}),
    request: Request = None,
):
    _require_ai_consent(payload)
    _consume_ai_request(request)
    _, repository_path = _uploaded_repository(repository_id)
    try:
        if payload.get("demo_mode") == "deterministic":
            return demo_candidate_batch(repository_path)
        return generate_task_candidates(
            repository_path,
            excluded_paths=payload.get("excluded_paths"),
        )
    except AIProviderError as error:
        raise _safe_openrouter_error(error) from error
    except ValueError as error:
        raise HTTPException(status_code=400, detail=str(error)) from error
    except RuntimeError as error:
        raise HTTPException(status_code=503, detail=str(error)) from error
    except Exception as error:
        raise HTTPException(
            status_code=502,
            detail=f"Task candidate generation failed: {type(error).__name__}.",
        ) from error


@app.post("/api/repository/{repository_id}/task-factory/package")
def task_factory_package_api(
    repository_id: str,
    payload: dict = Body(default={}),
    request: Request = None,
):
    _require_ai_consent(payload)
    _consume_ai_request(request)
    _, repository_path = _uploaded_repository(repository_id)
    candidate = payload.get("candidate")
    try:
        if payload.get("demo_mode") == "deterministic":
            result = demo_task_package(repository_path, candidate)
            preflight_task_package = result["task_package"]
            from app.services.task_validation import preflight_generated_task_package

            preflight_generated_task_package(
                repository_path,
                preflight_task_package,
            )
            return result
        return {
            "task_package": generate_task_package(
                repository_path,
                candidate,
                excluded_paths=payload.get("excluded_paths"),
            ),
            "repository": repository_identity(repository_path),
        }
    except AIProviderError as error:
        raise _safe_openrouter_error(error) from error
    except ValueError as error:
        raise HTTPException(status_code=400, detail=str(error)) from error
    except RuntimeError as error:
        raise HTTPException(status_code=503, detail=str(error)) from error
    except Exception as error:
        raise HTTPException(
            status_code=502,
            detail=f"Task package generation failed: {type(error).__name__}.",
        ) from error


@app.post("/api/repository/{repository_id}/task-factory/validate")
def task_factory_validate_api(repository_id: str, payload: dict):
    normalized_id, repository_path = _uploaded_repository(repository_id)
    task_package = payload.get("task_package")
    if not isinstance(task_package, dict):
        raise HTTPException(status_code=400, detail="A task package is required.")
    include_mutation_evidence = payload.get("include_mutation_evidence", False)
    if not isinstance(include_mutation_evidence, bool):
        raise HTTPException(
            status_code=400,
            detail="include_mutation_evidence must be a boolean.",
        )

    try:
        report = validate_task_package(
            repository_path,
            task_package,
            include_mutation_evidence=include_mutation_evidence,
        )
        save_validation_approval(
            normalized_id,
            task_package,
            report["repository"]["snapshot_sha256"],
            report,
        )
        return report
    except ValueError as error:
        raise HTTPException(status_code=400, detail=str(error)) from error
    except RuntimeError as error:
        raise HTTPException(status_code=503, detail=str(error)) from error


@app.post("/api/repository/{repository_id}/task-factory/export")
def task_factory_export_api(
    repository_id: str,
    payload: dict = Body(default={}),
    request: Request = None,
):
    normalized_id, repository_path = _uploaded_repository(repository_id)
    task_package = payload.get("task_package")
    if not isinstance(task_package, dict):
        raise HTTPException(status_code=400, detail="A task package is required.")

    current_identity = repository_identity(repository_path)
    validation_report = get_validation_approval(
        normalized_id,
        task_package,
        current_identity["snapshot_sha256"],
    )
    if validation_report is None:
        raise HTTPException(
            status_code=409,
            detail="Validate this exact task package before exporting it.",
        )

    try:
        result = create_task_package_export(
            repository_path,
            task_package,
            validation_report,
            export_excluded_paths=payload.get("export_excluded_paths"),
        )
        user_id = getattr(
            getattr(request, "state", None),
            "user_id",
            LOCAL_USER_ID,
        )
        if user_id != LOCAL_USER_ID and not set_resource_owner(
            "export",
            result["filename"],
            user_id,
        ):
            (Path(__file__).resolve().parents[1] / "exports" / result["filename"]).unlink(
                missing_ok=True
            )
            raise HTTPException(
                status_code=409,
                detail="Unable to assign the exported package to this account.",
            )
        return {
            "message": "Validated task package exported successfully.",
            "export": result,
        }
    except ValueError as error:
        raise HTTPException(status_code=400, detail=str(error)) from error


@app.post("/api/repository/{repository_id}/task-factory/export-harbor")
def task_factory_harbor_export_api(
    repository_id: str,
    payload: dict = Body(default={}),
    request: Request = None,
):
    normalized_id, repository_path = _uploaded_repository(repository_id)
    task_package = payload.get("task_package")
    if not isinstance(task_package, dict):
        raise HTTPException(status_code=400, detail="A task package is required.")

    current_identity = repository_identity(repository_path)
    validation_report = get_validation_approval(
        normalized_id,
        task_package,
        current_identity["snapshot_sha256"],
    )
    if validation_report is None:
        raise HTTPException(
            status_code=409,
            detail="Validate this exact task package before exporting it for Harbor.",
        )

    try:
        result = create_harbor_task_export(
            repository_path,
            task_package,
            validation_report,
        )
        user_id = getattr(
            getattr(request, "state", None),
            "user_id",
            LOCAL_USER_ID,
        )
        if user_id != LOCAL_USER_ID and not set_resource_owner(
            "export",
            result["filename"],
            user_id,
        ):
            (Path(__file__).resolve().parents[1] / "exports" / result["filename"]).unlink(
                missing_ok=True
            )
            raise HTTPException(
                status_code=409,
                detail="Unable to assign the Harbor export to this account.",
            )
        return {
            "message": "Validated Harbor task exported successfully.",
            "export": result,
        }
    except ValueError as error:
        raise HTTPException(status_code=400, detail=str(error)) from error
    except RuntimeError as error:
        raise HTTPException(status_code=503, detail=str(error)) from error


@app.post("/api/repository/{repository_id}/task-factory/harbor-lint")
def task_factory_harbor_lint_api(repository_id: str, payload: dict = Body(default={})):
    normalized_id, repository_path = _uploaded_repository(repository_id)
    task_package = payload.get("task_package")
    if not isinstance(task_package, dict):
        raise HTTPException(status_code=400, detail="A task package is required.")

    try:
        task_id = str(UUID(task_package.get("task_id", "")))
    except (ValueError, TypeError) as error:
        raise HTTPException(status_code=400, detail="Invalid task ID.") from error

    current_identity = repository_identity(repository_path)
    validation_report = get_validation_approval(
        normalized_id,
        task_package,
        current_identity["snapshot_sha256"],
    )
    if validation_report is None:
        raise HTTPException(
            status_code=409,
            detail="Validate this exact task package before running Harbor lint.",
        )

    archive_path = EXPORT_DIR / f"harbor_task_{task_id}.zip"
    if not archive_path.is_file():
        raise HTTPException(
            status_code=404,
            detail="Export this validated task for Harbor before linting it.",
        )
    try:
        return lint_harbor_archive(archive_path)
    except ValueError as error:
        raise HTTPException(status_code=400, detail=str(error)) from error
    except RuntimeError as error:
        raise HTTPException(status_code=503, detail=str(error)) from error


@app.post("/api/repository/{repository_id}/export-challenge")
def export_challenge_api(repository_id: str):
    raise HTTPException(
        status_code=410,
        detail=(
            "Legacy challenge export is disabled because it cannot prove the "
            "codeforge.task.v1 validation approval. Use the validated task-factory export."
        ),
    )
    

@app.post("/api/repository/{repository_id}/quality-report")
def quality_report_api(repository_id: str, payload: dict):
    try:
        repository_uuid = str(UUID(repository_id))
    except ValueError:
        raise HTTPException(
            status_code=400,
            detail="Invalid repository ID."
        )

    repository_path = UPLOAD_DIR / repository_uuid

    if not repository_path.exists():
        raise HTTPException(
            status_code=404,
            detail="Repository not found."
        )

    required_fields = [
        "challenge_spec",
        "test_report",
        "mutation_report"
    ]

    for field in required_fields:
        if field not in payload:
            raise HTTPException(
                status_code=400,
                detail=f"Missing required field: {field}"
            )

    try:
        repository_analysis = analyze_repository(
            repository_path
        )

        report = generate_quality_report(
            repository_analysis=repository_analysis,
            challenge_spec=payload["challenge_spec"],
            test_report=payload["test_report"],
            mutation_report=payload["mutation_report"]
        )

        return {
            "success": True,
            "repository_id": repository_uuid,
            "message": "Challenge quality report generated successfully.",
            "quality_report": report
        }

    except ValueError as error:
        raise HTTPException(
            status_code=400,
            detail=str(error)
        )

    except Exception as error:
        raise HTTPException(
            status_code=500,
            detail=f"Quality report generation failed: {str(error)}"
        )


@app.post("/api/repository/{repository_id}/node-mutation-test")
def node_mutation_test_api(repository_id: str):
    try:
        repository_uuid = str(UUID(repository_id))
    except ValueError:
        raise HTTPException(
            status_code=400,
            detail="Invalid repository ID."
        )

    repository_path = UPLOAD_DIR / repository_uuid

    if not repository_path.exists():
        raise HTTPException(
            status_code=404,
            detail="Repository not found."
        )

    try:
        result = run_node_mutation_testing(repository_path)

        return {
            "success": bool(result.get("success", True)),
            "repository_id": repository_uuid,
            "message": "Node.js mutation testing completed.",
            "mutation_report": result
        }

    except ValueError as error:
        raise HTTPException(status_code=400, detail=str(error))

    except RuntimeError as error:
        raise HTTPException(status_code=500, detail=str(error))
    

@app.post("/api/repository/{repository_id}/run-tests")
def run_repository_tests_api(repository_id: str):

    try:
        repository_uuid = str(UUID(repository_id))
    except ValueError:
        raise HTTPException(
            status_code=400,
            detail="Invalid repository ID."
        )

    repository_path = UPLOAD_DIR / repository_uuid

    if not repository_path.exists():
        raise HTTPException(
            status_code=404,
            detail="Repository not found."
        )

    try:
        result = run_unified_tests(repository_path)

        return {
            "success": bool(result.get("success", False)),
            "repository_id": repository_uuid,
            "message": "Test execution completed.",
            "results": result
        }

    except ValueError as error:
        raise HTTPException(status_code=400, detail=str(error))

    except RuntimeError as error:
        raise HTTPException(status_code=500, detail=str(error))
    
@app.post("/api/challenges/generate-tests")
def generate_challenge_tests(data: dict, request: Request = None):
    _require_ai_consent(data)
    _consume_ai_request(request)

    challenge_description = data.get("challenge_description", "")

    if not isinstance(challenge_description, str) or not challenge_description.strip():
        raise HTTPException(
            status_code=400,
            detail="Challenge description is required."
        )

    try:
        result = generate_test_cases(challenge_description)

        return {
            "success": True,
            "message": "Test cases generated successfully.",
            "model": result["model"],
            "test_cases": result["test_cases"]
        }

    except ValueError as error:
        raise HTTPException(
            status_code=400,
            detail=str(error)
        )

    except AIProviderError as error:
        raise _safe_openrouter_error(error) from error

    except Exception as error:
        logger.error(
            "test_case_generation_failed",
            extra={
                "event": "test_case_generation_failed",
                "exception_type": type(error).__name__,
            },
        )

        raise HTTPException(
            status_code=502,
            detail=f"Test case generation failed: {type(error).__name__}. Check backend terminal."
        )

@app.post("/api/repository/{repository_id}/mutation-test")
def mutation_test_api(repository_id: str):

    # Validate repository ID
    try:
        repository_uuid = str(UUID(repository_id))
    except ValueError:
        raise HTTPException(
            status_code=400,
            detail="Invalid repository ID."
        )

    # Locate uploaded repository
    repository_path = UPLOAD_DIR / repository_uuid

    if not repository_path.exists():
        raise HTTPException(
            status_code=404,
            detail="Repository not found."
        )

    try:
        result = run_mutation_testing(repository_path)

        return {
            "success": bool(result.get("success", True)),
            "repository_id": repository_uuid,
            "message": "Mutation testing completed.",
            "mutation_report": result
        }

    except ValueError as error:
        raise HTTPException(
            status_code=400,
            detail=str(error)
        )

    except RuntimeError as error:
        raise HTTPException(
            status_code=500,
            detail=str(error)
        )

@app.post("/api/repository/{repository_id}/generate-challenges")
def generate_repository_challenges(
    repository_id: str,
    payload: dict = Body(default={}),
    request: Request = None,
):
    _require_ai_consent(payload)
    _consume_ai_request(request)

    # Validate repository ID
    try:
        UUID(repository_id)
    except ValueError:
        raise HTTPException(
            status_code=400,
            detail="Invalid repository ID."
        )

    # Locate uploaded repository
    repository_path = UPLOAD_DIR / repository_id

    if not repository_path.exists() or not repository_path.is_dir():
        raise HTTPException(
            status_code=404,
            detail="Uploaded repository not found."
        )

    try:
        result = generate_challenge_ideas(
            repository_path,
            excluded_paths=payload.get("excluded_paths"),
        )

        return {
            "success": True,
            "message": "Coding challenge ideas generated successfully.",
            "repository_id": repository_id,
            "model": result["model"],
            "challenge_ideas": result["challenge_ideas"]
        }

    except ValueError as error:
        raise HTTPException(status_code=400, detail=str(error)) from error

    except AIProviderError as error:
        raise _safe_openrouter_error(error) from error

    except RuntimeError as error:
        raise HTTPException(status_code=503, detail=str(error)) from error

    except Exception as error:
        raise HTTPException(
            status_code=502,
            detail=f"Challenge generation failed: {type(error).__name__}.",
        ) from error


@app.post("/api/repository/{repository_id}/generate-solution")
def generate_solution(
    repository_id: str,
    data: dict = Body(default={}),
    request: Request = None,
):
    _require_ai_consent(data)
    _consume_ai_request(request)

    try:
        UUID(repository_id)
    except ValueError:
        raise HTTPException(
            status_code=400,
            detail="Invalid repository ID."
        )

    repository_path = UPLOAD_DIR / repository_id

    if not repository_path.exists() or not repository_path.is_dir():
        raise HTTPException(
            status_code=404,
            detail="Uploaded repository not found."
        )

    challenge_description = data.get("challenge_description", "")

    if not isinstance(challenge_description, str) or not challenge_description.strip():
        raise HTTPException(
            status_code=400,
            detail="Challenge description is required."
        )

    try:
        result = generate_reference_solution(
            repository_path,
            challenge_description,
            excluded_paths=data.get("excluded_paths"),
        )

        return {
            "success": True,
            "message": "Reference solution generated successfully.",
            "repository_id": repository_id,
            "model": result["model"],
            "reference_solution": result["reference_solution"]
        }

    except ValueError as error:
        raise HTTPException(
            status_code=400,
            detail=str(error)
        ) from error

    except AIProviderError as error:
        raise _safe_openrouter_error(error) from error

    except RuntimeError as error:
        raise HTTPException(status_code=503, detail=str(error)) from error

    except Exception as error:
        raise HTTPException(
            status_code=502,
            detail=f"Reference solution generation failed: {type(error).__name__}.",
        ) from error


@app.post("/api/challenges/build")
def build_challenge(data: dict, request: Request = None):
    _require_ai_consent(data)
    _consume_ai_request(request)

    challenge_idea = data.get("challenge_idea", "")

    if not challenge_idea.strip():
        raise HTTPException(
            status_code=400,
            detail="Challenge idea is required."
        )

    try:
        result = build_complete_challenge(challenge_idea)

        return {
            "success": True,
            "message": "Complete coding challenge generated successfully.",
            "model": result["model"],
            "complete_challenge": result["complete_challenge"]
        }

    except ValueError as error:
        raise HTTPException(
            status_code=400,
            detail=str(error)
        )

    except AIProviderError as error:
        raise _safe_openrouter_error(error) from error

    except Exception as error:
        logger.error(
            "challenge_generation_failed",
            extra={
                "event": "challenge_generation_failed",
                "exception_type": type(error).__name__,
            },
        )

        raise HTTPException(
            status_code=502,
            detail=f"Challenge building failed: {type(error).__name__}. Check backend terminal."
        )


@app.post("/api/repository/upload")
async def upload_repository(request: Request, file: UploadFile = File(...)):
    if not file.filename or not file.filename.lower().endswith(".zip"):
        raise HTTPException(
            status_code=400,
            detail="Please upload a ZIP file."
        )

    repository_id = str(uuid4())
    repository_dir = UPLOAD_DIR / repository_id

    try:
        # Read the uploaded ZIP with a size limit.
        zip_bytes = await file.read(MAX_ZIP_SIZE + 1)

        if len(zip_bytes) > MAX_ZIP_SIZE:
            raise HTTPException(
                status_code=413,
                detail="ZIP file is too large. Maximum size is 50 MB."
            )

        from io import BytesIO

        try:
            archive = ZipFile(BytesIO(zip_bytes))
        except BadZipFile:
            raise HTTPException(
                status_code=400,
                detail="The uploaded file is not a valid ZIP archive."
            )

        with archive:
            entries = archive.infolist()

            if len(entries) > MAX_FILES:
                raise HTTPException(
                    status_code=400,
                    detail="The ZIP contains too many files."
                )

            total_size = 0
            seen_names = set()
            seen_casefold_names = set()
            for entry in entries:
                raw_name = entry.filename
                if not raw_name or "\x00" in raw_name:
                    raise HTTPException(
                        status_code=400,
                        detail="The ZIP contains an invalid or malicious filename.",
                    )
                if "\\" in raw_name:
                    raise HTTPException(
                        status_code=400,
                        detail="The ZIP contains an unsafe Windows path.",
                    )
                decoded_name = unquote(raw_name)
                if decoded_name != raw_name and (
                    "../" in decoded_name
                    or "..\\" in decoded_name
                    or "%2e" in decoded_name.lower()
                ):
                    raise HTTPException(
                        status_code=400,
                        detail="The ZIP contains an encoded unsafe path.",
                    )
                posix_path = PurePosixPath(decoded_name)
                if (
                    posix_path.is_absolute()
                    or ":" in decoded_name
                    or ".." in posix_path.parts
                ):
                    raise HTTPException(
                        status_code=400,
                        detail="The ZIP contains an unsafe file path.",
                    )
                casefold_name = decoded_name.rstrip("/").replace("/", "\\").casefold()
                if decoded_name in seen_names or casefold_name in seen_casefold_names:
                    raise HTTPException(
                        status_code=400,
                        detail="The ZIP contains duplicate or conflicting filenames.",
                    )
                seen_names.add(decoded_name)
                seen_casefold_names.add(casefold_name)
                if len(posix_path.parts) > MAX_EXTRACTION_DEPTH:
                    raise HTTPException(
                        status_code=400,
                        detail="The ZIP contains a path nested too deeply.",
                    )
                if entry.flag_bits & 0x1:
                    raise HTTPException(
                        status_code=400,
                        detail="Encrypted ZIP entries are not supported.",
                    )
                unix_mode = (entry.external_attr >> 16) & 0xFFFF
                if stat.S_ISLNK(unix_mode):
                    raise HTTPException(
                        status_code=400,
                        detail="The ZIP contains an unsupported symbolic link.",
                    )
                file_type = stat.S_IFMT(unix_mode)
                if file_type not in (0, stat.S_IFREG, stat.S_IFDIR):
                    raise HTTPException(
                        status_code=400,
                        detail="The ZIP contains an unsupported special file.",
                    )
                if entry.file_size > MAX_INDIVIDUAL_FILE_SIZE:
                    raise HTTPException(
                        status_code=413,
                        detail="One file in the ZIP is too large.",
                    )
                ratio = (
                    entry.file_size / entry.compress_size
                    if entry.compress_size
                    else 1
                )
                if entry.file_size > 1024 * 1024 and ratio > MAX_COMPRESSION_RATIO:
                    raise HTTPException(
                        status_code=400,
                        detail="The ZIP has an excessive compression ratio.",
                    )
                total_size += entry.file_size

            if total_size > MAX_EXTRACTED_SIZE:
                raise HTTPException(
                    status_code=413,
                    detail="The extracted repository is too large."
                )

            repository_dir.mkdir(parents=True, exist_ok=False)

            extracted_files = []
            language_counts = {}
            extracted_size = 0

            for entry in entries:
                # Ignore directory entries and common generated folders.
                parts = Path(entry.filename).parts

                if (
                    not parts
                    or entry.is_dir()
                    or any(part in {".git", "node_modules", "venv", "__pycache__"} for part in parts)
                ):
                    continue

                # Reject absolute paths and path traversal.
                relative_path = Path(entry.filename)

                if relative_path.is_absolute() or ".." in relative_path.parts:
                    raise HTTPException(
                        status_code=400,
                        detail="The ZIP contains an unsafe file path."
                    )
                if len(relative_path.parts) > MAX_EXTRACTION_DEPTH:
                    raise HTTPException(
                        status_code=400,
                        detail="The ZIP contains a path nested too deeply.",
                    )

                # Reject symbolic links.
                unix_mode = (entry.external_attr >> 16) & 0xFFFF
                if stat.S_ISLNK(unix_mode):
                    raise HTTPException(
                        status_code=400,
                        detail="The ZIP contains an unsupported symbolic link."
                    )

                destination = (repository_dir / relative_path).resolve()

                if not destination.is_relative_to(repository_dir.resolve()):
                    raise HTTPException(
                        status_code=400,
                        detail="The ZIP contains an unsafe file path."
                    )

                destination.parent.mkdir(parents=True, exist_ok=True)

                try:
                    with archive.open(entry) as source, destination.open("wb") as target:
                        while True:
                            chunk = source.read(1024 * 1024)
                            if not chunk:
                                break
                            extracted_size += len(chunk)
                            if extracted_size > MAX_EXTRACTED_SIZE:
                                raise HTTPException(
                                    status_code=413,
                                    detail="The extracted repository is too large.",
                                )
                            target.write(chunk)
                except RuntimeError as error:
                    raise HTTPException(
                        status_code=400,
                        detail="The ZIP contains an unsupported encrypted entry.",
                    ) from error
                except (BadZipFile, EOFError) as error:
                    raise HTTPException(
                        status_code=400,
                        detail="The uploaded ZIP is corrupt.",
                    ) from error

                extracted_files.append(entry.filename)

                extension = destination.suffix.lower()
                language = LANGUAGE_EXTENSIONS.get(extension)

                if language:
                    language_counts[language] = language_counts.get(language, 0) + 1

        user_id = getattr(request.state, "user_id", LOCAL_USER_ID)
        if user_id != LOCAL_USER_ID and not set_resource_owner(
            "repository",
            repository_id,
            user_id,
        ):
            raise HTTPException(
                status_code=409,
                detail="Unable to assign the uploaded repository to this account.",
            )

        return {
            "success": True,
            "message": "Repository uploaded and extracted successfully.",
            "repository_id": repository_id,
            "filename": Path(file.filename).name,
            "file_count": len(extracted_files),
            "languages": language_counts
        }

    except HTTPException:
        if repository_dir.exists():
            remove_tree(repository_dir)
        raise

    except Exception as error:
        if repository_dir.exists():
            remove_tree(repository_dir)
        raise HTTPException(
            status_code=500,
            detail=f"Upload failed: {str(error)}"
        )

    finally:
        await file.close()

from pathlib import Path

EXPORT_DIR = (
    Path(__file__).resolve().parent.parent
    / "exports"
)


@app.get("/api/exports/{filename}/download")
def download_challenge_package(filename: str):

    # Prevent directory traversal
    if (
        Path(filename).name != filename
        or not filename.endswith(".zip")
    ):
        raise HTTPException(
            status_code=400,
            detail="Invalid export filename."
        )

    file_path = EXPORT_DIR / filename

    if not file_path.exists() or not file_path.is_file():
        raise HTTPException(
            status_code=404,
            detail="Export package not found."
        )

    return FileResponse(
        path=file_path,
        filename=filename,
        media_type="application/zip"
    )


@app.delete("/api/exports/{filename}")
def delete_challenge_package(filename: str):
    if Path(filename).name != filename or not filename.endswith(".zip"):
        raise HTTPException(status_code=400, detail="Invalid export filename.")

    file_path = EXPORT_DIR / filename
    if not file_path.is_file():
        raise HTTPException(status_code=404, detail="Export package not found.")

    file_path.unlink()
    delete_resource_owner("export", filename)
    return {
        "success": True,
        "message": "Export package deleted.",
    }


@app.post("/api/demo/reset/{repository_id}")
def reset_demo_repository(repository_id: str):
    normalized_id, repository_path = _uploaded_repository(repository_id)
    if not is_demo_repository(repository_path):
        raise HTTPException(
            status_code=400,
            detail="Reset is only available for the registered deterministic demo fixture.",
        )
    remove_tree(repository_path)
    clear_repository_approvals(normalized_id)
    delete_resource_owner("repository", normalized_id)
    return {
        "success": True,
        "message": "Demo workspace reset. Upload the original demo ZIP again.",
    }


@app.delete("/api/repository/{repository_id}")
def delete_uploaded_repository(repository_id: str):
    normalized_id, repository_path = _uploaded_repository(repository_id)
    remove_tree(repository_path)
    clear_repository_approvals(normalized_id)
    delete_resource_owner("repository", normalized_id)
    return {
        "success": True,
        "message": "Repository and its validation approvals were deleted.",
    }