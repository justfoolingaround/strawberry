//! Deterministic scheduler tests using monotonic seconds.
use straw_rtp::{
    Media::{Audio, Control, Video},
    Pacer, Realtime,
};

fn dues(p: &mut Pacer<usize>, start: f64, n: usize) -> Vec<f64> {
    for i in 0..n {
        assert!(p.submit(start, Video, i).is_none());
    }
    let mut now = start;
    (0..n)
        .map(|i| {
            now += p.delay(now).unwrap();
            assert_eq!(p.pop(now), Some(i));
            now
        })
        .collect()
}

#[test]
fn steady_order_and_close() {
    let mut p = Pacer::new(0.01, 0.033, 0.0);
    let times = dues(&mut p, 100.0, 200);
    assert!((times[199] - 101.99).abs() < 1e-9);
    p.submit(102.0, Video, 1);
    p.clear();
    assert!(p.pop(103.0).is_none());
}

#[test]
fn quiet_credit_and_sustained_rate() {
    for (quiet, fast) in [(0.03, 4), (1.0, 19)] {
        let mut p = Pacer::new(0.01, 0.033, 0.15);
        let times = dues(&mut p, 100.0, 500);
        assert!(times[499] - times[0] >= 4.99 - 0.15);
        assert!((times[11] - times[0] - 0.0275).abs() < 1e-9);
        assert!((times[499] - times[399] - 1.0).abs() < 1e-9);
        let refill = dues(&mut p, times[499] + 0.01 + quiet, 40);
        for (i, w) in refill.windows(2).enumerate() {
            let gap = if i < fast { 0.0025 } else { 0.01 };
            assert!((w[1] - w[0] - gap).abs() < 1e-9);
        }
    }
}

#[test]
fn initial_order_and_rekey() {
    let mut p = Pacer::default();
    for start in [100.0, 101.0] {
        p.arm_order();
        for (i, m) in [Video, Video, Audio, Video].into_iter().enumerate() {
            assert!(p.submit(start, m, i).is_none());
        }
        assert_eq!(p.submit(start, Control, 10), Some(10));
        for i in 0..4 {
            assert_eq!(p.pop(start + 0.5), Some(i));
        }
        p.submit(start + 0.6, Video, 4);
        assert_eq!(p.submit(start + 0.6, Audio, 5), Some(5));
        assert_eq!(p.pop(start + 0.6), Some(4));
    }
    assert_eq!(Pacer::default().submit(0.0, Audio, 6), Some(6));
}

#[test]
fn sound_never_overtakes_a_first_picture_whose_start_has_already_left() {
    let mut p = Pacer::default();
    p.arm_order();
    assert!(p.submit(100.0, Video, 0).is_none());
    assert_eq!(p.pop(100.0), Some(0), "the queue is empty, the picture is not complete");
    assert!(p.submit(100.001, Video, 1).is_none());
    assert!(p.submit(100.001, Audio, 2).is_none(), "the sound waits for the rest of the picture");
    assert_eq!(p.pop(100.5), Some(1));
    assert_eq!(p.pop(100.5), Some(2));
    p.submit(100.6, Video, 3);
    assert_eq!(p.submit(100.6, Audio, 4), Some(4), "from then on sound goes at once");
}

#[test]
fn a_hardware_encoder_s_big_key_frames_do_not_hold_up_what_follows() {
    // A busy stretch as the Pi's encoder codes it at a 4 Mb/s target: a 160 kB key frame a
    // second, 16 kB pictures between, 5 Mb/s in all.
    let mut p = Pacer::default();
    p.set_interval(straw_rtp::interval_for(4_000_000));
    let (mut now, mut late) = (100.0_f64, Vec::new());
    for index in 0..600_u32 {
        let due = 100.0 + f64::from(index) / 30.0;
        now = now.max(due);
        let packets = if index % 30 == 0 { 160_000 / 1100 } else { 16_000 / 1100 };
        for _ in 0..packets {
            assert!(p.submit(due, Video, ()).is_none());
        }
        while let Some(delay) = p.delay(now) {
            now += delay;
            p.pop(now).unwrap();
        }
        late.push(now - due);
    }
    late.sort_by(f64::total_cmp);
    assert!(late[570] < 0.1, "p95 {:.0} ms late", late[570] * 1000.0);
    assert!(late[599] < 0.15, "at worst {:.0} ms late", late[599] * 1000.0);
}

#[test]
fn a_burst_stays_within_what_a_home_connection_takes() {
    let mut p = Pacer::default();
    p.set_interval(straw_rtp::interval_for(4_000_000));
    let times = dues(&mut p, 100.0, 60);
    // A packet may leave up to half a millisecond early (the shortest sleep).
    let bits = 59.0 * 1200.0 * 8.0 / (times[59] - times[0] + 0.0005);
    assert!(bits <= 24.1e6, "a burst of {:.0} Mb/s", bits / 1e6);
}

#[test]
fn strict_resync_threshold() {
    let mut p = Pacer::new(0.25, 0.5, 0.15);
    for (now, dropped) in [(100.0, 1), (100.75, 1), (200.0, 2), (300.0, 3)] {
        p.submit(now, Video, ());
        assert_eq!(p.dropped, dropped);
    }
}

#[test]
fn repay_slow_frame_and_recover_from_stall() {
    let mut p = Realtime::new(30.0, 1.0);
    let mut now = 100.0;
    for i in 0..90 {
        now += p.tick(now, Some(f64::from(i) / 30.0));
        now += if i == 30 { 0.075 } else { 0.005 };
    }
    assert!(now < 102.99);
    now += 0.5;
    let start = now;
    now += p.tick(now, Some(3.0));
    let mut ticks: Vec<_> =
        [30, 50].into_iter().flat_map(|rate| (1..=rate).map(move |i| 3.0 + f64::from(i) / f64::from(rate))).collect();
    ticks.sort_by(f64::total_cmp);
    for pts in ticks {
        now += p.tick(now, Some(pts)) + 0.002;
    }
    assert!((0.99..1.3).contains(&(now - start)));
}

#[test]
fn untimed_resync_resets_frame_count() {
    let mut p = Realtime::new(10.0, 2.0);
    for i in 0..10 {
        assert!((p.tick(f64::from(i) * 0.05, None) - 0.05).abs() < 1e-9);
    }
    assert!(p.tick(10.0, None).abs() < 1e-9);
    assert!((p.tick(10.0, None) - 0.05).abs() < 1e-9);
}

#[tokio::test]
async fn channel_order_and_shutdown() {
    use straw_rtp::Command;
    let (tx, rx) = tokio::sync::mpsc::channel(256);
    let (sent, mut output) = tokio::sync::mpsc::unbounded_channel();
    let task = tokio::spawn(Pacer::new(0.0, 0.033, 0.0).run(rx, move |p| sent.send(p).unwrap()));
    let tx = std::thread::spawn(move || {
        for i in 0..200 {
            tx.blocking_send(Command::Send(Video, i)).unwrap();
        }
        tx
    })
    .join()
    .unwrap();
    for i in 0..200 {
        assert_eq!(output.recv().await, Some(i));
    }
    drop(tx);
    task.await.unwrap();
    assert!(output.recv().await.is_none());
}

/// Sustained video through the whole sender (packetizer, extension, RTX room, sealing) into the
/// pacer paced for the plan's peak, with a key frame a second: the backlog never grows.
#[test]
fn sustained_4_and_10_mbps_keep_the_backlog_bounded() {
    use straw_rtp::{Codec, Frame, Mode, Passthrough, Sender, Transport, interval_for};
    for bitrate in [4_000_000_u64, 10_000_000] {
        let mut sender = Sender::new(Codec::H264, 105, 11);
        sender.configure_rtx(106, 12, 1024).unwrap();
        let mut key = Transport::new(Mode::Aes, &[7; 32], 1);
        let mut pacer = Pacer::<usize>::default();
        pacer.set_interval(interval_for(bitrate));
        let average = usize::try_from(bitrate / 8 / 30).unwrap();
        let mut now = 100.0;
        let mut worst_before_key = 0;
        for index in 0..300_u32 {
            // A key frame a second carries four times the average; the rest share what is left.
            let size = if index % 30 == 0 { average * 4 } else { average * (30 - 4) / 29 };
            let mut data = vec![0, 0, 0, 1, if index % 30 == 0 { 0x65 } else { 0x41 }];
            data.resize(size, 0x5a);
            if index % 30 == 0 && index >= 60 {
                worst_before_key = worst_before_key.max(pacer.len());
            }
            let frame = Frame { data: &data, timestamp: Some(index * 3000), independent: index % 30 == 0 };
            let batch = sender.send(frame, &mut Passthrough, &mut key, 0, None).unwrap();
            for _ in batch.media {
                assert!(pacer.submit(now, Video, 0).is_none());
            }
            let next = now + 1.0 / 30.0;
            while let Some(delay) = pacer.delay(now) {
                if now + delay > next {
                    break;
                }
                now += delay;
                pacer.pop(now).unwrap();
            }
            now = next;
        }
        assert_eq!(worst_before_key, 0, "{bitrate} b/s: the backlog outlived a second");
    }
}

#[test]
fn a_flush_drops_what_is_queued_and_starts_the_schedule_afresh() {
    let mut pacer = Pacer::<u32>::new(0.01, 0.033, 0.0);
    for n in 0..5 {
        assert!(pacer.submit(0.0, Video, n).is_none());
    }
    assert_eq!(pacer.len(), 5);
    pacer.flush(|_, n| *n == 0);
    assert_eq!(pacer.pop(0.0), Some(0), "what was to be kept still goes");
    assert!(pacer.is_empty());
    // The schedule no longer runs 50 ms ahead: the next packet is due now, not after the dropped ones.
    assert!(pacer.submit(0.001, Video, 9).is_none());
    assert_eq!(pacer.pop(0.001), Some(9));
}
