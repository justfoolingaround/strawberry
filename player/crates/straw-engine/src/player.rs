//! One player: the current track read ahead by a [`Producer`], its media
//! released on the [`Clock`] to a [`MediaSink`], commands applied between
//! releases. Stalls, seeks, replacements and output changes restart the
//! producer under a new epoch, so nothing from before can be sent after.

use std::collections::VecDeque;
use std::time::{Duration, Instant};

use straw_media::{AccessUnit, Epoch, OpusPacket};
use tokio::sync::{mpsc, watch};
use tokio_util::sync::CancellationToken;

use crate::clock::Clock;
use crate::produce::{Media, Opened, Preview, Producer, start};
use crate::spec::{Output, TrackSpec};

/// Media items held between the producer and the clock, at most.
const QUEUE: usize = 512;
/// How long without a release (while playing) before a track counts as stuck.
const STUCK: Duration = Duration::from_secs(10);
/// How often the state is published even without change.
const TICK: Duration = Duration::from_millis(250);

/// Where the released media goes (the voice or stream connection).
pub trait MediaSink: Send + 'static {
    /// An encoded picture, due now.
    fn video(&mut self, unit: AccessUnit);
    /// An Opus packet, due now.
    fn audio(&mut self, packet: OpusPacket);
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
    /// Open the track again where it is.
    Refresh,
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
    };
    let task = tokio::spawn(player.run(rx, cancel));
    PlayerHandle { commands, state, preview, task }
}

#[allow(clippy::struct_excessive_bools)]
struct Current {
    spec: TrackSpec,
    producer: Option<Producer>,
    media: mpsc::Receiver<Media>,
    opened: Opened,
    video: VecDeque<AccessUnit>,
    audio: VecDeque<OpusPacket>,
    ended: Option<Result<(), String>>,
    started: bool,
    seeking: bool,
    position: f64,
    last_release: Instant,
    stuck: bool,
    stall: bool,
}

impl Current {
    fn queued(&self) -> usize {
        self.video.len() + self.audio.len()
    }

    fn drained(&self) -> bool {
        self.ended.is_some() && self.video.is_empty() && self.audio.is_empty()
    }

    fn head(&self) -> Option<f64> {
        let video = self.video.front().and_then(|u| u.pts).map(straw_media::MediaTime::seconds);
        let audio = self.audio.front().and_then(|p| p.pts).map(straw_media::MediaTime::seconds);
        match (video, audio) {
            (Some(v), Some(a)) => Some(v.min(a)),
            (v, a) => v.or(a),
        }
    }

    /// Whether the clock may run: every track still producing has an item queued.
    fn ready(&self, video: bool) -> bool {
        self.ended.is_some()
            || ((!video || !self.video.is_empty())
                && (!self.spec.audio || !self.audio.is_empty() || self.queued() > QUEUE / 2))
    }

    fn buffered_until(&self) -> Option<f64> {
        let video = self.video.back().and_then(|u| u.pts).map(straw_media::MediaTime::seconds);
        let audio = self.audio.back().and_then(|p| p.pts).map(straw_media::MediaTime::seconds);
        match (video, audio) {
            (Some(v), Some(a)) => Some(v.max(a)),
            (v, a) => v.or(a),
        }
    }
}

struct Player {
    output: Output,
    sink: Box<dyn MediaSink>,
    events: mpsc::UnboundedSender<Event>,
    publish: watch::Sender<Snapshot>,
    current: Option<Current>,
    /// The track a stall put aside, and where it was.
    saved: Option<(TrackSpec, f64)>,
    clock: Clock,
    epoch: Epoch,
    finished: bool,
    preview: Preview,
}

impl Player {
    async fn run(mut self, mut commands: mpsc::Receiver<Command>, cancel: CancellationToken) {
        let mut tick = tokio::time::interval(TICK);
        loop {
            let wake = self.next_wake();
            let want_media = self.current.as_ref().is_some_and(|c| c.ended.is_none() && c.queued() < QUEUE);
            tokio::select! {
                () = cancel.cancelled() => break,
                command = commands.recv() => match command {
                    Some(command) => self.apply(command),
                    None => break,
                },
                media = recv(self.current.as_mut().map(|c| &mut c.media)), if want_media => self.take(media),
                () = sleep_until(wake) => self.release(),
                _ = tick.tick() => self.check_stuck(),
            }
            self.publish_state();
        }
        self.end_current(EndReason::Cleanup);
    }

    fn next_wake(&mut self) -> Option<tokio::time::Instant> {
        let video = self.output.video;
        let current = self.current.as_ref()?;
        if !self.clock.running() || !current.ready(video) {
            return None;
        }
        let Some(at) = current.head() else {
            return current.drained().then(tokio::time::Instant::now);
        };
        Some(tokio::time::Instant::from_std(self.clock.due(at, Instant::now())))
    }

    fn take(&mut self, media: Option<Media>) {
        let Some(current) = self.current.as_mut() else { return };
        match media {
            Some(Media::Video(unit)) if unit.epoch == self.epoch => current.video.push_back(unit),
            Some(Media::Audio(packet)) if packet.epoch == self.epoch => current.audio.push_back(packet),
            Some(Media::End(result)) => current.ended = Some(result),
            None => current.ended = current.ended.take().or(Some(Ok(()))),
            Some(_) => {}
        }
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
            let video_first = match (current.video.front(), current.audio.front()) {
                (Some(v), Some(a)) => {
                    v.pts.map(straw_media::MediaTime::seconds) <= a.pts.map(straw_media::MediaTime::seconds)
                }
                (Some(_), None) => true,
                _ => false,
            };
            if video_first {
                self.sink.video(current.video.pop_front().expect("checked"));
            } else if let Some(packet) = current.audio.pop_front() {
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
        let Some(current) = self.current.take() else { return };
        let result = current.ended.clone().unwrap_or(Ok(()));
        if let Some(producer) = current.producer {
            producer.stop();
        }
        if current.spec.looped && result.is_ok() {
            let mut spec = current.spec;
            spec.start = 0.0;
            self.open(spec, current.stall);
            return;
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

    fn open(&mut self, spec: TrackSpec, stall: bool) {
        self.epoch.advance();
        self.clock.reset();
        let (tx, media) = mpsc::channel(QUEUE);
        let seeking = spec.start > 0.0;
        let opened = start(&spec, &self.output, self.epoch, tx, &self.preview);
        let (producer, opened, ended) = match opened {
            Ok((producer, opened)) => (Some(producer), opened, None),
            Err(message) => (None, Opened::default(), Some(Err(message))),
        };
        tracing::info!(track = %spec.redacted(), start = spec.start, stall, "opening a track");
        let position = spec.start;
        self.current = Some(Current {
            spec,
            producer,
            media,
            opened,
            video: VecDeque::new(),
            audio: VecDeque::new(),
            ended,
            started: false,
            seeking,
            position,
            last_release: Instant::now(),
            stuck: false,
            stall,
        });
        self.finished = false;
    }

    fn end_current(&mut self, reason: EndReason) {
        if let Some(current) = self.current.take() {
            if let Some(producer) = current.producer {
                producer.stop();
            }
            if !current.stall {
                drop(self.events.send(Event::End(current.spec.id, reason)));
            }
        }
    }

    fn restart_at(&mut self, position: f64) {
        let Some(current) = self.current.take() else { return };
        let stall = current.stall;
        if let Some(producer) = current.producer {
            producer.stop();
        }
        let mut spec = current.spec;
        spec.start = if spec.live { 0.0 } else { position.max(0.0) };
        self.open(spec, stall);
    }

    fn apply(&mut self, command: Command) {
        match command {
            Command::Play(spec) => {
                self.saved = None;
                self.end_current(EndReason::Replaced);
                self.open(spec, false);
            }
            Command::Stop => {
                self.saved = None;
                self.end_current(EndReason::Stopped);
            }
            Command::Seek(position) => {
                if self.current.as_ref().is_some_and(|c| c.opened.seekable && !c.stall) {
                    self.restart_at(position);
                }
            }
            Command::Pause(true) => self.clock.pause(Instant::now()),
            Command::Pause(false) => self.clock.resume(Instant::now()),
            Command::Hold(held) => self.clock.hold(held, Instant::now()),
            Command::Stall(Some(picture)) => self.stall(picture),
            Command::Stall(None) => self.unstall(),
            Command::Output(output) => {
                self.output = output;
                let position = self.current.as_ref().map_or(0.0, |c| c.position);
                self.restart_at(position);
            }
            Command::Refresh => {
                let position = self.current.as_ref().map_or(0.0, |c| c.position);
                self.restart_at(position);
            }
        }
    }

    fn stall(&mut self, mut picture: TrackSpec) {
        if let Some(current) = self.current.take() {
            if !current.stall {
                self.saved = Some((current.spec.clone(), current.position));
            }
            if let Some(producer) = current.producer {
                producer.stop();
            }
        }
        picture.image = true;
        picture.looped = true;
        self.open(picture, true);
    }

    fn unstall(&mut self) {
        let Some((mut spec, position)) = self.saved.take() else { return };
        if let Some(current) = self.current.take()
            && let Some(producer) = current.producer
        {
            producer.stop();
        }
        spec.start = if spec.live { 0.0 } else { position };
        self.open(spec, false);
        if let Some(current) = self.current.as_mut() {
            current.started = true;
        }
    }

    fn check_stuck(&mut self) {
        if !self.clock.running() {
            return;
        }
        let Some(current) = self.current.as_mut() else { return };
        if !current.stuck && current.ended.is_none() && current.last_release.elapsed() > STUCK {
            current.stuck = true;
            drop(self.events.send(Event::Stuck(current.spec.id.clone(), STUCK)));
        }
    }

    fn publish_state(&self) {
        let snapshot = match (&self.current, &self.saved) {
            (Some(current), saved) => {
                let track = if current.stall { saved.as_ref().map(|(s, _)| s) } else { Some(&current.spec) };
                let position = if current.stall {
                    saved.as_ref().map_or(0.0, |(_, p)| *p)
                } else {
                    self.clock.position(Instant::now()).filter(|_| current.started).unwrap_or(current.position)
                };
                Snapshot {
                    track: track.map(|s| s.id.clone()),
                    position,
                    duration: if current.stall { None } else { current.opened.duration },
                    paused: self.clock.paused(),
                    started: current.started,
                    seeking: current.seeking,
                    seekable: current.opened.seekable && !current.stall,
                    stalled: current.stall,
                    finished: false,
                    buffered_until: if current.stall { None } else { current.buffered_until() },
                    slips: self.clock.slips,
                }
            }
            (None, _) => Snapshot {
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

async fn recv(media: Option<&mut mpsc::Receiver<Media>>) -> Option<Media> {
    match media {
        Some(media) => media.recv().await,
        None => std::future::pending().await,
    }
}

async fn sleep_until(wake: Option<tokio::time::Instant>) {
    match wake {
        Some(wake) => tokio::time::sleep_until(wake).await,
        None => std::future::pending().await,
    }
}
