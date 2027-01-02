use crate::{Codec, Rational, Size};
use serde::Serialize;
use std::collections::BTreeMap;

/// Encoder selection inputs. Zero bitrate means unspecified.
#[derive(Clone, Copy, Debug, Serialize)]
pub struct Request<'a> {
    /// Requested video family.
    pub codec: Codec,

    /// Output raster.
    pub size: Size,

    /// Source tick period.
    pub time_base: Rational,

    /// Presentation rate.
    pub fps: u32,

    /// Target bits per second.
    pub bitrate: u32,

    /// Optional ceiling, zero for automatic.
    pub maximum: u32,

    /// Available logical processors.
    pub cpus: u32,

    /// Explicit preset.
    pub preset: Option<u32>,

    /// Explicit quality.
    pub crf: Option<u32>,

    /// Quality profile, empty for balanced.
    pub quality: &'a str,
}

impl Request<'_> {
    /// Balanced 30 FPS with unspecified bitrate and one available CPU by default.
    #[must_use]
    pub fn new(codec: Codec, size: Size, time_base: Rational) -> Self {
        Self {
            codec,
            size,
            time_base,
            fps: 30,
            bitrate: 0,
            maximum: 0,
            cpus: 1,
            preset: None,
            crf: None,
            quality: "balanced",
        }
    }
}

/// Versioned encoder setup. Unset context fields are left to the backend.
#[derive(Debug, Serialize)]
pub struct Recipe<'a> {
    /// Recipe revision.
    pub version: &'static str,

    /// Original request, retained for software recovery.
    pub request: Request<'a>,

    /// Selected encoder, including external prefix.
    pub encoder: String,

    /// Rate declared to encoder.
    pub declared_fps: u32,

    /// Keyframe interval.
    pub gop: u32,

    /// Thread cap.
    pub threads: Option<u32>,

    /// Input pixel format.
    pub format: &'static str,

    /// Context profile.
    pub profile: Option<&'static str>,

    /// Context B-frame limit.
    pub max_b_frames: Option<u32>,

    /// Context bitrate.
    pub bitrate: Option<u64>,

    /// Peak bitrate.
    pub peak: Option<u64>,

    /// VBV size in bits.
    pub buffer_bits: Option<u64>,

    /// Private options.
    pub options: BTreeMap<&'static str, String>,

    /// Required output bitstream filter.
    pub filter: Option<String>,

    /// External process arguments when applicable.
    pub args: Vec<String>,
}
impl Recipe<'_> {
    fn put(&mut self, pairs: &[(&'static str, &str)]) {
        self.options.extend(pairs.iter().map(|&(k, v)| (k, v.to_owned())));
    }
    fn software(&mut self) {
        let r = self.request;
        let kbps = if r.bitrate == 0 { 8000 } else { (r.bitrate / 1000).max(1) };
        let window = 2000u32.checked_div(r.fps).unwrap_or(0);
        let half = (window / 2).max(1);
        let buffer_kb = (u64::from(kbps) * u64::from(window) / 1000).max(1);
        let gop = self.gop;
        self.threads = Some(r.cpus.clamp(1, 8));
        match r.codec {
            Codec::H264 => {
                self.put(&[
                    ("profile:v", "baseline"),
                    ("bf", "0"),
                    ("forced-idr", "1"),
                    ("preset", "veryfast"),
                    ("tune", "zerolatency"),
                    ("b", "0"),
                    ("crf", "23"),
                ]);
                self.options.insert(
                    "x264-params",
                    format!(
                        "vbv-maxrate={kbps}:vbv-bufsize={buffer_kb}:keyint={gop}:min-keyint={gop}:\
                     scenecut=0:nal-hrd=cbr:sliced-threads=0"
                    ),
                );
            }
            Codec::H265 => {
                self.put(&[
                    ("bf", "0"),
                    ("preset", "ultrafast"),
                    ("tune", "zerolatency"),
                    ("x265-params", "aud=1:repeat-headers=1:bframes=0:scenecut=0"),
                ]);
                if r.bitrate > 0 && r.crf.is_none() {
                    self.bitrate = Some(r.bitrate.into());
                    if r.maximum > 0 {
                        self.peak = Some(r.maximum.into());
                        self.buffer_bits = Some(buffer(r));
                    }
                }
            }
            Codec::Vp8 | Codec::Vp9 => {
                self.put(&[
                    ("deadline", "realtime"),
                    ("cpu-used", "8"),
                    ("auto-alt-ref", "0"),
                    ("lag-in-frames", "0"),
                    ("error-resilient", "1"),
                    ("b", "0"),
                    ("cq-level", "30"),
                    ("rc_max_quantizer", "40"),
                    ("kf_max_q", "40"),
                ]);
                for (key, v) in [
                    ("rc_buf_sz", window),
                    ("rc_buf_initial_sz", window),
                    ("rc_buf_optimal_sz", half),
                    ("kf_min_dist", gop),
                    ("kf_max_dist", gop),
                ] {
                    self.options.insert(key, v.to_string());
                }
                if r.codec == Codec::Vp9 {
                    self.put(&[("profile:v", "0"), ("row-mt", "1")]);
                }
            }
            Codec::Av1 => {
                self.put(&[("preset", "12"), ("crf", "35")]);
                self.options.insert(
                    "svtav1-params",
                    format!("pred-struct=1:buf-sz={window}:buf-initial-sz={window}:buf-optimal-sz={half}:keyint={gop}:scenecut=0"),
                );
            }
            Codec::Opus => unreachable!(),
        }
        if let Some(p) = r.preset {
            self.options.insert("preset", p.to_string());
        }
        if let Some(c) = r.crf {
            self.options.insert("crf", c.to_string());
        }
        self.overrides(kbps);
    }
    fn overrides(&mut self, k: u32) {
        let r = self.request;
        let (key, value, crf) = match (r.codec, r.quality) {
            (Codec::H264, "high") => ("preset", "medium", "20"),
            (Codec::H264, "fast") => ("preset", "superfast", "28"),
            (Codec::H265, "high") => ("preset", "faster", "20"),
            (Codec::H265, "fast") => ("preset", "ultrafast", "30"),
            (Codec::Vp8, "high" | "fast" | "" | "balanced") => {
                self.options.insert("b", (k * 1000).to_string());
                match r.quality {
                    "high" => ("cpu-used", "8", "20"),
                    "fast" => ("cpu-used", "16", "40"),
                    _ => ("cpu-used", "12", "30"),
                }
            }
            (Codec::Vp9, "high") => ("cpu-used", "5", "24"),
            (Codec::Vp9, "fast") => ("cpu-used", "8", "36"),
            (Codec::Av1, "high") => ("preset", "8", "28"),
            (Codec::Av1, "fast") => ("preset", "12", "42"),
            _ => return,
        };
        self.put(&[(key, value), ("crf", crf)]);
    }
    fn hardware(&mut self, name: &str) {
        let r = self.request;
        let f = r.fps;
        self.encoder = name.into();
        self.gop = f.max(1);
        self.max_b_frames = Some(0);
        if name == "h264_v4l2m2m" {
            if u64::from(r.size.0) * u64::from(r.size.1) > 1280 * 720 {
                self.declared_fps = f.min(30);
            }
            self.bitrate = Some(u64::from(r.bitrate) * u64::from(self.declared_fps) / u64::from(f.max(1)));
            self.profile = Some("Constrained Baseline");
            self.put(&[("num_capture_buffers", "32")]);
            if f > self.declared_fps {
                self.filter = Some(format!("h264_metadata=level=4.2:tick_rate={}", 2 * u64::from(f)));
            }
            return;
        }
        self.bitrate = Some(r.bitrate.into());
        self.peak = Some(if r.maximum > 0 { r.maximum.into() } else { (f64::from(r.bitrate) * 1.4) as u64 });
        self.buffer_bits = Some(buffer(r));
        if name.ends_with("nvenc") {
            self.put(&[
                ("preset", "p4"),
                ("tune", "ll"),
                ("rc", "cbr"),
                ("zerolatency", "1"),
                ("forced-idr", "1"),
                ("delay", "0"),
                ("profile", "baseline"),
            ]);
        } else {
            self.format = "nv12";
            self.put(&[
                ("preset", "veryfast"),
                ("look_ahead", "0"),
                ("async_depth", "1"),
                ("forced_idr", "1"),
                ("profile", "baseline"),
            ]);
        }
        if let Some(device) = name.strip_prefix("ffmpeg:") {
            let (width, height) = r.size;
            let b = r.bitrate;
            let peak = self.peak.unwrap();
            let v = buffer(r);
            let tuned = if device == "h264_qsv" {
                "-vf format=nv12 -preset veryfast -look_ahead 0 -async_depth 1"
            } else {
                "-preset p4 -tune ll -rc cbr -zerolatency 1 -forced-idr 1 -delay 0"
            };
            self.format = "yuv420p";
            self.options.clear();
            self.filter = Some("h264_metadata=aud=insert".into());
            self.args = format!(
                "-hide_banner -nostdin -loglevel error -f rawvideo -pix_fmt yuv420p -s {width}x{height} \
                 -r {f} -i pipe:0 -an -c:v {device} -g {f} -bf 0 -b:v {b} -maxrate {peak} -bufsize {v} \
                 {tuned} -profile:v baseline -bsf:v h264_metadata=aud=insert -flush_packets 1 -f h264 pipe:1"
            )
            .split_whitespace()
            .map(str::to_owned)
            .collect();
        }
    }
}
fn buffer(r: Request<'_>) -> u64 {
    (u64::from(r.bitrate) * 2 / u64::from(r.fps.max(1))).max(1)
}

/// Select a video setup. Call with software after a failed open. Opus has a separate audio setup.
#[must_use]
pub fn recipe<'a>(name: &str, r: Request<'a>) -> Option<Recipe<'a>> {
    let encoder = match r.codec {
        Codec::H264 => "libx264",
        Codec::H265 => "libx265",
        Codec::Vp8 => "libvpx",
        Codec::Vp9 => "libvpx-vp9",
        Codec::Av1 => "libsvtav1",
        Codec::Opus => return None,
    };
    let mut result = Recipe {
        version: "1",
        request: r,
        encoder: encoder.into(),
        declared_fps: r.fps,
        gop: if r.fps == 0 { 60 } else { r.fps },
        threads: None,
        format: "yuv420p",
        profile: None,
        max_b_frames: None,
        bitrate: None,
        peak: None,
        buffer_bits: None,
        options: BTreeMap::new(),
        filter: None,
        args: vec![],
    };
    if r.codec == Codec::H264
        && r.bitrate > 0
        && matches!(name, "h264_v4l2m2m" | "h264_nvenc" | "h264_qsv" | "ffmpeg:h264_nvenc" | "ffmpeg:h264_qsv")
    {
        result.hardware(name);
    } else {
        result.software();
    }
    Some(result)
}
