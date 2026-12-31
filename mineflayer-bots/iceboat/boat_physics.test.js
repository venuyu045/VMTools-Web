'use strict';
/**
 * boat_physics.test.js — MC 26.3 冰船物理核心与真实赛道加载单元测试
 * 运行: node --test mineflayer-bots/iceboat/boat_physics.test.js
 */
const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');

const { TrackMap, SURF_BLUE_ICE, SURF_PACKED_ICE, SURF_SLIME, SURF_SOLID } = require('./track_map');
const {
  BOAT_HALF_W,
  createBoatState,
  stepBoat,
  getSpeed,
  getSlipAngleDeg,
  wrapYawDeg,
} = require('./boat_physics');

/** 构造一块纯净测试地板 TrackMap（无障碍，方便测理论极速） */
function makeFlatTrack(surfChar, w = 200, h = 20, obstacles = []) {
  return new TrackMap({
    name: 'test-flat',
    width: w,
    height: h,
    offset: [0, 0, 0],
    surfaceY: 28,
    boatY: 29,
    surface: surfChar.repeat(w * h),
    obstacles,
    startGate: [],
    dynamicBlocks: [],
    centerline: [],
    checkpoints: [],
  });
}

test('蓝冰直线理论极速应逼近 3.636 格/tick (72.73 m/s)', () => {
  const track = makeFlatTrack(String.fromCharCode(SURF_BLUE_ICE), 6000, 10);
  const s = createBoatState(5990, 5, 90); // 朝 -X
  for (let i = 0; i < 1200; i++) stepBoat(track, s, 1); // 持续按 W
  const spd = getSpeed(s);
  assert.ok(spd > 3.60 && spd < 3.65, `蓝冰终端速度异常: ${spd.toFixed(4)} 格/tick`);
  assert.ok(s.vx < -3.60 && Math.abs(s.vz) < 1e-6, '向 -X 直线加速不应有 Z 偏移');
});

test('浮冰直线理论极速应逼近 2.0 格/tick (40.0 m/s)', () => {
  const track = makeFlatTrack(String.fromCharCode(SURF_PACKED_ICE), 3000, 10);
  const s = createBoatState(2990, 5, 90);
  for (let i = 0; i < 800; i++) stepBoat(track, s, 1);
  const spd = getSpeed(s);
  assert.ok(spd > 1.99 && spd < 2.01, `浮冰终端速度异常: ${spd.toFixed(4)}`);
});

test('黏液块与混凝土高阻力应快速减速', () => {
  const slimeTrack = makeFlatTrack(String.fromCharCode(SURF_SLIME), 200, 10);
  const ss = createBoatState(100, 5, 90);
  ss.vx = -2.0;
  stepBoat(slimeTrack, ss, 0);
  assert.ok(Math.abs(getSpeed(ss) - 1.6) < 1e-5, `黏液块衰减应为 0.8: ${getSpeed(ss)}`);

  const solidTrack = makeFlatTrack(String.fromCharCode(SURF_SOLID), 200, 10);
  const sc = createBoatState(100, 5, 90);
  sc.vx = -2.0;
  stepBoat(solidTrack, sc, 0);
  assert.ok(Math.abs(getSpeed(sc) - 1.2) < 1e-5, `混凝土衰减应为 0.6: ${getSpeed(sc)}`);
});

test('多方块脚下摩擦采样应取算术平均（浮冰 0.98 + 蓝冰 0.989）', () => {
  // 左半边 x<10 为浮冰，右半边 x>=10 为蓝冰，船骑在 x=10.0 接缝上
  let surf = '';
  for (let z = 0; z < 10; z++) {
    for (let x = 0; x < 20; x++) {
      surf += x < 10 ? '1' : '2';
    }
  }
  const track = new TrackMap({
    width: 20, height: 10, offset: [0, 0, 0],
    surface: surf, obstacles: [], startGate: [], dynamicBlocks: [],
  });
  const s = createBoatState(10.0, 5.5, 90);
  stepBoat(track, s, 0);
  assert.ok(Math.abs(s.friction - 0.9845) < 1e-6, `接缝平均摩擦应为 0.9845, 实测=${s.friction}`);
});

test('左右转向对称性及纯单桨微推力 0.005', () => {
  const track = makeFlatTrack('1', 200, 200);
  const sl = createBoatState(100, 100, 0); // 朝 +Z
  const sr = createBoatState(100, 100, 0);
  stepBoat(track, sl, 4); // 纯左 A
  stepBoat(track, sr, 5); // 纯右 D
  assert.ok(Math.abs(sl.yaw + sr.yaw) < 1e-9, '左右舵 yaw 应对称');
  assert.ok(sl.yaw < 0 && sr.yaw > 0, '朝 +Z 时左转 yaw 应减小、右转应增大');
  assert.ok(Math.abs(getSpeed(sl) - 0.005) < 1e-6, '纯左桨应有 0.005 微推力');
  assert.ok(Math.abs(getSpeed(sr) - 0.005) < 1e-6, '纯右桨应有 0.005 微推力');
});

test('高速蓝冰移动（>3.5 格/tick）不应隧穿 0.25 宽栅栏柱', () => {
  const fence = { minX: 50.375, minZ: 4.0, maxX: 50.625, maxZ: 6.0, height: 1.5, kind: 'fence' };
  const track = makeFlatTrack('2', 120, 10, [fence]);
  const s = createBoatState(53.0, 5.0, 90);
  s.vx = -3.6;
  stepBoat(track, s, 1);
  assert.equal(s.collidedX, true, '必须检测到与栅栏柱的 X 碰撞');
  assert.ok(Math.abs((s.x - BOAT_HALF_W) - fence.maxX) < 1e-6, `船体应停在栅栏右侧表面: x=${s.x}`);
  assert.equal(s.vx, 0, '撞墙轴速度必须清零');
});

test('斜向撞墙应保留切向滑行速度', () => {
  const wall = { minX: 50.0, minZ: 0.0, maxX: 51.0, maxZ: 20.0, height: 1.0, kind: 'solid' };
  const track = makeFlatTrack('1', 100, 20, [wall]);
  const s = createBoatState(52.0, 5.0, 90);
  s.vx = -2.0;
  s.vz = 1.5;
  stepBoat(track, s, 0);
  assert.equal(s.collidedX, true);
  assert.equal(s.collidedZ, false);
  assert.equal(s.vx, 0);
  assert.ok(s.vz > 1.4, `切向速度 Z 应保留滑行: vz=${s.vz}`);
});

test('默认真实赛道 default_track.json 应完整加载并通过逆时针坐标锚点核验', () => {
  const trackPath = path.join(__dirname, 'tracks', 'default_track.json');
  const raw = JSON.parse(fs.readFileSync(trackPath, 'utf8'));
  const track = new TrackMap(raw);
  assert.equal(track.direction, '-x');
  const w = track.localToWorld(69, 32, 28);
  assert.deepEqual(w, { x: 3281, y: 63, z: 7727 });
  assert.equal(track.worldBoatY, 64);
  assert.equal(track.startGate.length, 13);
  assert.equal(track.dynamicBlocks.length, 4);
  assert.ok(track.checkpoints.length >= 20);
  // 校验漂移角与角度工具
  assert.equal(wrapYawDeg(270), -90);
  const st = createBoatState(track.spawn.x, track.spawn.z, track.spawn.yawDeg);
  st.vx = -1;
  st.vz = 1;
  assert.ok(Math.abs(getSlipAngleDeg(st) - (-45)) < 1e-6);
});
