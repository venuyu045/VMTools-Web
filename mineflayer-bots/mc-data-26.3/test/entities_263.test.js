#!/usr/bin/env node
/**
 * entities_263.test.js — 26.3 entities.json 实体 id 全表回归（无需服务端）
 *
 * 断言已装到 node_modules 的 minecraft-data('26.3')：
 *   - entities 161 条，id 0..160 连续，逐条 == UMPK 777 entities.json 的 id_num
 *   - villager.id === 143、minecart.id === 86（26.1 旧值 139/85 在 777 已分别是 trident / marker）
 *   - 每条字段名/顺序与 26.1 相同（id/internalId/name/displayName/width/height/type/category/metadataKeys）
 *   - 与 26.1 的差异统计：33 同 / 124 异 / 4 新增
 *
 * 用法：node mc-data-26.3/test/entities_263.test.js   （exit 0 = PASS）
 * 依赖：已跑过 python3 scripts/install_263.py（把 data/pc/26.3 同步进 node_modules）
 */
'use strict'
const fs = require('fs')
const path = require('path')

const MFDIR = path.resolve(__dirname, '..', '..', 'node_modules')
const md = require(path.join(MFDIR, 'minecraft-data'))('26.3')
const md261 = require(path.join(MFDIR, 'minecraft-data'))('26.1')
const UMPK = process.env.UMPK_DATA_JAVA || path.resolve(__dirname, '..', '..', '..', '..', '前置项目', 'UMPK', 'data', 'java')
const up = JSON.parse(fs.readFileSync(path.join(UMPK, '777', 'entities.json'), 'utf8')).entries
const upById = new Map(up.map(e => [e.id.split(':')[1], e.id_num]))

let ok = true
function assert (cond, msg) { console.log((cond ? 'PASS ' : 'FAIL ') + msg); if (!cond) ok = false }

assert(md.entitiesArray.length === 161 && up.length === 161, 'entities 条数 161 == UMPK 777')
assert(md.entitiesArray.every((e, i) => e.id === i && e.internalId === i), 'id 0..160 连续、internalId==id')
assert(md.entitiesArray.every(e => e.id === upById.get(e.name)), '全表 id == UMPK 777 id_num (161/161)')
assert(md.entitiesByName.villager.id === 143, 'villager.id === 143（旧 139）')
assert(md.entitiesByName.minecart.id === 86, 'minecart.id === 86（旧 85）')
assert(md.entitiesArray.find(e => e.id === 139).name === 'trident', '139 在 777 = trident')
assert(md.entitiesArray.find(e => e.id === 85).name === 'marker', '85 在 777 = marker')

const F = ['id', 'internalId', 'name', 'displayName', 'width', 'height', 'type', 'category', 'metadataKeys']
assert(md.entitiesArray.every(e => JSON.stringify(Object.keys(e)) === JSON.stringify(F)), '字段名/顺序 == 26.1 结构')

const names261 = new Set(md261.entitiesArray.map(e => e.name))
const common = md.entitiesArray.filter(e => names261.has(e.name))
const same = common.filter(e => e.id === md261.entitiesArray.find(x => x.name === e.name).id).length
const changed = common.length - same
const added = md.entitiesArray.length - common.length
assert(same === 33 && changed === 124 && added === 4, `差异统计 同${same}/异${changed}/新增${added} == 33/124/4`)
assert(JSON.stringify(md.entitiesArray.filter(e => !names261.has(e.name)).map(e => e.name).sort()) ===
  JSON.stringify(['cushion', 'poplar_boat', 'poplar_chest_boat', 'sulfur_cube']), '新增 4 实体名')

console.log(ok ? '\nALL ENTITIES 263 TESTS PASSED' : '\nENTITIES 263 TESTS FAILED')
process.exit(ok ? 0 : 1)
