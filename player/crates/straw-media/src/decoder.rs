use std::collections::HashSet;

/// V4L2 capture pool count.
pub const CAPTURE_BUFFERS: usize = 24;

/// Hardware decoder progress failure.
#[derive(Debug, PartialEq, Eq)]
pub struct DecoderStalled;

/// V4L2 timestamp correction and submission pacing in source ticks and wall seconds.
#[derive(Default)]
pub struct Decoder {
    waiting: Vec<i64>,
    offset: i128,
    discard: HashSet<i64>,
    started: Option<f64>,
    last: Option<f64>,
    made: usize,
    untimed: bool,
}
impl Decoder {
    /// Unretired source packet timestamps.
    #[must_use]
    pub fn waiting(&self) -> &[i64] {
        &self.waiting
    }

    /// Learned hardware shift.
    #[must_use]
    pub fn offset(&self) -> i128 {
        self.offset
    }

    /// Register a non-drain packet and return the nap before calling decode.
    pub fn submit(&mut self, now: f64, pts: Option<i64>, discard: bool) -> Result<f64, DecoderStalled> {
        let start = *self.started.get_or_insert(now);
        if self.waiting.len() >= 64 && now - self.last.unwrap_or(start) >= 2.0 {
            return Err(DecoderStalled);
        }
        let rate = if now > start { self.made as f64 / (now - start) } else { 0.0 };
        let nap = (self.waiting.len().saturating_sub(8) as f64 / rate.max(30.0)).min(0.05);
        self.untimed = pts.is_none();
        if let Some(t) = pts {
            self.waiting.push(t);
            if discard {
                self.discard.insert(t);
            }
        }
        Ok(nap)
    }

    /// Complete one decode or drain call. Return original frame indices with corrected times.
    pub fn batch(&mut self, now: f64, raw: &[Option<i64>]) -> Vec<(usize, Option<i64>)> {
        self.made += raw.len();
        if !raw.is_empty() {
            self.last = Some(now);
        }
        let mut newest = None;
        let mut out = Vec::new();
        for (i, t) in raw.iter().enumerate() {
            let Some(t) = *t else {
                out.push((i, None));
                continue;
            };
            let candidate = i128::from(t) - self.offset;
            let corrected = match self.waiting.iter().copied().min_by_key(|v| candidate.abs_diff(i128::from(*v))) {
                None => t,
                Some(v) if candidate.abs_diff(i128::from(v)) <= 2 => v,
                Some(_) => {
                    let first = *self.waiting.iter().min().unwrap();
                    self.offset = i128::from(t) - i128::from(first);
                    first
                }
            };
            newest = Some(corrected.max(newest.unwrap_or(corrected)));
            if !self.discard.remove(&corrected) {
                out.push((i, Some(corrected)));
            }
        }
        if let Some(max) = newest {
            self.waiting.retain(|v| *v > max);
        } else if self.untimed {
            self.waiting.push(0);
        }
        self.untimed = false;
        out
    }
}

/// Hardware recovery path. Software disables copy-out.
#[derive(Debug, PartialEq, Eq)]
pub enum DecodePath {
    /// Hardware active.
    Hardware,

    /// Threaded software awaiting random access.
    AwaitKey,

    /// Threaded software active.
    Software,
}
impl DecodePath {
    /// On failure return whether to retry this packet, or None to propagate software errors.
    pub fn failed(&mut self, key: bool) -> Option<bool> {
        if *self != Self::Hardware {
            return None;
        }
        *self = Self::AwaitKey;
        Some(self.admit(key))
    }

    /// Gate predicted packets after takeover.
    pub fn admit(&mut self, key: bool) -> bool {
        if *self == Self::AwaitKey && key {
            *self = Self::Software;
        }
        *self != Self::AwaitKey
    }
}
