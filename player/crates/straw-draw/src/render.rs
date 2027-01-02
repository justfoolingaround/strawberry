#![allow(clippy::many_single_char_names)] // Conventional pixel coordinates and YUV components.
use crate::{DrawError, Picture, Script, blend, ffi};

/// Pixel rectangle with exclusive right and bottom edges.
#[derive(Clone, Copy, Debug, PartialEq, Eq, Default)]
pub struct Rect {
    /// Left edge.
    pub x: i32,
    /// Top edge.
    pub y: i32,
    /// Columns.
    pub width: u32,
    /// Rows.
    pub height: u32,
}
impl Rect {
    pub(crate) fn clip(self, w: u32, h: u32) -> Option<(usize, usize, usize, usize)> {
        let x = self.x.max(0) as usize;
        let y = self.y.max(0) as usize;
        let right = self.x.saturating_add_unsigned(self.width).max(0) as usize;
        let bottom = self.y.saturating_add_unsigned(self.height).max(0) as usize;
        let r = right.min(w as usize);
        let b = bottom.min(h as usize);
        (x < r && y < b).then_some((x, y, r, b))
    }
}
/// Layout of video inside an output frame.
#[derive(Clone, Copy, Debug)]
pub struct Canvas {
    /// Frame width.
    pub width: u32,
    /// Frame height.
    pub height: u32,
    /// Video rectangle excluding padding.
    pub active: Rect,
    /// Display width of a sample divided by its height.
    pub sample_aspect: f64,
}
/// Owns one libass track and its glyph caches.
pub struct Renderer {
    ass: ffi::Ass,
    canvas: Canvas,
}
impl Renderer {
    /// Bind a script to a fixed output geometry.
    pub fn new(script: &Script, canvas: Canvas) -> Result<Self, DrawError> {
        let v = canvas.active;
        if canvas.width > 16384
            || canvas.height > 16384
            || v.width == 0
            || v.height == 0
            || v.x < 0
            || v.y < 0
            || v.width > canvas.width.saturating_sub(v.x as u32)
            || v.height > canvas.height.saturating_sub(v.y as u32)
            || !(0.001..=1000.).contains(&canvas.sample_aspect)
        {
            return Err(DrawError::Invalid);
        }
        Ok(Self { ass: ffi::Ass::new(script, canvas)?, canvas })
    }
    /// Add a line to a script made of [`Event`]s, as its stream brings them.
    pub fn add(&mut self, event: &crate::Event) -> Result<(), DrawError> {
        event.check()?;
        self.ass.add(event);
        Ok(())
    }
    /// Borrow the image list until the next frame.
    pub fn render(&mut self, at_ms: i64) -> Overlay<'_> {
        let (images, changed) = self.ass.frame(at_ms);
        Overlay { images, changed, canvas: self.canvas }
    }
}
/// Cached bitmaps for a single timestamp.
pub struct Overlay<'a> {
    images: ffi::Images<'a>,
    changed: bool,
    canvas: Canvas,
}
impl Overlay<'_> {
    /// Whether no bitmap intersects the frame.
    #[must_use]
    pub fn is_empty(&self) -> bool {
        self.bounds().is_none()
    }
    /// Includes position-only changes.
    #[must_use]
    pub fn changed(&self) -> bool {
        self.changed
    }
    /// Conservative frame bounds including shared chroma samples.
    #[must_use]
    pub fn bounds(&self) -> Option<Rect> {
        let w = self.canvas.width as usize;
        let h = self.canvas.height as usize;
        let (mut l, mut t, mut r, mut b) = (w, h, 0, 0);
        for m in self.images.clone() {
            if let Some((x, y, end, bottom)) = m.rect.clip(self.canvas.width, self.canvas.height) {
                l = l.min(x & !1);
                t = t.min(y & !1);
                r = r.max((end + 1) & !1);
                b = b.max((bottom + 1) & !1);
            }
        }
        (l < r).then(|| Rect { x: l as i32, y: t as i32, width: (r.min(w) - l) as u32, height: (b.min(h) - t) as u32 })
    }
    /// Composite in libass painter order.
    pub fn blend(&self, picture: &mut Picture<'_>) {
        for mask in self.images.clone() {
            blend::mask(&mask, picture);
        }
    }
}
