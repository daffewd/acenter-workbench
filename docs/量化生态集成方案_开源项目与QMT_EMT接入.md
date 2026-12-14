# 工作台量化生态集成方案

> **GitHub 开源量化项目全景 + 接入金融看板的落地路径（含 QMT / EMT）**
>
> 编制日期：2026-10-22
> 适用范围：`<REPO>`（工作台）· `system/finacal`（金融看板）· `D:\files\量化\emt_api`（东财 EMT C++ SDK）
> 定位：技术选型与集成设计文档，不含任何投资建议

---

## 〇、TL;DR（先看这页）

**三个结论：**

1. **不需要新造轮子。** 工作台已经跑通两条成熟的接入范式，开源量化项目按重量级分别套用即可：
   - **库内嵌**（轻量工具）→ 进 `finacal` venv，注册进 `core/source_registry.py`
   - **网关侧车**（券商/交易执行）→ 复用现有 TCP JSON 行协议（QMT 已占 57800，EMT 已占 57801）
   - **独立子应用**（重型研究平台）→ 仿 TSP 模式，`app/apps.json` 注册 + `iframe` 嵌入

2. **EMT 有两条完全不同的链路，现状那条是断的。**
   - 现有 `emt_gateway.py` 用的是**掘金 gm SDK**（Python），但 `venv_emt/` 目录**已不存在** → 这条链路当前跑不起来
   - 你给的 `D:\files\量化\emt_api` 是**东财极速交易系统 C++ SDK**（`EMT_API_CPP_V2.27.0`），**Python 直接调不了**，必须写 C++ 侧车
   - 好消息：**协议已经定好了**（`core/emt_client.py` + `routes/emt.py` 零改动），C++ 侧车只要实现同一套 `cmd` 即可

3. **QMT 链路是通的，但卡在"客户端人工登录"这一个点上。** 自动化交易的最大障碍不是代码，是登录态。

**现状 vs 目标：**

| 能力 | 现状 | 目标 | 缺口 |
|---|---|---|---|
| 数据层 | 9 个源已注册（`source_registry.py`），SQLite 4.47GB / qfq_daily 1555 万行 | 接入 AKShare/TuShare 补因子与基本面 | 缺 ML 因子流水线 |
| 研究层 | TSP 已内嵌（:3018），自带 backtest/factor/mining | Qlib 因子 + RQAlpha 事件回测 | 两套回测口径未打通 |
| 执行层 | QMT 网关 :57800 通；EMT :57801 断（venv 缺失） | 双通道 + 东财原生 SDK | EMT 需重建（C++ 侧车） |
| 风控 | `risk_guard.py` R1/R2/R3 已实现 | 接入实盘偏差监控 | 实盘 vs 回测无对照 |
| 闭环 | 六环节完成度约 80% | 反思→优化回路 | 权重动态化未做 |

---

## 一、现状盘点（已逐项核实）

### 1.1 工作台骨架

工作台主进程 `server.py`（:58990）管理全部子应用，子应用统一在 `app/apps.json` 注册：

```json
{
  "id": "finacal", "name": "金融看板", "icon": "📈", "color": "#4dabf7",
  "workdir": "<REPO>/system/finacal",
  "command": "python server.py", "venv": "venv/Scripts/python.exe",
  "port": 58006, "open_url": "http://127.0.0.1:58006",
  "health_url": "http://127.0.0.1:58006/api/indices",
  "enabled": true, "autostart": true
}
```

**硬约束（`system/tsp/WORKBENCH_INTEGRATION.md` 已实测）：**

- `command` 必须是 `python <脚本>` 形态 —— `server.py:_spawn` 会强制把 `cmd[0]` 改写成 Python 解释器
- 解释器由 `venv` 字段决定；`venv` 为空则用工作台自带 Python
- 健康检查靠轮询 `health_url`
- UI 打开是 `<iframe src="...">`（`static/dock.js:319`），**不做代码内嵌、不做反向代理**
- 工作台刻意不提供 `/app/<name>/` 托管路由，保持"系统与应用解耦"

> **对本次集成的意义**：任何新的量化组件想进工作台，**首选就是注册成子应用**，而不是往主进程里塞代码。

### 1.2 金融看板（finacal，:58006）

| 层 | 位置 | 事实 |
|---|---|---|
| 前端 | `app/finacal/index.html` + `static/modules/*.js` | 30 个 ES 模块（另有 3 个 .bak 备份）；无框架；ECharts 已引入 |
| 后端 | `system/finacal/backend/` | Flask 蓝图工厂模式 |
| 数据 | `data/finacal/stock_wealth.db` | SQLite 4.47GB，qfq_daily 1555 万行，日增约 2.2 万行 |
| 依赖 | `system/finacal/venv/` | flask + sklearn + lightgbm + pandas + apscheduler |

**后端蓝图注册模式**（`backend/app.py:28-52` 导入，`:460-624` 注册）：

```python
from routes.qmt import create_qmt_blueprint
from routes.emt import create_emt_blueprint
app.register_blueprint(create_qmt_blueprint({...}))
app.register_blueprint(create_emt_blueprint({...}))
```

**前端 API 约定**（`app/finacal/static/modules/api.js`）：

```javascript
const API_BASE = '';
export async function apiGet(path) {          // → fetch(API_BASE + path)
  const res = await fetch(API_BASE + path);
  const json = await res.json();
  if (json.code !== 0) throw new Error(json.msg || 'API error');
  return json.data;                            // 统一 {code, msg, data} 信封
}
```

> 新增后端接口时，`code=0` 成功 / 非 0 失败这个信封必须遵守，否则前端 37 个模块的取数全要改。

**已注册蓝图（部分）**：market、admin、reference、watchlist、market_intel、portfolio、recommendations、agbank、qfq、tasks、us、news、backtest、**qmt**、**emt**、em、paper、stock_picker、limit_up_predictor、strategy_optimizer、gold、card、xiaoshi、data_center、agent_analysis、llm。

### 1.3 交易网关三件套 —— 本次集成的关键发现

**范式统一为：Flask 主进程 ↔ TCP socket（JSON 行协议）↔ 独立网关进程。**

```
┌────────────────┐   TCP 127.0.0.1:57800   ┌──────────────────────┐
│ finacal Flask  │◄────────────────────────►│ qmt_gateway.py       │
│ core/qmt_client│   {"id","cmd","args"}\n  │ 用 QMT 自带 pythonw  │
└────────────────┘   ← {"id","ok","data"}    │ 执行 xtquant 命令     │
                                                └──────────────────────┘
┌────────────────┐   TCP 127.0.0.1:57801   ┌──────────────────────┐
│ finacal Flask  │◄────────────────────────►│ emt_gateway.py       │
│ core/emt_client│                          │ 用掘金 gm SDK        │
└────────────────┘                          └──────────────────────┘
```

**协议规范**（`core/emt_client.py:39-66`、`scripts/emt_gateway.py:94-99`）：

```
请求：{"id": "0", "cmd": "<cmd>", "args": {...}}\n
成功：{"id": "0", "ok": true,  "data": {...}}\n
失败：{"id": "0", "ok": false, "error": "..."}\n
```

**当前三个网关的真实状态：**

| 网关 | 端口 | 实现 | 状态 |
|---|---|---|---|
| QMT | 57800 | `scripts/qmt_gateway.py`（33KB），QMT 自带 pythonw 跑 xtquant | ✅ 通 |
| EMT（掘金） | 57801 | `scripts/emt_gateway.py`（15.6KB），`from gm.api import ...` | ⚠️ **断**：`venv_emt/` 目录不存在 |
| PTrade | 57802 | `scripts/ptrade_gateway.py` | 骨架 |

**QMT 网关的关键设计（必须理解，否则会重复踩坑）：**

`core/qmt_client.py:7-10` 明确写了这个坑：

> TRAE 给 Flask 进程注入的 sandbox（Job Object）会限制子进程的系统 IPC 访问，导致 `xttrader.connect()` 返回 -1。**网关必须脱离 sandbox，由独立启动器（`scripts/start_gw.py`）启动。**

配套事实：
- 网关解释器必须是 QMT 自带的 `D:\国金QMT交易端模拟\bin.x64\pythonw.exe`（`core/qmt_client.py:34`）
- 拉起方式必须是 CIM（`Invoke-CimMethod Win32_Process.Create`），**不能用 DETACHED_PROCESS** —— 同样会被 Job Object 杀掉（`docs/finacal自动化闭环升级方案.md` 缺口 1）
- 客户端本身要人工登录（`XtItClient.exe` 停在登录页 → connect 返回 -1）

**交易终端启动器**（`core/qmt_terminal.py:26-32` + `data/terminal_launchers.json`）：

| id | 名称 | exe |
|---|---|---|
| `qmt_sim` | QMT 模拟 | `D:\国金QMT交易端模拟\bin.x64\XtItClient.exe` |
| `qmt_live` | QMT 实盘 | `D:\国金证券QMT交易端PTRADE\bin.x64\XtItClient.exe` |
| `ptrade_sim` / `ptrade_live` | PTrade 模拟/实盘 | `D:\program\ptrade_UAT\PTrade.exe` / `D:\program\ptrade\PTrade.exe` |
| `em_client` | 东方财富客户端 | `D:\program\dongfangcaifu\mainfree.exe` |
| `em_juejin` | 东财量化掘金 | `D:\program\掘金量化\Eastmoney Goldminer3\emgm3.exe` |

> `em_juejin` 这条正是**掘金 gm SDK** 的载体 —— 现有 EMT 链路依赖它运行。

### 1.4 已有对外路由（接入新能力的挂载点）

**QMT**（`routes/qmt.py`，27 个端点）：

```
/api/qmt/status  /start  /connect  /quotes  /kline  /kline_min
/api/qmt/account /positions /orders  /place_order  /cancel_order
/api/qmt/trade_log  /diag
/api/qmt/strategy/settings  /<strategy>/run_paper  /detail  /buy  /sell  /reset  /refresh_equity
/api/qmt/risk/state  /release  /config
/api/qmt/sim/state  /bringup
/api/terminal/launchers  /api/terminal/launch
```

**EMT**（`routes/emt.py`）：

```
/api/emt/status  /quotes  /account  /positions  /orders
/api/emt/place_order  /cancel_order  /trade_log
```

**数据源目录**（`core/source_registry.py:12-121`）：9 个源，每个带 `id/name/origin/priority/auth/risk/status/capabilities/finacal_usage/note`，通过 `/api/data_sources` 暴露。前端 `data_center.js` 已有卡片化展示。

### 1.5 TSP 量化面板 —— 内嵌重型应用的现成先例

`system/tsp/` 是**完整独立应用**（FastAPI + React + Polars/DuckDB/vectorbt），源自开源 `tick-stock-panel`，已按"子应用 + iframe"模式内嵌：

- `app/apps.json` 注册 `tsp`（:3018，`health_url=/health`）
- `app/finacal/static/modules/tsp.js` 在 finacal 内注入 iframe 加载 `http://127.0.0.1:3018`
- 前端导航栏有「📊 量化面板」按钮，`nav.js` 的 `switchFeature` 动态 import
- 离线兜底：跨源读不到 `contentWindow`，改用 fetch `TSP_URL + '/health'` 判定（`Access-Control-Allow-Origin: *`）

TSP 后端已经具备：`backtest/engine.py`(147KB)、`backtest/factor.py`(51KB)、`backtest/mining.py`、`strategy/monitor.py`(81KB)、`jobs/daily_pipeline.py`(63KB)、`plugins/fuyao/provider.py`(50KB)、`tickflow/repository.py`(116KB)。

> **这意味着：如果你要接 Qlib/RQAlpha/vn.py 这类重型项目，TSP 内部扩展比 finacal 内新建更省事。**

### 1.6 风控与 AI 投研

- `core/risk_guard.py`：R1 前置检查（`:197`）、R2 单日回撤熔断（阈值 3.0%，`:23`）、R3 连续亏损 5 天暂停（`:24`），`check_strategy_allowed()`（`:250`）是下单前统一入口
- `agent/tradingagents/`：AI 投研 agent，报告落 `system/finacal/backend/data/agent_reports/reports/<code>_<ts>/`，含 `1_analysts` / `2_research` / `3_trading` / `4_risk` / `5_portfolio` / `complete_report.md` 六段式结构
- `core/market_context.py`：Market Light 大盘温度（0-100）、`build_decision_signal()` 标准化决策信号（action / confidence / position_hint / risk_flags）

### 1.7 现有闭环完成度（引自 `docs/finacal自动化闭环升级方案.md`）

| 环节 | 完成度 | 卡点 |
|---|---|---|
| 1. 自动拉数据 | 95% | zzshare 限速 ~0.4 只/秒，全市场增量 3-4 小时 |
| 2. 回测 | 80% | 缺交易成本/滑点建模、缺 walk-forward 强制样本外 |
| 3. 预测 | 90% | 5 策略涨停预测（规则初筛 + LightGBM/RF 排序） |
| 4. 自动化交易 | 60% | **QMT connect 需人工登录、EMT 需终端运行** |
| 5. 自动反思 | 85% | 双层口径验证 + 飞书推送 |
| 6. 反思→优化 | 20% | **正确率数据已沉淀但无反馈回策略的机制** |

---

## 二、GitHub 开源量化项目全景

> **数据来源：GitHub REST API 逐仓库实时核验，采集于 2026-10-22。** 星标、最近提交、许可证、归档状态均为仓库真实状态；搜索结果里的二手排名未采信。
> 交互式版本：`research/github-quant-repos.html`（可筛选排序的单文件页面）。

### 2.1 A股 / 中国市场（19 个）

| 项目 | Stars | 许可证 | 最近提交 | 定位与注意事项 |
|---|---:|---|---|---|
| **microsoft/qlib** | 49,591 | MIT | 2026-10-22 | AI 量化平台。China Alpha158/Alpha360 数据集、LightGBM/深度学习/RL、组合回测。官方数据集曾因数据政策临时下线，建议自备数据 |
| **microsoft/RD-Agent** | 15,019 | MIT | 2026-10-21 | AI 自动迭代因子与模型，配合 Qlib |
| **akfamily/akshare** | 23,037 | MIT | 2026-10-21 | 免费数据接口，几乎每日更新。个别接口偶发抖动需校验 |
| **myhhub/stock** | 14,842 | Apache-2.0 | 2026-04-02 | A股工具箱：指标、筹码分布、形态识别、选股、回测验证 |
| **waditu/tushare** | 15,457 | BSD-3 | 2024-03-13 | 仓库停更两年多，但 Tushare Pro 服务与文档仍在，需 token。`source_registry` 里已登记为 `optional` |
| **vnpy/vnpy**（VeighNa） | 45,977 | MIT | 2026-10-06 | 国内实盘事实标准：行情/交易/风控/策略全栈，CTP 成熟，支持 XTP、华鑫奇点、东证 OST、东方财富 EMT 等网关。**与现有 QMT 网关范式高度同构** |
| **yutiansut/QUANTAXIS** | 11,301 | MIT | 2026-09-18 | 纯本地全栈：数据/回测/模拟/交易/可视化/多账户，任务调度 + 分布式 |
| **StockSharp/StockSharp** | 10,954 | 自定义 | 2026-10-20 | C# 算法交易平台，覆盖股票/外汇/加密/期权。许可证非标准，商用需自查 |
| **shidenggui/easytrader** | 10,265 | 无 | 2026-10-16 | 同花顺/miniqmt/雪球客户端封装。无 LICENSE，且受客户端升级、验证码、券商风控影响 |
| **ricequant/rqalpha** | 6,836 | 自定义 | 2026-10-22 | 事件驱动回测/模拟/实盘，Mod 插件体系（账户/风控/撮合/成本）。**非商业使用限制** |
| **wondertrader/wondertrader** | 6,397 | MIT | 2026-09-01 | C++ 研发交易一站式框架 |
| **waditu/czsc** | 6,438 | 自定义 | 2026-10-16 | 缠论，1.0 后核心迁到 Rust + PyO3，220+ 信号函数 |
| **shinnytech/tqsdk-python** | 5,095 | — | 2026-10-21 | 天勤量化开发包，期货为主。做 A 股期货最省事 |
| **shidenggui/easyquotation** | 5,470 | MIT | 2026-02-28 | 免费实时行情（新浪/腾讯/集思录） |
| **Micro-sheep/efinance** | 4,090 | MIT | 2026-07-17 | 东财系基金/股票/债券/期货数据 |
| **zvtvz/zvt** | 4,315 | MIT | 2026-07-01 | 模块化量化框架：增量入库、标签系统、REST API、UI |
| **fasiondog/hikyuu** | 3,570 | Apache-2.0 | 2026-10-22 | C++ 高性能回测引擎 |
| **mpquant/Ashare** | 3,912 | 无 | 2025-12-24 | 新浪+腾讯双源自动故障切换的实时行情封装 |
| **rainx/pytdx** | 1,553 | 无 | 2020-04-15 | ⚠️ **已归档**，仅供老项目参考 |

### 2.2 美股 / 全球市场（25 个）

| 项目 | Stars | 许可证 | 最近提交 | 定位与注意事项 |
|---|---:|---|---|---|
| **openbq-org/OpenBB** | 74,539 | 自定义 | 2026-10-18 | 开源金融数据平台，聚合多源 + 投研终端 + AI Agent 接口 |
| **nautechsystems/nautilus_trader** | 30,591 | LGPL-3.0 | 2026-10-22 | Rust 生产级引擎，回测与实盘同代码路径 |
| **wilsonfreitas/awesome-quant** | 30,247 | — | 2026-10-22 | 30k★ 资源清单，找项目/论文的第一站 |
| **ranaroussi/yfinance** | 25,585 | Apache-2.0 | 2026-10-22 | 免费行情，美股入门首选。`source_registry` 已登记为 `candidate` |
| **mementum/backtrader** | 23,543 | GPL-3.0 | 2024-08-19 | 经典事件驱动回测。停更但教程海量，GPL-3.0 对闭源有传染性 |
| **QuantConnect/Lean** | 22,145 | Apache-2.0 | 2026-10-21 | 引擎级多资产，实盘对接 IB/Alpaca |
| **stefan-jansen/machine-learning-for-trading** | 21,514 | MIT | 2026-10-22 | 《Machine Learning for Trading》第三版全部代码，系统学习首选 |
| **AI4Finance-Foundation/FinGPT** | 21,447 | MIT | 2026-09-23 | 开源金融大语言模型，权重在 HuggingFace |
| **AI4Finance-Foundation/FinRL** | 16,783 | MIT | 2026-10-20 | 金融强化学习框架 |
| **TA-Lib/ta-lib-python** | 12,326 | BSD-2 | 2026-10-19 | 200+ 技术指标，跨市场通用 |
| **polakowo/vectorbt** | 9,489 | 自定义 | 2026-10-19 | 向量化研究引擎，万次参数扫描。非标准许可，商用需自查 |
| **kernc/backtesting.py** | 9,106 | AGPL-3.0 | 2026-08-05 | 极简回测，上手最快。**AGPL-3.0 对闭源商用有强传染性** |
| **jesse-ai/jesse** | 8,684 | MIT | 2026-10-22 | 高级加密交易机器人，框架设计值得借鉴 |
| **ranaroussi/quantstats** | 7,734 | Apache-2.0 | 2026-09-27 | 一行生成 HTML 绩效报告（夏普/Sortino/Calmar/回撤） |
| **quantopian/pyfolio** | 6,432 | Apache-2.0 | 2023-12-23 | 组合与风险分析。已停更，新项目改用 quantstats |
| **PyPortfolio/PyPortfolioOpt** | 6,117 | MIT | 2026-07-07 | 有效前沿、Black-Litterman、HRP、税收优化 |
| **bukosabino/ta** | 5,237 | MIT | 2026-03-18 | 纯 pandas/numpy 指标库，零编译依赖 |
| **hudson-and-thames/mlfinlab** | 4,949 | 自定义 | 2023-10-02 | AFML 配套实现。停更且新版转闭源，**只作参考实现阅读** |
| **dcajasn/Riskfolio-Lib** | 4,555 | BSD-3 | 2026-10-04 | 数十种风险度量 + 风险预算/约束模型 |
| **quantopian/alphalens** | 4,476 | Apache-2.0 | 2024-02-12 | 因子评估：IC、分层收益、因子衰减。停更但仍是事实标准 |
| **pmorissette/bt** | 3,000 | MIT | 2026-10-20 | 基于资产配置思路的灵活回测，小而专 |
| **stefan-jansen/zipline-reloaded** | 1,968 | Apache-2.0 | 2026-10-19 | Zipline 社区复活分支，point-in-time 数据包（防未来函数） |
| **ib-api-reloaded/ib_async** | 1,766 | BSD-2 | 2026-10-15 | IBKR 同步/异步框架，`ib_insync` 的继任者（后者已归档） |
| **alpacahq/alpaca-py** | 1,563 | Apache-2.0 | 2026-10-22 | Alpaca 官方 SDK（老的 `alpaca-trade-api-python` 已归档） |
| **quantopian/empyrical** | 1,515 | Apache-2.0 | 2024-07-26 | 常用风险绩效指标，已被 quantstats 取代 |

### 2.3 推荐技术栈

**A股**
```
AKShare / TuShare 取数 → Qlib 做因子与 ML → RQAlpha 做事件回测 → vn.py 接实盘
轻量替代：AKShare → backtesting.py / vectorbt 快速回测 → easytrader（仅模拟盘）
期货方向：vn.py + CTP  或  tqsdk-python
技术面：CZSC（缠论/Rust） / Hikyuu（C++） / TA-Lib / ta
```

**美股**
```
yfinance / OpenBB 取数 → vectorbt / backtesting.py 筛参数 → LEAN 或 Nautilus 做生产引擎 → ib_async / alpaca-py 接券商
评估组合：alphalens（IC/分层）+ quantstats（绩效报告）+ PyPortfolioOpt / Riskfolio（组合优化）
```

**AI 方向**
```
Qlib → RD-Agent（让 AI 自动迭代因子与模型）→ FinRL（强化学习）→ FinGPT（大模型金融应用）
```

**与工作台的映射（重点）**

| 开源项目 | 落到工作台的哪个位置 |
|---|---|
| AKShare / TuShare / yfinance | `core/source_registry.py` 新增条目 → `core/data_service.py` 取数 |
| Qlib | 独立子应用（依赖重）或 TSP 内扩展；产出因子表落 SQLite |
| RQAlpha | 事件驱动回测，与现有 `routes/backtest.py` 并列成第二套口径 |
| vectorbt / backtesting.py | 参数网格搜索可替换/补强 `core/strategy_optimizer.py`（12.8KB） |
| quantstats / alphalens | 绩效报告与因子评价，接 `routes/portfolio.py` |
| PyPortfolioOpt / Riskfolio | 组合优化，可接 `core/recommender.py` / `core/sim.py` |
| vn.py | **网关范式同构**，可作为 QMT/EMT 之外的第三个执行通道 |
| TradingAgents（已在 `agent/`） | AI 投研，对接 `core/ai_decision.py` / `core/agent_analysis.py` |

### 2.4 避坑清单（核验后确认的真实状态）

**已归档 / 已废弃 —— 别接这些**

| 旧项目 | 换什么 |
|---|---|
| `ib_insync`（3,282★，2024 归档） | `ib_async` |
| `alpaca-trade-api-python`（1,881★，归档） | `alpaca-py`（官方） |
| `pytdx`（通达信协议，2020 归档） | `Ashare` 或 `easyquotation` |
| `pandas-ta` 原仓库（已 404） | `pandas-ta-classic` 或 `ta` |

**停更但仍好用（读代码有价值，长期生产要谨慎）**
`backtrader`(2024-08) · `alphalens`(2024-02) · `pyfolio`(2023-12) · `empyrical`(2024-07) · `mlfinlab`(2023-10 且转闭源) · `tushare` 仓库(2024-03，但 Pro 服务在跑)

**许可证陷阱（商用前必须自查）**

| 许可证 | 项目 | 风险 |
|---|---|---|
| AGPL-3.0 | `backtesting.py` | 对闭源商用**强传染**，网络服务也会触发 |
| GPL-3.0 | `backtrader` | 同上 |
| LGPL-3.0 | `nautilus_trader` | 动态链接一般可接受，需核对条款 |
| 自定义/非标准 | `RQAlpha` `vectorbt` `OpenBB` `StockSharp` `czsc` `mlfinlab` | 各有附加条款，逐个读 LICENSE |
| 无 LICENSE | `easytrader` `Ashare` | 等于保留全部权利，不可商用 |

**A 股回测必须补齐的规则**（不补，回测收益会严重虚高）
T+1 · 100 股整手 · 涨跌停 · 停牌/ST/退市 · 印花税+佣金+过户费+滑点+冲击成本 · 财报披露时点导致的未来函数 · 指数成分历史变化

---

## 三、接入工作台的三条路径（架构决策）

### 路径 A：库内嵌（轻量工具，半天到 2 天）

**适用**：AKShare、TuShare、yfinance、quantstats、PyPortfolioOpt、ta/TA-Lib、czsc

```
finacal venv (venv/Scripts/python.exe)
   └─ core/source_registry.py   ← 新增数据源条目（id/name/origin/priority/auth/risk/status/capabilities/finacal_usage/note）
   └─ core/data_service.py      ← 新增 fetch_xxx()，遵守现有优先级与限流约定
   └─ routes/<新蓝图>.py        ← create_xxx_blueprint(deps) 工厂 + app.py 注册
   └─ app/finacal/static/modules/<新模块>.js  ← apiGet('/api/xxx')
```

**动作清单**
1. `pip install` 到 `system/finacal/venv/`（⚠️ 该 venv 已有 sklearn/lightgbm 依赖，升级前先 `pip freeze > freeze.txt`）
2. `source_registry.py` 的 `SOURCE_CATALOG` 追加条目（照抄现有字段结构，前端 `data_center.js` 会自动展示）
3. 新建 `core/xxx_service.py` + `routes/xxx.py`（蓝图工厂模式）
4. `app.py` 导入 + `register_blueprint`
5. 前端新建 `static/modules/xxx.js`，`nav.js` 的 `switchFeature` 里动态 import

**注意**：现有限流约定 —— 高频行情优先走低风控源（新浪/腾讯/zzshare），东财只承接独有数据并统一限流（`files/数据源迁移.md`）。新源接入要遵守这个优先级，否则会把封禁风险引进主链路。

---

### 路径 B：网关侧车（券商 / 交易执行，1-3 天）

**适用**：QMT（已有）、EMT（要建）、PTrade（骨架）、vn.py 新增通道

```
┌──────────────────────┐
│ finacal Flask 主进程 │  core/xxx_client.py  ← 只做 socket 收发，不含业务
└──────────┬───────────┘
           │ TCP 127.0.0.1:57xxx   JSON 行协议
┌──────────▼───────────┐
│ 独立网关进程         │  ← 必须是券商自带解释器 / 独立 venv
│ （脱离 sandbox）     │     承载 SDK 特有依赖
└──────────────────────┘
```

**为什么必须独立进程**（`core/qmt_client.py:7-10` 已实测）：主进程若由 IDE/TRAE 启动，会被注入 sandbox（Windows Job Object），子进程的系统 IPC 访问被限制 → `xttrader.connect()` 返回 -1。**这不是 QMT 的问题，是沙箱问题。**

**协议复用**：`core/xxx_client.py` 的 `_call(cmd, args, timeout)` + 网关侧 `_ok/_err` 已经是通用实现。新增一个网关 = 写一个 `xxx_gateway.py`，**客户端和路由层几乎不用改**。

---

### 路径 C：独立子应用（重型研究平台，3-10 天）

**适用**：Qlib、RQAlpha、vn.py 完整平台、nautilus_trader、LEAN、TradingAgents

```
app/apps.json  ← 追加一条（id/name/description/icon/color/workdir/command/venv/port/open_url/health_url/enabled/autostart/_note）
system/<新应用>/server.py   ← 启动器，仿 TSP
app/finacal/index.html  ← 导航栏加按钮 data-feature="xxx"
app/finacal/static/modules/nav.js  ← showView 映射 + switchFeature 动态 import
app/finacal/static/modules/xxx.js  ← 仿 tsp.js：注入 iframe + /health 探活 + 离线兜底
```

**参考实现**：`app/finacal/static/modules/tsp.js`（2.9KB）已经把三个坑都踩过了 —— ① 跨源读不到 `contentWindow`，用 `fetch(TSP_URL + '/health')` 判定；② 切走再切回要复查并自动重载 iframe；③ 离线提示用绝对定位挂在容器内，不要用 toast（会消失）。

**决策矩阵**

| 维度 | A 库内嵌 | B 网关侧车 | C 独立子应用 |
|---|---|---|---|
| 依赖隔离 | ❌ 污染 finacal venv | ✅ 完全隔离 | ✅ 完全隔离 |
| 启动方式 | 随 finacal | 独立启动器 | apps.json 注册 |
| 前端集成 | 原生模块（同源，最顺） | 同路径 API，最顺 | iframe（跨源，有 CSP/cookie 坑） |
| 生命周期 | 随 finacal | 需 watchdog | 工作台托管（最省心） |
| 适合 | 纯函数库 | 券商 SDK | 完整平台 |

> **选型建议**：
> - Qlib 这种依赖重的（torch 级别）→ **路径 C**，别塞 finacal venv
> - RQAlpha / vectorbt 这种中等依赖 → **路径 C** 或 TSP 内扩展
> - AKShare / quantstats / PyPortfolioOpt → **路径 A**
> - EMT C++ SDK → **路径 B**（没得选，C++ 进不了 Python venv）

---

## 四、QMT 接入（现状可用，重点是加固）

### 4.1 现状链路

```
前端 app/finacal/static/modules/qmt.js (32KB)
   ↓ apiGet('/api/qmt/...')
路由 routes/qmt.py (35KB)  ── 22 个端点
   ↓ core/qmt_client.qmt
TCP 127.0.0.1:57800
   ↓
网关 scripts/qmt_gateway.py (33KB)  ← QMT 自带 pythonw.exe
   ↓ xtquant
国金 QMT 客户端 XtItClient.exe  ← 需人工登录
```

### 4.2 可直接复用的现成件

| 能力 | 位置 | 说明 |
|---|---|---|
| 客户端 | `core/qmt_client.py` | `ping/connect/status/quotes/kline/kline_min/account/positions/orders/place_order/cancel_order/diag_account` |
| 终端拉起 | `core/qmt_terminal.py` | 6 个终端启动器，含 QMT 模拟/实盘、PTrade、东方财富客户端、掘金量化 |
| 策略 | `core/qmt_strategy.py` (48KB) | 策略级买入/卖出/重置/权益刷新 + 纸上交易 |
| 风控 | `core/risk_guard.py` | R1 前置检查 / R2 回撤熔断 / R3 连续亏损暂停 |
| 仿真 | `core/paper.py`、`core/paper_strategy.py`、`core/sim.py` | `routes/qmt.py` 有 `/api/qmt/sim/state`、`/bringup` |
| 数据回填 | `scripts/backfill_qmt.py`、`scripts/qmt_backfill.py` | 已有 K 线回填脚本 |
| 诊断 | `scripts/qmt_diag*.py`（8 个）、`scripts/diag_xtquant.py` | 现成的分层诊断脚本 |

### 4.3 与开源项目的结合点

| 需求 | 建议 | 理由 |
|---|---|---|
| 事件驱动实盘引擎 | 引入 **vn.py** 作为**新网关通道**（路径 B），端口如 57803 | vn.py 的 CTP/XTP/EMT 网关成熟，且与现有"网关侧车"范式完全同构 |
| A股规则回测 | 引入 **RQAlpha**（路径 C 或 TSP 内扩展） | 事件驱动、Mod 插件，已内置 T+1/涨跌停/印花税等 A 股约束 |
| 因子选股 | 引入 **Qlib**（路径 C） | Alpha158/Alpha360 + LightGBM，直接对接现有 `core/limit_up_predictor.py` 的 ML 双层引擎 |
| 参数搜索 | **vectorbt / backtesting.py** 补强 `core/strategy_optimizer.py` | 现有 optimizer 只服务选股/择时，与 s1-s5 策略参数不联动（升级方案缺口 2 第 3 层） |
| 绩效评估 | **quantstats** 替换/补充 pyfolio | pyfolio 停更三年，quantstats 活跃且一行出 HTML 报告 |
| 因子诊断 | **alphalens** 接 `routes/portfolio.py` | IC/分层/衰减，多因子工作流标配 |

### 4.4 已知坑（照抄升级方案的结论，别重踩）

1. **登录态是硬伤**：QMT 客户端需人工登录，`xttrader.connect()` 返回 -1。watchdog 只能"自动重启 + 及时告警"，**登录本身可能始终需要人工**。建议：① 调研 miniQMT 命令行自动登录 / 记住会话；② 短期每天开盘前飞书提醒人工点开；③ 告警当日只发一次，不重复轰炸
2. **网关必须脱离 sandbox**：用 `scripts/start_gw.py` 或 CIM `Invoke-CimMethod Win32_Process.Create` 启动；**不要用 DETACHED_PROCESS**（会被 Job Object 杀掉）
3. **解释器必须是 QMT 自带的**：`D:\国金QMT交易端模拟\bin.x64\pythonw.exe`（Python 3.6），不能用 finacal venv 的 Python —— xtquant 只在自带环境里可用
4. **网关掉线无监控**：`qmt_client.start()` 失败只打 WARN。交易时段（09:15-15:05）每 10 分钟自检 57800/57801/57802 三个端口
5. **合规**：程序化交易需符合券商与监管要求，务必先在模拟盘跑通

### 4.5 建议动作

| # | 动作 | 工作量 | 验收 |
|---|---|---|---|
| 1 | 网关 watchdog + 交易时段自检 + 飞书告警（当日去重） | 1 天 | 连续 5 交易日无人工干预，通道可用率 ≥ 95% |
| 2 | QMT 客户端登录态保持调研（命令行自动登录 / 会话记忆） | 0.5-1 天 | 给出可行/不可行结论与替代方案 |
| 3 | 补 `routes/qmt.py` 的实盘 vs 回测偏差监控 | 2 天 | 每日产出滑点偏差超阈值清单 |
| 4 | `source_registry` 接入 AKShare / TuShare 作为研究层数据源 | 0.5 天 | `/api/data_sources` 可见，新源可用 |

---

## 五、EMT 接入（重点：东财 C++ 原生 SDK）

### 5.1 先辨析：两条 EMT 链路不是一回事 ⚠️

| | 链路 1：现有（掘金 gm） | 链路 2：你要接的（东财 EMT） |
|---|---|---|
| SDK | `gm.api`（掘金量化，Python） | `emt_api.h` / `emt_trader_api.h`（东财极速交易，C++） |
| 来源 | `D:\program\掘金量化\Eastmoney Goldminer3\emgm3.exe` | `D:\files\量化\emt_api`（`EMT_API_CPP_V2.27.0`） |
| 载体 | Python 3.8 + `venv_emt/` | 头文件 + DLL（`lib/windows/x64/`） |
| 语言 | Python | **C++（Python 调不了）** |
| 现状 | ⚠️ **`venv_emt/` 目录不存在 → 跑不起来** | 未接入 |
| 网关 | `scripts/emt_gateway.py`（已写好，15.6KB） | 需新写 C++ 侧车 |

`core/emt_client.py:4-8` 的注释写得很清楚："通过 TCP socket 与独立运行的东财网关进程（`scripts/emt_gateway.py`，**venv_emt Python 3.8 + gm SDK**，监听 57801）通信。"

而 `emtlivetest.py` 也是掘金 gm 的实盘仿真测试（`from gm.api import run, ... MODE_LIVE`，账号 11939，标的 SHSE.601288）。

> **所以：你要的东财 EMT 和现有的 EMT 是两套东西。** 现有那条要先决定是修复（重建 `venv_emt` + 装 `gm`）还是废弃（直接换东财原生 SDK）。下面按**换原生 SDK** 写方案。

### 5.2 东财 EMT C++ SDK 形态

```
D:\files\量化\emt_api\
├── include\
│   ├── emt_trader_api.h        (132KB)  交易类 API + TraderSpi 回调
│   ├── emt_quote_api.h         ( 25KB)  行情类 API
│   ├── emt_api.h               (126KB)  聚合头
│   ├── emt_api_data_type.h     ( 32KB)  枚举与结构体
│   ├── quote_api_lv2.h         ( 6KB)  Lv2 行情
│   ├── quote_api_bse.h         ( 3KB)  北交所行情
│   └── quote_struct_*.h / sse_hpf_define.h / sze_hpf_define.h
├── lib\windows\x64\
│   ├── emt_api.dll             (909KB)   聚合库
│   ├── emt_quote_api.dll       (275KB)   行情库
│   └── emt_trader_api_c.dll    ( 29KB)   交易库 C 版
├── demo\
│   ├── trade_demo.cpp          ← 交易完整流程范本
│   ├── quote_demo.cpp / quote_demo_lv2.cpp / quote_demo_bse.cpp
│   └── quote_login_demo_lv2.cpp
└── doc\
    ├── 东方财富证券极速交易系统交易API开发手册.md   (411KB)
    ├── 东方财富证券极速行情系统行情API开发手册.md  (89KB)
    ├── 东方财富证券极速行情系统Lv2行情API开发手册.md (122KB)
    ├── 东方财富证券极速行情系统北交所极速行情API开发手册.md (15KB)
    ├── EMTAPI常见问题.md (14KB)
    └── 交易系统各业务接口代码示例.md (46KB)
```

**关键 API（`include/emt_trader_api.h`）**

| 接口 | 行号 | 说明 |
|---|---:|---|
| `CreateTraderApi(client_id, log_path, log_level)` | — | client_id 取 1-127，同资金账号多端登录不得重复 |
| `RegisterSpi(TraderSpi*)` | `:691` | 挂回报回调 |
| `SubscribePublicTopic(EMT_TERT_QUICK)` | `:720` | 订阅公共流（QUICK = 只订阅登录后的数据流） |
| `Login(ip, port, user, password, EMT_PROTOCOL_TCP, ...)` | `:742` | 返回 `session_id`；0 = 失败 |
| `Logout(session_id)` | `:747` | |
| `InsertOrder(EMTOrderInsertInfo*, session_id)` | `:760` | 返回 `order_emt_id`；0 = 失败 |
| `CancelOrder(order_emt_id, session_id)` | `:767` | 成功回调 OnOrderEvent，失败回调 OnCancelOrderError |
| `QueryOrdersByPage(EMTQueryOrderByPageReq*, session_id, request_id)` | `:796` | 分页查委托 |
| `QueryUnfinishedOrders(session_id, request_id)` | `:788` | 未完成委托 |
| `QueryTrades(...)` / `QueryTradesByPage(...)` | `:812`/`:820` | 成交查询 |
| `QueryPosition(ticker, session_id, request_id, market)` | `:829` | 查持仓 |
| `QueryPositionByPage(...)` | `:837` | 分页查持仓 |
| `QueryAsset(session_id, request_id)` | `:843` | 查资金 |
| `GetApiLastError()` | `:696` | 取 `EMTRI{error_id, error_msg}` |
| `GetTradingDay()` | `:687` | 交易日 |

**SPI 回调**（`include/emt_trader_api.h:37-620`）：

```
OnConnected / OnDisconnected(reason) / OnError(EMTRI*)
OnOrderEvent(EMTOrderInfo*, EMTRI*, session_id)         ← 报单状态每次变化都回调
OnTradeEvent(EMTTradeReport*, session_id)               ← 分笔成交会多次回调
OnCancelOrderError(EMTOrderCancelInfo*, EMTRI*, session_id)
OnQueryOrder / OnQueryOrderByPage / OnQueryTrade / OnQueryPosition / OnQueryPositionByPage
OnQueryAsset / OnQueryFund / OnQueryUnfinishedOrders...
```

**枚举**（`include/emt_api_data_type.h`）：

| 枚举 | 值 | 行号 |
|---|---|---|
| `EMT_MKT_SZ_A` / `EMT_MKT_SH_A` / `EMT_MKT_BJ_A` | 1 / 2 / 5 | `:96-100` |
| `EMT_PRICE_LIMIT`（限价） | 1 | `:109` |
| `EMT_PRICE_FORWARD_BEST`（本方最优/市价） | — | `:114` |
| `EMT_SIDE_BUY` / `EMT_SIDE_SELL` | 1 / 2 | `:138-140` |
| `EMT_BUSINESS_TYPE_CASH`（普通股票业务） | 0 | `:300` |
| `EMT_ORDER_STATUS_*` | ALLTRADED=1 / PARTTRADED=2 / CANCELED=5 / REJECTED=6 | `:233-240` |

**报单结构**（取自 `demo/trade_demo.cpp:58-68`）：

```cpp
EMTOrderInsertInfo order_info{0};
order_info.order_client_id = client_order_id++;   // 本地唯一序号
memcpy(order_info.ticker, "000001", 7);           // 6 位代码
order_info.market    = EMT_MKT_SZ_A;              // 交易市场
order_info.price     = 10;
order_info.price_type = EMT_PRICE_FORWARD_BEST;    // 限价单用 EMT_PRICE_LIMIT
order_info.side      = EMT_SIDE_BUY;
order_info.business_type = EMT_BUSINESS_TYPE_CASH;
order_info.quantity  = 100;                       // 必须 100 的整数倍
auto emt_id = trader_api_->InsertOrder(&order_info, session_id);
```

### 5.3 核心方案：写 C++ 侧车，协议直接复用现成的 ✅

**这是本方案最省力的一点** —— `core/emt_client.py` 和 `routes/emt.py` 已经是"通用 JSON 行网关客户端"：

```
请求：{"id":"0","cmd":"<cmd>","args":{...}}\n
成功：{"id":"0","ok":true,"data":{...}}\n
失败：{"id":"0","ok":false,"error":"..."}\n
```

**所以东财 C++ 侧车只要实现这 6 个 cmd + 1 个事件队列，Python 侧一行都不用改。**

**需要实现的 cmd（对齐 `scripts/emt_gateway.py:130-308` 的现有实现）**

| cmd | args | 返回 data | EMT 原生实现 |
|---|---|---|---|
| `ping` | — | `{pong, ts}` | 无需 SDK |
| `status` | — | `{connected, account_id, error, session_id}` | `OnConnected` 标志位 + `GetApiLastError()` |
| `account` | — | `{balance, available, frozen, ...}` | `QueryAsset(session_id, req_id)` → `OnQueryAsset` |
| `positions` | — | `[{ticker, market, total_qty, sellable_qty, avg_price}]` | `QueryPositionByPage` → `OnQueryPositionByPage` |
| `orders` | — | `[{order_emt_id, ticker, price, quantity, qty_traded, qty_left, order_status}]` | `QueryOrdersByPage` → `OnQueryOrderByPage` |
| `place_order` | `{symbol, side, price, quantity, order_type}` | `{emt_id, order_client_id}` | `InsertOrder` |
| `cancel_order` | `{order_id}` | `{cancelled:true}` | `CancelOrder` |
| （新增）`events` | — | `[{type:"order"/"trade", ...}]` | SPI 回调入队 |

**代码映射（finacal 6 位代码 → EMT ticker + market）**

`scripts/emt_gateway.py:102-115` 已有 finacal → gm 的映射规则，EMT 侧同理：

```python
# finacal 6 位代码 → (ticker, market)
# 60/68/11/50/51/52/56/58 开头 → SH，EMT_MKT_SH_A
# 其余 A 股            → SZ，EMT_MKT_SZ_A
# 8/4 开头              → BJ，EMT_MKT_BJ_A
```

### 5.4 C++ 侧车骨架

> 目录建议：`system/finacal/backend/gateway_emt_cpp/`
> 依赖：`nlohmann/json.hpp`（单头文件，放 `third_party/`，避免引入构建系统）

```cpp
// emt_gateway.cpp —— 东财 EMT C++ SDK → TCP JSON 行协议 侧车
// 编译（MSVC x64）：
//   cl /EHsc /std:c++17 /O2 emt_gateway.cpp /I..\..\..\..\D:\files\量化\emt_api\include /link libemt_api.lib
// 或直接用 CMakeLists（SDK demo/CMakeLists.txt 可作模板）
#include "emt_trader_api.h"
#include "emt_api_data_type.h"
#include "json.hpp"          // nlohmann/json 单头文件

#include <winsock2.h>
#include <ws2tcpip.h>
#include <atomic>
#include <deque>
#include <mutex>
#include <string>
#include <thread>
#include <vector>

using json = nlohmann::json;

#pragma comment(lib, "ws2_32.lib")

static const char*  kHost       = "127.0.0.1";
static const int    kPort       = 57801;
static const char*  kEmtHost    = "61.152.230.41";   // ← 改成你的东财柜台地址
static const int    kEmtPort    = 19088;            // ← 改成你的东财柜台端口
static const char*  kFundAcc    = "your_fund_account";

static std::atomic<uint64_t> g_session_id{0};
static std::atomic<bool>      g_connected{false};
static std::atomic<uint64_t>  g_client_order_id{1};
static std::mutex             g_queue_mtx;
static std::deque<json>       g_events;              // SPI 回调事件队列

// ───────────────────────── 事件入队 ─────────────────────────
static void push_event(const std::string& type, json payload) {
    std::lock_guard<std::mutex> lk(g_queue_mtx);
    if (g_events.size() > 2000) g_events.pop_front();
    payload["type"] = type;
    g_events.push_back(payload);
}

// ───────────────────────── SPI 回报回调 ─────────────────────────
class MySpi : public EMT::API::TraderSpi {
public:
    void OnConnected() override {
        g_connected = true;
        push_event("connected", {{"session_id", g_session_id.load()}});
    }
    void OnDisconnected(int reason) override {
        g_connected = false;
        push_event("disconnected", {{"reason", reason}});
    }
    void OnError(EMTRI* err) override {
        if (!err) return;
        push_event("error", {{"error_id", err->error_id}, {"error_msg", err->error_msg}});
    }
    void OnOrderEvent(EMTOrderInfo* o, EMTRI* err, uint64_t sid) override {
        json j = {{"session_id", sid}};
        if (o) {
            j["order_emt_id"]   = o->order_emt_id;
            j["order_client_id"] = o->order_client_id;
            j["ticker"]         = o->ticker;
            j["price"]          = o->price;
            j["quantity"]       = o->quantity;
            j["qty_traded"]     = o->qty_traded;
            j["qty_left"]       = o->qty_left;
            j["order_status"]   = (int)o->order_status;
        }
        if (err && err->error_id) {
            j["error_id"]  = err->error_id;
            j["error_msg"] = err->error_msg;
        }
        push_event("order", j);
    }
    void OnTradeEvent(EMTTradeReport* t, uint64_t sid) override {
        if (!t) return;
        push_event("trade", {
            {"session_id", sid},
            {"order_emt_id", t->order_emt_id},
            {"ticker", t->ticker},
            {"price", t->price},
            {"quantity", t->quantity},
            {"trade_amount", t->trade_amount},
            {"trade_time", t->trade_time}
        });
    }
    void OnCancelOrderError(EMTOrderCancelInfo* c, EMTRI* err, uint64_t sid) override {
        if (!c) return;
        push_event("cancel_error", {
            {"session_id", sid},
            {"order_emt_id", c->order_emt_id},
            {"error_id", err ? err->error_id : 0},
            {"error_msg", err ? err->error_msg : ""}
        });
    }
    // 资产/持仓/委托查询回报：把数据丢进队列，由查询线程在下次 events 拉取时取走
    void OnQueryAsset(EMTQueryAssetRsp* a, EMTRI*, int, bool, uint64_t) override {
        if (!a) return;
        push_event("asset", {
            {"balance", a->balance}, {"available", a->available},
            {"frozen", a->frozen}, {"market_value", a->market_value}
        });
    }
    void OnQueryPositionByPage(EMTQueryStkPositionRsp* p, int64_t req_count, int64_t seq,
                               int64_t reference, int, bool is_last, uint64_t) override {
        if (!p) return;
        push_event("position", {
            {"ticker", p->ticker}, {"ticker_name", p->ticker_name},
            {"market", (int)p->market}, {"total_qty", p->total_qty},
            {"sellable_qty", p->sellable_qty}, {"avg_price", p->avg_price},
            {"is_last", is_last}, {"query_reference", reference}
        });
    }
    void OnQueryOrderByPage(EMTQueryOrderRsp* o, int64_t req_count, int64_t seq,
                            int64_t reference, int, bool is_last, uint64_t) override {
        if (!o) return;
        push_event("order_row", {
            {"order_emt_id", o->order_emt_id}, {"ticker", o->ticker},
            {"price", o->price}, {"quantity", o->quantity},
            {"qty_traded", o->qty_traded}, {"qty_left", o->qty_left},
            {"insert_time", o->insert_time},
            {"is_last", is_last}, {"query_reference", reference}
        });
    }
};

static EMT::API::TraderApi* g_api = nullptr;
static MySpi g_spi;

// ───────────────────────── 工具 ─────────────────────────
static std::string read_line(SOCKET s) {
    std::string buf; char c;
    while (recv(s, &c, 1, 0) == 1) {
        if (c == '\n') break;
        buf.push_back(c);
    }
    return buf;
}
static bool send_line(SOCKET s, const json& j) {
    std::string line = j.dump() + "\n";
    return send(s, line.c_str(), (int)line.size(), 0) == (int)line.size();
}

// finacal 6 位代码 → (ticker, market)
static EMT_MARKET_TYPE to_market(const std::string& code) {
    if (code.rfind("60", 0) == 0 || code.rfind("68", 0) == 0 ||
        code.rfind("11", 0) == 0 || code.rfind("50", 0) == 0) return EMT_MKT_SH_A;
    if (code.rfind("8", 0) == 0 || code.rfind("4", 0) == 0)   return EMT_MKT_BJ_A;
    return EMT_MKT_SZ_A;
}

// ───────────────────────── 命令分发 ─────────────────────────
static json handle(const json& req) {
    std::string cmd  = req.value("cmd", "");
    json       args = req.contains("args") ? req["args"] : json::object();
    uint64_t   sid   = g_session_id.load();

    if (cmd == "ping")  return {{"pong", true}};
    if (cmd == "status") return {{"connected", g_connected.load()},
                                {"session_id", sid},
                                {"account_id", kFundAcc},
                                {"error", g_api ? g_api->GetApiLastError()->error_msg : "api not ready"}};

    if (cmd == "events") {
        std::lock_guard<std::mutex> lk(g_queue_mtx);
        json arr = json::array();
        while (!g_events.empty() && arr.size() < 500) { arr.push_back(g_events.front()); g_events.pop_front(); }
        return arr;
    }

    if (cmd == "place_order") {
        std::string code   = args.value("symbol", "");
        std::string side   = args.value("side", "buy");
        double      price  = args.value("price", 0.0);
        int         qty    = args.value("quantity", 0);
        std::string otype  = args.value("order_type", "limit");

        EMTOrderInsertInfo oi{0};
        oi.order_client_id = g_client_order_id++;
        memset(oi.ticker, 0, sizeof(oi.ticker));
        strncpy(oi.ticker, code.c_str(), sizeof(oi.ticker) - 1);
        oi.market      = to_market(code);
        oi.price       = price;
        oi.price_type  = (otype == "market") ? EMT_PRICE_FORWARD_BEST : EMT_PRICE_LIMIT;
        oi.side        = (side == "sell") ? EMT_SIDE_SELL : EMT_SIDE_BUY;
        oi.business_type = EMT_BUSINESS_TYPE_CASH;
        oi.quantity    = qty;

        uint64_t emt_id = g_api->InsertOrder(&oi, sid);
        if (emt_id == 0) {
            auto e = g_api->GetApiLastError();
            return {{"ok", false}, {"error", std::string("InsertOrder failed: ") + e->error_msg}};
        }
        return {{"emt_id", emt_id}, {"order_client_id", oi.order_client_id}};
    }

    if (cmd == "cancel_order") {
        uint64_t emt_id = args.value("order_id", 0);
        g_api->CancelOrder(emt_id, sid);
        return {{"cancelled", true}, {"order_emt_id", emt_id}};
    }

    if (cmd == "account")    { g_api->QueryAsset(sid, 1);          return {{"accepted", true}}; }
    if (cmd == "positions")  { EMTQueryPositionByPageReq q{100, 0}; g_api->QueryPositionByPage(&q, sid, 2); return {{"accepted", true}}; }
    if (cmd == "orders")     { EMTQueryOrderByPageReq     q{100, 0}; g_api->QueryOrdersByPage(&q, sid, 3);     return {{"accepted", true}}; }

    return {{"error", "unknown cmd: " + cmd}};
}

static void client_thread(SOCKET s) {
    while (true) {
        std::string line = read_line(s);
        if (line.empty()) break;
        json req, resp;
        try {
            req = json::parse(line);
            json data = handle(req);
            resp = {{"id", req.value("id", "0")}, {"ok", true}, {"data", data}};
        } catch (const std::exception& e) {
            resp = {{"id", "0"}, {"ok", false}, {"error", e.what()}};
        }
        if (!send_line(s, resp)) break;
    }
    closesocket(s);
}

int main() {
    WSADATA wsa; WSAStartup(MAKEWORD(2, 2), &wsa);

    // 1) 创建交易 API（client_id 1-127，同资金账号多端不得重复）
    g_api = EMT::API::TraderApi::CreateTraderApi(27, "./emt_api_log/emt.log", EMT_LOG_LEVEL_DEBUG);
    if (!g_api) { fprintf(stderr, "CreateTraderApi failed\n"); return 1; }
    g_api->RegisterSpi(&g_spi);
    g_api->SubscribePublicTopic(EMT_TERT_QUICK);

    // 2) 登录（柜台按客户机 IP 白名单鉴权；EMT_API 当前不校验密码）
    uint64_t sid = g_api->Login(kEmtHost, kEmtPort, kFundAcc, "", EMT_PROTOCOL_TCP);
    if (sid == 0) {
        auto e = g_api->GetApiLastError();
        fprintf(stderr, "Login failed: %d %s\n", e->error_id, e->error_msg);
        return 2;
    }
    g_session_id = sid;

    // 3) 起 TCP 服务
    SOCKET ls = socket(AF_INET, SOCK_STREAM, 0);
    BOOL so = TRUE; setsockopt(ls, SOL_SOCKET, SO_REUSEADDR, (LPSTR)&so, sizeof(so));
    sockaddr_in addr{}; addr.sin_family = AF_INET; addr.sin_port = htons(kPort);
    inet_pton(AF_INET, kHost, &addr.sin_addr);
    if (bind(ls, (sockaddr*)&addr, sizeof(addr)) != 0) { perror("bind"); return 3; }
    listen(ls, 16);
    fprintf(stderr, "[emt-cpp-gw] listening %s:%d, session=%llu\n", kHost, kPort, (unsigned long long)sid);

    while (true) {
        SOCKET cs = accept(ls, nullptr, nullptr);
        if (cs == INVALID_SOCKET) continue;
        std::thread(client_thread, cs).detach();
    }
}
```

**建议加的两个实用能力**
- **分页续查**：EMT 的分页查询回报是异步回调，`OnQueryOrderByPage` 的 `is_last=false` 时要带着 `query_reference` 再查一页（见 `demo/trade_demo.cpp:173-188`）。上面骨架只做了单页，**实战必须补全分页循环**
- **流控**：分页查询之间 **≥5ms** 间隔，否则触发流控（`demo/trade_demo.cpp:188` 明确注释"避免查询过于频繁超过流控限制"）

### 5.5 Python 侧改动清单（比想象中小）

| 文件 | 改动 | 量级 |
|---|---|---|
| `core/emt_client.py` | **零改动**（协议一致）—— 只需把端口从 57801 保持不变 | 0 |
| `routes/emt.py` | **零改动** | 0 |
| `core/qmt_terminal.py` | 增一条 `emt_cpp` 启动器（编译产物 exe 路径） | 10 行 |
| `data/terminal_launchers.json` | 增 `"emt_cpp": "<REPO>/system/finacal/backend/gateway_emt_cpp/emt_gateway.exe"` | 1 行 |
| `scripts/start_gw.py` | 增东财 C++ 侧车的拉起分支（同样要 CIM 启动，脱离 sandbox） | 20 行 |
| 新增 `core/emt_cpp_events.py` | 事件轮询：`emt.place_order` 后轮询 `events` 拿 `order`/`trade` 回报，回写 `trade_log` | 100 行 |
| `core/risk_guard.py` | 无需改（下单前统一入口已在 `check_strategy_allowed()`） | 0 |

> ⚠️ **顺序很重要**：`routes/emt.py` 已经把 `place_order` 暴露给前端了。在东财侧车没起来之前，前端点"下单"会走到**掘金 gm 网关**（如果它还活着）或直接报"网关连接失败"。**改造期间务必先停用掘金网关**（`EMT_GATEWAY_PORT` 指向新端口或直接关 57801），避免误下单到错误通道。

### 5.6 行情侧（Lv2 / 北交所）

EMT 行情是**独立的一套 API**（`emt_quote_api.h` / `quote_api_lv2.h` / `quote_api_bse.h`），与交易 API 不同进程、不同 DLL：

| 能力 | 头文件 | DLL | 备注 |
|---|---|---|---|
| 基础行情 | `quote_api.h` | `emt_quote_api.dll` | 快照/分笔 |
| Lv2 逐笔委托 | `quote_api_lv2.h` | 同上 | 需单独登录（见 `demo/quote_login_demo_lv2.cpp`） |
| 北交所 | `quote_api_bse.h` | `libemt_quote_api_bse.so`（Linux 有，**Windows 缺**） | Windows 侧需确认 |
| 交易所定义 | `quote_sse_define.h` / `quote_sze_define.h` | — | 沪/深逐笔结构 |

**接入建议**：行情走**独立侧车**（端口如 57804），或者**先不接** —— 现有 `core/data_service.py` 的新浪/腾讯/zzshare 链路对看板足够。等 Lv2 有实际需求（比如打板监控、盘口异动）再接，那时它对 `system/tsp` 的异动监控价值最大。

### 5.7 EMT 接入的坑

1. **IP 白名单**：柜台按**客户机 IP** 做鉴权。换机器/换网络（宽带↔热点）要重新报备
2. **EMT_API 当前不校验密码**（`demo/trade_demo.cpp:23` 注释），但**不能依赖这个** —— 后续版本可能启用
3. **client_id 冲突**：1-127，同资金账号多端登录必须唯一（`demo/trade_demo.cpp:36`）
4. **分页查询 5ms 流控**：查委托/持仓翻页太快会被限
5. **T+1 + 100 股整手 + 涨跌停**：东财柜台会拒单，`order_status` 会是 `REJECTED(6)`，务必在 `OnOrderEvent` 里落日志 + 飞书告警，别静默吞掉
6. **日志目录**：`CreateTraderApi` 的第二个参数是日志路径，目录不存在会创建失败 → 先建 `emt_api_log/`
7. **仿真 vs 实盘**：东财柜台地址不同（`61.152.230.41:19088` 是 demo 里的示例值），**务必先接仿真柜台**验证全链路

---

## 六、落地路线图

```
阶段 0（第 1 周）地基 —— 不碰实盘
  ├─ 修 source_registry：接入 AKShare / TuShare 研究层数据源
  ├─ 建 quantstats 绩效报告（替换/补充停更的 pyfolio）
  └─ 补 QMT 网关 watchdog + 交易时段自检 + 飞书告警（当日去重）

阶段 1（第 2-3 周）研究层
  ├─ Qlib 作为独立子应用（路径 C）注册进 apps.json，:3019
  ├─ 或 TSP 内扩展（backtest/factor.py 已有 51KB 基础）
  ├─ RQAlpha 事件回测接入，与现有 routes/backtest.py 并列
  └─ alphalens 因子诊断接 routes/portfolio.py

阶段 2（第 3-4 周）执行层
  ├─ 东财 EMT C++ 侧车开发 + 编译 + 仿真柜台联调
  ├─ 侧车协议对齐（ping/status/account/positions/orders/place_order/cancel_order + events）
  ├─ core/emt_cpp_events.py 事件回写 trade_log
  └─ ★ 仿真盘全链路跑通（A股规则回测 → 信号 → EMT 仿真下单 → 回报回写）

阶段 3（第 5-8 周）闭环
  ├─ 反思→优化：策略权重按近 20 日命中率动态加权（softmax 归一）
  ├─ 失败归因自动化 + 飞书周报（板块集中度/连板高度/市值分位/市场环境）
  ├─ walk-forward 月度重优化（人工确认后生效，防过拟合自动上线）
  └─ 实盘 vs 回测偏差监控（滑点偏差 > 2% 告警）
```

**验收口径**

| 阶段 | 验收标准 |
|---|---|
| 0 | QMT/EMT 通道在交易时段可用率 ≥ 95%，连续 5 交易日无人工干预 |
| 1 | 因子研究能在看板内出 IC / 分层收益，且能一键回测 |
| 2 | 仿真盘连续 2 周全自动交易，每日有归因周报，零错单 |
| 3 | 反思数据能自动反馈回策略权重；实盘偏差可量化对照 |

---

## 七、风险与合规

**技术风险**

| # | 风险 | 缓解 |
|---|---|---|
| 1 | 登录态不可控（QMT 客户端需人工登录） | watchdog 只能自动重启+告警；调研命令行自动登录；每日开盘前飞书提醒 |
| 2 | 改网关时误下单到旧通道 | 改造期先停旧网关（换端口/关服务），`place_order` 前加通道白名单校验 |
| 3 | 数据源限速（zzshare ~0.4 只/秒，全市场 3-4 小时） | 高频走新浪/腾讯，东财只做独有数据，统一限流 |
| 4 | 依赖污染（Qlib/torch 塞进 finacal venv） | 重依赖一律走路径 C 独立子应用；finacal venv 改动前先 `pip freeze` 存档 |
| 5 | 回测虚高（漏 T+1/涨跌停/印花税/滑点/未来函数） | RQAlpha 内置 A 股规则；自研回测必须逐条对齐；缺交易成本建模的结论一律不进实盘 |
| 6 | 过拟合（自动调参自动上线） | walk-forward 强制样本外 + 人工确认关卡 |
| 7 | SQLite 单写者冲突 | 新增定时任务必须走 `task_registry` 统一调度链，禁止并发写 |

**合规**

- 程序化交易需符合券商与监管要求；`easytrader` 这类客户端自动化方式尤其要确认券商是否允许
- 商用前逐个核对第 2.4 节的许可证清单
- EMT 账号、柜台地址、资金账号属敏感信息，**不要进 git**（`terminal_launchers.json` 里只有 exe 路径是对的；柜台地址、账号放 `.env` 或本地配置）
- 本文档所有内容为技术方案，不构成投资建议

---

## 附录 A：文件索引

**工作台 / 金融看板**
```
app/apps.json                                        子应用注册表（19 条）
app/finacal/index.html                                金融看板前端壳
app/finacal/static/modules/api.js                     前端 API 约定 {code,msg,data}
app/finacal/static/modules/tsp.js                     iframe 内嵌范式（3 个坑已踩）
app/finacal/static/modules/nav.js                     视图切换 + 动态 import
app/finacal/static/modules/qmt.js / emt.js            QMT / EMT 前端模块
system/finacal/backend/app.py                         蓝图注册（:28-52 导入, :460-624 注册）
system/finacal/backend/core/qmt_client.py             QMT socket 客户端
system/finacal/backend/core/emt_client.py             EMT socket 客户端（协议同构）
system/finacal/backend/core/qmt_strategy.py           策略层（48KB）
system/finacal/backend/core/qmt_terminal.py           终端启动器
system/finacal/backend/core/risk_guard.py             R1/R2/R3 风控
system/finacal/backend/core/source_registry.py        9 个数据源目录
system/finacal/backend/core/market_context.py         Market Light / 决策信号
system/finacal/backend/routes/qmt.py / emt.py          QMT 27 端点 / EMT 8 端点
system/finacal/backend/scripts/qmt_gateway.py         QMT 网关（33KB）
system/finacal/backend/scripts/emt_gateway.py         掘金 gm 网关（15.6KB）
system/finacal/backend/scripts/start_gw.py             网关启动器（脱离 sandbox）
system/finacal/backend/emtlivetest.py                 掘金 gm 实盘仿真测试
system/finacal/backend/data/terminal_launchers.json   6 个终端路径
system/finacal/backend/files/数据源迁移.md              数据源分层与迁移记录
system/tsp/WORKBENCH_INTEGRATION.md                  子应用内嵌完整方案
system/tsp/backend/app/backtest/                      engine/factor/mining/matrix
```

**EMT C++ SDK**
```
D:\files\量化\emt_api\include\emt_trader_api.h       交易 API（:742 Login / :760 InsertOrder / :767 CancelOrder / :796/:837 分页查询 / :843 QueryAsset）
D:\files\量化\emt_api\include\emt_api_data_type.h     枚举（:95-101 市场 / :109-115 价格 / :138-140 方向 / :231-241 报单状态 / :300 业务类型）
D:\files\量化\emt_api\include\emt_quote_api.h         行情 API
D:\files\量化\emt_api\include\quote_api_lv2.h        Lv2 行情
D:\files\量化\emt_api\include\quote_api_bse.h        北交所行情
D:\files\量化\emt_api\lib\windows\x64\               emt_api.dll / emt_quote_api.dll / emt_trader_api_c.dll
D:\files\量化\emt_api\demo\trade_demo.cpp             交易完整流程范本（:58-68 报单 / :173-188 分页 / :188 流控）
D:\files\量化\emt_api\demo\quote_demo*.cpp            行情范本
D:\files\量化\emt_api\doc\东方财富证券极速交易系统交易API开发手册.md   (411KB)
D:\files\量化\emt_api\doc\EMTAPI常见问题.md           (14KB)
```

**其他**
```
D:\files\量化\gjzqqmt / gjzqqmt_ceshi                国金 QMT 安装包
<REPO>\research\github-quant-repos.html   44 个仓库交互式清单
<REPO>\docs\finacal自动化闭环升级方案.md    既有闭环方案（缺口1/2/3）
```

---

*本文档所有路径、接口、枚举、行号均经实际文件核验（2026-10-22）。开源项目数据来自 GitHub REST API 实时查询，采集后星标会持续变动，请以仓库页面为准。*
