# -*- coding: utf-8 -*-
"""美股动量预测引擎（特征 → 训练 → 榜单生成 → 命中率验证）。

口径（思路对齐 A 股 limit_up_predictor，但美股没有涨跌停）：
    标签 = 「T 日收盘后，未来 HORIZON(5) 根日K内盘中最高价触及 +5%」。
    对标 A 股「摸板」命中口径：盘中触及即算命中，不要求收盘站稳。

为什么不用交易历表：
    美股没有本地交易日历，而 us_daily 本身就是逐日拉取的交易序列——前向窗口
    直接取「该股票的后续 5 根 bar」，天然跳过停牌与节假日；验证批次是否可算
    只看「库里有没有 5 个更晚的日期」。

模型与缓存：
    LightGBM 二分类（无 lightgbm 退 sklearn HistGBDT；两者都缺、或样本过少
    时退规则打分 mode="rule"）。模型不落盘：按（数据最新日 + 训练窗口）在
    进程内缓存，数据更新后首次生成自动重训。与 A 股预测器同款策略。

表（与行情管线同库 stock_wealth.db）：
    us_predictions    每批预测明细（hit=-1 表示未验证；重生成不覆盖验证结果）
    us_predict_stats  每批命中率汇总（verified=1 后不再重算）

对外主函数：
    ensure_tables / get_engine / generate_prediction / verify_pending /
    get_latest / get_history / get_stats / model_info
"""
import json
import threading
from datetime import datetime

import numpy as np

try:
    import lightgbm as _lgb
    HAS_LGBM = True
except Exception:
    _lgb = None
    HAS_LGBM = False

try:
    from sklearn.ensemble import HistGradientBoostingClassifier as _HistGBDT
    from sklearn.metrics import roc_auc_score as _roc_auc
    HAS_SKLEARN = True
except Exception:
    _HistGBDT = None
    _roc_auc = None
    HAS_SKLEARN = False

HORIZON = 5            # 前向窗口（交易日）
TOUCH_THR = 0.05       # 命中阈值：盘中触及 +5%
WARMUP = 64            # 特征预热（r63 需要 64 根 bar）
PRED_MIN_BARS = 66     # 参与预测的最少 bar 数
TRAIN_MIN_BARS = 90    # 参与训练的最少 bar 数
TRAIN_DAYS = 220       # 每只股票参与训练的最多日期数
TRAIN_MAX_SYMBOLS = 4000   # 训练标的数上限（取最新日成交额活跃股）
PRED_UNIVERSE = 3000       # 预测标的数上限（自选股额外并入）
TOP_N_DEFAULT = 30
MIN_TRAIN_SAMPLES = 4000   # 样本少于此走规则降级
VALID_DAYS = 12            # 末尾若干交易日做 holdout 评估 AUC

FEATURE_KEYS = [
    "r1", "r5", "r20", "r63",        # 动量（1/5/20/63 日收益）
    "rsi14", "ma20_gap", "ma50_gap",  # 强弱与均线偏离
    "dist_h20", "dist_h60", "pos20",  # 距 20/60 日高点、区间位置
    "vol_ratio", "atr14_pct", "std20", "log_amt20",  # 量能/波动/流动性
]

_ENGINE = {"key": None, "engine": None}
_ENGINE_LOCK = threading.Lock()


def ensure_tables(conn):
    c = conn.cursor()
    c.execute('''CREATE TABLE IF NOT EXISTS us_predictions (
        predict_date TEXT NOT NULL,
        symbol TEXT NOT NULL,
        name TEXT DEFAULT '',
        rank INTEGER,
        prob REAL,
        close REAL,
        model TEXT,
        features_json TEXT,
        max_ret REAL,
        close_ret REAL,
        hit INTEGER DEFAULT -1,
        verified_at TEXT,
        PRIMARY KEY (predict_date, symbol)
    )''')
    c.execute("CREATE INDEX IF NOT EXISTS idx_us_pred_date ON us_predictions(predict_date)")
    c.execute('''CREATE TABLE IF NOT EXISTS us_predict_stats (
        predict_date TEXT PRIMARY KEY,
        n_predicted INTEGER DEFAULT 0,
        n_hit INTEGER DEFAULT 0,
        hit_rate REAL,
        n_hit_top10 INTEGER DEFAULT 0,
        hit_rate_top10 REAL,
        avg_max_ret REAL,
        avg_close_ret REAL,
        model TEXT,
        train_n INTEGER DEFAULT 0,
        auc REAL,
        verified INTEGER DEFAULT 0,
        created_at TEXT,
        verified_at TEXT
    )''')
    conn.commit()


# ── 向量化特征 ──────────────────────────────────────────────────────────────
def _roll_mean(x, w):
    x = np.asarray(x, dtype=np.float64)
    out = np.full(x.shape, np.nan)
    if len(x) < w:
        return out
    cs = np.concatenate(([0.0], np.cumsum(x)))
    out[w - 1:] = (cs[w:] - cs[:-w]) / w
    return out


def _roll_max(x, w):
    x = np.asarray(x, dtype=np.float64)
    out = np.full(x.shape, np.nan)
    if len(x) < w:
        return out
    from numpy.lib.stride_tricks import sliding_window_view
    out[w - 1:] = sliding_window_view(x, w).max(axis=1)
    return out


def _roll_min(x, w):
    x = np.asarray(x, dtype=np.float64)
    out = np.full(x.shape, np.nan)
    if len(x) < w:
        return out
    from numpy.lib.stride_tricks import sliding_window_view
    out[w - 1:] = sliding_window_view(x, w).min(axis=1)
    return out


def _shift_back(x, k):
    """out[i] = x[i-k]（k 根之前；不足处 NaN）。"""
    out = np.full(x.shape, np.nan)
    if k < len(x):
        out[k:] = x[:-k]
    return out


def _feature_matrix(c, h, l, v, am):
    """按日期对齐的 14 列特征（行 = bar 序号；下标 <WARMUP 行基本为 NaN）。"""
    n = len(c)
    f = {}
    c1 = _shift_back(c, 1)
    with np.errstate(divide="ignore", invalid="ignore"):
        f["r1"] = c / c1 - 1.0
        f["r5"] = c / _shift_back(c, 5) - 1.0
        f["r20"] = c / _shift_back(c, 20) - 1.0
        f["r63"] = c / _shift_back(c, 63) - 1.0
    # RSI(14)：简单均值口径（Cutler），仅作模型特征；展示用的 RSI 走 data_service
    d = np.zeros(n)
    d[1:] = c[1:] - c[:-1]
    ag = _roll_mean(np.maximum(d, 0.0), 14)
    al = _roll_mean(np.maximum(-d, 0.0), 14)
    with np.errstate(divide="ignore", invalid="ignore"):
        rsi = 100.0 - 100.0 / (1.0 + ag / al)
    f["rsi14"] = np.where(al <= 0, 100.0, rsi)
    with np.errstate(divide="ignore", invalid="ignore"):
        f["ma20_gap"] = c / _roll_mean(c, 20) - 1.0
        f["ma50_gap"] = c / _roll_mean(c, 50) - 1.0
        h20 = _roll_max(h, 20)
        h60 = _roll_max(h, 60)
        l20 = _roll_min(l, 20)
        f["dist_h20"] = c / h20 - 1.0
        f["dist_h60"] = c / h60 - 1.0
        rng = h20 - l20
        f["pos20"] = np.where(rng > 0, (c - l20) / rng, 0.5)
        v5 = _roll_mean(v, 5)
        v20 = _roll_mean(v, 20)
        f["vol_ratio"] = np.where(v20 > 0, np.where(v5 > 0, v5 / v20, 1.0), 1.0)
        tr = np.maximum(h - l, np.maximum(np.abs(h - c1), np.abs(l - c1)))
        tr = np.where(np.isnan(tr), h - l, tr)
        f["atr14_pct"] = _roll_mean(tr, 14) / c
        r1c = np.where(np.isnan(f["r1"]), 0.0, f["r1"])
        m1 = _roll_mean(r1c, 20)
        m2 = _roll_mean(r1c * r1c, 20)
        f["std20"] = np.sqrt(np.maximum(m2 - m1 * m1, 0.0))
        f["log_amt20"] = np.log1p(np.maximum(_roll_mean(am, 20), 0.0))
    return f


def _feature_rows(f, idxs):
    return np.column_stack([f[k][idxs] for k in FEATURE_KEYS])


def _fwd_max_high(h, k=HORIZON):
    """out[i] = max(h[i+1..i+k])；末尾 k 行 NaN。"""
    out = np.full(h.shape, -np.inf)
    for j in range(1, k + 1):
        if j < len(h):
            out[:-j] = np.maximum(out[:-j], h[j:])
    out[np.isinf(out)] = np.nan
    return out


def _rule_score(feats):
    """规则打分（0~1）：中期动量 + 区间位置 + 量价，无 ML 时兜底。"""
    def s(key, lo, hi):
        v = feats.get(key)
        if v is None or not np.isfinite(v):
            return 0.5
        return float(np.clip((v - lo) / (hi - lo), 0.0, 1.0))
    score = (0.30 * s("r20", -0.10, 0.30) + 0.25 * s("r5", -0.05, 0.15)
             + 0.15 * s("r63", -0.15, 0.60) + 0.15 * s("pos20", 0.2, 1.0)
             + 0.15 * s("rsi14", 40.0, 75.0))
    return round(float(np.clip(score, 0.0, 1.0)), 4)


# ── 数据装载 ────────────────────────────────────────────────────────────────
def _liquid_symbols(conn, n, date=None):
    """最新交易日成交额（缺失时成交量）排名前 n 的标的。"""
    if date is None:
        row = conn.execute("SELECT MAX(date) FROM us_daily").fetchone()
        date = row[0] if row else None
    if not date:
        return []
    out, seen = [], set()
    for sql in (
        "SELECT symbol FROM us_daily WHERE date=? AND amount>0 ORDER BY amount DESC LIMIT ?",
        "SELECT symbol FROM us_daily WHERE date=? AND volume>0 ORDER BY volume DESC LIMIT ?",
    ):
        for (sym,) in conn.execute(sql, (date, int(n))):
            if sym not in seen:
                seen.add(sym)
                out.append(sym)
                if len(out) >= n:
                    return out
    return out


def _load_bars(conn, symbols, chunk=400, progress_cb=None):
    """批量读日K。返回 {symbol: (dates, ndarray[open,close,high,low,volume,amount])}。

    一次 IN 查询数百只（按 symbol,date 排序），close<=0 的脏行整行剔除。
    """
    out = {}
    total = len(symbols)
    for i0 in range(0, total, chunk):
        part = symbols[i0:i0 + chunk]
        marks = ",".join("?" * len(part))
        rows = conn.execute(
            "SELECT symbol, date, open, close, high, low, volume, amount FROM us_daily "
            "WHERE symbol IN (%s) ORDER BY symbol, date" % marks, part).fetchall()
        buf = {}
        for r in rows:
            buf.setdefault(r[0], []).append((r[1], r[2:]))
        for sym, rr in buf.items():
            dates = [x[0] for x in rr]
            arr = np.asarray([x[1] for x in rr], dtype=np.float64)
            ok = np.isfinite(arr[:, 1]) & (arr[:, 1] > 0)
            out[sym] = ([d for d, keep in zip(dates, ok) if keep], arr[ok])
        if progress_cb:
            progress_cb(min(i0 + chunk, total), total)
    return out


# ── 训练 ────────────────────────────────────────────────────────────────────
def _train(conn, progress_cb=None):
    def cb(p, m):
        if progress_cb:
            progress_cb(p, m)
    cb(2, "选取活跃标的…")
    syms = _liquid_symbols(conn, TRAIN_MAX_SYMBOLS)
    if not syms:
        return None
    cb(6, "加载日K（%d 只）…" % len(syms))
    bars = _load_bars(conn, syms,
                      progress_cb=lambda d, t: cb(6 + 24 * d // max(t, 1),
                                                  "加载日K %d/%d" % (d, t)))
    all_dates = [r[0] for r in conn.execute(
        "SELECT DISTINCT date FROM us_daily ORDER BY date")]
    date_idx = {d: i for i, d in enumerate(all_dates)}

    cb(32, "构建训练样本…")
    X_parts, y_parts, d_parts = [], [], []
    n_syms_used = 0
    for sym, (dates, arr) in bars.items():
        n = len(arr)
        if n < TRAIN_MIN_BARS:
            continue
        c = arr[:, 1]
        h = arr[:, 2]
        f = _feature_matrix(c, h, arr[:, 3], arr[:, 4], arr[:, 5])
        fwd = _fwd_max_high(h)
        hi = n - 1 - HORIZON           # 最后可标注行
        if hi < WARMUP:
            continue
        lo = max(WARMUP, hi - TRAIN_DAYS + 1)
        idxs = np.arange(lo, hi + 1)
        X_parts.append(_feature_rows(f, idxs).astype(np.float32))
        y_parts.append((fwd[idxs] / c[idxs] - 1.0 >= TOUCH_THR).astype(np.int8))
        d_parts.append(np.asarray([date_idx.get(d, -1) for d in
                                   [dates[i] for i in idxs]], dtype=np.int32))
        n_syms_used += 1
    if not X_parts:
        return None
    X = np.vstack(X_parts)
    y = np.concatenate(y_parts)
    di = np.concatenate(d_parts)
    n, n_pos = len(y), int(y.sum())
    if n < MIN_TRAIN_SAMPLES or n_pos < 200 or (n - n_pos) < 200:
        print("[us_predictor] 样本不足（%d 条/%d 正例），走规则模式" % (n, n_pos))
        return None

    # holdout：末尾 VALID_DAYS 个交易日（按时间切，防泄漏）
    vm = di > (len(all_dates) - VALID_DAYS)
    Xva = yva = None
    if int(vm.sum()) >= 500 and 30 <= int(y[vm].sum()) <= int(vm.sum()) - 30:
        Xtr, ytr, Xva, yva = X[~vm], y[~vm], X[vm], y[vm]
    else:
        Xtr, ytr = X, y

    cb(60, "训练模型（%d 条样本，正例 %.1f%%）…" % (n, 100.0 * n_pos / n))
    model, kind, auc = None, None, None
    if HAS_LGBM:
        model = _lgb.LGBMClassifier(
            n_estimators=400, learning_rate=0.05, num_leaves=63,
            subsample=0.8, subsample_freq=1, colsample_bytree=0.8,
            min_child_samples=60, reg_lambda=1.0, n_jobs=-1, verbose=-1)
        if Xva is not None:
            model.fit(Xtr, ytr, eval_set=[(Xva, yva)], eval_metric="auc",
                      callbacks=[_lgb.early_stopping(40, verbose=False)])
        else:
            model.fit(Xtr, ytr)
        kind = "lgbm"
    elif HAS_SKLEARN:
        model = _HistGBDT(max_iter=250, learning_rate=0.06,
                          max_leaf_nodes=31, random_state=7)
        model.fit(Xtr, ytr)
        kind = "gbdt"
    else:
        return None
    if Xva is not None and HAS_SKLEARN:
        try:
            auc = float(_roc_auc(yva, model.predict_proba(Xva)[:, 1]))
        except Exception:
            auc = None
    best_iter = getattr(model, "best_iteration_", None) or getattr(model, "n_iter_", None)

    return {
        "kind": kind, "model": model, "keys": list(FEATURE_KEYS),
        "trained_at": datetime.now().isoformat(timespec="seconds"),
        "n_train": int(len(ytr)), "n_pos": int(ytr.sum()),
        "n_valid": int(len(Xva)) if Xva is not None else 0,
        "auc": round(auc, 4) if auc is not None else None,
        "tree_iter": int(best_iter) if best_iter else None,
        "train_symbols": n_syms_used,
    }


def get_engine(conn, force=False, progress_cb=None):
    """取（必要时训练）引擎；数据前后端最新日变化时自动重训（进程内缓存）。"""
    row = conn.execute("SELECT MAX(date) FROM us_daily").fetchone()
    data_max = row[0] if row else None
    if not data_max:
        return None
    key = "%s|%d|%d" % (data_max, TRAIN_DAYS, TRAIN_MAX_SYMBOLS)
    with _ENGINE_LOCK:
        if not force and _ENGINE["key"] == key and _ENGINE["engine"] is not None:
            return _ENGINE["engine"]
    try:
        engine = _train(conn, progress_cb=progress_cb)
    except Exception as e:
        print("[us_predictor] 训练异常: %s" % e)
        engine = None
    if engine is None:
        engine = {
            "kind": "rule", "model": None, "keys": list(FEATURE_KEYS),
            "trained_at": datetime.now().isoformat(timespec="seconds"),
            "n_train": 0, "n_pos": 0, "n_valid": 0, "auc": None,
            "note": "样本不足或无 ML 库，降级规则模式",
        }
    engine["data_max"] = data_max
    with _ENGINE_LOCK:
        _ENGINE.update(key=key, engine=engine)
    return engine


# ── 生成预测 ────────────────────────────────────────────────────────────────
def generate_prediction(conn, top_n=TOP_N_DEFAULT, save=True,
                        progress_cb=None, engine=None):
    """对最新收盘交易日生成榜单（幂等：同日重复生成覆盖分值、保留验证列）。"""
    def cb(p, m):
        if progress_cb:
            progress_cb(p, m)
    row = conn.execute("SELECT MAX(date) FROM us_daily").fetchone()
    predict_date = row[0] if row else None
    if not predict_date:
        return {"ok": False, "msg": "us_daily 无数据，先执行快照同步/历史回填"}
    # 盘中同步写的是未收盘的当日 bar，不能用来预测
    try:
        from core import us_market
        done = us_market.latest_completed_session()
        if done and predict_date > done:
            return {"ok": False, "skipped": "session_open",
                    "msg": "美东 %s 交易日尚未收盘，收盘同步后再生成" % predict_date}
    except Exception:
        pass

    cb(30, "取预测标的…")
    universe = _liquid_symbols(conn, PRED_UNIVERSE, date=predict_date)
    try:
        wl = [r[0].upper() for r in conn.execute(
            "SELECT symbol FROM watchlist").fetchall() if r[0]]
        universe = list(dict.fromkeys(universe + wl))
    except Exception:
        pass
    cb(32, "加载日K（%d 只）…" % len(universe))
    bars = _load_bars(conn, universe,
                      progress_cb=lambda d, t: cb(32 + 18 * d // max(t, 1),
                                                  "加载日K %d/%d" % (d, t)))

    # 训练进度嵌进 50%~70% 区间，避免回调出来的百分比来回跳
    eng = engine or get_engine(
        conn, progress_cb=lambda p, m: cb(50 + int(p) * 20 // 100, m))
    if eng is None:
        return {"ok": False, "msg": "无法构建预测引擎（us_daily 无数据）"}

    cb(64, "计算最新特征…")
    rows, feats_list = [], []
    for sym, (dates, arr) in bars.items():
        n = len(arr)
        if n < PRED_MIN_BARS or dates[-1] != predict_date:
            continue
        c = arr[:, 1]
        f = _feature_matrix(c, arr[:, 2], arr[:, 3], arr[:, 4], arr[:, 5])
        i = n - 1
        xrow = _feature_rows(f, [i])[0]
        if np.isnan(xrow).all():
            continue
        rows.append((sym, float(c[i]), xrow))
        feats_list.append({k: (None if np.isnan(f[k][i]) else round(float(f[k][i]), 6))
                           for k in FEATURE_KEYS})
    if not rows:
        return {"ok": False,
                "msg": "无标的历史达标（≥%d 根日K），请先执行历史回填" % PRED_MIN_BARS}

    if eng["kind"] in ("lgbm", "gbdt") and eng.get("model") is not None:
        X = np.vstack([r[2] for r in rows]).astype(np.float32)
        probs = eng["model"].predict_proba(X)[:, 1]
    else:
        probs = np.asarray([_rule_score(f) for f in feats_list])

    cb(72, "排名与落库…")
    name_map = {}
    syms = [r[0] for r in rows]
    for i0 in range(0, len(syms), 500):
        part = syms[i0:i0 + 500]
        marks = ",".join("?" * len(part))
        for s, nm in conn.execute(
                "SELECT symbol, name FROM us_stock_names WHERE symbol IN (%s)" % marks,
                part):
            name_map[s] = nm
    order = np.argsort(-probs)[:max(1, int(top_n))]
    items = []
    for rk, oi in enumerate(order, 1):
        sym, close, _x = rows[oi]
        items.append({
            "rank": rk, "symbol": sym, "name": name_map.get(sym, sym),
            "prob": round(float(probs[oi]), 4), "close": round(close, 4),
            "features": feats_list[oi],
        })

    n_saved = 0
    if save and items:
        now = datetime.now().isoformat(timespec="seconds")
        # 重复生成只覆盖分值列，不清空 hit/verified_at（验证结果一旦算出就不该被抹掉）
        conn.executemany(
            "INSERT INTO us_predictions(predict_date, symbol, name, rank, prob, close,"
            " model, features_json, hit) VALUES(?,?,?,?,?,?,?,?,-1)"
            " ON CONFLICT(predict_date, symbol) DO UPDATE SET"
            " name=excluded.name, rank=excluded.rank, prob=excluded.prob,"
            " close=excluded.close, model=excluded.model, features_json=excluded.features_json",
            [(predict_date, it["symbol"], it["name"], it["rank"], it["prob"],
              it["close"], eng["kind"],
              json.dumps(it["features"], ensure_ascii=False)) for it in items])
        n_saved = len(items)
        n_total = conn.execute("SELECT COUNT(*) FROM us_predictions WHERE predict_date=?",
                               (predict_date,)).fetchone()[0]
        conn.execute(
            "INSERT INTO us_predict_stats(predict_date, n_predicted, model, train_n, auc,"
            " verified, created_at) VALUES(?,?,?,?,?,0,?)"
            " ON CONFLICT(predict_date) DO UPDATE SET n_predicted=excluded.n_predicted,"
            " model=excluded.model, train_n=excluded.train_n, auc=excluded.auc",
            (predict_date, n_total, eng["kind"], eng.get("n_train") or 0,
             eng.get("auc"), now))
        conn.commit()
    cb(100, "完成")
    return {
        "ok": True, "predict_date": predict_date, "model": eng["kind"],
        "auc": eng.get("auc"), "n_train": eng.get("n_train") or 0,
        "n_universe": len(bars), "n_scored": len(rows), "n_saved": n_saved,
        "items": items[:50],
    }


# ── 验证（命中率）────────────────────────────────────────────────────────────
def _load_forward(conn, symbols, after, until):
    """每只股票 (after, until] 窗内的 (max_high, last_close)。"""
    out = {}
    for i0 in range(0, len(symbols), 400):
        part = symbols[i0:i0 + 400]
        marks = ",".join("?" * len(part))
        rows = conn.execute(
            "SELECT symbol, high, close FROM us_daily WHERE symbol IN (%s)"
            " AND date>? AND date<=? ORDER BY symbol, date" % marks,
            part + [after, until]).fetchall()
        buf = {}
        for sym, hi, cl in rows:
            hi = float(hi) if hi else 0.0
            cl = float(cl) if cl else 0.0
            b = buf.get(sym)
            if b is None:
                buf[sym] = [hi, cl]
            else:
                if hi > b[0]:
                    b[0] = hi
                if cl > 0:
                    b[1] = cl
        for sym, v in buf.items():
            out[sym] = tuple(v)
    return out


def verify_pending(conn, limit=120, progress_cb=None):
    """对已有完整 5 根前向日K 的批次计算命中（幂等，已验证批次自动跳过）。"""
    now = datetime.now().isoformat(timespec="seconds")
    dates_all = [r[0] for r in conn.execute(
        "SELECT DISTINCT date FROM us_daily ORDER BY date")]
    pos = {d: i for i, d in enumerate(dates_all)}
    pend = [r[0] for r in conn.execute(
        "SELECT predict_date FROM us_predict_stats WHERE verified=0"
        " ORDER BY predict_date LIMIT ?", (int(limit),))]
    done, waiting = [], 0
    for pd_ in pend:
        i = pos.get(pd_)
        if i is None:
            # 预测日的数据已不存在（极端情况）：直接收尾，防永久 pending
            conn.execute("UPDATE us_predict_stats SET verified=1, verified_at=?"
                         " WHERE predict_date=?", (now, pd_))
            continue
        fwd = dates_all[i + 1:i + 1 + HORIZON]
        if len(fwd) < HORIZON:
            waiting += 1
            continue
        items = conn.execute(
            "SELECT symbol, rank, close FROM us_predictions WHERE predict_date=?",
            (pd_,)).fetchall()
        per = _load_forward(conn, [it[0] for it in items], pd_, fwd[-1])
        upd, hits, hits10, rets, crets = [], 0, 0, [], []
        for sym, rank, close0 in items:
            got = per.get(sym)
            if not got or not close0 or close0 <= 0:
                # 停牌/数据缺失：记 miss（不阻塞整批统计）
                upd.append((None, None, 0, now, pd_, sym))
                continue
            max_ret = got[0] / close0 - 1.0
            close_ret = got[1] / close0 - 1.0 if got[1] > 0 else None
            hit = 1 if max_ret >= TOUCH_THR else 0
            hits += hit
            if rank and rank <= 10:
                hits10 += hit
            rets.append(max_ret)
            if close_ret is not None:
                crets.append(close_ret)
            upd.append((max_ret, close_ret, hit, now, pd_, sym))
        conn.executemany(
            "UPDATE us_predictions SET max_ret=?, close_ret=?, hit=?, verified_at=?"
            " WHERE predict_date=? AND symbol=?", upd)
        n = len(items)
        top10_n = min(10, n)
        conn.execute(
            "UPDATE us_predict_stats SET n_hit=?, hit_rate=?, n_hit_top10=?,"
            " hit_rate_top10=?, avg_max_ret=?, avg_close_ret=?, verified=1,"
            " verified_at=? WHERE predict_date=?",
            (hits, (hits / n) if n else None, hits10,
             (hits10 / top10_n) if top10_n else None,
             float(np.mean(rets)) if rets else None,
             float(np.mean(crets)) if crets else None, now, pd_))
        done.append({"predict_date": pd_, "n": n, "hits": hits,
                     "hit_rate": round(hits / n, 4) if n else None})
    conn.commit()
    return {"verified": done, "waiting": waiting}


# ── 查询 ────────────────────────────────────────────────────────────────────
def get_latest(conn, limit=50):
    """最新一批预测（明细 + 批次汇总；未验证批次 hit 全为 -1）。"""
    batch = conn.execute(
        "SELECT predict_date, model, train_n, auc, n_predicted, n_hit, hit_rate,"
        " n_hit_top10, hit_rate_top10, avg_max_ret, avg_close_ret, verified,"
        " created_at, verified_at FROM us_predict_stats"
        " ORDER BY predict_date DESC LIMIT 1").fetchone()
    if not batch:
        return {"batch": None, "items": []}
    bkeys = ["predict_date", "model", "train_n", "auc", "n_predicted", "n_hit",
             "hit_rate", "n_hit_top10", "hit_rate_top10", "avg_max_ret",
             "avg_close_ret", "verified", "created_at", "verified_at"]
    items = []
    for r in conn.execute(
            "SELECT symbol, name, rank, prob, close, max_ret, close_ret, hit,"
            " features_json FROM us_predictions WHERE predict_date=?"
            " ORDER BY rank LIMIT ?", (batch[0], int(limit))):
        try:
            feats = json.loads(r[8]) if r[8] else None
        except Exception:
            feats = None
        items.append({"symbol": r[0], "name": r[1], "rank": r[2], "prob": r[3],
                      "close": r[4], "max_ret": r[5], "close_ret": r[6],
                      "hit": r[7], "features": feats})
    return {"batch": dict(zip(bkeys, batch)), "items": items}


def get_history(conn, limit=30):
    keys = ["predict_date", "n_predicted", "n_hit", "hit_rate", "n_hit_top10",
            "hit_rate_top10", "avg_max_ret", "avg_close_ret", "model", "auc",
            "train_n", "verified", "created_at", "verified_at"]
    rows = conn.execute(
        "SELECT predict_date, n_predicted, n_hit, hit_rate, n_hit_top10,"
        " hit_rate_top10, avg_max_ret, avg_close_ret, model, auc, train_n,"
        " verified, created_at, verified_at FROM us_predict_stats"
        " ORDER BY predict_date DESC LIMIT ?", (int(limit),)).fetchall()
    return [dict(zip(keys, r)) for r in rows]


def get_stats(conn, limit=120):
    """已验证批次的命中率曲线 + 累计口径。"""
    rows = conn.execute(
        "SELECT predict_date, n_predicted, n_hit, hit_rate, n_hit_top10,"
        " hit_rate_top10, avg_max_ret, avg_close_ret, model FROM us_predict_stats"
        " WHERE verified=1 ORDER BY predict_date DESC LIMIT ?", (int(limit),)).fetchall()
    series = [{"predict_date": r[0], "n": r[1], "hits": r[2], "hit_rate": r[3],
               "hits_top10": r[4], "hit_rate_top10": r[5], "avg_max_ret": r[6],
               "avg_close_ret": r[7], "model": r[8]} for r in rows][::-1]
    tot = sum(s["n"] or 0 for s in series)
    tot_hit = sum(s["hits"] or 0 for s in series)
    top10 = [s for s in series if s["hits_top10"] is not None]
    tot10 = sum(min(s["n"] or 10, 10) for s in top10)
    tot10_hit = sum(s["hits_top10"] or 0 for s in top10)
    return {
        "overall": {
            "n_batches": len(series), "n": tot, "hits": tot_hit,
            "hit_rate": round(tot_hit / tot, 4) if tot else None,
            "top10_batches": len(top10), "top10_n": tot10, "top10_hits": tot10_hit,
            "top10_hit_rate": round(tot10_hit / tot10, 4) if tot10 else None,
        },
        "series": series,
    }


def model_info():
    """进程内引擎状态（未训练时 trained=False）。"""
    with _ENGINE_LOCK:
        eng = _ENGINE.get("engine")
    if not eng:
        return {"trained": False, "has_lgbm": HAS_LGBM, "has_sklearn": HAS_SKLEARN}
    return {
        "trained": True, "kind": eng.get("kind"), "auc": eng.get("auc"),
        "n_train": eng.get("n_train"), "n_pos": eng.get("n_pos"),
        "train_symbols": eng.get("train_symbols"),
        "tree_iter": eng.get("tree_iter"),
        "data_max": eng.get("data_max"), "trained_at": eng.get("trained_at"),
        "has_lgbm": HAS_LGBM, "has_sklearn": HAS_SKLEARN,
    }
