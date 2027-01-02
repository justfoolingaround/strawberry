//! A still picture as JPEG: the player's preview of what it is sending.

use rsmpeg::avcodec::{AVCodec, AVCodecContext};
use rsmpeg::ffi;

use crate::error::{AvError, Context, Result};
use crate::filter::Chain;
use crate::frame::{Frame, Memory, Rational};

/// `picture` as a JPEG at most `max_width` wide (aspect kept, even sizes);
/// `quality` 2 (best) to 31, as FFmpeg's `qscale`. System-memory pictures only.
pub fn jpeg(picture: &Frame, max_width: i32, quality: i32) -> Result<Vec<u8>> {
    let desc = picture.desc();
    if desc.memory != Memory::System {
        return Err(AvError::Invalid("a preview needs a system-memory picture".into()));
    }
    let width = (desc.width.min(max_width.max(16)) / 2) * 2;
    let height = ((i64::from(desc.height) * i64::from(width) / i64::from(desc.width.max(1))) as i32 / 2 * 2).max(2);
    let mut chain = Chain::new(
        picture,
        Rational::new(1, 25),
        &format!("scale={width}:{height}:flags=bilinear:out_range=pc,format=yuvj420p"),
    )?;
    let mut scaled = Vec::new();
    chain.push(Some(picture.reference()?), &mut scaled)?;
    chain.push(None, &mut scaled)?;
    let scaled = scaled.pop().ok_or_else(|| AvError::Invalid("the preview chain gave no picture".into()))?;

    let codec = AVCodec::find_encoder(ffi::AV_CODEC_ID_MJPEG)
        .ok_or_else(|| AvError::Invalid("this FFmpeg has no JPEG encoder".into()))?;
    let mut context = AVCodecContext::new(&codec);
    context.set_width(width);
    context.set_height(height);
    context.set_pix_fmt(ffi::AV_PIX_FMT_YUVJ420P);
    context.set_time_base(ffi::AVRational { num: 1, den: 25 });
    // Fixed quantiser: qmin = qmax, so the quality does not depend on rate control.
    let q = std::ffi::CString::new(quality.clamp(2, 31).to_string()).expect("digits");
    crate::ffi::open_codec(&mut context, &[(c"flags", c"+qscale"), (c"qmin", &q), (c"qmax", &q)])
        .at("open the JPEG encoder")?;
    let mut frame = scaled.0;
    frame.set_pts(0);
    context.send_frame(Some(&frame)).at("encode the preview")?;
    context.send_frame(None).at("finish the preview")?;
    let packet = context.receive_packet().at("take the preview")?;
    Ok(crate::ffi::packet_data(&packet).to_vec())
}

#[cfg(test)]
mod tests {
    use rsmpeg::avutil::AVFrame;

    use super::*;

    #[test]
    fn a_picture_becomes_a_small_jpeg_of_the_same_shape() {
        let mut raw = AVFrame::new();
        raw.set_width(1280);
        raw.set_height(720);
        raw.set_format(ffi::AV_PIX_FMT_YUV420P);
        raw.alloc_buffer().unwrap();
        let bytes = jpeg(&Frame::of(raw), 640, 5).unwrap();
        assert_eq!(&bytes[..3], &[0xFF, 0xD8, 0xFF], "a JPEG start marker");
        assert_eq!(&bytes[bytes.len() - 2..], &[0xFF, 0xD9], "a JPEG end marker");
        // The frame header (SOF0) carries height then width.
        let sof = bytes.windows(2).position(|w| w == [0xFF, 0xC0]).expect("a baseline frame header");
        let (h, w) = (
            u16::from_be_bytes([bytes[sof + 5], bytes[sof + 6]]),
            u16::from_be_bytes([bytes[sof + 7], bytes[sof + 8]]),
        );
        assert_eq!((w, h), (640, 360));
    }
}
