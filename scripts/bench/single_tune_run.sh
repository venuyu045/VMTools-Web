#!/usr/bin/env bash
# single_tune_run.sh — 单 bot 端到端调参驱动（真机 16×16，干净高空平台）
# 用法：bash scripts/bench/single_tune_run.sh <phase>
#   phase1: 攻「逐块校验/引擎循环」大头（batch/tick/verify）
#   phase2: 移动参数（advance/range/bandaxis/standOffset）
#   phase3: 微调（controlFacing/fastLook/placeInterval）
set -u
cd /workspace/VMTools-Web/vmtools-next
mkdir -p scripts/bench/raw
PHASE=${1:-phase1}
OUT="scripts/bench/raw/single_tune_${PHASE}_$(date +%Y%m%d_%H%M%S).log"
SIZE=${SIZE:-16}; COLORS=${COLORS:-8}
echo "== single_tune $PHASE size=$SIZE $(date) ==" | tee "$OUT"
run(){ local label="$1"; shift; echo "### $label | $*" | tee -a "$OUT";
  local r0=$(ps -o rss= -p $(cat /workspace/mc-test-runtime/run/pumpkin.pid) 2>/dev/null | awk '{printf "%dMB",int($1/1024)}');
  local t0=$(date +%s%N);
  env "$@" node mineflayer-bots/printer/probe_single_tune.js "$SIZE" "$COLORS" "$label" 2>&1 | grep -E '^RESULT ' | tee -a "$OUT";
  local t1=$(date +%s%N); echo "### wall=$(( (t1-t0)/1000000 ))ms pumpkin_rss=$r0" | tee -a "$OUT"; sleep 1; }

if [ "$PHASE" = "phase1" ]; then
  run base            MB_BPT=32 MB_BATCH=16 MB_TICK=10
  run bpt64_batch32   MB_BPT=64 MB_BATCH=32 MB_TICK=5  MB_VERIFYPOLL=4 MB_VERIFYTO=200
  run bpt128_batch64  MB_BPT=128 MB_BATCH=64 MB_TICK=2 MB_VERIFYPOLL=2 MB_VERIFYTO=100
  run bpt128_batch64_fast MB_BPT=256 MB_BATCH=64 MB_TICK=1 MB_VERIFYPOLL=1 MB_VERIFYTO=60
  run noverify_big    MB_BPT=128 MB_BATCH=64 MB_TICK=2 MB_VERIFY=0
elif [ "$PHASE" = "phase2" ]; then
  run adv3            MB_ADVANCE=3
  run adv2            MB_ADVANCE=2
  run r5              MB_R=5
  run r5_adv5         MB_R=5 MB_ADVANCE=5
  run r3              MB_R=3
  run axis_z          MB_BANDAXIS=z
  run axis_x          MB_BANDAXIS=x
  run standoff0       MB_STAND_OFFSET=0
elif [ "$PHASE" = "phase3" ]; then
  run nocontrolfacing MB_CONTROLFACING=0
  run nofastlook      MB_FASTLOOK=0
  run placeint1       MB_PLACEINTERVAL=1
  run verifyto100     MB_VERIFYTO=100 MB_VERIFYPOLL=4
elif [ "$PHASE" = "best" ]; then
  # 由 phase1/2 结果填入的最优组合（占位，后续覆盖）
  run best MB_BPT=128 MB_BATCH=64 MB_TICK=2 MB_VERIFYPOLL=2 MB_VERIFYTO=100
fi
echo "== single_tune $PHASE done $(date) ==" | tee -a "$OUT"
echo "OUT=$OUT"
