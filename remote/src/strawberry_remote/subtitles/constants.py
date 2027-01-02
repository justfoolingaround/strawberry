"""Subtitle files and tracks: their names, and the languages in them."""

import locale
from typing import Final

from strawberry_cord import SubtitleFormat

TEXT = {".srt", ".ass", ".ssa", ".vtt"}
"""Supported standalone subtitle suffixes."""

MEDIA = set(
    """.mp4 .mkv .m4v .mov .avi .webm .ts .m2ts .mpg .mpeg .wmv .flv .ogv
    .mp3 .flac .m4a .ogg .opus .wav .aac .wma""".split()
)
"""Sibling media that make a directory ambiguous."""

LOCALES = {key.split("_")[0] for key in locale.locale_alias if "_" in key} | {
    name.partition("_")[0] for name in locale.windows_locale.values()
}
"""Known locale prefixes for filename inference."""

ISO_LONG = 3
"""Length of an ISO 639-2 language code."""

ISO_SHORT = 2
"""Length of an ISO 639-1 language code, and the shortest a tag in a name can be."""

SKIP_TAGS = {"the", "and", "und", "sdh", "cc"}
"""Words and accessibility tags that mimic languages."""

SUBDIRECTORIES = {"subs", "subtitles"}
"""Directories searched for a single title."""

PREFERRED = ("en",)
"""Default language preference."""

OTHER_SUFFIXES = {".sup", ".sub"}
"""Bitmap or ambiguous subtitle extensions."""

FORCED_TAG = "forced"
"""The word in a subtitle file's name that marks forced captions."""

STREAM = "stream:"
"""How an embedded track's location starts: `stream:<index>`."""

FORMATS: Final[dict[str, SubtitleFormat]] = {
    "ass": "ass",
    "ssa": "ass",
    "srt": "srt",
    "vtt": "vtt",
    "srv3": "srv3",
}
"""The formats the player reads, by suffix."""

AUTO: Final = "auto"
"""The mode in which the track is picked from the preferred languages."""

OFF: Final = "off"
"""The mode in which no subtitles are shown."""

FETCH_TIMEOUT_SECONDS: Final = 10.0
"""Seconds allowed to download one subtitle file."""

MAX_FILE_BYTES: Final = 15_000_000
"""Subtitle files larger than this are not read (the player takes 16 MiB)."""

READY_WAIT_SECONDS: Final = 2.0
"""How long an item waits for the chosen track before starting without it."""

MADE_BY: Final = {
    "people": "",
    "speech": " (automatic)",
    "translation": " (translated)",
}
"""What a label adds about who wrote the subtitles."""

MACROLANGUAGE: Final = " (macrolanguage)"
"""What ISO 639-3 adds to the names of languages with close relatives, as Nepali."""
