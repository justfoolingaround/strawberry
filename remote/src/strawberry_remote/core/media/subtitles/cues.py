"""Decode standalone text subtitles and index half-open cue intervals."""

from __future__ import annotations

import re
from bisect import bisect_right
from collections.abc import Iterable
from io import BytesIO
from time import perf_counter
from typing import Annotated, Protocol, final

import av
import chardet
from av.error import FFmpegError
from av.subtitles.stream import SubtitleStream
from av.subtitles.subtitle import AssSubtitle
from pydantic import BaseModel

import strawberry_remote.core.media.subtitles.constants as c
from strawberry_remote.common.logs import get_logger
from strawberry_remote.common.models import Frozen

logger = get_logger("media.subtitles")


class Run(Frozen):
    """Style on a half-open range of character offsets in Cue.text."""

    start: Annotated[int, "character offset"]
    end: Annotated[int, "exclusive character offset"]
    bold: bool = False
    italic: bool = False

    def __init__(
        self, start: int, end: int, bold: bool = False, italic: bool = False
    ) -> None:
        BaseModel.__init__(self, start=start, end=end, bold=bold, italic=italic)


class Cue(Frozen):
    """One timed caption in seconds with optional ASS keypad alignment."""

    start: Annotated[float, "seconds"]
    end: Annotated[float, "seconds"]
    text: str
    runs: tuple[Run, ...] = ()
    alignment: int | None = None

    def __init__(
        self,
        start: float,
        end: float,
        text: str,
        runs: tuple[Run, ...] = (),
        alignment: int | None = None,
    ) -> None:
        BaseModel.__init__(
            self, start=start, end=end, text=text, runs=runs, alignment=alignment
        )


@final
class _Overrides:
    bold: bool = False
    italic: bool = False
    drawing: bool = False
    alignment: int | None = None

    def apply(self, block: str) -> None:
        """Apply ASS overrides in order, keeping alignment across style resets."""
        for tag in block[1:-1].split("\\"):
            if tag.startswith("r"):
                self.bold = self.italic = self.drawing = False
                continue
            if re.fullmatch(r"an[1-9]", tag):
                self.alignment = int(tag[-1])
                continue
            if re.fullmatch(r"[ibp]\d+", tag):
                self._toggle(tag[0], bool(tag[1:].strip("0")))

    def _toggle(self, key: str, enabled: bool) -> None:
        match key:
            case "b":
                self.bold = enabled
            case "i":
                self.italic = enabled
            case _:
                self.drawing = enabled


def dialogue_cue(start: float, end: float, dialogue: str) -> Cue:
    """Interpret ASS overrides and remove vector drawings."""
    style = _Overrides()
    runs: list[Run] = []
    parts: list[str] = []
    offset = 0
    for part in re.split(r"(\{[^{}]*\})", dialogue):
        if part.startswith("{") and part.endswith("}"):
            style.apply(part)
            continue
        if style.drawing or not part:
            continue
        part = part.replace(r"\h", "\u00a0").replace(r"\n", "\n")
        if style.bold or style.italic:
            runs.append(Run(offset, offset + len(part), style.bold, style.italic))
        parts.append(part)
        offset += len(part)
    return Cue(start, end, "".join(parts), tuple(runs), style.alignment)


def decode_text(data: bytes) -> str:
    """Decode a standalone subtitle file with a legacy encoding fallback."""
    if data.startswith((b"\xff\xfe", b"\xfe\xff")):
        return data.decode("utf-16", errors="replace")
    # BOM-less UTF-16 with ASCII dialogue can also decode as NUL-filled UTF-8.
    if b"\x00" not in data:
        try:
            return data.decode("utf-8-sig")
        except UnicodeDecodeError as error:
            logger.debug(
                "Detecting legacy subtitle encoding after UTF-8 failed at byte {}",
                error.start,
            )
    encoding = chardet.detect(data)["encoding"] or c.FALLBACK_ENCODING
    return data.decode(encoding, errors="replace")


def text_demuxer(text: str, hint: str) -> str:
    """Choose a text-only demuxer from the header and normalized hint."""
    # Autoprobing a playlist could open external resources.
    if text.lstrip().startswith("WEBVTT") or hint in c.VTT_HINTS:
        return "webvtt"
    if hint in c.ASS_HINTS or "[Events]" in text or "[Script Info]" in text:
        return "ass"
    return hint if hint in c.OTHER_DEMUXERS else "srt"


def packet_cues(packet: av.Packet[SubtitleStream]) -> list[Cue]:
    """Extract nonblank text cues with positive duration from one packet."""
    if packet.pts is None or not packet.duration or not packet.time_base:
        return []
    start = float(packet.pts * packet.time_base)
    end = float((packet.pts + packet.duration) * packet.time_base)
    if end <= start:
        return []
    try:
        subtitles = packet.decode()
    except FFmpegError as error:
        logger.warning(
            "Skipping subtitle packet at {}s ({})", start, type(error).__name__
        )
        return []
    cues: list[Cue] = []
    for sub in subtitles:
        if isinstance(sub, AssSubtitle):
            cue = dialogue_cue(start, end, sub.dialogue.decode(errors="replace"))
            if cue.text.strip():
                cues.append(cue)
    return cues


def parse(data: bytes, format_hint: str | None = None) -> list[Cue]:
    """Decode in memory, retaining readable packets if later ones are corrupt."""
    began = perf_counter()
    cues: list[Cue] = []
    fmt = "unknown"
    try:
        text = decode_text(data)
        fmt = text_demuxer(text, (format_hint or "").lower().lstrip("."))
        with av.open(BytesIO(text.encode()), mode="r", format=fmt) as container:
            for packet in container.demux(container.streams.subtitles[0]):
                cues.extend(packet_cues(packet))
    except Exception as error:
        logger.warning(
            "Stopped decoding {} subtitles after {} cues ({})",
            fmt,
            len(cues),
            type(error).__name__,
        )
    if not cues:
        logger.warning("No readable subtitle cues in {} bytes ({})", len(data), fmt)
    logger.debug(
        "Decoded {} subtitle bytes ({}) into {} cues in {:.4f}s",
        len(data),
        fmt,
        len(cues),
        perf_counter() - began,
    )
    return sorted(cues, key=lambda cue: cue.start)


class CueSource(Protocol):
    """Anything that can say which cues show at a moment."""

    def active_at(self, t: Annotated[float, "seconds"]) -> list[Cue]: ...


@final
class CueIndex:
    """Sparse range maxima give O(log n + output) queries even with long overlaps."""

    def __init__(self, cues: Iterable[Cue]):
        self._cues = sorted(cues, key=lambda c: c.start)
        self._starts = [c.start for c in self._cues]
        level = [(c.end, i) for i, c in enumerate(self._cues)]
        step = 1
        self._levels = [(step, level)]
        while step * 2 <= len(self._cues):
            level = [max(level[i], level[i + step]) for i in range(len(level) - step)]
            step *= 2
            self._levels.append((step, level))

    def active_at(self, t: Annotated[float, "seconds"]) -> list[Cue]:
        """Return cues in start order, including starts and excluding ends."""
        active: list[Cue] = []
        pending: list[tuple[int, int] | Cue] = [(0, bisect_right(self._starts, t))]
        while pending:
            item = pending.pop()
            if isinstance(item, Cue):
                active.append(item)
                continue
            lo, hi = item
            if lo == hi:
                continue
            power = (hi - lo).bit_length() - 1
            window, level = self._levels[power]
            end, index = max(level[lo], level[hi - window])
            if end > t:
                pending.extend(((index + 1, hi), self._cues[index], (lo, index)))
        return active
