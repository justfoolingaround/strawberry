#![allow(clippy::many_single_char_names)] // Conventional pixel coordinates and YUV components.
use crate::{DrawError, Rect, ffi::Mask};

/// RGB to YCbCr coefficients.
#[derive(Clone, Copy, Debug)]
pub enum Matrix {
    /// SD.
    Bt601,
    /// HD.
    Bt709,
    /// UHD non-constant luminance.
    Bt2020,
}
/// Digital code range.
#[derive(Clone, Copy, Debug)]
pub enum Range {
    /// Studio swing.
    Limited,
    /// Full swing.
    Full,
}
/// A positive-stride plane.
pub struct Plane<'a> {
    /// Bytes beginning at the first pixel.
    pub data: &'a mut [u8],
    /// Pitch in bytes.
    pub stride: usize,
}
/// Supported 8-bit layouts.
pub enum Planes<'a> {
    /// Separate chroma.
    Yuv420p {
        /// Luma.
        y: Plane<'a>,
        /// Cb.
        u: Plane<'a>,
        /// Cr.
        v: Plane<'a>,
    },
    /// Interleaved chroma.
    Nv12 {
        /// Luma.
        y: Plane<'a>,
        /// CbCr pairs.
        uv: Plane<'a>,
    },
}
/// Writable video frame. Invalid plane sizes leave the frame untouched.
pub struct Picture<'a> {
    /// Luma width.
    pub width: u32,
    /// Luma height.
    pub height: u32,
    /// Frame storage.
    pub planes: Planes<'a>,
    /// Colour transform.
    pub matrix: Matrix,
    /// Code range.
    pub range: Range,
}
impl Plane<'_> {
    fn fits(&self, w: usize, h: usize) -> bool {
        self.stride >= w
            && self.stride.checked_mul(h - 1).and_then(|n| n.checked_add(w)).is_some_and(|n| n <= self.data.len())
    }
}
impl Picture<'_> {
    fn valid(&self) -> bool {
        let (w, h) = (self.width as usize, self.height as usize);
        if w == 0 || h == 0 || w > i32::MAX as usize || h > i32::MAX as usize {
            return false;
        }
        let (cw, ch) = (w.div_ceil(2), h.div_ceil(2));
        match &self.planes {
            Planes::Yuv420p { y, u, v } => y.fits(w, h) && u.fits(cw, ch) && v.fits(cw, ch),
            Planes::Nv12 { y, uv } => y.fits(w, h) && uv.fits(cw * 2, ch),
        }
    }
}
// Treat ASS colours as RGB even with a YCbCr Matrix header. The destination
// determines the transform so videos with different metadata stay consistent.
fn convert([red, green, blue]: [u8; 3], matrix: Matrix, range: Range) -> [u8; 3] {
    let (kr, kb) = match matrix {
        Matrix::Bt601 => (0.299, 0.114),
        Matrix::Bt709 => (0.2126, 0.0722),
        Matrix::Bt2020 => (0.2627, 0.0593),
    };
    let (offset, ys, cs) = match range {
        Range::Limited => (16., 219. / 255., 224. / 255.),
        Range::Full => (0., 1., 1.),
    };
    let y = kr * f64::from(red) + (1. - kr - kb) * f64::from(green) + kb * f64::from(blue);
    [
        offset + ys * y,
        128. + cs * (f64::from(blue) - y) / (2. - 2. * kb),
        128. + cs * (f64::from(red) - y) / (2. - 2. * kr),
    ]
    .map(|v| v.round() as u8)
}

type Clip = (usize, usize, usize, usize);
fn source(p: usize, origin: i32) -> usize {
    p.wrapping_sub(origin as usize)
}
fn mix(dst: &mut u8, alpha: u32, value: u32, scale: u32) {
    *dst = ((u32::from(*dst) * (scale - alpha) + value + scale / 2) / scale) as u8;
}
fn luma(pic: &mut Picture<'_>, (x, y, r, b): Clip, mut row: impl FnMut(usize, &mut [u8])) {
    let (Planes::Yuv420p { y: plane, .. } | Planes::Nv12 { y: plane, .. }) = &mut pic.planes;
    for j in y..b {
        let start = j * plane.stride;
        row(j, &mut plane.data[start + x..start + r]);
    }
}
// Average over actual picture samples, counting uncovered pixels as transparent.
fn chroma(pic: &mut Picture<'_>, (x, y, r, b): Clip, mut sample: impl FnMut(usize, usize, usize, usize) -> [u32; 3]) {
    for j in y / 2..b.div_ceil(2) {
        let top = j * 2;
        let bottom = (top + 2).min(pic.height as usize);
        for i in x / 2..r.div_ceil(2) {
            let left = i * 2;
            let right = (left + 2).min(pic.width as usize);
            let [a, u, v] = sample(left.max(x), top.max(y), right.min(r), bottom.min(b));
            if a == 0 {
                continue;
            }
            let scale = ((bottom - top) * (right - left)) as u32 * 65025;
            let (cb, cr) = match &mut pic.planes {
                Planes::Yuv420p { u, v, .. } => (&mut u.data[j * u.stride + i], &mut v.data[j * v.stride + i]),
                Planes::Nv12 { uv, .. } => {
                    let (before, after) = uv.data.split_at_mut(j * uv.stride + i * 2 + 1);
                    (&mut before[j * uv.stride + i * 2], &mut after[0])
                }
            };
            mix(cb, a, u, scale);
            mix(cr, a, v, scale);
        }
    }
}
pub(crate) fn mask(m: &Mask<'_>, pic: &mut Picture<'_>) {
    let [red, green, blue, inverse] = m.color.to_be_bytes();
    let rgb = convert([red, green, blue], pic.matrix, pic.range);
    solid(pic, m.rect, rgb, 255 - inverse, Some(m));
}
fn solid(pic: &mut Picture<'_>, rect: Rect, color: [u8; 3], opacity: u8, mask: Option<&Mask<'_>>) {
    let Some(clip) = rect.clip(pic.width, pic.height) else { return };
    if opacity == 0 || !pic.valid() {
        return;
    }
    let [y, u, v] = color.map(u32::from);
    let alpha = u32::from(opacity);
    let row = |m: &Mask<'_>, x: usize, j: usize| source(j, rect.y) * m.stride + source(x, rect.x);
    luma(pic, clip, |j, dst| {
        if let Some(m) = mask {
            let start = row(m, clip.0, j);
            let src = &m.data[start..start + dst.len()];
            if src.iter().all(|&b| b == 0) {
                return;
            }
            for (d, &coverage) in dst.iter_mut().zip(src) {
                let a = u32::from(coverage) * alpha;
                mix(d, a, y * a, 65025);
            }
        } else {
            for d in dst {
                mix(d, alpha, y * alpha, 255);
            }
        }
    });
    let edges = |pic: &mut Picture<'_>, clip| {
        chroma(pic, clip, |x, t, r, b| {
            let a = if let Some(m) = mask {
                let mut sum = 0;
                for j in t..b {
                    let start = row(m, x, j);
                    sum += u32::from(m.data[start]);
                    if r - x == 2 {
                        sum += u32::from(m.data[start + 1]);
                    }
                }
                sum * alpha
            } else {
                alpha * 255 * ((r - x) * (b - t)) as u32
            };
            [a, u * a, v * a]
        });
    };
    let (left, top, right, bottom) = clip;
    let inner = ((left + 1) & !1, (top + 1) & !1, right & !1, bottom & !1);
    let Some(m) = mask else { return edges(pic, clip) };
    let (l, t, r, b) = inner;
    if l >= r || t >= b {
        return edges(pic, clip);
    }
    if top < t {
        edges(pic, (left, top, right, t));
    }
    if bottom > b {
        edges(pic, (left, b, right, bottom));
    }
    if left < l {
        edges(pic, (left, t, l, b));
    }
    if right > r {
        edges(pic, (r, t, right, b));
    }
    full_tiles(pic, m, inner, alpha, [u, v]);
}

// Even-aligned interior has a constant divisor and no per-pixel edge checks.
fn full_tiles(pic: &mut Picture<'_>, m: &Mask<'_>, (l, t, r, b): Clip, alpha: u32, [cb, cr]: [u32; 2]) {
    for j in (t..b).step_by(2) {
        let start = source(j, m.rect.y) * m.stride + source(l, m.rect.x);
        let row = |i| &m.data[i..i + (r - l)];
        let top = row(start);
        let bottom = row(start + m.stride);
        if top.iter().chain(bottom).all(|&p| p == 0) {
            continue;
        }
        let pairs = top.as_chunks::<2>().0.iter().zip(bottom.as_chunks::<2>().0);
        let coverage =
            pairs.map(|(&[a, b], &[c, d])| (u32::from(a) + u32::from(b) + u32::from(c) + u32::from(d)) * alpha);
        match &mut pic.planes {
            Planes::Nv12 { uv, .. } => {
                let base = j / 2 * uv.stride;
                let dst = uv.data[base + l..base + r].as_chunks_mut::<2>().0;
                for ([u, v], a) in dst.iter_mut().zip(coverage) {
                    mix(u, a, cb * a, 260_100);
                    mix(v, a, cr * a, 260_100);
                }
            }
            Planes::Yuv420p { u, v, .. } => {
                let x = j / 2 * u.stride;
                let y = j / 2 * v.stride;
                let us = &mut u.data[x + l / 2..x + r / 2];
                let vs = &mut v.data[y + l / 2..y + r / 2];
                for ((u, v), a) in us.iter_mut().zip(vs).zip(coverage) {
                    mix(u, a, cb * a, 260_100);
                    mix(v, a, cr * a, 260_100);
                }
            }
        }
    }
}
/// Darken a region by amount/255.
pub fn dim(pic: &mut Picture<'_>, rect: Rect, amount: u8) {
    solid(pic, rect, [if matches!(pic.range, Range::Limited) { 16 } else { 0 }, 128, 128], amount, None);
}

/// Premultiplied YUVA with one chroma pair per 2x2 tile.
pub struct Sprite {
    width: u32,
    height: u32,
    ya: Vec<[u16; 2]>,
    uv: Vec<[u8; 2]>,
}
impl Sprite {
    /// Convert tightly packed straight RGBA for a matching destination.
    pub fn from_rgba(data: &[u8], width: u32, height: u32, matrix: Matrix, range: Range) -> Result<Self, DrawError> {
        let w = width as usize;
        let h = height as usize;
        if w == 0
            || h == 0
            || data.len() > 64 << 20
            || w.checked_mul(h).and_then(|n| n.checked_mul(4)) != Some(data.len())
        {
            return Err(DrawError::Invalid);
        }
        let mut ya = vec![[0; 2]; w * h];
        let mut uv = Vec::with_capacity(w.div_ceil(2) * h.div_ceil(2));
        for j in (0..h).step_by(2) {
            for i in (0..w).step_by(2) {
                let (mut cb, mut cr, mut total) = (0, 0, 0);
                for row in j..(j + 2).min(h) {
                    for col in i..(i + 2).min(w) {
                        let k = row * w + col;
                        let p = &data[k * 4..];
                        let [y, u, v] = convert([p[0], p[1], p[2]], matrix, range);
                        let a = u16::from(p[3]);
                        ya[k] = [u16::from(y) * a, a];
                        cb += u32::from(u) * u32::from(a);
                        cr += u32::from(v) * u32::from(a);
                        total += u32::from(a);
                    }
                }
                uv.push([cb, cr].map(|c| ((c + total / 2) / total.max(1)) as u8));
            }
        }
        Ok(Self { width, height, ya, uv })
    }
}
/// Composite a sprite, including at odd or off-screen positions.
pub fn blend_sprite(sprite: &Sprite, x: i32, y: i32, opacity: u8, pic: &mut Picture<'_>) {
    let rect = Rect { x, y, width: sprite.width, height: sprite.height };
    let Some(clip) = rect.clip(pic.width, pic.height) else { return };
    if opacity == 0 || !pic.valid() {
        return;
    }
    let w = sprite.width as usize;
    let op = u32::from(opacity);
    luma(pic, clip, |j, dst| {
        let start = source(j, y) * w + source(clip.0, x);
        for (d, &[l, a]) in dst.iter_mut().zip(&sprite.ya[start..]) {
            mix(d, u32::from(a) * op, u32::from(l) * op, 65025);
        }
    });
    chroma(pic, clip, |l, t, r, b| {
        let mut sum = [0; 3];
        for j in t..b {
            for i in l..r {
                let (sx, sy) = (source(i, x), source(j, y));
                let a = u32::from(sprite.ya[sy * w + sx][1]) * op;
                let [u, v] = sprite.uv[sy / 2 * w.div_ceil(2) + sx / 2];
                sum[0] += a;
                sum[1] += u32::from(u) * a;
                sum[2] += u32::from(v) * a;
            }
        }
        sum
    });
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn clipping_and_chroma() {
        for x in -3..=5 {
            for y in -3..=5 {
                let mut luma = [16; 25];
                let mut u = [128; 9];
                let mut v = [128; 9];
                let mut nv = [128; 18];
                let mut other = luma;
                let mask =
                    Mask { rect: Rect { x, y, width: 3, height: 3 }, stride: 4, color: 0xff00_0000, data: &[255; 11] };
                for planes in [
                    Planes::Yuv420p {
                        y: Plane { data: &mut luma, stride: 5 },
                        u: Plane { data: &mut u, stride: 3 },
                        v: Plane { data: &mut v, stride: 3 },
                    },
                    Planes::Nv12 { y: Plane { data: &mut other, stride: 5 }, uv: Plane { data: &mut nv, stride: 6 } },
                ] {
                    super::mask(
                        &mask,
                        &mut Picture { width: 5, height: 5, planes, matrix: Matrix::Bt709, range: Range::Limited },
                    );
                }
                assert_eq!(luma, other);
                for j in 0..5 {
                    for i in 0..5 {
                        let inside = (x..x + 3).contains(&i) && (y..y + 3).contains(&j);
                        assert_eq!(luma[(j * 5 + i) as usize], if inside { 63 } else { 16 });
                    }
                }
                for i in 0..9 {
                    assert_eq!([u[i], v[i]], nv[i * 2..i * 2 + 2]);
                    let mut covered = 0;
                    let mut total = 0;
                    for row in i / 3 * 2..(i / 3 * 2 + 2).min(5) {
                        for col in i % 3 * 2..(i % 3 * 2 + 2).min(5) {
                            total += 1;
                            covered += usize::from(luma[row * 5 + col] == 63);
                        }
                    }
                    assert_eq!(v[i] as usize, 128 + 112 * covered / total);
                }
            }
        }
    }
    #[test]
    fn partial_coverage() {
        let mut y = [0; 6];
        let mut uv = [128; 2];
        let bitmap = Mask {
            rect: Rect { x: 0, y: 0, width: 2, height: 2 },
            stride: 3,
            color: 0xff00_007f,
            data: &[255, 0, 42, 0, 255],
        };
        mask(
            &bitmap,
            &mut Picture {
                width: 2,
                height: 2,
                matrix: Matrix::Bt601,
                range: Range::Full,
                planes: Planes::Nv12 { y: Plane { data: &mut y, stride: 4 }, uv: Plane { data: &mut uv, stride: 2 } },
            },
        );
        assert_eq!(y, [38, 0, 0, 0, 0, 38]);
        assert_eq!(uv, [117, 160]);
        assert_eq!(convert([255, 0, 0], Matrix::Bt2020, Range::Limited), [74, 97, 240]);
    }
    #[test]
    fn invalid_pitch() {
        let mut y = [255; 4];
        let mut uv = [42; 2];
        let mut pic = Picture {
            width: 2,
            height: 2,
            matrix: Matrix::Bt709,
            range: Range::Limited,
            planes: Planes::Nv12 {
                y: Plane { data: &mut y, stride: usize::MAX },
                uv: Plane { data: &mut uv, stride: 2 },
            },
        };
        dim(&mut pic, Rect { x: 0, y: 0, width: 2, height: 2 }, 255);
        assert_eq!(y, [255; 4]);
        assert_eq!(uv, [42; 2]);
    }
    #[test]
    fn sprite_and_dim() {
        let sprite = Sprite::from_rgba(&[255, 0, 0, 255], 1, 1, Matrix::Bt709, Range::Limited).unwrap();
        let mut y = [16; 4];
        let mut uv = [128; 2];
        let mut pic = Picture {
            width: 2,
            height: 2,
            matrix: Matrix::Bt709,
            range: Range::Limited,
            planes: Planes::Nv12 { y: Plane { data: &mut y, stride: 2 }, uv: Plane { data: &mut uv, stride: 2 } },
        };
        blend_sprite(&sprite, 1, 1, 255, &mut pic);
        if let Planes::Nv12 { y, uv } = &pic.planes {
            assert_eq!(y.data, [16, 16, 16, 63]);
            assert_eq!(uv.data, [122, 156]);
        }
        dim(&mut pic, Rect { x: 0, y: 0, width: 2, height: 2 }, 255);
        assert_eq!(y, [16; 4]);
        assert_eq!(uv, [128; 2]);
    }
}
