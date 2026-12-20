# Subtitle mutation checks

Each row describes a replacement applied in memory in an isolated Python process. The subtitle tests ran with pytest stopping at the first failure. Each batch compared all subtitle module bytes with their original copies after the workers exited. The first three batches changed the first match and the fourth changed all matches. The last batch repeated the three surviving changes from batch four.

“Caught” means pytest reported a failing test. Retries follow added assertions or a rerun of an inconclusive import. Names reflect the version under test, including helpers renamed during the pass.

Two changes preserved the output. Drawing spaces adds no ink and the cursor still advances. Forcing the row-copy path for equal strides copies every byte, leaving zero padding bytes to fill. Both remove optimizations.

## Batch 1

| Module | Original | Replacement | Result |
|---|---|---|---|
| cues | `tag.startswith("r")` | `False` | Caught |
| cues | `an[1-9]` | `an[0-9]` | Caught |
| cues | `[ibp]\d+` | `[ib]\d+` | Caught |
| cues | `strip("0")` | `strip("1")` | Caught |
| cues | `self.bold = enabled` | `self.bold = False` | Caught |
| cues | `self.italic = enabled` | `self.italic = False` | Caught |
| cues | `self.drawing = enabled` | `self.drawing = True` | Caught |
| cues | `part.startswith("{")` | `False` | Caught |
| cues | `style.drawing or not part` | `not part` | Caught |
| cues | `style.bold or style.italic` | `style.bold and style.italic` | Caught |
| cues | `data.startswith((` | `False and data.startswith((` | Survived, caught on retry |
| cues | `b"\x00" not in data` | `True` | Survived, caught on retry |
| cues | `or c.FALLBACK_ENCODING` | `or "ascii"` | Caught |
| cues | `text.lstrip().startswith("WEBVTT")` | `False` | Caught |
| cues | `hint in c.VTT_HINTS` | `False` | Caught |
| cues | `hint in c.ASS_HINTS` | `False` | Caught |
| cues | `"[Events]" in text` | `False` | Caught |
| cues | `"[Script Info]" in text` | `False` | Caught |
| cues | `hint in c.OTHER_DEMUXERS` | `True` | Caught |
| cues | `packet.pts is None` | `False` | Caught |
| cues | `not packet.duration` | `False` | Caught |
| cues | `not packet.time_base` | `False` | Caught |
| cues | `end <= start` | `False` | Caught |
| cues | `except FFmpegError` | `except KeyError` | Caught |
| cues | `isinstance(sub, AssSubtitle)` | `True` | Caught |
| cues | `if cue.text.strip()` | `if True` | Caught |
| cues | `except Exception` | `except KeyError` | Caught |
| cues | `if not cues:` | `if cues:` | Caught |
| cues | `step * 2 <=` | `step * 2 <` | Caught |
| cues | `lo == hi` | `lo <= hi` | Caught |
| cues | `end > t` | `end >= t` | Caught |
| cues | `hi - (window)` | `hi - window + 1` | Caught |
| overlay | `if rendered is None` | `if False` | Caught |
| overlay | `_burn(_copy_frame(frame), rendered)` | `_burn(frame, rendered)` | Caught |
| overlay | `fmt not in c.PIXEL_FORMATS` | `False` | Caught |
| overlay | `rendered.y) < 0` | `rendered.y) < -1` | Caught |
| overlay | `width > frame.width` | `width >= frame.width` | Caught |
| overlay | `height > frame.height` | `height >= frame.height` | Caught |
| overlay | `if frame.time_base:` | `if False:` | Caught |
| overlay | `source.line_size == target.line_size` | `True` | Caught |
| overlay | `dest[:, :width] = rows[:, :width]` | `dest[:, :width] = 0` | Caught |
| overlay | `memoryview(target)[:] = memoryview(source)` | `pass` | Caught |
| overlay | `if fmt == "rgb24"` | `if False` | Caught |
| overlay | `if hd else` | `if not hd else` | Caught |
| overlay | `if full else` | `if not full else` | Caught |
| overlay | `fmt == "yuvj420p"` | `False` | Caught |
| overlay | `frame.color_range == c.FULL_RANGE` | `False` | Caught |
| overlay | `if full else c.CHROMA_SPAN` | `if not full else c.CHROMA_SPAN` | Caught |
| overlay | `y % c.BLOCK` | `0` | Caught |
| overlay | `x % c.BLOCK` | `0` | Caught |
| overlay | `c.MAX_CHANNEL // 2` | `0` | Caught |
| render | `used + advance > limit` | `used + advance >= limit` | Caught |
| render | `length > limit` | `length >= limit` | Caught |
| render | `word == "\n"` | `False` | Survived, caught on retry |
| render | `word.isspace() and used == 0` | `False` | Caught |
| render | `used + font.getlength(word) > limit` | `False` | Caught |
| render | `if word.isspace():` | `if False:` | Caught |
| render | `if not part.isspace()` | `if False` | Caught |
| render | `if bold else` | `if False else` | Caught |
| render | `if italic:` | `if False:` | Caught |
| render | `if not box` | `if box` | Caught |
| render | `if face:` | `if False:` | Caught |
| render | `if not isinstance(font,` | `if isinstance(font,` | Caught |
| render | `if cue.text.strip()` | `if False` | Caught |
| render | `if not captions or` | `if True or` | Caught |
| render | `min(width, height) <= 0` | `min(width, height) < 0` | Survived, caught on retry |
| tracks | `infer and base in c.SKIP_TAGS` | `False` | Caught |
| tracks | `len(base) == 2` | `False` | Caught |
| tracks | `len(base) == c.ISO_LONG` | `False` | Caught |
| tracks | `base not in c.LOCALES` | `False` | Survived, caught on retry |
| tracks | `entry.type == "S"` | `True` | Caught |
| tracks | `if region else code` | `if False else code` | Caught |
| tracks | `len(token) <= c.ISO_LONG` | `False` | Caught |
| tracks | `before.endswith(" ")` | `True` | Caught |
| tracks | `token == "HI" and before` | `False` | Caught |
| tracks | `if not code:` | `if True:` | Caught |
| tracks | `if region:` | `if False:` | Survived, caught on retry |
| tracks | `if forced else label` | `if False else label` | Caught |
| tracks | `p != media` | `True` | Caught |
| tracks | `p.suffix.lower() not in c.TEXT` | `False` | Caught |
| tracks | `if single or` | `if single and` | Caught |
| tracks | `p.parent.parent == media.parent` | `True` | Survived, caught on retry |
| tracks | `p.parent.name.lower() in c.SUBDIRECTORIES` | `True` | Survived, caught on retry |
| tracks | `if mode == "off"` | `if True` | Caught |
| tracks | `if mode != "auto"` | `if False` | Caught |
| tracks | `if t.id == mode` | `if True` | Caught |
| tracks | `if not code:` | `if code:` | Caught |
| tracks | `t.forced, not t.default` | `not t.forced, not t.default` | Caught |
| tracks | `t.forced, not t.default` | `t.forced, t.default` | Caught |

## Batch 2

| Module | Original | Replacement | Result |
|---|---|---|---|
| cues | `data.startswith((` | `False and data.startswith((` | Caught |
| cues | `b"\x00" not in data` | `True` | Caught |
| render | `word == "\n"` | `False` | Caught |
| render | `min(width, height) <= 0` | `min(width, height) < 0` | Caught |
| tracks | `base not in c.LOCALES` | `False` | Caught |
| tracks | `if region:` | `if False:` | Caught |
| tracks | `p.parent.parent == media.parent` | `True` | Caught |
| tracks | `p.parent.name.lower() in c.SUBDIRECTORIES` | `True` | Caught |
| render | `except OSError` | `except ValueError` | Caught |
| render | `if not captions or` | `if` | Caught |
| render | `if cue.text.strip()` | `if True` | Caught |
| render | `path or _default_font()` | `_default_font()` | Inconclusive import, caught in batch 3 |
| render | `if not isinstance(font,` | `if False and isinstance(font,` | Caught |
| render | `for line in lines if line` | `for line in lines` | Survived, caught on retry |
| render | `if not box:` | `if False:` | Survived, caught on retry |
| tracks | `if not code:` | `if False:` | Caught |
| tracks | `if mode == "off":` | `if False:` | Survived, caught on retry |
| tracks | `if not entry or entry.type == "S"` | `if not entry` | Survived, caught on retry |
| tracks | `if entry else None` | `if False else None` | Caught |
| cues | `if isinstance(item, Cue)` | `if False` | Caught |
| cues | `return sorted(cues, key=lambda cue: cue.start)` | `return cues` | Survived, caught on retry |
| overlay | `frame.make_writable()` | `return frame` | Caught |
| overlay | `dest[:, width:] = 0` | `dest[:, width:] = 1` | Survived, caught on retry |
| overlay | `rendered.width > frame.width` | `rendered.width > frame.width + 1` | Caught |
| overlay | `rendered.height > frame.height` | `rendered.height > frame.height + 1` | Caught |

## Batch 3

| Module | Original | Replacement | Result |
|---|---|---|---|
| render | `path or default_font_path()` | `default_font_path()` | Caught |
| render | `for line in lines if line` | `for line in lines` | Caught |
| render | `if not box:` | `if False:` | Caught |
| tracks | `if mode == "off":` | `if False:` | Caught |
| tracks | `if not entry or entry.type == "S"` | `if not entry` | Caught |
| cues | `return sorted(cues, key=lambda cue: cue.start)` | `return cues` | Caught |
| overlay | `dest[:, width:] = 0` | `dest[:, width:] = 1` | Caught |
| tracks | `if not code:` | `if True:` | Caught |
| tracks | `if code := _language(token, infer=True)` | `if False` | Caught |
| tracks | `if value else None` | `if False else None` | Caught |
| tracks | `if t.language and` | `if False and` | Caught |
| render | `if not part.isspace()` | `if True` | Equivalent |
| overlay | `if fmt == "rgb24":` | `if False:` | Caught |
| overlay | `frame.colorspace == c.HD_MATRIX` | `False` | Caught |
| overlay | `if source.line_size == target.line_size:` | `if False:` | Equivalent |
| overlay | `if rendered is None:` | `if True:` | Caught |
| cues | `item, Cue` | `item, tuple` | Caught |
| cues | `if lo == hi:` | `if False:` | Caught |
| cues | `if style.drawing or not part` | `if style.drawing` | Survived, caught on retry |
| cues | `if not cues:` | `if False:` | Caught |
| cues | `if tag.startswith("r"):` | `if tag=="r":` | Caught |
| render | `if face:` | `if True:` | Caught |
| render | `if not captions or` | `if` | Caught |
| render | `if not box:` | `if True:` | Caught |

## Batch 4

| Module | Original | Replacement | Result |
|---|---|---|---|
| cues | `if style.drawing or not part` | `if style.drawing` | Caught |
| cues | `window, level = self._levels[power]` | `window, level = self._levels[0]` | Caught |
| tracks | `if not code:` | `        if True:` | Caught |
| tracks | `if p.parent == media.parent:` | `if True:` | Caught |
| tracks | `if single or p.stem.casefold().startswith(media.stem.casefold()):` | `if single:` | Caught |
| tracks | `if infer and entry and not entry.alpha_2` | `if infer and entry and entry.alpha_2` | Caught |
| tracks | `if entry else base` | `if False else base` | Caught |
| tracks | `if language else None` | `if False else None` | Caught |
| tracks | `if path.suffix.lower() in` | `if path.suffix.lower() not in` | Survived, caught on retry |
| tracks | `after.startswith(" (")` | `False` | Survived, caught on retry |
| tracks | `if token == "HI" and before` | `if token == "HI" and not before` | Caught |
| render | `if used and used + advance > limit` | `if False` | Caught |
| render | `if used and used + font.getlength(word) > limit` | `if True` | Caught |
| render | `used += length` | `used += 0` | Caught |
| render | `if word.isspace() and used == 0` | `if word.isspace()` | Caught |
| render | `if italic else mask` | `if False else mask` | Survived, caught on retry |
| overlay | `if rendered is None:` | `if False:` | Caught |
| overlay | `_validate(frame, rendered)` | `pass` | Caught |
| overlay | `if fmt == "rgb24":` | `if False:` | Caught |
| overlay | `if frame.time_base:` | `if True:` | Caught |
| overlay | `if source.line_size == target.line_size:` | `if source.line_size != target.line_size:` | Caught |

## Batch 5

| Module | Original | Replacement | Result |
|---|---|---|---|
| tracks | `if path.suffix.lower() in` | `if path.suffix.lower() not in` | Caught |
| tracks | `after.startswith(" (")` | `False` | Caught |
| render | `if italic else mask` | `if False else mask` | Caught |
