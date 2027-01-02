//! Reading a track ahead of the clock: demux, decode, fit and encode on worker
//! threads, the results in one bounded queue in the order they are ready.

use std::sync::Arc;
use std::sync::atomic::{AtomicBool, Ordering};
use std::sync::mpsc::{Receiver as FrameReceiver, sync_channel};
use std::thread::JoinHandle;

use bytes::Bytes;
use straw_av::audio::{AudioDecoder, OPUS_BITRATE, OPUS_FRAME, OPUS_RATE, OpusEncoder};
use straw_av::codec::EncoderRequest;
use straw_av::decode::Decoder;
use straw_av::encode::Encoder;
use straw_av::input::{Demuxed, Input, OpenOptions, Track};
use straw_av::{AvError, Frame, Packet};
use straw_media::{Access, AccessUnit, AccessUnitFields, Cadence, Epoch, MediaTime, OpusPacket, Rational};
use tokio::sync::mpsc;

use crate::fit::Fit;
use crate::spec::{Output, TrackSpec};

/// Pictures between the decoding and the encoding thread.
const HANDOFF: usize = 4;

/// The latest picture sent, kept about once a second for previews.
pub type Preview = Arc<std::sync::Mutex<Option<Frame>>>;

/// What the workers hand the clock.
#[derive(Debug)]
pub enum Media {
    /// An encoded picture.
    Video(AccessUnit),
    /// A 20 ms Opus packet.
    Audio(OpusPacket),
    /// The track ended: cleanly, or with the reason it could not go on.
    End(Result<(), String>),
}

/// What is known about a track once it is open.
#[derive(Clone, Debug, Default)]
pub struct Opened {
    /// Its duration in seconds, when the container says.
    pub duration: Option<f64>,
    /// Whether it can be sought.
    pub seekable: bool,
}

/// A track being read; dropping it (or [`Producer::stop`]) ends the workers.
pub struct Producer {
    cancel: Arc<AtomicBool>,
    threads: Vec<JoinHandle<()>>,
}

impl Producer {
    /// Stop the workers and wait for them off the caller's thread.
    pub fn stop(mut self) {
        self.cancel.store(true, Ordering::Relaxed);
        let threads = std::mem::take(&mut self.threads);
        std::thread::spawn(move || threads.into_iter().for_each(|t| drop(t.join())));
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

fn media_time(pts: Option<i64>, base: straw_av::Rational) -> Option<MediaTime> {
    let base = Rational::new(u32::try_from(base.num).ok()?, u32::try_from(base.den).ok()?);
    pts.and_then(|pts| MediaTime::from_ticks(pts, base))
}

fn open(url: &str, headers: &[(String, String)], cancel: &Arc<AtomicBool>, audio_only: bool) -> Result<Input, String> {
    let options = OpenOptions {
        headers: headers.to_vec(),
        cancel: Some(Arc::clone(cancel)),
        audio_only,
        ..OpenOptions::default()
    };
    Input::open_with(url, &options).map_err(|e| e.to_string())
}

/// Start reading `spec` for `output`; media goes to `tx` stamped with `epoch`.
pub fn start(
    spec: &TrackSpec,
    output: &Output,
    epoch: Epoch,
    tx: mpsc::Sender<Media>,
    preview: &Preview,
) -> Result<(Producer, Opened), String> {
    let cancel = Arc::new(AtomicBool::new(false));
    let mut input = open(&spec.url, &spec.headers, &cancel, !output.video)?;
    let opened =
        Opened { duration: input.duration.filter(|_| !spec.live), seekable: !spec.live && input.duration.is_some() };
    if spec.start > 0.0 && opened.seekable {
        input.seek(spec.start).map_err(|e| e.to_string())?;
    }
    let mut threads = Vec::new();
    let separate = match (&spec.audio_url, spec.audio) {
        (Some(url), true) => {
            let mut audio = open(url, &spec.audio_headers, &cancel, true)?;
            if spec.start > 0.0 {
                audio.seek(spec.start).map_err(|e| e.to_string())?;
            }
            let (tx, start, cancel) = (tx.clone(), spec.start, Arc::clone(&cancel));
            threads.push(std::thread::spawn(move || {
                if let Err(error) = audio_only(&mut audio, start, epoch, &tx, &cancel) {
                    drop(tx.blocking_send(Media::End(Err(error))));
                }
            }));
            true
        }
        _ => false,
    };
    let job = Job {
        spec: spec.clone(),
        output: output.clone(),
        epoch,
        tx,
        cancel: Arc::clone(&cancel),
        separate,
        preview: Arc::clone(preview),
    };
    threads.push(std::thread::spawn(move || job.run(input)));
    Ok((Producer { cancel, threads }, opened))
}

struct Job {
    spec: TrackSpec,
    output: Output,
    epoch: Epoch,
    tx: mpsc::Sender<Media>,
    cancel: Arc<AtomicBool>,
    separate: bool,
    preview: Preview,
}

impl Job {
    fn run(self, mut input: Input) {
        let result = if self.spec.image { self.still(&mut input) } else { self.media(&mut input) };
        if !self.cancel.load(Ordering::Relaxed) {
            drop(self.tx.blocking_send(Media::End(result)));
        }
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

    fn unit(&self, packet: &Packet, base: straw_av::Rational) -> AccessUnit {
        AccessUnit::from(AccessUnitFields {
            codec: self.output.codec,
            dts: media_time(packet.dts(), base),
            config_generation: 0,
            access: if packet.is_key() { Access::Independent } else { Access::Dependent },
            pts: media_time(packet.pts(), base),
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

    fn send(&self, media: Media) -> Result<(), String> {
        self.tx.blocking_send(media).map_err(|_| "stopped".to_owned())
    }

    /// A still picture, encoded again and again at the stream's rate, with silence.
    fn still(&self, input: &mut Input) -> Result<(), String> {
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
        let (mut packets, mut sound) = (Vec::new(), Vec::new());
        let per_picture = f64::from(OPUS_RATE) / f64::from(self.output.fps.max(1));
        let (mut n, mut samples) = (0_i64, 0.0);
        while !self.cancel.load(Ordering::Relaxed) {
            let mut frame = still.reference().map_err(|e| e.to_string())?;
            frame.set_pts(Some(n));
            encoder.send(Some(&mut frame), &mut packets).map_err(|e| e.to_string())?;
            for packet in packets.drain(..) {
                self.send(Media::Video(self.unit(&packet, tick)))?;
            }
            samples += per_picture;
            while self.spec.audio && samples >= f64::from(OPUS_FRAME) {
                samples -= f64::from(OPUS_FRAME);
                opus.push_silence(&mut sound).map_err(|e| e.to_string())?;
                for packet in sound.drain(..) {
                    self.send(Media::Audio(opus_packet(packet, 0.0, self.epoch)))?;
                }
            }
            n += 1;
        }
        Ok(())
    }

    fn media(&self, input: &mut Input) -> Result<(), String> {
        let video = if self.output.video { input.video.clone() } else { None };
        let audio = if self.spec.audio && !self.separate { input.audio.clone() } else { None };
        let (hand, take) = sync_channel::<Frame>(HANDOFF);
        let encoding = video.as_ref().map(|track| {
            let job = Job {
                spec: self.spec.clone(),
                output: self.output.clone(),
                epoch: self.epoch,
                tx: self.tx.clone(),
                cancel: Arc::clone(&self.cancel),
                separate: self.separate,
                preview: Arc::clone(&self.preview),
            };
            let track = track.clone();
            std::thread::spawn(move || job.encode(&track, &take))
        });
        let read = self.demux(input, video.as_ref(), audio.as_ref(), &hand);
        drop(hand);
        let encoded =
            encoding.map_or(Ok(()), |thread| thread.join().unwrap_or_else(|_| Err("the encoder panicked".into())));
        read.and(encoded)
    }

    fn demux(
        &self,
        input: &mut Input,
        video: Option<&Track>,
        audio: Option<&Track>,
        hand: &std::sync::mpsc::SyncSender<Frame>,
    ) -> Result<(), String> {
        let mut decoder = match video {
            Some(track) => Some(
                Decoder::open(&track.parameters, track.time_base, &self.output.decoder).map_err(|e| e.to_string())?,
            ),
            None => None,
        };
        let mut sound = match audio {
            Some(track) => Some(Sound::open(track, self.spec.start, self.epoch)?),
            None => None,
        };
        let start = self.spec.start;
        let base = video.map(|t| t.time_base);
        let mut pass = |frame: Frame| -> Result<(), AvError> {
            if base.and_then(|b| seconds(frame.pts(), b)).is_some_and(|t| t < start - 0.001) {
                return Ok(());
            }
            hand.send(frame).map_err(|_| AvError::Invalid("the encoder stopped".into()))
        };
        loop {
            if self.cancel.load(Ordering::Relaxed) {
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
                        sound.packet(Some(&packet), &self.tx)?;
                    }
                }
                None => break,
            }
        }
        if let Some(decoder) = decoder.as_mut() {
            decoder.send(None, &mut pass).map_err(|e| e.to_string())?;
        }
        if let Some(sound) = sound.as_mut() {
            sound.packet(None, &self.tx)?;
        }
        Ok(())
    }

    fn encode(&self, track: &Track, take: &FrameReceiver<Frame>) -> Result<(), String> {
        let mut encoder = self.encoder(track.time_base)?;
        let keep_drm = encoder.setup().accepts_drm;
        let mut fit = Fit::new(self.output.width, self.output.height, keep_drm, track.time_base);
        let mut cadence = Cadence::new(Rational::new(self.output.fps.max(1) as u32, 1));
        let (mut fitted, mut packets) = (Vec::new(), Vec::new());
        let emit = |fitted: &mut Vec<Frame>, encoder: &mut Encoder, packets: &mut Vec<Packet>| -> Result<(), String> {
            for mut frame in fitted.drain(..) {
                encoder.send(Some(&mut frame), packets).map_err(|e| e.to_string())?;
            }
            for packet in packets.drain(..) {
                self.send(Media::Video(self.unit(&packet, track.time_base)))?;
            }
            Ok(())
        };
        let mut kept = 0_i32;
        while let Ok(frame) = take.recv() {
            if !cadence.keep(media_time(frame.pts(), track.time_base)) {
                continue;
            }
            fit.fit(frame, &mut fitted).map_err(|e| e.to_string())?;
            if let Some(last) = fitted.last()
                && kept % self.output.fps.max(1) == 0
            {
                self.keep(fit.snapshot(last));
            }
            kept = kept.wrapping_add(1);
            emit(&mut fitted, &mut encoder, &mut packets)?;
        }
        fit.flush(&mut fitted).map_err(|e| e.to_string())?;
        emit(&mut fitted, &mut encoder, &mut packets)?;
        encoder.send(None, &mut packets).map_err(|e| e.to_string())?;
        emit(&mut fitted, &mut encoder, &mut packets)
    }
}

/// Audio decoded and coded as Opus, its times from the track's own.
struct Sound {
    decoder: AudioDecoder,
    opus: OpusEncoder,
    base: straw_av::Rational,
    origin: Option<f64>,
    start: f64,
    epoch: Epoch,
    out: Vec<straw_av::audio::OpusPacket>,
}

impl Sound {
    fn open(track: &Track, start: f64, epoch: Epoch) -> Result<Self, String> {
        Ok(Self {
            decoder: AudioDecoder::open(&track.parameters, track.time_base).map_err(|e| e.to_string())?,
            opus: OpusEncoder::new(OPUS_BITRATE).map_err(|e| e.to_string())?,
            base: track.time_base,
            origin: None,
            start,
            epoch,
            out: Vec::new(),
        })
    }

    fn packet(&mut self, packet: Option<&Packet>, tx: &mpsc::Sender<Media>) -> Result<(), String> {
        let (base, start) = (self.base, self.start);
        let (opus, out, origin) = (&mut self.opus, &mut self.out, &mut self.origin);
        self.decoder
            .send(packet, &mut |frame| {
                let at = seconds(frame.pts(), base);
                if at.is_some_and(|t| t < start - 0.02) {
                    return Ok(());
                }
                // Opus times count samples from the first frame kept.
                origin.get_or_insert(at.unwrap_or(start));
                opus.push(&frame, out)
            })
            .map_err(|e| e.to_string())?;
        if packet.is_none() {
            self.opus.finish(&mut self.out).map_err(|e| e.to_string())?;
        }
        let origin = self.origin.unwrap_or(self.start);
        for packet in self.out.drain(..) {
            tx.blocking_send(Media::Audio(opus_packet(packet, origin, self.epoch)))
                .map_err(|_| "stopped".to_owned())?;
        }
        Ok(())
    }
}

fn opus_packet(packet: straw_av::audio::OpusPacket, origin: f64, epoch: Epoch) -> OpusPacket {
    let at = origin + packet.pts as f64 / f64::from(OPUS_RATE);
    OpusPacket {
        pts: Some(MediaTime((at * 1e9).round() as i64)),
        duration: Some(MediaTime(20_000_000)),
        epoch,
        payload: Bytes::from(packet.data),
    }
}

fn audio_only(
    input: &mut Input,
    start: f64,
    epoch: Epoch,
    tx: &mpsc::Sender<Media>,
    cancel: &AtomicBool,
) -> Result<(), String> {
    let track = input.audio.clone().ok_or("the audio source has no audio")?;
    let mut sound = Sound::open(&track, start, epoch)?;
    while !cancel.load(Ordering::Relaxed) {
        match input.read().map_err(|e| e.to_string())? {
            Some(Demuxed::Audio(packet)) => sound.packet(Some(&packet), tx)?,
            Some(Demuxed::Video(_)) => {}
            None => return sound.packet(None, tx),
        }
    }
    Ok(())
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
