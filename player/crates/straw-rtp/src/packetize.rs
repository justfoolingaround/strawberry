use crate::{Error, av1};

/// Encoded frame format.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum Codec {
    /// H.264 Annex B.
    H264,
    /// H.265 Annex B.
    H265,
    /// VP8 frame.
    Vp8,
    /// VP9 frame.
    Vp9,
    /// AV1 temporal unit.
    Av1,
    /// One 20 ms audio packet.
    Opus,
}

impl Codec {
    /// RTP ticks per second.
    #[must_use]
    pub fn rate(self) -> u32 {
        if self == Self::Opus { 48000 } else { 90000 }
    }

    /// Presentation timestamp relative to a run, in seconds.
    #[must_use]
    pub fn ticks_at(self, start: f64, pts: f64) -> u32 {
        let ticks = |seconds: f64| (seconds * f64::from(self.rate())).round_ties_even() as i64 as u32;
        ticks(start).wrapping_add(ticks(pts))
    }

    /// Detect self-contained NAL or OBU sequences. For other codecs use encoder metadata.
    pub fn independent(self, data: &[u8]) -> Result<bool, Error> {
        match self {
            Self::H264 | Self::H265 => {
                let mut present = 0_u64;
                for n in nalus(data) {
                    let ty = if self == Self::H264 { n[0] & 31 } else { (n[0] >> 1) & 63 };
                    present |= 1 << ty;
                }
                Ok(if self == Self::H264 {
                    const IDR_SPS_PPS: u64 = (1 << 5) | (1 << 7) | (1 << 8);
                    present & IDR_SPS_PPS == IDR_SPS_PPS
                } else {
                    const VPS_SPS_PPS: u64 = 0b111 << 32;
                    const IRAP: u64 = 0b11_1111 << 16;
                    present & VPS_SPS_PPS == VPS_SPS_PPS && present & IRAP != 0
                })
            }
            Self::Av1 => Ok(av1::obus(data)?.iter().any(|o| o[0] >> 3 == 1)),
            _ => Ok(false),
        }
    }
}

/// Per-stream codec descriptor state.
#[derive(Default)]
pub struct Packetizer {
    /// Optional VP9 scalability structure on every packet.
    pub resolution: Option<(u16, u16)>,
    picture: u16,
}
impl Packetizer {
    /// Split transformed bytes, retaining the original VP9 first byte for the P bit.
    pub fn packetize(
        &mut self,
        codec: Codec,
        data: &[u8],
        plain_first: Option<u8>,
        budget: usize,
    ) -> Result<Vec<Vec<u8>>, Error> {
        match codec {
            Codec::H264 | Codec::H265 => nal_packets(data, budget, codec == Codec::H265),
            Codec::Av1 => av1::pack(data, budget),
            Codec::Opus if data.len() > budget => Err(Error::Budget),
            Codec::Opus => Ok(vec![data.to_vec()]),
            Codec::Vp8 | Codec::Vp9 => {
                let vp8 = codec == Codec::Vp8;
                let room = if vp8 {
                    4
                } else if self.resolution.is_some() {
                    6
                } else {
                    1
                };
                if budget <= room {
                    return Err(Error::Budget);
                }
                let first = plain_first.or_else(|| data.first().copied()).unwrap_or_default();
                let inter = first & if first & 0x30 == 0x30 { 2 } else { 4 } != 0;
                let slices = data.chunks(budget - room);
                let count = slices.len();
                let mut packets = Vec::with_capacity(count);
                for (i, slice) in slices.enumerate() {
                    let mut p = if vp8 {
                        let [hi, lo] = (self.picture | 0x8000).to_be_bytes();
                        vec![if i == 0 { 0x90 } else { 0x80 }, 128, hi, lo]
                    } else {
                        let flags = u8::from(inter) * 64 + u8::from(i == 0) * 8 + u8::from(i + 1 == count) * 4;
                        if let Some((w, h)) = self.resolution {
                            let mut d = vec![flags | 2, 16];
                            d.extend(w.to_be_bytes());
                            d.extend(h.to_be_bytes());
                            d
                        } else {
                            vec![flags]
                        }
                    };
                    p.extend_from_slice(slice);
                    packets.push(p);
                }
                if vp8 {
                    self.picture = (self.picture + 1) & 0x7fff;
                }
                Ok(packets)
            }
        }
    }
}

fn nalus(mut data: &[u8]) -> impl Iterator<Item = &[u8]> {
    std::iter::from_fn(move || {
        while !data.is_empty() {
            let Some(i) = data.windows(3).position(|w| w == [0, 0, 1]) else { return Some(std::mem::take(&mut data)) };
            let n = &data[..i];
            data = &data[i + 3..];
            let n = n.strip_suffix(&[0]).unwrap_or(n);
            if !n.is_empty() {
                return Some(n);
            }
        }
        None
    })
}

fn nal_packets(data: &[u8], budget: usize, hevc: bool) -> Result<Vec<Vec<u8>>, Error> {
    let header = if hevc { 2 } else { 1 };
    let mut out = Vec::new();
    for n in nalus(data) {
        if n.len() < header {
            return Err(Error::Invalid);
        }
        if n.len() <= budget {
            out.push(n.to_vec());
            continue;
        }
        if budget <= header + 1 {
            return Err(Error::Budget);
        }
        let (prefix, ty) =
            if hevc { ([n[0] & 0x81 | 0x62, n[1]], (n[0] >> 1) & 63) } else { ([n[0] & 0xe0 | 0x1c, 0], n[0] & 31) };
        let pieces = n[header..].chunks(budget - header - 1);
        let last = pieces.len() - 1;
        for (i, piece) in pieces.enumerate() {
            let mut p = prefix[..header].to_vec();
            p.push(
                ty | if i == 0 {
                    128
                } else if i == last {
                    64
                } else {
                    0
                },
            );
            p.extend_from_slice(piece);
            out.push(p);
        }
    }
    Ok(out)
}
