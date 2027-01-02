"""Track metadata and selection, independent of the media source."""

import re
from collections.abc import Iterable, Sequence
from pathlib import PurePath
from typing import Annotated, Literal, Protocol

import pycountry
from pydantic import Field, field_validator

import strawberry_remote.subtitles.constants as c
from strawberry_remote.common.models import Frozen


class _Languages(Protocol):
    def get(self, **fields: str) -> object: ...


class _Language(Frozen):
    alpha_2: str | None = None
    alpha_3: str
    name: str
    type: str


def _lookup(
    languages: _Languages = pycountry.languages, **fields: str
) -> _Language | None:
    entry = languages.get(**fields)
    return _Language.model_validate(entry, from_attributes=True) if entry else None


def _language(token: str, *, infer: bool = False) -> str | None:
    base, _, region = token.lower().replace("_", "-").partition("-")
    if infer and (base in c.SKIP_TAGS or len(base) < c.ISO_SHORT):
        return None
    if len(base) == c.ISO_SHORT:
        entry = _lookup(alpha_2=base)
    elif len(base) == c.ISO_LONG:
        entry = _lookup(alpha_3=base) or _lookup(bibliographic=base)
        # Thousands of ISO 639-3 identifiers collide with ordinary title words.
        if infer and entry and not entry.alpha_2 and base not in c.LOCALES:
            return None
    else:
        entry = _lookup(name=base)
    if not entry or entry.type == "S":
        return None
    code = entry.alpha_2 or entry.alpha_3
    return f"{code}-{region}" if region else code


def primary(language: str | None) -> str | None:
    """The language itself, without a region: "pt" of "pt-BR"."""
    code = _language(language) if language else None
    return code.partition("-")[0] if code else None


def language_of(name: str) -> str | None:
    """Infer ISO codes from delimited tags or language names from labels."""
    path = PurePath(name)
    title = (
        path.stem
        if path.suffix.lower() in c.TEXT | c.MEDIA | c.OTHER_SUFFIXES
        else path.name
    )
    # A short code must look like a tag, not a word in a title.
    tokens = re.finditer(r"[A-Za-z]{2,3}[-_][A-Za-z]{2}(?![^\W\d_])|[^\W\d_]+", title)
    fallback = None
    for match in reversed(list(tokens)):
        token = match[0]
        if len(token) <= c.ISO_LONG:
            before, after = title[: match.start()], title[match.end() :]
            if before.endswith(" ") or (
                after.startswith(" ") and not after.startswith(" (")
            ):
                continue
            # HI trailing a language often denotes hearing impaired.
            if token == "HI" and before:
                fallback = _language(token, infer=True)
                continue
        if code := _language(token, infer=True):
            return code
    return fallback


def is_forced(name: str) -> bool:
    """Whether a subtitle file's name has the word "forced" in it."""
    return c.FORCED_TAG in re.split(r"[._\-\s]+", PurePath(name).stem.lower())


def track_label(language: str | None, location: str, *, forced: bool = False) -> str:
    """Build a menu label from ISO metadata or the filename."""
    code = _language(language) if language else None
    if not code:
        return PurePath(location).name
    base, _, region = code.partition("-")
    entry = _lookup(alpha_2=base) if len(base) == 2 else _lookup(alpha_3=base)
    label = entry.name.removesuffix(c.MACROLANGUAGE) if entry else base
    if region:
        label += f" ({region.upper()})"
    return label + " (forced)" if forced else label


class SubtitleTrack(Frozen):
    """The source assigns a stable per-item ID (reserved modes are auto and off)."""

    id: str
    label: str
    language: str | None = None
    format: str
    forced: bool = False
    default: bool = False
    source: Literal["sidecar", "embedded", "extension"]
    location: str
    automatic: bool = False
    headers: Annotated[dict[str, str], "what it must be asked with"] = Field(
        default_factory=dict
    )

    @field_validator("language")
    @classmethod
    def _normalize(cls, value: str | None) -> str | None:
        return _language(value) if value else None


def match_sidecars[T: (str, PurePath)](
    media_path: str | PurePath, candidates: Iterable[T]
) -> list[T]:
    """Match text sidecars using the listing of sibling media and subtitle folders."""
    media = PurePath(media_path)
    files = [(item, PurePath(item)) for item in candidates]
    single = not any(
        p.parent == media.parent and p != media and p.suffix.lower() in c.MEDIA
        for _, p in files
    )
    matches: list[T] = []
    for item, p in files:
        if p.suffix.lower() not in c.TEXT:
            continue
        if p.parent == media.parent:
            if single or p.stem.casefold().startswith(media.stem.casefold()):
                matches.append(item)
        elif (
            single
            and p.parent.parent == media.parent
            and p.parent.name.lower() in c.SUBDIRECTORIES
        ):
            matches.append(item)
    return matches


def choose(
    tracks: Sequence[SubtitleTrack],
    preferred: Sequence[str] = c.PREFERRED,
    mode: Annotated[str, "auto, off or track ID"] = "auto",
) -> SubtitleTrack | None:
    """Select by primary language, preferring full, then default, then input order.
    Automatic ones have to be asked for."""
    if mode == "off":
        return None
    if mode != "auto":
        return next((t for t in tracks if t.id == mode), None)
    for pref in preferred:
        code = _language(pref)
        if not code:
            continue
        matches = (
            t
            for t in tracks
            if not t.automatic
            and t.language
            and t.language.partition("-")[0] == code.partition("-")[0]
        )
        if track := min(matches, key=lambda t: (t.forced, not t.default), default=None):
            return track
    return None
