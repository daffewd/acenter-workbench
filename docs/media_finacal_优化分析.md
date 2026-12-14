# 工作台 media / finacal 优化分析

> 生成时间：2026-09-08　分析范围：`app/media`、`system/media`、`data/media`、`app/finacal`、`system/finacal`、`data/finacal`
> 结论先行：**两个模块都不缺功能，缺的是「运行时卫生」和「前端工程化」**。finacal 已有完整闭环升级方案（见 `docs/finacal自动化闭环升级方案.md`），本分析在其基础上补充运行期发现；media 目前没有任何优化方案，本文为其建立第一版。

---

## 已实施（2026-09-08）

| # | 改动 | 落点 | 怎么验证 |
|---|------|------|----------|
| 1 | **智能轮询垫片**（P0） | 新增 `app/media/assets/smart_interval.js` 与 `app/finacal/static/modules/smart_interval.js`（同一份实现） | 控制台执行 `window.__smartIntervalStats()` |
| 2 | media 注入垫片 | `app/media/index.html:7532`（Vue 之后、业务脚本之前） | 打开 media，返回 `managed > 0` |
| 3 | finacal 注入垫片 | `app/finacal/static/app.js:10`（**首行** import，必须先于业务模块） | 同上 |
| 4 | finacal 缓存版本号 | `app/finacal/index.html:2113` → `?v=20260908`（不换号浏览器仍用缓存的旧 app.js） | 强制刷新后生效 |
| 5 | finacal QMT 探测移出关键路径 | `system/finacal/server.py` → `_probe_qmt_async()` 后台线程 | 启动日志出现 `[boot] QMT 探测结束` |
| 6 | finacal 启动分阶段计时 | `system/finacal/server.py` → `_mark()` | 日志形如 `[boot] 模块导入 +12.3s` |
| 7 | **media 前端巨石拆分**（P1） | 拆出 `app/media/assets/app.js`(205KB) 与 `style.css`(129KB) | `index.html` **513KB → 191KB**、**12,478 → 3,162 行** |
| 8 | 拆分内容等价性证明 | md5 `94d7f38b6135d6e777fe161811518173` | JS/CSS 与原内联脚本**逐字节一致**，纯搬运零改动 |

**P1 拆分后 media 的收益**：`index.html` 被后端设为 `no-store`（每次刷新整份重下），
体积从 513KB 降到 191KB —— 这是最大头；CSS/JS 变成独立文件，可与 HTML 并行下载、
可单独缓存校验；顺带把 12,478 行的巨石变成可维护的三个文件。
加载顺序经线上验证为 `Vue → 智能垫片 → app.js`，`app.js` 仍在 `<div id="app">` 之后，挂载时机不变。

**遗留小优化（未做，避免踩坑）**：后端 `routes_accounts_articles.py:68` 只对图片/字体给 7 天长缓存，
`.js/.css` 走的是 `no-cache`（每次 304 校验）。若要给 js/css 也上长缓存，
把 `"js","css"` 加进 `is_asset` 即可——但那样以后改完必须手动 bump `?v=`，
考虑到这个页面天天在改，当前「no-cache + 版本号」更省心。

**垫片行为**：页面不可见立即暂停所有托管定时器、恢复可见时重启；连续无操作 > 2 分钟间隔 ×3，
> 15 分钟 ×10，任意鼠标/键盘操作立即恢复原速。**业务代码零改动**。
逃生通道：`window.setIntervalRaw()`，或给回调挂 `fn.__keepAlive = true`。

**关于 45 秒启动**：实测 `qmt_client.start()` 只是一次 timeout=3 的 TCP ping，
`init_db()` 也仅是 `CREATE TABLE IF NOT EXISTS`，两者都不是 45s 的主因——
耗时大概率在**重量级模块导入**。因此本次不盲目改，而是加了分阶段计时打点，
下次启动看 `[boot]` 行即可定位到底卡在哪一步，再针对性优化。

| 9 | **media 热点源熔断 + 旧缓存降级** | `core.py:676-677`（新增常量）、`tasks_newsnow_hotspots.py:450-465`（熔断）、`:513-528`（端点降级） | **需重启 media 生效**；见下方说明 |

**热点源改动说明（2.2 的落地）**
- **熔断**：某源连续失败后，冷却期内（默认 300s，可用 `NEWSNOW_FAIL_COOLDOWN_SECONDS` 调）直接快速失败，
  不再重复打网络。仿真验证：冷却期内请求 **5.5s → 0.0004s**。tiktok 这类长期失效的源不再持续空耗线程。
  `force=true`（用户显式刷新）可绕过熔断；一旦成功立即清除熔断记录。
- **降级**：`/api/newsnow/hot` 失败时，若本地留有上次成功的缓存，返回 200 + `stale:true` /
  `stale_age_seconds` / `stale_reason`，前端不再白屏。**无缓存时仍返回 500** —— 不掩盖真实故障。
  该字段是纯增量，前端不认识也不受影响。
- **未做集成测试**：media 服务正在 :58005 运行，改后端需重启才生效，我没有擅自重启（怕打断你正在跑的任务）。
  请从工作台 Dock 退出再打开 media，或手动重启后观察 `logs/_media.out` 中是否还有 5.5s 的 `hot_fetch_failed`。

**回滚**：`app/media/index.html.bak_20260908`、`app/media/index.html.bak_presplit`、
`app/finacal/static/app.js.bak_20260908` 为改动前备份，覆盖回去即可；删掉 `smart_interval.js` 垫片即完全失效。

---

## 0. 先看清楚两个模块现在长什么样

| 维度 | media（媒体发帖平台） | finacal（金融看板） |
|------|----------------------|---------------------|
| 后端 | Flask，路由散在 `backend/server_modules/*.py`（约 40 个 API） | Flask，路由按 `routes/*.py` 蓝本拆分（约 50 个 API） |
| 前端 | **单文件 `app/media/index.html` = 513KB / 12,478 行，内联 205KB JS + 129KB CSS** | 已模块化：`app/finacal/static/modules/*.js`（472KB，20 个模块）+ `style.css`（110KB）+ `index.html`（108KB） |
| 数据库 | `media_publisher.db` 4.4MB，13 张表 | `stock_wealth.db` **4.37GB**，40+ 张表（qfq_daily 1,556 万行） |
| 启动 | 秒级 | **约 45 秒**（建库预热交易日 + 试连 QMT 网关） |
| 外部依赖 | NewsNow（热点源）、各平台浏览器登录态 | QMT/EMT 网关、行情数据源 |
| 运行状态 | 正常，但日志轮询风暴明显 | 正常，预测/回测/仿真有数据，实盘未跑 |

一句话判断：**finacal 是「重型后端 + 轻量已拆分前端」，瓶颈在数据与交易闭环；media 是「功能齐全但前端是一坨巨石 + 运行时不干净」，瓶颈在工程化与卫生**。

---

## 1. 跨模块共性问题（优先级最高，收益最大、改动最小）

### 1.1 跨夜轮询风暴 —— 两个前端都在「空转烧请求」
- **证据**：
  - media：`app/media/index.html:8341` `setInterval(tick,1500)`、`9937` `pollQrLogin 3000`、`12283` `pollLogs 5000`、`12297` `scheduleFitTableWraps 1500`；`logs/media.log` 显示 `/api/logs`、`/api/articles` 每隔 2–3 秒被请求，**跨夜（00:27→01:29…）仍在打**。
  - finacal：`logs/finacal.log` 中 `/api/indices` 每隔 ~5 秒持续请求，时间戳从 `00:27` 一路到 `01:31` 深夜无间断。
- **问题**：窗口最小化 / 切走 / 根本没人看时，前端仍每 2–5 秒打一次后端，Flask 单进程线程被无意义占用，电脑合盖或挂机时 CPU 不闲。
- **建议（统一修一版就能两边复用）**：
  1. 所有 `setInterval` 包一层「可见性闸门」：`document.hidden` 时 `clearInterval`，`visibilitychange` 恢复（轮询类尤其 pollLogs / indices / tick）。
  2. `pollQrLogin` 仅在二维码弹窗打开时启动，关弹窗即停。
  3. 加指数退避：连续无变化则 5s→15s→30s，有变化/操作恢复 5s。
- **工作量**：各 0.5 天，风险极低，观感与资源占用立竿见影。

### 1.2 配置/注释漂移（维护风险）
- media `app/apps.json:33` 的 `_note` 仍写「:58005 反向代理转发到原服务 :8899」，但 `system/media/server.py` 注释明确「原 :8899 已停用，直接 import 后端跑 58005」。说明该 note 是旧方案残留，会误导下次维护者。
- **建议**：以代码为准，更新 `apps.json` note；顺手把 finacal 的 `_note` 里「stock_wealth.db 暂不搬移」标注为「待原 :57777 停后迁移」。

---

## 2. media 优化方案（第一版，无既有方案）

### 2.1 🔴 前端巨石拆分（最大单项收益）
- **问题**：`app/media/index.html` 513KB，Vue 运行时走 `/assets/vendor/vue.global.prod.js`，但**业务 JS（205KB）和 CSS（129KB）全部内联**。后果：
  - 每次打开都整文件下载，无独立缓存（对比 finacal 的 `app.js?v=20260726` 有版本化缓存）。
  - 不能并行加载，首屏慢；改一行 CSS 就要重传 513KB。
- **建议**（照抄 finacal 已验证的模式）：
  - 把内联 `<script>` 业务代码抽到 `app/media/static/app.js`（加 `?v=` 缓存戳）；
  - 把内联 `<style>` 抽到 `app/media/static/style.css`；
  - `index.html` 只留 `<div id="app">` + 两个外链 + Vue CDN。
- **工作量**：1 天（主要是切分 + 校验全局变量作用域）。**风险**：内联代码可能依赖脚本顺序/全局，需回归测试。

### 2.2 🔴 外部依赖无降级（热点抓取链路脆弱）
- **证据**：`logs/_media.out` 中 `newsnow.hot_fetch_failed`（tiktok-tag / tiktok-music），NewsNow 本地 `:5173` 与公网 `newsnow.busiyi.world` 双双 500，导致 `GET /api/newsnow/hot` 返回 500、耗时 5.5s。
- **问题**：热点源强依赖外部 NewsNow 服务，一旦挂掉，前端轮询直接 500 + 长耗时，且 `media_publisher.db.hotspots` 里已有 7200 条历史热点却不会回退展示。
- **建议**：
  1. `/api/newsnow/hot` 失败改「部分成功」：返回最近一次成功缓存 + `stale:true` 标记，前端不再转圈 5s；
  2. 热点源可配置开关，失败源在前端点灰、不阻塞其它源；
  3. 平台登录态（小红书/公众号/头条等浏览器 profile）断线时，发布前先 `health` 预检，未登录给明确「请先扫码」而非静默失败。

### 2.3 🟡 死功能 / 空表（产品整洁度）
- **证据**：`media_publisher.db` 中 `reddit_growth_actions/plans/profiles/tasks` 全部 **0 行**，`accounts=0`，`publish_tasks=0`。
- **判断**：reddit 增长这套要么没做、要么废弃，但 UI 仍可能暴露入口（reddit_growth 相关模块 `server_modules/reddit_growth.py` 存在）。
- **建议**：要么把 reddit 增长真正接上并给数据，要么在 UI 隐藏入口、后端加 `feature_flag`。不要让用户看到永远为 0 的面板。

### 2.4 🟡 数据库备份与 WAL 卫生
- **证据**：`data/media/` 下常驻 `media_publisher.db.bak_dedupe`（4.4MB，手动去重备份残留）；`-wal` 1MB。
- **建议**：把一次性备份移出 data 目录（或进 `backups/` 并带日期），发布成功后可 `PRAGMA wal_checkpoint(TRUNCATE)` 控制 WAL 膨胀。

### 2.5 🟢 指标上报对齐工作台
- 工作台 `/api/widgets/apps` 给 media 展示「文章/热点/账号」。当前 `accounts=0` 会让卡片显示 0 账号显得空。可改为展示「已配置平台数 / 今日新增热点 / 待发布队列」更实感。

---

## 3. finacal 优化（在既有方案上补充的运行期发现）

> 既有 `docs/finacal自动化闭环升级方案.md` 已覆盖：网关 watchdog、反思→优化回路（L1 权重动态化 / L2 失败归因 / L3 参数重优化）、风控边界、统计表优化、每日备份、数据质量校验、回测强化、前端 UI（命中率趋势图 / 任务时间线 / 暗色模式 / 骨架屏 / tabular-nums）。以下为**新增的运行期证据与优先级修正**。

### 3.1 🔴 4.37GB 单库 + 大量空表（schema 漂移）
- **证据**：`stock_wealth.db` 中 `transactions=0`、`factor_weights=0`、`strategy_daily_stats=0`、`strategy_eval=0`、`recommendation_eval=0`、`backtest_runs=0`、`alert_log=0`。
- **判断**：闭环方案里规划的很多表（因子权重、策略日统计、推荐评估、回测运行）**都还没被写入**，属于「先建表后未落地」。
- **建议**：
  - 落地缺口 2（反思回路）时再建 `strategy_weights`，避免空表长期占位；
  - 对已确定不用的空表，要么删、要么在方案里标注「预期 R2 填充」；
  - 严守 doc 铁律：**绝不在 4.37GB 主库做全表扫描式查询**，工作台只读接口只能走小表/统计表。

### 3.2 🔴 实盘交易闭环基本没跑，应先把仿真跑顺
- **证据**：真实成交 `qmt_trades=25`、`mtm_trade_log=2`、`holdings=4`、`transactions=0`；而仿真/回测 `paper_trades=505`、`sim_trades=85`、`limit_up_predictions=5751`、`limit_up_daily_stats=150`。
- **判断**：自动化交易（原方案缺口 1）至今未真正跑起来，但预测与仿真积累充分。符合原方案「先在仿真盘（EMT）全自动跑通 1–2 个月再考虑实盘」的前提。
- **建议**：优先级上，**缺口 2（反思→优化）和缺口 3（风控）要先于任何真实下单**；实盘前必须满足风控最低集（单日回撤熔断、策略连续亏损暂停、仓位上限、滑点监控、交易前置检查）。不要因为「预测准了」就提前开实盘。

### 3.3 🟡 启动 45 秒（首次体验差）
- **证据**：`system/finacal/server.py:49` 注释「init_db 会建库并预热交易日（首次约 45 秒），QMT 网关缺失只告警不阻塞」；`工作台设计方案.md` v1.2 已将 `LAUNCH_WAIT` 提到 90s。
- **问题**：每次冷启动要等近 1 分钟，工作台 Dock 弹跳时间长，用户易以为卡死。
- **建议**：
  1. QMT 连接改为**后台异步**（不阻塞首屏），首屏先返回，连接状态用 `/api/emt/status` 轮询；
  2. 交易日预热做成常驻 + 增量，避免每次全量；
  3. 工作台侧：启动期间给「正在预热行情库…」引导文案，而不是干等。

### 3.4 🟡 跨夜轮询（同 1.1）
- `/api/indices` 每 5s 全天候。修复方式同 1.1 的可见性闸门 + 退避。

### 3.5 ✅ 更正：finacal 前端方案 §7 已基本完成（不要重复投入）
- 初版分析里我沿用 `finacal自动化闭环升级方案.md` §7 的说法，建议补做「命中率趋势图、任务时间线」。
  **实测核对后发现这些在工作台副本里早就有了**（该文档写于 2026-09-02，针对的是原 `personal/finacal`）：
  - 命中率趋势图 → `limit_up_predictor.js:1033` + `index.html:1391`，且已接多策略对比 `strategy_compare?limit=180`
  - 任务时间线 → `tasks.js:116`；执行历史 chip 筛选 + 耗时列 → `tasks.js:245`
  - 数据中心卡片化 → `data_center.js:232`；stale 提示 → `strategies.js:284`
  - 暗色模式 → `ui.js:13-22`；tabular-nums → `style.css` 6 处；ECharts dispose → 2 处
- **仅剩骨架屏未接**（`style.css` 有定义、`index.html` 未使用，约 0.5 天）。
- 已在 `docs/finacal自动化闭环升级方案.md` §7 顶部加入状态审计表，防止后续按过期清单投入。
- **finacal 的真实缺口回到后端**：缺口 2（反思→优化回路）、缺口 3（风控边界）。

---

## 4. 建议的执行顺序（按「收益/风险/工时」排序）

| 优先级 | 项 | 模块 | 工时 | 风险 | 收益 |
|--------|----|------|------|------|------|
| P0 | 轮询可见性闸门 + 退避（统一垫片） | media+finacal | 1 天 | 低 | 高（CPU/请求/电量） |
| P0 | finacal 启动 QMT 异步化 + 引导文案 | finacal | 0.5 天 | 低 | 高（体验） |
| P1 | media 前端巨石拆分（JS/CSS 外链） | media | 1 天 | 中 | 高（首屏/缓存） |
| P1 | media 热点源降级 + 缓存回退 | media | 1 天 | 中 | 高（可用性） |
| P1 | 落反思→优化回路（缺口 2 L1/L2） | finacal | 1 周 | 中 | 高（闭环核心） |
| P1 | 风控最低集前置实盘 | finacal | 3–5 天 | 中 | 高（资金安全） |
| ~~P2~~ | ~~修正 apps.json 漂移~~ | 两 | — | — | ✅ **已完成**（2026-09-08，media/finacal 说明已更正） |
| P2 | 清理两库空表（**需你确认，勿擅自删表**） | 两 | 0.5 天 | 低 | 中（维护性） |
| P2 | media 死功能 feature_flag / 隐藏 | media | 0.5 天 | 低 | 中（整洁度） |
| ~~P2~~ | ~~finacal 命中率趋势图 + 任务时间线~~ | finacal | — | — | ✅ **已存在，无需再做**（见 3.5 更正） |
| P2 | finacal 骨架屏接入（样式已定义未使用） | finacal | 0.5 天 | 低 | 低 |
| P3 | 数据质量校验 / 每日备份 / 暗色模式 / 移动端 | 两 | 见各自方案 | 低 | 中 |

---

## 5. 我建议的第一步（最快见效）
**先接 P0 的「轮询可见性闸门」**——两个前端各改一处通用工具函数，半天就能消除跨夜空转、降低 Flask 线程占用，且零业务风险。要不要我直接帮你把这套轮询垫片分别在 `app/media/index.html` 和 finacal 的轮询入口改上？
