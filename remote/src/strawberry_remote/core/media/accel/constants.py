"""Constants of strawberry_remote.core.media.accel."""

SOFTWARE = "software"
"""The name of the plain CPU path, for encoders and decoders alike."""

V4L2_H264 = "h264_v4l2m2m"
"""The Raspberry Pi's VideoCore H.264 block, through V4L2 memory-to-memory."""

NVENC_H264 = "h264_nvenc"
"""NVIDIA's H.264 encoder."""

QSV_H264 = "h264_qsv"
"""Intel Quick Sync's H.264 encoder."""

CUVID_H264 = "h264_cuvid"
"""NVIDIA's H.264 decoder."""

UNCACHED_DECODERS = frozenset({V4L2_H264})
"""Decoders whose pictures the CPU must copy out before scaling them."""

V4L2_ENCODE_BUFFERS = 32
"""Encoder capture buffers; the default 4-8 loses pictures when the reader is late."""

V4L2_DECODE_BUFFERS = 24
"""Decoder capture buffers: frames held beyond the pool stall the decoder."""

V4L2_RATE_LIMIT_PIXELS = 1280 * 720
"""Above this size the VideoCore encoder refuses any declared rate over 30 fps."""

V4L2_DECLARED_FPS = 30
"""The rate told to the VideoCore encoder for larger pictures; it keeps up with more."""

V4L2_PROFILE = "Constrained Baseline"
"""What every Discord client decodes, and what the software encoder sends too."""

HARDWARE_PROFILE = "baseline"
"""The same profile, as NVENC and Quick Sync spell it."""

DEVICE_PIXEL_FORMAT = {QSV_H264: "nv12"}
"""Encoders that take another picture layout than planar 4:2:0."""

H264_FAMILY = "h264"
"""The input family the hardware decoders here handle."""

SCALE_FLAGS = ("bicubic", "bilinear", "fast_bilinear")
"""Scalers, best-looking first; fast_bilinear costs half of bicubic on a Pi."""

V4L2_IN_FLIGHT = 8
"""Packets the V4L2 decoder may hold: past ~16, upstream FFmpeg wedges for good."""

V4L2_MAX_NAP_SECONDS = 0.05
"""The longest wait for the V4L2 decoder to catch up, before feeding it regardless."""

V4L2_STALL_PACKETS = 64
"""A V4L2 decoder this many packets behind with nothing out has stopped."""

V4L2_STALL_SECONDS = 2.0
"""...and this long since its last picture: it is not coming back."""

V4L2_RATE_FLOOR = 30.0
"""The slowest decode rate assumed when sizing that wait."""

SYSTEM_PREFIX = "ffmpeg:"
"""Encoder names run by the system's ffmpeg program, not PyAV's own FFmpeg."""

SYSTEM_ENCODERS = (NVENC_H264, QSV_H264)
"""Hardware encoders worth trying through the system ffmpeg when PyAV's cannot."""

PIPE_CHUNK_BYTES = 1 << 16
"""How much of the system encoder's output is read at a time."""

STDERR_LINES = 20
"""The system encoder's last complaints kept, to say why it stopped."""

STOP_SECONDS = 3.0
"""How long the system encoder gets to finish once its input ends, before a kill."""

ENCODERS_LIST_SECONDS = 10.0
"""How long `ffmpeg -encoders` may take to answer."""

SYSTEM_STALL_SECONDS = 3.0
"""A system encoder stuck this long in a write, or on one picture, is dead."""

SYSTEM_START_SECONDS = 10.0
"""How long a system encoder may take over its first picture (it opens the device)."""

SYSTEM_WATCH_SECONDS = 0.5
"""How often the system encoder's supervisor looks."""

ENCODER_FLAG = "V"
"""`ffmpeg -encoders` marks each video encoder's line with this flag first."""

V4L2_PTS_SLACK = 2
"""Ticks a V4L2 picture's time may be off its packet's (the block rounds to us)."""

HARDWARE_DECODERS = (V4L2_H264, CUVID_H264)
"""The in-process hardware decoders that can be set up."""

HARDWARE_ENCODERS = (V4L2_H264, NVENC_H264, QSV_H264)
"""The in-process hardware encoders that can be set up."""
