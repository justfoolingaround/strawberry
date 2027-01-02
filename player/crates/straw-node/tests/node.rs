//! The node over real HTTP and WebSocket on 127.0.0.1 (random port), with the fake engine.

use std::net::SocketAddr;
use std::sync::Arc;
use std::time::Duration;

use futures_util::StreamExt;
use reqwest::{Method, StatusCode};
use serde_json::{Value, json};
use straw_node::fake::FakeEngine;
use straw_node::{ClientSpec, Node, NodeConfig, NodeError, Stop, Tls};
use straw_protocol::{ErrorBody, ErrorCode, Event, Ready, ServerMessage, Session, TrackEndReason};
use tokio::net::TcpStream;
use tokio_tungstenite::tungstenite::client::IntoClientRequest;
use tokio_tungstenite::tungstenite::{Error as WsError, Message};
use tokio_tungstenite::{MaybeTlsStream, WebSocketStream};

const TOKEN: &str = "test-token";
const OTHER: &str = "other-token";
const SESSION: &str = "session-0000000001";
const SECOND: &str = "session-0000000002";
const WAIT: Duration = Duration::from_secs(5);

struct Harness {
    addr: SocketAddr,
    http: reqwest::Client,
    stop: Stop,
    served: Option<tokio::task::JoinHandle<Result<(), NodeError>>>,
}

impl Drop for Harness {
    fn drop(&mut self) {
        self.stop.now.cancel();
    }
}

fn config() -> NodeConfig {
    let clients = vec![ClientSpec::new("test", TOKEN).trusted(), ClientSpec::new("other", OTHER)];
    let mut config = NodeConfig::new(clients, "test");
    config.bind = "127.0.0.1:0".parse().unwrap();
    config.update_interval = Duration::from_millis(200);
    config.stats_interval = Duration::from_millis(400);
    config
}

fn start() -> Harness {
    start_with(config())
}

fn start_with(config: NodeConfig) -> Harness {
    let bound = Node::new(config).bind().expect("binds loopback");
    let addr = bound.local_addr().unwrap();
    let stop = Stop::new();
    let served = tokio::spawn(bound.serve(Arc::new(FakeEngine::new()), stop.clone()));
    Harness { addr, http: reqwest::Client::new(), stop, served: Some(served) }
}

type Stream = WebSocketStream<MaybeTlsStream<TcpStream>>;

struct Ws {
    stream: Stream,
    ready: Ready,
}

impl Harness {
    async fn try_connect(&self, token: &str, hold: f64) -> Result<Ws, WsError> {
        let address = format!("ws://{}/v2/events?hold={hold}", self.addr);
        let mut request = address.into_client_request().unwrap();
        request.headers_mut().insert("Authorization", format!("Bearer {token}").parse().unwrap());
        let (mut stream, _) = tokio_tungstenite::connect_async(request).await?;
        let ServerMessage::Ready(ready) = next(&mut stream).await.unwrap() else {
            panic!("the first message must be ready")
        };
        assert_eq!(ready.version, "2");
        Ok(Ws { stream, ready })
    }

    async fn connect(&self) -> Ws {
        self.try_connect(TOKEN, 0.0).await.expect("connects")
    }

    async fn call_as(&self, token: &str, method: Method, path: &str, body: Option<Value>) -> (StatusCode, Value) {
        let mut request = self.http.request(method, format!("http://{}{path}", self.addr)).bearer_auth(token);
        if let Some(body) = body {
            request = request.json(&body);
        }
        let response = request.send().await.expect("request");
        let status = response.status();
        let text = response.text().await.unwrap();
        (status, if text.is_empty() { Value::Null } else { serde_json::from_str(&text).unwrap() })
    }

    async fn call(&self, method: Method, path: &str, body: Option<Value>) -> (StatusCode, Value) {
        self.call_as(TOKEN, method, path, body).await
    }

    async fn create_as(&self, token: &str, id: &str, body: Value) -> (StatusCode, Value) {
        self.call_as(token, Method::PUT, &format!("/v2/sessions/{id}"), Some(body)).await
    }

    async fn create(&self, id: &str, body: Value) -> (StatusCode, Value) {
        self.create_as(TOKEN, id, body).await
    }

    async fn update(&self, body: Value) -> (StatusCode, Value) {
        self.call(Method::PATCH, &format!("/v2/sessions/{SESSION}"), Some(body)).await
    }

    async fn play(&self, url: &str) -> Session {
        let (status, body) = self.create(SESSION, json!({"voice": voice(), "track": track("t", url)})).await;
        assert_eq!(status, StatusCode::CREATED, "{body}");
        serde_json::from_value(body).unwrap()
    }

    async fn session(&self) -> (StatusCode, Value) {
        self.call(Method::GET, &format!("/v2/sessions/{SESSION}"), None).await
    }

    async fn gone(&self) -> bool {
        for _ in 0..100 {
            if self.session().await.0 == StatusCode::NOT_FOUND {
                return true;
            }
            tokio::time::sleep(Duration::from_millis(20)).await;
        }
        false
    }
}

/// The next message, or the code the node closed the connection with.
async fn next(stream: &mut Stream) -> Result<ServerMessage, Option<u16>> {
    loop {
        match tokio::time::timeout(WAIT, stream.next()).await.expect("message in time") {
            Some(Ok(Message::Text(text))) => return Ok(serde_json::from_str(&text).expect("a protocol message")),
            Some(Ok(Message::Close(frame))) => return Err(frame.map(|f| f.code.into())),
            Some(Ok(_)) => {}
            Some(Err(_)) | None => return Err(None),
        }
    }
}

fn code(body: &Value) -> ErrorCode {
    serde_json::from_value::<ErrorBody>(body.clone()).unwrap_or_else(|e| panic!("{e}: {body}")).code
}

impl Ws {
    async fn next(&mut self) -> ServerMessage {
        next(&mut self.stream).await.expect("still connected")
    }

    /// The code the node closes the connection with, whatever it says before.
    async fn closed(&mut self) -> Option<u16> {
        loop {
            if let Err(code) = next(&mut self.stream).await {
                return code;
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

    /// The next `sessionUpdate` whose state matches `pred`.
    async fn update(&mut self, pred: impl Fn(&straw_protocol::SessionState) -> bool) -> straw_protocol::SessionState {
        loop {
            if let ServerMessage::SessionUpdate(u) = self.next().await
                && pred(&u.state)
            {
                return u.state;
            }
        }
    }
}

fn voice() -> Value {
    json!({"userId": "42", "serverId": "1001", "token": "voice-token", "endpoint": "voice.example.invalid",
           "sessionId": "vs", "channelId": "7"})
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
async fn only_known_clients_are_answered() {
    let h = start();
    let url = format!("http://{}/v2/node", h.addr);
    let response = h.http.get(&url).send().await.unwrap();
    assert_eq!(response.status(), StatusCode::UNAUTHORIZED);
    let body: ErrorBody = response.json().await.unwrap();
    assert_eq!((body.status, body.path.as_str(), body.code), (401, "/v2/node", ErrorCode::Unauthorized));
    for wrong in ["Bearer nope", "Bearer ", TOKEN, "Basic test-token", ""] {
        let response = h.http.get(&url).header("Authorization", wrong).send().await.unwrap();
        assert_eq!(response.status(), StatusCode::UNAUTHORIZED, "{wrong:?}");
    }
    match h.try_connect("nope", 0.0).await {
        Err(WsError::Http(response)) => assert_eq!(response.status(), StatusCode::UNAUTHORIZED),
        other => panic!("expected a 401 handshake, got {:?}", other.map(|w| w.ready)),
    }
    for open in ["/healthz", "/readyz"] {
        let response = h.http.get(format!("http://{}{open}", h.addr)).send().await.unwrap();
        assert_eq!(response.status(), StatusCode::OK, "{open} is for whoever watches over the node");
    }
}

#[tokio::test]
async fn the_node_tells_what_it_is_and_who_asks() {
    let h = start();
    let mut ws = h.connect().await;
    assert!(!ws.ready.resumed && ws.ready.sessions.is_empty());
    h.play("fake://seconds/100").await;
    let (status, node) = h.call(Method::GET, "/v2/node", None).await;
    assert_eq!(status, StatusCode::OK);
    assert_eq!((node["version"].as_str(), node["build"].as_str()), (Some("2"), Some("test")));
    assert_eq!(node["id"], ws.ready.node.as_str());
    assert_eq!((&node["sessions"], &node["draining"]), (&json!(1), &json!(false)));
    assert_eq!((&node["client"]["name"], &node["client"]["operator"]), (&json!("test"), &json!(true)));
    let (_, stats) = h.call(Method::GET, "/v2/stats", None).await;
    assert_eq!((stats["sessions"].as_u64(), stats["playing"].as_u64()), (Some(1), Some(1)));
    loop {
        if let ServerMessage::Stats(s) = ws.next().await {
            assert_eq!((s.sessions, s.streams[0].session_id.as_str()), (1, SESSION));
            break;
        }
    }
}

#[tokio::test]
async fn plays_to_the_end() {
    let h = start();
    let mut ws = h.connect().await;
    let player = h.play("fake://seconds/0.8").await;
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
    let (_, body) = h.session().await;
    assert_eq!(body["state"]["finished"], true);
}

#[tokio::test]
async fn replaces_and_stops() {
    let h = start();
    let mut ws = h.connect().await;
    h.play("fake://seconds/100").await;
    let (status, _) = h.update(json!({"track": track("b", "fake://seconds/100")})).await;
    assert_eq!(status, StatusCode::OK);
    ws.event(is_end(TrackEndReason::Replaced, "t")).await;
    assert!(matches!(ws.event(|e| matches!(e, Event::TrackStart(_))).await, Event::TrackStart(t) if t.track.id == "b"));
    let (_, body) = h.update(json!({"track": null})).await;
    assert_eq!(body["track"], Value::Null);
    ws.event(is_end(TrackEndReason::Stopped, "b")).await;
}

#[tokio::test]
async fn seeks() {
    let h = start();
    let mut ws = h.connect().await;
    h.play("fake://seconds/100").await;
    let (status, body) = h.update(json!({"position": 30.0})).await;
    assert_eq!(status, StatusCode::OK);
    let position = body["state"]["position"].as_f64().unwrap();
    assert!((30.0..30.2).contains(&position), "{position}");
    assert_eq!(body["state"]["seeking"], true);
    let settled = ws.update(|s| !s.seeking && s.position >= 30.0).await;
    assert!(settled.position < 31.0);
}

#[tokio::test]
async fn pauses_and_resumes() {
    let h = start();
    let _ws = h.connect().await;
    h.play("fake://seconds/100").await;
    let (_, body) = h.update(json!({"paused": true})).await;
    let paused_at = body["state"]["position"].as_f64().unwrap();
    assert_eq!(body["state"]["paused"], true);
    tokio::time::sleep(Duration::from_millis(300)).await;
    let (_, body) = h.session().await;
    assert!((body["state"]["position"].as_f64().unwrap() - paused_at).abs() < 1e-9, "paused position holds");
    h.update(json!({"paused": false})).await;
    tokio::time::sleep(Duration::from_millis(300)).await;
    let (_, body) = h.session().await;
    assert!(body["state"]["position"].as_f64().unwrap() > paused_at + 0.2);
}

#[tokio::test]
async fn stalls_and_unstalls_keeping_position() {
    let h = start();
    let _ws = h.connect().await;
    h.play("fake://seconds/100").await;
    let slate = json!({"kind": "image", "id": "slate", "url": "fake://slate", "loop": true});
    let (status, body) = h.update(json!({"stall": slate})).await;
    assert_eq!(status, StatusCode::OK);
    assert_eq!(body["state"]["stalled"], true);
    let held = body["state"]["position"].as_f64().unwrap();
    tokio::time::sleep(Duration::from_millis(300)).await;
    let (_, body) = h.session().await;
    assert!((body["state"]["position"].as_f64().unwrap() - held).abs() < 1e-9);
    assert_eq!(body["track"]["id"], "t", "the track stays while stalled");
    let (_, body) = h.update(json!({"stall": null})).await;
    assert_eq!(body["state"]["stalled"], false);
    tokio::time::sleep(Duration::from_millis(300)).await;
    let (_, body) = h.session().await;
    let resumed = body["state"]["position"].as_f64().unwrap();
    assert!(resumed > held + 0.2 && resumed < held + 1.0, "resumes from the held position: {held} → {resumed}");
}

#[tokio::test]
async fn skips_and_refreshes() {
    let h = start();
    let _ws = h.connect().await;
    let base = format!("/v2/sessions/{SESSION}");
    let (_, body) = h.create(SESSION, json!({"voice": voice()})).await;
    assert_eq!(body["track"], Value::Null);
    let (status, body) = h.call(Method::POST, &format!("{base}/refresh"), None).await;
    assert_eq!((status, &body), (StatusCode::OK, &json!({"position": null})));
    let (status, _) = h.call(Method::POST, &format!("{base}/skip"), Some(json!({"seconds": 5.0}))).await;
    assert_eq!(status, StatusCode::BAD_REQUEST, "nothing to skip in");

    h.update(json!({"track": track("t", "fake://seconds/100")})).await;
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
async fn ends_a_session() {
    let h = start();
    let mut ws = h.connect().await;
    h.play("fake://seconds/100").await;
    let path = format!("/v2/sessions/{SESSION}");
    let (status, _) = h.call(Method::DELETE, &path, None).await;
    assert_eq!(status, StatusCode::NO_CONTENT);
    ws.event(is_end(TrackEndReason::Cleanup, "t")).await;
    assert_eq!(h.session().await.0, StatusCode::NOT_FOUND);
    let (_, list) = h.call(Method::GET, "/v2/sessions", None).await;
    assert_eq!(list, json!([]));
    assert_eq!(h.call(Method::DELETE, &path, None).await.0, StatusCode::NO_CONTENT, "ending it again is fine");
    assert_eq!(h.update(json!({"paused": true})).await.0, StatusCode::NOT_FOUND, "an update makes no session");
}

#[tokio::test]
async fn load_failure_and_preview() {
    let h = start();
    let mut ws = h.connect().await;
    h.play("fake://fail").await;
    assert!(matches!(ws.event(|_| true).await, Event::TrackException(t) if t.track.id == "t"));
    ws.event(is_end(TrackEndReason::LoadFailed, "t")).await;

    let path = format!("/v2/sessions/{SESSION}/preview");
    assert_eq!(h.call(Method::GET, &path, None).await.0, StatusCode::NOT_FOUND);
    let (status, body) =
        h.update(json!({"stream": stream(), "preview": true, "track": track("v", "fake://seconds/9")})).await;
    assert_eq!(status, StatusCode::OK, "{body}");
    assert_eq!((body["stream"]["connected"].as_bool(), body["state"]["codec"].as_str()), (Some(true), Some("H264")));
    let response = h.http.get(format!("http://{}{path}", h.addr)).bearer_auth(TOKEN).send().await.unwrap();
    assert_eq!(response.status(), StatusCode::OK);
    assert_eq!(response.headers()["content-type"], "image/jpeg");
    assert!(response.bytes().await.unwrap().starts_with(&[0xFF, 0xD8]));
}

#[tokio::test]
async fn a_client_that_comes_back_missed_nothing() {
    let h = start();
    let ws = h.try_connect(TOKEN, 5.0).await.unwrap();
    h.play("fake://seconds/100").await;
    drop(ws);
    tokio::time::sleep(Duration::from_millis(300)).await;
    h.update(json!({"track": track("b", "fake://seconds/100")})).await;

    let mut ws = h.try_connect(TOKEN, 5.0).await.unwrap();
    assert!(ws.ready.resumed);
    let session = &ws.ready.sessions[0];
    assert_eq!((session.id.as_str(), session.track.as_ref().unwrap().id.as_str()), (SESSION, "b"), "it played on");
    ws.event(is_end(TrackEndReason::Replaced, "t")).await;
    assert!(matches!(ws.event(|e| matches!(e, Event::TrackStart(_))).await, Event::TrackStart(t) if t.track.id == "b"));
}

#[tokio::test]
async fn sessions_end_when_their_client_stays_away() {
    let h = start();
    let ws = h.try_connect(TOKEN, 0.3).await.unwrap();
    h.play("fake://seconds/100").await;
    drop(ws);
    assert_eq!(h.session().await.0, StatusCode::OK, "held for a while");
    assert!(h.gone().await);
    let (status, body) = h.create(SECOND, json!({})).await;
    assert_eq!((status, code(&body)), (StatusCode::CONFLICT, ErrorCode::Conflict), "nobody would hear of it");
    let ws = h.connect().await;
    assert!(!ws.ready.resumed && ws.ready.sessions.is_empty());
    let (status, _) = h.create(SESSION, json!({})).await;
    assert_eq!(status, StatusCode::CREATED);
}

#[tokio::test]
async fn a_newer_connection_takes_over() {
    let h = start();
    let mut old = h.try_connect(TOKEN, 5.0).await.unwrap();
    h.play("fake://seconds/100").await;
    let mut new = h.connect().await;
    assert!(new.ready.resumed && new.ready.sessions.len() == 1);
    assert_eq!(old.closed().await, Some(4000), "and the old one is told why");
    h.update(json!({"track": null})).await;
    new.event(is_end(TrackEndReason::Stopped, "t")).await;
}

#[tokio::test]
async fn a_client_that_reads_nothing_is_let_go_and_told_later() {
    let mut config = config();
    config.ping_interval = Duration::from_millis(100);
    let h = start_with(config);
    let mut reads = h.try_connect(OTHER, 0.0).await.unwrap();
    let mut silent = h.try_connect(TOKEN, 5.0).await.unwrap();
    h.play("fake://seconds/100").await;
    let quiet = tokio::time::Instant::now();
    while quiet.elapsed() < Duration::from_secs(1) {
        // One that reads answers the pings, and stays.
        drop(tokio::time::timeout(Duration::from_millis(50), reads.stream.next()).await);
    }
    assert_eq!(h.session().await.0, StatusCode::OK, "its sessions go on meanwhile");
    // Its late answers to the pings may meet a closed socket before it reads the goodbye.
    assert!(matches!(silent.closed().await, Some(1001) | None));
    let mut ws = h.try_connect(TOKEN, 5.0).await.unwrap();
    assert!(ws.ready.resumed);
    // Sent on the connection nobody read: sent again.
    assert!(matches!(ws.event(|_| true).await, Event::TrackStart(t) if t.track.id == "t"));
    assert!(h.create_as(OTHER, SECOND, json!({})).await.0.is_success(), "the other was there all along");
}

#[tokio::test]
async fn clients_cannot_see_or_touch_each_other_s_sessions() {
    let h = start();
    let _ws = h.connect().await;
    let mut other = h.try_connect(OTHER, 0.0).await.unwrap();
    h.play("fake://seconds/100").await;
    let path = format!("/v2/sessions/{SESSION}");
    for (method, path, body) in [
        (Method::GET, path.clone(), None),
        (Method::PATCH, path.clone(), Some(json!({"track": null}))),
        (Method::POST, format!("{path}/skip"), Some(json!({"seconds": 5.0}))),
        (Method::POST, format!("{path}/refresh"), None),
        (Method::GET, format!("{path}/preview"), None),
    ] {
        let (status, body) = h.call_as(OTHER, method, &path, body).await;
        assert_eq!((status, code(&body)), (StatusCode::NOT_FOUND, ErrorCode::NotFound), "{path}");
    }
    assert_eq!(h.call_as(OTHER, Method::DELETE, &path, None).await.0, StatusCode::NO_CONTENT, "as if never there");
    assert_eq!(h.call_as(OTHER, Method::GET, "/v2/sessions", None).await.1, json!([]));
    let (_, stats) = h.call_as(OTHER, Method::GET, "/v2/stats", None).await;
    assert_eq!((&stats["sessions"], &stats["streams"]), (&json!(0), &json!([])));

    // Even an id they both use is a session each.
    let (status, _) = h.create_as(OTHER, SESSION, json!({"track": track("mine", "fake://seconds/9")})).await;
    assert_eq!(status, StatusCode::CREATED, "and no hint that somebody else has it");
    h.update(json!({"track": null})).await;
    assert!(matches!(other.event(|_| true).await, Event::TrackStart(t) if t.track.id == "mine"));
    let (_, body) = h.call_as(OTHER, Method::GET, &path, None).await;
    assert_eq!(body["track"]["id"], "mine", "the other's command stopped only its own track");
}

#[tokio::test]
async fn a_client_has_no_more_than_its_limits() {
    let mut config = config();
    config.clients[1].sessions = Some(2);
    config.clients[1].streams = Some(1);
    let h = start_with(config);
    let _ws = h.try_connect(OTHER, 0.0).await.unwrap();
    let streaming = json!({"voice": voice(), "stream": stream()});
    assert_eq!(h.create_as(OTHER, SESSION, streaming.clone()).await.0, StatusCode::CREATED);
    let (status, body) = h.create_as(OTHER, SECOND, streaming.clone()).await;
    assert_eq!((status, code(&body)), (StatusCode::TOO_MANY_REQUESTS, ErrorCode::LimitReached));
    let (_, list) = h.call_as(OTHER, Method::GET, "/v2/sessions", None).await;
    assert_eq!(list.as_array().unwrap().len(), 1, "a refused session is not there");
    assert_eq!(h.create_as(OTHER, SECOND, json!({"voice": voice()})).await.0, StatusCode::CREATED, "sound only");
    let (_, body) = h.create_as(OTHER, "session-0000000003", json!({})).await;
    assert_eq!(code(&body), ErrorCode::LimitReached);
    h.call_as(OTHER, Method::DELETE, &format!("/v2/sessions/{SESSION}"), None).await;
    let path = format!("/v2/sessions/{SECOND}");
    let (status, body) = h.call_as(OTHER, Method::PATCH, &path, Some(streaming)).await;
    assert_eq!(status, StatusCode::OK, "the first one's place is free again: {body}");
}

#[tokio::test]
async fn a_stream_the_machine_cannot_carry_is_refused() {
    let h = start();
    let (_ws, _other) = (h.connect().await, h.try_connect(OTHER, 0.0).await.unwrap());
    let sized = |height: u32, fps: u32| {
        json!({"voice": voice(), "stream": stream(),
               "plan": {"width": height * 16 / 9, "height": height, "fps": fps, "bitrate": 1_000_000}})
    };
    assert_eq!(h.create(SESSION, sized(1080, 30)).await.0, StatusCode::CREATED);
    let (status, body) = h.create_as(OTHER, SECOND, sized(1080, 60)).await;
    assert_eq!((status, code(&body)), (StatusCode::SERVICE_UNAVAILABLE, ErrorCode::NoCapacity));
    assert!(body["message"].as_str().unwrap().contains("50%"), "it says how full it is: {body}");
    assert_eq!(h.create_as(OTHER, SECOND, sized(1080, 30)).await.0, StatusCode::CREATED, "a smaller one fits");
    let (status, body) = h.update(json!({"plan": sized(1080, 60)["plan"]})).await;
    assert_eq!((status, code(&body)), (StatusCode::SERVICE_UNAVAILABLE, ErrorCode::NoCapacity), "growing counts");
    let (_, body) = h.session().await;
    assert_eq!(body["plan"]["fps"], 30, "what it had goes on");
    let (_, node) = h.call(Method::GET, "/v2/node", None).await;
    assert!((node["load"].as_f64().unwrap() - 1.0).abs() < 1e-9, "{node}");
    h.call(Method::DELETE, &format!("/v2/sessions/{SESSION}"), None).await;
    let (_, node) = h.call(Method::GET, "/v2/node", None).await;
    assert!((node["load"].as_f64().unwrap() - 0.5).abs() < 1e-9, "{node}");
}

#[tokio::test]
async fn a_draining_node_lets_sessions_play_on_for_a_while() {
    let mut config = config();
    config.drain_time = Duration::from_millis(1500);
    let mut h = start_with(config);
    let mut ws = h.connect().await;
    h.play("fake://seconds/100").await;
    let (status, body) = h.call_as(OTHER, Method::POST, "/v2/drain", None).await;
    assert_eq!((status, code(&body)), (StatusCode::FORBIDDEN, ErrorCode::Forbidden), "not anybody's to ask");
    assert_eq!(h.call(Method::POST, "/v2/drain", None).await.0, StatusCode::ACCEPTED);
    let began = tokio::time::Instant::now();
    while !matches!(ws.next().await, ServerMessage::Draining(d) if d.left_ms == 1500) {}
    let (status, body) = h.create(SECOND, json!({})).await;
    assert_eq!((status, code(&body)), (StatusCode::SERVICE_UNAVAILABLE, ErrorCode::Draining));
    let response = h.http.get(format!("http://{}/readyz", h.addr)).send().await.unwrap();
    assert_eq!(response.status(), StatusCode::SERVICE_UNAVAILABLE);
    assert_eq!(h.update(json!({"paused": true})).await.0, StatusCode::OK, "what is there goes on");
    assert_eq!(ws.closed().await, Some(1001));
    assert!(began.elapsed() > Duration::from_millis(1400), "{:?}", began.elapsed());
    h.served.take().unwrap().await.unwrap().expect("it stopped as asked");
}

#[tokio::test]
async fn a_draining_node_with_nothing_left_stops_at_once() {
    let mut h = start();
    let mut ws = h.connect().await;
    h.play("fake://seconds/100").await;
    h.stop.drain.cancel();
    while !matches!(ws.next().await, ServerMessage::Draining(_)) {}
    h.call(Method::DELETE, &format!("/v2/sessions/{SESSION}"), None).await;
    let stopped = tokio::time::timeout(Duration::from_secs(3), h.served.take().unwrap()).await;
    stopped.expect("well before the half minute it had").unwrap().unwrap();
}

#[tokio::test]
async fn files_are_for_those_who_may_and_of_the_media_folders() {
    let dir = tempfile::tempdir().unwrap();
    std::fs::write(dir.path().join("film.mp4"), "x").unwrap();
    let mut config = config();
    config.media_roots = vec![dir.path().into()];
    let h = start_with(config);
    let (_ws, _other) = (h.connect().await, h.try_connect(OTHER, 0.0).await.unwrap());
    let film = dir.path().join("film.mp4").to_string_lossy().into_owned();
    let (status, _) = h.create(SESSION, json!({"track": track("t", &film)})).await;
    assert_eq!(status, StatusCode::CREATED);
    let sound = json!({"kind": "media", "id": "x", "url": "fake://x", "audioUrl": "/etc/passwd"});
    for body in
        [json!({"track": track("x", "/etc/passwd")}), json!({"stall": track("x", "/none")}), json!({"track": sound})]
    {
        let (status, refused) = h.update(body.clone()).await;
        assert_eq!((status, code(&refused)), (StatusCode::UNPROCESSABLE_ENTITY, ErrorCode::Unprocessable), "{body}");
        assert!(!refused.to_string().contains("passwd"), "{refused}");
    }
    assert_eq!(h.session().await.1["track"]["id"], "t", "a refused update changes nothing");
    let (status, body) = h.create_as(OTHER, SECOND, json!({"track": track("t", &film)})).await;
    assert_eq!((status, code(&body)), (StatusCode::FORBIDDEN, ErrorCode::Forbidden));
    let (status, _) = h.call_as(OTHER, Method::POST, "/v2/probe", Some(json!({"url": film}))).await;
    assert_eq!(status, StatusCode::FORBIDDEN);
}

#[tokio::test]
async fn tls_with_a_certificate() {
    let dir = tempfile::tempdir().unwrap();
    let made = rcgen::generate_simple_self_signed(vec!["127.0.0.1".into()]).unwrap();
    let (certificate, key) = (dir.path().join("cert.pem"), dir.path().join("key.pem"));
    std::fs::write(&certificate, made.cert.pem()).unwrap();
    std::fs::write(&key, made.signing_key.serialize_pem()).unwrap();
    let mut config = config();
    config.bind = "0.0.0.0:0".parse().unwrap();
    config.tls = Some(Tls { certificate: certificate.clone(), key: key.clone() });
    let h = start_with(config.clone());
    let root = reqwest::Certificate::from_pem(made.cert.pem().as_bytes()).unwrap();
    let http = reqwest::Client::builder().add_root_certificate(root).build().unwrap();
    let url = |scheme: &str| format!("{scheme}://127.0.0.1:{}/v2/node", h.addr.port());
    let response = http.get(url("https")).bearer_auth(TOKEN).send().await.unwrap();
    assert_eq!(response.status(), StatusCode::OK);
    assert!(h.http.get(url("https")).bearer_auth(TOKEN).send().await.is_err(), "nobody vouches for it");
    assert!(h.http.get(url("http")).bearer_auth(TOKEN).send().await.is_err(), "and nothing in plain text");

    config.tls = Some(Tls { certificate: key, key: certificate });
    assert!(matches!(Node::new(config).bind(), Err(NodeError::Tls(_))));
}

#[tokio::test]
async fn beyond_this_machine_only_with_tls_or_something_in_front() {
    let mut config = config();
    config.bind = "0.0.0.0:0".parse().unwrap();
    assert!(matches!(Node::new(config.clone()).bind(), Err(NodeError::Exposed(_))));
    config.behind_proxy = true;
    assert!(Node::new(config.clone()).bind().is_ok());
    config.clients.clear();
    assert!(matches!(Node::new(config).bind(), Err(NodeError::Clients(_))), "nobody could use it");
}

#[tokio::test]
async fn bad_requests_say_why() {
    let h = start();
    let _ws = h.connect().await;
    let (status, body) = h.session().await;
    assert_eq!(status, StatusCode::NOT_FOUND);
    let body: ErrorBody = serde_json::from_value(body).unwrap();
    assert_eq!((body.status, body.code, body.path), (404, ErrorCode::NotFound, format!("/v2/sessions/{SESSION}")));
    assert_eq!(h.call(Method::GET, "/v2/nothing", None).await.0, StatusCode::NOT_FOUND);
    for id in ["short", "session-0000000001.", &"x".repeat(65)] {
        assert_eq!(h.create(id, json!({})).await.0, StatusCode::BAD_REQUEST, "{id}");
    }
    assert_eq!(h.create(SESSION, json!({})).await.0, StatusCode::CREATED);
    let (status, body) = h.create(SESSION, json!({})).await;
    assert_eq!((status, code(&body)), (StatusCode::CONFLICT, ErrorCode::Conflict));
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
        let (status, body) = h.update(bad.clone()).await;
        assert_eq!(status, StatusCode::BAD_REQUEST, "{bad}");
        let body: ErrorBody = serde_json::from_value(body).unwrap();
        assert_eq!((body.status, body.code), (400, ErrorCode::BadRequest));
        assert!(!body.message.is_empty());
    }
    assert!(h.try_connect(TOKEN, 1e9).await.is_err(), "nobody is away that long and still in charge");
    let response = h
        .http
        .patch(format!("http://{}/v2/sessions/{SESSION}", h.addr))
        .bearer_auth(TOKEN)
        .header("Content-Type", "application/json")
        .body("{not json")
        .send()
        .await
        .unwrap();
    assert_eq!(response.status(), StatusCode::BAD_REQUEST);
}

#[tokio::test]
async fn media_routes() {
    let h = start();
    for path in ["/v2/probe", "/v2/still"] {
        let url = format!("http://{}{path}", h.addr);
        let body =
            if path.ends_with("still") { json!({"url":"fake://clip","at":0}) } else { json!({"url":"fake://clip"}) };
        assert_eq!(h.http.post(&url).json(&body).send().await.unwrap().status(), StatusCode::UNAUTHORIZED);
        let res = h.http.post(&url).bearer_auth(TOKEN).json(&body).send().await.unwrap();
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
    for body in [
        json!({"url":"fake://x","at":-1}),
        json!({"url":"fake://x","at":0,"maxWidth":15}),
        json!({"url":"fake://x","at":0,"maxWidth":1921}),
    ] {
        assert_eq!(h.call(Method::POST, "/v2/still", Some(body)).await.0, StatusCode::BAD_REQUEST);
    }
}
