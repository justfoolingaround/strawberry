"""Straw Link's log: levels, and no token, link secret or public address in it."""

import io
import ipaddress
import logging
import re
from collections.abc import Callable, Iterator

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st
from loguru import logger
from strawberry_link.logs import (
    configure_logging,
    get_logger,
    level_for_verbosity,
    loggable,
)

# Built from parts: a dummy in the shape of a Discord token, which secret
# scanners would otherwise flag as a literal.
TOKEN = ".".join(
    ("MTIzNDU2Nzg5MDEyMzQ1Njc4OQ", "GabcDE", "abcdefghijklmnopqrstuvwxyz0")
)
PASSWORD = "hunter2canary"
SIGNATURE = "sigCANARY0123"
SIGNED = f"https://viewer:{PASSWORD}@cdn.example.com:8443/v/abc?sig={SIGNATURE}#t"
PUBLIC = "203.0.113.7"
OTHER = "198.51.100.24"

type Start = Callable[..., Callable[[], str]]


def clean(text: str) -> bool:
    return PASSWORD not in text and SIGNATURE not in text


@pytest.fixture
def configured() -> Iterator[Start]:
    """Configure logging into a buffer; call the result to read what was written."""
    saved = logging.getLogger().handlers[:]

    def start(level="DEBUG", show_addresses=False) -> Callable[[], str]:
        out = io.StringIO()
        configure_logging(level, show_addresses=show_addresses, sink=out)

        def written() -> str:
            logger.complete()
            return out.getvalue()

        return written

    yield start
    logger.remove()
    logging.getLogger().handlers[:] = saved


@pytest.mark.parametrize(
    ("verbose", "level"),
    [
        (-1, "WARNING"),
        (0, "WARNING"),
        (1, "INFO"),
        (2, "DEBUG"),
        (3, "TRACE"),
        (9, "TRACE"),
    ],
)
def test_each_verbosity_step_opens_one_more_level(verbose, level):
    assert level_for_verbosity(verbose) == level


def test_only_levels_at_or_above_the_setting_are_written(configured):
    written = configured("INFO")
    log = get_logger("t")
    log.debug("debug line")
    log.info("info line")
    log.error("error line")
    text = written()
    assert "debug line" not in text
    assert "info line" in text and "error line" in text
    assert " t " in text, "the component names the line"


ALPHABET = "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789_-"


def tokens() -> st.SearchStrategy[str]:
    """Strings shaped like a user token or an MFA token."""
    user = st.builds(
        "{}.{}.{}".format,
        st.text(ALPHABET, min_size=23, max_size=28),
        st.text(ALPHABET, min_size=6, max_size=7),
        st.text(ALPHABET, min_size=27, max_size=60),
    )
    mfa = st.builds("mfa.{}".format, st.text(ALPHABET, min_size=80, max_size=120))
    return st.one_of(user, mfa, st.just(TOKEN))


def test_a_discord_token_never_reaches_the_log(configured):
    written = configured("DEBUG")
    seen: list[str] = []

    @settings(max_examples=60)
    @given(tokens(), st.sampled_from(["connecting with {}", "Authorization: {}", "{}"]))
    def log_one(token: str, template: str) -> None:
        seen.append(token)
        get_logger("t").info(template, token)

    log_one()
    text = written()
    assert seen and not any(token in text for token in seen)
    assert "[token hidden]" in text


def test_an_exception_and_its_causes_reach_the_log_cleaned(configured):
    written = configured("DEBUG")
    secret = TOKEN
    try:
        try:
            raise OSError(f"could not read {SIGNED}")
        except OSError as inner:
            raise RuntimeError(f"gave up on {SIGNED} with {secret}") from inner
    except RuntimeError:
        get_logger("t").exception("it failed")
    text = written()
    assert "RuntimeError: gave up on https://cdn.example.com" in text
    assert "OSError: could not read https://cdn.example.com" in text
    assert clean(text) and TOKEN not in text, text


def test_a_field_is_cleaned_like_the_message(configured):
    written = configured("DEBUG")
    with logger.contextualize(source=SIGNED):
        get_logger("t").info("opening {}", SIGNED)
    text = written()
    assert "https://cdn.example.com:8443/v/abc" in text
    assert clean(text), text


def test_a_logged_link_keeps_its_path_but_no_credentials_or_query():
    assert loggable(f"opening {SIGNED}") == "opening https://cdn.example.com:8443/v/abc"
    assert loggable("http://u:p@h:notaport/x?sig=1") == "http://h:notaport/x"
    long = "https://h.test/" + "a" * 100
    assert loggable(long).endswith("...") and len(loggable(long)) < 80


@pytest.mark.parametrize(
    ("level", "call", "shown"),
    [("DEBUG", "warning", True), ("INFO", "error", True), ("INFO", "debug", False)],
    ids=["debugging-hears-all", "errors-always", "debug-chatter-hidden"],
)
def test_other_libraries_come_through_with_their_name_unless_just_chatter(
    configured, level, call, shown
):
    written = configured(level)
    getattr(logging.getLogger("aiohttp.client"), call)("connection reset by peer")
    text = written()
    assert ("connection reset by peer" in text) is shown
    assert ("aiohttp.client" in text) is shown


def test_addresses_are_tags_that_stay_the_same_for_the_same_address(configured):
    written = configured("DEBUG")
    log = get_logger("t")
    log.info("ip discovery: {}:17971", PUBLIC)
    log.info("again {} and ::ffff:{}", PUBLIC, PUBLIC)
    log.info("server {}", OTHER)
    log.info("peer 2001:db8::1, a :: b, std::string")
    text = written()
    for address in (PUBLIC, OTHER, "2001:db8::1"):
        assert address not in text
    lines = text.splitlines()
    first = next(line for line in lines if "ip discovery" in line)
    again = next(line for line in lines if "again" in line)
    tag = first.split("ip discovery: ")[1].split(":17971")[0]
    assert tag.startswith("[ip ") and again.count(tag) == 2
    assert tag not in next(line for line in lines if "server" in line)
    assert "a :: b" in text and "std::string" in text


def test_no_public_ipv4_address_reaches_the_log(configured):
    written = configured("DEBUG")
    seen: list[ipaddress.IPv4Address] = []

    @settings(max_examples=60)
    @given(st.ip_addresses(v=4).filter(lambda ip: ip.is_global))
    def log_one(ip: ipaddress.IPv4Address) -> None:
        seen.append(ip)
        get_logger("t").info("peer {}", ip)

    log_one()
    lines = written().splitlines()
    assert len(lines) == len(seen)
    for ip, line in zip(seen, lines, strict=True):
        assert str(ip) not in line and re.search(r"\[ip [0-9a-f]+\]", line)


def test_loopback_times_and_versions_are_left_alone_and_addresses_can_be_kept(
    configured,
):
    written = configured("DEBUG")
    get_logger("t").info("on 127.0.0.1:8080 and ::1 at 11:21:07.104, python 3.12.12")
    text = written()
    for kept in ("127.0.0.1:8080", "::1", "11:21:07.104", "3.12.12"):
        assert kept in text
    written = configured("DEBUG", show_addresses=True)
    get_logger("t").info("peer {}", PUBLIC)
    assert PUBLIC in written()
