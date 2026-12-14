#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""初始化 SQLite 数据库"""

import os
import sqlite3

DB_PATH = os.path.join(os.path.dirname(os.path.dirname(__file__)), 'data', 'stock_wealth.db')


def init_db():
    conn = sqlite3.connect(DB_PATH)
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

    # 默认配置
    c.execute("INSERT OR IGNORE INTO user_config(id) VALUES(1)")

    # 默认自选
    default_watchlist = [
        ('000001', 'A股', '上证指数', 1),
        ('000300', 'A股', '沪深300', 1),
        ('600519', 'A股', '贵州茅台', 1),
        ('00700', '港股', '腾讯控股', 1),
        ('AU0', '期货', '沪金主力', 1),
        ('Au9999', '现货', '黄金现货', 1),
    ]
    c.executemany(
        "INSERT OR IGNORE INTO watchlist(symbol, market, name, enabled) VALUES(?,?,?,?)",
        default_watchlist
    )

    # 知识库
    knowledge_data = [
        ('夏普比率', '衡量投资组合在承担单位风险的前提下所能获得的超额收益。数值越高，说明在同等风险下获得的回报越多。', 'Sharpe = (Rp - Rf) / σp', '夏普比率 > 2 优秀，1~2 良好，< 0 表示还不如持有无风险资产。常用于横向比较不同基金/策略的风险调整收益。', '风险指标'),
        ('最大回撤 (MDD)', '在考察期间内，投资组合从最高净值到最低净值的跌幅，衡量可能遭受的最大损失。', 'MDD = (峰值 - 谷值) / 峰值 × 100%', '最大回撤是衡量策略风险的核心指标，与收益结合使用。通常要求 MDD < 20%，对稳健型策略要求 < 10%。', '风险指标'),
        ('贝塔系数 (β)', '衡量个股或投资组合相对于市场整体的波动敏感度。β = 1 与市场同步；β > 1 波动放大；0 < β < 1 波动缩小；β < 0 与市场反向。', 'β = Cov(Ri, Rm) / Var(Rm)', '进攻型策略选高 β 股票，防御型策略选低 β 股票。计算 CAPM 预期收益时必须先确定 Beta。', '风险指标'),
        ('阿尔法 (α)', '剔除市场波动影响后，投资组合的超额收益。正 α 说明基金经理或策略本身产生了额外价值，负 α 说明跑输市场基准。', 'α = Rp - [Rf + β × (Rm - Rf)]', '主动管理型基金的核心评价指标。α > 0 说明创造了超额收益，是选股/择时能力的体现。', '收益指标'),
        ('RSI 相对强弱指数', '衡量价格涨跌幅度与速度的动量振荡器，取值 0~100，用于判断超买超卖状态。由 Welles Wilder 于 1978 年提出。', 'RSI = 100 - 100 / (1 + RS)，RS = N日平均涨幅 / N日平均跌幅', 'RSI < 30：超卖区域，关注潜在买入机会；RSI > 70：超买区域，关注潜在卖出风险。默认周期 14 日。', '技术指标'),
        ('MACD', '移动平均线聚合离散指标，由快线 DIF、慢线 DEA（信号线）和柱状图（MACD 柱）组成，判断趋势方向和强度。', 'DIF = EMA(12) - EMA(26)；DEA = EMA9(DIF)；MACD柱 = 2×(DIF - DEA)', 'DIF 上穿 DEA 为金叉（买入信号），下穿为死叉（卖出信号）。背离现象（价格新高但 MACD 不新高）是重要反转信号。', '技术指标'),
        ('市盈率 (PE)', '股票价格与每股收益的比率，反映投资者为每单位盈利愿意支付的倍数。分为静态 PE、动态 PE 和 TTM PE。', 'PE = 股价 / 每股收益 (EPS)', 'PE 越低通常越便宜，但需结合行业横向比较。A 股历史平均 PE 约 15~20 倍，成长型科技公司 PE 通常更高（30~60 倍）。', '基本面'),
        ('市净率 (PB)', '股票价格与每股净资产的比率，衡量市场对公司账面价值的溢价程度。', 'PB = 股价 / 每股净资产 (BPS)', 'PB < 1 理论上存在破净，具有安全边际。常用于银行、保险、地产等资产密集型行业估值。成长股 PB 可达 5~10 倍。', '基本面'),
        ('换手率', '在一定时期内，市场中股票转手买卖的频率，反映流通性和市场活跃程度。', '换手率 = 当日成交量 / 流通股本 × 100%', '换手率 > 10% 可能表明短期投机过热；正常 1%~5%；主力建仓时换手率会异常放大并伴随价格滞涨。', '技术指标'),
        ('波动率 (Volatility)', '衡量资产价格波动程度，通常用日收益率的标准差表示。分为历史波动率和隐含波动率（IV）。', 'σ_年化 = std(日收益率) × √252', '波动率越高，风险越大，期权价格也越高。A 股年化波动率通常 20%~40%。VIX > 30 表示市场处于恐慌状态。', '风险指标'),
    ]
    for term, definition, formula, usage, category in knowledge_data:
        c.execute(
            "INSERT OR IGNORE INTO knowledge(term, definition, formula, usage, category) VALUES(?,?,?,?,?)",
            (term, definition, formula, usage, category)
        )

    conn.commit()
    conn.close()
    print("[OK] 数据库初始化完成")


if __name__ == '__main__':
    init_db()
