# Media implementation report

Built two FFmpeg-free Rust 2024 crates. straw-types exposes Rational, MediaTime, Epoch, Codec, Access, immutable AccessUnit via AccessUnitFields, OpusPacket and Discontinuity. straw-media exports Cadence, EncodeLoad, DropAhead, geometry, Decoder, Packetizer and Timing, recipe and Request, Pass, Buffers, Readers, Pacer, Timeline, AudioClock and diagnostic qualification functions.

Offline builds, formatting and Clippy with warnings denied passed for both crates. All 32 tests passed (2 type tests and 30 media tests). Regenerating the Python vectors produced identical JSON.

No FFmpeg crates were changed or built. Actual codec execution, device qualification, filter application including the Pi SPS rewrite, async synchronization and sink integration remain caller work.

Suspected Python defects include raster-only and exact-size fit, repeated or reinterpreted timestamps, header-only timing consumption, private option handling, forward keyframe snaps, invalid buffered landings, unused peer allowance, stale untimed pacing counts, resampler sizing and incomplete Annex B checks. NOTES.md records the source lines, intended behaviour, coverage and integration sequence.
