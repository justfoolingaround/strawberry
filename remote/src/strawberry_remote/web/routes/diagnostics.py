"""Surveying this machine's encoders and decoders, and what the survey advised."""

from fastapi import APIRouter
from fastapi.params import Depends as DependsMarker

from strawberry_remote.diagnostics import DiagnosticsStatus
from strawberry_remote.player.controller import Controller


def diagnostics_routes(controller: Controller, guard: DependsMarker) -> APIRouter:
    router = APIRouter(dependencies=[guard])

    @router.get("/api/diagnostics")
    async def status() -> DiagnosticsStatus:
        """The survey running now, or the last one: every probe and the advice."""
        return controller.diagnostics()

    @router.post("/api/diagnostics")
    async def start() -> DiagnosticsStatus:
        """Start a survey (a few minutes on a Raspberry Pi; not while playing)."""
        return controller.start_diagnostics()

    @router.delete("/api/diagnostics")
    async def cancel() -> DiagnosticsStatus:
        """Stop the running survey after the probe in hand."""
        return controller.cancel_diagnostics()

    return router
