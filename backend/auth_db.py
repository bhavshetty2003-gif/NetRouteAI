"""SQLite persistence for accounts and sessions."""

import os
import re
import secrets
import sqlite3
from datetime import datetime, timedelta, timezone
from typing import Any

import bcrypt

AUTH_DB_PATH = os.environ.get(
    "NETROUTEAI_AUTH_DB",
    os.path.join(os.path.dirname(__file__), "auth.db"),
)

MAX_PASSWORD_BYTES = 72
MIN_PASSWORD_LENGTH = 8

SESSION_DAYS = 7

RESET_MINUTES = 10

EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s.]+(\.[^@\s.]+)+$")
MOBILE_RE = re.compile(r"^[0-9+][0-9 ()-]{6,19}$")

AGE_MIN = 10
AGE_MAX = 120


def get_auth_db() -> sqlite3.Connection:
    conn = sqlite3.connect(AUTH_DB_PATH)
    conn.row_factory = sqlite3.Row
    return conn


def init_auth_db() -> None:
    """Init auth db."""
    conn = get_auth_db()
    try:
        conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS users (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                name TEXT NOT NULL,
                age INTEGER NOT NULL,
                email TEXT NOT NULL UNIQUE,
                password_hash TEXT,
                mobile TEXT NOT NULL,
                google_sub TEXT UNIQUE,
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS sessions (
                token TEXT PRIMARY KEY,
                user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
                created_at TEXT NOT NULL,
                expires_at TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS password_resets (
                code TEXT PRIMARY KEY,
                user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
                created_at TEXT NOT NULL,
                expires_at TEXT NOT NULL,
                used_at TEXT
            );

            CREATE INDEX IF NOT EXISTS idx_sessions_user ON sessions(user_id);
            CREATE INDEX IF NOT EXISTS idx_resets_user ON password_resets(user_id);
            """
        )
        conn.commit()
    finally:
        conn.close()


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


def iso(moment: datetime) -> str:
    return moment.isoformat()


class ValidationError(ValueError):
    """Validation error."""

    def __init__(self, field: str, message: str):
        super().__init__(message)
        self.field = field
        self.message = message


def validate_registration(
    name: str, age: int, email: str, mobile: str, password: str, confirm: str
) -> tuple[str, str]:
    """Validate registration."""
    clean_name = (name or "").strip()
    if len(clean_name) < 2:
        raise ValidationError("name", "Enter your full name.")
    if len(clean_name) > 80:
        raise ValidationError("name", "Name is too long (80 characters maximum).")

    if not isinstance(age, int) or isinstance(age, bool):
        raise ValidationError("age", "Enter your age as a whole number.")
    if not AGE_MIN <= age <= AGE_MAX:
        raise ValidationError("age", f"Age must be between {AGE_MIN} and {AGE_MAX}.")

    clean_email = (email or "").strip().lower()
    if not EMAIL_RE.match(clean_email):
        raise ValidationError("email", "Enter a valid email address.")

    clean_mobile = (mobile or "").strip()
    if not MOBILE_RE.match(clean_mobile):
        raise ValidationError(
            "mobile", "Enter a valid mobile number (7-20 digits, spaces and + allowed)."
        )

    if len(password or "") < MIN_PASSWORD_LENGTH:
        raise ValidationError(
            "password", f"Password must be at least {MIN_PASSWORD_LENGTH} characters."
        )
    if len(password.encode("utf-8")) > MAX_PASSWORD_BYTES:
        raise ValidationError(
            "password",
            f"Password is too long (limit {MAX_PASSWORD_BYTES} bytes).",
        )
    if password != confirm:
        raise ValidationError("confirm", "Passwords do not match.")

    return clean_name, clean_email


def hash_password(password: str) -> str:
    return bcrypt.hashpw(password.encode("utf-8"), bcrypt.gensalt()).decode("utf-8")


def verify_password(password: str, stored_hash: str | None) -> bool:
    """Verify password."""
    if not stored_hash:
        return False
    try:
        return bcrypt.checkpw(password.encode("utf-8"), stored_hash.encode("utf-8"))
    except (ValueError, TypeError):
        return False


def get_user_by_email(email: str) -> sqlite3.Row | None:
    conn = get_auth_db()
    try:
        return conn.execute(
            "SELECT * FROM users WHERE email = ?", ((email or "").strip().lower(),)
        ).fetchone()
    finally:
        conn.close()


def get_user_by_id(user_id: int) -> sqlite3.Row | None:
    conn = get_auth_db()
    try:
        return conn.execute("SELECT * FROM users WHERE id = ?", (user_id,)).fetchone()
    finally:
        conn.close()


def get_user_by_google_sub(sub: str) -> sqlite3.Row | None:
    conn = get_auth_db()
    try:
        return conn.execute("SELECT * FROM users WHERE google_sub = ?", (sub,)).fetchone()
    finally:
        conn.close()


def create_user(
    name: str,
    age: int,
    email: str,
    mobile: str,
    password_hash: str | None = None,
    google_sub: str | None = None,
) -> int:
    """Create user."""
    conn = get_auth_db()
    try:
        now = iso(utcnow())
        cursor = conn.execute(
            """
            INSERT INTO users
                (name, age, email, password_hash, mobile, google_sub,
                 created_at, updated_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                name.strip(),
                int(age),
                email.strip().lower(),
                password_hash,
                mobile.strip(),
                google_sub,
                now,
                now,
            ),
        )
        conn.commit()
        return int(cursor.lastrowid)
    finally:
        conn.close()


def update_user_profile(user_id: int, name: str, age: int, mobile: str) -> None:
    """Update user profile."""
    conn = get_auth_db()
    try:
        conn.execute(
            """
            UPDATE users
               SET name = ?, age = ?, mobile = ?, updated_at = ?
             WHERE id = ?
            """,
            (name.strip(), int(age), mobile.strip(), iso(utcnow()), user_id),
        )
        conn.commit()
    finally:
        conn.close()


def set_password(user_id: int, password: str) -> None:
    conn = get_auth_db()
    try:
        conn.execute(
            "UPDATE users SET password_hash = ?, updated_at = ? WHERE id = ?",
            (hash_password(password), iso(utcnow()), user_id),
        )
        conn.commit()
    finally:
        conn.close()


def set_google_sub(user_id: int, sub: str) -> None:
    """Set google sub."""
    conn = get_auth_db()
    try:
        conn.execute(
            "UPDATE users SET google_sub = ?, updated_at = ? WHERE id = ?",
            (sub, iso(utcnow()), user_id),
        )
        conn.commit()
    finally:
        conn.close()


def create_session(user_id: int) -> tuple[str, str]:
    """Create session."""
    token = secrets.token_urlsafe(32)
    expires = utcnow() + timedelta(days=SESSION_DAYS)
    conn = get_auth_db()
    try:
        conn.execute(
            "INSERT INTO sessions (token, user_id, created_at, expires_at) VALUES (?, ?, ?, ?)",
            (token, user_id, iso(utcnow()), iso(expires)),
        )
        conn.commit()
    finally:
        conn.close()
    return token, iso(expires)


def user_for_token(token: str | None) -> sqlite3.Row | None:
    """User for token."""
    if not token:
        return None
    conn = get_auth_db()
    try:
        row = conn.execute(
            """
            SELECT s.token AS session_token, s.expires_at, u.*
              FROM sessions s
              JOIN users u ON u.id = s.user_id
             WHERE s.token = ?
            """,
            (token,),
        ).fetchone()
        if row is None:
            return None
        if row["expires_at"] < iso(utcnow()):
            conn.execute("DELETE FROM sessions WHERE token = ?", (token,))
            conn.commit()
            return None
        return row
    finally:
        conn.close()


def delete_session(token: str) -> None:
    conn = get_auth_db()
    try:
        conn.execute("DELETE FROM sessions WHERE token = ?", (token,))
        conn.commit()
    finally:
        conn.close()


def purge_expired() -> None:
    """Purge expired."""
    now = iso(utcnow())
    conn = get_auth_db()
    try:
        conn.execute("DELETE FROM sessions WHERE expires_at < ?", (now,))
        conn.execute(
            "DELETE FROM password_resets WHERE expires_at < ? OR used_at IS NOT NULL", (now,)
        )
        conn.commit()
    finally:
        conn.close()


def create_reset_code(user_id: int) -> tuple[str, str]:
    """Create reset code."""
    code = f"{secrets.randbelow(10**6):06d}"
    expires = utcnow() + timedelta(minutes=RESET_MINUTES)
    conn = get_auth_db()
    try:
        conn.execute("DELETE FROM password_resets WHERE user_id = ?", (user_id,))
        conn.execute(
            """
            INSERT INTO password_resets (code, user_id, created_at, expires_at)
            VALUES (?, ?, ?, ?)
            """,
            (code, user_id, iso(utcnow()), iso(expires)),
        )
        conn.commit()
    finally:
        conn.close()
    return code, iso(expires)


def claim_reset_code(email: str, code: str) -> sqlite3.Row | None:
    """Claim reset code."""
    conn = get_auth_db()
    try:
        now = iso(utcnow())
        row = conn.execute(
            """
            SELECT r.code, r.user_id, u.email
              FROM password_resets r
              JOIN users u ON u.id = r.user_id
             WHERE u.email = ? AND r.code = ?
               AND r.used_at IS NULL AND r.expires_at >= ?
            """,
            ((email or "").strip().lower(), (code or "").strip(), now),
        ).fetchone()
        if row is None:
            return None
        conn.execute(
            "UPDATE password_resets SET used_at = ? WHERE code = ?", (now, row["code"])
        )
        conn.commit()
        return row
    finally:
        conn.close()


def public_user(row: "sqlite3.Row | dict[str, Any]") -> dict[str, Any]:
    """Public user."""
    if isinstance(row, dict):
        def get(key: str, default: Any = None) -> Any:
            return row.get(key, default)
    else:
        def get(key: str, default: Any = None) -> Any:
            try:
                return row[key]
            except (IndexError, KeyError):
                return default

    return {
        "id": get("id"),
        "name": get("name"),
        "age": get("age"),
        "email": get("email"),
        "mobile": get("mobile"),
        "created_at": get("created_at"),
        "has_password": bool(get("password_hash")),
        "has_google": bool(get("google_sub")),
    }