"""The real player's binary, for the tests that run it."""

import os
from pathlib import Path

import pytest

BUILT = Path("player/target/debug/straw-player")


def _find() -> Path:
    """`STRAW_PLAYER`, or a debug build in a checkout that holds all three projects."""
    configured = os.environ.get("STRAW_PLAYER")
    if configured:
        return Path(configured)
    here = Path.cwd()
    return next(
        (p / BUILT for p in (here, *here.parents) if (p / BUILT).is_file()), BUILT
    )


BINARY = _find()

NEEDS_PLAYER = pytest.mark.skipif(
    not BINARY.is_file(),
    reason="straw-player is not built: set STRAW_PLAYER, or cargo build in player/",
)
"""For a test that runs the real player binary."""
