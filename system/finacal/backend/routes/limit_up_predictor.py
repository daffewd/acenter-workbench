#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""涨停预测蓝图：/api/predict/limit_up/*

提供：
  - 预测生成（POST /generate）
  - 今日预测（GET /today）
  - 历史预测（GET /history）
  - 验证（POST /verify）
  - 回测（POST /backtest）
  - 统计（GET /stats）

定时任务（仅 weekday）：
  - 15:30 生成预测（用今日收盘数据预测次日涨停板）
  - 17:00 验证昨日预测（次日数据已由 qfq 16:30 刷新就绪）
"""
from __future__ import annotations
import os
import threading
import uuid
from datetime import datetime
from flask import Blueprint, jsonify, request
from core import limit_up_predictor as predictor
from core import notifier


def _hist_record(job_id, trigger, started_at, status, rows=0, message=""):
    """写一条执行历史到 task_history 小库。

    说明:
        以前这几个定时任务全是 `except Exception: pass`，出问题在「定时任务」tab
        里一条记录都没有，只能推断「没跑」还是「跑了但炸了」。所有分支（成功/跳过/
        失败）都落一条记录，才有得查。本函数自身不抛异常，不影响任务主流程。
    """
    try:
        from core import task_history
        task_history.record(job_id, trigger, started_at, status, rows, str(message)[:300])
    except Exception:
        pass


def _next_trading_day(predict_date: str) -> str:
    """推算 predict_date 之后的第一个工作日（跳过周末）。"""
    try:
        from datetime import timedelta
        d = datetime.strptime(predict_date, "%Y-%m-%d")
        for _ in range(1, 6):
            d = d + timedelta(days=1)
            if d.weekday() < 5:
                return d.strftime("%Y-%m-%d")
    except Exception:
        pass
    return "次日"


def _build_push_content(conn, predict_date: str, top_k: int = 10) -> str:
    """构建涨停预测推送消息（飞书/企微 markdown 格式）。"""
    import sqlite3
    rows = conn.execute(
        "SELECT DISTINCT target_date FROM limit_up_predictions WHERE predict_date=? "
        "ORDER BY target_date LIMIT 1", (predict_date,)
    ).fetchone()
    target_date = rows[0] if (rows and rows[0]) else _next_trading_day(predict_date)
    now = datetime.now().strftime("%Y-%m-%d %H:%M")

    # 预先拉取各策略预测，判断双层口径（用于头部说明文案）
    all_preds = {}
    for s in predictor.STRATEGIES:
        preds = predictor.get_today_predictions(conn, predict_date, strategy=s["id"])
        if preds and preds.get("predictions"):
            all_preds[s["id"]] = preds
    is_dual = any(
        p.get("prediction_objective") == predictor.DUAL_OBJECTIVE
        for preds in all_preds.values() for p in preds.get("predictions", [])[:1])

    if is_dual:
        objective_line = (
            f"**预测目标**：主名单 Top-{predictor.MAIN_FIXED_K} 未来 {predictor.MAIN_HORIZON_DAYS} "
            f"个交易日摸板；🌟=高置信子集（次日摸板，历史精度≥60%）\n"
            f"**可买性**：按 D+1 可成交性拆「可买名单 / 观察名单」——连板/封死票次日开盘大概率"
            f"一字买不进，归入观察名单仅供参考")
    else:
        objective_line = f"**预测目标**：{target_date}（次日）涨停概率"
    lines = [
        f"# 📈 涨停板预测 · {predict_date}",
        objective_line,
        f"**生成时间**：{now}",
        "",
    ]

    def board_label(p: dict) -> str:
        """将候选的连续涨停天数统一写成“N连板”。"""
        try:
            boards = int(float(p.get("consec_boards") or 0))
        except (TypeError, ValueError):
            boards = 0
        return f"{boards}连板" if boards > 0 else "连板数未知"

    def push_item(p: dict) -> str:
        sym = p.get("symbol", "")
        nm = p.get("name") or ""
        score = p.get("score")
        score_s = f"{score:.3f}" if isinstance(score, (int, float)) else str(score)
        star = "🌟" if p.get("high_confidence") else ""
        warn = "⚠️" if p.get("tradability") == "caution" else ""
        return f"- {star}**{sym}** {nm}　{board_label(p)}　`{score_s}`{warn}"

    for s in predictor.STRATEGIES:
        sid = s["id"]
        name = s["name"]
        preds = all_preds.get(sid)
        if not preds:
            continue
        items = preds.get("predictions", [])[:top_k]
        buyable = [p for p in items if p.get("tradability") != "unfillable"]
        watch = [p for p in items if p.get("tradability") == "unfillable"]
        n_hc = preds.get("n_high_confidence") or 0
        hc_s = f"　🌟高置信 {n_hc} 只" if n_hc else ""
        lines.append(f"## {name} · Top{len(items)}{hc_s}")
        if buyable:
            lines.append(f"**✅ 可买名单（{len(buyable)} 只）**")
            lines.extend(push_item(p) for p in buyable)
        if watch:
            lines.append(f"**👀 观察名单（{len(watch)} 只，连板/封死，次日开盘大概率买不进）**")
            lines.extend(push_item(p) for p in watch)
        lines.append("")

    consensus = _consensus_symbols(conn, predict_date, top_k=top_k)
    if consensus:
        lines.append("## 🔥 多策略共识（≥2策略共同命中）")
        for sym, cnt in consensus:
            nm = _symbol_name(conn, sym, predict_date)
            lines.append(f"- **{sym}** {nm}　命中 {cnt} 个策略")
        lines.append("")
    tail = ("双层口径：主名单=未来 5 个交易日摸板；🌟高置信=次日摸板。" if is_dual else "")
    lines.append(f"> 数据来源：qfq_daily + daily_snapshot，仅供参考，非投资建议。{tail}")
    return "\n".join(lines)


def _symbol_name(conn, symbol: str, predict_date: str) -> str:
    row = conn.execute(
        "SELECT name FROM limit_up_predictions WHERE predict_date=? AND symbol=? LIMIT 1",
        (predict_date, symbol),
    ).fetchone()
    return row[0] if row else ""


def _consensus_symbols(conn, predict_date: str, top_k: int = 10) -> list:
    """统计各策略 TopK 的交集，返回 [(symbol, 命中策略数)]，降序。"""
    from collections import Counter
    cnt = Counter()
    for s in predictor.STRATEGIES:
        preds = predictor.get_today_predictions(conn, predict_date, strategy=s["id"])
        if not preds:
            continue
        for p in preds.get("predictions", [])[:top_k]:
            cnt[p.get("symbol")] += 1
    return [(sym, c) for sym, c in cnt.most_common() if c >= 2]


def _orderable_preds(preds: list, top_k: int) -> list:
    """下单候选过滤：剔除 unfillable（连板/封死，次日开盘大概率一字买不进）。

    名单本身已按「可买组在前」排序，这里再兜底过滤一次，保证自动下单/一键下单
    只买能成交的票；可买组不足 Top-K 时宁缺毋滥（观察名单不自动下单）。
    """
    return predictor.orderable_preds(preds, top_k)


def notify_predictions(conn, predict_date: str, top_k: int = 10) -> dict:
    """生成预测后推送（飞书/企微）。未配置平台自动跳过，不抛异常。

    推送内容含：预测清单 + AI 解读（agnes-2.5-flash 生成，失败不影响主推送）。
    """
    content = _build_push_content(conn, predict_date, top_k=top_k)
    # 追加 AI 解读（独立段落，异常降级跳过）
    try:
        from core.llm_helper import interpret_predictions
        interpretation = interpret_predictions(conn, predict_date, top_k=top_k)
        if interpretation:
            content += "\n\n---\n\n## 🤖 AI 解读\n" + interpretation
    except Exception as _e:  # noqa
        print(f"[predictor] AI 解读生成失败(跳过): {_e}")
    title = f"涨停板预测 {predict_date}"
    try:
        result = notifier.push_message(content, title=title)
    except Exception as e:  # noqa
        print(f"[predictor] 推送异常: {e}")
        result = {"ok": False, "detail": {"error": str(e)}}
    status = notifier.push_status()
    print(f"[predictor] 推送 predict_date={predict_date} 结果: {result.get('ok')} "
          f"status={status}")
    return {"pushed": result.get("ok"), "platforms": status, "detail": result.get("detail")}


def _predict_date_for_target(conn, as_of_date: str):
    """根据截止日取最新到期批次的 predict_date（用于正确率/复盘解读）。"""
    row = conn.execute(
        "SELECT predict_date FROM limit_up_daily_stats "
        "WHERE target_date IS NOT NULL AND target_date <= ? "
        "ORDER BY target_date DESC LIMIT 1",
        (as_of_date,),
    ).fetchone()
    return row[0] if row else None


def _append_ai_interpret(conn, content: str, predict_date: str, label: str = "AI 复盘解读") -> str:
    """在已有推送内容后追加 AI 解读段落；异常降级跳过。"""
    if not predict_date:
        return content
    try:
        from core.llm_helper import interpret_predictions
        interp = interpret_predictions(conn, predict_date, top_k=15)
        if interp:
            content += f"\n\n---\n\n## 🤖 {label}\n" + interp
    except Exception as _e:  # noqa
        print(f"[predictor] {label}生成失败(跳过): {_e}")
    return content


def _interpret_batch_text(conn, predict_date: str, provider: str = "agnes",
                           model=None, top_k: int = 15, temperature: float = 0.6,
                           max_tokens=None) -> str:
    """生成某批次的 AI 解读文本（供独立接口与推送共用）。

    max_tokens=None 时使用 llm_helper 默认值（已上调）。
    """
    from core.llm_helper import interpret_predictions
    kwargs = dict(provider=provider, model=model, top_k=top_k, temperature=temperature)
    if max_tokens:
        kwargs["max_tokens"] = max_tokens
    return interpret_predictions(conn, predict_date, **kwargs)


def create_predictor_blueprint(deps: dict) -> Blueprint:
    get_db = deps["get_db"]
    qmt_client = deps.get("qmt_client")
    # 共享任务注册表：把预测任务暴露给 qfq 数据链与定时任务 tab
    task_registry = deps.get("task_registry") if isinstance(deps.get("task_registry"), dict) else {}
    bp = Blueprint("predictor", __name__)

    _disable_startup = os.environ.get(
        "FINACAL_DISABLE_QFQ_STARTUP", ""
    ).strip().lower() in {"1", "true", "yes", "on"}

    # 预测任务状态（定时任务 tab 展示）：enabled=False 时链式触发会跳过
    _predictor_job = {
        "enabled": True,
        "last_run": None, "last_status": None,
        "last_message": "", "last_rows": 0,
    }
    # 验证任务状态（定时任务 tab 展示）：每交易日收盘后自动验证近期预测
    _predictor_verify_job = {
        "enabled": True,
        "last_run": None, "last_status": None,
        "last_message": "", "last_rows": 0,
    }
    _predictor_scheduler_holder = [None]

    # ── 异步任务状态 ─────────────────────────────────────────────────────
    # job_id -> {job_id, type, status, progress, message, result, error, ...}
    _jobs: dict = {}
    _job_lock = threading.Lock()
    # 最多保留 50 个已完成任务，避免内存泄漏
    _MAX_JOBS = 50

    def _create_job(job_type: str, meta: dict | None = None) -> str:
        job_id = uuid.uuid4().hex[:12]
        with _job_lock:
            # 清理旧任务
            if len(_jobs) >= _MAX_JOBS:
                # 删除最早的已完成任务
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

    def _serialize_predictions(preds):
        """将预测结果序列化为前端可用的 dict 列表。"""
        return [{
            "rank": p.get("rank", 0),
            "symbol": p["symbol"],
            "name": p.get("name", ""),
            "score": p.get("score", 0),
            "today_pct": p.get("today_pct", 0),
            "consec_boards": p.get("consec_boards", 0),
            "is_first_board": p.get("is_first_board", 0),
            "vol_ratio": p.get("vol_ratio", 0),
            "turnover_rate": p.get("turnover_rate"),
            "circ_mc_log": p.get("circ_mc_log"),
            "amplitude": p.get("amplitude", 0),
            "never_opened": p.get("never_opened", 0),
            "prev_gap": p.get("prev_gap", 0),
            "rsi": p.get("rsi", 0),
            "dist_to_high": p.get("dist_to_high", 0),
            "pct_5d": p.get("pct_5d", 0),
            "pct_10d": p.get("pct_10d", 0),
            "market_limit_count": p.get("market_limit_count", 0),
            "close": p.get("close", 0),
            "ml_prob": p.get("ml_prob"),
            "limit_pct": p.get("limit_pct", 9.5),
            "sector": p.get("sector"),
            "today_volume": p.get("today_volume"),
            "high_confidence": int(p.get("high_confidence") or 0),
            "hc_prob": p.get("hc_prob"),
            "p_touch5d": p.get("p_touch5d"),
            "prediction_objective": p.get("prediction_objective"),
        } for p in preds]

    # ── 后台任务执行 ─────────────────────────────────────────────────────
    def _run_generate_job(job_id, predict_date, top_k, strategy=predictor.DEFAULT_STRATEGY,
                         exclude_delisted=True, exclude_cyb=True, exclude_st=True):
        try:
            conn = get_db()
            try:
                predictor.ensure_tables(conn)
                _update_job(job_id, status="running", progress=2, message="初始化...")

                def cb(p, msg):
                    _update_job(job_id, progress=p, message=msg)

                result = predictor.generate_prediction(
                    conn, predict_date, top_k=top_k, save=True, progress_cb=cb,
                    strategy=strategy,
                    exclude_delisted=exclude_delisted, exclude_cyb=exclude_cyb,
                    exclude_st=exclude_st,
                )
                preds = result["predictions"]
                # 序列化结果供前端展示
                serialized = {
                    "predict_date": result["predict_date"],
                    "target_date": result["target_date"],
                    "strategy": result.get("strategy", strategy),
                    "n_predictions": len(preds),
                    "predictions": _serialize_predictions(preds),
                }
                _update_job(
                    job_id, status="done", progress=100,
                    message=f"完成：{len(preds)} 条预测",
                    result=serialized,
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

    def _run_backtest_job(job_id, start_date, end_date, top_k, strategy=predictor.DEFAULT_STRATEGY):
        try:
            conn = get_db()
            try:
                predictor.ensure_tables(conn)
                _update_job(job_id, status="running", progress=2, message="初始化...")

                def cb(p, msg):
                    _update_job(job_id, progress=p, message=msg)

                result = predictor.backtest(
                    conn, start_date, end_date, top_k=top_k, progress_cb=cb,
                    strategy=strategy, persist=True,
                )
                if "error" in result:
                    _update_job(
                        job_id, status="error", error=result["error"],
                        message=result["error"],
                        finished_at=datetime.now().isoformat(timespec="seconds"),
                    )
                else:
                    _update_job(
                        job_id, status="done", progress=100,
                        message=f"完成：{result['n_days']} 天，命中率 "
                                f"{result['overall_hit_rate']*100:.2f}%",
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

    # ── 定时任务 ─────────────────────────────────────────────────────────
    def run_generate_and_notify(trigger="manual"):
        """生成当日全部策略涨停预测并推送飞书（幂等：已生成的策略跳过）。

        触发源：
          - qfq 数据拉取完成后的链式触发（trigger="chain_*"，仅当有新预测才推送）
          - 定时任务 tab 手动执行（trigger="manual"，始终推送）
        内部起线程异步执行，立即返回摘要 dict；结果记入 task_history。
        """
        from core import task_history
        today = datetime.now().date()
        if today.weekday() >= 5:
            task_history.record("predictor_generate", trigger,
                                datetime.now().isoformat(timespec="seconds"),
                                "skipped_weekend", message="周末跳过")
            return {"skipped": "weekend"}
        if trigger != "manual" and not _predictor_job.get("enabled", True):
            return {"skipped": "disabled"}

        def _run():
            t0 = datetime.now().isoformat(timespec="seconds")
            n_new = 0
            try:
                conn = get_db()
                try:
                    predictor.ensure_tables(conn)
                    c = conn.cursor()
                    c.execute("SELECT MAX(date) FROM qfq_daily")
                    row = c.fetchone()
                    if not row or not row[0]:
                        _predictor_job.update({"last_run": t0, "last_status": "fail",
                                               "last_message": "qfq_daily 无数据", "last_rows": 0})
                        task_history.record("predictor_generate", trigger, t0, "fail",
                                            message="qfq_daily 无数据")
                        return
                    predict_date = row[0]
                    # 对每个策略分别生成（已生成的跳过）
                    for s in predictor.STRATEGIES:
                        sid = s["id"]
                        c.execute(
                            "SELECT COUNT(*) FROM limit_up_predictions "
                            "WHERE predict_date=? AND strategy=?",
                            (predict_date, sid),
                        )
                        if c.fetchone()[0] > 0:
                            continue
                        predictor.generate_prediction(
                            conn, predict_date, top_k=predictor.TOP_K_DEFAULT,
                            save=True, strategy=sid,
                        )
                        n_new += 1
                    # 链式触发时仅当有新预测才推送，避免重复消息；手动始终推送
                    if n_new > 0 or trigger == "manual":
                        try:
                            notify_predictions(conn, predict_date)
                        except Exception as _e:  # noqa
                            print(f"[predictor] 推送失败: {_e}")
                    # 预测落库后链式跑逐股 AI 复核：每天预测完自动跑（用户要求）。
                    # force=False → 已有结论的个股跳过，所以链式被触发多次也只是补缺，
                    # 不会重复烧 token；单只在跑时 start_async 会直接返回忙碌。
                    try:
                        from core import ai_decision
                        ai_decision.start_async(predict_date=predict_date)
                    except Exception as _e:  # noqa
                        print(f"[predictor] AI 复核启动失败: {_e}")
                    status = "ok"
                    msg = (f"预测日 {predict_date}：新生成 {n_new} 个策略"
                           + ("，已推送飞书" if (n_new > 0 or trigger == "manual") else "，已存在跳过推送"))
                    _predictor_job.update({"last_run": t0, "last_status": status,
                                           "last_message": msg, "last_rows": n_new})
                    task_history.record("predictor_generate", trigger, t0, status,
                                        rows=n_new, message=msg)
                finally:
                    conn.close()
            except Exception as e:
                _predictor_job.update({"last_run": t0, "last_status": "fail",
                                       "last_message": str(e)[:200]})
                task_history.record("predictor_generate", trigger, t0, "fail",
                                    message=str(e)[:300])

        threading.Thread(target=_run, daemon=True).start()
        return {"started": True}

    def _scheduled_generate_prediction():
        """兼容入口：生成预测并推送（供手动/外部调用；原 15:30 cron 已移除，
        生成改由 qfq 数据拉完后的链式触发，避免用旧数据预测）。"""
        return run_generate_and_notify("manual")

    def _scheduled_verify_prediction(trigger="schedule"):
        """每个交易日收盘后自动验证近期预测（默认 18:00，可在任务中心配置）。

        双层口径：D+1 数据就绪即回填高置信层（hc_verified）；
        5 日窗口就绪才主验证（verified）。故需遍历近期所有未完成验证的批次——
        某一天的数据没拉完，不能让那天之后的批次一起烂在库里。

        数据未就绪的批次本轮原样跳过（verify_prediction 内部按窗口返回 error），
        真正的兜底是 qfq 日K拉完后的链式再验证（routes/qfq.py 的 _chain_verify）：
        本任务幂等，已 verified 的批次不会被重复统计。
        """
        today = datetime.now().date()
        t0 = datetime.now().isoformat(timespec="seconds")
        # 周末不自动跑（本来就没有新行情）；但「手动执行」必须放行——用户周末想手动
        # 补验一次去查为什么曲线没更新，被一句「周末跳过」挡掉是最气人的。
        if today.weekday() >= 5 and trigger != "manual":
            return {"skipped": "weekend"}
        if trigger != "manual" and not _predictor_verify_job.get("enabled", True):
            return {"skipped": "disabled"}

        def _run():
            errors = []
            try:
                conn = get_db()
                try:
                    predictor.ensure_tables(conn)
                    # 顺手回填历史预测里空白的股票名称（新股上市后名称表才补得上）
                    try:
                        from core import stock_name_sync
                        filled = stock_name_sync.backfill_prediction_names(conn)
                        if filled:
                            conn.commit()
                            print(f"[predictor] 回填预测名称 {filled} 行")
                    except Exception as _e:  # noqa
                        print(f"[predictor] 回填名称失败: {_e}")
                    c = conn.cursor()
                    try:
                        c.execute(
                            "SELECT DISTINCT predict_date FROM limit_up_daily_stats "
                            "WHERE (verified=0 OR COALESCE(hc_verified,0)=0) "
                            "AND predict_date >= date('now', '-25 days') "
                            "ORDER BY predict_date ASC")
                    except Exception:
                        c.execute(
                            "SELECT DISTINCT predict_date FROM limit_up_daily_stats "
                            "WHERE verified=0 ORDER BY predict_date ASC")
                    pending_dates = [r[0] for r in c.fetchall()]
                    if not pending_dates:
                        _predictor_verify_job.update({
                            "last_run": t0, "last_status": "skipped",
                            "last_message": "没有待验证批次", "last_rows": 0})
                        _hist_record("predictor_verify", trigger, t0, "skipped",
                                     message="没有待验证批次")
                        return
                    done_n = 0
                    for pd in pending_dates:
                        for s in predictor.STRATEGIES:
                            try:
                                predictor.verify_prediction(conn, pd, strategy=s["id"])
                                done_n += 1
                            except Exception as _e:  # noqa
                                print(f"[predictor] 验证 {pd}/{s['id']} 失败: {_e}")
                                errors.append(f"{pd}/{s['id']}: {_e}")
                    status = "fail" if errors else "ok"
                    msg = ("验证 %s 个批次" % len(pending_dates)) \
                        + (("；%s 个失败，末次：%s" % (len(errors), errors[-1])) if errors else "")
                    _predictor_verify_job.update({
                        "last_run": t0, "last_status": status,
                        "last_message": msg[:200], "last_rows": len(pending_dates)})
                    _hist_record("predictor_verify", trigger, t0, status,
                                 rows=len(pending_dates), message=msg)
                finally:
                    conn.close()
            except Exception as e:
                _predictor_verify_job.update({
                    "last_run": t0, "last_status": "fail",
                    "last_message": str(e)[:200], "last_rows": 0})
                _hist_record("predictor_verify", trigger, t0, "fail", message=str(e))
        threading.Thread(target=_run, daemon=True).start()
        return {"started": True}

    # ── QMT 策略自动买卖定时任务 ──────────────────────────────────────
    # D 日 15:35 生成预测后自动买入 Top-5
    # D+1 日 14:55 收盘前自动卖出全部持仓
    # D+1 日 15:10 刷新权益快照
    QMT_AUTO_STRATEGIES = ["s1", "s2", "s3", "s4", "s5"]
    QMT_AUTO_TOP_K = 5
    QMT_AUTO_QTY = 100

    def _ensure_qmt_live_ready(wait_sec=150):
        """live 任务前置：自动拉起 QMT 模拟客户端 + 网关，并等连接成功。

        以前这里只做一次 status 检查，客户端没开就记一句「QMT 未连接，跳过」——
        本质是把「电脑忘开交易端」变成当天不下单。现在改成先自动救回来：
        拉起客户端（登录态由客户端自己记住）→ 起网关 → 轮询等连接。

        返回 (ok, why, note)：note 是分步详情（成功时拼进任务历史），
        失败时 why 里也带上同一份详情，把卡在哪一步写清楚，不静默。
        """
        from core import qmt_terminal
        if not qmt_client:
            return False, "qmt_client 未注入", ""
        try:
            r = qmt_terminal.ensure_ready(qmt_client, wait_sec=wait_sec)
        except Exception as e:
            return False, "自动接入异常: %s" % e, ""
        note = "、".join("%s:%s" % (s.get("step"), s.get("msg"))
                        for s in (r.get("steps") or []))
        if r.get("ok"):
            return True, "", note
        return False, "自动接入未成功（%s）" % (r.get("msg") or "未知原因"), note

    def _scheduled_auto_buy():
        """每个交易日 09:35 自动对所有策略执行 Top-5 买入（用 D-1 日预测）。

        只在 live 模式生效。paper 模式下真实下单没有意义（也没有网关），
        当天的模拟闭环由 qmt_paper_daily 在收盘后跑。
        """
        today = datetime.now().date()
        t0 = datetime.now().isoformat(timespec="seconds")
        if today.weekday() >= 5:
            return

        def _run():
            from core import qmt_strategy
            if qmt_strategy.get_mode() != "live":
                _hist_record("qmt_auto_buy", "schedule", t0, "skipped",
                             message="当前是 paper（本地模拟）模式，真实下单任务跳过")
                return
            if not qmt_client:
                _hist_record("qmt_auto_buy", "schedule", t0, "skipped",
                             message="qmt_client 未注入")
                return
            # QMT 接入：客户端没开就自动拉起（live 无人值守的关键），救不回来才跳过
            ok, why, note = _ensure_qmt_live_ready()
            if not ok:
                _hist_record("qmt_auto_buy", "schedule", t0, "skipped",
                             message=why + "；跳过自动买入")
                return
            from core import qmt_strategy
            from core import risk_guard
            today_str = today.strftime("%Y-%m-%d")
            # ── 风控主闸门：R1 前置 + R2 回撤熔断（全局，买前一次）──
            _rc = get_db()
            try:
                rk_ok, rk_reasons = risk_guard.check_market_open_preconditions(
                    _rc, qmt_client, today_str, QMT_AUTO_STRATEGIES)
            finally:
                _rc.close()
            if not rk_ok:
                _hist_record("qmt_auto_buy", "schedule", t0, "skipped",
                             message="风控拦截：" + "；".join(rk_reasons))
                try:
                    from core.notifier import push_message
                    push_message("🛡️ 自动买入被风控拦截：\n" + "\n".join(rk_reasons),
                                 content_text="交易风控拦截")
                except Exception:
                    pass
                return
            bought, skipped, errors = [], [], []
            for sid in QMT_AUTO_STRATEGIES:
                try:
                    conn = get_db()
                    try:
                        # ── 风控副闸门（策略级）：R3 连续亏损 / R4 仓位上限 ──
                        rk_allowed, rk_reason = risk_guard.check_strategy_allowed(
                            conn, sid, today_str, qmt_client)
                        if not rk_allowed:
                            skipped.append("%s(%s)" % (sid, rk_reason))
                            continue
                        # 拉当日预测
                        predictor.ensure_tables(conn)
                        data = predictor.get_today_predictions(
                            conn, predict_date=None, strategy=sid)
                        if not data or not data.get("predictions"):
                            skipped.append("%s(无预测)" % sid)
                            continue
                        st_q = qmt_strategy.load_settings()
                        top_k = int(st_q.get("top_k") or QMT_AUTO_TOP_K)
                        # 单只预算：固定 100 股在 100 万账户上只有 0.2% 仓位，
                        # 收益曲线看不出策略好坏，所以按初始资金的百分比建仓
                        budget = (qmt_strategy._get_init_cash(sid)
                                  * float(st_q.get("position_pct") or 0) / 100.0)
                        preds = _orderable_preds(data["predictions"], top_k)
                        predict_date = data.get("predict_date")
                        if not preds:
                            skipped.append("%s(无可下单标的：TopK 均为连板/封死买不进)" % sid)
                            continue
                        # 已买过的跳过（同日不重复买入）
                        c = conn.cursor()
                        c.execute("""SELECT COUNT(*) FROM qmt_trades
                                     WHERE strategy=? AND action='BUY'
                                     AND trade_date=?""",
                                  (sid, datetime.now().strftime("%Y-%m-%d")))
                        if c.fetchone()[0] > 0:
                            skipped.append("%s(今日已买)" % sid)
                            continue
                        qmt_strategy.run_strategy_buy(
                            conn, qmt_client, sid, preds,
                            quantity_per_stock=QMT_AUTO_QTY,
                            predict_date=predict_date,
                            budget_per_stock=budget or None)
                        bought.append(sid)
                    finally:
                        conn.close()
                except Exception as e:
                    errors.append("%s: %s" % (sid, e))
            _hist_record(
                "qmt_auto_buy", "schedule", t0,
                "fail" if errors else ("ok" if bought else "skipped"),
                rows=len(bought),
                message="%s买入 %s；跳过 %s%s" % (
                    ("自动接入：%s；" % note) if note else "",
                    ",".join(bought) or "无", ",".join(skipped) or "无",
                    ("；错误 " + "; ".join(errors)) if errors else ""))

        threading.Thread(target=_run, daemon=True).start()

    def _scheduled_auto_sell():
        """每个交易日 14:55 自动卖出所有策略的全部持仓（仅 live 模式）。"""
        today = datetime.now().date()
        t0 = datetime.now().isoformat(timespec="seconds")
        if today.weekday() >= 5:
            return

        def _run():
            from core import qmt_strategy
            if qmt_strategy.get_mode() != "live":
                _hist_record("qmt_auto_sell", "schedule", t0, "skipped",
                             message="当前是 paper（本地模拟）模式，真实下单任务跳过")
                return
            if not qmt_client:
                _hist_record("qmt_auto_sell", "schedule", t0, "skipped",
                             message="qmt_client 未注入")
                return
            # QMT 接入：客户端没开就自动拉起（同自动买入）
            ok, why, note = _ensure_qmt_live_ready()
            if not ok:
                _hist_record("qmt_auto_sell", "schedule", t0, "skipped",
                             message=why + "；跳过自动卖出")
                return
            from core import qmt_strategy
            sold, skipped, errors = [], [], []
            for sid in QMT_AUTO_STRATEGIES:
                try:
                    conn = get_db()
                    try:
                        # 有持仓才卖
                        positions = qmt_strategy._get_positions(conn, sid)
                        if not positions:
                            skipped.append("%s(无持仓)" % sid)
                            continue
                        qmt_strategy.run_strategy_sell(
                            conn, qmt_client, sid, price_mode="market")
                        sold.append(sid)
                    finally:
                        conn.close()
                except Exception as e:
                    errors.append("%s: %s" % (sid, e))
            _hist_record(
                "qmt_auto_sell", "schedule", t0,
                "fail" if errors else ("ok" if sold else "skipped"),
                rows=len(sold),
                message="%s卖出 %s；跳过 %s%s" % (
                    ("自动接入：%s；" % note) if note else "",
                    ",".join(sold) or "无", ",".join(skipped) or "无",
                    ("；错误 " + "; ".join(errors)) if errors else ""))

        threading.Thread(target=_run, daemon=True).start()

    def _scheduled_auto_refresh_equity():
        """每个交易日 15:05 刷新所有策略的权益快照（两种模式都跑）。

        取价三级兜底（QMT 实时 → 本地 qfq 收盘 → 成本价），所以网关离线时
        也能算出正确的持仓市值 —— 以前这里靠 qmt_client.quotes()，网关一断
        position_value 就静默变 0，权益曲线被压成一条直线。
        """
        today = datetime.now().date()
        t0 = datetime.now().isoformat(timespec="seconds")
        if today.weekday() >= 5:
            return

        def _run():
            from core import qmt_strategy
            st = qmt_strategy.load_settings()
            strategies = st.get("strategies") or QMT_AUTO_STRATEGIES
            done, errors = [], []
            for sid in strategies:
                try:
                    conn = get_db()
                    try:
                        qmt_strategy.refresh_equity(conn, qmt_client, sid)
                        done.append(sid)
                    finally:
                        conn.close()
                except Exception as e:
                    errors.append("%s: %s" % (sid, e))
            _hist_record(
                "qmt_auto_refresh_equity", "schedule", t0,
                "fail" if errors else "ok", rows=len(done),
                message="刷新 %s（模式 %s）%s" % (
                    ",".join(done) or "无", st.get("mode"),
                    ("；错误 " + "; ".join(errors)) if errors else ""))

        threading.Thread(target=_run, daemon=True).start()

    def _scheduled_paper_daily():
        """paper 模式下每个交易日收盘后的模拟闭环。

        顺序（与 run_paper_daily 一致，不可调换）：① 卖出 buy_date < 当日 的持仓
        （今日开盘价，T+1）→ ② 成交上一交易日及更早挂出的待买单（今日开盘价）→
        ③ 按今日预测挂新单（次日开盘成交）→ ④ 刷新权益（持仓按今日收盘价 mark）。
        全部用本地 qfq_daily 撮合，不需要网关。
        由 qfq 日K 拉完后的链式触发来保证「数据已就绪」，这里另有 17:05 兜底。
        """
        today = datetime.now().date()
        t0 = datetime.now().isoformat(timespec="seconds")
        if today.weekday() >= 5:
            return

        def _run():
            from core import qmt_strategy
            st = qmt_strategy.load_settings()
            if not st.get("enabled", True):
                _hist_record("qmt_paper_daily", "schedule", t0, "skipped",
                             message="paper 任务已在设置里关闭")
                return
            if st.get("mode") != "paper":
                _hist_record("qmt_paper_daily", "schedule", t0, "skipped",
                             message="当前是 live 模式，本地模拟闭环跳过")
                return
            conn = get_db()
            try:
                total = {"f": 0, "s": 0, "p": 0}
                rows, errors, skip_reasons = [], [], []
                for sid in st.get("strategies") or QMT_AUTO_STRATEGIES:
                    try:
                        r = qmt_strategy.run_paper_daily(conn, sid)
                        if r.get("skipped"):
                            skip_reasons.append("%s(%s)" % (sid, r.get("reason")))
                            continue
                        total["f"] += len(r["filled"])
                        total["s"] += len(r["sold"])
                        total["p"] += len(r["placed"])
                        rows.append("%s:%.0f" % (sid, r["total_value"] or 0))
                    except Exception as e:
                        errors.append("%s: %s" % (sid, e))
                conn.commit()
            finally:
                conn.close()
            _hist_record(
                "qmt_paper_daily", "schedule", t0,
                "fail" if errors else ("ok" if rows else "skipped"),
                rows=len(rows),
                message="成交买入 %d / 卖出 %d / 新挂单 %d；权益 %s%s%s" % (
                    total["f"], total["s"], total["p"],
                    ",".join(rows) or "无",
                    ("；跳过 " + "; ".join(skip_reasons)) if skip_reasons else "",
                    ("；错误 " + "; ".join(errors)) if errors else ""))

        threading.Thread(target=_run, daemon=True).start()

    def _build_scheduler():
        try:
            from apscheduler.schedulers.background import BackgroundScheduler
            from apscheduler.triggers.cron import CronTrigger
        except ImportError:
            return None
        sched = BackgroundScheduler(timezone="Asia/Shanghai")
        # 生成任务不再用固定时间 cron：改由 qfq 数据拉完后的链式触发
        # （qfq_daily_refresh 完成 / 手动补数完成 / 定时任务 tab 手动执行），
        # 避免 15:30 时当日 qfq 数据尚未拉完而用旧数据预测。
        #
        # 验证任务的时间/开关从 task_settings.json 读（默认每交易日 18:00，收盘后），
        # 任务中心可改时间与启停——以前这里写死 17:00，用户既看不到也改不了。
        from core import task_settings
        try:
            conf = task_settings.load().get("predictor_verify") or {}
        except Exception:
            conf = {}
        v_enabled = bool(conf.get("enabled", True))
        _predictor_verify_job["enabled"] = v_enabled
        try:
            v_h, v_m = str(conf.get("time") or "18:00").split(":")
            v_h, v_m = int(v_h), int(v_m)
        except Exception:
            v_h, v_m = 18, 0
        if v_enabled:
            sched.add_job(
                _scheduled_verify_prediction,
                CronTrigger(hour=v_h, minute=v_m, day_of_week="mon-fri"),
                id="predictor_verify",
                name="每日 %02d:%02d 验证涨停预测命中率" % (v_h, v_m),
                replace_existing=True, max_instances=1,
            )
        sched.add_job(
            lambda: _scheduled_send_accuracy(get_db),
            CronTrigger(hour=15, minute=32, day_of_week="mon-fri"),
            id="predictor_accuracy", name="每日 15:32 推送涨停预测正确率",
            replace_existing=True, max_instances=1,
        )
        # 自动买卖（T+1 实盘时序）：
        # D 日 15:30 生成预测（收盘后离线计算）
        # D+1 日 09:35 开盘后买入（用 D 日预测）
        # D+2 日 14:55 收盘前卖出（T+1 制度，买入次日才能卖）
        sched.add_job(
            _scheduled_auto_buy,
            CronTrigger(hour=9, minute=35, day_of_week="mon-fri"),
            id="qmt_auto_buy", name="每日 09:35 QMT 策略自动买入",
            replace_existing=True, max_instances=1,
        )
        sched.add_job(
            _scheduled_auto_sell,
            CronTrigger(hour=14, minute=55, day_of_week="mon-fri"),
            id="qmt_auto_sell", name="每日 14:55 QMT 策略自动卖出",
            replace_existing=True, max_instances=1,
        )
        sched.add_job(
            _scheduled_auto_refresh_equity,
            CronTrigger(hour=15, minute=5, day_of_week="mon-fri"),
            id="qmt_auto_refresh_equity", name="每日 15:05 QMT 刷新权益快照",
            replace_existing=True, max_instances=1,
        )
        # paper 模式（本地模拟）每日闭环。当日日K 16:30 才开始拉、实测要近 30
        # 分钟，所以定时兜底放 17:05；更快的一跳是 qfq 拉完后的链式触发
        # （见 routes/qfq.py 的 _chain_qmt_paper），保证「数据就绪即跑」。
        sched.add_job(
            _scheduled_paper_daily,
            CronTrigger(hour=17, minute=5, day_of_week="mon-fri"),
            id="qmt_paper_daily",
            name="每日 17:05 QMT 本地模拟闭环（paper 模式）",
            replace_existing=True, max_instances=1,
        )
        return sched

    if not _disable_startup:
        try:
            sched = _build_scheduler()
            if sched:
                sched.start()
                _predictor_scheduler_holder[0] = sched
        except Exception:
            pass

    def _apply_verify_settings(enabled=True, time_str="18:00"):
        """把验证任务的启停/时间实时应用到 predictor 自己的调度器。

        为什么单独一个函数：验证任务挂在 predictor 蓝图的 BackgroundScheduler 上，
        而不是 qfq 那个；任务中心的 /api/tasks/settings 通用 reschedule 只认 qfq 的
        scheduler，直接 reschedule 会报 "No job by the id ... was found"。

        Returns:
            tuple(bool, str): (是否应用成功, 提示文案)
        """
        try:
            h, m = str(time_str or "18:00").split(":")
            h, m = int(h), int(m)
        except Exception:
            return False, "时间格式应为 HH:MM"
        _predictor_verify_job["enabled"] = bool(enabled)
        sched = _predictor_scheduler_holder[0]
        if sched is None:
            return True, "已保存（调度器未启动，重启后生效）"
        try:
            from apscheduler.triggers.cron import CronTrigger
            if not enabled:
                if sched.get_job("predictor_verify"):
                    sched.remove_job("predictor_verify")
                return True, "已停用"
            trig = CronTrigger(hour=h, minute=m, day_of_week="mon-fri")
            if sched.get_job("predictor_verify"):
                sched.reschedule_job("predictor_verify", trigger=trig)
            else:
                sched.add_job(
                    _scheduled_verify_prediction, trig, id="predictor_verify",
                    name="每日 %02d:%02d 验证涨停预测命中率" % (h, m),
                    replace_existing=True, max_instances=1)
            return True, "已启用 %02d:%02d" % (h, m)
        except Exception as e:
            return False, str(e)[:120]

    # 注册到共享任务注册表（qfq 数据链链式触发 + 定时任务 tab 展示/手动执行）
    task_registry.update({
        'predictor_generate_now': run_generate_and_notify,
        'predictor_job': _predictor_job,
        # 验证：qfq 日K拉完后链式再验证一次（保证数据就绪的批次当天必被验证）
        'predictor_verify_now': _scheduled_verify_prediction,
        'predictor_verify_job': _predictor_verify_job,
        'predictor_verify_scheduler': _predictor_scheduler_holder,
        'predictor_apply_verify_settings': _apply_verify_settings,
        # QMT 本地模拟闭环：qfq 日K拉完后链式触发（paper 模式才有实际动作）
        'qmt_paper_now': _scheduled_paper_daily,
        'qmt_equity_now': _scheduled_auto_refresh_equity,
    })

    @bp.route("/api/predict/limit_up/strategies")
    def api_info():
        """返回策略列表、字段说明与模型信息。"""
        return jsonify({"code": 0, "data": {
            "has_sklearn": predictor.HAS_SKLEARN,
            "top_k_default": predictor.TOP_K_DEFAULT,
            "default_strategy": predictor.DEFAULT_STRATEGY,
            "strategies": predictor.list_strategies(),
            "field_docs": predictor.get_field_docs(),
        }})

    @bp.route("/api/predict/limit_up/generate", methods=["POST"])
    def api_generate():
        """生成预测（异步）。

        Body: {
          predict_date: "2026-07-16",  # 可选，默认最近交易日
          top_k: 50
        }

        Returns:
            202: { job_id } 任务已启动，前端轮询 /job/<job_id>
        """
        req = request.get_json(force=True) or {}
        top_k = int(req.get("top_k") or predictor.TOP_K_DEFAULT)
        predict_date = req.get("predict_date")
        strategy = predictor.valid_strategy(req.get("strategy") or predictor.DEFAULT_STRATEGY)
        ex_del = bool(req.get("exclude_delisted", True))
        ex_cyb = bool(req.get("exclude_cyb", True))
        ex_st = bool(req.get("exclude_st", True))

        # 解析 predict_date（若未传则取最新交易日）
        if not predict_date:
            conn = get_db()
            try:
                predictor.ensure_tables(conn)
                c = conn.cursor()
                c.execute("SELECT MAX(date) FROM qfq_daily")
                row = c.fetchone()
                predict_date = row[0] if row and row[0] else None
            finally:
                conn.close()
        if not predict_date:
            return jsonify({"code": 1, "msg": "无可用数据"}), 400

        job_id = _create_job("generate", {
            "predict_date": predict_date, "top_k": top_k, "strategy": strategy,
            "exclude_delisted": ex_del, "exclude_cyb": ex_cyb, "exclude_st": ex_st,
        })
        threading.Thread(
            target=_run_generate_job,
            args=(job_id, predict_date, top_k, strategy, ex_del, ex_cyb, ex_st),
            daemon=True,
        ).start()
        return jsonify({"code": 0, "data": {"job_id": job_id}}), 202

    @bp.route("/api/predict/limit_up/today")
    def api_today():
        """获取某日预测（默认最近一次）。"""
        strategy = predictor.valid_strategy(
            request.args.get("strategy") or predictor.DEFAULT_STRATEGY)
        predict_date = request.args.get("predict_date") or None
        conn = get_db()
        try:
            predictor.ensure_tables(conn)
            data = predictor.get_today_predictions(
                conn, predict_date=predict_date, strategy=strategy)
            if not data:
                return jsonify({"code": 0, "data": None})
            return jsonify({"code": 0, "data": data})
        finally:
            conn.close()

    # ── 逐股 AI 复核（2026-09-18）──────────────────────────────────────
    # 与 TradingAgents 多智能体页（core/agent_analysis）不同：那是单票流水线，
    # 一只票几十次 LLM；这里是单次调用的复核，可以整批并发跑，让预测表每只票都有
    # AI 意见。预测生成完成后链式自动跑（见 run_generate_and_notify）。
    @bp.route("/api/predict/limit_up/ai_decisions")
    def api_ai_decisions():
        """取某预测日各股的 AI 复核结论（{symbol: {...}}），供明细表单独一列展示。"""
        from core import ai_decision
        predict_date = request.args.get("predict_date") or None
        conn = get_db()
        try:
            predictor.ensure_tables(conn)
            if not predict_date:
                predict_date = ai_decision.latest_predict_date(conn)
            if not predict_date:
                return jsonify({"code": 0, "data": {}, "predict_date": None})
            return jsonify({"code": 0, "data": ai_decision.get_decisions(conn, predict_date),
                            "predict_date": predict_date})
        finally:
            conn.close()

    @bp.route("/api/predict/limit_up/ai_decision/run", methods=["POST"])
    def api_ai_decision_run():
        """触发逐股 AI 复核。

        body: {predict_date?, strategy?, symbols?:[...], limit?, force?}
          - 传 symbols：只复核指定个股（前端单元格上的「未跑」/重新复核按钮）
          - 不传：复核该预测日去重后的全部个股（每天自动跑的同一入口）
          - force=false：已有决策的个股跳过，只补缺（增量）
        """
        from core import ai_decision
        body = request.get_json(silent=True) or {}
        symbols = body.get("symbols") or None
        if isinstance(symbols, str):
            symbols = [s.strip() for s in symbols.split(",") if s.strip()]
        res = ai_decision.start_async(
            predict_date=body.get("predict_date") or None,
            strategy=body.get("strategy") or None,
            symbols=symbols,
            limit=body.get("limit") or None,
            force=bool(body.get("force")),
        )
        return jsonify({"code": 0 if res.get("ok") else 1, "data": res,
                        "msg": res.get("msg", "")})

    @bp.route("/api/predict/limit_up/ai_decision/status")
    def api_ai_decision_status():
        """AI 复核进度（前端轮询）。"""
        from core import ai_decision
        return jsonify({"code": 0, "data": ai_decision.status()})

    @bp.route("/api/predict/limit_up/push", methods=["POST"])
    def api_push():
        """手动推送今日涨停预测到飞书/企微（不重新生成，直接读取已有预测）。"""
        body = request.get_json(silent=True) or {}
        predict_date = body.get("predict_date") or None
        top_k = int(body.get("top_k") or 10)
        conn = get_db()
        try:
            predictor.ensure_tables(conn)
            if predict_date is None:
                c = conn.cursor()
                c.execute("SELECT MAX(predict_date) FROM limit_up_predictions")
                row = c.fetchone()
                predict_date = row[0] if row and row[0] else None
            if not predict_date:
                return jsonify({"code": 1, "msg": "没有可推送的预测"})
            status = notifier.push_status()
            if not status.get("any"):
                return jsonify({"code": 2, "msg": "未配置任何推送平台",
                                "status": status})
            result = notify_predictions(conn, predict_date, top_k=top_k)
            return jsonify({"code": 0, "data": result})
        finally:
            conn.close()

    @bp.route("/api/predict/limit_up/push_status")
    def api_push_status():
        """返回推送平台配置状态（不发送消息）。"""
        return jsonify({"code": 0, "data": notifier.push_status()})

    @bp.route("/api/predict/limit_up/history")
    def api_history():
        """历史预测统计。"""
        limit = int(request.args.get("limit") or 30)
        strategy = predictor.valid_strategy(
            request.args.get("strategy") or predictor.DEFAULT_STRATEGY)
        conn = get_db()
        try:
            predictor.ensure_tables(conn)
            data = predictor.get_history(conn, limit, strategy=strategy)
            return jsonify({"code": 0, "data": data})
        finally:
            conn.close()

    @bp.route("/api/predict/limit_up/verify", methods=["POST"])
    def api_verify():
        """验证某日预测。

        Body: { predict_date: "2026-07-15", strategy: "s1" }  # 均可选
        """
        req = request.get_json(force=True) or {}
        predict_date = req.get("predict_date")
        strategy = predictor.valid_strategy(req.get("strategy") or predictor.DEFAULT_STRATEGY)
        conn = get_db()
        try:
            predictor.ensure_tables(conn)
            if not predict_date:
                predict_date = predictor.get_latest_unverified(conn, strategy=strategy)
            if not predict_date:
                return jsonify({"code": 1, "msg": "无待验证预测"}), 400

            result = predictor.verify_prediction(conn, predict_date, strategy=strategy)
            if "error" in result:
                return jsonify({"code": 1, "msg": result["error"]}), 400
            return jsonify({"code": 0, "data": result})
        finally:
            conn.close()

    @bp.route("/api/predict/limit_up/backtest", methods=["POST"])
    def api_backtest():
        """回测（异步）。

        Body: {
          start_date: "2025-01-01",
          end_date: "2026-07-15",
          top_k: 50
        }

        Returns:
            202: { job_id } 任务已启动
        """
        req = request.get_json(force=True) or {}
        start_date = req.get("start_date") or "2025-01-01"
        end_date = req.get("end_date") or "2026-07-15"
        top_k = int(req.get("top_k") or predictor.TOP_K_DEFAULT)
        strategy = predictor.valid_strategy(req.get("strategy") or predictor.DEFAULT_STRATEGY)

        job_id = _create_job("backtest", {
            "start_date": start_date, "end_date": end_date,
            "top_k": top_k, "strategy": strategy,
        })
        threading.Thread(
            target=_run_backtest_job,
            args=(job_id, start_date, end_date, top_k, strategy),
            daemon=True,
        ).start()
        return jsonify({"code": 0, "data": {"job_id": job_id}}), 202

    @bp.route("/api/predict/limit_up/job/<job_id>")
    def api_job(job_id):
        """查询任务进度。

        Returns:
            200: { status, progress, message, result?, error? }
            404: job not found
        """
        job = _get_job(job_id)
        if not job:
            return jsonify({"code": 1, "msg": "job not found"}), 404
        # 返回时排除 None 字段
        data = {k: v for k, v in job.items() if v is not None}
        return jsonify({"code": 0, "data": data})

    @bp.route("/api/predict/limit_up/stats")
    def api_stats():
        """整体统计：平均命中率、命中分布、近期趋势。"""
        strategy = predictor.valid_strategy(
            request.args.get("strategy") or predictor.DEFAULT_STRATEGY)
        conn = get_db()
        try:
            predictor.ensure_tables(conn)
            c = conn.cursor()
            # 整体统计
            c.execute(
                "SELECT COUNT(*) as n_days, SUM(n_predicted) as total_pred, "
                "SUM(n_hit) as total_hit, AVG(hit_rate) as avg_hit_rate "
                "FROM limit_up_daily_stats WHERE verified=1 AND strategy=?",
                (strategy,),
            )
            r = c.fetchone()
            overall = {
                "n_days": r[0] or 0,
                "total_predicted": r[1] or 0,
                "total_hit": r[2] or 0,
                "overall_hit_rate": round(r[3], 4) if r[3] else 0,
            }
            # 高置信子集整体统计（双层 v2，旧库降级为 None）
            hc_overall = None
            try:
                c.execute(
                    "SELECT SUM(n_hc), SUM(n_hc_hit) FROM limit_up_daily_stats "
                    "WHERE verified=1 AND strategy=?",
                    (strategy,),
                )
                r2 = c.fetchone()
                if r2 and (r2[0] or 0) > 0:
                    hc_overall = {
                        "total_hc": r2[0],
                        "total_hc_hit": r2[1] or 0,
                        "hc_hit_rate": round((r2[1] or 0) / r2[0], 4),
                    }
            except Exception:
                pass
            # 可交易口径整体统计：只在「D+1 开盘买得进」的样本里算摸板率
            # （买不进的票不计入分母——买不进就压根没法交易，算它是虚的）
            trade_overall = None
            try:
                c.execute(
                    "SELECT SUM(n_tradable), SUM(n_tradable_hit) FROM limit_up_daily_stats "
                    "WHERE verified=1 AND strategy=?",
                    (strategy,),
                )
                r3 = c.fetchone()
                if r3 and (r3[0] or 0) > 0:
                    trade_overall = {
                        "total_tradable": r3[0],
                        "total_tradable_hit": r3[1] or 0,
                        "tradeable_hit_rate": round((r3[1] or 0) / r3[0], 4),
                    }
            except Exception:
                pass
            # 近 30 天趋势（含未验证日：未验证的命中率置 null，曲线断点但日期轴可见）
            try:
                c.execute(
                    "SELECT predict_date, n_predicted, n_hit, hit_rate, verified, "
                    "       n_hc, n_hc_hit, hc_hit_rate, hc_verified, "
                    "       n_tradable, n_tradable_hit, tradeable_hit_rate "
                    "FROM limit_up_daily_stats WHERE strategy=? "
                    "ORDER BY predict_date DESC LIMIT 30",
                    (strategy,),
                )
                _rows = c.fetchall()
                trend = [{
                    "date": r[0],
                    "n_pred": r[1],
                    "n_hit": r[2] if r[4] == 1 else None,
                    # 未验证日命中率置 null（前端断点显示，tooltip 标“未验证”），不污染整体命中率
                    "hit_rate": r[3] if r[4] == 1 else None,
                    "verified": r[4],
                    "n_hc": r[5] or 0,
                    "n_hc_hit": r[6] if r[8] == 1 else None,
                    "hc_hit_rate": r[7] if (r[8] == 1 and r[7] and r[5]) else None,
                    "n_tradable": r[9] or 0,
                    "n_tradable_hit": r[10] if r[4] == 1 else None,
                    # 0% 也是有效点（可成交样本全没摸到），不能因 falsy 变断点
                    "tradeable_hit_rate": (r[11] or 0) if (r[4] == 1 and (r[9] or 0) > 0) else None,
                } for r in _rows][::-1]  # 正序返回
            except Exception:
                c.execute(
                    "SELECT predict_date, n_predicted, n_hit, hit_rate, verified "
                    "FROM limit_up_daily_stats WHERE strategy=? "
                    "ORDER BY predict_date DESC LIMIT 30",
                    (strategy,),
                )
                _rows = c.fetchall()
                trend = [{
                    "date": r[0],
                    "n_pred": r[1],
                    "n_hit": r[2] if r[4] == 1 else None,
                    "hit_rate": r[3] if r[4] == 1 else None,
                    "verified": r[4],
                } for r in _rows][::-1]  # 正序返回
            # D+1 主名单摸板率：actual_d1_touch 已就绪即刷新（不等 5 日窗口）
            d1_map = {}
            try:
                c.execute(
                    "SELECT predict_date, "
                    "SUM(CASE WHEN actual_d1_touch IN (0,1) THEN 1 ELSE 0 END), "
                    "SUM(CASE WHEN actual_d1_touch = 1 THEN 1 ELSE 0 END) "
                    "FROM limit_up_predictions WHERE strategy=? GROUP BY predict_date",
                    (strategy,),
                )
                for _pd, _ne, _nh in c.fetchall():
                    d1_map[_pd] = (_ne or 0, _nh or 0)
            except Exception:
                pass
            for _t in trend:
                _ne, _nh = d1_map.get(_t["date"], (0, 0))
                _t["d1_n_eval"] = _ne
                _t["d1_n_hit"] = _nh
                _t["d1_hit_rate"] = round(_nh / _ne, 4) if _ne > 0 else None
            # 结果日：predict_date 之后的第一个交易日。
            # 前端横轴用「结果日」而不是「预测日」，这样 9-11 这一列显示的就是
            # 9-10 那批预测的次日命中率（否则最新一列永远是空的，容易被当成没更新）。
            # 交易日历取自 qfq_date_stats（已剔除节假日），比按星期推算可靠。
            _cal = []
            try:
                if trend:
                    c.execute(
                        "SELECT date FROM qfq_date_stats WHERE date >= ? ORDER BY date",
                        (trend[0]["date"],),
                    )
                    _cal = [r[0] for r in c.fetchall()]
            except Exception:
                _cal = []
            _cal_next = {d: _cal[i + 1] for i, d in enumerate(_cal[:-1])}
            for _t in trend:
                _t["result_date"] = _cal_next.get(_t["date"])
            # 结果日当天的全市场涨停家数，供 tooltip 里做市场情绪参照。
            # _count_market_limit_ups 走 idx_qfq_date 索引（单次约 0.17s），
            # 只对真正会上图的批次（有 D+1 数据）计算，并按日期去重。
            _mkt_cache = {}
            for _t in trend:
                _rd = _t.get("result_date")
                if not _rd or not (_t.get("d1_n_eval") or 0):
                    _t["market_limit_count"] = None
                    continue
                if _rd not in _mkt_cache:
                    _mkt_cache[_rd] = predictor._count_market_limit_ups(conn, _rd)
                _t["market_limit_count"] = _mkt_cache[_rd]
            return jsonify({"code": 0, "data": {
                "overall": overall, "hc_overall": hc_overall,
                "trade_overall": trade_overall,
                "trend": trend, "strategy": strategy}})
        finally:
            conn.close()

    @bp.route("/api/predict/limit_up/strategy_compare")
    def api_strategy_compare():
        """各策略每日命中率对比序列（用于曲线对比）。"""
        start = request.args.get("start")
        end = request.args.get("end")
        limit = int(request.args.get("limit") or 120)
        conn = get_db()
        try:
            predictor.ensure_tables(conn)
            data = predictor.get_strategy_compare(conn, start, end, limit)
            return jsonify({"code": 0, "data": data})
        finally:
            conn.close()

    @bp.route("/api/predict/limit_up/send_accuracy", methods=["POST"])
    def api_send_accuracy():
        """手动触发：推送「正确率」（验证截止日=as_of_date 的最新到期批次并发送到飞书/企微）。

        可选 body: { "as_of_date": "2026-08-11" } 指定截止日，默认取最近交易日的 MAX(date)。
        """
        req = request.get_json(silent=True) or {}
        as_of_date = req.get("as_of_date")
        conn = get_db()
        try:
            predictor.ensure_tables(conn)
            if not as_of_date:
                as_of_date = _latest_trade_date(conn)
            if not as_of_date:
                return jsonify({"code": 1, "msg": "无法获取截止交易日"}), 400
            content = _build_accuracy_content(conn, as_of_date)
            if not content:
                return jsonify({
                    "code": 0, "msg": f"截止日 {as_of_date} 前无可验证批次",
                    "data": {"as_of_date": as_of_date},
                })
            # 追加 AI 复盘解读（已到期验证批次）
            pd_for_interp = _predict_date_for_target(conn, as_of_date)
            content = _append_ai_interpret(conn, content, pd_for_interp, label="AI 复盘解读")
            result = notifier.push_message(content, title=f"涨停预测正确率 {as_of_date}")
            return jsonify({
                "code": 0,
                "data": {
                    "as_of_date": as_of_date,
                    "feishu": result.get("feishu"),
                    "wechat": result.get("wechat"),
                    "configured": notifier.push_status().get("any"),
                },
            })
        finally:
            conn.close()

    @bp.route("/api/predict/limit_up/interpret", methods=["POST"])
    def api_interpret_batch():
        """手动触发：对任意历史预测批次生成 AI 解读（可仅返回或推送飞书）。

        可选 body:
          predict_date: 指定批次日期；默认取最新批次 MAX(predict_date)
          provider/model: LLM provider（默认 agnes / agnes-2.5-flash）
          top_k: 每策略取前排数量（默认 15）
          temperature / max_tokens: 采样参数（可覆盖默认）
          push: true 时一并推送飞书（默认 false，仅返回解读文本）
        """
        req = request.get_json(silent=True) or {}
        predict_date = req.get("predict_date")
        provider = req.get("provider") or "agnes"
        model = req.get("model")
        top_k = int(req.get("top_k", 15))
        temperature = float(req.get("temperature", 0.6))
        max_tokens = int(req.get("max_tokens", 0)) or None  # 0 表示用 helper 默认
        push = bool(req.get("push", False))
        conn = get_db()
        try:
            predictor.ensure_tables(conn)
            if not predict_date:
                row = conn.execute(
                    "SELECT MAX(predict_date) FROM limit_up_predictions").fetchone()
                predict_date = row[0] if row and row[0] else None
            if not predict_date:
                return jsonify({"code": 1, "msg": "无预测数据"}), 404
            # 计数（便于前端感知）
            cnt_row = conn.execute(
                "SELECT COUNT(*) FROM limit_up_predictions WHERE predict_date=?",
                (predict_date,)).fetchone()
            n = cnt_row[0] if cnt_row else 0
            if n == 0:
                return jsonify({"code": 1, "msg": f"批次 {predict_date} 无预测记录"}), 404
            try:
                interpretation = _interpret_batch_text(
                    conn, predict_date, provider=provider, model=model,
                    top_k=top_k, temperature=temperature, max_tokens=max_tokens)
            except Exception as _e:  # noqa
                return jsonify({
                    "code": 1, "msg": f"AI 解读生成失败: {_e}",
                    "data": {"predict_date": predict_date},
                }), 502

            pushed = None
            if push:
                target_row = conn.execute(
                    "SELECT target_date FROM limit_up_predictions WHERE predict_date=? "
                    "ORDER BY target_date LIMIT 1", (predict_date,)).fetchone()
                target_date = target_row[0] if target_row else None
                content = (f"## 🤖 涨停预测 AI 解读（{predict_date} / "
                           f"目标 {target_date or '未知'}）\n\n" + interpretation)
                try:
                    res = notifier.push_message(content, title=f"涨停预测解读 {predict_date}")
                    pushed = res.get("ok")
                except Exception as _e:  # noqa
                    print(f"[predictor] 解读推送失败: {_e}")
            return jsonify({
                "code": 0,
                "data": {
                    "predict_date": predict_date,
                    "n_predictions": n,
                    "provider": provider,
                    "model": model or "agnes-2.5-flash",
                    "interpretation": interpretation,
                    "pushed": pushed,
                },
            })
        finally:
            conn.close()

    # ─────────────────────────────────────────────
    # 一键下单到 QMT 模拟交易终端
    # ─────────────────────────────────────────────
    def _log_qmt_trade(symbol, name, side, price, quantity, order_id, status, msg=""):
        """写交易日志到 qmt_trade_log 表，source 标记为涨停预测。"""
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
            full_msg = f"[涨停预测] {msg}" if msg else "[涨停预测]"
            c.execute("""
                INSERT INTO qmt_trade_log
                (order_id, symbol, side, price, quantity, amount, status, message)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            """, (str(order_id), symbol, side, float(price), int(quantity),
                  float(price) * int(quantity), status, full_msg))
            conn.commit()
            conn.close()
        except Exception:
            pass

    @bp.route("/api/predict/limit_up/qmt_order", methods=["POST"])
    def api_qmt_order():
        """一键把当日涨停预测的 Top-K 股票下市价买单到 QMT 模拟交易终端。

        Body: {
            predict_date: "2026-07-30",  # 可选，默认最近一次
            strategy: "s1",              # 可选，默认当前策略
            top_k: 5,                    # 可选，默认 5，最大 20
            quantity_per_stock: 100,     # 可选，默认 100，必须 100 的整数倍
            confirm: true                # 必须为 true
        }

        Returns: {
            code: 0,
            data: {
                n_total: 5, n_ok: 3, n_fail: 2,
                predict_date, strategy, target_date,
                results: [{symbol, name, rank, ok, order_id, msg}, ...]
            }
        }
        """
        if not qmt_client:
            return jsonify({"code": 1, "msg": "QMT 客户端未配置"}), 500

        req = request.get_json(silent=True) or {}
        strategy = predictor.valid_strategy(req.get("strategy") or predictor.DEFAULT_STRATEGY)
        predict_date = req.get("predict_date") or None
        top_k = min(int(req.get("top_k") or 5), 20)
        qty = int(req.get("quantity_per_stock") or 100)
        confirm = bool(req.get("confirm"))

        if not confirm:
            return jsonify({"code": 1, "msg": "必须传 confirm=true 才能下单"}), 400
        if qty <= 0 or qty % 100 != 0:
            return jsonify({"code": 1, "msg": "下单数量必须是 100 的整数倍"}), 400

        # 检查 QMT 交易通道
        try:
            status_resp = qmt_client.status()
        except Exception as e:
            return jsonify({"code": 1, "msg": f"QMT 状态查询失败: {e}"}), 500
        if not status_resp.get("ok") or not status_resp.get("data", {}).get("connected"):
            return jsonify({
                "code": 1,
                "msg": "QMT 模拟交易终端未连接，请先启动 XtItClient.exe 并连接"
            }), 400

        # 拉取预测数据
        conn = get_db()
        try:
            predictor.ensure_tables(conn)
            data = predictor.get_today_predictions(
                conn, predict_date=predict_date, strategy=strategy)
            if not data or not data.get("predictions"):
                return jsonify({"code": 1, "msg": "无可用预测"}), 400
        finally:
            conn.close()

        preds = _orderable_preds(data["predictions"], top_k)
        n_filtered = len(data["predictions"][:top_k]) - len(preds)
        skipped_note = (f"（已剔除 {n_filtered} 只连板/封死买不进票）" if n_filtered else "")
        if not preds:
            return jsonify({
                "code": 1,
                "msg": "Top-K 均为连板/封死（次日开盘大概率买不进），无可下单标的",
            }), 400
        results = []
        n_ok = 0
        for p in preds:
            sym = p["symbol"]
            name = p.get("name", "")
            rank = p.get("rank", 0)
            close = float(p.get("close", 0) or 0)
            try:
                # 市价单（对手价最优），price=0 表示由 QMT 客户端按市价匹配
                order_res = qmt_client.place_order(
                    symbol=sym, side="buy", price=0,
                    quantity=qty, order_type="market",
                )
                if order_res.get("ok"):
                    order_id = order_res.get("data", {}).get("order_id", "")
                    _log_qmt_trade(sym, name, "buy", 0, qty, order_id, "submitted",
                                   f"{strategy} rank={rank} {predict_date or data.get('predict_date','')}")
                    results.append({
                        "symbol": sym, "name": name, "rank": rank,
                        "ok": True, "order_id": str(order_id), "msg": "已提交",
                    })
                    n_ok += 1
                else:
                    err = order_res.get("error", "下单失败")
                    _log_qmt_trade(sym, name, "buy", 0, qty, "", "failed", err)
                    results.append({
                        "symbol": sym, "name": name, "rank": rank,
                        "ok": False, "order_id": "", "msg": err,
                    })
            except Exception as e:
                _log_qmt_trade(sym, name, "buy", 0, qty, "", "failed", str(e))
                results.append({
                    "symbol": sym, "name": name, "rank": rank,
                    "ok": False, "order_id": "", "msg": str(e),
                })

        return jsonify({
            "code": 0,
            "msg": f"下单完成：成功 {n_ok}/{len(preds)}{skipped_note}",
            "data": {
                "n_total": len(preds),
                "n_ok": n_ok,
                "n_fail": len(preds) - n_ok,
                "predict_date": data.get("predict_date"),
                "target_date": data.get("target_date"),
                "strategy": strategy,
                "results": results,
            },
        })

    return bp


# ─────────────────────────────────────────────
# 模块级辅助函数（供定时任务与手动接口复用）
# ─────────────────────────────────────────────
def _latest_trade_date(conn) -> "str | None":
    """返回 qfq_daily 中最大的交易日（即最近一个已收盘的交易日）。"""
    row = conn.execute("SELECT MAX(date) FROM qfq_daily").fetchone()
    return row[0] if row and row[0] else None


def _build_accuracy_content(conn, as_of_date: str) -> "str | None":
    """构建「正确率」推送消息：取 target_date<=as_of_date 中最新到期的那批预测，验证并汇总。

    as_of_date 通常传"最近交易日"。返回 None 表示该日期前无可验证批次（无需推送）。
    """
    predictor.ensure_tables(conn)
    now = as_of_date
    # 取截止 as_of_date 已到期、最新的一批目标日
    row = conn.execute(
        "SELECT MAX(target_date) FROM limit_up_daily_stats "
        "WHERE target_date IS NOT NULL AND target_date <= ?",
        (as_of_date,),
    ).fetchone()
    if not row or not row[0]:
        return None
    trade_date = row[0]

    rows = conn.execute(
        "SELECT predict_date, strategy, n_predicted, n_hit, hit_rate, verified "
        "FROM limit_up_daily_stats WHERE target_date=? ORDER BY strategy",
        (trade_date,),
    ).fetchall()
    if not rows:
        return None

    # 先确保都验证（verify_prediction 会回填统计；未验证的触发一次验证）
    for predict_date, sid, _, _, _, verified in rows:
        if not verified:
            try:
                predictor.verify_prediction(conn, predict_date, strategy=sid)
            except Exception as _e:  # noqa
                print(f"[predictor] 验证 {predict_date}/{sid} 失败: {_e}")

    # 重新读取最新结果（含双层高置信列，旧库降级）
    try:
        rows = conn.execute(
            "SELECT predict_date, strategy, n_predicted, n_hit, hit_rate, "
            "       n_hc, n_hc_hit, hc_hit_rate, verified "
            "FROM limit_up_daily_stats WHERE target_date=? ORDER BY strategy",
            (trade_date,),
        ).fetchall()
    except Exception:
        rows = [tuple(r) + (0, 0, None, 0) for r in conn.execute(
            "SELECT predict_date, strategy, n_predicted, n_hit, hit_rate "
            "FROM limit_up_daily_stats WHERE target_date=? ORDER BY strategy",
            (trade_date,),
        ).fetchall()]

    # 计算总体命中率（按预测标的数加权；主口径=5 日摸板）
    total_pred = sum(r[2] or 0 for r in rows)
    total_hit = sum(r[3] or 0 for r in rows)
    overall = (total_hit / total_pred * 100) if total_pred else 0.0
    total_hc = sum(r[5] or 0 for r in rows)
    total_hc_hit = sum(r[6] or 0 for r in rows)

    lines = [
        f"# ✅ 涨停预测正确率 · 目标日 {trade_date}",
        f"**统计时间**：{now}",
        f"**综合命中率**：{overall:.1f}%（{total_hit}/{total_pred} 只达标）",
    ]
    if total_hc:
        lines.append(f"**🌟高置信命中率**：{total_hc_hit / total_hc * 100:.1f}%"
                     f"（{total_hc_hit}/{total_hc} 只次日摸板）")
    lines.append("")

    for predict_date, sid, n_pred, n_hit, hit_rate, n_hc, n_hc_hit, hc_hit_rate, verified in rows:
        meta = next((s for s in predictor.STRATEGIES if s["id"] == sid), None)
        name = meta["name"] if meta else sid
        hr = (hit_rate * 100) if hit_rate is not None else 0.0
        np_ = n_pred or 0
        nh_ = n_hit or 0
        if (n_hc or 0) > 0:
            # 双层口径：高置信（次日摸板）+ 主名单（5 日摸板）
            hc_hr = (hc_hit_rate * 100) if hc_hit_rate else 0.0
            main_s = (f"{hr:.1f}%（{nh_}/{np_}）" if verified
                      else "验证中（5 日窗口未结束）")
            lines.append(
                f"- **{name}**：🌟高置信 {hc_hr:.1f}%（{n_hc_hit or 0}/{n_hc} 次日摸板）"
                f"｜主名单(5日) {main_s}　预测日 {predict_date}")
        else:
            lines.append(
                f"- **{name}**：{hr:.1f}%　（{nh_}/{np_} 只，预测日 {predict_date}）"
            )
        # 列出命中的标的（symbol + 名称 + 实际涨幅，按 score 排序，最多 12 只）
        hit_stocks = conn.execute(
            "SELECT symbol, name, score, actual_pct FROM limit_up_predictions "
            "WHERE predict_date=? AND strategy=? AND actual_limit_up=1 "
            "ORDER BY score DESC LIMIT 12",
            (predict_date, sid),
        ).fetchall()
        if hit_stocks:
            lines.append("**命中标的（实际涨幅）**：")
            for sym, sn, sc, ap in hit_stocks:
                ap_str = f"{ap:+.1f}%" if ap is not None else ""
                lines.append(f"  {sym} {sn or ''} {ap_str}".rstrip())
            if n_hit and len(hit_stocks) < (n_hit or 0):
                lines.append(f"  > ...共 {n_hit} 只达标，仅展示 Top{len(hit_stocks)}")
        # 列出未命中的标的（symbol + 名称 + 实际涨幅，按实际涨幅降序，最多 12 只）
        miss_stocks = conn.execute(
            "SELECT symbol, name, score, actual_pct FROM limit_up_predictions "
            "WHERE predict_date=? AND strategy=? AND actual_limit_up=0 "
            "ORDER BY actual_pct DESC LIMIT 12",
            (predict_date, sid),
        ).fetchall()
        if miss_stocks:
            n_miss = conn.execute(
                "SELECT COUNT(*) FROM limit_up_predictions "
                "WHERE predict_date=? AND strategy=? AND actual_limit_up=0",
                (predict_date, sid),
            ).fetchone()[0]
            lines.append("**未命中标的（实际涨幅）**：")
            for sym, sn, sc, ap in miss_stocks:
                ap_str = f"{ap:+.1f}%" if ap is not None else "--"
                lines.append(f"  {sym} {sn or ''} {ap_str}".rstrip())
            if n_miss and len(miss_stocks) < n_miss:
                lines.append(f"  > ...共 {n_miss} 只未命中，仅展示 Top{len(miss_stocks)}")
        lines.append("")
    lines.append("")
    lines.append("> 双层口径：主名单=预测日后 5 个交易日最高价摸板；🌟高置信=次日最高价摸板；s5 口径：5 日内最大涨幅≥5% 记为反弹达标。数据仅供参考，非投资建议。")
    return "\n".join(lines)


def _scheduled_send_accuracy(get_db):
    """每个交易日 15:32 推送正确率（验证目标日=今日的预测批次）。

    Args:
        get_db (callable): DB 连接工厂。必须由调用方传进来——本函数在模块级，
            拿不到 create_predictor_blueprint 里那个局部的 get_db，以前直接用会
            NameError，再被下面的 except 吞掉，推送从来没成功过。
    """
    today = datetime.now().date()
    t0 = datetime.now().isoformat(timespec="seconds")
    if today.weekday() >= 5:
        return

    def _run():
        try:
            conn = get_db()
            try:
                trade_date = _latest_trade_date(conn)
                if not trade_date:
                    _hist_record("predictor_accuracy", "schedule", t0, "skipped",
                                 message="库里没有可用交易日")
                    return
                content = _build_accuracy_content(conn, trade_date)
                if not content:
                    print(f"[predictor] {trade_date} 无可验证批次，跳过正确率推送")
                    _hist_record("predictor_accuracy", "schedule", t0, "skipped",
                                 message=f"{trade_date} 无可验证批次")
                    return
                # 追加 AI 复盘解读（已到期验证批次）
                pd_for_interp = _predict_date_for_target(conn, trade_date)
                content = _append_ai_interpret(conn, content, pd_for_interp, label="AI 复盘解读")
                try:
                    result = notifier.push_message(
                        content, title=f"涨停预测正确率 {trade_date}")
                    print(f"[predictor] 正确率推送结果: {result.get('ok')} "
                          f"status={notifier.push_status()}")
                    _hist_record("predictor_accuracy", "schedule", t0,
                                 "ok" if result.get("ok") else "fail", rows=1,
                                 message=f"{trade_date} 正确率推送 ok={result.get('ok')}")
                except Exception as _e:  # noqa
                    print(f"[predictor] 正确率推送失败: {_e}")
                    _hist_record("predictor_accuracy", "schedule", t0, "fail",
                                 message=f"{trade_date} 推送失败: {_e}")
            finally:
                conn.close()
        except Exception as e:
            _hist_record("predictor_accuracy", "schedule", t0, "fail", message=str(e))
    threading.Thread(target=_run, daemon=True).start()
