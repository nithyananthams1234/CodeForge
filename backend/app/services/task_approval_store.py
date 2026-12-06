import hashlib
import json
import sqlite3
import time
from contextlib import contextmanager
from pathlib import Path


BACKEND_DIR = Path(__file__).resolve().parents[2]
DATABASE_PATH = BACKEND_DIR / "task_factory.sqlite3"
APPROVAL_TTL_SECONDS = 30 * 60


@contextmanager
def _database_connection(database_path: Path):
    database_path = Path(database_path)
    database_path.parent.mkdir(parents=True, exist_ok=True)
    connection = sqlite3.connect(str(database_path), timeout=10)
    try:
        connection.execute("PRAGMA journal_mode=WAL")
        connection.execute(
            """
            CREATE TABLE IF NOT EXISTS validation_approvals (
                repository_id TEXT NOT NULL,
                task_id TEXT NOT NULL,
                repository_fingerprint TEXT NOT NULL,
                task_package_sha256 TEXT NOT NULL,
                validation_report_json TEXT NOT NULL,
                approval_status TEXT NOT NULL
                    CHECK (approval_status IN ('approved', 'rejected')),
                created_at REAL NOT NULL,
                expires_at REAL NOT NULL,
                PRIMARY KEY (repository_id, task_id)
            )
            """
        )
        connection.execute(
            "CREATE INDEX IF NOT EXISTS validation_approvals_expiry "
            "ON validation_approvals(expires_at)"
        )
        yield connection
        connection.commit()
    except Exception:
        connection.rollback()
        raise
    finally:
        connection.close()


def task_package_digest(task_package: dict):
    serialized = json.dumps(
        task_package,
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=False,
    )
    return hashlib.sha256(serialized.encode("utf-8")).hexdigest()


def save_validation_approval(
    repository_id: str,
    task_package: dict,
    repository_fingerprint: str,
    validation_report: dict,
    database_path: Path = DATABASE_PATH,
    now: float | None = None,
):
    current_time = time.time() if now is None else now
    status = (
        "approved"
        if validation_report.get("status") == "passed"
        else "rejected"
    )
    with _database_connection(database_path) as connection:
        connection.execute(
            """
            DELETE FROM validation_approvals
            WHERE expires_at <= ?
            """,
            (current_time,),
        )
        connection.execute(
            """
            INSERT INTO validation_approvals (
                repository_id,
                task_id,
                repository_fingerprint,
                task_package_sha256,
                validation_report_json,
                approval_status,
                created_at,
                expires_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(repository_id, task_id) DO UPDATE SET
                repository_fingerprint = excluded.repository_fingerprint,
                task_package_sha256 = excluded.task_package_sha256,
                validation_report_json = excluded.validation_report_json,
                approval_status = excluded.approval_status,
                created_at = excluded.created_at,
                expires_at = excluded.expires_at
            """,
            (
                repository_id,
                str(task_package.get("task_id", "")),
                repository_fingerprint,
                task_package_digest(task_package),
                json.dumps(validation_report, ensure_ascii=False),
                status,
                current_time,
                current_time + APPROVAL_TTL_SECONDS,
            ),
        )


def clear_validation_approval(
    repository_id: str,
    task_id: str,
    database_path: Path = DATABASE_PATH,
):
    with _database_connection(database_path) as connection:
        connection.execute(
            "DELETE FROM validation_approvals WHERE repository_id = ? AND task_id = ?",
            (repository_id, task_id),
        )


def clear_repository_approvals(
    repository_id: str,
    database_path: Path = DATABASE_PATH,
):
    with _database_connection(database_path) as connection:
        connection.execute(
            "DELETE FROM validation_approvals WHERE repository_id = ?",
            (repository_id,),
        )


def get_validation_approval(
    repository_id: str,
    task_package: dict,
    repository_fingerprint: str,
    database_path: Path = DATABASE_PATH,
    now: float | None = None,
):
    current_time = time.time() if now is None else now
    task_id = str(task_package.get("task_id", ""))
    if not task_id:
        return None

    with _database_connection(database_path) as connection:
        row = connection.execute(
            """
            SELECT repository_fingerprint, task_package_sha256,
                   validation_report_json, approval_status, expires_at
            FROM validation_approvals
            WHERE repository_id = ? AND task_id = ?
            """,
            (repository_id, task_id),
        ).fetchone()
        if row is None:
            return None
        if row[4] <= current_time:
            connection.execute(
                "DELETE FROM validation_approvals WHERE repository_id = ? AND task_id = ?",
                (repository_id, task_id),
            )
            return None
        if (
            row[0] != repository_fingerprint
            or row[1] != task_package_digest(task_package)
            or row[3] != "approved"
        ):
            return None
        return json.loads(row[2])
