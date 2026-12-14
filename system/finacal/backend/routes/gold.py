# -*- coding: utf-8 -*-
"""黄金行情 Blueprint。

提供 /api/gold/dashboard 聚合接口，供前端「行情-黄金」看板调用。
实际数据拉取与缓存由 core.gold_service 完成，路由层只负责解析请求和组织响应。
"""

import time

from flask import Blueprint, jsonify, request


def create_gold_blueprint(deps):
    """创建黄金行情 Blueprint。

    Args:
        deps (dict): 依赖注入字典，需包含 `gold_service` 模块。
    """
    gold_bp = Blueprint('gold', __name__)
    gold_service = deps['gold_service']

    @gold_bp.route('/api/gold/dashboard')
    def api_gold_dashboard():
        """黄金看板聚合数据（京东积存金 + COMEX + 黄金ETF + 关联股票）。

        Returns:
            JSON: ``{"code": 0, "msg": "ok", "data": {...}, "ts": ...}``
        """
        try:
            data = gold_service.fetch_gold_dashboard()
            return jsonify({
                "code": 0,
                "msg": "ok",
                "data": data,
                "ts": int(time.time()),
            })
        except Exception as e:
            print(f"[gold] dashboard error: {e}")
            return jsonify({"code": 1, "msg": str(e)}), 500

    @gold_bp.route('/api/gold/spark')
    def api_gold_spark():
        """卡片底部迷你曲线（分时）。

        Query:
            codes (str): 逗号分隔的卡片 symbol，如 ``hf_XAU,hf_GC,nf_AU0``。

        Returns:
            JSON: ``{"code": 0, "data": {code: {"points": [[HH:MM, price], ...]}}}``
                  取不到的码不会出现在 data 里。
        """
        raw = (request.args.get('codes') or '').strip()
        codes = [c for c in (x.strip() for x in raw.split(',')) if c]
        try:
            return jsonify({"code": 0, "msg": "ok",
                            "data": gold_service.get_spark(codes, limit=240)})
        except Exception as e:
            print(f"[gold] spark error: {e}")
            return jsonify({"code": 0, "msg": str(e), "data": {}})

    @gold_bp.route('/api/gold/kline')
    def api_gold_kline():
        """贵金属日 K（详情页直接用 /api/kline 也可以，这条是显式入口）。

        Query:
            code (str): 卡片 symbol（hf_XAU / nf_AU0 …）。
            days (int): 根数，默认 90，上限 1000。
        """
        code = (request.args.get('code') or '').strip()
        try:
            days = int(request.args.get('days', 90))
        except (TypeError, ValueError):
            days = 90
        if not code:
            return jsonify({"code": 1, "msg": "code required", "data": []}), 400
        try:
            return jsonify({"code": 0, "msg": "ok", "data": gold_service.get_kline(code, days)})
        except Exception as e:
            print(f"[gold] kline error: {e}")
            return jsonify({"code": 0, "msg": str(e), "data": []})

    return gold_bp
