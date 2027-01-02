//! What to play and how to send it.

use straw_media::Codec;

use crate::captions::Subtitles;

/// A source to play (its flags are the protocol's track request).
#[allow(clippy::struct_excessive_bools)]
#[derive(Clone, Debug, Default)]
pub struct TrackSpec {
    /// The client's id for it.
    pub id: String,
    /// A file path or a network address (never logged in full).
    pub url: String,
    /// HTTP headers for `url` (never logged).
    pub headers: Vec<(String, String)>,
    /// A separate audio source, if the media has its own.
    pub audio_url: Option<String>,
    /// HTTP headers for `audio_url`.
    pub audio_headers: Vec<(String, String)>,
    /// Where to start, in seconds.
    pub start: f64,
    /// A live source: read at its own pace, no seeking, a short queue.
    pub live: bool,
    /// A still picture shown until replaced (slates).
    pub image: bool,
    /// Start again at the end.
    pub looped: bool,
    /// Whether to send audio.
    pub audio: bool,
    /// The subtitles drawn into the pictures.
    pub subtitles: Option<Subtitles>,
}

impl TrackSpec {
    /// Scheme and host only, for logs.
    #[must_use]
    pub fn redacted(&self) -> String {
        redact(&self.url)
    }
}

/// An address cut to its scheme and host (a local path to its file name).
#[must_use]
pub fn redact(url: &str) -> String {
    match url.split_once("://") {
        Some((scheme, rest)) => {
            let authority = rest.split(['/', '?', '#']).next().unwrap_or("");
            format!("{scheme}://{}", authority.rsplit('@').next().unwrap_or(""))
        }
        None => std::path::Path::new(url).file_name().map_or_else(String::new, |n| n.to_string_lossy().into_owned()),
    }
}

/// How the stream is encoded: the route the planner chose, and its size.
#[derive(Clone, Debug)]
pub struct Output {
    /// The codec on the wire.
    pub codec: Codec,
    /// The encoder, by straw-av name (`software`, `h264_v4l2m2m`, ...).
    pub encoder: String,
    /// The decoder, by straw-av name.
    pub decoder: String,
    /// Picture width.
    pub width: i32,
    /// Picture height.
    pub height: i32,
    /// Pictures per second.
    pub fps: i32,
    /// Bits per second.
    pub bitrate: i64,
    /// Whether video is sent at all (voice-only players send audio alone).
    pub video: bool,
}

/// straw-av's codec for ours.
#[must_use]
pub fn av_codec(codec: Codec) -> Option<straw_av::codec::Codec> {
    use straw_av::codec::Codec as Av;
    match codec {
        Codec::H264 => Some(Av::H264),
        Codec::H265 => Some(Av::H265),
        Codec::Vp8 => Some(Av::Vp8),
        Codec::Vp9 => Some(Av::Vp9),
        Codec::Av1 => Some(Av::Av1),
        Codec::Opus => None,
    }
}

#[cfg(test)]
mod tests {
    use super::redact;

    #[test]
    fn addresses_lose_their_path_query_and_credentials_in_logs() {
        assert_eq!(redact("https://cdn.example.test/v/abc.m3u8?sig=secret"), "https://cdn.example.test");
        assert_eq!(redact("/home/someone/videos/film.mkv"), "film.mkv");
        assert_eq!(redact("http://user:pass@host.test:8080/x"), "http://host.test:8080");
    }
}
