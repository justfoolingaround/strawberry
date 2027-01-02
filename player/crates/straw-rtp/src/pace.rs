use std::collections::VecDeque;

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
    queue: VecDeque<(f64, T)>,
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
    /// Restore submit ordering when installing a new frame key.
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
            Media::Audio => self.queue.push_back((now, packet)),
            Media::Video => {
                if self.next < now - self.resync {
                    self.dropped += 1;
                }
                let due = now.max(self.next);
                self.credit = self.burst.min(self.credit + (due - self.last.unwrap_or(due))) - self.interval;
                self.last = Some(due);
                self.next = due + if self.credit < 0.0 { self.interval } else { 0.0002_f64.max(self.interval / 4.0) };
                self.queue.push_back((due, packet));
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
    /// Take a ready packet and release initial ordering on drain.
    pub fn pop(&mut self, now: f64) -> Option<T> {
        if self.delay(now)? > 0.0 {
            return None;
        }
        let (_, packet) = self.queue.pop_front()?;
        if self.queue.is_empty() {
            self.ordered = false;
        }
        Some(packet)
    }
    /// Discard queued packets on shutdown.
    pub fn clear(&mut self) {
        self.queue.clear();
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
                }
            }
        }
    }
}
