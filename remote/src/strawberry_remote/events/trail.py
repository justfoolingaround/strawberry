"""A line in the log for every change of what the player is doing."""

from typing import final

from strawberry_remote.common.logs import get_logger, hidden, is_private
from strawberry_remote.events.constants import TRAIL_QUEUE_TITLES
from strawberry_remote.models import State

logger = get_logger("state")


def facts(state: State) -> dict[str, str]:
    channel = state.channel
    current = state.current
    queued = [item.title for item in state.queue]
    # while incognito the queue is only counted: its titles are all "(private)"
    shown = "" if is_private() else ", ".join(queued[:TRAIL_QUEUE_TITLES])
    more = 0 if is_private() else len(queued) - TRAIL_QUEUE_TITLES
    return {
        "status": state.status,
        "phase": state.phase or "-",
        "gateway": "up" if state.ready else "down",
        "channel": (
            "-"
            if channel is None
            else f"{channel.channel_name or '?'} ({channel.channel_id})"
        ),
        "playing": (
            "-" if current is None else f"{hidden(repr(current.title))} ({current.id})"
        ),
        "seekable": str(state.seekable),
        "buffering": "waiting" if state.buffering is not None else "-",
        "queue": f"{len(queued)} [{shown}{f', +{more}' if more > 0 else ''}]",
        "mode": state.settings.mode,
        "codec": state.settings.codec,
        "profile": state.settings.profile,
        "resolution": state.settings.resolution,
        "fps": str(state.settings.fps),
        "resumable": "yes" if state.resume is not None else "-",
        "error": state.error or "-",
    }


@final
class StateTrail:
    def __init__(self) -> None:
        self._last: dict[str, str] | None = None

    def observe(self, state: State) -> None:
        now = facts(state)
        before = self._last
        self._last = now
        if before is None:
            logger.info("state at start: {}", _joined(now))
            return
        changed = [
            f"{name}: {before[name]} -> {value}"
            for name, value in now.items()
            if before[name] != value
        ]
        if changed:
            logger.info("state changed: {}", "; ".join(changed))


def _joined(values: dict[str, str]) -> str:
    return "; ".join(f"{name}={value}" for name, value in values.items())
