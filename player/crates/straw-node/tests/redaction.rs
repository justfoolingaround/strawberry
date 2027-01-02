//! The node's logs never carry the password, tokens, headers or full URLs (even at TRACE).
//!
//! Only `straw_node`'s own events are captured: dependencies such as tungstenite log raw
//! handshakes (headers included) at TRACE, so a real subscriber must not enable TRACE for them.

use std::io::Write;
use std::sync::{Arc, Mutex};
use std::time::Duration;

use serde_json::json;
use straw_node::fake::FakeEngine;
use straw_node::{Node, NodeConfig};
use tokio_util::sync::CancellationToken;

#[derive(Clone, Default)]
struct Captured(Arc<Mutex<Vec<u8>>>);

impl Write for Captured {
    fn write(&mut self, buf: &[u8]) -> std::io::Result<usize> {
        self.0.lock().unwrap().extend_from_slice(buf);
        Ok(buf.len())
    }

    fn flush(&mut self) -> std::io::Result<()> {
        Ok(())
    }
}

#[tokio::test]
async fn logs_hold_no_secrets() {
    let captured = Captured::default();
    let writer = captured.clone();
    tracing_subscriber::fmt()
        .with_env_filter("straw_node=trace")
        .with_ansi(false)
        .with_writer(move || writer.clone())
        .init();

    let mut config = NodeConfig::new("PASSWORD-SECRET", "test");
    config.bind = "127.0.0.1:0".parse().unwrap();
    let bound = Node::new(config).bind().await.unwrap();
    let addr = bound.local_addr().unwrap();
    let cancel = CancellationToken::new();
    let server = tokio::spawn(bound.serve(Arc::new(FakeEngine::new()), cancel.clone()));

    let mut request = tokio_tungstenite::tungstenite::client::IntoClientRequest::into_client_request(format!(
        "ws://{addr}/v1/websocket"
    ))
    .unwrap();
    request.headers_mut().insert("Authorization", "PASSWORD-SECRET".parse().unwrap());
    request.headers_mut().insert("User-Id", "42".parse().unwrap());
    let (mut ws, _) = tokio_tungstenite::connect_async(request).await.unwrap();
    let ready = futures_util::StreamExt::next(&mut ws).await.unwrap().unwrap();
    let ready: serde_json::Value = serde_json::from_str(ready.to_text().unwrap()).unwrap();
    let session = ready["sessionId"].as_str().unwrap().to_owned();

    let body = json!({
        "voice": {"token": "VOICE-TOKEN-SECRET", "endpoint": "voice-endpoint.example.invalid",
                  "sessionId": "DISCORD-SESSION-SECRET", "channelId": "7"},
        "track": {"kind": "media", "id": "t", "url": "https://media.example.invalid/PATH-SECRET?sig=QUERY-SECRET",
                  "headers": [["Cookie", "HEADER-SECRET"]],
                  "audioUrl": "https://media.example.invalid/AUDIO-SECRET", "audioHeaders": [["X", "AUDIO-HEADER-SECRET"]]}
    });
    let http = reqwest::Client::new();
    let status = http
        .patch(format!("http://{addr}/v1/sessions/{session}/players/1001?noReplace=QUERY-SECRET-2"))
        .header("Authorization", "PASSWORD-SECRET")
        .json(&body)
        .send()
        .await
        .unwrap()
        .status();
    assert_eq!(status, reqwest::StatusCode::BAD_REQUEST, "bad query value is rejected");
    let status = http
        .patch(format!("http://{addr}/v1/sessions/{session}/players/1001"))
        .header("Authorization", "PASSWORD-SECRET")
        .json(&body)
        .send()
        .await
        .unwrap()
        .status();
    assert!(status.is_success());
    let _ = http.get(format!("http://{addr}/v1/info")).header("Authorization", "WRONG-SECRET").send().await;
    tokio::time::sleep(Duration::from_millis(50)).await;
    drop(ws);
    cancel.cancel();
    server.await.unwrap().unwrap();

    let logs = String::from_utf8(captured.0.lock().unwrap().clone()).unwrap();
    assert!(logs.contains("player update"), "the update was logged at all: {logs}");
    assert!(logs.contains("https://media.example.invalid"), "the host is logged");
    assert!(!logs.contains("SECRET"), "a secret leaked into the logs:\n{logs}");
    assert!(!logs.contains("voice-endpoint"), "the voice endpoint is not logged:\n{logs}");
    assert!(!logs.contains(&session), "the node session id (it resumes the session) is not logged:\n{logs}");
}
