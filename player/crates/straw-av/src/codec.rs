//! The five video codecs Discord takes, and how each encoder is set up for a
//! low-latency stream without B-frames.
//!
//! Mirrors the Python client's `core/media/accel/encoders.py` and
//! `core/media/codecs/specs.py` (its balanced profile), so a survey measures what
//! a stream will run. Hardware setups beyond H.264 are new here.

use crate::SOFTWARE;
use crate::frame::PixelFormat;

/// The Raspberry Pi's VideoCore H.264 block, through V4L2 memory-to-memory.
pub const V4L2_H264: &str = "h264_v4l2m2m";
/// NVIDIA's H.264 encoder.
pub const NVENC_H264: &str = "h264_nvenc";
/// Intel Quick Sync's H.264 encoder.
pub const QSV_H264: &str = "h264_qsv";
/// NVIDIA's H.264 decoder.
pub const CUVID_H264: &str = "h264_cuvid";
/// The software H.264 encoder.
pub const X264: &str = "libx264";

/// The in-process hardware encoders that can be set up.
pub const HARDWARE_ENCODERS: [&str; 3] = [V4L2_H264, NVENC_H264, QSV_H264];
/// The in-process hardware decoders that can be set up.
pub const HARDWARE_DECODERS: [&str; 2] = [V4L2_H264, CUVID_H264];

/// A video codec Discord takes.
#[derive(Clone, Copy, Debug, PartialEq, Eq, Hash)]
pub enum Codec {
    /// H.264, which every client decodes.
    H264,
    /// H.265 (HEVC).
    H265,
    /// VP8.
    Vp8,
    /// VP9.
    Vp9,
    /// AV1.
    Av1,
}

impl Codec {
    /// Every codec, in the order they are surveyed.
    pub const ALL: [Self; 5] = [Self::H264, Self::H265, Self::Vp8, Self::Vp9, Self::Av1];

    /// Discord's name for it, as the Python client's codec table has it.
    #[must_use]
    pub fn name(self) -> &'static str {
        match self {
            Self::H264 => "H264",
            Self::H265 => "H265",
            Self::Vp8 => "VP8",
            Self::Vp9 => "VP9",
            Self::Av1 => "AV1",
        }
    }

    /// FFmpeg's codec family name.
    #[must_use]
    pub fn family(self) -> &'static str {
        match self {
            Self::H264 => "h264",
            Self::H265 => "hevc",
            Self::Vp8 => "vp8",
            Self::Vp9 => "vp9",
            Self::Av1 => "av1",
        }
    }

    /// The software encoder.
    #[must_use]
    pub fn software_encoder(self) -> &'static str {
        match self {
            Self::H264 => X264,
            Self::H265 => "libx265",
            Self::Vp8 => "libvpx",
            Self::Vp9 => "libvpx-vp9",
            Self::Av1 => "libsvtav1",
        }
    }

    /// Hardware encoders worth trying, in order.
    #[must_use]
    pub fn hardware_encoders(self) -> &'static [&'static str] {
        match self {
            Self::H264 => &HARDWARE_ENCODERS,
            Self::H265 => &["hevc_nvenc", "hevc_qsv"],
            Self::Vp8 => &[],
            Self::Vp9 => &["vp9_qsv"],
            Self::Av1 => &["av1_nvenc", "av1_qsv"],
        }
    }

    /// Hardware decoders worth trying, in order.
    #[must_use]
    pub fn hardware_decoders(self) -> &'static [&'static str] {
        match self {
            Self::H264 => &HARDWARE_DECODERS,
            Self::H265 => &["hevc_cuvid", "hevc_qsv"],
            Self::Vp8 => &["vp8_cuvid"],
            Self::Vp9 => &["vp9_cuvid", "vp9_qsv"],
            Self::Av1 => &["av1_cuvid", "av1_qsv"],
        }
    }

    /// The software decoder to name, where FFmpeg's default for the codec is not
    /// one (its own AV1 decoder only drives hardware).
    #[must_use]
    pub fn software_decoder(self) -> Option<&'static str> {
        (self == Self::Av1).then_some("libdav1d")
    }

    /// Ours for FFmpeg's codec id, if it is one of the five.
    #[must_use]
    pub(crate) fn of_id(id: rsmpeg::ffi::AVCodecID) -> Option<Self> {
        use rsmpeg::ffi;
        match id {
            ffi::AV_CODEC_ID_H264 => Some(Self::H264),
            ffi::AV_CODEC_ID_HEVC => Some(Self::H265),
            ffi::AV_CODEC_ID_VP8 => Some(Self::Vp8),
            ffi::AV_CODEC_ID_VP9 => Some(Self::Vp9),
            ffi::AV_CODEC_ID_AV1 => Some(Self::Av1),
            _ => None,
        }
    }

    /// The codec an encoder, by FFmpeg name, makes.
    #[must_use]
    pub fn of_encoder(name: &str) -> Option<Self> {
        if name == SOFTWARE {
            return Some(Self::H264);
        }
        Self::ALL.into_iter().find(|c| c.software_encoder() == name || c.hardware_encoders().contains(&name))
    }

    /// The codec a decoder reads, if it is one named here.
    #[must_use]
    pub fn of_decoder(name: &str) -> Option<Self> {
        Self::ALL.into_iter().find(|c| c.software_decoder() == Some(name) || c.hardware_decoders().contains(&name))
    }
}

/// The NVENC options every codec shares: low latency, constant rate, no B-frames.
fn nvenc_options(bitrate: i64) -> Vec<(&'static str, String)> {
    vec![
        ("preset", "p4".into()),
        ("tune", "ll".into()),
        ("rc", "cbr".into()),
        ("zerolatency", "1".into()),
        ("forced-idr", "1".into()),
        ("delay", "0".into()),
        ("maxrate", bitrate.to_string()),
        ("bufsize", bitrate.to_string()),
    ]
}

/// The Quick Sync options every codec shares.
fn qsv_options() -> Vec<(&'static str, String)> {
    vec![
        ("preset", "veryfast".into()),
        ("look_ahead", "0".into()),
        ("async_depth", "1".into()),
        ("forced_idr", "1".into()),
    ]
}

/// libvpx's rate control for a real-time stream, as the Python client sets it.
fn vpx_options(cpu_used: &str, buffer_ms: i64, keyint: i32) -> Vec<(&'static str, String)> {
    vec![
        ("deadline", "realtime".into()),
        ("cpu-used", cpu_used.into()),
        ("auto-alt-ref", "0".into()),
        ("lag-in-frames", "0".into()),
        ("error-resilient", "1".into()),
        ("crf", "30".into()),
        ("rc_buf_sz", buffer_ms.to_string()),
        ("rc_buf_initial_sz", buffer_ms.to_string()),
        ("rc_buf_optimal_sz", (buffer_ms / 2).to_string()),
        ("max-intra-rate", "0".into()),
        ("kf_min_dist", keyint.to_string()),
        ("kf_max_dist", keyint.to_string()),
    ]
}

/// Encoder capture buffers; the default 4-8 loses pictures when the reader is late.
pub const V4L2_ENCODE_BUFFERS: u32 = 32;
/// Decoder capture buffers: frames held beyond the pool stall the decoder.
pub const V4L2_DECODE_BUFFERS: u32 = 24;
/// Above this size the VideoCore encoder refuses any declared rate over 30 fps.
pub const V4L2_RATE_LIMIT_PIXELS: i32 = 1280 * 720;
/// The rate told to the VideoCore encoder for larger pictures; it keeps up with more.
pub const V4L2_DECLARED_FPS: i32 = 30;
/// The rate-control buffer of the VPx and AV1 software encoders, in milliseconds.
pub const BUFFER_MS: i64 = 1000;
/// `AV_PROFILE_H264_CONSTRAINED_BASELINE`: what every Discord client decodes.
pub const CONSTRAINED_BASELINE: i32 = 0x42 | 0x200;

/// What a stream asks of an encoder.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub struct EncoderRequest {
    /// Picture width.
    pub width: i32,
    /// Picture height.
    pub height: i32,
    /// Pictures per second.
    pub fps: i32,
    /// Target bits per second.
    pub bitrate: i64,
}

/// The settings one encoder needs for `EncoderRequest`.
#[derive(Clone, Debug, PartialEq, Eq)]
pub struct EncoderSetup {
    /// FFmpeg's name for the encoder.
    pub codec: &'static str,
    /// The rate the encoder is told (the VideoCore refuses more at large sizes).
    pub declared_fps: i32,
    /// Bits per second, scaled to the declared rate.
    pub bit_rate: i64,
    /// The software picture layout it takes.
    pub pix_fmt: PixelFormat,
    /// Whether it takes DRM PRIME pictures straight from a V4L2 decoder.
    pub accepts_drm: bool,
    /// Encoder options, as FFmpeg names them.
    pub options: Vec<(&'static str, String)>,
    /// A bitstream filter chain its packets go through, when its own headers
    /// are wrong (the VideoCore signals the declared rate, not the real one).
    pub bitstream_filter: Option<String>,
}

/// The version of these recipes; bump on any change to what an encoder is told.
pub const RECIPES_VERSION: u32 = 2;

/// H.264 levels by the macroblocks per second they allow (Table A-1), up to
/// level 5.2; frame size limits hold for every picture up to 1080p.
const H264_LEVELS: [(&str, i64); 4] = [("4.0", 245_760), ("4.2", 522_240), ("5.1", 983_040), ("5.2", 2_073_600)];

/// The lowest H.264 level (4.0 or above) whose rate limit covers this picture size and rate.
#[must_use]
pub fn h264_level_for(width: i32, height: i32, fps: i32) -> &'static str {
    let macroblocks = i64::from((width + 15) / 16) * i64::from((height + 15) / 16) * i64::from(fps.max(1));
    H264_LEVELS.iter().find(|(_, limit)| macroblocks <= *limit).map_or("5.2", |(level, _)| level)
}

/// The setup for encoder `name` (`software` is libx264), or `None` if unknown.
#[must_use]
pub fn setup(name: &str, request: &EncoderRequest) -> Option<EncoderSetup> {
    let kbps = (request.bitrate / 1000).max(1);
    let keyint = request.fps.max(1);
    let plain = |codec, options| EncoderSetup {
        codec,
        declared_fps: request.fps,
        bit_rate: request.bitrate,
        pix_fmt: PixelFormat::YUV420P,
        accepts_drm: false,
        options,
        bitstream_filter: None,
    };
    match name {
        SOFTWARE | X264 => {
            let params = format!(
                "vbv-maxrate={kbps}:vbv-bufsize={kbps}:keyint={keyint}:min-keyint={keyint}\
                 :scenecut=0:nal-hrd=cbr:sliced-threads=0"
            );
            let mut made = plain(
                X264,
                vec![
                    ("preset", "veryfast".into()),
                    ("tune", "zerolatency".into()),
                    ("profile", "baseline".into()),
                    ("forced-idr", "1".into()),
                    ("crf", "23".into()),
                    ("x264-params", params),
                ],
            );
            made.bit_rate = 0;
            Some(made)
        }
        V4L2_H264 => {
            let mut declared = request.fps;
            if request.width * request.height > V4L2_RATE_LIMIT_PIXELS {
                declared = declared.min(V4L2_DECLARED_FPS);
            }
            let share = f64::from(declared) / f64::from(request.fps.max(1));
            // It signals the declared rate and always level 4.0 (it ignores level
            // requests), so a faster stream is rewritten to say what it is: the VUI
            // tick is half a picture, and the level covers the real rate.
            let bitstream_filter = (declared < request.fps).then(|| {
                let level = h264_level_for(request.width, request.height, request.fps);
                format!("h264_metadata=level={level}:tick_rate={}", 2 * request.fps)
            });
            Some(EncoderSetup {
                codec: V4L2_H264,
                declared_fps: declared,
                bit_rate: (request.bitrate as f64 * share) as i64,
                pix_fmt: PixelFormat::YUV420P,
                accepts_drm: true,
                options: vec![
                    ("num_capture_buffers", V4L2_ENCODE_BUFFERS.to_string()),
                    ("profile", CONSTRAINED_BASELINE.to_string()),
                ],
                bitstream_filter,
            })
        }
        NVENC_H264 => {
            let mut options = nvenc_options(request.bitrate);
            options.insert(6, ("profile", "baseline".into()));
            Some(plain(NVENC_H264, options))
        }
        QSV_H264 => {
            let mut options = qsv_options();
            options.push(("profile", "baseline".into()));
            let mut made = plain(QSV_H264, options);
            made.pix_fmt = PixelFormat::NV12;
            Some(made)
        }
        _ => other_setup(name, request),
    }
}

/// Setups for the codecs beyond H.264.
fn other_setup(name: &str, request: &EncoderRequest) -> Option<EncoderSetup> {
    let keyint = request.fps.max(1);
    let plain = |codec, options| EncoderSetup {
        codec,
        declared_fps: request.fps,
        bit_rate: request.bitrate,
        pix_fmt: PixelFormat::YUV420P,
        accepts_drm: false,
        options,
        bitstream_filter: None,
    };
    // The FFmpeg command line sets this for every encoder; the API leaves libvpx on
    // one thread. The hardware encoders ignore it.
    let plain = |codec, mut options: Vec<(&'static str, String)>| {
        options.push(("threads", "auto".into()));
        plain(codec, options)
    };
    match name {
        "libx265" => {
            let mut made = plain(
                "libx265",
                vec![
                    ("preset", "ultrafast".into()),
                    ("tune", "zerolatency".into()),
                    ("x265-params", format!("aud=1:repeat-headers=1:bframes=0:scenecut=0:keyint={keyint}")),
                ],
            );
            made.options.push(("forced-idr", "1".into()));
            Some(made)
        }
        "libvpx" => Some(plain("libvpx", vpx_options("12", BUFFER_MS, keyint))),
        "libvpx-vp9" => {
            let mut options = vpx_options("8", BUFFER_MS, keyint);
            options.push(("row-mt", "1".into()));
            Some(plain("libvpx-vp9", options))
        }
        "libsvtav1" => {
            let params = format!(
                "pred-struct=1:buf-sz={BUFFER_MS}:buf-initial-sz={BUFFER_MS}:buf-optimal-sz={}\
                 :keyint={keyint}:scenecut=0",
                BUFFER_MS / 2
            );
            let mut made = plain("libsvtav1", vec![("preset", "12".into()), ("svtav1-params", params)]);
            made.bit_rate = 0;
            made.options.push(("crf", "35".into()));
            Some(made)
        }
        "hevc_nvenc" | "av1_nvenc" => {
            let codec = if name == "hevc_nvenc" { "hevc_nvenc" } else { "av1_nvenc" };
            Some(plain(codec, nvenc_options(request.bitrate)))
        }
        "hevc_qsv" | "vp9_qsv" | "av1_qsv" => {
            let codec = match name {
                "hevc_qsv" => "hevc_qsv",
                "vp9_qsv" => "vp9_qsv",
                _ => "av1_qsv",
            };
            let mut made = plain(codec, qsv_options());
            made.pix_fmt = PixelFormat::NV12;
            Some(made)
        }
        _ => None,
    }
}

/// Whether this FFmpeg build has an encoder by this name.
#[must_use]
pub fn has_encoder(name: &str) -> bool {
    std::ffi::CString::new(name).is_ok_and(|n| rsmpeg::avcodec::AVCodec::find_encoder_by_name(&n).is_some())
}

/// Whether this FFmpeg build has a decoder by this name.
#[must_use]
pub fn has_decoder(name: &str) -> bool {
    std::ffi::CString::new(name).is_ok_and(|n| rsmpeg::avcodec::AVCodec::find_decoder_by_name(&n).is_some())
}

#[cfg(test)]
mod tests {
    use super::*;

    fn request(width: i32, height: i32, fps: i32) -> EncoderRequest {
        EncoderRequest { width, height, fps, bitrate: 6_000_000 }
    }

    #[test]
    fn the_videocore_is_told_30_fps_above_720p_with_the_bitrate_per_picture_kept() {
        let big = setup(V4L2_H264, &request(1920, 1080, 60)).unwrap();
        assert_eq!((big.declared_fps, big.bit_rate), (30, 3_000_000));
        let small = setup(V4L2_H264, &request(1280, 720, 60)).unwrap();
        assert_eq!((small.declared_fps, small.bit_rate), (60, 6_000_000));
        assert!(big.accepts_drm);
    }

    #[test]
    fn a_1080p60_videocore_stream_is_rewritten_to_level_4_2_at_its_real_rate() {
        let made = setup(V4L2_H264, &request(1920, 1080, 60)).unwrap();
        assert_eq!(made.bitstream_filter.as_deref(), Some("h264_metadata=level=4.2:tick_rate=120"));
        assert!(setup(V4L2_H264, &request(1280, 720, 60)).unwrap().bitstream_filter.is_none());
        assert!(setup(V4L2_H264, &request(1920, 1080, 30)).unwrap().bitstream_filter.is_none());
    }

    #[test]
    fn levels_follow_macroblocks_per_second() {
        assert_eq!(h264_level_for(1920, 1080, 30), "4.0");
        assert_eq!(h264_level_for(1920, 1080, 60), "4.2");
        assert_eq!(h264_level_for(1280, 720, 60), "4.0");
        assert_eq!(h264_level_for(2560, 1440, 60), "5.1");
        assert_eq!(h264_level_for(3840, 2160, 60), "5.2");
    }

    #[test]
    fn software_is_libx264_capped_by_vbv_at_the_stream_bitrate() {
        let made = setup(SOFTWARE, &request(1280, 720, 30)).unwrap();
        assert_eq!(made.codec, X264);
        let params = &made.options.iter().find(|(k, _)| *k == "x264-params").unwrap().1;
        assert!(params.contains("vbv-maxrate=6000:") && params.contains("keyint=30:"));
        assert!(!made.accepts_drm);
    }

    #[test]
    fn every_codec_s_encoders_have_a_setup_and_know_their_codec() {
        for codec in Codec::ALL {
            for name in std::iter::once(codec.software_encoder()).chain(codec.hardware_encoders().iter().copied()) {
                let made = setup(name, &request(1280, 720, 60)).unwrap_or_else(|| panic!("no setup for {name}"));
                assert_eq!(made.codec, name);
                assert_eq!(Codec::of_encoder(name), Some(codec), "{name}");
            }
            for name in codec.hardware_decoders() {
                assert_eq!(Codec::of_decoder(name), Some(codec), "{name}");
            }
        }
        assert_eq!(Codec::of_encoder(SOFTWARE), Some(Codec::H264));
        assert_eq!(Codec::of_decoder("libdav1d"), Some(Codec::Av1));
    }

    #[test]
    fn nvenc_keeps_baseline_for_h264_only() {
        let profile = |name| setup(name, &request(1280, 720, 60)).unwrap().options.iter().any(|(k, _)| *k == "profile");
        assert!(profile(NVENC_H264));
        assert!(!profile("hevc_nvenc") && !profile("av1_nvenc"));
    }

    #[test]
    fn quick_sync_takes_nv12_and_unknown_encoders_have_no_setup() {
        assert_eq!(setup(QSV_H264, &request(1280, 720, 30)).unwrap().pix_fmt, PixelFormat::NV12);
        assert!(setup("h264_amf", &request(1280, 720, 30)).is_none());
    }
}
