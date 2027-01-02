//! Every message round-trips through its literal JSON, with the exact wire names.

use serde::Serialize;
use serde::de::DeserializeOwned;
use serde_json::{Value, json};
use straw_protocol::{
    ErrorBody, Event, GuildId, Info, Latency, Player, PlayerUpdate, PlayerUpdateQuery, RefreshResponse, ServerMessage,
    SessionInfo, SessionUpdate, SkipRequest, SkipResponse, Stats, TrackEndReason, TrackKind, TrackRequest, VideoCodec,
};

/// Parses `literal`, checks it serializes back to the same JSON, and returns the value.
fn roundtrip<T: Serialize + DeserializeOwned + std::fmt::Debug + PartialEq>(literal: &Value) -> T {
    let parsed: T = serde_json::from_value(literal.clone()).expect("parses");
    let back = serde_json::to_value(&parsed).expect("serializes");
    assert_eq!(&back, literal, "re-serialized JSON differs");
    let again: T = serde_json::from_value(back).expect("parses again");
    assert_eq!(again, parsed);
    parsed
}

fn state_json() -> Value {
    json!({
        "time": 1_767_312_000_000_u64, "position": 12.5, "duration": 180.0, "paused": false,
        "started": true, "seeking": false, "seekable": true, "stalled": false,
        "bufferedUntil": 30.0, "bufferBytes": [1_048_576, 17.5], "bufferComplete": false,
        "finished": false, "connected": true, "ping": 42, "codec": "H264", "route": "vaapi-h264"
    })
}

fn track_info_json() -> Value {
    json!({"id": "t1", "title": "A title", "live": false, "duration": 180.0})
}

#[test]
fn ready() {
    let m: ServerMessage = roundtrip(&json!({"op": "ready", "resumed": false, "sessionId": "abc", "version": "1"}));
    assert!(matches!(m, ServerMessage::Ready(r) if r.session_id.as_str() == "abc" && !r.resumed));
}

#[test]
fn player_update_message() {
    let m: ServerMessage = roundtrip(&json!({"op": "playerUpdate", "guildId": "42", "state": state_json()}));
    let ServerMessage::PlayerUpdate(u) = m else { panic!("wrong op") };
    assert_eq!(u.state.codec, Some(VideoCodec::H264));
    assert_eq!(u.state.buffer_bytes, Some((1_048_576, 17.5)));
}

#[test]
fn player_state_nulls_are_explicit() {
    let idle = straw_protocol::PlayerState::idle(5);
    let v = serde_json::to_value(&idle).unwrap();
    for key in ["duration", "bufferedUntil", "bufferBytes", "codec", "route"] {
        assert_eq!(v[key], Value::Null, "{key} must be present as null");
    }
    assert_eq!(v["ping"], -1);
}

fn stats_json() -> Value {
    json!({
        "players": 2, "playingPlayers": 1, "uptimeMs": 123_456,
        "cpu": {"cores": 4, "processLoad": 0.25, "perCore": [0.5, 0.125, 0.0, 1.0]},
        "memory": {"rssBytes": 104_857_600},
        "streams": [{"guildId": "42", "framesSent": 1800, "framesDropped": 3, "audioSent": 1500,
                     "bitrate": 4_000_000, "fps": 30.0, "nacks": 7, "rtx": 6, "plis": 1,
                     "lagMs": 12.5, "slips": 0, "route": null}]
    })
}

#[test]
fn stats_message_and_body() {
    let mut msg = stats_json();
    msg["op"] = json!("stats");
    let m: ServerMessage = roundtrip(&msg);
    assert!(matches!(m, ServerMessage::Stats(s) if s.playing_players == 1));
    let s: Stats = roundtrip(&stats_json());
    assert_eq!(s.streams[0].guild_id, GuildId::from("42"));
}

fn event(fields: &Value) -> Event {
    let mut msg = json!({"op": "event", "guildId": "42"});
    for (k, v) in fields.as_object().unwrap() {
        msg[k] = v.clone();
    }
    let ServerMessage::Event(e) = roundtrip::<ServerMessage>(&msg) else { panic!("wrong op") };
    assert_eq!(e.guild_id.as_str(), "42");
    e.event
}

#[test]
fn track_start_event() {
    let e = event(&json!({"type": "TrackStartEvent", "track": track_info_json()}));
    assert!(matches!(e, Event::TrackStart(t) if t.track.id == "t1"));
}

#[test]
fn track_end_event_every_reason() {
    for (name, reason) in [
        ("finished", TrackEndReason::Finished),
        ("loadFailed", TrackEndReason::LoadFailed),
        ("stopped", TrackEndReason::Stopped),
        ("replaced", TrackEndReason::Replaced),
        ("cleanup", TrackEndReason::Cleanup),
    ] {
        let e = event(&json!({"type": "TrackEndEvent", "track": track_info_json(), "reason": name}));
        assert!(matches!(e, Event::TrackEnd(t) if t.reason == reason));
    }
}

#[test]
fn track_exception_event() {
    for severity in ["common", "suspicious", "fault"] {
        let e = event(&json!({"type": "TrackExceptionEvent", "track": track_info_json(),
            "exception": {"message": "could not open", "severity": severity, "cause": "404"}}));
        assert!(matches!(e, Event::TrackException(_)));
    }
}

#[test]
fn track_stuck_event() {
    let e = event(&json!({"type": "TrackStuckEvent", "track": track_info_json(), "thresholdMs": 10_000}));
    assert!(matches!(e, Event::TrackStuck(t) if t.threshold_ms == 10_000));
}

#[test]
fn websocket_closed_event() {
    let e = event(&json!({"type": "WebSocketClosedEvent", "code": 4014, "reason": "disconnected",
        "byRemote": true, "connection": "stream"}));
    assert!(matches!(e, Event::WebSocketClosed(w) if w.code == 4014 && w.by_remote));
}

#[test]
fn connection_lost_event() {
    let e = event(&json!({"type": "ConnectionLostEvent", "connection": "voice"}));
    assert!(matches!(e, Event::ConnectionLost(_)));
}

#[test]
fn resource_released_event() {
    let e = event(&json!({"type": "ResourceReleasedEvent", "resourceId": "r1"}));
    assert!(matches!(e, Event::ResourceReleased(r) if r.resource_id == "r1"));
}

#[test]
fn keyframe_requested_event() {
    let e = event(&json!({"type": "KeyframeRequestedEvent"}));
    assert!(matches!(e, Event::KeyframeRequested(_)));
}

fn track_request_json() -> Value {
    json!({
        "kind": "media", "id": "t1", "title": "A title", "url": "https://media.example.com/v.mp4",
        "headers": [["User-Agent", "x"]], "audioUrl": "https://media.example.com/a.m4a",
        "audioHeaders": [["Range", "bytes=0-"]], "start": 5.0, "live": false, "latency": "relaxed",
        "loop": false, "audio": true,
        "subtitles": {"url": "https://media.example.com/s.vtt", "format": "vtt", "offset": 0.5},
        "resourceId": "r1"
    })
}

#[test]
fn track_request_full() {
    let t: TrackRequest = roundtrip(&track_request_json());
    assert_eq!(t.headers, vec![("User-Agent".to_owned(), "x".to_owned())]);
    assert_eq!(t.kind, TrackKind::Media);
}

#[test]
fn track_request_defaults() {
    let t: TrackRequest = serde_json::from_value(json!({"kind": "image", "id": "s", "url": "/slates/a.png"})).unwrap();
    assert!(t.audio, "audio defaults to true");
    assert!(!t.live && !t.looping && t.headers.is_empty() && t.start == 0.0);
    assert_eq!(t.latency(), Latency::Relaxed);
    let live: TrackRequest =
        serde_json::from_value(json!({"kind": "media", "id": "l", "url": "/x", "live": true})).unwrap();
    assert_eq!(live.latency(), Latency::Edge);
}

#[test]
fn track_request_debug_redacts_secrets() {
    let mut t: TrackRequest = serde_json::from_value(track_request_json()).unwrap();
    t.url = "https://media.example.com/v.mp4?signature=SECRET".into();
    t.headers = vec![("Cookie".into(), "SECRET".into())];
    let shown = format!("{t:?}");
    assert!(!shown.contains("SECRET") && !shown.contains("v.mp4"), "{shown}");
    assert!(shown.contains("https://media.example.com"));
}

#[test]
fn rejects_unknown_request_fields() {
    let bad = serde_json::from_value::<PlayerUpdate>(json!({"pause": true}));
    assert!(bad.is_err());
}

#[test]
fn player_update_full() {
    let body = json!({
        "voice": {"token": "tok", "endpoint": "voice.example.com", "sessionId": "vs", "channelId": "7"},
        "stream": {"streamKey": "guild:42:7:1", "rtcServerId": "9", "token": "tok", "endpoint": "rtc.example.com",
                   "codec": "H265", "videoExtension": true, "rtx": true, "mode": "go_live"},
        "plan": {"width": 1280, "height": 720, "fps": 30, "bitrate": 4_000_000},
        "track": track_request_json(),
        "position": 60.0, "paused": true,
        "stall": {"kind": "image", "id": "slate", "title": null, "url": "/slates/stall.png", "headers": [],
                  "audioUrl": null, "audioHeaders": [], "start": 0.0, "live": false, "latency": null,
                  "loop": true, "audio": false, "subtitles": null, "resourceId": null},
        "preview": true
    });
    let u: PlayerUpdate = roundtrip(&body);
    assert!(matches!(u.track, Some(Some(_))));
    let shown = format!("{u:?}");
    assert!(!shown.contains("tok\""), "tokens must be redacted: {shown}");
}

#[test]
fn player_update_null_is_not_absent() {
    let stop: PlayerUpdate = roundtrip(&json!({"track": null, "stall": null}));
    assert_eq!(stop.track, Some(None));
    assert_eq!(stop.stall, Some(None));
    let nothing: PlayerUpdate = roundtrip(&json!({}));
    assert_eq!(nothing, PlayerUpdate::default());
    let seek: PlayerUpdate = roundtrip(&json!({"position": 1.5}));
    assert_eq!(seek.track, None);
}

#[test]
fn player_update_query() {
    let q: PlayerUpdateQuery = roundtrip(&json!({"noReplace": true}));
    assert!(q.no_replace);
    assert!(!serde_json::from_value::<PlayerUpdateQuery>(json!({})).unwrap().no_replace);
}

#[test]
fn player_body() {
    let p: Player = roundtrip(&json!({
        "guildId": "42", "track": track_info_json(), "state": state_json(),
        "voice": {"connected": true, "ping": 42}, "stream": {"connected": false},
        "plan": {"width": 1920, "height": 1080, "fps": 60, "bitrate": 8_000_000}
    }));
    assert_eq!(p.plan.unwrap().fps, 60);
    let bare: Player = roundtrip(&json!({
        "guildId": "42", "track": null, "state": state_json(), "voice": {"connected": false, "ping": -1},
        "stream": null, "plan": null
    }));
    assert!(bare.track.is_none());
}

#[test]
fn info_body() {
    let i: Info = roundtrip(&json!({
        "version": "1", "build": "0.1.0", "ffmpeg": "7.1",
        "codecs": {"encode": ["H264"], "decode": ["H264", "VP9"]},
        "device": {"model": "Raspberry Pi 4 Model B", "route": null}
    }));
    assert_eq!(i.codecs.decode.len(), 2);
}

#[test]
fn session_bodies() {
    let u: SessionUpdate = roundtrip(&json!({"resuming": true, "timeout": 60.0}));
    assert_eq!(u.timeout, Some(60.0));
    let from_int: SessionUpdate = serde_json::from_value(json!({"resuming": true, "timeout": 60})).unwrap();
    assert_eq!(from_int.timeout, Some(60.0), "an integer timeout is accepted");
    let _: SessionInfo = roundtrip(&json!({"resuming": false, "timeout": 60.0}));
}

#[test]
fn skip_refresh_error_bodies() {
    let _: SkipRequest = roundtrip(&json!({"seconds": -10.0}));
    let _: SkipResponse = roundtrip(&json!({"position": 20.0}));
    let r: RefreshResponse = roundtrip(&json!({"position": null}));
    assert!(r.position.is_none());
    let _: ErrorBody = roundtrip(&json!({"timestamp": 1, "status": 400, "error": "Bad Request",
        "message": "bad", "path": "/v1/sessions/s/players/42"}));
}

#[test]
fn media_requests_redact_and_default() {
    use straw_protocol::{ProbeRequest, StillRequest};
    let mut body = json!({"url":"https://example.org/secret?secret","headers":[["X-secret","secret"]]});
    let probe: ProbeRequest = roundtrip(&body);
    body["at"] = json!(1.25);
    let still: StillRequest = serde_json::from_value(body.clone()).unwrap();
    assert_eq!(still.max_width, 640);
    body["maxWidth"] = json!(640);
    assert_eq!(still, roundtrip(&body));
    assert!(!format!("{probe:?}{still:?}").contains("secret"));
}
