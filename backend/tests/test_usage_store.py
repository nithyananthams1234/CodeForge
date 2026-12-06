import tempfile
import unittest
from pathlib import Path

from app.services.usage_store import consume_usage


class UsageStoreTests(unittest.TestCase):
    def setUp(self):
        self.temporary_directory = tempfile.TemporaryDirectory()
        self.database = Path(self.temporary_directory.name) / "usage.sqlite3"

    def tearDown(self):
        self.temporary_directory.cleanup()

    def test_usage_limits_are_atomic_scoped_and_windowed(self):
        self.assertEqual(
            consume_usage(
                "user-a",
                "ai",
                2,
                60,
                3,
                self.database,
                now=1000,
            ),
            (True, 0),
        )
        self.assertEqual(
            consume_usage(
                "user-a",
                "ai",
                2,
                60,
                3,
                self.database,
                now=1001,
            ),
            (True, 0),
        )
        blocked, retry_after = consume_usage(
            "user-a",
            "ai",
            2,
            60,
            3,
            self.database,
            now=1002,
        )
        self.assertFalse(blocked)
        self.assertEqual(retry_after, 58)

        self.assertEqual(
            consume_usage(
                "user-b",
                "ai",
                2,
                60,
                3,
                self.database,
                now=1002,
            ),
            (True, 0),
        )
        self.assertEqual(
            consume_usage(
                "user-a",
                "ai",
                2,
                60,
                3,
                self.database,
                now=1062,
            ),
            (True, 0),
        )
        blocked_daily, retry_daily = consume_usage(
            "user-a",
            "ai",
            5,
            60,
            3,
            self.database,
            now=1063,
        )
        self.assertFalse(blocked_daily)
        self.assertGreater(retry_daily, 0)


if __name__ == "__main__":
    unittest.main()
