//! DAVE session glue, mirroring `core/media/crypto/dave.py`'s `DaveSessionManager`.
//!
//! davey 0.4 no longer switches keys inside `process_commit`/`process_welcome`: the
//! transition has to be prepared afterwards and executed on op 22 (libdave's flow).
//! Python runs davey 0.1, where applying the commit switched keys at once, so the
//! `prepare_transition`/`execute_transition` calls below are the only additions to
//! its decisions.
use crate::wire::{binary, packet};
use davey::{Codec as DaveCodec, DaveSession, MediaType, ProposalsOperationType};
use serde_json::{Value, json};
use std::{
    borrow::Cow,
    collections::{HashMap, HashSet},
    num::NonZeroU16,
};
use straw_rtp::{Codec, Error, Frame, FrameTransform};
use tokio_tungstenite::tungstenite::Message;
use tracing::{debug, info, warn};

/// Seconds a downgrade keeps accepting unencrypted frames (PASSTHROUGH_SECONDS).
const DOWNGRADE_PASSTHROUGH: u32 = 30;
/// Passthrough window after a reset or an upgrade back from transport-only.
const RESET_PASSTHROUGH: u32 = 10;

const TRANSITION_READY: u8 = 23;
const KEY_PACKAGE: u8 = 26;
const COMMIT_WELCOME: u8 = 28;
const INVALID_COMMIT_WELCOME: u8 = 31;

/// The DAVE state of one media connection.
#[derive(Default)]
pub struct Dave {
    user: u64,
    group: u64,
    /// Negotiated protocol version; 0 means transport-only.
    version: u16,
    session: Option<DaveSession>,
    /// The latest external sender package, re-applied when a session is (re)created.
    external: Option<Vec<u8>>,
    pending: HashMap<u16, u16>,
    users: HashSet<u64>,
    last: Option<u16>,
    recovering: bool,
    downgraded: bool,
    /// The session was made again (a new group, or a recovery): its keys are gone until the
    /// group is up again. Taken by [`Dave::take_reinit`].
    reinit: bool,
}

fn number(v: &Value) -> Option<u16> {
    v.as_u64()?.try_into().ok()
}

fn user_id(v: &Value) -> Option<u64> {
    v.as_str().map_or_else(|| v.as_u64(), |s| s.parse().ok())
}

fn transition(op: u8, id: u16) -> Message {
    packet(op, json!({ "transition_id": id }))
}

impl Dave {
    pub fn new(user: u64, group: u64) -> Self {
        Self { user, group, ..Self::default() }
    }

    /// The session while frames are end-to-end encrypted (`session_or_none` in Python).
    fn active(&mut self) -> Option<&mut DaveSession> {
        let version = self.version;
        self.session.as_mut().filter(|s| version != 0 && s.is_ready())
    }

    /// Op 4's version, then `_reinit_session`: a fresh key package when DAVE is on.
    pub fn session_description(&mut self, version: u16) -> Option<Message> {
        info!(version, group = self.group, "DAVE protocol version negotiated");
        self.version = version;
        self.reinit()
    }

    /// Whether media can go out as the session intends: DAVE is off, or the session holds a key
    /// to encrypt with (davey's own `can_encrypt`, not a guess from the transitions seen).
    pub fn media_ready(&self) -> bool {
        self.version == 0 || self.session.as_ref().is_some_and(DaveSession::can_encrypt)
    }

    /// Whether the session was made again since the last call: media sent now would not be
    /// end-to-end encrypted, so it has to be held until the group is up again.
    pub fn take_reinit(&mut self) -> bool {
        std::mem::take(&mut self.reinit)
    }

    /// Whether another member is in the media session, to encrypt for.
    pub fn others(&self) -> bool {
        self.users.iter().any(|u| *u != self.user)
    }

    fn reinit(&mut self) -> Option<Message> {
        let Some(version) = NonZeroU16::new(self.version) else {
            if let Some(s) = &mut self.session {
                if let Err(e) = s.reset() {
                    warn!("DAVE session reset failed: {e}");
                }
                s.set_passthrough_mode(true, Some(RESET_PASSTHROUGH));
            }
            return None;
        };
        let made = match &mut self.session {
            Some(s) => s.reinit(version, self.user, self.group, None).map_err(|e| e.to_string()),
            None => DaveSession::new(version, self.user, self.group, None)
                .map(|s| self.session = Some(s))
                .map_err(|e| e.to_string()),
        };
        // Made again or failed to: either way no key is left to encrypt with.
        self.reinit = true;
        if let Err(e) = made {
            warn!("DAVE session reinit failed: {e}");
            return None;
        }
        let s = self.session.as_mut()?;
        if let Some(data) = &self.external
            && let Err(e) = s.set_external_sender(data)
        {
            warn!("DAVE session reinit failed: {e}");
            return None;
        }
        match s.create_key_package() {
            Ok(package) => {
                info!(bytes = package.len(), "sending MLS key package");
                Some(binary(KEY_PACKAGE, &package))
            }
            Err(e) => {
                warn!("DAVE session reinit failed: {e}");
                None
            }
        }
    }

    fn recover(&mut self, id: u16) -> Vec<Message> {
        if self.recovering {
            return vec![];
        }
        self.recovering = true;
        warn!(transition = id, "recovering from an invalid commit/welcome");
        let mut out = vec![transition(INVALID_COMMIT_WELCOME, id)];
        out.extend(self.reinit());
        out
    }

    /// The JSON opcodes DAVE owns: 11, 13, 21, 22, 24. Returns what to send back.
    pub fn text(&mut self, op: u8, d: &Value) -> Vec<Message> {
        self.text_op(op, d).unwrap_or_default()
    }

    fn text_op(&mut self, op: u8, d: &Value) -> Option<Vec<Message>> {
        match op {
            11 => {
                let ids = d["user_ids"].as_array()?.iter().filter_map(user_id);
                self.users.extend(ids);
            }
            13 => {
                self.users.remove(&user_id(&d["user_id"])?);
            }
            21 => return Some(self.prepare_transition(number(&d["transition_id"])?, number(&d["protocol_version"])?)),
            22 => return Some(self.execute(number(&d["transition_id"])?)),
            24 if d["epoch"] == 1 => {
                self.version = number(&d["protocol_version"])?;
                return Some(self.reinit().into_iter().collect());
            }
            _ => {}
        }
        None
    }

    fn prepare_transition(&mut self, id: u16, version: u16) -> Vec<Message> {
        info!(transition = id, version, "DAVE prepare transition");
        if !self.prepare_keys(id, version) {
            // Acknowledging would tell the gateway this side can switch keys: it cannot.
            return self.recover(id);
        }
        self.pending.insert(id, version);
        if id == 0 {
            return self.execute(0);
        }
        if version == 0
            && let Some(s) = &mut self.session
        {
            s.set_passthrough_mode(true, Some(DOWNGRADE_PASSTHROUGH));
        }
        vec![transition(TRANSITION_READY, id)]
    }

    /// davey 0.4: stage the keys for `id` (transition 0 applies them at once). Whether it could.
    fn prepare_keys(&mut self, id: u16, version: u16) -> bool {
        let Some(s) = &mut self.session else { return true };
        match s.prepare_transition(id, version) {
            Ok(()) => true,
            Err(e) => {
                warn!(transition = id, "DAVE could not prepare the transition: {e}");
                false
            }
        }
    }

    fn execute(&mut self, id: u16) -> Vec<Message> {
        let Some(version) = self.pending.remove(&id) else {
            warn!(transition = id, "execute transition without a pending transition");
            return vec![];
        };
        if id != 0
            && let Some(s) = &mut self.session
        {
            match s.execute_transition(id) {
                Ok(true) => {
                    debug!(transition = id, "DAVE transition executed");
                    // A transition went through: any recovery in flight is over.
                    self.recovering = false;
                }
                Ok(false) => {
                    // The session lost what was prepared (made again since): the version stays.
                    warn!(transition = id, "DAVE had no prepared transition to execute");
                    return vec![];
                }
                Err(e) => {
                    warn!(transition = id, "DAVE could not execute the transition: {e}");
                    return self.recover(id);
                }
            }
        }
        let old = std::mem::replace(&mut self.version, version);
        if old != version && version == 0 {
            info!("DAVE downgraded to transport-only");
            self.downgraded = true;
        } else if id > 0 && self.downgraded {
            self.downgraded = false;
            if let Some(s) = &mut self.session {
                s.set_passthrough_mode(true, Some(RESET_PASSTHROUGH));
            }
        }
        vec![]
    }

    /// The binary opcodes: 25, 27, 29, 30. Returns what to send back.
    pub fn binary(&mut self, op: u8, data: &[u8]) -> Vec<Message> {
        match (op, data) {
            (25, _) => self.external_sender(data),
            (27, [kind, body @ ..]) => return self.proposals(*kind, body),
            (29 | 30, [a, b, body @ ..]) => return self.group_message(op, u16::from_be_bytes([*a, *b]), body),
            _ => debug!(op, "ignored DAVE binary message"),
        }
        vec![]
    }

    fn external_sender(&mut self, data: &[u8]) {
        info!(bytes = data.len(), "DAVE external sender package");
        if let Some(s) = &mut self.session
            && let Err(e) = s.set_external_sender(data)
        {
            warn!("setting the external sender failed: {e}");
            return;
        }
        self.external = Some(data.to_vec());
    }

    fn proposals(&mut self, kind: u8, body: &[u8]) -> Vec<Message> {
        let Some(s) = &mut self.session else { return vec![] };
        let operation = if kind == 0 { ProposalsOperationType::APPEND } else { ProposalsOperationType::REVOKE };
        info!(operation = kind, "DAVE proposals");
        let users: Vec<_> = self.users.iter().copied().collect();
        match s.process_proposals(operation, body, Some(&users)) {
            Ok(Some(cw)) if !cw.commit.is_empty() => {
                let welcome = cw.welcome.unwrap_or_default();
                info!(commit = cw.commit.len(), welcome = welcome.len(), "DAVE committing proposals");
                vec![binary(COMMIT_WELCOME, &[cw.commit, welcome].concat())]
            }
            Ok(_) => vec![],
            Err(e) => {
                warn!("MLS proposals errored: {e}");
                self.last.map(|id| self.recover(id)).unwrap_or_default()
            }
        }
    }

    /// `_take_group_message`: apply a commit (29) or welcome (30), then acknowledge or recover.
    fn group_message(&mut self, op: u8, id: u16, body: &[u8]) -> Vec<Message> {
        let kind = if op == 29 { "commit" } else { "welcome" };
        info!(transition = id, "DAVE {kind}");
        let Some(s) = &mut self.session else {
            warn!(transition = id, "{kind} before any session");
            return vec![];
        };
        let applied = if op == 29 {
            s.process_commit(body, None).map_err(|e| e.to_string())
        } else {
            s.process_welcome(body, None).map(|()| true).map_err(|e| e.to_string())
        };
        match applied {
            Ok(false) => {
                debug!(transition = id, "commit ignored by the session");
                return vec![];
            }
            Ok(true) => {}
            Err(e) => {
                warn!(transition = id, "MLS {kind} errored: {e}");
                return self.recover(id);
            }
        }
        if !self.prepare_keys(id, self.version) {
            return self.recover(id);
        }
        if id != 0 {
            self.pending.insert(id, self.version);
            return vec![transition(TRANSITION_READY, id)];
        }
        self.recovering = false;
        self.last = Some(0);
        vec![]
    }

    /// The epoch media is encrypted under, None while transport-only.
    pub fn epoch(&mut self) -> Option<u64> {
        self.active()?.epoch().map(|e| e.as_u64())
    }
}

impl FrameTransform for Dave {
    /// `encrypt_frame`: end-to-end encrypt once the group is up, else pass the frame through.
    fn transform<'a>(&mut self, codec: Codec, frame: Frame<'a>) -> Result<Cow<'a, [u8]>, Error> {
        let Some(s) = self.active() else {
            return Ok(Cow::Borrowed(frame.data));
        };
        let (kind, codec) = match codec {
            Codec::Opus => (MediaType::AUDIO, DaveCodec::OPUS),
            Codec::H264 => (MediaType::VIDEO, DaveCodec::H264),
            Codec::H265 => (MediaType::VIDEO, DaveCodec::H265),
            Codec::Av1 => (MediaType::VIDEO, DaveCodec::AV1),
            Codec::Vp8 => (MediaType::VIDEO, DaveCodec::VP8),
            Codec::Vp9 => (MediaType::VIDEO, DaveCodec::VP9),
        };
        s.encrypt(kind, codec, frame.data).map_err(|e| {
            debug!("DAVE encryption failed: {e}");
            Error::Transform
        })
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    fn parsed(msg: &Message) -> Value {
        serde_json::from_str(msg.to_text().unwrap()).unwrap()
    }

    #[test]
    fn membership_and_epoch() {
        let mut d = Dave::new(1, 2);
        d.text(11, &json!({"user_ids":["1","3"]}));
        d.text(13, &json!({"user_id":"3"}));
        assert_eq!(d.users, HashSet::from([1]));
        assert!(d.text(24, &json!({"epoch":2,"protocol_version":1})).is_empty());
        assert!(d.session.is_none());
        assert_eq!(d.text(24, &json!({"epoch":1,"protocol_version":1})).len(), 1);
        assert!(d.text(21, &json!({"transition_id":0,"protocol_version":0})).is_empty());
        assert_eq!(d.version, 0);
        assert!(d.downgraded);
    }

    #[test]
    fn transitions_are_acknowledged_and_executed_once() {
        let mut d = Dave::new(1, 2);
        assert!(d.session_description(1).is_some());
        let ready = d.text(21, &json!({"transition_id":7,"protocol_version":0}));
        assert_eq!(parsed(&ready[0]), json!({"op":23,"d":{"transition_id":7}}));
        assert_eq!(d.pending, HashMap::from([(7, 0)]));
        d.text(22, &json!({"transition_id":7}));
        assert!(d.pending.is_empty() && d.downgraded && d.version == 0);
        // A second execute of the same transition changes nothing.
        d.text(22, &json!({"transition_id":7}));
        assert!(d.downgraded);
        // Going back up from transport-only clears the downgrade.
        d.text(21, &json!({"transition_id":8,"protocol_version":1}));
        d.text(22, &json!({"transition_id":8}));
        assert!(!d.downgraded && d.version == 1);
    }

    #[test]
    fn group_messages_require_a_session_and_recovery_is_bounded() {
        let mut d = Dave::new(1, 2);
        for op in [29, 30] {
            assert!(d.binary(op, &[0, 7, 1]).is_empty());
        }
        assert!(d.session_description(1).is_some());
        let out = d.binary(30, &[0, 7, 1]);
        assert_eq!(out.len(), 2);
        assert_eq!(parsed(&out[0]), json!({"op":31,"d":{"transition_id":7}}));
        assert!(d.binary(30, &[0, 7, 1]).is_empty());
    }

    #[test]
    fn a_recovery_ends_once_a_transition_goes_through() {
        let mut d = Dave::new(1, 2);
        assert!(d.session_description(1).is_some());
        assert_eq!(d.binary(30, &[0, 7, 1]).len(), 2, "an unusable welcome: recover");
        assert!(d.binary(30, &[0, 8, 1]).is_empty(), "one recovery at a time");
        d.text(21, &json!({"transition_id":9,"protocol_version":1}));
        d.text(22, &json!({"transition_id":9}));
        let again = d.binary(30, &[0, 10, 1]);
        assert_eq!(again.len(), 2, "a later failure is recovered from too");
        assert_eq!(parsed(&again[0]), json!({"op":31,"d":{"transition_id":10}}));
    }

    #[test]
    fn passthrough_until_the_group_is_ready() {
        let mut d = Dave::new(1, 2);
        let frame = Frame { data: &[0xf8, 1, 2], timestamp: None, independent: true };
        assert!(matches!(d.transform(Codec::Opus, frame), Ok(Cow::Borrowed(_))));
        assert!(d.session_description(1).is_some());
        assert!(matches!(d.transform(Codec::Opus, frame), Ok(Cow::Borrowed(_))));
        assert_eq!(d.epoch(), None);
    }

    #[test]
    fn a_fresh_group_is_not_ready_and_a_reinit_is_reported_once() {
        let mut d = Dave::new(1, 2);
        assert!(d.media_ready(), "DAVE off: transport encryption is all there is");
        assert!(d.session_description(1).is_some());
        assert!(d.take_reinit(), "the session was made: nothing to encrypt with yet");
        assert!(!d.take_reinit());
        // Op 21 then 22 for a transition whose commit never came: no key, whatever was executed.
        d.text(21, &json!({"transition_id":3,"protocol_version":1}));
        d.text(22, &json!({"transition_id":3}));
        assert!(!d.media_ready(), "no key to encrypt with");
        // A new group (epoch 1) makes the session again.
        assert_eq!(d.text(24, &json!({"epoch":1,"protocol_version":1})).len(), 1);
        assert!(d.take_reinit());
        assert!(!d.media_ready());
    }

    #[test]
    fn external_sender_is_kept_for_later_sessions() {
        let mut d = Dave::new(1, 2);
        // Empty rather than truncated: tls_codec debug-asserts on a truncated vector.
        d.binary(25, b"");
        assert_eq!(d.external.as_deref(), Some(&b""[..]));
        // An unusable package fails the reinit, as in Python, instead of sending a key package.
        assert!(d.session_description(1).is_none());
    }
}
