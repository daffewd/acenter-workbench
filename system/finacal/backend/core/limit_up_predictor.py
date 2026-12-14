#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""涨停板预测器：规则初筛 + ML 排序。

流程：
  1. 规则初筛：从全 A 股中筛出今日涨停的股票（候选池）
  2. 特征工程：连板数、量比、换手率、RSI、距新高比例等
  3. ML 排序：用历史数据训练随机森林，预测 D+1 涨停概率，取 Top K
  4. 验证：D+1 收盘后对比实际涨停板，计算命中率

无前视偏差：
  - 预测只用 D 日及之前的数据
  - 验证只用 D+1 日的实际数据
"""
from __future__ import annotations
import json
import math
import sqlite3
from datetime import datetime, timedelta
from collections import defaultdict

# 可选依赖：sklearn（ML 排序）
try:
    from sklearn.ensemble import RandomForestClassifier, GradientBoostingClassifier
    from sklearn.linear_model import LogisticRegression
    from sklearn.model_selection import train_test_split
    from sklearn.utils.class_weight import compute_sample_weight
    import numpy as np
    HAS_SKLEARN = True
except ImportError:
    HAS_SKLEARN = False

# 可选依赖：LightGBM（策略1 优先使用，性能优于 RF；未安装时回退 RandomForest）
try:
    from lightgbm import LGBMClassifier
    HAS_LGBM = True
except ImportError:
    HAS_LGBM = False


LIMIT_PCT_MAIN = 9.5      # 主板涨停阈值
LIMIT_PCT_KCB = 19.5      # 科创板/创业板涨停阈值
TOP_K_DEFAULT = 50        # 默认预测数量上限
MIN_PROB_DEFAULT = 0.55   # 置信度门槛：仅输出模型概率 >= 该值的标的（动态 K）
# 前向验证（2026-02~2026-08，120 交易日）校准的策略概率门槛：
#   s1(LGBM)   thr=0.85 → 57.9%；叠加强规则直通后 58.2%（日均 ~5.8 只）
#   门槛低于 0.80 时精度回落到 48% 左右，高于 0.90 覆盖不足（日均 <4 只）
MIN_PROB_S1 = 0.85
# s3(GBDT 全池) 0.75 → 69.9%（强规则混合后 ~73%）；s4(GBDT 一进二) 0.75 → 60.9%。
# GBDT 概率比 LGBM 更保守，门槛相应更低。
# 注意：s4 首板池单独训练样本太少（首板基数 ~30-100/天，正例更少），模型欠拟合，
# 实测只有 ~44%；改为与 s3 相同的全涨停池训练后，前向验证 120 日 60.9%（115 条）。
MIN_PROB_S3 = 0.75
MIN_PROB_S4 = 0.75
TARGET_PRECISION = 0.80   # 高置信推送的历史命中率目标；不是对未来收益的承诺
MIN_CALIBRATION_SAMPLES = 10
PREDICTION_OBJECTIVE = 'd1_limit_up_v2'  # 与 D+1 盘中摸板验证完全一致的标签版本
ST_LOOKBACK = 60          # 连板数计算回看天数
ML_TRAIN_DAYS = 120       # ML 训练用最近 N 天数据
DEFAULT_STRATEGY = "s1"   # 默认策略

# ── 双层输出 v2（2026-08 优化）─────────────────────────────────────────
# 实测背景（2026-05~08，60 交易日前向验证，全池含创业板/科创板）：
#   次日摸板基础率 25.8%，固定 Top-50 的完美排序上限仅 ~46%，
#   「每天固定 50 只 + 60% 精度」在次日口径下数学不可行；
#   5 日内摸板基础率 45.7%，集成模型 Top-50 实测 52.4%（oracle 72.5%）。
# 故采用双层结构：
#   主名单：每策略固定输出 Top-50，口径 = 预测日后 5 个交易日内最高价摸板；
#   高置信：主名单内标注「次日摸板」高置信子集（OOF 校准 ≥60% 精度）。
DUAL_OBJECTIVE = 'dual_v2'          # 双层预测口径标识（存入 features_json）
MAIN_HORIZON_DAYS = 5              # 主名单验证窗口（交易日）
MAIN_FIXED_K = 50                  # 主名单固定输出数量（池不足时取全池）
HC_TARGET_PRECISION = 0.65         # 高置信 OOF 校准目标精度（留 5pp 余量，实测 ≥60%）
HC_MIN_SAMPLES = 15                # 高置信校准最少样本数
HC_FALLBACK_THRESHOLD = 0.75       # OOF 校准失败时的回退门槛
DUAL_EXCLUDE_CYB = False           # 双层策略用全池（含创业板/科创板：实验更优且池更大）
ML_TRAIN_DAYS_DUAL = 120           # 双层模型训练窗口（交易日）
DUAL_CACHE_BACK_DAYS = 90          # 训练集额外回看的自然日缓冲（60日基因特征等）


def _is_strong_continuation(f):
    """强延续形态（ML 直通）：当日未开板且 2 连板以上。

    前向验证 2026-02~08 该形态 D+1 摸板命中率 85.1%（160/188），
    其中一字板 2 板以上 86.1%，显著高于模型阈值门控，故直接入选。
    """
    try:
        return float(f.get('never_opened') or 0) == 1.0 and int(f.get('consec_boards') or 0) >= 2
    except (TypeError, ValueError):
        return False


# ── 可买性评估（2026-10 P0）─────────────────────────────────────────────
# 问题：候选池含连板/封死票，D+1 很容易「开盘即涨停」根本买不进，但命中率
# 口径（5 日内摸板）把「开盘即板」也算命中 → 命中率虚高且名单不可交易。
# 历史校准（2026-05~08 全池 48 批，「D+1 开盘涨幅 ≥ 涨停阈值-0.5」判买不进）：
#   封死+连板≥3 → 60.4%；封死+2连板 → 48.8%；连板≥3 → 29.1%；
#   封死首板 → 28.8%；2连板 → 13.6%；首板/普通 → 3~4%。
# 封死 = never_opened=1（全天未开板）；封死且缩量（vol_ratio<0.8）再 +10pp。
TRADABILITY_UNFILLABLE = 'unfillable'   # 开盘即涨停概率高 → 观察组
TRADABILITY_CAUTION = 'caution'         # 有风险 → 可买组内标注提醒
TRADABILITY_BUYABLE = 'buyable'         # 可正常参与
TRADABILITY_THR_UNFILLABLE = 0.28
TRADABILITY_THR_CAUTION = 0.12


def _rule_unfillable_risk(f):
    """规则版「买不进」风险（D+1 开盘即涨停概率的粗校准）。"""
    try:
        cb = int(f.get('consec_boards') or 0)
        sealed = float(f.get('never_opened') or 0) == 1.0
    except (TypeError, ValueError):
        cb, sealed = 0, False
    if sealed and cb >= 3:
        risk = 0.60
    elif sealed and cb == 2:
        risk = 0.50
    elif cb >= 3:
        risk = 0.30
    elif sealed and cb == 1:
        risk = 0.29
    elif cb == 2:
        risk = 0.14
    else:
        risk = 0.04
    if sealed:
        try:
            if float(f.get('vol_ratio') or 0) < 0.8:   # 缩量封死=锁筹更牢
                risk += 0.10
        except (TypeError, ValueError):
            pass
    return round(min(risk, 0.95), 3)


def _tradability_level(risk):
    """风险值 → 可买性档位。"""
    if risk >= TRADABILITY_THR_UNFILLABLE:
        return TRADABILITY_UNFILLABLE
    if risk >= TRADABILITY_THR_CAUTION:
        return TRADABILITY_CAUTION
    return TRADABILITY_BUYABLE


def assess_tradability(f):
    """写入 f['unfill_risk'] / f['tradability']，返回 f 便于链式调用。

    unfill_risk = 规则校准值与模型 p_unfillable（P1 由 _dual_mark_probs 写入，
    无则只用规则）的均值；规则高置信档（封死+连板等已校准形态）取两者较大值，
    防止模型低估把已知买不进形态放进可买组。
    """
    rule = _rule_unfillable_risk(f)
    try:
        pm = float(f.get('p_unfillable'))
    except (TypeError, ValueError):
        pm = None
    risk = rule if pm is None else round((rule + pm) / 2.0, 3)
    if rule >= TRADABILITY_THR_UNFILLABLE:
        risk = max(risk, rule)
    f['unfill_risk'] = risk
    f['tradability'] = _tradability_level(risk)
    return f


def _tradability_group(f):
    """0=可买组（buyable/caution），1=观察组（unfillable）。"""
    return 1 if f.get('tradability') == TRADABILITY_UNFILLABLE else 0


def _sort_with_tradability(feas, key_fn=lambda x: x.get('score') or 0,
                           watch_key_fn=None, top_k=None):
    """可买性稳定分区排序：可买组在前（key_fn 降序），观察组在后。

    为什么分区而不是纯按分排序：分高的往往是连板/封死票（延续性强所以分高），
    但恰是买不进的——纯按分排会让名单前排全是不可成交票。分区后组内仍按原
    分数排序，观察组默认用 watch_key_fn（缺省同 key_fn）排序。
    """
    def _key(f, fn):
        try:
            return float(fn(f) or 0)
        except (TypeError, ValueError):
            return 0.0

    watch_fn = watch_key_fn or key_fn
    buyable = sorted(
        (f for f in feas if _tradability_group(f) == 0),
        key=lambda f: _key(f, key_fn), reverse=True)
    watch = sorted(
        (f for f in feas if _tradability_group(f) == 1),
        key=lambda f: _key(f, watch_fn), reverse=True)
    out = buyable + watch
    return out[:top_k] if top_k else out


def orderable_preds(preds, top_k=None):
    """过滤出可下单候选：剔除 tradability=unfillable（连板/封死，次日开盘买不进）。

    名单已按可买组在前排序，不足 Top-K 时宁缺毋滥——观察名单不参与自动下单。
    供 routes（定时自动买入/一键下单）与 qmt_strategy（paper 挂单）共用。
    """
    out = [p for p in (preds or []) if p.get('tradability') != TRADABILITY_UNFILLABLE]
    return out[:top_k] if top_k else out


# ════════════════════════════════════════════
# 数据库表
# ════════════════════════════════════════════
def _table_has_column(c, table, col):
    try:
        return col in [r[1] for r in c.execute(f"PRAGMA table_info({table})")]
    except Exception:
        return False


def ensure_tables(conn):
    """建表并做多策略迁移（旧库为单策略，补 strategy 字段并改唯一约束）。"""
    c = conn.cursor()

    # ── limit_up_predictions ──
    exists = c.execute(
        "SELECT name FROM sqlite_master WHERE type='table' AND name='limit_up_predictions'"
    ).fetchone()
    if not exists:
        c.execute('''
            CREATE TABLE limit_up_predictions (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                predict_date TEXT NOT NULL,
                strategy TEXT NOT NULL DEFAULT 's1',
                target_date TEXT,
                symbol TEXT NOT NULL,
                name TEXT,
                score REAL,
                rank INTEGER,
                features_json TEXT,
                actual_limit_up INTEGER DEFAULT -1,
                actual_pct REAL,
                verified_at TEXT,
                UNIQUE(predict_date, symbol, strategy)
            )
        ''')
    elif not _table_has_column(c, 'limit_up_predictions', 'strategy'):
        # 旧表：重建以加入 strategy 并改唯一约束（旧数据归入 s1）
        c.execute("ALTER TABLE limit_up_predictions RENAME TO _lup_old")
        c.execute('''
            CREATE TABLE limit_up_predictions (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                predict_date TEXT NOT NULL,
                strategy TEXT NOT NULL DEFAULT 's1',
                target_date TEXT,
                symbol TEXT NOT NULL,
                name TEXT,
                score REAL,
                rank INTEGER,
                features_json TEXT,
                actual_limit_up INTEGER DEFAULT -1,
                actual_pct REAL,
                verified_at TEXT,
                UNIQUE(predict_date, symbol, strategy)
            )
        ''')
        c.execute('''
            INSERT INTO limit_up_predictions
                (id, predict_date, strategy, target_date, symbol, name, score, rank,
                 features_json, actual_limit_up, actual_pct, verified_at)
            SELECT id, predict_date, 's1', target_date, symbol, name, score, rank,
                 features_json, actual_limit_up, actual_pct, verified_at FROM _lup_old
        ''')
        c.execute("DROP TABLE _lup_old")

    c.execute("CREATE INDEX IF NOT EXISTS idx_lup_date ON limit_up_predictions(predict_date)")
    c.execute("CREATE INDEX IF NOT EXISTS idx_lup_strat ON limit_up_predictions(predict_date, strategy)")

    # ── limit_up_daily_stats ──
    exists2 = c.execute(
        "SELECT name FROM sqlite_master WHERE type='table' AND name='limit_up_daily_stats'"
    ).fetchone()
    if not exists2:
        c.execute('''
            CREATE TABLE limit_up_daily_stats (
                predict_date TEXT NOT NULL,
                strategy TEXT NOT NULL DEFAULT 's1',
                target_date TEXT,
                n_predicted INTEGER,
                n_hit INTEGER,
                hit_rate REAL,
                market_regime TEXT,
                verified INTEGER DEFAULT 0,
                created_at TEXT,
                PRIMARY KEY (predict_date, strategy)
            )
        ''')
    elif not _table_has_column(c, 'limit_up_daily_stats', 'strategy'):
        c.execute("ALTER TABLE limit_up_daily_stats RENAME TO _lus_old")
        c.execute('''
            CREATE TABLE limit_up_daily_stats (
                predict_date TEXT NOT NULL,
                strategy TEXT NOT NULL DEFAULT 's1',
                target_date TEXT,
                n_predicted INTEGER,
                n_hit INTEGER,
                hit_rate REAL,
                market_regime TEXT,
                verified INTEGER DEFAULT 0,
                created_at TEXT,
                PRIMARY KEY (predict_date, strategy)
            )
        ''')
        c.execute('''
            INSERT INTO limit_up_daily_stats
                (predict_date, strategy, target_date, n_predicted, n_hit, hit_rate,
                 market_regime, verified, created_at)
            SELECT predict_date, 's1', target_date, n_predicted, n_hit, hit_rate,
                 market_regime, verified, created_at FROM _lus_old
        ''')
        c.execute("DROP TABLE _lus_old")

    # 迁移：补 verified_at 列（s5 验证逻辑需要）
    if not _table_has_column(c, 'limit_up_daily_stats', 'verified_at'):
        try:
            c.execute("ALTER TABLE limit_up_daily_stats ADD COLUMN verified_at TEXT")
        except Exception:
            pass

    # 迁移：双层输出 v2 列
    #   limit_up_predictions：actual_limit_up 语义变为主口径（5日内摸板），
    #   actual_d1_touch 存次日摸板（高置信子集验证口径），high_confidence 为高置信标记。
    for col, ddl in (
        ('actual_d1_touch', "ALTER TABLE limit_up_predictions ADD COLUMN actual_d1_touch INTEGER DEFAULT -1"),
        ('high_confidence', "ALTER TABLE limit_up_predictions ADD COLUMN high_confidence INTEGER DEFAULT 0"),
        ('hc_prob', "ALTER TABLE limit_up_predictions ADD COLUMN hc_prob REAL"),
    ):
        if not _table_has_column(c, 'limit_up_predictions', col):
            try:
                c.execute(ddl)
            except Exception:
                pass
    #   limit_up_daily_stats：n_hit/hit_rate 语义变为主口径（5日内摸板），
    #   n_hc/n_hc_hit/hc_hit_rate 为高置信子集（次日摸板）统计。
    for col, ddl in (
        ('n_hc', "ALTER TABLE limit_up_daily_stats ADD COLUMN n_hc INTEGER DEFAULT 0"),
        ('n_hc_hit', "ALTER TABLE limit_up_daily_stats ADD COLUMN n_hc_hit INTEGER DEFAULT 0"),
        ('hc_hit_rate', "ALTER TABLE limit_up_daily_stats ADD COLUMN hc_hit_rate REAL DEFAULT 0"),
        ('hc_verified', "ALTER TABLE limit_up_daily_stats ADD COLUMN hc_verified INTEGER DEFAULT 0"),
    ):
        if not _table_has_column(c, 'limit_up_daily_stats', col):
            try:
                c.execute(ddl)
            except Exception:
                pass

    # 迁移：可买性 / 可交易口径列（2026-10）
    #   actual_d1_fillable：D+1 开盘是否买得进（1=开盘未涨停可买，0=开盘即涨停买不进，-1=未知）
    #   actual_tradeable_hit：可交易命中（可买进 且 窗口内摸板），只统计「能买且随后摸板」
    for col, ddl in (
        ('actual_d1_fillable', "ALTER TABLE limit_up_predictions ADD COLUMN actual_d1_fillable INTEGER DEFAULT -1"),
        ('actual_tradeable_hit', "ALTER TABLE limit_up_predictions ADD COLUMN actual_tradeable_hit INTEGER DEFAULT -1"),
    ):
        if not _table_has_column(c, 'limit_up_predictions', col):
            try:
                c.execute(ddl)
            except Exception:
                pass
    for col, ddl in (
        ('n_tradable', "ALTER TABLE limit_up_daily_stats ADD COLUMN n_tradable INTEGER DEFAULT 0"),
        ('n_tradable_hit', "ALTER TABLE limit_up_daily_stats ADD COLUMN n_tradable_hit INTEGER DEFAULT 0"),
        ('tradeable_hit_rate', "ALTER TABLE limit_up_daily_stats ADD COLUMN tradeable_hit_rate REAL DEFAULT 0"),
    ):
        if not _table_has_column(c, 'limit_up_daily_stats', col):
            try:
                c.execute(ddl)
            except Exception:
                pass

    conn.commit()


# ════════════════════════════════════════════
# 特征工程
# ════════════════════════════════════════════
def _norm_date(d):
    """将 'YYYY-MM-DD' 转为 daily_snapshot 用的 'YYYYMMDD'。"""
    return d.replace('-', '')


def _get_limit_pct(symbol):
    """根据代码判断涨停阈值。"""
    if symbol.startswith('300') or symbol.startswith('301'):
        return LIMIT_PCT_KCB
    if symbol.startswith('688') or symbol.startswith('689'):
        return LIMIT_PCT_KCB
    return LIMIT_PCT_MAIN


def _calc_rsi(closes, n=14):
    if len(closes) <= n:
        return 50.0
    gains, losses = [], []
    for i in range(1, n + 1):
        ch = closes[i] - closes[i - 1]
        gains.append(max(ch, 0))
        losses.append(max(-ch, 0))
    avg_gain = sum(gains) / n
    avg_loss = sum(losses) / n
    if avg_loss == 0:
        return 100.0
    return 100 - 100 / (1 + avg_gain / avg_loss)


_TOTAL_STOCKS_CACHE = None  # 全市场股票总数缓存（用于计算市场情绪率）


def _get_total_stocks(conn):
    """全市场股票总数（带缓存，用于 market_limit_rate 特征）。"""
    global _TOTAL_STOCKS_CACHE
    if _TOTAL_STOCKS_CACHE is None:
        try:
            c = conn.cursor()
            n = c.execute("SELECT COUNT(DISTINCT symbol) FROM stock_names").fetchone()
            _TOTAL_STOCKS_CACHE = (n[0] if n and n[0] else 5000) or 5000
        except Exception:
            _TOTAL_STOCKS_CACHE = 5000
    return _TOTAL_STOCKS_CACHE


def _extract_features(conn, symbol, predict_date, market_limit_count=None,
                     sector=None, sector_limit_count=None, prev_turnover=None,
                     price_cache=None, snapshot_cache=None):
    """提取单只股票在 predict_date 的特征。

    Args:
        market_limit_count: 当日全市场涨停数（可预先计算并传入，避免重复扫描）。
        sector: 该股票所属板块（传入可避免重复查询）。
        sector_limit_count: 板块->当日涨停数 映射（板块效应特征）。
        prev_turnover: 前一日换手率（首板强弱特征）。
        price_cache: {symbol: [(date,open,high,low,close,volume,amount),...]} 批量行情缓存。

    返回 dict 或 None（数据不足）。
    """
    c = conn.cursor()
    # 拉最近 ST_LOOKBACK + 5 天数据
    if price_cache is not None:
        all_rows = price_cache.get(symbol)
        if not all_rows:
            return None
        rows = [r for r in all_rows if r[0] <= predict_date][-(ST_LOOKBACK + 5):][::-1]
    else:
        c.execute(
            "SELECT date, open, high, low, close, volume, amount FROM qfq_daily "
            "WHERE symbol=? AND date<=? ORDER BY date DESC LIMIT ?",
            (symbol, predict_date, ST_LOOKBACK + 5),
        )
        rows = c.fetchall()
    if len(rows) < 20:
        return None

    # rows 是 DESC 顺序，反转成 ASC
    rows = rows[::-1]
    today_row = rows[-1]
    today_close = float(today_row[4])
    today_volume = float(today_row[5] or 0)
    today_amount = float(today_row[6] or 0)
    today_open = float(today_row[1])
    today_high = float(today_row[2])
    today_low = float(today_row[3])

    # 检查今日是否涨停
    if len(rows) >= 2:
        prev_close = float(rows[-2][4])
        if prev_close > 0:
            today_pct = (today_close - prev_close) / prev_close * 100
        else:
            today_pct = 0
    else:
        today_pct = 0

    limit_pct = _get_limit_pct(symbol)
    if today_pct < limit_pct - 0.5:  # 允许 0.5% 误差
        return None  # 今日未涨停，不纳入候选

    # ── 连板数 ──
    consec_boards = 1
    for i in range(len(rows) - 2, -1, -1):
        if i < 1:
            break
        prev_c = float(rows[i - 1][4])
        cur_c = float(rows[i][4])
        if prev_c > 0:
            pct = (cur_c - prev_c) / prev_c * 100
            if pct >= limit_pct - 0.5:
                consec_boards += 1
            else:
                break

    # ── 量比（今日量 / 5日均量）──
    vol_5_avg = 0
    if len(rows) >= 6:
        vol_5_avg = sum(float(rows[i][5] or 0) for i in range(-6, -1)) / 5
    vol_ratio = today_volume / vol_5_avg if vol_5_avg > 0 else 1.0

    # ── 换手率 / 流通市值（来自 daily_snapshot，可能缺失，预测时中位数填充）──
    if snapshot_cache is not None:
        _sn = snapshot_cache.get(_norm_date(predict_date), {}).get(symbol)
        turnover_rate = float(_sn[2]) if (_sn and _sn[2] is not None) else None
        circ_mc = float(_sn[3]) if (_sn and _sn[3] is not None) else None
        if _sn and _sn[4] is not None and prev_close > 0:
            amplitude = float(_sn[4])
        else:
            amplitude = (today_high - today_low) / prev_close * 100 if prev_close > 0 else 0
    else:
        snap = c.execute(
            "SELECT turnover_rate, circ_mc, amplitude FROM daily_snapshot "
            "WHERE symbol=? AND date=?",
            (symbol, _norm_date(predict_date)),
        ).fetchone()
        turnover_rate = float(snap[0]) if (snap and snap[0] is not None) else None
        circ_mc = float(snap[1]) if (snap and snap[1] is not None) else None
        if snap and snap[2] is not None and prev_close > 0:
            amplitude = float(snap[2])
        else:
            amplitude = (today_high - today_low) / prev_close * 100 if prev_close > 0 else 0

    # ── 板块效应 / 成交额 / 前日换手 ──
    if sector is None:
        if snapshot_cache is not None:
            _sn = snapshot_cache.get(_norm_date(predict_date), {}).get(symbol)
            sector = _sn[0] if _sn else None
        else:
            srow = c.execute(
                "SELECT sector FROM daily_snapshot WHERE symbol=? AND date=?",
                (symbol, _norm_date(predict_date)),
            ).fetchone()
            sector = srow[0] if srow else None
    sector_limit_count_val = (sector_limit_count or {}).get(sector or '未知', 0)
    amount_log = math.log10(today_amount) if today_amount and today_amount > 0 else None
    prev_turnover_rate = prev_turnover

    # ── 封板强度（盘口代理，纯日线可得，续板最强信号）──
    # 当日最低价≈收盘价（几乎未开板）→ 封板强；开板幅度越大越弱
    opened = 1.0 if today_low < today_close * (1 - 0.003) else 0.0
    never_opened = 1.0 - opened
    prev_gap = (today_open - prev_close) / prev_close * 100 if prev_close > 0 else 0  # 高开幅度
    is_first_board = 1.0 if consec_boards == 1 else 0.0

    # ── RSI ──
    closes = [float(r[4]) for r in rows]
    rsi = _calc_rsi(closes, 14)

    # ── 距 20 日新高比例 ──
    if len(rows) >= 20:
        high_20 = max(float(rows[i][3]) for i in range(-20, 0))
        dist_to_high = (today_close - high_20) / high_20 * 100 if high_20 > 0 else 0
    else:
        dist_to_high = 0

    # ── 5 日 / 10 日涨幅 ──
    pct_5d = 0
    pct_10d = 0
    if len(rows) >= 6:
        c5 = float(rows[-6][4])
        if c5 > 0:
            pct_5d = (today_close - c5) / c5 * 100
    if len(rows) >= 11:
        c10 = float(rows[-11][4])
        if c10 > 0:
            pct_10d = (today_close - c10) / c10 * 100

    # ── 市场热度（当日全市场涨停数）──
    if market_limit_count is None:
        market_limit_count = _count_market_limit_ups(conn, predict_date)

    circ_mc_log = math.log10(circ_mc) if circ_mc and circ_mc > 0 else None

    # 市场情绪率：涨停家数 / 全市场股票总数（同样 50 家涨停在 5000 只 vs 3000 只市场意义不同）
    total_stocks = _get_total_stocks(conn)
    market_limit_rate = round(market_limit_count / total_stocks, 5) if total_stocks > 0 else None

    return {
        'symbol': symbol,
        'name': '',  # 从 stock_names 补
        'sector': sector,
        'today_pct': round(today_pct, 2),
        'consec_boards': consec_boards,
        'is_first_board': is_first_board,
        'vol_ratio': round(vol_ratio, 2),
        'turnover_rate': round(turnover_rate, 3) if turnover_rate is not None else None,
        'circ_mc_log': round(circ_mc_log, 3) if circ_mc_log is not None else None,
        'amplitude': round(amplitude, 2),
        'never_opened': never_opened,
        'prev_gap': round(prev_gap, 2),
        'rsi': round(rsi, 1),
        'dist_to_high': round(dist_to_high, 2),
        'pct_5d': round(pct_5d, 2),
        'pct_10d': round(pct_10d, 2),
        'market_limit_count': market_limit_count,
        'market_limit_rate': market_limit_rate,
        'sector_limit_count': sector_limit_count_val,
        'amount_log': round(amount_log, 3) if amount_log is not None else None,
        'prev_turnover_rate': round(prev_turnover_rate, 3) if prev_turnover_rate is not None else None,
        'close': today_close,
        'open': today_open,            # 当日开盘价（高开低走判定用）
        'high': today_high,
        'today_volume': today_volume,  # 当日成交量（手）
        'today_amount': today_amount,  # 当日成交额（元）
        'limit_pct': limit_pct,
    }


def _enrich_name(conn, features_list):
    """批量补股票名称。"""
    if not features_list:
        return
    symbols = [f['symbol'] for f in features_list]
    placeholders = ','.join('?' * len(symbols))
    c = conn.cursor()
    c.execute(f"SELECT symbol, name FROM stock_names WHERE symbol IN ({placeholders})", symbols)
    name_map = dict(c.fetchall())
    for f in features_list:
        f['name'] = name_map.get(f['symbol'], '')


# ════════════════════════════════════════════
# 规则初筛
# ════════════════════════════════════════════
def _count_market_limit_ups(conn, predict_date):
    """统计 predict_date 当日全市场涨停股数量（性能优化：一次扫描）。

    使用 LAG 窗口函数。涨停判定阈值统一用 9.0% 容差（涵盖主板/创业板/科创板）。
    """
    c = conn.cursor()
    try:
        c.execute(
            "SELECT COUNT(*) FROM ("
            "  SELECT d1.symbol, d1.close, LAG(d1.close) OVER (PARTITION BY d1.symbol ORDER BY d1.date) AS prev_c "
            "  FROM qfq_daily d1 WHERE d1.date = ? OR d1.date = "
            "  (SELECT MAX(date) FROM qfq_daily WHERE date < ?)"
            ") t WHERE t.prev_c IS NOT NULL AND t.prev_c > 0 "
            "  AND (t.close - t.prev_c) / t.prev_c * 100 >= 9.0",
            (predict_date, predict_date),
        )
        return c.fetchone()[0]
    except Exception:
        return 0


def _prev_trading_day(conn, date):
    """返回 date 之前最近一个交易日。"""
    c = conn.cursor()
    c.execute("SELECT MAX(date) FROM qfq_daily WHERE date < ?", (date,))
    r = c.fetchone()
    return r[0] if r and r[0] else None


def _fetch_price_window(conn, start_date, end_date):
    """一次性拉取窗口内全部行情到内存，返回 {symbol: [(date,open,high,low,close,volume,amount), ...]}。

    列序与 _extract_features 直查一致（含 volume），用于训练集构建，避免逐股逐日查询。
    """
    c = conn.cursor()
    c.execute(
        "SELECT symbol, date, open, high, low, close, volume, amount "
        "FROM qfq_daily WHERE date >= ? AND date <= ?",
        (start_date, end_date),
    )
    cache = defaultdict(list)
    for sym, date, o, h, l, cl, vol, amt in c.fetchall():
        cache[sym].append((date, o, h, l, cl, vol, amt))
    for sym in cache:
        cache[sym].sort(key=lambda x: x[0])
    return dict(cache)


def _sector_limit_counts_batch(conn, start_date, end_date):
    """批量统计窗口内每一天的各板块涨停数，返回 {date: {sector: count}}。"""
    c = conn.cursor()
    c.execute(
        "SELECT d.symbol, d.date, d.close, "
        "LAG(d.close) OVER (PARTITION BY d.symbol ORDER BY d.date) AS prev_c, "
        "s.sector "
        "FROM qfq_daily d "
        "LEFT JOIN daily_snapshot s ON s.symbol=d.symbol AND s.date=REPLACE(d.date,'-','') "
        "WHERE d.date >= ? AND d.date <= ?",
        (start_date, end_date),
    )
    res = defaultdict(lambda: defaultdict(int))
    for _sym, date, close, prev_c, sector in c.fetchall():
        if prev_c and prev_c > 0 and (close - prev_c) / prev_c * 100 >= 9.0:
            res[date][sector or '未知'] += 1
    return {d: dict(sec) for d, sec in res.items()}


def _fetch_snapshot_window(conn, start_date, end_date):
    """一次性拉取窗口内 daily_snapshot 到内存。

    返回 {date_norm: {symbol: (sector, name, turnover_rate, circ_mc, amplitude)}}。
    避免训练期逐日逐股查询 daily_snapshot（大数据量库上极慢）。
    """
    c = conn.cursor()
    c.execute(
        "SELECT date, symbol, sector, name, turnover_rate, circ_mc, amplitude "
        "FROM daily_snapshot WHERE date >= ? AND date <= ?",
        (_norm_date(start_date), _norm_date(end_date)),
    )
    cache = {}
    for date, sym, sector, name, tr, cmc, amp in c.fetchall():
        cache.setdefault(date, {})[sym] = (sector, name, tr, cmc, amp)
    return cache


def _sector_limit_counts(conn, predict_date):
    """统计 predict_date 当日各板块(行业)内的涨停股数量。

    返回 dict: sector -> 涨停股数量。用于「板块效应」特征。
    """
    c = conn.cursor()
    norm = _norm_date(predict_date)
    try:
        c.execute(
            "SELECT d.symbol, d.close, "
            "LAG(d.close) OVER (PARTITION BY d.symbol ORDER BY d.date) AS prev_c, "
            "s.sector "
            "FROM qfq_daily d "
            "LEFT JOIN daily_snapshot s ON s.symbol=d.symbol AND s.date=? "
            "WHERE d.date = ? OR d.date = "
            "(SELECT MAX(date) FROM qfq_daily WHERE date < ?)",
            (norm, predict_date, predict_date),
        )
        counts = defaultdict(int)
        for _sym, close, prev_c, sector in c.fetchall():
            if prev_c and prev_c > 0 and (close - prev_c) / prev_c * 100 >= 9.0:
                counts[sector or '未知'] += 1
        return dict(counts)
    except Exception:
        return {}


# ════════════════════════════════════════════
def rule_screen(conn, predict_date, top_n=50, price_cache=None, sector_limit_map=None,
               snapshot_cache=None, exclude_delisted=True, exclude_cyb=True, exclude_st=True):
    """规则初筛：从全市场找当日涨停的股票，提取特征，返回 Top N 候选。

    规则：
      - 今日涨幅 >= 涨停阈值
      - 排除 ST（名称含 ST/*ST/退）
      - 排除新股（上市 < 20 天）
      - 数据不足 20 天跳过
    """
    c = conn.cursor()
    market_limit_count = _count_market_limit_ups(conn, predict_date)
    sector_map = sector_limit_map.get(predict_date) if sector_limit_map else _sector_limit_counts(conn, predict_date)
    prev_date = _prev_trading_day(conn, predict_date)

    # 用 SQL 窗口函数找今日涨停股
    c.execute(
        "SELECT symbol FROM ("
        "  SELECT symbol, close, date, "
        "         LAG(close) OVER (PARTITION BY symbol ORDER BY date) AS prev_close "
        "  FROM qfq_daily WHERE date = ? OR date = "
        "  (SELECT MAX(date) FROM qfq_daily WHERE date < ?)"
        ") t WHERE t.prev_close IS NOT NULL AND t.prev_close > 0 "
        "  AND (t.close - t.prev_close) / t.prev_close * 100 >= 9.0 "
        "  AND t.date = ?",
        (predict_date, predict_date, predict_date),
    )
    candidates = [r[0] for r in c.fetchall()]

    # 剔除非主板板块：创业板(300/301) + 科创板(688/689) + 北交所(43/83/87/88/920)
    # 这些板块涨跌幅为 20%/30%，与主板 10% 涨停逻辑差异大，统一剔除
    if exclude_cyb:
        def _is_non_main_board(sym):
            return (sym.startswith('300') or sym.startswith('301')      # 创业板
                    or sym.startswith('688') or sym.startswith('689')   # 科创板
                    or sym.startswith('83') or sym.startswith('87')     # 北交所
                    or sym.startswith('88') or sym.startswith('920'))   # 北交所
        candidates = [s for s in candidates if not _is_non_main_board(s)]

    # 用全量股票名称表(stock_names)判定 ST / 退市，比 daily_snapshot 完整可靠
    name_map = {}
    if candidates:
        ph = ','.join('?' * len(candidates))
        c.execute(f"SELECT symbol, name FROM stock_names WHERE symbol IN ({ph})", candidates)
        name_map = dict(c.fetchall())

    # 批量取 板块 / 前日换手（优先用内存快照缓存，避免逐日查询）
    sector_of = {}
    if candidates:
        if snapshot_cache is not None:
            norm = _norm_date(predict_date)
            sd = snapshot_cache.get(norm, {})
            meta = {s: (sd[s][0], sd[s][1]) for s in candidates if s in sd}
            sector_of = {s: (sec or '未知') for s, (sec, nm) in meta.items()}
            prev_turn = {}
            if prev_date and candidates:
                pd = snapshot_cache.get(_norm_date(prev_date), {})
                prev_turn = {s: (float(pd[s][2]) if (s in pd and pd[s][2] is not None) else None)
                             for s in candidates}
        else:
            placeholders = ','.join('?' * len(candidates))
            norm = _norm_date(predict_date)
            c.execute(
                f"SELECT symbol, sector, name FROM daily_snapshot "
                f"WHERE date=? AND symbol IN ({placeholders})",
                [norm] + candidates,
            )
            meta = {r[0]: (r[1], r[2]) for r in c.fetchall()}
            sector_of = {s: (sec or '未知') for s, (sec, nm) in meta.items()}
            prev_turn = {}
            if prev_date and candidates:
                pnorm = _norm_date(prev_date)
                ph2 = ','.join('?' * len(candidates))
                c.execute(
                    f"SELECT symbol, turnover_rate FROM daily_snapshot "
                    f"WHERE date=? AND symbol IN ({ph2})",
                    [pnorm] + candidates,
                )
                prev_turn = {r[0]: (float(r[1]) if r[1] is not None else None)
                             for r in c.fetchall()}

    # 按股票名称剔除 ST / 退市（统一用 stock_names，数据完整可靠）
    st_set = {s for s in candidates if exclude_st and 'ST' in (name_map.get(s) or '')}
    delist_set = {s for s in candidates if exclude_delisted and '退' in (name_map.get(s) or '')}
    candidates = [s for s in candidates if s not in st_set and s not in delist_set]

    # 提取特征
    features_list = []
    for sym in candidates:
        f = _extract_features(
            conn, sym, predict_date,
            market_limit_count=market_limit_count,
            sector=sector_of.get(sym),
            sector_limit_count=sector_map,
            prev_turnover=prev_turn.get(sym),
            price_cache=price_cache,
            snapshot_cache=snapshot_cache,
        )
        if f:
            features_list.append(f)

    _enrich_name(conn, features_list)

    # 规则打分（用于无 sklearn 时的排序）
    for f in features_list:
        score = (
            f['consec_boards'] * 30
            + min(f['vol_ratio'], 5) * 5
            + (50 - abs(f['rsi'] - 50)) * 0.2
            + f['today_pct'] * 0.5
            + min(f['market_limit_count'], 100) * 0.1
            + min(f.get('sector_limit_count', 0), 30) * 0.5
        )
        f['rule_score'] = round(score, 2)

    features_list.sort(key=lambda x: x['rule_score'], reverse=True)
    return features_list[:top_n]


def rule_screen_first_board(conn, predict_date, top_n=300, price_cache=None, sector_limit_map=None,
                            snapshot_cache=None, exclude_delisted=True, exclude_cyb=True, exclude_st=True):
    """一进二候选池：取 predict_date 当日【首板】(连板数=1) 涨停股。

    特征按当日计算（无前视），目标为 predict_date 次一交易日的二连板
    （与其他策略口径一致：D 日收盘后做预测，看 D+1 验证）。
    """
    fb = rule_screen(conn, predict_date, top_n=top_n, price_cache=price_cache,
                     sector_limit_map=sector_limit_map, snapshot_cache=snapshot_cache,
                     exclude_delisted=exclude_delisted, exclude_cyb=exclude_cyb, exclude_st=exclude_st)
    fb = [f for f in fb if f.get('consec_boards') == 1]
    for f in fb:
        f['rule_score'] = round(
            f.get('never_opened', 0) * 40
            + min(f.get('sector_limit_count', 0), 30) * 0.8
            + min(f.get('vol_ratio', 1) or 1, 4) * 4
            + (f.get('prev_gap', 0) or 0) * 1.5
            + (50 - abs(f.get('rsi', 50) - 50)) * 0.15,
            3,
        )
    fb.sort(key=lambda x: x['rule_score'], reverse=True)
    return fb


# ════════════════════════════════════════════
# 策略5：涨停基因·回调低吸（规则）
# ════════════════════════════════════════════
S5_REBOUND_WINDOW = 5      # 验证观察窗口（交易日）
S5_REBOUND_TARGET = 5.0     # 反弹达标阈值（%）
S5_FEATURE_KEYS = [
    'ma5', 'ma10', 'ma20', 'macd', 'dif', 'dea',
    'vol_shrink', 'pullback_days', 'pullback_low', 'limitup_day_open',
    'limitup_day_vol', 'limitup_day_close', 'support_hold', 'ma_align',
    'never_opened_lu', 'consec_boards_lu', 'macd_gold_cross', 'is_buy_signal',
]


def _ema(series, n):
    """指数移动平均，返回与 series 等长列表。"""
    if not series:
        return []
    k = 2.0 / (n + 1)
    out = [series[0]]
    for x in series[1:]:
        out.append(x * k + out[-1] * (1 - k))
    return out


def _macd(closes, fast=12, slow=26, signal=9):
    """返回 (diffs, dea)，长度与 closes 一致。"""
    ema_f = _ema(closes, fast)
    ema_s = _ema(closes, slow)
    diffs = [ema_f[i] - ema_s[i] for i in range(len(closes))]
    dea = _ema(diffs, signal)
    return diffs, dea


def _calendar_table(conn):
    """确认可用的交易日日历快表，返回表名；不可用返回 None（调用方回落 qfq_daily）。

    为什么不能直接在 qfq_daily 上 SELECT DISTINCT date：该表 1556 万行，
    idx_qfq_date 里每个日期重复 5572 次，取 distinct 要遍历全部索引项 ——
    实测全库 4.4 秒、两年区间 468 ms、90 天窗口 76 ms；日历表 qfq_date_stats
    只有 5265 行，同形状查询 0.1~2.3 ms（回测与训练窗口里这类查询会反复发生）。

    ensure_qfq_date_stats 内部比对两表 MAX(date)，落后才只补差的那几天；
    不落后时就是两次走覆盖索引的 0 ms 查询，可以放心每次调。
    """
    try:
        from core import recommender
        recommender.ensure_qfq_date_stats(conn)
        n = conn.execute("SELECT COUNT(*) FROM qfq_date_stats").fetchone()[0]
        return "qfq_date_stats" if n else None
    except Exception:
        return None


def _calendar_dates(conn, start=None, end=None):
    """取 [start, end] 内的交易日列表（升序），日历表不可用时回落 qfq_daily。"""
    if _calendar_table(conn):
        sql, args = "SELECT date FROM qfq_date_stats", []
        if start:
            sql += " WHERE date >= ?"
            args.append(start)
            if end:
                sql += " AND date <= ?"
                args.append(end)
        elif end:
            sql += " WHERE date <= ?"
            args.append(end)
        return [r[0] for r in conn.execute(sql + " ORDER BY date ASC", args).fetchall()]
    # 回落：宁可慢也不能少一天
    sql, args = "SELECT DISTINCT date FROM qfq_daily", []
    if start:
        sql += " WHERE date >= ?"
        args.append(start)
        if end:
            sql += " AND date <= ?"
            args.append(end)
    elif end:
        sql += " WHERE date <= ?"
        args.append(end)
    return [r[0] for r in conn.execute(sql + " ORDER BY date ASC", args).fetchall()]


def _calendar_window(conn, end_date, lookback_days):
    """取 [end_date - lookback_days, end_date] 内的交易日（升序）。

    训练窗口反复要这个；在 qfq_daily 上 DISTINCT 实测 90 天窗口 76 ms、
    两年区间 468 ms，走日历表 0.1 ms。lookback_days 用 SQLite date() 算，与表无关。
    """
    sql_tail = ("WHERE date <= ? AND date >= date(?, ? || ' days') ORDER BY date ASC")
    args = (end_date, end_date, -lookback_days)
    if _calendar_table(conn):
        rows = conn.execute("SELECT date FROM qfq_date_stats " + sql_tail, args).fetchall()
    else:
        rows = conn.execute(
            "SELECT DISTINCT date FROM qfq_daily " + sql_tail, args).fetchall()
    return [r[0] for r in rows]


def _nth_prev_trading_day(conn, date, n):
    """返回 date 之前第 n 个交易日的日期（n=1 即前一交易日）。"""
    if n <= 0:
        return date
    c = conn.cursor()
    if _calendar_table(conn):
        c.execute("SELECT date FROM qfq_date_stats WHERE date < ? "
                  "ORDER BY date DESC LIMIT 1 OFFSET ?", (date, n - 1))
    else:
        c.execute(
            "SELECT date FROM (SELECT DISTINCT date FROM qfq_daily WHERE date < ?) "
            "ORDER BY date DESC LIMIT 1 OFFSET ?",
            (date, n - 1),
        )
    r = c.fetchone()
    return r[0] if r else None


def _next_trading_days(conn, date, n):
    """返回 date 之后的 n 个交易日列表（不含 date 本身）。"""
    c = conn.cursor()
    if _calendar_table(conn):
        c.execute("SELECT date FROM qfq_date_stats WHERE date > ? "
                  "ORDER BY date ASC LIMIT ?", (date, n))
    else:
        c.execute(
            "SELECT date FROM (SELECT DISTINCT date FROM qfq_daily WHERE date > ?) "
            "ORDER BY date ASC LIMIT ?",
            (date, n),
        )
    return [r[0] for r in c.fetchall()]


def _resolve_prediction_target_date(conn, predict_date, strategy=None):
    """Return the first available trading day after ``predict_date``."""
    if not predict_date:
        return None
    row = conn.execute(
        "SELECT MIN(date) FROM qfq_daily WHERE date > ?", (predict_date,)
    ).fetchone()
    return row[0] if row and row[0] else None


def _sync_prediction_target_date(conn, predict_date, strategy, target_date=None):
    """Keep prediction details and daily stats on the same target date.

    A batch can be generated before the next trading day's qfq data arrives.
    Both tables are therefore backfilled together whenever the data becomes
    available, instead of letting the detail and history APIs resolve it
    independently.
    """
    target_date = target_date or _resolve_prediction_target_date(
        conn, predict_date, strategy
    )
    if not target_date:
        return None
    conn.execute(
        "UPDATE limit_up_predictions SET target_date=? "
        "WHERE predict_date=? AND strategy=? AND "
        "(target_date IS NULL OR target_date<>?)",
        (target_date, predict_date, strategy, target_date),
    )
    conn.execute(
        "UPDATE limit_up_daily_stats SET target_date=? "
        "WHERE predict_date=? AND strategy=? AND "
        "(target_date IS NULL OR target_date<>?)",
        (target_date, predict_date, strategy, target_date),
    )
    conn.commit()
    return target_date


def _is_limit_up_pct(pct, limit_pct):
    return pct >= limit_pct - 0.5


def _extract_pullback_features(conn, symbol, predict_date, limitup_dates, price_cache=None):
    """为单只回调候选股计算涨停基因·回调低吸特征。

    Args:
        limitup_dates: 该标的在近窗口内出现过涨停的日期列表
    """
    rows = None
    if price_cache is not None and symbol in price_cache:
        rows = [r for r in price_cache[symbol] if r[0] <= predict_date]
    if not rows:
        c = conn.cursor()
        c.execute(
            "SELECT date, open, high, low, close, volume, amount "
            "FROM qfq_daily WHERE symbol=? AND date <= ? ORDER BY date ASC",
            (symbol, predict_date),
        )
        rows = c.fetchall()
    if len(rows) < 25:
        return None

    dates = [r[0] for r in rows]
    opens = [float(r[1]) for r in rows]
    highs = [float(r[2]) for r in rows]
    lows = [float(r[3]) for r in rows]
    closes = [float(r[4]) for r in rows]
    vols = [float(r[5]) for r in rows]

    today = rows[-1]
    today_date = today[0]
    today_open = float(today[1])
    today_high = float(today[2])
    today_low = float(today[3])
    today_close = float(today[4])
    today_vol = float(today[5])
    limit_pct = _get_limit_pct(symbol)
    today_pct = (today_close - closes[-2]) / closes[-2] * 100 if len(closes) >= 2 and closes[-2] > 0 else 0

    # 最近的涨停日（< 今日）
    lu = None
    for d in sorted(limitup_dates, reverse=True):
        if d < today_date:
            lu = d
            break
    if lu is None:
        return None
    lu_idx = dates.index(lu)
    lu_open = opens[lu_idx]
    lu_close = closes[lu_idx]
    lu_low = lows[lu_idx]
    lu_vol = vols[lu_idx]
    # 涨停日连板数（含其后连续涨停）
    consec = 1
    j = lu_idx
    while j + 1 < len(closes) and _is_limit_up_pct(
            (closes[j + 1] - closes[j]) / closes[j] * 100, limit_pct):
        consec += 1
        j += 1
    never_opened_lu = 1.0 if lu_low < lu_close * (1 - 0.003) else 0.0

    # 均线
    ma5 = sum(closes[-5:]) / 5
    ma10 = sum(closes[-10:]) / 10
    ma20 = sum(closes[-20:]) / 20
    ma_align = (ma5 > ma10 > ma20)
    price_above_ma20 = today_close > ma20

    # RSI
    rsi = _calc_rsi(closes, 14)

    # MACD
    diffs, dea_series = _macd(closes)
    dif = diffs[-1]
    dea = dea_series[-1]
    macd = (dif - dea) * 2
    golden_cross = False
    for i in range(max(0, len(diffs) - 4), len(diffs) - 1):
        if dea_series[i] is not None and dea_series[i + 1] is not None \
                and diffs[i] <= dea_series[i] and diffs[i + 1] > dea_series[i + 1]:
            golden_cross = True

    # 缩量 / 回调 / 支撑
    vol_shrink = today_vol / lu_vol if lu_vol > 0 else 1.0
    pullback_days = (len(rows) - 1) - lu_idx
    pullback_slice = lows[lu_idx + 1:]
    pullback_low = min(pullback_slice) if pullback_slice else today_low
    support_hold = pullback_low > lu_open

    # 量比（今日量 / 前5日均量）
    vol_ratio = today_vol / (sum(vols[-6:-1]) / 5) if len(vols) >= 6 and sum(vols[-6:-1]) > 0 else None

    # 买入信号（当日触发）
    avg_vol5 = sum(vols[-5:]) / 5
    vol_break = today_vol > avg_vol5 * 1.2 and today_close > ma5 and today_pct > 0
    doji = (((today_high - today_low) / today_close < 0.02 if today_close else False)
            and (abs(today_close - today_open) / today_open < 0.005 if today_open else False)
            and vol_shrink < 0.35)
    shrink_confirm = (len(vols) >= 3 and vols[-1] < vols[-2] < vols[-3] and today_close >= today_open)
    is_buy_signal = bool(vol_break or doji or shrink_confirm)

    return {
        'symbol': symbol,
        'name': '',
        'close': today_close,
        'open': today_open,
        'high': today_high,
        'low': today_low,
        'today_volume': today_vol,
        'today_pct': round(today_pct, 2),
        'vol_ratio': round(vol_ratio, 2) if vol_ratio is not None else None,
        'consec_boards': consec,
        'is_first_board': 1.0 if consec == 1 else 0.0,
        'rsi': round(rsi, 1),
        'limit_pct': limit_pct,
        'ma5': round(ma5, 3), 'ma10': round(ma10, 3), 'ma20': round(ma20, 3),
        'macd': round(macd, 4), 'dif': round(dif, 4), 'dea': round(dea, 4),
        'vol_shrink': round(vol_shrink, 3),
        'pullback_days': pullback_days,
        'pullback_low': round(pullback_low, 3),
        'limitup_day_open': round(lu_open, 3),
        'limitup_day_vol': round(lu_vol, 1),
        'limitup_day_close': round(lu_close, 3),
        'support_hold': bool(support_hold),
        'ma_align': bool(ma_align),
        'price_above_ma20': bool(price_above_ma20),
        'never_opened_lu': never_opened_lu,
        'consec_boards_lu': consec,
        'macd_gold_cross': bool(golden_cross),
        'is_buy_signal': bool(is_buy_signal),
    }


def rule_screen_pullback(conn, predict_date, top_n=200, price_cache=None, snapshot_cache=None,
                         exclude_delisted=True, exclude_cyb=True, exclude_st=True):
    """策略5候选池：近 ~10 交易日出现过涨停（涨停基因）、当前缩量回调、今日未再涨停的主板股。

    硬过滤（按文档）：
      - 近 10 交易日内有过涨停
      - 今日未涨停
      - 市值 20~100 亿
      - 非 ST、非退市、上市>60天
      - MA5>MA10>MA20 且价在20均线上
      - RSI(14) 40~55
      - MACD 零轴上方
    """
    window_start = _nth_prev_trading_day(conn, predict_date, 11)
    if window_start is None:
        return []

    c = conn.cursor()
    # 1) 窗口内出现过涨停的标的（含前一日以计算涨幅，用 LAG）
    c.execute(
        "SELECT symbol, date FROM ("
        "  SELECT symbol, date, close,"
        "         LAG(close) OVER (PARTITION BY symbol ORDER BY date) AS prev_close"
        "  FROM qfq_daily WHERE date >= ? AND date <= ?"
        ") t WHERE prev_close IS NOT NULL AND prev_close > 0"
        "  AND (t.close - t.prev_close) / t.prev_close * 100 >= 9.0",
        (window_start, predict_date),
    )
    limitup_symbols = {}
    for sym, d in c.fetchall():
        if d >= predict_date:
            continue
        limitup_symbols.setdefault(sym, []).append(d)
    if not limitup_symbols:
        return []

    # 今日涨停的标的需剔除（回调策略只做未涨停的）
    c.execute(
        "SELECT symbol FROM ("
        "  SELECT symbol, date, close, LAG(close) OVER (PARTITION BY symbol ORDER BY date) AS prev_close"
        "  FROM qfq_daily WHERE date = ? OR date = "
        "  (SELECT MAX(date) FROM qfq_daily WHERE date < ?)"
        ") t WHERE t.prev_close IS NOT NULL AND t.prev_close > 0"
        "  AND (t.close - t.prev_close) / t.prev_close * 100 >= 9.0 AND t.date = ?",
        (predict_date, predict_date, predict_date),
    )
    today_limitup = {r[0] for r in c.fetchall()}

    syms = [s for s in limitup_symbols if s not in today_limitup]
    if not syms:
        return []

    # 2) 名称 / 板块 / 创业板 / ST / 退市过滤
    ph = ','.join('?' * len(syms))
    c.execute(f"SELECT symbol, name FROM stock_names WHERE symbol IN ({ph})", syms)
    name_map = dict(c.fetchall())
    st_set = {s for s in syms if exclude_st and 'ST' in (name_map.get(s) or '')}
    delist_set = {s for s in syms if exclude_delisted and '退' in (name_map.get(s) or '')}
    cyb_set = {s for s in syms if exclude_cyb and (
        s.startswith('300') or s.startswith('301') or s.startswith('688')
        or s.startswith('689') or s.startswith('83') or s.startswith('87')
        or s.startswith('88') or s.startswith('920'))}
    syms = [s for s in syms if s not in st_set and s not in delist_set and s not in cyb_set]
    if not syms:
        return []
    ph = ','.join('?' * len(syms))  # 过滤后重算占位符

    # 3) 板块 / 市值（daily_snapshot）
    norm = _norm_date(predict_date)
    c.execute(
        f"SELECT symbol, sector, name, turnover_rate, circ_mc, amplitude"
        f" FROM daily_snapshot WHERE date=? AND symbol IN ({ph})",
        [norm] + syms,
    )
    meta = {}
    for sym, sector, nm, tr, cmc, amp in c.fetchall():
        meta[sym] = (sector, nm, tr, cmc, amp)
    syms = [s for s in syms if s in meta]
    if not syms:
        return []

    features_list = []
    for s in syms:
        sector, nm, tr, cmc, amp = meta[s]
        cmc_yi = (cmc or 0) / 1e8
        if cmc_yi < 20 or cmc_yi > 100:
            continue
        # 上市>60天
        listed_days = 9999
        if price_cache is not None and s in price_cache and price_cache[s]:
            first_d = price_cache[s][0][0]
        else:
            c2 = conn.cursor()
            c2.execute("SELECT MIN(date) FROM qfq_daily WHERE symbol=?", (s,))
            fr = c2.fetchone()
            first_d = fr[0] if fr else None
        if first_d:
            try:
                listed_days = (datetime.strptime(predict_date, '%Y-%m-%d')
                               - datetime.strptime(first_d, '%Y-%m-%d')).days
            except Exception:
                listed_days = 9999
        if listed_days <= 60:
            continue

        f = _extract_pullback_features(conn, s, predict_date, limitup_symbols[s], price_cache=price_cache)
        if not f:
            continue
        f['name'] = nm or name_map.get(s, '')
        f['sector'] = sector or '未知'
        f['turnover_rate'] = tr
        f['circ_mc_log'] = round(math.log10(cmc), 3) if cmc and cmc > 0 else None
        f['amplitude'] = amp
        # 硬技术过滤
        if not (f['ma_align'] and f['price_above_ma20']
                and 40 <= f['rsi'] <= 55 and f['macd'] > 0):
            continue
        features_list.append(f)

    return features_list[:top_n]


def _pullback_rank(conn, candidates, predict_date, top_k):
    """策略5评分：涨停基因·回调低吸（规则加权，满分约100）。"""
    for f in candidates:
        score = 0.0
        # 1) 多头排列 25
        if f.get('ma_align') and f.get('price_above_ma20'):
            score += 25
        elif f.get('ma_align'):
            score += 15
        # 2) 缩量回调 20（理想 0.3~0.6）
        vs = f.get('vol_shrink', 1) or 1
        if 0.3 <= vs <= 0.6:
            score += 20
        elif 0.2 <= vs < 0.3 or 0.6 < vs <= 0.8:
            score += 12
        elif vs < 0.2:
            score += 7
        else:
            score += 2
        # 3) RSI 区间 15（45-55 最佳）
        rsi = f.get('rsi', 50)
        if 45 <= rsi <= 55:
            score += 15
        elif 40 <= rsi < 45 or 55 < rsi <= 60:
            score += 9
        else:
            score += 3
        # 4) MACD 零轴上方 15 + 金叉 5
        if f.get('macd', 0) > 0:
            score += 15
            if f.get('macd_gold_cross'):
                score += 5
        # 5) 支撑未破 15（回调越浅越好）
        lu_open = f.get('limitup_day_open') or 0
        pl = f.get('pullback_low') or 0
        if f.get('support_hold') and lu_open > 0 and pl > 0:
            above = (pl - lu_open) / lu_open * 100
            score += max(0.0, min(15.0, 5.0 + above * 1.5))
        # 6) 回调时长 10（3-6 最佳）
        pd_ = f.get('pullback_days', 0)
        if 3 <= pd_ <= 6:
            score += 10
        elif 2 <= pd_ < 3 or 6 < pd_ <= 8:
            score += 6
        # 7) 涨停质量 5（未开板 + 首板）
        if f.get('never_opened_lu'):
            score += 3
        if f.get('consec_boards_lu', 1) == 1:
            score += 2
        # 8) 买入信号 10
        if f.get('is_buy_signal'):
            score += 10

        f['score'] = round(score, 2)
        f['rule_score'] = round(score, 2)
        f['ml_prob'] = round(min(max(score / 100.0, 0.0), 1.0), 4)
        f['_pullback_diag'] = {
            'ma_align': f.get('ma_align'), 'vol_shrink': f.get('vol_shrink'),
            'rsi': f.get('rsi'), 'macd': f.get('macd'),
            'support_hold': f.get('support_hold'), 'pullback_days': pd_,
            'is_buy_signal': f.get('is_buy_signal'),
        }
    for c in candidates:
        assess_tradability(c)
    ranked = _sort_with_tradability(
        candidates, key_fn=lambda x: x.get('score') or 0, top_k=top_k)
    for i, c in enumerate(ranked):
        c['rank'] = i + 1
    return ranked


# ════════════════════════════════════════════
# 双层输出 v2：增强特征 / 市场统计 / 训练与排序引擎
# ════════════════════════════════════════════
# 主名单口径：预测日后 MAIN_HORIZON_DAYS 个交易日内最高价触及涨停价；
# 高置信口径：次日（D+1）最高价触及涨停价，OOF 校准门槛保证历史精度 ≥60%。
DUAL_NEW_KEYS = [
    'sector_limit_count', 'turnover_rate', 'prev_turnover_rate',
    'sealed_at_close', 'is_yizi', 'limit_distance', 'lu_count_10d',
    'lu_gene_60d', 'touch_gene_60d', 'pct_from_low60', 'pct_20d',
    'vol_ma5_ratio', 'mkt_limit_ma5', 'mkt_cont_ma5', 'mkt_bust_ma5',
    'mkt_limit_cnt', 'mkt_cont_rate', 'mkt_limit_chg',
    'sector_lu_ma5', 'sector_lu_chg',
]


def _dual_lgbm_factory():
    return LGBMClassifier(
        n_estimators=500, num_leaves=48, max_depth=8, min_child_samples=25,
        subsample=0.8, colsample_bytree=0.8, reg_lambda=1.0, reg_alpha=0.5,
        learning_rate=0.04, class_weight='balanced', random_state=42,
        n_jobs=-1, verbose=-1)


def _dual_gbdt_factory():
    return GradientBoostingClassifier(
        n_estimators=300, max_depth=3, learning_rate=0.04,
        subsample=0.85, random_state=42)


def _fit_time_probability_calibrator(X, y, fit_model, min_samples=MIN_CALIBRATION_SAMPLES):
    """Fit a small time-ordered Platt calibrator for the main probability.

    ``fit_model`` is called on the earlier part of the sample and its
    probabilities on the later part are used to fit the calibrator.  This
    keeps calibration out-of-sample and avoids making the ranking model
    itself depend on future labels.  A missing/degenerate calibration set
    deliberately falls back to the identity transform.
    """
    identity = {'model': None, 'method': 'identity', 'samples': 0}
    if not HAS_SKLEARN or len(y) < max(30, min_samples * 2):
        return identity
    cut = int(len(y) * 0.75)
    if cut < 20 or len(y) - cut < min_samples:
        return identity
    y_fit = np.asarray(y[cut:])
    if len(set(y_fit.tolist())) < 2 or len(set(np.asarray(y[:cut]).tolist())) < 2:
        return identity
    try:
        model = fit_model()
        model.fit(X[:cut], y[:cut])
        raw = model.predict_proba(X[cut:])[:, 1]
        calibrator = LogisticRegression(C=1.0, solver='lbfgs', random_state=42)
        calibrator.fit(np.asarray(raw, dtype=float).reshape(-1, 1), y_fit)
        return {'model': calibrator, 'method': 'platt', 'samples': int(len(y_fit))}
    except Exception:
        return identity


def _dual_pool_fn(conn, d, top_n=300, price_cache=None, sector_limit_map=None,
                  snapshot_cache=None, **kw):
    """双层训练候选：全涨停池（含创业板/科创板）。"""
    return rule_screen(conn, d, top_n=top_n, price_cache=price_cache,
                       sector_limit_map=sector_limit_map, snapshot_cache=snapshot_cache,
                       exclude_cyb=DUAL_EXCLUDE_CYB)


def _dual_first_board_fn(conn, d, top_n=300, price_cache=None, sector_limit_map=None,
                         snapshot_cache=None, **kw):
    """双层训练候选：首板池（s4 一进二）。"""
    return rule_screen_first_board(conn, d, top_n=top_n, price_cache=price_cache,
                                   sector_limit_map=sector_limit_map, snapshot_cache=snapshot_cache,
                                   exclude_cyb=DUAL_EXCLUDE_CYB)


def _market_regime_stats(price_cache, trading_days):
    """逐日市场统计：涨停数/连板(摸板)率/炸板率。

    只用当日与前一交易日数据，无前视。返回 {date: {...}}。
    """
    day_set = set(trading_days)
    by_close, by_high = defaultdict(dict), defaultdict(dict)
    for sym, rows in price_cache.items():
        for (d, o, h, l, cl, v, a) in rows:
            if d in day_set:
                by_close[d][sym] = float(cl)
                by_high[d][sym] = float(h)
    stats = {}
    for i, d in enumerate(trading_days):
        if i == 0:
            continue
        prev = trading_days[i - 1]
        lu_syms, bust = [], 0
        for sym, cl in by_close[d].items():
            pc = by_close[prev].get(sym)
            if not pc or pc <= 0:
                continue
            close_pct = (cl - pc) / pc * 100
            hi = by_high[d].get(sym, cl)
            hi_pct = (hi - pc) / pc * 100
            if close_pct >= 9.0:
                lu_syms.append((sym, pc))
            elif hi_pct >= 9.0:
                bust += 1
        cont = 0
        for sym, pc in lu_syms:
            hi = by_high[d].get(sym)
            if hi and pc > 0 and (hi - pc) / pc * 100 >= _get_limit_pct(sym) - 0.5:
                cont += 1
        total = len(lu_syms) + bust
        stats[d] = {
            'limit_count': len(lu_syms),
            'cont_rate': cont / len(lu_syms) if lu_syms else 0.0,
            'bust_rate': bust / total if total else 0.3,
        }
    return stats


def _add_dual_features(f, predict_date, price_cache, mkt_stats, sector_limit_map,
                       day_idx, trading_days):
    """在 rule_screen 基础特征上补充双层增强特征（无前视，只用 <= predict_date 数据）。"""
    sym = f['symbol']
    rows = [r for r in (price_cache.get(sym) or []) if r[0] <= predict_date]
    if len(rows) < 2:
        return False
    o, h, cl = float(rows[-1][1]), float(rows[-1][2]), float(rows[-1][4])
    eps = cl * 0.00001
    f['is_yizi'] = 1.0 if (abs(o - h) < eps and abs(o - rows[-1][3]) < eps and abs(o - cl) < eps) else 0.0
    f['sealed_at_close'] = 1.0 if cl > 0 and (h - cl) / cl <= 0.0005 else 0.0
    f['limit_distance'] = round((f.get('limit_pct') or 9.5) - (f.get('today_pct') or 0), 3)
    lp = f.get('limit_pct') or 9.5
    # 涨停基因：近60日涨停次数 / 摸板次数（含今日）
    cnt_lu = cnt_touch = 0
    for j in range(max(1, len(rows) - 60), len(rows)):
        pc = float(rows[j - 1][4])
        if pc > 0:
            cp = (float(rows[j][4]) - pc) / pc * 100
            hp = (float(rows[j][2]) - pc) / pc * 100
            if cp >= lp - 0.5:
                cnt_lu += 1
            if hp >= lp - 0.5:
                cnt_touch += 1
    f['lu_gene_60d'] = cnt_lu
    f['touch_gene_60d'] = cnt_touch
    f['lu_count_10d'] = cnt_lu if cnt_lu <= 10 else cnt_lu  # 与实验一致的原始计数
    # 位置特征
    lows60 = [float(r[3]) for r in rows[-60:]]
    low60 = min(lows60) if lows60 else 0.0
    f['pct_from_low60'] = round((cl - low60) / low60 * 100, 2) if low60 > 0 else 0.0
    if len(rows) >= 21:
        c20 = float(rows[-21][4])
        f['pct_20d'] = round((cl - c20) / c20 * 100, 2) if c20 > 0 else 0.0
    else:
        f['pct_20d'] = 0.0
    # 量能：今日量 / 5日均量
    vols = [float(r[5] or 0) for r in rows]
    avg5 = sum(vols[-6:-1]) / 5 if len(vols) >= 6 else 0
    f['vol_ma5_ratio'] = round(vols[-1] / avg5, 3) if avg5 > 0 else 1.0
    # 市场情绪特征（当日 + 近5日均线）
    i = day_idx.get(predict_date, -1)
    m = mkt_stats.get(predict_date) or {}
    f['mkt_limit_cnt'] = m.get('limit_count', 0)
    f['mkt_cont_rate'] = round(m.get('cont_rate', 0.0), 4)
    for src, key in (('limit_count', 'mkt_limit_ma5'), ('cont_rate', 'mkt_cont_ma5'),
                     ('bust_rate', 'mkt_bust_ma5')):
        vals = [(mkt_stats.get(trading_days[j]) or {}).get(src)
                for j in range(max(1, i - 4), i + 1) if j >= 0]
        vals = [v for v in vals if v is not None]
        f[key] = round(sum(vals) / len(vals), 4) if vals else 0.0
    if i >= 1:
        p = (mkt_stats.get(trading_days[i - 1]) or {}).get('limit_count') or 1
        f['mkt_limit_chg'] = round(m.get('limit_count', 0) / p - 1.0, 4)
    else:
        f['mkt_limit_chg'] = 0.0
    # 板块动量：板块涨停数5日均值 / 环比
    sector = f.get('sector')
    cnts = []
    for j in range(max(0, i - 4), i + 1):
        if j < 0:
            continue
        sm = sector_limit_map.get(trading_days[j], {}) if sector_limit_map else {}
        cnts.append(sm.get(sector, 0) if sector else 0)
    f['sector_lu_ma5'] = round(sum(cnts) / len(cnts), 2) if cnts else 0.0
    f['sector_lu_chg'] = round(cnts[-1] / cnts[-2] - 1.0, 3) if len(cnts) >= 2 and cnts[-2] > 0 else 0.0
    return True


def _touch_label(f, trading_days, i, horizon, hi_map):
    """标签：trading_days[i] 后 horizon 个交易日内最高价触及涨停价 → 1；数据缺失返回 None。"""
    close = f.get('close') or 0
    if close <= 0:
        return None
    window = trading_days[i + 1: i + 1 + horizon]
    if not window:
        return None
    sym = f['symbol']
    limit_pct = f.get('limit_pct') or _get_limit_pct(sym)
    miss = False
    for d in window:
        hi = hi_map.get((sym, d))
        if hi is None:
            miss = True
            continue
        if (hi - close) / close * 100 >= limit_pct - 0.5:
            return 1
    return None if miss else 0


def _unfillable_label(f, trading_days, i, open_map):
    """标签：D+1 开盘即涨停（开盘涨幅 ≥ 涨停阈值-0.5）→ 1，可正常买入 → 0，缺数据 None。"""
    close = f.get('close') or 0
    if close <= 0 or i + 1 >= len(trading_days):
        return None
    op = open_map.get((f['symbol'], trading_days[i + 1]))
    if op is None or op <= 0:
        return None
    limit_pct = f.get('limit_pct') or _get_limit_pct(f['symbol'])
    return 1 if (op - close) / close * 100 >= limit_pct - 0.5 else 0


def _build_dual_training_set(conn, end_date, candidate_fn, price_cache, snapshot_cache,
                             sector_limit_map, train_days=ML_TRAIN_DAYS_DUAL):
    """构建双层训练样本：每样本带 次日摸板(y1) / N日内摸板(yN) / D+1买不进(yUN) 标签。

    返回 [(feat, y1, yN, yUN), ...]（按日升序）或 None。
    """
    c = conn.cursor()
    trading_days = _calendar_window(conn, end_date, train_days + 30)
    if len(trading_days) < 30:
        return None
    day_idx = {d: i for i, d in enumerate(trading_days)}
    mkt_stats = _market_regime_stats(price_cache, trading_days)
    hi_map = {}
    open_map = {}
    for sym, rows in price_cache.items():
        for r in rows:
            hi_map[(sym, r[0])] = float(r[2])
            if r[1] is not None and float(r[1]) > 0:
                open_map[(sym, r[0])] = float(r[1])
    samples = []
    for i in range(20, len(trading_days) - MAIN_HORIZON_DAYS):
        today = trading_days[i]
        cands = candidate_fn(conn, today, top_n=300, price_cache=price_cache,
                             sector_limit_map=sector_limit_map, snapshot_cache=snapshot_cache)
        for f in cands:
            if not _add_dual_features(f, today, price_cache, mkt_stats, sector_limit_map,
                                      day_idx, trading_days):
                continue
            y1 = _touch_label(f, trading_days, i, 1, hi_map)
            if y1 is None:
                continue
            yN = _touch_label(f, trading_days, i, MAIN_HORIZON_DAYS, hi_map)
            if yN is None:
                continue
            yUN = _unfillable_label(f, trading_days, i, open_map)
            if yUN is None:
                continue
            samples.append((f, y1, yN, yUN))
    if len(samples) < 50 or sum(s[2] for s in samples) < 10:
        return None
    return samples


_DUAL_ENGINE_CACHE = {}


def _get_dual_engine(conn, predict_date, pool_kind, price_cache=None, snapshot_cache=None,
                     sector_limit_map=None, candidate_fn=None):
    """构建（带进程内缓存）双层引擎：训练样本/中位数/主模型/高置信模型与门槛。

    pool_kind: 'full'（全涨停池，s1/s2/s3/s5 共用）或 'first_board'（首板池，s4）。
    同一预测日同一池只训练一次，各策略复用，仅排序方式不同。
    """
    key = (predict_date, pool_kind)
    if key in _DUAL_ENGINE_CACHE:
        return _DUAL_ENGINE_CACHE[key]
    engine = None
    if HAS_SKLEARN and candidate_fn is not None:
        try:
            c = conn.cursor()
            c.execute("SELECT date(?, '-' || ? || ' days')",
                      (predict_date, ML_TRAIN_DAYS_DUAL + DUAL_CACHE_BACK_DAYS))
            wstart = c.fetchone()[0]
            if price_cache is None:
                price_cache = _fetch_price_window(conn, wstart, predict_date)
            if sector_limit_map is None:
                sector_limit_map = _sector_limit_counts_batch(conn, wstart, predict_date)
            if snapshot_cache is None:
                snapshot_cache = _fetch_snapshot_window(conn, wstart, predict_date)
            samples = _build_dual_training_set(
                conn, predict_date, candidate_fn, price_cache, snapshot_cache, sector_limit_map)
            if samples is not None:
                feats = [s[0] for s in samples]
                medians = {k: _median([f.get(k) for f in feats]) for k in DUAL_FEATURE_KEYS}
                X, _ = _impute_matrix(feats, DUAL_FEATURE_KEYS, medians)
                X = np.nan_to_num(np.array(X, dtype=float), nan=0.0)
                y1 = np.array([s[1] for s in samples])
                yN = np.array([s[2] for s in samples])
                yUN = np.array([s[3] for s in samples])

                # Calibrate the main (D+5) ensemble on a later time slice.
                # The final ranking models below are still trained on all
                # samples; calibration only changes probability scale.
                main_calibrator = _fit_time_probability_calibrator(
                    X, yN, _dual_gbdt_factory)

                def _fit(model, X_, y_):
                    try:
                        sw = compute_sample_weight('balanced', y_)
                        model.fit(X_, y_, sample_weight=sw)
                    except Exception:
                        model.fit(X_, y_)
                    return model

                # 高置信模型（次日摸板，GBDT）+ 时间切分 OOF 校准门槛
                hc_model, hc_threshold = None, HC_FALLBACK_THRESHOLD
                cut = int(len(samples) * 0.75)
                if cut >= 50 and sum(y1[:cut]) >= 5 and sum(y1[cut:]) >= 5:
                    try:
                        m_of = _fit(_dual_gbdt_factory(), X[:cut], y1[:cut])
                        p_cal = m_of.predict_proba(X[cut:])[:, 1]
                        pairs = sorted(zip(p_cal, y1[cut:]), reverse=True)
                        chosen = None
                        for k in range(len(pairs)):
                            sel = pairs[:k + 1]
                            prec = sum(x[1] for x in sel) / len(sel)
                            if prec < HC_TARGET_PRECISION:
                                break
                            if len(sel) >= HC_MIN_SAMPLES:
                                chosen = sel[-1][0]
                        if chosen is not None:
                            hc_threshold = max(0.30, min(0.95, float(chosen)))
                    except Exception:
                        pass
                if len(set(y1.tolist())) > 1:
                    hc_model = _fit(_dual_gbdt_factory(), X, y1)

                # 主模型（N日内摸板）
                main_lgbm = None
                main_gbdt = None
                if len(set(yN.tolist())) > 1:
                    main_lgbm = _fit(_dual_lgbm_factory(), X, yN)
                    main_gbdt = _fit(_dual_gbdt_factory(), X, yN)

                # 买不进模型（D+1 开盘即涨停）：不做 balanced 加权——那是给分类
                # 边界用的，会把概率整体抬高一档；这里要的是校准过的风险值。
                unfill_model = None
                if len(set(yUN.tolist())) > 1 and int(yUN.sum()) >= 5:
                    try:
                        unfill_model = _dual_gbdt_factory()
                        unfill_model.fit(X, yUN)
                    except Exception:
                        unfill_model = None

                engine = {
                    'predict_date': predict_date,
                    'pool_kind': pool_kind,
                    'price_cache': price_cache,
                    'snapshot_cache': snapshot_cache,
                    'sector_limit_map': sector_limit_map,
                    'trading_days': None,   # 占位，下面回填
                    'mkt_stats': None,
                    'day_idx': None,
                    'medians': medians,
                    'hc_model': hc_model,
                    'hc_threshold': hc_threshold,
                    'main_lgbm': main_lgbm,
                    'main_gbdt': main_gbdt,
                    'main_calibrator': main_calibrator.get('model'),
                    'calibration_method': main_calibrator.get('method', 'identity'),
                    'calibration_samples': main_calibrator.get('samples', 0),
                    'unfill_model': unfill_model,
                    'n_train': len(samples),
                }
                # 回填当日特征所需的上下文（用训练窗口的交易日/统计）
                trading_days = _calendar_window(
                    conn, predict_date, ML_TRAIN_DAYS_DUAL + 30)
                engine['trading_days'] = trading_days
                engine['day_idx'] = {d: i for i, d in enumerate(trading_days)}
                engine['mkt_stats'] = _market_regime_stats(price_cache, trading_days)
        except Exception:
            engine = None
    # 回测/调度逐日生成时缓存会无限膨胀（每引擎持有全窗口行情缓存），
    # 只保留最近一个预测日的引擎。
    for k in [k for k in _DUAL_ENGINE_CACHE if k[0] != predict_date]:
        _DUAL_ENGINE_CACHE.pop(k, None)
    _DUAL_ENGINE_CACHE[key] = engine
    return engine


def _dual_mark_probs(engine, cands, predict_date):
    """对候选补增强特征，并附上 5日摸板概率（LGBM/集成）与高置信（次日）概率。"""
    if engine is None:
        return []
    feas = []
    for f in cands:
        if _add_dual_features(f, predict_date, engine['price_cache'], engine['mkt_stats'],
                              engine['sector_limit_map'], engine['day_idx'], engine['trading_days']):
            feas.append(f)
    if not feas:
        return []
    Xp, _ = _impute_matrix(feas, DUAL_FEATURE_KEYS, engine['medians'])
    Xp = np.nan_to_num(np.array(Xp, dtype=float), nan=0.0)
    p_lgbm = (engine['main_lgbm'].predict_proba(Xp)[:, 1]
              if engine.get('main_lgbm') is not None else np.zeros(len(feas)))
    p_gbdt = (engine['main_gbdt'].predict_proba(Xp)[:, 1]
              if engine.get('main_gbdt') is not None else p_lgbm)
    hc_p = (engine['hc_model'].predict_proba(Xp)[:, 1]
            if engine.get('hc_model') is not None else np.zeros(len(feas)))
    un_p = (engine['unfill_model'].predict_proba(Xp)[:, 1]
            if engine.get('unfill_model') is not None else None)
    un_list = un_p if un_p is not None else [None] * len(feas)
    raw_main = (p_lgbm + p_gbdt) / 2.0
    calibrator = engine.get('main_calibrator')
    if calibrator is not None:
        try:
            main_p = calibrator.predict_proba(
                np.asarray(raw_main, dtype=float).reshape(-1, 1))[:, 1]
        except Exception:
            main_p = raw_main
    else:
        main_p = raw_main
    for f, a, raw_b, b, hp, un in zip(feas, p_lgbm, raw_main, main_p, hc_p, un_list):
        f['p_touch5d_lgbm'] = round(float(a), 4)
        f['p_touch5d_raw'] = round(float(raw_b), 4)
        f['p_touch5d'] = round(float(b), 4)
        f['hc_prob'] = round(float(hp), 4)
        if un is not None:
            f['p_unfillable'] = round(float(un), 4)
        # 可买性评估：规则校准 + 模型概率融合（此处标 p_unfillable 后重算）
        assess_tradability(f)
    return feas


def _dual_mark_high_confidence(engine, ranked):
    """按高置信门槛 + 强延续形态直通，标注 high_confidence。"""
    if engine is None or not ranked:
        return ranked
    thr = engine.get('hc_threshold') or HC_FALLBACK_THRESHOLD
    for f in ranked:
        hc = 1 if (f.get('hc_prob') or 0) >= thr else 0
        if _is_strong_continuation(f):
            hc = 1
            f['strong_rule'] = 1
        f['high_confidence'] = hc
        f['hc_threshold'] = round(float(thr), 4)
        f.setdefault('ml_prob', f.get('p_touch5d'))
    return ranked


def _ml_rank_dual(engine, candidates, predict_date, top_k, main_key='p_touch5d'):
    """双层排序：主名单固定 Top-K，可买性分区（可买组按 p_trade 降序在前）。

    p_trade = 主口径概率 × 可成交概率 = main_key × (1 - unfill_risk)：既算「会不会
    摸板」也算「买不买得进」。观察组（unfillable）降级到名单尾部，默认不下单。
    """
    if not candidates:
        return []
    if engine is None:
        return _rule_fallback(candidates, top_k)
    feas = _dual_mark_probs(engine, candidates, predict_date)
    if not feas:
        return _rule_fallback(candidates, top_k)
    for f in feas:
        f['ml_prob'] = f.get('p_touch5d')
        f['score'] = f.get(main_key) or 0
        f['p_trade'] = round((f.get(main_key) or 0) * (1 - (f.get('unfill_risk') or 0)), 4)
    ranked = _sort_with_tradability(
        feas,
        key_fn=lambda x: x.get('p_trade') or 0,       # 可买组：可交易概率
        watch_key_fn=lambda x: x.get(main_key) or 0,  # 观察组：纯摸板概率
        top_k=top_k)
    ranked = _dual_mark_high_confidence(engine, ranked)
    for i, c in enumerate(ranked):
        c['rank'] = i + 1
    return ranked


# ════════════════════════════════════════════
# 多策略框架：特征分组 / 字段说明 / 策略元信息
# ════════════════════════════════════════════
# 策略1（经典 RF/LGBM）特征
# 统一特征集：基础量价特征由 qfq_daily 派生；新增 market_limit_rate(市场情绪率)与
# circ_mc_log(流通市值对数)以捕捉大盘环境与资金偏好（缺失由 _impute_matrix 中位数填充）。
# 关键强信号：prev_gap(高开, 封板次日续板最强)、vol_ratio(缩量)、amount_log(小盘容量)、
# never_opened(封板强度)、amplitude(开板幅度)、circ_mc_log(小盘更易连板)。
FEATURE_KEYS = [
    'consec_boards', 'is_first_board', 'vol_ratio', 'amount_log',
    'prev_gap', 'never_opened', 'amplitude', 'pct_5d', 'pct_10d',
    'rsi', 'dist_to_high', 'today_pct', 'market_limit_count', 'limit_pct',
    'market_limit_rate', 'circ_mc_log',
]

# 策略3（GBDT 增强）使用同一特征集（历史一致，避免 NaN 特征拖垮模型）
FEATURE_KEYS_ENHANCED = FEATURE_KEYS

# 策略4（一进二·首板连板）使用同一特征集
FEATURE_KEYS_FIRST2 = FEATURE_KEYS

# 双层 v2 特征集：基础特征 + 增强特征（基因/市场情绪/板块动量/位置/量能）
DUAL_FEATURE_KEYS = FEATURE_KEYS + DUAL_NEW_KEYS

# 落库保存的全部特征
ALL_FEATURE_KEYS = [
    'today_pct', 'consec_boards', 'is_first_board', 'vol_ratio',
    'turnover_rate', 'circ_mc_log', 'amplitude', 'never_opened',
    'prev_gap', 'rsi', 'dist_to_high', 'pct_5d', 'pct_10d',
    'market_limit_count', 'market_limit_rate', 'sector_limit_count',
    'amount_log', 'prev_turnover_rate', 'sector', 'today_volume',
]

# 数据字段说明（前端展示）
FIELD_DOCS = [
    {'key': 'today_pct', 'label': '当日涨幅%', 'source': 'qfq_daily 计算', 'desc': '当日相对昨收的涨幅，用于确认涨停'},
    {'key': 'consec_boards', 'label': '连板数', 'source': '计算', 'desc': '连续涨停天数，越高越强势'},
    {'key': 'is_first_board', 'label': '是否首板', 'source': '计算', 'desc': '1=首板，0=连板；首板与高位板逻辑不同'},
    {'key': 'vol_ratio', 'label': '量比', 'source': '计算', 'desc': '今日成交量 / 前5日均量，反映放量程度'},
    {'key': 'turnover_rate', 'label': '换手率%', 'source': 'daily_snapshot', 'desc': '当日换手率，反映资金参与度（缺失按中位数填充）'},
    {'key': 'circ_mc_log', 'label': '流通市值(对数)', 'source': 'daily_snapshot', 'desc': 'log10(流通市值)，中小盘更易连板'},
    {'key': 'amplitude', 'label': '振幅%', 'source': 'daily_snapshot/计算', 'desc': '(最高-最低)/昨收，反映当日波动'},
    {'key': 'never_opened', 'label': '封板强度', 'source': '计算', 'desc': '1=全天未开板(最低≈收盘)，封板越强续板概率越高'},
    {'key': 'prev_gap', 'label': '高开幅度%', 'source': '计算', 'desc': '今开相对昨收的跳空幅度，反映资金抢筹'},
    {'key': 'rsi', 'label': 'RSI(14)', 'source': '计算', 'desc': '相对强弱指标，衡量超买超卖'},
    {'key': 'dist_to_high', 'label': '距20日高%', 'source': '计算', 'desc': '收盘距20日最高价的比例，判断位置高低'},
    {'key': 'pct_5d', 'label': '5日涨幅%', 'source': '计算', 'desc': '近5日累计涨幅，反映中期动量'},
    {'key': 'pct_10d', 'label': '10日涨幅%', 'source': '计算', 'desc': '近10日累计涨幅'},
    {'key': 'market_limit_count', 'label': '全市场涨停数', 'source': '计算', 'desc': '当日全市场涨停家数，衡量市场情绪/赚钱效应'},
    {'key': 'market_limit_rate', 'label': '市场情绪率', 'source': '计算', 'desc': '涨停家数 / 全市场股票总数，标准化市场情绪（不同股票基数下可比）'},
    {'key': 'sector_limit_count', 'label': '板块涨停数', 'source': '计算', 'desc': '当日同板块内涨停股数量，板块效应越强连板概率越高'},
    {'key': 'amount_log', 'label': '成交额(对数)', 'source': 'qfq_daily', 'desc': 'log10(当日成交额)，反映资金容量与封单力度'},
    {'key': 'prev_turnover_rate', 'label': '前日换手率%', 'source': 'daily_snapshot', 'desc': '首板前一日换手率，低位换手续板更稳'},
    {'key': 'sector', 'label': '板块', 'source': 'daily_snapshot', 'desc': '所属行业/概念板块，板块效应越强连板概率越高'},
    {'key': 'today_volume', 'label': '成交量(手)', 'source': 'qfq_daily', 'desc': '当日成交量（手），反映资金参与规模'},
    {'key': 'p_touch5d', 'label': '5日摸板概率', 'source': '模型', 'desc': '集成模型预测的「未来5个交易日内最高价触及涨停价」概率，主名单排序依据'},
    {'key': 'hc_prob', 'label': '次日摸板概率', 'source': '模型', 'desc': 'GBDT 模型预测的「次日最高价触及涨停价」概率，高置信子集排序依据'},
    {'key': 'high_confidence', 'label': '高置信', 'source': '模型+规则', 'desc': '1=高置信子集（次日摸板概率≥OOF校准门槛，或未开板+2连板强延续形态直通），历史精度≥60%'},
    {'key': 'actual_d1_touch', 'label': '次日摸板', 'source': '验证', 'desc': '次日是否摸板：1=命中，0=未命中，-1=数据缺失/未验证（高置信子集验证口径）'},
    {'key': 'tradability', 'label': '可买性', 'source': '规则校准+模型', 'desc': 'buyable=可买 / caution=有一定买不进风险 / unfillable=大概率开盘即涨停（连板·封死），归入观察名单'},
    {'key': 'unfill_risk', 'label': '买不进风险', 'source': '规则校准+模型', 'desc': 'D+1 开盘即涨停（挂单成交不了）的概率估计（0~1），历史分档校准值与 unfillable 模型融合'},
    {'key': 'p_trade', 'label': '可交易概率', 'source': '模型', 'desc': '主口径概率 ×(1-买不进风险) = 「买得进且随后摸板」概率，可买组排序依据'},
    {'key': 'actual_d1_fillable', 'label': '次日可买进', 'source': '验证', 'desc': '1=D+1 开盘未涨停、挂单可成交；0=开盘即涨停买不进；-1=未验证'},
    {'key': 'actual_tradeable_hit', 'label': '可交易命中', 'source': '验证', 'desc': '1=买得进 且 窗口内摸板（真实可参与且命中）；买不进的票即使摸板也不计'},
]

# 策略元信息（前端展示 + 逻辑说明）。
# 双层 v2：s1-s4 每日固定输出 Top-50 主名单（5 日内摸板口径，前向验证 ~52%），
# 其中标注高置信子集（次日摸板，OOF 校准 ≥60%，强延续形态直通 ~85%）。
STRATEGIES = [
    {
        'id': 's1',
        'name': '策略1·机器学习(LightGBM)',
        'type': 'ml',
        'summary': '双层输出：主名单固定 Top-50（LightGBM 预测 5 日内摸板概率排序）；高置信子集按次日摸板概率 OOF 校准门槛标注（≥60%）。',
        'logic': [
            '候选池：当日涨停且非 ST、非次新的股票（含创业板/科创板，双层 v2 起全池）',
            '主名单：LightGBM(500树/深度8/类别平衡加权) + 21维特征（含涨停基因/市场情绪/板块动量），过去120天滚动训练，固定输出 Top-50',
            '主口径：预测日后 5 个交易日内最高价触及涨停价（前向验证 ~52%，基础率 45.7%）',
            '可买性分区：可买组（按「可交易概率」排序）在前，连板/封死等开盘大概率买不进的票归入观察名单降级展示',
            '高置信：GBDT 次日摸板模型概率 ≥ OOF 校准门槛（目标 65%，实测 ≥60%）；「未开板+2连板以上」强延续形态直通（历史 ~85%）',
        ],
    },
    {
        'id': 's2',
        'name': '策略2·龙头动量(规则·增强版)',
        'type': 'rule',
        'summary': '双层输出：主名单固定 Top-50（龙头动量规则打分排序）；高置信子集复用共享次日置信引擎标注。',
        'logic': [
            '候选池：当日涨停且非 ST、非次新的股票（含创业板/科创板）',
            '主名单：动态连板阈值、量比对数衰减、高开低走惩罚、炸板率调节的纯规则加权打分，固定输出 Top-50',
            '主口径：预测日后 5 个交易日内最高价触及涨停价',
            '可买性分区：可买组在前、观察名单（开盘大概率买不进）在后；组内按龙头动量分排序',
            '高置信：共享 GBDT 次日摸板概率门槛（OOF 校准）+ 强延续形态直通（历史 ~85%）',
        ],
    },
    {
        'id': 's3',
        'name': '策略3·低位首板资金(GBDT)',
        'type': 'ml',
        'summary': '双层输出：主名单固定 Top-50（LGBM+GBDT 集成预测 5 日内摸板概率）；高置信子集按次日摸板概率 OOF 校准门槛标注。',
        'logic': [
            '候选池：当日涨停且非 ST、非次新的股票（含创业板/科创板）',
            '主名单：LightGBM + GradientBoosting 概率集成排序（实验实测优于单模型），固定输出 Top-50',
            '主口径：预测日后 5 个交易日内最高价触及涨停价（前向验证 ~52.4%）',
            '可买性分区：可买组（按可交易概率排序）在前，买不进风险高的票归入观察名单',
            '高置信：GBDT 次日摸板概率 ≥ OOF 校准门槛（实测 ≥60%）；强延续形态直通（历史 ~85%）',
        ],
    },
    {
        'id': 's4',
        'name': '策略4·一进二连板(GBDT)',
        'type': 'ml',
        'summary': '双层输出：首板池固定 Top-50（LGBM+GBDT 集成预测 5 日内摸板）；高置信子集按次日连板概率 OOF 校准门槛标注。',
        'logic': [
            '候选池：当日涨停且为【首板】(连板数=1) 的非 ST/非次新股（含创业板/科创板）',
            '主名单：首板池独立训练的集成模型排序，固定输出 Top-50',
            '主口径：预测日后 5 个交易日内最高价触及涨停价',
            '可买性分区：可买组在前、观察名单在后（封死首板仍有 ~29% 概率次日开盘即涨停）',
            '高置信：次日连板概率 ≥ OOF 校准门槛（实测 ≥60%）',
        ],
    },
    {
        'id': 's5',
        'name': '策略5·涨停基因回调低吸(规则)',
        'type': 'rule',
        'summary': '找近期涨停基因、当前缩量回调未再涨停的主板股，按均线多头+缩量+RSI+MACD+支撑评分，等回踩低吸博二波；输出固定 Top-50。',
        'logic': [
            '候选池：近 ~10 交易日出现过涨停（涨停基因）、今日未再涨停、市值 20~100 亿、MA5>MA10>MA20、RSI(14)40~55、MACD 零轴上方的非ST/非次新股',
            '主名单：规则加权评分（满分~100）排序，固定输出 Top-50',
            '主口径：预测日后 5 个交易日内最高价较预测日收盘最大涨幅 ≥5%（反弹达标）',
            '可买性分区：回调股买不进风险低，仍按同一规则分区（观察名单默认不下单）',
            '高置信：共享次日摸板概率引擎标注（回调股为跨池近似，仅供参考）',
            '风控：止损 -3%、止盈 5~8%；纯规则打分，无需训练，稳定可解释',
        ],
    },
]


def list_strategies():
    """返回策略元信息（供前端展示与选择）。"""
    return [{k: s[k] for k in ('id', 'name', 'type', 'summary', 'logic')} for s in STRATEGIES]


def get_field_docs():
    """返回数据字段说明（供前端展示）。"""
    return FIELD_DOCS


def valid_strategy(strategy):
    return strategy if any(s['id'] == strategy for s in STRATEGIES) else DEFAULT_STRATEGY


# ════════════════════════════════════════════
# ML 排序（通用）
# ════════════════════════════════════════════
def _median(vals):
    vals = sorted(v for v in vals if v is not None)
    if not vals:
        return 0.0
    n = len(vals)
    return vals[n // 2] if n % 2 else (vals[n // 2 - 1] + vals[n // 2]) / 2


def _impute_matrix(feat_dicts, feature_keys, medians=None):
    """按中位数填充缺失特征，返回 (矩阵, medians)。"""
    if medians is None:
        medians = {k: _median([f.get(k) for f in feat_dicts]) for k in feature_keys}
    matrix = [[(f.get(k) if f.get(k) is not None else medians[k]) for k in feature_keys]
              for f in feat_dicts]
    return matrix, medians


def _rule_fallback(candidates, top_k):
    """无 sklearn 或训练不足时的规则兜底排序（同样按可买性分区）。"""
    for c in candidates:
        assess_tradability(c)
    ranked = _sort_with_tradability(
        candidates, key_fn=lambda x: x['rule_score'], top_k=top_k)
    for i, c in enumerate(ranked):
        c['score'] = c['rule_score']
        c['rank'] = i + 1
        c.setdefault('ml_prob', None)
    return ranked


def _build_training_set(conn, end_date, feature_keys, train_days=ML_TRAIN_DAYS,
                        candidate_fn=None, label_next=True,
                        price_cache=None, snapshot_cache=None, sector_limit_map=None):
    """构建训练集：过去 N 天的涨停股 + 实际涨停标签。

    Args:
        candidate_fn: 候选提供函数；默认 rule_screen（当日涨停，预测次日）。
        label_next: True=标签为候选日次日涨停（续板）；
                    False=候选为「前一交易日首板」、标签为候选日当天涨停（一进二）。
        price_cache/snapshot_cache/sector_limit_map: 预计算的全区间缓存（回测时一次性传入，
            避免每个回测日重复拉取，大数据量库上极慢）。

    返回 (X, y, medians) 或 None。
    """
    if not HAS_SKLEARN:
        return None
    if candidate_fn is None:
        candidate_fn = rule_screen

    c = conn.cursor()
    trading_days = _calendar_window(conn, end_date, train_days + 30)
    if len(trading_days) < 30:
        return None

    # 批量拉取行情/板块/快照到内存（未提供缓存时才构建，回测时由调用方一次性传入）
    wstart = trading_days[0]
    if price_cache is None:
        price_cache = _fetch_price_window(conn, wstart, end_date)
    if sector_limit_map is None:
        sector_limit_map = _sector_limit_counts_batch(conn, wstart, end_date)
    if snapshot_cache is None:
        snapshot_cache = _fetch_snapshot_window(conn, wstart, end_date)

    feat_dicts, y = [], []
    # 训练标签必须与线上验证口径一致：均为 D+1 盘中触及涨停。
    # 原先的三日窗口会把 D+2/D+3 的反包当作正样本，直接稀释次日预测准确率。
    LABEL_HORIZON = 1
    for i in range(20, len(trading_days) - LABEL_HORIZON):
        today = trading_days[i]
        if label_next:
            cands = candidate_fn(conn, today, top_n=50, price_cache=price_cache,
                                 sector_limit_map=sector_limit_map,
                                 snapshot_cache=snapshot_cache)
            # 标签窗口：未来 LABEL_HORIZON 个交易日
            label_days = trading_days[i + 1: i + 1 + LABEL_HORIZON]
        else:
            # 一进二：候选=今日(预测日)前一交易日的首板，标签=今日是否连板
            cands = candidate_fn(conn, today, top_n=300, price_cache=price_cache,
                                 sector_limit_map=sector_limit_map,
                                 snapshot_cache=snapshot_cache)
            label_days = [today]
        if not label_days:
            continue
        for f in cands:
            c2 = conn.cursor()
            # 取标签窗口内所有交易日的最高价，取 max 作为摸板判定
            placeholders = ','.join('?' * len(label_days))
            c2.execute(
                f"SELECT MAX(high) FROM qfq_daily WHERE symbol=? AND date IN ({placeholders})",
                [f['symbol']] + list(label_days),
            )
            row = c2.fetchone()
            if not row or row[0] is None:
                continue
            limit_pct = _get_limit_pct(f['symbol'])
            if f['close'] > 0:
                max_high = float(row[0])
                # 标签：窗口内最高价触及涨停价即视为连板成功（一字板/高开秒板/盘中摸板/断板反包）
                max_pct = (max_high - f['close']) / f['close'] * 100
            else:
                continue
            feat_dicts.append(f)
            y.append(1 if max_pct >= limit_pct - 0.5 else 0)

    if len(feat_dicts) < 50 or sum(y) < 10:
        return None

    X, medians = _impute_matrix(feat_dicts, feature_keys)
    return np.nan_to_num(np.array(X, dtype=float), nan=0.0), np.array(y), medians


def _calibrated_probability_threshold(conn, strategy, baseline=MIN_PROB_DEFAULT):
    """用已验证预测校准概率门槛，优先满足 80% 的历史精度目标。

    只使用当前策略已验证的历史记录，避免把其它策略的表现混入。若样本不足或没有
    阈值达到目标，则直接使用各策略前向验证得到的 baseline 门槛；
    调用方不会为了凑满 Top K 而补入低置信候选。这个门槛是风险控制，
    不构成对未来命中率的保证。
    """
    try:
        rows = conn.execute(
            "SELECT features_json, actual_limit_up FROM limit_up_predictions "
            "WHERE strategy=? AND actual_limit_up IN (0, 1) "
            "ORDER BY predict_date DESC LIMIT 500",
            (strategy,),
        ).fetchall()
    except Exception:
        rows = []

    samples = []
    for features_json, actual in rows:
        try:
            features = json.loads(features_json or '{}')
            # 旧记录是“三日内摸板”训练口径，不能拿来校准新的 D+1 模型。
            prob = features.get('ml_prob')
            if features.get('prediction_objective') == PREDICTION_OBJECTIVE and prob is not None:
                samples.append((float(prob), int(actual)))
        except (TypeError, ValueError, json.JSONDecodeError):
            continue

    if len(samples) < MIN_CALIBRATION_SAMPLES:
        return baseline

    # 选择满足目标精度的最低阈值，以在准确率和覆盖数之间取得可审计的平衡。
    qualified = []
    for threshold in sorted({p for p, _ in samples if p >= baseline}):
        selected = [hit for prob, hit in samples if prob >= threshold]
        if len(selected) >= MIN_CALIBRATION_SAMPLES and sum(selected) / len(selected) >= TARGET_PRECISION:
            qualified.append(threshold)
    return max(baseline, min(qualified)) if qualified else baseline


def _ml_rank(conn, candidates, predict_date, feature_keys, model_factory, ml_weight, top_k,
             strategy=DEFAULT_STRATEGY, train_candidate_fn=None, train_label_next=True, min_prob=MIN_PROB_DEFAULT,
             strong_rule=None,
             price_cache=None, snapshot_cache=None, sector_limit_map=None):
    """通用 ML 排序：训练指定模型，预测候选涨停概率，综合规则分排序。

    命中率优化：
      - 类别不平衡加权（balanced sample_weight），缓解续板标签稀缺
      - 概率门槛 min_prob：仅保留模型较有信心的标的，提升 Precision
      - 强规则直通 strong_rule：满足高精度形态（如未开板+2连板）的候选
        无视概率门槛直接入选；其余按门槛过滤
    """
    if not candidates:
        return []
    if not HAS_SKLEARN:
        return _rule_fallback(candidates, top_k)

    train_data = _build_training_set(
        conn, predict_date, feature_keys,
        candidate_fn=train_candidate_fn, label_next=train_label_next,
        price_cache=price_cache, snapshot_cache=snapshot_cache,
        sector_limit_map=sector_limit_map,
    )
    if train_data is None:
        return _rule_fallback(candidates, top_k)

    X_train, y_train, medians = train_data
    model = model_factory()
    if len(set(y_train)) > 1 and sum(y_train) > 0:
        try:
            sw = compute_sample_weight('balanced', y_train)
            model.fit(X_train, y_train, sample_weight=sw)
        except Exception:
            model.fit(X_train, y_train)
    else:
        model.fit(X_train, y_train)

    X_pred, _ = _impute_matrix(candidates, feature_keys, medians)
    X_pred = np.nan_to_num(np.array(X_pred, dtype=float), nan=0.0)
    probs = model.predict_proba(X_pred)[:, 1]

    max_rule = max(x['rule_score'] for x in candidates) or 1
    for i, c in enumerate(candidates):
        c['ml_prob'] = round(float(probs[i]), 4)
        rule_norm = c['rule_score'] / max_rule
        c['score'] = round(c['ml_prob'] * ml_weight + rule_norm * (1 - ml_weight), 4)

    ranked = sorted(candidates, key=lambda x: x['score'], reverse=True)
    # Top K 是上限而非配额。过去的“低置信补足”会显著拉低命中率，现改为严格门控。
    calibrated_min_prob = _calibrated_probability_threshold(conn, strategy, min_prob)

    def _passes(c):
        if c['ml_prob'] is not None and c['ml_prob'] >= calibrated_min_prob:
            return True
        # 强延续形态直通（历史精度 ~85%，高于任何概率门槛能达到的水平）
        if strong_rule is not None and strong_rule(c):
            c['strong_rule'] = 1
            return True
        return False

    passed = [c for c in ranked if _passes(c)]
    # 可买性分区：可买组在前（组内仍按综合分降序），买不进票降级到尾部
    for c in passed:
        assess_tradability(c)
    final = _sort_with_tradability(
        passed, key_fn=lambda x: x.get('score') or 0, top_k=top_k)
    for c in final:
        c['confidence_threshold'] = round(calibrated_min_prob, 4)
    for i, c in enumerate(final):
        c['rank'] = i + 1
    return final


# ── 策略2 辅助：动态连板阈值 / 炸板率 ──
def _recent_trading_days(conn, end_date, n):
    """返回 end_date 之前（含 end_date）的 n 个交易日列表（升序）。"""
    c = conn.cursor()
    c.execute(
        "SELECT date FROM qfq_daily WHERE date <= ? GROUP BY date ORDER BY date DESC LIMIT ?",
        (end_date, n),
    )
    days = [r[0] for r in c.fetchall()]
    return list(reversed(days))


def _avg_max_boards_5d(conn, predict_date):
    """近 5 个交易日「市场最高连板数」平均值（动态连板阈值）。

    牛市该值可能 6~7（高标活跃），熊市 3~4（无人接力），用于让连板衰减阈值跟随市场风格。
    """
    days = _recent_trading_days(conn, predict_date, 5)
    if not days:
        return 4.0  # 默认值
    # 对每个交易日，找出当日涨停股的最高 consec_boards
    # 复用 _extract_features 计算连板数代价较高，这里用近似：
    # 统计当日涨停股，再用其历史连板数估算（连续 N 日都涨停 = N 板）
    c = conn.cursor()
    max_boards_per_day = []
    for d in days:
        prev = _prev_trading_day(conn, d)
        if not prev:
            continue
        # 当日涨停股
        c.execute(
            "SELECT symbol, close FROM ("
            "  SELECT symbol, close, date, "
            "         LAG(close) OVER (PARTITION BY symbol ORDER BY date) AS prev_close "
            "  FROM qfq_daily WHERE date = ? OR date = ?"
            ") t WHERE prev_close IS NOT NULL AND prev_close > 0 "
            "  AND (close - prev_close) / prev_close * 100 >= 9.0 AND date = ?",
            (d, prev, d),
        )
        limit_stocks = [r[0] for r in c.fetchall()]
        if not limit_stocks:
            max_boards_per_day.append(1)
            continue
        # 取最多前 30 只估算最高连板数（避免全量计算开销）
        sample = limit_stocks[:30]
        day_max = 1
        ph = ','.join('?' * len(sample))
        # 拉取每只股票最近 10 日收盘价，倒推连板数
        c.execute(
            f"SELECT symbol, date, close FROM qfq_daily "
            f"WHERE symbol IN ({ph}) AND date <= ? ORDER BY symbol, date DESC",
            sample + [d],
        )
        price_map = defaultdict(list)
        for sym, dt, cl in c.fetchall():
            if len(price_map[sym]) < 10:
                price_map[sym].append((dt, float(cl)))
        for sym in sample:
            closes = [x[1] for x in price_map[sym]]
            if len(closes) < 2:
                continue
            boards = 1
            for i in range(1, len(closes)):
                if closes[i - 1] > 0 and (closes[i] - closes[i - 1]) / closes[i - 1] * 100 >= 9.0:
                    boards += 1
                else:
                    break
            day_max = max(day_max, boards)
        max_boards_per_day.append(day_max)
    if not max_boards_per_day:
        return 4.0
    return round(sum(max_boards_per_day) / len(max_boards_per_day), 2)


def _bust_rate(conn, predict_date):
    """当日炸板率 = 炸板数 / (涨停数 + 炸板数)。

    炸板：当日最高价触及涨停（>= 前收 × 1.095），但收盘价未涨停（< 前收 × 1.095）。
    返回 [0, 1] 区间浮点；数据不足返回 0.3（中性默认）。
    """
    c = conn.cursor()
    prev = _prev_trading_day(conn, predict_date)
    if not prev:
        return 0.3
    try:
        c.execute(
            "SELECT t.symbol, t.close, t.high, t.prev_close FROM ("
            "  SELECT symbol, close, high, date, "
            "         LAG(close) OVER (PARTITION BY symbol ORDER BY date) AS prev_close "
            "  FROM qfq_daily WHERE date = ? OR date = ?"
            ") t WHERE t.prev_close IS NOT NULL AND t.prev_close > 0 "
            "  AND ( (t.high - t.prev_close) / t.prev_close * 100 >= 9.0 ) "
            "  AND t.date = ?",
            (predict_date, prev, predict_date),
        )
        rows = c.fetchall()
        if not rows:
            return 0.3
        limit_cnt = bust_cnt = 0
        for _sym, close, high, prev_close in rows:
            high_pct = (high - prev_close) / prev_close * 100
            close_pct = (close - prev_close) / prev_close * 100
            if high_pct >= 9.0 and close_pct >= 9.0:
                limit_cnt += 1
            elif high_pct >= 9.0 and close_pct < 9.0:
                bust_cnt += 1
        total = limit_cnt + bust_cnt
        return round(bust_cnt / total, 3) if total > 0 else 0.3
    except Exception:
        return 0.3


def _momentum_rank(conn, candidates, predict_date, top_k):
    """策略2 龙头动量（增强版）：纯规则加权打分。

    优化点（v2）：
      1. 连板高度：动态阈值（近5日市场最高连板数平均），牛熊自适应；超阈值后衰减
      2. 量比：对数衰减，允许龙头温和放量（峰值右移到 4 倍）
      3. 高开抢筹：引入"高开低走"惩罚（close < open 时扣分）
      4. 市场情绪：叠加炸板率调节系数（退潮期自动降分）
      5. 封板强度：保留原 never_opened 因子（数据源无封单额，无法新增封单/成交额比）
    """
    # 预计算市场调节参数
    avg_boards = _avg_max_boards_5d(conn, predict_date)
    bust_rate = _bust_rate(conn, predict_date)
    # 炸板率调节系数：≤20% 极好(放大1.2) / ≤35% 正常(1.0) / >35% 退潮(0.7)
    if bust_rate <= 0.2:
        mkt_adj = 1.2
    elif bust_rate > 0.35:
        mkt_adj = 0.7
    else:
        mkt_adj = 1.0
    # 动态连板峰值（最低 3 板保底，避免熊市过度衰减）
    peak = max(3, round(avg_boards))

    for c in candidates:
        boards = c.get('consec_boards', 1)
        # 1) 连板高度：动态阈值，峰值归一化到 100 分；超峰值后每超 1 板扣 peak×15%
        if boards <= peak:
            board_score = boards * (100 / peak)
        else:
            board_score = 100 - (boards - peak) * (peak * 0.15)
        board_score = max(0, board_score)

        # 2) 封板强度（权重从 25 降至 20，为新增因子留空间）
        seal_score = c.get('never_opened', 0) * 20

        # 3) 量比：≤4 倍线性加分（峰值 24）；>4 倍对数衰减
        vr = c.get('vol_ratio', 1) or 1
        if vr <= 4:
            vol_score = vr * 6
        else:
            vol_score = max(0, 24 - 5 * math.log2(vr / 4.0))

        # 4) 高开抢筹：基础分 + 高开低走惩罚
        gap = c.get('prev_gap', 0) or 0
        close = c.get('close', 0)
        open_ = c.get('open', close)
        is_red = close >= open_  # 收阳（含平盘）
        gap_score = max(0.0, min(gap, 5.0)) * 2
        if not is_red and gap > 0:
            gap_score = max(0, gap_score - min(gap, 5.0) * 0.5)

        # 5) 市场赚钱效应：涨停数 × 0.15 × 炸板率调节系数
        mkt = min(c.get('market_limit_count', 0), 100) * 0.15 * mkt_adj

        # 总分（满分约 100 + 20 + 24 + 10 + 18 ≈ 172）
        c['score'] = round(board_score + seal_score + vol_score + gap_score + mkt, 3)
        c['ml_prob'] = None
        # 透传诊断信息（供调试/审计，不入库）
        c['_momentum_diag'] = {
            'avg_boards_5d': avg_boards,
            'peak': peak,
            'bust_rate': bust_rate,
            'mkt_adj': mkt_adj,
            'board_score': round(board_score, 2),
            'seal_score': seal_score,
            'vol_score': round(vol_score, 2),
            'gap_score': round(gap_score, 2),
            'mkt_score': round(mkt, 2),
        }
    for c in candidates:
        assess_tradability(c)
    ranked = _sort_with_tradability(
        candidates, key_fn=lambda x: x.get('score') or 0, top_k=top_k)
    for i, c in enumerate(ranked):
        c['rank'] = i + 1
    return ranked


def rank_candidates(conn, candidates, predict_date, strategy=DEFAULT_STRATEGY, top_k=TOP_K_DEFAULT,
                   price_cache=None, snapshot_cache=None, sector_limit_map=None,
                   dual_engine=None):
    """按策略对候选股排序。

    双层 v2：s1-s4 传入 dual_engine（同日同池共享训练结果）：
      - 主名单固定 Top-K（按 N 日内摸板概率/规则分排序，无门槛补足）；
      - 高置信子集按次日摸板概率门槛 + 强延续直通标注。
    engine 为 None（无 sklearn/训练失败）时回退旧规则排序。
    """
    strategy = valid_strategy(strategy)
    if strategy == 's4':
        # 一进二：首板池独立训练的双层引擎，主名单按 5 日内摸板集成概率排序
        if dual_engine is not None:
            return _ml_rank_dual(dual_engine, candidates, predict_date, top_k)
        return _ml_rank(
            conn, candidates, predict_date, FEATURE_KEYS_FIRST2,
            lambda: GradientBoostingClassifier(
                n_estimators=250, max_depth=3, learning_rate=0.04,
                subsample=0.85, random_state=42),
            ml_weight=1.0, top_k=top_k, strategy=strategy, min_prob=MIN_PROB_S4,
            price_cache=price_cache, snapshot_cache=snapshot_cache,
            sector_limit_map=sector_limit_map,
        )
    if strategy == 's3':
        # 双层：LGBM+GBDT 集成主概率（p_touch5d 已是集成均值）
        if dual_engine is not None:
            return _ml_rank_dual(dual_engine, candidates, predict_date, top_k)
        return _ml_rank(
            conn, candidates, predict_date, FEATURE_KEYS_ENHANCED,
            lambda: GradientBoostingClassifier(
                n_estimators=250, max_depth=3, learning_rate=0.04,
                subsample=0.85, random_state=42),
            ml_weight=1.0, top_k=top_k, strategy=strategy, min_prob=MIN_PROB_S3,
            strong_rule=_is_strong_continuation,
            price_cache=price_cache, snapshot_cache=snapshot_cache,
            sector_limit_map=sector_limit_map,
        )
    if strategy == 's2':
        ranked = _momentum_rank(conn, candidates, predict_date, top_k)
        # 双层标注：附 5 日摸板概率 + 高置信标记（组内顺序仍按龙头动量规则分）
        if dual_engine is not None:
            marked = _dual_mark_probs(dual_engine, ranked, predict_date)
            for f in marked:
                f['ml_prob'] = f.get('p_touch5d')
                f['p_trade'] = round((f.get('p_touch5d') or 0)
                                     * (1 - (f.get('unfill_risk') or 0)), 4)
            _dual_mark_high_confidence(dual_engine, marked)
            # 模型概率写回后传统计口径已变 → 用融合后的可买性重新分区排序
            ranked = _sort_with_tradability(
                ranked, key_fn=lambda x: x.get('score') or 0, top_k=top_k)
            for i, f in enumerate(ranked):
                f['rank'] = i + 1
        return ranked
    if strategy == 's5':
        ranked = _pullback_rank(conn, candidates, predict_date, top_k)
        # 双层标注：跨池近似（高置信引擎在全涨停池上训练），仅供参考
        if dual_engine is not None:
            marked = _dual_mark_probs(dual_engine, ranked, predict_date)
            _dual_mark_high_confidence(dual_engine, marked)
            ranked = _sort_with_tradability(
                ranked, key_fn=lambda x: x.get('score') or 0, top_k=top_k)
            for i, f in enumerate(ranked):
                f['rank'] = i + 1
        return ranked
    # 默认 s1：双层 v2 主名单用 LGBM 单模型概率（p_touch5d_lgbm）排序
    if dual_engine is not None:
        return _ml_rank_dual(dual_engine, candidates, predict_date, top_k,
                             main_key='p_touch5d_lgbm')
    # 回退：旧单层逻辑（LightGBM 优先，未安装则 RandomForest）
    # ml_weight=0.7：综合分 = 0.7×ML概率 + 0.3×归一化规则分，规则分在样本不足/极端行情时提供稳健先验
    if HAS_LGBM:
        s1_model = lambda: LGBMClassifier(
            n_estimators=500, num_leaves=31, max_depth=8,
            min_child_samples=20, subsample=0.8, colsample_bytree=0.8,
            reg_lambda=1.0, reg_alpha=0.5, learning_rate=0.05,
            class_weight='balanced', random_state=42, n_jobs=-1, verbose=-1)
    else:
        s1_model = lambda: RandomForestClassifier(
            n_estimators=400, max_depth=8, min_samples_leaf=30,
            max_features='sqrt', class_weight='balanced',
            random_state=42, n_jobs=-1)
    return _ml_rank(
        conn, candidates, predict_date, FEATURE_KEYS,
        s1_model,
        ml_weight=0.7, top_k=top_k, strategy=strategy, min_prob=MIN_PROB_S1,
        strong_rule=_is_strong_continuation,
        price_cache=price_cache, snapshot_cache=snapshot_cache,
        sector_limit_map=sector_limit_map,
    )


# 向后兼容别名
def ml_rank(conn, candidates, predict_date, top_k=TOP_K_DEFAULT):
    return rank_candidates(conn, candidates, predict_date, DEFAULT_STRATEGY, top_k)


# ════════════════════════════════════════════
# 预测主流程
# ════════════════════════════════════════════
def generate_prediction(conn, predict_date, top_k=TOP_K_DEFAULT, save=True,
                        progress_cb=None, strategy=DEFAULT_STRATEGY,
                        price_cache=None, snapshot_cache=None, sector_limit_map=None,
                        exclude_delisted=True, exclude_cyb=True, exclude_st=True):
    """生成某日的涨停预测。

    Args:
        predict_date: 预测日（D 日），用 D 日收盘数据预测 D+1（s4 为当日首板→次日连板）
        top_k: 预测数量
        save: 是否写入数据库
        progress_cb: 可选回调 fn(progress_0_100, message)
        strategy: 预测策略 id（s1/s2/s3/s4）
        price_cache/snapshot_cache/sector_limit_map: 预计算的全区间缓存（回测时一次性传入）

    Returns:
        {'predict_date', 'target_date', 'strategy', 'predictions': [...]}
    """
    strategy = valid_strategy(strategy)

    def _cb(p, msg):
        if progress_cb:
            try:
                progress_cb(p, msg)
            except Exception:
                pass

    # 1. 双层引擎（s1-s4 全池 / s5 跨池近似）；同时把当日候选池切到全池
    dual_engine = None
    if HAS_SKLEARN:
        pool_kind = 'first_board' if strategy == 's4' else 'full'
        cand_fn = _dual_first_board_fn if strategy == 's4' else _dual_pool_fn
        _cb(8, '双层模型训练中（滚动 120 日）...')
        dual_engine = _get_dual_engine(
            conn, predict_date, pool_kind,
            price_cache=price_cache, snapshot_cache=snapshot_cache,
            sector_limit_map=sector_limit_map, candidate_fn=cand_fn)
        if dual_engine is not None:
            # 引擎自带全区间缓存（调用方未传时），后续统一复用
            price_cache = dual_engine['price_cache']
            snapshot_cache = dual_engine['snapshot_cache']
            sector_limit_map = dual_engine['sector_limit_map']

    # 2. 规则初筛
    _cb(15, '规则初筛中...')
    if strategy == 's4':
        # 一进二：候选=当日首板，主口径=预测日后 5 交易日内摸板
        candidates = rule_screen_first_board(
            conn, predict_date, top_n=max(top_k * 3, 300),
            price_cache=price_cache, sector_limit_map=sector_limit_map,
            snapshot_cache=snapshot_cache,
            exclude_delisted=exclude_delisted, exclude_cyb=DUAL_EXCLUDE_CYB, exclude_st=exclude_st)
        c0 = conn.cursor()
        c0.execute("SELECT MIN(date) FROM qfq_daily WHERE date > ?", (predict_date,))
        row0 = c0.fetchone()
        target_date = row0[0] if row0 and row0[0] else None
    elif strategy == 's5':
        # 涨停基因·回调低吸：候选=缩量回调的涨停基因股，目标=回弹观察窗口末日
        candidates = rule_screen_pullback(
            conn, predict_date, top_n=max(top_k * 3, 200),
            price_cache=price_cache, snapshot_cache=snapshot_cache,
            exclude_delisted=exclude_delisted, exclude_cyb=exclude_cyb, exclude_st=exclude_st)
        window = _next_trading_days(conn, predict_date, S5_REBOUND_WINDOW)
        target_date = window[-1] if window else None
    else:
        candidates = rule_screen(
            conn, predict_date, top_n=max(top_k * 3, 150),
            price_cache=price_cache, sector_limit_map=sector_limit_map,
            snapshot_cache=snapshot_cache,
            exclude_delisted=exclude_delisted, exclude_cyb=DUAL_EXCLUDE_CYB, exclude_st=exclude_st)
        c0 = conn.cursor()
        c0.execute("SELECT MIN(date) FROM qfq_daily WHERE date > ?", (predict_date,))
        row0 = c0.fetchone()
        target_date = row0[0] if row0 and row0[0] else None
    if not candidates:
        _cb(100, '无候选股')
        return {'predict_date': predict_date, 'target_date': target_date,
                'strategy': strategy, 'predictions': []}

    # 3. 策略排序（最慢，占 20%→80%）
    _cb(20, f'{strategy} 排序中...（{len(candidates)} 候选）')
    ranked = rank_candidates(conn, candidates, predict_date, strategy=strategy, top_k=top_k,
                             price_cache=price_cache, snapshot_cache=snapshot_cache,
                             sector_limit_map=sector_limit_map, dual_engine=dual_engine)
    _cb(80, '保存预测结果...')

    # 4. 口径标识（回测/验证据此区分双层与旧单层）
    for p in ranked:
        p['prediction_objective'] = DUAL_OBJECTIVE if dual_engine is not None else PREDICTION_OBJECTIVE

    # 5. 保存
    if save:
        c = conn.cursor()
        # 清除当日该策略旧预测
        c.execute("DELETE FROM limit_up_predictions WHERE predict_date=? AND strategy=?",
                  (predict_date, strategy))
        c.execute("DELETE FROM limit_up_daily_stats WHERE predict_date=? AND strategy=?",
                  (predict_date, strategy))

        for p in ranked:
            _save_keys = list(dict.fromkeys(
                ALL_FEATURE_KEYS + S5_FEATURE_KEYS + ['close', 'limit_pct', 'rule_score', 'ml_prob', 'name']))
            saved_features = {k: p.get(k) for k in _save_keys}
            # 双层 v2 字段
            saved_features['p_touch5d'] = p.get('p_touch5d')
            saved_features['hc_prob'] = p.get('hc_prob')
            saved_features['high_confidence'] = p.get('high_confidence', 0)
            saved_features['hc_threshold'] = p.get('hc_threshold')
            # 可买性字段（2026-10 P0/P1：规则校准 + 模型 p_unfillable 融合）
            saved_features['tradability'] = p.get('tradability')
            saved_features['unfill_risk'] = p.get('unfill_risk')
            saved_features['p_unfillable'] = p.get('p_unfillable')
            saved_features['p_trade'] = p.get('p_trade')
            saved_features['prediction_objective'] = (
                DUAL_OBJECTIVE if dual_engine is not None else PREDICTION_OBJECTIVE)
            features_json = json.dumps(saved_features, ensure_ascii=False)
            c.execute(
                "INSERT INTO limit_up_predictions "
                "(predict_date, strategy, target_date, symbol, name, score, rank, features_json, "
                " high_confidence, hc_prob) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (predict_date, strategy, target_date, p['symbol'], p.get('name', ''),
                 p['score'], p['rank'], features_json,
                 int(p.get('high_confidence') or 0), p.get('hc_prob')),
            )

        # 统计行（高置信子集数量在验证时回填）
        c.execute(
            "INSERT INTO limit_up_daily_stats "
            "(predict_date, strategy, target_date, n_predicted, n_hit, hit_rate, verified, created_at) "
            "VALUES (?, ?, ?, ?, 0, 0, 0, ?)",
            (predict_date, strategy, target_date, len(ranked), datetime.now().isoformat()),
        )
        conn.commit()

    _cb(100, f'完成：{len(ranked)} 条预测')
    return {
        'predict_date': predict_date,
        'target_date': target_date,
        'strategy': strategy,
        'predictions': ranked,
    }


# ════════════════════════════════════════════
# 验证
# ════════════════════════════════════════════
def verify_prediction(conn, predict_date, strategy=DEFAULT_STRATEGY):
    """验证某日的预测：对比 target_date 实际涨停板。

    Returns:
        {'predict_date', 'target_date', 'strategy', 'n_predicted', 'n_hit', 'hit_rate', 'details': [...]}
    """
    strategy = valid_strategy(strategy)
    c = conn.cursor()
    # 取该日该策略所有预测（high_confidence/hc_prob 为 v2 新列，旧库缺列时降级）
    try:
        c.execute(
            "SELECT id, symbol, name, score, rank, features_json, target_date, high_confidence "
            "FROM limit_up_predictions WHERE predict_date=? AND strategy=?",
            (predict_date, strategy),
        )
        predictions = [(r[0], r[1], r[2], r[3], r[4], r[5], r[6], r[7]) for r in c.fetchall()]
    except Exception:
        c.execute(
            "SELECT id, symbol, name, score, rank, features_json, target_date "
            "FROM limit_up_predictions WHERE predict_date=? AND strategy=?",
            (predict_date, strategy),
        )
        predictions = [(r[0], r[1], r[2], r[3], r[4], r[5], r[6], 0) for r in c.fetchall()]
    if not predictions:
        return {'predict_date': predict_date, 'strategy': strategy, 'error': '无预测记录'}

    # 策略5：回弹窗口验证（预测日后 N 个交易日最大涨幅 ≥ 5% 记为「反弹达标」）
    if strategy == 's5':
        window = _next_trading_days(conn, predict_date, S5_REBOUND_WINDOW)
        if not window:
            return {'predict_date': predict_date, 'strategy': strategy, 'error': '无后续交易日'}
        if len(window) < S5_REBOUND_WINDOW:
            # 防截断：_next_trading_days 基于已拉取的行情日期，未来日未入库时窗口会变短，
            # 绝不能按短窗口提前验证（否则命中率口径错误），需等数据补齐。
            return {'predict_date': predict_date, 'strategy': strategy,
                    'error': f'验证窗口数据未就绪（{len(window)}/{S5_REBOUND_WINDOW} 日）'}
        last = window[-1]
        c.execute("SELECT COUNT(*) FROM qfq_daily WHERE date=?", (last,))
        if c.fetchone()[0] == 0:
            return {'predict_date': predict_date, 'strategy': strategy, 'error': f'{last} 数据未就绪'}
        n_hit = 0
        details = []
        for pred_id, symbol, name, score, rank, features_json, _, _hc in predictions:
            features = json.loads(features_json) if features_json else {}
            predict_close = features.get('close', 0)
            max_gain = 0.0
            for wd in window:
                c2 = conn.cursor()
                c2.execute("SELECT high FROM qfq_daily WHERE symbol=? AND date=?", (symbol, wd))
                r = c2.fetchone()
                if r and r[0] is not None and predict_close > 0:
                    g = (float(r[0]) - predict_close) / predict_close * 100
                    if g > max_gain:
                        max_gain = g
            actual_pct = round(max_gain, 2)
            hit = 1 if max_gain >= S5_REBOUND_TARGET else 0
            if hit:
                n_hit += 1
            c.execute(
                "UPDATE limit_up_predictions SET actual_limit_up=?, actual_pct=?, verified_at=? "
                "WHERE id=?",
                (hit, actual_pct, datetime.now().isoformat(), pred_id),
            )
            details.append({
                'symbol': symbol, 'name': name, 'score': score, 'rank': rank,
                'actual_pct': actual_pct, 'actual_limit_up': hit,
            })
        hit_rate = n_hit / len(predictions) if predictions else 0
        c.execute(
            "UPDATE limit_up_daily_stats SET n_hit=?, hit_rate=?, verified=1, "
            "target_date=?, verified_at=? WHERE predict_date=? AND strategy=?",
            (n_hit, hit_rate, last, datetime.now().isoformat(), predict_date, strategy),
        )
        conn.commit()
        return {
            'predict_date': predict_date, 'target_date': last, 'strategy': strategy,
            'n_predicted': len(predictions), 'n_hit': n_hit, 'hit_rate': hit_rate,
            'details': details,
        }

    target_date = predictions[0][6]

    # ── 双层 v2 验证 ──
    # 主口径：预测日后 MAIN_HORIZON_DAYS 个交易日内最高价摸板 → actual_limit_up / actual_pct / n_hit / hit_rate；
    # 高置信口径：次日（D+1）最高价摸板 → actual_d1_touch / n_hc / n_hc_hit / hc_hit_rate。
    # D+1 数据就绪即可先回填高置信层；主口径需窗口末日数据就绪后才置 verified=1。
    # 双层分支按 predict_date 推算窗口，不依赖 target_date（生成时可能为 NULL）。
    try:
        first_features = json.loads(predictions[0][5]) if predictions[0][5] else {}
    except (TypeError, ValueError, json.JSONDecodeError):
        first_features = {}
    _obj = first_features.get('prediction_objective')
    # 兼容两种写入值：dual_v2（双层引擎启用）与 d1_limit_up_v2（单层标签 v2，
    # 其口径与双层主验证一致：5 日窗口摸板 + D+1 高置信），均按双层流程验证。
    is_dual = _obj in (DUAL_OBJECTIVE, PREDICTION_OBJECTIVE)
    if is_dual:
        window = _next_trading_days(conn, predict_date, MAIN_HORIZON_DAYS)
        if not window:
            return {'predict_date': predict_date, 'strategy': strategy, 'error': '无后续交易日'}
        d1 = window[0]
        c.execute("SELECT COUNT(*) FROM qfq_daily WHERE date=?", (d1,))
        d1_ready = c.fetchone()[0] > 0
        if not d1_ready:
            return {'predict_date': predict_date, 'strategy': strategy,
                    'error': f'{d1} 数据未就绪'}
        # 主口径窗口末日数据是否就绪（中间缺日不阻塞：逐行按可得数据计算）。
        # 窗口必须凑满 N 个交易日——qfq 未来日未入库时日历会缺日，防按短窗口提前验证。
        window_ready = len(window) == MAIN_HORIZON_DAYS
        for wd in window:
            if not window_ready:
                break
            c.execute("SELECT COUNT(*) FROM qfq_daily WHERE date=?", (wd,))
            if c.fetchone()[0] == 0:
                window_ready = False
                break

        n_hit = n_hc = n_hc_hit = 0
        n_tradable = n_tradable_hit = 0
        details = []
        for pred_id, symbol, name, score, rank, features_json, _td, hc_flag in predictions:
            features = json.loads(features_json) if features_json else {}
            predict_close = features.get('close', 0) or 0
            limit_pct = features.get('limit_pct', 9.5)
            hc = 1 if hc_flag else 0

            # D+1 摸板（高置信层）+ 可买性（开盘是否即涨停）
            c2 = conn.cursor()
            c2.execute("SELECT high, open FROM qfq_daily WHERE symbol=? AND date=?", (symbol, d1))
            row = c2.fetchone()
            d1_touch = -1
            d1_fillable = -1
            if row and predict_close > 0:
                if row[0] is not None:
                    pct1 = (float(row[0]) - predict_close) / predict_close * 100
                    d1_touch = 1 if pct1 >= limit_pct - 0.5 else 0
                else:
                    d1_touch = 0
                if row[1] is not None and float(row[1]) > 0:
                    gap1 = (float(row[1]) - predict_close) / predict_close * 100
                    # 开盘涨幅 ≥ 涨停阈值 → 开盘即涨停，挂单根本成交不了
                    d1_fillable = 0 if gap1 >= limit_pct - 0.5 else 1
            else:
                d1_touch = 0 if row else -1
            if d1_fillable == 1:
                n_tradable += 1
            try:
                c.execute(
                    "UPDATE limit_up_predictions SET actual_d1_touch=?, actual_d1_fillable=?, "
                    "verified_at=? WHERE id=?",
                    (d1_touch, d1_fillable, datetime.now().isoformat(), pred_id),
                )
            except Exception:
                try:
                    c.execute(
                        "UPDATE limit_up_predictions SET actual_d1_touch=?, verified_at=? WHERE id=?",
                        (d1_touch, datetime.now().isoformat(), pred_id),
                    )
                except Exception:
                    pass
            if hc and d1_touch == 1:
                n_hc_hit += 1
            if hc:
                n_hc += 1

            # 主口径（5 日内摸板）；窗口未就绪时只回填可得部分，不写终值
            actual_pct = None
            hit = 0
            tradeable_hit = -1
            if window_ready:
                max_gain = 0.0
                miss = False
                for wd in window:
                    c2.execute("SELECT high FROM qfq_daily WHERE symbol=? AND date=?", (symbol, wd))
                    r = c2.fetchone()
                    if r and r[0] is not None and predict_close > 0:
                        g = (float(r[0]) - predict_close) / predict_close * 100
                        if g > max_gain:
                            max_gain = g
                    elif not r:
                        miss = True
                if not miss:
                    actual_pct = round(max_gain, 2)
                    hit = 1 if max_gain >= limit_pct - 0.5 else 0
                    # 可交易命中：必须 D+1 开盘买得进（买不进=你没参与，摸板也不算你的）
                    tradeable_hit = 1 if (hit and d1_fillable != 0) else 0
                    if tradeable_hit:
                        n_tradable_hit += 1
                    try:
                        c.execute(
                            "UPDATE limit_up_predictions SET actual_limit_up=?, actual_pct=?, "
                            "actual_tradeable_hit=? WHERE id=?",
                            (hit, actual_pct, tradeable_hit, pred_id),
                        )
                    except Exception:
                        c.execute(
                            "UPDATE limit_up_predictions SET actual_limit_up=?, actual_pct=? "
                            "WHERE id=?",
                            (hit, actual_pct, pred_id),
                        )
                    if hit:
                        n_hit += 1
            details.append({
                'symbol': symbol, 'name': name, 'rank': rank, 'score': score,
                'high_confidence': hc, 'actual_d1_touch': d1_touch,
                'actual_pct': actual_pct, 'actual_limit_up': hit if window_ready else -1,
                'd1_fillable': d1_fillable, 'tradeable_hit': tradeable_hit,
            })

        n_pred = len(predictions)
        hc_hit_rate = round(n_hc_hit / n_hc, 4) if n_hc else None
        tradeable_hit_rate = round(n_tradable_hit / n_tradable, 4) if n_tradable else None
        try:
            c.execute(
                "UPDATE limit_up_daily_stats SET n_hc=?, n_hc_hit=?, hc_hit_rate=?, hc_verified=1, "
                "n_tradable=?, n_tradable_hit=?, tradeable_hit_rate=?, "
                "target_date=? WHERE predict_date=? AND strategy=?",
                (n_hc, n_hc_hit, hc_hit_rate if hc_hit_rate is not None else 0,
                 n_tradable, n_tradable_hit,
                 tradeable_hit_rate if tradeable_hit_rate is not None else 0,
                 d1, predict_date, strategy),
            )
        except Exception:
            try:
                c.execute(
                    "UPDATE limit_up_daily_stats SET n_hc=?, n_hc_hit=?, hc_hit_rate=?, hc_verified=1, "
                    "target_date=? WHERE predict_date=? AND strategy=?",
                    (n_hc, n_hc_hit, hc_hit_rate if hc_hit_rate is not None else 0,
                     d1, predict_date, strategy),
                )
            except Exception:
                pass
        result = {
            'predict_date': predict_date, 'target_date': d1,
            'window_end': window[-1] if window_ready else None,
            'strategy': strategy, 'n_predicted': n_pred,
            'n_hc': n_hc, 'n_hc_hit': n_hc_hit, 'hc_hit_rate': hc_hit_rate,
            'n_tradable': n_tradable, 'n_tradable_hit': n_tradable_hit,
            'tradeable_hit_rate': tradeable_hit_rate,
            'details': details, 'objective': DUAL_OBJECTIVE,
        }
        if window_ready:
            hit_rate = round(n_hit / n_pred, 4) if n_pred else 0
            c.execute(
                "UPDATE limit_up_predictions SET verified_at=? "
                "WHERE predict_date=? AND strategy=? AND verified_at IS NULL",
                (datetime.now().isoformat(), predict_date, strategy),
            )
            c.execute(
                "UPDATE limit_up_daily_stats SET n_hit=?, hit_rate=?, verified=1, verified_at=? "
                "WHERE predict_date=? AND strategy=?",
                (n_hit, hit_rate, datetime.now().isoformat(), predict_date, strategy),
            )
            result.update({'n_hit': n_hit, 'hit_rate': hit_rate, 'verified': True})
        else:
            result.update({'n_hit': None, 'hit_rate': None, 'verified': False})
        conn.commit()
        return result

    # ── 旧单层口径验证（次日摸板；需 target_date，缺失时按下一交易日兜底）──
    if not target_date:
        _w = _next_trading_days(conn, predict_date, 1)
        target_date = _w[0] if _w else None
    if not target_date:
        return {'predict_date': predict_date, 'strategy': strategy, 'error': '无目标日期'}
    # 检查 target_date 数据是否可用
    c.execute("SELECT COUNT(*) FROM qfq_daily WHERE date=?", (target_date,))
    if c.fetchone()[0] == 0:
        return {'predict_date': predict_date, 'strategy': strategy, 'error': f'{target_date} 数据未就绪'}

    n_hit = 0
    details = []
    for pred_id, symbol, name, score, rank, features_json, _, _hc in predictions:
        features = json.loads(features_json) if features_json else {}
        predict_close = features.get('close', 0)
        limit_pct = features.get('limit_pct', 9.5)

        # 取 target_date 实际数据
        c2 = conn.cursor()
        c2.execute(
            "SELECT close, open, high, low FROM qfq_daily WHERE symbol=? AND date=?",
            (symbol, target_date),
        )
        row = c2.fetchone()
        if not row:
            actual_pct = None
            actual_limit = 0
        else:
            # 与训练标签/回测口径一致：标签日最高价触及涨停价即命中
            actual_high = float(row[2]) if row[2] is not None else float(row[0])
            if predict_close > 0:
                actual_pct = round((actual_high - predict_close) / predict_close * 100, 2)
            else:
                actual_pct = 0
            actual_limit = 1 if actual_pct is not None and actual_pct >= limit_pct - 0.5 else 0

        if actual_limit:
            n_hit += 1

        # 更新预测记录
        c.execute(
            "UPDATE limit_up_predictions SET actual_limit_up=?, actual_pct=?, verified_at=? "
            "WHERE id=?",
            (actual_limit, actual_pct, datetime.now().isoformat(), pred_id),
        )
        details.append({
            'symbol': symbol, 'name': name, 'rank': rank, 'score': score,
            'actual_pct': actual_pct, 'actual_limit_up': actual_limit,
        })

    n_pred = len(predictions)
    hit_rate = round(n_hit / n_pred, 4) if n_pred > 0 else 0

    # 更新统计
    c.execute(
        "UPDATE limit_up_daily_stats SET n_hit=?, hit_rate=?, verified=1 "
        "WHERE predict_date=? AND strategy=?",
        (n_hit, hit_rate, predict_date, strategy),
    )
    conn.commit()

    return {
        'predict_date': predict_date,
        'target_date': target_date,
        'strategy': strategy,
        'n_predicted': n_pred,
        'n_hit': n_hit,
        'hit_rate': hit_rate,
        'details': details,
    }


# ════════════════════════════════════════════
# 回测
# ════════════════════════════════════════════
def _persist_daily_stats(conn, daily_results, strategy):
    """将回测每日结果写入 limit_up_daily_stats（verified=1），供趋势/对比曲线使用。"""
    c = conn.cursor()
    for d in daily_results:
        try:
            c.execute(
                "INSERT OR REPLACE INTO limit_up_daily_stats "
                "(predict_date, strategy, target_date, n_predicted, n_hit, hit_rate, "
                " n_hc, n_hc_hit, hc_hit_rate, hc_verified, "
                " n_tradable, n_tradable_hit, tradeable_hit_rate, verified, created_at) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, 1, ?, ?, ?, 1, ?)",
                (d['predict_date'], strategy, d.get('target_date'),
                 d['n_predicted'], d['n_hit'], d['hit_rate'],
                 d.get('n_hc') or 0, d.get('n_hc_hit') or 0,
                 d.get('hc_hit_rate') if d.get('hc_hit_rate') is not None else 0,
                 d.get('n_tradable') or 0, d.get('n_tradable_hit') or 0,
                 d.get('tradeable_hit_rate') if d.get('tradeable_hit_rate') is not None else 0,
                 datetime.now().isoformat()),
            )
        except Exception:
            c.execute(
                "INSERT OR REPLACE INTO limit_up_daily_stats "
                "(predict_date, strategy, target_date, n_predicted, n_hit, hit_rate, verified, created_at) "
                "VALUES (?, ?, ?, ?, ?, ?, 1, ?)",
                (d['predict_date'], strategy, d.get('target_date'),
                 d['n_predicted'], d['n_hit'], d['hit_rate'], datetime.now().isoformat()),
            )
    conn.commit()


def backtest(conn, start_date, end_date, top_k=TOP_K_DEFAULT, progress_cb=None,
             strategy=DEFAULT_STRATEGY, persist=False):
    """回测：在指定区间内逐日生成预测 + 验证。

    Args:
        progress_cb: 可选回调 fn(progress_0_100, message)
        strategy: 预测策略 id（s1/s2/s3）
        persist: 是否将每日命中率写入 limit_up_daily_stats（verified=1），
                 供前端趋势/策略对比曲线使用。

    返回每日统计 + 整体统计。
    """
    strategy = valid_strategy(strategy)

    def _cb(p, msg):
        if progress_cb:
            try:
                progress_cb(p, msg)
            except Exception:
                pass

    _cb(3, '加载交易日...')
    c = conn.cursor()
    trading_days = _calendar_dates(conn, start_date, end_date)
    if len(trading_days) < 30:
        return {'error': '交易日不足 30 天'}

    # 一次性构建全区间缓存（行情/快照/板块），避免每个回测日重复拉取（大数据量库上极慢）。
    # 缓存起点需覆盖最早回测日的训练窗口（往前再推 ML_TRAIN_DAYS+30 天）。
    _cb(4, '构建行情缓存...')
    c.execute("SELECT date(?, '-' || ? || ' days')",
              (trading_days[20], ML_TRAIN_DAYS + 30))
    cache_start = c.fetchone()[0]
    cache_end = trading_days[-1]
    price_cache = _fetch_price_window(conn, cache_start, cache_end)
    sector_limit_map = _sector_limit_counts_batch(conn, cache_start, cache_end)
    snapshot_cache = _fetch_snapshot_window(conn, cache_start, cache_end)

    daily_results = []
    total_steps = max(len(trading_days) - 21, 1)
    # 双层口径主名单需 MAIN_HORIZON_DAYS 个后续交易日验证；旧单层/s5 只需 1 日
    horizon_days = MAIN_HORIZON_DAYS if (HAS_SKLEARN and strategy != 's5') else 1
    last_i = len(trading_days) - (horizon_days if strategy != 's5' else 1)
    for idx, i in enumerate(range(20, max(21, last_i))):
        predict_date = trading_days[i]
        # 进度：5% ~ 92%，留 8% 给汇总
        pct = 5 + int(87 * idx / total_steps)
        _cb(pct, f'回测 {predict_date}（{idx+1}/{total_steps}）...')
        # 生成预测（不保存到 DB，内存中验证；复用全区间缓存）
        result = generate_prediction(conn, predict_date, top_k=top_k, save=False, strategy=strategy,
                                     price_cache=price_cache, snapshot_cache=snapshot_cache,
                                     sector_limit_map=sector_limit_map)
        if not result['predictions']:
            continue

        # 验证：使用 generate 返回的 target_date（s1/s2/s3/s4 均为次一交易日）
        target_date = result.get('target_date') or trading_days[i + 1]
        n_hit = 0
        details = []

        # ── 双层 v2 验证：主口径=5 日内摸板；高置信口径=次日摸板 ──
        is_dual = result['predictions'][0].get('prediction_objective') == DUAL_OBJECTIVE
        if is_dual:
            c2 = conn.cursor()
            window = trading_days[i + 1: i + 1 + MAIN_HORIZON_DAYS]
            d1 = window[0] if window else target_date
            target_date = d1
            n_hc = n_hc_hit = 0
            n_tradable = n_tradable_hit = 0
            for p in result['predictions']:
                predict_close = p.get('close', 0) or 0
                limit_pct = p.get('limit_pct', 9.5)
                # 次日摸板（高置信层）+ 可买性（D+1 开盘是否即涨停）
                c2.execute("SELECT high, open FROM qfq_daily WHERE symbol=? AND date=?",
                           (p['symbol'], d1))
                r1 = c2.fetchone()
                d1_fillable = -1
                if r1 and r1[0] is not None and predict_close > 0:
                    g1 = (float(r1[0]) - predict_close) / predict_close * 100
                    d1_touch = 1 if g1 >= limit_pct - 0.5 else 0
                else:
                    d1_touch = -1
                if r1 and r1[1] is not None and float(r1[1]) > 0 and predict_close > 0:
                    gap1 = (float(r1[1]) - predict_close) / predict_close * 100
                    d1_fillable = 0 if gap1 >= limit_pct - 0.5 else 1
                if d1_fillable == 1:
                    n_tradable += 1
                # 主口径：窗口内最大涨幅（缺日跳过）
                max_gain = 0.0
                miss = False
                for wd in window:
                    c2.execute("SELECT high FROM qfq_daily WHERE symbol=? AND date=?", (p['symbol'], wd))
                    r = c2.fetchone()
                    if not r:
                        miss = True
                        continue
                    if r[0] is not None and predict_close > 0:
                        g = (float(r[0]) - predict_close) / predict_close * 100
                        if g > max_gain:
                            max_gain = g
                actual_pct = round(max_gain, 2) if not miss else None
                hit = 1 if (not miss and predict_close > 0 and max_gain >= limit_pct - 0.5) else 0
                tradeable_hit = 1 if (hit and d1_fillable != 0) else 0
                if tradeable_hit:
                    n_tradable_hit += 1
                hc = int(p.get('high_confidence') or 0)
                if hc:
                    n_hc += 1
                    if d1_touch == 1:
                        n_hc_hit += 1
                if hit:
                    n_hit += 1
                details.append({
                    'symbol': p['symbol'], 'name': p.get('name', ''),
                    'rank': p.get('rank', 0), 'score': p.get('score', 0),
                    'high_confidence': hc, 'actual_d1_touch': d1_touch,
                    'actual_pct': actual_pct, 'hit': hit,
                    'd1_fillable': d1_fillable, 'tradeable_hit': tradeable_hit,
                })
            n_pred = len(result['predictions'])
            hit_rate = round(n_hit / n_pred, 4) if n_pred > 0 else 0
            daily_results.append({
                'predict_date': predict_date,
                'target_date': target_date,
                'n_predicted': n_pred,
                'n_hit': n_hit,
                'hit_rate': hit_rate,
                'n_hc': n_hc, 'n_hc_hit': n_hc_hit,
                'hc_hit_rate': round(n_hc_hit / n_hc, 4) if n_hc else None,
                'n_tradable': n_tradable, 'n_tradable_hit': n_tradable_hit,
                'tradeable_hit_rate': round(n_tradable_hit / n_tradable, 4) if n_tradable else None,
                'details': details,
            })
            continue

        for p in result['predictions']:
            c2 = conn.cursor()
            if strategy == 's5':
                # 回弹窗口验证：预测日后 N 交易日最大涨幅 ≥ 5% 记为达标
                window = _next_trading_days(conn, predict_date, S5_REBOUND_WINDOW)
                max_gain = 0.0
                for wd in window:
                    c2.execute("SELECT high FROM qfq_daily WHERE symbol=? AND date=?", (p['symbol'], wd))
                    r = c2.fetchone()
                    if r and r[0] is not None and p['close'] > 0:
                        g = (float(r[0]) - p['close']) / p['close'] * 100
                        if g > max_gain:
                            max_gain = g
                actual_pct = round(max_gain, 2)
                target_date = window[-1] if window else target_date
                is_hit = 1 if max_gain >= S5_REBOUND_TARGET else 0
                if is_hit:
                    n_hit += 1
                details.append({
                    'symbol': p['symbol'], 'name': p.get('name', ''),
                    'rank': p.get('rank', 0), 'score': p.get('score', 0),
                    'actual_pct': actual_pct, 'hit': is_hit,
                })
                continue
            c2.execute(
                "SELECT close, high FROM qfq_daily WHERE symbol=? AND date=?",
                (p['symbol'], target_date),
            )
            row = c2.fetchone()
            if not row:
                continue
            actual_close = float(row[0])
            if p['close'] > 0 and row[1] is not None:
                # 验证：标签日最高价触及涨停价即命中（与训练标签口径一致）
                actual_pct = (float(row[1]) - p['close']) / p['close'] * 100
            else:
                actual_pct = 0
            limit_pct = p.get('limit_pct', 9.5)
            is_hit = 1 if actual_pct >= limit_pct - 0.5 else 0
            if is_hit:
                n_hit += 1
            details.append({
                'symbol': p['symbol'], 'name': p.get('name', ''),
                'rank': p.get('rank', 0), 'score': p.get('score', 0),
                'actual_pct': round(actual_pct, 2), 'hit': is_hit,
            })

        n_pred = len(result['predictions'])
        hit_rate = round(n_hit / n_pred, 4) if n_pred > 0 else 0
        daily_results.append({
            'predict_date': predict_date,
            'target_date': target_date,
            'n_predicted': n_pred,
            'n_hit': n_hit,
            'hit_rate': hit_rate,
            'details': details,
        })

    # 持久化每日统计（供趋势/对比曲线）
    if persist and daily_results:
        _cb(94, '写入每日统计...')
        _persist_daily_stats(conn, daily_results, strategy)

    # 整体统计
    _cb(95, '汇总统计...')
    total_pred = sum(d['n_predicted'] for d in daily_results)
    total_hit = sum(d['n_hit'] for d in daily_results)
    overall_hit_rate = round(total_hit / total_pred, 4) if total_pred > 0 else 0
    avg_daily_hit = round(total_hit / len(daily_results), 2) if daily_results else 0
    total_hc = sum(d.get('n_hc') or 0 for d in daily_results)
    total_hc_hit = sum(d.get('n_hc_hit') or 0 for d in daily_results)
    hc_hit_rate = round(total_hc_hit / total_hc, 4) if total_hc else None
    # 可交易口径：只在「D+1 开盘买得进」的样本里统计摸板（买不进的票不计入分母）
    total_tradable = sum(d.get('n_tradable') or 0 for d in daily_results)
    total_tradable_hit = sum(d.get('n_tradable_hit') or 0 for d in daily_results)
    tradeable_hit_rate = round(total_tradable_hit / total_tradable, 4) if total_tradable else None

    _cb(100, f'完成：{len(daily_results)} 天，命中率 {overall_hit_rate*100:.2f}%')
    return {
        'start_date': start_date,
        'end_date': end_date,
        'strategy': strategy,
        'top_k': top_k,
        'objective': 'rebound_v1' if strategy == 's5' else (
            DUAL_OBJECTIVE if daily_results and daily_results[0].get('n_hc') is not None
            else PREDICTION_OBJECTIVE),
        'n_days': len(daily_results),
        'total_predicted': total_pred,
        'total_hit': total_hit,
        'overall_hit_rate': overall_hit_rate,
        'avg_daily_hit': avg_daily_hit,
        'total_hc': total_hc,
        'total_hc_hit': total_hc_hit,
        'hc_hit_rate': hc_hit_rate,
        'total_tradable': total_tradable,
        'total_tradable_hit': total_tradable_hit,
        'tradeable_hit_rate': tradeable_hit_rate,
        'daily_results': daily_results[-60:],  # 只返回最近 60 天明细
        'has_sklearn': HAS_SKLEARN,
    }


# ════════════════════════════════════════════
# 查询
# ════════════════════════════════════════════
def get_qfq_data_quality(conn, as_of_date=None, stale_days=3):
    """Return lightweight freshness metadata for the prediction dashboard."""
    today = as_of_date or datetime.now().strftime('%Y-%m-%d')
    try:
        row = conn.execute(
            "SELECT MAX(date) FROM qfq_daily"
        ).fetchone()
        latest = row[0] if row and row[0] else None
        if not latest:
            return {
                'latest_qfq_date': None, 'lag_calendar_days': None,
                'latest_row_count': 0, 'latest_symbol_count': 0,
                'is_stale': True, 'stale_after_days': stale_days,
            }
        counts = conn.execute(
            "SELECT COUNT(*), COUNT(DISTINCT symbol) FROM qfq_daily WHERE date=?",
            (latest,),
        ).fetchone()
        try:
            lag = (datetime.strptime(today[:10], '%Y-%m-%d') -
                   datetime.strptime(latest[:10], '%Y-%m-%d')).days
        except (TypeError, ValueError):
            lag = None
        return {
            'latest_qfq_date': latest,
            'lag_calendar_days': lag,
            'latest_row_count': int(counts[0] or 0) if counts else 0,
            'latest_symbol_count': int(counts[1] or 0) if counts else 0,
            'is_stale': bool(lag is None or lag > stale_days),
            'stale_after_days': stale_days,
        }
    except Exception:
        return {
            'latest_qfq_date': None, 'lag_calendar_days': None,
            'latest_row_count': 0, 'latest_symbol_count': 0,
            'is_stale': True, 'stale_after_days': stale_days,
        }


def get_today_predictions(conn, predict_date=None, strategy=DEFAULT_STRATEGY):
    """获取某日预测（默认最近一次）。"""
    strategy = valid_strategy(strategy)
    c = conn.cursor()
    if predict_date is None:
        c.execute("SELECT MAX(predict_date) FROM limit_up_predictions WHERE strategy=?",
                  (strategy,))
        row = c.fetchone()
        if not row or not row[0]:
            return None
        predict_date = row[0]

    # 双层 v2 列（high_confidence/hc_prob/actual_d1_touch/可买性列）旧库缺列时逐级降级
    try:
        c.execute(
            "SELECT predict_date, target_date, symbol, name, score, rank, "
            "       actual_limit_up, actual_pct, features_json, high_confidence, hc_prob, actual_d1_touch, "
            "       actual_d1_fillable, actual_tradeable_hit "
            "FROM limit_up_predictions WHERE predict_date=? AND strategy=? ORDER BY rank ASC",
            (predict_date, strategy),
        )
        raw_rows = c.fetchall()
    except Exception:
        try:
            c.execute(
                "SELECT predict_date, target_date, symbol, name, score, rank, "
                "       actual_limit_up, actual_pct, features_json, high_confidence, hc_prob, actual_d1_touch "
                "FROM limit_up_predictions WHERE predict_date=? AND strategy=? ORDER BY rank ASC",
                (predict_date, strategy),
            )
            raw_rows = [tuple(r) + (-1, -1) for r in c.fetchall()]
        except Exception:
            c.execute(
                "SELECT predict_date, target_date, symbol, name, score, rank, "
                "       actual_limit_up, actual_pct, features_json "
                "FROM limit_up_predictions WHERE predict_date=? AND strategy=? ORDER BY rank ASC",
                (predict_date, strategy),
            )
            raw_rows = [tuple(r) + (0, None, -1, -1, -1) for r in c.fetchall()]
    predictions = []
    target_date = None
    # 旧预测记录的 features_json 缺 today_volume / sector 字段，需补查
    # 收集需要补的 (symbol, predict_date) 列表
    need_volume = [(r[2], r[0]) for r in raw_rows]
    volume_map = {}
    sector_map = {}
    if need_volume:
        syms = list({s for s, _ in need_volume})
        pdate = need_volume[0][1]
        pdate_norm = pdate.replace('-', '')  # daily_snapshot 用 YYYYMMDD
        placeholders = ','.join('?' * len(syms))
        # 一次性查 qfq_daily.volume 和 daily_snapshot.sector
        try:
            c.execute(
                f"SELECT symbol, volume FROM qfq_daily "
                f"WHERE date=? AND symbol IN ({placeholders})",
                (pdate, *syms),
            )
            volume_map = {row[0]: row[1] for row in c.fetchall() if row[1] is not None}
        except Exception:
            pass
        try:
            c.execute(
                f"SELECT symbol, sector FROM daily_snapshot "
                f"WHERE date=? AND symbol IN ({placeholders})",
                (pdate_norm, *syms),
            )
            sector_map = {row[0]: row[1] for row in c.fetchall() if row[1]}
        except Exception:
            pass
        # daily_snapshot.sector 普遍为空 → 从 stock_industries 表取行业大类
        try:
            c.execute(
                f"SELECT symbol, industry FROM stock_industries "
                f"WHERE symbol IN ({placeholders})",
                syms,
            )
            for _s, _ind in c.fetchall():
                if _ind and not sector_map.get(_s):
                    sector_map[_s] = _ind
        except Exception:
            pass

    for r in raw_rows:
        feats = json.loads(r[8]) if r[8] else {}
        if target_date is None:
            target_date = r[1]
        # 旧记录补 today_volume（从 qfq_daily 实时查）
        today_volume = feats.get('today_volume')
        if today_volume is None:
            today_volume = volume_map.get(r[2])
        # 旧记录补 sector：features_json → daily_snapshot → stock_industries
        sector = feats.get('sector')
        if not sector:
            sector = sector_map.get(r[2])
        # 可买性：新批次取 features_json 已存值；旧批次按规则校准现算兜底
        tradability = feats.get('tradability')
        unfill_risk = feats.get('unfill_risk')
        if not tradability:
            try:
                _tf = assess_tradability(dict(feats))
                tradability = _tf.get('tradability')
                unfill_risk = _tf.get('unfill_risk')
            except Exception:
                tradability, unfill_risk = None, None
        predictions.append({
            'predict_date': r[0], 'target_date': r[1], 'symbol': r[2], 'name': r[3],
            'score': r[4], 'rank': r[5],
            'actual_limit_up': r[6], 'actual_pct': r[7],
            'high_confidence': int(r[9] or 0),
            'hc_prob': r[10],
            'actual_d1_touch': r[11] if r[11] is not None else -1,
            'actual_d1_fillable': r[12] if r[12] is not None else -1,
            'actual_tradeable_hit': r[13] if r[13] is not None else -1,
            'tradability': tradability,
            'unfill_risk': unfill_risk,
            'p_unfillable': feats.get('p_unfillable'),
            'p_trade': feats.get('p_trade'),
            'd1_pct': None,   # 由下方按 target_date 批量回填（D+1 当日涨跌幅）
            'p_touch5d': feats.get('p_touch5d'),
            'p_touch5d_raw': feats.get('p_touch5d_raw'),
            'hc_threshold': feats.get('hc_threshold'),
            'prediction_objective': feats.get('prediction_objective'),
            'consec_boards': feats.get('consec_boards', 0),
            'is_first_board': feats.get('is_first_board', 0),
            'today_pct': feats.get('today_pct', 0),
            'vol_ratio': feats.get('vol_ratio', 0),
            'turnover_rate': feats.get('turnover_rate', None),
            'circ_mc_log': feats.get('circ_mc_log', None),
            'amplitude': feats.get('amplitude', 0),
            'never_opened': feats.get('never_opened', 0),
            'prev_gap': feats.get('prev_gap', 0),
            'rsi': feats.get('rsi', 0),
            'dist_to_high': feats.get('dist_to_high', 0),
            'pct_5d': feats.get('pct_5d', 0),
            'pct_10d': feats.get('pct_10d', 0),
            'market_limit_count': feats.get('market_limit_count', 0),
            'close': feats.get('close', 0),
            'ml_prob': feats.get('ml_prob', None),
            'rule_score': feats.get('rule_score', 0),
            'limit_pct': feats.get('limit_pct', 9.5),
            'sector': sector or None,
            'today_volume': today_volume,
        })

    # 目标日（D+1）全市场涨停数：仅当目标日数据已就绪时计算，否则为 None
    # 兼容生成时 target_date=NULL（生成时目标日数据未入库）的情况：
    #   若数据库里已有 > predict_date 的交易日，则补算 target_date
    target_market_limit_count = None
    if not target_date:
        c.execute("SELECT MIN(date) FROM qfq_daily WHERE date > ?", (predict_date,))
        row = c.fetchone()
        if row and row[0]:
            target_date = row[0]
            # 回填数据库，避免下次重复查询
            c.execute(
                "UPDATE limit_up_predictions SET target_date=? "
                "WHERE predict_date=? AND strategy=? AND target_date IS NULL",
                (target_date, predict_date, strategy),
            )
            conn.commit()
    # Also backfill the daily-stats row whenever the target day becomes
    # available.  The legacy detail-only update above is kept for compatibility.
    if target_date:
        target_date = _sync_prediction_target_date(
            conn, predict_date, strategy, target_date
        ) or target_date
        c.execute("SELECT COUNT(*) FROM qfq_daily WHERE date=?", (target_date,))
        if c.fetchone()[0] > 0:
            target_market_limit_count = _count_market_limit_ups(conn, target_date)

    # D+1 当日涨跌幅（次日收盘 vs 预测日收盘）。
    # 用途：主口径要等 5 个交易日窗口走完才验证，而 D+1 数据次日就有——明细表先用
    # 它兜底展示，否则刚过一天的批次整表都是「待验证」和「—」，看不出任何结果。
    # 与前端的 actual_d1_touch 同源（同一个 target_date），前端会标注成 D+1 口径。
    #
    # 注意别走 qfq_daily.pct_chg：该列全表都是 NULL（入库时没回填），现算最稳。
    # 两边同取前复权收盘价，比值口径一致。
    if target_date and predictions:
        try:
            _d1_syms = sorted({p['symbol'] for p in predictions if p.get('symbol')})
            _d1_ph = ','.join('?' * len(_d1_syms))
            c.execute(
                f"SELECT symbol, close FROM qfq_daily WHERE date=? AND symbol IN ({_d1_ph})",
                (target_date, *_d1_syms),
            )
            _d1_close = {r[0]: r[1] for r in c.fetchall() if r[1]}
            for p in predictions:
                _base = p.get('close')
                _nxt = _d1_close.get(p['symbol'])
                if _base and _nxt:
                    p['d1_pct'] = round((_nxt - _base) / _base * 100, 2)
        except Exception:
            pass

    return {
        'predict_date': predict_date,
        'target_date': target_date,
        'strategy': strategy,
        'predictions': predictions,
        'data_quality': get_qfq_data_quality(conn, predict_date),
        'target_market_limit_count': target_market_limit_count,
        'n_high_confidence': sum(1 for p in predictions if p.get('high_confidence')),
        # 可买性分组计数：可买名单=非 unfillable（含 caution 标注），观察名单=unfillable
        'n_buyable': sum(1 for p in predictions
                         if p.get('tradability') != TRADABILITY_UNFILLABLE),
        'n_unfillable': sum(1 for p in predictions
                            if p.get('tradability') == TRADABILITY_UNFILLABLE),
        # Keep the metric definitions explicit for API consumers.  A 5-day
        # touch is not the same as a next-day or executable hit.
        'verification': {
            'main': {
                'label': 'D+5摸板率',
                'objective': DUAL_OBJECTIVE,
                'window_trading_days': MAIN_HORIZON_DAYS,
            },
            'high_confidence': {
                'label': 'D+1摸板率',
                'window_trading_days': 1,
            },
            'tradeable': {
                'label': '可交易命中率',
                'definition': 'D+1可买入且窗口内摸板',
            },
        },
    }


def get_history(conn, limit=30, strategy=DEFAULT_STRATEGY):
    """获取历史预测统计（双层口径含高置信子集统计）。"""
    strategy = valid_strategy(strategy)
    c = conn.cursor()
    try:
        c.execute(
            "SELECT s.predict_date, s.target_date, s.n_predicted, s.n_hit, s.hit_rate, "
            "       s.verified, s.created_at, AVG(p.score) as avg_score, "
            "       s.n_hc, s.n_hc_hit, s.hc_hit_rate, s.hc_verified, "
            "       s.n_tradable, s.n_tradable_hit, s.tradeable_hit_rate "
            "FROM limit_up_daily_stats s "
            "LEFT JOIN limit_up_predictions p ON p.predict_date = s.predict_date "
            "     AND p.strategy = s.strategy "
            "WHERE s.strategy=? "
            "GROUP BY s.predict_date "
            "ORDER BY s.predict_date DESC LIMIT ?",
            (strategy, limit),
        )
        rows = c.fetchall()
    except Exception:
        c.execute(
            "SELECT s.predict_date, s.target_date, s.n_predicted, s.n_hit, s.hit_rate, "
            "       s.verified, s.created_at, AVG(p.score) as avg_score "
            "FROM limit_up_daily_stats s "
            "LEFT JOIN limit_up_predictions p ON p.predict_date = s.predict_date "
            "     AND p.strategy = s.strategy "
            "WHERE s.strategy=? "
            "GROUP BY s.predict_date "
            "ORDER BY s.predict_date DESC LIMIT ?",
            (strategy, limit),
        )
        rows = [tuple(r) + (0, 0, None, 0, 0, 0, None) for r in c.fetchall()]

    # D+1 摸板口径：actual_d1_touch 就绪即统计（不等 5 日窗口），用于历史表「命中数/命中率」列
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

    out = []
    for r in rows:
        _ne, _nh = d1_map.get(r[0], (0, 0))
        out.append({
            'predict_date': r[0], 'target_date': r[1],
            'n_predicted': r[2], 'n_hit': r[3], 'hit_rate': r[4], 'verified': r[5],
            'verified_at': r[6],
            'avg_score': round(r[7], 4) if r[7] is not None else None,
            'n_hc': r[8] or 0, 'n_hc_hit': r[9] or 0,
            'hc_hit_rate': round(r[10], 4) if (r[10] and r[8]) else None,
            'hc_verified': r[11] or 0,
            'n_tradable': r[12] or 0, 'n_tradable_hit': r[13] or 0,
            # 0% 也是有效值（可成交但全没摸到），只有 n_tradable=0 才是「无数据」
            'tradeable_hit_rate': round(r[14] or 0, 4) if (r[12] or 0) > 0 else None,
            'd1_n_eval': _ne, 'd1_n_hit': _nh,
            'd1_hit_rate': round(_nh / _ne, 4) if _ne > 0 else None,
        })
    return out


def get_latest_unverified(conn, strategy=DEFAULT_STRATEGY):
    """获取最近一个未验证的预测日。"""
    strategy = valid_strategy(strategy)
    c = conn.cursor()
    c.execute(
        "SELECT predict_date FROM limit_up_daily_stats WHERE verified=0 AND strategy=? "
        "ORDER BY predict_date DESC LIMIT 1",
        (strategy,),
    )
    row = c.fetchone()
    return row[0] if row else None


def get_strategy_compare(conn, start_date=None, end_date=None, limit=120):
    """返回各策略每日已验证命中率的对比序列（对齐到相同的日期轴）。

    返回：
        {
          'strategies': ['s1', 's2', 's3'],
          'dates': [日期列表(升序，已截断到最近 limit 天)],
          'series': {'s1': [命中率或 None, ...], 's2': [...], 's3': [...]},
        }
    """
    c = conn.cursor()
    where = "WHERE verified=1"
    args = []
    if start_date:
        where += " AND predict_date >= ?"
        args.append(start_date)
    if end_date:
        where += " AND predict_date <= ?"
        args.append(end_date)
    c.execute(
        f"SELECT strategy, predict_date, hit_rate FROM limit_up_daily_stats {where} "
        f"ORDER BY predict_date ASC",
        args,
    )
    strategies = [s['id'] for s in STRATEGIES]
    date_map = {}  # date -> {sid: hit_rate}
    for sid, pdate, hr in c.fetchall():
        date_map.setdefault(pdate, {})[sid] = hr
    dates = sorted(date_map.keys())
    if limit and len(dates) > limit:
        dates = dates[-limit:]
    series = {}
    for sid in strategies:
        series[sid] = [date_map.get(d, {}).get(sid) for d in dates]
    return {'strategies': strategies, 'dates': dates, 'series': series}
