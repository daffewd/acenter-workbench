# -*- coding: utf-8 -*-
"""Data-source catalog and migration notes for finacal.

The catalog keeps the useful ideas from the two reference projects visible in
runtime APIs, without pulling their full dependency stack into this small Flask
app.
"""

from copy import deepcopy


SOURCE_CATALOG = [
    {
        "id": "zzshare",
        "name": "zzshare",
        "origin": "finacal existing",
        "priority": 1,
        "auth": "sdk-key",
        "risk": "low",
        "status": "active",
        "capabilities": ["A股股票列表", "日K线", "前复权日线", "板块热度"],
        "finacal_usage": ["stocklist", "kline", "qfq_daily"],
        "note": "适合作为 A 股基础行情和前复权历史的主链路。",
    },
    {
        "id": "sina",
        "name": "新浪财经",
        "origin": "finacal existing",
        "priority": 2,
        "auth": "none",
        "risk": "low",
        "status": "active",
        "capabilities": ["A股批量实时行情", "指数", "ETF/期货/贵金属", "资金流"],
        "finacal_usage": ["quotes", "indices", "moneyflow", "fallback_kline"],
        "note": "批量 quote 成本低，适合首页轮询和自选股刷新。",
    },
    {
        "id": "tencent",
        "name": "腾讯财经",
        "origin": "a-stock-data-main",
        "priority": 3,
        "auth": "none",
        "risk": "low",
        "status": "migrated",
        "capabilities": ["实时价", "PE/PB", "总市值", "流通市值", "换手率", "涨跌停价", "量比", "分钟K线"],
        "finacal_usage": ["snapshot_fundamentals", "intraday_kline"],
        "note": "从 a-stock-data 迁移为估值字段优先来源，减少对东财和新浪 VIP 页的依赖。",
    },
    {
        "id": "eastmoney",
        "name": "东方财富",
        "origin": "finacal existing + a-stock-data-main",
        "priority": 8,
        "auth": "none",
        "risk": "medium",
        "status": "hardened",
        "capabilities": ["涨停池", "行业板块排名", "个股行情回退", "K线回退", "龙虎榜", "两融", "研报", "新闻"],
        "finacal_usage": ["limit_up", "hot_sectors", "fallback_quote", "fallback_kline"],
        "note": "按 a-stock-data 的思路仅用于独有数据，并统一进入限流 HTTP 客户端。",
    },
    {
        "id": "tushare",
        "name": "Tushare Pro",
        "origin": "daily_stock_analysis-main",
        "priority": 4,
        "auth": "token",
        "risk": "low",
        "status": "optional",
        "capabilities": ["权威历史行情", "财务", "交易日历"],
        "finacal_usage": ["agbank_fallback"],
        "note": "已有农业银行回退示例；后续可扩展到交易日历和财报字段。",
    },
    {
        "id": "yfinance",
        "name": "YFinance",
        "origin": "daily_stock_analysis-main",
        "priority": 5,
        "auth": "none",
        "risk": "medium",
        "status": "candidate",
        "capabilities": ["美股/港股/ETF 日线", "基础估值", "行业信息"],
        "finacal_usage": [],
        "note": "适合作为非 A 股历史和基本面兜底，暂未引入依赖。",
    },
    {
        "id": "longbridge",
        "name": "Longbridge",
        "origin": "daily_stock_analysis-main",
        "priority": 6,
        "auth": "oauth/api-key",
        "risk": "low",
        "status": "candidate",
        "capabilities": ["港股/美股实时行情", "换手率", "估值字段"],
        "finacal_usage": [],
        "note": "需要用户凭据，适合未来补齐港股/美股实时字段。",
    },
    {
        "id": "tickflow",
        "name": "TickFlow",
        "origin": "daily_stock_analysis-main",
        "priority": 7,
        "auth": "api-key",
        "risk": "low",
        "status": "candidate",
        "capabilities": ["A股主指数", "市场统计", "标的池"],
        "finacal_usage": [],
        "note": "适合作为大盘复盘/市场温度的增强源，受套餐权限影响。",
    },
    {
        "id": "search_intel",
        "name": "新闻搜索聚合",
        "origin": "daily_stock_analysis-main",
        "priority": 9,
        "auth": "api-key",
        "risk": "depends_on_provider",
        "status": "candidate",
        "capabilities": ["Anspire", "SerpAPI", "Tavily", "Bocha", "Brave", "SearXNG"],
        "finacal_usage": ["news_flash_existing"],
        "note": "可用于后续把新闻从快讯列表升级为带来源、时间窗和相关度的情报块。",
    },
]


MIGRATION_IDEAS = [
    {
        "id": "source_priority",
        "from": "a-stock-data-main",
        "title": "数据源优先级和防封边界",
        "status": "migrated",
        "summary": "高频行情优先走新浪/腾讯/zzshare；东财只承接独有数据，并统一限流。",
        "finacal_entry": ["core.data_service.fetch_eastmoney", "core.data_service.fetch_tencent_quotes"],
    },
    {
        "id": "valuation_layer",
        "from": "a-stock-data-main",
        "title": "估值层拆分",
        "status": "migrated",
        "summary": "把 PE/PB/市值/换手率/量比从行情价中拆出来，由腾讯财经优先补齐。",
        "finacal_entry": ["core.data_service.fetch_tencent_a_share_basic", "app.fetch_a_share_universe"],
    },
    {
        "id": "eastmoney_industry_rank",
        "from": "a-stock-data-main",
        "title": "行业板块排名改走东财 push2",
        "status": "migrated",
        "summary": "同花顺行业页易受反爬影响，热门板块接口改为东财行业板块排名。",
        "finacal_entry": ["core.data_service.fetch_eastmoney_industry_rank", "routes.market_intel.api_hot_sectors"],
    },
    {
        "id": "market_light",
        "from": "daily_stock_analysis-main",
        "title": "Market Light 大盘温度",
        "status": "migrated_lightweight",
        "summary": "用指数、行业宽度、涨停热度生成 0-100 市场温度和红黄绿状态。",
        "finacal_entry": ["core.market_context.build_market_light_snapshot", "routes.market_intel.api_market_light"],
    },
    {
        "id": "decision_signal",
        "from": "daily_stock_analysis-main",
        "title": "标准化决策信号",
        "status": "migrated_lightweight",
        "summary": "在原复合信号上增加 action、confidence、position_hint、risk_flags，便于前端和回测复用。",
        "finacal_entry": ["core.market_context.build_decision_signal", "routes.market_intel.api_decision_signal"],
    },
    {
        "id": "context_pack",
        "from": "daily_stock_analysis-main",
        "title": "分析上下文包和数据质量",
        "status": "documented",
        "summary": "保留低敏摘要、来源、缺失原因、stale/fallback 状态；暂不迁入完整 LLM 报告链路。",
        "finacal_entry": ["files/数据源迁移.md"],
    },
]


def get_source_catalog():
    """Return a defensive copy of the data-source catalog."""
    return deepcopy(SOURCE_CATALOG)


def get_migration_ideas():
    """Return a defensive copy of the migration notes."""
    return deepcopy(MIGRATION_IDEAS)
