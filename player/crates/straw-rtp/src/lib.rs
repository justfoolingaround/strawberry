//! # Straw RTP
//!
//! Keep one [Sender] per SSRC and one [Transport] per connection key. Feed
//! Annex B access units, VP frames, AV1 temporal units or individual Opus
//! packets to [Sender::send]. A shared [FrameTransform] runs before fragmentation.
//! Each payload receives an RTP header and optional Discord extension, then
//! transport authentication and encryption. Queue the resulting datagrams in
//! [Pacer] using a monotonic clock. Send reports immediately.
//!
//! Authenticate incoming control datagrams with [Transport::open_rtcp], then
//! call [feedback] and route NACKs to [Sender::retransmit]. All clocks, key
//! management, frame encryption and socket I/O belong to the caller.
//!
//! ```
//! use straw_rtp::{Codec, Frame, Passthrough, Sender, Transport, Error};
//!
//! fn submit(audio: &mut Sender, transport: &mut Transport, opus: &[u8], ms: u64)
//!     -> Result<straw_rtp::Batch, Error>
//! {
//!     let frame = Frame { data: opus, timestamp: None, independent: true };
//!     audio.send(frame, &mut Passthrough, transport, ms, None)
//! }
//! let audio = Sender::new(Codec::Opus, 120, 42);
//! ```
mod av1;
mod control;
mod crypto;
mod pace;
mod packetize;
mod sender;
pub use control::*;
pub use crypto::*;
pub use pace::*;
pub use packetize::*;
pub use sender::*;

/// Maximum primary UDP payload in bytes.
pub const MTU: usize = 1200;

/// Transport or framing failure.
#[derive(Debug, thiserror::Error)]
pub enum Error {
    /// Invalid encoded data or packet layout.
    #[error("invalid frame or packet")]
    Invalid,
    /// Insufficient space for a legal payload.
    #[error("payload budget too small")]
    Budget,
    /// Caller-provided transform failed.
    #[error("frame transform failed")]
    Transform,
    /// Authentication or encryption failed.
    #[error("AEAD failure")]
    Crypto,
    /// A fresh transport key is required.
    #[error("nonce space exhausted")]
    Exhausted,
}
