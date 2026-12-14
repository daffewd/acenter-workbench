"""参考数据与指标查询路由。

本模块承载知识库、交易日列表、夏普比率等查询型接口。这些接口与交易、策略、
快照调度耦合较低，适合作为 app.py Blueprint 化的下一批迁移对象。
"""

import time

from flask import Blueprint, jsonify, request


def create_reference_blueprint(deps):
    """创建参考数据 Blueprint。"""
    reference_bp = Blueprint('reference', __name__)

    get_db = deps['get_db']
    get_kline = deps['get_kline']
    recommender = deps.get('recommender')
    get_source_catalog = deps.get('get_source_catalog')
    get_migration_ideas = deps.get('get_migration_ideas')
    date_cache = {}

    def _compact_date(value):
        text = str(value or '').strip()
        if len(text) == 10 and text[4] == '-' and text[7] == '-':
            return text.replace('-', '')
        return text

    def _dash_date(value):
        text = _compact_date(value)
        if len(text) == 8 and text.isdigit():
            return f"{text[:4]}-{text[4:6]}-{text[6:8]}"
        return text

    def _load_available_dates(conn, source, min_count=1000):
        """Return sorted compact YYYYMMDD dates for snapshot or complete qfq data."""
        key = (source, min_count)
        now = time.time()
        cached = date_cache.get(key)
        if cached and now - cached["ts"] < 60:
            return cached["rows"]
        c = conn.cursor()
        if source == "kline":
            if recommender and hasattr(recommender, "ensure_qfq_date_stats"):
                recommender.ensure_qfq_date_stats(conn)
            c.execute(
                """SELECT date
                   FROM qfq_date_stats
                   WHERE n_rows >= ?
                   ORDER BY date""",
                (min_count,),
            )
            rows = [_compact_date(row[0]) for row in c.fetchall()]
        else:
            c.execute("SELECT DISTINCT date FROM daily_snapshot ORDER BY date")
            rows = [_compact_date(row[0]) for row in c.fetchall()]
        date_cache[key] = {"ts": now, "rows": rows}
        return rows

    @reference_bp.route('/api/dates', methods=['GET'])
    def api_dates():
        """查询可用交易日列表，供回测选择基准日使用。

        source=snapshot 读取 daily_snapshot；source=kline/qfq 读取 qfq_daily 完整交易日。
        不传 start 时返回最近 limit 个交易日，并按时间升序输出。
        传 start 时返回 start 之后的 limit 个交易日，用于持仓 T+N 校验。
        """
        start = _compact_date(request.args.get('start') or '')
        limit = int(request.args.get('limit', 20))
        limit = max(1, min(limit, 5000))
        raw_source = (request.args.get('source', 'snapshot') or 'snapshot').lower()
        source = 'kline' if raw_source in ('kline', 'qfq', 'qfq_daily') else 'snapshot'
        table = 'qfq_daily' if source == 'kline' else 'daily_snapshot'
        min_count = max(1, int(request.args.get('min_count', 1000)))
        conn = get_db()
        try:
            all_dates = _load_available_dates(conn, source, min_count=min_count)
            if start:
                rows = [d for d in all_dates if d > start][:limit]
            else:
                rows = all_dates[-limit:]
        finally:
            conn.close()
        return jsonify({
            "code": 0, "msg": "ok", "data": rows,
            "source": source, "table": table,
            "date_format": "YYYYMMDD",
            "complete_min_count": min_count if source == "kline" else None,
        })

    @reference_bp.route('/api/knowledge')
    def api_knowledge():
        """查询金融知识库，支持 term/definition/category 模糊搜索。"""
        query = request.args.get('q', '')
        conn = get_db()
        c = conn.cursor()
        if query:
            c.execute(
                "SELECT * FROM knowledge WHERE term LIKE ? OR definition LIKE ? OR category LIKE ?",
                (f"%{query}%", f"%{query}%", f"%{query}%")
            )
        else:
            c.execute("SELECT * FROM knowledge")
        rows = c.fetchall()
        conn.close()
        data = [dict(row) for row in rows]
        return jsonify({"code": 0, "msg": "ok", "data": data, "ts": int(time.time())})

    @reference_bp.route('/api/data_sources')
    def api_data_sources():
        """返回 finacal 当前可参考/可迁移的数据源目录。"""
        data = get_source_catalog() if get_source_catalog else []
        status = request.args.get('status', '').strip()
        if status:
            data = [row for row in data if row.get("status") == status]
        return jsonify({"code": 0, "msg": "ok", "data": data, "ts": int(time.time())})

    @reference_bp.route('/api/migration_ideas')
    def api_migration_ideas():
        """返回两个 others 项目已迁移或建议迁移的设计思路。"""
        data = get_migration_ideas() if get_migration_ideas else []
        source = request.args.get('from', '').strip()
        if source:
            data = [row for row in data if row.get("from") == source]
        return jsonify({"code": 0, "msg": "ok", "data": data, "ts": int(time.time())})

    @reference_bp.route('/api/sharpe')
    def api_sharpe():
        """基于近 252 根 K 线计算年化收益、年化波动率和夏普比率。"""
        symbol = request.args.get('symbol', '')
        if not symbol:
            return jsonify({"code": 1, "msg": "symbol required"}), 400
        kline = get_kline(symbol, 252)
        if len(kline) < 30:
            return jsonify({"code": 1, "msg": "数据不足"}), 400
        try:
            import pandas as pd
            closes = [item["close"] for item in kline]
            series = pd.Series(closes)
            daily_returns = series.pct_change().dropna()
            daily_rf = 0.02 / 252
            excess = daily_returns - daily_rf
            sharpe = (excess.mean() / excess.std()) * (252 ** 0.5)
            return jsonify({
                "code": 0, "msg": "ok",
                "data": {
                    "symbol": symbol,
                    "sharpe": round(sharpe, 4),
                    "annual_return": round(daily_returns.mean() * 252 * 100, 2),
                    "annual_volatility": round(daily_returns.std() * (252 ** 0.5) * 100, 2),
                    "period_days": len(closes),
                },
                "ts": int(time.time()),
            })
        except Exception as exc:
            return jsonify({"code": 1, "msg": str(exc)}), 500

    return reference_bp
