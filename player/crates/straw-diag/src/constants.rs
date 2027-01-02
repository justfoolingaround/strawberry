//! The survey's numbers, as the Python client's `core/media/probe/constants.py`.

use std::time::Duration;

use crate::models::PlanPoint;

/// Length of each synthetic clip, and of each timed run, in seconds.
pub const PROBE_SECONDS: i32 = 3;
/// A timed run stops after this many times its media length: that slow, it is far
/// below real time and could never qualify (HEADROOM is well above 1/RUN_CAP).
pub const RUN_CAP: f64 = 2.0;
/// A probe still running after this is stuck (a hung driver) and is killed.
pub const JOB_TIMEOUT: Duration = Duration::from_secs(90);
/// A plan qualifies only with this much to spare over real time.
pub const HEADROOM: f64 = 1.25;
/// A hardware decoder is chosen only when it saves at least this much CPU...
pub const DECODER_SAVING_CORES: f64 = 0.5;
/// ...and this share of the machine's cores: half a core matters on a Pi, not on 12.
pub const DECODER_SAVING_SHARE: f64 = 0.1;
/// Sizes and rates a device is qualified for, best first.
pub const PLAN_POINTS: [(i32, i32, i32); 5] =
    [(1920, 1080, 60), (1920, 1080, 30), (1280, 720, 60), (1280, 720, 30), (854, 480, 30)];
/// Sizes each encoder is timed at on its own.
pub const ENCODE_SIZES: [(i32, i32); 2] = [(1280, 720), (1920, 1080)];
/// Bitrate by height, as the quality plan would pick, when the caller names none.
pub const PROBE_BITRATES: [(i32, i64); 3] = [(480, 1_500_000), (720, 3_500_000), (1080, 6_000_000)];
/// Bumped when probes change enough that older surveys should be redone.
pub const SURVEY_VERSION: i32 = 1;
/// At most this many decoder and encoder pairs are timed per plan point.
pub const PAIRS_PER_POINT: usize = 4;
/// Smaller points the largest clip is tried at, when it cannot be sent whole.
pub const TRANSITION_POINTS: usize = 4;
/// Below this, software 720p30 is short of CPU and the cheap scaler is chosen.
pub const SLOW_SOFTWARE_REALTIME: f64 = 2.0;
/// yt-dlp's name for H.264, the one input the hardware decoders here take.
pub const H264_SOURCE_CODECS: [&str; 1] = ["avc1"];
/// The codec family the hardware decoders handle.
pub const H264_FAMILY: &str = "h264";
/// Different pictures an encoder probe holds; they repeat to fill the run.
pub const DISTINCT_PICTURES: usize = 30;
/// A decode or pipeline probe may lose this many pictures (before the first it can show).
pub const PIPELINE_SLACK_PICTURES: i64 = 3;
/// Encoders are timed at this rate: the most a stream asks of them.
pub const PROBE_FPS: i32 = 60;
/// Where the software path's speed decides between a fine and a cheap scaler.
pub const SCALER_POINT: PlanPoint = PlanPoint { width: 1280, height: 720, fps: 30 };
/// The most of a complaint kept to show a person.
pub const SCRUBBED_LENGTH: usize = 200;
/// The last lines of a probe's stderr read for a reason.
pub const STDERR_LINES: usize = 8;

/// The bitrate for `height` when the caller names none.
#[must_use]
pub fn default_bitrate(height: i32) -> i64 {
    PROBE_BITRATES.iter().find(|(h, _)| *h == height).map_or(PROBE_BITRATES[2].1, |(_, b)| *b)
}
