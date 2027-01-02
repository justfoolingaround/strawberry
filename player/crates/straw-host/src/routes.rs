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
use straw_protocol::Plan;

/// The NVIDIA driver's control device: an FFmpeg built with NVENC says nothing of the card.
const NVIDIA_DEVICE: &str = "/dev/nvidiactl";

fn h265(nvenc: bool) -> &'static str {
    if nvenc { "hevc_nvenc" } else { "libx265" }
}

/// What the survey measured of a whole stream: decoding, fitting and encoding at once.
#[derive(Clone, Debug, PartialEq)]
struct Measured {
    encoder: String,
    decoder: String,
    /// Pixels a second it was to carry, and how many times over it did.
    pixels: f64,
    realtime: f64,
}

/// The encoder and decoder choices, and what they were measured to carry.
#[derive(Clone, Debug, PartialEq)]
pub struct Routes {
    h264: String,
    decoder: String,
    measured: Vec<Measured>,
}

/// Pixels a second.
fn pixels(width: f64, height: f64, fps: f64) -> f64 {
    width * height * fps
}

/// The whole-stream probes of a survey that worked.
fn measured(survey: &serde_json::Value) -> Vec<Measured> {
    let probe = |result: &serde_json::Value| {
        let job = result.get("job")?;
        let number = |of: &serde_json::Value, name: &str| of.get(name)?.as_f64().filter(|n| *n > 0.0);
        let name = |name: &str| job.get(name)?.as_str().map(|n| n.trim_start_matches("ffmpeg:").to_owned());
        if result.get("status")?.as_str()? != "ok" || job.get("kind")?.as_str()? != "pipeline" {
            return None;
        }
        Some(Measured {
            encoder: name("encoder")?,
            decoder: name("decoder")?,
            pixels: pixels(number(job, "width")?, number(job, "height")?, number(job, "fps")?),
            realtime: number(result, "realtime")?,
        })
    };
    survey.get("results").and_then(|r| r.as_array()).into_iter().flatten().filter_map(probe).collect()
}

impl Default for Routes {
    fn default() -> Self {
        Self { h264: straw_av::SOFTWARE.into(), decoder: straw_av::SOFTWARE.into(), measured: Vec::new() }
    }
}

impl Routes {
    /// From a survey (`straw-player diag survey` or the Python client's
    /// `device.json`); anything missing or unreadable means software.
    #[must_use]
    pub fn from_survey(path: Option<&Path>) -> Self {
        let survey = path
            .and_then(|p| std::fs::read(p).ok())
            .and_then(|bytes| serde_json::from_slice::<serde_json::Value>(&bytes).ok())
            .unwrap_or_default();
        let recommended = survey.pointer("/recommendation/encoder").and_then(|e| e.as_str()).map(str::to_owned);
        let h264 = match recommended {
            Some(name) if straw_av::codec::has_encoder(&name) || name == straw_av::SOFTWARE => name,
            _ => straw_av::SOFTWARE.into(),
        };
        Self { h264, measured: measured(&survey), ..Self::default() }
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

    /// The share of the machine a stream of `codec` shaped by `plan` needs, from the nearest
    /// size that was measured; the worst result there, as sources differ. None: not measured.
    #[must_use]
    pub fn cost(&self, codec: Codec, plan: Plan) -> Option<f64> {
        let encoder = self.encoder(codec);
        let encoder = encoder.trim_start_matches("ffmpeg:");
        let wanted = pixels(plan.width.into(), plan.height.into(), plan.fps.into());
        let distance = |m: &Measured| (wanted / m.pixels).ln().abs();
        self.measured
            .iter()
            .filter(|m| m.encoder == encoder && m.decoder == self.decoder)
            .min_by(|a, b| distance(a).total_cmp(&distance(b)).then(a.realtime.total_cmp(&b.realtime)))
            .map(|m| wanted / (m.pixels * m.realtime))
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

    #[test]
    fn a_stream_costs_what_the_nearest_measured_one_does() {
        let probe = |encoder: &str, decoder: &str, height: u32, fps: u32, realtime: f64, status: &str| {
            serde_json::json!({"status": status, "realtime": realtime, "job": {"kind": "pipeline", "encoder": encoder,
                "decoder": decoder, "width": height * 16 / 9, "height": height, "fps": fps}})
        };
        let survey = serde_json::json!({"recommendation": {"encoder": "libx264"}, "results": [
            probe("libx264", "software", 720, 60, 2.0, "ok"),
            probe("libx264", "software", 720, 60, 1.0, "ok"),
            probe("libx264", "software", 1080, 60, 0.9, "ok"),
            probe("libx264", "software", 1080, 60, 0.1, "failed"),
            probe("libx264", "h264_v4l2m2m", 720, 60, 0.1, "ok"),
            probe("h264_nvenc", "software", 720, 60, 0.1, "ok"),
            {"status": "ok", "job": {"kind": "fixture"}},
        ]});
        let dir = tempfile::tempdir().unwrap();
        let path = dir.path().join("device.json");
        std::fs::write(&path, survey.to_string()).unwrap();
        let routes = Routes::from_survey(Some(&path));
        let cost =
            |codec, height: u32, fps| routes.cost(codec, Plan { width: height * 16 / 9, height, fps, bitrate: 1 });
        let near = |cost: Option<f64>, wanted: f64| (cost.unwrap() - wanted).abs() < 1e-6;
        assert!(near(cost(Codec::H264, 720, 60), 1.0), "the worst of the two");
        assert!(near(cost(Codec::H264, 720, 30), 0.5), "half the pictures, half the work");
        assert!(near(cost(Codec::H264, 1080, 60), 1.0 / 0.9));
        assert_eq!(cost(Codec::Vp9, 720, 30), None, "never measured");
        assert_eq!(Routes::default().cost(Codec::H264, Plan { width: 2, height: 2, fps: 1, bitrate: 1 }), None);
    }
}
