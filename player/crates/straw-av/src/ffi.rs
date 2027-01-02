//! The only `unsafe` code in the crate: what `rsmpeg` does not wrap.
//!
//! Each function here checks its pointers and hands back plain Rust values.

use std::ffi::CStr;

use rsmpeg::avfilter::AVFilterContext;
use rsmpeg::avutil::AVFrame;
use rsmpeg::ffi;

/// `get_format` callback: DRM PRIME when the decoder offers it, else its first choice.
///
/// The V4L2 decoder on a Pi offers DRM PRIME only here; its `pixel_format` option
/// makes the device probe fail instead.
pub(crate) unsafe extern "C" fn pick_drm_prime(
    _context: *mut ffi::AVCodecContext,
    formats: *const ffi::AVPixelFormat,
) -> ffi::AVPixelFormat {
    if formats.is_null() {
        return ffi::AV_PIX_FMT_NONE;
    }
    // SAFETY: FFmpeg passes a list terminated by AV_PIX_FMT_NONE.
    unsafe {
        let mut at = formats;
        while *at != ffi::AV_PIX_FMT_NONE {
            if *at == ffi::AV_PIX_FMT_DRM_PRIME {
                return ffi::AV_PIX_FMT_DRM_PRIME;
            }
            at = at.add(1);
        }
        *formats
    }
}

/// Give a `buffer` source the hardware frames context of `first`, so it accepts
/// hardware pictures (FFmpeg refuses a hardware format without one).
pub(crate) fn set_buffersrc_hardware(
    source: &mut AVFilterContext,
    first: &AVFrame,
    time_base: ffi::AVRational,
) -> std::result::Result<(), i32> {
    // SAFETY: the parameters are freshly allocated and freed here; set() takes its
    // own reference to the frames context, which `first` keeps alive meanwhile.
    unsafe {
        let parameters = ffi::av_buffersrc_parameters_alloc();
        if parameters.is_null() {
            return Err(-libc::ENOMEM);
        }
        (*parameters).format = first.format;
        (*parameters).width = first.width;
        (*parameters).height = first.height;
        (*parameters).time_base = time_base;
        (*parameters).hw_frames_ctx = first.hw_frames_ctx;
        let answer = ffi::av_buffersrc_parameters_set(source.as_mut_ptr(), parameters);
        ffi::av_free(parameters.cast());
        if answer < 0 { Err(answer) } else { Ok(()) }
    }
}

#[repr(C)]
struct DrmObject {
    fd: i32,
    size: usize,
    format_modifier: u64,
}

#[repr(C)]
struct DrmPlane {
    object_index: i32,
    offset: isize,
    pitch: isize,
}

#[repr(C)]
struct DrmLayer {
    format: u32,
    nb_planes: i32,
    planes: [DrmPlane; 4],
}

/// `AVDRMFrameDescriptor` from libavutil/hwcontext_drm.h, which the bindings leave out.
#[repr(C)]
struct DrmFrame {
    nb_objects: i32,
    objects: [DrmObject; 4],
    nb_layers: i32,
    layers: [DrmLayer; 4],
}

/// How a DRM PRIME picture is laid out in memory.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub struct DrmLayout {
    /// The first layer's DRM fourcc, as text (`YU12`, `NV12`).
    pub fourcc: [u8; 4],
    /// How many buffers the picture spans.
    pub objects: i32,
    /// The first buffer's format modifier (0 is linear).
    pub modifier: u64,
}

impl DrmLayout {
    /// A single linear buffer: what the Pi's encoder and scaler take in.
    #[must_use]
    pub fn importable(&self) -> bool {
        self.objects == 1 && self.modifier == 0
    }
}

/// The layout of a DRM PRIME picture; `None` for any other picture.
#[must_use]
pub fn drm_layout(frame: &AVFrame) -> Option<DrmLayout> {
    if frame.format != ffi::AV_PIX_FMT_DRM_PRIME || frame.data[0].is_null() {
        return None;
    }
    // SAFETY: for DRM PRIME pictures data[0] points at an AVDRMFrameDescriptor,
    // allocated by FFmpeg with its natural alignment.
    #[allow(clippy::cast_ptr_alignment)]
    let descriptor = unsafe { &*frame.data[0].cast::<DrmFrame>() };
    Some(DrmLayout {
        fourcc: descriptor.layers[0].format.to_le_bytes(),
        objects: descriptor.nb_objects,
        modifier: descriptor.objects[0].format_modifier,
    })
}

/// CPU seconds this process has used, all threads, user and system.
#[must_use]
pub fn cpu_seconds() -> f64 {
    // SAFETY: getrusage fills the zeroed struct it is given.
    let usage = unsafe {
        let mut usage: libc::rusage = std::mem::zeroed();
        if libc::getrusage(libc::RUSAGE_SELF, &raw mut usage) != 0 {
            return 0.0;
        }
        usage
    };
    let seconds = |t: libc::timeval| t.tv_sec as f64 + t.tv_usec as f64 / 1e6;
    seconds(usage.ru_utime) + seconds(usage.ru_stime)
}

/// Keep FFmpeg's own logging to errors (a probe's stderr is read for reasons).
pub fn quiet_logs() {
    // SAFETY: sets a global level; no pointers involved.
    unsafe { ffi::av_log_set_level(ffi::AV_LOG_ERROR as i32) };
}

/// The linked FFmpeg's version string (e.g. `7.1.4-0+deb13u1+rpt1`).
#[must_use]
pub fn version() -> String {
    // SAFETY: av_version_info returns a static NUL-terminated string.
    unsafe { CStr::from_ptr(ffi::av_version_info()) }.to_string_lossy().into_owned()
}

/// The linked libavcodec's own version, as `major.minor.micro` (e.g. `61.19.101`).
#[must_use]
pub fn libavcodec_version() -> String {
    // SAFETY: avcodec_version takes no arguments and returns a packed integer.
    let packed = unsafe { ffi::avcodec_version() };
    format!("{}.{}.{}", packed >> 16, (packed >> 8) & 0xff, packed & 0xff)
}

/// The bytes of an encoded packet (empty for an empty packet).
#[must_use]
pub fn packet_data(packet: &rsmpeg::avcodec::AVPacket) -> &[u8] {
    if packet.data.is_null() || packet.size <= 0 {
        return &[];
    }
    // SAFETY: FFmpeg guarantees `size` readable bytes at `data` while the packet
    // lives, and the slice borrows the packet.
    unsafe { std::slice::from_raw_parts(packet.data, packet.size as usize) }
}

/// Open `context` with `options`, freeing the options once whatever the outcome.
///
/// `rsmpeg`'s `AVCodecContext::open` frees its dictionary a second time when
/// `avcodec_open2` fails (FFmpeg has already replaced it), which crashes every
/// failed hardware open; this owns the pointer as FFmpeg expects instead.
pub(crate) fn open_codec(
    context: &mut rsmpeg::avcodec::AVCodecContext,
    options: &[(&CStr, &CStr)],
) -> Result<Vec<String>, rsmpeg::error::RsmpegError> {
    let mut dict: *mut ffi::AVDictionary = std::ptr::null_mut();
    // SAFETY: `dict` is null or a dictionary FFmpeg made; `avcodec_open2` leaves it
    // null or pointing at the unused options (success and failure alike), which
    // are read and then freed exactly once here.
    unsafe {
        for (key, value) in options {
            ffi::av_dict_set(&raw mut dict, key.as_ptr(), value.as_ptr(), 0);
        }
        let code = ffi::avcodec_open2(context.as_mut_ptr(), std::ptr::null(), &raw mut dict);
        let mut unused = Vec::new();
        let mut entry: *const ffi::AVDictionaryEntry = std::ptr::null();
        loop {
            entry = ffi::av_dict_iterate(dict, entry);
            if entry.is_null() {
                break;
            }
            unused.push(CStr::from_ptr((*entry).key).to_string_lossy().into_owned());
        }
        ffi::av_dict_free(&raw mut dict);
        if code < 0 { Err(rsmpeg::error::RsmpegError::AVError(code)) } else { Ok(unused) }
    }
}

#[cfg(test)]
mod tests {
    use rsmpeg::avcodec::{AVCodec, AVCodecContext};
    use rsmpeg::ffi;

    use super::open_codec;

    fn x264() -> AVCodecContext {
        let codec = AVCodec::find_encoder_by_name(c"libx264").expect("libx264 in this build");
        let mut context = AVCodecContext::new(&codec);
        context.set_width(64);
        context.set_height(48);
        context.set_pix_fmt(ffi::AV_PIX_FMT_YUV420P);
        context.set_time_base(ffi::AVRational { num: 1, den: 30 });
        context
    }

    #[test]
    fn a_failed_open_with_options_is_an_error_not_a_crash() {
        let mut context = x264();
        let failed = open_codec(&mut context, &[(c"preset", c"nonesuch"), (c"tune", c"zerolatency")]);
        assert!(failed.is_err());
    }

    #[test]
    fn options_the_codec_does_not_know_are_handed_back() {
        let mut context = x264();
        let unused = open_codec(&mut context, &[(c"preset", c"ultrafast"), (c"no_such_option", c"1")]).unwrap();
        assert_eq!(unused, ["no_such_option"]);
    }
}
