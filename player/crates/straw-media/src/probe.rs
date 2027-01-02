use crate::Picture;

/// Diagnostic failures.
#[derive(Debug, PartialEq, Eq)]
pub enum Failure {
    /// Backend differs from requested.
    FellBack,

    /// Count or timing failed.
    LostFrames,
}

/// Three-second encoder workload and maximum distinct input frames.
#[must_use]
pub fn workload(fps: usize) -> (usize, usize) {
    (fps * 3, (fps * 3).min(30))
}

/// Qualify shaped H.264 output after drain.
pub fn qualify_encoder(fps: usize, pictures: &[Picture]) -> Result<(), Failure> {
    if !pictures.first().is_some_and(|p| p.complete_key) {
        return Err(Failure::LostFrames);
    }
    if pictures.len() != workload(fps).0 {
        return Err(Failure::LostFrames);
    }
    Ok(())
}

/// Check corrected decoder times or buffered pipeline output, with three frames of slack.
pub fn qualify_times(times: &[Option<f64>], expected: usize, pipeline: bool, fell_back: bool) -> Result<(), Failure> {
    if fell_back {
        return Err(Failure::FellBack);
    }
    if times.len() < expected.saturating_sub(3)
        || times.iter().any(Option::is_none)
        || !times.windows(2).all(|w| if pipeline { w[1] > w[0] } else { w[1] >= w[0] })
    {
        return Err(Failure::LostFrames);
    }
    Ok(())
}

/// Diagnostic point budget with height fallback.
#[must_use]
pub fn probe_bitrate(height: u32, budget: u32) -> u32 {
    if budget > 0 {
        budget
    } else {
        match height {
            480 => 1_500_000,
            720 => 3_500_000,
            _ => 6_000_000,
        }
    }
}

/// Measured speed from emitted pictures.
#[must_use]
pub fn realtime(made: usize, fps: u32, wall: f64) -> f64 {
    if wall > 0.0 { made as f64 / f64::from(fps) / wall } else { 0.0 }
}

/// Compare requested and actual (encoder, decoder) pairs and check the full buffered workload.
pub fn qualify_pipeline(
    times: &[Option<f64>],
    fps: usize,
    requested: (&str, &str),
    actual: (&str, &str),
) -> Result<(), Failure> {
    let encoder = if requested.0 == "software" { "libx264" } else { requested.0 };
    qualify_times(times, workload(fps).0, true, (encoder, requested.1) != actual)
}
