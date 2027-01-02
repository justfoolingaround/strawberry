//! Reading a source: its best video and audio tracks, from a file or a URL.

use std::ffi::CString;
use std::sync::Arc;
use std::sync::atomic::AtomicBool;
use std::time::Duration;

use rsmpeg::avcodec::AVCodecParameters;
use rsmpeg::avformat::AVFormatContextInput;
use rsmpeg::ffi;

use crate::codec::Codec;
use crate::error::{AvError, Context, Result};
use crate::ffi::open_input;
use crate::frame::{Packet, Rational};

/// A stream's codec description, as a decoder is opened from.
#[derive(Clone)]
pub struct StreamParams(pub(crate) AVCodecParameters);

impl StreamParams {
    /// Coded width (0 for audio).
    #[must_use]
    pub fn width(&self) -> i32 {
        self.0.width
    }

    /// Coded height (0 for audio).
    #[must_use]
    pub fn height(&self) -> i32 {
        self.0.height
    }

    /// The video codec, when it is one of ours.
    #[must_use]
    pub fn codec(&self) -> Option<Codec> {
        Codec::of_id(self.0.codec_id)
    }

    /// Whether this is Opus audio (which a stream can pass through uncoded).
    #[must_use]
    pub fn is_opus(&self) -> bool {
        self.0.codec_id == ffi::AV_CODEC_ID_OPUS
    }

    /// Audio sample rate (0 for video).
    #[must_use]
    pub fn sample_rate(&self) -> i32 {
        self.0.sample_rate
    }
}

/// One track of a source.
#[derive(Clone)]
pub struct Track {
    /// Its index in the container.
    pub index: usize,
    /// Its codec description.
    pub parameters: StreamParams,
    /// Its time base.
    pub time_base: Rational,
    /// Its frame count, when the container says (0 otherwise).
    pub frames: i64,
    /// Its average rate (pictures per second), when known.
    pub rate: Rational,
    /// When it starts, in its time base, when known.
    pub start: Option<i64>,
}

/// How to open a source.
#[derive(Clone, Default)]
pub struct OpenOptions {
    /// HTTP request headers, as name and value.
    pub headers: Vec<(String, String)>,
    /// The longest a single network wait may take (default 15 s).
    pub timeout: Option<Duration>,
    /// Setting this interrupts any wait; reads then fail.
    pub cancel: Option<Arc<AtomicBool>>,
    /// Whether a video track is required (default) or audio alone will do.
    pub audio_only: bool,
    /// Where reading will begin, in seconds from the beginning, for the sources that must be
    /// opened there (see [`Input::seek`], which is still to be called).
    pub begin: f64,
}

/// A demuxed packet, by track.
pub enum Demuxed {
    /// From the video track.
    Video(Packet),
    /// From the audio track.
    Audio(Packet),
    /// From the subtitle track chosen with [`Input::take_subtitles`].
    Subtitle(Packet),
}

/// The default longest network wait.
const NETWORK_TIMEOUT: Duration = Duration::from_secs(15);

/// An opened source.
pub struct Input {
    pub(crate) context: AVFormatContextInput,
    /// Its video track (absent only when opened audio-only).
    pub video: Option<Track>,
    /// Its audio track, if it has one.
    pub audio: Option<Track>,
    /// The subtitle track to read too, if one was chosen.
    subtitles: Option<usize>,
    /// Its duration in seconds, when known.
    pub duration: Option<f64>,
    /// Where its clock starts (its earliest stream), in seconds, when the container says.
    pub start: Option<f64>,
    /// It was opened at [`OpenOptions::begin`] already.
    begun: bool,
    // Both are read by the context, which goes first (fields go in order).
    _cancel: Arc<AtomicBool>,
    _cutting: Option<Box<crate::ffi::Cutting>>,
}

fn track(context: &AVFormatContextInput, kind: ffi::AVMediaType) -> Result<Option<Track>> {
    let Some((index, _)) = context.find_best_stream(kind).at("find a track")? else {
        return Ok(None);
    };
    let streams = context.streams();
    let attached = ffi::AV_DISPOSITION_ATTACHED_PIC as i32;
    let index = if streams[index].disposition & attached != 0 {
        let Some(other) = streams.iter().position(|s| s.codecpar().codec_type == kind && s.disposition & attached == 0)
        else {
            return Ok(None);
        };
        other
    } else {
        index
    };
    let stream = &streams[index];
    Ok(Some(Track {
        index,
        parameters: StreamParams(stream.codecpar().clone()),
        time_base: Rational::of(stream.time_base),
        frames: stream.nb_frames,
        rate: Rational::of(stream.avg_frame_rate),
        start: (stream.start_time != ffi::AV_NOPTS_VALUE).then_some(stream.start_time),
    }))
}

fn network_options(options: &OpenOptions) -> Result<Vec<(CString, CString)>> {
    let timeout = options.timeout.unwrap_or(NETWORK_TIMEOUT).as_micros().to_string();
    let mut pairs = vec![
        ("rw_timeout".to_owned(), timeout),
        ("reconnect".to_owned(), "1".to_owned()),
        ("reconnect_on_network_error".to_owned(), "1".to_owned()),
        ("reconnect_delay_max".to_owned(), "5".to_owned()),
        // FFmpeg refuses HLS media whose name ends in something it does not list (`.fmp4`, say),
        // whatever the file holds. The protocols a network playlist may use stay limited.
        ("extension_picky".to_owned(), "0".to_owned()),
    ];
    if !options.headers.is_empty() {
        let headers = options.headers.iter().fold(String::new(), |mut all, (name, value)| {
            all.push_str(name);
            all.push_str(": ");
            all.push_str(value);
            all.push_str("\r\n");
            all
        });
        pairs.push(("headers".to_owned(), headers));
    }
    pairs
        .into_iter()
        .map(|(key, value)| Ok((CString::new(key)?, CString::new(value)?)))
        .collect::<std::result::Result<_, std::ffi::NulError>>()
        .map_err(|_| AvError::Invalid("a NUL in an input option".into()))
}

impl Input {
    /// Open a local file and pick its tracks; it must have video.
    pub fn open(path: &str) -> Result<Self> {
        Self::open_with(path, &OpenOptions::default())
    }

    /// Open `url` (a path or a network address) as `options` say.
    pub fn open_with(url: &str, options: &OpenOptions) -> Result<Self> {
        let input = Self::inspect(url, options)?;
        if input.video.is_none() && !(options.audio_only && input.audio.is_some()) {
            return Err(AvError::Invalid(if options.audio_only { "no audio track" } else { "no video track" }.into()));
        }
        Ok(input)
    }

    pub(crate) fn inspect(url: &str, options: &OpenOptions) -> Result<Self> {
        let address = CString::new(url).map_err(|_| AvError::Invalid("a NUL in the address".into()))?;
        let cancel = options.cancel.clone().unwrap_or_default();
        let network = url.contains("://") && !url.starts_with("file:");
        let pairs = if network { network_options(options)? } else { Vec::new() };
        let (context, cut, cutting) = open_input(&address, &pairs, &cancel, options.begin)?;
        let video = track(&context, ffi::AVMEDIA_TYPE_VIDEO)?;
        let audio = track(&context, ffi::AVMEDIA_TYPE_AUDIO)?;
        let duration = (context.duration > 0)
            .then(|| context.duration as f64 / f64::from(ffi::AV_TIME_BASE) + cut.map_or(0.0, |c| c.length));
        let start = (context.start_time != ffi::AV_NOPTS_VALUE)
            .then(|| context.start_time as f64 / f64::from(ffi::AV_TIME_BASE) - cut.map_or(0.0, |c| c.start));
        Ok(Self {
            context,
            video,
            audio,
            subtitles: None,
            duration,
            start,
            begun: cut.is_some(),
            _cancel: cancel,
            _cutting: cutting,
        })
    }

    /// The video track; an error for an audio-only input.
    pub fn video_track(&self) -> Result<&Track> {
        self.video.as_ref().ok_or_else(|| AvError::Invalid("no video track".into()))
    }

    /// Read the subtitle stream `index` too; an error if there is no such stream.
    pub fn take_subtitles(&mut self, index: usize) -> Result<Track> {
        let streams = self.context.streams();
        let stream = streams
            .get(index)
            .filter(|s| s.codecpar().codec_type == ffi::AVMEDIA_TYPE_SUBTITLE)
            .ok_or_else(|| AvError::Invalid(format!("no subtitle stream {index}")))?;
        let track = Track {
            index,
            parameters: StreamParams(stream.codecpar().clone()),
            time_base: Rational::of(stream.time_base),
            frames: stream.nb_frames,
            rate: Rational::of(stream.avg_frame_rate),
            start: (stream.start_time != ffi::AV_NOPTS_VALUE).then_some(stream.start_time),
        };
        self.subtitles = Some(index);
        Ok(track)
    }

    /// The fonts that came with the media (Matroska attachments), by file name.
    #[must_use]
    pub fn fonts(&self) -> Vec<(String, Vec<u8>)> {
        let font = [ffi::AV_CODEC_ID_TTF, ffi::AV_CODEC_ID_OTF];
        self.context
            .streams()
            .iter()
            .filter(|s| font.contains(&s.codecpar().codec_id))
            .map(|s| {
                let name = crate::ffi::tag(s, c"filename").unwrap_or_else(|| "font".into());
                (name, crate::ffi::extradata(&s.codecpar()).to_vec())
            })
            .filter(|(_, data)| !data.is_empty())
            .collect()
    }

    /// The next packet of the video, audio or chosen subtitle track; `None` at the end.
    pub fn read(&mut self) -> Result<Option<Demuxed>> {
        let video = self.video.as_ref().map(|t| t.index);
        let audio = self.audio.as_ref().map(|t| t.index);
        while let Some(packet) = self.context.read_packet().at("read")? {
            let index = Some(packet.stream_index as usize);
            if index == video {
                return Ok(Some(Demuxed::Video(Packet::of(packet))));
            }
            if index == audio {
                return Ok(Some(Demuxed::Audio(Packet::of(packet))));
            }
            if index == self.subtitles {
                return Ok(Some(Demuxed::Subtitle(Packet::of(packet))));
            }
        }
        Ok(None)
    }

    /// The next packet of the video track; `None` at the end.
    pub fn next_video(&mut self) -> Result<Option<Packet>> {
        loop {
            match self.read()? {
                Some(Demuxed::Video(packet)) => return Ok(Some(packet)),
                Some(Demuxed::Audio(_) | Demuxed::Subtitle(_)) => {}
                None => return Ok(None),
            }
        }
    }

    /// Jump to the key frame at or before `seconds` on the container's clock (add [`Input::start`]
    /// to go to a time counted from the beginning). The first seek of an input opened at its
    /// [`OpenOptions::begin`] is that one, and already done.
    pub fn seek(&mut self, seconds: f64) -> Result<()> {
        if std::mem::take(&mut self.begun) {
            return Ok(());
        }
        let target = (seconds.max(0.0) * f64::from(ffi::AV_TIME_BASE)) as i64;
        self.context.seek(-1, target, ffi::AVSEEK_FLAG_BACKWARD as i32).at("seek")
    }
}
