# Transport notes

Run `.venv/bin/python -B player/crates/straw-rtp/tests/golden/gen_wire.py`
from the repository root to refresh the offline fixtures. The generator uses
the local Python package and synthetic inputs. Both PyNaCl modes must work.

## Frame boundary

`src/strawberry/core/playback/sinks.py:96,112,126` serializes frame encryption
and submission across media. Use one shared transform in that same order.
`media/crypto/dave.py:89` delegates the complete frame to the active session
or passes it through. H.26x input to the hook should use four-byte Annex B
start codes. Split the result for RTP. AUD, SEI and parameter sets survive
as individual NALs. Python has no STAP or AP aggregation path. The VP9 P bit
comes from plaintext even when the entire wire frame changes.

The hook owns clear authenticated ranges. In the local davey 0.4 codec
processors these are as follows.

- H.264 preserves start codes and non-slice NALs. Types 1 and 5 keep the NAL
  header and slice prefix through the PPS identifier.
- H.265 preserves start codes, non-VCL NALs and the two-byte VCL headers.
- VP8 preserves ten initial bytes for a key frame and one for a delta frame.
  VP9 and Opus encrypt the whole frame.
- AV1 retains OBU headers, extensions and retained size fields, encrypting
  payloads. The processor can omit the last size. Packetization removes
  internal size fields and skips delimiters, tile lists and padding.

RTP descriptors and extensions are added after this step. Retransmission
reuses the transformed codec payload and generates fresh transport metadata.
The sender shares its extension sequence and RID with RTX as in Python.

## Wire and scheduling choices

`rtp-types` writes the packet including the BEDE preamble. Local code supplies
Discord's exact element order, ASCII filtering and low 24 bits of Unix
milliseconds. Codec fragmentation and AV1's optional balancing pass are local
because the packet builder does not implement these policies. `rtcp-types`
writes SRs and parses RR, NACK and FIR. The outer parser checks individual
lengths and strips padding before FCI parsing because version 0.2 passes all
bytes after the feedback header to its FCI parser.

Use one Transport per fresh key. The injected first counter is the value used
on the first packet. Python starts at 0x80000001. The four little-endian
bytes lead a zero-filled 12 or 24 byte nonce and follow the 16-byte tag.
RTP authenticates the fixed header, CSRCs and four-byte extension preamble.
RTCP authenticates eight bytes. A full counter cycle requires rekeying.

The default rich video budget is 1120 bytes. Configure RTX before sending
with capacity 16384 for Python's history depth. Share one NackGate per
connection. The pacer spends credit on any video packet after quiet time.
Frame independence is metadata for the hook, never an extra burst grant.
The caller handles PLI/FIR keyframe selection and socket writes.

## Suspected Python defects

Paths below are relative to `src/strawberry/core/`.

- `media/rtp/sender.py:175` counts sealed datagram bytes in SRs. Rust counts
  RTP payload octets, excluding headers, extension, tag and nonce.
- `media/rtp/report.py:28` compares seconds without rollover. Rust recognizes
  forward timestamp wrap. `media/feedback/rtcp.py:97` also needs NTP era
  wrapping after 2036. Rust retains the low 32 seconds bits.
- `media/rtp/sender.py:125` and `transport/base_connection.py:395` leave no
  space for the RTX original sequence. Rust reserves two bytes when enabled,
  so fragmentation boundaries can differ. `media/packetize/opus.py:21`
  ignores budget entirely. Rust rejects oversized Opus.
- `media/feedback/rtcp.py:66` consumes padding and later compound packets
  as NACK entries. Rust respects both boundaries.
- `transport/stream_connection.py:160` treats FIR like PLI. Rust reads
  individual FIR targets and command sequences from the FCI.
- `media/pace/realtime.py:49-52` leaves the untimed frame count intact
  after re-anchoring. Rust resets it with the clock.
- `media/packetize/av1.py:69-76` can silently truncate missing extension or
  payload bytes. Rust rejects incomplete OBUs.
- `transport/base_connection.py:346,400` wraps indefinitely under one key.
  Rust permits numeric wrap but refuses to reuse a counter.
