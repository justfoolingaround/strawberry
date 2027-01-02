//! Reading a track ahead of the clock: open, demux, decode, fit and encode on
//! worker threads, the pictures and the sound each in a feed of their own.
//!
//! Nothing here runs on the caller's task: [`start`] returns at once, and a
//! supervisor thread first waits for the previous track's workers (so two
//! never hold an encoder at the same time), then opens and seeks the inputs,
//! reports what it found on [`Feeds::opened`], and runs the workers. Each feed
//! ends with its own [`Media::End`], so a separate sound file and the picture
//! finish independently.

use std::sync::Arc;
use std::sync::atomic::{AtomicBool, Ordering};
use std::sync::mpsc::{Receiver as FrameReceiver, sync_channel};
use std::thread::JoinHandle;
use std::time::{Duration, Instant};

use bytes::Bytes;
use straw_av::audio::{AudioDecoder, OPUS_BITRATE, OPUS_FRAME, OPUS_RATE, OpusEncoder};
use straw_av::codec::EncoderRequest;
use straw_av::decode::Decoder;
use straw_av::encode::Encoder;
use straw_av::input::{Demuxed, Input, OpenOptions, Track};
use straw_av::{AvError, Frame, Packet};
use straw_media::{Access, AccessUnit, AccessUnitFields, Cadence, Epoch, MediaTime, OpusPacket, Rational};
use tokio::sync::{mpsc, oneshot};

use crate::captions::{self, Captions, Reading};
use crate::fit::Fit;
use crate::spec::{Output, TrackSpec};

/// Pictures between the decoding and the encoding thread.
const HANDOFF: usize = 4;
/// Items in flight per feed between the workers and the player.
const FEED: usize = 16;
/// How long a new track waits for the previous one's workers before opening anyway.
pub const TEARDOWN: Duration = Duration::from_secs(5);
/// A separate sound file that starts further than this from its picture is timed from
/// its own start (SHARED_CLOCK_SECONDS).
const SHARED_CLOCK: f64 = 30.0;
/// Sound this far before a seek's target is still kept (START_SLACK_SECONDS).
const START_SLACK: f64 = 0.021;
/// Times closer than this are the same time (TIME_EPSILON_SECONDS).
const EPSILON: f64 = 0.001;

/// The latest picture sent, kept about once a second for previews.
pub type Preview = Arc<std::sync::Mutex<Option<Frame>>>;

/// What a feed carries.
#[derive(Debug)]
pub enum Media<T> {
    /// An encoded picture, or a 20 ms Opus packet.
    Item(T),
    /// The feed ended: cleanly, or with the reason it could not go on.
    End(Result<(), String>),
}

/// What is known about a track once it is open.
#[derive(Clone, Debug, Default)]
pub struct Opened {
    /// Its duration in seconds, when the container says.
    pub duration: Option<f64>,
    /// Whether it can be sought.
    pub seekable: bool,
    /// Whether its pictures and sound come from one demuxer (then one feed waiting for
    /// room holds the other up).
    pub interleaved: bool,
    /// Why its subtitles cannot be shown, when they cannot; it plays all the same.
    pub subtitles_failed: Option<String>,
}

/// A track's media, as its workers make it. A feed whose sender is gone without an
/// [`Media::End`] ended cleanly (the track has no such stream).
pub struct Feeds {
    /// Encoded pictures.
    pub video: mpsc::Receiver<Media<AccessUnit>>,
    /// Opus packets.
    pub audio: mpsc::Receiver<Media<OpusPacket>>,
    /// What the track turned out to be once open, or why it could not be opened.
    pub opened: oneshot::Receiver<Result<Opened, String>>,
}

/// A track being read. Dropping it (or [`Producer::stop`]) asks the workers to end.
pub struct Producer {
    cancel: Arc<AtomicBool>,
    key: Arc<AtomicBool>,
    thread: Option<JoinHandle<()>>,
}

impl Producer {
    /// Ask the workers to stop; an open or a network wait is interrupted.
    pub fn stop(&self) {
        self.cancel.store(true, Ordering::Relaxed);
    }

    /// Code the next picture as a key frame (a viewer asked for one).
    pub fn keyframe(&self) {
        self.key.store(true, Ordering::Relaxed);
    }

    /// Whether every worker has finished.
    #[must_use]
    pub fn finished(&self) -> bool {
        self.thread.as_ref().is_none_or(JoinHandle::is_finished)
    }

    /// Stop and wait up to `deadline` for the workers; whether they all finished.
    /// Blocks: call it from a worker or a blocking task.
    #[must_use]
    pub fn join(mut self, deadline: Duration) -> bool {
        self.stop();
        let until = Instant::now() + deadline;
        while !self.finished() {
            if Instant::now() >= until {
                return false;
            }
            std::thread::sleep(Duration::from_millis(5));
        }
        if let Some(thread) = self.thread.take() {
            drop(thread.join());
        }
        true
    }
}

impl Drop for Producer {
    fn drop(&mut self) {
        self.cancel.store(true, Ordering::Relaxed);
    }
}

fn seconds(pts: Option<i64>, base: straw_av::Rational) -> Option<f64> {
    pts.map(|pts| pts as f64 * base.as_f64())
}

/// A time in `base` ticks as media time counted from `origin` seconds.
fn media_time(pts: Option<i64>, base: straw_av::Rational, origin: f64) -> Option<MediaTime> {
    let base = Rational::new(u32::try_from(base.num).ok()?, u32::try_from(base.den).ok()?);
    let at = pts.and_then(|pts| MediaTime::from_ticks(pts, base))?;
    Some(MediaTime(at.0 - (origin * 1e9).round() as i64))
}

fn open(
    url: &str,
    headers: &[(String, String)],
    cancel: &Arc<AtomicBool>,
    audio_only: bool,
    begin: f64,
) -> Result<Input, String> {
    let options = OpenOptions {
        headers: headers.to_vec(),
        cancel: Some(Arc::clone(cancel)),
        audio_only,
        begin,
        ..OpenOptions::default()
    };
    Input::open_with(url, &options).map_err(|e| e.to_string())
}

/// Start reading `spec` for `output` once the `previous` tracks' workers are done; media is
/// stamped with `epoch`. Returns at once: the inputs are opened on a worker thread.
#[must_use]
pub fn start(
    spec: &TrackSpec,
    output: &Output,
    epoch: Epoch,
    preview: &Preview,
    previous: Vec<Producer>,
) -> (Producer, Feeds) {
    let cancel = Arc::new(AtomicBool::new(false));
    let key = Arc::new(AtomicBool::new(false));
    let (video_tx, video) = mpsc::channel(FEED);
    let (audio_tx, audio) = mpsc::channel(FEED);
    let (opened_tx, opened) = oneshot::channel();
    let job = Job {
        spec: spec.clone(),
        output: output.clone(),
        epoch,
        video: None,
        audio: None,
        cancel: Arc::clone(&cancel),
        key: Arc::clone(&key),
        preview: Arc::clone(preview),
        origin: 0.0,
    };
    let thread = std::thread::spawn(move || {
        for old in previous {
            if !old.join(TEARDOWN) {
                tracing::warn!("the previous track's workers are still running after {TEARDOWN:?}; opening anyway");
            }
        }
        job.supervise(video_tx, audio_tx, opened_tx);
    });
    (Producer { cancel, key, thread: Some(thread) }, Feeds { video, audio, opened })
}

/// Where the sound comes from.
#[derive(Clone, Copy, PartialEq, Eq)]
enum Sound {
    None,
    /// The primary input's own audio track.
    Primary,
    /// `audio_url`.
    Separate,
    /// Silence under a still picture.
    Silence,
}

/// The inputs of a track, open, sought and timed.
struct Inputs {
    primary: Option<Input>,
    captions: Option<Captions>,
    reading: Option<Reading>,
    separate: Option<Input>,
    video: bool,
    sound: Sound,
    opened: Opened,
    /// Where the picture's clock (and in-file sound's) counts from, seconds.
    origin: f64,
    /// Where a separate sound file's clock counts from.
    audio_origin: f64,
}

impl Inputs {
    fn open(spec: &TrackSpec, output: &Output, cancel: &Arc<AtomicBool>) -> Result<Self, String> {
        let voice = !output.video;
        // A live or open-ended source plays from where it is, whatever start was asked.
        let begin = if spec.live || spec.image { 0.0 } else { spec.start };
        let separate_wanted = spec.audio && spec.audio_url.is_some() && !spec.image;
        // On a voice connection a separate sound file or a still's silence is all there is:
        // the picture's input is not even opened.
        let primary = if voice && (separate_wanted || spec.image) {
            None
        } else {
            Some(open(&spec.url, &spec.headers, cancel, voice, begin)?)
        };
        let separate = match (&spec.audio_url, separate_wanted) {
            (Some(url), true) => Some(open(url, &spec.audio_headers, cancel, true, begin)?),
            _ => None,
        };
        let sound = if separate.is_some() {
            Sound::Separate
        } else if spec.image && spec.audio {
            Sound::Silence
        } else if spec.audio && !spec.image && primary.as_ref().is_some_and(|p| p.audio.is_some()) {
            Sound::Primary
        } else {
            Sound::None
        };
        let video = output.video;
        if !video && sound == Sound::None {
            return Err("nothing to send: the voice connection takes sound and this track has none".into());
        }
        let timed = primary.as_ref().or(separate.as_ref());
        let duration = if spec.image { None } else { timed.and_then(|i| i.duration).filter(|_| !spec.live) };
        let interleaved = video && sound == Sound::Primary;
        let opened = Opened { duration, seekable: duration.is_some(), interleaved, subtitles_failed: None };
        let (origin, audio_origin) = origins(primary.as_ref(), separate.as_ref());
        let (captions, reading) = (None, None);
        let mut inputs = Self { primary, captions, reading, separate, video, sound, opened, origin, audio_origin };
        if let (Some(subtitles), Some(input), true) = (&spec.subtitles, &mut inputs.primary, video && !spec.image) {
            match captions::open(subtitles, input, origin) {
                Ok((captions, reading)) => (inputs.captions, inputs.reading) = (Some(captions), reading),
                Err(message) => inputs.opened.subtitles_failed = Some(message),
            }
        }
        if spec.start > 0.0 && inputs.opened.seekable {
            if let Some(input) = inputs.primary.as_mut() {
                input.seek(inputs.origin + spec.start).map_err(|e| e.to_string())?;
            }
            if let Some(input) = inputs.separate.as_mut() {
                input.seek(inputs.audio_origin + spec.start).map_err(|e| e.to_string())?;
            }
        }
        Ok(inputs)
    }
}

/// Where the picture's and the sound's clocks count from (`_origins`): one place, so a stream
/// that starts later than the other keeps its distance, unless they are too far apart.
fn origins(primary: Option<&Input>, separate: Option<&Input>) -> (f64, f64) {
    let start = |input: Option<&Input>| input.and_then(|i| i.start).unwrap_or(0.0);
    match (primary, separate) {
        (Some(_), Some(_)) => {
            let (video, audio) = (start(primary), start(separate));
            if (audio - video).abs() > SHARED_CLOCK {
                tracing::warn!(apart = audio - video, "the separate sound is too far from the picture for one clock");
                (video, audio)
            } else {
                let shared = video.min(audio);
                (shared, shared)
            }
        }
        (None, Some(_)) => (start(separate), start(separate)),
        _ => (start(primary), start(primary)),
    }
}

type VideoTx = mpsc::Sender<Media<AccessUnit>>;
type AudioTx = mpsc::Sender<Media<OpusPacket>>;

struct Job {
    spec: TrackSpec,
    output: Output,
    epoch: Epoch,
    video: Option<VideoTx>,
    audio: Option<AudioTx>,
    cancel: Arc<AtomicBool>,
    /// Set when a viewer asked for a key frame; taken by the encoder.
    key: Arc<AtomicBool>,
    preview: Preview,
    /// Where this job's media times count from, seconds.
    origin: f64,
}

impl Job {
    fn stopped(&self) -> bool {
        self.cancel.load(Ordering::Relaxed)
    }

    /// Code the next picture as a key frame if a viewer asked for one.
    fn key_if_asked(&self, encoder: &mut Encoder) {
        if self.key.swap(false, Ordering::Relaxed) {
            encoder.force_key();
        }
    }

    /// Open, report, then run the workers until they all end.
    fn supervise(mut self, video: VideoTx, audio: AudioTx, opened: oneshot::Sender<Result<Opened, String>>) {
        if self.stopped() {
            return;
        }
        let inputs = match Inputs::open(&self.spec, &self.output, &self.cancel) {
            Ok(inputs) => inputs,
            Err(message) => {
                drop(opened.send(Err(message)));
                return;
            }
        };
        if opened.send(Ok(inputs.opened.clone())).is_err() || self.stopped() {
            return;
        }
        let Inputs { primary, captions, reading, separate, video: send_video, sound, origin, audio_origin, .. } =
            inputs;
        // A feed this track does not have is closed now: the player takes that as its end.
        self.video = send_video.then_some(video);
        let separate_job = if let (Some(input), Sound::Separate) = (separate, sound) {
            let job = Job { audio: Some(audio), origin: audio_origin, ..self.clone_base() };
            Some(std::thread::spawn(move || job.separate_audio(input)))
        } else {
            self.audio = matches!(sound, Sound::Primary | Sound::Silence).then_some(audio);
            None
        };
        self.origin = origin;
        if let Some(mut input) = primary {
            let result =
                if self.spec.image { self.still(&mut input, sound) } else { self.media(&mut input, captions, reading) };
            self.end(result);
        } else if sound == Sound::Silence {
            let result = self.silence();
            self.end(result);
        }
        drop((self.video.take(), self.audio.take()));
        if let Some(thread) = separate_job {
            drop(thread.join());
        }
    }

    /// The same job without its feeds.
    fn clone_base(&self) -> Self {
        Self {
            spec: self.spec.clone(),
            output: self.output.clone(),
            epoch: self.epoch,
            video: None,
            audio: None,
            cancel: Arc::clone(&self.cancel),
            key: Arc::clone(&self.key),
            preview: Arc::clone(&self.preview),
            origin: self.origin,
        }
    }

    /// End this job's feeds with `result` (unless it was stopped: nobody listens then).
    fn end(&self, result: Result<(), String>) {
        if self.stopped() {
            return;
        }
        if let Some(tx) = &self.video {
            drop(tx.blocking_send(Media::End(result.clone())));
        }
        if let Some(tx) = &self.audio {
            drop(tx.blocking_send(Media::End(result)));
        }
    }

    fn separate_audio(self, mut input: Input) {
        let result = self.audio_only(&mut input);
        self.end(result);
    }

    fn encoder(&self, time_base: straw_av::Rational) -> Result<Encoder, String> {
        let request = EncoderRequest {
            width: self.output.width,
            height: self.output.height,
            fps: self.output.fps,
            bitrate: self.output.bitrate,
        };
        Ok(Encoder::new(&self.output.encoder, request).map_err(|e| e.to_string())?.with_media_time(time_base))
    }

    fn unit(&self, packet: &Packet, base: straw_av::Rational, origin: f64) -> AccessUnit {
        AccessUnit::from(AccessUnitFields {
            codec: self.output.codec,
            dts: media_time(packet.dts(), base, origin),
            config_generation: 0,
            access: if packet.is_key() { Access::Independent } else { Access::Dependent },
            pts: media_time(packet.pts(), base, origin),
            duration: None,
            epoch: self.epoch,
            payload: Bytes::copy_from_slice(packet.data()),
        })
    }

    fn keep(&self, picture: Option<Frame>) {
        if let (Some(picture), Ok(mut slot)) = (picture, self.preview.lock()) {
            *slot = Some(picture);
        }
    }

    fn send_video(&self, unit: AccessUnit) -> Result<(), String> {
        match &self.video {
            Some(tx) => tx.blocking_send(Media::Item(unit)).map_err(|_| "stopped".to_owned()),
            None => Ok(()),
        }
    }

    fn send_audio(&self, packet: OpusPacket) -> Result<(), String> {
        match &self.audio {
            Some(tx) => tx.blocking_send(Media::Item(packet)).map_err(|_| "stopped".to_owned()),
            None => Ok(()),
        }
    }

    /// A still picture, encoded again and again at the stream's rate, with silence when wanted.
    fn still(&self, input: &mut Input, sound: Sound) -> Result<(), String> {
        let track = input.video_track().map_err(|e| e.to_string())?.clone();
        let picture = first_picture(input, &track, &self.output.decoder)?;
        let tick = straw_av::Rational::new(1, self.output.fps.max(1));
        let mut fit = Fit::new(self.output.width, self.output.height, false, track.time_base);
        let mut fitted = Vec::new();
        fit.fit(picture, &mut fitted).map_err(|e| e.to_string())?;
        fit.flush(&mut fitted).map_err(|e| e.to_string())?;
        let still = fitted.pop().ok_or("the picture did not fit")?;
        self.keep(fit.snapshot(&still));
        let mut encoder = self.encoder(tick)?;
        let mut opus = OpusEncoder::new(OPUS_BITRATE).map_err(|e| e.to_string())?;
        let (mut packets, mut quiet) = (Vec::new(), Vec::new());
        let per_picture = f64::from(OPUS_RATE) / f64::from(self.output.fps.max(1));
        let (mut n, mut samples) = (0_i64, 0.0);
        while !self.stopped() {
            let mut frame = still.reference().map_err(|e| e.to_string())?;
            frame.set_pts(Some(n));
            self.key_if_asked(&mut encoder);
            encoder.send(Some(&mut frame), &mut packets).map_err(|e| e.to_string())?;
            for packet in packets.drain(..) {
                self.send_video(self.unit(&packet, tick, 0.0))?;
            }
            samples += per_picture;
            while sound == Sound::Silence && samples >= f64::from(OPUS_FRAME) {
                samples -= f64::from(OPUS_FRAME);
                opus.push_silence(&mut quiet).map_err(|e| e.to_string())?;
                for packet in quiet.drain(..) {
                    self.send_audio(opus_packet(packet, 0.0, self.epoch))?;
                }
            }
            n += 1;
        }
        Ok(())
    }

    /// Silence alone (a still picture on a voice connection), until stopped.
    fn silence(&self) -> Result<(), String> {
        let mut opus = OpusEncoder::new(OPUS_BITRATE).map_err(|e| e.to_string())?;
        let mut quiet = Vec::new();
        while !self.stopped() {
            opus.push_silence(&mut quiet).map_err(|e| e.to_string())?;
            for packet in quiet.drain(..) {
                self.send_audio(opus_packet(packet, 0.0, self.epoch))?;
            }
        }
        Ok(())
    }

    fn media(&self, input: &mut Input, captions: Option<Captions>, reading: Option<Reading>) -> Result<(), String> {
        let video = if self.video.is_some() { input.video.clone() } else { None };
        let audio = if self.audio.is_some() { input.audio.clone() } else { None };
        let (hand, take) = sync_channel::<Frame>(HANDOFF);
        let encoding = video.as_ref().map(|track| {
            let job = Job { video: self.video.clone(), ..self.clone_base() };
            let track = track.clone();
            std::thread::spawn(move || job.encode(&track, captions, &take))
        });
        let read = self.demux(input, video.as_ref(), audio.as_ref(), reading, &hand);
        drop(hand);
        let encoded =
            encoding.map_or(Ok(()), |thread| thread.join().unwrap_or_else(|_| Err("the encoder panicked".into())));
        // The encoder first: when it fails, reading only knows that it stopped.
        encoded.and(read)
    }

    fn demux(
        &self,
        input: &mut Input,
        video: Option<&Track>,
        audio: Option<&Track>,
        mut reading: Option<Reading>,
        hand: &std::sync::mpsc::SyncSender<Frame>,
    ) -> Result<(), String> {
        let mut decoder = match video {
            Some(track) => Some(
                Decoder::open(&track.parameters, track.time_base, &self.output.decoder).map_err(|e| e.to_string())?,
            ),
            None => None,
        };
        let mut sound = match audio {
            Some(track) => Some(Coded::open(track, self.spec.start, self.epoch, self.origin)?),
            None => None,
        };
        let (start, origin) = (self.spec.start, self.origin);
        let base = video.map(|t| t.time_base);
        let mut pass = |frame: Frame| -> Result<(), AvError> {
            let at = base.and_then(|b| seconds(frame.pts(), b)).map(|t| t - origin);
            if at.is_some_and(|t| t < start - EPSILON) {
                return Ok(());
            }
            hand.send(frame).map_err(|_| AvError::Invalid("the encoder stopped".into()))
        };
        loop {
            if self.stopped() {
                return Err("stopped".into());
            }
            match input.read().map_err(|e| e.to_string())? {
                Some(Demuxed::Video(packet)) => {
                    if let Some(decoder) = decoder.as_mut() {
                        decoder.send(Some(&packet), &mut pass).map_err(|e| e.to_string())?;
                    }
                }
                Some(Demuxed::Audio(packet)) => {
                    if let Some(sound) = sound.as_mut() {
                        sound.packet(Some(&packet), |p| self.send_audio(p))?;
                    }
                }
                Some(Demuxed::Subtitle(packet)) => {
                    if let Some(reading) = reading.as_mut() {
                        reading.packet(packet);
                    }
                }
                None => break,
            }
        }
        if let Some(decoder) = decoder.as_mut() {
            decoder.send(None, &mut pass).map_err(|e| e.to_string())?;
        }
        if let Some(sound) = sound.as_mut() {
            sound.packet(None, |p| self.send_audio(p))?;
        }
        Ok(())
    }

    fn encode(&self, track: &Track, mut captions: Option<Captions>, take: &FrameReceiver<Frame>) -> Result<(), String> {
        let mut encoder = self.encoder(track.time_base)?;
        // Drawing needs the picture in ordinary memory.
        let keep_drm = encoder.setup().accepts_drm && captions.is_none();
        let mut fit = Fit::new(self.output.width, self.output.height, keep_drm, track.time_base);
        let mut cadence = Cadence::new(Rational::new(self.output.fps.max(1) as u32, 1));
        let (mut fitted, mut packets) = (Vec::new(), Vec::new());
        let origin = self.origin;
        let emit = |fitted: &mut Vec<Frame>, encoder: &mut Encoder, packets: &mut Vec<Packet>| -> Result<(), String> {
            for mut frame in fitted.drain(..) {
                self.key_if_asked(encoder);
                encoder.send(Some(&mut frame), packets).map_err(|e| e.to_string())?;
            }
            for packet in packets.drain(..) {
                self.send_video(self.unit(&packet, track.time_base, origin))?;
            }
            Ok(())
        };
        let mut caption = |fitted: &mut [Frame], active: [u32; 4]| {
            let Some(captions) = captions.as_mut() else { return };
            for frame in fitted {
                if let Some(at) = seconds(frame.pts(), track.time_base) {
                    captions.draw(frame, at - origin, active);
                }
            }
        };
        let mut kept = 0_i32;
        while let Ok(frame) = take.recv() {
            if self.stopped() {
                // Nobody takes what is still in hand: no flush either.
                return Err("stopped".into());
            }
            if !cadence.keep(media_time(frame.pts(), track.time_base, origin)) {
                continue;
            }
            fit.fit(frame, &mut fitted).map_err(|e| e.to_string())?;
            caption(&mut fitted, fit.active());
            if let Some(last) = fitted.last()
                && kept % self.output.fps.max(1) == 0
            {
                self.keep(fit.snapshot(last));
            }
            kept = kept.wrapping_add(1);
            emit(&mut fitted, &mut encoder, &mut packets)?;
        }
        if self.stopped() {
            return Err("stopped".into());
        }
        fit.flush(&mut fitted).map_err(|e| e.to_string())?;
        caption(&mut fitted, fit.active());
        emit(&mut fitted, &mut encoder, &mut packets)?;
        encoder.send(None, &mut packets).map_err(|e| e.to_string())?;
        emit(&mut fitted, &mut encoder, &mut packets)
    }

    fn audio_only(&self, input: &mut Input) -> Result<(), String> {
        let track = input.audio.clone().ok_or("the audio source has no audio")?;
        let mut sound = Coded::open(&track, self.spec.start, self.epoch, self.origin)?;
        while !self.stopped() {
            match input.read().map_err(|e| e.to_string())? {
                Some(Demuxed::Audio(packet)) => sound.packet(Some(&packet), |p| self.send_audio(p))?,
                Some(Demuxed::Video(_) | Demuxed::Subtitle(_)) => {}
                None => return sound.packet(None, |p| self.send_audio(p)),
            }
        }
        Ok(())
    }
}

/// Audio decoded and coded as Opus, its times from the track's own, counted from `origin`.
struct Coded {
    decoder: AudioDecoder,
    opus: OpusEncoder,
    base: straw_av::Rational,
    /// When the first packet kept plays, on the media's clock.
    first: Option<f64>,
    start: f64,
    origin: f64,
    epoch: Epoch,
    out: Vec<straw_av::audio::OpusPacket>,
}

impl Coded {
    fn open(track: &Track, start: f64, epoch: Epoch, origin: f64) -> Result<Self, String> {
        Ok(Self {
            decoder: AudioDecoder::open(&track.parameters, track.time_base).map_err(|e| e.to_string())?,
            opus: OpusEncoder::new(OPUS_BITRATE).map_err(|e| e.to_string())?,
            base: track.time_base,
            first: None,
            start,
            origin,
            epoch,
            out: Vec::new(),
        })
    }

    fn packet(
        &mut self,
        packet: Option<&Packet>,
        mut send: impl FnMut(OpusPacket) -> Result<(), String>,
    ) -> Result<(), String> {
        let (base, start, origin) = (self.base, self.start, self.origin);
        let (opus, out, first) = (&mut self.opus, &mut self.out, &mut self.first);
        self.decoder
            .send(packet, &mut |frame| {
                let at = seconds(frame.pts(), base).map(|t| t - origin);
                if start > 0.0 && at.is_some_and(|t| t < start - START_SLACK - EPSILON) {
                    return Ok(());
                }
                // Opus times count samples from the first frame kept.
                first.get_or_insert(at.unwrap_or(start));
                opus.push(&frame, out)
            })
            .map_err(|e| e.to_string())?;
        if packet.is_none() {
            self.opus.finish(&mut self.out).map_err(|e| e.to_string())?;
        }
        let first = self.first.unwrap_or(self.start);
        for packet in self.out.drain(..) {
            send(opus_packet(packet, first, self.epoch))?;
        }
        Ok(())
    }
}

fn opus_packet(packet: straw_av::audio::OpusPacket, first: f64, epoch: Epoch) -> OpusPacket {
    let at = first + packet.pts as f64 / f64::from(OPUS_RATE);
    OpusPacket {
        pts: Some(MediaTime((at * 1e9).round() as i64)),
        duration: Some(MediaTime(20_000_000)),
        epoch,
        payload: Bytes::from(packet.data),
    }
}

fn first_picture(input: &mut Input, track: &Track, decoder: &str) -> Result<Frame, String> {
    let name = if decoder == straw_av::SOFTWARE { decoder } else { straw_av::SOFTWARE };
    let mut decoder = Decoder::open(&track.parameters, track.time_base, name).map_err(|e| e.to_string())?;
    let mut got = None;
    loop {
        let packet = input.next_video().map_err(|e| e.to_string())?;
        decoder
            .send(packet.as_ref(), &mut |frame| {
                got.get_or_insert(frame);
                Ok(())
            })
            .map_err(|e| e.to_string())?;
        if got.is_some() || packet.is_none() {
            return got.ok_or_else(|| "no picture in the image".to_owned());
        }
    }
}
