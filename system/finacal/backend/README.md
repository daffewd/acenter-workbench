接口 (zzshare)	无token	有token
daily()
历史日线行情	100 次/分	600 次/分
rt_k()
实时行情日线快照	10 次/分	20 次/分
stk_mins()
分钟数据(实时+历史)	60 次/分	120 次/分
plates_rank()
获取全市场（题材/概念/行业）的热度排名	20 次/分	60 次/分
market_plate_stocks()
板块成分股人气排行	20 次/分	60 次/分
plates_rank_days()
板块top(区间排名)	10 次/分	30 次/分
plates_rank_days_new()
板块top(区间排名+新进标记)	10 次/分	30 次/分
market_plate_popular_reason()
板块爆发催化剂分析	20 次/分	60 次/分
market_sentiment_kline()
市场情绪日K	10 次/分	60 次/分
sentiment_timing()
情绪小周期择时(需权限)	60 次/分	180 次/分
sentiment_trend()
市场情绪分时	30 次/分	120 次/分
review_uplimit_reason()
每日涨停原因	30 次/分	120 次/分




# 个人股票看板 (Stock Dashboard)

/home/users/lincunyuan/Python-3.6.5/bin/python3 
/home/users/lincunyuan/Python-3.9/bin/python3.9

个人用股票/期货/现货行情看板，支持模拟持仓、买卖信号、金融知识库，基于 Flask + SQLite + ECharts 构建。

## 技术栈

- **后端**：Python 3.6+ / Flask
- **数据库**：SQLite（WAL 模式）
- **行情源**：zzshare / 新浪 / 腾讯财经 / 东方财富 / TuShare（按能力分层与降级）
- **前端**：原生 HTML/CSS/JavaScript + ECharts

## 目录结构

```
finacal/
├── app.py            # Flask 主程序入口（应用初始化 + 旧业务函数）
├── routes/           # Blueprint 路由模块
│   ├── market.py     # 首页、行情、K 线、股票列表接口
│   ├── admin.py      # 管理配置、告警日志、运行统计接口
│   ├── reference.py  # 交易日、知识库、夏普比率查询接口
│   ├── watchlist.py  # 自选股增删查接口
│   ├── market_intel.py # 大盘指数、信号、涨停板、热门板块
│   └── portfolio.py  # 持仓、资金、交易流水、模拟买卖
├── init_db.py        # 数据库初始化脚本
├── data_fetcher.py   # 行情数据获取工具
├── requirements.txt  # 依赖
├── stock_wealth.db   # SQLite 数据库
├── index.html        # 前端主页面
└── static/
    ├── app.js        # 前端逻辑
    └── style.css     # 样式
```

## 快速启动

> Flask 单进程同时托管 REST API 与前端静态文件（`index.html` + `static/`），无独立前端进程。

### 1. 安装依赖

```bash
cd <项目根目录>          # Linux: /home/users/lincunyuan/personal/finacal
                        # macOS: /Users/lincunyuan/code/personal/finacal
pip3 install -r requirements.txt
```

> Linux 历史环境用的是自编译 Python 3.6.5：`/home/users/lincunyuan/Python-3.6.5/bin/pip3`。
> macOS 当前用 CommandLineTools 自带 Python 3.9（`/usr/bin/python3` 或 `/Library/Developer/CommandLineTools/.../Python`）。

### 2. 启动后端（同时托管前端）

```bash
# Linux 历史环境
PYTHONIOENCODING=utf-8 /home/users/lincunyuan/Python-3.6.5/bin/python3 app.py

# macOS / 通用
PYTHONIOENCODING=utf-8 python3 app.py
```

启动参数见 `app.py:2943`（默认端口 57777，可用 `PORT` 环境变量覆盖）：
```python
app.run(host='127.0.0.1', port=57777, debug=False, use_reloader=False)
```

### 3. 访问

| 地址 | 说明 |
|---|---|
| http://localhost:57777 | 前端页面（Flask 静态托管 `index.html`） |
| http://localhost:57777/api/... | REST API（详见下方 API 列表） |

> 端口默认 **57777**（避开 Comate IDE 占用的 9000/9001/8080/8090 等开发端口）。可通过环境变量 `PORT=xxxx python3 app.py` 自定义。

### 4. 数据库

- 首次启动若 `stock_wealth.db` 不存在，会自动 `init_db()` 建表 + 灌入默认自选/知识库。
- 行情快照表 `daily_snapshot` 由「管理后台 → 🔄 手动刷新行情」或 `data_fetcher.py` 写入，**不会**自动生成。
- 想用历史回测功能，需先保证 `daily_snapshot` 里有基准日及之后 N 个交易日的数据。

### 5. 常用运维

```bash
# 健康检查
curl -s -o /dev/null -w "HTTP %{http_code}\n" http://localhost:57777/
```

## 已实现功能

### 行情看板
- 首页市场页签：A股 / 美股 / 黄金 / 石油 / 期货 / ETF
- A 股默认优先加载自选股，避免首页启动时全量刷新
- A 股分为「自选股 / 全量」子页签，点击「全量」后才加载全市场股票
- A 股全量列表支持分页展示，同时保留全市场股票总量
- 自选列表展示：代码、名称、最新价、涨跌幅、成交量
- 前端轮询 `/api/quotes` 时会尊重当前市场、A 股 scope 和页码
- 指数行情展示（上证、深证、创业板）

### K 线图
- 点击自选品种，展示最近 30 日 K 线
- ECharts 渲染，支持缩放
- 接口：`GET /api/kline?symbol=xxx`

### 买卖信号
- 基于 14 日 RSI 计算：RSI < 30 显示买入信号，RSI > 70 显示卖出信号
- 接口：`GET /api/signals`

### 模拟持仓
- 虚拟资金账户（初始 100 万）
- 模拟买入 / 卖出记录，FIFO 计算持仓成本
- 持仓表格展示：持仓量、成本价、现价、浮动盈亏、盈亏比例
- 接口：`GET /api/positions`、`POST /api/trade`

### 历史交易记录
- 查看全部模拟交易流水
- 接口：`GET /api/transactions`

### 金融知识库
- 预置 10 个常用指标：夏普比率、最大回撤、Beta、Alpha、RSI、MACD、PE、PB、换手率、波动率
- 关键词搜索（支持模糊匹配）
- 接口：`GET /api/knowledge?q=keyword`

### 夏普比率计算
- 输入股票代码，计算近一年夏普比率
- 接口：`GET /api/sharpe?symbol=xxx`

### 管理后台
- 告警阈值配置（涨跌幅 %、冷却时间）
- 邮箱 / SMTP 配置
- 查看最近 50 条告警日志
- 运行状态统计：外部 API 调用次数、失败次数、缓存年龄
- 接口：`GET/POST /api/admin/config`、`GET /api/admin/alert_log`、`GET /api/stats`

### 工程重构
- 后端开始从单体 `app.py` 拆分为 Flask Blueprint
- `routes/market.py` 承载首页、行情、K 线、股票列表等市场相关路由
- `routes/admin.py` 承载管理配置、告警日志、运行统计等后台路由
- `routes/reference.py` 承载交易日、知识库、夏普比率等查询型路由
- `routes/watchlist.py` 承载自选股的增删查接口
- `routes/market_intel.py` 承载大盘指数、复合信号、标准化决策信号、市场温度、涨停板、热门板块接口
- `routes/portfolio.py` 承载持仓管理、可用资金、交易流水、模拟买卖接口
- `routes/recommendations.py` 承载推荐引擎、策略管理、模拟账户接口
- `routes/agbank.py` 承载农业银行近5年历史行情接口（东方财富 + TuShare 双源）
- `routes/qfq.py` 承载前复权日线数据刷新与每日自动快照调度接口
- 当前重构保持接口 URL、请求参数和响应结构不变，便于逐步迁移

## REST API 列表

| 端点 | 方法 | 说明 |
|------|------|------|
| `/api/indices` | GET | 大盘指数行情 |
| `/api/quotes` | GET | 市场行情；A 股支持 `scope=watchlist/all&page=1&page_size=100` |
| `/api/kline?symbol=xxx` | GET | 日线 K 线数据 |
| `/api/signals` | GET | RSI 买卖信号 |
| `/api/decision_signal?symbol=xxx` | GET | 标准化决策信号（action / confidence / 仓位提示） |
| `/api/market_light` | GET | A 股市场温度（指数 + 行业宽度 + 涨停热度） |
| `/api/data_sources` | GET | 数据源目录与迁移状态 |
| `/api/migration_ideas` | GET | 从 `others` 项目迁移/待迁移的设计思路 |
| `/api/positions` | GET | 当前持仓与虚拟资产 |
| `/api/transactions` | GET | 历史交易记录 |
| `/api/trade` | POST | 模拟买入/卖出 |
| `/api/knowledge?q=xxx` | GET | 知识库搜索 |
| `/api/sharpe?symbol=xxx` | GET | 夏普比率计算 |
| `/api/watchlist` | GET | 自选列表 |
| `/api/admin/config` | GET/POST | 管理配置 |
| `/api/admin/alert_log` | GET | 告警日志 |
| `/api/stats` | GET | 外部 API 调用统计与缓存状态 |

## 数据库表

| 表名 | 说明 |
|------|------|
| `user_config` | 用户配置（告警阈值、邮箱、虚拟资金） |
| `watchlist` | 自选品种列表 |
| `transactions` | 模拟交易记录 |
| `knowledge` | 金融知识库词条 |
| `alert_log` | 波动告警日志 |

## 默认自选列表

| 代码 | 名称 | 市场 |
|------|------|------|
| 000001 | 上证指数 | A股 |
| 000300 | 沪深300 | A股 |
| 600519 | 贵州茅台 | A股 |
| 00700 | 腾讯控股 | 港股 |
| AU0 | 沪金主力 | 期货 |
| Au9999 | 黄金现货 | 现货 |

---

## TODO / 后续优化方向

### 功能完善

- [ ] **前端自选管理**：支持通过 UI 增删改自选品种，目前只能手动修改数据库
- [ ] **波动告警邮件**：告警触发逻辑已有，需配置 SMTP 完成真实邮件发送
- [ ] **定时任务**：引入 APScheduler，后台定时拉取行情并更新数据库快照，当前为前端请求时实时拉取
- [ ] **K 线更多周期**：支持分时图、周线、月线切换（目前仅日线）
- [ ] **更多技术指标**：MACD 金叉死叉、布林带、KDJ 展示

### 行情数据

- [x] **行情源稳定性**：东方财富已进入统一限流入口；高频行情优先使用 zzshare / 新浪 / 腾讯财经
- [ ] **数据源扩展**：按需接入 YFinance / Longbridge / TickFlow，补齐非 A 股行情和大盘统计
- [ ] **港股/期货/现货实时数据**：当前 A 股行情接入较完整，其他市场数据需补充验证
- [ ] **历史 K 线入库**：K 线数据目前实时拉取，可改为定时入库提升响应速度

### 工程优化

- [ ] **WebSocket 推送**：替换当前 5 秒前端轮询，降低服务器压力
- [ ] **短信告警**：对接阿里云短信（当前只预留了邮件）
- [ ] **数据库自动备份**：每日定时复制 `.db` 文件
- [ ] **日志完善**：统一日志格式，输出到文件并支持按天切割
- [ ] **容器化部署**：编写 Dockerfile，方便迁移到其他服务器


我把前一篇文章里提到的工具，对应的官方链接都整理好了。另外，一些API的网站信息也帮你一并核实了：

| 类别 | 数据源 | 官网/网址 | 备注 |
| :--- | :--- | :--- | :--- |
| **A股市场** | **AKShare** | [https://www.akshare.xyz](https://www.akshare.xyz) | 核心网站 |
https://akshare.akfamily.xyz/data/stock/stock.html
| | **TuShare Pro** | [https://tushare.pro](https://tushare.pro) | 核心网站 |
api key:2e10cfa4a54ebd4fa67aa57302a495635ca2920d299f3f05d9b6c69a
example:https://tushare.pro/document/1?doc_id=131
https://tushare.pro/document/1?doc_id=40
| | **Baostock** | [http://www.baostock.com](http://www.baostock.com) | 核心网站 |
| | 新浪财经 API | 无独立官网（数据源来自 finance.sina.com.cn） | 非官方接口，无专用网站 |
| | 腾讯财经 API | 无独立官网（数据源来自 web.ifzq.gtimg.cn 或 qt.gtimg.cn） | 非官方接口，无专用网站 |
| | **stock-api** | [https://stockapi.com.cn](https://stockapi.com.cn) | 商业平台网站 |
| | **zzshare** | **无独立官网**，代码库在 PyPI 上：[https://pypi.org/project/zzshare/](https://pypi.org/project/zzshare/) | 仅PyPI页面，无官网 |
| **美股市场** | **yfinance** | **无独立官网**，GitHub：[https://github.com/ranaroussi/yfinance](https://github.com/ranaroussi/yfinance)<br>文档：[https://ranaroussi.github.io/yfinance](https://ranaroussi.github.io/yfinance) | GitHub开源库 |
| | **Alpha Vantage** | [https://www.alphavantage.co](https://www.alphavantage.co) | 核心网站 |
| | **IEX Cloud** | [https://iexcloud.io](https://iexcloud.io) | 核心网站 |
| | **Tiingo** | [https://www.tiingo.com](https://www.tiingo.com) | 核心网站 |
| | **EOD Historical Data** | [https://eodhd.com](https://eodhd.com) | 核心网站 |
| **跨市场及其他** | **itick.org** | [https://www.itick.org](https://www.itick.org) | 核心网站 |
| | **polygon.io** | [https://polygon.io](https://polygon.io) | 核心网站 |
| | **Finage** | [https://finage.co.uk](https://finage.co.uk) | 核心网站 |

希望这个清单能帮到你。如果想了解其中任何一个API的具体使用方法，随时可以再问我～
使用
https://pypi.org/project/zzshare/作为另一个数据源
api：70318a7162145a325468cda2fe4211ebeb04ed824f5bb68e07841ca66521cb8f
