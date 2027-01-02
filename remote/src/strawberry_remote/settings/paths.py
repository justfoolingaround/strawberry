"""Where the configuration says things are kept."""

import os
from pathlib import Path

from strawberry_remote.settings.constants import LEDGER_FILE_NAME, STATE_FOLDER_NAME
from strawberry_remote.settings.schema import Configuration


def state_directory(configuration: Configuration) -> Path:
    """`paths.state`, else `$XDG_STATE_HOME/strawberry`, else under `~/.local/state`."""
    if configuration.paths.state is not None:
        return configuration.paths.state.expanduser()
    base = os.environ.get("XDG_STATE_HOME")
    root = Path(base) if base else Path.home() / ".local" / "state"
    return root / STATE_FOLDER_NAME


def ledger_path(configuration: Configuration) -> Path:
    return state_directory(configuration) / LEDGER_FILE_NAME
