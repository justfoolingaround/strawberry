//! Voice gateway payloads: what Python's payload builders put on the wire, and the
//! incoming payloads we read. Golden vectors in `tests/golden/gen_voice.json`.
use crate::{Codec, ConnectInfo, VideoAttributes};
use serde::Deserialize;
use serde_json::{Value, json};
use std::net::IpAddr;
use tokio_tungstenite::tungstenite::Message;

pub const AES: &str = "aead_aes256_gcm_rtpsize";
pub const XCHACHA: &str = "aead_xchacha20_poly1305_rtpsize";
/// The stream type in the video header extension: "video" for a camera and for Go Live alike,
/// which is what the Python client sends and Discord accepts (IDENTIFY still says "screen").
pub const EXTENSION_STREAM_TYPE: &str = "video";
/// SUPPORTED_MODES, most preferred first.
const MODES: [&str; 2] = [AES, XCHACHA];

/// VIDEO_CODECS in advertisement order: codec, name, payload type, priority. RTX is pt + 1.
const CODECS: [(Codec, &str, u8, u16); 5] = [
    (Codec::H264, "H264", 105, 3000),
    (Codec::H265, "H265", 103, 2000),
    (Codec::Vp8, "VP8", 107, 4000),
    (Codec::Vp9, "VP9", 109, 5000),
    (Codec::Av1, "AV1", 101, 1000),
];

/// A JSON message: `{"op": op, "d": d}`.
pub fn packet(op: u8, d: Value) -> Message {
    let mut envelope = json!({ "op": op });
    envelope["d"] = d;
    Message::text(envelope.to_string())
}

/// A binary message: the opcode byte, then the payload.
pub fn binary(op: u8, data: &[u8]) -> Message {
    Message::binary([&[op], data].concat())
}

/// The transport mode for a name we support.
pub fn mode(name: &str) -> Option<&'static str> {
    MODES.into_iter().find(|m| *m == name)
}

/// The RTP payload type of a video codec.
pub fn payload_type(codec: Codec) -> u8 {
    CODECS.iter().find(|c| c.0 == codec).map_or(105, |c| c.2)
}

/// `set_video_codec`: the server's pick if we know it, else what we asked for (H264 on auto).
pub fn negotiated(server: Option<&str>, requested: Option<Codec>) -> Codec {
    let known = CODECS.iter().find(|(_, name, ..)| server.is_some_and(|s| s.eq_ignore_ascii_case(name)));
    known.map_or_else(|| requested.unwrap_or(Codec::H264), |c| c.0)
}

/// The 74-byte IP discovery request for `ssrc`.
pub fn discovery(ssrc: u32) -> [u8; 74] {
    let mut buf = [0; 74];
    buf[..4].copy_from_slice(&[0, 1, 0, 70]);
    buf[4..8].copy_from_slice(&ssrc.to_be_bytes());
    buf
}

/// Our address and port from an IP discovery response, if `data` is one.
pub fn discovered(data: &[u8]) -> Option<(String, u16)> {
    if data.len() < 74 || data[..2] != [0, 2] {
        return None;
    }
    let address = std::str::from_utf8(&data[8..72]).ok()?.split('\0').next()?;
    address.parse::<IpAddr>().ok()?;
    Some((address.to_owned(), u16::from_be_bytes([data[72], data[73]])))
}

impl ConnectInfo {
    /// "screen" for Go Live, "video" for a voice channel's camera.
    pub(crate) fn stream_type(&self) -> &'static str {
        if self.rtc_server_id.is_some() { "screen" } else { "video" }
    }

    /// IDENTIFY, or RESUME when a sequence number to acknowledge is given.
    pub(crate) fn login(&self, seq: Option<i64>) -> Message {
        let server = self.rtc_server_id.as_ref().or(self.guild_id.as_ref()).unwrap_or(&self.channel_id);
        let mut d = json!({ "server_id": server, "session_id": self.session_id, "token": self.token });
        if let Some(n) = seq {
            d["seq_ack"] = json!(n);
            return packet(7, d);
        }
        d["user_id"] = json!(self.user_id);
        d["max_dave_protocol_version"] = json!(davey::DAVE_PROTOCOL_VERSION);
        d["video"] = json!(true);
        d["streams"] = json!([{ "type": self.stream_type(), "rid": "100", "quality": 100 }]);
        packet(0, d)
    }
}

/// A stream entry of READY: the SSRCs the server allocated for our video.
#[derive(Deserialize, Default)]
pub struct Stream {
    pub ssrc: u32,
    pub rtx_ssrc: u32,
    pub rid: Option<String>,
}

/// Op 2.
#[derive(Deserialize)]
pub struct Ready {
    pub ssrc: u32,
    pub ip: IpAddr,
    pub port: u16,
    #[serde(default)]
    pub modes: Vec<String>,
    pub streams: Option<Vec<Stream>>,
    rtc_connection_id: Option<String>,
    experiments: Option<Vec<String>>,
}

/// Op 4.
#[derive(Deserialize)]
pub struct Description {
    pub mode: String,
    pub secret_key: [u8; 32],
    pub video_codec: Option<String>,
    #[serde(default)]
    pub dave_protocol_version: u16,
}

impl Ready {
    /// `usable_modes(offered)[0]`: our most preferred mode the server offers.
    pub fn mode(&self) -> Option<&'static str> {
        MODES.into_iter().find(|m| self.modes.iter().any(|s| s == m))
    }

    /// SELECT_PROTOCOL with our discovered address and the codecs we advertise.
    pub fn select(&self, address: &str, port: u16, mode: &str, choice: Option<Codec>) -> Message {
        let mut codecs =
            vec![json!({ "name": "opus", "type": "audio", "priority": 1000, "clockRate": 48000, "payload_type": 120 })];
        for (codec, name, pt, priority) in CODECS {
            if choice.is_none_or(|c| c == codec) {
                codecs.push(json!({
                    "name": name, "type": "video", "priority": priority, "clockRate": 90000,
                    "payload_type": pt, "rtx_payload_type": pt + 1, "encode": true, "decode": true
                }));
            }
        }
        let mut d =
            json!({ "protocol": "udp", "codecs": codecs, "data": { "address": address, "port": port, "mode": mode } });
        if let Some(id) = self.rtc_connection_id.as_ref().filter(|s| !s.is_empty()) {
            d["rtc_connection_id"] = json!(id);
        }
        if let Some(ex) = self.experiments.as_ref().filter(|v| !v.is_empty()) {
            d["experiments"] = json!(ex);
        }
        packet(1, d)
    }
}

/// Op 12: announce our video stream with its limits, or withdraw it (`set_video_state`).
pub fn video(audio: u32, s: &Stream, attrs: Option<VideoAttributes>) -> Message {
    let Some(a) = attrs else {
        return packet(12, json!({ "audio_ssrc": audio, "video_ssrc": 0, "rtx_ssrc": 0, "streams": [] }));
    };
    let stream = json!({
        "type": "video", "rid": "100", "ssrc": s.ssrc, "active": true, "quality": 100, "rtx_ssrc": s.rtx_ssrc,
        "max_bitrate": a.bitrate, "max_framerate": a.fps,
        "max_resolution": { "type": "fixed", "width": a.width, "height": a.height }
    });
    packet(12, json!({ "audio_ssrc": audio, "video_ssrc": s.ssrc, "rtx_ssrc": s.rtx_ssrc, "streams": [stream] }))
}

#[cfg(test)]
mod tests {
    use super::*;

    fn golden() -> Value {
        serde_json::from_str(include_str!("../tests/golden/gen_voice.json")).unwrap()
    }

    fn json(msg: &Message) -> Value {
        serde_json::from_str(msg.to_text().unwrap()).unwrap()
    }

    fn info(live: bool) -> ConnectInfo {
        ConnectInfo {
            endpoint: "localhost".into(),
            guild_id: Some("3".into()),
            channel_id: "2".into(),
            rtc_server_id: live.then(|| "4".into()),
            user_id: "1".into(),
            session_id: "dummy".into(),
            token: "dummy".into(),
            video_codec: None,
            camera: false,
            rtx: true,
            video_extension: true,
        }
    }

    #[test]
    fn binary_envelopes() {
        for op in [26, 28] {
            assert_eq!(json!(binary(op, b"dummy").into_data().as_ref()), golden()[op.to_string()]);
        }
    }

    #[test]
    fn identify_and_resume() {
        assert_eq!(json(&info(false).login(None)), golden()["voice"]);
        assert_eq!(json(&info(true).login(None)), golden()["identify"]);
        assert_eq!(json(&info(true).login(Some(7))), golden()["resume"]);
    }

    #[test]
    fn select_protocol_and_video() {
        let ready: Ready = serde_json::from_value(json!({
            "ssrc": 10, "ip": "127.0.0.1", "port": 1, "modes": [XCHACHA, AES],
            "rtc_connection_id": "dummy", "experiments": ["test"]
        }))
        .unwrap();
        assert_eq!(ready.mode(), Some(AES));
        assert_eq!(json(&ready.select("127.0.0.1", 1234, AES, None)), golden()["select"]);
        let stream = Stream { ssrc: 11, rtx_ssrc: 12, rid: None };
        assert_eq!(json(&video(10, &stream, Some(VideoAttributes::default()))), golden()["video"]);
        assert_eq!(json(&video(10, &stream, None)), golden()["withdraw"]);
    }

    #[test]
    fn modes_and_codecs() {
        let only: Ready =
            serde_json::from_value(json!({"ssrc":1,"ip":"::1","port":1,"modes":[XCHACHA,"xsalsa20_poly1305"]}))
                .unwrap();
        assert_eq!(only.mode(), Some(XCHACHA));
        let none: Ready = serde_json::from_value(json!({"ssrc":1,"ip":"::1","port":1})).unwrap();
        assert_eq!(none.mode(), None);
        assert_eq!(negotiated(Some("vp9"), None), Codec::Vp9);
        assert_eq!(negotiated(Some("unknown"), Some(Codec::Av1)), Codec::Av1);
        assert_eq!(negotiated(None, None), Codec::H264);
        let select = json(&only.select("127.0.0.1", 1, XCHACHA, Some(Codec::Vp8)));
        assert_eq!(select["d"]["codecs"].as_array().unwrap().len(), 2);
        assert_eq!(select["d"]["codecs"][1]["rtx_payload_type"], 108);
        assert!(select["d"].get("experiments").is_none());
    }

    #[test]
    fn ip_discovery() {
        assert_eq!(json!(discovery(10).to_vec()), golden()["discovery"]);
        let mut reply = [0; 74];
        reply[1] = 2;
        reply[8..17].copy_from_slice(b"192.0.2.1");
        reply[72..].copy_from_slice(&5000_u16.to_be_bytes());
        assert_eq!(discovered(&reply), Some(("192.0.2.1".into(), 5000)));
        assert_eq!(discovered(&reply[..73]), None);
        reply[1] = 1;
        assert_eq!(discovered(&reply), None);
    }
}
