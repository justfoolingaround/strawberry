"""The media folder, as the browser may see it.

Everything the browser names is a path *relative to* the media folder, and is
resolved here and nowhere else. A request may not escape the folder by `..`,
an absolute path, or a symlink pointing out of it.
"""

from pathlib import Path

from strawberry_remote.common.logs import get_logger
from strawberry_remote.library.constants import MEDIA_SUFFIXES
from strawberry_remote.models import FileEntry, Listing

logger = get_logger("library")


class OutsideMediaRoot(ValueError):
    """A path that is not inside the media folder."""


class MediaFolder:
    def __init__(self, root: Path) -> None:
        self.root: Path = root.resolve()

    def resolve(self, relative: str) -> Path:
        """The real path for `relative`, or `OutsideMediaRoot`."""
        if "\x00" in relative:
            raise OutsideMediaRoot(relative)
        candidate = (self.root / relative.lstrip("/")).resolve()
        if candidate != self.root and self.root not in candidate.parents:
            raise OutsideMediaRoot(relative)
        return candidate

    def relative(self, path: Path) -> str:
        rel = path.relative_to(self.root).as_posix()
        return "" if rel == "." else rel

    def file(self, relative: str) -> Path:
        """A playable file inside the folder."""
        path = self.resolve(relative)
        if not path.is_file() or path.suffix.lower() not in MEDIA_SUFFIXES:
            raise FileNotFoundError(relative)
        return path

    def _entry_for(self, child: Path) -> FileEntry | None:
        """How `child` is listed, or None when it is hidden or not media."""
        if child.name.startswith("."):
            return None
        try:
            real = child.resolve()
            if real != self.root and self.root not in real.parents:
                return None
            if child.is_dir():
                return FileEntry(name=child.name, kind="dir")
            if child.suffix.lower() in MEDIA_SUFFIXES:
                return FileEntry(
                    name=child.name, kind="file", size=child.stat().st_size
                )
        except OSError as exc:
            logger.debug("left {!r} out of the listing: {}", child.name, exc)
            return None
        return None

    def list(self, relative: str = "") -> Listing:
        directory = self.resolve(relative)
        if not directory.is_dir():
            raise FileNotFoundError(relative)
        children = sorted(
            directory.iterdir(), key=lambda p: (not p.is_dir(), p.name.lower())
        )
        entries = [e for e in map(self._entry_for, children) if e is not None]
        here = self.relative(directory)
        parent = None if directory == self.root else self.relative(directory.parent)
        return Listing(path=here, parent=parent, entries=entries)
