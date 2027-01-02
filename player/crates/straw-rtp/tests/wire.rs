//! Python wire fixtures and transport integration tests.
use serde_json::Value;
use std::borrow::Cow;
use straw_rtp::*;

const MS: u64 = 1_700_000_000_123;

fn vectors() -> Value {
    serde_json::from_str(include_str!("golden/wire.json")).unwrap()
}
fn hex(s: &str) -> Vec<u8> {
    (0..s.len()).step_by(2).map(|i| u8::from_str_radix(&s[i..i + 2], 16).unwrap()).collect()
}
fn bytes(v: &Value) -> Vec<u8> {
    hex(v.as_str().unwrap())
}
fn transport(mode: Mode, first: u32) -> Transport {
    Transport::new(mode, &std::array::from_fn(|i| i as u8), first)
}
fn frame(data: &[u8]) -> Frame<'_> {
    Frame { data, timestamp: None, independent: true }
}

#[test]
fn python_payloads() {
    for case in vectors()["cases"].as_array().unwrap() {
        let codec = match case[0].as_str().unwrap() {
            "H264" => Codec::H264,
            "H265" => Codec::H265,
            "VP8" => Codec::Vp8,
            "VP9" => Codec::Vp9,
            "AV1" => Codec::Av1,
            "opus" => Codec::Opus,
            _ => unreachable!(),
        };
        let mut p = Packetizer::default();
        p.resolution = serde_json::from_value(case[3].clone()).unwrap();
        let budget = case[2].as_u64().unwrap() as usize;
        let data = bytes(&case[1]);
        let packets = p.packetize(codec, &data, bytes(&case[4]).first().copied(), budget).unwrap();
        assert!(packets.iter().all(|p| p.len() <= budget));
        assert_eq!(packets, case[5].as_array().unwrap().iter().map(bytes).collect::<Vec<_>>(), "{codec:?}");
    }
}

#[test]
fn python_headers_extensions_reports_and_sealing() {
    let extensions = [
        None,
        Some(Extension::default()),
        Some(Extension { rich: false, ..Extension::default() }),
        Some(Extension { rid: "éabcdefghijklmnopq".into(), stream_type: "screen".into(), repaired: true, rich: true }),
        Some(Extension { rid: "é".into(), stream_type: String::new(), ..Extension::default() }),
    ];
    for (i, case) in vectors()["packets"].as_array().unwrap().iter().enumerate() {
        let control = i == extensions.len();
        let plain = if control {
            sender_report(42, 1234, 3, 456, MS)
        } else {
            Header { pt: 100, marker: i != 0, sequence: 65535, timestamp: 1234, ssrc: 42 }
                .packet(extensions[i].as_ref(), 65535, MS, b"abc")
                .unwrap()
        };
        assert_eq!(plain, bytes(&case[0]));
        for (index, mode) in [(1, Mode::XChaCha), (2, Mode::Aes)] {
            let mut key = transport(mode, 0x8123_4567);
            let mut sealed = if control { key.seal_rtcp(plain.clone()) } else { key.seal_rtp(plain.clone()) }.unwrap();
            assert_eq!(sealed, bytes(&case[index]));
            if control {
                assert_eq!(key.open_rtcp(&sealed).unwrap(), plain);
                for j in [0, 9, 29, 47] {
                    sealed[j] ^= 1;
                    assert!(key.open_rtcp(&sealed).is_err());
                    sealed[j] ^= 1;
                }
            }
        }
    }
}

#[test]
fn descriptors_and_random_access() {
    let mut p = Packetizer::default();
    for i in 0..=32768_u16 {
        let packets = p.packetize(Codec::Vp8, b"ab", None, 5).unwrap();
        assert_eq!(&packets[0][2..4], &(i | 0x8000).to_be_bytes());
        assert_eq!(packets[1][0], 128);
    }
    assert!(Codec::H264.independent(&hex("000001670100000168010000016501")).unwrap());
    assert!(!Codec::H264.independent(&[101]).unwrap());
    assert!(Codec::H265.independent(&hex("4001000001420100000144010000012601")).unwrap());
    assert!(Codec::Av1.independent(&hex("12000a0101")).unwrap());
}

#[test]
fn rejects_bad_sizes() {
    let mut p = Packetizer::default();
    for (codec, data, budget) in [
        (Codec::Av1, "320301", 60),
        (Codec::Av1, "3280", 60),
        (Codec::H265, "02", 30),
        (Codec::Opus, "abcd", 1),
        (Codec::Vp8, "11", 4),
        (Codec::H264, "650101", 2),
    ] {
        assert!(p.packetize(codec, &hex(data), None, budget).is_err());
    }
}

#[test]
fn compound_control() {
    let data = hex(concat!(
        "81c9000700000001",
        "0000002a0100000200000003000000040000000500000006",
        "81cd0003000000010000002affff8001",
        "8fcd0002000000010000002a",
        "81ce0002000000010000002a",
        "84ce000400000001000000000000002a07000000"
    ));
    let events = feedback(&data).unwrap();
    let [Feedback::Receiver(rr), Feedback::Nack(42, seq), Feedback::Pli(42), Feedback::Fir(42, 7)] = events.as_slice()
    else {
        panic!("{events:?}")
    };
    assert_eq!(rr.ssrc(), 1);
    assert_eq!(rr.report_blocks().next().unwrap().ssrc(), 42);
    assert_eq!(seq, &[65535, 0, 15]);
    assert!(feedback(&data[..data.len() - 1]).is_err());
    assert!(feedback(&hex("81cd000100000001")).is_err());
}

#[test]
fn nack_padding_and_gate() {
    let data = hex("a1cd0004000000010000002a0003000200000004");
    assert!(matches!(feedback(&data).unwrap().as_slice(),[Feedback::Nack(42,v)] if v==&[3,5]));
    let mut g = NackGate::default();
    for _ in 0..6 {
        assert_eq!(g.allow(10.0, 100), 64);
    }
    assert_eq!(g.allow(10.5, 100), 16);
    assert_eq!(g.allow(10.9, 1), 0);
    assert_eq!(g.allow(11.0, 1), 1);
}

#[test]
fn opus_cadence_and_counter_wrap() {
    let mut s = Sender::new(Codec::Opus, 120, 42);
    let mut key = transport(Mode::Aes, u32::MAX);
    for i in 0..101 {
        let b = s.send(frame(b"opus"), &mut Passthrough, &mut key, MS, None).unwrap();
        assert_eq!(b.media[0][..2], [128, 120]);
        assert_eq!(s.timestamp, (i + 1) * 960);
        assert_eq!(b.report.is_some(), i % 50 == 0);
        if let Some(report) = b.report {
            if i == 0 {
                assert_eq!(&report[44..], &[0; 4]);
            }
            assert_eq!(key.open_rtcp(&report).unwrap(), sender_report(42, i * 960, i + 1, (i + 1) * 4, MS));
        }
    }
}

#[test]
fn video_rollover_and_mtu() {
    let mut s = Sender::new(Codec::H264, 100, 42);
    s.timestamp = u32::MAX - 1;
    s.sequence = 65534;
    assert_eq!(s.budget(), 1120);
    let mut key = transport(Mode::XChaCha, 1);
    let b = s.send(frame(&[101; 1121]), &mut Passthrough, &mut key, MS, None).unwrap();
    assert_eq!(b.media[0].len(), MTU);
    assert_eq!(&b.media[0][1..4], &[100, 255, 255]);
    assert_eq!(&b.media[1][1..4], &[228, 0, 0]);
    assert_eq!(s.timestamp, 2998);
    assert!(s.send(frame(&[101]), &mut Passthrough, &mut key, MS, None).unwrap().report.is_some());
    assert_eq!(Codec::Vp9.ticks_at(1.0, 0.5), 135_000);
}

struct Replace;
impl FrameTransform for Replace {
    fn transform<'a>(&mut self, codec: Codec, f: Frame<'a>) -> Result<Cow<'a, [u8]>, Error> {
        assert_eq!(codec, Codec::Vp9);
        assert!(f.independent);
        Ok(Cow::Owned(vec![0x82; 1200]))
    }
}
#[test]
fn transform_precedes_fragmentation() {
    let mut s = Sender::new(Codec::Vp9, 100, 42);
    let mut key = transport(Mode::Aes, 1);
    let mut f = frame(&[0x86]);
    f.timestamp = Some(900);
    let b = s.send(f, &mut Replace, &mut key, MS, Some(950)).unwrap();
    assert_eq!(b.media.len(), 2);
    let mut payload = vec![0x82; 1120];
    payload[0] = 0x48;
    let expected = Header { pt: 100, marker: false, sequence: 1, timestamp: 900, ssrc: 42 }
        .packet(s.extension.as_ref(), 0, MS, &payload)
        .unwrap();
    assert_eq!(transport(Mode::Aes, 1).seal_rtp(expected).unwrap(), b.media[0]);
    assert_eq!(key.open_rtcp(&b.report.unwrap()).unwrap(), sender_report(42, 950, 2, 1202, MS));
}

#[test]
fn python_rtx_and_eviction() {
    let mut s = Sender::new(Codec::H264, 100, 42);
    s.configure_rtx(101, 43, 2).unwrap();
    let mut key = transport(Mode::XChaCha, 1);
    for _ in 0..3 {
        s.send(frame(b"\x65abc"), &mut Passthrough, &mut key, MS, None).unwrap();
    }
    let mut gate = NackGate::default();
    assert!(s.retransmit(8, &[3], &mut gate, 1.0, MS, &mut key).unwrap().is_empty());
    let got = s.retransmit(42, &[1, 3], &mut gate, 1.0, MS, &mut key).unwrap();
    assert_eq!(got, vec![bytes(&vectors()["rtx"][0])]);
    s.send(frame(&[101; 1118]), &mut Passthrough, &mut key, MS, None).unwrap();
    assert_eq!(s.retransmit(42, &[4], &mut gate, 1.0, MS, &mut key).unwrap()[0].len(), MTU);
}

#[test]
fn authenticated_nack_and_rtx_limits() {
    let mut s = Sender::new(Codec::Vp8, 100, 42);
    let mut key = transport(Mode::Aes, 1);
    let mut gate = NackGate::default();
    let packet = key.seal_rtcp(hex("81cd0003000000010000002a00010000")).unwrap();
    let plain = key.open_rtcp(&packet).unwrap();
    let [Feedback::Nack(ssrc, lost)] = &feedback(&plain).unwrap()[..] else { panic!() };
    s.configure_rtx(101, 0, 10).unwrap();
    s.send(frame(b"a"), &mut Passthrough, &mut key, MS, None).unwrap();
    assert!(s.retransmit(*ssrc, lost, &mut gate, 1.0, MS, &mut key).unwrap().is_empty());
    s.configure_rtx(101, 43, 10).unwrap();
    s.send(frame(b"b"), &mut Passthrough, &mut key, MS, None).unwrap();
    let mut names = vec![1; 64];
    names.extend([2; 80]);
    assert_eq!(s.retransmit(*ssrc, &names, &mut gate, 1.0, MS, &mut key).unwrap().len(), 64);
}
