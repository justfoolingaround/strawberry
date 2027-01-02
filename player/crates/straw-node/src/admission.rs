//! Whether the machine carries one more stream.
//!
//! The engine reckons what a stream needs, as a share of the machine, from the device survey.
//! A stream is refused if the streams already there and this one together need more than the
//! node's capacity: better an answer now than every stream stuttering. A stream alone on the
//! node is always let in, as it can spoil nothing but itself, and the client chose it.

use std::collections::HashMap;
use std::sync::Mutex;

use straw_protocol::{Plan, SessionId, SessionUpdate, VideoCodec};

use crate::client::lock;
use crate::clients::ClientSpec;
use crate::error::ApiError;

/// What a session's stream is made of, as far as it was said.
#[derive(Debug, Clone, Copy, Default, PartialEq)]
pub(crate) struct Demand {
    pub codec: Option<VideoCodec>,
    pub plan: Option<Plan>,
}

impl Demand {
    /// The demand once `update` was carried out.
    pub(crate) fn after(self, update: &SessionUpdate) -> Self {
        Self { codec: update.stream.as_ref().map(|s| s.codec).or(self.codec), plan: update.plan.or(self.plan) }
    }
}

type Key = (String, SessionId);

/// The streams let in, and what each needs.
#[derive(Default)]
pub(crate) struct Ledger {
    streams: Mutex<HashMap<Key, f64>>,
}

fn key(client: &ClientSpec, id: &SessionId) -> Key {
    (client.name.clone(), id.clone())
}

fn percent(share: f64) -> f64 {
    (share * 100.0).ceil()
}

impl Ledger {
    /// Lets the stream of session `id` in at `cost`, in place of what it had; the error says
    /// why not, and then nothing changed.
    pub(crate) fn reserve(
        &self,
        client: &ClientSpec,
        id: &SessionId,
        cost: f64,
        capacity: Option<f64>,
    ) -> Result<(), ApiError> {
        let mut streams = lock(&self.streams);
        let key = key(client, id);
        let before = streams.get(&key).copied();
        if before.is_none() {
            let has = streams.keys().filter(|(name, _)| *name == client.name).count();
            if client.streams.is_some_and(|most| has >= most as usize) {
                return Err(ApiError::limit_reached("this client has as many streams as it may have"));
            }
        }
        let others: f64 = streams.iter().filter(|(k, _)| **k != key).map(|(_, cost)| cost).sum();
        let grows = before.is_none_or(|before| cost > before);
        if let Some(capacity) = capacity
            && grows
            && others > 0.0
            && others + cost > capacity
        {
            return Err(ApiError::no_capacity(format!(
                "this stream needs about {}% of the machine, and the streams on it take {}% already",
                percent(cost),
                percent(others),
            )));
        }
        streams.insert(key, cost);
        Ok(())
    }

    /// Puts back what session `id` had (none: it has no stream).
    pub(crate) fn set(&self, client: &ClientSpec, id: &SessionId, cost: Option<f64>) {
        let mut streams = lock(&self.streams);
        match cost {
            Some(cost) => streams.insert(key(client, id), cost),
            None => streams.remove(&key(client, id)),
        };
    }

    pub(crate) fn load(&self) -> f64 {
        // `sum` of nothing is -0.0.
        lock(&self.streams).values().sum::<f64>().max(0.0)
    }
}

#[cfg(test)]
mod tests {
    use straw_protocol::ErrorCode;

    use super::*;

    fn refused(result: Result<(), ApiError>) -> Option<ErrorCode> {
        result.err().map(|e| e.code)
    }

    #[test]
    fn a_stream_is_refused_only_beside_others() {
        let (ledger, client) = (Ledger::default(), ClientSpec::new("a", "a"));
        let (one, two) = (SessionId::from("1"), SessionId::from("2"));
        assert_eq!(refused(ledger.reserve(&client, &one, 1.4, Some(1.0))), None, "alone, it harms only itself");
        assert_eq!(refused(ledger.reserve(&client, &two, 0.1, Some(1.0))), Some(ErrorCode::NoCapacity));
        assert!((ledger.load() - 1.4).abs() < 1e-9, "a refused stream costs nothing");
        assert_eq!(refused(ledger.reserve(&client, &one, 0.6, Some(1.0))), None);
        assert_eq!(refused(ledger.reserve(&client, &two, 0.4, Some(1.0))), None);
        assert_eq!(refused(ledger.reserve(&client, &two, 0.5, Some(1.0))), Some(ErrorCode::NoCapacity), "it grew");
        assert_eq!(refused(ledger.reserve(&client, &two, 0.5, None)), None, "a node that never refuses");
        assert_eq!(refused(ledger.reserve(&client, &two, 0.45, Some(1.0))), None, "less is always possible");
        ledger.set(&client, &one, None);
        assert!((ledger.load() - 0.45).abs() < 1e-9);
    }

    #[test]
    fn a_client_s_streams_are_counted_apart() {
        let ledger = Ledger::default();
        let (mut few, many) = (ClientSpec::new("few", "a"), ClientSpec::new("many", "b"));
        few.streams = Some(1);
        let (one, two) = (SessionId::from("1"), SessionId::from("2"));
        assert_eq!(refused(ledger.reserve(&many, &one, 0.0, None)), None);
        assert_eq!(refused(ledger.reserve(&few, &one, 0.0, None)), None, "another client's stream of the same id");
        assert_eq!(refused(ledger.reserve(&few, &one, 0.1, None)), None, "the same stream, changed");
        assert_eq!(refused(ledger.reserve(&few, &two, 0.0, None)), Some(ErrorCode::LimitReached));
        assert_eq!(refused(ledger.reserve(&many, &two, 0.0, None)), None);
    }
}
