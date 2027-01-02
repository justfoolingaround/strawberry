"""The logger the UI layer uses, so it need not reach into common."""

from strawberry_remote.common.logs import Log, get_logger

__all__ = ["Log", "get_logger"]
