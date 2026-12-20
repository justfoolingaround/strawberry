"""Cues that arrive while a stream plays: the demuxer adds, the burner reads."""

import threading
from typing import final

from .cues import Cue, CueIndex


@final
class LiveCues:
    """The cues of one subtitle stream, so far. A seek can read the same cue twice;
    it is kept once."""

    def __init__(self) -> None:
        self._lock: threading.Lock = threading.Lock()
        self._cues: list[Cue] = []
        self._seen: set[tuple[float, float, str]] = set()
        self._index: CueIndex | None = None

    def add(self, cues: list[Cue]) -> None:
        """Take cues the demuxer has just read."""
        with self._lock:
            fresh = [c for c in cues if (c.start, c.end, c.text) not in self._seen]
            if not fresh:
                return
            self._seen.update((c.start, c.end, c.text) for c in fresh)
            self._cues.extend(fresh)
            self._index = None

    def active_at(self, t: float) -> list[Cue]:
        """The cues showing at `t` seconds, among those read so far."""
        with self._lock:
            if self._index is None:
                self._index = CueIndex(self._cues)
            index = self._index
        return index.active_at(t)

    def __len__(self) -> int:
        with self._lock:
            return len(self._cues)
