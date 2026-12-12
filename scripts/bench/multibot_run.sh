#!/usr/bin/env bash
# multibot_run.sh — 多 bot 并行 strip_sweep 聚合吞吐驱动
# 用法：bash scripts/bench/multibot_run.sh <K> [size] [colors]
#   K 个 bot 进程并发，各在「不相交」区域（不同 MB_DX/MB_DZ）strip_sweep 建 size×size 多色平面；
#   记录聚合块/s、单 bot 块/s、成功率、服务端 RSS。
set -u
cd /workspace/VMTools-Web/vmtools-next
K=${1:-2}; SIZE=${2:-16}; COLORS=${3:-8}
mkdir -p scripts/bench/raw
TS=$(date +%Y%m%d_%H%M%S)
OUT="scripts/bench/raw/multibot_K${K}_${TS}.log"
PIDS=$(cat /workspace/mc-test-runtime/run/pumpkin.pid 2>/dev/null || echo 0)
rss(){ ps -o rss= -p "$PIDS" 2>/dev/null | awk '{printf "%dMB", int($1/1024)}'; }
# 不相交站点偏移（每个区域 16×16 + pad6 ≈ 28×28 footprint，偏移间隔 ≥40）
DX=(24 24 72 72 120 120); DZ=(24 64 24 64 24 64)
declare -a BPIDS
rss0=$(rss)
cpu0=$(awk '{print $1" "$2}' /proc/loadavg)
echo "== multibot K=$K size=$SIZE colors=$COLORS pumpkin=$PIDS rss0=$rss0 load=$cpu0 ==" | tee "$OUT"
T0=$(date +%s%N)
for ((i=0;i<K;i++)); do
  MB_DX=${DX[$i]} MB_DZ=${DZ[$i]} MB_SY=${MB_SY:-96} \
    node --max-old-space-size=192 mineflayer-bots/printer/probe_multibot_strip.js strip "$SIZE" "$COLORS" "mb_$i" \
    > "scripts/bench/raw/mb_${TS}_$i.out" 2>&1 &
  BPIDS+=($!)
  echo "  launched bot $i pid=${BPIDS[$i]} DX=${DX[$i]} DZ=${DZ[$i]}" | tee -a "$OUT"
done
rssPeak=0
for p in "${BPIDS[@]}"; do wait "$p"; done
T1=$(date +%s%N)
WALL_MS=$(( (T1-T0)/1000000 ))
rss1=$(rss)
echo "  all bots done wall=${WALL_MS}ms rss=${rss1}" | tee -a "$OUT"
# 解析每个 bot 的 RESULT
TOTAL_VERIFIED=0; SUM_RATE=0; n=0
for ((i=0;i<K;i++)); do
  line=$(grep -E "^RESULT " "scripts/bench/raw/mb_${TS}_$i.out" | tail -1)
  echo "  bot$i: $line" | tee -a "$OUT"
  if [ -n "$line" ]; then
    v=$(echo "$line" | sed -n 's/.*"verified":\([0-9]*\).*/\1/p')
    r=$(echo "$line" | sed -n 's/.*"ratePerSec":\([0-9.]*\).*/\1/p')
    TOTAL_VERIFIED=$((TOTAL_VERIFIED + ${v:-0}))
    SUM_RATE=$(python3 -c "print(${SUM_RATE}+${r:-0})")
    n=$((n+1))
  fi
done
AGG=$(python3 -c "print(round($TOTAL_VERIFIED/(($WALL_MS)/1000.0),3))")
AVG=$(python3 -c "print(round($SUM_RATE/$n,3) if $n else 0)")
echo "== AGGREGATE K=$K size=$SIZE wall=${WALL_MS}ms sumVerified=$TOTAL_VERIFIED aggBlocksPerSec=$AGG avgSingleBotRatePerSec=$AVG rssPeak=$rss1 ==" | tee -a "$OUT"
echo "OUT=$OUT"
