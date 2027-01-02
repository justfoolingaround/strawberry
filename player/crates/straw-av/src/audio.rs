//! Audio: any source track decoded, converted to 48 kHz stereo and coded as
//! Opus in exact 20 ms frames, as Discord takes it.

use std::ffi::CStr;

use rsmpeg::avcodec::{AVCodec, AVCodecContext};
use rsmpeg::avutil::{AVChannelLayout, AVFrame};
use rsmpeg::error::RsmpegError;
use rsmpeg::ffi;

use crate::error::{AvError, Context, Result};
use crate::ffi::{SampleFifo, open_codec, resampler_for};
use crate::frame::{Packet, Rational};
use crate::input::StreamParams;

/// Opus's sample rate.
pub const OPUS_RATE: i32 = 48_000;
/// Samples per channel in one 20 ms Opus frame.
pub const OPUS_FRAME: i32 = 960;
/// The Opus bitrate Discord clients send music at.
pub const OPUS_BITRATE: i64 = 128_000;
/// Opus channels.
const CHANNELS: i32 = 2;

/// Decoded audio, owned.
pub struct AudioFrame(pub(crate) AVFrame);

impl AudioFrame {
    /// Presentation time in its stream's time base.
    #[must_use]
    pub fn pts(&self) -> Option<i64> {
        (self.0.pts != ffi::AV_NOPTS_VALUE).then_some(self.0.pts)
    }

    /// Samples per channel.
    #[must_use]
    pub fn samples(&self) -> i32 {
        self.0.nb_samples
    }

    /// Its sample rate.
    #[must_use]
    pub fn rate(&self) -> i32 {
        self.0.sample_rate
    }
}

/// A software audio decoder.
pub struct AudioDecoder {
    context: AVCodecContext,
}

impl AudioDecoder {
    /// Open the decoder for a stream.
    pub fn open(parameters: &StreamParams, time_base: Rational) -> Result<Self> {
        let codec = AVCodec::find_decoder(parameters.0.codec_id)
            .ok_or_else(|| AvError::Unavailable(format!("audio decoder {}", parameters.0.codec_id)))?;
        let mut context = AVCodecContext::new(&codec);
        context.apply_codecpar(&parameters.0).at("audio decoder parameters")?;
        context.set_pkt_timebase(time_base.raw());
        open_codec(&mut context, &[]).at("open audio decoder")?;
        Ok(Self { context })
    }

    /// Feed `packet` (`None` drains); each decoded frame goes to `each`.
    pub fn send(&mut self, packet: Option<&Packet>, each: &mut dyn FnMut(AudioFrame) -> Result<()>) -> Result<()> {
        match self.context.send_packet(packet.map(|p| &p.0)) {
            // A damaged packet is skipped, as players do; the stream goes on.
            Ok(()) | Err(RsmpegError::AVError(ffi::AVERROR_INVALIDDATA)) => {}
            Err(RsmpegError::DecoderFlushedError) => return Ok(()),
            Err(source) => return Err(AvError::Ffmpeg { what: "send audio packet", source }),
        }
        loop {
            match self.context.receive_frame() {
                Ok(frame) => each(AudioFrame(frame))?,
                Err(RsmpegError::DecoderDrainError | RsmpegError::DecoderFlushedError) => return Ok(()),
                Err(source) => return Err(AvError::Ffmpeg { what: "receive audio frame", source }),
            }
        }
    }
}

/// One Opus packet and its time in 48 kHz samples.
#[derive(Clone, Debug, PartialEq, Eq)]
pub struct OpusPacket {
    /// The packet.
    pub data: Vec<u8>,
    /// Its start, in samples at 48 kHz from the first sample sent.
    pub pts: i64,
}

/// Converts and codes audio as Opus, 20 ms at a time.
pub struct OpusEncoder {
    encoder: AVCodecContext,
    resampler: Option<(rsmpeg::swresample::SwrContext, (i32, i32, i32))>,
    fifo: SampleFifo,
    next_pts: i64,
}

impl OpusEncoder {
    /// An encoder at `bitrate` bits per second.
    pub fn new(bitrate: i64) -> Result<Self> {
        let codec =
            AVCodec::find_encoder_by_name(c"libopus").ok_or_else(|| AvError::Unavailable("encoder libopus".into()))?;
        let mut encoder = AVCodecContext::new(&codec);
        encoder.set_sample_rate(OPUS_RATE);
        encoder.set_ch_layout(AVChannelLayout::from_nb_channels(CHANNELS).into_inner());
        encoder.set_sample_fmt(ffi::AV_SAMPLE_FMT_S16);
        encoder.set_bit_rate(bitrate);
        encoder.set_time_base(ffi::AVRational { num: 1, den: OPUS_RATE });
        let options: [(&CStr, &CStr); 2] = [(c"frame_duration", c"20"), (c"application", c"audio")];
        open_codec(&mut encoder, &options).at("open libopus")?;
        Ok(Self { encoder, resampler: None, fifo: SampleFifo::new(ffi::AV_SAMPLE_FMT_S16, CHANNELS), next_pts: 0 })
    }

    fn template() -> AVFrame {
        let mut frame = AVFrame::new();
        frame.set_ch_layout(AVChannelLayout::from_nb_channels(CHANNELS).into_inner());
        frame.set_sample_rate(OPUS_RATE);
        frame.set_format(ffi::AV_SAMPLE_FMT_S16);
        frame
    }

    fn convert(&mut self, frame: &AVFrame) -> Result<AVFrame> {
        // swr_init replaces an unspecified channel order with the default one,
        // after which every such frame looks "changed"; name the default here.
        let normalised;
        let frame = if frame.ch_layout().order == ffi::AV_CHANNEL_ORDER_UNSPEC {
            let mut named = frame.clone();
            named.set_ch_layout(AVChannelLayout::from_nb_channels(frame.ch_layout().nb_channels).into_inner());
            normalised = named;
            &normalised
        } else {
            frame
        };
        let key = (frame.sample_rate, frame.format, frame.ch_layout().nb_channels);
        let mut converted = Self::template();
        if self.resampler.as_ref().is_none_or(|(_, made_for)| *made_for != key) {
            self.resampler = Some((resampler_for(&converted, frame)?, key));
        }
        let (context, _) = self.resampler.as_ref().expect("made above");
        context.convert_frame(Some(frame), &mut converted).at("convert audio")?;
        Ok(converted)
    }

    /// Add `frame`; every whole 20 ms Opus packet ready goes to `out`.
    pub fn push(&mut self, frame: &AudioFrame, out: &mut Vec<OpusPacket>) -> Result<()> {
        let converted = self.convert(&frame.0)?;
        if converted.nb_samples > 0 {
            self.fifo.push(&converted)?;
        }
        while self.fifo.len() >= OPUS_FRAME {
            self.encode_one(OPUS_FRAME, out)?;
        }
        Ok(())
    }

    /// Add one 20 ms frame of silence (for sources without sound).
    pub fn push_silence(&mut self, out: &mut Vec<OpusPacket>) -> Result<()> {
        let mut frame = Self::template();
        frame.set_nb_samples(OPUS_FRAME);
        frame.alloc_buffer().at("allocate audio")?;
        crate::ffi::silence_after(&mut frame, 0, OPUS_FRAME)?;
        self.fifo.push(&frame)?;
        self.encode_one(OPUS_FRAME, out)
    }

    /// At the end: the remainder, padded to a whole frame, and the encoder's tail.
    pub fn finish(&mut self, out: &mut Vec<OpusPacket>) -> Result<()> {
        if let Some((context, _)) = self.resampler.as_ref() {
            let mut tail = Self::template();
            context.convert_frame(None, &mut tail).at("drain audio converter")?;
            if tail.nb_samples > 0 {
                self.fifo.push(&tail)?;
            }
        }
        while self.fifo.len() >= OPUS_FRAME {
            self.encode_one(OPUS_FRAME, out)?;
        }
        if self.fifo.len() > 0 {
            self.encode_one(self.fifo.len(), out)?;
        }
        match self.encoder.send_frame(None) {
            Ok(()) | Err(RsmpegError::EncoderFlushedError) => {}
            Err(source) => return Err(AvError::Ffmpeg { what: "drain libopus", source }),
        }
        self.receive(out)
    }

    fn encode_one(&mut self, samples: i32, out: &mut Vec<OpusPacket>) -> Result<()> {
        let mut frame = Self::template();
        frame.set_nb_samples(OPUS_FRAME);
        frame.alloc_buffer().at("allocate audio")?;
        if samples < OPUS_FRAME {
            // The last, short frame: silence after the samples, a whole frame sent.
            frame.set_nb_samples(samples);
            self.fifo.pop_into(&mut frame)?;
            crate::ffi::silence_after(&mut frame, samples, OPUS_FRAME)?;
        } else {
            self.fifo.pop_into(&mut frame)?;
        }
        frame.set_nb_samples(OPUS_FRAME);
        frame.set_pts(self.next_pts);
        self.next_pts += i64::from(OPUS_FRAME);
        self.encoder.send_frame(Some(&frame)).at("send audio")?;
        self.receive(out)
    }

    fn receive(&mut self, out: &mut Vec<OpusPacket>) -> Result<()> {
        loop {
            match self.encoder.receive_packet() {
                Ok(packet) => {
                    out.push(OpusPacket { data: crate::ffi::packet_data(&packet).to_vec(), pts: packet.pts });
                }
                Err(RsmpegError::EncoderDrainError | RsmpegError::EncoderFlushedError) => return Ok(()),
                Err(source) => return Err(AvError::Ffmpeg { what: "receive Opus", source }),
            }
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::input::{Demuxed, Input, OpenOptions};

    /// A mono 16-bit WAV of a 440 Hz tone.
    fn wav(rate: u32, samples: u32) -> Vec<u8> {
        let data = samples * 2;
        let mut out = Vec::new();
        out.extend_from_slice(b"RIFF");
        out.extend_from_slice(&(36 + data).to_le_bytes());
        out.extend_from_slice(b"WAVEfmt ");
        out.extend_from_slice(&16_u32.to_le_bytes());
        out.extend_from_slice(&1_u16.to_le_bytes());
        out.extend_from_slice(&1_u16.to_le_bytes());
        out.extend_from_slice(&rate.to_le_bytes());
        out.extend_from_slice(&(rate * 2).to_le_bytes());
        out.extend_from_slice(&2_u16.to_le_bytes());
        out.extend_from_slice(&16_u16.to_le_bytes());
        out.extend_from_slice(b"data");
        out.extend_from_slice(&data.to_le_bytes());
        for n in 0..samples {
            let value = (f64::from(n) * 440.0 * std::f64::consts::TAU / f64::from(rate)).sin() * 8000.0;
            out.extend_from_slice(&(value as i16).to_le_bytes());
        }
        out
    }

    #[test]
    fn media_audio_only() {
        let dir = tempfile::tempdir().unwrap();
        let path = dir.path().join("tone.wav");
        std::fs::write(&path, wav(8000, 8000)).unwrap();
        let url = path.to_str().unwrap();
        let options = OpenOptions::default();
        let info = crate::describe::probe(url, &options).unwrap();
        assert!(info.video.is_none());
        let a = info.audio.unwrap();
        assert_eq!(a.codec, "pcm_s16le");
        assert_eq!((a.channels, a.sample_rate, a.bitrate), (1, 8000, Some(128_000)));
        assert!(crate::describe::still(url, &options, 0.0, 640).unwrap().is_none());
    }
    /// The packets, and how many were out before `finish`.
    fn opus_of(rate: u32, samples: u32) -> (Vec<OpusPacket>, usize) {
        let dir = tempfile::tempdir().unwrap();
        let path = dir.path().join("tone.wav");
        std::fs::write(&path, wav(rate, samples)).unwrap();
        let options = OpenOptions { audio_only: true, ..OpenOptions::default() };
        let mut input = Input::open_with(path.to_str().unwrap(), &options).unwrap();
        let track = input.audio.clone().unwrap();
        let mut decoder = AudioDecoder::open(&track.parameters, track.time_base).unwrap();
        let mut encoder = OpusEncoder::new(OPUS_BITRATE).unwrap();
        let mut out = Vec::new();
        while let Some(Demuxed::Audio(packet)) = input.read().unwrap() {
            decoder.send(Some(&packet), &mut |frame| encoder.push(&frame, &mut out)).unwrap();
        }
        decoder.send(None, &mut |frame| encoder.push(&frame, &mut out)).unwrap();
        let streamed = out.len();
        encoder.finish(&mut out).unwrap();
        (out, streamed)
    }

    #[test]
    fn a_second_at_44_1_khz_mono_becomes_fifty_20_ms_packets_in_a_row() {
        let (packets, streamed) = opus_of(44_100, 44_100);
        // Packets come out as the audio goes in, not all at the end.
        assert!(streamed >= 48, "{streamed} packets before the end");
        // 48 000 converted samples, plus at most one padded frame for the
        // resampler's tail; libopus adds its lookahead frame at the end.
        assert!((50..=52).contains(&packets.len()), "{} packets", packets.len());
        assert!(packets.windows(2).all(|w| w[1].pts - w[0].pts == i64::from(OPUS_FRAME)));
        assert!(packets.iter().all(|p| !p.data.is_empty()));
    }

    #[test]
    fn a_short_tail_is_padded_to_a_whole_frame_not_lost() {
        // 30 ms at 48 kHz is one whole frame and a 10 ms tail: one packet more
        // than 20 ms exactly.
        let (whole, _) = opus_of(48_000, 960);
        let (tailed, _) = opus_of(48_000, 1_440);
        assert_eq!(tailed.len(), whole.len() + 1);
    }
}
