//! Warm render and blend benchmark.
use std::{hint::black_box, time::Instant};
use straw_draw::{Canvas, DrawError, Event, Matrix, Picture, Plane, Planes, Range, Rect, Renderer, restyle};
fn main() -> Result<(), DrawError> {
    for (width, height) in [(1280, 720), (1920, 1080)] {
        let chunk = br"0,0,Default,,0,0,0,,Two lines of subtitles on a moving picture\NThe second line runs longer.";
        let event = Event { start_ms: 0, duration_ms: 60_000, chunk: chunk.to_vec() };
        let script = restyle(vec![event], width, height)?;
        let mut renderer = Renderer::new(
            &script,
            Canvas { width, height, active: Rect { x: 0, y: 0, width, height }, sample_aspect: 1. },
        )?;
        let stride = width as usize;
        let size = stride * height as usize;
        let mut picture = Picture {
            width,
            height,
            matrix: Matrix::Bt709,
            range: Range::Limited,
            planes: Planes::Nv12 {
                y: Plane { data: &mut vec![64; size], stride },
                uv: Plane { data: &mut vec![128; size / 2], stride },
            },
        };
        renderer.render(0).blend(&mut picture);
        assert!(!renderer.render(1).is_empty());
        let now = Instant::now();
        let frames = 1000;
        for n in 1..=frames {
            renderer.render(n * 16).blend(black_box(&mut picture));
        }
        let ms = now.elapsed().as_secs_f64() * 1000.0 / frames as f64;
        println!("{width}x{height}: {ms:.3} ms/frame");
    }
    Ok(())
}
