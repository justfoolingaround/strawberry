//! The release clock: media time mapped onto wall time, paused, moved and
//! re-anchored when the media arrives late (buffering), all from one origin so
//! audio and video leave in step.

use std::time::{Duration, Instant};

/// How late media may be before the clock waits for it instead (re-anchors).
pub const SLIP: Duration = Duration::from_millis(250);

/// Media seconds on a wall clock.
#[derive(Clone, Debug)]
pub struct Clock {
    /// Wall time at which media time `at` is due, once anchored.
    origin: Option<(Instant, f64)>,
    /// Since when the clock has stood still, for a pause or a hold.
    stopped: Option<Instant>,
    paused: bool,
    held: bool,
    /// How many times media came late and the clock waited for it.
    pub slips: u64,
}

impl Default for Clock {
    fn default() -> Self {
        Self::new()
    }
}

impl Clock {
    /// An unanchored clock: the first media item anchors it.
    #[must_use]
    pub fn new() -> Self {
        Self { origin: None, stopped: None, paused: false, held: false, slips: 0 }
    }

    /// When media time `at` is due; anchoring on the first item.
    pub fn due(&mut self, at: f64, now: Instant) -> Instant {
        let (wall, media) = *self.origin.get_or_insert((now, at));
        let offset = at - media;
        if offset >= 0.0 {
            wall + Duration::from_secs_f64(offset)
        } else {
            wall.checked_sub(Duration::from_secs_f64(-offset)).unwrap_or(wall)
        }
    }

    /// Whether an item due at `due` is so late the clock should wait for it:
    /// then the clock is moved so it is due `now`.
    pub fn catch_up(&mut self, at: f64, due: Instant, now: Instant) -> bool {
        if now.saturating_duration_since(due) > SLIP {
            self.origin = Some((now, at));
            self.slips += 1;
            return true;
        }
        false
    }

    /// The media time due now (the position), if anchored.
    #[must_use]
    pub fn position(&self, now: Instant) -> Option<f64> {
        let (wall, media) = self.origin?;
        let now = self.stopped.unwrap_or(now);
        Some(media + now.saturating_duration_since(wall).as_secs_f64())
    }

    /// Stop the clock.
    pub fn pause(&mut self, now: Instant) {
        self.paused = true;
        self.stopped.get_or_insert(now);
    }

    /// Start it again where it stopped (unless it is also held).
    pub fn resume(&mut self, now: Instant) {
        self.paused = false;
        self.restart(now);
    }

    /// Hold the clock (`true`) while the media has nowhere to go yet, or let it
    /// run again. A hold is not a pause: it is not the listener's to see.
    pub fn hold(&mut self, held: bool, now: Instant) {
        self.held = held;
        if held {
            self.stopped.get_or_insert(now);
        } else {
            self.restart(now);
        }
    }

    fn restart(&mut self, now: Instant) {
        if self.paused || self.held {
            return;
        }
        if let (Some(stopped), Some((wall, media))) = (self.stopped.take(), self.origin) {
            self.origin = Some((wall + now.saturating_duration_since(stopped), media));
        }
    }

    /// Whether it is paused.
    #[must_use]
    pub fn paused(&self) -> bool {
        self.paused
    }

    /// Whether it runs: neither paused nor held.
    #[must_use]
    pub fn running(&self) -> bool {
        self.stopped.is_none()
    }

    /// Forget the anchor (after a seek or a new track); keeps pause and hold.
    pub fn reset(&mut self) {
        self.origin = None;
        if self.stopped.is_some() {
            self.stopped = Some(Instant::now());
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn media_is_due_at_its_offset_from_the_first_item() {
        let mut clock = Clock::new();
        let t0 = Instant::now();
        assert_eq!(clock.due(10.0, t0), t0);
        assert_eq!(clock.due(10.5, t0), t0 + Duration::from_millis(500));
        assert!((clock.position(t0 + Duration::from_secs(1)).unwrap() - 11.0).abs() < 1e-9);
    }

    #[test]
    fn a_pause_holds_the_position_and_shifts_what_is_due() {
        let mut clock = Clock::new();
        let t0 = Instant::now();
        clock.due(0.0, t0);
        clock.pause(t0 + Duration::from_secs(1));
        assert!((clock.position(t0 + Duration::from_secs(5)).unwrap() - 1.0).abs() < 1e-9);
        clock.resume(t0 + Duration::from_secs(5));
        assert_eq!(clock.due(2.0, t0), t0 + Duration::from_secs(6));
    }

    #[test]
    fn late_media_moves_the_clock_instead_of_rushing() {
        let mut clock = Clock::new();
        let t0 = Instant::now();
        let due = clock.due(0.0, t0);
        let late = t0 + Duration::from_secs(1);
        let due_late = clock.due(0.04, t0);
        assert!(clock.catch_up(0.04, due_late, late));
        assert_eq!(clock.due(0.04, late), late);
        assert_eq!(clock.slips, 1);
        assert!(!clock.catch_up(0.0, due, due + Duration::from_millis(100)));
    }

    #[test]
    fn a_hold_stops_the_clock_without_pausing_it_and_outlasts_a_resume() {
        let mut clock = Clock::new();
        let t0 = Instant::now();
        clock.due(0.0, t0);
        clock.hold(true, t0 + Duration::from_secs(1));
        assert!(!clock.paused() && !clock.running());
        clock.pause(t0 + Duration::from_secs(2));
        clock.resume(t0 + Duration::from_secs(3));
        assert!(!clock.running(), "still held");
        clock.hold(false, t0 + Duration::from_secs(4));
        assert!(clock.running());
        assert_eq!(clock.due(2.0, t0), t0 + Duration::from_secs(5));
    }
}
