import base64
import hashlib
import hmac
import json
import os
import re
import sqlite3
import time
from pathlib import Path
from uuid import uuid4


BACKEND_DIR = Path(__file__).resolve().parents[2]
DATABASE_PATH = BACKEND_DIR / "task_factory.sqlite3"
LOCAL_USER_ID = "local-single-user"
TOKEN_ISSUER = "codeforge"
USERNAME_PATTERN = re.compile(r"^[A-Za-z0-9._-]{3,32}$")
PASSWORD_HASH_BYTES = 64
PASSWORD_SCRYPT_N = 2**14
PASSWORD_SCRYPT_R = 8
PASSWORD_SCRYPT_P = 1


def auth_mode():
    mode = os.getenv("CODEFORGE_AUTH_MODE", "local").strip().lower()
    if mode not in {"local", "required"}:
        raise ValueError("CODEFORGE_AUTH_MODE must be 'local' or 'required'.")
    return mode


def registration_enabled():
    return os.getenv("CODEFORGE_ALLOW_REGISTRATION", "false").strip().lower() in {
        "1",
        "true",
        "yes",
        "on",
    }


def token_ttl_seconds():
    try:
        value = int(os.getenv("CODEFORGE_TOKEN_TTL_SECONDS", "28800"))
    except ValueError as error:
        raise ValueError("CODEFORGE_TOKEN_TTL_SECONDS must be an integer.") from error
    if not 300 <= value <= 30 * 24 * 60 * 60:
        raise ValueError("CODEFORGE_TOKEN_TTL_SECONDS must be between 300 and 2592000.")
    return value


def auth_secret():
    secret = os.getenv("CODEFORGE_AUTH_SECRET", "")
    if len(secret.encode("utf-8")) < 32:
        raise ValueError("CODEFORGE_AUTH_SECRET must contain at least 32 bytes.")
    return secret.encode("utf-8")


def _connect(database_path=None):
    database_path = Path(database_path or DATABASE_PATH)
    database_path.parent.mkdir(parents=True, exist_ok=True)
    connection = sqlite3.connect(str(database_path), timeout=10)
    connection.execute("PRAGMA foreign_keys=ON")
    connection.execute(
        """
        CREATE TABLE IF NOT EXISTS auth_users (
            user_id TEXT PRIMARY KEY,
            username TEXT NOT NULL UNIQUE COLLATE NOCASE,
            password_salt BLOB NOT NULL,
            password_hash BLOB NOT NULL,
            is_active INTEGER NOT NULL DEFAULT 1,
            created_at REAL NOT NULL
        )
        """
    )
    connection.execute(
        """
        CREATE TABLE IF NOT EXISTS auth_resource_owners (
            resource_type TEXT NOT NULL
                CHECK (resource_type IN ('repository', 'export')),
            resource_id TEXT NOT NULL,
            user_id TEXT NOT NULL REFERENCES auth_users(user_id) ON DELETE CASCADE,
            created_at REAL NOT NULL,
            PRIMARY KEY (resource_type, resource_id)
        )
        """
    )
    connection.execute(
        "CREATE INDEX IF NOT EXISTS auth_resource_owners_user "
        "ON auth_resource_owners(user_id)"
    )
    return connection


def _hash_password(password, salt):
    return hashlib.scrypt(
        password.encode("utf-8"),
        salt=salt,
        n=PASSWORD_SCRYPT_N,
        r=PASSWORD_SCRYPT_R,
        p=PASSWORD_SCRYPT_P,
        dklen=PASSWORD_HASH_BYTES,
    )


def create_user(username, password, database_path=None):
    if not isinstance(username, str) or not USERNAME_PATTERN.fullmatch(username):
        raise ValueError(
            "Username must be 3-32 characters using letters, numbers, '.', '_' or '-'."
        )
    if not isinstance(password, str) or not 12 <= len(password) <= 128:
        raise ValueError("Password must contain between 12 and 128 characters.")

    salt = os.urandom(16)
    user_id = str(uuid4())
    connection = _connect(database_path)
    try:
        connection.execute(
            """
            INSERT INTO auth_users (
                user_id, username, password_salt, password_hash, created_at
            ) VALUES (?, ?, ?, ?, ?)
            """,
            (
                user_id,
                username.lower(),
                salt,
                _hash_password(password, salt),
                time.time(),
            ),
        )
        connection.commit()
    except sqlite3.IntegrityError as error:
        connection.rollback()
        raise ValueError("Username is already registered.") from error
    finally:
        connection.close()
    return {"user_id": user_id, "username": username.lower()}


def authenticate_user(username, password, database_path=None):
    if not isinstance(username, str) or not isinstance(password, str):
        return None
    connection = _connect(database_path)
    try:
        row = connection.execute(
            """
            SELECT user_id, username, password_salt, password_hash
            FROM auth_users
            WHERE username = ? AND is_active = 1
            """,
            (username.lower(),),
        ).fetchone()
    finally:
        connection.close()
    if row is None:
        return None
    try:
        candidate = _hash_password(password, row[2])
    except (ValueError, TypeError):
        return None
    if not hmac.compare_digest(candidate, row[3]):
        return None
    return {"user_id": row[0], "username": row[1]}


def _encode_segment(value):
    return base64.urlsafe_b64encode(value).rstrip(b"=").decode("ascii")


def _decode_segment(value):
    padding = "=" * (-len(value) % 4)
    return base64.urlsafe_b64decode(value + padding)


def create_access_token(user, secret=None, now=None, ttl_seconds=None):
    issued_at = int(time.time() if now is None else now)
    payload = {
        "iss": TOKEN_ISSUER,
        "sub": user["user_id"],
        "username": user["username"],
        "iat": issued_at,
        "exp": issued_at + (
            token_ttl_seconds() if ttl_seconds is None else ttl_seconds
        ),
    }
    encoded_payload = _encode_segment(
        json.dumps(payload, separators=(",", ":"), sort_keys=True).encode("utf-8")
    )
    signing_key = auth_secret() if secret is None else secret
    signature = hmac.new(
        signing_key,
        encoded_payload.encode("ascii"),
        hashlib.sha256,
    ).digest()
    return f"{encoded_payload}.{_encode_segment(signature)}"


def verify_access_token(token, secret=None, now=None, database_path=None):
    if not isinstance(token, str) or len(token) > 4096:
        return None
    try:
        encoded_payload, encoded_signature = token.split(".", 1)
        signing_key = auth_secret() if secret is None else secret
        expected_signature = hmac.new(
            signing_key,
            encoded_payload.encode("ascii"),
            hashlib.sha256,
        ).digest()
        actual_signature = _decode_segment(encoded_signature)
        if not hmac.compare_digest(expected_signature, actual_signature):
            return None
        payload = json.loads(_decode_segment(encoded_payload))
        current_time = int(time.time() if now is None else now)
        if (
            not isinstance(payload, dict)
            or payload.get("iss") != TOKEN_ISSUER
            or not isinstance(payload.get("sub"), str)
            or not isinstance(payload.get("exp"), int)
            or not isinstance(payload.get("iat"), int)
            or payload["exp"] <= current_time
            or payload["iat"] > current_time + 60
            or payload["exp"] <= payload["iat"]
        ):
            return None
    except (ValueError, TypeError, UnicodeDecodeError, json.JSONDecodeError):
        return None

    connection = _connect(database_path)
    try:
        row = connection.execute(
            """
            SELECT username FROM auth_users
            WHERE user_id = ? AND is_active = 1
            """,
            (payload["sub"],),
        ).fetchone()
    finally:
        connection.close()
    if row is None:
        return None
    return {"user_id": payload["sub"], "username": row[0]}


def set_resource_owner(resource_type, resource_id, user_id, database_path=None):
    if resource_type not in {"repository", "export"}:
        raise ValueError("Unsupported resource type.")
    if not all(isinstance(value, str) and value for value in (resource_id, user_id)):
        raise ValueError("Resource ownership fields are required.")

    connection = _connect(database_path)
    try:
        connection.execute(
            """
            INSERT INTO auth_resource_owners (
                resource_type, resource_id, user_id, created_at
            ) VALUES (?, ?, ?, ?)
            ON CONFLICT(resource_type, resource_id) DO NOTHING
            """,
            (resource_type, resource_id, user_id, time.time()),
        )
        row = connection.execute(
            """
            SELECT user_id FROM auth_resource_owners
            WHERE resource_type = ? AND resource_id = ?
            """,
            (resource_type, resource_id),
        ).fetchone()
        connection.commit()
    finally:
        connection.close()
    return row is not None and row[0] == user_id


def owns_resource(resource_type, resource_id, user_id, database_path=None):
    connection = _connect(database_path)
    try:
        row = connection.execute(
            """
            SELECT 1 FROM auth_resource_owners
            WHERE resource_type = ? AND resource_id = ? AND user_id = ?
            """,
            (resource_type, resource_id, user_id),
        ).fetchone()
        return row is not None
    finally:
        connection.close()


def delete_resource_owner(resource_type, resource_id, database_path=None):
    connection = _connect(database_path)
    try:
        connection.execute(
            """
            DELETE FROM auth_resource_owners
            WHERE resource_type = ? AND resource_id = ?
            """,
            (resource_type, resource_id),
        )
        connection.commit()
    finally:
        connection.close()
