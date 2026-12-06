import sqlite3
import tempfile
import unittest
from pathlib import Path

from app.services.auth_store import (
    authenticate_user,
    create_access_token,
    create_user,
    owns_resource,
    set_resource_owner,
    verify_access_token,
)


class AuthStoreTests(unittest.TestCase):
    def setUp(self):
        self.temporary_directory = tempfile.TemporaryDirectory()
        self.database = Path(self.temporary_directory.name) / "auth.sqlite3"
        self.secret = b"test-signing-secret-that-is-at-least-32-bytes"

    def tearDown(self):
        self.temporary_directory.cleanup()

    def test_password_hash_is_not_stored_as_plaintext_and_credentials_validate(self):
        password = "long-enough-password-42"
        user = create_user("Reviewer.One", password, self.database)

        self.assertEqual(
            authenticate_user("reviewer.one", password, self.database),
            {"user_id": user["user_id"], "username": "reviewer.one"},
        )
        self.assertIsNone(
            authenticate_user("reviewer.one", "incorrect-password", self.database)
        )

        connection = sqlite3.connect(self.database)
        try:
            stored_hash = connection.execute(
                "SELECT password_hash FROM auth_users WHERE user_id = ?",
                (user["user_id"],),
            ).fetchone()[0]
        finally:
            connection.close()
        self.assertNotEqual(stored_hash, password.encode("utf-8"))

    def test_signed_tokens_expire_and_resource_ownership_is_account_scoped(self):
        owner = create_user("owner", "owner-password-123", self.database)
        other = create_user("other", "other-password-123", self.database)
        token = create_access_token(
            owner,
            secret=self.secret,
            now=1000,
            ttl_seconds=300,
        )
        expired = create_access_token(
            owner,
            secret=self.secret,
            now=1000,
            ttl_seconds=300,
        )

        self.assertEqual(
            verify_access_token(token, self.secret, now=1100, database_path=self.database),
            owner,
        )
        self.assertIsNone(
            verify_access_token(expired, self.secret, now=1300, database_path=self.database)
        )
        self.assertTrue(
            set_resource_owner("repository", "repository-1", owner["user_id"], self.database)
        )
        self.assertTrue(
            owns_resource("repository", "repository-1", owner["user_id"], self.database)
        )
        self.assertFalse(
            owns_resource("repository", "repository-1", other["user_id"], self.database)
        )
        self.assertFalse(
            set_resource_owner("repository", "repository-1", other["user_id"], self.database)
        )


if __name__ == "__main__":
    unittest.main()
