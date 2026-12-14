#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""策略优化蓝图：/api/optimize/*

提供：
  - 模块/策略/参数空间查询（GET /modules, /strategies, /preview_grid）
  - 启动网格搜索（POST /run，异步）
  - 查询任务进度（GET /job/<job_id>）
  - 历史优化记录（GET /history, /run/<id>）

复用 predictor 的异步任务模式。
"""
from __future__ import annotations
import threading
import uuid
from datetime import datetime
from flask import Blueprint, jsonify, request
from core import strategy_optimizer as optimizer


def create_optimizer_blueprint(deps: dict) -> Blueprint:
    get_db = deps["get_db"]
    bp = Blueprint("optimizer", __name__)

    # ── 异步任务状态 ─────────────────────────────────────────────────────
    _jobs: dict = {}
    _job_lock = threading.Lock()
    _MAX_JOBS = 30

    def _create_job(meta: dict) -> str:
        job_id = uuid.uuid4().hex[:12]
        with _job_lock:
            if len(_jobs) >= _MAX_JOBS:
                done = [(jid, j) for jid, j in _jobs.items()
                        if j.get("status") in ("done", "error")]
                done.sort(key=lambda x: x[1].get("finished_at") or "")
                for jid, _ in done[:10]:
                    _jobs.pop(jid, None)
            _jobs[job_id] = {
                "job_id": job_id,
                "status": "pending",
                "progress": 0,
                "message": "排队中...",
                "result": None,
                "error": None,
                "meta": meta,
                "started_at": datetime.now().isoformat(timespec="seconds"),
                "finished_at": None,
            }
        return job_id

    def _update_job(job_id, **kwargs):
        with _job_lock:
            if job_id in _jobs:
                _jobs[job_id].update(kwargs)

    def _get_job(job_id):
        with _job_lock:
            return dict(_jobs.get(job_id)) if job_id in _jobs else None

    # ── 后台任务 ─────────────────────────────────────────────────────────
    def _run_optimize_job(job_id, module, strategy_id, param_grid,
                          start_date, end_date, init_cash,
                          ret_weight, dd_weight, max_drawdown):
        try:
            conn = get_db()
            try:
                optimizer.ensure_tables(conn)
                _update_job(job_id, status="running", progress=1, message="初始化...")

                def cb(p, msg):
                    _update_job(job_id, progress=p, message=msg)

                result = optimizer.grid_search(
                    conn, module, strategy_id, param_grid,
                    start_date, end_date, init_cash=init_cash,
                    progress_cb=cb,
                    ret_weight=ret_weight, dd_weight=dd_weight,
                    max_drawdown=max_drawdown,
                )
                # 持久化
                run_id = optimizer.save_run(conn, result)
                result['run_id'] = run_id
                _update_job(
                    job_id, status="done", progress=100,
                    message=f"完成：{result['n_combos']} 组，淘汰 {result.get('n_eliminated', 0)} 组，"
                            f"最优得分 {result['best']['metrics']['score'] if result.get('best') else 'N/A'}",
                    result=result,
                    finished_at=datetime.now().isoformat(timespec="seconds"),
                )
            finally:
                conn.close()
        except Exception as e:
            _update_job(
                job_id, status="error", error=str(e),
                message=f"失败: {e}",
                finished_at=datetime.now().isoformat(timespec="seconds"),
            )

    # ── 路由 ─────────────────────────────────────────────────────────────

    @bp.route("/api/optimize/modules")
    def api_modules():
        """返回所有可优化的模块。"""
        return jsonify({"code": 0, "data": [
            {"id": mid, "name": m["name"], "desc": m["desc"]}
            for mid, m in optimizer.MODULES.items()
        ]})

    @bp.route("/api/optimize/strategies")
    def api_strategies():
        """返回某模块下所有策略及参数 schema。

        Query: module=paper_strategy
        """
        module = request.args.get("module", "")
        strategies = optimizer.list_strategies(module)
        if not strategies:
            return jsonify({"code": 1, "msg": f"未知模块: {module}"}), 400
        return jsonify({"code": 0, "data": strategies})

    @bp.route("/api/optimize/preview_grid", methods=["POST"])
    def api_preview_grid():
        """预览网格组合数（不执行回测）。

        Body: {
          module, strategy_id,
          selected: {param_name: [v1, v2, ...]}  # 可选，空则自动生成
        }
        """
        req = request.get_json(force=True) or {}
        module = req.get("module", "")
        strategy_id = req.get("strategy_id", "")
        selected = req.get("selected", {})

        strategies = optimizer.list_strategies(module)
        schema = None
        for s in strategies:
            if s["id"] == strategy_id:
                schema = s["params"]
                break
        if schema is None:
            return jsonify({"code": 1, "msg": "策略不存在"}), 400

        # 若用户指定了 selected，只对选中的参数生成网格
        if selected:
            filtered = {k: v for k, v in schema.items() if k in selected}
            grid = optimizer.build_grid(filtered, selected)
        else:
            grid = optimizer.build_grid(schema, {})

        return jsonify({"code": 0, "data": {
            "n_combos": len(grid),
            "sample": grid[:5],
        }})

    @bp.route("/api/optimize/run", methods=["POST"])
    def api_run():
        """启动网格搜索（异步）。

        Body: {
          module, strategy_id,
          start_date, end_date,
          init_cash: 1000000,
          selected: {param_name: [v1, v2, ...]}  # 可选
        }

        Returns: 202 { job_id }
        """
        req = request.get_json(force=True) or {}
        module = req.get("module", "")
        strategy_id = req.get("strategy_id", "")
        start_date = req.get("start_date", "2025-01-01")
        end_date = req.get("end_date", "2026-07-15")
        init_cash = float(req.get("init_cash", 1_000_000))
        selected = req.get("selected", {})
        # 风控参数
        ret_weight = float(req.get("ret_weight", optimizer.DEFAULT_RET_WEIGHT))
        dd_weight = float(req.get("dd_weight", optimizer.DEFAULT_DD_WEIGHT))
        max_drawdown = float(req.get("max_drawdown", optimizer.DEFAULT_MAX_DRAWDOWN))

        # 构建参数网格
        strategies = optimizer.list_strategies(module)
        schema = None
        for s in strategies:
            if s["id"] == strategy_id:
                schema = s["params"]
                break
        if schema is None:
            return jsonify({"code": 1, "msg": "策略不存在"}), 400

        if selected:
            # 只优化用户选中的参数，其他用默认值
            filtered = {k: v for k, v in schema.items() if k in selected}
            varying_grid = optimizer.build_grid(filtered, selected)
            # 补全默认值
            defaults = {k: v["default"] for k, v in schema.items() if k not in selected}
            param_grid = [{**defaults, **g} for g in varying_grid]
        else:
            param_grid = optimizer.build_grid(schema, {})

        if not param_grid:
            return jsonify({"code": 1, "msg": "参数网格为空"}), 400

        job_id = _create_job({
            "module": module, "strategy_id": strategy_id,
            "n_combos": len(param_grid),
            "start_date": start_date, "end_date": end_date,
            "max_drawdown": max_drawdown,
        })
        threading.Thread(
            target=_run_optimize_job,
            args=(job_id, module, strategy_id, param_grid,
                  start_date, end_date, init_cash,
                  ret_weight, dd_weight, max_drawdown),
            daemon=True,
        ).start()
        return jsonify({
            "code": 0, "data": {"job_id": job_id, "n_combos": len(param_grid)},
        }), 202

    @bp.route("/api/optimize/job/<job_id>")
    def api_job(job_id):
        """查询任务进度。"""
        job = _get_job(job_id)
        if not job:
            return jsonify({"code": 1, "msg": "job not found"}), 404
        data = {k: v for k, v in job.items() if v is not None}
        return jsonify({"code": 0, "data": data})

    @bp.route("/api/optimize/history")
    def api_history():
        """历史优化记录。"""
        limit = int(request.args.get("limit", 20))
        conn = get_db()
        try:
            optimizer.ensure_tables(conn)
            runs = optimizer.list_runs(conn, limit)
            return jsonify({"code": 0, "data": runs})
        finally:
            conn.close()

    @bp.route("/api/optimize/run/<int:run_id>")
    def api_run_detail(run_id):
        """某次优化结果详情。"""
        conn = get_db()
        try:
            optimizer.ensure_tables(conn)
            run = optimizer.get_run(conn, run_id)
            if not run:
                return jsonify({"code": 1, "msg": "记录不存在"}), 404
            return jsonify({"code": 0, "data": run})
        finally:
            conn.close()

    return bp
