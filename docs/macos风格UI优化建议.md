# 工作台 macOS 风格 UI 优化建议

> 生成时间：2026-11-05
> 审查范围：桌面壳 `static/`（macOS 仿制外壳）+ iframe 内的应用页面
> `app/finacal`（金融看板）、`app/media`（媒体发帖）、其余 `app/*` 页面
> 审查方法：真实渲染截图（CDP + iPhone/桌面视口）+ computed style 实测 + 后端契约比对
> 参照：macOS Sonoma / Sequoia（Human Interface Guidelines / AppKit）
> 配套文档：移动端（iOS）路线见 `docs/ios风格UI优化建议.md`

---

## 0. 结论先行

**桌面壳本身已经很像 macOS 了，问题全出在 iframe 里的应用页面。**

1. **壳是 macOS，内容是 Web。**
   壳有完整的 macOS 语言：交通灯、10px 圆角窗口、36px 渐变标题栏、毛玻璃菜单栏与 Dock、
   Launchpad。但窗口里的应用页各自硬编码了一套颜色与控件尺寸 —— 按钮 40~48px 高、
   侧栏行 46px、页面 hero 大标题 44px、圆角 10~18px 的 iOS 卡片。
   **两边放在一起，「壳是 macOS、内容是网页」的割裂感非常明显。**

2. **根因是架构性的：CSS 变量跨 iframe 不继承。**
   应用页跑在独立端口的 Flask 服务里（finacal :58006 / media :58005…），
   以 iframe 嵌进壳 —— 壳改令牌，iframe 里不会跟着变。
   所以每个应用只能各自硬编码，于是出现了
   **`#3478f6`（壳）/ `#007aff`（finacal）/ `#2563eb`（media）三种蓝并存**。

3. **还有两个硬伤在 media 页**：`body { zoom: 1.12 }` 这个「把网页放大」的 hack，
   和配套的 `#app { min-width: 980px }`。前者让 `position:fixed` / `100vh` 全部算错，
   后者让窗口一窄就横向溢出。

**Phase M1 已把令牌层、媒体页、金融页全部改造完毕**（见文末落地记录）。

---

## 1. 架构问题：令牌层怎么统一

### 1.1 为什么不能直接复用壳的 `--wb-*`

应用页是独立文档，CSS 自定义属性不跨文档继承。
`static/style.css` 里定义得很好的 `--wb-panel` / `--wb-text` / `--wb-accent`，
在 iframe 里一个都读不到。

### 1.2 本仓库的既有做法（以及它的代价）

`app/events/assets/style.css` 的注释写得很清楚：

> 与媒体中心（app/media）同一套外壳：--bg / --line / --text / --radius /
> --shell-sidebar-w **全部照抄**

也就是**手工复制**。代价是：改一次要改 N 份，改漏一份就漂移。
实测已经是 5 套并行体系（Tailwind slate / `--ink` / `--c-*` / `--shell-*` / iOS 主题层）。

### 1.3 本次采用：一份真源 + 自动同步

```
static/theme/macos.css          ← 唯一真源（令牌 + 控件规格 + 通用控件类）
        │
        │  tools/sync_macos_theme.py
        ▼
app/finacal/static/macos.css    app/media/assets/macos.css   app/events/assets/macos.css
app/todo/macos.css              app/hotlist/macos.css        … 共 15 个应用
```

- 同步脚本：`python tools/sync_macos_theme.py`
- 漂移校验：`python tools/sync_macos_theme.py --check`（有漂移退出码 1，可挂 CI）
- 各应用在 `macos.css` 之后加载自己的 `style.css`，
  用 `var(--mac-*, 兜底值)` 把 macOS 令牌接到页面原有的 `--*` 变量上 ——
  **页面里几千处引用一行不用改，配色已经统一。**

### 1.4 令牌分三层

| 层 | 前缀 | 内容 | 谁可以改 |
|----|------|------|----------|
| iOS/macOS 系统色 | `--ios-*` / `--mac-accent` 等 | 强调色、状态色 | 全局一次 |
| 语义色 | `--sem-*` / `--mac-text` / `--mac-sep` … | 背景/文字/分隔线/材质，**随明暗切换** | 全局一次 |
| 控件规格 | `--mac-btn-h` / `--mac-side-item-h` … | AppKit 尺寸常量 | 全局一次 |

---

## 2. 控件规格对照（这是「像不像 macOS」的关键）

之前应用页沿用的是 Web 尺寸，macOS 控件明显小一号：

| 控件 | 改造前 | macOS 规格 | 依据 |
|------|--------|-----------|------|
| 按钮高度 | 40~48px | **22px** | AppKit push button |
| 按钮圆角 | 8~12px | **6px** | macOS Big Sur+ 控件圆角 |
| 按钮字号 | 14~15px | **13px** | AppKit 基准字号 |
| 侧栏行高 | 46px | **28px** | macOS 侧栏行 |
| 侧栏字号 | 15.5px / 600 | **13px / 500** | macOS 侧栏字 |
| 侧栏图标 | 21px | **16px** | SF Symbols 在 13px 文本下的常规尺寸 |
| 输入框高度 | 32~40px | **24px** | macOS search field |
| 段控高度 | ~40px | **24px** | NSSegmentedControl |
| 工具栏高度 | 60~68px | **52px** | macOS unified toolbar |
| 页面标题 | 26~44px | **20px** | macOS 窗口内没有 hero 大标题 |
| 卡片圆角 | 14~18px | **8px** | macOS 卡片是「薄纸」不是「浮起来」 |

> macOS 应用**比 Web 应用更紧凑**，这也是去掉 `zoom: 1.12` 之后观感反而变对的原因。

---

## 3. 各应用现状与优先级

| 应用 | 现状 | 优先级 | 说明 |
|------|------|--------|------|
| `finacal` 金融看板 | 已有侧栏 + 顶栏结构，但规格是 Web 尺寸 | **高** | ✅ Phase M1 已改造 |
| `media` 媒体发帖 | 有 `zoom` hack + `min-width` 硬伤 + 渐变选中态 | **高** | ✅ Phase M1 已改造 |
| `events` 重要事件 | 抄 media 外壳，同一套问题 | 中 | 待接入令牌层 |
| `tvremote` 电视遥控 | 令牌已是 iOS 色板 | 中 | 待接入 + 控件规格 |
| `todo` 待办 | 自定义 `--ink` 体系 | 中 | 待接入 + 控件规格 |
| `launcher` 启动器 | 自定义 `--ink` 体系 | 中 | 待接入 + 控件规格 |
| `bookmarks` 收藏夹 | `--c-*` 体系 | 中 | 待接入 + 控件规格 |
| `hotlist` 热榜 | Tailwind slate 色板 | 低 | 待接入 |
| `diskmaster` / `gongkao` / `netmon` / `password` / `scheduler` / `datahub` / `agent` | 各自为政 | 低 | 待接入 |

> 令牌文件已经分发到这 15 个应用，接入只是「加一行 `<link>` + 把 `--*` 变量改成 `var(--mac-*, 兜底)`」。

---

## 4. 还没做完的（Phase M2/M3）

### M2｜组件层
- [ ] 其余 13 个应用接入令牌层（`--*` → `var(--mac-*, 兜底)`）
- [ ] 全站 `:hover` 包进 `@media (hover: hover)`（finacal 144 处 / media 84 处，触屏上会「粘住」）
- [ ] 字体栈统一 `-apple-system` 优先（media 原来把 Inter 排在最前）
- [ ] 表格表头统一次要文字色 + hairline 分隔（macOS 表格语法）
- [ ] 去掉各页面的彩色外发光（`box-shadow: 0 8px 18px rgba(37,99,235,.18)` 这类）

### M3｜结构性
- [ ] **内联 style 清理**：finacal 有 ~60 个按钮把样式写在 `style=` 里，
      优先级高于 CSS 规则，是「样式改不动」的根因。本次的收敛靠 `!important` 压过去，
      长期应该把样式搬进 CSS 类
- [ ] 应用页侧栏与窗口标题栏**材质连成一体**（macOS Big Sur+ 统一工具栏：
      侧栏材质延伸到标题栏下方）。当前 iframe 拿不到壳的标题栏，需要壳与页面之间约定高度
- [ ] 滚动条改成 macOS 的 overlay 滚动条（细、滚动时才出现）
- [ ] 键盘可达性：`Tab` 焦点环、快捷键（`Cmd+F` 搜索等）

---

## 5. 落地记录（Phase M1 · 2026-11-05）

### 改了什么

| 文件 | 改动 |
|------|------|
| `static/theme/macos.css` | **新增**。macOS 令牌真源：三层令牌 + 暗色覆盖 + 通用控件类（`.mac-toolbar` / `.mac-sidebar` / `.mac-side-item` / `.mac-btn` / `.mac-segment` / `.mac-field`） |
| `tools/sync_macos_theme.py` | **新增**。分发 + 漂移校验（`--check`） |
| `tools/append_css.py` | **新增**。UTF-8 无 BOM 追加 CSS（PowerShell 的 `Add-Content` 会在文件中间塞 BOM） |
| `app/finacal/static/style.css` | 令牌层改用 macOS 别名；**追加 macOS 组件层**（侧栏/工具栏/段控/按钮/卡片）；追加按钮收敛补遗 |
| `app/finacal/index.html` | 引入 `macos.css`；CSS 版本号升到 `20261105a` |
| `app/media/assets/style.css` | 令牌层改用 macOS 别名；**去掉 `zoom:1.12` 与 `min-width:980px`**；字体栈换系统字体；追加 macOS 组件层 + 两批补遗 |
| `app/media/index.html` | 引入 `macos.css`；CSS 版本号升到 `20261105a` |
| `app/*/macos.css` × 15 | 由同步脚本生成（带「自动生成，请勿编辑」横幅） |

### 关键取舍

- **没有动桌面壳的 `static/style.css`。** 壳的 macOS 观感是已经成立的，
  改它的 `--wb-accent` 会波及菜单栏/Dock/小组件。做法是让**应用向壳看齐**：
  令牌取值一律取壳里已有的 `--wb-*` 值（`--wb-panel:#fff`、`--wb-text:#1d1d1f`、
  `--wb-text-2:#6e6e73`、`--wb-accent:#3478f6` …），不是反过来。
- **红涨绿跌保留。** A 股惯例不跟 macOS 系统色走，`--up`/`--down` 单独定义。
- **交通灯不需要在应用页让位。** 交通灯在壳的 `.win-titlebar`（iframe 上方一条独立标题栏），
  应用页从它下面开始 —— 最初给 media 侧栏留了 36px 避让区，实测后发现是错的，已撤掉。
- **强调色沿用壳的 `#3478f6`**（macOS 系统蓝是 `#007AFF`，两者只差一点点色相）。
  想换成系统蓝只改 `static/theme/macos.css` 一处 + 跑一次同步。

### 顺手修掉的既有缺陷

| 缺陷 | 位置 | 修法 |
|------|------|------|
| 媒体页靠 `zoom:1.12` 放大界面 | `app/media/assets/style.css` body | 去掉 zoom，改用真实的 13px 基准字号；去掉配套的 `min-width:980px` |
| 表格数字列折行 | `.opl-c` 63px 列放不下 `¥0.02(10-11)` | `white-space:nowrap` + 收入列加宽到 `minmax(92px,1.5fr)` + `text-overflow:ellipsis` 兜底 |
| 侧栏选中态是蓝紫渐变 + 蓝色外发光 | `.menu-item.active` | 纯强调色实心胶囊（macOS Finder/设置 同款） |
| 金融页内联按钮压不动 | ~60 个按钮把样式写在 `style=` | macOS 组件层用 `!important` 收敛到 22px/6px；长期应把样式搬进 CSS 类 |
| 字体栈 Inter 优先 | media body | `-apple-system` 优先 + 苹方 |

### 验证

| 项 | 结果 |
|----|------|
| `sync_macos_theme.py --check` | 15 个应用全部一致 |
| CSS 花括号平衡 / BOM | finacal 1760/1760、media 1547/1547，无 BOM |
| `macos.css` 可访问 | `:58006/static/macos.css` 200、`:58005/assets/macos.css` 200 |
| computed style 实测（media） | 侧栏项 h=28 / 13px / 500 / r6；按钮 h=22 / 13px / 500 / r6；选中态 `rgb(52,120,246)` 纯色；标题 20px/600；卡片 r8 |
| 桌面壳回归 | 首页截图与改造前一致（壁纸/菜单栏/Dock/Launchpad/毛玻璃小组件完好） |
| 截图 | `logs/mac_shot/`（before-*/after-*） |

---

## 6. 验收标准

1. 把窗口宽度从 1440 拖到 900，两个页面的侧栏、表格、卡片都不横向溢出、不出现滚动条
2. 金融页点「生成预测」「预测逻辑」「数据字段」—— 三个按钮高度一致（22px）、圆角一致（6px），
   且「生成预测」明显是主按钮（实心），另两个是次要按钮
3. 媒体页各平台表格里 `¥0.02(10-11)` 完整显示在一行，且不压到右侧刷新按钮
4. 侧栏选中项是**纯色**胶囊，没有渐变、没有外发光
5. 桌面壳首页与改造前逐像素一致（不能因为应用页改造而影响壳）
6. `python tools/sync_macos_theme.py --check` 退出码 0

---

## 7. Dock 快捷方式管理（2026-11-06）

### 问题

Dock 已经塞了 **33 个图标**（含内建「程序坞」「设置」+ 31 个应用），一屏放不下，
找常用应用全靠横向拖动。macOS 的解法不是加抽屉，而是**右键 Dock 图标 →
「从程序坞移除」**：应用本体不动，只是从 Dock 里撤掉。

### 做了什么

| 位置 | 改动 |
|------|------|
| `static/dock.js` | 新增 Dock 隐藏态（`DOCK_HIDDEN_KEY` / `dockHiddenIds` / `toggleDockHidden` / `restoreAllDockItems` / `dockMenuExtra`）；`renderDock()` 过滤隐藏项；`showContextMenu()` 支持 `extra` / `onlyExtra` / `after` / `anchor` |
| `static/dock.js` | Dock 图标右键 → 菜单追加「从程序坞移除」；Launchpad 图标右键 → 「添加到程序坞」/「从程序坞移除」；Dock 空白处右键 → 「恢复已移除的快捷方式（N）」 |
| `static/dock.js` | Dock 内的右键菜单一律向上弹（`anchor:'dock'`），贴 Dock 上沿 6px，不再被 Dock 压住或溢出屏幕底边 |
| `system/setting/setting_api.py` | `UI_PREF_KEYS` 白名单加 `wb_dock_hidden`（后端是键白名单，不加则不落盘） |
| `tools/verify_dock_hide.py` | **新增**。端到端验收脚本（真实右键事件 → 移除/加回/批量恢复 → 后端持久化校验 → 复原不留痕） |

### 交互约定

- **三个入口都能改**：Dock 图标右键（移除）、Launchpad 图标右键（加回/移除）、
  Dock 空白处右键（一键批量恢复）。
- **只隐藏 Dock 入口**：被移除的应用照样在 Launchpad 里、桌面卡片照旧、设置里的启停管理不受影响。
- **状态跨浏览器一致**：权威副本在后端 `data/setting/ui.json`（`uiPrefSet`），
  localStorage 只是本地缓存 —— Chrome ↔ Edge、`--app` 窗口 ↔ 普通标签页看到的是同一套。
- **可逆**：移除后有 toast 提示「已从程序坞移除，可从程序坞面板加回」。

### 验证

| 项 | 结果 |
|----|------|
| `python tools/verify_dock_hide.py` | 全部通过（Dock 33→32→33、后端落盘、Launchpad 加回、空白处批量恢复、重载后一致） |
| JS 运行时异常 | 无 |
| 截图 | `logs/mac_shot/dock-hide-0{1,2,3}-*.png` |

### 已知小瑕疵（既有，与本次改动无关）

6 个「即将上线」应用（`agent` / `crossborder` / `datahub` / `ingest` / `ops` / `scheduler`）
在 `static/icons/` 里没有 SVG 图标，走 `.svg → .png → emoji` 三级兜底后落到 emoji，
控制台因此有 12 条 404。视觉上正常（显示应用自带 emoji），只是控制台噪音。

---

## 8. 设置窗口 · macOS 系统设置质感（2026-11-06）

### 问题

「设置」原本是壳自己渲染的一个窗口（`static/dock.js` 的 `openSettingsWindow()` + `static/style.css`），
但配色跟着**桌面主题**走：冷调主题下画布是 `#fbfdff`、侧栏 `#eef4fb`、分组块 `#edf3fa`，
整页带一层蓝调，和 macOS 系统设置那种「白纸 + 浅灰卡」的质感差得很远。
模型配置页（下钻面板）还有真排版问题：字段区 `auto-fit` 网格列宽不定，
「默认模型」下拉实测**顶出单元格右缘 13px**（`.cc-facts` scrollWidth 648 > clientWidth 635）。

### 改了什么

| 位置 | 改动 |
|------|------|
| `static/style.css` | 新增「设置窗口 · macOS 系统设置质感」整段（文件末尾）。作用域限定 `.settings-window`：画布纯白 `#fff`、侧栏 `#ececec`、分组卡 `#f6f6f6`、强调色改 macOS 系统蓝 `#0a84ff`，冷调 / 暖阳主题的蓝调暖调在设置窗口内被抹平成中性白。深色主题不受影响（纯白刺眼） |
| `static/style.css` | 内容区顶部加「返回 / 前进」胶囊 + 页面标题（macOS Ventura 同款）；搜索框加放大镜图标 |
| `static/style.css` | 模型配置字段区改成固定两列网格（`60px 标签 + 1fr 值`），长文本「模型说明」占满整行；下拉填满单元格 |
| `static/dock.js` | `ccProvDetail()` 的字段区结构改版（k/v 直接进网格 + 整行字段）；测速明细行改成「模型名 + 说明小字」两行（macOS 标题 + 副标题） |
| `static/dock.js` | 页面跳转加历史栈（`setHist` / `setFwd` + `setGo` / `setBack` / `setForward`），侧栏换页可原路返回 |
| `static/dock.js` | 分组标题从重复的「模型配置」改成「渠道」（页首 H1 已经是「模型配置」） |
| `tools/append_css.py` | 修掉 CRLF 被吞的缺陷（读文件时 `newline=""`，不再走通用换行） |
| `tools/shot_settings.py` | **新增**。设置窗口渲染 + 排版实测（底色 / 溢出 / 标签列对齐 / 返回前进自测） |

### 关键取舍

- **只动设置窗口，桌面壳一律不碰。** 所有新规则都带 `.settings-window` 前缀，
  壁纸、程序坞、菜单栏、桌面卡片完全不受影响（回归截图逐像素一致）。
- **强调色在设置窗口内固定为 macOS 系统蓝**，不再跟冷调主题的青色走 ——
  参考图就是这个蓝。深色预设本来就是 `#0a84ff`，两边一致。
- **深色主题保留深色**：`html:not([data-theme="dark"])` 限定只在浅色主题下换白底。

### 验证

| 项 | 结果 |
|----|------|
| 内容区底色 | `rgb(255,255,255)` 纯白 |
| 侧栏底色 | `rgb(236,236,236)`（参考图 `#eaeaea`） |
| `.cc-facts` 溢出 | 无（改造前 scrollWidth 648 / clientWidth 635） |
| 「默认模型」下拉右缘 | 1207 = 单元格右缘 1207（改造前 1220 > 1207） |
| 标签列 / 值列对齐 | 标签 x = 572/899，值 x = 650/977，逐行一致 |
| 返回 / 前进 | ‹ 启用→返回到「通用」→› 启用→前进回「模型配置」，禁用态随历史栈正确切换 |
| 深色主题 | 渲染正常，无白底刺眼、无溢出 |
| 桌面壳回归 | 首页截图与改造前一致（壁纸 / 卡片 / 毛玻璃 / Dock 完好） |
| 截图 | `logs/mac_shot/settings-{before,after3,general,dark}.png` |

---

## 9. 模型渠道工具链（2026-11-07）

### 背景

模型配置页的渠道清单是「人工核对过的可对话白名单」，不是上游全量 —— 很多上游模型调了就是
402/403/429/400，列进来只会让用户点出一片红灯。于是产生了几个反复出现的诉求：
「能不能拉到全部模型」「新渠道怎么加」「logo 怎么补」。

### 后端：上游清单解析补了两处

| 问题 | 修法 |
|------|------|
| **aihubmix 的模型 id 字段叫 `model_id`**，后端只认 `id`/`name` → 拉回来 0 个模型，「刷新模型」对它是空转 | `_fetch_upstream_models_full()` 三种字段名都认；保留 `_fetch_upstream_models()` 两元组包装，老调用点不用改 |
| **免费档只能靠 pricing 认**：aihubmix 把免费模型标成 `pricing` 全 0，还用 `types` 区分 llm / decision / ocr / stt | 元信息表随 id 一起带回来；「刷新模型」据此把 0 定价的标 `free=True`、把非 llm 类型的直接跳过（原来只有 8 个硬编码 id 能挡） |
| 上游清单条数上限 400，aihubmix 有 826 个 → 一半模型（含部分免费档）被截在门外 | 上限提到 1000；真正进清单另有闸门（`SYNC_ADD_LIMIT` 单渠道 40 条） |

### 新增的工具

| 工具 | 作用 |
|------|------|
| `tools/probe_provider_models.py` | 逐渠道拉上游 /v1/models，和页面清单做双向差集（只读） |
| `tools/probe_tokenharbor.py` | 单渠道：清单核对 + 每个模型真调测试（只读） |
| `tools/probe_aihubmix.py` | 解析 aihubmix 的原始清单，按定价/types 挑免费档 |
| `tools/setup_aihubmix.py` | 新增渠道 + 挑免费档 + 逐个真调 + 入库（走真实接口） |
| `tools/add_free_models.py` | 通用：把上游有的免费档补进某渠道清单（先真调，通了才写） |
| `tools/clean_extra_models.py` | 清「刷新模型」灌进来的 extra_models（`--dry` 预演、`--provider` 单渠道、`--fix-default` 顺带修默认模型） |
| `tools/fetch_site_logo.py` | 抓站点页面上的 logo 候选（link-icon / og:image / img src / 静态资源） |

### 渠道 logo

logo 放 `data/setting/icons/llm_<渠道>.png`，后端按「文件存在才给 URL」下发，
前端拿不到 URL 就退回首字母头像 —— 所以**补 logo 不需要重启服务**，放好文件刷新页面即可。
（`?v=2` 是写死的版本号，新增渠道本来就没请求过这个 URL，不会有 404 缓存问题。）

补过的：tokenharbor（官方 apple-icon，盾形标记）、aihubmix（官方 logo，蓝色圆标）。
现已 8 个渠道全覆盖。

### 上游通道的脾气（实测）

| 现象 | 结论 |
|------|------|
| aihubmix 对话接口是 `/v1/chat/completions`，不是 `/api/v1/...` | base_url 填 `https://aihubmix.com/v1`；带定价的完整清单在 `/api/v1/models`（826 个），普通清单在 `/v1/models`（662 个，无定价） |
| aihubmix 付费模型报 403 `insufficient_user_balance` | 这把 Key 余额为 0，付费档用不了；免费档（0 定价）能正常出字 |
| 连续打 40+ 次请求后整站对本机 IP TLS 断连 | 批量真调测试要控制节奏，否则后续全 URLError；隔几分钟恢复 |

### 现状（2026-11-07 实测）

| 渠道 | 页面清单 | 上游实时 | 差额说明 |
|------|------|------|------|
| bai | 7 + 40 刷新 | 69 | 刷新的 40 条全是付费档（gpt-6.1-sol / claude-opus-5.5…）|
| nv | 27 + 40 刷新 | 84 | 刷新的 40 条多为向量/重排/图像 |
| tokenharbor | 4 + 40 刷新 | 77 | 4 个 `:free` 全部实测通过 |
| bigmodel | 5 + 9 刷新 | 12 | glm-5.1/5.2/5.3 系列，余额不足会 429 |
| bitdeer | 10 + 2 刷新 | 8 | 4 条已下线 |
| agnes | 11 | 9 | 2 条已下线 |
| amd | 10 | 14 | 差的 4 个是非对话模型（Clef/d3/d3-flash/OmniVoice）|
| **aihubmix** | **36** | 826 | 零定价且 llm 类型 36 个，**31 个实测通过**（0.4~6.7 s）；5 个未通过（2 个上游限流、3 个 TLS 断连）|

## 10. 桌面卡片：数据补齐 + 「重要事件」改条目流（2026-11-08）

### 问题

桌面上 31 张卡里有 13 张写着「暂无数据源」：

```
tsp（量化面板） password（密码生成器） black（息屏） weather（天气穿搭）
feishu（飞书桥） tvremote（电视遥控） gktv（公考错题·电视） crossborder（跨境中心）
datahub（数据网关） scheduler（调度中心） agent（个人智能体） ingest（情报采集） ops（运维观测）
```

根因不是「这些应用没数据」，而是**主进程从来没去取**：`server.py` 的 `card_data()`
里只登记了 16 个 builder，其余 app_id 落到兜底分支直接返回「暂无数据源」。

### 做法

新建 `system/widgets.py`（13 个 builder，标准库、只读、零第三方依赖），
在 `card_data()` 里 `builders.update(widgets.CARD_BUILDERS)` 接上。

三条口径：

1. **数据一律后端聚合**，前端零运算（与已有 16 个 builder 同契约）；
2. **子服务没起就如实说「未运行」**，不编数字 —— 但能拿到的本地数据照给
   （比如量化面板没跑，仍然读它的 `job_store` 告诉用户「上次同步 09-23」）；
3. **只读**：只调子服务的 GET 接口、只以 `mode=ro` 打开子应用的库。

各卡取数来源：

| 卡片 | 数据源 |
|------|--------|
| tsp | `:3018/health` + `system/tsp/data/job_store/*.json`（本地读，服务没起也有）|
| password | `data/password/password.db`（只读）|
| black | `:58009/api/health` + 用途说明 |
| weather | `:58010/weather?days=3` |
| feishu | `:58013/api/feishu/status` + 主进程内的 `system.notify.hub.status()` |
| tvremote | `:58020/api/status`（截图时间是 Unix 秒，要单独转）|
| gktv | `data/gongkao/study/state.json`（与 PC 端共用同一份错题本）|
| crossborder | `system/crossborder/data/crossborder.db`（只读）|
| datahub | `:58023/api/data/health` |
| scheduler | `:58024/api/jobs` + `/api/health` + `/api/dead-letter` |
| agent | `:58022/api/health` + `/api/briefing`（晨报各板块摘要）|
| ingest | `:58025/api/ingest/health` |
| ops | `:58027/api/ops/overview` |

### 「重要事件」卡片改成热榜同款

原来只给三个数字（联播条数 / CPI 同比 / PPI 同比）+ 两行说明。现在**直接列事件条目**：

- 首选最新一期《新闻联播》分条（`xwlb_item`，`is_full=0`）：左标题右时长，
  每行带央视网原文链接（`rows[].u`）—— 点这一行直接开原文，和热榜卡同一个前端逻辑；
- 没有联播 → 退回「中国数据发布日历」里还没到点的条目；
- 再没有 → 退回已验证的宏观指标（每个指标取最近一期）。

payload 与热榜卡完全同构：`metrics: []` + `rowsFill: true` + 7 行，底部不留空。

### 顺带修的排版

`.todo-nums` 的网格一直是 `repeat(4, 1fr)`，**只有 4/5/6 个指标时才有配套规则**。
3 个指标的卡落在默认 4 列里 —— 第 4 格空着，每格只有 1/4 宽（≈68px），
26px 字号下「DeepSeek-V4…」这类值就把卡片撑出横向滚动条（个人智能体卡实测
`scrollWidth > clientWidth`）。补了 2 列 / 3 列两档规则（`static/style.css` 末尾）。

模型名这类长文本值走 `cls: "mini"`（前端 `.tn.mini`），前端本来就有这个类，
只是之前没人用过。

### 验收

- `tools/probe_cards.py`：31 张卡里只剩 `launcher`（程序启动器）和 `netguard`（网盾）
  是 ok=false —— 这两个是**服务真的没起**，与既有约定一致（启动器未运行 / 网盾未启动）。
- `tools/test_card_builders.py`：13 个 builder 单独跑，0 异常、0 结构问题。
- `tools/probe_card_payload.py`：事件行链接全部是 `https://tv.cctv.com/...` 真链接。
- `tools/probe_card_dom.js`：31 张卡逐张量尺寸与溢出。
- 整屏聚合耗时 **2.07s**（31 张卡并行，和改之前持平）。

## 11. BeatAPI 接入（2026-11-08）

### 是什么

BeatAPI（beatapi.io）是一个「Agent 能力层」：一把 Key 同时给**文本模型 / 图像视频 /
社交数据 / SEO / 联网搜索**，定位是 OpenRouter-for-Agents。商业卖点是同一批模型的
**匹配后价格更低**。

### 接入参数（实测）

| 项 | 值 | 依据 |
|----|----|------|
| base_url | `https://direct.beatapi.io/v1` | 官方明确「文本请求走 direct，api.beatapi.io 兜底」；两个 host 的 `/v1/models` 都返回同一份清单 |
| 接口 | OpenAI 兼容 `POST {base}/chat/completions`、`GET {base}/models` | 工作台的渠道契约本来就要求 OpenAI 兼容，不用改代码 |
| Key | 用户提供，写进 `data/setting/llm.json` 的 `providers.beatapi.api_key` | 设置页「新增渠道」同一个入口 |
| 控制台 | `https://beatapi.io/dashboard/apikeys` | 建 Key / 看余额 |
| 模型 | 18 个（`GET /v1/models` 实拉） | 已按「人工核对过」原则落进 `providers.beatapi.models` |

### 免费档：3 个 $0 模型

`deepseek-v4.1-flash-free` / `glm-5.3-flash-free` / `hy4-free`，
**注册后不充值、不绑卡就能调**（输入输出都是 $0/1M tokens）。

默认模型就选了 `deepseek-v4.1-flash-free`（实测 1.8 s 出字）。

⚠️ **免费档限流是「账号级」而不是「模型级」**：首次充值前整账号只有 **1 次成功请求/分钟**，
充值后 10 次/分钟。实测连打三个免费模型，后两个立刻 429 `rate_limit_exceeded`
（`retry_after_seconds: 60`）。所以这个渠道**不能拿来跑批**，也不适合当默认渠道。

### ⚠️ 上游会把本机 IP 的 TLS 掐掉

BeatAPI 挂在 Cloudflare 后面，**请求打密了会对本机 IP 做 TLS 断连**：

```
SSL: UNEXPECTED_EOF_WHILE_READING ... EOF occurred in violation of protocol (_ssl.c:1082)
```

实测表现：

- 前 ~10 个请求正常（`/v1/models` 200、真调 200）；
- 打密之后 `direct.beatapi.io` / `api.beatapi.io` / `beatapi.io` **三个 host 全断**；
- Python urllib（直连）和 Windows 自带 curl.exe（Schannel）**都断** → 是 IP 级封锁，不是 TLS 指纹问题；
- 本机没有可用的 HTTP_PROXY 出口，所以绕不开，只能等上游自己解封（aihubmix 同样毛病）。

**实测的请求预算与恢复时间**（2026-11-08 一天之内反复量到的）：

| 项 | 实测值 |
|----|--------|
| 连续可用请求数 | **约 10~15 个**（含 `/v1/models` 这种大响应也算） |
| 断连后恢复时间 | **约 12~14 分钟**（16:39 断 → 16:53 通） |
| 恢复判据 | `GET /v1/models` 200；每隔 75 s 探一次 |
| 免费档独立限流 | 整账号 **1 次成功请求/分钟**（充值后 10 次/分钟）—— 与 TLS 封锁是两回事 |

对策：`tools/probe_beatapi_retry.py` 用**低频重试**（每 75 s 只发 1 个请求）等着恢复，
不要密集重试 —— 越打越封。

### 验收

| 项 | 结果 |
|----|------|
| `GET {base}/models` | 200，18 个模型（direct 与 api 两个 host 清单一致）|
| `POST {base}/chat/completions` | 200，3.0 s，回「我是由深度求索公司创建的AI助手DeepSeek…」 |
| 工作台级 `POST /api/setting/llm/test` | **ok=true latency=3.0s**，回显正常（证明主进程 → BeatAPI 全链路通）|
| `POST /api/setting/llm/models` | ok，count=18 |
| 配置页呈现 | base_url / masked Key / 18 个模型 / 免费档标记 / logo URL 全部正常 |
| 其它渠道回归 | amd / agnes / tokenharbor 的「测试」全通（1.2~2.6 s），无回归 |

### 顺带修的

- `llm_test` 的 `max_tokens` 80 → **200**，并在正文为空时回退读 `reasoning_content`
  （thinking 类模型 80 token 全被思考吃掉 → 页面上回显空白，看着像「没返回」）。

### 工具

| 工具 | 用途 |
|------|------|
| `tools/setup_beatapi.py` | 注册渠道（模型清单写死在脚本里，Key 从 `BEAT_KEY` 环境变量读，不进仓库）+ 抓 logo |
| `tools/probe_beatapi.py` | 模型清单 + 三个免费模型真调 |
| `tools/probe_beatapi_retry.py` | 低频重试直到上游解封，自动补 logo 并完成一次真调 |
| `tools/verify_beatapi.py` | 走工作台自己的接口验收（llm/test + llm/models + 配置页呈现） |
| `tools/verify_beatapi3.py` | 冷却 10 分钟后单独再测一次（限流 + TLS 封锁都会退） |
| `tools/regress_llm_test.py` | 改 `llm_test` 后回归其它渠道 |

### 顺带记的 BeatAPI 其它能力（本轮未接）

官方还提供小红书/抖音/TikTok/B站社交数据、SEO 数据、联网搜索（`/v1/web/search`、
`/v1/web/read`）、图像视频生成（异步任务 + 轮询）。这些都是**独立 REST 接口**，
不是 OpenAI 兼容的对话接口 —— 工作台的渠道抽象只吃 `chat/completions`，
要接得另开一路（类似情报采集那种 capability 适配器）。需要时再做。

## 12. zrouter（zcloud）接入（2026-11-08）→ **已按要求删除**

> **状态：渠道已于 2026-11-08 17:3x 移除**（用户判断「这个付费的」不划算）。
> `providers.zrouter` 已从 llm.json 删除、logo 已删、apps 无引用、默认渠道未受影响。
> 下面保留调研记录 —— 哪天想再接，按这份参数重来一次就行（`tools/setup_zrouter.py` 还在）。

### 是什么

zrouter（品牌名 zcloud，域名 zrouter.dev）是「便宜的模型聚合网关」：一把 Key 打
GPT / Claude / Gemini / Grok / DeepSeek / GLM / Qwen / Kimi / MiniMax 全家桶，
OpenAI 兼容，卖点是**比官方价低 44%~90%**（Token Plans 最低 $1 起，支持加密货币 / QRIS 付款）。

### 接入参数（实测）

| 项 | 值 |
|----|----|
| base_url | `https://api.zrouter.dev/v1` |
| 接口 | OpenAI 兼容 `POST {base}/chat/completions`、`GET {base}/models` |
| Key | 用户提供，写进 `data/setting/llm.json` 的 `providers.zrouter.api_key` |
| 控制台 / 充值 | `https://zrouter.dev/en/pricing` |
| 模型 | 33 个，`GET /v1/models` 实拉；每个都带**官方定价元数据** |
| 默认模型 | `claude-haiku-5.5`（$0.027 / $0.135 每 1M）|

### 三个只有 zrouter 才有的接口

| 接口 | 用途 |
|------|------|
| `GET {base}/balance` | PAYG 余额 + 各模型的 Token Plan 剩余额度 |
| `GET {base}/usage` | 近 30 天逐模型用量（请求数 / 输入输出 token / 花费）|
| `GET {base}/models` | 清单里带 `pricing.input/output_usd_micro_per_million`（单位是**百万分之一美元**，27000 = $0.027/M）|

上下文长度（`context_window_tokens`）**不在** `/v1/models` 里，只在官网模型页的
RSC 数据里 —— `tools/setup_zrouter.py` 用正则从 `https://zrouter.dev/en/models`
抠出来（33 个里抠到 32 个）。

### ⚠️ 当前账户余额是负的

```
GET /v1/balance
{"payg":{"balance_usd":"-0.500182"},
 "token_plans":[{"model":"claude-haiku-5.5","remaining_tokens":0}, ...]}
```

- PAYG 余额 **−$0.500182**（欠费），5 个 Token Plan 的剩余额度**全是 0**；
- 实测 **5 个模型全部 402**（claude-haiku-5.5 / gpt-6-luna / deepseek-v4.1-flash /
  glm-5.3-flash / qwen3.8-flash），报错文案：
  `Insufficient balance. Top up PAYG credit or buy a Token Plan for this model.`
- 但 Key 本身是**有效**的：`/v1/models`、`/v1/balance`、`/v1/usage` 都 200；
  `/v1/usage` 显示这个 Key 之前跑过 **57383 次 claude-haiku-5.5、$9.90 消费** ——
  说明是**用超了**，不是 Key 错了。

**充值入口**：https://zrouter.dev/en/pricing（Token Plans $1 起 / PAYG / 加密货币 / QRIS）。
充值后不用改任何配置，直接点「测试」就能通。

### 工具

| 工具 | 用途 |
|------|------|
| `tools/setup_zrouter.py` | 注册渠道 + 抠上下文长度 + 抓 logo（Key 从 `ZR_KEY` 环境变量读）|
| `tools/probe_zrouter.py` | 模型清单 + 真调一次 |
| `tools/remove_provider.py` | 删除任意渠道（后端只有「保存」没有「删除」，靠它直接改 llm.json + 备份 + 清 logo）|

### 删掉 zrouter 时顺手发现的一个坑

后端**没有删除渠道的接口** —— `POST /api/setting/llm/provider` 只能新增/编辑，
前端也没有删除按钮。渠道只能靠改 `llm.json` 删。`tools/remove_provider.py` 补上了这个缺口：
删渠道 → 把引用它的应用改回默认渠道 → 默认渠道正好是它就回落 → 备份 `llm.json.bak` → 清 logo。

`llm.json` 每次请求都读盘，所以删完**不用重启工作台**，刷新设置页就少一个渠道。

## 13. WusRouter 接入（2026-11-08）→ **待 Key**

越南个人开发者 WusThanhDieu 做的**免费聚合网关**，首页挂着「Free Daily Quota / Special Offer」。
模型清单公开可读，但**对话接口必须带 Key**，所以目前只做完「不依赖 Key 的部分」。

### 接入参数（实测）

| 项 | 值 |
|----|----|
| base_url | `https://api.wusrouter.com/v1` |
| 接口 | OpenAI 兼容 `POST {base}/chat/completions`；`GET {base}/models` **公开免 Key** |
| Key | 需要用户提供，写进 `data/setting/llm.json` 的 `providers.wusrouter.api_key` |
| 控制台 | `https://api.wusrouter.com/`（注册后进去复制 `sk-` 开头的 Key）|
| 模型 | **69 个**，`GET /v1/models` 实拉 |
| 免费档 | **8 个** `:free` 模型（走 Free Tokens 账本，靠签到攒额度）|
| 默认模型 | `zai/glm-5.3-flash:free` |

### 模型清单的组织方式

清单**全部 69 个都收**，不隐藏，按「免费 → 普通 → 去审查变体」三档排序：

| 档 | kind | 判定 | 数量 |
|----|------|------|------|
| 0 | 免费 | id 以 `:free` 结尾 | 8 |
| 1 | 对话 | 普通模型 | 其余 |
| 2 | 直出 | `jailbreak/` / `uncensored/` / `tn/` 前缀（去审查变体）| 一批 |

免费档：`jailbreak/auto-models:free`、`mimo-v2.5:free`、`wusrouter/qwen3.8-flash:free`、
`wusrouter/minimax-m3.1-flash:free`、`uncensored/deepseek-v4.1-flash:free`、
`zai/glm-5.3-flash:free`、`wusrouter/qwen3-coder:free`、`cohere/north-mini-code:free`。

### ⚠️ 免 Key 时对话接口直接 404

这是它最坑的一点，**不是 401**：

| 请求 | 免 Key 结果 |
|------|------------|
| `GET /v1/models` | **200**（完整 69 个模型，带元数据）|
| `POST /v1/chat/completions` | **404** `Endpoint not found` |
| `POST /v1/messages` | **404** `Endpoint not found` |
| `POST /v1/responses` | **404** `Endpoint not found` |
| `POST /v1/completions` | **404** `Endpoint not found` |
| `POST /chat/completions`（不带 /v1）| 405 nginx |

→ 光看 404 会误判成「接口地址写错了」，其实是**没带 Key 时路由根本不挂载**。
另外 `/models`（不带 `/v1`）返回的是 SPA 的 HTML，不是 JSON。

### 🔴 现在的 Google 登录是坏的（站主侧的 bug，不是用户问题）

点「Continue with Google」弹出的小窗报
`Oops!, something went wrong → Callback URL mismatch. The provided redirect_uri is not in the list of allowed callback URLs.`

查清楚了：

```
GET /api/auth/google → 302
  Location: https://wusrouter.jp.auth0.com/authorize
            ?audience=https://ai.wusrouter.com
            &client_id=l3bTrlm0w1AFvXeFPqbBNXbKtqMMOtBO
            &connection=google-oauth2
            &redirect_uri=https://api.wusrouter.com/api/auth/callback
```

- 站点用的是 **Auth0**（租户 `wusrouter.jp.auth0.com`），Google 只是其中一个 connection；
- Google 那边登记的回调 URI 跟 Auth0 实际用的对不上 → Google 直接拒（`redirect_uri_mismatch`）；
- `audience` 还指着 `ai.wusrouter.com`，说明**站点换过域名、配置没跟着改**。

**这是站主（个人项目）的 Google Cloud 应用配置问题，所有用户都登不上**，
报错页里那句「Please go to the Application Settings」是让**站主**去改的，用户改不了。

绕开的办法：

| 方式 | 状态 |
|------|------|
| 邮箱 + 密码 | `/api/user/login` **活着**（空提交依次报 `Invalid email address format!` → `Password must be at least 8 characters long.`）；但 `/api/user/register` 在 `api.` / `wusrouter.com` 两个域上都是 404，前端 bundle 里也只有引用没有实际调用 → **自助注册疑似已下线**，Register 页可能点不动 |
| NodeLoc 登录 | 同样走 Auth0（`connection=nodeloc`），**不经过 Google 的 URI 白名单**，理论上不受这个 bug 影响，值得先试 |
| Google 登录 | 等站主修 |

另外 bundle 里处理了 `telegram_verification_required`，并有 `giftcode` / `invite` / `referral`
字样 —— 注册可能还要**绑 Telegram** 或要邀请码/礼品码。

顺带确认：**没有 Cloudflare Turnstile 人机验证**（bundle 里 `turnstile` / `captcha` 命中 0 次），
不用自己解验证码。

### logo 处理

官网**没有方版图标**（只有 `logo.png` 240×146、`splash-logo.png` 480×134，
`favicon.ico` / `apple-touch-icon.png` 全 404）。官网自己也是把横版 logo 塞进方框显示的，
所以保持官方美术，做「裁到内容边界 + 居中补透明」→ `llm_wusrouter.png` 180×180（内部美术 165×100），
跟其它渠道的方形图标观感一致。

### 工具

| 工具 | 用途 |
|------|------|
| `tools/setup_wusrouter.py` | 拉清单 → 分组排序 → 注册渠道 + 抓 logo（Key 从 `WUS_KEY` 环境变量读）|
| `tools/verify_wusrouter.py` | 走工作台接口真调验收（`/llm/test` + `/llm/models` + 配置页呈现）|
| `tools/fix_wus_logo.py` | 裁边居中补正方形 logo（可重跑）|

### 当前状态与下一步

- 渠道**尚未注册**（缺 Key）；logo 已就位；`tools/setup_wusrouter.py` / `verify_wusrouter.py` 已写好；
- 拿到 Key 后两条命令即可：
  ```powershell
  $env:WUS_KEY='sk-xxx'; python tools/setup_wusrouter.py     # 注册
  python tools/verify_wusrouter.py                          # 真调验收
  ```
- 注册完**不用重启工作台**（`llm.json` 每次请求都读盘），刷新设置页就能看到第 10 个渠道；
- 默认渠道仍是 `amd`，不擅自改默认、不给应用改派模型 —— 由用户定。

## 14. intern-ai（书生·浦语 / Intern InkStone）接入（2026-11-09）→ **已注册，但本机调不通**

上海人工智能实验室的官方 API 平台（控制台：书生·端砚 Intern InkStone）。
模型清单拉不到、对话也发不出去 —— 原因查清楚了：**接口只放行境内 IP**，而本机出口在境外。

### 接入参数

| 项 | 值 |
|----|----|
| base_url | `https://api.intern-ai.org.cn/v1` |
| 接口 | OpenAI 兼容 `POST {base}/chat/completions`；另有一套 Anthropic 风格 `https://chat.intern-ai.org.cn/v1/messages`（`x-api-key`）|
| Key | 用户提供，写进 `data/setting/llm.json` 的 `providers.internai.api_key` |
| 控制台 | `https://discovery.intern-ai.org.cn/token-plan/home` |
| 模型 | 5 个（**按官方文档写死**，本机拉不到清单）：`intern-s2-397b`（默认）/ `intern-s2-preview` / `intern-latest` / `internvl-latest` / `intern-s1` |
| logo | `data/setting/icons/llm_internai.png`（官方 tab_logo 是 SVG，用 headless Chrome 转成 180×180）|

### 🔴 三个入口只有一个是真 API，另外两个都被抢了

| 入口 | 实测结果 | 真相 |
|------|---------|------|
| `https://chat.intern-ai.org.cn/api/v1/*` | 401 `user token expired`（msgCode A0211）| **已被控制台登录网关接管**：拿真 Key 和拿垃圾 Key 报错**一模一样**，说明它根本不做 API Key 鉴权。官方 README 里写的这个 base_url 已退役 |
| `https://api.intern-ai.org.cn/v1/*` | **403 `RBAC: access denied`**（server: istio-envoy）| **真入口**，但只放行境内 IP；不带 Key 也一样 403 → 请求在鉴权之前就被服务网格按来源拦掉 |
| `https://intern-ai.org.cn/api/v1/*`、`/api/*` | 401 同上 | 控制台后端 |

关键实测证据：

```
GET  /api/user/register            -> 404（自助注册这条路在两个域上都没了，前端 bundle 里只有引用没有实际调用）
POST /api/user/login  {}           -> 400 "Invalid email address format!"   （接口活着，所以邮箱登录是通的）
POST /api/user/login  {假账号}      -> 400 "Password must be at least 8 characters long."
GET  /api/auth/google               -> 302 https://wusrouter.jp.auth0.com/authorize
      ?client_id=l3bTrlm0w1AFvXeFPqbBNXbKtqMMOtBO&connection=google-oauth2
      &redirect_uri=https://api.wusrouter.com/api/auth/callback
```

（最后一条是 WusRouter 的，串台了 —— 见第 13 节。）

### 为什么本机调不通：出口 IP 在境外

```
http://ip-api.com/json  →  {"ip":"13.140.248.61","country":"日本","city":"东京","org":"Contabo GmbH"}
```

本机直连出口是**东京的 Contabo VPS**，`api.intern-ai.org.cn/v1/*` 只放行境内 IP，
所以每一发都是 `403 RBAC: access denied`（带不带 Key 都一样，因为拦在鉴权之前）。

**连带发现**：回归测试时 `tokenharbor` 也开始报
`API access from your region is not available. Token Harbor can't serve your region.`
—— 同一个原因（境外出口），不是 Key 坏了。`amd` / `agnes` / `beatapi` 三个渠道回归全通，
`bigmodel` 是余额不足（本来就欠费）。

### 🔧 因此给渠道加了一个可选的「代理」字段

工作台历来**一律直连**（空 ProxyHandler，不读环境变量里的 HTTP_PROXY）：本机 HTTP_PROXY
指向 Clash 系代理，tokenharbor / beatapi 经代理会被掐 TLS。所以代理不能开全局，只能**按渠道单独配**。

| 改动 | 位置 |
|------|------|
| 新增 `proxy` 字段：保存 / 校验（必须 http(s)）/ 落 `llm.json` / 在配置页显示 | `system/setting/setting_api.py` |
| `_llm_opener(proxy)`：有代理走代理，没有就还是直连的 `_OPENER` | 同上 |
| `/llm/test`、`/llm/models`、`/llm/models/sync` 全部按渠道取代理 | 同上 |
| Agent 与 Todo 的 LLM 调用也认这个字段 | `system/agent/llm.py`、`system/todo/todo_api.py` |
| 前端：渠道表单加「代理」输入框，保存/测试/拉清单都带上；卡片上显示「直连」或代理地址 | `static/dock.js`（版本号 v=91 → v=92）|

坑：`/llm/test` 走「用已存渠道」那条分支时，会忽略请求里显式传的 proxy，
导致「测一下直连」被已存代理劫走 —— 已修（显式传了就覆盖已存值，空串=直连）。

另一处顺手改进：上游错误体是纯文本时（istio 的 `RBAC: access denied` 就是），
以前只显示 `HTTP 403`，现在显示 `HTTP 403：RBAC: access denied` —— 否则根本看不出是地域被拦。

### 怎么才能真正用上

1. **给一个境内出口**：本机 FlClash 装着但**订阅是空的**（profile yml 只有 116 字节，
   0 个上游节点），`127.0.0.1:7890` 现在连都没在监听。给它配一个境内节点后，
   在渠道卡的「代理」里填 `http://127.0.0.1:7890` 即可（工作台会单独给这个渠道走代理）；
2. 或者直接在境内机器上跑工作台；
3. `api.intern-ai.org.cn` 的地域限制是官方服务网格策略，用户侧无法绕过。

### 工具

| 工具 | 用途 |
|------|------|
| `tools/setup_internai.py` | 注册渠道 + 写模型清单（Key 从 `IA_KEY` 环境变量读）|
| `tools/verify_internai.py` | 走工作台接口验收（配置页呈现 / 真调 / 拉清单）|
| `tools/fix_ia_logo.py` | 官方 SVG logo → headless Chrome 转 PNG → 裁边居中 180×180 |
| `tools/svg2png.js` | 通用 SVG→透明底 PNG（headless Chrome + CDP）|

### 当前状态

- 渠道**已注册**（第 10 个），默认模型 `intern-s2-397b`，代理留空（直连）；
- 5 个模型全部标注「未实测：需境内出口（境外 IP 被网关 RBAC 拦）」，没有冒充可用；
- 默认渠道仍是 `amd`，没给任何应用改派模型；
- 注册完不用重启工作台（`llm.json` 每次请求读盘）。

## 15. OpenRouter 接入（2026-11-09）

用户给的是 OpenRouter 的 Key（新版格式 `sk-or-v1-…`）+ 一段 `POST /api/v1/responses`
的示例（模型 `~openai/gpt-sol-latest`）。**这段示例跑不通**，原因见下。

### 接入参数

| 项 | 值 |
|----|----|
| base_url | `https://openrouter.ai/api/v1` |
| 接口 | OpenAI 兼容 `POST {base}/chat/completions`；另有 Responses API `POST {base}/responses` |
| 鉴权 | `Authorization: Bearer sk-or-v1-…`；可选 `HTTP-Referer` + `X-OpenRouter-Title`（排行榜用）|
| Key | 用户提供，写进 `data/setting/llm.json` 的 `providers.openrouter.api_key` |
| 控制台 / 充值 | `https://openrouter.ai/keys`、`https://openrouter.ai/settings/credits` |
| 模型总数 | **425 个**，其中定价为 0 的免费档 **16 个** |
| 入库 | 只收**实测能出字**的（默认模型 `google/gemma-4-26b-a4b-it:free`）|

### ⚠️ 用户给的那段示例为什么 402

```python
POST https://openrouter.ai/api/v1/responses
{"model": "~openai/gpt-sol-latest", "input": "What is the meaning of life?"}
→ 402 {"error":{"message":"This request requires more credits, or fewer max_tokens.
   You requested up to 65536 tokens, but can only afford 1333. …",
   "code":402,"metadata":{"limit_source":"openrouter_credits"}}}
```

`~` 前缀是 OpenRouter 的「**优先走免费变体**」路由，但 `openai/gpt-sol-latest` 没有免费变体，
于是落回**付费模型**，而这把 Key 是零额度（`/credits` → `total_credits: 0`，
`/key` → `is_free_tier: true, usage: 0`）→ 直接 402。
**结论：想用 OpenRouter 的免费档，要挑定价为 0 的模型 id，不要用 `~` 别名。**

### 免费档实测（16 个候选，逐个真调 chat/completions）

| 模型 id | 结果 |
|--------|------|
| `google/gemma-4-26b-a4b-it:free` | ✅ 有正文（默认模型）|
| `nvidia/nemotron-3.5-super-vl:free` | ✅ |
| `nvidia/nemotron-3-ultra-550b-a55b:free` | ✅ |
| `nvidia/nemotron-3-nano-omni-30b-a3b-reasoning:free` | ✅（max_tokens 给 40 会被思考吃光，给 200 才有正文）|
| `liquid/lfm-3-1.7b:free` / `liquid/lfm-2.5-2.6b:free` | ✅ |
| `dots-studio/dots-3-note-preview:free` | ✅ |
| `xingchen-agi/xing4.0-29b-a4b:free` | ✅（回答偏啰嗦）|
| `recursive/flint-v1.0:free` | ✅ |
| `cohere/north-mini-code:free` | ✅ |
| `stealth/crouton-alpha` | ⚠️ 200 但正文空（只有 reasoning）|
| `openrouter/free` | ⚠️ 官方「随便挑个免费模型」路由，只有 reasoning |
| `google/gemma-4-31b-it:free` | ❌ 429（连撞两次，上游限流）|
| `google/lyria-3-pro-preview` | ❌ 403 `This model is not available in your region.` |
| `google/lyria-3-clip-preview` | ❌ 400 上游报错 |

两个坑：

1. **max_tokens 太小 → 正文空**。思考型模型（nemotron reasoning、lyria、openrouter/free）
   会先把额度花在 reasoning 上，`max_tokens=40` 时 content 是空字符串 ——
   看起来像「没返回」。工作台的 `llm_test` 现在是 200（见第 11 节的改动），正好踩在这条线上。
2. **只有 reasoning 的模型不能当默认**。设置页的「测试」会回退读 `reasoning_content`，
   但 **Agent / Todo 的调用只读 `content`** —— 正文空的模型在那儿等于没输出。
   所以 `stealth/crouton-alpha` 和 `openrouter/free` 标了「只作备用」，默认模型选了有正文的。

### 免费档的硬限流

未充值时免费模型是 **20 次/分钟、50 次/天**（`/key` 的 `limit` / `limit_remaining` 都是 null，
说明限额挂在模型侧而不是 Key 侧）。实测把 16 个模型挨个测一遍，gemma-4-31b 直接连撞两个 429 ——
所以注册脚本里每个模型之间留 8 秒间隔，撞 429 还会等 20 秒重试一次。

**别把它当主力渠道**：50 次/天用完就全哑了，适合当「备用免费档」。

### 工具

| 工具 | 用途 |
|------|------|
| `tools/probe_openrouter.py` | 拉清单 + 筛免费档 + 逐个真调 + 额度接口 |
| `tools/probe_openrouter2.py` | 复测异常项（429 / 正文空 / 官方免费路由）|
| `tools/setup_openrouter.py` | 复测通过才入库 + 注册渠道 + 抓 logo（Key 从 `OR_KEY` 环境变量读）|
