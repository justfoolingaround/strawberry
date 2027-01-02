//! Probe and resolver integration, independent of the demux implementation.
use super::{ByteSource, DEADLINE, Failure, Group, Input, Requests, Result};
use std::{
    sync::{Arc, Mutex},
    time::Duration,
};
use tokio::time::{sleep, timeout};
use tokio_util::sync::CancellationToken;

/// Validated provider output. The opaque identifier belongs to the caller.
#[derive(Clone)]
pub struct Acquisition {
    /// Safe resource identifier.
    pub id: String,
    /// Picture or muxed input.
    pub primary: Input,
    /// Optional independent audio input.
    pub audio: Option<Input>,
    /// Shared headers and trust roots.
    pub requests: Requests,
    /// Always rejoin at the current edge on refresh.
    pub live: bool,
}
impl Input {
    fn same(&self, other: &Self) -> bool {
        match (self, other) {
            (Self::File(a), Self::File(b)) => a == b,
            (Self::Http(a) | Self::Hls(a, _), Self::Http(b) | Self::Hls(b, _)) => a == b,
            _ => false,
        }
    }
    fn positioned(&self, target: f64) -> Self {
        match self {
            Self::Hls(url, hls) => Self::Hls(url.clone(), hls.clone().at(target)),
            _ => self.clone(),
        }
    }
}

/// Required stream in a demux context.
#[derive(Clone, Copy, PartialEq, Eq)]
pub enum Role {
    /// Require video, select first embedded audio if no separate input exists.
    Picture,
    /// Require a separate audio track.
    Sound,
}
/// Return the same live context used for stream discovery.
pub struct Probe<T> {
    /// Owned context, including its byte source.
    pub context: T,
    /// Container clock in seconds.
    pub start: Option<f64>,
    /// Whether discovery found the requested track.
    pub found: bool,
}
/// Opened contexts and their coordinated seek targets.
pub struct Pair<T> {
    /// Original inputs for one possible seek reopen.
    pub acquisition: Acquisition,
    /// Probed primary.
    pub picture: T,
    /// Distinct audio only.
    pub sound: Option<T>,
    /// Clock offsets for picture and sound.
    pub origins: (f64, f64),
    /// Requested retained position. Demux from preroll up to this point.
    pub target: f64,
    group: Arc<Group>,
    repositionable: bool,
}
impl<T> Pair<T> {
    /// Absolute demux targets, preserving offsets between containers.
    #[must_use]
    pub fn targets(&self) -> (f64, f64) {
        (self.origins.0 + self.target, self.origins.1 + self.target)
    }
    /// Position both newly opened demuxers or discard the pair if either seek fails.
    pub fn position(mut self, mut seek: impl FnMut(&mut T, f64) -> Result<()>) -> Result<Self> {
        let (video, audio) = self.targets();
        if self.target > 0. {
            seek(&mut self.picture, video)?;
            if let Some(sound) = &mut self.sound {
                seek(sound, audio)?;
            }
        }
        Ok(self)
    }
    /// Report a demux failure to both readers.
    pub fn fail(&self, error: Failure) {
        self.group.fail(error);
    }
    /// First playback failure and its safe identifier.
    #[must_use]
    pub fn failure(&self) -> Option<(&str, Failure)> {
        Some((&self.acquisition.id, *self.group.failure.get()?))
    }
    /// Revalidate both landings under the caller's exclusive buffer borrow before committing either.
    pub fn buffered<L>(
        &mut self,
        video: L,
        audio: Option<L>,
        holds: impl Fn(&T, &L) -> bool,
        apply: impl Fn(&mut T, L),
    ) -> bool {
        if self.failure().is_some() || !holds(&self.picture, &video) {
            return false;
        }
        match (&mut self.sound, audio) {
            (Some(sound), Some(pos)) if holds(sound, &pos) => apply(sound, pos),
            (None, None) => (),
            _ => return false,
        }
        apply(&mut self.picture, video);
        true
    }
    /// True when both inputs can reposition and the common duration is known.
    #[must_use]
    pub fn seekable(&self, duration: Option<f64>) -> bool {
        !self.acquisition.live && self.repositionable && duration.is_some_and(|d| d.is_finite() && d > 0.)
    }
    /// Prepare a seek or failure recovery using consumer time, independent of producer progress.
    #[must_use]
    pub fn reopen(&self, seconds: f64, duration: Option<f64>) -> Plan {
        let live = self.acquisition.live;
        let reuse = (!live && self.failure().is_none()).then(|| self.acquisition.clone());
        let position =
            if self.seekable(duration) { seconds.max(0.).min((duration.unwrap_or_default() - 1.).max(0.)) } else { 0. };
        Plan { reuse, position }
    }
}
/// Clock origins for embedded audio (None) or a separate input with optional start.
#[must_use]
pub fn origins(video: Option<f64>, audio: Option<Option<f64>>) -> (f64, f64) {
    let v = video.unwrap_or_default();
    let a = audio.map_or(v, Option::unwrap_or_default);
    if (v - a).abs() > 30. { (v, a) } else { (v.min(a), v.min(a)) }
}
/// Convert timestamp units into media seconds.
#[must_use]
pub fn media_time(pts: Option<i64>, base: Option<f64>, origin: f64) -> Option<f64> {
    Some(pts? as f64 * base? - origin)
}

async fn discover<T, F: Future<Output = Result<Probe<T>>>>(
    mut reader: ByteSource,
    role: Role,
    probe: &mut impl FnMut(ByteSource, Role) -> F,
) -> Result<(Probe<T>, bool)> {
    let local = matches!(reader.input, Input::File(_));
    let began = tokio::time::Instant::now();
    reader.open().await?;
    let elapsed = began.elapsed().saturating_sub(reader.held);
    let repositionable = reader.repositionable();
    let result = probe(reader, role);
    let found = if local {
        result.await?
    } else {
        let limit = DEADLINE.saturating_sub(elapsed);
        timeout(limit, result).await.map_err(|_| Failure::Stall)??
    };
    if !found.found {
        return Err(if role == Role::Picture { Failure::NoSuchStream } else { Failure::NoAudio });
    }
    Ok((found, repositionable))
}
impl Acquisition {
    /// Open once without resolver retries. Probe retains its input in the returned context.
    pub async fn open<T, F: Future<Output = Result<Probe<T>>>>(
        &self,
        position: f64,
        cancel: &CancellationToken,
        mut probe: impl FnMut(ByteSource, Role) -> F,
    ) -> Result<Pair<T>> {
        let group = Arc::<Group>::default();
        let target = if self.live { 0. } else { position.max(0.) };
        let open = async {
            let mut primary = ByteSource::new(self.primary.positioned(target), &self.requests, cancel)?;
            primary.group = group.clone();
            let http = primary.http.clone();
            let (picture, mut repositionable) = discover(primary, Role::Picture, &mut probe).await?;
            let audio = if let Some(input) = self.audio.as_ref().filter(|i| !i.same(&self.primary)) {
                let mut sound = ByteSource::new(input.positioned(target), &self.requests, cancel)?;
                sound.group = group.clone();
                sound.http.share_cookies(&http);
                let (audio, can_seek) = discover(sound, Role::Sound, &mut probe).await?;
                repositionable &= can_seek;
                Some(audio)
            } else {
                None
            };
            if let Some(&e) = group.failure.get() {
                return Err(e);
            }
            Ok(Pair {
                acquisition: self.clone(),
                origins: origins(picture.start, audio.as_ref().map(|p| p.start)),
                picture: picture.context,
                sound: audio.map(|p| p.context),
                target,
                group,
                repositionable,
            })
        };
        tokio::select! {biased; ()=cancel.cancelled()=>Err(Failure::Cancelled), result=open=>result}
    }
}
/// Default starts fresh. A pair can supply a seek or recovery plan.
#[derive(Default)]
pub struct Plan {
    reuse: Option<Acquisition>,
    position: f64,
}
/// Failure before playback, with the last known safe resource identifier.
#[derive(Debug)]
pub struct Unavailable {
    /// None before the first successful lookup.
    pub id: Option<String>,
    /// Sanitized reason.
    pub cause: Failure,
}
impl std::fmt::Display for Unavailable {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        write!(f, "source unavailable ({})", self.cause)
    }
}
impl std::error::Error for Unavailable {}
/// A controller for one playback lifetime. New acquisitions supersede earlier ones.
#[derive(Default)]
pub struct Session(Mutex<Option<CancellationToken>>);
impl Session {
    /// Resolve, prove and retain both contexts. Return None or NoSuchStream for refusal.
    pub async fn acquire<T, R, P>(
        &self,
        cancel: &CancellationToken,
        plan: Plan,
        mut resolve: impl FnMut() -> R,
        mut probe: impl FnMut(ByteSource, Role) -> P,
    ) -> std::result::Result<Pair<T>, Unavailable>
    where
        R: Future<Output = Result<Option<Acquisition>>>,
        P: Future<Output = Result<Probe<T>>>,
    {
        let run = cancel.child_token();
        if let Some(old) = self.0.lock().unwrap().replace(run.clone()) {
            old.cancel();
        }
        let mut id = None;
        let attempt = async {
            if let Some(old) = plan.reuse
                && let Ok(pair) = old.open(plan.position, &run, &mut probe).await
            {
                return Ok(pair);
            }
            for n in 0..3 {
                if n > 0 {
                    sleep(Duration::from_secs(3)).await;
                }
                let lookup = timeout(Duration::from_secs(60), resolve()).await.unwrap_or(Err(Failure::Stall));
                let result = match lookup {
                    Ok(Some(a)) => {
                        id = Some(a.id.clone());
                        a.open(plan.position, &run, &mut probe).await
                    }
                    Ok(None) => return Err(Failure::NoSuchStream),
                    Err(e) => Err(e),
                };
                match result {
                    Err(Failure::NoSuchStream | Failure::Cancelled) | Ok(_) => return result,
                    Err(_) if n == 2 => return result,
                    Err(_) => (),
                }
            }
            unreachable!()
        };
        let result = tokio::select! {biased; ()=run.cancelled()=>Err(Failure::Cancelled), r=attempt=>r};
        result.map_err(|cause| Unavailable { id, cause })
    }
}
