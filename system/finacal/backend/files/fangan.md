# 个人股票收支看板 – 详细技术方案

| 版本 | 日期       | 说明           |
| ---- | ---------- | -------------- |
| V1.0 | 2026-05-29 | 细化技术方案稿 |

---
cd /home/users/lincunyuan/personal/finacal && python -m http.server 8081
## 一、项目目录结构

```
finacal/
├── app.py                  # Flask 主程序入口
├── config.py               # 配置常量（可被 .env 覆盖）
├── requirements.txt
├── README.md
├── stock_wealth.db         # SQLite 数据库（首次运行自动创建）
├── db/
│   ├── __init__.py
│   ├── init_db.py          # 建表 + 预置数据（知识库词条、默认自选）
│   └── models.py           # 数据库 CRUD 封装（纯 sqlite3，不引入 ORM）
├── services/
│   ├── __init__.py
│   ├── quote_service.py    # 行情拉取（akshare 封装，带 fallback）
│   ├── kline_service.py    # K线数据拉取与缓存
│   ├── signal_service.py   # RSI 计算与信号生成
│   ├── alert_service.py    # 波动检测 + 邮件告警
│   ├── trade_service.py    # 持仓计算（FIFO + 加权平均）
│   └── knowledge_service.py# 知识库搜索 + 夏普比率计算
├── scheduler.py            # APScheduler 定时任务注册
├── api/
│   ├── __init__.py
│   ├── quotes.py           # /api/quotes, /api/kline, /api/signals
│   ├── trade.py            # /api/trade, /api/positions, /api/transactions
│   ├── knowledge.py        # /api/knowledge, /api/sharpe
│   └── admin.py            # /admin/config, /admin/alerts, /admin/refresh
├── templates/
│   └── index.html          # 单页应用（含所有页签）
└── static/
    ├── echarts.min.js      # ECharts 本地副本（离线可用）
    ├── style.css
    └── app.js              # 前端主逻辑
```

---

## 二、数据库设计（细化版）

### 2.1 完整建表 SQL

```sql
PRAGMA journal_mode=WAL;  -- 允许读写并发，避免锁冲突

-- 用户配置（单行，id 恒为 1）
CREATE TABLE IF NOT EXISTS user_config (
    id                INTEGER PRIMARY KEY CHECK(id = 1),
    email             TEXT    NOT NULL DEFAULT '',
    smtp_host         TEXT    NOT NULL DEFAULT 'smtp.qq.com',
    smtp_port         INTEGER NOT NULL DEFAULT 465,
    smtp_user         TEXT    NOT NULL DEFAULT '',
    smtp_pass         TEXT    NOT NULL DEFAULT '',  -- QQ 授权码
    alert_up_pct      REAL    NOT NULL DEFAULT 5.0,
    alert_down_pct    REAL    NOT NULL DEFAULT 3.0,
    alert_cooldown_min INTEGER NOT NULL DEFAULT 30,
    virtual_cash      REAL    NOT NULL DEFAULT 1000000.0,
    updated_at        TIMESTAMP DEFAULT CURRENT_TIMESTAMP
);

-- 自选品种
CREATE TABLE IF NOT EXISTS watchlist (
    symbol   TEXT PRIMARY KEY,
    market   TEXT NOT NULL,  -- 'A股' | '港股' | '期货' | '现货'
    name     TEXT NOT NULL,
    enabled  INTEGER NOT NULL DEFAULT 1
);

-- 实时行情快照
CREATE TABLE IF NOT EXISTS quotes (
    symbol      TEXT PRIMARY KEY,
    price       REAL,
    change_pct  REAL,
    volume      REAL,
    open_price  REAL,
    high_price  REAL,
    low_price   REAL,
    prev_close  REAL,
    updated_at  TIMESTAMP
);

-- K线数据（日线）
CREATE TABLE IF NOT EXISTS kline (
    symbol  TEXT,
    date    TEXT,
    open    REAL,
    high    REAL,
    low     REAL,
    close   REAL,
    volume  REAL,
    PRIMARY KEY (symbol, date)
);

-- RSI 信号（每日收盘后更新）
CREATE TABLE IF NOT EXISTS signals (
    symbol     TEXT PRIMARY KEY,
    rsi14      REAL,
    signal     TEXT,  -- 'buy' | 'sell' | 'hold'
    calc_date  TEXT
);

-- 模拟交易记录
CREATE TABLE IF NOT EXISTS transactions (
    id        INTEGER PRIMARY KEY AUTOINCREMENT,
    symbol    TEXT    NOT NULL,
    name      TEXT    NOT NULL DEFAULT '',
    side      TEXT    NOT NULL CHECK(side IN ('buy','sell')),
    price     REAL    NOT NULL,
    quantity  REAL    NOT NULL,
    date      TEXT    NOT NULL,
    fee       REAL    NOT NULL DEFAULT 0.0,  -- 手续费（模拟印花税0.1%+佣金0.03%）
    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
);

-- 知识库
CREATE TABLE IF NOT EXISTS knowledge (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    term       TEXT UNIQUE NOT NULL,
    definition TEXT NOT NULL,
    formula    TEXT,
    usage      TEXT,
    category   TEXT  -- '收益指标' | '风险指标' | '技术指标' | '基本面'
);

-- 告警日志
CREATE TABLE IF NOT EXISTS alert_log (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    symbol     TEXT    NOT NULL,
    name       TEXT    NOT NULL DEFAULT '',
    alert_type TEXT    NOT NULL,  -- 'up' | 'down'
    price      REAL,
    change_pct REAL,
    message    TEXT,
    sent       INTEGER NOT NULL DEFAULT 0,  -- 0=失败 1=成功
    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
);

-- 每日备份记录（仅元数据）
CREATE TABLE IF NOT EXISTS backup_log (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    filepath   TEXT,
    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
);
```

### 2.2 预置默认数据

```sql
-- 默认自选
INSERT OR IGNORE INTO watchlist VALUES
  ('000001','A股','上证指数',1),
  ('000300','A股','沪深300',1),
  ('600519','A股','贵州茅台',1),
  ('00700','港股','腾讯控股',1),
  ('HG0','期货','沪金主力',1),
  ('AU9999','现货','黄金现货',1);

-- 默认配置行
INSERT OR IGNORE INTO user_config(id) VALUES(1);
```

---

## 三、后端服务细化

### 3.1 行情服务（quote_service.py）

**数据源优先级（带 fallback）**：

```
akshare（主） → baostock（备用A股） → 返回旧快照数据 + 标记 stale=True
```

**A股行情拉取**（akshare）：
```python
import akshare as ak

def fetch_a_stock(symbol: str) -> dict:
    """symbol: 6位代码，如 '600519'"""
    df = ak.stock_zh_a_spot_em()
    row = df[df['代码'] == symbol].iloc[0]
    return {
        'symbol': symbol,
        'price': float(row['最新价']),
        'change_pct': float(row['涨跌幅']),
        'volume': float(row['成交量']),
        'open_price': float(row['今开']),
        'high_price': float(row['最高']),
        'low_price': float(row['最低']),
        'prev_close': float(row['昨收']),
    }
```

**港股**：`ak.stock_hk_spot_em()`  
**期货**：`ak.futures_zh_spot(symbol, market='CF')` 或 `ak.futures_main_sina()`  
**现货（黄金）**：`ak.spot_hist_sge(symbol='Au9999')` 取最新行

**并发拉取**（减少延迟）：
```python
from concurrent.futures import ThreadPoolExecutor

def refresh_all_quotes(symbols: list[dict]):
    with ThreadPoolExecutor(max_workers=4) as pool:
        futures = {pool.submit(fetch_one, s): s for s in symbols}
        # 逐一 save to DB
```

**异常处理**：
- 单个品种拉取失败 → 记录日志，保留旧快照，`updated_at` 不更新
- akshare 整体失败 → 尝试 baostock；若都失败 → API 返回 `stale: true` 字段提示前端

---

### 3.2 K线服务（kline_service.py）

- 日线数据：每日 17:00 定时全量拉取最近 **60 个交易日**（前端只展示30，但多缓存以备均线计算）
- 接口调用：`ak.stock_zh_a_hist(symbol, period="daily", start_date, end_date, adjust="qfq")`（前复权）
- 缓存策略：先查 SQLite，若已有今日收盘数据则直接返回，否则拉取更新

---

### 3.3 RSI 信号服务（signal_service.py）

**RSI14 计算**（用 pandas，无需 ta-lib）：

```python
import pandas as pd

def calc_rsi(closes: list[float], period: int = 14) -> float:
    s = pd.Series(closes)
    delta = s.diff()
    gain = delta.clip(lower=0).rolling(period).mean()
    loss = (-delta.clip(upper=0)).rolling(period).mean()
    rs = gain / loss
    rsi = 100 - (100 / (1 + rs))
    return float(rsi.iloc[-1])

def get_signal(rsi: float) -> str:
    if rsi < 30:
        return 'buy'
    elif rsi > 70:
        return 'sell'
    return 'hold'
```

- 定时任务：每日 **16:30**（A股收盘后）触发，批量计算所有自选品种 RSI
- 结果写入 `signals` 表，前端读取 `/api/signals`

---

### 3.4 告警服务（alert_service.py）

**波动率计算逻辑**：
```
change_pct = (当前价 - 5分钟前快照价) / 5分钟前快照价 × 100
```

**告警去重（冷却期）**：
```python
def is_in_cooldown(symbol: str, cooldown_min: int) -> bool:
    last = db.query_one(
        "SELECT created_at FROM alert_log WHERE symbol=? ORDER BY id DESC LIMIT 1",
        (symbol,)
    )
    if not last:
        return False
    elapsed = (datetime.now() - last['created_at']).seconds / 60
    return elapsed < cooldown_min
```

**邮件发送（smtplib + SSL）**：
```python
import smtplib
from email.mime.text import MIMEText

def send_alert_email(cfg: dict, subject: str, body: str):
    msg = MIMEText(body, 'html', 'utf-8')
    msg['Subject'] = subject
    msg['From'] = cfg['smtp_user']
    msg['To'] = cfg['email']
    with smtplib.SMTP_SSL(cfg['smtp_host'], cfg['smtp_port']) as s:
        s.login(cfg['smtp_user'], cfg['smtp_pass'])
        s.sendmail(cfg['smtp_user'], cfg['email'], msg.as_string())
```

邮件正文模板（HTML）：
```html
<h3>⚠️ 股票波动告警</h3>
<p><b>{name}（{symbol}）</b> 5分钟内{direction}幅度达 <b>{change_pct:.2f}%</b></p>
<p>当前价：{price}，触发时间：{time}</p>
<hr><small>本告警由个人看板系统自动发送</small>
```

---

### 3.5 持仓服务（trade_service.py）

**持仓计算（加权平均成本法）**：

```python
def calc_positions(symbol: str, current_price: float) -> dict:
    txns = db.query_all(
        "SELECT side, price, quantity, fee FROM transactions WHERE symbol=? ORDER BY date",
        (symbol,)
    )
    total_qty = 0.0
    total_cost = 0.0
    for t in txns:
        if t['side'] == 'buy':
            total_cost += t['price'] * t['quantity'] + t['fee']
            total_qty += t['quantity']
        else:  # sell
            # 按加权平均成本扣减
            avg = total_cost / total_qty if total_qty else 0
            total_cost -= avg * t['quantity']
            total_qty -= t['quantity']
    if total_qty <= 0:
        return None  # 已清仓
    avg_cost = total_cost / total_qty
    market_value = current_price * total_qty
    profit = market_value - total_cost
    profit_pct = profit / total_cost * 100
    return {
        'symbol': symbol, 'quantity': total_qty,
        'avg_cost': avg_cost, 'current_price': current_price,
        'market_value': market_value,
        'profit': profit, 'profit_pct': profit_pct
    }
```

**手续费模拟**：
- 买入：成交额 × 0.03%（佣金）
- 卖出：成交额 × 0.03%（佣金）+ 成交额 × 0.1%（印花税）

---

### 3.6 知识库服务（knowledge_service.py）

**夏普比率计算**：
```python
def calc_sharpe(symbol: str, risk_free_rate: float = 0.02) -> dict:
    """基于过去一年日收盘价计算年化夏普比率"""
    rows = db.query_all(
        "SELECT close FROM kline WHERE symbol=? ORDER BY date DESC LIMIT 252",
        (symbol,)
    )
    closes = [r['close'] for r in reversed(rows)]
    if len(closes) < 30:
        return {'error': '数据不足'}
    s = pd.Series(closes)
    daily_returns = s.pct_change().dropna()
    daily_rf = risk_free_rate / 252
    excess = daily_returns - daily_rf
    sharpe = (excess.mean() / excess.std()) * (252 ** 0.5)
    return {
        'symbol': symbol,
        'sharpe': round(sharpe, 4),
        'annual_return': round(daily_returns.mean() * 252 * 100, 2),
        'annual_volatility': round(daily_returns.std() * (252 ** 0.5) * 100, 2),
        'period_days': len(closes)
    }
```

**预置知识词条**（10条）：

| term | category |
|------|----------|
| 夏普比率 | 风险指标 |
| 最大回撤 | 风险指标 |
| 贝塔系数 | 风险指标 |
| 阿尔法 | 收益指标 |
| RSI相对强弱指数 | 技术指标 |
| MACD | 技术指标 |
| 市盈率PE | 基本面 |
| 市净率PB | 基本面 |
| 换手率 | 技术指标 |
| 波动率 | 风险指标 |

---

## 四、定时任务设计（scheduler.py）

```python
from apscheduler.schedulers.background import BackgroundScheduler

scheduler = BackgroundScheduler(timezone='Asia/Shanghai')

# 行情刷新：交易日 09:30-15:00，每5秒；其他时间暂停
scheduler.add_job(refresh_quotes, 'interval', seconds=5, id='quote_refresh')

# K线更新：每日 17:00
scheduler.add_job(refresh_klines, 'cron', hour=17, minute=0, id='kline_update')

# RSI 信号：每日 16:30
scheduler.add_job(calc_all_signals, 'cron', hour=16, minute=30, id='signal_calc')

# 每日备份：每日 02:00
scheduler.add_job(backup_db, 'cron', hour=2, minute=0, id='db_backup')
```

**交易时段判断**（避免非交易时段频繁拉取）：
```python
from datetime import datetime

def is_trading_time() -> bool:
    now = datetime.now()
    if now.weekday() >= 5:  # 周末
        return False
    t = now.hour * 100 + now.minute
    return 930 <= t <= 1130 or 1300 <= t <= 1500
```

---

## 五、REST API 细化

### 5.1 接口响应格式统一

```json
{
  "code": 0,         // 0=成功, 非0=失败
  "msg": "ok",
  "data": { ... },
  "ts": 1748476800  // 服务器时间戳
}
```

### 5.2 接口清单（含请求/响应示例）

**GET /api/quotes**
```json
{
  "data": [
    {
      "symbol": "600519", "name": "贵州茅台", "market": "A股",
      "price": 1680.5, "change_pct": 1.23,
      "volume": 12345678, "open": 1660.0, "high": 1695.0, "low": 1655.0,
      "signal": "hold", "rsi14": 52.3,
      "stale": false, "updated_at": "2026-05-29 14:30:00"
    }
  ]
}
```

**GET /api/kline?symbol=600519&days=30**
```json
{
  "data": [
    {"date":"2026-04-01","open":1600,"high":1650,"low":1590,"close":1640,"volume":9876543}
  ]
}
```

**POST /api/trade**
```json
// 请求体
{"symbol":"600519","side":"buy","price":1680.5,"quantity":100,"date":"2026-05-29"}
// 响应
{"code":0,"msg":"ok","data":{"id":1,"fee":5.04,"cash_after":831994.96}}
```

**GET /api/positions**
```json
{
  "data": {
    "positions": [
      {"symbol":"600519","name":"贵州茅台","quantity":100,
       "avg_cost":1680.5,"current_price":1690.0,
       "market_value":169000,"profit":950,"profit_pct":0.565}
    ],
    "total_market_value": 169000,
    "cash": 831994.96,
    "total_assets": 1000994.96,
    "total_profit": 994.96,
    "total_profit_pct": 0.0995
  }
}
```

**POST /admin/config**
```json
// 请求体（所有字段可选，仅传需修改的）
{"email":"<EMAIL>","alert_up_pct":5.0,"alert_down_pct":3.0,"smtp_pass":"xxxxxx"}
```

---

## 六、前端设计细化

### 6.1 页面结构（单 HTML，Tab 切换）

```
顶部 NavBar: [A股] [港股] [期货] [现货] [持仓] [知识库] [Admin]
─────────────────────────────────────────────────────────
行情表格区（上半部分）
  列：代码 | 名称 | 最新价 | 涨跌幅(红绿色) | 成交量 | RSI | 信号 | 更新时间
  行点击高亮 → 触发下方 K 线图刷新
─────────────────────────────────────────────────────────
K线图区（下半部分，ECharts candlestick）
  标题：{名称} 日线K线图（最近30日）
  支持鼠标滚轮缩放、十字光标提示
─────────────────────────────────────────────────────────
页脚：版本号 v1.0（点击进入 Admin）| "模拟信号仅供参考，不构成投资建议"
```

### 6.2 行情轮询逻辑（app.js）

```javascript
// 轮询控制（交易时段5秒，非交易时段30秒）
function getPollingInterval() {
    const h = new Date().getHours(), m = new Date().getMinutes();
    const t = h * 100 + m;
    const isWeekday = new Date().getDay() > 0 && new Date().getDay() < 6;
    if (isWeekday && ((t >= 930 && t <= 1130) || (t >= 1300 && t <= 1500))) return 5000;
    return 30000;
}

let pollTimer;
function startPolling() {
    clearTimeout(pollTimer);
    fetchQuotes().then(() => {
        pollTimer = setTimeout(startPolling, getPollingInterval());
    });
}
```

### 6.3 K线图（ECharts）

```javascript
function renderKline(data) {
    const chart = echarts.init(document.getElementById('kline-chart'));
    chart.setOption({
        tooltip: { trigger: 'axis', axisPointer: { type: 'cross' } },
        xAxis: { data: data.map(d => d.date) },
        yAxis: { scale: true },
        dataZoom: [{ type: 'inside' }, { type: 'slider' }],
        series: [{
            type: 'candlestick',
            data: data.map(d => [d.open, d.close, d.low, d.high]),
            itemStyle: {
                color: '#ef5350',      // 阳线（涨）
                color0: '#26a69a',     // 阴线（跌）
                borderColor: '#ef5350',
                borderColor0: '#26a69a'
            }
        }]
    });
}
```

### 6.4 涨跌颜色规则
- 涨跌幅 > 0 → 红色 `#ef5350`
- 涨跌幅 < 0 → 绿色 `#26a69a`
- 涨跌幅 = 0 → 灰色

---

## 七、配置管理（config.py）

```python
import os

class Config:
    DB_PATH     = os.getenv('DB_PATH',  'stock_wealth.db')
    HOST        = os.getenv('HOST',     '0.0.0.0')
    PORT        = int(os.getenv('PORT', 5000))
    DEBUG       = os.getenv('DEBUG',    'false').lower() == 'true'
    # 备份目录
    BACKUP_DIR  = os.getenv('BACKUP_DIR', './backups')
    # 每日备份保留天数
    BACKUP_KEEP_DAYS = int(os.getenv('BACKUP_KEEP_DAYS', 7))
```

敏感信息（smtp 密码等）存储在 SQLite `user_config` 表，通过 Admin 页面配置，不写入代码或文件。

---

## 八、部署说明

### 8.1 安装依赖

```bash
pip install flask akshare apscheduler pandas baostock requests
```

**requirements.txt**：
```
flask>=3.0
akshare>=1.14
apscheduler>=3.10
pandas>=2.0
baostock>=0.8
requests>=2.31
```

### 8.2 首次启动

```bash
cd finacal/
python app.py
# 访问 http://localhost:5000
# 点击页脚版本号进入 Admin，配置邮箱和 SMTP 密码
```

### 8.3 服务器后台运行

```bash
nohup python app.py > app.log 2>&1 &
```

---

## 九、实现顺序（开发路径）

| 阶段 | 任务 | 预期完成标准 |
|------|------|------------|
| 1 | `db/init_db.py` 建表 + 预置数据 | `python db/init_db.py` 无报错，DB 文件生成 |
| 2 | `services/quote_service.py` + 定时任务 | `/api/quotes` 返回真实行情数据 |
| 3 | 前端行情表格（index.html + app.js） | 页面展示行情，5秒自动刷新 |
| 4 | `services/kline_service.py` + K线图 | 点击品种显示 ECharts K线图 |
| 5 | `services/trade_service.py` + 持仓页签 | 可录入交易，显示持仓盈亏 |
| 6 | `services/alert_service.py` + 邮件 | 手动触发告警，收到邮件 |
| 7 | `services/signal_service.py` + 信号列 | 表格显示 RSI 信号 |
| 8 | `services/knowledge_service.py` + 知识库页签 | 搜索词条、查看夏普比率 |
| 9 | Admin 页面 | 可修改告警阈值、邮箱 |

---

## 十、已知问题与规避措施

| 问题 | 规避方案 |
|------|----------|
| akshare 港股/期货 接口不稳定 | 独立 try/except，单品种失败不影响全局刷新 |
| akshare `stock_zh_a_spot_em` 全量拉取较慢（~2s） | 只拉一次全量，按 symbol 过滤，而不是逐个品种请求 |
| SQLite 写锁竞争（定时任务写 + API 读） | `PRAGMA journal_mode=WAL` + `connect(timeout=10)` |
| 非交易时段频繁拉取无数据 | 前端自适应轮询间隔；后端判断交易时段，非交易时段返回缓存 |
| 历史 K 线数据量大（60日×N品种） | 每次只拉增量（从最新已存日期起），首次全量拉取 |
| 邮件 SMTP 授权码明文 | 存 SQLite（本地文件），不提交代码；生产可改用环境变量 |

---

*本方案基于 V0.1 需求文档细化，优先保证 MVP 可运行，后续可按需迭代。*

参考：https://www.cnblogs.com/xingnie/p/16099214.html