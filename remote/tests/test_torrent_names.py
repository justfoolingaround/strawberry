"""Release names become titles a person can read."""

import pytest

from strawberry_remote.ext.webtorrent.names import readable


@pytest.mark.parametrize(
    ("path", "shown"),
    [
        (
            "Show/The.Apothecary.Diaries.S02E01.MULTi.1080p.BluRay.x265-KAF.mkv",
            "The Apothecary Diaries · S2 E1",
        ),
        ("Breaking.Bad.S05E14.720p.HDTV.x264-IMMERSE.mkv", "Breaking Bad · S5 E14"),
        (
            "[SubsPlease] Kusuriya no Hitorigoto - 25 (1080p) [ABCD1234].mkv",
            "Kusuriya no Hitorigoto · E25",
        ),
        ("Heat.1995.1080p.BluRay.x264.mkv", "Heat (1995)"),
        (
            "Dune.Part.Two.2024.2160p.WEB-DL.DDP5.1.Atmos.HDR.x265-GRP.mkv",
            "Dune Part Two (2024)",
        ),
        ("Holiday video.mp4", "Holiday video"),
    ],
)
def test_a_release_name_is_said_the_way_a_person_would(path, shown):
    assert readable(path) == shown


@pytest.mark.parametrize("path", ["1080p.mkv", "x265.mkv", "12345.mkv"])
def test_a_name_with_no_title_in_it_stays_as_it_is(path):
    assert readable(path) == path.removesuffix(".mkv")


def test_an_episode_range_is_not_made_into_a_number():
    assert " · " not in readable("Show - 01-02 [1080p].mkv")
