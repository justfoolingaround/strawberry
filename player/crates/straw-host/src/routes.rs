//! Which encoder and decoder a stream uses.
//!
//! Until the planner exists (it will choose among measured routes), this is a
//! fixed rule: for H.264, the survey's recommended encoder if this FFmpeg has
//! it, otherwise software; other codecs use their software encoder, or NVENC
//! for H.265 when there is an NVIDIA card. Decoding is in software: on the Pi the one H.264
//! block is shared by the encoder and decoder, and software decoding beside
//! the hardware encoder measured best.

use std::path::Path;

use straw_media::Codec;

/// The NVIDIA driver's control device: an FFmpeg built with NVENC says nothing of the card.
const NVIDIA_DEVICE: &str = "/dev/nvidiactl";

fn h265(nvenc: bool) -> &'static str {
    if nvenc { "hevc_nvenc" } else { "libx265" }
}

/// The encoder and decoder choices.
#[derive(Clone, Debug, PartialEq, Eq)]
pub struct Routes {
    h264: String,
    decoder: String,
}

impl Default for Routes {
    fn default() -> Self {
        Self { h264: straw_av::SOFTWARE.into(), decoder: straw_av::SOFTWARE.into() }
    }
}

impl Routes {
    /// From a survey (`straw-player diag survey` or the Python client's
    /// `device.json`); anything missing or unreadable means software.
    #[must_use]
    pub fn from_survey(path: Option<&Path>) -> Self {
        let recommended = path
            .and_then(|p| std::fs::read(p).ok())
            .and_then(|bytes| serde_json::from_slice::<serde_json::Value>(&bytes).ok())
            .and_then(|survey| survey.pointer("/recommendation/encoder")?.as_str().map(str::to_owned));
        let h264 = match recommended {
            Some(name) if straw_av::codec::has_encoder(&name) || name == straw_av::SOFTWARE => name,
            _ => straw_av::SOFTWARE.into(),
        };
        Self { h264, ..Self::default() }
    }

    /// With this H.264 encoder (a test or an operator's override).
    #[must_use]
    pub fn with_h264(mut self, encoder: &str) -> Self {
        encoder.clone_into(&mut self.h264);
        self
    }

    /// The encoder for `codec`.
    #[must_use]
    pub fn encoder(&self, codec: Codec) -> String {
        match codec {
            Codec::H264 | Codec::Opus => self.h264.clone(),
            Codec::H265 => h265(straw_av::codec::has_encoder("hevc_nvenc") && Path::new(NVIDIA_DEVICE).exists()).into(),
            Codec::Vp8 => "libvpx".into(),
            Codec::Vp9 => "libvpx-vp9".into(),
            Codec::Av1 => "libsvtav1".into(),
        }
    }

    /// The decoder.
    #[must_use]
    pub fn decoder(&self) -> &str {
        &self.decoder
    }

    /// Codecs this FFmpeg can encode, as the protocol names them.
    #[must_use]
    pub fn encodable() -> Vec<String> {
        [("libx264", "H264"), ("libx265", "H265"), ("libvpx", "VP8"), ("libvpx-vp9", "VP9"), ("libsvtav1", "AV1")]
            .into_iter()
            .filter(|(encoder, _)| straw_av::codec::has_encoder(encoder))
            .map(|(_, name)| name.to_owned())
            .collect()
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn no_survey_or_an_unusable_one_means_software() {
        assert_eq!(Routes::from_survey(None), Routes::default());
        let dir = tempfile::tempdir().unwrap();
        let path = dir.path().join("device.json");
        std::fs::write(&path, r#"{"recommendation": {"encoder": "h264_nonesuch"}}"#).unwrap();
        assert_eq!(Routes::from_survey(Some(&path)).encoder(Codec::H264), "software");
        std::fs::write(&path, "not json").unwrap();
        assert_eq!(Routes::from_survey(Some(&path)), Routes::default());
    }

    #[test]
    fn h265_uses_nvenc_only_where_there_is_a_card() {
        assert_eq!(h265(true), "hevc_nvenc");
        assert_eq!(h265(false), "libx265");
        if !Path::new(NVIDIA_DEVICE).exists() {
            assert_eq!(Routes::default().encoder(Codec::H265), "libx265", "whatever FFmpeg was built with");
        }
    }

    #[test]
    fn a_survey_s_encoder_is_used_when_this_ffmpeg_has_it() {
        let dir = tempfile::tempdir().unwrap();
        let path = dir.path().join("device.json");
        std::fs::write(&path, r#"{"recommendation": {"encoder": "libx264"}}"#).unwrap();
        assert_eq!(Routes::from_survey(Some(&path)).encoder(Codec::H264), "libx264");
        assert_eq!(Routes::from_survey(Some(&path)).encoder(Codec::Vp8), "libvpx");
    }
}
