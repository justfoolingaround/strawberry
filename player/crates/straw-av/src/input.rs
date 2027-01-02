//! Reading a file's video packets.

use std::ffi::CString;

use rsmpeg::avcodec::{AVCodecParameters, AVPacket};
use rsmpeg::avformat::AVFormatContextInput;
use rsmpeg::ffi;

use crate::error::{AvError, Context, Result};

/// An opened container and its best video stream.
pub struct Input {
    context: AVFormatContextInput,
    video: usize,
    /// The video stream's codec parameters.
    pub parameters: AVCodecParameters,
    /// The video stream's time base.
    pub time_base: ffi::AVRational,
    /// The stream's frame count, when the container says (0 otherwise).
    pub frames: i64,
    /// The stream's average rate, when known.
    pub rate: ffi::AVRational,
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
        let parameters = stream.codecpar().clone();
        let (time_base, frames, rate) = (stream.time_base, stream.nb_frames, stream.avg_frame_rate);
        Ok(Self { context, video, parameters, time_base, frames, rate })
    }

    /// The next packet of the video stream; `None` at the end.
    pub fn next_video(&mut self) -> Result<Option<AVPacket>> {
        while let Some(packet) = self.context.read_packet().at("read")? {
            if packet.stream_index as usize == self.video {
                return Ok(Some(packet));
            }
        }
        Ok(None)
    }
}
