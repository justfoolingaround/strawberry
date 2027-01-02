//! The node serving the real engine, over HTTP and WebSocket on loopback.

use std::sync::Arc;
use std::time::Duration;

use futures_util::StreamExt;
use reqwest::{Method, StatusCode};
use serde_json::{Value, json};
use straw_host::{Host, Routes};
use straw_node::{ClientSpec, Node, NodeConfig, Stop};
use straw_protocol::{Event, ServerMessage, TrackEndReason};
use tokio_tungstenite::tungstenite::Message;
use tokio_tungstenite::tungstenite::client::IntoClientRequest;

const TOKEN: &str = "test-token";
const SESSION: &str = "session-0000000001";

struct Harness {
    base: String,
    http: reqwest::Client,
    stop: Stop,
}

impl Drop for Harness {
    fn drop(&mut self) {
        self.stop.now.cancel();
    }
}

fn start() -> Harness {
    let mut config = NodeConfig::new(vec![ClientSpec::new("test", TOKEN).trusted()], "test");
    config.media_roots = vec![std::env::temp_dir()];
    config.bind = "127.0.0.1:0".parse().unwrap();
    config.update_interval = Duration::from_millis(200);
    let bound = Node::new(config).bind().unwrap();
    let base = format!("127.0.0.1:{}", bound.local_addr().unwrap().port());
    let stop = Stop::new();
    tokio::spawn(bound.serve(Arc::new(Host::new(Routes::default())), stop.clone()));
    Harness { base, http: reqwest::Client::new(), stop }
}

type Socket = tokio_tungstenite::WebSocketStream<tokio_tungstenite::MaybeTlsStream<tokio::net::TcpStream>>;

impl Harness {
    /// The client's event stream, and an empty session.
    async fn connect(&self) -> Socket {
        let mut request = format!("ws://{}/v2/events", self.base).into_client_request().unwrap();
        request.headers_mut().insert("Authorization", format!("Bearer {TOKEN}").parse().unwrap());
        let (mut socket, _) = tokio_tungstenite::connect_async(request).await.unwrap();
        assert!(matches!(next(&mut socket).await, ServerMessage::Ready(_)), "ready first");
        let (status, body) = self.call(Method::PUT, &format!("/v2/sessions/{SESSION}"), Some(json!({}))).await;
        assert_eq!(status, StatusCode::CREATED, "{body}");
        socket
    }

    async fn call(&self, method: Method, path: &str, body: Option<Value>) -> (StatusCode, Value) {
        let mut request = self.http.request(method, format!("http://{}{path}", self.base)).bearer_auth(TOKEN);
        if let Some(body) = body {
            request = request.json(&body);
        }
        let response = request.send().await.unwrap();
        let status = response.status();
        let text = response.text().await.unwrap();
        (status, serde_json::from_str(&text).unwrap_or(Value::Null))
    }

    async fn update(&self, body: Value) -> (StatusCode, Value) {
        self.call(Method::PATCH, &format!("/v2/sessions/{SESSION}"), Some(body)).await
    }
}

async fn next(socket: &mut Socket) -> ServerMessage {
    loop {
        let message = tokio::time::timeout(Duration::from_secs(20), socket.next()).await.expect("in time");
        if let Message::Text(text) = message.unwrap().unwrap() {
            return serde_json::from_str(&text).unwrap();
        }
    }
}

async fn next_event(socket: &mut Socket) -> Event {
    loop {
        if let ServerMessage::Event(message) = next(socket).await {
            return message.event;
        }
    }
}

/// `seconds` of 48 kHz mono silence as a WAV file.
fn wav(dir: &std::path::Path, seconds: u32) -> String {
    let samples = 48_000 * seconds;
    let mut bytes = Vec::new();
    bytes.extend_from_slice(b"RIFF");
    bytes.extend_from_slice(&(36 + samples * 2).to_le_bytes());
    bytes.extend_from_slice(b"WAVEfmt ");
    bytes.extend_from_slice(&16_u32.to_le_bytes());
    bytes.extend_from_slice(&1_u16.to_le_bytes());
    bytes.extend_from_slice(&1_u16.to_le_bytes());
    bytes.extend_from_slice(&48_000_u32.to_le_bytes());
    bytes.extend_from_slice(&96_000_u32.to_le_bytes());
    bytes.extend_from_slice(&2_u16.to_le_bytes());
    bytes.extend_from_slice(&16_u16.to_le_bytes());
    bytes.extend_from_slice(b"data");
    bytes.extend_from_slice(&(samples * 2).to_le_bytes());
    bytes.resize(bytes.len() + (samples * 2) as usize, 0);
    let path = dir.join("tone.wav");
    std::fs::write(&path, bytes).unwrap();
    path.to_string_lossy().into_owned()
}

#[tokio::test(flavor = "multi_thread", worker_threads = 2)]
async fn a_track_waits_for_a_connection_and_releases_its_resource_when_stopped() {
    let dir = tempfile::tempdir().unwrap();
    let url = wav(dir.path(), 1);
    let node = start();
    let mut socket = node.connect().await;
    // A plan alone reroutes the media: still to nowhere.
    let plan = json!({"width": 1280, "height": 720, "fps": 30, "bitrate": 4_000_000});
    assert_eq!(node.update(json!({"plan": plan})).await.0, StatusCode::OK);
    let track = json!({"kind": "media", "id": "t1", "title": "Tone", "url": url, "resourceId": "r1"});
    let (status, body) = node.update(json!({"track": track})).await;
    assert_eq!(status, StatusCode::OK, "{body}");
    assert_eq!(body["track"]["id"], "t1", "{body}");
    // No voice connection: the media would go nowhere, so the track does not play on.
    tokio::time::sleep(Duration::from_millis(1500)).await;
    let (_, player) = node.call(Method::GET, &format!("/v2/sessions/{SESSION}"), None).await;
    assert_eq!(player["track"]["id"], "t1", "{player}");
    assert_eq!(player["state"]["started"], false, "{player}");
    assert_eq!(player["state"]["finished"], false, "{player}");
    assert_eq!(node.update(json!({"track": null})).await.0, StatusCode::OK);
    match next_event(&mut socket).await {
        Event::TrackEnd(end) => assert_eq!((end.track.id.as_str(), end.reason), ("t1", TrackEndReason::Stopped)),
        other => panic!("expected the end, got {other:?}"),
    }
    match next_event(&mut socket).await {
        Event::ResourceReleased(released) => assert_eq!(released.resource_id, "r1"),
        other => panic!("expected the release, got {other:?}"),
    }
    let (status, _) = node.call(Method::DELETE, &format!("/v2/sessions/{SESSION}"), None).await;
    assert_eq!(status, StatusCode::NO_CONTENT);
}

#[tokio::test(flavor = "multi_thread", worker_threads = 2)]
async fn every_update_answers_with_the_state_it_committed() {
    let dir = tempfile::tempdir().unwrap();
    let url = wav(dir.path(), 1);
    let node = start();
    let _socket = node.connect().await;
    for n in 0..20 {
        let id = format!("t{n}");
        let track = json!({"kind": "media", "id": id, "url": url});
        let (status, body) = node.update(json!({"track": track})).await;
        assert_eq!(status, StatusCode::OK, "{body}");
        assert_eq!(body["track"]["id"], id.as_str(), "the answer shows the track it was asked to play: {body}");
        assert_eq!(body["state"]["finished"], false, "{body}");
    }
}

#[tokio::test(flavor = "multi_thread", worker_threads = 2)]
async fn an_unreadable_source_fails_the_track_with_a_message() {
    let dir = tempfile::tempdir().unwrap();
    let path = dir.path().join("private-name.mkv");
    std::fs::write(&path, "not a film").unwrap();
    let node = start();
    let mut socket = node.connect().await;
    let track = json!({"kind": "media", "id": "gone", "url": path});
    assert_eq!(node.update(json!({"track": track})).await.0, StatusCode::OK);
    match next_event(&mut socket).await {
        Event::TrackException(failed) => {
            assert_eq!(failed.track.id, "gone");
            assert!(!failed.exception.message.contains("private-name"), "{}", failed.exception.message);
        }
        other => panic!("expected an exception, got {other:?}"),
    }
    match next_event(&mut socket).await {
        Event::TrackEnd(end) => assert_eq!(end.reason, TrackEndReason::LoadFailed),
        other => panic!("expected the end, got {other:?}"),
    }
}

#[tokio::test(flavor = "multi_thread", worker_threads = 2)]
async fn unreadable_subtitles_are_reported_and_the_track_stays() {
    let dir = tempfile::tempdir().unwrap();
    let url = wav(dir.path(), 1);
    let node = start();
    let mut socket = node.connect().await;
    let junk = json!({"data": "aGVsbG8=", "format": "srt"});
    let track = json!({"kind": "media", "id": "t1", "url": url, "subtitles": junk});
    for update in
        [json!({"track": track}), json!({"subtitles": junk}), json!({"subtitles": {"data": "?", "format": "ass"}})]
    {
        let (status, body) = node.update(update).await;
        assert_eq!((status, &body["track"]["id"]), (StatusCode::OK, &json!("t1")), "{body}");
        match next_event(&mut socket).await {
            Event::SubtitlesFailed(failed) => {
                assert_eq!(failed.track.id, "t1");
                assert!(!failed.reason.is_empty() && !failed.reason.contains("hello"), "{}", failed.reason);
            }
            other => panic!("expected the failure, got {other:?}"),
        }
    }
}

#[tokio::test(flavor = "multi_thread", worker_threads = 2)]
async fn updates_that_cannot_apply_are_refused_whole() {
    let node = start();
    let _socket = node.connect().await;
    let stream = json!({"streamKey": "k", "rtcServerId": "5", "token": "t", "endpoint": "e.invalid", "codec": "H264",
        "videoExtension": true, "rtx": true, "mode": "go_live"});
    let (status, body) = node.update(json!({"stream": stream})).await;
    assert_eq!(status, StatusCode::BAD_REQUEST, "{body}");
    assert!(body["message"].as_str().unwrap().contains("voice connection"), "refused for the right reason: {body}");
    let (status, body) = node.update(json!({"position": 10.0})).await;
    assert_eq!(status, StatusCode::BAD_REQUEST, "{body}");
    let (status, info) = node.call(Method::GET, "/v2/node", None).await;
    assert_eq!(status, StatusCode::OK);
    assert!(info["codecs"]["encode"].as_array().unwrap().iter().any(|c| c == "H264"), "{info}");
}

#[tokio::test]
async fn media_real_clip() {
    let h = start();
    let dir = tempfile::tempdir().unwrap();
    let path = dir.path().join("sample.mp4");
    straw_av::fixture::make_clip(&path, 160, 96, 10, 2.0, straw_av::codec::Codec::H264).unwrap();
    let (status, info) = h.call(Method::POST, "/v2/probe", Some(json!({"url":path}))).await;
    assert_eq!(status, StatusCode::OK);
    assert_eq!(info["video"]["codec"], "h264");
    assert_eq!(info["video"]["width"], 160);
    assert!(info["duration"].as_f64().unwrap() > 1.8);
    let res = h
        .http
        .post(format!("http://{}/v2/still", h.base))
        .bearer_auth(TOKEN)
        .json(&json!({"url":path,"at":1.1,"maxWidth":81}))
        .send()
        .await
        .unwrap();
    assert_eq!(res.status(), StatusCode::OK);
    assert_eq!(res.headers()["content-type"], "image/jpeg");
    let bytes = res.bytes().await.unwrap();
    assert!(bytes.starts_with(&[255, 216]) && bytes.ends_with(&[255, 217]));
    let sof = bytes.windows(2).position(|w| w == [255, 192]).unwrap();
    assert_eq!(&bytes[sof + 5..sof + 9], &[0, 48, 0, 80]);
}

#[tokio::test]
async fn media_failure_is_private() {
    let h = start();
    for route in ["probe", "still"] {
        let mut body =
            json!({"url":"file:///hidden-dir/secret.mp4?token=private","headers":[["X-Secret","confidential"]]});
        if route == "still" {
            body["at"] = json!(0);
        }
        let (status, error) = h.call(Method::POST, &format!("/v2/{route}"), Some(body)).await;
        assert_eq!(status, StatusCode::UNPROCESSABLE_ENTITY);
        assert!(error["message"].is_string());
        for secret in ["file:", "hidden-dir", "secret", "token", "private", "X-Secret", "confidential"] {
            assert!(!error.to_string().contains(secret));
        }
    }
}
