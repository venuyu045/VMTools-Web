# VMTools-Web 后端核心层性能审查报告

- 审查范围：`backend/src/vmtools_next/core/**`、`backend/src/vmtools_next/infra/**`、`backend/src/vmtools_next/adapters/**`
- 技术栈：Python 3.11 + FastAPI + SQLAlchemy 2.x + SQLite(WAL)
- 审查方式：只读静态审查，逐条对照真实 `file:line` 与源码片段，未修改任何源码、未提交 git。
- 排序：按线上影响从高到低。共 15 条，全部可核验。

## 结论速览

| # | 严重度 | 问题 | 位置 |
|---|--------|------|------|
| 1 | 严重 | 地图画启动构建/序列化百万级 dict 列表（死协议，前端已不订阅） | `core/map_art/base_coordinator.py:367` |
| 2 | 严重 | `build_scan_queue` O(容器数×巷道数) 同步 CPU 计算阻塞事件循环 | `core/warehouse_scanner.py:115` |
| 3 | 严重 | 仓库扫描进度**每容器**一次 `sio.emit` + 事件循环内同步 DB 写 | `core/scan_queue_manager.py:494` |
| 4 | 中等 | `_column_progress`/`_sync_unit_totals` 每列/每分配全量扫描 matrix → O(size_x×N) | `core/map_art/column_engine.py:629` |
| 5 | 中等 | `_restore_progress` 断点恢复拉取整区 `placed` 全量行 | `core/map_art/strip_engine.py:261` |
| 6 | 中等 | BlueMap 每 5s 对每个玩家做全量多边形命中 + 每轮新建 `AsyncClient` | `core/bluemap_monitor.py:184` |
| 7 | 中等 | `list_transactions` 无界 `.all()` + Python 排序分页 | `core/fashion_service.py:2358` |
| 8 | 中等 | MCC 玩家事件检测每行输出打 warning 日志 + 重建字典 + 未编译正则 | `core/mcc_process_manager.py:1370` |
| 9 | 中等 | 容器发现 `in_zones` O(容器数×zone数) 同步过滤 | `core/scan_queue_manager.py:321` |
| 10 | 中等 | `_bot_busy` 每个候选重复多次查询（N+1） | `core/task_scheduler.py:255` |
| 11 | 中等 | `_should_stay_online` 每个自动托管 bot 重复查询（N+1）+ 全 running 任务扫描 | `core/scheduled_task_scheduler.py:389` |
| 12 | 中等 | `admin_wallet_users` 同时两次全表 `.all()` 载入内存 | `core/fashion_service.py:3040` |
| 13 | 轻微 | `list_assets` 无分页 `.all()` 全量返回资产 | `core/fashion_service.py:2083` |
| 14 | 轻微 | `_detect_disconnect` 每行重复 `content.lower()` 10 次 | `core/mcc_process_manager.py:1297` |
| 15 | 轻微 | `_set_state` 每状态在事件循环内做同步 DB 查询+commit | `core/mf_logistics_runner.py:102` |

---

### [严重] 1. 地图画启动构建/序列化百万级 dict 列表（历史死协议）
**位置**：`backend/src/vmtools_next/core/map_art/base_coordinator.py:367-391`（调用点：`core/map_art/strip_engine.py:306`、`core/map_art/column_engine.py:408`）

**根因**：`_emit_map_init` 在任务启动时把整个 `_block_matrix` 展开成「每格一个 dict」的列表并通过 Socket.IO 发出。方法注释自己写明「历史协议，前端已不订阅，保留兼容」，即这份数据根本没人消费，但 Python 仍会真实构建并（当房间有客户端时）序列化整包。
```python
    async def _emit_map_init(self, bot_agents: dict, regions: list, size_x: int, size_z: int) -> None:
        """初始地图数据（历史协议，前端已不订阅，保留兼容）。"""
        sio = _sio()
        if sio is None:
            return
        blocks = [
            {"x": x, "y": self.origin[1], "z": z, "expected": bid, "placed": False}
            for (x, z), bid in self._block_matrix.items()
        ]
        ...
        await sio.emit("build_map_init", {..., "blocks": blocks, ...}, room=f"build_{self.task_id}")
```
**量化影响**：`_block_matrix` 是 2D 平面，条目数 = `size_x × size_z`。512×512=26.2 万、1024×1024=104.9 万条 dict（每条 5 键，约 200+ 字节）→ 单次启动分配 **约 50 MB ~ 250 MB** 瞬时内存；若房间内有客户端还要 JSON 序列化整包（同量级）。每次启动都发生，纯浪费；大地图还会造成明显的启动卡顿与内存尖峰。

**修复方案（可直接替换，改为仅发送元数据，不发送逐格列表）**：
```python
    async def _emit_map_init(self, bot_agents: dict, regions: list, size_x: int, size_z: int) -> None:
        """仅发送地图元数据（前端已改为按需拉取，逐格列表协议已废弃）。"""
        sio = _sio()
        if sio is None:
            return
        bots = [{
            "bot_id": bid,
            "name": name,
            "color": f"#{zlib.crc32(bid.encode()) & 0xFFFFFF:06x}",
            "state": "idle",
        } for bid, (name, _mcp) in bot_agents.items()]
        await sio.emit("build_map_init", {
            "task_id": self.task_id,
            "bots": bots,
            "origin": {"x": self.origin[0], "y": self.origin[1], "z": self.origin[2]},
            "size": {"x": size_x, "z": size_z},
            "build_mode": self.build_mode,
        }, room=f"build_{self.task_id}")
```
**是否建议直接改**：是（低风险，删除无人订阅的字段；如担心兼容可加配置开关 `emit_map_init_blocks=False` 默认关闭）。

---

### [严重] 2. `build_scan_queue` O(容器数×巷道数) 同步计算阻塞事件循环
**位置**：`backend/src/vmtools_next/core/warehouse_scanner.py:115-144`（由 `async def start_scan` 在第 166 行同步调用）

**根因**：为每个容器遍历全部巷道线段计算最近投影点，是纯同步 CPU 双重循环，且被 `async start_scan` 在事件循环里直接调用，期间事件循环被完全占住。
```python
    def build_scan_queue(self, container_positions, aisle_lines):
        if not aisle_lines:
            return sorted(container_positions, key=lambda p: (p[1], p[0], p[2]))
        entries = []
        for (cx, cy, cz) in container_positions:                 # N 个容器
            ...
            for i, ((ax, ay, az), (bx, by, bz)) in enumerate(aisle_lines):  # M 条巷道
                px, pz, t = _project_point_onto_segment(cx, cz, ax, az, bx, bz)
                ...
        entries.sort()
        self._scan_queue = [(cx, cy, cz) for (_, _, cy, cx, cz) in entries]
        return self._scan_queue
    async def start_scan(...):
        ...
        if aisle_lines:
            self._scan_queue = self.build_scan_queue(container_positions, aisle_lines)  # 同步阻塞
```
**量化影响**：复杂度 O(N×M)。大仓库 N=5 万~50 万容器、M=数十条巷道 → **百万~千万次浮点运算**，单线程 Python 可达数百毫秒~数秒，期间整个 asyncio 事件循环（所有 bot/WS/DB 回调）全部停摆。

**修复方案（把 CPU 计算挪出事件循环，并向量化内层）**：
```python
    async def start_scan(self, container_positions, aisle_lines=None, start_index: int = 0) -> bool:
        ...
        if aisle_lines:
            # 纯 CPU 计算放到线程池，避免阻塞事件循环
            self._scan_queue = await asyncio.to_thread(
                self.build_scan_queue, container_positions, aisle_lines
            )
        else:
            self._scan_queue = sorted(container_positions, key=lambda p: (p[1], p[0], p[2]))
```
（可选进一步优化：把 `aisle_lines` 的 a/b 端点预读为数组，用 `numpy` 一次性向量化投影，将 O(N×M) 的 Python 循环降为 C 级运算。）
**是否建议直接改**：是（`asyncio.to_thread` 改动最小、零行为变化，必做）。

---

### [严重] 3. 仓库扫描进度「每容器」一次 `sio.emit` + 事件循环内同步 DB 写
**位置**：`backend/src/vmtools_next/core/scan_queue_manager.py:494-523`（回调由 `core/warehouse_scanner.py:222-224` 每成功容器触发一次）

**根因**：`WarehouseScanner._scan_loop` 每扫完一个容器就 `await self._progress_callback(...)`；`on_progress` 无条件 `await sio.emit("scan_progress", ...)`，DB 写虽有节流但 `sio.emit` 没有。DB 段还是「新开 Session + 查询 + 两次 commit」的同步代码，直接在事件循环里执行。
```python
        async def on_progress(scanned, total, pos, items):
            elapsed = max(0.001, time.time() - self._started_at[qid])
            ...
            await sio.emit("scan_progress", {          # ← 每容器一次，无节流
                "warehouse_id": wh_id, "queue_id": qid, "scanned": scanned, ...
            })
            now = time.time()
            if scanned - _last_db_scanned < 10 and now - _last_db_ts < 2.0:
                return
            ...
            db2 = S2()
            try:
                update_scan_progress(db2, wh_id, scanned, total, pos, items)   # 同步 commit
                qq = db2.query(ScanQueueModel)...first()
                if qq: ...; db2.commit()                                        # 又一次同步 commit
            finally:
                db2.close()
```
**量化影响**：一次大仓库扫描 5 万~50 万容器 → **5 万~50 万次 Socket.IO 发包**（每次 await 序列化 + 事件循环调度）；DB 段约每 10 容器/2s 一次，全仓扫描可达数千~上万次「开 session + 2 次 commit」，均在事件循环内同步执行，和 §六.106 记录的「同步 DB 阻塞事件循环 → 全站 504」同类风险。

**修复方案（对 emit 也按时间/数量节流，DB 段移入线程）**：
```python
        _last_emit_ts = 0.0
        _last_db_scanned = -1
        _last_db_ts = 0.0

        async def on_progress(scanned, total, pos, items):
            nonlocal _last_emit_ts, _last_db_scanned, _last_db_ts
            now = time.time()
            # 发包节流：约每 0.5s 或每 25 容器才 emit 一次（首个/末个强制）
            if (scanned - _last_db_scanned < 25 and now - _last_emit_ts < 0.5
                    and scanned != total):
                return
            _last_emit_ts = now
            elapsed = max(0.001, now - self._started_at[qid])
            speed = round(scanned / elapsed, 2)
            eta = round((total - scanned) / speed, 1) if speed > 0 else None
            await sio.emit("scan_progress", {
                "warehouse_id": wh_id, "queue_id": qid, "scanned": scanned,
                "total": total, "items_scanned": items,
                "current_pos": {"x": pos[0], "y": pos[1], "z": pos[2]},
                "progress": round(scanned / total * 100, 1) if total else 0,
                "speed": speed, "eta_seconds": eta,
            })
            if scanned - _last_db_scanned < 10 and now - _last_db_ts < 2.0:
                return
            _last_db_scanned = scanned
            _last_db_ts = now

            def _persist():
                S2 = get_session_factory(); db2 = S2()
                try:
                    from vmtools_next.data.models.warehouse import ScanQueueModel
                    from vmtools_next.core.warehouse_scan_service import update_scan_progress
                    update_scan_progress(db2, wh_id, scanned, total, pos, items)
                    qq = db2.query(ScanQueueModel).filter(
                        ScanQueueModel.queue_id == qid).first()
                    if qq:
                        qq.scanned_containers = scanned; qq.items_scanned = items
                        qq.total_containers = total
                        qq.progress = round(scanned / total * 100, 1) if total else 0
                        db2.commit()
                finally:
                    db2.close()
            await asyncio.to_thread(_persist)   # 同步 DB 挪出事件循环
```
**是否建议直接改**：是。

---

### [中等] 4. `_column_progress` / `_sync_unit_totals` 每列/每分配全量扫描 matrix → O(size_x×N)
**位置**：`backend/src/vmtools_next/core/map_art/column_engine.py:629-636`（`_column_progress`），调用点 `:649`；`_sync_unit_totals` 在 `:103-108`，调用点 `:75`、`:120`

**根因**：每统计「某一列需要多少块」都遍历整个 `_block_matrix`（全图 2D），并重复在 `_retire_finished_columns` 里对每排每个 bot 调用；`_sync_unit_totals` 同样每次全量遍历。
```python
    def _column_progress(self, col: int, loop) -> tuple[int, int]:
        """(已完成格数, 需要格数)——按本列非空气格统计。"""
        need = sum(1 for (x, z), bid in self._block_matrix.items()
                   if x == col and bid and bid != AIR)          # 每次 O(全 matrix)
        if loop is None:
            return 0, need
        done = sum(1 for (x, _z) in getattr(loop, "_unit_done", ()) if x == col)
        return done, need
    def _sync_unit_totals(self) -> None:
        self.progress.blocks_total = sum(
            1 for (_x, _z), bid in self.block_matrix.items()
            if _x == self.column_x and bid and bid != AIR and self.squad_start_z <= _z <= self.squad_end_z)
```
**量化影响**：`_column_progress` 对每一列调用一次，共 `size_x` 列 → 总运算 O(size_x × size_x × size_z)。512×512 图：`512 × 262144 ≈ 1.34 亿`次遍历；1024×1024 图则约 10 亿次。`_sync_unit_totals` 每次分配再叠加一次 O(N)。全部在事件循环里同步执行。

**修复方案（按列一次性预计算缓存，后续 O(1)）**：
```python
    # 在 __init__ 里加: self._col_need_cache: dict[int, int] | None = None
    def _col_need_map(self) -> dict[int, int]:
        if getattr(self, "_col_need_cache", None) is None:
            c: dict[int, int] = {}
            for (x, _z), bid in self._block_matrix.items():
                if bid and bid != AIR:
                    c[x] = c.get(x, 0) + 1
            self._col_need_cache = c
        return self._col_need_cache

    def _column_progress(self, col: int, loop) -> tuple[int, int]:
        need = self._col_need_map().get(col, 0)          # O(1)
        if loop is None:
            return 0, need
        done = sum(1 for (x, _z) in getattr(loop, "_unit_done", ()) if x == col)
        return done, need
```
`_sync_unit_totals` 改为对「本列在 `[squad_start_z, squad_end_z]` 范围」做一次增量统计即可（或直接从 `work_cells()`/预计算按列分桶的 `dict[col] -> list[z]` 取长度）。
**是否建议直接改**：是。

---

### [中等] 5. `_restore_progress` 断点恢复拉取整区 `placed` 全量行
**位置**：`backend/src/vmtools_next/core/map_art/strip_engine.py:261-284`

**根因**：启动恢复只需「最大世界 Z + 该行 X 集合」，却把整个区域所有 `placed=True` 的格子全部拉进内存再 Python 求 max。
```python
    async def _restore_progress(self) -> tuple[int, Optional[int]]:
        try:
            rows = self.store.query_cells(self._world_bounds(), placed_only=True)  # 全量
            if rows:
                max_wz = max(r[2] for r in rows)
                row_z = max(self.region.z_start, min(max_wz - self.origin_z, self.region.z_end))
                xs = [r[0] - self.origin_x for r in rows if r[2] == max_wz]
                ...
```
**量化影响**：`query_cells` 返回 `(x,y,z,expected,verified)` 五元组列表。大地图已建 47 万块量级时，单次启动物化约 47 万个五元组（约数十 MB），且每个 bot/每次重启都执行；随建造进度增长而恶化。

**修复方案（在 `MapArtStore` 增加定向聚合查询，只取最大 z 与该行 x）**：
```python
    # core/map_art/store.py 新增
    def query_resume_anchor(self, world_bounds):
        x0, x1, z0, z1 = world_bounds
        try:
            from sqlalchemy import func
            m = _models(); tbl = m.MapArtBlockState
            db = _session()
            try:
                max_wz = db.query(func.max(tbl.z)).filter(
                    tbl.task_id == self.task_id, tbl.placed.is_(True),
                    tbl.x >= x0, tbl.x <= x1, tbl.z >= z0, tbl.z <= z1,
                ).scalar()
                if max_wz is None:
                    return None
                xs = [int(r[0]) for r in db.query(tbl.x).filter(
                    tbl.task_id == self.task_id, tbl.placed.is_(True), tbl.z == int(max_wz)
                ).all()]
                return int(max_wz), xs
            finally:
                db.close()
        except Exception as e:
            logger.warning("[%s] query_resume_anchor failed: %s", self.task_id, e)
            return None
```
```python
    # strip_engine._restore_progress 改为
    anchor = self.store.query_resume_anchor(self._world_bounds())
    if anchor:
        max_wz, xs_raw = anchor
        row_z = max(self.region.z_start, min(max_wz - self.origin_z, self.region.z_end))
        xs = [x - self.origin_x for x in xs_raw]
        ...
```
**是否建议直接改**：是。

---

### [中等] 6. BlueMap：每 5s 对每个玩家做全量多边形命中 + 每轮新建 `AsyncClient`
**位置**：`backend/src/vmtools_next/core/bluemap_monitor.py:182-190`（每玩家调用）、`:690-709`（`_find_residence`/`_find_region` 全量遍历）、`:157`/`:400`/`:440`（每轮新建 client）

**根因**：`_poll_players_once` 对每个在线玩家分别调用 `_find_residence` / `_find_region`，二者都对**全部** residences/regions 做射线法多边形判定（不按 world 预分组、无包围盒预筛）；同时每个轮询周期都 `async with httpx.AsyncClient(...)` 新建客户端，跨轮次无法复用连接。
```python
                        if pos:
                            player["residence"] = self._find_residence(
                                pos.get("x", 0), pos.get("y", 0), pos.get("z", 0), world)
                            player["region"] = self._find_region(pos.get("x", 0), pos.get("z", 0), world)
    ...
    def _find_residence(self, x, y, z, world=None):
        for r in self._residences:                    # 全量遍历
            ...
            if _point_in_polygon_2d(x, z, r["shape"]):   # 每多边形按顶点数遍历
                return {...}
    ...
    async def _poll_players_once(self):
        async with httpx.AsyncClient(timeout=httpx.Timeout(10.0)) as client:   # 每 5s 新建
```
**量化影响**：复杂度 O(玩家数 × 区域数 × 多边形顶点数)，每 5s 一次，全部同步跑在事件循环里。当居住点/区域达到数百、顶点数十时，单轮可达数十万~数百万次浮点比较；且每 5s / 30s 各新建一次 TCP+TLS 连接，无连接复用。

**修复方案（按 world 预分组 + 包围盒预筛 + 复用 client）**：
```python
    # markers 刷新后建索引（放在 _poll_markers_once 末尾）
    def _rebuild_spatial_index(self) -> None:
        self._res_by_world: dict[str, list[dict]] = {}
        for r in self._residences:
            r["_bbox"] = (min(p["x"] for p in r["shape"]), max(p["x"] for p in r["shape"]),
                          min(p["z"] for p in r["shape"]), max(p["z"] for p in r["shape"])) \
                if len(r.get("shape") or []) >= 3 else None
            self._res_by_world.setdefault(r.get("world") or "world", []).append(r)
        self._reg_by_world: dict[str, list[dict]] = {}
        for r in self._regions:
            r["_bbox"] = (min(p["x"] for p in r["shape"]), max(p["x"] for p in r["shape"]),
                          min(p["z"] for p in r["shape"]), max(p["z"] for p in r["shape"])) \
                if len(r.get("shape") or []) >= 3 else None
            self._reg_by_world.setdefault(r.get("world") or "world", []).append(r)

    def _find_residence(self, x, y, z, world=None):
        for r in self._res_by_world.get(world or "world", ()):   # 只查该维度
            bb = r.get("_bbox")
            if bb and not (bb[0] <= x <= bb[1] and bb[2] <= z <= bb[3]):
                continue                                          # 包围盒预筛
            if y < r["min_y"] or y > r["max_y"]:
                continue
            if _point_in_polygon_2d(x, z, r["shape"]):
                return {"name": r["label"], "owner": r["owner"], "area": r["area"]}
        return None

    # 复用单一 AsyncClient：__init__ 不建；start() 里 self._http = httpx.AsyncClient(timeout=...)
    # stop() 里 await self._http.aclose()；轮询改用 self._http.get(...)
```
**是否建议直接改**：是（先做 client 复用 + world 预分组，收益最大、改动局部）。

---

### [中等] 7. `list_transactions` 无界 `.all()` + Python 排序分页
**位置**：`backend/src/vmtools_next/core/fashion_service.py:2358-2386`

**根因**：按用户查全部流水行拉进内存，再 Python 端 `sort` 后切片分页，DB 层完全没分页/聚合。
```python
    rows = (
        db.query(FashionMangoTransactionModel)
        .filter_by(user_id=str(user_id))
        .all()          # 无 limit，随用户流水线性增长
        or []
    )
    rows.sort(key=lambda r: (_dt_sort_key(r.created_at), str(r.id)), reverse=True)
    total = len(rows)
    return {"items": [_transaction_item_dict(r) for r in rows[off:off + lim]], "total": total, ...}
```
**量化影响**：单用户流水若 10 万条 → 每次「收支明细」页请求都物化 10 万个 ORM 对象并 O(n log n) 排序，只为返回一页（通常 20 条）。每次请求 SQL + 内存 O(n)，且无上限增长。

**修复方案（DB 侧排序分页 + 单独 count）**：
```python
def list_transactions(db, user_id, *, limit=None, offset=None) -> dict:
    from sqlalchemy import func
    lim, off = _normalize_pagination(limit, offset)
    uid = str(user_id)
    base = db.query(FashionMangoTransactionModel).filter_by(user_id=uid)
    total = base.with_entities(func.count(FashionMangoTransactionModel.id)).scalar() or 0
    rows = (
        base.order_by(
            FashionMangoTransactionModel.created_at.desc(),
            FashionMangoTransactionModel.id.desc(),
        ).offset(off).limit(lim).all()
    )
    return {"items": [_transaction_item_dict(r) for r in rows],
            "total": int(total), "limit": lim, "offset": off}
```
**是否建议直接改**：是。

---

### [中等] 8. MCC 玩家事件检测：每行输出打 warning 日志 + 重建字典 + 未编译正则
**位置**：`backend/src/vmtools_next/core/mcc_process_manager.py:1344-1400`（`_detect_player_events`，由 `_detection_loop` 在 **BlueMap 关闭时**（`:1003-1004 if not get_config().bluemap.enabled`）对 sentinel 实例的**每条 stdout** 调用）

**根因**：对 sentinel 的每一行终端输出，都会重建 `tracked` 字典、执行 `logger.warning("Tracked players: {}")`，并用 6 个未预编译的正则逐个 `re.search`。日志与字典构建与「本行是否含进出事件」无关，是每行固定开销。
```python
        tracked: dict[str, str] = {}
        for owner in cfg.owners:
            for pname in owner.track_players:
                tracked[pname] = owner.qq_openid
        logger.warning("Tracked players: {}", tracked)        # ← 每行都打
        for pattern, event_type in self._PLAYER_EVENT_PATTERNS:  # 每次 6 次 re.search
            m = re.search(pattern, content)
```
**量化影响**：哨兵实例常有大量控制台输出（刷屏服务器可达成百上千行/分钟）。每行一次日志落盘（同步 enqueue）+ 字典重建 + 6 次正则，CPU 与日志 I/O 显著，且 `logger.warning` 会把正常日志量放大数倍（此前 httpx 逐帧日志导致 3.3GB 事故即同类）。

**修复方案（缓存 tracked + 预编译正则 + 去掉逐行 warning）**：
```python
# 类属性：编译一次
_PLAYER_EVENT_PATTERNS_C = [(re.compile(p), ev) for p, ev in _PLAYER_EVENT_PATTERNS]

    async def _detect_player_events(self, instance_id: str, content: str) -> None:
        cfg = get_config().player_tracking
        if not cfg.enabled or not cfg.sentinel_instance:
            return
        if instance_id != self._get_sentinel_id(cfg):
            return
        # 快速排除：绝大多数行不含关键词，先做一次廉价字符串预筛
        low = content
        if not any(k in low for k in ("游戏", "服务器", "the game", "server")):
            # 仍保留正则兜底：命中 join/leave 关键词才继续
            pass
        tracked = self._tracked_cache()                 # 缓存，owners 变化时失效
        for pat, event_type in self._PLAYER_EVENT_PATTERNS_C:
            m = pat.search(content)
            ...
```
（`_tracked_cache`/`_get_sentinel_id` 各自缓存，`logger.warning("Tracked players…")` 删除或降为 `debug` 并仅再配置变更时打一次。）
**是否建议直接改**：是（去掉逐行 warning 属零风险优化）。

---

### [中等] 9. 容器发现 `in_zones` O(容器数×zone数) 同步过滤
**位置**：`backend/src/vmtools_next/core/scan_queue_manager.py:321-330`（`in_zones` 定义），应用于 `:352`、`:364` 的列表推导

**根因**：`scan_nearby_blocks` 最多返回 50 万个方块，每个方块都要线性遍历所有 `StorageZoneModel` 做 6 次比较，全部同步执行于 `async _discover_containers`。
```python
        def in_zones(x: int, y: int, z: int) -> bool:
            if not zones:
                return True
            for zz in zones:                              # 每方块遍历所有 zone
                if (zz.range_min_x <= x <= zz.range_max_x and
                        zz.range_min_y <= y <= zz.range_max_y and
                        zz.range_min_z <= z <= zz.range_max_z):
                    return True
            return False
        ...
        kept = [(b["x"], b["y"], b["z"]) for b in blocks if in_zones(b["x"], b["y"], b["z"])]
```
**量化影响**：O(方块数 × zone 数)。50 万方块 × 数十 zone → **千万级比较**，单线程 Python 数百毫秒~秒级，阻塞事件循环；且每次扫描都会执行。

**修复方案（预取 zone 边界为元组、先按联合包围盒粗筛，再逐 zone 精判；并移出事件循环）**：
```python
        zbounds = [(zz.range_min_x, zz.range_max_x, zz.range_min_y, zz.range_max_y,
                    zz.range_min_z, zz.range_max_z) for zz in zones]
        if zbounds:
            ux0 = min(b[0] for b in zbounds); ux1 = max(b[1] for b in zbounds)
            uy0 = min(b[2] for b in zbounds); uy1 = max(b[3] for b in zbounds)
            uz0 = min(b[4] for b in zbounds); uz1 = max(b[5] for b in zbounds)
        def _keep(blocks):
            if not zbounds:
                return [(b["x"], b["y"], b["z"]) for b in blocks]
            out = []
            for b in blocks:
                x, y, z = b["x"], b["y"], b["z"]
                if not (ux0 <= x <= ux1 and uy0 <= y <= uy1 and uz0 <= z <= uz1):
                    continue                                   # 联合包围盒快速剔除
                for bx0, bx1, by0, by1, bz0, bz1 in zbounds:
                    if bx0 <= x <= bx1 and by0 <= y <= by1 and bz0 <= z <= bz1:
                        out.append((x, y, z)); break
            return out
        kept = await asyncio.to_thread(_keep, blocks)          # CPU 过滤移出事件循环
```
**是否建议直接改**：是。

---

### [中等] 10. `_bot_busy` 每个候选重复多次查询（N+1）
**位置**：`backend/src/vmtools_next/core/task_scheduler.py:255-296`（由 `_pick_logistics_candidates_sync` 的候选循环 `:245-252` 每个候选调用一次）

**根因**：每判断一个候选 bot 是否忙，都执行：`get_manual_work`（1 查）+ `MapArtTask(status=running).all()`（1 查，全量 running）+ `MapArtBotAssignment IN (tids)`（1 查）+ `LogisticsTaskRunModel`（1 查）= 4 次 SQL；候选数最多 `slot*3`，即 N 个候选跑 4N 次查询。
```python
            for r in pending:
                if len(candidates) >= slot:
                    break
                if self._bot_busy(r.bot_id, db):     # 每候选 4 次查询
                    continue
                ...
    def _bot_busy(self, bot_id, db) -> bool:
        if get_manual_work(db, bot_id) is not None: ...
        running_tasks = db.query(MapArtTask.task_id).filter(MapArtTask.status == "running").all()
        ...
        hit = db.query(MapArtBotAssignment).filter(...).first()
        ...
        hit2 = db.query(LogisticsTaskRunModel).filter(...).first()
```
**量化影响**：轮询每 2s 一次；候选越多、running 地图画任务越多，重复查询越多。`MapArtTask.running().all()` 更在每个候选都被全量重查一次，属典型 N+1。

**修复方案（每轮一次性批量预取「忙 bot 集合」，候选循环内 O(1) 判断）**：
```python
    def _pick_logistics_candidates_sync(self) -> list[str]:
        ...
        pending = db.query(LogisticsTaskRunModel).filter(
            LogisticsTaskRunModel.status == "pending",
        ).order_by(LogisticsTaskRunModel.started_at.asc()).limit(slot * 3).all()

        # 一次性构建忙 bot 集合
        from vmtools_next.data.models.build_map_art import MapArtTask, MapArtBotAssignment
        from vmtools_next.core.bot_work import get_manual_work
        busy: set[str] = set()
        running_tids = [t[0] for t in db.query(MapArtTask.task_id).filter(
            MapArtTask.status == "running").all()]
        if running_tids:
            busy |= {r[0] for r in db.query(MapArtBotAssignment.bot_id).filter(
                MapArtBotAssignment.task_id.in_(running_tids),
                MapArtBotAssignment.state != "released").all()}
        busy |= {r[0] for r in db.query(LogisticsTaskRunModel.bot_id).filter(
            LogisticsTaskRunModel.status.in_(["running", "paused"])).all()}
        for r in pending:
            if len(candidates) >= slot:
                break
            if r.bot_id in busy or get_manual_work(db, r.bot_id) is not None:
                continue
            r.status = "running"; db.commit(); candidates.append(r.run_id)
```
**是否建议直接改**：是。

---

### [中等] 11. `_should_stay_online` 每个自动托管 bot 重复查询（N+1）+ 全 running 任务扫描
**位置**：`backend/src/vmtools_next/core/scheduled_task_scheduler.py:389-420`（在 `_maybe_shutdown_idle` `:354-380` 每个 `_auto_managed` bot 调用一次）

**根因**：`_maybe_shutdown_idle` 对每个自动托管 bot 调一次 `_should_stay_online`，其中每次都查 manual work、ScanQueue、LogisticsRun，并 `MapArtTask.running/pending().all()` 全量再查一次。
```python
            for bid in list(self._auto_managed):
                stay = self._should_stay_online(db, bid)   # 每 bot 多次查询
    ...
    def _should_stay_online(db, bot_id):
        if get_manual_work(db, bot_id) is not None: return True
        if db.query(ScanQueueModel).filter(ScanQueueModel.bot_id == bot_id, ...).first(): return True
        if db.query(LogisticsTaskRunModel).filter(LogisticsTaskRunModel.bot_id == bot_id, ...).first(): return True
        rows = db.query(MapArtTask.task_id).filter(MapArtTask.status.in_(["running", "pending"])).all()
        ...
```
**量化影响**：托管 bot 数 × 4~5 次查询，且 `MapArtTask` 的 running/pending 全量在每次迭代重复查询；tick 每分钟一次。bot 多时形成 N+1。

**修复方案（`_maybe_shutdown_idle` 每轮一次性预取聚合集合）**：
```python
    async def _maybe_shutdown_idle(self) -> None:
        if not self._auto_managed:
            return
        ...
        from vmtools_next.data.models.warehouse import ScanQueueModel
        from vmtools_next.data.models.logistics import LogisticsTaskRunModel
        from vmtools_next.data.models.build_map_art import MapArtTask, MapArtBotAssignment
        from vmtools_next.core.bot_work import get_manual_work
        # 一次聚合
        active_bots: set[str] = set()
        for r in db.query(ScanQueueModel.bot_id).filter(
                ScanQueueModel.status.in_(["running", "paused"])).all():
            active_bots.add(r[0])
        for r in db.query(LogisticsTaskRunModel.bot_id).filter(
                LogisticsTaskRunModel.status.in_(["pending", "running", "paused"])).all():
            active_bots.add(r[0])
        run_tids = [t[0] for t in db.query(MapArtTask.task_id).filter(
            MapArtTask.status.in_(["running", "pending"])).all()]
        if run_tids:
            for r in db.query(MapArtBotAssignment.bot_id).filter(
                    MapArtBotAssignment.task_id.in_(run_tids)).all():
                active_bots.add(r[0])
        for bid in list(self._auto_managed):
            if bid in active_bots or get_manual_work(db, bid) is not None:
                continue
            ...  # 原下线逻辑
```
**是否建议直接改**：是。

---

### [中等] 12. `admin_wallet_users` 同时两次全表 `.all()` 载入内存
**位置**：`backend/src/vmtools_next/core/fashion_service.py:3028-3050`

**根因**：管理端钱包列表把**全部用户**与**全部钱包**一次性 `.all()` 拉进内存，再 Python 过滤 + 排序 + 分页。
```python
    users = db.query(UserModel).all() or []
    wallets = {
        str(getattr(r, "user_id", "") or ""): r
        for r in (db.query(FashionWalletModel).all() or [])
    }
    matched: list[Any] = []
    for user in users:
        ...
```
**量化影响**：用户数 U、钱包数 W，每次请求物化 U+W 个 ORM 对象；注册量增长与钱包表膨胀后无止境。虽然作者注明「远小于资产表」，但仍是可避免的无界查询。

**修复方案（SQL 侧过滤 + 分页，钱包按需 IN 查询）**：
```python
def admin_wallet_users(db, *, keyword="", limit=None, offset=None) -> dict:
    from sqlalchemy import func, or_
    from vmtools_next.data.models.auth import UserModel
    lim, off = _normalize_pagination(limit, offset)
    q = db.query(UserModel)
    needle = str(keyword or "").strip()
    if needle:
        like = f"%{needle}%"
        q = q.filter(or_(UserModel.game_id.ilike(like), UserModel.display_name.ilike(like)))
    total = q.with_entities(func.count(UserModel.id)).scalar() or 0
    users = q.order_by(func.lower(UserModel.game_id)).offset(off).limit(lim).all()
    uids = [u.id for u in users]
    wallets = {}
    if uids:
        wallets = {w.user_id: w for w in db.query(FashionWalletModel).filter(
            FashionWalletModel.user_id.in_(uids)).all()}
    items = [{...} for u in users]   # 原组装逻辑不变
    return {"items": items, "total": int(total), "limit": lim, "offset": off}
```
**是否建议直接改**：是（若坚持跨方言一致，可用 `func.lower(...).like(...)` 兼容）。

---

### [轻微] 13. `list_assets` 无分页 `.all()` 全量返回资产
**位置**：`backend/src/vmtools_next/core/fashion_service.py:2083-2092`

**根因**：管理端资产列表把 `fashion_asset` 全部行（生产 5000+）物化后排序返回，无分页。
```python
def list_assets(db, pack_id=None) -> list[dict]:
    query = db.query(FashionAssetModel)
    if pack_id:
        query = query.filter_by(pack_id=str(pack_id))
    rows = query.all() or []          # 无 limit
    rows = sorted(rows, key=lambda r: _dt_sort_key(r.created_at), reverse=True)
    return [_asset_row_to_dict(row) for row in rows]
```
**量化影响**：每次请求物化全部资产行 + O(n log n) 排序；随资产增长内存/CPU 线性上升。

**修复方案（DB 排序 + 分页）**：
```python
def list_assets(db, pack_id=None, *, limit=None, offset=None) -> list[dict]:
    lim, off = _normalize_pagination(limit, offset)
    query = db.query(FashionAssetModel)
    if pack_id:
        query = query.filter_by(pack_id=str(pack_id))
    rows = query.order_by(FashionAssetModel.created_at.desc()).offset(off).limit(lim).all()
    return [_asset_row_to_dict(row) for row in rows]
```
**是否建议直接改**：建议改（改 API 契约加 limit/offset 需前端配合，先评估调用方）。

---

### [轻微] 14. `_detect_disconnect` 每行重复 `content.lower()` 10 次
**位置**：`backend/src/vmtools_next/core/mcc_process_manager.py:1296-1298`

**根因**：对每条终端输出，遍历 10 个断线关键词时每次都重新 `content.lower()`，同一字符串被小写化 10 次。
```python
        for pattern, category in self._DISCONNECT_PATTERNS:
            if pattern.lower() in content.lower():        # content.lower() 每轮重算
```
**量化影响**：每行 10 次字符串拷贝（行长可达数百字符），忙碌实例上是可观的纯重复 CPU/GC 压力。

**修复方案（循环外算一次 + 预小写 pattern）**：
```python
        content_lower = content.lower()
        for pattern, category in self._DISCONNECT_PATTERNS:
            if pattern.lower() in content_lower:
```
（更优：把 `_DISCONNECT_PATTERNS` 预存为 `(lower_pattern, category)`，避免 `pattern.lower()`。）
**是否建议直接改**：是（零风险）。

---

### [轻微] 15. `_set_state` 每状态在事件循环内做同步 DB 查询+commit
**位置**：`backend/src/vmtools_next/core/mf_logistics_runner.py:102-138`（`_run_single_trip` 每趟 8 次调用 `:197-297`）

**根因**：`_set_state` 是 async 函数，但内部直接 `db.query(...).first()` + `db.commit()` 同步执行在事件循环线程；每趟物流 8 个状态各一次 commit。
```python
    async def _set_state(self, state, progress, message="") -> None:
        ...
        db = Session()
        try:
            r = db.query(LogisticsTaskRunModel).filter(
                LogisticsTaskRunModel.run_id == self.run_id).first()   # 同步
            ...
            db.commit()                                                # 同步
        finally:
            db.close()
        await sio.emit("task_progress", {...})
```
**量化影响**：循环物流模式下每趟 8 次同步 commit；并发多 bot/长任务时，事件循环在 commit 期间停顿（与 §六.106 记录的同步 DB 阻塞同类，虽频次较低）。属「async 内同步阻塞」隐患。

**修复方案（DB 段移入线程）**：
```python
    async def _set_state(self, state: str, progress: float, message: str = "") -> None:
        self._current_state = state

        def _persist() -> None:
            from vmtools_next.data.db import get_session_factory
            from vmtools_next.data.models.logistics import LogisticsTaskRunModel
            db = get_session_factory()()
            try:
                r = db.query(LogisticsTaskRunModel).filter(
                    LogisticsTaskRunModel.run_id == self.run_id).first()
                if r:
                    r.current_state = state
                    r.progress = round(progress, 4)
                    if r.status not in ("paused", "cancelled", "failed", "completed"):
                        r.status = "running"
                    r.error_message = self._error_message or None
                    db.commit()
            finally:
                db.close()

        try:
            await asyncio.to_thread(_persist)
            from vmtools_next.data.db import sio
            await sio.emit("task_progress", {
                "run_id": self.run_id, "bot_id": self.bot_id, "status": "running",
                "current_state": state, "progress": round(progress, 4),
                "loop_count": self._loop_count, "message": message,
            })
        except Exception as e:
            logger.warning("[{}] state persist failed: {}", self.run_id[:8], e)
```
**是否建议直接改**：建议改（与调度层统一到 `asyncio.to_thread` 口径）。

---

## 补充说明（未单列但值得关注）

- **同步 DB 散布在 async 热路径**：除第 3/15 条外，`mcc_process_manager._watch_exit_loop`、`_sync_bot_offline`、`_emit_status`，`scan_queue_manager._start_scan`/`_watch_completion` 等也存在「async 函数内直接同步 DB」。目前单次 commit 通常较快（WAL + `synchronous=NORMAL`），风险取决于并发度与连接池争用；建议按 §六.106 的口径统一收敛到 `asyncio.to_thread`，优先处理高频路径。
- **`warehouse_scanner.results` 返回 `dict(...)` 全量浅拷贝**（`core/warehouse_scanner.py:85-86`）：`_watch_completion` 里连续调用 `len(scanner.results)` 与 `persist_scan_results(..., scanner.results, ...)` 会各拷一次整表，容器多时浪费；建议提供 `results_view` 或直接传 `_scan_results` 只读引用。
- **`store._sync_task_counter` 每次 `flush_placed` 都执行一次 `COUNT(*)`**（`core/map_art/store.py:211-225`，`flush_placed` 在 `:167`）：虽有 task_id 索引，但高频 flush 下仍是重复计数；可改为增量累加或降低频率。
- **`fashion_service._pack_snapshot`** 只取 `.zip` 行且带 TTL 缓存，已是良好优化；`list_assets`（第 13 条）是少数遗漏的分页点。
- 说明：本报告仅覆盖「后端核心层」，前端/API 路由层与数据模型索引不在本次范围；`item_names_zh.py`（1.7k 行纯静态映射表）为数据文件，无性能问题。

---
报告生成：只读审查，未修改源码。所有 `file:line` 均已对照仓库当前版本核验。
