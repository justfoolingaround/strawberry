"""What to play and how, as one value."""

from typing import Annotated, Literal

from pydantic import Field

from strawberry_remote.common.models import Frozen

type HeadlessMode = Literal["stream", "camera", "audio"]


class StreamRequest(Frozen):
    source: str
    mode: HeadlessMode = "stream"
    codec: str = "H264"
    profile: str | None = "balanced"
    resolve: bool = False
    rtx: bool = False
    video_extension: bool = True
    preview: Annotated[bool, Field(description="upload the Go Live preview")] = True
    dump_rtp: bool = False
    channel_id: str
    guild_id: str | None = None
    region: str | None = None
