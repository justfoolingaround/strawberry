use std::collections::VecDeque;

/// Shortest steady gap between video packets, seconds (Python's `set_video_bitrate` floor).
pub const MIN_INTERVAL: f64 = 0.0005;
/// Longest steady gap between video packets, seconds.
pub const MAX_INTERVAL: f64 = 0.05;

/// Shortest gap between video packets in a burst, seconds: 24 Mbit/s, about what the Python
/// client's bursts reached.
const MIN_BURST_INTERVAL: f64 = 0.0004;
/// How much faster than its target bitrate video may leave. A hardware encoder's key frame
/// is some ten times its other pictures: paced near the target, each one holds up the pictures
/// after it for a visible moment.
const PACING_FACTOR: f64 = 2.5;

/// The steady packet spacing for a target video bitrate: one full [`crate::MTU`] datagram per
/// interval carries it [`PACING_FACTOR`] times over.
#[must_use]
pub fn interval_for(target: u64) -> f64 {
    let bits = (crate::MTU * 8) as f64;
    (bits / (target.max(1) as f64 * PACING_FACTOR)).clamp(MIN_INTERVAL, MAX_INTERVAL)
}

/// Datagram scheduling class.
#[derive(Clone, Copy, PartialEq, Eq)]
pub enum Media {
    /// Paced video or RTX.
    Video,
    /// Audio waits only for initial key ordering.
    Audio,
    /// Unpaced RTCP.
    Control,
}

/// FIFO scheduler. Supply monotonic seconds for every decision.
pub struct Pacer<T> {
    interval: f64,
    resync: f64,
    burst: f64,
    credit: f64,
    last: Option<f64>,
    next: f64,
    ordered: bool,
    queue: VecDeque<(f64, Media, T)>,
    /// Number of abandoned stale schedules.
    pub dropped: u64,
}
impl<T> Default for Pacer<T> {
    fn default() -> Self {
        Self::new(0.005, 0.033, 0.15)
    }
}
impl<T> Pacer<T> {
    /// Configure steady packet spacing, stale threshold and maximum credit in seconds.
    #[must_use]
    pub fn new(interval: f64, resync: f64, burst: f64) -> Self {
        Self {
            interval,
            resync,
            burst,
            credit: burst,
            last: None,
            next: 0.0,
            ordered: true,
            queue: VecDeque::new(),
            dropped: 0,
        }
    }
    /// Change the steady packet spacing (a new peak bitrate); queued packets keep their times.
    pub fn set_interval(&mut self, interval: f64) {
        self.interval = interval.clamp(MIN_INTERVAL, MAX_INTERVAL);
    }

    /// The steady packet spacing, seconds.
    #[must_use]
    pub fn interval(&self) -> f64 {
        self.interval
    }

    /// Datagrams waiting to be sent.
    #[must_use]
    pub fn len(&self) -> usize {
        self.queue.len()
    }

    /// Whether nothing is waiting.
    #[must_use]
    pub fn is_empty(&self) -> bool {
        self.queue.is_empty()
    }

    /// The next frames are the first under a new key: audio keeps its place behind queued
    /// video until a first audio packet has gone out in its turn.
    pub fn arm_order(&mut self) {
        self.ordered = true;
    }

    /// Return a packet for immediate transmission or queue it until due.
    pub fn submit(&mut self, now: f64, media: Media, packet: T) -> Option<T> {
        match media {
            Media::Control => return Some(packet),
            Media::Audio if !self.ordered || self.queue.is_empty() => {
                self.ordered = false;
                return Some(packet);
            }
            Media::Audio => self.queue.push_back((now, media, packet)),
            Media::Video => {
                if self.next < now - self.resync {
                    self.dropped += 1;
                }
                let due = now.max(self.next);
                self.credit = self.burst.min(self.credit + (due - self.last.unwrap_or(due))) - self.interval;
                self.last = Some(due);
                let burst = MIN_BURST_INTERVAL.min(self.interval).max(self.interval / 4.0);
                self.next = due + if self.credit < 0.0 { self.interval } else { burst };
                self.queue.push_back((due, media, packet));
            }
        }
        None
    }
    /// Time until the head is ready, suppressing sleeps of half a millisecond or less.
    #[must_use]
    pub fn delay(&self, now: f64) -> Option<f64> {
        let delay = self.queue.front()?.0 - now;
        Some(if delay > 0.0005 { delay } else { 0.0 })
    }
    /// Take a ready packet. An audio packet taken in its turn ends the initial ordering; an
    /// empty queue does not, since the rest of a frame may still be on its way here.
    pub fn pop(&mut self, now: f64) -> Option<T> {
        if self.delay(now)? > 0.0 {
            return None;
        }
        let (_, media, packet) = self.queue.pop_front()?;
        if media == Media::Audio {
            self.ordered = false;
        }
        Some(packet)
    }
    /// Discard queued packets on shutdown.
    pub fn clear(&mut self) {
        self.queue.clear();
    }

    /// Discard queued media and start the schedule afresh: what was queued belongs to a track
    /// or position that is no longer playing.
    /// Only what `keep` picks still goes out, such as the rest of a picture that has begun.
    pub fn flush(&mut self, mut keep: impl FnMut(Media, &T) -> bool) {
        self.queue.retain(|(_, media, packet)| keep(*media, packet));
        self.ordered = false;
        self.last = None;
        self.next = 0.0;
        self.credit = self.burst;
    }
}

/// Source clock with bounded waits and stall recovery.
pub struct Realtime {
    interval: f64,
    speed: f64,
    origin: Option<f64>,
    media: Option<f64>,
    count: u64,
    last: f64,
}
impl Realtime {
    /// Set the source frame rate and maximum playback speed.
    #[must_use]
    pub fn new(rate: f64, speed: f64) -> Self {
        Self {
            interval: if rate > 0.0 { rate.recip() } else { 0.0 },
            speed: speed.max(1.0),
            origin: None,
            media: None,
            count: 0,
            last: 0.0,
        }
    }
    /// Return seconds to sleep given monotonic time and optional media seconds.
    pub fn tick(&mut self, now: f64, pts: Option<f64>) -> f64 {
        if self.interval <= 0.0 {
            return 0.0;
        }
        let origin = *self.origin.get_or_insert(now);
        let elapsed = if let Some(p) = pts {
            self.last = self.last.max(p - *self.media.get_or_insert(p));
            self.last
        } else {
            self.count += 1;
            self.interval * self.count as f64
        };
        let delay = origin + elapsed / self.speed - now;
        if -delay > self.interval.max(0.25) {
            self.origin = Some(now);
            self.media = pts;
            self.last = 0.0;
            self.count = 0;
        }
        delay.clamp(0.0, self.interval)
    }
}

/// Commands for a single connection's pacing task.
pub enum Command<T> {
    /// Submit one datagram with its scheduling class.
    Send(Media, T),
    /// Preserve initial ordering under a fresh frame key.
    ArmOrder,
    /// Pace video for a new target bitrate, bits per second ([`interval_for`]).
    Bitrate(u64),
    /// Drop queued media ([`Pacer::flush`]): a seek, stop or new track.
    Flush,
}

impl<T> Pacer<T> {
    /// Transmit through a nonblocking callback. Closing the input discards pending packets.
    pub async fn run(mut self, mut input: tokio::sync::mpsc::Receiver<Command<T>>, mut transmit: impl FnMut(T)) {
        let origin = tokio::time::Instant::now();
        let now = || origin.elapsed().as_secs_f64();
        loop {
            if input.is_closed() && input.is_empty() {
                break;
            }
            if let Some(packet) = self.pop(now()) {
                transmit(packet);
                continue;
            }
            let command = if let Some(delay) = self.delay(now()) {
                tokio::select! {
                    command=input.recv()=>command,
                    ()=tokio::time::sleep(std::time::Duration::from_secs_f64(delay))=>continue,
                }
            } else {
                input.recv().await
            };
            let Some(first) = command else { break };
            // Submit the ready batch before draining video, preserving initial key ordering.
            let waiting = input.len();
            for item in std::iter::once(first).chain((0..waiting).filter_map(|_| input.try_recv().ok())) {
                match item {
                    Command::Send(media, packet) => {
                        if let Some(packet) = self.submit(now(), media, packet) {
                            transmit(packet);
                        }
                    }
                    Command::ArmOrder => self.arm_order(),
                    Command::Bitrate(bits) => self.set_interval(interval_for(bits)),
                    Command::Flush => self.flush(|_, _| false),
                }
            }
        }
    }
}
