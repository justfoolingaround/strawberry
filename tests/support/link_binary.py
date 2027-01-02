"""An executable standing in for straw-player, for Straw Link's process tests."""

import stat
import sys
from pathlib import Path

SCRIPT = Path(__file__).parent / "fake_player_binary.py"


def fake_binary(folder: Path, monkeypatch) -> Path:
    """Write the stand-in into `folder`; each launch appends its password to `launches`."""
    path = folder / "straw-player"
    path.write_text(f'#!/bin/sh\nexec {sys.executable} -I {SCRIPT} "$@"\n')
    path.chmod(path.stat().st_mode | stat.S_IXUSR)
    monkeypatch.setenv("FAKE_PLAYER_RECORD", str(folder / "launches"))
    return path
