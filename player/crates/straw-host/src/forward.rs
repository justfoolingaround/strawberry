//! Released media to the Discord connections: the engine's sink never blocks;
//! a task stamps each item on the shared timeline and sends it on whichever
//! connection carries it now.

use std::sync::atomic::{AtomicU64, Ordering};
use std::sync::{Arc, RwLock};
use std::time::Instant;

use straw_engine::MediaSink;
use straw_media::{AccessUnit, Codec, OpusPacket};
use straw_voice::VoiceConnection;
use tokio::sync::{Notify, mpsc};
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
    /// Opus packets dropped: the queue was full, or the connection refused them.
    pub audio_dropped: AtomicU64,
    /// Items dropped as stale: released before a seek, stop or new track, not sent yet.
    pub stale: AtomicU64,
    /// Key frame requests (PLI, FIR, a newly wanting viewer) on the stream.
    pub plis: AtomicU64,
    /// The decode and encode route pictures take now, when streaming.
    pub route: std::sync::Mutex<Option<String>>,
}

enum Media {
    Video(AccessUnit),
    Audio(OpusPacket),
}

/// Released media and the flush generation it was released under.
struct Item(u64, Media);

/// The engine's sink: queues released media for the sending task.
pub struct Forward {
    tx: mpsc::Sender<Item>,
    counters: Arc<Counters>,
    generation: Arc<AtomicU64>,
    flushed: Arc<Notify>,
}

impl MediaSink for Forward {
    fn video(&mut self, unit: AccessUnit) {
        let generation = self.generation.load(Ordering::Relaxed);
        if self.tx.try_send(Item(generation, Media::Video(unit))).is_err() {
            self.counters.frames_dropped.fetch_add(1, Ordering::Relaxed);
        }
    }

    fn audio(&mut self, packet: OpusPacket) {
        let generation = self.generation.load(Ordering::Relaxed);
        if self.tx.try_send(Item(generation, Media::Audio(packet))).is_err() {
            self.counters.audio_dropped.fetch_add(1, Ordering::Relaxed);
        }
    }

    fn flush(&mut self) {
        self.generation.fetch_add(1, Ordering::Relaxed);
        self.flushed.notify_one();
    }
}

/// A sink, and the task that sends what it takes to `targets` until `cancel`.
pub fn start(targets: Arc<RwLock<Targets>>, counters: Arc<Counters>, cancel: CancellationToken) -> Forward {
    let (tx, mut rx) = mpsc::channel(QUEUE);
    let sending = Arc::clone(&counters);
    let generation = Arc::new(AtomicU64::new(0));
    let flushed = Arc::new(Notify::new());
    let (current, wake) = (Arc::clone(&generation), Arc::clone(&flushed));
    tokio::spawn(async move {
        let mut timeline = Timeline::new(Instant::now());
        let mut seen = 0;
        loop {
            let item = tokio::select! {
                () = cancel.cancelled() => break,
                () = wake.notified() => None,
                item = rx.recv() => match item { Some(item) => Some(item), None => break },
            };
            let targets = targets.read().map(|t| t.clone()).unwrap_or_default();
            let now = current.load(Ordering::Relaxed);
            if now != seen {
                seen = now;
                flush(&targets).await;
            }
            match item {
                Some(Item(released, _)) if released != now => {
                    sending.stale.fetch_add(1, Ordering::Relaxed);
                }
                Some(Item(_, media)) => send(media, &targets, &mut timeline, &sending).await,
                None => {}
            }
        }
    });
    Forward { tx, counters, generation, flushed }
}

/// Drop what the connections have queued and not sent: it is stale now.
async fn flush(targets: &Targets) {
    let video = targets.video.as_ref().map(|(connection, _)| connection);
    if let Some(audio) = &targets.audio {
        drop(audio.flush().await);
    }
    if let Some(video) = video
        && targets.audio.as_ref().is_none_or(|audio| !Arc::ptr_eq(audio, video))
    {
        drop(video.flush().await);
    }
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

async fn send(media: Media, targets: &Targets, timeline: &mut Timeline, counters: &Counters) {
    let now = Instant::now();
    match media {
        Media::Video(unit) => {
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
        Media::Audio(packet) => {
            let Some(connection) = &targets.audio else { return };
            let at = timeline.place(packet.epoch.0, packet.pts.map_or(0.0, straw_media::MediaTime::seconds), now);
            if connection.send_audio(packet.payload.to_vec(), ticks(at, AUDIO_RATE)).await.is_ok() {
                counters.audio_sent.fetch_add(1, Ordering::Relaxed);
            } else {
                counters.audio_dropped.fetch_add(1, Ordering::Relaxed);
            }
        }
    }
}

#[cfg(test)]
mod tests {
    use bytes::Bytes;
    use straw_media::{Epoch, MediaTime};

    use super::*;

    fn sound() -> OpusPacket {
        OpusPacket { pts: Some(MediaTime(0)), duration: None, epoch: Epoch(0), payload: Bytes::new() }
    }

    #[tokio::test(flavor = "multi_thread", worker_threads = 2)]
    async fn what_was_released_before_a_flush_is_not_sent_after_it() {
        let targets = Arc::new(RwLock::new(Targets::default()));
        let counters = Arc::new(Counters::default());
        let cancel = CancellationToken::new();
        let mut sink = start(Arc::clone(&targets), Arc::clone(&counters), cancel.clone());
        {
            // The sending task is held up (a slow connection) while five packets queue.
            let _held = targets.write().unwrap();
            for _ in 0..5 {
                sink.audio(sound());
            }
            // A blocking wait: the guard must not cross an await.
            std::thread::sleep(std::time::Duration::from_millis(50));
            sink.flush();
        }
        sink.audio(sound());
        tokio::time::sleep(std::time::Duration::from_millis(100)).await;
        assert_eq!(counters.stale.load(Ordering::Relaxed), 5, "the five from before the flush are dropped");
        cancel.cancel();
    }
}
