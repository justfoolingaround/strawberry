"""Pillow rasterization of cached, straight-alpha subtitle rectangles."""

import re
from collections.abc import Sequence
from functools import lru_cache
from importlib import resources
from itertools import groupby
from pathlib import Path
from typing import Annotated, Protocol, final, override

from PIL import Image, ImageDraw, ImageFilter, ImageFont
from pydantic import BaseModel

import strawberry_remote.core.media.subtitles.constants as c
from strawberry_remote.common.logs import get_logger
from strawberry_remote.common.models import Frozen

from .cues import Cue, Run

logger = get_logger("media.subtitles")

type _Pixels = Annotated[int, "pixels"]


class RenderedSubtitle(Frozen):
    """Immutable tightly packed RGBA bytes, safe to share across cache hits."""

    rgba: bytes
    x: _Pixels
    y: _Pixels
    width: _Pixels
    height: _Pixels

    def __init__(self, rgba: bytes, x: int, y: int, width: int, height: int) -> None:
        BaseModel.__init__(self, rgba=rgba, x=x, y=y, width=width, height=height)

    @override
    def __hash__(self) -> int:
        return hash((self.rgba, self.x, self.y, self.width, self.height))


class SubtitleRenderer(Protocol):
    """Produce a frame-relative overlay for the current set of cues."""

    def render(
        self, cues: Sequence[Cue], width: _Pixels, height: _Pixels
    ) -> RenderedSubtitle | None:
        """Return None when nothing is visible."""
        ...


type _Caption = tuple[str, tuple[Run, ...], int]
type _Piece = tuple[str, bool, bool, float]


type _Style = tuple[bool, bool]


def _styles(text: str, runs: tuple[Run, ...]) -> list[_Style]:
    styles = [(False, False)] * len(text)
    for run in runs:
        styles[run.start : run.end] = [(run.bold, run.italic)] * (run.end - run.start)
    return styles


def _wrap_letters(
    part: str,
    style: _Style,
    font: ImageFont.FreeTypeFont,
    limit: Annotated[float, "pixels"],
    lines: list[list[_Piece]],
    used: float,
) -> float:
    for char in part:
        advance = font.getlength(char)
        if used and used + advance > limit:
            lines.append([])
            used = 0
        lines[-1].append((char, *style, advance))
        used += advance
    return used


def _append_token(
    token: re.Match[str],
    styles: list[_Style],
    font: ImageFont.FreeTypeFont,
    limit: Annotated[float, "pixels"],
    lines: list[list[_Piece]],
    used: float,
) -> float:
    pos = token.start()
    for style, group in groupby(styles[pos : token.end()]):
        end = pos + len(list(group))
        part = token.string[pos:end]
        length = font.getlength(part)
        if length > limit:
            used = _wrap_letters(part, style, font, limit, lines, used)
        else:
            lines[-1].append((part, *style, length))
            used += length
        pos = end
    return used


def wrap_lines(
    text: str,
    runs: tuple[Run, ...],
    font: ImageFont.FreeTypeFont,
    limit: Annotated[float, "pixels"],
) -> list[list[_Piece]]:
    """Wrap words into styled spans and split oversized spans by character."""
    lines: list[list[_Piece]] = [[]]
    used = 0.0
    styles = _styles(text, runs)
    for token in re.finditer(r"\n|[^\S\n]+|\S+", text):
        word = token[0]
        if word == "\n":
            lines.append([])
            used = 0
            continue
        if word.isspace() and used == 0:
            continue
        if used and used + font.getlength(word) > limit:
            lines.append([])
            used = 0
            if word.isspace():
                continue
        used = _append_token(token, styles, font, limit, lines, used)
    return lines


def _paint(line: list[_Piece], font: ImageFont.FreeTypeFont, size: int) -> Image.Image:
    ascent, descent = font.getmetrics()
    w = round(sum(piece[-1] for piece in line)) + size
    mask = Image.new("L", (w, ascent + descent + size))
    x = size / 2
    baseline = ascent + size // 2
    for part, bold, italic, advance in line:
        if not part.isspace():
            layer = Image.new("L", mask.size) if italic else mask
            ImageDraw.Draw(layer).text(
                (x, baseline),
                part,
                c.MAX_CHANNEL,
                font,
                anchor="ls",
                stroke_width=max(1, size // c.BOLD_DIVISOR) if bold else 0,
            )
            if italic:
                # Shear around the baseline so a single supplied face suffices.
                layer = layer.transform(
                    layer.size,
                    Image.Transform.AFFINE,
                    (1, c.SHEAR, -c.SHEAR * baseline, 0, 1, 0),
                    Image.Resampling.BICUBIC,
                )
                mask.paste(c.MAX_CHANNEL, mask=layer)
        x += advance
    return mask.crop(mask.getbbox())


def _groups(
    captions: tuple[_Caption, ...], font: ImageFont.FreeTypeFont, size: int, width: int
) -> dict[int, list[Image.Image]]:
    groups: dict[int, list[Image.Image]] = {}
    limit = max(1, int(width * c.WRAP))
    for text, runs, align in captions:
        lines = wrap_lines(text, runs, font, limit)
        groups.setdefault(align, []).extend(
            _paint(line, font, size) for line in lines if line
        )
    return groups


def _place(mask: Image.Image, align: int, images: list[Image.Image], gap: int) -> None:
    width, height = mask.size
    margin = round(height * c.MARGIN)
    row, col = divmod(align - 1, c.COLUMNS)
    total = sum(i.height + gap for i in images) - gap
    y = (height - margin - total, (height - total) // 2, margin)[row]
    for im in images:
        x = (
            round(width * c.LEFT),
            (width - im.width) // 2,
            round(width * c.RIGHT) - im.width,
        )[col]
        mask.paste(c.MAX_CHANNEL, (x, y, x + im.width, y + im.height), im)
        y += im.height + gap


def outlined_subtitle(mask: Image.Image, radius: int) -> RenderedSubtitle | None:
    """Crop a glyph mask and add a black outline and shadow."""
    width, height = mask.size
    box = mask.getbbox()
    if not box:
        return None
    pad = radius * c.PADDING
    left, top, right, bottom = box
    x, y = max(0, left - pad), max(0, top - pad)
    mask = mask.crop((x, y, min(width, right + pad), min(height, bottom + pad)))
    outline = mask.filter(ImageFilter.MaxFilter(2 * radius + 1))
    shadow = Image.new("L", mask.size)
    shadow.paste(outline.filter(ImageFilter.GaussianBlur(radius)), (radius, radius))
    result = Image.new("RGBA", mask.size)
    result.putalpha(shadow.point(lambda a: a * c.SHADOW))
    result.paste((0, 0, 0, c.MAX_CHANNEL), mask=outline)
    result.paste(
        (c.MAX_CHANNEL, c.MAX_CHANNEL, c.MAX_CHANNEL, c.MAX_CHANNEL), mask=mask
    )
    return RenderedSubtitle(result.tobytes(), x, y, *result.size)


def _packaged_font() -> str | None:
    face = resources.files(c.PACKAGED_FONT_PACKAGE).joinpath(c.PACKAGED_FONT_FILE)
    return str(face) if face.is_file() else None


@lru_cache(maxsize=1)
def default_font_path() -> str | None:
    """Noto Sans from its package, else the system's DejaVu Sans, else Pillow's own."""
    try:
        packaged = _packaged_font()
    except ModuleNotFoundError:
        packaged = None
    if packaged:
        return packaged
    logger.warning("Noto Sans is not installed; trying the system's DejaVu Sans")
    try:
        return str(ImageFont.truetype(c.DEFAULT_FONT).path)
    except OSError:
        logger.warning("DejaVu Sans unavailable, using Pillow with limited glyphs")
        return None


def load_font(path: str | Path | None, size: int) -> ImageFont.FreeTypeFont:
    """Load a scalable face at the requested pixel size."""
    face = path or default_font_path()
    if face:
        return ImageFont.truetype(face, size)
    font = ImageFont.load_default(size)
    if not isinstance(font, ImageFont.FreeTypeFont):
        raise RuntimeError("Scalable subtitles require Pillow with FreeType")
    return font


@final
class PillowRenderer:
    """Render left-to-right text without CJK, Arabic or complex shaping."""

    def __init__(
        self, font: str | Path | None = None, cache_size: int = c.CAPTION_CACHE
    ):
        self.load_font = font
        self._cached = lru_cache(maxsize=cache_size)(self._draw)

    def cache_info(self):
        """Return per-renderer LRU statistics."""
        return self._cached.cache_info()

    def render(
        self, cues: Sequence[Cue], width: _Pixels, height: _Pixels
    ) -> RenderedSubtitle | None:
        """Reuse identical content across timestamps, including style and alignment."""
        captions = tuple(
            (cue.text, cue.runs, cue.alignment or c.BOTTOM_CENTER)
            for cue in cues
            if cue.text.strip()
        )
        if not captions or min(width, height) <= 0:
            return None
        return self._cached(captions, width, height)

    def _draw(
        self, captions: tuple[_Caption, ...], width: _Pixels, height: _Pixels
    ) -> RenderedSubtitle | None:
        size = max(1, round(height * c.FONT_HEIGHT))
        font = load_font(self.load_font, size)
        gap = max(1, size // c.GAP_DIVISOR)
        mask = Image.new("L", (width, height))
        for align, images in _groups(captions, font, size, width).items():
            _place(mask, align, images, gap)
        return outlined_subtitle(mask, max(1, round(size * c.OUTLINE)))
