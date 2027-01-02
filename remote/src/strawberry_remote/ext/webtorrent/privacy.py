"""Error text from Node and the library, with links and addresses taken out."""

from strawberry_remote.ext.webtorrent.constants import (
    ADDRESS_TEXT,
    HASH_TEXT,
    HIDDEN_ADDRESS,
    HIDDEN_HASH,
    HIDDEN_LINK,
    LINK_TEXT,
)


def scrub(text: str) -> str:
    """`text` without magnets, tracker URLs, queries, addresses or info hashes."""
    text = LINK_TEXT.sub(HIDDEN_LINK, text)
    text = ADDRESS_TEXT.sub(HIDDEN_ADDRESS, text)
    return HASH_TEXT.sub(HIDDEN_HASH, text)
