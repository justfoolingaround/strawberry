"""Links made safe to show: to people watching, and to a log."""

from urllib.parse import parse_qsl, urlsplit

from strawberry.common.constants import (
    HIDDEN_MAGNET_HASH,
    LINK_PATTERN,
    LOGGED_PATH_CHARS,
    MAGNET_HASH_CHARS,
    MAGNET_PATTERN,
)


def shareable(text: str) -> str:
    """`text` with each link cut to its host and each magnet to a short hash: for
    what others may see (the stream's status screen, notices, errors)."""
    return LINK_PATTERN.sub(lambda m: f"<{_host(m.group())}>", _magnets(text))


def loggable(text: str) -> str:
    """`text` with each link stripped of credentials, query and fragment, its path
    cut short, and each magnet reduced to a short hash: for a log line."""
    return LINK_PATTERN.sub(lambda m: _bare(m.group()), _magnets(text))


def _magnets(text: str) -> str:
    return MAGNET_PATTERN.sub(lambda m: f"magnet:{_topic(m.group())}...", text)


def _topic(magnet: str) -> str:
    """The first characters of a magnet's info hash."""
    query = magnet.partition("?")[2]
    topic = next((v for k, v in parse_qsl(query) if k == "xt"), "")
    return topic.rsplit(":", 1)[-1][:MAGNET_HASH_CHARS] or HIDDEN_MAGNET_HASH


def _host(link: str) -> str:
    """Where a link points, without user, password or port (never parsed as an
    int, so a malformed one cannot raise)."""
    netloc = urlsplit(link).netloc.rpartition("@")[2]
    if netloc.startswith("["):
        return netloc.partition("]")[0] + "]"
    return netloc.partition(":")[0] or urlsplit(link).scheme


def _bare(link: str) -> str:
    parts = urlsplit(link)
    netloc = parts.netloc.rpartition("@")[2]
    path = parts.path
    if len(path) > LOGGED_PATH_CHARS:
        path = path[:LOGGED_PATH_CHARS] + "..."
    return f"{parts.scheme}://{netloc}{path}"
