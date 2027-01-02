//! Sessions (one per client connection, resumable) and their players.

use std::collections::HashMap;
use std::sync::{Arc, Mutex, MutexGuard, PoisonError, Weak};
use std::time::Duration;

use straw_protocol::{GuildId, Player, PlayerUpdateMessage, Ready, ServerMessage, SessionId, SessionInfo, VERSION};
use tokio::sync::mpsc::UnboundedSender;
use tokio_util::sync::CancellationToken;

use crate::engine::{Engine, EnginePlayer, EventSink};
use crate::error::ApiError;
use crate::replay::ReplayBuffer;

/// Default resume timeout when a client enables resuming without naming one, in seconds.
pub(crate) const DEFAULT_RESUME_TIMEOUT: f64 = 60.0;

fn lock<T>(mutex: &Mutex<T>) -> MutexGuard<'_, T> {
    mutex.lock().unwrap_or_else(PoisonError::into_inner)
}

/// One WebSocket connection attached to a session.
pub(crate) struct Conn {
    pub id: u64,
    pub tx: UnboundedSender<ServerMessage>,
    /// Cancelled to close this connection (another one took the session over, or shutdown).
    pub close: CancellationToken,
}

struct Outbox {
    conn: Option<Conn>,
    replay: ReplayBuffer,
    /// Bumped on every attach and detach, so a stale expiry timer knows it is stale.
    generation: u64,
}

/// What the socket task must do after its connection left the session.
pub(crate) enum Detached {
    /// Another connection had already taken the session over: nothing.
    Superseded,
    /// Hold the players; expire the session after `timeout` unless the generation moved on.
    Hold { generation: u64, timeout: Duration },
    /// Resuming is off: drop the session now.
    Drop,
}

/// A player and the lock that serializes its commands.
pub(crate) struct PlayerSlot {
    pub player: Arc<dyn EnginePlayer>,
    /// Held for the length of each command; `false` once destroyed.
    alive: tokio::sync::Mutex<bool>,
}

impl PlayerSlot {
    /// Waits for the player's turn; 404 if it was destroyed meanwhile.
    pub(crate) async fn command(&self) -> Result<tokio::sync::MutexGuard<'_, bool>, ApiError> {
        let guard = self.alive.lock().await;
        if *guard { Ok(guard) } else { Err(ApiError::not_found("Player not found")) }
    }

    /// Destroys the player once, after any running command.
    pub(crate) async fn destroy(&self) {
        let mut alive = self.alive.lock().await;
        if std::mem::replace(&mut *alive, false) {
            self.player.destroy().await;
        }
    }
}

/// A client session: its players, its socket (or replay buffer) and its resume settings.
pub(crate) struct Session {
    pub id: SessionId,
    /// The client's Discord user id (its `User-Id`), for voice identify.
    pub user: String,
    outbox: Mutex<Outbox>,
    players: Mutex<HashMap<GuildId, Arc<PlayerSlot>>>,
    resume: Mutex<SessionInfo>,
    /// Cancelled when the session ends; stops its ticker.
    pub ended: CancellationToken,
}

impl Session {
    pub(crate) fn new(id: SessionId, user: String, replay_capacity: usize) -> Arc<Self> {
        Arc::new(Self {
            id,
            user,
            outbox: Mutex::new(Outbox { conn: None, replay: ReplayBuffer::new(replay_capacity), generation: 0 }),
            players: Mutex::new(HashMap::new()),
            resume: Mutex::new(SessionInfo { resuming: false, timeout: DEFAULT_RESUME_TIMEOUT }),
            ended: CancellationToken::new(),
        })
    }

    /// Sends to the socket, or holds for a resume while there is none.
    pub(crate) fn send(&self, message: ServerMessage) {
        let mut outbox = lock(&self.outbox);
        let message = match &outbox.conn {
            Some(conn) => match conn.tx.send(message) {
                Ok(()) => return,
                // The writer is gone; the connection is about to detach. Keep the message.
                Err(failed) => failed.0,
            },
            None => message,
        };
        outbox.replay.push(message);
    }

    /// Sends only if a socket is attached (periodic `stats`).
    pub(crate) fn send_live(&self, message: ServerMessage) {
        if let Some(conn) = &lock(&self.outbox).conn {
            let _ = conn.tx.send(message);
        }
    }

    /// Attaches a connection: `ready` first, then the held messages, then live traffic.
    /// A connection already attached is closed (the new one takes over).
    pub(crate) fn attach(&self, conn: Conn, resumed: bool) {
        let mut outbox = lock(&self.outbox);
        if let Some(old) = outbox.conn.take() {
            old.close.cancel();
        }
        let ready = Ready { resumed, session_id: self.id.clone(), version: VERSION.to_owned() };
        let _ = conn.tx.send(ServerMessage::Ready(ready));
        for message in outbox.replay.drain() {
            let _ = conn.tx.send(message);
        }
        outbox.conn = Some(conn);
        outbox.generation += 1;
    }

    /// Detaches connection `conn_id` if it is still the attached one.
    pub(crate) fn detach(&self, conn_id: u64) -> Detached {
        let mut outbox = lock(&self.outbox);
        if outbox.conn.as_ref().is_none_or(|c| c.id != conn_id) {
            return Detached::Superseded;
        }
        outbox.conn = None;
        outbox.generation += 1;
        let resume = *lock(&self.resume);
        if resume.resuming {
            Detached::Hold { generation: outbox.generation, timeout: Duration::from_secs_f64(resume.timeout) }
        } else {
            outbox.replay.clear();
            Detached::Drop
        }
    }

    /// Whether the session is still detached since `generation` (its expiry is due).
    pub(crate) fn still_detached(&self, generation: u64) -> bool {
        let outbox = lock(&self.outbox);
        outbox.conn.is_none() && outbox.generation == generation
    }

    /// Closes the attached connection, if any.
    pub(crate) fn close_connection(&self) {
        if let Some(conn) = &lock(&self.outbox).conn {
            conn.close.cancel();
        }
    }

    pub(crate) fn resume_settings(&self) -> SessionInfo {
        *lock(&self.resume)
    }

    pub(crate) fn set_resume(&self, info: SessionInfo) {
        *lock(&self.resume) = info;
    }

    pub(crate) fn player(&self, guild: &GuildId) -> Option<Arc<PlayerSlot>> {
        lock(&self.players).get(guild).cloned()
    }

    /// The guild's player, made by `engine` if it does not exist yet.
    pub(crate) fn player_or_create(self: &Arc<Self>, guild: &GuildId, engine: &dyn Engine) -> Arc<PlayerSlot> {
        let mut players = lock(&self.players);
        if let Some(slot) = players.get(guild) {
            return slot.clone();
        }
        let weak: Weak<Self> = Arc::downgrade(self);
        let sink = EventSink::new(guild.clone(), move |message| {
            if let Some(session) = weak.upgrade() {
                session.send(message);
            }
        });
        let player: Arc<dyn EnginePlayer> = Arc::from(engine.create(guild.clone(), &self.user, sink));
        tracing::info!(session = %crate::session::tag(self.id.as_str()), %guild, "player created");
        let slot = Arc::new(PlayerSlot { player, alive: tokio::sync::Mutex::new(true) });
        players.insert(guild.clone(), slot.clone());
        slot
    }

    pub(crate) fn remove_player(&self, guild: &GuildId) -> Option<Arc<PlayerSlot>> {
        lock(&self.players).remove(guild)
    }

    pub(crate) fn snapshots(&self) -> Vec<Player> {
        let slots: Vec<_> = lock(&self.players).values().cloned().collect();
        let mut players: Vec<Player> = slots.iter().map(|s| s.player.snapshot()).collect();
        players.sort_by(|a, b| a.guild_id.cmp(&b.guild_id));
        players
    }

    /// Sends every player's state now.
    pub(crate) fn send_player_updates(&self) {
        for player in self.snapshots() {
            self.send(ServerMessage::PlayerUpdate(PlayerUpdateMessage {
                guild_id: player.guild_id,
                state: player.state,
            }));
        }
    }

    /// Ends the session: stops its ticker and connection, destroys every player.
    pub(crate) async fn end(&self) {
        self.ended.cancel();
        self.close_connection();
        let slots: Vec<_> = lock(&self.players).drain().map(|(_, slot)| slot).collect();
        for slot in slots {
            slot.destroy().await;
        }
        tracing::info!(session = %crate::session::tag(self.id.as_str()), "session ended");
    }
}

/// Every session the node holds.
#[derive(Default)]
pub(crate) struct Registry {
    sessions: Mutex<HashMap<SessionId, Arc<Session>>>,
}

impl Registry {
    pub(crate) fn get(&self, id: &SessionId) -> Option<Arc<Session>> {
        lock(&self.sessions).get(id).cloned()
    }

    pub(crate) fn insert(&self, session: Arc<Session>) {
        lock(&self.sessions).insert(session.id.clone(), session);
    }

    /// Removes `session` if it is still the one registered under its id.
    pub(crate) fn remove(&self, session: &Arc<Session>) -> bool {
        let mut sessions = lock(&self.sessions);
        if sessions.get(&session.id).is_some_and(|s| Arc::ptr_eq(s, session)) {
            sessions.remove(&session.id);
            true
        } else {
            false
        }
    }

    /// Attaches `conn` to the held session `id`, if there is one; atomic with [`Self::expire`].
    pub(crate) fn resume(&self, id: &SessionId, conn: Conn) -> Result<Arc<Session>, Conn> {
        let sessions = lock(&self.sessions);
        match sessions.get(id) {
            Some(session) => {
                session.attach(conn, true);
                Ok(session.clone())
            }
            None => Err(conn),
        }
    }

    /// Removes `session` if it is still detached since `generation`; atomic with [`Self::resume`].
    pub(crate) fn expire(&self, session: &Arc<Session>, generation: u64) -> bool {
        let mut sessions = lock(&self.sessions);
        let current = sessions.get(&session.id).is_some_and(|s| Arc::ptr_eq(s, session));
        if current && session.still_detached(generation) {
            sessions.remove(&session.id);
            true
        } else {
            false
        }
    }

    pub(crate) fn all(&self) -> Vec<Arc<Session>> {
        lock(&self.sessions).values().cloned().collect()
    }

    pub(crate) fn take_all(&self) -> Vec<Arc<Session>> {
        lock(&self.sessions).drain().map(|(_, s)| s).collect()
    }
}

/// A session id as logs show it: a stable tag that tells sessions apart without being the id
/// (which resumes the session).
pub(crate) fn tag(id: &str) -> String {
    use std::hash::{Hash, Hasher};
    let mut hasher = std::hash::DefaultHasher::new();
    id.hash(&mut hasher);
    format!("{:08x}", hasher.finish() & 0xffff_ffff)
}
