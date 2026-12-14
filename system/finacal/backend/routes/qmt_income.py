# -*- coding: utf-8 -*-
"""QMT 实盘收益的只读接口（数据层是 core/qmt_store 的每日本地快照）。

和东财那套 `/api/em/profit/api/*` 对齐，前端可以复用同一套渲染逻辑：

  GET  /api/qmt/profit/api           当前快照（资产 / 浮盈 / 当日盈亏 / 累计收益 / 持仓）
  GET  /api/qmt/profit/api/daily     每日序列（含 day_profit / cum_profit）
  GET  /api/qmt/profit/api/trend     曲线点  ?unit=ALL&mode=asset|profit|cum
  GET  /api/qmt/profit/api/monthly   月度汇总
  GET  /api/qmt/profit/api/yearly    年度汇总
  GET  /api/qmt/profit/api/status    缓存状态（排查用）
  GET/POST /api/qmt/profit/transfers 手工登记出入金（口径必需的，见 qmt_store 顶部）

`refresh=1` 强制重拉一次网关（平时读本地快照，不打网关）。
"""

from flask import Blueprint, jsonify, request

from core import qmt_store


def _refresh():
    return str(request.args.get('refresh') or '') in ('1', 'true', 'yes')


def create_qmt_income_blueprint():
    bp = Blueprint('qmt_income', __name__)

    @bp.route('/api/qmt/profit/api')
    def api_current():
        return jsonify({'code': 0, 'data': qmt_store.current()})

    @bp.route('/api/qmt/profit/api/daily')
    def api_daily():
        return jsonify({'code': 0, 'data': qmt_store.daily(force=_refresh())})

    @bp.route('/api/qmt/profit/api/trend')
    def api_trend():
        unit = request.args.get('unit') or 'ALL'
        mode = request.args.get('mode') or 'asset'
        if _refresh():
            qmt_store.snapshot(force=True)
        return jsonify({'code': 0, 'data': qmt_store.trend(unit, mode)})

    @bp.route('/api/qmt/profit/api/monthly')
    def api_monthly():
        if _refresh():
            qmt_store.snapshot(force=True)
        return jsonify({'code': 0, 'data': {'months': qmt_store.monthly()}})

    @bp.route('/api/qmt/profit/api/yearly')
    def api_yearly():
        if _refresh():
            qmt_store.snapshot(force=True)
        return jsonify({'code': 0, 'data': {'years': qmt_store.yearly()}})

    @bp.route('/api/qmt/profit/api/status')
    def api_status():
        return jsonify({'code': 0, 'data': qmt_store.status()})

    @bp.route('/api/qmt/profit/transfers', methods=['GET', 'POST'])
    def api_transfers():
        """出入金登记。没有这套流水，转入的钱会被算成当日盈利。"""
        if request.method == 'GET':
            return jsonify({'code': 0, 'data': {'transfers': qmt_store.list_transfers()}})
        body = request.get_json(silent=True) or {}
        ok, msg = qmt_store.add_transfer(
            body.get('date') or '', body.get('amount'), body.get('note') or '')
        return jsonify({'code': 0 if ok else 1, 'msg': msg})

    return bp
