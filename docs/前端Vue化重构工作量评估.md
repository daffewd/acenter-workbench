# 前端 Vue 化重构 · 工作量评估

> 评估日期：2026-12-12。口径：把当前原生 JS / 自研渲染的前端改成 Vue 组件化。
> 结论先行：**全量约 85–165 人日（含自测，不含需求变更）；不建议全量做**。
> 理由与替代路线见第 5 节。

---

## 1. 评估方法（为什么不是数 HTML 行数）

HTML 行数会严重高估工作量：

| 文件 | 行数 | 实际形态 |
|---|---:|---|
| `app/media/index.html` | 4809 | Vue 3 模板（`assets/vendor/vue.global.prod.js` + `assets/app.js` 7510 行），重的是数据不是结构 |
| `app/gongkao/index.html` | 4349 | Vue 3 模板（`vendor/vue.global.prod.js` + `app.js` 5073 行） |
| `app/finacal/index.html` | 2920 | 自研 ES modules 体系（39 个模块 / 24377 行 JS），无 Vue |
| `static/index.html` | 112 | 工作台壳，逻辑全在 `dock.js`（6808 行原生 JS） |

真正决定工作量的三个变量：

1. **是否已 Vue 化**：已 Vue 的只需"转 SFC + 上构建链"，原生 DOM 逻辑的要重写渲染层。
2. **JS 逻辑量**：以实测行数为准（见第 2 节表）。
3. **交互密度**：`innerHTML` 拼接 / `querySelector` / 事件绑定 / 定时器数量。
   实测：`dock.js` 102 / 134 / 143 / 53 —— 桌面壳是最重的，比任何子应用都重。

**去重说明**：`system/media/frontend` 是指向 `app/media` 的 Junction，`system/finacal/backend/data` 是指向
`data/finacal` 的 Junction，不重复计入。

---

## 2. 实测清单

### 2.1 仓库内（已注册应用的前端）

| 应用 | HTML | JS 行数 | 现状 | DOM 密度（innerHTML/querySel/events/timers） |
|---|---:|---:|---|---|
| **已 Vue（7 个）** | | | | |
| media | 4809 | 7970 | Vue3 全局构建 + 本地 vendor | 1 / 3 / 6 / 36 |
| gongkao | 4349 | 6156 | Vue3 全局构建 | 0 / 9 / 0 / 20 |
| todo | 1277 | 2063 | Vue3 全局构建 | — |
| diskmaster | 634 | 806 | Vue3 本地 vendor + ECharts | — |
| bookmarks | 184 | 642 | Vue3 本地 vendor | — |
| password | 337 | 537 | Vue3 本地 vendor | — |
| hotlist | 227 | 366 | Vue3 本地 vendor | — |
| **原生 JS（14 个）** | | | | |
| finacal | 2920 | **24377** | 39 个 ES 模块 + 自研 UI Kit / 进度条 / K 线 canvas | DOM 少，但模块体系庞大 |
| events | 220 | 899 | 原生六页 | 34 / 2 / 5 / 4 |
| launcher | 106 | 640 | 原生 JS | 7 / 15 / 23 / 6 |
| crossborder | 47 | 477 | 原生（在 `system/crossborder/static/`） | — |
| ops | 118 | 464 | 原生 | 20 / 2 / 6 / 1 |
| gktv | 341 + 627(tv) | ~600 内联 | 原生 TV 页（单列大按钮 + focus） | 17 / 19 / 10 / 4 |
| ingest | 106 | 320 | 原生 | 10 / 5 / 11 / 0 |
| tvremote | 166 | 312 | 原生 | 5 / 8 / 12 / 8 |
| netmon | 133 | 335 | 原生 | 2 / 1 / 2 / 2 |
| scheduler | 91 | 184 | 原生 | 6 / 7 / 0 / 0 |
| agent | 80 | 167 | 原生 | 7 / 5 / 0 / 0 |
| datahub | 54 | 111 | 原生 | 2 / 2 / 0 / 0 |
| black | 43 | 0 | 纯静态 | — |
| news | 783 | ~706 内联 | 原生单页（无 JS 文件） | 7 / 41 / 10 / 3 |

### 2.2 工作台壳与移动端（不在 apps.json 前端里）

| 对象 | 规模 | 现状 | DOM 密度 |
|---|---:|---|---|
| `static/dock.js` | **6808** | 原生 JS，承载 Dock 动效 / 窗口管理 / 卡片 / 设置窗口 / Launchpad / 右键菜单 / postMessage 通道 | 102 / 134 / 143 / 53 |
| `static/agent_ball.js` | 437 | 原生 | — |
| `static/mobile/` | 2597（m.js 1603 + gk.js 641 + ai.js 251 + agent.js 102） | 原生 JS，4 个 tab + 4 个独立页面 | 13 / 4 / 20 / 9 |
| `static/index.html` | 112 | 原生壳（引用 dock.js?v=102） | — |

### 2.3 仓库外（7 个，只在此登记）

| 应用 | HTML | JS | 现状 |
|---|---:|---:|---|
| assets | 3089（4 文件） | ~14 | 大量内联 |
| career | 2001（5 文件） | 0 | 全内联 |
| accounts | 2198 | 0 | 全内联 |
| netguard | 1375 | 1613（17 文件） | Node 服务自带前端 |
| health | 227 | 1185 | `frontend/app.js` 原生 |
| housing | 1041 | 0 | 全内联 + ECharts |
| weather | 355 | 502 | **已 Vue**（`vue.global.prod.js`） |

> 仓库外代码不随本仓库版本管理，"全量重构"若包含它们，需先决定是迁进来还是就地改。

---

## 3. 工作量估算

### 口径定义

| 口径 | 含义 |
|---|---|
| **A · 壳层 Vue 化** | 保留现有业务模块与算法，只把 DOM 渲染 / 事件绑定改成 Vue 模板与响应式；继续用全局构建（不引 SFC / Vite） |
| **B · 完整组件化** | A + 转单文件组件 + Vite 构建链 + 统一组件库 / 状态管理；改动面最大 |

**人日假设**：1 人日 = 6h 有效编码 + 自测；不含需求变更、UI 重新设计、后端改动。
经验系数：原生 DOM 逻辑约 100–150 行/人日；已 Vue 的转 SFC 约 300–500 行/人日（结构已清晰）。

### 3.1 分项估算

| 档 | 应用 | 口径 A | 口径 B |
|---|---|---:|---:|
| 已 Vue 7 个 | media/gongkao/todo/diskmaster/bookmarks/password/hotlist | 0 | 12–22 |
| 原生小应用 10 个 | agent/datahub/scheduler/ops/ingest/netmon/tvremote/crossborder/black/news | 10–18 | 16–28 |
| 原生中应用 2 个 | events / launcher | 6–10 | 10–16 |
| 设备页 2 个 | gktv（TV focus）/ tvremote | 4–7 | 6–10 |
| 移动端 | static/mobile（4 JS） | 6–10 | 10–16 |
| 工作台壳 | dock.js + agent_ball.js + index.html | **20–35** | **30–50** |
| finacal | 39 模块 / 24377 行 | **25–45** | **40–70** |
| 仓库外 6 个（weather 已 Vue） | health/housing/career/assets/accounts/netguard | 14–26 | 20–36 |
| **合计** | | **85–151** | **144–248** |

### 3.2 一次性基建（两种口径都要）

| 项 | 人日 |
|---|---:|
| 构建链选型与接入（若走口径 B：Vite / 本地 vendor / 缓存版本号策略） | 3–5 |
| 组件库与主题 token 统一（3 份 UI Kit 副本合并） | 4–8 |
| 回归验收脚本补齐（当前靠 `tools/_shot_page.js` 手工截图） | 3–5 |
| **小计** | **10–18** |

> 结论数字：口径 A 约 **95–169 人日**，口径 B 约 **154–266 人日**。
> 按 1 人全职、无需求插入，A 约 4–8 个月，B 约 7–12 个月。

---

## 4. 风险点（不只是工时）

| 风险 | 说明 |
|---|---|
| **工作台壳是单点故障** | `dock.js` 承载全部桌面行为（Dock 动效、窗口 genie 最小化、自动隐藏、Launchpad、设置窗口、postMessage 通道）。Vue 化要把 143 处事件 / 53 处定时器重新挂到组件生命周期，回归面覆盖整个工作台 |
| **finacal 有自研体系** | `UIKit` + `UIProgress` + `_swr()` + K 线 canvas + 16 列表头排序 + A股/美股各页语义；这些不是"换成模板"就完事，要逐模块迁移且不能破坏排序口径等既有铁律 |
| **缓存版本号机制** | 现有 `?v=` 与动态 `import()` 的 `MOD_VER` 是强缓存对策；引入构建链后要重做 hash / 版本号策略，否则会重演"改了没生效" |
| **UI Kit 三份副本** | finacal / gongkao / media 各自独立，合并时任一处行为差异都会造成回归 |
| **设备页不可随意改** | gktv 电视浏览器可能不派发 D-pad keydown，靠 focus 移动 + Enter 触发；tvremote 按键走常驻 adb shell 管道 —— Vue 化不能碰这些底层通道 |
| **仓库外应用不受本仓库版本控制** | 改了也无法回滚，需先决定迁移策略 |

---

## 5. 我的判断与建议

**不建议全量重构。** 这些前端跑得稳，Vue 化不产生用户可感知的功能增量，只产生回归风险和 4–12 个月的工时。
"统一技术栈"本身不是收益，除非它解决了一个具体问题。

如果目标是**降低后续 AI 维护成本**（Vue 单文件组件比 `innerHTML` 拼接更好读、更好改），
按"改动频率 × 迁移难度"排序，推荐渐进路线：

| 阶段 | 做什么 | 人日 | 理由 |
|---|---|---:|---|
| P0 | 新应用一律 Vue 3 全局构建 + 本地 vendor（已是现状约定） | 0 | 禁止新增原生债务 |
| P1 | 移动端 `static/mobile/`（4 JS，2597 行） | 6–10 | 页面小、组件复用收益明显、不影响桌面 |
| P2 | 内部服务小页（agent/datahub/scheduler/ingest/ops，约 1246 行） | 5–9 | 逻辑简单，可当作规范化样板 |
| P3 | events / launcher / netmon / tvremote | 8–14 | 原生交互中等，按需做 |
| **不做** | `dock.js`、finacal 39 模块、gktv/tvremote 底层通道 | — | 收益最低、风险最高；除非有明确功能需求必须借 Vue 的能力 |

**如果老大坚持全量做**，选口径 A（壳层 Vue 化），不要一步到位上 SFC + Vite：
先迁移动端和内部小页验证流程，再评估是否值得动 dock.js 和 finacal。

---

## 6. 验收口径（若决定做）

- 每个迁完的应用：`tools/restart_app.py <id>` 后单端口 LISTENING，截图与迁移前逐页对比无布局差异。
- 桌面壳：Dock 动效、右键菜单、窗口 genie 最小化、全屏、自动隐藏、Launchpad 全部回归。
- finacal：A股/美股/期货/贵金属各 tab 排序与列口径不变，K 线与进度条行为不变。
- 前端资源：所有 `<script>` / `<link>` 带正确 `?v=`，动态 `import()` 的 `MOD_VER` 同步。
- 数据口径：`暂无数据` / `—` 的显示规则不变，不因重构引入编造值。
