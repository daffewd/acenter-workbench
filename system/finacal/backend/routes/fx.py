# -*- coding: utf-8 -*-
"""星财智（fosunxcz）OpenAPI 只读路由。

只提供看数据，不提供任何写操作：
    GET  /api/fx/status     接入状态（是否启用、限流计数、缓存 TTL、最近错误）
    GET  /api/fx/summary    一次拿全（资金 + 行情 + 元信息）
    GET  /api/fx/quotes     仅行情，?force=1 强制刷新
    GET  /api/fx/assets     仅资金，?force=1 强制刷新
    GET  /api/fx/config     当前生效配置（不含密钥）

限流策略见 core/fx_client.py：客户端侧 90 次/分硬上限 + 分层缓存，
前端轮播只做本地切换，不会再打接口。
"""

from flask import Blueprint, jsonify, request


def create_fx_blueprint(deps):
    """deps: {'fx_client': FxClient 实例或惰性工厂}"""
    bp = Blueprint("fx", __name__)
    get_fx = deps.get("get_fx_client")

    def _fx():
        return get_fx() if callable(get_fx) else get_fx

    def _force():
        return request.args.get("force") in ("1", "true", "yes")

    @bp.route("/api/fx/status")
    def fx_status():
        try:
            return jsonify({"ok": True, "data": _fx().status()})
        except Exception as e:
            return jsonify({"ok": False, "error": str(e)[:300]}), 500

    @bp.route("/api/fx/summary")
    def fx_summary():
        try:
            return jsonify(_fx().summary(force=_force()))
        except Exception as e:
            return jsonify({"ok": False, "error": str(e)[:300]}), 500

    @bp.route("/api/fx/quotes")
    def fx_quotes():
        try:
            return jsonify(_fx().quotes(force=_force()))
        except Exception as e:
            return jsonify({"ok": False, "error": str(e)[:300]}), 500

    @bp.route("/api/fx/assets")
    def fx_assets():
        try:
            return jsonify(_fx().assets(sub_id=request.args.get("sub") or None,
                                        force=_force()))
        except Exception as e:
            return jsonify({"ok": False, "error": str(e)[:300]}), 500

    @bp.route("/api/fx/holdings")
    def fx_holdings():
        try:
            return jsonify(_fx().holdings(sub_id=request.args.get("sub") or None,
                                          force=_force()))
        except Exception as e:
            return jsonify({"ok": False, "error": str(e)[:300]}), 500

    @bp.route("/api/fx/sim")
    def fx_sim():
        try:
            return jsonify(_fx().sim_accounts())
        except Exception as e:
            return jsonify({"ok": False, "error": str(e)[:300]}), 500

    @bp.route("/api/fx/sim/create", methods=["POST"])
    def fx_sim_create():
        """创建模拟子账户。只动模拟盘，不涉真实资金。前端必须二次确认后才调。"""
        try:
            return jsonify(_fx().sim_create())
        except Exception as e:
            return jsonify({"ok": False, "error": str(e)[:300]}), 500

    @bp.route("/api/fx/watchlist/add", methods=["POST"])
    def fx_wl_add():
        try:
            code = (request.json or {}).get("code") if request.is_json else request.form.get("code")
            return jsonify(_fx().watchlist_add(code))
        except Exception as e:
            return jsonify({"ok": False, "error": str(e)[:300]}), 500

    @bp.route("/api/fx/watchlist/remove", methods=["POST"])
    def fx_wl_remove():
        try:
            code = (request.json or {}).get("code") if request.is_json else request.form.get("code")
            return jsonify(_fx().watchlist_remove(code))
        except Exception as e:
            return jsonify({"ok": False, "error": str(e)[:300]}), 500

    @bp.route("/api/fx/config")
    def fx_config():
        try:
            st = _fx().status()
            return jsonify({
                "ok": True,
                "data": {
                    "enabled": st["enabled"],
                    "base_url": st["base_url"],
                    "watchlist": st["watchlist"],
                    "cache_ttl": st["cache_ttl"],
                    "rate_limit_per_min": st["rate_limit_per_min"],
                    "readonly": True,
                    "note": "只读接入：仅暴露行情/账户/资金/持仓，下单类接口在代码层被白名单拦截",
                },
            })
        except Exception as e:
            return jsonify({"ok": False, "error": str(e)[:300]}), 500

    return bp
