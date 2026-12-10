/**
 * B2 补充单测用假 bot：验证 scan_nearby_blocks 的 box 扫描「section 分片 + 单元格上限」保护。
 *
 * 输出最后一行为 JSON 数组：[caseA, caseB, caseC]
 *   caseA 小 zone(7x2x7)：完整扫描，sharded=false，找到 chest
 *   caseB 大 zone(64x16x64=65536) + max_cells=5000：sharded=true，truncated=true，scanned_cells<=~5000
 *   caseC 大 zone + 默认 max_cells(1e6)：sharded=true，truncated=false，全量扫描 65536 格
 */
const { createBlockHandlers } = require('./handlers/blocks');
const { Vec3 } = require('vec3');

function makeFakeBot(chests) {
  const chestMap = new Set(chests.map((c) => `${c[0]},${c[1]},${c[2]}`));
  const counter = { calls: 0 };
  const bot = {
    entity: { position: new Vec3(0, 0, 0) },
    registry: { blocksByStateId: {} },
    world: { getColumns: () => [], columns: {} },
    blockAt(pos) {
      counter.calls++;
      const k = `${pos.x},${pos.y},${pos.z}`;
      if (chestMap.has(k)) return { name: 'chest', type: 500 };
      return { name: 'stone', type: 1 };
    },
  };
  return { bot, counter };
}

function run() {
  const out = [];
  const matching = 'chest,barrel';

  // caseA 小 zone：chest 在 (3,1,3)
  {
    const { bot, counter } = makeFakeBot([[3, 1, 3]]);
    const h = createBlockHandlers(bot);
    const r = h.scan_nearby_blocks({
      box_min_x: 0, box_max_x: 6, box_min_y: 0, box_max_y: 1, box_min_z: 0, box_max_z: 6,
      matching, max_count: 100000,
    });
    out.push({
      case: 'A_small', count: r.count, sharded: r.sharded, truncated: r.truncated,
      scanned_cells: r.scanned_cells, total_cells: r.total_cells,
      blockAt_calls: counter.calls,
      blocks: (r.blocks || []).map((b) => [b.x, b.y, b.z]),
    });
  }

  // caseB 大 zone + max_cells=5000：chest 放在远角落 (63,15,63)（可能被截断扫不到，属预期）
  {
    const { bot, counter } = makeFakeBot([[63, 15, 63], [1, 1, 1]]);
    const h = createBlockHandlers(bot);
    const r = h.scan_nearby_blocks({
      box_min_x: 0, box_max_x: 63, box_min_y: 0, box_max_y: 15, box_min_z: 0, box_max_z: 63,
      matching, max_count: 1000000, max_cells: 5000,
    });
    out.push({
      case: 'B_big_capped', count: r.count, sharded: r.sharded, truncated: r.truncated,
      scanned_cells: r.scanned_cells, total_cells: r.total_cells, max_cells: r.max_cells,
      shards: r.shards, warning: r.warning, blockAt_calls: counter.calls,
      blocks: (r.blocks || []).map((b) => [b.x, b.y, b.z]),
    });
  }

  // caseC 大 zone + 默认上限(1e6)：全量扫描，不截断
  {
    const { bot, counter } = makeFakeBot([[1, 1, 1]]);
    const h = createBlockHandlers(bot);
    const r = h.scan_nearby_blocks({
      box_min_x: 0, box_max_x: 63, box_min_y: 0, box_max_y: 15, box_min_z: 0, box_max_z: 63,
      matching, max_count: 1000000,
    });
    out.push({
      case: 'C_big_default', count: r.count, sharded: r.sharded, truncated: r.truncated,
      scanned_cells: r.scanned_cells, total_cells: r.total_cells, max_cells: r.max_cells,
      blockAt_calls: counter.calls, blocks: (r.blocks || []).map((b) => [b.x, b.y, b.z]),
    });
  }

  console.log(JSON.stringify(out));
}

try { run(); } catch (e) { console.log(JSON.stringify({ error: e.message, stack: e.stack })); process.exit(1); }
