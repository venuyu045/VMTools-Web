'use strict';
/**
 * utf8_compat.js — Minecraft 聊天与 NBT 字符串 UTF-8 / CESU-8（Java Modified UTF-8）兼容解码器
 *
 * 背景（2026-12-30 实机排查）：
 *   QQ 群桥接插件/Java 服务端通过 DataOutputStream.writeUTF 或错误代理对编码，
 *   会把 4 字节增补平面 emoji（如 📣 U+1F4E3）编成 6 字节 CESU-8 / Modified UTF-8：
 *     ED A0 BD ED B3 A3
 *   Node.js 的 Buffer.toString('utf8') 按严格 RFC 3629 解码，会将这 6 个无效字节
 *   逐字节替换为 6 个 U+FFFD（）；3 个 emoji 正好产生 18 个 。
 *
 * 处理策略（两层）：
 *   1. 协议层（无损还原）：patchProtodefUtf8() 在 require('mineflayer') 之前拦截
 *      protodef 的 pstring 读取器（覆盖 minecraft-protocol 与 prismarine-nbt），
 *      快速扫描若含 CESU-8 代理对特征则还原为标准 4 字节 UTF-8；正常文本零额外分配。
 *   2. 显示层（折叠降级）：若服务端发出的字节本身已是字面量 U+FFFD（EF BF BD），
 *      任何客户端都无法无损还原原字符。foldReplacementChars() 将连续 >= minRun 个 
 *      折叠为 [?×N] 提示，避免终端满屏乱码刷屏。
 */

const GLOBAL_DECODER_KEY = '__vmtDecodeUtf8';
const PATCHED_FLAG = '__vmtUtf8CompatPatched';

/**
 * 判断 buffer[start..end) 中是否可能包含 CESU-8 代理对前导字节或 Modified UTF-8 空字符（C0 80）。
 * 正常中文、日文、ASCII、标准 4 字节 emoji 均不含 0xED 0xA0..0xBF 或 0xC0 0x80，走零分配快路径。
 */
function hasCesu8OrModifiedNull(buffer, start, end) {
  for (let i = start; i < end - 1; i++) {
    const b0 = buffer[i];
    if (b0 === 0xed) {
      const b1 = buffer[i + 1];
      if (b1 >= 0xa0 && b1 <= 0xbf) return true;
    } else if (b0 === 0xc0 && buffer[i + 1] === 0x80) {
      return true;
    }
  }
  return false;
}

/**
 * 安全解码 UTF-8 / CESU-8（Java Modified UTF-8）字节区间。
 * @param {Buffer|Uint8Array} buffer
 * @param {number} [start=0]
 * @param {number} [end=buffer.length]
 * @returns {string}
 */
function decodeUtf8OrCesu8(buffer, start = 0, end = buffer.length) {
  if (!buffer || end <= start) return '';
  if (!hasCesu8OrModifiedNull(buffer, start, end)) {
    return Buffer.prototype.toString.call(buffer, 'utf8', start, end);
  }

  // 慢路径：仅将合法 CESU-8 代理对和 Modified UTF-8 NUL 规范化为标准 UTF-8，其余字节原样拷贝
  const out = [];
  let i = start;
  while (i < end) {
    const b0 = buffer[i];

    // Java Modified UTF-8 中的 NUL：0xC0 0x80 → 0x00
    if (b0 === 0xc0 && i + 1 < end && buffer[i + 1] === 0x80) {
      out.push(0x00);
      i += 2;
      continue;
    }

    // 检查合法 CESU-8 高/低代理对（6 字节）：
    //   高代理：ED (A0..AF) (80..BF)
    //   低代理：ED (B0..BF) (80..BF)
    if (
      b0 === 0xed &&
      i + 5 < end &&
      buffer[i + 1] >= 0xa0 && buffer[i + 1] <= 0xaf &&
      (buffer[i + 2] & 0xc0) === 0x80 &&
      buffer[i + 3] === 0xed &&
      buffer[i + 4] >= 0xb0 && buffer[i + 4] <= 0xbf &&
      (buffer[i + 5] & 0xc0) === 0x80
    ) {
      const high =
        ((b0 & 0x0f) << 12) |
        ((buffer[i + 1] & 0x3f) << 6) |
        (buffer[i + 2] & 0x3f);
      const low =
        ((buffer[i + 3] & 0x0f) << 12) |
        ((buffer[i + 4] & 0x3f) << 6) |
        (buffer[i + 5] & 0x3f);
      const codePoint = 0x10000 + (((high - 0xd800) << 10) | (low - 0xdc00));
      out.push(
        0xf0 | (codePoint >> 18),
        0x80 | ((codePoint >> 12) & 0x3f),
        0x80 | ((codePoint >> 6) & 0x3f),
        0x80 | (codePoint & 0x3f)
      );
      i += 6;
      continue;
    }

    out.push(b0);
    i += 1;
  }

  return Buffer.from(out).toString('utf8');
}

/**
 * 将文本中连续出现 >= minRun 个 U+FFFD（）折叠为可读占位标记 `[?×N]`。
 * 保留单个/两个偶然替换字符的原样，只折叠明显成串的坏字节刷屏。
 * @param {string} text
 * @param {number} [minRun=3]
 * @returns {string}
 */
function foldReplacementChars(text, minRun = 3) {
  if (!text || typeof text !== 'string' || !text.includes('\uFFFD')) {
    return text;
  }
  const threshold = Math.max(2, Math.floor(Number(minRun) || 3));
  const re = new RegExp(`\\uFFFD{${threshold},}`, 'g');
  return text.replace(re, (m) => `[?×${m.length}]`);
}

/**
 * 在加载 mineflayer / prismarine-nbt 之前安装 protodef pstring 兼容补丁（幂等）。
 * 注意：同时覆盖编译模式（compiler-utils）与解释模式（utils）。
 * @returns {boolean} 是否成功安装或已安装
 */
function patchProtodefUtf8() {
  globalThis[GLOBAL_DECODER_KEY] = decodeUtf8OrCesu8;

  if (globalThis[PATCHED_FLAG]) {
    return true;
  }

  try {
    const compilerUtils = require('protodef/src/datatypes/compiler-utils');
    if (compilerUtils && compilerUtils.Read && Array.isArray(compilerUtils.Read.pstring)) {
      const origGen = compilerUtils.Read.pstring[1];
      compilerUtils.Read.pstring = [
        'parametrizable',
        (compiler, string) => {
          const enc = (string && string.encoding ? String(string.encoding) : 'utf8').toLowerCase();
          // 仅对 UTF-8 / 默认编码启用 CESU-8 兼容解码，latin1/ascii/hex 等保持原逻辑
          if (enc !== 'utf8' && enc !== 'utf-8') {
            return origGen(compiler, string);
          }
          let code = '';
          if (string.countType) {
            code += 'const { value: count, size: countSize } = ' + compiler.callType(string.countType) + '\n';
          } else if (string.count) {
            code += 'const count = ' + string.count + '\n';
            code += 'const countSize = 0\n';
          } else {
            throw new Error('pstring must contain either count or countType');
          }
          code += 'offset += countSize\n';
          code += 'if (offset + count > buffer.length) {\n';
          code += '  throw new PartialReadError("Missing characters in string, found size is " + buffer.length + " expected size was " + (offset + count))\n';
          code += '}\n';
          code += `return { value: globalThis.${GLOBAL_DECODER_KEY}(buffer, offset, offset + count), size: count + countSize }`;
          return compiler.wrapCode(code);
        },
      ];
    }

    const utils = require('protodef/src/datatypes/utils');
    if (utils && Array.isArray(utils.pstring)) {
      const origRead = utils.pstring[0];
      utils.pstring[0] = function patchedReadPString(buffer, offset, typeArgs, rootNode) {
        const enc = (typeArgs && typeArgs.encoding ? String(typeArgs.encoding) : 'utf8').toLowerCase();
        if (enc !== 'utf8' && enc !== 'utf-8') {
          return origRead.call(this, buffer, offset, typeArgs, rootNode);
        }
        const { getCount, PartialReadError } = require('protodef/src/utils');
        const { size, count } = getCount.call(this, buffer, offset, typeArgs, rootNode);
        const cursor = offset + size;
        const strEnd = cursor + count;
        if (strEnd > buffer.length) {
          throw new PartialReadError(
            'Missing characters in string, found size is ' + buffer.length +
            ' expected size was ' + strEnd
          );
        }
        return {
          value: decodeUtf8OrCesu8(buffer, cursor, strEnd),
          size: strEnd - offset,
        };
      };
    }

    globalThis[PATCHED_FLAG] = true;
    return true;
  } catch (err) {
    // 补丁失败绝不阻塞 bot 启动
    console.error(`[utf8_compat] patch failed: ${err.message}`);
    return false;
  }
}

module.exports = {
  decodeUtf8OrCesu8,
  foldReplacementChars,
  hasCesu8OrModifiedNull,
  patchProtodefUtf8,
};
