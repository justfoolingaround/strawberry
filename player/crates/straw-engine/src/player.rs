//! One player: the current track read ahead by a [`Producer`], its media
//! released on the [`Clock`] to a [`MediaSink`], commands applied between
//! releases. Stalls, seeks, replacements and output changes restart the
//! producer under a new epoch, so nothing from before can be sent after.

use std::collections::VecDeque;
use std::time::{Duration, Instant};

use straw_media::{Access, AccessUnit, Epoch, OpusPacket};
use tokio::sync::{mpsc, oneshot, watch};
use tokio_util::sync::CancellationToken;

use crate::captions::Subtitles;
use crate::clock::Clock;
use crate::produce::{Feeds, Media, Opened, Preview, Producer, TEARDOWN, start};
use crate::spec::{Output, TrackSpec};

/// Pictures held between the producer and the clock, at most (8 s at 30 fps).
const VIDEO_QUEUE: usize = 240;
/// Opus packets held between the producer and the clock, at most (8 s).
const AUDIO_QUEUE: usize = 400;
/// How long a track may take to open before it fails.
const OPEN_DEADLINE: Duration = Duration::from_secs(30);
/// How long without a release (while playing) before a track counts as stuck.
const STUCK: Duration = Duration::from_secs(10);
/// How long the rate media arrives at is measured over.
const RATE_WINDOW: Duration = Duration::from_secs(1);
/// How far past the last release the position may run while the next media is missing, seconds
/// (about a picture at 24 fps).
const AHEAD: f64 = 0.05;
/// How often the state is published even without change.
const TICK: Duration = Duration::from_millis(250);

/// Where the released media goes (the voice or stream connection).
pub trait MediaSink: Send + 'static {
    /// An encoded picture, due now.
    fn video(&mut self, unit: AccessUnit);
    /// An Opus packet, due now.
    fn audio(&mut self, packet: OpusPacket);
    /// What was released and not sent yet is stale: the track was replaced or stopped, or it
    /// moved (seek, new output, stall). Not called when a track plays to its end.
    fn flush(&mut self) {}
}

/// Why a track ended.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum EndReason {
    /// It played to the end.
    Finished,
    /// It could not be opened or read.
    LoadFailed,
    /// It was stopped.
    Stopped,
    /// Another track took its place.
    Replaced,
    /// The player closed.
    Cleanup,
}

/// What a player reports.
#[derive(Clone, Debug, PartialEq)]
pub enum Event {
    /// The track's first media went out.
    Start(String),
    /// The track ended.
    End(String, EndReason),
    /// The track failed; the message is safe to show (no addresses).
    Exception(String, String),
    /// Nothing went out for this long while playing.
    Stuck(String, Duration),
    /// The track plays without its subtitles; the message says why.
    SubtitlesFailed(String, String),
}

/// The player's state, for `playerUpdate` (its flags are the protocol's).
#[allow(clippy::struct_excessive_bools)]
#[derive(Clone, Debug, Default, PartialEq)]
pub struct Snapshot {
    /// The current track's id.
    pub track: Option<String>,
    /// Seconds into the track.
    pub position: f64,
    /// Its duration, when known.
    pub duration: Option<f64>,
    /// Whether the clock is stopped.
    pub paused: bool,
    /// Whether any of its media went out yet.
    pub started: bool,
    /// Whether a seek is waiting for its first media.
    pub seeking: bool,
    /// Whether it can be sought.
    pub seekable: bool,
    /// Whether the stall picture is showing.
    pub stalled: bool,
    /// Whether the last track played to its end.
    pub finished: bool,
    /// How far ahead media is ready, in track seconds.
    pub buffered_until: Option<f64>,
    /// Encoded bytes ready and not sent, and how fast they arrive (bytes a second).
    pub buffer_bytes: Option<(u64, f64)>,
    /// Whether waiting would bring no more: the media ended or failed, or there is no more room.
    pub buffer_complete: bool,
    /// Times the clock waited for late media.
    pub slips: u64,
}

/// What a player is told.
#[derive(Debug)]
pub enum Command {
    /// Play this track, replacing any.
    Play(TrackSpec),
    /// Stop the track.
    Stop,
    /// Move to this position.
    Seek(f64),
    /// Stop (`true`) or start the clock.
    Pause(bool),
    /// Release nothing (`true`) until the media has somewhere to go, then
    /// start from where the track stands. Not reported as a pause.
    Hold(bool),
    /// Show this picture instead until `Stall(None)`, keeping the position.
    Stall(Option<TrackSpec>),
    /// Encode differently from now on.
    Output(Output),
    /// Encode differently from the next track on, leaving the current one alone (a `Play` or
    /// `Stop` follows, so reopening it now would be wasted).
    Prepare(Output),
    /// Code the next picture as a key frame (a viewer is missing one).
    Keyframe,
    /// Open the track again where it is.
    Refresh,
    /// Draw these subtitles from now on, or none.
    Subtitles(Option<Subtitles>),
    /// Reply with the state once every command sent before this one is applied.
    Sync(oneshot::Sender<Snapshot>),
}

/// A running player.
pub struct PlayerHandle {
    /// Commands in.
    pub commands: mpsc::Sender<Command>,
    /// The latest state.
    pub state: watch::Receiver<Snapshot>,
    preview: Preview,
    task: tokio::task::JoinHandle<()>,
}

impl PlayerHandle {
    /// The latest picture sent, as a JPEG at most `max_width` wide; `None`
    /// before the first picture. Encodes on the caller's thread (use
    /// `spawn_blocking` from async code).
    #[must_use]
    pub fn preview_jpeg(&self, max_width: i32) -> Option<Vec<u8>> {
        let picture = self.preview.lock().ok()?.as_ref()?.reference().ok()?;
        straw_av::still::jpeg(&picture, max_width, 5).ok()
    }

    /// Wait for the player to finish after its token was cancelled.
    pub async fn join(self) {
        drop(self.task.await);
    }
}

/// Start a player sending to `sink`; it runs until `cancel`.
#[must_use]
pub fn spawn(
    output: Output,
    sink: Box<dyn MediaSink>,
    events: mpsc::UnboundedSender<Event>,
    cancel: CancellationToken,
) -> PlayerHandle {
    let (commands, rx) = mpsc::channel(32);
    let (publish, state) = watch::channel(Snapshot::default());
    let preview = Preview::default();
    let player = Player {
        output,
        sink,
        events,
        publish,
        current: None,
        saved: None,
        clock: Clock::new(),
        epoch: Epoch(0),
        finished: false,
        preview: Preview::clone(&preview),
        retired: Vec::new(),
    };
    let task = tokio::spawn(player.run(rx, cancel));
    PlayerHandle { commands, state, preview, task }
}

/// Encoded media, as the buffer counts it.
trait Payload {
    fn bytes(&self) -> u64;
}

impl Payload for AccessUnit {
    fn bytes(&self) -> u64 {
        self.payload.len() as u64
    }
}

impl Payload for OpusPacket {
    fn bytes(&self) -> u64 {
        self.payload.len() as u64
    }
}

/// How fast a track's media arrives.
struct Arrivals {
    total: u64,
    /// When the rate was last measured, and the total then.
    since: (Instant, u64),
    /// Bytes a second, smoothed.
    rate: f64,
}

impl Arrivals {
    fn new(now: Instant) -> Self {
        Self { total: 0, since: (now, 0), rate: 0.0 }
    }

    fn measure(&mut self, now: Instant) {
        let (at, before) = self.since;
        let elapsed = now.saturating_duration_since(at);
        if elapsed >= RATE_WINDOW {
            self.rate = f64::midpoint(self.rate, (self.total - before) as f64 / elapsed.as_secs_f64());
            self.since = (now, self.total);
        }
    }
}

/// One feed of the current track: what came, and whether it ended.
struct Feed<T> {
    rx: Option<mpsc::Receiver<Media<T>>>,
    queue: VecDeque<T>,
    /// The size of what is queued.
    bytes: u64,
    ended: Option<Result<(), String>>,
    cap: usize,
}

impl<T: Payload> Feed<T> {
    fn new(rx: mpsc::Receiver<Media<T>>, cap: usize) -> Self {
        Self { rx: Some(rx), queue: VecDeque::new(), bytes: 0, ended: None, cap }
    }

    /// Whether it should take more: not ended, and room left.
    fn wants(&self) -> bool {
        self.ended.is_none() && self.queue.len() < self.cap
    }

    fn full(&self) -> bool {
        self.queue.len() >= self.cap
    }

    /// Queue what came if it is `fresh`, or note the end; the bytes it added.
    fn take(&mut self, media: Option<Media<T>>, fresh: impl FnOnce(&T) -> bool) -> u64 {
        match media {
            Some(Media::Item(item)) if fresh(&item) => {
                let bytes = item.bytes();
                self.bytes += bytes;
                self.queue.push_back(item);
                return bytes;
            }
            Some(Media::Item(_)) => {}
            Some(Media::End(result)) => self.end(result),
            None => self.end(Ok(())),
        }
        0
    }

    fn pop(&mut self) -> Option<T> {
        let item = self.queue.pop_front()?;
        self.bytes -= item.bytes();
        Some(item)
    }

    fn end(&mut self, result: Result<(), String>) {
        self.ended.get_or_insert(result);
        self.rx = None;
    }
}

#[allow(clippy::struct_excessive_bools)]
struct Current {
    spec: TrackSpec,
    epoch: Epoch,
    producer: Option<Producer>,
    opened_rx: Option<oneshot::Receiver<Result<Opened, String>>>,
    opened: Option<Opened>,
    opening_since: Instant,
    video: Feed<AccessUnit>,
    audio: Feed<OpusPacket>,
    arrivals: Arrivals,
    /// Pictures are dropped until the next key frame: the viewer just saw another stream.
    rekey: bool,
    /// Why the track as a whole failed (it could not open, or it timed out opening).
    failed: Option<String>,
    started: bool,
    seeking: bool,
    position: f64,
    last_release: Instant,
    stuck: bool,
    stall: bool,
}

impl Current {
    /// Whether both feeds ended (or the track failed as a whole).
    fn ended(&self) -> bool {
        self.failed.is_some() || (self.video.ended.is_some() && self.audio.ended.is_some())
    }

    /// The track's result: the first failure, else clean.
    fn result(&self) -> Result<(), String> {
        if let Some(message) = &self.failed {
            return Err(message.clone());
        }
        for ended in [&self.video.ended, &self.audio.ended] {
            if let Some(Err(message)) = ended {
                return Err(message.clone());
            }
        }
        Ok(())
    }

    fn drained(&self) -> bool {
        self.ended() && (self.failed.is_some() || (self.video.queue.is_empty() && self.audio.queue.is_empty()))
    }

    fn head(&self) -> Option<f64> {
        let video = self.video.queue.front().and_then(|u| u.pts).map(straw_media::MediaTime::seconds);
        let audio = self.audio.queue.front().and_then(|p| p.pts).map(straw_media::MediaTime::seconds);
        match (video, audio) {
            (Some(v), Some(a)) => Some(v.min(a)),
            (v, a) => v.or(a),
        }
    }

    /// Whether the clock may run: open, and every feed still producing has an item queued.
    /// Feeds are taken independently, so a full one never keeps the other out; only when one
    /// demuxer makes both does a full feed let the clock go on without the other (else the
    /// demuxer, blocked on the full one, would never make the missing one).
    fn ready(&self) -> bool {
        if self.failed.is_some() {
            return true;
        }
        let Some(opened) = &self.opened else { return false };
        let stuck = |other: bool| opened.interleaved && other;
        let video = self.video.ended.is_some() || !self.video.queue.is_empty() || stuck(self.audio.full());
        let audio = self.audio.ended.is_some() || !self.audio.queue.is_empty() || stuck(self.video.full());
        video && audio
    }

    /// Whether waiting would bring no more: failed, or each feed has ended or is full (when one
    /// demuxer makes both, a full feed holds the other up too). A still picture never waits.
    fn complete(&self) -> bool {
        if self.failed.is_some() || self.spec.image {
            return true;
        }
        let Some(opened) = &self.opened else { return false };
        let video = self.video.ended.is_some() || self.video.full();
        let audio = self.audio.ended.is_some() || self.audio.full();
        video && audio || opened.interleaved && (self.video.full() || self.audio.full())
    }

    /// How far playback could go now without waiting: the end of the shortest feed still being
    /// made, or of what is left once both have ended.
    fn buffered_until(&self) -> Option<f64> {
        self.opened.as_ref()?;
        let video = self.video.queue.back().and_then(|u| u.pts).map(straw_media::MediaTime::seconds);
        let audio = self.audio.queue.back().and_then(|p| p.pts).map(straw_media::MediaTime::seconds);
        let until = match (self.video.ended.is_some(), self.audio.ended.is_some()) {
            (false, false) => video.zip(audio).map(|(v, a)| v.min(a)),
            (false, true) => video,
            (true, false) => audio,
            (true, true) => video.into_iter().chain(audio).reduce(f64::max),
        };
        Some(until.map_or(self.position, |until| until.max(self.position)))
    }

    fn take_video(&mut self, media: Option<Media<AccessUnit>>) {
        let (epoch, rekey) = (self.epoch, self.rekey);
        let wanted = |u: &AccessUnit| u.epoch == epoch && (!rekey || u.access == Access::Independent);
        let bytes = self.video.take(media, wanted);
        self.rekey &= self.video.queue.is_empty();
        self.arrivals.total += bytes;
    }

    fn take_audio(&mut self, media: Option<Media<OpusPacket>>) {
        let epoch = self.epoch;
        self.arrivals.total += self.audio.take(media, |p| p.epoch == epoch);
    }

    fn keyframe(&self) {
        if let Some(producer) = &self.producer {
            producer.keyframe();
        }
    }

    /// Carry on after another stream was shown: from a key frame, as the viewer's decoder has
    /// nothing else to start from.
    fn carry_on(&mut self) {
        while self.video.queue.front().is_some_and(|u| u.access != Access::Independent) {
            drop(self.video.pop());
        }
        if self.video.queue.is_empty() {
            self.rekey = true;
            self.keyframe();
        }
        self.last_release = Instant::now();
        self.stuck = false;
    }

    /// Whether the track has turned out not to be seekable (unknown while it opens).
    fn unseekable(&self) -> bool {
        self.opened.as_ref().is_some_and(|o| !o.seekable)
    }
}

struct Player {
    output: Output,
    sink: Box<dyn MediaSink>,
    events: mpsc::UnboundedSender<Event>,
    publish: watch::Sender<Snapshot>,
    current: Option<Current>,
    /// The track a stall put aside. It goes on reading, so there is something to go back to.
    saved: Option<Current>,
    clock: Clock,
    epoch: Epoch,
    finished: bool,
    preview: Preview,
    /// Stopped producers whose workers may still be running; the next track waits for them.
    retired: Vec<Producer>,
}

impl Player {
    async fn run(mut self, mut commands: mpsc::Receiver<Command>, cancel: CancellationToken) {
        let mut tick = tokio::time::interval(TICK);
        loop {
            let wake = self.next_wake();
            let current = self.current.as_mut();
            let (want_video, want_audio) =
                current.as_ref().map_or((false, false), |c| (c.video.wants(), c.audio.wants()));
            let (video, audio, opened) = match current {
                Some(c) => (c.video.rx.as_mut(), c.audio.rx.as_mut(), c.opened_rx.as_mut()),
                None => (None, None, None),
            };
            let saved = self.saved.as_mut();
            let (fill_video, fill_audio) =
                saved.as_ref().map_or((false, false), |c| (c.video.wants(), c.audio.wants()));
            let (saved_video, saved_audio, saved_opened) = match saved {
                Some(c) => (c.video.rx.as_mut(), c.audio.rx.as_mut(), c.opened_rx.as_mut()),
                None => (None, None, None),
            };
            tokio::select! {
                () = cancel.cancelled() => break,
                command = commands.recv() => match command {
                    Some(command) => self.apply(command),
                    None => break,
                },
                opened = once(opened) => on_opened(self.current.as_mut(), opened, &self.events),
                media = recv(video), if want_video => if let Some(c) = &mut self.current { c.take_video(media) },
                media = recv(audio), if want_audio => if let Some(c) = &mut self.current { c.take_audio(media) },
                opened = once(saved_opened) => on_opened(self.saved.as_mut(), opened, &self.events),
                media = recv(saved_video), if fill_video => if let Some(c) = &mut self.saved { c.take_video(media) },
                media = recv(saved_audio), if fill_audio => if let Some(c) = &mut self.saved { c.take_audio(media) },
                () = sleep_until(wake) => self.release(),
                _ = tick.tick() => self.tick(),
            }
            self.publish_state();
        }
        self.end_saved(EndReason::Cleanup);
        self.end_current(EndReason::Cleanup);
        // The workers end before the player says it has: nothing of it outlives `join`.
        let retired = std::mem::take(&mut self.retired);
        drop(
            tokio::task::spawn_blocking(move || {
                for producer in retired {
                    if !producer.join(TEARDOWN) {
                        tracing::warn!("a track's workers were still running {TEARDOWN:?} after the player closed");
                    }
                }
            })
            .await,
        );
    }

    fn next_wake(&mut self) -> Option<tokio::time::Instant> {
        let current = self.current.as_ref()?;
        if current.failed.is_some() {
            // A track that cannot play says so at once, paused or held or not.
            return Some(tokio::time::Instant::now());
        }
        if !self.clock.running() || !current.ready() {
            return None;
        }
        let Some(at) = current.head() else {
            return current.drained().then(tokio::time::Instant::now);
        };
        Some(tokio::time::Instant::from_std(self.clock.due(at, Instant::now())))
    }

    fn release(&mut self) {
        let now = Instant::now();
        let Some(current) = self.current.as_mut() else { return };
        while let Some(at) = current.head() {
            let due = self.clock.due(at, now);
            if due > now {
                break;
            }
            self.clock.catch_up(at, due, now);
            let video_first = match (current.video.queue.front(), current.audio.queue.front()) {
                (Some(v), Some(a)) => {
                    v.pts.map(straw_media::MediaTime::seconds) <= a.pts.map(straw_media::MediaTime::seconds)
                }
                (Some(_), None) => true,
                _ => false,
            };
            if video_first {
                self.sink.video(current.video.pop().expect("checked"));
            } else if let Some(packet) = current.audio.pop() {
                self.sink.audio(packet);
            }
            current.position = at;
            current.last_release = now;
            current.seeking = false;
            current.stuck = false;
            if !current.started {
                current.started = true;
                if !current.stall {
                    drop(self.events.send(Event::Start(current.spec.id.clone())));
                }
            }
        }
        if self.current.as_ref().is_some_and(Current::drained) {
            self.finish();
        }
    }

    fn finish(&mut self) {
        let Some(mut current) = self.current.take() else { return };
        let mut result = current.result();
        self.retire(current.producer.take());
        if current.spec.looped && result.is_ok() {
            if current.started {
                let mut spec = current.spec;
                spec.start = 0.0;
                self.open(spec, current.stall);
                return;
            }
            // Played to its end without sending anything: looping would spin.
            result = Err("the track ended without anything to send".into());
        }
        let id = current.spec.id.clone();
        match result {
            Ok(()) => {
                self.finished = true;
                drop(self.events.send(Event::End(id, EndReason::Finished)));
            }
            Err(message) => {
                drop(self.events.send(Event::Exception(id.clone(), message)));
                drop(self.events.send(Event::End(id, EndReason::LoadFailed)));
            }
        }
    }

    /// Stop a producer and keep it until its workers are gone (the next open waits for them).
    fn retire(&mut self, producer: Option<Producer>) {
        self.retired.retain(|p| !p.finished());
        if let Some(producer) = producer {
            producer.stop();
            self.retired.push(producer);
        }
    }

    fn open(&mut self, spec: TrackSpec, stall: bool) {
        self.epoch.advance();
        self.clock.reset();
        // The previous track's picture is not this one's preview.
        if let Ok(mut preview) = self.preview.lock() {
            *preview = None;
        }
        let seeking = spec.start > 0.0;
        let previous = std::mem::take(&mut self.retired);
        let (producer, Feeds { video, audio, opened }) =
            start(&spec, &self.output, self.epoch, &self.preview, previous);
        tracing::info!(track = %spec.redacted(), start = spec.start, stall, "opening a track");
        let position = spec.start;
        let now = Instant::now();
        self.current = Some(Current {
            spec,
            epoch: self.epoch,
            producer: Some(producer),
            opened_rx: Some(opened),
            opened: None,
            opening_since: now,
            video: Feed::new(video, VIDEO_QUEUE),
            audio: Feed::new(audio, AUDIO_QUEUE),
            arrivals: Arrivals::new(now),
            rekey: false,
            failed: None,
            started: false,
            seeking,
            position,
            last_release: now,
            stuck: false,
            stall,
        });
        self.finished = false;
    }

    /// End the track a stall picture stands in for: it ends once, as if it were playing.
    fn end_saved(&mut self, reason: EndReason) {
        if let Some(mut saved) = self.saved.take() {
            self.retire(saved.producer.take());
            drop(self.events.send(Event::End(saved.spec.id, reason)));
        }
    }

    fn end_current(&mut self, reason: EndReason) {
        if let Some(mut current) = self.current.take() {
            self.retire(current.producer.take());
            self.sink.flush();
            if !current.stall {
                drop(self.events.send(Event::End(current.spec.id, reason)));
            }
        }
    }

    fn restart_at(&mut self, position: f64) {
        let Some(mut current) = self.current.take() else { return };
        let stall = current.stall;
        self.retire(current.producer.take());
        self.sink.flush();
        let mut spec = current.spec;
        spec.start = if spec.live { 0.0 } else { position.max(0.0) };
        self.open(spec, stall);
    }

    fn apply(&mut self, command: Command) {
        match command {
            Command::Play(spec) => {
                self.end_saved(EndReason::Replaced);
                self.end_current(EndReason::Replaced);
                self.open(spec, false);
            }
            Command::Stop => {
                self.end_saved(EndReason::Stopped);
                self.end_current(EndReason::Stopped);
            }
            Command::Seek(position) => {
                // The stall was about the place it leaves.
                self.unstall();
                // While it opens, whether it can seek is not known yet: open it again there.
                if self.current.as_ref().is_some_and(|c| !c.unseekable() && !c.stall) {
                    self.restart_at(position);
                }
            }
            Command::Pause(true) => self.clock.pause(Instant::now()),
            Command::Pause(false) => self.clock.resume(Instant::now()),
            Command::Hold(held) => self.clock.hold(held, Instant::now()),
            Command::Stall(Some(picture)) => self.stall(picture),
            Command::Stall(None) => self.unstall(),
            Command::Output(output) => {
                // What a held track has read ahead is encoded the old way: back to it, and on.
                self.unstall();
                self.output = output;
                let position = self.current.as_ref().map_or(0.0, |c| c.position);
                self.restart_at(position);
            }
            Command::Prepare(output) => self.output = output,
            Command::Keyframe => {
                if let Some(current) = &self.current {
                    current.keyframe();
                }
            }
            Command::Refresh => {
                self.unstall();
                let position = self.current.as_ref().map_or(0.0, |c| c.position);
                self.restart_at(position);
            }
            Command::Subtitles(subtitles) => {
                self.unstall();
                // What was read ahead has the old ones in it: made again from here.
                if let Some(current) = self.current.as_mut() {
                    current.spec.subtitles = subtitles;
                    let position = current.position;
                    self.restart_at(position);
                }
            }
            Command::Sync(reply) => {
                self.publish_state();
                drop(reply.send(self.publish.borrow().clone()));
            }
        }
    }

    fn stall(&mut self, mut picture: TrackSpec) {
        if let Some(mut current) = self.current.take() {
            self.sink.flush();
            if current.stall {
                self.retire(current.producer.take());
            } else {
                // Shown again from here, so a key frame should not be far.
                current.keyframe();
                self.saved = Some(current);
            }
        }
        picture.image = true;
        picture.looped = true;
        self.open(picture, true);
    }

    /// Take a stall picture down and go on with the track behind it, from where it was and
    /// with all it has read meanwhile.
    fn unstall(&mut self) {
        if self.current.as_ref().is_some_and(|c| c.stall) {
            self.end_current(EndReason::Cleanup);
        }
        if let Some(mut saved) = self.saved.take() {
            self.clock.reset();
            saved.carry_on();
            self.current = Some(saved);
        }
    }

    fn tick(&mut self) {
        let now = Instant::now();
        for track in self.current.iter_mut().chain(&mut self.saved) {
            track.arrivals.measure(now);
        }
        self.check_stuck();
    }

    fn check_stuck(&mut self) {
        if !self.clock.running() {
            return;
        }
        let Some(current) = self.current.as_mut() else { return };
        if current.opened.is_none() && current.failed.is_none() && current.opening_since.elapsed() > OPEN_DEADLINE {
            tracing::warn!(track = %current.spec.redacted(), "the track did not open within {OPEN_DEADLINE:?}");
            if let Some(producer) = &current.producer {
                producer.stop();
            }
            current.opened_rx = None;
            current.failed = Some(format!("the track did not open within {} s", OPEN_DEADLINE.as_secs()));
            return;
        }
        if !current.stuck && !current.ended() && current.opened.is_some() && current.last_release.elapsed() > STUCK {
            current.stuck = true;
            drop(self.events.send(Event::Stuck(current.spec.id.clone(), STUCK)));
        }
    }

    fn publish_state(&self) {
        // During a stall the state is the held track's: the picture standing in is not a track.
        let snapshot = match self.saved.as_ref().or(self.current.as_ref()) {
            Some(track) => {
                let stalled = self.current.as_ref().is_some_and(|c| c.stall);
                let position = if stalled { None } else { self.clock.position(Instant::now()) };
                let position = position.filter(|_| track.started && !track.seeking).unwrap_or(track.position);
                // Without the media that is due next, playback waits whatever the clock says.
                let position = if track.ready() { position } else { position.min(track.position + AHEAD) };
                Snapshot {
                    track: (!track.stall).then(|| track.spec.id.clone()),
                    position,
                    duration: track.opened.as_ref().and_then(|o| o.duration),
                    paused: self.clock.paused(),
                    started: track.started,
                    seeking: track.seeking,
                    seekable: track.opened.as_ref().is_some_and(|o| o.seekable) && !track.stall,
                    stalled,
                    finished: false,
                    buffered_until: if track.stall { None } else { track.buffered_until() },
                    buffer_bytes: Some((track.video.bytes + track.audio.bytes, track.arrivals.rate)),
                    buffer_complete: track.complete(),
                    slips: self.clock.slips,
                }
            }
            None => Snapshot {
                finished: self.finished,
                paused: self.clock.paused(),
                slips: self.clock.slips,
                ..Snapshot::default()
            },
        };
        self.publish.send_if_modified(|old| {
            let changed = *old != snapshot;
            *old = snapshot;
            changed
        });
    }
}

fn on_opened(
    track: Option<&mut Current>,
    opened: Result<Result<Opened, String>, oneshot::error::RecvError>,
    events: &mpsc::UnboundedSender<Event>,
) {
    let Some(track) = track else { return };
    track.opened_rx = None;
    match opened {
        Ok(Ok(mut opened)) => {
            if let Some(message) = opened.subtitles_failed.take() {
                track.spec.subtitles = None;
                drop(events.send(Event::SubtitlesFailed(track.spec.id.clone(), message)));
            }
            track.opened = Some(opened);
        }
        Ok(Err(message)) => track.failed = Some(message),
        Err(_) => track.failed = Some("the track's reader stopped while opening".into()),
    }
}

async fn recv<T>(media: Option<&mut mpsc::Receiver<Media<T>>>) -> Option<Media<T>> {
    match media {
        Some(media) => media.recv().await,
        None => std::future::pending().await,
    }
}

async fn once<T>(rx: Option<&mut oneshot::Receiver<T>>) -> Result<T, oneshot::error::RecvError> {
    match rx {
        Some(rx) => rx.await,
        None => std::future::pending().await,
    }
}

async fn sleep_until(wake: Option<tokio::time::Instant>) {
    match wake {
        Some(wake) => tokio::time::sleep_until(wake).await,
        None => std::future::pending().await,
    }
}

#[cfg(test)]
mod tests {
    use bytes::Bytes;
    use straw_media::{Access, AccessUnitFields, Codec, MediaTime};

    use super::*;

    fn current(interleaved: bool) -> Current {
        let (_, video) = mpsc::channel(1);
        let (_, audio) = mpsc::channel(1);
        let now = Instant::now();
        Current {
            spec: TrackSpec::default(),
            epoch: Epoch(0),
            producer: None,
            opened_rx: None,
            opened: Some(Opened { interleaved, ..Opened::default() }),
            opening_since: now,
            video: Feed::new(video, 4),
            audio: Feed::new(audio, 4),
            arrivals: Arrivals::new(now),
            rekey: false,
            failed: None,
            started: false,
            seeking: false,
            position: 0.0,
            last_release: now,
            stuck: false,
            stall: false,
        }
    }

    fn sound(at: i64) -> OpusPacket {
        OpusPacket { pts: Some(MediaTime(at)), duration: None, epoch: Epoch(0), payload: Bytes::new() }
    }

    fn picture() -> AccessUnit {
        AccessUnit::from(AccessUnitFields {
            codec: Codec::H264,
            dts: None,
            config_generation: 0,
            access: Access::Independent,
            pts: Some(MediaTime(0)),
            duration: None,
            epoch: Epoch(0),
            payload: Bytes::new(),
        })
    }

    #[test]
    fn a_separate_sound_that_fills_its_feed_never_keeps_the_first_picture_out() {
        let mut c = current(false);
        for i in 0..4 {
            c.audio.take(Some(Media::Item(sound(i * 20_000_000))), |_| true);
        }
        assert!(!c.audio.wants(), "the sound's feed is full");
        assert!(c.video.wants(), "pictures are still taken");
        assert!(!c.ready(), "the clock waits for the first picture, not running the sound ahead");
        c.video.take(Some(Media::Item(picture())), |_| true);
        assert!(c.ready());
    }

    #[test]
    fn one_demuxer_making_both_lets_the_clock_go_on_when_a_feed_is_full() {
        let mut c = current(true);
        for i in 0..4 {
            c.audio.take(Some(Media::Item(sound(i * 20_000_000))), |_| true);
        }
        assert!(c.ready(), "the demuxer is blocked on the full sound feed: waiting would never end");
    }

    #[test]
    fn the_track_ends_when_both_feeds_have_ended_with_the_first_failure() {
        let mut c = current(false);
        c.video.take(None, |_| true);
        assert!(!c.ended(), "the sound is still coming");
        c.audio.take(Some(Media::End(Err("bad sound".into()))), |_| true);
        assert!(c.ended() && c.drained());
        assert_eq!(c.result(), Err("bad sound".into()));
    }
}
