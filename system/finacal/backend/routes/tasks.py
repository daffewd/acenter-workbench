# -*- coding: utf-8 -*-
"""定时任务 Tab Blueprint。

聚合展示 finacal 的数据拉取定时任务与数据缺口，支持：
- GET  /api/tasks/overview   任务状态 + 数据新鲜度概览（轻量查询，避免大表全扫）
- POST /api/tasks/run        立即执行指定任务（daily_snapshot / qfq_daily_refresh）
- POST /api/tasks/toggle     启用/禁用指定定时任务
- POST /api/tasks/repair     一键补齐最近缺失数据（增量刷新日K线 + 补今日快照）
- POST /api/tasks/cancel     取消运行中的 qfq 刷新任务

具体执行逻辑留在 routes/qfq.py（通过 task_registry 共享闭包内状态/函数），本层只做聚合。
"""

import time
from datetime import datetime

from flask import Blueprint, jsonify, request


def create_tasks_blueprint(deps):
    """创建定时任务 Blueprint。

    Args:
        deps (dict): 依赖字典：
            get_db (callable):        DB 连接工厂。
            task_registry (dict):     qfq blueprint 注册的共享任务状态与函数。
    """
    get_db = deps['get_db']
    registry = deps['task_registry']

    tasks_bp = Blueprint('tasks', __name__)

    # 轻量 DB 统计缓存
    _stat_cache = {'ts': 0.0, 'qfq_max': None, 'qfq_syms': 0}

    def _db_stat():
        """qfq_daily 新鲜度：最新日期 + 最新一天覆盖了多少只。

        说明:
            原来这里是 SELECT MAX(date), COUNT(DISTINCT symbol) FROM qfq_daily。
            那张表 4.47GB，实测 COUNT(DISTINCT symbol) 要 35 秒，缓存过期后第一个
            请求就把 /api/tasks/overview 卡死（前端「任务中心」一直转圈）。
            改成走 idx_qfq_date 只数最新一天：0.01 秒，而且「最新一天覆盖多少只」
            本来就比「历史累计出现过多少只」更能反映补数是否完整。
        """
        now = time.time()
        if not _stat_cache['ts'] or now - _stat_cache['ts'] > 120:
            try:
                conn = get_db()
                c = conn.cursor()
                c.execute("SELECT MAX(date) FROM qfq_daily")
                row = c.fetchone()
                qfq_max = row[0] if row else None
                qfq_syms = 0
                if qfq_max:
                    c.execute("SELECT COUNT(*) FROM qfq_daily WHERE date = ?", (qfq_max,))
                    r2 = c.fetchone()
                    qfq_syms = r2[0] if r2 and r2[0] else 0
                _stat_cache.update({'ts': now, 'qfq_max': qfq_max, 'qfq_syms': qfq_syms})
                conn.close()
            except Exception:
                pass
        return dict(_stat_cache)

    def _derived_stat(c):
        """两张派生表的最新日期（选股策略能走预计算快路径的前提）。传入已开的 cursor。

        为什么要暴露这两个数：这两张表以前只有手动 POST 构建接口、没有定时任务，实际
        停在 2026-07-16、落后 qfq_daily 35 个交易日，_check_indicator_table_ready() 对
        最新交易日返回 False，四个选股策略全部回落到实时计算慢路径——而任务中心
        根本看不出来。只取 MAX(date)：两表 PK 都是 (date, symbol)，走覆盖索引 0ms；
        千万别顺手加 COUNT(DISTINCT date)，328 万行上实测 276ms / 515ms。
        """
        out = {'momentum': None, 'indicator': None}
        for key, table in (('momentum', 'stock_momentum_daily'),
                           ('indicator', 'stock_indicator_daily')):
            try:
                c.execute("SELECT MAX(date) FROM " + table)
                row = c.fetchone()
                out[key] = row[0] if row and row[0] else None
            except Exception:
                pass   # 表还没建过
        return out

    def _job_view(job_id, name, schedule, sched, snap=None, extra=None):
        """组装单个定时任务的展示信息。

        Args:
            extra (dict|None): 额外覆盖字段。qfq_daily_refresh 的 enabled/next_run 得从
                APScheduler 取，但运行状态在 _qfq_job 和执行历史里，两边得分开取再合并。
        """
        view = {
            "id": job_id, "name": name, "schedule": schedule,
            "enabled": False, "next_run": None,
        }
        if snap is not None:  # daily_snapshot 兼容旧状态字典
            view.update({
                "enabled": bool(snap.get("enabled")),
                "next_run": snap.get("next_run"),
                "last_run": snap.get("last_run"),
                "last_status": snap.get("last_status"),
                "last_message": snap.get("last_message"),
                "last_rows": snap.get("last_rows", 0),
            })
        elif sched is not None:
            try:
                job = sched.get_job(job_id)
                if job is not None:
                    nxt = getattr(job, "next_run_time", None)
                    view["enabled"] = nxt is not None
                    if nxt is not None:
                        view["next_run"] = nxt.astimezone().isoformat(timespec="seconds")
            except Exception:
                pass
        if extra:
            view.update(extra)
        # 统一透出 running：前端卡片、重启前的「有任务在写库」闸门都靠它。
        # 不能直接读 snap 里的 running：qfq 卡片的运行态在 extra 里（last_status="running"），
        # snap 卡片各自维护，两边形状不一样。以摊平后的 last_status 为唯一判据。
        view["running"] = (view.get("last_status") == "running")
        return view

    def _picker_status_view(job):
        """派生表构建卡片的运行态。

        running 时必须盖掉 last_status：_picker_build_job 只在收尾的 finally 里写
        last_status，构建期间它还停在上一次的值，卡片会显示成「上次成功」——
        正在跑的几分钟里完全看不出来（qfq 卡片当年就是这个问题，用
        _qfq_status_view 修的，这里照同样的思路补上）。
        """
        v = dict(job)
        if v.get("running"):
            v["last_status"] = "running"
            v["last_message"] = v.get("cur_message") or "正在增量构建派生表…"
        return v

    def _hist_status_view(job_id):
        """从执行历史取某任务最近一次结果（跑在独立小库里，重启后仍在）。

        用于挂在 predictor 调度器上的 QMT 任务卡片：它们的 enabled/next_run 从
        APScheduler 取，last_* 得从执行历史取，两边分开再合并。
        """
        try:
            from core import task_history
            rows = task_history.recent(limit=1, job_id=job_id)
        except Exception:
            rows = []
        if not rows:
            return {}
        last = rows[0]
        return {
            "last_run": last.get("finished_at") or last.get("started_at"),
            "last_status": last.get("status"),
            "last_message": last.get("message") or "",
            "last_rows": last.get("rows") or 0,
        }

    def _qfq_status_view(job):
        """把日K补数的运行状态摊成任务卡片要的 last_* 字段。

        以前这个卡片只有 enabled/next_run，运行中既不显示进度也不显示上次结果，
        看上去就像根本没执行过。「是否在跑」以 _qfq_job 为准（它只活在当前进程里），
        「上次结果」以执行历史为准（重启后还在）。
        """
        if job.get("running"):
            done = int(job.get("done") or 0)
            total = int(job.get("total") or 0)
            cur = job.get("current")
            return {
                "last_run": job.get("started_at"),
                "last_status": "running",
                "last_message": "正在增量补数 %s/%s 只%s" % (
                    done, total, "（当前 %s）" % cur if cur else ""),
                "last_rows": done,
            }
        try:
            from core import task_history
            rows = task_history.recent(limit=1, job_id="qfq_daily_refresh")
        except Exception:
            rows = []
        if not rows:
            return {}
        last = rows[0]
        return {
            "last_run": last.get("finished_at") or last.get("started_at"),
            "last_status": last.get("status"),
            "last_message": last.get("message") or "",
            "last_rows": last.get("rows") or 0,
        }

    def _us_status_view(job):
        """美股同步卡片：跑中显示进度，否则取执行历史最近一次结果。"""
        if job.get("running"):
            done = int(job.get("done") or 0)
            total = int(job.get("total") or 0)
            stage = job.get("stage") or ""
            return {
                "last_run": job.get("started_at"),
                "last_status": "running",
                "last_message": "正在同步 %s/%s 条%s" % (
                    done, total, "（%s）" % stage if stage else ""),
                "last_rows": done,
            }
        return _hist_status_view("us_daily_sync")

    def _qfq_progress(job):
        """给 qfq_job 补上 pct / eta_seconds。

        前端进度条读的就是这两个字段，而后端从来没算过，所以即使手动补数
        进度条也恒为 0%、从不显示剩余时间。
        """
        out = dict(job)
        total = int(out.get("total") or 0)
        done = int(out.get("done") or 0)
        out["pct"] = round(done * 100.0 / total, 1) if total else 0.0
        out["eta_seconds"] = None
        if out.get("running") and total and done and out.get("started_at"):
            try:
                started = datetime.fromisoformat(str(out["started_at"]))
                elapsed = (datetime.now() - started).total_seconds()
                if elapsed > 5:
                    out["eta_seconds"] = int(elapsed / done * (total - done))
            except Exception:
                pass
        return out

    @tasks_bp.route('/api/tasks/overview')
    def api_tasks_overview():
        """定时任务 + 数据新鲜度概览。"""
        sched_holder = registry.get('scheduler_holder', [None])
        sched = sched_holder[0] if sched_holder else None

        def _sched_next_run(job_id):
            """从调度器取 next_run（snap 路径的卡片不会自己刷新它）。"""
            try:
                job = sched.get_job(job_id)
                nxt = getattr(job, "next_run_time", None)
                return nxt.astimezone().isoformat(timespec="seconds") if nxt else None
            except Exception:
                return None

        snap = registry.get('snapshot_job') or {}
        qfq_job = registry.get('qfq_job') or {}
        watchdog_job = registry.get('watchdog_job') or {}
        predictor_job = registry.get('predictor_job') or {}
        picker_build_job = registry.get('picker_build_job') or {}
        us_sync_job = registry.get('us_sync_job') or {}
        us_watchdog_job = registry.get('us_watchdog_job') or {}
        us_predict_job = registry.get('us_predict_job') or {}
        # 验证任务挂在 predictor 蓝图自己的调度器上，不在 qfq 那个里
        pred_verify_holder = registry.get('predictor_verify_scheduler') or [None]
        pred_verify_sched = pred_verify_holder[0] if pred_verify_holder else None
        pred_verify_job = registry.get('predictor_verify_job') or {}

        stat = _db_stat()
        snap_max = None
        us_max = None
        derived = {'momentum': None, 'indicator': None}
        try:
            conn = get_db()
            c = conn.cursor()
            c.execute("SELECT MAX(date) FROM daily_snapshot")
            row = c.fetchone()
            snap_max = row[0] if row and row[0] else None
            derived = _derived_stat(c)   # 复用同一个连接，不额外开
            try:
                # 美股日K最新交易日（走 idx_us_daily_date 索引端点，毫秒级）
                c.execute("SELECT MAX(date) FROM us_daily")
                row = c.fetchone()
                us_max = row[0] if row and row[0] else None
            except Exception:
                pass
            conn.close()
        except Exception:
            pass

        return jsonify({"code": 0, "msg": "ok", "data": {
            "jobs": [
                _job_view("daily_snapshot", "每日自动拉取全 A 快照", "每交易日 15:35",
                          sched, snap=snap),
                _job_view("qfq_daily_refresh", "每日增量更新日K线", "每交易日 16:30",
                          sched, extra=_qfq_status_view(qfq_job)),
                _job_view("data_freshness_watchdog", "数据新鲜度看门狗",
                          "每 30 分钟（当日数据落后即补跑）",
                          sched, snap=watchdog_job),
                _job_view("predictor_generate", "涨停预测生成+飞书推送", "日K线拉完后自动",
                          None, snap=dict(predictor_job)),
                _job_view("predictor_verify", "涨停预测验证（命中率刷新）",
                          "每交易日 18:00（日K线拉完后自动复验，幂等）",
                          pred_verify_sched, extra=dict(pred_verify_job)),
                _job_view("picker_build", "派生表增量构建（动量+指标）",
                          "日K线拉完后自动（错峰 3 分钟）",
                          None, snap=_picker_status_view(picker_build_job)),
                # QMT 策略模拟交易：挂在 predictor 自己的调度器上
                _job_view("qmt_paper_daily", "QMT 模拟交易闭环（paper 模式）",
                          "每交易日 17:05（日K线拉完后自动链式触发）",
                          pred_verify_sched,
                          extra=_hist_status_view("qmt_paper_daily")),
                _job_view("qmt_auto_refresh_equity", "QMT 策略权益快照",
                          "每交易日 15:05",
                          pred_verify_sched,
                          extra=_hist_status_view("qmt_auto_refresh_equity")),
                # 美股管线：同步任务挂在 qfq 的调度器上（cron 周二~周六 08:30）
                _job_view("us_daily_sync", "美股快照同步（美收盘后）",
                          "北京时间周二~周六 08:30",
                          sched, extra=_us_status_view(us_sync_job)),
                _job_view("us_daily_watchdog", "美股数据新鲜度看门狗",
                          "每小时（美股有落后交易日即补同步）",
                          sched, snap=us_watchdog_job,
                          extra={"next_run": _sched_next_run("us_daily_watchdog")}),
                _job_view("us_predict", "美股动量预测（同步后自动生成+验证）",
                          "美股同步/回填完成后自动（链式）",
                          None, extra={**_hist_status_view("us_predict"),
                                       "enabled": bool(us_predict_job.get("enabled", True))}),
            ],
            "data_status": {
                "qfq_max_date": stat['qfq_max'],
                "qfq_symbols": stat['qfq_syms'],
                "snapshot_max_date": snap_max,
                "momentum_max_date": derived['momentum'],
                "indicator_max_date": derived['indicator'],
                "us_max_date": us_max,
            },
            "qfq_job": _qfq_progress(qfq_job),
            "server_time": datetime.now().isoformat(timespec="seconds"),
        }})

    @tasks_bp.route('/api/tasks/run', methods=['POST'])
    def api_tasks_run():
        """立即执行指定任务。Body: {"job_id": "daily_snapshot"|"qfq_daily_refresh"}"""
        job_id = (request.get_json(silent=True) or {}).get('job_id', '')
        if job_id == 'daily_snapshot':
            fn = registry.get('run_snapshot_now')
            if not fn:
                return jsonify({"code": 1, "msg": "任务不可用"}), 400
            fn()
            return jsonify({"code": 0, "msg": "已触发立即执行（异步）"})
        if job_id == 'qfq_daily_refresh':
            view = registry.get('qfq_refresh_view')
            if not view:
                return jsonify({"code": 1, "msg": "任务不可用"}), 400
            resp, code = view()   # 复用 qfq blueprint 的刷新入口（默认增量模式）
            body = resp.get_json(silent=True) if hasattr(resp, 'get_json') else {}
            msg = body.get('msg') or body.get('error') or (
                "已启动补数任务（%s 只）" % body.get('total') if body.get('started') else "已触发")
            return jsonify({"code": 0 if code in (200, 202) else 1, "msg": msg,
                            "data": body}), (200 if code in (200, 202) else code)
        if job_id == 'predictor_generate':
            fn = registry.get('predictor_generate_now')
            if not fn:
                return jsonify({"code": 1, "msg": "任务不可用"}), 400
            fn("manual")   # 异步：生成全部策略预测（幂等）并推送飞书
            return jsonify({"code": 0, "msg": "已触发预测生成+飞书推送（异步）"})
        if job_id == 'predictor_verify':
            fn = registry.get('predictor_verify_now')
            if not fn:
                return jsonify({"code": 1, "msg": "任务不可用"}), 400
            fn("manual")   # 异步：遍历近期未完成批次，幂等复验
            return jsonify({"code": 0, "msg": "已触发行情验证（异步，稍后刷新页面看结果）"})
        if job_id == 'data_freshness_watchdog':
            fn = registry.get('watchdog_now')
            if not fn:
                return jsonify({"code": 1, "msg": "任务不可用"}), 400
            fn()   # 异步：自检当日数据，落后就直接补跑
            return jsonify({"code": 0, "msg": "已触发数据自检（落后会自动补跑，稍后看任务历史）"})
        if job_id == 'qmt_paper_daily':
            fn = registry.get('qmt_paper_now')
            if not fn:
                return jsonify({"code": 1, "msg": "任务不可用"}), 400
            fn()   # 异步：paper 模式下的本地模拟闭环（幂等，当日重复跑不会重复成交）
            return jsonify({"code": 0,
                            "msg": "已触发 QMT 模拟交易闭环（异步，"
                                   "仅 paper 模式有动作；稍后刷新看交易记录）"})
        if job_id == 'us_daily_sync':
            fn = registry.get('us_sync_now')
            if not fn:
                return jsonify({"code": 1, "msg": "任务不可用"}), 400
            r = fn("manual") or {}
            if r.get("skipped") == "running":
                return jsonify({"code": 1, "msg": "已有一次同步在跑，请等它完成"}), 409
            return jsonify({"code": 0,
                            "msg": "已触发美股快照同步（异步，全市场约 2~3 分钟）",
                            "data": r})
        if job_id == 'us_daily_watchdog':
            fn = registry.get('us_watchdog_now')
            if not fn:
                return jsonify({"code": 1, "msg": "任务不可用"}), 400
            fn()   # 异步：自检美股数据，落后就直接补同步
            return jsonify({"code": 0, "msg": "已触发美股数据自检（落后会自动补同步，稍后看任务历史）"})
        if job_id == 'us_predict':
            fn = registry.get('us_predict_now')
            if not fn:
                return jsonify({"code": 1, "msg": "任务不可用"}), 400
            if fn("manual") is False:
                return jsonify({"code": 1, "msg": "已有预测任务在跑，请等它完成"}), 409
            return jsonify({"code": 0,
                            "msg": "已触发美股动量预测（异步：先验证历史批次，"
                                   "再生成最新榜单；首次训练约 1~2 分钟）"})
        if job_id == 'picker_build':
            fn = registry.get('picker_build_now')
            if not fn:
                return jsonify({"code": 1, "msg": "任务不可用"}), 400
            r = fn("manual") or {}
            if r.get("skipped") == "running":
                return jsonify({"code": 1, "msg": "已有一个构建在跑，请等它完成"}), 409
            return jsonify({"code": 0, "msg": "已触发派生表增量构建（异步）",
                            "data": r})
        return jsonify({"code": 1, "msg": f"未知任务: {job_id}"}), 400

    @tasks_bp.route('/api/tasks/toggle', methods=['POST'])
    def api_tasks_toggle():
        """启用/禁用指定定时任务。Body: {"job_id": ..., "enabled": bool}"""
        body = request.get_json(silent=True) or {}
        job_id = body.get('job_id', '')
        enabled = bool(body.get('enabled'))
        if job_id == 'daily_snapshot':
            # 兼容旧开关逻辑：快照任务用 snapshot_job['enabled'] 控制
            snap = registry.get('snapshot_job')
            if snap is None:
                return jsonify({"code": 1, "msg": "任务不可用"}), 400
            snap['enabled'] = enabled
            ok, msg = registry['toggle_job'](job_id, enabled) if registry.get('toggle_job') \
                else (False, "任务不可用")
            return jsonify({"code": 0 if ok else 1, "msg": msg,
                            "data": dict(snap)})
        if job_id == 'qfq_daily_refresh':
            if not registry.get('toggle_job'):
                return jsonify({"code": 1, "msg": "任务不可用"}), 400
            ok, msg = registry['toggle_job'](job_id, enabled)
            return jsonify({"code": 0 if ok else 1, "msg": msg})
        if job_id == 'us_daily_sync':
            # 开/关都落盘到 task_settings（重启后由 routes/us.py _build_schedulers 恢复），
            # 再实时 pause/resume 调度器里的 job
            from core import task_settings
            task_settings.save({'us_daily_sync': {'enabled': enabled}})
            if not registry.get('toggle_job'):
                return jsonify({"code": 1, "msg": "任务不可用"}), 400
            ok, msg = registry['toggle_job'](job_id, enabled)
            return jsonify({"code": 0 if ok else 1, "msg": msg})
        if job_id == 'us_daily_watchdog':
            if not registry.get('toggle_job'):
                return jsonify({"code": 1, "msg": "任务不可用"}), 400
            ok, msg = registry['toggle_job'](job_id, enabled)
            uwjob = registry.get('us_watchdog_job') or {}
            uwjob['enabled'] = enabled
            return jsonify({"code": 0 if ok else 1, "msg": msg, "data": dict(uwjob)})
        if job_id == 'data_freshness_watchdog':
            # 开关只 pause/resume 调度器里的 job，不动数据；关掉只是不再自动兜底补跑
            if not registry.get('toggle_job'):
                return jsonify({"code": 1, "msg": "任务不可用"}), 400
            ok, msg = registry['toggle_job'](job_id, enabled)
            wjob = registry.get('watchdog_job') or {}
            wjob['enabled'] = enabled
            return jsonify({"code": 0 if ok else 1, "msg": msg, "data": dict(wjob)})
        if job_id == 'predictor_generate':
            pred_job = registry.get('predictor_job')
            if pred_job is None:
                return jsonify({"code": 1, "msg": "任务不可用"}), 400
            pred_job['enabled'] = enabled
            return jsonify({"code": 0,
                            "msg": "已启用" if enabled else "已禁用（链式触发时跳过，手动执行仍可用）",
                            "data": dict(pred_job)})
        if job_id == 'predictor_verify':
            vjob = registry.get('predictor_verify_job')
            if vjob is None:
                return jsonify({"code": 1, "msg": "任务不可用"}), 400
            apply_fn = registry.get('predictor_apply_verify_settings')
            if apply_fn:
                # 顺带把开关落盘，否则重启后又变回 task_settings.json 里的旧值
                from core import task_settings
                cur = task_settings.load().get('predictor_verify') or {}
                task_settings.save({'predictor_verify': {'enabled': enabled}})
                ok, msg = apply_fn(enabled, cur.get('time') or '18:00')
            else:
                vjob['enabled'] = enabled
                ok, msg = True, ("已启用" if enabled else "已禁用")
            return jsonify({"code": 0 if ok else 1, "msg": msg, "data": dict(vjob)})
        if job_id == 'us_predict':
            pjob = registry.get('us_predict_job')
            if pjob is None:
                return jsonify({"code": 1, "msg": "任务不可用"}), 400
            pjob['enabled'] = enabled
            return jsonify({"code": 0,
                            "msg": "已启用" if enabled else "已禁用（链式触发时跳过，手动执行仍可用）",
                            "data": {k: v for k, v in dict(pjob).items() if k != "result"}})
        if job_id == 'picker_build':
            build_job = registry.get('picker_build_job')
            if build_job is None:
                return jsonify({"code": 1, "msg": "任务不可用"}), 400
            build_job['enabled'] = enabled
            return jsonify({"code": 0,
                            "msg": "已启用" if enabled else "已禁用（链式触发时跳过，手动执行仍可用）",
                            "data": dict(build_job)})
        return jsonify({"code": 1, "msg": f"未知任务: {job_id}"}), 400

    @tasks_bp.route('/api/tasks/repair', methods=['POST'])
    def api_tasks_repair():
        """一键补齐最近缺失数据：增量刷新 qfq 日K线 + 补拉今日/最新快照（并行异步）。"""
        results = {}
        # 1) qfq 日K线增量刷新（backfill_symbol 自动从各股票 max_date+1 开始拉）
        view = registry.get('qfq_refresh_view')
        if view:
            try:
                resp, code = view()
                body = resp.get_json(silent=True) if hasattr(resp, 'get_json') else {}
                results['qfq_refresh'] = {
                    "ok": code in (200, 202),
                    "started": body.get('started', False),
                    "msg": body.get('msg') or body.get('error') or "已触发",
                }
            except Exception as e:
                results['qfq_refresh'] = {"ok": False, "msg": str(e)[:200]}
        # 2) 全 A 快照补拉（内部自带"今日已有则跳过"判断）
        fn = registry.get('run_snapshot_now')
        if fn:
            try:
                fn()
                results['snapshot'] = {"ok": True, "msg": "已触发（今日已有快照会自动跳过）"}
            except Exception as e:
                results['snapshot'] = {"ok": False, "msg": str(e)[:200]}
        return jsonify({"code": 0, "msg": "补数已触发", "data": results})

    @tasks_bp.route('/api/tasks/cancel', methods=['POST'])
    def api_tasks_cancel():
        """取消运行中的 qfq 补数任务。"""
        qfq_job = registry.get('qfq_job') or {}
        if not qfq_job.get('running'):
            return jsonify({"code": 1, "msg": "当前无运行中的补数任务"}), 409
        qfq_job['cancel'] = True
        return jsonify({"code": 0, "msg": "已请求取消（完成当前股票后退出）"})

    # ── 数据拉取设置 ────────────────────────────────────────────────────────

    @tasks_bp.route('/api/tasks/settings', methods=['GET'])
    def api_tasks_settings_get():
        """返回数据拉取设置（与默认值合并）。"""
        from core import task_settings
        return jsonify({"code": 0, "msg": "ok", "data": task_settings.load()})

    @tasks_bp.route('/api/tasks/settings', methods=['POST'])
    def api_tasks_settings_save():
        """保存数据拉取设置并实时应用到调度器。

        Body: {"daily_snapshot": {"enabled": true, "time": "15:35"},
               "qfq_daily_refresh": {"enabled": true, "time": "16:30", "qps": 7.0}}
        enabled 变更 → toggle；time 变更 → reschedule；qps 下次任务启动时读取。
        """
        from core import task_settings
        body = request.get_json(silent=True) or {}
        saved = task_settings.save(body)
        if saved is None:
            return jsonify({"code": 1, "msg": "设置写入失败（检查 backend/data/ 可写性）"}), 500

        applied, errors = [], []
        toggle = registry.get('toggle_job')
        sched_holder = registry.get('scheduler_holder') or [None]
        sched = sched_holder[0]
        for job_id, conf in saved.items():
            # 验证任务挂在 predictor 自己的调度器上，启停 + 改时间都得走它自己的入口；
            # 走下面的通用 toggle/reschedule 只会报 "No job by the id was found"。
            if job_id == 'predictor_verify':
                apply_fn = registry.get('predictor_apply_verify_settings')
                if apply_fn:
                    try:
                        ok, msg = apply_fn(bool(conf.get('enabled')), conf.get('time'))
                        (applied if ok else errors).append("predictor_verify: %s" % msg)
                    except Exception as e:
                        errors.append("predictor_verify 应用失败: %s" % e)
                continue
            # enabled：实时启停
            if toggle is not None:
                try:
                    ok, msg = toggle(job_id, bool(conf.get('enabled')))
                    (applied if ok else errors).append("%s 启停: %s" % (job_id, msg))
                except Exception as e:
                    errors.append("%s 启停失败: %s" % (job_id, e))
            # time：重设 cron 触发器
            if sched is not None:
                try:
                    from apscheduler.triggers.cron import CronTrigger
                    h, m = str(conf.get('time') or '').split(':')
                    # 美股交易日是本地周一~五，收盘 16:00 ET 已是北京次日凌晨，
                    # 同步触发日固定为周二~周六（北京时间口径）
                    dow = 'tue-sat' if job_id == 'us_daily_sync' else 'mon-fri'
                    sched.reschedule_job(job_id, trigger=CronTrigger(
                        hour=int(h), minute=int(m), day_of_week=dow))
                    applied.append("%s 时间: %s" % (job_id, conf.get('time')))
                except Exception as e:
                    errors.append("%s 改时间失败: %s" % (job_id, e))
        msg = "已保存并应用" + ("；" + "；".join(errors) if errors else "")
        return jsonify({"code": 0 if not errors else 1, "msg": msg,
                        "data": {"settings": saved, "applied": applied}})

    # ── 执行历史 ────────────────────────────────────────────────────────────

    @tasks_bp.route('/api/tasks/history')
    def api_tasks_history():
        """最近任务执行记录（新→旧，默认 30 条，可 ?limit= / ?job_id= 过滤）。"""
        from core import task_history
        try:
            limit = max(1, min(100, int(request.args.get('limit', 30))))
        except Exception:
            limit = 30
        rows = task_history.recent(limit=limit, job_id=request.args.get('job_id') or None)
        return jsonify({"code": 0, "msg": "ok", "data": {"runs": rows}})

    return tasks_bp
