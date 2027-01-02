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

/// How a DRM PRIME picture is laid out in memory (checked on reading).
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub struct DrmLayout {
    /// The first layer's DRM fourcc, as text (`YU12`, `NV12`).
    pub fourcc: [u8; 4],
    /// How many buffers the picture spans.
    pub objects: i32,
    /// How many planes the first layer has.
    pub planes: i32,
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

/// The most objects, layers or planes a descriptor can hold (`AV_DRM_MAX_PLANES`).
const DRM_MAX: i32 = 4;

/// The layout of a DRM PRIME picture; `None` for any other picture, or for a
/// descriptor whose counts or plane references are out of range.
pub(crate) fn drm_layout(frame: &AVFrame) -> Option<DrmLayout> {
    if frame.format != ffi::AV_PIX_FMT_DRM_PRIME || frame.data[0].is_null() {
        return None;
    }
    // SAFETY: for DRM PRIME pictures data[0] points at an AVDRMFrameDescriptor,
    // allocated by FFmpeg (or our pool) with its natural alignment, alive while
    // the frame is borrowed.
    #[allow(clippy::cast_ptr_alignment)]
    let descriptor = unsafe { &*frame.data[0].cast::<DrmFrame>() };
    let in_range = |n: i32| (1..=DRM_MAX).contains(&n);
    if !in_range(descriptor.nb_objects) || !in_range(descriptor.nb_layers) {
        return None;
    }
    let layer = &descriptor.layers[0];
    if !in_range(layer.nb_planes) {
        return None;
    }
    let planes_ok = layer.planes[..layer.nb_planes as usize]
        .iter()
        .all(|plane| (0..descriptor.nb_objects).contains(&plane.object_index) && plane.offset >= 0 && plane.pitch > 0);
    if !planes_ok {
        return None;
    }
    Some(DrmLayout {
        fourcc: layer.format.to_le_bytes(),
        objects: descriptor.nb_objects,
        planes: layer.nb_planes,
        modifier: descriptor.objects[0].format_modifier,
    })
}

/// FFmpeg's name for a pixel format, or `unknown`.
pub(crate) fn pixel_format_name(format: ffi::AVPixelFormat) -> String {
    // SAFETY: returns a static string or null; no ownership moves.
    let name = unsafe { ffi::av_get_pix_fmt_name(format) };
    if name.is_null() {
        return "unknown".into();
    }
    // SAFETY: non-null, static and NUL-terminated.
    unsafe { CStr::from_ptr(name) }.to_string_lossy().into_owned()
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

/// CPU seconds the calling thread has used, user and system.
#[must_use]
pub fn thread_cpu_seconds() -> f64 {
    // SAFETY: clock_gettime fills the zeroed timespec it is given.
    let time = unsafe {
        let mut time: libc::timespec = std::mem::zeroed();
        if libc::clock_gettime(libc::CLOCK_THREAD_CPUTIME_ID, &raw mut time) != 0 {
            return 0.0;
        }
        time
    };
    time.tv_sec as f64 + time.tv_nsec as f64 / 1e9
}

/// This process's context switches so far: (voluntary, involuntary), and its
/// peak resident memory in KiB.
#[must_use]
pub fn switches_and_peak() -> (i64, i64, i64) {
    // SAFETY: getrusage fills the zeroed struct it is given.
    let usage = unsafe {
        let mut usage: libc::rusage = std::mem::zeroed();
        if libc::getrusage(libc::RUSAGE_SELF, &raw mut usage) != 0 {
            return (0, 0, 0);
        }
        usage
    };
    (usage.ru_nvcsw, usage.ru_nivcsw, usage.ru_maxrss)
}

/// Copy `source`'s picture into `target`, whose buffers are already allocated
/// with the same size and format.
pub(crate) fn copy_picture(target: &mut AVFrame, source: &AVFrame) -> crate::Result<()> {
    if (target.width, target.height, target.format) != (source.width, source.height, source.format) {
        return Err(crate::AvError::Invalid("copying between pictures of different shapes".into()));
    }
    // SAFETY: both frames are live and owned by their wrappers; av_frame_copy
    // checks that the target's buffers are allocated for this shape.
    let code = unsafe { ffi::av_frame_copy(target.as_mut_ptr(), source.as_ptr()) };
    if code < 0 {
        return Err(crate::AvError::Invalid(format!("av_frame_copy failed ({code})")));
    }
    Ok(())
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
pub(crate) fn packet_data(packet: &rsmpeg::avcodec::AVPacket) -> &[u8] {
    if packet.data.is_null() || packet.size <= 0 {
        return &[];
    }
    // SAFETY: FFmpeg guarantees `size` readable bytes at `data` while the packet
    // lives, and the slice borrows the packet.
    unsafe { std::slice::from_raw_parts(packet.data, packet.size as usize) }
}

/// The ASS lines of a decoded subtitle (drawn ones have none).
pub(crate) fn subtitle_lines(subtitle: &rsmpeg::avcodec::AVSubtitle) -> Vec<Vec<u8>> {
    if subtitle.rects.is_null() {
        return Vec::new();
    }
    // SAFETY: the decoder allocated `num_rects` pointers at `rects`, and each text rectangle's
    // `ass` is a NUL-terminated string or null; all live as long as `subtitle`.
    unsafe {
        std::slice::from_raw_parts(subtitle.rects, subtitle.num_rects as usize)
            .iter()
            .filter(|rect| !rect.is_null() && !(***rect).ass.is_null())
            .map(|rect| CStr::from_ptr((**rect).ass).to_bytes().to_vec())
            .collect()
    }
}

/// The ASS head a subtitle decoder made or was given.
pub(crate) fn subtitle_header(context: &rsmpeg::avcodec::AVCodecContext) -> String {
    if context.subtitle_header.is_null() || context.subtitle_header_size <= 0 {
        return String::new();
    }
    // SAFETY: an open subtitle decoder holds `subtitle_header_size` bytes there.
    let bytes = unsafe { std::slice::from_raw_parts(context.subtitle_header, context.subtitle_header_size as usize) };
    String::from_utf8_lossy(bytes).trim_end_matches('\0').to_owned()
}

/// A stream's private data (an attachment's bytes).
pub(crate) fn extradata(parameters: &ffi::AVCodecParameters) -> &[u8] {
    if parameters.extradata.is_null() || parameters.extradata_size <= 0 {
        return &[];
    }
    // SAFETY: FFmpeg keeps `extradata_size` bytes there while the parameters live.
    unsafe { std::slice::from_raw_parts(parameters.extradata, parameters.extradata_size as usize) }
}

/// The chroma of an 8-bit 4:2:0 picture.
pub enum ChromaPlanes<'a> {
    /// Cb and Cr apart.
    Apart(&'a mut [u8], &'a mut [u8], usize),
    /// Cb and Cr side by side.
    Together(&'a mut [u8], usize),
}

/// The planes of an 8-bit 4:2:0 picture, to draw on.
pub struct Planes<'a> {
    /// Brightness.
    pub luma: &'a mut [u8],
    /// Bytes from one row of it to the next.
    pub stride: usize,
    /// Colour.
    pub chroma: ChromaPlanes<'a>,
}

/// The planes of `frame`, in memory nobody else holds (copied first if somebody does);
/// `None` when it is not an 8-bit 4:2:0 picture in system memory.
pub(crate) fn planes_mut(frame: &mut AVFrame) -> crate::Result<Option<Planes<'_>>> {
    let apart = frame.format == ffi::AV_PIX_FMT_YUV420P || frame.format == ffi::AV_PIX_FMT_YUVJ420P;
    if !(apart || frame.format == ffi::AV_PIX_FMT_NV12) || frame.width <= 0 || frame.height <= 0 {
        return Ok(None);
    }
    frame.make_writable().map_err(|source| crate::AvError::Ffmpeg { what: "own the picture", source })?;
    let (width, height) = (frame.width as usize, frame.height as usize);
    let (across, down) = (width.div_ceil(2), height.div_ceil(2));
    let wanted: &[(usize, usize)] =
        if apart { &[(width, height), (across, down), (across, down)] } else { &[(width, height), (across * 2, down)] };
    let holds = |(i, (columns, _)): (usize, &(usize, usize))| {
        !frame.data[i].is_null() && usize::try_from(frame.linesize[i]).is_ok_and(|stride| stride >= *columns)
    };
    if !wanted.iter().enumerate().all(holds) {
        return Ok(None);
    }
    let plane = |i: usize| {
        let (columns, rows) = wanted[i];
        let stride = frame.linesize[i] as usize;
        // SAFETY: the picture is writable, so its buffers have no other holder; each plane has
        // `rows` rows `stride` apart (checked positive), the last at least `columns` long. The
        // planes do not overlap, and the slices borrow the frame.
        (unsafe { std::slice::from_raw_parts_mut(frame.data[i], stride * (rows - 1) + columns) }, stride)
    };
    let (luma, stride) = plane(0);
    let (first, pitch) = plane(1);
    let chroma =
        if apart { ChromaPlanes::Apart(first, plane(2).0, pitch) } else { ChromaPlanes::Together(first, pitch) };
    Ok(Some(Planes { luma, stride, chroma }))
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
            let set = ffi::av_dict_set(&raw mut dict, key.as_ptr(), value.as_ptr(), 0);
            if set < 0 {
                ffi::av_dict_free(&raw mut dict);
                return Err(rsmpeg::error::RsmpegError::AVError(set));
            }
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

    use super::{DmaGeometry, open_codec};

    #[test]
    fn a_1080p_picture_is_laid_out_as_the_pi_encoder_reads_it_back() {
        let geometry = DmaGeometry::new(1920, 1080, 1920, 1088);
        assert_eq!((geometry.pitch, geometry.rows), (1920, 1088));
        assert_eq!(geometry.planes(), [(0, 1920), (1920 * 1088, 960), (1920 * 1088 + 960 * 544, 960)]);
        assert_eq!(geometry.planes()[1].0 / geometry.pitch, geometry.rows);
        assert_eq!(geometry.bytes(), 1920 * 1088 * 3 / 2);
    }

    #[test]
    fn pitch_and_rows_round_up_to_cover_the_codec_and_the_picture() {
        let awkward = DmaGeometry::new(1366, 768, 1376, 770);
        assert_eq!((awkward.pitch, awkward.rows), (1408, 784));
        let small_cover = DmaGeometry::new(1280, 720, 64, 16);
        assert_eq!((small_cover.pitch, small_cover.rows), (1280, 720));
        assert_eq!(small_cover.planes()[2], (1280 * 720 + 640 * 360, 640));
    }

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

// ---------------------------------------------------------------------------
// dma-bufs from a DMA heap: pictures the CPU decodes into and a V4L2 device
// reads without a copy.
// ---------------------------------------------------------------------------

/// `DMA_HEAP_IOCTL_ALLOC`: `_IOWR('H', 0, struct dma_heap_allocation_data)`.
const DMA_HEAP_IOCTL_ALLOC: libc::Ioctl = 0xC018_4800;
/// `DMA_BUF_IOCTL_SYNC`: `_IOW('b', 0, struct dma_buf_sync)`.
const DMA_BUF_IOCTL_SYNC: libc::Ioctl = 0x4008_6200;
const DMA_BUF_SYNC_RW: u64 = 3;
const DMA_BUF_SYNC_START: u64 = 0;
const DMA_BUF_SYNC_END: u64 = 4;
/// `DRM_FORMAT_YUV420` (`YU12`): three planes, Y then U then V.
const DRM_FORMAT_YUV420: u32 = u32::from_le_bytes(*b"YU12");
/// Row alignment the Pi's encoder and FFmpeg's SIMD both accept.
const PITCH_ALIGN: usize = 64;
/// Row-count alignment: whole macroblocks, as the Pi's decoder lays pictures out.
const ROWS_ALIGN: usize = 16;

#[repr(C)]
struct HeapAllocation {
    len: u64,
    fd: u32,
    fd_flags: u32,
    heap_flags: u64,
}

/// The size and layout of one picture in a pool buffer: 8-bit 4:2:0, three
/// planes in one buffer, as `YU12`.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub struct DmaGeometry {
    /// Picture width and height.
    pub width: i32,
    /// Picture height.
    pub height: i32,
    /// Bytes per luma row.
    pub pitch: usize,
    /// Luma rows in the buffer (the chroma planes start after them).
    pub rows: usize,
}

impl DmaGeometry {
    /// The layout for a `width`×`height` picture whose buffer must cover at
    /// least `covered_width`×`covered_height` (the codec's alignment).
    #[must_use]
    pub fn new(width: i32, height: i32, covered_width: i32, covered_height: i32) -> Self {
        let round = |value: i32, to: usize| (value.max(1) as usize).div_ceil(to) * to;
        Self {
            width,
            height,
            pitch: round(covered_width.max(width), PITCH_ALIGN),
            rows: round(covered_height.max(height), ROWS_ALIGN),
        }
    }

    fn luma(&self) -> usize {
        self.pitch * self.rows
    }

    fn chroma(&self) -> usize {
        (self.pitch / 2) * (self.rows / 2)
    }

    /// Bytes one picture takes.
    #[must_use]
    pub fn bytes(&self) -> usize {
        self.luma() + 2 * self.chroma()
    }

    /// Offset and pitch of the Y, U and V planes. The Pi's encoder reads the
    /// picture height back as `U offset / pitch`, so that must equal `rows`.
    #[must_use]
    pub fn planes(&self) -> [(usize, usize); 3] {
        let half = self.pitch / 2;
        [(0, self.pitch), (self.luma(), half), (self.luma() + self.chroma(), half)]
    }
}

/// One mapped dma-buf and the DRM description of the picture in it.
struct Slot {
    fd: std::os::fd::OwnedFd,
    map: std::ptr::NonNull<u8>,
    len: usize,
    geometry: DmaGeometry,
    descriptor: Box<DrmFrame>,
}

// SAFETY: a slot is owned by exactly one place at a time (the pool's free list
// or one lease); the mapping is plain shared memory.
unsafe impl Send for Slot {}

impl Drop for Slot {
    fn drop(&mut self) {
        // SAFETY: the mapping was made by mmap with this length and is not used
        // after the slot goes; the fd closes with OwnedFd.
        unsafe { libc::munmap(self.map.as_ptr().cast(), self.len) };
    }
}

impl Slot {
    fn sync(&self, flags: u64) -> std::io::Result<()> {
        use std::os::fd::AsRawFd;
        let sync = flags;
        // SAFETY: DMA_BUF_IOCTL_SYNC reads one u64 of flags.
        let answer = unsafe { libc::ioctl(self.fd.as_raw_fd(), DMA_BUF_IOCTL_SYNC, &raw const sync) };
        if answer < 0 { Err(std::io::Error::last_os_error()) } else { Ok(()) }
    }
}

/// A lease: one slot lent to FFmpeg, as the opaque of the `AVBufferRef` that
/// owns the picture; it keeps the pool alive until FFmpeg lets the buffer go.
struct Lease {
    pool: std::sync::Arc<DmaPool>,
    slot: Option<Slot>,
}

#[derive(Default)]
struct PoolState {
    free: Vec<Slot>,
    /// Leases FFmpeg still holds, by address (to recognise our own buffers).
    live: std::collections::HashSet<usize>,
    made: usize,
    peak_live: usize,
    bytes: usize,
}

/// How a pool has been used.
#[derive(Clone, Copy, Debug, Default, PartialEq, Eq)]
pub struct DmaStats {
    /// Buffers allocated from the heap in all.
    pub made: usize,
    /// Buffers lent out right now.
    pub live: usize,
    /// The most lent out at once.
    pub peak_live: usize,
    /// Bytes allocated from the heap and not yet freed.
    pub bytes: usize,
}

/// A bounded pool of dma-bufs from one DMA heap, mapped for the CPU.
///
/// Pictures decoded into it can be handed to a V4L2 device as DRM PRIME without
/// a copy. A buffer goes back to the pool when FFmpeg's last reference to it
/// goes; every lent buffer holds the pool alive.
pub struct DmaPool {
    heap: std::fs::File,
    cap: usize,
    state: std::sync::Mutex<PoolState>,
}

impl DmaPool {
    /// A pool over the heap at `path` (e.g. `/dev/dma_heap/linux,cma`), lending
    /// at most `cap` buffers at once.
    pub fn open(path: &str, cap: usize) -> std::io::Result<std::sync::Arc<Self>> {
        let heap = std::fs::OpenOptions::new().read(true).write(true).open(path)?;
        Ok(std::sync::Arc::new(Self { heap, cap, state: std::sync::Mutex::default() }))
    }

    /// How the pool has been used so far.
    #[must_use]
    pub fn stats(&self) -> DmaStats {
        let state = self.state.lock().unwrap_or_else(std::sync::PoisonError::into_inner);
        DmaStats { made: state.made, live: state.live.len(), peak_live: state.peak_live, bytes: state.bytes }
    }

    fn allocate(&self, geometry: DmaGeometry) -> std::io::Result<Slot> {
        use std::os::fd::{AsRawFd, FromRawFd};
        let len = geometry.bytes().div_ceil(4096) * 4096;
        let mut request =
            HeapAllocation { len: len as u64, fd: 0, fd_flags: (libc::O_RDWR | libc::O_CLOEXEC) as u32, heap_flags: 0 };
        // SAFETY: the ioctl fills `request.fd` with a new dma-buf of `len` bytes.
        if unsafe { libc::ioctl(self.heap.as_raw_fd(), DMA_HEAP_IOCTL_ALLOC, &raw mut request) } < 0 {
            return Err(std::io::Error::last_os_error());
        }
        // SAFETY: the fd is new and ours alone.
        let fd = unsafe { std::os::fd::OwnedFd::from_raw_fd(request.fd as i32) };
        // SAFETY: mapping a dma-buf of `len` bytes, shared, read-write.
        let map = unsafe {
            libc::mmap(
                std::ptr::null_mut(),
                len,
                libc::PROT_READ | libc::PROT_WRITE,
                libc::MAP_SHARED,
                fd.as_raw_fd(),
                0,
            )
        };
        if map == libc::MAP_FAILED {
            return Err(std::io::Error::last_os_error());
        }
        let map = std::ptr::NonNull::new(map.cast::<u8>()).ok_or_else(std::io::Error::last_os_error)?;
        let plane =
            |offset: usize, pitch: usize| DrmPlane { object_index: 0, offset: offset as isize, pitch: pitch as isize };
        let empty = || DrmPlane { object_index: 0, offset: 0, pitch: 0 };
        let layer = || DrmLayer { format: 0, nb_planes: 0, planes: [empty(), empty(), empty(), empty()] };
        let object = || DrmObject { fd: -1, size: 0, format_modifier: 0 };
        let descriptor = Box::new(DrmFrame {
            nb_objects: 1,
            objects: [DrmObject { fd: fd.as_raw_fd(), size: len, format_modifier: 0 }, object(), object(), object()],
            nb_layers: 1,
            layers: [
                DrmLayer {
                    format: DRM_FORMAT_YUV420,
                    nb_planes: 3,
                    planes: [
                        plane(geometry.planes()[0].0, geometry.planes()[0].1),
                        plane(geometry.planes()[1].0, geometry.planes()[1].1),
                        plane(geometry.planes()[2].0, geometry.planes()[2].1),
                        empty(),
                    ],
                },
                layer(),
                layer(),
                layer(),
            ],
        });
        Ok(Slot { fd, map, len, geometry, descriptor })
    }

    /// Lend a buffer for a picture of `geometry`, reusing a free one of the
    /// same layout; `None` when `cap` are already out or the heap is full.
    fn lend(self: &std::sync::Arc<Self>, geometry: DmaGeometry) -> Option<*mut Lease> {
        let mut state = self.state.lock().unwrap_or_else(std::sync::PoisonError::into_inner);
        if state.live.len() >= self.cap {
            return None;
        }
        let stale: usize = state.free.iter().filter(|slot| slot.geometry != geometry).map(|slot| slot.len).sum();
        state.free.retain(|slot| slot.geometry == geometry);
        state.bytes -= stale;
        let slot = if let Some(slot) = state.free.pop() {
            slot
        } else {
            let slot = self.allocate(geometry).ok()?;
            state.made += 1;
            state.bytes += slot.len;
            slot
        };
        let lease = Box::into_raw(Box::new(Lease { pool: std::sync::Arc::clone(self), slot: Some(slot) }));
        state.live.insert(lease as usize);
        state.peak_live = state.peak_live.max(state.live.len());
        Some(lease)
    }

    fn give_back(&self, lease: *mut Lease, slot: Option<Slot>) {
        let mut state = self.state.lock().unwrap_or_else(std::sync::PoisonError::into_inner);
        state.live.remove(&(lease as usize));
        state.free.extend(slot);
    }

    fn owns(&self, lease: *mut std::ffi::c_void) -> bool {
        let state = self.state.lock().unwrap_or_else(std::sync::PoisonError::into_inner);
        state.live.contains(&(lease as usize))
    }
}

/// The `AVBufferRef` free callback: the slot goes back to its pool.
unsafe extern "C" fn dma_release(opaque: *mut std::ffi::c_void, _data: *mut u8) {
    // SAFETY: `opaque` is the Box<Lease> made in `lend`, freed only here.
    let mut lease = unsafe { Box::from_raw(opaque.cast::<Lease>()) };
    let slot = lease.slot.take();
    lease.pool.give_back(opaque.cast(), slot);
}

/// Point `frame` (format, size already set) at a fresh lease's buffer, with
/// the CPU allowed to write it. `0`, or a negative AVERROR.
///
/// # Safety
/// `frame` must be a live, unreferenced AVFrame.
unsafe fn fill_from_pool(pool: &std::sync::Arc<DmaPool>, frame: *mut ffi::AVFrame, geometry: DmaGeometry) -> i32 {
    let Some(lease) = pool.lend(geometry) else { return -libc::ENOMEM };
    // SAFETY: the lease was just made and is lent to this frame alone.
    unsafe {
        let slot = (*lease).slot.as_ref().expect("a new lease has its slot");
        if slot.sync(DMA_BUF_SYNC_START | DMA_BUF_SYNC_RW).is_err() {
            dma_release(lease.cast(), std::ptr::null_mut());
            return -libc::EIO;
        }
        let base = slot.map.as_ptr();
        let buffer = ffi::av_buffer_create(base, slot.len, Some(dma_release), lease.cast(), 0);
        if buffer.is_null() {
            dma_release(lease.cast(), std::ptr::null_mut());
            return -libc::ENOMEM;
        }
        let frame = &mut *frame;
        frame.buf[0] = buffer;
        frame.data[0] = base;
        frame.data[1] = base.add(geometry.luma());
        frame.data[2] = base.add(geometry.luma() + geometry.chroma());
        frame.linesize[0] = geometry.pitch as i32;
        frame.linesize[1] = (geometry.pitch / 2) as i32;
        frame.linesize[2] = (geometry.pitch / 2) as i32;
        frame.extended_data = frame.data.as_mut_ptr();
    }
    0
}

/// `get_buffer2` for a software decoder whose `opaque` is a `DmaPool`: 8-bit
/// 4:2:0 pictures go into pool buffers, anything else to FFmpeg's default.
unsafe extern "C" fn dma_get_buffer2(
    context: *mut ffi::AVCodecContext,
    frame: *mut ffi::AVFrame,
    flags: std::ffi::c_int,
) -> std::ffi::c_int {
    let outcome = std::panic::catch_unwind(std::panic::AssertUnwindSafe(|| {
        // SAFETY: FFmpeg passes live pointers; `opaque` was set by `decode_into_pool`
        // to a pool the decoder keeps alive while the context lives.
        unsafe {
            let pool = (*context).opaque.cast::<DmaPool>().cast_const();
            if pool.is_null() || (*frame).format != ffi::AV_PIX_FMT_YUV420P {
                return ffi::avcodec_default_get_buffer2(context, frame, flags);
            }
            std::sync::Arc::increment_strong_count(pool);
            let pool = std::sync::Arc::from_raw(pool);
            let (mut width, mut height, mut align) = ((*frame).width, (*frame).height, [0_i32; 8]);
            ffi::avcodec_align_dimensions2(context, &raw mut width, &raw mut height, align.as_mut_ptr());
            if align.iter().any(|a| *a > 0 && !PITCH_ALIGN.is_multiple_of(*a as usize)) {
                return ffi::avcodec_default_get_buffer2(context, frame, flags);
            }
            let geometry = DmaGeometry::new((*frame).width, (*frame).height, width, height);
            fill_from_pool(&pool, frame, geometry)
        }
    }));
    outcome.unwrap_or(-libc::ENOMEM)
}

/// Have the software decoder `context` (not yet opened) decode into `pool`.
/// The caller keeps `pool` alive for as long as the context.
pub(crate) fn decode_into_pool(context: &mut rsmpeg::avcodec::AVCodecContext, pool: &std::sync::Arc<DmaPool>) -> bool {
    // SAFETY: setting two fields of a context not yet opened; `opaque` is read
    // only by `dma_get_buffer2`, and the caller keeps the pool alive.
    unsafe {
        let raw = context.as_mut_ptr();
        let codec = (*raw).codec;
        if codec.is_null() || (*codec).capabilities & ffi::AV_CODEC_CAP_DR1 as i32 == 0 {
            return false;
        }
        (*raw).opaque = std::sync::Arc::as_ptr(pool).cast_mut().cast();
        (*raw).get_buffer2 = Some(dma_get_buffer2);
    }
    true
}

/// The DRM PRIME view of a picture in a pool buffer, for a device to read: the
/// CPU's writes are flushed first. `None` if the picture is not in `pool`.
#[must_use]
pub fn dma_view(pool: &DmaPool, picture: &crate::Frame) -> Option<crate::Frame> {
    raw_dma_view(pool, &picture.0).map(crate::Frame::of)
}

fn raw_dma_view(pool: &DmaPool, picture: &AVFrame) -> Option<AVFrame> {
    let buffer = picture.buf[0];
    if buffer.is_null() {
        return None;
    }
    // SAFETY: av_buffer_get_opaque only reads the buffer; the opaque is used
    // only once the pool confirms it is one of its live leases.
    let lease = unsafe { ffi::av_buffer_get_opaque(buffer) };
    if !pool.owns(lease) {
        return None;
    }
    // SAFETY: a live lease of this pool, kept alive by `picture`'s reference;
    // the new frame takes its own reference before `picture` can go.
    unsafe {
        let slot = (*lease.cast::<Lease>()).slot.as_ref()?;
        slot.sync(DMA_BUF_SYNC_END | DMA_BUF_SYNC_RW).ok()?;
        let reference = ffi::av_buffer_ref(buffer);
        if reference.is_null() {
            return None;
        }
        let mut view = AVFrame::new();
        let raw = &mut *view.as_mut_ptr();
        raw.format = ffi::AV_PIX_FMT_DRM_PRIME;
        raw.width = picture.width;
        raw.height = picture.height;
        raw.pts = picture.pts;
        raw.color_range = picture.color_range;
        raw.colorspace = picture.colorspace;
        raw.color_primaries = picture.color_primaries;
        raw.color_trc = picture.color_trc;
        raw.buf[0] = reference;
        raw.data[0] = std::ptr::from_ref::<DrmFrame>(&slot.descriptor).cast_mut().cast();
        Some(view)
    }
}

/// A picture in a new pool buffer holding a copy of `source` (8-bit 4:2:0),
/// viewed as DRM PRIME for a device to read.
pub fn dma_upload(pool: &std::sync::Arc<DmaPool>, source: &crate::Frame) -> crate::Result<crate::Frame> {
    raw_dma_upload(pool, &source.0).map(crate::Frame::of)
}

fn raw_dma_upload(pool: &std::sync::Arc<DmaPool>, source: &AVFrame) -> crate::Result<AVFrame> {
    if source.format != ffi::AV_PIX_FMT_YUV420P {
        return Err(crate::AvError::Invalid("only 8-bit 4:2:0 pictures go into a DMA pool".into()));
    }
    let geometry = DmaGeometry::new(source.width, source.height, source.width, source.height);
    let mut target = AVFrame::new();
    target.set_width(source.width);
    target.set_height(source.height);
    target.set_format(source.format);
    // SAFETY: a fresh, unreferenced frame of the right format and size.
    let code = unsafe { fill_from_pool(pool, target.as_mut_ptr(), geometry) };
    if code < 0 {
        return Err(crate::AvError::Invalid(format!("no DMA buffer ({code})")));
    }
    copy_picture(&mut target, source)?;
    target.set_pts(source.pts);
    raw_dma_view(pool, &target).ok_or_else(|| crate::AvError::Invalid("the copied picture left the pool".into()))
}

// ---------------------------------------------------------------------------
// Packets: joining a parameter-set-only packet onto the picture after it, and
// bitstream filters built from FFmpeg's filter-string syntax.
// ---------------------------------------------------------------------------

/// Put `head` in front of `packet`'s bytes.
pub(crate) fn packet_prepend(packet: &mut rsmpeg::avcodec::AVPacket, head: &[u8]) -> crate::Result<()> {
    if head.is_empty() {
        return Ok(());
    }
    let grow = i32::try_from(head.len()).map_err(|_| crate::AvError::Invalid("a packet head too large".into()))?;
    let before = packet.size.max(0) as usize;
    // SAFETY: av_grow_packet makes the packet's data writable and `grow` bytes
    // longer (reallocating if needed); then the old bytes move up by `head.len()`
    // within the new buffer and `head` is copied in front. All ranges lie inside
    // the packet's `size` after growing.
    unsafe {
        let code = ffi::av_grow_packet(packet.as_mut_ptr(), grow);
        if code < 0 {
            return Err(crate::AvError::Invalid(format!("av_grow_packet failed ({code})")));
        }
        let data = (*packet.as_mut_ptr()).data;
        std::ptr::copy(data, data.add(head.len()), before);
        std::ptr::copy_nonoverlapping(head.as_ptr(), data, head.len());
    }
    Ok(())
}

/// A bitstream filter chain (e.g. `h264_metadata=level=4.2`), fed and drained
/// one packet at a time.
pub(crate) struct Bsf(*mut ffi::AVBSFContext);

// SAFETY: the context is owned here alone and used from one thread at a time.
unsafe impl Send for Bsf {}

impl Bsf {
    /// Parse `chain`, take the stream description from `context`, and open it.
    pub(crate) fn open(chain: &CStr, context: &rsmpeg::avcodec::AVCodecContext) -> crate::Result<Self> {
        let mut raw: *mut ffi::AVBSFContext = std::ptr::null_mut();
        // SAFETY: av_bsf_list_parse_str allocates the context into `raw` (left null
        // on failure); the parameters are filled from a live, opened encoder; the
        // context is freed by Drop once wrapped.
        unsafe {
            let code = ffi::av_bsf_list_parse_str(chain.as_ptr(), &raw mut raw);
            if code < 0 || raw.is_null() {
                return Err(crate::AvError::Invalid(format!("bitstream filter {chain:?} refused ({code})")));
            }
            let filter = Self(raw);
            let code = ffi::avcodec_parameters_from_context((*raw).par_in, context.as_ptr());
            if code < 0 {
                return Err(crate::AvError::Invalid(format!("bitstream filter parameters ({code})")));
            }
            (*raw).time_base_in = context.time_base;
            let code = ffi::av_bsf_init(raw);
            if code < 0 {
                return Err(crate::AvError::Invalid(format!("bitstream filter {chain:?} did not open ({code})")));
            }
            Ok(filter)
        }
    }

    /// Filter `packet` in place (these filters give one packet back per packet).
    pub(crate) fn filter(&mut self, packet: &mut rsmpeg::avcodec::AVPacket) -> crate::Result<()> {
        // SAFETY: send takes the packet's reference and leaves it blank; receive
        // fills it again. Both work on our live context.
        unsafe {
            let code = ffi::av_bsf_send_packet(self.0, packet.as_mut_ptr());
            if code < 0 {
                return Err(crate::AvError::Invalid(format!("bitstream filter send ({code})")));
            }
            let code = ffi::av_bsf_receive_packet(self.0, packet.as_mut_ptr());
            if code < 0 {
                return Err(crate::AvError::Invalid(format!("bitstream filter gave nothing back ({code})")));
            }
        }
        Ok(())
    }
}

impl Drop for Bsf {
    fn drop(&mut self) {
        // SAFETY: frees the context we own and nulls the pointer.
        unsafe { ffi::av_bsf_free(&raw mut self.0) };
    }
}

// ---------------------------------------------------------------------------
// Audio: a FIFO of converted samples, so the Opus encoder gets exact frames.
// ---------------------------------------------------------------------------

/// Interleaved or planar samples waiting to fill whole encoder frames.
pub(crate) struct SampleFifo(rsmpeg::avutil::AVAudioFifo);

impl SampleFifo {
    pub(crate) fn new(format: ffi::AVSampleFormat, channels: i32) -> Self {
        Self(rsmpeg::avutil::AVAudioFifo::new(format, channels, 1))
    }

    /// Samples waiting.
    pub(crate) fn len(&self) -> i32 {
        self.0.size()
    }

    /// Append all of `frame`'s samples (its format and channels must match).
    pub(crate) fn push(&mut self, frame: &AVFrame) -> crate::Result<()> {
        // SAFETY: `extended_data` points at the frame's plane pointers, each
        // holding `nb_samples` samples of the FIFO's format, alive while borrowed.
        unsafe { self.0.write(frame.extended_data.cast_const(), frame.nb_samples) }
            .map_err(|source| crate::AvError::Ffmpeg { what: "queue samples", source })
    }

    /// Fill `frame` (allocated for `frame.nb_samples` samples) from the front.
    pub(crate) fn pop_into(&mut self, frame: &mut AVFrame) -> crate::Result<i32> {
        // SAFETY: the frame's buffers were allocated for `nb_samples` samples of
        // the FIFO's format and channels; read writes at most that many.
        unsafe { self.0.read(frame.extended_data.cast_const(), frame.nb_samples) }
            .map_err(|source| crate::AvError::Ffmpeg { what: "take samples", source })
    }
}

/// Zero the samples of `frame` from `from` up to `to` (interleaved s16, silence).
pub(crate) fn silence_after(frame: &mut AVFrame, from: i32, to: i32) -> crate::Result<()> {
    if frame.format != ffi::AV_SAMPLE_FMT_S16 || from >= to {
        return Ok(());
    }
    // SAFETY: the frame was allocated for `to` interleaved s16 samples per channel
    // in data[0]; av_samples_set_silence writes only that range.
    let code = unsafe {
        ffi::av_samples_set_silence(
            (&raw mut (*frame.as_mut_ptr()).data).cast(),
            from,
            to - from,
            frame.ch_layout().nb_channels,
            ffi::AV_SAMPLE_FMT_S16,
        )
    };
    if code < 0 {
        return Err(crate::AvError::Invalid(format!("av_samples_set_silence failed ({code})")));
    }
    Ok(())
}

// ---------------------------------------------------------------------------
// Opening an input that a flag can interrupt: FFmpeg checks the callback in
// every blocking network wait, so a cancelled play never hangs in a read.
// ---------------------------------------------------------------------------

unsafe extern "C" fn interrupted(opaque: *mut std::ffi::c_void) -> i32 {
    if opaque.is_null() {
        return 0;
    }
    // SAFETY: the opaque is the AtomicBool inside an Arc the Input keeps alive
    // for as long as its format context exists.
    let flag = unsafe { &*opaque.cast::<std::sync::atomic::AtomicBool>() };
    i32::from(flag.load(std::sync::atomic::Ordering::Relaxed))
}

/// The longest playlist read whole.
const PLAYLIST_LIMIT: usize = 32 << 20;

type IoOpen = unsafe extern "C" fn(
    *mut ffi::AVFormatContext,
    *mut *mut ffi::AVIOContext,
    *const std::ffi::c_char,
    std::ffi::c_int,
    *mut *mut ffi::AVDictionary,
) -> std::ffi::c_int;

/// What [`open_cut`] needs, for as long as the input lives: a live playlist is loaded again and
/// again.
pub(crate) struct Cutting {
    open: IoOpen,
    begin: f64,
    /// FFmpeg is still opening it: every playlist there is gets read now.
    opening: bool,
    /// Each live playlist that has parts, with the addresses it goes by: where it was asked for
    /// and where that led, for FFmpeg loads the first one it opens again from there.
    live: Vec<(Vec<Vec<u8>>, crate::parts::Parts)>,
    /// Seconds left out of the first playlist cut (the length FFmpeg reports misses them).
    first: Option<f64>,
    /// The fewest seconds left out of any (the earliest stream starts that much late).
    least: f64,
}

/// `io_open` of an input: FFmpeg's own, but a finished playlist is cut to begin at the wanted
/// moment (see [`crate::playlist`]) and a low-latency one lists its parts (see [`crate::parts`]).
unsafe extern "C" fn open_cut(
    context: *mut ffi::AVFormatContext,
    pb: *mut *mut ffi::AVIOContext,
    url: *const std::ffi::c_char,
    flags: std::ffi::c_int,
    options: *mut *mut ffi::AVDictionary,
) -> std::ffi::c_int {
    // SAFETY: `open_input` sets the opaque to a `Cutting` its caller keeps for as long as the
    // context; FFmpeg calls this only inside calls on the context, one at a time. The rest are
    // FFmpeg's own arguments, passed on to its own callback, which fills `pb` on success.
    unsafe {
        let cutting = &mut *(*context).opaque.cast::<Cutting>();
        let code = (cutting.open)(context, pb, url, flags, options);
        if code < 0 || flags & ffi::AVIO_FLAG_WRITE as i32 != 0 || !is_playlist(*pb) {
            return code;
        }
        let Some(text) = read_whole(*pb) else {
            return refuse(context, pb);
        };
        let set = |name: &CStr, to: i64| {
            if !(*context).priv_data.is_null() {
                ffi::av_opt_set_int((*context).priv_data, name.as_ptr(), to, 0);
            }
        };
        let readable = std::str::from_utf8(&text).ok();
        let address = CStr::from_ptr(url).to_bytes();
        let live = readable.and_then(|t| {
            if let Some((_, parts)) = cutting.live.iter_mut().find(|(names, _)| names.iter().any(|n| n == address)) {
                return parts.as_segments(t);
            }
            // One FFmpeg has begun to play as it is must stay as it is.
            let mut parts = cutting.opening.then(crate::parts::Parts::default)?;
            let listed = parts.as_segments(t)?;
            let names = std::iter::once(address.to_owned()).chain(led_to(*pb)).collect();
            cutting.live.push((names, parts));
            Some(listed)
        });
        // A playlist that comes over the connection of the one before it comes past this callback.
        // That must not be while there are more to change; the rest keep their connections.
        let more =
            !cutting.live.is_empty() || cutting.begin > 0.0 || readable.is_some_and(crate::playlist::lists_playlists);
        set(c"http_persistent", i64::from(!more));
        if let Some(text) = live {
            // It begins where playing should already: not some segments from its end.
            set(c"live_start_index", 0);
            return if put_back(*pb, text.as_bytes()) { code } else { refuse(context, pb) };
        }
        let cut =
            readable.filter(|_| cutting.begin > 0.0).and_then(|t| crate::playlist::beginning_at(t, cutting.begin));
        let text = match cut {
            Some((cut, skipped)) => {
                cutting.least = cutting.first.map_or(skipped, |_| cutting.least.min(skipped));
                cutting.first.get_or_insert(skipped);
                cut.into_bytes()
            }
            None => text,
        };
        if put_back(*pb, &text) { code } else { refuse(context, pb) }
    }
}

/// Close what was just opened and fail the opening.
unsafe fn refuse(context: *mut ffi::AVFormatContext, pb: *mut *mut ffi::AVIOContext) -> std::ffi::c_int {
    // SAFETY: `pb` holds a context FFmpeg's io_open just made for `context`.
    unsafe {
        if let Some(close) = (*context).io_close2 {
            close(context, *pb);
        }
        *pb = std::ptr::null_mut();
    }
    ffi::AVERROR_INVALIDDATA
}

/// Whether what `pb` (just opened) gives starts as a playlist does; nothing is consumed.
unsafe fn is_playlist(pb: *mut ffi::AVIOContext) -> bool {
    // SAFETY: a live context; reading one byte fills its buffer, and stepping back over that
    // byte stays inside it. `buf_ptr..buf_end` is what was read and not yet taken.
    unsafe {
        if (*pb).buf_ptr == (*pb).buf_end {
            ffi::avio_r8(pb);
            if (*pb).buf_ptr == (*pb).buffer {
                return false; // nothing came
            }
            (*pb).buf_ptr = (*pb).buf_ptr.sub(1);
        }
        let waiting = usize::try_from((*pb).buf_end.offset_from((*pb).buf_ptr)).unwrap_or(0);
        std::slice::from_raw_parts((*pb).buf_ptr, waiting).starts_with(crate::playlist::MARK.as_bytes())
    }
}

/// The address `pb` was redirected to, where it tells.
unsafe fn led_to(pb: *mut ffi::AVIOContext) -> Option<Vec<u8>> {
    let mut value: *mut u8 = std::ptr::null_mut();
    // SAFETY: a live context, searched for an option; what is found is a string made for this
    // call, copied and freed here.
    unsafe {
        let code = ffi::av_opt_get(pb.cast(), c"location".as_ptr(), ffi::AV_OPT_SEARCH_CHILDREN as i32, &raw mut value);
        if code < 0 || value.is_null() {
            return None;
        }
        let address = CStr::from_ptr(value.cast()).to_bytes().to_owned();
        ffi::av_free(value.cast());
        Some(address)
    }
}

/// The rest of `pb`; `None` if it fails or never ends.
unsafe fn read_whole(pb: *mut ffi::AVIOContext) -> Option<Vec<u8>> {
    let mut all = Vec::new();
    let mut part = [0_u8; 8 << 10];
    loop {
        // SAFETY: a live context, and a buffer of the length given.
        let read = unsafe { ffi::avio_read(pb, part.as_mut_ptr(), part.len() as i32) };
        match usize::try_from(read) {
            Ok(0) => return Some(all),
            Ok(read) if all.len() + read <= PLAYLIST_LIMIT => all.extend_from_slice(&part[..read]),
            Err(_) if read == ffi::AVERROR_EOF => return Some(all),
            _ => return None,
        }
    }
}

/// Make `text` what `pb`, read to its end, gives next.
unsafe fn put_back(pb: *mut ffi::AVIOContext, text: &[u8]) -> bool {
    // SAFETY: the buffer is replaced as avio_alloc_context documents it may be: by one from
    // av_malloc, the old one freed, with every pointer into it moved.
    unsafe {
        let buffer = ffi::av_malloc(text.len().max(1)).cast::<u8>();
        if buffer.is_null() {
            return false;
        }
        std::ptr::copy_nonoverlapping(text.as_ptr(), buffer, text.len());
        ffi::av_free((*pb).buffer.cast());
        (*pb).buffer = buffer;
        (*pb).buffer_size = text.len().max(1) as i32;
        (*pb).buf_ptr = buffer;
        (*pb).buf_end = buffer.add(text.len());
        (*pb).pos = text.len() as i64;
        (*pb).eof_reached = 0;
    }
    true
}

/// How an input's playlist was cut, in seconds.
#[derive(Clone, Copy, Debug)]
pub(crate) struct Cut {
    /// What the reported length misses.
    pub(crate) length: f64,
    /// How much later than the whole its first stream starts.
    pub(crate) start: f64,
}

/// Open `url` with demuxer/protocol `options`; `cancel` interrupts any wait. An HLS stream that
/// FFmpeg could not seek in is opened at the segment holding `begin`, and the cut is returned.
/// The [`Cutting`] must be kept until the context is gone.
pub(crate) fn open_input(
    url: &CStr,
    options: &[(std::ffi::CString, std::ffi::CString)],
    cancel: &std::sync::Arc<std::sync::atomic::AtomicBool>,
    begin: f64,
) -> crate::Result<(rsmpeg::avformat::AVFormatContextInput, Option<Cut>, Option<Box<Cutting>>)> {
    // SAFETY: a context is allocated here and handed to avformat_open_input,
    // which frees it on failure; on success it is wrapped (and then owned) by
    // AVFormatContextInput. The dictionary is built, passed and freed here. The
    // interrupt opaque points into `cancel`, which the caller keeps alive as
    // long as the context, as it does the boxed `cutting` once the context is
    // open (until then it lives here, past every way out).
    unsafe {
        let mut context = ffi::avformat_alloc_context();
        if context.is_null() {
            return Err(crate::AvError::Invalid("out of memory opening an input".into()));
        }
        (*context).interrupt_callback.callback = Some(interrupted);
        (*context).interrupt_callback.opaque = std::sync::Arc::as_ptr(cancel).cast_mut().cast();
        let plain = (*context).io_open;
        // A local playlist is not live: nothing to do for a file played from its beginning.
        let wanted = begin > 0.0 || url.to_bytes().starts_with(b"http");
        let mut cutting = plain
            .filter(|_| wanted)
            .map(|open| Box::new(Cutting { open, begin, opening: true, live: Vec::new(), first: None, least: 0.0 }));
        if let Some(cutting) = cutting.as_mut() {
            (*context).opaque = std::ptr::from_mut(&mut **cutting).cast();
            (*context).io_open = Some(open_cut);
        }
        let mut dict: *mut ffi::AVDictionary = std::ptr::null_mut();
        for (key, value) in options {
            if ffi::av_dict_set(&raw mut dict, key.as_ptr(), value.as_ptr(), 0) < 0 {
                ffi::av_dict_free(&raw mut dict);
                ffi::avformat_free_context(context);
                return Err(crate::AvError::Invalid("an input option was refused".into()));
            }
        }
        let code = ffi::avformat_open_input(&raw mut context, url.as_ptr(), std::ptr::null(), &raw mut dict);
        ffi::av_dict_free(&raw mut dict);
        if code < 0 {
            return Err(crate::AvError::Ffmpeg {
                what: "open input",
                source: rsmpeg::error::RsmpegError::AVError(code),
            });
        }
        let input = rsmpeg::avformat::AVFormatContextInput::from_raw(
            std::ptr::NonNull::new(context).expect("opened contexts are not null"),
        );
        if let Some(cutting) = cutting.as_mut() {
            cutting.opening = false;
        }
        let cut = cutting.as_ref().and_then(|c| c.first.map(|length| Cut { length, start: c.least }));
        let code = ffi::avformat_find_stream_info(context, std::ptr::null_mut());
        if code < 0 {
            return Err(crate::AvError::Ffmpeg {
                what: "read stream info",
                source: rsmpeg::error::RsmpegError::AVError(code),
            });
        }
        Ok((input, cut, cutting))
    }
}

/// A resampler configured from an output template and an input frame, so its
/// layouts match the frames exactly (the decoder's layout order included).
pub(crate) fn resampler_for(output: &AVFrame, input: &AVFrame) -> crate::Result<rsmpeg::swresample::SwrContext> {
    // SAFETY: swr_alloc makes a context owned here; swr_config_frame only reads
    // the two live frames; on any failure the context is freed before returning,
    // on success it is wrapped and then owned by SwrContext.
    unsafe {
        let mut context = ffi::swr_alloc();
        if context.is_null() {
            return Err(crate::AvError::Invalid("out of memory for a resampler".into()));
        }
        let mut code = ffi::swr_config_frame(context, output.as_ptr(), input.as_ptr());
        if code >= 0 {
            code = ffi::swr_init(context);
        }
        if code < 0 {
            ffi::swr_free(&raw mut context);
            return Err(crate::AvError::Ffmpeg {
                what: "audio converter",
                source: rsmpeg::error::RsmpegError::AVError(code),
            });
        }
        Ok(rsmpeg::swresample::SwrContext::from_raw(std::ptr::NonNull::new(context).expect("checked above")))
    }
}

pub(crate) fn codec_name(id: ffi::AVCodecID) -> String {
    // SAFETY: FFmpeg returns a static NUL-terminated name, even for unknown codecs.
    unsafe { CStr::from_ptr(ffi::avcodec_get_name(id)) }.to_string_lossy().into_owned()
}

pub(crate) fn bitmap(id: ffi::AVCodecID) -> bool {
    // SAFETY: the descriptor is static if present.
    unsafe { ffi::avcodec_descriptor_get(id).as_ref() }
        .is_some_and(|d| d.props & ffi::AV_CODEC_PROP_BITMAP_SUB as i32 != 0)
}

pub(crate) fn tag(stream: &ffi::AVStream, key: &CStr) -> Option<String> {
    // SAFETY: the stream owns the dictionary and its strings throughout the copy.
    unsafe {
        let entry = ffi::av_dict_get(stream.metadata, key.as_ptr(), std::ptr::null(), 0).as_ref()?;
        Some(CStr::from_ptr(entry.value).to_string_lossy().into_owned())
    }
}
