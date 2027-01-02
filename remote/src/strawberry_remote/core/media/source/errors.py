"""How a source fails: it cannot be opened, it stopped delivering, or it broke."""

from typing import final

from strawberry_remote.common.privacy import shareable


class SourceUnavailable(RuntimeError):
    """The source cannot be opened."""


class NoSuchStream(SourceUnavailable):
    """Resolving produced nothing. Retrying will not help."""


@final
class SourceStalled(SourceUnavailable):
    """A network source sent nothing for longer than its deadline."""


@final
class SourceFailed(RuntimeError):
    """The pipeline stopped on an error before the end of the media."""


def brief(text: str) -> str:
    """`text` with each link cut to its host and each magnet to a short hash:
    signed URLs and trackers are private and say nothing a person can use."""
    return shareable(text)
