"""回测路由：

- POST /api/backtest/screener — 条件选股回测（东财式）
- POST /api/backtest/timing   — 单标的择时回测（思路2 简化版，未接 Backtrader）
- GET  /api/backtest/fields   — 返回可用字段、运算符、策略列表（前端构造表单用）
- POST /api/backtest/strategy — 策略回测（支持 t+1 / n_days / signal 三种持仓模式，结果持久化）
- GET  /api/backtest/history  — 历史回测列表
- GET  /api/backtest/run/<id> — 查看某次回测详情
"""
from __future__ import annotations
import json
from flask import Blueprint, jsonify, request

from core.backtest_screener import (
    ALLOWED_FIELDS, ALLOWED_OPS, preview_screener, run_screener_backtest,
)
from core.backtest_timing import STRATEGIES, run_timing_backtest
from core.performance import summarize_equity
import core.sim as sim


def create_backtest_blueprint(deps: dict) -> Blueprint:
    """构造回测蓝图。

    Args:
        deps: ``{"get_db": ..., "get_kline": ...}``.

    Returns:
        Flask Blueprint 实例。

    Raises:
        KeyError: deps 缺少必要键。
    """
    get_db = deps["get_db"]
    get_kline = deps["get_kline"]

    bp = Blueprint("backtest", __name__)

    @bp.route("/api/backtest/fields")
    def api_fields():
        """返回可选字段、运算符、策略名（供前端构造表单）。"""
        return jsonify({
            "code": 0,
            "fields": sorted(ALLOWED_FIELDS),
            "ops": sorted(ALLOWED_OPS),
            "strategies": sorted(STRATEGIES.keys()),
        })

    @bp.route("/api/backtest/screener/preview", methods=["POST"])
    def api_screener_preview():
        """预览条件在某一交易日的命中数量与样例。

        请求体：``{"conditions":[...], "date": "YYYY-MM-DD"|null,
                  "sort_field":"mkt_cap", "sort_desc":true, "top_n":10}``
        """
        data = request.get_json(silent=True) or {}
        try:
            res = preview_screener(
                get_db=get_db,
                conditions=data.get("conditions", []),
                date=data.get("date") or None,
                sort_field=data.get("sort_field"),
                sort_desc=bool(data.get("sort_desc", True)),
                top_n=int(data.get("top_n", 10)),
            )
            return jsonify({"code": 0, "msg": "ok", **res})
        except ValueError as e:
            return jsonify({"code": 1, "msg": str(e)}), 400
        except Exception as e:
            return jsonify({"code": 2, "msg": f"内部错误: {e}"}), 500

    @bp.route("/api/backtest/screener", methods=["POST"])
    def api_screener():
        """条件选股回测。

        请求体：
            ``{"conditions": [...], "start": "...", "end": "...",
              "rebalance_days": 5, "hold_days": 5, "top_n": 10,
              "sort_field": "mkt_cap", "sort_desc": true}``
        """
        data = request.get_json(silent=True) or {}
        try:
            res = run_screener_backtest(
                get_db=get_db,
                conditions=data.get("conditions", []),
                start=data.get("start", ""),
                end=data.get("end", ""),
                rebalance_days=int(data.get("rebalance_days", 5)),
                hold_days=int(data.get("hold_days", 5)),
                top_n=int(data.get("top_n", 10)),
                sort_field=data.get("sort_field"),
                sort_desc=bool(data.get("sort_desc", True)),
                cost_model=data.get("cost_model"),
            )
            return jsonify({"code": 0, "msg": "ok", **res})
        except ValueError as e:
            return jsonify({"code": 1, "msg": str(e)}), 400
        except Exception as e:
            return jsonify({"code": 2, "msg": f"内部错误: {e}"}), 500

    @bp.route("/api/backtest/timing", methods=["POST"])
    def api_timing():
        """单标的择时回测。

        请求体：``{"symbol": "600519", "strategy": "double_ma",
                  "params": {"fast": 10, "slow": 30}, "days": 500}``。
        """
        data = request.get_json(silent=True) or {}
        try:
            res = run_timing_backtest(
                get_kline=get_kline,
                symbol=data.get("symbol", ""),
                strategy=data.get("strategy", "double_ma"),
                params=data.get("params") or {},
                days=int(data.get("days", 500)),
                cost_model=data.get("cost_model"),
            )
            return jsonify({"code": 0, "msg": "ok", **res})
        except ValueError as e:
            return jsonify({"code": 1, "msg": str(e)}), 400
        except Exception as e:
            return jsonify({"code": 2, "msg": f"内部错误: {e}"}), 500

    # ─────────────────────────────────────────────
    # 策略回测（支持 t+1 / n_days / signal 三种持仓模式）
    # ─────────────────────────────────────────────
    @bp.route("/api/backtest/strategy", methods=["POST"])
    def api_strategy_backtest():
        """策略历史回测，结果持久化到 backtest_runs。

        请求体：
            ``{"strategy_id": 1, "start_date": "2024-01-01", "end_date": "2024-12-31",
              "hold_mode": "t+1" | "n_days" | "signal",
              "hold_days": 5,  # hold_mode=n_days 时生效
              "init_cash": 100000, "top_k": 5}``
        """
        data = request.get_json(silent=True) or {}
        strategy_id = int(data.get("strategy_id") or 0)
        start_date = data.get("start_date") or ""
        end_date = data.get("end_date") or ""
        hold_mode = data.get("hold_mode") or "t+1"
        hold_days = int(data.get("hold_days") or 5)
        init_cash = float(data.get("init_cash") or 100000)
        top_k = int(data.get("top_k") or 5)

        if strategy_id <= 0:
            return jsonify({"code": 1, "msg": "strategy_id 必须为正整数"}), 400
        if hold_mode not in ("t+1", "n_days", "signal"):
            return jsonify({"code": 1, "msg": "hold_mode 必须是 t+1/n_days/signal"}), 400
        if not start_date or not end_date:
            return jsonify({"code": 1, "msg": "需要 start_date / end_date"}), 400

        conn = get_db()
        try:
            # 跑回测（复用 sim.backtest_strategy，内部用临时负 ID 隔离）
            result = sim.backtest_strategy(conn, strategy_id, start_date, end_date)
            if not result.get("ok"):
                return jsonify({"code": 1, "msg": result.get("msg", "回测失败")}), 400

            summary = result.get("summary", {})
            acc = summary.get("account", {})
            stats = summary.get("stats", {})
            equity = summary.get("equity", [])
            trades = summary.get("trades", [])

            # 计算最大回撤
            max_dd = 0.0
            peak = 0
            for e in equity:
                v = e.get("total_value", 0)
                if v > peak:
                    peak = v
                if peak > 0:
                    dd = (peak - v) / peak * 100
                    if dd > max_dd:
                        max_dd = dd

            return_pct = acc.get("return_pct", 0)
            n_trades = stats.get("n_trades", 0)
            win_rate = stats.get("win_rate", 0)
            final_value = acc.get("total_value", init_cash)
            perf = summarize_equity(equity, value_key="total_value")

            # 持久化到 backtest_runs
            c = conn.cursor()
            c.execute('''
                INSERT INTO backtest_runs
                (strategy_id, start_date, end_date, hold_mode, hold_days,
                 init_cash, final_value, return_pct, max_drawdown, win_rate, n_trades,
                 equity_json, trades_json)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            ''', (
                strategy_id, start_date, end_date, hold_mode, hold_days,
                init_cash, final_value, return_pct, max_dd, win_rate, n_trades,
                json.dumps(equity, ensure_ascii=False),
                json.dumps(trades, ensure_ascii=False),
            ))
            run_id = c.lastrowid
            conn.commit()

            return jsonify({
                "code": 0, "msg": "ok",
                "data": {
                    "run_id": run_id, "strategy_id": strategy_id,
                    "start_date": start_date, "end_date": end_date,
                    "hold_mode": hold_mode, "hold_days": hold_days,
                    "init_cash": init_cash, "final_value": final_value,
                    "return_pct": return_pct, "max_drawdown": round(max_dd, 3),
                    "win_rate": win_rate, "n_trades": n_trades,
                    "equity": equity, "trades": trades, "metrics": perf,
                },
            })
        finally:
            conn.close()

    @bp.route("/api/backtest/history")
    def api_history():
        """历史回测列表。"""
        limit = min(int(request.args.get("limit", 50)), 200)
        conn = get_db()
        try:
            c = conn.cursor()
            c.execute('''
                SELECT id, strategy_id, run_at, start_date, end_date, hold_mode, hold_days,
                       init_cash, final_value, return_pct, max_drawdown, win_rate, n_trades
                FROM backtest_runs ORDER BY id DESC LIMIT ?
            ''', (limit,))
            rows = []
            for r in c.fetchall():
                rows.append({
                    "id": r[0], "strategy_id": r[1], "run_at": r[2],
                    "start_date": r[3], "end_date": r[4],
                    "hold_mode": r[5], "hold_days": r[6],
                    "init_cash": r[7], "final_value": round(r[8] or 0, 2),
                    "return_pct": round(r[9] or 0, 3),
                    "max_drawdown": round(r[10] or 0, 3),
                    "win_rate": round(r[11] or 0, 4),
                    "n_trades": r[12],
                })
            return jsonify({"code": 0, "msg": "ok", "data": rows})
        finally:
            conn.close()

    @bp.route("/api/backtest/run/<int:run_id>")
    def api_run_detail(run_id):
        """查看某次回测详情。"""
        conn = get_db()
        try:
            c = conn.cursor()
            c.execute(
                "SELECT id, strategy_id, run_at, start_date, end_date, hold_mode, hold_days, "
                "init_cash, final_value, return_pct, max_drawdown, win_rate, n_trades, "
                "equity_json, trades_json FROM backtest_runs WHERE id=?",
                (run_id,),
            )
            r = c.fetchone()
            if not r:
                return jsonify({"code": 1, "msg": "回测记录不存在"}), 404
            equity = json.loads(r[13]) if r[13] else []
            trades = json.loads(r[14]) if r[14] else []
            return jsonify({
                "code": 0, "msg": "ok",
                "data": {
                    "id": r[0], "strategy_id": r[1], "run_at": r[2],
                    "start_date": r[3], "end_date": r[4],
                    "hold_mode": r[5], "hold_days": r[6],
                    "init_cash": r[7], "final_value": round(r[8] or 0, 2),
                    "return_pct": round(r[9] or 0, 3),
                    "max_drawdown": round(r[10] or 0, 3),
                    "win_rate": round(r[11] or 0, 4),
                    "n_trades": r[12],
                    "equity": equity, "trades": trades,
                    "metrics": summarize_equity(equity, value_key="total_value"),
                },
            })
        finally:
            conn.close()

    return bp
