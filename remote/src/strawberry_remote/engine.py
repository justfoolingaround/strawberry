"""Who sends the media: this process, or a Straw Player node (`wire.engine`).

Straw Link is imported only when chosen: the Python engine runs without it."""

from __future__ import annotations

from pathlib import Path
from typing import TYPE_CHECKING, final

from strawberry_remote.common.logs import get_logger
from strawberry_remote.core.facade import Strawberry, VoiceSession
from strawberry_remote.core.playback import Playback
from strawberry_remote.core.playback.preview import Preview
from strawberry_remote.settings.schema import Wire

if TYPE_CHECKING:
    from strawberry_remote.straw.facade import LinkVoiceSession, StrawLink
    from strawberry_remote.straw.playback import RemotePlayback, RemotePreview

logger = get_logger("engine")

type AnyVoice = VoiceSession | LinkVoiceSession
type AnyPlayback = Playback | RemotePlayback
type AnyPreview = Preview | RemotePreview


@final
class Engine:
    """Joins voice channels through the engine the settings name."""

    def __init__(self, wire: Wire, survey: Path | None = None) -> None:
        self._wire = wire
        self._survey = survey
        self._link: StrawLink | None = None
        self._user: str | None = None

    @property
    def remote(self) -> bool:
        return self._wire.engine == "strawlink"

    async def join(
        self,
        client: Strawberry,
        channel_id: str,
        guild_id: str | None,
        *,
        region: str | None,
    ) -> AnyVoice:
        """Join `channel_id`; with Straw Link, its player sends the media."""
        if not self.remote:
            return await client.join(channel_id, guild_id, region=region)
        link = await self._started(client.gateway.user_id)
        return await link.join(client, channel_id, guild_id, region=region)

    async def _started(self, user_id: str) -> StrawLink:
        from strawberry_remote.straw.facade import StrawLink

        link = self._link
        if link is not None and self._user == user_id:
            return link
        await self.close()
        logger.info("starting Straw Player for the media")
        link = StrawLink(self._wire.straw_player, survey=self._survey)
        await link.start(user_id)
        self._link, self._user = link, user_id
        return link

    async def close(self) -> None:
        link, self._link, self._user = self._link, None, None
        if link is not None:
            await link.close()
