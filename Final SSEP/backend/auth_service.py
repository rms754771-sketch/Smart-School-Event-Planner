"""Password hashing and signed bearer-token helpers for SSEP."""
import base64
import hashlib
import hmac
import json
import os
import secrets
import time
from pathlib import Path

PBKDF2_ITERATIONS = 310_000
TOKEN_TTL_SECONDS = 8 * 60 * 60


def hash_password(password: str) -> str:
    if len(password) < 10:
        raise ValueError("Password must be at least 10 characters long.")
    salt = secrets.token_bytes(16)
    digest = hashlib.pbkdf2_hmac("sha256", password.encode(), salt, PBKDF2_ITERATIONS)
    return "pbkdf2_sha256${}${}${}".format(
        PBKDF2_ITERATIONS,
        base64.urlsafe_b64encode(salt).decode().rstrip("="),
        base64.urlsafe_b64encode(digest).decode().rstrip("="),
    )


def verify_password(password: str, encoded: str) -> bool:
    try:
        scheme, rounds, salt_text, digest_text = encoded.split("$", 3)
        if scheme != "pbkdf2_sha256":
            return False
        decode = lambda value: base64.urlsafe_b64decode(value + "=" * (-len(value) % 4))
        expected = decode(digest_text)
        actual = hashlib.pbkdf2_hmac("sha256", password.encode(), decode(salt_text), int(rounds))
        return hmac.compare_digest(actual, expected)
    except (ValueError, TypeError):
        return False


def _secret() -> bytes:
    value = os.getenv("SSEP_AUTH_SECRET", "").strip()
    if len(value) < 32:
        # The running process did not receive the value (for example an empty Windows environment
        # variable shadows it, or the server started before .env was edited). Read backend/.env directly.
        try:
            from dotenv import dotenv_values
            value = (dotenv_values(Path(__file__).with_name(".env")).get("SSEP_AUTH_SECRET") or "").strip()
        except Exception:
            value = ""
    if len(value) < 32:
        raise RuntimeError("SSEP_AUTH_SECRET must be set to a random value of at least 32 characters.")
    return value.encode()


def auth_secret_configured() -> bool:
    """True when a usable signing secret is available. Never returns or logs the secret itself."""
    try:
        _secret()
        return True
    except RuntimeError:
        return False


def create_token(user_id: int, username: str, role: str) -> str:
    payload = {"sub": user_id, "username": username, "role": role,
               "exp": int(time.time()) + TOKEN_TTL_SECONDS}
    body = base64.urlsafe_b64encode(json.dumps(payload, separators=(",", ":")).encode()).decode().rstrip("=")
    signature = hmac.new(_secret(), body.encode(), hashlib.sha256).digest()
    sig = base64.urlsafe_b64encode(signature).decode().rstrip("=")
    return body + "." + sig


def verify_token(token: str) -> dict | None:
    try:
        body, supplied = token.split(".", 1)
        expected = base64.urlsafe_b64encode(
            hmac.new(_secret(), body.encode(), hashlib.sha256).digest()
        ).decode().rstrip("=")
        if not hmac.compare_digest(expected, supplied):
            return None
        payload = json.loads(base64.urlsafe_b64decode(body + "=" * (-len(body) % 4)))
        if int(payload.get("exp", 0)) <= int(time.time()):
            return None
        return payload
    except (ValueError, TypeError, RuntimeError, json.JSONDecodeError):
        return None
