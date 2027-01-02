//! The bounded buffer that holds a session's messages while its socket is away.

use std::collections::VecDeque;

use straw_protocol::ServerMessage;

/// Messages held for a resume: at most `capacity`, dropping the oldest `playerUpdate` first and
/// never a lifecycle event (so it can exceed `capacity` only with lifecycle events).
/// `stats` are not held: the next periodic one follows soon after a resume.
#[derive(Debug)]
pub(crate) struct ReplayBuffer {
    items: VecDeque<ServerMessage>,
    capacity: usize,
}

impl ReplayBuffer {
    pub(crate) fn new(capacity: usize) -> Self {
        Self { items: VecDeque::new(), capacity }
    }

    pub(crate) fn push(&mut self, message: ServerMessage) {
        if matches!(message, ServerMessage::Stats(_)) {
            return;
        }
        self.items.push_back(message);
        while self.items.len() > self.capacity {
            match self.items.iter().position(|m| !m.is_lifecycle()) {
                Some(oldest) => {
                    self.items.remove(oldest);
                }
                None => break,
            }
        }
    }

    pub(crate) fn drain(&mut self) -> impl Iterator<Item = ServerMessage> + '_ {
        self.items.drain(..)
    }

    pub(crate) fn clear(&mut self) {
        self.items.clear();
    }
}

#[cfg(test)]
mod tests {
    use straw_protocol::{
        Cpu, Event, EventMessage, KeyframeRequested, Memory, PlayerState, PlayerUpdateMessage, ServerMessage, Stats,
    };

    use super::ReplayBuffer;

    fn update(position: f64) -> ServerMessage {
        let mut state = PlayerState::idle(0);
        state.position = position;
        ServerMessage::PlayerUpdate(PlayerUpdateMessage { guild_id: "1".into(), state })
    }

    fn event() -> ServerMessage {
        ServerMessage::Event(EventMessage {
            guild_id: "1".into(),
            event: Event::KeyframeRequested(KeyframeRequested {}),
        })
    }

    fn positions(buffer: &mut ReplayBuffer) -> Vec<Option<f64>> {
        buffer
            .drain()
            .map(|m| match m {
                ServerMessage::PlayerUpdate(u) => Some(u.state.position),
                _ => None,
            })
            .collect()
    }

    #[test]
    fn drops_oldest_player_update_first() {
        let mut buffer = ReplayBuffer::new(3);
        buffer.push(update(1.0));
        buffer.push(event());
        buffer.push(update(2.0));
        buffer.push(update(3.0));
        assert_eq!(positions(&mut buffer), vec![None, Some(2.0), Some(3.0)]);
    }

    #[test]
    fn never_drops_lifecycle_events() {
        let mut buffer = ReplayBuffer::new(2);
        for _ in 0..4 {
            buffer.push(event());
        }
        buffer.push(update(1.0));
        assert_eq!(positions(&mut buffer), vec![None; 4]);
    }

    #[test]
    fn skips_stats() {
        let mut buffer = ReplayBuffer::new(4);
        buffer.push(ServerMessage::Stats(Stats {
            players: 0,
            playing_players: 0,
            uptime_ms: 0,
            cpu: Cpu::default(),
            memory: Memory::default(),
            streams: vec![],
        }));
        assert!(positions(&mut buffer).is_empty());
    }
}
