//! Session-free media requests share two blocking workers.
use bytes::Bytes;
use std::sync::{
    Arc,
    atomic::{AtomicBool, Ordering},
};
use std::time::Duration;
use straw_av::{describe, input::OpenOptions};
use straw_node::ApiError;
use straw_protocol::{AudioInfo, MediaInfo, ProbeRequest, StillRequest, SubtitleInfo, VideoInfo};
use tokio::sync::Semaphore;

pub(super) struct Media {
    slots: Arc<Semaphore>,
    limit: Duration,
}

// Dropping the HTTP handler must also interrupt a blocked FFmpeg read.
struct Interrupt(Arc<AtomicBool>);
impl Drop for Interrupt {
    fn drop(&mut self) {
        self.0.store(true, Ordering::Relaxed);
    }
}

impl Media {
    pub(super) fn new() -> Self {
        Self { slots: Arc::new(Semaphore::new(2)), limit: Duration::from_secs(20) }
    }

    async fn run<T: Send + 'static>(
        &self,
        headers: Vec<(String, String)>,
        work: impl FnOnce(OpenOptions) -> Result<T, ApiError> + Send + 'static,
    ) -> Result<T, ApiError> {
        let permit = self
            .slots
            .clone()
            .acquire_owned()
            .await
            .map_err(|_| ApiError::unprocessable("Media worker unavailable"))?;
        let interrupt = Interrupt(Arc::default());
        let options = OpenOptions { headers, cancel: Some(interrupt.0.clone()), ..OpenOptions::default() };
        let task = tokio::task::spawn_blocking(move || {
            // A timed-out worker still counts until FFmpeg returns.
            let _permit = permit;
            work(options)
        });
        tokio::time::timeout(self.limit, task)
            .await
            .map_err(|_| ApiError::unprocessable("Media request timed out"))?
            .map_err(|_| ApiError::unprocessable("Media worker failed"))?
    }

    pub(super) async fn probe(&self, request: ProbeRequest) -> Result<MediaInfo, ApiError> {
        self.run(request.headers, move |options| {
            let info =
                describe::probe(&request.url, &options).map_err(|_| ApiError::unprocessable("Cannot read media"))?;
            Ok(MediaInfo {
                duration: info.duration,
                video: info.video.map(|v| VideoInfo {
                    codec: v.codec,
                    width: v.width,
                    height: v.height,
                    fps: v.fps,
                    bitrate: v.bitrate,
                    pixel_format: v.pixel_format,
                    b_frames: v.b_frames,
                }),
                audio: info.audio.map(|a| AudioInfo {
                    codec: a.codec,
                    sample_rate: a.sample_rate,
                    channels: a.channels,
                    bitrate: a.bitrate,
                }),
                subtitles: info
                    .subtitles
                    .into_iter()
                    .map(|s| SubtitleInfo {
                        index: s.index,
                        codec: s.codec,
                        language: s.language,
                        title: s.title,
                        default: s.default,
                        forced: s.forced,
                        text: s.text,
                    })
                    .collect(),
            })
        })
        .await
    }

    pub(super) async fn still(&self, request: StillRequest) -> Result<Bytes, ApiError> {
        self.run(request.headers, move |options| {
            describe::still(&request.url, &options, request.at, request.max_width)
                .map_err(|_| ApiError::unprocessable("Cannot read picture"))?
                .map(Bytes::from)
                .ok_or_else(|| ApiError::not_found("No picture"))
        })
        .await
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use straw_node::{Node, NodeConfig};
    use tokio::{io::AsyncReadExt, net::TcpListener, time::timeout};
    use tokio_util::sync::CancellationToken;

    #[tokio::test]
    async fn media_timeout_releases_worker() {
        stalled(false).await;
    }
    #[tokio::test]
    async fn media_disconnect_releases_worker() {
        stalled(true).await;
    }

    #[tokio::test]
    async fn media_workers_wait_and_interrupt() {
        let mut media = Media::new();
        media.limit = Duration::from_millis(300);
        let media = Arc::new(media);
        let (started, mut workers) = tokio::sync::mpsc::unbounded_channel();
        let start = || {
            let media = media.clone();
            let started = started.clone();
            tokio::spawn(async move {
                media
                    .run(vec![], move |options| {
                        let cancel = options.cancel.unwrap();
                        started.send(cancel.clone()).unwrap();
                        let end = std::time::Instant::now() + Duration::from_secs(2);
                        while !cancel.load(Ordering::Relaxed) && std::time::Instant::now() < end {
                            std::thread::sleep(Duration::from_millis(5));
                        }
                        Ok(())
                    })
                    .await
            })
        };
        let first = start();
        let dropped = workers.recv().await.unwrap();
        let second = start();
        let expired = workers.recv().await.unwrap();
        let third = start();
        assert!(timeout(Duration::from_millis(40), workers.recv()).await.is_err());
        first.abort();
        timeout(Duration::from_millis(150), workers.recv()).await.unwrap().unwrap();
        assert!(dropped.load(Ordering::Relaxed));
        third.abort();
        assert_eq!(second.await.unwrap().unwrap_err().status.as_u16(), 422);
        assert!(expired.load(Ordering::Relaxed));
        let _both = timeout(Duration::from_millis(300), media.slots.acquire_many(2)).await.unwrap().unwrap();
    }

    async fn stalled(disconnect: bool) {
        let source = TcpListener::bind("127.0.0.1:0").await.unwrap();
        let mut config = NodeConfig::new("password", "test");
        config.bind = "127.0.0.1:0".parse().unwrap();
        let node = Node::new(config).bind().await.unwrap();
        let address = node.local_addr().unwrap();
        let mut host = crate::Host::new(crate::Routes::default());
        host.media.limit = Duration::from_millis(if disconnect { 5000 } else { 500 });
        let slots = host.media.slots.clone();
        let stop = CancellationToken::new();
        tokio::spawn(node.serve(Arc::new(host), stop.clone()));
        let url = format!("http://{}/clip", source.local_addr().unwrap());
        let request = reqwest::Client::new()
            .post(format!("http://{address}/v1/probe"))
            .header("Authorization", "password")
            .json(&serde_json::json!({"url":url,"headers":[["X-Test","present"]]}));
        let task = tokio::spawn(request.send());
        let wait = Duration::from_secs(2);
        let (mut socket, _) = timeout(wait, source.accept()).await.unwrap().unwrap();
        let mut request = Vec::new();
        timeout(wait, async {
            while !request.ends_with(b"\r\n\r\n") {
                request.push(socket.read_u8().await.unwrap());
            }
        })
        .await
        .unwrap();
        assert!(String::from_utf8_lossy(&request).contains("X-Test: present"));
        assert_eq!(slots.available_permits(), 1);
        if disconnect {
            task.abort();
        } else {
            let response = timeout(wait, task).await.unwrap().unwrap().unwrap();
            assert_eq!(response.status().as_u16(), 422);
            assert!(response.text().await.unwrap().contains("timed out"));
        }
        // Keep the socket open until the worker exits. Dropping the join handle alone won't release its permit.
        let _both = timeout(wait, slots.acquire_many(2)).await.unwrap().unwrap();
        assert_eq!(timeout(wait, socket.read(&mut [0])).await.unwrap().unwrap(), 0);
        stop.cancel();
    }
}
