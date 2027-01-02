"""Apply the `wire` section to the process: the few settings that are global."""

from dataclasses import replace

from strawberry_remote.core.media.codecs.specs import VIDEO_CODECS, video_codec
from strawberry_remote.core.media.rtp import HeaderExtension
from strawberry_remote.log import get_logger
from strawberry_remote.settings.schema import Wire

logger = get_logger("wire")


class UnknownCodec(ValueError):
    pass


def apply_wire(wire: Wire) -> None:
    HeaderExtension.rich_default = wire.rich_extension
    for name, payload_type in wire.payload_types.items():
        try:
            entry = video_codec(name)
        except (ValueError, KeyError) as exc:
            raise UnknownCodec(f"wire.payload_types: {name!r}: {exc}") from None
        VIDEO_CODECS[entry.name] = replace(entry, payload_type=payload_type)
        logger.info("{} uses payload type {}", entry.name, payload_type)
