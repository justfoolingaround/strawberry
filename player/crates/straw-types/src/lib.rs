//! Shared media values, independent of codec backends.
use bytes::Bytes;
use serde::{Deserialize, Serialize};
use std::num::NonZeroU32;

/// Positive ratio, used for frame rates and seconds per tick.
#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize, Deserialize)]
pub struct Rational {
    /// Numerator.
    pub num: NonZeroU32,

    /// Denominator.
    pub den: NonZeroU32,
}
impl Rational {
    /// Construct a positive ratio. Panics on zero.
    #[must_use]
    pub const fn new(n: u32, d: u32) -> Self {
        Self { num: NonZeroU32::new(n).unwrap(), den: NonZeroU32::new(d).unwrap() }
    }

    /// Floating approximation for wall-clock calculations.
    #[must_use]
    pub fn value(self) -> f64 {
        f64::from(self.num.get()) / f64::from(self.den.get())
    }
}
fn rounded(n: i128, d: i128) -> Option<i64> {
    let q = n / d;
    let r = (n % d).abs() * 2;
    i64::try_from(if r > d || (r == d && q % 2 != 0) { q + n.signum() } else { q }).ok()
}

/// Signed nanoseconds. Both tick conversions round nearest, ties even, returning None on overflow.
#[derive(Debug, Default, Clone, Copy, PartialEq, Eq, PartialOrd, Ord, Serialize, Deserialize)]
pub struct MediaTime(pub i64);
impl MediaTime {
    /// Convert source ticks with a single integer rounding.
    #[must_use]
    pub fn from_ticks(t: i64, b: Rational) -> Option<Self> {
        rounded(i128::from(t) * i128::from(b.num.get()) * 1_000_000_000, i128::from(b.den.get())).map(Self)
    }

    /// Convert nanoseconds to ticks.
    #[must_use]
    pub fn ticks(self, b: Rational) -> Option<i64> {
        rounded(i128::from(self.0) * i128::from(b.den.get()), i128::from(b.num.get()) * 1_000_000_000)
    }

    /// Presentation seconds.
    #[must_use]
    pub fn seconds(self) -> f64 {
        self.0 as f64 / 1e9
    }
}

/// Source generation stamped on queued work.
#[derive(Debug, Default, Clone, Copy, PartialEq, Eq, Serialize, Deserialize)]
pub struct Epoch(pub u64);
impl Epoch {
    /// Invalidate outstanding stamps.
    pub fn advance(&mut self) {
        self.0 = self.0.checked_add(1).expect("epoch exhausted");
    }

    /// Whether this stamp belongs to another generation.
    #[must_use]
    pub fn stale(self, current: Self) -> bool {
        self != current
    }
}

/// Encoded payload format.
#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize, Deserialize)]
pub enum Codec {
    /// H264
    H264,
    /// H265
    H265,
    /// Vp8
    Vp8,
    /// Vp9
    Vp9,
    /// Av1
    Av1,
    /// Opus
    Opus,
}

/// Picture random access classification.
#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize, Deserialize)]
pub enum Access {
    /// Requires prior pictures.
    Dependent,
    /// Allows gradual recovery.
    RecoveryPoint,
    /// Can start decoding here.
    Independent,
}

/// Reason for discontinuous delivery.
#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize, Deserialize)]
pub enum Discontinuity {
    /// Position changed.
    Seek,
    /// New source.
    Replacement,
    /// Timestamp jump.
    ClockJump,
    /// Decoder configuration changed.
    CodecChange,
}

/// Encoded picture with shared immutable storage.
#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
#[serde(transparent)]
pub struct AccessUnit(AccessUnitFields);

impl From<AccessUnitFields> for AccessUnit {
    fn from(fields: AccessUnitFields) -> Self {
        Self(fields)
    }
}

impl std::ops::Deref for AccessUnit {
    type Target = AccessUnitFields;
    fn deref(&self) -> &Self::Target {
        &self.0
    }
}

/// Construct an immutable access unit with `AccessUnit::from(fields)`.
#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
pub struct AccessUnitFields {
    /// Video format.
    pub codec: Codec,

    /// Decode time.
    pub dts: Option<MediaTime>,

    /// Parameter set revision.
    pub config_generation: u64,

    /// Random access status.
    pub access: Access,

    /// Presentation time.
    pub pts: Option<MediaTime>,

    /// Presentation length when known.
    pub duration: Option<MediaTime>,

    /// Source stamp.
    pub epoch: Epoch,

    /// Shared encoded bytes.
    pub payload: Bytes,
}

/// Encoded stereo audio packet.
#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
pub struct OpusPacket {
    /// Presentation time.
    pub pts: Option<MediaTime>,

    /// Presentation length when known.
    pub duration: Option<MediaTime>,

    /// Source stamp.
    pub epoch: Epoch,

    /// Shared encoded bytes.
    pub payload: Bytes,
}
#[test]
fn conversion_and_epoch() {
    let b = Rational::new(1001, 60000);
    for t in [-300, 0, 100] {
        assert_eq!(MediaTime::from_ticks(t, b).unwrap().ticks(b), Some(t));
    }
    assert_eq!(MediaTime(-3).ticks(Rational::new(1, 500_000_000)), Some(-2));
    assert_eq!(MediaTime::from_ticks(i64::MAX, Rational::new(1, 1)), None);
    let mut e = Epoch::default();
    let old = e;
    e.advance();
    assert!(old.stale(e));
}

#[test]
fn shared_payload() {
    let unit = AccessUnit::from(AccessUnitFields {
        codec: Codec::H264,
        pts: Some(MediaTime(123)),
        dts: None,
        duration: None,
        epoch: Epoch(2),
        config_generation: 1,
        access: Access::Independent,
        payload: Bytes::from(vec![1, 2, 3]),
    });
    let copy = unit.clone();
    assert_eq!(copy.payload.as_ptr(), unit.payload.as_ptr());
    assert!(copy.epoch.stale(Epoch(3)));
}
