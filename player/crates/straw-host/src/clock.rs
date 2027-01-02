//! RTP timestamps for released media: one output timeline shared by audio and
//! video, so they stay in step, that runs on across tracks, seeks and pauses.
//!
//! Each item's media time maps onto the timeline through an anchor. The anchor
//! is set again when the media's epoch changes or when an item is released far
//! from where the anchor puts it (after a pause, a stall or a slow start), so
//! the timestamps follow the wall clock across gaps without stepping backwards.

use std::time::Instant;

/// How far release may drift from the anchor before it is set again, seconds.
pub const REANCHOR: f64 = 0.2;

/// Opus's RTP clock.
pub const AUDIO_RATE: f64 = 48_000.0;
/// Video's RTP clock.
pub const VIDEO_RATE: f64 = 90_000.0;

/// Maps media times to seconds on the output timeline.
#[derive(Debug)]
pub struct Timeline {
    origin: Instant,
    /// (epoch, media seconds, timeline seconds) of the current anchor.
    anchor: Option<(u64, f64, f64)>,
    /// The latest timeline time handed out, so nothing goes backwards.
    last: f64,
}

impl Timeline {
    /// A timeline starting at `origin`.
    #[must_use]
    pub fn new(origin: Instant) -> Self {
        Self { origin, anchor: None, last: 0.0 }
    }

    /// Timeline seconds for an item at `media` seconds of `epoch`, released at `now`.
    pub fn place(&mut self, epoch: u64, media: f64, now: Instant) -> f64 {
        let wall = now.saturating_duration_since(self.origin).as_secs_f64();
        let placed = match self.anchor {
            Some((e, m, t)) if e == epoch => {
                let at = t + (media - m);
                if (at - wall).abs() > REANCHOR { None } else { Some(at) }
            }
            _ => None,
        };
        let at = placed.unwrap_or_else(|| {
            let at = wall.max(self.last);
            self.anchor = Some((epoch, media, at));
            at
        });
        self.last = self.last.max(at);
        at
    }
}

/// `seconds` on a `rate` Hz RTP clock, wrapping like RTP does.
#[must_use]
pub fn ticks(seconds: f64, rate: f64) -> u32 {
    ((seconds * rate).round() as i64 as u64 & u64::from(u32::MAX)) as u32
}

#[cfg(test)]
mod tests {
    use std::time::Duration;

    use super::*;

    #[test]
    fn audio_packets_of_one_epoch_advance_exactly_960_ticks() {
        let t0 = Instant::now();
        let mut line = Timeline::new(t0);
        let stamps: Vec<u32> = (0_u32..50)
            .map(|i| {
                let media = 10.0 + f64::from(i) * 0.02;
                // Released with a little jitter around its due time.
                let jitter = Duration::from_millis(u64::from(i % 3));
                ticks(line.place(1, media, t0 + Duration::from_millis(u64::from(i) * 20) + jitter), AUDIO_RATE)
            })
            .collect();
        assert!(stamps.windows(2).all(|w| w[1].wrapping_sub(w[0]) == 960), "{stamps:?}");
    }

    #[test]
    fn a_new_track_continues_the_timeline_instead_of_restarting_it() {
        let t0 = Instant::now();
        let mut line = Timeline::new(t0);
        let end_of_first = line.place(1, 100.0, t0 + Duration::from_secs(5));
        // The next track starts at media time 0, released 40 ms later.
        let start_of_second = line.place(2, 0.0, t0 + Duration::from_millis(5040));
        assert!((start_of_second - end_of_first - 0.04).abs() < 1e-9);
    }

    #[test]
    fn a_pause_moves_the_timeline_forward_by_the_gap() {
        let t0 = Instant::now();
        let mut line = Timeline::new(t0);
        line.place(1, 0.0, t0);
        // Paused for 3 s: the next item of the same epoch comes much later.
        let after = line.place(1, 0.02, t0 + Duration::from_secs(3));
        assert!((after - 3.0).abs() < 1e-9, "{after}");
    }

    #[test]
    fn audio_and_video_of_one_moment_get_the_same_time() {
        let t0 = Instant::now();
        let mut line = Timeline::new(t0);
        let video = line.place(1, 5.0, t0 + Duration::from_millis(1));
        let audio = line.place(1, 5.0, t0 + Duration::from_millis(2));
        assert!((video - audio).abs() < 1e-12);
    }

    #[test]
    fn ticks_wrap_like_rtp() {
        assert_eq!(ticks(0.0, VIDEO_RATE), 0);
        let wrap = f64::from(u32::MAX) / VIDEO_RATE + 1.0 / VIDEO_RATE;
        assert_eq!(ticks(wrap, VIDEO_RATE), 0);
    }
}
