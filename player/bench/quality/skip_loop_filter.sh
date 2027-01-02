#!/bin/sh
# Decoder-only quality cost of skipping H.264 deblocking: decode the clip with
# each skip_loop_filter level and compare every picture against the normal
# decode (no encoder in between). Writes per-picture PSNR, SSIM and XPSNR.
: "${CLIP:?set CLIP to the H.264 clip}"
: "${OUT:?set OUT to a folder for the results}"
mkdir -p "$OUT"
{
  echo "clip_sha256 $(sha256sum "$CLIP" | cut -d' ' -f1)"
  echo "ffmpeg $(ffmpeg -version | head -1)"
  echo "started $(date -u +%FT%TZ)"
} > "$OUT/provenance.txt"
# The reference decode's digest, to compare with the same decode on another machine.
ffmpeg -hide_banner -nostdin -v error -threads 1 -i "$CLIP" -map 0:v -f framemd5 "$OUT/reference.framemd5"
# Where the independent (IDR/key) pictures are, for drift against distance from one.
ffprobe -v error -select_streams v:0 -show_entries frame=key_frame,pict_type -of csv=p=0 "$CLIP" > "$OUT/frame-types.csv"
for level in noref bidir nokey all; do
  echo "level $level" >&2
  ffmpeg -hide_banner -nostdin -v error \
    -skip_loop_filter "$level" -i "$CLIP" -i "$CLIP" \
    -filter_complex "[0:v]split=3[a1][a2][a3];[1:v]split=3[b1][b2][b3];[a1][b1]psnr=stats_file=$OUT/$level.psnr;[a2][b2]ssim=stats_file=$OUT/$level.ssim;[a3][b3]xpsnr=stats_file=$OUT/$level.xpsnr" \
    -f null - 2> "$OUT/$level.err"
done
echo done >&2
