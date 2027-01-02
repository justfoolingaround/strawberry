"""The screen viewers see between items: it must draw text, and at any size."""

import gc
import io
import unicodedata
from dataclasses import replace

import numpy as np
import pytest
import skia
from PIL import Image

from strawberry_remote.screens.slate_art import BACKGROUND, Message, SlateArt

WIDTH, HEIGHT = 640, 360

NEPALI = "आज भेनाले कण्डो नि चिक्यो"
NO_FONT = skia.FontMgr.RefDefault().matchFamilyStyleCharacter(
    "", skia.FontStyle(), [], ord("आ")
)


def pixels(art: SlateArt, width: int = WIDTH, height: int = HEIGHT):
    return np.asarray(Image.open(io.BytesIO(art.png(width, height))))


def ink(frame, rows: slice, cols: slice = slice(None)) -> int:
    """How many pixels in the area differ from the background."""
    area = frame[rows, cols, :3].astype(int)
    differs = (abs(area - BACKGROUND) > 30).any(axis=2)
    return int(differs.sum())


def showing(message: Message) -> SlateArt:
    art = SlateArt()
    art.show(message)
    return art


@pytest.mark.parametrize("size", [(320, 180), (1920, 1080)])
def test_a_picture_is_the_size_asked_for(size: tuple[int, int]):
    art = showing(Message(kind="loading", headline="Loading"))
    _ = art.png(WIDTH, HEIGHT)
    assert Image.open(io.BytesIO(art.png(*size))).size == size


def test_the_same_screen_is_the_same_bytes_so_it_is_sent_once():
    art = showing(BUFFERING)
    first = art.png(WIDTH, HEIGHT)
    art.show(replace(BUFFERING))
    assert art.png(WIDTH, HEIGHT) == first
    art.show(replace(BUFFERING, detail="3.0MiB/10MiB (for approx. 2 seconds)"))
    assert art.png(WIDTH, HEIGHT) != first


def test_the_text_survives_the_font_data_being_collected():
    art = SlateArt()
    gc.collect()
    art.show(Message(headline="Getting ready here"))
    gc.collect()
    frame = pixels(art)
    headline = slice(100, 140)
    assert ink(frame, headline, slice(60, 400)) > 1500


def test_a_longer_line_draws_more_than_a_shorter_one():
    short = showing(Message(headline="Hi"))
    long = showing(Message(headline="Hi there, this is longer"))
    rows = slice(100, 140)
    assert ink(pixels(long), rows) > 2 * ink(pixels(short), rows)


def test_a_title_too_long_to_fit_is_cut_not_overrun():
    art = showing(Message(kind="error", headline="x" * 400))
    frame = pixels(art)
    margin = WIDTH - 45
    assert ink(frame, slice(100, 140), slice(margin, WIDTH)) == 0


BUFFERING = Message(
    kind="buffering",
    headline="Buffering",
    detail="2.4MiB/10MiB (for approx. 2 seconds)",
    facts=("A long film", "1920x1080 - H264 - 9.6 Mbps", "7:45 / 1:50:12"),
    progress=0.24,
)


def test_the_buffering_screen_shows_its_facts_and_numbers():
    art = showing(BUFFERING)
    frame = pixels(art)
    assert ink(frame, slice(100, 150)) > 200, "the headline"
    assert ink(frame, slice(150, 200)) > 200, "the numbers"
    assert ink(frame, slice(205, 300)) > 400, "the facts under them"


def test_the_buffering_bar_fills_as_the_progress_grows():
    art = showing(BUFFERING)
    bar = slice(int(HEIGHT * 0.84), int(HEIGHT * 0.90))
    before = ink(pixels(art), bar)
    art.show(replace(BUFFERING, progress=0.9))
    after = ink(pixels(art), bar)
    assert after > before * 2


@pytest.mark.skipif(NO_FONT is None, reason="no installed font has Devanagari")
def test_a_script_the_bundled_font_lacks_is_drawn_with_a_font_that_has_it():
    real = showing(Message(headline=NEPALI))
    unknown = "".join(" " if c == " " else "\ue000" for c in NEPALI)
    missing = showing(Message(headline=unknown))
    rows = slice(100, 150)
    assert ink(pixels(real), rows) > 0
    assert (pixels(real)[rows] != pixels(missing)[rows]).any(), (
        "letters, not the empty boxes drawn for characters no font has"
    )
    area = pixels(real)[rows, :, :3].astype(int)
    columns = (abs(area - BACKGROUND) > 30).any(axis=2).any(axis=0).nonzero()[0]
    drawn = int(columns.max() - columns.min())
    measured = real._lettering.width(NEPALI, round(58 * HEIGHT / 720))
    assert abs(drawn - measured) < 0.1 * measured, "it is drawn as wide as it measures"


@pytest.mark.skipif(NO_FONT is None, reason="no installed font has Devanagari")
def test_a_cut_never_strands_a_mark_that_belongs_to_the_letter_before():
    cut = SlateArt()._lettering.fit(NEPALI * 6, 58, 300)
    assert cut.endswith("…")
    assert unicodedata.category(cut[-2]) not in {"Mn", "Mc", "Me", "Cf"}
    assert SlateArt()._lettering.width(cut, 58) <= 300
