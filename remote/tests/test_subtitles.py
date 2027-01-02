"""Subtitle tracks: the languages in their names, which files go with a video, and
which track is chosen."""

from pathlib import Path

import pytest
from av.stream import Disposition

from strawberry_remote.media import SubtitleFile
from strawberry_remote.subtitles.discovery import beside, from_extension, inside
from strawberry_remote.subtitles.tracks import (
    SubtitleTrack,
    choose,
    language_of,
    match_sidecars,
    track_label,
)

from .support.subtitled import make_subtitled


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


def test_a_language_is_called_what_people_call_it():
    assert track_label("ne", "x.srt") == "Nepali"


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


def test_files_beside_a_video_are_found_by_its_name(tmp_path):
    film = tmp_path / "film.mp4"
    film.write_bytes(b"")
    (tmp_path / "film.en.srt").write_text("")
    (tmp_path / "notes.txt").write_text("")
    (tmp_path / "Subs").mkdir()
    (tmp_path / "Subs" / "film.ru.forced.ass").write_text("")
    found = beside(film)
    assert {(t.language, t.format, t.forced) for t in found} == {
        ("en", "srt", False),
        ("ru", "ass", True),
    }
    assert all(t.source == "sidecar" and Path(t.location).is_file() for t in found)


def test_files_a_lookup_found_say_their_language_by_name_or_by_themselves():
    named, told = from_extension(
        [
            SubtitleFile(url="http://t/1", name="Film.eng.srt"),
            SubtitleFile(url="http://t/2", name="a.vtt", language="fr", forced=True),
        ]
    )
    assert (named.language, named.forced, named.location) == ("en", False, "http://t/1")
    assert (told.language, told.forced, told.format) == ("fr", True, "vtt")


def test_automatic_captions_are_offered_but_only_shown_when_asked_for():
    """Recognised speech always; translations only into languages asked for that
    nothing better is in."""
    files = [
        SubtitleFile(url=f"http://t/{made}-{language}", name=language, **said)
        for language, made in (
            ("de", "people"),
            ("en", "speech"),
            ("de", "translation"),
            ("fr", "translation"),
            ("pt-BR", "translation"),
            ("ja", "translation"),
        )
        for said in [{"language": language, "made": made, "format": "srv3"}]
    ]
    offered = from_extension(files, ["en", "de", "pt", "fr"])
    assert [(t.label, t.automatic) for t in offered] == [
        ("German", False),
        ("English (automatic)", True),
        ("French (translated)", True),
        ("Portuguese (BR) (translated)", True),
    ]
    assert {t.format for t in offered} == {"srv3"}
    picked = choose(offered, ["en", "de"])
    assert picked is not None and picked.label == "German"
    assert choose(offered, ["en"]) is None
    english = offered[1]
    assert choose(offered, ["de"], english.id) == english


async def test_the_streams_inside_a_file_are_offered_by_language_and_title(
    cord, tmp_path
):
    film = make_subtitled(
        tmp_path / "film.mkv",
        [
            ("eng", "", Disposition.default),
            ("fre", "Commentary", Disposition.forced),
        ],
    )
    first, second = inside((await cord.probe(str(film))).subtitles)
    assert (first.label, first.language, first.default) == ("English", "en", True)
    assert second.label == "French (forced) - Commentary"
    assert second.forced and not second.default
    assert first.location != second.location
