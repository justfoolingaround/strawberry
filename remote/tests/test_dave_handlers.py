"""How the DAVE manager takes in an MLS commit or welcome.

Both are acknowledged against their transition, or recovered from when the
group cannot apply them.
"""

import pytest

from strawberry_remote.core.media.crypto.constants import (
    DAVE_INVALID_COMMIT_WELCOME,
    DAVE_TRANSITION_READY,
)
from strawberry_remote.core.media.crypto.dave import DaveSessionManager

TRANSITION = 7
PROTOCOL_VERSION = 1


class StubSession:
    def __init__(self, fail: bool = False) -> None:
        self.fail = fail
        self.taken: list[tuple[str, bytes]] = []

    def process_commit(self, payload: bytes) -> None:
        self._take("commit", payload)

    def process_welcome(self, payload: bytes) -> None:
        self._take("welcome", payload)

    def _take(self, kind: str, payload: bytes) -> None:
        if self.fail:
            raise ValueError("cannot apply")
        self.taken.append((kind, payload))


class Harness:
    def __init__(self, session: StubSession | None) -> None:
        self.sent: list[tuple[int, object]] = []
        self.recovered: list[int] = []
        self.checked = 0
        self.manager = DaveSessionManager(
            1, 2, lambda op, data: self.sent.append((op, data)), lambda op, data: None
        )
        self.manager.session = session
        self.manager.protocol_version = PROTOCOL_VERSION
        self.manager._recover = self.recovered.append
        self.manager._check_ready = self._count_check

    def _count_check(self) -> None:
        self.checked += 1


HANDLERS = [
    pytest.param("on_commit", "commit", id="commit"),
    pytest.param("on_welcome", "welcome", id="welcome"),
]


@pytest.mark.parametrize(("handler", "kind"), HANDLERS)
def test_a_transition_goes_to_the_session_and_is_acknowledged_and_remembered(
    handler, kind
):
    session = StubSession()
    harness = Harness(session)
    getattr(harness.manager, handler)(b"payload", TRANSITION)
    assert session.taken == [(kind, b"payload")]
    assert harness.sent == [(DAVE_TRANSITION_READY, {"transition_id": TRANSITION})]
    assert harness.manager.pending_transitions == {TRANSITION: PROTOCOL_VERSION}
    assert harness.checked == 1


@pytest.mark.parametrize("handler", [h.values[0] for h in HANDLERS])
def test_transition_zero_is_not_acknowledged_and_ends_a_reinit(handler):
    harness = Harness(StubSession())
    harness.manager.reinitializing = True
    getattr(harness.manager, handler)(b"x", 0)
    assert harness.sent == []
    assert harness.manager.reinitializing is False
    assert harness.manager.last_transition_id == 0
    assert harness.checked == 1


@pytest.mark.parametrize("handler", [h.values[0] for h in HANDLERS])
def test_a_message_the_group_cannot_apply_is_recovered_from(handler):
    harness = Harness(StubSession(fail=True))
    getattr(harness.manager, handler)(b"x", TRANSITION)
    assert harness.recovered == [TRANSITION]
    assert harness.sent == []
    assert harness.manager.pending_transitions == {}


@pytest.mark.parametrize(("handler", "kind"), HANDLERS)
def test_a_message_before_any_session_is_ignored_with_a_warning(handler, kind, logs):
    harness = Harness(None)
    getattr(harness.manager, handler)(b"x", TRANSITION)
    assert harness.sent == [] and harness.recovered == [] and harness.checked == 0
    warned = " ".join(entry.message for entry in logs.at("WARNING"))
    assert kind.capitalize() in warned and "before any session" in warned


def test_the_invalid_message_op_is_distinct_from_the_acknowledgement():
    assert DAVE_INVALID_COMMIT_WELCOME != DAVE_TRANSITION_READY
