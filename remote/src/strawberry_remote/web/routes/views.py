"""Read-only views of the player and what it can reach."""

from http import HTTPStatus

from fastapi import APIRouter, HTTPException
from fastapi.params import Depends as DependsMarker

from strawberry_remote.library.files import MediaFolder
from strawberry_remote.models import (
    Directory,
    ForgetPlay,
    Forgotten,
    Info,
    Listing,
    PlayedOut,
    State,
)
from strawberry_remote.player.controller import Controller
from strawberry_remote.quality.constants import (
    FRAME_RATES,
    MODES,
    PROFILES,
    RESOLUTIONS,
)
from strawberry_remote.quality.plan import codec_names
from strawberry_remote.search.service import Search
from strawberry_remote.stats.models import StatsOut
from strawberry_remote.web import __version__
from strawberry_remote.web.routes.constants import HISTORY_PAGE


def view_routes(
    controller: Controller,
    search: Search,
    guard: DependsMarker,
    *,
    developer_tools: bool = False,
) -> APIRouter:
    router = APIRouter(dependencies=[guard])

    @router.get("/api/info")
    async def info() -> Info:
        return Info(
            codecs=["auto", *codec_names()],
            modes=list(MODES),
            profiles=list(PROFILES),
            resolutions=["auto", *RESOLUTIONS],
            frame_rates=list(FRAME_RATES),
            media_browsing=controller.media is not None,
            search=search.sources(),
            version=__version__,
            developer_tools=developer_tools,
        )

    @router.get("/api/stats")
    async def stats() -> StatsOut:
        return controller.stats()

    @router.get("/api/state")
    async def state() -> State:
        return controller.state()

    @router.get("/api/directory")
    async def directory() -> Directory:
        return controller.directory()

    @router.get("/api/files")
    async def files(path: str = "") -> Listing:
        media: MediaFolder | None = controller.media
        if media is None:
            raise HTTPException(HTTPStatus.NOT_FOUND, "no media folder is configured")
        try:
            return media.list(path)
        except (ValueError, FileNotFoundError):
            raise HTTPException(HTTPStatus.NOT_FOUND, "no such folder") from None

    @router.get("/api/history")
    async def history(limit: int = HISTORY_PAGE) -> list[PlayedOut]:
        """What was played lately, newest first, and how each ended."""
        return controller.history(limit)

    @router.post("/api/history/forget")
    async def forget(body: ForgetPlay) -> Forgotten:
        """Take one thing out of the history: every play of it."""
        return Forgotten(removed=controller.forget_play(body.kind, body.detail))

    @router.delete("/api/history")
    async def clear_history() -> Forgotten:
        return Forgotten(removed=controller.clear_history())

    return router
