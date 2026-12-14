# -*- coding: utf-8 -*-
"""美股（行情/榜单/日K/同步）Blueprint。

接口：
- GET  /api/us/indices               三大指数（道指/纳指/标普）
- GET  /api/us/overview              总览（指数 + 涨幅/跌幅/成交额榜 + 数据状态）
- GET  /api/us/quotes                行情（scope=all 全市场榜单 | watchlist 自选）
- GET  /api/us/quote                 单只实时行情
- GET  /api/us/kline                 单只日K（库内优先，缺数据实时抓）
- GET  /api/us/stocklist             名册搜索（自选添加的自动补全）
- POST /api/us/sync                  触发全市场快照同步（异步，~140 请求）
- POST /api/us/backfill              触发历史日K回填（异步，全量约 3.5~4 小时）
- POST /api/us/cancel                取消运行中的同步/回填
- GET  /api/us/status                任务状态 + 库内数据概况
- GET  /api/us/predict/latest        最新一批动量预测（批次汇总 + 明细）
- GET  /api/us/predict/history       历史批次命中率（新→旧）
- GET  /api/us/predict/stats         累计命中率曲线（仅已验证批次）
- POST /api/us/predict/run           触发预测生成（异步：先验证旧批次再出新榜单）
- POST /api/us/predict/verify        触发命中率验证（异步，幂等）

定时任务（挂 qfq 的 APScheduler，任务中心聚合展示）：
- us_daily_sync    美收盘后（北京时间周二~周六 08:30，可在设置里改时间）
- us_daily_watchdog 每小时自检，最近已收盘交易日的数据缺失就补同步
- 预测生成+验证：随同步/回填成功链式触发（task_registry['us_predict_now']）

依赖（由 app.py 注入）：
    get_db, us_market（core.us_market 模块）, task_registry
"""

import json
import threading
from datetime import datetime

from flask import Blueprint, jsonify, request

import core.data_service as ds


def create_us_blueprint(deps):
    get_db = deps['get_db']
    us = deps['us_market']
    task_registry = deps.get('task_registry') if isinstance(deps.get('task_registry'), dict) else {}

    us_bp = Blueprint('us', __name__)

    # ── 任务状态 ──────────────────────────────────────────────────────────────
    _sync_job = {
        "running": False, "started_at": None, "finished_at": None,
        "done": 0, "total": 0, "stage": "", "cancel": False, "cancelled": False,
        "last_error": None, "result": None,
    }
    _backfill_job = {
        "running": False, "started_at": None, "finished_at": None,
        "mode": None, "bars": 0, "total": 0, "done": 0,
        "ok": 0, "skipped": 0, "failed": 0, "fetched": 0,
        "current": None, "cancel": False, "cancelled": False, "last_error": None,
    }
    _watchdog_job = {
        "enabled": True, "last_run": None, "last_status": None, "last_message": "",
    }
    _predict_job = {
        "running": False, "enabled": True, "started_at": None, "finished_at": None,
        "stage": "", "pct": 0, "last_error": None, "result": None,
    }
    _verify_job = {
        "running": False, "started_at": None, "finished_at": None,
        "stage": "", "last_error": None, "result": None,
    }
    _stats_cache = {"ts": 0.0, "data": None}

    def _hist_start(job_id, trigger, started_at, message=""):
        from core import task_history
        return task_history.record_start(job_id, trigger, started_at, message)

    def _hist_finish(run_id, job_id, trigger, started_at, status, rows=0, message=""):
        from core import task_history
        if run_id:
            task_history.finish(run_id, status, rows, message)
        else:
            task_history.record(job_id, trigger, started_at, status, rows, message)

    def _us_stats(conn):
        """库内概况 + 新鲜度（120s 缓存；行数 COUNT 在百万级表上不便宜）。

        🔴 新鲜度按「最近一个覆盖够全的交易日」判（st['session_date']），不是
        MAX(date)：2026-11-20 只有 100 行的同步残片会把 MAX(date) 顶到当天，
        让状态栏谎报「新鲜」，看门狗也因此不再补抓（2026-11-21 修）。
        """
        import time as _t
        now = _t.time()
        if not _stats_cache["data"] or now - _stats_cache["ts"] > 120:
            st = us.db_stats(conn)
            st["latest_session"] = us.latest_completed_session()
            try:
                st["session_date"], st["session_syms"] = us._db_session_info(conn)
            except Exception:
                st["session_date"], st["session_syms"] = None, 0
            st["fresh"] = bool(st.get("session_date")
                               and st["session_date"] >= st["latest_session"])
            _stats_cache.update({"ts": now, "data": st})
        return dict(_stats_cache["data"])

    def _invalidate_stats():
        _stats_cache["ts"] = 0.0

    # ── 后台任务 ──────────────────────────────────────────────────────────────
    def _run_sync(force=False, trigger="manual"):
        """全市场快照同步（后台线程）。"""
        if _sync_job.get("running") or _backfill_job.get("running"):
            return False
        started = datetime.now().isoformat(timespec="seconds")

        def _go():
            run_id = None
            crashed = None
            _sync_job.update({
                "running": True, "started_at": started, "finished_at": None,
                "done": 0, "total": 0, "stage": "快照抓取中", "cancel": False,
                "cancelled": False, "last_error": None, "result": None,
            })
            run_id = _hist_start("us_daily_sync", trigger, started, "美股全市场快照同步开始")
            conn = None
            try:
                conn = us.tune_backfill_conn(get_db())

                def cb(done, total):
                    _sync_job["done"] = done
                    _sync_job["total"] = total

                res = us.sync_daily_snapshot(
                    conn, progress_cb=cb,
                    should_cancel=lambda: _sync_job.get("cancel", False),
                    force=force)
                _sync_job["result"] = res
                if res.get("cancelled"):
                    _sync_job["cancelled"] = True
                if not res.get("ok"):
                    _sync_job["last_error"] = res.get("msg")
                _invalidate_stats()
                status = ("cancelled" if _sync_job.get("cancelled")
                          else ("ok" if res.get("ok") else "fail"))
                _hist_finish(run_id, "us_daily_sync", trigger, started, status,
                             rows=res.get("bars") or 0,
                             message=(res.get("msg") or "")[:300])
                # 数据就绪 → 链式触发美股预测生成（#8 注册后生效，未注册静默跳过）
                if status == "ok" and not res.get("skipped"):
                    fn = task_registry.get('us_predict_now')
                    if fn:
                        try:
                            fn("chain_" + trigger)
                        except Exception:
                            pass
            except Exception as e:
                crashed = str(e)
                _sync_job["last_error"] = f"job crashed: {e}"
                _hist_finish(run_id, "us_daily_sync", trigger, started, "fail",
                             message=("任务异常：" + crashed)[:300])
            finally:
                _sync_job["running"] = False
                _sync_job["finished_at"] = datetime.now().isoformat(timespec="seconds")
                _sync_job["stage"] = ""
                if conn is not None:
                    try:
                        conn.close()
                    except Exception:
                        pass

        threading.Thread(target=_go, daemon=True).start()
        return True

    def _resolve_symbols(raw_symbols):
        """把请求里的代码列表解析成 [(symbol, market_id)]；空列表返回 None（=全名册）。"""
        if not raw_symbols:
            return None
        if isinstance(raw_symbols, str):
            codes = [s.strip() for s in raw_symbols.split(",") if s.strip()]
        else:
            codes = [str(s).strip() for s in raw_symbols if str(s).strip()]
        out = []
        conn = get_db()
        try:
            for code in codes:
                sym = code.upper()
                row = conn.execute(
                    "SELECT market_id FROM us_stock_names WHERE symbol=?", (sym,)).fetchone()
                mid = int(row[0]) if row and row[0] else 0
                if not mid:
                    mid = us._resolve_market_id(conn, sym) or 0
                if mid:
                    out.append((sym, mid))
        finally:
            conn.close()
        return out

    def _run_backfill(mode="init", bars=us.US_HISTORY_DEFAULT_BARS, symbols=None,
                      trigger="manual"):
        """历史日K回填（后台线程）。symbols=None 表示全名册。"""
        if _sync_job.get("running") or _backfill_job.get("running"):
            return False
        started = datetime.now().isoformat(timespec="seconds")

        def _go():
            run_id = None
            crashed = None
            _backfill_job.update({
                "running": True, "started_at": started, "finished_at": None,
                "mode": mode, "bars": int(bars or 0), "total": 0, "done": 0,
                "ok": 0, "skipped": 0, "failed": 0, "fetched": 0,
                "current": None, "cancel": False, "cancelled": False, "last_error": None,
            })
            run_id = _hist_start("us_daily_backfill", trigger, started,
                                 f"美股历史日K回填开始（{mode}，{bars} 根）")
            conn = None
            try:
                conn = us.tune_backfill_conn(get_db())

                def cb(idx, total, info):
                    _backfill_job["done"] = idx
                    _backfill_job["total"] = total
                    _backfill_job["current"] = info.get("symbol")
                    _backfill_job["fetched"] += int(info.get("fetched") or 0)
                    if info.get("error"):
                        _backfill_job["failed"] += 1
                        _backfill_job["last_error"] = f"{info['symbol']}: {info['error']}"
                    elif info.get("skipped"):
                        _backfill_job["skipped"] += 1
                    else:
                        _backfill_job["ok"] += 1

                stats = us.backfill_symbols(
                    conn, symbols, bars=bars, mode=mode, progress_cb=cb,
                    should_cancel=lambda: _backfill_job.get("cancel", False))
                _backfill_job["cancelled"] = bool(stats.get("cancelled"))
                _invalidate_stats()
                # 个别股票失败不算整体失败（与 qfq 口径一致），只有 job 崩了才 fail
                status = "cancelled" if stats.get("cancelled") else "ok"
                _hist_finish(run_id, "us_daily_backfill", trigger, started, status,
                             rows=stats.get("fetched") or 0,
                             message=(f"成功 {stats.get('ok')} 只、跳过 {stats.get('skipped')} 只、"
                                      f"失败 {stats.get('failed')} 只，拉取 {stats.get('fetched')} 条"
                                      + (f"；末次错误：{stats.get('last_error')}"
                                         if stats.get("failed") and stats.get("last_error") else ""))[:300])
                # 回填让历史数据量级变（首次可训练模型）→ 链式触发生成+验证
                if status == "ok" and not stats.get("cancelled"):
                    fn = task_registry.get('us_predict_now')
                    if fn:
                        try:
                            fn("chain_backfill")
                        except Exception:
                            pass
            except Exception as e:
                crashed = str(e)
                _backfill_job["last_error"] = f"job crashed: {e}"
                _hist_finish(run_id, "us_daily_backfill", trigger, started, "fail",
                             message=("任务异常：" + crashed)[:300])
            finally:
                _backfill_job["running"] = False
                _backfill_job["finished_at"] = datetime.now().isoformat(timespec="seconds")
                _backfill_job["current"] = None
                if conn is not None:
                    try:
                        conn.close()
                    except Exception:
                        pass

        threading.Thread(target=_go, daemon=True).start()
        return True

    def _us_watchdog():
        """每小时自检：最近一个已收盘美东交易日的数据缺失就补同步（幂等）。

        以数据本身为判据（不信任 cron 是否准点），与 A 股看门狗同思路。
        美国节假日当天 latest_completed_session 会永远领先 DB——同一目标日
        6 小时内只尝试一次，避免每小时空拉一轮全市场快照。

        🔴 2026-11-21 修：判据从「MAX(date)」改成「最近一个覆盖够全的
        MAX(date)」。原来 2026-11-20 只有 100 行的同步残片就把 MAX(date) 顶到
        当天，看门狗于是认为「数据新鲜」永不补抓，美股全市场一直是 100 只。
        """
        from core import task_settings
        now = datetime.now()
        _watchdog_job["last_run"] = now.isoformat(timespec="seconds")
        if not (task_settings.load().get("us_daily_sync") or {}).get("enabled", True):
            _watchdog_job.update(last_status="disabled", last_message="定时同步已禁用，自检跳过")
            return
        if _sync_job.get("running") or _backfill_job.get("running"):
            _watchdog_job.update(last_status="busy", last_message="有任务在跑，跳过本次自检")
            return
        try:
            latest = us.latest_completed_session()
            conn = get_db()
            try:
                row = conn.execute(
                    "SELECT date FROM us_daily GROUP BY date HAVING COUNT(*) >= ? "
                    "ORDER BY date DESC LIMIT 1", (us.DB_SESSION_MIN,)).fetchone()
                last = (row[0] if row else None) or ""
                try:
                    attempt = json.loads(us.state_get(conn, "watchdog_attempt") or "{}")
                except Exception:
                    attempt = {}
            finally:
                conn.close()
        except Exception as e:
            _watchdog_job.update(last_status="fail", last_message="自检失败：" + str(e)[:150])
            return
        if last >= latest:
            _watchdog_job.update(last_status="ok",
                                 last_message=f"数据新鲜（最新完整交易日 {last}）")
            return
        try:
            at = datetime.fromisoformat(str(attempt.get("at") or ""))
            if attempt.get("session") == latest and (now - at).total_seconds() < 6 * 3600:
                _watchdog_job.update(last_status="skipped",
                                     last_message=f"{latest} 数据缺失但近日已尝试同步，暂不重试")
                return
        except Exception:
            pass
        try:
            conn2 = get_db()
            try:
                us.state_set(conn2, "watchdog_attempt", json.dumps(
                    {"session": latest, "at": now.isoformat(timespec="seconds")}))
                conn2.commit()
            finally:
                conn2.close()
        except Exception:
            pass
        _watchdog_job.update(last_status="running",
                             last_message=f"数据落后（DB {last or '无'} < {latest}），已触发同步")
        _run_sync(force=False, trigger="watchdog")

    def _us_sync_scheduled():
        """定时任务：美收盘后同步（cron 周二~周六 08:30，北京时间）。"""
        if _sync_job.get("running") or _backfill_job.get("running"):
            return
        _run_sync(force=False, trigger="schedule")

    # ── 动量预测任务 ──────────────────────────────────────────────────────────
    def _run_predict(trigger="manual", top_n=30):
        """预测生成（后台线程）：先验证历史批次（幂等），再对最新收盘日生成榜单。"""
        if _predict_job.get("running"):
            return False
        # 链式触发（同步/回填成功后自动）尊开关；手动执行不受影响
        if trigger.startswith("chain") and not _predict_job.get("enabled", True):
            return False
        started = datetime.now().isoformat(timespec="seconds")

        def _go():
            from core import us_predictor
            _predict_job.update({
                "running": True, "started_at": started, "finished_at": None,
                "stage": "验证历史批次…", "pct": 0, "last_error": None, "result": None,
            })
            run_id = _hist_start("us_predict", trigger, started, "美股动量预测开始")
            conn = None
            try:
                conn = get_db()
                us_predictor.ensure_tables(conn)
                vres = us_predictor.verify_pending(
                    conn, progress_cb=lambda p, m: _predict_job.update(stage=m))
                _predict_job["stage"] = "生成榜单…"
                gres = us_predictor.generate_prediction(
                    conn, top_n=top_n, save=True,
                    progress_cb=lambda p, m: _predict_job.update(stage=m, pct=p))
                _predict_job["result"] = {"verify": vres, "generate": {
                    k: gres.get(k) for k in ("ok", "msg", "skipped", "predict_date",
                                             "model", "auc", "n_train", "n_scored",
                                             "n_saved")}}
                if gres.get("ok"):
                    status = "ok"
                    msg = ("已生成 %s 榜单（%s 模式，AUC %s，训练样本 %s；验证 %d 批）"
                           % (gres.get("predict_date"), gres.get("model"),
                              gres.get("auc") if gres.get("auc") is not None else "—",
                              gres.get("n_train"), len(vres.get("verified") or [])))
                elif gres.get("skipped") == "session_open":
                    status = "skipped_session_open"
                    msg = gres.get("msg") or "交易日尚未收盘，跳过"
                else:
                    status = "fail"
                    msg = gres.get("msg") or "生成失败"
                _hist_finish(run_id, "us_predict", trigger, started, status,
                             rows=gres.get("n_saved") or 0, message=msg[:300])
            except Exception as e:
                _predict_job["last_error"] = f"job crashed: {e}"
                _hist_finish(run_id, "us_predict", trigger, started, "fail",
                             message=("任务异常：" + str(e))[:300])
            finally:
                _predict_job["running"] = False
                _predict_job["finished_at"] = datetime.now().isoformat(timespec="seconds")
                _predict_job["stage"] = ""
                if conn is not None:
                    try:
                        conn.close()
                    except Exception:
                        pass

        threading.Thread(target=_go, daemon=True).start()
        return True

    def _run_verify(trigger="manual"):
        """单独触发命中率验证（后台线程，幂等）。"""
        if _verify_job.get("running") or _predict_job.get("running"):
            return False
        started = datetime.now().isoformat(timespec="seconds")

        def _go():
            from core import us_predictor
            _verify_job.update({
                "running": True, "started_at": started, "finished_at": None,
                "stage": "验证中…", "last_error": None, "result": None,
            })
            run_id = _hist_start("us_predict_verify", trigger, started, "美股预测验证开始")
            conn = None
            try:
                conn = get_db()
                us_predictor.ensure_tables(conn)
                vres = us_predictor.verify_pending(conn)
                _verify_job["result"] = vres
                done = vres.get("verified") or []
                status = "ok"
                if done:
                    msg = "已验证 %d 批：%s" % (
                        len(done),
                        "；".join("%s 命中 %d/%d" % (d["predict_date"], d["hits"], d["n"])
                                  for d in done[:5]))
                else:
                    msg = "暂无可验证批次（等待后续 %d 个交易日数据）" % us_predictor.HORIZON
                _hist_finish(run_id, "us_predict_verify", trigger, started, status,
                             rows=len(done), message=msg[:300])
            except Exception as e:
                _verify_job["last_error"] = f"job crashed: {e}"
                _hist_finish(run_id, "us_predict_verify", trigger, started, "fail",
                             message=("任务异常：" + str(e))[:300])
            finally:
                _verify_job["running"] = False
                _verify_job["finished_at"] = datetime.now().isoformat(timespec="seconds")
                _verify_job["stage"] = ""
                if conn is not None:
                    try:
                        conn.close()
                    except Exception:
                        pass

        threading.Thread(target=_go, daemon=True).start()
        return True

    # ── 行情接口 ──────────────────────────────────────────────────────────────
    @us_bp.route('/api/us/indices')
    def api_us_indices():
        """三大指数（道指/纳指/标普）。"""
        return jsonify({"code": 0, "msg": "ok", "data": us.get_indices()})

    _ov_refresh = {'busy': False}

    def _build_us_overview():
        conn = get_db()
        try:
            # 榜单走 get_quotes：美东非盘中直接读收盘快照/库内收盘会话，零网络；
            # 原来 fetch_us_page 一律打东财 clist，周末也要排队 1s+/个榜单。
            from concurrent.futures import ThreadPoolExecutor
            pool = ThreadPoolExecutor(max_workers=4)

            def _page(sort):
                w = us.get_quotes(get_db, scope="all", page=1,
                                  page_size=12, sort=sort) or {}
                return w.get("items") or [], w.get("total") or 0

            try:
                f_g = pool.submit(_page, "chg_desc")
                f_l = pool.submit(_page, "chg_asc")
                f_a = pool.submit(_page, "amount")
                f_i = pool.submit(us.get_indices)
                gainers, _ = f_g.result()
                losers, _ = f_l.result()
                actives, total = f_a.result()
                indices = f_i.result()
            finally:
                pool.shutdown(wait=False)
            for lst in (gainers, losers, actives):
                us.enrich_signals(conn, lst)
            stats = _us_stats(conn)
            try:
                sync_state = json.loads(us.state_get(conn, "snapshot_sync") or "{}")
            except Exception:
                sync_state = {}
        finally:
            conn.close()
        payload = {"code": 0, "msg": "ok", "data": {
            "indices": indices,
            "gainers": [q for q in gainers if q.get("price")],
            "losers": [q for q in losers if q.get("price")],
            "actives": actives,
            "total_syms": total,
            "stats": stats,
            "sync_state": sync_state,
            "sync_job": dict(_sync_job),
            "server_time": datetime.now().isoformat(timespec="seconds"),
        }}
        ds.cache_set('us_overview', payload)
        return payload

    @us_bp.route('/api/us/overview')
    def api_us_overview():
        """美股总览：指数 + 涨幅/跌幅/成交额榜 + 数据状态（15s 缓存，过期先给旧值）。"""
        cached, is_stale = ds.cache_get('us_overview', ttl=15, stale_ttl=600)
        if cached is not None and not is_stale:
            return jsonify(cached)
        if cached is not None:
            if not _ov_refresh['busy']:
                _ov_refresh['busy'] = True

                def _bg():
                    try:
                        _build_us_overview()
                    except Exception:
                        pass
                    finally:
                        _ov_refresh['busy'] = False

                threading.Thread(target=_bg, daemon=True,
                                 name='us-overview-refresh').start()
            return jsonify(cached)
        return jsonify(_build_us_overview())

    @us_bp.route('/api/us/quotes')
    def api_us_quotes():
        """行情聚合。scope=all 全市场榜单（可分页/排序）；watchlist 自选。"""
        scope = request.args.get('scope', 'watchlist')
        page = request.args.get('page', 1)
        page_size = request.args.get('page_size', 100)
        sort = request.args.get('sort', 'amount')
        wrapped = us.get_quotes(get_db, scope=scope, page=page,
                                page_size=page_size, sort=sort)
        if wrapped is None:
            return jsonify({"code": 1, "msg": "行情获取失败（接口超时且无旧缓存）"}), 502
        return jsonify({"code": 0, "msg": "ok", "data": wrapped,
                        "ts": int(datetime.now().timestamp())})

    @us_bp.route('/api/us/quote')
    def api_us_quote():
        """单只实时行情（新浪 → 东财 → 库内最新日K 三级兜底）。"""
        symbol = (request.args.get('symbol') or '').strip().upper()
        if not symbol:
            return jsonify({"code": 1, "msg": "symbol required"}), 400
        cache_key = f'us_single_{symbol}'
        cached, is_stale = ds.cache_get(cache_key, ttl=5, stale_ttl=600)
        if not is_stale and cached is not None:
            return jsonify({"code": 0, "msg": "ok", "data": cached})
        conn = get_db()
        try:
            q = us.get_quote(conn, symbol)
        finally:
            conn.close()
        if q:
            ds.cache_set(cache_key, q)
            return jsonify({"code": 0, "msg": "ok", "data": q})
        if cached is not None:
            return jsonify({"code": 0, "msg": "ok", "data": cached, "stale": True})
        return jsonify({"code": 1, "msg": "获取失败"}), 500

    @us_bp.route('/api/us/kline')
    def api_us_kline():
        """单只日K（库内优先；不足时实时抓取入库）。days 默认 250，上限 2000。"""
        symbol = (request.args.get('symbol') or '').strip().upper()
        if not symbol:
            return jsonify({"code": 1, "msg": "symbol required"}), 400
        try:
            days = min(max(int(request.args.get('days', 250)), 5), 2000)
        except Exception:
            days = 250
        conn = get_db()
        try:
            bars, source = us.get_kline(conn, symbol, days=days)
        finally:
            conn.close()
        return jsonify({"code": 0, "msg": "ok", "data": bars, "source": source,
                        "ts": int(datetime.now().timestamp())})

    @us_bp.route('/api/us/stocklist')
    def api_us_stocklist():
        """名册搜索（代码/名称模糊），默认返回前 100 条；名册为空时提示先同步。"""
        q = request.args.get('q', '')
        try:
            limit = min(max(int(request.args.get('limit', 100)), 1), 500)
        except Exception:
            limit = 100
        conn = get_db()
        try:
            items = us.search_stocks(conn, q, limit)
        finally:
            conn.close()
        return jsonify({"code": 0, "msg": "ok", "data": items})

    # ── 板块 / 明日推荐 / 星财富自选（2026-11-20，美股 tab 对齐 A股）─────────
    @us_bp.route('/api/us/sectors')
    def api_us_sectors():
        """美股热门板块（按东财 GICS 一级行业聚合，快照数据）。"""
        cached, is_stale = ds.cache_get('us_sectors', ttl=300, stale_ttl=86400)
        if not is_stale and cached is not None:
            return jsonify(cached)
        agg = us.sector_aggregate()
        # 🔴 前端 apiGet 只返回 json.data：sectors / meta 必须一起塞进 data，
        # 原来把列表直接放 data、meta 放顶层，前端拿到的是数组、d.sectors 恒 undefined。
        payload = {"code": 0, "msg": "ok", "data": {
            "sectors": agg["sectors"], "meta": agg["meta"],
            "server_time": datetime.now().isoformat(timespec="seconds")}}
        if agg["sectors"]:
            ds.cache_set('us_sectors', payload)
        return jsonify(payload)

    @us_bp.route('/api/us/sectors/constituents')
    def api_us_sector_constituents():
        """板块成分股（快照，当日涨跌幅降序）。industry 传行业中文名。"""
        industry = (request.args.get('industry') or '').strip()
        if not industry:
            return jsonify({"code": 1, "msg": "industry required"}), 400
        try:
            limit = min(max(int(request.args.get('limit', 200)), 1), 1000)
        except Exception:
            limit = 200
        d = us.sector_constituents(industry, limit)
        return jsonify({"code": 0, "msg": "ok", "data": d})

    @us_bp.route('/api/us/recommend')
    def api_us_recommend():
        """美股明日推荐（透明多因子打分，快照定池 + 库内日K算因子）。"""
        try:
            top = min(max(int(request.args.get('top', 20)), 5), 100)
        except Exception:
            top = 20
        _, meta = us.load_snapshot()
        cache_key = f'us_recommend_{top}_{meta.get("ts") or 0}'
        if request.args.get('force') not in ('1', 'true'):
            cached, is_stale = ds.cache_get(cache_key, ttl=600, stale_ttl=86400)
            if not is_stale and cached is not None:
                return jsonify(cached)
        conn = get_db()
        try:
            d = us.daily_recommend(conn, top=top)
        finally:
            conn.close()
        payload = {"code": 0, "msg": "ok", "data": d}
        if d.get("items"):
            ds.cache_set(cache_key, payload)
        return jsonify(payload)

    @us_bp.route('/api/us/fxwatch')
    def api_us_fxwatch():
        """星财富自选（美股部分）：fx 配置 watchlist 里 us* 的码 + 批量行情。

        行情优先星财智 SDK（登录才可用），拿不到的码兜底新浪 gb_；两路都缺的
        标 ok=False 并把原因带回去，前端显示「暂无数据」而不是编价格。
        """
        try:
            import core.fx_client as fxm
            client = fxm.FxClient.instance()
            codes_all = list(getattr(client, "watchlist", []) or [])
            enabled = bool(getattr(client, "enabled", False))
        except Exception as e:
            codes_all, enabled = [], False
            fx_err = str(e)
        else:
            fx_err = None
        pairs = [(c, str(c)[2:].upper()) for c in codes_all
                 if str(c).lower().startswith("us") and len(str(c)) > 2]
        # 持仓里的美股也并进自选（2026-11-21）：星财智 OpenAPI 只放行
        # quote / kline / get_assets / get_holdings 这几个只读接口，**没有「券商自选列表」**，
        # 本地 watchlist 又是手写的 → 自己持有的票（如 usQQQ）反倒不在自选里。
        # 只在输出侧合并、不写回 fx_openapi.json；前端靠 from_holding 区分（这类行不给 ✕）。
        holding_syms = set()
        holding_names = {}
        if enabled:
            try:
                have = {p[0] for p in pairs}
                for h in (client.holdings() or {}).get("holdings") or []:
                    c = str(h.get("code") or "")
                    sym = c[2:].upper()
                    if c.lower().startswith("us") and len(c) > 2 and c not in have and sym:
                        pairs.append((c, sym))
                        holding_syms.add(sym)
                        holding_names[sym] = h.get("name")
            except Exception as e:
                # 持仓拉不到不影响自选本身（只是少几行），别把错误盖到 error 字段上
                print(f"[us] fxwatch 并入持仓失败: {e}")
        items, err = [], None
        if pairs:
            sym_names, sym_ind = {}, {}
            conn = get_db()
            try:
                marks = ",".join("?" * len({p[1] for p in pairs}))
                for r in conn.execute(
                    f"SELECT symbol, name, industry FROM us_stock_names "
                    f"WHERE symbol IN ({marks})",
                    tuple({p[1] for p in pairs})).fetchall():
                    sym_names[r[0]] = r[1]
                    sym_ind[r[0]] = r[2]
            except Exception:
                pass
            finally:
                conn.close()
            by_sym = {p[1]: p[0] for p in pairs}
            # 星财智批量报价（SDK 30s 缓存；未登录/断连时整体失败，走新浪兜底）
            fx_quotes = {}
            if enabled:
                try:
                    for q in (client.quotes() or {}).get("quotes") or []:
                        sym = (q.get("symbol") or "").upper()
                        if sym in by_sym:
                            fx_quotes[sym] = q
                except Exception as e:
                    err = "星财智行情不可用：" + str(e)[:120]
            missing = [s for s in by_sym if s not in fx_quotes]
            sina_quotes = {}
            if missing:
                try:
                    sina_quotes = {q["symbol"]: q
                                   for q in us.fetch_sina_us_quotes(missing)}
                except Exception as e:
                    err = (err + "；" if err else "") + "新浪兜底失败：" + str(e)[:120]
            for sym, code in by_sym.items():
                q = fx_quotes.get(sym) or sina_quotes.get(sym) or {}
                items.append({
                    "code": code, "symbol": sym,
                    # 持仓名优先（新浪给的名字会截断成「纳百ETF」），其余仍走券商/本地名表
                    "name": (holding_names.get(sym) or q.get("name")
                             or sym_names.get(sym) or sym),
                    "industry": sym_ind.get(sym) or None,
                    "price": q.get("price"),
                    "change_pct": q.get("chgPct") if q.get("chgPct") is not None
                                  else q.get("change_pct"),
                    "amount": q.get("turnover") if q.get("turnover") is not None
                              else q.get("amount"),
                    "currency": q.get("currency"),
                    "trade_status": q.get("tradeStatus") or q.get("trade_status"),
                    "source": "fx" if sym in fx_quotes else ("sina" if sym in sina_quotes else None),
                    "from_holding": sym in holding_syms,
                })
        return jsonify({"code": 0, "msg": "ok", "data": {
            "enabled": enabled, "count": len(items), "items": items,
            "error": err or fx_err,
        }})

    # ── 同步 / 回填 ───────────────────────────────────────────────────────────
    @us_bp.route('/api/us/sync', methods=['POST'])
    def api_us_sync():
        """触发全市场快照同步（异步；同日已同步非盘中快照时自动跳过）。"""
        if _sync_job.get("running") or _backfill_job.get("running"):
            return jsonify({"code": 1, "msg": "已有美股同步/回填任务在跑", "status": dict(_sync_job)}), 409
        body = request.get_json(silent=True) or {}
        force = bool(body.get("force"))
        _run_sync(force=force, trigger="manual")
        return jsonify({"code": 0, "msg": "已触发同步（异步，约 2~3 分钟）"})

    @us_bp.route('/api/us/backfill', methods=['POST'])
    def api_us_backfill():
        """触发历史日K回填（异步）。

        Body (JSON, 均可选):
            mode (str):    "init"（默认）| "incremental"
            bars (int):    init 模式每只的初始根数，默认 500
            symbols:       指定代码（str 逗号分隔或 list），缺省为全名册
        """
        if _sync_job.get("running") or _backfill_job.get("running"):
            return jsonify({"code": 1, "msg": "已有美股同步/回填任务在跑", "status": dict(_backfill_job)}), 409
        body = request.get_json(silent=True) or {}
        mode = body.get("mode") or "init"
        if mode not in ("init", "incremental"):
            return jsonify({"code": 1, "msg": "mode 必须是 init 或 incremental"}), 400
        try:
            bars = max(60, min(int(body.get("bars") or us.US_HISTORY_DEFAULT_BARS), 3000))
        except Exception:
            bars = us.US_HISTORY_DEFAULT_BARS
        try:
            symbols = _resolve_symbols(body.get("symbols"))
        except Exception as e:
            return jsonify({"code": 1, "msg": f"symbols 解析失败: {e}"}), 400
        if body.get("symbols") and not symbols:
            return jsonify({"code": 1, "msg": "指定的代码都不在美股名册（可先同步名册）"}), 400
        est_min = None
        if mode == "init":
            n = len(symbols) if symbols else None
            if n:
                est_min = int(n * 1.2 / 60)   # 1.05s 节流 + 开销 ≈ 1.2s/只
        _run_backfill(mode=mode, bars=bars, symbols=symbols, trigger="manual")
        msg = "已触发历史回填（异步）"
        if est_min:
            msg += f"，{len(symbols)} 只预计约 {est_min} 分钟"
        elif not symbols:
            msg += "，全名册约 13800 只、预计 3.5~4.5 小时（可随时取消，支持断点续跑）"
        return jsonify({"code": 0, "msg": msg, "total": len(symbols) if symbols else None})

    @us_bp.route('/api/us/cancel', methods=['POST'])
    def api_us_cancel():
        """取消运行中的同步/回填（当前一只股票完成后退出，已写入数据保留）。"""
        if _sync_job.get("running"):
            _sync_job["cancel"] = True
            return jsonify({"code": 0, "msg": "已请求取消同步", "job": "sync"})
        if _backfill_job.get("running"):
            _backfill_job["cancel"] = True
            return jsonify({"code": 0, "msg": "已请求取消回填", "job": "backfill"})
        return jsonify({"code": 1, "msg": "当前无运行中的美股任务"}), 409

    @us_bp.route('/api/us/status')
    def api_us_status():
        """任务状态 + 库内数据概况（含 ETA 估算，供前端进度条）。"""
        conn = get_db()
        try:
            stats = _us_stats(conn)
        finally:
            conn.close()
        sync = dict(_sync_job)
        if sync.get("running") and sync.get("started_at") and sync.get("done"):
            try:
                elapsed = (datetime.now()
                           - datetime.fromisoformat(sync["started_at"])).total_seconds()
                if sync.get("total") and sync["done"]:
                    sync["pct"] = round(sync["done"] * 100.0 / sync["total"], 1)
                    sync["eta_seconds"] = int(elapsed / sync["done"]
                                              * (sync["total"] - sync["done"]))
            except Exception:
                pass
        bf = dict(_backfill_job)
        if bf.get("running") and bf.get("started_at") and bf.get("done"):
            try:
                elapsed = (datetime.now()
                           - datetime.fromisoformat(bf["started_at"])).total_seconds()
                bf["pct"] = round(bf["done"] * 100.0 / (bf["total"] or 1), 1)
                if bf.get("done"):
                    bf["eta_seconds"] = int(elapsed / bf["done"] * (bf["total"] - bf["done"]))
            except Exception:
                pass
        try:
            from core import us_predictor
            model = us_predictor.model_info()
        except Exception:
            model = {"trained": False}
        return jsonify({"code": 0, "msg": "ok", "data": {
            "db": stats, "sync_job": sync, "backfill_job": bf,
            "watchdog_job": dict(_watchdog_job),
            "predict_job": dict(_predict_job), "verify_job": dict(_verify_job),
            "model": model,
            "server_time": datetime.now().isoformat(timespec="seconds"),
        }})

    # ── 动量预测 ──────────────────────────────────────────────────────────────
    @us_bp.route('/api/us/predict/latest')
    def api_us_predict_latest():
        """最新一批预测（批次汇总 + 明细，含命中率与验证结果）。"""
        from core import us_predictor
        try:
            limit = min(max(int(request.args.get('limit', 50)), 1), 200)
        except Exception:
            limit = 50
        conn = get_db()
        try:
            us_predictor.ensure_tables(conn)
            data = us_predictor.get_latest(conn, limit)
        finally:
            conn.close()
        return jsonify({"code": 0, "msg": "ok", "data": data})

    @us_bp.route('/api/us/predict/history')
    def api_us_predict_history():
        """历史批次命中率（新→旧）。"""
        from core import us_predictor
        try:
            limit = min(max(int(request.args.get('limit', 30)), 1), 200)
        except Exception:
            limit = 30
        conn = get_db()
        try:
            us_predictor.ensure_tables(conn)
            data = us_predictor.get_history(conn, limit)
        finally:
            conn.close()
        return jsonify({"code": 0, "msg": "ok", "data": {"runs": data}})

    @us_bp.route('/api/us/predict/stats')
    def api_us_predict_stats():
        """累计命中率曲线（仅已验证批次）。"""
        from core import us_predictor
        try:
            limit = min(max(int(request.args.get('limit', 120)), 1), 500)
        except Exception:
            limit = 120
        conn = get_db()
        try:
            us_predictor.ensure_tables(conn)
            data = us_predictor.get_stats(conn, limit)
        finally:
            conn.close()
        return jsonify({"code": 0, "msg": "ok", "data": data})

    @us_bp.route('/api/us/predict/run', methods=['POST'])
    def api_us_predict_run():
        """手动触发预测生成（异步：先验证历史批次，再生成最新榜单，幂等）。"""
        if _predict_job.get("running"):
            return jsonify({"code": 1, "msg": "已有一个预测任务在跑"}), 409
        body = request.get_json(silent=True) or {}
        try:
            top_n = min(max(int(body.get("top_n") or 30), 5), 100)
        except Exception:
            top_n = 30
        _run_predict(trigger="manual", top_n=top_n)
        return jsonify({"code": 0,
                        "msg": "已触发美股动量预测（异步：验证历史批次 + 生成最新榜单，"
                               "首次训练约需 1~2 分钟）"})

    @us_bp.route('/api/us/predict/verify', methods=['POST'])
    def api_us_predict_verify():
        """手动触发命中率验证（异步，幂等：只算攒够 5 根前向日K 的批次）。"""
        if _predict_job.get("running") or _verify_job.get("running"):
            return jsonify({"code": 1, "msg": "已有验证/预测任务在跑"}), 409
        _run_verify(trigger="manual")
        return jsonify({"code": 0, "msg": "已触发命中率验证（异步，稍后刷新看结果）"})

    # ── 定时任务注册（挂到 qfq 的 APScheduler 上）────────────────────────────
    def _build_schedulers():
        from core import task_settings
        sched = (task_registry.get('scheduler_holder') or [None])[0]
        if sched is None:
            return
        try:
            from apscheduler.triggers.cron import CronTrigger
            from apscheduler.triggers.interval import IntervalTrigger
        except ImportError:
            return
        conf = task_settings.load().get("us_daily_sync") or {}
        try:
            h, m = str(conf.get("time") or "08:30").split(":")
        except Exception:
            h, m = "08", "30"
        # 美股周一~五交易，收盘 16:00 ET = 北京时间次日 04:00/05:00，
        # 故触发日取周二~周六（08:30 时盘后也结束，快照为当日完整 OHLC）
        try:
            sched.add_job(
                _us_sync_scheduled,
                CronTrigger(hour=int(h), minute=int(m), day_of_week="tue-sat"),
                id="us_daily_sync", name="美股快照同步（美收盘后）",
                replace_existing=True, max_instances=1,
                misfire_grace_time=6 * 3600, coalesce=True,
            )
            sched.add_job(
                _us_watchdog, IntervalTrigger(minutes=60),
                id="us_daily_watchdog", name="美股数据新鲜度看门狗（每小时）",
                replace_existing=True, max_instances=1,
                misfire_grace_time=600, coalesce=True,
            )
            # 重启后恢复禁用状态：task_settings 里 enabled=False 时把 job 直接 pause，
            # 否则界面上显示「已禁用」但调度器仍在按时触发
            if not conf.get("enabled", True):
                sched.pause_job("us_daily_sync")
        except Exception as e:
            print(f"[us] 定时任务注册失败: {e}")

    _build_schedulers()

    task_registry.update({
        'us_sync_job': _sync_job,
        'us_backfill_job': _backfill_job,
        'us_watchdog_job': _watchdog_job,
        'us_predict_job': _predict_job,
        'us_verify_job': _verify_job,
        'us_sync_now': lambda trigger="manual": _run_sync(force=False, trigger=trigger),
        'us_backfill_view': api_us_backfill,
        'us_watchdog_now': lambda: threading.Thread(target=_us_watchdog, daemon=True).start(),
        'us_predict_now': lambda trigger="manual": _run_predict(trigger),
        'us_verify_now': lambda trigger="manual": _run_verify(trigger),
        'us_scheduler_holder': task_registry.get('scheduler_holder'),
    })

    return us_bp
