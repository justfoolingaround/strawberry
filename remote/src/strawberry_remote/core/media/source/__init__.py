"""Media sources.

`PyAVSource` opens a container, decodes and encodes it in process, and hands
out independent video and audio readers. `Source` is the abstraction over
"what to stream": something to open, and a way to open it again.
"""

from strawberry_remote.core.media.source.probe import (
    Probe,
    ProbedAudio,
    ProbedVideo,
    available,
    container_seconds,
)
from strawberry_remote.core.media.source.pyav_source import PyAVSource
from strawberry_remote.core.media.source.resolved import (
    Located,
    ResolvedSource,
    Resolver,
)
from strawberry_remote.core.media.source.source import (
    NoSuchStream,
    Opened,
    PlainSource,
    Source,
    SourceUnavailable,
    SubtitleFile,
    VideoPlan,
)

__all__ = [
    "Located",
    "NoSuchStream",
    "Opened",
    "PlainSource",
    "Probe",
    "ProbedAudio",
    "ProbedVideo",
    "PyAVSource",
    "ResolvedSource",
    "Resolver",
    "Source",
    "SourceUnavailable",
    "SubtitleFile",
    "VideoPlan",
    "available",
    "container_seconds",
]
