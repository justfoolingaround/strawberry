"""The media source: one PyAV container, decoded and encoded in process."""

from __future__ import annotations

import fractions
import itertools
import threading
import time
from collections import deque
from collections.abc import Iterator, Mapping
from dataclasses import dataclass
from typing import Annotated, NamedTuple, cast, final

import av
from av import (
    AudioCodecContext,
    AudioFrame,
    AudioResampler,
    AudioStream,
    BitStreamFilterContext,
    Packet,
    VideoFrame,
    VideoStream,
)
from av.container import InputContainer
from av.error import FFmpegError
from av.rational import AVRational
from av.stream import Stream
from av.subtitles.stream import SubtitleStream
from av.video.frame import PictureType

from strawberry_remote.common.logs import context_thread, get_logger
from strawberry_remote.core.media.accel import (
    SOFTWARE,
    SOFTWARE_ONLY,
    Acceleration,
    DecoderStalled,
    EncoderFailed,
    EncoderRequest,
    ParameterSets,
    Picture,
    VideoEncoder,
    open_encoder,
    open_video_decoder,
    threaded,
)
from strawberry_remote.core.media.accel.constants import H264_FAMILY
from strawberry_remote.core.media.accel.copyout import copy_out, leaves_uncached
from strawberry_remote.core.media.codecs.specs import VIDEO_CODECS, VideoCodec
from strawberry_remote.core.media.encode.constants import (
    DEFAULT_FRAMERATE,
    DEFAULT_HEIGHT,
    DEFAULT_WIDTH,
)
from strawberry_remote.core.media.encode.video import codec_family, packetizer_input
from strawberry_remote.core.media.frames import Timed, VideoPayload
from strawberry_remote.core.media.pace.realtime import RealtimePacer
from strawberry_remote.core.media.source.buffer import FrameBuffer, Landing
from strawberry_remote.core.media.source.cadence import Cadence
from strawberry_remote.core.media.source.constants import (
    ANNEXB_FILTER,
    KEEP_BEHIND_SECONDS,
    NETWORK_READ_SECONDS,
    OPUS_BITRATE,
    OPUS_FRAME_SECONDS,
    OPUS_FRAME_SIZE,
    OPUS_LAYOUT,
    OPUS_PACKETS_PER_SECOND,
    OPUS_RATE,
    QUEUE_SECONDS,
    READ_AHEAD_SECONDS,
    READ_AHEAD_SPEED,
    REMUX_RATE_TOLERANCE,
    SHARED_CLOCK_SECONDS,
    SNAP_SEARCH_PACKETS,
    SNAP_SECONDS,
    SOURCE_JOIN_SECONDS,
    START_SLACK_SECONDS,
    TIME_EPSILON_SECONDS,
)
from strawberry_remote.core.media.source.dropahead import DropAhead, length_size
from strawberry_remote.core.media.source.errors import (
    SourceFailed,
    SourceStalled,
    brief,
)
from strawberry_remote.core.media.source.fit import Fitter
from strawberry_remote.core.media.source.load import EncodeLoad
from strawberry_remote.core.media.source.passthrough import passes_through
from strawberry_remote.core.media.source.probe import (
    Probe,
    as_fraction,
    first_time_base,
    is_network,
    is_stall,
    open_container,
    probe_audio,
    probe_container_duration,
    probe_video,
    stalled,
    video_bitrate,
)
from strawberry_remote.core.media.source.types import (
    Decoder,
    FrameOverlay,
    PacketFilter,
)
from strawberry_remote.core.media.subtitles import LiveCues
from strawberry_remote.core.media.subtitles.cues import packet_cues
from strawberry_remote.core.media.subtitles.embedded import embedded_tracks
from strawberry_remote.core.media.typed_av import (
    as_audio_decoder,
    as_audio_encoder,
    as_video_decoder,
)

logger = get_logger("pyav_source")


_VideoItem = tuple[float | None, VideoPayload]
_AudioItem = tuple[float | None, bytes]


class _Streams(NamedTuple):
    container: InputContainer
    video: VideoStream
    audio_container: InputContainer | None
    audio: AudioStream | None


def _start(container: InputContainer) -> float:
    """Where a container's clock starts, in seconds (its earliest stream)."""
    start = cast("int | None", container.start_time)  # None when the file has none
    return 0.0 if start is None else start / av.time_base


def _open_streams(
    source: str,
    container: InputContainer | None,
    audio_container: InputContainer | None,
    audio_source: str | None,
) -> _Streams:
    """The video stream, and the audio stream wherever it lives: in the same
    container, in a second one, or nowhere."""
    opened = container or open_container(source)
    streams = opened.streams
    if not streams.video:
        opened.close()
        raise ValueError(f"{source} has no video stream")
    if not audio_source:
        audio = streams.audio[0] if streams.audio else None
        return _Streams(opened, streams.video[0], None, audio)
    second = audio_container or open_container(audio_source)
    audio = second.streams.audio[0] if second.streams.audio else None
    return _Streams(opened, streams.video[0], second, audio)


class _AudioPipeline(NamedTuple):
    encoder: AudioCodecContext
    resampler: AudioResampler


def _audio_pipeline(stream: AudioStream) -> _AudioPipeline:
    """Opus encoder and the resampler feeding it 20 ms frames of the source's rate."""
    encoder = av.CodecContext.create("libopus", "w")
    encoder.rate = OPUS_RATE
    encoder.layout = OPUS_LAYOUT
    encoder.format = "s16"
    encoder.bit_rate = OPUS_BITRATE
    source_rate = stream.codec_context.sample_rate or OPUS_RATE
    frame_size = max(1, round(OPUS_FRAME_SIZE * source_rate / OPUS_RATE))
    resampler = av.AudioResampler(
        format="s16", layout=OPUS_LAYOUT, rate=OPUS_RATE, frame_size=frame_size
    )
    return _AudioPipeline(encoder, resampler)


class _Buffers(NamedTuple):
    video: FrameBuffer[VideoPayload]
    audio: FrameBuffer[bytes]


def _buffers(video_rate: float, buffered: bool) -> _Buffers:
    """A file is read ahead and kept for seeking back; a live source keeps a
    second and drops the oldest."""
    shared = threading.Condition()

    def make[T: VideoPayload](rate: float) -> FrameBuffer[T]:
        return FrameBuffer(
            rate=rate,
            ahead=READ_AHEAD_SECONDS if buffered else QUEUE_SECONDS,
            behind=KEEP_BEHIND_SECONDS if buffered else 0.0,
            drop_oldest=not buffered,
            lock=shared,
        )

    video: FrameBuffer[VideoPayload] = make(video_rate)
    audio: FrameBuffer[bytes] = make(OPUS_PACKETS_PER_SECOND)
    if buffered:
        video.pair(audio)
        audio.pair(video)
    return _Buffers(video, audio)


@final
class PyAVSource:
    """One container, decoded and encoded in process, video and optional audio."""

    @staticmethod
    def probe(source: str) -> Probe:
        """Open a source, describe it, and close it again."""
        probe, container = PyAVSource.probe_open(source)
        container.close()
        return probe

    @staticmethod
    def probe_open(source: str) -> tuple[Probe, InputContainer]:
        """Describe a source, handing back the container it was described from."""
        container = open_container(source)
        try:
            streams = container.streams
            probe = Probe(
                video=tuple(probe_video(s, container) for s in streams.video),
                audio=tuple(probe_audio(s) for s in streams.audio),
                container_duration=probe_container_duration(container),
                subtitles=tuple(embedded_tracks(container)),
            )
        except Exception:
            container.close()
            raise
        return probe, container

    def __init__(
        self,
        source: str,
        *,
        codec: VideoCodec | str = "H264",
        width: int = DEFAULT_WIDTH,
        height: int = DEFAULT_HEIGHT,
        framerate: int = DEFAULT_FRAMERATE,
        bitrate: int | None = None,
        bitrate_max: int | None = None,
        preset: int | None = None,
        crf: int | None = None,
        profile: str | None = None,
        container: InputContainer | None = None,
        audio_container: InputContainer | None = None,
        audio_source: str | None = None,
        start_seconds: float = 0.0,
        buffered: bool = False,
        overlay: FrameOverlay | None = None,
        subtitle_sinks: Mapping[int, LiveCues] | None = None,
        accel: Acceleration = SOFTWARE_ONLY,
        picture: bool = True,
    ) -> None:
        self.accel: Acceleration = accel
        self.picture: Annotated[
            bool, "the picture is sent; without it, it is never decoded or kept"
        ] = picture
        self._overlay: FrameOverlay | None = overlay
        self._subtitle_sinks: Mapping[int, LiveCues] = subtitle_sinks or {}
        self.start_seconds: Annotated[
            float,
            "where in the media to begin",
        ] = max(0.0, start_seconds)
        self.codec: VideoCodec = (
            VIDEO_CODECS[codec] if isinstance(codec, str) else codec
        )
        self.width: int = width
        self.height: int = height
        self.framerate: int = framerate
        self.profile: str | None = profile
        self._closed: bool = False
        self._started: bool = False
        self._stop: threading.Event = threading.Event()
        self._life: Annotated[
            threading.Lock, "guards starting, closing and who releases PyAV"
        ] = threading.Lock()
        self._live: Annotated[int, "workers started and not yet finished"] = 0
        self._released: bool = False
        self._source: str = source
        self._audio_source: str | None = audio_source
        self._audio_thread: threading.Thread | None = None
        self._failure: Annotated[
            SourceFailed | SourceStalled | None,
            "why decoding stopped early, if it failed",
        ] = None
        self._copy_out: Annotated[
            bool, "the hardware decoder's pictures are copied out before scaling"
        ] = False
        self._drop_ahead: Annotated[
            DropAhead | None,
            "pictures a whole-number rate cut drops, left undecoded if unreferenced",
        ] = None
        self._keyed: Annotated[bool, "a key frame has been passed through"] = False
        self._unkeyed: Annotated[
            int, "pictures left out before the first key frame"
        ] = 0
        self._key_pts: Annotated[
            int | None, "the key frame a pass-through after a seek starts on"
        ] = None
        self._await_key: Annotated[
            bool, "a fresh decoder has no references: wait for a keyframe"
        ] = False
        self._awaited: int = 0

        opened = _open_streams(source, container, audio_container, audio_source)
        self.container: InputContainer = opened.container
        self.video_stream: VideoStream = opened.video
        self.audio_container: InputContainer | None = opened.audio_container
        self.audio_stream: AudioStream | None = opened.audio
        self._origin: float
        self._audio_origin: float
        self._origin, self._audio_origin = self._origins()

        in_codec = self.video_stream.codec_context.name
        in_w = self.video_stream.codec_context.width
        in_h = self.video_stream.codec_context.height
        self.in_rate: fractions.Fraction = as_fraction(
            self.video_stream.average_rate
        ) or fractions.Fraction(DEFAULT_FRAMERATE)
        self.out_rate: fractions.Fraction = fractions.Fraction(framerate)
        self.buffered: Annotated[
            bool,
            "a file is decoded ahead of the sender, up to a limit",
        ] = buffered
        self._speed: float = READ_AHEAD_SPEED if buffered else 1.0
        self._pacer: RealtimePacer = RealtimePacer(self.out_rate, self._speed)
        self._encoder_options_set: dict[str, str] = {}
        self._options_checked: bool = False
        self._fit: Fitter = Fitter(
            width, height, scale=accel.scale, display=(in_w, in_h)
        )
        self._sets: ParameterSets | None = (
            ParameterSets(self.codec.nal) if self.codec.nal is not None else None
        )
        self.encoder_name: Annotated[
            str, "the encoder actually in use: the codec table's, or hardware"
        ] = self.codec.encoder
        self.decoder_name: Annotated[
            str, "the decoder actually in use, or software"
        ] = SOFTWARE
        self._pts_fifo: deque[float | None] = deque()
        self._audio_t0: float | None = None
        self.fewer_frames: Annotated[
            bool, "the source runs faster than the plan: frames must be left out"
        ] = self.in_rate > self.out_rate * REMUX_RATE_TOLERANCE
        self._cadence: Cadence = Cadence(float(self.out_rate))
        self._load: EncodeLoad | None = None if buffered else EncodeLoad()

        self.reencoded: bool = True
        self._bsf: BitStreamFilterContext | None = None
        self.video_encoder: VideoEncoder | None = None
        self.video_decoder: Decoder[VideoFrame] = as_video_decoder(
            self.video_stream.codec_context
        )

        in_bitrate = video_bitrate(self.video_stream, self.container) or 0
        matches = codec_family(in_codec) == codec_family(self.codec.name)
        same_size = in_w == width and in_h == height
        remux_ok = overlay is None and passes_through(
            in_codec,
            bool(self.video_stream.codec_context.has_b_frames),
            in_bitrate,
            self.codec.name,
            bitrate or 0,
            self.video_stream.codec_context.pix_fmt,
        )
        if not picture:
            matches = remux_ok = False
        if matches and same_size and remux_ok and not self.fewer_frames:
            remux_ok = self._snap_start()

        if not picture:
            self.reencoded = False
            logger.info("audio only: the picture is not decoded")
        elif matches and same_size and remux_ok and not self.fewer_frames:
            self.reencoded = False
            if self.codec.nal is not None:
                name = ANNEXB_FILTER.get(codec_family(in_codec))
                if name is not None:
                    self._bsf = BitStreamFilterContext(name, self.video_stream)
            logger.info(
                "source is already {} at {}x{}: remuxing, no re-encode",
                self.codec.name,
                width,
                height,
            )
        elif matches and same_size and remux_ok:
            logger.info(
                "source is already {} at {}x{} but at {:.2f} fps; re-encoding to {} "
                + "fps, since dropping compressed frames would break the picture",
                self.codec.name,
                width,
                height,
                float(self.in_rate),
                framerate,
            )
        elif matches and same_size:
            logger.info(
                "source is already {} at {}x{} but encoded at {} bps; "
                + "re-encoding to {} bps so a frame fits the send budget",
                self.codec.name,
                width,
                height,
                f"{in_bitrate:,}" if in_bitrate else "unknown",
                f"{bitrate:,}" if bitrate else "unknown",
            )

        if self.reencoded:
            self._request: EncoderRequest = EncoderRequest(
                self.codec,
                width=width,
                height=height,
                framerate=framerate,
                time_base=self.video_stream.time_base,
                bitrate=bitrate or 0,
                bitrate_max=bitrate_max or 0,
                preset=preset,
                crf=crf,
                profile=profile,
            )
            self.video_encoder = self._open_encoder(accel.encoder)
            self.video_decoder = self._open_decoder(codec_family(in_codec))
            if self.fewer_frames and codec_family(in_codec) == H264_FAMILY:
                self._drop_ahead = DropAhead(
                    self.in_rate,
                    self.out_rate,
                    length_size(self.video_stream.codec_context.extradata),
                )
            logger.info(
                "PyAV encode: {} {}x{} @{}fps (source {} {}x{} @{:.2f}, {})",
                self.encoder_name,
                width,
                height,
                framerate,
                in_codec,
                in_w,
                in_h,
                float(self.in_rate),
                "frames left out by timestamp" if self.fewer_frames else "every frame",
            )

        self.audio_encoder: AudioCodecContext | None = None
        self.resampler: AudioResampler | None = None
        self.audio_decoder: AudioCodecContext | None = (
            self.audio_stream.codec_context if self.audio_stream is not None else None
        )
        if self.audio_stream is not None:
            pipeline = _audio_pipeline(self.audio_stream)
            self.audio_encoder = pipeline.encoder
            self.resampler = pipeline.resampler

        buffers = _buffers(float(self.out_rate), buffered)
        self._video_buf: FrameBuffer[VideoPayload] = buffers.video
        self._audio_buf: FrameBuffer[bytes] = buffers.audio
        if not picture:
            self._video_buf.end()  # nobody reads it: it must not hold the demuxer
        self._thread: threading.Thread = context_thread(self._decode_loop)

    @property
    def video(self) -> _VideoReader:
        return _VideoReader(self)

    @property
    def audio(self) -> _AudioReader:
        return _AudioReader(self)

    @property
    def has_audio(self) -> bool:
        return self.audio_stream is not None

    def iter_packets(self) -> Iterator[VideoPayload]:
        """Video frames only, for callers that do not want the split."""
        return self.video.iter_packets()

    def stream_video(self) -> Iterator[VideoPayload]:
        for item in self.stream_video_timed():
            yield item.payload

    def stream_audio(self) -> Iterator[bytes]:
        for item in self.stream_audio_timed():
            yield item.payload

    def stream_video_timed(self) -> Iterator[Timed[VideoPayload]]:
        self._start()
        yield from self._video_buf.iter_timed()

    def stream_audio_timed(self) -> Iterator[Timed[bytes]]:
        self._start()
        yield from self._audio_buf.iter_timed()

    def _start(self) -> None:
        """Start decoding on the first read, not at construction (nor after close)."""
        with self._life:
            if self._started or self._closed:
                return
            self._started = True
            separate = self.audio_container
            if separate is not None and self.audio_encoder is not None:
                self._audio_thread = context_thread(
                    self._decode_audio_only, separate, name="source-audio"
                )
            workers = [self._thread, self._audio_thread]
            started = [w for w in workers if w is not None]
            self._live = len(started)
            for worker in started:
                worker.start()

    @property
    def failure(self) -> SourceFailed | SourceStalled | None:
        """Why decoding stopped before the end of the media, if it did."""
        return self._failure

    def _fail(self, exc: BaseException, what: str, source: str) -> None:
        """Log `exc`, stop every worker, and make the readers raise once drained.
        Called from a worker's `except`; `source` is the address it was reading."""
        failure: SourceFailed | SourceStalled
        if is_stall(exc) and is_network(source):
            failure = stalled(source, NETWORK_READ_SECONDS)
            logger.error("{}: {}", what, failure)
        elif isinstance(exc, FFmpegError):
            failure = SourceFailed(f"{what}: {brief(str(exc))}")
            logger.error("{}", failure)
        else:
            failure = SourceFailed(f"{what}: {type(exc).__name__}: {brief(str(exc))}")
            logger.exception("{}", what)
        with self._life:
            if self._failure is None:
                self._failure = failure
        self._stop.set()
        self._video_buf.fail(failure)
        self._audio_buf.fail(failure)

    def _decode_loop(self) -> None:
        try:
            self._decode_and_encode()
        except BaseException as exc:
            if self._stop.is_set():
                logger.debug("PyAV source stopped: {}", brief(str(exc)))
            else:
                self._fail(exc, "PyAV source failed", self._source)
        finally:
            self._video_buf.end()
            if self._audio_thread is None:
                self._audio_buf.end()
            self._worker_done()

    def _worker_done(self) -> None:
        """One worker is out of PyAV; the last one out after a close releases it."""
        with self._life:
            self._live -= 1
            release = self._closed and self._live == 0
        if release:
            logger.debug("the last source worker stopped; releasing the source")
            self._release()

    def _emit_video(self, pts: float | None, payload: VideoPayload, key: bool) -> None:
        self._video_buf.put(pts, payload, key)

    def _decode_and_encode(self) -> None:
        want_audio = self.audio_encoder is not None and self.resampler is not None
        streams: list[VideoStream | AudioStream | SubtitleStream] = []
        if self.picture:
            streams.append(self.video_stream)
        if want_audio and self.audio_container is None and self.audio_stream:
            streams.append(self.audio_stream)
        if not streams:
            logger.info("nothing to read here: the audio has its own source")
            return
        streams.extend(
            s
            for s in self.container.streams.subtitles
            if s.index in self._subtitle_sinks
        )
        encoded_v = emitted_a = 0
        self._pacer = RealtimePacer(self.out_rate, self._speed)
        self._seek(self.container, self.video_stream)
        for packet in self.container.demux(*streams):
            if self._stop.is_set():
                return
            if packet.stream == self.video_stream or packet.stream.type == "video":
                encoded_v = self._video_packet(packet, encoded_v, paced=True)
            elif packet.stream.type == "subtitle":
                self._read_cues(packet)
            elif want_audio:
                emitted_a = self._audio_frames(packet, emitted_a)
                seconds = self._packet_seconds(packet)
                if not self._before_start(seconds, START_SLACK_SECONDS):
                    self._pacer.tick(seconds)
        if self.reencoded:
            encoded_v = self._flush_video(encoded_v)
        if want_audio and self.audio_container is None:
            emitted_a = self._flush_audio(emitted_a)
        logger.info(
            "PyAV source finished: {} video frames ({} dropped), "
            + "{} audio packets ({} dropped)",
            encoded_v,
            self._video_buf.dropped,
            emitted_a,
            self._audio_buf.dropped,
        )

    def _read_cues(self, packet: Packet[Stream]) -> None:
        """Hand the cues of a subtitle packet to the store of its stream."""
        sink = self._subtitle_sinks.get(packet.stream.index)
        if sink is not None:
            sink.add(packet_cues(cast("Packet[SubtitleStream]", packet)))

    def _video_packet(
        self, packet: Packet[Stream], encoded_v: int, paced: bool = True
    ) -> int:
        if packet.dts is None or packet.size == 0:
            return encoded_v
        if not self.reencoded:
            return self._remux_packet(packet, encoded_v)
        return self._reencode_packet(packet, encoded_v, paced)

    def _remux_packet(self, packet: Packet[Stream], encoded_v: int) -> int:
        """Pass one packet through whole: every one from the first key frame, since
        a predicted picture needs those before it (one losing frames is re-encoded)."""
        if not self._keyed:
            if not packet.is_keyframe:
                # a live stream joined between key frames: nothing before one decodes
                self._unkeyed += 1
                return encoded_v
            if self._unkeyed:
                logger.info(
                    "passing through from the first key frame; {} before it left out",
                    self._unkeyed,
                )
            self._keyed = True
        pts = self._packet_seconds(packet)
        if self._bsf is not None:
            for filtered in cast("PacketFilter", self._bsf).filter(packet):
                payload = packetizer_input(self.codec, bytes(filtered))
                if self._sets is not None and isinstance(payload, list):
                    # as with an encoder: parameter sets before every key frame
                    shaped = self._sets.shape(payload)
                    if shaped is None:
                        continue
                    payload = shaped
                self._emit_video(pts, payload, filtered.is_keyframe)
                encoded_v += 1
        else:
            self._emit_video(pts, bytes(packet), packet.is_keyframe)
            encoded_v += 1
        self._pacer.tick(pts)
        return encoded_v

    def _reencode_packet(
        self, packet: Packet[Stream], encoded_v: int, paced: bool
    ) -> int:
        drop = self._drop_ahead
        if drop is not None:
            if drop.skip(self._packet_seconds(packet), bytes(packet)):
                return encoded_v
        started = time.perf_counter()
        frames = self._decode(packet)
        busy = time.perf_counter() - started
        encoded_v, spent = self._encode_frames(frames, encoded_v, paced)
        self._note_load(busy + spent)
        return encoded_v

    def _encode_frames(
        self, frames: list[VideoFrame], encoded_v: int, paced: bool
    ) -> tuple[int, float]:
        """Encode the decoded `frames` that are kept; the count made so far, and
        the seconds spent."""
        assert self.video_encoder is not None
        busy = 0.0
        for frame in frames:
            seconds = self._media_seconds(frame)
            if self._before_start(seconds):
                continue
            if not self._cadence.keep(seconds):
                continue
            if self._drop_ahead is not None:
                self._drop_ahead.kept(seconds)
            if self._load is not None and self._load.skip():
                continue
            started = time.perf_counter()
            if frame.pts is None:
                frame.pts = encoded_v
            frame.time_base = self.video_stream.time_base
            out = self._fit(copy_out(frame) if self._copy_out else frame)
            if self._overlay is not None:
                out = self._overlay(out, self._media_seconds(frame))
            out.pict_type = PictureType.NONE
            self._pts_fifo.append(self._media_seconds(frame))
            made = self._encode(out)
            busy += time.perf_counter() - started
            for encoded in made:
                if not self._emit_encoded(encoded):
                    continue
                encoded_v += 1
                if paced:
                    self._pacer.tick(self._media_seconds(frame))
            if not self._options_checked:
                self._options_checked = True
                self._verify_encoder_options()
        return encoded_v, busy

    def _note_load(self, busy: float) -> None:
        """Feed one packet's cost to the load tracker and say when it changes course."""
        load = self._load
        if load is None or not load.record(busy, 1.0 / float(self.in_rate)):
            return
        if load.fraction:
            logger.warning(
                "the encoder is {:.0%} busy at {} fps; leaving out {:.0%} of frames "
                + "evenly so the stream keeps up",
                load.load,
                float(self.in_rate),
                load.fraction,
            )
        else:
            logger.info("the encoder keeps up again; no frames are being left out")

    def _open_encoder(self, name: str) -> VideoEncoder:
        """`name`'s encoder if it opens, else the codec table's."""
        opened = open_encoder(self._request, name)
        self.encoder_name = opened.name
        self._encoder_options_set = opened.options
        self._options_checked = opened.hardware
        return opened.encoder

    def _open_decoder(self, family: str) -> Decoder[VideoFrame]:
        """The hardware decoder asked for, if it opens. Its pictures are in uncached
        memory (5-9x slower): scaled ones are copied out or decoded in software."""
        name = self.accel.decoder_for(family)
        stream = self.video_stream.codec_context
        scaled = stream.width > self.width or stream.height > self.height
        if name != SOFTWARE and scaled and not leaves_uncached(name):
            logger.info(
                "{}x{} must be scaled to {}x{}: decoding in software, not on {}",
                stream.width,
                stream.height,
                self.width,
                self.height,
                name,
            )
            return as_video_decoder(threaded(self.video_stream))
        if name != SOFTWARE:
            try:
                decoder = open_video_decoder(self.video_stream, name)
            except Exception as exc:
                logger.warning("{} did not open ({}); decoding in software", name, exc)
            else:
                self.decoder_name = name
                self._copy_out = scaled
                if scaled:
                    logger.info(
                        "{}x{} is scaled to {}x{}: each kept picture is copied out "
                        + "of {}'s memory first",
                        stream.width,
                        stream.height,
                        self.width,
                        self.height,
                        name,
                    )
                return decoder
        return as_video_decoder(threaded(self.video_stream))

    def _decode(self, packet: Packet[Stream] | None) -> list[VideoFrame]:
        """Decode one packet; a failing hardware decoder hands over to software,
        which starts at the next keyframe (it has none of the pictures before)."""
        if self._await_key and packet is not None:
            if not packet.is_keyframe:
                self._awaited += 1
                return []
            self._await_key = False
            logger.info(
                "software decoding resumes at a keyframe, {} packets after the "
                + "hardware decoder failed",
                self._awaited,
            )
        try:
            return [*self.video_decoder.decode(packet)]
        except EOFError:
            logger.trace("the video decoder has given all it had")
            return []
        except (FFmpegError, DecoderStalled) as exc:
            if self.decoder_name == SOFTWARE:
                raise
            logger.warning(
                "{} failed ({}); decoding in software from the next keyframe",
                self.decoder_name,
                exc,
            )
        self.decoder_name = SOFTWARE
        self._copy_out = False  # software pictures are in ordinary memory
        self.video_decoder = as_video_decoder(threaded(self.video_stream))
        self._await_key = True
        self._awaited = 0
        return self._decode(packet)

    def _encode(self, frame: VideoFrame | None) -> list[Picture]:
        """Encode one picture; a failing hardware encoder hands over to software,
        and what it still held is lost with its timestamps."""
        encoder = self.video_encoder
        if encoder is None:
            raise RuntimeError("encoding before the encoder was opened")
        if frame is not None and frame.format.name != encoder.pix_fmt:
            frame = frame.reformat(format=encoder.pix_fmt)
        try:
            return encoder.encode(frame)
        except EOFError:
            logger.trace("the video encoder has given all it had")
            return []
        except (FFmpegError, EncoderFailed) as exc:
            if self._stop.is_set():
                logger.debug("the encoder stopped with the source: {}", exc)
                return []
            if self.encoder_name == self.codec.encoder:
                raise
            logger.warning(
                "{} failed ({}); encoding in software from here", self.encoder_name, exc
            )
        held = len(self._pts_fifo) - (1 if frame is not None else 0)
        for _ in range(max(0, held)):
            _ = self._pts_fifo.popleft()
        encoder.close()
        self.video_encoder = self._open_encoder(SOFTWARE)
        return self._encode(frame)

    def _emit_encoded(self, encoded: Picture) -> bool:
        """Send one encoded picture on; False for a packet with no picture in it."""
        payload = packetizer_input(self.codec, encoded.annex_b)
        if self._sets is not None and isinstance(payload, list):
            shaped = self._sets.shape(payload)
            if shaped is None:
                return False
            payload = shaped
        self._emit_video(self._next_pts(), payload, encoded.keyframe)
        return True

    def _verify_encoder_options(self) -> None:
        """Report the rate control that actually took effect."""
        if self.video_encoder is None or not self.codec.quality:
            return

        requested = dict(self._encoder_options_set)
        logger.info(
            "{} encoder options requested: {}",
            self.codec.name,
            ", ".join(f"{k}={v}" for k, v in sorted(requested.items())) or "(none)",
        )

        asked_for_constant_quality = self.codec.quality.get("b") == "0"
        bit_rate = self.video_encoder.bit_rate
        if asked_for_constant_quality and bit_rate:
            logger.warning(
                "{} was asked for constant quality (b=0) but opened with a "
                + "{} bps target, so the quantiser is not what is being held "
                + "and key frames are unbounded",
                self.codec.name,
                f"{bit_rate:,}",
            )
        else:
            logger.info(
                "{} rate control: {}",
                self.codec.name,
                f"{bit_rate:,} bps" if bit_rate else "constant quality",
            )

    def _media_seconds(self, frame: VideoFrame) -> float | None:
        """A decoded frame's presentation time, in seconds."""
        pts = frame.pts
        if pts is None:
            return None
        time_base = frame.time_base or self.video_stream.time_base
        return self._on_shared_timeline(pts, time_base, self.video_stream)

    def _origins(self) -> tuple[float, float]:
        """Where the picture's and the sound's clocks count from: one place, so
        a stream that starts later than the other keeps its distance from it."""
        video = _start(self.container)
        if self.audio_container is None:
            self._log_starts(video, video)
            return video, video
        audio = _start(self.audio_container)
        if abs(audio - video) > SHARED_CLOCK_SECONDS:
            logger.warning(
                "the separate sound starts {:.1f}s from the picture, too far for "
                + "one clock; timing each from its own start",
                audio - video,
            )
            return video, audio
        shared = min(video, audio)
        self._log_starts(shared, shared)
        return shared, shared

    def _log_starts(self, origin: float, audio_origin: float) -> None:
        streams: list[Stream] = [self.video_stream]
        if self.audio_stream is not None:
            streams.append(self.audio_stream)
        starts = [
            f"{s.type} {float(s.start_time * s.time_base):.3f}s"
            for s in streams
            if s.start_time is not None
        ]
        logger.info(
            "media clock: {}; timed from {:.3f}s (sound from {:.3f}s)",
            ", ".join(starts) or "no start times",
            origin,
            audio_origin,
        )

    def _origin_of(self, stream: Stream) -> float:
        separate = self.audio_container is not None and stream.type == "audio"
        return self._audio_origin if separate else self._origin

    def _on_shared_timeline(
        self, pts: int, time_base: AVRational | None, stream: Stream
    ) -> float | None:
        """Seconds from the start of the media's clock, shared by its streams."""
        if time_base is None:
            return None
        return pts * float(time_base) - self._origin_of(stream)

    def _packet_seconds[S: Stream](
        self, packet: Packet[S], stream: Stream | None = None
    ) -> float | None:
        """A demuxed packet's presentation time, in seconds."""
        pts = packet.pts
        if pts is None:
            return None
        stream = stream if stream is not None else self.video_stream
        return self._on_shared_timeline(
            pts, first_time_base(packet.time_base, stream.time_base), stream
        )

    def _audio_frames[S: Stream](self, packet: Packet[S], emitted_a: int) -> int:
        assert self.audio_encoder is not None and self.resampler is not None
        assert self.audio_decoder is not None
        if self._before_start(
            self._packet_seconds(packet, packet.stream), START_SLACK_SECONDS
        ):
            return emitted_a
        if self._audio_t0 is None:
            self._audio_t0 = self._packet_seconds(packet, packet.stream) or 0.0
        for frame in as_audio_decoder(self.audio_decoder).decode(packet):
            for resampled in self.resampler.resample(frame):
                encoder = as_audio_encoder(self.audio_encoder)
                for encoded in encoder.encode(resampled):
                    self._audio_buf.put(self._audio_pts(emitted_a), bytes(encoded))
                    emitted_a += 1
        return emitted_a

    def _snap_start(self) -> bool:
        """A passed-through stream can only begin on a key frame: move a later
        start back to the one at or before it (the sound follows). False if none."""
        if self.start_seconds <= 0:
            return True
        stream = self.video_stream
        target = self._origin_of(stream) + self.start_seconds
        seconds: float | None = None
        try:
            self.container.seek(
                int(target / float(stream.time_base)), stream=stream, backward=True
            )
            for packet in itertools.islice(
                self.container.demux(stream), SNAP_SEARCH_PACKETS
            ):
                if packet.is_keyframe:
                    seconds = self._packet_seconds(packet)
                    if seconds is not None:
                        self._key_pts = packet.pts
                        break
        except FFmpegError as exc:
            logger.warning("could not find the key frame before a seek ({})", exc)
            return False
        if seconds is None:
            logger.info("no key frame near {:.1f}s: re-encoding", self.start_seconds)
            return False
        logger.info(
            "passing through from the key frame at {:.2f}s (asked {:.2f}s)",
            seconds,
            self.start_seconds,
        )
        self.start_seconds = max(0.0, seconds)
        return True

    def _seek(self, container: InputContainer, stream: Stream) -> None:
        """Land the demuxer on the keyframe at or before `start_seconds`."""
        if self._key_pts is not None and stream is self.video_stream:
            # Exactly the key frame a pass-through starts on, not one before it,
            # even at the very start: finding it read past it.
            container.seek(self._key_pts, stream=stream, backward=True)
            return
        if self.start_seconds <= 0:
            return
        container.seek(
            int((self._origin_of(stream) + self.start_seconds) * av.time_base)
        )

    def _before_start(self, seconds: float | None, slack: float = 0.0) -> bool:
        """Whether a frame or packet is part of the run-up to a seek."""
        return (
            self.start_seconds > 0
            and seconds is not None
            and seconds < self.start_seconds - slack - TIME_EPSILON_SECONDS
        )

    def _audio_pts(self, index: int) -> float:
        """When the `index`th Opus packet plays."""
        return (self._audio_t0 or 0.0) + index * OPUS_FRAME_SECONDS

    def _next_pts(self) -> float | None:
        return self._pts_fifo.popleft() if self._pts_fifo else None

    def _decode_audio_only(self, container: InputContainer) -> None:
        """Decode the audio stream on its own thread, paced at its own rate. The
        container is released with the source, once no worker is in it."""
        try:
            stream = container.streams.audio[0]
            emitted = 0
            pacer = RealtimePacer(OPUS_PACKETS_PER_SECOND, self._speed)
            self._seek(container, stream)
            for packet in container.demux(stream):
                if self._stop.is_set():
                    return
                if packet.dts is None or packet.size == 0:
                    continue
                self.audio_decoder = stream.codec_context
                emitted = self._audio_frames(packet, emitted)
                seconds = self._packet_seconds(packet, stream)
                if not self._before_start(seconds, START_SLACK_SECONDS):
                    pacer.tick(seconds)
            emitted = self._flush_audio(emitted)
            logger.info("separate audio source: {} opus packets", emitted)
        except BaseException as exc:
            if self._stop.is_set():
                logger.debug("separate audio source stopped: {}", brief(str(exc)))
            else:
                self._fail(
                    exc, "separate audio source failed", self._audio_source or ""
                )
        finally:
            self._audio_buf.end()
            self._worker_done()

    def _flush_video(self, encoded_v: int) -> int:
        """What the decoder and encoder still hold, kept and drawn on as any
        other frame is."""
        encoded_v, _ = self._encode_frames(self._decode(None), encoded_v, False)
        encoded_v += sum(self._emit_encoded(e) for e in self._encode(None))
        return encoded_v

    def _flush_audio(self, emitted_a: int) -> int:
        """At the end, all the sound still inside: the decoder's, then the
        resampler's, then the encoder's (each holds some back)."""
        assert self.audio_encoder is not None and self.resampler is not None
        tail: list[AudioFrame] = []
        if self.audio_decoder is not None:
            try:
                tail = list(as_audio_decoder(self.audio_decoder).decode(None))
            except (EOFError, FFmpegError) as exc:
                logger.debug("the audio decoder had nothing to flush: {}", exc)
        resampled: list[AudioFrame] = []
        for frame in tail:
            resampled += self.resampler.resample(frame)
        try:
            resampled += self.resampler.resample(None)
        except (EOFError, FFmpegError, ValueError) as exc:
            logger.debug("the resampler had nothing to flush: {}", exc)
        encoder = as_audio_encoder(self.audio_encoder)
        for frame in resampled:
            for encoded in encoder.encode(frame):
                self._audio_buf.put(self._audio_pts(emitted_a), bytes(encoded))
                emitted_a += 1
        try:
            for encoded in encoder.encode(None):
                self._audio_buf.put(self._audio_pts(emitted_a), bytes(encoded))
                emitted_a += 1
        except EOFError:
            logger.debug("the audio encoder was already flushed")
        return emitted_a

    def warm(self) -> None:
        """Begin decoding now, ahead of anyone reading: the buffer fills, so
        the first reader finds the start of the media already made."""
        self._start()

    def plan_buffered_seek(self, target: float) -> BufferLanding | None:
        """Where a seek to `target` would land."""
        if not self.buffered:
            return None
        video = self._video_buf.plan(target, snap=SNAP_SECONDS)
        if video is None:
            return None
        audio: Landing | None = None
        if self.audio_encoder is not None:
            audio = self._audio_buf.plan_at(video.pts)
            if audio is None:
                return None
        return BufferLanding(video, audio)

    def apply_buffered_seek(self, landing: BufferLanding) -> bool:
        """Move both read positions, or neither (the buffers share one lock)."""
        audio = landing.audio
        with self._video_buf.lock:
            if not self._video_buf.holds(landing.video) or (
                audio is not None and not self._audio_buf.holds(audio)
            ):
                return False
            _ = self._video_buf.move_to(landing.video)
            if audio is not None:
                _ = self._audio_buf.move_to(audio)
            return True

    @property
    def read_until(self) -> float | None:
        """How far into the media the picture's reader has got (the sound's, when
        there is no picture), for picking a failed source up where it was."""
        buffer = self._video_buf if self.picture else self._audio_buf
        return buffer.read_until

    @property
    def buffered_until(self) -> float | None:
        """How far into the media what is made reaches (the earlier of the
        streams), for showing how much is ready."""
        ends = [b.buffered_until for b in self._sent_buffers()]
        known = [e for e in ends if e is not None]
        return min(known) if known else None

    def _sent_buffers(self) -> list[FrameBuffer[VideoPayload] | FrameBuffer[bytes]]:
        """The buffers someone reads: the picture's only if it is sent."""
        buffers: list[FrameBuffer[VideoPayload] | FrameBuffer[bytes]] = []
        if self.picture:
            buffers.append(self._video_buf)
        if self.audio_encoder is not None:
            buffers.append(self._audio_buf)
        return buffers

    def drops(self) -> tuple[int, int]:
        """Video frames and audio packets thrown away because the sender was
        too slow to take them."""
        return self._video_buf.dropped, self._audio_buf.dropped

    def buffer_bytes(self) -> tuple[int, float]:
        """What is made and waiting (picture and sound), in bytes, and the
        rate it is being made at, in bytes per second."""
        buffers = self._sent_buffers()
        return (
            sum(b.bytes_ahead for b in buffers),
            sum(b.fill_rate() for b in buffers),
        )

    def buffer_complete(self) -> bool:
        """Nothing more will be made until what is buffered is read: it ended,
        failed, or filled a buffer, which holds up only its own file's reader."""
        done = [b.complete for b in self._sent_buffers()]
        return all(done) if self.audio_container is not None else any(done)

    def close(self) -> None:
        """Stop decoding, then release PyAV, in that order; only once, and never
        under a worker still inside it (that worker releases it on its way out)."""
        with self._life:
            if self._closed:
                return
            self._closed = True
            workers = [w for w in (self._thread, self._audio_thread) if w is not None]
            workers = workers if self._started else []
        self._stop.set()
        self._video_buf.stop()
        self._audio_buf.stop()

        for worker in workers:
            worker.join(timeout=SOURCE_JOIN_SECONDS)
        with self._life:
            busy = self._live
        if busy:
            logger.warning(
                "{} source worker(s) still busy {:.0f}s after close (a read that "
                + "has not returned); the last releases the source when it stops",
                busy,
                SOURCE_JOIN_SECONDS,
            )
            return
        self._release()

    def _release(self) -> None:
        """Close the encoder and containers, once."""
        with self._life:
            if self._released:
                return
            self._released = True
        if self.video_encoder is not None:
            # An encoder outside the process would otherwise outlive the source.
            try:
                self.video_encoder.close()
            except Exception as exc:
                logger.warning("closing the encoder failed: {}", exc)
        for container in (self.container, self.audio_container):
            if container is not None:
                try:
                    container.close()
                except Exception as exc:
                    logger.debug("closing a container failed: {}", brief(str(exc)))

    def __enter__(self) -> PyAVSource:
        return self

    def __exit__(self, *exc_info: object) -> None:
        self.close()


@dataclass(frozen=True, slots=True)
class BufferLanding:
    video: Landing
    audio: Landing | None

    @property
    def pts(self) -> float:
        return self.video.pts


@final
class _VideoReader:
    """Video side of a `PyAVSource`."""

    def __init__(self, owner: PyAVSource) -> None:
        self._owner: PyAVSource = owner

    def iter_packets(self) -> Iterator[VideoPayload]:
        return self._owner.stream_video()

    def iter_timed(self) -> Iterator[Timed[VideoPayload]]:
        return self._owner.stream_video_timed()

    def close(self) -> None:
        self._owner.close()

    def __enter__(self) -> _VideoReader:
        return self

    def __exit__(self, *exc_info: object) -> None:
        self.close()


@final
class _AudioReader:
    """Audio side of a `PyAVSource`."""

    def __init__(self, owner: PyAVSource) -> None:
        self._owner: PyAVSource = owner

    def iter_packets(self) -> Iterator[bytes]:
        return self._owner.stream_audio()

    def iter_timed(self) -> Iterator[Timed[bytes]]:
        return self._owner.stream_audio_timed()

    def close(self) -> None:
        self._owner.close()

    def __enter__(self) -> _AudioReader:
        return self

    def __exit__(self, *exc_info: object) -> None:
        self.close()
