//! One probe, run in a child process so a hung or crashing driver cannot take the
//! caller with it. [`run`] prints nothing; the binary prints its JSON answer.

use std::path::Path;
use std::sync::mpsc::sync_channel;
use std::time::Instant;

use straw_av::codec::{EncoderRequest, HARDWARE_DECODERS, HARDWARE_ENCODERS};
use straw_av::decode::Decoder;
use straw_av::encode::{Encoder, is_key};
use straw_av::fit::Fitter;
use straw_av::input::Input;
use straw_av::rsmpeg::avcodec::{AVCodec, AVPacket};
use straw_av::rsmpeg::avutil::AVFrame;
use straw_av::{AvError, SOFTWARE, cpu_seconds, fixture};

use crate::constants::{DISTINCT_PICTURES, PIPELINE_SLACK_PICTURES, PROBE_SECONDS, default_bitrate};
use crate::models::{ProbeJob, ProbeKind, ProbeResult, ProbeStatus};
use crate::survey::Host;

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

/// NAL unit types in an Annex B H.264 access unit.
fn nal_types(data: &[u8]) -> Vec<u8> {
    let mut types = Vec::new();
    let mut i = 0;
    while i + 3 < data.len() {
        if data[i] == 0 && data[i + 1] == 0 && data[i + 2] == 1 {
            types.push(data[i + 3] & 0x1f);
            i += 3;
        } else {
            i += 1;
        }
    }
    types
}

/// A key frame a viewer can start from: parameter sets and an IDR slice.
fn starts_a_stream(packet: &AVPacket) -> bool {
    let types = nal_types(packet_bytes(packet));
    [5, 7, 8].iter().all(|t| types.contains(t))
}

fn packet_bytes(packet: &AVPacket) -> &[u8] {
    straw_av::packet_data(packet)
}

/// Encode synthetic pictures; every one must come out, the first a key frame.
fn encode(job: &ProbeJob) -> Result<ProbeResult, AvError> {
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
    let measured = timed(|| -> Result<(i64, i64, bool), AvError> {
        let mut packets = Vec::new();
        let (mut made, mut keys, mut first_key) = (0, 0, false);
        let mut count = |packets: &mut Vec<AVPacket>| {
            for packet in packets.drain(..) {
                let key = is_key(&packet) && starts_a_stream(&packet);
                first_key = first_key || (made == 0 && key);
                made += 1;
                keys += i64::from(key);
            }
        };
        for index in 0..total {
            let mut frame = distinct[index as usize % distinct.len()].clone();
            encoder.send(Some(&mut frame), &mut packets)?;
            count(&mut packets);
        }
        encoder.send(None, &mut packets)?;
        count(&mut packets);
        Ok((made, keys, first_key))
    });
    let (made, keys, first_key) = measured.out?;
    let mut result = ProbeResult::new(job.clone(), ProbeStatus::Ok);
    if made != total || !first_key {
        result.status = ProbeStatus::Invalid;
        result.reason = "lost_frames".into();
        result.explanation = format!("{made} of {total} pictures came out");
    }
    result.fps = total as f64 / measured.wall;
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
    let measured = timed(|| -> Result<Vec<i64>, AvError> {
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
        let fed: Result<(), AvError> = (|| {
            while sent < wanted {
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
        times
    });
    let times = measured.out?;
    let made = times.len() as i64;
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
    fixture::make_clip(Path::new(&job.clip), job.width, job.height, job.fps, f64::from(PROBE_SECONDS))?;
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
