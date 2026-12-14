"""Registration, login, sessions, password reset and Google sign-in."""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import logging
import os
import time
from typing import Any

import requests
from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric import padding, rsa

import auth_db
from auth_db import ValidationError

logger = logging.getLogger("netroute.auth")

GOOGLE_CLIENT_ID = os.environ.get("GOOGLE_CLIENT_ID", "").strip()

EXPOSE_RESET_CODES = os.environ.get("AUTH_EXPOSE_RESET_CODES", "").strip().lower() in {
    "1",
    "true",
    "yes",
    "on",
}

GOOGLE_CERTS_URL = "https://www.googleapis.com/oauth2/v3/certs"
GOOGLE_ISSUERS = {"accounts.google.com", "https://accounts.google.com"}
_CERT_TTL_SECONDS = 3600
_certs_cache: dict[str, Any] = {"fetched_at": 0.0, "keys": {}}

PENDING_TTL_SECONDS = 900
_PENDING_SECRET = os.environ.get(
    "NETROUTEAI_PENDING_SECRET", os.urandom(32).hex()
).encode("utf-8")


class AuthError(Exception):
    """Auth error."""

    def __init__(self, message: str, status: int = 400, field: str | None = None):
        super().__init__(message)
        self.message = message
        self.status = status
        self.field = field


def _google_public_keys() -> dict[str, rsa.RSAPublicKey]:
    now = time.time()
    if now - _certs_cache["fetched_at"] < _CERT_TTL_SECONDS and _certs_cache["keys"]:
        return _certs_cache["keys"]

    response = requests.get(GOOGLE_CERTS_URL, timeout=10)
    response.raise_for_status()
    payload = response.json()

    keys: dict[str, rsa.RSAPublicKey] = {}
    for entry in payload.get("keys", []):
        try:
            modulus = int.from_bytes(
                base64.urlsafe_b64decode(entry["n"] + "=" * (-len(entry["n"]) % 4)),
                "big",
            )
            exponent = int.from_bytes(
                base64.urlsafe_b64decode(entry["e"] + "=" * (-len(entry["e"]) % 4)),
                "big",
            )
            keys[entry["kid"]] = rsa.RSAPublicNumbers(e=exponent, n=modulus).public_key()
        except Exception:  # a single malformed key must not break the rest
            logger.warning("Skipped a Google signing key with kid=%r", entry.get("kid"))
            continue

    if not keys:
        raise AuthError("Could not read Google's signing keys.", status=503)

    _certs_cache.update({"fetched_at": now, "keys": keys})
    return keys


def verify_google_token(credential: str) -> dict[str, Any]:
    """Verify google token."""
    if not GOOGLE_CLIENT_ID:
        raise AuthError(
            "Google sign-in is not configured on this server.", status=503
        )

    parts = (credential or "").split(".")
    if len(parts) != 3:
        raise AuthError("Malformed Google credential.", status=400)

    header_segment, payload_segment, signature_segment = parts

    def decode(segment: str) -> dict[str, Any]:
        padded = segment + "=" * (-len(segment) % 4)
        return json.loads(base64.urlsafe_b64decode(padded))

    try:
        header = decode(header_segment)
        claims = decode(payload_segment)
        signature = base64.urlsafe_b64decode(
            signature_segment + "=" * (-len(signature_segment) % 4)
        )
    except Exception as exc:
        raise AuthError("Malformed Google credential.", status=400) from exc

    if header.get("alg") != "RS256":
        raise AuthError("Unexpected Google token algorithm.", status=400)

    key = _google_public_keys().get(header.get("kid", ""))
    if key is None:
        raise AuthError("Google token was signed by an unknown key.", status=400)

    try:
        key.verify(signature, f"{header_segment}.{payload_segment}".encode("ascii"), padding.PKCS1v15(), hashes.SHA256())
    except InvalidSignature as exc:
        raise AuthError("Google token signature is invalid.", status=400) from exc

    if claims.get("aud") != GOOGLE_CLIENT_ID:
        raise AuthError(
            "This Google token was issued for a different application.", status=400
        )
    if claims.get("iss") not in GOOGLE_ISSUERS:
        raise AuthError("Unexpected Google token issuer.", status=400)
    if not claims.get("sub"):
        raise AuthError("Google token has no subject.", status=400)

    now = int(time.time())
    expiry = int(claims.get("exp") or 0)
    if expiry and expiry < now:
        raise AuthError("Google token has expired. Please sign in again.", status=400)

    if not claims.get("email_verified"):
        raise AuthError(
            "Your Google account's email is not verified, so it cannot be used to sign in.",
            status=400,
        )

    return claims


def make_pending_token(claims: dict[str, Any]) -> str:
    body = {
        "sub": claims["sub"],
        "email": (claims.get("email") or "").lower(),
        "name": claims.get("name") or (claims.get("email") or "").split("@")[0],
        "exp": int(time.time()) + PENDING_TTL_SECONDS,
    }
    raw = base64.urlsafe_b64encode(json.dumps(body).encode("utf-8")).decode("ascii")
    signature = hmac.new(_PENDING_SECRET, raw.encode("ascii"), hashlib.sha256).hexdigest()
    return f"{raw}.{signature}"


def read_pending_token(token: str) -> dict[str, Any]:
    if not token or "." not in token:
        raise AuthError("This sign-in link has expired. Please sign in again.", status=400)
    raw, signature = token.rsplit(".", 1)
    expected = hmac.new(_PENDING_SECRET, raw.encode("ascii"), hashlib.sha256).hexdigest()
    if not hmac.compare_digest(signature, expected):
        raise AuthError("This sign-in link is not valid.", status=400)
    try:
        body = json.loads(base64.urlsafe_b64decode(raw + "=" * (-len(raw) % 4)))
    except Exception as exc:
        raise AuthError("This sign-in link is not valid.", status=400) from exc
    if body.get("exp", 0) < time.time():
        raise AuthError("This sign-in link has expired. Please sign in again.", status=400)
    return body


def register(
    name: str,
    age: int,
    email: str,
    mobile: str,
    password: str,
    confirm: str,
) -> tuple[dict[str, Any], str]:
    """Register."""
    try:
        clean_name, clean_email = auth_db.validate_registration(
            name, age, email, mobile, password, confirm
        )
    except ValidationError as exc:
        raise AuthError(exc.message, status=400, field=exc.field) from exc

    if auth_db.get_user_by_email(clean_email):
        raise AuthError(
            "An account already exists for this email address. Sign in instead.",
            status=409,
            field="email",
        )

    password_hash = auth_db.hash_password(password)
    try:
        user_id = auth_db.create_user(clean_name, age, clean_email, mobile, password_hash)
    except Exception as exc:  # sqlite3.IntegrityError
        raise AuthError(
            "An account already exists for this email address. Sign in instead.",
            status=409,
            field="email",
        ) from exc

    token, _ = auth_db.create_session(user_id)
    return auth_db.public_user(auth_db.get_user_by_id(user_id)), token


def login(email: str, password: str) -> tuple[dict[str, Any], str]:
    row = auth_db.get_user_by_email(email)
    if row is None:
        auth_db.verify_password(password, "$2b$12$" + "." * 53)
        raise AuthError("Email or password is incorrect.", status=401)

    if not auth_db.verify_password(password, row["password_hash"]):
        if row["google_sub"]:
            raise AuthError(
                "This account uses Google sign-in. Use the Google button, or set a "
                "password with 'Forgot password'.",
                status=401,
            )
        raise AuthError("Email or password is incorrect.", status=401)

    token, _ = auth_db.create_session(row["id"])
    return auth_db.public_user(row), token


def google_sign_in(credential: str) -> dict[str, Any]:
    """Google sign in."""
    claims = verify_google_token(credential)
    sub = claims["sub"]
    email = (claims.get("email") or "").strip().lower()
    if not email:
        raise AuthError("Your Google account did not share an email address.", status=400)

    row = auth_db.get_user_by_google_sub(sub)
    if row is None:
        existing = auth_db.get_user_by_email(email)
        if existing is not None:
            if existing["google_sub"] and existing["google_sub"] != sub:
                raise AuthError(
                    "That email is already linked to a different Google account.",
                    status=409,
                )
            auth_db.set_google_sub(existing["id"], sub)
            row = auth_db.get_user_by_id(existing["id"])

    if row is not None:
        token, _ = auth_db.create_session(row["id"])
        return {
            "status": "signed_in",
            "user": auth_db.public_user(row),
            "token": token,
        }

    return {
        "status": "needs_profile",
        "pending_token": make_pending_token(claims),
        "email": email,
        "name": claims.get("name") or email.split("@")[0],
    }


def google_complete_profile(
    pending_token: str, age: int, mobile: str, name: str | None = None
) -> tuple[dict[str, Any], str]:
    """"""
    body = read_pending_token(pending_token)
    email = body["email"]
    sub = body["sub"]
    final_name = (name or body.get("name") or email.split("@")[0]).strip()

    if auth_db.get_user_by_email(email):
        raise AuthError(
            "An account already exists for this email. Sign in instead.", status=409
        )

    try:
        auth_db.validate_registration(
            final_name, age, email, mobile, "google-signin-placeholder", "google-signin-placeholder"
        )
    except ValidationError as exc:
        raise AuthError(exc.message, status=400, field=exc.field) from exc

    try:
        user_id = auth_db.create_user(
            final_name, age, email, mobile, password_hash=None, google_sub=sub
        )
    except Exception as exc:
        raise AuthError("Could not create the account.", status=409) from exc

    token, _ = auth_db.create_session(user_id)
    return auth_db.public_user(auth_db.get_user_by_id(user_id)), token


def request_password_reset(email: str) -> dict[str, Any]:
    """Request password reset."""
    row = auth_db.get_user_by_email(email)
    if row is None:
        return {"sent": True, "delivery": "none", "expires_in_minutes": auth_db.RESET_MINUTES}

    code, expires = auth_db.create_reset_code(row["id"])

    logger.warning(
        "Password reset code for %s: %s (expires %s). "
        "It is in this log because no mail transport is configured; "
        "set AUTH_EXPOSE_RESET_CODES=1 to also return it over HTTP (demo only).",
        row["email"],
        code,
        expires,
    )

    payload: dict[str, Any] = {
        "sent": True,
        "delivery": "server_log",
        "expires_in_minutes": auth_db.RESET_MINUTES,
        "note": (
            "Email delivery is not configured on this server, so the reset code "
            "was written to the server log instead of being emailed."
        ),
    }
    if EXPOSE_RESET_CODES:
        payload["delivery"] = "shown_in_response"
        payload["code"] = code
        payload["expires_at"] = expires
    return payload


def complete_password_reset(email: str, code: str, password: str, confirm: str) -> None:
    if len(password or "") < auth_db.MIN_PASSWORD_LENGTH:
        raise AuthError(
            f"Password must be at least {auth_db.MIN_PASSWORD_LENGTH} characters.",
            status=400,
            field="password",
        )
    if len(password.encode("utf-8")) > auth_db.MAX_PASSWORD_BYTES:
        raise AuthError(
            f"Password is too long (limit {auth_db.MAX_PASSWORD_BYTES} bytes).",
            status=400,
            field="password",
        )
    if password != confirm:
        raise AuthError("Passwords do not match.", status=400, field="confirm")

    claimed = auth_db.claim_reset_code(email, code)
    if claimed is None:
        raise AuthError("That reset code is wrong or has expired.", status=400, field="code")

    auth_db.set_password(claimed["user_id"], password)

    import auth_db as _db

    conn = _db.get_auth_db()
    try:
        conn.execute("DELETE FROM sessions WHERE user_id = ?", (claimed["user_id"],))
        conn.commit()
    finally:
        conn.close()


def update_profile(
    user_id: int, name: str | None, age: int | None, mobile: str | None
) -> dict[str, Any]:
    """Update profile."""
    current = auth_db.get_user_by_id(user_id)
    if current is None:
        raise AuthError("Account not found.", status=404)

    final_name = current["name"] if name is None else name
    final_age = current["age"] if age is None else age
    final_mobile = current["mobile"] if mobile is None else mobile

    try:
        auth_db.validate_registration(
            final_name, final_age, current["email"], final_mobile,
            "google-signin-placeholder", "google-signin-placeholder",
        )
    except ValidationError as exc:
        raise AuthError(exc.message, status=400, field=exc.field) from exc

    auth_db.update_user_profile(user_id, final_name, final_age, final_mobile)
    return auth_db.public_user(auth_db.get_user_by_id(user_id))


def user_from_token(token: str | None) -> dict[str, Any] | None:
    row = auth_db.user_for_token(token)
    return auth_db.public_user(row) if row is not None else None


def require_user(token: str | None) -> dict[str, Any]:
    user = user_from_token(token)
    if user is None:
        raise AuthError("Sign in to continue.", status=401)
    return user


def logout(token: str | None) -> None:
    if token:
        auth_db.delete_session(token)