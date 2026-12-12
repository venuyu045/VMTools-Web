# 调度中心 · 模块5 E2E / 压测 使用说明

> 契约：`docs/dev/调度中心-架构与接口契约-2026-12-11.md` 第六节
> 截图/报告输出目录：`docs/dev/截图-调度中心-2026-12-11/`

## 0. 前置
- 后端已在 `http://127.0.0.1:18080` 运行（dev 库 `vmtools-next/vmtools-next/vmtools-next.db`，由项目根 `backend/.venv/bin/python -m vmtools_next.main` 启动）。
- 前端已 `npm run build` 到 `backend/static`（由后端在 `/` 直接服务 SPA）。
- 测试账号：`VenusYu` / `<E2E_PASSWORD>`（可用环境变量 `E2E_PASSWORD` 覆盖；db 中已设为该值）。
- Playwright：`NODE_PATH=/tmp/pw/node_modules`（或 `frontend/e2e` 下 `npm i -D playwright`）；chromium 在 `~/.cache/ms-playwright`。

## 1. 全流程 E2E（真实 UI 点击）
```bash
cd /workspace/VMTools-Web/vmtools-next
NODE_PATH=/tmp/pw/node_modules node frontend/e2e/dispatch_e2e.js
```
产出：`docs/dev/截图-调度中心-2026-12-11/` 下 15 张截图 + `e2e_report.json`。
覆盖：登录/侧栏→明暗主题→移动端 390×844→Bot 状态刷新→补货指令映射(校验正确&非法→保存)→派发队列→地图画 Canvas 2D 增量(像素变化+version递增)→断线 SUSPECTED→MAINTENANCE(PAUSED_BY_MAINTENANCE)→探活恢复自动续建→PAUSED_BY_USER 不动。

## 2. Python 数据/状态模拟脚本（`scripts/e2e/`）
> 均需从项目根运行，并带环境：`VMT_SERVER__SECRET_KEY=$(openssl rand -hex 32) VMT_ENV=dev PYTHONPATH=backend/src backend/.venv/bin/python ...`

| 脚本 | 用途 | 示例 |
|---|---|---|
| `fake_mc_status_server.py` | 假 MC 服务器（仅 status ping），用于维护状态机 ping 层「通/不通」 | `--port 25566` |
| `maintenance_sim.py` | 维护状态机：`state`/`tasks`/`prepare-target`/`fail -n 3`/`probe`/`set-running`/`set-paused-user`/`reset` | `maintenance_sim.py fail -n 3` |
| `bot_status_sim.py` | 通过内部写入接口推送 Bot 区域/血量/饱食/背包（触发 UI 刷新） | `--bot mf-001 --region build --health 18 --food 15` |
| `mapart_placed_sim.py` | 写 `map_art_block_states` 模拟建造推进，验证 2D 增量刷新 | `--task 1c67b5fd3380 --count 12 --steps 4` |
| `loadtest.py` | 压测：`big2d`(>5万块增量) / `statusflood`(高频状态) / `multidrop`(多 Bot 同时掉线维护) | `all --rate 50 --seconds 20` |

## 3. 压测
```bash
cd /workspace/VMTools-Web/vmtools-next
VMT_SERVER__SECRET_KEY=$(openssl rand -hex 32) VMT_ENV=dev PYTHONPATH=backend/src \
  backend/.venv/bin/python scripts/e2e/loadtest.py all --rate 50 --seconds 20
```
产出：`docs/dev/截图-调度中心-2026-12-11/loadtest_report.json`（含前后/峰值 RSS、耗时、响应字节、带宽降低比、异常标记）。

## 4. 说明
- 无真实 MC 服务器 / bot 在线，维护与 Bot 状态均为「模拟」：`fake_mc_status_server` 提供 ping 层可控；Bot 状态通过 `/api/dispatch/bots/{id}/status` 内部写入。
- 维护恢复时任务进入 pending 后因无在线 bot 实际启动失败(failed)，属环境限制，非缺陷。
