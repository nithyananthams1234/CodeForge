import io
import os
import tempfile
import threading
import unittest
from pathlib import Path
import subprocess
import zipfile
from unittest.mock import patch
from uuid import uuid4

from fastapi import HTTPException
from fastapi.testclient import TestClient

from app.main import (
    app,
    export_challenge_api,
    build_challenge,
    generate_challenge_tests,
    generate_repository_challenges,
    generate_solution,
    health_check,
    task_factory_candidates_api,
    task_factory_export_api,
    task_factory_package_api,
    task_factory_validate_api,
)
from app.services.openrouter_service import OpenRouterResponseError


class TaskPrivacyApiTests(unittest.TestCase):
    def setUp(self):
        self.usage_directory = tempfile.TemporaryDirectory()
        self.usage_patch = patch(
            "app.services.usage_store.DATABASE_PATH",
            Path(self.usage_directory.name) / "usage.sqlite3",
        )
        self.usage_patch.start()

    def tearDown(self):
        self.usage_patch.stop()
        self.usage_directory.cleanup()

    def test_upload_rejects_absolute_windows_unc_and_duplicate_paths(self):
        cases = (
            ("C:/escape.py", "absolute"),
            ("\\\\server\\share\\escape.py", "unc"),
        )
        for index, (filename, _) in enumerate(cases):
            with tempfile.TemporaryDirectory() as temporary_directory:
                archive_bytes = io.BytesIO()
                with zipfile.ZipFile(archive_bytes, "w") as archive:
                    archive.writestr(filename, "pass\n")
                with patch("app.main.UPLOAD_DIR", Path(temporary_directory)):
                    response = TestClient(app).post(
                        "/api/repository/upload",
                        files={"file": ("unsafe.zip", archive_bytes.getvalue(), "application/zip")},
                    )
                self.assertEqual(response.status_code, 400)

        with tempfile.TemporaryDirectory() as temporary_directory:
            archive_bytes = io.BytesIO()
            with zipfile.ZipFile(archive_bytes, "w") as archive:
                archive.writestr("Repo.py", "one\n")
                archive.writestr("repo.py", "two\n")
            with patch("app.main.UPLOAD_DIR", Path(temporary_directory)):
                response = TestClient(app).post(
                    "/api/repository/upload",
                    files={"file": ("collision.zip", archive_bytes.getvalue(), "application/zip")},
                )
        self.assertEqual(response.status_code, 400)
        self.assertIn("duplicate or conflicting", response.json()["detail"])

    def test_upload_rejects_symlinks_encrypted_entries_and_oversized_files(self):
        with tempfile.TemporaryDirectory() as temporary_directory:
            archive_bytes = io.BytesIO()
            with zipfile.ZipFile(archive_bytes, "w") as archive:
                info = zipfile.ZipInfo("link.py")
                info.create_system = 3
                info.external_attr = (0o120777 << 16)
                archive.writestr(info, "target.py")
            with patch("app.main.UPLOAD_DIR", Path(temporary_directory)):
                symlink_response = TestClient(app).post(
                    "/api/repository/upload",
                    files={"file": ("link.zip", archive_bytes.getvalue(), "application/zip")},
                )
        self.assertEqual(symlink_response.status_code, 400)
        self.assertIn("symbolic link", symlink_response.json()["detail"])

        with tempfile.TemporaryDirectory() as temporary_directory:
            archive_bytes = io.BytesIO()
            with zipfile.ZipFile(archive_bytes, "w") as archive:
                archive.writestr("large.bin", b"x" * 2048)
            with (
                patch("app.main.UPLOAD_DIR", Path(temporary_directory)),
                patch("app.main.MAX_INDIVIDUAL_FILE_SIZE", 1024),
            ):
                oversized_response = TestClient(app).post(
                    "/api/repository/upload",
                    files={"file": ("large.zip", archive_bytes.getvalue(), "application/zip")},
                )
        self.assertEqual(oversized_response.status_code, 413)
    def test_upload_extracts_valid_zip_without_disclosing_server_path(self):
        with tempfile.TemporaryDirectory() as temporary_directory:
            archive_bytes = io.BytesIO()
            with zipfile.ZipFile(archive_bytes, "w") as archive:
                archive.writestr("repo/example.py", "def ready(): return True\n")

            with (
                patch("app.main.UPLOAD_DIR", Path(temporary_directory)),
                patch(
                    "app.services.usage_store.DATABASE_PATH",
                    Path(temporary_directory) / "usage.sqlite3",
                ),
            ):
                client = TestClient(app)
                response = client.post(
                    "/api/repository/upload",
                    files={
                        "file": (
                            "repository.zip",
                            archive_bytes.getvalue(),
                            "application/zip",
                        )
                    },
                )
                unsafe_archive = io.BytesIO()
                with zipfile.ZipFile(unsafe_archive, "w") as archive:
                    archive.writestr("../escape.py", "must not be extracted\n")
                unsafe_response = client.post(
                    "/api/repository/upload",
                    files={
                        "file": (
                            "unsafe.zip",
                            unsafe_archive.getvalue(),
                            "application/zip",
                        )
                    },
                )
                escaped_file_created = (
                    Path(temporary_directory) / "escape.py"
                ).exists()

        self.assertEqual(response.status_code, 200)
        payload = response.json()
        self.assertTrue(payload["success"])
        self.assertNotIn("extracted_path", payload)
        self.assertEqual(payload["file_count"], 1)
        self.assertEqual(unsafe_response.status_code, 400)
        self.assertFalse(escaped_file_created)

    def test_export_download_route_returns_the_archive_bytes(self):
        with tempfile.TemporaryDirectory() as temporary_directory:
            archive = Path(temporary_directory) / "task.zip"
            archive.write_bytes(b"test archive")
            with patch("app.main.EXPORT_DIR", Path(temporary_directory)):
                response = TestClient(app).get("/api/exports/task.zip/download")

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.content, b"test archive")
        self.assertEqual(response.headers["content-type"], "application/zip")

    def test_ai_quota_is_backend_enforced_after_consent(self):
        with tempfile.TemporaryDirectory() as temporary_directory:
            with (
                patch.dict(os.environ, {"CODEFORGE_AUTH_MODE": "local"}),
                patch("app.main.AI_REQUESTS_PER_MINUTE", 1),
                patch("app.main.AI_REQUESTS_PER_DAY", 10),
                patch(
                    "app.services.usage_store.DATABASE_PATH",
                    Path(temporary_directory) / "usage.sqlite3",
                ),
            ):
                client = TestClient(app)
                missing_consent = client.post(
                    "/api/challenges/build",
                    json={"challenge_idea": "Add the feature."},
                )
                first_request = client.post(
                    "/api/challenges/build",
                    json={
                        "source_consent": True,
                        "challenge_idea": "",
                    },
                )
                limited_request = client.post(
                    "/api/challenges/build",
                    json={
                        "source_consent": True,
                        "challenge_idea": "Add the feature.",
                    },
                )

        self.assertEqual(missing_consent.status_code, 400)
        self.assertEqual(first_request.status_code, 400)
        self.assertEqual(limited_request.status_code, 429)
        self.assertEqual(
            limited_request.json()["error_code"],
            "too_many_requests",
        )
        self.assertIn("Retry-After", limited_request.headers)

    def test_upload_rate_limit_response_includes_cors_headers(self):
        with (
            patch("app.main.UPLOADS_PER_HOUR", 1),
            patch("app.main.UPLOADS_PER_DAY", 2),
        ):
            client = TestClient(app)
            headers = {"Origin": "http://localhost:5173"}
            upload = {
                "file": ("invalid.zip", b"not a zip", "application/zip"),
            }
            first_request = client.post(
                "/api/repository/upload",
                files=upload,
                headers=headers,
            )
            limited_request = client.post(
                "/api/repository/upload",
                files=upload,
                headers=headers,
            )

        self.assertEqual(first_request.status_code, 400)
        self.assertEqual(limited_request.status_code, 429)
        self.assertEqual(
            limited_request.headers["access-control-allow-origin"],
            "http://localhost:5173",
        )

    def test_server_error_responses_hide_internal_exception_details(self):
        repository_id = str(uuid4())
        with tempfile.TemporaryDirectory() as temporary_directory:
            repository_path = Path(temporary_directory) / repository_id
            repository_path.mkdir()
            with (
                patch("app.main.UPLOAD_DIR", Path(temporary_directory)),
                patch(
                    "app.main.analyze_repository",
                    side_effect=RuntimeError(
                        "OPENROUTER_API_KEY=private-token"
                    ),
                ),
            ):
                response = TestClient(app).get(
                    f"/api/repository/{repository_id}/analyze"
                )

        self.assertEqual(response.status_code, 500)
        self.assertNotIn("private-token", response.text)
        self.assertNotIn(temporary_directory, response.text)
        self.assertEqual(
            response.json()["detail"],
            "The server could not complete the request.",
        )

    def test_upload_rejects_archive_paths_beyond_configured_depth(self):
        with tempfile.TemporaryDirectory() as temporary_directory:
            archive_bytes = io.BytesIO()
            with zipfile.ZipFile(archive_bytes, "w") as archive:
                archive.writestr("one/two/example.py", "pass\n")
            with (
                patch("app.main.UPLOAD_DIR", Path(temporary_directory)),
                patch("app.main.MAX_EXTRACTION_DEPTH", 1),
                patch(
                    "app.services.usage_store.DATABASE_PATH",
                    Path(temporary_directory) / "usage.sqlite3",
                ),
            ):
                response = TestClient(app).post(
                    "/api/repository/upload",
                    files={
                        "file": (
                            "nested.zip",
                            archive_bytes.getvalue(),
                            "application/zip",
                        )
                    },
                )
                remaining_entries = list(Path(temporary_directory).iterdir())

        self.assertEqual(response.status_code, 400)
        self.assertIn("nested too deeply", response.json()["detail"])
        self.assertEqual(
            [entry for entry in remaining_entries if entry.name != "usage.sqlite3"],
            [],
        )

    def test_saturated_execution_semaphore_returns_retryable_capacity_error(self):
        semaphore = threading.BoundedSemaphore(1)
        semaphore.acquire()
        try:
            with patch("app.main._JOB_SEMAPHORE", semaphore):
                response = TestClient(app).post(
                    "/api/repository/not-a-repository/task-factory/validate",
                    json={},
                )
        finally:
            semaphore.release()

        self.assertEqual(response.status_code, 429)
        self.assertEqual(
            response.json()["error_code"],
            "execution_capacity_reached",
        )
        self.assertEqual(response.headers["Retry-After"], "5")

    def test_retention_policy_runs_when_api_lifespan_starts(self):
        with tempfile.TemporaryDirectory() as temporary_directory:
            uploads = Path(temporary_directory) / "uploads"
            exports = Path(temporary_directory) / "exports"
            with (
                patch.dict(os.environ, {"CODEFORGE_RETENTION_DAYS": "7"}),
                patch("app.main.UPLOAD_DIR", uploads),
                patch("app.main.EXPORT_DIR", exports),
                patch(
                    "app.main.cleanup_expired_resources",
                    return_value={"repositories": 1, "exports": 2},
                ) as cleanup,
            ):
                with TestClient(app):
                    pass

        cleanup.assert_called_once_with(uploads, exports, 7)

    def test_legacy_test_route_adds_success_status_without_changing_results(self):
        repository_id = str(uuid4())
        with tempfile.TemporaryDirectory() as temporary_directory:
            (Path(temporary_directory) / repository_id).mkdir()
            result = {
                "success": False,
                "status": "unsupported",
                "test_results": {},
            }
            with (
                patch("app.main.UPLOAD_DIR", Path(temporary_directory)),
                patch("app.main.run_unified_tests", return_value=result),
            ):
                response = TestClient(app).post(
                    f"/api/repository/{repository_id}/run-tests"
                )

        self.assertEqual(response.status_code, 200)
        self.assertFalse(response.json()["success"])
        self.assertEqual(response.json()["results"], result)

    def test_http_routes_require_consent_and_expose_the_versioned_schema(self):
        client = TestClient(app)
        schema_response = client.get("/api/task-factory/schema")
        self.assertEqual(schema_response.status_code, 200)
        self.assertEqual(
            schema_response.json()["$schema"],
            "https://json-schema.org/draft/2020-12/schema",
        )

        not_found_response = client.get("/api/unknown-route")
        self.assertEqual(not_found_response.status_code, 404)
        self.assertEqual(not_found_response.json()["error_code"], "not_found")
        self.assertFalse(not_found_response.json()["success"])
        self.assertEqual(
            not_found_response.json()["details"],
            not_found_response.json()["detail"],
        )

        invalid_body_response = client.post(
            "/api/repository/not-a-repository/task-factory/candidates",
            json=["sk-test-secret"],
        )
        self.assertEqual(invalid_body_response.status_code, 422)
        self.assertEqual(
            invalid_body_response.json()["error_code"],
            "validation_error",
        )
        self.assertEqual(
            invalid_body_response.json()["details"],
            invalid_body_response.json()["detail"],
        )
        self.assertNotIn("sk-test-secret", invalid_body_response.text)
        self.assertIn("msg", invalid_body_response.json()["detail"][0])

        candidates_response = client.post(
            "/api/repository/not-a-repository/task-factory/candidates",
            json={},
        )
        self.assertEqual(candidates_response.status_code, 400)
        self.assertEqual(candidates_response.json()["error_code"], "bad_request")
        self.assertIn("consent", candidates_response.json()["detail"].lower())

        legacy_response = client.post(
            "/api/repository/not-a-repository/generate-solution",
            json={},
        )
        self.assertEqual(legacy_response.status_code, 400)
        self.assertIn("consent", legacy_response.json()["detail"].lower())

        for path in ("/api/challenges/generate-tests", "/api/challenges/build"):
            ai_response = client.post(path, json={})
            self.assertEqual(ai_response.status_code, 400)
            self.assertIn("consent", ai_response.json()["detail"].lower())

        export_response = client.post(
            "/api/repository/not-a-repository/export-challenge",
            json={},
        )
        self.assertEqual(export_response.status_code, 410)

    def test_ai_endpoints_require_explicit_source_consent(self):
        with self.assertRaises(HTTPException) as candidates_error:
            task_factory_candidates_api("not-a-repository", {})
        self.assertEqual(candidates_error.exception.status_code, 400)
        self.assertIn("consent", candidates_error.exception.detail.lower())

        with self.assertRaises(HTTPException) as package_error:
            task_factory_package_api("not-a-repository", {"candidate": {}})
        self.assertEqual(package_error.exception.status_code, 400)
        self.assertIn("consent", package_error.exception.detail.lower())

        for ai_endpoint in (generate_challenge_tests, build_challenge):
            with self.assertRaises(HTTPException) as error:
                ai_endpoint({})
            self.assertEqual(error.exception.status_code, 400)
            self.assertIn("consent", error.exception.detail.lower())

        with self.assertRaises(HTTPException) as legacy_challenges_error:
            generate_repository_challenges("not-a-repository", {})
        self.assertEqual(legacy_challenges_error.exception.status_code, 400)
        self.assertIn("consent", legacy_challenges_error.exception.detail.lower())

        with self.assertRaises(HTTPException) as legacy_solution_error:
            generate_solution("not-a-repository", {})
        self.assertEqual(legacy_solution_error.exception.status_code, 400)
        self.assertIn("consent", legacy_solution_error.exception.detail.lower())

    def test_legacy_export_is_disabled_without_validation_approval(self):
        with self.assertRaises(HTTPException) as error:
            export_challenge_api("not-a-repository")

        self.assertEqual(error.exception.status_code, 410)
        self.assertIn("validated task-factory export", error.exception.detail)

    def test_health_reports_engine_readiness_not_only_docker_cli_presence(self):
        docker_status = {
            "docker_cli_available": True,
            "docker_desktop_installed": True,
            "docker_desktop_running": True,
            "docker_engine_available": False,
            "engine_version": None,
            "operating_system": None,
            "runner_images": {},
            "missing_runner_images": [],
            "ready": False,
            "state": "docker_engine_unavailable",
            "message": "Docker engine is unavailable.",
        }
        runtime = {
            "openai_sdk_available": True,
            "ai_configured": True,
            "ai_provider": "openrouter",
            "ai_model": "test/model",
            "groq_key_configured": False,
            "groq_model": "llama-3.3-70b-versatile",
            "openrouter_key_configured": True,
            "openrouter_fallback_configured": False,
            "openrouter_model": "test/model",
            "generation_limits": {
                "candidate_max_tokens": 9000,
                "task_package_max_tokens": 18000,
                "maximum_per_request": 24000,
            },
            "python_version": "3.14.0",
            "python_executable": "python.exe",
            "python_environment": ".venv",
            "virtual_environment_active": True,
        }
        with (
            patch("app.main.inspect_docker_readiness", return_value=docker_status),
            patch("app.main.runtime_environment_details", return_value=runtime),
            patch("app.main.harbor_cli_command", return_value=None),
        ):
            unavailable = health_check()

        self.assertTrue(unavailable["docker_cli_available"])
        self.assertFalse(unavailable["docker_available"])
        self.assertFalse(unavailable["docker_ready"])
        self.assertEqual(unavailable["docker_state"], "docker_engine_unavailable")
        self.assertEqual(unavailable["docker_message"], docker_status["message"])
        self.assertTrue(unavailable["ai_configured"])
        self.assertEqual(unavailable["ai_provider"], "openrouter")
        self.assertEqual(unavailable["ai_model"], "test/model")
        self.assertFalse(unavailable["groq_key_configured"])
        self.assertFalse(unavailable["openrouter_fallback_configured"])
        self.assertNotIn("ai_provider_status", unavailable)
        self.assertNotIn("openrouter_api_key", unavailable)
        self.assertEqual(unavailable["openrouter_model"], "test/model")
        self.assertEqual(unavailable["python_environment"], ".venv")

        ready_status = {
            **docker_status,
            "docker_engine_available": True,
            "engine_version": "29.9.3",
            "operating_system": "linux",
            "ready": True,
            "state": "ready",
            "message": "All runner images are ready.",
        }
        with (
            patch("app.main.inspect_docker_readiness", return_value=ready_status),
            patch("app.main.runtime_environment_details", return_value=runtime),
            patch("app.main.harbor_cli_command", return_value=None),
        ):
            available = health_check()

        self.assertTrue(available["docker_available"])
        self.assertTrue(available["docker_ready"])
        self.assertEqual(available["docker_engine_version"], "29.9.3")

    def test_provider_response_error_is_not_misreported_as_client_input(self):
        repository_id = str(uuid4())
        with tempfile.TemporaryDirectory() as temporary_directory:
            (Path(temporary_directory) / repository_id).mkdir()
            with (
                patch("app.main.UPLOAD_DIR", Path(temporary_directory)),
                patch("app.main._consume_ai_request"),
                patch(
                    "app.main.generate_task_candidates",
                    side_effect=OpenRouterResponseError(
                        "OpenRouter returned truncated JSON.",
                        "openrouter_response_truncated",
                    ),
                ),
            ):
                with self.assertRaises(HTTPException) as error:
                    task_factory_candidates_api(
                        repository_id,
                        {"source_consent": True},
                    )

        self.assertEqual(error.exception.status_code, 502)
        self.assertEqual(error.exception.error_code, "openrouter_response_truncated")

    def test_health_reports_only_the_required_harbor_cli_compatibility(self):
        with (
            patch(
                "app.main.shutil.which",
                side_effect=lambda name: "harbor.exe" if name == "harbor" else None,
            ),
            patch(
                "app.main.subprocess.run",
                return_value=subprocess.CompletedProcess(
                    ["harbor", "--version"], 0, "Harbor version 0.25.4\n", ""
                ),
            ),
        ):
            compatible = health_check()

        self.assertEqual(compatible["harbor_cli_version"], "0.25.4")
        self.assertTrue(compatible["harbor_cli_available"])
        self.assertTrue(compatible["harbor_cli_compatible"])

        with (
            patch(
                "app.main.shutil.which",
                side_effect=lambda name: "harbor.exe" if name == "harbor" else None,
            ),
            patch(
                "app.main.subprocess.run",
                return_value=subprocess.CompletedProcess(
                    ["harbor", "--version"], 0, "Harbor version 0.26.0\n", ""
                ),
            ),
        ):
            incompatible = health_check()

        self.assertEqual(incompatible["harbor_cli_version"], "0.26.0")
        self.assertFalse(incompatible["harbor_cli_compatible"])

    def test_validation_rejects_non_boolean_mutation_option(self):
        repository_id = str(uuid4())
        with tempfile.TemporaryDirectory() as temporary_directory:
            (Path(temporary_directory) / repository_id).mkdir()
            with patch("app.main.UPLOAD_DIR", Path(temporary_directory)):
                with self.assertRaises(HTTPException) as error:
                    task_factory_validate_api(
                        repository_id,
                        {
                            "task_package": {},
                            "include_mutation_evidence": "yes",
                        },
                    )

        self.assertEqual(error.exception.status_code, 400)
        self.assertIn("must be a boolean", error.exception.detail)

    def test_export_requires_a_matching_persisted_validation_approval(self):
        repository_id = str(uuid4())
        with tempfile.TemporaryDirectory() as temporary_directory:
            repository_path = Path(temporary_directory) / repository_id
            repository_path.mkdir()
            (repository_path / "source.py").write_text(
                "def current_behavior():\n    return True\n",
                encoding="utf-8",
            )
            with (
                patch("app.main.UPLOAD_DIR", Path(temporary_directory)),
                patch("app.main.get_validation_approval", return_value=None),
            ):
                with self.assertRaises(HTTPException) as error:
                    task_factory_export_api(
                        repository_id,
                        {"task_package": {"task_id": str(uuid4())}},
                    )

        self.assertEqual(error.exception.status_code, 409)
        self.assertIn("Validate this exact task package", error.exception.detail)

    def test_legacy_ai_routes_forward_only_explicitly_excluded_paths(self):
        repository_id = str(uuid4())
        with tempfile.TemporaryDirectory() as temporary_directory:
            repository_root = Path(temporary_directory) / repository_id
            repository_root.mkdir()
            payload = {
                "source_consent": True,
                "excluded_paths": ["private/"],
            }
            with (
                patch("app.main.UPLOAD_DIR", Path(temporary_directory)),
                patch(
                    "app.main.generate_challenge_ideas",
                    return_value={
                        "model": "test-model",
                        "challenge_ideas": "ideas",
                    },
                ) as challenge_generator,
                patch(
                    "app.main.generate_reference_solution",
                    return_value={
                        "model": "test-model",
                        "reference_solution": "solution",
                    },
                ) as solution_generator,
            ):
                challenge_result = generate_repository_challenges(
                    repository_id,
                    payload,
                )
                solution_result = generate_solution(
                    repository_id,
                    {
                        **payload,
                        "challenge_description": "Add the feature.",
                    },
                )

        self.assertEqual(challenge_result["challenge_ideas"], "ideas")
        self.assertEqual(solution_result["reference_solution"], "solution")
        self.assertEqual(
            challenge_generator.call_args.kwargs["excluded_paths"],
            ["private/"],
        )
        self.assertEqual(
            solution_generator.call_args.kwargs["excluded_paths"],
            ["private/"],
        )
