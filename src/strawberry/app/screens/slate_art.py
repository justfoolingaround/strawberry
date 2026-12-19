"""What viewers see while nothing is playing."""

import io
import math
import os
import threading
from dataclasses import dataclass, field, replace
from typing import Annotated, Literal

import skia
from av.video.frame import VideoFrame
from PIL import ImageFont

from strawberry.app.screens.constants import (
    ACCENT,
    BACKGROUND,
    DANGER,
    FADE_SECONDS,
    MUTED,
    PANEL,
    SPIN_ARC_DEGREES,
    SPIN_SECONDS,
    SPINNING,
    TEXT,
    Colour,
)

Kind = Literal["idle", "loading", "buffering", "error"]


@dataclass(frozen=True, slots=True)
class Message:
    kind: Kind = "idle"
    headline: str = "Nothing playing"
    detail: str = ""
    upcoming: Annotated[
        tuple[str, ...], "queued titles, in order; the first few are listed"
    ] = ()
    queued: int = 0
    channel: str = ""
    facts: Annotated[
        tuple[str, ...], "what to know about the video: title, size, position"
    ] = ()
    progress: Annotated[float | None, "0 to 1, for a bar that fills"] = None


@dataclass(slots=True)
class _Cache:
    key: tuple[object, ...] | None = None
    image: skia.Image | None = None


def _paint(colour: Colour, *, stroke: float = 0.0, alpha: float = 1.0) -> skia.Paint:
    paint = skia.Paint(Color=skia.Color(*colour, round(alpha * 255)), AntiAlias=True)
    if stroke:
        paint.setStyle(skia.Paint.kStroke_Style)
        paint.setStrokeWidth(stroke)
    return paint


def _typeface() -> skia.Typeface:
    """The font Pillow ships (Aileron), so the text looks the same on any host."""
    font = ImageFont.load_default(size=10)
    data = _font_bytes(font) if isinstance(font, ImageFont.FreeTypeFont) else None
    face = skia.Typeface.MakeFromData(skia.Data.MakeWithCopy(data)) if data else None
    return face if face is not None else skia.Typeface.MakeDefault()


def _font_bytes(font: ImageFont.FreeTypeFont) -> bytes | None:
    source = font.path
    if isinstance(source, io.BytesIO):
        return source.getvalue()
    if isinstance(source, str | bytes | os.PathLike):
        with open(source, "rb") as file:
            return file.read()
    return None


@dataclass
class SlateArt:
    """Thread-safe: `show` runs on the event loop, `draw` on the sender thread."""

    message: Message = field(default_factory=Message)
    _lock: threading.Lock = field(default_factory=threading.Lock)
    _changed_at: float | None = None
    _previous: skia.Image | None = None
    _base: _Cache = field(default_factory=_Cache)
    _face: skia.Typeface = field(default_factory=_typeface)
    _fonts: dict[int, skia.Font] = field(default_factory=dict)

    def show(self, message: Message) -> None:
        with self._lock:
            if message == self.message:
                return
            self._previous = self._base.image
            self.message = message
            self._changed_at = None

    def update(self, message: Message) -> None:
        """Change the message in place, with no crossfade: for numbers that move."""
        with self._lock:
            self.message = message

    def draw(self, elapsed: float, width: int, height: int) -> VideoFrame:
        with self._lock:
            message = self.message
            if self._changed_at is None:
                self._changed_at = elapsed
            fade = min(1.0, (elapsed - self._changed_at) / FADE_SECONDS)
            base = self._render_base(message, width, height)
            previous = self._previous
            if fade >= 1.0:
                self._previous = None
        surface = _surface(width, height)
        canvas = surface.getCanvas()
        same_size = previous is not None and (
            previous.width(),
            previous.height(),
        ) == (width, height)
        if previous is not None and same_size and fade < 1.0:
            canvas.drawImage(previous, 0, 0)
            canvas.drawImage(base, 0, 0, skia.SamplingOptions(), _fade(_ease(fade)))
        else:
            canvas.drawImage(base, 0, 0)
        _animate(canvas, message, elapsed, width, height)
        return _frame(surface, width, height)

    def _font(self, size: int) -> skia.Font:
        font = self._fonts.get(size)
        if font is None:
            font = self._fonts[size] = skia.Font(self._face, size)
            font.setSubpixel(True)
        return font

    def _render_base(self, message: Message, width: int, height: int) -> skia.Image:
        key = (replace(message, progress=None), width, height)
        if self._base.key == key and self._base.image is not None:
            return self._base.image
        scale = height / 720
        surface = _surface(width, height)
        canvas = surface.getCanvas()
        canvas.clear(skia.Color(*BACKGROUND))

        def px(value: float) -> int:
            return max(1, round(value * scale))

        margin = px(90)
        accent = DANGER if message.kind == "error" else ACCENT
        left = margin + px(40)
        spins = message.kind in SPINNING
        room = width - left - margin - (px(190) if spins else 0)
        head, body, small = self._font(px(58)), self._font(px(30)), self._font(px(28))
        top = start = px(200)
        top = _text(canvas, _fit(message.headline, head, room), left, top, head, TEXT)
        if message.detail:
            top = _text(
                canvas,
                _fit(message.detail, body, room),
                left,
                top + px(14),
                body,
                MUTED,
            )
        if message.facts:
            top += px(26)
            fact_font = self._font(px(26))
            for fact in message.facts:
                top = _text(
                    canvas, _fit(fact, fact_font, room), left, top, fact_font, TEXT
                )
                top += px(8)
        if message.upcoming:
            top += px(46)
            label = self._font(px(20))
            top = _text(canvas, "UP NEXT", left, top, label, accent) + px(10)
            for number, title in enumerate(message.upcoming[:3], 1):
                line = _fit(f"{number}.  {title}", small, room)
                top = _text(canvas, line, left, top, small, TEXT) + px(8)
            hidden = message.queued - min(len(message.upcoming), 3)
            if hidden > 0:
                more = self._font(px(22))
                top = _text(
                    canvas, f"and {hidden} more", left, top + px(2), more, MUTED
                )
        bar = skia.Rect.MakeLTRB(margin, start, margin + px(8), top)
        canvas.drawRoundRect(bar, px(4), px(4), _paint(accent))
        footer = "strawberry"
        if message.channel:
            footer += f"   -   {message.channel}"
        _ = _text(canvas, footer, margin, height - px(70), self._font(px(22)), MUTED)
        image = surface.makeImageSnapshot()
        self._base = _Cache(key, image)
        return image


def _surface(width: int, height: int) -> skia.Surface:
    info = skia.ImageInfo.Make(
        width,
        height,
        skia.kRGBA_8888_ColorType,
        skia.kPremul_AlphaType,
    )
    surface = skia.Surface.MakeRaster(info)
    if surface is None:
        raise RuntimeError(f"cannot make a {width}x{height} surface")
    return surface


def _frame(surface: skia.Surface, width: int, height: int) -> VideoFrame:
    pixels = surface.makeImageSnapshot().tobytes()
    return VideoFrame.from_bytes(pixels, width, height, format="rgba")


def _fade(alpha: float) -> skia.Paint:
    paint = skia.Paint()
    paint.setAlphaf(alpha)
    return paint


def _text(
    canvas: skia.Canvas,
    text: str,
    x: float,
    top: float,
    font: skia.Font,
    colour: Colour,
) -> int:
    """Draw `text` with its top edge at `top`; returns the y just below it."""
    metrics = font.getMetrics()
    canvas.drawString(text, x, top - metrics.fAscent, font, _paint(colour))
    return round(top + metrics.fDescent - metrics.fAscent)


def _fit(text: str, font: skia.Font, width: float) -> str:
    """`text`, cut with an ellipsis if it would run past `width`."""
    if font.measureText(text) <= width:
        return text
    while text and font.measureText(text + "…") > width:
        text = text[:-1]
    return text.rstrip(" .") + "…"


def _ease(t: float) -> float:
    return t * t * (3 - 2 * t)


def _animate(
    canvas: skia.Canvas, message: Message, elapsed: float, width: int, height: int
) -> None:
    """The moving part: a spinner while loading or buffering, and under it a
    bar that sweeps (loading) or fills (buffering)."""
    if message.kind not in SPINNING:
        return
    scale = height / 720
    cx, cy, r = width - 160 * scale, height / 2, 46 * scale
    thickness = max(3, round(8 * scale))
    box = skia.Rect.MakeLTRB(cx - r, cy - r, cx + r, cy + r)
    canvas.drawOval(box, _paint(PANEL, stroke=thickness))
    start = (elapsed / SPIN_SECONDS) * 360 % 360
    canvas.drawArc(
        box, start, SPIN_ARC_DEGREES, False, _paint(ACCENT, stroke=thickness)
    )
    left, right = 130 * scale, width - 130 * scale
    top, bottom = height - 120 * scale, height - 112 * scale
    radius = 4 * scale
    canvas.drawRoundRect(
        skia.Rect.MakeLTRB(left, top, right, bottom), radius, radius, _paint(PANEL)
    )
    span = right - left
    if message.kind == "buffering":
        filled = span * max(0.0, min(1.0, message.progress or 0.0))
        canvas.drawRoundRect(
            skia.Rect.MakeLTRB(left, top, left + max(filled, radius * 2), bottom),
            radius,
            radius,
            _paint(ACCENT),
        )
        return
    phase = (math.sin(elapsed * 2.2) + 1) / 2
    length = span * 0.22
    x0 = left + (span - length) * phase
    canvas.drawRoundRect(
        skia.Rect.MakeLTRB(x0, top, x0 + length, bottom), radius, radius, _paint(ACCENT)
    )
