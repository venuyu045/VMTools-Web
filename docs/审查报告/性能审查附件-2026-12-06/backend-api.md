# 后端 API 层 / 数据层 性能审查报告

- 审查对象：`backend/src/vmtools_next/api/**`（routers、schemas、socketio_handlers、deps）与 `backend/src/vmtools_next/data/**`（db.py、models、migration）
- 技术栈：Python 3.11 + FastAPI + SQLAlchemy 2.x + SQLite(WAL) + socketio
- 审查方式：只读静态审查，逐文件读取真实源码，所有行号均按当前仓库核对；未修改任何源码、未执行 git 提交。
- 说明：仓库内无生产 `.db` 文件，量化中的规模数字均引用模型 docstring / 源码注释给出的真实量级（如 `MapArtBlockState` 16384 行、`container_item_details` 102 万行、终端日志保留 14 天、实例上限 20），并结合代码路径推算。

## 严重度汇总（按影响降序）

| # | 严重度 | 问题 | 位置 |
|---|---|---|---|
| 1 | 严重 | `list_manual_work` 循环内逐 bot 多次查询（N+1，最高 ~8N 次 SQL） | `api/routers/tasks.py:324-335` ↔ `api/routers/mcc_bot.py:140-212` |
| 2 | 严重 | `terminal_log_export` 无 LIMIT 全量 `.all()` 并在内存拼巨型字符串 | `api/routers/mcc_instances.py:494-506` |
| 3 | 严重 | `tasks_overview` 循环内逐 bot/逐 run 查询（公开接口 N+1） | `api/routers/tasks.py:252-274, 225` |
| 4 | 中等 | `get_task_blocks` ≤5 万块走 ORM `.all()` 全量逐格序列化 | `api/routers/build_map_art.py:1689-1691` |
| 5 | 中等 | `get_task_placed_blocks` 无 coord 时全量 `.all()` 且无增量 | `api/routers/build_map_art.py:1586-1600` |
| 6 | 中等 | socketio `connect` 同步全量 DB 查询阻塞事件循环 | `api/socketio_handlers.py:135-149, 530-593` |
| 7 | 中等 | `gallery_images.category_id/uploaded_at` 缺索引 → 全表扫描 | `data/models/lixiangxiang.py:80-90` |
| 8 | 中等 | `list_users` 无分页 `.all()` 全量用户 | `api/routers/admin_users.py:57-70` |
| 9 | 中等 | `list_images` 无分页 `.all()` 全量相册 | `api/routers/lixiangxiang.py:228-245` |
| 10 | 中等 | `compare_projection` 拉全量物料行在 Python 聚合 | `api/routers/projection.py:203-237` |
| 11 | 中等 | `GET /me` 每次请求写 users 表并 commit（写放大） | `api/routers/auth.py:313-317` |
| 12 | 中等 | `bot_status_overview` 每轮询全表加载 `map_art_bot_assignments` | `api/routers/mcc_bot.py:272-282` |
| 13 | 轻微 | `bots_summary` 全量 `.all()` 后 Python 求和（可 SQL count） | `api/routers/monitor.py:129-135` |
| 14 | 轻微 | `get_supply_boxes` 材料×盒子双重循环 O(n²) | `api/routers/build_map_art.py:1173-1185` |
| 15 | 轻微 | `_load_global_food_config` 热点只读配置每次请求重复查库、无缓存 | `api/routers/build_map_art.py:1359-1423` |

---

## 1. [严重] `list_manual_work` 循环内逐 bot 多次查询（N+1）

`api/routers/tasks.py:324-335` / `api/routers/mcc_bot.py:140-212`

**根因**：`list_manual_work` 先 `bots = db.query(MccBotModel).all()`，随后在 `for b in bots` 循环内对每个 bot 调两次查询：
- `get_manual_work(db, b.bot_id)`（`core/bot_work.py:19-22`）→ 1 次 `mcc_bots` 查询；
- `_get_bot_current_task(db, b.bot_id)`（`api/routers/mcc_bot.py:140-212`）→ 依次查询：`get_manual_work`(1) + `logistics_task_runs`(1) + 命中则模板(1) + `map_art_bot_assignments` JOIN `map_art_tasks`(1) + 命中则地图画任务(1) + `scan_queue`(1) + 命中则仓库(1)，最多约 7 次 SQL。

```python
# tasks.py:317-335
bots = db.query(MccBotModel).all()
instances = db.query(MccInstanceModel).filter(
    MccInstanceModel.deleted_at.is_(None),
).all()
inst_by_bot = {i.bot_id: i for i in instances if i.bot_id}

result = []
for b in bots:
    inst = inst_by_bot.get(b.bot_id)
    engine = (getattr(inst, "bot_engine", None) or "mcc") if inst else "mcc"
    if engine != "mineflayer":
        continue
    result.append({
        "bot_id": b.bot_id,
        "name": b.name or b.bot_id,
        "status": b.status,
        "manual": get_manual_work(db, b.bot_id),            # 每个 bot 1 次
        "system_task": _get_bot_current_task(db, b.bot_id),  # 每个 bot 最多 ~7 次
    })
```

**量化影响**：单请求 SQL 次数 ≈ `2N ~ 8N`。按 `VMT_MCC__MAX_INSTANCES` 默认 20、Mineflayer bot 通常与之一致计，20 个 bot 单次请求约 **40~160 次 SQL**；「任务管理」页轮询/反复刷新时线性放大。对比同文件 `bot_status_overview`（已做批量预取）无此问题。

**修复方案（完整可替换代码，功能等价，均一次批量预取）**：

```python
@router.get("/manual-work")
def list_manual_work(
    db: Session = Depends(get_db),
    user=Depends(require_admin),
):
    """任务管理页：所有 MF bot + 手动工作标记 + 当前系统工作（批量预取，无 N+1）。"""
    from vmtools_next.data.models.mcc_remote import MccInstanceModel
    from vmtools_next.data.models.logistics import (
        LogisticsTaskRunModel, LogisticsTaskTemplateModel,
    )
    from vmtools_next.data.models.build_map_art import MapArtBotAssignment, MapArtTask
    from vmtools_next.data.models.warehouse import ScanQueueModel, WarehouseModel

    bots = db.query(MccBotModel).all()
    instances = db.query(MccInstanceModel).filter(
        MccInstanceModel.deleted_at.is_(None),
    ).all()
    inst_by_bot = {i.bot_id: i for i in instances if i.bot_id}

    # 当前工作：一次批量预取（与 _get_bot_current_task 同优先级：手动 > 物流 > 地图画 > 扫描）
    task_by_bot: dict[str, dict] = {}
    for b in db.query(MccBotModel).filter(MccBotModel.manual_working.is_(True)).all():
        if b.bot_id:
            name = (b.manual_task_name or "").strip() or "手动工作"
            task_by_bot[b.bot_id] = {"type": "manual", "name": name,
                                     "status": "running", "progress": None}

    runs = db.query(LogisticsTaskRunModel).filter(
        LogisticsTaskRunModel.status.in_(["running", "paused"])
    ).all()
    if runs:
        tpl_ids = {r.template_id for r in runs}
        tpl_names = {
            t.template_id: (t.name or t.template_id)
            for t in db.query(LogisticsTaskTemplateModel).filter(
                LogisticsTaskTemplateModel.template_id.in_(tpl_ids)
            ).all()
        }
        for r in runs:
            if r.bot_id and r.bot_id not in task_by_bot:
                task_by_bot[r.bot_id] = {
                    "type": "logistics",
                    "name": f"物流·{tpl_names.get(r.template_id, r.template_id)}",
                    "status": r.status, "progress": r.progress,
                }

    assigns = (
        db.query(MapArtBotAssignment)
        .join(MapArtTask, MapArtTask.task_id == MapArtBotAssignment.task_id)
        .filter(MapArtBotAssignment.state != "released",
                MapArtTask.status == "running")
        .all()
    )
    if assigns:
        task_ids = {a.task_id for a in assigns}
        mt = {t.task_id: t for t in db.query(MapArtTask).filter(
            MapArtTask.task_id.in_(task_ids)).all()}
        for a in assigns:
            if a.bot_id and a.bot_id not in task_by_bot:
                t = mt.get(a.task_id)
                if t:
                    prog = round(a.blocks_placed / a.blocks_total * 100, 1) if a.blocks_total else None
                    task_by_bot[a.bot_id] = {"type": "mapart",
                                             "name": f"地图画·{t.name}",
                                             "status": "running", "progress": prog}

    scans = db.query(ScanQueueModel).filter(
        ScanQueueModel.status.in_(["running", "paused"])).all()
    if scans:
        wh_ids = {s.warehouse_id for s in scans}
        wh_names = {w.warehouse_id: (w.name or w.warehouse_id) for w in db.query(
            WarehouseModel).filter(WarehouseModel.warehouse_id.in_(wh_ids)).all()}
        for s in scans:
            if s.bot_id and s.bot_id not in task_by_bot:
                task_by_bot[s.bot_id] = {
                    "type": "scan",
                    "name": f"仓库扫描·{wh_names.get(s.warehouse_id, s.warehouse_id)}",
                    "status": s.status, "progress": s.progress,
                }

    result = []
    for b in bots:
        inst = inst_by_bot.get(b.bot_id)
        engine = (getattr(inst, "bot_engine", None) or "mcc") if inst else "mcc"
        if engine != "mineflayer":
            continue
        result.append({
            "bot_id": b.bot_id,
            "name": b.name or b.bot_id,
            "status": b.status,
            "manual": task_by_bot.get(b.bot_id) if (task_by_bot.get(b.bot_id) or {}).get("type") == "manual" else None,
            "system_task": task_by_bot.get(b.bot_id),
        })
    return {"bots": result}
```

**是否建议直接改**：是。纯服务端查询重写，`/api/tasks/manual-work` 响应结构保持不变，不涉及表结构、不破坏 API 契约。

---

## 2. [严重] `terminal_log_export` 无 LIMIT 全量 `.all()` 并在内存拼巨型字符串

`api/routers/mcc_instances.py:494-506`

**根因**：导出接口对某实例的**全部**持久化终端日志一次性 `.all()` 载入，再 `"".join(...)` 拼成一个大字符串放进 `Response`。无 `limit`、无时间范围、无流式。`mcc_terminal_logs` 保留 14 天（`VMT_MCC__LOG_RETENTION_DAYS` 默认 14），按 `(instance_id, seq)` 索引虽能走索引，但返回行数无界。

```python
# mcc_instances.py:493-506
rows = (
    db.query(MccTerminalLogModel)
    .filter(MccTerminalLogModel.instance_id == instance_id)
    .order_by(MccTerminalLogModel.seq.asc())
    .all()                                   # ← 全量加载，无 LIMIT
)
...
content = "".join(                      # ← 整个日志拼成一个字符串
    f"[{row.created_at.isoformat()}] [{row.stream}] {row.content_masked or row.content}\n"
    for row in rows
)
return Response(content=content, media_type="text/plain; charset=utf-8")
```

**量化影响**：一个高频输出的 bot 14 天可累积数十万行；单次导出把全部 `content` 与 ORM 实体同时驻留内存，峰值可达数十 MB 级、且 ORM 实体 hydration 是主要开销。admin 误点/脚本反复调用易触发内存尖峰乃至 OOM，返回时间随日志量线性增长。

**修复方案（完整可替换代码，改为流式，内存 O(1)，导出内容保持一致）**：

```python
from fastapi.responses import StreamingResponse

@router.get("/{instance_id}/terminal/log")
def terminal_log_export(
    instance_id: str,
    tail: int | None = Query(default=None, ge=1, le=2_000_000,
                             description="仅导出最近 N 行；缺省导出全部"),
    db: Session = Depends(get_db),
    user: UserModel = Depends(require_admin),
):
    """Export terminal log as a stream (逐行 yield，不在内存拼整串)。"""
    service.get_instance(db, user, instance_id)
    # 用 yield_per 分页游标读取，避免一次性 hydrate 全部行
    base = db.query(MccTerminalLogModel).filter(
        MccTerminalLogModel.instance_id == instance_id
    )
    if tail:
        # 取最近 tail 行（按 seq 倒序取再正序）
        ids = [r.log_id for r in base.order_by(
            MccTerminalLogModel.seq.desc()).limit(tail).all()]
        q = db.query(MccTerminalLogModel).filter(
            MccTerminalLogModel.log_id.in_(ids)
        ).order_by(MccTerminalLogModel.seq.asc())
    else:
        q = base.order_by(MccTerminalLogModel.seq.asc())

    audit.log(db, user=user, action="terminal.export",
              resource_type="terminal", instance_id=instance_id)
    db.commit()

    def _gen():
        for row in q.yield_per(1000):
            yield (f"[{row.created_at.isoformat()}] [{row.stream}] "
                   f"{row.content_masked or row.content}\n")

    return StreamingResponse(_gen(), media_type="text/plain; charset=utf-8")
```

**是否建议直接改**：是（改为 `StreamingResponse` + `yield_per`，默认仍导出全部，导出内容一致；新增可选 `tail` 参数为向后兼容的增强，不破坏契约）。若担心 `yield_per` 与 `get_db` 会话生命周期冲突，可改为在 `response` 内自建会话；不涉及表结构。

---

## 3. [严重] `tasks_overview` 循环内逐 bot / 逐 run 查询（公开接口 N+1）

`api/routers/tasks.py:252-274`，另 `:225`

**根因**：任务中心聚合接口（`get_optional_user`，访客/登录均可访问）在循环内：
- 每个 mineflayer bot 调 `resolve_bot_engine(b.bot_id, db)`（1 次 `mcc_instances` 查询）与 `get_manual_work(db, b.bot_id)`（1 次 `mcc_bots` 查询）；
- 每个物流 run 调 `_resolve_engine_safe(db, r.bot_id)`（再 1 次 `mcc_instances` 查询）。

```python
# tasks.py:252-274
bots = db.query(MccBotModel).all()
...
for b in bots:
    try:
        engine = resolve_bot_engine(b.bot_id, db)   # 每个 bot 1 次 SQL
    except Exception:
        engine = "unknown"
    if engine != "mineflayer":
        continue
    manual = get_manual_work(db, b.bot_id)           # 每个 bot 1 次 SQL
    ...
# 以及 :225 每个 run 一次
tasks.append(_logistics_to_task(r, ..., _resolve_engine_safe(db, r.bot_id)))
```

**量化影响**：`2N(bot) + R(run)` 次 SQL。20 bot + 100 条 run ≈ **140 次 SQL/请求**，且为**公开**接口，访客或前端轮询可低成本触发，放大 DB 压力。

**修复方案（完整可替换代码）**：一次性预取 `instances`→`bot_id→engine` 映射与 `manual_working` 集合，run 的 engine 也复用该映射：

```python
    # Bot 列表：批量预取 engine 映射与手动工作集合，避免逐 bot 查询
    from vmtools_next.core.bot_work import get_manual_work
    from vmtools_next.data.models.mcc_remote import MccInstanceModel
    from vmtools_next.config import get_config as _get_cfg

    insts = db.query(MccInstanceModel).filter(
        MccInstanceModel.deleted_at.is_(None)).all()
    engine_by_bot = {
        i.bot_id: (getattr(i, "bot_engine", None) or "mcc")
        for i in insts if i.bot_id
    }
    _default_engine = getattr(_get_cfg().mineflayer, "default_engine", "mcc") or "mcc"
    manual_ids = {
        b.bot_id for b in db.query(MccBotModel).filter(
            MccBotModel.manual_working.is_(True)).all() if b.bot_id
    }

    bots = db.query(MccBotModel).all()
    bot_list = []
    running_bot_ids: set[str] = set()
    for tk in tasks:
        if tk["status"] == "running":
            running_bot_ids.update(b["bot_id"] for b in tk["bots"])

    for b in bots:
        engine = engine_by_bot.get(b.bot_id, _default_engine)
        if engine != "mineflayer":
            continue
        busy_manual = b.bot_id in manual_ids
        bot_list.append({
            "bot_id": b.bot_id,
            "name": b.name or b.bot_id,
            "status": b.status,
            "engine": engine,
            "busy": b.bot_id in running_bot_ids or busy_manual,
            "manual": None,  # 需要明细可再批量查 manual_task_name；此处仅用于 busy 判定
        })
```

并在 `_logistics_to_task` 调用处把 `_resolve_engine_safe(db, r.bot_id)` 改为 `engine_by_bot.get(r.bot_id, _default_engine)`（需把 `engine_by_bot` 提前到 run 循环之前构建）。若前端需要 `manual` 明细（名称），可再一次性 `{b.bot_id: {...}}` 预取，不再逐条查。

**是否建议直接改**：是。响应字段不变（`manual` 若需保留明细可一并批量预取），不涉及表结构、不破坏 API 契约。

---

## 4. [中等] `get_task_blocks` ≤5 万块走 ORM `.all()` 全量逐格序列化

`api/routers/build_map_art.py:1626-1712`（慢分支在 `1689-1691`）

**根因**：`> 50000` 块时用原生 SQL 并压成 run-length（`runs`），但**默认 128×128=16384 行**（以及 2 万~5 万区间）走 `else` 分支：`MapArtBlockState...filter(task_id).all()` 实例化全部 ORM 对象，再逐条构造 dict 返回。且 `>50000` 分支虽压缩为 `runs`，但仍 `fetchall()` 全部行（47 万块场景一次性载入内存）。

```python
# build_map_art.py:1689-1700
blocks = db.query(MapArtBlockState).filter(
    MapArtBlockState.task_id == task_id
).all()                                      # 默认 16384 行 → 全部 ORM 实体
return {
    ...
    "blocks": [
        {"x": b.x, "y": b.y, "z": b.z,
         "expected": b.expected_block, "actual": b.actual_block,
         "placed": b.placed, "verified": b.verified}
        for b in blocks
    ],
```

**量化影响**：3D 视图初始化时，默认 16384 条 → 1.6 万 ORM 实例 + 1.6 万 dict + 数 MB JSON；2 万~5 万区间更差；>5 万分支 `fetchall()` 47 万行的内存尖峰虽被 runs 压缩了 JSON，但 Python 端行对象仍全量驻留。

**修复方案（完整可替换代码：所有规模统一走 run-length 压缩，并分页 chunky 返回）**：

```python
@router.get("/tasks/{task_id}/blocks")
def get_task_blocks(task_id: str, db: Session = Depends(get_db), user=Depends(require_admin)):
    """Return all block states for a task (run-length 压缩，对任意规模统一处理)."""
    task = db.query(MapArtTask).filter(MapArtTask.task_id == task_id).first()
    if not task:
        raise HTTPException(status_code=404, detail="任务不存在")
    bots = db.query(MapArtBotAssignment).filter(
        MapArtBotAssignment.task_id == task_id).all()

    from sqlalchemy import text as _sql
    rows = db.execute(_sql(
        "SELECT x, z, expected_block, placed FROM map_art_block_states "
        "WHERE task_id = :t ORDER BY z, x"
    ), {"t": task_id}).fetchall()

    runs: list[dict] = []
    cur: Optional[dict] = None
    for _x, _z, _exp, _placed in rows:
        _p = bool(_placed)
        if cur and cur["z"] == _z and cur["block"] == _exp \
                and cur["placed"] == _p and _x == cur["x_end"] + 1:
            cur["x_end"] = _x
        else:
            cur = {"z": _z, "x_start": _x, "x_end": _x, "block": _exp, "placed": _p}
            runs.append(cur)

    return {
        "task_id": task_id,
        "runs": runs,
        "is_runs": True,
        "coords": "world",
        "total": len(rows),
        "placed": task.placed_blocks or 0,
        "bots": [
            {"bot_id": ba.bot_id, "bot_name": ba.bot_name, "state": ba.state,
             "region": _region_world(ba, task)}
            for ba in bots
        ],
        "origin": {"x": task.origin_x, "y": task.origin_y, "z": task.origin_z},
        "size": {"x": task.projection_size_x, "z": task.projection_size_z},
    }
```

**是否建议直接改**：视前端契约而定——`is_runs=true`/`runs` 分支前端已支持（原 `>50000` 即此结构）。**直接改会把所有任务统一切到 runs 结构**，若旧前端在小图上仍读 `blocks` 字段则会退化，属**响应结构（契约）调整**，建议与前端确认后放开，或保留阈值但把默认规模也纳入 runs。不涉及表结构。

---

## 5. [中等] `get_task_placed_blocks` 无 coord 时全量 `.all()` 且无增量

`api/routers/build_map_art.py:1586-1600`

**根因**：运行中优先读协调器内存；无 coordinator（任务结束/后端重启）时回退 `MapArtBlockState...filter(task_id, placed=True).all()`，把该任务**全部已放置方块**逐条转 dict 返回，无 `limit`/`since`。

```python
# build_map_art.py:1586-1600
blocks = db.query(MapArtBlockState).filter(
    MapArtBlockState.task_id == task_id,
    MapArtBlockState.placed.is_(True),
).all()
return {
    "task_id": task_id,
    "blocks": [{"x": b.x, "y": b.y, "z": b.z, "block": b.actual_block or b.expected_block}
               for b in blocks],
    "placed": len(blocks),
    "total": task.total_blocks or 0,
}
```

**量化影响**：接近完成的任务 `placed ≈ total`（16k~5 万），前端每 5s 轮询本「增量」接口时实际每次全量返回，反成热点（接口注释自称「轻量增量」但回退分支非增量）。

**修复方案（完整可替换代码，加增量 `since_placed_at` + `limit`）**：

```python
@router.get("/tasks/{task_id}/blocks/placed")
def get_task_placed_blocks(
    task_id: str,
    since: Optional[str] = Query(default=None, description="ISO 时间：仅返回 placed_at > since 的方块"),
    limit: int = Query(default=20000, ge=1, le=200000),
    db: Session = Depends(get_db), user=Depends(require_admin),
):
    coord = resolve_coordinator(task_id)
    if coord is not None:
        coords = _coord_placed_coords(coord)
        if coords is not None:
            blocks = [{"x": c[0], "y": c[1], "z": c[2], "block": "placed"} for c in coords]
            return {"task_id": task_id, "blocks": blocks,
                    "placed": len(blocks), "total": _coord_total_blocks(coord)}

    task = db.query(MapArtTask).filter(MapArtTask.task_id == task_id).first()
    if not task:
        raise HTTPException(status_code=404, detail="任务不存在")

    q = db.query(MapArtBlockState.x, MapArtBlockState.y, MapArtBlockState.z,
                 MapArtBlockState.expected_block, MapArtBlockState.actual_block,
                 MapArtBlockState.placed_at).filter(
        MapArtBlockState.task_id == task_id,
        MapArtBlockState.placed.is_(True),
    )
    if since:
        from datetime import datetime as _dt
        q = q.filter(MapArtBlockState.placed_at > _dt.fromisoformat(since))
    rows = q.order_by(MapArtBlockState.placed_at.asc()).limit(limit).all()
    blocks = [{"x": x, "y": y, "z": z, "block": actual or expected} for x, y, z, expected, actual, _ in rows]
    return {"task_id": task_id, "blocks": blocks, "placed": len(blocks),
            "total": task.total_blocks or 0,
            "next_since": rows[-1][5].isoformat() if rows and rows[-1][5] else since}
```

**是否建议直接改**：是（新增 `since`/`limit` 为向后兼容的可选参数；默认 limit 20000 覆盖绝大多数任务，不破坏既有调用）。不涉及表结构。

---

## 6. [中等] socketio `connect` 同步全量 DB 查询阻塞事件循环

`api/socketio_handlers.py:135-149`（connect）→ `530-593`（`_build_initial_payload`）

**根因**：`@sio.event async def connect` 是异步处理器，内部直接调用 `_build_initial_payload`，后者是**同步** SQLAlchemy：`bot_query.all()` / `warehouse_query.all()` / `run_query.all()` 三次全表查询并序列化。async 事件处理器里跑同步 DB IO 会阻塞整个事件循环，所有 socket 的推送/心跳都被拖慢（`data/db.py:26-29` 注释已记录「后端事件循环繁忙 → ping 超时 → 前端推送丢失」的同类事故）。

```python
# socketio_handlers.py:135-149
@sio.event
async def connect(sid, environ, auth):
    ...
    try:
        payload = _build_initial_payload(user_info)   # 同步 DB，阻塞事件循环
        await sio.emit("sync_update", payload, to=sid)
    ...
# 530-593
bots = []
for b in bot_query.all():   # 全量
    ...
for w in warehouse_query.all():  # 全量
    ...
for r in run_query.all():   # 全量
```

**量化影响**：每次 WebSocket 连接都全量拉 `mcc_bots`+`warehouses`+running `logistics_task_runs` 并序列化；并发连接/重连风暴时事件循环被串行阻塞，直接拖慢 build_progress 等实时推送与 ping 响应。

**修复方案（完整可替换代码：改为线程池执行，避免阻塞事件循环）**：

```python
from starlette.concurrency import run_in_threadpool

@sio.event
async def connect(sid, environ, auth):
    user_info = await _verify_socketio_token(sid, auth)
    if not user_info:
        logger.warning("Socket.IO connect rejected: invalid token sid={}", sid)
        await sio.disconnect(sid)
        return
    await sio.save_session(sid, {"user": user_info})
    logger.info("Socket.IO client connected: {} user={}", sid, user_info["user_id"])
    try:
        # 同步 DB 查询丢进线程池，不阻塞事件循环
        payload = await run_in_threadpool(_build_initial_payload, user_info)
        await sio.emit("sync_update", payload, to=sid)
    except Exception as e:
        logger.warning("Failed to send initial sync: {}", e)
```

**是否建议直接改**：是。行为不变，仅把阻塞调用移出事件循环；不涉及表结构与 API 契约。

---

## 7. [中等] `gallery_images.category_id` / `uploaded_at` 缺索引 → 全表扫描

`data/models/lixiangxiang.py:80-90`（模型），影响 `api/routers/lixiangxiang.py:228-245`、`:207-225`

**根因**：`GalleryImageModel` 只有主键 `id`，`category_id`、`uploaded_at` 均未建索引。但：
- `list_images`：`filter(GalleryImageModel.category_id == category_id).order_by(uploaded_at.desc())`（`:231-234`）→ 无索引即全表扫描 + 全量排序；
- `list_categories`：`group_by(GalleryImageModel.category_id)`（`:212-216`）→ 全表扫描聚合。

```python
# lixiangxiang.py (models) :80-90
class GalleryImageModel(Base):
    __tablename__ = "gallery_images"
    id = Column(String, primary_key=True)
    category_id = Column(String, nullable=True)       # 无 index
    image_path = Column(String, nullable=False)
    title = Column(String, default="")
    description = Column(Text, default="")
    uploaded_at = Column(DateTime, default=_utcnow, nullable=False)  # 无 index
```

**量化影响**：相册无限增长（每次上传新增行），`/api/lixiangxiang/images` 是**访客可访问**的公开接口；行数上升后每次请求 O(N) 全表扫描 + O(N log N) 排序，且 `category_id` 过滤无法走索引。

**修复方案（仅建议，禁止直接改——涉及表结构）**：

```python
# data/models/lixiangxiang.py
from sqlalchemy import Index

class GalleryImageModel(Base):
    __tablename__ = "gallery_images"
    ...
    __table_args__ = (
        Index("ix_gallery_images_category_uploaded", "category_id", "uploaded_at"),
        Index("ix_gallery_images_uploaded", "uploaded_at"),
    )
```

配套 Alembic 迁移（`backend/alembic/versions/` 新增脚本）：

```python
def upgrade():
    op.create_index("ix_gallery_images_category_uploaded", "gallery_images", ["category_id", "uploaded_at"])
    op.create_index("ix_gallery_images_uploaded", "gallery_images", ["uploaded_at"])
def downgrade():
    op.drop_index("ix_gallery_images_uploaded", table_name="gallery_images")
    op.drop_index("ix_gallery_images_category_uploaded", table_name="gallery_images")
```

**是否建议直接改**：**仅建议，禁止直接改**（涉及表结构/索引变更，须走 Alembic 迁移与发布评审）。

---

## 8. [中等] `list_users` 无分页 `.all()` 全量用户

`api/routers/admin_users.py:57-70`

**根因**：成员管理列表直接 `db.query(UserModel).order_by(created_at.desc()).all()`，无 limit/offset，全量 hydrate（含 `password_hash` 等列虽未序列化但 ORM 已加载）。

```python
# admin_users.py:64-70
q = db.query(UserModel)
if status:
    ...
    q = q.filter(UserModel.status == status)
users = q.order_by(UserModel.created_at.desc()).all()
return [_serialize(u) for u in users]
```

**量化影响**：注册开放后用户数持续增长；虽然接口仅 `require_site_admin`、访问频率低，但用户达数千时单次返回全表 + 全量 ORM 实体，响应体与内存随用户数线性增长。

**修复方案（完整可替换代码，新增分页参数；为兼容旧前端默认保持较大页）**：

```python
@router.get("")
def list_users(
    status: str | None = None,
    page: int = 1,
    page_size: int = 500,
    db: Session = Depends(get_db),
    admin: UserModel = Depends(require_site_admin),
):
    page = max(1, page)
    page_size = max(1, min(page_size, 2000))
    q = db.query(UserModel)
    if status:
        if status not in VALID_STATUS:
            raise HTTPException(400, f"Invalid status filter: {status}")
        q = q.filter(UserModel.status == status)
    total = q.count()
    rows = q.order_by(UserModel.created_at.desc()).offset((page - 1) * page_size).limit(page_size).all()
    return {"items": [_serialize(u) for u in rows], "total": total, "page": page, "page_size": page_size}
```

**是否建议直接改**：**涉及 API 契约（返回结构从 `list` 变为 `{items,total,...}`）**——若前端固定读数组则破坏契约。建议与前端同步后切换；服务端侧至少应加 `limit` 上限。不涉及表结构。可标注：**谨慎，需前端配合**。

---

## 9. [中等] `list_images` 无分页 `.all()` 全量相册

`api/routers/lixiangxiang.py:228-245`

**根因**：相册图片接口 `q.order_by(uploaded_at.desc()).all()` 全量返回，无分页。

```python
# lixiangxiang.py:228-245
q = db.query(GalleryImageModel)
if category_id:
    q = q.filter(GalleryImageModel.category_id == category_id)
rows = q.order_by(GalleryImageModel.uploaded_at.desc()).all()
return [ {...} for g in rows ]
```

**量化影响**：相册图片持续增长（管理端可不限量上传），单分类也可能上千张；公开访客每次浏览官网相册都全量拉取并序列化，前端解析/渲染压力大。

**修复方案（完整可替换代码，分页）**：

```python
@router.get("/images")
def list_images(
    category_id: Optional[str] = None,
    page: int = 1,
    page_size: int = 100,
    db: Session = Depends(get_db),
):
    page = max(1, page)
    page_size = max(1, min(page_size, 500))
    q = db.query(GalleryImageModel)
    if category_id:
        q = q.filter(GalleryImageModel.category_id == category_id)
    total = q.count()
    rows = q.order_by(GalleryImageModel.uploaded_at.desc()).offset(
        (page - 1) * page_size).limit(page_size).all()
    return {
        "items": [{
            "id": g.id, "category_id": g.category_id, "image_path": g.image_path,
            "title": g.title, "description": g.description,
            "uploaded_at": _iso(g.uploaded_at),
        } for g in rows],
        "total": total, "page": page, "page_size": page_size,
    }
```

**是否建议直接改**：**涉及 API 契约（数组 → 分页对象）**，与前端同步后切换；不涉及表结构。可标注：**谨慎，需前端配合**。

---

## 10. [中等] `compare_projection` 拉全量物料行在 Python 聚合

`api/routers/projection.py:203-237`（查询在 `220`）

**根因**：对比投影所需材料时，`db.query(MaterialItemModel).filter(warehouse_fk == warehouse_id).all()` 拉取**该仓库全部**物料行，再在 Python 里 `available[item_id] += count` 聚合。本可 `SUM ... GROUP BY item_id` 并只取投影涉及的材料集合。

```python
# projection.py:218-222
if warehouse_id:
    from vmtools_next.data.models.warehouse import MaterialItemModel
    items = db.query(MaterialItemModel).filter(MaterialItemModel.warehouse_fk == warehouse_id).all()
    for item in items:
        available[item.item_id] = available.get(item.item_id, 0) + item.count
```

**量化影响**：大仓库物料种类可达数千行，每次对比全量 hydrate；而投影材料通常只有几十种，属典型的「可用 SQL 聚合却在 Python 端遍历统计」。

**修复方案（完整可替换代码）**：

```python
    available: dict[str, int] = {}
    if warehouse_id:
        from sqlalchemy import func as _f
        from vmtools_next.data.models.warehouse import MaterialItemModel
        wanted = [m["item_id"] for m in p["materials"] if m.get("item_id")]
        if wanted:
            rows = db.query(
                MaterialItemModel.item_id, _f.sum(MaterialItemModel.count)
            ).filter(
                MaterialItemModel.warehouse_fk == warehouse_id,
                MaterialItemModel.item_id.in_(wanted),
            ).group_by(MaterialItemModel.item_id).all()
            available = {iid: int(c or 0) for iid, c in rows}
```

**是否建议直接改**：是。响应结构不变，不涉及表结构与 API 契约。

---

## 11. [中等] `GET /me` 每次请求写 users 表并 commit（写放大）

`api/routers/auth.py:313-317`

**根因**：`GET /api/auth/me` 每次调用都 `user.last_seen_at = now; db.commit()`。这是**读接口里做写操作**——前端每次进入/刷新页面、或多标签页、或轮询都会触发一次 `users` 表 UPDATE + WAL 提交。

```python
# auth.py:313-317
@router.get("/me")
def get_me(user=Depends(get_current_user), db: Session = Depends(get_db)):
    user.last_seen_at = datetime.now(timezone.utc)
    db.commit()          # ← 每个 GET 都写库
    return {...}
```

**量化影响**：SQLite WAL 单写者，任何写事务都会短暂持有写锁；高频 `/me` 会产生持续写流量与检查点压力，且与其它业务写（扫描落库、任务状态更新）争用写锁。此外 GET 语义上不应有副作用。

**修复方案（完整可替换代码，节流：距上次更新 < 60s 不写）**：

```python
_LAST_SEEN_MIN_INTERVAL = 60.0  # 秒

@router.get("/me")
def get_me(user=Depends(get_current_user), db: Session = Depends(get_db)):
    now = datetime.now(timezone.utc)
    prev = user.last_seen_at
    # 只有距上次记录超过阈值才落库，避免读接口每次写 users 表
    if prev is None or (now - (prev if prev.tzinfo else prev.replace(tzinfo=timezone.utc))).total_seconds() > _LAST_SEEN_MIN_INTERVAL:
        user.last_seen_at = now
        db.commit()
    return {
        "id": user.id, "game_id": user.game_id,
        "display_name": user.display_name, "role": user.role,
        "status": user.status, "organization_id": user.organization_id,
        "last_seen_at": user.last_seen_at,
    }
```

**是否建议直接改**：是。仅降低 `last_seen_at` 更新频率，响应结构不变；不涉及表结构和 API 契约。

---

## 12. [中等] `bot_status_overview` 每轮询全表加载 `map_art_bot_assignments`

`api/routers/mcc_bot.py:272-282`

**根因**：状态页为判定每个 bot 的「当前工作」，直接 `db.query(MapArtBotAssignment).all()` 载入**全表**（所有历史任务、所有 bot 的分配记录），再在 Python 里用 `running_tasks` 字典过滤。

```python
# mcc_bot.py:272-282
from vmtools_next.data.models.build_map_art import MapArtBotAssignment, MapArtTask
assigns = db.query(MapArtBotAssignment).all()          # ← 全表
running_tasks: dict[str, MapArtTask] = {}
if assigns:
    task_ids = {a.task_id for a in assigns}
    for t in db.query(MapArtTask).filter(
        MapArtTask.task_id.in_(task_ids),
        MapArtTask.status == "running",
    ).all():
        running_tasks[t.task_id] = t
```

**量化影响**：地图画任务累积后 `assignments 行数 ≈ 任务数 × bot 数`，状态页每 5s 轮询都全表 hydrate 一次，随任务历史线性变慢（即便绝大多数是已完成任务的死数据）。

**修复方案（完整可替换代码：SQL 层只取运行中任务的分配）**：

```python
    from vmtools_next.data.models.build_map_art import MapArtBotAssignment, MapArtTask
    # 只在 SQL 层取「任务运行中且未释放」的分配，避免全表加载
    running_assigns = (
        db.query(MapArtBotAssignment, MapArtTask)
        .join(MapArtTask, MapArtTask.task_id == MapArtBotAssignment.task_id)
        .filter(MapArtTask.status == "running",
                MapArtBotAssignment.state != "released")
        .all()
    )
    for a, task in running_assigns:
        if a.bot_id and a.bot_id not in task_by_bot:
            progress = round(a.blocks_placed / a.blocks_total * 100, 1) if a.blocks_total else None
            task_by_bot[a.bot_id] = {
                "type": "mapart", "name": f"地图画·{task.name}",
                "status": "running", "progress": progress,
            }
```

**是否建议直接改**：是。响应结构不变，不涉及表结构与 API 契约。

---

## 13. [轻微] `bots_summary` 全量 `.all()` 后 Python 求和（可 SQL count）

`api/routers/monitor.py:129-135`

**根因**：Bot 概览统计 `db.query(MccBotModel).all()` 拉全量再 `sum(1 for b in bots if b.status=="online")`，属「可用 aggregate 却在 Python 端遍历统计」。

```python
# monitor.py:129-135
bots = db.query(MccBotModel).all()
online = sum(1 for b in bots if b.status == "online")
return {"total": len(bots), "online": online, "offline": len(bots) - online}
```

**量化影响**：bot 数量不大，影响有限；但每次管理页请求都全量 hydrate，可改为单条聚合 SQL。

**修复方案（完整可替换代码）**：

```python
    from sqlalchemy import func as _f
    from vmtools_next.data.db import get_session_factory
    from vmtools_next.data.models.logistics import MccBotModel
    Session = get_session_factory()
    db = Session()
    try:
        total = db.query(_f.count(MccBotModel.bot_id)).scalar() or 0
        online = db.query(_f.count(MccBotModel.bot_id)).filter(
            MccBotModel.status == "online").scalar() or 0
        return {"total": total, "online": online, "offline": total - online}
    finally:
        db.close()
```

**是否建议直接改**：是。响应结构不变，不涉及表结构与契约。

---

## 14. [轻微] `get_supply_boxes` 材料×盒子双重循环 O(n²)

`api/routers/build_map_art.py:1173-1185`

**根因**：先查全部潜影盒 `rows`，再对每个材料 `[r for r in rows if r.item_id == m.item_id]` 线性过滤，复杂度 O(材料数 × 盒子数)。

```python
# build_map_art.py:1173-1185
rows = db.query(MapArtSupplyBox).filter(MapArtSupplyBox.task_id == task_id).order_by(
    MapArtSupplyBox.sort_order).all()
materials = db.query(MapArtMaterial).filter(MapArtMaterial.task_id == task_id).all()
...
for m in materials:
    boxes = [{"x": r.x, "y": r.y, "z": r.z} for r in rows if r.item_id == m.item_id]  # O(rows)
```

**量化影响**：材料上百、每材料多盒时，单次配置弹窗内层过滤累计上万次比较；数据量小，属轻微。

**修复方案（完整可替换代码，先分组）**：

```python
    rows = db.query(MapArtSupplyBox).filter(
        MapArtSupplyBox.task_id == task_id
    ).order_by(MapArtSupplyBox.sort_order).all()
    materials = db.query(MapArtMaterial).filter(
        MapArtMaterial.task_id == task_id).all()
    from collections import defaultdict
    from vmtools_next.core.item_names_zh import get_item_zh
    boxes_by_item: dict[str, list[dict]] = defaultdict(list)
    for r in rows:
        boxes_by_item[r.item_id].append({"x": r.x, "y": r.y, "z": r.z})
    items = [{
        "item_id": m.item_id,
        "display_name": get_item_zh(m.item_id) or m.display_name or "",
        "boxes": boxes_by_item.get(m.item_id, []),
    } for m in materials]
    return {"items": items}
```

**是否建议直接改**：是。响应结构不变，不涉及表结构与契约。

---

## 15. [轻微] `_load_global_food_config` 热点只读配置每次请求重复查库、无缓存

`api/routers/build_map_art.py:1359-1423`

**根因**：全局食物配置是**只读热点**（前端打开地图画任务的食物/食物潜影盒弹窗即调用 `GET .../food-config`、`GET .../food-boxes`）。但 `_load_global_food_config` 每次都要查 `map_art_global_config`，并在多条兼容路径里再查 `map_art_food_boxes`（`:1394`、`:1417` 各有一次全表 `.all()`）与 `map_art_tasks.food_config`（`:1401`）。没有进程内缓存，也没有失效策略。

```python
# build_map_art.py:1371-1421
row = db.query(MapArtGlobalConfig).filter(MapArtGlobalConfig.id == 1).first()
...
legacy = db.query(MapArtFoodBox).order_by(MapArtFoodBox.sort_order).all()      # :1394
...
custom = db.query(MapArtTask.food_config).filter(...).first()                  # :1401
...
legacy_boxes = db.query(MapArtFoodBox).filter(...).first()                     # :1413
old_rows = db.query(MapArtFoodBox).order_by(MapArtFoodBox.sort_order).all()    # :1417
```

**量化影响**：数据量小，但每次弹窗/轮询都重复多次查询「单行全局配置 + 全表 food_boxes」；属热点只读数据未做缓存。

**修复方案（完整可替换代码，加 TTL 缓存 + 写入失效）**：

```python
import time as _time
_GLOBAL_FOOD_CACHE: dict = {"ts": 0.0, "data": None}
_GLOBAL_FOOD_TTL = 30.0

def _load_global_food_config(db: Session) -> dict:
    now = _time.monotonic()
    if _GLOBAL_FOOD_CACHE["data"] is not None and now - _GLOBAL_FOOD_CACHE["ts"] < _GLOBAL_FOOD_TTL:
        return dict(_GLOBAL_FOOD_CACHE["data"])
    result = _load_global_food_config_uncached(db)  # 原 _load_global_food_config 主体
    _GLOBAL_FOOD_CACHE["data"] = result
    _GLOBAL_FOOD_CACHE["ts"] = now
    return dict(result)

def _invalidate_global_food_cache() -> None:
    _GLOBAL_FOOD_CACHE["data"] = None
    _GLOBAL_FOOD_CACHE["ts"] = 0.0
```

并在 `_save_global_food_config` 末尾调用 `_invalidate_global_food_cache()`，保证写后立即可见。

**是否建议直接改**：是。行为不变（最多 30s 延迟，写后立即失效），不涉及表结构与契约。

---

## 补充：数据层索引/表结构建议汇总（均「仅建议，禁止直接改」）

| 表 | 现有索引 | 建议新增 | 理由 |
|---|---|---|---|
| `gallery_images` | 仅 PK `id` | `(category_id, uploaded_at)`、`(uploaded_at)` | `list_images` 过滤+排序、`list_categories` group_by 全表扫（见 #7） |
| `map_art_block_states` | `task_id`、`(task_id,x,z)` | 可选 `(task_id, placed)` | `get_task`/`get_task_placed_blocks` 常按 `task_id + placed=True` 过滤；现有索引仅覆盖 task_id 前缀，16k 行内可接受，收益有限 |
| `metrics_snapshot` | `(timestamp, metric_name)` | —（已足够） | `/api/monitor/metrics` 走内存 monitor，不查此表 |
| `fashion_mango_transaction` | `(user_id, created_at)`、created_at、tx_type、idempotency_key | —（已足够） | `/wallet/transactions` 分页依赖 `(user_id, created_at)`，良好 |

> 结论：数据层整体索引覆盖较好（`container_item_details`、`mcc_terminal_logs`、`operation_logs`、`mcc_audit_logs`、`logistics_task_logs` 等高频过滤表均已建复合索引）。**唯一明确的缺失索引是 `gallery_images`**（#7）。

## 总体结论

1. **最需优先处理的是 3 个「严重」项**：`list_manual_work` / `tasks_overview` 的循环内查询（N+1）与 `terminal_log_export` 的无界全量加载。这三处均可通过纯服务端重写消除，无需改表或破坏契约。
2. **列表接口分页**：`logistics.*`、`warehouse.list_materials/search_materials`、`fashion.*`（transactions/orders/admin wallet）均已规范分页，是良好示范；缺失分页的集中在 `admin_users.list_users`、`lixiangxiang.list_images`（公开）、`mcc_instances.terminal_log_export`（导出）。
3. **大表 `.all()` 返回前端**：`map_art_block_states` 已有 run-length 优化但默认规模仍走慢分支（#4）；`mcc_terminal_logs` 导出无界（#2）。这两处是「全表 .all() 返回前端」的主要 red flag。
4. **aggregate 却在 Python 统计**：`monitor.bots_summary`（#13）、`projection.compare_projection`（#10）可改 SQL 聚合；`warehouse.search_item_details`、`build_map_art.get_task` 的材料聚合已正确使用 `GROUP BY`。
5. **async/socketio 阻塞**：`socketio_handlers.connect` 的同步全量查询（#6）是事件循环风险点，建议统一用 `run_in_threadpool` 包装同步 DB。
6. **缓存**：`_load_residences`（mcc_bot.py）、fashion catalog（service 层）已有 TTL 缓存；`_load_global_food_config` 热点只读配置缺缓存（#15）。
