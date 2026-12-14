# 待办事项 · 旅游规划 需求文档

> 版本：**v0.1（初稿，待评审）**　日期：2026-11-01
> 目标目录：`<REPO>`
> 定位：在既有 **todo 子应用（:58004）** 内新增第 6 个 tab「旅游」，把「一次旅行」从想法到成行到复盘管起来。
> 前置约束：**不新起子应用、不改端口、不动主进程**。全部落在 `system/todo/todo_api.py` + `app/todo/{index.html,app.js,style.css}` 三处。
> 参考实现风格：`plans` tab（容器 + 子结构 + 附件块）与 `goals` tab（KR 勾+进度）。

---

## 1. 背景与目标

### 1.1 背景

工作台里跟「旅行」相关的痕迹目前只有零散任务：

| 现有数据 | 位置 | 问题 |
|---|---|---|
| 任务 79「香港旅游」（子任务：签注、攻略） | `tasks` 表 | 只有两个复选框，行程、预算、住哪儿全在脑子里 |
| 任务 150「获取香港身份」+ 8 个子任务 | `tasks` 表 | 与旅游无关（是身份规划），但都堆在同一个列表里 |
| 任务 111「旅游app」 | `tasks` 表 | 想法，未落地 |

真实的痛点不是「缺一个待办」，而是：

1. **行程只在脑子里**。5 天香港每天去哪、几点、怎么走，全凭临场决定；临时要改就只有微信聊天记录可查。
2. **钱算不清**。机票酒店门票餐饮，订的时候一笔一笔，回来只知道「大概花了一万多」。
3. **行前漏东西**。签注、转换插头、八达通、保险——每次都是出发前一晚想起来的。
4. **行程里的「要办的事」和「要去的地方」混在一起**。订酒店是任务，太平山顶是行程，现在只能都塞进待办列表，越用越乱。

### 1.2 目标

| 编号 | 目标 | 验收口径 |
|---|---|---|
| G1 | 一次旅行可建档并一眼看全 | 新建行程填「标题 / 目的地 / 起止日期」三项即可用；卡片上能直接看到 天数、日期、预算进度、待办完成数 |
| G2 | 按天排行程，录入要快 | 给一个 5 天行程排满 20 条，纯键盘操作 ≤ 3 分钟；新增一条平均 ≤ 3 次点击 + 1 次回车 |
| G3 | 钱能算清 | 分类预算（计划/实际）自动合计；卡片与详情两处数字必须一致（同一口径） |
| G4 | 不漏东西 | 行前清单分组勾选，未勾项数直接显示在卡片上 |
| G5 | 与待办打通但不重复 | 行程里能一键把「订酒店」生成一条带截止日期的任务；任务列表能看出它属于哪个行程 |
| G6 | 不拖慢现有页面 | 新增 tab 后 `GET /bootstrap` 用时增幅 ≤ 30ms。**实测基线（2026-11-01）**：5 次采样 17.6 / 20.2 / 23.7 / 24.7 / 24.8 ms，响应体 86.3 KB（33 任务 / 8 笔记 / 9 目标 / 3 计划 / 5 打卡） |
| G7 | 不编造数据 | 不显示任何未经用户输入或本地数据计算的数字（汇率、天气、票价一律不猜） |

### 1.3 非目标（v1 不做）

- ❌ **不做第二套任务系统**。行程里的待办就是 `tasks` 表里的任务，靠 `trip_id` 归属，不另建一套。
- ❌ **不接外部实时数据**：不抓机票/酒店价格、不查汇率、不调地图 API 算路线。v1 全部手工录入。
- ❌ **不做协作与分享**：不做多用户、不做链接分享、不做导出长图（M3 再议）。
- ❌ **不做记账**。预算只到「分类 × 计划/实际」两档，不做逐笔流水（那是 finacal 的活）。
- ❌ **不做签证/入境政策查询**。需要政策的走笔记或参考链接，不让本模块编答案。

---

## 2. 现状与可复用件

### 2.1 待办现有结构

| Tab | key | 数据表 | 形态 |
|---|---|---|---|
| 任务 | `tasks` | `tasks`（自关联父子） | 树形列表 + 展开面板 |
| 笔记 | `notes` | `notes` | 卡片列表 + 编辑器 |
| 目标 | `goals` | `goals` + `goal_krs` | 卡片 + KR 进度 |
| 计划 | `plans` | `plans` + `plan_okrs` + `plan_quarters` | 卡片 + O/KR + 季度 |
| 打卡 | `dailies` | `dailies` + `daily_logs` | 卡片 + 今日勾选 |

### 2.2 直接复用的东西（不重写）

| 能力 | 现状 | 复用方式 |
|---|---|---|
| 附件（参考链接 / 图片 / 时间轴） | `AttachBox` 组件 + `files` 表 + `OWNER_TABLES` | `OWNER_TABLES` 加 `trip` / `trip_item` 两条即可挂上 |
| 弹窗表单 | `sheet` 对象 + `index.html` 里的 `<template v-if="sheet.kind === 'x'">` | 新增 `kind: 'trip'` / `'trip_item'` |
| 任务创建 | `POST /tasks` | 加 `trip_id` 字段即可反向挂靠 |
| 图标 | `index.html` 顶部 `<symbol id="i-*">` | 新增 `#i-trip`、`#i-plane`、`#i-hotel` |
| 强调色体系 | `THEMES` 对象 → `--accent/-deep/-soft` | 加 `trips` 一套 |
| 提示 | `showToast()` | 直接用 |

### 2.3 架构约定（必须遵守）

- 后端单个 `todo_api.py`，路由全部挂在 `bp` 上，**没有 `/api` 前缀**（前端同源相对路径）。
- 建表/加列写在 `init_db()` 里，**用 `CREATE TABLE IF NOT EXISTS` + `PRAGMA table_info` 判断后 `ALTER TABLE ADD COLUMN`**，不写独立迁移脚本。
- 时间统一用本地时间字符串（`YYYY-MM-DD` / `HH:MM`），不用时间戳。
- 所有金额用「整数分」还是「浮点」？**沿用现有风格：`REAL`，展示时保留 2 位**（不引入货币库）。
- 前端无构建，`app.js` 是单文件 Options API，改完刷新即可生效，**不用重启服务**。

---

## 3. 用户场景

| # | 场景 | 触发 | 期望 |
|---|---|---|---|
| S1 | 周末短途（2 天，近郊） | 周四想起来 | 2 分钟建个档，排 6 条行程，勾一下清单就出门 |
| S2 | 香港 5 天（含签注、港币、八达通） | 提前 1–2 个月 | 建档 → 排每天行程 → 把「办签注 / 订酒店」提成任务带截止日 → 预算按分类填 → 出发前看清单 |
| S3 | 出国 8–10 天（多币种） | 提前 3 个月 | 同上，但预算按原币记 + 备注折算（v1 不自动换算） |
| S4 | 旅行结束 | 回来之后 | 行程标「已结束」归档，卡片移出主列表；预算里对照「计划 vs 实际」 |

---

## 4. 功能需求

### 4.1 行程列表（tab 主视图）

**卡片内容（一行一张卡，与 plans 卡片同风格）**

```
┌──────────────────────────────────────────────────────────────┐
│ 香港 5 天 · 太平山顶/迪士尼      规划中   2026-12-20 → 12-24  │
│ ▓▓▓▓▓▓▓░░░  D3/5 · 14 条行程 · 待办 3/5 · 预算 ¥8,200/¥12,000│
│ [今天]                                                       │
└──────────────────────────────────────────────────────────────┘
```

| 元素 | 规则 |
|---|---|
| 标题 | 用户填，≤ 60 字 |
| 状态胶囊 | `构想` 灰 / `规划中` 蓝 / `已定档` 绿 / `进行中` 橙 / `已结束` 淡灰 |
| 日期区间 | `start_date → end_date`；只填开始日则显示「N 天待定」 |
| 进度 | `已完成行程条目 / 总条目`；无条目时显示「未排行程」 |
| 待办 | `已完成 / 总数`，指向 `trip_id` 的任务；0 条时不显示 |
| 预算 | `已花 / 预算`；预算为空时只显示「已花 ¥x」；都为 0 时整块不显示 |
| 排序 | ① `进行中` ② `已定档`（按开始日升序）③ `规划中` ④ `构想` ⑤ `已结束`（按结束日倒序）。同级按开始日升序，无日期排最后 |
| 默认过滤 | 已结束的行程折叠进「已结束 N 个」分组，默认收起 |
| 搜索 | 命中 标题 / 目的地 / 行程条目标题 |

**交互**

- 点标题或「编辑」→ 行程弹窗；点卡片主体 → 展开详情面板（inline，不跳页）。
- 顶部「＋ 新建行程」由现有 `openAdd()` 分派（`tab === 'trips'` → `openTripAdd()`）。

### 4.2 行程详情（卡片展开区）

三段式，上下排列（不做左右分栏，窄窗口会崩）：

**① 天切换条**

```
[全程] [D1 12-20 五] [D2 12-21 六] [D3 12-22 日] … [+ 加一天]
```

- 天由 `start_date` + `end_date` 推出来；没填日期时按已录入条目的最大 `day_index` 补。
- 点某一天 → 下面时间轴只显示当天；点「全程」→ 按天分组全部展开。
- 每天右侧可编辑「当天主题」（如「太平山顶 + 中环」），存 `trip_days.title`。
- 「＋ 加一天」：日期已知时不显示（天数由日期决定）；日期未知时手动 +1 天。

**② 当天时间轴**

```
  09:30  ┃● 中环 · 大馆              🚇 交通  ⏱2h   ¥0      已排
  12:30  ┃● 九记牛腩（午餐）          🍜 餐饮  ⏱1h   ¥120    已订
  15:00  ┃○ 太平山顶缆车             🎫 门票  ⏱3h   ¥90     想去
   ──────┃  未定时间（拖拽/手动排）
```

| 字段 | 必填 | 说明 |
|---|---|---|
| 时间 | 否 | `HH:MM`；空 = 未定，排在当天最后 |
| 标题 | 是 | ≤ 80 字 |
| 类型 | 否 | 景点 / 餐饮 / 交通 / 住宿 / 购物 / 活动 / 其他（决定图标与颜色） |
| 地点 | 否 | 纯文本（v1 不做地图） |
| 时长 | 否 | 分钟数，用于显示「⏱2h」 |
| 花费 | 否 | 数值 + 币种（默认行程币种） |
| 状态 | 是 | `想去` / `已订` / `已玩` 三档，默认「想去」 |
| 备注 | 否 | ≤ 200 字 |

- 条目行右侧：编辑 / 删除；左侧勾选 = 切「已玩」。
- 同一 `day_index` 内排序：`time` 升序（空在后）→ `sort_order` → `id`。

**③ 底部三块（折叠式，默认只展开「待办」）**

- **待办**：列出 `trip_id` = 本行程的任务，可勾完成；「＋ 加一条」= 快速建任务（标题 + 截止日），复用 `POST /tasks`。
- **预算**：6 类固定分类（交通 / 住宿 / 餐饮 / 门票 / 购物 / 其他），两列数字（计划 / 实际）+ 底部合计。
- **清单**：分组（证件 / 衣物 / 电子 / 药品 / 其他），逐条勾选，未勾数显示在组标题。

- 最下方挂 `attach-box`（`otype='trip'`），放参考链接与图片（攻略、机酒确认单截图）。

### 4.3 行程弹窗（新建 / 编辑）

| 字段 | 控件 | 默认 |
|---|---|---|
| 标题 | input ≤ 60 | 空（必填） |
| 目的地 | input ≤ 40 | 空 |
| 开始 / 结束日期 | date × 2 | 空；只填开始 → 按 1 天算 |
| 状态 | 5 个胶囊 | 新建默认「构想」；有开始日期自动升「规划中」 |
| 币种 | 下拉（CNY / HKD / USD / JPY / EUR / 其他→手填） | CNY |
| 预算总额 | number | 空 |
| 备注 | textarea 3 行（复用已完成的多行备注 + `field-sizing`） | 空 |
| 参考链接 | 复用昨天刚做的多条链接字段（`sheet.form.links` + `syncTaskLinks` 同款） | 空 |

> 链接字段抽成公共方法（`blankLink / extractUrls / guessTitle / tidyLink / onLinkPaste`）复用，`syncOwnerLinks(otype, oid)` 参数化 otype，别复制两份。

### 4.4 待办打通规则

| 方向 | 行为 |
|---|---|
| 行程 → 任务 | 详情里「＋ 加一条」：`POST /tasks {title, due, trip_id}`。任务标题自动加前缀「[行程名]」？**不加**，改用列表里的小标签显示归属，避免标题变长 |
| 任务 → 行程 | 任务弹窗加「所属行程」下拉（空 / 各行程），`PATCH /tasks/<id> {trip_id}` |
| 完成联动 | 任务完成 → 行程卡片「待办 3/5」实时变，不额外做「行程完成度」二次计算 |
| 删除行程 | 任务不删，只把 `trip_id` 置 0（避免误删一堆任务） |

### 4.5 与现有数据的迁移

- 任务 79「香港旅游」以及它的两个子任务**保持原样不动**。文档只约定：等 M2 上线后手工把「签注 / 攻略」挂到新建的香港行程上（`trip_id`），不写自动迁移脚本。
- 不为「旅游」预置任何示例行程。

---

## 5. 数据模型

### 5.1 新增表

```sql
-- 行程主表
CREATE TABLE IF NOT EXISTS trips (
    id           INTEGER PRIMARY KEY AUTOINCREMENT,
    title        TEXT    NOT NULL DEFAULT '',
    dest         TEXT    NOT NULL DEFAULT '',          -- 目的地（纯文本）
    start_date   TEXT    NOT NULL DEFAULT '',          -- YYYY-MM-DD，空 = 未定档
    end_date     TEXT    NOT NULL DEFAULT '',
    status       TEXT    NOT NULL DEFAULT 'idea',      -- idea/planning/fixed/ongoing/done
    currency     TEXT    NOT NULL DEFAULT 'CNY',
    budget_total REAL    NOT NULL DEFAULT 0,           -- 0 = 未设预算
    people       INTEGER NOT NULL DEFAULT 1,           -- 出行人数（仅展示用）
    note         TEXT    NOT NULL DEFAULT '',
    sort_order   INTEGER NOT NULL DEFAULT 0,
    created_at   TEXT    DEFAULT (datetime('now','localtime')),
    updated_at   TEXT    DEFAULT (datetime('now','localtime'))
);

-- 每天的主题（懒创建：没写过主题就没有行）
CREATE TABLE IF NOT EXISTS trip_days (
    id        INTEGER PRIMARY KEY AUTOINCREMENT,
    trip_id   INTEGER NOT NULL,
    day_index INTEGER NOT NULL,                        -- 第几天，1 起
    title     TEXT    NOT NULL DEFAULT '',
    note      TEXT    NOT NULL DEFAULT '',
    UNIQUE(trip_id, day_index)
);

-- 行程条目
CREATE TABLE IF NOT EXISTS trip_items (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    trip_id     INTEGER NOT NULL,
    day_index   INTEGER NOT NULL DEFAULT 1,
    time        TEXT    NOT NULL DEFAULT '',           -- HH:MM，空 = 未定
    title       TEXT    NOT NULL DEFAULT '',
    kind        TEXT    NOT NULL DEFAULT 'sight',      -- sight/food/trans/hotel/shop/act/other
    place       TEXT    NOT NULL DEFAULT '',
    minutes     INTEGER NOT NULL DEFAULT 0,            -- 预计时长，0 = 未填
    cost        REAL    NOT NULL DEFAULT 0,
    status      TEXT    NOT NULL DEFAULT 'idea',       -- idea/booked/done
    note        TEXT    NOT NULL DEFAULT '',
    sort_order  INTEGER NOT NULL DEFAULT 0,
    created_at  TEXT    DEFAULT (datetime('now','localtime'))
);

-- 预算（每个行程固定 6 行，懒创建）
CREATE TABLE IF NOT EXISTS trip_budget (
    id        INTEGER PRIMARY KEY AUTOINCREMENT,
    trip_id   INTEGER NOT NULL,
    category  TEXT    NOT NULL,                        -- trans/stay/food/ticket/shop/other
    plan      REAL    NOT NULL DEFAULT 0,
    actual    REAL    NOT NULL DEFAULT 0,
    UNIQUE(trip_id, category)
);

-- 行前清单
CREATE TABLE IF NOT EXISTS trip_checklist (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    trip_id    INTEGER NOT NULL,
    grp        TEXT    NOT NULL DEFAULT '其他',        -- 证件/衣物/电子/药品/其他
    title      TEXT    NOT NULL DEFAULT '',
    done       INTEGER NOT NULL DEFAULT 0,
    sort_order INTEGER NOT NULL DEFAULT 0
);

CREATE INDEX IF NOT EXISTS idx_trip_items ON trip_items(trip_id, day_index);
```

### 5.2 既有表改动

```sql
-- init_db() 里按 PRAGMA table_info 判断后加
ALTER TABLE tasks ADD COLUMN trip_id INTEGER NOT NULL DEFAULT 0;
```

> 不加外键、不建关联表：库本身没开外键，全项目靠「显式清理」维持一致（见 `_purge_orphan_files`）。删行程时手动 `UPDATE tasks SET trip_id=0`。

### 5.3 统计口径（唯一事实源，后端算）

| 指标 | 算法 |
|---|---|
| `day_count` | 有起止日期：`end - start + 1`；只有一个日期：1；都没有：`max(items.day_index, 1)` |
| `item_total` / `item_done` | `COUNT(*)` / `COUNT(status='done')` |
| `task_total` / `task_done` | 按 `tasks.trip_id` 统计 |
| `budget_plan` | `SUM(trip_budget.plan)`，为空则回退 `trips.budget_total` |
| `budget_actual` | `SUM(trip_budget.actual)` |
| `check_open` | `COUNT(trip_checklist WHERE done=0)` |

> 前端只渲染，不二次计算——避免卡片和详情两处数字对不上。

---

## 6. 接口清单

| 方法 | 路径 | 说明 |
|---|---|---|
| GET | `/bootstrap` | 新增 `trips` 数组，**列表级摘要**（不含 items/budget/checklist 明细） |
| GET | `/trips/<id>` | 行程详情：trip + days + items + budget + checklist + 关联任务 |
| POST | `/trips` | 新建（title 必填） |
| PATCH | `/trips/<id>` | 改任意字段（含 status） |
| DELETE | `/trips/<id>` | 删行程 → 同时删 days/items/budget/checklist + `UPDATE tasks SET trip_id=0` + `_purge_orphan_files` |
| POST | `/trips/<id>/items` | 加条目 |
| PATCH | `/trip-items/<id>` | 改条目（含改天：传 `day_index`） |
| POST | `/trip-items/<id>/move` | 拖拽排序（`day_index` + `sort_order`） |
| DELETE | `/trip-items/<id>` | 删条目 |
| PATCH | `/trips/<id>/days/<n>` | 改当天主题（无行则创建） |
| PUT | `/trips/<id>/budget` | 整体提交 6 行（前端改完一次性存，避免 6 次请求） |
| POST | `/trips/<id>/checklist` | 加清单项 / 批量导入模板 |
| PATCH | `/trip-checklist/<id>` | 勾选 / 改标题 |
| DELETE | `/trip-checklist/<id>` | 删清单项 |
| — | `/files/trip|trip_item/...` | 复用现有附件接口，只加 `OWNER_TABLES` 两个 key |

**懒加载约定**：`/bootstrap` 只带行程摘要；展开详情时才 `GET /trips/<id>`，结果缓存在前端 `tripDetail[id]`，改动后失效重取。理由见 §8 风险 R1。

---

## 7. 前端改动清单（文件级）

### 7.1 `app/todo/index.html`

| 位置 | 改动 |
|---|---|
| `<symbol>` 区 | 新增 `#i-trip`（指南针）、`#i-plane`、`#i-bed`、`#i-ticket` |
| 主卡片 | 新增 `<template v-if="tab === 'trips'">` 区块（卡片列表 + 详情面板） |
| 弹窗区 | 新增 `<template v-if="sheet.kind === 'trip'">` 与 `'trip_item'` |
| 任务弹窗 | 加「所属行程」下拉 |

### 7.2 `app/todo/app.js`

| 位置 | 改动 |
|---|---|
| `THEMES` | 加 `trips: { accent: '#0d9488', deep: '#0a7a70', soft: '#e4f7f4' }` |
| `data.tabs` | 在 `plans` 后插 `{ k: 'trips', label: '旅游', color: THEMES.trips.accent }` |
| `data` | 加 `trips: []`、`tripDetail: {}`、`tripDay: 0`（0=全程）、`tripsClosed: false` |
| `computed` | `navSub` / `pageTitle` / `eyebrow` / `addLabel` / `searchPlaceholder` / `badge` 各加 `trips` 分支；新增 `filteredTrips`、`tripStatusText`、`tripBudgetText` |
| `methods` | `openTripAdd / openTripEdit / saveTrip / delTrip / openTrip(id) / loadTripDetail(id)`、条目 4 个（增删改移）、`patchTripDay`、`saveTripBudget`、清单 3 个、`tripToTask` |
| 链接字段 | 把昨天的 `blankLink…syncTaskLinks` 参数化为 `syncOwnerLinks(otype, oid)`，任务与行程共用 |

### 7.3 `app/todo/style.css`

- `.trip` 卡片系列（复用 `.plan` 的间距与圆角，只换配色与内部布局）
- `.trip-daybar`（横向滚动 + 胶囊）、`.trip-tl`（时间轴，左侧时间列固定宽度 `52px`）
- `.trip-kind-*`（7 种类型的颜色点）
- 窄窗口：`@media(max-width: 640px)` 时间列缩到 44px、地点列隐藏

### 7.4 `system/todo/todo_api.py`

- `init_db()` 加 5 张表 + `tasks.trip_id` 列
- `OWNER_TABLES` 加 `"trip": "trips"`、`"trip_item": "trip_items"`
- 新增 `_trip_summary()` / `_trip_detail()` / `_trip_delete_cascade()`
- `bootstrap` 里挂 `trips`
- `_task_body()` 支持 `trip_id`；`_task_node()` 输出带 `trip_id`（前端做归属标签）

---

## 8. 风险与对策

| # | 风险 | 影响 | 对策 |
|---|---|---|---|
| R1 | `bootstrap` 一次全返回，行程带 items 会迅速膨胀 | 首屏变慢、G6 不达标 | 列表只给摘要，详情走 `GET /trips/<id>` 懒加载（已在 §6 约定） |
| R2 | 与 `plans` / `goals` 功能重叠，用户不知道往哪记 | 数据割裂 | 文档层面划清：`plans` = 长期目标拆解，`trips` = 有起止日期的一次事件 |
| R3 | 行程条目越记越多，界面变成长列表 | 不好用 | 默认按天切，只渲染当前天；「全程」最多展开 10 天，超出提示切天 |
| R4 | 多币种直接相加得错误总额 | 数字失真（违反 G7） | v1 单行程单币种；不同币种的条目在合计处**标红提示「含 2 种币种，未换算」**，不静默相加 |
| R5 | 日期改短后，超出的天里的条目「消失」 | 数据看起来丢了 | `PATCH /trips` 缩小日期时，把越界条目的 `day_index` 夹到最后一天，并 toast 提示「N 条行程已并入 D{last}」 |
| R6 | 删行程连带删任务，误操作 | 数据丢失 | 删行程**不删任务**，只解绑；且删除前二次确认文案写明「关联的 N 条任务会保留」 |

---

## 9. 里程碑

| 版本 | 范围 | 验收口径 | 依赖 |
|---|---|---|---|
| **M1（可用）** | 行程 CRUD + 列表卡片 + 详情 + 天切换 + 行程条目 CRUD + 附件 | 能在 3 分钟内录完一次 5 天 20 条的香港行程；刷新后数据不丢；`/bootstrap` 用时 ≤ 基线 + 30ms | 无 |
| **M2（完整）** | 预算 6 分类 + 行前清单 + 任务打通（双向）+ 归属标签 | 预算合计与卡片一致；勾任务后卡片待办数实时变；删行程任务保留 | M1 |
| **M3（顺手）** | 清单模板（按天数/目的地预置）、预算「按条目汇总」、已结束归档视图、打印/导出 PDF | 模板一键生成 ≥ 8 条常见项；导出 PDF 走 `chrome --headless=new --print-to-pdf`（照抄 career 的做法） | M2 |
| **P2（待议）** | 天气（接 `:58010/weather`，与桌面时钟同源）、地图跳转、行程复制、手机端 `/api/m/` 代理 | — | 未排期 |

---

## 10. 待确认项（需要拍板）

| # | 问题 | 选项 | 我的建议 |
|---|---|---|---|
| Q1 | 行程条目要不要「地图/坐标」？ | A. 只要文本地点（v1）　B. 存经纬度 + 跳外部地图 | **A + 一个「在地图中打开」的文字搜索链接**（不算数据源，只是跳转） |
| Q2 | 待办与行程的关系做到哪一步？ | A. 只做 `trip_id` 归属 + 快速建任务　B. 双向同步、任务完成自动更新行程 | **A**。B 会让两套东西互相耦合，改一处崩两处 |
| Q3 | 预算「实际花费」怎么来？ | A. 手填 6 个分类　B. 由行程条目的 cost 自动汇总　C. 两者结合（自动汇总为初值，可手改） | **C**，但汇总按钮放 M3，M2 先手填 |
| Q4 | 最需要先看的是「当天行程」还是「全览」？ | A. 默认展开全程　B. 默认停在「今天/出发日」 | **B**。旅行中打开就是要看今天干嘛 |
| Q5 | 卡片密度 | A. 一张卡 3 行（信息全）　B. 一行带过（像任务列表） | **A**，跟 `plans` 卡片保持一致 |

---

## 11. 验收清单（M1 + M2 合并后逐条打勾）

- [ ] 新建行程只填标题也能存，卡片显示「未定档 · 未排行程」
- [ ] 填 12-20 → 12-24 后，天切换条出现 D1–D5，日期正确（含跨月）
- [ ] D3 加 3 条行程，刷新后仍在 D3，时间排序正确（空时间在最后）
- [ ] 改结束日期为 12-22，越界条目并入 D3 且有提示，无数据丢失
- [ ] 预算填 6 类，卡片与详情合计一致
- [ ] 行程里「＋ 加一条」建的任务，在任务 tab 里能看到「香港 5 天」标签
- [ ] 任务勾完成，行程卡片「待办 3/5」→「4/5」
- [ ] 删行程后，关联任务还在，`trip_id` 归 0
- [ ] 行程挂 2 条参考链接 + 1 张确认单截图，展开能看到、能点开
- [ ] 窄窗口 640px 下无横向滚动条、时间轴不错位
- [ ] `GET /bootstrap` 用时与改动前对比 ≤ +30ms
