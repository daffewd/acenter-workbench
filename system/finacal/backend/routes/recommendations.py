"""推荐引擎、策略管理与模拟账户路由。

包含以下接口：
- /api/admin/save_snapshot          手动拉全量快照入库
- /api/snapshots/download           下载回测快照数据（CSV/JSON）
- /api/recommendations/run          手动触发推荐计算
- /api/recommendations              查询最新推荐结果
- /api/recommendations/eval/run     手动触发推荐评估 + 权重迭代
- /api/recommendations/eval         近 N 日回测统计
- /api/recommendations/factors      当前因子权重 + 历史 IC
- /api/strategies                   策略列表（GET）/ 创建策略（POST）
- /api/strategies/<id>              策略详情（GET）/ 更新（PUT）/ 删除（DELETE）
- /api/strategies/<id>/run          运行策略生成推荐
- /api/strategies/<id>/recommendations 查询策略推荐
- /api/strategies/<id>/stats        策略统计
- /api/strategies/<id>/eval         评估策略推荐
- /api/strategies/<id>/sim          策略模拟账户概况
- /api/strategies/<id>/sim/reset    重置策略模拟账户
- /api/strategies/<id>/sim/buy      策略模拟买入
- /api/strategies/<id>/sim/sell     策略模拟卖出
- /api/strategies/sim/compare       所有策略收益对比
- /api/strategies/<id>/backtest     策略历史回测（snapshot 版）
- /api/strategies/<id>/simulate     历史数据模拟推荐
- /api/strategies/<id>/historical-backtest  自定义历史回测
- /api/strategies/<id>/backtest-kline       K 线版历史回测
- /api/sim/summary                  全局模拟账户概况
- /api/sim/reset                    重置全局模拟账户
"""

import json
import sqlite3
import statistics
import time
from datetime import datetime

from flask import Blueprint, jsonify, request


def create_recommendations_blueprint(deps):
    """创建推荐引擎 Blueprint。

    依赖：
        get_db:                 DB 连接工厂
        fetch_a_share_universe: 拉取全 A 行情快照
        fetch_sina_quotes:      新浪批量行情
        recommender:            recommender 模块
        sim:                    sim 模块
        next_trading_day:       _next_trading_day(date_str) -> str
        cache_get:              _cache_get(key, ttl, stale_ttl)
        app_ref:                Flask app 实例（用于 test_request_context）
    """
    rec_bp = Blueprint('recommendations', __name__)

    get_db = deps['get_db']
    fetch_a_share_universe = deps['fetch_a_share_universe']
    fetch_sina_quotes = deps['fetch_sina_quotes']
    recommender = deps['recommender']
    sim = deps['sim']
    next_trading_day = deps['next_trading_day']
    cache_get = deps['cache_get']
    app_ref = deps['app_ref']

    def _build_sector_map():
        """复用 hot_sectors 缓存（行业板块名 → 当日涨跌幅）。"""
        cached, _ = cache_get('hot_sectors', ttl=600, stale_ttl=86400)
        if not cached:
            try:
                with app_ref.test_request_context('/api/hot_sectors'):
                    app_ref.view_functions['market_intel.api_hot_sectors']()
                cached, _ = cache_get('hot_sectors', ttl=86400, stale_ttl=86400)
            except Exception as e:
                print(f"[sector_map] refresh failed: {e}")
        if cached:
            return {s["name"]: s["change_pct"] for s in cached if s.get("name")}
        return {}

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

    def _qfq_complete_dates(c, min_count=1000):
        if hasattr(recommender, "ensure_qfq_date_stats"):
            recommender.ensure_qfq_date_stats(c.connection)
        c.execute(
            """SELECT date
               FROM qfq_date_stats
               WHERE n_rows >= ?
               ORDER BY date""",
            (min_count,),
        )
        return [row[0] for row in c.fetchall()]

    def _future_complete_qfq_dates(c, rec_date_dash, hold_days, min_count=1000):
        return [d for d in _qfq_complete_dates(c, min_count=min_count)
                if d > rec_date_dash][:hold_days]

    # ── 快照 ──────────────────────────────────────────────

    @rec_bp.route('/api/admin/save_snapshot', methods=['POST'])
    def api_admin_save_snapshot():
        """拉取全 A 行情并写入 daily_snapshot 表。"""
        today = datetime.now().strftime("%Y%m%d")
        rows = fetch_a_share_universe()
        if not rows:
            return jsonify({"code": 1, "msg": "拉取全量行情失败"}), 500
        conn = get_db()
        try:
            recommender.save_snapshot(conn, today, rows)
            n_sectors = len({(r.get("sector") or "").strip() for r in rows if r.get("sector")})
        finally:
            conn.close()
        return jsonify({"code": 0, "msg": "ok",
                        "data": {"date": today, "rows": len(rows), "sectors": n_sectors}})

    @rec_bp.route('/api/snapshots/download', methods=['GET'])
    def api_snapshots_download():
        """下载回测所需的 daily_snapshot 数据（基准日 + 持仓 N 日）。

        Query: rec_date, hold_days(默认1), format(csv|json)
        """
        rec_date = (request.args.get('rec_date') or '').replace('-', '')
        hold_days = max(1, min(int(request.args.get('hold_days', 1)), 10))
        fmt = (request.args.get('format') or 'csv').lower()
        if len(rec_date) != 8 or not rec_date.isdigit():
            return jsonify({"code": 1, "msg": "rec_date 格式错误"}), 400

        conn = get_db()
        try:
            c = conn.cursor()
            c.execute('''SELECT DISTINCT date FROM daily_snapshot
                         WHERE date > ? ORDER BY date LIMIT ?''', (rec_date, hold_days))
            future_dates = [r[0] for r in c.fetchall()]
            if not future_dates:
                return jsonify({"code": 1,
                                "msg": f"基准日 {rec_date} 之后没有可用的交易日快照"}), 404
            all_dates = [rec_date] + future_dates
            placeholders = ",".join(["?"] * len(all_dates))
            c.execute(f'''SELECT date, symbol, name, close, pct_chg, volume, turnover,
                                turnover_rate, vol_ratio, amplitude, pe, pb, mkt_cap, circ_mc, sector
                         FROM daily_snapshot
                         WHERE date IN ({placeholders})
                         ORDER BY date, symbol''', all_dates)
            rows = c.fetchall()
            cols = ["date", "symbol", "name", "close", "pct_chg", "volume", "turnover",
                    "turnover_rate", "vol_ratio", "amplitude", "pe", "pb", "mkt_cap", "circ_mc", "sector"]
            by_date = {d: [] for d in all_dates}
            for r in rows:
                d = r[0]
                if d in by_date:
                    by_date[d].append(dict(zip(cols[1:], r[1:])))
        finally:
            conn.close()

        filename = f"snapshot_{rec_date}_{hold_days}d.{fmt}"
        if fmt == "json":
            payload = {
                "rec_date": rec_date, "hold_days": hold_days,
                "trading_days": all_dates,
                "row_counts": {d: len(by_date[d]) for d in all_dates},
                "snapshots": by_date,
            }
            resp = app_ref.response_class(
                response=json.dumps(payload, ensure_ascii=False, indent=2),
                status=200,
                mimetype="application/json; charset=utf-8",
            )
            resp.headers["Content-Disposition"] = f'attachment; filename="{filename}"'
            return resp

        import csv, io
        buf = io.StringIO()
        buf.write(f"# 回测快照数据\n")
        buf.write(f"# 基准日: {rec_date[:4]}-{rec_date[4:6]}-{rec_date[6:8]}\n")
        buf.write(f"# 持仓天数: {len(future_dates)}（共查 {len(all_dates)} 个交易日）\n")
        buf.write(f"# 交易日: {', '.join(d[:4]+'-'+d[4:6]+'-'+d[6:8] for d in all_dates)}\n")
        buf.write(f"# 总行数: {sum(len(by_date[d]) for d in all_dates)}\n")
        buf.write(f"# 字段: date, symbol, name, close, pct_chg, volume, turnover, turnover_rate, vol_ratio, amplitude, pe, pb, mkt_cap, circ_mc, sector\n")
        buf.write(f"# 生成时间: {datetime.now().strftime('%Y-%m-%d %H:%M:%S')}\n\n")
        w = csv.writer(buf)
        for d in all_dates:
            buf.write(f"# ===== {d[:4]}-{d[4:6]}-{d[6:8]} (共 {len(by_date[d])} 只) =====\n")
            w.writerow(cols[1:])
            for row in by_date[d]:
                w.writerow([row.get(c) for c in cols[1:]])
            buf.write("\n")
        resp = app_ref.response_class(
            response=buf.getvalue(), status=200,
            mimetype="text/csv; charset=utf-8",
        )
        resp.headers["Content-Disposition"] = f'attachment; filename="{filename}"'
        return resp

    # ── 推荐 ──────────────────────────────────────────────

    @rec_bp.route('/api/recommendations/run', methods=['POST'])
    def api_recommendations_run():
        """手动触发：拉全量 → 计算推荐 → 入库。Query: top=20"""
        top_n = int(request.args.get('top', 20))
        today = datetime.now().strftime("%Y%m%d")
        next_day = next_trading_day(today)

        rows = fetch_a_share_universe()
        if not rows:
            return jsonify({"code": 1, "msg": "拉取全量行情失败"}), 500

        conn = get_db()
        try:
            recommender.save_snapshot(conn, today, rows)
            symbols = [r["symbol"] for r in rows]
            history_map = recommender.load_history_map(conn, symbols, days=20, end_date=today)
            sector_map = _build_sector_map()
            weights = recommender.get_active_weights(conn)
            recs, skipped = recommender.score_universe(
                rows, sector_map=sector_map, history_map=history_map,
                weights=weights, top_n=top_n,
            )
            recommender.save_recommendations(conn, today, next_day, recs)
            sim_sold = sim.sell_all_positions(conn, today)
            sim_bought = sim.buy_recommendations(conn, today, next_day, recs)
        finally:
            conn.close()
        return jsonify({"code": 0, "msg": "ok", "data": {
            "date": today, "predicted_for": next_day,
            "universe": len(rows), "recommended": len(recs),
            "skipped": skipped, "top": recs[:top_n],
            "sim": {"sold": sim_sold, "bought": sim_bought},
        }})

    @rec_bp.route('/api/recommendations')
    def api_recommendations():
        """查询最新一期推荐结果。Query: date=YYYYMMDD"""
        date_str = request.args.get('date')
        conn = get_db()
        c = conn.cursor()
        if not date_str:
            c.execute("SELECT MAX(date) FROM recommendations")
            row = c.fetchone()
            date_str = row[0] if row and row[0] else None
        if not date_str:
            conn.close()
            return jsonify({"code": 0, "msg": "ok",
                            "data": {"date": None, "items": [],
                                     "tip": "尚无推荐数据，请先调用 /api/recommendations/run"}})
        c.execute('''SELECT date, predicted_for, symbol, name, rank, score, factors_json, base_price
                     FROM recommendations WHERE date=? ORDER BY rank''', (date_str,))
        items = []
        predicted_for = None
        recs = c.fetchall()
        syms = [r[2] for r in recs]
        pct_map = {}
        current_price_map = {}
        if syms:
            quote_map = fetch_sina_quotes(syms)
            for sym, q in quote_map.items():
                pct_map[sym] = q.get("change_pct")
                current_price_map[sym] = q.get("price")
        for r in recs:
            predicted_for = r[1]
            sym = r[2]
            items.append({
                "rank": r[4], "symbol": sym, "name": r[3],
                "score": r[5], "base_price": r[7],
                "current_price": current_price_map.get(sym),
                "pct_chg": pct_map.get(sym),
                "factors": json.loads(r[6] or "{}"),
            })
        conn.close()
        return jsonify({"code": 0, "msg": "ok",
                        "data": {"date": date_str, "predicted_for": predicted_for, "items": items}})

    @rec_bp.route('/api/recommendations/eval/run', methods=['POST'])
    def api_recommendations_eval_run():
        """手动触发评估：评估前一交易日的推荐，并迭代权重。Query: date=YYYYMMDD"""
        date_str = request.args.get('date')
        conn = get_db()
        if not date_str:
            c = conn.cursor()
            c.execute('''SELECT MAX(r.predicted_for) FROM recommendations r
                         JOIN daily_snapshot s ON s.date = r.predicted_for''')
            row = c.fetchone()
            date_str = row[0] if row and row[0] else None
        if not date_str:
            conn.close()
            return jsonify({"code": 1, "msg": "找不到可评估的日期（缺少次日快照）"}), 400
        res = recommender.evaluate_predictions(conn, date_str)
        iter_res = recommender.iterate_weights(conn, lookback_days=20)
        conn.close()
        return jsonify({"code": 0, "msg": "ok", "data": {"eval": res, "iterate": iter_res}})

    @rec_bp.route('/api/recommendations/eval')
    def api_recommendations_eval():
        """近 N 日（默认 30 日）回测统计 + 每日命中率。"""
        days = int(request.args.get('days', 30))
        conn = get_db()
        c = conn.cursor()
        c.execute('''SELECT predicted_for,
                            COUNT(*) AS n,
                            SUM(hit) AS hits,
                            AVG(actual_pct) AS avg_pct
                     FROM recommendation_eval
                     WHERE date(predicted_for) >= date('now', ?)
                     GROUP BY predicted_for ORDER BY predicted_for DESC''',
                  (f'-{days} days',))
        daily = []
        tot_n = tot_hits = 0
        sum_pct = 0.0
        for r in c.fetchall():
            n, hits, avg_pct = r[1], r[2] or 0, r[3] or 0
            tot_n += n
            tot_hits += hits
            sum_pct += (avg_pct * n)
            daily.append({"date": r[0], "n": n, "hits": hits,
                          "hit_rate": round(hits / n, 4) if n else 0,
                          "avg_pct": round(avg_pct, 4)})
        c.execute('''SELECT predicted_for, symbol, base_price, actual_close, actual_pct, hit, score
                     FROM recommendation_eval
                     WHERE date(predicted_for) >= date('now', ?)
                     ORDER BY predicted_for DESC, score DESC''', (f'-{days} days',))
        detail = [{"date": r[0], "symbol": r[1], "base": r[2], "actual": r[3],
                   "pct": round(r[4], 3), "hit": r[5], "score": r[6]}
                  for r in c.fetchall()]
        conn.close()
        return jsonify({"code": 0, "msg": "ok", "data": {
            "summary": {"total": tot_n, "hits": tot_hits,
                        "hit_rate": round(tot_hits / tot_n, 4) if tot_n else 0,
                        "avg_pct": round(sum_pct / tot_n, 4) if tot_n else 0},
            "daily": daily, "detail": detail,
        }})

    @rec_bp.route('/api/recommendations/factors')
    def api_recommendations_factors():
        """当前生效因子权重 + 历史 IC。"""
        conn = get_db()
        weights = recommender.get_active_weights(conn)
        c = conn.cursor()
        c.execute('''SELECT version, factor_name, weight, ic_20d, updated_at
                     FROM factor_weights ORDER BY updated_at DESC LIMIT 50''')
        history = [{"version": r[0], "factor": r[1], "weight": r[2],
                    "ic": r[3], "at": r[4]} for r in c.fetchall()]
        conn.close()
        return jsonify({"code": 0, "msg": "ok",
                        "data": {"current": weights, "history": history,
                                 "default": recommender.DEFAULT_WEIGHTS}})

    # ── 策略 CRUD ─────────────────────────────────────────

    @rec_bp.route('/api/strategies')
    def api_strategies():
        """获取所有策略列表，含近 30 日统计。"""
        conn = get_db()
        try:
            strategies = recommender.list_strategies(conn)
            for s in strategies:
                s["stats"] = recommender.get_strategy_stats(conn, s["id"], days=30)
        finally:
            conn.close()
        return jsonify({"code": 0, "msg": "ok", "data": strategies})

    @rec_bp.route('/api/strategies/<int:strategy_id>')
    def api_strategy_detail(strategy_id):
        """获取单个策略详情，含近 30 日统计。"""
        conn = get_db()
        try:
            strategy = recommender.get_strategy(conn, strategy_id)
            if not strategy:
                return jsonify({"code": 1, "msg": "策略不存在"}), 404
            strategy["stats"] = recommender.get_strategy_stats(conn, strategy_id, days=30)
        finally:
            conn.close()
        return jsonify({"code": 0, "msg": "ok", "data": strategy})

    @rec_bp.route('/api/strategies', methods=['POST'])
    def api_strategy_create():
        """创建新策略。Body: {name, description, weights, filters}"""
        body = request.get_json(silent=True) or {}
        name = body.get('name', '').strip()
        if not name:
            return jsonify({"code": 1, "msg": "策略名称不能为空"}), 400
        conn = get_db()
        try:
            c = conn.cursor()
            c.execute('''INSERT INTO strategies(name, description, weights_json, filters_json, is_active)
                         VALUES (?, ?, ?, ?, 1)''',
                      (name, body.get('description', ''),
                       json.dumps(body.get('weights', recommender.DEFAULT_WEIGHTS)),
                       json.dumps(body.get('filters', {}))))
            conn.commit()
            strategy_id = c.lastrowid
        except sqlite3.IntegrityError:
            conn.close()
            return jsonify({"code": 1, "msg": "策略名称已存在"}), 400
        finally:
            conn.close()
        return jsonify({"code": 0, "msg": "ok", "data": {"id": strategy_id}})

    @rec_bp.route('/api/strategies/<int:strategy_id>', methods=['PUT'])
    def api_strategy_update(strategy_id):
        """更新策略。Body: {name?, description?, weights?, filters?, is_active?}"""
        body = request.get_json(silent=True) or {}
        conn = get_db()
        try:
            c = conn.cursor()
            c.execute("SELECT id FROM strategies WHERE id=?", (strategy_id,))
            if not c.fetchone():
                conn.close()
                return jsonify({"code": 1, "msg": "策略不存在"}), 404
            updates = []
            params = []
            if 'name' in body:
                updates.append("name=?"); params.append(body['name'])
            if 'description' in body:
                updates.append("description=?"); params.append(body['description'])
            if 'weights' in body:
                updates.append("weights_json=?"); params.append(json.dumps(body['weights']))
            if 'filters' in body:
                updates.append("filters_json=?"); params.append(json.dumps(body['filters']))
            if 'is_active' in body:
                updates.append("is_active=?"); params.append(1 if body['is_active'] else 0)
            if updates:
                updates.append("updated_at=CURRENT_TIMESTAMP")
                params.append(strategy_id)
                c.execute(f"UPDATE strategies SET {','.join(updates)} WHERE id=?", params)
                conn.commit()
        finally:
            conn.close()
        return jsonify({"code": 0, "msg": "ok"})

    @rec_bp.route('/api/strategies/<int:strategy_id>', methods=['DELETE'])
    def api_strategy_delete(strategy_id):
        """删除策略。"""
        conn = get_db()
        try:
            c = conn.cursor()
            c.execute("DELETE FROM strategies WHERE id=?", (strategy_id,))
            conn.commit()
        finally:
            conn.close()
        return jsonify({"code": 0, "msg": "ok"})

    # ── 策略运行 ──────────────────────────────────────────

    @rec_bp.route('/api/strategies/<int:strategy_id>/run', methods=['POST'])
    def api_strategy_run(strategy_id):
        """运行策略生成推荐。Query: top=20"""
        top_n = int(request.args.get('top', 20))
        today = datetime.now().strftime("%Y%m%d")
        next_day = next_trading_day(today)

        conn = get_db()
        try:
            strategy = recommender.get_strategy(conn, strategy_id)
            if not strategy:
                conn.close()
                return jsonify({"code": 1, "msg": "策略不存在"}), 404

            rows = fetch_a_share_universe()
            if not rows:
                conn.close()
                return jsonify({"code": 1, "msg": "拉取全量行情失败"}), 500

            recommender.save_snapshot(conn, today, rows)
            symbols = [r["symbol"] for r in rows]
            history_map = recommender.load_history_map(conn, symbols, days=20, end_date=today)
            sector_map = _build_sector_map()

            weights = strategy.get("weights", recommender.DEFAULT_WEIGHTS)
            filters = strategy.get("filters", {})

            if filters.get('mode') == 'catch_board':
                cb_top = int(filters.get('top_k', top_n) or top_n)
                cb_hist = recommender.load_catch_board_history(conn, symbols, days=60, end_date=today)
                recs, _skip = recommender.score_catch_board(
                    rows, history_map=cb_hist, top_n=cb_top)
                recommender.save_strategy_recommendations(conn, strategy_id, today, next_day, recs)
                return jsonify({"code": 0, "msg": "ok", "data": {
                    "strategy_id": strategy_id, "strategy_name": strategy["name"],
                    "date": today, "predicted_for": next_day,
                    "universe": len(rows), "filtered": len(rows),
                    "recommended": len(recs), "top": recs[:cb_top]
                }})

            filtered_rows = []
            for r in rows:
                pct = r.get("pct_chg") or 0
                if not filters.get("allow_limit_up", True):
                    sym = r.get("symbol", "")
                    is_chinext = sym.startswith(("30", "68", "8", "4"))
                    limit = 19.0 if is_chinext else 9.5
                    if pct >= limit:
                        continue
                if filters.get("min_pct") is not None and pct < filters["min_pct"]:
                    continue
                if filters.get("max_pct") is not None and pct > filters["max_pct"]:
                    continue
                filtered_rows.append(r)

            recs, skipped = recommender.score_universe(
                filtered_rows, sector_map=sector_map, history_map=history_map,
                weights=weights, top_n=top_n,
            )
            recommender.save_strategy_recommendations(conn, strategy_id, today, next_day, recs)
        finally:
            conn.close()
        return jsonify({"code": 0, "msg": "ok", "data": {
            "strategy_id": strategy_id, "strategy_name": strategy["name"],
            "date": today, "predicted_for": next_day,
            "universe": len(rows), "filtered": len(filtered_rows),
            "recommended": len(recs), "top": recs[:top_n]
        }})

    @rec_bp.route('/api/strategies/<int:strategy_id>/recommendations')
    def api_strategy_recommendations(strategy_id):
        """查询策略推荐结果，含实时行情。Query: date=YYYYMMDD"""
        date_str = request.args.get('date')
        conn = get_db()
        try:
            strategy = recommender.get_strategy(conn, strategy_id)
            if not strategy:
                conn.close()
                return jsonify({"code": 1, "msg": "策略不存在"}), 404
            items = recommender.get_strategy_recommendations(conn, strategy_id, date_str)
            syms = [it["symbol"] for it in items]
            quote_map = fetch_sina_quotes(syms) if syms else {}
            for it in items:
                q = quote_map.get(it["symbol"], {})
                it["current_price"] = q.get("price")
                it["pct_chg"] = q.get("change_pct")
        finally:
            conn.close()
        return jsonify({"code": 0, "msg": "ok",
                        "data": {"strategy": strategy, "items": items}})

    @rec_bp.route('/api/strategies/<int:strategy_id>/stats')
    def api_strategy_stats(strategy_id):
        """获取策略统计数据。Query: days=30"""
        days = int(request.args.get('days', 30))
        conn = get_db()
        try:
            stats = recommender.get_strategy_stats(conn, strategy_id, days=days)
            stats["strategy"] = recommender.get_strategy(conn, strategy_id)
        finally:
            conn.close()
        return jsonify({"code": 0, "msg": "ok", "data": stats})

    @rec_bp.route('/api/strategies/<int:strategy_id>/eval', methods=['POST'])
    def api_strategy_eval(strategy_id):
        """评估策略推荐。Query: date=YYYYMMDD"""
        date_str = request.args.get('date')
        conn = get_db()
        try:
            if not date_str:
                c = conn.cursor()
                c.execute('''SELECT MAX(r.predicted_for) FROM strategy_recommendations r
                             JOIN daily_snapshot s ON s.date = r.predicted_for
                             WHERE r.strategy_id=?''', (strategy_id,))
                row = c.fetchone()
                date_str = row[0] if row and row[0] else None
            if not date_str:
                conn.close()
                return jsonify({"code": 1, "msg": "找不到可评估的日期"}), 400
            res = recommender.evaluate_strategy_predictions(conn, strategy_id, date_str)
        finally:
            conn.close()
        return jsonify({"code": 0, "msg": "ok", "data": res})

    # ── 策略模拟账户 ──────────────────────────────────────

    @rec_bp.route('/api/strategies/<int:strategy_id>/sim')
    def api_strategy_sim(strategy_id):
        """获取策略模拟账户概况。"""
        conn = get_db()
        try:
            sim.ensure_strategy_sim_tables(conn)
            data = sim.get_strategy_sim_summary(conn, strategy_id)
        finally:
            conn.close()
        return jsonify({"code": 0, "msg": "ok", "data": data})

    @rec_bp.route('/api/strategies/<int:strategy_id>/sim/reset', methods=['POST'])
    def api_strategy_sim_reset(strategy_id):
        """重置策略模拟账户。"""
        body = request.get_json(silent=True) or {}
        conn = get_db()
        try:
            sim.ensure_strategy_sim_tables(conn)
            acc = sim.reset_strategy_account(conn, strategy_id,
                                             init_cash=body.get('init_cash'),
                                             top_k=body.get('top_k'))
        finally:
            conn.close()
        return jsonify({"code": 0, "msg": "ok", "data": acc})

    @rec_bp.route('/api/strategies/<int:strategy_id>/sim/buy', methods=['POST'])
    def api_strategy_sim_buy(strategy_id):
        """策略模拟买入（按今日推荐）。"""
        today = datetime.now().strftime("%Y%m%d")
        next_day = next_trading_day(today)
        conn = get_db()
        try:
            items = recommender.get_strategy_recommendations(conn, strategy_id, today)
            if not items:
                conn.close()
                return jsonify({"code": 1, "msg": "无今日推荐数据，请先生成推荐"}), 400
            recs = [{"symbol": it["symbol"], "name": it["name"], "price": it["base_price"]}
                    for it in items]
            sim.ensure_strategy_sim_tables(conn)
            res = sim.buy_strategy_recommendations(conn, strategy_id, today, next_day, recs)
        finally:
            conn.close()
        return jsonify({"code": 0, "msg": "ok", "data": res})

    @rec_bp.route('/api/strategies/<int:strategy_id>/sim/sell', methods=['POST'])
    def api_strategy_sim_sell(strategy_id):
        """策略模拟卖出（平掉全部持仓）。"""
        today = datetime.now().strftime("%Y%m%d")
        conn = get_db()
        try:
            sim.ensure_strategy_sim_tables(conn)
            res = sim.sell_all_strategy_positions(conn, strategy_id, today)
        finally:
            conn.close()
        return jsonify({"code": 0, "msg": "ok", "data": res})

    @rec_bp.route('/api/strategies/sim/compare')
    def api_strategies_sim_compare():
        """获取所有策略收益对比。"""
        conn = get_db()
        try:
            sim.ensure_strategy_sim_tables(conn)
            data = sim.get_all_strategies_summary(conn)
        finally:
            conn.close()
        return jsonify({"code": 0, "msg": "ok", "data": data})

    @rec_bp.route('/api/strategies/sim/<strategy>')
    def api_strategies_sim_detail(strategy):
        """获取单个涨停预测策略的模拟实盘详情。"""
        conn = get_db()
        try:
            data = sim.get_limit_up_strategy_detail(conn, strategy)
        finally:
            conn.close()
        return jsonify({"code": 0, "msg": "ok", "data": data})

    # ── 策略回测 ──────────────────────────────────────────

    @rec_bp.route('/api/strategies/<int:strategy_id>/backtest', methods=['POST'])
    def api_strategy_backtest(strategy_id):
        """策略历史回测。Body: {start_date, end_date}"""
        body = request.get_json(silent=True) or {}
        start_date = body.get('start_date')
        end_date = body.get('end_date')
        if not start_date or not end_date:
            return jsonify({"code": 1, "msg": "需要 start_date 和 end_date"}), 400
        conn = get_db()
        try:
            sim.ensure_strategy_sim_tables(conn)
            res = sim.backtest_strategy(conn, strategy_id, start_date, end_date)
        finally:
            conn.close()
        return jsonify({"code": 0, "msg": "ok", "data": res})

    @rec_bp.route('/api/strategies/<int:strategy_id>/simulate', methods=['POST'])
    def api_strategy_simulate(strategy_id):
        """用历史数据模拟推荐并验证效果。Body: {rec_date, verify_date?, top_k?}"""
        body = request.get_json(silent=True) or {}
        rec_date = body.get('rec_date')
        verify_date = body.get('verify_date')
        top_k = body.get('top_k', 10)

        if not rec_date:
            return jsonify({"code": 1, "msg": "需要 rec_date 参数"}), 400

        conn = get_db()
        try:
            c = conn.cursor()
            c.execute("SELECT name, weights_json, filters_json FROM strategies WHERE id=?",
                      (strategy_id,))
            row = c.fetchone()
            if not row:
                return jsonify({"code": 1, "msg": "策略不存在"}), 404

            strategy_name = row[0]
            weights = json.loads(row[1]) if row[1] else recommender.DEFAULT_WEIGHTS
            filters = json.loads(row[2]) if row[2] else {}
            min_pct = filters.get('min_pct', -100)
            max_pct = filters.get('max_pct', 100)

            c.execute('''SELECT symbol, name, close, pct_chg, volume, turnover, turnover_rate,
                                amplitude, pe, pb, mkt_cap, circ_mc, sector
                         FROM daily_snapshot WHERE date=?''', (rec_date,))
            rows = c.fetchall()
            if not rows:
                return jsonify({"code": 1, "msg": f"无 {rec_date} 的数据"}), 404

            snapshot_rows = [dict(r) for r in rows]
            for sr in snapshot_rows:
                sr['price'] = sr.get('close')
                sr['turnover'] = sr.get('turnover') or 0

            if filters.get('mode') == 'catch_board':
                symbols = [sr['symbol'] for sr in snapshot_rows]
                history_map = recommender.load_catch_board_history(
                    conn, symbols, days=60, end_date=rec_date)
                cb_top = int(filters.get('top_k', top_k) or top_k)
                recs, cb_skipped = recommender.score_catch_board(
                    snapshot_rows, history_map=history_map, top_n=cb_top)
                if recs:
                    quote_map = fetch_sina_quotes([r['symbol'] for r in recs])
                    hit_count = 0
                    total_pct = 0.0
                    for r in recs:
                        q = quote_map.get(r['symbol'], {})
                        r['today_price'] = q.get('price')
                        r['today_pct'] = q.get('change_pct')
                        r['today_name'] = q.get('name')
                        if r['today_pct'] is not None:
                            total_pct += r['today_pct']
                            if r['today_pct'] > 0:
                                hit_count += 1
                    avg_pct = total_pct / len(recs)
                    hit_rate = hit_count / len(recs) * 100
                else:
                    avg_pct = 0; hit_rate = 0; hit_count = 0
                return jsonify({"code": 0, "msg": "ok", "data": {
                    "strategy_id": strategy_id, "strategy_name": strategy_name,
                    "rec_date": rec_date,
                    "verify_date": verify_date or datetime.now().strftime('%Y-%m-%d'),
                    "n_recommendations": len(recs), "recommendations": recs,
                    "avg_pct": round(avg_pct, 3), "hit_count": hit_count,
                    "hit_rate": round(hit_rate, 2),
                    "weights": weights, "filters": filters,
                    "debug_skipped": cb_skipped, "debug_scored_count": len(recs),
                    "debug_filter": {"mode": "catch_board"},
                }})

            pre_filtered = [sr for sr in snapshot_rows
                            if min_pct <= (sr.get('pct_chg', 0) or 0) <= max_pct]

            sector_pcts = {}
            sector_counts = {}
            for r in pre_filtered:
                sec = r.get('sector') or ''
                pct = r.get('pct_chg') or 0
                if sec:
                    sector_pcts[sec] = sector_pcts.get(sec, 0) + (pct or 0)
                    sector_counts[sec] = sector_counts.get(sec, 0) + 1
            sector_map = {sec: sector_pcts[sec] / sector_counts[sec]
                          for sec in sector_pcts if sector_counts[sec] > 0}

            scored, skipped = recommender.score_universe(
                pre_filtered, sector_map=sector_map, weights=weights, top_n=top_k)

            print(f"[simulate] score_universe returned {len(scored)} items, skipped: {skipped}")

            allow_limit_up = filters.get('allow_limit_up', True)
            min_turnover_score = filters.get('min_turnover_score', 0)
            min_amplitude = filters.get('min_amplitude', 0)
            limit_up_prediction = filters.get('limit_up_prediction', False)

            filtered = []
            filter_debug = {"min_pct": min_pct, "max_pct": max_pct,
                            "min_turnover_score": min_turnover_score}
            filter_stats = {"pct_filtered": 0, "limit_up_filtered": 0,
                            "turnover_filtered": 0, "amplitude_filtered": 0}
            for r in scored:
                pct = r.get('pct_chg', 0)
                factors = r.get('factors', {})
                turnover_score = factors.get('turnover', 50)
                amplitude_score = factors.get('amplitude', 50)

                if limit_up_prediction:
                    is_limit_up = pct >= 9.5
                    is_potential = 0 <= pct < 5 and turnover_score >= 89 and amplitude_score >= 85
                    if is_limit_up and turnover_score >= 82:
                        filtered.append(r); continue
                    if is_potential:
                        filtered.append(r); continue
                    continue

                if pct < min_pct or pct > max_pct:
                    filter_stats["pct_filtered"] += 1; continue
                if not allow_limit_up:
                    sym = r.get('symbol', '')
                    is_gem = sym.startswith(('30', '68', '8', '4'))
                    limit_pct = 19.5 if is_gem else 9.8
                    if pct >= limit_pct:
                        filter_stats["limit_up_filtered"] += 1; continue
                if turnover_score < min_turnover_score:
                    filter_stats["turnover_filtered"] += 1; continue
                if min_amplitude > 0 and amplitude_score < min_amplitude:
                    filter_stats["amplitude_filtered"] += 1; continue
                filtered.append(r)
            filter_debug["stats"] = filter_stats

            max_recs = filters.get('max_recommendations', top_k)
            recs = filtered[:max_recs]

            if recs:
                syms = [r['symbol'] for r in recs]
                quote_map = fetch_sina_quotes(syms)
                total_pct = 0
                hit_count = 0
                for r in recs:
                    sym = r['symbol']
                    q = quote_map.get(sym, {})
                    today_pct = q.get('change_pct')
                    r['today_price'] = q.get('price')
                    r['today_pct'] = today_pct
                    r['today_name'] = q.get('name')
                    if today_pct is not None:
                        total_pct += today_pct
                        if today_pct > 0:
                            hit_count += 1
                avg_pct = total_pct / len(recs) if recs else 0
                hit_rate = hit_count / len(recs) * 100 if recs else 0
            else:
                avg_pct = 0; hit_rate = 0; hit_count = 0

            result = {
                "strategy_id": strategy_id, "strategy_name": strategy_name,
                "rec_date": rec_date,
                "verify_date": verify_date or datetime.now().strftime('%Y-%m-%d'),
                "n_recommendations": len(recs), "recommendations": recs,
                "avg_pct": round(avg_pct, 3), "hit_count": hit_count,
                "hit_rate": round(hit_rate, 2),
                "weights": weights, "filters": filters,
                "debug_skipped": skipped, "debug_scored_count": len(scored),
                "debug_filter": filter_debug,
            }
        finally:
            conn.close()
        return jsonify({"code": 0, "msg": "ok", "data": result})

    @rec_bp.route('/api/strategies/<int:strategy_id>/historical-backtest', methods=['POST'])
    def api_strategy_historical_backtest(strategy_id):
        """自定义历史回测：以历史某日快照运行推荐，统计后 N 个交易日的实际涨跌。

        Body: {rec_date, hold_days?, top_k?}
        """
        body = request.get_json(silent=True) or {}
        rec_date = body.get('rec_date')
        hold_days = int(body.get('hold_days', 1))
        top_k = int(body.get('top_k', 10))

        if not rec_date:
            return jsonify({"code": 1, "msg": "需要 rec_date 参数"}), 400
        if hold_days < 1 or hold_days > 10:
            return jsonify({"code": 1, "msg": "hold_days 须在 1~10 之间"}), 400
        if top_k < 1 or top_k > 50:
            return jsonify({"code": 1, "msg": "top_k 须在 1~50 之间"}), 400
        rec_date_norm = rec_date.replace('-', '')
        if len(rec_date_norm) != 8 or not rec_date_norm.isdigit():
            return jsonify({"code": 1, "msg": "rec_date 格式错误，应为 YYYY-MM-DD"}), 400

        conn = get_db()
        try:
            c = conn.cursor()
            c.execute("SELECT name, weights_json, filters_json FROM strategies WHERE id=?",
                      (strategy_id,))
            row = c.fetchone()
            if not row:
                return jsonify({"code": 1, "msg": "策略不存在"}), 404
            strategy_name = row[0]
            weights = json.loads(row[1]) if row[1] else recommender.DEFAULT_WEIGHTS
            filters = json.loads(row[2]) if row[2] else {}

            c.execute('''SELECT DISTINCT date FROM daily_snapshot
                         WHERE date > ? ORDER BY date LIMIT ?''', (rec_date_norm, hold_days))
            future_dates = [r[0] for r in c.fetchall()]
            if not future_dates:
                return jsonify({"code": 1, "msg": f"{rec_date} 之后无交易日快照"}), 404

            c.execute('''SELECT symbol, name, close, pct_chg, volume, turnover, turnover_rate,
                                amplitude, pe, pb, mkt_cap, circ_mc, sector
                         FROM daily_snapshot WHERE date=?''', (rec_date_norm,))
            rows = c.fetchall()
            if not rows:
                return jsonify({"code": 1, "msg": f"无 {rec_date} 的快照数据"}), 404
            snapshot_rows = [dict(r) for r in rows]
            for sr in snapshot_rows:
                sr['price'] = sr.get('close')
                sr['turnover'] = sr.get('turnover') or 0

            if filters.get('mode') == 'catch_board':
                symbols = [sr['symbol'] for sr in snapshot_rows]
                history_map = recommender.load_catch_board_history(
                    conn, symbols, days=60, end_date=rec_date_norm)
                cb_top = int(filters.get('top_k', top_k) or top_k)
                recs_out, cb_skipped = recommender.score_catch_board(
                    snapshot_rows, history_map=history_map, top_n=cb_top)
                syms = [r['symbol'] for r in recs_out]
                actual_closes = {}
                if syms and future_dates:
                    BATCH = 200
                    for i in range(0, len(syms), BATCH):
                        batch = syms[i:i + BATCH]
                        placeholders = ",".join(["?"] * len(batch))
                        d_placeholders = ",".join(["?"] * len(future_dates))
                        c.execute(f'''SELECT symbol, date, close FROM daily_snapshot
                                      WHERE symbol IN ({placeholders})
                                        AND date IN ({d_placeholders})''',
                                  (*batch, *future_dates))
                        for sym, d, cl in c.fetchall():
                            actual_closes.setdefault(sym, {})[d] = cl
                rec_details = []
                per_day_pcts = {d: [] for d in future_dates}
                for r in recs_out:
                    base = r.get('price') or 0
                    actuals = []
                    for d in future_dates:
                        cl = actual_closes.get(r['symbol'], {}).get(d)
                        if cl is None or not base:
                            actuals.append({"date": d, "close": None, "pct": None, "hit": None})
                        else:
                            pct = (cl - base) / base * 100
                            actuals.append({"date": d, "close": cl,
                                            "pct": round(pct, 3), "hit": 1 if pct > 0 else 0})
                            per_day_pcts[d].append(pct)
                    rec_details.append({
                        "symbol": r['symbol'], "name": r.get('name'),
                        "score": r.get('score'), "base_price": base,
                        "factors": r.get('factors', {}), "actual": actuals,
                    })
                summary = []
                for idx, d in enumerate(future_dates):
                    pcts = per_day_pcts[d]
                    hits = [1 if p > 0 else 0 for p in pcts]
                    n = len(pcts)
                    if n == 0:
                        summary.append({"date": d, "hold_day": idx + 1, "n": 0, "n_hit": 0,
                                        "hit_rate": 0, "avg_pct": 0, "max_pct": 0,
                                        "min_pct": 0, "median_pct": 0, "cum_pct": 0})
                        continue
                    summary.append({
                        "date": d, "hold_day": idx + 1, "n": n, "n_hit": sum(hits),
                        "hit_rate": round(sum(hits) / n, 4),
                        "avg_pct": round(sum(pcts) / n, 3),
                        "max_pct": round(max(pcts), 3), "min_pct": round(min(pcts), 3),
                        "median_pct": round(statistics.median(pcts), 3),
                        "cum_pct": round(sum(pcts), 3),
                    })
                return jsonify({"code": 0, "msg": "ok", "data": {
                    "strategy_id": strategy_id, "strategy_name": strategy_name,
                    "rec_date": rec_date, "hold_days": hold_days, "top_k": top_k,
                    "trading_days": future_dates, "recommendations": rec_details,
                    "summary": summary, "debug": {"mode": "catch_board", **cb_skipped},
                }})

            min_pct = filters.get('min_pct', -100)
            max_pct = filters.get('max_pct', 100)
            pre_filtered = [sr for sr in snapshot_rows
                            if min_pct <= (sr.get('pct_chg') or 0) <= max_pct]

            sector_pcts_map, sector_counts_map = {}, {}
            for r in pre_filtered:
                sec = r.get('sector') or ''
                pct = r.get('pct_chg') or 0
                if sec:
                    sector_pcts_map[sec] = sector_pcts_map.get(sec, 0) + pct
                    sector_counts_map[sec] = sector_counts_map.get(sec, 0) + 1
            sector_map = {s: sector_pcts_map[s] / sector_counts_map[s]
                          for s in sector_pcts_map if sector_counts_map[s] > 0}

            scored, _skipped = recommender.score_universe(
                pre_filtered, sector_map=sector_map, weights=weights, top_n=top_k * 2)

            allow_limit_up = filters.get('allow_limit_up', True)
            min_turnover_score = filters.get('min_turnover_score', 0)
            min_amplitude = filters.get('min_amplitude', 0)
            limit_up_prediction = filters.get('limit_up_prediction', False)
            max_recs = filters.get('max_recommendations', top_k)

            filtered = []
            for r in scored:
                pct = r.get('pct_chg', 0)
                factors = r.get('factors', {})
                t_score = factors.get('turnover', 50)
                a_score = factors.get('amplitude', 50)

                if limit_up_prediction:
                    is_lu = pct >= 9.5
                    is_pot = 0 <= pct < 5 and t_score >= 89 and a_score >= 85
                    if is_lu and t_score >= 82:
                        filtered.append(r); continue
                    if is_pot:
                        filtered.append(r); continue
                    continue

                if pct < min_pct or pct > max_pct:
                    continue
                if not allow_limit_up:
                    sym = r.get('symbol', '')
                    is_gem = sym.startswith(('30', '68', '8', '4'))
                    limit_pct = 19.5 if is_gem else 9.8
                    if pct >= limit_pct:
                        continue
                if t_score < min_turnover_score:
                    continue
                if min_amplitude > 0 and a_score < min_amplitude:
                    continue
                filtered.append(r)
                if len(filtered) >= max_recs:
                    break

            recs_out = filtered[:top_k]
            syms = [r['symbol'] for r in recs_out]
            actual_closes = {}
            if syms and future_dates:
                BATCH = 200
                for i in range(0, len(syms), BATCH):
                    batch = syms[i:i + BATCH]
                    placeholders = ",".join(["?"] * len(batch))
                    d_placeholders = ",".join(["?"] * len(future_dates))
                    c.execute(f'''SELECT symbol, date, close FROM daily_snapshot
                                  WHERE symbol IN ({placeholders})
                                    AND date IN ({d_placeholders})''',
                              (*batch, *future_dates))
                    for sym, d, cl in c.fetchall():
                        actual_closes.setdefault(sym, {})[d] = cl

            rec_details = []
            for r in recs_out:
                sym = r['symbol']
                base_price = r.get('price') or r.get('close') or 0
                actual_list = []
                for d in future_dates:
                    cl = actual_closes.get(sym, {}).get(d)
                    pct_val = (cl - base_price) / base_price * 100 if (cl and base_price) else None
                    actual_list.append({
                        "date": _compact_date(d), "close": cl,
                        "pct": round(pct_val, 3) if pct_val is not None else None,
                        "hit": 1 if (pct_val is not None and pct_val > 0) else 0,
                    })
                rec_details.append({
                    "symbol": sym, "name": r.get('name', ''),
                    "score": round(r.get('score', 0), 3), "base_price": base_price,
                    "actual": actual_list,
                })

            summary = []
            for idx, d in enumerate(future_dates):
                pcts = [it['actual'][idx]['pct'] for it in rec_details
                        if it['actual'][idx]['pct'] is not None]
                hits = [it['actual'][idx]['hit'] for it in rec_details
                        if it['actual'][idx]['pct'] is not None]
                n = len(pcts)
                if n == 0:
                    summary.append({"date": _compact_date(d), "hold_day": idx + 1,
                                    "n": 0, "n_hit": 0, "hit_rate": 0,
                                    "avg_pct": 0, "max_pct": 0, "min_pct": 0,
                                    "median_pct": 0, "cum_pct": 0})
                    continue
                summary.append({
                    "date": _compact_date(d), "hold_day": idx + 1, "n": n, "n_hit": sum(hits),
                    "hit_rate": round(sum(hits) / n, 4),
                    "avg_pct": round(sum(pcts) / n, 3),
                    "max_pct": round(max(pcts), 3), "min_pct": round(min(pcts), 3),
                    "median_pct": round(statistics.median(pcts), 3),
                    "cum_pct": round(sum(pcts), 3),
                })

            result = {
                "strategy_id": strategy_id, "strategy_name": strategy_name,
                "rec_date": rec_date, "hold_days": hold_days, "top_k": top_k,
                "trading_days": future_dates, "recommendations": rec_details,
                "summary": summary, "weights": weights, "filters": filters,
            }
        finally:
            conn.close()
        return jsonify({"code": 0, "msg": "ok", "data": result})

    @rec_bp.route('/api/strategies/<int:strategy_id>/backtest-kline', methods=['POST'])
    def api_strategy_backtest_kline(strategy_id):
        """K 线版历史回测：基于 qfq_daily，可回溯到任意历史日期。

        Body: {rec_date, hold_days?, top_k?}
        """
        body = request.get_json(silent=True) or {}
        rec_date = body.get('rec_date')
        hold_days = int(body.get('hold_days', 1))
        top_k = int(body.get('top_k', 10))

        if not rec_date:
            return jsonify({"code": 1, "msg": "需要 rec_date 参数"}), 400
        rec_date_dash = _dash_date(rec_date)
        if len(rec_date_dash) != 10 or rec_date_dash[4] != '-' or rec_date_dash[7] != '-':
            return jsonify({"code": 1, "msg": "rec_date 格式错误，应为 YYYY-MM-DD"}), 400
        rec_date_compact = _compact_date(rec_date_dash)
        if hold_days < 1 or hold_days > 10:
            return jsonify({"code": 1, "msg": "hold_days 须在 1~10 之间"}), 400
        if top_k < 1 or top_k > 50:
            return jsonify({"code": 1, "msg": "top_k 须在 1~50 之间"}), 400

        conn = get_db()
        try:
            c = conn.cursor()
            c.execute("SELECT name, weights_json, filters_json FROM strategies WHERE id=?",
                      (strategy_id,))
            row = c.fetchone()
            if not row:
                return jsonify({"code": 1, "msg": "策略不存在"}), 404
            strategy_name = row[0]
            weights = json.loads(row[1]) if row[1] else recommender.DEFAULT_WEIGHTS
            filters = json.loads(row[2]) if row[2] else {}

            complete_dates = _qfq_complete_dates(c)
            future_dates = [d for d in complete_dates if d > rec_date_dash][:hold_days]
            if not future_dates:
                return jsonify({"code": 1,
                                "msg": f"{rec_date_dash} 之后无完整 qfq_daily 交易日"}), 404

            c.execute('''SELECT COUNT(*) FROM qfq_daily WHERE date=?''',
                      (rec_date_dash,))
            base_universe = c.fetchone()[0] or 0
            if base_universe < 1000:
                return jsonify({"code": 1,
                                "msg": f"{rec_date_dash} 不是完整 qfq_daily 交易日，只有 {base_universe} 条 K 线"}), 404
            coverage = []
            incomplete_dates = []
            for d in future_dates:
                c.execute("SELECT COUNT(*) FROM qfq_daily WHERE date=?", (d,))
                n_have = c.fetchone()[0] or 0
                ratio = (n_have / base_universe) if base_universe else 0
                is_incomplete = base_universe > 0 and ratio < 0.9
                coverage.append({"date": d, "n_have": n_have, "base": base_universe,
                                  "ratio": round(ratio, 4), "incomplete": is_incomplete})
                if is_incomplete:
                    incomplete_dates.append(d)

            c.execute('''SELECT symbol, open, high, low, close, volume, amount, pct_chg, adj_factor
                         FROM qfq_daily WHERE date=?''', (rec_date_dash,))
            rows = c.fetchall()
            if not rows:
                return jsonify({"code": 1, "msg": f"无 {rec_date} 的 K 线数据"}), 404

            syms_in_view = [r[0] for r in rows]
            name_map = {}
            if syms_in_view:
                ph = ",".join(["?"] * len(syms_in_view))
                c.execute(f"SELECT symbol, name FROM stock_names WHERE symbol IN ({ph})",
                          syms_in_view)
                for sym, nm in c.fetchall():
                    name_map[sym] = nm

            hist_dates = [d for d in complete_dates if d <= rec_date_dash][-21:]
            raw = []
            if syms_in_view and hist_dates:
                BATCH = 500
                dph = ",".join(["?"] * len(hist_dates))
                for i in range(0, len(syms_in_view), BATCH):
                    batch = syms_in_view[i:i + BATCH]
                    sph = ",".join(["?"] * len(batch))
                    c.execute(f'''SELECT symbol, date, close, volume
                                  FROM qfq_daily
                                  WHERE symbol IN ({sph}) AND date IN ({dph})
                                  ORDER BY symbol, date''',
                              (*batch, *hist_dates))
                    raw.extend(c.fetchall())
            hist_map = {}
            for sym, d, cl, vol in raw:
                hist_map.setdefault(sym, []).append((d, cl, vol))
            for sym in hist_map:
                hist_map[sym].sort(key=lambda x: x[0])

            snapshot_rows = []
            for sym, o, h, l, cl, vol, amt, pct, adj in rows:
                hist = hist_map.get(sym, [])
                vol_recent = [v for (_, _, v) in hist[:-1]][-20:]
                vol_avg = (sum(vol_recent) / len(vol_recent)) if vol_recent else 0
                vol_ratio = (vol / vol_avg) if vol_avg > 0 else None
                prev_close = hist[-2][1] if len(hist) >= 2 else None
                amplitude = ((h - l) / prev_close * 100) if (prev_close and prev_close > 0) else 0
                if pct is None and prev_close and prev_close > 0:
                    pct = (cl - prev_close) / prev_close * 100
                elif pct is None:
                    pct = 0
                snapshot_rows.append({
                    "symbol": sym, "name": name_map.get(sym, sym),
                    "price": cl, "pct_chg": pct,
                    "vol_ratio": vol_ratio, "turnover_rate": None,
                    "amplitude": amplitude,
                    "pe": None, "pb": None, "mkt_cap": None, "circ_mc": None, "sector": None,
                })

            scored, _skipped = recommender.score_universe(
                snapshot_rows, sector_map=None,
                history_map={k: [cl for (_, cl, _) in v[-21:]] for k, v in hist_map.items()},
                weights=weights, top_n=top_k * 2,
            )

            allow_limit_up = filters.get('allow_limit_up', True)
            limit_up_prediction = filters.get('limit_up_prediction', False)
            filtered = []
            for r in scored:
                pct = r.get("pct_chg", 0)
                if limit_up_prediction:
                    pass
                sym = r.get("symbol", "")
                is_gem = sym.startswith(("30", "68", "8", "4"))
                limit_pct = 19.5 if is_gem else 9.8
                if not allow_limit_up and pct >= limit_pct:
                    continue
                filtered.append(r)
                if len(filtered) >= top_k:
                    break
            recs_out = filtered[:top_k]

            syms = [r['symbol'] for r in recs_out]
            actual_closes = {}
            if syms and future_dates:
                BATCH = 200
                for i in range(0, len(syms), BATCH):
                    batch = syms[i:i + BATCH]
                    ph = ",".join(["?"] * len(batch))
                    dph = ",".join(["?"] * len(future_dates))
                    c.execute(f'''SELECT symbol, date, close FROM qfq_daily
                                  WHERE symbol IN ({ph}) AND date IN ({dph})''',
                              (*batch, *future_dates))
                    for sym, d, cl in c.fetchall():
                        actual_closes.setdefault(sym, {})[d] = cl

            rec_details = []
            for r in recs_out:
                sym = r['symbol']
                base_price = r.get("price") or 0
                actual_list = []
                for d in future_dates:
                    cl = actual_closes.get(sym, {}).get(d)
                    pct_val = (cl - base_price) / base_price * 100 if (cl and base_price) else None
                    actual_list.append({
                        "date": _compact_date(d), "close": cl,
                        "pct": round(pct_val, 3) if pct_val is not None else None,
                        "hit": 1 if (pct_val is not None and pct_val > 0) else 0,
                    })
                rec_details.append({
                    "symbol": sym, "name": r.get("name", ""),
                    "score": round(r.get("score", 0), 3), "base_price": base_price,
                    "actual": actual_list,
                })

            summary = []
            for idx, d in enumerate(future_dates):
                pcts = [it['actual'][idx]['pct'] for it in rec_details
                        if it['actual'][idx]['pct'] is not None]
                hits = [it['actual'][idx]['hit'] for it in rec_details
                        if it['actual'][idx]['pct'] is not None]
                n = len(pcts)
                if n == 0:
                    summary.append({"date": _compact_date(d), "hold_day": idx + 1,
                                    "n": 0, "n_hit": 0, "hit_rate": 0,
                                    "avg_pct": 0, "max_pct": 0, "min_pct": 0,
                                    "median_pct": 0, "cum_pct": 0})
                    continue
                summary.append({
                    "date": _compact_date(d), "hold_day": idx + 1, "n": n, "n_hit": sum(hits),
                    "hit_rate": round(sum(hits) / n, 4),
                    "avg_pct": round(sum(pcts) / n, 3),
                    "max_pct": round(max(pcts), 3), "min_pct": round(min(pcts), 3),
                    "median_pct": round(statistics.median(pcts), 3),
                    "cum_pct": round(sum(pcts), 3),
                })

            result = {
                "strategy_id": strategy_id, "strategy_name": strategy_name,
                "mode": "kline", "rec_date": rec_date_compact,
                "hold_days": hold_days, "top_k": top_k,
                "trading_days": [_compact_date(d) for d in future_dates], "recommendations": rec_details,
                "summary": summary, "weights": weights, "filters": filters,
                "data_source": "qfq_daily（前复权 K 线，~5200 个交易日）",
                "coverage": [{**item, "date": _compact_date(item["date"])} for item in coverage],
                "incomplete_dates": [_compact_date(d) for d in incomplete_dates],
            }
        finally:
            conn.close()
        return jsonify({"code": 0, "msg": "ok", "data": result})

    # ── 全局模拟账户 ──────────────────────────────────────

    @rec_bp.route('/api/sim/summary')
    def api_sim_summary():
        """全局模拟账户概况：现金、持仓、收益曲线、最近交易。"""
        days = int(request.args.get('days', 60))
        limit = int(request.args.get('trades', 30))
        conn = get_db()
        try:
            data = sim.get_summary(conn, equity_days=days, trade_limit=limit)
        finally:
            conn.close()
        return jsonify({"code": 0, "msg": "ok", "data": data})

    @rec_bp.route('/api/sim/reset', methods=['POST'])
    def api_sim_reset():
        """重置全局模拟账户。Body: {init_cash?, top_k?}"""
        body = request.get_json(silent=True) or {}
        conn = get_db()
        try:
            acc = sim.reset_account(conn,
                                    init_cash=body.get('init_cash'),
                                    top_k=body.get('top_k'))
        finally:
            conn.close()
        return jsonify({"code": 0, "msg": "ok", "data": acc})

    return rec_bp
