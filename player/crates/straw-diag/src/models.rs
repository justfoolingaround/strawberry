//! What a probe is asked to do, what it found, and what it all adds up to.
//!
//! Field names and shapes match the Python client's `core/media/probe/models.py`.

use serde::{Deserialize, Serialize};
use straw_av::SOFTWARE;
use straw_av::fit::ScaleMode;

/// What a probe measures.
#[derive(Clone, Copy, Debug, PartialEq, Eq, Hash, Serialize, Deserialize)]
#[serde(rename_all = "lowercase")]
pub enum ProbeKind {
    /// Write a synthetic clip.
    Fixture,
    /// Time an encoder on synthetic pictures.
    Encode,
    /// Time a decoder on a clip.
    Decode,
    /// Time the whole chain: demux, decode, fit, encode.
    Pipeline,
}

/// How a probe ended.
#[derive(Clone, Copy, Debug, PartialEq, Eq, Hash, Serialize, Deserialize)]
#[serde(rename_all = "lowercase")]
pub enum ProbeStatus {
    /// Measured.
    Ok,
    /// Not in this build.
    Unavailable,
    /// It failed; the reason says why.
    Failed,
    /// It hung and was killed.
    Timeout,
    /// It ran, but its output was wrong.
    Invalid,
}

fn software() -> String {
    SOFTWARE.to_owned()
}

/// One isolated measurement.
#[derive(Clone, Debug, PartialEq, Serialize, Deserialize)]
pub struct ProbeJob {
    /// What to measure.
    pub kind: ProbeKind,
    /// Picture width.
    pub width: i32,
    /// Picture height.
    pub height: i32,
    /// Pictures per second.
    pub fps: i32,
    /// The encoder (`software` is libx264).
    #[serde(default = "software")]
    pub encoder: String,
    /// The decoder (`software` is FFmpeg's own).
    #[serde(default = "software")]
    pub decoder: String,
    /// The software scaler's kernel.
    #[serde(default)]
    pub scale: ScaleMode,
    /// The clip to read (decode, pipeline) or write (fixture).
    #[serde(default)]
    pub clip: String,
    /// Bits per second to encode at; 0 picks by height.
    #[serde(default)]
    pub bitrate: i64,
}

impl ProbeJob {
    /// A job of `kind` at a size and rate, on software.
    #[must_use]
    pub fn new(kind: ProbeKind, width: i32, height: i32, fps: i32) -> Self {
        Self {
            kind,
            width,
            height,
            fps,
            encoder: software(),
            decoder: software(),
            scale: ScaleMode::default(),
            clip: String::new(),
            bitrate: 0,
        }
    }

    /// A short description for logs and the remote.
    #[must_use]
    pub fn label(&self) -> String {
        let size = format!("{}x{}@{}", self.width, self.height, self.fps);
        match self.kind {
            ProbeKind::Encode => format!("encode {} {size}", self.encoder),
            ProbeKind::Decode => format!("decode {} {size}", self.decoder),
            ProbeKind::Pipeline => format!("pipeline {} -> {} {size}", self.decoder, self.encoder),
            ProbeKind::Fixture => format!("clip {size}"),
        }
    }
}

/// A measurement, or why there is none: safe to show and to share.
#[derive(Clone, Debug, PartialEq, Serialize, Deserialize)]
pub struct ProbeResult {
    /// What was asked.
    pub job: ProbeJob,
    /// How it ended.
    pub status: ProbeStatus,
    /// A short code for the failure.
    #[serde(default)]
    pub reason: String,
    /// What the failure means here.
    #[serde(default)]
    pub explanation: String,
    /// What would fix it.
    #[serde(default)]
    pub remedy: String,
    /// Pictures per second.
    #[serde(default)]
    pub fps: f64,
    /// CPU cores used while it ran.
    #[serde(default)]
    pub cores: f64,
    /// Media seconds made per wall second.
    #[serde(default)]
    pub realtime: f64,
    /// Pictures that came out.
    #[serde(default)]
    pub frames: i64,
    /// Key frames among them.
    #[serde(default)]
    pub keyframes: i64,
}

impl ProbeResult {
    /// A result with only a status.
    #[must_use]
    pub fn new(job: ProbeJob, status: ProbeStatus) -> Self {
        Self {
            job,
            status,
            reason: String::new(),
            explanation: String::new(),
            remedy: String::new(),
            fps: 0.0,
            cores: 0.0,
            realtime: 0.0,
            frames: 0,
            keyframes: 0,
        }
    }

    /// A failure with its reason.
    #[must_use]
    pub fn failed(job: ProbeJob, status: ProbeStatus, reason: &str, explanation: String, remedy: String) -> Self {
        Self { reason: reason.to_owned(), explanation, remedy, ..Self::new(job, status) }
    }

    /// Whether it measured something.
    #[must_use]
    pub fn ok(&self) -> bool {
        self.status == ProbeStatus::Ok
    }
}

/// A picture size and rate a device can keep up with.
#[derive(Clone, Copy, Debug, PartialEq, Eq, Hash, Serialize, Deserialize)]
pub struct PlanPoint {
    /// Width.
    pub width: i32,
    /// Height.
    pub height: i32,
    /// Pictures per second.
    pub fps: i32,
}

impl PlanPoint {
    /// `720p60` and the like.
    #[must_use]
    pub fn label(&self) -> String {
        format!("{}p{}", self.height, self.fps)
    }

    /// Pixels per second.
    #[must_use]
    pub fn area_rate(&self) -> i64 {
        i64::from(self.width) * i64::from(self.height) * i64::from(self.fps)
    }

    /// Pixels per picture.
    #[must_use]
    pub fn area(&self) -> i64 {
        i64::from(self.width) * i64::from(self.height)
    }
}

/// A plan point, with the decoder and encoder that make it, and how fast.
#[derive(Clone, Debug, PartialEq, Serialize, Deserialize)]
pub struct Qualified {
    /// What is sent.
    pub point: PlanPoint,
    /// The encoder.
    pub encoder: String,
    /// The decoder.
    pub decoder: String,
    /// Media seconds per wall second.
    pub realtime: f64,
    /// CPU cores used.
    pub cores: f64,
    /// What was decoded, when it was not `point` itself (scaled or rate-cut).
    #[serde(default)]
    pub source: Option<PlanPoint>,
}

/// How fast a decoder reads one codec's sources.
#[derive(Clone, Debug, PartialEq, Serialize, Deserialize)]
pub struct DecoderSpeed {
    /// The decoder.
    pub decoder: String,
    /// Pictures per second at 1080p60.
    pub fps: f64,
    /// CPU cores used.
    pub cores: f64,
}

/// What this device can do with one codec beyond H.264.
#[derive(Clone, Debug, PartialEq, Serialize, Deserialize)]
pub struct CodecAdvice {
    /// Discord's name for the codec (`H265`, `VP8`, `VP9`, `AV1`).
    pub codec: String,
    /// The encoder to send it with; empty when none keeps up.
    #[serde(default)]
    pub encoder: String,
    /// The points it sends in real time from an H.264 source, one per rate.
    #[serde(default)]
    pub qualified: Vec<Qualified>,
    /// The decoders that read its sources, as tried, with their speed.
    #[serde(default)]
    pub decoders: Vec<DecoderSpeed>,
}

/// What this device should use, from what it was measured to do.
#[derive(Clone, Debug, PartialEq, Serialize, Deserialize)]
pub struct Recommendation {
    /// The encoder for every point.
    #[serde(default = "software")]
    pub encoder: String,
    /// `(codec family, decoder)` pairs; empty means software.
    #[serde(default)]
    pub decoders: Vec<(String, String)>,
    /// The software scaler's kernel.
    #[serde(default)]
    pub scale: ScaleMode,
    /// The points that keep up, one per rate.
    #[serde(default)]
    pub qualified: Vec<Qualified>,
    /// Source codecs to fetch (what the hardware decoder takes).
    #[serde(default)]
    pub prefer_codecs: Vec<String>,
    /// Why, in words.
    #[serde(default)]
    pub rationale: Vec<String>,
    /// Points made from the largest clip, when the device cannot send that clip
    /// as it is: what a big source can be turned into.
    #[serde(default)]
    pub transitions: Vec<Qualified>,
    /// The other codecs: what sends them and what reads them. The Python client
    /// ignores this; the H.264 advice above is its own.
    #[serde(default)]
    pub codecs: Vec<CodecAdvice>,
}

impl Default for Recommendation {
    fn default() -> Self {
        Self {
            encoder: software(),
            decoders: Vec::new(),
            scale: ScaleMode::default(),
            qualified: Vec::new(),
            prefer_codecs: Vec::new(),
            rationale: Vec::new(),
            transitions: Vec::new(),
            codecs: Vec::new(),
        }
    }
}

impl Recommendation {
    /// The largest point made at `fps` (a point makes any lower rate too); else
    /// the fastest below it. `None` when nothing qualified.
    #[must_use]
    pub fn best(&self, fps: i32) -> Option<PlanPoint> {
        let points: Vec<PlanPoint> = self.qualified.iter().map(|q| q.point).collect();
        let able: Vec<PlanPoint> = points.iter().copied().filter(|p| p.fps >= fps).collect();
        if able.is_empty() {
            first_max_by_key(&points, |p| (p.fps, p.area())).copied()
        } else {
            first_max_by_key(&able, |p| (p.area(), -p.fps)).copied()
        }
    }
}

/// Every probe run on one device, the device, and what it adds up to.
#[derive(Clone, Debug, PartialEq, Serialize, Deserialize)]
pub struct Survey {
    /// Bumped when probes change enough that older surveys should be redone.
    pub version: i32,
    /// The CPU architecture.
    pub machine: String,
    /// Logical CPUs.
    pub cpus: i32,
    /// The measuring software (the Python client put PyAV's version here).
    pub pyav: String,
    /// The linked libavcodec's version.
    pub libavcodec: String,
    /// Every probe, in order, without scratch paths.
    pub results: Vec<ProbeResult>,
    /// What it adds up to.
    pub recommendation: Recommendation,
    /// Unix time it was made.
    #[serde(default)]
    pub made_at: f64,
}

/// The first element with the largest key, as Python's `max` picks it.
pub fn first_max_by_key<T, K: PartialOrd>(items: &[T], key: impl Fn(&T) -> K) -> Option<&T> {
    let mut best: Option<(&T, K)> = None;
    for item in items {
        let k = key(item);
        if best.as_ref().is_none_or(|(_, b)| k > *b) {
            best = Some((item, k));
        }
    }
    best.map(|(item, _)| item)
}

/// The first element with the smallest key, as Python's `min` picks it.
pub fn first_min_by_key<T, K: PartialOrd>(items: &[T], key: impl Fn(&T) -> K) -> Option<&T> {
    let mut best: Option<(&T, K)> = None;
    for item in items {
        let k = key(item);
        if best.as_ref().is_none_or(|(_, b)| k < *b) {
            best = Some((item, k));
        }
    }
    best.map(|(item, _)| item)
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn a_job_reads_the_python_client_s_json_with_defaults() {
        let job: ProbeJob =
            serde_json::from_str(r#"{"kind":"pipeline","width":1280,"height":720,"fps":60,"scale":"fast_bilinear"}"#)
                .unwrap();
        assert_eq!((job.encoder.as_str(), job.decoder.as_str()), (SOFTWARE, SOFTWARE));
        assert_eq!(job.scale, ScaleMode::FastBilinear);
        assert_eq!(job.label(), "pipeline software -> software 1280x720@60");
    }

    #[test]
    fn decoders_travel_as_pairs_and_a_missing_source_is_null() {
        let advice = Recommendation {
            decoders: vec![("h264".into(), "h264_v4l2m2m".into())],
            qualified: vec![Qualified {
                point: PlanPoint { width: 1280, height: 720, fps: 60 },
                encoder: "h264_v4l2m2m".into(),
                decoder: "h264_v4l2m2m".into(),
                realtime: 1.3,
                cores: 0.1,
                source: None,
            }],
            ..Recommendation::default()
        };
        let text = serde_json::to_string(&advice).unwrap();
        assert!(text.contains(r#""decoders":[["h264","h264_v4l2m2m"]]"#));
        assert!(text.contains(r#""source":null"#) && text.contains(r#""scale":"bicubic""#));
        assert_eq!(serde_json::from_str::<Recommendation>(&text).unwrap(), advice);
    }

    #[test]
    fn best_prefers_the_largest_at_the_rate_then_the_fastest_below_it() {
        let q = |width, height, fps| Qualified {
            point: PlanPoint { width, height, fps },
            encoder: SOFTWARE.into(),
            decoder: SOFTWARE.into(),
            realtime: 2.0,
            cores: 1.0,
            source: None,
        };
        let advice =
            Recommendation { qualified: vec![q(1280, 720, 60), q(1920, 1080, 30)], ..Recommendation::default() };
        assert_eq!(advice.best(60), Some(PlanPoint { width: 1280, height: 720, fps: 60 }));
        assert_eq!(advice.best(30), Some(PlanPoint { width: 1920, height: 1080, fps: 30 }));
        let slow = Recommendation { qualified: vec![q(854, 480, 30)], ..Recommendation::default() };
        assert_eq!(slow.best(60), Some(PlanPoint { width: 854, height: 480, fps: 30 }));
        assert_eq!(Recommendation::default().best(60), None);
    }

    #[test]
    fn ties_go_to_the_first_as_in_python() {
        let items = [(1, 'a'), (3, 'b'), (3, 'c'), (0, 'd'), (0, 'e')];
        assert_eq!(first_max_by_key(&items, |i| i.0).unwrap().1, 'b');
        assert_eq!(first_min_by_key(&items, |i| i.0).unwrap().1, 'd');
    }
}
