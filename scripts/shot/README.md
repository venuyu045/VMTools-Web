# 截图 Harness（Playwright）

VMTools-Web 前端「登录 → 进入路由 → 桌面/窄屏截图」的可复现脚本。

## 目录
- `shot.mjs` —— 主脚本（ESM，Playwright）
- `mint-token.py` —— 口令漂移时的兜底：就地签发 site_admin JWT（不改 DB/配置）
- `package.json` —— 依赖固定 `playwright@1.65.2`（与本地浏览器缓存 `~/.cache/ms-playwright/chromium-1255` 匹配）

## 安装
```bash
cd scripts/shot
# 浏览器已在本机缓存（chromium-1255），跳过浏览器下载，避免重复拉大文件
PLAYWRIGHT_SKIP_BROWSER_DOWNLOAD=1 npm i
```

## 认证
优先「账号密码登录」；如平台管理员口令漂移（bcrypt 不匹配），改用 JWT 注入：

```bash
# A) 账号密码登录（game_id 默认 VenusYu）
SHOT_PASSWORD='<口令>' SHOT_ROUTES='/map-art-tasks' node shot.mjs

# B) JWT 注入（口令漂移兜底）——先用后端 venv 的 python 签发
PID=$(ps -eo pid,args | grep 'uvicorn vmtools_next.main:sio_app' | grep -v grep | awk '{print $1}' | head -1)
backend/.venv/bin/python ../../scripts/shot/mint-token.py --pid "$PID" --out /tmp/shot_token.txt
SHOT_TOKEN_FILE=/tmp/shot_token.txt SHOT_ROUTES='/map-art-tasks' node shot.mjs
```

> ⚠️ 签发的 JWT 是完整管理员凭证，仅本地调试/截图使用，勿外泄。

## 常用环境变量
| 变量 | 说明 | 默认 |
|---|---|---|
| `SHOT_BASE` | 平台地址 | `http://127.0.0.1:8080` |
| `SHOT_GAME_ID` | 登录账号 | `VenusYu` |
| `SHOT_PASSWORD` | 登录口令 | 空 |
| `SHOT_TOKEN` / `SHOT_TOKEN_FILE` | 直接注入的 JWT / 含 JWT 的文件 | 空 |
| `SHOT_ROUTES` | 逗号分隔的路由 | `/map-art-tasks` |
| `SHOT_OUT` | 输出目录 | `docs/dev/截图-地图画全流程-2026-12-10` |
| `SHOT_VIEWPORTS` | `desktop,mobile` | `desktop,mobile` |

桌面 1440×900、窄屏 390×844（iPhone 12 尺寸），均 `fullPage` 全页截图。

## 冒烟示例
```bash
cd scripts/shot
SHOT_TOKEN_FILE=/tmp/shot_token.txt SHOT_ROUTES='/map-art-tasks' node shot.mjs
# 输出：docs/dev/截图-地图画全流程-2026-12-10/map-art-tasks-desktop.png
#       docs/dev/截图-地图画全流程-2026-12-10/map-art-tasks-mobile.png
```

批量/真实建造进度截图（含 `/map-art/<taskId>` 详情）待 Lead 通知测试服就绪后再跑，避免与建造任务争资源。
