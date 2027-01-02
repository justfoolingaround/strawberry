"""The screen viewers see between items: it must draw text, fade, and resize."""

import gc
import unicodedata
from dataclasses import replace

import pytest
import skia

from strawberry_remote.screens.slate_art import BACKGROUND, Message, SlateArt

WIDTH, HEIGHT = 640, 360

NEPALI = "आज भेनाले कण्डो नि चिक्यो"
NO_FONT = skia.FontMgr.RefDefault().matchFamilyStyleCharacter(
    "", skia.FontStyle(), [], ord("आ")
)


def pixels(art: SlateArt, at: float, width: int = WIDTH, height: int = HEIGHT):
    return art.draw(at, width, height).to_ndarray()


def ink(frame, rows: slice, cols: slice = slice(None)) -> int:
    """How many pixels in the area differ from the background."""
    area = frame[rows, cols, :3].astype(int)
    background = BACKGROUND
    differs = (abs(area - background) > 30).any(axis=2)
    return int(differs.sum())


def settled(art: SlateArt, message: Message) -> None:
    art.show(message)
    _ = art.draw(0.0, WIDTH, HEIGHT)


def test_a_frame_is_the_size_asked_for():
    frame = SlateArt().draw(0.0, WIDTH, HEIGHT)
    assert (frame.width, frame.height) == (WIDTH, HEIGHT)


def test_the_text_survives_the_font_data_being_collected():
    art = SlateArt()
    gc.collect()
    settled(art, Message(headline="Getting ready here"))
    gc.collect()
    frame = pixels(art, 1.0)
    headline = slice(100, 140)
    assert ink(frame, headline, slice(60, 400)) > 1500


def test_a_longer_line_draws_more_than_a_shorter_one():
    short, long = SlateArt(), SlateArt()
    settled(short, Message(headline="Hi"))
    settled(long, Message(headline="Hi there, this is longer"))
    rows = slice(100, 140)
    assert ink(pixels(long, 1.0), rows) > 2 * ink(pixels(short, 1.0), rows)


def test_a_title_too_long_to_fit_is_cut_not_overrun():
    art = SlateArt()
    settled(art, Message(kind="error", headline="x" * 400))
    frame = pixels(art, 1.0)
    margin = WIDTH - 45
    assert ink(frame, slice(100, 140), slice(margin, WIDTH)) == 0


def test_loading_moves_and_idle_does_not():
    moving, still = SlateArt(), SlateArt()
    settled(moving, Message(kind="loading", headline="Loading"))
    settled(still, Message(kind="idle"))
    assert (pixels(moving, 1.0) != pixels(moving, 1.3)).any()
    assert (pixels(still, 1.0) == pixels(still, 1.3)).all()


def test_a_new_message_fades_in_from_the_old_one():
    art = SlateArt()
    settled(art, Message(headline="First"))
    _ = pixels(art, 5.0)
    art.show(Message(headline="Second"))
    start = pixels(art, 6.0)
    middle = pixels(art, 6.0 + 0.2)
    end = pixels(art, 7.0)
    assert (start != end).any()
    assert (middle != start).any() and (middle != end).any()


@pytest.mark.parametrize("size", [(320, 180), (1920, 1080)])
def test_a_size_change_during_a_fade_is_fine(size: tuple[int, int]):
    art = SlateArt()
    settled(art, Message(headline="First"))
    art.show(Message(kind="loading", headline="Second"))
    _ = art.draw(1.0, WIDTH, HEIGHT)
    frame = art.draw(1.1, *size)
    assert (frame.width, frame.height) == size


BUFFERING = Message(
    kind="buffering",
    headline="Buffering",
    detail="2.4MiB/10MiB (for approx. 2 seconds)",
    facts=("A long film", "1920x1080 - H264 - 9.6 Mbps", "7:45 / 1:50:12"),
    progress=0.24,
)


def test_the_buffering_screen_shows_its_facts_and_numbers():
    art = SlateArt()
    settled(art, BUFFERING)
    frame = pixels(art, 1.0)
    assert ink(frame, slice(100, 150)) > 200, "the headline"
    assert ink(frame, slice(150, 200)) > 200, "the numbers"
    assert ink(frame, slice(205, 300)) > 400, "the facts under them"


def test_the_buffering_bar_fills_as_the_progress_grows():
    art = SlateArt()
    settled(art, BUFFERING)
    bar = slice(int(HEIGHT * 0.84), int(HEIGHT * 0.90))
    before = ink(pixels(art, 1.0), bar)
    art.update(replace(BUFFERING, progress=0.9))
    after = ink(pixels(art, 1.0), bar)
    assert after > before * 2


def test_updating_the_numbers_does_not_crossfade():
    art = SlateArt()
    settled(art, BUFFERING)
    _ = art.draw(1.0, WIDTH, HEIGHT)
    art.update(
        Message(
            kind="buffering",
            headline="Buffering",
            detail="3.0MiB/10MiB (for approx. 2 seconds)",
            facts=BUFFERING.facts,
            progress=0.3,
        )
    )
    assert art._previous is None


@pytest.mark.skipif(NO_FONT is None, reason="no installed font has Devanagari")
def test_a_script_the_bundled_font_lacks_is_drawn_with_a_font_that_has_it():
    real, missing = SlateArt(), SlateArt()
    settled(real, Message(headline=NEPALI))
    unknown = "".join(" " if c == " " else "\ue000" for c in NEPALI)
    settled(missing, Message(headline=unknown))
    rows = slice(100, 150)
    assert ink(pixels(real, 1.0), rows) > 0
    assert (pixels(real, 1.0)[rows] != pixels(missing, 1.0)[rows]).any(), (
        "letters, not the empty boxes drawn for characters no font has"
    )
    area = pixels(real, 1.0)[rows, :, :3].astype(int)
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
