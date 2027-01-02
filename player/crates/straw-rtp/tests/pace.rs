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
