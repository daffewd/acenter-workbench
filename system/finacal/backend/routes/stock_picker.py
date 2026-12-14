#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""选股策略蓝图：/api/picker/*

提供 4 个全市场选股策略的回测、历史、明细、对比接口。
与 /api/paper/* 的区别：paper 是固定标的池选时，picker 是全市场动态选股。

回测为 CPU/IO 密集型任务（全市场 SQL 扫描），采用异步任务模式：
  - POST /api/picker/run 立即返回 job_id（HTTP 202）
  - GET  /api/picker/job/<job_id> 轮询进度
"""
from __future__ import annotations
import threading
import uuid
from datetime import datetime
from flask import Blueprint, jsonify, request

from core import stock_picker


def create_picker_blueprint(deps: dict) -> Blueprint:
    get_db = deps["get_db"]
    # 共享任务注册表：把派生表构建暴露给 qfq 数据链（补完数后链式触发）与定时任务 tab。
    # 可选：不传也能跑（向后兼容），只是拿不到链式触发。
    task_registry = deps.get("task_registry") if isinstance(deps.get("task_registry"), dict) else {}
    bp = Blueprint("picker", __name__)

    # ── 异步任务状态 ─────────────────────────────────────────────────────
    # job_id -> {job_id, type, status, progress, message, result, error, ...}
    _jobs: dict = {}
    _job_lock = threading.Lock()
    _MAX_JOBS = 50

    def _create_job(job_type: str, meta: dict | None = None) -> str:
        job_id = uuid.uuid4().hex[:12]
        with _job_lock:
            # 清理旧任务
            if len(_jobs) >= _MAX_JOBS:
                done = [(jid, j) for jid, j in _jobs.items()
                        if j.get("status") in ("done", "error")]
                done.sort(key=lambda x: x[1].get("finished_at") or "")
                for jid, _ in done[:len(done) - _MAX_JOBS + 10]:
                    _jobs.pop(jid, None)
            _jobs[job_id] = {
                "job_id": job_id,
                "type": job_type,
                "status": "pending",
                "progress": 0,
                "message": "排队中...",
                "result": None,
                "error": None,
                "meta": meta or {},
                "started_at": datetime.now().isoformat(timespec="seconds"),
                "finished_at": None,
            }
        return job_id

    def _update_job(job_id: str, **kwargs):
        with _job_lock:
            if job_id in _jobs:
                _jobs[job_id].update(kwargs)

    def _get_job(job_id: str) -> dict | None:
        with _job_lock:
            return dict(_jobs.get(job_id)) if job_id in _jobs else None

    # ── 派生表构建任务（qfq 补数后链式触发 + 定时任务 tab 手动执行）───────────
    # 与 _jobs 的区别：_jobs 是前端轮询的一次性回测/构建任务；这个是常驻状态卡片，
    # 字段照抄 predictor 蓝图的 _predictor_job（enabled/last_*），任务中心直接读。
    _picker_build_job = {
        "enabled": True,
        "running": False,
        "last_run": None, "last_status": None,
        "last_message": "", "last_rows": 0,
        "cur_message": "",   # 构建期间的实时进度；任务卡片靠它才看得出正在跑
    }
    _picker_build_lock = threading.Lock()

    def run_picker_build(trigger="manual"):
        """增量构建两张派生表：动量排名 stock_momentum_daily + 综合指标 stock_indicator_daily。

        为什么必须有这个：两张表原来只有手动 POST 接口，没人点就一直停在旧日期。
        实测它们停在 2026-07-16、落后 qfq_daily 35 个交易日，_check_indicator_table_ready()
        对最新交易日返回 False，四个选股策略全部回落到实时计算的慢路径 —— 这才是
        「选股页慢」的真因，跟数据库选型无关。

        触发源：
          - qfq 补数完成后的链式触发（trigger="chain_*"，排在预测生成之后）
          - 定时任务 tab 手动执行（trigger="manual"）
        内部起线程异步执行，立即返回摘要 dict；结果记入 task_history。
        两张表都是增量的（build_* 自己按 MAX(date) 推后起点），周末或无新交易日
        跑一次就是一句「已是最新」，所以不加周末跳过。
        """
        from core import task_history
        if trigger != "manual" and not _picker_build_job.get("enabled", True):
            return {"skipped": "disabled"}
        with _picker_build_lock:
            if _picker_build_job.get("running"):
                # SQLite 单写者：同一时刻只允许一个构建在写，否则两边抢写锁互卡
                return {"skipped": "running"}
            _picker_build_job["running"] = True

        t0 = datetime.now().isoformat(timespec="seconds")
        job_id = _create_job("build_derived", {"trigger": trigger})

        def _run():
            rows = 0
            status, msg = "fail", ""
            try:
                conn = get_db()
                try:
                    conn.execute("PRAGMA journal_mode=WAL")
                    conn.execute("PRAGMA synchronous=NORMAL")
                    # 链式触发时预测生成可能还在写（LLM 调用动辄几十秒），而 get_db 的
                    # busy timeout 只有 10 秒 —— 撞上就 "database is locked" 整个构建白跑。
                    conn.execute("PRAGMA busy_timeout=60000")
                    # 512MB：手动构建接口用 2GB，那是为「从零全量重建、当时没别的
                    # 在跑」定的；这里只动一个增量窗口（预热 60 自然日 + 新交易日），
                    # 且链式触发时 qfq 补数连接还开着占 256MB，别在只剩几 GB 空闲内存
                    # 的机器上挤。
                    conn.execute("PRAGMA cache_size=-524288")
                    # _create_job 给的初始状态是 pending，不显式翻成 running 的话
                    # 前端进度条会一直停在「排队中...」。
                    _update_job(job_id, status="running")

                    def _note(pct, m):
                        """进度写两处：_jobs 给前端轮询的进度条，cur_message 给任务中心
                        卡片 —— 卡片只读 last_*，而 last_status 构建期间还是上一次的
                        值，不写 cur_message 就看不出正在干到哪一步。"""
                        _update_job(job_id, progress=pct, message=m)
                        _picker_build_job["cur_message"] = m

                    _note(2, "构建动量表...")

                    def cb_mom(pct, m):
                        _note(int(pct * 0.45), m)

                    mom = stock_picker.build_momentum_table(conn, progress_cb=cb_mom)
                    _note(48, "构建指标表...")

                    def cb_ind(pct, m):
                        _note(48 + int(pct * 0.5), m)

                    ind = stock_picker.build_indicator_table(conn, progress_cb=cb_ind)

                    # 构建完直接对一下三个 MAX(date)：派生表是不是真跟上了 qfq_daily，
                    # 光看 built 数字看不出来（都是走覆盖索引的 0ms 查询）。
                    c = conn.cursor()
                    c.execute("SELECT (SELECT MAX(date) FROM stock_momentum_daily),"
                              " (SELECT MAX(date) FROM stock_indicator_daily),"
                              " (SELECT MAX(date) FROM qfq_daily)")
                    m_max, i_max, q_max = c.fetchone()
                    rows = int(mom.get("built") or 0)
                    lag = [n for n, v in (("动量", m_max), ("指标", i_max)) if v != q_max]
                    status = "ok"
                    msg = ("动量 %s 天、指标 %s 只×%s 天；派生表 %s/%s，qfq %s"
                           % (rows, ind.get("built_symbols", 0), ind.get("n_dates", 0),
                              m_max, i_max, q_max))
                    if lag:
                        status = "partial"
                        msg += "；[!] %s表未跟上" % "、".join(lag)
                    _update_job(job_id, status="done" if status == "ok" else "error",
                                progress=100, message=msg,
                                result={"momentum": mom, "indicator": ind,
                                        "momentum_max": m_max, "indicator_max": i_max,
                                        "qfq_max": q_max},
                                finished_at=datetime.now().isoformat(timespec="seconds"))
                finally:
                    conn.close()
            except Exception as e:
                status, msg = "fail", str(e)[:200]
                _update_job(job_id, status="error", error=str(e), message=f"失败：{e}",
                            finished_at=datetime.now().isoformat(timespec="seconds"))
            finally:
                _picker_build_job.update({
                    "running": False, "last_run": t0, "last_status": status,
                    "last_message": msg, "last_rows": rows, "cur_message": "",
                })
                task_history.record("picker_build", trigger, t0, status,
                                    rows=rows, message=msg[:300])

        threading.Thread(target=_run, daemon=True).start()
        return {"started": True, "job_id": job_id}

    # 注册到共享任务注册表（qfq 数据链链式触发 + 定时任务 tab 展示/手动执行）
    task_registry.update({
        'picker_build_now': run_picker_build,
        'picker_build_job': _picker_build_job,
    })

    # ── 策略列表 ──
    @bp.route("/api/picker/strategies")
    def api_strategies():
        return jsonify({"code": 0, "data": stock_picker.list_strategies()})

    # ── 数据日期范围（用于前端默认填充结束日期为最新交易日）──
    @bp.route("/api/picker/date_range")
    def api_date_range():
        """qfq_daily 日期范围 + 两张派生表的构建状态（选股页加载时调）。

        这个接口原来一次要跑 65.6 秒（实测），选股页一打开就卡死：
            qfq_daily MIN+MAX 合写                    43.0 s
            momentum MIN+MAX+COUNT(DISTINCT date)      9.1 s
            indicator MIN+MAX+两个 COUNT(DISTINCT)    13.5 s
        两个反模式：MIN/MAX 写在一条里 SQLite 只能用索引边界优化其中一个聚合，
        另一个逼它扫完全部索引项（计划从 SEARCH 退化成 SCAN）；低基数列的
        COUNT(DISTINCT) 必然扫完整棵索引。三条改法都做过数值一致性核对：
            MIN/MAX 拆开 -> 6 条合计 1.7 ms，取值完全相同
            天数走日历表 qfq_date_stats 的 [min,max] 区间 -> 1.8 ms，613 = 613
            股票数改报「最新一天覆盖多少只」-> 1.0 ms（原 COUNT(DISTINCT symbol) 1234 ms）
        注意 symbols 口径变了：5532（历史累计出现过）-> 5192（最新一天覆盖），
        前端文案已同步改成「最新一天 N 只」，别只改一边。
        """
        conn = get_db()
        try:
            c = conn.cursor()
            c.execute("SELECT MIN(date) FROM qfq_daily")
            d_min = c.fetchone()[0]
            c.execute("SELECT MAX(date) FROM qfq_daily")
            d_max = c.fetchone()[0]

            def _span(table):
                """派生表的 {min, max, days, symbols}；表还没建过返回 None。"""
                c.execute("SELECT name FROM sqlite_master WHERE type='table' AND name=?",
                          (table,))
                if c.fetchone() is None:
                    return None
                c.execute("SELECT MIN(date) FROM " + table)
                lo = c.fetchone()[0]
                c.execute("SELECT MAX(date) FROM " + table)
                hi = c.fetchone()[0]
                if not lo:
                    return {'min': None, 'max': None, 'days': 0, 'symbols': 0}
                # 天数走日历表（5265 行）：在 328 万行上 COUNT(DISTINCT date)
                # 实测 momentum 313 ms、indicator 9.7 s。
                try:
                    c.execute("SELECT COUNT(*) FROM qfq_date_stats WHERE date>=? AND date<=?",
                              (lo, hi))
                    days = c.fetchone()[0]
                except Exception:
                    # 日历表不在（极少见）才退回精确但慢的写法，宁慢不可报错
                    c.execute("SELECT COUNT(*) FROM (SELECT date FROM %s GROUP BY date)" % table)
                    days = c.fetchone()[0]
                c.execute("SELECT COUNT(*) FROM " + table + " WHERE date=?", (hi,))
                syms = c.fetchone()[0]
                return {'min': lo, 'max': hi, 'days': days or 0, 'symbols': syms or 0}

            return jsonify({"code": 0, "data": {
                "min_date": d_min, "max_date": d_max,
                "momentum_table": _span('stock_momentum_daily'),
                "indicator_table": _span('stock_indicator_daily'),
            }})
        finally:
            conn.close()

    # ── 构建动量预计算表（异步） ──
    @bp.route("/api/picker/build_momentum", methods=["POST"])
    def api_build_momentum():
        """启动动量预计算表的批量构建（异步任务）。

        Body: {"start_date": "2024-01-01", "end_date": "2026-07-16"}  # 可选，缺省全量
        """
        req = request.get_json(silent=True) or {}
        start_date = req.get("start_date")
        end_date = req.get("end_date")
        job_id = _create_job("build_momentum", {"start_date": start_date, "end_date": end_date})

        def cb(pct, msg, _jid=job_id):
            with _job_lock:
                if _jid in _jobs:
                    _jobs[_jid]["progress"] = pct
                    _jobs[_jid]["message"] = msg

        def worker():
            conn = get_db()
            try:
                # SQLite 大批量写入调优
                conn.execute("PRAGMA journal_mode=WAL")
                conn.execute("PRAGMA synchronous=NORMAL")
                conn.execute("PRAGMA cache_size=-2000000")  # 2GB
                with _job_lock:
                    _jobs[job_id]["status"] = "running"
                result = stock_picker.build_momentum_table(
                    conn, start_date, end_date, progress_cb=cb,
                )
                with _job_lock:
                    _jobs[job_id]["status"] = "done"
                    _jobs[job_id]["progress"] = 100
                    _jobs[job_id]["message"] = f"完成：构建 {result.get('built', 0)} 个交易日"
                    _jobs[job_id]["result"] = result
                    _jobs[job_id]["finished_at"] = datetime.now().isoformat(timespec="seconds")
            except Exception as e:
                with _job_lock:
                    _jobs[job_id]["status"] = "error"
                    _jobs[job_id]["error"] = str(e)
                    _jobs[job_id]["message"] = f"失败：{e}"
                    _jobs[job_id]["finished_at"] = datetime.now().isoformat(timespec="seconds")
            finally:
                conn.close()

        threading.Thread(target=worker, daemon=True).start()
        return jsonify({"code": 0, "data": {"job_id": job_id}}), 202

    # ── 构建综合指标表（异步） ──
    @bp.route("/api/picker/build_indicator", methods=["POST"])
    def api_build_indicator():
        """启动综合指标表（RSI/量比/突破/涨跌幅）的批量构建。

        Body: {"start_date": "2024-01-01", "end_date": "2026-07-16",  # 可选，缺省全量
               "force": true}   # 可选：跳过增量推后，严格按区间重算

        force 的必要性：build_indicator_table 默认会把 start_date 推到
        MAX(stock_indicator_daily.date)+1，所以「显式传一个早于表里最新日的
        start_date」会被静默忽略 —— 接口返回 200、进度条跑完、值一个没变。
        改了预热窗口要重建历史值时必须传 force=true。
        """
        req = request.get_json(silent=True) or {}
        start_date = req.get("start_date")
        end_date = req.get("end_date")
        force = bool(req.get("force"))
        job_id = _create_job("build_indicator",
                            {"start_date": start_date, "end_date": end_date,
                             "force": force})

        def cb(pct, msg, _jid=job_id):
            with _job_lock:
                if _jid in _jobs:
                    _jobs[_jid]["progress"] = pct
                    _jobs[_jid]["message"] = msg

        def worker():
            conn = get_db()
            try:
                conn.execute("PRAGMA journal_mode=WAL")
                conn.execute("PRAGMA synchronous=NORMAL")
                # 全量重建要跑十几分钟，期间 qfq 补数的链式构建/预测生成可能起来
                # 抢写锁；get_db 默认的 busy timeout 只有 10 秒，撞上就
                # "database is locked" 整个重建白跑。
                conn.execute("PRAGMA busy_timeout=60000")
                conn.execute("PRAGMA cache_size=-2000000")
                with _job_lock:
                    _jobs[job_id]["status"] = "running"
                result = stock_picker.build_indicator_table(
                    conn, start_date, end_date, progress_cb=cb, force=force,
                )
                with _job_lock:
                    _jobs[job_id]["status"] = "done"
                    _jobs[job_id]["progress"] = 100
                    _jobs[job_id]["message"] = f"完成：{result.get('built_symbols', 0)} 只 × {result.get('n_dates', 0)} 天"
                    _jobs[job_id]["result"] = result
                    _jobs[job_id]["finished_at"] = datetime.now().isoformat(timespec="seconds")
            except Exception as e:
                with _job_lock:
                    _jobs[job_id]["status"] = "error"
                    _jobs[job_id]["error"] = str(e)
                    _jobs[job_id]["message"] = f"失败：{e}"
                    _jobs[job_id]["finished_at"] = datetime.now().isoformat(timespec="seconds")
            finally:
                conn.close()

        threading.Thread(target=worker, daemon=True).start()
        return jsonify({"code": 0, "data": {"job_id": job_id}}), 202

    # ── 运行选股策略回测（异步） ──
    @bp.route("/api/picker/run", methods=["POST"])
    def api_run():
        """启动一次选股策略回测（异步）。

        Body: {
          strategy_id: "momentum_top",
          params: {...},
          start_date: "2024-01-01",
          end_date: "2025-12-31",
          init_cash: 1000000,
          buy_ratio: 0.2
        }

        Returns:
            202: { code:0, data:{ job_id } } 任务已启动，前端轮询 /job/<job_id>
            400: 参数错误
        """
        req = request.get_json(force=True) or {}
        strategy_id = req.get("strategy_id")
        if not strategy_id:
            return jsonify({"code": 1, "msg": "缺少 strategy_id"}), 400

        strategies = stock_picker.STRATEGIES
        if strategy_id not in strategies:
            return jsonify({"code": 1, "msg": f"未知策略: {strategy_id}"}), 400
        default_params = {k: v["default"] for k, v in strategies[strategy_id]["params"].items()}
        params = {**default_params, **(req.get("params") or {})}

        start_date = req.get("start_date") or "2024-01-01"
        end_date = req.get("end_date") or "2025-12-31"
        init_cash = float(req.get("init_cash") or 1_000_000)
        buy_ratio = float(req.get("buy_ratio") or 0.2)

        job_id = _create_job("run", {
            "strategy_id": strategy_id,
            "start_date": start_date,
            "end_date": end_date,
        })
        threading.Thread(
            target=_run_picker_job,
            args=(job_id, strategy_id, params, start_date, end_date,
                  init_cash, buy_ratio),
            daemon=True,
        ).start()
        return jsonify({"code": 0, "data": {"job_id": job_id}}), 202

    def _run_picker_job(job_id, strategy_id, params, start_date, end_date,
                       init_cash, buy_ratio):
        """后台执行选股策略回测。"""
        try:
            conn = get_db()
            try:
                stock_picker.ensure_picker_table(conn)
                _update_job(job_id, status="running", progress=1, message="初始化...")

                def cb(p, msg):
                    _update_job(job_id, progress=p, message=msg)

                run_result = stock_picker.run_picker_strategy(
                    conn, strategy_id, params, start_date, end_date,
                    init_cash, buy_ratio, progress_cb=cb,
                )
                if not run_result.get("ok"):
                    _update_job(
                        job_id, status="error", error=run_result.get("msg", "运行失败"),
                        message=run_result.get("msg", "运行失败"),
                        finished_at=datetime.now().isoformat(timespec="seconds"),
                    )
                    return

                _update_job(job_id, progress=97, message="保存回测结果...")
                run_id = stock_picker.save_picker_run(conn, run_result)
                summary = run_result["summary"]
                acc = summary["account"]
                stats = summary["stats"]

                result = {
                    "run_id": run_id,
                    "strategy_id": run_result["strategy_id"],
                    "strategy_name": run_result["strategy_name"],
                    "params": run_result["params"],
                    "start_date": run_result["start_date"],
                    "end_date": run_result["end_date"],
                    "init_cash": run_result["init_cash"],
                    "final_value": round(acc["total_value"], 2),
                    "return_pct": round(acc["return_pct"], 3),
                    "max_drawdown": round(stats["max_drawdown"], 3),
                    "sharpe": run_result["sharpe"],
                    "win_rate": round(stats["win_rate"], 4),
                    "n_trades": stats["n_trades"],
                    "n_buys": run_result["n_buys"],
                    "n_sells": run_result["n_sells"],
                    "equity": summary["equity"][-200:],
                }
                _update_job(
                    job_id, status="done", progress=100,
                    message=f"完成：{result['strategy_name']} 收益 "
                            f"{result['return_pct']:+.2f}%（{result['n_trades']} 笔交易）",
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

    @bp.route("/api/picker/job/<job_id>")
    def api_job(job_id):
        """查询选股回测任务进度。

        Returns:
            200: { code:0, data:{ status, progress, message, result?, error? } }
            404: job not found
        """
        job = _get_job(job_id)
        if not job:
            return jsonify({"code": 1, "msg": "job not found"}), 404
        data = {k: v for k, v in job.items() if v is not None}
        return jsonify({"code": 0, "data": data})

    # ── 历史回测列表 ──
    @bp.route("/api/picker/runs")
    def api_runs():
        limit = int(request.args.get("limit") or 20)
        conn = get_db()
        try:
            stock_picker.ensure_picker_table(conn)
            runs = stock_picker.list_picker_runs(conn, limit)
            return jsonify({"code": 0, "data": runs})
        finally:
            conn.close()

    # ── 单次回测明细 ──
    @bp.route("/api/picker/run/<int:run_id>/detail")
    def api_detail(run_id):
        conn = get_db()
        try:
            detail = stock_picker.get_picker_run_detail(conn, run_id)
            if not detail:
                return jsonify({"code": 1, "msg": "记录不存在"}), 404
            # 截断 equity 防止响应过大
            if len(detail["equity"]) > 300:
                detail["equity"] = detail["equity"][-300:]
            if len(detail["trades"]) > 200:
                detail["trades"] = detail["trades"][-200:]
            return jsonify({"code": 0, "data": detail})
        finally:
            conn.close()

    # ── 多次回测对比 ──
    @bp.route("/api/picker/compare")
    def api_compare():
        ids_str = request.args.get("ids", "")
        ids = []
        for s in ids_str.split(","):
            s = s.strip()
            if s.isdigit():
                ids.append(int(s))
        if len(ids) < 1:
            return jsonify({"code": 1, "msg": "至少选 1 个"}), 400
        conn = get_db()
        try:
            results = stock_picker.compare_picker_runs(conn, ids)
            # 截断 equity
            for r in results:
                if len(r["equity"]) > 300:
                    r["equity"] = r["equity"][-300:]
            return jsonify({"code": 0, "data": results})
        finally:
            conn.close()

    return bp
