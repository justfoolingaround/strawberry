//! Encoders by name, opened on the first picture, held to its memory contract.
//!
//! Timing: with [`Encoder::with_media_time`] each picture's own presentation
//! time goes through to its packet (in that time base); otherwise pictures are
//! stamped one tick of `1/fps` apart in the order sent. Encoders without
//! B-frames give packets in picture order, so their times are taken from a FIFO
//! of the times sent (the Pi's V4L2 encoder mixes its own up under load). A
//! packet holding only parameter sets takes no FIFO slot: its bytes go in front
//! of the next picture's packet, so every packet is one whole access unit.

use std::collections::VecDeque;
use std::ffi::{CStr, CString};
use std::time::Duration;

use rsmpeg::avcodec::{AVCodec, AVCodecContext, AVPacket};
use rsmpeg::error::RsmpegError;
use rsmpeg::ffi;

use crate::codec::{Codec, EncoderRequest, EncoderSetup, setup};
use crate::error::{AvError, Context, Result};
use crate::ffi::{Bsf, open_codec, packet_data, packet_prepend};
use crate::frame::{Frame, Memory, Packet, PixelFormat, Rational};

/// How often a full encoder is drained before giving up on it.
const FULL_RETRIES: u32 = 2000;
/// The pause between those tries (V4L2 returns buffers asynchronously).
const FULL_PAUSE: Duration = Duration::from_millis(1);

/// The memory an encoder was opened for; every later picture must match.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum InputMemory {
    /// System-memory pictures in this software layout.
    System(PixelFormat),
    /// DRM PRIME pictures it imports without a copy.
    DrmPrime,
}

/// An encoder, opened lazily.
pub struct Encoder {
    name: String,
    setup: EncoderSetup,
    request: EncoderRequest,
    context: Option<AVCodecContext>,
    input: Option<InputMemory>,
    filter: Option<Bsf>,
    media_time: Option<Rational>,
    next_pts: i64,
    last_pts: Option<i64>,
    /// Times of pictures sent and not yet out, when packets keep picture order.
    times: VecDeque<i64>,
    /// Parameter sets waiting for the next picture's packet.
    held: Vec<u8>,
    global_header: bool,
    b_frames: i32,
    /// The next picture is coded as a key frame (a viewer asked for one).
    force_key: bool,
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
            input: None,
            filter: None,
            media_time: None,
            next_pts: 0,
            last_pts: None,
            times: VecDeque::new(),
            held: Vec::new(),
            global_header: false,
            b_frames: 0,
            force_key: false,
        })
    }

    /// Code the next picture as a key frame, so a viewer missing one recovers without waiting
    /// for the next scheduled one. Only encoders that honour a picture's type (libx264, NVENC,
    /// Quick Sync with `forced_idr`, V4L2) do.
    pub fn force_key(&mut self) {
        self.force_key = true;
    }

    /// Put parameter sets in extradata rather than in every key frame (for muxers).
    #[must_use]
    pub fn with_global_header(mut self) -> Self {
        self.global_header = true;
        self
    }

    /// Keep each picture's own time (in `time_base`) instead of counting ticks.
    #[must_use]
    pub fn with_media_time(mut self, time_base: Rational) -> Self {
        self.media_time = Some(time_base);
        self
    }

    /// Insist on this input memory from the first picture on.
    #[must_use]
    pub fn expecting(mut self, input: InputMemory) -> Self {
        self.input = Some(input);
        self
    }

    /// Code like a downloaded source instead of a stream: `preset`, B-frames, and
    /// plain average bitrate (for synthetic test clips).
    pub fn source_like(&mut self, preset: &str, b_frames: &str) {
        self.setup.options = vec![("preset", preset.to_owned()), ("bf", b_frames.to_owned())];
        self.setup.bit_rate = self.request.bitrate;
        self.setup.bitstream_filter = None;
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

    /// The memory it takes, once known.
    #[must_use]
    pub fn input(&self) -> Option<InputMemory> {
        self.input
    }

    /// The time base of its packets.
    #[must_use]
    pub fn time_base(&self) -> Rational {
        self.media_time.unwrap_or(Rational::new(1, self.request.fps.max(1)))
    }

    pub(crate) fn context(&self) -> Option<&AVCodecContext> {
        self.context.as_ref()
    }

    fn contract(&self, frame: &Frame) -> Result<InputMemory> {
        let desc = frame.desc();
        let found = match desc.memory {
            Memory::DrmPrime(layout) if self.setup.accepts_drm && layout.importable() => InputMemory::DrmPrime,
            Memory::System => InputMemory::System(desc.format),
            other => {
                return Err(AvError::Invalid(format!("encoder {} cannot take a picture in {other:?}", self.name)));
            }
        };
        if let InputMemory::System(format) = found
            && format != self.setup.pix_fmt
        {
            return Err(AvError::Invalid(format!(
                "encoder {} takes {} pictures, not {}",
                self.name,
                self.setup.pix_fmt.name(),
                format.name()
            )));
        }
        if (desc.width, desc.height) != (self.request.width, self.request.height) {
            return Err(AvError::Invalid(format!(
                "encoder {} is {}x{}, the picture {}x{}",
                self.name, self.request.width, self.request.height, desc.width, desc.height
            )));
        }
        match self.input {
            Some(expected) if expected != found => Err(AvError::Invalid(format!(
                "encoder {} was opened for {expected:?} pictures, got {found:?}",
                self.name
            ))),
            _ => Ok(found),
        }
    }

    fn open(&mut self, input: InputMemory) -> Result<AVCodecContext> {
        let wanted = CString::new(self.setup.codec).expect("static name");
        let codec = AVCodec::find_encoder_by_name(&wanted)
            .ok_or_else(|| AvError::Unavailable(format!("encoder {}", self.setup.codec)))?;
        let mut context = AVCodecContext::new(&codec);
        context.set_width(self.request.width);
        context.set_height(self.request.height);
        context.set_pix_fmt(match input {
            InputMemory::DrmPrime => ffi::AV_PIX_FMT_DRM_PRIME,
            InputMemory::System(format) => format.0,
        });
        context.set_time_base(self.time_base().raw());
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
        if let Some(chain) = &self.setup.bitstream_filter {
            let chain = CString::new(chain.as_str()).map_err(|_| AvError::Invalid("a NUL in a filter".into()))?;
            self.filter = Some(Bsf::open(&chain, &context)?);
        }
        Ok(context)
    }

    fn stamp(&mut self, frame: &mut Frame) -> Result<i64> {
        let pts = if self.media_time.is_some() {
            let pts = frame.pts().ok_or_else(|| AvError::Invalid("an untimed picture sent with media time".into()))?;
            if self.last_pts.is_some_and(|last| pts <= last) {
                return Err(AvError::Invalid(format!("picture time {pts} does not advance")));
            }
            pts
        } else {
            self.next_pts
        };
        self.next_pts += 1;
        self.last_pts = Some(pts);
        frame.set_pts(Some(pts));
        let kind = if std::mem::take(&mut self.force_key) { ffi::AV_PICTURE_TYPE_I } else { ffi::AV_PICTURE_TYPE_NONE };
        frame.0.set_pict_type(kind);
        Ok(pts)
    }

    /// Encode `frame` (`None` drains at the end); whole access units go to `out`.
    pub fn send(&mut self, frame: Option<&mut Frame>, out: &mut Vec<Packet>) -> Result<()> {
        let Some(frame) = frame else {
            return self.drain(out);
        };
        let input = self.contract(frame)?;
        if self.context.is_none() {
            let context = self.open(input)?;
            self.context = Some(context);
            self.input = Some(input);
        }
        let pts = self.stamp(frame)?;
        if self.b_frames == 0 {
            self.times.push_back(pts);
        }
        for _ in 0..FULL_RETRIES {
            let context = self.context.as_mut().expect("opened above");
            match context.send_frame(Some(&frame.0)) {
                Ok(()) => return self.receive(out).map(|_| ()),
                Err(RsmpegError::SendFrameAgainError) => {
                    if self.receive(out)? == 0 {
                        std::thread::sleep(FULL_PAUSE);
                    }
                }
                Err(source) => return Err(AvError::Ffmpeg { what: "send frame", source }),
            }
        }
        Err(AvError::Invalid(format!("encoder {} stopped taking pictures", self.name)))
    }

    fn drain(&mut self, out: &mut Vec<Packet>) -> Result<()> {
        let Some(context) = self.context.as_mut() else {
            return Ok(());
        };
        match context.send_frame(None) {
            Ok(()) | Err(RsmpegError::EncoderFlushedError) => {}
            Err(source) => return Err(AvError::Ffmpeg { what: "drain encoder", source }),
        }
        self.receive(out).map(|_| ())
    }

    /// Take every packet ready; returns how many access units came out.
    fn receive(&mut self, out: &mut Vec<Packet>) -> Result<usize> {
        let codec = Codec::of_encoder(self.setup.codec);
        let mut count = 0;
        loop {
            let context = self.context.as_mut().expect("opened before receiving");
            let mut packet = match context.receive_packet() {
                Ok(packet) => packet,
                Err(RsmpegError::EncoderDrainError | RsmpegError::EncoderFlushedError) => return Ok(count),
                Err(source) => return Err(AvError::Ffmpeg { what: "receive packet", source }),
            };
            if !whole_access_unit(codec, &mut self.held, &mut packet)? {
                continue;
            }
            if self.b_frames == 0
                && let Some(time) = self.times.pop_front()
            {
                packet.set_pts(time);
                packet.set_dts(time);
            }
            if let Some(filter) = self.filter.as_mut() {
                let flags = packet.flags;
                filter.filter(&mut packet)?;
                packet.set_flags(flags);
            }
            out.push(Packet::of(packet));
            count += 1;
        }
    }
}

/// Hold a packet of parameter sets alone (returns `false`); put held ones in
/// front of the next packet that carries a picture (returns `true`).
fn whole_access_unit(codec: Option<Codec>, held: &mut Vec<u8>, packet: &mut AVPacket) -> Result<bool> {
    if codec.is_some_and(|codec| !has_picture(codec, packet_data(packet))) {
        held.extend_from_slice(packet_data(packet));
        return Ok(false);
    }
    if !held.is_empty() {
        packet_prepend(packet, held)?;
        held.clear();
    }
    Ok(true)
}

/// Whether an encoded packet carries a picture (a VCL NAL unit for H.264/H.265;
/// always for the others, whose encoders emit no header-only packets).
fn has_picture(codec: Codec, data: &[u8]) -> bool {
    let heads = nal_heads(data);
    match codec {
        Codec::H264 => heads.iter().any(|head| (1..=5).contains(&(head & 0x1f))),
        Codec::H265 => heads.iter().any(|head| (head >> 1) & 0x3f < 32),
        _ => true,
    }
}

/// The first byte of each NAL unit in an Annex B byte stream.
#[must_use]
pub fn nal_heads(data: &[u8]) -> Vec<u8> {
    let mut heads = Vec::new();
    let mut i = 0;
    while i + 3 < data.len() {
        if data[i] == 0 && data[i + 1] == 0 && data[i + 2] == 1 {
            heads.push(data[i + 3]);
            i += 3;
        } else {
            i += 1;
        }
    }
    heads
}

#[cfg(test)]
mod tests {
    use super::*;

    const SPS: [u8; 6] = [0, 0, 0, 1, 0x67, 0x42];
    const PPS: [u8; 6] = [0, 0, 0, 1, 0x68, 0xce];
    const IDR: [u8; 6] = [0, 0, 0, 1, 0x65, 0x88];

    #[test]
    fn parameter_sets_alone_are_not_a_picture_but_a_slice_is() {
        assert!(!has_picture(Codec::H264, &[SPS, PPS].concat()));
        assert!(has_picture(Codec::H264, &[SPS, PPS, IDR].concat()));
        // H.265 VPS/SPS/PPS (32..34) alone, then with an IDR_W_RADL slice (19).
        let headers = [0, 0, 1, 0x40, 1, 0, 0, 1, 0x42, 1, 0, 0, 1, 0x44, 1];
        assert!(!has_picture(Codec::H265, &headers));
        assert!(has_picture(Codec::H265, &[&headers[..], &[0, 0, 1, 0x26, 1]].concat()));
    }

    #[test]
    fn held_headers_go_in_front_of_the_next_packet() {
        let mut packet = AVPacket::new();
        packet_prepend(&mut packet, &IDR).unwrap();
        packet_prepend(&mut packet, &[SPS, PPS].concat()).unwrap();
        assert_eq!(packet_data(&packet), [SPS, PPS, IDR].concat());
    }

    fn packet(bytes: &[u8]) -> AVPacket {
        let mut packet = AVPacket::new();
        packet_prepend(&mut packet, bytes).unwrap();
        packet
    }

    #[test]
    fn a_header_only_packet_waits_for_the_next_picture() {
        let mut held = Vec::new();
        let mut headers = packet(&[SPS, PPS].concat());
        assert!(!whole_access_unit(Some(Codec::H264), &mut held, &mut headers).unwrap());
        let mut picture = packet(&IDR);
        assert!(whole_access_unit(Some(Codec::H264), &mut held, &mut picture).unwrap());
        assert_eq!(packet_data(&picture), [SPS, PPS, IDR].concat());
        assert!(held.is_empty());
        let mut next = packet(&IDR);
        assert!(whole_access_unit(Some(Codec::H264), &mut held, &mut next).unwrap());
        assert_eq!(packet_data(&next), IDR);
    }

    fn software(width: i32, height: i32) -> Encoder {
        Encoder::new("software", EncoderRequest { width, height, fps: 30, bitrate: 500_000 }).unwrap()
    }

    fn picture(width: i32, height: i32, pts: i64) -> Frame {
        let mut raw = rsmpeg::avutil::AVFrame::new();
        raw.set_width(width);
        raw.set_height(height);
        raw.set_format(ffi::AV_PIX_FMT_YUV420P);
        raw.alloc_buffer().unwrap();
        raw.set_pts(pts);
        Frame::of(raw)
    }

    #[test]
    fn media_time_goes_through_to_the_packets() {
        let mut encoder = software(64, 48).with_media_time(Rational::new(1, 90_000));
        let mut out = Vec::new();
        for pts in [3000, 6000, 9000, 12_000] {
            encoder.send(Some(&mut picture(64, 48, pts)), &mut out).unwrap();
        }
        encoder.send(None, &mut out).unwrap();
        let times: Vec<_> = out.iter().map(|p| p.pts().unwrap()).collect();
        assert_eq!(times, [3000, 6000, 9000, 12_000]);
        assert!(out.iter().all(|p| has_picture(Codec::H264, p.data())));
    }

    #[test]
    fn a_forced_key_frame_comes_at_once_instead_of_at_the_next_group() {
        let mut encoder = software(64, 48);
        let mut out = Vec::new();
        for n in 0..20 {
            if n == 10 {
                encoder.force_key();
            }
            encoder.send(Some(&mut picture(64, 48, n)), &mut out).unwrap();
        }
        encoder.send(None, &mut out).unwrap();
        let keys: Vec<_> = out.iter().enumerate().filter(|(_, p)| p.is_key()).map(|(n, _)| n).collect();
        // A group is a second (30 pictures): without the request only the first is a key.
        assert_eq!(keys, [0, 10]);
    }

    #[test]
    fn a_picture_time_that_does_not_advance_is_refused() {
        let mut encoder = software(64, 48).with_media_time(Rational::new(1, 90_000));
        let mut out = Vec::new();
        encoder.send(Some(&mut picture(64, 48, 3000)), &mut out).unwrap();
        assert!(encoder.send(Some(&mut picture(64, 48, 3000)), &mut out).is_err());
    }

    #[test]
    fn a_picture_of_another_size_breaks_the_contract() {
        let mut encoder = software(64, 48);
        let mut out = Vec::new();
        encoder.send(Some(&mut picture(64, 48, 0)), &mut out).unwrap();
        assert_eq!(encoder.input(), Some(InputMemory::System(PixelFormat::YUV420P)));
        assert!(encoder.send(Some(&mut picture(32, 48, 1)), &mut out).is_err());
    }

    #[test]
    fn an_expected_memory_is_held_to_from_the_first_picture() {
        let mut encoder = software(64, 48).expecting(InputMemory::DrmPrime);
        assert!(encoder.send(Some(&mut picture(64, 48, 0)), &mut Vec::new()).is_err());
    }
}
