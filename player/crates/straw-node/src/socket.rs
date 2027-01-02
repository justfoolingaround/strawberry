//! `GET /v1/websocket`: one client connection, its session, and the periodic messages.

use std::sync::atomic::Ordering;
use std::sync::{Arc, Weak};

use axum::extract::State;
use axum::extract::ws::rejection::WebSocketUpgradeRejection;
use axum::extract::ws::{Message, WebSocket, WebSocketUpgrade};
use axum::http::HeaderMap;
use axum::response::Response;
use futures_util::{SinkExt, StreamExt};
use rand::Rng;
use rand::distr::Alphanumeric;
use straw_protocol::{ServerMessage, SessionId};
use tokio::time::{Instant, MissedTickBehavior, interval_at};

use crate::AppState;
use crate::error::ApiError;
use crate::session::{Conn, Detached, Session};

fn header<'a>(headers: &'a HeaderMap, name: &str) -> Option<&'a str> {
    headers.get(name).and_then(|v| v.to_str().ok()).filter(|v| !v.is_empty())
}

fn new_session_id() -> SessionId {
    SessionId(rand::rng().sample_iter(&Alphanumeric).take(16).map(char::from).collect())
}

/// Upgrades to the client's WebSocket. Needs `User-Id`; `Session-Id` asks to resume.
pub(crate) async fn upgrade(
    State(app): State<Arc<AppState>>,
    headers: HeaderMap,
    ws: Result<WebSocketUpgrade, WebSocketUpgradeRejection>,
) -> Result<Response, ApiError> {
    let ws = ws.map_err(|rejection| ApiError::new(rejection.status(), rejection.body_text()))?;
    let user = header(&headers, "User-Id").ok_or_else(|| ApiError::bad_request("Missing User-Id header"))?.to_owned();
    let client = header(&headers, "Client-Name").unwrap_or("unknown").to_owned();
    let resume = header(&headers, "Session-Id").map(SessionId::from);
    Ok(ws.on_upgrade(move |socket| run(app, socket, Client { user, name: client, resume })))
}

struct Client {
    user: String,
    name: String,
    resume: Option<SessionId>,
}

/// Attaches the connection to its (resumed or new) session.
fn open_session(app: &Arc<AppState>, conn: Conn, user: &str, resume: Option<&SessionId>) -> (Arc<Session>, bool) {
    let conn = match resume {
        Some(id) => match app.registry.resume(id, conn) {
            Ok(session) => {
                session.send_player_updates();
                return (session, true);
            }
            Err(conn) => conn,
        },
        None => conn,
    };
    let session = Session::new(new_session_id(), user.to_owned(), app.config.replay_capacity);
    session.attach(conn, false);
    app.registry.insert(session.clone());
    tokio::spawn(ticker(app.clone(), Arc::downgrade(&session)));
    (session, false)
}

async fn run(app: Arc<AppState>, socket: WebSocket, client: Client) {
    let (tx, mut rx) = tokio::sync::mpsc::unbounded_channel();
    let close = app.cancel.child_token();
    let conn_id = app.next_conn.fetch_add(1, Ordering::Relaxed);
    let conn = Conn { id: conn_id, tx, close: close.clone() };
    let (session, resumed) = open_session(&app, conn, &client.user, client.resume.as_ref());
    tracing::info!(session = %crate::session::tag(session.id.as_str()), user = %client.user, client = %client.name, resumed, "client connected");

    let (mut sink, mut stream) = socket.split();
    let writer = async {
        loop {
            tokio::select! {
                biased;
                () = close.cancelled() => {
                    let _ = sink.send(Message::Close(None)).await;
                    break;
                }
                message = rx.recv() => {
                    let Some(message) = message else { break };
                    let Ok(text) = serde_json::to_string(&message) else { continue };
                    if sink.send(Message::Text(text.into())).await.is_err() {
                        break;
                    }
                }
            }
        }
    };
    // The client sends nothing but control frames; read only to notice the close.
    let reader = async {
        while let Some(Ok(message)) = stream.next().await {
            if matches!(message, Message::Close(_)) {
                break;
            }
        }
    };
    tokio::select! {
        () = writer => {}
        () = reader => {}
    }
    left(&app, &session, conn_id).await;
}

/// The connection is gone: hold the session for a resume, or end it.
async fn left(app: &Arc<AppState>, session: &Arc<Session>, conn_id: u64) {
    match session.detach(conn_id) {
        Detached::Superseded => {
            tracing::debug!(session = %crate::session::tag(session.id.as_str()), "replaced connection closed");
        }
        Detached::Drop => {
            tracing::info!(session = %crate::session::tag(session.id.as_str()), "client disconnected; resuming is off");
            if app.registry.remove(session) {
                session.end().await;
            }
        }
        Detached::Hold { generation, timeout } => {
            tracing::info!(session = %crate::session::tag(session.id.as_str()), timeout_s = timeout.as_secs_f64(), "client disconnected; holding");
            let (app, session) = (app.clone(), session.clone());
            tokio::spawn(async move {
                tokio::select! {
                    () = tokio::time::sleep(timeout) => {}
                    () = app.cancel.cancelled() => return,
                }
                if app.registry.expire(&session, generation) {
                    tracing::info!(session = %crate::session::tag(session.id.as_str()), "session expired unresumed");
                    session.end().await;
                }
            });
        }
    }
}

/// Sends each player's `playerUpdate` and the node `stats` periodically, until the session ends.
async fn ticker(app: Arc<AppState>, session: Weak<Session>) {
    let Some(ended) = session.upgrade().map(|s| s.ended.clone()) else { return };
    let (update_every, stats_every) = (app.config.player_update_interval, app.config.stats_interval);
    let mut updates = interval_at(Instant::now() + update_every, update_every);
    let mut stats = interval_at(Instant::now() + stats_every, stats_every);
    updates.set_missed_tick_behavior(MissedTickBehavior::Delay);
    stats.set_missed_tick_behavior(MissedTickBehavior::Delay);
    loop {
        tokio::select! {
            () = ended.cancelled() => break,
            _ = updates.tick() => {
                let Some(session) = session.upgrade() else { break };
                session.send_player_updates();
            }
            _ = stats.tick() => {
                let Some(session) = session.upgrade() else { break };
                session.send_live(ServerMessage::Stats(app.stats()));
            }
        }
    }
}
