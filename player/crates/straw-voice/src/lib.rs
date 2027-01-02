//! # Straw Voice
//!
//! One Discord voice or Go Live media connection, Lavalink-style: the caller forwards the
//! gateway's voice/stream server fields in a [ConnectInfo]; [VoiceConnection::connect] does
//! everything from the voice websocket (v8) down: IDENTIFY/RESUME, heartbeats, IP discovery,
//! SELECT_PROTOCOL, DAVE (via davey) and paced, sealed RTP over UDP (via straw-rtp).
//!
//! Wait for [Event::MediaReady] before submitting frames: frames sent earlier go out unencrypted
//! (or not at all) while the DAVE group is still forming. The wire behaviour follows the Python
//! client in `src/strawberry/core/transport/`; see NOTES.md for where it deliberately differs.
mod dave;
mod gateway;
mod media;
mod wire;

pub use straw_rtp::Codec;
use tokio::sync::{mpsc, oneshot};
use tokio_util::sync::CancellationToken;

/// Forwarded gateway fields. IDs are decimal strings. Deliberately not `Debug`: it holds the token.
pub struct ConnectInfo {
    /// Bare host or websocket endpoint.
    pub endpoint: String,
    /// Guild, or None for a call.
    pub guild_id: Option<String>,
    /// Voice channel.
    pub channel_id: String,
    /// Stream server ID selects Go Live and derives its MLS group.
    pub rtc_server_id: Option<String>,
    /// Local user.
    pub user_id: String,
    /// Voice state session.
    pub session_id: String,
    /// Private gateway credential.
    pub token: String,
    /// None advertises all video codecs.
    pub video_codec: Option<Codec>,
    /// Announce a camera immediately after negotiation.
    pub camera: bool,
    /// Answer NACKs with retransmissions on the RTX stream (`rtx_enabled`).
    pub rtx: bool,
    /// Put Discord's header extension on video packets (`video_extension`).
    pub video_extension: bool,
}

/// Announced video limits.
#[derive(Clone, Copy)]
pub struct VideoAttributes {
    /// Pixel width.
    pub width: u16,
    /// Pixel height.
    pub height: u16,
    /// Frames per second.
    pub fps: u32,
    /// Maximum bits per second.
    pub bitrate: u32,
}
impl Default for VideoAttributes {
    fn default() -> Self {
        Self { width: 1280, height: 720, fps: 30, bitrate: 10_000_000 }
    }
}

/// Connection notifications.
#[derive(Debug)]
pub enum Event {
    /// UDP transport established with the selected video codec.
    Ready(Codec),
    /// Media may go out now: the DAVE group is up with a key (or DAVE is off, nobody else is in
    /// the session, or the 60 s wait for the group ran out). Sent once, after [Event::Ready].
    MediaReady,
    /// Server confirmed session continuity.
    Resumed,
    /// Websocket ended. After `will_resume: true`, either [Event::Resumed] or [Event::Closed] follows.
    Disconnected {
        /// Remote close or local heartbeat timeout.
        code: Option<u16>,
        /// Whether a resume will be attempted.
        will_resume: bool,
    },
    /// Video refresh requested by receiver.
    KeyframeRequested,
    /// Smoothed gateway round trip time.
    Stats(std::time::Duration),
    /// All network work has stopped.
    Closed,
}

/// Submission errors contain no gateway payloads.
#[derive(Debug, thiserror::Error)]
pub enum Error {
    /// No transport is available.
    #[error("voice transport unavailable")]
    Unavailable,
    /// Invalid or unsupported frame.
    #[error(transparent)]
    Media(#[from] straw_rtp::Error),
}
enum Request {
    Speak(bool),
    Video(Option<VideoAttributes>),
}
struct Encoded {
    data: Vec<u8>,
    codec: Codec,
    ts: u32,
    independent: bool,
}
type Submission<T = Request> = (T, oneshot::Sender<Result<(), Error>>);
type Events = mpsc::UnboundedSender<Event>;

/// Owning connection handle. Dropping it cancels the connection.
pub struct VoiceConnection {
    input: mpsc::Sender<Submission>,
    frames: mpsc::Sender<Submission<Encoded>>,
    cancel: CancellationToken,
    task: Option<tokio::task::JoinHandle<()>>,
}
impl Drop for VoiceConnection {
    fn drop(&mut self) {
        self.cancel.cancel();
    }
}
impl VoiceConnection {
    /// Start negotiation under a child of the caller's cancellation token.
    #[must_use]
    #[expect(clippy::needless_pass_by_value, reason = "owned token is part of the player API")]
    pub fn connect(info: ConnectInfo, cancel: CancellationToken) -> (Self, mpsc::UnboundedReceiver<Event>) {
        let cancel = cancel.child_token();
        let stop = cancel.clone();
        let (input, rx) = mpsc::channel(32);
        let (frames, media) = mpsc::channel(32);
        let (events, out) = mpsc::unbounded_channel();
        let task = tokio::spawn(async move {
            Box::pin(gateway::run(info, rx, media, &events, &stop)).await;
            let _ = events.send(Event::Closed);
        });
        (Self { input, frames, cancel, task: Some(task) }, out)
    }
    async fn submit<T>(input: &mpsc::Sender<Submission<T>>, req: T) -> Result<(), Error> {
        let (tx, rx) = oneshot::channel();
        input.send((req, tx)).await.map_err(|_| Error::Unavailable)?;
        rx.await.unwrap_or(Err(Error::Unavailable))
    }
    /// Submit one Opus packet at a 48 kHz RTP timestamp.
    pub async fn send_audio(&self, opus: impl Into<Vec<u8>>, ts: u32) -> Result<(), Error> {
        Self::submit(&self.frames, Encoded { data: opus.into(), codec: Codec::Opus, ts, independent: true }).await
    }
    /// Submit one access unit at a 90 kHz RTP timestamp.
    pub async fn send_video(
        &self,
        data: impl Into<Vec<u8>>,
        codec: Codec,
        ts: u32,
        independent: bool,
    ) -> Result<(), Error> {
        if codec == Codec::Opus {
            return Err(straw_rtp::Error::Invalid.into());
        }
        Self::submit(&self.frames, Encoded { data: data.into(), codec, ts, independent }).await
    }
    /// Set microphone or stream speaking state.
    pub async fn set_speaking(&self, active: bool) -> Result<(), Error> {
        Self::submit(&self.input, Request::Speak(active)).await
    }
    /// Announce video, or withdraw it with None.
    pub async fn update_video(&self, attrs: Option<VideoAttributes>) -> Result<(), Error> {
        Self::submit(&self.input, Request::Video(attrs)).await
    }
    /// Cancel and join the entire connection.
    pub async fn close(mut self) {
        self.cancel.cancel();
        if let Some(task) = self.task.take() {
            let _ = task.await;
        }
    }
}
