//! `GET /v2/events`: a client's one connection, on which it is told what happens.

use std::sync::Arc;
use std::sync::atomic::Ordering;
use std::time::Duration;

use axum::Extension;
use axum::extract::ws::rejection::WebSocketUpgradeRejection;
use axum::extract::ws::{CloseFrame, Message, WebSocket, WebSocketUpgrade};
use axum::extract::{Query, State};
use axum::response::Response;
use futures_util::{SinkExt, StreamExt};
use serde::Deserialize;
use straw_protocol::{Draining, Ready, ServerMessage, VERSION};
use tokio::time::{Instant, MissedTickBehavior, interval_at, timeout};

use crate::AppState;
use crate::client::Client;
use crate::error::ApiError;
use crate::mailbox::Conn;

/// How long a client's sessions outlive its connection if it does not say, in seconds.
const DEFAULT_HOLD: f64 = 60.0;
/// The longest it may ask for: nobody is in control meanwhile.
const MAX_HOLD: f64 = 300.0;
/// The client sends nothing but control frames.
const MAX_MESSAGE: usize = 1024;
/// Silent for this many pings in a row, a client does not read any more.
const PINGS_UNANSWERED: u32 = 3;

/// Close code: another connection of the same client took this one's place.
const REPLACED: u16 = 4000;
/// Close code: the node is stopping, or the client fell too far behind.
const GOING_AWAY: u16 = 1001;

#[derive(Deserialize)]
pub(crate) struct Ask {
    /// Seconds the client's sessions go on for without it.
    #[serde(default = "default_hold")]
    hold: f64,
}

fn default_hold() -> f64 {
    DEFAULT_HOLD
}

pub(crate) async fn upgrade(
    State(app): State<Arc<AppState>>,
    Extension(client): Extension<Arc<Client>>,
    Query(ask): Query<Ask>,
    ws: Result<WebSocketUpgrade, WebSocketUpgradeRejection>,
) -> Result<Response, ApiError> {
    let ws = ws.map_err(|rejection| ApiError::bad_request(rejection.body_text()))?;
    if !(0.0..=MAX_HOLD).contains(&ask.hold) {
        return Err(ApiError::bad_request(format!("hold must be within 0..={MAX_HOLD} seconds")));
    }
    let hold = Duration::from_secs_f64(ask.hold);
    Ok(ws.max_message_size(MAX_MESSAGE).on_upgrade(async move |socket| {
        let sockets = app.sockets.clone();
        sockets.track_future(run(app, client, socket, hold)).await;
    }))
}

fn text(message: &ServerMessage) -> Message {
    Message::Text(serde_json::to_string(message).unwrap_or_default().into())
}

async fn run(app: Arc<AppState>, client: Arc<Client>, mut socket: WebSocket, hold: Duration) {
    let close = app.stop.now.child_token();
    let id = app.next_conn.fetch_add(1, Ordering::Relaxed);
    let resumed = client.attach(Conn { id, close: close.clone() });
    let name = &client.spec.name;
    tracing::info!(client = %name, resumed, "client connected");
    let ready = ServerMessage::Ready(Ready {
        version: VERSION.to_owned(),
        node: app.id.clone(),
        resumed,
        sessions: client.snapshots(),
    });
    let patience = app.config.ping_interval * PINGS_UNANSWERED;
    let mut pings = interval_at(Instant::now() + app.config.ping_interval, app.config.ping_interval);
    pings.set_missed_tick_behavior(MissedTickBehavior::Delay);
    let mut heard = Instant::now();
    let mut open = matches!(timeout(patience, socket.send(text(&ready))).await, Ok(Ok(())));
    if let Some(left) = app.time_left() {
        let draining = ServerMessage::Draining(Draining { left_ms: left.as_millis() as u64 });
        open = open && matches!(timeout(patience, socket.send(text(&draining))).await, Ok(Ok(())));
    }
    let (mut sink, mut stream) = socket.split();
    while open {
        let message = tokio::select! {
            biased;
            () = close.cancelled() => break,
            said = stream.next() => match said {
                Some(Ok(Message::Pong(mark))) => {
                    heard = Instant::now();
                    if let Ok(mark) = <[u8; 8]>::try_from(mark.as_ref()) {
                        client.mailbox.read(id, u64::from_be_bytes(mark));
                    }
                    continue;
                }
                Some(Ok(Message::Close(_)) | Err(_)) | None => break,
                Some(Ok(_)) => {
                    heard = Instant::now();
                    continue;
                }
            },
            _ = pings.tick() => {
                if heard.elapsed() >= patience {
                    tracing::warn!(client = %name, "the client reads nothing any more; letting it go");
                    break;
                }
                Message::Ping(client.mailbox.mark().to_be_bytes().to_vec().into())
            }
            message = client.mailbox.next(id) => text(&message),
        };
        // A peer that reads nothing blocks this once the buffers between are full.
        open = matches!(timeout(patience, sink.send(message)).await, Ok(Ok(())));
    }
    let (code, reason) = if client.mailbox.attached(id) {
        (GOING_AWAY, "")
    } else {
        (REPLACED, "another connection with this token took over")
    };
    let farewell = Message::Close(Some(CloseFrame { code, reason: reason.into() }));
    drop(timeout(Duration::from_secs(1), sink.send(farewell)).await);
    left(&app, client, id, hold);
}

/// Connection `id` is gone: the client has `hold` to come back before its sessions end.
fn left(app: &Arc<AppState>, client: Arc<Client>, id: u64, hold: Duration) {
    let Some(generation) = client.mailbox.detach(id) else {
        tracing::info!(client = %client.spec.name, "the client has a newer connection");
        return;
    };
    tracing::info!(client = %client.spec.name, hold_s = hold.as_secs_f64(), "client disconnected");
    let app = app.clone();
    tokio::spawn(async move {
        tokio::select! {
            () = tokio::time::sleep(hold) => {}
            () = app.stop.now.cancelled() => return,
        }
        let sessions = client.expire(generation);
        if !sessions.is_empty() {
            tracing::warn!(client = %client.spec.name, sessions = sessions.len(), "the client did not come back; ending its sessions");
        }
        for (session, slot) in sessions {
            app.end(&client, &session, &slot).await;
        }
    });
}
