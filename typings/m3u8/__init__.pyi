from datetime import datetime
from typing import Protocol

class _Uri(Protocol):
    uri: str | None

class Key(_Uri): ...

class InitializationSection(_Uri):
    byterange: str | None

class Media(_Uri): ...

class StreamInfo:
    resolution: tuple[int, int] | None
    bandwidth: int | None

class Playlist(_Uri):
    stream_info: StreamInfo

class IFramePlaylist(_Uri): ...

class DateRange:
    id: str
    class_: str | None
    start_date: str | None
    duration: float | None

class Segment:
    def __init__(
        self,
        uri: str | None = None,
        base_uri: str | None = None,
        duration: float | None = None,
    ) -> None: ...
    duration: float | None
    uri: str | None
    title: str | None
    discontinuity: bool
    program_date_time: datetime | None
    current_program_date_time: datetime | None
    dateranges: list[DateRange] | None
    key: Key | None
    init_section: InitializationSection | None

class M3U8:
    segments: list[Segment]
    keys: list[Key | None]
    segment_map: list[InitializationSection]
    media: list[Media]
    playlists: list[Playlist]
    iframe_playlists: list[IFramePlaylist]
    media_sequence: int | None
    is_endlist: bool
    is_variant: bool
    target_duration: int | None
    def dumps(self) -> str: ...

def loads(content: str, uri: str | None = None) -> M3U8: ...
