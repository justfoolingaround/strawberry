//! Experiments that take a route apart to find where its time goes.
//!
//! Each run decodes a real clip in software and stops at one point along the way
//! to the encoder, timing every stage and every thread, so two runs that differ
//! in one step show what that step costs. One run per process: the caller
//! starts a fresh child for each, under a timeout.

use std::sync::Arc;
use std::sync::mpsc::{Receiver, SyncSender, sync_channel};
use std::thread::JoinHandle;
use std::time::{Duration, Instant};

use serde::{Deserialize, Serialize};
use straw_av::codec::EncoderRequest;
use straw_av::decode::{Decoder, Threads, Tuning};
use straw_av::encode::Encoder;
use straw_av::fit::{Fitter, ScaleMode};
use straw_av::input::Input;
use straw_av::{
    AvError, DmaPool, Frame, Packet, PixelFormat, SOFTWARE, cpu_seconds, dma_upload, dma_view, switches_and_peak,
    thread_cpu_seconds,
};

use crate::constants::default_bitrate;

/// Where a run stops.
#[derive(Clone, Copy, Debug, PartialEq, Eq, Serialize, Deserialize)]
#[serde(rename_all = "kebab-case")]
pub enum Sink {
    /// Each decoded picture is let go at once.
    Release,
    /// Pictures cross to a second thread, which lets them go.
    Handoff,
    /// Each picture is copied into a new buffer, then let go.
    Copy,
    /// Decode, fit and encode, the encoder on its own thread (today's route).
    Encode,
    /// Decode, fit and encode, all on one thread.
    EncodeFused,
    /// No decoding: already-decoded pictures, all different, go to the encoder.
    Pictures,
    /// Each picture is copied into a DMA buffer, then let go.
    DmaCopy,
    /// The decoder decodes into DMA buffers; each is let go.
    DmaDecode,
    /// Each picture is copied into a DMA buffer and encoded from there.
    DmaCopyEncode,
    /// The decoder decodes into DMA buffers, encoded from there without a copy.
    DmaEncode,
    /// No decoding: pictures already in DMA buffers go to the encoder.
    DmaPictures,
}

impl Sink {
    fn decodes_into_pool(self) -> bool {
        matches!(self, Self::DmaDecode | Self::DmaEncode)
    }

    fn uses_pool(self) -> bool {
        matches!(self, Self::DmaCopy | Self::DmaDecode | Self::DmaCopyEncode | Self::DmaEncode | Self::DmaPictures)
    }

    fn preloads(self) -> bool {
        matches!(self, Self::Pictures | Self::DmaPictures)
    }

    fn encodes_on_second_thread(self) -> bool {
        matches!(self, Self::Encode | Self::Pictures | Self::DmaCopyEncode | Self::DmaEncode | Self::DmaPictures)
    }
}

/// One experiment.
#[derive(Clone, Debug, Serialize, Deserialize)]
pub struct Bench {
    /// The clip to decode (also the source of `Pictures`).
    pub clip: String,
    /// Where the run stops.
    pub sink: Sink,
    /// The software decoder's threading.
    #[serde(skip)]
    pub threads: Threads,
    /// Threads asked for, 0 for FFmpeg's choice (reported).
    pub thread_count: u32,
    /// `any`, `frame` or `slice` (reported).
    pub thread_kind: String,
    /// The encoder, for the encoding sinks.
    pub encoder: String,
    /// Pictures to put through (the clip is read once; fewer if it is shorter).
    pub pictures: u32,
    /// For the sinks that decode up front: how many different pictures to hold,
    /// sent in turn until `pictures` have gone (0: all of them different).
    pub distinct: u32,
    /// Hand pictures on at the clip's rate, as playback does, instead of flat out.
    pub paced: bool,
    /// Pictures in flight between threads.
    pub depth: usize,
    /// Further software decoder options, as `name=value`.
    pub decoder_options: Vec<String>,
    /// The DMA heap, for the DMA sinks.
    pub heap: String,
    /// DMA buffers lent at most.
    pub pool_cap: usize,
    /// Write the encoded stream here (raw, as it came out), to check it.
    pub out: Option<String>,
}

/// Seconds of wall time spent in each stage, per picture, in milliseconds.
#[derive(Clone, Debug, Default, Serialize)]
pub struct Stages {
    /// Inside the decoder (its own threads' work not counted here).
    pub decode_ms: f64,
    /// Fitting to the encoder's size and format.
    pub fit_ms: f64,
    /// Waiting to hand a picture to the next thread.
    pub handoff_ms: f64,
    /// Copying a picture.
    pub copy_ms: f64,
    /// Inside the encoder.
    pub encode_ms: f64,
    /// Waiting for the pace.
    pub pace_ms: f64,
}

/// What a run measured.
#[derive(Clone, Debug, Serialize)]
pub struct Measured {
    /// The experiment.
    pub bench: Bench,
    /// Pictures that reached the stopping point.
    pub pictures: u64,
    /// Encoded packets, for the encoding sinks.
    pub packets: u64,
    /// Wall seconds.
    pub wall: f64,
    /// Pictures per second.
    pub fps: f64,
    /// Against the clip's own rate.
    pub realtime: f64,
    /// Cores the whole process used.
    pub cores: f64,
    /// Cores used by the reading and decoding thread.
    pub main_cores: f64,
    /// Cores used by the second thread (handoff or encoder), if any.
    pub second_cores: f64,
    /// Cores used by everything else: FFmpeg's decoder threads, mostly.
    pub other_cores: f64,
    /// CPU milliseconds per picture, all threads.
    pub cpu_ms_per_picture: f64,
    /// Wall time per stage.
    pub stages: Stages,
    /// Voluntary context switches per picture.
    pub voluntary_switches: f64,
    /// Involuntary context switches per picture.
    pub involuntary_switches: f64,
    /// Peak resident memory, MiB.
    pub peak_rss_mib: f64,
    /// DMA buffers allocated, and the most lent at once.
    pub dma_made: usize,
    /// The most DMA buffers lent out at once.
    pub dma_peak: usize,
    /// DMA bytes allocated at the end, MiB.
    pub dma_mib: f64,
}

/// Wall seconds spent in `work`, added to `total`.
fn clocked<T>(total: &mut f64, work: impl FnOnce() -> T) -> T {
    let started = Instant::now();
    let out = work();
    *total += started.elapsed().as_secs_f64();
    out
}

/// A copy of `frame` in a freshly allocated buffer.
fn copied(frame: &Frame) -> Result<Frame, AvError> {
    frame.copied()
}

/// What the second thread reports: packets made, encoder wall seconds, its CPU.
type Second = (u64, f64, f64);

/// The second thread: it encodes what it is handed, or only lets it go.
fn second_thread(
    take: Receiver<Frame>,
    encoder: Option<Encoder>,
    mut out: Option<std::fs::File>,
) -> JoinHandle<Result<Second, AvError>> {
    std::thread::spawn(move || {
        let cpu = thread_cpu_seconds();
        let (mut made, mut busy, mut packets, mut encoder) = (0_u64, 0.0, Vec::new(), encoder);
        let mut keep = |packets: &mut Vec<Packet>| -> Result<u64, AvError> {
            let count = packets.len() as u64;
            for packet in packets.drain(..) {
                if let Some(file) = out.as_mut() {
                    std::io::Write::write_all(file, packet.data())
                        .map_err(|error| AvError::Invalid(format!("write the encoded stream: {error}")))?;
                }
            }
            Ok(count)
        };
        while let Ok(mut frame) = take.recv() {
            if let Some(encoder) = encoder.as_mut() {
                clocked(&mut busy, || encoder.send(Some(&mut frame), &mut packets))?;
                made += keep(&mut packets)?;
            }
        }
        if let Some(encoder) = encoder.as_mut() {
            clocked(&mut busy, || encoder.send(None, &mut packets))?;
            made += keep(&mut packets)?;
        }
        Ok((made, busy, thread_cpu_seconds() - cpu))
    })
}

/// Decode up to `wanted` pictures before the clock starts, all different, as a
/// real source's are, so the encoder cannot lean on its cache.
fn preload(input: &mut Input, decoder: &mut Decoder, wanted: u64) -> Result<Vec<Frame>, AvError> {
    let mut held = Vec::new();
    while (held.len() as u64) < wanted {
        let Some(packet) = input.next_video()? else { break };
        decoder.send(Some(&packet), &mut |frame| {
            held.push(frame);
            Ok(())
        })?;
    }
    Ok(held)
}

/// The reading thread's side of a run: where each decoded picture goes.
struct Feed {
    sink: Sink,
    pool: Option<Arc<DmaPool>>,
    hand: SyncSender<Frame>,
    fused: Option<Encoder>,
    fitter: Fitter,
    fitted: Vec<Frame>,
    packets: Vec<Packet>,
    stages: Stages,
    done: u64,
    made: u64,
    wanted: u64,
    started: Instant,
    rate: f64,
    paced: bool,
}

impl Feed {
    fn pace(&mut self) {
        if self.paced {
            let due = self.started + Duration::from_secs_f64(self.done as f64 / self.rate);
            let now = Instant::now();
            if due > now {
                clocked(&mut self.stages.pace_ms, || std::thread::sleep(due - now));
            }
        }
    }

    fn hand_on(&mut self, frame: Frame) -> Result<(), AvError> {
        clocked(&mut self.stages.handoff_ms, || self.hand.send(frame))
            .map_err(|_| AvError::Invalid("the second thread stopped".into()))
    }

    fn pool(&self) -> Result<&Arc<DmaPool>, AvError> {
        self.pool.as_ref().ok_or_else(|| AvError::Invalid("no DMA pool".into()))
    }

    /// A copy of `frame` in a DMA buffer, as DRM PRIME.
    fn upload(&mut self, frame: &Frame) -> Result<Frame, AvError> {
        let pool = Arc::clone(self.pool()?);
        clocked(&mut self.stages.copy_ms, || dma_upload(&pool, frame))
    }

    /// The DRM PRIME view of a picture the decoder put in a DMA buffer.
    fn view(&mut self, frame: &Frame) -> Result<Frame, AvError> {
        let pool = Arc::clone(self.pool()?);
        clocked(&mut self.stages.copy_ms, || dma_view(&pool, frame))
            .ok_or_else(|| AvError::Invalid("the decoder's picture is not in the DMA pool".into()))
    }

    fn take(&mut self, frame: Frame) -> Result<(), AvError> {
        if self.done >= self.wanted {
            return Ok(());
        }
        self.pace();
        match self.sink {
            Sink::Release => drop(frame),
            Sink::Copy => drop(clocked(&mut self.stages.copy_ms, || copied(&frame))?),
            Sink::Handoff | Sink::Pictures | Sink::DmaPictures => self.hand_on(frame)?,
            Sink::DmaCopy => drop(self.upload(&frame)?),
            Sink::DmaCopyEncode => {
                let picture = self.upload(&frame)?;
                self.hand_on(picture)?;
            }
            Sink::DmaDecode => drop(self.view(&frame)?),
            Sink::DmaEncode => {
                let picture = self.view(&frame)?;
                drop(frame);
                self.hand_on(picture)?;
            }
            Sink::Encode | Sink::EncodeFused => {
                clocked(&mut self.stages.fit_ms, || self.fitter.fit(frame, &mut self.fitted))?;
                for mut picture in std::mem::take(&mut self.fitted) {
                    match self.fused.as_mut() {
                        Some(encoder) => {
                            clocked(&mut self.stages.encode_ms, || {
                                encoder.send(Some(&mut picture), &mut self.packets)
                            })?;
                            self.made += self.packets.drain(..).count() as u64;
                        }
                        None => self.hand_on(picture)?,
                    }
                }
            }
        }
        self.done += 1;
        Ok(())
    }

    fn finish(&mut self) -> Result<(), AvError> {
        if let Some(encoder) = self.fused.as_mut() {
            clocked(&mut self.stages.encode_ms, || encoder.send(None, &mut self.packets))?;
            self.made += self.packets.drain(..).count() as u64;
        }
        Ok(())
    }
}

/// Decode `input` into `feed` until it has what it wants; returns the wall
/// seconds spent inside the decoder itself (the feed's own time taken out).
fn decode_into(input: &mut Input, decoder: &mut Decoder, feed: &mut Feed) -> Result<f64, AvError> {
    let (mut in_decoder, mut in_feed) = (0.0, 0.0);
    while feed.done < feed.wanted {
        let packet = input.next_video()?;
        clocked(&mut in_decoder, || {
            decoder.send(packet.as_ref(), &mut |frame| clocked(&mut in_feed, || feed.take(frame)))
        })?;
        if packet.is_none() {
            break;
        }
    }
    Ok(in_decoder - in_feed)
}

/// The DMA pool the run needs, if any, and its decoder (decoding into the pool
/// for the sinks that want that).
fn open_decoder(bench: &Bench, input: &Input) -> Result<(Option<Arc<DmaPool>>, Decoder), AvError> {
    let pool = if bench.sink.uses_pool() {
        Some(
            DmaPool::open(&bench.heap, bench.pool_cap)
                .map_err(|error| AvError::Unavailable(format!("{}: {error}", bench.heap)))?,
        )
    } else {
        None
    };
    let options = bench
        .decoder_options
        .iter()
        .map(|option| {
            let (key, value) = option.split_once('=').unwrap_or((option.as_str(), "1"));
            (key.to_owned(), value.to_owned())
        })
        .collect();
    let into = pool.as_ref().filter(|_| bench.sink.decodes_into_pool()).cloned();
    let tuning = Tuning { threads: bench.threads, options, pool: into };
    let track = input.video_track()?;
    let decoder = Decoder::open_tuned(&track.parameters, track.time_base, SOFTWARE, tuning)?;
    Ok((pool, decoder))
}

/// The second thread the sink wants: an encoder, or one that only lets go.
fn start_second(
    bench: &Bench,
    take: Receiver<Frame>,
    request: EncoderRequest,
) -> Result<Option<JoinHandle<Result<Second, AvError>>>, AvError> {
    let out = bench
        .out
        .as_ref()
        .map(std::fs::File::create)
        .transpose()
        .map_err(|error| AvError::Invalid(format!("create the output: {error}")))?;
    Ok(if bench.sink.encodes_on_second_thread() {
        Some(second_thread(take, Some(Encoder::new(&bench.encoder, request)?), out))
    } else if bench.sink == Sink::Handoff {
        Some(second_thread(take, None, None))
    } else {
        None
    })
}

/// Run `bench`.
pub fn run(bench: &Bench) -> Result<Measured, AvError> {
    let mut input = Input::open(&bench.clip)?;
    let track = input.video_track()?.clone();
    let rate = if track.rate.den > 0 { track.rate.as_f64() } else { 60.0 };
    let (width, height) = (track.parameters.width(), track.parameters.height());
    let (pool, mut decoder) = open_decoder(bench, &input)?;
    let request = EncoderRequest { width, height, fps: rate.round() as i32, bitrate: default_bitrate(height) };
    let wanted = u64::from(bench.pictures);
    let held = if bench.distinct > 0 { wanted.min(u64::from(bench.distinct)) } else { wanted };
    let mut preloaded = if bench.sink.preloads() { preload(&mut input, &mut decoder, held)? } else { Vec::new() };
    if let (Sink::DmaPictures, Some(pool)) = (bench.sink, &pool) {
        preloaded = preloaded.iter().map(|frame| dma_upload(pool, frame)).collect::<Result<_, _>>()?;
    }
    // The encoder's own picture format, as the survey's pipeline fits to.
    let format = straw_av::codec::setup(&bench.encoder, &request).map_or(PixelFormat::YUV420P, |setup| setup.pix_fmt);
    let (hand, take) = sync_channel::<Frame>(bench.depth.max(1));
    let second = start_second(bench, take, request)?;
    let fused = if bench.sink == Sink::EncodeFused { Some(Encoder::new(&bench.encoder, request)?) } else { None };

    let (before_voluntary, before_involuntary, _) = switches_and_peak();
    let (started, cpu, main_cpu) = (Instant::now(), cpu_seconds(), thread_cpu_seconds());
    let mut feed = Feed {
        sink: bench.sink,
        pool: pool.clone(),
        hand,
        fused,
        fitter: Fitter::new(width, height, format, false, ScaleMode::default()),
        fitted: Vec::new(),
        packets: Vec::new(),
        stages: Stages::default(),
        done: 0,
        made: 0,
        wanted,
        started,
        rate,
        paced: bench.paced,
    };
    let outcome = if bench.sink.preloads() {
        // Each turn sends a new reference to a held picture (a new DMA view of
        // one in the pool: the pool's buffers, not a decoder's, may be shared).
        let share = |frame: &Frame| match &pool {
            Some(pool) if bench.sink == Sink::DmaPictures => {
                dma_view(pool, frame).ok_or_else(|| AvError::Invalid("a held picture left the pool".into()))
            }
            _ => frame.reference(),
        };
        let turns = (0..wanted).map(|index| share(&preloaded[index as usize % preloaded.len().max(1)]));
        turns
            .take(if preloaded.is_empty() { 0 } else { wanted as usize })
            .try_for_each(|frame| feed.take(frame?))
            .map(|()| 0.0)
    } else {
        decode_into(&mut input, &mut decoder, &mut feed)
    }
    .and_then(|decoding| feed.finish().map(|()| decoding));
    let main_cpu = thread_cpu_seconds() - main_cpu;
    let Feed { hand, mut stages, done, made, .. } = feed;
    drop(hand);
    let (second_made, encoding, second_cpu) = match second {
        Some(thread) => thread.join().map_err(|_| AvError::Invalid("the second thread panicked".into()))??,
        None => (0, 0.0, 0.0),
    };
    let decoding = outcome?;
    drop(decoder);
    let dma = pool.as_ref().map(|pool| pool.stats()).unwrap_or_default();
    let wall = started.elapsed().as_secs_f64();
    let all_cpu = cpu_seconds() - cpu;
    let (voluntary, involuntary, peak) = switches_and_peak();
    let per = |seconds: f64| if done > 0 { seconds * 1000.0 / done as f64 } else { 0.0 };
    let each = |count: i64| if done > 0 { count as f64 / done as f64 } else { 0.0 };
    let cores = |seconds: f64| if wall > 0.0 { seconds / wall } else { 0.0 };
    stages.decode_ms = per(decoding);
    stages.fit_ms = per(stages.fit_ms);
    stages.handoff_ms = per(stages.handoff_ms);
    stages.copy_ms = per(stages.copy_ms);
    stages.encode_ms = per(stages.encode_ms + encoding);
    stages.pace_ms = per(stages.pace_ms);
    Ok(Measured {
        bench: bench.clone(),
        pictures: done,
        packets: made + second_made,
        wall,
        fps: if wall > 0.0 { done as f64 / wall } else { 0.0 },
        realtime: if wall > 0.0 { done as f64 / rate / wall } else { 0.0 },
        cores: cores(all_cpu),
        main_cores: cores(main_cpu),
        second_cores: cores(second_cpu),
        other_cores: cores(all_cpu - main_cpu - second_cpu),
        cpu_ms_per_picture: per(all_cpu),
        stages,
        voluntary_switches: each(voluntary - before_voluntary),
        involuntary_switches: each(involuntary - before_involuntary),
        peak_rss_mib: peak as f64 / 1024.0,
        dma_made: dma.made,
        dma_peak: dma.peak_live,
        dma_mib: dma.bytes as f64 / 1_048_576.0,
    })
}
