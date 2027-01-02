"""The log must explain itself: levels, secrets, context, and state changes."""

import asyncio
import contextvars
import ipaddress
import json
import logging
import re
import sys
import threading

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st
from loguru import logger

from strawberry_remote.common.logs import (
    LogSettings,
    configure_logging,
    context,
    context_thread,
    get_logger,
    level_for_verbosity,
    playing,
    set_private,
)
from strawberry_remote.events.trail import StateTrail
from strawberry_remote.models import Settings, State
from strawberry_remote.player.commands import async_command, command

# Built from parts: a dummy in the shape of a Discord token, which secret
# scanners would otherwise flag as a literal.
TOKEN = ".".join(
    ("MTIzNDU2Nzg5MDEyMzQ1Njc4OQ", "GabcDE", "abcdefghijklmnopqrstuvwxyz0")
)


@pytest.fixture
def configured(tmp_path):
    saved = sys.excepthook, threading.excepthook, logging.getLogger().handlers[:]

    def start(level="DEBUG", structured=False, show_addresses=False):
        file = tmp_path / "strawberry.log"
        configure_logging(
            LogSettings(
                level=level,
                file=file,
                structured=structured,
                show_addresses=show_addresses,
            )
        )
        return file

    yield start
    logger.remove()
    sys.excepthook, threading.excepthook = saved[0], saved[1]
    logging.getLogger().handlers[:] = saved[2]


def written(file):
    logger.complete()
    logger.remove()
    return file.read_text()


@pytest.mark.parametrize(
    ("verbose", "level"),
    [(0, "WARNING"), (1, "INFO"), (2, "DEBUG"), (3, "TRACE"), (9, "TRACE")],
)
def test_each_verbosity_step_opens_one_more_level(verbose, level):
    assert level_for_verbosity(verbose) == level


def test_only_levels_at_or_above_the_setting_are_written(configured):
    file = configured("INFO")
    log = get_logger("t")
    log.trace("trace line")
    log.debug("debug line")
    log.info("info line")
    log.warning("warning line")
    log.error("error line")
    log.critical("critical line")
    text = written(file)
    assert "debug line" not in text and "trace line" not in text
    for kept in ("info line", "warning line", "error line", "critical line"):
        assert kept in text
    assert "CRITICAL" in text and "ERROR" in text and "WARNING" in text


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


TEMPLATES = ["connecting with {}", "header Authorization: {}", "{}"]


def test_a_discord_token_never_reaches_the_log(configured):
    file = configured("DEBUG")
    seen: list[str] = []

    @settings(max_examples=60)
    @given(tokens(), st.sampled_from(TEMPLATES))
    def log_one(token: str, template: str) -> None:
        seen.append(token)
        get_logger("t").info(template, token)

    log_one()
    text = written(file)
    assert seen and not any(token in text for token in seen)
    assert "[token hidden]" in text
    assert "GabcDE" not in text


def test_a_traceback_does_not_print_variable_values(configured):
    file = configured("DEBUG")
    secret = TOKEN
    try:
        raise ValueError("boom")
    except ValueError:
        get_logger("t").exception("it failed")
    text = written(file)
    assert "ValueError: boom" in text
    assert secret not in text


def test_context_fields_ride_on_every_line_inside_the_block(configured):
    file = configured("DEBUG")
    log = get_logger("t")
    with context(item="Song", channel="42"):
        log.info("inside")
    log.info("outside")
    lines = written(file).splitlines()
    inside = next(line for line in lines if "inside" in line)
    outside = next(line for line in lines if "outside" in line)
    assert "item='Song'" in inside and "channel='42'" in inside
    assert "item=" not in outside


def test_a_thread_started_with_context_logs_with_it(configured):
    file = configured("DEBUG")

    def work():
        get_logger("sender").info("from the thread")

    with context(item="Song"):
        thread = context_thread(work, name="send-video")
    thread.start()
    thread.join()
    plain = threading.Thread(target=work)
    plain.start()
    plain.join()
    lines = [line for line in written(file).splitlines() if "from the thread" in line]
    assert len(lines) == 2
    assert "item='Song'" in lines[0] and "item=" not in lines[1]


@pytest.mark.parametrize(
    ("level", "call", "shown"),
    [
        ("DEBUG", "warning", True),
        ("INFO", "error", True),
        ("INFO", "debug", False),
    ],
    ids=["debugging-hears-all", "errors-always", "debug-chatter-hidden"],
)
def test_other_libraries_come_through_with_their_name_unless_just_chatter(
    configured, level, call, shown
):
    file = configured(level)
    getattr(logging.getLogger("aiohttp.client"), call)("connection reset by peer")
    text = written(file)
    assert ("connection reset by peer" in text) is shown
    assert ("aiohttp.client" in text) is shown


def test_the_structured_file_is_one_json_object_per_line(configured):
    file = configured("DEBUG", structured=True)
    with context(item="Song"):
        get_logger("player").warning("slow start")
    records = [json.loads(line)["record"] for line in written(file).splitlines()]
    record = next(r for r in records if r["message"] == "slow start")
    assert record["level"]["name"] == "WARNING"
    assert record["extra"]["component"] == "player"
    assert record["extra"]["item"] == "Song"


def test_a_thread_that_dies_is_reported_as_critical(configured):
    file = configured("DEBUG")

    def explode():
        raise RuntimeError("encoder went away")

    thread = threading.Thread(target=explode, name="send-video")
    thread.start()
    thread.join()
    text = written(file)
    assert "CRITICAL" in text and "send-video" in text
    assert "encoder went away" in text


def test_the_trail_names_what_changed_and_nothing_else(logs):
    def state(**changes) -> State:
        fields = {
            "status": "idle",
            "ready": True,
            "channel": None,
            "settings": Settings(),
            "current": None,
            "position": 0.0,
            "position_at": 0.0,
            "duration": None,
            "seekable": False,
            "queue": [],
        } | changes
        return State(**fields)

    trail = StateTrail()
    trail.observe(state())
    trail.observe(state(position=5.0))
    trail.observe(state(status="connecting", phase="Connecting to Discord..."))
    trail.observe(state(status="playing"))
    messages = [e.message for e in logs.records if e.component == "state"]
    assert messages[0].startswith("state at start")
    assert len(messages) == 3, "a moving position is not a state change"
    assert "status: idle -> connecting" in messages[1]
    assert "phase: - -> Connecting to Discord..." in messages[1]
    assert "status: connecting -> playing" in messages[2]
    assert "phase: Connecting to Discord... -> -" in messages[2]


def test_the_trail_names_no_title_while_incognito(logs):
    """The bug this catches: the state trail logged every title as it changed,
    incognito or not."""
    from strawberry_remote.models import Item

    def item(title: str, id: str) -> Item:
        return Item(id=id, title=title, kind="url", detail="-")

    fields = {
        "status": "idle",
        "ready": True,
        "channel": None,
        "settings": Settings(),
        "position": 0.0,
        "position_at": 0.0,
        "duration": None,
        "seekable": False,
    }
    trail = StateTrail()
    set_private(True)
    try:
        trail.observe(State(**fields, current=None, queue=[]))
        trail.observe(
            State(
                **fields,
                current=item("Secret Film", "q1"),
                queue=[item("Hidden Show", "q2")],
            )
        )
    finally:
        set_private(False)
    said = " ".join(e.message for e in logs.records if e.component == "state")
    assert "Secret Film" not in said and "Hidden Show" not in said
    assert "(private) (q1)" in said and "queue: 0 [] -> 1 []" in said


def test_an_exception_and_its_causes_reach_the_log_cleaned(configured):
    """The bug this catches: an exception's text (and its cause's) was written
    outside the message, past the cleaning: signed links and all."""
    from .test_privacy import SIGNED, clean

    file = configured("DEBUG")
    try:
        try:
            raise OSError(f"could not read {SIGNED}")
        except OSError as inner:
            raise RuntimeError(f"gave up on {SIGNED}") from inner
    except RuntimeError:
        get_logger("t").exception("it failed")
    text = written(file)
    assert "RuntimeError: gave up on https://cdn.example.com" in text
    assert "OSError: could not read https://cdn.example.com" in text
    assert clean(text), text


def test_the_structured_log_keeps_no_secret_in_its_fields(configured):
    from .test_privacy import SIGNED, clean

    file = configured("DEBUG", structured=True)
    with logger.contextualize(source=SIGNED):
        get_logger("t").info("with a field")
    text = written(file)
    assert "cdn.example.com" in text
    assert clean(text), text


def test_a_command_is_logged_with_named_arguments_and_no_secrets(logs):
    class Player:
        @command
        def seek(self, position: float | None, delta: float | None) -> str:
            return "ok"

        @async_command
        async def enqueue(self, url: str, play_next: bool = False) -> str:
            return "ok"

    player = Player()
    assert player.seek(5.0, None) == "ok"
    assert asyncio.run(player.enqueue("https://host/v.mp4?sig=SECRET", play_next=True))
    messages = [e.message for e in logs.records if e.component == "command"]
    assert messages[0] == "seek position=5.0"
    assert messages[1] == "enqueue url=https://host/v.mp4 play_next=True"
    assert all("SECRET" not in m for m in messages)


def test_nested_arguments_keep_no_links_passwords_or_secrets(logs):
    """The bug this catches: a batch of links was logged whole (its list went
    through str()), magnets with their trackers, and user:password@ hosts."""
    from pydantic import BaseModel, SecretStr

    class Batch(BaseModel):
        items: list[str]
        token: SecretStr

    class Player:
        @command
        def enqueue_many(self, request: Batch) -> str:
            return "ok"

    magnet = (
        "magnet:?xt=urn:btih:0123456789abcdef&dn=Film&tr=udp://tracker.example:1337"
    )
    batch = Batch(
        items=[
            magnet,
            "https://user:hunter2@host.example:8443/a.mp4?sig=SECRET#t=3",
            "https://host/b.mp4?sig=SECRET",
            "https://host/c.mp4",
            "https://host/d.mp4",
        ],
        token=SecretStr("TOKEN"),
    )
    assert Player().enqueue_many(batch) == "ok"
    line = next(e.message for e in logs.records if e.component == "command")
    for leaked in ("SECRET", "hunter2", "user:", "tracker", "Film", "TOKEN", "d.mp4"):
        assert leaked not in line, leaked
    assert "magnet:01234567..." in line
    assert "https://host.example:8443/a.mp4" in line
    assert "... 2 more" in line and "token=<secret>" in line


PUBLIC = "203.0.113.7"
OTHER = "198.51.100.24"


def test_addresses_are_tags_that_stay_the_same_for_the_same_address(configured):
    file = configured("DEBUG")
    log = get_logger("t")
    log.info("ip discovery: {}:17971", PUBLIC)
    log.info("again {}", PUBLIC)
    log.info("server {}", OTHER)
    log.info("bound to {}", ("10.0.0.20", 56641))
    log.info("peer 2001:db8::1 and ::1")
    text = written(file)
    for address in (PUBLIC, OTHER, "10.0.0.20", "2001:db8::1"):
        assert address not in text
    lines = text.splitlines()
    first = next(line for line in lines if "ip discovery" in line)
    again = next(line for line in lines if "again" in line)
    tag = first.split("ip discovery: ")[1].split(":17971")[0]
    assert tag.startswith("[ip ") and tag in again
    assert tag not in next(line for line in lines if "server" in line)
    assert ":17971" in first, "the port is not an address"


def test_an_ipv4_mapped_address_is_one_tag_the_same_as_the_plain_address(configured):
    file = configured("DEBUG")
    get_logger("t").info("plain {} mapped ::ffff:{}", PUBLIC, PUBLIC)
    line = written(file)
    assert PUBLIC not in line and "ffff" not in line
    tags = re.findall(r"\[ip [0-9a-f]+\]", line)
    assert len(tags) == 2 and tags[0] == tags[1]


def test_an_address_that_starts_with_a_double_colon_is_masked(configured):
    file = configured("DEBUG")
    get_logger("t").info("peer ::2001:db8:7 and a :: b and std::string")
    text = written(file)
    assert "::2001:db8:7" not in text
    assert "a :: b" in text and "std::string" in text


def test_a_mapped_loopback_is_kept_like_the_plain_one(configured):
    file = configured("DEBUG")
    get_logger("t").info("on ::ffff:127.0.0.1 and ::1")
    assert "::ffff:127.0.0.1 and ::1" in written(file)


def test_no_public_ipv4_address_reaches_the_log_and_the_same_one_has_one_tag(
    configured,
):
    file = configured("DEBUG")
    seen: list[ipaddress.IPv4Address] = []

    @settings(max_examples=60)
    @given(st.ip_addresses(v=4).filter(lambda ip: ip.is_global))
    def log_one(ip: ipaddress.IPv4Address) -> None:
        seen.append(ip)
        get_logger("t").info("peer {} then {}", ip, ip)

    log_one()
    lines = written(file).splitlines()
    assert len(lines) == len(seen)
    for ip, line in zip(seen, lines, strict=True):
        assert str(ip) not in line
        tags = re.findall(r"\[ip [0-9a-f]+\]", line)
        assert len(tags) == 2 and tags[0] == tags[1]


def test_loopback_times_and_versions_are_left_alone(configured):
    file = configured("DEBUG")
    get_logger("t").info(
        "on 127.0.0.1:8080 and ::1 at 11:21:07.104, python 3.12.12, aiohttp 3.9.0"
    )
    text = written(file)
    for kept in ("127.0.0.1:8080", "::1", "11:21:07.104", "3.12.12", "3.9.0"):
        assert kept in text


def test_addresses_can_be_kept_when_diagnosing_the_network(configured):
    file = configured("DEBUG", show_addresses=True)
    get_logger("t").info("peer {}", PUBLIC)
    assert PUBLIC in written(file)


def test_a_callback_that_kept_the_first_items_context_names_the_item_playing_now(
    configured,
):
    file = configured("DEBUG")
    log = get_logger("t")
    captured = []
    with playing(item="First", item_id="q1", channel="9"):
        captured.append(contextvars.copy_context())
    with playing(item="Second", item_id="q2", channel="9"):
        captured[0].run(log.info, "from the old socket")
        log.info("direct")
    captured[0].run(log.info, "after everything")
    lines = written(file).splitlines()
    old = next(line for line in lines if "old socket" in line)
    direct = next(line for line in lines if "direct" in line)
    after = next(line for line in lines if "after everything" in line)
    assert "item='Second'" in old and "item_id='q2'" in old and "First" not in old
    assert "item='Second'" in direct
    assert "item=" not in after, "nothing is playing, so no item is named"
    assert "play_token" not in old


def test_while_private_the_item_and_command_arguments_are_hidden(configured):
    from strawberry_remote.player.commands import command

    @command
    def enqueue(url: str) -> None:
        return None

    file = configured("DEBUG")
    log = get_logger("t")
    try:
        set_private(True)
        with context(item="Secret Film", item_id="q1"):
            log.info("inside")
        enqueue("https://example.com/secret-path")
    finally:
        set_private(False)
    with context(item="Open Film"):
        log.info("not private")
    text = written(file)
    assert "Secret Film" not in text and "secret-path" not in text
    assert "(private)" in text and "enqueue (arguments hidden)" in text
    assert "Open Film" in text


def test_no_link_secret_reaches_the_log(configured):
    """Passwords, signed queries and magnet trackers stay out of every line."""
    from .test_privacy import MAGNET, SIGNED, clean

    file = configured("DEBUG")
    log = get_logger("t")
    log.info("opening {}", SIGNED)
    log.warning("torrent {} failed", MAGNET)
    with logger.contextualize(source=SIGNED):
        log.info("with a field")
    text = written(file)
    assert "cdn.example.com" in text
    assert clean(text), text
