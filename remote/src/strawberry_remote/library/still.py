"""One picture from a file or link, for when the stream has none to show.

The artwork normally comes from what is being sent (see `Controller.artwork`).
In audio-only mode nothing is sent, so the picture is taken from the source
itself: the cover art an audio file carries, or a frame of a video.
"""

import io

import av
from av import VideoStream
from av.container import InputContainer
from av.stream import Disposition
from PIL import Image

from strawberry_remote.common.logs import get_logger
from strawberry_remote.core.media.source.probe import container_options
from strawberry_remote.core.media.typed_av import image_of
from strawberry_remote.library.constants import OPEN_TIMEOUT, QUALITY, WIDTH

logger = get_logger("still")


def still(source: str, at: float = 0.0, *, width: int = WIDTH) -> bytes | None:
    """A JPEG of `source` at `at` seconds, `width` wide; None if it has no
    picture or cannot be read. Blocks, so call it from a worker thread."""
    try:
        with av.open(
            source, container_options=container_options(source), timeout=OPEN_TIMEOUT
        ) as container:
            if not container.streams.video:
                return None
            stream = container.streams.video[0]
            _seek_for_a_still(container, stream, at, source)
            for frame in container.decode(stream):
                return _jpeg(image_of(frame), width)
    except Exception:
        logger.opt(exception=True).debug("no picture from {!r}", source)
    return None


def _seek_for_a_still(
    container: InputContainer, stream: VideoStream, at: float, source: str
) -> None:
    if at <= 0 or stream.disposition & Disposition.attached_pic:
        return
    try:
        container.seek(int(at * av.time_base))
    except Exception:
        logger.opt(exception=True).debug("could not seek {!r}", source)


def _jpeg(picture: Image.Image, width: int) -> bytes:
    if picture.width > width:
        height = max(1, round(picture.height * width / picture.width))
        picture = picture.resize((width, height), Image.Resampling.LANCZOS)
    out = io.BytesIO()
    picture.convert("RGB").save(out, "JPEG", quality=QUALITY)
    return out.getvalue()
