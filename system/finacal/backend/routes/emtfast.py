# -*- coding: utf-8 -*-
"""东财 EMT 极速柜台路由（/api/emtfast/*）。

与 routes/emt.py（掘金 Goldminer3，/api/emt/*）完全隔离 —— 两套 API 不是一回事。

数据链路：
  浏览器 → Flask(/api/emtfast/*) → core.emtfast_client → TCP 57802
         → scripts/emtfast_gateway.py → ctypes → emt_trader_api_c.dll → 券商极速柜台

安全口径（沿用 routes/emt.py 的风格）：
  - 配置里的密码只在后端；GET /config 只回 password_set 布尔
  - 下单必须 confirm=true，且 price*qty ≤ max_order_amount
  - 所有交易动作写 backend/data/emtfast_trade.log
"""

import time

from flask import Blueprint, jsonify, request

from core.emtfast_client import emtfast, load_conf, save_conf


def create_emtfast_blueprint(deps=None):
    bp = Blueprint("emtfast", __name__)

    def _trade_log(line):
        try:
            import os
            p = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                             "data", "emtfast_trade.log")
            with open(p, "a", encoding="utf-8") as f:
                f.write("[%s] %s\n" % (time.strftime("%Y-%m-%d %H:%M:%S"), line))
        except Exception:
            pass

    def _gw_down_hint():
        return ("网关未启动。点「连接」会自动拉起（scripts/emtfast_gateway.py，端口 57802）；"
                "若反复启动失败，看 scripts/emtfast_gateway_stderr.log")

    # ── 配置 ─────────────────────────────────
    @bp.route("/api/emtfast/config")
    def api_config():
        c = load_conf()
        out = {k: v for k, v in c.items() if k != "password"}
        out["password_set"] = bool(c.get("password"))
        return jsonify({"code": 0, "data": out})

    @bp.route("/api/emtfast/config", methods=["POST"])
    def api_config_save():
        body = request.get_json(silent=True) or {}
        patch = {}
        for k in ("host", "user", "password", "updated_at"):
            if k in body:
                patch[k] = (body.get(k) or "").strip() if isinstance(body.get(k), str) else body.get(k)
        if "port" in body:
            patch["port"] = int(body.get("port") or 0)
        if "client_id" in body:
            patch["client_id"] = max(1, min(127, int(body.get("client_id") or 1)))
        if "sock_type" in body:
            patch["sock_type"] = 2 if int(body.get("sock_type") or 1) == 2 else 1
        if "max_order_amount" in body:
            patch["max_order_amount"] = float(body.get("max_order_amount") or 0) or 500000.0
        # 密码留空 = 不改（避免每次改配置都要重输）
        if not patch.get("password"):
            patch.pop("password", None)
        c = save_conf(patch)
        return jsonify({"code": 0, "data": {"saved": True, "host": c.get("host"),
                                            "port": c.get("port"), "user": c.get("user"),
                                            "password_set": bool(c.get("password"))}})

    # ── 网关 / 连接状态 ───────────────────────
    @bp.route("/api/emtfast/status")
    def api_status():
        if not emtfast.gateway_port_open():
            return jsonify({"code": 0, "data": {
                "gateway_started": False, "api_ready": False, "connected": False,
                "hint": _gw_down_hint(),
                "conf": _conf_public(),
            }})
        resp = emtfast.status()
        if not resp.get("ok"):
            return jsonify({"code": 0, "data": {
                "gateway_started": True, "api_ready": False, "connected": False,
                "last_error": resp.get("error"), "conf": _conf_public(),
            }})
        data = resp["data"]
        data["gateway_started"] = True
        data["conf"] = _conf_public()
        return jsonify({"code": 0, "data": data})

    def _conf_public():
        c = load_conf()
        return {"host": c.get("host"), "port": c.get("port"), "user": c.get("user"),
                "client_id": c.get("client_id"), "sock_type": c.get("sock_type"),
                "max_order_amount": c.get("max_order_amount"),
                "password_set": bool(c.get("password")),
                "configured": bool(c.get("host") and c.get("port") and c.get("user"))}

    @bp.route("/api/emtfast/gateway/start", methods=["POST"])
    def api_gateway_start():
        ok, msg = emtfast.ensure_gateway()
        if not ok:
            return jsonify({"code": 1, "msg": msg}), 500
        st = emtfast.status()
        return jsonify({"code": 0, "msg": msg, "data": st.get("data") if st.get("ok") else {}})

    @bp.route("/api/emtfast/connect", methods=["POST"])
    def api_connect():
        ok, msg = emtfast.ensure_gateway()
        if not ok:
            return jsonify({"code": 1, "msg": msg}), 503
        resp = emtfast.connect()
        if not resp.get("ok"):
            return jsonify({"code": 1, "msg": resp.get("error", "登录失败")}), 502
        return jsonify({"code": 0, "msg": "已连接", "data": resp.get("data")})

    @bp.route("/api/emtfast/disconnect", methods=["POST"])
    def api_disconnect():
        if not emtfast.gateway_port_open():
            return jsonify({"code": 0, "msg": "网关未启动，视为已断开", "data": {"connected": False}})
        resp = emtfast.disconnect()
        if not resp.get("ok"):
            return jsonify({"code": 1, "msg": resp.get("error", "断开失败")}), 500
        return jsonify({"code": 0, "msg": resp["data"].get("msg", "已断开"), "data": resp["data"]})

    # ── 查询 ─────────────────────────────────
    def _query(name, key):
        if not emtfast.gateway_port_open():
            return jsonify({"code": 1, "msg": _gw_down_hint()}), 503
        resp = getattr(emtfast, name)()
        if not resp.get("ok"):
            return jsonify({"code": 1, "msg": resp.get("error", "查询失败")}), 502
        return jsonify({"code": 0, "data": resp["data"]})

    @bp.route("/api/emtfast/asset")
    def api_asset():
        return _query("asset", "asset")

    @bp.route("/api/emtfast/positions")
    def api_positions():
        return _query("positions", "positions")

    @bp.route("/api/emtfast/orders")
    def api_orders():
        return _query("orders", "orders")

    @bp.route("/api/emtfast/trades")
    def api_trades():
        return _query("trades", "trades")

    # ── 交易 ─────────────────────────────────
    @bp.route("/api/emtfast/order", methods=["POST"])
    def api_order():
        body = request.get_json(silent=True) or {}
        if body.get("confirm") is not True:
            return jsonify({"code": 1, "msg": "缺少 confirm=true 二次确认"}), 400
        ticker = (body.get("ticker") or "").strip()
        try:
            side = int(body.get("side") or 0)
            price = float(body.get("price") or 0)
            qty = int(body.get("quantity") or 0)
        except (TypeError, ValueError):
            return jsonify({"code": 1, "msg": "price / quantity 必须是数字"}), 400
        if not ticker or side not in (1, 2) or price <= 0 or qty <= 0:
            return jsonify({"code": 1, "msg": "参数不合法：ticker / side(1买2卖) / price>0 / quantity>0"}), 400
        if qty % 100 != 0:
            return jsonify({"code": 1, "msg": "A 股委托数量必须是 100 的整数倍"}), 400
        amount = price * qty
        limit = float(load_conf().get("max_order_amount") or 500000.0)
        if amount > limit:
            return jsonify({"code": 1, "msg": "单笔金额 %.2f 超过上限 %.2f（可在配置里改 max_order_amount）"
                                            % (amount, limit)}), 400
        if not emtfast.gateway_port_open():
            return jsonify({"code": 1, "msg": _gw_down_hint()}), 503
        resp = emtfast.insert_order(ticker, side, price, qty,
                                    market=int(body.get("market") or 0),
                                    business_type=int(body.get("business_type") or 0))
        _trade_log("下单 %s %s %s@%s -> %s" % ("买" if side == 1 else "卖", ticker, qty, price,
                                              "成功 id=%s" % resp["data"].get("order_emt_id")
                                              if resp.get("ok") else "失败 %s" % resp.get("error")))
        if not resp.get("ok"):
            return jsonify({"code": 1, "msg": resp.get("error", "下单失败")}), 502
        return jsonify({"code": 0, "msg": "委托已提交", "data": resp["data"]})

    @bp.route("/api/emtfast/cancel", methods=["POST"])
    def api_cancel():
        body = request.get_json(silent=True) or {}
        if body.get("confirm") is not True:
            return jsonify({"code": 1, "msg": "缺少 confirm=true 二次确认"}), 400
        try:
            oid = int(body.get("order_emt_id") or 0)
        except (TypeError, ValueError):
            return jsonify({"code": 1, "msg": "order_emt_id 必须是整数"}), 400
        if not oid:
            return jsonify({"code": 1, "msg": "缺少 order_emt_id"}), 400
        if not emtfast.gateway_port_open():
            return jsonify({"code": 1, "msg": _gw_down_hint()}), 503
        resp = emtfast.cancel_order(oid)
        _trade_log("撤单 %s -> %s" % (oid, "成功" if resp.get("ok") else "失败 %s" % resp.get("error")))
        if not resp.get("ok"):
            return jsonify({"code": 1, "msg": resp.get("error", "撤单失败")}), 502
        return jsonify({"code": 0, "msg": "撤单已提交", "data": resp["data"]})

    return bp
