//! What the measurements recommend, from a scripted runner rather than real probes.
//! Ported from the Python client's `tests/test_probe.py`, with the same numbers.

use std::collections::HashMap;
use std::path::Path;

use straw_av::SOFTWARE;
use straw_av::codec::Codec;
use straw_av::fit::ScaleMode;
use straw_diag::survey::{Candidates, Host, survey};
use straw_diag::{Event, PlanPoint, ProbeJob, ProbeKind, ProbeResult, ProbeStatus, Stage, Survey};

const V4L2: &str = "h264_v4l2m2m";
const NVENC: &str = "h264_nvenc";
const CUVID: &str = "h264_cuvid";

type Pipeline = (&'static str, &'static str, i32, i32);

/// A runner that answers from tables, and remembers what it was asked.
#[derive(Default)]
struct Script {
    encodes: HashMap<(&'static str, i32), f64>,
    pipelines: HashMap<Pipeline, (f64, f64)>,
    from_top: HashMap<Pipeline, (f64, f64)>,
    decoders: Vec<&'static str>,
    refused: Vec<(&'static str, i32)>,
    asked: Vec<ProbeJob>,
}

impl Script {
    fn answer(&mut self, job: &ProbeJob) -> ProbeResult {
        self.asked.push(job.clone());
        let ok = |status| ProbeResult::new(job.clone(), status);
        match job.kind {
            ProbeKind::Fixture => ok(ProbeStatus::Ok),
            ProbeKind::Decode => {
                let mut result = ok(if self.decoders.contains(&job.decoder.as_str()) {
                    ProbeStatus::Ok
                } else {
                    ProbeStatus::Failed
                });
                result.reason = "x".into();
                result
            }
            ProbeKind::Encode => {
                if self.refused.iter().any(|(e, h)| *e == job.encoder && *h == job.height) {
                    let mut result = ok(ProbeStatus::Failed);
                    result.reason = "refused".into();
                    return result;
                }
                let Some(fps) =
                    self.encodes.iter().find(|((e, h), _)| *e == job.encoder && *h == job.height).map(|(_, f)| *f)
                else {
                    let mut result = ok(ProbeStatus::Failed);
                    result.reason = "driver_too_old".into();
                    return result;
                };
                let mut result = ok(ProbeStatus::Ok);
                result.fps = fps;
                result
            }
            ProbeKind::Pipeline => {
                let own = format!("clip-{}x{}-{}.mp4", job.width, job.height, job.fps);
                let table = if job.clip.ends_with(&own) { &self.pipelines } else { &self.from_top };
                let (realtime, cores) = table
                    .iter()
                    .find(|((e, d, h, f), _)| {
                        *e == job.encoder && *d == job.decoder && *h == job.height && *f == job.fps
                    })
                    .map_or((0.0, 0.0), |(_, v)| *v);
                let mut result = ok(if realtime > 0.0 { ProbeStatus::Ok } else { ProbeStatus::Failed });
                result.realtime = realtime;
                result.cores = cores;
                result
            }
        }
    }
}

fn names(list: &[&str]) -> Vec<String> {
    list.iter().map(|s| (*s).to_owned()).collect()
}

fn run(script: &mut Script, encoders: &[&str], decoders: &[&str], cpus: i32) -> Survey {
    let host = Host {
        encoders: names(encoders),
        decoders: names(decoders),
        machine: "test".into(),
        cpus,
        player: "straw-player test".into(),
        libavcodec: "0.0.0".into(),
        codecs: Vec::new(),
    };
    survey(&host, Path::new("/tmp/scratch"), &mut |job| script.answer(job), &mut |_| {}, None)
}

fn point(width: i32, height: i32, fps: i32) -> PlanPoint {
    PlanPoint { width, height, fps }
}

/// A Pi 4: its one H.264 block cannot decode and encode 1080p60 together.
fn pi_like() -> Script {
    let (hw, sw) = (V4L2, SOFTWARE);
    Script {
        encodes: HashMap::from([((sw, 720), 60.0), ((sw, 1080), 25.0), ((hw, 720), 166.0), ((hw, 1080), 75.0)]),
        decoders: vec![sw, hw],
        pipelines: HashMap::from([
            ((hw, hw, 1080, 60), (0.97, 0.8)),
            ((hw, sw, 1080, 60), (0.95, 3.3)),
            ((hw, hw, 720, 60), (1.32, 0.77)),
            ((hw, sw, 720, 60), (2.00, 2.54)),
            ((hw, hw, 1080, 30), (1.28, 0.81)),
            ((hw, sw, 1080, 30), (1.95, 3.23)),
            ((sw, sw, 720, 30), (2.5, 3.9)),
        ]),
        // Measured on a Pi 4 from a 1080p60 source, 2027-01-01.
        from_top: HashMap::from([
            ((hw, hw, 1080, 30), (0.69, 0.53)),
            ((hw, sw, 1080, 30), (1.39, 3.34)),
            ((hw, sw, 720, 60), (0.81, 3.02)),
            ((hw, sw, 720, 30), (1.14, 3.03)),
        ]),
        ..Script::default()
    }
}

#[test]
fn probes_run_at_the_stream_s_bitrate_and_report_no_private_paths() {
    let mut script = pi_like();
    let host = Host {
        encoders: names(&[V4L2]),
        decoders: names(&[SOFTWARE]),
        machine: "test".into(),
        cpus: 4,
        player: "p".into(),
        libavcodec: "0".into(),
        codecs: Vec::new(),
    };
    let mut heard: Vec<ProbeResult> = Vec::new();
    let bitrate = |w: i32, h: i32, fps: i32| i64::from(w * h * fps / 100);
    let made = survey(
        &host,
        Path::new("/tmp/s"),
        &mut |job| script.answer(job),
        &mut |p| {
            if let Event::Finished(r) = p.event {
                heard.push(r.clone());
            }
        },
        Some(&bitrate),
    );
    assert!(!heard.is_empty() && heard.iter().all(|r| r.job.clip.is_empty()));
    assert!(made.results.iter().all(|r| r.job.clip.is_empty()));
    assert!(script.asked.iter().any(|j| !j.clip.is_empty()), "the probes themselves get the clip");
    let timed: Vec<&ProbeJob> =
        script.asked.iter().filter(|j| matches!(j.kind, ProbeKind::Encode | ProbeKind::Pipeline)).collect();
    assert!(!timed.is_empty() && timed.iter().all(|j| j.bitrate == i64::from(j.width * j.height * j.fps / 100)));
    assert!(script.asked.iter().filter(|j| j.kind == ProbeKind::Fixture).all(|j| j.bitrate == 0));
}

#[test]
fn a_pi_streams_720p60_and_1080p30_on_its_media_block() {
    let made = run(&mut pi_like(), &[SOFTWARE, V4L2], &[SOFTWARE, V4L2], 4);
    let advice = made.recommendation;
    assert_eq!(advice.encoder, V4L2);
    assert_eq!(advice.decoders, vec![("h264".to_owned(), V4L2.to_owned())]);
    let labels: Vec<String> = advice.qualified.iter().map(|q| q.point.label()).collect();
    assert_eq!(labels, ["720p60", "1080p30"]);
    assert_eq!(advice.best(60), Some(point(1280, 720, 60)));
    assert_eq!(advice.best(30), Some(point(1920, 1080, 30)));
    assert_eq!(advice.prefer_codecs, ["avc1"], "fetch what the block can decode");
}

#[test]
fn a_pi_measures_what_a_1080p60_source_can_become() {
    let mut script = pi_like();
    let made = run(&mut script, &[SOFTWARE, V4L2], &[SOFTWARE, V4L2], 4);
    let moves = &made.recommendation.transitions;
    let said: Vec<(String, &str, &str)> =
        moves.iter().map(|q| (q.point.label(), q.decoder.as_str(), q.encoder.as_str())).collect();
    assert_eq!(said, [("1080p30".to_owned(), SOFTWARE, V4L2)]);
    assert_eq!(moves[0].source, Some(point(1920, 1080, 60)));
    assert!((moves[0].realtime - 1.39).abs() < 1e-9);
    assert!(made.recommendation.rationale.iter().any(|why| why.contains("from 1080p60: 1080p30")));
    let from_top: std::collections::HashSet<(i32, i32)> = script
        .asked
        .iter()
        .filter(|j| j.kind == ProbeKind::Pipeline && j.clip.ends_with("clip-1920x1080-60.mp4"))
        .map(|j| (j.height, j.fps))
        .collect();
    for wanted in [(1080, 60), (1080, 30), (720, 60)] {
        assert!(from_top.contains(&wanted), "{wanted:?} was not measured from the big clip");
    }
}

#[test]
fn a_device_that_sends_its_largest_clip_whole_measures_no_transitions() {
    let mut script = Script {
        encodes: HashMap::from([((NVENC, 720), 275.0), ((NVENC, 1080), 160.0)]),
        pipelines: HashMap::from([((NVENC, SOFTWARE, 1080, 60), (2.53, 1.27))]),
        from_top: HashMap::from([((NVENC, SOFTWARE, 1080, 30), (3.0, 1.0))]),
        ..Script::default()
    };
    let made = run(&mut script, &[SOFTWARE, NVENC], &[SOFTWARE], 12);
    assert!(made.recommendation.transitions.is_empty());
    let top: Vec<(i32, i32)> = script
        .asked
        .iter()
        .filter(|j| j.kind == ProbeKind::Pipeline && j.clip.ends_with("clip-1920x1080-60.mp4"))
        .map(|j| (j.height, j.fps))
        .collect();
    assert!(top.iter().all(|p| *p == (1080, 60)) && !top.is_empty());
}

#[test]
fn each_rate_stops_at_the_largest_size_that_keeps_up() {
    let mut script = pi_like();
    let made = run(&mut script, &[SOFTWARE, V4L2], &[SOFTWARE, V4L2], 4);
    let timed: Vec<(i32, i32)> =
        script.asked.iter().filter(|j| j.kind == ProbeKind::Pipeline).map(|j| (j.height, j.fps)).collect();
    assert!(!timed.contains(&(480, 30)) && timed.contains(&(720, 30)));
    assert!(made.results.iter().all(|r| r.job.clip.is_empty()), "temporary paths are not kept in the survey");
}

#[test]
fn a_hardware_decoder_saving_little_of_a_big_cpu_is_left_out() {
    let mut script = Script {
        encodes: HashMap::from([((NVENC, 720), 275.0), ((NVENC, 1080), 160.0), ((SOFTWARE, 1080), 223.0)]),
        decoders: vec![SOFTWARE, CUVID],
        pipelines: HashMap::from([
            ((NVENC, CUVID, 1080, 60), (2.65, 1.36)),
            ((NVENC, SOFTWARE, 1080, 60), (2.53, 1.27 + 0.6)),
            ((NVENC, CUVID, 1080, 30), (2.62, 0.78)),
            ((NVENC, SOFTWARE, 1080, 30), (3.23, 0.92)),
            ((SOFTWARE, SOFTWARE, 720, 30), (3.6, 1.0)),
        ]),
        ..Script::default()
    };
    let made = run(&mut script, &[SOFTWARE, NVENC], &[SOFTWARE, CUVID], 12);
    let advice = made.recommendation;
    assert!(advice.decoders.is_empty() && advice.prefer_codecs.is_empty());
    assert_eq!(advice.encoder, NVENC);
    assert!(advice.qualified.iter().all(|q| q.decoder == SOFTWARE));
}

#[test]
fn an_encoder_refusing_one_size_is_still_timed_at_the_next() {
    let mut script =
        Script { encodes: HashMap::from([((V4L2, 1080), 75.0)]), refused: vec![(V4L2, 720)], ..Script::default() };
    let _ = run(&mut script, &[SOFTWARE, V4L2], &[SOFTWARE], 4);
    let sizes: Vec<i32> =
        script.asked.iter().filter(|j| j.kind == ProbeKind::Encode && j.encoder == V4L2).map(|j| j.height).collect();
    assert_eq!(sizes, [720, 1080]);
}

#[test]
fn an_encoder_failing_for_good_is_not_timed_again() {
    let mut script = Script::default();
    let _ = run(&mut script, &[SOFTWARE, NVENC], &[SOFTWARE], 4);
    let sizes: Vec<i32> =
        script.asked.iter().filter(|j| j.kind == ProbeKind::Encode && j.encoder == NVENC).map(|j| j.height).collect();
    assert_eq!(sizes, [720]);
}

#[test]
fn nothing_keeping_up_leaves_software_at_the_fallback() {
    let mut script = Script { encodes: HashMap::from([((SOFTWARE, 720), 30.0)]), ..Script::default() };
    let made = run(&mut script, &[SOFTWARE], &[SOFTWARE], 4);
    let advice = made.recommendation;
    assert_eq!(advice.encoder, SOFTWARE);
    assert!(advice.qualified.is_empty());
    assert!(advice.rationale[0].contains("480p30"));
    assert_eq!(advice.best(60), None);
}

#[test]
fn a_cpu_short_of_time_at_720p30_gets_the_cheap_scaler() {
    let mut slow = Script {
        encodes: HashMap::from([((SOFTWARE, 720), 60.0)]),
        pipelines: HashMap::from([((SOFTWARE, SOFTWARE, 720, 30), (1.5, 3.9))]),
        ..Script::default()
    };
    assert_eq!(run(&mut slow, &[SOFTWARE], &[SOFTWARE], 4).recommendation.scale, ScaleMode::FastBilinear);
    let mut quick = Script {
        encodes: HashMap::from([((SOFTWARE, 720), 60.0)]),
        pipelines: HashMap::from([((SOFTWARE, SOFTWARE, 720, 30), (2.5, 1.0))]),
        ..Script::default()
    };
    assert_eq!(run(&mut quick, &[SOFTWARE], &[SOFTWARE], 4).recommendation.scale, ScaleMode::Bicubic);
}

#[test]
fn the_survey_is_the_python_client_s_json() {
    let made = run(&mut pi_like(), &[SOFTWARE, V4L2], &[SOFTWARE, V4L2], 4);
    let value: serde_json::Value = serde_json::to_value(&made).unwrap();
    for key in ["version", "machine", "cpus", "pyav", "libavcodec", "results", "recommendation", "made_at"] {
        assert!(value.get(key).is_some(), "missing {key}");
    }
    let first = &value["results"][0];
    assert_eq!(first["job"]["kind"], "fixture");
    assert_eq!(first["status"], "ok");
    assert_eq!(value["recommendation"]["decoders"][0][1], V4L2);
}

/// A slow machine: only 480p30 keeps up, so the transitions follow the last plan
/// point with nothing skipped to spare in the estimate.
fn slow_machine() -> Script {
    Script {
        encodes: HashMap::from([((SOFTWARE, 720), 70.0), ((SOFTWARE, 1080), 30.0)]),
        pipelines: HashMap::from([((SOFTWARE, SOFTWARE, 480, 30), (1.6, 3.5))]),
        from_top: HashMap::from([((SOFTWARE, SOFTWARE, 480, 30), (1.3, 3.9))]),
        ..Script::default()
    }
}

#[test]
fn progress_counts_every_probe_and_never_promises_less_than_is_left() {
    for (name, mut script, encoders) in
        [("pi", pi_like(), &[SOFTWARE, V4L2, NVENC][..]), ("slow", slow_machine(), &[SOFTWARE][..])]
    {
        let host = Host {
            encoders: names(encoders),
            decoders: names(&[SOFTWARE, V4L2]),
            machine: "test".into(),
            cpus: 4,
            player: "p".into(),
            libavcodec: "0".into(),
            codecs: if name == "pi" { hevc() } else { Vec::new() },
        };
        // (stage, done, total, whether a probe is starting)
        let mut seen: Vec<(Stage, usize, usize, bool)> = Vec::new();
        let made = survey(
            &host,
            Path::new("/tmp/s"),
            &mut |job| script.answer(job),
            &mut |p| {
                if let Event::Started(job) = p.event {
                    assert!(job.clip.is_empty(), "a started probe shows no scratch path");
                }
                seen.push((p.stage, p.done, p.total, matches!(p.event, Event::Started(_))));
            },
            None,
        );
        let probes = made.results.len();
        assert_eq!(seen.len(), 2 * probes + 1, "{name}: each probe starts and finishes, then it is done");
        let last = seen.last().unwrap();
        assert_eq!((last.1, last.2), (probes, probes), "{name}: it ends at 100%");
        for (index, (_, done, total, starting)) in seen.iter().enumerate() {
            assert!(*total >= probes, "{name}: event {index} promised {total} of the {probes} that ran");
            assert!(done < total || !starting, "{name}: a starting probe is counted in the total");
        }
        let dones: Vec<usize> = seen.iter().map(|s| s.1).collect();
        assert!(dones.is_sorted());
        let mut order: Vec<Stage> = seen.iter().map(|s| s.0).collect();
        order.dedup();
        assert_eq!(
            order,
            if name == "pi" {
                &[
                    Stage::Clips,
                    Stage::Encoders,
                    Stage::Decoders,
                    Stage::Scaler,
                    Stage::Plans,
                    Stage::Transitions,
                    Stage::Codecs,
                ][..]
            } else {
                &[Stage::Clips, Stage::Encoders, Stage::Decoders, Stage::Scaler, Stage::Plans, Stage::Transitions][..]
            },
            "{name}"
        );
        assert!(!made.recommendation.transitions.is_empty(), "{name}: the case needs transitions");
    }
}

fn hevc() -> Vec<Candidates> {
    vec![Candidates {
        codec: Codec::H265,
        encoders: names(&["libx265", "hevc_nvenc"]),
        decoders: names(&[SOFTWARE, "hevc_cuvid"]),
    }]
}

/// The Pi, plus a made-up HEVC encoder and decoder to survey.
fn pi_with_hevc() -> Script {
    let mut script = pi_like();
    script.encodes.extend([(("libx265", 720), 40.0), (("hevc_nvenc", 720), 300.0), (("hevc_nvenc", 1080), 200.0)]);
    script.decoders.push("hevc_cuvid");
    script.pipelines.extend([
        (("hevc_nvenc", V4L2, 1080, 60), (1.5, 0.3)),
        (("libx265", V4L2, 720, 60), (0.6, 3.9)),
        (("hevc_nvenc", V4L2, 1080, 30), (2.5, 0.2)),
    ]);
    script
}

fn survey_with(script: &mut Script, codecs: Vec<Candidates>) -> Survey {
    let host = Host {
        encoders: names(&[SOFTWARE, V4L2]),
        decoders: names(&[SOFTWARE, V4L2]),
        machine: "test".into(),
        cpus: 4,
        player: "p".into(),
        libavcodec: "0".into(),
        codecs,
    };
    survey(&host, Path::new("/tmp/s"), &mut |job| script.answer(job), &mut |_| {}, None)
}

#[test]
fn another_codec_is_timed_from_the_h264_clips_on_the_h264_decoder() {
    let mut script = pi_with_hevc();
    let made = survey_with(&mut script, hevc());
    let advice = &made.recommendation.codecs[0];
    assert_eq!(advice.codec, "H265");
    assert_eq!(advice.encoder, "hevc_nvenc");
    let labels: Vec<String> = advice.qualified.iter().map(|q| q.point.label()).collect();
    assert_eq!(labels, ["1080p60", "1080p30"]);
    assert!(advice.qualified.iter().all(|q| q.decoder == V4L2), "the H.264 clips are read on the H.264 decoder");
    let readers: Vec<&str> = advice.decoders.iter().map(|d| d.decoder.as_str()).collect();
    assert_eq!(readers, [SOFTWARE, "hevc_cuvid"]);
    let clip = script.asked.iter().find(|j| j.kind == ProbeKind::Fixture && j.encoder == "libx265").unwrap();
    assert!(clip.clip.ends_with("clip-hevc-1920x1080-60.mkv"), "{}", clip.clip);
    let timed: Vec<i32> = script
        .asked
        .iter()
        .filter(|j| j.kind == ProbeKind::Encode && j.encoder == "libx265")
        .map(|j| j.height)
        .collect();
    assert_eq!(timed, [720, 1080], "a software encoder failing at 1080 for good stops there");
}

#[test]
fn surveying_other_codecs_leaves_the_h264_advice_as_it_was() {
    let alone = survey_with(&mut pi_with_hevc(), Vec::new()).recommendation;
    let mut with = survey_with(&mut pi_with_hevc(), hevc()).recommendation;
    assert_eq!(with.codecs.len(), 1);
    with.codecs.clear();
    assert_eq!(with, alone);
}

#[test]
fn a_codec_without_its_software_encoder_gets_no_clip_to_decode() {
    let mut script = pi_with_hevc();
    let only_hardware =
        vec![Candidates { codec: Codec::H265, encoders: names(&["hevc_nvenc"]), decoders: names(&[SOFTWARE]) }];
    let made = survey_with(&mut script, only_hardware);
    assert!(made.recommendation.codecs[0].decoders.is_empty());
    assert!(!script.asked.iter().any(|j| j.kind == ProbeKind::Fixture && j.encoder != SOFTWARE));
    assert_eq!(made.recommendation.codecs[0].encoder, "hevc_nvenc");
}
