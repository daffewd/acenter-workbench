"""自选股（watchlist）相关路由。

watchlist 表存储用户关注的股票，主要被首页 A 股“自选股”页签使用，
也在策略推荐、模拟交易等多处被引用。这里只承载 HTTP 接口本身，
真实的数据库连接由 app.py 通过依赖注入传入，避免 Blueprint 反向依赖。
"""

from flask import Blueprint, jsonify, request


def create_watchlist_blueprint(deps):
    """创建自选股 Blueprint。

    依赖：
        get_db: 返回带 row_factory 的 sqlite3 连接的工厂函数。
    """
    watchlist_bp = Blueprint('watchlist', __name__)

    get_db = deps['get_db']

    @watchlist_bp.route('/api/watchlist', methods=['GET', 'POST', 'DELETE'])
    def api_watchlist():
        """自选股增删查接口。

        - GET：返回全部 watchlist 记录，按 market、symbol 排序。
        - POST：新增/覆盖一条记录，body 需包含 symbol，可选 market(默认 A股) 与 name；
                若 name 为空会尝试从 stock_names 中补全。
        - DELETE：根据 query 参数 symbol 删除。
        """
        conn = get_db()
        c = conn.cursor()

        if request.method == 'POST':
            body = request.get_json(silent=True) or {}
            symbol = (body.get('symbol') or '').strip()
            market = (body.get('market') or 'A股').strip()
            name = (body.get('name') or '').strip()
            if not symbol:
                conn.close()
                return jsonify({"code": 1, "msg": "symbol required"}), 400
            # 名称缺省时尝试从 stock_names 表查找
            if not name:
                try:
                    c.execute("SELECT name FROM stock_names WHERE symbol=?", (symbol,))
                    r = c.fetchone()
                    if r:
                        name = r["name"]
                except Exception:
                    pass
            name = name or symbol
            c.execute(
                "INSERT OR REPLACE INTO watchlist(symbol, market, name, enabled) VALUES(?,?,?,1)",
                (symbol, market, name)
            )
            conn.commit()
            conn.close()
            return jsonify({"code": 0, "msg": "ok",
                            "data": {"symbol": symbol, "market": market, "name": name}})

        if request.method == 'DELETE':
            symbol = (request.args.get('symbol') or '').strip()
            if not symbol:
                conn.close()
                return jsonify({"code": 1, "msg": "symbol required"}), 400
            c.execute("DELETE FROM watchlist WHERE symbol=?", (symbol,))
            conn.commit()
            conn.close()
            return jsonify({"code": 0, "msg": "ok"})

        # GET
        c.execute("SELECT * FROM watchlist ORDER BY market, symbol")
        rows = c.fetchall()
        conn.close()
        data = [dict(row) for row in rows]
        return jsonify({"code": 0, "msg": "ok", "data": data})

    return watchlist_bp
