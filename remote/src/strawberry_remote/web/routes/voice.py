"""Joining and leaving channels, resuming a session, and the settings."""

from fastapi import APIRouter
from fastapi.params import Depends as DependsMarker

from strawberry_remote.models import JoinRequest, SettingsUpdate, State
from strawberry_remote.player.controller import Controller


def voice_routes(controller: Controller, guard: DependsMarker) -> APIRouter:
    router = APIRouter(dependencies=[guard])

    @router.post("/api/voice/join")
    async def join(body: JoinRequest) -> State:
        return await controller.join(body.channel_id, body.guild_id)

    @router.post("/api/voice/leave")
    async def leave() -> State:
        return await controller.leave()

    @router.post("/api/settings")
    async def settings(body: SettingsUpdate) -> State:
        return controller.update_settings(body)

    @router.post("/api/session/resume")
    async def resume_session() -> State:
        """Go back to the channel of the last session and carry on with its
        queue (offered in `State.resume` when it was not done automatically)."""
        return await controller.rejoin()

    return router
