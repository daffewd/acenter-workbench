#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""模拟实盘路由 /api/paper/*

  GET  /api/paper/summary           账户概况 + 持仓 + 净值 + 交易 + 统计
  POST /api/paper/order             手工下单（buy/sell）
  POST /api/paper/reset             重置账户
  POST /api/paper/sync_qmt          一键同步指定订单到 QMT 实盘
  GET  /api/paper/trades            交易记录（分页）
"""
from __future__ import annotations
from flask import Blueprint, jsonify, request

import core.paper as paper
import core.paper_strategy as paper_strategy
import core.data_service as ds


def create_paper_blueprint(deps: dict) -> Blueprint:
    """构造模拟实盘蓝图。

    deps: {"get_db": ..., "qmt_client": ...}
    """
    get_db = deps["get_db"]
    qmt_client = deps.get("qmt_client")

    bp = Blueprint("paper", __name__)

    def _build_price_lookup(conn):
        """从持仓表拉所有 symbol，用新浪行情实时估值。"""
        c = conn.cursor()
        c.execute("SELECT symbol FROM paper_positions")
        syms = [r[0] for r in c.fetchall()]
        if not syms:
            return lambda s: None
        quotes = ds.fetch_sina_quotes(syms)
        return lambda s: (quotes.get(s, {}).get("price") if quotes else None)

    # ─────────────────────────────────────────────
    # 概况
    # ─────────────────────────────────────────────
    @bp.route("/api/paper/summary")
    def api_summary():
        conn = get_db()
        try:
            price_lookup = _build_price_lookup(conn)
            data = paper.get_summary(conn, price_lookup=price_lookup)
            return jsonify({"code": 0, "msg": "ok", "data": data})
        finally:
            conn.close()

    # ─────────────────────────────────────────────
    # 下单
    # ─────────────────────────────────────────────
    @bp.route("/api/paper/order", methods=["POST"])
    def api_order():
        req = request.get_json(silent=True) or {}
        symbol = (req.get("symbol") or "").strip()
        name = (req.get("name") or "").strip()
        side = req.get("side")
        price = float(req.get("price") or 0)
        quantity = int(req.get("quantity") or 0)
        trade_date = req.get("trade_date")

        if not symbol:
            return jsonify({"code": 1, "msg": "请填写股票代码"}), 400
        if side not in ("buy", "sell"):
            return jsonify({"code": 1, "msg": "方向必须是 buy/sell"}), 400
        if price <= 0:
            return jsonify({"code": 1, "msg": "价格必须 > 0"}), 400
        if quantity <= 0 or quantity % 100 != 0:
            return jsonify({"code": 1, "msg": "数量必须为 100 的正整数倍"}), 400

        # 名称兜底
        if not name:
            conn = get_db()
            try:
                c = conn.cursor()
                c.execute("SELECT name FROM stock_names WHERE symbol=?", (symbol,))
                row = c.fetchone()
                if row:
                    name = row[0]
                else:
                    name = symbol
            finally:
                conn.close()

        conn = get_db()
        try:
            result = paper.place_order(conn, symbol, name, side, price, quantity, trade_date)
            if not result.get("ok"):
                return jsonify({"code": 1, "msg": result.get("msg", "下单失败")}), 400
            return jsonify({"code": 0, "msg": "ok", "data": result})
        finally:
            conn.close()

    # ─────────────────────────────────────────────
    # 重置账户
    # ─────────────────────────────────────────────
    @bp.route("/api/paper/reset", methods=["POST"])
    def api_reset():
        req = request.get_json(silent=True) or {}
        init_cash = req.get("init_cash")
        if init_cash is not None:
            try:
                init_cash = float(init_cash)
                if init_cash <= 0:
                    raise ValueError()
            except (ValueError, TypeError):
                return jsonify({"code": 1, "msg": "init_cash 必须为正数"}), 400
        conn = get_db()
        try:
            acc = paper.reset_account(conn, init_cash)
            return jsonify({"code": 0, "msg": "ok", "data": acc})
        finally:
            conn.close()

    # ─────────────────────────────────────────────
    # 交易记录（分页）
    # ─────────────────────────────────────────────
    @bp.route("/api/paper/trades")
    def api_trades():
        limit = min(int(request.args.get("limit", 100)), 1000)
        offset = max(int(request.args.get("offset", 0)), 0)
        conn = get_db()
        try:
            c = conn.cursor()
            c.execute(
                "SELECT id, trade_date, action, symbol, name, price, qty, amount, fee, pnl, pnl_pct, "
                "       cash_after, synced, qmt_order_id, created_at "
                "FROM paper_trades ORDER BY id DESC LIMIT ? OFFSET ?",
                (limit, offset),
            )
            rows = []
            for r in c.fetchall():
                rows.append({
                    "id": r[0], "date": r[1], "action": r[2], "symbol": r[3], "name": r[4],
                    "price": r[5], "qty": r[6], "amount": round(r[7], 2), "fee": r[8],
                    "pnl": round(r[9], 2) if r[9] is not None else None,
                    "pnl_pct": round(r[10], 3) if r[10] is not None else None,
                    "cash_after": round(r[11] or 0, 2),
                    "synced": bool(r[12]), "qmt_order_id": r[13],
                    "created_at": r[14],
                })
            c.execute("SELECT COUNT(*) FROM paper_trades")
            total = c.fetchone()[0]
            return jsonify({"code": 0, "msg": "ok",
                            "data": {"trades": rows, "total": total,
                                     "limit": limit, "offset": offset}})
        finally:
            conn.close()

    # ─────────────────────────────────────────────
    # 一键同步到 QMT 实盘
    # ─────────────────────────────────────────────
    @bp.route("/api/paper/sync_qmt", methods=["POST"])
    def api_sync_qmt():
        """把选中的模拟单同步到 QMT 实盘。

        Body: {trade_ids: [1,2,3], confirm: true}
        """
        if not qmt_client:
            return jsonify({"code": 1, "msg": "QMT 客户端未配置"}), 500

        req = request.get_json(silent=True) or {}
        trade_ids = req.get("trade_ids") or []
        confirm = bool(req.get("confirm"))
        if not trade_ids:
            return jsonify({"code": 1, "msg": "未指定要同步的订单"}), 400
        if not confirm:
            return jsonify({"code": 1, "msg": "请勾选确认再同步实盘"}), 400

        # 检查 QMT 交易通道
        try:
            status = qmt_client.status()
        except Exception as e:
            return jsonify({"code": 1, "msg": f"QMT 状态查询失败: {e}"}), 500
        if not status.get("connected"):
            return jsonify({"code": 1, "msg": "QMT 交易通道未连接，请先连接"}), 400

        conn = get_db()
        results = []
        try:
            c = conn.cursor()
            for tid in trade_ids:
                c.execute(
                    "SELECT id, action, symbol, name, price, qty, synced FROM paper_trades WHERE id=?",
                    (tid,),
                )
                r = c.fetchone()
                if not r:
                    results.append({"trade_id": tid, "ok": False, "msg": "订单不存在"})
                    continue
                _id, action, symbol, name, price, qty, synced = r
                if synced:
                    results.append({"trade_id": tid, "ok": False, "msg": "已同步，不能重复"})
                    continue
                # 调用 QMT 下单（qmt_gateway 接收 "buy"/"sell" 字符串）
                try:
                    order_res = qmt_client.place_order(
                        symbol=symbol, side=action, price=price,
                        quantity=qty, order_type="limit",
                    )
                    qmt_order_id = (order_res or {}).get("order_id") or ""
                    paper.mark_synced(conn, tid, qmt_order_id)
                    results.append({
                        "trade_id": tid, "ok": True, "qmt_order_id": qmt_order_id,
                        "msg": "已同步",
                    })
                except Exception as e:
                    results.append({"trade_id": tid, "ok": False, "msg": f"QMT 下单失败: {e}"})
            conn.commit()
            n_ok = sum(1 for r in results if r["ok"])
            return jsonify({
                "code": 0, "msg": f"同步完成：成功 {n_ok} / {len(trade_ids)}",
                "data": {"results": results, "n_ok": n_ok, "n_total": len(trade_ids)},
            })
        finally:
            conn.close()

    # ─────────────────────────────────────────────
    # 策略对比
    # ─────────────────────────────────────────────
    @bp.route("/api/paper/strategies")
    def api_strategies_list():
        """列出可用的简单策略。"""
        return jsonify({"code": 0, "msg": "ok",
                        "data": paper_strategy.list_strategies()})

    @bp.route("/api/paper/run_strategy", methods=["POST"])
    def api_run_strategy():
        """把指定策略跑到 paper 账户（会先重置），保存结果用于对比。

        Body: {
          strategy_id: "double_ma_rsi" | "boll_breakout",
          params: {...},                    # 可选，缺省用策略默认值
          universe: [["600519","贵州茅台"], ...],  # 可选，缺省用 DEFAULT_UNIVERSE
          start_date: "2023-01-01",
          end_date: "2025-12-31",
          init_cash: 1000000,
          buy_ratio: 0.25
        }
        """
        req = request.get_json(silent=True) or {}
        strategy_id = req.get("strategy_id")
        if not strategy_id:
            return jsonify({"code": 1, "msg": "请指定 strategy_id"}), 400

        # 用策略默认参数填充未指定的参数
        strategies = {s['id']: s for s in paper_strategy.list_strategies()}
        if strategy_id not in strategies:
            return jsonify({"code": 1, "msg": f"未知策略: {strategy_id}"}), 400
        default_params = {k: v['default'] for k, v in strategies[strategy_id]['params'].items()}
        params = {**default_params, **(req.get("params") or {})}

        universe = req.get("universe")
        if not universe:
            universe = [list(x) for x in paper_strategy.DEFAULT_UNIVERSE]
        else:
            # 兼容前端传 list of [sym, name] 或 list of {symbol, name}
            universe = [[u[0], u[1]] if isinstance(u, (list, tuple)) else [u['symbol'], u['name']]
                        for u in universe]

        start_date = req.get("start_date") or "2023-01-01"
        end_date = req.get("end_date") or "2025-12-31"
        init_cash = float(req.get("init_cash") or 1_000_000)
        buy_ratio = float(req.get("buy_ratio") or 0.25)

        conn = get_db()
        try:
            run_result = paper_strategy.run_strategy(
                conn, strategy_id, params, universe,
                start_date, end_date, init_cash, buy_ratio,
            )
            if not run_result.get("ok"):
                return jsonify({"code": 1, "msg": run_result.get("msg", "回测失败")}), 400
            # 保存到 paper_strategy_runs
            run_id = paper_strategy.save_run(conn, run_result)
            # 返回精简结果（equity 和 trades 在 summary 里）
            summary = run_result['summary']
            return jsonify({
                "code": 0, "msg": "ok",
                "data": {
                    "run_id": run_id,
                    "strategy_id": strategy_id,
                    "strategy_name": run_result['strategy_name'],
                    "params": params,
                    "start_date": start_date, "end_date": end_date,
                    "init_cash": init_cash,
                    "final_value": summary['account']['total_value'],
                    "return_pct": summary['account']['return_pct'],
                    "max_drawdown": summary['stats']['max_drawdown'],
                    "sharpe": run_result['sharpe'],
                    "win_rate": summary['stats']['win_rate'],
                    "n_trades": summary['stats']['n_trades'],
                    "n_buys": run_result['n_buys'],
                    "n_sells": run_result['n_sells'],
                    "equity": summary['equity'],
                },
            })
        finally:
            conn.close()

    @bp.route("/api/paper/runs")
    def api_runs_list():
        """历史策略回测列表。"""
        limit = min(int(request.args.get("limit", 30)), 100)
        conn = get_db()
        try:
            rows = paper_strategy.list_runs(conn, limit)
            return jsonify({"code": 0, "msg": "ok", "data": rows})
        finally:
            conn.close()

    @bp.route("/api/paper/run/<int:run_id>/equity")
    def api_run_equity(run_id):
        """取某次回测的净值曲线（供对比图叠加）。"""
        conn = get_db()
        try:
            equity = paper_strategy.get_run_equity(conn, run_id)
            if equity is None:
                return jsonify({"code": 1, "msg": "记录不存在"}), 404
            return jsonify({"code": 0, "msg": "ok", "data": equity})
        finally:
            conn.close()

    @bp.route("/api/paper/compare")
    def api_compare():
        """对比多次回测结果：?ids=1,2,3 返回每个 run 的统计 + 净值曲线。"""
        ids_str = request.args.get("ids") or ""
        ids = [int(x) for x in ids_str.split(",") if x.strip().isdigit()]
        if not ids:
            return jsonify({"code": 1, "msg": "请指定 ids"}), 400
        if len(ids) > 6:
            return jsonify({"code": 1, "msg": "最多对比 6 条"}), 400
        conn = get_db()
        try:
            c = conn.cursor()
            results = []
            for rid in ids:
                c.execute('''
                    SELECT id, strategy_id, strategy_name, params_json, start_date, end_date,
                           init_cash, final_value, return_pct, max_drawdown, sharpe,
                           win_rate, n_trades, n_buys, n_sells, equity_json
                    FROM paper_strategy_runs WHERE id=?
                ''', (rid,))
                r = c.fetchone()
                if not r:
                    continue
                import json as _json
                equity = _json.loads(r[15]) if r[15] else []
                results.append({
                    "run_id": r[0], "strategy_id": r[1], "strategy_name": r[2],
                    "params": _json.loads(r[3]) if r[3] else {},
                    "start_date": r[4], "end_date": r[5],
                    "init_cash": r[6],
                    "final_value": round(r[7] or 0, 2),
                    "return_pct": round(r[8] or 0, 3),
                    "max_drawdown": round(r[9] or 0, 3),
                    "sharpe": round(r[10] or 0, 3),
                    "win_rate": round(r[11] or 0, 4),
                    "n_trades": r[12], "n_buys": r[13], "n_sells": r[14],
                    "equity": equity,
                })
            return jsonify({"code": 0, "msg": "ok", "data": results})
        finally:
            conn.close()

    @bp.route("/api/paper/run/<int:run_id>/detail")
    def api_run_detail(run_id):
        """取某次回测的明细：交易记录、持仓、净值，用于点击历史记录时联动下方表格。"""
        conn = get_db()
        try:
            detail = paper_strategy.get_run_detail(conn, run_id)
            if detail is None:
                return jsonify({"code": 1, "msg": "记录不存在"}), 404
            return jsonify({"code": 0, "msg": "ok", "data": detail})
        finally:
            conn.close()

    return bp
