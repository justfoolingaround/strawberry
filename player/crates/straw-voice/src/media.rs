//! UDP: IP discovery, the paced send task, and the media session (senders, key, RTCP).
use crate::{
    Codec, Error, Event, Events, VideoAttributes,
    dave::Dave,
    wire::{self, Description, Ready, Stream},
};
use std::{
    net::{IpAddr, Ipv4Addr, Ipv6Addr},
    sync::Arc,
    time::{Duration, SystemTime, UNIX_EPOCH},
};
use straw_rtp::{Command, Feedback, Frame, Media, Mode, NackGate, Pacer, Sender, Transport};
use tokio::{
    net::UdpSocket,
    sync::mpsc,
    time::{Instant, sleep},
};
use tracing::{debug, info, warn};

/// Datagrams waiting for the pacer task.
pub const QUEUE: usize = 256;
/// Datagrams the pacer may hold before it stops taking more, so backpressure reaches the submitter.
const BACKLOG: usize = 512;
/// UDP_SEND_BUFFER_BYTES: room for a key frame's burst.
const SEND_BUFFER: usize = 4 << 20;
/// RTX_CACHE_MAX_PACKETS.
const RTX_HISTORY: usize = 16384;
/// INITIAL_LITE_NONCE is incremented before its first use.
const FIRST_NONCE: u32 = 0x8000_0001;
const OPUS_PT: u8 = 120;

/// Unix time in milliseconds.
pub fn millis() -> u64 {
    SystemTime::now().duration_since(UNIX_EPOCH).unwrap_or_default().as_millis() as u64
}

/// Bind, connect to the media server and learn our public address (`_setup_udp`).
pub async fn discover(r: &Ready) -> Option<(Arc<UdpSocket>, String, u16)> {
    let local = match r.ip {
        IpAddr::V4(_) => IpAddr::V4(Ipv4Addr::UNSPECIFIED),
        IpAddr::V6(_) => IpAddr::V6(Ipv6Addr::UNSPECIFIED),
    };
    let socket = UdpSocket::bind((local, 0)).await.inspect_err(|e| warn!("UDP bind failed: {e}")).ok()?;
    socket.connect((r.ip, r.port)).await.inspect_err(|e| warn!("UDP connect failed: {e}")).ok()?;
    if let Err(e) = socket2::SockRef::from(&socket).set_send_buffer_size(SEND_BUFFER) {
        debug!("could not raise the UDP send buffer: {e}");
    }
    info!(local = ?socket.local_addr().ok(), "udp socket bound, sending ip discovery request");
    socket.send(&wire::discovery(r.ssrc)).await.inspect_err(|e| warn!("UDP send failed: {e}")).ok()?;
    let mut buf = [0; 74];
    loop {
        let n = socket.recv(&mut buf).await.inspect_err(|e| warn!("UDP receive failed: {e}")).ok()?;
        if let Some(found) = wire::discovered(&buf[..n]) {
            info!("ip discovery: {}:{}", found.0, found.1);
            return Some((Arc::new(socket), found.0, found.1));
        }
    }
}

type Datagram = (Arc<UdpSocket>, Vec<u8>);
/// The pacer task's input.
pub type Queue = mpsc::Sender<Command<Datagram>>;

/// The video streams whose current picture has begun to go out and not ended (by SSRC).
#[derive(Default)]
struct Unfinished(Vec<u32>);

impl Unfinished {
    /// Note a video datagram going out: its RTP marker ends the picture.
    fn note(&mut self, datagram: &[u8]) {
        let Some((ssrc, last)) = Self::header(datagram) else { return };
        self.0.retain(|open| *open != ssrc);
        if !last {
            self.0.push(ssrc);
        }
    }

    fn header(datagram: &[u8]) -> Option<(u32, bool)> {
        let ssrc = datagram.get(8..12)?.try_into().ok()?;
        Some((u32::from_be_bytes(ssrc), datagram[1] & 0x80 != 0))
    }

    /// Drop what `pacer` holds, except the rest of these pictures: cut short, they would run
    /// into the next one at the viewer.
    fn finish_only(&self, pacer: &mut Pacer<Datagram>) {
        let mut open = self.0.clone();
        pacer.flush(|kind, (_, datagram)| {
            let Some((ssrc, last)) = Self::header(datagram) else { return false };
            let begun = kind == Media::Video && open.contains(&ssrc);
            if begun && last {
                open.retain(|s| *s != ssrc);
            }
            begun
        });
    }
}

/// Send paced datagrams until every queue sender is gone.
///
/// `straw_rtp::Pacer::run` drains its input without limit; this loop stops reading at
/// [`BACKLOG`] so a stalled socket pushes back on the frames being submitted.
pub async fn transmit(mut input: mpsc::Receiver<Command<Datagram>>) {
    let start = Instant::now();
    let now = || start.elapsed().as_secs_f64();
    let mut pacer = Pacer::<Datagram>::default();
    let mut queued = 0;
    let mut failed = false;
    let mut unfinished = Unfinished::default();
    let mut out = async |(socket, data): Datagram| {
        if let Err(e) = socket.send(&data).await
            && !std::mem::replace(&mut failed, true)
        {
            warn!("UDP send failed ({e}); dropping packets from now on");
        }
    };
    loop {
        if let Some(datagram) = pacer.pop(now()) {
            queued -= 1;
            unfinished.note(&datagram.1);
            out(datagram).await;
            continue;
        }
        let delay = pacer.delay(now());
        tokio::select! {
            () = sleep(Duration::from_secs_f64(delay.unwrap_or_default())), if delay.is_some() => {}
            item = input.recv(), if queued < BACKLOG => match item {
                None => break,
                Some(Command::ArmOrder) => pacer.arm_order(),
                Some(Command::Bitrate(bits)) => {
                    pacer.set_interval(straw_rtp::interval_for(bits));
                    info!(bits, interval_ms = pacer.interval() * 1000.0, "video pacing follows the target bitrate");
                }
                Some(Command::Flush) => {
                    let held = pacer.len();
                    unfinished.finish_only(&mut pacer);
                    queued = pacer.len();
                    debug!(dropped = held - queued, kept = queued, "queued media flushed");
                }
                Some(Command::Send(kind, datagram)) => match pacer.submit(now(), kind, datagram) {
                    Some(datagram) => out(datagram).await,
                    None => queued += 1,
                },
            }
        }
    }
}

/// Everything negotiated for media: SSRCs, senders, the transport key.
pub struct MediaSession {
    pub audio_id: u32,
    pub stream: Stream,
    pub codec: Codec,
    audio: Sender,
    video: Sender,
    key: Transport,
    gate: NackGate,
    start: Instant,
    socket: Arc<UdpSocket>,
    queue: Queue,
    epoch: Option<u64>,
}

impl MediaSession {
    pub fn new(
        r: Ready,
        d: &Description,
        info: &crate::ConnectInfo,
        socket: Arc<UdpSocket>,
        queue: Queue,
    ) -> Option<Self> {
        let Some(mode) = wire::mode(&d.mode) else {
            warn!(mode = d.mode, "server selected an unsupported transport mode");
            return None;
        };
        let stream = r.streams.unwrap_or_default().into_iter().next().unwrap_or_default();
        let codec = wire::negotiated(d.video_codec.as_deref(), info.video_codec);
        let pt = wire::payload_type(codec);
        let mut video = Sender::new(codec, pt, stream.ssrc);
        if !info.video_extension {
            video.extension = None;
        }
        if let Some(ext) = &mut video.extension {
            // "video" on Go Live too, as the Python client sends it (see NOTES.md).
            ext.stream_type = wire::EXTENSION_STREAM_TYPE.into();
            if let Some(rid) = stream.rid.as_ref().filter(|s| !s.is_empty()) {
                ext.rid.clone_from(rid);
            }
        }
        let history = if info.rtx { RTX_HISTORY } else { 0 };
        video.configure_rtx(pt + 1, stream.rtx_ssrc, history).ok()?;
        Some(Self {
            audio_id: r.ssrc,
            audio: Sender::new(Codec::Opus, OPUS_PT, r.ssrc),
            video,
            codec,
            stream,
            key: Transport::new(if mode == wire::AES { Mode::Aes } else { Mode::XChaCha }, &d.secret_key, FIRST_NONCE),
            socket,
            queue,
            gate: NackGate::default(),
            start: Instant::now(),
            epoch: None,
        })
    }

    /// The op 12 announcement (or withdrawal) for `attrs`.
    pub fn video(&mut self, attrs: Option<VideoAttributes>) -> tokio_tungstenite::tungstenite::Message {
        if let Some(a) = attrs {
            info!(
                width = a.width,
                height = a.height,
                fps = a.fps,
                bitrate = a.bitrate,
                ssrc = self.stream.ssrc,
                rtx = self.stream.rtx_ssrc,
                "video stream announced"
            );
            self.video.packetizer.resolution = Some((a.width, a.height));
        }
        wire::video(self.audio_id, &self.stream, attrs)
    }

    async fn enqueue(&self, kind: Media, data: Vec<u8>) -> Result<(), Error> {
        self.queue.send(Command::Send(kind, (self.socket.clone(), data))).await.map_err(|_| Error::Unavailable)
    }

    /// DAVE encrypt, packetize, seal and queue one frame (the order in sinks.py).
    pub async fn frame(&mut self, dave: &mut Dave, codec: Codec, frame: Frame<'_>) -> Result<(), Error> {
        let (sender, kind) = if codec == Codec::Opus {
            (&mut self.audio, Media::Audio)
        } else if codec == self.codec && self.stream.ssrc != 0 {
            (&mut self.video, Media::Video)
        } else {
            return Err(straw_rtp::Error::Invalid.into());
        };
        let epoch = dave.epoch();
        let batch = sender.send(frame, dave, &mut self.key, millis(), None)?;
        if self.epoch != epoch {
            // The first frames under a new DAVE key must not be reordered by the pacer.
            self.epoch = epoch;
            let _ = self.queue.send(Command::ArmOrder).await;
        }
        for data in batch.media {
            self.enqueue(kind, data).await?;
        }
        if let Some(data) = batch.report {
            self.enqueue(Media::Control, data).await?;
        }
        Ok(())
    }

    /// RTCP from the media server: NACKs are answered with RTX, PLI/FIR become an event.
    pub async fn feedback(&mut self, data: &[u8], events: &Events) -> Result<(), straw_rtp::Error> {
        // RR, RTPFB and PSFB; Python also decrypts SR but only counts it.
        if !matches!(data.get(1), Some(201 | 205 | 206)) {
            return Ok(());
        }
        let body = self.key.open_rtcp(data)?;
        for fb in straw_rtp::feedback(&body)? {
            match fb {
                Feedback::Pli(id) | Feedback::Fir(id, _) if id != 0 && id == self.stream.ssrc => {
                    info!(ssrc = id, "key frame requested by RTCP");
                    let _ = events.send(Event::KeyframeRequested);
                }
                Feedback::Nack(id, lost) => {
                    let now = self.start.elapsed().as_secs_f64();
                    let resent = self.video.retransmit(id, &lost, &mut self.gate, now, millis(), &mut self.key)?;
                    debug!(ssrc = id, requested = lost.len(), resent = resent.len(), "nack");
                    for data in resent {
                        let _ = self.enqueue(Media::Video, data).await;
                    }
                }
                _ => {}
            }
        }
        Ok(())
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    /// A bare RTP header: `n` as the sequence number, the marker on a picture's last packet.
    fn packet(n: u8, last: bool) -> Vec<u8> {
        vec![0x80, if last { 0xE5 } else { 0x65 }, 0, n, 0, 0, 0, 0, 0, 0, 0, 7]
    }

    #[tokio::test]
    async fn a_flush_lets_the_picture_being_sent_finish_and_drops_the_rest() {
        let viewer = UdpSocket::bind("127.0.0.1:0").await.unwrap();
        let socket = Arc::new(UdpSocket::bind("127.0.0.1:0").await.unwrap());
        socket.connect(viewer.local_addr().unwrap()).await.unwrap();
        let (queue, input) = mpsc::channel(QUEUE);
        let sending = tokio::spawn(transmit(input));
        // Slow enough that the flush finds most of both pictures still queued.
        queue.send(Command::Bitrate(1)).await.unwrap();
        let send = async |kind, n, last| {
            queue.send(Command::Send(kind, (Arc::clone(&socket), packet(n, last)))).await.unwrap();
        };
        for (n, last) in [(1, false), (2, false), (3, true), (4, false), (5, true)] {
            send(Media::Video, n, last).await;
        }
        let mut buf = [0; 64];
        viewer.recv(&mut buf).await.unwrap();
        let mut got = vec![buf[3]];
        queue.send(Command::Flush).await.unwrap();
        send(Media::Video, 6, true).await;
        while got.last() != Some(&6) {
            viewer.recv(&mut buf).await.unwrap();
            got.push(buf[3]);
        }
        assert_eq!(got, [1, 2, 3, 6], "the begun picture whole, the waiting one not at all");
        drop(queue);
        sending.await.unwrap();
    }
}
