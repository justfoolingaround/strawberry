use bytes::Bytes;
use std::collections::VecDeque;

/// Blocking retry interval in seconds.
pub const WAKE: f64 = 0.25;

/// Encoded item with one raw payload or multiple stripped NAL units.
#[derive(Clone, Debug, PartialEq)]
pub struct Entry {
    /// Presentation seconds.
    pub pts: Option<f64>,

    /// Random access point.
    pub key: bool,

    /// Encoded bytes.
    pub payload: Vec<Bytes>,
}

/// Nonblocking reader result.
#[derive(Debug, PartialEq)]
pub enum Read {
    /// Deliver this item.
    Item(Entry),

    /// Wait on shared condition.
    Wait,

    /// Reader cancelled.
    Cancelled,

    /// Stopped or drained.
    End,

    /// First producer failure after draining.
    Failed(String),
}

/// Producer decision.
#[derive(Debug, PartialEq, Eq)]
pub enum Write {
    /// Accepted.
    Stored,

    /// Retry when notified or after WAKE seconds.
    Wait,

    /// Closed to new entries.
    Closed,
}

/// Encoded history and unread queue. Protect both tracks with one condition.
pub struct Buffer {
    entries: VecDeque<Entry>,
    base: usize,
    cursor: usize,
    ahead: usize,
    behind: usize,
    blocking: bool,
    ended: bool,
    stopped: bool,
    error: Option<String>,
    samples: VecDeque<(f64, usize)>,
    made: usize,

    /// Live overflow count.
    pub dropped: usize,

    /// Last timed delivery.
    pub read_until: Option<f64>,
}
impl Buffer {
    /// Source defaults, using 50 for audio.
    #[must_use]
    pub fn new(rate: f64, buffered: bool) -> Self {
        let (ahead, behind) = if buffered { (20.0, 10.0) } else { (1.0, 0.0) };
        Self::custom(rate, ahead, behind, buffered)
    }

    /// Configure durations and overflow behaviour.
    #[must_use]
    pub fn custom(rate: f64, ahead: f64, behind: f64, blocking: bool) -> Self {
        Self {
            entries: VecDeque::new(),
            base: 0,
            cursor: 0,
            ahead: ((rate * ahead).round_ties_even() as usize).max(2),
            behind: (rate * behind).round_ties_even() as usize,
            blocking,
            ended: false,
            stopped: false,
            error: None,
            samples: VecDeque::new(),
            made: 0,
            dropped: 0,
            read_until: None,
        }
    }

    /// Soft unread and history capacities.
    #[must_use]
    pub fn limits(&self) -> (usize, usize) {
        (self.ahead, self.behind)
    }

    /// Absolute oldest and next reader indices.
    #[must_use]
    pub fn indices(&self) -> (usize, usize) {
        (self.base, self.cursor)
    }

    /// Unread entries.
    #[must_use]
    pub fn unread(&self) -> usize {
        self.entries.len() - (self.cursor - self.base)
    }

    /// Capacity including temporary starvation allowance for an active peer.
    #[must_use]
    pub fn room(&self, peer: Option<&Self>) -> bool {
        self.unread() < self.ahead
            || self.blocking
                && self.unread() < self.ahead.saturating_mul(4)
                && peer.is_some_and(|p| !p.ended && !p.stopped && p.unread() == 0)
    }

    /// Producer completion, independent of reader EOF.
    #[must_use]
    pub fn complete(&self, peer: Option<&Self>) -> bool {
        self.ended || self.stopped || self.blocking && !self.room(peer)
    }
    fn trim(&mut self) {
        while self.cursor - self.base > self.behind {
            self.entries.pop_front();
            self.base += 1;
        }
    }

    /// Attempt a write, leaving ownership with caller for retries.
    pub fn put(&mut self, entry: &Entry, now: f64, peer: Option<&Self>) -> Write {
        if self.stopped || self.ended {
            return Write::Closed;
        }
        if !self.room(peer) {
            if self.blocking {
                return Write::Wait;
            }
            self.entries.remove(self.cursor - self.base);
            self.dropped += 1;
        }
        self.made += entry.payload.iter().map(Bytes::len).sum::<usize>();
        self.samples.push_back((now, self.made));
        while self.samples.front().is_some_and(|s| now - s.0 > 3.0) {
            self.samples.pop_front();
        }
        self.entries.push_back(entry.clone());
        self.trim();
        Write::Stored
    }

    /// End normally or remember the first failure.
    pub fn end(&mut self, error: Option<String>) {
        self.ended = true;
        if self.error.is_none() {
            self.error = error;
        }
    }

    /// Terminate immediately.
    pub fn stop(&mut self) {
        self.stopped = true;
    }

    /// Attempt a read, checking cancellation before advancing.
    pub fn get(&mut self, cancelled: bool) -> Read {
        if self.stopped {
            return Read::End;
        }
        if cancelled {
            return Read::Cancelled;
        }
        if let Some(e) = self.entries.get(self.cursor - self.base).cloned() {
            self.cursor += 1;
            self.read_until = e.pts.or(self.read_until);
            self.trim();
            Read::Item(e)
        } else if let Some(e) = &self.error {
            Read::Failed(e.clone())
        } else if self.ended {
            Read::End
        } else {
            Read::Wait
        }
    }

    /// Unread byte count, recent bytes per second and newest entry time.
    #[must_use]
    pub fn stats(&self, now: f64) -> (usize, f64, Option<f64>) {
        let bytes = self.entries.iter().skip(self.cursor - self.base).flat_map(|e| &e.payload).map(Bytes::len).sum();
        let rate = match (self.samples.front(), self.samples.back()) {
            (Some(&(t, b)), Some(&(end, last))) => (last - b) as f64 / (end - t).max(0.001).max(now - t),
            _ => 0.0,
        };
        (bytes, rate, self.entries.back().and_then(|e| e.pts))
    }
    fn holds(&self, i: usize) -> bool {
        (self.base..self.base + self.entries.len()).contains(&i)
    }
}

/// Paired state for one source. Supply only tracks being sent.
pub struct Buffers {
    /// Main track, normally video.
    pub video: Buffer,

    /// Optional audio peer.
    pub audio: Option<Buffer>,
}

/// Absolute positions planned under the source lock.
#[derive(Clone, Copy, Debug, PartialEq)]
pub struct Landing {
    video: usize,
    audio: Option<usize>,

    /// Actual shared start.
    pub pts: f64,
}
impl Buffers {
    /// Build the participating video and optional audio buffers together.
    #[must_use]
    pub fn new(fps: f64, buffered: bool, audio: bool) -> Self {
        Self { video: Buffer::new(fps, buffered), audio: audio.then(|| Buffer::new(50.0, buffered)) }
    }

    /// Inspect audio starvation while writing video under one exclusive borrow.
    pub fn put_video(&mut self, entry: &Entry, now: f64) -> Write {
        self.video.put(entry, now, self.audio.as_ref())
    }

    /// Inspect video starvation while writing audio under one exclusive borrow.
    pub fn put_audio(&mut self, entry: &Entry, now: f64) -> Write {
        self.audio.as_mut().map_or(Write::Closed, |audio| audio.put(entry, now, Some(&self.video)))
    }

    /// Combine completion across shared or independent producers.
    #[must_use]
    pub fn complete(&self, separate: bool) -> bool {
        let v = self.video.complete(self.audio.as_ref());
        self.audio.as_ref().map_or(v, |a| {
            let done = a.complete(Some(&self.video));
            if separate { v && done } else { v || done }
        })
    }

    /// Totals and earliest known end time.
    #[must_use]
    pub fn stats(&self, now: f64) -> (usize, f64, Option<f64>) {
        let (video_bytes, video_rate, video_time) = self.video.stats(now);
        let Some(a) = &self.audio else { return (video_bytes, video_rate, video_time) };
        let (b, s, u) = a.stats(now);
        (video_bytes + b, video_rate + s, video_time.into_iter().chain(u).min_by(f64::total_cmp))
    }

    /// Find the nearest retained key and align audio.
    #[must_use]
    pub fn plan(&self, target: f64) -> Option<Landing> {
        let (i, pts, _) = self
            .video
            .entries
            .iter()
            .enumerate()
            .filter_map(|(i, e)| {
                let t = e.pts?;
                let d = (t - target).abs();
                (e.key && d <= 1.5).then_some((i, t, d + if t > target { 1e-6 } else { 0.0 }))
            })
            .min_by(|a, b| a.2.total_cmp(&b.2))?;
        let audio = if let Some(a) = &self.audio {
            Some(a.base + a.entries.iter().position(|e| e.pts.is_some_and(|t| t >= pts - 0.001))?)
        } else {
            None
        };
        Some(Landing { video: self.video.base + i, audio, pts })
    }

    /// Revalidate both indices before moving either reader.
    pub fn apply(&mut self, l: Landing) -> bool {
        if !self.video.holds(l.video) {
            return false;
        }
        match (&mut self.audio, l.audio) {
            (Some(a), Some(i)) if a.holds(i) => a.cursor = i,
            (None, None) => (),
            _ => return false,
        }
        self.video.cursor = l.video;
        true
    }

    /// End both producers on a shared failure.
    pub fn fail(&mut self, error: &str) {
        self.video.end(Some(error.into()));
        if let Some(a) = &mut self.audio {
            a.end(Some(error.into()));
        }
    }
}

/// Position change outcome.
#[derive(Debug, PartialEq)]
pub enum Seek {
    /// Move completed at shared time.
    Applied(f64),

    /// Await reader release.
    Pending,

    /// Open a new demuxer at requested time.
    Reopen(f64),
}

/// Reader ownership and pending seek, retained on the original source during replacement.
#[derive(Default)]
pub struct Readers {
    holders: usize,
    pending: Option<(Landing, f64, f64)>,
}
impl Readers {
    /// Acquire one reader.
    pub fn acquire(&mut self) {
        self.holders += 1;
    }

    /// Release and attempt any waiting seek.
    pub fn release(&mut self, b: &mut Buffers, now: f64) -> Option<Seek> {
        self.holders -= 1;
        self.poll(b, now)
    }

    /// Clamp and schedule a buffered seek.
    pub fn seek(&mut self, b: &mut Buffers, target: f64, duration: Option<f64>, now: f64) -> Seek {
        let t = target.min(duration.unwrap_or(f64::INFINITY) - 1.0).max(0.0);
        self.pending = b.plan(t).map(|l| (l, t, now + 3.0));
        self.poll(b, now).unwrap_or(Seek::Reopen(t))
    }

    /// Recheck at release or timeout.
    pub fn poll(&mut self, b: &mut Buffers, now: f64) -> Option<Seek> {
        let (l, t, deadline) = self.pending?;
        if now < deadline && self.holders > 0 {
            return Some(Seek::Pending);
        }
        self.pending = None;
        Some(if now < deadline && b.apply(l) { Seek::Applied(l.pts) } else { Seek::Reopen(t) })
    }
}
