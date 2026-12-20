"""The media source: one PyAV container, decoded and encoded in process."""

from __future__ import annotations

import fractions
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
    VideoCodecContext,
    VideoFrame,
    VideoStream,
)
from av.container import InputContainer
from av.rational import AVRational
from av.stream import Stream
from av.subtitles.stream import SubtitleStream
from av.video.frame import PictureType

from strawberry.common.logs import context_thread, get_logger
from strawberry.core.media.codecs.specs import VIDEO_CODECS, VideoCodec
from strawberry.core.media.encode.constants import (
    DEFAULT_FRAMERATE,
    DEFAULT_HEIGHT,
    DEFAULT_WIDTH,
)
from strawberry.core.media.encode.video import (
    codec_family,
    open_video_encoder,
    packetizer_input,
)
from strawberry.core.media.frames import Timed, VideoPayload
from strawberry.core.media.pace.realtime import RealtimePacer
from strawberry.core.media.source.buffer import FrameBuffer, Landing
from strawberry.core.media.source.constants import (
    ANNEXB_FILTER,
    KEEP_BEHIND_SECONDS,
    OPUS_BITRATE,
    OPUS_FRAME_SECONDS,
    OPUS_FRAME_SIZE,
    OPUS_LAYOUT,
    OPUS_PACKETS_PER_SECOND,
    OPUS_RATE,
    QUEUE_SECONDS,
    READ_AHEAD_SECONDS,
    READ_AHEAD_SPEED,
    REMUX_BITRATE_TOLERANCE,
    SHARED_CLOCK_SECONDS,
    SNAP_SECONDS,
    SOURCE_JOIN_SECONDS,
    START_SLACK_SECONDS,
    TIME_EPSILON_SECONDS,
)
from strawberry.core.media.source.fit import Fitter
from strawberry.core.media.source.load import EncodeLoad
from strawberry.core.media.source.probe import (
    Probe,
    as_fraction,
    first_time_base,
    open_container,
    probe_audio,
    probe_container_duration,
    probe_video,
)
from strawberry.core.media.source.types import FrameOverlay, PacketFilter
from strawberry.core.media.subtitles import LiveCues
from strawberry.core.media.subtitles.cues import packet_cues
from strawberry.core.media.subtitles.embedded import embedded_tracks
from strawberry.core.media.typed_av import (
    as_audio_decoder,
    as_audio_encoder,
    as_video_decoder,
    as_video_encoder,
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


def _remux_allowed(
    stream: VideoStream, target_bitrate: int | None, source_bitrate: int, start: float
) -> bool:
    """Passing the source's frames through needs a target to hold it to, a
    source near it, frames in presentation order, and a start at the beginning."""
    near_target = (
        bool(target_bitrate)
        and source_bitrate <= (target_bitrate or 0) * REMUX_BITRATE_TOLERANCE
    )
    return near_target and not stream.codec_context.has_b_frames and start <= 0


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
                video=tuple(probe_video(s) for s in streams.video),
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
    ) -> None:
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
        self._fit: Fitter = Fitter(width, height)
        self._pts_fifo: deque[float | None] = deque()
        self._audio_t0: float | None = None
        self.step: int = max(1, round(float(self.in_rate / self.out_rate)))
        self._video_seen: int = 0
        self._decoded: int = 0
        self._load: EncodeLoad | None = None if buffered else EncodeLoad()

        self.reencoded: bool = True
        self._bsf: BitStreamFilterContext | None = None
        self.video_encoder: VideoCodecContext | None = None
        self.video_decoder: VideoCodecContext = self.video_stream.codec_context

        in_bitrate = self.video_stream.bit_rate or 0
        matches = codec_family(in_codec) == codec_family(self.codec.name)
        same_size = in_w == width and in_h == height
        remux_ok = overlay is None and _remux_allowed(
            self.video_stream, bitrate, in_bitrate, self.start_seconds
        )

        if matches and same_size and remux_ok:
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
            encoder, options = open_video_encoder(
                self.codec,
                width=width,
                height=height,
                framerate=framerate,
                time_base=self.video_stream.time_base,
                bitrate=bitrate,
                bitrate_max=bitrate_max,
                preset=preset,
                crf=crf,
                profile=profile,
            )
            self._encoder_options_set = options
            self._options_checked = False
            self.video_encoder = encoder
            logger.info(
                "PyAV encode: {} {}x{} @{}fps (source {} {}x{} @{}, keeping 1 in {})",
                self.codec.encoder,
                width,
                height,
                framerate,
                in_codec,
                in_w,
                in_h,
                float(self.in_rate),
                self.step,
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
        """Start decoding on the first read, not at construction."""
        if self._started:
            return
        self._started = True
        self._thread.start()

    def _decode_loop(self) -> None:
        try:
            self._decode_and_encode()
        except BaseException as exc:
            if not self._closed:
                logger.exception("PyAV source failed")
            else:
                logger.debug("PyAV source stopped: {}", exc)
        finally:
            self._video_buf.end()
            self._audio_buf.end()

    def _emit_video(self, pts: float | None, payload: VideoPayload, key: bool) -> None:
        self._video_buf.put(pts, payload, key)

    def _decode_and_encode(self) -> None:
        want_audio = self.audio_encoder is not None and self.resampler is not None
        if self.audio_container is not None and want_audio:
            context_thread(self._decode_audio_only, self.audio_container).start()

        streams: list[VideoStream | AudioStream | SubtitleStream] = [self.video_stream]
        if want_audio and self.audio_container is None and self.audio_stream:
            streams.append(self.audio_stream)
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
        seen = self._video_seen
        self._video_seen += 1
        if self.step > 1 and seen % self.step:
            return encoded_v
        pts = self._packet_seconds(packet)
        if self._bsf is not None:
            for filtered in cast("PacketFilter", self._bsf).filter(packet):
                self._emit_video(
                    pts,
                    packetizer_input(self.codec, bytes(filtered)),
                    filtered.is_keyframe,
                )
                encoded_v += 1
        else:
            self._emit_video(pts, bytes(packet), packet.is_keyframe)
            encoded_v += 1
            self._pacer.tick(self._packet_seconds(packet))
        return encoded_v

    def _reencode_packet(
        self, packet: Packet[Stream], encoded_v: int, paced: bool
    ) -> int:
        assert self.video_encoder is not None
        emitted = encoded_v
        skip = self.step > 1 and (self._decoded % self.step) != 0
        self._decoded += 1
        busy = 0.0
        started = time.perf_counter()
        frames = list(as_video_decoder(self.video_decoder).decode(packet))
        busy += time.perf_counter() - started
        for frame in frames:
            if skip or (self._load is not None and self._load.skip()):
                continue
            if self._before_start(self._media_seconds(frame)):
                continue
            started = time.perf_counter()
            if frame.pts is None:
                frame.pts = emitted
            frame.time_base = self.video_stream.time_base
            out = self._fit(frame)
            if self._overlay is not None:
                out = self._overlay(out, self._media_seconds(frame))
            out.pict_type = PictureType.NONE
            self._pts_fifo.append(self._media_seconds(frame))
            made = list(as_video_encoder(self.video_encoder).encode(out))
            busy += time.perf_counter() - started
            for encoded in made:
                self._emit_video(
                    self._next_pts(),
                    packetizer_input(self.codec, bytes(encoded)),
                    encoded.is_keyframe,
                )
                encoded_v += 1
                if paced:
                    self._pacer.tick(self._media_seconds(frame))
            if not self._options_checked:
                self._options_checked = True
                self._verify_encoder_options()
            emitted += 1
        self._note_load(busy)
        return encoded_v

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

    def _seek(self, container: InputContainer, stream: Stream) -> None:
        """Land the demuxer on the keyframe at or before `start_seconds`."""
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
        """Decode the audio stream on its own thread, paced at its own rate."""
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
            logger.exception("separate audio source failed: {}", exc)
        finally:
            container.close()

    def _flush_video(self, encoded_v: int) -> int:
        assert self.video_encoder is not None
        drained: list[VideoFrame]
        try:
            drained = [*as_video_decoder(self.video_decoder).decode(None)]
        except EOFError:
            drained = []
        for frame in drained:
            out = self._fit(frame)
            self._pts_fifo.append(self._media_seconds(frame))
            for encoded in as_video_encoder(self.video_encoder).encode(out):
                self._emit_video(
                    self._next_pts(),
                    packetizer_input(self.codec, bytes(encoded)),
                    encoded.is_keyframe,
                )
                encoded_v += 1
        try:
            for encoded in as_video_encoder(self.video_encoder).encode(None):
                self._emit_video(
                    self._next_pts(),
                    packetizer_input(self.codec, bytes(encoded)),
                    encoded.is_keyframe,
                )
                encoded_v += 1
        except EOFError:
            pass
        return encoded_v

    def _flush_audio(self, emitted_a: int) -> int:
        assert self.audio_encoder is not None and self.resampler is not None
        try:
            _: list[AudioFrame] = self.resampler.resample(None)
        except Exception as exc:
            logger.debug("the resampler had nothing to flush: {}", exc)
        try:
            for encoded in as_audio_encoder(self.audio_encoder).encode(None):
                self._audio_buf.put(self._audio_pts(emitted_a), bytes(encoded))
                emitted_a += 1
        except EOFError:
            pass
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
        """Move both read positions."""
        with self._video_buf.lock:
            if not self._video_buf.move_to(landing.video):
                return False
            if landing.audio is not None and not self._audio_buf.move_to(landing.audio):
                return False
            return True

    @property
    def buffered_until(self) -> float | None:
        """How far into the media what is made reaches (the earlier of the
        streams), for showing how much is ready."""
        ends = [self._video_buf.buffered_until]
        if self.audio_encoder is not None:
            ends.append(self._audio_buf.buffered_until)
        known = [e for e in ends if e is not None]
        return min(known) if known else None

    def drops(self) -> tuple[int, int]:
        """Video frames and audio packets thrown away because the sender was
        too slow to take them."""
        return self._video_buf.dropped, self._audio_buf.dropped

    def buffer_bytes(self) -> tuple[int, float]:
        """What is made and waiting (picture and sound), in bytes, and the
        rate it is being made at, in bytes per second."""
        buffers: list[FrameBuffer[VideoPayload] | FrameBuffer[bytes]] = [
            self._video_buf
        ]
        if self.audio_encoder is not None:
            buffers.append(self._audio_buf)
        return (
            sum(b.bytes_ahead for b in buffers),
            sum(b.fill_rate() for b in buffers),
        )

    def close(self) -> None:
        """Stop decoding, then release PyAV, in that order."""
        if self._closed:
            return
        self._closed = True
        self._stop.set()

        self._video_buf.stop()
        self._audio_buf.stop()

        if self._started:
            self._thread.join(timeout=SOURCE_JOIN_SECONDS)

        for container in (self.container, self.audio_container):
            if container is not None:
                try:
                    container.close()
                except Exception as exc:
                    logger.debug("closing a container failed: {}", exc)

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
