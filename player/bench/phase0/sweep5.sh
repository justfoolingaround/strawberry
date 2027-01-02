#!/bin/sh
# Phase 0, sweep 5: repeats. 14 configurations x 5 runs, in a seeded shuffled
# order, flat out, with machine conditions recorded before and after each run.
# Paths come from the environment (see player/bench/README.md):
: "${STRAW_PLAYER:=target/release/straw-player}"
: "${MEDIA:?set MEDIA to the folder holding the test clips}"
: "${OUT:?set OUT to a folder for the results of this sweep}"
B=$STRAW_PLAYER
M=$MEDIA
D=$OUT
RESULTS=$OUT/sweep5.jsonl
SEED=20270102
: > "$RESULTS"
cond() {  # one JSON object of machine conditions
  printf '{"t": "%s", "load1": %s, "arm": %s, "core": %s, "throttled": "%s", "temp": %s}' \
    "$(date -u +%FT%TZ)" "$(cut -d' ' -f1 /proc/loadavg)" \
    "$(vcgencmd measure_clock arm | cut -d= -f2)" "$(vcgencmd measure_clock core | cut -d= -f2)" \
    "$(vcgencmd get_throttled | cut -d= -f2)" "$(vcgencmd measure_temp | tr -dc '0-9.')"
}
configs() {
  for clip in bunny60-299.mp4 bunny60-1080-nobf.mp4; do
    for skip in none all; do
      echo "$clip|release|--sink release --decoder-option=skip_loop_filter=$skip"
      echo "$clip|dma-encode|--sink dma-encode --decoder-option=skip_loop_filter=$skip"
    done
  done
  for skip in nokey noref; do
    echo "bunny60-299.mp4|release|--sink release --decoder-option=skip_loop_filter=$skip"
    echo "bunny60-299.mp4|dma-encode|--sink dma-encode --decoder-option=skip_loop_filter=$skip"
  done
  echo "bunny60-299.mp4|encode|--sink encode"
  echo "bunny60-299.mp4|pictures|--sink pictures --distinct 100"
}
# 5 repeats each, shuffled with a fixed seed so the order can be reproduced.
yes $SEED | head -c 1048576 > $D/seed.bytes
for r in 1 2 3 4 5; do configs | sed "s/^/$r|/"; done | shuf --random-source=$D/seed.bytes > $D/sweep5.order
total=$(wc -l < $D/sweep5.order); n=0
while IFS='|' read -r rep clip label args; do
  n=$((n+1)); echo "[$n/$total] rep $rep $clip $args" >&2
  before=$(cond)
  result=$(timeout 240 $B diag bench "$M/$clip" $args) || result="{\"failed\": true, \"code\": $?}"
  after=$(cond)
  echo "{\"sweep\": 5, \"seq\": $n, \"rep\": $rep, \"label\": \"$label\", \"clip\": \"$clip\", \"args\": \"$args\", \"before\": $before, \"after\": $after, \"run\": $result}" >> "$RESULTS"
  sleep 3
done < $D/sweep5.order
echo done >&2
