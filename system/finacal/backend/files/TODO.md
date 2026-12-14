# 待办与方案记录

## 1. 策略回测功能

### 现状

- 实盘选股：用东财快照 9 因子（momentum/vol_ratio/turnover/amplitude/value/liquidity/sector/trend/breakout）
- `qfq_daily` 表只有 OHLCV（前复权日线）
- 现有 `evaluate_strategy_predictions` 是 T+1 评估实盘推荐，**不是回测**
- 回测能算的因子（基于 OHLCV）：
  - 当日涨幅 / 5d / 20d 累计涨幅
  - 振幅、20 日波动率（标准差）
  - RSI(14)、20 日新高 breakout、多头排列 trend
  - 量比（基于 20 日均量）
- 回测 **算不出** 的因子：PE / 换手率（需流通股本）/ 北向资金 / 财报数据

### 待决策（开工前需要拍板）

1. **回测打分用哪些因子**
   - A. 仅 OHLCV 子集（mom/vol/振幅/RSI/breakout/trend/量比）— 简单纯粹，和数据层一致
   - B. OHLCV 子集 + 沿用现有策略 weights 中能映射的因子（自动忽略 PE/换手等）
   - C. 为回测重新设计 3 个新策略，不复用现有 weights

2. **持仓与收益评估方式**
   - A. 只看 T+1（次日开盘买、收盘卖）
   - B. 用户在面板上选 1/3/5/10 日
   - C. 固定同时输出 T+1 和 T+5 两组指标

3. **交易日处理（关键）**
   - A. 从 `qfq_daily` 自身推导交易日（凡是表里出现过的 date 即交易日）— 零依赖
   - B. 用户选非交易日时，自动跳到最近交易日并提示
   - C. 用户选非交易日时直接报错让重选

4. **回测 UI 形态**
   - A. 策略卡片旁加按钮 → 弹模态框选参数
   - B. 占用现有"策略详情"面板，加一个"回测"子标签
   - C. 右侧抽屉式面板（参数表单 + 结果图表）

### 设计草案（待确认后落地）

- **新模块** `backtest.py`：
  - `BacktestEngine.run(strategy_id, start_date, end_date, hold_days)` → 主入口
  - `compute_factors(symbol, date, history)` → 仅基于 qfq_daily 算可用因子
  - `score_universe_at(date, weights)` → 信号日横截面打分
  - `evaluate_picks(picks, hold_days)` → 持仓 N 日的收益
  - `aggregate_metrics(daily_results)` → 胜率、平均收益、累计曲线、最大回撤

- **DB 新表** `backtest_runs`（id, strategy_id, start, end, hold_days, params_json, summary_json, created_at）
  和 `backtest_daily`（run_id, date, picks_json, returns_json）

- **API**
  - `POST /api/strategies/<id>/backtest` body: {start, end, hold_days, top_n} → 异步任务
  - `GET /api/backtest/runs/<run_id>` → 进度 + 结果
  - `GET /api/strategies/<id>/backtest/history` → 历史回测列表

- **交易日工具**：`qfq_store.list_trading_days(start, end)` 直接 `SELECT DISTINCT date`

---

## 2. 持仓界面非交易日仍在计算

### 问题
持仓页 / 总览页在周末、节假日仍然会拉行情、算收益；这时拿到的可能是上一交易日数据或失败回退，导致：
- 收益数字"动来动去"（其实没动，只是多次刷新拿到不同来源）
- 无意义的 API 调用浪费配额
- 用户看到的"今日收益"在非交易日语义不清

### 待办
- 后端：行情拉取入口（如 `manual_refresh` / `fetch_a_share_universe` 调用点）加交易日判断
  - 用 `qfq_store.list_trading_days` 或简单的"周末跳过 + 节假日表"
  - 非交易日：跳过拉取，复用最近一个交易日的快照
- 前端：持仓/总览页顶部显示"数据基准日：YYYY-MM-DD（非交易日，沿用上一交易日数据）"
- 决策点：节假日表怎么维护？
  - 方案 A：硬编码每年法定节假日（每年初手动更新一次）
  - 方案 B：用 `qfq_daily` 反推（只要某天 qfq_daily 有新数据就是交易日）— 但要等盘后回填才能确认
  - 方案 C：调一个公共交易日历 API（如 akshare 的 tool_trade_date_hist_sina）

### 影响范围（待排查）
- `app.py` 中所有调用 `fetch_a_share_universe` / `fetch_zzshare_a_stocks` 的端点
- `sim.py` 模拟账户每日结算逻辑
- 定时任务（如有）

---

## 3. 数据层后续优化（信号日回测前置）

- [ ] qfq_daily 全量回填完成（当前进度见 `/api/qfq/status`）
- [ ] 加 `daily_indicators` 派生表：5d/20d 累计涨幅、20d std、RSI(14)、20d 均量、20d 新高，离线预算好供回测查
- [ ] 现有 3 个新策略（双因子动量趋势 / 低波反转 / 基本面景气）权重当前是用现有 9 因子近似，等新因子上线后重写 weights
