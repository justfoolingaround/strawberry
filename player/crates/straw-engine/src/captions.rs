//! Subtitles drawn into the pictures: a file read whole beforehand, or a stream of the media
//! read along with it.

use std::sync::Arc;
use std::sync::mpsc::{Receiver, Sender, channel};

use straw_av::frame::Packet;
use straw_av::input::{Input, Track};
use straw_av::subtitle::{Line, SubtitleDecoder, read_text};
use straw_av::{ChromaPlanes, Frame, Planes as AvPlanes};
use straw_draw::{Canvas, Event, Font, Matrix, Picture, Plane, Planes, Range, Rect, Renderer, Script, restyle};

/// What kind of subtitle file it is.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum CaptionFormat {
    /// Advanced SubStation Alpha, or the older SSA.
    Ass,
    /// SubRip.
    Srt,
    /// WebVTT.
    Vtt,
    /// YouTube's timed text, version 3.
    Srv3,
}

/// A subtitle file, read and ready to be drawn at any size.
pub enum Prepared {
    /// It brings its own styles.
    Styled(Script),
    /// Plain lines, which get ours.
    Plain(Vec<Event>),
}

/// Read a subtitle file; the message says why it cannot be shown.
pub fn prepare(format: CaptionFormat, data: &[u8]) -> Result<Prepared, String> {
    straw_draw::available().map_err(|e| format!("subtitles cannot be drawn here: {e}"))?;
    let unread = |e: &dyn std::fmt::Display| format!("the subtitles could not be read: {e}");
    let text = |name: &str| -> Result<Prepared, String> {
        let text = straw_draw::decode(data).map_err(|e| unread(&e))?;
        let lines = read_text(&text, name).map_err(|e| unread(&e))?;
        Ok(Prepared::Plain(lines.into_iter().map(event).collect()))
    };
    match format {
        CaptionFormat::Ass => Script::ass(data).map(Prepared::Styled).map_err(|e| unread(&e)),
        CaptionFormat::Srv3 => Script::srv3(data).map(Prepared::Styled).map_err(|e| unread(&e)),
        CaptionFormat::Srt => text("srt"),
        CaptionFormat::Vtt => text("webvtt"),
    }
}

/// Where a track's subtitles come from.
#[derive(Clone)]
pub enum SubtitleSource {
    /// A file, read already.
    File(Arc<Prepared>),
    /// A text subtitle stream of the media itself, by its index there.
    Stream(usize),
}

/// The subtitles of a track.
#[derive(Clone)]
pub struct Subtitles {
    /// Where they come from.
    pub source: SubtitleSource,
    /// Seconds added to every line's time.
    pub offset: f64,
}

impl std::fmt::Debug for Subtitles {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        let source: &dyn std::fmt::Debug = match &self.source {
            SubtitleSource::File(_) => &"file",
            SubtitleSource::Stream(index) => index,
        };
        f.debug_struct("Subtitles").field("source", source).field("offset", &self.offset).finish()
    }
}

fn event(line: Line) -> Event {
    Event { start_ms: line.start_ms, duration_ms: line.duration_ms, chunk: line.chunk }
}

/// The half that reads a subtitle stream beside the pictures.
pub(crate) struct Reading {
    decoder: SubtitleDecoder,
    lines: Sender<Event>,
    /// Where the media's clock starts, in milliseconds.
    origin_ms: i64,
}

impl Reading {
    pub(crate) fn packet(&mut self, mut packet: Packet) {
        for line in self.decoder.lines(&mut packet) {
            let mut event = event(line);
            event.start_ms -= self.origin_ms;
            // The drawing half may have stopped; then nobody wants them.
            drop(self.lines.send(event));
        }
    }
}

/// What the lines come from, as the drawing half knows it.
enum Lines {
    File(Arc<Prepared>),
    Stream { header: Option<String>, fonts: Vec<Font>, seen: Vec<Event>, next: Receiver<Event> },
}

/// Draws the line of the moment onto pictures. Without one it does not touch them.
pub(crate) struct Captions {
    lines: Lines,
    offset: f64,
    renderer: Option<([u32; 4], Renderer)>,
    /// It failed, was logged, and draws no more.
    broken: bool,
}

/// What draws `subtitles`, and for a stream of the media, what reads it. The message says why
/// they cannot be shown.
pub(crate) fn open(
    subtitles: &Subtitles,
    input: &mut Input,
    origin: f64,
) -> Result<(Captions, Option<Reading>), String> {
    let (lines, reading) = match &subtitles.source {
        SubtitleSource::File(file) => (Lines::File(Arc::clone(file)), None),
        SubtitleSource::Stream(index) => {
            straw_draw::available().map_err(|e| format!("subtitles cannot be drawn here: {e}"))?;
            let track: Track = input.take_subtitles(*index).map_err(|e| e.to_string())?;
            let decoder = SubtitleDecoder::open(&track).map_err(|e| e.to_string())?;
            let header = decoder.styled().then(|| decoder.header());
            let fonts = input.fonts().into_iter().map(|(name, data)| Font { name, data }).collect();
            let (send, next) = channel();
            let reading = Reading { decoder, lines: send, origin_ms: (origin * 1000.0).round() as i64 };
            (Lines::Stream { header, fonts, seen: Vec::new(), next }, Some(reading))
        }
    };
    Ok((Captions { lines, offset: subtitles.offset, renderer: None, broken: false }, reading))
}

impl Captions {
    /// Draw what shows at `at` seconds onto `frame`, whose picture lies at `active` (left, top,
    /// width, height).
    pub(crate) fn draw(&mut self, frame: &mut Frame, at: f64, active: [u32; 4]) {
        if self.broken {
            return;
        }
        if let Err(message) = self.try_draw(frame, at, active) {
            tracing::warn!("no more subtitles: {message}");
            self.broken = true;
        }
    }

    fn try_draw(&mut self, frame: &mut Frame, at: f64, active: [u32; 4]) -> Result<(), String> {
        self.receive()?;
        if self.renderer.as_ref().is_none_or(|(made_for, _)| *made_for != active) {
            let (width, height) = (frame.width().max(1) as u32, frame.height().max(1) as u32);
            let script = self.script(active)?;
            let [x, y, across, down] = active;
            let active_rect = Rect { x: x as i32, y: y as i32, width: across, height: down };
            let canvas = Canvas { width, height, active: active_rect, sample_aspect: 1.0 };
            let renderer = Renderer::new(&script, canvas).map_err(|e| e.to_string())?;
            self.renderer = Some((active, renderer));
        }
        let Some((_, renderer)) = self.renderer.as_mut() else { return Ok(()) };
        let overlay = renderer.render(((at - self.offset) * 1000.0).round() as i64);
        if overlay.is_empty() {
            return Ok(());
        }
        let desc = frame.desc();
        let (matrix, range) = colours(desc.colour, desc.height);
        let (width, height) = (desc.width as u32, desc.height as u32);
        let Some(planes) = frame.planes_mut().map_err(|e| e.to_string())? else {
            return Err("the pictures are not 8-bit 4:2:0".into());
        };
        overlay.blend(&mut Picture { width, height, planes: for_drawing(planes), matrix, range });
        Ok(())
    }

    /// Take the lines a stream has brought since the last picture.
    fn receive(&mut self) -> Result<(), String> {
        let Lines::Stream { seen, next, .. } = &mut self.lines else { return Ok(()) };
        for event in next.try_iter() {
            if let Some((_, renderer)) = &mut self.renderer {
                renderer.add(&event).map_err(|e| e.to_string())?;
            }
            seen.push(event);
        }
        Ok(())
    }

    fn script(&self, [_, _, width, height]: [u32; 4]) -> Result<Script, String> {
        let script = match &self.lines {
            Lines::File(file) => match file.as_ref() {
                Prepared::Styled(script) => Ok(script.clone()),
                Prepared::Plain(events) => restyle(events.clone(), width, height),
            },
            Lines::Stream { header: Some(header), fonts, seen, .. } => {
                Script::events(header, seen.clone()).and_then(|script| script.with_fonts(fonts.clone()))
            }
            Lines::Stream { header: None, seen, .. } => restyle(seen.clone(), width, height),
        };
        script.map_err(|e| e.to_string())
    }
}

/// How the picture's colours are coded. An untagged picture is read as players do: HD as
/// BT.709, smaller as BT.601, in limited range.
fn colours(colour: straw_av::Colour, height: i32) -> (Matrix, Range) {
    let matrix = match colour.space {
        1 => Matrix::Bt709,
        5..=7 => Matrix::Bt601,
        9 | 10 => Matrix::Bt2020,
        _ if height >= 720 => Matrix::Bt709,
        _ => Matrix::Bt601,
    };
    (matrix, if colour.range == 2 { Range::Full } else { Range::Limited })
}

fn for_drawing(planes: AvPlanes<'_>) -> Planes<'_> {
    let y = Plane { data: planes.luma, stride: planes.stride };
    match planes.chroma {
        ChromaPlanes::Apart(u, v, stride) => {
            Planes::Yuv420p { y, u: Plane { data: u, stride }, v: Plane { data: v, stride } }
        }
        ChromaPlanes::Together(uv, stride) => Planes::Nv12 { y, uv: Plane { data: uv, stride } },
    }
}
