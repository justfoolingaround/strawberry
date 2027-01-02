//! Text subtitles as FFmpeg reads them: every format comes out as ASS event lines.

use std::ffi::CString;

use rsmpeg::avcodec::{AVCodec, AVCodecContext};
use rsmpeg::avformat::{AVFormatContextInput, AVIOContextContainer, AVIOContextCustom, AVInputFormat};
use rsmpeg::avutil::AVMem;
use rsmpeg::ffi;

use crate::error::{AvError, Context, Result};
use crate::ffi::{open_codec, subtitle_header, subtitle_lines};
use crate::frame::{Packet, Rational};
use crate::input::{StreamParams, Track};

/// How long a line with no length of its own stays, in milliseconds.
const UNTIMED_MS: i64 = 4_000;
/// How much FFmpeg reads at a time from memory.
const READ: usize = 4096;

/// One line: when it shows, and its ASS event from `ReadOrder` on.
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct Line {
    /// When it appears, in milliseconds on its stream's clock.
    pub start_ms: i64,
    /// For how long.
    pub duration_ms: i64,
    /// `ReadOrder,Layer,Style,Name,MarginL,MarginR,MarginV,Effect,Text`.
    pub chunk: Vec<u8>,
}

/// Reads the packets of one text subtitle stream.
pub struct SubtitleDecoder {
    context: AVCodecContext,
    time_base: Rational,
    styled: bool,
}

impl SubtitleDecoder {
    /// Open the decoder for a stream; an error for drawn (bitmap) subtitles.
    pub fn open(track: &Track) -> Result<Self> {
        Self::of(&track.parameters, track.time_base)
    }

    fn of(parameters: &StreamParams, time_base: Rational) -> Result<Self> {
        let id = parameters.0.codec_id;
        if crate::ffi::bitmap(id) {
            return Err(AvError::Invalid("these subtitles are pictures, not text".into()));
        }
        let codec = AVCodec::find_decoder(id).ok_or_else(|| AvError::Unavailable(format!("subtitle decoder {id}")))?;
        let mut context = AVCodecContext::new(&codec);
        context.apply_codecpar(&parameters.0).at("subtitle decoder parameters")?;
        context.set_pkt_timebase(time_base.raw());
        open_codec(&mut context, &[]).at("open subtitle decoder")?;
        Ok(Self { context, time_base, styled: id == ffi::AV_CODEC_ID_ASS || id == ffi::AV_CODEC_ID_SSA })
    }

    /// Whether the stream brings styles of its own (ASS, SSA).
    #[must_use]
    pub fn styled(&self) -> bool {
        self.styled
    }

    /// The ASS script's head: its styles, as the decoder gives them.
    #[must_use]
    pub fn header(&self) -> String {
        subtitle_header(&self.context)
    }

    /// The lines in `packet`. A damaged one has none, as in players.
    pub fn lines(&mut self, packet: &mut Packet) -> Vec<Line> {
        let Some(pts) = packet.pts() else { return Vec::new() };
        let ms = |ticks: i64| (ticks as f64 * self.time_base.as_f64() * 1000.0).round() as i64;
        let (start_ms, duration_ms) = (ms(pts), ms(packet.duration()));
        let duration_ms = if duration_ms > 0 { duration_ms } else { UNTIMED_MS };
        match self.context.decode_subtitle(Some(&mut packet.0)) {
            Ok(Some(subtitle)) => {
                subtitle_lines(&subtitle).into_iter().map(|chunk| Line { start_ms, duration_ms, chunk }).collect()
            }
            Ok(None) | Err(_) => Vec::new(),
        }
    }
}

/// Open a subtitle file given as text; `format` is FFmpeg's name for it.
pub(crate) fn open_text(text: &str, format: &str) -> Result<AVFormatContextInput> {
    let name = CString::new(format).map_err(|_| AvError::Invalid("a NUL in the format".into()))?;
    let format = AVInputFormat::find(&name).ok_or_else(|| AvError::Unavailable(format!("subtitle format {format}")))?;
    let mut at = 0;
    let read = move |text: &mut Vec<u8>, into: &mut [u8]| -> i32 {
        let count = into.len().min(text.len() - at);
        if count == 0 {
            return ffi::AVERROR_EOF;
        }
        into[..count].copy_from_slice(&text[at..at + count]);
        at += count;
        count as i32
    };
    let data = text.as_bytes().to_vec();
    let io = AVIOContextCustom::alloc_context(AVMem::new(READ), false, data, Some(Box::new(read)), None, None);
    AVFormatContextInput::builder()
        .format(&format)
        .io_context(AVIOContextContainer::Custom(io))
        .open()
        .at("read the subtitle file")
}

/// Every line of a subtitle file given as UTF-8 text; `format` is FFmpeg's name for it
/// (`srt`, `webvtt`).
pub fn read_text(text: &str, format: &str) -> Result<Vec<Line>> {
    let mut input = open_text(text, format)?;
    let (parameters, base) = {
        let streams = input.streams();
        let stream = streams.first().ok_or_else(|| AvError::Invalid("no subtitles in the file".into()))?;
        (StreamParams(stream.codecpar().clone()), Rational::of(stream.time_base))
    };
    let mut decoder = SubtitleDecoder::of(&parameters, base)?;
    let mut lines = Vec::new();
    while let Some(packet) = input.read_packet().at("read the subtitle file")? {
        lines.extend(decoder.lines(&mut Packet::of(packet)));
    }
    if lines.is_empty() {
        return Err(AvError::Invalid("the file has no subtitles in it".into()));
    }
    Ok(lines)
}

#[cfg(test)]
mod tests {
    use super::*;

    fn said(line: &Line) -> String {
        String::from_utf8_lossy(&line.chunk).into_owned()
    }

    #[test]
    fn subrip_lines_keep_their_times_and_markup() {
        let text =
            "1\n00:00:01,500 --> 00:00:03,000\n<i>Hé</i> there\nsecond row\n\n2\n01:00:00,000 --> 01:00:01,000\nlate\n";
        let lines = read_text(text, "srt").unwrap();
        assert_eq!(
            lines.iter().map(|l| (l.start_ms, l.duration_ms)).collect::<Vec<_>>(),
            [(1500, 1500), (3_600_000, 1000)]
        );
        assert!(said(&lines[0]).ends_with(r"{\i1}Hé{\i0} there\Nsecond row"), "{}", said(&lines[0]));
    }

    #[test]
    fn webvtt_lines_come_out_the_same_way() {
        let text = "WEBVTT\n\n00:02.000 --> 00:04.250 align:start\n<b>bold</b> &amp; plain\n";
        let lines = read_text(text, "webvtt").unwrap();
        assert_eq!((lines[0].start_ms, lines[0].duration_ms), (2000, 2250));
        assert!(said(&lines[0]).ends_with(r"{\b1}bold{\b0} & plain"), "{}", said(&lines[0]));
    }

    #[test]
    fn a_file_with_nothing_in_it_says_so() {
        for (text, format) in [("", "srt"), ("WEBVTT\n\n", "webvtt"), ("not subtitles at all", "srt")] {
            assert!(read_text(text, format).is_err(), "{text:?}");
        }
    }
}
