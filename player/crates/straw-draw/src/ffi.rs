#![allow(unsafe_code)]
use crate::{Canvas, DrawError, Script};
use libloading::Library;
use std::{
    ffi::{CString, c_char, c_void},
    ptr::{null, null_mut},
    slice,
};

type Handle = *mut c_void;
// Linux AArch64 va_list is a struct passed by value. x86_64 uses an array
// parameter, which decays to a pointer.
#[cfg(target_arch = "aarch64")]
#[repr(C)]
struct Args {
    stack: Handle,
    gr_top: Handle,
    vr_top: Handle,
    gr_offs: i32,
    vr_offs: i32,
}
#[cfg(not(target_arch = "aarch64"))]
type Args = Handle;
type Message = extern "C" fn(i32, *const c_char, Args, Handle);
extern "C" fn message(level: i32, _format: *const c_char, _args: Args, _data: Handle) {
    if level <= 2 {
        tracing::debug!(level, "libass diagnostic");
    }
}

// Only this prefix of ASS_Image is read. Track, Style and Event stay opaque.
#[repr(C)]
struct Image {
    w: i32,
    h: i32,
    stride: i32,
    bitmap: *const u8,
    color: u32,
    x: i32,
    y: i32,
    next: *const Image,
}
macro_rules! api {
    ($($name:ident($($arg:ty),*) $(-> $ret:ty)?;)+) => {
        struct Api {
            $($name: unsafe extern "C" fn($($arg),*) $(-> $ret)?,)+
            _library: Library,
        }

        impl Api {
            fn load() -> Result<Self, DrawError> {
                // SAFETY: trusted system sonames, version probe has a stable signature.
                // Symbols use the checked 0.17 ABI and stay loaded for the lifetime of Api.
                unsafe {
                    let lib = Library::new("libass.so.9").or_else(|_| Library::new("libass.so"))?;
                    let version = lib.get::<unsafe extern "C" fn() -> i32>(b"ass_library_version")?();
                    if !(0x0170_0000..0x0180_0000).contains(&version) {
                        return Err(DrawError::Version(version));
                    }
                    Ok(Self {
                        $($name: *lib.get(concat!("ass_", stringify!($name)).as_bytes())?,)+
                        _library: lib,
                    })
                }
            }
        }
    };
}
api! {
    library_init() -> Handle;
    library_done(Handle);
    set_message_cb(Handle, Message, Handle);
    renderer_init(Handle) -> Handle;
    renderer_done(Handle);
    new_track(Handle) -> Handle;
    free_track(Handle);
    read_memory(Handle, *mut c_char, usize, *mut c_char) -> Handle;
    process_codec_private(Handle, *mut c_char, i32);
    process_chunk(Handle, *mut c_char, i32, i64, i64);
    set_check_readorder(Handle, i32);
    add_font(Handle, *const c_char, *const c_char, i32);
    set_fonts(Handle, *const c_char, *const c_char, i32, *const c_char, i32);
    set_frame_size(Handle, i32, i32);
    set_storage_size(Handle, i32, i32);
    set_margins(Handle, i32, i32, i32, i32);
    set_use_margins(Handle, i32);
    set_pixel_aspect(Handle, f64);
    render_frame(Handle, Handle, i64, *mut i32) -> *const Image;
}

pub(crate) struct Ass {
    api: Api,
    lib: Handle,
    renderer: Handle,
    track: Handle,
}
// SAFETY: each instance exclusively owns an independent libass library and its children.
unsafe impl Send for Ass {}
impl Drop for Ass {
    fn drop(&mut self) {
        // SAFETY: release only successfully created objects in dependency order.
        unsafe {
            if !self.track.is_null() {
                (self.api.free_track)(self.track);
            }
            if !self.renderer.is_null() {
                (self.api.renderer_done)(self.renderer);
            }
            (self.api.library_done)(self.lib);
        }
    }
}
impl Ass {
    pub(crate) fn probe() -> Result<(), DrawError> {
        Self::open().map(drop)
    }
    fn open() -> Result<Self, DrawError> {
        let api = Api::load()?;
        // SAFETY: validate each constructor before using its result.
        unsafe {
            let lib = (api.library_init)();
            if lib.is_null() {
                return Err(DrawError::Native);
            }
            (api.set_message_cb)(lib, message, null_mut());
            let renderer = (api.renderer_init)(lib);
            let result = Self { api, lib, renderer, track: null_mut() };
            if renderer.is_null() {
                return Err(DrawError::Native);
            }
            Ok(result)
        }
    }
    pub(crate) fn new(script: &Script, c: Canvas) -> Result<Self, DrawError> {
        let mut this = Self::open()?;
        let a = &this.api;
        let r = this.renderer;
        let v = c.active;
        let mut header = script.header.as_bytes().to_vec();
        header.push(0);
        // SAFETY: geometry was checked by Renderer. libass copies inputs synchronously,
        // all packet lengths fit int and each mutable buffer lives through its call.
        unsafe {
            for f in &script.fonts {
                let name = CString::new(f.name.as_str()).map_err(|_| DrawError::Invalid)?;
                (a.add_font)(this.lib, name.as_ptr(), f.data.as_ptr().cast(), f.data.len() as i32);
            }
            (a.set_frame_size)(r, c.width as i32, c.height as i32);
            (a.set_storage_size)(r, v.width as i32, v.height as i32);
            (a.set_margins)(r, v.y, (c.height - v.height) as i32 - v.y, v.x, (c.width - v.width) as i32 - v.x);
            (a.set_use_margins)(r, i32::from(script.plain));
            (a.set_pixel_aspect)(r, c.sample_aspect);
            (a.set_fonts)(r, null(), c"sans-serif".as_ptr(), 1, null(), 1);
            if let Some(events) = &script.packets {
                this.track = (a.new_track)(this.lib);
                if this.track.is_null() {
                    return Err(DrawError::Native);
                }
                (a.process_codec_private)(this.track, header.as_mut_ptr().cast(), (header.len() - 1) as i32);
                // ReadOrder is untrusted and can otherwise size a sparse duplicate bitmap.
                (a.set_check_readorder)(this.track, 0);
                for e in events {
                    this.add(e);
                }
            } else {
                this.track = (a.read_memory)(this.lib, header.as_mut_ptr().cast(), header.len() - 1, null_mut());
                if this.track.is_null() {
                    return Err(DrawError::Native);
                }
            }
        }
        Ok(this)
    }
    /// Add one checked event to a track made of packets.
    pub(crate) fn add(&mut self, event: &crate::Event) {
        let mut buf = event.chunk.clone();
        if !buf.is_empty() {
            // SAFETY: the track is live, libass copies the chunk, whose length fits an int.
            unsafe {
                (self.api.process_chunk)(
                    self.track,
                    buf.as_mut_ptr().cast(),
                    buf.len() as i32,
                    event.start_ms,
                    event.duration_ms,
                );
            }
        }
    }
    pub(crate) fn frame(&mut self, time: i64) -> (Images<'_>, bool) {
        let mut changed = 0;
        // SAFETY: Images borrows the renderer exclusively until all image views expire.
        let next = unsafe { (self.api.render_frame)(self.renderer, self.track, time, &raw mut changed) };
        (Images { next, _owner: self }, changed != 0)
    }
}
#[derive(Clone)]
pub(crate) struct Images<'a> {
    next: *const Image,
    _owner: &'a Ass,
}
pub(crate) struct Mask<'a> {
    pub data: &'a [u8],
    pub stride: usize,
    pub color: u32,
    pub rect: crate::Rect,
}
impl<'a> Iterator for Images<'a> {
    type Item = Mask<'a>;
    fn next(&mut self) -> Option<Self::Item> {
        while !self.next.is_null() {
            // SAFETY: immutable libass list, valid until next render or teardown.
            let i = unsafe { &*self.next };
            self.next = i.next;
            if i.w <= 0 || i.h <= 0 || i.stride < i.w || i.bitmap.is_null() {
                continue;
            }
            let stride = i.stride as usize;
            let len = stride.checked_mul(i.h as usize - 1)?.checked_add(i.w as usize)?;
            if len > isize::MAX as usize {
                return None;
            }
            // SAFETY: libass guarantees stride between rows but no trailing padding.
            let data = unsafe { slice::from_raw_parts(i.bitmap, len) };
            return Some(Mask {
                data,
                stride,
                color: i.color,
                rect: crate::Rect { x: i.x, y: i.y, width: i.w as u32, height: i.h as u32 },
            });
        }
        None
    }
}
