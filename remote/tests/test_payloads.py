"""A voice payload is checked where it arrives."""

import pytest
from pydantic import ValidationError

from strawberry_remote.core.transport.payloads import (
    HelloPayload,
    ReadyPayload,
    typed_payload,
)


def test_a_good_payload_is_read():
    ready = typed_payload(
        ReadyPayload, {"ssrc": 1, "ip": "1.2.3.4", "port": 5, "streams": None}
    )
    assert ready["ssrc"] == 1 and ready.get("streams") is None


@pytest.mark.parametrize(
    ("model", "payload", "field"),
    [
        pytest.param(HelloPayload, {}, "heartbeat_interval", id="missing"),
        pytest.param(
            ReadyPayload,
            {"ssrc": 1, "ip": "x", "port": "not a number"},
            "port",
            id="mistyped",
        ),
    ],
)
def test_a_missing_or_mistyped_field_is_named(model, payload, field):
    with pytest.raises(ValidationError, match=field):
        typed_payload(model, payload)
