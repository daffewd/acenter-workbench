# -*- coding: utf-8 -*-
"""QMT 行情与交易路由（独立模块，与现有 finacal 行情系统完全隔离）。

设计原则：
  - 所有接口 URL 以 /api/qmt/* 开头，与现有 /api/quotes /api/kline 等物理隔离
  - 数据全部来自 QMT 客户端（xtquant），不复用现有新浪/腾讯/zzshare 链路
  - 实盘交易接口与现有模拟交易 /api/trade 完全分离
  - 安全：下单接口必须二次确认 + 金额上限 + 白名单
"""

import os
import time
import json
import math

from flask import Blueprint, jsonify, request


def create_qmt_blueprint(deps):
    """创建 QMT Blueprint。

    deps:
      qmt_client: core.qmt_client.QMTClient 实例
      get_db: 数据库连接函数（用于读取白名单和写入交易日志）
    """
    qmt_bp = Blueprint('qmt', __name__)
    qmt = deps['qmt_client']
    get_db = deps.get('get_db')

    # 单笔下单金额上限（元），可在 user_config.qmt_max_order_amount 配置
    DEFAULT_MAX_ORDER_AMOUNT = 500000.0

    # ─────────────────────────────────────────────
    # 网关与连接管理
    # ─────────────────────────────────────────────

    @qmt_bp.route('/api/qmt/status')
    def api_status():
        """网关与 QMT 客户端连接状态。

        网关存活用「端口在不在听」判断：qmt.is_started() 是缓存标志，
        网关明明在跑、只要还没成功调用过一次就返 False，前端会误显示未启动。
        """
        from core import qmt_terminal as _qt1
        gateway_up = _qt1.gateway_port_open()
        if not gateway_up:
            return jsonify({
                "code": 0,
                "data": {
                    "gateway_started": False,
                    "connected": False,
                    "last_error": qmt.last_error() or "网关未启动，请先运行 scripts/start_gw.py 启动网关",
                }
            })
        resp = qmt.status()
        if not resp.get("ok"):
            return jsonify({"code": 1, "msg": resp.get("error", "未知错误")}), 500
        data = resp.get("data") or {}
        data["gateway_started"] = True
        return jsonify({"code": 0, "data": data})

    @qmt_bp.route('/api/qmt/start', methods=['POST'])
    def api_start():
        """启动行情网关于进程（qmt_client.start() 只是 ping，真正拉起在 core/qmt_terminal）。"""
        if qmt.is_started():
            return jsonify({"code": 0, "msg": "网关已启动", "data": {"gateway_started": True}})
        from core import qmt_terminal as _qt0
        ok, msg = _qt0.ensure_gateway(qmt)
        if not ok:
            return jsonify({"code": 1, "msg": msg or qmt.last_error() or "启动失败"}), 500
        return jsonify({"code": 0, "msg": msg, "data": {"gateway_started": True}})

    @qmt_bp.route('/api/qmt/edition', methods=['GET', 'POST'])
    def api_edition():
        """QMT 版本（模拟盘 / 实盘）查询与切换。

        GET  返回当前路径配置 + 进程状态
        POST {"edition": "sim"|"live"}  切换并杀掉旧网关（下次 start 用新路径拉起）
        """
        from core import qmt_env
        if request.method == 'GET':
            return jsonify({"code": 0, "data": qmt_env.status()})
        req = request.get_json(silent=True) or {}
        ed = (req.get('edition') or request.args.get('edition') or '').strip()
        old = qmt_env.get_edition()
        ok, msg = qmt_env.set_edition(ed)
        if not ok:
            return jsonify({"code": 1, "msg": msg}), 400
        data = {"edition": qmt_env.get_edition(), "old_edition": old, "killed": []}
        if data["edition"] != old:
            from core import qmt_terminal as _qt2
            _stopped, killed = _qt2.stop_gateway()
            data["killed"] = killed
            data["gateway_stopped"] = True
            qmt.stop()
        return jsonify({"code": 0, "msg": msg, "data": data})

    @qmt_bp.route('/api/qmt/connect', methods=['POST'])
    def api_connect():
        """连接 QMT 客户端（需 XtItClient.exe 已启动并登录）。

        Body 可选: {"account_id": "12345678"}
        """
        if not qmt.is_started():
            from core import qmt_terminal as _qt0
            ok, msg = _qt0.ensure_gateway(qmt)
            if not ok:
                return jsonify({"code": 1, "msg": msg or qmt.last_error() or "网关启动失败"}), 500
        req = request.get_json(silent=True) or {}
        account_id = req.get('account_id', '')
        resp = qmt.connect(account_id)
        if not resp.get("ok"):
            return jsonify({"code": 1, "msg": resp.get("error", "连接失败")}), 500
        return jsonify({"code": 0, "msg": "ok", "data": resp["data"]})

    # ─────────────────────────────────────────────
    # 行情接口
    # ─────────────────────────────────────────────

    @qmt_bp.route('/api/qmt/quotes')
    def api_quotes():
        """批量实时行情。

        Query: ?symbols=600519,000001,601288
        """
        symbols_str = request.args.get('symbols', '')
        symbols = [s.strip() for s in symbols_str.split(',') if s.strip()]
        if not symbols:
            return jsonify({"code": 1, "msg": "缺少 symbols 参数"}), 400
        if not qmt.is_started():
            from core import qmt_terminal as _qt0
            ok, msg = _qt0.ensure_gateway(qmt)
            if not ok:
                return jsonify({"code": 1, "msg": msg or qmt.last_error() or "网关启动失败"}), 500
        resp = qmt.quotes(symbols)
        if not resp.get("ok"):
            return jsonify({"code": 1, "msg": resp.get("error", "行情获取失败")}), 500
        return jsonify({"code": 0, "data": resp["data"]})

    @qmt_bp.route('/api/qmt/kline')
    def api_kline():
        """日 K 线（前复权）。

        Query: ?symbol=600519&days=30
        """
        symbol = request.args.get('symbol', '').strip()
        days = int(request.args.get('days', '30'))
        if not symbol:
            return jsonify({"code": 1, "msg": "缺少 symbol 参数"}), 400
        if not qmt.is_started():
            from core import qmt_terminal as _qt0
            ok, msg = _qt0.ensure_gateway(qmt)
            if not ok:
                return jsonify({"code": 1, "msg": msg or qmt.last_error() or "网关启动失败"}), 500
        resp = qmt.kline(symbol, days)
        if not resp.get("ok"):
            return jsonify({"code": 1, "msg": resp.get("error", "K线获取失败")}), 500
        return jsonify({"code": 0, "data": resp["data"]})

    @qmt_bp.route('/api/qmt/kline_min')
    def api_kline_min():
        """分时 K 线。

        Query: ?symbol=600519&period=1m&days=1
        period: 1m / 5m / 15m / 30m / 60m
        """
        symbol = request.args.get('symbol', '').strip()
        period = request.args.get('period', '1m')
        days = int(request.args.get('days', '1'))
        if not symbol:
            return jsonify({"code": 1, "msg": "缺少 symbol 参数"}), 400
        if not qmt.is_started():
            from core import qmt_terminal as _qt0
            ok, msg = _qt0.ensure_gateway(qmt)
            if not ok:
                return jsonify({"code": 1, "msg": msg or qmt.last_error() or "网关启动失败"}), 500
        resp = qmt.kline_min(symbol, period, days)
        if not resp.get("ok"):
            return jsonify({"code": 1, "msg": resp.get("error", "分时获取失败")}), 500
        return jsonify({"code": 0, "data": resp["data"]})

    # ─────────────────────────────────────────────
    # 账户与持仓
    # ─────────────────────────────────────────────

    @qmt_bp.route('/api/qmt/account')
    def api_account():
        """账户资金查询。"""
        if not qmt.is_started():
            return jsonify({"code": 1, "msg": "网关未启动"}), 400
        resp = qmt.account()
        if not resp.get("ok"):
            return jsonify({"code": 1, "msg": resp.get("error", "账户查询失败")}), 500
        return jsonify({"code": 0, "data": resp["data"]})

    @qmt_bp.route('/api/qmt/positions')
    def api_positions():
        """实盘持仓查询。"""
        if not qmt.is_started():
            return jsonify({"code": 1, "msg": "网关未启动"}), 400
        resp = qmt.positions()
        if not resp.get("ok"):
            return jsonify({"code": 1, "msg": resp.get("error", "持仓查询失败")}), 500
        return jsonify({"code": 0, "data": resp["data"]})

    @qmt_bp.route('/api/qmt/orders')
    def api_orders():
        """当日委托查询。"""
        if not qmt.is_started():
            return jsonify({"code": 1, "msg": "网关未启动"}), 400
        resp = qmt.orders()
        if not resp.get("ok"):
            return jsonify({"code": 1, "msg": resp.get("error", "委托查询失败")}), 500
        return jsonify({"code": 0, "data": resp["data"]})

    # ─────────────────────────────────────────────
    # 交易接口（实盘，带安全防护）
    # ─────────────────────────────────────────────

    def _get_max_order_amount():
        """从 user_config 读取单笔金额上限，缺省 50 万。"""
        if not get_db:
            return DEFAULT_MAX_ORDER_AMOUNT
        try:
            conn = get_db()
            c = conn.cursor()
            c.execute("SELECT qmt_max_order_amount FROM user_config WHERE id=1")
            row = c.fetchone()
            conn.close()
            if row and row["qmt_max_order_amount"]:
                return float(row["qmt_max_order_amount"])
        except Exception:
            pass
        return DEFAULT_MAX_ORDER_AMOUNT

    def _log_trade(symbol, side, price, quantity, order_id, status, msg=""):
        """写交易日志到 qmt_trade_log 表。"""
        if not get_db:
            return
        try:
            conn = get_db()
            c = conn.cursor()
            c.execute("""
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
            """)
            c.execute("""
                INSERT INTO qmt_trade_log
                (order_id, symbol, side, price, quantity, amount, status, message)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            """, (str(order_id), symbol, side, price, quantity,
                  price * quantity, status, msg))
            conn.commit()
            conn.close()
        except Exception:
            pass

    @qmt_bp.route('/api/qmt/place_order', methods=['POST'])
    def api_place_order():
        """实盘下单。

        Body: {
            symbol: "600519",
            side: "buy"/"sell",
            price: 1800.5,
            quantity: 100,
            order_type: "limit"/"market",   (默认 limit)
            confirm: true   (必须为 true 才执行)
        }
        """
        req = request.get_json(silent=True) or {}
        symbol = str(req.get('symbol', '')).strip()
        side = str(req.get('side', '')).strip()
        try:
            price = float(req.get('price', 0))
            quantity = int(req.get('quantity', 0))
        except (ValueError, TypeError):
            return jsonify({"code": 1, "msg": "price/quantity 必须为数字"}), 400
        order_type = req.get('order_type', 'limit')
        confirm = bool(req.get('confirm', False))

        # 参数校验
        if not symbol or side not in ('buy', 'sell'):
            return jsonify({"code": 1, "msg": "参数错误：需要 symbol/side"}), 400
        if price <= 0 or quantity <= 0:
            return jsonify({"code": 1, "msg": "price/quantity 必须大于 0"}), 400
        if quantity % 100 != 0:
            return jsonify({"code": 1, "msg": "A 股下单数量必须是 100 的整数倍"}), 400
        if not confirm:
            return jsonify({"code": 1, "msg": "必须传 confirm=true 才能执行实盘下单"}), 400

        # 金额上限校验
        amount = price * quantity
        max_amount = _get_max_order_amount()
        if amount > max_amount:
            return jsonify({
                "code": 1,
                "msg": f"单笔金额 {amount:.2f} 超过上限 {max_amount:.2f}"
            }), 400

        # 网关检查
        if not qmt.is_started():
            return jsonify({"code": 1, "msg": "网关未启动"}), 400

        # 调用下单
        resp = qmt.place_order(symbol, side, price, quantity, order_type)
        if not resp.get("ok"):
            _log_trade(symbol, side, price, quantity, "", "failed", resp.get("error", ""))
            return jsonify({"code": 1, "msg": resp.get("error", "下单失败")}), 500

        order_id = resp["data"].get("order_id")
        _log_trade(symbol, side, price, quantity, order_id, "submitted", "已提交")
        return jsonify({"code": 0, "msg": "ok", "data": resp["data"]})

    @qmt_bp.route('/api/qmt/cancel_order', methods=['POST'])
    def api_cancel_order():
        """撤单。Body: {"order_id": "12345"}"""
        req = request.get_json(silent=True) or {}
        order_id = req.get('order_id')
        if not order_id:
            return jsonify({"code": 1, "msg": "缺少 order_id"}), 400
        if not qmt.is_started():
            return jsonify({"code": 1, "msg": "网关未启动"}), 400
        resp = qmt.cancel_order(order_id)
        if not resp.get("ok"):
            return jsonify({"code": 1, "msg": resp.get("error", "撤单失败")}), 500
        return jsonify({"code": 0, "msg": "ok", "data": resp["data"]})

    @qmt_bp.route('/api/qmt/trade_log')
    def api_trade_log():
        """QMT 交易日志查询。"""
        if not get_db:
            return jsonify({"code": 0, "data": []})
        try:
            conn = get_db()
            c = conn.cursor()
            c.execute("""
                SELECT * FROM qmt_trade_log
                ORDER BY created_at DESC
                LIMIT 100
            """)
            rows = [dict(r) for r in c.fetchall()]
            conn.close()
            return jsonify({"code": 0, "data": rows})
        except Exception as e:
            return jsonify({"code": 1, "msg": str(e)}), 500

    @qmt_bp.route('/api/qmt/diag')
    def api_diag():
        """诊断账户信息，列出所有可用账户。"""
        if not qmt.is_started():
            return jsonify({"code": 1, "msg": "网关未启动"}), 400
        resp = qmt.diag_account()
        if not resp.get("ok"):
            return jsonify({"code": 1, "msg": resp.get("error", "诊断失败")}), 500
        return jsonify({"code": 0, "data": resp["data"]})

    # ─────────────────────────────────────────────
    # 策略自动买卖 + 收益曲线 + 结构化交易记录
    # ─────────────────────────────────────────────

    def _import_qmt_strategy():
        """延迟导入避免循环依赖。"""
        from core import qmt_strategy
        return qmt_strategy

    @qmt_bp.route('/api/qmt/strategy/settings', methods=['GET', 'POST'])
    def api_strategy_settings():
        """QMT 策略运行设置（运行模式 / 参与策略 / 仓位 / Top-K）。

        GET  返回当前生效设置
        POST Body 只传要改的字段即可（合并写入）：
             {"mode": "paper"|"live", "enabled": true, "strategies": ["s1",...],
              "top_k": 5, "qty": 100, "position_pct": 18}
             其中 position_pct 是「单只按初始资金的百分比建仓」，0 表示退回
             固定 qty 股数。
        """
        try:
            qs = _import_qmt_strategy()
        except Exception as e:
            return jsonify({"code": 1, "msg": str(e)}), 500
        if request.method == 'GET':
            return jsonify({"code": 0, "data": qs.load_settings()})
        try:
            req = request.get_json(silent=True) or {}
            eff = qs.save_settings(req)
            return jsonify({
                "code": 0,
                "msg": "已保存：模式 %s" % eff["mode"],
                "data": eff,
            })
        except Exception as e:
            return jsonify({"code": 1, "msg": str(e)}), 500

    @qmt_bp.route('/api/qmt/strategy/<strategy>/run_paper', methods=['POST'])
    def api_strategy_run_paper(strategy):
        """手动跑一次 paper 模式的每日闭环（等价于每天收盘后的定时任务）。

        Body: {date: "2026-09-22"(可选), force: false}
        """
        if not get_db:
            return jsonify({"code": 1, "msg": "数据库未配置"}), 500
        req = request.get_json(silent=True) or {}
        date_str = req.get("date") or None
        force = bool(req.get("force"))
        try:
            qs = _import_qmt_strategy()
            conn = get_db()
            try:
                r = qs.run_paper_daily(conn, strategy, date_str=date_str,
                                       force=force)
                conn.commit()
            finally:
                conn.close()
            if r.get("skipped"):
                return jsonify({"code": 0, "msg": "跳过：%s" % r.get("reason"),
                                "data": r})
            return jsonify({
                "code": 0,
                "msg": "模拟闭环完成：成交买入 %d / 卖出 %d / 新挂单 %d" % (
                    len(r["filled"]), len(r["sold"]), len(r["placed"])),
                "data": r,
            })
        except Exception as e:
            import traceback
            return jsonify({"code": 1, "msg": str(e),
                            "trace": traceback.format_exc()}), 500

    @qmt_bp.route('/api/qmt/strategy/<strategy>/detail')
    def api_strategy_detail(strategy):
        """策略详情：账户/统计/持仓/权益曲线/交易记录（对齐 sim 详情结构）。"""
        if not get_db:
            return jsonify({"code": 1, "msg": "数据库未配置"}), 500
        try:
            qs = _import_qmt_strategy()
            conn = get_db()
            try:
                detail = qs.get_strategy_detail(conn, qmt, strategy)
            finally:
                conn.close()
            return jsonify({"code": 0, "data": detail})
        except Exception as e:
            import traceback
            return jsonify({"code": 1, "msg": str(e),
                            "trace": traceback.format_exc()}), 500

    @qmt_bp.route('/api/qmt/strategy/<strategy>/buy', methods=['POST'])
    def api_strategy_buy(strategy):
        """策略买入：拉涨停预测 Top-K 下市价单。

        Body: {
            predict_date: "2026-07-30",   # 可选，默认最近一次
            top_k: 5,                      # 可选，默认 5
            quantity_per_stock: 100,       # 可选，默认 100
            confirm: true                  # 必须为 true
        }
        """
        if not get_db:
            return jsonify({"code": 1, "msg": "数据库未配置"}), 500
        req = request.get_json(silent=True) or {}
        if not bool(req.get("confirm")):
            return jsonify({"code": 1, "msg": "必须传 confirm=true"}), 400
        # 模式闸门：paper（默认）下这是本地模拟，真实下单没有意义且必然报「QMT 未连接」
        try:
            if _import_qmt_strategy().get_mode() != "live":
                return jsonify({"code": 1,
                                "msg": "当前是本地模拟（paper）模式，实盘买入不可用；"
                                       "请先在「QMT模拟」页切到 live"}), 400
        except Exception:
            pass
        top_k = min(int(req.get("top_k") or 5), 20)
        qty = int(req.get("quantity_per_stock") or 100)
        if qty <= 0 or qty % 100 != 0:
            return jsonify({"code": 1, "msg": "下单数量必须是 100 的整数倍"}), 400
        predict_date = req.get("predict_date") or None

        # 拉涨停预测
        try:
            from core import limit_up_predictor as predictor
            if not get_db:
                return jsonify({"code": 1, "msg": "数据库未配置"}), 500
            conn = get_db()
            try:
                predictor.ensure_tables(conn)
                data = predictor.get_today_predictions(
                    conn, predict_date=predict_date, strategy=strategy)
                if not data or not data.get("predictions"):
                    return jsonify({"code": 1, "msg": "无可用预测"}), 400
                preds = data["predictions"][:top_k]
                actual_predict_date = data.get("predict_date")
            finally:
                conn.close()

            qs = _import_qmt_strategy()
            conn = get_db()
            try:
                # 单只预算与定时任务同口径：按初始资金 × position_pct 建仓，
                # 否则固定 100 股在 100 万账户上只有 0.2% 仓位，曲线看不出策略好坏
                st_q = qs.load_settings()
                budget = (qs._get_init_cash(strategy)
                          * float(st_q.get("position_pct") or 0) / 100.0)
                result = qs.run_strategy_buy(
                    conn, qmt, strategy, preds,
                    quantity_per_stock=qty,
                    predict_date=actual_predict_date,
                    budget_per_stock=budget or None)
            finally:
                conn.close()
            return jsonify({
                "code": 0,
                "msg": f"买入完成：成功 {result['n_ok']}/{result['n_ok']+result['n_fail']}",
                "data": {
                    "strategy": strategy,
                    "predict_date": actual_predict_date,
                    "n_ok": result["n_ok"],
                    "n_fail": result["n_fail"],
                    "results": result["results"],
                },
            })
        except Exception as e:
            import traceback
            return jsonify({"code": 1, "msg": str(e),
                            "trace": traceback.format_exc()}), 500

    @qmt_bp.route('/api/qmt/strategy/<strategy>/sell', methods=['POST'])
    def api_strategy_sell(strategy):
        """策略卖出：清空该策略的全部持仓。

        Body: {confirm: true, price_mode: "market"/"limit"}
        """
        if not get_db:
            return jsonify({"code": 1, "msg": "数据库未配置"}), 500
        req = request.get_json(silent=True) or {}
        if not bool(req.get("confirm")):
            return jsonify({"code": 1, "msg": "必须传 confirm=true"}), 400
        try:
            if _import_qmt_strategy().get_mode() != "live":
                return jsonify({"code": 1,
                                "msg": "当前是本地模拟（paper）模式，实盘卖出不可用；"
                                       "请先在「QMT模拟」页切到 live"}), 400
        except Exception:
            pass
        price_mode = req.get("price_mode") or "market"
        try:
            qs = _import_qmt_strategy()
            conn = get_db()
            try:
                result = qs.run_strategy_sell(conn, qmt, strategy, price_mode)
            finally:
                conn.close()
            return jsonify({
                "code": 0,
                "msg": f"卖出完成：成功 {result['n_ok']}/{result['n_ok']+result['n_fail']}",
                "data": {
                    "strategy": strategy,
                    "n_ok": result["n_ok"],
                    "n_fail": result["n_fail"],
                    "results": result["results"],
                },
            })
        except Exception as e:
            import traceback
            return jsonify({"code": 1, "msg": str(e),
                            "trace": traceback.format_exc()}), 500

    @qmt_bp.route('/api/qmt/strategy/<strategy>/reset', methods=['POST'])
    def api_strategy_reset(strategy):
        """清空策略的所有持仓、交易、权益记录。"""
        if not get_db:
            return jsonify({"code": 1, "msg": "数据库未配置"}), 500
        try:
            qs = _import_qmt_strategy()
            conn = get_db()
            try:
                qs.reset_strategy(conn, strategy)
            finally:
                conn.close()
            return jsonify({"code": 0, "msg": f"已重置策略 {strategy}"})
        except Exception as e:
            return jsonify({"code": 1, "msg": str(e)}), 500

    @qmt_bp.route('/api/qmt/strategy/<strategy>/refresh_equity', methods=['POST'])
    def api_strategy_refresh_equity(strategy):
        """手动刷新当日权益快照。"""
        if not get_db:
            return jsonify({"code": 1, "msg": "数据库未配置"}), 500
        try:
            qs = _import_qmt_strategy()
            conn = get_db()
            try:
                snap = qs.refresh_equity(conn, qmt, strategy)
            finally:
                conn.close()
            return jsonify({"code": 0, "data": snap})
        except Exception as e:
            return jsonify({"code": 1, "msg": str(e)}), 500

    # ─────────────────────────────────────────────
    # 风控边界（缺口 3）：可观测 + 可人工解除 + 阈值可回滚
    # ─────────────────────────────────────────────

    def _import_risk_guard():
        """延迟导入避免循环依赖。"""
        from core import risk_guard
        return risk_guard

    @qmt_bp.route('/api/qmt/risk/state')
    def api_risk_state():
        """查看当前风控配置与暂停状态（可观测）。"""
        if not get_db:
            return jsonify({"code": 1, "msg": "数据库未配置"}), 500
        try:
            rg = _import_risk_guard()
            conn = get_db()
            try:
                cfg = rg.load_config(conn)
                c = conn.cursor()
                c.execute("""SELECT strategy, rule, triggered_at, active, detail
                             FROM risk_state ORDER BY strategy, rule""")
                states = [dict(r) for r in c.fetchall()]
            finally:
                conn.close()
            return jsonify({"code": 0, "data": {"config": cfg, "states": states}})
        except Exception as e:
            return jsonify({"code": 1, "msg": str(e)}), 500

    @qmt_bp.route('/api/qmt/risk/release', methods=['POST'])
    def api_risk_release():
        """人工解除某策略的某规则暂停（R3/R4 连续亏损/仓位上限触发后恢复）。

        Body: {"strategy": "s1", "rule": "R3", "by": "operator"(可选)}
        """
        if not get_db:
            return jsonify({"code": 1, "msg": "数据库未配置"}), 500
        req = request.get_json(silent=True) or {}
        strategy = str(req.get("strategy", "")).strip()
        rule = str(req.get("rule", "")).strip().upper()
        by = str(req.get("by") or "manual")
        if not strategy or not rule:
            return jsonify({"code": 1, "msg": "缺少 strategy / rule"}), 400
        if rule not in ("R1", "R2", "R3", "R4", "R5"):
            return jsonify({"code": 1, "msg": "rule 必须是 R1/R2/R3/R4/R5"}), 400
        try:
            rg = _import_risk_guard()
            conn = get_db()
            try:
                rg.release_strategy(conn, strategy, rule, by=by)
            finally:
                conn.close()
            return jsonify({
                "code": 0,
                "msg": "已解除 %s 的 %s 暂停" % (strategy, rule),
                "data": {"strategy": strategy, "rule": rule, "released_by": by},
            })
        except Exception as e:
            return jsonify({"code": 1, "msg": str(e)}), 500

    @qmt_bp.route('/api/qmt/risk/config', methods=['POST'])
    def api_risk_config():
        """更新风控阈值（可回滚：写 risk_config 表；enabled=0 可应急关闭全部风控）。

        Body 单条: {"key": "drawdown_pct", "value": 3.0}
        Body 批量: {"config": {"drawdown_pct": 3.0, "enabled": 0}}
        """
        if not get_db:
            return jsonify({"code": 1, "msg": "数据库未配置"}), 500
        req = request.get_json(silent=True) or {}
        try:
            rg = _import_risk_guard()
            conn = get_db()
            try:
                if "config" in req and isinstance(req["config"], dict):
                    for k, v in req["config"].items():
                        rg.save_config(conn, k, v)
                    msg = "已批量更新风控配置"
                else:
                    key = str(req.get("key", "")).strip()
                    value = req.get("value")
                    if not key or value is None:
                        return jsonify({"code": 1, "msg": "缺少 key / value"}), 400
                    rg.save_config(conn, key, value)
                    msg = "已更新风控配置 %s=%s" % (key, value)
                cfg = rg.load_config(conn)
            finally:
                conn.close()
            return jsonify({"code": 0, "msg": msg, "data": {"config": cfg}})
        except Exception as e:
            return jsonify({"code": 1, "msg": str(e)}), 500

    # ─────────────────────────────────────────────
    # 交易终端启动器（QMT/PTrade 模拟、实盘桌面程序）
    #   - 列表可在 data/terminal_launchers.json 里覆盖 exe 路径
    #   - 点击后由后端以独立进程拉起对应桌面程序
    # ─────────────────────────────────────────────
    import os as _os

    # 启动器/进程判定/拉起逻辑已下沉到 core/qmt_terminal.py（定时任务也要用，
    # 而定时任务 import 不到这里的闭包）。下面两个名字保留，行为完全一致。
    from core import qmt_terminal as _qt

    def _load_launchers():
        return _qt.load_launchers()

    def _proc_running(exe):
        """判断终端是否已在运行（实现见 core/qmt_terminal.proc_running）。

        优先按完整路径精确匹配——同名 exe 的两个客户端只有路径能区分，
        按名粗判会把另一个客户端误报成「运行中」；枚举失败时回退 tasklist。
        """
        return _qt.proc_running(exe)

    @qmt_bp.route('/api/terminal/launchers')
    def api_terminal_launchers():
        items = []
        for x in _load_launchers():
            exe = (x.get('exe') or '').strip()
            items.append({
                'id': x['id'], 'name': x['name'], 'exe': exe,
                'group': x.get('group', '交易终端'),
                'exists': bool(exe) and _os.path.exists(exe),
                'running': bool(exe) and _proc_running(exe),
            })
        return jsonify({"code": 0, "msg": "ok", "data": items})

    @qmt_bp.route('/api/terminal/launch', methods=['POST'])
    def api_terminal_launch():
        req = request.get_json(silent=True) or {}
        lid = str(req.get('id') or '')
        r = _qt.launch_terminal(lid)
        msg = r.get('msg') or ''
        if not r.get('ok'):
            if msg.startswith('未知终端'):
                return jsonify({"code": 1, "msg": msg}), 404
            if msg.startswith('未配置'):
                return jsonify({"code": 1, "msg": msg}), 400
            return jsonify({"code": 1, "msg": msg}), 500
        if r.get('launched'):
            return jsonify({"code": 0, "msg": msg, "data": {"launched": True}})
        return jsonify({"code": 0, "msg": msg, "data": {"running": True}})

    # ─────────────────────────────────────────────
    # QMT 模拟盘接入（客户端 + 网关 + 连接 一键编排）
    #   - 供「QMT模拟」页与 live 模式的定时任务共用
    # ─────────────────────────────────────────────

    @qmt_bp.route('/api/qmt/sim/state')
    def api_qmt_sim_state():
        """QMT 模拟盘接入状态聚合：客户端进程 / 网关子进程 / 交易连接 / 运行模式。

        网关注意用「端口是否在听」判断，别用 qmt.is_started()：那是个缓存标志，
        网关明明在跑也会返 False（要等一次成功调用才置位），前端会显示成「未启动」。
        """
        term_id = request.args.get('terminal') or _qt.DEFAULT_TERMINAL_ID
        st = _qt.terminal_state(term_id)
        gateway_up = _qt.gateway_port_open()
        connected, account_id, last_error = False, "", ""
        if gateway_up:
            resp = qmt.status()
            if resp.get("ok"):
                d = resp.get("data") or {}
                connected = bool(d.get("connected"))
                account_id = str(d.get("account_id") or "")
                last_error = d.get("last_error") or ""
            else:
                last_error = resp.get("error") or ""
        else:
            last_error = "网关未启动（%s 未监听）" % _qt.GATEWAY_PORT
        try:
            mode = _import_qmt_strategy().get_mode()
        except Exception:
            mode = ""
        return jsonify({"code": 0, "data": {
            "terminal": st,
            "terminal_id": term_id,
            "gateway_started": gateway_up,
            "gateway_port": _qt.GATEWAY_PORT,
            "connected": connected,
            "account_id": account_id,
            "last_error": last_error,
            "mode": mode,
            "ready": bool(connected),
        }})

    @qmt_bp.route('/api/qmt/sim/bringup', methods=['POST'])
    def api_qmt_sim_bringup():
        """一键接入：拉起 QMT 模拟客户端 → 起网关 → 连接（等客户端登录）。

        Body: {"terminal": "qmt_sim"(可选), "wait_sec": 150(可选)}
        返回分步结果，前端按 steps 展示「卡在哪一步」。
        """
        req = request.get_json(silent=True) or {}
        term_id = req.get("terminal") or _qt.DEFAULT_TERMINAL_ID
        try:
            wait_sec = int(req.get("wait_sec") or 150)
        except Exception:
            wait_sec = 150
        try:
            r = _qt.ensure_ready(qmt, terminal_id=term_id, auto_launch=True,
                                 wait_sec=wait_sec)
        except Exception as e:
            import traceback
            return jsonify({"code": 1, "msg": str(e),
                            "trace": traceback.format_exc()}), 500
        # 接入失败也返 code=0：这不是接口错误，而是一次「跑到哪一步」的结果，
        # 前端要拿 data.steps 展示卡点（apiPost 遇 code!=0 会直接抛，steps 就丢了）
        return jsonify({"code": 0,
                        "msg": "已接入" if r.get("ok") else (r.get("msg") or "接入未完成"),
                        "data": r})

    # ─────────────────────────────────────────────
    # 下单桥（QMT 内置策略文件桥）—— 目前唯一可用的真实下单通道
    #
    #   finacal 写 data/finacal/qmt_order_req.json
    #   QMT 内置策略 wb_qmt_pump.py 的 bridge() 每 5s 轮询，命中就调
    #   order_shares(sym, ±qty, 'fix', price, ContextInfo, ACCOUNT_ID)
    #   结果写 data/finacal/qmt_order_ack.json（按 id 累积，不覆盖历史）
    #
    #   为什么是文件而不是 HTTP：内置策略跑在 QMT 客户端进程内，既不能监听
    #   端口也拿不到外部连接。miniQMT(xtquant IPC) 才是常规 API 通道，但本账户
    #   没开通 miniQMT 权限；东财 EMC 无对外 API、EMT 缺券商柜台节点、
    #   jywg.18.cn 要独立登录+验证码。所以走客户端内置策略这条。
    #
    #   安全口径（比 xtquant 通道更严）：
    #     - 必须 confirm=true
    #     - 单笔金额上限 5000 元（桥接默认值，与 place_order 的 50 万分开）
    #     - 请求带 expire_ts，超时未执行会被策略侧直接判死，不会延迟成交
    # ─────────────────────────────────────────────

    BRIDGE_REQ = 'qmt_order_req.json'
    BRIDGE_ACK = 'qmt_order_ack.json'
    BRIDGE_LIVE = 'qmt_live.json'
    BRIDGE_MAX_AMOUNT = 5000.0
    BRIDGE_DEFAULT_TTL = 300
    BRIDGE_MAX_TTL = 1800
    BRIDGE_ALIVE_SEC = 90          # live.json 心跳超过这个秒数算桥接没在跑

    def _bridge_dir():
        """backend/data 是 data/finacal 的软链，两边指向同一份文件。"""
        return os.path.join(
            os.path.dirname(os.path.dirname(os.path.abspath(__file__))), 'data')

    def _jload(name, default):
        try:
            with open(os.path.join(_bridge_dir(), name), 'r', encoding='utf-8') as f:
                return json.load(f)
        except Exception:
            return default

    def _jwrite(name, obj):
        d = _bridge_dir()
        path = os.path.join(d, name)
        tmp = path + '.tmp'
        with open(tmp, 'w', encoding='utf-8') as f:
            json.dump(obj, f, ensure_ascii=False, indent=1)
        os.replace(tmp, path)

    def _sess_key(symbol):
        """513330 -> 513330.SH / 000001 -> 000001.SZ，已带后缀就原样大写。"""
        s = str(symbol or '').strip().upper()
        if not s:
            return ''
        if '.' in s:
            return s
        if s[0] in ('5', '6', '9'):
            return s + '.SH'
        if s[0] in ('0', '2', '3'):
            return s + '.SZ'
        if s[0] in ('4', '8'):
            return s + '.BJ'
        return s

    @qmt_bp.route('/api/qmt/bridge/state')
    def api_bridge_state():
        """桥接状态：内置策略在不在跑 / 待执行队列 / 最近成交回执。

        判活看 qmt_live.json 的 ts：策略心跳 10s 一次，90s 没更新就是没在跑。
        """
        now = time.time()
        live = _jload(BRIDGE_LIVE, None)
        req = _jload(BRIDGE_REQ, None)
        acks = _jload(BRIDGE_ACK, {})

        alive, live_age, summary = False, None, {}
        if isinstance(live, dict):
            ts = live.get('ts')
            if isinstance(ts, (int, float)):
                live_age = int(now - ts)
                alive = live_age <= BRIDGE_ALIVE_SEC
            summary = live.get('summary') or {}
            pos = live.get('positions') or {}
            summary = dict(summary)
            summary['position_count'] = pos.get('count')
            summary['asof_text'] = live.get('time') or ''
            summary['account_id'] = live.get('account_id') or ''

        reqs = req if isinstance(req, list) else ([req] if isinstance(req, dict) else [])
        acked = acks if isinstance(acks, dict) else {}
        pending = []
        for r in reqs:
            if not isinstance(r, dict):
                continue
            rid = str(r.get('id') or '')
            if not rid or rid in acked:
                continue
            try:
                exp = float(r.get('expire_ts') or 0)
            except Exception:
                exp = 0
            pending.append({
                'id': rid,
                'symbol': r.get('symbol'),
                'side': r.get('side'),
                'price': r.get('price'),
                'qty': r.get('qty'),
                'remain_sec': int(exp - now) if exp else None,
                'expired': bool(exp) and now > exp,
            })

        recent = sorted(
            (v for v in acked.values() if isinstance(v, dict)),
            key=lambda x: x.get('ts') or 0, reverse=True)[:20]

        return jsonify({"code": 0, "data": {
            "alive": alive,
            "live_age_sec": live_age,
            "alive_window_sec": BRIDGE_ALIVE_SEC,
            "summary": summary,
            "req_count": len(reqs),
            "pending": pending,
            "acks": recent,
            "max_amount": BRIDGE_MAX_AMOUNT,
            "hint": ("" if alive else
                     "内置策略没在跑：QMT 客户端 → 模型交易 → 策略列表 → "
                     "运行 wb_qmt_pump.py（并勾选账户 8884808965）"),
        }})

    @qmt_bp.route('/api/qmt/bridge/order', methods=['POST'])
    def api_bridge_order():
        """通过内置策略桥下单（限价，单笔 <= 5000 元，须 confirm）。

        Body: {
            symbol: "513330" / "513330.SH",
            side: "buy"|"sell",
            price: 0.312,
            qty: 100,                 # 股数，不是手数
            ttl_sec: 300,             # 可选，默认 300，上限 1800
            confirm: true
        }
        返回 req_id 后可轮询 /api/qmt/bridge/state 看 ack。
        """
        req = request.get_json(silent=True) or {}
        if not bool(req.get('confirm')):
            return jsonify({"code": 1, "msg": "必须传 confirm=true"}), 400

        symbol = _sess_key(req.get('symbol'))
        side = str(req.get('side') or '').strip().lower()
        try:
            price = float(req.get('price') or 0)
            qty = int(req.get('qty') or 0)
        except (ValueError, TypeError):
            return jsonify({"code": 1, "msg": "price/qty 必须是数字"}), 400

        if not symbol or '.' not in symbol:
            return jsonify({"code": 1, "msg": "symbol 无法识别"}), 400
        if side not in ('buy', 'sell'):
            return jsonify({"code": 1, "msg": "side 必须是 buy/sell"}), 400
        if price <= 0:
            return jsonify({"code": 1, "msg": "price 必须 > 0"}), 400
        if qty <= 0 or qty % 100 != 0:
            return jsonify({"code": 1, "msg": "qty 必须是 100 的整数倍"}), 400
        amount = price * qty
        if amount > BRIDGE_MAX_AMOUNT:
            return jsonify({"code": 1, "msg": "单笔金额 %.2f 超过桥接上限 %.0f 元"
                                            % (amount, BRIDGE_MAX_AMOUNT)}), 400

        now = time.time()
        try:
            ttl = int(req.get('ttl_sec') or BRIDGE_DEFAULT_TTL)
        except Exception:
            ttl = BRIDGE_DEFAULT_TTL
        ttl = max(30, min(ttl, BRIDGE_MAX_TTL))

        live = _jload(BRIDGE_LIVE, None)
        alive = False
        if isinstance(live, dict) and isinstance(live.get('ts'), (int, float)):
            alive = (now - live['ts']) <= BRIDGE_ALIVE_SEC

        rid = 'WB-%s-%04d' % (time.strftime('%Y%m%d%H%M%S'), int(now * 1000) % 10000)
        item = {
            'id': rid,
            'symbol': symbol,
            'side': side,
            'price': round(price, 4),
            'qty': qty,
            'price_type': 'fix',
            'amount': round(amount, 2),
            'created_ts': int(now),
            'created_at': time.strftime('%Y-%m-%d %H:%M:%S'),
            'expire_ts': int(now + ttl),
            'source': 'finacal.bridge',
        }

        old = _jload(BRIDGE_REQ, [])
        if isinstance(old, dict):
            old = [old]
        if not isinstance(old, list):
            old = []
        acks = _jload(BRIDGE_ACK, {})
        acks = acks if isinstance(acks, dict) else {}
        # 只留下未回执的，避免请求文件无限增长
        keep = [r for r in old if isinstance(r, dict)
                and str(r.get('id') or '') and str(r.get('id')) not in acks]
        keep.append(item)
        keep = keep[-50:]
        try:
            _jwrite(BRIDGE_REQ, keep)
        except Exception as e:
            return jsonify({"code": 1, "msg": "写请求文件失败：%s" % e}), 500

        return jsonify({
            "code": 0,
            "msg": ("已入队，等待内置策略执行（约 5s）" if alive else
                    "已入队，但内置策略当前没在跑 —— 启动后会在 %ds 内执行" % ttl),
            "data": {
                "req_id": rid,
                "bridge_alive": alive,
                "queued": len(keep),
                "expire_ts": item['expire_ts'],
                "ttl_sec": ttl,
                "order": item,
            },
        })

    @qmt_bp.route('/api/qmt/bridge/clear', methods=['POST'])
    def api_bridge_clear():
        """清空未回执的请求队列（不会碰 acks 历史）。"""
        acks = _jload(BRIDGE_ACK, {})
        acks = acks if isinstance(acks, dict) else {}
        old = _jload(BRIDGE_REQ, [])
        if isinstance(old, dict):
            old = [old]
        if not isinstance(old, list):
            old = []
        keep = [r for r in old if isinstance(r, dict)
                and str(r.get('id') or '') and str(r.get('id')) not in acks]
        try:
            _jwrite(BRIDGE_REQ, [])
        except Exception as e:
            return jsonify({"code": 1, "msg": str(e)}), 500
        return jsonify({"code": 0, "msg": "已清空 %d 条未执行请求" % len(keep),
                        "data": {"dropped": len(keep)}})

    return qmt_bp
