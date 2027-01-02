//! Straw Player's FFmpeg layer, over the system's own FFmpeg.
//!
//! Decoders, encoders and the scaler between them, in software or on hardware
//! (V4L2 on a Raspberry Pi, NVENC/CUVID, Quick Sync). On a Pi, pictures stay in
//! the media block's memory (DRM PRIME) from decoder to encoder. Every `unsafe`
//! line lives in [`ffi`]-private code; the rest is safe Rust over `rsmpeg`, whose
//! types never leave the crate: callers see [`Frame`], [`Packet`] and [`FrameDesc`].

pub mod audio;
pub mod codec;
pub mod decode;
pub mod describe;
pub mod encode;
pub mod error;
pub mod filter;
pub mod fit;
pub mod fixture;
pub mod frame;
pub mod input;
mod parts;
mod playlist;
pub mod still;
pub mod subtitle;

#[allow(unsafe_code)]
mod ffi;

pub use error::{AvError, Result};
pub use ffi::{
    ChromaPlanes, DmaGeometry, DmaPool, DmaStats, DrmLayout, Planes, cpu_seconds, dma_upload, dma_view,
    libavcodec_version, quiet_logs, switches_and_peak, thread_cpu_seconds, version,
};
pub use frame::{Colour, Frame, FrameDesc, Memory, Packet, PixelFormat, Rational};

/// The name of the plain CPU path, for encoders and decoders alike.
pub const SOFTWARE: &str = "software";
