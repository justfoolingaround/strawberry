"""Run as a script with uv run --offline python tests/test_subtitles.py to benchmark."""

from collections.abc import Callable
from contextlib import nullcontext
from fractions import Fraction
from pathlib import Path
from timeit import repeat
from unittest.mock import Mock

import av
import chardet
import numpy as np
import pytest
from av.error import InvalidDataError
from av.subtitles.subtitle import AssSubtitle
from hypothesis import given
from hypothesis import strategies as st
from loguru import logger
from PIL import Image, ImageFont
from pydantic import ValidationError

from strawberry_remote.core.media.subtitles import (
    Cue,
    CueIndex,
    PillowRenderer,
    RenderedSubtitle,
    Run,
    SubtitleTrack,
    choose,
    composite,
    composite_in_place,
    constants,
    language_of,
    match_sidecars,
    parse,
    render,
    track_label,
)
from strawberry_remote.core.media.subtitles.cues import (
    decode_text,
    dialogue_cue,
    packet_cues,
    text_demuxer,
)
from strawberry_remote.core.media.subtitles.render import (
    default_font_path,
    load_font,
    outlined_subtitle,
    wrap_lines,
)

FIXTURES = Path(__file__).parent / "fixtures" / "subtitles"


@pytest.mark.parametrize(
    ("name", "expected"),
    [
        ("Movie.en.srt", "en"),
        ("Movie.ace.srt", None),
        ("Movie.en.ts", "en"),
        ("en (forced)", "en"),
        ("No Country for Old Men", None),
        ("Movie.pt-BR_forced.srt", "pt-br"),
        ("Movie.en_US.vtt", "en-us"),
        ("Movie.eng.HI.srt", "en"),
        ("Movie_eng", "en"),
        ("Movie-pt-BR.ass", "pt-br"),
        ("Movie [English].ssa", "en"),
        ("Spanish", "es"),
        ("Subs/2_English.srt", "en"),
        ("fr", "fr"),
        ("ger", "de"),
        ("fil", "fil"),
        ("deu", "de"),
        ("Japanese", "ja"),
        ("the", None),
        ("and", None),
        ("The Cat and Dog.srt", None),
        ("Movie.A.forced.srt", None),
        ("unknown", None),
        ("xyz", None),
        ("Film.SDH.vtt", None),
        ("Film.1080p.srt", None),
        ("Show.S01E01.1080p.WEB.srt", None),
        ("E01.srt", None),
        ("E01.forced.srt", None),
        ("Show.S01E02.en.srt", "en"),
    ],
)
def test_languages(name: str, expected: str | None):
    assert language_of(name) == expected


def test_labels():
    assert track_label("en-us", "video.srt") == "English (US)"
    assert track_label("eng", "a.srt") == "English"
    assert track_label("en", "a.srt", forced=True) == "English (forced)"
    assert track_label(None, "Subs/a.srt") == "a.srt"


def test_sidecars():
    target = "dir/Movie A.mp4"
    direct = ["dir/Movie A.en.srt", "dir/Movie A.forced.srt", "dir/Movie A.ASS"]
    extra = ["dir/Movie B.ssa", "dir/Subs/2_English.srt", "dir/Subtitles/foo.vtt"]
    files = [
        target,
        *direct,
        *extra,
        "dir/Subs/deeper/bar.vtt",
        "dir/Other/movie.vtt",
        "outside/Subs/movie.vtt",
        "dir/Movie A.sup",
        "dir/Movie A.sub",
        "Movie A.srt",
    ]
    assert match_sidecars(target, files) == direct + extra
    assert match_sidecars(target, [*files, "dir/Movie B.mkv"]) == direct
    assert match_sidecars(Path(target), map(Path, files)) == list(
        map(Path, direct + extra)
    )


def test_choose():
    def track(name: str, lang: str, forced: bool = False, default: bool = False):
        return SubtitleTrack(
            id=name,
            label=name,
            language=lang,
            source="embedded",
            format="ass",
            location=f"stream:{name}",
            forced=forced,
            default=default,
        )

    forced = track("1", "eng", True, True)
    full = track("2", "en-US")
    default = track("3", "EN", default=True)
    pt = track("4", "pt-BR")
    tracks = [forced, full, default, pt]
    assert pt.language == "pt-br"
    assert choose(tracks, ("pt", "en")) is pt
    assert choose(tracks, ("de", "eng")) is default
    assert choose(tracks[:2]) is full
    assert choose([full, track("5", "eng")]) is full
    assert choose(tracks, mode="off") is None
    assert choose([track("off", "en")], mode="off") is None
    assert choose([track("6", "zxx")], ("zxx",)) is None
    assert choose(tracks, mode="1") is forced
    assert choose(tracks, mode="missing") is None
    assert choose(tracks, ("fr",)) is None
    assert choose(tracks, ("zxx", "en")) is default


@pytest.mark.parametrize("fmt", ["srt", "vtt", "ass"])
def test_formats(fmt: str):
    data = (FIXTURES / f"example.{fmt}").read_bytes()
    cues = parse(data, fmt)
    assert parse(data) == cues
    if fmt == "ass":
        assert cues == [
            Cue(2.1, 4, "Top\nline!", (Run(0, 3, italic=True), Run(4, 8, bold=True)), 8)
        ]
        return
    assert cues[0] == Cue(
        1, 3, "Hello\nworld", (Run(0, 5, italic=True), Run(6, 11, bold=True))
    )
    if fmt == "srt":
        assert cues[1:] == [Cue(2.5, 4, "Next")]
        assert CueIndex(cues).active_at(2.5) == cues


@pytest.mark.parametrize(
    "encoding", ["utf-8-sig", "utf-16", "utf-16le", "utf-16be", "cp1252"]
)
def test_encoding(encoding: str):
    text = "Café déjà vu"
    assert parse(
        f"1\n00:00:01,000 --> 00:00:02,000\n{text}".encode(encoding), "srt"
    ) == [Cue(1, 2, text)]


def test_garbage(caplog: pytest.LogCaptureFixture):
    sink = logger.add(caplog.handler, level="WARNING")
    try:
        assert parse(b"garbage\xfe\x00") == []
    finally:
        logger.remove(sink)
    assert "subtitle" in caplog.text
    assert parse(b"broken\n\n1\n00:00:01,000 --> 00:00:02,000\nGood\n", "srt") == [
        Cue(1, 2, "Good")
    ]


@given(
    st.lists(st.tuples(st.integers(-50, 50), st.integers(1, 50)), max_size=80),
    st.floats(-100, 100),
)
def test_index(intervals: list[tuple[int, int]], query: float):
    cues = [
        Cue(start, start + length, str(i))
        for i, (start, length) in enumerate(intervals)
    ]
    index = CueIndex(cues)
    ordered = sorted(cues, key=lambda cue: cue.start)
    for t in [query, *(c.start for c in cues), *(c.end for c in cues)]:
        assert index.active_at(t) == [c for c in ordered if c.start <= t < c.end]


def test_render():
    renderer = PillowRenderer(cache_size=2)

    def draw(*cues: Cue):
        sub = renderer.render(cues, 1280, 720)
        assert sub and len(sub.rgba) == sub.width * sub.height * 4
        assert 0 <= sub.x <= 1280 - sub.width and 0 <= sub.y <= 720 - sub.height
        return sub

    assert renderer.render([], 1280, 720) is None
    cue = Cue(1, 2, "Hello")
    one = draw(cue)
    assert abs(one.x + one.width / 2 - 640) <= 1 and one.y > 600
    assert draw(Cue(2, 5, "Hello")) is one
    assert renderer.cache_info().hits == 1
    assert draw(Cue(0, 1, "\nHello\n")) == one
    assert outlined_subtitle(Image.new("L", (10, 10)), 1) is None
    assert draw(cue, cue).height > one.height
    assert draw(Cue(1, 2, "Hello", alignment=8)).y < 72
    assert draw(Cue(1, 2, "wrap me " * 30)).height > one.height
    assert draw(Cue(1, 2, "Hello", (Run(0, 5, bold=True),))).rgba != one.rgba
    assert draw(Cue(1, 2, "Hello", (Run(0, 5, italic=True),))).rgba != one.rgba
    assert renderer.cache_info().currsize == 2


@pytest.mark.parametrize("fmt", ["yuv420p", "rgb24"])
def test_composite(fmt: str):
    frame = av.VideoFrame(66, 40, fmt)
    frame.pts = 900
    frame.time_base = Fraction(1, 90000)
    for p in frame.planes:
        p.update(bytes([40]) * p.buffer_size)
    before = [bytes(p) for p in frame.planes]
    assert composite(frame, None) is frame
    assert before == [bytes(p) for p in frame.planes]
    pixels = np.zeros((4, 4, 4), np.uint8)
    pixels[1, 1] = [255, 255, 255, 255]
    pixels[2, 2] = [255, 255, 255, 128]
    sub = RenderedSubtitle(pixels.tobytes(), 3, 5, 4, 4)
    result = composite(frame, sub)
    assert result is not frame
    assert before == [bytes(p) for p in frame.planes]
    assert composite_in_place(frame, None) is frame
    assert composite_in_place(frame, sub) is frame
    assert [bytes(p) for p in result.planes] == [bytes(p) for p in frame.planes]
    assert (result.pts, result.time_base, result.format.name) == (
        900,
        Fraction(1, 90000),
        fmt,
    )
    for i, p in enumerate(result.planes):
        rows = np.frombuffer(p, np.uint8).reshape(p.height, p.line_size)
        expected = np.full_like(rows, 40)
        if fmt == "rgb24":
            expected[6, 12:15] = 255
            expected[7, 15:18] = 148
        elif i == 0:
            expected[6, 4] = 235
            expected[7, 5] = 138
        else:
            expected[3, 2] = 73
        np.testing.assert_array_equal(rows, expected)


@pytest.mark.parametrize(
    ("fmt", "matrix", "red"),
    [
        ("yuv420p", 5, (81, 90, 240)),
        ("yuv420p", 1, (63, 102, 240)),
        ("yuvj420p", 5, (76, 85, 255)),
    ],
)
def test_color_conversion(fmt: str, matrix: int, red: tuple[int, int, int]):
    frame = av.VideoFrame(16, 16, fmt)
    frame.colorspace = matrix
    overlay = RenderedSubtitle(bytes([255, 0, 0, 255]) * 4, 0, 0, 2, 2)
    result = composite(frame, overlay)
    assert tuple(bytes(p)[0] for p in result.planes) == red


def test_styles_and_drawings():
    assert dialogue_cue(0, 1, r"{\b1}{\i1}X") == Cue(
        0, 1, "X", (Run(0, 1, True, True),)
    )
    text = r"{\an9\b1}A{\i1}B{\p1}m 1 2{\rDefault}C\hD\nE{\b0}F"
    assert dialogue_cue(0, 1, text) == Cue(
        0, 1, "ABC\xa0D\nEF", (Run(0, 1, True), Run(1, 2, True, True)), 9
    )
    assert dialogue_cue(0, 1, r"{\an0\b700}A{\b000}B{\p1}C{\p0}D") == Cue(
        0, 1, "ABD", (Run(0, 1, True),)
    )


def test_frozen_models():
    for model in (Cue(0, 1, "a"), Run(0, 1), RenderedSubtitle(bytes(4), 0, 0, 1, 1)):
        with pytest.raises(ValidationError):
            setattr(model, next(iter(type(model).model_fields)), None)
        assert model == type(model).model_validate(model.model_dump())


def test_demuxer_allowlist():
    assert text_demuxer("WEBVTT", "ssa") == "webvtt"
    assert text_demuxer("", "vtt") == "webvtt"
    assert text_demuxer("", "ssa") == "ass"
    assert text_demuxer("[Events]", "") == "ass"
    assert text_demuxer("[Script Info]", "") == "ass"
    assert text_demuxer("", "microdvd") == "microdvd"
    assert text_demuxer("#EXTM3U", "hls") == "srt"


@pytest.mark.parametrize(
    "pts,duration,base",
    [(None, 1, 1), (1, 0, 1), (1, None, 1), (1, 1, None), (1, -1, 1)],
)
def test_invalid_packet_times(pts: int | None, duration: int | None, base: int | None):
    decode = Mock()
    packet = Mock(decode=decode, pts=pts, duration=duration, time_base=base)
    assert packet_cues(packet) == []
    decode.assert_not_called()


def test_partial_decode(monkeypatch: pytest.MonkeyPatch):
    packet = Mock(
        pts=0,
        duration=2,
        time_base=Fraction(1, 2),
        decode=Mock(side_effect=InvalidDataError(1, "corrupt")),
    )
    sub = Mock(spec=AssSubtitle, dialogue=b"OK")
    blank = Mock(spec=AssSubtitle, dialogue=b"  ")
    good = Mock(
        pts=0,
        duration=2,
        time_base=Fraction(1, 2),
        decode=Mock(return_value=[object(), blank, sub]),
    )
    late = Mock(
        pts=4, duration=2, time_base=Fraction(1, 2), decode=Mock(return_value=[sub])
    )

    def packets(_stream: object):
        yield late
        yield packet
        yield good
        raise OSError("truncated")

    container = Mock(demux=packets, streams=Mock(subtitles=[object()]))
    opening = Mock(return_value=nullcontext(container))
    monkeypatch.setattr(av, "open", opening)
    assert parse(b"data", ".SSA") == [Cue(0, 1, "OK"), Cue(2, 3, "OK")]
    assert opening.call_args.kwargs["format"] == "ass"


def test_unicode_detection(monkeypatch: pytest.MonkeyPatch):
    detect = Mock(return_value={"encoding": "utf-16-le"})
    monkeypatch.setattr(chardet, "detect", detect)
    assert decode_text("A".encode("utf-16")) == "A"
    assert decode_text("A".encode("utf-8-sig")) == "A"
    detect.assert_not_called()
    assert decode_text(b"A\x00") == "A"
    detect.assert_called_once_with(b"A\x00")


def test_unknown_encoding(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(chardet, "detect", Mock(return_value={"encoding": None}))
    assert decode_text(b"\x80") == "€"


def test_wrapping():
    font = ImageFont.load_default(24)
    assert isinstance(font, ImageFont.FreeTypeFont)
    width = font.getlength("WW")

    def chunks(text: str):
        return [
            [part for part, *_ in line] for line in wrap_lines(text, (), font, width)
        ]

    assert chunks("W W") == [["W", " "], ["W"]]
    assert chunks("W\nW") == [["W"], ["W"]]
    assert chunks("  WW\nWW") == [["WW"], ["WW"]]
    assert chunks("WW WW") == [["WW"], ["WW"]]
    assert chunks("WWWWW") == [["W", "W"], ["W", "W"], ["W"]]
    parts = wrap_lines("test", (Run(1, 3, italic=True),), font, 500)
    assert [(text, italic) for text, _, italic, _ in parts[0]] == [
        ("t", False),
        ("es", True),
        ("t", False),
    ]


def test_italic_does_not_shear_preceding_text():
    renderer = PillowRenderer()
    text = "H     H"
    plain = renderer.render([Cue(0, 1, text, alignment=7)], 1280, 720)
    mixed = renderer.render([Cue(0, 1, text, (Run(6, 7, italic=True),), 7)], 1280, 720)
    assert plain and mixed

    def first_glyph(sub: RenderedSubtitle):
        image = Image.frombytes("RGBA", (sub.width, sub.height), sub.rgba)
        return image.crop((0, 0, plain.width // 2, plain.height)).tobytes()

    assert first_glyph(plain) == first_glyph(mixed)
    assert plain.rgba != mixed.rgba


def test_the_packaged_font_is_the_default_and_covers_latin_greek_and_cyrillic():
    default_font_path.cache_clear()
    path = default_font_path()
    assert path is not None and "NotoSans" in path
    face = ImageFont.truetype(path, 40)
    for text in ("Hello", "Привет", "Ωmega", "é"):
        assert all(face.getmask(ch).getbbox() for ch in text), text


def test_without_the_packaged_font_the_system_one_is_tried_then_pillows(
    monkeypatch: pytest.MonkeyPatch,
):
    with monkeypatch.context() as patch:
        patch.setattr(constants, "PACKAGED_FONT_PACKAGE", "no_such_font_package")
        patch.setattr(constants, "DEFAULT_FONT", "missing-test-face.ttf")
        default_font_path.cache_clear()
        try:
            assert default_font_path() is None
            patch.setattr(ImageFont, "load_default", Mock(return_value=object()))
            with pytest.raises(RuntimeError, match="FreeType"):
                _ = load_font(None, 24)
        finally:
            default_font_path.cache_clear()


def test_without_the_packaged_font_the_system_font_is_used(
    monkeypatch: pytest.MonkeyPatch,
):
    with monkeypatch.context() as patch:
        patch.setattr(constants, "PACKAGED_FONT_PACKAGE", "no_such_font_package")
        default_font_path.cache_clear()
        try:
            path = default_font_path()
            assert path is None or "DejaVu" in path
        finally:
            default_font_path.cache_clear()


def test_font_and_layout(monkeypatch: pytest.MonkeyPatch):
    renderer = PillowRenderer()
    assert renderer.render([Cue(0, 1, " ")], 320, 180) is None
    assert renderer.render([Cue(0, 1, "x")], 0, 180) is None
    assert renderer.render([Cue(0, 1, "x")], 320, 0) is None
    assert renderer.cache_info().misses == 0
    with pytest.raises(OSError):
        _ = PillowRenderer("missing-face.ttf").render([Cue(0, 1, "Test")], 320, 180)
    if default_font_path():
        for pair in ("ЯЖ", "ΔΩ", "éñ"):
            first, second = [renderer.render([Cue(0, 1, ch)], 640, 360) for ch in pair]
            assert first and second and first.rgba != second.rgba
    monkeypatch.setattr(render, "default_font_path", lambda: None)
    left = renderer.render([Cue(0, 1, "Hi", alignment=4)], 640, 360)
    right = renderer.render([Cue(0, 1, "Hi", alignment=6)], 640, 360)
    assert left and right and left.x < 60 and right.x > 500
    assert left.y == right.y and abs(left.y + left.height / 2 - 180) <= 1


@pytest.mark.parametrize("burn", [composite, composite_in_place])
def test_bounds(
    burn: Callable[[av.VideoFrame, RenderedSubtitle | None], av.VideoFrame],
):
    frame = av.VideoFrame(8, 8, "rgb24")
    for x, y in [(-1, 0), (0, -1), (7, 0), (0, 7)]:
        with pytest.raises(ValueError, match="outside"):
            _ = burn(frame, RenderedSubtitle(bytes(16), x, y, 2, 2))
    tile = RenderedSubtitle(bytes([255]) * 16, 6, 6, 2, 2)
    assert burn(frame, tile)
    with pytest.raises(ValueError, match="Unsupported"):
        _ = burn(av.VideoFrame(8, 8, "gray"), tile)


def test_packed_decoder_rows():
    pixels = np.full((10, 17, 3), 10, np.uint8)
    source = av.VideoFrame.from_numpy_buffer(pixels, format="rgb24")
    out = composite(source, RenderedSubtitle(bytes([255]) * 4, 16, 9, 1, 1))
    plane = out.planes[0]
    rows = np.frombuffer(plane, np.uint8).reshape(10, plane.line_size)
    np.testing.assert_array_equal(rows[:, 51:], 0)
    expected = pixels.copy()
    expected[-1, -1] = 255
    np.testing.assert_array_equal(out.to_ndarray(), expected)
    np.testing.assert_array_equal(pixels, 10)
    pixels.fill(50)
    np.testing.assert_array_equal(out.to_ndarray(), expected)


def test_frame_properties():
    source = av.VideoFrame(16, 16, "yuv420p")
    source.dts = 2
    source.duration = 8
    source.colorspace = 1
    source.color_range = 2
    source.color_trc = 1
    source.color_primaries = 1
    source.chroma_location = 1
    source.pict_type = 1
    out = composite(source, RenderedSubtitle(bytes([255, 0, 0, 255]) * 4, 0, 0, 2, 2))
    assert tuple(bytes(p)[0] for p in out.planes) == (54, 99, 255)
    assert (out.dts, out.duration, out.time_base) == (2, 8, None)
    assert (
        out.colorspace,
        out.color_range,
        out.color_trc,
        out.color_primaries,
        out.chroma_location,
        out.pict_type,
    ) == (1, 2, 1, 1, 1, 1)
    for original, copy in zip(source.planes, out.planes, strict=True):
        assert original.buffer_ptr != copy.buffer_ptr


def benchmark():
    """Median warm-cache composite time including the safe frame copy, excluding encode."""
    for w, h in [(1280, 720), (1920, 1080)]:
        frame = av.VideoFrame(w, h, "yuv420p")
        cue = Cue(
            0,
            3,
            "The road winds through the mountains.\nWe should reach the lake by sunset.",
        )
        overlay = PillowRenderer().render([cue], w, h)
        assert overlay
        for sub, n in [(None, 100000), (overlay, 1000)]:

            def burn(frame: av.VideoFrame = frame, sub: RenderedSubtitle | None = sub):
                return composite(frame, sub)

            _ = burn()
            samples = repeat(burn, number=n, repeat=5)
            print(
                f"{w}x{h} {'cue' if sub else 'none'} {sorted(samples)[2] * 1e6 / n:.3f} us"
            )


if __name__ == "__main__":
    benchmark()


def test_a_font_package_without_the_expected_file_is_not_trusted(
    monkeypatch: pytest.MonkeyPatch,
):
    with monkeypatch.context() as patch:
        patch.setattr(constants, "PACKAGED_FONT_FILE", "files/missing.ttf")
        default_font_path.cache_clear()
        try:
            path = default_font_path()
            assert path is None or "missing.ttf" not in path
        finally:
            default_font_path.cache_clear()
