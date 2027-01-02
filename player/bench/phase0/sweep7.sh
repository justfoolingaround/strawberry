#!/bin/sh
# Phase 0, sweep 7: the candidate 1080p60 route on a quiet machine. 1800
# pictures per run, 5 repeats, seeded shuffle; conditions around each run.
# Paths come from the environment (see player/bench/README.md):
: "${STRAW_PLAYER:=target/release/straw-player}"
: "${MEDIA:?set MEDIA to the folder holding the test clips}"
: "${OUT:?set OUT to a folder for the results of this sweep}"
: "${SOURCE_COMMIT:?set SOURCE_COMMIT to the git commit the binary was built from}"
# Optional: commands that quiet the machine and restore it (machine-specific).
# If QUIET_ON is set and fails, the sweep does not run.
B=$STRAW_PLAYER
M=$MEDIA
D=$OUT
RESULTS=$D/sweep7.jsonl
SEED=20270104
mkdir -p $D
if [ -n "$QUIET_ON" ]; then
  sh -c "$QUIET_ON" > $D/quiet-on.txt 2>&1 || { echo "quieting failed; not running" >&2; cat $D/quiet-on.txt >&2; exit 1; }
  trap 'sh -c "$QUIET_OFF" > $D/quiet-off.txt 2>&1' EXIT INT TERM
fi
{
  echo "source_commit $SOURCE_COMMIT"
  echo "binary_sha256 $(sha256sum "$B" | cut -d' ' -f1)"
  echo "script_sha256 $(sha256sum "$0" | cut -d' ' -f1)"
  echo "kernel $(uname -r)"
  echo "firmware $(vcgencmd version 2>/dev/null | tail -1)"
  echo "ffmpeg $(ffmpeg -version 2>/dev/null | head -1)"
  echo "quiet ${QUIET_ON:+yes}"
  echo "started $(date -u +%FT%TZ)"
} > $D/provenance.txt
: > "$RESULTS"
cond() {  # one JSON object of machine conditions
  printf '{"t": "%s", "load1": %s, "arm": %s, "core": %s, "throttled": "%s", "temp": %s}' \
    "$(date -u +%FT%TZ)" "$(cut -d' ' -f1 /proc/loadavg)" \
    "$(vcgencmd measure_clock arm | cut -d= -f2)" "$(vcgencmd measure_clock core | cut -d= -f2)" \
    "$(vcgencmd get_throttled | cut -d= -f2)" "$(vcgencmd measure_temp | tr -dc '0-9.')"
}
configs() {
  for clip in bunny60-299.mp4 bunny60-1080-nobf.mp4; do
    echo "$clip|release|--sink release --pictures 1800"
    for skip in none nokey; do
      echo "$clip|dma-encode|--sink dma-encode --pictures 1800 --decoder-option=skip_loop_filter=$skip"
      echo "$clip|dma-encode-paced|--sink dma-encode --pictures 1800 --paced --decoder-option=skip_loop_filter=$skip"
    done
  done
  echo "bunny60-299.mp4|dma-encode-paced-t2|--sink dma-encode --pictures 1800 --paced --threads 2 --decoder-option=skip_loop_filter=nokey"
}
# 5 repeats each, shuffled with a fixed seed so the order can be reproduced.
yes $SEED | head -c 1048576 > $D/seed.bytes
for r in 1 2 3 4 5; do configs | sed "s/^/$r|/"; done | shuf --random-source=$D/seed.bytes > $D/sweep7.order
total=$(wc -l < $D/sweep7.order); n=0
while IFS='|' read -r rep clip label args; do
  n=$((n+1)); echo "[$n/$total] rep $rep $clip $args" >&2
  before=$(cond)
  result=$(timeout 240 $B diag bench "$M/$clip" $args) || result="{\"failed\": true, \"code\": $?}"
  after=$(cond)
  echo "{\"sweep\": 7, \"seq\": $n, \"rep\": $rep, \"label\": \"$label\", \"clip\": \"$clip\", \"args\": \"$args\", \"before\": $before, \"after\": $after, \"run\": $result}" >> "$RESULTS"
  sleep 3
done < $D/sweep7.order
echo done >&2
