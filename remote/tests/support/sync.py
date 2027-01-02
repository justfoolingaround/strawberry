"""A sync clip as the app's own source."""

from pathlib import Path

from strawberry_remote.core.media.source.resolved import Located, ResolvedSource


def resolved_apart(video: Path, audio: Path) -> ResolvedSource:
    """The same, as the app's own source."""
    return ResolvedSource(
        "sync", lambda _url, _height: Located(video=str(video), audio=str(audio))
    )
