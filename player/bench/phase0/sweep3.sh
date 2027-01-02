#!/bin/sh
# As run on 2027-01-02 (one run per configuration, fixed order); kept to
# reproduce the record. Sweeps 5+ follow the repeat protocol.
# Phase 0, experiment 1b: does the encoder slow the decoder without sharing any
# data? Decoder and encoder run as two processes at once.
# Paths come from the environment (see player/bench/README.md):
: "${STRAW_PLAYER:=target/release/straw-player}"
: "${MEDIA:?set MEDIA to the folder holding the test clips}"
: "${OUT:?set OUT to a folder for the results of this sweep}"
B=$STRAW_PLAYER
C=$MEDIA/bunny60-299.mp4
D=$OUT
RESULTS=$OUT/sweep3.jsonl
: > "$RESULTS"
clocks() {  # sample the ARM clock and throttle state while a run goes
  while sleep 1; do echo "$(vcgencmd measure_clock arm) $(vcgencmd get_throttled) $(vcgencmd measure_temp)"; done
}
pair() {  # $1 = label, then encoder-side args after --
  label=$1; shift
  echo "pair: $label" >&2
  timeout 240 "$B" diag bench "$C" "$@" > $D/side.json &
  side=$!
  sleep 6   # let the encoder side finish loading its pictures
  clocks > $D/clocks.txt & sampler=$!
  timeout 240 "$B" diag bench "$C" --sink release --pictures 600 > $D/main.json
  kill $sampler; wait $side
  echo "{\"pair\": \"$label\", \"decoder\": $(cat $D/main.json), \"encoder\": $(cat $D/side.json), \"clocks\": \"$(sort $D/clocks.txt | uniq -c | sort -rn | head -3 | tr '\n' ';')\"}" >> "$RESULTS"
  sleep 3
}
clocks > $D/clocks.txt & sampler=$!
timeout 240 "$B" diag bench "$C" --sink release --pictures 600 > $D/main.json
kill $sampler
echo "{\"pair\": \"alone\", \"decoder\": $(cat $D/main.json), \"clocks\": \"$(sort $D/clocks.txt | uniq -c | sort -rn | head -3 | tr '\n' ';')\"}" >> "$RESULTS"
sleep 3
pair system-memory-encoder-60fps --sink pictures --pictures 720 --distinct 100 --paced
pair dma-encoder-60fps --sink dma-pictures --pictures 720 --distinct 60 --pool-cap 80 --paced
pair system-memory-encoder-flat-out --sink pictures --pictures 900 --distinct 100
pair dma-encoder-flat-out --sink dma-pictures --pictures 900 --distinct 60 --pool-cap 80
echo done >&2
