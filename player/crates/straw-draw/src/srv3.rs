use crate::{DrawError, Event, MAX_EVENTS, MAX_TEXT, Script, default_header};
use quick_xml::{
    Reader,
    escape::resolve_predefined_entity,
    events::{BytesStart, Event as Xml},
};
use std::{
    collections::{BTreeMap, HashMap},
    fmt::Write,
};

type Attr = HashMap<String, i64>;
fn attrs(tag: &BytesStart<'_>) -> Attr {
    tag.attributes()
        .with_checks(false)
        .flatten()
        .filter_map(|a| {
            if a.key.as_ref().len() > 3 {
                return None;
            }
            let key = a.key.as_ref();
            let value = a.value.as_ref();
            let n = if let Some(hex) = value.strip_prefix('#') {
                i64::from_str_radix(hex, 16).ok()?
            } else {
                value.parse().ok()?
            };
            Some((key.into(), n))
        })
        .collect()
}
fn get(a: &Attr, key: &str, default: i64) -> i64 {
    a.get(key).copied().unwrap_or(default)
}
#[derive(Default)]
struct Head {
    pens: HashMap<i64, Attr>,
    positions: HashMap<i64, Attr>,
    styles: HashMap<i64, Attr>,
    windows: BTreeMap<(i64, i64), (i64, i64)>,
}
struct Line {
    window: i64,
    start: i64,
    end: i64,
    append: bool,
    wp: i64,
    ws: i64,
    pen: i64,
    parts: Vec<Part>,
}
struct Part {
    at: i64,
    pen: i64,
    text: String,
}
impl Line {
    fn new(a: &Attr) -> Self {
        let window = get(a, "w", -1);
        let start = get(a, "t", 0).max(0);
        Self {
            window,
            start,
            end: start.saturating_add(get(a, "d", 0)),
            append: get(a, "a", 0) == 1,
            wp: get(a, "wp", -1),
            ws: get(a, "ws", -1),
            pen: get(a, "p", -1),
            parts: vec![],
        }
    }
    fn push(&mut self, span: Option<(i64, i64)>, text: &str) {
        let (pen, at) = span.unwrap_or((self.pen, 0));
        if let Some(last) = self.parts.last_mut()
            && last.pen == pen
            && last.at == at
        {
            last.text.push_str(text);
        } else {
            self.parts.push(Part { pen, at, text: text.into() });
        }
    }
}

pub(crate) fn parse(text: &str) -> Result<Script, DrawError> {
    let mut reader = Reader::from_str(text);
    reader.config_mut().expand_empty_elements = true;
    let mut head = Head::default();
    let mut lines = Vec::new();
    let mut current: Option<Line> = None;
    let mut span = None;
    let mut tags = 0;
    while let Ok(event) = reader.read_event() {
        match event {
            Xml::Eof => break,
            Xml::Start(tag) => {
                tags += 1;
                if tags > MAX_EVENTS * 3 {
                    return Err(DrawError::Limit);
                }
                let a = attrs(&tag);
                let id = get(&a, "id", 0);
                match tag.name().as_ref() {
                    "pen" => {
                        head.pens.insert(id, a);
                    }
                    "wp" => {
                        head.positions.insert(id, a);
                    }
                    "ws" => {
                        head.styles.insert(id, a);
                    }
                    "w" => {
                        head.windows.insert((id, get(&a, "t", 0)), (get(&a, "wp", -1), get(&a, "ws", -1)));
                    }
                    "p" => {
                        span = None;
                        current = Some(Line::new(&a));
                    }
                    "s" => {
                        if let Some(line) = &current {
                            span = Some((get(&a, "p", line.pen), get(&a, "t", 0).max(0)));
                        }
                    }
                    "br" => {
                        if let Some(line) = &mut current {
                            line.push(span, "\n");
                        }
                    }
                    _ => {}
                }
            }
            Xml::End(tag) => match tag.name().as_ref() {
                "s" => span = None,
                "p" => {
                    if let Some(line) = current.take() {
                        lines.push(line);
                        if lines.len() > MAX_EVENTS {
                            return Err(DrawError::Limit);
                        }
                    }
                }
                _ => {}
            },
            Xml::Text(s) => {
                if let Some(line) = &mut current {
                    line.push(span, s.as_ref());
                }
            }
            Xml::CData(s) => {
                if let Some(line) = &mut current {
                    line.push(span, s.as_ref());
                }
            }
            Xml::GeneralRef(s) => {
                if let Some(line) = &mut current {
                    if let Ok(Some(ch)) = s.resolve_char_ref() {
                        line.push(span, ch.encode_utf8(&mut [0; 4]));
                    } else if let Some(entity) = resolve_predefined_entity(s.as_ref()) {
                        line.push(span, entity);
                    }
                }
            }
            _ => {}
        }
    }
    // A window id may be reused with new geometry later in the stream.
    for line in &mut lines {
        let times = (line.window, i64::MIN)..=(line.window, line.start);
        if let Some((_, &(wp, ws))) = head.windows.range(times).next_back() {
            if line.wp == -1 {
                line.wp = wp;
            }
            if line.ws == -1 {
                line.ws = ws;
            }
        }
    }
    lines.sort_by_key(|l| (l.window, l.start));
    compile(&head, &lines)
}

fn position(head: &Head, line: &Line) -> String {
    let wp = head.positions.get(&line.wp);
    let justify = head.styles.get(&line.ws).and_then(|a| a.get("ju"));
    if wp.is_none() && justify.is_none() {
        return String::new();
    }
    let empty = Attr::new();
    let a = wp.unwrap_or(&empty);
    let ap = get(
        a,
        "ap",
        match justify {
            Some(0) => 6,
            Some(1) => 8,
            _ => 7,
        },
    )
    .clamp(0, 8);
    let col = match justify {
        Some(0) => 0,
        Some(1) => 2,
        Some(2) => 1,
        _ => ap % 3,
    };
    let an = 7 - ap / 3 * 3 + col;
    let coord =
        |key, default, size: f64| (size * (0.02 + 0.0096 * get(a, key, default).clamp(0, 100) as f64)).round() as i32;
    let x = coord("ah", ap % 3 * 50, 1280.);
    let y = coord("av", ap / 3 * 50, 720.);
    format!(r"{{\an{an}\pos({x},{y})}}")
}
fn color(tags: &mut String, a: &Attr, key: &str, channel: u8) {
    if let Some(&c) = a.get(key) {
        let bgr = (c & 255) << 16 | (c & 0xff00) | ((c >> 16) & 255);
        let _ = write!(tags, r"\{channel}c&H{bgr:06X}&");
    }
}
fn style(a: &Attr, ruby: bool) -> String {
    let boxed = a.contains_key("bc") && get(a, "bo", 0) > 0;
    let mut tags = if boxed { String::from(r"{\rBox") } else { String::from(r"{\rDefault") };
    let family = match get(a, "fs", 0) {
        1 => "Courier New",
        2 => "Times New Roman",
        3 => "Lucida Console",
        5 => "Comic Sans MS",
        6 => "Monotype Corsiva",
        7 => "Arial",
        _ => "sans-serif",
    };
    let scale = 100. + (get(a, "sz", 100).clamp(0, 1000) as f64 - 100.) / 4.;
    let offset = get(a, "of", 1);
    let size = 0.3744
        * scale
        * if ruby {
            0.5
        } else if offset == 1 {
            1.
        } else {
            0.7
        };
    let _ = write!(tags, r"\fn{family}\fs{size:.1}");
    for key in ["b", "i", "u"] {
        if let Some(value) = a.get(key) {
            let _ = write!(tags, r"\{key}{}", u8::from(*value != 0));
        }
    }
    color(&mut tags, a, "fc", 1);
    let _ = write!(tags, r"\1a&H{:02X}&", 255 - get(a, "fo", 255).clamp(0, 255));
    if boxed {
        color(&mut tags, a, "bc", 3);
        let _ = write!(tags, r"\3a&H{:02X}&\shad0", 255 - get(a, "bo", 0).clamp(0, 255));
    } else {
        color(&mut tags, a, "ec", 3);
        color(&mut tags, a, "ec", 4);
        tags.push_str(match get(a, "et", -1) {
            0 => r"\bord0\shad0",
            1 => r"\bord0\shad3\4a&H00&",
            2 => r"\bord1\xshad2\yshad-2",
            3 => r"\bord2\blur1\shad0",
            4 => r"\bord0\shad3\blur2",
            _ => "",
        });
    }
    tags.push('}');
    tags
}
// ASS has no inline baseline shift. Use Unicode raised/lowered forms
// where possible, retaining the original glyph otherwise.
fn shifted(ch: char, offset: i64) -> char {
    let (plain, forms) = match offset {
        0 => ("0123456789+-=()aeoxhklmnpst", "₀₁₂₃₄₅₆₇₈₉₊₋₌₍₎ₐₑₒₓₕₖₗₘₙₚₛₜ"),
        2 => ("0123456789+-=()abcdefghijklmnoprstuvwxyz", "⁰¹²³⁴⁵⁶⁷⁸⁹⁺⁻⁼⁽⁾ᵃᵇᶜᵈᵉᶠᵍʰⁱʲᵏˡᵐⁿᵒᵖʳˢᵗᵘᵛʷˣʸᶻ"),
        _ => return ch,
    };
    plain.find(ch).and_then(|i| forms.chars().nth(i)).unwrap_or(ch)
}
fn escape(dst: &mut String, text: &str, caps: bool, offset: i64) {
    for ch in text.chars() {
        match ch {
            '{' => dst.push_str(r"\{"),
            '}' => dst.push_str(r"\}"),
            // A zero-width separator prevents ASS from recognizing a user-supplied newline.
            '\\' => dst.push_str("\\\u{200b}"),
            '\n' => dst.push_str(r"\N"),
            '\r' | '\0' => {}
            _ if caps => dst.extend(ch.to_uppercase()),
            _ => dst.push(shifted(ch, offset)),
        }
    }
}

#[derive(Default)]
struct Output {
    events: Vec<Event>,
    bytes: usize,
}
impl Output {
    fn emit(&mut self, start: i64, end: i64, pos: &str, text: &str) -> Result<(), DrawError> {
        if start >= end || text.is_empty() {
            return Ok(());
        }
        let order = self.events.len();
        if text.len() > MAX_TEXT - self.bytes {
            return Err(DrawError::Limit);
        }
        let chunk = format!("{order},0,Default,,0,0,0,,{pos}{text}").into_bytes();
        self.bytes += chunk.len();
        if self.bytes > MAX_TEXT || order >= MAX_EVENTS {
            return Err(DrawError::Limit);
        }
        self.events.push(Event { start_ms: start, duration_ms: end - start, chunk });
        Ok(())
    }
}
fn rolled(text: &str, append: bool) -> &str {
    if append
        && let Some((before, _)) = text.rsplit_once(r"\N")
        && let Some((prefix, _)) = before.rsplit_once(r"\N")
    {
        return &text[prefix.len() + 2..];
    }
    text
}
fn compile(head: &Head, lines: &[Line]) -> Result<Script, DrawError> {
    let mut out = Output::default();
    let empty = Attr::new();
    let mut previous = String::new();
    let mut window = None;
    for (index, line) in lines.iter().enumerate() {
        if window != Some(line.window) || !line.append {
            previous.clear();
        }
        window = Some(line.window);
        let end = lines
            .get(index + 1)
            .filter(|next| next.window == line.window)
            .map_or(line.end, |next| line.end.min(next.start));
        let pos = position(head, line);
        if line.start >= end {
            continue;
        }
        let mut visible = std::mem::take(&mut previous);
        let mut fresh = true;
        let mut start = line.start;
        let mut base = String::new();
        for part in &line.parts {
            let at = line.start.saturating_add(part.at).min(end);
            if at > start {
                out.emit(start, at, &pos, rolled(&visible, line.append))?;
                start = at;
            }
            if start >= end {
                break;
            }
            let a = head.pens.get(&part.pen).unwrap_or(&empty);
            let ruby = get(a, "rb", 0);
            if ruby == 2 {
                continue;
            }
            let text = if line.append && fresh { part.text.trim_start_matches(['\r', '\n']) } else { &part.text };
            if text.is_empty() {
                continue;
            }
            if fresh && !visible.is_empty() {
                visible.push_str(r"\N");
            }
            fresh = false;
            let mut styled = style(a, matches!(ruby, 4 | 5));
            escape(&mut styled, text, get(a, "fs", 0) == 7, get(a, "of", 1));
            match ruby {
                1 => base.push_str(&styled),
                4 | 5 => {
                    if ruby == 4 {
                        visible.push_str(&styled);
                        visible.push_str(r"\N");
                    }
                    visible.push_str(&base);
                    base.clear();
                    if ruby == 5 {
                        visible.push_str(r"\N");
                        visible.push_str(&styled);
                    }
                }
                _ => {
                    visible.push_str(&base);
                    base.clear();
                    visible.push_str(&styled);
                }
            }
            if visible.len() + base.len() > MAX_TEXT {
                return Err(DrawError::Limit);
            }
        }
        visible.push_str(&base);
        out.emit(start, end, &pos, rolled(&visible, line.append))?;
        if !visible.is_empty() {
            visible.rsplit(r"\N").next().unwrap_or_default().clone_into(&mut previous);
        }
    }
    let boxed = "Style: Box,sans-serif,37,&H00FFFFFF,&H0000FFFF,&H00000000,&H00000000,\
-1,0,0,0,100,100,0,0,3,3,0,2,64,64,32,1\n[Events]";
    let header = default_header(1280, 720).replace("[Events]", boxed);
    let mut script = Script::events(&header, out.events)?;
    script.plain = head.positions.is_empty() && head.styles.is_empty() && head.pens.is_empty();
    Ok(script)
}

#[cfg(test)]
mod tests {
    use super::*;
    use proptest::prelude::*;
    fn events(xml: &str) -> Vec<Event> {
        parse(xml).unwrap().packets.unwrap()
    }
    fn text(e: &Event) -> &str {
        std::str::from_utf8(&e.chunk).unwrap()
    }
    #[test]
    fn plain_and_truncated() {
        let ev = events(r#"<timedtext><body><p t="50" d="90">A&amp;&nbsp;&#66;<br/>C{\pos(0,0)}\N</p><p"#);
        assert_eq!(ev.len(), 1);
        let s = text(&ev[0]);
        assert!(s.contains("A&\u{a0}B\\NC"));
        assert!(!s.contains(r"\pos") && !s.contains(r"}\N"));
        assert_eq!((ev[0].start_ms, ev[0].duration_ms), (50, 90));
    }
    #[test]
    fn styling() {
        let ev = events(
            r##"<head><pen id="3" fc="#FF0080" fo="254" bc="#112233" bo="127" sz="200"/>
            <wp id="1" ap="0" ah="0" av="50"/></head><p d="500" p="3" wp="1">Hello</p>"##,
        );
        let s = text(&ev[0]);
        for tag in
            [r"\an7\pos(26,360)", r"\1c&H8000FF&", r"\1a&H01&", r"\rBox", r"\3c&H332211&", r"\3a&H80&", r"\fs46.8"]
        {
            assert!(s.contains(tag), "{s}");
        }
    }
    #[test]
    fn windows() {
        let ev = events(
            r#"<wp id="1" ap="0"/><wp id="2" ap="8"/><w id="1" wp="1"/><w id="1" t="60" wp="2"/>
        <p w="1" t="5" d="100">first</p><p w="1" t="60" d="100">second</p>"#,
        );
        assert!(text(&ev[0]).contains(r"\an7"));
        assert!(text(&ev[1]).contains(r"\an3"));
    }
    #[test]
    fn ruby() {
        let ev = events(
            r#"<pen id="1" rb="1"/><pen id="2" rb="2"/><pen id="3" rb="4"/>
            <p d="9"><s p="1">漢</s><s p="2">(</s><s p="3">kan</s></p>"#,
        );
        let s = text(&ev[0]);
        assert!(s.contains(r"kan\N") && s.ends_with('漢') && !s.contains('(') && s.contains(r"\fs18.7"));
    }
    #[test]
    fn roll_and_timing() {
        let ev = events(
            r#"<w id="8"/><p w="8" d="500"><s>first</s><s t="20">word</s></p>
            <p t="100" d="500" w="8" a="1">second</p><p t="200" d="100" w="8" a="1">third</p>"#,
        );
        assert_eq!(ev.len(), 4);
        assert!(!text(&ev[0]).contains("word"));
        assert!(text(&ev[1]).contains("word"));
        assert_eq!(ev[1].start_ms, 20);
        assert!(text(&ev[3]).contains("second") && !text(&ev[3]).contains("first"));
        for pair in ev.windows(2) {
            assert_eq!(pair[0].start_ms + pair[0].duration_ms, pair[1].start_ms);
        }
    }
    proptest! {
    #[test]
    fn hostile(data in proptest::collection::vec(any::<u8>(),0..4096)){
    let _=Script::srv3(&data);
    let _=Script::ass(&data);
    }
    #[test]
    fn malformed(s in ".{0,512}",start in any::<i64>(),duration in any::<i64>()){
    let _=parse(&format!(r#"<p t="{start}" d="{duration}"><s>{s}</s></p>"#));
    }
    }
}
