//! What a client is yet to be told, whether or not it is connected.
//!
//! It stays small whatever the client does: of the periodic messages only the newest of each
//! session is kept, and events are bounded. An event is kept until the client is known to have
//! read it (it answered a later ping), so one that was lost with a connection is sent again on
//! the next: a client may see an event twice, but never misses one unknowingly.

use std::collections::VecDeque;
use std::sync::{Mutex, MutexGuard, PoisonError};

use straw_protocol::{Event, EventMessage, ServerMessage};
use tokio::sync::Notify;
use tokio_util::sync::CancellationToken;

/// One connection of a client.
#[derive(Debug, Clone)]
pub(crate) struct Conn {
    pub id: u64,
    /// Cancelled to close it.
    pub close: CancellationToken,
}

#[derive(Default)]
struct State {
    waiting: VecDeque<ServerMessage>,
    /// Events sent on the present connection and not known to have been read, by number.
    sent: VecDeque<(u64, ServerMessage)>,
    /// Messages handed out so far.
    count: u64,
    conn: Option<Conn>,
    /// Bumped on every attach and detach, so a stale expiry timer knows it is stale.
    generation: u64,
    /// Whether the client has been connected and has missed no event since.
    whole: bool,
}

pub(crate) struct Mailbox {
    state: Mutex<State>,
    wake: Notify,
    /// Events held at most.
    capacity: usize,
}

/// Whether nothing newer makes this message worthless.
fn is_event(message: &ServerMessage) -> bool {
    match message {
        ServerMessage::Event(EventMessage { event, .. }) => !matches!(event, Event::KeyframeRequested(_)),
        ServerMessage::Ready(_) | ServerMessage::Draining(_) => true,
        ServerMessage::SessionUpdate(_) | ServerMessage::Stats(_) => false,
    }
}

/// Whether `newer` says all that `older` did.
fn replaces(newer: &ServerMessage, older: &ServerMessage) -> bool {
    match (newer, older) {
        (ServerMessage::Stats(_), ServerMessage::Stats(_)) => true,
        (ServerMessage::SessionUpdate(new), ServerMessage::SessionUpdate(old)) => new.session_id == old.session_id,
        (ServerMessage::Event(new), ServerMessage::Event(old)) => {
            new.session_id == old.session_id
                && matches!((&new.event, &old.event), (Event::KeyframeRequested(_), Event::KeyframeRequested(_)))
        }
        _ => false,
    }
}

impl Mailbox {
    pub(crate) fn new(capacity: usize) -> Self {
        Self { state: Mutex::default(), wake: Notify::new(), capacity }
    }

    fn lock(&self) -> MutexGuard<'_, State> {
        self.state.lock().unwrap_or_else(PoisonError::into_inner)
    }

    /// Sends `message`, or holds it while there is no connection.
    pub(crate) fn push(&self, message: ServerMessage) {
        let mut state = self.lock();
        if is_event(&message) {
            let held = state.sent.len() + state.waiting.iter().filter(|m| is_event(m)).count();
            if held >= self.capacity {
                // It reads far slower than things happen: it starts anew from what is then.
                state.waiting.clear();
                state.sent.clear();
                state.whole = false;
                if let Some(conn) = &state.conn {
                    conn.close.cancel();
                }
                return;
            }
        } else {
            if state.conn.is_none() && matches!(message, ServerMessage::Stats(_)) {
                return;
            }
            state.waiting.retain(|older| !replaces(&message, older));
        }
        state.waiting.push_back(message);
        drop(state);
        self.wake.notify_one();
    }

    /// The client's connection from now on; one it had is closed. Returns whether the client
    /// misses nothing: what it was not told follows.
    pub(crate) fn attach(&self, conn: Conn) -> bool {
        let mut state = self.lock();
        if let Some(old) = state.conn.replace(conn) {
            old.close.cancel();
        }
        state.generation += 1;
        while let Some((_, unread)) = state.sent.pop_back() {
            state.waiting.push_front(unread);
        }
        std::mem::replace(&mut state.whole, true)
    }

    /// Connection `id` is gone; the new generation, unless another had taken its place.
    pub(crate) fn detach(&self, id: u64) -> Option<u64> {
        let mut state = self.lock();
        if state.conn.as_ref().is_none_or(|c| c.id != id) {
            return None;
        }
        state.conn = None;
        state.generation += 1;
        state.waiting.retain(|m| !matches!(m, ServerMessage::Stats(_)));
        Some(state.generation)
    }

    /// Whether `id` is the client's connection.
    pub(crate) fn attached(&self, id: u64) -> bool {
        self.lock().conn.as_ref().is_some_and(|c| c.id == id)
    }

    /// Forgets everything if there was no connection since `generation`.
    pub(crate) fn expire(&self, generation: u64) -> bool {
        let mut state = self.lock();
        let due = state.conn.is_none() && state.generation == generation;
        if due {
            state.waiting.clear();
            state.sent.clear();
            state.whole = false;
        }
        due
    }

    /// The next message for connection `id`, as soon as there is one. Safe to cancel.
    pub(crate) async fn next(&self, id: u64) -> ServerMessage {
        loop {
            if let Some(message) = self.take(id) {
                return message;
            }
            self.wake.notified().await;
        }
    }

    fn take(&self, id: u64) -> Option<ServerMessage> {
        let mut state = self.lock();
        if state.conn.as_ref().is_none_or(|c| c.id != id) {
            return None;
        }
        let message = state.waiting.pop_front()?;
        state.count += 1;
        if is_event(&message) {
            let number = state.count;
            state.sent.push_back((number, message.clone()));
        }
        Some(message)
    }

    /// How many messages were handed out: a ping carries it, and its answer proves them read.
    pub(crate) fn mark(&self) -> u64 {
        self.lock().count
    }

    /// Connection `id` has read the first `count` messages.
    pub(crate) fn read(&self, id: u64, count: u64) {
        let mut state = self.lock();
        if state.conn.as_ref().is_some_and(|c| c.id == id) {
            state.sent.retain(|(number, _)| *number > count);
        }
    }
}

#[cfg(test)]
mod tests {
    use straw_protocol::{
        ConnectionLost, Cpu, Event, EventMessage, KeyframeRequested, Memory, ServerMessage, SessionState,
        SessionUpdateMessage, Stats,
    };
    use tokio_util::sync::CancellationToken;

    use super::{Conn, Mailbox};

    fn update(session: &str, position: f64) -> ServerMessage {
        let mut state = SessionState::idle(0);
        state.position = position;
        ServerMessage::SessionUpdate(SessionUpdateMessage { session_id: session.into(), state })
    }

    fn event(session: &str) -> ServerMessage {
        let event = Event::ConnectionLost(ConnectionLost { connection: straw_protocol::Connection::Voice });
        ServerMessage::Event(EventMessage { session_id: session.into(), event })
    }

    fn keyframe() -> ServerMessage {
        let event = Event::KeyframeRequested(KeyframeRequested {});
        ServerMessage::Event(EventMessage { session_id: "a".into(), event })
    }

    fn stats(sessions: u32) -> ServerMessage {
        ServerMessage::Stats(Stats {
            sessions,
            playing: 0,
            uptime_ms: 0,
            cpu: Cpu::default(),
            memory: Memory::default(),
            streams: vec![],
        })
    }

    fn conn(id: u64) -> Conn {
        Conn { id, close: CancellationToken::new() }
    }

    fn all(mailbox: &Mailbox, id: u64) -> Vec<ServerMessage> {
        std::iter::from_fn(|| mailbox.take(id)).collect()
    }

    #[test]
    fn only_the_newest_of_periodic_messages_waits() {
        let mailbox = Mailbox::new(8);
        mailbox.attach(conn(1));
        for n in 0..100 {
            mailbox.push(update("a", f64::from(n)));
            mailbox.push(stats(n));
            mailbox.push(keyframe());
            mailbox.push(update("b", 5.0));
        }
        assert_eq!(all(&mailbox, 1), vec![update("a", 99.0), stats(99), keyframe(), update("b", 5.0)]);
    }

    #[test]
    fn events_outlive_a_connection_until_they_were_read() {
        let mailbox = Mailbox::new(8);
        assert!(!mailbox.attach(conn(1)), "nobody was here before");
        mailbox.push(event("read"));
        assert_eq!(all(&mailbox, 1).len(), 1);
        mailbox.read(1, mailbox.mark());
        mailbox.push(event("sent"));
        assert_eq!(all(&mailbox, 1).len(), 1);
        mailbox.push(event("waiting"));
        mailbox.push(stats(1));
        mailbox.detach(1).expect("it was the connection");
        mailbox.push(event("away"));
        mailbox.push(stats(2));
        assert!(mailbox.attach(conn(2)), "nothing was missed");
        assert_eq!(all(&mailbox, 2), vec![event("sent"), event("waiting"), event("away")], "in order, without stats");
    }

    #[test]
    fn a_client_that_falls_far_behind_is_let_go_and_starts_anew() {
        let mailbox = Mailbox::new(4);
        let first = conn(1);
        mailbox.attach(first.clone());
        for _ in 0..3 {
            mailbox.push(event("a"));
        }
        assert_eq!(all(&mailbox, 1).len(), 3, "sent but never confirmed");
        mailbox.push(event("a"));
        assert!(!first.close.is_cancelled());
        mailbox.push(event("a"));
        assert!(first.close.is_cancelled());
        mailbox.detach(1);
        assert!(!mailbox.attach(conn(2)), "it is told that it missed something");
        assert!(all(&mailbox, 2).is_empty());
    }

    #[test]
    fn a_new_connection_takes_over() {
        let mailbox = Mailbox::new(4);
        let first = conn(1);
        mailbox.attach(first.clone());
        mailbox.attach(conn(2));
        assert!(first.close.is_cancelled());
        mailbox.push(event("a"));
        assert!(all(&mailbox, 1).is_empty(), "the old one gets nothing more");
        assert_eq!(mailbox.detach(1), None);
        assert_eq!(all(&mailbox, 2).len(), 1);
    }

    #[test]
    fn expiry_is_for_the_connection_that_left() {
        let mailbox = Mailbox::new(4);
        mailbox.attach(conn(1));
        let left = mailbox.detach(1).unwrap();
        mailbox.push(event("a"));
        mailbox.attach(conn(2));
        assert!(!mailbox.expire(left), "it came back");
        let left = mailbox.detach(2).unwrap();
        assert!(mailbox.expire(left));
        assert!(!mailbox.attach(conn(3)), "what was held is gone");
    }
    #[test]
    fn a_timer_of_an_earlier_absence_ends_nothing() {
        let mailbox = Mailbox::new(8);
        let conn = |id| Conn { id, close: CancellationToken::new() };
        mailbox.attach(conn(1));
        let first = mailbox.detach(1).unwrap();
        mailbox.attach(conn(2));
        let second = mailbox.detach(2).unwrap();
        assert!(!mailbox.expire(first), "the client was back since");
        assert!(mailbox.expire(second));
    }
}
