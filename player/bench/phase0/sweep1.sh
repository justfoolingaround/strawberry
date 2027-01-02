#!/bin/sh
# As run on 2027-01-02 (one run per configuration, fixed order); kept to
# reproduce the record. Sweeps 5+ follow the repeat protocol.
# Phase 0, experiment 1: where software decode -> V4L2 encode spends its CPU.
# Paths come from the environment (see player/bench/README.md):
: "${STRAW_PLAYER:=target/release/straw-player}"
: "${MEDIA:?set MEDIA to the folder holding the test clips}"
: "${OUT:?set OUT to a folder for the results of this sweep}"
B=$STRAW_PLAYER
C=$MEDIA/bunny60-299.mp4
D=$OUT
RESULTS=$OUT/sweep1.jsonl
: > "$RESULTS"
run() {
  echo "run: $*" >&2
  timeout 240 "$B" diag bench "$C" "$@" >> "$RESULTS" || echo "{\"failed\": \"$*\", \"code\": $?}" >> "$RESULTS"
  sleep 3
}
run --sink release
for t in 1 2 3 4; do run --sink release --threads $t; done
run --sink release --thread-type frame
run --sink release --thread-type slice
run --sink handoff
run --sink copy
run --sink encode
run --sink encode --threads 3
run --sink encode --threads 2
run --sink encode --thread-type slice
run --sink encode-fused
run --sink encode --depth 2
run --sink encode --depth 8
run --sink pictures --pictures 300
run --sink release --paced
run --sink encode --paced
run --sink encode --paced --threads 3
run --sink encode --paced --threads 2
echo done >&2
