# finacal 缺口 2 / 3 设计方案：反思→优化回路 & 风控边界

> 生成日期：2026-09-08
> 配套文档：`docs/finacal自动化闭环升级方案.md`（2026-09-02 的三大缺口原文）
> 性质：本文是**设计方案**，对齐用，不含实现。代码落点均基于当前 `system/finacal/backend` 实测核对。

---

## 0. 现状核对（先对齐起点，避免方案过时）

> 上次优化时曾发现"方案针对旧副本、工作台副本早已落地"的坑。本次先核对代码再写方案。

| 方案中的产物 | 代码中是否已存在 | 核对依据 |
|---|---|---|
| `strategy_weights` 表 | **否** | 全仓 grep `strategy_weights` 零命中 |
| `prediction_failures` 表 / 失败归因 | **否** | grep `prediction_failures` 零命中 |
| walk-forward / 参数自动重优化 | **否** | grep `walk_forward` 零命中（仅 `strategy_optimizer.py` 离线网格搜索） |
| `risk_guard` 风控模块 | **否** | grep `risk_guard` 零命中 |
| 任何回撤/仓位/熔断检查 | **否** | `_scheduled_auto_buy` 对 s1–s5 直接 `run_strategy_buy` Top5×100，无前置闸门 |

**结论：缺口 2 / 3 均未动过，可从零设计。** 但以下基础设施已就绪，是设计方案的钩子：

- **命中率数据**：`limit_up_daily_stats`（core/limit_up_predictor.py:166）已按 `strategy` 维度存 `hit_rate / n_hc / n_hc_hit / hc_hit_rate`，满足 L1 权重计算的数据基础。
- **共识名单落点**：`routes/limit_up_predictor.py:136 _consensus_symbols()` 当前是"≥2 策略命中"平权 Counter，是 L1 权重化的直接改造点。
- **下单入口**：`core/qmt_strategy.py:146 run_strategy_buy()` 是统一买单函数，是缺口 3 风控闸门的最佳挂载点。
- **权益数据**：`core/qmt_strategy.py:38 qmt_equity` 表（strategy, date, cash, position_value, total_value, return_pct, n_positions），回撤熔断与仓位上限可直接复用。
- **失败归因素材**：`limit_up_predictions.actual_limit_up / actual_d1_touch / high_confidence` 已存在（验证环节产出），L2 无需自己造数据。

---

## 1. 总体原则（三条红线）

1. **仿真盘优先**：缺口 2/3 全部先在 EMT 仿真（:57801）跑通，实盘前必须由人工在配置里显式"解锁"。任何参数/权重改动默认不自动生效于实盘。
2. **优化建议 ≠ 自动生效**：L3 参数重优化、L1 权重更新都走"计算 → 飞书推送/入库 → 人工确认 → 写入"的确认链，杜绝过拟合自动上线。
3. **可观测、可回滚**：每个规则都有结构化记录（命中/跳过/熔断），风控状态在 `qmt_equity` 之外另有 `risk_state` 表可查，异常能一键解除。

---

## 2. 缺口 2：反思→优化回路（三层递进）

### 第 1 层：策略权重动态化（2–3 天，性价比最高）

**目标**：把"共识名单 = ≥2 策略命中平权"改为按各策略近 20 个交易日命中率动态加权，让更准的策略在排序与买入优先级上占更大权重。

**数据基础**：`limit_up_daily_stats` 已含 `(predict_date, strategy, hit_rate, hc_hit_rate, verified)`，取近 `window=20` 个 `verified=1` 的交易日。

**新增表 `strategy_weights`**：
```sql
CREATE TABLE strategy_weights (
    strategy TEXT PRIMARY KEY,
    weight REAL NOT NULL,            -- 归一化后权重，sum=1
    window_days INTEGER NOT NULL,
    hit_rate_window REAL,            -- 用于计算窗口内的平均命中率（审计用）
    source TEXT DEFAULT 'auto',      -- auto / manual（人工覆盖）
    updated_at TEXT
);
```

**核心函数 `recompute_strategy_weights(conn, window=20, temperature=0.1)`**：
- 取每策略近 `window` 日平均 `hit_rate`（主口径，5 日内摸板，与"预测→次日买"的语义更贴合；若要更保守可用 `hc_hit_rate`）。
- softmax 归一：`w_i = exp(hit_rate_i / T) / Σ exp(hit_rate_j / T)`，温度 `T` 默认 0.1 放大差异（命中率都在 0.3–0.5 区间，低温度才能拉开权重）。
- **兜底**：某策略窗口内样本 < `min_days`（默认 10）或 `hit_rate` 缺失 → 该策略权重回退等权（与其他兜底策略平分），避免冷启动策略被压成 0。
- 写入 `strategy_weights`，`source='auto'`；人工可在 `task_settings` 覆盖为 `manual`（优先级最高）。

**落点（两处）**：
1. `_consensus_symbols()`（routes/limit_up_predictor.py:136）：保持"≥2 命中"门槛不变，但共识得分 = `Σ weight[s]`，返回按加权得分降序；推送与自动买入都消费这个排序。
2. `_scheduled_auto_buy`（routes/limit_up_predictor.py:523）：每策略仍买 Top5，但当某交易日资金/仓位受限（见缺口 3 的仓位上限）时，按 `strategy_weights` 决定"先保障哪个策略买满"。

**触发**：挂在现有每日验证任务（17:00 验证、`routes/limit_up_predictor.py` 的 `predictor_verify` 调度）尾部，验证完成即重算权重。

**验收**：连续 20 个交易日跑通；`strategy_weights` 权重随命中率变化且和为 1；命中率高的策略在共识名单中排名前移。

### 第 2 层：失败归因自动化（3–5 天）

**目标**：每日验证后，对预测错误（实际未涨停）的标的自动归因，沉淀"我们常在什么情况下看走眼"，用飞书周报闭环反馈给策略设计。

**新增表 `prediction_failures`**：
```sql
CREATE TABLE prediction_failures (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    predict_date TEXT, strategy TEXT, symbol TEXT, name TEXT,
    pred_rank INTEGER,
    reason_codes TEXT,          -- JSON 数组：sector_concentration / high_board_break / large_cap / low_turnover / bear_market ...
    sector TEXT,
    board_height INTEGER,       -- 连板高度
    cap_pct REAL,               -- 市值分位
    turnover_pct REAL,          -- 换手率分位
    market_regime TEXT,         -- 当日大盘环境
    created_at TEXT
);
```

**归因维度（从现有数据拼，不另采）**：
- 板块集中度：`sector_service` 取该板块当日涨停数，`>=N` 标记 `sector_concentration`。
- 连板高度：`limit_up_predictions` 或行情取 N 连板，`>=阈值` 标记 `high_board_break`（高位接力失败概率高）。
- 市值/换手分位：从行情快照取该股市值、换手在全体中的分位。
- 市场环境：`market_context` / `limit_up_daily_stats.market_regime` 取当日大盘涨跌、涨停家数。

**飞书周报**：每周五汇总近 7 日 `prediction_failures`，按 `reason_codes` 计数降序，推送"本周错误 Top 原因 + 受影响策略 + 建议"。**只报告、不改策略**（改策略走 L3 人工确认）。

**验收**：周报连续 4 周稳定产出；归因维度覆盖率 ≥ 80%（每条失败至少打 1 个原因码）。

### 第 3 层：参数自动重优化（约 1 周，最后做）

**目标**：把 `strategy_optimizer.py` 的网格搜索从"离线手动触发"升级为"月度 walk-forward 自动任务"，产出参数建议供人工确认。

**机制**：
- 新增月度调度（复用现有 `start_daily_pipeline_scheduler` 思路，加 cron-style 月任务）：对 s1–s5 各跑一次 walk-forward（滚动训练窗口 + 样本外验证，强制留出 OOS 段防过拟合）。
- 优化目标参数：训练窗口长度、Top-K、过滤阈值（high_confidence 概率阈值）等。
- **产出**：`strategy_param_proposals` 表（strategy, param_key, current_value, proposed_value, oos_score, proposed_at），飞书推送。
- **生效**：默认 `status='pending'`，人工在后台/接口确认后写入策略配置；永不自动覆盖线上参数。

**验收**：月度任务成功产出建议且 OOS 段指标可追溯；人工确认后参数实际生效；全程无未确认参数自动上线。

---

## 3. 缺口 3：风控与安全边界（`core/risk_guard.py`）

> 当前自动交易是裸奔的（固定 Top5×100 股，无止损/仓位/熔断）。这是实盘前的硬门槛。

**模块**：新建 `core/risk_guard.py`，导出 `check_pre_trade(conn, qmt_client, date_str) -> (allowed: bool, blocks: list[str])` 与 `record_slippage(conn, trade, predicted_price)`。所有规则集中在此，自动买卖任务下单前**统一调用**。

### 规则清单（最低安全集）

| # | 规则 | 阈值（可配） | 行为 | 数据来源 |
|---|---|---|---|---|
| R1 | 交易前置检查 | — | 网关未连 / 账户不可用 / 当日 `limit_up_predictions` 为空（数据不新鲜）→ **跳过当日全部交易** + 飞书告警 | `qmt_client.status()`、`qmt_equity`、预测表 |
| R2 | 单日最大回撤熔断 | 默认 3%（较昨日 `total_value` 回撤） | **停止当日买入** + 飞书告警；次日自动解除 | `qmt_equity`（昨收 vs 今实时/上次快照） |
| R3 | 策略连续亏损暂停 | 默认连续 5 日 `return_pct<0` | **暂停该策略买入**，人工恢复 | `qmt_equity` 近 N 日 |
| R4 | 策略级仓位上限 | 默认单策略持仓市值 ≤ 20% 总权益 | 该策略**只卖不买** | `qmt_equity.position_value` / `total_value` |
| R5 | 滑点偏差监控 | 成交价 vs 预测 `close` > 2% | 记录 `risk_slippage` + 告警（不拦截，事后复盘） | 下单回报价 vs `predictions.close` |

### 新增表

```sql
CREATE TABLE risk_state (
    strategy TEXT, rule TEXT,            -- R2/R3/R4
    triggered_at TEXT, active INTEGER DEFAULT 1,
    detail TEXT,
    released_at TEXT, released_by TEXT,  -- 人工解除留痕
    PRIMARY KEY (strategy, rule)
);
CREATE TABLE risk_slippage (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    strategy TEXT, symbol TEXT, trade_id INTEGER,
    predicted_price REAL, filled_price REAL, slippage_pct REAL,
    created_at TEXT
);
```

### 落点（两道闸门，防御性双保险）

1. **主闸门**：`_scheduled_auto_buy` 的 `_run()` 在遍历策略前先调 `check_pre_trade`；R1/R2 命中 → 整个买入任务跳过并记录；R3/R4 命中 → 仅跳过对应策略（其余策略照常）。
2. **副闸门**：`run_strategy_buy()`（core/qmt_strategy.py:146）内部在 `place_order` 前再调一次轻量检查（R3/R4 的"只卖不买"），防止其它调用方（手动买入接口）绕过主闸门。
3. **R5 滑点**：在 `run_strategy_buy` 拿到成交回报（`order_res` + 成交查询）后调 `record_slippage`，与 `close` 比对写入 `risk_slippage`。

### 配置与解锁

- 阈值存入 `task_settings`（与现有配置机制一致），仿真盘用保守默认，实盘阈值需人工显式放宽并二次确认。
- 提供 `POST /api/qmt/risk/release` 接口：人工解除某策略的 R3 暂停（写 `risk_state.released_at`）。

**验收**：在 EMT 仿真构造回撤 > 3% 场景，验证 R2 触发并跳过买入、飞书告警到达、次日自动解除；构造某策略连续 5 日亏损，验证 R3 暂停且其余策略不受影响；手动解除链路通畅。

---

## 4. 风险与边界（Non-goals）

- **不自动改实盘参数**：L1/L3 的权重与参数默认只入库/推送，实盘生效必须人工确认。
- **不做日内止损**：本方案只做"日频回撤熔断 + 连续亏损暂停"，盘中实时止损属于另一项（需要行情订阅与撤单链路，工作量另计），本期不纳入。
- **不重造数据**：L2 归因全部用现有 `limit_up_predictions` / `sector_service` / `market_context` 数据，不新增外部采集。
- **依赖前提**：缺口 1（交易链路无人值守）若未先落地，缺口 2/3 的自动化调度会频繁因"QMT 未连接"空转——建议缺口 1 与缺口 3（风控前置检查 R1 已包含网关监控）并行启动。
- **已知环境债（顺带暴露，非本方案范围）**：media 后端 `server.py` 加载 `system/finacal/backend/llm_client.py` 时报 `cannot import name 'install_into_globals'`，导致 `bai_llm_load_failed`，所有 AI 生成（含 Reddit 评论草稿、预测 AI 解读）会失败。建议单独修 `llm_client.py` 接口或 `server.py` 的注入方式。

---

## 5. 建议实施顺序

```
阶段 A（风控优先，约 3–5 天，实盘前必须）
  └─ core/risk_guard.py + R1–R5 + qmt_strategy.run_strategy_buy 副闸门 + 自动买入主闸门
     （与缺口 1 的网关 watchdog 并行）

阶段 B（反思回路 L1，约 2–3 天，性价比最高）
  └─ strategy_weights 表 + recompute + _consensus_symbols 改造 + 验证任务尾部触发

阶段 C（L2 失败归因，约 3–5 天）
  └─ prediction_failures 表 + 每日归因任务 + 飞书周报

阶段 D（L3 参数重优化，约 1 周，最后）
  └─ 月度 walk-forward 任务 + strategy_param_proposals + 人工确认链路
```

**最小可行闭环**：阶段 A + B 即可让系统"既知道哪个策略更准、又不会裸奔亏穿"，是上线仿真盘的门槛组合。
