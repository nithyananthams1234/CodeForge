import os
import tempfile
import time
import unittest
import zipfile
from pathlib import Path

from app.services.auth_store import create_user, owns_resource, set_resource_owner
from app.services.retention import cleanup_expired_resources
from app.services.task_approval_store import (
    get_validation_approval,
    save_validation_approval,
)


class RetentionTests(unittest.TestCase):
    def test_expired_owned_resources_and_approvals_are_removed(self):
        with tempfile.TemporaryDirectory() as temporary_directory:
            root = Path(temporary_directory)
            uploads = root / "uploads"
            exports = root / "exports"
            database = root / "codeforge.sqlite3"
            uploads.mkdir()
            exports.mkdir()
            now = time.time()
            user = create_user("retention-user", "retention-password-123", database)

            old_repository = uploads / "old-repository"
            old_repository.mkdir()
            (old_repository / "source.py").write_text("pass\n", encoding="utf-8")
            fresh_repository = uploads / "fresh-repository"
            fresh_repository.mkdir()

            old_export = exports / "old-task.zip"
            with zipfile.ZipFile(old_export, "w") as archive:
                archive.writestr("README.md", "old")
            fresh_export = exports / "fresh-task.zip"
            with zipfile.ZipFile(fresh_export, "w") as archive:
                archive.writestr("README.md", "fresh")

            for path in (old_repository, old_export):
                os.utime(path, (now - 2 * 24 * 60 * 60,) * 2)

            set_resource_owner("repository", "old-repository", user["user_id"], database)
            set_resource_owner("export", "old-task.zip", user["user_id"], database)
            package = {"task_id": "expired-task"}
            save_validation_approval(
                "old-repository",
                package,
                "repository-fingerprint",
                {"status": "passed"},
                database_path=database,
                now=now - 100,
            )

            removed = cleanup_expired_resources(
                uploads,
                exports,
                retention_days=1,
                now=now,
                database_path=database,
            )

            self.assertEqual(removed, {"repositories": 1, "exports": 1})
            self.assertFalse(old_repository.exists())
            self.assertFalse(old_export.exists())
            self.assertTrue(fresh_repository.exists())
            self.assertTrue(fresh_export.exists())
            self.assertFalse(
                owns_resource(
                    "repository",
                    "old-repository",
                    user["user_id"],
                    database,
                )
            )
            self.assertIsNone(
                get_validation_approval(
                    "old-repository",
                    package,
                    "repository-fingerprint",
                    database_path=database,
                    now=now,
                )
            )

    def test_zero_days_disables_cleanup(self):
        with tempfile.TemporaryDirectory() as temporary_directory:
            root = Path(temporary_directory)
            uploads = root / "uploads"
            exports = root / "exports"
            uploads.mkdir()
            exports.mkdir()
            repository = uploads / "kept"
            repository.mkdir()

            removed = cleanup_expired_resources(uploads, exports, 0)

            self.assertEqual(removed, {"repositories": 0, "exports": 0})
            self.assertTrue(repository.exists())


if __name__ == "__main__":
    unittest.main()
