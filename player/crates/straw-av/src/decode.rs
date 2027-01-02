//! Decoders by name: `software` (FFmpeg's own, threaded) or a hardware one.

use std::ffi::{CStr, CString};
use std::time::Duration;

use rsmpeg::avcodec::{AVCodec, AVCodecContext, AVCodecParameters, AVPacket};
use rsmpeg::avutil::AVFrame;
use rsmpeg::error::RsmpegError;
use rsmpeg::ffi;

use crate::SOFTWARE;
use crate::codec::{V4L2_DECODE_BUFFERS, V4L2_H264};
use crate::error::{AvError, Context, Result};
use crate::ffi::{open_codec, pick_drm_prime};

/// How often a full decoder is drained before feeding it regardless.
const FULL_RETRIES: u32 = 200;
/// The pause between those tries (the V4L2 block frees buffers asynchronously).
const FULL_PAUSE: Duration = Duration::from_millis(1);

/// An opened decoder.
pub struct Decoder {
    context: AVCodecContext,
    name: String,
}

impl Decoder {
    /// Open decoder `name` for a stream with `parameters` and `time_base`.
    ///
    /// The V4L2 decoder hands out DRM PRIME pictures (zero-copy on a Pi).
    pub fn open(parameters: &AVCodecParameters, time_base: ffi::AVRational, name: &str) -> Result<Self> {
        let codec = if name == SOFTWARE {
            if parameters.codec_id == ffi::AV_CODEC_ID_AV1 {
                // FFmpeg's own AV1 decoder only drives hardware.
                AVCodec::find_decoder_by_name(c"libdav1d")
            } else {
                AVCodec::find_decoder(parameters.codec_id)
            }
        } else {
            let wanted = CString::new(name).map_err(|_| AvError::Unavailable(name.into()))?;
            AVCodec::find_decoder_by_name(&wanted)
        }
        .ok_or_else(|| AvError::Unavailable(format!("decoder {name}")))?;
        let mut context = AVCodecContext::new(&codec);
        context.apply_codecpar(parameters).at("decoder parameters")?;
        context.set_pkt_timebase(time_base);
        let buffers = CString::new(V4L2_DECODE_BUFFERS.to_string()).expect("digits");
        let options: Vec<(&CStr, &CStr)> = if name == SOFTWARE {
            vec![(c"threads", c"auto")]
        } else if name == V4L2_H264 {
            context.set_get_format(Some(pick_drm_prime));
            vec![(c"num_capture_buffers", &buffers)]
        } else {
            Vec::new()
        };
        open_codec(&mut context, &options).at("open decoder")?;
        Ok(Self { context, name: name.to_owned() })
    }

    /// The name it was opened by.
    #[must_use]
    pub fn name(&self) -> &str {
        &self.name
    }

    /// Feed `packet` (`None` to drain at the end); each decoded picture goes to
    /// `each` as it comes, before the next is asked for.
    ///
    /// One at a time matters: a hardware decoder's pictures are its own buffers,
    /// and one holding them all (as a drain would) starves it into a hang.
    pub fn send(&mut self, packet: Option<&AVPacket>, each: &mut dyn FnMut(AVFrame) -> Result<()>) -> Result<()> {
        for _ in 0..FULL_RETRIES {
            match self.context.send_packet(packet) {
                Ok(()) => return self.receive(each).map(|_| ()),
                Err(RsmpegError::DecoderFullError) => {
                    if self.receive(each)? == 0 {
                        std::thread::sleep(FULL_PAUSE);
                    }
                }
                Err(source) => return Err(AvError::Ffmpeg { what: "send packet", source }),
            }
        }
        Err(AvError::Invalid("the decoder stopped taking packets".into()))
    }

    fn receive(&mut self, each: &mut dyn FnMut(AVFrame) -> Result<()>) -> Result<usize> {
        let mut count = 0;
        loop {
            match self.context.receive_frame() {
                Ok(frame) => {
                    count += 1;
                    each(frame)?;
                }
                Err(RsmpegError::DecoderDrainError | RsmpegError::DecoderFlushedError) => return Ok(count),
                Err(source) => return Err(AvError::Ffmpeg { what: "receive frame", source }),
            }
        }
    }
}
