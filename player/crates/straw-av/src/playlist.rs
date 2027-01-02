//! HLS playlists, cut to begin later.
//!
//! FFmpeg before 8.0 cannot seek in HLS whose segments are fragmented MP4: its MP4
//! reader keeps the first segment's sample table and reads the new segment's bytes by
//! it, which gives broken packets and no picture. Opening a playlist that already begins
//! at the wanted segment needs no seek (and does not fetch the first segment for nothing).

/// What every playlist starts with.
pub(crate) const MARK: &str = "#EXTM3U";

/// Tags that belong to one segment: they go with it.
const OF_A_SEGMENT: [&str; 4] = ["#EXTINF", "#EXT-X-BYTERANGE", "#EXT-X-DISCONTINUITY", "#EXT-X-PROGRAM-DATE-TIME"];

/// The value of `line` when it is the tag `name` (up to its colon).
pub(crate) fn value<'a>(line: &'a str, name: &str) -> Option<&'a str> {
    line.strip_prefix(name)?.strip_prefix(':').map(str::trim)
}

/// A segment's length in seconds, from its `#EXTINF`.
fn length(line: &str) -> Option<f64> {
    value(line, "#EXTINF")?.split(',').next()?.trim().parse().ok().filter(|s: &f64| s.is_finite() && *s >= 0.0)
}

/// Whether `text` is a list of other playlists (qualities, languages).
pub(crate) fn lists_playlists(text: &str) -> bool {
    text.lines().any(|l| l.trim_start().starts_with("#EXT-X-STREAM-INF"))
}

/// `text` without the segments that end by `begin` seconds, and how many seconds that
/// leaves out (none when `begin` is in the first). `None` when it is not cut because FFmpeg
/// seeks it well by itself: only a finished playlist of fragmented MP4 is cut.
pub(crate) fn beginning_at(text: &str, begin: f64) -> Option<(String, f64)> {
    let lines: Vec<&str> = text.lines().map(str::trim).filter(|l| !l.is_empty()).collect();
    let has = |tag: &str| lines.iter().any(|l| l.starts_with(tag));
    if lines.first() != Some(&MARK) || !has("#EXT-X-ENDLIST") || !has("#EXT-X-MAP") {
        return None;
    }
    let segments = lines.iter().filter(|l| !l.starts_with('#')).count();

    let mut cut: Vec<String> = Vec::with_capacity(lines.len());
    let (mut skipped, mut dropped, mut sequence) = (0.0, 0, 0_u64);
    // Where the next byte range starts when it does not say: where the last one ended.
    let mut range_end = 0_u64;
    let mut at = 0;
    while dropped + 1 < segments {
        let uri = at + lines[at..].iter().position(|l| !l.starts_with('#'))?;
        let block = &lines[at..uri];
        let seconds = block.iter().find_map(|l| length(l)).unwrap_or(0.0);
        if skipped + seconds > begin {
            break;
        }
        for line in block {
            if let Some(range) = value(line, "#EXT-X-BYTERANGE") {
                range_end = end_of(range, range_end)?;
            } else if let Some(first) = value(line, "#EXT-X-MEDIA-SEQUENCE") {
                sequence = first.parse().ok()?;
            } else if !OF_A_SEGMENT.iter().any(|tag| line.starts_with(tag)) {
                // Everything else holds for the segments that stay too: keys, init sections.
                cut.push((*line).to_owned());
            }
        }
        skipped += seconds;
        dropped += 1;
        at = uri + 1;
    }
    if dropped == 0 {
        return Some((text.to_owned(), 0.0));
    }
    // An encrypted segment without its own IV takes its number as one: numbers must hold.
    cut.insert(1, format!("#EXT-X-MEDIA-SEQUENCE:{}", sequence + dropped as u64));
    let mut first_range = true;
    for line in &lines[at..] {
        match value(line, "#EXT-X-BYTERANGE") {
            Some(range) if first_range && !range.contains('@') => {
                cut.push(format!("#EXT-X-BYTERANGE:{range}@{range_end}"));
                first_range = false;
            }
            Some(_) => {
                cut.push((*line).to_owned());
                first_range = false;
            }
            None => cut.push((*line).to_owned()),
        }
    }
    cut.push(String::new());
    Some((cut.join("\n"), skipped))
}

/// Where the byte range `length[@offset]` ends, `from` being its offset when it gives none.
pub(crate) fn end_of(range: &str, from: u64) -> Option<u64> {
    let (length, offset) = match range.split_once('@') {
        Some((length, offset)) => (length, offset.parse().ok()?),
        None => (range, from),
    };
    length.parse::<u64>().ok()?.checked_add(offset)
}

#[cfg(test)]
mod tests {
    use super::*;

    const FILES: &str = "#EXTM3U\n#EXT-X-VERSION:6\n#EXT-X-TARGETDURATION:10\n#EXT-X-MEDIA-SEQUENCE:7\n\
        #EXT-X-PLAYLIST-TYPE:VOD\n#EXT-X-KEY:METHOD=AES-128,URI=\"k\"\n#EXT-X-MAP:URI=\"init.mp4\"\n\
        #EXTINF:10.0,\na.m4s\n#EXT-X-DISCONTINUITY\n#EXTINF:8.5,\nb.m4s\n#EXTINF:10,\nc.m4s\n#EXT-X-ENDLIST\n";

    #[test]
    fn segments_before_the_moment_go_and_what_governs_the_rest_stays() {
        let (text, skipped) = beginning_at(FILES, 18.5).unwrap();
        assert!((skipped - 18.5).abs() < 1e-9);
        assert_eq!(
            text,
            "#EXTM3U\n#EXT-X-MEDIA-SEQUENCE:9\n#EXT-X-VERSION:6\n#EXT-X-TARGETDURATION:10\n\
             #EXT-X-PLAYLIST-TYPE:VOD\n#EXT-X-KEY:METHOD=AES-128,URI=\"k\"\n#EXT-X-MAP:URI=\"init.mp4\"\n\
             #EXTINF:10,\nc.m4s\n#EXT-X-ENDLIST\n"
        );
    }

    #[test]
    fn the_segment_holding_the_moment_is_the_first_kept() {
        for (begin, first, skips) in [(10.0, "b.m4s", 10.0), (18.4, "b.m4s", 10.0), (999.0, "c.m4s", 18.5)] {
            let (text, skipped) = beginning_at(FILES, begin).unwrap();
            assert_eq!(text.lines().find(|l| !l.starts_with('#')), Some(first), "at {begin}");
            assert!((skipped - skips).abs() < 1e-9, "at {begin}");
        }
        assert_eq!(beginning_at(FILES, 9.9), Some((FILES.to_owned(), 0.0)), "inside the first segment nothing goes");
    }

    #[test]
    fn a_range_that_follows_on_from_a_dropped_one_gets_its_offset() {
        let text = "#EXTM3U\n#EXT-X-MAP:URI=\"v.mp4\",BYTERANGE=\"100@0\"\n#EXTINF:5,\n#EXT-X-BYTERANGE:50@100\nv.mp4\n\
             #EXTINF:5,\n#EXT-X-BYTERANGE:60\nv.mp4\n#EXTINF:5,\n#EXT-X-BYTERANGE:70\nv.mp4\n\
             #EXTINF:5,\n#EXT-X-BYTERANGE:80\nv.mp4\n#EXT-X-ENDLIST\n";
        let (cut, _) = beginning_at(text, 11.0).unwrap();
        let ranges: Vec<_> = cut.lines().filter(|l| l.starts_with("#EXT-X-BYTERANGE")).collect();
        assert_eq!(ranges, ["#EXT-X-BYTERANGE:70@210", "#EXT-X-BYTERANGE:80"]);
    }

    #[test]
    fn what_ffmpeg_seeks_itself_and_what_has_no_end_are_left_alone() {
        assert!(beginning_at(&FILES.replace("#EXT-X-MAP:URI=\"init.mp4\"\n", ""), 15.0).is_none(), "plain .ts");
        assert!(beginning_at(&FILES.replace("#EXT-X-ENDLIST\n", ""), 15.0).is_none(), "live");
        assert!(beginning_at("#EXTM3U\n#EXT-X-STREAM-INF:BANDWIDTH=1\nv.m3u8\n", 15.0).is_none(), "a list of lists");
        assert!(beginning_at("", 15.0).is_none());
    }
}
