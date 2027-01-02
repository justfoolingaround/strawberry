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
    flushes: usize,
}

struct Collect(Arc<Mutex<Sent>>);

impl MediaSink for Collect {
    fn video(&mut self, unit: AccessUnit) {
        self.0.lock().unwrap().video.push((unit, Instant::now()));
    }
    fn audio(&mut self, packet: OpusPacket) {
        self.0.lock().unwrap().audio.push((packet, Instant::now()));
    }
    fn flush(&mut self) {
        self.0.lock().unwrap().flushes += 1;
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
    wav(&audio, seconds);
    (video.to_string_lossy().into_owned(), audio.to_string_lossy().into_owned())
}

/// `seconds` of 44.1 kHz mono silence as a WAV file.
fn wav(path: &std::path::Path, seconds: f64) {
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
    std::fs::write(path, wav).unwrap();
}

fn voice() -> Output {
    Output { video: false, ..output() }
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
async fn an_encoder_that_cannot_open_says_why_rather_than_that_it_stopped() {
    let dir = tempfile::tempdir().unwrap();
    let (video, _) = clip(dir.path(), 1.0);
    let (events_tx, mut events) = mpsc::unbounded_channel();
    let cancel = CancellationToken::new();
    let broken = Output { encoder: "no_such_encoder".into(), ..output() };
    let player = spawn(broken, Box::new(Collect(Arc::default())), events_tx, cancel.clone());
    let spec = TrackSpec { id: "c".into(), url: video, audio: true, ..TrackSpec::default() };
    player.commands.send(Command::Play(spec)).await.unwrap();
    match next_event(&mut events).await {
        Event::Exception(_, message) => assert!(message.contains("no_such_encoder"), "the cause is lost: {message}"),
        other => panic!("expected an exception, got {other:?}"),
    }
    cancel.cancel();
    player.join().await;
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

#[tokio::test(flavor = "multi_thread", worker_threads = 2)]
async fn a_separate_sound_longer_than_the_picture_plays_to_its_own_end() {
    let dir = tempfile::tempdir().unwrap();
    let (video, _) = clip(dir.path(), 1.0);
    let audio = dir.path().join("long.wav");
    wav(&audio, 2.5);
    let sent = Arc::new(Mutex::new(Sent::default()));
    let (events_tx, mut events) = mpsc::unbounded_channel();
    let cancel = CancellationToken::new();
    let player = spawn(output(), Box::new(Collect(Arc::clone(&sent))), events_tx, cancel.clone());
    let audio = Some(audio.to_string_lossy().into_owned());
    let spec = TrackSpec { id: "e".into(), url: video, audio_url: audio, audio: true, ..TrackSpec::default() };
    player.commands.send(Command::Play(spec)).await.unwrap();
    assert_eq!(next_event(&mut events).await, Event::Start("e".into()));
    assert_eq!(next_event(&mut events).await, Event::End("e".into(), EndReason::Finished));
    cancel.cancel();
    player.join().await;
    let sent = sent.lock().unwrap();
    // 2.5 s of sound is 125 packets: all of it, not only the picture's first second.
    assert!((120..=128).contains(&sent.audio.len()), "{} audio packets", sent.audio.len());
}

#[tokio::test(flavor = "multi_thread", worker_threads = 2)]
async fn voice_with_a_separate_sound_opens_only_the_sound() {
    let dir = tempfile::tempdir().unwrap();
    let audio = dir.path().join("tone.wav");
    wav(&audio, 1.0);
    let sent = Arc::new(Mutex::new(Sent::default()));
    let (events_tx, mut events) = mpsc::unbounded_channel();
    let cancel = CancellationToken::new();
    let player = spawn(voice(), Box::new(Collect(Arc::clone(&sent))), events_tx, cancel.clone());
    // The picture's address is never opened: it does not even exist.
    let spec = TrackSpec {
        id: "f".into(),
        url: dir.path().join("missing.mp4").to_string_lossy().into_owned(),
        audio_url: Some(audio.to_string_lossy().into_owned()),
        audio: true,
        ..TrackSpec::default()
    };
    player.commands.send(Command::Play(spec)).await.unwrap();
    assert_eq!(next_event(&mut events).await, Event::Start("f".into()));
    assert_eq!(next_event(&mut events).await, Event::End("f".into(), EndReason::Finished));
    cancel.cancel();
    player.join().await;
    let sent = sent.lock().unwrap();
    assert!(sent.video.is_empty());
    assert!((45..=52).contains(&sent.audio.len()), "{} audio packets", sent.audio.len());
}

#[tokio::test(flavor = "multi_thread", worker_threads = 2)]
async fn voice_refuses_a_track_without_sound_instead_of_looping_on_nothing() {
    let dir = tempfile::tempdir().unwrap();
    let silent = dir.path().join("silent.mp4");
    straw_av::fixture::make_clip(&silent, 160, 120, 30, 0.5, straw_av::codec::Codec::H264).unwrap();
    let sent = Arc::new(Mutex::new(Sent::default()));
    let (events_tx, mut events) = mpsc::unbounded_channel();
    let cancel = CancellationToken::new();
    let player = spawn(voice(), Box::new(Collect(sent)), events_tx, cancel.clone());
    let url = silent.to_string_lossy().into_owned();
    let spec = TrackSpec { id: "g".into(), url, audio: true, looped: true, ..TrackSpec::default() };
    player.commands.send(Command::Play(spec)).await.unwrap();
    assert!(matches!(next_event(&mut events).await, Event::Exception(id, _) if id == "g"));
    assert_eq!(next_event(&mut events).await, Event::End("g".into(), EndReason::LoadFailed));
    tokio::time::sleep(Duration::from_millis(300)).await;
    assert!(events.try_recv().is_err(), "it did not open again");
    cancel.cancel();
    player.join().await;
}

#[tokio::test(flavor = "multi_thread", worker_threads = 2)]
async fn a_hanging_open_does_not_hold_up_the_player() {
    // A server that takes the connection and never answers.
    let server = std::net::TcpListener::bind("127.0.0.1:0").unwrap();
    let url = format!("http://{}/stream.ts", server.local_addr().unwrap());
    let sent = Arc::new(Mutex::new(Sent::default()));
    let (events_tx, mut events) = mpsc::unbounded_channel();
    let cancel = CancellationToken::new();
    let player = spawn(output(), Box::new(Collect(sent)), events_tx, cancel.clone());
    player.commands.send(Command::Play(TrackSpec { id: "h".into(), url, ..TrackSpec::default() })).await.unwrap();
    tokio::time::sleep(Duration::from_millis(300)).await;
    let asked = Instant::now();
    player.commands.send(Command::Stop).await.unwrap();
    assert_eq!(next_event(&mut events).await, Event::End("h".into(), EndReason::Stopped));
    assert!(asked.elapsed() < Duration::from_secs(1), "the stop waited {:?}", asked.elapsed());
    cancel.cancel();
    let closing = Instant::now();
    player.join().await;
    assert!(closing.elapsed() < Duration::from_secs(3), "the open was interrupted, not waited out");
    drop(server);
}

#[tokio::test(flavor = "multi_thread", worker_threads = 2)]
async fn times_count_from_the_start_of_the_media_not_of_its_container_clock() {
    let dir = tempfile::tempdir().unwrap();
    // A clip cut from a longer recording: its clock starts at 90 s.
    let cut = dir.path().join("clip.mkv");
    straw_av::fixture::make_clip_from(&cut, 320, 240, 30, 3.0, straw_av::codec::Codec::H264, 90.0).unwrap();
    let opened = straw_av::input::Input::open(&cut.to_string_lossy()).unwrap().start.unwrap();
    assert!(opened > 89.0, "the fixture's clock starts at {opened}");
    for start in [0.0, 1.5] {
        let sent = Arc::new(Mutex::new(Sent::default()));
        let (events_tx, mut events) = mpsc::unbounded_channel();
        let cancel = CancellationToken::new();
        let player = spawn(output(), Box::new(Collect(Arc::clone(&sent))), events_tx, cancel.clone());
        let url = cut.to_string_lossy().into_owned();
        player
            .commands
            .send(Command::Play(TrackSpec { id: "i".into(), url, start, ..TrackSpec::default() }))
            .await
            .unwrap();
        assert_eq!(next_event(&mut events).await, Event::Start("i".into()));
        tokio::time::sleep(Duration::from_millis(200)).await;
        let position = player.state.borrow().position;
        cancel.cancel();
        player.join().await;
        let first = sent.lock().unwrap().video[0].0.pts.unwrap().seconds();
        assert!((first - start).abs() < 0.1, "asked for {start}, the first picture is at {first}");
        assert!(position < start + 1.0, "asked for {start}, reported {position}");
    }
}

/// A seek in HLS lands where it was asked, with a picture that decodes: both kinds of segment
/// (FFmpeg before 8.0 reads fragmented MP4 by the first segment's table after its own seek).
#[tokio::test(flavor = "multi_thread", worker_threads = 2)]
async fn hls_starts_where_it_is_asked_to_in_both_kinds_of_segment() {
    for mp4 in [true, false] {
        let dir = tempfile::tempdir().unwrap();
        let list = dir.path().join("index.m3u8");
        straw_av::fixture::make_hls(&list, 320, 240, 30, 9.0, mp4).unwrap();
        for start in [0.0, 0.02, 1.0, 4.0, 6.5] {
            let sent = Arc::new(Mutex::new(Sent::default()));
            let (events_tx, mut events) = mpsc::unbounded_channel();
            let cancel = CancellationToken::new();
            let player = spawn(output(), Box::new(Collect(Arc::clone(&sent))), events_tx, cancel.clone());
            let url = list.to_string_lossy().into_owned();
            let track = TrackSpec { id: "s".into(), url, start, ..TrackSpec::default() };
            player.commands.send(Command::Play(track)).await.unwrap();
            assert_eq!(next_event(&mut events).await, Event::Start("s".into()), "mp4 {mp4}, from {start}");
            tokio::time::sleep(Duration::from_millis(400)).await;
            let duration = player.state.borrow().duration.unwrap();
            cancel.cancel();
            player.join().await;
            let sent = sent.lock().unwrap();
            let first = sent.video[0].0.pts.unwrap().seconds();
            assert!((first - start).abs() < 0.1, "mp4 {mp4}: asked for {start}, the first picture is at {first}");
            assert!(sent.video.len() > 5, "mp4 {mp4}, from {start}: {} pictures", sent.video.len());
            assert!((duration - 9.0).abs() < 0.2, "mp4 {mp4}, from {start}: {duration} s long");
        }
    }
}

/// Answer HTTP with what `body` gives for a path (`here.m3u8` leads to `live.m3u8`), keeping
/// connections open as servers do; returns the address.
fn serve(body: impl Fn(&str) -> Vec<u8> + Send + Sync + 'static) -> String {
    use std::io::{BufRead, BufReader, Write};
    let server = std::net::TcpListener::bind("127.0.0.1:0").unwrap();
    let address = format!("http://{}", server.local_addr().unwrap());
    let body = Arc::new(body);
    std::thread::spawn(move || {
        for mut stream in server.incoming().flatten() {
            let body = Arc::clone(&body);
            std::thread::spawn(move || {
                let mut lines = BufReader::new(stream.try_clone().unwrap()).lines().map_while(std::result::Result::ok);
                while let Some(asked) = lines.next() {
                    lines.by_ref().take_while(|line| !line.is_empty()).for_each(drop);
                    let path = asked.split(' ').nth(1).unwrap_or_default().trim_start_matches('/');
                    let (status, body) = match path {
                        "here.m3u8" => ("302 Found\r\nLocation: /live.m3u8", Vec::new()),
                        _ => ("200 OK", body(path)),
                    };
                    let head = format!("HTTP/1.1 {status}\r\nContent-Length: {}\r\n\r\n", body.len());
                    // The reader may have left already: nothing to do about it here.
                    if stream.write_all(head.as_bytes()).and_then(|()| stream.write_all(&body)).is_err() {
                        return;
                    }
                }
            });
        }
    });
    address
}

/// Servers name HLS media as they like (`.fmp4`), and browsers play it: so does this.
#[tokio::test(flavor = "multi_thread", worker_threads = 2)]
async fn hls_plays_whatever_its_files_are_called() {
    let dir = tempfile::tempdir().unwrap();
    let list = dir.path().join("index.m3u8");
    straw_av::fixture::make_hls(&list, 320, 240, 30, 4.0, true).unwrap();
    let text = std::fs::read_to_string(&list).unwrap();
    assert!(text.contains(".m4s") && text.contains(".mp4"), "{text}");
    std::fs::write(&list, text.replace(".m4s", ".fmp4").replace(".mp4", ".fmp4")).unwrap();
    for file in std::fs::read_dir(dir.path()).unwrap().flatten().map(|f| f.path()) {
        if file != list {
            std::fs::rename(&file, file.with_extension("fmp4")).unwrap();
        }
    }
    let sent = Arc::new(Mutex::new(Sent::default()));
    let (events_tx, mut events) = mpsc::unbounded_channel();
    let cancel = CancellationToken::new();
    let player = spawn(output(), Box::new(Collect(Arc::clone(&sent))), events_tx, cancel.clone());
    let folder = dir.path().to_owned();
    let url = format!("{}/index.m3u8", serve(move |name| std::fs::read(folder.join(name)).unwrap_or_default()));
    player.commands.send(Command::Play(TrackSpec { id: "n".into(), url, ..TrackSpec::default() })).await.unwrap();
    assert_eq!(next_event(&mut events).await, Event::Start("n".into()));
    tokio::time::sleep(Duration::from_millis(400)).await;
    cancel.cancel();
    player.join().await;
    assert!(sent.lock().unwrap().video.len() > 5);
}

/// A low-latency live stream is played by its parts, from close to the newest, each once, to its
/// end; also where the playlist's address leads to another, as it does with many servers.
#[tokio::test(flavor = "multi_thread", worker_threads = 2)]
async fn a_low_latency_stream_is_followed_part_by_part() {
    use std::fmt::Write;
    const PART: f64 = 2.0;
    let dir = tempfile::tempdir().unwrap();
    straw_av::fixture::make_hls(&dir.path().join("index.m3u8"), 320, 240, 30, 12.0, true).unwrap();
    for start in ["master.m3u8", "here.m3u8"] {
        let asked = Arc::new(Mutex::new(Vec::new()));
        let (folder, log, began) = (dir.path().to_owned(), Arc::clone(&asked), Instant::now());
        // Four parts of two seconds are out at first, and then one every two seconds; three make
        // a segment. The whole segments are listed by a name that is not there.
        let address = serve(move |name| {
            if name == "master.m3u8" {
                return b"#EXTM3U\n#EXT-X-STREAM-INF:BANDWIDTH=1\nlive.m3u8\n".to_vec();
            }
            if name != "live.m3u8" {
                log.lock().unwrap().push(name.to_owned());
                return std::fs::read(folder.join(name)).unwrap_or_default();
            }
            let out = (4 + (began.elapsed().as_secs_f64() / PART) as usize).min(6);
            let mut text = "#EXTM3U\n#EXT-X-TARGETDURATION:6\n#EXT-X-MEDIA-SEQUENCE:5\n\
                #EXT-X-SERVER-CONTROL:PART-HOLD-BACK=3\n#EXT-X-PART-INF:PART-TARGET=2\n#EXT-X-MAP:URI=\"init.mp4\"\n"
                .to_owned();
            for part in 0..out {
                writeln!(text, "#EXT-X-PART:DURATION=2,URI=\"index{part}.m4s\",INDEPENDENT=YES").unwrap();
                if part % 3 == 2 {
                    text += "#EXTINF:6,\nwhole.m4s\n";
                }
            }
            text += if out == 6 { "#EXT-X-ENDLIST\n" } else { "#EXT-X-PRELOAD-HINT:TYPE=PART,URI=\"next.m4s\"\n" };
            text.into_bytes()
        });
        let sent = Arc::new(Mutex::new(Sent::default()));
        let (events_tx, mut events) = mpsc::unbounded_channel();
        let player = spawn(output(), Box::new(Collect(Arc::clone(&sent))), events_tx, CancellationToken::new());
        let url = format!("{address}/{start}");
        let track = TrackSpec { id: "l".into(), url, live: true, ..TrackSpec::default() };
        player.commands.send(Command::Play(track)).await.unwrap();
        assert_eq!(next_event(&mut events).await, Event::Start("l".into()), "{start}");
        let end = tokio::time::timeout(Duration::from_secs(20), next_event(&mut events)).await;
        assert!(matches!(end, Ok(Event::End(_, EndReason::Finished))), "{start}: {end:?}");
        drop(player);
        let parts: Vec<_> =
            asked.lock().unwrap().iter().filter(|n| !n.is_empty() && *n != "init.mp4").cloned().collect();
        assert_eq!(parts, ["index2.m4s", "index3.m4s", "index4.m4s", "index5.m4s"], "{start}");
        let pictures = sent.lock().unwrap().video.len();
        assert!((230..=245).contains(&pictures), "{start}: {pictures} pictures in eight seconds");
    }
}

#[tokio::test(flavor = "multi_thread", worker_threads = 2)]
async fn released_media_is_flushed_on_a_seek_replace_or_stop_but_not_at_the_end() {
    let dir = tempfile::tempdir().unwrap();
    let (video, audio) = clip(dir.path(), 0.5);
    let sent = Arc::new(Mutex::new(Sent::default()));
    let (events_tx, mut events) = mpsc::unbounded_channel();
    let cancel = CancellationToken::new();
    let player = spawn(output(), Box::new(Collect(Arc::clone(&sent))), events_tx, cancel.clone());
    let track = |id: &str| TrackSpec {
        id: id.into(),
        url: video.clone(),
        audio_url: Some(audio.clone()),
        audio: true,
        ..TrackSpec::default()
    };
    player.commands.send(Command::Play(track("a"))).await.unwrap();
    assert_eq!(next_event(&mut events).await, Event::Start("a".into()));
    assert_eq!(next_event(&mut events).await, Event::End("a".into(), EndReason::Finished));
    assert_eq!(sent.lock().unwrap().flushes, 0, "the end of a track keeps its last media going out");
    player.commands.send(Command::Play(track("b"))).await.unwrap();
    assert_eq!(next_event(&mut events).await, Event::Start("b".into()));
    player.commands.send(Command::Seek(0.1)).await.unwrap();
    player.commands.send(Command::Play(track("c"))).await.unwrap();
    assert_eq!(next_event(&mut events).await, Event::End("b".into(), EndReason::Replaced));
    player.commands.send(Command::Stop).await.unwrap();
    loop {
        if next_event(&mut events).await == Event::End("c".into(), EndReason::Stopped) {
            break;
        }
    }
    assert_eq!(sent.lock().unwrap().flushes, 3, "the seek, the replacement and the stop");
    cancel.cancel();
    player.join().await;
}

#[tokio::test(flavor = "multi_thread", worker_threads = 2)]
async fn a_new_track_never_previews_the_previous_one() {
    let dir = tempfile::tempdir().unwrap();
    let (video, _) = clip(dir.path(), 0.5);
    let (events_tx, mut events) = mpsc::unbounded_channel();
    let cancel = CancellationToken::new();
    let player = spawn(output(), Box::new(Collect(Arc::default())), events_tx, cancel.clone());
    player
        .commands
        .send(Command::Play(TrackSpec { id: "a".into(), url: video, ..TrackSpec::default() }))
        .await
        .unwrap();
    assert_eq!(next_event(&mut events).await, Event::Start("a".into()));
    assert_eq!(next_event(&mut events).await, Event::End("a".into(), EndReason::Finished));
    assert!(player.preview_jpeg(160).is_some(), "the track left a preview");
    let missing = dir.path().join("missing.mp4").to_string_lossy().into_owned();
    player
        .commands
        .send(Command::Play(TrackSpec { id: "b".into(), url: missing, ..TrackSpec::default() }))
        .await
        .unwrap();
    assert!(matches!(next_event(&mut events).await, Event::Exception(id, _) if id == "b"));
    assert!(player.preview_jpeg(160).is_none(), "the next track shows nothing of the previous one");
    cancel.cancel();
    player.join().await;
}

/// A server that gives a file's first `given` bytes and the rest only once `open` is set.
fn trickle(file: Vec<u8>, given: usize, open: Arc<std::sync::atomic::AtomicBool>) -> String {
    use std::io::{BufRead, BufReader, Write};
    let server = std::net::TcpListener::bind("127.0.0.1:0").unwrap();
    let address = format!("http://{}/clip.ts", server.local_addr().unwrap());
    std::thread::spawn(move || {
        for mut stream in server.incoming().flatten() {
            let (file, open) = (file.clone(), Arc::clone(&open));
            std::thread::spawn(move || {
                let lines = BufReader::new(stream.try_clone().unwrap()).lines().map_while(std::result::Result::ok);
                lines.take_while(|line| !line.is_empty()).for_each(drop);
                let head = format!("HTTP/1.1 200 OK\r\nContent-Length: {}\r\n\r\n", file.len());
                // The reader may leave at any time: nothing to do about it here.
                if stream.write_all(head.as_bytes()).and_then(|()| stream.write_all(&file[..given])).is_err() {
                    return;
                }
                while !open.load(std::sync::atomic::Ordering::Relaxed) {
                    std::thread::sleep(Duration::from_millis(10));
                }
                drop(stream.write_all(&file[given..]));
            });
        }
    });
    address
}

async fn until(player: &straw_engine::PlayerHandle, what: &str, holds: impl Fn(&straw_engine::Snapshot) -> bool) {
    let limit = Instant::now() + Duration::from_secs(10);
    while !holds(&player.state.borrow()) {
        assert!(Instant::now() < limit, "{what}: {:?}", player.state.borrow());
        tokio::time::sleep(Duration::from_millis(20)).await;
    }
}

/// A source that stops giving is starved: the position waits, and what arrives behind the
/// stall picture is counted, kept and played on from, without opening the source again.
#[tokio::test(flavor = "multi_thread", worker_threads = 2)]
async fn a_starved_track_refills_behind_the_stall_picture_and_goes_on() {
    let dir = tempfile::tempdir().unwrap();
    let path = dir.path().join("clip.ts");
    straw_av::fixture::make_clip(&path, 320, 240, 30, 12.0, straw_av::codec::Codec::H264).unwrap();
    let file = std::fs::read(&path).unwrap();
    let third = file.len() / 3;
    let open = Arc::new(std::sync::atomic::AtomicBool::new(false));
    let url = trickle(file, third, Arc::clone(&open));
    let sent = Arc::new(Mutex::new(Sent::default()));
    let (events_tx, mut events) = mpsc::unbounded_channel();
    let cancel = CancellationToken::new();
    let player = spawn(output(), Box::new(Collect(Arc::clone(&sent))), events_tx, cancel.clone());
    player.commands.send(Command::Play(TrackSpec { id: "c".into(), url, ..TrackSpec::default() })).await.unwrap();
    assert_eq!(next_event(&mut events).await, Event::Start("c".into()));
    until(&player, "starved", |s| s.position > 1.0 && s.buffered_until.is_some_and(|until| until - s.position < 0.1))
        .await;
    let starved = player.state.borrow().clone();
    assert!(!starved.buffer_complete, "more is to come: {starved:?}");
    assert!(starved.buffer_bytes.is_some_and(|(have, _)| have < 12_000), "{starved:?}");
    tokio::time::sleep(Duration::from_millis(700)).await;
    let later = player.state.borrow().position;
    assert!(later - starved.position < 0.2, "the position ran on without media: {} to {later}", starved.position);

    let (picture, _) = clip(dir.path(), 1.0);
    let slate = TrackSpec { id: "slate".into(), url: picture, ..TrackSpec::default() };
    player.commands.send(Command::Stall(Some(slate))).await.unwrap();
    until(&player, "stalled", |s| s.stalled).await;
    assert_eq!(player.state.borrow().track.as_deref(), Some("c"), "the held track is the track");
    open.store(true, std::sync::atomic::Ordering::Relaxed);
    until(&player, "refilled", |s| s.buffer_bytes.is_some_and(|(have, rate)| have > 20_000 && rate > 0.0)).await;
    until(&player, "full or read to its end", |s| s.buffer_complete).await;
    let held = player.state.borrow().clone();
    assert!(held.stalled && (held.position - later).abs() < 0.2, "still held where it was: {held:?}");
    assert!(held.buffered_until.unwrap() > held.position + 3.0, "{held:?}");

    let before = sent.lock().unwrap().video.len();
    player.commands.send(Command::Stall(None)).await.unwrap();
    until(&player, "playing on", |s| !s.stalled && s.position > held.position + 0.5).await;
    cancel.cancel();
    player.join().await;
    let sent = sent.lock().unwrap();
    // Slate pictures may have gone out until the stall ended: the track's are of its own epoch.
    let epoch = sent.video[0].0.epoch;
    let back: Vec<_> = sent.video[before..].iter().filter(|(u, _)| u.epoch == epoch).collect();
    assert_eq!(back[0].0.access, straw_media::Access::Independent, "a viewer can decode from the first picture");
    let at = back[0].0.pts.unwrap().seconds();
    assert!((at - held.position).abs() < 1.1, "went on at {at}, held at {}", held.position);
}

#[tokio::test(flavor = "multi_thread", worker_threads = 2)]
async fn the_track_behind_a_stall_still_ends_once_when_replaced() {
    let dir = tempfile::tempdir().unwrap();
    let (video, _) = clip(dir.path(), 4.0);
    let (events_tx, mut events) = mpsc::unbounded_channel();
    let cancel = CancellationToken::new();
    let player = spawn(output(), Box::new(Collect(Arc::default())), events_tx, cancel.clone());
    let track = |id: &str| TrackSpec { id: id.into(), url: video.clone(), ..TrackSpec::default() };
    player.commands.send(Command::Play(track("held"))).await.unwrap();
    assert_eq!(next_event(&mut events).await, Event::Start("held".into()));
    player.commands.send(Command::Stall(Some(track("slate")))).await.unwrap();
    tokio::time::sleep(Duration::from_millis(300)).await;
    player.commands.send(Command::Play(track("next"))).await.unwrap();
    assert_eq!(next_event(&mut events).await, Event::End("held".into(), EndReason::Replaced));
    assert_eq!(next_event(&mut events).await, Event::Start("next".into()));
    cancel.cancel();
    player.join().await;
}

#[tokio::test(flavor = "multi_thread", worker_threads = 2)]
async fn a_stall_with_nothing_behind_it_can_be_cleared() {
    let dir = tempfile::tempdir().unwrap();
    let (video, _) = clip(dir.path(), 1.0);
    let (events_tx, _events) = mpsc::unbounded_channel();
    let cancel = CancellationToken::new();
    let player = spawn(output(), Box::new(Collect(Arc::default())), events_tx, cancel.clone());
    player
        .commands
        .send(Command::Stall(Some(TrackSpec { id: "slate".into(), url: video, ..TrackSpec::default() })))
        .await
        .unwrap();
    tokio::time::sleep(Duration::from_millis(300)).await;
    assert!(player.state.borrow().stalled);
    player.commands.send(Command::Stall(None)).await.unwrap();
    tokio::time::sleep(Duration::from_millis(200)).await;
    assert!(!player.state.borrow().stalled, "the picture went");
    cancel.cancel();
    player.join().await;
}
