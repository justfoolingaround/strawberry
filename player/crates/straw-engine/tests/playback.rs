//! A real clip played end to end through the player into a collecting sink.

use std::sync::{Arc, Mutex};
use std::time::{Duration, Instant};

use straw_engine::{Command, EndReason, Event, MediaSink, Output, TrackSpec, spawn};
use straw_media::{Access, AccessUnit, Codec, OpusPacket};
use tokio::sync::mpsc;
use tokio_util::sync::CancellationToken;

#[derive(Default)]
struct Sent {
    video: Vec<(AccessUnit, Instant)>,
    audio: Vec<(OpusPacket, Instant)>,
}

struct Collect(Arc<Mutex<Sent>>);

impl MediaSink for Collect {
    fn video(&mut self, unit: AccessUnit) {
        self.0.lock().unwrap().video.push((unit, Instant::now()));
    }
    fn audio(&mut self, packet: OpusPacket) {
        self.0.lock().unwrap().audio.push((packet, Instant::now()));
    }
}

fn output() -> Output {
    Output {
        codec: Codec::H264,
        encoder: "software".into(),
        decoder: "software".into(),
        width: 320,
        height: 180,
        fps: 30,
        bitrate: 400_000,
        video: true,
    }
}

/// A 4:3 H.264 clip and a separate 44.1 kHz WAV, both `seconds` long.
fn clip(dir: &std::path::Path, seconds: f64) -> (String, String) {
    let video = dir.join("clip.mp4");
    straw_av::fixture::make_clip(&video, 320, 240, 60, seconds, straw_av::codec::Codec::H264).unwrap();
    let audio = dir.join("tone.wav");
    let rate = 44_100_u32;
    let samples = (f64::from(rate) * seconds) as u32;
    let mut wav = Vec::new();
    wav.extend_from_slice(b"RIFF");
    wav.extend_from_slice(&(36 + samples * 2).to_le_bytes());
    wav.extend_from_slice(b"WAVEfmt ");
    wav.extend_from_slice(&16_u32.to_le_bytes());
    for half in [1_u16, 1] {
        wav.extend_from_slice(&half.to_le_bytes());
    }
    wav.extend_from_slice(&rate.to_le_bytes());
    wav.extend_from_slice(&(rate * 2).to_le_bytes());
    for half in [2_u16, 16] {
        wav.extend_from_slice(&half.to_le_bytes());
    }
    wav.extend_from_slice(b"data");
    wav.extend_from_slice(&(samples * 2).to_le_bytes());
    wav.resize(wav.len() + (samples * 2) as usize, 0);
    std::fs::write(&audio, wav).unwrap();
    (video.to_string_lossy().into_owned(), audio.to_string_lossy().into_owned())
}

async fn next_event(events: &mut mpsc::UnboundedReceiver<Event>) -> Event {
    tokio::time::timeout(Duration::from_secs(20), events.recv()).await.expect("an event in time").expect("events open")
}

#[tokio::test(flavor = "multi_thread", worker_threads = 2)]
async fn a_clip_plays_in_real_time_with_its_separate_audio_and_then_ends() {
    let dir = tempfile::tempdir().unwrap();
    let (video, audio) = clip(dir.path(), 2.0);
    let sent = Arc::new(Mutex::new(Sent::default()));
    let (events_tx, mut events) = mpsc::unbounded_channel();
    let cancel = CancellationToken::new();
    let player = spawn(output(), Box::new(Collect(Arc::clone(&sent))), events_tx, cancel.clone());
    let spec = TrackSpec { id: "a".into(), url: video, audio_url: Some(audio), audio: true, ..TrackSpec::default() };
    let began = Instant::now();
    player.commands.send(Command::Play(spec)).await.unwrap();
    assert_eq!(next_event(&mut events).await, Event::Start("a".into()));
    assert_eq!(next_event(&mut events).await, Event::End("a".into(), EndReason::Finished));
    let wall = began.elapsed().as_secs_f64();
    cancel.cancel();
    player.join().await;

    let sent = sent.lock().unwrap();
    // 60 fps thinned to 30: about 60 pictures in two seconds, the first a key frame.
    assert!((55..=62).contains(&sent.video.len()), "{} pictures", sent.video.len());
    assert_eq!(sent.video[0].0.access, Access::Independent);
    let times: Vec<f64> = sent.video.iter().map(|(u, _)| u.pts.unwrap().seconds()).collect();
    assert!(times.windows(2).all(|w| w[1] > w[0]), "picture times advance");
    // 2 s of audio is 100 Opus packets, give or take the edges.
    assert!((95..=103).contains(&sent.audio.len()), "{} audio packets", sent.audio.len());
    // Released on the clock, not as fast as made.
    assert!(wall > 1.7, "played in {wall:.2} s");
    let span = sent.video.last().unwrap().1 - sent.video[0].1;
    assert!(span.as_secs_f64() > 1.6, "pictures spread over {span:?}");
}

#[tokio::test(flavor = "multi_thread", worker_threads = 2)]
async fn a_missing_file_fails_with_a_message_that_names_no_path() {
    let sent = Arc::new(Mutex::new(Sent::default()));
    let (events_tx, mut events) = mpsc::unbounded_channel();
    let cancel = CancellationToken::new();
    let player = spawn(output(), Box::new(Collect(sent)), events_tx, cancel.clone());
    let spec = TrackSpec { id: "b".into(), url: "/nonexistent/secret-name.mp4".into(), ..TrackSpec::default() };
    player.commands.send(Command::Play(spec)).await.unwrap();
    match next_event(&mut events).await {
        Event::Exception(id, message) => {
            assert_eq!(id, "b");
            assert!(!message.contains("secret-name"), "{message}");
        }
        other => panic!("expected an exception, got {other:?}"),
    }
    assert_eq!(next_event(&mut events).await, Event::End("b".into(), EndReason::LoadFailed));
    cancel.cancel();
    player.join().await;
}

#[tokio::test(flavor = "multi_thread", worker_threads = 2)]
async fn a_stall_shows_the_picture_and_unstalling_resumes_where_it_was() {
    let dir = tempfile::tempdir().unwrap();
    let (video, _) = clip(dir.path(), 4.0);
    let sent = Arc::new(Mutex::new(Sent::default()));
    let (events_tx, mut events) = mpsc::unbounded_channel();
    let cancel = CancellationToken::new();
    let player = spawn(output(), Box::new(Collect(Arc::clone(&sent))), events_tx, cancel.clone());
    let spec = TrackSpec { id: "c".into(), url: video.clone(), ..TrackSpec::default() };
    player.commands.send(Command::Play(spec)).await.unwrap();
    assert_eq!(next_event(&mut events).await, Event::Start("c".into()));
    tokio::time::sleep(Duration::from_millis(800)).await;
    let jpeg = player.preview_jpeg(160).expect("a preview once pictures went out");
    assert_eq!(&jpeg[..2], &[0xFF, 0xD8]);
    // A picture made from the clip itself stands in for a slate.
    let picture = TrackSpec { id: "slate".into(), url: video, ..TrackSpec::default() };
    player.commands.send(Command::Stall(Some(picture))).await.unwrap();
    tokio::time::sleep(Duration::from_millis(600)).await;
    let stalled = player.state.borrow().clone();
    assert!(stalled.stalled);
    assert_eq!(stalled.track.as_deref(), Some("c"));
    let kept = stalled.position;
    assert!((0.5..1.2).contains(&kept), "position kept at {kept}");
    player.commands.send(Command::Stall(None)).await.unwrap();
    tokio::time::sleep(Duration::from_millis(600)).await;
    let resumed = player.state.borrow().clone();
    assert!(!resumed.stalled);
    assert!(resumed.position >= kept, "resumed at {} after {kept}", resumed.position);
    cancel.cancel();
    player.join().await;
}

#[tokio::test(flavor = "multi_thread", worker_threads = 2)]
async fn a_held_player_sends_nothing_and_starts_at_the_beginning_once_let_go() {
    let dir = tempfile::tempdir().unwrap();
    let (video, _) = clip(dir.path(), 2.0);
    let sent = Arc::new(Mutex::new(Sent::default()));
    let (events_tx, mut events) = mpsc::unbounded_channel();
    let cancel = CancellationToken::new();
    let player = spawn(output(), Box::new(Collect(Arc::clone(&sent))), events_tx, cancel.clone());
    player.commands.send(Command::Hold(true)).await.unwrap();
    let spec = TrackSpec { id: "d".into(), url: video, ..TrackSpec::default() };
    player.commands.send(Command::Play(spec)).await.unwrap();
    tokio::time::sleep(Duration::from_millis(700)).await;
    assert!(sent.lock().unwrap().video.is_empty(), "nothing goes out while held");
    let held = player.state.borrow().clone();
    assert!(!held.paused && !held.started, "a hold is not a pause: {held:?}");
    player.commands.send(Command::Hold(false)).await.unwrap();
    assert_eq!(next_event(&mut events).await, Event::Start("d".into()));
    cancel.cancel();
    player.join().await;
    let first = sent.lock().unwrap().video[0].0.pts.unwrap().seconds();
    assert!(first < 0.05, "the track starts at its beginning, not {first}");
}
