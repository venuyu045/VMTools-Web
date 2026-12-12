#!/usr/bin/env bash
# fill_cap_run.sh — /fill 批量放置天花板复跑驱动（真机 Pumpkin 26.3 :25565，op/creative）
# 依次跑 solid 绝对上限 + mapart 多色 RLE 各规模；采样服务端 RSS；输出 RESULT 汇总到 raw/。
# 前置：bash /workspace/mc-test-runtime/start.sh（或测试服已在监听 :25565 直接复用）
set -u
cd /workspace/VMTools-Web/vmtools-next
mkdir -p scripts/bench/raw
OUT="scripts/bench/raw/fill_cap_$(date +%Y%m%d_%H%M%S).log"
PIDS=$(cat /workspace/mc-test-runtime/run/pumpkin.pid 2>/dev/null || echo 0)
rss(){ ps -o rss= -p "$PIDS" 2>/dev/null | awk '{printf "%dMB", int($1/1024)}'; }
echo "== fill_cap_run start $(date) pumpkin=$PIDS ==" | tee "$OUT"

run(){ label="$1"; shift; echo "### $label | node probe_fill_cap.js $*" | tee -a "$OUT";
  r0=$(rss); t0=$(date +%s%N);
  timeout 300 node scripts/bench/probe_fill_cap.js "$@" 2>&1 | grep -E "^RESULT " | tee -a "$OUT";
  t1=$(date +%s%N); r1=$(rss);
  echo "### wall=$(( (t1-t0)/1000000 ))ms rss_before=$r0 rss_after=$r1" | tee -a "$OUT"; sleep 1; }

echo "---- A. solid 单条 /fill 绝对上限（实心区一条填充）----" | tee -a "$OUT"
run "solid-32"   solid 32
run "solid-64"   solid 64
run "solid-128"  solid 128
run "solid-181"  solid 181     # 181*181=32761 < 32768 单条上限
run "solid-200"  solid 200     # 40000 > 32768 → 拆 2 条，验证硬上限

echo "---- B. mapart 多色平面（rect 二维合并，流水线）----" | tee -a "$OUT"
run "mapart-32-mixed"  mapart 32 8 mixed 1
run "mapart-64-mixed"  mapart 64 8 mixed 1
run "mapart-128-mixed" mapart 128 8 mixed 1
run "mapart-64-tiles8" mapart 64 8 tiles8 1
run "mapart-64-stripes" mapart 64 8 stripes 1
run "mapart-32-noise"  mapart 32 8 noise 1

echo "---- C. mapart 逐行 run（规范朴素，对比 2D 合并收益）----" | tee -a "$OUT"
export MB_DECOMP=run
run "mapart-64-mixed-run"  mapart 64 8 mixed 1
run "mapart-128-mixed-run" mapart 128 8 mixed 1
unset MB_DECOMP

echo "== fill_cap_run done $(date) ==" | tee -a "$OUT"
echo "OUT=$OUT"
