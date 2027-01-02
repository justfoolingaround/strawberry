//! What a client asks the node to play, and what the node reports back about it.

use std::fmt;

use schemars::JsonSchema;
use serde::{Deserialize, Serialize};

use crate::redact::{HeadersShown, UrlShown};

/// Whether a track is timed media or a still image (slates).
#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize, Deserialize, JsonSchema)]
#[serde(rename_all = "lowercase")]
pub enum TrackKind {
    /// Audio and/or video with a timeline.
    Media,
    /// A still picture, shown until replaced (or looped).
    Image,
}

/// Live latency target: how close to the live edge to play.
#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize, Deserialize, JsonSchema)]
#[serde(rename_all = "lowercase")]
pub enum Latency {
    /// Buffer generously; the default for non-live media.
    Relaxed,
    /// Stay at the live edge; the default for live media.
    Edge,
}

/// Subtitle file format.
#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize, Deserialize, JsonSchema)]
#[serde(rename_all = "lowercase")]
pub enum SubtitleFormat {
    /// Advanced SubStation Alpha, or SSA.
    Ass,
    /// SubRip.
    Srt,
    /// WebVTT.
    Vtt,
    /// YouTube's timed text, version 3.
    Srv3,
}

/// Subtitles drawn into the video: a file (`data` and its `format`), or a text subtitle
/// `stream` of the media itself. Exactly one of the two.
#[derive(Clone, PartialEq, Serialize, Deserialize, JsonSchema)]
#[serde(rename_all = "camelCase", deny_unknown_fields)]
pub struct Subtitles {
    /// The file's bytes in base64, whatever encoding its text is in; never logged.
    #[serde(default)]
    pub data: Option<String>,
    /// The file's format.
    #[serde(default)]
    pub format: Option<SubtitleFormat>,
    /// A subtitle stream's index in the media, as a probe lists them.
    #[serde(default)]
    pub stream: Option<u32>,
    /// Seconds added to every line.
    #[serde(default)]
    pub offset: f64,
}

impl fmt::Debug for Subtitles {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        f.debug_struct("Subtitles")
            .field("data", &self.data.as_ref().map(String::len))
            .field("format", &self.format)
            .field("stream", &self.stream)
            .field("offset", &self.offset)
            .finish()
    }
}

fn yes() -> bool {
    true
}

/// A request to play something (`track`, and `stall` slates, in a session update).
#[derive(Clone, PartialEq, Serialize, Deserialize, JsonSchema)]
#[serde(rename_all = "camelCase", deny_unknown_fields)]
pub struct TrackRequest {
    /// Media or image.
    pub kind: TrackKind,
    /// The client's id for this track, echoed in [`TrackInfo`].
    pub id: String,
    /// Display title.
    #[serde(default)]
    pub title: Option<String>,
    /// http(s) URL or absolute local path; never echoed back, logged only as scheme + host.
    pub url: String,
    /// HTTP headers for `url`, as `[name, value]` pairs; never logged.
    #[serde(default)]
    pub headers: Vec<(String, String)>,
    /// A separate audio track, if the media's audio lives elsewhere.
    #[serde(default)]
    pub audio_url: Option<String>,
    /// HTTP headers for `audioUrl`; never logged.
    #[serde(default)]
    pub audio_headers: Vec<(String, String)>,
    /// Where to start, in seconds.
    #[serde(default)]
    pub start: f64,
    /// Whether the source is a live stream.
    #[serde(default)]
    pub live: bool,
    /// Live latency target; `None` means the default ([`TrackRequest::latency`]).
    #[serde(default)]
    pub latency: Option<Latency>,
    /// Image: loop forever (slates). Media: restart at the end.
    #[serde(default, rename = "loop")]
    pub looping: bool,
    /// Whether to send audio.
    #[serde(default = "yes")]
    pub audio: bool,
    /// Subtitles to draw. If they cannot be, the track plays without them and a
    /// `SubtitlesFailedEvent` says why.
    #[serde(default)]
    pub subtitles: Option<Subtitles>,
    /// Echoed in `ResourceReleasedEvent` once the player stops reading this track.
    #[serde(default)]
    pub resource_id: Option<String>,
}

impl TrackRequest {
    /// The effective latency: as requested, else `edge` for live and `relaxed` otherwise.
    #[must_use]
    pub fn latency(&self) -> Latency {
        self.latency.unwrap_or(if self.live { Latency::Edge } else { Latency::Relaxed })
    }

    /// The [`TrackInfo`] the node reports for this request.
    #[must_use]
    pub fn info(&self, duration: Option<f64>) -> TrackInfo {
        TrackInfo { id: self.id.clone(), title: self.title.clone(), live: self.live, duration }
    }
}

impl fmt::Debug for TrackRequest {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        f.debug_struct("TrackRequest")
            .field("kind", &self.kind)
            .field("id", &self.id)
            .field("title", &self.title)
            .field("url", &UrlShown(&self.url))
            .field("headers", &HeadersShown(self.headers.len()))
            .field("audio_url", &self.audio_url.as_deref().map(UrlShown))
            .field("audio_headers", &HeadersShown(self.audio_headers.len()))
            .field("start", &self.start)
            .field("live", &self.live)
            .field("latency", &self.latency)
            .field("loop", &self.looping)
            .field("audio", &self.audio)
            .field("subtitles", &self.subtitles)
            .field("resource_id", &self.resource_id)
            .finish()
    }
}

/// What the node reports about a track: never its URL.
#[derive(Debug, Clone, PartialEq, Serialize, Deserialize, JsonSchema)]
#[serde(rename_all = "camelCase")]
pub struct TrackInfo {
    /// The client's id from the [`TrackRequest`].
    pub id: String,
    /// Display title.
    #[schemars(required)]
    pub title: Option<String>,
    /// Whether the source is live.
    pub live: bool,
    /// Length in seconds, `None` if unknown or live.
    #[schemars(required)]
    pub duration: Option<f64>,
}
