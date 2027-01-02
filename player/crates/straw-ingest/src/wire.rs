//! Loopback conformance fixtures.
use crate::*;
use axum::{
    Router,
    body::Body,
    http::{HeaderMap, Uri},
    response::{IntoResponse, Response},
    routing::get,
};
use std::{
    io::SeekFrom,
    net::Ipv4Addr,
    sync::{Arc, Mutex},
    time::Duration,
};
use tokio::{
    net::TcpListener,
    time::{advance, sleep},
};
use tokio_util::sync::CancellationToken;
use url::Url;

type Log = Arc<Mutex<Vec<(String, HeaderMap)>>>;
struct Site {
    url: Url,
    log: Log,
}
impl Site {
    async fn new(reply: impl Fn(&str, usize, &HeaderMap) -> Response + Send + Sync + 'static) -> Self {
        let log: Log = Arc::default();
        let record = log.clone();
        let reply = Arc::new(reply);
        let app = Router::new().fallback(get(move |uri: Uri, headers: HeaderMap| {
            let record = record.clone();
            let reply = reply.clone();
            async move {
                let path = uri.path();
                let index = {
                    let mut seen = record.lock().unwrap();
                    let n = seen.iter().filter(|(p, _)| p == path).count();
                    seen.push((path.into(), headers.clone()));
                    n
                };
                if path == "/silent" {
                    std::future::pending::<()>().await;
                }
                if path == "/slow" {
                    sleep(Duration::from_millis(400)).await;
                }
                reply(path, index, &headers)
            }
        }));
        let url = match TcpListener::bind((Ipv4Addr::LOCALHOST, 0)).await {
            Ok(listener) => {
                let url = format!("http://{}/", listener.local_addr().unwrap()).parse().unwrap();
                tokio::spawn(async move {
                    axum::serve(listener, app).await.unwrap();
                });
                url
            }
            Err(e) if e.kind() == std::io::ErrorKind::PermissionDenied => {
                LOCAL.with(|slot| slot.replace(Some(app)));
                "http://fixture.invalid/".parse().unwrap()
            }
            Err(e) => panic!("{e}"),
        };
        Self { url, log }
    }
    fn http(&self, path: &str) -> Input {
        Input::Http(self.url.join(path).unwrap())
    }
    fn reader(&self, h: Hls) -> ByteSource {
        source(Input::Hls(self.url.clone(), h))
    }
    fn paths(&self) -> Vec<String> {
        self.log.lock().unwrap().iter().map(|(p, _)| p.clone()).collect()
    }
}
fn source(input: Input) -> ByteSource {
    ByteSource::new(input, &Requests::default(), &CancellationToken::new()).unwrap()
}
fn follow() -> Hls {
    Hls::new(Mode::Follow, Some(Filter::twitch(true)))
}
fn vod() -> Hls {
    Hls::new(Mode::Vod, Some(Filter::twitch(true)))
}
fn status(code: u16) -> Response {
    Response::builder().status(code).body(Body::empty()).unwrap()
}
fn partial(range: &str, data: impl Into<Body>) -> Response {
    Response::builder().status(206).header("Content-Range", range).body(data.into()).unwrap()
}
fn name(path: &str) -> Response {
    path.trim_start_matches('/').to_owned().into_response()
}
fn list(tags: &str) -> Response {
    format!("#EXTM3U\n{tags}\n#EXT-X-ENDLIST\n").into_response()
}
async fn drain(s: &mut ByteSource) -> (Vec<u8>, Read) {
    let mut bytes = Vec::new();
    let mut buf = vec![0; 70000];
    loop {
        match s.read(&mut buf).await {
            Read::Data(n) => {
                assert!(n > 0 && n <= 65536);
                bytes.extend_from_slice(&buf[..n]);
            }
            Read::Epoch => bytes.push(b'|'),
            r => return (bytes, r),
        }
    }
}
async fn expect(s: &mut ByteSource, expected: &[u8]) {
    let (data, end) = drain(s).await;
    assert_eq!(end, Read::Eof);
    assert_eq!(data, expected);
}
async fn spin() {
    for _ in 0..150 {
        tokio::task::yield_now().await;
    }
}
async fn tick(sec: u64) {
    advance(Duration::from_secs(sec)).await;
    spin().await;
}

#[tokio::test]
async fn h7_master_and_vod() {
    let site = Site::new(|p, _, _| match p {
        "/" => "#EXTM3U\n#EXT-X-STREAM-INF:BANDWIDTH=1\nlow\n#EXT-X-STREAM-INF:BANDWIDTH=5\nhigh\n".into_response(),
        "/high" => list("A\nB\nC\nD"),
        _ => name(p),
    })
    .await;
    assert_eq!(site.reader(follow()).open().await, Err(Failure::Playlist));
    expect(&mut site.reader(vod()), b"ABCD").await;
    expect(&mut site.reader(Hls::new(Mode::Live, None)), b"CD").await;
}
#[tokio::test]
async fn e1_e4_maps_and_splices() {
    let site=Site::new(|p,_,_|if p=="/"{list("#EXT-X-MAP:URI=\"I\"\nA\n#EXT-X-MAP:URI=\"I\"\nB\nC\n#EXT-X-MAP:URI=\"J\"\nD\nE\n#EXT-X-DISCONTINUITY\nF\n#EXTINF:2,Amazon\nX\n#EXTINF:2,Amazon\nY\nG")}else{name(p)}).await;
    expect(&mut site.reader(vod()), b"IABC|JDE|JF|JG").await;
}
#[tokio::test]
async fn e2_announced_map_ranges_and_media_ranges() {
    let site=Site::new(|p,_,h|match p{
        "/"=>list("#EXT-X-MAP:URI=\"I\",BYTERANGE=\"8@4\"\n#EXT-X-BYTERANGE:1@2\nA\n#EXT-X-MAP:URI=\"I\",BYTERANGE=\"8\"\nB\n#EXT-X-TWITCH-PREFETCH:P"),
        "/I" if h["range"]=="bytes=4-11"=>partial("bytes 4-11/12","12345678"),
        "/I" if h["range"]=="bytes=0-7"=>partial("bytes 0-7/12","abcdefgh"),
        "/A" if h["range"]=="bytes=2-2"=>partial("bytes 2-2/4","A"),
        _=>name(p)
    }).await;
    expect(&mut site.reader(follow().latency(4, 60).unwrap()), b"12345678A|abcdefghBP").await;
}
#[tokio::test]
async fn e3_fragmented_mp4() {
    let media: Vec<Vec<u8>> = include_str!("../tests/golden/media.hex")
        .lines()
        .map(|s| (0..s.len()).step_by(2).map(|i| u8::from_str_radix(&s[i..i + 2], 16).unwrap()).collect())
        .collect();
    let expected = media.concat();
    let site = Site::new(move |p, _, _| {
        if p == "/" {
            list("#EXT-X-MAP:URI=\"0\"\n1\n2\n3\n4")
        } else {
            media[p[1..].parse::<usize>().unwrap()].clone().into_response()
        }
    })
    .await;
    expect(&mut site.reader(follow().latency(4, 60).unwrap()), &expected).await;
}
#[tokio::test]
async fn e5_skip_failed_init_and_media() {
    let site = Site::new(|p, n, _| match p {
        "/" => list("#EXT-X-MAP:URI=\"I\"\n#EXTINF:2,\nA\n#EXTINF:2,\nB\n#EXTINF:2,\nC\n#EXTINF:2,\nD"),
        "/I" if n == 0 => status(404),
        "/C" => status(503),
        _ => name(p),
    })
    .await;
    let mut s = site.reader(follow().latency(4, 60).unwrap());
    expect(&mut s, b"IBD").await;
    assert_eq!(s.sent().to_bits(), 4f64.to_bits());
    assert_eq!(site.paths(), ["/", "/I", "/I", "/B", "/C", "/D"]);
}
#[tokio::test]
async fn b6_f7_retained_time_and_preroll() {
    let site=Site::new(|p,_,_|if p=="/"{list("#EXT-X-MAP:URI=\"I\"\n#EXT-X-PROGRAM-DATE-TIME:1970-01-01T00:01:40\n#EXTINF:2,\nA\n#EXTINF:8,Amazon\nX\n#EXTINF:2,\nB\n#EXTINF:2,\nC")}else{name(p)}).await;
    let mut s = site.reader(vod());
    expect(&mut s, b"IA|IBC").await;
    let v: serde_json::Value = serde_json::from_str(include_str!("../tests/golden/cases.json")).unwrap();
    assert_eq!(serde_json::json!([s.captured_at(2.), s.captured_at(3.5)]), v["times"]);
    let mut seek = site.reader(vod().at(4.5));
    expect(&mut seek, b"IC").await;
    assert_eq!(seek.start(), Some(4.));
}
#[tokio::test(start_paused = true)]
async fn e6_e7_b2_stall_or_reload_failure_after_data() {
    for frozen in [true, false] {
        let site = Site::new(move |p, n, _| match p {
            "/" if n > 0 && !frozen => status(503),
            "/" => "#EXTM3U\n#EXT-X-TARGETDURATION:40\nA\nB".into_response(),
            _ => name(p),
        })
        .await;
        let mut s = site.reader(follow());
        assert_eq!(s.try_read(&mut [0]), Read::Pending);
        spin().await;
        tick(20).await;
        let end = Read::Failed(if frozen { Failure::Stall } else { Failure::Status(503) });
        assert_eq!(drain(&mut s).await, (b"AB".to_vec(), end));
        assert_eq!(s.read(&mut [0]).await, end);
    }
}
#[tokio::test(start_paused = true)]
async fn f5_all_cut_hold_and_return() {
    for (wait, resume) in [(60, true), (60, false), (0, false), (120, false)] {
        let site = Site::new(move |p, n, _| match p {
            "/" if resume && n >= 2 => list("A"),
            "/" => list("#EXT-X-TARGETDURATION:40\n#EXTINF:2,Amazon\nX\n#EXT-X-TWITCH-PREFETCH:P"),
            _ => name(p),
        })
        .await;
        let mut s = site.reader(follow().latency(2, wait).unwrap());
        assert_eq!(s.try_read(&mut [0]), Read::Pending);
        spin().await;
        for _ in 0..if resume { 2 } else { wait / 20 } {
            assert_eq!(s.try_read(&mut [0]), Read::Pending);
            tick(20).await;
        }
        expect(&mut s, if resume { b"A" } else { b"X" }).await;
    }
}
#[tokio::test(start_paused = true)]
async fn f6_keep_last_poll() {
    let site = Site::new(|p, n, _| match p {
        "/" if n > 0 => status(500),
        "/" => list("#EXTINF:1,Amazon\nX"),
        _ => name(p),
    })
    .await;
    let mut s = site.reader(vod().latency(2, 4).unwrap());
    assert_eq!(s.try_read(&mut [0]), Read::Pending);
    spin().await;
    tick(2).await;
    tick(2).await;
    expect(&mut s, b"X").await;
    assert_eq!(site.paths(), ["/", "/", "/", "/X"]);
}

// Keep the HTTP/1 framing and the same axum router when the sandbox forbids bind.
thread_local! {static LOCAL:std::cell::RefCell<Option<Router>>=const{std::cell::RefCell::new(None)};}
pub(super) async fn local(request: reqwest::Request) -> Result<reqwest::Response> {
    use hyper_util::{rt::TokioIo, service::TowerToHyperService};
    use reqwest::ResponseBuilderExt;
    let app = LOCAL.with(|s| s.borrow().clone().unwrap());
    let (a, b) = tokio::io::duplex(65536);
    tokio::spawn(async move {
        let _ = hyper::server::conn::http1::Builder::new()
            .serve_connection(TokioIo::new(b), TowerToHyperService::new(app))
            .await;
    });
    let (mut send, conn) = hyper::client::conn::http1::handshake(TokioIo::new(a)).await.unwrap();
    tokio::spawn(conn);
    let mut req = hyper::Request::get(request.url().as_str()).body(Body::empty()).unwrap();
    req.headers_mut().clone_from(request.headers());
    let response = send.send_request(req).await.map_err(|_| Failure::Transport)?;
    let mut builder = hyper::Response::builder().url(request.url().clone()).status(response.status());
    builder.headers_mut().unwrap().clone_from(response.headers());
    Ok(builder.body(reqwest::Body::wrap(response.into_body())).unwrap().into())
}

fn interrupted(prefix: &'static str, truncate: bool) -> Response {
    use futures_util::{StreamExt, stream};
    let first = stream::iter((!prefix.is_empty()).then_some(Ok::<_, std::io::Error>(prefix)));
    let rest = stream::once(async move {
        if truncate {
            sleep(Duration::from_millis(100)).await;
        } else {
            std::future::pending::<()>().await;
        }
        Err(std::io::Error::other("private fixture detail"))
    });
    Response::builder().header("content-length", "10").body(Body::from_stream(first.chain(rest))).unwrap()
}
#[tokio::test(start_paused = true)]
async fn h6_e8_announcement_streams_while_reloads_fill_queue() {
    let site = Site::new(|p, n, _| match p {
        "/" if n == 0 => "#EXTM3U\n#EXTINF:1,\nA\n#EXT-X-TWITCH-PREFETCH:P".into_response(),
        "/" => format!("#EXTM3U\n#EXT-X-MEDIA-SEQUENCE:{}\n#EXTINF:1,\nB", n + 1).into_response(),
        "/P" => interrupted("part", false),
        _ => name(p),
    })
    .await;
    let mut s = site.reader(follow().latency(1, 60).unwrap());
    assert_eq!(s.try_read(&mut [0]), Read::Pending);
    spin().await;
    let mut buf = [0; 4];
    assert_eq!(s.try_read(&mut buf), Read::Data(4));
    assert_eq!(&buf, b"part");
    for _ in 0..12 {
        tick(1).await;
    }
    assert_eq!(site.paths().iter().filter(|p| *p == "/").count(), 10);
    assert_eq!(s.size(), None);
    assert_eq!(s.seek(SeekFrom::Start(1)).await, Err(Failure::Range));
    s.shutdown().await;
    tick(30).await;
    assert_eq!(site.paths().len(), 11);
    assert_eq!(s.read(&mut buf).await, Read::Cancelled);
}

#[tokio::test]
async fn f8_evict_after_64() {
    let site = Site::new(|p, _, _| {
        if p == "/" {
            let mut tags = String::from("#EXT-X-PROGRAM-DATE-TIME:1970-01-01T00:00:00");
            for n in 0..65 {
                use std::fmt::Write;
                write!(tags, "\n#EXTINF:1,\n{n}").unwrap();
            }
            list(&tags)
        } else {
            name(p)
        }
    })
    .await;
    let mut s = site.reader(vod());
    assert_eq!(drain(&mut s).await.1, Read::Eof);
    assert_eq!(s.captured_at(0.5), None);
    assert_eq!(s.captured_at(1.), Some(1.));
}
#[tokio::test]
async fn b1_b3_b7_lazy_and_cancel() {
    let site = Site::new(|_, _, _| "ABC".into_response()).await;
    let mut s = source(site.http("/"));
    s.close();
    s.close();
    assert_eq!(s.read(&mut [0]).await, Read::Cancelled);
    assert!(site.paths().is_empty());
    let mut s = source(site.http("/"));
    assert_eq!(s.try_read(&mut [0]), Read::Pending);
    expect(&mut s, b"ABC").await;
    let mut s = source(site.http("/"));
    s.open().await.unwrap();
    s.close();
    assert_eq!(s.read(&mut [0]).await, Read::Cancelled);
    let mut s = source(site.http("/silent"));
    let c = s.cancellation();
    let cancel = async {
        spin().await;
        c.cancel();
    };
    let mut buf = [0];
    let (r, (), ()) = tokio::join!(s.read(&mut buf), cancel, async {
        spin().await;
        c.cancel();
    });
    assert_eq!(r, Read::Cancelled);
    s.shutdown().await;
}
#[tokio::test]
async fn b4_file_seek() {
    use std::io::Write;
    let mut file = tempfile::NamedTempFile::new_in(".").unwrap();
    file.write_all(b"0123456789").unwrap();
    let mut s = source(Input::File(file.path().into()));
    s.open().await.unwrap();
    assert_eq!(s.size(), Some(10));
    assert_eq!(s.seek(SeekFrom::Start(4)).await, Ok(4));
    let mut buf = [0; 3];
    assert_eq!(s.read(&mut buf).await, Read::Data(3));
    assert_eq!(&buf, b"456");
    assert_eq!(s.seek(SeekFrom::End(-2)).await, Ok(8));
    assert_eq!(s.size(), Some(10));
    expect(&mut s, b"89").await;
}
#[tokio::test]
async fn b5_open_ended() {
    let site = Site::new(|_, _, _| {
        Body::from_stream(futures_util::stream::iter([Ok::<_, std::io::Error>("abc")])).into_response()
    })
    .await;
    let mut s = source(site.http("/"));
    s.open().await.unwrap();
    assert_eq!(s.size(), None);
    assert_eq!(s.seek(SeekFrom::Start(1)).await, Err(Failure::Range));
    expect(&mut s, b"abc").await;
}
#[tokio::test]
async fn n2_n3_seek_validation() {
    for code in [200, 206, 416, 0] {
        let site = Site::new(move |_, n, h| {
            if n == 0 {
                return partial("bytes 0-9/10", "0123456789");
            }
            assert_eq!(h["range"], "bytes=4-");
            match code {
                200 => "0123456789".into_response(),
                206 => partial("bytes 2-9/10", "23456789"),
                416 => status(416),
                _ => partial("bytes 4-9/10", "456789"),
            }
        })
        .await;
        let mut s = source(site.http("/"));
        s.open().await.unwrap();
        let r = s.seek(SeekFrom::Current(4)).await;
        assert_eq!(s.size(), Some(10));
        if code == 0 {
            assert_eq!(r, Ok(4));
            expect(&mut s, b"456789").await;
        } else {
            assert_eq!(r, Err(Failure::Range));
            expect(&mut s, b"0123456789").await;
        }
    }
}
#[tokio::test(start_paused = true)]
async fn n4_truncation() {
    for safe in [false, true] {
        let site = Site::new(move |_, n, h| {
            if n == 0 {
                let mut r = interrupted("0123", true);
                r.headers_mut().insert("accept-ranges", "bytes".parse().unwrap());
                return r;
            }
            assert_eq!(h["range"], "bytes=4-");
            if safe { partial("bytes 4-9/10", "456789") } else { "0123456789".into_response() }
        })
        .await;
        let mut s = source(site.http("/"));
        assert_eq!(s.try_read(&mut [0]), Read::Pending);
        spin().await;
        tick(1).await;
        if safe {
            expect(&mut s, b"0123456789").await;
        } else {
            assert_eq!(drain(&mut s).await, (b"0123".to_vec(), Read::Failed(Failure::Range)));
        }
    }
}
#[tokio::test]
async fn n5_redirect_and_cookie_scope() {
    let site = Site::new(|p, _, _| match p {
        "/" => Response::builder()
            .status(302)
            .header("location", "/new/index")
            .header("set-cookie", "flavor=berry; Path=/new")
            .body(Body::empty())
            .unwrap(),
        "/new/index" => list("a%2Fb\n/out"),
        "/loop" => Response::builder().status(302).header("location", "/loop").body(Body::empty()).unwrap(),
        _ => name(p),
    })
    .await;
    expect(&mut site.reader(vod()), b"new/a%2Fbout").await;
    assert_eq!(source(site.http("/loop")).open().await, Err(Failure::Transport));
    let log = site.log.lock().unwrap();
    assert_eq!(log[2].1["cookie"], "flavor=berry");
    assert!(!log[3].1.contains_key("cookie"));
}
#[tokio::test]
async fn n6_n8_refusal_is_safe() {
    let site = Site::new(|_, _, _| status(403)).await;
    let mut requests = Requests::default();
    requests.headers.insert("x-marker", "private".parse().unwrap());
    let mut s = ByteSource::new(site.http("/private"), &requests, &CancellationToken::new()).unwrap();
    let e = s.open().await.unwrap_err();
    assert_eq!(format!("{e:?}"), "Status(403)");
}
#[tokio::test(start_paused = true)]
async fn n7_bridge_deadline() {
    for path in ["/silent", "/no-body", "/partial"] {
        let site = Site::new(|p, _, _| interrupted(if p == "/partial" { "1234" } else { "" }, false)).await;
        let mut s = source(site.http(path));
        let mut buf = [0; 4];
        assert_eq!(s.try_read(&mut buf), Read::Pending);
        spin().await;
        if path == "/partial" {
            assert_eq!(s.try_read(&mut buf), Read::Data(4));
        }
        let began = tokio::time::Instant::now();
        assert_eq!(s.read(&mut buf).await, Read::Failed(Failure::Stall));
        assert_eq!(began.elapsed(), Duration::from_secs(90));
    }
}

fn acquisition(site: &Site, audio: Option<&str>) -> Acquisition {
    Acquisition {
        id: "fixture".into(),
        primary: site.http("/v"),
        audio: audio.map(|a| site.http(a)),
        requests: Requests::default(),
        live: false,
    }
}
async fn probe(context: ByteSource, role: Role) -> Result<Probe<ByteSource>> {
    Ok(Probe { context, start: Some(if role == Role::Sound { 102. } else { 100. }), found: true })
}
#[tokio::test]
async fn a1_a7_n1_reuse_and_headers() {
    let site = Site::new(|p, _, _| match p {
        "/" => list("#EXT-X-MAP:URI=\"I\"\nB\nC"),
        _ => name(p),
    })
    .await;
    let c = CancellationToken::new();
    for address in [None, Some("/v")] {
        let pair = acquisition(&site, address).open(0., &c, probe).await.unwrap();
        assert!(pair.sound.is_none());
    }
    assert_eq!(site.paths(), ["/v", "/v"]);
    let mut a = acquisition(&site, Some("/a"));
    a.requests.headers.insert("cookie", "flavor=berry".parse().unwrap());
    a.requests.headers.insert("user-agent", "fixture".parse().unwrap());
    a.primary = Input::Hls(site.url.clone(), vod());
    let mut pair = a.open(0., &c, probe).await.unwrap();
    expect(pair.sound.as_mut().unwrap(), b"a").await;
    expect(&mut pair.picture, b"IBC").await;
    assert_eq!(site.paths().len(), 7);
    for (_, h) in site.log.lock().unwrap().iter().skip(2) {
        assert_eq!(h["cookie"], "flavor=berry");
        assert_eq!(h["user-agent"], "fixture");
    }
}
#[test]
fn a2_a3_origins() {
    for (v, a, want) in
        [(100., 102., (100., 100.)), (102., 100., (100., 100.)), (0., 30., (0., 0.)), (0., 30.001, (0., 30.001))]
    {
        assert_eq!(origins(Some(v), Some(Some(a))), want);
    }
    assert_eq!(origins(Some(10.), Some(None)), (0., 0.));
    assert_eq!(origins(Some(10.), None), (10., 10.));
    assert_eq!(media_time(Some(204), Some(0.5), 100.), Some(2.));
    assert_eq!(media_time(None, Some(0.5), 100.), None);
}
#[tokio::test]
async fn a4_a6_missing_tracks_and_buffer_eviction() {
    struct Context(ByteSource, usize, Arc<std::sync::atomic::AtomicUsize>);
    impl Drop for Context {
        fn drop(&mut self) {
            self.0.close();
            self.2.fetch_add(1, std::sync::atomic::Ordering::SeqCst);
        }
    }
    let site = Site::new(|p, _, _| name(p)).await;
    let a = acquisition(&site, Some("/a"));
    let c = CancellationToken::new();
    let closes = Arc::new(std::sync::atomic::AtomicUsize::new(0));
    for missing in [true, false] {
        let result = a
            .open(3., &c, |s, role| {
                let count = closes.clone();
                async move {
                    Ok(Probe { context: Context(s, 0, count), start: None, found: !missing || role != Role::Sound })
                }
            })
            .await;
        if missing {
            assert!(matches!(result, Err(Failure::NoAudio)));
            assert_eq!(closes.load(std::sync::atomic::Ordering::SeqCst), 2);
        } else {
            let mut pair = result.unwrap();
            assert!(!pair.buffered(1, Some(2), |_, p| *p < 2, |ctx, p| ctx.1 = p));
            assert_eq!(pair.picture.1, 0);
            assert_eq!(pair.sound.as_ref().unwrap().1, 0);
            assert!(pair.buffered(1, Some(1), |_, _| true, |ctx, p| ctx.1 = p));
            assert_eq!(pair.targets(), (3., 3.));
        }
    }
}
#[tokio::test(start_paused = true)]
async fn a5_either_failure_drains_both() {
    for bad in ["/v", "/a"] {
        let site = Site::new(move |p, _, _| interrupted("data", p == bad)).await;
        let mut pair = acquisition(&site, Some("/a")).open(0., &CancellationToken::new(), probe).await.unwrap();
        tick(1).await;
        assert_eq!(pair.failure(), Some(("fixture", Failure::Transport)));
        pair.fail(Failure::Stall);
        for s in [&mut pair.picture, pair.sound.as_mut().unwrap()] {
            assert_eq!(drain(s).await, (b"data".to_vec(), Read::Failed(Failure::Transport)));
        }
    }
}
#[tokio::test(start_paused = true)]
async fn r1_r4_refusal_and_lookup_deadline() {
    let c = CancellationToken::new();
    for result in [Ok(None), Err(Failure::NoSuchStream)] {
        let mut n = 0;
        let r = Session::default()
            .acquire(
                &c,
                Plan::default(),
                || {
                    n += 1;
                    std::future::ready(result.clone())
                },
                probe,
            )
            .await;
        assert_eq!(r.err().unwrap().cause, Failure::NoSuchStream);
        assert_eq!(n, 1);
    }
    let began = tokio::time::Instant::now();
    let r = Session::default().acquire(&c, Plan::default(), std::future::pending, probe).await;
    assert_eq!(r.err().unwrap().cause, Failure::Stall);
    assert_eq!(began.elapsed(), Duration::from_secs(186));
}
#[tokio::test(start_paused = true)]
async fn r2_r3_retries() {
    for failed in [None, Some("/v"), Some("/a")] {
        let site =
            Site::new(
                move |p, n, _| {
                    if failed == Some(p) || failed.is_none() && p == "/v" && n < 2 { status(403) } else { name(p) }
                },
            )
            .await;
        let mut times = vec![];
        let began = tokio::time::Instant::now();
        let session = Session::default();
        let c = CancellationToken::new();
        let op = session.acquire(
            &c,
            Plan::default(),
            || {
                times.push(began.elapsed().as_secs());
                std::future::ready(Ok(Some(acquisition(&site, Some("/a")))))
            },
            probe,
        );
        let (r, ()) = tokio::join!(op, async {
            spin().await;
            tick(3).await;
            tick(3).await;
        });
        assert_eq!(times, [0, 3, 6]);
        if failed.is_some() {
            assert_eq!(r.err().unwrap().cause, Failure::Status(403));
        } else {
            expect(&mut r.unwrap().picture, b"v").await;
        }
    }
}
#[tokio::test]
async fn r5_r6_seek_reuse_failure_and_resume() {
    let site = Site::new(|p, n, _| if p == "/a" && n == 2 { status(403) } else { partial("bytes 0-0/1", "a") }).await;
    let a = acquisition(&site, Some("/a"));
    let c = CancellationToken::new();
    let session = Session::default();
    let mut pair = a.open(0., &c, probe).await.unwrap();
    for (pos, expected, lookups, failed) in [(40., 29., 0, false), (10., 10., 1, false), (12., 12., 1, true)] {
        if failed {
            pair.fail(Failure::Transport);
        }
        let mut n = 0;
        pair = session
            .acquire(
                &c,
                pair.reopen(pos, Some(30.)),
                || {
                    n += 1;
                    std::future::ready(Ok(Some(a.clone())))
                },
                probe,
            )
            .await
            .unwrap();
        assert_eq!(n, lookups);
        assert_eq!(pair.targets(), (100. + expected, 100. + expected));
    }
}
#[tokio::test]
async fn r7_live_rejoin() {
    let site = Site::new(|p, n, _| match p {
        "/" if n == 0 => list("A\nB\nC"),
        "/" => list("D\nE\nF"),
        _ => name(p),
    })
    .await;
    let mut a = acquisition(&site, None);
    a.primary = Input::Hls(site.url.clone(), follow());
    a.live = true;
    let c = CancellationToken::new();
    let mut pair = a.open(0., &c, probe).await.unwrap();
    expect(&mut pair.picture, b"BC").await;
    let mut pair = Session::default()
        .acquire(&c, pair.reopen(12., None), || std::future::ready(Ok(Some(a.clone()))), probe)
        .await
        .unwrap();
    assert_eq!(pair.targets(), (100., 100.));
    expect(&mut pair.picture, b"EF").await;
}
#[tokio::test(start_paused = true)]
async fn r8_supersede_and_cancel() {
    let session = Session::default();
    let c = CancellationToken::new();
    let slow = session.acquire(&c, Plan::default(), std::future::pending, probe);
    let next = async {
        spin().await;
        session.acquire(&c, Plan::default(), || std::future::ready(Ok(None)), probe).await
    };
    let (old, new) = tokio::join!(slow, next);
    assert_eq!(old.err().unwrap().cause, Failure::Cancelled);
    assert_eq!(new.err().unwrap().cause, Failure::NoSuchStream);
    let mut count = 0;
    let retry = session.acquire(
        &c,
        Plan::default(),
        || {
            count += 1;
            std::future::ready(Err(Failure::Transport))
        },
        probe,
    );
    let (r, ()) = tokio::join!(retry, async {
        tick(1).await;
        c.cancel();
    });
    assert_eq!(r.err().unwrap().cause, Failure::Cancelled);
    assert_eq!(count, 1);
}

#[tokio::test]
async fn n8_tls_trust() {
    use tokio::io::{AsyncReadExt, AsyncWriteExt};
    use tokio_rustls::{
        TlsAcceptor, TlsConnector,
        rustls::{
            ClientConfig, RootCertStore, ServerConfig,
            pki_types::{CertificateDer, PrivateKeyDer, pem::PemObject},
        },
    };
    // A throwaway self-signed leaf. No private fixture material in the tree.
    let folder = tempfile::tempdir_in(".").unwrap();
    let key = folder.path().join("key");
    let cert = folder.path().join("cert");
    let status = std::process::Command::new("openssl")
        .args([
            "req",
            "-x509",
            "-nodes",
            "-newkey",
            "ec",
            "-pkeyopt",
            "ec_paramgen_curve:prime256v1",
            "-subj",
            "/CN=localhost",
            "-addext",
            "basicConstraints=critical,CA:FALSE",
            "-addext",
            &format!("subjectAltName=IP:{}", Ipv4Addr::LOCALHOST),
            "-keyout",
        ])
        .arg(&key)
        .arg("-out")
        .arg(&cert)
        .output()
        .unwrap();
    assert!(status.status.success());
    let cert = CertificateDer::from_pem_file(cert).unwrap();
    let key = PrivateKeyDer::from_pem_file(key).unwrap();
    #[expect(deprecated, reason = "Use the same offline ring provider as reqwest for this local test")]
    let provider = Arc::new(tokio_rustls::rustls::crypto::ring::default_provider());
    let config = ServerConfig::builder_with_provider(provider.clone())
        .with_safe_default_protocol_versions()
        .unwrap()
        .with_no_client_auth()
        .with_single_cert(vec![cert.clone()], key)
        .unwrap();
    let server = TlsAcceptor::from(Arc::new(config));
    let listener = match TcpListener::bind((Ipv4Addr::LOCALHOST, 0)).await {
        Ok(l) => Some(l),
        Err(e) if e.kind() == std::io::ErrorKind::PermissionDenied => None,
        Err(e) => panic!("{e}"),
    };
    for trusted in [false, true] {
        let accept = server.clone();
        if let Some(l) = &listener {
            let mut requests = Requests::default();
            if trusted {
                requests.roots.push(reqwest::Certificate::from_der(&cert).unwrap());
            }
            let url = format!("https://{}/", l.local_addr().unwrap()).parse().unwrap();
            let mut input = ByteSource::new(Input::Http(url), &requests, &CancellationToken::new()).unwrap();
            let serve = async {
                if let Ok(mut tls) = accept.accept(l.accept().await.unwrap().0).await {
                    let mut buf = [0; 4096];
                    let _ = tls.read(&mut buf).await.unwrap();
                    tls.write_all(b"HTTP/1.1 200 OK\r\nContent-Length: 1\r\n\r\nX").await.unwrap();
                    tls.shutdown().await.unwrap();
                }
            };
            let (result, ()) = tokio::join!(input.open(), serve);
            assert_eq!(result, if trusted { Ok(()) } else { Err(Failure::Certificate) });
        } else {
            let (a, b) = tokio::io::duplex(8192);
            let mut roots = RootCertStore::empty();
            if trusted {
                roots.add(cert.clone()).unwrap();
            }
            let client = TlsConnector::from(Arc::new(
                ClientConfig::builder_with_provider(provider.clone())
                    .with_safe_default_protocol_versions()
                    .unwrap()
                    .with_root_certificates(roots)
                    .with_no_client_auth(),
            ));
            let (result, _) = tokio::join!(client.connect(Ipv4Addr::LOCALHOST.into(), a), accept.accept(b));
            assert_eq!(result.is_ok(), trusted);
        }
    }
}

#[tokio::test(start_paused = true)]
async fn h4_reload_relative_to_start() {
    let site = Site::new(|p, _, _| {
        if p == "/slow" { "#EXTM3U\n#EXT-X-TARGETDURATION:2\n#EXTINF:1.5,\nA".into_response() } else { name(p) }
    })
    .await;
    let mut s = source(Input::Hls(site.url.join("slow").unwrap(), follow()));
    assert_eq!(s.try_read(&mut [0]), Read::Pending);
    spin().await;
    for (millis, requests) in [(400, 1), (1099, 1), (1, 2), (400, 2), (599, 2), (1, 3)] {
        advance(Duration::from_millis(millis)).await;
        spin().await;
        assert_eq!(site.paths().iter().filter(|p| *p == "/slow").count(), requests);
    }
}
#[tokio::test(start_paused = true)]
async fn n6_seek_interrupts_silent_body() {
    let site = Site::new(|_, n, _| {
        if n == 0 {
            let mut r = interrupted("0123", false);
            *r.status_mut() = axum::http::StatusCode::PARTIAL_CONTENT;
            r.headers_mut().insert("content-range", "bytes 0-9/10".parse().unwrap());
            r
        } else {
            partial("bytes 8-9/10", "89")
        }
    })
    .await;
    let mut s = source(site.http("/"));
    assert_eq!(s.try_read(&mut [0]), Read::Pending);
    spin().await;
    s.open().await.unwrap();
    assert_eq!(s.seek(SeekFrom::End(-2)).await, Ok(8));
    expect(&mut s, b"89").await;
}
#[tokio::test(start_paused = true)]
async fn partial_fragment_marks_epoch_and_preserves_capture() {
    let site = Site::new(|p, _, _| match p {
        "/" => list("#EXT-X-PROGRAM-DATE-TIME:1970-01-01T00:00:00\n#EXTINF:2,\nA\n#EXTINF:2,\nB"),
        "/A" => interrupted("part", true),
        _ => name(p),
    })
    .await;
    let mut s = site.reader(follow());
    assert_eq!(s.try_read(&mut [0]), Read::Pending);
    spin().await;
    tick(1).await;
    expect(&mut s, b"part|B").await;
    assert_eq!(s.captured_at(1.), Some(1.));
    assert_eq!(s.captured_at(2.), Some(2.));
}
#[tokio::test]
async fn b4_blocking_facade() {
    let path = std::path::PathBuf::from("tests/golden/media.hex");
    let mut reader = source(Input::File(path));
    let handle = tokio::runtime::Handle::current();
    tokio::task::spawn_blocking(move || {
        let mut buf = [0; 4];
        assert_eq!(reader.blocking_read(&handle, &mut buf), Read::Data(4));
        assert_eq!(reader.blocking_seek(&handle, SeekFrom::Current(-4)), Ok(0));
        assert_eq!(reader.blocking_read(&handle, &mut buf), Read::Data(4));
        assert_eq!(&buf, b"0000");
    })
    .await
    .unwrap();
}
#[tokio::test]
async fn r1_probe_without_video() {
    let site = Site::new(|p, _, _| name(p)).await;
    let r = Session::default()
        .acquire(
            &CancellationToken::new(),
            Plan::default(),
            || std::future::ready(Ok(Some(acquisition(&site, Some("/a"))))),
            |context, _| async { Ok(Probe { context, start: None, found: false }) },
        )
        .await;
    assert_eq!(r.err().unwrap().cause, Failure::NoSuchStream);
    assert_eq!(site.paths(), ["/v"]);
}
