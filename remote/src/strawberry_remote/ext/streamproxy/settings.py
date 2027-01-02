"""What may be set for the stream proxy; loads without the proxy itself."""

from typing import Annotated

from pydantic import Field

from strawberry_remote.ext.api import ExtensionSettings
from strawberry_remote.ext.streamproxy.constants import (
    LIVE_EDGE_SEGMENTS,
    MAX_LIVE_EDGE_SEGMENTS,
    MAX_PREROLL_WAIT_SECONDS,
    PREROLL_WAIT_SECONDS,
)


class ProxySettings(ExtensionSettings):
    live_delay: Annotated[
        int,
        Field(
            ge=1,
            le=MAX_LIVE_EDGE_SEGMENTS,
            title="Live delay",
            description="How many segments behind the newest a live stream starts. "
            + "Fewer is closer to live; 1 leaves the encoder almost no time to spare.",
            json_schema_extra={"unit": "segments"},
        ),
    ] = LIVE_EDGE_SEGMENTS
    ad_break_wait: Annotated[
        float,
        Field(
            ge=0,
            le=MAX_PREROLL_WAIT_SECONDS,
            title="Wait out ad breaks",
            description="While every segment is cut (an ad break), the picture holds "
            + "still this long; after that the break is shown as it is.",
            json_schema_extra={"unit": "seconds"},
        ),
    ] = PREROLL_WAIT_SECONDS
