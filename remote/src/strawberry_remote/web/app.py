"""The HTTP and WebSocket surface (see webui/API.md)."""

import contextlib
import time
from collections.abc import AsyncGenerator, Awaitable, Callable
from http import HTTPStatus
from pathlib import Path

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse, Response

from strawberry_remote.errors import CommandError
from strawberry_remote.log import get_logger
from strawberry_remote.player.controller import Controller
from strawberry_remote.search.service import Search
from strawberry_remote.web.auth import Authenticator
from strawberry_remote.web.prefix import UnderPrefix
from strawberry_remote.web.routes.diagnostics import diagnostics_routes
from strawberry_remote.web.routes.extensions import extension_routes
from strawberry_remote.web.routes.live import live_routes
from strawberry_remote.web.routes.player import player_routes
from strawberry_remote.web.routes.queue import queue_routes
from strawberry_remote.web.routes.search import search_routes
from strawberry_remote.web.routes.session import login_routes, session_guard
from strawberry_remote.web.routes.site import site_routes, static_dir
from strawberry_remote.web.routes.views import view_routes
from strawberry_remote.web.routes.voice import voice_routes

logger = get_logger("http")


def create_app(
    controller: Controller,
    auth: Authenticator,
    *,
    search: Search | None = None,
    secure_cookies: bool = False,
    trust_proxy: bool = False,
    base_path: str = "",
    developer_tools: bool = False,
    static: Path | None = None,
    start_controller: bool = True,
) -> FastAPI:
    finder = search if search is not None else Search(controller.extensions)

    @contextlib.asynccontextmanager
    async def lifespan(_: FastAPI) -> AsyncGenerator[None]:
        if start_controller:
            await controller.start()
        try:
            yield
        finally:
            await controller.close()
            await finder.close()

    app = FastAPI(
        title="strawberry-remote",
        lifespan=lifespan,
        docs_url=None,
        redoc_url=None,
        openapi_url=None,
    )

    @app.exception_handler(CommandError)
    async def command_error(request: Request, exc: CommandError) -> JSONResponse:
        logger.warning(
            "command rejected: {} {} -> {} {}",
            request.method,
            request.url.path,
            int(exc.status),
            exc,
        )
        return JSONResponse({"detail": str(exc)}, status_code=exc.status)

    @app.middleware("http")
    async def record_commands(
        request: Request, call_next: Callable[[Request], Awaitable[Response]]
    ) -> Response:
        started = time.perf_counter()
        response = await call_next(request)
        if request.method != "GET":
            logger.log(
                "INFO" if response.status_code < HTTPStatus.BAD_REQUEST else "WARNING",
                "{} {} -> {} in {:.0f} ms",
                request.method,
                request.url.path,
                response.status_code,
                (time.perf_counter() - started) * 1000,
            )
        return response

    if base_path:
        app.add_middleware(UnderPrefix, prefix=base_path)

    guard = session_guard(auth)
    app.include_router(
        login_routes(
            auth,
            secure_cookies=secure_cookies,
            trust_proxy=trust_proxy,
            base_path=base_path,
        )
    )
    app.include_router(
        view_routes(controller, finder, guard, developer_tools=developer_tools)
    )
    app.include_router(voice_routes(controller, guard))
    app.include_router(queue_routes(controller, guard))
    app.include_router(search_routes(finder, guard))
    app.include_router(extension_routes(controller, guard))
    app.include_router(diagnostics_routes(controller, guard))
    app.include_router(player_routes(controller, guard))
    app.include_router(live_routes(controller, auth, guard))
    app.include_router(site_routes(static if static is not None else static_dir()))
    return app
