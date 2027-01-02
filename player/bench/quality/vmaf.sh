#!/bin/bash
# Per-picture VMAF (v0.6.1 and its no-enhancement-gain variant, NEG) between a
# reference decode and a distorted one, streamed through named pipes so no
# raw video touches the disk. Two modes:
#   decoder: the clip decoded with each skip_loop_filter level, against the
#            normal decode (no encoder in between).
#   e2e:     each encoded file in ENCODED (name: <label>.h264) decoded, against
#            the normal decode of CLIP; pictures are matched in order.
# Paths come from the environment:
: "${CLIP:?set CLIP to the source clip}"
: "${OUT:?set OUT to a folder for the results}"
: "${VMAF:?set VMAF to the vmaf binary}"
MODE=${MODE:-decoder}
mkdir -p "$OUT"
{
  echo "mode $MODE"
  echo "clip_sha256 $(sha256sum "$CLIP" | cut -d' ' -f1)"
  echo "script_sha256 $(sha256sum "$0" | cut -d' ' -f1)"
  echo "vmaf $("$VMAF" --version 2>&1 | head -1) sha256 $(sha256sum "$VMAF" | cut -d' ' -f1)"
  echo "ffmpeg $(ffmpeg -version | head -1)"
  echo "started $(date -u +%FT%TZ)"
} > "$OUT/provenance.txt"
ffprobe -v error -select_streams v:0 -show_entries frame=key_frame,pict_type -of csv=p=0 "$CLIP" > "$OUT/frame-types.csv"
PIPES=$(mktemp -d)
trap 'rm -rf "$PIPES"' EXIT
compare() {  # $1 = label; $2... = ffmpeg input arguments for the distorted decode
  local label=$1; shift
  echo "$label" >&2
  mkfifo "$PIPES/ref.y4m" "$PIPES/dist.y4m"
  ffmpeg -hide_banner -nostdin -v error -i "$CLIP" -map 0:v -fps_mode passthrough -pix_fmt yuv420p -f yuv4mpegpipe -y "$PIPES/ref.y4m" &
  local ref=$!
  ffmpeg -hide_banner -nostdin -v error "$@" -map 0:v -fps_mode passthrough -pix_fmt yuv420p -f yuv4mpegpipe -y "$PIPES/dist.y4m" &
  local dist=$!
  "$VMAF" -q -r "$PIPES/ref.y4m" -d "$PIPES/dist.y4m" \
    --model version=vmaf_v0.6.1:name=vmaf --model version=vmaf_v0.6.1neg:name=vmaf_neg \
    --threads 8 --json -o "$OUT/$label.vmaf.json" > "$OUT/$label.vmaf.err" 2>&1
  echo $? > "$OUT/$label.vmaf.exit"
  wait $ref $dist
  rm -f "$PIPES/ref.y4m" "$PIPES/dist.y4m"
}
case $MODE in
  decoder)
    for level in none noref nokey all; do
      compare "$level" -skip_loop_filter "$level" -i "$CLIP"
    done ;;
  e2e)
    : "${ENCODED:?set ENCODED to the folder of <label>.h264 files}"
    for f in "$ENCODED"/*.h264; do
      echo "$(basename "$f") $(sha256sum "$f" | cut -d' ' -f1)" >> "$OUT/encoded.sha256.txt"
      compare "e2e-$(basename "$f" .h264)" -i "$f"
    done ;;
esac
echo "finished $(date -u +%FT%TZ)" >> "$OUT/provenance.txt"
echo done >&2
