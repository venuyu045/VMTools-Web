#!/usr/bin/env bash
# 备案合规自检（渝ICP备2026011793号-1）
#
# 背景：2026-11-10 百度智能云通报「实际网站标题和备案网站名称不一致」。
# 根因是 frontend/src/router/index.ts 的 router.afterEach 把 document.title
# 覆盖成 `xxx · VMTools` / `VMTools · VenusYu 的网站`，而 index.html 的
# 静态 <title> 虽然正确、SPA 一跳转就被改掉。
#
# 本脚本同时校验「源码」与「已构建产物」两侧，任何一侧不一致都直接失败，
# 避免「源码改了但 backend/static 没重建」或「重建了没部署」这类漏网。
# 用法：bash scripts/check-icp-title.sh   （在 vmtools-next 根目录执行）
set -euo pipefail

SITE_TITLE='VenusYu的第一个网站'
OLD_TITLES=('VMTools · VenusYu 的网站' ' · VMTools')
ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$ROOT"

fail() { echo "FAIL: $*" >&2; exit 1; }
ok()   { echo "  OK  $*"; }

echo "备案网站名称：$SITE_TITLE"
echo "仓库根目录：$ROOT"

# 1) 源码：静态 <title> 必须逐字等于备案名，且只允许出现一次
src_html="frontend/index.html"
[ -f "$src_html" ] || fail "缺少 $src_html"
count=$(grep -c "<title>${SITE_TITLE}</title>" "$src_html" || true)
[ "$count" = "1" ] || fail "$src_html 中正确的 <title> 出现 $count 次（应为 1 次）"
ok "$src_html 静态 <title>"

# 2) 源码：路由层必须只把 document.title 设为备案名常量
router="frontend/src/router/index.ts"
[ -f "$router" ] || fail "缺少 $router"
grep -q "export const ICP_SITE_TITLE = '${SITE_TITLE}'" "$router" \
  || fail "$router 未定义与备案名一致的 ICP_SITE_TITLE"
grep -q 'document.title = ICP_SITE_TITLE' "$router" \
  || fail "$router 未用 ICP_SITE_TITLE 设置 document.title"
grep -q 'router.afterEach' "$router" \
  || fail "$router 缺少 afterEach 钩子（SPA 跳转后标题会回到旧值）"
# 注释里允许引用历史文案作为说明，但可执行代码里不允许再出现任何旧标题串
router_code="$(grep -vE '^[[:space:]]*(\*|//|/\*)' "$router")"
for old in "${OLD_TITLES[@]}"; do
  if printf '%s\n' "$router_code" | grep -Fq "$old"; then
    fail "$router 仍存在旧标题文案（非注释部分）：$old"
  fi
done
ok "$router 运行时 document.title"

# 3) 源码：全前端不允许有其它覆盖 document.title 的赋值
if grep -rn "document\.title\s*=" frontend/src --include="*.ts" --include="*.vue" \
    | grep -v "frontend/src/router/index.ts" > /tmp/icp-title-other-assigns.txt; then
  echo "发现其它 document.title 赋值：" >&2
  cat /tmp/icp-title-other-assigns.txt >&2
  fail "存在其它会覆盖备案标题的代码"
fi
ok "frontend/src 无其它 document.title 赋值"

# 4) 产物：已构建 index.html 的 <title> 也要一致
dist_html="backend/static/index.html"
[ -f "$dist_html" ] || fail "缺少构建产物 $dist_html（请先在 frontend 执行 npm run build）"
count=$(grep -c "<title>${SITE_TITLE}</title>" "$dist_html" || true)
[ "$count" = "1" ] || fail "$dist_html 中正确的 <title> 出现 $count 次（应为 1 次）"
ok "$dist_html 静态 <title>"

# 5) 产物：所有旧标题串都必须消失；且必须有 JS 把标题设成备案名
for old in "${OLD_TITLES[@]}"; do
  if grep -rlF "$old" backend/static/assets --include="*.js" >/dev/null 2>&1; then
    fail "backend/static/assets 中仍有旧标题串：$old（构建产物未更新？）"
  fi
done
hits=$(grep -rlF "$SITE_TITLE" backend/static/assets --include="*.js" | wc -l)
[ "$hits" -ge 1 ] || fail "构建产物里找不到备案名常量，backend/static 可能是旧构建"
ok "backend/static/assets 已包含备案名（$hits 个 chunk），两类旧标题串均已清除"

# 6) 产物：index.html 引用的 /static 资源必须真实存在
missing=0
while IFS= read -r ref; do
  rel="${ref#/static/}"
  [ -f "backend/static/$rel" ] || { echo "  缺失引用：$ref" >&2; missing=1; }
done < <(grep -o -E '(src|href)="/static/[^"]+"' "$dist_html" | sed -E 's/.*="([^"]+)"/\1/')
[ "$missing" = "0" ] || fail "构建产物引用了不存在的静态资源"
ok "$dist_html 引用的 /static 资源齐全"

echo
echo "PASS：源码与构建产物的实际网站标题均为「${SITE_TITLE}」。"
echo "部署后请再执行：curl -s https://www.venusyu045.cn/ | grep '<title>' 复核线上。"
