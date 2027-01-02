"""The queue: adding, removing and reordering."""

from typing import Annotated

from fastapi import APIRouter, Query
from fastapi.params import Depends as DependsMarker

from strawberry_remote.constants import URL_LIMIT
from strawberry_remote.models import (
    EnqueueManyRequest,
    EnqueueRequest,
    ListingOut,
    MoveRequest,
    State,
)
from strawberry_remote.player.controller import Controller


def queue_routes(controller: Controller, guard: DependsMarker) -> APIRouter:
    router = APIRouter(dependencies=[guard])

    @router.post("/api/queue")
    async def enqueue(body: EnqueueRequest) -> State:
        return await controller.enqueue(body)

    @router.post("/api/queue/many")
    async def enqueue_many(body: EnqueueManyRequest) -> State:
        return await controller.enqueue_many(body)

    @router.get("/api/listing")
    async def listing(
        url: Annotated[str, Query(min_length=1, max_length=URL_LIMIT)],
    ) -> ListingOut:
        return await controller.listing(url)

    @router.post("/api/queue/clear")
    async def clear() -> State:
        return controller.clear()

    @router.delete("/api/queue/{item_id}")
    async def remove(item_id: str) -> State:
        return controller.remove(item_id)

    @router.post("/api/queue/{item_id}/move")
    async def move(item_id: str, body: MoveRequest) -> State:
        return controller.move(item_id, body.to)

    return router
