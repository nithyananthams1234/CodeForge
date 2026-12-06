import tempfile
import unittest
from pathlib import Path

from app.services.task_approval_store import (
    APPROVAL_TTL_SECONDS,
    get_validation_approval,
    save_validation_approval,
)


class TaskApprovalStoreTests(unittest.TestCase):
    def setUp(self):
        self.temporary_directory = tempfile.TemporaryDirectory()
        self.database = Path(self.temporary_directory.name) / "approvals.sqlite3"
        self.repository_id = "repository-123"
        self.fingerprint = "snapshot-sha256"
        self.package = {"task_id": "task-123", "title": "Add feature"}
        self.report = {"task_id": "task-123", "status": "passed", "score": 100}

    def tearDown(self):
        self.temporary_directory.cleanup()

    def test_approval_persists_and_matches_exact_task_and_repository(self):
        save_validation_approval(
            self.repository_id,
            self.package,
            self.fingerprint,
            self.report,
            self.database,
            now=100,
        )

        approval = get_validation_approval(
            self.repository_id,
            self.package,
            self.fingerprint,
            self.database,
            now=101,
        )
        self.assertEqual(approval, self.report)

        modified_package = {**self.package, "title": "Modified task"}
        self.assertIsNone(
            get_validation_approval(
                self.repository_id,
                modified_package,
                self.fingerprint,
                self.database,
                now=101,
            )
        )
        self.assertIsNone(
            get_validation_approval(
                self.repository_id,
                self.package,
                "different-repository-fingerprint",
                self.database,
                now=101,
            )
        )

    def test_failed_approval_and_expired_approval_cannot_be_exported(self):
        failed_report = {**self.report, "status": "failed"}
        save_validation_approval(
            self.repository_id,
            self.package,
            self.fingerprint,
            failed_report,
            self.database,
            now=100,
        )
        self.assertIsNone(
            get_validation_approval(
                self.repository_id,
                self.package,
                self.fingerprint,
                self.database,
                now=101,
            )
        )

        save_validation_approval(
            self.repository_id,
            self.package,
            self.fingerprint,
            self.report,
            self.database,
            now=200,
        )
        self.assertIsNone(
            get_validation_approval(
                self.repository_id,
                self.package,
                self.fingerprint,
                self.database,
                now=200 + APPROVAL_TTL_SECONDS,
            )
        )


if __name__ == "__main__":
    unittest.main()
