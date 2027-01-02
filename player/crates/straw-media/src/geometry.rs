use crate::Rational;

/// Raster width and height, both positive.
pub type Size = (u32, u32);

/// Scale filter choice.
#[derive(Clone, Copy, Debug, PartialEq, Eq, Default)]
pub enum Scale {
    /// Default cubic filter.
    #[default]
    Bicubic,

    /// Linear filter.
    Bilinear,

    /// Fast linear filter.
    FastBilinear,
}

/// Frame characteristics. Include the complete value in the graph cache key.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub struct Source<'a> {
    /// Storage dimensions.
    pub coded: Size,

    /// Visible extent from top left.
    pub display: Option<Size>,

    /// Sample aspect ratio.
    pub sar: Rational,

    /// Pixel format name.
    pub format: &'a str,

    /// Colour range code, 2 means full.
    pub range: u8,
}

/// Announced canvas and filter.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub struct Target {
    /// Output dimensions.
    pub size: Size,

    /// Interpolation method.
    pub mode: Scale,
}

/// Black padded square-pixel yuv420p output. Carry PTS, time base and colour space through.
#[derive(Debug, PartialEq, Eq)]
pub struct FitPlan {
    /// Top-left visible crop.
    pub visible: Size,

    /// Scaled active raster.
    pub active: Size,

    /// Left, top, right and bottom padding before chroma alignment.
    pub pad: [u32; 4],

    /// When set, scale with TV output range. Otherwise preserve non-full range.
    pub scale: Option<Scale>,
    /// Output range code, 1 for limited and 0 for unspecified.
    pub range: u8,
    /// Output sample aspect ratio.
    pub sar: Rational,
    /// Output pixel format.
    pub format: &'static str,
}

/// Fit display aspect to a positive canvas, rounding scaled dimensions half up.
#[must_use]
pub fn geometry(source: Source<'_>, target: Target) -> FitPlan {
    let (w, h) = source
        .display
        .filter(|&(x, y)| x > 0 && y > 0 && x <= source.coded.0 && y <= source.coded.1)
        .unwrap_or(source.coded);
    let (x, y) = target.size;
    assert!(w > 0 && h > 0 && x > 0 && y > 0);
    let aspect_width = u128::from(w) * u128::from(source.sar.num.get());
    let aspect_height = u128::from(h) * u128::from(source.sar.den.get());
    let sw = ((u128::from(y) * aspect_width + aspect_height / 2) / aspect_height).clamp(1, x.into()) as u32;
    let sh = ((u128::from(x) * aspect_height + aspect_width / 2) / aspect_width).clamp(1, y.into()) as u32;
    let dx = x - sw;
    let dy = y - sh;
    let skip = source.format == "yuv420p"
        && source.range != 2
        && source.sar.num == source.sar.den
        && (w, h) == (sw, sh)
        && (w == x || h == y);
    FitPlan {
        visible: (w, h),
        active: (sw, sh),
        pad: [dx / 2, dy / 2, dx - dx / 2, dy - dy / 2],
        scale: (!skip).then_some(target.mode),
        range: if skip { source.range } else { 1 },
        sar: Rational::new(1, 1),
        format: "yuv420p",
    }
}

/// How to obtain software pixels when fitting hardware pictures.
#[derive(Debug, PartialEq, Eq)]
pub enum Transfer {
    /// No downscale needed.
    Direct,

    /// Copy visible rows with original timing and colour metadata once after selection.
    CopyOut,

    /// Select threaded software decoding.
    Software,
}

/// Choose decoder path before opening.
#[must_use]
pub fn transfer(v4l2: bool, input: Size, output: Size) -> Transfer {
    if input.0 <= output.0 && input.1 <= output.1 {
        Transfer::Direct
    } else if v4l2 {
        Transfer::CopyOut
    } else {
        Transfer::Software
    }
}

/// Copy visible bytes only, omitting extra storage rows.
#[must_use]
pub fn plane(data: &[u8], stride: usize, width: usize, height: usize) -> Option<Vec<u8>> {
    if stride < width || stride == 0 || data.len() < height.checked_mul(stride)? {
        return None;
    }
    Some(data.chunks_exact(stride).take(height).flat_map(|row| row[..width].iter().copied()).collect())
}
