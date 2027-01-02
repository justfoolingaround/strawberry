//! The node's real engine: for each guild, a voice connection, a Go Live
//! connection when streaming, and a straw-engine player whose released media
//! is forwarded to them with continuous RTP timestamps.

pub mod clock;
pub mod forward;
pub mod player;
pub mod routes;

use std::sync::{Arc, Mutex, Weak};

use straw_node::{Engine, EngineInfo, EnginePlayer, EngineStats, EventSink};
use straw_protocol::{Codecs, Cpu, Device, GuildId, Memory, StreamStats};

pub use player::HostPlayer;
pub use routes::Routes;

/// What `stats` reads of each live player.
struct Watched {
    guild: GuildId,
    counters: Weak<forward::Counters>,
    state: tokio::sync::watch::Receiver<straw_engine::Snapshot>,
    route: Option<String>,
}

/// The engine the node serves.
pub struct Host {
    routes: Routes,
    players: Mutex<Vec<Watched>>,
}

impl Host {
    /// An engine using `routes`.
    #[must_use]
    pub fn new(routes: Routes) -> Self {
        Self { routes, players: Mutex::new(Vec::new()) }
    }
}

impl Engine for Host {
    fn create(&self, guild: GuildId, user: &str, events: EventSink) -> Box<dyn EnginePlayer> {
        let player = HostPlayer::new(guild.clone(), user, self.routes.clone(), events);
        if let Ok(mut players) = self.players.lock() {
            players.retain(|w| w.counters.strong_count() > 0);
            players.push(Watched {
                guild,
                counters: Arc::downgrade(&player.counters),
                state: player.state(),
                route: Some(self.routes.encoder(straw_media::Codec::H264)),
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
        let streams = self.players.lock().map_or_else(
            |_| Vec::new(),
            |players| {
                players
                    .iter()
                    .filter_map(|watched| {
                        let counters = watched.counters.upgrade()?;
                        let load = |c: &std::sync::atomic::AtomicU64| c.load(std::sync::atomic::Ordering::Relaxed);
                        Some(StreamStats {
                            guild_id: watched.guild.clone(),
                            frames_sent: load(&counters.frames_sent),
                            frames_dropped: load(&counters.frames_dropped),
                            audio_sent: load(&counters.audio_sent),
                            bitrate: 0,
                            fps: 0.0,
                            nacks: 0,
                            rtx: 0,
                            plis: 0,
                            lag_ms: 0.0,
                            slips: watched.state.borrow().slips,
                            route: watched.route.clone(),
                        })
                    })
                    .collect()
            },
        );
        let cores = std::thread::available_parallelism().map_or(1, |n| u32::try_from(n.get()).unwrap_or(1));
        EngineStats {
            cpu: Cpu { cores, process_load: 0.0, per_core: Vec::new() },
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
