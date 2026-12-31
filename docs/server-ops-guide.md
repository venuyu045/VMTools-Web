# 服务器运维指南（2026-12-31 重写 · 现行 systemd + 文件同步）

> **先读这里**：旧版本（2026-08）教的是 `git pull` + `git reset --hard` + `pkill` + `nohup uvicorn`，**已全部废止**，会覆盖生产运行时数据或造成停服。
> 现行部署方式只有一种：**按文件同步（不 `git pull`）+ `systemctl restart vmtools-next`**。完整流程见文档仓库 `DEPLOY-部署流程.md` §11.3 + §12（2026-12-31 现行速查）。
> 本节路径/端口/服务名来自 2026-12-31 生产实测（`docs/运维记录/审查修复同步Gitee并部署-2026-12-31.md`、`本地工具链与APK-Rust重建部署-2026-12-31.md`）。

## 0. 生产事实速查（改任何命令前先核对）

| 项 | 生产实际值 |
|---|---|
| 服务器 | `106.12.180.13`（SSH 密钥 `~/.ssh/vmtools_server`） |
| 代码根（git 两层） | `/opt/vmtools-next/vmtools-next`（`backend/`、`frontend/`、`mineflayer-bots/`、`rust-afk-swarm/`） |
| uvicorn 工作目录（三层） | `/opt/vmtools-next/vmtools-next/vmtools-next`（**服务进程的 cwd**） |
| 实际数据库 | `/opt/vmtools-next/vmtools-next/vmtools-next/vmtools-next.db`（SQLite WAL，生产真实数据；启动目录决定相对路径 `vmtools-next.db` 落点） |
| 废弃库（勿当真实库） | `backend/vmtools-next.db`、`backend/config/vmtools-next.db`（7 月后未更新） |
| 静态目录 | `/opt/vmtools-next/vmtools-next/backend/static/`（`assets/` + `index.html` + `item-icons/` 1231 张 + `fonts/` 404 个 + `lixiangxiang/` 运行时用户数据） |
| 服务 | `vmtools-next`（systemd **transient unit**；日志走 journald，不是 `/tmp/vmtools.log`） |
| 健康检查 | `http://127.0.0.1:8080/api/health`（生产最近核查返回 `{"status":"ok",...}`） |
| 公网入口 | `https://www.venusyu045.cn/`（nginx 反代）；静态 bundle 示例 `index-YXiDO5g5.js`（2026-12-31） |
| Rust AFK | `/usr/local/bin/rust-afk-swarm`（2026-12-31 新二进制 MD5 `2c2f712d493d5100675f67938deea957`，3,323,024 B x86_64；`rust-001` 常驻） |
| 日志 | `journalctl -u vmtools-next`（旧文档的 `/tmp/vmtools.log` 已过期） |

> ⚠️ **数据库路径铁律**：`vmtools-next.db` 是相对路径。**只能在三层工作目录启动/重启**（现行由 systemd 负责）。如果手工从 `backend/` 启动会在 `backend/vmtools-next.db` 生成空库，表面看就是「数据全丢」。**不要删除旧库，也不要手工从别的目录起 uvicorn。**
>
> ⚠️ **仓库内 `backend/deploy/systemd/vmtools-next.service` 是给新环境用的模板**（`WorkingDirectory=/opt/vmtools-next`、`Environment=VMT_SERVER__DATABASE_URL=sqlite:///data/vmtools-next.db`、`ProtectSystem=strict` + 较窄 `ReadWritePaths`），**不是生产正在跑的 transient unit**。生产迁移到该模板前，必须先统一实际目录/数据库/上传/实例目录并补全 `ReadWritePaths`（见 2026-12-31 全项目审查 5.3 条），否则会启动失败或数据落错位置。

---

## 1. 日常状态检查

```bash
# 服务状态 / 主进程
systemctl status vmtools-next --no-pager
systemctl is-active vmtools-next

# 最近日志（找 Traceback / ERROR）
journalctl -u vmtools-next -n 200 --no-pager
journalctl -u vmtools-next -f
journalctl -u vmtools-next --since '10 minutes ago' | grep -Ei 'ERROR|Traceback|CRITICAL'

# 端口与健康
ss -tlnp | grep 8080
curl -s http://127.0.0.1:8080/api/health
curl -s https://www.venusyu045.cn/api/health

# 静态计数（部署前后必须核对）
ls /opt/vmtools-next/vmtools-next/backend/static/item-icons/*.png | wc -l   # 期望 1231
ls /opt/vmtools-next/vmtools-next/backend/static/fonts | wc -l              # 期望 404
ls /opt/vmtools-next/vmtools-next/backend/static/assets | wc -l

# Bot / Rust 进程（部署不应丢失运行中的实例）
pgrep -fa 'bot_main.js|MinecraftClient|rust-afk-swarm'
```

- `/docs` 返回 SPA `index.html` 属正常（Swagger 在生产已关）。
- 管理接口无 token 返回 401/403 属正常；公开接口（如 `/api/community/mods`、`/api/community/mod-announcements`）应为 200。

## 2. 重启与重建服务（transient unit）

```bash
# ✅ 唯一推荐：restart（SIGTERM 优雅停止 → 新进程）
systemctl restart vmtools-next
sleep 25   # restart 超时≠失败，等 25s 后再验证；不要立刻重复 restart
systemctl is-active vmtools-next && curl -s http://127.0.0.1:8080/api/health

# ❌ 禁止：stop 后 systemd 会回收 transient unit，再 start 报 Unit not found
# systemctl stop vmtools-next && systemctl start vmtools-next

# ✅ 应急重建（仅 unit 已被回收 / Unit not found 时使用；参数与生产一致）
cd /opt/vmtools-next/vmtools-next/vmtools-next
VMT_ENV=prod systemd-run --unit=vmtools-next \
  --property=WorkingDirectory=/opt/vmtools-next/vmtools-next/vmtools-next \
  --property=Environment=VMT_ENV=prod \
  --property=Restart=on-failure --property=RestartSec=10 \
  /opt/vmtools-next/vmtools-next/backend/.venv/bin/python -m uvicorn main:app --host 127.0.0.1 --port 8080
```

- 改了 **后端 Python** 或 **Rust 二进制** → `systemctl restart vmtools-next`。
- 只改 **前端静态**（`assets/` + `index.html`，已构建产物）→ **不需要重启**，FastAPI StaticFiles 实时读盘。
- 改 **Node mineflayer-bots** → 不重启 uvicorn；同步后让 bot 进程重载：`pkill -f 'bot[_]main.js'`（平台 ProcessManager 会自动拉起），勿用宽泛 `pkill -f npm`。

## 3. 部署更新（按文件同步，不 git pull）

> 完整步骤与验证项见文档仓库 `DEPLOY-部署流程.md` §11.3、§12。这里只列运维操作要点。

1. **先备份**：把即将替换的文件/静态目录/配置备份到 `/root/deploy-bak-<主题>-<UTC时间>/`（示例 `/root/deploy-bak-review-20261231T094014Z/`）。涉及 DB 结构改动先停服务并备份数据库，确认磁盘余量（生产盘偏紧）。
2. **只传改动文件**：`scp`/`tar` 到 `/tmp`，在生产按相对路径覆盖，逐个 `md5sum` 校验一致。**不传** `.git`、`config.yaml`/`config.prod.yaml`、本地运行时数据；Docker/compose/tests/docs 一般只入库不部署。
3. **前端只替换** `backend/static/assets/` + `backend/static/index.html`：
   ```bash
   cd /opt/vmtools-next/vmtools-next/backend/static
   # 备份后解包（包内仅 assets/ + index.html）
   rm -rf assets && tar xzf /tmp/static.tar.gz -C .
   ls item-icons/*.png | wc -l   # 1231
   ls fonts | wc -l              # 404
   ```
   **绝对不要 `rm -rf static/`**（会删 item-icons、fonts、`lixiangxiang/` 用户数据）。
4. **重启并验证**：改后端才 `systemctl restart vmtools-next`，等 25s 验证健康、公网页面引用的新 bundle、新接口 401/200、日志无 ERROR/Traceback、bot/rust 实例自动恢复。
5. **回滚**：解包对应 `/root/deploy-bak-*/` 备份到原路径（前端仅覆盖 `assets`+`index.html`）→ `systemctl restart vmtools-next`（纯前端回滚无需重启）。
6. **禁止**：
   - ❌ `git pull` / `git reset --hard origin/master` —— 生产工作树含运行时数据/就地静态改动/`config.prod.yaml`（assume-unchanged）/`.git/info/exclude` 的 lixiangxiang 数据，会冲突或覆盖数据。
   - ❌ 从 `backend/` 启动 uvicorn → 生成空库。
   - ❌ `pkill -f "python.*main:app"` → 绕过 systemd 且可能误杀；用 `systemctl restart vmtools-next`。

## 4. 常见故障排查

### 4.1 页面打不开 / 502 / 504

```bash
systemctl is-active vmtools-next
ss -tlnp | grep 8080
journalctl -u vmtools-next -n 200 --no-pager
curl -s -m 5 http://127.0.0.1:8080/api/health
```

- 进程不在 → `systemctl restart vmtools-next`（或按 §2 重建）。
- 进程在但全站超时/504 → 看日志是否有同步 DB 阻塞事件循环（历史 504 根因）；先看 `journalctl` 时间点与正在跑的任务，必要时按当天备份回滚/重启，并把现场日志保留给开发排查。
- 反代层 502 → 检查 nginx/1Panel openresty 与上游 8080 是否监听，不先杀 uvicorn。

### 4.2 视图显示「数据空 / Bot 实例全没了」

```bash
ls -la /opt/vmtools-next/vmtools-next/vmtools-next/vmtools-next.db   # 真实库（数百 MB）
ls -la /opt/vmtools-next/vmtools-next/backend/vmtools-next.db        # 废弃空库（若存在，多为错误目录启动）
```

确认服务进程 cwd 是三层目录（`readlink /proc/<pid>/cwd`）；如果曾从错误目录启动，停掉/恢复 systemd 服务即可回到真实库，**不要删除旧库或手工把空库拷到三层**。

### 4.3 前端改了没生效 / 静态 404

1. 本地必须 `cd frontend && npm run build`（或 `VITE_OUT_DIR=/tmp/x vite build` 仅验证；**禁止裸 `vite build --outDir`**，会清空真实 `backend/static/assets`）。
2. 生产应只替换 `assets/` 与 `index.html`；核对 `index.html` 引用的 bundle 文件存在且公网 200。
3. `item-icons` / `fonts` 计数被破坏说明误删了静态目录 → 从部署前备份还原 `static`。
4. 浏览器缓存：确认公网 `curl -s https://www.venusyu045.cn/ | grep -o 'index-[^"]*\.js'` 已引用新 bundle。

### 4.4 重启后 Bot / Rust 没恢复

```bash
journalctl -u vmtools-next --since '5 minutes ago' | grep -Ei 'bot|rust|ERROR|Traceback' | tail -50
pgrep -fa 'bot_main.js|MinecraftClient|rust-afk-swarm'
```

- Node bot 由 ProcessManager 拉起；如文件已更新可 `pkill -f 'bot[_]main.js'` 触发重新加载。
- Rust 实例：核对 `/proc/<rust-pid>/exe` 的 MD5 与 `/usr/local/bin/rust-afk-swarm` 一致、日志出现 `rust-001 connected` / `bot_ready`。
- 不要为了「让 bot 起来」重启 uvicorn 多次；先看日志定位。

### 4.5 其它

- 磁盘紧张：`df -h /`、`du -sh /root/deploy-bak-* /opt/vmtools-next/backups/*`，按需清理旧备份（保留最近回滚点）；不要清容器正在写的日志文件（历史事故根因）。
- 服务日志刷屏：`journalctl -u vmtools-next --since '1 hour ago' | wc -l`，异常增长看是否循环报错/Traceback。
- 配置改动：生产本地配置在 `backend/config/config.yaml`（gitignored，pull/同步不会覆盖），改完需 `systemctl restart vmtools-next`；环境变量必须 `VMT_<SECTION>__<KEY>` 双下划线。

## 5. 相关文档

- 文档仓库 `DEPLOY-部署流程.md`（现行 §11.3 + §12 速查、环境变量、systemd 铁律）
- 文档仓库 `交接文档.md`（环境速查 §二、避坑 §六、待跟进 §五）
- 文档仓库 `docs/审查报告/全项目审查-2026-12-31/README.md`（2026-12-31 全项目审查：含 5.3 systemd 路径问题、5.15 Docker/Mineflayer 限制等待决策项）
- 同仓库 `docs/mcc-deployment-guide.md`（MCC 专用部署/协议说明）、`docs/README.md`（本仓库文档总索引）
- 2026-12-31 实际部署记录（文档仓库）：`docs/运维记录/审查修复同步Gitee并部署-2026-12-31.md`、`docs/运维记录/本地工具链与APK-Rust重建部署-2026-12-31.md`
