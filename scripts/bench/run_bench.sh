#!/usr/bin/env bash
# scripts/bench/run_bench.sh — 复跑全部基准（需先起测试服：bash /workspace/mc-test-runtime/start.sh）
#   注意：start.sh 默认会额外起 ViaProxy(占 ~300MB)；本基准走原生 26.3 直连，直接起 Pumpkin 即可省内存：
#     cd /workspace/mc-test-runtime/pumpkin && nohup ./<pumpkin-binary> > ../run/pumpkin.log 2>&1 &
set -u
cd "$(dirname "$0")/../.." || exit 1          # -> vmtools-next/
BENCH=scripts/bench
RAW=$BENCH/raw
mkdir -p "$RAW"
cd mineflayer-bots || exit 1

echo "== 1) 纯放置上限（真机 stone / slab_big default）=="
node printer/printer_real_bench.js stone   default 2>&1 | tee "$RAW/real_stone_default_warm.log" | grep RESULT_OBJ | tail -1
node printer/printer_real_bench.js slab_big default 2>&1 | tee "$RAW/real_slab_big_default_warm.log" | grep RESULT_OBJ | tail -1

echo "== 2) 端到端多色平面 16x16 8色 256块（引擎 autoAdvance + baritone A*）=="
# 2a 贪心（bandScan=false）
MB_MOVER=baritone node printer/probe_multicolor_bench.js 16 8 0 4 9 greedy_16c8   2>&1 | tee "$RAW/mbench_16c8_greedy.log"     | grep RESULT_OBJ | tail -1
# 2b band S-scan R=4 step=9（默认 2R+1）
MB_MOVER=baritone node printer/probe_multicolor_bench.js 16 8 1 4 9 band_16c8_r4s9 2>&1 | tee "$RAW/mbench_16c8_band_s9.log"     | grep RESULT_OBJ | tail -1
# 2c band S-scan R=4 step=8（2R 重叠一档）
MB_MOVER=baritone node printer/probe_multicolor_bench.js 16 8 1 4 8 band_16c8_r4s8 2>&1 | tee "$RAW/mbench_16c8_band_s8ov.log"   | grep RESULT_OBJ | tail -1

echo "== 3) 离线仿真：排序策略游程/换料 =="
cd .. || exit 1
python3 "$BENCH/order_sim.py" --json "$RAW/order_sim.json"

echo "== 4) 离线仿真：baritone-path A* 寻路层微基准 =="
cd mineflayer-bots || exit 1
node ../"$BENCH/astar_bench.js" 32 200 | tee "$RAW/astar_32.log" | tail -1

echo "== done. 原始数据在 $RAW/，汇总见 $BENCH/results.json =="
