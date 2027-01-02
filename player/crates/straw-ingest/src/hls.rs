use crate::{
    Event, Failure as F, Filter, Result,
    http::{Body, Http, transport},
    playlist::{self, Piece, Resource, Snapshot},
};
use bytes::Bytes;
use std::{collections::HashMap, time::Duration};
use tokio::{
    sync::mpsc,
    time::{Instant, sleep_until},
};
use url::Url;

/// Playlist traversal policy. Follow requires a media playlist.
#[derive(Clone, Copy, PartialEq, Eq)]
pub enum Mode {
    /// Follow upstream sequence numbers and prefetch announcements.
    Follow,
    /// Ordinary live playback at the last two retained segments.
    Live,
    /// Play from the beginning or a requested retained time.
    Vod,
}
/// Validated HLS settings.
#[derive(Clone)]
pub struct Hls {
    pub(crate) mode: Mode,
    filter: Option<Filter>,
    edge: usize,
    wait: Duration,
    pub(crate) position: f64,
}
impl Hls {
    /// Default two-piece edge and sixty-second hold.
    #[must_use]
    pub fn new(mode: Mode, filter: Option<Filter>) -> Self {
        Self { mode, filter, edge: 2, wait: Duration::from_secs(60), position: 0. }
    }
    /// Override the followed edge and maximum all-filtered wait.
    pub fn latency(mut self, delay: usize, wait_seconds: u64) -> Result<Self> {
        if !(1..=4).contains(&delay) || wait_seconds > 300 {
            return Err(F::Settings);
        }
        self.edge = delay;
        self.wait = Duration::from_secs(wait_seconds);
        Ok(self)
    }
    /// Start at the segment containing this retained time in VOD.
    #[must_use]
    pub fn at(mut self, seconds: f64) -> Self {
        if self.mode == Mode::Vod {
            self.position = seconds.max(0.);
        }
        self
    }
}

/// Parse an ordinary master and resolve variant, rendition and session key addresses.
pub fn master(text: &str, base: &Url) -> Result<m3u8_rs::MasterPlaylist> {
    let mut list = m3u8_rs::parse_master_playlist_res(text.trim_start().as_bytes()).map_err(|_| F::Playlist)?;
    let resolve = |s: &mut String| -> Result<()> {
        *s = base.join(s).map_err(|_| F::Playlist)?.into();
        Ok(())
    };
    for v in &mut list.variants {
        resolve(&mut v.uri)?;
    }
    for a in &mut list.alternatives {
        if let Some(uri) = &mut a.uri {
            resolve(uri)?;
        }
    }
    for k in &mut list.session_key {
        if let Some(uri) = &mut k.0.uri {
            resolve(uri)?;
        }
    }
    Ok(list)
}

async fn load(http: &Http, url: &mut Url, hls: &Hls) -> Result<Snapshot> {
    for _ in 0..8 {
        let response = http.get(url.clone(), None, None).await?;
        let base = response.url().clone();
        let bytes = response.bytes().await.map_err(|e| transport(&e))?;
        let text = std::str::from_utf8(&bytes).map_err(|_| F::Playlist)?;
        if hls.mode != Mode::Follow && text.lines().any(|l| l.trim().starts_with("#EXT-X-STREAM-INF:")) {
            *url = master(text, &base)?
                .variants
                .into_iter()
                .filter(|v| !v.is_i_frame)
                .max_by_key(|v| v.bandwidth)
                .ok_or(F::Playlist)?
                .uri
                .parse()
                .map_err(|_| F::Playlist)?;
        } else {
            return playlist::parse(text, &base, hls.filter.as_ref());
        }
    }
    Err(F::Playlist)
}

#[derive(Default)]
struct Cursor {
    newest: Option<u64>,
    seen: HashMap<Resource, u64>,
    trailing_cut: Option<u64>,
}
impl Cursor {
    fn fresh(&mut self, s: &Snapshot, hls: &Hls, release: bool) -> Result<(Vec<Piece>, f64)> {
        let follow = hls.mode == Mode::Follow;
        let mut pieces = s.select(follow, release)?;
        if let Some(n) = self.trailing_cut
            && let Some(p) = pieces.iter_mut().find(|p| p.number >= n)
        {
            p.boundary |= p.number > n;
            self.trailing_cut = None;
        }
        if !release && let Some(p) = s.pieces.last().filter(|p| p.cut) {
            self.trailing_cut = Some(p.number);
        }
        if !follow {
            for p in &mut pieces {
                let next = self.seen.len() as u64;
                p.number = *self.seen.entry(p.media.clone()).or_insert(next);
            }
        }
        let mut start = 0.;
        if let Some(n) = self.newest {
            pieces.retain(|p| p.number > n);
        } else if hls.mode == Mode::Vod {
            let duration = pieces.iter().map(|p| p.seconds).sum::<f64>();
            let target = hls.position.min((duration - 1.).max(0.));
            if target > 0. {
                let skip = pieces
                    .iter()
                    .take_while(|p| {
                        if start + p.seconds > target {
                            return false;
                        }
                        start += p.seconds;
                        true
                    })
                    .count();
                pieces.drain(..skip);
            }
        } else {
            let edge = if follow { hls.edge } else { 2 };
            pieces.drain(..pieces.len().saturating_sub(edge));
        }
        if let Some(n) = pieces.iter().map(|p| p.number).max() {
            self.newest = Some(n);
        }
        Ok((pieces, start))
    }
}

enum Job {
    Piece(Box<Piece>, f64),
    Hold(bool),
}
async fn schedule(http: &Http, mut url: Url, hls: &Hls, tx: mpsc::Sender<Job>) -> Result<()> {
    let mut cursor = Cursor::default();
    let mut news = Instant::now();
    let mut held = None;
    let mut previous = None;
    let mut waiting = false;
    loop {
        let began = Instant::now();
        let s = match load(http, &mut url, hls).await {
            Ok(s) => s,
            Err(e) if hls.mode != Mode::Follow && waiting => previous.take().ok_or(e)?,
            Err(e) => return Err(e),
        };
        if s.held() {
            held.get_or_insert(began);
        } else {
            held = None;
        }
        let release = held.is_some_and(|t| began.duration_since(t) >= hls.wait);
        let hold = held.is_some() && !release;
        if hold != waiting {
            tx.send(Job::Hold(hold)).await.map_err(|_| F::Cancelled)?;
            waiting = hold;
        }
        let (pieces, start) = cursor.fresh(&s, hls, release)?;
        let fresh = !pieces.is_empty();
        for (i, p) in pieces.into_iter().enumerate() {
            tx.send(Job::Piece(Box::new(p), if i == 0 { start } else { 0. })).await.map_err(|_| F::Cancelled)?;
        }
        if s.ended && !hold {
            return Ok(());
        }
        if fresh || held.is_some() {
            news = began;
        } else if began.duration_since(news) >= Duration::from_secs(20) {
            return Err(F::Stall);
        }
        let delay = if hold && hls.mode != Mode::Follow { 2. } else { s.interval(fresh) };
        previous = hold.then_some(s);
        sleep_until(began + Duration::from_secs_f64(delay)).await;
    }
}

async fn request(http: &Http, r: &Resource) -> Result<Body> {
    let range = r.span.map(|(a, b)| format!("bytes={a}-{}", b - 1));
    let response = http.get(r.url.clone(), range, None).await?;
    let body = Body::validate(response, r.span.map_or(0, |s| s.0), r.span.map(|s| s.1))?;
    if r.span.is_none() && body.end != body.total {
        return Err(F::Range);
    }
    Ok(body)
}

#[derive(Default)]
struct Delivery {
    init: Option<Resource>,
    sent: bool,
    boundary: bool,
    start: f64,
}
impl Delivery {
    async fn send(&mut self, http: &Http, p: &Piece, out: &mpsc::Sender<Event>) -> Result<()> {
        if p.encrypted {
            return Err(F::Encrypted);
        }
        self.boundary |= p.boundary || self.init != p.init;
        let init = if self.boundary
            && let Some(r) = &p.init
        {
            let body = request(http, r).await?;
            let bytes = body.response.bytes().await.map_err(|e| transport(&e))?;
            if bytes.is_empty() || r.span.is_some_and(|(a, b)| b - a != bytes.len() as u64) {
                return Err(F::Transport);
            }
            Some(bytes)
        } else {
            None
        };
        let mut body = request(http, &p.media).await?;
        let mut count = p.media.span.map_or(0, |s| s.0);
        let mut begun = false;
        let mut init = init;
        loop {
            let chunk = match body.response.chunk().await {
                Ok(Some(b)) if b.is_empty() => continue,
                Ok(Some(b)) => b,
                Ok(None) if begun && body.end.is_none_or(|n| n == count) => return Ok(()),
                other => {
                    self.boundary |= begun;
                    return Err(other.err().map_or(F::Transport, |e| transport(&e)));
                }
            };
            count += chunk.len() as u64;
            if body.end.is_some_and(|end| count > end) {
                self.boundary = true;
                return Err(F::Range);
            }
            if !begun {
                if self.sent && self.boundary {
                    out.send(Event::Epoch).await.map_err(|_| F::Cancelled)?;
                }
                out.send(Event::Mark(self.start, p.seconds, p.capture)).await.map_err(|_| F::Cancelled)?;
                if let Some(bytes) = init.take() {
                    chunks(out, bytes).await?;
                }
                self.init.clone_from(&p.init);
                self.sent = true;
                self.boundary = false;
                begun = true;
                self.start += p.seconds;
            }
            chunks(out, chunk).await?;
        }
    }
}
pub(crate) async fn chunks(tx: &mpsc::Sender<Event>, mut bytes: Bytes) -> Result<()> {
    while !bytes.is_empty() {
        tx.send(Event::Data(bytes.split_to(bytes.len().min(65536)))).await.map_err(|_| F::Cancelled)?;
    }
    Ok(())
}

pub(crate) async fn run(http: &Http, url: Url, hls: &Hls, out: &mpsc::Sender<Event>) -> Result<()> {
    let (tx, mut rx) = mpsc::channel(8);
    let deliver = async {
        let mut state = Delivery::default();
        let mut failure = F::Empty;
        while let Some(job) = rx.recv().await {
            match job {
                Job::Hold(flag) => out.send(Event::Hold(flag)).await.map_err(|_| F::Cancelled)?,
                Job::Piece(p, start) => {
                    if !state.sent {
                        state.start = start;
                    }
                    if let Err(e) = state.send(http, &p, out).await {
                        if hls.mode != Mode::Follow || matches!(e, F::Encrypted | F::Cancelled) {
                            return Err(e);
                        }
                        failure = e;
                    }
                }
            }
        }
        Ok(if state.sent { Ok(()) } else { Err(failure) })
    };
    let look = async { Ok(schedule(http, url, hls, tx).await) };
    let (result, sent) = tokio::try_join!(look, deliver)?;
    result.and(sent)
}

#[cfg(test)]
mod tests {
    use super::*;
    use serde_json::{Value, json};
    fn base() -> Url {
        Url::parse("https://fixture.invalid/").unwrap()
    }

    #[test]
    fn python_h1_to_h5_h8_f1_f4_f8() {
        let vectors: Value = serde_json::from_str(include_str!("../tests/golden/cases.json")).unwrap();
        for case in vectors["cases"].as_array().unwrap() {
            let mut c = Cursor::default();
            let h = Hls::new(Mode::Follow, Some(Filter::twitch(case["cut"].as_bool().unwrap())))
                .latency(case["edge"].as_u64().unwrap() as usize, 60)
                .unwrap();
            for row in case["rows"].as_array().unwrap() {
                let s = playlist::parse(row["text"].as_str().unwrap(), &base(), h.filter.as_ref()).unwrap();
                let (pieces, _) = c.fresh(&s, &h, false).unwrap();
                let values: Vec<_> = pieces
                    .iter()
                    .map(|p| json!([p.number, p.media.url.path().trim_start_matches('/'), p.capture, p.seconds]))
                    .collect();
                assert_eq!(row["fresh"], json!(values));
                assert_eq!(row["held"], s.held());
                assert_eq!(row["newest"], json!(c.newest));
                assert_eq!(row["reload"], s.interval(!pieces.is_empty()));
            }
        }
    }
    #[test]
    fn bounds_and_schema() {
        let h = Hls::new(Mode::Follow, None);
        for (edge, wait) in [(0, 0), (5, 60), (2, 301)] {
            assert!(h.clone().latency(edge, wait).is_err());
        }
        let good = json!({"cut":true,"title_contains":[],"date_ranges":[],"prefetch_prefix":null});
        assert!(serde_json::from_value::<Filter>(good.clone()).is_ok());
        for (key, value) in [
            ("extra", json!(true)),
            ("title_contains", json!([""])),
            ("prefetch_prefix", json!("")),
            ("date_ranges", json!([{"id_prefix":"abc","class_equals":""}])),
        ] {
            let mut bad = good.clone();
            bad[key] = value;
            assert!(serde_json::from_value::<Filter>(bad).is_err());
        }
        let mut bad = good;
        bad.as_object_mut().unwrap().remove("prefetch_prefix");
        assert!(serde_json::from_value::<Filter>(bad).is_err());
    }
    #[test]
    fn f2_f3_multiple_ranges_titles_and_dates() {
        let text = r#"#EXTM3U
#EXTINF:2,amazon
a
#EXT-X-PROGRAM-DATE-TIME:2020-01-01T00:00:00
#EXTINF:2,
b
#EXTINF:2,
c
#EXT-X-DATERANGE:ID="stitched-ad-a",START-DATE="2020-01-01T00:00:00Z",DURATION=2
#EXT-X-DATERANGE:ID="b",CLASS="twitch-stitched-ad",START-DATE="2020-01-01T00:00:04Z",DURATION=2
#EXT-X-DATERANGE:ID="stitched-ad-c",START-DATE="2020-01-01T00:00:00Z",PLANNED-DURATION=50
#EXT-X-DATERANGE:ID="stitched-ad-d",START-DATE="bad",DURATION=50
#EXTINF:2,
d
#EXTINF:2,
e
#EXTINF:2,hello Amazon there
f"#;
        assert_eq!(Filter::twitch(true).unwanted(text, &base()).unwrap(), [1, 3, 5]);
    }
    #[test]
    fn resources_and_encoded_paths() {
        let list=master("#EXTM3U\n#EXT-X-MEDIA:TYPE=AUDIO,GROUP-ID=\"a\",NAME=\"sound\",URI=\"a.m3u8\"\n#EXT-X-STREAM-INF:BANDWIDTH=5,AUDIO=\"a\"\nv%2F.m3u8\n",&base()).unwrap();
        assert!(list.variants[0].uri.ends_with("/v%2F.m3u8"));
        assert_eq!(list.alternatives[0].uri.as_deref(), Some("https://fixture.invalid/a.m3u8"));
        assert_eq!(
            crate::keys("#EXTM3U\n#EXT-X-KEY:METHOD=AES-128,URI=\"key\"\nA", &base()).unwrap()[0]
                .as_ref()
                .unwrap()
                .path(),
            "/key"
        );
    }
}
