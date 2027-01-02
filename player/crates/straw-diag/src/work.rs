//! One probe, run in a child process so a hung or crashing driver cannot take the
//! caller with it. [`run`] prints nothing; the binary prints its JSON answer.

use std::path::Path;
use std::sync::mpsc::sync_channel;
use std::time::{Duration, Instant};

use straw_av::codec::{Codec, EncoderRequest, HARDWARE_DECODERS, HARDWARE_ENCODERS};
use straw_av::decode::Decoder;
use straw_av::encode::{Encoder, is_key};
use straw_av::fit::Fitter;
use straw_av::input::Input;
use straw_av::rsmpeg::avcodec::{AVCodec, AVPacket};
use straw_av::rsmpeg::avutil::AVFrame;
use straw_av::{AvError, SOFTWARE, cpu_seconds, fixture};

use crate::constants::{DISTINCT_PICTURES, PIPELINE_SLACK_PICTURES, PROBE_SECONDS, RUN_CAP, default_bitrate};
use crate::models::{ProbeJob, ProbeKind, ProbeResult, ProbeStatus};
use crate::survey::{Candidates, Host};

/// The reason code a child uses to hand its raw error to the supervisor, which
/// classifies it together with FFmpeg's own complaints on stderr.
pub const RAW: &str = "raw";

/// Pictures in flight between the decoding and the encoding thread.
const HANDOFF: usize = 4;

/// What work returned, its wall seconds, and the cores it used.
struct Measured<T> {
    out: T,
    wall: f64,
    cores: f64,
}

fn timed<T>(work: impl FnOnce() -> T) -> Measured<T> {
    let (started, cpu) = (Instant::now(), cpu_seconds());
    let out = work();
    let wall = started.elapsed().as_secs_f64();
    let cores = if wall > 0.0 { (cpu_seconds() - cpu) / wall } else { 0.0 };
    Measured { out, wall, cores }
}

fn request(job: &ProbeJob) -> EncoderRequest {
    let bitrate = if job.bitrate > 0 { job.bitrate } else { default_bitrate(job.height) };
    EncoderRequest { width: job.width, height: job.height, fps: job.fps, bitrate }
}

/// The first byte of each NAL unit in an Annex B access unit.
fn nal_heads(data: &[u8]) -> Vec<u8> {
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

/// NAL unit types in an Annex B H.264 access unit.
#[cfg(test)]
fn nal_types(data: &[u8]) -> Vec<u8> {
    nal_heads(data).into_iter().map(|h| h & 0x1f).collect()
}

/// A key frame a viewer can start from: for H.264 and H.265 its parameter sets
/// and a random-access slice travel with it; the others need only the flag.
fn starts_a_stream(codec: Codec, packet: &AVPacket) -> bool {
    let heads = nal_heads(packet_bytes(packet));
    match codec {
        Codec::H264 => {
            let types: Vec<u8> = heads.iter().map(|h| h & 0x1f).collect();
            [5, 7, 8].iter().all(|t| types.contains(t))
        }
        Codec::H265 => {
            let types: Vec<u8> = heads.iter().map(|h| (h >> 1) & 0x3f).collect();
            [32, 33, 34].iter().all(|t| types.contains(t)) && types.iter().any(|t| (16..=21).contains(t))
        }
        Codec::Vp8 | Codec::Vp9 | Codec::Av1 => true,
    }
}

/// How long a timed run may go on: one this slow is far below real time, and
/// stopping it keeps slow software codecs from holding the survey up.
fn cap() -> Duration {
    Duration::from_secs_f64(f64::from(PROBE_SECONDS) * RUN_CAP)
}

fn packet_bytes(packet: &AVPacket) -> &[u8] {
    straw_av::packet_data(packet)
}

/// Encode synthetic pictures; every one must come out, the first a key frame.
fn encode(job: &ProbeJob) -> Result<ProbeResult, AvError> {
    let codec =
        Codec::of_encoder(&job.encoder).ok_or_else(|| AvError::Unavailable(format!("encoder {}", job.encoder)))?;
    let mut encoder = Encoder::new(&job.encoder, request(job))?;
    let seconds = f64::from(PROBE_SECONDS).min(DISTINCT_PICTURES as f64 / f64::from(job.fps));
    let setup = encoder.setup().clone();
    let mut fitter = Fitter::new(job.width, job.height, setup.pix_fmt, false, job.scale);
    let mut distinct: Vec<AVFrame> = Vec::new();
    for picture in fixture::pictures(job.width, job.height, job.fps, seconds, DISTINCT_PICTURES)? {
        fitter.fit(picture, &mut distinct)?;
    }
    if distinct.is_empty() {
        return Err(AvError::Invalid("the pattern made no pictures".into()));
    }
    let total = i64::from(job.fps * PROBE_SECONDS);
    let measured = timed(|| -> Result<(i64, i64, i64, bool), AvError> {
        let (started, mut packets) = (Instant::now(), Vec::new());
        let (mut sent, mut made, mut keys, mut first_key) = (0, 0, 0, false);
        let mut count = |packets: &mut Vec<AVPacket>| {
            for packet in packets.drain(..) {
                let key = is_key(&packet) && starts_a_stream(codec, &packet);
                first_key = first_key || (made == 0 && key);
                made += 1;
                keys += i64::from(key);
            }
        };
        while sent < total && started.elapsed() < cap() {
            let mut frame = distinct[sent as usize % distinct.len()].clone();
            encoder.send(Some(&mut frame), &mut packets)?;
            sent += 1;
            count(&mut packets);
        }
        encoder.send(None, &mut packets)?;
        count(&mut packets);
        Ok((sent, made, keys, first_key))
    });
    let (sent, made, keys, first_key) = measured.out?;
    let mut result = ProbeResult::new(job.clone(), ProbeStatus::Ok);
    if made != sent || !first_key {
        result.status = ProbeStatus::Invalid;
        result.reason = "lost_frames".into();
        result.explanation = format!("{made} of {sent} pictures came out");
    }
    result.fps = sent as f64 / measured.wall;
    result.cores = measured.cores;
    result.frames = made;
    result.keyframes = keys;
    Ok(result)
}

/// Decode a clip; every picture must come out, in order, timed.
fn decode(job: &ProbeJob) -> Result<ProbeResult, AvError> {
    let mut input = Input::open(&job.clip)?;
    let total = input.frames;
    let mut decoder = Decoder::open(&input.parameters, input.time_base, &job.decoder)?;
    let measured = timed(|| -> Result<Vec<i64>, AvError> {
        let mut times = Vec::new();
        loop {
            let packet = input.next_video()?;
            decoder.send(packet.as_ref(), &mut |frame| {
                times.push(frame.pts);
                Ok(())
            })?;
            if packet.is_none() {
                return Ok(times);
            }
        }
    });
    let times = measured.out?;
    let unset = straw_av::rsmpeg::ffi::AV_NOPTS_VALUE;
    let ordered = times.iter().all(|t| *t != unset) && times.is_sorted();
    let complete = times.len() as i64 >= total - PIPELINE_SLACK_PICTURES;
    let mut result = ProbeResult::new(job.clone(), ProbeStatus::Ok);
    if !(ordered && complete) {
        result.status = ProbeStatus::Invalid;
        result.reason = "bad_output".into();
        result.explanation = if ordered {
            format!("{} of {total} pictures came out", times.len())
        } else {
            "pictures came out untimed or out of order".into()
        };
    }
    result.fps = times.len() as f64 / measured.wall;
    result.cores = measured.cores;
    result.frames = times.len() as i64;
    Ok(result)
}

/// Which source pictures a stream at `target` fps keeps from one at `source` fps.
struct Cadence {
    ratio: f64,
    next: f64,
    index: f64,
}

impl Cadence {
    fn new(source: f64, target: f64) -> Self {
        let ratio = if source > target && target > 0.0 { source / target } else { 1.0 };
        Self { ratio, next: 0.0, index: 0.0 }
    }

    fn keep(&mut self) -> bool {
        let keep = self.index + 1e-9 >= self.next;
        if keep {
            self.next += self.ratio;
        }
        self.index += 1.0;
        keep
    }
}

/// The whole source: demux, decode, drop to the rate, fit, encode, as a stream is
/// made; decoding and encoding on two threads, as the player does.
fn pipeline(job: &ProbeJob) -> Result<ProbeResult, AvError> {
    let mut input = Input::open(&job.clip)?;
    let source_fps = if input.rate.den > 0 { f64::from(input.rate.num) / f64::from(input.rate.den) } else { 0.0 };
    let mut decoder = Decoder::open(&input.parameters, input.time_base, &job.decoder)?;
    let mut encoder = Encoder::new(&job.encoder, request(job))?;
    let setup = encoder.setup().clone();
    let mut fitter = Fitter::new(job.width, job.height, setup.pix_fmt, setup.accepts_drm, job.scale);
    let wanted = i64::from(job.fps * PROBE_SECONDS);
    let measured = timed(|| -> Result<(Vec<i64>, i64), AvError> {
        let (hand, take) = sync_channel::<AVFrame>(HANDOFF);
        let encoding = std::thread::spawn(move || -> Result<Vec<i64>, AvError> {
            let (mut times, mut packets) = (Vec::new(), Vec::new());
            while let Ok(mut frame) = take.recv() {
                encoder.send(Some(&mut frame), &mut packets)?;
                times.extend(packets.drain(..).map(|p| p.pts));
            }
            encoder.send(None, &mut packets)?;
            times.extend(packets.drain(..).map(|p| p.pts));
            Ok(times)
        });
        let mut cadence = Cadence::new(source_fps, f64::from(job.fps));
        let (mut fitted, mut sent) = (Vec::new(), 0_i64);
        let pass = |fitted: &mut Vec<AVFrame>, sent: &mut i64| -> Result<(), AvError> {
            for picture in fitted.drain(..) {
                if *sent < wanted {
                    hand.send(picture).map_err(|_| AvError::Invalid("the encoder stopped".into()))?;
                    *sent += 1;
                }
            }
            Ok(())
        };
        let started = Instant::now();
        let fed: Result<(), AvError> = (|| {
            while sent < wanted && started.elapsed() < cap() {
                let packet = input.next_video()?;
                decoder.send(packet.as_ref(), &mut |frame| {
                    // Each picture is passed on or let go before the next is
                    // decoded: a hardware decoder's pictures are its own buffers.
                    if cadence.keep() {
                        fitter.fit(frame, &mut fitted)?;
                        pass(&mut fitted, &mut sent)?;
                    }
                    Ok(())
                })?;
                if packet.is_none() {
                    fitter.flush(&mut fitted)?;
                    pass(&mut fitted, &mut sent)?;
                    break;
                }
            }
            Ok(())
        })();
        drop(hand);
        let times = encoding.join().map_err(|_| AvError::Invalid("the encoding thread panicked".into()))?;
        fed?;
        times.map(|times| (times, sent))
    });
    let (times, sent) = measured.out?;
    let made = times.len() as i64;
    // A run stopped at the cap is judged on what it was given.
    let wanted = if sent < wanted && measured.wall >= cap().as_secs_f64() { sent } else { wanted };
    let realtime = if measured.wall > 0.0 { made as f64 / f64::from(job.fps) / measured.wall } else { 0.0 };
    let misplaced = times.windows(2).position(|w| w[1] <= w[0]);
    let in_order = misplaced.is_none();
    let whole = made >= wanted - PIPELINE_SLACK_PICTURES;
    let mut result = ProbeResult::new(job.clone(), ProbeStatus::Ok);
    result.cores = measured.cores;
    result.realtime = realtime;
    result.frames = made;
    if in_order && whole {
        result.fps = if measured.wall > 0.0 { made as f64 / measured.wall } else { 0.0 };
    } else {
        result.status = ProbeStatus::Invalid;
        result.reason = "lost_frames".into();
        result.explanation = match misplaced {
            None => format!("{made} of {wanted} pictures came out"),
            Some(at) => {
                let near = &times[at.saturating_sub(2)..(at + 4).min(times.len())];
                format!("pictures came out untimed or out of order (times {near:?} at {at})")
            }
        };
    }
    Ok(result)
}

/// Write the synthetic clip other probes decode.
fn make_fixture(job: &ProbeJob) -> Result<ProbeResult, AvError> {
    let codec =
        Codec::of_encoder(&job.encoder).ok_or_else(|| AvError::Unavailable(format!("encoder {}", job.encoder)))?;
    fixture::make_clip(Path::new(&job.clip), job.width, job.height, job.fps, f64::from(PROBE_SECONDS), codec)?;
    Ok(ProbeResult::new(job.clone(), ProbeStatus::Ok))
}

/// Run `job`; a failure comes back with [`RAW`] as its reason and the error as its
/// explanation, for the supervisor to classify (it also sees FFmpeg's stderr).
#[must_use]
pub fn run(job: &ProbeJob) -> ProbeResult {
    let outcome = match job.kind {
        ProbeKind::Encode => encode(job),
        ProbeKind::Decode => decode(job),
        ProbeKind::Pipeline => pipeline(job),
        ProbeKind::Fixture => make_fixture(job),
    };
    outcome.unwrap_or_else(|error| {
        let status =
            if matches!(error, AvError::Unavailable(_)) { ProbeStatus::Unavailable } else { ProbeStatus::Failed };
        ProbeResult::failed(job.clone(), status, RAW, error.to_string(), String::new())
    })
}

/// This machine: the encoders and decoders its FFmpeg has, software first.
#[must_use]
pub fn host() -> Host {
    let has_encoder =
        |name: &str| std::ffi::CString::new(name).is_ok_and(|n| AVCodec::find_encoder_by_name(&n).is_some());
    let has_decoder =
        |name: &str| std::ffi::CString::new(name).is_ok_and(|n| AVCodec::find_decoder_by_name(&n).is_some());
    let mut encoders = vec![SOFTWARE.to_owned()];
    encoders.extend(HARDWARE_ENCODERS.iter().filter(|n| has_encoder(n)).map(|n| (*n).to_owned()));
    let mut decoders = vec![SOFTWARE.to_owned()];
    decoders.extend(HARDWARE_DECODERS.iter().filter(|n| has_decoder(n)).map(|n| (*n).to_owned()));
    Host {
        encoders,
        decoders,
        machine: std::env::consts::ARCH.to_owned(),
        cpus: std::thread::available_parallelism().map_or(1, |n| n.get() as i32),
        player: format!("straw-player {}", env!("CARGO_PKG_VERSION")),
        libavcodec: straw_av::libavcodec_version(),
        codecs: Codec::ALL[1..]
            .iter()
            .map(|&codec| {
                let encoders = std::iter::once(codec.software_encoder())
                    .chain(codec.hardware_encoders().iter().copied())
                    .filter(|n| has_encoder(n))
                    .map(str::to_owned)
                    .collect();
                let software = codec.software_decoder().is_none_or(has_decoder);
                let decoders = software
                    .then(|| SOFTWARE.to_owned())
                    .into_iter()
                    .chain(codec.hardware_decoders().iter().filter(|n| has_decoder(n)).map(|n| (*n).to_owned()))
                    .collect();
                Candidates { codec, encoders, decoders }
            })
            .collect(),
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn a_60_fps_source_keeps_every_other_picture_at_30() {
        let mut cadence = Cadence::new(60.0, 30.0);
        let kept: Vec<bool> = (0..6).map(|_| cadence.keep()).collect();
        assert_eq!(kept, [true, false, true, false, true, false]);
        let mut same = Cadence::new(30.0, 30.0);
        assert!((0..5).all(|_| same.keep()));
    }

    #[test]
    fn a_stream_starts_at_a_key_frame_with_its_parameter_sets() {
        let unit = [0, 0, 0, 1, 0x67, 1, 0, 0, 1, 0x68, 2, 0, 0, 1, 0x65, 3];
        assert_eq!(nal_types(&unit), [7, 8, 5]);
        assert_eq!(nal_types(&[0, 0, 1, 0x41, 9]), [1]);
    }
}
