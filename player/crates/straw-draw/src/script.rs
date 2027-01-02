use crate::DrawError;
use chardetng::{EncodingDetector, Iso2022JpDetection, Utf8Detection};
use encoding_rs::{Encoding, UTF_8, UTF_16BE, UTF_16LE};

/// Maximum encoded or decoded subtitle bytes.
pub const MAX_TEXT: usize = 16 << 20;
/// Maximum dialogue count.
pub const MAX_EVENTS: usize = 200_000;
/// Total attachment budget in bytes.
pub const MAX_FONTS: usize = 64 << 20;

/// A Matroska ASS packet.
#[derive(Clone, Debug)]
pub struct Event {
    /// Presentation time.
    pub start_ms: i64,
    /// Visible interval.
    pub duration_ms: i64,
    /// UTF-8 ReadOrder through Text, comma separated.
    pub chunk: Vec<u8>,
}
impl Event {
    /// Refuse what libass could not hold: a negative or overflowing time, a NUL, a huge line.
    pub(crate) fn check(&self) -> Result<(), DrawError> {
        if self.chunk.len() > MAX_TEXT {
            return Err(DrawError::Limit);
        }
        let timed = self.duration_ms >= 0 && self.start_ms.checked_add(self.duration_ms).is_some();
        if timed && !self.chunk.contains(&0) { Ok(()) } else { Err(DrawError::Invalid) }
    }
}
/// Embedded typeface.
#[derive(Clone)]
pub struct Font {
    /// Attachment filename.
    pub name: String,
    /// Font file bytes.
    pub data: Vec<u8>,
}
/// Reusable subtitles independent of renderer state.
#[derive(Clone)]
pub struct Script {
    pub(crate) header: String,
    pub(crate) packets: Option<Vec<Event>>,
    pub(crate) fonts: Vec<Font>,
    pub(crate) plain: bool,
}
/// A subtitle file's text, whatever its encoding.
pub fn decode(data: &[u8]) -> Result<String, DrawError> {
    if data.len() > MAX_TEXT {
        return Err(DrawError::Limit);
    }
    let enc = Encoding::for_bom(data).map_or_else(
        || {
            let mut zeros = [0usize; 2];
            for (i, b) in data.iter().take(4096).enumerate() {
                zeros[i % 2] += usize::from(*b == 0);
            }
            let threshold = data.len().min(4096) / 10;
            if zeros[1] > threshold && zeros[1] > zeros[0] {
                UTF_16LE
            } else if zeros[0] > threshold {
                UTF_16BE
            } else if std::str::from_utf8(data).is_ok() {
                UTF_8
            } else {
                let mut detector = EncodingDetector::new(Iso2022JpDetection::Allow);
                detector.feed(data, true);
                detector.guess(None, Utf8Detection::Allow)
            }
        },
        |(enc, _)| enc,
    );
    let text = enc.decode(data).0;
    if text.len() > MAX_TEXT {
        return Err(DrawError::Limit);
    }
    Ok(text.into_owned())
}

impl Script {
    /// Decode a complete ASS or SSA file.
    pub fn ass(data: &[u8]) -> Result<Self, DrawError> {
        let header = decode(data)?;
        validate(&header, 0)?;
        Self { header, packets: None, fonts: vec![], plain: false }.with_lines()
    }
    /// Refuse a file with nothing to show, which is no subtitle file or an empty one.
    fn with_lines(self) -> Result<Self, DrawError> {
        let in_header = || self.header.lines().any(|line| line.trim_start().starts_with("Dialogue:"));
        if self.packets.as_ref().is_some_and(|packets| !packets.is_empty()) || in_header() {
            Ok(self)
        } else {
            Err(DrawError::Empty)
        }
    }
    /// Prepare codec private data and independently timed packets.
    pub fn events(header: &str, events: Vec<Event>) -> Result<Self, DrawError> {
        validate(header, events.len())?;
        let mut size = header.len();
        for event in &events {
            size = size.saturating_add(event.chunk.len());
            if size > MAX_TEXT {
                return Err(DrawError::Limit);
            }
            event.check()?;
        }
        Ok(Self { header: header.into(), packets: Some(events), fonts: vec![], plain: false })
    }
    /// Convert a timedtext document.
    pub fn srv3(data: &[u8]) -> Result<Self, DrawError> {
        crate::srv3::parse(&decode(data)?)?.with_lines()
    }
    /// Replace all media attachments.
    pub fn with_fonts(mut self, fonts: Vec<Font>) -> Result<Self, DrawError> {
        let mut size = 0usize;
        for f in &fonts {
            size = size.saturating_add(f.data.len()).saturating_add(f.name.len());
            if size > MAX_FONTS {
                return Err(DrawError::Limit);
            }
            if f.data.is_empty() || f.name.contains('\0') {
                return Err(DrawError::Invalid);
            }
        }
        self.fonts = fonts;
        Ok(self)
    }
    /// Replace the decoder style of a packet script.
    pub fn restyle(mut self, width: u32, height: u32) -> Result<Self, DrawError> {
        let packets = self.packets.take().ok_or(DrawError::Invalid)?;
        let mut styled = restyle(packets, width, height)?;
        styled.fonts = self.fonts;
        Ok(styled)
    }
}
fn validate(header: &str, count: usize) -> Result<(), DrawError> {
    if header.len() > MAX_TEXT || count > MAX_EVENTS {
        return Err(DrawError::Limit);
    }
    if header.contains('\0') {
        return Err(DrawError::Invalid);
    }
    let mut n = count;
    for line in header.split(['\r', '\n']).map(str::trim_start) {
        if line.get(..9).is_some_and(|s| s.eq_ignore_ascii_case("Dialogue:")) {
            n += 1;
        }
    }
    if n > MAX_EVENTS {
        return Err(DrawError::Limit);
    }
    Ok(())
}
/// Use the player style for FFmpeg plain caption packets.
pub fn restyle(events: Vec<Event>, width: u32, height: u32) -> Result<Script, DrawError> {
    let mut script = Script::events(&default_header(width, height), events)?;
    script.plain = true;
    Ok(script)
}
/// Picture-relative ASS styles for plain captions.
#[must_use]
pub fn default_header(width: u32, height: u32) -> String {
    let h = f64::from(height);
    let size = (h * 0.052).max(1.);
    let outline = (h * 0.0025).max(1.);
    let shadow = outline * 0.65;
    let side = width / 20;
    let margin = height / 22;
    format!(
        "[Script Info]
ScriptType: v4.00+
PlayResX: {width}
PlayResY: {height}
WrapStyle: 0
ScaledBorderAndShadow: yes
[V4+ Styles]
Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, \
BackColour, Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, \
Shadow, Alignment, MarginL, MarginR, MarginV, Encoding
Style: Default,sans-serif,{size},&H00FFFFFF,&H0000FFFF,&H00101010,&H90000000,\
-1,0,0,0,100,100,0,0,1,{outline},{shadow},2,{side},{side},{margin},1
[Events]
Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text
"
    )
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn unicode() {
        let text = "[Script Info]\nTitle: café 東京";
        for order in [u16::to_be_bytes, u16::to_le_bytes] {
            for prefix in ["", "\u{feff}"] {
                let data = format!("{prefix}{text}").encode_utf16().flat_map(order).collect::<Vec<_>>();
                assert_eq!(decode(&data).unwrap(), text);
            }
        }
        assert_eq!(decode(format!("\u{feff}{text}").as_bytes()).unwrap(), text);
    }
    #[test]
    fn budgets() {
        let many = "Dialogue: 0\n".repeat(MAX_EVENTS + 1);
        assert!(matches!(Script::ass(many.as_bytes()), Err(DrawError::Limit)));
        assert!(matches!(Script::srv3(&vec![b' '; MAX_TEXT + 1]), Err(DrawError::Limit)));
        assert!(Script::events("", vec![Event { start_ms: i64::MAX, duration_ms: 1, chunk: vec![] }]).is_err());
    }
}
