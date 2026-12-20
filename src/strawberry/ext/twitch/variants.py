"""Choosing one muxed variant of a channel's live master playlist."""

import m3u8


def pick(master: str, max_height: int) -> str | None:
    """The best picture no taller than `max_height` (else the smallest there is).

    Audio-only variants have no resolution and are never chosen: a viewer wants one
    playlist carrying both, as streamlink opens it."""
    sized = [
        (info.resolution[1], variant.uri)
        for variant in m3u8.loads(master).playlists
        if variant.uri and (info := variant.stream_info).resolution
    ]
    if not sized:
        return None
    fitting = [s for s in sized if s[0] <= max_height]
    return max(fitting)[1] if fitting else min(sized)[1]
