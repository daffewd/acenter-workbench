# -*- coding: utf-8 -*-
"""AI 多智能体决策 Blueprint。

提供 TradingAgents 多智能体分析的发起与进度查询接口：
- POST /api/agent/analyze          发起分析（symbol + date），返回 job_id
- GET  /api/agent/status/<job_id>  查询进度 / 最终决策与各环节报告

实际执行由 core.agent_analysis 管理：拉起 agent/tradingagents 独立 venv
的 runner 子进程，不把 langgraph 等依赖引入 finacal 后端环境。
"""

import re
import time

from flask import Blueprint, jsonify, request


def create_agent_analysis_blueprint(deps):
    """创建 AI 多智能体决策 Blueprint。

    Args:
        deps (dict): 依赖注入字典，需包含 `agent_analysis` 模块。
    """
    agent_bp = Blueprint('agent_analysis', __name__)
    agent_analysis = deps['agent_analysis']

    @agent_bp.route('/api/agent/analyze', methods=['POST'])
    def api_agent_analyze():
        """发起一次多智能体分析。

        Body: {"symbol": "600519", "name": "贵州茅台", "date": "2026-09-01"(可选)}
        """
        data = request.get_json(force=True, silent=True) or {}
        symbol = str(data.get('symbol') or '').strip()
        name = str(data.get('name') or '').strip()
        date = str(data.get('date') or '').strip() or time.strftime('%Y-%m-%d')

        if not re.fullmatch(r'\d{6}|\d{5}|[A-Za-z0-9.\-=\^]{1,12}', symbol):
            return jsonify({"code": 1, "msg": "请输入有效代码：A股 6 位 / 港股 5 位 / 美股代码（如 NVDA）"}), 400
        if not re.fullmatch(r'\d{4}-\d{2}-\d{2}', date):
            return jsonify({"code": 1, "msg": "日期格式应为 YYYY-MM-DD"}), 400

        try:
            job = agent_analysis.start_analysis(symbol, name=name, date=date)
        except RuntimeError as e:
            return jsonify({"code": 1, "msg": str(e)}), 409
        return jsonify({"code": 0, "msg": "ok", "data": job})

    @agent_bp.route('/api/agent/status/<job_id>')
    def api_agent_status(job_id):
        """查询分析作业进度与结果。"""
        job = agent_analysis.get_status(job_id)
        if not job:
            return jsonify({"code": 1, "msg": "作业不存在"}), 404
        return jsonify({"code": 0, "msg": "ok", "data": job})

    return agent_bp
