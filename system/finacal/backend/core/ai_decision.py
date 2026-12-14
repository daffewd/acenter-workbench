# -*- coding: utf-8 -*-
"""逐股 AI 决策（轻量复核）。

把预测明细里已有的量价/资金/形态数据交给大模型，逐只给出
「买入 / 观望 / 回避」+ 置信度 + 理由 + 风险，落库供预测表单独一列展示。

与 core/agent_analysis.py 的区别（必须分清，别混用）：
- agent_analysis 是 TradingAgents 多智能体流水线：一只票打几十次 LLM、单只耗时
  数分钟、全局串行，只能手动单票跑；
- 本模块是**单次调用**的独立复核，因此可以整批并发跑完（默认 4 并发），
  让预测表里每只票都有 AI 意见，并在每天预测生成完成后自动触发。

数据来源统一走 core.limit_up_predictor.get_today_predictions，保证喂给模型的
数字与表里显示的一模一样（口径分叉会让用户困惑）。
"""

import datetime
import json
import os
import re
import threading
import time
from concurrent.futures import ThreadPoolExecutor, as_completed

from llm_client import chat, current_target

_HERE = os.path.dirname(os.path.abspath(__file__))              # backend/core
DB_PATH = os.path.join(os.path.dirname(_HERE), "data", "stock_wealth.db")

# 决策档位（与 TradingAgents 的 Buy/Hold/Sell 同语义，用中文落库便于直接展示）
DECISION_BUY = "买入"
DECISION_HOLD = "观望"
DECISION_AVOID = "回避"
DECISIONS = (DECISION_BUY, DECISION_HOLD, DECISION_AVOID)

MAX_WORKERS = 4             # 并发数：免费网关容易限流，别开大
PER_STOCK_TIMEOUT = 150     # 单只超时（秒）
PER_STOCK_RETRIES = 1       # 单只失败重试次数（每次调用内部不再重试）
FAILED_RETRY_ROUNDS = 2     # 整批结束后，对仍失败的标的再补跑几轮（限流多为一过性）
FAILED_RETRY_COOLDOWN = 8   # 补跑前先歇几秒，别紧接着撞限流
# 免费网关的 429 是整账号共享配额。实测 85 只 4 并发一次跑：55 成功 / 30 全是 429，
# 而把它拆成 6 只一批、批间停 18s 就能 30/30 全成功——说明瓶颈是**发得太密**而不是
# 配额耗尽。所以下面做一个全局罚站闸门，而不是让各 worker 各自重试。
RATE_LIMIT_COOLDOWN = 12    # 首次撞限流的全局罚站时长（秒）
RATE_LIMIT_MAX_STRIKES = 4  # 连续撞限流时罚站翻倍的次数上限（12/24/48/96 秒）
DEFAULT_LIMIT = 0           # 0 = 不限制（该预测日去重后的全部个股）
TASK_NAME = "predictor_ai_decision"

_STATE_LOCK = threading.Lock()
_STATE = {
    "running": False,
    "predict_date": "",
    "strategy": None,
    "total": 0,
    "done": 0,
    "failed": 0,
    "skipped": 0,          # 已有决策且 force=False 而跳过的
    "current": "",         # 当前正在评估的股票
    "provider": "",
    "model": "",
    "started_at": "",
    "finished_at": "",
    "message": "",
    "errors": [],          # [{"symbol","error"}]
    "last_summary": None,  # 最近一次完成的汇总（含耗时），供前端展示
}


# ─────────────────────────────────────────────
# 建表 / 读写
# ─────────────────────────────────────────────
def ensure_table(conn):
    c = conn.cursor()
    c.execute("""
        CREATE TABLE IF NOT EXISTS predictor_ai_decisions (
            predict_date TEXT NOT NULL,
            symbol       TEXT NOT NULL,
            name         TEXT,
            strategy     TEXT,
            decision     TEXT,
            confidence   INTEGER,
            reason       TEXT,
            risk         TEXT,
            model        TEXT,
            elapsed_ms   INTEGER,
            created_at   TEXT,
            PRIMARY KEY (predict_date, symbol)
        )
    """)
    c.execute("CREATE INDEX IF NOT EXISTS idx_pad_date ON predictor_ai_decisions(predict_date)")
    conn.commit()


def get_decisions(conn, predict_date, symbols=None):
    """取某日的 AI 决策映射 {symbol: {...}}。"""
    ensure_table(conn)
    c = conn.cursor()
    sql = ("SELECT symbol, name, strategy, decision, confidence, reason, risk, "
           "       model, created_at FROM predictor_ai_decisions WHERE predict_date=?")
    args = [predict_date]
    if symbols:
        sql += " AND symbol IN (%s)" % ",".join("?" * len(symbols))
        args.extend(symbols)
    c.execute(sql, args)
    out = {}
    for r in c.fetchall():
        out[r[0]] = {
            "symbol": r[0], "name": r[1], "strategy": r[2], "decision": r[3],
            "confidence": r[4], "reason": r[5], "risk": r[6],
            "model": r[7], "created_at": r[8],
        }
    return out


def _save_decision(conn, predict_date, p, sid, parsed, model):
    c = conn.cursor()
    c.execute(
        "INSERT OR REPLACE INTO predictor_ai_decisions "
        "(predict_date, symbol, name, strategy, decision, confidence, reason, risk, "
        " model, elapsed_ms, created_at) VALUES (?,?,?,?,?,?,?,?,?,?,?)",
        (predict_date, p.get("symbol"), p.get("name"), sid,
         parsed.get("decision"), parsed.get("confidence"),
         parsed.get("reason"), parsed.get("risk"),
         model, parsed.get("elapsed_ms"),
         datetime.datetime.now().isoformat(timespec="seconds")),
    )


# ─────────────────────────────────────────────
# 全局限流闸门
# ─────────────────────────────────────────────
# 为什么是「全局」而不是「每只各自重试」：免费网关的 429 是整账号共享配额，
# 一个 worker 撞到就说明此刻整体发得太密了；四个 worker 各自退避重试只会把
# 配额撞得更烂（实测一次整批 85 只里 30 只失败、全是 429）。这里一旦有人撞到
# 429，就把**全体**一起罚站一会儿再放行，罚站时长按连续命中次数翻倍。
_RATE_LOCK = threading.Lock()
_RATE_UNTIL = 0.0           # 罚站截止时间戳（time.time() 口径）
_RATE_STRIKES = 0           # 连续撞限流次数（一次成功即清零）


def _is_rate_limit(exc):
    s = str(exc).lower()
    return ("429" in s) or ("rate limit" in s) or ("too many requests" in s)


def _rate_gate():
    """发请求前的闸门：处于罚站期就让所有 worker 一起等，避免继续撞配额。"""
    while True:
        with _RATE_LOCK:
            wait = _RATE_UNTIL - time.time()
        if wait <= 0:
            return
        time.sleep(min(wait, 5))


def _note_rate_limit():
    """记一次限流：罚站时长按连续命中翻倍（12/24/48/96 秒封顶）。返回本次时长。"""
    global _RATE_UNTIL, _RATE_STRIKES
    with _RATE_LOCK:
        _RATE_STRIKES = min(_RATE_STRIKES + 1, RATE_LIMIT_MAX_STRIKES)
        cooldown = RATE_LIMIT_COOLDOWN * (2 ** (_RATE_STRIKES - 1))
        _RATE_UNTIL = max(_RATE_UNTIL, time.time() + cooldown)
        return cooldown


def _note_success():
    """一次成功就把连续命中清零，免得一个抖动把后面整轮都拖慢。"""
    global _RATE_STRIKES
    with _RATE_LOCK:
        _RATE_STRIKES = 0


def _reset_rate_state():
    global _RATE_UNTIL, _RATE_STRIKES
    with _RATE_LOCK:
        _RATE_UNTIL = 0.0
        _RATE_STRIKES = 0


# ─────────────────────────────────────────────
# 提示词与解析
# ─────────────────────────────────────────────
def _f(v, digits=2, suffix=""):
    """数值格式化：None/异常一律给 '—'，别让模型看到 'None'。"""
    if v is None or v == "":
        return "—"
    try:
        return ("%." + str(digits) + "f") % float(v) + suffix
    except (TypeError, ValueError):
        return str(v) + suffix


def build_prompt(p, strategy=None):
    """单股复核提示词。

    关键约束：只让模型做**复核与风控判断**，不要求它重新选股；输出严格 JSON，
    便于程序解析（模型偶尔会包 markdown 代码块，解析时兜住）。
    """
    hi = "是" if p.get("high_confidence") else "否"
    seal = "封死（一字/未开板）" if (p.get("never_opened") or 0) >= 1 else "开板过"
    first = "首板" if p.get("is_first_board") else ("%s连板" % (p.get("consec_boards") or 0))
    lines = [
        "你是 A 股短线交易的风控复核员。下面这只票**已经由量化模型选出**，",
        "你的任务不是重新选股，而是做独立复核：判断下一个交易日值不值得参与，并指出主要风险。",
        "",
        "【标的】%s %s（%s）" % (p.get("symbol"), p.get("name") or "", p.get("sector") or "板块未知"),
        "【模型口径】策略 %s｜综合分 %s｜排名第 %s 位｜ML 概率 %s｜高置信标记 %s"
        % (strategy or "-", _f(p.get("score"), 4), p.get("rank"), _f(p.get("ml_prob"), 4), hi),
        "【形态与资金】%s｜%s｜成交量 %s 手"
        % (first, seal, _f(p.get("today_volume"), 0)),
        "【量价】今日涨幅 %s｜高开 %s｜振幅 %s｜量比 %s｜换手率 %s"
        % (_f(p.get("today_pct"), 2, "%"), _f(p.get("prev_gap"), 2, "%"),
           _f(p.get("amplitude"), 2, "%"), _f(p.get("vol_ratio"), 2),
           _f(p.get("turnover_rate"), 2, "%")),
        "【技术位】RSI(14) %s｜距 60 日新高 %s｜5 日 %s｜10 日 %s｜收盘价 %s"
        % (_f(p.get("rsi"), 1), _f(p.get("dist_to_high"), 2, "%"),
           _f(p.get("pct_5d"), 2, "%"), _f(p.get("pct_10d"), 2, "%"), _f(p.get("close"), 2)),
        "",
        "复核要点：连板高度与封板质量是否透支、放量是否健康、是否已严重偏离均线、",
        "题材板块当日强弱、涨停溢价（次日高开幅度）是否合理。宁可保守也不要为了好看给正面结论。",
        "",
        "只输出一行 JSON，不要 markdown 代码块、不要任何解释文字：",
        '{"decision":"买入|观望|回避","confidence":0-100 的整数,'
        '"reason":"不超过 60 字的核心依据","risk":"不超过 30 字的主要风险"}',
    ]
    return "\n".join(lines)


_AVOID_WORDS = ("回避", "卖出", "减持", "不建议", "放弃", "不参与", "sell", "avoid", "reduce")
_BUY_WORDS = ("买入", "增持", "看多", "值得参与", "参与", "buy", "strong buy", "overweight")


def parse_reply(text):
    """把模型回复解析成结构化决策。解析不出来返回 None（由调用方重试）。"""
    if not text:
        return None
    m = re.search(r"\{[\s\S]*\}", text)
    if not m:
        return None
    raw = m.group(0)
    obj = None
    for candidate in (raw, re.sub(r",\s*([}\]])", r"\1", raw.replace("'", '"'))):
        try:
            obj = json.loads(candidate)
            break
        except ValueError:
            continue
    if not isinstance(obj, dict):
        return None

    dec_raw = str(obj.get("decision") or "").strip()
    low = dec_raw.lower()
    if dec_raw in DECISIONS:
        decision = dec_raw
    elif any(w in dec_raw or w in low for w in _AVOID_WORDS):
        decision = DECISION_AVOID
    elif any(w in dec_raw or w in low for w in _BUY_WORDS):
        decision = DECISION_BUY
    elif dec_raw:
        decision = DECISION_HOLD
    else:
        return None

    conf = obj.get("confidence")
    try:
        conf = float(conf)
        if 0 <= conf <= 1:          # 模型偶尔给 0~1 的小数
            conf *= 100
        conf = int(max(0, min(100, round(conf))))
    except (TypeError, ValueError):
        conf = None

    reason = str(obj.get("reason") or "").strip()[:160]
    risk = str(obj.get("risk") or "").strip()[:80]
    return {"decision": decision, "confidence": conf, "reason": reason, "risk": risk}


def decide_one(p, sid=None, provider=None, model=None):
    """评估单只股票（含重试）。失败抛异常，由上层记录。"""
    prompt = build_prompt(p, sid)
    last_err = None
    for attempt in range(PER_STOCK_RETRIES + 1):
        t0 = time.time()
        try:
            _rate_gate()                                # 撞过限流就先等，别接着撞
            reply = chat([{"role": "user", "content": prompt}],
                         provider=provider, model=model, source="ai_decision",
                         temperature=0.3, max_tokens=700,
                         timeout=PER_STOCK_TIMEOUT, retries=0)
            _note_success()                             # 这一次配额是好的 → 清罚站计数
            parsed = parse_reply(reply)
            if not parsed:
                raise ValueError("模型输出无法解析为 JSON：%s" % (reply or "")[:120])
            parsed["elapsed_ms"] = int((time.time() - t0) * 1000)
            return parsed
        except Exception as exc:                      # noqa: BLE001 - 单只失败不拖垮整批
            last_err = exc
            if _is_rate_limit(exc):
                cd = _note_rate_limit()
                print("[ai_decision] 撞到限流，全局暂停 %.0fs（连续第 %d 次）"
                      % (cd, _RATE_STRIKES))
            if attempt < PER_STOCK_RETRIES:
                time.sleep(1.2)
    raise last_err


# ─────────────────────────────────────────────
# 选股与批量执行
# ─────────────────────────────────────────────
def latest_predict_date(conn):
    c = conn.cursor()
    try:
        c.execute("SELECT MAX(predict_date) FROM limit_up_predictions")
        row = c.fetchone()
        return row[0] if row and row[0] else None
    except Exception:
        return None


def collect_stocks(conn, predict_date=None, strategy=None, symbols=None, limit=None):
    """取出待复核的股票（跨策略去重：同一只票只评一次，保留得分最高的那条口径）。

    Returns:
        (items, predict_date)：items 为 [(prediction_dict, strategy_id), ...]
    """
    from core import limit_up_predictor as predictor

    if not predict_date:
        predict_date = latest_predict_date(conn)
    if not predict_date:
        return [], None

    sids = [strategy] if strategy else [s["id"] for s in predictor.STRATEGIES]
    want = set(symbols) if symbols else None
    best = {}
    for sid in sids:
        try:
            data = predictor.get_today_predictions(conn, predict_date=predict_date, strategy=sid)
        except Exception as exc:                       # noqa: BLE001
            print("[ai_decision] 读取策略 %s 预测失败: %s" % (sid, exc))
            continue
        for p in (data or {}).get("predictions") or []:
            sym = p.get("symbol")
            if not sym or (want and sym not in want):
                continue
            prev = best.get(sym)
            if prev is None or (p.get("score") or 0) > (prev[0].get("score") or 0):
                best[sym] = (p, sid)

    items = sorted(best.values(),
                   key=lambda t: (t[0].get("rank") if t[0].get("rank") is not None else 999))
    if limit:
        items = items[:int(limit)]
    return items, predict_date


def _set_state(**kw):
    with _STATE_LOCK:
        _STATE.update(kw)


def _bump(**kw):
    """计数器累加（单独加锁，避免并发写长整段状态）。"""
    with _STATE_LOCK:
        for k, v in kw.items():
            _STATE[k] = (_STATE.get(k) or 0) + v


def status():
    out = None
    with _STATE_LOCK:
        out = dict(_STATE)
    # 顺带把限流闸门状态给前端：不然进度卡住时用户只看到「数字不动」，
    # 不知道是在等免费额度恢复
    with _RATE_LOCK:
        out["rate_limit_until"] = _RATE_UNTIL
        out["rate_limit_wait"] = max(0, round(_RATE_UNTIL - time.time(), 1))
        out["rate_limit_strikes"] = _RATE_STRIKES
    return out


def _evaluate_round(pool, items, conn, predict_date, prov, mdl, seen_failed):
    """跑一轮并发复核，返回本轮仍失败的 [(prediction, strategy_id), ...]。

    刻意不在这里累加 _STATE.failed：必须等所有补跑轮跑完才知道最终谁失败，
    否则「首轮失败、补跑成功」的票会同时被计入 done 和 failed（数字对不上）。
    """
    still = []
    futures = {pool.submit(decide_one, p, sid, prov, mdl): (p, sid) for p, sid in items}
    for fut in as_completed(futures):
        p, sid = futures[fut]
        sym = p.get("symbol")
        try:
            parsed = fut.result()
        except Exception as exc:                       # noqa: BLE001 - 单只失败不拖垮整批
            still.append((p, sid))
            seen_failed[sym] = str(exc)[:200]
            _set_state(current="%s 复核失败" % sym)
            continue
        try:
            _save_decision(conn, predict_date, p, sid, parsed, mdl)
            conn.commit()
            _bump(done=1)
            seen_failed.pop(sym, None)                 # 补跑成功 → 不再算失败
            _set_state(current="%s %s %s" % (sym, parsed.get("decision") or "",
                                             parsed.get("confidence") or ""))
        except Exception as exc:                       # noqa: BLE001
            still.append((p, sid))
            seen_failed[sym] = "落库失败: %s" % str(exc)[:160]
            _set_state(current="%s 落库失败" % sym)
    return still


def run_batch(predict_date=None, strategy=None, symbols=None, limit=None,
              force=False, provider=None, model=None, record_history=True):
    """同步执行一批逐股决策（调用方自己起线程或等待）。

    Args:
        force: False 时跳过当日已有决策的股票（增量补跑）
        symbols: 指定股票列表（单只试跑 / 补跑用）
    """
    conn = _connect()
    try:
        ensure_table(conn)
        _reset_rate_state()               # 每批重新开始计数，别继承上一轮的罚站
        items, predict_date = collect_stocks(conn, predict_date=predict_date,
                                             strategy=strategy, symbols=symbols, limit=limit)
        if not items:
            _set_state(running=False, message="该预测日没有可复核的个股",
                       finished_at=datetime.datetime.now().isoformat(timespec="seconds"))
            return {"ok": False, "msg": "该预测日没有可复核的个股"}

        if provider and model:
            prov, mdl = provider, model
        else:
            prov, mdl, _ = current_target()

        existing = set() if force else set(get_decisions(conn, predict_date).keys())
        todo = [(p, sid) for p, sid in items if p.get("symbol") not in existing]
        skipped = len(items) - len(todo)

        _set_state(running=True, predict_date=predict_date, strategy=strategy,
                   total=len(todo), done=0, failed=0, skipped=skipped, current="",
                   provider=prov, model=mdl, errors=[],
                   started_at=datetime.datetime.now().isoformat(timespec="seconds"),
                   finished_at="", message="开始复核 %d 只（跳过已有 %d 只）" % (len(todo), skipped))

        if not todo:
            _set_state(running=False, message="该预测日的个股都已有 AI 决策（如需重跑请勾选强制）",
                       finished_at=datetime.datetime.now().isoformat(timespec="seconds"))
            return {"ok": True, "predict_date": predict_date, "total": 0, "skipped": skipped}

        t0 = time.time()
        seen_failed = {}          # symbol -> 最后一次错误（成功即移除）
        with ThreadPoolExecutor(max_workers=MAX_WORKERS) as pool:
            pending = _evaluate_round(pool, todo, conn, predict_date, prov, mdl, seen_failed)
            for round_no in range(FAILED_RETRY_ROUNDS):
                if not pending:
                    break
                _set_state(current="第 %d 轮补跑 %d 只失败标的…" % (round_no + 2, len(pending)))
                time.sleep(FAILED_RETRY_COOLDOWN)
                pending = _evaluate_round(pool, pending, conn, predict_date, prov, mdl,
                                          seen_failed)

        # failed 只在所有补跑轮结束后统计一次：失败→补跑成功的票不能既算 done 又算 failed
        _bump(failed=len(pending))
        errors = [{"symbol": s, "error": e} for s, e in list(seen_failed.items())[:20]]
        if errors:
            _set_state(errors=errors)

        elapsed = round(time.time() - t0, 1)
        st = status()
        summary = {
            "ok": True,
            "predict_date": predict_date,
            "total": len(todo),
            "done": st["done"],
            "failed": st["failed"],
            "skipped": skipped,
            "elapsed_sec": elapsed,
            "provider": prov,
            "model": mdl,
        }
        _set_state(running=False, current="", last_summary=summary,
                   message="完成：成功 %d 只、失败 %d 只，用时 %.1fs"
                           % (st["done"], st["failed"], elapsed),
                   finished_at=datetime.datetime.now().isoformat(timespec="seconds"))
        if record_history:
            _record_history(summary)
        return summary
    finally:
        try:
            conn.close()
        except Exception:
            pass


def _record_history(summary):
    """写一条任务历史，任务中心能看到（失败不影响主流程）。"""
    try:
        from core import task_history
        task_history.record(
            TASK_NAME, "auto",
            datetime.datetime.now().isoformat(timespec="seconds"),
            "ok" if not summary.get("failed") else "partial",
            rows=summary.get("done") or 0,
            message="AI 复核 %s：成功 %d 只、失败 %d 只，用时 %ss"
                    % (summary.get("predict_date"), summary.get("done") or 0,
                       summary.get("failed") or 0, summary.get("elapsed_sec")),
        )
    except Exception as exc:                           # noqa: BLE001
        print("[ai_decision] 任务历史写入失败: %s" % exc)


def _connect():
    import sqlite3
    conn = sqlite3.connect(DB_PATH, timeout=20)
    conn.row_factory = sqlite3.Row
    return conn


def start_async(predict_date=None, strategy=None, symbols=None, limit=None,
                force=False, provider=None, model=None):
    """起后台线程跑一批；已有任务在跑时直接返回忙碌状态。

    先把 running 置位再起线程：run_batch 开头要先读预测明细（几百毫秒），
    否则前端第一次轮询会看到 running=False 而误以为「没跑」。
    """
    with _STATE_LOCK:
        if _STATE.get("running"):
            return {"ok": False, "busy": True, "msg": "已有 AI 复核任务在运行",
                    "state": dict(_STATE)}
        _STATE.update({
            "running": True, "predict_date": predict_date or "", "strategy": strategy,
            "total": 0, "done": 0, "failed": 0, "skipped": 0, "current": "",
            "errors": [], "message": "正在准备待复核列表…",
            "started_at": datetime.datetime.now().isoformat(timespec="seconds"),
            "finished_at": "",
        })
    threading.Thread(
        target=run_batch,
        args=(predict_date, strategy, symbols, limit, force, provider, model),
        daemon=True,
    ).start()
    return {"ok": True, "busy": False, "state": status()}
