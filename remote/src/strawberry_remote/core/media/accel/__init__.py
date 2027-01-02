"""Hardware encoders and decoders, and the settings that choose them."""

from strawberry_remote.core.media.accel.backend import (
    EncoderFailed,
    EncoderRequest,
    Picture,
    PyAVEncoder,
    VideoEncoder,
)
from strawberry_remote.core.media.accel.choose import (
    OpenedEncoder,
    open_encoder,
    open_named,
    open_software,
)
from strawberry_remote.core.media.accel.constants import (
    HARDWARE_DECODERS,
    HARDWARE_ENCODERS,
    SOFTWARE,
    SYSTEM_ENCODERS,
    SYSTEM_PREFIX,
)
from strawberry_remote.core.media.accel.decoders import (
    DecoderStalled,
    PacedDecoder,
    open_video_decoder,
    threaded,
)
from strawberry_remote.core.media.accel.encoders import (
    EncoderSetup,
    hardware_setup,
    open_hardware_encoder,
)
from strawberry_remote.core.media.accel.external import (
    SystemEncoder,
    system_encoders,
    system_name,
)
from strawberry_remote.core.media.accel.headers import ParameterSets
from strawberry_remote.core.media.accel.models import (
    SOFTWARE_ONLY,
    Acceleration,
    ScaleMode,
)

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
