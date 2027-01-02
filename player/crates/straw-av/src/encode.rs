//! Encoders by name, opened on the first picture (its layout decides DRM or not).

use std::collections::VecDeque;
use std::ffi::{CStr, CString};

use rsmpeg::avcodec::{AVCodec, AVCodecContext, AVPacket};
use rsmpeg::avutil::AVFrame;
use rsmpeg::error::RsmpegError;
use rsmpeg::ffi;

use crate::codec::{EncoderRequest, EncoderSetup, setup};
use crate::error::{AvError, Context, Result};
use crate::ffi::open_codec;

/// An encoder, opened lazily.
pub struct Encoder {
    name: String,
    setup: EncoderSetup,
    request: EncoderRequest,
    context: Option<AVCodecContext>,
    next_pts: i64,
    /// Times of pictures sent and not yet out, when packets keep picture order.
    times: VecDeque<i64>,
    global_header: bool,
    b_frames: i32,
}

impl Encoder {
    /// An encoder `name` (`software` for libx264) for `request`.
    pub fn new(name: &str, request: EncoderRequest) -> Result<Self> {
        let setup = setup(name, &request).ok_or_else(|| AvError::Unavailable(format!("encoder {name}")))?;
        let wanted = CString::new(setup.codec).expect("static name");
        if AVCodec::find_encoder_by_name(&wanted).is_none() {
            return Err(AvError::Unavailable(format!("encoder {}", setup.codec)));
        }
        Ok(Self {
            name: name.to_owned(),
            setup,
            request,
            context: None,
            next_pts: 0,
            times: VecDeque::new(),
            global_header: false,
            b_frames: 0,
        })
    }

    /// Put parameter sets in extradata rather than in every key frame (for muxers).
    #[must_use]
    pub fn with_global_header(mut self) -> Self {
        self.global_header = true;
        self
    }

    /// Code like a downloaded source instead of a stream: `preset`, B-frames, and
    /// plain average bitrate (for synthetic test clips).
    pub fn source_like(&mut self, preset: &str, b_frames: &str) {
        self.setup.options = vec![("preset", preset.to_owned()), ("bf", b_frames.to_owned())];
        self.setup.bit_rate = self.request.bitrate;
        self.b_frames = b_frames.parse().unwrap_or(0);
    }

    /// The name it was asked for.
    #[must_use]
    pub fn name(&self) -> &str {
        &self.name
    }

    /// Its settings.
    #[must_use]
    pub fn setup(&self) -> &EncoderSetup {
        &self.setup
    }

    /// The time base of its packets (one tick per picture).
    #[must_use]
    pub fn time_base(&self) -> ffi::AVRational {
        ffi::AVRational { num: 1, den: self.request.fps.max(1) }
    }

    /// The opened context, once a picture has been sent.
    #[must_use]
    pub fn context(&self) -> Option<&AVCodecContext> {
        self.context.as_ref()
    }

    fn open(&mut self, first: &AVFrame) -> Result<AVCodecContext> {
        let wanted = CString::new(self.setup.codec).expect("static name");
        let codec = AVCodec::find_encoder_by_name(&wanted)
            .ok_or_else(|| AvError::Unavailable(format!("encoder {}", self.setup.codec)))?;
        let mut context = AVCodecContext::new(&codec);
        context.set_width(self.request.width);
        context.set_height(self.request.height);
        let drm = first.format == ffi::AV_PIX_FMT_DRM_PRIME;
        context.set_pix_fmt(if drm { ffi::AV_PIX_FMT_DRM_PRIME } else { self.setup.pix_fmt });
        context.set_time_base(self.time_base());
        context.set_framerate(ffi::AVRational { num: self.setup.declared_fps, den: 1 });
        context.set_gop_size(self.request.fps.max(1));
        context.set_max_b_frames(self.b_frames);
        context.set_bit_rate(self.setup.bit_rate);
        if self.global_header {
            context.set_flags(context.flags | ffi::AV_CODEC_FLAG_GLOBAL_HEADER as i32);
        }
        let mut owned = Vec::new();
        for (key, value) in &self.setup.options {
            let key = CString::new(*key).expect("static key");
            let value = CString::new(value.as_str()).map_err(|_| AvError::Invalid("a NUL in an option".into()))?;
            owned.push((key, value));
        }
        let options: Vec<(&CStr, &CStr)> = owned.iter().map(|(k, v)| (k.as_c_str(), v.as_c_str())).collect();
        let unused = open_codec(&mut context, &options).at("open encoder")?;
        if !unused.is_empty() {
            tracing::debug!(encoder = self.setup.codec, ?unused, "options the encoder did not take");
        }
        Ok(context)
    }

    /// Encode `frame` (`None` drains at the end); packets go to `out`.
    ///
    /// Pictures are timed one tick apart, in the order they are sent.
    pub fn send(&mut self, frame: Option<&mut AVFrame>, out: &mut Vec<AVPacket>) -> Result<()> {
        let Some(frame) = frame else {
            if let Some(context) = self.context.as_mut() {
                match context.send_frame(None) {
                    Ok(()) | Err(RsmpegError::EncoderFlushedError) => {}
                    Err(source) => return Err(AvError::Ffmpeg { what: "drain encoder", source }),
                }
                return receive(context, restamp(&mut self.times, self.b_frames), out);
            }
            return Ok(());
        };
        if self.context.is_none() {
            self.context = Some(self.open(frame)?);
        }
        let context = self.context.as_mut().expect("opened above");
        frame.set_pts(self.next_pts);
        frame.set_pict_type(ffi::AV_PICTURE_TYPE_NONE);
        if self.b_frames == 0 {
            self.times.push_back(self.next_pts);
        }
        self.next_pts += 1;
        loop {
            match context.send_frame(Some(frame)) {
                Ok(()) => return receive(context, restamp(&mut self.times, self.b_frames), out),
                Err(RsmpegError::SendFrameAgainError) => {
                    let before = out.len();
                    receive(context, restamp(&mut self.times, self.b_frames), out)?;
                    if out.len() == before {
                        std::thread::sleep(std::time::Duration::from_millis(1));
                    }
                }
                Err(source) => return Err(AvError::Ffmpeg { what: "send frame", source }),
            }
        }
    }
}

/// The times to stamp packets with, when the encoder's own cannot be trusted.
///
/// Without B-frames packets come out in picture order, so each takes the next
/// time sent: the Pi's V4L2 encoder mixes its timestamps up under load (1, 10,
/// 11, 2, 3, … for pictures in order), as the Python client found too.
fn restamp(times: &mut VecDeque<i64>, b_frames: i32) -> Option<&mut VecDeque<i64>> {
    (b_frames == 0).then_some(times)
}

fn receive(context: &mut AVCodecContext, mut times: Option<&mut VecDeque<i64>>, out: &mut Vec<AVPacket>) -> Result<()> {
    loop {
        match context.receive_packet() {
            Ok(mut packet) => {
                if let Some(time) = times.as_mut().and_then(|t| t.pop_front()) {
                    packet.set_pts(time);
                    packet.set_dts(time);
                }
                out.push(packet);
            }
            Err(RsmpegError::EncoderDrainError | RsmpegError::EncoderFlushedError) => return Ok(()),
            Err(source) => return Err(AvError::Ffmpeg { what: "receive packet", source }),
        }
    }
}

/// Whether `packet` is a key frame.
#[must_use]
pub fn is_key(packet: &AVPacket) -> bool {
    packet.flags & ffi::AV_PKT_FLAG_KEY as i32 != 0
}
