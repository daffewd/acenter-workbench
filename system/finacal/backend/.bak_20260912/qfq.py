"""QFQ 日线数据刷新 + 每日自动快照调度路由。

包含以下接口：
- POST /api/qfq/refresh        触发 qfq_daily 增量/回填刷新（异步）
- POST /api/qfq/cancel         取消当前刷新任务
- GET  /api/qfq/status         查询刷新任务状态
- GET  /api/qfq/freshness      各股票数据新鲜度统计
- GET  /api/admin/schedule     查询每日自动快照定时任务状态
- POST /api/admin/schedule     启用/禁用定时任务，或立即触发
"""

import os
import sqlite3
import threading
import time
from datetime import datetime, timedelta, date as _date

from flask import Blueprint, jsonify, request

# 增量刷新的哨兵下界：只需早于库里任何一天，真正的起点由每只股票自己的
# max_date+1 决定（见 qfq_store.backfill_symbol 的 incremental 参数）。
# 传它时必须同时带 incremental=True：否则 backfill_symbol 的收窄条件恒假，
# 每只股票都会从这天开始重拉全部历史，全 A 一轮白打 5 倍请求。
QFQ_INCREMENTAL_FLOOR = "2005-01-01"


def _tune_backfill_conn(conn):
    """给补数连接设写入侧 PRAGMA，返回同一个连接。

    补数期间 upsert_bars 每只股票 commit 一次，全 A 一轮 5572 次。synchronous=FULL
    下每次 commit 都 fsync，实测 16.7 秒/轮；WAL 模式改 NORMAL 只在断电时丢最后
    几个事务、不会损坏库，实测降到 1.7 秒/轮。
    cache_size 给 256MB（负值单位是 KB）：够覆盖 idx_qfq_date 的热区，又不会在
    31.7GB 内存、空闲只剩几 GB 的机器上挤占别的进程 —— stock_picker 的一次性
    构建任务用的是 2GB，那是短命进程，别照抄到常驻补数连接上。
    """
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA synchronous=NORMAL")
    conn.execute("PRAGMA cache_size=-262144")
    return conn


def _calendar_since(conn):
    """补数开始前日历表（qfq_date_stats）的最后一天，用于补完后只增量重算这几天。

    全量重建要扫完 1556 万行的 date 索引，实测 2.1 秒/轮，而日常增量只涉及 1~3 天
    （实测 0.6 ms）。日历表还不存在或为空时返回 None，让 refresh 走一次全量把表建起来。
    必须在 backfill_universe 之前取：补完再取就拿到新日期了，等于什么都没重算。
    """
    try:
        row = conn.execute("SELECT MAX(date) FROM qfq_date_stats").fetchone()
        return row[0] if row and row[0] else None
    except Exception:
        return None


def create_qfq_blueprint(deps):
    """创建 QFQ 数据刷新与调度 Blueprint。

    Args:
        deps (dict): 依赖字典，包含：
            get_db (callable):                  DB 连接工厂。
            db_path (str):                      SQLite 数据库文件路径。
            fetch_zzshare_a_stocks (callable):  拉取全 A 股票列表。
            fetch_a_share_universe (callable):  拉取全 A 行情快照。
            recommender (module):               recommender 模块（含 save_snapshot / ensure_tables）。

    Returns:
        Blueprint: Flask Blueprint 实例。
    """
    get_db = deps['get_db']
    db_path = deps['db_path']
    fetch_zzshare_a_stocks = deps['fetch_zzshare_a_stocks']
    fetch_a_share_universe = deps['fetch_a_share_universe']
    recommender = deps['recommender']
    # 共享任务注册表：定时任务 tab（routes/tasks.py）读这里的闭包内状态
    task_registry = deps.get('task_registry') if isinstance(deps.get('task_registry'), dict) else {}

    qfq_bp = Blueprint('qfq', __name__)
    disable_qfq_startup = os.environ.get("FINACAL_DISABLE_QFQ_STARTUP", "").strip().lower() in {
        "1", "true", "yes", "on",
    }

    # ── 任务状态 ──────────────────────────────────────────────────────────────
    _qfq_job = {
        "running": False,
        "started_at": None, "finished_at": None,
        "total": 0, "done": 0, "ok": 0, "skipped": 0, "failed": 0,
        "fetched": 0,
        "current": None, "last_error": None,
        "mode": None, "start_date": None, "end_date": None,
        "cancel": False, "cancelled": False,
    }

    _daily_snapshot_job = {
        "enabled": True,
        "next_run": None,
        "last_run": None,
        "last_status": None,
        "last_message": "",
        "last_rows": 0,
        "scheduled_hour": 15,
        "scheduled_minute": 35,
    }

    _scheduler_holder = [None]
    _db_stat_cache = {'ts': 0.0, 'n_syms': 0, 'd_min': None, 'd_max': None}

    # ── 后台 qfq 回填线程 ─────────────────────────────────────────────────────
    def _qfq_run_job(mode, start_date, end_date, symbols, qps, trigger="manual"):
        """后台线程执行 qfq 回填，更新 _qfq_job 状态。

        Args:
            mode (str):       "refresh" | "backfill"
            start_date (str): YYYY-MM-DD
            end_date (str):   YYYY-MM-DD
            symbols (list):   股票代码列表
            qps (float):      每秒请求数上限
        """
        import core.qfq_store as qfq_store
        conn = _tune_backfill_conn(sqlite3.connect(db_path, timeout=30))
        recommender.ensure_tables(conn)
        started_at = datetime.now().isoformat(timespec="seconds")
        run_id = None
        crashed = None   # 只记「整个 job 崩了」，不跟单股失败混用
        try:
            _qfq_job.update({
                "running": True,
                "started_at": started_at,
                "finished_at": None,
                "total": len(symbols),
                "done": 0, "ok": 0, "skipped": 0, "failed": 0,
                "fetched": 0,
                "current": None, "last_error": None,
                "mode": mode, "start_date": start_date, "end_date": end_date,
                "cancel": False, "cancelled": False,
            })
            # 先占一条 running 历史：补数可能跑几个小时，别等结束才让人知道它在跑
            run_id = _hist_start("qfq_daily_refresh", trigger, started_at,
                                 "%s 模式 %s~%s，共 %s 只" % (
                                     mode, start_date, end_date, len(symbols)))

            def cb(idx, total, res):
                _qfq_job["done"] = idx
                _qfq_job["current"] = res["symbol"]
                _qfq_job["fetched"] += int(res.get("fetched") or 0)
                if res["error"]:
                    _qfq_job["failed"] += 1
                    _qfq_job["last_error"] = f"{res['symbol']}: {res['error'][:80]}"
                elif res.get("skipped"):
                    _qfq_job["skipped"] += 1
                else:
                    _qfq_job["ok"] += 1

            cal_since = _calendar_since(conn)
            result = qfq_store.backfill_universe(
                conn, symbols, start_date, end_date, qps=qps, progress_cb=cb,
                should_cancel=lambda: _qfq_job.get("cancel", False),
                # refresh 是日常增量，每只只拉自己缺的那几天；
                # backfill 是显式指定历史区间，必须严格照传的日期拉。
                incremental=(mode == "refresh"),
            )
            if hasattr(recommender, "refresh_qfq_date_stats"):
                recommender.refresh_qfq_date_stats(conn, since_date=cal_since)
            if result.get("cancelled"):
                _qfq_job["cancelled"] = True
        except Exception as e:
            crashed = str(e)
            _qfq_job["last_error"] = f"job crashed: {e}"
        finally:
            _qfq_job["running"] = False
            cancelled = bool(_qfq_job.get("cancelled"))
            fail_n = int(_qfq_job.get("failed") or 0)
            # 个别股票拉不到不算整体失败（cb 里也会写 last_error），只有整个 job
            # 崩了才计 fail。否则一只票失败就能把当天的涨停预测整个堵掉，
            # 口径与定时路径保持一致。
            status = "cancelled" if cancelled else ("fail" if crashed else "ok")
            _hist_finish(run_id, "qfq_daily_refresh", trigger,
                         _qfq_job.get("started_at") or started_at,
                         status, rows=_qfq_job.get("fetched") or 0,
                         message=("成功 %s 只、跳过 %s 只、失败 %s 只（共 %s 只），拉取 %s 条"
                                  % (_qfq_job.get("ok"), _qfq_job.get("skipped"), fail_n,
                                     _qfq_job.get("total"), _qfq_job.get("fetched")))
                         + (("；任务异常：" + crashed) if crashed else "")
                         + (("；末次单股错误：" + str(_qfq_job.get("last_error")))
                            if fail_n and _qfq_job.get("last_error") else ""))
            # 补数改了数据 → 新鲜度缓存作废（下次打开面板后台重算，不阻塞请求）
            _invalidate_freshness()
            # 手动补数/刷新完成 → 链式触发涨停预测（仅当有新预测才推送）
            if not cancelled and not crashed:
                _chain_predictor(trigger)
                _chain_picker(trigger)
            _qfq_job["finished_at"] = datetime.now().isoformat(timespec="seconds")
            _qfq_job["current"] = None
            try:
                conn.close()
            except Exception:
                pass

    # ── 每日快照定时任务 ──────────────────────────────────────────────────────
    def _hist_record(job_id, trigger, started_at, status, rows=0, message=""):
        """写一条执行历史到独立小库（core/task_history.py，内部吞异常不影响任务）。"""
        from core import task_history
        task_history.record(job_id, trigger, started_at, status, rows, message)

    def _hist_start(job_id, trigger, started_at, message=""):
        """占一条 running 历史，返回 row id（写库失败返回 None）。"""
        from core import task_history
        return task_history.record_start(job_id, trigger, started_at, message)

    def _hist_finish(run_id, job_id, trigger, started_at, status, rows=0, message=""):
        """把 _hist_start 占的行收成终态；当初没占到行就退化成补写一条完整记录。"""
        from core import task_history
        if run_id:
            task_history.finish(run_id, status, rows, message)
        else:
            task_history.record(job_id, trigger, started_at, status, rows, message)

    def _chain_predictor(trigger):
        """数据拉取完成后链式触发涨停预测生成+飞书推送。

        predictor 蓝图通过 task_registry 暴露 run_generate_and_notify（异步、幂等：
        已生成的策略跳过，链式触发仅当有新预测才推送）。任务未注册/失败均静默。
        """
        fn = task_registry.get('predictor_generate_now')
        if not fn:
            return
        try:
            fn("chain_" + trigger)
        except Exception:
            pass

    def _chain_picker(trigger, delay_sec=180):
        """数据拉取完成后链式触发派生表增量构建（动量表 + 综合指标表）。

        两张表原来只有手动 POST 接口，没人点就一直停在旧日期（实测停在 2026-07-16、
        落后 35 个交易日），选股策略全部回落到实时计算慢路径。

        排在 _chain_predictor 之后、并刻意错开 delay_sec 秒：预测生成要推飞书，是用户
        最关心的；派生表构建要几分钟。两者都写库，而 SQLite 是单写者，同时开写会互相
        等锁（get_db 的 timeout 只有 10 秒，撞上直接 "database is locked"）。
        任务未注册/失败均静默。
        """
        fn = task_registry.get('picker_build_now')
        if not fn:
            return

        def _go():
            try:
                time.sleep(delay_sec)
                fn("chain_" + trigger)
            except Exception:
                pass

        threading.Thread(target=_go, daemon=True).start()

    # 定时增量的重试参数：名册接口抖动是常态，一次失败就等到明天代价太大
    _QFQ_RETRY_MAX = 3
    _QFQ_RETRY_DELAY_SEC = 600

    def _universe_symbols_from_db(conn):
        """降级源：用库里已有的股票清单（daily_snapshot 最新一天）。

        说明:
            别改成 SELECT DISTINCT symbol FROM qfq_daily —— 那张表 4GB 出头，
            实测这条要 35 秒；daily_snapshot 最新日只要 0.02 秒，而且它就是同一天
            15:35 快照任务刚写进去的，新鲜度不比名册接口差。

        返回值:
            list[str]: 股票代码列表，取不到时返回空列表。
        """
        try:
            rows = conn.execute(
                "SELECT symbol FROM daily_snapshot "
                "WHERE date = (SELECT MAX(date) FROM daily_snapshot)"
            ).fetchall()
        except Exception:
            return []
        return [str(r[0]).strip() for r in rows if r and str(r[0]).strip()]

    def _resolve_refresh_universe(conn):
        """定时增量要刷的股票清单：名册接口优先，拉空就降级用库内清单。

        说明:
            fetch_zzshare_a_stocks 返回的是 [{"symbol":..., "name":...}]，必须取出
            symbol 再往下传；直接把 dict 列表丢给 backfill_universe 会在 sqlite
            绑定参数处炸。

        返回值:
            tuple(list, str): (代码列表, 来源说明，用于写进执行历史)
        """
        symbols = []
        note = ""
        try:
            rows = fetch_zzshare_a_stocks() if callable(fetch_zzshare_a_stocks) else fetch_zzshare_a_stocks
            for item in (rows or []):
                code = item.get("symbol") if isinstance(item, dict) else item
                code = str(code or "").strip()
                if code:
                    symbols.append(code)
        except Exception as e:
            note = "名册接口异常：%s；" % str(e)[:80]
        if symbols:
            return symbols, "名册接口 %s 只" % len(symbols)
        fallback = _universe_symbols_from_db(conn)
        return fallback, note + "名册接口没拿到，降级用库内清单 %s 只" % len(fallback)

    def _scheduled_qfq_daily_refresh(attempt=1):
        """定时任务：每个交易日 16:30 增量更新 qfq_daily 日K线。

        用 zzshare 数据源（无需 QMT 网关），从每只股票的 max_date 之后增量拉取。
        周末跳过。名册接口拉空时降级用库内已有清单，失败最多重试 3 次、间隔 10 分钟。

        Args:
            attempt (int): 第几次尝试，重试时由自身递增传入。
        """
        import threading
        from core import task_settings
        import core.qfq_store as qfq_store
        today = datetime.now().date()
        if today.weekday() >= 5:
            return  # 周末跳过

        def _retry_later():
            """失败后隔 10 分钟再跑一次；次数用完就不再排，返回一段写进历史的说明。"""
            if attempt >= _QFQ_RETRY_MAX:
                return "；已重试 %s 次仍失败，今天不再重试" % _QFQ_RETRY_MAX
            timer = threading.Timer(
                _QFQ_RETRY_DELAY_SEC,
                lambda: _scheduled_qfq_daily_refresh(attempt + 1),
            )
            timer.daemon = True
            timer.start()
            return "；%s 分钟后重试（第 %s/%s 次）" % (
                _QFQ_RETRY_DELAY_SEC // 60, attempt + 1, _QFQ_RETRY_MAX)

        def _run():
            t0 = datetime.now().isoformat(timespec="seconds")
            tag = "" if attempt == 1 else "[第 %s/%s 次] " % (attempt, _QFQ_RETRY_MAX)
            qps_setting = task_settings.load()["qfq_daily_refresh"].get("qps", 7.0)
            conn = None
            run_id = None
            # 手动补数正在跑时不去抢 _qfq_job：抢了两边的进度计数会搅在一起，
            # 而且取消按钮会把两个任务一起停掉。
            owns_job = not _qfq_job.get("running")
            try:
                conn = _tune_backfill_conn(get_db())
                symbols, source = _resolve_refresh_universe(conn)
                if not symbols:
                    _hist_record("qfq_daily_refresh", "schedule", t0, "fail",
                                 message=(tag + source + _retry_later())[:300])
                    return
                # 增量模式：start_date 传哨兵下界 + incremental=True，
                # backfill_symbol 才会真的从每只股票自己的 max_date+1 开始拉。
                # 只传哨兵不传 incremental 的话收窄条件恒假，每只重拉 21 年历史，
                # 一轮全 A 从约 5600 次请求膨到 33000 次，白白多跑五个多小时。
                today_str = today.strftime("%Y-%m-%d")
                run_id = _hist_start("qfq_daily_refresh", "schedule", t0,
                                     (tag + "定时增量开始（%s，%s 只）"
                                      % (source, len(symbols)))[:300])
                if owns_job:
                    _qfq_job.update({
                        "running": True,
                        "started_at": t0, "finished_at": None,
                        "total": len(symbols),
                        "done": 0, "ok": 0, "skipped": 0, "failed": 0,
                        "fetched": 0,
                        "current": None, "last_error": None,
                        "mode": "refresh", "start_date": QFQ_INCREMENTAL_FLOOR,
                        "end_date": today_str,
                        "cancel": False, "cancelled": False,
                    })

                def cb(idx, total, res):
                    """同步进度到 _qfq_job，任务中心的进度条与取消按钮才有东西可用。"""
                    if not owns_job:
                        return
                    _qfq_job["done"] = idx
                    _qfq_job["current"] = res["symbol"]
                    _qfq_job["fetched"] += int(res.get("fetched") or 0)
                    if res["error"]:
                        _qfq_job["failed"] += 1
                        _qfq_job["last_error"] = f"{res['symbol']}: {res['error'][:80]}"
                    elif res.get("skipped"):
                        _qfq_job["skipped"] += 1
                    else:
                        _qfq_job["ok"] += 1

                cal_since = _calendar_since(conn)
                result = qfq_store.backfill_universe(
                    conn, symbols, start_date=QFQ_INCREMENTAL_FLOOR, end_date=today_str,
                    qps=qps_setting, progress_cb=cb,
                    incremental=True,
                    should_cancel=(lambda: bool(_qfq_job.get("cancel"))
                                   if owns_job else lambda: False),
                )
                if hasattr(recommender, "refresh_qfq_date_stats"):
                    recommender.refresh_qfq_date_stats(conn, since_date=cal_since)
                ok_n = int(result.get("ok") or 0) if isinstance(result, dict) else 0
                fail_n = int(result.get("failed") or 0) if isinstance(result, dict) else 0
                cancelled = bool(isinstance(result, dict) and result.get("cancelled"))
                if owns_job:
                    _qfq_job["cancelled"] = cancelled
                # 个别股票拉不到不算整体失败：定时增量照常收尾并链式触发预测。
                # 否则一只票失败就能把当天的涨停预测整个堵掉。
                _hist_finish(run_id, "qfq_daily_refresh", "schedule", t0,
                             "cancelled" if cancelled else "ok", rows=ok_n,
                             message=(tag + "定时增量完成（%s）；成功 %s 只、失败 %s 只"
                                      % (source, ok_n, fail_n))[:300])
                # 数据拉完 → 链式触发涨停预测生成+推送，再错峰构建两张派生表
                _invalidate_freshness()
                if not cancelled:
                    _chain_predictor("schedule")
                    _chain_picker("schedule")
            except Exception as e:
                _hist_finish(run_id, "qfq_daily_refresh", "schedule", t0, "fail",
                             message=(tag + str(e)[:180] + _retry_later())[:300])
            finally:
                if owns_job:
                    _qfq_job["running"] = False
                    _qfq_job["finished_at"] = datetime.now().isoformat(timespec="seconds")
                    _qfq_job["current"] = None
                try:
                    conn.close()
                except Exception:
                    pass

        threading.Thread(target=_run, daemon=True).start()

    def _scheduled_daily_snapshot():
        """定时任务：每个交易日 15:35 自动拉取全 A 行情写入 daily_snapshot。
        周末 / 节假日 / 今日已有快照时自动跳过。
        """
        today = datetime.now().date()
        if today.weekday() >= 5:
            _daily_snapshot_job.update({
                "last_status": "skipped_weekend",
                "last_message": f"{today} 是周末，跳过",
                "last_run": datetime.now().isoformat(timespec="seconds"),
            })
            return
        try:
            conn = get_db()
            c = conn.cursor()
            c.execute("SELECT MAX(date) FROM daily_snapshot")
            row = c.fetchone()
            db_max = row[0] if row and row[0] else None
            conn.close()
            today_compact = today.strftime("%Y-%m-%d")
            if db_max == today_compact:
                _daily_snapshot_job.update({
                    "last_status": "skipped_already_today",
                    "last_message": f"今日 {today_compact} 快照已存在",
                    "last_run": datetime.now().isoformat(timespec="seconds"),
                })
                return
        except Exception:
            pass
        try:
            conn = get_db()
            c = conn.cursor()
            c.execute("SELECT date FROM daily_snapshot ORDER BY date DESC LIMIT 10")
            recent = [r[0] for r in c.fetchall()]
            conn.close()
            if recent and len(recent) >= 5:
                def _parse(s):
                    s = s.replace("-", "")
                    return _date(int(s[:4]), int(s[4:6]), int(s[6:8]))
                last_dt = _parse(recent[0])
                gap = (today - last_dt).days
                if gap > 4 and today.weekday() < 5:
                    _daily_snapshot_job.update({
                        "last_status": "skipped_holiday",
                        "last_message": f"距上次快照已 {gap} 天（{last_dt}），疑似假期，跳过",
                        "last_run": datetime.now().isoformat(timespec="seconds"),
                    })
                    return
        except Exception:
            pass
        try:
            rows = fetch_a_share_universe()
            if not rows:
                _daily_snapshot_job.update({
                    "last_status": "fail",
                    "last_message": "fetch_a_share_universe 返回空",
                    "last_run": datetime.now().isoformat(timespec="seconds"),
                })
                return
            conn = get_db()
            try:
                today_compact = today.strftime("%Y%m%d")
                recommender.save_snapshot(conn, today_compact, rows)
            finally:
                conn.close()
            _daily_snapshot_job.update({
                "last_status": "ok",
                "last_rows": len(rows),
                "last_message": f"已写入 {len(rows)} 只",
                "last_run": datetime.now().isoformat(timespec="seconds"),
            })
        except Exception as e:
            _daily_snapshot_job.update({
                "last_status": "fail",
                "last_message": str(e)[:200],
                "last_run": datetime.now().isoformat(timespec="seconds"),
            })

    def _build_scheduler():
        """构建 APScheduler，触发时间从 task_settings.json 读取（默认 15:35/16:30）。

        Returns:
            BackgroundScheduler | None: scheduler 实例；APScheduler 未安装时返回 None。
        """
        # 上一次进程被杀时可能留下 running 的历史行（补数线程是 daemon，说没就没），
        # 启动时统一标成中断，否则任务中心会一直显示「运行中」骗人。
        try:
            from core import task_history
            task_history.reap_stale()
        except Exception:
            pass
        try:
            from apscheduler.schedulers.background import BackgroundScheduler
            from apscheduler.triggers.cron import CronTrigger
        except ImportError:
            _daily_snapshot_job["last_message"] = "APScheduler 未安装，无法启用定时任务"
            return None
        from core import task_settings
        conf = task_settings.load()
        try:
            h_s, m_s = (conf["daily_snapshot"].get("time") or "15:35").split(":")
            h_q, m_q = (conf["qfq_daily_refresh"].get("time") or "16:30").split(":")
        except Exception:
            h_s, m_s, h_q, m_q = 15, 35, 16, 30
        sched = BackgroundScheduler(timezone="Asia/Shanghai")
        sched.add_job(
            _snapshot_with_history_schedule,
            CronTrigger(hour=int(h_s), minute=int(m_s), day_of_week="mon-fri"),
            id="daily_snapshot", name="每日自动拉取全 A 快照",
            replace_existing=True, max_instances=1,
        )
        # 定时增量更新 qfq_daily（收盘后）
        sched.add_job(
            _scheduled_qfq_daily_refresh,
            CronTrigger(hour=int(h_q), minute=int(m_q), day_of_week="mon-fri"),
            id="qfq_daily_refresh", name="每日增量更新 qfq_daily 日K线",
            replace_existing=True, max_instances=1,
        )
        return sched

    def _snapshot_with_history_schedule():
        """定时触发快照任务并落一条执行历史。"""
        _snapshot_with_history_impl("schedule")

    def _snapshot_with_history_manual():
        """手动触发快照任务并落一条执行历史。"""
        _snapshot_with_history_impl("manual")

    def _snapshot_with_history_impl(trigger):
        """执行快照任务并按触发方式落一条执行历史（任务内部状态字典汇总结果）。"""
        t0 = datetime.now().isoformat(timespec="seconds")
        _scheduled_daily_snapshot()
        _hist_record("daily_snapshot", trigger, t0,
                     _daily_snapshot_job.get("last_status") or "ok",
                     rows=_daily_snapshot_job.get("last_rows") or 0,
                     message=_daily_snapshot_job.get("last_message") or "")

    def _update_next_run():
        sched = _scheduler_holder[0]
        if sched and _daily_snapshot_job["enabled"]:
            job = sched.get_job("daily_snapshot")
            if job and job.next_run_time:
                _daily_snapshot_job["next_run"] = job.next_run_time.astimezone().isoformat(timespec="seconds")

    # ── 路由 ──────────────────────────────────────────────────────────────────

    @qfq_bp.route('/api/snapshot/today')
    def api_snapshot_today():
        """返回今日快照是否存在及最新快照日期，供前端首页检查。"""
        today = datetime.now().strftime("%Y%m%d")
        try:
            conn = get_db()
            c = conn.cursor()
            c.execute("SELECT MAX(date) FROM daily_snapshot")
            row = c.fetchone()
            conn.close()
            latest = row[0] if row and row[0] else None
            # 规范化为 YYYYMMDD
            latest_compact = latest.replace("-", "") if latest else None
            return jsonify({"ok": True, "today": today, "latest": latest_compact,
                            "updated": latest_compact == today})
        except Exception as e:
            return jsonify({"ok": False, "error": str(e)}), 500

    @qfq_bp.route('/api/qfq/refresh', methods=['POST'])
    def api_qfq_refresh():
        """触发 qfq_daily 增量刷新（异步）。

        Body (JSON, 可选):
            mode (str):       "refresh" | "backfill"，默认 refresh
            start_date (str): YYYY-MM-DD，backfill 模式必填
            end_date (str):   YYYY-MM-DD，默认今日（盘后拉当日收盘；盘中触发则当日为盘中价）
            qps (float):      默认 7
            symbols (str|list): 指定股票，优先级最高

        Returns:
            202: 任务已启动，含任务概要。
            200: noop（DB 已最新）。
            400: 参数错误。
            409: 已有任务在跑。
        """
        if _qfq_job["running"]:
            return jsonify({"error": "another qfq job is running", "status": _qfq_job}), 409

        body = request.get_json(silent=True) or {}
        mode = body.get("mode", "refresh")
        qps = float(body.get("qps", 7.0))
        qps = max(0.5, min(qps, 9.0))
        end_date = body.get("end_date") or datetime.now().strftime("%Y-%m-%d")

        db_max_date = None
        db_total_rows = 0
        conn_probe = None
        try:
            conn_probe = get_db()
            c_probe = conn_probe.cursor()
            c_probe.execute("SELECT MAX(date), COUNT(*) FROM qfq_daily")
            row = c_probe.fetchone()
            db_max_date = row[0] if row and row[0] else None
            db_total_rows = (row[1] if row and row[1] else 0) if mode == "refresh" and row else 0
        except Exception:
            pass
        finally:
            if conn_probe:
                conn_probe.close()

        # refresh 模式的 noop 候选：日期已最新。但还不能直接跳过——
        # 全局 MAX(date) 只能代表“有股票到了最新日期”，不代表覆盖完整
        # （历史上出现过中途重启导致仅 210/5572 只更新到最新，MAX 却已达标）。
        # 先记下来，等拿到全 A 股票列表后再按覆盖率决定是否真正跳过。
        refresh_noop_candidate = False
        if mode == "refresh":
            if db_max_date:
                try:
                    _norm = db_max_date.replace("-", "")
                    dt = datetime.strptime(_norm, "%Y%m%d") + timedelta(days=1)
                    start_date = dt.strftime("%Y-%m-%d")
                except Exception:
                    start_date = "2000-01-01"
                if start_date > end_date:
                    refresh_noop_candidate = True
            else:
                start_date = "2000-01-01"
        else:
            start_date = body.get("start_date")
            if not start_date:
                return jsonify({"error": "backfill mode requires start_date"}), 400

        raw_syms = body.get("symbols")
        if raw_syms:
            if isinstance(raw_syms, str):
                symbols = [s.strip() for s in raw_syms.split(",") if s.strip()]
            else:
                symbols = [str(s).strip() for s in raw_syms if str(s).strip()]
        else:
            rows = fetch_zzshare_a_stocks()
            symbols = [r["symbol"] for r in rows if r.get("symbol")]

        if not symbols:
            return jsonify({"error": "empty universe"}), 400

        # 覆盖率复查：日期虽新，但最新一天的股票覆盖不足 90% 视为补数中断，强制继续刷
        if refresh_noop_candidate:
            covered = None
            try:
                conn_cov = get_db()
                covered = conn_cov.execute(
                    "SELECT COUNT(*) FROM qfq_daily WHERE date = ?", (db_max_date,)
                ).fetchone()[0]
                conn_cov.close()
            except Exception:
                conn_cov = None
            if covered is not None and covered >= int(len(symbols) * 0.9):
                return jsonify({
                    "started": False, "noop": True,
                    "msg": f"DB 已最新（最新日期 {db_max_date}，覆盖 {covered}/{len(symbols)} 只），无需刷新",
                    "mode": mode, "start_date": start_date, "end_date": end_date,
                    "db_max_date": db_max_date, "db_total_rows": db_total_rows,
                }), 200
            # 覆盖不足说明上一轮补数中断了，落后的股票必须能追上。但此时的
            # start_date 是「全局 MAX(date)+1」，已经晚于 end_date，直接传下去会让
            # backfill_symbol 把每只都判成 skipped——看着跑完了一行没补。
            # 退回哨兵下界，让每只按自己的 max_date+1 定起点。
            start_date = QFQ_INCREMENTAL_FLOOR

        threading.Thread(target=_qfq_run_job, args=(mode, start_date, end_date, symbols, qps), daemon=True).start()
        return jsonify({
            "started": True, "total": len(symbols),
            "mode": mode, "start_date": start_date, "end_date": end_date,
            "db_max_date": db_max_date, "db_total_rows": db_total_rows,
            "incremental": mode == "refresh" and bool(db_max_date),
        }), 202
    @qfq_bp.route('/api/qfq/cancel', methods=['POST'])
    def api_qfq_cancel():
        """请求取消当前 qfq 回填任务。

        设置 cancel 标志位，后台线程完成当前 symbol 后退出。已写入数据保留。

        Returns:
            200: 设置取消标志成功。
            409: 当前无运行中任务。
        """
        if not _qfq_job["running"]:
            return jsonify({"error": "no running qfq job", "status": _qfq_job}), 409
        _qfq_job["cancel"] = True
        return jsonify({"cancelling": True, "status": _qfq_job})

    @qfq_bp.route('/api/qfq/status', methods=['GET'])
    def api_qfq_status():
        """查询当前 qfq 刷新任务状态。

        Returns:
            JSON: 任务状态 + db_symbols / db_min_date / db_max_date。
            注意：db_rows 字段因数据量大（千万级）查询耗时，已移除。
            db_symbols 是「最新交易日覆盖多少只」，不是历史累计出现过的只数。
        """
        conn = get_db()
        try:
            # 缓存 60s。以前这里是两条全索引扫描，实测合计 83 秒：
            #   COUNT(DISTINCT symbol) 45.4 s（symbol 在 1556 万行里每个值重复 ~2800 次）
            #   MIN(date), MAX(date)  38.0 s
            # 60s 缓存根本盖不住 83s 的查询，前端轮询就永远卡在超时上。
            # routes/tasks.py 的 _db_stat 同款问题早就改过了，这份是漏网的。
            now_ts = datetime.now().timestamp()
            if not _db_stat_cache['ts'] or now_ts - _db_stat_cache['ts'] > 60:
                c = conn.cursor()
                # MIN / MAX 必须分两条写：合在一条里 SQLite 只能用索引边界优化
                # 其中一个聚合，另一个逼它扫完 idx_qfq_date 的 1556 万条索引项
                # （执行计划 SCAN）；拆开两条都是 SEARCH 索引端点，实测 0.4ms / 0ms。
                c.execute("SELECT MIN(date) FROM qfq_daily")
                d_min = c.fetchone()[0]
                c.execute("SELECT MAX(date) FROM qfq_daily")
                d_max = c.fetchone()[0]
                # 只数最新一天（走 idx_qfq_date，0.1ms），别数全库 DISTINCT symbol（45.4s）。
                # 「最新一天覆盖多少只」本来也比「历史累计出现过多少只」更能反映
                # 补数是否完整（历史累计会把早已退市的票算进去）。
                n_syms = 0
                if d_max:
                    c.execute("SELECT COUNT(*) FROM qfq_daily WHERE date = ?", (d_max,))
                    row = c.fetchone()
                    n_syms = row[0] if row and row[0] else 0
                _db_stat_cache.update({'ts': now_ts, 'n_syms': n_syms,
                                       'd_min': d_min, 'd_max': d_max})
        finally:
            conn.close()
        n_syms = _db_stat_cache['n_syms']
        d_min, d_max = _db_stat_cache['d_min'], _db_stat_cache['d_max']

        # 进度与剩余时间估算（供前端进度条展示）
        status = dict(_qfq_job)
        status.update({"db_symbols": n_syms, "db_min_date": d_min, "db_max_date": d_max})
        try:
            if status["started_at"]:
                t0 = datetime.fromisoformat(status["started_at"])
                t1 = (datetime.fromisoformat(status["finished_at"])
                      if status["finished_at"] else datetime.now())
                elapsed = max((t1 - t0).total_seconds(), 0)
                status["elapsed_seconds"] = int(elapsed)
                done, total = status["done"], status["total"]
                if status["running"] and done > 0 and total > done:
                    status["eta_seconds"] = int(elapsed / done * (total - done))
                else:
                    status["eta_seconds"] = 0
                status["pct"] = round(done / total * 100, 1) if total else 0
        except Exception:
            pass
        return jsonify(status)

    # ── 数据新鲜度统计：后台算 + 缓存（请求永不阻塞）────────────────────
    # 核心那条 GROUP BY symbol 要扫完 1556 万条索引项，独立进程实测冷 44.9 s /
    # 热 40.6 s。磁盘不是瓶颈（NVMe SSD 顺序读实测 600 MB/s），成本在 SQLite 于
    # 1024 字节页上逐条走 B-tree。带不带 COUNT(*) 实测一样慢，改写 SQL 救不了；
    # 而这个数只在补数后才会变，所以改成后台算 + TTL 缓存。
    _FRESH_TTL = 600          # 秒
    _fresh_cache = {'ts': 0.0, 'data': None, 'building': False}
    _fresh_lock = threading.Lock()

    def _compute_freshness():
        """真算一遍新鲜度分桶。慢（40~60 秒），只能在后台线程里调。"""
        conn = get_db()
        try:
            c = conn.cursor()
            c.execute("SELECT MAX(date) FROM qfq_daily")
            row = c.fetchone()
            db_max = row[0] if row and row[0] else None
            # 别在这条 GROUP BY 里加 COUNT(*)：下面循环里那个 n 从头到尾没被用过。
            # （更正：之前记的「去掉 COUNT(*) 快 16 倍」是测量假象 —— 那是紧跟在
            # 前一条重查询后面跑的，索引已被预热；独立进程复测两者都是 ~45 秒。）
            c.execute("SELECT symbol, MAX(date) AS last_date FROM qfq_daily GROUP BY symbol")
            rows = c.fetchall()
            try:
                c.execute("SELECT symbol FROM stock_names WHERE market='A股'")
                universe = {r[0] for r in c.fetchall()}
            except Exception:
                universe = set()

            def _to_dt(s):
                if not s:
                    return None
                s = s.replace("-", "")
                try:
                    return _date(int(s[:4]), int(s[4:6]), int(s[6:8]))
                except Exception:
                    return None

            max_dt = _to_dt(db_max)
            buckets = {
                "latest":   {"count": 0, "examples": []},
                "lag_1_2":  {"count": 0, "examples": []},
                "lag_3_5":  {"count": 0, "examples": []},
                "lag_6_20": {"count": 0, "examples": []},
                "lag_21p":  {"count": 0, "examples": []},
            }
            with_data = 0
            sym_last = {}
            for sym, last_d in rows:
                sym_last[sym] = last_d
                with_data += 1
                if not max_dt or not last_d:
                    continue
                d = _to_dt(last_d)
                if not d:
                    continue
                lag = (max_dt - d).days
                if lag == 0:
                    k = "latest"
                elif lag <= 2:
                    k = "lag_1_2"
                elif lag <= 5:
                    k = "lag_3_5"
                elif lag <= 20:
                    k = "lag_6_20"
                else:
                    k = "lag_21p"
                buckets[k]["count"] += 1
                if len(buckets[k]["examples"]) < 10:
                    buckets[k]["examples"].append(sym)

            missing = sorted(universe - set(sym_last.keys()))[:20] if universe else []
            return {
                "db_max_date": db_max,
                "universe_size": len(universe) if universe else None,
                "symbols_with_data": with_data,
                "symbols_missing": max(0, len(universe) - len(sym_last)) if universe else None,
                "missing_examples": missing,
                "buckets": buckets,
                "reference": f"DB 全局最新日期 {db_max}" if db_max else "（DB 为空）",
            }
        finally:
            conn.close()

    def _refresh_freshness_async():
        """起后台线程重算新鲜度；已有线程在跑就直接返回（幂等）。"""
        with _fresh_lock:
            if _fresh_cache['building']:
                return False
            _fresh_cache['building'] = True

        def _run():
            try:
                data = _compute_freshness()
                with _fresh_lock:
                    _fresh_cache['data'] = data
                    _fresh_cache['ts'] = time.time()
            except Exception as e:
                print(f"[qfq] 新鲜度统计失败: {e}")
            finally:
                with _fresh_lock:
                    _fresh_cache['building'] = False

        threading.Thread(target=_run, daemon=True).start()
        return True

    def _invalidate_freshness():
        """补数完成后作废缓存：下次打开面板会后台重算，期间仍返回上次的结果。"""
        with _fresh_lock:
            _fresh_cache['ts'] = 0.0

    @qfq_bp.route('/api/qfq/freshness', methods=['GET'])
    def api_qfq_freshness():
        """各股票的数据新鲜度（后台计算 + 缓存，本请求不阻塞）。

        原来这里同步跑一条 45 秒的 GROUP BY，而前端 strategies.js 是跟
        /api/qfq/status 用 Promise.all 并行调的 —— 面板每次打开都卡住。

        Returns:
            JSON: {
                db_max_date, universe_size, symbols_with_data,
                symbols_missing, missing_examples,
                buckets: {latest, lag_1_2, lag_3_5, lag_6_20, lag_21p},
                computing,    # True = 后台正在重算，本次给的是上一次的结果
                stale,        # True = 缓存已过 TTL 或被补数作废
                computed_at   # 这份结果的计算时刻
            }
            首次调用（还没任何缓存）只返回 {"computing": true, ...}，前端提示稍后重试。
        """
        now = time.time()
        with _fresh_lock:
            data = dict(_fresh_cache['data']) if _fresh_cache['data'] else None
            ts = _fresh_cache['ts']
            building = _fresh_cache['building']
        stale = data is None or (now - ts) > _FRESH_TTL
        if stale:
            _refresh_freshness_async()
        if data is None:
            return jsonify({
                "computing": True, "stale": True, "computed_at": None,
                "message": "首次统计中：需按 symbol 扫完 1556 万行，约 40~60 秒，稍后重试",
            })
        data["computing"] = building
        data["stale"] = stale
        data["computed_at"] = datetime.fromtimestamp(ts).isoformat(timespec="seconds")
        return jsonify(data)

    @qfq_bp.route('/api/snapshot/job', methods=['GET'])
    def api_snapshot_job():
        """查询启动/定时快照任务的运行状态（前端右上角徽标用）。

        Returns:
            ``{"code": 0, "data": {"last_status": ..., "last_message": ..., ...}}``。
        """
        _update_next_run()
        return jsonify({"code": 0, "data": dict(_daily_snapshot_job)})

    @qfq_bp.route('/api/admin/schedule', methods=['GET'])
    def api_admin_schedule_get():
        """查询每日自动快照定时任务状态。

        Returns:
            JSON: {code, data: 任务状态 dict}
        """
        _update_next_run()
        return jsonify({"code": 0, "data": dict(_daily_snapshot_job)})

    @qfq_bp.route('/api/admin/schedule', methods=['POST'])
    def api_admin_schedule_set():
        """启用/禁用每日自动快照任务，或立即触发一次。

        Body (JSON):
            action (str): "run_now" 立即触发；否则读取 enabled 字段。
            enabled (bool): 是否启用定时任务。

        Returns:
            JSON: {code, msg, data: 任务状态 dict}

        Raises:
            500: 启动 scheduler 失败。
        """
        body = request.get_json(silent=True) or {}
        if body.get("action") == "run_now":
            threading.Thread(target=_scheduled_daily_snapshot, daemon=True).start()
            return jsonify({"code": 0, "msg": "已触发立即执行（异步）", "data": dict(_daily_snapshot_job)})
        enabled = bool(body.get("enabled"))
        _daily_snapshot_job["enabled"] = enabled
        if enabled:
            if _scheduler_holder[0] is None:
                _scheduler_holder[0] = _build_scheduler()
            sched = _scheduler_holder[0]
            if sched and not sched.running:
                try:
                    sched.start()
                except Exception as e:
                    return jsonify({"code": 1, "msg": f"启动 scheduler 失败: {e}"}), 500
        else:
            sched = _scheduler_holder[0]
            if sched and sched.running:
                sched.shutdown(wait=False)
        _update_next_run()
        return jsonify({"code": 0, "msg": "ok", "data": dict(_daily_snapshot_job)})

    # ── 注册到共享任务注册表（定时任务 tab 用）────────────────────────────
    def _tr_toggle(job_id, enabled):
        """启停调度器里的指定任务；daily_snapshot 关闭时一并停整个调度器（兼容旧逻辑）。"""
        sched = _scheduler_holder[0]
        if sched is None and enabled:
            _scheduler_holder[0] = _build_scheduler()
            sched = _scheduler_holder[0]
        if sched is None:
            return False, "APScheduler 未安装"
        if enabled:
            if not sched.running:
                try:
                    sched.start()
                except Exception as e:
                    return False, f"启动 scheduler 失败: {e}"
            try:
                sched.resume_job(job_id)
            except Exception as e:
                return False, str(e)
        else:
            try:
                sched.pause_job(job_id)
            except Exception as e:
                return False, str(e)
        _update_next_run()
        return True, "ok"

    task_registry.update({
        'qfq_job': _qfq_job,
        'snapshot_job': _daily_snapshot_job,
        'scheduler_holder': _scheduler_holder,
        'qfq_refresh_view': api_qfq_refresh,          # 直接调用返回 (Response, code)
        'run_snapshot_now': lambda: threading.Thread(
            target=_snapshot_with_history_manual, daemon=True).start(),
        'toggle_job': _tr_toggle,
    })

    # 默认自动启动调度器；测试/本地冒烟时可跳过，避免导入 app 就触发全市场补数。
    if disable_qfq_startup:
        _daily_snapshot_job.update({
            "enabled": False,
            "last_status": "disabled",
            "last_message": "已通过 FINACAL_DISABLE_QFQ_STARTUP 跳过启动定时器和启动补数",
        })
    else:
        _scheduler_holder[0] = _build_scheduler()
        if _scheduler_holder[0]:
            try:
                _scheduler_holder[0].start()
                _update_next_run()
            except Exception:
                pass

    # 启动时若今日尚无快照（或字段缺失）则后台触发一次。
    # 不走 _scheduled_daily_snapshot 的"周末/假期跳过"逻辑，因为 eastmoney 在
    # 非交易时段也返回最近一次收盘的 PE/PB/市值数据，能补全 NULL 字段。
    def _kickoff_if_needed():
        try:
            conn = get_db()
            c = conn.cursor()
            c.execute(
                "SELECT date, COUNT(pe) FROM daily_snapshot "
                "WHERE date=(SELECT MAX(date) FROM daily_snapshot)"
            )
            row = c.fetchone()
            conn.close()
            today_compact = datetime.now().strftime("%Y%m%d")
            latest_date = (row[0] or "").replace("-", "") if row and row[0] else ""
            pe_count = row[1] if row and len(row) > 1 else 0
            # 今日已有且 PE 已填充 → 跳过
            if latest_date == today_compact and pe_count > 100:
                _daily_snapshot_job.update({
                    "last_status": "ok",
                    "last_message": "今日快照已存在且字段完整，跳过启动补数",
                })
                return

            def _kickoff_job():
                today = datetime.now().date()
                _daily_snapshot_job.update({
                    "last_status": "running",
                    "last_message": "启动时自动补今日快照（含 PE/PB/市值/换手率）...",
                })
                try:
                    rows = fetch_a_share_universe()
                    if not rows:
                        _daily_snapshot_job.update({
                            "last_status": "fail",
                            "last_message": "fetch_a_share_universe 返回空",
                            "last_run": datetime.now().isoformat(timespec="seconds"),
                        })
                        return
                    conn2 = get_db()
                    try:
                        recommender.save_snapshot(conn2, today.strftime("%Y%m%d"), rows)
                    finally:
                        conn2.close()
                    _daily_snapshot_job.update({
                        "last_status": "ok",
                        "last_message": f"启动补数完成，写入 {len(rows)} 行",
                        "last_rows": len(rows),
                        "last_run": datetime.now().isoformat(timespec="seconds"),
                    })
                except Exception as exc:
                    _daily_snapshot_job.update({
                        "last_status": "fail",
                        "last_message": f"启动补数失败: {exc}",
                        "last_run": datetime.now().isoformat(timespec="seconds"),
                    })

            import threading
            threading.Thread(target=_kickoff_job, daemon=True).start()
        except Exception as e:
            _daily_snapshot_job["last_message"] = f"启动补数检查失败: {e}"

    if not disable_qfq_startup:
        _kickoff_if_needed()

    return qfq_bp
