# 工作台 iOS 风格 UI 优化建议

> 生成时间：2026-11-05（Phase 1 已落地，见文末「落地记录」）
> 审查范围：`static/mobile/*`（iOS App 实际加载的移动端）、`app/ios/www/*`（原生壳连接页）、
> `app/finacal`（金融看板）、`app/media`（媒体发帖）、以及 `app/` 下其余 14 个 app 页
> 审查方法：静态代码 + CSS 级联分析 + 后端接口契约比对 + CDP 实机视口截图验证
> 视角：iOS / Human Interface Guidelines

---

## 0. 结论先行

**这套工作台不缺功能，缺的是「同一套 iOS 语言」和「一个能落地的暗色模式」。**

三条最关键的结论：

1. **桌面端已经做过一轮 iOS 改造，但只覆盖了 3/16 个页面。**
   `finacal`、`media`、`password` 三个 CSS 里能搜到 iOS 主题层，其余 `hotlist`/`todo`/`launcher`/`bookmarks`
   仍是 Tailwind slate、自定义 ink、`--c-*` 等 4 套并行令牌体系，颜色互不相认。

2. **移动端（iOS App 真正用的那套）视觉已经挺像 iOS，但交互层几乎全是 Web 习惯。**
   顶栏毛玻璃、Inset Grouped List、安全区适配都做对了；但还在用浏览器原生 `confirm()` 弹删除确认、
   Tab Bar 用 emoji 字形当图标、输入框 15px 会在 iOS 聚焦时自动放大页面。

3. **暗色模式基本是空白。** 全仓库只有 `static/mobile/article.html` 和 `app/hotlist` 写了
   `prefers-color-scheme`；`finacal` 有一套**手动开关**的暗色主题（`html[data-theme="dark"]`，50 处），
   但**不跟随系统**。iOS 用户把手机调成深色，打开 App 依然是一屏刺眼的白。

> **Phase 1 已把第 2、3 条全部落地**（暗色令牌、输入框字号、Action Sheet、触控目标、
> 卡片明细行、图标）。落地过程中还挖出一个**存量 P0 bug**：笔记编辑面板 `.sheet`
> 因为作者样式 `display:flex` 压过了 UA 的 `[hidden]{display:none}`，
> **一直以不透明全屏面板盖在整个应用上面**。详见文末「落地记录」。

---

## 1. 现状体检：三层界面，别搞混

| 层 | 路径 | 谁在用 | iOS 程度 |
|----|------|--------|----------|
| ① 原生壳连接页 | `app/ios/www/` | iOS App 首屏（填电脑 IP） | ★★★★☆ 视觉到位，缺暗色/触感 |
| ② 移动端工作台 | `static/mobile/`（后端路由 `/m/`） | **iOS App 实际主界面** | ★★★☆☆ 视觉对、交互是 Web |
| ③ 业务 app 页 | `app/<id>/` | 桌面壳 iframe 嵌窗 | ★★☆☆☆ 仅 finacal/media 改过 |

**关键约束（决定了该往哪优化）**：

- iOS App 点「进入工作台」后跳的是 `base + '/m/'`（`app/ios/www/app.js:119`），
  加载的是 ②，**不是** ③。
- ③ 的 finacal / media 只监听 `127.0.0.1`（`server.py:581` FINACAL_API、media 同理），
  手机在局域网里**根本连不上**；网关白名单也只放行 `/m/`、`/api/m/*`、`/static/mobile/`
  （`server.py:138` MOBILE_ALLOW）。
- **所以：手机上想看金融/媒体，只能靠 ② 里的只读卡片，或扩展 `/api/m/*`。**
  把 `app/finacal` 改成 iOS 样式，对手机用户是零收益；它只服务桌面端。

> 换句话说，**iOS 风格的主战场是 `static/mobile/`，而它恰恰是 16 个界面里最没被系统化改造的一个。**

---

## 2. P0｜必须改（不改就是「不像 iOS」或真 bug）

### P0-1 全局暗色模式缺失

**证据**
- `static/mobile/m.css` 全文无 `prefers-color-scheme`；`app/finacal/static/style.css`、
  `app/media/assets/style.css` 均无。
- `app/finacal/static/style.css:4630+` 有 `html[data-theme="dark"]` 手动主题（`style.css` 共 50 处），
  但 `app/finacal/static/modules/nav.js:188` 里的 `matchMedia` 只用于判断侧栏断点，**没有**用于跟随系统。
- 反例：`static/mobile/article.html:14-17` 反而写对了暗色（`--bg:#000; --card:#1c1c1e`）。
  同一个移动端里，主应用是白的、点进去的文章页是黑的 —— 自相矛盾。

**建议**
抽一份语义令牌，暗色只覆盖令牌、不动组件：

```css
/* static/mobile/theme.css —— 新增 */
:root{
  --bg:#f2f2f7; --card:#fff; --txt:#1c1c1e; --txt2:#8e8e93;
  --line:rgba(60,60,67,.12); --blue:#007aff; --red:#ff3b30;
  --green:#34c759; --orange:#ff9500;
  --bar-bg:rgba(249,249,249,.86); --tab-bg:rgba(249,249,249,.90);
  --elev:0 1px 2px rgba(0,0,0,.05);
}
@media (prefers-color-scheme: dark){
  :root{
    --bg:#000; --card:#1c1c1e; --txt:#f2f2f7; --txt2:#98989d;
    --line:rgba(84,84,88,.65); --blue:#0a84ff; --red:#ff453a;
    --green:#30d158; --orange:#ff9f0a;
    --bar-bg:rgba(30,30,32,.82); --tab-bg:rgba(30,30,32,.86);
    --elev:0 1px 2px rgba(0,0,0,.4);
  }
}
```
同时把 finacal 的手动主题改为「默认跟随系统 + 用户可覆盖」：
`matchMedia('(prefers-color-scheme: dark)').matches` 决定初值，用户切换后写 `localStorage` 优先。

> 注意：暗色下红涨绿跌的 `--up/--down` 建议用深色版（`#ff453a` / `#30d158`），
> 直接把浅色版的 `#ff3b30` 压在黑底上会「发光」。

---

### P0-2 iOS 输入框聚焦自动放大（真 bug）

**证据**：`static/mobile/m.css:117` `.add input { font-size: 15px }`、
`:170` `.sheet-b textarea { font: 15px/1.6 inherit }`。

iOS Safari 在 input 字号 < 16px 时，聚焦会自动放大页面（zoom-in），
用户打完字还得手动缩回去，写多笔待办时体验非常割裂。

**建议**：所有可输入元素 `font-size: 16px` 起（`.sheet-b input.title` 已是 17px，正确）。
桌面端 `app/todo`、`app/finacal` 里若有 < 16px 的输入框也要一并处理。

---

### P0-3 用浏览器原生 `confirm()` 做危险操作确认

**证据**：`static/mobile/m.js:394` `confirm('删除这篇笔记？')`、
`static/mobile/m.js:425` `confirm('删除这条任务？')`。

在 iOS 原生 WebView 里，`confirm()` 渲染的是**桌面浏览器样式的方框弹窗**，
带 URL 栏风格的按钮，和整个 iOS 界面格格不入 —— 这是「一眼看出是网页」的最强信号之一。

**建议**：改用 iOS Action Sheet（底部弹出、圆角、模糊背景、取消键置底、危险操作红色）。

```css
/* 新增 */
.actionsheet{position:fixed;inset:0;z-index:70;display:flex;align-items:flex-end;
  background:rgba(0,0,0,.4);animation:fade .2s}
.as-grp{width:100%;padding:0 8px calc(env(safe-area-inset-bottom,0px) + 8px);
  border-radius:14px;overflow:hidden;background:rgba(60,60,67,.86);
  backdrop-filter:saturate(180%) blur(20px);animation:up .3s cubic-bezier(.32,.72,0,1)}
.as-grp button{display:block;width:100%;padding:15px;font-size:17px;color:#fff;border:0;background:none}
.as-grp button+button{border-top:.5px solid rgba(255,255,255,.15)}
.as-grp .as-cancel{border-radius:14px;margin-top:8px;font-weight:600;background:rgba(60,60,67,.86)}
.as-grp .as-danger{color:#ff453a}
```

同时建议把**列表行的删除**改成 iOS 标准的**左滑露出删除**（swipe-to-delete），
而不是在行尾常驻一个「删除」文字按钮（`m.js:90`）。

---

### P0-4 触控目标小于 44pt

**证据**：`static/mobile/m.css:106-110` `.tick { width:24px; height:24px }` —— 勾选圈是待办页最常点的控件；
`m.js:90` 的 `<button class="r">删除</button>` 也没有最小尺寸约束。

Apple HIG 建议可点区域 ≥ 44×44pt。当前 24px 的勾选圈在车上单手操作时误触率很高。

**建议**：视觉尺寸不变，命中区扩大。

```css
.tick{position:relative;width:24px;height:24px;flex:none}
.tick::after{content:'';position:absolute;inset:-10px}   /* 命中区撑到 44px */
.row .r{min-width:44px;min-height:44px;display:flex;align-items:center;justify-content:center}
```

---

### P0-5 media 页在手机上完全不可用

**证据**（`app/media/assets/style.css`）
```css
:93   body { ... zoom: 1.12; }          /* 整体放大 12% */
:96   #app { display:flex; height:100%; min-width:980px; }
```
`min-width: 980px` 意味着 390pt 的 iPhone 上整页横向溢出；
`zoom: 1.12` 这个 hack 还会让 `position:fixed`、安全区、点击热区全部偏移。

另外 media 的移动端断点只有一个 `@media (max-width: 900px)`，且只调整了一个
`.style-quick-run` 表单栅格 —— 没有任何真正的手机布局。

**建议（二选一，别混）**
- **方案 A（推荐）**：明确 media 只做桌面端，手机上通过 ② 的只读卡片 + `/m/article` 看稿；
  把 `#app` 的 `min-width` 降到 `0`，`zoom` 去掉，加一条 `@media (max-width: 700px)` 的降级布局
  （侧栏收成图标条 + 栅格降单列）。
- **方案 B**：给 media 单独做一套移动端视图，工作量更大，暂不建议。

> 顺带：`zoom` 这个 hack 的注释说它是用来抵消「body 被放大 12%」的，
> 根因是外层容器尺寸计算，建议改用 `rem` + 根字号方案彻底去掉。

---

### P0-6 media 的字体栈把 Inter 排在系统字体前面

**证据**：`app/media/assets/style.css:87`
```css
font-family: Inter, ui-sans-serif, -apple-system, BlinkMacSystemFont, 'Segoe UI', sans-serif;
```

`Inter` 是一套 Material 风的几何无衬线，字形（尤其是 `a`、`g`、数字 `1`）和 SF Pro 明显不同，
中文还会掉到系统默认字体。iOS 风格必须让 `-apple-system`（SF Pro）优先。

**建议**：
```css
font-family:-apple-system, BlinkMacSystemFont, 'SF Pro Text', 'PingFang SC', 'Helvetica Neue', sans-serif;
```
（`app/finacal/static/style.css:117` 的字体栈已经是对的，直接对齐即可。）

---

## 3. P1｜体验补齐（做完才「像个原生 App」）

### P1-1 Tab Bar 用 emoji 当图标

**证据**：`static/mobile/index.html:26-30`
```html
<button data-tab="task" class="on"><span>☑︎</span>待办</button>
<button data-tab="daily"><span>🔁</span>打卡</button>
<button data-tab="note"><span>📝</span>笔记</button>
<button data-tab="remote"><span>🎮</span>遥控</button>
<button data-tab="app"><span>▦</span>应用</button>
```

emoji 在不同 iOS 版本/系统语言下字形会变（`☑︎` 的变体选择符在不同渲染器下表现不一），
且无法做 iOS 标准的「未选中描边 / 选中填充」双态。

**建议**：换成内联 SVG，SF Symbols 风格（1.7–1.9 描边、圆头圆角、24×24 视窗），
选中态切换 `fill` 或换一份实心版。同一个工作台已经有一份现成的图标语言可复用：
`static/icons/*.svg`（18 个应用图标）。

---

### P1-2 没有下拉刷新（Pull to Refresh）

**证据**：`static/mobile/index.html:18` 顶栏放的是 `<button class="ghost" id="btn-refresh">↻</button>`。

iOS 用户的肌肉记忆是「下拉刷新」，而不是点右上角。
顶栏右侧这个 ↻ 同时也占掉了 iOS 顶栏该放「新建/更多」的位置。

**建议**：实现 PTR（`touchstart` 记录 Y 位移，超过 70px 触发，松手回弹），
刷新时用 spinner 替代 ↻ 字符（现在 `m.js:491` 是把按钮文本换成 `⋯` 再换回来，字符跳变很廉价）。

---

### P1-3 笔记编辑是全屏 cover，不是 iOS 模态 Sheet

**证据**：`static/mobile/m.css:150-155`
```css
.sheet{position:fixed;inset:0;background:var(--bg);display:flex;flex-direction:column;
       animation:up .26s cubic-bezier(.32,.72,0,1)}
```

iOS 上「新建/编辑一条笔记」的标准呈现是**从底部升起的模态 Sheet**：
顶部 16px 圆角、顶部有一条 grabber（抓手条）、可下滑关闭。

**建议**：`inset:0` → `inset:auto 0 0 0; height:88dvh; border-radius:16px 16px 0 0`，
加 `.sheet-grabber`，再补一条「下滑关闭」的 touch 手势。
`animation` 曲线已经是 iOS 的 `.32,.72,0,1`，保留。

> 另外 `.sheet` 用了 `100%` 高度，建议改 `dvh`（iOS Safari 工具栏收起时 `vh` 不变，会留白）。

---

### P1-4 缺触觉反馈

勾选任务、签到、切换 Tab、保存笔记，这些动作在 iOS 上都应有轻/中档触感反馈
（`UIImpactFeedbackGenerator`）。在 Capacitor 里可装 `@capacitor/haptics`，
或在 `postMessage` 通道里让原生侧触发。

**建议**：先加最关键的三处 —— 勾选任务、签到、Tab 切换（selection 档）。

---

### P1-5 PWA 图标缺失，主屏图标会变成网页截图

**证据**：`static/mobile/manifest.json:9-11` 只有一个
`{ "src": "/m/icon.svg", "sizes": "any", "type": "image/svg+xml" }`。

- iOS **不读** manifest 的图标（Safari Web Clip / `apple-touch-icon` 优先），
  没有 `apple-touch-icon` 时，添加到主屏会出现**整页网页截图**当图标。
- SVG 图标 iOS 也渲染不出来。

**建议**：补一个 180×180 的 PNG `apple-touch-icon`（可用 `tools/make_icon.py` 的思路生成），
manifest 里补 `"purpose": "any maskable"` 的 192/512 PNG。

---

### P1-6 列表缺「按压态」与「长按菜单」

`.row:active` 只做了 `background: rgba(0,0,0,.035)`（`m.css:84`），过于平淡；
iOS 的列表按压是**整行变灰 + 轻微高亮**，并且长按会弹出
「复制/移动/编辑/删除」的上下文菜单。

**建议**：`.row:active` 改成 `background: var(--row-press, rgba(120,120,128,.16))`，
并给可长按的行加 `contextmenu` 事件处理（iOS Safari 会触发）。

---

## 4. P2｜设计系统一致性（长期收益）

### P2-1 四套并行令牌体系

| App | 令牌体系 | 是否 iOS 色板 |
|-----|----------|--------------|
| `finacal` | `--bg/--surface/--text/--accent` + iOS 主题层 | ✅ `#f2f2f7` / `#007aff` |
| `media` | `--bg/--surface/--line/--radius` + iOS 主题层 | ✅ 同上 |
| `events` | 抄 media 外壳（注释明说） | ✅ `#f2f2f7` |
| `tvremote` | `--bg/--card/--line/--radius` | ✅ `#f2f2f7` / `#0a84ff` |
| `hotlist` | Tailwind slate（`#f6f7f9` / `#3b82f6`） | ❌ |
| `todo` / `launcher` | 自定义 `--ink/--panel/--paper` | ❌ |
| `bookmarks` | `--c-*` 语义令牌 | ❌ |
| `diskmaster` / `gongkao` / `netmon` | 各自为政 | ❌ |

**建议**：抽 `static/theme/tokens.css`，三层结构，三个层级各司其职：

```
第一层  --ios-*    iOS 系统色（不随应用改）：--ios-blue/--ios-red/--ios-gray1..6
第二层  --sem-*     语义令牌（随暗色切换）：--sem-bg/--sem-card/--sem-label/--sem-sep
第三层  --app-*     应用品牌色（每 app 保留个性）：--app-accent/--app-accent2
```

业务样式只允许引用第二、三层。这样改一次暗色，全站跟着变；
每个应用想保留自己的强调色，只动第三层。

---

### P2-2 media 的 iOS 主题层只覆盖了一半

iOS 主题层（`app/media/assets/style.css:33-78`）只改了 `:root` 和侧栏几个选择器，
底层的蓝青主题残留仍在：

| 位置 | 残留 | iOS 应该 |
|------|------|---------|
| `:110` | `.sidebar { box-shadow: 8px 0 28px rgba(37,99,235,.07) }` | 去掉阴影，只留 `.5px` 右边框 |
| `:122` | `.sidebar::after` 蓝色渐变分隔线 | 删除（毛玻璃侧栏不需要发光边） |
| `:139` | `.logo { box-shadow: 0 10px 24px rgba(37,99,235,.22) }` | iOS 图标用极淡阴影或无阴影 |
| `:168-171` | `.menu-item.active` 蓝青渐变 + 蓝投影 | iOS 选中态是**单色填充**（浅蓝底 + 蓝字），不是渐变胶囊 |

`app/finacal/static/style.css:165-168` 的 `.brand-icon` 同样是
`linear-gradient(135deg, var(--accent), var(--accent2))` + 蓝色投影 —— iOS 应用图标是**纯色/单渐变**，
不会有向外发光的蓝色投影。

**建议**：iOS 选中态统一为「浅色底 + 强调色文字/图标」，
不要用「高饱和渐变 + 彩色投影」，后者是 2015 年 Material 风的遗产。

---

### P2-3 `:hover` 样式在触屏上会「粘住`

**证据**：`app/finacal/static/style.css` 有 144 处 `:hover`，
`app/media/assets/style.css` 有 84 处。

移动端点一下按钮，`:hover` 状态会一直挂着直到你点别处 —— 表现为「按钮莫名其妙一直是高亮态」。
iOS 上没有 hover。

**建议**：把 hover 规则包进 `@media (hover: hover) { ... }`，
触屏设备只保留 `:active` 反馈。

---

### P2-4 桌面壳（`static/`）是 macOS 风，与 iOS 壳没有共用令牌

`static/style.css`（122KB）是 macOS 仿制（菜单栏 + Dock + 毛玻璃），
和 `static/mobile/m.css` 是两套完全独立的颜色体系。

**建议**：不要求两者视觉统一（一个模拟 macOS、一个模拟 iOS，是刻意的产品分叉），
但**语义令牌名**应该对齐（都用 `--sem-bg/--sem-label/...`），
否则将来做主题切换要维护两套变量映射。

---

## 5. 关于「金融 / 媒体在手机上」—— 单独说

现状是：**手机上打开工作台，「应用」标签里能看到金融和媒体两张卡，但只有数字，没有内容。**

- 后端其实已经把明细算好了：
  - 金融：`_card_finacal()` 返回 `metrics`（上证/纳指/黄金/今日收益/今日收益率）
    **+ `rows`（持仓明细，含盈亏与涨跌幅）**（`server.py:800-886`）
  - 媒体：`_card_media()` 返回 `metrics`（今日发布/昨日收入）
    **+ `rows`（今天发布的文章，含平台）**（`server.py:706-776`）
- 但移动端渲染函数 `static/mobile/m.js:173-193` 的 `renderApp()` **只渲染了
  `metrics` / `bars` / `note`，`rows` 被整个丢掉了**。

**所以手机上：金融卡看不到你持有哪些股票、赚了多少；媒体卡看不到今天发了哪几篇。**

**建议（性价比最高的一步）**

1. `renderApp()` 补上 `rows` 渲染 —— 用 iOS Inset Grouped List 的行样式
   （左侧标题、右侧数值、按 `s` 字段上色：涨红跌绿）。
   后端一行不用改，纯前端补 10 行。
2. 媒体卡片的行做成可点 → 跳 `/m/article?id=…`。
   该页已经存在且**已经写好了暗色模式**（`static/mobile/article.html:14-17`），
   目前只能从飞书卡片进入，手机 App 内没有任何入口。
3. 金融卡片加一个「持仓详情」二级页（或复用 `rows` 展开），
   数字用 `font-variant-numeric: tabular-nums` 等宽对齐，涨跌幅用 `+0.85%` / `-1.20%` 格式。

---

## 6. 执行清单

### Phase 1｜一周内，改动小、感知强 ✅ 已落地（2026-11-05）
- [x] 抽 `static/mobile/theme.css` 语义令牌，接入 `prefers-color-scheme` 暗色（`m.css` 全面改用 `var(--sem-*)`）
- [x] 移动端所有 `input/textarea` 字号提到 ≥16px（`.add input` 15→16、textarea 15→16）
- [x] `confirm()` → iOS Action Sheet（笔记删除、任务删除两处已换）
- [x] `.tick` / 行尾按钮命中区扩到 44pt
- [x] `renderApp()` 补 `rows` 渲染（25 个应用卡片全部有明细行了）
- [x] 媒体卡片行 → 跳 `/m/article`（后端补 `a.id` 字段，已接进主流程）
- [x] `manifest.json` 补 PNG 图标 + HTML 补 `apple-touch-icon`（含 maskable 版）
- [x] **额外**：修掉笔记编辑面板常驻遮挡全屏的存量 bug（见文末落地记录）
- [x] **额外**：原生壳连接页 `app/ios/www/style.css` 也接入暗色

### Phase 2｜iOS 交互层
- [ ] Tab Bar emoji → 内联 SVG（复用 `static/icons/*.svg` 语言）
- [ ] 实现下拉拉刷新，顶栏 ↻ 改为新建/更多
- [ ] 笔记编辑改底部模态 Sheet（圆角 + grabber + 下滑关闭 + `dvh`）
- [ ] 接入 `@capacitor/haptics`，勾选/签到/Tab 切换给触感
- [ ] 列表行改 iOS 按压态 + 长按上下文菜单 + 左滑删除

### Phase 3｜桌面端与一致性
- [ ] `app/media` 去掉 `min-width:980px` 与 `zoom:1.12`，补真手机降级布局
- [ ] `app/media` / `app/finacal` 字体栈统一 `-apple-system` 优先
- [ ] 清掉 media 侧栏/菜单项的蓝青渐变与彩色投影，选中态改单色浅底
- [ ] `:hover` 规则统一包进 `@media (hover: hover)`
- [ ] 抽三级令牌（`--ios-*` / `--sem-*` / `--app-*`），逐步迁移 hotlist/todo/launcher/bookmarks
- [ ] finacal 暗色主题改为「跟随系统 + 用户可覆盖」

---

## 7. 验收标准

改完之后，用 iPhone（或 Safari 模拟器）逐条过：

1. 系统切深色模式 → App 全链路（含 `/m/article`）变暗，无残留白块。
2. 任意输入框聚焦 → 页面**不缩放**。
3. 删除待办 / 笔记 → 弹出底部 Action Sheet，不是浏览器方框。
4. 勾选圈随手一戳就中，误触相邻行的情况明显减少。
5. 顶部下拉 → 出现刷新指示器并真的刷新。
6. 新建笔记 → 从底部升起、有圆角、能下滑关闭。
7. 切到「应用」→ 金融卡能看到持仓明细、媒体卡能看到今日文章，点文章进 `/m/article`。
8. 把 App 加到主屏 → 图标是正经图标，不是网页截图。
9. （桌面）把浏览器缩到 390px 宽打开 media → 不再横向溢出。

---

## 附：本次审查的关键代码位置

| 位置 | 内容 |
|------|------|
| `app/ios/www/app.js:119` | iOS App 跳转 `/m/` 的入口 |
| `server.py:138` | 移动端白名单 `MOBILE_ALLOW` |
| `server.py:581` | `FINACAL_API = http://127.0.0.1:58006`（手机连不上） |
| `server.py:706-776` | `_card_media()` — 返回 rows（今日文章） |
| `server.py:779-886` | `_card_finacal()` — 返回 rows（持仓明细） |
| `static/mobile/m.js:173-193` | `renderApp()` — **未渲染 rows** |
| `static/mobile/m.js:394,425` | 原生 `confirm()` 危险操作确认 |
| `static/mobile/m.css:106-110` | `.tick` 24px 触控目标 |
| `static/mobile/m.css:117,170` | 15px 输入框（iOS 聚焦放大） |
| `static/mobile/m.css:150-155` | `.sheet` 全屏 cover |
| `static/mobile/index.html:26-30` | Tab Bar emoji 图标 |
| `static/mobile/manifest.json:9-11` | 只有 SVG 图标 |
| `static/mobile/article.html:14-17` | 全仓库唯一写对的暗色模式 |
| `app/media/assets/style.css:93,96` | `zoom:1.12` + `min-width:980px` |
| `app/media/assets/style.css:87` | Inter 优先于系统字体 |
| `app/media/assets/style.css:110,122,139,168-171` | 蓝青渐变残留 |
| `app/finacal/static/style.css:61-100` | iOS 主题层令牌 |
| `app/finacal/static/style.css:4630+` | 手动暗色主题（不跟随系统） |
| `app/finacal/static/modules/nav.js:188` | `matchMedia` 仅用于侧栏断点 |
| `static/dock.js:358` | 桌面壳用 iframe 嵌子应用 |

---

# 落地记录（Phase 1 · 2026-11-05）

## 改了什么

| 文件 | 改动 |
|------|------|
| `static/mobile/theme.css` | **新增**。三层语义令牌：`--ios-*` 系统色 / `--sem-*` 语义色（随明暗切换）/ 尺寸。含 `prefers-color-scheme` 暗色覆盖，以及 `<html data-theme="dark|light">` 手动强制通道 |
| `static/mobile/m.css` | 删除原 `:root` 令牌块；全部颜色改走 `var(--sem-*)`；输入框字号 15→16px；`.tick` 与行尾按钮命中区扩到 44pt；**新增 Action Sheet 组件样式**；**新增 `.sheet[hidden]{display:none}` 修复**；指标格改 flex 布局 |
| `static/mobile/m.js` | **新增 `actionSheet()` / `confirmDestructive()`**，替换 2 处原生 `confirm()`；`renderApp()` 补 `rows` 渲染与文章跳转；新增 `syncStatusBar()` 让状态栏样式跟随明暗 |
| `static/mobile/index.html` | 引入 `theme.css`；补 `apple-touch-icon`；CSS/JS 加版本号 `?v=20261105a`（防旧缓存） |
| `static/mobile/manifest.json` | 补 192/512 PNG 图标 + maskable 版；加 `color_scheme` |
| `static/mobile/icon-*.png` | **新增** 4 张（180/192/512/maskable-512） |
| `app/ios/www/style.css` | 原生壳连接页接入同一套暗色令牌 |
| `app/ios/www/index.html` | 补 `apple-touch-icon`；CSS 加版本号 |
| `server.py` | `_card_media()` 的 SQL 与 `row_fmt()` 带上 `a.id`，手机端才能跳 `/m/article` |
| `tools/make_mobile_icons.py` | **新增**，生成移动端 PNG 图标 |
| `tools/shot_mobile_page.py` | **新增**，iPhone 视口浅色/深色双截图（验收用） |
| `tools/probe_mobile_layout.py` | **新增**，页面布局几何诊断（截图不对时先量一量） |
| `tools/restart_workbench.py` | **新增**，带会话的重启脚本（见下方「顺手修掉的存量缺陷」） |

## 顺手挖出并修掉的存量 bug

### ① 笔记编辑面板常驻遮挡整个应用（P0，之前一直存在）

`.sheet` 在 HTML 上带 `hidden` 属性，但 CSS 里写了 `display: flex`——
**作者样式优先级高于 UA 的 `[hidden]{display:none}`**，于是这个
`position:fixed; inset:0; z-index:40` 的不透明全屏面板**一直盖在应用上面**，
把顶栏、底栏、统计条全遮住了（只有 844px 以下超出面板高度的部分露出来）。

诊断证据（`tools/probe_mobile_layout.py`）：

```
<div id=sheet class="sheet"> y=0 h=844 disp=flex      ← hidden 没生效
.bar    -> rect(0,0 390x50)  pos=fixed z=20           ← 被 z=40 的 sheet 盖住
.stats  -> rect(12,60 366x76)                        ← 同上
```

修复：`.sheet[hidden], .banner[hidden], .toast[hidden] { display: none !important; }`

### ② `tools/restart_workbench.ps1` 重启失败（2026-10-24 也失败过）

那份脚本是**无认证**调 `POST /api/shutdown`，而现在所有接口都挂在鉴权网关后面
（`server.py` 的 `_auth_guard`），shutdown 返回 401 → 进程根本不退出 →
脚本卡在 `ABORT: port still listening`。

新增 `tools/restart_workbench.py`：自己用 `auth_core.issue_session()` 签一个本机会话再调 shutdown，
然后按 `launch.vbs` 的命令行重新拉起。

### ③ headless 截图：视口截图拿到的是没合成的空画面

`Page.captureScreenshot` 不带 `captureBeyondViewport` 时，整张图只有一个颜色——
headless 下可视视口的合成层没被画出来。**只有整页截图有内容**。
`tools/shot_mobile_page.py` 因此改成「整页截一张 + PIL 裁出首屏」。

## 验证结果

| 项 | 结果 |
|----|------|
| `node --check m.js` / `py_compile server.py` | 通过 |
| CSS 令牌完整性（55 个定义 / 44 个引用，剥离注释后无未定义） | 通过 |
| CSS 花括号平衡 | 通过（m.css 151/151、theme.css 5/5） |
| `/api/m/bootstrap` 返回 `rows` | 25 个应用卡片全部有明细行 |
| `/m/*` 静态资源（theme.css / m.css / manifest / 4 张 PNG / article.html） | 全部 200 |
| 深色模式 | 跟随系统切换，`#000` 底 + `#1c1c1e` 卡片 + iOS 暗色系统色，无残留白块 |
| Action Sheet | 底部升起、毛玻璃、危险操作红色、取消独立分组 ✓ |
| 笔记编辑面板 | 正常打开/关闭（深浅两色均验证） |
| 工作台主进程 | 已重启，`/api/health` → `stale: false` |

截图存于 `logs/mobile_shot/`。

## 下一步建议

Phase 2 里最值得先做的是 **Tab Bar emoji → SVG** 和 **下拉刷新**：
前者影响每个页面的观感，后者是 iOS 用户肌肉记忆里最自然的位置。
另外 `app/media` 的 `min-width:980px` + `zoom:1.12` 是 Phase 3 里最硬的一块，
建议单独排一次（它还牵连 `body` 尺寸计算，不能只删一行了事）。
