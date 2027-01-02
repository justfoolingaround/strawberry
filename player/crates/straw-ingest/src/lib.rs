//! Blocking and async byte inputs for a caller-owned media demuxer.
mod acquisition;
mod hls;
mod http;
mod playlist;
pub use acquisition::*;
use bytes::Bytes;
pub use hls::{Hls, Mode, master};
pub use http::Requests;
use http::{Body, Http, transport};
pub use playlist::{Filter, keys};
use std::{
    collections::VecDeque,
    io::SeekFrom,
    path::PathBuf,
    sync::{Arc, OnceLock},
    time::Duration,
};
use tokio::{
    io::{AsyncReadExt, AsyncSeekExt},
    sync::mpsc,
    time::timeout,
};
use tokio_util::sync::CancellationToken;
use url::Url;

/// Safe causes, independent of third-party error strings.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum Failure {
    /// Explicit refusal, absent address or missing picture.
    NoSuchStream,
    /// Missing required separate audio track.
    NoAudio,
    /// Caller stopped this run.
    Cancelled,
    /// No progress by the deadline.
    Stall,
    /// Unsuccessful upstream response.
    Status(u16),
    /// TLS trust failure.
    Certificate,
    /// Broken connection or invalid response.
    Transport,
    /// Unsupported or inconsistent range.
    Range,
    /// File operation failed.
    File,
    /// Invalid HLS playlist.
    Playlist,
    /// Encrypted media requires a decryption adapter.
    Encrypted,
    /// No usable media.
    Empty,
    /// Invalid latency settings.
    Settings,
}
impl std::fmt::Display for Failure {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        write!(f, "{self:?}")
    }
}
impl std::error::Error for Failure {}
/// An operation with a sanitized failure.
pub type Result<T> = std::result::Result<T, Failure>;
/// One AVIO read outcome.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum Read {
    /// Nonempty output.
    Data(usize),
    /// Drain the previous demuxer before reading again.
    Epoch,
    /// No bytes ready yet.
    Pending,
    /// Superseded or closed.
    Cancelled,
    /// Terminal error after draining accepted bytes.
    Failed(Failure),
    /// Clean completion.
    Eof,
}
/// One physical input. Bridge files use HTTP.
#[derive(Clone)]
pub enum Input {
    /// Local regular file.
    File(PathBuf),
    /// Progressive HTTP.
    Http(Url),
    /// HTTP playlist.
    Hls(Url, Hls),
}

enum Event {
    Data(Bytes),
    Epoch,
    Hold(bool),
    Mark(f64, f64, Option<f64>),
    Info(Info),
    End,
}
#[derive(Default, Clone)]
struct Info {
    size: Option<u64>,
    ranges: bool,
    validator: Option<reqwest::header::HeaderValue>,
    content_type: Option<String>,
}
#[derive(Default)]
struct Group {
    stop: CancellationToken,
    failure: OnceLock<Failure>,
}
impl Group {
    fn fail(&self, e: Failure) {
        self.failure.get_or_init(|| e);
        self.stop.cancel();
    }
}

async fn progressive(http: &Http, url: &Url, mut body: Body, mut offset: u64, out: &mpsc::Sender<Event>) -> Result<()> {
    // One validated continuation for a broken transfer, without a retry timer.
    let mut retried = false;
    loop {
        let info = Info {
            size: body.total,
            ranges: body.response.status() == 206,
            validator: body.validator.clone(),
            content_type: body
                .response
                .headers()
                .get(reqwest::header::CONTENT_TYPE)
                .and_then(|v| v.to_str().ok())
                .and_then(|s| s.split(';').next())
                .map(str::to_owned),
        };
        out.send(Event::Info(info)).await.map_err(|_| Failure::Cancelled)?;
        let failure = loop {
            match body.response.chunk().await {
                Ok(Some(bytes)) => {
                    offset += bytes.len() as u64;
                    if body.end.is_some_and(|n| offset > n) {
                        return Err(Failure::Range);
                    }
                    hls::chunks(out, bytes).await?;
                }
                Ok(None) if body.total.or(body.end).is_none_or(|n| offset == n) => return Ok(()),
                Ok(None) if body.end == Some(offset) => break None,
                Ok(None) => break Some(Failure::Transport),
                Err(e) => break Some(transport(&e)),
            }
        };
        if let Some(e) = failure {
            if retried || offset == 0 || !body.ranges {
                return Err(e);
            }
            retried = true;
        }
        body = body.resume(http, url.clone(), offset).await?;
    }
}

async fn file(path: PathBuf, offset: u64, out: &mpsc::Sender<Event>) -> Result<()> {
    let mut file = tokio::fs::File::open(path).await.map_err(|_| Failure::File)?;
    let meta = file.metadata().await.map_err(|_| Failure::File)?;
    if !meta.is_file() {
        return Err(Failure::File);
    }
    file.seek(SeekFrom::Start(offset)).await.map_err(|_| Failure::File)?;
    out.send(Event::Info(Info { size: Some(meta.len()), ranges: true, ..Info::default() }))
        .await
        .map_err(|_| Failure::Cancelled)?;
    let mut buf = vec![0; 65536];
    loop {
        let n = file.read(&mut buf).await.map_err(|_| Failure::File)?;
        if n == 0 {
            return Ok(());
        }
        out.send(Event::Data(Bytes::copy_from_slice(&buf[..n]))).await.map_err(|_| Failure::Cancelled)?;
    }
}

const DEADLINE: Duration = Duration::from_secs(90);
/// A single lazy reader. Async calls run inside the supplied Tokio runtime.
pub struct ByteSource {
    input: Input,
    http: Http,
    group: Arc<Group>,
    close: CancellationToken,
    run: CancellationToken,
    rx: Option<mpsc::Receiver<Event>>,
    worker: Option<tokio::task::JoinHandle<()>>,
    data: Bytes,
    position: u64,
    info: Info,
    terminal: Option<Read>,
    holding: Option<tokio::time::Instant>,
    held: Duration,
    marks: VecDeque<(f64, Option<f64>)>,
    start: Option<f64>,
    sent: f64,
}
impl ByteSource {
    /// Prepare without starting any I/O.
    pub fn new(input: Input, requests: &Requests, cancel: &CancellationToken) -> Result<Self> {
        let http = requests.client(matches!(input, Input::Hls(..)))?;
        Ok(Self::from_parts(input, http, Arc::default(), cancel))
    }
    fn from_parts(input: Input, http: Http, group: Arc<Group>, cancel: &CancellationToken) -> Self {
        let close = cancel.child_token();
        Self {
            input,
            http,
            group,
            run: close.child_token(),
            close,
            rx: None,
            worker: None,
            data: Bytes::new(),
            position: 0,
            info: Info::default(),
            terminal: None,
            holding: None,
            held: Duration::ZERO,
            marks: VecDeque::new(),
            start: None,
            sent: 0.,
        }
    }
    fn launch(&mut self, prepared: Option<Body>) {
        let (tx, rx) = mpsc::channel(8);
        self.rx = Some(rx);
        let http = self.http.clone();
        let input = self.input.clone();
        let offset = self.position;
        let run = self.run.clone();
        let group = self.group.clone();
        self.worker = Some(tokio::spawn(async move {
            let produce = async {
                match input {
                    Input::File(path) => file(path, offset, &tx).await,
                    Input::Http(url) => {
                        let body = if let Some(b) = prepared {
                            b
                        } else {
                            Body::validate(
                                http.get(url.clone(), Some(format!("bytes={offset}-")), None).await?,
                                offset,
                                None,
                            )?
                        };
                        progressive(&http, &url, body, offset, &tx).await
                    }
                    Input::Hls(url, hls) => hls::run(&http, url, &hls, &tx).await,
                }?;
                tx.send(Event::End).await.map_err(|_| Failure::Cancelled)
            };
            tokio::select! {biased;
                ()=run.cancelled()=>(),
                ()=group.stop.cancelled()=>(),
                result=produce=>if let Err(e)=result && !run.is_cancelled(){group.fail(e)}
            }
        }));
    }
    /// Signal shutdown from another thread using a clone of this handle.
    #[must_use]
    pub fn cancellation(&self) -> CancellationToken {
        self.close.clone()
    }
    /// Interrupt pending work. Safe to repeat.
    pub fn close(&self) {
        self.close.cancel();
    }
    /// Interrupt and join the worker.
    pub async fn shutdown(&mut self) {
        self.close();
        if let Some(worker) = self.worker.take() {
            let _ = worker.await;
        }
    }
    /// Query file or representation length without changing position.
    #[must_use]
    pub fn size(&self) -> Option<u64> {
        self.info.size
    }
    /// True for regular files and verified HTTP range responses.
    #[must_use]
    pub fn seekable(&self) -> bool {
        self.info.ranges
    }
    fn repositionable(&self) -> bool {
        match &self.input {
            Input::Hls(_, h) => h.mode == Mode::Vod,
            _ => self.seekable(),
        }
    }
    /// Whether a demux time seek is possible with a known duration.
    #[must_use]
    pub fn time_seekable(&self, duration: Option<f64>) -> bool {
        duration.is_some_and(|d| d.is_finite() && d > 0.) && self.repositionable()
    }
    /// Response media type for progressive inputs.
    #[must_use]
    pub fn content_type(&self) -> Option<&str> {
        self.info.content_type.as_deref()
    }
    /// Retained position of the first delivered HLS segment for demux preroll.
    #[must_use]
    pub fn start(&self) -> Option<f64> {
        self.start
    }
    /// End of the latest retained piece handed to the reader.
    #[must_use]
    pub fn sent(&self) -> f64 {
        self.sent
    }
    /// Unix capture seconds for a retained position within the rolling timeline.
    #[must_use]
    pub fn captured_at(&self, position: f64) -> Option<f64> {
        let (s, c) = self.marks.iter().rev().find(|(s, _)| *s <= position)?;
        Some((*c)? + (position - s))
    }
    fn accept(&mut self, event: Option<Event>) {
        match event {
            Some(Event::Info(info)) => self.info = info,
            Some(Event::Data(data)) => self.data = data,
            Some(Event::Epoch) => self.terminal = Some(Read::Epoch),
            Some(Event::End) => self.terminal = Some(Read::Eof),
            Some(Event::Hold(true)) => self.holding = Some(tokio::time::Instant::now()),
            Some(Event::Hold(false)) => {
                if let Some(began) = self.holding.take() {
                    self.held += began.elapsed();
                }
            }
            Some(Event::Mark(start, d, c)) => {
                self.start.get_or_insert(start);
                self.sent = start + d;
                if self.marks.len() == 64 {
                    self.marks.pop_front();
                }
                self.marks.push_back((start, c));
            }
            None => self.terminal = Some(Read::Failed(*self.group.failure.get().unwrap_or(&Failure::Transport))),
        }
    }
    /// Start work if necessary and inspect immediately available output inside Tokio.
    pub fn try_read(&mut self, buf: &mut [u8]) -> Read {
        loop {
            if self.close.is_cancelled() {
                return Read::Cancelled;
            }
            if let Some(r) = self.terminal {
                if r == Read::Epoch {
                    self.terminal = None;
                }
                if let Some(&e) = self.group.failure.get()
                    && r != Read::Epoch
                {
                    return Read::Failed(e);
                }
                return r;
            }
            if buf.is_empty() {
                return Read::Pending;
            }
            if !self.data.is_empty() {
                let n = buf.len().min(self.data.len());
                buf[..n].copy_from_slice(&self.data.split_to(n));
                self.position += n as u64;
                return Read::Data(n);
            }
            if self.rx.is_none() {
                self.launch(None);
            }
            match self.rx.as_mut().unwrap().try_recv() {
                Ok(event) => self.accept(Some(event)),
                Err(mpsc::error::TryRecvError::Empty) => return Read::Pending,
                Err(mpsc::error::TryRecvError::Disconnected) => self.accept(None),
            }
        }
    }
    /// Wait interruptibly for data or a state transition.
    pub async fn read(&mut self, buf: &mut [u8]) -> Read {
        let mut deadline = tokio::time::Instant::now() + DEADLINE;
        loop {
            let r = self.try_read(buf);
            if r != Read::Pending || buf.is_empty() {
                return r;
            }
            let rx = self.rx.as_mut().unwrap();
            tokio::select! {biased;
                ()=self.close.cancelled()=>return Read::Cancelled,
                event=rx.recv()=>{
                    if let Some(began)=self.holding{deadline+=began.elapsed();}
                    self.accept(event);
                }
                ()=tokio::time::sleep_until(deadline),if self.holding.is_none()&&!self.group.stop.is_cancelled()&&!matches!(self.input,Input::File(_))=>{
                    self.group.fail(Failure::Stall);
                }
            }
        }
    }
    /// Wait for the first byte and keep it for playback.
    pub async fn open(&mut self) -> Result<()> {
        let mut buf = [0];
        match self.read(&mut buf).await {
            Read::Data(_) => {
                self.position -= 1;
                let mut bytes = Vec::with_capacity(self.data.len() + 1);
                bytes.push(buf[0]);
                bytes.extend_from_slice(&self.data);
                self.data = bytes.into();
                Ok(())
            }
            Read::Cancelled => Err(Failure::Cancelled),
            Read::Failed(e) => Err(e),
            _ => Err(Failure::Empty),
        }
    }
    /// Blocking AVIO read from outside the runtime on a demux thread.
    pub fn blocking_read(&mut self, handle: &tokio::runtime::Handle, buf: &mut [u8]) -> Read {
        handle.block_on(self.read(buf))
    }
    /// Blocking seek from a demux thread.
    pub fn blocking_seek(&mut self, handle: &tokio::runtime::Handle, from: SeekFrom) -> Result<u64> {
        handle.block_on(self.seek(from))
    }
    /// Validate the new position before retiring the previous response.
    pub async fn seek(&mut self, from: SeekFrom) -> Result<u64> {
        if self.close.is_cancelled() {
            return Err(Failure::Cancelled);
        }
        if let Some(&failure) = self.group.failure.get() {
            return Err(failure);
        }
        if !self.seekable() {
            return Err(Failure::Range);
        }
        let pos = match from {
            SeekFrom::Start(n) => Some(n),
            SeekFrom::Current(d) => self.position.checked_add_signed(d),
            SeekFrom::End(d) => self.size().and_then(|s| s.checked_add_signed(d)),
        }
        .filter(|&n| self.size().is_none_or(|s| n <= s))
        .ok_or(Failure::Range)?;
        let eof = self.size() == Some(pos);
        let mut prepared = None;
        if !eof && let Input::Http(url) = &self.input {
            let get = self.http.get(url.clone(), Some(format!("bytes={pos}-")), self.info.validator.as_ref());
            let response = tokio::select! {biased;
                ()=self.close.cancelled()=>return Err(Failure::Cancelled),
                r=timeout(DEADLINE,get)=>r.map_err(|_|Failure::Stall)??,
            };
            let mut next = Body::validate(response, pos, None)?;
            if next.total.zip(self.size()).is_some_and(|(a, b)| a != b)
                || next.end.zip(self.size()).is_some_and(|(a, b)| a > b)
                || next.validator.as_ref().zip(self.info.validator.as_ref()).is_some_and(|(a, b)| a != b)
            {
                return Err(Failure::Range);
            }
            next.total = next.total.or(self.size());
            next.validator = next.validator.or_else(|| self.info.validator.clone());
            prepared = Some(next);
        }
        self.run.cancel();
        if let Some(worker) = self.worker.take() {
            let _ = worker.await;
        }
        if self.close.is_cancelled() {
            return Err(Failure::Cancelled);
        }
        self.run = self.close.child_token();
        self.position = pos;
        self.data = Bytes::new();
        self.terminal = eof.then_some(Read::Eof);
        if !eof {
            self.launch(prepared);
        }
        Ok(pos)
    }
}
impl Drop for ByteSource {
    fn drop(&mut self) {
        self.close();
    }
}

#[cfg(test)]
mod wire;
