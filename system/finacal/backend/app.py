#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
个人股票看板 - Flask 后端
提供 REST API + 静态文件服务
"""

import os
import sys
import sqlite3
import threading

from flask import Flask, send_from_directory
import core.data_service as ds

# ── 统一 LLM 客户端（backend/llm_client.py，读工作台 data/setting/llm.json）──────
from llm_client import (
    chat as bai_chat,
    chat_stream as bai_chat_stream,
    test_call as bai_test,
    configure as bai_configure,
    BASE_URL as BAI_API_BASE_URL,
    MODEL as BAI_MODEL_DEFAULT,
)
import core.market_context as market_context
import core.source_registry as source_registry
from core.sector_service import SectorDataService

from routes.admin import create_admin_blueprint
from routes.market import create_market_blueprint
from routes.reference import create_reference_blueprint
from routes.watchlist import create_watchlist_blueprint
from routes.market_intel import create_market_intel_blueprint
from routes.overview import create_overview_blueprint
from routes.portfolio import create_portfolio_blueprint
from routes.recommendations import create_recommendations_blueprint
from routes.agbank import create_agbank_blueprint
from routes.qfq import create_qfq_blueprint
from routes.news import create_news_blueprint
from routes.backtest import create_backtest_blueprint
from routes.qmt import create_qmt_blueprint
from routes.account import create_account_blueprint
from routes.qmt_income import create_qmt_income_blueprint
from routes.emt import create_emt_blueprint
from routes.emtfast import create_emtfast_blueprint
from routes.em import create_em_blueprint
from routes.paper import create_paper_blueprint
from routes.stock_picker import create_picker_blueprint
from routes.limit_up_predictor import create_predictor_blueprint
from routes.strategy_optimizer import create_optimizer_blueprint
from routes.gold import create_gold_blueprint
from routes.card import create_card_blueprint
from routes.xiaoshi import create_xiaoshi_blueprint
from routes.data_center import create_data_center_blueprint
from routes.agent_analysis import create_agent_analysis_blueprint
from routes.tasks import create_tasks_blueprint
from routes.us import create_us_blueprint
import core.recommender as recommender
import core.sim as sim
import core.paper as paper
import core.gold_service as gold_service
import core.trading_utils as trading_utils
import core.us_market as us_market
import core.us_predictor as us_predictor
from core.qmt_client import qmt as qmt_client
from core.emt_client import emt as emt_client

app = Flask(__name__, static_folder='.', static_url_path='')


@app.after_request
def _no_cache(resp):
    # 开发期禁用页面/静态资源缓存，确保前端改动即时生效
    ct = resp.headers.get('Content-Type', '')
    if ct.startswith(('text/html', 'application/javascript', 'text/css')):
        resp.headers['Cache-Control'] = 'no-store, no-cache, must-revalidate, max-age=0'
        resp.headers['Pragma'] = 'no-cache'
        resp.headers['Expires'] = '0'
    return resp

DB_PATH = os.path.join(os.path.dirname(__file__), 'data', 'stock_wealth.db')
us_market.configure(DB_PATH)
sector_service = SectorDataService(
    fetch_eastmoney=ds.fetch_eastmoney,
    fetch_sina_quotes=ds.fetch_sina_quotes,
    cache_get=ds.cache_get,
    cache_set=ds.cache_set,
    db_path=DB_PATH,
)

# ══════════════════════════════════════
# 数据库工具
# ══════════════════════════════════════

def get_db():
    conn = sqlite3.connect(DB_PATH, timeout=10)
    conn.row_factory = sqlite3.Row
    return conn


def init_db():
    """初始化数据库表结构"""
    conn = get_db()
    c = conn.cursor()

    c.execute('''PRAGMA journal_mode=WAL''')

    # 用户配置
    c.execute('''
        CREATE TABLE IF NOT EXISTS user_config (
            id INTEGER PRIMARY KEY CHECK(id = 1),
            email TEXT NOT NULL DEFAULT '',
            smtp_host TEXT NOT NULL DEFAULT 'smtp.qq.com',
            smtp_port INTEGER NOT NULL DEFAULT 465,
            smtp_user TEXT NOT NULL DEFAULT '',
            smtp_pass TEXT NOT NULL DEFAULT '',
            alert_up_pct REAL NOT NULL DEFAULT 5.0,
            alert_down_pct REAL NOT NULL DEFAULT 3.0,
            alert_cooldown_min INTEGER NOT NULL DEFAULT 30,
            virtual_cash REAL NOT NULL DEFAULT 1000000.0,
            updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
        )
    ''')

    # 自选品种
    c.execute('''
        CREATE TABLE IF NOT EXISTS watchlist (
            symbol TEXT PRIMARY KEY,
            market TEXT NOT NULL,
            name TEXT NOT NULL,
            enabled INTEGER NOT NULL DEFAULT 1
        )
    ''')

    # 全量股票代码表（用于搜索，定期从东方财富更新）
    c.execute('''
        CREATE TABLE IF NOT EXISTS stock_names (
            symbol TEXT PRIMARY KEY,
            market TEXT NOT NULL DEFAULT 'A股',
            name TEXT NOT NULL,
            updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
        )
    ''')

    # 模拟交易记录
    c.execute('''
        CREATE TABLE IF NOT EXISTS transactions (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            symbol TEXT NOT NULL,
            name TEXT NOT NULL DEFAULT '',
            side TEXT NOT NULL CHECK(side IN ('buy','sell')),
            price REAL NOT NULL,
            quantity REAL NOT NULL,
            date TEXT NOT NULL,
            fee REAL NOT NULL DEFAULT 0.0,
            created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
        )
    ''')

    # 手工录入的持仓（模拟实盘）
    c.execute('''
        CREATE TABLE IF NOT EXISTS holdings (
            symbol TEXT PRIMARY KEY,
            name TEXT NOT NULL DEFAULT '',
            quantity REAL NOT NULL DEFAULT 0,
            avg_cost REAL NOT NULL DEFAULT 0,
            updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
        )
    ''')

    # 知识库
    c.execute('''
        CREATE TABLE IF NOT EXISTS knowledge (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            term TEXT UNIQUE NOT NULL,
            definition TEXT NOT NULL,
            formula TEXT,
            usage TEXT,
            category TEXT
        )
    ''')

    # 告警日志
    c.execute('''
        CREATE TABLE IF NOT EXISTS alert_log (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            symbol TEXT NOT NULL,
            name TEXT NOT NULL DEFAULT '',
            alert_type TEXT NOT NULL,
            price REAL,
            change_pct REAL,
            message TEXT,
            sent INTEGER NOT NULL DEFAULT 0,
            created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
        )
    ''')

    # 插入默认配置
    c.execute("INSERT OR IGNORE INTO user_config(id) VALUES(1)")

    # 插入默认自选
    default_watchlist = [
        ('000001', 'A股', '上证指数', 1),
        ('000300', 'A股', '沪深300', 1),
        ('600519', 'A股', '贵州茅台', 1),
        ('601288', 'A股', '农业银行', 1),
        ('00700', '港股', '腾讯控股', 1),
        ('AU0', '期货', '沪金主力', 1),
        ('Au9999', '现货', '黄金现货', 1),
    ]
    c.executemany(
        "INSERT OR IGNORE INTO watchlist(symbol, market, name, enabled) VALUES(?,?,?,?)",
        default_watchlist
    )

    # 插入知识库
    knowledge_data = [
        ('夏普比率', '衡量投资组合在承担单位风险的前提下所能获得的超额收益。数值越高，说明在同等风险下获得的回报越多。', 'Sharpe = (Rp - Rf) / op', '夏普比率 > 2 优秀，1~2 良好，< 0 表示还不如持有无风险资产。常用于横向比较不同基金/策略的风险调整收益。', '风险指标'),
        ('最大回撤 (MDD)', '在考察期间内，投资组合从最高净值到最低净值的跌幅，衡量可能遭受的最大损失。', 'MDD = (峰值 - 谷值) / 峰值 x 100%', '最大回撤是衡量策略风险的核心指标，与收益结合使用。通常要求 MDD < 20%，对稳健型策略要求 < 10%。', '风险指标'),
        ('贝塔系数 (B)', '衡量个股或投资组合相对于市场整体的波动敏感度。B = 1 与市场同步；B > 1 波动放大；0 < B < 1 波动缩小；B < 0 与市场反向。', 'B = Cov(Ri, Rm) / Var(Rm)', '进攻型策略选高 B 股票，防御型策略选低 B 股票。计算 CAPM 预期收益时必须先确定 Beta。', '风险指标'),
        ('阿尔法 (a)', '剔除市场波动影响后，投资组合的超额收益。正 a 说明基金经理或策略本身产生了额外价值，负 a 说明跑输市场基准。', 'a = Rp - [Rf + B x (Rm - Rf)]', '主动管理型基金的核心评价指标。a > 0 说明创造了超额收益，是选股/择时能力的体现。', '收益指标'),
        ('RSI 相对强弱指数', '衡量价格涨跌幅度与速度的动量振荡器，取值 0~100，用于判断超买超卖状态。由 Welles Wilder 于 1978 年提出。', 'RSI = 100 - 100 / (1 + RS)，RS = N日平均涨幅 / N日平均跌幅', 'RSI < 30：超卖区域，关注潜在买入机会；RSI > 70：超买区域，关注潜在卖出风险。默认周期 14 日。', '技术指标'),
        ('MACD', '移动平均线聚合离散指标，由快线 DIF、慢线 DEA（信号线）和柱状图（MACD 柱）组成，判断趋势方向和强度。', 'DIF = EMA(12) - EMA(26)；DEA = EMA9(DIF)；MACD柱 = 2x(DIF - DEA)', 'DIF 上穿 DEA 为金叉（买入信号），下穿为死叉（卖出信号）。背离现象（价格新高但 MACD 不新高）是重要反转信号。', '技术指标'),
        ('市盈率 (PE)', '股票价格与每股收益的比率，反映投资者为每单位盈利愿意支付的倍数。分为静态 PE、动态 PE 和 TTM PE。', 'PE = 股价 / 每股收益 (EPS)', 'PE 越低通常越便宜，但需结合行业横向比较。A 股历史平均 PE 约 15~20 倍，成长型科技公司 PE 通常更高（30~60 倍）。', '基本面'),
        ('市净率 (PB)', '股票价格与每股净资产的比率，衡量市场对公司账面价值的溢价程度。', 'PB = 股价 / 每股净资产 (BPS)', 'PB < 1 理论上存在破净，具有安全边际。常用于银行、保险、地产等资产密集型行业估值。成长股 PB 可达 5~10 倍。', '基本面'),
        ('换手率', '在一定时期内，市场中股票转手买卖的频率，反映流通性和市场活跃程度。', '换手率 = 当日成交量 / 流通股本 x 100%', '换手率 > 10% 可能表明短期投机过热；正常 1%~5%；主力建仓时换手率会异常放大并伴随价格滞涨。', '技术指标'),
        ('波动率 (Volatility)', '衡量资产价格波动程度，通常用日收益率的标准差表示。分为历史波动率和隐含波动率（IV）。', 'o_年化 = std(日收益率) x sqrt(252)', '波动率越高，风险越大，期权价格也越高。A 股年化波动率通常 20%~40%。VIX > 30 表示市场处于恐慌状态。', '风险指标'),
    ]
    for term, definition, formula, usage, category in knowledge_data:
        c.execute(
            "INSERT OR IGNORE INTO knowledge(term, definition, formula, usage, category) VALUES(?,?,?,?,?)",
            (term, definition, formula, usage, category)
        )

    # 推荐引擎相关表
    recommender.ensure_tables(conn)
    recommender.init_default_strategies(conn)
    sim.ensure_tables(conn)
    paper.ensure_tables(conn)
    # 美股行情管线表（名册 / 日K / 同步状态）+ 动量预测表
    us_market.ensure_tables(conn)
    us_predictor.ensure_tables(conn)
    # 策略对比持久化表
    try:
        import core.paper_strategy as paper_strategy
        paper_strategy.ensure_runs_table(conn)
    except Exception as _e:
        print(f"[WARN] paper_strategy_runs 建表失败: {_e}")
    # 回测结果持久化表
    c.execute('''
        CREATE TABLE IF NOT EXISTS backtest_runs (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            strategy_id INTEGER,
            run_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
            start_date TEXT,
            end_date TEXT,
            hold_mode TEXT,
            hold_days INTEGER,
            init_cash REAL,
            final_value REAL,
            return_pct REAL,
            max_drawdown REAL,
            sharpe REAL,
            win_rate REAL,
            n_trades INTEGER,
            equity_json TEXT,
            trades_json TEXT
        )
    ''')

    # QMT 相关字段：单笔下单金额上限（增量添加，老库兼容）
    try:
        c.execute("ALTER TABLE user_config ADD COLUMN qmt_max_order_amount REAL NOT NULL DEFAULT 500000.0")
    except sqlite3.OperationalError:
        pass  # 字段已存在
    # QMT 交易日志表
    c.execute('''
        CREATE TABLE IF NOT EXISTS qmt_trade_log (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            order_id TEXT,
            symbol TEXT NOT NULL,
            side TEXT NOT NULL,
            price REAL NOT NULL,
            quantity REAL NOT NULL,
            amount REAL NOT NULL,
            status TEXT NOT NULL,
            message TEXT,
            created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
        )
    ''')

    # QMT 策略持仓表（按策略隔离，关联涨停预测）
    c.execute('''
        CREATE TABLE IF NOT EXISTS qmt_positions (
            strategy TEXT NOT NULL,
            symbol TEXT NOT NULL,
            name TEXT,
            qty INTEGER NOT NULL,
            buy_price REAL NOT NULL,
            buy_date TEXT NOT NULL,
            buy_order_id TEXT,
            predict_date TEXT,
            PRIMARY KEY (strategy, symbol)
        )
    ''')

    # QMT 结构化成交表（含成交回执+盈亏配对，替代 qmt_trade_log 的字符串解析）
    c.execute('''
        CREATE TABLE IF NOT EXISTS qmt_trades (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            strategy TEXT,
            trade_date TEXT NOT NULL,
            action TEXT NOT NULL,
            symbol TEXT NOT NULL,
            name TEXT,
            price REAL,
            qty INTEGER,
            amount REAL,
            order_id TEXT,
            status TEXT,
            traded_qty INTEGER,
            pnl REAL,
            pnl_pct REAL,
            cash_after REAL,
            note TEXT,
            created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
        )
    ''')

    # QMT 权益曲线表（仿 sim_equity，按策略+日期快照）
    c.execute('''
        CREATE TABLE IF NOT EXISTS qmt_equity (
            strategy TEXT NOT NULL,
            date TEXT NOT NULL,
            cash REAL,
            position_value REAL,
            total_value REAL,
            return_pct REAL,
            n_positions INTEGER,
            PRIMARY KEY (strategy, date)
        )
    ''')

    conn.commit()
    conn.close()

    # 交易日判断预热
    trading_utils.set_db_path(DB_PATH)
    trading_utils.warmup()

    print("[OK] 数据库初始化完成")


# ══════════════════════════════════════
# A股全量行情快照（需要 app_ref 触发 stocklist 刷新）
# ══════════════════════════════════════

def fetch_a_share_universe():
    """拉取沪深 A 股全量行情快照（Sina hq.sinajs.cn 批量接口，~30 次请求 / ~3 秒）。

    Sina 字段有限（无 PE / 流通市值 / 换手率 / 量比），相关因子在 calc_factors
    里以中性分处理。涨跌幅、振幅、成交额可直接计算。
    """
    if ds.requests is None:
        return []
    db = get_db()
    c = db.cursor()
    c.execute("SELECT symbol FROM stock_names WHERE market='A股' ORDER BY symbol")
    symbols = [r["symbol"] for r in c.fetchall()]
    db.close()
    if not symbols:
        try:
            with app.test_request_context('/api/stocklist?market=A股'):
                app.view_functions['market.api_stocklist']()
        except Exception as e:
            print(f"[universe] stocklist refresh failed: {e}")
        db = get_db()
        c = db.cursor()
        c.execute("SELECT symbol FROM stock_names WHERE market='A股' ORDER BY symbol")
        symbols = [r["symbol"] for r in c.fetchall()]
        db.close()
    if not symbols:
        return []
    quote_map = ds.fetch_sina_quotes(symbols)
    if not quote_map:
        return []
    # 补 PE/PB/市值/换手率/量比。优先腾讯财经（低风控且字段完整），
    # 回退新浪 vip 时把市值从"亿元"统一换算为"元"，匹配推荐引擎约定。
    basic_map = ds.fetch_tencent_a_share_basic(symbols)
    if not basic_map:
        sina_basic = ds.fetch_a_share_basic()
        basic_map = {}
        for sym, row in sina_basic.items():
            converted = dict(row)
            if converted.get("mkt_cap") is not None:
                converted["mkt_cap"] = converted["mkt_cap"] * 100000000
            if converted.get("circ_mc") is not None:
                converted["circ_mc"] = converted["circ_mc"] * 100000000
            basic_map[sym] = converted
    rows = []
    # 行业映射：东财 datacenter 的 stock_industries 表（scripts/build_stock_industries.py 构建）
    # 2026-07-15 起 sector 一直写空串，导致预测页板块显示"未知"、板块效应特征失效。
    # 注意上面查询 symbols 的连接已 close，这里重新取。
    industry_map = {}
    try:
        _db2 = get_db()
        _c2 = _db2.cursor()
        _c2.execute("SELECT symbol, industry FROM stock_industries")
        industry_map = {r["symbol"]: r["industry"] for r in _c2.fetchall() if r["industry"]}
        _db2.close()
    except Exception as e:
        print(f"[universe] stock_industries read failed: {e}")
    for sym, q in quote_map.items():
        price = q.get("price") or 0
        prev = q.get("prev_close") or 0
        high = q.get("high") or 0
        low = q.get("low") or 0
        if price <= 0 or prev <= 0:
            continue
        amplitude = (high - low) / prev * 100 if prev > 0 else 0
        turnover = (q.get("volume") or 0) * price
        b = basic_map.get(sym, {}) if basic_map else {}
        rows.append({
            "symbol": sym,
            "name": q.get("name") or "",
            "price": price,
            "prev_close": prev,
            "high": high,
            "low": low,
            "open": q.get("open"),
            "volume": q.get("volume") or 0,
            "turnover": turnover,
            "pct_chg": q.get("change_pct") or 0,
            "amplitude": round(amplitude, 3),
            "turnover_rate": b.get("turnover_rate"),
            "vol_ratio": b.get("vol_ratio"),
            "pe": b.get("pe"),
            "pb": b.get("pb"),
            "mkt_cap": b.get("mkt_cap"),
            "circ_mc": b.get("circ_mc"),
            "sector": industry_map.get(sym, ""),
        })
    # 行数护栏：全市场约 5500 只。取到 <500 行说明行情源批量失败/返回垃圾
    # （2026-09-16 事故：盘前启动补数拿到 24 行坏行情写进快照，换手率全 0，
    # 还把 15:35 的正式全市场快照挡掉了一整天）。
    if len(rows) < 500:
        print(f"[universe] 只取到 {len(rows)} 行（应 ~5500），判定行情源异常，放弃写入")
        return []
    return rows


# ══════════════════════════════════════
# 静态文件
# ══════════════════════════════════════

@app.route('/static/<path:path>')
def send_static(path):
    return send_from_directory('static', path)


# ══════════════════════════════════════
# Blueprint 注册
# ══════════════════════════════════════

_ov_session_tl = threading.local()


def _overview_session():
    """概览页访问腾讯/新浪/东财数据中心用的 Session（带浏览器 UA）。

    按线程复用：概览页一次要打十几个外部请求（港股红绿就翻 47 页），
    每次新建 Session 都要重做 TLS 握手，实测 6.6s → 3.3s 的差别就在这。
    Referer 由调用方逐请求传入，不改 session.headers，避免串味。
    """
    if ds.requests is None:
        return None
    s = getattr(_ov_session_tl, 's', None)
    if s is None:
        s = ds.requests.Session()
        s.headers.update({
            'User-Agent': ('Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 '
                           '(KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36'),
            'Referer': 'https://data.eastmoney.com/',
        })
        _ov_session_tl.s = s
    return s

app.register_blueprint(create_market_blueprint({
    'get_stock_quotes': lambda *a, **kw: ds.get_stock_quotes(get_db, *a, **kw),
    'get_kline': ds.get_kline,
    'get_db': get_db,
    'fetch_zzshare_a_stocks': ds.fetch_zzshare_a_stocks,
    'fetch_eastmoney': ds.fetch_eastmoney,
    'fetch_sina_quotes': ds.fetch_sina_quotes,
    'cache_get': ds.cache_get,
    'cache_set': ds.cache_set,
}))

app.register_blueprint(create_admin_blueprint({
    'get_db': get_db,
    'api_stats': ds._api_stats,
    'cache': ds._cache,
    'stats_lock': ds._api_stats_lock,
}))

app.register_blueprint(create_reference_blueprint({
    'get_db': get_db,
    'get_kline': ds.get_kline,
    'recommender': recommender,
    'get_source_catalog': source_registry.get_source_catalog,
    'get_migration_ideas': source_registry.get_migration_ideas,
}))

app.register_blueprint(create_watchlist_blueprint({
    'get_db': get_db,
}))

app.register_blueprint(create_market_intel_blueprint({
    'get_db': get_db,
    'get_kline': ds.get_kline,
    'get_indices': ds.get_indices,
    'fetch_sina_moneyflow': ds.fetch_sina_moneyflow,
    'fetch_eastmoney': ds.fetch_eastmoney,
    'fetch_eastmoney_industry_rank': ds.fetch_eastmoney_industry_rank,
    'build_market_light_snapshot': market_context.build_market_light_snapshot,
    'build_decision_signal': market_context.build_decision_signal,
    'calc_composite_signal': ds.calc_composite_signal,
    'cache_get': ds.cache_get,
    'cache_set': ds.cache_set,
    'record_api_call': ds.record_api_call,
    'requests_session': ds.requests,
    'sector_service': sector_service,
}))

app.register_blueprint(create_overview_blueprint({
    'fetch_eastmoney': ds.fetch_eastmoney,
    'cache_get': ds.cache_get,
    'cache_set': ds.cache_set,
    'session_factory': _overview_session,
}))

app.register_blueprint(create_portfolio_blueprint({
    'get_db': get_db,
    'fetch_sina_quotes': ds.fetch_sina_quotes,
    'db_path': DB_PATH,
    'trading_utils': trading_utils,
}))

app.register_blueprint(create_recommendations_blueprint({
    'get_db': get_db,
    'fetch_a_share_universe': fetch_a_share_universe,
    'fetch_sina_quotes': ds.fetch_sina_quotes,
    'recommender': recommender,
    'sim': sim,
    'next_trading_day': trading_utils._next_trading_day,
    'cache_get': ds.cache_get,
    'app_ref': app,
}))

app.register_blueprint(create_agbank_blueprint({
    'fetch_eastmoney': ds.fetch_eastmoney,
}))

# 共享任务注册表：qfq 定时任务状态 <-> 定时任务 tab 聚合层
task_registry = {}

app.register_blueprint(create_qfq_blueprint({
    'get_db': get_db,
    'db_path': DB_PATH,
    'fetch_zzshare_a_stocks': ds.fetch_zzshare_a_stocks,
    'fetch_a_share_universe': fetch_a_share_universe,
    'recommender': recommender,
    'task_registry': task_registry,
}))

app.register_blueprint(create_tasks_blueprint({
    'get_db': get_db,
    'task_registry': task_registry,
}))

# 美股行情管线（快照同步/日K回填/榜单/自选），定时任务挂 qfq 的调度器
app.register_blueprint(create_us_blueprint({
    'get_db': get_db,
    'us_market': us_market,
    'task_registry': task_registry,
}))

app.register_blueprint(create_news_blueprint({
    'requests_session': ds.requests,
    'cache_get': ds.cache_get,
    'cache_peek': ds.cache_peek,
    'cache_set': ds.cache_set,
}))

app.register_blueprint(create_backtest_blueprint({
    'get_db': get_db,
    'get_kline': ds.get_kline,
}))

app.register_blueprint(create_qmt_blueprint({
    'qmt_client': qmt_client,
    'get_db': get_db,
}))

# 账号页实盘收益聚合（QMT 账户+持仓浮盈 / 东财收益分析缓存）
app.register_blueprint(create_account_blueprint({
    'qmt_client': qmt_client,
}))

# QMT 实盘收益的每日本地快照（core/qmt_store）—— 趋势 / 月度年度 / 出入金登记
app.register_blueprint(create_qmt_income_blueprint())

app.register_blueprint(create_emt_blueprint({
    'emt_client': emt_client,
    'get_db': get_db,
}))

# 东财 EMT 极速柜台（C API / ctypes 网关 57802）—— 与上面掘金 emt 是两套东西
app.register_blueprint(create_emtfast_blueprint())

# 东财客户端本地数据（自选股等），无外部依赖
app.register_blueprint(create_em_blueprint())

app.register_blueprint(create_paper_blueprint({
    'get_db': get_db,
    'qmt_client': qmt_client,
}))

app.register_blueprint(create_picker_blueprint({
    'get_db': get_db,
    'task_registry': task_registry,
}))

app.register_blueprint(create_predictor_blueprint({
    'get_db': get_db,
    'qmt_client': qmt_client,
    'task_registry': task_registry,
}))

# ── LLM 路由（依赖 backend/llm_client.py）─────────────────────────────────────
from routes.llm import create_llm_blueprint
app.register_blueprint(create_llm_blueprint({'get_db': get_db}))

app.register_blueprint(create_optimizer_blueprint({
    'get_db': get_db,
}))

app.register_blueprint(create_gold_blueprint({
    'gold_service': gold_service,
}))

# 工作台桌面卡片聚合（上证 / 纳指 / 黄金 / 持仓今日盈亏），只读
app.register_blueprint(create_card_blueprint({
    'get_db': get_db,
    'get_indices': ds.get_indices,
    'us_market': us_market,
    'gold_service': gold_service,
    'fetch_sina_quotes': ds.fetch_sina_quotes,
    'trading_utils': trading_utils,
}))

# 小石量化专家：用户本人授权的可信只读金融数据源（Key 在 app_config_local.py）
app.register_blueprint(create_xiaoshi_blueprint())

app.register_blueprint(create_data_center_blueprint({
    'data_dir': os.path.join(os.path.dirname(__file__), 'data'),
}))

# ── TradingAgents 多智能体决策（agent/tradingagents 独立 venv 子进程）───────
import core.agent_analysis as agent_analysis
app.register_blueprint(create_agent_analysis_blueprint({
    'agent_analysis': agent_analysis,
}))

# ── 星财智（复星财富）OpenAPI：只读接入（行情/账户/资金）──────────────────
# 客户端侧带缓存 + 90 次/分限流保护；写操作在 core/fx_client.py 的白名单里被拦死。
from routes.fx import create_fx_blueprint
import core.fx_client as fx_client_module
app.register_blueprint(create_fx_blueprint({
    'get_fx_client': lambda: fx_client_module.FxClient.instance(),
}))


# ══════════════════════════════════════
# 启动
# ══════════════════════════════════════

if __name__ == '__main__':
    init_db()
    import os as _os
    _port = int(_os.environ.get('PORT', '57777'))
    # 自动启动 QMT 网关子进程（失败不阻塞主服务）
    try:
        if qmt_client.start():
            print('[OK] QMT 网关已启动')
        else:
            print(f'[WARN] QMT 网关启动失败: {qmt_client.last_error()}')
    except Exception as _e:
        print(f'[WARN] QMT 网关异常: {_e}')
    # 只听回环：这服务能读账户、能下模拟单，没有鉴权，不该对局域网敞开
    app.run(host='127.0.0.1', port=_port, debug=False, use_reloader=False)
