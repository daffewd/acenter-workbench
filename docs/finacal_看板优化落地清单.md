# 金融看板（finacal）优化落地清单

> 依据：`docs/量化生态集成方案_开源项目与QMT_EMT接入.md`
> 编制：2026-10-22
> 范围：`system/finacal/backend`（后端）、`app/finacal`（前端）、`system/finacal/venv`（依赖）
> 原则：不新造轮子；重依赖不进 finacal venv；先补口径可信度，再接研究/执行层。

---

## 一、现状核实（2026-10-22 实测）

| 项 | 结论 | 证据 |
|---|---|---|
| EMT 链路 | **断**：`venv_emt/` 不存在，`scripts/emt_gateway.py` 依赖缺失 | 目录探测 |
| venv 依赖 | 有 flask/pandas/sklearn/lightgbm/tushare/apscheduler；**无 akshare、quantstats、alphalens、rqalpha、vectorbt、qlib、statsmodels、ta** | `importlib.util.find_spec` 实测 |
| PyPI 可达性 | **不可达**：`pip install quantstats` 连续 5 次 SSL EOF，无法安装新包 | 2026-10-22 实测 |
| 回测成本模型 | 已补：`core/trading_utils.py` 统一 A 股成交模型（T+1/整手/涨跌停/停牌/税费/滑点），两套回测共用 | 见落地日志 P0-1 |
| 回测绩效指标 | 已补：`core/performance.py`（零依赖）输出 10 项指标 + 月度收益，接入回测接口与前端 | 见落地日志 P0-2 |
| 策略权重反馈 | **缺**：`ml_weight` 按策略写死常量，未按近期命中率回写 | `core/limit_up_predictor.py` |
| 风控 | R1–R5 已实现；R5 滑点只记录不拦截；页面不展示风控状态 | `core/risk_guard.py` |
| 网关可观测性 | `risk_guard` 仅在下单前检查连接，无交易时段常驻自检 | `core/qmt_client.py`、`scripts/start_gw.py` |
| 前端信息架构 | “旧功能”组与“策略/QMT/东财”组入口重叠 | `app/finacal/index.html` |

---

## 二、优化清单

### P0 · 一周内（先做，收益最直接）

| # | 动作 | 涉及文件 | 验收 |
|---|---|---|---|
| P0-1 | 沉淀统一 A 股成交模型：T+1、100 股整手、涨跌停不可成交、停牌跳过、卖出印花税 0.05% + 佣金（含最低 5 元）+ 过户费 + 滑点 | `core/trading_utils.py`、`core/backtest_timing.py`、`core/backtest_screener.py` | 两套回测共用同一组参数；回测结果页展示「成本假设」；关掉成本前后收益差可量化 |
| P0-2 | 绩效报告层：输出夏普、Sortino、Calmar、年化、最大回撤、月度收益，接入回测详情 | `core/performance.py`、`routes/backtest.py`、`static/modules/backtest.js` | 回测详情可看到 6 项以上绩效指标；缺失数据时降级不报错 |
| P0-3 | 网关看护：交易时段 09:15–15:05 每 10 分钟探测 57800/57801/57802，掉线飞书告警且当日去重 | `scripts/start_gw.py` 或新增 `core/gateway_watchdog.py` | 手动断开网关后 10 分钟内收到一次告警，当天不重复 |
| P0-4 | 数据新鲜度：`source_registry` 运行时补 `last_success / stale / fallback`，数据中心卡片展示 | `core/source_registry.py`、`core/data_service.py`、`static/modules/data_center.js` | 任一源回退时卡片出现「回退/过期」标记 |

### P1 · 两到四周（研究层补强）

| # | 动作 | 涉及文件 | 验收 |
|---|---|---|---|
| P1-1 | 接入 AKShare（路径 A），只补东财/zzshare 拿不到的独有数据，严守“高频走新浪/腾讯”的限流约定 | `core/source_registry.py`、`core/data_service.py`、新路由 | `/api/data_sources` 可见；不增加主行情链路延迟 |
| P1-2 | 因子评估：自算 IC、分层收益、因子衰减（不引 alphalens） | `routes/portfolio.py`、新增 `core/factor_eval.py` | 看板内可出 IC 序列与分层净值 |
| P1-3 | walk-forward：`strategy_optimizer` 全区间网格 → 训练/测试切分，前端同屏展示 IS/OOS | `core/strategy_optimizer.py`、`static/modules/strategy_optimizer.js` | 同一参数组有 IS 与 OOS 两组分数 |
| P1-4 | 反思→优化：近 20 日命中率 softmax 生成建议权重，人工确认后生效 | `core/limit_up_predictor.py`、`routes/limit_up_predictor.py` | 页面出现「建议权重 + 理由」，不自动改线上权重 |

### P2 · 按需

| # | 动作 | 说明 |
|---|---|---|
| P2-1 | 东财 EMT C++ 侧车（路径 B） | 先停旧掘金网关，只接仿真柜台；`core/emt_client.py` 与 `routes/emt.py` 零改动 |
| P2-2 | Qlib / RQAlpha（路径 C） | 注册为独立子应用或 TSP 内扩展，禁止装进 finacal venv |

---

## 三、前端信息架构调整（与 P0 并行，低风险）

1. 合并入口：将「旧功能」中的 持仓 / 自选 / 策略 / 回测 / 模拟 重构为两组
   - **交易**：账号、持仓、委托、模拟盘
   - **研究**：回测、因子、策略优化、归因
2. 新增「策略健康度」页：命中率曲线 + R1–R5 风控状态 + 滑点分布 + 实盘/回测偏差。
3. TSP iframe 内嵌范式保持不变。

---

## 四、明确不做

- `backtrader` / `backtesting.py`：停更 / AGPL 传染，现有轻量回测补成本模型即可。
- `pytdx`、`ib_insync`、`alpaca-trade-api`：已归档。
- EMT Lv2 行情：当前无打板盘口需求，暂不接。
- Qlib / torch 类重依赖进 finacal venv。
- `quantstats`：当前 PyPI 不可达；且其依赖链（yfinance/matplotlib/seaborn）过重，指标已按同口径自实现，后续网络恢复也不建议引入。

---

## 五、落地日志

| 日期 | 项 | 结果 |
|---|---|---|
| 2026-10-22 | 文档建立 | 完成 |
| 2026-10-22 | P0-1 统一成交模型 | 完成。`core/trading_utils.py` 新增 `CostModel`（佣金万2.5/最低5元、卖出印花税0.05%、过户费0.001%、滑点2bp、可整体关闭）与 `LOT_SIZE=100`、`affordable_lot_shares`、`price_limit_ratio`（主板10%/创业科创20%/北交所30%）、`is_limit_up/down`。择时回测改为「收盘出信号、次日开盘成交」，T+1、整手、涨停买不到/跌停卖不出自动顺延；条件选股回测改为调仓日收盘成交 + 滑点 + 费用，涨停剔除该股、跌停/停牌卖出顺延（最多5日）。两套回测结果均回传 `cost_model` 与 `execution` 口径。 |
| 2026-10-22 | P0-2 绩效指标层 | 完成（替代方案）。`quantstats` 安装失败（PyPI SSL EOF），改为零依赖 `core/performance.py`：总收益、CAGR、年化波动、夏普、Sortino、Calmar、最大回撤、最长回撤天数、日胜率、月度收益；择时/选股/策略回测接口均返回 `metrics`，回测详情页复用同一套指标。 |
| 2026-10-22 | 前端 | 完成。回测两个子页新增「计入交易成本」开关，结果区展示成本假设、累计费用、滑点损耗、放弃买入/顺延卖出次数，以及 Sortino/Calmar/年化波动等新指标；交易明细新增股数、费用、净收益列。静态资源版本升至 `v=20261022a`。 |
| 2026-10-22 | 回归验证 | 通过。合成 300/400 根日线验证择时：整手均为 100 的倍数、卖出日均晚于买入日、关成本前后收益差约 1 个百分点；真实库 25 个快照日验证选股：接口 code=0，费用与滑点非零，跌停顺延生效；Flask test_client 验证 `/api/backtest/fields`、`/timing`、`/screener` 均正常返回。 |
