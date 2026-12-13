"""Authentication helpers: salted PBKDF2 passwords, signed session cookies, and device tokens."""
from __future__ import annotations

import base64
import hashlib
import hmac
import json
import secrets
import time
from typing import Any, Optional

SESSION_COOKIE_NAME = "smartdesk_session"
SESSION_TTL_SECONDS = 7 * 24 * 3600


def hash_password(password: str, salt: Optional[str] = None) -> tuple[str, str]:
    """Return (hex_hash, hex_salt) using PBKDF2-HMAC-SHA256."""
    use_salt = salt or secrets.token_hex(16)
    digest = hashlib.pbkdf2_hmac(
        "sha256",
        password.encode("utf-8"),
        use_salt.encode("utf-8"),
        120_000,
    )
    return digest.hex(), use_salt


def verify_password(password: str, expected_hash: str, salt: str) -> bool:
    if not password or not expected_hash or not salt:
        return False
    actual, _ = hash_password(password, salt)
    return hmac.compare_digest(actual, expected_hash)


def hash_token(raw_token: str) -> str:
    return hashlib.sha256(raw_token.encode("utf-8")).hexdigest()


def generate_device_token() -> str:
    return "sd_" + secrets.token_urlsafe(32)


def generate_activation_code() -> str:
    return f"{secrets.randbelow(900000) + 100000:06d}"


def mask_secret(value: str) -> str:
    val = (value or "").strip()
    if not val:
        return ""
    if len(val) <= 8:
        return "*" * len(val)
    return f"{val[:4]}...{val[-4:]}"


def sign_session_cookie(secret: str, username: str = "admin", ttl: int = SESSION_TTL_SECONDS) -> str:
    payload = {"u": username, "exp": int(time.time()) + ttl, "n": secrets.token_hex(6)}
    body = base64.urlsafe_b64encode(json.dumps(payload, separators=(",", ":")).encode("utf-8")).decode("ascii")
    sig = hmac.new(secret.encode("utf-8"), body.encode("ascii"), hashlib.sha256).hexdigest()
    return f"{body}.{sig}"


def verify_session_cookie(secret: str, cookie_value: str) -> Optional[dict[str, Any]]:
    if not secret or not cookie_value or "." not in cookie_value:
        return None
    body, sig = cookie_value.rsplit(".", 1)
    expected = hmac.new(secret.encode("utf-8"), body.encode("ascii"), hashlib.sha256).hexdigest()
    if not hmac.compare_digest(sig, expected):
        return None
    try:
        padded = body + "=" * (-len(body) % 4)
        data = json.loads(base64.urlsafe_b64decode(padded.encode("ascii")).decode("utf-8"))
        if int(data.get("exp", 0)) < int(time.time()):
            return None
        return data
    except Exception:
        return None


def extract_bearer_token(headers: Any) -> str:
    if not headers:
        return ""
    try:
        auth = headers.get("Authorization", "") or ""
    except AttributeError:
        return ""
    if not auth.startswith("Bearer "):
        return ""
    return auth[7:].strip()
