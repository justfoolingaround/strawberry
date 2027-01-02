use crate::Error;
use rtcp_types::{Fir, Nack, ReceiverReport, SenderReport, prelude::*};

/// Build a block-free sender report with Python's fractional NTP conversion.
#[must_use]
pub fn sender_report(ssrc: u32, timestamp: u32, packets: u32, octets: u32, wall_ms: u64) -> Vec<u8> {
    let seconds = (wall_ms as f64 + 2_208_988_800_000.0) / 1000.0;
    let ntp = ((seconds as u64) << 32) | (seconds.fract() * f64::from(u32::MAX)) as u64;
    let mut bytes = vec![0; 28];
    SenderReport::builder(ssrc)
        .ntp_timestamp(ntp)
        .rtp_timestamp(timestamp)
        .packet_count(packets)
        .octet_count(octets)
        .write_into_unchecked(&mut bytes);
    bytes
}

/// One relevant control message in a compound datagram.
#[derive(Debug)]
pub enum Feedback<'a> {
    /// Receiver statistics including all reception blocks.
    Receiver(ReceiverReport<'a>),
    /// Media SSRC and expanded lost sequences.
    Nack(u32, Vec<u16>),
    /// Picture loss for a media SSRC.
    Pli(u32),
    /// Full intra request with target SSRC and command sequence.
    Fir(u32, u8),
}

/// Parse decrypted compound RTCP. Ignore unrelated packet types and feedback formats.
pub fn feedback(mut data: &[u8]) -> Result<Vec<Feedback<'_>>, Error> {
    let mut out = Vec::new();
    while !data.is_empty() {
        if data.len() < 4 || data[0] >> 6 != 2 {
            return Err(Error::Invalid);
        }
        let len = 4 * (usize::from(u16::from_be_bytes([data[2], data[3]])) + 1);
        let (packet, rest) = data.split_at_checked(len).ok_or(Error::Invalid)?;
        data = rest;
        let pad = if packet[0] & 32 == 0 {
            0
        } else {
            let n = usize::from(packet[len - 1]);
            if n == 0 || n > len - 4 || !rest.is_empty() {
                return Err(Error::Invalid);
            }
            n
        };
        let body = &packet[..len - pad];
        let fmt = packet[0] & 31;
        match packet[1] {
            201 => {
                if body.len() < 8 + 24 * usize::from(fmt) {
                    return Err(Error::Invalid);
                }
                out.push(Feedback::Receiver(ReceiverReport::parse(packet).map_err(|_| Error::Invalid)?));
            }
            205 | 206 => {
                let fci = body.get(12..).ok_or(Error::Invalid)?;
                let media = u32::from_be_bytes(body[8..12].try_into().unwrap());
                match (packet[1], fmt) {
                    (205, 1) if !fci.is_empty() && fci.len() % 4 == 0 => {
                        let nack = Nack::parse(fci).map_err(|_| Error::Invalid)?;
                        out.push(Feedback::Nack(media, nack.entries().collect()));
                    }
                    (206, 1) if fci.is_empty() => out.push(Feedback::Pli(media)),
                    (206, 4) if !fci.is_empty() && fci.len() % 8 == 0 => {
                        let fir = Fir::parse(fci).map_err(|_| Error::Invalid)?;
                        out.extend(fir.entries().map(|e| Feedback::Fir(e.ssrc(), e.sequence())));
                    }
                    (_, 1) | (206, 4) => return Err(Error::Invalid),
                    _ => {}
                }
            }
            _ => {}
        }
    }
    Ok(out)
}

/// Connection-wide fixed-window RTX limiter.
#[derive(Default)]
pub struct NackGate {
    start: f64,
    used: usize,
}
impl NackGate {
    /// Grant up to 64 per request and 400 per second of monotonic time.
    pub fn allow(&mut self, now: f64, wanted: usize) -> usize {
        if now - self.start >= 1.0 {
            self.start = now;
            self.used = 0;
        }
        let n = wanted.min(64).min(400 - self.used);
        self.used += n;
        n
    }
}
