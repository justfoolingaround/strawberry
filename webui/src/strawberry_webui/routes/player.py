"""Transport controls."""

from fastapi import APIRouter
from fastapi.params import Depends as DependsMarker

from strawberry.app.models import SeekRequest, State
from strawberry.app.player.controller import Controller


def player_routes(controller: Controller, guard: DependsMarker) -> APIRouter:
    router = APIRouter(dependencies=[guard])

    @router.post("/api/player/play")
    async def play() -> State:
        return await controller.play()

    @router.post("/api/player/pause")
    async def pause() -> State:
        return controller.pause()

    @router.post("/api/player/resume")
    async def resume() -> State:
        return controller.resume()

    @router.post("/api/player/stop")
    async def stop() -> State:
        return await controller.stop()

    @router.post("/api/player/skip")
    async def skip() -> State:
        return await controller.skip()

    @router.post("/api/player/seek")
    async def seek(body: SeekRequest) -> State:
        return controller.seek(body.position, body.delta)

    return router
