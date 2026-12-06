from fastapi import APIRouter, Request, Response
from pydantic import BaseModel

import auth

router = APIRouter()


class LoginRequest(BaseModel):
    password: str


class AuthStatus(BaseModel):
    authenticated: bool


def _status(authenticated: bool) -> dict:
    return {"data": AuthStatus(authenticated=authenticated).model_dump(), "error": None}


@router.post("/auth/login")
async def login(body: LoginRequest, request: Request, response: Response) -> dict:
    if not auth.is_configured():
        raise auth.AuthError(503, "Login is not configured")

    ip = auth.client_ip(request)
    if auth.is_rate_limited(ip):
        raise auth.AuthError(429, "Too many failed attempts. Try again in 15 minutes.")

    if not auth.check_password(body.password):
        auth.record_failure(ip)
        raise auth.AuthError(401, "Wrong password")

    auth.clear_failures(ip)
    response.set_cookie(
        key=auth.COOKIE_NAME,
        value=auth.make_token(),
        max_age=auth.session_seconds(),
        httponly=True,
        secure=auth.cookie_secure(),
        samesite="lax",
        path="/",
    )
    return _status(True)


@router.post("/auth/logout")
async def logout(response: Response) -> dict:
    response.delete_cookie(
        key=auth.COOKIE_NAME,
        httponly=True,
        secure=auth.cookie_secure(),
        samesite="lax",
        path="/",
    )
    return _status(False)


@router.get("/auth/me")
async def me(request: Request) -> dict:
    return _status(auth.token_is_valid(request.cookies.get(auth.COOKIE_NAME)))
