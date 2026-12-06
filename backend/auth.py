"""
Single-user login (ADR-008).

One password (APP_PASSWORD) is checked by the backend. A successful login sets a
signed, HttpOnly session cookie. Signing uses SESSION_SECRET with HMAC-SHA256 from
the standard library, so there is no server-side session store: a cookie is valid
until its expiry time, or until SESSION_SECRET changes.

Environment:
    APP_PASSWORD         required; logins are refused while it is unset
    SESSION_SECRET       required; long random string used to sign cookies
    SESSION_DAYS         optional, default 30
    COOKIE_SECURE        optional, default true; set false only for local http
"""

import hashlib
import hmac
import os
import time
from collections import deque

from fastapi import Request
from fastapi.responses import JSONResponse

COOKIE_NAME = "bgc_session"
TOKEN_VERSION = "v1"

# Failed logins allowed per client IP within the window before returning 429.
MAX_FAILURES = 5
FAILURE_WINDOW_SECONDS = 15 * 60


class AuthError(Exception):
    def __init__(self, status_code: int, message: str) -> None:
        super().__init__(message)
        self.status_code = status_code
        self.message = message


async def auth_error_handler(request: Request, exc: Exception) -> JSONResponse:
    assert isinstance(exc, AuthError)
    return JSONResponse(
        status_code=exc.status_code,
        content={"data": None, "error": exc.message},
    )


# --- configuration -----------------------------------------------------------

def _password() -> str | None:
    return os.getenv("APP_PASSWORD") or None


def _secret() -> bytes | None:
    s = os.getenv("SESSION_SECRET")
    return s.encode() if s else None


def session_seconds() -> int:
    return int(os.getenv("SESSION_DAYS", "30")) * 24 * 60 * 60


def cookie_secure() -> bool:
    return os.getenv("COOKIE_SECURE", "true").strip().lower() not in ("false", "0", "no")


def is_configured() -> bool:
    return _password() is not None and _secret() is not None


# --- password and tokens -------------------------------------------------------

def check_password(candidate: str) -> bool:
    expected = _password()
    if expected is None:
        return False
    # Compare digests so the comparison time doesn't depend on the password length.
    return hmac.compare_digest(
        hashlib.sha256(candidate.encode()).digest(),
        hashlib.sha256(expected.encode()).digest(),
    )


def _sign(expires_at: int) -> str:
    secret = _secret()
    if secret is None:
        raise AuthError(503, "Login is not configured")
    msg = f"{TOKEN_VERSION}.{expires_at}".encode()
    return hmac.new(secret, msg, hashlib.sha256).hexdigest()


def make_token(now: float | None = None) -> str:
    expires_at = int((now if now is not None else time.time()) + session_seconds())
    return f"{TOKEN_VERSION}.{expires_at}.{_sign(expires_at)}"


def token_is_valid(token: str | None, now: float | None = None) -> bool:
    if not token or _secret() is None:
        return False
    parts = token.split(".")
    if len(parts) != 3 or parts[0] != TOKEN_VERSION or not parts[1].isdigit():
        return False
    expires_at = int(parts[1])
    if not hmac.compare_digest(parts[2], _sign(expires_at)):
        return False
    return expires_at > (now if now is not None else time.time())


# --- rate limiting -------------------------------------------------------------
# In memory, per process. Resets when the backend restarts, which is acceptable
# for a single-user app behind one uvicorn worker.

_failures: dict[str, deque[float]] = {}


def client_ip(request: Request) -> str:
    # In production Caddy is the only way in and sets X-Forwarded-For to the real
    # client IP, ignoring any value the client sent. The rightmost entry is the one
    # our own proxy added.
    forwarded = request.headers.get("x-forwarded-for")
    if forwarded:
        return forwarded.split(",")[-1].strip()
    return request.client.host if request.client else "unknown"


def _recent_failures(ip: str, now: float) -> deque[float]:
    q = _failures.setdefault(ip, deque())
    while q and q[0] <= now - FAILURE_WINDOW_SECONDS:
        q.popleft()
    if not q:
        # Drop empty entries so the dict doesn't grow without bound.
        _failures.pop(ip, None)
        q = deque()
    return q


def is_rate_limited(ip: str, now: float | None = None) -> bool:
    return len(_recent_failures(ip, now if now is not None else time.time())) >= MAX_FAILURES


def record_failure(ip: str, now: float | None = None) -> None:
    t = now if now is not None else time.time()
    q = _recent_failures(ip, t)
    q.append(t)
    _failures[ip] = q


def clear_failures(ip: str) -> None:
    _failures.pop(ip, None)


def reset_rate_limits() -> None:
    _failures.clear()


# --- dependency ------------------------------------------------------------------

async def require_auth(request: Request) -> None:
    """FastAPI dependency: rejects the request unless it carries a valid session cookie."""
    if not token_is_valid(request.cookies.get(COOKIE_NAME)):
        raise AuthError(401, "Not logged in")
