"""Reading media through the player: opening an item, its length, a picture of it."""

import asyncio
from typing import ClassVar, final

from strawberry_cord import Cord, MediaInfo, PlayerError, PlayerUnavailable, media
from tenacity import (
    AsyncRetrying,
    RetryCallState,
    retry_if_exception,
    stop_after_attempt,
    wait_fixed,
)

from strawberry_remote.common.logs import get_logger
from strawberry_remote.media.constants import RESOLVE_ATTEMPTS, RESOLVE_RETRY_SECONDS
from strawberry_remote.media.errors import NoSuchStream, SourceUnavailable, brief
from strawberry_remote.media.source import Located, Lookup, Source

logger = get_logger("sources")


def _worth_resolving_again(failure: BaseException) -> bool:
    """A stream that will not open may open from a fresh lookup; none will not."""
    return isinstance(failure, SourceUnavailable) and not isinstance(
        failure, NoSuchStream
    )


@final
class MediaReader:
    """Asks the player what is in a file or behind a link."""

    ATTEMPTS: ClassVar[int] = RESOLVE_ATTEMPTS
    RETRY_SECONDS: ClassVar[float] = RESOLVE_RETRY_SECONDS

    def __init__(self, cord: Cord) -> None:
        self._cord = cord

    async def open(
        self, target: str, lookup: Lookup | None = None, *, picture: bool = True
    ) -> Source:
        """`target` ready to play: a path or address as it is, or what `lookup` finds
        for it. One without the `picture` (or else the sound) to send is refused."""
        if lookup is None:
            found = Located(video=target)
            return await self._prove(found, f"{brief(target)!r}", picture)
        name = f"{brief(target)!r}"
        retrying = AsyncRetrying(
            retry=retry_if_exception(_worth_resolving_again),
            stop=stop_after_attempt(self.ATTEMPTS),
            wait=wait_fixed(self.RETRY_SECONDS),
            before_sleep=self._log_retry,
            reraise=True,
        )
        try:
            return await retrying(self._look_up, lookup, name, picture)
        except NoSuchStream:
            raise
        except SourceUnavailable as exc:
            raise SourceUnavailable(
                f"{self.ATTEMPTS} lookups of {name} gave streams and none would open"
                + f" - last error: {exc}"
            ) from exc

    async def duration(self, path: str) -> float | None:
        """How long a file is; None when nothing says (or it cannot be read)."""
        try:
            return (await self._cord.probe(path)).duration
        except (PlayerError, PlayerUnavailable) as exc:
            logger.debug("no length from {!r}: {}", path, exc)
            return None

    async def still(self, path: str, at: float, *, width: int) -> bytes | None:
        """A JPEG of a file at `at` seconds: a frame, or an audio file's cover art."""
        try:
            return await self._cord.still(path, at, width=width)
        except (PlayerError, PlayerUnavailable) as exc:
            logger.debug("no picture from {!r}: {}", path, exc)
            return None

    def _log_retry(self, state: RetryCallState) -> None:
        failure = state.outcome.exception() if state.outcome else None
        logger.warning(
            "a stream that will not open ({}); looking it up again in {:.0f}s ({}/{})",
            failure,
            self.RETRY_SECONDS,
            state.attempt_number,
            self.ATTEMPTS,
        )

    async def _look_up(self, lookup: Lookup, name: str, picture: bool) -> Source:
        found = await lookup()
        if found is None:
            raise NoSuchStream(f"no stream found for {name}")
        return await self._prove(found, name, picture)

    async def _prove(self, found: Located, name: str, picture: bool) -> Source:
        """Read what is there, the picture and a separate sound at the same time."""
        apart = found.audio if found.audio != found.video else None
        try:
            async with asyncio.TaskGroup() as both:
                seen = both.create_task(self._probe(found.video, name))
                heard = (
                    None
                    if apart is None
                    else both.create_task(self._probe(apart, f"the sound of {name}"))
                )
        except* (SourceUnavailable, PlayerUnavailable) as failed:
            raise _first(failed) from None
        info = seen.result()
        sound = info if heard is None else heard.result()
        if picture and info.video is None:
            raise NoSuchStream(f"{name} has no video stream")
        if not picture and sound.audio is None:
            raise NoSuchStream(f"{name} has no sound")
        duration = info.duration or sound.duration
        return Source(
            media(
                found.video,
                audio_url=apart,
                live=duration is None,
                duration=duration,
                sound=sound.audio is not None,
            ),
            info,
            found,
        )

    async def _probe(self, address: str, name: str) -> MediaInfo:
        try:
            return await self._cord.probe(address)
        except PlayerError as exc:
            raise SourceUnavailable(f"cannot open {name}: {brief(exc.reason)}") from exc


def _first(
    failed: BaseExceptionGroup[SourceUnavailable | PlayerUnavailable],
) -> SourceUnavailable | PlayerUnavailable:
    for failure in failed.exceptions:
        return _first(failure) if isinstance(failure, BaseExceptionGroup) else failure
    raise AssertionError("an exception group holds at least one")
