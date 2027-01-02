"""What may be set for YouTube; loads without the YouTube extension itself."""

from typing import Annotated

from pydantic import Field

from strawberry_remote.ext.api import ExtensionSettings


class YouTubeSettings(ExtensionSettings):
    quick_lookup: Annotated[
        bool,
        Field(
            title="Quick lookup",
            description="For a video YouTube says is not live, skip the steps only "
            + "live streams need: it starts about 0.7 s sooner. Turn it off if "
            + "videos fail to start.",
        ),
    ] = True
