"""Tests for single-user login (no network or database access needed)."""

import pytest
from fastapi import Depends, FastAPI
from fastapi.testclient import TestClient

import auth
from main import app as real_app
from routes.auth import router as auth_router

PASSWORD = "correct horse battery staple"


@pytest.fixture(autouse=True)
def env(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("APP_PASSWORD", PASSWORD)
    monkeypatch.setenv("SESSION_SECRET", "test-secret-not-used-anywhere-else")
    monkeypatch.setenv("SESSION_DAYS", "30")
    # TestClient talks plain http, and httpx won't send Secure cookies over http.
    monkeypatch.setenv("COOKIE_SECURE", "false")
    auth.reset_rate_limits()


@pytest.fixture
def client() -> TestClient:
    """A small app with the real auth routes and one protected route, so the
    tests never touch Nightscout or the annotations database."""
    app = FastAPI()
    app.add_exception_handler(auth.AuthError, auth.auth_error_handler)
    app.include_router(auth_router, prefix="/api")

    @app.get("/api/protected", dependencies=[Depends(auth.require_auth)])
    async def protected() -> dict:
        return {"data": "secret", "error": None}

    return TestClient(app)


def login(client: TestClient, password: str = PASSWORD):
    return client.post("/api/auth/login", json={"password": password})


# --- tokens ---------------------------------------------------------------------

def test_token_round_trip() -> None:
    assert auth.token_is_valid(auth.make_token())


def test_token_expires() -> None:
    token = auth.make_token(now=1_000_000)
    assert auth.token_is_valid(token, now=1_000_000 + 29 * 86400)
    assert not auth.token_is_valid(token, now=1_000_000 + 31 * 86400)


def test_tampered_token_rejected() -> None:
    version, expires_at, sig = auth.make_token().split(".")
    later = str(int(expires_at) + 365 * 86400)
    assert not auth.token_is_valid(f"{version}.{later}.{sig}")
    assert not auth.token_is_valid(f"{version}.{expires_at}.{'0' * len(sig)}")
    assert not auth.token_is_valid("garbage")
    assert not auth.token_is_valid("")
    assert not auth.token_is_valid(None)


def test_changing_secret_invalidates_tokens(monkeypatch: pytest.MonkeyPatch) -> None:
    token = auth.make_token()
    monkeypatch.setenv("SESSION_SECRET", "a-different-secret")
    assert not auth.token_is_valid(token)


# --- login flow -------------------------------------------------------------------

def test_protected_route_needs_login(client: TestClient) -> None:
    r = client.get("/api/protected")
    assert r.status_code == 401
    assert r.json() == {"data": None, "error": "Not logged in"}


def test_wrong_password(client: TestClient) -> None:
    r = login(client, "nope")
    assert r.status_code == 401
    assert r.json()["error"] == "Wrong password"
    assert auth.COOKIE_NAME not in r.cookies
    assert client.get("/api/protected").status_code == 401


def test_login_then_access_then_logout(client: TestClient) -> None:
    assert client.get("/api/auth/me").json()["data"] == {"authenticated": False}

    r = login(client)
    assert r.status_code == 200
    assert r.json() == {"data": {"authenticated": True}, "error": None}
    assert client.get("/api/auth/me").json()["data"] == {"authenticated": True}
    assert client.get("/api/protected").json()["data"] == "secret"

    client.post("/api/auth/logout")
    assert client.get("/api/auth/me").json()["data"] == {"authenticated": False}
    assert client.get("/api/protected").status_code == 401


def test_cookie_flags(client: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("COOKIE_SECURE", "true")
    header = login(client).headers["set-cookie"].lower()
    assert "httponly" in header
    assert "secure" in header
    assert "samesite=lax" in header
    assert f"max-age={30 * 86400}" in header


def test_cookie_secure_defaults_on(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("COOKIE_SECURE")
    assert auth.cookie_secure()


def test_not_configured(client: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("APP_PASSWORD")
    r = login(client, "")
    assert r.status_code == 503
    assert r.json()["error"] == "Login is not configured"


def test_empty_password_never_matches_when_unset(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("APP_PASSWORD", "")
    assert not auth.check_password("")


# --- rate limiting ---------------------------------------------------------------

def test_rate_limit_after_failures(client: TestClient) -> None:
    for _ in range(auth.MAX_FAILURES):
        assert login(client, "nope").status_code == 401
    # Locked out, even with the right password.
    r = login(client)
    assert r.status_code == 429
    assert client.get("/api/protected").status_code == 401


def test_rate_limit_window_expires() -> None:
    ip = "203.0.113.7"
    for i in range(auth.MAX_FAILURES):
        auth.record_failure(ip, now=1000 + i)
    assert auth.is_rate_limited(ip, now=1010)
    assert not auth.is_rate_limited(ip, now=1000 + auth.FAILURE_WINDOW_SECONDS + auth.MAX_FAILURES)


def test_success_clears_failures(client: TestClient) -> None:
    for _ in range(auth.MAX_FAILURES - 1):
        login(client, "nope")
    assert login(client).status_code == 200
    for _ in range(auth.MAX_FAILURES - 1):
        assert login(client, "nope").status_code == 401


def test_rate_limit_is_per_client_ip(client: TestClient) -> None:
    for _ in range(auth.MAX_FAILURES):
        client.post(
            "/api/auth/login",
            json={"password": "nope"},
            headers={"X-Forwarded-For": "198.51.100.1"},
        )
    other = client.post(
        "/api/auth/login",
        json={"password": PASSWORD},
        headers={"X-Forwarded-For": "198.51.100.2"},
    )
    assert other.status_code == 200


# --- the real app ------------------------------------------------------------------

@pytest.mark.parametrize(
    "path",
    [
        "/api/glucose",
        "/api/insulin",
        "/api/carbs",
        "/api/site-changes",
        "/api/activities",
        "/api/annotations",
        "/api/heart-rate",
        "/health/nightscout",
    ],
)
def test_real_routes_are_protected(path: str) -> None:
    # Not used as a context manager, so the app's startup (init_db) doesn't run.
    r = TestClient(real_app).get(path)
    assert r.status_code == 401, path


def test_real_health_is_open() -> None:
    assert TestClient(real_app).get("/health").status_code == 200
