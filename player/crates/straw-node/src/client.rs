//! A client at work: its connection, and the sessions only it can see.

use std::collections::HashMap;
use std::sync::{Arc, Mutex, MutexGuard, PoisonError, Weak};

use straw_protocol::{ServerMessage, Session, SessionId, SessionUpdateMessage, StreamStats};
use tokio::sync::OwnedMutexGuard;

use crate::admission::Demand;
use crate::clients::ClientSpec;
use crate::engine::{Engine, EnginePlayer, EventSink};
use crate::error::ApiError;
use crate::mailbox::{Conn, Mailbox};

pub(crate) fn lock<T>(mutex: &Mutex<T>) -> MutexGuard<'_, T> {
    mutex.lock().unwrap_or_else(PoisonError::into_inner)
}

/// A session's player, and the lock that gives its commands turns.
pub(crate) struct Slot {
    pub player: Arc<dyn EnginePlayer>,
    /// Held for the length of each command.
    turn: Arc<tokio::sync::Mutex<Turn>>,
}

/// What the command in hand may use.
pub(crate) struct Turn {
    /// False once the session ended.
    alive: bool,
    /// What the session's stream asks of the machine.
    pub demand: Demand,
}

impl Slot {
    /// Waits for a command's turn; 404 if the session ended meanwhile.
    pub(crate) async fn command(&self) -> Result<OwnedMutexGuard<Turn>, ApiError> {
        let turn = self.turn.clone().lock_owned().await;
        if turn.alive { Ok(turn) } else { Err(no_session()) }
    }

    /// Ends the player once, after any running command.
    pub(crate) async fn end(&self) {
        let mut turn = self.turn.lock().await;
        if std::mem::replace(&mut turn.alive, false) {
            self.player.destroy().await;
        }
    }
}

/// What a client is told of a session that is not there, or is another's.
pub(crate) fn no_session() -> ApiError {
    ApiError::not_found("there is no such session")
}

#[derive(Default)]
struct Sessions {
    slots: HashMap<SessionId, Arc<Slot>>,
    /// Whether the client is connected, or was a moment ago.
    open: bool,
}

/// One of the node's clients.
pub(crate) struct Client {
    pub spec: ClientSpec,
    pub mailbox: Mailbox,
    /// Locked before the mailbox, where both are.
    sessions: Mutex<Sessions>,
}

impl Client {
    pub(crate) fn new(spec: ClientSpec, capacity: usize) -> Arc<Self> {
        Arc::new(Self { spec, mailbox: Mailbox::new(capacity), sessions: Mutex::default() })
    }

    /// The client's connection from now on; whether it missed nothing.
    pub(crate) fn attach(&self, conn: Conn) -> bool {
        let mut sessions = lock(&self.sessions);
        sessions.open = true;
        self.mailbox.attach(conn)
    }

    /// The sessions of a client that did not come back since `generation`, which are to end.
    pub(crate) fn expire(&self, generation: u64) -> Vec<(SessionId, Arc<Slot>)> {
        let mut sessions = lock(&self.sessions);
        if !self.mailbox.expire(generation) {
            return Vec::new();
        }
        sessions.open = false;
        sessions.slots.drain().collect()
    }

    /// Takes every session: the node stops.
    pub(crate) fn take_all(&self) -> Vec<(SessionId, Arc<Slot>)> {
        let mut sessions = lock(&self.sessions);
        sessions.open = false;
        sessions.slots.drain().collect()
    }

    pub(crate) fn count(&self) -> usize {
        lock(&self.sessions).slots.len()
    }

    pub(crate) fn slot(&self, id: &SessionId) -> Result<Arc<Slot>, ApiError> {
        lock(&self.sessions).slots.get(id).cloned().ok_or_else(no_session)
    }

    /// Makes session `id`. Its first turn is the caller's: no other command comes before.
    pub(crate) fn create(
        self: &Arc<Self>,
        id: &SessionId,
        engine: &dyn Engine,
    ) -> Result<(Arc<Slot>, OwnedMutexGuard<Turn>), ApiError> {
        let mut sessions = lock(&self.sessions);
        if !sessions.open {
            return Err(ApiError::conflict("connect to /v2/events first: a session ends without its client"));
        }
        if sessions.slots.contains_key(id) {
            return Err(ApiError::conflict("there is such a session already"));
        }
        if self.spec.sessions.is_some_and(|most| sessions.slots.len() >= most as usize) {
            return Err(ApiError::limit_reached("this client has as many sessions as it may have"));
        }
        let weak: Weak<Self> = Arc::downgrade(self);
        let sink = EventSink::new(id.clone(), move |message| {
            if let Some(client) = weak.upgrade() {
                client.mailbox.push(message);
            }
        });
        let turn = Arc::new(tokio::sync::Mutex::new(Turn { alive: true, demand: Demand::default() }));
        let first = turn.clone().try_lock_owned().map_err(|_| ApiError::internal("a new session was taken"))?;
        let slot = Arc::new(Slot { player: Arc::from(engine.create(id.clone(), sink)), turn });
        sessions.slots.insert(id.clone(), slot.clone());
        Ok((slot, first))
    }

    pub(crate) fn remove(&self, id: &SessionId) -> Option<Arc<Slot>> {
        lock(&self.sessions).slots.remove(id)
    }

    fn slots(&self) -> Vec<Arc<Slot>> {
        lock(&self.sessions).slots.values().cloned().collect()
    }

    /// Its sessions as they are now, in the order of their ids.
    pub(crate) fn snapshots(&self) -> Vec<Session> {
        let mut sessions: Vec<Session> = self.slots().iter().map(|s| s.player.snapshot()).collect();
        sessions.sort_by(|a, b| a.id.cmp(&b.id));
        sessions
    }

    /// What each of its sessions sent, and the rates since the last call.
    pub(crate) fn sample(&self) -> Vec<StreamStats> {
        let mut streams: Vec<StreamStats> = self.slots().iter().map(|s| s.player.stats()).collect();
        streams.sort_by(|a, b| a.session_id.cmp(&b.session_id));
        streams
    }

    /// Tells it the state of `session`.
    pub(crate) fn announce(&self, session: &Session) {
        self.mailbox.push(ServerMessage::SessionUpdate(SessionUpdateMessage {
            session_id: session.id.clone(),
            state: session.state.clone(),
        }));
    }
}

#[cfg(test)]
mod tests {
    use straw_protocol::ErrorCode;
    use tokio_util::sync::CancellationToken;

    use super::*;
    use crate::fake::FakeEngine;

    #[tokio::test]
    async fn a_command_that_waited_while_its_session_ended_finds_none() {
        let client = Client::new(ClientSpec::new("a", "a"), 8);
        client.attach(Conn { id: 1, close: CancellationToken::new() });
        let (slot, first) = client.create(&SessionId::from("s"), &FakeEngine::new()).unwrap();
        let (ending, waiting) = (slot.clone(), slot.clone());
        let ending = tokio::spawn(async move { ending.end().await });
        tokio::task::yield_now().await;
        let waiting = tokio::spawn(async move { waiting.command().await.map(|_| ()).map_err(|e| e.code) });
        tokio::task::yield_now().await;
        drop(first);
        ending.await.unwrap();
        assert_eq!(waiting.await.unwrap(), Err(ErrorCode::NotFound));
    }
}
