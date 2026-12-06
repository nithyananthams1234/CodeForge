import sqlite3
import time
from pathlib import Path

from app.services.auth_store import BACKEND_DIR


DATABASE_PATH = BACKEND_DIR / "task_factory.sqlite3"
DAY_SECONDS = 24 * 60 * 60
MINUTE_SECONDS = 60


def consume_usage(
    subject_id,
    category,
    per_window_limit,
    window_seconds,
    per_day_limit,
    database_path=None,
    now=None,
):
    if not subject_id or not category:
        raise ValueError("Usage subject and category are required.")
    if per_window_limit < 1 or window_seconds < 1 or per_day_limit < 1:
        raise ValueError("Usage limits must be positive integers.")

    current_time = int(time.time() if now is None else now)
    database = Path(database_path or DATABASE_PATH)
    database.parent.mkdir(parents=True, exist_ok=True)
    connection = sqlite3.connect(str(database), timeout=10)
    try:
        connection.execute(
            """
            CREATE TABLE IF NOT EXISTS request_usage (
                usage_id INTEGER PRIMARY KEY AUTOINCREMENT,
                subject_id TEXT NOT NULL,
                category TEXT NOT NULL,
                occurred_at INTEGER NOT NULL
            )
            """
        )
        connection.execute(
            """
            CREATE INDEX IF NOT EXISTS request_usage_window
            ON request_usage(subject_id, category, occurred_at)
            """
        )
        connection.execute("BEGIN IMMEDIATE")
        connection.execute(
            "DELETE FROM request_usage WHERE occurred_at < ?",
            (current_time - DAY_SECONDS - MINUTE_SECONDS,),
        )
        window_start = current_time - window_seconds
        day_start = current_time - DAY_SECONDS
        counts = connection.execute(
            """
            SELECT
                SUM(CASE WHEN occurred_at > ? THEN 1 ELSE 0 END),
                COUNT(*),
                MIN(CASE WHEN occurred_at > ? THEN occurred_at END),
                MIN(occurred_at)
            FROM request_usage
            WHERE subject_id = ? AND category = ? AND occurred_at > ?
            """,
            (
                window_start,
                window_start,
                subject_id,
                category,
                day_start,
            ),
        ).fetchone()
        window_count, day_count, oldest_window_entry, oldest_day_entry = counts
        window_count = window_count or 0
        day_count = day_count or 0
        if window_count >= per_window_limit:
            connection.commit()
            return False, max(
                1,
                window_seconds - (current_time - oldest_window_entry),
            )
        if day_count >= per_day_limit:
            connection.commit()
            return False, max(
                1,
                DAY_SECONDS - (current_time - oldest_day_entry),
            )

        connection.execute(
            """
            INSERT INTO request_usage (subject_id, category, occurred_at)
            VALUES (?, ?, ?)
            """,
            (subject_id, category, current_time),
        )
        connection.commit()
        return True, 0
    except Exception:
        connection.rollback()
        raise
    finally:
        connection.close()
