"""Burning subtitles into the picture: the switchable burner and the encoder hook."""

from pathlib import Path

import av
import numpy as np
import pytest
from strawberry_cord_testing.media import make_clip

from strawberry_remote.core.media.codecs.specs import VIDEO_CODECS
from strawberry_remote.core.media.source.pyav_source import PyAVSource
from strawberry_remote.core.media.subtitles import Cue, CueIndex, SubtitleBurner

AV1_SAMPLE = Path(__file__).parent / "fixtures" / "av1_sample.ivf"

WIDTH, HEIGHT = 320, 180


def picture(value=60):
    frame = av.VideoFrame.from_ndarray(
        np.full((HEIGHT * 3 // 2, WIDTH), value, dtype=np.uint8), format="yuv420p"
    )
    frame.pts = 0
    return frame


def luma(frame):
    return frame.to_ndarray()[:HEIGHT]


def cue(start=1.0, end=2.0, text="Hello"):
    return Cue(start, end, text)


def test_a_burner_with_nothing_selected_hands_back_the_very_frame():
    burner = SubtitleBurner()
    frame = picture()
    assert not burner.showing
    assert burner(frame, 1.5) is frame


def test_a_frame_outside_every_cue_is_untouched_and_inside_one_it_is_burned():
    burner = SubtitleBurner()
    burner.select(CueIndex([cue()]))
    frame = picture()
    assert burner(frame, 0.5) is frame and burner(frame, 2.0) is frame
    burned = burner(frame, 1.5)
    assert burned is not frame and burner.showing
    assert (luma(frame) == 60).all(), "the decoder's frame is never written to"
    changed = luma(burned) != 60
    rows = np.flatnonzero(changed.any(axis=1))
    assert rows.size and rows.min() > HEIGHT // 2, "captions sit in the lower half"
    assert burned.pts == frame.pts


def test_a_frame_with_no_known_time_is_not_burned():
    burner = SubtitleBurner()
    burner.select(CueIndex([cue()]))
    frame = picture()
    assert burner(frame, None) is frame


def test_the_track_can_be_switched_and_switched_off_while_playing():
    burner = SubtitleBurner()
    frame = picture()
    burner.select(CueIndex([cue(text="English")]))
    english = luma(burner(frame, 1.5))
    burner.select(CueIndex([cue(text="Русский")]))
    russian = luma(burner(frame, 1.5))
    assert (english != russian).any()
    burner.select(None)
    assert burner(frame, 1.5) is frame and not burner.showing


@pytest.fixture(scope="module")
def clip(tmp_path_factory):
    return make_clip(
        tmp_path_factory.mktemp("burn") / "h264.mp4",
        seconds=1.0,
        width=WIDTH,
        height=HEIGHT,
    )


def open_source(clip, **options):
    return PyAVSource(
        str(clip),
        codec=VIDEO_CODECS["VP8"],
        width=options.pop("width", WIDTH),
        height=options.pop("height", HEIGHT),
        framerate=30,
        **options,
    )


def first_picture(source):
    with source:
        payload = next(iter(source.iter_packets()))
    decoder = av.CodecContext.create("vp8", "r")
    (decoded,) = decoder.decode(av.Packet(payload))
    return decoded.to_ndarray()[:HEIGHT]


def test_every_frame_goes_through_the_overlay_with_its_media_time(clip):
    seen = []

    def spy(frame, seconds):
        seen.append(seconds)
        return frame

    with open_source(clip, overlay=spy) as source:
        for _ in zip(range(10), source.iter_packets(), strict=False):
            pass
    assert len(seen) >= 10 and all(s is not None for s in seen)
    assert seen == sorted(seen) and seen[0] < 0.1 and seen[-1] > seen[0]


def test_the_frame_the_overlay_returns_is_the_one_that_is_encoded(clip):
    def white(frame, seconds):
        solid = av.VideoFrame.from_ndarray(
            np.full((HEIGHT * 3 // 2, WIDTH), 235, dtype=np.uint8), format="yuv420p"
        )
        solid.pts, solid.time_base = frame.pts, frame.time_base
        return solid

    plain = first_picture(open_source(clip))
    covered = first_picture(open_source(clip, overlay=white))
    assert covered.mean() > 200 > plain.mean() + 20


def test_a_source_that_could_be_passed_through_is_re_encoded_to_draw_on_it():
    options = {
        "codec": VIDEO_CODECS["AV1"],
        "width": 640,
        "height": 360,
        "framerate": 30,
        "bitrate": 6_000_000,
    }
    with PyAVSource(str(AV1_SAMPLE), **options) as plain:
        assert not plain.reencoded, "this is the case the overlay has to override"
    with PyAVSource(
        str(AV1_SAMPLE), overlay=lambda frame, seconds: frame, **options
    ) as drawn:
        assert drawn.reencoded and drawn.video_encoder is not None
