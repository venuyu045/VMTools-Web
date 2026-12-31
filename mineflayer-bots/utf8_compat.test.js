'use strict';
/**
 * utf8_compat.test.js — UTF-8 / CESU-8 兼容解码与  折叠单元测试
 * 运行方式：node utf8_compat.test.js
 */

const assert = require('assert');
const {
  decodeUtf8OrCesu8,
  foldReplacementChars,
  hasCesu8OrModifiedNull,
  patchProtodefUtf8,
} = require('./handlers/utf8_compat');

let passed = 0;
function test(name, fn) {
  fn();
  passed++;
  console.log(`  PASS: ${name}`);
}

console.log('[utf8_compat.test]');

test('普通 ASCII / 中文 / 日文原样解码（快路径）', () => {
  const sample = 'Hello 世界 誕生日 おめでとう [粉丝群]';
  const buf = Buffer.from(sample, 'utf8');
  assert.strictEqual(hasCesu8OrModifiedNull(buf, 0, buf.length), false);
  assert.strictEqual(decodeUtf8OrCesu8(buf, 0, buf.length), sample);
});

test('标准 4 字节 UTF-8 emoji 原样保留（快路径）', () => {
  const sample = '出大事了！📣📣📣都别睡了！';
  const buf = Buffer.from(sample, 'utf8');
  assert.strictEqual(hasCesu8OrModifiedNull(buf, 0, buf.length), false);
  assert.strictEqual(decodeUtf8OrCesu8(buf, 0, buf.length), sample);
});

test('CESU-8 / Modified UTF-8 单 emoji 精确还原（ED A0 BD ED B3 A3 -> 📣）', () => {
  const buf = Buffer.from('eda0bdedb3a3', 'hex');
  assert.strictEqual(hasCesu8OrModifiedNull(buf, 0, buf.length), true);
  assert.strictEqual(decodeUtf8OrCesu8(buf, 0, buf.length), '📣');
});

test('CESU-8 三连 emoji 混合中文精确还原（修复 18 个 ）', () => {
  const prefix = Buffer.from('出大事了！', 'utf8');
  const emoji = Buffer.from('eda0bdedb3a3', 'hex');
  const mid = Buffer.from('都别睡了！', 'utf8');
  const suffix = Buffer.from('我们今年只能活两天了！！！', 'utf8');
  const raw = Buffer.concat([prefix, emoji, emoji, emoji, mid, emoji, emoji, emoji, suffix]);
  // 确认原始 Buffer.toString('utf8') 确实产生 18×2 = 36 个 U+FFFD
  const broken = raw.toString('utf8');
  assert.strictEqual([...broken].filter((c) => c === '\uFFFD').length, 36);
  // 兼容解码 100% 还原
  assert.strictEqual(
    decodeUtf8OrCesu8(raw, 0, raw.length),
    '出大事了！📣📣📣都别睡了！📣📣📣我们今年只能活两天了！！！'
  );
});

test('Java Modified UTF-8 的 C0 80 还原为 NUL', () => {
  const buf = Buffer.from([0x41, 0xc0, 0x80, 0x42]);
  assert.strictEqual(decodeUtf8OrCesu8(buf, 0, buf.length), 'A\x00B');
});

test('孤立代理字节与真正损坏字节不崩溃且保留 U+FFFD', () => {
  const lonelyHigh = Buffer.from([0x41, 0xed, 0xa0, 0xbd, 0x42]);
  const out = decodeUtf8OrCesu8(lonelyHigh, 0, lonelyHigh.length);
  assert.ok(out.startsWith('A') && out.endsWith('B') && out.includes('\uFFFD'));
});

test('foldReplacementChars 仅折叠连续 >= minRun 个 U+FFFD', () => {
  assert.strictEqual(foldReplacementChars('正常文本', 3), '正常文本');
  assert.strictEqual(foldReplacementChars('单个\uFFFD保留', 3), '单个\uFFFD保留');
  assert.strictEqual(foldReplacementChars('两个\uFFFD\uFFFD保留', 3), '两个\uFFFD\uFFFD保留');
  assert.strictEqual(
    foldReplacementChars('出大事了！' + '\uFFFD'.repeat(18) + '都别睡了！', 3),
    '出大事了！[?×18]都别睡了！'
  );
});

test('patchProtodefUtf8 成功补丁后，prismarine-nbt 可无损解码 CESU-8 字符串', () => {
  // 必须先安装补丁再 require prismarine-nbt
  assert.strictEqual(patchProtodefUtf8(), true);
  // 幂等验证
  assert.strictEqual(patchProtodefUtf8(), true);

  // 清除缓存强制重新编译 nbt proto，验证新创建的编译器走兼容解码
  for (const key of Object.keys(require.cache)) {
    if (key.includes('prismarine-nbt')) delete require.cache[key];
  }
  const nbt = require('prismarine-nbt');
  const cesuStr = Buffer.concat([
    Buffer.from('测试', 'utf8'),
    Buffer.from('eda0bdedb3a3', 'hex'),
    Buffer.from('完成', 'utf8'),
  ]);
  const lenBuf = Buffer.alloc(2);
  lenBuf.writeUInt16BE(cesuStr.length, 0);
  // TAG_Compound(0x0a) + empty name(00 00) + TAG_String(0x08) + name "t"(00 01 74) + str + TAG_End(0x00)
  const packet = Buffer.concat([
    Buffer.from([0x0a, 0x00, 0x00, 0x08, 0x00, 0x01, 0x74]),
    lenBuf,
    cesuStr,
    Buffer.from([0x00]),
  ]);
  const parsed = nbt.protos.big.parsePacketBuffer('nbt', packet).data;
  assert.strictEqual(parsed.value.t.value, '测试📣完成');
});

console.log(`\n全部 ${passed} 项测试通过。`);
