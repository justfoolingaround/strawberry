"""Who is allowed in: the guard every route sits behind, and login and logout."""

import asyncio
from http import HTTPStatus

from fastapi import APIRouter, HTTPException, Request, Response
from fastapi.params import Depends as DependsMarker

from strawberry_remote.log import get_logger
from strawberry_remote.models import LoginRequest
from strawberry_remote.web.auth import Authenticator
from strawberry_remote.web.constants import COOKIE_NAME
from strawberry_remote.web.routes.constants import WRONG_PASSWORD_DELAY_SECONDS

logger = get_logger("login")


def session_guard(auth: Authenticator) -> DependsMarker:
    """A dependency that answers 401 unless the request carries a live session."""

    def require_session(request: Request) -> None:
        if not auth.valid(request.cookies.get(COOKIE_NAME)):
            raise HTTPException(HTTPStatus.UNAUTHORIZED, "not logged in")

    return DependsMarker(require_session)


def client_id(request: Request, *, trust_proxy: bool = False) -> str:
    """Who is asking: the connection's address, or behind a proxy the one it
    forwarded (the last hop is the proxy's own and is not forgeable)."""
    if trust_proxy:
        forwarded = request.headers.get("x-forwarded-for", "")
        if forwarded:
            return forwarded.split(",")[-1].strip()
    return request.client.host if request.client else "unknown"


def login_routes(
    auth: Authenticator,
    *,
    secure_cookies: bool,
    trust_proxy: bool = False,
    base_path: str = "",
) -> APIRouter:
    router = APIRouter()

    @router.post("/api/login", status_code=HTTPStatus.NO_CONTENT)
    async def login(body: LoginRequest, request: Request) -> Response:
        who = client_id(request, trust_proxy=trust_proxy)
        if auth.locked_out(who):
            logger.warning("login refused for {}: too many attempts", who)
            raise HTTPException(
                HTTPStatus.TOO_MANY_REQUESTS, "too many attempts; wait a minute"
            )
        token = auth.login(who, body.password)
        if token is None:
            logger.warning("login failed for {}: wrong password", who)
            await asyncio.sleep(WRONG_PASSWORD_DELAY_SECONDS)
            raise HTTPException(HTTPStatus.UNAUTHORIZED, "wrong password")
        logger.info("login accepted for {}", who)
        response = Response(status_code=HTTPStatus.NO_CONTENT)
        response.set_cookie(
            COOKIE_NAME,
            token,
            max_age=int(auth.session_seconds),
            httponly=True,
            samesite="strict",
            secure=secure_cookies,
            path=base_path or "/",
        )
        return response

    @router.get("/api/health")
    async def health() -> dict[str, bool]:
        return {"ok": True}

    @router.post("/api/logout", status_code=HTTPStatus.NO_CONTENT)
    async def logout(request: Request) -> Response:
        auth.logout(request.cookies.get(COOKIE_NAME))
        response = Response(status_code=HTTPStatus.NO_CONTENT)
        response.delete_cookie(COOKIE_NAME, path=base_path or "/")
        return response

    return router
