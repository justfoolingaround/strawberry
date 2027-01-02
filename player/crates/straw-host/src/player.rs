//! One session's player: its voice connection, its stream connection, and a
//! straw-engine player feeding them.

use std::collections::HashMap;
use std::sync::atomic::{AtomicBool, AtomicI64, Ordering};
use std::sync::{Arc, Mutex, RwLock};
use std::time::{SystemTime, UNIX_EPOCH};

use base64::Engine as _;
use bytes::Bytes;
use futures_util::future::BoxFuture;
use straw_engine::captions::{self, CaptionFormat, SubtitleSource};
use straw_engine::{Command, EndReason, Output, PlayerHandle, TrackSpec};
use straw_media::Codec;
use straw_node::{ApiError, EnginePlayer, EventSink};
use straw_protocol::{
    Connection, ConnectionLost, Event, Exception, KeyframeRequested, Plan, ResourceReleased, Session, SessionId,
    SessionState, SessionUpdate, Severity, StreamMode, StreamServer, StreamStats, StreamStatus, SubtitleFormat,
    Subtitles, SubtitlesFailed, TrackEnd, TrackEndReason, TrackException, TrackInfo, TrackKind, TrackRequest,
    TrackStart, TrackStuck, VideoCodec, VoiceServer, VoiceStatus, WebSocketClosed,
};
use straw_voice::{ConnectInfo, VideoAttributes, VoiceConnection};
use tokio::sync::mpsc;
use tokio_util::sync::CancellationToken;

use crate::Rate;
use crate::forward::{self, Counters, Targets};
use crate::routes::Routes;

/// The shortest time between two key frames forced for viewers.
const KEYFRAME_INTERVAL: std::time::Duration = std::time::Duration::from_secs(1);
/// The stream's shape when the client sets a stream but no plan.
pub(crate) const DEFAULT_PLAN: Plan = Plan { width: 1280, height: 720, fps: 30, bitrate: 4_000_000 };

/// A Discord connection's health, shared with its event task.
#[derive(Default)]
struct Health {
    connected: AtomicBool,
    /// Media may go out on it: its DAVE group is up (straw-voice's `MediaReady`).
    media_ready: AtomicBool,
    ping: AtomicI64,
}

/// Holds the engine's clock while a connection that carries media cannot send it yet, as the
/// Python client waits for the DAVE group before it starts playback (`wait_dave_ready`).
struct Gate {
    commands: mpsc::Sender<Command>,
    state: tokio::sync::Mutex<GateState>,
    /// When the encoder was last asked for a key frame.
    last_key: Mutex<Option<std::time::Instant>>,
}

struct GateState {
    /// The connections media goes to now.
    carriers: Vec<Arc<Health>>,
    held: bool,
}

impl Gate {
    /// Carry media on `carriers` from now on.
    async fn carry(&self, carriers: Vec<Arc<Health>>) {
        self.state.lock().await.carriers = carriers;
        self.refresh().await;
    }

    /// Ask the encoder for a key frame, at most once per [`KEYFRAME_INTERVAL`] however many
    /// viewers ask (each request would otherwise cost a key frame's bits). Whether it asked.
    fn keyframe(&self) -> bool {
        let now = std::time::Instant::now();
        {
            let mut last = lock(&self.last_key);
            if last.is_some_and(|at| now.duration_since(at) < KEYFRAME_INTERVAL) {
                return false;
            }
            *last = Some(now);
        }
        self.commands.try_send(Command::Keyframe).is_ok()
    }

    /// Hold or release the clock as the carriers' readiness says. With no carrier at all the
    /// media would go nowhere: held too, as a Lavalink player without a connection does not play on.
    async fn refresh(&self) {
        let mut state = self.state.lock().await;
        let held = state.carriers.is_empty() || state.carriers.iter().any(|h| !h.media_ready.load(Ordering::Relaxed));
        if held != state.held {
            state.held = held;
            tracing::info!(held, "media {}", if held { "held until the connection can send it" } else { "released" });
            drop(self.commands.send(Command::Hold(held)).await);
        }
    }
}

struct Link {
    connection: Arc<VoiceConnection>,
    health: Arc<Health>,
    cancel: CancellationToken,
}

impl Link {
    /// Close the connection and wait until its gateway has stopped (targets may still hold
    /// the handle: they submit into a closed connection and get `Unavailable`).
    async fn close(self) {
        self.connection.close().await;
        self.cancel.cancel();
    }
}

/// What `snapshot()` reads without waiting.
#[derive(Default)]
struct View {
    track: Option<TrackRequest>,
    stall: bool,
    voice: Option<Arc<Health>>,
    stream: Option<(StreamServer, Arc<Health>)>,
    plan: Option<Plan>,
    route: Option<String>,
}

impl View {
    /// The camera that is on, if the pictures are a camera's.
    fn camera(&self) -> Option<&StreamServer> {
        self.stream.as_ref().map(|(server, _)| server).filter(|s| s.mode == StreamMode::Camera)
    }
}

/// One session's player.
pub struct HostPlayer {
    id: SessionId,
    routes: Routes,
    events: EventSink,
    engine: Mutex<Option<PlayerHandle>>,
    state: tokio::sync::watch::Receiver<straw_engine::Snapshot>,
    view: Arc<Mutex<View>>,
    targets: Arc<RwLock<Targets>>,
    /// What was sent, for `stats`.
    pub counters: Arc<Counters>,
    tracks: Arc<Mutex<HashMap<String, TrackRequest>>>,
    voice: tokio::sync::Mutex<Option<Link>>,
    /// The voice server this player was given: its stream connection reuses the session, and a
    /// camera turned on later joins it again. Never shared: another session may be another user
    /// in the same guild.
    voice_server: Mutex<Option<VoiceServer>>,
    stream: tokio::sync::Mutex<Option<Link>>,
    gate: Arc<Gate>,
    preview: AtomicBool,
    /// What was sent when `stats` was last asked for.
    rate: Mutex<Rate>,
    cancel: CancellationToken,
}

fn lock<T>(mutex: &Mutex<T>) -> std::sync::MutexGuard<'_, T> {
    mutex.lock().unwrap_or_else(std::sync::PoisonError::into_inner)
}

pub(crate) fn media_codec(codec: VideoCodec) -> Codec {
    match codec {
        VideoCodec::H264 => Codec::H264,
        VideoCodec::H265 => Codec::H265,
        VideoCodec::VP8 => Codec::Vp8,
        VideoCodec::VP9 => Codec::Vp9,
        VideoCodec::AV1 => Codec::Av1,
    }
}

fn voice_codec(codec: VideoCodec) -> straw_voice::Codec {
    use straw_voice::Codec as V;
    match codec {
        VideoCodec::H264 => V::H264,
        VideoCodec::H265 => V::H265,
        VideoCodec::VP8 => V::Vp8,
        VideoCodec::VP9 => V::Vp9,
        VideoCodec::AV1 => V::Av1,
    }
}

fn spec(track: &TrackRequest) -> TrackSpec {
    TrackSpec {
        id: track.id.clone(),
        url: track.url.clone(),
        headers: track.headers.clone(),
        audio_url: track.audio_url.clone(),
        audio_headers: track.audio_headers.clone(),
        start: track.start,
        live: track.live,
        image: track.kind == TrackKind::Image,
        looped: track.looping,
        audio: track.audio && track.kind == TrackKind::Media,
        subtitles: None,
    }
}

/// Subtitles as asked for, read and ready to draw; the message says why they cannot be.
async fn read_subtitles(asked: Subtitles) -> Result<straw_engine::Subtitles, String> {
    let source = match (asked.stream, asked.data, asked.format) {
        (Some(index), ..) => SubtitleSource::Stream(index as usize),
        (None, Some(data), Some(format)) => {
            let format = match format {
                SubtitleFormat::Ass => CaptionFormat::Ass,
                SubtitleFormat::Srt => CaptionFormat::Srt,
                SubtitleFormat::Vtt => CaptionFormat::Vtt,
                SubtitleFormat::Srv3 => CaptionFormat::Srv3,
            };
            let read = tokio::task::spawn_blocking(move || {
                let data = base64::engine::general_purpose::STANDARD
                    .decode(data)
                    .map_err(|_| "the subtitles are not base64".to_owned())?;
                captions::prepare(format, &data)
            });
            SubtitleSource::File(Arc::new(read.await.map_err(|_| "reading the subtitles failed".to_owned())??))
        }
        _ => return Err("no subtitles were given".into()),
    };
    Ok(straw_engine::Subtitles { source, offset: asked.offset })
}

fn now_ms() -> u64 {
    SystemTime::now().duration_since(UNIX_EPOCH).map_or(0, |d| u64::try_from(d.as_millis()).unwrap_or(u64::MAX))
}

fn log_voice_server(server: &VoiceServer) {
    tracing::info!(guild = %server.server_id, endpoint = %straw_protocol::redact_url(&server.endpoint), "voice server set");
}

impl HostPlayer {
    /// A player for session `id`.
    #[must_use]
    pub fn new(id: SessionId, routes: Routes, events: EventSink) -> Self {
        let cancel = CancellationToken::new();
        let targets = Arc::new(RwLock::new(Targets::default()));
        let counters = Arc::new(Counters::default());
        let sink = forward::start(Arc::clone(&targets), Arc::clone(&counters), cancel.child_token());
        let (engine_events, engine_rx) = mpsc::unbounded_channel();
        let output = Self::output_for(&routes, None, None);
        let engine = straw_engine::spawn(output, Box::new(sink), engine_events, cancel.child_token());
        let state = engine.state.clone();
        // Nothing carries media yet: held until a connection can send it.
        drop(engine.commands.try_send(Command::Hold(true)));
        let state_held = GateState { carriers: Vec::new(), held: true };
        let gate = Arc::new(Gate {
            commands: engine.commands.clone(),
            state: tokio::sync::Mutex::new(state_held),
            last_key: Mutex::new(None),
        });
        let tracks = Arc::new(Mutex::new(HashMap::new()));
        tokio::spawn(relay_engine_events(
            engine_rx,
            events.clone(),
            Arc::clone(&tracks),
            state.clone(),
            Arc::clone(&counters),
        ));
        Self {
            id,
            routes,
            events,
            engine: Mutex::new(Some(engine)),
            state,
            view: Arc::new(Mutex::new(View::default())),
            targets,
            counters,
            tracks,
            voice: tokio::sync::Mutex::new(None),
            voice_server: Mutex::new(None),
            stream: tokio::sync::Mutex::new(None),
            gate,
            preview: AtomicBool::new(false),
            rate: Mutex::default(),
            cancel,
        }
    }

    /// The engine player's state, for `stats`.
    #[must_use]
    pub fn state(&self) -> tokio::sync::watch::Receiver<straw_engine::Snapshot> {
        self.state.clone()
    }

    fn output_for(routes: &Routes, stream: Option<&StreamServer>, plan: Option<&Plan>) -> Output {
        let plan = plan.copied().unwrap_or(DEFAULT_PLAN);
        let codec = stream.map_or(Codec::H264, |s| media_codec(s.codec));
        Output {
            codec,
            encoder: routes.encoder(codec),
            decoder: routes.decoder().to_owned(),
            width: i32::try_from(plan.width).unwrap_or(1280),
            height: i32::try_from(plan.height).unwrap_or(720),
            fps: i32::try_from(plan.fps).unwrap_or(30),
            bitrate: i64::from(plan.bitrate),
            video: stream.is_some(),
        }
    }

    async fn command(&self, command: Command) -> Result<(), ApiError> {
        let sender = lock(&self.engine).as_ref().map(|e| e.commands.clone());
        match sender {
            Some(sender) => sender.send(command).await.map_err(|_| ApiError::internal("the player has stopped")),
            None => Err(ApiError::internal("the player has stopped")),
        }
    }

    fn connect(&self, info: ConnectInfo, connection: Connection) -> Link {
        let pictures = connection == Connection::Stream || info.camera;
        let cancel = self.cancel.child_token();
        let (handle, events) = VoiceConnection::connect(info, cancel.clone());
        let health = Arc::new(Health { ping: AtomicI64::new(-1), ..Health::default() });
        let connection_handle = Arc::new(handle);
        let relay = VoiceRelay {
            connection,
            pictures,
            health: Arc::clone(&health),
            handle: Arc::downgrade(&connection_handle),
            view: Arc::clone(&self.view),
            sink: self.events.clone(),
            gate: Arc::clone(&self.gate),
            counters: Arc::clone(&self.counters),
            cancel: cancel.clone(),
        };
        tokio::spawn(relay.run(events));
        Link { connection: connection_handle, health, cancel }
    }

    async fn retarget(&self, voice: Option<&Link>, stream: Option<&Link>, codec: Option<VideoCodec>) {
        let carrier = if codec.is_some() { stream } else { voice };
        self.gate.carry(carrier.map(|l| Arc::clone(&l.health)).into_iter().collect()).await;
        let targets = match (stream, codec) {
            // Go Live carries the stream's own audio with its video, as a camera does.
            (Some(stream), Some(codec)) => Targets {
                audio: Some(Arc::clone(&stream.connection)),
                video: Some((Arc::clone(&stream.connection), voice_codec(codec))),
            },
            _ => Targets { audio: voice.map(|v| Arc::clone(&v.connection)), video: None },
        };
        if let Ok(mut slot) = self.targets.write() {
            *slot = targets;
        }
    }

    /// Send media nowhere (before closing the connections it goes to).
    fn clear_targets(&self) {
        if let Ok(mut slot) = self.targets.write() {
            *slot = Targets::default();
        }
    }

    fn validate(&self, update: &SessionUpdate, has_voice: bool) -> Result<(), ApiError> {
        if update.stream.is_some() && !(has_voice || update.voice.is_some()) {
            return Err(ApiError::bad_request("a stream needs the voice connection first"));
        }
        if update.subtitles.is_some() && lock(&self.view).track.is_none() {
            return Err(ApiError::bad_request("no track to draw subtitles on"));
        }
        if update.position.is_some() && matches!(update.track, None | Some(None)) {
            let state = self.state.borrow();
            if state.track.is_none() || !state.seekable {
                return Err(ApiError::bad_request("nothing seekable is playing"));
            }
        }
        Ok(())
    }

    /// Open the connections `server` and `pictures` ask for, in place of those they replace;
    /// whether any changed.
    async fn reconnect(
        &self,
        server: Option<VoiceServer>,
        pictures: Option<StreamServer>,
        voice: &mut Option<Link>,
        stream: &mut Option<Link>,
    ) -> Result<bool, ApiError> {
        let mut reroute = false;
        let had_camera = lock(&self.view).camera().cloned();
        // A camera's pictures go out on the voice connection itself, which says so as it joins:
        // turning one on, off or to another codec joins again.
        let camera = match &pictures {
            Some(server) => (server.mode == StreamMode::Camera).then(|| server.clone()),
            None => had_camera.clone(),
        };
        let rejoin = pictures.is_some() && (camera.is_some() || had_camera.is_some());
        let server = server.or_else(|| lock(&self.voice_server).clone().filter(|_| rejoin));
        if let Some(server) = server {
            // Nothing more goes to the old connections, then the stream closes before the voice
            // connection it belongs to.
            self.clear_targets();
            lock(&self.view).stream.take();
            if let Some(old) = stream.take() {
                old.close().await;
            }
            if let Some(old) = voice.take() {
                old.close().await;
            }
            let link = self.connect(self.voice_info(&server, camera.as_ref()), Connection::Voice);
            {
                let mut view = lock(&self.view);
                view.voice = Some(Arc::clone(&link.health));
                view.stream = camera.map(|camera| (camera, Arc::clone(&link.health)));
            }
            *voice = Some(link);
            log_voice_server(&server);
            reroute = true;
        }
        if let Some(server) = pictures.filter(|s| s.mode == StreamMode::GoLive) {
            if let Some(old) = stream.take() {
                self.clear_targets();
                old.close().await;
            }
            let info = self
                .stream_info(&server)
                .ok_or_else(|| ApiError::bad_request("a stream needs the voice connection first"))?;
            let link = self.connect(info, Connection::Stream);
            lock(&self.view).stream = Some((server, Arc::clone(&link.health)));
            *stream = Some(link);
            reroute = true;
        }
        Ok(reroute)
    }

    async fn apply(&self, update: SessionUpdate) -> Result<(), ApiError> {
        let mut voice = self.voice.lock().await;
        let mut stream = self.stream.lock().await;
        self.validate(&update, voice.is_some())?;
        let mut reroute = self.reconnect(update.voice, update.stream, &mut voice, &mut stream).await?;
        if let Some(plan) = update.plan {
            lock(&self.view).plan = Some(plan);
            reroute = true;
        }
        if reroute {
            let (server, plan) = {
                let view = lock(&self.view);
                (view.stream.as_ref().map(|(s, _)| s.clone()), view.plan)
            };
            let output = Self::output_for(&self.routes, server.as_ref(), plan.as_ref());
            let route = output.video.then(|| format!("{} > {}", output.decoder, output.encoder));
            lock(&self.counters.route).clone_from(&route);
            lock(&self.view).route = route;
            let camera = server.as_ref().is_some_and(|s| s.mode == StreamMode::Camera);
            let pictures = if camera { voice.as_ref() } else { stream.as_ref() };
            self.retarget(voice.as_ref(), pictures, server.as_ref().map(|s| s.codec)).await;
            if let (Some(link), Some(_)) = (pictures, server.as_ref()) {
                let plan = plan.unwrap_or(DEFAULT_PLAN);
                drop(link.connection.set_video_bitrate(plan.bitrate.into()).await);
                if link.health.media_ready.load(Ordering::Relaxed) {
                    drop(link.connection.update_video(Some(attributes(plan))).await);
                }
            }
            // A new track or a stop in the same update: no reopening the old track first.
            if update.track.is_some() {
                self.command(Command::Prepare(output)).await?;
            } else {
                self.command(Command::Output(output)).await?;
            }
        }
        drop((voice, stream));
        match update.track {
            Some(Some(mut track)) => {
                let asked = track.subtitles.take();
                lock(&self.tracks).insert(track.id.clone(), track.clone());
                let mut play = spec(&track);
                if let Some(asked) = asked {
                    play.subtitles = self.subtitles_for(&track, asked).await;
                }
                if let Some(position) = update.position {
                    play.start = position;
                }
                lock(&self.view).track = Some(track);
                lock(&self.view).stall = false;
                self.command(Command::Play(play)).await?;
            }
            Some(None) => {
                lock(&self.view).track = None;
                self.command(Command::Stop).await?;
            }
            None => {
                if let Some(position) = update.position {
                    self.command(Command::Seek(position)).await?;
                }
                if let Some(asked) = update.subtitles {
                    self.change_subtitles(asked).await?;
                }
            }
        }
        if let Some(paused) = update.paused {
            self.command(Command::Pause(paused)).await?;
        }
        match update.stall {
            Some(Some(picture)) => {
                lock(&self.view).stall = true;
                self.command(Command::Stall(Some(spec(&picture)))).await?;
            }
            Some(None) => {
                lock(&self.view).stall = false;
                self.command(Command::Stall(None)).await?;
            }
            None => {}
        }
        if let Some(preview) = update.preview {
            self.preview.store(preview, Ordering::Relaxed);
        }
        self.sync().await
    }

    /// Subtitles for `track`, or none and an event saying why: they never keep it from playing.
    async fn subtitles_for(&self, track: &TrackRequest, asked: Subtitles) -> Option<straw_engine::Subtitles> {
        match read_subtitles(asked).await {
            Ok(subtitles) => Some(subtitles),
            Err(reason) => {
                tracing::warn!(track = %track.id, "playing without subtitles: {reason}");
                self.events.emit(Event::SubtitlesFailed(SubtitlesFailed { track: track.info(None), reason }));
                None
            }
        }
    }

    async fn change_subtitles(&self, asked: Option<Subtitles>) -> Result<(), ApiError> {
        let Some(track) = lock(&self.view).track.clone() else { return Ok(()) };
        let subtitles = match asked {
            Some(asked) => self.subtitles_for(&track, asked).await,
            None => None,
        };
        self.command(Command::Subtitles(subtitles)).await
    }

    /// Wait until the engine has applied every command sent so far, so the state read next
    /// is the committed one (never the previous track's `finished`).
    async fn sync(&self) -> Result<(), ApiError> {
        let (reply, committed) = tokio::sync::oneshot::channel();
        self.command(Command::Sync(reply)).await?;
        committed.await.map(drop).map_err(|_| ApiError::internal("the player has stopped"))
    }

    fn voice_info(&self, server: &VoiceServer, camera: Option<&StreamServer>) -> ConnectInfo {
        *lock(&self.voice_server) = Some(server.clone());
        ConnectInfo {
            endpoint: server.endpoint.clone(),
            guild_id: Some(server.server_id.clone()),
            channel_id: server.channel_id.clone(),
            rtc_server_id: None,
            user_id: server.user_id.clone(),
            session_id: server.session_id.clone(),
            token: server.token.clone(),
            video_codec: camera.map(|c| voice_codec(c.codec)),
            camera: camera.is_some(),
            rtx: camera.is_none_or(|c| c.rtx),
            video_extension: camera.is_none_or(|c| c.video_extension),
        }
    }

    fn stream_info(&self, server: &StreamServer) -> Option<ConnectInfo> {
        let VoiceServer { user_id, server_id, session_id, channel_id, .. } = lock(&self.voice_server).clone()?;
        Some(ConnectInfo {
            endpoint: server.endpoint.clone(),
            guild_id: Some(server_id),
            channel_id,
            rtc_server_id: Some(server.rtc_server_id.clone()),
            user_id,
            session_id,
            token: server.token.clone(),
            video_codec: Some(voice_codec(server.codec)),
            camera: false,
            rtx: server.rtx,
            video_extension: server.video_extension,
        })
    }
}

/// The ceiling announced in op 12 whatever the encoder's bitrate (ANNOUNCED_MAX_BITRATE).
const ANNOUNCED_MAX_BITRATE: u32 = 10_000_000;

fn attributes(plan: Plan) -> VideoAttributes {
    VideoAttributes {
        width: u16::try_from(plan.width).unwrap_or(u16::MAX),
        height: u16::try_from(plan.height).unwrap_or(u16::MAX),
        fps: plan.fps,
        bitrate: ANNOUNCED_MAX_BITRATE,
    }
}

impl EnginePlayer for HostPlayer {
    fn update(&self, update: SessionUpdate) -> BoxFuture<'_, Result<(), ApiError>> {
        Box::pin(self.apply(update))
    }

    fn skip(&self, seconds: f64) -> BoxFuture<'_, Result<f64, ApiError>> {
        Box::pin(async move {
            let (seekable, position, duration) = {
                let state = self.state.borrow();
                (state.seekable && state.track.is_some(), state.position, state.duration)
            };
            if !seekable {
                return Err(ApiError::bad_request("nothing seekable is playing"));
            }
            let target = (position + seconds).max(0.0);
            let target = duration.map_or(target, |d| target.min(d));
            self.command(Command::Seek(target)).await?;
            self.sync().await?;
            Ok(target)
        })
    }

    fn refresh(&self) -> BoxFuture<'_, Result<Option<f64>, ApiError>> {
        Box::pin(async move {
            let position = {
                let state = self.state.borrow();
                state.track.as_ref().map(|_| state.position)
            };
            if position.is_some() {
                self.command(Command::Refresh).await?;
                self.sync().await?;
            }
            Ok(position)
        })
    }

    fn snapshot(&self) -> Session {
        let state = self.state.borrow().clone();
        let view = lock(&self.view);
        let voice = view.voice.as_ref().map_or(VoiceStatus { connected: false, ping: -1 }, |h| VoiceStatus {
            connected: h.connected.load(Ordering::Relaxed),
            ping: h.ping.load(Ordering::Relaxed),
        });
        let stream = view.stream.as_ref().map(|(_, h)| StreamStatus { connected: h.connected.load(Ordering::Relaxed) });
        let track = view.track.as_ref().filter(|t| state.track.as_deref() == Some(t.id.as_str()));
        Session {
            id: self.id.clone(),
            track: track.map(|t| t.info(state.duration)),
            state: SessionState {
                time: now_ms(),
                position: state.position,
                duration: state.duration,
                paused: state.paused,
                started: state.started,
                seeking: state.seeking,
                seekable: state.seekable,
                stalled: state.stalled,
                buffered_until: state.buffered_until,
                buffer_bytes: state.buffer_bytes,
                buffer_complete: state.buffer_complete,
                finished: state.finished,
                connected: voice.connected && stream.is_none_or(|s| s.connected),
                ping: voice.ping,
                codec: view.stream.as_ref().map(|(s, _)| s.codec),
                route: view.route.clone(),
            },
            voice,
            stream,
            plan: view.plan,
        }
    }

    fn stats(&self) -> StreamStats {
        let load = |counter: &std::sync::atomic::AtomicU64| counter.load(Ordering::Relaxed);
        let frames_sent = load(&self.counters.frames_sent);
        let (fps, bitrate) =
            lock(&self.rate).sample(std::time::Instant::now(), frames_sent, load(&self.counters.video_bytes));
        StreamStats {
            session_id: self.id.clone(),
            frames_sent,
            // Every picture lost between the engine and the wire, stale ones included.
            frames_dropped: load(&self.counters.frames_dropped),
            audio_sent: load(&self.counters.audio_sent),
            bitrate,
            fps,
            // Not measured yet (straw-voice answers NACKs without counting them).
            nacks: 0,
            rtx: 0,
            plis: load(&self.counters.plis),
            lag_ms: 0.0,
            slips: self.state.borrow().slips,
            route: lock(&self.counters.route).clone(),
        }
    }

    fn preview(&self) -> Option<Bytes> {
        if !self.preview.load(Ordering::Relaxed) {
            return None;
        }
        let engine = lock(&self.engine);
        engine.as_ref()?.preview_jpeg(640).map(Bytes::from)
    }

    fn destroy(&self) -> BoxFuture<'_, ()> {
        Box::pin(async move {
            // In order: media goes nowhere, the stream closes, then the voice connection, and
            // only then the engine and the forwarder stop.
            self.clear_targets();
            if let Some(link) = self.stream.lock().await.take() {
                link.close().await;
            }
            if let Some(link) = self.voice.lock().await.take() {
                link.close().await;
            }
            self.cancel.cancel();
            let engine = lock(&self.engine).take();
            if let Some(engine) = engine {
                engine.join().await;
            }
            *lock(&self.voice_server) = None;
        })
    }
}

fn info_for(tracks: &Mutex<HashMap<String, TrackRequest>>, id: &str, duration: Option<f64>) -> TrackInfo {
    lock(tracks)
        .get(id)
        .map_or_else(|| TrackInfo { id: id.to_owned(), title: None, live: false, duration }, |t| t.info(duration))
}

/// The running totals at one moment, to say what one track sent.
#[derive(Clone, Copy)]
struct Tally {
    at: std::time::Instant,
    pictures: u64,
    dropped: u64,
    stale: u64,
    sound: u64,
    waits: u64,
}

impl Tally {
    fn now(counters: &Counters, waits: u64) -> Self {
        let load = |c: &std::sync::atomic::AtomicU64| c.load(Ordering::Relaxed);
        Self {
            at: std::time::Instant::now(),
            pictures: load(&counters.frames_sent),
            dropped: load(&counters.frames_dropped) + load(&counters.audio_dropped),
            stale: load(&counters.stale),
            sound: load(&counters.audio_sent),
            waits,
        }
    }

    /// Log what was sent since `before`, a track's start: the rate includes its pauses and
    /// seeks. The last few items may still be on their way out.
    fn log_since(&self, before: &Self, id: &str) {
        let seconds = self.at.duration_since(before.at).as_secs_f64();
        let pictures = self.pictures - before.pictures;
        tracing::info!(
            track = id,
            seconds = (seconds * 10.0).round() / 10.0,
            pictures,
            fps = (pictures as f64 / seconds.max(0.001) * 10.0).round() / 10.0,
            sound = self.sound - before.sound,
            dropped = self.dropped - before.dropped,
            stale = self.stale - before.stale,
            waits = self.waits - before.waits,
            "what the track sent"
        );
    }
}

async fn relay_engine_events(
    mut rx: mpsc::UnboundedReceiver<straw_engine::Event>,
    sink: EventSink,
    tracks: Arc<Mutex<HashMap<String, TrackRequest>>>,
    state: tokio::sync::watch::Receiver<straw_engine::Snapshot>,
    counters: Arc<Counters>,
) {
    let mut started: Option<(String, Tally)> = None;
    while let Some(event) = rx.recv().await {
        let (duration, waits) = {
            let state = state.borrow();
            (state.duration, state.slips)
        };
        match event {
            straw_engine::Event::Start(id) => {
                started = Some((id.clone(), Tally::now(&counters, waits)));
                sink.emit(Event::TrackStart(TrackStart { track: info_for(&tracks, &id, duration) }));
            }
            straw_engine::Event::End(id, reason) => {
                if let Some((_, before)) = started.take_if(|(started, _)| *started == id) {
                    Tally::now(&counters, waits).log_since(&before, &id);
                }
                let track = info_for(&tracks, &id, duration);
                let reason = match reason {
                    EndReason::Finished => TrackEndReason::Finished,
                    EndReason::LoadFailed => TrackEndReason::LoadFailed,
                    EndReason::Stopped => TrackEndReason::Stopped,
                    EndReason::Replaced => TrackEndReason::Replaced,
                    EndReason::Cleanup => TrackEndReason::Cleanup,
                };
                sink.emit(Event::TrackEnd(TrackEnd { track, reason }));
                let released = lock(&tracks).remove(&id).and_then(|t| t.resource_id);
                if let Some(resource_id) = released {
                    sink.emit(Event::ResourceReleased(ResourceReleased { resource_id }));
                }
            }
            straw_engine::Event::Exception(id, message) => {
                let exception = Exception { message, severity: Severity::Common, cause: "load".into() };
                sink.emit(Event::TrackException(TrackException { track: info_for(&tracks, &id, duration), exception }));
            }
            straw_engine::Event::SubtitlesFailed(id, reason) => {
                let track = info_for(&tracks, &id, duration);
                sink.emit(Event::SubtitlesFailed(SubtitlesFailed { track, reason }));
            }
            straw_engine::Event::Stuck(id, threshold) => {
                let threshold_ms = u64::try_from(threshold.as_millis()).unwrap_or(u64::MAX);
                sink.emit(Event::TrackStuck(TrackStuck { track: info_for(&tracks, &id, duration), threshold_ms }));
            }
        }
    }
}

/// What a connection's events act on.
struct VoiceRelay {
    connection: Connection,
    /// Whether pictures go out on it: a Go Live stream, or a voice channel's camera.
    pictures: bool,
    health: Arc<Health>,
    handle: std::sync::Weak<VoiceConnection>,
    view: Arc<Mutex<View>>,
    sink: EventSink,
    gate: Arc<Gate>,
    counters: Arc<Counters>,
    cancel: CancellationToken,
}

impl VoiceRelay {
    async fn run(self, mut rx: mpsc::UnboundedReceiver<straw_voice::Event>) {
        let Self { connection, pictures, health, handle, view, sink, gate, counters, cancel } = self;
        while let Some(event) = rx.recv().await {
            match event {
                straw_voice::Event::Ready(_) => health.connected.store(true, Ordering::Relaxed),
                straw_voice::Event::MediaReady | straw_voice::Event::Resumed => {
                    health.connected.store(true, Ordering::Relaxed);
                    if matches!(event, straw_voice::Event::MediaReady) {
                        health.media_ready.store(true, Ordering::Relaxed);
                    } else if !health.media_ready.load(Ordering::Relaxed) {
                        continue;
                    }
                    if let Some(handle) = handle.upgrade() {
                        // Audio goes out on Go Live when streaming, on voice otherwise;
                        // speaking on both is what the Python client does.
                        drop(handle.set_speaking(true).await);
                        let plan = lock(&view).plan;
                        if pictures {
                            drop(handle.update_video(Some(attributes(plan.unwrap_or(DEFAULT_PLAN)))).await);
                        }
                    }
                    gate.refresh().await;
                }
                straw_voice::Event::MediaHeld => {
                    health.media_ready.store(false, Ordering::Relaxed);
                    gate.refresh().await;
                }
                straw_voice::Event::Stats(rtt) => {
                    health.ping.store(i64::try_from(rtt.as_millis()).unwrap_or(i64::MAX), Ordering::Relaxed);
                }
                straw_voice::Event::KeyframeRequested => {
                    if pictures {
                        counters.plis.fetch_add(1, Ordering::Relaxed);
                    }
                    if pictures && gate.keyframe() {
                        tracing::debug!("a viewer asked for a key frame: the next picture is one");
                    }
                    sink.emit(Event::KeyframeRequested(KeyframeRequested {}));
                }
                straw_voice::Event::Disconnected { code, will_resume } => {
                    health.connected.store(false, Ordering::Relaxed);
                    if !will_resume {
                        // Gone for good: nothing more can go out on it.
                        health.media_ready.store(false, Ordering::Relaxed);
                        gate.refresh().await;
                        sink.emit(Event::WebSocketClosed(WebSocketClosed {
                            code: code.unwrap_or(1006),
                            reason: String::new(),
                            by_remote: code.is_some(),
                            connection,
                        }));
                    }
                }
                straw_voice::Event::Closed => {
                    health.connected.store(false, Ordering::Relaxed);
                    health.media_ready.store(false, Ordering::Relaxed);
                    gate.refresh().await;
                    if !cancel.is_cancelled() {
                        sink.emit(Event::ConnectionLost(ConnectionLost { connection }));
                    }
                    break;
                }
            }
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[tokio::test]
    async fn two_users_in_one_guild_keep_their_own_voice_sessions() {
        let player = |id: &str| HostPlayer::new(id.into(), Routes::default(), EventSink::new(id.into(), |_| {}));
        let voice = |user: &str, session: &str, channel: &str| VoiceServer {
            user_id: user.into(),
            server_id: "100000000000000001".into(),
            token: "voice-token".into(),
            endpoint: "voice.example".into(),
            session_id: session.into(),
            channel_id: channel.into(),
        };
        let stream = StreamServer {
            stream_key: "key".into(),
            rtc_server_id: "1".into(),
            token: "stream-token".into(),
            endpoint: "stream.example".into(),
            codec: VideoCodec::H264,
            video_extension: true,
            rtx: true,
            mode: straw_protocol::StreamMode::GoLive,
        };
        let (first, second) = (player("a"), player("b"));
        first.voice_info(&voice("1", "first-session", "10"), None);
        second.voice_info(&voice("2", "second-session", "20"), None);
        let used = |player: &HostPlayer| {
            player.stream_info(&stream).map(|info| (info.user_id, info.session_id, info.channel_id))
        };
        let expected = |user: &str, session: &str, channel: &str| Some((user.into(), session.into(), channel.into()));
        assert_eq!(used(&first), expected("1", "first-session", "10"));
        assert_eq!(used(&second), expected("2", "second-session", "20"));
        second.destroy().await;
        assert_eq!(used(&first), expected("1", "first-session", "10"), "one user leaving ends no one else's stream");
    }

    #[tokio::test]
    async fn key_frame_requests_reach_the_encoder_at_most_once_a_second() {
        let (commands, mut engine) = mpsc::channel(8);
        let state = GateState { carriers: Vec::new(), held: true };
        let gate = Gate { commands, state: tokio::sync::Mutex::new(state), last_key: Mutex::new(None) };
        assert!(gate.keyframe());
        assert!(!gate.keyframe(), "a second viewer at the same time costs no second key frame");
        assert!(matches!(engine.try_recv(), Ok(Command::Keyframe)));
        assert!(engine.try_recv().is_err());
        *lock(&gate.last_key) = std::time::Instant::now().checked_sub(KEYFRAME_INTERVAL);
        assert!(gate.keyframe(), "a request a second later is answered");
    }
}
