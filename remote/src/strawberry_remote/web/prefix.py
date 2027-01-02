"""Serve under a URL prefix, whether or not the reverse proxy strips it."""

from typing import cast

from starlette.responses import RedirectResponse
from starlette.types import ASGIApp, Receive, Scope, Send

from strawberry_remote.web.constants import REDIRECT_PERMANENT


class UnderPrefix:
    """`/strawberry/api/x` and `/api/x` both reach `/api/x`; `/strawberry` goes
    to `/strawberry/`, because the page's own links are relative to a folder."""

    def __init__(self, app: ASGIApp, prefix: str) -> None:
        self.app: ASGIApp = app
        self.prefix: str = prefix

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] in ("http", "websocket"):
            path = cast("str", scope["path"])
            if path == self.prefix and scope["type"] == "http":
                query = cast("bytes", scope.get("query_string", b"")).decode()
                target = f"{self.prefix}/" + (f"?{query}" if query else "")
                response = RedirectResponse(target, REDIRECT_PERMANENT)
                await response(scope, receive, send)
                return
            if path.startswith(f"{self.prefix}/"):
                stripped = path[len(self.prefix) :]
                scope = {
                    **scope,
                    "path": stripped,
                    "raw_path": stripped.encode(),
                    "root_path": self.prefix,
                }
        await self.app(scope, receive, send)
