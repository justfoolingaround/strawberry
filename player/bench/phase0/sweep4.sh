#!/bin/sh
# As run on 2027-01-02 (one run per configuration, fixed order); kept to
# reproduce the record. Sweeps 5+ follow the repeat protocol.
# Phase 0, experiment 1c: cheaper decoding (skipping deblocking where it is
# safest) against its cost in picture quality.
# Paths come from the environment (see player/bench/README.md):
: "${STRAW_PLAYER:=target/release/straw-player}"
: "${MEDIA:?set MEDIA to the folder holding the test clips}"
: "${OUT:?set OUT to a folder for the results of this sweep}"
B=$STRAW_PLAYER
C=$MEDIA/bunny60-299.mp4
D=$OUT
RESULTS=$OUT/sweep4.jsonl
: > "$RESULTS"
run() {
  echo "run: $*" >&2
  timeout 240 "$B" diag bench "$C" "$@" >> "$RESULTS" || echo "{\"failed\": \"$*\", \"code\": $?}" >> "$RESULTS"
  sleep 3
}
psnr() {  # $1 = name of a kept stream
  ffmpeg -hide_banner -nostdin -v error -f h264 -framerate 60 -i $D/$1.h264 -i "$C" \
    -filter_complex "[0:v]setpts=N/60/TB[a];[1:v]setpts=N/60/TB[b];[a][b]psnr=stats_file=$D/$1.psnr" -frames:v 1200 -f null - 2>/dev/null
  echo "{\"psnr\": \"$1\", \"frames\": $(wc -l < $D/$1.psnr), \"min_y\": $(awk -F'psnr_y:' '{split($2,a," "); print a[1]}' $D/$1.psnr | sort -g | head -1), \"mean_y\": $(awk -F'psnr_y:' '{split($2,a," "); s+=a[1]; n++} END {print s/n}' $D/$1.psnr)}" >> "$RESULTS"
}
for skip in none noref bidir nokey all; do run --sink release --decoder-option=skip_loop_filter=$skip; done
run --sink release --decoder-option=flags2=+fast
for skip in none noref bidir all; do
  run --sink dma-encode --paced --threads 2 --decoder-option=skip_loop_filter=$skip --out $D/t2-$skip.h264
  psnr t2-$skip
  run --sink dma-encode --paced --decoder-option=skip_loop_filter=$skip
done
echo done >&2
