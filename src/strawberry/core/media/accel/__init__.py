"""Hardware encoders and decoders, and the settings that choose them."""

from strawberry.core.media.accel.backend import (
    EncoderFailed,
    EncoderRequest,
    Picture,
    PyAVEncoder,
    VideoEncoder,
)
from strawberry.core.media.accel.choose import (
    OpenedEncoder,
    open_encoder,
    open_named,
    open_software,
)
from strawberry.core.media.accel.constants import (
    SOFTWARE,
    SYSTEM_ENCODERS,
    SYSTEM_PREFIX,
)
from strawberry.core.media.accel.decoders import (
    HARDWARE_DECODERS,
    DecoderStalled,
    PacedDecoder,
    open_video_decoder,
    threaded,
)
from strawberry.core.media.accel.encoders import (
    HARDWARE_ENCODERS,
    EncoderSetup,
    hardware_setup,
    open_hardware_encoder,
)
from strawberry.core.media.accel.external import (
    SystemEncoder,
    system_encoders,
    system_name,
)
from strawberry.core.media.accel.headers import ParameterSets
from strawberry.core.media.accel.models import SOFTWARE_ONLY, Acceleration, ScaleMode

__all__ = [
    "HARDWARE_DECODERS",
    "HARDWARE_ENCODERS",
    "SOFTWARE",
    "SOFTWARE_ONLY",
    "SYSTEM_ENCODERS",
    "SYSTEM_PREFIX",
    "Acceleration",
    "DecoderStalled",
    "EncoderFailed",
    "EncoderRequest",
    "EncoderSetup",
    "OpenedEncoder",
    "PacedDecoder",
    "ParameterSets",
    "Picture",
    "PyAVEncoder",
    "ScaleMode",
    "SystemEncoder",
    "VideoEncoder",
    "hardware_setup",
    "open_encoder",
    "open_hardware_encoder",
    "open_named",
    "open_software",
    "open_video_decoder",
    "system_encoders",
    "system_name",
    "threaded",
]
