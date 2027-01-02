//! The node over real HTTP and WebSocket on 127.0.0.1 (random port), with the fake engine.

use std::net::SocketAddr;
use std::sync::Arc;
use std::time::Duration;

use futures_util::StreamExt;
use reqwest::{Method, StatusCode};
use serde_json::{Value, json};
use straw_node::fake::FakeEngine;
use straw_node::{Node, NodeConfig};
use straw_protocol::{ErrorBody, Event, Player, ServerMessage, TrackEndReason};
use tokio::net::TcpStream;
use tokio_tungstenite::tungstenite::client::IntoClientRequest;
use tokio_tungstenite::tungstenite::{Error as WsError, Message};
use tokio_tungstenite::{MaybeTlsStream, WebSocketStream};
use tokio_util::sync::CancellationToken;

const PASSWORD: &str = "test-password";
const GUILD: &str = "1001";
const WAIT: Duration = Duration::from_secs(5);

struct Harness {
    addr: SocketAddr,
    http: reqwest::Client,
    cancel: CancellationToken,
}

impl Drop for Harness {
    fn drop(&mut self) {
        self.cancel.cancel();
    }
}

async fn start() -> Harness {
    let mut config = NodeConfig::new(PASSWORD, "test");
    config.bind = "127.0.0.1:0".parse().unwrap();
    config.player_update_interval = Duration::from_millis(200);
    config.stats_interval = Duration::from_millis(400);
    let bound = Node::new(config).bind().await.expect("binds loopback");
    let addr = bound.local_addr().unwrap();
    let cancel = CancellationToken::new();
    tokio::spawn(bound.serve(Arc::new(FakeEngine::new()), cancel.clone()));
    Harness { addr, http: reqwest::Client::new(), cancel }
}

struct Ws {
    stream: WebSocketStream<MaybeTlsStream<TcpStream>>,
    session: String,
    resumed: bool,
}

impl Harness {
    async fn try_connect(&self, password: &str, session: Option<&str>) -> Result<Ws, WsError> {
        let mut request = format!("ws://{}/v1/websocket", self.addr).into_client_request().unwrap();
        let headers = request.headers_mut();
        headers.insert("Authorization", password.parse().unwrap());
        headers.insert("User-Id", "42".parse().unwrap());
        headers.insert("Client-Name", "strawberry-link/test".parse().unwrap());
        if let Some(session) = session {
            headers.insert("Session-Id", session.parse().unwrap());
        }
        let (stream, _) = tokio_tungstenite::connect_async(request).await?;
        let mut ws = Ws { stream, session: String::new(), resumed: false };
        let ServerMessage::Ready(ready) = ws.next().await else { panic!("first message must be ready") };
        assert_eq!(ready.version, "1");
        ws.session = ready.session_id.0;
        ws.resumed = ready.resumed;
        Ok(ws)
    }

    async fn connect(&self) -> Ws {
        self.try_connect(PASSWORD, None).await.expect("connects")
    }

    async fn call(&self, method: Method, path: &str, body: Option<Value>) -> (StatusCode, Value) {
        let mut request = self.http.request(method, format!("http://{}{path}", self.addr));
        request = request.header("Authorization", PASSWORD);
        if let Some(body) = body {
            request = request.json(&body);
        }
        let response = request.send().await.expect("request");
        let status = response.status();
        let text = response.text().await.unwrap();
        (status, if text.is_empty() { Value::Null } else { serde_json::from_str(&text).unwrap() })
    }

    async fn update(&self, session: &str, body: Value) -> (StatusCode, Value) {
        self.call(Method::PATCH, &format!("/v1/sessions/{session}/players/{GUILD}"), Some(body)).await
    }

    async fn play(&self, session: &str, url: &str) -> Player {
        let (status, body) = self.update(session, json!({"voice": voice(), "track": track("t", url)})).await;
        assert_eq!(status, StatusCode::OK, "{body}");
        serde_json::from_value(body).unwrap()
    }

    async fn player(&self, session: &str) -> (StatusCode, Value) {
        self.call(Method::GET, &format!("/v1/sessions/{session}/players/{GUILD}"), None).await
    }
}

impl Ws {
    async fn next(&mut self) -> ServerMessage {
        loop {
            let message = tokio::time::timeout(WAIT, self.stream.next()).await.expect("message in time");
            match message.expect("socket open").expect("socket ok") {
                Message::Text(text) => return serde_json::from_str(&text).expect("a protocol message"),
                Message::Close(_) => panic!("socket closed"),
                _ => {}
            }
        }
    }

    /// The first event matching `pred`, skipping everything else.
    async fn event(&mut self, pred: impl Fn(&Event) -> bool) -> Event {
        loop {
            if let ServerMessage::Event(e) = self.next().await
                && pred(&e.event)
            {
                return e.event;
            }
        }
    }

    /// The next `playerUpdate` whose state matches `pred`.
    async fn update(&mut self, pred: impl Fn(&straw_protocol::PlayerState) -> bool) -> straw_protocol::PlayerState {
        loop {
            if let ServerMessage::PlayerUpdate(u) = self.next().await
                && pred(&u.state)
            {
                return u.state;
            }
        }
    }
}

fn voice() -> Value {
    json!({"token": "voice-token", "endpoint": "voice.example.invalid", "sessionId": "vs", "channelId": "7"})
}

fn stream() -> Value {
    json!({"streamKey": "guild:1001:7:42", "rtcServerId": "9", "token": "stream-token",
           "endpoint": "rtc.example.invalid", "codec": "H264", "videoExtension": true, "rtx": true, "mode": "go_live"})
}

fn track(id: &str, url: &str) -> Value {
    json!({"kind": "media", "id": id, "url": url, "resourceId": format!("res-{id}")})
}

fn is_end(reason: TrackEndReason, id: &'static str) -> impl Fn(&Event) -> bool {
    move |e| matches!(e, Event::TrackEnd(t) if t.reason == reason && t.track.id == id)
}

#[tokio::test]
async fn rejects_missing_or_wrong_password() {
    let h = start().await;
    let url = format!("http://{}/v1/info", h.addr);
    let response = h.http.get(&url).send().await.unwrap();
    assert_eq!(response.status(), StatusCode::UNAUTHORIZED);
    let body: ErrorBody = response.json().await.unwrap();
    assert_eq!((body.status, body.path.as_str(), body.error.as_str()), (401, "/v1/info", "Unauthorized"));
    let wrong = h.http.get(&url).header("Authorization", "nope").send().await.unwrap();
    assert_eq!(wrong.status(), StatusCode::UNAUTHORIZED);
    match h.try_connect("nope", None).await {
        Err(WsError::Http(response)) => assert_eq!(response.status(), StatusCode::UNAUTHORIZED),
        other => panic!("expected a 401 handshake, got {:?}", other.map(|w| w.session)),
    }
}

#[tokio::test]
async fn info_stats_and_ready() {
    let h = start().await;
    let (status, info) = h.call(Method::GET, "/v1/info", None).await;
    assert_eq!(status, StatusCode::OK);
    assert_eq!((info["version"].as_str(), info["build"].as_str()), (Some("1"), Some("test")));
    let mut ws = h.connect().await;
    assert!(!ws.resumed && !ws.session.is_empty());
    h.play(&ws.session, "fake://seconds/100").await;
    let (_, stats) = h.call(Method::GET, "/v1/stats", None).await;
    assert_eq!((stats["players"].as_u64(), stats["playingPlayers"].as_u64()), (Some(1), Some(1)));
    loop {
        if let ServerMessage::Stats(s) = ws.next().await {
            assert_eq!(s.players, 1);
            break;
        }
    }
}

#[tokio::test]
async fn plays_to_the_end() {
    let h = start().await;
    let mut ws = h.connect().await;
    let player = h.play(&ws.session, "fake://seconds/0.8").await;
    assert_eq!(player.track.as_ref().map(|t| t.id.as_str()), Some("t"));
    assert!(player.voice.connected && player.state.connected);
    assert!(
        matches!(ws.event(|_| true).await, Event::TrackStart(t) if t.track.id == "t" && t.track.duration == Some(0.8))
    );
    let first = ws.update(|s| s.position > 0.05 && !s.finished).await.position;
    let later = ws.update(|s| s.position > first).await.position;
    assert!(later > first);
    ws.event(is_end(TrackEndReason::Finished, "t")).await;
    assert!(matches!(ws.event(|_| true).await, Event::ResourceReleased(r) if r.resource_id == "res-t"));
    let (_, body) = h.player(&ws.session).await;
    assert_eq!(body["state"]["finished"], true);
}

#[tokio::test]
async fn replaces_and_honours_no_replace() {
    let h = start().await;
    let mut ws = h.connect().await;
    h.play(&ws.session, "fake://seconds/100").await;
    let (status, _) = h.update(&ws.session, json!({"track": track("b", "fake://seconds/100")})).await;
    assert_eq!(status, StatusCode::OK);
    ws.event(is_end(TrackEndReason::Replaced, "t")).await;
    assert!(matches!(ws.event(|e| matches!(e, Event::TrackStart(_))).await, Event::TrackStart(t) if t.track.id == "b"));
    let path = format!("/v1/sessions/{}/players/{GUILD}?noReplace=true", ws.session);
    let (_, body) = h.call(Method::PATCH, &path, Some(json!({"track": track("c", "fake://seconds/1")}))).await;
    assert_eq!(body["track"]["id"], "b", "noReplace keeps the playing track");
    let (_, body) = h.update(&ws.session, json!({"track": null})).await;
    assert_eq!(body["track"], Value::Null);
    ws.event(is_end(TrackEndReason::Stopped, "b")).await;
}

#[tokio::test]
async fn seeks() {
    let h = start().await;
    let mut ws = h.connect().await;
    h.play(&ws.session, "fake://seconds/100").await;
    let (status, body) = h.update(&ws.session, json!({"position": 30.0})).await;
    assert_eq!(status, StatusCode::OK);
    let position = body["state"]["position"].as_f64().unwrap();
    assert!((30.0..30.2).contains(&position), "{position}");
    assert_eq!(body["state"]["seeking"], true);
    let settled = ws.update(|s| !s.seeking && s.position >= 30.0).await;
    assert!(settled.position < 31.0);
}

#[tokio::test]
async fn pauses_and_resumes() {
    let h = start().await;
    let ws = h.connect().await;
    h.play(&ws.session, "fake://seconds/100").await;
    let (_, body) = h.update(&ws.session, json!({"paused": true})).await;
    let paused_at = body["state"]["position"].as_f64().unwrap();
    assert_eq!(body["state"]["paused"], true);
    tokio::time::sleep(Duration::from_millis(300)).await;
    let (_, body) = h.player(&ws.session).await;
    assert!((body["state"]["position"].as_f64().unwrap() - paused_at).abs() < 1e-9, "paused position holds");
    h.update(&ws.session, json!({"paused": false})).await;
    tokio::time::sleep(Duration::from_millis(300)).await;
    let (_, body) = h.player(&ws.session).await;
    assert!(body["state"]["position"].as_f64().unwrap() > paused_at + 0.2);
}

#[tokio::test]
async fn stalls_and_unstalls_keeping_position() {
    let h = start().await;
    let ws = h.connect().await;
    h.play(&ws.session, "fake://seconds/100").await;
    let slate = json!({"kind": "image", "id": "slate", "url": "/slates/stall.png", "loop": true});
    let (status, body) = h.update(&ws.session, json!({"stall": slate})).await;
    assert_eq!(status, StatusCode::OK);
    assert_eq!(body["state"]["stalled"], true);
    let held = body["state"]["position"].as_f64().unwrap();
    tokio::time::sleep(Duration::from_millis(300)).await;
    let (_, body) = h.player(&ws.session).await;
    assert!((body["state"]["position"].as_f64().unwrap() - held).abs() < 1e-9);
    assert_eq!(body["track"]["id"], "t", "the track stays while stalled");
    let (_, body) = h.update(&ws.session, json!({"stall": null})).await;
    assert_eq!(body["state"]["stalled"], false);
    tokio::time::sleep(Duration::from_millis(300)).await;
    let (_, body) = h.player(&ws.session).await;
    let resumed = body["state"]["position"].as_f64().unwrap();
    assert!(resumed > held + 0.2 && resumed < held + 1.0, "resumes from the held position: {held} → {resumed}");
}

#[tokio::test]
async fn skips_and_refreshes() {
    let h = start().await;
    let ws = h.connect().await;
    let base = format!("/v1/sessions/{}/players/{GUILD}", ws.session);
    let (_, body) = h.update(&ws.session, json!({"voice": voice()})).await;
    assert_eq!(body["track"], Value::Null);
    let (status, body) = h.call(Method::POST, &format!("{base}/refresh"), None).await;
    assert_eq!((status, &body), (StatusCode::OK, &json!({"position": null})));
    let (status, _) = h.call(Method::POST, &format!("{base}/skip"), Some(json!({"seconds": 5.0}))).await;
    assert_eq!(status, StatusCode::BAD_REQUEST, "nothing to skip in");

    h.play(&ws.session, "fake://seconds/100").await;
    let (status, body) = h.call(Method::POST, &format!("{base}/skip"), Some(json!({"seconds": 10.0}))).await;
    assert_eq!(status, StatusCode::OK);
    let position = body["position"].as_f64().unwrap();
    assert!((10.0..10.5).contains(&position), "{position}");
    let (_, body) = h.call(Method::POST, &format!("{base}/skip"), Some(json!({"seconds": -60.0}))).await;
    assert!(body["position"].as_f64().unwrap().abs() < 1e-9, "clamped at the start");
    let (status, body) = h.call(Method::POST, &format!("{base}/refresh"), None).await;
    assert_eq!(status, StatusCode::OK);
    assert!(body["position"].as_f64().unwrap() < 1.0);
}

#[tokio::test]
async fn deletes_a_player() {
    let h = start().await;
    let mut ws = h.connect().await;
    h.play(&ws.session, "fake://seconds/100").await;
    let path = format!("/v1/sessions/{}/players/{GUILD}", ws.session);
    let (status, _) = h.call(Method::DELETE, &path, None).await;
    assert_eq!(status, StatusCode::NO_CONTENT);
    ws.event(is_end(TrackEndReason::Cleanup, "t")).await;
    assert_eq!(h.player(&ws.session).await.0, StatusCode::NOT_FOUND);
    let (_, list) = h.call(Method::GET, &format!("/v1/sessions/{}/players", ws.session), None).await;
    assert_eq!(list, json!([]));
    assert_eq!(h.call(Method::DELETE, &path, None).await.0, StatusCode::NO_CONTENT, "delete is idempotent");
}

#[tokio::test]
async fn load_failure_and_preview() {
    let h = start().await;
    let mut ws = h.connect().await;
    h.play(&ws.session, "fake://fail").await;
    assert!(matches!(ws.event(|_| true).await, Event::TrackException(t) if t.track.id == "t"));
    ws.event(is_end(TrackEndReason::LoadFailed, "t")).await;

    let path = format!("/v1/sessions/{}/players/{GUILD}/preview", ws.session);
    assert_eq!(h.call(Method::GET, &path, None).await.0, StatusCode::NOT_FOUND);
    let (status, body) = h
        .update(&ws.session, json!({"stream": stream(), "preview": true, "track": track("v", "fake://seconds/9")}))
        .await;
    assert_eq!(status, StatusCode::OK, "{body}");
    assert_eq!((body["stream"]["connected"].as_bool(), body["state"]["codec"].as_str()), (Some(true), Some("H264")));
    let response =
        h.http.get(format!("http://{}{path}", h.addr)).header("Authorization", PASSWORD).send().await.unwrap();
    assert_eq!(response.status(), StatusCode::OK);
    assert_eq!(response.headers()["content-type"], "image/jpeg");
    assert!(response.bytes().await.unwrap().starts_with(&[0xFF, 0xD8]));
}

#[tokio::test]
async fn resumes_within_timeout() {
    let h = start().await;
    let ws = h.connect().await;
    let session = ws.session.clone();
    let (status, body) =
        h.call(Method::PATCH, &format!("/v1/sessions/{session}"), Some(json!({"resuming": true, "timeout": 5}))).await;
    assert_eq!((status, &body), (StatusCode::OK, &json!({"resuming": true, "timeout": 5.0})));
    h.play(&session, "fake://seconds/100").await;
    drop(ws);
    tokio::time::sleep(Duration::from_millis(300)).await;
    // While away: a lifecycle event to be replayed.
    h.update(&session, json!({"track": track("b", "fake://seconds/100")})).await;

    let mut ws = h.try_connect(PASSWORD, Some(&session)).await.unwrap();
    assert!(ws.resumed && ws.session == session);
    ws.event(is_end(TrackEndReason::Replaced, "t")).await;
    assert!(matches!(ws.event(|e| matches!(e, Event::TrackStart(_))).await, Event::TrackStart(t) if t.track.id == "b"));
    let (status, body) = h.player(&session).await;
    assert_eq!((status, body["track"]["id"].as_str()), (StatusCode::OK, Some("b")), "the player survived");
}

#[tokio::test]
async fn resume_after_timeout_gets_a_new_session() {
    let h = start().await;
    let ws = h.connect().await;
    let session = ws.session.clone();
    h.call(Method::PATCH, &format!("/v1/sessions/{session}"), Some(json!({"resuming": true, "timeout": 0.2}))).await;
    h.play(&session, "fake://seconds/100").await;
    drop(ws);
    tokio::time::sleep(Duration::from_millis(800)).await;
    let (status, body) = h.player(&session).await;
    assert_eq!(status, StatusCode::NOT_FOUND, "{body}");
    let ws = h.try_connect(PASSWORD, Some(&session)).await.unwrap();
    assert!(!ws.resumed && ws.session != session);
    let (_, list) = h.call(Method::GET, &format!("/v1/sessions/{}/players", ws.session), None).await;
    assert_eq!(list, json!([]), "the players are gone");
}

#[tokio::test]
async fn without_resuming_a_dropped_socket_ends_the_session() {
    let h = start().await;
    let ws = h.connect().await;
    let session = ws.session.clone();
    h.play(&session, "fake://seconds/100").await;
    drop(ws);
    let mut gone = false;
    for _ in 0..50 {
        if h.player(&session).await.0 == StatusCode::NOT_FOUND {
            gone = true;
            break;
        }
        tokio::time::sleep(Duration::from_millis(20)).await;
    }
    assert!(gone);
}

#[tokio::test]
async fn not_found_and_bad_request_bodies() {
    let h = start().await;
    let ws = h.connect().await;
    let s = &ws.session;
    let (status, body) = h.call(Method::GET, "/v1/sessions/nope/players", None).await;
    assert_eq!(status, StatusCode::NOT_FOUND);
    let body: ErrorBody = serde_json::from_value(body).unwrap();
    assert_eq!(
        (body.status, body.message.as_str(), body.path.as_str()),
        (404, "Session not found", "/v1/sessions/nope/players")
    );
    assert_eq!(h.player(s).await.0, StatusCode::NOT_FOUND);
    assert_eq!(h.call(Method::GET, "/v1/nothing", None).await.0, StatusCode::NOT_FOUND);
    assert_eq!(h.update("nope", json!({})).await.0, StatusCode::NOT_FOUND);

    for bad in [
        json!({"pause": true}),
        json!({"position": -1.0}),
        json!({"track": {"kind": "media", "id": "x"}}),
        json!({"stream": stream()}),
        json!({"position": 5.0}),
        json!({"plan": {"width": 0, "height": 720, "fps": 30, "bitrate": 1}}),
        json!({"subtitles": {"data": "aGk=", "format": "srt"}}),
        json!({"subtitles": {"data": "aGk="}}),
        json!({"subtitles": {"format": "srt"}}),
        json!({"subtitles": {"stream": 2, "data": "aGk=", "format": "srt"}}),
        json!({"subtitles": {}}),
        json!({"track": track("x", "fake://seconds/1"), "subtitles": null}),
    ] {
        let (status, body) = h.update(s, bad.clone()).await;
        assert_eq!(status, StatusCode::BAD_REQUEST, "{bad}");
        let body: ErrorBody = serde_json::from_value(body).unwrap();
        assert_eq!((body.status, body.error.as_str()), (400, "Bad Request"));
        assert!(body.path.ends_with(GUILD) && !body.message.is_empty());
    }
    let (status, _) =
        h.call(Method::PATCH, &format!("/v1/sessions/{s}"), Some(json!({"resuming": true, "timeout": -1}))).await;
    assert_eq!(status, StatusCode::BAD_REQUEST);
    let response = h
        .http
        .patch(format!("http://{}/v1/sessions/{s}/players/{GUILD}", h.addr))
        .header("Authorization", PASSWORD)
        .header("Content-Type", "application/json")
        .body("{not json")
        .send()
        .await
        .unwrap();
    assert_eq!(response.status(), StatusCode::BAD_REQUEST);
}

#[tokio::test]
async fn beyond_loopback_only_when_told() {
    let mut config = NodeConfig::new("pw", "test");
    config.bind = "0.0.0.0:0".parse().unwrap();
    let refused = Node::new(config.clone()).bind().await;
    assert!(matches!(refused, Err(straw_node::NodeError::NotLoopback(_))), "plaintext stays on loopback by default");
    config.allow_remote = true;
    assert!(Node::new(config).bind().await.is_ok());
}

#[tokio::test]
async fn media_routes() {
    let h = start().await;
    for path in ["/v1/probe", "/v1/still"] {
        let url = format!("http://{}{path}", h.addr);
        let body = if path.ends_with("still") { json!({"url":"clip","at":0}) } else { json!({"url":"clip"}) };
        assert_eq!(h.http.post(&url).json(&body).send().await.unwrap().status(), StatusCode::UNAUTHORIZED);
        let res = h.http.post(&url).header("Authorization", PASSWORD).json(&body).send().await.unwrap();
        assert_eq!(res.status(), StatusCode::OK);
        if path.ends_with("still") {
            assert_eq!(res.headers()["content-type"], "image/jpeg");
            assert_eq!(res.bytes().await.unwrap().as_ref(), [255, 216, 255, 217]);
        } else {
            assert_eq!(res.json::<Value>().await.unwrap()["video"]["codec"], "h264");
        }
        let mut empty = body;
        empty["url"] = json!("");
        assert_eq!(h.call(Method::POST, path, Some(empty)).await.0, StatusCode::BAD_REQUEST);
    }
    for body in
        [json!({"url":"x","at":-1}), json!({"url":"x","at":0,"maxWidth":15}), json!({"url":"x","at":0,"maxWidth":1921})]
    {
        assert_eq!(h.call(Method::POST, "/v1/still", Some(body)).await.0, StatusCode::BAD_REQUEST);
    }
}
