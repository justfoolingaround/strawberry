use crate::{Codec, Error, MTU, Packetizer, Transport, sender_report};
use rtp_types::RtpPacketBuilder;
use std::{borrow::Cow, collections::VecDeque};

/// Discord one-byte extension settings.
pub struct Extension {
    /// Use the rich element set, or just playout delay when false.
    pub rich: bool,
    /// Stream identifier.
    pub rid: String,
    /// Usually video or screen.
    pub stream_type: String,
    /// Select the repaired RID element.
    pub repaired: bool,
}
impl Default for Extension {
    fn default() -> Self {
        Self { rich: true, rid: "100".into(), stream_type: "video".into(), repaired: false }
    }
}
impl Extension {
    fn elements(&self, sequence: u16, ms: u64) -> Vec<u8> {
        if !self.rich {
            return vec![81, 0, 0, 0];
        }
        let mut b = vec![0x22, 0, 0, 0, 0x32];
        b.extend_from_slice(&ms.to_be_bytes()[5..]);
        b.extend([0x40, 0, 0x51]);
        b.extend(sequence.to_be_bytes());
        b.extend([0x62, 0, 0, 0, 0x70, u8::from(self.stream_type == "screen"), 0x8c]);
        b.extend([0; 13]);
        for (id, text, fallback) in
            [(10, &self.stream_type, "video"), (if self.repaired { 12 } else { 11 }, &self.rid, "100")]
        {
            let pos = b.len();
            b.push(0);
            b.extend(text.bytes().filter(u8::is_ascii).take(16));
            if b.len() == pos + 1 {
                b.extend_from_slice(fallback.as_bytes());
            }
            b[pos] = (id << 4) | ((b.len() - pos - 2) as u8);
        }
        b.resize(b.len().next_multiple_of(4), 0);
        b
    }
}

/// RTP header fields for one packet.
#[derive(Clone, Copy)]
pub struct Header {
    /// Negotiated seven-bit payload type.
    pub pt: u8,
    /// Final video fragment.
    pub marker: bool,
    /// Wire sequence number.
    pub sequence: u16,
    /// RTP clock ticks.
    pub timestamp: u32,
    /// Synchronization source.
    pub ssrc: u32,
}
impl Header {
    /// Serialize a plaintext packet with optional extension, transport sequence and Unix milliseconds.
    pub fn packet(
        self,
        extension: Option<&Extension>,
        sequence: u16,
        ms: u64,
        payload: &[u8],
    ) -> Result<Vec<u8>, Error> {
        if self.pt > 127 {
            return Err(Error::Invalid);
        }
        let mut builder = RtpPacketBuilder::new()
            .payload_type(self.pt)
            .marker_bit(self.marker)
            .sequence_number(self.sequence)
            .timestamp(self.timestamp)
            .ssrc(self.ssrc)
            .payload(payload);
        let elements;
        if let Some(ext) = extension {
            elements = ext.elements(sequence, ms);
            builder = builder.extension(0xbede, elements.as_slice());
        }
        builder.write_vec().map_err(|_| Error::Invalid)
    }
}

/// An encoded access unit or Opus packet.
#[derive(Clone, Copy)]
pub struct Frame<'a> {
    /// Encoded data, using Annex B for H.26x.
    pub data: &'a [u8],
    /// Explicit RTP timestamp or automatic frame stepping.
    pub timestamp: Option<u32>,
    /// Encoder random-access indication.
    pub independent: bool,
}

/// Connection-wide pre-packetization hook for DAVE or passthrough.
pub trait FrameTransform {
    /// Transform one complete frame, preserving codec framing.
    fn transform<'a>(&mut self, codec: Codec, frame: Frame<'a>) -> Result<Cow<'a, [u8]>, Error>;
}

/// Leave encoded frames untouched.
pub struct Passthrough;
impl FrameTransform for Passthrough {
    fn transform<'a>(&mut self, _: Codec, frame: Frame<'a>) -> Result<Cow<'a, [u8]>, Error> {
        Ok(Cow::Borrowed(frame.data))
    }
}

/// Sealed output of one frame.
pub struct Batch {
    /// RTP datagrams in submission order.
    pub media: Vec<Vec<u8>>,
    /// Unpaced control packet when due.
    pub report: Option<Vec<u8>>,
}

struct Repair {
    ssrc: u32,
    pt: u8,
    seq: u16,
    capacity: usize,
    history: VecDeque<(Header, Vec<u8>)>,
}

/// Sender state for one negotiated stream.
pub struct Sender {
    codec: Codec,
    pt: u8,
    ssrc: u32,
    /// Last primary sequence number.
    pub sequence: u16,
    /// Current media clock in RTP ticks.
    pub timestamp: u32,
    /// Video rate for automatic stepping.
    pub fps: f64,
    /// Video extension configuration.
    pub extension: Option<Extension>,
    /// Codec descriptor state.
    pub packetizer: Packetizer,
    transport_seq: u16,
    repair: Option<Repair>,
    packets: u32,
    octets: u32,
    last_report: Option<u32>,
}

impl Sender {
    /// Start at timestamp zero, with rich extensions on video and no RTX.
    #[must_use]
    pub fn new(codec: Codec, pt: u8, ssrc: u32) -> Self {
        Self {
            codec,
            pt,
            ssrc,
            sequence: 0,
            timestamp: 0,
            fps: 30.0,
            extension: (codec != Codec::Opus).then(Extension::default),
            packetizer: Packetizer::default(),
            transport_seq: 0,
            repair: None,
            packets: 0,
            octets: 0,
            last_report: None,
        }
    }

    /// Configure a separate video RTX stream and reset history. Zero capacity or SSRC disables RTX.
    pub fn configure_rtx(&mut self, pt: u8, ssrc: u32, capacity: usize) -> Result<(), Error> {
        if self.codec == Codec::Opus || pt > 127 {
            return Err(Error::Invalid);
        }
        self.repair = (capacity != 0 && ssrc != 0).then(|| Repair {
            ssrc,
            pt,
            capacity: capacity.min(65536),
            seq: 0,
            history: VecDeque::new(),
        });
        Ok(())
    }

    /// Maximum codec payload including descriptors and reserving room for RTX when enabled.
    #[must_use]
    pub fn budget(&self) -> usize {
        MTU - 12
            - 20
            - self.extension.as_ref().map_or(0, |e| 4 + e.elements(0, 0).len())
            - 2 * usize::from(self.repair.is_some())
    }

    fn seal(&mut self, header: Header, payload: &[u8], ms: u64, key: &mut Transport) -> Result<Vec<u8>, Error> {
        let packet = header.packet(self.extension.as_ref(), self.transport_seq, ms, payload)?;
        if packet.len() + 20 > MTU {
            return Err(Error::Budget);
        }
        let sealed = key.seal_rtp(packet)?;
        if self.extension.as_ref().is_some_and(|e| e.rich) {
            self.transport_seq = self.transport_seq.wrapping_add(1);
        }
        Ok(sealed)
    }

    /// Transform and seal a frame. Supply Unix milliseconds and optionally the current RTP clock for timed reports.
    pub fn send(
        &mut self,
        frame: Frame<'_>,
        hook: &mut dyn FrameTransform,
        key: &mut Transport,
        ms: u64,
        now: Option<u32>,
    ) -> Result<Batch, Error> {
        let wire = hook.transform(self.codec, frame)?;
        let payloads = self.packetizer.packetize(self.codec, &wire, frame.data.first().copied(), self.budget())?;
        let count = payloads.len();
        let mut media = Vec::with_capacity(count);
        let rate = self.codec.rate();
        let ts = frame.timestamp.unwrap_or(self.timestamp);
        for (i, payload) in payloads.into_iter().enumerate() {
            let header = Header {
                pt: self.pt,
                marker: self.codec != Codec::Opus && i + 1 == count,
                sequence: self.sequence.wrapping_add(1),
                timestamp: ts,
                ssrc: self.ssrc,
            };
            media.push(self.seal(header, &payload, ms, key)?);
            self.sequence = header.sequence;
            self.packets = self.packets.wrapping_add(1);
            self.octets = self.octets.wrapping_add(payload.len() as u32);
            if let Some(r) = &mut self.repair {
                if r.history.len() == r.capacity {
                    r.history.pop_front();
                }
                r.history.push_back((header, payload));
            }
        }
        let report = if self
            .last_report
            .is_none_or(|prev| ts.wrapping_sub(prev) < 1 << 31 && (ts < prev || ts / rate > prev / rate))
        {
            let stamp = now.unwrap_or(ts);
            let packet = key.seal_rtcp(sender_report(self.ssrc, stamp, self.packets, self.octets, ms))?;
            self.last_report = Some(stamp);
            Some(packet)
        } else {
            None
        };
        let step = if self.codec == Codec::Opus { 960 } else { (f64::from(rate) / self.fps) as u32 };
        self.timestamp = if frame.timestamp.is_some() { ts } else { ts.wrapping_add(step) };
        Ok(Batch { media, report })
    }

    /// Seal permitted cache hits for this SSRC in request order, with fresh nonces and extensions.
    pub fn retransmit(
        &mut self,
        ssrc: u32,
        lost: &[u16],
        gate: &mut crate::NackGate,
        seconds: f64,
        ms: u64,
        key: &mut Transport,
    ) -> Result<Vec<Vec<u8>>, Error> {
        let mut out = Vec::new();
        if ssrc != self.ssrc || self.repair.is_none() {
            return Ok(out);
        }
        let limit = gate.allow(seconds, lost.len());
        for &seq in lost {
            if out.len() == limit {
                break;
            }
            let r = self.repair.as_mut().unwrap();
            let age = usize::from(self.sequence.wrapping_sub(seq));
            let Some((original, payload)) = r.history.iter().rev().nth(age) else { continue };
            if original.sequence != seq {
                continue;
            }
            r.seq = r.seq.wrapping_add(1);
            let header = Header { sequence: r.seq, pt: r.pt, ssrc: r.ssrc, ..*original };
            let mut body = seq.to_be_bytes().to_vec();
            body.extend_from_slice(payload);
            out.push(self.seal(header, &body, ms, key)?);
        }
        Ok(out)
    }
}
