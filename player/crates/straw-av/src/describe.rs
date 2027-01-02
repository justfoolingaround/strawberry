//! Source metadata and still pictures.

use crate::{
    Result, SOFTWARE,
    decode::{Decoder, Threads},
    ffi::{bitmap, codec_name, pixel_format_name, tag},
    input::{Input, OpenOptions},
    still::jpeg,
};
use rsmpeg::ffi;

/// Tracks and duration of a source.
#[derive(Debug, Clone, PartialEq)]
pub struct MediaInfo {
    /// Length in seconds when known.
    pub duration: Option<f64>,
    /// Best video excluding cover art.
    pub video: Option<VideoInfo>,
    /// Best audio.
    pub audio: Option<AudioInfo>,
    /// Subtitle tracks in container order.
    pub subtitles: Vec<SubtitleInfo>,
}

/// Video track details.
#[derive(Debug, Clone, PartialEq)]
pub struct VideoInfo {
    /// FFmpeg codec name.
    pub codec: String,
    /// Coded width.
    pub width: i32,
    /// Coded height.
    pub height: i32,
    /// Average pictures per second.
    pub fps: Option<f64>,
    /// Track or container bits per second.
    pub bitrate: Option<i64>,
    /// FFmpeg pixel format name.
    pub pixel_format: String,
    /// Whether the decoder reports frame reordering.
    pub b_frames: bool,
}

/// Audio track details.
#[derive(Debug, Clone, PartialEq)]
pub struct AudioInfo {
    /// FFmpeg codec name.
    pub codec: String,
    /// Samples per second.
    pub sample_rate: i32,
    /// Channel count.
    pub channels: i32,
    /// Track bits per second.
    pub bitrate: Option<i64>,
}

/// One subtitle stream.
#[derive(Debug, Clone, PartialEq)]
pub struct SubtitleInfo {
    /// Stream index in the container.
    pub index: usize,
    /// FFmpeg codec name.
    pub codec: String,
    /// Language tag.
    pub language: Option<String>,
    /// Title tag.
    pub title: Option<String>,
    /// Selected by default.
    pub default: bool,
    /// Forced display.
    pub forced: bool,
    /// Text rather than bitmap subtitles.
    pub text: bool,
}

fn bitrate(rate: i64) -> Option<i64> {
    (rate > 0).then_some(rate)
}

/// Describe the best audio and video and all subtitle tracks.
pub fn probe(url: &str, options: &OpenOptions) -> Result<MediaInfo> {
    let input = Input::inspect(url, options)?;
    let video = input.video.as_ref().map(|track| {
        let p = &track.parameters.0;
        let fps = track.rate.as_f64();
        VideoInfo {
            codec: codec_name(p.codec_id),
            width: p.width,
            height: p.height,
            fps: (fps.is_finite() && fps > 0.0).then_some(fps),
            bitrate: bitrate(p.bit_rate).or_else(|| bitrate(input.context.bit_rate)),
            pixel_format: pixel_format_name(p.format),
            b_frames: p.video_delay > 0,
        }
    });
    let audio = input.audio.as_ref().map(|track| {
        let p = &track.parameters.0;
        AudioInfo {
            codec: codec_name(p.codec_id),
            sample_rate: p.sample_rate,
            channels: p.ch_layout.nb_channels,
            bitrate: bitrate(p.bit_rate),
        }
    });
    let subtitles = input
        .context
        .streams()
        .iter()
        .enumerate()
        .filter_map(|(index, s)| {
            let p = s.codecpar();
            (p.codec_type == ffi::AVMEDIA_TYPE_SUBTITLE).then(|| SubtitleInfo {
                index,
                codec: codec_name(p.codec_id),
                language: tag(s, c"language"),
                title: tag(s, c"title"),
                default: s.disposition & ffi::AV_DISPOSITION_DEFAULT as i32 != 0,
                forced: s.disposition & ffi::AV_DISPOSITION_FORCED as i32 != 0,
                text: !bitmap(p.codec_id),
            })
        })
        .collect();
    Ok(MediaInfo { duration: input.duration, video, audio, subtitles })
}

/// JPEG at or just before the requested time, if a picture is available.
pub fn still(url: &str, options: &OpenOptions, at: f64, max_width: i32) -> Result<Option<Vec<u8>>> {
    let mut input = Input::inspect(url, &OpenOptions { begin: at, ..options.clone() })?;
    let Some(track) = &input.video else { return Ok(None) };
    let base = track.time_base.as_f64();
    let mut decoder = Decoder::open_threaded(
        &track.parameters,
        track.time_base,
        SOFTWARE,
        Threads { count: 2, ..Threads::default() },
    )?;
    let start = input.start.unwrap_or(0.0);
    let target = start + at;
    if at > 0.0 {
        // Stay inside the final segment even when asked for a time past EOF.
        let seek = input.duration.map_or(at, |d| at.min((d - 0.001).max(0.0)));
        input.seek(start + seek).or_else(|_| input.seek(start + (seek - 1.0).max(0.0)))?;
    }
    let mut last = None;
    let mut count = 0;
    loop {
        if options.cancel.as_ref().is_some_and(|c| c.load(std::sync::atomic::Ordering::Relaxed)) {
            return Err(crate::AvError::Invalid("cancelled".into()));
        }
        let packet = input.next_video()?;
        let done = decoder.send_until(packet.as_ref(), &mut |frame| {
            count += 1;
            let time = frame.pts().map_or(target, |pts| pts as f64 * base);
            if time <= target + 1e-7 || last.is_none() {
                last = Some(frame);
            }
            Ok(time >= target - 1e-7 || count >= 300)
        })?;
        if done || packet.is_none() {
            break;
        }
    }
    last.map(|frame| jpeg(&frame, max_width, 5)).transpose()
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::{
        codec::Codec,
        fixture::{make_clip, make_hls},
    };

    #[test]
    fn media_subtitles() {
        let dir = tempfile::tempdir().unwrap();
        let path = dir.path().join("captions.srt");
        std::fs::write(&path, "1\n00:00:00,000 --> 00:00:01,000\nHello\n\n").unwrap();
        let url = path.to_str().unwrap();
        let info = probe(url, &OpenOptions::default()).unwrap();
        assert!(info.video.is_none() && info.audio.is_none());
        assert_eq!(
            info.subtitles,
            vec![SubtitleInfo {
                index: 0,
                codec: "subrip".into(),
                language: None,
                title: None,
                default: false,
                forced: false,
                text: true
            }]
        );
        for id in [ffi::AV_CODEC_ID_HDMV_PGS_SUBTITLE, ffi::AV_CODEC_ID_DVD_SUBTITLE, ffi::AV_CODEC_ID_DVB_SUBTITLE] {
            assert!(bitmap(id));
        }
    }

    #[test]
    fn media_clip() {
        let dir = tempfile::tempdir().unwrap();
        let path = dir.path().join("clip.mp4");
        make_clip(&path, 160, 96, 10, 4.0, Codec::H264).unwrap();
        let url = path.to_str().unwrap();
        let info = probe(url, &OpenOptions::default()).unwrap();
        assert!((info.duration.unwrap() - 4.0).abs() < 0.11);
        assert!(info.audio.is_none() && info.subtitles.is_empty());
        let v = info.video.unwrap();
        // The MP4 muxer reports 40 frames over 3.9 seconds.
        assert_eq!((v.width, v.height, v.fps), (160, 96, Some(400.0 / 39.0)));
        assert_eq!(v.codec, "h264");
        assert_eq!(v.pixel_format, "yuv420p");
        assert!(v.b_frames && v.bitrate.unwrap() > 0);
        check_time(url);
    }

    // Decode from the start so the expected frame doesn't depend on seek or timestamps.
    fn check_time(url: &str) {
        let mut input = Input::open(url).unwrap();
        let t = input.video_track().unwrap();
        let mut decoder =
            Decoder::open_threaded(&t.parameters, t.time_base, SOFTWARE, Threads { count: 1, ..Threads::default() })
                .unwrap();
        let mut pictures = vec![];
        loop {
            let packet = input.next_video().unwrap();
            decoder
                .send(packet.as_ref(), &mut |frame| {
                    pictures.push(frame);
                    Ok(())
                })
                .unwrap();
            if packet.is_none() {
                break;
            }
        }
        for (at, index) in [(2.57, 25), (99.0, pictures.len() - 1)] {
            let expected = jpeg(&pictures[index], 80, 5).unwrap();
            let got = still(url, &OpenOptions::default(), at, 80).unwrap().unwrap();
            assert!(got == expected, "wrong picture at {at} in {url}");
        }
    }

    #[test]
    fn media_hls_ts() {
        hls(false);
    }
    #[test]
    fn media_hls_mp4() {
        hls(true);
    }
    fn hls(mp4: bool) {
        let dir = tempfile::tempdir().unwrap();
        let path = dir.path().join("clip.m3u8");
        make_hls(&path, 160, 96, 10, 4.0, mp4).unwrap();
        let url = path.to_str().unwrap();
        assert!(std::fs::read_to_string(url).unwrap().matches("#EXTINF").count() > 1);
        assert_eq!(probe(url, &OpenOptions::default()).unwrap().video.unwrap().codec, "h264");
        check_time(url);
    }
}
