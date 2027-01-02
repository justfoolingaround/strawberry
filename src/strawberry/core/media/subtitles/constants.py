"""Subtitle selection, typography and pixel formats."""

import locale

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
VTT_HINTS = {"vtt", "webvtt"}
"""WebVTT aliases."""
ASS_HINTS = {"ass", "ssa"}
"""SubStation Alpha aliases."""
OTHER_DEMUXERS = {"subviewer", "microdvd"}
"""Additional allowed text demuxers."""
FALLBACK_ENCODING = "cp1252"
"""Legacy encoding when detection fails."""

MAX_CHANNEL = 255
"""Maximum value of an eight-bit channel."""

RGB_CHANNELS = 3
"""Color channels per RGB pixel."""

RGBA_CHANNELS = 4
"""Bytes per subtitle pixel."""

BLEND_CACHE = 4
"""Number of prepared overlays to retain."""

BT709 = (0.2126, 0.0722)
"""Red and blue luma coefficients for BT.709."""

BT601 = (0.299, 0.114)
"""Red and blue luma coefficients for BT.601."""

BLACK = 16
"""Limited-range black level."""

LUMA_SPAN = 219
"""Limited-range luma excursion."""

CHROMA_SPAN = 224
"""Limited-range chroma excursion."""

NEUTRAL = 128
"""Neutral chroma value."""

BLOCK = 2
"""Width and height of a 4:2:0 chroma cell."""

FULL_RANGE = 2
"""FFmpeg JPEG color range."""

HD_MATRIX = 1
"""FFmpeg BT.709 colorspace."""

PIXEL_FORMATS = {"rgb24", "yuv420p", "yuvj420p"}
"""Formats supported by the compositor."""

CAPTION_CACHE = 32
"""Rendered rectangles retained per renderer."""

BOTTOM_CENTER = 2
"""Default ASS keypad position."""

COLUMNS = 3
"""Columns in the ASS keypad."""

FONT_HEIGHT = 0.045
"""Font size relative to picture height."""

OUTLINE = 0.055
"""Outline radius relative to font size."""

GAP_DIVISOR = 3
"""Line gap in fractions of the font size."""

MARGIN = 0.055
"""Vertical inset relative to frame height."""

LEFT = 0.075
"""Left alignment relative to frame width."""

RIGHT = 0.925
"""Right alignment relative to frame width."""

WRAP = 0.85
"""Maximum line width relative to frame width."""

PADDING = 5
"""Outline radii reserved for shadow and blur."""

SHADOW = 0.55
"""Shadow opacity."""

SHEAR = 0.22
"""Horizontal shear for simulated italics."""

BOLD_DIVISOR = 28
"""Stroke width in fractions of the font size."""

PACKAGED_FONT_PACKAGE = "fontpkg_noto_sans"
PACKAGED_FONT_FILE = "files/NotoSans[wdth,wght].ttf"
"""The font from `fontpkg-noto-sans` (OFL): Latin, Greek and Cyrillic."""

DEFAULT_FONT = "DejaVuSans.ttf"
"""System face tried when the packaged font is missing."""

TEXT_CODECS = {"subrip", "srt", "ass", "ssa", "webvtt", "mov_text", "text", "subviewer"}
"""Subtitle codecs of a container's own streams that decode to text."""
FORCED_TAG = "forced"
"""The word in a subtitle file's name that marks forced captions."""
STREAM = "stream:"
"""How an embedded track's location starts: `stream:<index>`."""
