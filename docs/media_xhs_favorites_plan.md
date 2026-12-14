# media「小红书收藏总结」开发方案

> 状态：**已实现（P1–P3 + 单篇提炼）**。目标：在 **媒体中心（media :58005）** 新增一个「小红书收藏」tab，
> 自动读取当前登录账号的**收藏笔记**，抓取正文并**用 LLM 汇总**（单篇摘要 + 周期性主题汇总 + 单篇提炼成待办），
> 让"我收藏了什么、这些收藏透露出我关心什么、哪几篇能直接变成行动"变成可扫一眼看的东西。
>
> **落地结果（2026-10-12）**：Cookie 账号「沧浪拾语」，收藏 2000 篇，已抓正文 150、已摘要 40，
> 剩 1850 篇按每日 300 上限增量补齐（约 7 天）。前端探针 `tools/probe_xhs_fav_tab.py` 16/16 通过。

---

## 1. 目标与范围

### 1.1 要做的

| 模块 | 解决的问题 | 输出 |
|------|-----------|------|
| A. 收藏列表 | 我的收藏都有什么 | 封面/标题/作者/点赞/类型/是否有正文，可搜索筛选 |
| B. 单篇摘要 | 这一篇到底讲了什么 | 1~2 句摘要 + 3~5 个标签 + 内容类型归类 |
| C. 主题汇总（Digest） | 我这个周期都在收藏什么 | 主题分布 + N 条要点 + 值得深挖的几篇 + 可转选题方向 |
| D. 同步与登录 | 数据从哪来、多久更新 | Cookie 状态 / 扫码登录 / 同步进度 / 节流参数 |

### 1.2 非目标（明确不做）

- **不做任何写入/互动动作**：不点赞、不评论、不发布、不取消收藏。整条链路只读。
- **不抓非本人收藏**：只读当前 Cookie 登录账号自己的收藏。
- **不做浏览器自动化兜底（V1）**：先用现成接口；接口若失效，见 §9 的兜底预案再决定。
- **不做实时**：收藏是低频行为，默认每日一次 + 手动触发即可。

---

## 2. 可行性调研结论（已核过代码）

### 2.1 好消息：接口和登录态都已存在，不用从零造

media 后端**已经**集成小红书抓取能力，全部现成：

| 已有资产 | 位置 | 说明 |
|---------|------|------|
| 采集模块 | `system/media/backend/server_modules/xhs_spider.py` | 已封装搜索/笔记详情/用户笔记/**扫码登录**，路由前缀 `/api/xhs/spider/*` |
| 底层 SDK | `system/media/Spider_XHS`（软链到 `personal/media/Spider_XHS`） | 完整的小红书 PC 端 API 封装 |
| **收藏接口** | `Spider_XHS/apis/xhs_pc_apis.py:439` | **`get_user_all_collect_note_info(user_url)` 已实现**，走 `/api/sns/web/v2/note/collect/page`，自动翻页 |
| 登录态 | `Spider_XHS/.env` 的 `COOKIES` | 当前 601 字符，含 `web_session` / `a1` / `webId` 等关键字段 |
| LLM 能力 | `server_modules/glm_hotspot_publish.py:39` `call_glm_chat(...)` | 支持 `response_format={"type":"json_object"}`，多 provider 自动降级 |
| JSON 助手 | `server_modules/value_analysis.py:156` `_llm_json(...)` | 直接复用，省得重写解析兜底 |
| 存储 | `data/media/media_publisher.db` → `app_settings` / 各业务表 | 沿用 `get_db()`（`core.py:5`） |

也就是说：**核心能力已经躺在仓库里，只是没暴露成"收藏"这条链路。** 这是个增量开发，不是新造轮子。

### 2.2 三个必须正视的坑

1. **接口可用性没实测过。** `Spider_XHS` 里写了收藏接口 ≠ 2026-10 还能用。小红书对收藏接口有过调整（`v1` → `v2`），且收藏属于高度反爬接口。**这是本方案唯一的 P0 未知项，必须先做半天 spike 验证。**
2. **列表接口只给"卡片"，不给正文。** `collect/page` 返回的是 `note_card`（标题 / 封面 / 点赞 / 作者），**没有 `desc` 正文**。要摘要就必须逐篇再调 `spider.spider_note(url)` 拿详情 —— N 篇 = N 次请求，**必须节流**，否则大概率触发风控。
3. **现有 Cookie 可能已过期。** `.env` 的 mtime 是 **8 月 16 日**，距今约 2 个月。小红书 Cookie 通常活不了这么久。首次跑通前需要重新扫码（好在扫码登录已经做好了，点按钮就行）。

### 2.3 一个能力缺口

`Spider_XHS` **没有收藏夹分组（专辑/board）接口**，只有一条扁平的"全部收藏"流。
→ V1 就按扁平流做；如果用户实际是按专辑分类收藏的，V2 再补分组接口（需要新抓 `/api/sns/web/v1/...board...`，属于增量调研）。

---

## 3. 架构总览

完全沿用 media 现有约定（与 `value_analysis.py` / `risk_rules.py` 一致），**零新增依赖、零架构新概念**。

```
┌─ 前端 app/media/ (Vue 3, 单页 + 侧边栏切换) ─────────────────────────┐
│  sidebar 新增一项：{ key:'xhs_fav', label:'小红书收藏' }              │
│  index.html 新增 <template v-if="page === 'xhs_fav'">               │
│  页内三个 tab：收藏列表 / AI 汇总 / 同步设置                          │
└───────────────────────────┬─────────────────────────────────────────┘
                            │ fetch /api/xhs/fav/*   (复用 app.js 的 api())
┌───────────────────────────▼─────────────────────────────────────────┐
│  后端 system/media/backend/server_modules/xhs_fav.py   ← 新增        │
│   · 复用 _get_xhs_spider()（xhs_spider.py，含 Cookie 缓存/失效提示）  │
│   · 复用 call_glm_chat / _llm_json（汇总）                           │
│   · 复用 get_db() / app_log() / detect_risk_terms()                 │
│   · 同步任务跑在后台线程 + 内存进度态（照抄 _xhs_login 的写法）        │
└───────────────────────────┬─────────────────────────────────────────┘
                            │
        ┌───────────────────┼────────────────────┐
        ▼                   ▼                    ▼
  Spider_XHS           media_publisher.db     LLM 渠道
  collect/page +       xhs_favorites          （b.ai / agnes，
  笔记详情             xhs_fav_summaries       按 llm.json 收口）
```

### 3.1 后端改动点（精确到行）

| 文件 | 改动 |
|------|------|
| `server_modules/xhs_fav.py` | **新建**，整个功能的后端 |
| `backend/server.py:77` `_SERVER_MODULES` | 元组**末尾追加** `"xhs_fav.py"`（必须排在 `xhs_spider.py` / `glm_hotspot_publish.py` / `value_analysis.py` 之后，才能用到它们注入共享命名空间的函数） |
| `server_modules/core.py:12` `init_db()` | 追加 3 张表的 `CREATE TABLE IF NOT EXISTS` |

> ⚠️ 遵守 media 的两条铁律（历史上都踩过）：
> ① `server_modules/*.py` 是 `exec` 进**同一个 globals** 的 —— 顶层常量名一律加 `XHSFAV_` 前缀，避免遮蔽别人（`PLATFORM_NAMES` 曾被覆盖过）；
> ② 顶层写 `import datetime` **模块本体**，用 `datetime.datetime.now()`，别 `from datetime import datetime`（曾让 daily_pipeline 集体 500）。

### 3.2 前端改动点（精确到行）

| 文件 | 改动 |
|------|------|
| `assets/app.js:37` `menus` | 新增 `{ key:'xhs_fav', label:'小红书收藏', icon: navIcons.xhsFav }`，排在 `topic` 之后、`settings` 之前 |
| `assets/app.js:30` 附近 `navIcons` | 加一个书签/星标 SVG 图标 |
| `assets/app.js:1738` `loadPageDataNow` | 新增 `if (key === 'xhs_fav') { await runPageTasks([loadXhsFavStatus, loadXhsFavList], options); return }` |
| `assets/app.js:5703` setup 返回对象 | 追加新的 refs / 函数 |
| `index.html:2370` 附近 | 新增 `<template v-if="page === 'xhs_fav'">` 整块 |
| `assets/style.css` | 新增 `.xhs-fav-*`（**优先复用** `.card` / `.metric-sub` / `.settings-tabs` / `.settings-tab`，样式表 3089 行已有） |
| `index.html:10, 3659` | **必须 bump `?v=`**（改 `app.js` / `style.css` 不 bump 会被浏览器缓存，页面表现为"改了没生效"） |

---

## 4. 数据模型（SQLite，库：`data/media/media_publisher.db`）

### 4.1 `xhs_favorites` —— 收藏条目主表

```sql
CREATE TABLE IF NOT EXISTS xhs_favorites (
  note_id        TEXT PRIMARY KEY,          -- 小红书笔记 ID
  title          TEXT,                      -- 列表接口的 display_title
  author         TEXT,
  author_id      TEXT,
  note_type      TEXT,                      -- 图文 / 视频
  cover          TEXT,                      -- 封面 URL
  url            TEXT,                      -- 带 xsec_token 的链接（会过期，仅作跳转）
  liked_count    TEXT,                      -- 注意：接口给的是 "1.2万" 这种字符串
  desc           TEXT,                      -- 正文（详情接口才有，★ 增量补）
  tags_json      TEXT,                      -- ["tag1","tag2"]
  images_json    TEXT,
  content_hash   TEXT,                      -- 正文哈希，变了才重跑摘要
  summary_json   TEXT,                      -- 单篇摘要：{summary, tags, category, intent}
  summary_at     TEXT,
  board_name     TEXT,                      -- 收藏夹分组（V1 恒为 ''，V2 填）
  first_seen_at  TEXT NOT NULL,             -- 首次入库时间
  last_sync_at   TEXT NOT NULL,             -- 最近一次在列表里见到
  detail_status  TEXT DEFAULT 'pending'     -- pending | ok | failed | gone
);
CREATE INDEX IF NOT EXISTS idx_xhs_fav_status ON xhs_favorites(detail_status);
CREATE INDEX IF NOT EXISTS idx_xhs_fav_first  ON xhs_favorites(first_seen_at);
```

### 4.2 `xhs_fav_summaries` —— 汇总结果缓存

```sql
CREATE TABLE IF NOT EXISTS xhs_fav_summaries (
  id           INTEGER PRIMARY KEY AUTOINCREMENT,
  scope        TEXT NOT NULL,      -- 'digest'（周期汇总）；单篇摘要存在主表 summary_json
  scope_key    TEXT NOT NULL,      -- '2026-W41' / '2026-10' / 'all'
  result_json  TEXT NOT NULL,
  model        TEXT,
  source_count INTEGER,            -- 参与了这一版汇总的笔记数
  generated_at TEXT NOT NULL
);
CREATE UNIQUE INDEX IF NOT EXISTS idx_xhs_fav_sum_uniq ON xhs_fav_summaries(scope, scope_key);
```

### 4.3 `xhs_fav_sync_state` —— 同步游标与统计（键值表）

```sql
CREATE TABLE IF NOT EXISTS xhs_fav_sync_state (
  key        TEXT PRIMARY KEY,   -- last_full_sync_at / total_seen / detail_done / last_error / daily_fetch_date / daily_fetch_count
  value      TEXT,
  updated_at TEXT
);
```

> 节流计数（`daily_fetch_count`）必须落盘不能只放内存 —— media 重启频繁，内存态会导致"每天上限"形同虚设。

---

## 5. 后端 API 设计

统一前缀 `/api/xhs/fav/`，返回结构统一 `{ok, msg, data}`。

| 方法 | 路径 | 作用 |
|------|------|------|
| GET | `/api/xhs/fav/status` | Cookie 是否有效 + 收藏总数/已抓正文/待抓/上次同步时间/今日已抓次数（页面顶部状态条一次拿全） |
| POST | `/api/xhs/fav/sync/start` | 启动后台同步。body：`{mode:'list'\|'detail'\|'all', limit:60}`；已有任务在跑时返回 `{ok:false}` 不重复起 |
| GET | `/api/xhs/fav/sync/status` | 同步进度：`{running, phase, done, total, msg, started_at}`（前端 2s 轮询） |
| POST | `/api/xhs/fav/sync/cancel` | 请求中断（线程检查标志位后退出，不强杀） |
| GET | `/api/xhs/fav/list` | 分页列表。query：`page,size,q,filter=all\|with_desc\|no_desc\|note\|video,sort=new\|liked` |
| POST | `/api/xhs/fav/summarize` | 触发单篇/批量摘要。body：`{note_ids:[...]}` 或 `{mode:'missing', limit:20}` |
| POST | `/api/xhs/fav/digest` | 生成周期汇总。body：`{scope_key:'2026-W41'\|'all', force:0}` |
| GET | `/api/xhs/fav/digest` | 读缓存的汇总（无则 `null`，不自动跑 LLM） |
| POST | `/api/xhs/fav/export` | （P2）把汇总导出为 Markdown / 推进「选题中心」的 `preferred_topics` |

**设计取舍**：`sync/start` 与 `summarize` 分开，是因为两者耗时与失败原因完全不同（前者是网络+风控，后者是 LLM）。混在一个接口里，前端没法给出有意义的进度，出错也说不清是谁的锅。

---

## 6. 采集流程设计

### 6.1 两阶段同步（关键：列表便宜、正文贵）

```
阶段 1  拉列表（便宜，1~N 次分页请求）
   └─ 自己的 user_id ← xhs_apis.get_user_me()
   └─ get_user_all_collect_note_info(自己的 user_url)
   └─ upsert 进 xhs_favorites（新笔记 detail_status='pending'）
   └─ 已入库的老笔记只更新 last_sync_at，不重复碰

阶段 2  补正文（贵，每篇 1 次请求，★ 必须节流）
   └─ 取 detail_status='pending' 的，按 first_seen_at DESC 优先新的
   └─ 每篇之间 sleep(XHSFAV_DETAIL_INTERVAL + random jitter)
   └─ 成功 → detail_status='ok'，算 content_hash
   └─ 失败 → 'failed'（超 3 次转 'gone'，说明笔记被删/接口拿不到）
   └─ 达到 limit 或每日上限即停（剩余留到下次）
```

### 6.2 节流参数（全部集中成顶层常量，方便调）

| 常量 | 建议值 | 理由 |
|------|--------|------|
| `XHSFAV_DETAIL_INTERVAL` | `2.5` 秒 | 逐篇详情之间的基础间隔 |
| `XHSFAV_DETAIL_JITTER` | `±1.2` 秒 | 固定间隔最像机器人，加抖动 |
| `XHSFAV_SYNC_LIMIT` | `60` 篇/轮 | 单轮上限，避免一次跑太久 |
| `XHSFAV_DAILY_FETCH_CAP` | `300` 篇/天 | 硬上限，落盘计数 |
| `XHSFAV_MAX_FAIL` | `3` 次 | 转 `gone` 的阈值 |

> 参考仓库已有的同类经验：LLM 侧有 `_rate_gate()`（免费网关 429 = 发得太密），思路一样 —— **宁慢勿封**。

### 6.3 同步状态机

```
idle → running(list) → running(detail) → done
                 ↘ failed(记 last_error，前端红字提示)
      任意阶段 → cancelled
```
进度态放内存（单进程 Flask，一个全局 dict + Lock），与 `xhs_spider.py` 里 `_xhs_login` 的做法一致；`app_log()` 记流水，方便事后查"为什么没同步"。

### 6.4 定时

照抄 media 现成模式（`start_auto_enqueue_scheduler` 那套后台守护线程 + `threading.Timer`）：
每日 **09:30** 跑一次 `mode:'all'`；线程异常不影响主服务（`try/except` 包住）。
加个开关存 `app_settings` 的 `xhs_fav_config`：`{enabled, hour, minute, limit, fetch_detail, daily_cap}`。

---

## 7. LLM 汇总设计

### 7.1 两种粒度的 prompt

**单篇摘要**（逐篇，输入：标题 + 正文前 1500 字 + 标签）
```
你是内容分析师。读下面这条小红书笔记，输出 JSON：
{"summary": "1~2 句说清它讲什么、对谁有用", "tags": ["3~5个中文标签"],
 "category": "美食|穿搭|理财|职场|旅行|健身|家居|数码|情感|学习|其他",
 "intent": "实用干货|灵感参考|情绪共鸣|信息获取|种草"}
笔记：<标题>\n<正文>
```

**周期汇总**（一次吃 N 篇的轻量卡片，不是全文）
```
下面是我本周收藏的 N 条小红书笔记（标题 + 单篇摘要 + 标签）。
输出 JSON：
{"themes": [{"name":"主题名","count":3,"note_ids":[...],"insight":"一句话说明我在关心什么"}],
 "highlights": [{"note_id":"...","why":"为什么值得回看"}],   // 最多 5 条
 "takeaways": ["3~6 条我从中能拿走的结论/行动"],
 "suggested_topics": ["3~5 个可写成内容的选题方向"],
 "distribution": {"美食":4,"理财":3,...}}                  // 用于前端画分布条
```

### 7.2 成本与稳定性控制

- **批量**：单篇摘要一次 5 篇一并发（`XHSFAV_SUMMARY_BATCH=5`），不是 N 次调用。
- **缓存**：`content_hash` 没变就不重跑；`scope_key` 唯一索引天然去重。
- **失败降级**：`_llm_json` 返回 `None` 时，单篇标 `summary_json=NULL` 并留给下次重试；周期汇总保留上一版缓存并在响应里带 `stale:true`，**不把页面打成空白**。
- **渠道收口**：走 `call_glm_chat` → `llm.json`，改模型**免重启**（这是仓库既有约定，别在 xhs_fav 里另读 Key）。

### 7.3 内容风控

收藏内容可能碰到时政/敏感话题。做法：摘要**前**用共享的 `detect_risk_terms()` 扫一遍，命中的笔记**不进 LLM**，标 `summary_json={"skipped":"risk"}`，前端显示"已跳过（风控）"。汇总 prompt 里也明确禁止输出政治敏感内容。

---

## 8. 前端 UI 设计

### 8.1 页面结构（新 sidebar 项「小红书收藏」）

```
┌ 小红书收藏 · 上次同步 10-11 21:30 · 收藏 412 · 已抓正文 380 · 待抓 32 ┐
│                                    [立即同步▾] [重新登录]            │
├──────────────────────────────────────────────────────────────────────┤
│  ▸ 收藏列表    ▸ AI 汇总    ▸ 同步设置        ← .settings-tabs 复用   │
├──────────────────────────────────────────────────────────────────────┤
│  (当前 tab 内容)                                                      │
└──────────────────────────────────────────────────────────────────────┘
```

**Tab 1 · 收藏列表**
- 顶部过滤条：搜索框 / 类型（全部·图文·视频）/ 正文状态（全部·已抓·待抓）/ 排序（新收藏·点赞高）
- 卡片网格（复用现有 `.card`）：封面缩略图 + 标题 + 作者 + 点赞 + 类型徽标 + 标签 chips；已摘要的显示摘要首句，未抓的可点「抓正文」
- 分页（每页 24），点卡片 → 抽屉/弹层看详情（正文 + 图片 + 摘要 + 「在小红书打开」）
- 顶部「批量摘要」：对当前筛选内未摘要的批量跑

**Tab 2 · AI 汇总**
- 周期切换：本周 / 本月 / 全部
- 主题分布：横向条（`distribution`），点条可下钻过滤到列表
- 要点卡片：`takeaways`
- 值得回看：`highlights` 缩略卡
- 可转选题：`suggested_topics`，每条右侧「加入选题中心」（P2，写 `preferred_topics`）
- 底部小字：`基于 N 条笔记生成 · 模型 xxx · 生成于 xxx`
- 「重新生成」按钮带 `force=1`

**Tab 3 · 同步设置**
- Cookie 状态 + `检查Cookie` + `扫码登录`（**直接复用现有 `/api/xhs/spider/login/start` + 轮询逻辑**，不要重写）
- 同步开关 / 时间 / 单轮上限 / 是否抓正文 / 每日上限
- 同步日志（最近 20 条，读 `app_log`）

### 8.2 交互细节

- 同步是**异步**的：点「立即同步」→ 起后台任务 → 前端 2s 轮询 `/sync/status` → 进度条 + 阶段文案（"正在拉列表…"/"正在抓正文 23/60…"）；完成后自动刷新列表。
- 页面挂载时不自动跑同步（**别让打开页面就等于发请求**），只读 status + 列表。
- 空态友好："还没有同步过，点右上角『立即同步』开始" / "Cookie 已过期，请先扫码登录"。

---

## 9. 风险与兜底

| # | 风险 | 概率 | 影响 | 应对 |
|---|------|------|------|------|
| 1 | **`collect/page` 接口已失效/改版** | 中 | 高 | **P0 先验证**。失效则查 Spider_XHS 上游是否有新版；仍不行再考虑 CDP 浏览器读取自己主页「收藏」tab 的 DOM（仓库已有 CDP 探针基建可复用） |
| 2 | 频繁请求触发风控 / 验证码 | 中 | 高 | 强节流（§6.2）+ 每日硬上限 + 增量 + 失败即退避；**任何"重试到成功"的写法都不许出现** |
| 3 | Cookie 过期（当前疑似已过期） | 高 | 中 | 已有扫码登录链路，页面直接给入口；失效时明确提示而不是静默 0 结果 |
| 4 | 详情接口拿不到正文（笔记删除/仅视频） | 中 | 低 | `detail_status='gone'` 留行，摘要可仅基于标题；视频笔记正文取 `desc` 即可 |
| 5 | LLM 抖动/空返回 | 中 | 低 | 已有 `call_glm_chat` 的渠道降级；再叠加缓存 + `stale` 标记 |
| 6 | 共享命名空间变量遮蔽 | 低 | 高 | 顶层常量一律 `XHSFAV_` 前缀；`import datetime` 模块本体 |
| 7 | 前端改了没生效 | 高 | 低 | 改 `app.js`/`style.css` 必须 bump `index.html` 的 `?v=` |

---

## 10. 分期实施

| 期 | 内容 | 产出 | 验收 |
|----|------|------|------|
| **P0** | **可行性 spike**（半天）：写一次性脚本，用现有 Cookie 跑 `get_user_all_collect_note_info` + `spider_note` 各一次 | 明确"能不能拿到、能拿到多少、字段长什么样" | 能打印出 ≥1 条收藏的 `note_id/title` 且能拿到 1 篇正文 |
| **P1** | 建表 + `xhs_fav.py` 的 status/list/sync 接口 + 前端「收藏列表」tab | 能同步收藏列表、能逐篇抓正文（带进度） | 同步 20 篇不触发风控，页面能看到列表与正文 |
| **P2** | 单篇摘要 + 周期汇总 + 前端「AI 汇总」tab | 摘要与 digest 可用可缓存 | 点一次能出摘要；digest 有主题分布与要点 |
| **P3** | 定时同步 + 「同步设置」tab + 导出/推选题中心 | 每日自动跑 | 重启 media 后定时任务仍在，`?v=` 已 bump |

> **建议先只做 P0。** P0 一跑，风险 1 和 3 立刻有答案，P1 之后的方案是否要改也一并确定了 —— 现在继续往下写细节代码，等于在一个未验证的接口上盖楼。

---

## 11. 待确认项（需你拍板）

1. **数据源范围**：只做"全部收藏"扁平流，还是你其实是**按收藏夹专辑分类**的？（后者要多调研分组接口，工期 +1 档）
2. **正文抓取深度**：每轮 60 篇 / 每日 300 篇这个节流档位，能接受吗？（更激进 = 更快铺满，但风控风险上升）
3. **汇总周期**：默认"每周 + 全部"，要不要加"每月"？
4. **入口形态**：做成**独立 sidebar 项**（本方案默认），还是并进现有「小红书 · 快速抓取」弹层里做成一个内部 tab？
5. **P3 联动**：摘要/选题方向要不要自动喂给现有「选题中心」的 `preferred_topics`？

---

## 12. 实施记录（已落地）

### 12.1 后端 `system/media/backend/server_modules/xhs_fav.py`

| 接口 | 作用 |
|------|------|
| `GET  /api/xhs/fav/status` | Cookie 状态 / 收藏总量 / 已抓正文 / 待抓 / 已摘要 / 今日请求数 / 同步进度 |
| `GET  /api/xhs/fav/list` | 收藏列表（分页、搜索、排序、筛选），带 `has_insight` 标记 |
| `POST /api/xhs/fav/sync` / `GET .../sync/status` | 异步同步：拉列表 → 抓正文（300/日上限、2.5s+抖动节流） |
| `POST /api/xhs/fav/summarize` | 批量生成单篇摘要（`summary_json`） |
| `GET/POST /api/xhs/fav/digest` | 周期汇总（主题分布 / 要点 / 建议待办 / 高亮） |
| `POST /api/xhs/fav/cookie` | 手动粘贴 Cookie（`get_user_me` 校验后写入 `Spider_XHS/.env`） |
| `POST /api/xhs/fav/note-insight` | **单篇提炼**：`{note_id, force}` → `{gist, value, todos[], tags}` |
| `POST /api/xhs/fav/push-todos` | 把选中的待办推到待办应用（按标题去重，`xhs_fav_todos` 表落库） |

**单篇提炼（`_xhs_fav_note_insight`）流程**：缓存命中（`insight_json` 有非空 `gist` 且非 `force`）→ 否则
`_xhs_fav_ensure_detail` 缺正文就先补抓一次 → 风控 `_xhs_fav_risky` 命中则存 `{"skipped":"risk"}` 直接返回 →
`call_glm_chat`（temp 0.3 / max_tokens 2000 / JSON 模式，失败重试 1 次）→ 归一化 `todos`（≤3 条、标题 ≤60 字、
why ≤200 字）→ 落 `insight_json` / `insight_at`。

### 12.2 前端 `app/media/`

- 侧边栏新增「小红书收藏」（bookmark 图标），页内 3 个 tab：**收藏列表 / AI 汇总 / 同步设置**。
- 每张收藏卡片右下角有 **「提炼这一篇 / 查看提炼」** 按钮 → 打开弹窗
  （`.xhs-fav-insight-modal`，弹窗必须写在 `<template>` 之外）。
- 弹窗内容：封面/标题/作者/赞/原文链接 → **主要内容** → **对我有什么帮助** → 标签 → **可以记进待办的事**
  （可勾选、标题可直接编辑、显示优先级）→ 底部「重新提炼」「记进待办（N）」。
- 样式类统一 `xhs-fav-*`；改 `app.js`/`style.css` 必须 bump `index.html` 的 `?v=`（当前 `20261012b`）。

### 12.3 关键坑位（复用价值高）

1. **`xsec_source` 必须传 `pc_user`**：`get_user_all_collect_note_info` 默认 `pc_search` 会被拒
   （"薯队长遇到一些小麻烦"）。改为手动翻页 `get_user_collect_note_info(user_id, cursor, xsec_source="pc_user")`。
2. **exec 共享命名空间**：模块顶层常量一律 `XHSFAV_` 前缀；`__file__` 指向 server.py，取目录要用 `BASE_DIR`。
3. **`xhs_favorites` 主键是 `note_id`，没有 `id` 列**，`ORDER BY` 别写 `id`。
4. **待办应用 :58004 路由无前缀**（`/tasks`、`/bootstrap`），不是 `/api/todo/tasks`；请求走
   `urllib + 空 ProxyHandler`（本机请求不能被代理劫持）。
5. **`has_insight` 用 `json_valid` + `json_extract('$.gist')`** 判定，风控跳过的空壳不算「已提炼」，
   避免卡片误显示徽标；`CASE` 保证坏 JSON 不会炸整个列表查询。
6. **探针要 state-aware**：状态行/登录态是异步拉的，断言前必须 `wait_for` 离开初始「未检查」；
   汇总 tab 要同时接受「空态」和「已有汇总」两种合理状态。
7. **CDP 探针必须先屏蔽 unpkg/jsdelivr/cdnjs**，否则 element-plus CSS render-blocking，Vue 永不挂载。

### 12.4 验收

`system/finacal/venv/Scripts/python.exe tools/probe_xhs_fav_tab.py logs/xhs_fav_tab.png`
→ **16 passed, 0 failed**（含 [6.5] 单篇提炼弹窗：按钮可点、弹窗打开、主要内容/帮助渲染、待办行、可关闭）。

### 12.5 登录过期 → 二维码推飞书 → 远端扫码自动恢复（2026-10-15）

**问题**：收藏同步一天只跑一次；两次之间 Cookie 一失效，用户要等一整天才会被通知（甚至要等
下次开电脑才发现）。而扫码登录的二维码只活 ~4~5 分钟，截图发给用户再让他扫基本来不及。

**方案**：把「登录恢复」做成一条闭环，二维码由机器人直接推到飞书，远端扫码即恢复。

```
同步失败（错误文案命中"登录失效"）         ┌─ 看门狗每 15min get_user_me 探活
                ↓                          │  （只有明确判失效才动作）
      _xhs_fav_alert_login(reason)  ←──────┘
                ↓  幂等：XHSFAV_RECOVERY.active + gen 代号
      _xhs_login_begin()  生成二维码（复用 xhs_spider 的登录会话）
                ↓
      PNG 落 data/media/xhs_fav_qr/xhs_login_qr.png（绝对路径）
                ↓
      _dp_notify("media.xhs_fav_login", ..., level="error", image_path=path)
                ↓
  主进程 hub._deliver：① 发卡片  ② 另发一条图片消息（不塞进卡片）
                ↓
      _xhs_fav_wait_login(300s) 等扫
        ├─ expired → 换一张重推（最多 5 轮 ≈20 分钟）→ 仍无果发"先不推了"
        ├─ failed  → 发"扫码登录失败"
        └─ success → 发绿卡「已恢复」→ _xhs_fav_wait_login_ready() → 自动续跑 all 同步
```

**改动**（详见当日日志 `.workbuddy/memory/2026-10-15.md`）
- 通知中枢新增**图片能力**：`feishu._post_multipart / upload_image / send_image`、
  `hub._deliver_image`、`hub._deliver` 支持 `payload["image_path"]`、`cards.xhs_fav_login` 模板、
  `config.events["media.xhs_fav_login"]`（error 级，不受免打扰/限流拦）。
  ⚠️ 只有 `feishu_app` 渠道能传图（要 tenant_access_token），webhook 优雅降级为只发卡片。
- `xhs_spider.py` 抽出 `_xhs_login_begin()` / `_xhs_login_snapshot()`（供别的模块发起扫码登录）；
  轮询容错（连续 3 次异常才判失败）。
- `xhs_fav.py` 新增恢复协调器 + 看门狗；`system/media/server.py::_run_original_init()` 注册看门狗。
- `daily_pipeline._dp_notify()` 增加 `image_path=""` 透传。

**手动入口**（排障／自测）
- `POST /api/xhs/fav/login/recover` `{"force":true}` — 立刻触发一轮（绕过幂等闸门）
- `POST /api/xhs/fav/login/recovery/cancel` — 叫停，不再推码
- `GET  /api/xhs/fav/login/recovery` — 看恢复会话状态
- `GET  /api/xhs/fav/status` 的 `recovery` 字段

**实测证据**：`data/setting/notify_log.jsonl`
`{"event":"media.xhs_fav_login","level":"error","ok":true,"detail":"已发送；附图：已发送图片","channel":"feishu_app"}`

**三个坑（务必记住）**
1. **`threading.Lock` 不可重入**：恢复线程在持锁块内又调了会取同一把锁的 `_xhs_fav_rec_alive()`
   → 死锁，服务接口跟着一起挂（`curl http=000`）。持锁块内一律内联判条件。
2. **SDK 单次超时不该判死**：`curl: (28) ... after 15008ms` 是常态（`REQUEST_TIMEOUT=15`），
   一次异常就 `failed` 会让「刚收到二维码就被告知失败」→ 改成连续 3 次。
3. **`state=success` 早于写 Cookie**：自动续跑前必须 `_xhs_fav_wait_login_ready()`。
