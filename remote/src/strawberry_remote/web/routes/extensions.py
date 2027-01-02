"""What each extension is, and what may be set for it."""

from http import HTTPStatus

from fastapi import APIRouter, HTTPException
from fastapi.params import Depends as DependsMarker

from strawberry_remote.extensions import Report, SettingsForm, SettingsRefused
from strawberry_remote.models import ExtensionSettingsChange
from strawberry_remote.player.controller import Controller


def extension_routes(controller: Controller, guard: DependsMarker) -> APIRouter:
    router = APIRouter(dependencies=[guard])
    extensions = controller.extensions

    @router.get("/api/extensions")
    async def listed() -> list[Report]:
        """Every extension that was found, whether it loaded, and if it has settings."""
        return extensions.report()

    @router.get("/api/extensions/{extension_id}/settings")
    async def settings(extension_id: str) -> SettingsForm:
        try:
            return extensions.settings_form(extension_id)
        except LookupError as exc:
            raise HTTPException(HTTPStatus.NOT_FOUND, str(exc)) from None

    @router.put("/api/extensions/{extension_id}/settings")
    async def change(extension_id: str, body: ExtensionSettingsChange) -> SettingsForm:
        try:
            return extensions.change_settings(extension_id, body.values)
        except LookupError as exc:
            raise HTTPException(HTTPStatus.NOT_FOUND, str(exc)) from None
        except SettingsRefused as exc:
            raise HTTPException(
                HTTPStatus.UNPROCESSABLE_ENTITY, {"problems": exc.problems}
            ) from None

    return router
