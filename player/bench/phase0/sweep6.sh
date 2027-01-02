#!/bin/bash
# Phase 0, sweep 6: what slows the software decoder when the hardware encoder
# runs? The decoder runs beside co-runners that load only a core, the memory
# system at set rates, the hardware encoder (1080p, 720p) or the hardware
# decoder. 3 repeats each, seeded shuffle. Raw files kept per trial.
# Paths come from the environment (see player/bench/README.md):
: "${STRAW_PLAYER:=target/release/straw-player}"
: "${MEDIA:?set MEDIA to the folder holding the test clips}"
: "${OUT:?set OUT to a folder for the results of this sweep}"
B=$STRAW_PLAYER
M=$MEDIA
D=$OUT
SEED=20270103
: "${SOURCE_COMMIT:?set SOURCE_COMMIT to the git commit the binary was built from}"
mkdir -p $D
{  # what ran, where: enough to run it again exactly
  echo "source_commit $SOURCE_COMMIT"
  echo "binary_sha256 $(sha256sum "$B" | cut -d' ' -f1)"
  echo "script_sha256 $(sha256sum "$0" | cut -d' ' -f1)"
  echo "kernel $(uname -r)"
  echo "firmware $(vcgencmd version 2>/dev/null | tail -1)"
  echo "libavcodec $(dpkg-query -W -f='${Version}' libavcodec61 2>/dev/null)"
  echo "ffmpeg $(ffmpeg -version 2>/dev/null | head -1)"
  echo "clip_sha256 $(sha256sum $M/bunny60-299.mp4 $M/bunny60-720-nobf.mp4 | cut -c1-64 | tr '\n' ' ')"
  echo "started $(date -u +%FT%TZ)"
} > $D/provenance.txt
corunner() {  # $1 = name; runs in the foreground of its subshell
  case $1 in
    none)       sleep 1 ;;
    cpu-l1)     $B diag load --working-set-kib 16 --seconds 25 ;;
    dram-250)   $B diag load --rate-mib-s 250 --seconds 25 ;;
    dram-500)   $B diag load --rate-mib-s 500 --seconds 25 ;;
    dram-1000)  $B diag load --rate-mib-s 1000 --seconds 25 ;;
    dram-2000)  $B diag load --rate-mib-s 2000 --seconds 25 ;;
    dram-max)   $B diag load --seconds 25 ;;
    enc1080)    $B diag bench $M/bunny60-299.mp4 --sink dma-pictures --distinct 60 --pool-cap 80 --pictures 1500 --paced ;;
    enc720)     $B diag bench $M/bunny60-720-nobf.mp4 --sink pictures --distinct 100 --pictures 1500 --paced ;;
    hwdec)      ffmpeg -hide_banner -nostdin -v error -readrate 1 -c:v h264_v4l2m2m -i $M/bunny60-299.mp4 -t 25 -f null - ;;
  esac
}
sample() {  # 1 s samples of clocks and throttling until killed
  while true; do
    echo "$(date -u +%T) $(for c in arm core h264 isp v3d; do vcgencmd measure_clock $c | cut -d= -f2 | tr '\n' ' '; done)$(vcgencmd get_throttled | cut -d= -f2) $(vcgencmd measure_temp | tr -dc '0-9.')"
    sleep 1
  done
}
{
  for r in 1 2 3; do
    for c in none cpu-l1 dram-250 dram-500 dram-1000 dram-2000 dram-max enc1080 enc720 hwdec; do echo "$r 1 $c"; done
    for c in none dram-max enc1080; do echo "$r 0 $c"; done
  done
} > $D/plan.txt
yes $SEED | head -c 1048576 > $D/seed.bytes
shuf --random-source=$D/seed.bytes $D/plan.txt > $D/order.txt
total=$(wc -l < $D/order.txt); n=0
while read -r rep threads co; do
  n=$((n+1)); T=$D/$(printf %02d $n)-$co-t$threads-r$rep; mkdir -p $T
  echo "[$n/$total] $co decoder-threads=$threads rep $rep" >&2
  cat /proc/loadavg > $T/loadavg-before.txt
  corunner $co > $T/corunner.json 2> $T/corunner.err &
  co_pid=$!
  sleep 4   # the encoder co-runners decode their pictures first
  cat /proc/interrupts > $T/irq-before.txt
  sample > $T/clocks.txt & s_pid=$!
  timeout 120 $B diag bench $M/bunny60-299.mp4 --sink release --pictures 600 --threads $threads > $T/decoder.json 2> $T/decoder.err
  echo $? > $T/decoder.exit
  kill $s_pid; cat /proc/interrupts > $T/irq-after.txt
  wait $co_pid; echo $? > $T/corunner.exit
  sleep 3
done < $D/order.txt
echo done >&2
