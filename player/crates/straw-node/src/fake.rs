//! An engine that simulates playback from a clock, for tests and client development.
//!
//! Track URLs: `fake://seconds/<n>` lasts `n` seconds then finishes; `fake://fail` fails to load
//! (`TrackExceptionEvent`, then `TrackEndEvent` `loadFailed`); anything else plays forever with
//! an unknown duration. Images never finish. Voice and stream "connect" at once; a stream needs a
//! voice connection. Seeks settle (`seeking` false) after [`SEEK_SETTLE`].

use std::sync::{Arc, Mutex, MutexGuard, PoisonError};
use std::time::Duration;

use bytes::Bytes;
use futures_util::future::BoxFuture;
use straw_protocol::{
    Codecs, Cpu, Device, Event, Exception, MediaInfo, Plan, ProbeRequest, ResourceReleased, Session, SessionId,
    SessionState, SessionUpdate, Severity, StillRequest, StreamStats, StreamStatus, TrackEnd, TrackEndReason,
    TrackException, TrackInfo, TrackKind, TrackRequest, TrackStart, VideoCodec, VoiceStatus,
};
use tokio::time::Instant;

use crate::engine::{Engine, EngineInfo, EnginePlayer, EngineStats, EventSink};
use crate::error::{ApiError, now_ms};

/// How long a fake seek keeps `seeking` true.
pub const SEEK_SETTLE: Duration = Duration::from_millis(50);

/// The fake voice ping, in milliseconds.
const FAKE_PING: i64 = 5;

/// A minimal JPEG (start and end markers) served as the fake preview.
const FAKE_JPEG: &[u8] = &[0xFF, 0xD8, 0xFF, 0xD9];

/// An [`Engine`] whose players simulate playback from a clock.
#[derive(Debug, Default, Clone, Copy)]
pub struct FakeEngine;

impl FakeEngine {
    /// A fake engine.
    #[must_use]
    pub fn new() -> Self {
        Self
    }
}

impl Engine for FakeEngine {
    fn probe(&self, _: ProbeRequest) -> BoxFuture<'_, Result<MediaInfo, ApiError>> {
        Box::pin(async {
            Ok(MediaInfo {
                duration: Some(60.0),
                video: Some(straw_protocol::VideoInfo {
                    codec: "h264".into(),
                    width: 1280,
                    height: 720,
                    fps: Some(30.0),
                    bitrate: None,
                    pixel_format: "yuv420p".into(),
                    b_frames: false,
                }),
                audio: None,
                subtitles: vec![],
            })
        })
    }
    fn still(&self, _: StillRequest) -> BoxFuture<'_, Result<Bytes, ApiError>> {
        Box::pin(async { Ok(Bytes::from_static(FAKE_JPEG)) })
    }
    fn create(&self, id: SessionId, events: EventSink) -> Box<dyn EnginePlayer> {
        Box::new(FakePlayer(Arc::new(Shared { id, sink: events, state: Mutex::new(State::default()) })))
    }

    fn schemes(&self) -> &[&str] {
        &["fake", "https"]
    }

    /// A machine that carries one 1080p60 stream of H.264, and was not measured for others.
    fn cost(&self, codec: VideoCodec, plan: Option<Plan>) -> Option<f64> {
        let plan = plan.unwrap_or(Plan { width: 1280, height: 720, fps: 30, bitrate: 1 });
        let pixels = |w: u32, h: u32, fps: u32| f64::from(w) * f64::from(h) * f64::from(fps);
        (codec == VideoCodec::H264).then(|| pixels(plan.width, plan.height, plan.fps) / pixels(1920, 1080, 60))
    }

    fn info(&self) -> EngineInfo {
        EngineInfo {
            ffmpeg: "none (fake engine)".to_owned(),
            codecs: Codecs { encode: vec!["H264".to_owned()], decode: vec!["H264".to_owned()] },
            device: Device { model: "fake".to_owned(), route: None },
        }
    }

    fn stats(&self) -> EngineStats {
        let cores = std::thread::available_parallelism().map_or(1, std::num::NonZero::get) as u32;
        EngineStats {
            cpu: Cpu { cores, process_load: 0.0, per_core: vec![0.0; cores as usize] },
            ..EngineStats::default()
        }
    }
}

/// The track a fake player is on.
struct Current {
    request: TrackRequest,
    info: TrackInfo,
    /// Position when the clock last (re)started or stopped.
    base: f64,
    /// When the clock started, `None` while it stands still.
    since: Option<Instant>,
    finished: bool,
}

impl Current {
    fn position(&self) -> f64 {
        let running = self.since.map_or(0.0, |since| since.elapsed().as_secs_f64());
        let position = self.base + running;
        self.info.duration.map_or(position, |d| position.min(d))
    }

    fn seekable(&self) -> bool {
        seekable(&self.request)
    }
}

fn seekable(request: &TrackRequest) -> bool {
    request.kind == TrackKind::Media && !request.live
}

/// The duration a fake URL declares.
fn duration_of(request: &TrackRequest) -> Option<f64> {
    if request.kind == TrackKind::Image || request.live {
        return None;
    }
    request.url.strip_prefix("fake://seconds/")?.parse().ok().filter(|d: &f64| d.is_finite() && *d >= 0.0)
}

#[derive(Default)]
#[allow(clippy::struct_excessive_bools, reason = "independent flags of a simulation")]
struct State {
    track: Option<Current>,
    stall: Option<TrackRequest>,
    paused: bool,
    voice: bool,
    stream: Option<VideoCodec>,
    plan: Option<Plan>,
    preview: bool,
    seeking: bool,
    /// Bumped on every timeline change; a finish timer for an older epoch does nothing.
    epoch: u64,
    destroyed: bool,
}

impl State {
    fn running(&self) -> bool {
        !self.paused && self.stall.is_none() && !self.destroyed
    }

    /// Restarts or stops the clock to match paused/stalled, keeping the position.
    fn retime(&mut self) {
        let running = self.running();
        if let Some(track) = &mut self.track {
            track.base = track.position();
            track.since = (running && !track.finished).then(Instant::now);
        }
        self.epoch += 1;
    }

    /// Ends the current track (if it has not ended) with `reason`, collecting its events.
    fn end_track(&mut self, reason: TrackEndReason, events: &mut Vec<Event>) {
        if let Some(track) = self.track.take()
            && !track.finished
        {
            events.push(Event::TrackEnd(TrackEnd { track: track.info, reason }));
            if let Some(resource_id) = track.request.resource_id {
                events.push(Event::ResourceReleased(ResourceReleased { resource_id }));
            }
        }
        self.epoch += 1;
    }

    fn play(&mut self, request: TrackRequest, events: &mut Vec<Event>) {
        self.end_track(TrackEndReason::Replaced, events);
        let info = request.info(duration_of(&request));
        if request.url == "fake://fail" {
            let exception = Exception {
                message: "The fake engine was asked to fail".to_owned(),
                severity: Severity::Common,
                cause: "fake://fail".to_owned(),
            };
            events.push(Event::TrackException(TrackException { track: info.clone(), exception }));
            events.push(Event::TrackEnd(TrackEnd { track: info, reason: TrackEndReason::LoadFailed }));
            if let Some(resource_id) = request.resource_id {
                events.push(Event::ResourceReleased(ResourceReleased { resource_id }));
            }
            return;
        }
        events.push(Event::TrackStart(TrackStart { track: info.clone() }));
        let base = info.duration.map_or(request.start, |d| request.start.min(d));
        self.track = Some(Current { request, info, base, since: None, finished: false });
        self.retime();
    }

    /// Moves the current track to `position` (clamped); it must be seekable.
    fn seek(&mut self, position: f64) -> Result<f64, ApiError> {
        let track = self.track.as_mut().ok_or_else(|| ApiError::bad_request("No track is playing"))?;
        if !track.seekable() {
            return Err(ApiError::bad_request("The current track cannot seek"));
        }
        let position = track.info.duration.map_or(position, |d| position.min(d)).max(0.0);
        track.base = position;
        track.finished = false;
        self.seeking = true;
        self.retime();
        Ok(position)
    }

    /// Rejects an update that could not be applied whole.
    fn check(&self, update: &SessionUpdate) -> Result<(), ApiError> {
        if update.stream.is_some() && !self.voice && update.voice.is_none() {
            return Err(ApiError::bad_request("A stream needs the voice connection: send voice first"));
        }
        if update.subtitles.is_some() && self.track.is_none() {
            return Err(ApiError::bad_request("no track to draw subtitles on"));
        }
        if update.position.is_some() {
            let can_seek = match &update.track {
                Some(Some(track)) => seekable(track) && track.url != "fake://fail",
                Some(None) => false,
                None => self.track.as_ref().is_some_and(Current::seekable),
            };
            if !can_seek {
                return Err(ApiError::bad_request("position given, but no seekable track"));
            }
        }
        Ok(())
    }

    fn apply(&mut self, update: SessionUpdate, events: &mut Vec<Event>) -> Result<bool, ApiError> {
        self.check(&update)?;
        if update.voice.is_some() {
            self.voice = true;
        }
        if let Some(stream) = update.stream {
            self.stream = Some(stream.codec);
        }
        if let Some(plan) = update.plan {
            self.plan = Some(plan);
        }
        match update.track {
            Some(Some(request)) => self.play(request, events),
            Some(None) => self.end_track(TrackEndReason::Stopped, events),
            None => {}
        }
        let mut seeked = false;
        if let Some(position) = update.position {
            self.seek(position)?;
            seeked = true;
        }
        if let Some(paused) = update.paused {
            self.paused = paused;
        }
        if let Some(stall) = update.stall {
            self.stall = stall;
        }
        if let Some(preview) = update.preview {
            self.preview = preview;
        }
        self.retime();
        Ok(seeked)
    }

    fn snapshot(&self, id: &SessionId) -> Session {
        let track = self.track.as_ref();
        let ping = if self.voice { FAKE_PING } else { -1 };
        let state = SessionState {
            position: track.map_or(0.0, Current::position),
            duration: track.and_then(|t| t.info.duration),
            paused: self.paused,
            started: track.is_some(),
            seeking: self.seeking,
            seekable: track.is_some_and(Current::seekable),
            stalled: self.stall.is_some(),
            finished: track.is_some_and(|t| t.finished),
            connected: self.voice,
            ping,
            codec: self.stream,
            route: self.stream.map(|_| "fake".to_owned()),
            ..SessionState::idle(now_ms())
        };
        Session {
            id: id.clone(),
            track: track.map(|t| t.info.clone()),
            state,
            voice: VoiceStatus { connected: self.voice, ping },
            stream: self.stream.map(|_| StreamStatus { connected: true }),
            plan: self.plan,
        }
    }
}

struct Shared {
    id: SessionId,
    sink: EventSink,
    state: Mutex<State>,
}

impl Shared {
    fn lock(&self) -> MutexGuard<'_, State> {
        self.state.lock().unwrap_or_else(PoisonError::into_inner)
    }

    fn emit_all(&self, events: Vec<Event>) {
        for event in events {
            self.sink.emit(event);
        }
    }

    fn snapshot(&self) -> Session {
        self.lock().snapshot(&self.id)
    }

    /// Arms the finish timer for the current epoch, if a timed track is running.
    fn arm(self: &Arc<Self>) {
        let (epoch, remaining) = {
            let state = self.lock();
            let Some(track) = state.track.as_ref().filter(|t| t.since.is_some() && !t.finished) else { return };
            let Some(duration) = track.info.duration else { return };
            (state.epoch, (duration - track.position()).max(0.0))
        };
        let shared = self.clone();
        tokio::spawn(async move {
            tokio::time::sleep(Duration::from_secs_f64(remaining)).await;
            shared.finish(epoch);
        });
    }

    /// The track reached its end: loop it, or finish it.
    fn finish(self: &Arc<Self>, epoch: u64) {
        let mut events = Vec::new();
        {
            let mut state = self.lock();
            if state.epoch != epoch || state.destroyed {
                return;
            }
            let Some(track) = state.track.as_mut() else { return };
            if track.request.looping {
                track.base = 0.0;
                track.since = Some(Instant::now());
            } else {
                track.base = track.position();
                track.since = None;
                track.finished = true;
                events.push(Event::TrackEnd(TrackEnd { track: track.info.clone(), reason: TrackEndReason::Finished }));
                if let Some(resource_id) = track.request.resource_id.clone() {
                    events.push(Event::ResourceReleased(ResourceReleased { resource_id }));
                }
            }
            state.epoch += 1;
        }
        self.emit_all(events);
        self.sink.update(self.snapshot().state);
        self.arm();
    }

    /// Clears `seeking` after [`SEEK_SETTLE`], as media would resume.
    fn settle_seek(self: &Arc<Self>) {
        let shared = self.clone();
        tokio::spawn(async move {
            tokio::time::sleep(SEEK_SETTLE).await;
            let cleared = {
                let mut state = shared.lock();
                std::mem::replace(&mut state.seeking, false) && !state.destroyed
            };
            if cleared {
                shared.sink.update(shared.snapshot().state);
            }
        });
    }
}

/// A fake player: the state behind a mutex, timers on the tokio runtime.
struct FakePlayer(Arc<Shared>);

impl EnginePlayer for FakePlayer {
    fn update(&self, update: SessionUpdate) -> BoxFuture<'_, Result<(), ApiError>> {
        Box::pin(async move {
            let mut events = Vec::new();
            let seeked = self.0.lock().apply(update, &mut events);
            self.0.emit_all(events);
            if seeked? {
                self.0.settle_seek();
            }
            self.0.arm();
            Ok(())
        })
    }

    fn skip(&self, seconds: f64) -> BoxFuture<'_, Result<f64, ApiError>> {
        Box::pin(async move {
            let position = {
                let mut state = self.0.lock();
                let current = state.track.as_ref().map_or(0.0, Current::position);
                state.seek(current + seconds)?
            };
            self.0.settle_seek();
            self.0.arm();
            Ok(position)
        })
    }

    fn refresh(&self) -> BoxFuture<'_, Result<Option<f64>, ApiError>> {
        Box::pin(async move {
            let mut state = self.0.lock();
            let position = state.track.as_ref().map(Current::position);
            if position.is_some() {
                // "Re-open" at the same position: the clock restarts from here.
                state.retime();
            }
            drop(state);
            self.0.arm();
            Ok(position)
        })
    }

    fn snapshot(&self) -> Session {
        self.0.snapshot()
    }

    fn stats(&self) -> StreamStats {
        StreamStats {
            session_id: self.0.id.clone(),
            frames_sent: 0,
            frames_dropped: 0,
            audio_sent: 0,
            bitrate: 0,
            fps: 0.0,
            nacks: 0,
            rtx: 0,
            plis: 0,
            lag_ms: 0.0,
            slips: 0,
            route: None,
        }
    }

    fn preview(&self) -> Option<Bytes> {
        let state = self.0.lock();
        (state.preview && state.stream.is_some() && state.track.is_some()).then(|| Bytes::from_static(FAKE_JPEG))
    }

    fn destroy(&self) -> BoxFuture<'_, ()> {
        Box::pin(async move {
            let mut events = Vec::new();
            {
                // Stop the track, then the stream connection, then the voice connection.
                let mut state = self.0.lock();
                state.end_track(TrackEndReason::Cleanup, &mut events);
                state.stream = None;
                state.voice = false;
                state.destroyed = true;
            }
            self.0.emit_all(events);
        })
    }
}
