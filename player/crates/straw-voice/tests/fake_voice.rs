//! End-to-end against the fake voice server in `support`: websocket and UDP on 127.0.0.1.
mod support;

use davey::{DaveSession, MediaType};
use serde_json::json;
use std::num::NonZeroU16;
use straw_rtp::{Mode, Transport};
use straw_voice::{Codec, Error, Event, VideoAttributes};
use support::*;
use tokio::{net::UdpSocket, time::timeout};
use tokio_tungstenite::tungstenite::{Message, protocol::CloseFrame};

const OPUS: [u8; 3] = [0xf8, 1, 2];
const IDR: [u8; 7] = [0, 0, 0, 1, 0x65, 1, 2];

/// The media server's side of RTCP, sealed with the negotiated key.
fn rtcp(body: Vec<u8>) -> Vec<u8> {
    Transport::new(Mode::Aes, &KEY, 500).seal_rtcp(body).unwrap()
}

async fn expect_keyframe(client: &mut Client) {
    assert!(matches!(next_event(&mut client.events).await, Event::KeyframeRequested));
}

/// Audio and video sealed with the key, opened by the fake; NACK, PLI and FIR answered.
async fn media(client: &mut Client, udp: &UdpSocket) {
    client.conn.send_audio(OPUS, 960).await.unwrap();
    let audio = receive(udp, AES).await;
    assert_eq!((audio.pt, audio.ssrc, audio.timestamp), (120, AUDIO, 960));
    // DAVE is negotiated but its group is not up: frames pass through untouched.
    assert_eq!(audio.payload, OPUS);

    client.conn.send_video(IDR, Codec::H264, 3000, true).await.unwrap();
    let video = receive(udp, AES).await;
    assert_eq!((video.pt, video.ssrc, video.timestamp, video.marker), (105, VIDEO, 3000, true));
    assert_eq!(video.payload, IDR[4..]);

    let seq = video.sequence.to_be_bytes();
    let nack = vec![0x81, 205, 0, 3, 0, 0, 0, 1, 0, 0, 0, VIDEO as u8, seq[0], seq[1], 0, 0];
    udp.send(&rtcp(nack)).await.unwrap();
    let rtx = receive(udp, AES).await;
    assert_eq!((rtx.pt, rtx.ssrc, rtx.timestamp), (106, RTX, 3000));
    assert_eq!(rtx.payload, [&seq[..], &IDR[4..]].concat());

    // A PLI for someone else's SSRC is not ours to answer.
    udp.send(&rtcp(vec![0x81, 206, 0, 2, 0, 0, 0, 1, 0, 0, 0, 99])).await.unwrap();
    udp.send(&rtcp(vec![0x81, 206, 0, 2, 0, 0, 0, 1, 0, 0, 0, VIDEO as u8])).await.unwrap();
    expect_keyframe(client).await;
    let fir = vec![0x84, 206, 0, 4, 0, 0, 0, 1, 0, 0, 0, 0, 0, 0, 0, VIDEO as u8, 1, 0, 0, 0];
    udp.send(&rtcp(fir)).await.unwrap();
    expect_keyframe(client).await;
}

/// Op 15: only a newly wanted stream asks for a key frame.
async fn sink_wants(client: &mut Client) {
    for (wants, event) in [(100, true), (100, false), (0, false), (100, true)] {
        write(&mut client.ws, json!({"op":15,"d":{"any":100,(VIDEO.to_string()):wants,"pixelCounts":{}}})).await;
        if event {
            expect_keyframe(client).await;
        }
    }
}

/// Transitions, a new epoch and an unusable welcome.
async fn dave_ops(client: &mut Client) {
    let ws = &mut client.ws;
    write(ws, json!({"op":21,"d":{"transition_id":7,"protocol_version":0}})).await;
    assert_eq!(read(ws).await, golden("23"));
    write(ws, json!({"op":22,"d":{"transition_id":7}})).await;
    write(ws, json!({"op":24,"d":{"epoch":1,"protocol_version":1}})).await;
    assert_eq!(read_binary(ws).await.0, 26);
    write_binary(ws, 7, 30, &[0, 7, 1]).await;
    assert_eq!(read(ws).await, golden("31"));
    assert_eq!(read_binary(ws).await.0, 26);
}

#[tokio::test]
async fn go_live_media_feedback_and_resume() {
    timeout(LIMIT, async {
        let (mut client, identify) = start(true, false).await;
        assert_eq!(identify, golden("identify"));
        let (udp, select) = ready(&mut client.ws, &[XCHACHA, AES]).await;
        assert_eq!(select, golden("select"));
        let desc = json!({"op":4,"d":{"mode":AES,"secret_key":KEY,"video_codec":"H264","dave_protocol_version":1}});
        write(&mut client.ws, desc).await;
        assert_eq!(read(&mut client.ws).await, golden("withdraw"));
        let (op, package) = read_binary(&mut client.ws).await;
        assert!(op == 26 && package.len() > 100, "an MLS key package follows");
        assert!(matches!(next_event(&mut client.events).await, Event::Stats(_)));
        assert!(matches!(next_event(&mut client.events).await, Event::Ready(Codec::H264)));
        // Nobody else is in the session: after the settle time there is nobody to wait for.
        assert!(matches!(next_event(&mut client.events).await, Event::MediaReady));

        client.conn.set_speaking(true).await.unwrap();
        assert_eq!(read(&mut client.ws).await, golden("speaking"));
        client.conn.set_speaking(false).await.unwrap();
        assert_eq!(read(&mut client.ws).await, golden("silent"));
        client.conn.update_video(Some(VideoAttributes::default())).await.unwrap();
        assert_eq!(read(&mut client.ws).await, golden("video"));

        media(&mut client, &udp).await;
        sink_wants(&mut client).await;
        dave_ops(&mut client).await;
        // The new epoch made the session again: held, then released once the settle time shows
        // nobody else is there to encrypt for.
        let mut seen = Vec::new();
        while seen.last() != Some(&"ready") {
            match next_event(&mut client.events).await {
                Event::MediaHeld => seen.push("held"),
                Event::MediaReady => seen.push("ready"),
                Event::Stats(_) => {}
                other => panic!("expected MediaHeld then MediaReady, got {other:?}"),
            }
        }
        assert_eq!(seen, ["held", "ready"]);

        drop(client.ws);
        assert!(matches!(next_event(&mut client.events).await, Event::Disconnected { will_resume: true, .. }));
        // Media keeps flowing over UDP while the websocket is down.
        client.conn.send_audio([3, 4], 1440).await.unwrap();
        assert_eq!(receive(&udp, AES).await.payload, [3, 4]);
        let mut resumed = accept(&client.tcp).await;
        assert_eq!(read(&mut resumed).await, golden("resume"));
        write(&mut resumed, json!({"op":9,"d":null})).await;
        assert!(matches!(next_event(&mut client.events).await, Event::Resumed));
        client.conn.send_audio([1, 2], 1920).await.unwrap();
        assert_eq!(receive(&udp, AES).await.payload, [1, 2]);
        client.conn.close().await;
        assert!(matches!(next_event(&mut client.events).await, Event::Closed));
    })
    .await
    .unwrap();
}

#[tokio::test]
async fn voice_camera_over_xchacha() {
    timeout(LIMIT, async {
        let (mut client, identify) = start(false, true).await;
        assert_eq!(identify, golden("voice"));
        let (udp, select) = ready(&mut client.ws, &[XCHACHA]).await;
        assert_eq!(select["d"]["data"]["mode"], XCHACHA);
        let desc = json!({"op":4,"d":{"mode":XCHACHA,"secret_key":KEY,"video_codec":"VP8","dave_protocol_version":0}});
        write(&mut client.ws, desc).await;
        assert_eq!(read(&mut client.ws).await, golden("withdraw"));
        // A camera is announced straight after negotiation, with the default limits.
        assert_eq!(read(&mut client.ws).await, golden("video"));
        assert!(matches!(next_event(&mut client.events).await, Event::Stats(_)));
        assert!(matches!(next_event(&mut client.events).await, Event::Ready(Codec::Vp8)));
        // Without DAVE, media may go out at once.
        assert!(matches!(next_event(&mut client.events).await, Event::MediaReady));

        client.conn.set_speaking(true).await.unwrap();
        assert_eq!(read(&mut client.ws).await, json!({"op":5,"d":{"speaking":1,"delay":0,"ssrc":AUDIO}}));

        client.conn.send_audio(OPUS, 960).await.unwrap();
        assert_eq!(receive(&udp, XCHACHA).await.payload, OPUS);
        let wrong = client.conn.send_video(IDR, Codec::H264, 3000, true).await;
        assert!(matches!(wrong, Err(Error::Media(straw_rtp::Error::Invalid))), "only the negotiated codec is sent");
        client.conn.send_video([0x10, 0, 0, 0x9d, 1, 0x2a], Codec::Vp8, 3000, true).await.unwrap();
        let video = receive(&udp, XCHACHA).await;
        assert_eq!((video.pt, video.ssrc), (107, VIDEO));
        client.conn.close().await;
        assert!(matches!(next_event(&mut client.events).await, Event::Closed));
    })
    .await
    .unwrap();
}

#[tokio::test]
async fn dave_group_encrypts_media_for_a_viewer() {
    timeout(LIMIT, async {
        let (mut client, _) = start(false, false).await;
        let (udp, _) = ready(&mut client.ws, &[AES]).await;
        let desc = json!({"op":4,"d":{"mode":AES,"secret_key":KEY,"video_codec":"H264","dave_protocol_version":1}});
        write(&mut client.ws, desc).await;
        assert_eq!(read(&mut client.ws).await, golden("withdraw"));
        assert_eq!(read_binary(&mut client.ws).await.0, 26);

        let gateway = ExternalSender::new(CHANNEL);
        let version = NonZeroU16::new(1).unwrap();
        let mut viewer = DaveSession::new(version, VIEWER, CHANNEL, None).unwrap();
        viewer.set_external_sender(&gateway.package()).unwrap();
        let ws = &mut client.ws;
        write(ws, json!({"op":11,"d":{"user_ids":[VIEWER.to_string()]}})).await;
        write_binary(ws, 1, 25, &gateway.package()).await;
        write_binary(ws, 2, 27, &gateway.propose_add(0, &viewer.create_key_package().unwrap())).await;

        let (op, commit_welcome) = read_binary(ws).await;
        assert_eq!(op, 28);
        let (commit, welcome) = split_commit_welcome(&commit_welcome);
        viewer.process_welcome(&welcome, None).unwrap();
        viewer.prepare_transition(1, 1).unwrap();
        write_binary(ws, 3, 29, &[&[0, 1][..], &commit].concat()).await;
        assert_eq!(read(ws).await, json!({"op":23,"d":{"transition_id":1}}));
        // The group is up, but its key is only switched to on op 22: media is still held.
        while let Ok(event) = client.events.try_recv() {
            assert!(!matches!(event, Event::MediaReady), "media released before the key was executed");
        }
        write(ws, json!({"op":22,"d":{"transition_id":1}})).await;
        // Replies come in order, so once this one is back the execute has been applied.
        write(ws, json!({"op":21,"d":{"transition_id":2,"protocol_version":1}})).await;
        assert_eq!(read(ws).await, json!({"op":23,"d":{"transition_id":2}}));
        loop {
            match next_event(&mut client.events).await {
                Event::MediaReady => break,
                Event::Stats(_) => {}
                other => panic!("expected MediaReady, got {other:?}"),
            }
        }

        let opus = [0x78, 1, 2, 3, 4, 5, 6, 7];
        client.conn.send_audio(opus, 960).await.unwrap();
        let sealed = receive(&udp, AES).await.payload;
        assert_ne!(sealed, opus, "audio is end-to-end encrypted");
        assert_eq!(viewer.decrypt(USER, MediaType::AUDIO, &sealed).unwrap(), opus);

        // A slice whose header parses (first_mb 0, slice_type 7, pps_id 0) keeps it in the clear.
        let idr = [0, 0, 0, 1, 0x65, 0x88, 0x80, 0x10, 0x20, 0x30, 0x40, 0x50, 0x60];
        client.conn.send_video(idr, Codec::H264, 3000, true).await.unwrap();
        let sealed = receive(&udp, AES).await.payload;
        assert_eq!(sealed[..3], idr[4..7], "the NAL and slice headers stay readable");
        assert_ne!(sealed[3..], idr[7..], "the slice data is end-to-end encrypted");
        let frame = [&idr[..4], &sealed].concat();
        assert_eq!(viewer.decrypt(USER, MediaType::VIDEO, &frame).unwrap(), idr);

        // Back to transport-only: frames pass through again.
        write(&mut client.ws, json!({"op":21,"d":{"transition_id":3,"protocol_version":0}})).await;
        assert_eq!(read(&mut client.ws).await, json!({"op":23,"d":{"transition_id":3}}));
        write(&mut client.ws, json!({"op":22,"d":{"transition_id":3}})).await;
        write(&mut client.ws, json!({"op":21,"d":{"transition_id":4,"protocol_version":0}})).await;
        assert_eq!(read(&mut client.ws).await, json!({"op":23,"d":{"transition_id":4}}));
        client.conn.send_audio(opus, 1920).await.unwrap();
        assert_eq!(receive(&udp, AES).await.payload, opus);

        // A new group (epoch 1) makes the session again: no key, so media is held until it is up.
        write(&mut client.ws, json!({"op":24,"d":{"epoch":1,"protocol_version":1}})).await;
        assert_eq!(read_binary(&mut client.ws).await.0, 26, "a fresh key package");
        loop {
            match next_event(&mut client.events).await {
                Event::MediaHeld => break,
                Event::Stats(_) => {}
                other => panic!("expected MediaHeld, got {other:?}"),
            }
        }
        // The viewer is still there to encrypt for: no release after the settle time.
        tokio::time::sleep(std::time::Duration::from_millis(1500)).await;
        while let Ok(event) = client.events.try_recv() {
            assert!(!matches!(event, Event::MediaReady), "released without a key: {event:?}");
        }
        client.conn.close().await;
    })
    .await
    .unwrap();
}

#[tokio::test]
async fn terminal_close_code_ends_the_session() {
    timeout(LIMIT, async {
        let (mut client, _) = start(false, false).await;
        client.ws.close(Some(CloseFrame { code: 4014.into(), reason: "".into() })).await.unwrap();
        let event = next_event(&mut client.events).await;
        assert!(matches!(event, Event::Disconnected { code: Some(4014), will_resume: false }));
        assert!(matches!(next_event(&mut client.events).await, Event::Closed));
        assert!(matches!(client.conn.send_audio(OPUS, 0).await, Err(Error::Unavailable)));
        client.conn.close().await;
    })
    .await
    .unwrap();
}

#[tokio::test]
async fn missed_heartbeat_ack_then_unconfirmed_resumes() {
    timeout(LIMIT, async {
        let (mut client, _) = start(false, false).await;
        write(&mut client.ws, json!({"op":8,"seq":8,"d":{"heartbeat_interval":20}})).await;
        assert_eq!(read(&mut client.ws).await["op"], 3);
        let close = next_close(&mut client.ws).await;
        assert_eq!(close, Some(4000));
        let event = next_event(&mut client.events).await;
        assert!(matches!(event, Event::Disconnected { code: Some(4000), will_resume: true }));
        for n in 1..=3 {
            let mut next = accept(&client.tcp).await;
            assert_eq!(read(&mut next).await["d"]["seq_ack"], 8);
            drop(next);
            let event = next_event(&mut client.events).await;
            assert!(matches!(event, Event::Disconnected { will_resume, .. } if will_resume == (n < 3)));
        }
        assert!(matches!(next_event(&mut client.events).await, Event::Closed));
        client.conn.close().await;
    })
    .await
    .unwrap();
}

#[tokio::test]
async fn close_during_handshake_closes_the_websocket() {
    timeout(LIMIT, async {
        let (mut client, _) = start(false, false).await;
        client.conn.close().await;
        assert_eq!(next_close(&mut client.ws).await, Some(1000));
        assert!(matches!(next_event(&mut client.events).await, Event::Closed));
        assert!(client.events.recv().await.is_none(), "closing joined everything");
    })
    .await
    .unwrap();
}

/// Read until the client's close frame; its code (None if it closed without one).
async fn next_close(ws: &mut Socket) -> Option<u16> {
    use futures_util::StreamExt;
    while let Some(Ok(msg)) = ws.next().await {
        if let Message::Close(frame) = msg {
            return frame.map(|f| u16::from(f.code));
        }
    }
    None
}

#[tokio::test]
async fn a_resume_that_is_never_confirmed_is_dropped_even_with_media_flowing() {
    timeout(LIMIT * 2, async {
        let (mut client, _) = start(false, false).await;
        let _ = ready(&mut client.ws, &[AES]).await;
        let desc = json!({"op":4,"d":{"mode":AES,"secret_key":KEY,"video_codec":"H264","dave_protocol_version":0}});
        write(&mut client.ws, desc).await;
        assert_eq!(read(&mut client.ws).await, golden("withdraw"));
        assert!(matches!(next_event(&mut client.events).await, Event::Stats(_)));
        assert!(matches!(next_event(&mut client.events).await, Event::Ready(Codec::H264)));
        assert!(matches!(next_event(&mut client.events).await, Event::MediaReady));
        drop(client.ws);
        assert!(matches!(next_event(&mut client.events).await, Event::Disconnected { will_resume: true, .. }));
        // The websocket reopens and stays open, but RESUMED never comes.
        let mut silent = accept(&client.tcp).await;
        assert_eq!(read(&mut silent).await["op"], 7, "a RESUME");
        let asked = std::time::Instant::now();
        let event = timeout(LIMIT + std::time::Duration::from_secs(3), client.events.recv()).await;
        assert!(
            matches!(event, Ok(Some(Event::Disconnected { will_resume: true, .. }))),
            "the unconfirmed resume is given up on and tried again: {event:?}"
        );
        assert!(asked.elapsed() >= std::time::Duration::from_secs(9), "not before its deadline");
        client.conn.close().await;
    })
    .await
    .unwrap();
}

#[tokio::test]
async fn close_through_a_shared_handle_waits_for_the_gateway() {
    timeout(LIMIT, async {
        let (client, _) = start(false, false).await;
        let mut events = client.events;
        let conn = std::sync::Arc::new(client.conn);
        let kept = std::sync::Arc::clone(&conn);
        conn.close().await;
        // Someone else still holds the handle, yet the gateway has already stopped.
        let mut closed = false;
        while let Ok(event) = events.try_recv() {
            closed |= matches!(event, Event::Closed);
        }
        assert!(closed, "close returned before the gateway stopped");
        assert!(matches!(kept.send_audio(OPUS, 0).await, Err(Error::Unavailable)));
        kept.close().await;
    })
    .await
    .unwrap();
}
