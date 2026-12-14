# -*- coding: utf-8 -*-
"""finacal 自动化交易风控边界（缺口 3）。

设计原则：
- 纯判断 + 写风控表，不直接发飞书；告警由调用方（routes 层）用 _hist_record + notifier 负责，
  保持本模块无 routes 依赖、无循环 import。
- 所有对外函数接收 conn（与 qmt_strategy 一致），不在本模块内 get_db。
- 阈值存 risk_config 表（KV），缺省用 DEFAULT_CONFIG；实盘阈值需人工显式放宽。

规则：
- R1 交易前置检查：网关连接 / 账户 / 数据新鲜度 → 任一不满足跳过当日
- R2 单日回撤熔断：较昨日权益回撤 > 阈值 → 停止当日买入
- R3 策略连续亏损暂停：连续 N 日 return_pct<0 → 暂停该策略买入（人工恢复）
- R4 策略仓位上限：单策略持仓市值 / 总权益 > 上限 → 只卖不买
- R5 滑点监控：成交价 vs 预测 close > 阈值 → 记录 + 告警（不拦截）
"""

from datetime import datetime, timedelta

DEFAULT_STRATEGIES = ["s1", "s2", "s3", "s4", "s5"]

DEFAULT_CONFIG = {
    "drawdown_pct": 3.0,                 # R2：单日回撤熔断阈值（%）
    "max_consecutive_loss_days": 5,      # R3：连续亏损天数
    "strategy_position_cap_pct": 20.0,   # R4：单策略持仓市值占比上限（%）
    "slippage_pct": 2.0,                  # R5：滑点偏差阈值（%）
    "enabled": 1,                         # 总开关：0 关闭全部风控（应急）
}


def _today_str():
    return datetime.now().strftime("%Y-%m-%d")


def _ensure_risk_tables(conn):
    """懒建风控表（与 app.py / qmt_strategy 的 _ensure_tables 风格一致）。"""
    c = conn.cursor()
    c.execute('''CREATE TABLE IF NOT EXISTS risk_config (
        key TEXT PRIMARY KEY, value TEXT NOT NULL, updated_at TEXT
    )''')
    c.execute('''CREATE TABLE IF NOT EXISTS risk_state (
        strategy TEXT NOT NULL, rule TEXT NOT NULL,
        triggered_at TEXT, active INTEGER DEFAULT 1,
        detail TEXT, released_at TEXT, released_by TEXT,
        PRIMARY KEY (strategy, rule)
    )''')
    c.execute('''CREATE TABLE IF NOT EXISTS risk_slippage (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        strategy TEXT, symbol TEXT, trade_id INTEGER,
        predicted_price REAL, filled_price REAL, slippage_pct REAL,
        created_at TEXT
    )''')
    conn.commit()


def load_config(conn):
    """读取风控阈值，缺省用 DEFAULT_CONFIG；单策略未配置项回退默认。"""
    _ensure_risk_tables(conn)
    cfg = dict(DEFAULT_CONFIG)
    try:
        rows = conn.execute("SELECT key, value FROM risk_config").fetchall()
        for r in rows:
            try:
                cfg[r["key"]] = float(r["value"]) if r["key"] != "enabled" else int(r["value"])
            except (TypeError, ValueError):
                pass
    except Exception:
        pass
    return cfg


def save_config(conn, key, value):
    _ensure_risk_tables(conn)
    conn.execute(
        "INSERT OR REPLACE INTO risk_config (key, value, updated_at) VALUES (?,?,?)",
        (key, str(value), datetime.now().strftime("%Y-%m-%d %H:%M:%S")),
    )
    conn.commit()


# ── 辅助查询 ────────────────────────────────────────────────────────────────
def _yesterday_total(conn, strategy, date_str):
    row = conn.execute(
        "SELECT total_value FROM qmt_equity WHERE strategy=? AND date < ? "
        "ORDER BY date DESC LIMIT 1",
        (strategy, date_str),
    ).fetchone()
    return float(row["total_value"]) if row else None


def _today_total(conn, strategy, qmt_client, date_str):
    """今日权益估算：延迟 import refresh_equity（避免与 qmt_strategy 循环依赖）。"""
    if not qmt_client:
        return None
    try:
        from core.qmt_strategy import refresh_equity
        eq = refresh_equity(conn, qmt_client, strategy, date_str=date_str)
        return float(eq.get("total_value") or 0)
    except Exception:
        return None


def _position_value(conn, strategy, date_str):
    row = conn.execute(
        "SELECT position_value FROM qmt_equity WHERE strategy=? AND date <= ? "
        "ORDER BY date DESC LIMIT 1",
        (strategy, date_str),
    ).fetchone()
    return float(row["position_value"]) if row else 0.0


def _total_equity(conn, date_str):
    """所有策略截至 date_str 的最新权益之和。"""
    row = conn.execute(
        """SELECT SUM(e.total_value) AS tot FROM (
             SELECT strategy, MAX(date) AS md FROM qmt_equity WHERE date <= ?
             GROUP BY strategy
           ) t JOIN qmt_equity e ON e.strategy=t.strategy AND e.date=t.md""",
        (date_str,),
    ).fetchone()
    return float(row["tot"]) if row and row["tot"] is not None else 0.0


def _consecutive_loss_days(conn, strategy, date_str, window):
    """最近 window 日 return_pct 连续为负的天数（从最新往前数）。"""
    rows = conn.execute(
        "SELECT return_pct FROM qmt_equity WHERE strategy=? AND date <= ? "
        "ORDER BY date DESC LIMIT ?",
        (strategy, date_str, int(window)),
    ).fetchall()
    cnt = 0
    for r in rows:
        rp = float(r["return_pct"] or 0)
        if rp < 0:
            cnt += 1
        else:
            break
    return cnt


# ── 状态记录 ────────────────────────────────────────────────────────────────
def _mark_state(conn, strategy, rule, detail=""):
    now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    conn.execute(
        """INSERT INTO risk_state (strategy, rule, triggered_at, active, detail)
           VALUES (?,?,?,1,?)
           ON CONFLICT(strategy, rule) DO UPDATE SET
             triggered_at=excluded.triggered_at, active=1, detail=excluded.detail""",
        (strategy, rule, now, detail),
    )
    conn.commit()


def release_strategy(conn, strategy, rule, by="manual"):
    """人工解除某策略的某规则暂停（当日有效，次日若仍触发会重新熔断）。

    - 清除该规则的暂停标记（active=0）
    - 写入 {rule}_override 有效行，使 check_strategy_allowed 当日放行
    """
    _ensure_risk_tables(conn)
    now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    conn.execute(
        "UPDATE risk_state SET active=0, released_at=?, released_by=? "
        "WHERE strategy=? AND rule=?",
        (now, by, strategy, rule),
    )
    conn.execute(
        """INSERT INTO risk_state (strategy, rule, triggered_at, active, detail)
           VALUES (?,?,?,1,?)
           ON CONFLICT(strategy, rule) DO UPDATE SET
             triggered_at=excluded.triggered_at, active=1, detail=excluded.detail""",
        (strategy, rule + "_override", now, "released by %s" % by),
    )
    conn.commit()


def _auto_clear_stale_states(conn, date_str):
    """清掉早于今日的 active 记录（次日自动解除；今日人工锁定保留）。"""
    conn.execute(
        "UPDATE risk_state SET active=0 WHERE active=1 AND triggered_at < ?",
        (date_str + " 00:00:00",),
    )
    conn.commit()


# ── 对外判断 ────────────────────────────────────────────────────────────────
def _override_active(conn, strategy, rule, date_str):
    """人工解除是否仍然有效（当日有效，次日失效由 _auto_clear_stale_states 清）。"""
    row = conn.execute(
        "SELECT active FROM risk_state WHERE strategy=? AND rule=? "
        "AND active=1 AND triggered_at >= ?",
        (strategy, rule + "_override", date_str + " 00:00:00"),
    ).fetchone()
    return bool(row)


def check_market_open_preconditions(conn, qmt_client, date_str=None, strategies=None):
    """R1 前置检查 + R2 回撤熔断（全局，买入前调一次）。

    返回 (ok, reasons)：ok=False 表示应跳过当日全部买入。
    reasons 含每条触发说明，由调用方负责记录与飞书告警。
    """
    date_str = date_str or _today_str()
    _ensure_risk_tables(conn)
    cfg = load_config(conn)
    if not cfg.get("enabled"):
        return True, []
    _auto_clear_stale_states(conn, date_str)
    reasons = []

    # R1：网关连接
    if qmt_client:
        try:
            st = qmt_client.status()
            if not st.get("ok") or not st.get("data", {}).get("connected"):
                reasons.append("R1:QMT 未连接，跳过当日交易")
        except Exception:
            reasons.append("R1:读取 QMT 状态失败，跳过当日交易")
    else:
        reasons.append("R1:QMT 客户端未配置，跳过当日交易")

    # R1：数据新鲜度（当日预测数据为空 → 不新鲜）
    try:
        row = conn.execute(
            "SELECT COUNT(*) AS cnt FROM limit_up_predictions WHERE predict_date=?",
            (date_str,),
        ).fetchone()
        if not row or row["cnt"] == 0:
            reasons.append("R1:当日预测数据为空（不新鲜），跳过当日交易")
    except Exception:
        pass

    # R2：回撤熔断（逐策略）
    dd = float(cfg.get("drawdown_pct") or 3.0)
    for sid in (strategies or DEFAULT_STRATEGIES):
        yest = _yesterday_total(conn, sid, date_str)
        if yest is None or yest <= 0:
            continue
        today = _today_total(conn, sid, qmt_client, date_str)
        if today is None:
            continue
        drawdown = (yest - today) / yest * 100
        if drawdown > dd:
            reasons.append("R2:策略 %s 回撤 %.1f%% > %.1f%%，当日停止买入" % (sid, drawdown, dd))
            _mark_state(conn, sid, "R2", "drawdown=%.1f%%" % drawdown)

    return (len(reasons) == 0, reasons)


def check_strategy_allowed(conn, strategy, date_str=None, qmt_client=None):
    """R3 连续亏损暂停 + R4 仓位上限（策略级，买入该策略前调）。

    返回 (allowed, reason)：allowed=False 表示跳过该策略买入（只卖不买）。
    """
    date_str = date_str or _today_str()
    _ensure_risk_tables(conn)
    _auto_clear_stale_states(conn, date_str)  # override/暂停次日失效
    cfg = load_config(conn)
    if not cfg.get("enabled"):
        return True, ""
    reason = ""

    # R3：连续亏损（人工解除 override 当日有效）
    if _override_active(conn, strategy, "R3", date_str):
        pass
    else:
        max_days = int(cfg.get("max_consecutive_loss_days") or 5)
        n_loss = _consecutive_loss_days(conn, strategy, date_str, max_days)
        if n_loss >= max_days:
            reason = "R3:连续 %d 日亏损，已暂停买入" % n_loss
            _mark_state(conn, strategy, "R3", "consecutive_loss=%d" % n_loss)
            return False, reason

    # R4：仓位上限（人工解除 override 当日有效）
    if _override_active(conn, strategy, "R4", date_str):
        pass
    else:
        cap = float(cfg.get("strategy_position_cap_pct") or 20.0)
        pos = _position_value(conn, strategy, date_str)
        total = _total_equity(conn, date_str)
        if total > 0 and pos / total * 100 > cap:
            reason = "R4:仓位占比 %.1f%% > %.1f%%，只卖不买" % (pos / total * 100, cap)
            return False, reason

    return True, ""


def record_slippage(conn, strategy, symbol, predicted_price, filled_price, trade_id=None):
    """R5 滑点监控：记录成交价 vs 预测 close 的偏差。

    超阈值时返回 True（由调用方或本函数内告警），不拦截交易。
    """
    _ensure_risk_tables(conn)
    cfg = load_config(conn)
    try:
        pred = float(predicted_price or 0)
        filled = float(filled_price or 0)
    except (TypeError, ValueError):
        return False
    if pred <= 0 or filled <= 0:
        return False
    slip = abs(filled - pred) / pred * 100
    threshold = float(cfg.get("slippage_pct") or 2.0)
    over = slip > threshold
    conn.execute(
        "INSERT INTO risk_slippage (strategy, symbol, trade_id, predicted_price, "
        "filled_price, slippage_pct, created_at) VALUES (?,?,?,?,?,?,?)",
        (strategy, symbol, trade_id, pred, filled, round(slip, 3),
         datetime.now().strftime("%Y-%m-%d %H:%M:%S")),
    )
    conn.commit()
    if over:
        try:
            from core.notifier import push_message
            push_message(
                "⚠️ 滑点告警：%s %s 预测 %.2f → 成交 %.2f（偏差 %.1f%% > %.1f%%）"
                % (strategy, symbol, pred, filled, slip, threshold),
                content_text="滑点超阈值",
            )
        except Exception:
            pass
    return over
