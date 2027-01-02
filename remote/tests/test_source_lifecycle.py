"""Who owns a source's native state, and how a source ends: finished, failed,
or closed while a worker is still inside PyAV."""

from __future__ import annotations

import threading
import time
from dataclasses import replace
from fractions import Fraction

import av
import numpy as np
import pytest
from strawberry_cord_testing.media import make_clip

from strawberry_remote.core.media.accel import SOFTWARE, DecoderStalled
from strawberry_remote.core.media.codecs.specs import VIDEO_CODECS
from strawberry_remote.core.media.source import PlainSource, VideoPlan, pyav_source
from strawberry_remote.core.media.source.buffer import FrameBuffer
from strawberry_remote.core.media.source.cadence import Cadence
from strawberry_remote.core.media.source.constants import ANNEX_B_START
from strawberry_remote.core.media.source.dropahead import DropAhead
from strawberry_remote.core.media.source.errors import SourceFailed
from strawberry_remote.core.media.source.pyav_source import PyAVSource

H264 = VIDEO_CODECS["H264"]


class Watched:
    """A real container that can hold a worker inside `demux`, or break there,
    and that counts its closes and notices one made while a worker is inside."""

    def __init__(self, real, *, hold_after=None, fail_after=None):
        self._real = real
        self._hold_after = hold_after
        self._fail_after = fail_after
        self.closes = 0
        self.busy = False
        self.closed_while_busy = False
        self.inside = threading.Event()
        self.release = threading.Event()

    def __getattr__(self, name):
        return getattr(self._real, name)

    def demux(self, *streams):
        for index, packet in enumerate(self._real.demux(*streams)):
            if index == self._hold_after:
                self.busy = True
                self.inside.set()
                self.release.wait(10)
                self.busy = False
            if index == self._fail_after:
                raise RuntimeError("the disk went away")
            yield packet

    def close(self):
        self.closes += 1
        self.closed_while_busy |= self.busy
        self._real.close()


class CountingEncoder:
    def __init__(self, real):
        self._real = real
        self.closes = 0

    def __getattr__(self, name):
        return getattr(self._real, name)

    def close(self):
        self.closes += 1
        self._real.close()


def _source(clip, **options) -> PyAVSource:
    return PyAVSource(
        str(clip),
        codec=H264,
        width=options.pop("width", 160),
        height=options.pop("height", 120),
        framerate=options.pop("framerate", 30),
        bitrate=options.pop("bitrate", 300_000),
        buffered=options.pop("buffered", True),
        **options,
    )


def _until(condition, seconds=10.0):
    deadline = time.monotonic() + seconds
    while not condition():
        assert time.monotonic() < deadline, "timed out"
        time.sleep(0.01)


def _drain(source: PyAVSource) -> dict[str, object]:
    """Read video and audio to the end together, as the two senders do."""
    results: dict[str, object] = {}

    def read(media: str) -> None:
        try:
            results[media] = list(getattr(source, media).iter_timed())
        except SourceFailed as exc:
            results[media] = exc

    threads = [threading.Thread(target=read, args=(m,)) for m in ("video", "audio")]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(30)
    return results


def test_close_never_pulls_a_container_from_under_a_worker(clip, monkeypatch):
    monkeypatch.setattr(pyav_source, "SOURCE_JOIN_SECONDS", 0.2)
    watched = Watched(av.open(str(clip)), hold_after=5)
    source = _source(clip, container=watched)
    source.warm()
    assert watched.inside.wait(10)
    source.close()
    assert watched.closes == 0, "closed while the worker was still demuxing"
    watched.release.set()
    _until(lambda: watched.closes == 1)
    assert not watched.closed_while_busy
    source.close()
    time.sleep(0.1)
    assert watched.closes == 1, "released twice"


def test_closing_from_two_threads_releases_once(clip):
    source = _source(clip)
    encoder = CountingEncoder(source.video_encoder)
    source.video_encoder = encoder
    source.warm()
    closers = [threading.Thread(target=source.close) for _ in range(4)]
    for closer in closers:
        closer.start()
    for closer in closers:
        closer.join(10)
    assert encoder.closes == 1


def test_a_source_closed_before_it_starts_never_starts(clip):
    source = _source(clip)
    source.close()
    source.warm()
    assert not source._thread.is_alive()
    assert list(source.video.iter_timed()) == []


def test_the_separate_sound_worker_is_kept_and_its_container_closed_once(clip):
    sound = Watched(av.open(str(clip)))
    source = _source(clip, audio_source=str(clip), audio_container=sound)
    results = _drain(source)
    assert results["video"] and results["audio"]
    worker = source._audio_thread
    assert worker is not None
    worker.join(10)
    source.close()
    assert sound.closes == 1


def test_a_worker_that_finishes_ends_the_readers_quietly(clip):
    with _source(clip, container=Watched(av.open(str(clip)))) as source:
        results = _drain(source)
        assert isinstance(results["video"], list) and results["video"]
        assert isinstance(results["audio"], list) and results["audio"]
        assert source.failure is None


def test_a_worker_that_breaks_fails_the_readers_instead_of_ending_them(clip):
    """An ending that looks like the end of the film advances the queue."""
    broken = Watched(av.open(str(clip)), fail_after=40)
    with _source(clip, container=broken) as source:
        results = _drain(source)
        assert isinstance(results["video"], SourceFailed)
        assert isinstance(results["audio"], SourceFailed)
        assert "the disk went away" in str(source.failure)


def test_a_broken_separate_sound_fails_the_picture_too(clip):
    sound = Watched(av.open(str(clip)), fail_after=10)
    with _source(clip, audio_source=str(clip), audio_container=sound) as source:
        results = _drain(source)
        assert isinstance(results["audio"], SourceFailed)
        assert isinstance(results["video"], SourceFailed)


def test_a_buffer_hands_out_what_it_has_then_the_failure():
    buffer: FrameBuffer[bytes] = FrameBuffer(rate=30, ahead=1.0)
    buffer.put(0.0, b"a")
    buffer.put(0.1, b"b")
    buffer.fail(RuntimeError("gone"))
    assert [e.payload for e in (buffer.get(), buffer.get())] == [b"a", b"b"]
    with pytest.raises(SourceFailed, match="gone"):
        buffer.get()
    buffer.stop()
    assert buffer.get() is None, "closing on purpose is not a failure"


class Wedging:
    """A hardware decoder that decodes a few packets and then wedges."""

    def __init__(self, stream, after: int):
        self._context = av.CodecContext.create("h264", "r")
        self._context.extradata = stream.codec_context.extradata
        self._after = after
        self.fed = 0

    def decode(self, packet=None):
        self.fed += 1
        if self.fed > self._after:
            raise DecoderStalled("packets in and no picture")
        return self._context.decode(packet)


def test_software_takes_over_from_a_wedged_decoder_at_a_keyframe(clip, monkeypatch):
    """Mid-GOP, software would start on a picture whose references it never saw."""
    fed: list[bool] = []
    real = pyav_source.threaded

    class Recording:
        def __init__(self, context):
            self._context = context

        def decode(self, packet=None):
            if packet is not None:
                fed.append(packet.is_keyframe)
            return self._context.decode(packet)

    with _source(clip) as source:
        source.decoder_name = "h264_v4l2m2m"
        source.video_decoder = Wedging(source.video_stream, after=10)
        monkeypatch.setattr(
            pyav_source, "threaded", lambda stream: Recording(real(stream))
        )
        timed = list(source.video.iter_timed())
        assert source.decoder_name == SOFTWARE
    assert fed and fed[0], "software was handed a packet that is not a keyframe"
    assert not [t.pts for t in timed if t.pts is not None and 0.4 < t.pts < 0.95]
    assert max(t.pts for t in timed if t.pts is not None) > 2.5


@pytest.mark.parametrize(
    ("source_fps", "target", "kept"),
    [(60, 30, 30), (50, 30, 30), (30, 30, 30), (24, 30, 24), (30, 15, 15)],
)
def test_the_cadence_keeps_the_target_rate_by_timestamp(source_fps, target, kept):
    cadence = Cadence(target)
    times = [float(Fraction(i, source_fps)) for i in range(source_fps * 4)]
    assert sum(cadence.keep(t) for t in times) == pytest.approx(kept * 4, abs=1)


def test_the_cadence_follows_a_jump_back_in_time():
    cadence = Cadence(30)
    assert all(cadence.keep(i / 30) for i in range(90))
    assert cadence.keep(0.0), "a stream that restarts its clock is not frozen"
    assert cadence.keep(None), "a frame with no time cannot be judged; it is kept"


@pytest.fixture(scope="module")
def remuxable(tmp_path_factory):
    """H.264 at the size sent, no B-frames: passed through as it is."""
    return make_clip(
        tmp_path_factory.mktemp("remux") / "r.mp4", seconds=3.0, audio=False
    )


def _annex_b(payload) -> bytes:
    if isinstance(payload, list):
        return b"".join(ANNEX_B_START + nal for nal in payload)
    return payload


def _luma(frame: av.VideoFrame) -> np.ndarray:
    return frame.reformat(format="gray").to_ndarray().astype(np.int16)


def test_a_remux_passes_every_packet(remuxable):
    with _source(remuxable, width=320, height=240, bitrate=5_000_000) as source:
        assert not source.reencoded
        assert len(list(source.iter_packets())) == 90


@pytest.fixture(scope="module")
def remuxable_with_sound(tmp_path_factory):
    """As `remuxable`, with sound; a key frame every second."""
    return make_clip(tmp_path_factory.mktemp("remux") / "s.mp4", seconds=3.0)


def test_a_seek_passes_through_from_the_key_frame_before_it(remuxable_with_sound):
    """The bug this catches: after any seek or resume a source that could pass
    through was re-encoded instead, which a Pi cannot do at 1080p60."""
    with _source(
        remuxable_with_sound,
        width=320,
        height=240,
        bitrate=5_000_000,
        start_seconds=1.5,
    ) as source:
        assert not source.reencoded, "passed through, not re-encoded"
        assert source.start_seconds == pytest.approx(1.0)
        video = list(source.stream_video_timed())
        audio = list(source.stream_audio_timed())
    assert len(video) == 60, "every picture from the key frame on"
    assert video[0].pts == pytest.approx(1.0)
    types = {nal[0] & 0x1F for nal in video[0].payload}
    assert 5 in types, "the first picture sent is the key frame"
    assert audio and audio[0].pts == pytest.approx(1.0, abs=0.03), "sound follows"


@pytest.fixture(scope="module")
def joined_mid_gop(remuxable, tmp_path_factory):
    """`remuxable` as MPEG-TS, from a third of a second in: as a live stream joined
    between key frames arrives, its first pictures needing ones never sent."""
    out = tmp_path_factory.mktemp("live") / "joined.ts"
    with av.open(str(remuxable)) as src, av.open(str(out), "w", format="mpegts") as dst:
        stream = src.streams.video[0]
        copy = dst.add_stream_from_template(stream)
        for n, packet in enumerate(src.demux(stream)):
            if packet.dts is None or n < 10:
                continue
            packet.stream = copy
            dst.mux(packet)
    return out


def test_a_stream_joined_between_key_frames_passes_through_from_the_next_one(
    joined_mid_gop,
):
    """The bug this catches: pass-through sent whatever came first, so a viewer
    got pictures that refer to ones never sent, until the next key frame."""
    with _source(joined_mid_gop, width=320, height=240, bitrate=5_000_000) as source:
        assert not source.reencoded, "passed through, not re-encoded"
        video = list(source.stream_video_timed())
    assert video, "pictures from the next key frame on"
    assert 5 in {nal[0] & 0x1F for nal in video[0].payload}, "a key frame first"
    assert {7, 8} <= {nal[0] & 0x1F for nal in video[0].payload}, "with its SPS/PPS"


def test_a_seek_into_the_first_second_still_starts_on_its_key_frame(
    remuxable_with_sound,
):
    """The bug this catches: a start snapped back to the first key frame became
    "from the beginning", which skipped the re-seek, so the key frame the search
    had read was never sent and the stream began on a picture that needs it."""
    with _source(
        remuxable_with_sound,
        width=320,
        height=240,
        bitrate=5_000_000,
        start_seconds=0.5,
    ) as source:
        assert not source.reencoded, "passed through, not re-encoded"
        assert source.start_seconds == 0.0
        video = list(source.stream_video_timed())
    assert video[0].pts == pytest.approx(0.0)
    assert 5 in {nal[0] & 0x1F for nal in video[0].payload}, "a key frame first"
    assert len(video) == 90, "every picture from the start"


def test_halving_a_remuxable_clip_reencodes_and_every_picture_is_right(remuxable):
    """Dropping every other compressed packet loses the references the rest are
    predicted from: viewers saw smeared, wrong pictures."""
    with _source(
        remuxable, width=320, height=240, framerate=15, bitrate=5_000_000
    ) as source:
        assert source.reencoded, "frames can only be left out by re-encoding"
        timed = list(source.video.iter_timed())
    assert len(timed) == pytest.approx(45, abs=1)

    with av.open(str(remuxable)) as original:
        reference = {
            round(float(f.pts * f.time_base) * 30): _luma(f)
            for f in original.decode(video=0)
        }
    decoder = av.CodecContext.create("h264", "r")
    pictures = []
    for item in timed:
        pictures.extend(decoder.decode(av.Packet(_annex_b(item.payload))))
    pictures.extend(decoder.decode(None))
    assert len(pictures) == len(timed), "every picture sent must decode"
    for item, picture in zip(timed, pictures, strict=True):
        assert item.pts is not None
        difference = np.abs(_luma(picture) - reference[round(item.pts * 30)]).mean()
        assert difference < 4, f"the picture at {item.pts:.2f}s is not the source's"


@pytest.fixture(scope="module")
def with_b_frames(tmp_path_factory):
    """60 fps with B-frames nothing refers to: what a 60 to 30 cut can skip."""
    return make_clip(
        tmp_path_factory.mktemp("bframes") / "b.mp4",
        seconds=4.0,
        fps=60,
        audio=False,
        options={"preset": "veryfast", "bf": "3", "x264-params": "b-pyramid=none"},
    )


def _halved(clip, monkeypatch, skipping: bool) -> tuple[list, int]:
    """The pictures a 60 to 30 cut sends, and how many packets went undecoded."""
    if not skipping:
        monkeypatch.setattr(DropAhead, "skip", lambda *_: False)
    with _source(clip, width=320, height=240, framerate=30, bitrate=5_000_000) as s:
        assert s.reencoded
        timed = list(s.video.iter_timed())
        drop = s._drop_ahead
    monkeypatch.undo()
    return timed, (drop.skipped if drop is not None else 0)


def test_a_rate_cut_skips_decoding_what_it_drops_and_sends_the_same(
    with_b_frames, monkeypatch
):
    """60 to 30 on a Pi spends most of its CPU decoding pictures it then throws
    away. Unreferenced ones are now not decoded: the same pictures go out."""
    skipped_run, skipped = _halved(with_b_frames, monkeypatch, skipping=True)
    full_run, _ = _halved(with_b_frames, monkeypatch, skipping=False)
    assert skipped >= 60, f"only {skipped} of 240 packets went undecoded"
    assert [t.pts for t in skipped_run] == [t.pts for t in full_run]
    assert len(skipped_run) == pytest.approx(120, abs=1)

    with av.open(str(with_b_frames)) as original:
        reference = {
            round(float(f.pts * f.time_base) * 60): _luma(f)
            for f in original.decode(video=0)
        }
    decoder = av.CodecContext.create("h264", "r")
    pictures = []
    for item in skipped_run:
        pictures.extend(decoder.decode(av.Packet(_annex_b(item.payload))))
    pictures.extend(decoder.decode(None))
    assert len(pictures) == len(skipped_run), "every picture sent must decode"
    for item, picture in zip(skipped_run, pictures, strict=True):
        difference = np.abs(_luma(picture) - reference[round(item.pts * 60)]).mean()
        assert difference < 4, f"the picture at {item.pts:.2f}s is not the source's"


class SlowSource(PlainSource):
    """Its reopen (the second acquisition) or its first pipeline's setup waits
    to be let go: a slow network, or a slow hardware encoder."""

    def __init__(self, url: str, slow: str) -> None:
        self.slow = slow
        self.calls = {"acquire": 0, "build": 0}
        self.entered = threading.Event()
        self.go = threading.Event()
        super().__init__(url)

    def _wait(self, step: str, at: int) -> None:
        self.calls[step] += 1
        if self.slow == step and self.calls[step] == at:
            self.entered.set()
            assert self.go.wait(3)

    def acquire(self):
        self._wait("acquire", 2)
        return super().acquire()

    def _build(self, opened, codec):
        built = super()._build(opened, codec)
        self._wait("build", 1)
        return built


@pytest.mark.parametrize("slow", ["acquire", "build"])
def test_a_seek_is_not_stuck_behind_a_slow_reopen(clip, slow):
    """Opening held the lock, so a seek from the event loop waited on the network;
    a pipeline made meanwhile for the old place is thrown away and made again."""
    source = SlowSource(str(clip), slow)
    plan = VideoPlan(
        width=160, height=120, fps=30, bitrate=300_000, bitrate_max=600_000
    )
    _ = source.configure(H264, plan=plan)
    source.discard()
    result = {}
    opener = threading.Thread(
        target=lambda: result.setdefault("reader", source.reader("video"))
    )
    opener.start()
    assert source.entered.wait(10)
    started = time.monotonic()
    _ = source.seek(1.0)
    source.hold()
    source.unhold()
    elapsed = time.monotonic() - started
    source.go.set()
    opener.join(20)
    assert elapsed < 0.5, f"the seek waited {elapsed:.1f}s for the reopen"
    current, _ = result["reader"]
    assert current.start_seconds == pytest.approx(1.0), "built for the old place"
    source.release(current)
    source.discard()


class BreaksOnce(PlainSource):
    """Its first container breaks part-way; a reopen reads cleanly."""

    FAIL_AFTER = 150

    def acquire(self):
        opened = super().acquire()
        if getattr(self, "broke", False):
            return opened
        self.broke = True
        broken = Watched(opened.container, fail_after=self.FAIL_AFTER)
        return replace(opened, container=broken)


@pytest.mark.parametrize("held", [False, True], ids=["let-go", "held"])
def test_a_file_that_fails_part_way_reopens_where_it_got_to(clip, held):
    """Not from the start, and not skipped as if it had ended; a held buffer is
    not kept once it has failed."""
    source = BreaksOnce(str(clip))
    plan = VideoPlan(
        width=160, height=120, fps=30, bitrate=300_000, bitrate_max=600_000
    )
    _ = source.configure(H264, plan=plan)
    if held:
        source.hold()
    first, reader = source.reader("video")
    times = []
    with pytest.raises(SourceFailed):
        for item in reader.iter_timed():
            times.append(item.pts)
    source.release(first)
    second, _ = source.reader("video")
    assert second is not first
    assert 0.5 < second.start_seconds == pytest.approx(max(times))
    source.release(second)
    source.discard()


def test_the_sound_alone_that_fails_part_way_reopens_where_it_got_to(clip):
    """The bug this catches: with no picture the reopening asked the (empty)
    picture buffer where it had got to, so it started from the beginning and
    replayed the same stretch for ever."""

    class SoundBreaksOnce(BreaksOnce):
        FAIL_AFTER = 60  # of fewer packets: the sound's alone

    source = SoundBreaksOnce(str(clip))
    _ = source.configure(H264, picture=False)
    first, reader = source.reader("audio")
    times = []
    with pytest.raises(SourceFailed):
        for item in reader.iter_timed():
            times.append(item.pts)
    source.release(first)
    second, _ = source.reader("audio")
    assert second is not first
    assert 0.5 < second.start_seconds == pytest.approx(max(times), abs=0.05)
    source.release(second)
    source.discard()


def test_a_buffered_seek_the_sound_can_no_longer_take_moves_neither(clip):
    """The bug this catches: the picture's reader was moved, then the sound's
    landing was found trimmed; the picture stayed moved and the sound did not."""
    from strawberry_remote.core.media.source.buffer import Landing
    from strawberry_remote.core.media.source.pyav_source import BufferLanding

    source = _source(clip)
    try:
        source.warm()
        _until(lambda: (source.buffered_until or 0.0) > 1.0)
        for _, _ in zip(range(20), source.video.iter_timed(), strict=False):
            pass
        landing = source.plan_buffered_seek(0.2)
        assert landing is not None and landing.audio is not None
        trimmed = BufferLanding(video=landing.video, audio=Landing(index=-1, pts=0.0))
        assert not source.apply_buffered_seek(trimmed)
        following = next(source.video.iter_timed())
        assert following.pts > 0.5, "the picture's reader moved alone"
        assert source.apply_buffered_seek(landing)
        assert next(source.video.iter_timed()).pts < 0.5
    finally:
        source.close()


def test_only_whole_number_cuts_of_unreferenced_pictures_are_skipped():
    from strawberry_remote.core.media.source.dropahead import length_size

    avcc = bytes([1, 0x64, 0, 0x1F, 0xFF])
    assert length_size(avcc) == 4 and length_size(b"\x00\x00\x00\x01\x67") is None
    unreferenced = b"\x00\x00\x00\x03\x01\xaa\xbb"  # nal_ref_idc 0, a slice
    referenced = b"\x00\x00\x00\x03\x41\xaa\xbb"  # nal_ref_idc 2
    drop = DropAhead(Fraction(60), Fraction(30), 4)
    assert not drop.skip(1 / 60, unreferenced), "no grid until a picture is kept"
    drop.kept(0.0)
    assert drop.skip(1 / 60, unreferenced)
    assert not drop.skip(1 / 60, referenced), "another picture is predicted from it"
    assert not drop.skip(2 / 60, unreferenced), "a kept slot"
    assert not drop.skip(1.4 / 60, unreferenced), "off the grid: decode it"
    assert not drop.skip(-1 / 60, unreferenced), "before the anchor"
    assert drop.skip(3 / 60, unreferenced)
    annex_b = DropAhead(Fraction(60000, 1001), Fraction(30000, 1001), None)
    annex_b.kept(10.0)
    assert annex_b.skip(
        10.0 + 1001 / 60000, b"\x00\x00\x01\x09\x10\x00\x00\x01\x01\xaa"
    )
    drop.kept(5.0 + 1 / 60)  # the cadence restarted off the grid: follow it
    assert drop.skip(5.0 + 2 / 60, unreferenced)
    assert not DropAhead(Fraction(50), Fraction(30), 4).active, "three in five"
    assert not DropAhead(Fraction(30), Fraction(30), 4).active


def test_a_picture_is_skipped_only_when_nothing_about_it_is_in_doubt():
    """The bug this catches: a packet was judged by its slices alone, so one
    carrying new parameter sets, or cut short, went undecoded; and after a
    missing picture the one the cadence would keep was skipped for being odd."""
    unreferenced = b"\x00\x00\x00\x03\x01\xaa\xbb"
    with_sps = b"\x00\x00\x00\x02\x67\x64" + unreferenced
    cut_short = unreferenced + b"\x00\x00\x00\x09\x01\xaa"
    with_sei = b"\x00\x00\x00\x02\x06\x05" + unreferenced
    drop = DropAhead(Fraction(60), Fraction(30), 4)
    drop.kept(0.0)
    assert not drop.skip(1 / 60, with_sps), "parameter sets change the decoder"
    drop.kept(2 / 60)
    assert not drop.skip(3 / 60, cut_short), "lengths that do not add up"
    drop.kept(4 / 60)
    assert drop.skip(5 / 60, with_sei), "an SEI alongside changes nothing"
    drop.kept(6 / 60)
    assert drop.skip(7 / 60, unreferenced)
    # slot 8 (kept) never arrives: 9 may be what the cadence keeps instead
    assert not drop.skip(9 / 60, unreferenced)


def test_a_reopen_whose_sound_fails_closes_the_picture_it_opened(
    clip, tmp_path, monkeypatch
):
    """The bug this catches: the picture's container was opened, the sound's
    failed, and the first was left to the garbage collector."""
    from strawberry_remote.core.media.source import source as source_module
    from strawberry_remote.core.media.source.pyav_source import PyAVSource

    closed: list[str] = []

    class _Container:
        def __init__(self, url: str) -> None:
            self.url = url

        def close(self) -> None:
            closed.append(self.url)

    source = PlainSource(str(clip))
    first = source.acquire()
    if first.container is not None:
        first.container.close()

    def picture_only(url: str):
        if url.endswith("sound.m4a"):
            raise OSError("the sound's address has expired")
        return first.probe, _Container(url)

    last = source_module.Opened(first.probe, first.video, str(tmp_path / "sound.m4a"))
    fresh = source_module.Opened(first.probe, first.video, None)
    monkeypatch.setattr(PyAVSource, "probe_open", staticmethod(picture_only))
    monkeypatch.setattr(source, "acquire", lambda: fresh)
    source._reuse_urls = True
    assert source._reopen(last) is fresh
    assert closed == [first.video]
