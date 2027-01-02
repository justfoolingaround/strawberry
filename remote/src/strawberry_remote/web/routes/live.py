"""What changes while you watch: artwork, the preview, and the push channel."""

import asyncio
import contextlib
from collections.abc import AsyncIterator
from http import HTTPStatus

from fastapi import APIRouter, WebSocket, WebSocketDisconnect
from fastapi.params import Depends as DependsMarker
from fastapi.responses import Response, StreamingResponse
from starlette.websockets import WebSocketState

from strawberry_remote.player.controller import Controller
from strawberry_remote.web.auth import Authenticator
from strawberry_remote.web.constants import COOKIE_NAME
from strawberry_remote.web.routes.constants import NO_STORE, WS_UNAUTHORIZED


def live_routes(
    controller: Controller, auth: Authenticator, guard: DependsMarker
) -> APIRouter:
    router = APIRouter()

    @router.get("/api/artwork.jpg", dependencies=[guard])
    async def artwork() -> Response:
        """A picture of what is playing now (not live): a client asks again
        every few seconds. 204 when there is nothing to show."""
        picture = await controller.artwork()
        if picture is None:
            return Response(status_code=HTTPStatus.NO_CONTENT, headers=NO_STORE)
        return Response(picture, media_type="image/jpeg", headers=NO_STORE)

    @router.get("/api/preview.mjpg", dependencies=[guard])
    async def preview() -> StreamingResponse:
        """The stream as it is sent, as motion JPEG an <img> can show."""
        frames = controller.watch()

        async def body() -> AsyncIterator[bytes]:
            try:
                async for jpeg in frames:
                    yield (
                        b"--frame\r\nContent-Type: image/jpeg\r\nContent-Length: "
                        + str(len(jpeg)).encode()
                        + b"\r\n\r\n"
                        + jpeg
                        + b"\r\n"
                    )
            finally:
                await frames.aclose()

        return StreamingResponse(
            body(),
            media_type="multipart/x-mixed-replace; boundary=frame",
            headers=NO_STORE,
        )

    @router.websocket("/api/ws")
    async def ws(socket: WebSocket) -> None:
        if not auth.valid(socket.cookies.get(COOKIE_NAME)):
            await socket.close(code=WS_UNAUTHORIZED)
            return
        await socket.accept()
        queue = controller.subscribe()
        receiver = asyncio.create_task(_drain_client(socket))
        try:
            while socket.client_state is WebSocketState.CONNECTED:
                getter = asyncio.create_task(queue.get())
                done, _ = await asyncio.wait(
                    {getter, receiver}, return_when=asyncio.FIRST_COMPLETED
                )
                if getter not in done:
                    _ = getter.cancel()
                    break
                await socket.send_json(getter.result())
        except (WebSocketDisconnect, RuntimeError):
            pass
        finally:
            _ = receiver.cancel()
            controller.unsubscribe(queue)

    return router


async def _drain_client(socket: WebSocket) -> None:
    """Read and discard: commands go over HTTP, but a close must be noticed."""
    with contextlib.suppress(WebSocketDisconnect, RuntimeError):
        while socket.client_state is WebSocketState.CONNECTED:
            _ = await socket.receive_text()
