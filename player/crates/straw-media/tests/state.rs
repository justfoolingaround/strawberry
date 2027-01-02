//! Synthetic contract checks.
#![allow(clippy::float_cmp)]
use bytes::Bytes;
use serde_json::{Value, json};
use straw_media::*;
fn vectors() -> Value {
    serde_json::from_str(include_str!("golden/media.json")).unwrap()
}
#[test]
fn correction() {
    for row in vectors()["decoded"].as_array().unwrap() {
        let mut decoder = Decoder::default();
        for t in row[0].as_array().unwrap() {
            let discard = row[2].as_array().unwrap().contains(t);
            decoder.submit(0.0, t.as_i64(), discard).unwrap();
            decoder.batch(0.0, &[]);
        }
        let raw: Vec<Option<i64>> = serde_json::from_value(row[1].clone()).unwrap();
        let shown: Vec<_> = decoder.batch(0.1, &raw).into_iter().map(|(_, pts)| pts).collect();
        assert_eq!(json!(shown), row[3]);
        assert_eq!(json!(decoder.waiting()), row[4]);
        assert_eq!(json!(decoder.offset()), row[5]);
    }
    let mut shifted = Decoder::default();
    shifted.submit(0.3, None, false).unwrap();
    shifted.batch(0.3, &[]);
    assert_eq!(shifted.waiting(), [0]);
}
#[test]
fn stall() {
    let mut decoder = Decoder::default();
    for i in 0..64 {
        let nap = decoder.submit(0.0, Some(i), false).unwrap();
        if i >= 10 {
            assert_eq!(nap, 0.05);
        }
    }
    assert_eq!(decoder.submit(2.0, Some(64), false), Err(DecoderStalled));
    let mut path = DecodePath::Hardware;
    assert_eq!(path.failed(false), Some(false));
    assert!(!path.admit(false));
    assert!(path.admit(true));
    assert_eq!(path.failed(true), None);
}
#[test]
fn media_origin() {
    assert_eq!(origin(None), 0.0);
    assert_eq!(origins(100.0, 100.25), (100.0, 100.0));
    assert_eq!(origins(100.0, 130.0), (100.0, 100.0));
    assert_eq!(origins(100.0, 130.001), (100.0, 130.001));
    let base = Some(Rational::new(1, 4));
    assert_eq!(seconds(Some(401), base, Some(Rational::new(1, 1)), 100.0), Some(0.25));
    assert_eq!(seconds(Some(400), None, base, 100.0), Some(0.0));
    assert_eq!(seconds(None, None, base, 0.0), None);
    assert_eq!(seek_ticks(3.0, 100.0, base), 412);
    assert_eq!(seek_ticks(3.0, 100.0, None), 103_000_000);
    assert!(early(Some(0.98), 1.0, false));
    assert!(!early(Some(0.98), 1.0, true));
    assert!(!early(None, 1.0, true));
}
fn base() -> Pass<'static> {
    Pass {
        codec: "h264",
        target: "H264",
        format: Some("yuv420p"),
        b_frames: false,
        bitrate: 4_000_000,
        container: 0,
        budget: 4_000_000,
        input: (1280, 720),
        output: (1280, 720),
        rate: 30.0,
        fps: 30.0,
        overlay: false,
        pictures: true,
    }
}
#[test]
fn eligibility() {
    for row in vectors()["pass"].as_array().unwrap() {
        let source = Pass {
            codec: row[0].as_str().unwrap(),
            b_frames: row[1].as_bool().unwrap(),
            bitrate: row[2].as_u64().unwrap(),
            budget: row[3].as_u64().unwrap(),
            format: row[4].as_str(),
            ..base()
        };
        assert_eq!(source.decide(0.0, []).is_ok(), row[5].as_bool().unwrap());
    }
    assert_eq!(family("libvpx-vp9"), "vp9");
    assert_eq!(family("LiBdAv1d"), "av1");
    let edge = Pass { codec: "avc1", format: Some("yuvj420p"), rate: 31.5, ..base() };
    assert!(edge.automatic(true, true).is_none());
    let reduced = Pass { bitrate: 3_500_000, ..edge };
    assert_eq!(reduced.automatic(true, true).unwrap().fps, 30.0);
    assert_eq!(Pass { rate: 32.0, ..edge }.automatic(true, true).unwrap().budget, 5_600_000);
    assert!(reduced.automatic(false, true).is_none());
    assert!(edge.decide(0.0, []).is_ok());
    assert!(Pass { bitrate: 0, container: 3_900_000, ..base() }.decide(0.0, []).is_ok());
    for (p, reason) in [
        (Pass { overlay: true, ..base() }, Reject::Overlay),
        (Pass { pictures: false, ..base() }, Reject::Disabled),
        (Pass { rate: 31.5001, ..base() }, Reject::Cadence),
        (Pass { output: (640, 360), ..base() }, Reject::Dimensions),
    ] {
        assert_eq!(p.decide(0.0, []), Err(reason));
    }
}
#[test]
fn snap() {
    let key = (true, Some(0), Some(3.0));
    assert_eq!(base().decide(3.4, [key]), Ok(Snap { start: 3.0, ticks: Some(0) }));
    assert_eq!(base().decide(3.4, std::iter::repeat_n((false, None, None), 600).chain([key])), Err(Reject::NoKey));
    assert_eq!(base().decide(3.4, [(true, Some(4), Some(4.0))]), Err(Reject::NoKey));
    let mut gate = Remux::default();
    assert!(!gate.accept(None, 4, true));
    assert!(!gate.accept(Some(0), 0, true));
    assert!(!gate.accept(Some(0), 4, false));
    assert!(gate.accept(Some(0), 4, true));
    assert!(gate.accept(Some(1), 4, false));
    assert_eq!(remux_filter(Codec::H265), Some("hevc_mp4toannexb"));
}
fn item(t: f64) -> Entry {
    Entry { pts: Some(t), key: true, payload: vec![Bytes::from_static(&[1, 2]), Bytes::from_static(&[3])] }
}
fn fill(b: &mut Buffer, times: &[f64]) {
    for &t in times {
        assert_eq!(b.put(&item(t), t, None), Write::Stored);
    }
}
#[test]
fn capacity() {
    let mut video = Buffer::new(60.0, true);
    let mut audio = Buffer::new(50.0, true);
    assert_eq!(Buffer::new(30.0, true).limits(), (600, 300));
    assert_eq!(audio.limits(), (1000, 500));
    assert_eq!(video.limits(), (1200, 600));
    for _ in 0..4800 {
        assert_eq!(video.put(&item(0.0), 0.0, Some(&audio)), Write::Stored);
    }
    assert_eq!(video.put(&item(0.0), 0.0, Some(&audio)), Write::Wait);
    let mut small = Buffer::custom(3.0, 1.0, 0.0, true);
    fill(&mut small, &[1.0, 2.0, 3.0]);
    assert!(small.room(Some(&audio)));
    fill(&mut audio, &[1.0]);
    assert!(!small.room(Some(&audio)));
    audio.get(false);
    audio.end(None);
    assert!(!small.room(Some(&audio)));
    let pair = Buffers { video, audio: Some(Buffer::new(50.0, true)) };
    assert!(pair.complete(false));
    assert!(!pair.complete(true));
}
#[test]
fn history() {
    let mut live = Buffer::new(2.0, false);
    fill(&mut live, &[0.0, 1.0, 2.0, 3.0]);
    assert!(!live.complete(None));
    let expected = &vectors()["live"];
    for i in 0..2 {
        assert_eq!(live.get(false), Read::Item(item(expected[i].as_f64().unwrap())));
    }
    assert_eq!(json!(live.dropped), expected[2]);
    let mut b = Buffer::custom(2.0, 3.0, 1.0, true);
    fill(&mut b, &[0.0, 1.0, 2.0, 3.0, 4.0]);
    assert_eq!(b.stats(4.0), (15, 3.0, Some(4.0)));
    assert_eq!(b.get(true), Read::Cancelled);
    b.end(Some("first".into()));
    b.end(Some("later".into()));
    for i in 0..5 {
        assert_eq!(b.get(false), Read::Item(item(f64::from(i))));
    }
    assert_eq!(b.indices(), (3, 5));
    assert_eq!(b.read_until, Some(4.0));
    assert_eq!(b.get(false), Read::Failed("first".into()));
    b.stop();
    assert_eq!(b.get(false), Read::End);
    assert_eq!(b.put(&item(5.0), 5.0, None), Write::Closed);
}
#[test]
fn landing() {
    let mut pair = Buffers { video: Buffer::new(30.0, true), audio: None };
    fill(&mut pair.video, &[1.0, 3.0, 6.0]);
    assert_eq!(pair.plan(2.0).unwrap().pts, 1.0);
    assert!(pair.plan(8.0).is_none());
    pair.audio = Some(Buffer::new(50.0, true));
    assert!(pair.plan(3.0).is_none());
    fill(pair.audio.as_mut().unwrap(), &[2.998, 2.999, 3.020]);
    let l = pair.plan(3.0).unwrap();
    assert!(pair.apply(l));
    assert_eq!(pair.audio.as_mut().unwrap().get(false), Read::Item(item(2.999)));
    let mut readers = Readers::default();
    readers.acquire();
    assert_eq!(readers.seek(&mut pair, 9.0, Some(4.0), 0.0), Seek::Pending);
    assert_eq!(readers.release(&mut pair, 2.0), Some(Seek::Applied(3.0)));
    readers.acquire();
    assert_eq!(readers.seek(&mut pair, 3.0, None, 3.0), Seek::Pending);
    assert_eq!(readers.poll(&mut pair, 6.0), Some(Seek::Reopen(3.0)));
}
#[test]
fn trimmed() {
    let mut pair = Buffers { video: Buffer::new(30.0, true), audio: Some(Buffer::custom(50.0, 1.0, 0.0, true)) };
    for i in 0..=10 {
        fill(&mut pair.video, &[f64::from(i)]);
    }
    for i in 0..=20 {
        fill(pair.audio.as_mut().unwrap(), &[f64::from(i) / 2.0]);
    }
    let l = pair.plan(10.0).unwrap();
    for _ in 0..21 {
        pair.audio.as_mut().unwrap().get(false);
    }
    assert!(!pair.apply(l));
    assert_eq!(pair.video.indices(), (0, 0));
    assert_eq!(pair.audio.unwrap().indices(), (21, 21));
}
#[test]
fn producer() {
    let mut pacer = Pacer::new(30.0, true);
    assert_eq!(pacer.tick(0.0, Some(1.0)), 0.0);
    assert_eq!(pacer.tick(0.0, Some(2.0)), 1.0 / 30.0);
    assert_eq!(pacer.tick(0.0, Some(1.2)), 1.0 / 30.0);
    assert_eq!(pacer.tick(1.0, Some(2.0)), 0.0);
    assert!((pacer.tick(1.0, None) - 1.0 / 90.0).abs() < 1e-12);
}
#[test]
fn gate() {
    let mut clock = Timeline::new(100.0, 2);
    let old = clock.epoch;
    assert_eq!(clock.arrive(old, 0, Some(12.0), 101.0), Action::Wait(10.0));
    assert_eq!(clock.arrive(old, 1, Some(12.25), 105.0), Action::Ready(5.0));
    assert_eq!(json!([clock.run_start, clock.run_base, clock.deadline(0.0), clock.deadline(0.25)]), vectors()["clock"]);
    let epoch = clock.replace(1, 10.0, 106.0);
    assert_eq!(clock.poll(old, 0.0, 106.0), Action::Stale);
    assert_eq!(clock.arrive(epoch, 0, Some(10.0), 106.0), Action::Ready(6.0));
    for (pts, expected) in [(9.98, 0.0), (10.0, 0.0), (10.15, 0.15)] {
        assert!((clock.relative(Some(pts), 0, 0.0) - expected).abs() < 1e-10);
    }
    assert_eq!(clock.poll(epoch, 1.0, 106.0), Action::Wait(0.1));
    assert_eq!(clock.poll(epoch, 1.0, 106.9999), Action::Wait(0.0005));
}
#[test]
fn pause() {
    let mut clock = Timeline::new(100.0, 1);
    clock.hold(105.0);
    clock.hold(106.0);
    assert_eq!(clock.now(109.0), 5.0);
    clock.release(110.0);
    clock.release(111.0);
    assert_eq!(clock.origin, 105.0);
    assert_eq!(clock.generation, 1);
    clock.generation = 4;
    assert!(clock.slip(4, -0.7));
    assert!(!clock.slip(4, -0.7));
    assert_eq!((clock.origin, clock.generation, clock.slips), (105.7, 5, 1));
    for (now, shift) in [(0.5, 0.0), (0.501, 0.501)] {
        let mut c = Timeline::new(0.0, 1);
        c.arrive(c.epoch, 0, None, 0.0);
        c.poll(c.epoch, 0.0, now);
        assert_eq!(c.origin, shift);
    }
}
#[test]
fn audio() {
    let mut clock = AudioClock::default();
    assert!(!clock.accept(None, 10, Some(0.0), 0.0));
    assert!(!clock.accept(Some(1), 10, Some(1.0), 2.0));
    assert!(clock.accept(Some(2), 10, Some(2.125), 2.0));
    for expected in vectors()["opus"].as_array().unwrap() {
        assert_eq!(clock.emitted(), expected.as_f64().unwrap());
    }
    assert_eq!(AUDIO.1 / 50, AUDIO.5);
    assert_eq!(AUDIO_DRAIN, [AudioDrain::Decoder, AudioDrain::Resampler, AudioDrain::Encoder]);
    let mut t = Timeline::new(0.0, 2);
    t.arrive(t.epoch, 0, Some(60.0), 0.0);
    t.arrive(t.epoch, 1, None, 0.0);
    assert_eq!(t.run_base, 60.0);
    assert_eq!(t.relative(Some(60.0), 0, 0.0), 0.0);
    for i in 0..3 {
        let p = silence(t.epoch, false, false).unwrap();
        assert_eq!(p.payload[..], [248, 255, 254]);
        assert_eq!(p.pts, None);
        assert_eq!(t.relative(p.pts.map(MediaTime::seconds), i, 0.02), i as f64 * 0.02);
    }
    assert!(silence(t.epoch, false, true).is_none());
}
#[test]
fn qualification() {
    let mut p = Packetizer::new(Codec::H264, Timing::Native);
    let mut pictures = vec![];
    for n in [7, 8, 5].into_iter().chain(std::iter::repeat_n(1, 89)) {
        pictures.extend(p.output(vec![0, 0, 1, n, 1].into(), None));
    }
    assert_eq!(qualify_encoder(30, &pictures), Ok(()));
    assert_eq!(workload(30), (90, 30));
    let mut times: Vec<_> = (0..87).map(|i| Some(f64::from(i))).collect();
    assert_eq!(qualify_times(&times, 90, false, false), Ok(()));
    assert_eq!(qualify_times(&times, 90, true, false), Ok(()));
    assert_eq!(qualify_times(&times[..86], 90, true, false), Err(Failure::LostFrames));
    assert_eq!(qualify_times(&times, 90, true, true), Err(Failure::FellBack));
    times[0] = None;
    assert_eq!(qualify_times(&times, 90, true, false), Err(Failure::LostFrames));
    assert_eq!(realtime(90, 30, 1.5), 2.0);
    assert_eq!(probe_bitrate(720, 0), 3_500_000);
}

#[test]
fn timeout_and_replacement() {
    let mut clock = Timeline::new(100.0, 2);
    let old = clock.epoch;
    assert_eq!(clock.arrive(old, 0, Some(1.0), 101.0), Action::Wait(10.0));
    let current = clock.replace(2, 9.0, 102.0);
    assert_eq!(clock.arrive(old, 1, Some(2.0), 103.0), Action::Stale);
    assert_eq!(clock.arrive(current, 0, Some(9.0), 103.0), Action::Wait(10.0));
    assert_eq!(clock.arrive(current, 0, Some(9.0), 113.0), Action::Ready(13.0));
    assert_eq!(clock.run_base, 9.0);
    clock.hold(113.5);
    assert_eq!(clock.poll(current, 0.5, 114.0), Action::Paused);
    clock.release(115.0);
    assert_eq!(clock.poll(current, 0.5, 115.0), Action::Ready(0.5));
    assert_eq!(clock.position(115.0), 9.5);
}
#[test]
fn paired_failure() {
    let mut pair = Buffers { video: Buffer::new(30.0, true), audio: Some(Buffer::new(50.0, true)) };
    fill(&mut pair.video, &[1.0, 2.0]);
    fill(pair.audio.as_mut().unwrap(), &[0.0, 1.0]);
    assert_eq!(pair.stats(2.0), (12, 4.5, Some(1.0)));
    pair.fail("source");
    for track in [&mut pair.video, pair.audio.as_mut().unwrap()] {
        for _ in 0..2 {
            assert!(matches!(track.get(false), Read::Item(_)));
        }
        assert_eq!(track.get(false), Read::Failed("source".into()));
    }
}
#[test]
fn pipeline() {
    let times: Vec<_> = (0..87).map(|i| Some(f64::from(i))).collect();
    let actual = ("libx264", "software");
    assert_eq!(qualify_pipeline(&times, 30, ("software", "software"), actual), Ok(()));
    assert_eq!(qualify_pipeline(&times, 30, ("h264_qsv", "software"), actual), Err(Failure::FellBack));
    assert_eq!(qualify_pipeline(&times[..86], 30, actual, actual), Err(Failure::LostFrames));
}

#[test]
fn paired_writes() {
    let mut pair = Buffers::new(1.0, true, true);
    for _ in 0..21 {
        assert_eq!(pair.put_video(&item(0.0), 0.0), Write::Stored);
    }
    assert_eq!(pair.put_audio(&item(0.0), 0.0), Write::Stored);
    assert_eq!(pair.put_video(&item(0.0), 0.0), Write::Wait);
    let mut solo = Buffers::new(1.0, true, false);
    for _ in 0..20 {
        assert_eq!(solo.put_video(&item(0.0), 0.0), Write::Stored);
    }
    assert_eq!(solo.put_video(&item(0.0), 0.0), Write::Wait);
    assert_eq!(solo.put_audio(&item(0.0), 0.0), Write::Closed);
}
