use crate::{Codec, MediaTime};
use bytes::Bytes;
use std::collections::{BTreeMap, VecDeque};

/// Backend timing contract.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum Timing {
    /// Pass through the packet timestamp.
    Native,

    /// Consume in submission order, as in the Python encoder.
    OrderedPictureFifo,

    /// Remove the first input with a matching backend timestamp.
    MatchedInputTimestamp,
}

/// Encoded picture. NAL codecs use one element per NAL without start codes.
#[derive(Debug, PartialEq, Eq)]
pub struct Picture {
    /// Source presentation time.
    pub pts: Option<MediaTime>,

    /// Packetizer input, a single raw element for other codecs.
    pub units: Vec<Bytes>,

    /// Random-access slice with all required headers present.
    pub complete_key: bool,
}
fn kind(codec: Codec, b: u8) -> u8 {
    if codec == Codec::H265 { (b >> 1) & 63 } else { b & 31 }
}
fn aud(codec: Codec) -> u8 {
    if codec == Codec::H265 { 35 } else { 9 }
}
fn chunks(data: &[u8]) -> impl Iterator<Item = &[u8]> {
    let mut rest = Some(data);
    std::iter::from_fn(move || {
        let bytes = rest.take()?;
        if let Some(i) = bytes.windows(3).position(|w| w == [0, 0, 1]) {
            rest = Some(&bytes[i + 3..]);
            Some(bytes[..i].strip_suffix(&[0]).unwrap_or(&bytes[..i]))
        } else {
            Some(bytes)
        }
    })
}

/// AUD-delimited byte stream. An empty push drains the final access unit.
#[derive(Default)]
pub struct AnnexStream {
    pending: Vec<u8>,
}
impl AnnexStream {
    /// Return complete Annex B packets ready for shaping.
    pub fn push(&mut self, codec: Codec, data: &[u8]) -> Vec<Bytes> {
        // Only the last three bytes can begin a delimiter split across pushes.
        let resume = self.pending.len().saturating_sub(3);
        self.pending.extend_from_slice(data);
        let mut out = Vec::new();
        let mut start = 0;
        for (offset, w) in self.pending[resume..].windows(4).enumerate() {
            let i = resume + offset;
            if w[..3] == [0, 0, 1] && kind(codec, w[3]) == aud(codec) {
                let end = if i > 0 && self.pending[i - 1] == 0 { i - 1 } else { i };
                if end > start {
                    out.push(Bytes::copy_from_slice(&self.pending[start..end]));
                    start = end;
                }
            }
        }
        self.pending.drain(..start);
        if data.is_empty() && !self.pending.is_empty() {
            out.push(std::mem::take(&mut self.pending).into());
        }
        out
    }
}

/// Per-encoder header cache and outstanding presentation times.
pub struct Packetizer {
    codec: Codec,
    policy: Timing,
    sets: BTreeMap<u8, Bytes>,
    queue: VecDeque<(Option<MediaTime>, Option<MediaTime>)>,
}
impl Packetizer {
    /// Create fresh state for a stream.
    #[must_use]
    pub fn new(codec: Codec, policy: Timing) -> Self {
        Self { codec, policy, sets: BTreeMap::new(), queue: VecDeque::new() }
    }

    /// Record one submitted frame and its backend timestamp before encoding.
    pub fn submit(&mut self, pts: Option<MediaTime>, backend: Option<MediaTime>) {
        if self.policy != Timing::Native {
            self.queue.push_back((pts, backend));
        }
    }

    /// Number of outstanding submissions.
    #[must_use]
    pub fn pending(&self) -> usize {
        self.queue.len()
    }

    /// Abandon a failed encoder. Keep only the current submission for retry unless draining.
    pub fn fallback(&mut self, draining: bool) {
        let latest = self.queue.pop_back();
        self.queue.clear();
        self.sets.clear();
        if !draining {
            self.queue.extend(latest);
        }
    }
    fn shape(&mut self, data: Bytes) -> Option<(Vec<Bytes>, bool)> {
        let (sets, vcl, key, delimiter): (&[u8], _, _, _) = match self.codec {
            Codec::H264 => (&[7, 8], 1..=5, 5..=5, Bytes::from_static(&[9, 1])),
            Codec::H265 => (&[32, 33, 34], 0..=31, 16..=21, Bytes::from_static(&[70, 1])),
            _ => return Some((vec![data], false)),
        };
        let mut units = Vec::new();
        let mut types = Vec::new();
        for n in chunks(&data).filter(|n| !n.is_empty()) {
            let k = kind(self.codec, n[0]);
            let unit = data.slice_ref(n);
            if sets.contains(&k) {
                self.sets.insert(k, unit.clone());
            }
            units.push(unit);
            types.push(k);
        }
        if !types.iter().any(|t| vcl.contains(t)) {
            return None;
        }
        if types[0] != aud(self.codec) {
            units.insert(0, delimiter);
        }
        let random = types.iter().any(|t| key.contains(t));
        if random {
            units.splice(1..1, self.sets.iter().filter(|(k, _)| !types.contains(k)).map(|(_, n)| n.clone()));
        }
        Some((units, random && self.sets.len() == sets.len()))
    }

    /// Shape one backend packet including drain output. Header-only packets consume no time.
    pub fn output(&mut self, data: Bytes, backend: Option<MediaTime>) -> Option<Picture> {
        let (units, complete_key) = self.shape(data)?;
        let pts = match self.policy {
            Timing::Native => backend,
            Timing::OrderedPictureFifo => self.queue.pop_front().and_then(|p| p.0),
            Timing::MatchedInputTimestamp => {
                self.queue.iter().position(|p| p.1 == backend).and_then(|i| self.queue.remove(i)).and_then(|p| p.0)
            }
        };
        Some(Picture { pts, units, complete_key })
    }
}
