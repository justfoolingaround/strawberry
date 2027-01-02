use crate::{Codec, Rational, Size};

/// Normalise codec and encoder names in prefix priority order.
#[must_use]
pub fn family(name: &str) -> String {
    let lower = name.to_ascii_lowercase();
    for (key, prefixes) in [
        ("h264", &["h264", "avc", "libx264"][..]),
        ("hevc", &["h265", "hevc", "libx265"]),
        ("av1", &["av1", "libsvtav1", "libaom", "libdav1d"]),
        ("vp9", &["vp9", "libvpx-vp9"]),
        ("vp8", &["vp8", "libvpx"]),
    ] {
        if prefixes.iter().any(|p| lower.starts_with(p)) {
            return key.into();
        }
    }
    lower
}

/// Reason to bypass remux.
#[derive(Debug, PartialEq, Eq)]
pub enum Reject {
    /// Audio only.
    Disabled,
    /// Overlay requires rendering.
    Overlay,
    /// Codec differs.
    Family,
    /// Unsupported pixel format.
    Format,
    /// B-frames present.
    Reordering,
    /// Missing budget.
    NoBudget,
    /// Missing bitrate.
    UnknownRate,
    /// Budget exceeded.
    OverBudget,
    /// Resize required.
    Dimensions,
    /// Frame reduction required.
    Cadence,
    /// Backward seek failed.
    NoKey,
}

/// Source metadata and requested target.
#[derive(Clone, Copy)]
pub struct Pass<'a> {
    /// Source codec.
    pub codec: &'a str,

    /// Target codec.
    pub target: &'a str,

    /// Source pixel format.
    pub format: Option<&'a str>,

    /// Whether pictures reorder.
    pub b_frames: bool,

    /// Stream bitrate, zero if missing.
    pub bitrate: u64,

    /// Container bitrate, zero if missing.
    pub container: u64,

    /// Planned bits per second.
    pub budget: u64,

    /// Source size.
    pub input: Size,

    /// Target size.
    pub output: Size,

    /// Source FPS.
    pub rate: f64,

    /// Planned FPS.
    pub fps: f64,

    /// Overlay required.
    pub overlay: bool,

    /// Pictures enabled.
    pub pictures: bool,
}
impl Pass<'_> {
    /// Check codec, format and bit budget only.
    pub fn eligible(&self) -> Result<(), Reject> {
        let b = if self.bitrate > 0 { self.bitrate } else { self.container };
        if family(self.codec) != family(self.target) {
            Err(Reject::Family)
        } else if !matches!(self.format, Some("yuv420p" | "yuvj420p")) {
            Err(Reject::Format)
        } else if self.b_frames {
            Err(Reject::Reordering)
        } else if self.budget == 0 {
            Err(Reject::NoBudget)
        } else if b == 0 {
            Err(Reject::UnknownRate)
        } else if b > self.budget {
            Err(Reject::OverBudget)
        } else {
            Ok(())
        }
    }

    /// Propose the lowest automatic rate that fits, using the app's height budget.
    #[must_use]
    pub fn automatic(&self, auto_size: bool, auto_rate: bool) -> Option<Self> {
        if !auto_size || !auto_rate || self.rate <= 0.0 || self.input.0 > 1920 || self.input.1 > 1080 {
            return None;
        }
        let fps = [30.0, 60.0].into_iter().find(|f| self.rate <= f * 1.05)?;
        let base = match self.input.1 {
            ..=240 => 400_000,
            241..=360 => 800_000,
            361..=480 => 1_500_000,
            481..=720 => 3_500_000,
            _ => 6_000_000,
        };
        let budget = if fps > 30.0 { base * 8 / 5 } else { base };
        let plan = Self { fps, budget, output: self.input, ..*self };
        plan.eligible().ok().map(|()| plan)
    }

    /// Check all gates, lazily scanning backward-seek results (key flag, original ticks, media seconds).
    pub fn decide(
        &self,
        start: f64,
        packets: impl IntoIterator<Item = (bool, Option<i64>, Option<f64>)>,
    ) -> Result<Snap, Reject> {
        if !self.pictures {
            return Err(Reject::Disabled);
        }
        if self.overlay {
            return Err(Reject::Overlay);
        }
        self.eligible()?;
        if self.input != self.output {
            return Err(Reject::Dimensions);
        }
        if self.rate > self.fps * 1.05 {
            return Err(Reject::Cadence);
        }
        if start <= 0.0 {
            return Ok(Snap { start: 0.0, ticks: None });
        }
        packets
            .into_iter()
            .take(600)
            .find_map(|(key, ticks, t)| {
                let t = t?;
                (key && t <= start && ticks.is_some()).then_some(Snap { start: t.max(0.0), ticks })
            })
            .ok_or(Reject::NoKey)
    }
}

/// Shared remux start and exact backward video seek.
#[derive(Debug, PartialEq)]
pub struct Snap {
    /// Audio and video position.
    pub start: f64,

    /// Original keyframe timestamp, including zero.
    pub ticks: Option<i64>,
}

/// Required filter before native packet shaping.
#[must_use]
pub fn remux_filter(codec: Codec) -> Option<&'static str> {
    match codec {
        Codec::H264 => Some("h264_mp4toannexb"),
        Codec::H265 => Some("hevc_mp4toannexb"),
        _ => None,
    }
}

/// First-keyframe gate.
#[derive(Default)]
pub struct Remux(bool);
impl Remux {
    /// Accept valid packets starting with the first keyframe.
    pub fn accept(&mut self, dts: Option<i64>, size: usize, key: bool) -> bool {
        if dts.is_none() || size == 0 {
            return false;
        }
        self.0 |= key;
        self.0
    }
}

/// Container start in seconds from FFmpeg microseconds.
#[must_use]
pub fn origin(start: Option<i64>) -> f64 {
    start.unwrap_or(0) as f64 / 1e6
}

/// Preserve offsets for separate containers within thirty seconds.
#[must_use]
pub fn origins(video: f64, audio: f64) -> (f64, f64) {
    if (video - audio).abs() <= 30.0 {
        let t = video.min(audio);
        (t, t)
    } else {
        (video, audio)
    }
}

/// Packet or frame time with stream fallback.
#[must_use]
pub fn seconds(pts: Option<i64>, base: Option<Rational>, stream: Option<Rational>, start: f64) -> Option<f64> {
    let b = base.or(stream)?;
    Some(pts? as f64 * b.value() - start)
}

/// Seek target in stream ticks for snapping, microseconds otherwise.
#[must_use]
pub fn seek_ticks(start: f64, origin: f64, stream: Option<Rational>) -> i64 {
    let t = start + origin;
    stream.map_or(t * 1e6, |b| t / b.value()) as i64
}

/// Exclude timed preroll with audio packet slack and a millisecond tolerance.
#[must_use]
pub fn early(t: Option<f64>, start: f64, audio: bool) -> bool {
    let slack = if audio { 0.021 } else { 0.0 };
    start > 0.0 && t.is_some_and(|v| v < start - slack - 0.001)
}
