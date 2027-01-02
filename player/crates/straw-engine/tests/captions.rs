//! Subtitles reach the encoded pictures, in the right place, at the right time, and only then.

use std::path::Path;
use std::sync::{Arc, Mutex};
use std::time::Duration;

use straw_engine::captions::{CaptionFormat, SubtitleSource, prepare};
use straw_engine::{Command, Event, MediaSink, Output, Subtitles, TrackSpec, spawn};
use straw_media::{Access, AccessUnit, Codec, OpusPacket};
use tokio::sync::mpsc;
use tokio_util::sync::CancellationToken;

const SIZE: (i32, i32) = (640, 360);

#[derive(Clone, Default)]
struct Collect(Arc<Mutex<Vec<AccessUnit>>>);

impl MediaSink for Collect {
    fn video(&mut self, unit: AccessUnit) {
        self.0.lock().unwrap().push(unit);
    }
    fn audio(&mut self, _: OpusPacket) {}
}

fn output() -> Output {
    Output {
        codec: Codec::H264,
        encoder: "software".into(),
        decoder: "software".into(),
        width: SIZE.0,
        height: SIZE.1,
        fps: 30,
        bitrate: 3_000_000,
        video: true,
    }
}

fn file(format: CaptionFormat, text: &str, offset: f64) -> Subtitles {
    let prepared = prepare(format, text.as_bytes()).expect("readable subtitles");
    Subtitles { source: SubtitleSource::File(Arc::new(prepared)), offset }
}

/// Brightness of the lower middle of each picture sent, by its time, as a viewer decodes it.
fn lower_middle(units: &[AccessUnit]) -> Vec<(f64, u8)> {
    let folder = tempfile::tempdir().unwrap();
    let path = folder.path().join("sent.h264");
    let stream: Vec<u8> = units.iter().flat_map(|u| u.payload.iter().copied()).collect();
    std::fs::write(&path, stream).unwrap();
    let mut seen = Vec::new();
    straw_av::fixture::each_picture(&path, |frame| {
        let planes = frame.planes_mut().unwrap().expect("a plain picture");
        let (rows, columns) = (300..345, 200..440);
        let brightest =
            rows.flat_map(|y| columns.clone().map(move |x| (x, y))).map(|(x, y)| planes.luma[y * planes.stride + x]);
        seen.push(brightest.max().unwrap());
    })
    .unwrap();
    let mut times: Vec<f64> = units.iter().map(|u| u.pts.unwrap().seconds()).collect();
    times.sort_by(f64::total_cmp);
    assert_eq!(times.len(), seen.len());
    times.into_iter().zip(seen).collect()
}

/// Play `clip` from `start` with `subtitles` until `until` seconds were sent.
async fn play(clip: &Path, start: f64, subtitles: Option<Subtitles>, until: f64) -> (Vec<AccessUnit>, Vec<Event>) {
    let sent = Collect::default();
    let (events_tx, mut events) = mpsc::unbounded_channel();
    let cancel = CancellationToken::new();
    let player = spawn(output(), Box::new(sent.clone()), events_tx, cancel.clone());
    let spec = TrackSpec {
        id: "c".into(),
        url: clip.to_string_lossy().into_owned(),
        start,
        subtitles,
        ..TrackSpec::default()
    };
    player.commands.send(Command::Play(spec)).await.unwrap();
    let wait = Duration::from_secs_f64(until - start + 10.0);
    let done = async {
        while sent.0.lock().unwrap().last().is_none_or(|u| u.pts.unwrap().seconds() < until) {
            tokio::time::sleep(Duration::from_millis(20)).await;
        }
    };
    tokio::time::timeout(wait, done).await.expect("the clip plays");
    cancel.cancel();
    player.join().await;
    let mut heard = Vec::new();
    while let Ok(event) = events.try_recv() {
        heard.push(event);
    }
    let units = sent.0.lock().unwrap().clone();
    (units, heard)
}

/// A dark clip, so that bright pixels can only be the text.
fn dark(folder: &Path, subtitles: Option<&str>, clock: f64) -> std::path::PathBuf {
    let path = folder.join("dark.mkv");
    straw_av::fixture::make_dark_clip(&path, [SIZE.0, SIZE.1, 30], 6.0, subtitles, clock).unwrap();
    path
}

fn shown(pictures: &[(f64, u8)], from: f64, to: f64) -> Vec<bool> {
    let within: Vec<bool> = pictures.iter().filter(|(t, _)| *t >= from && *t < to).map(|(_, v)| *v > 150).collect();
    assert!(!within.is_empty(), "no pictures from {from} to {to}");
    within
}

const SRT: &str = "1\n00:00:01,000 --> 00:00:02,000\nHELLO THERE\n";

#[tokio::test(flavor = "multi_thread", worker_threads = 2)]
async fn a_line_shows_for_its_time_and_no_longer() {
    let folder = tempfile::tempdir().unwrap();
    let clip = dark(folder.path(), None, 0.0);
    for (format, text) in [
        (CaptionFormat::Srt, SRT),
        (CaptionFormat::Vtt, "WEBVTT\n\n00:01.000 --> 00:02.000\nHELLO THERE\n"),
        (
            CaptionFormat::Srv3,
            r#"<timedtext format="3"><body><p t="1000" d="1000">HELLO THERE HELLO THERE</p></body></timedtext>"#,
        ),
    ] {
        let (units, events) = play(&clip, 0.0, Some(file(format, text, 0.0)), 2.8).await;
        let pictures = lower_middle(&units);
        assert!(shown(&pictures, 0.0, 0.97).iter().all(|s| !s), "{format:?}: before its time");
        assert!(shown(&pictures, 1.05, 1.95).iter().all(|s| *s), "{format:?}: in its time");
        assert!(shown(&pictures, 2.05, 2.8).iter().all(|s| !s), "{format:?}: after its time");
        assert!(!events.iter().any(|e| matches!(e, Event::SubtitlesFailed(..))));
    }
}

#[tokio::test(flavor = "multi_thread", worker_threads = 2)]
async fn a_line_keeps_its_time_after_a_seek_and_moves_with_the_offset() {
    let folder = tempfile::tempdir().unwrap();
    let clip = dark(folder.path(), None, 0.0);
    let (units, _) = play(&clip, 1.5, Some(file(CaptionFormat::Srt, SRT, 1.0)), 3.5).await;
    let pictures = lower_middle(&units);
    assert!(shown(&pictures, 1.5, 1.95).iter().all(|s| !s), "moved one second later");
    assert!(shown(&pictures, 2.05, 2.95).iter().all(|s| *s));
    assert!(shown(&pictures, 3.05, 3.5).iter().all(|s| !s));
}

#[tokio::test(flavor = "multi_thread", worker_threads = 2)]
async fn a_stream_inside_the_media_is_drawn_as_it_is_read() {
    let folder = tempfile::tempdir().unwrap();
    // A clock that does not start at zero, as in anything cut from a broadcast.
    let clip = dark(folder.path(), Some(SRT), 7.0);
    let stream = straw_av::describe::probe(&clip.to_string_lossy(), &straw_av::input::OpenOptions::default())
        .unwrap()
        .subtitles[0]
        .index;
    let inside = |index| Some(Subtitles { source: SubtitleSource::Stream(index), offset: 0.0 });
    let (units, events) = play(&clip, 0.0, inside(stream), 2.8).await;
    let pictures = lower_middle(&units);
    assert!(shown(&pictures, 0.0, 0.97).iter().all(|s| !s));
    assert!(shown(&pictures, 1.05, 1.95).iter().all(|s| *s), "{events:?}");
    assert!(shown(&pictures, 2.05, 2.8).iter().all(|s| !s));

    let (units, events) = play(&clip, 0.0, inside(7), 0.5).await;
    assert!(!units.is_empty(), "it plays all the same");
    assert!(
        events.iter().any(|e| matches!(e, Event::SubtitlesFailed(id, why) if id == "c" && why.contains("no subtitle"))),
        "{events:?}"
    );
}

#[tokio::test(flavor = "multi_thread", worker_threads = 2)]
async fn subtitles_change_and_go_while_it_plays() {
    let folder = tempfile::tempdir().unwrap();
    let clip = dark(folder.path(), None, 0.0);
    let always = "1\n00:00:00,000 --> 00:01:00,000\nHELLO THERE\n";
    let sent = Collect::default();
    let (events_tx, mut events) = mpsc::unbounded_channel();
    let cancel = CancellationToken::new();
    let player = spawn(output(), Box::new(sent.clone()), events_tx, cancel.clone());
    let spec = TrackSpec { id: "c".into(), url: clip.to_string_lossy().into_owned(), ..TrackSpec::default() };
    player.commands.send(Command::Play(spec)).await.unwrap();
    let mut runs = Vec::new();
    for subtitles in [None, Some(file(CaptionFormat::Srt, always, 0.0)), None] {
        if !runs.is_empty() {
            player.commands.send(Command::Subtitles(subtitles)).await.unwrap();
            tokio::time::sleep(Duration::from_millis(150)).await;
        }
        let before = sent.0.lock().unwrap().len();
        tokio::time::sleep(Duration::from_millis(1200)).await;
        runs.push(sent.0.lock().unwrap()[before..].to_vec());
    }
    while let Ok(event) = events.try_recv() {
        assert!(!matches!(event, Event::End(..)), "changing subtitles ends nothing");
    }
    cancel.cancel();
    player.join().await;
    let text: Vec<Vec<bool>> = runs
        .iter()
        .map(|units| {
            let key = units.iter().position(|u| u.access == Access::Independent).expect("a key frame");
            lower_middle(&units[key..]).iter().map(|(_, v)| *v > 150).collect()
        })
        .collect();
    assert!(text[0].iter().all(|s| !s));
    assert!(text[1].iter().all(|s| *s), "drawn from the change on");
    assert!(text[2].iter().all(|s| !s), "gone again");
    let places: Vec<f64> = runs.iter().map(|units| units[0].pts.unwrap().seconds()).collect();
    assert!(places.windows(2).all(|p| p[1] > p[0] && p[1] - p[0] < 2.5), "it goes on where it was: {places:?}");
}

#[test]
fn what_cannot_be_read_says_why() {
    for (format, data) in [
        (CaptionFormat::Srt, &b""[..]),
        (CaptionFormat::Vtt, b"WEBVTT\n"),
        (CaptionFormat::Srv3, b"<html>not captions"),
        (CaptionFormat::Srv3, br#"<timedtext format="3"><body></body></timedtext>"#),
        (CaptionFormat::Ass, b"hello"),
    ] {
        let why = prepare(format, data).err().expect("unreadable");
        assert!(why.contains("could not be read"), "{why}");
    }
}
