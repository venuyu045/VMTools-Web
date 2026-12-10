/**
 * B2 发现层单测用假 bot：验证 scan_loaded_containers 在「registry stateId 与方块名一致」
 * （即原生 26.3 直连、无 ViaProxy 翻译失配）时能正确发现容器坐标。
 *
 * 输出最后一行 JSON：{count, blocks:[{x,y,z}], hitSections, blockNameSample}
 */
const { createBlockHandlers } = require('./handlers/blocks');
const { Vec3 } = require('vec3');

function makeFakeBot() {
  // registry：stateId→name（模拟 26.3 直连，一致映射）
  const blocksByStateId = {
    0: { name: 'air' },
    1: { name: 'stone' },
    500: { name: 'chest' },
  };
  // 一个区块 (0,0)：section0 的 palette 含 stone(1) 与 chest(500)
  const sections = new Array(24).fill(null);
  sections[0] = { palette: [1, 500] };
  const column = { sections };
  const world = {
    getColumns() { return [{ chunkX: 0, chunkZ: 0, column }]; },
    columns: {},
  };
  const bot = {
    entity: { position: new Vec3(5, 2, 7) },
    registry: { blocksByStateId },
    world,
    blockAt(pos) {
      if (pos.x === 5 && pos.y === 2 && pos.z === 7) return { name: 'chest', type: 500 };
      return { name: 'stone', type: 1 };
    },
  };
  return bot;
}

try {
  const handlers = createBlockHandlers(makeFakeBot());
  const r = handlers.scan_loaded_containers({ max_count: 100 });
  const blocks = (r.blocks || []).map((b) => ({ x: b.x, y: b.y, z: b.z }));
  console.log(JSON.stringify({
    count: r.count,
    blocks,
    hitSections: r.debug && r.debug.hitSections,
    blockNameSample: r.debug && r.debug.blockNameSample,
  }));
} catch (e) {
  console.log(JSON.stringify({ error: e.message }));
  process.exit(1);
}
