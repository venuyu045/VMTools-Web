package com.vmtools.app;

import android.app.Activity;
import android.content.res.ColorStateList;
import android.graphics.Canvas;
import android.graphics.Color;
import android.graphics.Paint;
import android.graphics.Typeface;
import android.graphics.drawable.GradientDrawable;
import android.os.Bundle;
import android.util.TypedValue;
import android.view.Gravity;
import android.view.View;
import android.view.ViewGroup;
import android.widget.FrameLayout;
import android.widget.LinearLayout;
import android.widget.ProgressBar;
import android.widget.ScrollView;
import android.widget.TextView;
import android.widget.Toast;

/**
 * VMTools 安卓 APP · 初版样品 MainActivity（纯 Java + 原生 View，无第三方依赖）。
 *
 * 三屏：0 主页 / 1 MF Bot 管理 / 2 地图画建造；底部 4 个 Tab 可切屏。
 * 数据为静态示意（取自 2026-12-20 真实任务 4d66828fc4e7「老王白丝」的 63.3% 等），不接后端。
 * 配色取自网站 frontend/src/styles/variables.css 的亮色主题：暖米色 #ECE9E0 + 陶土橙 #D97757。
 */
public class MainActivity extends Activity {

    private static final int PAGE_HOME = 0;
    private static final int PAGE_MF = 1;
    private static final int PAGE_MAP = 2;

    private static final int C_BG = 0xFFECE9E0;
    private static final int C_CARD = 0xFFF5F3EC;
    private static final int C_ELEV = 0xFFFBF9F4;
    private static final int C_INK = 0xFF141413;
    private static final int C_SEC = 0xFF6B6860;
    private static final int C_MUTED = 0xFF8A877D;
    private static final int C_ACCENT = 0xFFD97757;
    private static final int C_ACCENT_SOFT = 0xFFF2DFD5;
    private static final int C_BORDER = 0xFFD8D5CC;
    private static final int C_SUCCESS = 0xFF4A7C59;
    private static final int C_SUCCESS_BG = 0xFFE8EFE4;
    private static final int C_WARNING = 0xFF9A6B1F;
    private static final int C_WARNING_BG = 0xFFF5EDE2;
    private static final int C_DANGER = 0xFFC0453A;
    private static final int C_DANGER_BG = 0xFFF9E8E6;
    private static final int C_WHITE = 0xFFFFFFFF;

    private int page = PAGE_HOME;
    private boolean mapPaused = false;

    @Override
    protected void onCreate(Bundle savedInstanceState) {
        super.onCreate(savedInstanceState);
        getWindow().setStatusBarColor(C_BG);
        getWindow().setNavigationBarColor(C_BG);
        getWindow().getDecorView().setSystemUiVisibility(
                View.SYSTEM_UI_FLAG_LIGHT_STATUS_BAR | View.SYSTEM_UI_FLAG_LIGHT_NAVIGATION_BAR);
        showPage(PAGE_HOME);
    }

    private void showPage(int p) {
        page = p;
        FrameLayout root = new FrameLayout(this);
        root.setBackgroundColor(C_BG);

        ScrollView sv = new ScrollView(this);
        sv.setFillViewport(true);
        sv.setVerticalScrollBarEnabled(false);
        LinearLayout body = new LinearLayout(this);
        body.setOrientation(LinearLayout.VERTICAL);
        body.setPadding(dp(16), dp(2), dp(16), dp(120));
        if (p == PAGE_HOME) buildHome(body);
        else if (p == PAGE_MF) buildMfBot(body);
        else buildMapArt(body);
        sv.addView(body, new ScrollView.LayoutParams(ViewGroup.LayoutParams.MATCH_PARENT, ViewGroup.LayoutParams.WRAP_CONTENT));
        root.addView(sv, new FrameLayout.LayoutParams(ViewGroup.LayoutParams.MATCH_PARENT, ViewGroup.LayoutParams.MATCH_PARENT));

        FrameLayout.LayoutParams navLp = new FrameLayout.LayoutParams(ViewGroup.LayoutParams.MATCH_PARENT, dp(66));
        navLp.gravity = Gravity.BOTTOM;
        navLp.setMargins(dp(16), 0, dp(16), dp(18));
        root.addView(buildBottomNav(p), navLp);

        setContentView(root);
    }

    // ───────────────────────────── 主页 ─────────────────────────────

    private void buildHome(LinearLayout b) {
        // 顶栏：头像 + 标题 + 两个圆按钮
        LinearLayout top = new LinearLayout(this);
        top.setOrientation(LinearLayout.HORIZONTAL);
        top.setGravity(Gravity.CENTER_VERTICAL);
        TextView avatar = tv("V", 17, C_WHITE, true);
        avatar.setGravity(Gravity.CENTER);
        avatar.setBackground(bg(C_INK, 20));
        top.addView(avatar, new LinearLayout.LayoutParams(dp(40), dp(40)));
        LinearLayout titleCol = new LinearLayout(this);
        titleCol.setOrientation(LinearLayout.VERTICAL);
        titleCol.setPadding(dp(10), 0, 0, 0);
        titleCol.addView(tv("VMTools", 22, C_INK, true));
        titleCol.addView(tv("你好，Venus", 12, C_SEC, false));
        top.addView(titleCol, new LinearLayout.LayoutParams(0, ViewGroup.LayoutParams.WRAP_CONTENT, 1));
        top.addView(circleButton("☰"));
        top.addView(space(4));
        top.addView(circleButton("🔔"));
        b.addView(top);

        // 问候
        TextView hi = tv("下午好 👋", 24, C_INK, true);
        hi.setPadding(0, dp(12), 0, 0);
        b.addView(hi);
        b.addView(tv("服务器运行正常，3 个 Bot 在线", 13, C_MUTED, false));

        // hero 卡
        LinearLayout hero = new LinearLayout(this);
        hero.setOrientation(LinearLayout.VERTICAL);
        hero.setPadding(dp(22), dp(20), dp(22), dp(18));
        GradientDrawable hbg = new GradientDrawable(GradientDrawable.Orientation.TL_BR,
                new int[]{C_ACCENT, 0xFFE08A6C});
        hbg.setCornerRadius(dp(30));
        hero.setBackground(hbg);
        hero.setElevation(dp(3));
        LinearLayout.LayoutParams hlp = new LinearLayout.LayoutParams(ViewGroup.LayoutParams.MATCH_PARENT, ViewGroup.LayoutParams.WRAP_CONTENT);
        hlp.setMargins(0, dp(14), 0, dp(14));
        hero.setLayoutParams(hlp);

        TextView htag = tv("●  正在运行 · 地图画建造", 12, C_WHITE, false);
        htag.setBackground(bg(0x44FFFFFF, 99));
        htag.setPadding(dp(10), dp(3), dp(10), dp(3));
        htag.setLayoutParams(new LinearLayout.LayoutParams(ViewGroup.LayoutParams.WRAP_CONTENT, ViewGroup.LayoutParams.WRAP_CONTENT));
        hero.addView(htag);
        hero.addView(tv("老王白丝", 27, C_WHITE, true));
        hero.addView(tv("4d66828fc4e7 · 1052 × 701 · mf-001", 13, 0xDDFFFFFF, false));

        LinearLayout pctRow = new LinearLayout(this);
        pctRow.setOrientation(LinearLayout.HORIZONTAL);
        pctRow.setGravity(Gravity.BOTTOM);
        TextView big = tv("63.3%", 42, C_WHITE, true);
        pctRow.addView(big, new LinearLayout.LayoutParams(0, ViewGroup.LayoutParams.WRAP_CONTENT, 1));
        LinearLayout rightCol = new LinearLayout(this);
        rightCol.setOrientation(LinearLayout.VERTICAL);
        rightCol.setGravity(Gravity.RIGHT);
        TextView r1 = tv("466,691 / 737,452 块", 12, 0xCCFFFFFF, false);
        r1.setGravity(Gravity.RIGHT);
        TextView r2 = tv("4.8 块/s · 约 15 小时 43 分", 12, 0xCCFFFFFF, false);
        r2.setGravity(Gravity.RIGHT);
        rightCol.addView(r1);
        rightCol.addView(r2);
        pctRow.addView(rightCol);
        hero.addView(pctRow);

        ProgressBar bar = new ProgressBar(this, null, android.R.attr.progressBarStyleHorizontal);
        bar.setMax(100);
        bar.setProgress(63);
        bar.setProgressTintList(ColorStateList.valueOf(C_WHITE));
        bar.setProgressBackgroundTintList(ColorStateList.valueOf(0x44FFFFFF));
        LinearLayout.LayoutParams blp = new LinearLayout.LayoutParams(ViewGroup.LayoutParams.MATCH_PARENT, dp(8));
        blp.setMargins(0, dp(12), 0, dp(8));
        hero.addView(bar, blp);

        LinearLayout hfoot = new LinearLayout(this);
        hfoot.setOrientation(LinearLayout.HORIZONTAL);
        hfoot.addView(tv("已校验 466,600", 12, 0xCCFFFFFF, false), new LinearLayout.LayoutParams(0, ViewGroup.LayoutParams.WRAP_CONTENT, 1));
        TextView link = tv("查看任务 →", 12, C_WHITE, true);
        link.setOnClickListener(v -> showPage(PAGE_MAP));
        hfoot.addView(link);
        hero.addView(hfoot);
        b.addView(hero);

        // 三格统计
        LinearLayout stats = new LinearLayout(this);
        stats.setOrientation(LinearLayout.HORIZONTAL);
        stats.addView(statCard("2 / 3", "在线 Bot"), weight());
        stats.addView(space(10));
        stats.addView(statCard("12", "在线玩家"), weight());
        stats.addView(space(10));
        stats.addView(statCard("5", "仓库"), weight());
        b.addView(stats);

        addSectionTitle(b, "快捷入口", "全部 ›");
        LinearLayout qrow1 = new LinearLayout(this);
        qrow1.setOrientation(LinearLayout.HORIZONTAL);
        qrow1.addView(quickCard("MF", C_ACCENT_SOFT, C_ACCENT, "MF Bot 管理", "2 在线 / 4 实例", v -> showPage(PAGE_MF)), weight());
        qrow1.addView(space(10));
        qrow1.addView(quickCard("MCC", C_SUCCESS_BG, C_SUCCESS, "MCC 管理", "1 在线 / 1 实例", v -> toast("MCC 管理（样品）")), weight());
        b.addView(qrow1);
        LinearLayout qrow2 = new LinearLayout(this);
        qrow2.setOrientation(LinearLayout.HORIZONTAL);
        qrow2.setPadding(0, dp(10), 0, 0);
        qrow2.addView(quickCard("⚡", C_WARNING_BG, C_WARNING, "调度中心", "3 个任务排队", v -> toast("调度中心（样品）")), weight());
        qrow2.addView(space(10));
        qrow2.addView(quickCard("🎨", C_DANGER_BG, C_DANGER, "地图画建造", "1 个任务运行中", v -> showPage(PAGE_MAP)), weight());
        b.addView(qrow2);

        addSectionTitle(b, "最近活动", null);
        b.addView(feedRow("↗", "mf-001 开始「老王白丝」地图画建造", "2 分钟前"));
        b.addView(feedRow("✓", "mf-003 补货完成，返回建造区", "12 分钟前"));
        b.addView(feedRow("!", "mf-002 掉线，已自动重连 2 次", "1 小时前"));
    }

    private LinearLayout card() {
        LinearLayout c = new LinearLayout(this);
        c.setOrientation(LinearLayout.VERTICAL);
        c.setPadding(dp(16), dp(16), dp(16), dp(16));
        c.setBackground(bg(C_CARD, 24, C_BORDER, 1));
        c.setElevation(dp(1));
        LinearLayout.LayoutParams lp = new LinearLayout.LayoutParams(ViewGroup.LayoutParams.MATCH_PARENT, ViewGroup.LayoutParams.WRAP_CONTENT);
        lp.setMargins(0, 0, 0, dp(10));
        c.setLayoutParams(lp);
        return c;
    }

    private LinearLayout statCard(String value, String label) {
        LinearLayout c = new LinearLayout(this);
        c.setOrientation(LinearLayout.VERTICAL);
        c.setPadding(dp(14), dp(12), dp(14), dp(12));
        c.setBackground(bg(C_CARD, 22, C_BORDER, 1));
        c.addView(tv(value, 24, C_INK, true));
        c.addView(tv(label, 12, C_MUTED, false));
        return c;
    }

    private LinearLayout quickCard(String icon, int iconBg, int iconFg, String title, String sub, View.OnClickListener click) {
        LinearLayout c = new LinearLayout(this);
        c.setOrientation(LinearLayout.HORIZONTAL);
        c.setGravity(Gravity.CENTER_VERTICAL);
        c.setPadding(dp(12), dp(14), dp(12), dp(14));
        c.setBackground(bg(C_CARD, 24, C_BORDER, 1));
        c.setOnClickListener(click);
        TextView ico = tv(icon, 17, iconFg, true);
        ico.setGravity(Gravity.CENTER);
        ico.setBackground(bg(iconBg, 15));
        c.addView(ico, new LinearLayout.LayoutParams(dp(42), dp(42)));
        LinearLayout col = new LinearLayout(this);
        col.setOrientation(LinearLayout.VERTICAL);
        col.setPadding(dp(10), 0, 0, 0);
        col.addView(tv(title, 15, C_INK, true));
        col.addView(tv(sub, 11, C_MUTED, false));
        c.addView(col, new LinearLayout.LayoutParams(0, ViewGroup.LayoutParams.WRAP_CONTENT, 1));
        return c;
    }

    private LinearLayout feedRow(String mark, String text, String time) {
        LinearLayout r = new LinearLayout(this);
        r.setOrientation(LinearLayout.HORIZONTAL);
        r.setGravity(Gravity.CENTER_VERTICAL);
        r.setPadding(dp(14), dp(11), dp(14), dp(11));
        r.setBackground(bg(C_CARD, 18, C_BORDER, 1));
        LinearLayout.LayoutParams lp = new LinearLayout.LayoutParams(ViewGroup.LayoutParams.MATCH_PARENT, ViewGroup.LayoutParams.WRAP_CONTENT);
        lp.setMargins(0, 0, 0, dp(8));
        r.setLayoutParams(lp);
        TextView m = tv(mark, 13, C_ACCENT, true);
        m.setGravity(Gravity.CENTER);
        m.setBackground(bg(C_ACCENT_SOFT, 30));
        r.addView(m, new LinearLayout.LayoutParams(dp(28), dp(28)));
        TextView t = tv(text, 13, C_INK, false);
        t.setPadding(dp(10), 0, 0, 0);
        r.addView(t, new LinearLayout.LayoutParams(0, ViewGroup.LayoutParams.WRAP_CONTENT, 1));
        r.addView(tv(time, 11, C_MUTED, false));
        return r;
    }

    // ───────────────────────────── MF Bot 管理 ─────────────────────────────

    private void buildMfBot(LinearLayout b) {
        LinearLayout top = new LinearLayout(this);
        top.setOrientation(LinearLayout.HORIZONTAL);
        top.setGravity(Gravity.CENTER_VERTICAL);
        top.addView(backButton());
        LinearLayout tc = new LinearLayout(this);
        tc.setOrientation(LinearLayout.VERTICAL);
        tc.setPadding(dp(10), 0, 0, 0);
        tc.addView(tv("MF Bot 管理", 22, C_INK, true));
        tc.addView(tv("Mineflayer 实例 · 管理权限", 12, C_MUTED, false));
        top.addView(tc, new LinearLayout.LayoutParams(0, ViewGroup.LayoutParams.WRAP_CONTENT, 1));
        top.addView(circleButton("＋"));
        b.addView(top);

        LinearLayout tabs = new LinearLayout(this);
        tabs.setOrientation(LinearLayout.HORIZONTAL);
        tabs.setPadding(0, dp(12), 0, dp(10));
        tabs.addView(tab("MF 管理 · 4", true));
        tabs.addView(space(8));
        tabs.addView(tab("MCC 管理 · 1", false));
        b.addView(tabs);

        TextView search = tv("⌕  搜索 Bot / 服务器 / 任务…", 13, C_MUTED, false);
        search.setPadding(dp(16), dp(12), dp(16), dp(12));
        search.setBackground(bg(C_ELEV, 18, C_BORDER, 1));
        b.addView(search);

        LinearLayout filters = new LinearLayout(this);
        filters.setOrientation(LinearLayout.HORIZONTAL);
        filters.setPadding(0, dp(10), 0, dp(4));
        filters.addView(fchip("全部 4", true));
        filters.addView(fchip("在线 2", false));
        filters.addView(fchip("离线 1", false));
        filters.addView(fchip("异常 1", false));
        b.addView(filters);
        TextView count = tv("2 在线 · 1 离线 · 1 异常 · 可调度 1", 12, C_MUTED, false);
        count.setPadding(dp(4), 0, 0, dp(10));
        b.addView(count);

        b.addView(mfCard("MF\n001", "mf-001", "mangocraft.cn:25565 · 26.3 · 2.4s 延迟",
                "在线", true, "当前任务：地图画建造 · 老王白丝 · 63.3%",
                new String[]{"背包 27/36", "生命 20/20", "饱食 18/20", "位置 100 64 -20"},
                new String[]{"查看", "终端", "⋯"}, 0));
        b.addView(mfCard("MF\n003", "mf-003", "mangocraft.cn:25565 · 26.3 · 空闲",
                "在线", true, "当前任务：无 · 可分配",
                new String[]{"背包 0/36", "生命 20/20", "饱食 20/20"},
                new String[]{"分配任务", "终端", "⋯"}, 0));
        b.addView(mfCard("MF\n002", "mf-002", "上次在线：2 小时前 · 已自动重连 2 次",
                "离线", false, "离线原因：connection reset",
                new String[]{"上次在线 2h 前"}, new String[]{"启动", "查看日志"}, 1));
        b.addView(mfCard("MF\n006", "mf-006", "mangocraft.cn:25565 · 26.3 · 重连中",
                "异常", false, "重连 3 次 · 最后错误：timeout",
                new String[]{"重连 3 次"}, new String[]{"重启", "详情", "⋯"}, 2));

        TextView fab = tv("＋ 新建 MF 实例", 13, C_WHITE, true);
        fab.setGravity(Gravity.CENTER);
        fab.setBackground(bg(C_INK, 99));
        fab.setPadding(dp(18), dp(13), dp(18), dp(13));
        fab.setOnClickListener(v -> toast("新建 MF 实例（样品）"));
        // 由于 ScrollView 内不好做浮层：放在内容尾部
        LinearLayout fabWrap = new LinearLayout(this);
        fabWrap.setGravity(Gravity.RIGHT);
        fabWrap.setPadding(0, dp(4), 0, dp(8));
        fabWrap.addView(fab);
        b.addView(fabWrap);
    }

    private LinearLayout mfCard(String av, String name, String meta, String status, boolean online,
                                String taskLine, String[] stats, String[] actions, int kind) {
        LinearLayout c = card();
        LinearLayout top = new LinearLayout(this);
        top.setGravity(Gravity.CENTER_VERTICAL);
        TextView a = tv(av, 14, C_WHITE, true);
        a.setGravity(Gravity.CENTER);
        a.setBackground(bg(online ? 0xFF8C5A43 : (kind == 2 ? 0xFFB08D57 : 0xFF9A958A), 16));
        top.addView(a, new LinearLayout.LayoutParams(dp(46), dp(46)));
        LinearLayout ncol = new LinearLayout(this);
        ncol.setOrientation(LinearLayout.VERTICAL);
        ncol.setPadding(dp(10), 0, 0, 0);
        ncol.addView(tv(name, 18, C_INK, true));
        ncol.addView(tv(meta, 11, C_MUTED, false));
        top.addView(ncol, new LinearLayout.LayoutParams(0, ViewGroup.LayoutParams.WRAP_CONTENT, 1));
        TextView st = tv((online ? "● " : "") + status, 11, online ? C_SUCCESS : C_MUTED, true);
        st.setBackground(bg(online ? C_SUCCESS_BG : 0xFFEFEDE6, 99));
        st.setPadding(dp(9), dp(4), dp(9), dp(4));
        top.addView(st);
        c.addView(top);

        TextView tl = tv("▸ " + taskLine, 12, C_SEC, false);
        tl.setPadding(0, dp(10), 0, 0);
        c.addView(tl);

        LinearLayout sr = new LinearLayout(this);
        sr.setOrientation(LinearLayout.HORIZONTAL);
        sr.setPadding(0, dp(8), 0, 0);
        for (String s : stats) {
            TextView x = tv(s, 11, C_SEC, false);
            x.setBackground(bg(0xFFEFEDE6, 9));
            x.setPadding(dp(8), dp(5), dp(8), dp(5));
            LinearLayout.LayoutParams xlp = new LinearLayout.LayoutParams(ViewGroup.LayoutParams.WRAP_CONTENT, ViewGroup.LayoutParams.WRAP_CONTENT);
            xlp.setMargins(0, 0, dp(6), 0);
            sr.addView(x, xlp);
        }
        c.addView(sr);

        LinearLayout ar = new LinearLayout(this);
        ar.setPadding(0, dp(10), 0, 0);
        for (int i = 0; i < actions.length; i++) {
            TextView btn = tv(actions[i], 13, i == 0 ? C_WHITE : (i == 1 ? C_ACCENT : C_SEC), true);
            btn.setGravity(Gravity.CENTER);
            btn.setBackground(bg(i == 0 ? C_ACCENT : (i == 1 ? C_ACCENT_SOFT : C_ELEV), 99, i == 2 ? C_BORDER : 0, 1));
            btn.setPadding(dp(12), dp(10), dp(12), dp(10));
            LinearLayout.LayoutParams bl = new LinearLayout.LayoutParams(0, ViewGroup.LayoutParams.WRAP_CONTENT, i == actions.length - 1 ? 0.55f : 1f);
            bl.setMargins(0, 0, i == actions.length - 1 ? 0 : dp(8), 0);
            final int idx = i;
            btn.setOnClickListener(v -> { if (idx == 0 && "查看".equals(actions[idx])) showPage(PAGE_MAP); else toast(actions[idx] + "（样品）"); });
            ar.addView(btn, bl);
        }
        c.addView(ar);
        return c;
    }

    // ───────────────────────────── 地图画建造 ─────────────────────────────

    private void buildMapArt(LinearLayout b) {
        LinearLayout top = new LinearLayout(this);
        top.setGravity(Gravity.CENTER_VERTICAL);
        top.addView(backButton());
        LinearLayout tc = new LinearLayout(this);
        tc.setOrientation(LinearLayout.VERTICAL);
        tc.setPadding(dp(10), 0, 0, 0);
        tc.addView(tv("地图画建造", 22, C_INK, true));
        tc.addView(tv("地图画任务 / 4d66828fc4e7", 12, C_MUTED, false));
        top.addView(tc, new LinearLayout.LayoutParams(0, ViewGroup.LayoutParams.WRAP_CONTENT, 1));
        TextView status = tv("● 运行中", 12, C_SUCCESS, true);
        status.setBackground(bg(C_SUCCESS_BG, 99));
        status.setPadding(dp(10), dp(4), dp(10), dp(4));
        top.addView(status);
        b.addView(top);

        // 2D 预览：深色卡 + 自绘 MosaicView
        FrameLayout pv = new FrameLayout(this);
        pv.setBackground(bg(0xFF101826, 26));
        pv.setPadding(dp(8), dp(8), dp(8), dp(8));
        LinearLayout.LayoutParams pvlp = new LinearLayout.LayoutParams(ViewGroup.LayoutParams.MATCH_PARENT, dp(260));
        pvlp.setMargins(0, dp(10), 0, dp(10));
        pv.setLayoutParams(pvlp);
        MosaicView mv = new MosaicView(this);
        pv.addView(mv, new FrameLayout.LayoutParams(ViewGroup.LayoutParams.MATCH_PARENT, ViewGroup.LayoutParams.MATCH_PARENT));
        TextView ptitle = tv("2D 实时预览 · 1052 × 701", 11, 0xE6FFFFFF, false);
        ptitle.setBackground(bg(0xB30A0F1A, 99));
        ptitle.setPadding(dp(8), dp(4), dp(8), dp(4));
        FrameLayout.LayoutParams ptlp = new FrameLayout.LayoutParams(ViewGroup.LayoutParams.WRAP_CONTENT, ViewGroup.LayoutParams.WRAP_CONTENT);
        ptlp.gravity = Gravity.TOP | Gravity.LEFT; ptlp.setMargins(dp(8), dp(8), 0, 0);
        pv.addView(ptitle, ptlp);
        TextView pbadge = tv("本地渲染", 11, 0xE6FFFFFF, false);
        pbadge.setBackground(bg(0xB30A0F1A, 99));
        pbadge.setPadding(dp(8), dp(4), dp(8), dp(4));
        FrameLayout.LayoutParams pblp = new FrameLayout.LayoutParams(ViewGroup.LayoutParams.WRAP_CONTENT, ViewGroup.LayoutParams.WRAP_CONTENT);
        pblp.gravity = Gravity.TOP | Gravity.RIGHT; pblp.setMargins(0, dp(8), dp(8), 0);
        pv.addView(pbadge, pblp);
        TextView legend = tv("◻ 扫描带 开    ● Bot 位置 开", 10, 0xFFE8E3D8, false);
        legend.setBackground(bg(0xB30A0F1A, 99));
        legend.setPadding(dp(8), dp(4), dp(8), dp(4));
        FrameLayout.LayoutParams lglp = new FrameLayout.LayoutParams(ViewGroup.LayoutParams.WRAP_CONTENT, ViewGroup.LayoutParams.WRAP_CONTENT);
        lglp.gravity = Gravity.BOTTOM | Gravity.LEFT; lglp.setMargins(dp(8), 0, 0, dp(8));
        pv.addView(legend, lglp);
        b.addView(pv);

        // 进度卡
        LinearLayout pc = card();
        LinearLayout pr = new LinearLayout(this);
        pr.setGravity(Gravity.BOTTOM);
        TextView pct = tv("63.3%", 36, C_INK, true);
        pr.addView(pct, new LinearLayout.LayoutParams(0, ViewGroup.LayoutParams.WRAP_CONTENT, 1));
        LinearLayout rr = new LinearLayout(this);
        rr.setOrientation(LinearLayout.VERTICAL);
        TextView q1 = tv("466,691 / 737,452 块", 12, C_SEC, false); q1.setGravity(Gravity.RIGHT);
        TextView q2 = tv("4.8 块/s · 约 15h43m", 12, C_SEC, false); q2.setGravity(Gravity.RIGHT);
        rr.addView(q1); rr.addView(q2); pr.addView(rr);
        pc.addView(pr);
        ProgressBar bar = new ProgressBar(this, null, android.R.attr.progressBarStyleHorizontal);
        bar.setMax(100); bar.setProgress(63);
        bar.setProgressTintList(ColorStateList.valueOf(C_ACCENT));
        bar.setProgressBackgroundTintList(ColorStateList.valueOf(0xFFE5E0D5));
        LinearLayout.LayoutParams blp2 = new LinearLayout.LayoutParams(ViewGroup.LayoutParams.MATCH_PARENT, dp(10));
        blp2.setMargins(0, dp(8), 0, dp(8));
        pc.addView(bar, blp2);
        LinearLayout mi = new LinearLayout(this);
        mi.addView(tv("已校验 466,600", 12, C_MUTED, false), new LinearLayout.LayoutParams(0, ViewGroup.LayoutParams.WRAP_CONTENT, 1));
        mi.addView(tv("扫描带 37 / 117", 12, C_MUTED, false), new LinearLayout.LayoutParams(0, ViewGroup.LayoutParams.WRAP_CONTENT, 1));
        TextView on = tv("mf-001 在线", 12, C_MUTED, false); on.setGravity(Gravity.RIGHT);
        mi.addView(on, new LinearLayout.LayoutParams(0, ViewGroup.LayoutParams.WRAP_CONTENT, 1));
        pc.addView(mi);
        LinearLayout act = new LinearLayout(this);
        act.setPadding(0, dp(10), 0, 0);
        TextView pause = tv(mapPaused ? "继续" : "暂停", 15, C_WHITE, true);
        pause.setGravity(Gravity.CENTER); pause.setBackground(bg(C_INK, 99)); pause.setPadding(dp(14), dp(14), dp(14), dp(14));
        pause.setOnClickListener(v -> { mapPaused = !mapPaused; showPage(PAGE_MAP); toast(mapPaused ? "已暂停（样品）" : "继续（样品）"); });
        LinearLayout.LayoutParams plp = new LinearLayout.LayoutParams(0, ViewGroup.LayoutParams.WRAP_CONTENT, 1.3f);
        plp.setMargins(0, 0, dp(8), 0);
        act.addView(pause, plp);
        TextView stop = tv("停止", 15, C_DANGER, true);
        stop.setGravity(Gravity.CENTER); stop.setBackground(bg(C_DANGER_BG, 99)); stop.setPadding(dp(14), dp(14), dp(14), dp(14));
        stop.setOnClickListener(v -> toast("停止（样品）"));
        act.addView(stop, new LinearLayout.LayoutParams(0, ViewGroup.LayoutParams.WRAP_CONTENT, 0.6f));
        pc.addView(act);
        b.addView(pc);

        b.addView(infoCard("▦", "当前扫描带 · 第 37 / 117 带", "X 418–482 · Z 200–264 · 64 × 8 横条"));
        b.addView(infoCard("◎", "Bot：mf-001 · 建造中", "位置 100, 64, -20 · 背包 27/36 · 每秒 4.8 块"));
        b.addView(infoCard("↻", "数据每 3 秒更新（本地增量）", "最近更新 14:32:05 · 服务端只上报进度 · 预览在本机绘制"));
    }

    private LinearLayout infoCard(String ico, String title, String sub) {
        LinearLayout c = card();
        c.setOrientation(LinearLayout.HORIZONTAL);
        c.setGravity(Gravity.CENTER_VERTICAL);
        c.setPadding(dp(14), dp(12), dp(14), dp(12));
        TextView i = tv(ico, 16, C_ACCENT, true);
        i.setGravity(Gravity.CENTER); i.setBackground(bg(C_ACCENT_SOFT, 30));
        c.addView(i, new LinearLayout.LayoutParams(dp(32), dp(32)));
        LinearLayout col = new LinearLayout(this); col.setOrientation(LinearLayout.VERTICAL); col.setPadding(dp(10), 0, 0, 0);
        col.addView(tv(title, 13, C_INK, true));
        col.addView(tv(sub, 11, C_MUTED, false));
        c.addView(col, new LinearLayout.LayoutParams(0, ViewGroup.LayoutParams.WRAP_CONTENT, 1));
        return c;
    }

    /** 自绘 2D 地图画预览：随机暖色像素 + 绿色扫描带框 + 黄色 Bot 点。 */
    private static class MosaicView extends View {
        private final Paint p = new Paint();

        MosaicView(Activity a) { super(a); }

        @Override protected void onDraw(Canvas canvas) {
            super.onDraw(canvas);
            int w = getWidth(), h = getHeight();
            p.setStyle(Paint.Style.FILL);
            int[] cols = {0xFF1d2938,0xFF23364e,0xFF2d4a69,0xFF3e5670,0xFF5b6f84,0xFF8aa0b8,0xFFc7d4e2,
                    0xFFe5d6c8,0xFFd4a88c,0xFFa9755f,0xFF6f4a42,0xFF3f2e30,0xFFdfe8ef,0xFFf0c9a0,
                    0xFFb33d3d,0xFFd16b6b,0xFF3c6e5c,0xFF7fb7a3,0xFF5d87c5,0xFF9bb6e8};
            int cell = Math.max(4, w / 46);
            long seed = 42;
            for (int y = 0; y < h; y += cell) {
                for (int x = 0; x < w; x += cell) {
                    seed = (seed * 9301 + 49297) % 233280;
                    p.setColor(cols[(int)(seed / 233280.0 * cols.length) % cols.length]);
                    canvas.drawRect(x, y, x + cell, y + cell, p);
                }
            }
            // 中间的暖色人物块
            for (int y = (int)(h*.26); y < (int)(h*.72); y += 14) for (int x = (int)(w*.3); x < (int)(w*.7); x += 14) {
                seed = (seed * 9301 + 49297) % 233280;
                p.setColor((seed % 2 == 0) ? 0xFFE6C5A5 : 0xFFD79B83);
                canvas.drawRect(x, y, x + 14, y + 14, p);
            }
            // 扫描带框
            p.setStyle(Paint.Style.STROKE); p.setStrokeWidth(3); p.setColor(0xFF7FB08A);
            canvas.drawRect(w*.18f, h*.22f, w*.18f + w*.38f, h*.22f + h*.22f, p);
            p.setStyle(Paint.Style.FILL);
            p.setColor(Color.argb(34, 127, 176, 138)); canvas.drawRect(w*.18f, h*.22f, w*.18f + w*.38f, h*.22f + h*.22f, p);
            // Bot 点
            p.setColor(0xFFFFB08C); canvas.drawCircle(w*.5f, h*.32f, 10, p);
            p.setColor(0xFFFFFFFF); canvas.drawCircle(w*.5f, h*.32f, 5, p);
        }
    }

    // ───────────────────────────── 通用组件 ─────────────────────────────

    private View buildBottomNav(int p) {
        LinearLayout nav = new LinearLayout(this);
        nav.setOrientation(LinearLayout.HORIZONTAL);
        nav.setGravity(Gravity.CENTER_VERTICAL);
        nav.setBackground(bg(0xFFFBF9F4, 28, C_BORDER, 1));
        nav.setElevation(dp(6));
        String[] labels = {"主页", "任务", "管理", "我的"};
        String[] icons = {"⌂", "▤", "◉", "◐"};
        int[] targets = {PAGE_HOME, PAGE_MAP, PAGE_MF, -1};
        for (int i = 0; i < 4; i++) {
            boolean on = (p == targets[i]) || (p == PAGE_MF && i == 2) || (p == PAGE_MAP && i == 1) || (p == PAGE_HOME && i == 0);
            LinearLayout item = new LinearLayout(this);
            item.setOrientation(LinearLayout.VERTICAL);
            item.setGravity(Gravity.CENTER);
            TextView ic = tv(icons[i], 18, on ? C_ACCENT : C_MUTED, on);
            ic.setGravity(Gravity.CENTER);
            if (on) { ic.setBackground(bg(C_ACCENT_SOFT, 15)); ic.setPadding(dp(13), dp(2), dp(13), dp(2)); }
            item.addView(ic);
            item.addView(tv(labels[i], 11, on ? C_ACCENT : C_MUTED, on));
            final int target = targets[i];
            item.setOnClickListener(v -> { if (target >= 0) showPage(target); else toast("我的（样品）"); });
            nav.addView(item, new LinearLayout.LayoutParams(0, ViewGroup.LayoutParams.MATCH_PARENT, 1));
        }
        return nav;
    }

    private TextView circleButton(String s) {
        TextView t = tv(s, 18, C_SEC, false);
        t.setGravity(Gravity.CENTER);
        t.setBackground(bg(C_ELEV, 99, C_BORDER, 1));
        t.setLayoutParams(new LinearLayout.LayoutParams(dp(40), dp(40)));
        t.setElevation(dp(1));
        return t;
    }

    private TextView backButton() {
        TextView t = circleButton("←");
        t.setOnClickListener(v -> showPage(page == PAGE_HOME ? PAGE_HOME : PAGE_HOME));
        return t;
    }

    private TextView tab(String s, boolean on) {
        TextView t = tv(s, 13, on ? C_WHITE : C_MUTED, on);
        t.setPadding(dp(18), dp(8), dp(18), dp(8));
        t.setBackground(bg(on ? C_INK : C_ELEV, 99, on ? 0 : C_BORDER, on ? 0 : 1));
        return t;
    }

    private TextView fchip(String s, boolean on) {
        TextView t = tv(s, 12, on ? C_ACCENT : C_MUTED, on);
        t.setPadding(dp(12), dp(6), dp(12), dp(6));
        t.setBackground(bg(on ? C_ACCENT_SOFT : C_ELEV, 99, on ? 0xFFE4B9A4 : C_BORDER, 1));
        LinearLayout.LayoutParams lp = new LinearLayout.LayoutParams(ViewGroup.LayoutParams.WRAP_CONTENT, ViewGroup.LayoutParams.WRAP_CONTENT);
        lp.setMargins(0, 0, dp(6), 0);
        t.setLayoutParams(lp);
        return t;
    }

    private TextView tv(String s, float sp, int color, boolean bold) {
        TextView t = new TextView(this);
        t.setText(s);
        t.setTextSize(TypedValue.COMPLEX_UNIT_SP, sp);
        t.setTextColor(color);
        if (bold) t.setTypeface(Typeface.create("sans-serif-medium", Typeface.NORMAL));
        t.setIncludeFontPadding(false);
        return t;
    }

    private View space(int dp) {
        View v = new View(this);
        v.setLayoutParams(new LinearLayout.LayoutParams(dp(dp), 1));
        return v;
    }

    private LinearLayout.LayoutParams weight() {
        return new LinearLayout.LayoutParams(0, ViewGroup.LayoutParams.WRAP_CONTENT, 1);
    }

    private void addSectionTitle(LinearLayout parent, String title, String link) {
        LinearLayout r = new LinearLayout(this);
        r.setGravity(Gravity.CENTER_VERTICAL);
        r.setPadding(dp(4), dp(8), dp(4), dp(6));
        r.addView(tv(title, 17, C_INK, true), new LinearLayout.LayoutParams(0, ViewGroup.LayoutParams.WRAP_CONTENT, 1));
        if (link != null) r.addView(tv(link, 12, C_ACCENT, false));
        parent.addView(r);
    }

    private GradientDrawable bg(int fill, int radiusDp) {
        GradientDrawable d = new GradientDrawable();
        d.setColor(fill);
        d.setCornerRadius(dp(radiusDp));
        return d;
    }

    private GradientDrawable bg(int fill, int radiusDp, int strokeColor, int strokeDp) {
        GradientDrawable d = bg(fill, radiusDp);
        if (strokeDp > 0) d.setStroke(dp(strokeDp), strokeColor);
        return d;
    }

    private int dp(int v) {
        return (int) (v * getResources().getDisplayMetrics().density + 0.5f);
    }

    private void toast(String s) {
        Toast.makeText(this, s, Toast.LENGTH_SHORT).show();
    }
}
