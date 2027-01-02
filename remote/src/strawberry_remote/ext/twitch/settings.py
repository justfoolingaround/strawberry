"""What may be set for Twitch; loads without the Twitch extension itself."""

from typing import Annotated

from pydantic import Field

from strawberry_remote.ext.api import ExtensionSettings


class TwitchSettings(ExtensionSettings):
    cut_ads: Annotated[
        bool,
        Field(
            title="Cut ad breaks",
            description="Leave Twitch's stitched-in ads out of live channels: the "
            + "picture holds still during a break instead (see the stream proxy's "
            + "wait). Off plays the ads as Twitch sends them.",
        ),
    ] = True
