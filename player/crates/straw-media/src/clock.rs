use crate::{Epoch, MediaTime, OpusPacket, early};
use bytes::Bytes;
use std::collections::BTreeSet;

/// Producer schedule, independent from sender pauses and slips.
pub struct Pacer {
    interval: f64,
    speed: f64,
    origin: Option<f64>,
    media: Option<f64>,
    last: f64,
    count: u64,
}
impl Pacer {
    /// Use three times real time for buffered sources.
    #[must_use]
    pub fn new(rate: f64, buffered: bool) -> Self {
        Self {
            interval: if rate > 0.0 { 1.0 / rate } else { 0.0 },
            speed: if buffered { 3.0 } else { 1.0 },
            origin: None,
            media: None,
            last: 0.0,
            count: 0,
        }
    }

    /// Advance producer schedule and return bounded sleep seconds.
    pub fn tick(&mut self, now: f64, time: Option<f64>) -> f64 {
        if self.interval == 0.0 {
            return 0.0;
        }
        let origin = *self.origin.get_or_insert(now);
        let elapsed = if let Some(t) = time {
            self.last = self.last.max(t - *self.media.get_or_insert(t));
            self.last
        } else {
            self.count += 1;
            self.count as f64 * self.interval
        };
        let delay = origin + elapsed / self.speed - now;
        if -delay > self.interval.max(0.25) {
            self.origin = Some(now);
            self.media = time;
            self.last = 0.0;
            self.count = 0;
        }
        delay.clamp(0.0, self.interval)
    }
}

/// Gate or sender outcome, to be polled again after each wait.
#[derive(Debug, PartialEq)]
pub enum Action {
    /// Source replaced.
    Stale,

    /// Await notification or this many seconds.
    Wait(f64),

    /// Held until resume.
    Paused,

    /// Gate open or send at this relative offset.
    Ready(f64),
}

/// Connection-wide sender time and per-run rendezvous.
#[derive(Default)]
pub struct Timeline {
    /// Current wall origin.
    pub origin: f64,

    /// Pause and slip generation.
    pub generation: u64,

    /// Accepted stall corrections.
    pub slips: u64,

    /// Started runs.
    pub runs: u64,

    /// Connection offset at release.
    pub run_start: f64,

    /// Shared minimum presentation time.
    pub run_base: f64,

    /// Current reader epoch.
    pub epoch: Epoch,
    held: Option<f64>,
    participants: usize,
    arrived: BTreeSet<usize>,
    first: Option<f64>,
    expires: Option<f64>,
    started: bool,
}
impl Timeline {
    /// Begin a connection with the given participating track count.
    #[must_use]
    pub fn new(now: f64, participants: usize) -> Self {
        Self { origin: now, participants, ..Self::default() }
    }

    /// Replace source without resetting connection time.
    pub fn replace(&mut self, participants: usize, expected: f64, now: f64) -> Epoch {
        self.epoch.advance();
        self.participants = participants;
        self.first = None;
        self.expires = None;
        self.arrived.clear();
        self.started = false;
        self.run_base = expected;
        self.run_start = self.now(now);
        self.epoch
    }

    /// Connection seconds.
    #[must_use]
    pub fn now(&self, counter: f64) -> f64 {
        self.held.unwrap_or(counter) - self.origin
    }

    /// Current source position.
    #[must_use]
    pub fn position(&self, counter: f64) -> f64 {
        self.run_base + (self.now(counter) - self.run_start).max(0.0)
    }

    /// Offer first timestamp once per track and recheck gate.
    pub fn arrive(&mut self, epoch: Epoch, track: usize, time: Option<f64>, now: f64) -> Action {
        if epoch.stale(self.epoch) {
            return Action::Stale;
        }
        if self.started {
            return Action::Ready(self.run_start);
        }
        let end = *self.expires.get_or_insert(now + 10.0);
        if self.arrived.insert(track)
            && let Some(t) = time
        {
            self.first = Some(self.first.map_or(t, |old| old.min(t)));
        }
        if now < end && self.arrived.len() < self.participants {
            return Action::Wait(end - now);
        }
        self.begin(now);
        Action::Ready(self.run_start)
    }

    fn begin(&mut self, now: f64) {
        self.run_start = self.now(now);
        self.run_base = self.first.take().unwrap_or(0.0);
        self.started = true;
        self.runs += 1;
    }

    /// Freeze connection time once.
    pub fn hold(&mut self, now: f64) {
        self.held.get_or_insert(now);
    }

    /// Resume and invalidate earlier stall observations.
    pub fn release(&mut self, now: f64) {
        if let Some(t) = self.held.take() {
            self.origin += now - t;
            self.generation += 1;
        }
    }

    /// Correct one sender stall per sampled generation.
    pub fn slip(&mut self, generation: u64, delay: f64) -> bool {
        if generation == self.generation && delay < -0.5 {
            self.origin -= delay;
            self.generation += 1;
            self.slips += 1;
            true
        } else {
            false
        }
    }

    /// Calculate relative presentation seconds for one item.
    #[must_use]
    pub fn relative(&self, pts: Option<f64>, delivered: u64, interval: f64) -> f64 {
        pts.map_or(delivered as f64 * interval, |t| (t - self.run_base).max(0.0))
    }

    /// Wall deadline for a run-relative offset.
    #[must_use]
    pub fn deadline(&self, rel: f64) -> f64 {
        self.origin + self.run_start + rel
    }

    /// Recheck after every sleep, including the last, before calling the sink.
    pub fn poll(&mut self, epoch: Epoch, rel: f64, now: f64) -> Action {
        if epoch.stale(self.epoch) {
            return Action::Stale;
        }
        if self.held.is_some() {
            return Action::Paused;
        }
        if !self.started {
            let Some(end) = self.expires else { return Action::Wait(10.0) };
            if now < end {
                return Action::Wait(end - now);
            }
            self.begin(now);
        }
        let generation = self.generation;
        let delay = self.deadline(rel) - now;
        if delay > 0.0 {
            return Action::Wait(delay.clamp(0.0005, 0.1));
        }
        self.slip(generation, delay);
        Action::Ready(rel)
    }
}

/// Encoder, sample rate, channels, sample format, bitrate and samples per packet.
pub const AUDIO: (&str, u32, u8, &str, u32, u32) = ("libopus", 48_000, 2, "s16", 128_000, 960);

/// Operations required after audio demux ends. Route each output through all downstream stages.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum AudioDrain {
    /// Decode delayed frames, resample and encode them.
    Decoder,
    /// Flush the resampler into the encoder.
    Resampler,
    /// Emit all remaining Opus packets.
    Encoder,
}

/// Audio drain order. Stamp packets from every step with `AudioClock::emitted`.
pub const AUDIO_DRAIN: [AudioDrain; 3] = [AudioDrain::Decoder, AudioDrain::Resampler, AudioDrain::Encoder];

/// Opus presentation clock.
#[derive(Default)]
pub struct AudioClock {
    first: Option<f64>,
    index: u64,
}
impl AudioClock {
    /// Accept a demux packet, filtering empty data, missing DTS and preroll.
    pub fn accept(&mut self, dts: Option<i64>, size: usize, pts: Option<f64>, start: f64) -> bool {
        if dts.is_none() || size == 0 || early(pts, start, true) {
            return false;
        }
        self.first.get_or_insert(pts.unwrap_or(0.0));
        true
    }

    /// Stamp every encoded output including all drain stages.
    pub fn emitted(&mut self) -> f64 {
        let t = self.first.unwrap_or(0.0) + self.index as f64 * 0.02;
        self.index += 1;
        t
    }
}

/// Untimed silence while a companion sender is active.
#[must_use]
pub fn silence(epoch: Epoch, closed: bool, alone: bool) -> Option<OpusPacket> {
    (!closed && !alone).then_some(OpusPacket {
        pts: None,
        epoch,
        duration: Some(MediaTime(20_000_000)),
        payload: Bytes::from_static(&[248, 255, 254]),
    })
}
