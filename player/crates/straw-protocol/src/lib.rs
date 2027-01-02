//! Straw Player protocol, version 2: every message, request and response exchanged between the
//! Rust media node and its clients, with their exact JSON names.
//!
//! Pure data: serde for the wire, schemars for the JSON Schema the Python side generates its
//! models from ([`schema`]). No I/O. Types that carry secrets (URLs, headers, tokens) redact them
//! in their `Debug` output, so they can be logged safely.

mod ids;
mod message;
mod redact;
mod rest;
mod state;
mod track;

pub use ids::SessionId;
pub use message::{
    ConnectionLost, Exception, KeyframeRequested, ResourceReleased, Severity, SubtitlesFailed, TrackEnd,
    TrackEndReason, TrackException, TrackStart, TrackStuck, WebSocketClosed,
};
pub use message::{Draining, Event, EventMessage, Ready, ServerMessage, SessionUpdateMessage};
pub use redact::redact_url;
pub use rest::{
    AudioInfo, ClientInfo, Codecs, Cpu, Device, ErrorBody, ErrorCode, MediaInfo, Memory, NodeInfo, Plan, ProbeRequest,
    RefreshResponse, SessionUpdate, SkipRequest, SkipResponse, Stats, StillRequest, StreamMode, StreamServer,
    StreamStats, SubtitleInfo, VideoInfo, VoiceServer,
};
pub use state::{Connection, Session, SessionState, StreamStatus, VideoCodec, VoiceStatus};
pub use track::{Latency, SubtitleFormat, Subtitles, TrackInfo, TrackKind, TrackRequest};

/// The protocol version this crate implements, as sent in `ready` and `GET /v2/node`.
pub const VERSION: &str = "2";

/// The JSON Schema (draft 2020-12) of every public protocol type, under `$defs`.
#[must_use]
pub fn schema() -> serde_json::Value {
    let mut generator = schemars::generate::SchemaSettings::draft2020_12().into_generator();
    macro_rules! add {
        ($($t:ty),* $(,)?) => { $( generator.subschema_for::<$t>(); )* };
    }
    add!(
        ProbeRequest,
        StillRequest,
        MediaInfo,
        VideoInfo,
        AudioInfo,
        SubtitleInfo,
        ServerMessage,
        Ready,
        SessionUpdateMessage,
        EventMessage,
        Event,
        Stats,
        Draining,
        NodeInfo,
        Session,
        SessionState,
        SessionUpdate,
        TrackRequest,
        TrackInfo,
        SkipRequest,
        SkipResponse,
        RefreshResponse,
        ErrorBody,
    );
    let defs = generator.take_definitions(true);
    serde_json::json!({
        "$schema": "https://json-schema.org/draft/2020-12/schema",
        "title": "Straw Player protocol",
        "version": VERSION,
        "$defs": defs,
    })
}
