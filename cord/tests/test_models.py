"""Cord's protocol models: every server message parses, requests send what was given."""

import pytest
from pydantic import ValidationError

from strawberry_cord.models import (
    SERVER_MESSAGE,
    ConnectionLostEvent,
    Draining,
    KeyframeRequestedEvent,
    Ready,
    ResourceReleasedEvent,
    SessionPatch,
    SessionUpdate,
    StatsMessage,
    StreamServerInfo,
    SubtitlesFailedEvent,
    TrackEndEvent,
    TrackExceptionEvent,
    TrackRequest,
    TrackStartEvent,
    TrackStuckEvent,
    VoiceServerInfo,
    WebSocketClosedEvent,
)
from strawberry_cord_testing.straw_player import state

TRACK = {"id": "t1", "title": "A", "live": False, "duration": 12.5}


@pytest.mark.parametrize(
    ("raw", "kind"),
    [
        ({"op": "ready", "resumed": False, "version": "2", "sessions": []}, Ready),
        ({"op": "draining", "leftMs": 30000}, Draining),
        ({"op": "sessionUpdate", "sessionId": "1", "state": state()}, SessionUpdate),
        (
            {
                "op": "stats",
                "sessions": 1,
                "streams": [{"sessionId": "1", "framesSent": 3}],
            },
            StatsMessage,
        ),
        (
            {
                "op": "event",
                "sessionId": "1",
                "type": "TrackStartEvent",
                "track": TRACK,
            },
            TrackStartEvent,
        ),
        (
            {
                "op": "event",
                "sessionId": "1",
                "type": "TrackEndEvent",
                "track": TRACK,
                "reason": "finished",
            },
            TrackEndEvent,
        ),
        (
            {
                "op": "event",
                "sessionId": "1",
                "type": "TrackExceptionEvent",
                "track": TRACK,
                "exception": {"message": "m", "severity": "fault", "cause": "c"},
            },
            TrackExceptionEvent,
        ),
        (
            {
                "op": "event",
                "sessionId": "1",
                "type": "TrackStuckEvent",
                "track": TRACK,
                "thresholdMs": 5000,
            },
            TrackStuckEvent,
        ),
        (
            {
                "op": "event",
                "sessionId": "1",
                "type": "SubtitlesFailedEvent",
                "track": TRACK,
                "reason": "r",
            },
            SubtitlesFailedEvent,
        ),
        (
            {
                "op": "event",
                "sessionId": "1",
                "type": "WebSocketClosedEvent",
                "code": 4006,
                "reason": "r",
                "byRemote": True,
                "connection": "stream",
            },
            WebSocketClosedEvent,
        ),
        (
            {
                "op": "event",
                "sessionId": "1",
                "type": "ConnectionLostEvent",
                "connection": "voice",
            },
            ConnectionLostEvent,
        ),
        (
            {
                "op": "event",
                "sessionId": "1",
                "type": "ResourceReleasedEvent",
                "resourceId": "slate-1",
            },
            ResourceReleasedEvent,
        ),
        (
            {"op": "event", "sessionId": "1", "type": "KeyframeRequestedEvent"},
            KeyframeRequestedEvent,
        ),
    ],
)
def test_every_server_message_parses_to_its_model(raw, kind):
    assert isinstance(SERVER_MESSAGE.validate_python(raw), kind)


def test_state_fields_arrive_in_snake_case():
    update = SERVER_MESSAGE.validate_python(
        {
            "op": "sessionUpdate",
            "sessionId": "9",
            "state": state(bufferedUntil=4.5, bufferBytes=[100, 2.5], codec="VP9"),
        }
    )
    assert isinstance(update, SessionUpdate)
    assert update.session_id == "9"
    assert update.state.buffered_until == 4.5
    assert update.state.buffer_bytes == (100, 2.5)
    assert update.state.codec == "VP9"


def test_unknown_ops_and_event_types_are_refused():
    with pytest.raises(ValidationError):
        SERVER_MESSAGE.validate_python({"op": "nope"})
    with pytest.raises(ValidationError):
        SERVER_MESSAGE.validate_python(
            {"op": "event", "sessionId": "1", "type": "Nope"}
        )


def test_a_patch_sends_only_what_was_given_and_null_means_stop():
    assert SessionPatch(position=3.0).wire() == {"position": 3.0}
    assert SessionPatch(track=None).wire() == {"track": None}
    assert SessionPatch(stall=None, paused=False).wire() == {
        "stall": None,
        "paused": False,
    }


def test_a_track_request_is_camel_case_on_the_wire():
    body = TrackRequest(
        kind="media",
        id="t",
        url="https://media.test/a",
        headers=(("Cookie", "x"),),
        audio_url="https://media.test/b",
        resource_id="r",
    ).wire()
    assert body == {
        "kind": "media",
        "id": "t",
        "url": "https://media.test/a",
        "headers": [["Cookie", "x"]],
        "audioUrl": "https://media.test/b",
        "resourceId": "r",
    }


def test_secrets_and_addresses_stay_out_of_repr():
    track = TrackRequest(
        kind="media",
        id="t",
        url="https://media.test/a?sig=1",
        headers=(("Cookie", "secret"),),
        audio_url="https://media.test/b",
    )
    voice = VoiceServerInfo(
        user_id="u",
        server_id="g",
        token="voice-secret",
        endpoint="e",
        session_id="sess-secret",
        channel_id="c",
    )
    stream = StreamServerInfo(
        stream_key="k", rtc_server_id="r", token="stream-secret", endpoint="e"
    )
    text = repr(track) + repr(voice) + repr(stream)
    for secret in ("sig=1", "secret", "media.test"):
        assert secret not in text


def test_a_patch_sends_servers_and_plan_whole_but_tracks_sparse():
    stream = StreamServerInfo(
        stream_key="k", rtc_server_id="5", token="t", endpoint="e"
    )
    track = TrackRequest(kind="media", id="t", url="u", live=True)
    body = SessionPatch(stream=stream, track=track).wire()
    assert body["stream"] == {
        "streamKey": "k",
        "rtcServerId": "5",
        "token": "t",
        "endpoint": "e",
        "codec": "H264",
        "videoExtension": True,
        "rtx": False,
        "mode": "go_live",
    }
    # Left out, so the player picks the live default (edge) itself.
    assert body["track"] == {"kind": "media", "id": "t", "url": "u", "live": True}
    assert "voice" not in body
