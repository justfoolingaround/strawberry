//! A controlled load to run beside an experiment: memory copied at a set rate
//! through a set working set. A working set far larger than the caches loads
//! the memory system; one that fits in the L2 cache loads only a core. Their
//! effect on a neighbour tells memory contention from CPU contention.

use std::time::{Duration, Instant};

use serde::{Deserialize, Serialize};
use straw_av::cpu_seconds;

/// Bytes copied per step: small enough to pace smoothly.
const STEP: usize = 64 * 1024;

/// One load.
#[derive(Clone, Debug, Serialize, Deserialize)]
pub struct Load {
    /// MiB copied per second across all threads; 0 for as fast as possible.
    pub rate_mib_s: f64,
    /// Bytes each thread copies between, in KiB (split into a source and a target half).
    pub working_set_kib: usize,
    /// How long to run.
    pub seconds: f64,
    /// Threads copying.
    pub threads: usize,
}

/// What a load did.
#[derive(Clone, Debug, Serialize)]
pub struct Loaded {
    /// The load.
    pub load: Load,
    /// MiB copied per second, all threads (memory traffic is about 2-3 times this:
    /// each copy reads, writes and, without write-streaming, reads the target first).
    pub copied_mib_s: f64,
    /// Cores the process used.
    pub cores: f64,
    /// Wall seconds.
    pub wall: f64,
}

/// Step sizes and offsets for a working set of `bytes`: `(half, step)`.
fn layout(bytes: usize) -> (usize, usize) {
    let half = (bytes / 2).max(1);
    (half, STEP.min(half))
}

/// One thread's share: copy `rate` bytes a second (0: flat out) until `until`.
fn copy_until(working_set: usize, rate: f64, until: Instant) -> u64 {
    let (half, step) = layout(working_set);
    let source = vec![1_u8; half];
    let mut target = vec![0_u8; half];
    let (started, mut offset, mut copied) = (Instant::now(), 0_usize, 0_u64);
    while Instant::now() < until {
        let end = (offset + step).min(half);
        target[offset..end].copy_from_slice(&source[offset..end]);
        copied += (end - offset) as u64;
        offset = if end == half { 0 } else { end };
        if rate > 0.0 {
            let due = started + Duration::from_secs_f64(copied as f64 / rate);
            let now = Instant::now();
            if due > now {
                std::thread::sleep(due - now);
            }
        }
    }
    std::hint::black_box(&target);
    copied
}

/// Run `load` and report what it achieved.
#[must_use]
pub fn run(load: &Load) -> Loaded {
    let threads = load.threads.max(1);
    let per_thread = load.rate_mib_s * 1024.0 * 1024.0 / threads as f64;
    let (started, cpu) = (Instant::now(), cpu_seconds());
    let until = started + Duration::from_secs_f64(load.seconds.max(0.0));
    let working_set = load.working_set_kib * 1024;
    let workers: Vec<_> =
        (0..threads).map(|_| std::thread::spawn(move || copy_until(working_set, per_thread, until))).collect();
    let copied: u64 = workers.into_iter().map(|worker| worker.join().unwrap_or(0)).sum();
    let wall = started.elapsed().as_secs_f64();
    let rate = |amount: f64| if wall > 0.0 { amount / wall } else { 0.0 };
    Loaded {
        load: load.clone(),
        copied_mib_s: rate(copied as f64 / (1024.0 * 1024.0)),
        cores: rate(cpu_seconds() - cpu),
        wall,
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn a_working_set_is_split_into_halves_copied_in_bounded_steps() {
        assert_eq!(layout(64 * 1024 * 1024), (32 * 1024 * 1024, STEP));
        assert_eq!(layout(32 * 1024), (16 * 1024, 16 * 1024));
        assert_eq!(layout(1), (1, 1));
    }

    #[test]
    fn a_paced_load_keeps_close_to_its_rate() {
        let done = run(&Load { rate_mib_s: 64.0, working_set_kib: 1024, seconds: 0.5, threads: 2 });
        assert!((done.copied_mib_s - 64.0).abs() < 8.0, "copied {} MiB/s", done.copied_mib_s);
        assert!(done.cores < 0.9, "a paced load should mostly sleep: {} cores", done.cores);
    }
}
