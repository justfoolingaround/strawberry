//! The node's real engine: for each guild, a voice connection, a Go Live
//! connection when streaming, and a straw-engine player whose released media
//! is forwarded to them with continuous RTP timestamps.

pub mod clock;
pub mod forward;
mod media;
pub mod player;
pub mod routes;

use std::sync::atomic::{AtomicU64, Ordering};
use std::sync::{Arc, Mutex, Weak};
use std::time::Instant;

use bytes::Bytes;
use futures_util::future::BoxFuture;
use straw_node::{ApiError, Engine, EngineInfo, EnginePlayer, EngineStats, EventSink};
use straw_protocol::{Codecs, Cpu, Device, GuildId, MediaInfo, Memory, ProbeRequest, StillRequest, StreamStats};

pub use player::HostPlayer;
pub use routes::Routes;

/// What `stats` reads of each live player.
struct Watched {
    guild: GuildId,
    counters: Weak<forward::Counters>,
    state: tokio::sync::watch::Receiver<straw_engine::Snapshot>,
    rate: Rate,
}

/// Pictures and bytes sent per second since the previous sample.
#[derive(Default)]
struct Rate {
    last: Option<(Instant, u64, u64)>,
}

impl Rate {
    /// Frames per second and bits per second since the last call (zero on the first).
    fn sample(&mut self, now: Instant, frames: u64, bytes: u64) -> (f64, u64) {
        let rates = self.last.map_or((0.0, 0), |(at, last_frames, last_bytes)| {
            let seconds = now.duration_since(at).as_secs_f64();
            if seconds <= 0.0 {
                return (0.0, 0);
            }
            let fps = frames.saturating_sub(last_frames) as f64 / seconds;
            (fps, (bytes.saturating_sub(last_bytes) as f64 * 8.0 / seconds) as u64)
        });
        self.last = Some((now, frames, bytes));
        rates
    }
}

/// The engine the node serves.
pub struct Host {
    media: media::Media,
    routes: Routes,
    players: Mutex<Vec<Watched>>,
    /// The process's CPU time (clock ticks) at the last `stats`, and when.
    cpu: Mutex<Option<(Instant, u64)>>,
}

impl Host {
    /// An engine using `routes`.
    #[must_use]
    pub fn new(routes: Routes) -> Self {
        Self { media: media::Media::new(), routes, players: Mutex::new(Vec::new()), cpu: Mutex::new(None) }
    }

    /// This process's share of the whole machine since the last call, 0..=1.
    fn process_load(&self, cores: u32) -> f64 {
        let (Some(ticks), Ok(mut last)) = (cpu_ticks(), self.cpu.lock()) else { return 0.0 };
        let now = Instant::now();
        let load = last.map_or(0.0, |(at, before)| {
            let wall = now.duration_since(at).as_secs_f64() * f64::from(cores);
            let busy = ticks.saturating_sub(before) as f64 / CLOCK_TICKS;
            if wall > 0.0 { (busy / wall).clamp(0.0, 1.0) } else { 0.0 }
        });
        *last = Some((now, ticks));
        load
    }
}

/// `sysconf(_SC_CLK_TCK)` on every Linux this runs on.
const CLOCK_TICKS: f64 = 100.0;

/// User plus system time of this process, in clock ticks (`/proc/self/stat` fields 14, 15).
fn cpu_ticks() -> Option<u64> {
    let stat = std::fs::read_to_string("/proc/self/stat").ok()?;
    // The command name may hold spaces: count fields from after its closing parenthesis.
    let rest = stat.rsplit_once(')')?.1;
    let mut fields = rest.split_whitespace().skip(11);
    let user: u64 = fields.next()?.parse().ok()?;
    let system: u64 = fields.next()?.parse().ok()?;
    Some(user + system)
}

impl Engine for Host {
    fn probe(&self, request: ProbeRequest) -> BoxFuture<'_, Result<MediaInfo, ApiError>> {
        Box::pin(self.media.probe(request))
    }
    fn still(&self, request: StillRequest) -> BoxFuture<'_, Result<Bytes, ApiError>> {
        Box::pin(self.media.still(request))
    }
    fn create(&self, guild: GuildId, user: &str, events: EventSink) -> Box<dyn EnginePlayer> {
        let player = HostPlayer::new(guild.clone(), user, self.routes.clone(), events);
        if let Ok(mut players) = self.players.lock() {
            players.retain(|w| w.counters.strong_count() > 0);
            players.push(Watched {
                guild,
                counters: Arc::downgrade(&player.counters),
                state: player.state(),
                rate: Rate::default(),
            });
        }
        Box::new(player)
    }

    fn info(&self) -> EngineInfo {
        EngineInfo {
            ffmpeg: straw_av::version(),
            codecs: Codecs {
                encode: Routes::encodable(),
                decode: vec!["H264".into(), "H265".into(), "VP8".into(), "VP9".into(), "AV1".into()],
            },
            device: Device { model: device_model(), route: Some(self.routes.encoder(straw_media::Codec::H264)) },
        }
    }

    fn stats(&self) -> EngineStats {
        let now = Instant::now();
        let streams = self.players.lock().map_or_else(
            |_| Vec::new(),
            |mut players| {
                players
                    .iter_mut()
                    .filter_map(|watched| {
                        let counters = watched.counters.upgrade()?;
                        let load = |c: &AtomicU64| c.load(Ordering::Relaxed);
                        let frames_sent = load(&counters.frames_sent);
                        let (fps, bitrate) = watched.rate.sample(now, frames_sent, load(&counters.video_bytes));
                        let route = counters.route.lock().ok().and_then(|r| r.clone());
                        Some(StreamStats {
                            guild_id: watched.guild.clone(),
                            frames_sent,
                            // Every picture lost between the engine and the wire, stale ones included.
                            frames_dropped: load(&counters.frames_dropped),
                            audio_sent: load(&counters.audio_sent),
                            bitrate,
                            fps,
                            // Not measured yet (straw-voice answers NACKs without counting them).
                            nacks: 0,
                            rtx: 0,
                            plis: load(&counters.plis),
                            lag_ms: 0.0,
                            slips: watched.state.borrow().slips,
                            route,
                        })
                    })
                    .collect()
            },
        );
        let cores = std::thread::available_parallelism().map_or(1, |n| u32::try_from(n.get()).unwrap_or(1));
        EngineStats {
            cpu: Cpu { cores, process_load: self.process_load(cores), per_core: Vec::new() },
            memory: Memory { rss_bytes: rss() },
            streams,
        }
    }
}

fn device_model() -> String {
    std::fs::read_to_string("/proc/device-tree/model")
        .map_or_else(|_| std::env::consts::ARCH.to_owned(), |m| m.trim_end_matches('\0').trim().to_owned())
}

fn rss() -> u64 {
    // Resident pages, second field of statm, times the usual 4 KiB page.
    std::fs::read_to_string("/proc/self/statm")
        .ok()
        .and_then(|s| s.split_whitespace().nth(1)?.parse::<u64>().ok())
        .map_or(0, |pages| pages * 4096)
}

#[cfg(test)]
mod tests {
    use std::time::Duration;

    use super::*;

    #[test]
    fn rates_are_measured_between_samples() {
        let mut rate = Rate::default();
        let start = Instant::now();
        assert_eq!(rate.sample(start, 100, 1_000_000), (0.0, 0), "nothing to compare the first with");
        let (fps, bits) = rate.sample(start + Duration::from_secs(2), 160, 2_000_000);
        assert!((fps - 30.0).abs() < 1e-9, "{fps}");
        assert_eq!(bits, 4_000_000);
    }

    #[test]
    fn the_process_s_cpu_time_is_read() {
        let before = cpu_ticks().expect("this process's times");
        let spin = Instant::now();
        let mut n = 0_u64;
        while spin.elapsed() < Duration::from_millis(100) {
            n = std::hint::black_box(n.wrapping_add(1));
        }
        assert!(cpu_ticks().unwrap() > before, "a tenth of a second of work shows");
    }
}
