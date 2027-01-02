//! Released media to the Discord connections: the engine's sink never blocks;
//! a task stamps each item on the shared timeline and sends it on whichever
//! connection carries it now.

use std::sync::atomic::{AtomicU64, Ordering};
use std::sync::{Arc, RwLock};
use std::time::Instant;

use straw_engine::MediaSink;
use straw_media::{AccessUnit, Codec, OpusPacket};
use straw_voice::VoiceConnection;
use tokio::sync::mpsc;
use tokio_util::sync::CancellationToken;

use crate::clock::{AUDIO_RATE, Timeline, VIDEO_RATE, ticks};

/// Items waiting to be sent, at most (about a second of 30 fps video and audio).
const QUEUE: usize = 96;

/// Where media goes now.
#[derive(Clone, Default)]
pub struct Targets {
    /// The connection carrying audio.
    pub audio: Option<Arc<VoiceConnection>>,
    /// The connection carrying video, and the codec it negotiated.
    pub video: Option<(Arc<VoiceConnection>, straw_voice::Codec)>,
}

/// What was sent and dropped.
#[derive(Debug, Default)]
pub struct Counters {
    /// Pictures sent.
    pub frames_sent: AtomicU64,
    /// Pictures dropped: the queue was full, or the connection refused them.
    pub frames_dropped: AtomicU64,
    /// Opus packets sent.
    pub audio_sent: AtomicU64,
    /// Encoded video bytes sent.
    pub video_bytes: AtomicU64,
}

enum Item {
    Video(AccessUnit),
    Audio(OpusPacket),
}

/// The engine's sink: queues released media for the sending task.
pub struct Forward {
    tx: mpsc::Sender<Item>,
    counters: Arc<Counters>,
}

impl MediaSink for Forward {
    fn video(&mut self, unit: AccessUnit) {
        if self.tx.try_send(Item::Video(unit)).is_err() {
            self.counters.frames_dropped.fetch_add(1, Ordering::Relaxed);
        }
    }

    fn audio(&mut self, packet: OpusPacket) {
        drop(self.tx.try_send(Item::Audio(packet)));
    }
}

/// A sink, and the task that sends what it takes to `targets` until `cancel`.
pub fn start(targets: Arc<RwLock<Targets>>, counters: Arc<Counters>, cancel: CancellationToken) -> Forward {
    let (tx, mut rx) = mpsc::channel(QUEUE);
    let sending = Arc::clone(&counters);
    tokio::spawn(async move {
        let mut timeline = Timeline::new(Instant::now());
        loop {
            let item = tokio::select! {
                () = cancel.cancelled() => break,
                item = rx.recv() => match item { Some(item) => item, None => break },
            };
            let targets = targets.read().map(|t| t.clone()).unwrap_or_default();
            send(item, &targets, &mut timeline, &sending).await;
        }
    });
    Forward { tx, counters }
}

fn voice_codec(codec: Codec) -> Option<straw_voice::Codec> {
    use straw_voice::Codec as V;
    Some(match codec {
        Codec::H264 => V::H264,
        Codec::H265 => V::H265,
        Codec::Vp8 => V::Vp8,
        Codec::Vp9 => V::Vp9,
        Codec::Av1 => V::Av1,
        Codec::Opus => return None,
    })
}

async fn send(item: Item, targets: &Targets, timeline: &mut Timeline, counters: &Counters) {
    let now = Instant::now();
    match item {
        Item::Video(unit) => {
            let Some((connection, negotiated)) = &targets.video else { return };
            let codec = voice_codec(unit.codec);
            if codec != Some(*negotiated) {
                // A unit from before an output change; the new route follows.
                counters.frames_dropped.fetch_add(1, Ordering::Relaxed);
                return;
            }
            let at = timeline.place(unit.epoch.0, unit.pts.map_or(0.0, straw_media::MediaTime::seconds), now);
            let independent = unit.access == straw_media::Access::Independent;
            let bytes = unit.payload.len() as u64;
            match connection.send_video(unit.payload.to_vec(), *negotiated, ticks(at, VIDEO_RATE), independent).await {
                Ok(()) => {
                    counters.frames_sent.fetch_add(1, Ordering::Relaxed);
                    counters.video_bytes.fetch_add(bytes, Ordering::Relaxed);
                }
                Err(_) => {
                    counters.frames_dropped.fetch_add(1, Ordering::Relaxed);
                }
            }
        }
        Item::Audio(packet) => {
            let Some(connection) = &targets.audio else { return };
            let at = timeline.place(packet.epoch.0, packet.pts.map_or(0.0, straw_media::MediaTime::seconds), now);
            if connection.send_audio(packet.payload.to_vec(), ticks(at, AUDIO_RATE)).await.is_ok() {
                counters.audio_sent.fetch_add(1, Ordering::Relaxed);
            }
        }
    }
}
