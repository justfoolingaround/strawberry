"""Search: what can be found to play."""

from typing import Annotated

from fastapi import APIRouter, Query
from fastapi.params import Depends as DependsMarker
from fastapi.responses import Response

from strawberry_remote.search.service import (
    DEFAULT_LIMIT,
    MAX_LIMIT,
    Search,
    SearchHit,
)

MAX_QUERY = 200
MAX_URL = 2000


def search_routes(search: Search, guard: DependsMarker) -> APIRouter:
    router = APIRouter(dependencies=[guard])

    @router.get("/api/search")
    async def find(
        q: Annotated[str, Query(min_length=1, max_length=MAX_QUERY)],
        source: str = "youtube",
        limit: Annotated[int, Query(ge=1, le=MAX_LIMIT)] = DEFAULT_LIMIT,
    ) -> list[SearchHit]:
        return await search.find(source, q, limit)

    @router.get("/api/picture")
    async def picture(url: Annotated[str, Query(max_length=MAX_URL)]) -> Response:
        """A thumbnail the source's own host only gives out with a referer."""
        body, kind = await search.picture(url)
        return Response(
            body, media_type=kind, headers={"Cache-Control": "private, max-age=86400"}
        )

    return router
