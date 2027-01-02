//! The voice websocket: handshake, heartbeats, resume policy and the op dispatch.
//!
//! Mirrors `StreamConnection` in `core/transport/stream_connection.py`. One task runs
//! [`run`]; the UDP pacer runs beside it in the same `select!`, so cancelling the
//! connection's token stops and joins both.
use crate::{
    ConnectInfo, Encoded, Error, Event, Events, Request, Submission,
    dave::Dave,
    media::{self, MediaSession, millis},
    wire::{Description, Ready, packet},
};
use futures_util::{SinkExt, StreamExt};
use serde_json::{Value, json};
use std::{
    sync::{Arc, LazyLock},
    time::Duration,
};
use tokio::{
    net::{TcpStream, UdpSocket},
    sync::mpsc,
    time::{Instant, sleep, sleep_until, timeout},
};
use tokio_tungstenite::{
    Connector, MaybeTlsStream, WebSocketStream, connect_async_tls_with_config,
    tungstenite::{
        Message,
        protocol::{CloseFrame, frame::coding::CloseCode},
    },
};
use tokio_util::sync::CancellationToken;
use tracing::{debug, error, info, warn};

type Ws = WebSocketStream<MaybeTlsStream<TcpStream>>;
type Incoming = Option<Result<Message, tokio_tungstenite::tungstenite::Error>>;

/// WS_SEND_WAIT_SECONDS, also used for connecting and IP discovery.
const WAIT: Duration = Duration::from_secs(10);
/// No session description within this long fails the handshake.
const HANDSHAKE: Duration = Duration::from_secs(30);
const RESUME_ATTEMPTS: u32 = 5;
const RESUME_DELAY: Duration = Duration::from_secs(1);
/// Resumes in a row Discord never confirms (RESUMED) before the session is lost.
const UNCONFIRMED_RESUMES: u8 = 3;
/// The close code sent when a heartbeat goes unacknowledged.
const MISSED_ACK: u16 = 4000;
/// DAVE_WAIT_SECONDS: how long media waits for the DAVE group before going out transport-only.
const DAVE_WAIT: Duration = Duration::from_secs(60);
/// How long after the session description the members are taken as known: with nobody else
/// in the session there is nobody to encrypt for, and media is not held (`wait_dave_ready`).
const DAVE_SETTLE: Duration = Duration::from_secs(1);

/// VOICE_TERMINAL_CLOSE_CODES: the session cannot be resumed after these.
const fn terminal(code: u16) -> bool {
    matches!(code, 4003 | 4004 | 4006 | 4009 | 4011 | 4012 | 4014 | 4016 | 4017 | 4020..=4022)
}

/// TLS with an explicit provider, so no process-wide rustls default is needed.
#[expect(deprecated, reason = "ring is the only rustls provider available offline; aws-lc-rs is not vendored")]
static TLS: LazyLock<Option<Connector>> = LazyLock::new(|| {
    let roots = rustls::RootCertStore { roots: webpki_roots::TLS_SERVER_ROOTS.to_vec() };
    let config = rustls::ClientConfig::builder_with_provider(Arc::new(rustls::crypto::ring::default_provider()))
        .with_safe_default_protocol_versions()
        .inspect_err(|e| error!("voice TLS setup failed: {e}"))
        .ok()?
        .with_root_certificates(roots)
        .with_no_client_auth();
    Some(Connector::Rustls(Arc::new(config)))
});

async fn send(ws: &mut Ws, msg: Message) -> Option<()> {
    match timeout(WAIT, ws.send(msg)).await {
        Ok(Ok(())) => Some(()),
        Ok(Err(e)) => {
            warn!("voice websocket send failed: {e}");
            None
        }
        Err(_) => {
            warn!("voice websocket send timed out");
            None
        }
    }
}

/// Open the websocket and send IDENTIFY, or RESUME with `seq`.
async fn open(info: &ConnectInfo, seq: Option<i64>) -> Option<Ws> {
    let mut url =
        if info.endpoint.contains("://") { info.endpoint.clone() } else { format!("wss://{}/", info.endpoint) };
    url.push(if url.contains('?') { '&' } else { '?' });
    url.push_str("v=8");
    let connecting = connect_async_tls_with_config(url, None, false, TLS.clone());
    let mut ws = match timeout(WAIT, connecting).await {
        Ok(Ok((ws, _))) => ws,
        Ok(Err(e)) => {
            warn!("voice websocket connect failed: {e}");
            return None;
        }
        Err(_) => {
            warn!("voice websocket connect timed out");
            return None;
        }
    };
    debug!(resume = seq.is_some(), "voice websocket open, identifying");
    send(&mut ws, info.login(seq)).await?;
    Some(ws)
}

struct State<'a> {
    info: &'a ConnectInfo,
    events: &'a Events,
    requests: mpsc::Receiver<Submission>,
    frames: mpsc::Receiver<Submission<Encoded>>,
    queue: media::Queue,
    ready: Option<Ready>,
    socket: Option<Arc<UdpSocket>>,
    media: Option<MediaSession>,
    dave: Dave,
    /// Last sequence number seen, acknowledged in heartbeats and RESUME.
    seq: i64,
    unconfirmed: u8,
    /// A RESUME was sent on this websocket: unconfirmed by this time, the websocket is dropped
    /// (and counts towards [`UNCONFIRMED_RESUMES`]), media or not.
    confirm_by: Option<Instant>,
    wanted: bool,
    latency: Option<Duration>,
    /// When the wait for media to be allowed began (the session description, or a DAVE reinit
    /// after [`Event::MediaHeld`]), until [`Event::MediaReady`] was sent.
    described: Option<Instant>,
}

/// Run one connection until it is lost or `stop` is cancelled.
pub async fn run(
    info: ConnectInfo,
    requests: mpsc::Receiver<Submission>,
    frames: mpsc::Receiver<Submission<Encoded>>,
    events: &Events,
    stop: &CancellationToken,
) {
    // A Go Live stream's MLS group is its RTC server ID minus one (gateway.py's dave_channel_id).
    let group = info
        .rtc_server_id
        .as_ref()
        .map_or_else(|| info.channel_id.parse().ok(), |id| id.parse::<u64>().ok()?.checked_sub(1));
    let (Some(group), Ok(user)) = (group, info.user_id.parse()) else {
        error!("voice connection needs numeric user and channel IDs");
        let _ = events.send(Event::Disconnected { code: None, will_resume: false });
        return;
    };
    let (queue, rx) = mpsc::channel(media::QUEUE);
    let mut state = State {
        info: &info,
        events,
        requests,
        frames,
        queue,
        ready: None,
        socket: None,
        media: None,
        dave: Dave::new(user, group),
        seq: -1,
        unconfirmed: 0,
        confirm_by: None,
        wanted: false,
        latency: None,
        described: None,
    };
    tokio::select! {
        () = media::transmit(rx) => {}
        () = state.connect(stop) => {}
    }
}

#[derive(Default)]
struct Heartbeat {
    interval: Duration,
    next: Option<Instant>,
    sent: Option<Instant>,
}

enum Exit {
    /// The websocket ended, with the close code if there was one.
    Drop(Option<u16>),
    /// The handshake cannot succeed.
    Fatal,
}

impl State<'_> {
    async fn connect(&mut self, stop: &CancellationToken) {
        let Some(initial) = stop.run_until_cancelled(Box::pin(open(self.info, None))).await else { return };
        let Some(mut ws) = initial else {
            let _ = self.events.send(Event::Disconnected { code: None, will_resume: false });
            return;
        };
        let deadline = Instant::now() + HANDSHAKE;
        loop {
            let Some(exit) = stop.run_until_cancelled(self.listen(&mut ws, deadline)).await else {
                let normal = CloseFrame { code: CloseCode::Normal, reason: "".into() };
                let _ = timeout(Duration::from_secs(1), ws.close(Some(normal))).await;
                return;
            };
            let code = match exit {
                Exit::Drop(code) => code,
                Exit::Fatal => None,
            };
            info!(?code, "voice websocket closed");
            let will_resume = match exit {
                Exit::Fatal => false,
                Exit::Drop(Some(code)) if terminal(code) => false,
                Exit::Drop(_) if self.unconfirmed >= UNCONFIRMED_RESUMES => {
                    error!("{} resumes in a row were never confirmed; giving up", self.unconfirmed);
                    false
                }
                Exit::Drop(_) => true,
            };
            let _ = self.events.send(Event::Disconnected { code, will_resume });
            if !will_resume {
                error!(?code, "voice session lost");
                return;
            }
            drop(ws);
            let Some(next) = stop.run_until_cancelled(self.resume(deadline)).await.flatten() else {
                error!(?code, "voice session lost: resume failed");
                return;
            };
            ws = next;
            self.unconfirmed += 1;
            self.confirm_by = Some(Instant::now() + WAIT);
            info!("voice websocket reopened, resuming");
        }
    }

    /// Reopen the websocket and RESUME, while media keeps flowing over UDP.
    async fn resume(&mut self, deadline: Instant) -> Option<Ws> {
        let info = self.info;
        let seq = self.seq;
        let mut retry = Box::pin(async move {
            for attempt in 1..=RESUME_ATTEMPTS {
                if let Some(ws) = open(info, Some(seq)).await {
                    return Some(ws);
                }
                warn!("voice resume attempt {attempt}/{RESUME_ATTEMPTS} failed");
                if attempt < RESUME_ATTEMPTS {
                    sleep(RESUME_DELAY).await;
                }
            }
            None
        });
        // Control requests wait for the new websocket; UDP has its own lifetime.
        let mut buf = vec![0; 65536];
        loop {
            tokio::select! {
                next = &mut retry => return next,
                () = sleep_until(deadline), if self.media.is_none() => return None,
                Some(item) = self.frames.recv() => self.frame(item).await,
                () = Self::feedback(self.media.as_mut(), self.socket.as_ref(), &mut buf, self.events) => {}
            }
        }
    }

    async fn frame(&mut self, (input, reply): Submission<Encoded>) {
        let frame = straw_rtp::Frame { data: &input.data, timestamp: Some(input.ts), independent: input.independent };
        let result = match &mut self.media {
            Some(m) => m.frame(&mut self.dave, input.codec, frame).await,
            None => Err(Error::Unavailable),
        };
        let _ = reply.send(result);
    }

    /// Read one datagram from the media server and act on its RTCP feedback.
    async fn feedback(
        media: Option<&mut MediaSession>,
        socket: Option<&Arc<UdpSocket>>,
        buf: &mut [u8],
        events: &Events,
    ) {
        let (Some(m), Some(socket)) = (media, socket) else { return std::future::pending().await };
        match socket.recv(buf).await {
            Ok(n) => {
                if let Err(e) = m.feedback(&buf[..n], events).await {
                    debug!("could not read an RTCP packet ({n} bytes): {e}");
                }
            }
            Err(e) => debug!("UDP receive failed: {e}"),
        }
    }

    /// Send a heartbeat, or give up on the websocket when the last one went unanswered.
    async fn beat(&mut self, ws: &mut Ws, beat: &mut Heartbeat) -> Option<()> {
        if beat.sent.is_some() {
            warn!("no voice heartbeat ACK; dropping the websocket");
            let close = CloseFrame { code: MISSED_ACK.into(), reason: "".into() };
            let _ = timeout(Duration::from_secs(5), ws.close(Some(close))).await;
            return None;
        }
        let now = Instant::now();
        beat.sent = Some(now);
        beat.next = Some(now + beat.interval);
        send(ws, packet(3, json!({ "t": millis(), "seq_ack": self.seq }))).await?;
        if let Some(socket) = &self.socket {
            // A bare RTCP header keeps the UDP binding warm (send_udp_keepalive).
            let _ = socket.send(&[0x80, 0xc8, 0, 0]).await;
        }
        Some(())
    }

    async fn listen(&mut self, ws: &mut Ws, deadline: Instant) -> Exit {
        let mut beat = Heartbeat::default();
        let mut buf = vec![0; 65536];
        loop {
            let check = self.media_check();
            tokio::select! {
                () = sleep_until(deadline), if self.media.is_none() => {
                    error!("voice handshake timed out: no session description received");
                    return Exit::Fatal;
                }
                () = sleep_until(self.confirm_by.unwrap_or(deadline)), if self.confirm_by.is_some() => {
                    warn!("the voice resume was not confirmed within {}s; dropping the websocket", WAIT.as_secs());
                    self.confirm_by = None;
                    return Exit::Drop(None);
                }
                () = sleep_until(beat.next.unwrap_or(deadline)), if beat.next.is_some() => {
                    let missed = beat.sent.is_some();
                    if self.beat(ws, &mut beat).await.is_none() {
                        return Exit::Drop(missed.then_some(MISSED_ACK));
                    }
                }
                Some(item) = self.frames.recv() => self.frame(item).await,
                () = Self::feedback(self.media.as_mut(), self.socket.as_ref(), &mut buf, self.events) => {}
                () = sleep_until(check.unwrap_or(deadline)), if check.is_some() => {
                    self.check_media_ready();
                }
                Some((req, reply)) = self.requests.recv() => {
                    let result = self.request(ws, req).await;
                    let lost = matches!(result, Err(Error::Unavailable)) && self.media.is_some();
                    let _ = reply.send(result);
                    if lost {
                        return Exit::Drop(None);
                    }
                }
                msg = ws.next() => {
                    let exit = self.message(ws, msg, &mut beat).await;
                    self.check_media_ready();
                    if let Some(exit) = exit {
                        return exit;
                    }
                }
            }
        }
    }

    /// Dispatch one websocket message; Some ends this websocket.
    async fn message(&mut self, ws: &mut Ws, msg: Incoming, beat: &mut Heartbeat) -> Option<Exit> {
        let msg = match msg {
            Some(Ok(msg)) => msg,
            Some(Err(e)) => {
                warn!("voice websocket read failed: {e}");
                return Some(Exit::Drop(None));
            }
            None => return Some(Exit::Drop(None)),
        };
        let replies = match msg {
            Message::Close(frame) => {
                let _ = timeout(WAIT, ws.flush()).await;
                return Some(Exit::Drop(frame.map(|f| u16::from(f.code))));
            }
            Message::Text(raw) => {
                let Ok(v) = serde_json::from_str::<Value>(&raw) else {
                    warn!("voice websocket sent malformed JSON");
                    return None;
                };
                let Some(op) = v["op"].as_u64().and_then(|x| u8::try_from(x).ok()) else {
                    warn!("voice websocket sent a packet without an op");
                    return None;
                };
                if let Some(seq) = v["seq"].as_i64() {
                    self.seq = seq;
                }
                let Some(replies) = self.text(op, &v["d"], beat).await else { return Some(Exit::Fatal) };
                replies
            }
            Message::Binary(b) if b.len() >= 3 => {
                self.seq = i64::from(u16::from_be_bytes([b[0], b[1]]));
                debug!(op = b[2], bytes = b.len(), seq = self.seq, "recv binary op");
                self.dave.binary(b[2], &b[3..])
            }
            _ => return None,
        };
        for reply in replies {
            if send(ws, reply).await.is_none() {
                return Some(Exit::Drop(None));
            }
        }
        None
    }

    async fn request(&mut self, ws: &mut Ws, req: Request) -> Result<(), Error> {
        let paced = match req {
            Request::Bitrate(bits) => Some(straw_rtp::Command::Bitrate(bits)),
            Request::Flush => Some(straw_rtp::Command::Flush),
            Request::Speak(_) | Request::Video(_) => None,
        };
        if let Some(command) = paced {
            return self.queue.send(command).await.map_err(|_| Error::Unavailable);
        }
        let m = self.media.as_mut().ok_or(Error::Unavailable)?;
        let msg = match req {
            Request::Speak(active) => {
                // Voice channels speak as microphone (1), Go Live streams as soundshare (2).
                let flag = if self.info.rtc_server_id.is_some() { 2 } else { 1 };
                packet(5, json!({ "speaking": if active { flag } else { 0 }, "delay": 0, "ssrc": m.audio_id }))
            }
            Request::Video(attrs) => m.video(attrs),
            Request::Bitrate(_) | Request::Flush => return Ok(()),
        };
        send(ws, msg).await.ok_or(Error::Unavailable)
    }

    /// Handle one JSON op. None fails the handshake; otherwise the replies to send.
    async fn text(&mut self, op: u8, d: &Value, beat: &mut Heartbeat) -> Option<Vec<Message>> {
        let mut out = vec![];
        match op {
            8 => {
                if let Some(ms) = d["heartbeat_interval"].as_f64().filter(|v| (1.0..=86_400_000.0).contains(v)) {
                    beat.interval = Duration::from_secs_f64(ms / 1000.0);
                    beat.next = Some(Instant::now());
                    beat.sent = None;
                } else {
                    warn!("HELLO without a usable heartbeat interval");
                }
            }
            6 => self.ack(beat),
            9 => {
                info!("voice session resumed");
                self.unconfirmed = 0;
                self.confirm_by = None;
                let _ = self.events.send(Event::Resumed);
            }
            2 if self.media.is_none() => out.extend(self.ready(d).await?),
            4 if self.media.is_none() => out.extend(self.description(d)?),
            15 => self.sink_wants(d),
            11 | 13 | 21 | 22 | 24 => out.extend(self.dave.text(op, d)),
            _ => debug!(op, "voice op has no handler"),
        }
        Some(out)
    }

    /// When to look again at whether media may go out (`wait_dave_ready`'s timeouts).
    fn media_check(&self) -> Option<Instant> {
        let since = self.described?;
        let settled = since + DAVE_SETTLE;
        Some(if Instant::now() < settled { settled } else { since + DAVE_WAIT })
    }

    /// Send [`Event::MediaReady`] once the DAVE group is up (or DAVE is off, or nobody else is
    /// in the session, or the wait ran out), as Python holds media in `wait_dave_ready`.
    fn check_media_ready(&mut self) {
        if self.dave.take_reinit() && self.media.is_some() && self.described.is_none() {
            // It was ready: a new session has no key, so what goes out now would not be
            // end-to-end encrypted. Hold again, under the same rules as the first wait.
            warn!("the DAVE session was made again: media held until its group is up");
            self.described = Some(Instant::now());
            let _ = self.events.send(Event::MediaHeld);
        }
        let Some(since) = self.described else { return };
        let waited = since.elapsed();
        if self.dave.media_ready() {
            info!(waited_ms = waited.as_millis(), "media may go out: the DAVE group is up, or DAVE is off");
        } else if waited >= DAVE_SETTLE && !self.dave.others() {
            info!("media may go out: nobody else is in the session to encrypt for");
        } else if waited >= DAVE_WAIT {
            warn!("no DAVE group after {}s, sending transport-only", DAVE_WAIT.as_secs());
        } else {
            return;
        }
        self.described = None;
        let _ = self.events.send(Event::MediaReady);
    }

    fn ack(&mut self, beat: &mut Heartbeat) {
        if let Some(start) = beat.sent.take() {
            let sample = start.elapsed();
            // HEARTBEAT_SMOOTHING = 0.2
            let latency = self.latency.map_or(sample, |prev| (prev * 4 + sample) / 5);
            self.latency = Some(latency);
            let _ = self.events.send(Event::Stats(latency));
        }
    }

    /// READY: IP discovery, then SELECT_PROTOCOL. None fails the handshake.
    async fn ready(&mut self, d: &Value) -> Option<Option<Message>> {
        let r = match serde_json::from_value::<Ready>(d.clone()) {
            Ok(r) => r,
            Err(e) => {
                warn!("bad READY payload: {e}");
                return Some(None);
            }
        };
        let video = r.streams.as_ref().and_then(|s| s.first()).map(|s| s.ssrc);
        info!(ssrc = r.ssrc, ?video, "voice ready");
        if video.is_none() {
            warn!("no video stream allocated; video cannot be sent");
        }
        let Some(mode) = r.mode() else {
            error!(offered = ?r.modes, "voice server offers no mode we support");
            return None;
        };
        let (socket, address, port) = match timeout(WAIT, media::discover(&r)).await {
            Ok(Some(found)) => found,
            Ok(None) => return None,
            Err(_) => {
                error!("no IP discovery response within {WAIT:?}");
                return None;
            }
        };
        info!(mode, "ip discovery done, selecting protocol");
        let select = r.select(&address, port, mode, self.info.video_codec);
        self.socket = Some(socket);
        self.ready = Some(r);
        Some(Some(select))
    }

    /// SESSION_DESCRIPTION: keys, codec, the video withdrawal and DAVE's key package.
    fn description(&mut self, d: &Value) -> Option<Vec<Message>> {
        let desc = match serde_json::from_value::<Description>(d.clone()) {
            Ok(desc) => desc,
            Err(e) => {
                warn!("bad SESSION_DESCRIPTION payload: {e}");
                return Some(vec![]);
            }
        };
        let mut m = MediaSession::new(self.ready.take()?, &desc, self.info, self.socket.clone()?, self.queue.clone())?;
        info!(mode = desc.mode, dave = desc.dave_protocol_version, codec = ?m.codec, "session description");
        let mut out = vec![m.video(None)];
        if self.info.camera {
            info!("announcing camera video to the server");
            out.push(m.video(Some(crate::VideoAttributes::default())));
        }
        out.extend(self.dave.session_description(desc.dave_protocol_version));
        let _ = self.events.send(Event::Ready(m.codec));
        self.media = Some(m);
        self.described = Some(Instant::now());
        Some(out)
    }

    /// Op 15: a viewer newly wanting our video gets a key frame.
    fn sink_wants(&mut self, d: &Value) {
        let Some(m) = &self.media else { return };
        let wanted = d.get(m.stream.ssrc.to_string()).unwrap_or(&d["any"]);
        let wants = wanted.as_f64().is_some_and(|q| q > 0.0);
        debug!(%d, "media sink wants");
        if wants && !self.wanted && m.stream.ssrc != 0 {
            info!(ssrc = m.stream.ssrc, "video is newly wanted; requesting a key frame");
            let _ = self.events.send(Event::KeyframeRequested);
        }
        self.wanted = wants;
    }
}
