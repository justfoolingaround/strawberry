//! Turning decoded pictures into what an encoder takes: size and layout.
//!
//! DRM PRIME pictures the encoder can import stay in the media block, scaled by
//! the Pi's ISP (`scale_v4l2m2m`) when the size differs. Anything else is copied to
//! the CPU once and scaled with swscale.

use std::collections::VecDeque;
use std::ffi::CString;

use rsmpeg::avfilter::{AVFilter, AVFilterGraph};
use rsmpeg::avutil::AVFrame;
use rsmpeg::error::RsmpegError;
use rsmpeg::ffi;
use rsmpeg::swscale::SwsContext;
use serde::{Deserialize, Serialize};

use crate::error::{AvError, Context, Result};
use crate::ffi::{drm_layout, set_buffersrc_hardware};
use crate::frame::{Frame, PixelFormat};

/// The software scaler's kernel, best-looking first.
#[derive(Clone, Copy, Debug, Default, PartialEq, Eq, Hash, Serialize, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum ScaleMode {
    /// Sharpest; the default.
    #[default]
    Bicubic,
    /// Softer, cheaper.
    Bilinear,
    /// Half of bicubic's cost on a Pi.
    FastBilinear,
}

impl ScaleMode {
    fn flags(self) -> u32 {
        match self {
            Self::Bicubic => ffi::SWS_BICUBIC,
            Self::Bilinear => ffi::SWS_BILINEAR,
            Self::FastBilinear => ffi::SWS_FAST_BILINEAR,
        }
    }
}

/// The Pi's ISP scaler, as a filter graph fed DRM PRIME pictures.
struct Isp {
    graph: AVFilterGraph,
    /// Times of the pictures inside, oldest first: it may hold a few.
    times: VecDeque<i64>,
}

impl Isp {
    fn new(first: &AVFrame, width: i32, height: i32) -> Result<Self> {
        let graph = AVFilterGraph::new();
        {
            let buffer = AVFilter::get_by_name(c"buffer").ok_or_else(|| AvError::Unavailable("buffer".into()))?;
            let scale = AVFilter::get_by_name(c"scale_v4l2m2m")
                .ok_or_else(|| AvError::Unavailable("filter scale_v4l2m2m".into()))?;
            let sink = AVFilter::get_by_name(c"buffersink").ok_or_else(|| AvError::Unavailable("buffersink".into()))?;
            let mut source = graph
                .alloc_filter_context(&buffer, c"in")
                .ok_or_else(|| AvError::Invalid("could not make the ISP's input".into()))?;
            let tick = ffi::AVRational { num: 1, den: 1_000_000 };
            set_buffersrc_hardware(&mut source, first, tick)
                .map_err(|code| AvError::Ffmpeg { what: "ISP input", source: RsmpegError::AVError(code) })?;
            source.init_str(None).at("ISP input")?;
            let args = CString::new(format!("w={width}:h={height}")).expect("digits");
            let mut scaler = graph.create_filter_context(&scale, c"scale", Some(&args)).at("ISP scaler")?;
            let mut out = graph.create_filter_context(&sink, c"out", None).at("ISP output")?;
            source.link(0, &mut scaler, 0).at("ISP link")?;
            scaler.link(0, &mut out, 0).at("ISP link")?;
        }
        graph.config().at("ISP graph")?;
        Ok(Self { graph, times: VecDeque::new() })
    }

    fn scale(&mut self, frame: Option<AVFrame>, out: &mut Vec<Frame>) -> Result<()> {
        let mut source = self.graph.get_filter(c"in").ok_or_else(|| AvError::Invalid("ISP input gone".into()))?;
        if let Some(frame) = &frame {
            self.times.push_back(frame.pts);
        }
        source.buffersrc_add_frame(frame, None).at("ISP feed")?;
        let mut sink = self.graph.get_filter(c"out").ok_or_else(|| AvError::Invalid("ISP output gone".into()))?;
        loop {
            match sink.buffersink_get_frame(None) {
                Ok(mut scaled) => {
                    scaled.set_pts(self.times.pop_front().unwrap_or(ffi::AV_NOPTS_VALUE));
                    out.push(Frame::of(scaled));
                }
                Err(RsmpegError::BufferSinkDrainError | RsmpegError::BufferSinkEofError) => return Ok(()),
                Err(source) => return Err(AvError::Ffmpeg { what: "ISP output", source }),
            }
        }
    }
}

/// Fits pictures to one size and layout.
pub struct Fitter {
    width: i32,
    height: i32,
    format: ffi::AVPixelFormat,
    keep_drm: bool,
    mode: ScaleMode,
    isp: Option<Isp>,
    sws: Option<(SwsContext, (i32, i32, i32))>,
    copies: u64,
}

impl Fitter {
    /// Fit to `width`×`height` in `format`; `keep_drm` when the encoder imports DRM PRIME.
    #[must_use]
    pub fn new(width: i32, height: i32, format: PixelFormat, keep_drm: bool, mode: ScaleMode) -> Self {
        Self { width, height, format: format.0, keep_drm, mode, isp: None, sws: None, copies: 0 }
    }

    /// How many pictures had to be copied out of device memory.
    #[must_use]
    pub fn copies(&self) -> u64 {
        self.copies
    }

    /// Fit `frame`; the result (none, one, or a few from the ISP) goes to `out`.
    pub fn fit(&mut self, frame: Frame, out: &mut Vec<Frame>) -> Result<()> {
        let frame = frame.0;
        let frame = if let Some(layout) = drm_layout(&frame) {
            if self.keep_drm && layout.importable() {
                if frame.width == self.width && frame.height == self.height {
                    out.push(Frame::of(frame));
                    return Ok(());
                }
                if self.isp.is_none() {
                    self.isp = Some(Isp::new(&frame, self.width, self.height)?);
                }
                return self.isp.as_mut().expect("made above").scale(Some(frame), out);
            }
            self.copy_out(&frame)?
        } else if frame.hw_frames_ctx.is_null() {
            frame
        } else {
            self.copy_out(&frame)?
        };
        if frame.width == self.width && frame.height == self.height && frame.format == self.format {
            out.push(Frame::of(frame));
            return Ok(());
        }
        out.push(Frame::of(self.software(&frame)?));
        Ok(())
    }

    /// At the end: whatever the ISP still holds goes to `out`.
    pub fn flush(&mut self, out: &mut Vec<Frame>) -> Result<()> {
        match self.isp.take() {
            Some(mut isp) => isp.scale(None, out),
            None => Ok(()),
        }
    }

    /// Copy a device picture to system memory (counted in [`Fitter::copies`]).
    pub fn copy_to_system(&mut self, frame: &Frame) -> Result<Frame> {
        Ok(Frame::of(self.copy_out(&frame.0)?))
    }

    fn copy_out(&mut self, frame: &AVFrame) -> Result<AVFrame> {
        let mut plain = AVFrame::new();
        plain.hwframe_transfer_data(frame).at("copy out of device memory")?;
        plain.set_pts(frame.pts);
        self.copies += 1;
        Ok(plain)
    }

    fn software(&mut self, frame: &AVFrame) -> Result<AVFrame> {
        let key = (frame.width, frame.height, frame.format);
        if self.sws.as_ref().is_none_or(|(_, made_for)| *made_for != key) {
            let context = SwsContext::get_context(
                frame.width,
                frame.height,
                frame.format,
                self.width,
                self.height,
                self.format,
                self.mode.flags(),
                None,
                None,
                None,
            )
            .ok_or_else(|| AvError::Invalid("swscale refused these sizes".into()))?;
            self.sws = Some((context, key));
        }
        let (context, _) = self.sws.as_mut().expect("made above");
        let mut scaled = AVFrame::new();
        scaled.set_width(self.width);
        scaled.set_height(self.height);
        scaled.set_format(self.format);
        scaled.alloc_buffer().at("allocate a picture")?;
        context.scale_frame(frame, 0, frame.height, &mut scaled).at("scale")?;
        scaled.set_pts(frame.pts);
        Ok(scaled)
    }
}
