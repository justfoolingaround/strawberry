//! A fake voice server on 127.0.0.1, modelled on the voice parts of
//! `tests/support/fake_discord.py`: the voice websocket (v8), the UDP media endpoint
//! (IP discovery, then `aead_*_rtpsize` RTP it opens with the negotiated key) and, for
//! DAVE, the voice gateway's MLS external sender plus a viewer that joins the group.
#![allow(dead_code, reason = "each test binary uses a different part of the fake")]
use aes_gcm::{
    Aes256Gcm,
    aead::{Aead, KeyInit, Payload},
};
use chacha20poly1305::XChaCha20Poly1305;
use futures_util::{SinkExt, StreamExt};
use openmls::prelude::{
    tls_codec::{Deserialize as _, Serialize as _},
    *,
};
use openmls_basic_credential::SignatureKeyPair;
use openmls_rust_crypto::OpenMlsRustCrypto;
use serde_json::{Value, json};
use straw_voice::{ConnectInfo, Event, VoiceConnection};
use tokio::{
    net::{TcpListener, TcpStream, UdpSocket},
    sync::mpsc::UnboundedReceiver,
    time::{Duration, timeout},
};
use tokio_tungstenite::{
    WebSocketStream, accept_hdr_async,
    tungstenite::{
        Message,
        handshake::server::{Request, Response},
    },
};
use tokio_util::sync::CancellationToken;

pub type Socket = WebSocketStream<TcpStream>;
pub const KEY: [u8; 32] = [5; 32];
pub const AES: &str = "aead_aes256_gcm_rtpsize";
pub const XCHACHA: &str = "aead_xchacha20_poly1305_rtpsize";
pub const LIMIT: Duration = Duration::from_secs(10);
/// READY's SSRCs, as the Python fake hands them out.
pub const AUDIO: u32 = 10;
pub const VIDEO: u32 = 11;
pub const RTX: u32 = 12;
pub const USER: u64 = 1;
pub const CHANNEL: u64 = 2;
pub const VIEWER: u64 = 9;

pub fn golden(name: &str) -> Value {
    serde_json::from_str::<Value>(include_str!("../golden/gen_voice.json")).unwrap()[name].clone()
}

pub async fn read(ws: &mut Socket) -> Value {
    loop {
        match ws.next().await.unwrap().unwrap() {
            Message::Text(raw) => return serde_json::from_str(&raw).unwrap(),
            Message::Binary(b) => panic!("expected JSON, got binary op {}", b[0]),
            _ => {}
        }
    }
}

/// The next binary message: (op, payload).
pub async fn read_binary(ws: &mut Socket) -> (u8, Vec<u8>) {
    loop {
        match ws.next().await.unwrap().unwrap() {
            Message::Binary(b) => return (b[0], b[1..].to_vec()),
            Message::Text(raw) => panic!("expected binary, got {raw}"),
            _ => {}
        }
    }
}

pub async fn write(ws: &mut Socket, v: Value) {
    ws.send(Message::text(v.to_string())).await.unwrap();
}

/// A server binary message: sequence number, opcode, payload.
pub async fn write_binary(ws: &mut Socket, seq: u16, op: u8, payload: &[u8]) {
    ws.send(Message::binary([&seq.to_be_bytes()[..], &[op], payload].concat())).await.unwrap();
}

pub async fn accept(tcp: &TcpListener) -> Socket {
    let (stream, _) = tcp.accept().await.unwrap();
    accept_hdr_async(stream, |req: &Request, res: Response| {
        assert_eq!(req.uri().query(), Some("v=8"));
        Ok(res)
    })
    .await
    .unwrap()
}

/// Dummy credentials; `live` makes it a Go Live stream connection (RTC server 4).
pub fn info(tcp: &TcpListener, live: bool, camera: bool) -> ConnectInfo {
    ConnectInfo {
        endpoint: format!("ws://{}/", tcp.local_addr().unwrap()),
        user_id: USER.to_string(),
        channel_id: CHANNEL.to_string(),
        guild_id: Some("3".into()),
        rtc_server_id: live.then(|| "4".into()),
        session_id: "dummy".into(),
        token: "dummy".into(),
        camera,
        video_codec: None,
        rtx: true,
        video_extension: true,
    }
}

pub struct Client {
    pub tcp: TcpListener,
    pub ws: Socket,
    pub conn: VoiceConnection,
    pub events: UnboundedReceiver<Event>,
}

/// Start a connection and take its IDENTIFY.
pub async fn start(live: bool, camera: bool) -> (Client, Value) {
    let tcp = TcpListener::bind("127.0.0.1:0").await.unwrap();
    let (conn, events) = VoiceConnection::connect(info(&tcp, live, camera), CancellationToken::new());
    let mut ws = accept(&tcp).await;
    let identify = read(&mut ws).await;
    (Client { tcp, ws, conn, events }, identify)
}

pub async fn next_event(events: &mut UnboundedReceiver<Event>) -> Event {
    timeout(LIMIT, events.recv()).await.unwrap().expect("event stream ended")
}

/// HELLO, then READY with the offered `modes`; answers IP discovery and returns the
/// UDP peer (connected to the client) and the client's SELECT_PROTOCOL.
pub async fn ready(ws: &mut Socket, modes: &[&str]) -> (UdpSocket, Value) {
    let udp = UdpSocket::bind("127.0.0.1:0").await.unwrap();
    write(ws, json!({"op":8,"seq":7,"d":{"heartbeat_interval":30000}})).await;
    let mut beat = read(ws).await;
    let t = beat["d"]["t"].clone();
    assert!(t.as_u64().unwrap() > 1_600_000_000_000, "heartbeat t is Unix milliseconds");
    beat["d"]["t"] = json!(1000);
    assert_eq!(beat, golden("heartbeat"));
    write(ws, json!({"op":6,"d":{"t":t}})).await;
    write(
        ws,
        json!({"op":2,"d":{"ssrc":AUDIO,"ip":"127.0.0.1","port":udp.local_addr().unwrap().port(),
        "modes":modes,"streams":[{"type":"video","rid":"100","ssrc":VIDEO,"rtx_ssrc":RTX,"active":false,"quality":100}],
        "rtc_connection_id":"dummy","experiments":["test"]}}),
    )
    .await;
    let mut buf = [0; 100];
    let (n, from) = udp.recv_from(&mut buf).await.unwrap();
    assert_eq!(json!(buf[..n]), golden("discovery"));
    udp.connect(from).await.unwrap();
    buf[1] = 2;
    buf[8..17].copy_from_slice(b"127.0.0.1");
    buf[72..74].copy_from_slice(&1234_u16.to_be_bytes());
    udp.send(&buf[..74]).await.unwrap();
    let select = read(ws).await;
    (udp, select)
}

/// One received RTP packet, transport-decrypted.
pub struct Rtp {
    pub pt: u8,
    pub marker: bool,
    pub sequence: u16,
    pub timestamp: u32,
    pub ssrc: u32,
    pub payload: Vec<u8>,
}

/// Open an `aead_*_rtpsize` packet; the extension elements are stripped from the payload.
pub fn open(mode: &str, packet: &[u8]) -> Rtp {
    let n = packet.len();
    let csrc = 4 * usize::from(packet[0] & 15);
    let extended = packet[0] & 16 != 0;
    let clear = 12 + csrc + if extended { 4 } else { 0 };
    let skip = if extended { 4 * usize::from(u16::from_be_bytes([packet[clear - 2], packet[clear - 1]])) } else { 0 };
    let mut nonce = [0; 24];
    nonce[..4].copy_from_slice(&packet[n - 4..]);
    let payload = Payload { aad: &packet[..clear], msg: &packet[clear..n - 4] };
    let plain = match mode {
        AES => Aes256Gcm::new((&KEY).into()).decrypt((&nonce[..12]).into(), payload),
        _ => XChaCha20Poly1305::new((&KEY).into()).decrypt((&nonce).into(), payload),
    }
    .expect("the negotiated key opens the packet");
    Rtp {
        pt: packet[1] & 127,
        marker: packet[1] & 128 != 0,
        sequence: u16::from_be_bytes([packet[2], packet[3]]),
        timestamp: u32::from_be_bytes(packet[4..8].try_into().unwrap()),
        ssrc: u32::from_be_bytes(packet[8..12].try_into().unwrap()),
        payload: plain[skip..].to_vec(),
    }
}

/// The next RTP packet, skipping RTCP (sender reports, keepalives).
pub async fn receive(udp: &UdpSocket, mode: &str) -> Rtp {
    let mut buf = [0; 1500];
    loop {
        let n = timeout(LIMIT, udp.recv(&mut buf)).await.unwrap().unwrap();
        if (192..=223).contains(&buf[1]) {
            continue;
        }
        return open(mode, &buf[..n]);
    }
}

/// The voice gateway's MLS identity, signing the proposals clients obey
/// (after davey's `TestExternalSender`, itself ported from libdave).
pub struct ExternalSender {
    provider: OpenMlsRustCrypto,
    group: GroupId,
    signer: SignatureKeyPair,
    sender: openmls::prelude::ExternalSender,
}

impl ExternalSender {
    pub fn new(group: u64) -> Self {
        let suite = Ciphersuite::MLS_128_DHKEMP256_AES128GCM_SHA256_P256;
        let signer = SignatureKeyPair::new(suite.signature_algorithm()).unwrap();
        let sender = openmls::prelude::ExternalSender::new(
            signer.public().into(),
            BasicCredential::new(vec![0x00, 0x01, 0x01, 0x00]).into(),
        );
        Self {
            provider: OpenMlsRustCrypto::default(),
            group: GroupId::from_slice(&group.to_be_bytes()),
            signer,
            sender,
        }
    }

    /// The op 25 payload.
    pub fn package(&self) -> Vec<u8> {
        self.sender.tls_serialize_detached().unwrap()
    }

    /// The op 27 payload: append a proposal adding the owner of `key_package`.
    pub fn propose_add(&self, epoch: u64, key_package: &[u8]) -> Vec<u8> {
        let key_package = KeyPackageIn::tls_deserialize_exact_bytes(key_package)
            .unwrap()
            .validate(self.provider.crypto(), ProtocolVersion::Mls10)
            .unwrap();
        let message = ExternalProposal::new_add::<OpenMlsRustCrypto>(
            key_package,
            self.group.clone(),
            GroupEpoch::from(epoch),
            &self.signer,
            SenderExtensionIndex::new(0),
        )
        .unwrap();
        let proposal = VLBytes::new(message.tls_serialize_detached().unwrap()).tls_serialize_detached().unwrap();
        [&[0][..], &proposal].concat()
    }
}

/// Split op 28's `commit + welcome`, concatenated without a length, by parsing the commit.
pub fn split_commit_welcome(data: &[u8]) -> (Vec<u8>, Vec<u8>) {
    let mut rest = data;
    MlsMessageIn::tls_deserialize(&mut rest).expect("op 28 starts with an MLS commit");
    (data[..data.len() - rest.len()].to_vec(), rest.to_vec())
}
