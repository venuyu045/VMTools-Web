#!/usr/bin/env python3
"""幂等补丁：让 protodef FullPacketParser 对“帧内包解析失败”保帧跳过而非断线。
用法: python3 patch_protodef_skip.py [path/to/serializer.js]
默认目标: ../../node_modules/protodef/src/serializer.js （相对本脚本）
说明: minecraft-protocol 已按 VarInt 长度把入站流拆成“一 chunk = 一完整包”，
      因此跳过单个无法解析的帧是安全的。用于杜绝未建模组件/包导致的整条断线。
"""
import sys, os
default = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "..",
                                       "node_modules", "protodef", "src", "serializer.js"))
p = sys.argv[1] if len(sys.argv) > 1 else default
src = open(p, encoding="utf-8").read()
MARK = "[protodef-skip]"
OLD = """    } catch (e) {
      if (e.partialReadError) {
        if (!this.noErrorLogging) {
          console.log(e.stack)
        }
        return cb()
      } else {
        return cb(e)
      }
    }"""
NEW = """    } catch (e) {
      // 2026-12-13 治本兜底（vmtools）：帧内包解析失败不再向上抛（会断整条连接），
      // 而是“保帧跳过”该包继续。minecraft-protocol 已按 VarInt 长度把入站流拆成
      // “一个 chunk = 一个完整包”，因此跳过单个无法解析的帧是安全的（不会破坏后续帧）。
      // UMPK 对未建模字段同样是“保帧不抛”；此层保证任何未建模/异常包（如某些物品
      // 组件 recipes/banner_patterns/map_id 等）都不会再让 bot 掉线。
      if (!this.noErrorLogging) {
        console.log('[protodef-skip] 跳过无法解析的包(' + chunk.length + 'B): ' + (e && e.message ? e.message : e))
        if (!e.partialReadError) { console.log(e.stack) }
      }
      return cb()
    }"""
if MARK in src:
    print("already patched:", p); sys.exit(0)
if OLD not in src:
    print("ERROR: baseline catch block not found in", p); sys.exit(2)
open(p, "w", encoding="utf-8").write(src.replace(OLD, NEW, 1))
print("patched:", p)
