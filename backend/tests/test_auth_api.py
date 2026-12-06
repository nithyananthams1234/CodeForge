import io
import os
import tempfile
import unittest
import zipfile
from pathlib import Path
from unittest.mock import patch
from uuid import uuid4

from fastapi.testclient import TestClient

from app.main import app
from app.services.auth_store import (
    create_access_token,
    create_user,
    owns_resource,
    set_resource_owner,
)


class AuthApiTests(unittest.TestCase):
    def setUp(self):
        self.temporary_directory = tempfile.TemporaryDirectory()
        self.database = Path(self.temporary_directory.name) / "auth.sqlite3"
        self.settings = patch.dict(
            os.environ,
            {
                "CODEFORGE_AUTH_MODE": "required",
                "CODEFORGE_AUTH_SECRET": "test-auth-secret-with-at-least-32-bytes",
                "CODEFORGE_ALLOW_REGISTRATION": "true",
            },
        )
        self.database_patch = patch(
            "app.services.auth_store.DATABASE_PATH",
            self.database,
        )
        self.usage_database_patch = patch(
            "app.services.usage_store.DATABASE_PATH",
            self.database,
        )
        self.settings.start()
        self.database_patch.start()
        self.usage_database_patch.start()
        self.addCleanup(self.settings.stop)
        self.addCleanup(self.database_patch.stop)
        self.addCleanup(self.usage_database_patch.stop)
        self.addCleanup(self.temporary_directory.cleanup)
        self.client = TestClient(app)
        self.secret = b"test-auth-secret-with-at-least-32-bytes"

    def _create_user_and_token(self, username):
        user = create_user(
            username,
            f"{username}-long-password-123",
            self.database,
        )
        token = create_access_token(user, secret=self.secret)
        return user, token

    def test_registration_login_and_invalid_credentials(self):
        registration = self.client.post(
            "/api/auth/register",
            json={"username": "reviewer", "password": "secure-password-123"},
        )
        self.assertEqual(registration.status_code, 200)
        self.assertNotIn("password", registration.json())
        self.assertTrue(registration.json()["access_token"])

        login = self.client.post(
            "/api/auth/login",
            json={"username": "reviewer", "password": "secure-password-123"},
        )
        self.assertEqual(login.status_code, 200)
        self.assertEqual(login.json()["user"]["username"], "reviewer")

        invalid_login = self.client.post(
            "/api/auth/login",
            json={"username": "reviewer", "password": "wrong-password-123"},
        )
        self.assertEqual(invalid_login.status_code, 401)
        self.assertEqual(invalid_login.json()["error_code"], "unauthorized")

    def test_missing_and_expired_tokens_cannot_access_protected_routes(self):
        missing = self.client.get("/api/ai/test")
        self.assertEqual(missing.status_code, 401)
        self.assertEqual(missing.json()["error_code"], "authentication_required")

        user = create_user("expired", "expired-password-123", self.database)
        expired_token = create_access_token(
            user,
            secret=self.secret,
            ttl_seconds=-1,
        )
        expired = self.client.get(
            "/api/ai/test",
            headers={"Authorization": f"Bearer {expired_token}"},
        )
        self.assertEqual(expired.status_code, 401)
        self.assertEqual(expired.json()["error_code"], "invalid_token")

    def test_repository_and_export_access_are_hidden_from_other_users(self):
        owner, _ = self._create_user_and_token("owner")
        _, other_token = self._create_user_and_token("other")
        repository_id = str(uuid4())
        export_name = "codeforge_task_private.zip"
        self.assertTrue(
            set_resource_owner(
                "repository",
                repository_id,
                owner["user_id"],
                self.database,
            )
        )
        self.assertTrue(
            set_resource_owner(
                "export",
                export_name,
                owner["user_id"],
                self.database,
            )
        )
        headers = {"Authorization": f"Bearer {other_token}"}

        repository_response = self.client.get(
            f"/api/repository/{repository_id}/analyze",
            headers=headers,
        )
        export_response = self.client.get(
            f"/api/exports/{export_name}/download",
            headers=headers,
        )
        repository_delete = self.client.delete(
            f"/api/repository/{repository_id}",
            headers=headers,
        )
        export_delete = self.client.delete(
            f"/api/exports/{export_name}",
            headers=headers,
        )

        self.assertEqual(repository_response.status_code, 404)
        self.assertEqual(export_response.status_code, 404)
        self.assertEqual(repository_delete.status_code, 404)
        self.assertEqual(export_delete.status_code, 404)
        self.assertEqual(repository_response.json()["error_code"], "not_found")
        self.assertEqual(export_response.json()["error_code"], "not_found")

    def test_authenticated_upload_records_owner_and_hides_repository(self):
        owner, owner_token = self._create_user_and_token("upload-owner")
        _, other_token = self._create_user_and_token("upload-other")
        with tempfile.TemporaryDirectory() as temporary_directory:
            archive_bytes = io.BytesIO()
            with zipfile.ZipFile(archive_bytes, "w") as archive:
                archive.writestr("repo/example.py", "def answer(): return 42\n")
            with (
                patch("app.main.UPLOAD_DIR", Path(temporary_directory)),
                patch("app.services.usage_store.DATABASE_PATH", self.database),
            ):
                response = self.client.post(
                    "/api/repository/upload",
                    headers={"Authorization": f"Bearer {owner_token}"},
                    files={
                        "file": (
                            "repository.zip",
                            archive_bytes.getvalue(),
                            "application/zip",
                        )
                    },
                )
                repository_id = response.json()["repository_id"]
                other_response = self.client.get(
                    f"/api/repository/{repository_id}/analyze",
                    headers={"Authorization": f"Bearer {other_token}"},
                )

        self.assertEqual(response.status_code, 200)
        self.assertTrue(
            owns_resource("repository", repository_id, owner["user_id"], self.database)
        )
        self.assertEqual(other_response.status_code, 404)

    def test_resource_owner_can_delete_repository_and_export(self):
        owner, token = self._create_user_and_token("delete-owner")
        repository_id = str(uuid4())
        export_name = "codeforge_task_delete.zip"
        with tempfile.TemporaryDirectory() as temporary_directory:
            root = Path(temporary_directory)
            uploads = root / "uploads"
            exports = root / "exports"
            repository_path = uploads / repository_id
            repository_path.mkdir(parents=True)
            (repository_path / "source.py").write_text("pass\n", encoding="utf-8")
            exports.mkdir()
            export_path = exports / export_name
            export_path.write_bytes(b"validated export")
            set_resource_owner("repository", repository_id, owner["user_id"], self.database)
            set_resource_owner("export", export_name, owner["user_id"], self.database)
            headers = {"Authorization": f"Bearer {token}"}

            with (
                patch("app.main.UPLOAD_DIR", uploads),
                patch("app.main.EXPORT_DIR", exports),
            ):
                repository_response = self.client.delete(
                    f"/api/repository/{repository_id}",
                    headers=headers,
                )
                export_response = self.client.delete(
                    f"/api/exports/{export_name}",
                    headers=headers,
                )

        self.assertEqual(repository_response.status_code, 200)
        self.assertEqual(export_response.status_code, 200)
        self.assertFalse(repository_path.exists())
        self.assertFalse(export_path.exists())
        self.assertFalse(
            owns_resource("repository", repository_id, owner["user_id"], self.database)
        )
        self.assertFalse(
            owns_resource("export", export_name, owner["user_id"], self.database)
        )

    def test_authenticated_export_records_the_export_owner(self):
        owner, token = self._create_user_and_token("export-owner")
        repository_id = str(uuid4())
        package = {"task_id": str(uuid4())}
        result = {"filename": "codeforge_task_owned.zip"}

        with tempfile.TemporaryDirectory() as temporary_directory:
            repository_path = Path(temporary_directory) / repository_id
            repository_path.mkdir()
            set_resource_owner(
                "repository",
                repository_id,
                owner["user_id"],
                self.database,
            )
            with (
                patch("app.main.UPLOAD_DIR", Path(temporary_directory)),
                patch(
                    "app.main.repository_identity",
                    return_value={"snapshot_sha256": "current-fingerprint"},
                ),
                patch(
                    "app.main.get_validation_approval",
                    return_value={"status": "passed"},
                ),
                patch(
                    "app.main.create_task_package_export",
                    return_value=result,
                ),
            ):
                response = self.client.post(
                    f"/api/repository/{repository_id}/task-factory/export",
                    headers={"Authorization": f"Bearer {token}"},
                    json={"task_package": package},
                )

        self.assertEqual(response.status_code, 200)
        self.assertTrue(
            owns_resource(
                "export",
                result["filename"],
                owner["user_id"],
                self.database,
            )
        )


if __name__ == "__main__":
    unittest.main()
