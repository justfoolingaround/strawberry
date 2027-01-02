//! Decoders by name: `software` (FFmpeg's own, threaded) or a hardware one.

use std::ffi::{CStr, CString};
use std::sync::Arc;
use std::time::Duration;

use rsmpeg::avcodec::{AVCodec, AVCodecContext};
use rsmpeg::error::RsmpegError;
use rsmpeg::ffi;

use crate::SOFTWARE;
use crate::codec::{V4L2_DECODE_BUFFERS, V4L2_H264};
use crate::error::{AvError, Context, Result};
use crate::ffi::{DmaPool, decode_into_pool, open_codec, pick_drm_prime};
use crate::frame::{Frame, Packet, Rational};
use crate::input::StreamParams;

/// How often a full decoder is drained before feeding it regardless.
const FULL_RETRIES: u32 = 200;
/// The pause between those tries (the V4L2 block frees buffers asynchronously).
const FULL_PAUSE: Duration = Duration::from_millis(1);

/// How FFmpeg's software decoder spreads its work over threads.
#[derive(Clone, Copy, Debug, Default, PartialEq, Eq)]
pub enum ThreadType {
    /// FFmpeg's choice (frame and slice threading both allowed).
    #[default]
    Any,
    /// One picture per thread, pictures in flight together.
    Frame,
    /// The slices of one picture across threads.
    Slice,
}

/// Software decoder threading; the default is FFmpeg's own (`threads=auto`).
#[derive(Clone, Copy, Debug, Default, PartialEq, Eq)]
pub struct Threads {
    /// Threads to use; 0 lets FFmpeg pick one per core.
    pub count: u32,
    /// How the work is split.
    pub kind: ThreadType,
}

/// How a software decoder is opened, beyond its name.
#[derive(Clone, Default)]
pub struct Tuning {
    /// Its threading.
    pub threads: Threads,
    /// Further FFmpeg options (e.g. `skip_loop_filter`), as name and value.
    pub options: Vec<(String, String)>,
    /// A DMA pool to decode 8-bit 4:2:0 pictures into (see [`DmaPool`]).
    pub pool: Option<Arc<DmaPool>>,
}

/// An opened decoder.
pub struct Decoder {
    // The context goes first: its `get_buffer2` may use `pool` until it is freed.
    context: AVCodecContext,
    name: String,
    pool: Option<Arc<DmaPool>>,
}

impl Decoder {
    /// Open decoder `name` for a stream with `parameters` and `time_base`.
    ///
    /// The V4L2 decoder hands out DRM PRIME pictures (zero-copy on a Pi).
    pub fn open(parameters: &StreamParams, time_base: Rational, name: &str) -> Result<Self> {
        Self::open_threaded(parameters, time_base, name, Threads::default())
    }

    /// [`Decoder::open`], with the software decoder's threading set (hardware
    /// decoders ignore it).
    pub fn open_threaded(parameters: &StreamParams, time_base: Rational, name: &str, threads: Threads) -> Result<Self> {
        Self::open_tuned(parameters, time_base, name, Tuning { threads, ..Tuning::default() })
    }

    /// The software decoder, decoding 8-bit 4:2:0 pictures straight into `pool`
    /// (see [`DmaPool`]); other pictures use FFmpeg's own buffers.
    pub fn open_into_pool(
        parameters: &StreamParams,
        time_base: Rational,
        threads: Threads,
        pool: Arc<DmaPool>,
    ) -> Result<Self> {
        Self::open_tuned(parameters, time_base, SOFTWARE, Tuning { threads, pool: Some(pool), ..Tuning::default() })
    }

    /// Open decoder `name` as `tuning` says (threads, options and pool apply to
    /// the software decoder).
    pub fn open_tuned(parameters: &StreamParams, time_base: Rational, name: &str, tuning: Tuning) -> Result<Self> {
        let Tuning { threads, options: extra, pool } = tuning;
        let extra: Vec<(CString, CString)> = extra
            .iter()
            .map(|(key, value)| Ok((CString::new(key.as_str())?, CString::new(value.as_str())?)))
            .collect::<std::result::Result<_, std::ffi::NulError>>()
            .map_err(|_| AvError::Invalid("a NUL in a decoder option".into()))?;
        let parameters = &parameters.0;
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
        context.set_pkt_timebase(time_base.raw());
        let buffers = CString::new(V4L2_DECODE_BUFFERS.to_string()).expect("digits");
        let count = if threads.count == 0 {
            c"auto".to_owned()
        } else {
            CString::new(threads.count.to_string()).expect("digits")
        };
        let options: Vec<(&CStr, &CStr)> = if name == SOFTWARE {
            let mut options = vec![(c"threads", count.as_c_str())];
            match threads.kind {
                ThreadType::Any => {}
                ThreadType::Frame => options.push((c"thread_type", c"frame")),
                ThreadType::Slice => options.push((c"thread_type", c"slice")),
            }
            options.extend(extra.iter().map(|(key, value)| (key.as_c_str(), value.as_c_str())));
            options
        } else if name == V4L2_H264 {
            context.set_get_format(Some(pick_drm_prime));
            vec![(c"num_capture_buffers", &buffers)]
        } else {
            Vec::new()
        };
        if let Some(pool) = &pool
            && !decode_into_pool(&mut context, pool)
        {
            return Err(AvError::Unavailable(format!("decoder {name} cannot decode into a DMA pool")));
        }
        open_codec(&mut context, &options).at("open decoder")?;
        Ok(Self { context, name: name.to_owned(), pool })
    }

    /// The name it was opened by.
    #[must_use]
    pub fn name(&self) -> &str {
        &self.name
    }

    /// The pool it decodes into, if any.
    #[must_use]
    pub fn pool(&self) -> Option<&Arc<DmaPool>> {
        self.pool.as_ref()
    }

    /// Feed `packet` (`None` to drain at the end); each decoded picture goes to
    /// `each` as it comes, before the next is asked for.
    ///
    /// One at a time matters: a hardware decoder's pictures are its own buffers,
    /// and one holding them all (as a drain would) starves it into a hang.
    pub fn send(&mut self, packet: Option<&Packet>, each: &mut dyn FnMut(Frame) -> Result<()>) -> Result<()> {
        self.send_until(packet, &mut |frame| {
            each(frame)?;
            Ok(false)
        })
        .map(|_| ())
    }

    /// Stop even mid-drain when a still has reached its picture or budget.
    pub(crate) fn send_until(
        &mut self,
        packet: Option<&Packet>,
        stop: &mut dyn FnMut(Frame) -> Result<bool>,
    ) -> Result<bool> {
        let packet = packet.map(|packet| &packet.0);
        for _ in 0..FULL_RETRIES {
            match self.context.send_packet(packet) {
                Ok(()) => return self.receive(stop).map(|(done, _)| done),
                Err(RsmpegError::DecoderFullError) => {
                    let (done, count) = self.receive(stop)?;
                    if done {
                        return Ok(true);
                    }
                    if count == 0 {
                        std::thread::sleep(FULL_PAUSE);
                    }
                }
                Err(source) => return Err(AvError::Ffmpeg { what: "send packet", source }),
            }
        }
        Err(AvError::Invalid("the decoder stopped taking packets".into()))
    }

    fn receive(&mut self, stop: &mut dyn FnMut(Frame) -> Result<bool>) -> Result<(bool, usize)> {
        let mut count = 0;
        loop {
            match self.context.receive_frame() {
                Ok(frame) => {
                    count += 1;
                    if stop(Frame::of(frame))? {
                        return Ok((true, count));
                    }
                }
                Err(RsmpegError::DecoderDrainError | RsmpegError::DecoderFlushedError) => return Ok((false, count)),
                Err(source) => return Err(AvError::Ffmpeg { what: "receive frame", source }),
            }
        }
    }
}
