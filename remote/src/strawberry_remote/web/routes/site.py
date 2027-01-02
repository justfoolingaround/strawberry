"""The web app itself: its page and assets."""

from http import HTTPStatus
from importlib import resources
from pathlib import Path

from fastapi import APIRouter, HTTPException
from fastapi.responses import FileResponse


def static_dir() -> Path:
    return Path(str(resources.files("strawberry_remote.web") / "static"))


def site_routes(root: Path) -> APIRouter:
    """Empty when there is no built page to serve."""
    router = APIRouter()
    index = root / "index.html"
    if not index.is_file():
        return router

    @router.get("/", include_in_schema=False)
    async def home() -> FileResponse:
        return FileResponse(index, headers={"Cache-Control": "no-cache"})

    @router.get("/{name:path}", include_in_schema=False)
    async def asset(name: str) -> FileResponse:
        if name.startswith("api/"):
            raise HTTPException(HTTPStatus.NOT_FOUND)
        path = (root / name).resolve()
        if root.resolve() not in path.parents or not path.is_file():
            raise HTTPException(HTTPStatus.NOT_FOUND)
        return FileResponse(path)

    return router
