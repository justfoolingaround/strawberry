//! Turning a driver's complaint into a reason a person can act on.

use std::sync::LazyLock;

use regex::Regex;

use crate::constants::SCRUBBED_LENGTH;

/// A short code, what it means here, and what would fix it.
#[derive(Clone, Debug, PartialEq, Eq)]
pub struct Reason {
    /// The code.
    pub code: String,
    /// What it means.
    pub explanation: String,
    /// What would fix it.
    pub remedy: String,
}

impl Reason {
    fn new(code: &str, explanation: &str, remedy: &str) -> Self {
        Self { code: code.into(), explanation: explanation.into(), remedy: remedy.into() }
    }
}

static NVENC_API: LazyLock<Regex> =
    LazyLock::new(|| Regex::new(r"Required:\s*([\d.]+)\s*Found:\s*([\d.]+)").expect("valid"));
static NVENC_DRIVER: LazyLock<Regex> =
    LazyLock::new(|| Regex::new(r"minimum required Nvidia driver for nvenc is (\S+)").expect("valid"));
/// Paths and addresses, which say where things are and never why they failed.
static PRIVATE_TEXT: LazyLock<Regex> = LazyLock::new(|| Regex::new(r"(/[\w.@~-]+)+|0x[0-9a-fA-F]+").expect("valid"));

fn rules() -> [(&'static [&'static str], Reason); 7] {
    [
        (
            &["MFX session", "mfx session", "Error initializing an MFX"],
            Reason::new(
                "runtime_missing",
                "the Quick Sync runtime did not start; Intel chips up to 10th gen need the legacy Media SDK runtime",
                "install the Intel Media SDK runtime (Debian/Ubuntu: libmfx1)",
            ),
        ),
        (
            &["Cannot load libcuda", "Cannot load libnvidia-encode", "Cannot load libnvcuvid", "CUDA_ERROR_NO_DEVICE"],
            Reason::new("runtime_missing", "no usable NVIDIA driver was found", "install the NVIDIA driver"),
        ),
        (
            &["Permission denied"],
            Reason::new(
                "permission",
                "the device exists but this user may not open it",
                "add the user to the video and render groups, then log in again",
            ),
        ),
        (
            &["No capable devices found", "is not supported."],
            Reason::new("unsupported", "the device is here but does not do this codec", ""),
        ),
        (
            &["Could not find a valid device", "No such device", "No such file or directory"],
            Reason::new("device_missing", "this machine has no such device", ""),
        ),
        (
            &["VIDIOC_STREAMON", "No such process"],
            Reason::new("refused", "the device refused this picture size or rate", ""),
        ),
        (
            &["Unknown encoder", "Unknown decoder", "UnknownCodec", "codec not found", "is not in this FFmpeg build"],
            Reason::new("unavailable", "this FFmpeg build does not include it", ""),
        ),
    ]
}

/// One line of a message, without paths or addresses in it.
#[must_use]
pub fn scrub(text: &str) -> String {
    let line = text.lines().find(|l| !l.trim().is_empty()).unwrap_or("").trim();
    PRIVATE_TEXT.replace_all(line, "…").chars().take(SCRUBBED_LENGTH).collect()
}

fn nvenc(text: &str) -> Reason {
    let need = NVENC_DRIVER.captures(text).map(|c| format!(" {}", c[1].trim_end_matches('.'))).unwrap_or_default();
    let found = NVENC_API
        .captures(text)
        .map(|c| format!(" (the driver has NVENC API {}, {} needed)", &c[2], &c[1]))
        .unwrap_or_default();
    Reason {
        code: "driver_too_old".into(),
        explanation: format!("this build's NVENC needs NVIDIA driver{need} or newer{found}"),
        remedy: format!("update the NVIDIA driver to{}", if need.is_empty() { " a newer one" } else { &need }),
    }
}

/// The reason behind an error message, or the message itself, scrubbed.
#[must_use]
pub fn classify(text: &str) -> Reason {
    if text.contains("nvenc API version") || text.contains("Nvidia driver for nvenc") {
        return nvenc(text);
    }
    for (needles, reason) in rules() {
        if needles.iter().any(|n| text.contains(n)) {
            return reason;
        }
    }
    let said = scrub(text);
    Reason::new("error", if said.is_empty() { "it failed without saying why" } else { &said }, "")
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn an_old_nvidia_driver_is_named_with_the_version_needed() {
        let reason = classify(
            "Driver does not support the required nvenc API version. Required: 13.0 Found: 12.2\n\
             The minimum required Nvidia driver for nvenc is 570.0 or newer",
        );
        assert_eq!(reason.code, "driver_too_old");
        assert!(reason.explanation.contains("570.0") && reason.explanation.contains("12.2"));
        assert_eq!(reason.remedy, "update the NVIDIA driver to 570.0");
    }

    #[test]
    fn a_missing_quick_sync_runtime_says_what_to_install() {
        let reason = classify("Error initializing an MFX session: -9.");
        assert_eq!(reason.code, "runtime_missing");
        assert!(reason.remedy.contains("libmfx1"));
    }

    #[test]
    fn common_failures_have_a_reason() {
        for (text, code) in [
            ("open /dev/video11: Permission denied", "permission"),
            ("Could not find a valid device", "device_missing"),
            ("ioctl(VIDIOC_STREAMON): No such process", "refused"),
            ("Unknown encoder 'h264_amf'", "unavailable"),
            ("[h264_cuvid @ …] Cannot load libnvcuvid.so.1", "runtime_missing"),
            ("[av1_nvenc @ …] No capable devices found", "unsupported"),
            ("[av1_cuvid @ …] Codec av1_cuvid is not supported.", "unsupported"),
            ("encoder h264_amf is not in this FFmpeg build", "unavailable"),
        ] {
            assert_eq!(classify(text).code, code, "{text}");
        }
    }

    #[test]
    fn an_unknown_failure_is_shown_without_paths_or_addresses() {
        let reason = classify("\n  segfault in /home/someone/.venv/lib/libfoo.so at 0xdeadbeef\n");
        assert_eq!(reason.code, "error");
        assert!(!reason.explanation.contains("/home") && !reason.explanation.contains("someone"));
        assert!(!reason.explanation.contains("0xdeadbeef"));
        assert!(reason.explanation.starts_with("segfault in"));
        assert_eq!(scrub(&"x".repeat(1000)).chars().count(), 200);
    }
}
