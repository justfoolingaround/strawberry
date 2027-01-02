use crate::{Failure::Playlist as Invalid, Result};
use serde::{Deserialize, Deserializer};
use url::Url;

#[derive(Clone, Deserialize)]
#[serde(deny_unknown_fields)]
struct WindowRule {
    class_equals: String,
    id_prefix: String,
}

#[derive(Clone, Deserialize)]
#[serde(deny_unknown_fields)]
struct Rules {
    cut: bool,
    title_contains: Vec<String>,
    date_ranges: Vec<WindowRule>,
    #[serde(deserialize_with = "Deserialize::deserialize")]
    prefetch_prefix: Option<String>,
}

/// Validated snapshot-local rules for titles, date windows and announcements.
#[derive(Clone)]
pub struct Filter(Rules);
impl<'de> Deserialize<'de> for Filter {
    fn deserialize<D: Deserializer<'de>>(d: D) -> std::result::Result<Self, D::Error> {
        let r = Rules::deserialize(d)?;
        if r.title_contains.iter().any(String::is_empty)
            || r.prefetch_prefix.as_ref().is_some_and(String::is_empty)
            || r.date_ranges.iter().any(|w| w.class_equals.is_empty() || w.id_prefix.is_empty())
        {
            return Err(serde::de::Error::custom("empty filter predicate"));
        }
        Ok(Self(r))
    }
}
impl Filter {
    /// Twitch's stitched ad and prefetch tags.
    #[must_use]
    pub fn twitch(cut: bool) -> Self {
        Self(Rules {
            cut,
            title_contains: vec!["Amazon".into()],
            date_ranges: vec![WindowRule {
                class_equals: "twitch-stitched-ad".into(),
                id_prefix: "stitched-ad-".into(),
            }],
            prefetch_prefix: Some("#EXT-X-TWITCH-PREFETCH:".into()),
        })
    }
    /// Original zero-based positions removed by this rule set.
    pub fn unwanted(&self, text: &str, base: &Url) -> Result<Vec<usize>> {
        Ok(parse(text, base, Some(self))?.pieces.iter().enumerate().filter_map(|(i, p)| p.cut.then_some(i)).collect())
    }
}

#[derive(Clone, PartialEq, Eq, Hash)]
pub(crate) struct Resource {
    pub url: Url,
    pub span: Option<(u64, u64)>,
}
#[derive(Clone)]
pub(crate) struct Piece {
    pub number: u64,
    pub media: Resource,
    pub init: Option<Resource>,
    pub boundary: bool,
    pub seconds: f64,
    pub capture: Option<f64>,
    pub cut: bool,
    pub key: Option<Url>,
    pub encrypted: bool,
}
#[derive(Clone, Default)]
pub(crate) struct Snapshot {
    pub pieces: Vec<Piece>,
    pub ahead: Vec<Url>,
    pub target: f64,
    pub ended: bool,
}
impl Snapshot {
    pub fn held(&self) -> bool {
        !self.pieces.is_empty() && self.pieces.iter().all(|p| p.cut)
    }
    pub fn select(&self, follow: bool, release: bool) -> Result<Vec<Piece>> {
        let mut cut = false;
        let mut kept = Vec::new();
        for p in &self.pieces {
            if !release && p.cut {
                cut = true;
                continue;
            }
            let mut p = p.clone();
            p.boundary |= cut;
            kept.push(p);
            cut = false;
        }
        if follow && !release && !cut && !kept.is_empty() {
            for url in &self.ahead {
                let mut p = kept.last().unwrap().clone();
                p.number = p.number.checked_add(1).ok_or(Invalid)?;
                p.capture = p.capture.map(|t| t + p.seconds);
                p.media = Resource { url: url.clone(), span: None };
                p.boundary = false;
                kept.push(p);
            }
        }
        Ok(kept)
    }
    pub fn interval(&self, fresh: bool) -> f64 {
        let d = self.pieces.iter().rev().find(|p| p.seconds > 0.).map(|p| p.seconds);
        if fresh && let Some(seconds) = d {
            return seconds;
        }
        if self.target > 0. { self.target / 2. } else { d.unwrap_or(1.) / 2. }
    }
}
fn attr<'a>(mut attrs: &'a str, key: &str) -> Option<&'a str> {
    while let Some((name, tail)) = attrs.split_once('=') {
        let (value, rest) = if let Some(q) = tail.strip_prefix('"') {
            q.split_once('"')?
        } else {
            tail.split_once(',').unwrap_or((tail, ""))
        };
        if name.trim() == key {
            return Some(value);
        }
        attrs = rest.trim_start_matches(',');
    }
    None
}
fn date(s: &str) -> Option<f64> {
    let t = chrono::DateTime::parse_from_rfc3339(s)
        .or_else(|_| chrono::DateTime::parse_from_rfc3339(&format!("{s}Z")))
        .or_else(|_| chrono::DateTime::parse_from_str(s, "%Y-%m-%dT%H:%M:%S%.f%z"))
        .ok()?;
    Some(t.timestamp_micros() as f64 / 1e6)
}
fn window(attrs: &str, r: &Rules) -> Option<(f64, f64)> {
    if !r.date_ranges.iter().any(|w| {
        attr(attrs, "CLASS") == Some(&w.class_equals)
            || attr(attrs, "ID").is_some_and(|id| id.starts_with(&w.id_prefix))
    }) {
        return None;
    }
    let t = date(attr(attrs, "START-DATE")?)?;
    let seconds = attr(attrs, "DURATION")?.parse::<f64>().ok()?;
    Some((t, t + seconds))
}
fn span(raw: &str, default: u64) -> Result<(u64, u64)> {
    let (length, offset) = raw.split_once('@').unwrap_or((raw, ""));
    let start = if offset.is_empty() { default } else { offset.parse().map_err(|_| Invalid)? };
    let end = start.checked_add(length.parse().map_err(|_| Invalid)?).filter(|&e| e > start).ok_or(Invalid)?;
    Ok((start, end))
}
fn duration(s: &str) -> Result<f64> {
    s.parse::<f64>().ok().filter(|v| v.is_finite() && (0.0..=f64::from(u32::MAX)).contains(v)).ok_or(Invalid)
}

pub(crate) fn parse(text: &str, base: &Url, filter: Option<&Filter>) -> Result<Snapshot> {
    let join = |s: &str| base.join(s).map_err(|_| Invalid);
    let mut lines = text.trim_start().lines();
    if lines.next().map(str::trim) != Some("#EXTM3U") {
        return Err(Invalid);
    }
    let rules = filter.map(|f| &f.0);
    let cut = rules.filter(|r| r.cut);
    let mut snapshot = Snapshot::default();
    let mut windows = vec![];
    let mut attached = 0;
    let mut number = 0_u64;
    let mut capture = None;
    let mut init = None;
    let mut key = None;
    let mut encrypted = false;
    let mut boundary = false;
    let mut range = None;
    let mut info = None;
    for raw in lines {
        if let Some(uri) = rules.and_then(|r| r.prefetch_prefix.as_deref()).and_then(|p| raw.strip_prefix(p)) {
            snapshot.ahead.push(join(uri.trim())?);
        }
        let line = raw.trim();
        let (tag, v) = line.split_once(':').unwrap_or((line, ""));
        match tag {
            "#EXT-X-MEDIA-SEQUENCE" => number = v.parse().map_err(|_| Invalid)?,
            "#EXT-X-TARGETDURATION" => snapshot.target = duration(v)?,
            "#EXT-X-PROGRAM-DATE-TIME" => capture = date(v),
            "#EXT-X-DATERANGE" => {
                if let Some(w) = cut.and_then(|r| window(v, r)) {
                    windows.push(w);
                }
            }
            "#EXT-X-DISCONTINUITY" => boundary = true,
            "#EXT-X-ENDLIST" => snapshot.ended = true,
            "#EXT-X-MAP" => {
                init = Some(Resource {
                    url: join(attr(v, "URI").ok_or(Invalid)?)?,
                    span: attr(v, "BYTERANGE").map(|s| span(s, 0)).transpose()?,
                });
            }
            "#EXT-X-KEY" => {
                encrypted = attr(v, "METHOD") != Some("NONE");
                key = attr(v, "URI").map(join).transpose()?;
            }
            "#EXT-X-BYTERANGE" => range = Some(v),
            "#EXTINF" => {
                let (d, title) = v.split_once(',').unwrap_or((v, ""));
                info = Some((
                    if d.is_empty() { 0. } else { duration(d)? },
                    cut.is_some_and(|r| r.title_contains.iter().any(|s| title.contains(s))),
                ));
            }
            "#EXT-X-STREAM-INF" | "#EXT-X-I-FRAME-STREAM-INF" => return Err(Invalid),
            _ if line.is_empty() || line.starts_with('#') => (),
            _ => {
                let (seconds, title) = info.take().unwrap_or_default();
                let url = join(line)?;
                let previous = snapshot.pieces.last().filter(|p| p.media.url == url).and_then(|p| p.media.span);
                let span = range.take().map(|s| span(s, previous.map_or(0, |(_, end)| end))).transpose()?;
                snapshot.pieces.push(Piece {
                    number,
                    media: Resource { url, span },
                    init: init.clone(),
                    boundary,
                    seconds,
                    capture,
                    cut: title,
                    key: key.clone(),
                    encrypted,
                });
                attached = windows.len();
                boundary = false;
                capture = capture.map(|t| t + seconds);
                number = number.checked_add(1).ok_or(Invalid)?;
            }
        }
    }
    if info.is_some() {
        return Err(Invalid);
    }
    for p in &mut snapshot.pieces {
        p.cut |= p.capture.is_some_and(|t| windows[..attached].iter().any(|&(a, b)| a <= t && t < b));
    }
    Ok(snapshot)
}

/// Resolve per-segment key references for an external decryption adapter.
pub fn keys(text: &str, base: &Url) -> Result<Vec<Option<Url>>> {
    Ok(parse(text, base, None)?.pieces.into_iter().map(|p| p.key).collect())
}
