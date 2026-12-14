"""Flask Blueprint 包。

routes 下按业务域拆分原 app.py 中的路由。当前已拆出：
- market：首页、行情、K 线、股票列表
- admin：管理配置、告警日志、运行统计
- reference：交易日、知识库、夏普比率等参考查询
- watchlist：自选股增删查
- market_intel：大盘指数、复合信号、涨停板、热门板块
- portfolio：持仓（手工录入）、可用资金、交易流水、模拟买卖
- recommendations：推荐引擎、策略管理、模拟账户
- agbank：农业银行近5年历史行情（双数据源）
- qfq：前复权日线数据刷新与每日自动快照调度
"""
