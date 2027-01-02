//! Reading a file's video packets.

use std::ffi::CString;

use rsmpeg::avcodec::AVCodecParameters;
use rsmpeg::avformat::AVFormatContextInput;
use rsmpeg::ffi;

use crate::codec::Codec;
use crate::error::{AvError, Context, Result};
use crate::frame::{Packet, Rational};

/// A stream's codec description, as a decoder is opened from.
#[derive(Clone)]
pub struct StreamParams(pub(crate) AVCodecParameters);

impl StreamParams {
    /// Coded width.
    #[must_use]
    pub fn width(&self) -> i32 {
        self.0.width
    }

    /// Coded height.
    #[must_use]
    pub fn height(&self) -> i32 {
        self.0.height
    }

    /// The codec, when it is one of ours.
    #[must_use]
    pub fn codec(&self) -> Option<Codec> {
        Codec::of_id(self.0.codec_id)
    }
}

/// An opened container and its best video stream.
pub struct Input {
    context: AVFormatContextInput,
    video: usize,
    /// The video stream's codec description.
    pub parameters: StreamParams,
    /// The video stream's time base.
    pub time_base: Rational,
    /// The stream's frame count, when the container says (0 otherwise).
    pub frames: i64,
    /// The stream's average rate, when known.
    pub rate: Rational,
}

impl Input {
    /// Open `path` and pick its video stream.
    pub fn open(path: &str) -> Result<Self> {
        let url = CString::new(path).map_err(|_| AvError::Invalid("a NUL in the path".into()))?;
        let context = AVFormatContextInput::open(&url).at("open input")?;
        let (video, _) = context
            .find_best_stream(ffi::AVMEDIA_TYPE_VIDEO)
            .at("find video")?
            .ok_or_else(|| AvError::Invalid("no video stream".into()))?;
        let stream = &context.streams()[video];
        let parameters = StreamParams(stream.codecpar().clone());
        let (time_base, frames, rate) =
            (Rational::of(stream.time_base), stream.nb_frames, Rational::of(stream.avg_frame_rate));
        Ok(Self { context, video, parameters, time_base, frames, rate })
    }

    /// The next packet of the video stream; `None` at the end.
    pub fn next_video(&mut self) -> Result<Option<Packet>> {
        while let Some(packet) = self.context.read_packet().at("read")? {
            if packet.stream_index as usize == self.video {
                return Ok(Some(Packet::of(packet)));
            }
        }
        Ok(None)
    }
}
