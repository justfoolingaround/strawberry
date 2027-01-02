//! Fitting decoded pictures to the stream: the plan from straw-media's
//! geometry, carried out by the Pi's ISP, a filter chain, or nothing at all.

use straw_av::filter::Chain;
use straw_av::fit::{Fitter, ScaleMode};
use straw_av::{AvError, Frame, FrameDesc, Memory, PixelFormat, Rational as AvRational};
use straw_media::{FitPlan, Rational, Scale, Source, Target, geometry};

/// The FFmpeg chain that carries out `plan` into `width`x`height`; `None` when
/// the picture is already right.
#[must_use]
pub fn chain_for(plan: &FitPlan, coded: (u32, u32), width: u32, height: u32) -> Option<String> {
    let mut steps = Vec::new();
    if plan.visible != coded {
        steps.push(format!("crop={}:{}:0:0", plan.visible.0, plan.visible.1));
    }
    if let Some(mode) = plan.scale {
        let flags = match mode {
            Scale::Bicubic => "bicubic",
            Scale::Bilinear => "bilinear",
            Scale::FastBilinear => "fast_bilinear",
        };
        let range = if plan.range == 1 { ":out_range=tv" } else { "" };
        steps.push(format!("scale={}:{}:flags={flags}{range}", plan.active.0, plan.active.1));
    }
    if plan.pad.iter().any(|p| *p > 0) {
        steps.push(format!("pad={width}:{height}:{}:{}:black", plan.pad[0], plan.pad[1]));
    }
    if steps.is_empty() {
        return None;
    }
    steps.push("setsar=1".into());
    steps.push(format!("format={}", plan.format));
    Some(steps.join(","))
}

fn plan_for(desc: &FrameDesc, width: u32, height: u32) -> (FitPlan, (u32, u32)) {
    let coded = (desc.width.max(1) as u32, desc.height.max(1) as u32);
    let sar = if desc.sample_aspect.num > 0 && desc.sample_aspect.den > 0 {
        Rational::new(desc.sample_aspect.num as u32, desc.sample_aspect.den as u32)
    } else {
        Rational::new(1, 1)
    };
    let name = desc.format.name();
    let source = Source { coded, display: None, sar, format: &name, range: desc.colour.range as u8 };
    (geometry(source, Target { size: (width, height), mode: Scale::Bicubic }), coded)
}

/// Fits every picture of a track to the stream's size and layout.
pub struct Fit {
    width: i32,
    height: i32,
    keep_drm: bool,
    time_base: AvRational,
    chain: Option<(Chain, FrameDesc)>,
    isp: Fitter,
    /// Where the picture itself lies between the black bars: left, top, width, height.
    active: [u32; 4],
}

impl Fit {
    /// For a stream of `width`x`height`; `keep_drm` when the encoder imports DRM PRIME.
    #[must_use]
    pub fn new(width: i32, height: i32, keep_drm: bool, time_base: AvRational) -> Self {
        let isp = Fitter::new(width, height, PixelFormat::YUV420P, keep_drm, ScaleMode::Bicubic);
        let active = [0, 0, width.max(1) as u32, height.max(1) as u32];
        Self { width, height, keep_drm, time_base, chain: None, isp, active }
    }

    /// Fit `frame`; results (zero, one or a few) go to `out`.
    pub fn fit(&mut self, frame: Frame, out: &mut Vec<Frame>) -> Result<(), AvError> {
        let desc = frame.desc();
        // DRM pictures the encoder imports stay put (the ISP scales them); other
        // device pictures are copied out once, then fitted like any other.
        if let Memory::DrmPrime(layout) = desc.memory
            && self.keep_drm
            && layout.importable()
        {
            return self.isp.fit(frame, out);
        }
        let frame = if matches!(desc.memory, Memory::System) { frame } else { self.isp.copy_to_system(&frame)? };
        let desc = frame.desc();
        let (plan, coded) = plan_for(&desc, self.width as u32, self.height as u32);
        self.active = [plan.pad[0], plan.pad[1], plan.active.0, plan.active.1];
        let Some(description) = chain_for(&plan, coded, self.width as u32, self.height as u32) else {
            out.push(frame);
            return Ok(());
        };
        let rebuild = self
            .chain
            .as_ref()
            .is_none_or(|(chain, made_for)| chain.description() != description || !same_shape(made_for, &desc));
        if rebuild {
            self.chain = Some((Chain::new(&frame, self.time_base, &description)?, desc));
        }
        self.chain.as_mut().expect("made above").0.push(Some(frame), out)
    }

    /// Where the source's picture lies in the fitted one: left, top, width, height.
    #[must_use]
    pub fn active(&self) -> [u32; 4] {
        self.active
    }

    /// A picture safe to keep for a preview: system pictures are shared, device
    /// pictures copied (holding one would pin a decoder buffer).
    pub fn snapshot(&mut self, frame: &Frame) -> Option<Frame> {
        match frame.desc().memory {
            Memory::System => frame.reference().ok(),
            _ => self.isp.copy_to_system(frame).ok(),
        }
    }

    /// At the end: whatever the ISP or the chain still holds.
    pub fn flush(&mut self, out: &mut Vec<Frame>) -> Result<(), AvError> {
        self.isp.flush(out)?;
        match self.chain.take() {
            Some((mut chain, _)) => chain.push(None, out),
            None => Ok(()),
        }
    }
}

fn same_shape(a: &FrameDesc, b: &FrameDesc) -> bool {
    (a.width, a.height, a.format, a.colour, a.sample_aspect) == (b.width, b.height, b.format, b.colour, b.sample_aspect)
}

#[cfg(test)]
mod tests {
    use super::*;

    fn plan(coded: (u32, u32), sar: (u32, u32), format: &str) -> FitPlan {
        let source = Source { coded, display: None, sar: Rational::new(sar.0, sar.1), format, range: 1 };
        geometry(source, Target { size: (1280, 720), mode: Scale::Bicubic })
    }

    #[test]
    fn a_4_3_source_is_pillarboxed_not_stretched() {
        let chain = chain_for(&plan((640, 480), (1, 1), "yuv420p"), (640, 480), 1280, 720).unwrap();
        assert_eq!(chain, "scale=960:720:flags=bicubic:out_range=tv,pad=1280:720:160:0:black,setsar=1,format=yuv420p");
    }

    #[test]
    fn a_picture_already_the_stream_s_size_needs_nothing() {
        assert_eq!(chain_for(&plan((1280, 720), (1, 1), "yuv420p"), (1280, 720), 1280, 720), None);
    }

    #[test]
    fn anamorphic_pixels_are_honoured() {
        // 720x576 with 64:45 pixels is 16:9 on screen: it fills the width.
        let chain = chain_for(&plan((720, 576), (64, 45), "yuv420p"), (720, 576), 1280, 720).unwrap();
        assert!(chain.starts_with("scale=1280:720"), "{chain}");
    }
}
