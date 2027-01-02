"""A source whose address has to be looked up first, and looked up again if it fails."""

from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from typing import Annotated, ClassVar, override

from av.container import InputContainer
from tenacity import (
    RetryCallState,
    Retrying,
    retry_if_exception,
    stop_after_attempt,
    wait_fixed,
)

from strawberry_remote.common.logs import get_logger
from strawberry_remote.core.media.source.constants import (
    RESOLVE_ATTEMPTS,
    RESOLVE_RETRY_SECONDS,
)
from strawberry_remote.core.media.source.errors import brief as brief
from strawberry_remote.core.media.source.pyav_source import PyAVSource
from strawberry_remote.core.media.source.resolve.constants import HIGHEST
from strawberry_remote.core.media.source.source import (
    NoSuchStream,
    Opened,
    Source,
    SourceUnavailable,
    SubtitleFile,
)

logger = get_logger("sources.resolved")


@dataclass(frozen=True)
class Located:
    """The addresses a lookup found: a picture, and a sound if it comes apart."""

    video: str
    audio: str | None = None
    title: str | None = None
    subtitles: tuple[SubtitleFile, ...] = ()
    headers: Mapping[str, str] = field(default_factory=lambda: dict[str, str]())
    hls: bool = False


type Resolver = Callable[[str, int], Located | None]
"""Look a link up for a picture no taller than the number. Nothing found is
`None`; a lookup that failed raises `NoSuchStream` with the reason."""


def _worth_resolving_again(failure: BaseException) -> bool:
    """A stream that will not open may open from a fresh lookup; none will not."""
    return isinstance(failure, SourceUnavailable) and not isinstance(
        failure, NoSuchStream
    )


class ResolvedSource(Source):
    """A link, looked up to addresses and looked up again on every acquisition."""

    ATTEMPTS: ClassVar[int] = RESOLVE_ATTEMPTS
    RETRY_SECONDS: ClassVar[float] = RESOLVE_RETRY_SECONDS

    def __init__(
        self, query: str, resolve: Resolver, max_height: int = HIGHEST
    ) -> None:
        self.query: str = query
        self._resolve: Resolver = resolve
        self.max_height: Annotated[
            int, "no point fetching more picture than will be sent"
        ] = max_height
        super().__init__()

    @override
    def acquire(self) -> Opened:
        """Look up and prove it opens, retrying with a fresh lookup."""
        retrying = Retrying(
            retry=retry_if_exception(_worth_resolving_again),
            stop=stop_after_attempt(self.ATTEMPTS),
            wait=wait_fixed(self.RETRY_SECONDS),
            before_sleep=self._log_retry,
            retry_error_callback=self._give_up,
        )
        return retrying(self._acquire_once)

    def _log_retry(self, state: RetryCallState) -> None:
        failure = state.outcome.exception() if state.outcome else None
        logger.warning(
            "a stream that will not open ({}); looking it up again in {:.0f}s ({}/{})",
            failure,
            self.RETRY_SECONDS,
            state.attempt_number,
            self.ATTEMPTS,
        )

    def _give_up(self, state: RetryCallState) -> Opened:
        failure = state.outcome.exception() if state.outcome else None
        raise SourceUnavailable(
            f"{self.ATTEMPTS} lookups of {brief(self.query)!r} gave streams and "
            + f"none would open - last error: {brief(str(failure))}"
        )

    def _acquire_once(self) -> Opened:
        found = self._resolve(self.query, self.max_height)
        if found is None:
            raise NoSuchStream(f"no stream found for {brief(self.query)!r}")
        video, audio = found.video, found.audio

        try:
            probe, container = PyAVSource.probe_open(video)
        except Exception as exc:
            raise SourceUnavailable(
                f"cannot open the video stream: {brief(str(exc))}"
            ) from exc
        if not probe.video:
            container.close()
            raise NoSuchStream("the resolved stream has no video")

        audio_container: InputContainer | None = None
        if audio and audio != video:
            try:
                _, audio_container = PyAVSource.probe_open(audio)
            except Exception as exc:
                container.close()
                raise SourceUnavailable(
                    f"cannot open the audio stream: {brief(str(exc))}"
                ) from exc

        return Opened(
            probe=probe,
            video=video,
            audio=audio,
            container=container,
            audio_container=audio_container,
            title=found.title,
            subtitles=found.subtitles,
        )
