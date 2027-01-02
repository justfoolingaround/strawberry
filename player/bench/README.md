# Benchmarks

Scripts that measure Straw Player's media routes, kept so every published number can be
reproduced. Each sweep is a shell script that runs `straw-player diag bench` (or `diag load`) once per
process and writes raw JSON. `tables.py` turns that raw output into tables. Tables are never
written by hand.

## Build
Build the release binary as described in `player/README.md`, on the machine being measured.
Record the commit (`git rev-parse HEAD`). The sweeps from 6 on write it, the binary's SHA-256,
the kernel, firmware and FFmpeg versions, and the clip hashes to `provenance.txt`.

## Run
```sh
export STRAW_PLAYER=/path/to/target/release/straw-player
export MEDIA=/path/to/clips          # see "Clips"
export OUT=/path/to/results/sweepN   # a fresh folder per sweep
export SOURCE_COMMIT=$(git rev-parse HEAD)   # sweep 6 on
sh phase0/sweep5.sh                  # or: bash phase0/sweep6.sh
```
Run one sweep at a time on an otherwise quiet machine; background load is the largest source of
noise found so far.

## Tables
```sh
python3 tables.py runs       $OUT/sweep4.jsonl   # one row per run
python3 tables.py pairs      $OUT/sweep3.jsonl   # decoder beside an encoder process
python3 tables.py repeats    $OUT/sweep5.jsonl   # median [min-max] and spread per configuration
python3 tables.py contention $OUT                # sweep 6: decoder slowdown per co-runner
```

## Protocol (sweep 5 onward)
- At least 3–5 repeats per configuration, in an order shuffled with a fixed, recorded seed
  (`shuf --random-source`).
- Load average, clocks, throttle flags and temperature recorded around every run.
- Hypotheses and predictions written down before a sweep runs.
- Failed runs are kept in the raw output as `failed` records, never dropped.

Sweeps 1–4 are kept as they ran: one run per configuration, in a fixed order.

## Phase 0: 1080p60 on a Raspberry Pi 4
| Sweep | Question |
|---|---|
| 1 | Where does software decode → V4L2 encode spend its CPU? (sink ladder, threads, depth, pacing) |
| 2 | Does software decoding into dma-bufs the encoder imports (zero copy) close the gap? Correctness by PSNR |
| 3 | Does the encoder slow the decoder from a separate process? |
| 4 | Skipping the H.264 deblocking filter: speed against PSNR |
| 5 | Repeats of the key configurations on two clips |
| 6 | What slows the decoder: CPU, memory traffic at set rates, the encoder at 1080p and 720p, or the hardware decoder? |

## Clips
Big Buck Bunny 60 fps, © Blender Foundation, CC BY 3.0:
- `bunny60-299.mp4`: H.264 High L4.2, 1920×1080, 60 fps, 3.1 Mb/s, B-frames;
- `bunny60-1080-nobf.mp4`: H.264 High, 7 Mb/s, no B-frames;
- `bunny60-720-nobf.mp4`: H.264 High, 1280×720.

SHA-256 hashes are recorded in each sweep's `provenance.txt`.
