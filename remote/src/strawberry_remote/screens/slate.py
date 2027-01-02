"""The status screen as Cord takes it: a picture drawn when asked for."""

from typing import final

from strawberry_cord import Plan

from strawberry_remote.screens.slate_art import SlateArt


@final
class Slate:
    """Draws `art` at the stream's size. Cord asks again every second and sends it
    when it changed."""

    def __init__(self, art: SlateArt, plan: Plan) -> None:
        self._art = art
        self._plan = plan

    @property
    def title(self) -> str | None:
        return None

    def render(self) -> bytes:
        return self._art.png(self._plan.width, self._plan.height)
