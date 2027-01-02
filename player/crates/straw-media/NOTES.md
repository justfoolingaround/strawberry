# Media contract coverage

Run `.venv/bin/python player/crates/straw-media/tests/golden/gen_media.py` from the repository root to regenerate `tests/golden/media.json`. The generator uses Python's media modules, synthetic PyAV frames, a fake decoder and a patched monotonic counter. The Rust tests read the checked-in file offline. Additional assertions cover contract boundaries and intended corrections. Test names below refer to `tests/golden.rs`, `tests/state.rs` and the two unit tests in straw-types.

| Rules | Tests and scope |
| --- | --- |
| 1.1–1.5 | `cadence`, `jumps` compare timestamp decisions, quarter intervals, missing time, phase changes and reset boundaries. The corrected final §1 row is KKKK with due −0.85. |
| 1.6 | `cadence`, `conversion_and_epoch` cover source rates and tick conversions. |
| 1.7–1.8 | `live_load`, `slots` cover selection order, load and anchor feedback. Rendering and decoder drain callbacks belong to the adapter. |
| 2.1–2.6 | `fit`, `measured_fit` cover both targets, cropping, SAR, range, scale choice and padding. The odd 533-line raster has nominal top/bottom padding 93/94. Filter-specific chroma alignment is outside the planner. |
| 2.7 | `measured_fit` covers output metadata. Graph rebuild and frame metadata assignment are not covered because these crates own no graph or frames. Compare Source and Target on each call. |
| 2.8 | `fit` covers stride, extra rows and decoder choice. Hardware memory transfer is outside the crate. |
| 3.1–3.5 | `shaping`, `drain_and_retry`, `qualification` cover both NAL families, raw packets, cached and partial headers, AUD boundaries and stream drain. |
| 3.6–3.9 | `correction` checks shifted timestamps, discard, pending prefix retirement and untimed placeholders. |
| 3.10–3.11 | `stall` covers pacing, failure and keyframe takeover. |
| 3.12–3.16 | `shaping`, `reordered_and_missing`, `drain_and_retry`, `hardware` check the timing policies, unbounded FIFO, retry, delayed packets and VBV. Picture type reset and codec flush calls require codec contexts. |
| 3.17–3.20 | `media_origin`, `audio`, `conversion_and_epoch` cover common origins, tick priority, seek conversion and preroll. |
| 4.1–4.11 | `software` compares complete option dictionaries for all five families and checks context limits, profiles, default fields and overrides. |
| 4.12–4.17 | `hardware`, `software` compare all three setups, both external commands, fallback and the additional Pi SPS filter. |
| 5.1–5.5 | `eligibility` covers aliases, bitrate precedence, all gates and 5% boundary. |
| 5.6–5.9 | `snap`, `media_origin`, `shaping` cover search bound, exact zero PTS, key gate, filter selection and packet preparation. Actual demux and bitstream filtering need FFmpeg. |
| 5.10 | `eligibility` checks the first suitable automatic point and its separate bitrate budget. |
| 6.1–6.5 | `capacity`, `paired_writes`, `history` check limits, peer allowance, wait decisions and overflow. Lock scheduling and wakeups are not covered because callers provide synchronization. |
| 6.6–6.9 | `history`, `paired_failure`, `capacity` cover trimming, cancellation, stop, errors, completion and fill statistics. |
| 6.10–6.13 | `landing`, `trimmed` cover key ranking, audio slack, atomicity, clamping, reader release and timeout. |
| 6.14 | `producer` covers bounded sleep, backwards media time and stall reset. |
| 7.1–7.4 | `gate`, `timeout_and_replacement`, `audio` cover offers, epochs, deadline and relative presentation. |
| 7.5–7.7 | `pause`, `gate`, `timeout_and_replacement` cover generation checks, sleep bounds, pause and stall thresholds. |
| 7.8–7.11 | `audio`, `paired_failure`, `media_origin`, `producer` cover Opus setup, drain order, output clock, separate origins and failure. Actual resampling, duration and codec flush are not covered because no codec runs here. |
| 7.12–7.13 | `audio`, `timeout_and_replacement`, `landing`, `shared_payload` cover silence, ownership decisions, continuity and stale stamps. |
| 8.1–8.9 | `slots`, `disposal`, `live_load` cover rate and codec gates, anchoring, re-anchoring, contiguous slots, framing, reference bits and counts. |
| 9.1–9.4 | `qualification`, `pipeline`, `correction` cover shaped output, workloads, timing, fallback and speed. Device benchmarking and zero-size packet filtering at demux remain adapter work. |
| 10.1–10.9 | Departure inventory. Each subsection maps respectively to the tests for §§1–9 above. Existing FFmpeg and diagnostic crates are outside this change. |
| 11 | The distinctions are exercised by the corresponding §§1–9 tests. |

## Caller responsibilities

- Use signed nanoseconds for media values and monotonic seconds for injected clocks. Source ticks convert through i128 with round-to-nearest, ties even. Cadence retains fractional phase in scaled integer nanoseconds. Preserve a rational stream rate directly. Approximate only floating inputs.
- Use Pass::automatic for app proposals. Use Pass::decide for source eligibility, with a lazy backward seek and empty search on failure. Seek again at Snap.ticks even when zero. Filter remux packets with remux_filter before native shaping.
- For re-encoding, call DropAhead before decode. Use Decoder::submit then sleep, decode, and call batch even for empty output. On drain call batch without submit. Process all returned pictures through Cadence::select, copy out when needed, fit, overlay, reset requested picture type to NONE and submit once. Preserve PTS, time base, colour space and the planned range. Drain decoder before encoder. Pass every encoded packet through Packetizer::output. MatchedInputTimestamp matches the first equal submitted backend time, including absence. Unknown stamps consume nothing. On hardware failure use fallback and reopen with the software recipe, retrying the current frame without another FIFO insertion.
- The Annex B scanner is local because shaping needs stripped byte slices, partial parameter-set insertion, raw delimiter bytes and both H.264 and H.265. The H.264-only reader does not provide this combined behaviour. DropAhead validates framing and header eligibility, without attempting full slice decoding. Use the specified Pi filter on output when present. External arguments already contain their filter.
- Keep one condition and mutex around Buffers and Readers for each source. Retry Wait after notification or 250 ms. Wake all after reads, writes, cursor moves, cancellation, stop, end or failure. Run each separate demuxer with its own Pacer, using 50 Hz for audio. Keep old owners alive for outstanding readers. Poll pending seeks at last release and at three seconds, reopening on Seek::Reopen.
- Serialize Timeline operations across tracks. Offer each first item at arrive, wake peers on release and retry after waits. Python releases available tracks on timeout (playback/clock/timeline.py:178–198). Start sinks at run_start and send at relative offsets. Poll after each sleep and observe pause and epoch changes. Feed every encoded audio output through AudioClock, including AUDIO_DRAIN. Generate silence only while another track remains active.
- Diagnostics should use a buffered source, skip empty decode packets, drain fully, and supply actual backend identities. Recipe version 1 records requests. It cannot verify device acceptance.

## Suspected Python defects

Paths are relative to src/strawberry/core/media unless specified.

- source/fit.py:40–46,68–92 bypasses crop, limited range or SAR signalling at exact size and scales anamorphic input using raster aspect. The planner uses visible display aspect and checks range even at exact size.
- source/pyav_source.py:665–682 can synthesize repeated PTS from emitted count and reinterpret valid frame ticks under another time base. Preserve absent source time and rescale explicitly before submission.
- accel/external.py:233–238 can retire timing for a header-only unit. Only a shaped picture consumes timing.
- encode/video.py:40–56 can omit a final standalone flag assignment. Recipes use the known dictionaries directly. Acceptance of profile:v is unverified (encode/video.py:68–101, codecs/specs.py:65–66,184–185).
- source/pyav_source.py:949–975 trusts the first timed key even if later than the requested start. Rust requires a preceding or equal key.
- source/buffer.py:261–265 accepts a one-past-end landing. Rust requires a stored entry. The audio docstring at 253–258 differs from the actual 1 ms tolerance, which Rust follows.
- source/pyav_source.py:175–194,436–450,527–538 can grant extra space for an absent audio peer. Only participating tracks receive peer allowance.
- pace/realtime.py:49–52 resets wall and media origins but leaves the untimed count running. Rust resets the count with the schedule.
- source/pyav_source.py:155–167 computes resampler frame size at input rate. The audio plan uses 960 samples at 48 kHz.
- source/dropahead.py:30–37 can ignore malformed Annex B boundaries. Rust rejects leading junk, empty or header-only NALs, forbidden bits and incomplete delimiters.
