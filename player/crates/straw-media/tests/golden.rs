//! Synthetic contract checks.
#![allow(clippy::float_cmp)]
use bytes::Bytes;
use serde_json::{Value, json};
use straw_media::*;
fn vectors() -> Value {
    serde_json::from_str(include_str!("golden/media.json")).unwrap()
}
fn codec(value: &Value) -> Codec {
    match value.as_str().unwrap() {
        "H264" => Codec::H264,
        "H265" => Codec::H265,
        "VP8" => Codec::Vp8,
        "VP9" => Codec::Vp9,
        "AV1" => Codec::Av1,
        _ => unreachable!(),
    }
}
fn number(v: &Value) -> u32 {
    v.as_u64().unwrap() as u32
}
fn rate(n: u32) -> Rational {
    Rational::new(n, 1)
}
#[test]
fn cadence() {
    for row in vectors()["cadence"].as_array().unwrap() {
        let mut state = Cadence::new(rate(number(&row[2])));
        let base = Rational::new(number(&row[1]), number(&row[0]));
        let expected = row[3].as_str().unwrap();
        let actual: String = (0..expected.len())
            .map(|i| if state.keep(MediaTime::from_ticks(i as i64, base)) { 'K' } else { 'D' })
            .collect();
        assert_eq!(actual, expected);
    }
    assert_eq!(source_rate(None), rate(30));
    let precise = Rational::new(100_001, 3001);
    assert_eq!(source_rate(Some(precise)), precise);
    assert_eq!(average_rate(0.0), rate(30));
    assert_eq!(average_rate(60_000.0 / 1001.0), Rational::new(60_000, 1001));
}
#[test]
fn jumps() {
    for (times, expected, due) in [
        (vec![Some(0), Some(1874), Some(1875)], "KDK", 0.5),
        (vec![Some(0), None, Some(1000), Some(2500)], "KKDK", 0.5),
        (vec![Some(0), Some(7500), Some(-2500), Some(-11000)], "KKKK", -0.85),
        (vec![Some(0), Some(-7500)], "KD", 0.25),
    ] {
        let mut c = Cadence::new(rate(4));
        let decisions: String =
            times.into_iter().map(|t| if c.keep(t.map(|v| MediaTime(v * 100_000))) { 'K' } else { 'D' }).collect();
        assert_eq!(decisions, expected);
        assert_eq!(c.due(), Some(due));
    }
}
fn dropper() -> DropAhead {
    DropAhead::new(Codec::H264, true, rate(60), rate(30), &[1, 0, 0, 0, 3])
}
#[test]
fn live_load() {
    let mut load = EncodeLoad::default();
    assert!(load.record(3.0, 1.0));
    let mut c = Cadence::new(rate(30));
    let mut drop = dropper();
    assert!(!c.select(Some(MediaTime(0)), 1.0, &mut drop, Some(&mut load)));
    assert!(c.select(Some(MediaTime(1_000_000_000)), 1.0, &mut drop, Some(&mut load)));
    assert!(!c.select(Some(MediaTime(1_040_000_000)), 1.0, &mut drop, Some(&mut load)));
    assert!(c.select(None, 1.0, &mut drop, None));
    load.record(0.0, 1.0);
    assert!(load.record(0.0, 1.0));
}
#[test]
fn fit() {
    let hd = (1280, 720);
    let full = (1920, 1080);
    for (coded, display, sar, small, large) in [
        ((1920, 1088), Some(full), (1, 1), hd, full),
        ((1440, 1080), None, (1, 1), (960, 720), (1440, 1080)),
        ((640, 480), None, (1, 1), (960, 720), (1440, 1080)),
        ((3840, 1600), None, (1, 1), (1280, 533), (1920, 800)),
        ((1280, 600), None, (1, 1), (1280, 600), (1920, 900)),
        ((1440, 1080), None, (4, 3), hd, full),
        ((720, 480), None, (8, 9), (960, 720), (1440, 1080)),
        (full, None, (1, 1), hd, full),
    ] {
        for (size, active) in [(hd, small), (full, large)] {
            let source = Source { coded, display, sar: Rational::new(sar.0, sar.1), format: "yuv420p", range: 1 };
            let target = Target { size, mode: Scale::default() };
            let plan = geometry(source, target);
            assert_eq!(plan.visible, display.unwrap_or(coded));
            assert_eq!(plan.active, active);
            assert_eq!(plan.pad[..2], [(size.0 - active.0) / 2, (size.1 - active.1) / 2]);
            assert_eq!(plan.scale.is_none(), plan.visible == active);
            assert_eq!(geometry(Source { range: 2, ..source }, target).scale, Some(Scale::Bicubic));
        }
    }
    assert_eq!(transfer(true, full, hd), Transfer::CopyOut);
    assert_eq!(transfer(false, full, hd), Transfer::Software);
    assert_eq!(plane(&[1, 2, 0, 3, 4, 0, 0, 0, 0], 3, 2, 2).unwrap(), [1, 2, 3, 4]);
}
fn request() -> Request<'static> {
    Request {
        codec: Codec::H264,
        size: (1920, 1080),
        time_base: Rational::new(1, 90_000),
        fps: 60,
        bitrate: 6_000_000,
        maximum: 0,
        cpus: 32,
        preset: None,
        crf: None,
        quality: "balanced",
    }
}
#[test]
fn software() {
    let default = recipe("software", Request::new(Codec::H264, (1280, 720), rate(1))).unwrap();
    assert_eq!(default.gop, 30);
    assert!(default.options["x264-params"].starts_with("vbv-maxrate=8000:vbv-bufsize=528:"));
    for row in vectors()["options"].as_array().unwrap() {
        let r = Request {
            codec: codec(&row[0]),
            quality: row[1].as_str().unwrap(),
            bitrate: number(&row[2]),
            fps: number(&row[3]),
            ..request()
        };
        let result = recipe("software", r).unwrap();
        assert_eq!(json!(result.options), row[4]);
        assert_eq!(result.threads, Some(8));
        assert_eq!(result.gop, if r.fps == 0 { 60 } else { r.fps });
    }
    let r = Request { codec: Codec::H265, maximum: 7_000_000, ..request() };
    let plan = recipe("h264_nvenc", r).unwrap();
    assert_eq!(plan.encoder, "libx265");
    assert_eq!((plan.bitrate, plan.peak, plan.buffer_bits), (Some(6_000_000), Some(7_000_000), Some(200_000)));
    let custom = recipe("software", Request { preset: Some(1), crf: Some(2), quality: "high", ..r }).unwrap();
    assert_eq!(custom.bitrate, None);
    assert_eq!(custom.options["crf"], "20");
    assert_eq!(custom.options["preset"], "faster");
}
#[test]
fn hardware() {
    for (name, expected) in vectors()["hardware"].as_object().unwrap() {
        let p = recipe(name, request()).unwrap();
        assert_eq!(
            json!({"declared_fps":p.declared_fps,"bit_rate":p.bitrate,"max_bit_rate":p.peak,"buffer_bits":p.buffer_bits,"profile":p.profile,"pix_fmt":p.format,"options":p.options}),
            *expected
        );
        assert_eq!(p.gop, 60);
        assert_eq!(p.max_b_frames, Some(0));
    }
    for (name, expected) in vectors()["external"].as_object().unwrap() {
        assert_eq!(json!(recipe(&format!("ffmpeg:{name}"), request()).unwrap().args), *expected);
    }
    let pi = "h264_v4l2m2m";
    assert_eq!(recipe(pi, request()).unwrap().filter.unwrap(), "h264_metadata=level=4.2:tick_rate=120");
    assert!(recipe(pi, Request { size: (1280, 720), ..request() }).unwrap().filter.is_none());
    assert_eq!(recipe(pi, Request { bitrate: 0, ..request() }).unwrap().encoder, "libx264");
}
#[test]
fn shaping() {
    for family in [Codec::H264, Codec::H265] {
        let mut p = Packetizer::new(family, Timing::OrderedPictureFifo);
        for t in [1_000_000_000, 1_040_000_000] {
            p.submit(Some(MediaTime(t)), None);
        }
        let mut count = 0;
        for row in vectors()["pictures"].as_array().unwrap().iter().filter(|r| codec(&r[0]) == family) {
            let data: Bytes = serde_json::from_value(row[1].clone()).unwrap();
            let picture = p.output(data, Some(MediaTime(-1)));
            if row[2] == json!([]) {
                assert!(picture.is_none());
                assert_eq!(p.pending(), 2);
                continue;
            }
            let pic = picture.unwrap();
            assert_eq!(json!(pic.units), row[2]);
            assert_eq!(pic.pts, [Some(MediaTime(1_000_000_000)), Some(MediaTime(1_040_000_000)), None][count]);
            count += 1;
        }
    }
}
#[test]
fn drain_and_retry() {
    let mut stream = AnnexStream::default();
    let mut packets = vec![];
    for chunk in [0, 0, 0, 1, 9, 1, 0, 0, 1, 5, 1, 0, 0, 1, 9, 1, 0, 0, 1, 1, 2].chunks(2) {
        packets.extend(stream.push(Codec::H264, chunk));
    }
    packets.extend(stream.push(Codec::H264, &[]));
    assert_eq!(packets.len(), 2);
    assert!(packets[1].ends_with(&[1, 2]));
    for policy in [Timing::Native, Timing::OrderedPictureFifo, Timing::MatchedInputTimestamp] {
        let mut p = Packetizer::new(Codec::Vp9, policy);
        for i in [100, 140, 180] {
            p.submit(Some(MediaTime(i)), Some(MediaTime(i + 1)));
        }
        if policy == Timing::OrderedPictureFifo {
            assert_eq!(p.pending(), 3);
            p.fallback(false);
        }
        let raw = Bytes::from_static(&[8, 7]);
        let pic = p.output(raw.clone(), Some(MediaTime(181))).unwrap();
        assert_eq!(pic.units, [raw]);
        assert_eq!(pic.pts, Some(MediaTime(if policy == Timing::Native { 181 } else { 180 })));
        p.fallback(true);
        assert_eq!(p.pending(), 0);
    }
}
#[test]
fn slots() {
    assert_eq!(DropAhead::new(Codec::Vp9, true, rate(60), rate(30), &[]).step, 0);
    assert_eq!(DropAhead::new(Codec::H264, false, rate(60), rate(30), &[]).step, 0);
    let data = [0, 0, 0, 3, 1, 170, 187];
    for n in [50, 30] {
        assert_eq!(DropAhead::new(Codec::H264, true, rate(n), rate(30), &[]).step, 0);
    }
    assert_eq!(
        DropAhead::new(Codec::H264, true, Rational::new(60_000, 1001), Rational::new(30_000, 1001), &[]).step,
        2
    );
    for row in vectors()["slots"].as_array().unwrap() {
        let mut d = dropper();
        assert!(!d.skip(Some(1.0 / 60.0), &data));
        d.kept(Some(0.0));
        let actual: Vec<_> =
            row[0].as_array().unwrap().iter().map(|s| d.skip(Some(s.as_f64().unwrap() / 60.0), &data)).collect();
        assert_eq!(json!(actual), row[1]);
        assert_eq!(d.skipped, actual.iter().filter(|&&v| v).count() as u64);
    }
}
#[test]
fn disposal() {
    let slice = &[0, 0, 0, 3, 1, 170, 187][..];
    let sei = &[0, 0, 0, 2, 6, 5][..];
    for packet in [
        vec![0, 0, 0, 3, 65, 170, 187],
        [&[0, 0, 0, 2, 103, 100], slice].concat(),
        [slice, &[0, 0, 0, 9, 1, 170]].concat(),
        sei.to_vec(),
        vec![],
    ] {
        let mut d = dropper();
        d.kept(Some(0.0));
        assert!(!d.skip(Some(1.0 / 60.0), &packet));
    }
    let mut d = dropper();
    d.kept(Some(0.0));
    assert!(d.skip(Some(1.0 / 60.0), &[sei, slice].concat()));
    d.kept(Some(0.05));
    assert!(d.skip(Some(4.0 / 60.0), slice));
    let mut annex = DropAhead::new(Codec::H264, true, rate(60), rate(30), &[]);
    annex.kept(Some(0.0));
    assert!(annex.skip(Some(1.0 / 60.0), &[0, 0, 1, 1, 170, 187]));
    assert!(!annex.skip(Some(1.0 / 60.0), &[0, 0, 1, 1, 170, 187, 0, 0, 1]));
}

#[test]
fn measured_fit() {
    for row in vectors()["rectangles"].as_array().unwrap() {
        let source = Source {
            coded: serde_json::from_value(row[0].clone()).unwrap(),
            display: serde_json::from_value(row[2].clone()).unwrap(),
            sar: rate(1),
            format: "yuv420p",
            range: 1,
        };
        let target = Target { size: serde_json::from_value(row[1].clone()).unwrap(), mode: Scale::Bicubic };
        let plan = geometry(source, target);
        assert_eq!(json!([plan.active.0, plan.active.1, plan.pad[0], plan.pad[1]]), row[3]);
        assert_eq!((plan.range, plan.format, plan.sar), (1, "yuv420p", rate(1)));
    }
}
#[test]
fn reordered_and_missing() {
    let mut p = Packetizer::new(Codec::H264, Timing::MatchedInputTimestamp);
    for t in [Some(1), None, Some(3)] {
        p.submit(t.map(MediaTime), t.map(|i| MediaTime(i * 10)));
    }
    let slice = Bytes::from_static(&[0, 0, 1, 1, 2]);
    for (stamp, wanted, left) in [(Some(30), Some(3), 2), (Some(99), None, 2), (None, None, 1), (Some(10), Some(1), 0)]
    {
        assert_eq!(p.output(slice.clone(), stamp.map(MediaTime)).unwrap().pts, wanted.map(MediaTime));
        assert_eq!(p.pending(), left);
    }
}
