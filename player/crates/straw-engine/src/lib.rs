//! Straw Player's playback engine.
//!
//! A track is read ahead on worker threads ([`produce`]): demuxed, decoded,
//! thinned to the stream's rate, fitted to its size and encoded, with its
//! audio coded as Opus. A [`player`] releases that media on one [`clock`] to a
//! sink (the voice or stream connection), and applies seeks, pauses, stalls and
//! replacements between releases.

pub mod captions;
pub mod clock;
pub mod fit;
pub mod player;
pub mod produce;
pub mod spec;

pub use captions::Subtitles;
pub use player::{Command, EndReason, Event, MediaSink, PlayerHandle, Snapshot, spawn};
pub use spec::{Output, TrackSpec};
