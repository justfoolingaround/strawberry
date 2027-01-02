//! The real probes, on software, at a small size: FFmpeg itself, no hardware.

use straw_diag::models::{ProbeJob, ProbeKind, ProbeStatus};
use straw_diag::work;

fn job(kind: ProbeKind, clip: &str) -> ProbeJob {
    let mut job = ProbeJob::new(kind, 320, 240, 30);
    clip.clone_into(&mut job.clip);
    job
}

#[test]
fn a_written_clip_decodes_and_streams_whole_on_software() {
    let dir = tempfile::tempdir().unwrap();
    let clip = dir.path().join("clip-320x240-30.mp4").to_string_lossy().into_owned();
    let made = work::run(&job(ProbeKind::Fixture, &clip));
    assert_eq!(made.status, ProbeStatus::Ok, "{made:?}");

    let decoded = work::run(&job(ProbeKind::Decode, &clip));
    assert_eq!(decoded.status, ProbeStatus::Ok, "{decoded:?}");
    assert!(decoded.frames >= 87, "3 s at 30 fps, less the slack: {}", decoded.frames);

    let streamed = work::run(&job(ProbeKind::Pipeline, &clip));
    assert_eq!(streamed.status, ProbeStatus::Ok, "{streamed:?}");
    assert!(streamed.frames >= 87 && streamed.realtime > 1.0, "{streamed:?}");

    let encoded = work::run(&job(ProbeKind::Encode, ""));
    assert_eq!(encoded.status, ProbeStatus::Ok, "{encoded:?}");
    assert_eq!(encoded.frames, 90);
    assert!(encoded.keyframes >= 3, "a key frame a second: {}", encoded.keyframes);
}

#[test]
fn a_60_fps_clip_streamed_at_30_sends_every_other_picture() {
    let dir = tempfile::tempdir().unwrap();
    let clip = dir.path().join("clip-320x240-60.mp4").to_string_lossy().into_owned();
    let mut fixture = job(ProbeKind::Fixture, &clip);
    fixture.fps = 60;
    assert_eq!(work::run(&fixture).status, ProbeStatus::Ok);
    let streamed = work::run(&job(ProbeKind::Pipeline, &clip));
    assert_eq!(streamed.status, ProbeStatus::Ok, "{streamed:?}");
    assert_eq!(streamed.frames, 90, "30 fps for 3 s from a 60 fps clip");
}

#[test]
fn an_encoder_this_build_lacks_is_unavailable_with_its_name() {
    let mut missing = job(ProbeKind::Encode, "");
    missing.encoder = "h264_nonesuch".into();
    let result = work::run(&missing);
    assert_eq!(result.status, ProbeStatus::Unavailable);
    assert_eq!(result.reason, work::RAW);
    assert!(result.explanation.contains("h264_nonesuch"));
}

#[test]
fn every_codec_s_software_encoder_writes_decodes_and_streams() {
    let dir = tempfile::tempdir().unwrap();
    let source = dir.path().join("clip-320x240-30.mp4").to_string_lossy().into_owned();
    assert_eq!(work::run(&job(ProbeKind::Fixture, &source)).status, ProbeStatus::Ok);
    for codec in straw_av::codec::Codec::ALL {
        let encoder = codec.software_encoder();
        let clip = dir.path().join(format!("clip-{}.mkv", codec.family())).to_string_lossy().into_owned();
        let mut fixture = job(ProbeKind::Fixture, &clip);
        fixture.encoder = encoder.into();
        let made = work::run(&fixture);
        assert_eq!(made.status, ProbeStatus::Ok, "{encoder}: {made:?}");

        let decoded = work::run(&job(ProbeKind::Decode, &clip));
        assert_eq!(decoded.status, ProbeStatus::Ok, "{encoder} clip: {decoded:?}");
        assert!(decoded.frames >= 87, "{encoder} clip: {}", decoded.frames);

        let mut encode = job(ProbeKind::Encode, "");
        encode.encoder = encoder.into();
        let encoded = work::run(&encode);
        assert_eq!(encoded.status, ProbeStatus::Ok, "{encoder}: {encoded:?}");
        assert!(encoded.keyframes >= 1, "{encoder} starts at a key frame a viewer can join");

        let mut pipeline = job(ProbeKind::Pipeline, &source);
        pipeline.encoder = encoder.into();
        let streamed = work::run(&pipeline);
        assert_eq!(streamed.status, ProbeStatus::Ok, "{encoder}: {streamed:?}");
    }
}
