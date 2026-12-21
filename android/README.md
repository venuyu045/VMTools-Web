# VMTools 安卓 APP · 初版样品（2026-12-21）

> 同仓分支 `vmtools-app-preview-20261221`（代码仓库 `vmtools-next/` 内 `android/` 目录）。
> **这是静态 UI 样品**：三屏（主页 / MF Bot 管理 / 地图画建造）+ 本地可点的切换；数据写死为示意，不接后端。
> 目标：给用户「明天早上看样品」——看布局、看配色、看交互感觉。

## 怎么打开

- APK：`/workspace/VMTools-Web/_work/android_app_discussion_2026-12-21/样品/VMTools-Android-0.1.0-preview.apk`
  （应用名「VMTools 样品」，包名 `com.vmtools.app`，versionName `0.1.0-preview`，minSdk 26 / targetSdk 34，debug 签名）。
- 三屏预览图：`/workspace/VMTools-Web/_work/android_app_discussion_2026-12-21/prototype/00-三屏总览.png`
  （单屏：01-主页.png / 02-mfbot管理.png / 03-地图画建造.png）。
- 编译：`cd android && JAVA_HOME=/opt/jdk ANDROID_HOME=/opt/android-sdk /opt/gradle-8.2/bin/gradle --no-daemon assembleDebug`
  → `android/app/build/outputs/apk/debug/app-debug.apk`。

## 已实现的三屏（全部纯 Java + 原生 View，无第三方依赖）

| 屏 | 能点/能看什么 |
|---|---|
| **主页** | 蓝色（已改网站配色：陶土橙）hero 卡：老王白丝 63.3% / 466,691 / 737,452 / 4.8 块/s；三格统计；四个快捷入口（点 MF Bot 管理 / 地图画建造 可切屏）；最近活动；底部 4 Tab |
| **MF Bot 管理** | MF 管理 / MCC 管理 tab；搜索框；全部/在线/离线/异常 筛选（静态）；4 张 Bot 卡（mf-001 在线、mf-003 在线、mf-002 离线、mf-006 异常）；「查看」→ 地图画建造；「＋ 新建 MF 实例」 |
| **地图画建造** | 2D 本地预览（自绘 MosaicView：像素画 + 绿色扫描带框 + 橙色 Bot 点）；63.3% 进度条；已校验 / 扫描带 37/117 / mf-001 在线；**「暂停」可点，点完变「继续」**（本地演示态）；停止；3 张信息卡 |

底部 4 Tab：主页 / 任务 / 管理 / 我的 —— 可切屏：主页→主页，任务→地图画建造，管理→MF Bot 管理，我的→Toast。

**已知限制**：初版样品纯前端演示、不接后端，所有数字写死（取自 12-20 真任务 4d66828fc4e7「老王白丝」的进度数字）；没有登录、没有网络请求；
无真机/模拟器验证（本机无 Android 模拟器）——只验证了 Gradle 编译通过、aapt 包信息、apksigner v2 通过。
**正式版** 仍按已定：Kotlin + Jetpack Compose + 接 vmtools-next API（此样品只是 App UI 层的第一张图）。

## 工程设计（样品范围）

```
android/
├── settings.gradle / build.gradle / gradle.properties
└── app/
    ├── build.gradle                     # AGP 8.1.4, compileSdk34, minSdk26, Java17
    └── src/main/
        ├── AndroidManifest.xml           # 单 Activity，竖屏，应用名 VMTools 样品
        ├── java/com/vmtools/app/MainActivity.java   # 全部 UI（约 600 行，三屏 + 底部导航 + 自绘 MosaicView）
        └── res/values/{colors,themes,strings}.xml   # 配色 = 网站 variables.css 亮色主题
```

- 颜色 token 对齐网站 `frontend/src/styles/variables.css`：`--bg-page #ECE9E0` / `--bg-card #F5F3EC` / `--accent #D97757` / `--success #4A7C59` / `--danger #C0453A`（亮色）。
- 形状仍按 Material 3 的圆角语言（24–30dp 大圆角、pill 按钮）。
- 没有引入第三方库（无 AndroidX）→ 离线可编译；正式版再加 Compose。
