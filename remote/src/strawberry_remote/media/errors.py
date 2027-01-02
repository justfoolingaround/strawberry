"""How media fails to open."""

from strawberry_remote.common.privacy import shareable


class SourceUnavailable(RuntimeError):
    """The source cannot be opened."""


class NoSuchStream(SourceUnavailable):
    """There is nothing to play there. Trying again will not help."""


def brief(text: str) -> str:
    """`text` with each link cut to its host and each magnet to a short hash:
    signed URLs and trackers are private and say nothing a person can use."""
    return shareable(text)
