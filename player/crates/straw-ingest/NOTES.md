# Straw ingest

## Integration

Create a `ByteSource` with a file, progressive or bridge HTTP input, or an HLS input. Construction is lazy. Call `open` inside Tokio to verify the first byte without consuming it. The blocking facade takes a runtime handle on a separate demux thread. Keep the runtime running. Clone `cancellation()` to interrupt that thread. Use `shutdown` to join the worker. Dropping the source also signals cancellation.

`Read::Epoch` comes before the next initialization or media bytes. Drain and replace the old demuxer, preserving the output clock. For VOD, `Hls::at` starts at the containing retained segment. Use `ByteSource::start` as its retained position and decode preroll to the target. The caller supplies packet timestamps, keyframe handling, stream discovery and decoding.

`Acquisition::open` tries direct inputs once. `Session::acquire` accepts resolver and probe callbacks. Map missing addresses and refusals to `None` or `NoSuchStream`. A probe owns the reader and must return its reusable context with the requested track's presence. Select the first embedded audio track when no distinct input exists. Use `Pair::buffered` under exclusive access to both packet buffers, or `Pair::reopen` and then `Pair::position` with a demux seek callback. The owner retains a held pair and reports demux failures via `fail`. For recovery supply the last consumed picture time, or sound time for audio-only consumption. The next acquisition supersedes the old one. Resource release and the decision to refresh remain with Python. Use only opaque safe IDs. Keep acquired addresses, master and key metadata, and HTTP dependency debug traces out of logs.

## Adapter choices and limits

- The follower accepts only media playlists. For ordinary masters the default is the highest bandwidth non-I-frame variant. `master` exposes resolved variants, alternate rendition and session key references for caller selection. Supply distinct audio explicitly. No adaptive switching or decryption is implemented. `keys` resolves segment key references and encrypted playback fails explicitly.
- m3u8-rs 6 parses masters. Its media representation supports discontinuities and maps but uses one date range per segment, RFC 3339 timestamps and single-precision durations. It lacks typed partial segments and Twitch announcements. The media scanner retains multiple windows, naive UTC dates, original positions, double-precision timing and raw prefix matches. Only configured announcements are fetched ahead. Standard LL-HLS parts and blocking reloads are outside the Python follower rules.
- Ordinary traversal uses stable presentation numbers per resolved address and range. Distinguishing ranges allows separate pieces from one object. Follower numbering always uses the original sequence. Initialization is buffered until complete and committed with the first media chunk. After a partial fragment, keep its declared clock mark and force an epoch before more media. The exact decoded prefix duration is unknowable here.
- A progressive transfer starts with an open-ended range at zero. One interrupted transfer can continue without a timer if range support is indicated. Validate offsets, lengths, totals and available representation validators. Without a validator the upstream must keep the representation stable. No provider retry or query-based expiry heuristic runs in the reader.
- The offline registry lacks reqwest's cookie-store dependencies. A per-acquisition jar handles domain, path, secure, expiry and deletion, with manual redirects for cookie updates and credential stripping. It lacks a browser public-suffix database. Only supply acquisition headers suitable for all selected resources. Set `Requests::proxy_timeouts` for progressive requests formerly routed through the proxy.

## Suspected Python defects

Paths below are relative to `src/strawberry`. P is `ext/streamproxy` and M is `core/media/source`. These are the §9 differences and ambiguities found in the reference.

| Case | Reference | Handling |
| --- | --- | --- |
| D1 | P/server.py:223–264,310–322 | A shared sentinel hides stalls and exceptions. Drain bytes then propagate the cause. |
| D2 | P/follow.py:21–33, P/playlist.py:104–113, P/server.py:231–241 | Followed bytes lose splice information. Emit one epoch for coincident causes. |
| D3 | P/server.py:234–241,339–359, P/timeline.py:27–33 | A failed partial send erases delivered time. Commit on first media and stage initialization. |
| D4 | P/server.py:275–289,369–382, P/playlist.py:77–85 | Redirects leave a stale base. Resolve children at the final location. |
| D5 | M/resolved.py:120–135, M/pyav_source.py:142–147 | Identical audio can open twice. Normalize it to embedded audio. |
| D6 | M/resolved.py:120–124, M/source.py:164–167 | Separate probes can lack sound. Require a positive audio probe. |
| D7 | P/settings.py:28–38, M/constants.py:106–111 | Long intentional holds can time out. Exclude held time from the reader budget. |
| D8 | P/server.py:292–313 | A held end list can terminate prematurely. Wait for release before ending. |
| D9 | P/follow.py:12–33,73–79 | Missing media ranges repeat entire objects. Validate media ranges too. |
| D10 | M/probe.py:40–51, M/resolved.py:87–95, common/privacy.py:47–62 | Host and exception text can leak private data. Return typed causes only. |
| D11 | P/follow.py:98–110, P/server.py:234–241 | A failed announcement may later be recoverable. The explicit scheduling rule still forbids retrying a scheduled sequence. |
| D12 | P/server.py:76–85,114–118 | A global client shares cookies. Scope the jar to one acquisition, shared by its two roles. |

## Offline checks

From the worktree root run `.venv/bin/python -B player/crates/straw-ingest/tests/golden/gen_ingest.py`. The script runs the Python scheduler and timeline, builds the repository's synthetic fMP4 fixture and verifies both streams decode beyond 3.5 seconds with PyAV. Rust compares the emitted bytes against that exact stream. No FFmpeg linkage is required by Cargo.

The tests use an axum router on a random loopback port. When bind is denied, the same router serves Hyper HTTP/1 over a Tokio duplex stream. That fallback exercises framing and body errors but bypasses the reqwest connector. The TLS test uses the local openssl executable for an ephemeral certificate. Under the bind restriction it checks trust with rustls over duplex separately. The fake resolver and paused Tokio clock require no provider service.
