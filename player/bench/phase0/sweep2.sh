#!/bin/sh
# As run on 2027-01-02 (one run per configuration, fixed order); kept to
# reproduce the record. Sweeps 5+ follow the repeat protocol.
# Phase 0, experiment 2: software decoding into dma-bufs the V4L2 encoder imports.
# Paths come from the environment (see player/bench/README.md):
: "${STRAW_PLAYER:=target/release/straw-player}"
: "${MEDIA:?set MEDIA to the folder holding the test clips}"
: "${OUT:?set OUT to a folder for the results of this sweep}"
B=$STRAW_PLAYER
C=$MEDIA/bunny60-299.mp4
D=$OUT
RESULTS=$OUT/sweep2.jsonl
mkdir -p $D; : > "$RESULTS"
run() {
  echo "run: $*" >&2
  timeout 240 "$B" diag bench "$C" "$@" >> "$RESULTS" || echo "{\"failed\": \"$*\", \"code\": $?}" >> "$RESULTS"
  sleep 3
}
run --sink dma-copy
run --sink dma-decode
run --sink dma-decode --threads 2
run --sink pictures --pictures 300
run --sink dma-pictures --pictures 300
run --sink dma-copy-encode
run --sink dma-encode
run --sink dma-encode --threads 3
run --sink dma-encode --threads 2
run --sink dma-encode --depth 8
run --sink dma-encode --paced
run --sink dma-encode --paced --threads 2
# Correctness: keep the encoded streams of the copying and the zero-copy route.
run --sink encode --pictures 600 --out $D/encode.h264
run --sink dma-encode --pictures 600 --out $D/dma-encode.h264
for f in encode dma-encode; do
  echo "psnr $f" >&2
  ffmpeg -hide_banner -nostdin -v error -f h264 -framerate 60 -i $D/$f.h264 -i "$C" \
    -filter_complex "[0:v]setpts=N/60/TB[a];[1:v]setpts=N/60/TB[b];[a][b]psnr=stats_file=$D/$f.psnr" -frames:v 600 -f null - 2>&1 | tail -2
  echo "{\"psnr\": \"$f\", \"frames\": $(wc -l < $D/$f.psnr), \"min_y\": $(awk -F'psnr_y:' '{split($2,a," "); print a[1]}' $D/$f.psnr | sort -g | head -1), \"mean_y\": $(awk -F'psnr_y:' '{split($2,a," "); s+=a[1]; n++} END {print s/n}' $D/$f.psnr)}" >> "$RESULTS"
done
echo done >&2
