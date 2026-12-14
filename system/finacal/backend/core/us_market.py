# -*- coding: utf-8 -*-
"""美股（纳斯达克/纽交所/美交所）行情数据管线。

数据源全部选择国内网络可达的公开接口（小石公开契约已收窄、北美行情源从
该机器不可达，实测东方财富/新浪稳定）：
- 东方财富 push2 clist：全市场快照（名称/价格/涨跌/量额/PE/市值），
  约 13,800 只、每页 100 只，全量一轮 ~140 个请求（受 fetch_eastmoney 的
  1.05s 节流约束，约 2.5 分钟）；
- 东方财富 push2his kline：单只日K（前复权 fqt=1，含当日盘中 bar），
  用于历史初始化与缺口修复；
- 新浪 hq.sinajs.cn：int_ 指数（道指/纳指/标普）与 gb_ 个股实时行情（自选页）。

表：
- us_stock_names(symbol PK, name, market_id, updated_at)   美股名册
- us_daily(symbol, date, open/close/high/low/volume/amount, PK(symbol,date))
- us_state(key PK, value)                                 同步状态小表

日期口径：us_daily.date 一律为美东（ET）交易日。clist 快照不带交易日字段，
由 f124（行情更新 Unix 时间戳）减 5 小时再取 UTC 日期推得——该固定偏移在
EDT/EST、盘中/盘后任意时刻都恰好落在「该行情所属的美东交易日」上
（美股收盘 16:00 ET = 北京时间次日 04:00/05:00，见 _session_date）。
"""

import json
import os
import sqlite3
import time
from datetime import datetime, timedelta

import core.data_service as ds

# ── 常量 ─────────────────────────────────────────────────────────────────────
US_MARKET_IDS = {105: "纳斯达克", 106: "纽交所", 107: "美交所"}
US_FS = "m:105,m:106,m:107"
CLIST_URL = "http://push2.eastmoney.com/api/qt/clist/get"
KLINE_URL = "http://push2his.eastmoney.com/api/qt/stock/kline/get"
KLINE_UT = "fa5fd1943c7b386f172d6893dbfba10b"
# clist 字段：f12 代码 f13 市场 f14 名称 f2 现价 f3 涨跌幅 f4 涨跌额 f5 量 f6 额
#           f9 PE f15 高 f16 低 f17 开 f18 昨收 f20 总市值 f21 流通市值 f100 行业 f124 更新时间戳
# f100 = 东财 GICS 一级行业（医疗保健/金融/非日常生活消费品…），美股同样返回，实测 2026-11-20
CLIST_FIELDS = "f12,f13,f14,f2,f3,f4,f5,f6,f9,f15,f16,f17,f18,f20,f21,f100,f124"
KLINE_FIELDS2 = "f51,f52,f53,f54,f55,f56,f57,f58,f59,f60,f61"
# 排序键 → (clist fid, 降序 po)。默认按成交额降序（流动性优先，榜单/总览都用得上）
US_SORT_FIELDS = {
    "amount": ("f6", 1), "volume": ("f5", 1), "chg_desc": ("f3", 1),
    "chg_asc": ("f3", 0), "mcap": ("f20", 1), "pe": ("f9", 0), "price": ("f2", 1),
}
US_HISTORY_DEFAULT_BARS = 500      # 历史初始化默认根数（约 2 年交易日）
US_INDEX_LIST = [("int_dji", "DJI", "道琼斯"),
                 ("int_nasdaq", "IXIC", "纳斯达克"),
                 ("int_sp500", "SPX", "标普500")]

_DB_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "data", "stock_wealth.db")


def configure(db_path):
    """注入主库路径（app.py 启动时调用；不调则用 backend/data/stock_wealth.db）。"""
    global _DB_PATH
    _DB_PATH = db_path


def open_db():
    """自开一个带 row_factory 的连接（data_service 集成路径没有 get_db 可注入）。"""
    conn = sqlite3.connect(_DB_PATH, timeout=10)
    conn.row_factory = sqlite3.Row
    return conn


def tune_backfill_conn(conn):
    """补数连接的写入侧参数：WAL + synchronous=NORMAL。

    补数每只股票 commit 一次（万余次），FULL 下每次 commit 都 fsync 拖慢整轮；
    NORMAL 只在断电时丢最后几个事务、不会损坏库。
    """
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA synchronous=NORMAL")
    return conn


# ── 建表 ─────────────────────────────────────────────────────────────────────
def ensure_tables(conn):
    """建美股三张表（幂等）。"""
    c = conn.cursor()
    c.execute('''CREATE TABLE IF NOT EXISTS us_stock_names (
        symbol TEXT PRIMARY KEY,
        name TEXT NOT NULL DEFAULT '',
        market_id INTEGER NOT NULL DEFAULT 0,
        updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
    )''')
    # 行业列（2026-11-20）：老库 ALTER 补齐，缺了 clist f100 会没处放
    cols = [r[1] for r in c.execute("PRAGMA table_info(us_stock_names)").fetchall()]
    if "industry" not in cols:
        c.execute("ALTER TABLE us_stock_names ADD COLUMN industry TEXT DEFAULT ''")
    c.execute('''CREATE TABLE IF NOT EXISTS us_daily (
        symbol TEXT NOT NULL,
        date TEXT NOT NULL,
        open REAL, close REAL, high REAL, low REAL,
        volume REAL, amount REAL,
        PRIMARY KEY (symbol, date)
    )''')
    c.execute("CREATE INDEX IF NOT EXISTS idx_us_daily_date ON us_daily(date)")
    c.execute('''CREATE TABLE IF NOT EXISTS us_state (
        key TEXT PRIMARY KEY,
        value TEXT
    )''')
    conn.commit()


# ── 通用小工具 ───────────────────────────────────────────────────────────────
def _f(v):
    """东财字段可能是 '-' / '' / None，统一转 float 或 None。"""
    if v is None or v == "-" or v == "":
        return None
    try:
        return float(v)
    except (TypeError, ValueError):
        return None


def _et_offset_hours():
    """当前美东相对 UTC 的偏移小时数（-4=EDT，-5=EST），按美国 DST 规则近似。"""
    now = time.gmtime()
    y, m, d = now.tm_year, now.tm_mon, now.tm_mday
    if 3 < m < 11:
        return -4
    if m < 3 or m > 11:
        return -5
    from datetime import date as _date
    first_weekday = _date(y, m, 1).weekday()      # Mon=0..Sun=6
    first_sun = 1 + (6 - first_weekday) % 7       # 当月第一个周日
    if m == 3:
        return -4 if d > first_sun + 7 else -5    # 3月第二个周日切 EDT
    return -4 if d < first_sun else -5            # 11月第一个周日切 EST


def today_et():
    """当前美东日期（YYYY-MM-DD）。"""
    return time.strftime("%Y-%m-%d", time.gmtime(time.time() + _et_offset_hours() * 3600))


def _session_date(ts):
    """f124 时间戳 → 该行情所属美东交易日；周末/异常返回 None。

    固定减 5 小时覆盖 EDT/EST 与盘后 4 小时：无论盘中还是盘后取的快照，
    得到的美东日期都等于该笔行情的交易日（不能用 _et_offset_hours 按当日
    DST 规则算，那会在盘后接近零点时把日期推到第二天）。
    """
    try:
        ts = int(ts or 0)
    except (TypeError, ValueError):
        return None
    if ts <= 0:
        return None
    d = time.strftime("%Y-%m-%d", time.gmtime(ts - 5 * 3600))
    if time.strptime(d, "%Y-%m-%d").tm_wday >= 5:
        return None
    return d


def latest_completed_session():
    """最近一个已收盘的美东交易日（ET 16:00 前取上一交易日，跳过周末）。

    不含美国节假日判定：节假日当天若被当成"应有数据"，只是新鲜度提示
    多显示一天落后，同步任务本身幂等，不会写坏数据。
    """
    et = time.gmtime(time.time() + _et_offset_hours() * 3600)
    d = datetime(et.tm_year, et.tm_mon, et.tm_mday)
    if d.weekday() >= 5 or et.tm_hour < 16:
        d -= timedelta(days=1)
    while d.weekday() >= 5:
        d -= timedelta(days=1)
    return d.strftime("%Y-%m-%d")


def us_market_open(now=None):
    """美股是否处于盘中（美东工作日 09:30–16:00，不含节假日）。

    盘前（ET 04:00–09:30）也算「未开盘」：clist 的 f2 是上一交易日收盘价，
    此时拿快照展示正好对，不该为此去打东财。
    """
    et = now or time.gmtime(time.time() + _et_offset_hours() * 3600)
    if et.tm_wday >= 5:
        return False
    m = et.tm_hour * 60 + et.tm_min
    return 9 * 60 + 30 <= m < 16 * 60


def state_get(conn, key):
    try:
        row = conn.execute("SELECT value FROM us_state WHERE key=?", (key,)).fetchone()
        return row[0] if row else None
    except Exception:
        return None


def state_set(conn, key, value):
    conn.execute("INSERT OR REPLACE INTO us_state(key,value) VALUES(?,?)", (key, str(value)))


# ── 抓取：东财 clist 全市场快照 ──────────────────────────────────────────────
def _norm_clist_item(r):
    """把 clist 一行原始 dict 归一化为标准字段；无代码的行丢弃。"""
    sym = str(r.get("f12") or "").strip()
    if not sym:
        return None
    ind = str(r.get("f100") or "").strip()
    if not ind or ind == "-":
        ind = None
    return {
        "symbol": sym, "market_id": int(r.get("f13") or 0),
        "name": str(r.get("f14") or "").strip(),
        "price": _f(r.get("f2")), "change_pct": _f(r.get("f3")), "change_amt": _f(r.get("f4")),
        "volume": _f(r.get("f5")), "amount": _f(r.get("f6")), "pe": _f(r.get("f9")),
        "high": _f(r.get("f15")), "low": _f(r.get("f16")), "open": _f(r.get("f17")),
        "prev_close": _f(r.get("f18")), "mcap": _f(r.get("f20")), "circ_mcap": _f(r.get("f21")),
        "industry": ind,
        "ts": int(r.get("f124") or 0),
    }


def fetch_us_page(page=1, page_size=100, sort="amount"):
    """单页 clist 快照。返回 (items, total)。"""
    fid, po = US_SORT_FIELDS.get(sort, US_SORT_FIELDS["amount"])
    data = ds.fetch_eastmoney(CLIST_URL, {
        "pn": int(page), "pz": int(page_size), "po": po, "np": 1,
        "fltt": 2, "invt": 2, "fid": fid, "fs": US_FS, "fields": CLIST_FIELDS,
    })
    inner = (data or {}).get("data") or {}
    raw = inner.get("diff", [])
    lst = list(raw.values()) if isinstance(raw, dict) else (raw or [])
    items = [it for it in (_norm_clist_item(r) for r in lst) if it]
    return items, int(inner.get("total") or 0)


def fetch_us_snapshot_all(progress_cb=None, should_cancel=None,
                          page_size=100, max_pages=200):
    """全市场快照分页抓取。返回 (items, total)。

    progress_cb(done_count, total) 每页回调一次；should_cancel() 为真时中断，
    已抓到的部分仍然有效（幂等 upsert，下轮续跑）。
    """
    items, total, page = [], 0, 1
    while page <= max_pages:
        if should_cancel and should_cancel():
            break
        page_items, total = fetch_us_page(page, page_size, sort="amount")
        if not page_items:
            break
        items.extend(page_items)
        if progress_cb:
            try:
                progress_cb(len(items), total or len(items))
            except Exception:
                pass
        if len(page_items) < page_size or (total and len(items) >= total):
            break
        page += 1
    return items, (total or len(items))


# ── 抓取：东财日K ────────────────────────────────────────────────────────────
def fetch_us_kline(symbol, market_id, bars=None, beg=None, end="20500101"):
    """拉取单只美股日K（前复权）。返回 (bars_list, name)。

    失败返回 ([], None)；合法但区间内无数据返回 ([], name)。给 bars 时
    beg 按 bars*1.7 个自然日回推（美股 ~252 交易日/年，留足缓冲）并截尾。
    注意 lmt 参数单独用会 data=null（实测），统一走 beg/end 区间。
    """
    if not beg:
        if bars:
            beg = (datetime.now() - timedelta(days=int(bars * 1.7) + 10)).strftime("%Y%m%d")
        else:
            beg = "0"
    data = ds.fetch_eastmoney(KLINE_URL, {
        "secid": f"{market_id}.{symbol}", "fields1": "f1,f2,f3,f4,f5,f6",
        "fields2": KLINE_FIELDS2, "klt": 101, "fqt": 1,
        "beg": beg, "end": end, "ut": KLINE_UT,
    })
    if not isinstance(data, dict):
        return [], None
    inner = data.get("data")
    if not isinstance(inner, dict):
        return [], None
    name = str(inner.get("name") or "").strip() or None
    out = []
    for line in (inner.get("klines") or []):
        parts = str(line).split(",")
        if len(parts) < 7:
            continue
        try:
            out.append({
                "date": parts[0], "open": float(parts[1]), "close": float(parts[2]),
                "high": float(parts[3]), "low": float(parts[4]),
                "volume": float(parts[5]), "amount": float(parts[6]),
            })
        except (TypeError, ValueError):
            continue
    if bars:
        out = out[-bars:]
    return out, name


def _resolve_market_id(conn, symbol):
    """查名册拿 market_id；不在名册则依次试 105/106/107（单只接口按序探测）。"""
    try:
        row = conn.execute("SELECT market_id FROM us_stock_names WHERE symbol=?", (symbol,)).fetchone()
        if row and row[0]:
            return int(row[0])
    except Exception:
        pass
    for mid in (105, 106, 107):
        bars, name = fetch_us_kline(symbol, mid, bars=5)
        if name:
            try:
                conn.execute(
                    "INSERT INTO us_stock_names(symbol, name, market_id, updated_at) "
                    "VALUES(?,?,?,CURRENT_TIMESTAMP) "
                    "ON CONFLICT(symbol) DO UPDATE SET name=excluded.name, "
                    "market_id=excluded.market_id, updated_at=CURRENT_TIMESTAMP",
                    (symbol, name, mid))
                conn.commit()
            except Exception:
                pass
            return mid
    return None


# ── 写入 ─────────────────────────────────────────────────────────────────────
def upsert_stock_names(conn, items):
    """名册 upsert（items 为 clist 归一化 dict 列表）。返回写入行数。带行业。"""
    rows = [(it["symbol"], it.get("name") or "", int(it.get("market_id") or 0),
             it.get("industry") or "")
            for it in items if it.get("symbol")]
    if not rows:
        return 0
    conn.executemany(
        "INSERT INTO us_stock_names(symbol, name, market_id, industry, updated_at) "
        "VALUES(?,?,?,?,CURRENT_TIMESTAMP) "
        "ON CONFLICT(symbol) DO UPDATE SET name=excluded.name, "
        "market_id=excluded.market_id, "
        "industry=CASE WHEN excluded.industry<>'' THEN excluded.industry "
        "            ELSE us_stock_names.industry END, "
        "updated_at=CURRENT_TIMESTAMP", rows)
    return len(rows)


def upsert_daily_bars(conn, rows):
    """日K批量 upsert。rows: [(symbol, date, open, close, high, low, volume, amount)]。"""
    if not rows:
        return 0
    conn.executemany(
        "INSERT OR REPLACE INTO us_daily(symbol,date,open,close,high,low,volume,amount) "
        "VALUES(?,?,?,?,?,?,?,?)", rows)
    return len(rows)


# ── 同步：全市场快照 → 名册 + 最新交易日 bar ─────────────────────────────────
def sync_daily_snapshot(conn, progress_cb=None, should_cancel=None, force=False):
    """每日同步：clist 全量快照 → 更新名册 + 写入最新交易日日K（~140 请求）。

    同日已同步且当时已收盘（非盘中快照）时直接跳过，force=True 强制重跑。
    盘中手动触发也能跑，但写入的是盘中快照，标记 partial=True 让定时任务
    收盘后仍会再同步一次，避免半截 bar 永远停在那。
    """
    off = _et_offset_hours()
    now_et = time.gmtime(time.time() + off * 3600)
    partial = now_et.tm_hour < 16      # ET 16:00 前取的快照不含完整收盘数据
    if not force:
        try:
            prev = json.loads(state_get(conn, "snapshot_sync") or "{}")
        except Exception:
            prev = {}
        if prev.get("session") == today_et() and not prev.get("partial"):
            return {"ok": True, "skipped": True,
                    "msg": f"今日（{today_et()}）已同步过，跳过",
                    "total_syms": prev.get("rows") or 0, "bars": 0,
                    "session": prev.get("session")}

    items, total = fetch_us_snapshot_all(progress_cb=progress_cb,
                                         should_cancel=should_cancel)
    if not items:
        return {"ok": False, "msg": "快照抓取为空（网络/接口异常）",
                "total_syms": 0, "bars": 0, "session": None, "partial": partial}

    n_names = upsert_stock_names(conn, items)
    cutoff = (datetime.now() - timedelta(days=15)).strftime("%Y-%m-%d")
    bar_rows, per_session = [], {}
    for it in items:
        d = _session_date(it.get("ts"))
        close = it.get("price")
        if not d or d < cutoff or close is None or close <= 0:
            continue
        bar_rows.append((it["symbol"], d, it.get("open"), close,
                         it.get("high"), it.get("low"),
                         it.get("volume") or 0.0, it.get("amount") or 0.0))
        per_session[d] = per_session.get(d, 0) + 1
    n_bars = upsert_daily_bars(conn, bar_rows)
    session = max(per_session.keys()) if per_session else None
    state_set(conn, "snapshot_sync", json.dumps({
        "session": session, "at": datetime.now().isoformat(timespec="seconds"),
        "rows": n_names, "bars": n_bars, "partial": partial,
    }))
    # 快照落盘（板块聚合 / 明日推荐的离线数据源）：全市场行情 + 行业，一份 JSON
    save_snapshot(items, session=session)
    conn.commit()
    return {"ok": True, "skipped": False, "total_syms": n_names, "bars": n_bars,
            "session": session, "partial": partial,
            "msg": f"名册 {n_names} 只（接口总数 {total}），日K写入 {n_bars} 行"
                   + ("（盘中快照，收盘后需再同步）" if partial else "")}


# ── 回填：逐只日K（历史初始化/增量修复） ─────────────────────────────────────
def backfill_symbols(conn, symbols=None, bars=US_HISTORY_DEFAULT_BARS,
                     mode="init", progress_cb=None, should_cancel=None):
    """逐只拉取美股日K并写库。

    Args:
        symbols: [(symbol, market_id), ...]；None = 全名册。
        bars: init 模式的初始根数（增量模式忽略）。
        mode: "init"（已完整的跳过，可断点续跑）| "incremental"（从各只 max_date+1 起）。
        progress_cb: cb(idx, total, info_dict)，info 含 symbol/ok/skipped/error/fetched。
        should_cancel: 返回真时在当前股票完成后退出。

    Returns:
        dict: {ok, skipped, failed, fetched, cancelled, last_error}
    """
    cur = conn.cursor()
    if not symbols:
        symbols = [(str(r[0]), int(r[1] or 0))
                   for r in cur.execute("SELECT symbol, market_id FROM us_stock_names").fetchall()]
    total = len(symbols)
    min_bars = min(250, int(bars))
    recent_cut = (datetime.now() - timedelta(days=10)).strftime("%Y-%m-%d")
    stats = {"ok": 0, "skipped": 0, "failed": 0, "fetched": 0,
             "cancelled": False, "last_error": None}

    def _emit(i, sym, res):
        if progress_cb:
            try:
                progress_cb(i, total, res)
            except Exception:
                pass

    for i, (sym, mid) in enumerate(symbols, 1):
        if should_cancel and should_cancel():
            stats["cancelled"] = True
            break
        info = {"symbol": sym, "ok": False, "skipped": False,
                "error": None, "fetched": 0}
        try:
            row = cur.execute(
                "SELECT MAX(date), COUNT(*) FROM us_daily WHERE symbol=?", (sym,)).fetchone()
            max_d = (row[0] if row else None) or None
            n_bars = int((row[1] if row else 0) or 0)
            if mode == "init" and max_d and n_bars >= min_bars and max_d >= recent_cut:
                stats["skipped"] += 1
                info["skipped"] = True
                _emit(i, sym, info)
                continue
            beg = None
            if mode == "incremental" and max_d:
                # 增量：从该只的 max_date+1 起拉（已入库段不重拉）
                beg = (datetime.strptime(max_d, "%Y-%m-%d")
                       + timedelta(days=1)).strftime("%Y%m%d")
            # init 模式下不完整的（含只有快照当日 bar 的新股）一律全量重拉：
            # 单只无论如何都只花 1 个请求，若从其 max_date+1 续拉，只有当日快照
            # bar 的股票会永远补不出历史（每轮都被判"有数据→增量→没新bar"假完成）。
            kl, name = fetch_us_kline(sym, mid, bars=(None if beg else bars), beg=beg)
            if name is None:
                stats["failed"] += 1
                info["error"] = "fetch 失败（接口无响应或代码不存在）"
                stats["last_error"] = f"{sym}: {info['error']}"
                _emit(i, sym, info)
                continue
            if kl:
                upsert_daily_bars(conn, [
                    (sym, b["date"], b["open"], b["close"], b["high"], b["low"],
                     b["volume"], b["amount"]) for b in kl])
                conn.commit()
            if name:
                try:
                    conn.execute(
                        "INSERT INTO us_stock_names(symbol, name, market_id, updated_at) "
                        "VALUES(?,?,?,CURRENT_TIMESTAMP) "
                        "ON CONFLICT(symbol) DO UPDATE SET name=excluded.name, "
                        "market_id=excluded.market_id, updated_at=CURRENT_TIMESTAMP",
                        (sym, name, int(mid or 0)))
                    conn.commit()
                except Exception:
                    pass
            stats["ok"] += 1
            stats["fetched"] += len(kl)
            info["ok"] = True
            info["fetched"] = len(kl)
        except Exception as e:
            stats["failed"] += 1
            info["error"] = str(e)[:120]
            stats["last_error"] = f"{sym}: {info['error']}"
        _emit(i, sym, info)

    state_set(conn, "last_backfill", json.dumps({
        "mode": mode, "at": datetime.now().isoformat(timespec="seconds"),
        "ok": stats["ok"], "skipped": stats["skipped"],
        "failed": stats["failed"], "fetched": stats["fetched"],
        "cancelled": stats["cancelled"],
    }))
    conn.commit()
    return stats


# ── 查询：K线 / 单只行情 ─────────────────────────────────────────────────────
def _bar_dict(r):
    return {"date": r[0], "open": r[1], "close": r[2], "high": r[3],
            "low": r[4], "volume": r[5], "amount": r[6]}


def db_kline(conn, symbol, days=250):
    """库内日K（旧→新）。"""
    rows = conn.execute(
        "SELECT date, open, close, high, low, volume, amount FROM us_daily "
        "WHERE symbol=? ORDER BY date DESC LIMIT ?",
        (symbol, int(days))).fetchall()
    return [_bar_dict(r) for r in reversed(rows)]


def get_kline(conn, symbol, days=250, fetch_missing=True):
    """日K查询：库内优先，不足 30 根时按需实时抓取并入库。返回 (bars, source)。"""
    bars = db_kline(conn, symbol, days)
    if len(bars) >= min(int(days), 30) or not fetch_missing:
        return bars, "db"
    mid = _resolve_market_id(conn, symbol)
    if not mid:
        return bars, "db"
    fetched, name = fetch_us_kline(symbol, mid, bars=max(int(days), 250))
    if fetched:
        upsert_daily_bars(conn, [
            (symbol, b["date"], b["open"], b["close"], b["high"], b["low"],
             b["volume"], b["amount"]) for b in fetched])
        conn.commit()
        return db_kline(conn, symbol, days), "live"
    return bars, "db"


def load_last_closes(conn, symbols, n=120):
    """批量取每只最近 n 根收盘（一次窗口函数查询）。返回 {symbol: [旧→新]}。"""
    symbols = [s for s in (symbols or []) if s]
    if not symbols:
        return {}
    marks = ",".join("?" * len(symbols))
    rows = conn.execute(
        "SELECT symbol, close FROM ("
        "  SELECT symbol, date, close,"
        "         ROW_NUMBER() OVER (PARTITION BY symbol ORDER BY date DESC) rn"
        f"  FROM us_daily WHERE symbol IN ({marks})"
        ") WHERE rn <= ? ORDER BY symbol, rn DESC",
        (*symbols, int(n))).fetchall()
    out = {}
    for sym, close in rows:
        out.setdefault(sym, []).append(close)
    return out


_SIGNAL_MAP = {"strong_buy": "buy", "buy": "buy", "hold": "hold",
               "sell": "sell", "strong_sell": "sell"}


def enrich_signals(conn, quotes, min_bars=35):
    """给行情行批量补 rsi14 / signal（按库内日K算；数据不足则置 None）。"""
    closes_map = load_last_closes(conn, [q.get("symbol") for q in quotes], n=120)
    for q in quotes:
        closes = closes_map.get(q.get("symbol")) or []
        if len(closes) >= min_bars:
            try:
                q["rsi14"] = round(ds.calc_rsi(closes), 1)
                label, score, _ = ds.calc_composite_signal(closes)
                q["signal"] = _SIGNAL_MAP.get(label, "hold")
                q["signal_score"] = score
                continue
            except Exception:
                pass
        q.setdefault("rsi14", None)
        q.setdefault("signal", None)
    return quotes


def fetch_sina_us_quotes(symbols, batch_size=150):
    """新浪 gb_ 批量实时行情。symbols: ['AAPL', ...]（自动转 gb_ 小写）。

    gb_ 字段：0 名称 1 现价 2 涨跌幅% 3 更新时间 4 涨跌额 5 开 6 高 7 低
    8 52周高 9 52周低 10 成交量(股) 11 10日均量 12 总市值 13 EPS 14 PE
    26 昨收 30 成交额(美元)。价格 <=0（停牌/无效）的行丢弃。
    """
    import re
    symbols = [s for s in (symbols or []) if s]
    results = []
    for i in range(0, len(symbols), batch_size):
        chunk = symbols[i:i + batch_size]
        # 新浪对带点号代码用 $ 转义（实测 gb_brk$b 有数据、gb_brk.b 为空串）
        ids = ",".join("gb_" + s.lower().replace(".", "$") for s in chunk)
        url = "https://hq.sinajs.cn/list=" + ids
        headers = {"Referer": "https://finance.sina.com.cn",
                   "User-Agent": "Mozilla/5.0 (finacal)"}
        r = ds._rate_limited_get(url, headers=headers, timeout=10, source="sina-misc")
        if r is None:
            continue
        text = r.content.decode("gbk", errors="ignore")
        for line in text.split("\n"):
            m = re.match(r'var hq_str_gb_([A-Za-z0-9_.$]+)="([^"]*)"', line.strip())
            if not m:
                continue
            sym_raw, payload = m.groups()
            if not payload:
                continue
            parts = payload.split(",")
            if len(parts) < 15:
                continue
            try:
                price = float(parts[1] or 0)
            except (TypeError, ValueError):
                continue
            if price <= 0:
                continue

            def _p(idx):
                try:
                    return float(parts[idx] or 0) or None
                except (TypeError, ValueError, IndexError):
                    return None

            results.append({
                "symbol": sym_raw.upper().replace("$", "."),
                "name": parts[0], "price": price,
                "change_pct": _p(2), "change_amt": _p(4),
                "open": _p(5), "high": _p(6), "low": _p(7),
                "volume": _p(10), "amount": _p(30) or None,
                "pe": _p(14), "mcap": _p(12),
                # 13 = EPS，19 = 总股本（20 是分析师家数一类的整数，别取错）。
                # 收盘路径要按**当前显示价**反算市值/PE，直接用新浪的 12/14
                # 会跟价格列错开一天（2026-11-22）。
                "eps": _p(13), "shares": _p(19),
                "prev_close": _p(26), "ts_str": parts[3],
                "source": "sina",
            })
    return results


def fetch_us_quote_em(symbol, market_id):
    """东财单只美股快照；失败返回 None。"""
    data = ds.fetch_eastmoney(
        "http://push2.eastmoney.com/api/qt/stock/get",
        {"secid": f"{market_id}.{symbol}",
         "fields": CLIST_FIELDS.replace("f12,f13,", ""),
         "fltt": 2, "invt": 2, "ut": KLINE_UT})
    inner = (data or {}).get("data")
    if not isinstance(inner, dict):
        return None
    inner.setdefault("f12", symbol)
    inner.setdefault("f13", market_id)
    return _norm_clist_item(inner)


def db_quote_fallback(conn, symbol):
    """最后兜底：用库内最近两根日K拼一条行情（离线时详情页仍可用）。"""
    bars = db_kline(conn, symbol, 2)
    if not bars:
        return None
    last = bars[-1]
    prev = bars[0] if len(bars) > 1 else last
    prev_close = prev["close"] or last["close"]
    chg = (last["close"] - prev_close) / prev_close * 100 if prev_close else 0
    return {"symbol": symbol, "name": symbol, "price": last["close"],
            "change_pct": round(chg, 3), "volume": last.get("volume"),
            "open": last.get("open"), "high": last.get("high"), "low": last.get("low"),
            "prev_close": prev_close, "date": last["date"], "source": "db"}


def get_quote(conn, symbol):
    """单只实时行情：新浪 gb_ → 东财单只 → 库内最新日K。均失败返回 None。"""
    sym = (symbol or "").strip().upper()
    if not sym:
        return None
    sina = fetch_sina_us_quotes([sym])
    if sina:
        return sina[0]
    mid = _resolve_market_id(conn, sym)
    if mid:
        q = fetch_us_quote_em(sym, mid)
        if q:
            q["source"] = "eastmoney"
            return q
    return db_quote_fallback(conn, sym)


# ── 查询：指数 / 名册 / 统计 ─────────────────────────────────────────────────
def fetch_us_indices():
    """道指/纳指/标普：新浪 int_ 接口（字段：名称,现价,涨跌额,涨跌幅）。"""
    import re
    url = "https://hq.sinajs.cn/list=" + ",".join(t[0] for t in US_INDEX_LIST)
    headers = {"Referer": "https://finance.sina.com.cn",
               "User-Agent": "Mozilla/5.0 (finacal)"}
    r = ds._rate_limited_get(url, headers=headers, timeout=10, source="sina-misc")
    if r is None:
        return []
    text = r.content.decode("gbk", errors="ignore")
    parsed = {}
    for line in text.split("\n"):
        m = re.match(r'var hq_str_(int_\w+)="([^"]*)"', line.strip())
        if not m:
            continue
        payload = m.group(2)
        if not payload:
            continue
        parts = payload.split(",")
        if len(parts) < 4:
            continue
        try:
            parsed[m.group(1)] = {
                "price": float(parts[1]), "change_amt": float(parts[2]),
                "change_pct": float(parts[3]),
            }
        except (TypeError, ValueError):
            continue
    out = []
    for api_id, symbol, name in US_INDEX_LIST:
        quote = parsed.get(api_id)
        if not quote:
            continue
        out.append({"symbol": symbol, "name": name, **quote})
    return out


def get_indices():
    """指数行情（10s 缓存，故障保留 10 分钟旧值）。"""
    cached, is_stale = ds.cache_get("us_indices", ttl=10, stale_ttl=600)
    if not is_stale and cached is not None:
        return cached
    data = fetch_us_indices()
    if data:
        ds.cache_set("us_indices", data)
        return data
    return cached if cached is not None else []


def search_stocks(conn, q="", limit=30):
    """名册搜索（代码/名称模糊匹配），给自选添加的自动补全用。"""
    limit = min(max(1, int(limit)), 100)
    if q:
        like = f"%{q.strip()}%"
        rows = conn.execute(
            "SELECT symbol, name, market_id FROM us_stock_names "
            "WHERE symbol LIKE ? OR name LIKE ? ORDER BY symbol LIMIT ?",
            (like, like, limit)).fetchall()
    else:
        rows = conn.execute(
            "SELECT symbol, name, market_id FROM us_stock_names ORDER BY symbol LIMIT ?",
            (limit,)).fetchall()
    return [{"symbol": r[0], "name": r[1], "market_id": r[2],
             "market": US_MARKET_IDS.get(r[2], "")} for r in rows]


# ── 行情聚合（/api/us/quotes 与 data_service 的 market=美股 分支共用） ────────
# 落盘快照精简字段 → 行情表字段（和 _norm_clist_item 的输出对齐）
_SNAP_SORT_KEYS = {
    "amount": ("a", True), "volume": ("v", True),
    "chg_desc": ("c", True), "chg_asc": ("c", False),
    "mcap": ("m", True), "pe": ("pe", False), "price": ("p", True),
}
_SNAP_MEMO = {"mtime": None, "items": None, "meta": None}
SNAP_FULL_MIN = 1000      # 少于这个数视为「没抓全」（全市场约 13,800 只）


def _snapshot_cached():
    """按文件 mtime 进程内缓存的快照，避免每次请求都重新解析 ~1.2MB JSON。"""
    try:
        mt = os.path.getmtime(_SNAP_PATH)
    except OSError:
        return [], {"ts": 0, "session": None, "total": 0, "stale": True}
    if _SNAP_MEMO["items"] is not None and _SNAP_MEMO["mtime"] == mt:
        return _SNAP_MEMO["items"], _SNAP_MEMO["meta"]
    items, meta = load_snapshot()
    _SNAP_MEMO.update({"mtime": mt, "items": items, "meta": meta})
    return items, meta


def _chg_amt(price, pct):
    """由现价 + 涨跌幅反推涨跌额（快照/库内都没有这个字段，但不该让列永远挂「—」）。"""
    try:
        p, c = float(price), float(pct)
        if c <= -100:
            return None
        return round(p - p / (1 + c / 100.0), 2)
    except (TypeError, ValueError):
        return None


def _snap_to_item(r):
    """快照精简行 → 行情表行（字段名与 _norm_clist_item 一致）。"""
    return {
        "symbol": str(r.get("s") or "").strip(),
        "market_id": int(r.get("mid") or 0),
        "name": r.get("n") or "",
        "industry": r.get("i") or None,
        "price": r.get("p"), "change_pct": r.get("c"),
        "change_amt": _chg_amt(r.get("p"), r.get("c")),
        "volume": r.get("v") or 0, "amount": r.get("a") or 0,
        "mcap": r.get("m") or 0, "pe": r.get("pe"),
        "source": "snapshot",
    }


def _sort_slice(items, page, page_size, sort, mapping):
    """按 mapping 排序后切片（缺值沉底，无论升降序）。items 为行情行 dict。"""
    key, desc = mapping.get(sort, mapping["amount"])
    with_val = [r for r in items if r.get(key) is not None]
    no_val = [r for r in items if r.get(key) is None]
    with_val.sort(key=lambda r: float(r.get(key) or 0), reverse=desc)
    start = (int(page) - 1) * int(page_size)
    return (with_val + no_val)[start:start + int(page_size)]


# 取每只「date <= session 的最近一根」日K，并带上它的上一根收盘（算振幅用）
_ENRICH_BARS_SQL = (
    "SELECT d.symbol, d.open, d.high, d.low, d.close, d.date,"
    " (SELECT p.close FROM us_daily p WHERE p.symbol=d.symbol AND p.date<d.date"
    "  ORDER BY p.date DESC LIMIT 1) pc"
    " FROM us_daily d WHERE d.symbol IN ({ph})"
    "  AND d.date=(SELECT MAX(x.date) FROM us_daily x"
    "              WHERE x.symbol=d.symbol AND x.date<=?)"
)


# ── 总市值 / 市盈率：库内日K 没有这两项，靠新浪 gb_ 的「总股本 / EPS」现算 ──
# 只缓存股本和 EPS（不是价格）：股本变动极少，12 小时内不用重抓；
# 没抓到的代码也缓存一个空结果，免得每次翻页对它重试一遍。
_FUND_CACHE = {}          # SYM -> (shares, eps, mcap_ref, ts)
_FUND_TTL = 12 * 3600     # 抓到了：12h
_FUND_MISS_TTL = 3 * 3600  # 没抓到：3h


def _fundamentals(syms):
    """批量取 {代码: (总股本, EPS, 新浪市值, 缓存时间)}；只对过期/缺失的发请求。

    Args:
        syms (list[str]): 大写代码。

    Returns:
        dict[str, tuple[float|None, float|None, float|None, float]]
    """
    now = time.time()
    out, need = {}, []
    for s in syms:
        c = _FUND_CACHE.get(s)
        ttl = _FUND_TTL if (c and c[0]) else _FUND_MISS_TTL
        if c and now - c[3] < ttl:
            out[s] = c
        else:
            need.append(s)
    if not need:
        return out
    try:
        for r in fetch_sina_us_quotes(need, batch_size=150):
            sym = str(r.get("symbol") or "").strip().upper()
            if not sym:
                continue
            _FUND_CACHE[sym] = (r.get("shares"), r.get("eps"), r.get("mcap"), now)
            out[sym] = _FUND_CACHE[sym]
    except Exception as e:
        print(f"[us enrich fund] {e}")
    for s in need:
        if s not in out:
            _FUND_CACHE[s] = (None, None, None, now)
            out[s] = _FUND_CACHE[s]
    return out


def _enrich_page(conn, items, session=None):
    """给当前页补「名册行业」+「今开 / 最高 / 最低 / 振幅」+「总市值 / 市盈率」。

    这几样在两条收盘路径上都是缺的，靠库内已有数据 + 一次新浪批量请求补：

    - **行业**：快照短键 `i` 只有约七成有值（ETF / 基金东财不给 GICS），名册
      `us_stock_names.industry` 另有一份，两边互补 —— 谁有就用谁，已有的不覆盖。
      两边都没有的是基金类，前端按名称显示品种类型，不编行业。
    - **今开/最高/最低**：快照短键根本不存这三项，库内收盘那条 SQL 也只取了
      close/volume/amount。统一从 `us_daily` 里 `date <= session` 的最新一根 bar 补。
      只补当前页（≤100 行），实测一次约 70ms，且调用点都在 5s 缓存之后。
    - **振幅** =（最高 − 最低）÷ 上一根收盘 × 100%（有昨收才算，没有就留空）。
    - **总市值 / 市盈率**：库内日K 完全没有这两列。用新浪 `gb_` 的「总股本 / EPS」
      乘/除**当前显示价**算，保证跟价格列同一天；ETF 没有 EPS、亏损股 EPS ≤ 0，
      一律留空（前端显示 —），不编。

    Args:
        conn: sqlite 连接；为 None 时直接返回（自选兜底分支可能拿不到库）。
        items (list[dict]): 行情行，原地修改。
        session (str|None): 收盘交易日（YYYY-MM-DD）；None 表示不补价格（实时路径自己有）。
    """
    if conn is None or not items:
        return
    syms = [str(it.get("symbol") or "").strip().upper() for it in items]
    syms = [s for s in syms if s]
    if not syms:
        return

    # ① 行业：名册兜底
    ind_map = {}
    try:
        marks = ",".join("?" * len(syms))
        for r in conn.execute(
                f"SELECT symbol, industry FROM us_stock_names WHERE symbol IN ({marks})",
                tuple(syms)):
            ind_map[str(r[0] or "").strip().upper()] = r[1]
    except Exception as e:
        print(f"[us enrich names] {e}")
    for it in items:
        if it.get("industry"):
            continue
        ind = ind_map.get(str(it.get("symbol") or "").strip().upper())
        if ind and str(ind).strip() not in ("", "-"):
            it["industry"] = str(ind).strip()

    # ③ 总市值 / 市盈率（放在 ② 之前：实时路径 session=None 也会 early return）
    try:
        fund = _fundamentals(syms)
    except Exception as e:
        print(f"[us enrich fund] {e}")
        fund = {}
    for it in items:
        s = str(it.get("symbol") or "").strip().upper()
        c = fund.get(s)
        if not c:
            continue
        shares, eps, mcap_ref, _ts = c
        try:
            price = float(it.get("price") or 0)
        except (TypeError, ValueError):
            price = 0.0
        if price <= 0:
            continue
        if it.get("mcap") is None:
            m = price * float(shares) if shares else None
            # 护栏：算出来的市值跟新浪自己的市值差 2 倍以上，说明股本取错位或单位不对，
            # 直接退回新浪口径（2026-11-22 就因为股本 index 差一位算出 1 万的市值）。
            if m and mcap_ref and not (0.5 <= m / float(mcap_ref) <= 2.0):
                print(f"[us enrich fund] {s} 股本口径异常，退回新浪市值")
                m = float(mcap_ref)
            if not m and mcap_ref:
                m = float(mcap_ref)
            if m:
                it["mcap"] = round(m, 0)
        # eps <= 0（亏损/无数据）不给 PE，免得冒出个负市盈率
        if it.get("pe") is None and eps and float(eps) > 0:
            it["pe"] = round(price / float(eps), 2)

    # ② 今开 / 最高 / 最低 / 振幅
    if not session:
        return
    bars = {}
    try:
        sql = _ENRICH_BARS_SQL.format(ph=",".join("?" * len(syms)))
        for r in conn.execute(sql, tuple(syms) + (session,)):
            bars[str(r[0] or "").strip().upper()] = r
    except Exception as e:
        print(f"[us enrich bars] {e}")
        return
    for it in items:
        b = bars.get(str(it.get("symbol") or "").strip().upper())
        if not b:
            continue
        o, hi, lo, day, pc = b[1], b[2], b[3], b[5], b[6]
        if it.get("open") is None:
            it["open"] = o
        if it.get("high") is None:
            it["high"] = hi
        if it.get("low") is None:
            it["low"] = lo
        if it.get("prev_close") is None and pc:
            it["prev_close"] = pc
        if it.get("amplitude") is None and hi and lo and pc and float(pc) > 0:
            it["amplitude"] = round((float(hi) - float(lo)) / float(pc) * 100, 2)
        if not it.get("bar_date"):
            it["bar_date"] = day



def _snap_page(page=1, page_size=100, sort="amount"):
    """从落盘快照切一页（纯内存排序，零网络请求）。返回 (items, total)。"""
    raw, _meta = _snapshot_cached()
    rows = [r for r in raw if r.get("s")]
    if not rows:
        return [], 0
    out = _sort_slice([_snap_to_item(r) for r in rows], page, page_size, sort, _SNAP_SORT_KEYS)
    return out, len(rows)


def _snapshot_page_enriched(conn, page, page_size, sort):
    """全市场榜单：收盘快照/库内收盘会话优先（零网络），东财兜底。

    判定口径（2026-11-21 老大要求「非交易日直接展示收盘数据」）：
    - 美东未开盘（含周末/盘前/盘后）→ 最快路径取现成收盘数据，一个网络
      请求都不发；
    - 盘中 → 仍走东财实时（收盘快照不能当盘中价）；
    - 东财失败 → 回落收盘数据（哪怕过期，也比空表强）。

    收盘数据两个来源，按「完整性优先、同完整性取日期新」挑：
    - 落盘快照 us_snapshot_last.json（有行业/市值/PE，但可能只抓了个开头）；
    - 库内 us_daily 最近一个像样的交易日（只12,897 只全量，但没市值/PE）。
    实测：2026-11-20 快照只有 100 行残片，而库里 11-19 有 12,897 行，
    所以不能只看快照，否则「全市场」只剩 100 只。

    Returns:
        (items, total, meta)；meta={source:"snapshot"|"db_session"|"live"|"none",
        session, snap_ts, snap_stale, snap_partial, session_lag, db_stale}
    """
    latest = latest_completed_session()
    raw, smeta = _snapshot_cached()
    snap_n = len([r for r in raw if r.get("s")])
    db_date, db_n = (_db_session_info(conn) if conn is not None else (None, 0))

    def _meta(src, session, **kw):
        m = {"source": src, "session": session,
             "snap_ts": int(smeta.get("ts") or 0),
             "snap_stale": bool(smeta.get("stale")),
             "snap_partial": bool(snap_n) and snap_n < SNAP_FULL_MIN,
             "session_lag": bool(session and session != latest),
             "db_stale": bool(db_date and db_date != latest)}
        m.update(kw)
        return m

    def _from_snap():
        items, total = _snap_page(page, page_size, sort)
        if not items:
            return None
        try:
            enrich_signals(conn, items)
        except Exception as e:
            print(f"[us snapshot enrich] {e}")
        # 快照不存 open/high/low，行业也只有七成 → 用库内名册 + 日K 补当前页
        _enrich_page(conn, items, smeta.get("session"))
        return items, total, _meta("snapshot", smeta.get("session"))

    def _from_db():
        if not db_date:
            return None
        items, total = _db_session_page(conn, db_date, page, page_size, sort)
        if not items:
            return None
        try:
            enrich_signals(conn, items)
        except Exception as e:
            print(f"[us db session enrich] {e}")
        _enrich_page(conn, items, db_date)
        return items, total, _meta("db_session", db_date,
                                   snap_partial=db_n < SNAP_FULL_MIN)

    def _closed_best():
        """收盘数据择优：都算「完整」时取日期新的，否则取行数多的。"""
        snap_full = snap_n >= SNAP_FULL_MIN
        db_full = db_n >= SNAP_FULL_MIN
        if snap_full and not db_full:
            return _from_snap() or _from_db()
        if db_full and not snap_full:
            return _from_db() or _from_snap()
        if snap_full and db_full:
            newer_snap = str(smeta.get("session") or "") >= str(db_date or "")
            return (_from_snap() if newer_snap else _from_db()) or _from_snap() or _from_db()
        # 两个都不完整 → 行数多的那个
        return (_from_snap() if snap_n >= db_n else _from_db()) \
            or _from_snap() or _from_db()

    if not us_market_open():
        got = _closed_best()
        if got:
            return got

    items, total = fetch_us_page(page, page_size, sort=sort)
    if items:
        enrich_signals(conn, items)
        _enrich_page(conn, items, None)      # 实时路径自带 OHLC，这里只补行业
        return items, total, {"source": "live", "session": today_et(),
                              "snap_partial": False, "session_lag": False,
                              "snap_stale": False, "snap_ts": 0, "db_stale": False}

    got = _closed_best()        # 东财挂了 → 收盘数据兜底
    if got:
        return got
    return [], 0, _meta("none", None)


_DB_SESSION_MEMO = {"at": 0.0, "date": None, "count": 0}
DB_SESSION_MIN = 2000       # 少于这个数的交易日视为同步残片，不拿来当收盘数据
_DB_TABLE_MEMO = {"date": None, "at": 0.0, "items": None}


def _db_session_info(conn):
    """库内最近一个「像样完整」的收盘交易日 (date, row_count)。

    用行数门槛滤掉同步中断留下的残片日（如只有 700 只的 11-18）。60s 进程内
    缓存，避免每个请求都扫一遍 us_daily。
    """
    now = time.time()
    if _DB_SESSION_MEMO["at"] and now - _DB_SESSION_MEMO["at"] < 60:
        return _DB_SESSION_MEMO["date"], _DB_SESSION_MEMO["count"]
    date, count = None, 0
    try:
        row = conn.execute(
            "SELECT date, COUNT(*) FROM us_daily GROUP BY date "
            f"HAVING COUNT(*) >= {DB_SESSION_MIN} ORDER BY date DESC LIMIT 1").fetchone()
        if row:
            date, count = str(row[0]), int(row[1])
    except Exception as e:
        print(f"[us db session] {e}")
    _DB_SESSION_MEMO.update({"at": now, "date": date, "count": count})
    return date, count


# 排序键 → 行情行字段（库内没有市值/PE，这两个键退化成成交额）
_DB_SORT_KEYS = {
    "amount": ("amount", True), "volume": ("volume", True),
    "chg_desc": ("change_pct", True), "chg_asc": ("change_pct", False),
    "price": ("price", True), "mcap": ("amount", True), "pe": ("amount", True),
}


def _db_session_table(conn, date):
    """某交易日全量行情行（含按前一根 bar 算的涨跌幅），进程内缓存 5 分钟。

    12,897 行的逐行「上一根 close」相关子查询约 100~300ms，每次翻页重算太浪费；
    收盘数据当天不会再变，一次建好后面全是内存切片。
    """
    now = time.time()
    if (_DB_TABLE_MEMO["date"] == date and _DB_TABLE_MEMO["items"] is not None
            and now - _DB_TABLE_MEMO["at"] < 300):
        return _DB_TABLE_MEMO["items"]
    sql = (
        "WITH t AS ("
        " SELECT d.symbol sym, d.close c, d.volume v, d.amount a,"
        "  (SELECT p.close FROM us_daily p WHERE p.symbol=d.symbol AND p.date<d.date"
        "   ORDER BY p.date DESC LIMIT 1) pc"
        " FROM us_daily d WHERE d.date=? AND d.close > 0) "
        "SELECT t.sym, n.name, n.industry, t.c, t.v, t.a, t.pc,"
        " CASE WHEN t.pc > 0 THEN (t.c / t.pc - 1) * 100 END AS pct "
        "FROM t LEFT JOIN us_stock_names n ON n.symbol=t.sym"
    )
    items = []
    try:
        for r in conn.execute(sql, (date,)):
            pct = r[7]
            items.append({
                "symbol": r[0], "market_id": 0, "name": r[1] or r[0],
                "industry": r[2] or None, "price": r[3],
                "change_pct": round(float(pct), 2) if pct is not None else None,
                "change_amt": (_chg_amt(r[3], pct) if pct is not None else None),
                "volume": r[4] or 0, "amount": r[5] or 0,
                "mcap": None, "pe": None, "source": "db_session",
            })
    except Exception as e:
        print(f"[us db session table] {e}")
        return []
    _DB_TABLE_MEMO.update({"date": date, "at": now, "items": items})
    return items


def _db_session_page(conn, date, page=1, page_size=100, sort="amount"):
    """把库内某交易日切一页行情。返回 (items, total)。"""
    items = _db_session_table(conn, date)
    if not items:
        return [], 0
    return _sort_slice(items, page, page_size, sort, _DB_SORT_KEYS), len(items)


def get_quotes(get_db, scope="watchlist", page=1, page_size=100, sort="amount"):
    """美股行情聚合（5s 缓存，接口故障保留最多 1 天旧数据）。

    scope=all → 全市场榜单分页（sort 见 US_SORT_FIELDS）：美东非盘中直接读
    落盘快照（零网络），盘中/无快照才打东财 clist；
    scope=watchlist → 自选股（新浪 gb_ 批量 + 东财单只补漏）。

    自选为空时回退「全市场成交额榜第一页」当默认展示（替代旧版固定十只
    大票的展示口径），响应里用 watchlist_empty=True 标记。

    Returns:
        dict | None: {items, total, page, page_size, scope, source, session,
                      snap_partial, session_lag}；完全失败返回 None。
    """
    try:
        page = max(1, int(page or 1))
        page_size = min(max(1, int(page_size or 100)), 100)
    except Exception:
        page, page_size = 1, 100
    if sort not in US_SORT_FIELDS:
        sort = "amount"
    cache_key = f"us_quotes_{scope}_{page}_{page_size}_{sort}"
    # stale_ttl 拉长到 1 天：跨夜/周末不该因为东财抖一下就把表清空
    cached, is_stale = ds.cache_get(cache_key, ttl=5, stale_ttl=86400)
    if not is_stale and cached is not None:
        return cached
    stale = cached

    conn = None
    try:
        if scope == "watchlist":
            conn = get_db()
            rows = conn.execute(
                "SELECT symbol FROM watchlist WHERE market='美股' AND enabled=1 ORDER BY symbol"
            ).fetchall()
            symbols = [str(r[0]).strip().upper() for r in rows if r and r[0]]
            if not symbols:
                items, total, meta = _snapshot_page_enriched(conn, 1, page_size, sort)
                if not items:
                    return stale
                wrapped = {"items": items, "total": total, "page": 1,
                           "page_size": page_size, "scope": "watchlist",
                           "watchlist_empty": True}
                wrapped.update(meta)
                ds.cache_set(cache_key, wrapped)
                return wrapped
            quotes = fetch_sina_us_quotes(symbols)
            got = {q.get("symbol") for q in quotes}
            # 新浪漏解析的（冷门票/特殊代码）用东财单只补，最多 20 只防抖
            for sym in [s for s in symbols if s not in got][:20]:
                mid = _resolve_market_id(conn, sym)
                if not mid:
                    continue
                q = fetch_us_quote_em(sym, mid)
                if q:
                    q["source"] = "eastmoney"
                    quotes.append(q)
            # 新浪 gb_ 行情不含行业 → 从名册补（前端「行业」列不能永远挂 —）
            try:
                marks = ",".join("?" * len(symbols))
                ind_map = {r[0]: r[1] for r in conn.execute(
                    f"SELECT symbol, industry FROM us_stock_names WHERE symbol IN ({marks})",
                    tuple(symbols)).fetchall()}
            except Exception:
                ind_map = {}
            for q in quotes:
                q.setdefault("industry", None)
                if not q.get("industry"):
                    q["industry"] = ind_map.get(q.get("symbol")) or None
            enrich_signals(conn, quotes)
            wrapped = {"items": quotes, "total": len(symbols), "page": 1,
                       "page_size": page_size, "scope": "watchlist"}
            ds.cache_set(cache_key, wrapped)
            return wrapped

        conn = open_db()
        items, total, meta = _snapshot_page_enriched(conn, page, page_size, sort)
        if not items:
            return stale
        wrapped = {"items": items, "total": total, "page": page,
                   "page_size": page_size, "scope": "all"}
        wrapped.update(meta)
        ds.cache_set(cache_key, wrapped)
        return wrapped
    except Exception as e:
        print(f"[us quotes] {e}")
        return stale
    finally:
        if conn is not None:
            try:
                conn.close()
            except Exception:
                pass


def db_stats(conn):
    """库内概况：名册只数 / 日K行数 / 日期范围 / 最新一天覆盖只数。

    行数 COUNT(*) 在百万级表上约几百 ms，调用方（路由）需自行缓存。
    """
    stats = {"symbols": 0, "bars": 0, "first_date": None, "last_date": None,
             "syms_last_date": 0}
    try:
        stats["symbols"] = conn.execute("SELECT COUNT(*) FROM us_stock_names").fetchone()[0]
        stats["bars"] = conn.execute("SELECT COUNT(*) FROM us_daily").fetchone()[0]
        row = conn.execute("SELECT MIN(date), MAX(date) FROM us_daily").fetchone()
        if row:
            stats["first_date"], stats["last_date"] = row[0], row[1]
        if stats["last_date"]:
            stats["syms_last_date"] = conn.execute(
                "SELECT COUNT(*) FROM us_daily WHERE date=?", (stats["last_date"],)).fetchone()[0]
    except Exception:
        pass
    return stats


# ── 快照落盘 + 板块聚合 + 明日推荐（2026-11-20，美股 tab 对齐 A股）────────────
_SNAP_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)),
                          "..", "data", "us_snapshot_last.json")


def save_snapshot(items, session=None):
    """全市场快照落盘（板块聚合/气泡/推荐的离线数据源，断源时兜底）。

    只留聚合用得到的字段，13891 只压缩后 ~1.2MB。空列表绝不覆盖旧文件
    （与 A股 sector_hot_last.json 同一条铁律）。
    """
    if not items:
        return False
    rows = [{
        "s": it.get("symbol"), "n": it.get("name") or "",
        "i": it.get("industry"), "p": it.get("price"), "c": it.get("change_pct"),
        "v": it.get("volume") or 0, "a": it.get("amount") or 0,
        "m": it.get("mcap") or 0, "pe": it.get("pe"),
        "mid": int(it.get("market_id") or 0),
    } for it in items if it.get("symbol")]
    payload = {"ts": int(time.time()), "session": session or today_et(),
               "total": len(rows), "items": rows}
    try:
        tmp = _SNAP_PATH + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(payload, f, ensure_ascii=False, separators=(",", ":"))
        os.replace(tmp, _SNAP_PATH)
        return True
    except Exception as e:
        print(f"[us snapshot] 落盘失败: {e}")
        return False


def load_snapshot():
    """读快照。返回 (items, meta)；meta 含 ts/session/stale(超过 36h 视为旧)。"""
    try:
        with open(_SNAP_PATH, "r", encoding="utf-8") as f:
            payload = json.load(f) or {}
    except Exception:
        return [], {"ts": 0, "session": None, "stale": True, "total": 0}
    items = payload.get("items") or []
    meta = {"ts": int(payload.get("ts") or 0),
            "session": payload.get("session"),
            "total": int(payload.get("total") or len(items))}
    meta["stale"] = not items or (time.time() - meta["ts"] > 36 * 3600)
    return items, meta


def panel_rows():
    """板块/推荐/气泡三个面板共用的「收盘行集」（短键，与落盘快照同构）。

    2026-11-21：原来三个面板只读 us_snapshot_last.json，而该文件可能只是个
    100 行残片（东财断流），结果「热门板块」直接空表。这里做成两段：
    快照够全（≥SNAP_FULL_MIN）就用快照（带市值/PE），否则回落库内最近一个
    完整交易日（12,897 行，行业来自名册，市值/PE 为 None）。

    Returns:
        (items, meta)；meta 额外带 source="snapshot"|"db_session" 供前端标注。
    """
    raw, smeta = _snapshot_cached()
    if len([r for r in raw if r.get("s")]) >= SNAP_FULL_MIN:
        smeta = dict(smeta)
        smeta["source"] = "snapshot"
        return raw, smeta
    conn = None
    try:
        conn = open_db()
        date, n = _db_session_info(conn)
        if not date or n < DB_SESSION_MIN:
            smeta = dict(smeta)
            smeta["source"] = "snapshot"
            return raw, smeta
        rows = [{"s": it["symbol"], "n": it["name"], "i": it["industry"],
                 "p": it["price"], "c": it["change_pct"], "v": it["volume"],
                 "a": it["amount"], "m": it.get("mcap") or 0,
                 "pe": it.get("pe"), "mid": 0}
                for it in _db_session_table(conn, date)]
    except Exception as e:
        print(f"[us panel rows] {e}")
        smeta = dict(smeta)
        smeta["source"] = "snapshot"
        return raw, smeta
    finally:
        if conn is not None:
            try:
                conn.close()
            except Exception:
                pass
    return rows, {"ts": int(time.time()), "session": date, "total": len(rows),
                  "stale": False, "source": "db_session"}


def _sector_heat(vals):
    """板块热度 0~100：成交额占比 45% + 上涨占比 35% + 涨跌幅归一 20%。"""
    tmax = max((v["turnover"] for v in vals), default=0.0) or 1.0
    pcts = [v["pct"] for v in vals if v["pct"] is not None]
    pmin, pmax = (min(pcts), max(pcts)) if pcts else (0.0, 1.0)
    span = (pmax - pmin) or 1.0
    for v in vals:
        u, d = v["up"], v["down"]
        up_ratio = u / (u + d) if (u + d) else 0.5
        pn = ((v["pct"] if v["pct"] is not None else pmin) - pmin) / span
        v["heat"] = round(100 * (0.45 * (v["turnover"] / tmax) + 0.35 * up_ratio + 0.20 * pn), 1)
    return vals


def sector_aggregate(min_count=3, leader_min_amount=5e7):
    """按行业聚合热门板块（快照数据，市值加权涨跌幅）。

    🔴 领涨股必须加流动性门槛：全市场涨幅第一常年是几分钱的权证/壳股（+1600%），
    拿它当「金融板块领涨股」毫无意义。所以领涨只在当日成交额 ≥ 5000 万美元的
    成分里挑；一个板块全都没量时才退回全量最大值。

    返回 {sectors:[{name,count,pct,up,down,turnover,mcap,leader_symbol,
                     leader_name,leader_pct,heat}], meta}。
    """
    items, meta = panel_rows()
    groups = {}
    for it in items:
        ind = it.get("i")
        if not ind:
            continue
        g = groups.setdefault(ind, {"count": 0, "up": 0, "down": 0, "flat": 0,
                                    "turnover": 0.0, "mcap_w": 0.0, "pct_w": 0.0,
                                    "pct_sum": 0.0, "pct_n": 0,
                                    "leader": None, "leader_any": None})
        c = it.get("c")
        g["count"] += 1
        g["turnover"] += it.get("a") or 0.0
        if c is not None:
            if c > 0:
                g["up"] += 1
            elif c < 0:
                g["down"] += 1
            else:
                g["flat"] += 1
            g["pct_sum"] += c
            g["pct_n"] += 1
            m = it.get("m") or 0
            if m > 0:
                g["pct_w"] += c * m
                g["mcap_w"] += m
            cand = {"s": it.get("s"), "n": it.get("n"), "c": c}
            if g["leader_any"] is None or (g["leader_any"].get("c") or -1e9) < c:
                g["leader_any"] = cand
            if (it.get("a") or 0) >= leader_min_amount:
                if g["leader"] is None or (g["leader"].get("c") or -1e9) < c:
                    g["leader"] = cand
    sectors = []
    for name, g in groups.items():
        if g["count"] < min_count:
            continue
        # 有市值就市值加权；库内行没有市值（m=0）→ 退化成等权平均，
        # 否则 pct 恒 None，板块表整列「—」还排不出名次。
        pct = (g["pct_w"] / g["mcap_w"]) if g["mcap_w"] > 0 else (
            g["pct_sum"] / g["pct_n"] if g["pct_n"] else None)
        ld = g["leader"] or g["leader_any"] or {}
        sectors.append({
            "name": name, "count": g["count"],
            "pct": round(pct, 2) if pct is not None else None,
            "up": g["up"], "down": g["down"],
            "turnover": round(g["turnover"], 0),
            "leader_symbol": ld.get("s"),
            "leader_name": ld.get("n"),
            "leader_pct": ld.get("c"),
        })
    sectors.sort(key=lambda s: (s["pct"] if s["pct"] is not None else -1e9), reverse=True)
    for i, s in enumerate(sectors, 1):
        s["rank"] = i
    _sector_heat(sectors)
    return {"sectors": sectors, "meta": meta}


def sector_constituents(industry, limit=200):
    """某行业全部成分股（按当日涨跌幅降序，来自快照/库内收盘）。"""
    items, meta = panel_rows()
    rows = [it for it in items if it.get("i") == industry and it.get("p")]
    rows.sort(key=lambda x: (x.get("c") if x.get("c") is not None else -1e9), reverse=True)
    out = [{"symbol": it.get("s"), "name": it.get("n"), "price": it.get("p"),
            "change_pct": it.get("c"), "volume": it.get("v"), "amount": it.get("a"),
            "mcap": it.get("m"), "pe": it.get("pe")}
           for it in rows[:max(1, min(int(limit or 200), 1000))]]
    return {"industry": industry, "items": out, "total": len(rows), "meta": meta}


# 明日推荐因子权重（有依据的最小集合，全部来自库内日K + 快照，不引入外部接口）
_REC_WEIGHTS = {
    "动量20日": 0.30,     # 中期动量：学术/实证上美股最稳健的横截面因子
    "动量60日": 0.20,     # 更长周期趋势确认
    "RSI位置": 0.15,     # 50~70 强而不超买
    "低波动": 0.15,     # 波动率越低得分越高（质量因子代理）
    "流动性": 0.10,     # 当日成交额（对数）——小票可交易性差
    "今日涨幅": 0.10,     # 当日价格动量延续
}


def _pctile_score(values, higher_better=True):
    """百分位归一到 0~100；None 值给 50（中性），不拉也不托。"""
    idx = {}
    for i, v in enumerate(sorted(values)):
        idx[v] = i
    n = max(len(values) - 1, 1)
    out = {}
    for k, v in idx.items():
        p = v / n * 100.0
        out[k] = round(p if higher_better else 100.0 - p, 1)
    return out


def daily_recommend(conn, top=20, min_amount=5e6):
    """美股明日推荐：快照定池（流动性门槛）→ 库内日K算因子 → 百分位加权打分。

    与动量预测（ML）互补：这条是透明规则打分，每个分都能追溯到因子值。
    """
    items, meta = panel_rows()
    # 必须带行业：ETF / 权证 / 优先股在 clist 里 f100 为空，它们不该进「明日推荐」——
    # 三倍做空 ETF 出现在个股推荐里毫无意义（实测 SOXS/SQQQ 就是这么混进来的）。
    pool = [it for it in items
            if (it.get("a") or 0) >= min_amount and it.get("p") and it.get("i")]
    pool.sort(key=lambda x: x.get("a") or 0, reverse=True)
    pool = pool[:1500]                       # 日K窗口查询控制在可接受规模
    symbols = [it["s"] for it in pool]
    closes_map = {}
    for i in range(0, len(symbols), 500):
        closes_map.update(load_last_closes(conn, symbols[i:i + 500], n=80))

    recs = []
    for it in pool:
        closes = closes_map.get(it["s"]) or []
        if len(closes) < 25:
            continue
        c0 = closes[-1]
        def _ret(n):
            return (c0 / closes[-1 - n] - 1) * 100 if len(closes) > n and closes[-1 - n] else None
        mom20 = _ret(20)
        mom60 = _ret(60)
        # 20日日收益率标准差（年化不必要，横截面相对值即可）
        rets = [(closes[j] / closes[j - 1] - 1) for j in range(len(closes) - 20, len(closes))
                if closes[j - 1]]
        vola = (sum((r - sum(rets) / len(rets)) ** 2 for r in rets) / len(rets)) ** 0.5 * 100 \
            if len(rets) >= 10 else None
        try:
            rsi = ds.calc_rsi(closes) if len(closes) >= 20 else None
        except Exception:
            rsi = None
        recs.append({
            "symbol": it["s"], "name": it["n"], "price": it.get("p"),
            "change_pct": it.get("c"), "amount": it.get("a") or 0, "industry": it.get("i"),
            "mom20": mom20, "mom60": mom60, "vola": vola, "rsi": rsi,
        })

    # RSI 打分单独算（理想区间 55~70，峰在 62，两侧衰减）——不走百分位
    def _rsi_score(v):
        if v is None:
            return 50.0
        return round(max(0.0, 100.0 - abs(v - 62.0) * 2.2), 1)

    sc = {}
    sc["mom20"] = _pctile_score([r["mom20"] for r in recs if r["mom20"] is not None])
    sc["mom60"] = _pctile_score([r["mom60"] for r in recs if r["mom60"] is not None])
    sc["vola"] = _pctile_score([r["vola"] for r in recs if r["vola"] is not None],
                               higher_better=False)
    sc["liq"] = _pctile_score([r["amount"] for r in recs])
    for r in recs:
        # _pctile_score 的键是因子值本身（同值平手共分），None 给中性 50
        f = {}
        f["动量20日"] = sc["mom20"].get(r["mom20"], 50.0) if r["mom20"] is not None else 50.0
        f["动量60日"] = sc["mom60"].get(r["mom60"], 50.0) if r["mom60"] is not None else 50.0
        f["RSI位置"] = _rsi_score(r["rsi"])
        f["低波动"] = sc["vola"].get(r["vola"], 50.0) if r["vola"] is not None else 50.0
        f["流动性"] = sc["liq"].get(r["amount"], 50.0)
        f["今日涨幅"] = 50.0
        # 今日涨幅按相对位置给分（快照涨跌幅 -11~+142 极端值多，用分段不用百分位）
        c = r["change_pct"]
        if c is not None:
            f["今日涨幅"] = round(max(0.0, min(100.0, 50.0 + c * 4.0)), 1)
        score = sum(_REC_WEIGHTS[k] * f[k] for k in _REC_WEIGHTS)
        r["factors"] = {k: round(f[k], 1) for k in _REC_WEIGHTS}
        r["score"] = round(score, 1)
    recs.sort(key=lambda x: x["score"], reverse=True)
    for i, r in enumerate(recs[:max(1, min(int(top or 20), 100))], 1):
        r["rank"] = i
    from datetime import timedelta as _td
    pred = (datetime.strptime(today_et(), "%Y-%m-%d") + _td(days=1)).strftime("%Y-%m-%d")
    return {"date": today_et(), "predicted_for": pred, "universe": len(recs),
            "weights": _REC_WEIGHTS, "snapshot": meta,
            "items": recs[:max(1, min(int(top or 20), 100))]}
