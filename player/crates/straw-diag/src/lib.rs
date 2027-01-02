//! The device survey: every decoder and encoder this machine offers, timed in
//! isolated child processes, and the recommendation they add up to.
//!
//! A port of the Python client's `core/media/probe`, writing the same `Survey`
//! JSON (`device.json`), so Straw Link reads it with its existing models.

pub mod bench;
pub mod classify;
pub mod constants;
pub mod load;
pub mod models;
pub mod supervise;
pub mod survey;
pub mod work;

pub use models::{
    CodecAdvice, DecoderSpeed, PlanPoint, ProbeJob, ProbeKind, ProbeResult, ProbeStatus, Qualified, Recommendation,
    Survey,
};
pub use survey::{Event, Progress, Stage};
