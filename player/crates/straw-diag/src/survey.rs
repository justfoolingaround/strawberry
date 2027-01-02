//! Probing everything a device offers, and recommending what to stream with.
//!
//! The same decisions as the Python client's `core/media/probe/survey.py`, in the
//! same order, so a device gets the same advice from either.

use std::collections::BTreeMap;
use std::path::Path;

use serde::Serialize;
use straw_av::SOFTWARE;
use straw_av::codec::Codec;
use straw_av::fit::ScaleMode;

use crate::constants::{
    DECODER_SAVING_CORES, DECODER_SAVING_SHARE, ENCODE_SIZES, H264_FAMILY, H264_SOURCE_CODECS, HEADROOM,
    PAIRS_PER_POINT, PLAN_POINTS, PROBE_FPS, SCALER_POINT, SLOW_SOFTWARE_REALTIME, SURVEY_VERSION, TRANSITION_POINTS,
};
use crate::models::{
    CodecAdvice, DecoderSpeed, PlanPoint, ProbeJob, ProbeKind, ProbeResult, Qualified, Recommendation, Survey,
    first_max_by_key, first_min_by_key,
};

/// The bitrate a stream of this width, height and rate is encoded at.
pub type Bitrate<'a> = &'a dyn Fn(i32, i32, i32) -> i64;

/// What the survey needs from the machine: its codecs and who it is.
#[derive(Clone, Debug, PartialEq, Eq)]
pub struct Host {
    /// Encoders to try, software first.
    pub encoders: Vec<String>,
    /// Decoders to try, software first.
    pub decoders: Vec<String>,
    /// The CPU architecture.
    pub machine: String,
    /// Logical CPUs.
    pub cpus: i32,
    /// The measuring software's name and version.
    pub player: String,
    /// The linked libavcodec's version.
    pub libavcodec: String,
    /// The codecs beyond H.264, with the encoders and decoders to try for each.
    pub codecs: Vec<Candidates>,
}

/// One codec beyond H.264 and what to try for it.
#[derive(Clone, Debug, PartialEq, Eq)]
pub struct Candidates {
    /// The codec.
    pub codec: Codec,
    /// Its encoders, software first; a clip to decode is written with the first
    /// when it is the codec's software encoder.
    pub encoders: Vec<String>,
    /// Its decoders, `software` first.
    pub decoders: Vec<String>,
}

/// The part of the survey a probe belongs to, in the order they run.
#[derive(Clone, Copy, Debug, PartialEq, Eq, Serialize)]
#[serde(rename_all = "snake_case")]
pub enum Stage {
    /// Writing the synthetic clips.
    Clips,
    /// Timing each encoder alone.
    Encoders,
    /// Timing each decoder alone.
    Decoders,
    /// Choosing the software scaler.
    Scaler,
    /// Timing decoder and encoder pairs at each plan point.
    Plans,
    /// Timing what the largest clip can become.
    Transitions,
    /// Timing the codecs beyond H.264.
    Codecs,
}

impl Stage {
    /// Its name for people.
    #[must_use]
    pub fn label(self) -> &'static str {
        match self {
            Self::Clips => "writing clips",
            Self::Encoders => "timing encoders",
            Self::Decoders => "timing decoders",
            Self::Scaler => "choosing the scaler",
            Self::Plans => "timing pipelines",
            Self::Transitions => "timing transitions",
            Self::Codecs => "timing other codecs",
        }
    }
}

/// A probe starting or finished.
#[derive(Clone, Copy, Debug)]
pub enum Event<'a> {
    /// About to run (its clip path left out).
    Started(&'a ProbeJob),
    /// Done (its clip path left out).
    Finished(&'a ProbeResult),
    /// Every probe is done; the recommendation follows.
    Done,
}

/// How far a survey has got. `total` is at most what is left to run plus
/// `done`: it shrinks as earlier results rule probes out, and equals `done` at
/// the end.
#[derive(Clone, Copy, Debug)]
pub struct Progress<'a> {
    /// The current part.
    pub stage: Stage,
    /// Probes finished.
    pub done: usize,
    /// Probes finished plus the most still to run.
    pub total: usize,
    /// What happened.
    pub event: Event<'a>,
}

/// One survey's probes, in order, with what came of each.
struct Run<'a> {
    runner: &'a mut dyn FnMut(&ProbeJob) -> ProbeResult,
    progress: &'a mut dyn FnMut(&Progress),
    bitrate: Option<Bitrate<'a>>,
    results: Vec<ProbeResult>,
    stage: Stage,
    total: usize,
    /// The most probes the stages after the current one can still run.
    later: usize,
}

impl Run<'_> {
    /// Enter `stage`, with at most `remaining` probes left in the survey.
    fn expect(&mut self, stage: Stage, remaining: usize) {
        self.stage = stage;
        self.total = self.results.len() + remaining + self.later;
    }

    fn report(&mut self, event: Event) {
        let done = self.results.len();
        self.total = self.total.max(done + usize::from(matches!(event, Event::Started(_))));
        (self.progress)(&Progress { stage: self.stage, done, total: self.total, event });
    }

    fn run(&mut self, mut job: ProbeJob) -> ProbeResult {
        if let Some(bitrate) = self.bitrate
            && matches!(job.kind, ProbeKind::Encode | ProbeKind::Pipeline)
        {
            job.bitrate = bitrate(job.width, job.height, job.fps);
        }
        // The scratch clip's path names the temp folder (and maybe the user).
        let mut shown = job.clone();
        shown.clip.clear();
        self.report(Event::Started(&shown));
        let result = (self.runner)(&job);
        let mut kept = result.clone();
        kept.job.clip.clear();
        self.results.push(kept);
        let last = self.results.last().expect("pushed above").clone();
        self.report(Event::Finished(&last));
        result
    }
}

/// Pairs timed per plan point, at most, with this many encoders and decoders.
fn per_point(encoders: usize, decoders: usize) -> usize {
    PAIRS_PER_POINT.min(encoders * decoders)
}

/// Encode speed by encoder (in the order tried) and height.
type Speeds = Vec<(String, BTreeMap<i32, f64>)>;

fn encoders(run: &mut Run, names: &[String]) -> Speeds {
    let mut speeds: Speeds = Vec::new();
    for name in names {
        for (width, height) in ENCODE_SIZES {
            let mut job = ProbeJob::new(ProbeKind::Encode, width, height, PROBE_FPS);
            job.encoder.clone_from(name);
            let result = run.run(job);
            if result.ok() {
                match speeds.iter_mut().find(|(n, _)| n == name) {
                    Some((_, by)) => {
                        by.insert(height, result.fps);
                    }
                    None => speeds.push((name.clone(), BTreeMap::from([(height, result.fps)]))),
                }
            } else if result.reason != "refused" {
                break;
            }
        }
    }
    speeds
}

fn decoders(run: &mut Run, names: &[String], clips: &[(PlanPoint, String)]) -> Vec<String> {
    let Some((largest, clip)) = first_max_by_key(clips, |(p, _)| (p.height, p.fps)) else {
        return vec![SOFTWARE.into()];
    };
    let mut working = Vec::new();
    for name in names {
        let mut job = ProbeJob::new(ProbeKind::Decode, largest.width, largest.height, largest.fps);
        job.decoder.clone_from(name);
        job.clip.clone_from(clip);
        if run.run(job).ok() {
            working.push(name.clone());
        }
    }
    if working.is_empty() { vec![SOFTWARE.into()] } else { working }
}

/// Pairs worth timing at `point`: fast encoders first, hardware decoders first.
fn pairs(point: PlanPoint, speeds: &Speeds, decoders: &[String]) -> Vec<(String, String)> {
    let top = |by: &BTreeMap<i32, f64>| by.keys().copied().max().unwrap_or(0);
    let fastest = |by: &BTreeMap<i32, f64>| by.values().copied().fold(f64::MIN, f64::max);
    let mut able: Vec<&(String, BTreeMap<i32, f64>)> =
        speeds.iter().filter(|(n, by)| point.height <= top(by) || n == SOFTWARE).collect();
    able.sort_by(|a, b| {
        let key =
            |(_, by): &&(String, BTreeMap<i32, f64>)| -by.get(&point.height).copied().unwrap_or_else(|| fastest(by));
        key(a).total_cmp(&key(b))
    });
    let mut ordered: Vec<&String> = decoders.iter().collect();
    ordered.sort_by_key(|n| n.as_str() == SOFTWARE);
    let mut made = Vec::new();
    for (encoder, _) in able {
        for decoder in &ordered {
            made.push((encoder.clone(), (*decoder).clone()));
        }
    }
    made.truncate(PAIRS_PER_POINT);
    made
}

/// Every pair that makes `point` (from `clip`, of `source` when that is not
/// `point`) with headroom, cheapest first.
fn qualify(
    run: &mut Run,
    point: PlanPoint,
    clip: &str,
    pairs: &[(String, String)],
    scale: ScaleMode,
    source: Option<PlanPoint>,
) -> Vec<Qualified> {
    let mut found = Vec::new();
    for (encoder, decoder) in pairs {
        let mut job = ProbeJob::new(ProbeKind::Pipeline, point.width, point.height, point.fps);
        job.encoder.clone_from(encoder);
        job.decoder.clone_from(decoder);
        job.scale = scale;
        clip.clone_into(&mut job.clip);
        let result = run.run(job);
        if !result.ok() || result.realtime < HEADROOM {
            continue;
        }
        found.push(Qualified {
            point,
            encoder: encoder.clone(),
            decoder: decoder.clone(),
            realtime: result.realtime,
            cores: result.cores,
            source,
        });
    }
    found.sort_by(|a, b| a.cores.total_cmp(&b.cores));
    found
}

type Found = Vec<(PlanPoint, Vec<Qualified>)>;

fn is_found(found: &Found, point: &PlanPoint) -> bool {
    found.iter().any(|(p, _)| p == point)
}

/// What the largest clip becomes when it cannot be sent whole: decoding it costs
/// more than a clip of the size sent (and a Pi scales in software).
fn transitions(
    run: &mut Run,
    clips: &[(PlanPoint, String)],
    found: &Found,
    speeds: &Speeds,
    decoders: &[String],
    scale: ScaleMode,
) -> Vec<Qualified> {
    let Some((top, top_clip)) = first_max_by_key(clips, |(p, _)| p.area_rate()) else {
        return Vec::new();
    };
    if is_found(found, top) {
        return Vec::new();
    }
    let mut smaller: Vec<PlanPoint> =
        clips.iter().map(|(p, _)| *p).filter(|p| p != top && p.area_rate() < top.area_rate()).collect();
    smaller.sort_by_key(|p| (!is_found(found, p), -p.area_rate()));
    run.expect(Stage::Transitions, smaller.len().min(TRANSITION_POINTS) * per_point(speeds.len(), decoders.len()));
    let mut made = Vec::new();
    for point in smaller.into_iter().take(TRANSITION_POINTS) {
        if !made.is_empty() && !is_found(found, &point) {
            break; // something made it already; the rest are only fallbacks
        }
        let pairs = pairs(point, speeds, decoders);
        let cheapest = qualify(run, point, top_clip, &pairs, scale, Some(*top));
        made.extend(cheapest.into_iter().take(1));
    }
    made
}

/// The cheap scaler when software alone is short of CPU at 720p30.
fn scale(run: &mut Run, clips: &[(PlanPoint, String)]) -> ScaleMode {
    let point = SCALER_POINT;
    let Some((_, clip)) = clips.iter().find(|(p, _)| *p == point) else {
        return ScaleMode::Bicubic;
    };
    let mut job = ProbeJob::new(ProbeKind::Pipeline, point.width, point.height, point.fps);
    job.clip.clone_from(clip);
    let result = run.run(job);
    if !result.ok() || result.realtime < SLOW_SOFTWARE_REALTIME { ScaleMode::FastBilinear } else { ScaleMode::Bicubic }
}

fn cheapest(found: &[Qualified], hardware: bool) -> Option<&Qualified> {
    let picked: Vec<&Qualified> = found.iter().filter(|q| (q.decoder != SOFTWARE) == hardware).collect();
    first_min_by_key(&picked, |q| q.cores).copied()
}

/// The hardware decoder, where it qualifies and saves real CPU; else software.
fn decoder(found: &Found, cpus: i32) -> String {
    let enough = DECODER_SAVING_CORES.max(DECODER_SAVING_SHARE * f64::from(cpus));
    for (_, pairs) in found {
        let Some(hard) = cheapest(pairs, true) else { continue };
        match cheapest(pairs, false) {
            Some(soft) if soft.cores - hard.cores < enough => {}
            _ => return hard.decoder.clone(),
        }
    }
    SOFTWARE.into()
}

fn said(q: &Qualified) -> String {
    format!("{}: {} -> {}, {:.2}x real time on {:.2} cores", q.point.label(), q.decoder, q.encoder, q.realtime, q.cores)
}

/// One encoder and decoder for every point, the cheapest that qualify.
fn recommend(found: &Found, scale: ScaleMode, cpus: i32) -> Recommendation {
    if found.is_empty() {
        return Recommendation {
            scale,
            rationale: vec!["nothing kept up with headroom; staying on software at 480p30".into()],
            ..Recommendation::default()
        };
    }
    let decoder = decoder(found, cpus);
    let mut chosen: Vec<Qualified> = Vec::new();
    for (_, pairs) in found {
        let same: Vec<Qualified> = pairs.iter().filter(|q| q.decoder == decoder).cloned().collect();
        let pool = if same.is_empty() { pairs.clone() } else { same };
        if let Some(q) = first_min_by_key(&pool, |q| q.cores) {
            chosen.push(q.clone());
        }
    }
    let top = first_max_by_key(&chosen, |q| q.point.area_rate()).expect("found is not empty").clone();
    let hardware = decoder != SOFTWARE;
    Recommendation {
        encoder: top.encoder,
        decoders: if hardware { vec![(H264_FAMILY.into(), decoder)] } else { Vec::new() },
        scale,
        rationale: chosen.iter().map(said).collect(),
        qualified: chosen,
        prefer_codecs: if hardware { H264_SOURCE_CODECS.iter().map(|c| (*c).to_owned()).collect() } else { Vec::new() },
        transitions: Vec::new(),
        codecs: Vec::new(),
    }
}

/// Per rate, fastest first, the largest clip some pair makes with headroom.
/// `tail` is the most the stage can run after this.
#[allow(clippy::too_many_arguments)]
fn climb(
    run: &mut Run,
    stage: Stage,
    clips: &[(PlanPoint, String)],
    speeds: &Speeds,
    decoders: &[String],
    scale: ScaleMode,
    tail: usize,
) -> Found {
    let per = per_point(speeds.len(), decoders.len());
    let mut found: Found = Vec::new();
    let mut rates: Vec<i32> = clips.iter().map(|(p, _)| p.fps).collect();
    rates.sort_unstable_by(|a, b| b.cmp(a));
    rates.dedup();
    for fps in rates {
        let mut same_rate: Vec<&(PlanPoint, String)> = clips.iter().filter(|(p, _)| p.fps == fps).collect();
        same_rate.sort_by_key(|(p, _)| -p.height);
        for (point, clip) in same_rate {
            let pairs = pairs(*point, speeds, decoders);
            let later = clips.iter().filter(|(p, _)| p.fps < fps || (p.fps == fps && p.height < point.height)).count();
            run.expect(stage, pairs.len() + later * per + tail);
            let made = qualify(run, *point, clip, &pairs, scale, None);
            if !made.is_empty() {
                found.push((*point, made));
                break;
            }
        }
    }
    found
}

/// The most probes one codec's survey runs.
fn codec_bound(candidates: &Candidates, clips: usize) -> usize {
    let encoders = candidates.encoders.len();
    ENCODE_SIZES.len() * encoders + 1 + candidates.decoders.len() + clips * PAIRS_PER_POINT.min(encoders)
}

/// What one codec beyond H.264 can do here: its encoders alone, its decoders on a
/// clip of its own, and pipelines into it from the H.264 clips on `h264_decoder`.
#[allow(clippy::too_many_arguments)]
fn codec(
    run: &mut Run,
    candidates: &Candidates,
    scratch: &Path,
    clips: &[(PlanPoint, String)],
    h264_decoder: &str,
    scale: ScaleMode,
) -> CodecAdvice {
    let codec = candidates.codec;
    run.expect(Stage::Codecs, codec_bound(candidates, clips.len()));
    let speeds = encoders(run, &candidates.encoders);
    let per = PAIRS_PER_POINT.min(speeds.len());
    run.expect(Stage::Codecs, 1 + candidates.decoders.len() + clips.len() * per);
    let mut decoders = Vec::new();
    let writer = candidates.encoders.first().filter(|e| e.as_str() == codec.software_encoder());
    if let Some(writer) = writer {
        let (width, height, fps) = PLAN_POINTS[0];
        let path =
            scratch.join(format!("clip-{}-{width}x{height}-{fps}.mkv", codec.family())).to_string_lossy().into_owned();
        let mut job = ProbeJob::new(ProbeKind::Fixture, width, height, fps);
        job.encoder.clone_from(writer);
        job.clip.clone_from(&path);
        if run.run(job).ok() {
            for name in &candidates.decoders {
                let mut job = ProbeJob::new(ProbeKind::Decode, width, height, fps);
                job.decoder.clone_from(name);
                job.clip.clone_from(&path);
                let result = run.run(job);
                if result.ok() {
                    decoders.push(DecoderSpeed { decoder: name.clone(), fps: result.fps, cores: result.cores });
                }
            }
        }
    }
    let found = climb(run, Stage::Codecs, clips, &speeds, &[h264_decoder.to_owned()], scale, 0);
    let qualified: Vec<Qualified> =
        found.iter().filter_map(|(_, pairs)| first_min_by_key(pairs, |q| q.cores).cloned()).collect();
    let encoder = first_max_by_key(&qualified, |q| q.point.area_rate()).map(|q| q.encoder.clone()).unwrap_or_default();
    CodecAdvice { codec: codec.name().to_owned(), encoder, qualified, decoders }
}

fn clips(run: &mut Run, scratch: &Path) -> Vec<(PlanPoint, String)> {
    let mut made = Vec::new();
    for (width, height, fps) in PLAN_POINTS {
        let path = scratch.join(format!("clip-{width}x{height}-{fps}.mp4")).to_string_lossy().into_owned();
        let mut job = ProbeJob::new(ProbeKind::Fixture, width, height, fps);
        job.clip.clone_from(&path);
        if run.run(job).ok() {
            made.push((PlanPoint { width, height, fps }, path));
        }
    }
    made
}

fn with_transitions(mut advice: Recommendation, transitions: Vec<Qualified>) -> Recommendation {
    for q in &transitions {
        let from = q.source.map_or_else(|| "?".to_owned(), |s| s.label());
        advice.rationale.push(format!(
            "from {from}: {} on {} -> {}, {:.2}x real time on {:.2} cores",
            q.point.label(),
            q.decoder,
            q.encoder,
            q.realtime,
            q.cores
        ));
    }
    advice.transitions = transitions;
    advice
}

/// Probe this device and recommend how it should stream.
///
/// `runner` runs each probe (in a child process, for real); `progress` hears each
/// start and result, with how far along the survey is; `bitrate(width, height, fps)` is what the stream would use.
/// Clips are written under `scratch`. `made_at` is left for the caller to stamp.
pub fn survey(
    host: &Host,
    scratch: &Path,
    runner: &mut dyn FnMut(&ProbeJob) -> ProbeResult,
    progress: &mut dyn FnMut(&Progress),
    bitrate: Option<Bitrate>,
) -> Survey {
    let mut run = Run { runner, progress, bitrate, results: Vec::new(), stage: Stage::Clips, total: 0, later: 0 };
    tracing::info!(encoders = ?host.encoders, decoders = ?host.decoders, "surveying");
    let (points, encoders_n, decoders_n) = (PLAN_POINTS.len(), host.encoders.len(), host.decoders.len());
    let codecs_bound = |clips: usize| host.codecs.iter().map(|c| codec_bound(c, clips)).sum::<usize>();
    // What is left after the clips: each stage narrows it with what it learnt.
    let after_clips = |clips: usize, decoders: usize, per: usize| {
        let (decodes, scaler) = if clips > 0 { (decoders, 1) } else { (0, 0) };
        decodes + scaler + (clips + TRANSITION_POINTS) * per
    };
    let per = per_point(encoders_n, decoders_n);
    run.later = codecs_bound(points);
    run.expect(Stage::Clips, points + ENCODE_SIZES.len() * encoders_n + after_clips(points, decoders_n, per));
    let clips = clips(&mut run, scratch);
    run.later = codecs_bound(clips.len());
    run.expect(Stage::Encoders, ENCODE_SIZES.len() * encoders_n + after_clips(clips.len(), decoders_n, per));
    let speeds = encoders(&mut run, &host.encoders);
    let per = per_point(speeds.len(), decoders_n);
    run.expect(Stage::Decoders, after_clips(clips.len(), decoders_n, per));
    let working = decoders(&mut run, &host.decoders, &clips);
    let per = per_point(speeds.len(), working.len());
    let scaler = usize::from(clips.iter().any(|(p, _)| *p == SCALER_POINT));
    run.expect(Stage::Scaler, scaler + (clips.len() + TRANSITION_POINTS) * per);
    let scale = scale(&mut run, &clips);
    let found = climb(&mut run, Stage::Plans, &clips, &speeds, &working, scale, TRANSITION_POINTS * per);
    let moves = transitions(&mut run, &clips, &found, &speeds, &working, scale);
    let mut recommendation = with_transitions(recommend(&found, scale, host.cpus), moves);
    let h264_decoder = recommendation.decoders.first().map_or(SOFTWARE, |(_, d)| d.as_str()).to_owned();
    for (index, candidates) in host.codecs.iter().enumerate() {
        run.later = host.codecs[index + 1..].iter().map(|c| codec_bound(c, clips.len())).sum();
        let advice = codec(&mut run, candidates, scratch, &clips, &h264_decoder, scale);
        recommendation.codecs.push(advice);
    }
    run.later = 0;
    run.expect(run.stage, 0);
    run.report(Event::Done);
    Survey {
        version: SURVEY_VERSION,
        machine: host.machine.clone(),
        cpus: host.cpus,
        pyav: host.player.clone(),
        libavcodec: host.libavcodec.clone(),
        results: run.results,
        recommendation,
        made_at: 0.0,
    }
}
