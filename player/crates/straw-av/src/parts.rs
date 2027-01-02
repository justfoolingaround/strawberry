//! Low-latency HLS, told to FFmpeg in words it knows.
//!
//! FFmpeg ignores the parts (`#EXT-X-PART`) of a live playlist and plays whole segments, so it
//! starts some three segments behind. Here every part is listed as a segment of its own, and the
//! list begins a few parts from the end: the same media, seconds behind instead of tens.

use crate::playlist::{MARK, end_of, value};

/// How far from the newest part to begin, in part lengths, when the playlist does not say.
const HOLD_BACK_PARTS: f64 = 3.0;

/// One live playlist, rewritten again each time it is loaded: a part keeps the number it was
/// first given, for FFmpeg goes by the numbers to know what it has played.
#[derive(Default)]
pub(crate) struct Parts {
    /// The units last listed, and the number given to each.
    listed: Vec<(At, u64)>,
}

/// A segment's number, and which part of it (`None`: the whole).
type At = (u64, Option<usize>);

/// One part, or one whole segment.
struct Unit {
    at: At,
    seconds: f64,
    uri: String,
    /// `length@offset` in the file.
    range: Option<String>,
    /// A picture can start here.
    independent: bool,
    /// The init section in force (the whole tag), and whether the timeline breaks here.
    map: Option<String>,
    broken: bool,
}

/// The attributes of a tag: `NAME=value,NAME="va,lue"`, quotes taken off.
fn attributes(list: &str) -> impl Iterator<Item = (&str, &str)> {
    let mut rest = list;
    std::iter::from_fn(move || {
        let (name, after) = rest.split_once('=')?;
        let (value, left) = if let Some(quoted) = after.strip_prefix('"') {
            let (value, left) = quoted.split_once('"')?;
            (value, left.strip_prefix(',').unwrap_or(left))
        } else {
            after.split_once(',').unwrap_or((after, ""))
        };
        rest = left;
        Some((name.trim(), value))
    })
}

fn attribute<'a>(list: &'a str, name: &str) -> Option<&'a str> {
    attributes(list).find_map(|(key, value)| (key == name).then_some(value))
}

/// What a playlist holds, oldest first: the parts of each segment that lists them, and the others
/// whole. `None` for a list of lists, and for what this cannot tell FFmpeg about (encrypted,
/// with holes, or ranges that only follow on).
fn units(text: &str) -> Option<Vec<Unit>> {
    let lines = || text.lines().map(str::trim).filter(|l| !l.is_empty());
    if lines().next() != Some(MARK)
        || lines().any(|l| l.starts_with("#EXT-X-STREAM-INF"))
        || lines().any(|l| value(l, "#EXT-X-KEY").is_some_and(|k| attribute(k, "METHOD") != Some("NONE")))
    {
        return None;
    }
    let mut units: Vec<Unit> = Vec::new();
    let (mut segment, mut part, mut seconds) = (0_u64, 0_usize, 0.0);
    let (mut map, mut broken, mut whole) = (None, false, None);
    // Where a range that does not say follows on: the file, and where the last one ended.
    let mut end: (String, u64) = (String::new(), 0);
    for line in lines() {
        if let Some(first) = value(line, "#EXT-X-MEDIA-SEQUENCE") {
            segment = first.parse().ok()?;
        } else if line.starts_with("#EXT-X-MAP:") {
            map = Some(line.to_owned());
        } else if line.starts_with("#EXT-X-DISCONTINUITY") && !line.starts_with("#EXT-X-DISCONTINUITY-SEQUENCE") {
            broken = true;
        } else if let Some(length) = value(line, "#EXTINF") {
            seconds = length.split(',').next()?.trim().parse().ok()?;
        } else if let Some(range) = value(line, "#EXT-X-BYTERANGE") {
            // Only a range that says where it starts can stand without the ones before it.
            whole = Some(range.contains('@').then(|| range.to_owned())?);
        } else if let Some(given) = value(line, "#EXT-X-PART") {
            if attribute(given, "GAP") == Some("YES") {
                return None;
            }
            let uri = attribute(given, "URI")?.to_owned();
            let range = match attribute(given, "BYTERANGE") {
                Some(range) => {
                    let from = if end.0 == uri { end.1 } else { 0 };
                    let to = end_of(range, from)?;
                    let length: u64 = range.split('@').next()?.parse().ok()?;
                    end = (uri.clone(), to);
                    Some(format!("{length}@{}", to - length))
                }
                None => None,
            };
            units.push(Unit {
                at: (segment, Some(part)),
                seconds: attribute(given, "DURATION")?.parse().ok().filter(|s: &f64| s.is_finite() && *s >= 0.0)?,
                uri,
                range,
                independent: attribute(given, "INDEPENDENT") == Some("YES"),
                map: map.clone(),
                broken: std::mem::take(&mut broken),
            });
            part += 1;
        } else if !line.starts_with('#') {
            if part == 0 {
                units.push(Unit {
                    at: (segment, None),
                    seconds,
                    uri: line.to_owned(),
                    range: whole.take(),
                    independent: true,
                    map: map.clone(),
                    broken: std::mem::take(&mut broken),
                });
            }
            (segment, part, broken, whole) = (segment + 1, 0, false, None);
        }
    }
    Some(units)
}

/// How far from the end the playlist asks players to stay, in seconds.
fn hold_back(text: &str) -> f64 {
    let tag = |name: &str| text.lines().find_map(|l| value(l.trim(), name));
    let number = |list: Option<&str>, name: &str| list.and_then(|l| attribute(l, name)).and_then(|v| v.parse().ok());
    let target: f64 = number(tag("#EXT-X-PART-INF"), "PART-TARGET").unwrap_or(1.0);
    number(tag("#EXT-X-SERVER-CONTROL"), "PART-HOLD-BACK")
        .filter(|s: &f64| s.is_finite() && *s > 0.0)
        .unwrap_or(target * HOLD_BACK_PARTS)
}

impl Parts {
    /// `text` with its parts as segments; `None` when it is not a low-latency playlist, or one
    /// that is over before it began.
    pub(crate) fn as_segments(&mut self, text: &str) -> Option<String> {
        let mut units = units(text)?;
        let ended = text.lines().any(|l| l.trim().starts_with("#EXT-X-ENDLIST"));
        // Joining, or so far behind that what comes next is gone: then it joins again.
        let last = self.listed.last().map(|((segment, _), _)| *segment);
        let missed = units.first().zip(last).is_some_and(|(unit, last)| unit.at.0 > last + 1);
        if let Some(&(first, _)) = self.listed.first().filter(|_| !missed) {
            // Older ones have no number. Neither has a segment that was listed by its parts and
            // has lost them since: it goes, with what is before it.
            units.retain(|unit| unit.at >= first);
            let by_parts = |unit: &Unit| {
                unit.at.1.is_none()
                    && self.listed.iter().any(|((segment, part), _)| *segment == unit.at.0 && part.is_some())
            };
            units.drain(..units.iter().rposition(by_parts).map_or(0, |last| last + 1));
        } else {
            if !missed && (ended || !units.iter().any(|unit| unit.at.1.is_some())) {
                return None;
            }
            let (hold, mut behind) = (hold_back(text), 0.0);
            // Sound can start anywhere, so its parts often do not say so.
            let marked = units.iter().any(|unit| unit.independent && unit.at.1.is_some());
            let from = units.iter().rposition(|unit| {
                behind += unit.seconds;
                behind >= hold && (unit.independent || !marked)
            });
            units.drain(..from.unwrap_or(0));
        }
        // FFmpeg counts on from the first, so one number is enough.
        let known = units.iter().enumerate().find_map(|(i, unit)| {
            let at = self.listed.binary_search_by_key(&unit.at, |(at, _)| *at).ok()?;
            self.listed[at].1.checked_sub(i as u64)
        });
        let number = known.unwrap_or_else(|| self.listed.last().map_or(0, |(_, number)| number + 1));
        if !units.is_empty() {
            self.listed = units.iter().zip(number..).map(|(unit, number)| (unit.at, number)).collect();
        }

        let longest = units.iter().fold(1.0, |longest: f64, unit| longest.max(unit.seconds));
        let mut lines = vec![
            MARK.to_owned(),
            "#EXT-X-VERSION:7".to_owned(),
            format!("#EXT-X-TARGETDURATION:{}", longest.ceil()),
            format!("#EXT-X-MEDIA-SEQUENCE:{number}"),
        ];
        let mut map = None;
        for unit in units {
            if unit.broken {
                lines.push("#EXT-X-DISCONTINUITY".to_owned());
            }
            if unit.map != map {
                lines.extend(unit.map.clone());
                map = unit.map;
            }
            lines.push(format!("#EXTINF:{},", unit.seconds));
            lines.extend(unit.range.map(|range| format!("#EXT-X-BYTERANGE:{range}")));
            lines.push(unit.uri);
        }
        lines.extend(ended.then(|| "#EXT-X-ENDLIST".to_owned()));
        lines.push(String::new());
        Some(lines.join("\n"))
    }
}

#[cfg(test)]
mod tests {
    use std::fmt::Write;

    use super::*;

    /// Two-second segments in half-second parts, a picture can start at every other one. Parts
    /// are listed for the segments from `with_parts`; `open` parts of the newest are out.
    fn playlist(first: u64, with_parts: u64, whole: u64, open: usize) -> String {
        let mut text = format!(
            "#EXTM3U\n#EXT-X-TARGETDURATION:2\n#EXT-X-MEDIA-SEQUENCE:{first}\n\
             #EXT-X-SERVER-CONTROL:CAN-BLOCK-RELOAD=YES,PART-HOLD-BACK=1.5\n\
             #EXT-X-PART-INF:PART-TARGET=0.5\n#EXT-X-MAP:URI=\"init.mp4\"\n"
        );
        let parts = |text: &mut String, segment: u64, count: usize| {
            for part in 0..count {
                let starts = if part % 2 == 0 { ",INDEPENDENT=YES" } else { "" };
                writeln!(text, "#EXT-X-PART:DURATION=0.5,URI=\"{segment}.{part}.m4s?a=1,2\"{starts}").unwrap();
            }
        };
        for segment in first..whole {
            if segment >= with_parts {
                parts(&mut text, segment, 4);
            }
            writeln!(text, "#EXTINF:2.0,\n{segment}.m4s").unwrap();
        }
        parts(&mut text, whole, open);
        text.push_str("#EXT-X-PRELOAD-HINT:TYPE=PART,URI=\"next.m4s\"\n");
        text
    }

    /// The files listed, each with the number FFmpeg will give it.
    fn listed(text: &str) -> Vec<(u64, String)> {
        let first: u64 = text.lines().find_map(|l| value(l, "#EXT-X-MEDIA-SEQUENCE")).unwrap().parse().unwrap();
        let files = text.lines().filter(|l| !l.starts_with('#'));
        files.enumerate().map(|(i, uri)| (first + i as u64, uri.replace("?a=1,2", ""))).collect()
    }

    #[test]
    fn it_begins_where_a_picture_can_start_a_hold_back_from_the_newest_part() {
        let text = Parts::default().as_segments(&playlist(10, 11, 13, 2)).unwrap();
        // 13.1, 13.0 and 12.3 make 1.5 s, but a picture can start only at 12.2.
        let files: Vec<_> = listed(&text).into_iter().map(|(_, uri)| uri).collect();
        assert_eq!(files, ["12.2.m4s", "12.3.m4s", "13.0.m4s", "13.1.m4s"]);
        assert!(text.starts_with("#EXTM3U\n#EXT-X-VERSION:7\n#EXT-X-TARGETDURATION:1\n"), "{text}");
        assert_eq!(text.matches("#EXT-X-MAP:URI=\"init.mp4\"").count(), 1);
        assert!(!text.contains("next.m4s") && text.contains("#EXTINF:0.5,\n12.2.m4s?a=1,2"), "{text}");
    }

    #[test]
    fn where_no_part_says_it_can_start_any_can() {
        let sound = playlist(10, 11, 13, 2).replace(",INDEPENDENT=YES", "");
        let files = listed(&Parts::default().as_segments(&sound).unwrap());
        assert_eq!(files[0].1, "12.3.m4s");
        assert_eq!(files.len(), 3);
    }

    #[test]
    fn a_part_keeps_its_number_as_the_playlist_moves_on() {
        let mut parts = Parts::default();
        let mut seen: std::collections::BTreeMap<u64, String> = std::collections::BTreeMap::new();
        let mut order = Vec::new();
        for (first, with_parts, whole, open) in
            [(10, 11, 13, 2), (10, 11, 13, 3), (11, 12, 14, 0), (11, 12, 14, 1), (12, 13, 15, 2), (13, 14, 16, 1)]
        {
            for (number, uri) in listed(&parts.as_segments(&playlist(first, with_parts, whole, open)).unwrap()) {
                if let Some(before) = seen.insert(number, uri.clone()) {
                    assert_eq!(before, uri, "number {number} came to mean another part");
                } else {
                    order.push(uri);
                }
            }
        }
        let all: Vec<_> = (12..16).flat_map(|s| (0..4).map(move |p| format!("{s}.{p}.m4s"))).collect();
        assert_eq!(order[..14], all[2..], "every part once, in order");
        assert_eq!(seen.keys().copied().collect::<Vec<_>>(), (0..15).collect::<Vec<_>>(), "no gaps");
    }

    #[test]
    fn after_falling_far_behind_it_joins_again_and_the_numbers_go_on() {
        let mut parts = Parts::default();
        let before = listed(&parts.as_segments(&playlist(10, 11, 13, 2)).unwrap()).last().unwrap().0;
        let after = listed(&parts.as_segments(&playlist(90, 91, 93, 1)).unwrap());
        assert_eq!(after[0], (before + 1, "92.2.m4s".to_owned()));
    }

    #[test]
    fn the_end_is_told_and_nothing_is_played_again() {
        let mut parts = Parts::default();
        let before = listed(&parts.as_segments(&playlist(10, 11, 13, 2)).unwrap());
        let last = before.last().unwrap().0;
        // The rest of 13 by its parts, and 14 whole.
        let end = format!("{}#EXT-X-ENDLIST\n", playlist(11, 12, 14, 0)).replace("#EXT-X-PRELOAD", "#X");
        let end = end.replace("#EXT-X-ENDLIST", "#EXTINF:2.0,\n14.m4s\n#EXT-X-ENDLIST");
        let text = parts.as_segments(&end).unwrap();
        assert!(text.ends_with("#EXT-X-ENDLIST\n"), "{text}");
        let new: Vec<_> = listed(&text).into_iter().filter(|(n, _)| *n > last).map(|(_, uri)| uri).collect();
        assert_eq!(new, ["13.2.m4s", "13.3.m4s", "14.m4s"]);
        // A server that drops all parts at the end: what was heard in part is not repeated.
        let bare = "#EXTM3U\n#EXT-X-MEDIA-SEQUENCE:12\n#EXTINF:2,\n12.m4s\n#EXTINF:2,\n13.m4s\n\
            #EXTINF:2,\n14.m4s\n#EXTINF:2,\n15.m4s\n#EXT-X-ENDLIST\n";
        let files: Vec<_> = listed(&parts.as_segments(bare).unwrap()).into_iter().map(|(_, uri)| uri).collect();
        assert_eq!(files, ["14.m4s", "15.m4s"]);
        assert!(listed(&parts.as_segments(&bare.replace("15.m4s", "15.m4s\n")).unwrap())[0].0 > last);
    }

    #[test]
    fn a_reload_with_nothing_to_list_is_an_empty_list_not_another_one() {
        let mut parts = Parts::default();
        let last = listed(&parts.as_segments(&playlist(10, 11, 13, 2)).unwrap()).last().unwrap().0;
        let bare = "#EXTM3U\n#EXT-X-MEDIA-SEQUENCE:12\n#EXTINF:2,\n12.m4s\n#EXTINF:2,\n13.m4s\n";
        let text = parts.as_segments(bare).unwrap();
        assert!(listed(&text).is_empty() && text.contains(&format!("SEQUENCE:{}\n", last + 1)), "{text}");
        let text = parts.as_segments(&format!("{bare}#EXTINF:2,\n14.m4s\n")).unwrap();
        assert_eq!(listed(&text), [(last + 1, "14.m4s".to_owned())]);
    }

    #[test]
    fn parts_of_one_file_are_told_by_their_ranges() {
        let text = "#EXTM3U\n#EXT-X-MEDIA-SEQUENCE:1\n#EXT-X-PART-INF:PART-TARGET=1\n\
            #EXT-X-PART:DURATION=1,URI=\"a.mp4\",BYTERANGE=\"100@0\",INDEPENDENT=YES\n\
            #EXT-X-PART:DURATION=1,URI=\"a.mp4\",BYTERANGE=\"50\"\n#EXTINF:2,\na.mp4\n\
            #EXT-X-DISCONTINUITY\n#EXT-X-PART:DURATION=1,URI=\"b.mp4\",BYTERANGE=\"70@0\"\n";
        let out = Parts::default().as_segments(text).unwrap();
        let ranges: Vec<_> = out.lines().filter(|l| l.starts_with("#EXT-X-BYTERANGE")).collect();
        assert_eq!(ranges, ["#EXT-X-BYTERANGE:100@0", "#EXT-X-BYTERANGE:50@100", "#EXT-X-BYTERANGE:70@0"]);
        assert!(out.contains("a.mp4\n#EXT-X-DISCONTINUITY\n#EXTINF:1,\n"), "{out}");
    }

    #[test]
    fn other_playlists_and_what_cannot_be_told_are_left_alone() {
        let good = playlist(10, 11, 13, 2);
        for (why, text) in [
            ("no parts", "#EXTM3U\n#EXT-X-TARGETDURATION:2\n#EXTINF:2,\na.ts\n".to_owned()),
            ("a list of lists", "#EXTM3U\n#EXT-X-STREAM-INF:BANDWIDTH=1\nv.m3u8\n".to_owned()),
            ("finished", format!("{good}#EXT-X-ENDLIST\n")),
            ("encrypted", good.replace("#EXT-X-MAP", "#EXT-X-KEY:METHOD=AES-128,URI=\"k\"\n#EXT-X-MAP")),
            ("a hole", good.replace("INDEPENDENT=YES", "INDEPENDENT=YES,GAP=YES")),
            ("no length", good.replace("DURATION=0.5,", "")),
            ("nothing", String::new()),
        ] {
            assert!(Parts::default().as_segments(&text).is_none(), "{why}");
        }
        let open = good.replace("#EXT-X-MAP", "#EXT-X-KEY:METHOD=NONE\n#EXT-X-MAP");
        assert!(Parts::default().as_segments(&open).is_some(), "said to be not encrypted");
    }
}
