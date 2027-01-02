//! Pictures and packets, owned: FFmpeg's structures stay inside this crate.
//!
//! A [`Frame`] moves; it is never cloned, so a hardware decoder's buffer has
//! exactly one holder. [`FrameDesc`] says what a picture is and where it lives,
//! so a stage can check it against what it accepts before touching it.

use rsmpeg::avcodec::AVPacket;
use rsmpeg::avutil::AVFrame;
use rsmpeg::ffi;
use serde::{Deserialize, Serialize};

use crate::error::{AvError, Context, Result};
use crate::ffi::{DrmLayout, drm_layout, pixel_format_name};

/// A rational number, as FFmpeg uses for time bases and rates.
#[derive(Clone, Copy, Debug, PartialEq, Eq, Hash, Serialize, Deserialize)]
pub struct Rational {
    /// Numerator.
    pub num: i32,
    /// Denominator.
    pub den: i32,
}

impl Rational {
    /// `num/den`.
    #[must_use]
    pub const fn new(num: i32, den: i32) -> Self {
        Self { num, den }
    }

    /// As a float; 0 when the denominator is 0.
    #[must_use]
    pub fn as_f64(self) -> f64 {
        if self.den == 0 { 0.0 } else { f64::from(self.num) / f64::from(self.den) }
    }

    pub(crate) fn raw(self) -> ffi::AVRational {
        ffi::AVRational { num: self.num, den: self.den }
    }

    pub(crate) fn of(raw: ffi::AVRational) -> Self {
        Self { num: raw.num, den: raw.den }
    }
}

/// A pixel format, by FFmpeg's number.
#[derive(Clone, Copy, Debug, PartialEq, Eq, Hash)]
pub struct PixelFormat(pub(crate) ffi::AVPixelFormat);

impl PixelFormat {
    /// 8-bit 4:2:0, three planes.
    pub const YUV420P: Self = Self(ffi::AV_PIX_FMT_YUV420P);
    /// 8-bit 4:2:0, luma then interleaved chroma.
    pub const NV12: Self = Self(ffi::AV_PIX_FMT_NV12);
    /// A picture in DRM PRIME buffers (the Pi's media block, dma-bufs).
    pub const DRM_PRIME: Self = Self(ffi::AV_PIX_FMT_DRM_PRIME);

    /// FFmpeg's name for it (`yuv420p`), or `unknown`.
    #[must_use]
    pub fn name(self) -> String {
        pixel_format_name(self.0)
    }
}

/// Where a picture's bytes are.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum Memory {
    /// Ordinary memory the CPU reads and writes.
    System,
    /// DRM PRIME buffers, with their checked layout.
    DrmPrime(DrmLayout),
    /// Another device's memory (CUDA, VA-API, ...): it must be copied out first.
    Device,
}

/// How a picture's colours are to be read (FFmpeg's enum values).
#[derive(Clone, Copy, Debug, PartialEq, Eq, Default)]
pub struct Colour {
    /// Matrix coefficients.
    pub space: i32,
    /// Primaries.
    pub primaries: i32,
    /// Transfer characteristics.
    pub transfer: i32,
    /// 1 limited (TV), 2 full (PC), 0 unspecified.
    pub range: i32,
}

/// What a picture is and where it lives.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub struct FrameDesc {
    /// Width in pixels.
    pub width: i32,
    /// Height in pixels.
    pub height: i32,
    /// Its pixel format (the software format for CPU pictures).
    pub format: PixelFormat,
    /// Its memory.
    pub memory: Memory,
    /// Its colour description.
    pub colour: Colour,
    /// Sample aspect ratio (0/1 when unknown).
    pub sample_aspect: Rational,
}

/// One decoded picture, owned.
pub struct Frame(pub(crate) AVFrame);

impl Frame {
    pub(crate) fn of(raw: AVFrame) -> Self {
        Self(raw)
    }

    /// What it is and where it lives.
    #[must_use]
    pub fn desc(&self) -> FrameDesc {
        let raw = &self.0;
        let memory = if let Some(layout) = drm_layout(raw) {
            Memory::DrmPrime(layout)
        } else if raw.hw_frames_ctx.is_null() && raw.format != ffi::AV_PIX_FMT_DRM_PRIME {
            Memory::System
        } else {
            Memory::Device
        };
        FrameDesc {
            width: raw.width,
            height: raw.height,
            format: PixelFormat(raw.format),
            memory,
            colour: Colour {
                space: raw.colorspace as i32,
                primaries: raw.color_primaries as i32,
                transfer: raw.color_trc as i32,
                range: raw.color_range as i32,
            },
            sample_aspect: Rational::of(raw.sample_aspect_ratio),
        }
    }

    /// Width in pixels.
    #[must_use]
    pub fn width(&self) -> i32 {
        self.0.width
    }

    /// Height in pixels.
    #[must_use]
    pub fn height(&self) -> i32 {
        self.0.height
    }

    /// Its presentation time, in its stream's time base.
    #[must_use]
    pub fn pts(&self) -> Option<i64> {
        (self.0.pts != ffi::AV_NOPTS_VALUE).then_some(self.0.pts)
    }

    /// Set its presentation time (`None` for untimed).
    pub fn set_pts(&mut self, pts: Option<i64>) {
        self.0.set_pts(pts.unwrap_or(ffi::AV_NOPTS_VALUE));
    }

    /// Another reference to the same system-memory picture, for readers only
    /// (an encoder fed one picture many times). Device pictures are never shared,
    /// so a decoder's buffers keep exactly one holder.
    pub fn reference(&self) -> Result<Self> {
        if self.desc().memory != Memory::System {
            return Err(AvError::Invalid("only a system-memory picture can be shared".into()));
        }
        Ok(Self(self.0.clone()))
    }

    /// Its planes, to draw on: in memory of its own (copied first if it is shared). `None`
    /// unless it is an 8-bit 4:2:0 picture in system memory.
    pub fn planes_mut(&mut self) -> Result<Option<crate::ffi::Planes<'_>>> {
        if self.desc().memory != Memory::System {
            return Ok(None);
        }
        crate::ffi::planes_mut(&mut self.0)
    }

    /// A copy in fresh system memory; only for pictures already in system memory.
    pub fn copied(&self) -> Result<Self> {
        if self.desc().memory != Memory::System {
            return Err(AvError::Invalid("only a system-memory picture can be copied like this".into()));
        }
        let mut copy = AVFrame::new();
        copy.set_width(self.0.width);
        copy.set_height(self.0.height);
        copy.set_format(self.0.format);
        copy.alloc_buffer().at("allocate a picture")?;
        crate::ffi::copy_picture(&mut copy, &self.0)?;
        copy.set_pts(self.0.pts);
        Ok(Self(copy))
    }
}

/// One encoded packet, owned.
pub struct Packet(pub(crate) AVPacket);

impl Packet {
    pub(crate) fn of(raw: AVPacket) -> Self {
        Self(raw)
    }

    /// Its bytes.
    #[must_use]
    pub fn data(&self) -> &[u8] {
        crate::ffi::packet_data(&self.0)
    }

    /// Presentation time, in the time base of whoever made it.
    #[must_use]
    pub fn pts(&self) -> Option<i64> {
        (self.0.pts != ffi::AV_NOPTS_VALUE).then_some(self.0.pts)
    }

    /// Decoding time.
    #[must_use]
    pub fn dts(&self) -> Option<i64> {
        (self.0.dts != ffi::AV_NOPTS_VALUE).then_some(self.0.dts)
    }

    /// Duration, 0 when unknown.
    #[must_use]
    pub fn duration(&self) -> i64 {
        self.0.duration
    }

    /// Whether the encoder or container marks it as a key frame.
    #[must_use]
    pub fn is_key(&self) -> bool {
        self.0.flags & ffi::AV_PKT_FLAG_KEY as i32 != 0
    }
}

#[cfg(test)]
mod tests {
    #[test]
    fn drawing_on_a_picture_leaves_other_holders_of_it_alone() {
        let made = crate::fixture::pictures(64, 48, 30, 0.1, 1).unwrap();
        let mut drawn = made[0].reference().unwrap();
        let before = made[0].reference().unwrap().planes_mut().unwrap().unwrap().luma.to_vec();
        drawn.planes_mut().unwrap().unwrap().luma.fill(235);
        assert!(drawn.planes_mut().unwrap().unwrap().luma.iter().all(|v| *v == 235));
        assert_eq!(made[0].reference().unwrap().planes_mut().unwrap().unwrap().luma, before);
    }
}
