//! Synthetic pictures and clips: moving detail, no network, nothing private.

use std::ffi::CString;
use std::path::Path;

use rsmpeg::avfilter::{AVFilter, AVFilterGraph};
use rsmpeg::avformat::AVFormatContextOutput;
use rsmpeg::avutil::AVDictionary;
use rsmpeg::error::RsmpegError;
use rsmpeg::ffi;

use crate::codec::{Codec, EncoderRequest};
use crate::encode::Encoder;
use crate::error::{AvError, Context, Result};
use crate::frame::Frame;

/// Moving grain: real detail for the encoder and the decoder to chew on.
pub const NOISE: &str = "alls=12:allf=t+u";
/// Bits per pixel per picture, about what a streaming site spends on 1080p60 H.264.
pub const BITS_PER_PIXEL: f64 = 0.072;
/// Fast to make, yet CABAC-coded like real sources; ultrafast decodes too cheaply.
pub const PRESET: &str = "superfast";
/// B-frames as real sources have them.
pub const B_FRAMES: &str = "2";

/// ffmpeg's testsrc2 with grain: up to `count` pictures of `seconds` of pattern.
pub fn pictures(width: i32, height: i32, fps: i32, seconds: f64, count: usize) -> Result<Vec<Frame>> {
    let graph = AVFilterGraph::new();
    let made = {
        let source = AVFilter::get_by_name(c"testsrc2").ok_or_else(|| AvError::Unavailable("testsrc2".into()))?;
        let noise = AVFilter::get_by_name(c"noise").ok_or_else(|| AvError::Unavailable("noise".into()))?;
        let sink = AVFilter::get_by_name(c"buffersink").ok_or_else(|| AvError::Unavailable("buffersink".into()))?;
        let args = CString::new(format!("size={width}x{height}:rate={fps}:duration={seconds}")).expect("digits");
        let grain = CString::new(NOISE).expect("static");
        let mut pattern = graph.create_filter_context(&source, c"pattern", Some(&args)).at("testsrc2")?;
        let mut noisy = graph.create_filter_context(&noise, c"grain", Some(&grain)).at("noise")?;
        let mut out = graph.create_filter_context(&sink, c"out", None).at("buffersink")?;
        pattern.link(0, &mut noisy, 0).at("link")?;
        noisy.link(0, &mut out, 0).at("link")?;
        graph.config().at("pattern graph")?;
        let mut made = Vec::new();
        let mut sink = graph.get_filter(c"out").ok_or_else(|| AvError::Invalid("sink gone".into()))?;
        while made.len() < count {
            match sink.buffersink_get_frame(None) {
                Ok(mut frame) => {
                    // testsrc2 marks every picture as a key frame; encoders would obey.
                    frame.set_pict_type(ffi::AV_PICTURE_TYPE_NONE);
                    made.push(Frame::of(frame));
                }
                Err(RsmpegError::BufferSinkEofError | RsmpegError::BufferSinkDrainError) => break,
                Err(source) => return Err(AvError::Ffmpeg { what: "pattern", source }),
            }
        }
        made
    };
    Ok(made)
}

/// What a streaming site spends on this size and rate (1080p60: ~9 Mb/s).
#[must_use]
pub fn fixture_bitrate(width: i32, height: i32, fps: i32) -> i64 {
    (f64::from(width) * f64::from(height) * f64::from(fps) * BITS_PER_PIXEL) as i64
}

/// Write a clip like a real source. H.264 is High profile with B-frames and a 1 s
/// GOP; the other codecs use the stream's own fast setup (their sources rarely
/// carry B-frames). The container follows the path's extension.
pub fn make_clip(path: &Path, width: i32, height: i32, fps: i32, seconds: f64, codec: Codec) -> Result<()> {
    make_clip_from(path, width, height, fps, seconds, codec, 0.0)
}

/// [`make_clip`] whose clock starts at `start` seconds instead of zero, as streams cut from a
/// broadcast or a longer recording do.
pub fn make_clip_from(
    path: &Path,
    width: i32,
    height: i32,
    fps: i32,
    seconds: f64,
    codec: Codec,
    start: f64,
) -> Result<()> {
    write_clip(path, [width, height, fps], seconds, codec, start, None)
}

/// An H.264 clip as finished HLS at `path` (an `.m3u8`), in 2 s segments beside it: fragmented
/// MP4, or MPEG-TS.
pub fn make_hls(path: &Path, width: i32, height: i32, fps: i32, seconds: f64, mp4: bool) -> Result<()> {
    let options = AVDictionary::new(c"hls_time", c"2", 0).set(c"hls_playlist_type", c"vod", 0);
    let options = if mp4 { options.set(c"hls_segment_type", c"fmp4", 0) } else { options };
    write_clip(path, [width, height, fps], seconds, Codec::H264, 0.0, Some(options))
}

fn write_clip(
    path: &Path,
    [width, height, fps]: [i32; 3],
    seconds: f64,
    codec: Codec,
    start: f64,
    mut options: Option<AVDictionary>,
) -> Result<()> {
    let frames = pictures(width, height, fps, seconds, usize::MAX)?;
    let url =
        CString::new(path.to_string_lossy().as_bytes()).map_err(|_| AvError::Invalid("a NUL in the path".into()))?;
    let mut output = AVFormatContextOutput::create(&url).at("create clip")?;
    let request = EncoderRequest { width, height, fps, bitrate: fixture_bitrate(width, height, fps) };
    let mut encoder = Encoder::new(codec.software_encoder(), request)?.with_global_header();
    if codec == Codec::H264 {
        // A source-like High profile stream, not the stream's setup.
        encoder.source_like(PRESET, B_FRAMES);
    }
    let mut packets = Vec::new();
    let mut frames = frames.into_iter();
    let Some(mut first) = frames.next() else {
        return Err(AvError::Invalid("the pattern made no pictures".into()));
    };
    encoder.send(Some(&mut first), &mut packets)?;
    let time_base = encoder.time_base();
    {
        let context = encoder.context().ok_or_else(|| AvError::Invalid("encoder did not open".into()))?;
        let mut stream = output.new_stream();
        stream.set_codecpar(context.extract_codecpar());
        stream.set_time_base(time_base.raw());
    }
    output.write_header(&mut options).at("clip header")?;
    let stream_base = output.streams()[0].time_base;
    let offset = (start * f64::from(stream_base.den) / f64::from(stream_base.num)).round() as i64;
    let write = |output: &mut AVFormatContextOutput, packets: &mut Vec<crate::Packet>| -> Result<()> {
        for crate::Packet(mut packet) in packets.drain(..) {
            packet.rescale_ts(time_base.raw(), stream_base);
            if offset != 0 {
                let (pts, dts) = (packet.pts, packet.dts);
                packet.set_pts(pts + offset);
                packet.set_dts(dts + offset);
            }
            packet.set_stream_index(0);
            output.interleaved_write_frame(&mut packet).at("write clip")?;
        }
        Ok(())
    };
    write(&mut output, &mut packets)?;
    for mut frame in frames {
        encoder.send(Some(&mut frame), &mut packets)?;
        write(&mut output, &mut packets)?;
    }
    encoder.send(None, &mut packets)?;
    write(&mut output, &mut packets)?;
    output.write_trailer().at("clip trailer")?;
    Ok(())
}
