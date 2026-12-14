# -*- coding: utf-8 -*-
"""小石量化专家数据源蓝图（只读代理，Key 全程不落地到响应）。

端点：
- GET  /api/xiaoshi/status    接入状态（Manifest 版本 + Key 校验 + 能力清单）
- POST /api/xiaoshi/skill/sync  按 Manifest 校验/更新本地 Skill 包（哈希变化才下载）
- GET  /api/xiaoshi/quote?symbol=&market=&instrument=
- GET  /api/xiaoshi/quotes    POST 批量报价（1-100 个）
- GET  /api/xiaoshi/kline?code=&period=&adjust=&limit=&since=&to=
- GET  /api/xiaoshi/search?q=
- GET  /api/xiaoshi/catalog   中低频数据目录 + 历史数据目录
- GET  /api/xiaoshi/quant-data?dataset=&code=&since=&to=&limit=
- GET  /api/xiaoshi/market-snapshot?market=
- GET  /api/xiaoshi/news/semantic?q=&stock_code=&stock_name=
"""

from flask import Blueprint, jsonify, request

from core import xiaoshi_client as xs
from core.xiaoshi_client import (
    XiaoshiAuthError, XiaoshiError, XiaoshiRateLimited,
)


def create_xiaoshi_blueprint(deps=None):
    bp = Blueprint("xiaoshi", __name__)

    def _err(e):
        """错误映射：保护契约 429 透传，401/403 停用提示，其余 502 + 指纹。不泄露 Key。"""
        if isinstance(e, XiaoshiRateLimited):
            return jsonify({"code": 429, "msg": "小石平台限流（%s）" % e.error,
                            "retry_after_seconds": e.retry_after,
                            "alternative": e.alternative}), 429
        if isinstance(e, XiaoshiAuthError):
            return jsonify({"code": 401, "msg": str(e)}), 401
        if isinstance(e, XiaoshiError):
            return jsonify({"code": 502, "msg": str(e), "fingerprint": e.fingerprint}), 502
        return jsonify({"code": 500, "msg": "内部错误：%s" % type(e).__name__}), 500

    @bp.route("/api/xiaoshi/status")
    def api_status():
        try:
            man = xs.manifest(force=True)  # 状态页视为新任务：强拉一次 Manifest
            key = xs.api_key_check()
            try:
                caps = xs.market_capabilities()
            except XiaoshiError:
                caps = None
            return jsonify({"code": 0, "data": {
                "versions": {k: man.get(k) for k in
                             ("manifest_version", "prompt_version", "skill_version")},
                "api_base": xs.BASE,
                "api_key": key,
                "capabilities": caps,
                "skill_cache_dir": xs.CACHE_DIR,
            }})
        except XiaoshiError as e:
            return _err(e)

    @bp.route("/api/xiaoshi/skill/sync", methods=["POST"])
    def api_skill_sync():
        try:
            return jsonify({"code": 0, "data": xs.sync_skill_files()})
        except XiaoshiError as e:
            return _err(e)

    @bp.route("/api/xiaoshi/quote")
    def api_quote():
        symbol = (request.args.get("symbol") or "").strip()
        if not symbol:
            return jsonify({"code": 1, "msg": "缺少 symbol"}), 400
        try:
            d = xs.quote(symbol,
                         market=request.args.get("market") or "CN",
                         instrument=request.args.get("instrument") or "stock")
            return jsonify({"code": 0, "data": d})
        except XiaoshiError as e:
            return _err(e)

    @bp.route("/api/xiaoshi/quotes", methods=["POST"])
    def api_quotes_batch():
        body = request.get_json(silent=True) or {}
        reqs = body.get("requests") if isinstance(body, dict) else body
        if not isinstance(reqs, list):
            return jsonify({"code": 1, "msg": "body 需为 {requests: [...]}"}), 400
        try:
            return jsonify({"code": 0, "data": xs.quotes_batch(reqs)})
        except XiaoshiError as e:
            return _err(e)

    @bp.route("/api/xiaoshi/kline")
    def api_kline():
        code = (request.args.get("code") or "").strip()
        if not code:
            return jsonify({"code": 1, "msg": "缺少 code"}), 400
        try:
            d = xs.kline(code,
                         period=request.args.get("period") or "daily",
                         adjust=request.args.get("adjust") or "qfq",
                         limit=int(request.args.get("limit") or 3000),
                         since=request.args.get("since"),
                         to=request.args.get("to"),
                         offset=int(request.args.get("offset") or 0))
            return jsonify({"code": 0, "data": d})
        except (XiaoshiError, ValueError) as e:
            return _err(e) if isinstance(e, XiaoshiError) else \
                (jsonify({"code": 1, "msg": "参数错误"}), 400)

    @bp.route("/api/xiaoshi/search")
    def api_search():
        q = (request.args.get("q") or "").strip()
        if not q:
            return jsonify({"code": 1, "msg": "缺少 q"}), 400
        try:
            return jsonify({"code": 0, "data": xs.search(q, int(request.args.get("limit") or 10))})
        except XiaoshiError as e:
            return _err(e)

    @bp.route("/api/xiaoshi/catalog")
    def api_catalog():
        try:
            out = {"quant": xs.quant_data_catalog()}
            try:
                out["history"] = xs.history_catalog()
            except XiaoshiError as e:
                out["history"] = {"error": str(e)}
            return jsonify({"code": 0, "data": out})
        except XiaoshiError as e:
            return _err(e)

    @bp.route("/api/xiaoshi/quant-data")
    def api_quant_data():
        dataset = (request.args.get("dataset") or "").strip()
        if not dataset:
            return jsonify({"code": 1, "msg": "缺少 dataset"}), 400
        try:
            d = xs.quant_data(dataset,
                              code=request.args.get("code"),
                              since=request.args.get("since"),
                              to=request.args.get("to"),
                              limit=int(request.args.get("limit") or 500))
            return jsonify({"code": 0, "data": d})
        except (XiaoshiError, ValueError) as e:
            return _err(e) if isinstance(e, XiaoshiError) else \
                (jsonify({"code": 1, "msg": "参数错误"}), 400)

    @bp.route("/api/xiaoshi/market-snapshot")
    def api_market_snapshot():
        try:
            d = xs.market_snapshot(market=request.args.get("market") or "CN",
                                   offset=int(request.args.get("offset") or 0),
                                   limit=int(request.args.get("limit") or 20000))
            return jsonify({"code": 0, "data": d})
        except (XiaoshiError, ValueError) as e:
            return _err(e) if isinstance(e, XiaoshiError) else \
                (jsonify({"code": 1, "msg": "参数错误"}), 400)

    @bp.route("/api/xiaoshi/news/semantic")
    def api_news_semantic():
        q = (request.args.get("q") or "").strip()
        if not q:
            return jsonify({"code": 1, "msg": "缺少 q"}), 400
        try:
            d = xs.news_semantic(q, k=int(request.args.get("k") or 10),
                                 stock_code=request.args.get("stock_code"),
                                 stock_name=request.args.get("stock_name"))
            return jsonify({"code": 0, "data": d})
        except (XiaoshiError, ValueError) as e:
            return _err(e) if isinstance(e, XiaoshiError) else \
                (jsonify({"code": 1, "msg": "参数错误"}), 400)

    return bp
