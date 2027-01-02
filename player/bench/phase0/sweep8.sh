#!/bin/bash
# Phase 0, sweep 8: why does the auto-threaded software decoder suffer more
# beside the hardware encoder than beside maximum memory traffic? The decoder
# (auto threads, 3 threads, 3 threads kept off CPU0, 1 thread) runs beside
# no load, the 1080p encoder, maximum DRAM traffic and 1000 MiB/s of it, under
# perf stat with one of three counter groups (each within the Cortex-A72's six
# programmable counters, so nothing is multiplexed). 3 repeats, seeded shuffle.
# System-wide CPU time, interrupts and softirqs are kept before and after.
# If QUIET_ON is set and fails, the sweep does not run; QUIET_OFF runs on exit.
# LIMIT=n runs only the first n entries of the order (a smoke test; not data).
# Paths come from the environment (see player/bench/README.md):
: "${STRAW_PLAYER:=target/release/straw-player}"
: "${MEDIA:?set MEDIA to the folder holding the test clips}"
: "${OUT:?set OUT to a folder for the results of this sweep}"
: "${SOURCE_COMMIT:?set SOURCE_COMMIT to the git commit the binary was built from}"
B=$STRAW_PLAYER
M=$MEDIA
D=$OUT
SEED=20270105
mkdir -p $D
{  # what ran, where: enough to run it again exactly
  echo "source_commit $SOURCE_COMMIT"
  echo "binary_sha256 $(sha256sum "$B" | cut -d' ' -f1)"
  echo "script_sha256 $(sha256sum "$0" | cut -d' ' -f1)"
  echo "kernel $(uname -r)"
  echo "firmware $(vcgencmd version 2>/dev/null | tail -1)"
  echo "perf $(perf --version 2>/dev/null)"
  echo "perf_event_paranoid $(cat /proc/sys/kernel/perf_event_paranoid)"
  echo "ffmpeg $(ffmpeg -version 2>/dev/null | head -1)"
  echo "clip_sha256 $(sha256sum $M/bunny60-299.mp4 | cut -c1-64)"
  echo "quiet ${QUIET_ON:+yes}"
  echo "started $(date -u +%FT%TZ)"
} > $D/provenance.txt
# Every group counts cycles (the fixed counter) plus at most six events.
BASE=cycles,instructions,task-clock,context-switches,cpu-migrations
group() {
  case $1 in
    cache) echo "$BASE,r04,r03,r16,r17,r19" ;;          # L1D access/refill, L2D access/refill, bus access
    sync)  echo "$BASE,r60,r61,r6C,r6D,r7E" ;;          # bus reads/writes, LDREX/STREX, DMB
    mode)  echo "cycles:u,cycles:k,instructions:u,instructions:k,task-clock,context-switches,cpu-migrations" ;;
  esac
}
decoder() {  # $1 = layout; the bench's JSON on stdout
  local clip=$M/bunny60-299.mp4 args="--sink release --pictures 600"
  case $1 in
    auto)  $B diag bench $clip $args --threads 0 ;;
    t3)    $B diag bench $clip $args --threads 3 ;;
    t3pin) taskset -c 1-3 $B diag bench $clip $args --threads 3 ;;
    t1)    $B diag bench $clip $args --threads 1 ;;
  esac
}
corunner() {  # $1 = name; runs in the foreground of its subshell
  case $1 in
    none)      sleep 1 ;;
    dram-1000) $B diag load --rate-mib-s 1000 --seconds 25 ;;
    dram-max)  $B diag load --seconds 25 ;;
    enc1080)   $B diag bench $M/bunny60-299.mp4 --sink dma-pictures --distinct 60 --pool-cap 80 --pictures 1500 --paced ;;
  esac
}
snap() {  # $1 = prefix
  cat /proc/stat > $1-stat.txt; cat /proc/interrupts > $1-irq.txt; cat /proc/softirqs > $1-softirq.txt
}
{
  for r in 1 2 3; do
    for l in auto t3 t3pin t1; do
      for c in none enc1080 dram-max dram-1000; do
        for g in cache sync mode; do echo "$r $l $c $g"; done
      done
    done
  done
} > $D/plan.txt
yes $SEED | head -c 1048576 > $D/seed.bytes
shuf --random-source=$D/seed.bytes $D/plan.txt > $D/order.txt
if [ -n "$QUIET_ON" ]; then
  sh -c "$QUIET_ON" > $D/quiet-on.txt 2>&1 || { echo "quieting failed; not running" >&2; cat $D/quiet-on.txt >&2; exit 1; }
  trap 'sh -c "$QUIET_OFF" > $D/quiet-off.txt 2>&1' EXIT INT TERM
  sleep 5
fi
[ -n "$LIMIT" ] && { head -n "$LIMIT" $D/order.txt > $D/order.limited; mv $D/order.limited $D/order.txt; echo "limit $LIMIT (smoke test)" >> $D/provenance.txt; }
total=$(wc -l < $D/order.txt); n=0
while read -r rep layout co grp; do
  n=$((n+1)); T=$D/$(printf %03d $n)-$layout-$co-$grp-r$rep; mkdir -p $T
  echo "[$n/$total] $layout beside $co, counters $grp, rep $rep" >&2
  echo "$(vcgencmd get_throttled | cut -d= -f2) $(vcgencmd measure_temp | tr -dc '0-9.') $(vcgencmd measure_clock arm | cut -d= -f2) $(cat /proc/loadavg)" > $T/before.txt
  corunner $co > $T/corunner.json 2> $T/corunner.err &
  co_pid=$!
  sleep 4   # the encoder co-runner decodes its pictures first
  snap $T/before
  timeout 120 perf stat -x, -o $T/perf.csv -e "$(group $grp)" -- bash -c "$(declare -f decoder); B=$B M=$M decoder $layout" > $T/decoder.json 2> $T/decoder.err
  echo $? > $T/decoder.exit
  snap $T/after
  wait $co_pid; echo $? > $T/corunner.exit
  echo "$(vcgencmd get_throttled | cut -d= -f2) $(vcgencmd measure_temp | tr -dc '0-9.') $(vcgencmd measure_clock arm | cut -d= -f2)" > $T/after.txt
  sleep 3
done < $D/order.txt
echo "finished $(date -u +%FT%TZ)" >> $D/provenance.txt
echo "throttled=$(vcgencmd get_throttled | cut -d= -f2)" >&2
echo done >&2
