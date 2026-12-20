"""Media sources.

`PyAVSource` opens a container, decodes and encodes it in process, and hands
out independent video and audio readers. `Source` is the abstraction over
"what to stream": something to open, and a way to open it again.
"""

from strawberry.core.media.source.probe import (
    Probe,
    ProbedAudio,
    ProbedVideo,
    available,
    container_seconds,
)
from strawberry.core.media.source.pyav_source import PyAVSource
from strawberry.core.media.source.resolve.listing import ListedVideo, Listing
from strawberry.core.media.source.resolve.ytdlp import (
    YouTubeDLPSource,
    is_playlist_url,
    list_videos,
)
from strawberry.core.media.source.source import (
    NoSuchStream,
    Opened,
    PlainSource,
    Source,
    SourceUnavailable,
    VideoPlan,
)

__all__ = [
    "ListedVideo",
    "Listing",
    "NoSuchStream",
    "Opened",
    "PlainSource",
    "Probe",
    "ProbedAudio",
    "ProbedVideo",
    "PyAVSource",
    "Source",
    "SourceUnavailable",
    "VideoPlan",
    "YouTubeDLPSource",
    "available",
    "container_seconds",
    "is_playlist_url",
    "list_videos",
]
