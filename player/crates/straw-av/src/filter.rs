//! A filter chain over system-memory pictures (crop, scale, pad, range), built
//! from FFmpeg's filter syntax, one picture in and whatever is ready out.

use std::ffi::CString;

use rsmpeg::avfilter::{AVFilter, AVFilterGraph};
use rsmpeg::error::RsmpegError;

use crate::error::{AvError, Context, Result};
use crate::frame::{Frame, Rational};

/// A running chain for pictures of one shape.
pub struct Chain {
    graph: AVFilterGraph,
    description: String,
}

impl Chain {
    /// A chain `description` (e.g. `scale=1280:720,pad=1280:720:0:0`) for
    /// pictures shaped like `first`, timed in `time_base`.
    pub fn new(first: &Frame, time_base: Rational, description: &str) -> Result<Self> {
        let raw = &first.0;
        let graph = AVFilterGraph::new();
        {
            let buffer = AVFilter::get_by_name(c"buffer").ok_or_else(|| AvError::Unavailable("buffer".into()))?;
            let sink = AVFilter::get_by_name(c"buffersink").ok_or_else(|| AvError::Unavailable("buffersink".into()))?;
            let sar = if raw.sample_aspect_ratio.num > 0 { raw.sample_aspect_ratio } else { Rational::new(1, 1).raw() };
            let args = CString::new(format!(
                "video_size={}x{}:pix_fmt={}:time_base={}/{}:pixel_aspect={}/{}:colorspace={}:range={}",
                raw.width,
                raw.height,
                raw.format,
                time_base.num,
                time_base.den.max(1),
                sar.num,
                sar.den,
                raw.colorspace,
                raw.color_range,
            ))
            .expect("digits");
            let mut source = graph.create_filter_context(&buffer, c"in", Some(&args)).at("chain input")?;
            let mut out = graph.create_filter_context(&sink, c"out", None).at("chain output")?;
            // FFmpeg's naming: the chain's open output feeds the sink ("out"), its
            // open input is fed by the source ("in").
            let outputs = rsmpeg::avfilter::AVFilterInOut::new(c"in", &mut source, 0);
            let inputs = rsmpeg::avfilter::AVFilterInOut::new(c"out", &mut out, 0);
            let spec = CString::new(description).map_err(|_| AvError::Invalid("a NUL in a filter chain".into()))?;
            let _unlinked = graph.parse_ptr(&spec, Some(inputs), Some(outputs)).at("parse the filter chain")?;
        }
        graph.config().at("configure the filter chain")?;
        Ok(Self { graph, description: description.to_owned() })
    }

    /// The chain's description.
    #[must_use]
    pub fn description(&self) -> &str {
        &self.description
    }

    /// Feed `frame` (`None` at the end); ready pictures go to `out`.
    pub fn push(&mut self, frame: Option<Frame>, out: &mut Vec<Frame>) -> Result<()> {
        let mut source = self.graph.get_filter(c"in").ok_or_else(|| AvError::Invalid("chain input gone".into()))?;
        source.buffersrc_add_frame(frame.map(|f| f.0), None).at("feed the filter chain")?;
        let mut sink = self.graph.get_filter(c"out").ok_or_else(|| AvError::Invalid("chain output gone".into()))?;
        loop {
            match sink.buffersink_get_frame(None) {
                Ok(done) => out.push(Frame::of(done)),
                Err(RsmpegError::BufferSinkDrainError | RsmpegError::BufferSinkEofError) => return Ok(()),
                Err(source) => return Err(AvError::Ffmpeg { what: "filter chain output", source }),
            }
        }
    }
}

#[cfg(test)]
mod tests {
    use rsmpeg::avutil::AVFrame;
    use rsmpeg::ffi;

    use super::*;

    fn picture(width: i32, height: i32) -> Frame {
        let mut raw = AVFrame::new();
        raw.set_width(width);
        raw.set_height(height);
        raw.set_format(ffi::AV_PIX_FMT_YUV420P);
        raw.alloc_buffer().unwrap();
        raw.set_pts(7);
        Frame::of(raw)
    }

    #[test]
    fn a_4_3_picture_is_scaled_and_padded_into_16_9_with_its_time_kept() {
        let mut chain =
            Chain::new(&picture(640, 480), Rational::new(1, 30), "scale=960:720,pad=1280:720:160:0,setsar=1").unwrap();
        let mut out = Vec::new();
        chain.push(Some(picture(640, 480)), &mut out).unwrap();
        chain.push(None, &mut out).unwrap();
        assert_eq!(out.len(), 1);
        assert_eq!((out[0].width(), out[0].height()), (1280, 720));
        assert_eq!(out[0].pts(), Some(7));
    }

    #[test]
    fn a_broken_description_is_an_error() {
        assert!(Chain::new(&picture(64, 48), Rational::new(1, 30), "nonesuch_filter=1").is_err());
    }
}
