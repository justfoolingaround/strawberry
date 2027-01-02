use crate::{Codec, MediaTime, Rational, early};
use std::collections::BTreeSet;

/// Preserve a rational average rate when available, falling back to 30 FPS.
#[must_use]
pub fn source_rate(rate: Option<Rational>) -> Rational {
    rate.unwrap_or(Rational::new(30, 1))
}

/// Approximate a floating source rate with denominator at most 1001.
#[must_use]
pub fn average_rate(rate: f64) -> Rational {
    if !rate.is_finite() || rate <= 0.0 {
        return source_rate(None);
    }
    let mut best = Rational::new(30, 1);
    let mut error = f64::INFINITY;
    for d in 1..=1001 {
        let n = (rate * f64::from(d)).round_ties_even() as u32;
        let delta = (rate - f64::from(n) / f64::from(d)).abs();
        if n > 0 && delta < error {
            best = Rational::new(n, d);
            error = delta;
        }
    }
    best
}

/// Phase in nanoseconds multiplied by output rate numerator.
pub struct Cadence {
    scale: i128,
    interval: i128,
    next: Option<i128>,
}
impl Cadence {
    /// Begin without an anchor.
    #[must_use]
    pub fn new(rate: Rational) -> Self {
        Self { scale: i128::from(rate.num.get()), interval: 1_000_000_000 * i128::from(rate.den.get()), next: None }
    }

    /// Next due timestamp in seconds for diagnostics.
    #[must_use]
    pub fn due(&self) -> Option<f64> {
        self.next.map(|n| n as f64 / self.scale as f64 / 1e9)
    }

    /// Select by presentation time, retaining fractional phase.
    pub fn keep(&mut self, time: Option<MediaTime>) -> bool {
        let Some(t) = time else { return true };
        let t = i128::from(t.0) * self.scale;
        let mut base = t;
        if let Some(d) = self.next.filter(|d| (t - d).abs() <= 1_000_000_000 * self.scale) {
            if 4 * (t - d) < -self.interval {
                return false;
            }
            if t < d + self.interval {
                base = d;
            }
        }
        self.next = Some(base + self.interval);
        true
    }

    /// Apply seek, cadence, anchor feedback and optional live load in order.
    pub fn select(
        &mut self,
        time: Option<MediaTime>,
        start: f64,
        dropper: &mut DropAhead,
        live: Option<&mut EncodeLoad>,
    ) -> bool {
        let seconds = time.map(MediaTime::seconds);
        if early(seconds, start, false) || !self.keep(time) {
            return false;
        }
        dropper.kept(seconds);
        !live.is_some_and(EncodeLoad::skip)
    }
}

/// Live packet processing load controller. Omit for buffered sources.
#[derive(Default)]
pub struct EncodeLoad {
    busy: f64,
    lasted: f64,
    owed: f64,

    /// Share of candidates to skip.
    pub fraction: f64,

    /// Last measured utilisation.
    pub load: f64,
}
impl EncodeLoad {
    /// Record packet work and source duration, returning whether skipping switched on or off.
    pub fn record(&mut self, busy: f64, lasts: f64) -> bool {
        self.busy += busy;
        self.lasted += lasts;
        if self.lasted < 1.0 {
            return false;
        }
        self.load = self.busy / self.lasted;
        self.busy = 0.0;
        self.lasted = 0.0;
        let before = self.fraction;
        if !(0.75..=0.95).contains(&self.load) {
            self.fraction = (before + (self.load - 0.85) * 0.5).clamp(0.0, 0.75);
        }
        (before == 0.0) != (self.fraction == 0.0)
    }

    /// Spread skipped pictures evenly.
    pub fn skip(&mut self) -> bool {
        self.owed += self.fraction;
        if self.owed >= 1.0 {
            self.owed -= 1.0;
            true
        } else {
            false
        }
    }
}
fn disposable(mut data: &[u8], length: usize) -> bool {
    let mut slice = false;
    while !data.is_empty() {
        let nal;
        if length > 0 {
            let Some((prefix, rest)) = data.split_at_checked(length) else { return false };
            let size = prefix.iter().fold(0usize, |n, b| n * 256 + usize::from(*b));
            let Some(pair) = rest.split_at_checked(size) else { return false };
            (nal, data) = pair;
        } else {
            let Some(rest) = data.strip_prefix(&[0, 0, 0, 1]).or_else(|| data.strip_prefix(&[0, 0, 1])) else {
                return false;
            };
            let end = rest.windows(3).position(|w| w == [0, 0, 1]).unwrap_or(rest.len());
            // Exclude the extra zero of a four-byte start code from the previous NAL.
            let boundary = if end < rest.len() && end > 0 && rest[end - 1] == 0 { end - 1 } else { end };
            (nal, data) = rest.split_at(boundary);
            if nal.ends_with(&[0, 0]) {
                return false;
            }
        }
        if nal.len() < 2 || nal[0] & 128 != 0 {
            return false;
        }
        match nal[0] & 31 {
            1 if nal[0] & 0x60 == 0 => slice = true,
            6 | 9 | 12 => (),
            _ => return false,
        }
    }
    slice
}

/// Conservative H.264 pre-decode skip predictor.
pub struct DropAhead {
    /// Integral reduction, zero when disabled.
    pub step: i64,

    /// Confirmed skips.
    pub skipped: u64,
    period: f64,
    length: usize,
    anchor: Option<f64>,
    through: i64,
    ahead: BTreeSet<i64>,
}
impl DropAhead {
    /// Configure for a compressed input stream and optional avcC record.
    #[must_use]
    pub fn new(codec: Codec, reencode: bool, input: Rational, output: Rational, extra: &[u8]) -> Self {
        let ratio = input.value() / output.value();
        let whole = ratio.round_ties_even();
        let step = if reencode && codec == Codec::H264 && whole >= 2.0 && (whole - ratio).abs() <= 0.01 {
            whole as i64
        } else {
            0
        };
        let length = if extra.len() >= 5 && extra[0] == 1 { usize::from(extra[4] & 3) + 1 } else { 0 };
        Self { step, skipped: 0, period: 1.0 / input.value(), length, anchor: None, through: 0, ahead: BTreeSet::new() }
    }
    fn slot(&self, t: f64) -> Option<i64> {
        let s = (t - self.anchor?) / self.period;
        let n = s.round_ties_even();
        ((s - n).abs() <= 0.25).then_some(n as i64)
    }

    /// Feed back each cadence acceptance before load shedding.
    pub fn kept(&mut self, time: Option<f64>) {
        let Some(t) = time.filter(|_| self.step > 0) else { return };
        if let Some(n) = self.slot(t).filter(|n| n % self.step == 0) {
            self.through = self.through.max(n);
            self.ahead.retain(|n| *n > self.through);
        } else {
            self.anchor = Some(t);
            self.through = 0;
            self.ahead.clear();
        }
    }

    /// Observe a packet before decode, proving disposal only across contiguous slots.
    pub fn skip(&mut self, time: Option<f64>, data: &[u8]) -> bool {
        let Some(n) = time.and_then(|t| self.slot(t)).filter(|n| *n > 0 && self.step > 0) else { return false };
        if n > self.through {
            self.ahead.insert(n);
            while self.ahead.remove(&self.through.saturating_add(1)) {
                self.through += 1;
            }
        }
        if n > self.through || n % self.step == 0 || !disposable(data, self.length) {
            return false;
        }
        self.skipped += 1;
        true
    }
}
