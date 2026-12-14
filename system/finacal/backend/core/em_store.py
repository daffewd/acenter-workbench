# -*- coding: utf-8 -*-
"""东财实盘收益 · 本地每日快照（一天拉一次，历史不重复请求）。

为什么要这层
------------
`em_web.py` 是直连接口的实时读取层，每次调用都要打 jywgmix，而且东财那边的
历史数据（去年、上个月的月度收益/交易统计）其实是**不会变的**——反复去拉既慢
又容易在客户端 cookie 失效时整页空白。这个模块把"数据"落盘，只让**最新的
那一两个月份**跟着每天刷新：

    data/finacal/em_daily/2026-10-26.json   每天一个文件，保留 400 天，可回溯
    data/finacal/em_daily/_trend.json       趋势曲线（覆盖写，跨天刷新）

合并规则（`_merge_months`）
--------------------------
- **上月 + 当月**：以东财线上为准（还在结算 / 盘中还在变）
- **更早的月**：沿用上一次快照里的值，不再依赖线上
  → 第一次构建时没有 prev，才全量取线上
这样即使某天接口抽风返回空/缺月，历史也不会被抹掉。

失败兜底
--------
线上拉不到（客户端没登录、cookie 失效、网络不通）时，`snapshot()` 返回
**最近一次成功的快照**并打上 `stale=True`，而不是抛错或给空——卡片和页面
仍然有数，只是标明「数据停在 X 月 X 日」。

只读：这里只做 GET 查询 + 写本地 JSON。
"""

import json
import os
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta

from core import em_web

_DIR = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                    'data', 'em_daily')
_KEEP_DAYS = 400                # 每天一个文件，留一年多
_TREND_FILE = os.path.join(_DIR, '_trend.json')
_STATS_UNITS = ('ALL', 'Y', 'M', 'W')

_lock = threading.Lock()
_mem = {'date': None, 'data': None, 'fail_ts': 0.0, 'fail_err': None, 'try_ts': 0.0}
_mem_trend = {'date': None, 'data': None, 'fail_ts': 0.0}
# 最近一次 _build() 失败的具体原因（_build 只能返回 None，原因单独放这儿）
_last_reason = ''

# 建快照失败后的冷却秒数。东财客户端没开时 _build() 要跑满 3~4s 才报错，
# 而失败**不写当天文件** → 不加冷却的话每次卡片/页面请求都会再卡 4s 重试。
_FAIL_COOLDOWN = 600

# 当天快照「还没定型」时的重试间隔。盘前 / 盘中抓到的是半成品（见 _settled），
# 这种数据不能写盘锁定，但也不能每条请求都重打东财。
# 盘中 10 分钟：工作台卡片 60s 轮询一次，间隔太长会让人觉得「不刷新」。
_RETRY_SECS = 600
_RETRY_SECS_IDLE = 21600

# 当天数据「定型」的时点。A 股 15:00 收盘，东财的当日盈亏/当月累计通常再晚半小时才结算。
# 🔴 不设这个门槛的话，09:31 第一次建快照就会定型并锁死 → 卡片显示的是「开盘一分钟的盈亏」，
# 收盘后的真实盈亏再也进不来。
_SETTLE_HHMM = '1530'


def _can_settle_now():
    """现在这个时点，能不能把当天数据定下来（写盘）。"""
    return time.strftime('%H%M') >= _SETTLE_HHMM


def _settled(snap):
    """这份快照是不是**定型**了（能不能写盘、并当作「今天已更新」锁住一整天）。

    🔴 两个条件缺一不可：
    1. 有当日盈亏 —— 东财在**盘前**返回的 `today_profit` 是 None，而且「当月累计」
       还没把上一个交易日的盈亏结算进去（实测 10-27 00:00 抓到 `-4724.4`，
       而 10-26 收盘是 `-4780.4`，差的就是 10-26 那 -56）；
    2. 已经过了 `_SETTLE_HHMM` —— 盘中的盈亏是跳动的，锁住就等于永远看不到收盘值。

    这种半成品一旦写盘，`today_cached` 就会把它锁到当天结束，**收盘后的真实盈亏
    再也进不来**。所以只认「收盘后、有当日盈亏」的那一份。
    """
    return (bool(snap) and snap.get('today_profit') is not None
            and not snap.get('partial'))


def _retry_gap():
    """未定型时的重试间隔。

    - 已过 `_SETTLE_HHMM`：5 分钟试一次（等东财把当天数据结算出来，别让用户等太久）
    - 交易日盘中：半小时
    - 非交易日：6 小时（东财也不会变）
    """
    if _can_settle_now():
        return 300
    try:
        from core import trading_utils
        if not trading_utils.is_today_trading_day():
            return _RETRY_SECS_IDLE
    except Exception:
        pass
    return _RETRY_SECS


def _today():
    return time.strftime('%Y-%m-%d')


def _this_month():
    return time.strftime('%Y-%m')


def _last_month():
    """上一个自然月 'YYYY-MM'。月初时上个月可能还没结算完，所以它也算「最新」。"""
    t = time.localtime()
    y, m = t.tm_year, t.tm_mon - 1
    if m < 1:
        y, m = y - 1, 12
    return '%04d-%02d' % (y, m)


def _read_json(path):
    try:
        with open(path, 'r', encoding='utf-8') as f:
            return json.load(f)
    except Exception:
        return None


def _write_json(path, data):
    tmp = path + '.tmp'
    try:
        with open(tmp, 'w', encoding='utf-8') as f:
            json.dump(data, f, ensure_ascii=False, separators=(',', ':'))
        os.replace(tmp, path)
    except Exception:
        try:
            os.remove(tmp)
        except OSError:
            pass
        raise


def _snapshot_files():
    try:
        names = [n for n in os.listdir(_DIR) if n.endswith('.json') and not n.startswith('_')]
    except OSError:
        return []
    return sorted(names)


def _prev_snapshot():
    """最近一个**不是今天**的快照（今天已存在时，它的前一份）。"""
    today = _today() + '.json'
    for n in reversed(_snapshot_files()):
        if n != today:
            return _read_json(os.path.join(_DIR, n))
    # 只剩今天这一份 → 就把今天当 prev（重建时用来保历史）
    for n in reversed(_snapshot_files()):
        got = _read_json(os.path.join(_DIR, n))
        if got:
            return got
    return None


def _prune():
    files = _snapshot_files()
    for n in files[:-_KEEP_DAYS]:
        try:
            os.remove(os.path.join(_DIR, n))
        except OSError:
            pass


# ─────────────────────────────────────────────
# 采集
# ─────────────────────────────────────────────

def _fetch_stats(unit):
    """单个区间的交易画像（3 个接口）。失败返回 None，绝不补零。"""
    try:
        r = em_web.trading_stats(unit, use_cache=False)
        return r if r.get('ok') else None
    except Exception:
        return None


def _collect():
    """从东财拉一整包原始数据（并发）。任何一块失败都只是对应字段为空。"""
    os.makedirs(_DIR, exist_ok=True)
    pool = ThreadPoolExecutor(max_workers=6)
    try:
        f_total = pool.submit(em_web.profit_total, use_cache=False)
        f_month = pool.submit(em_web.profit_month, None, None, False)
        f_series = pool.submit(em_web.monthly_series, False)
        f_asset = pool.submit(em_web.trend, 'ALL', 'asset', None, False)
        futures = {u: pool.submit(_fetch_stats, u) for u in _STATS_UNITS}
        total = f_total.result()
        month = f_month.result()
        series = f_series.result()
        asset = f_asset.result()
        stats = {u: f.result() for u, f in futures.items()}
    finally:
        pool.shutdown(wait=False)

    months = series.get('months') if series.get('ok') else None
    if months is None:
        # 拼不出月度序列 → 整个快照没意义，交给上层判空
        return None

    return {
        'total': total if total.get('ok') else None,
        'month': month if month.get('ok') else None,
        'months': months,
        'asset_monthly': [p for p in (asset.get('points') or [])] if asset.get('ok') else [],
        'stats': stats,
        # 失败原因（给上层拼提示用，不参与落盘）
        'err': (total.get('msg') or month.get('msg') or series.get('msg') or ''),
    }


def _merge_months(new_months, prev):
    """历史月沿用上一次快照的值，只有「上月 + 当月」跟着线上走。"""
    if not prev:
        return new_months
    keep_from = _last_month()
    old = {}
    for m in prev.get('months') or []:
        if m.get('month'):
            old[m['month']] = m
    merged = {}
    # 线上带来的全部月份（含最新）
    for m in new_months:
        key = m.get('month')
        if not key:
            continue
        if key < keep_from and key in old:
            merged[key] = old[key]      # 历史月：用旧值，避免被偶发空值覆盖
        else:
            merged[key] = m
    newest_online = max([m.get('month') for m in new_months if m.get('month')] or [''])
    # 旧快照里还有、线上这次没返回的月份 → 补回来
    for key, m in old.items():
        if key in merged:
            continue
        # 历史月：线上少给是常态，直接补。
        # 🔴 最近月（>= keep_from）：只有线上整体截断在更早月份（newest_online < key）时
        # 才补——这说明接口被降级了（登录态失效时 ALL 曲线会返回空壳），不补的话
        # 上一份快照的「上月/当月」会被直接抹掉，页面从「11-06 有数」倒退成「无数据」。
        # 反之若线上给到了更新月份却没这一行，就是东财真的清掉了，不拿旧值顶。
        if key < keep_from or key > newest_online:
            merged[key] = m
    return [merged[k] for k in sorted(merged)]


def _years_from_months(months):
    """年汇总在本地算（收益额相加、收益率链式连乘），不再额外打接口。"""
    buckets = {}
    for m in months:
        buckets.setdefault(str(m.get('month') or '')[:4], []).append(m)
    years = []
    for y in sorted(buckets):
        rows = buckets[y]
        rated = [x for x in rows if isinstance(x.get('profit'), (int, float))]
        profit = sum(x['profit'] for x in rated)
        best = max(rated, key=lambda x: x['profit']) if rated else None
        worst = min(rated, key=lambda x: x['profit']) if rated else None
        years.append({
            'year': y,
            'profit': profit if rated else None,
            'rate': em_web._chain([x.get('rate') for x in rows]),
            'bench_rate': em_web._chain([x.get('bench_rate') for x in rows]),
            'months': len(rated),
            'win_months': len([x for x in rated if x['profit'] > 0]),
            'loss_months': len([x for x in rated if x['profit'] < 0]),
            'best': ({'month': best['month'], 'profit': best['profit']} if best else None),
            'worst': ({'month': worst['month'], 'profit': worst['profit']} if worst else None),
        })
    return years


def _build():
    """构建今天的快照并入盘。返回快照 dict（失败返回 None）。"""
    global _last_reason
    _last_reason = ''
    prev = _prev_snapshot()
    raw = _collect()
    if not raw:
        _last_reason = '东财月度序列取不到（客户端未登录 / cookie 失效？）'
        return None
    # 🔴 总收益和当月明细**一个都没拿到** = 这条链路整体不可用（最典型就是客户端
    # 登录超时）。这时候 monthly_series 可能还能回一段历史月（接口降级），照它建
    # 快照会得到一份「total=null / month=null / today_profit=null、月度只到上上个月」
    # 的残废数据：既算不出页面要的任何字段，又会顶掉上一份好快照
    # （account.py 拿它取不到数 → 报「无快照」→ 一路掉到 OCR 旧缓存）。
    # 直接判本次构建失败，交给 snapshot() 退回最近一份成功快照并标 stale。
    if not raw.get('total') and not raw.get('month'):
        _last_reason = '东财接口全部失败（%s）' % (
            (raw.get('err') or '客户端登录态失效，需在客户端重新登录'))
        return None
    months = _merge_months(raw['months'], prev)
    today = _today()
    month = raw.get('month') or {}
    # profit_month 接口给的 profit_rate_total 是 0.000000（服务端没算），
    # 当月收益率用月度序列里那条（与年度表同源），别把 0 当真实收益率展示
    cur_m = next((m for m in months if m.get('month') == _this_month()), None)
    if month and cur_m:
        month = dict(month)
        month['profit_total'] = cur_m.get('profit')
        month['profit_rate_total'] = cur_m.get('rate')
    today_profit = None
    for d in month.get('days') or []:
        if d.get('date') == today:
            today_profit = d.get('profit')

    snap = {
        'date': today,
        'built_at': int(time.time()),
        'stale': False,
        'source': 'jywgmix.18.cn /AccountAnalyze/Api/*',
        'total': raw.get('total'),
        'month': month,
        'today_profit': today_profit,
        'months': months,
        'years': _years_from_months(months),
        'asset_monthly': raw.get('asset_monthly') or [],
        'stats': raw.get('stats') or {},
        'stats_units': list(_STATS_UNITS),
    }
    if _settled(snap) and _can_settle_now():
        _write_json(os.path.join(_DIR, today + '.json'), snap)
        _prune()
    else:
        # 🔴 半成品（盘前 / 盘中 / 非交易日）**不落盘**：
        # 一旦写下去 today_cached 就会把它锁到当天结束，收盘后的真实盈亏再也进不来。
        # 只在内存里给这一次，等 15:30 后数据定型了再正式写。
        snap['partial'] = True
    # 趋势曲线跟着一起刷新（同一批 cookie，省一轮）
    _build_trend(settled=_settled(snap))
    return snap


def _build_trend(settled=False):
    """日粒度趋势曲线（本周/本月/今年/近一年），覆盖写到 _trend.json。

    只保最新一天：曲线每天都会往后追加一个点，留历史意义不大。

    ``settled`` 记在文件里：**盘前那份曲线的最后一个点还是空的**，不能当成
    「今天已更新」，否则收盘后 `trend()` 会一直命中它，曲线停在盘前。
    """
    want = []
    for unit in ('W', 'M', 'Y', 'P1Y', 'ALL'):
        for mode in ('profit', 'asset'):
            want.append((unit, mode, None))
        want.append((unit, 'profitrate', em_web.DEFAULT_BENCH))
    out = {}
    pool = ThreadPoolExecutor(max_workers=6)
    try:
        futs = {(u, m, i): pool.submit(em_web.trend, u, m, i, False)
                for (u, m, i) in want}
        for key, f in futs.items():
            try:
                r = f.result()
            except Exception:
                continue
            if r.get('ok'):
                out['%s|%s|%s' % (key[0], key[1], key[2] or '')] = r
    finally:
        pool.shutdown(wait=False)
    if not out:
        return None
    # 🔴 登录态失效时东财会返回 ok=True 但 points 为空 —— 直接写盘就把好数据抹了
    # （2026-11-29 就这么丢过一次：整条日曲线变成 15 个空序列）。宁可保留旧文件。
    if not any((v.get('points') or []) for v in out.values()):
        print('[em-store] 趋势接口返回全空（多半是登录态失效），保留旧缓存不覆盖', flush=True)
        return None
    data = {'date': _today(), 'built_at': int(time.time()),
            'settled': bool(settled), 'series': out}
    os.makedirs(_DIR, exist_ok=True)
    _write_json(_TREND_FILE, data)
    _mem_trend.update(date=_today(), data=data)
    return data


# ─────────────────────────────────────────────
# 对外
# ─────────────────────────────────────────────

def snapshot(force=False):
    """今天的快照。当天已经有了就直接读盘，**不会再打东财**。

    force=True：重建今天的文件（历史月仍然沿用旧值）。
    返回 (snap, err)；snap 为 None 时 err 说明原因。
    """
    today = _today()
    # 内存缓存只认「定型」的那份 —— 半成品不能锁住一整天
    if not force and _mem['date'] == today and _settled(_mem['data']):
        return _mem['data'], None

    path = os.path.join(_DIR, today + '.json')
    if not force:
        got = _read_json(path)
        if got and _settled(got):
            _mem.update(date=today, data=got)
            return got, None

        # 今天还没有「定型」的快照（盘前 / 非交易日 / 东财客户端没开）。
        # 1) 刚失败过 → 冷却期内直接给旧快照，别每条请求都去卡 4s
        if _mem['fail_ts'] and time.time() - _mem['fail_ts'] < _FAIL_COOLDOWN:
            prev = _read_json(path) or _prev_snapshot()
            if prev:
                prev = dict(prev)
                prev['stale'] = True
                prev['err'] = _mem['fail_err']
                prev['cooldown'] = int(_FAIL_COOLDOWN - (time.time() - _mem['fail_ts']))
                return prev, _mem['fail_err']
            return None, _mem['fail_err']
        # 2) 刚试过（未定型）→ 半小时内别再打东财，先拿手头这份顶着
        if _mem['try_ts'] and time.time() - _mem['try_ts'] < _retry_gap():
            # 🔴 优先用**今天刚抓到的 partial**（内存里那份），别退回昨天的文件：
            # 盘中没有当天文件，只看文件的话会「一次 10-27、一次 10-26」来回跳，
            # 表现就是卡片不刷新、与应用内不一致。
            base = _mem['data'] if (_mem['date'] == today and _mem['data']) else None
            if base is None:
                base = _read_json(path) or _prev_snapshot()
            if base:
                base = dict(base)
                base['partial'] = not _settled(base)
                base['stale'] = base.get('date') != today
                return base, None
            return None, '今天的收益数据还没出（盘前 / 非交易日），稍后再看'

    with _lock:
        if not force and _mem['date'] == today and _settled(_mem['data']):
            return _mem['data'], None
        try:
            snap = _build()
        except Exception as e:
            snap = None
            err = '%s: %s' % (e.__class__.__name__, e)
        else:
            err = None if snap else (_last_reason
                                     or '东财接口返回为空（客户端未登录 / cookie 失效？）')
    _mem['try_ts'] = time.time()
    if snap:
        _mem.update(date=today, data=snap, fail_ts=0.0, fail_err=None)
        return snap, None

    _mem.update(fail_ts=time.time(), fail_err=err)
    # 失败 → 退回最近一次成功的快照，标 stale
    prev = _prev_snapshot()
    if prev:
        prev = dict(prev)
        prev['stale'] = True
        prev['err'] = err
        return prev, err
    return None, err


def trend(unit='ALL', mode='profit', index_code=None, force=False):
    """趋势曲线：优先读本地当天缓存；unit=ALL 的曲线可以从快照直接重建。"""
    unit = em_web._norm_unit(unit)
    mode = mode if mode in ('asset', 'profit', 'profitrate') else 'profit'
    code = (index_code or em_web.DEFAULT_BENCH) if mode == 'profitrate' else None

    snap, _ = snapshot(force=False)

    # ALL + profit/profitrate 完全等价于月度序列，本地拼，零请求
    if unit == 'ALL' and snap and snap.get('months') and mode in ('profit', 'profitrate'):
        pts = []
        for m in snap['months']:
            if mode == 'profit':
                pts.append({'d': m['month'], 'profit': m.get('profit'),
                            'cum_profit': m.get('cum_profit')})
            else:
                pts.append({'d': m['month'], 'rate': m.get('cum_rate'),
                            'period_rate': m.get('rate'),
                            'bench_rate': m.get('bench_cum_rate'),
                            'bench_period_rate': m.get('bench_rate')})
        return {'ok': True, 'unit': unit, 'unit_label': em_web.UNIT_MAP[unit],
                'mode': mode, 'index_code': code, 'index_name': em_web.BENCH_MAP.get(code, ''),
                'granularity': 'month', 'points': pts, 'cached': True}
    if unit == 'ALL' and snap and snap.get('asset_monthly') and mode == 'asset':
        return {'ok': True, 'unit': unit, 'unit_label': em_web.UNIT_MAP[unit],
                'mode': mode, 'index_code': None, 'index_name': '',
                'granularity': 'month', 'points': snap['asset_monthly'], 'cached': True}

    key = '%s|%s|%s' % (unit, mode, code or '')
    # 🔴 settled_now 必须是「今天」的快照定型了才算数。登录态失效时 snapshot() 退回的
    # 是最近一次成功的**旧日期**快照（如 12-08），它 today_profit 有值、partial 为空，
    # _settled() 只看这两点就会把它误判成「今天已定型」→ 把今天这份已含新数据、只是
    # settled:false 的趋势缓存判废丢弃 → 重拉又全空 → 兜底到只到旧日期的本地快照，
    # 表现就是曲线长停不动（2026-12-14：数据其实已拉到 12-14，却被判废显示成停在 12-08）。
    # 旧快照没有资格判废今天的缓存 —— 必须加日期门槛。
    settled_now = bool(snap) and snap.get('date') == _today() and _settled(snap)
    td = _mem_trend['data'] if _mem_trend['date'] == _today() else None
    if td is None:
        td = _read_json(_TREND_FILE)
        if td and td.get('date') != _today():
            td = None                   # 跨天了 → 重建一次
    # 今天有缓存但它是**盘前**写的（最后一个点还没出），而快照现在已经定型
    # → 收盘后必须重建一次，否则曲线会一直停在盘前
    if td is not None and not td.get('settled') and settled_now:
        td = None
    if td is None or force:
        cooling = (_mem_trend['fail_ts'] and not force
                   and time.time() - _mem_trend['fail_ts'] < _FAIL_COOLDOWN)
        if cooling:
            td = {}                     # 刚失败过，别每次都重跑 15 个组合
            _mem_trend['date'] = _today()
        else:
            td = _build_trend(settled=settled_now) or {}
            _mem_trend['fail_ts'] = 0.0 if td else time.time()
    got = (td.get('series') or {}).get(key)
    if got and got.get('points'):          # 空序列等于没有（别再拿它当缓存命中）

        got = dict(got)
        got['cached'] = True
        return got
    # 缓存里没有（第一次点某个基准）→ 现场补一次，不写盘
    return em_web.trend(unit, mode, index_code)


def recent_days(days=30, snap=None):
    """最近 N 个自然日的每日盈亏（**跨月拼接**）。

    东财 ``profit_month`` 只给「当月」每日明细：月初（比如 11-06）只有 4~5 条，
    工作台卡片的柱状图就只剩四五根柱子。历史月份的每日明细其实已经在本地了
    —— 每天落盘的 ``em_daily/YYYY-MM-DD.json`` 里，``month.days`` 就是**那一天
    所在整月**的逐日盈亏。所以这里按文件名倒序把各月拼起来，零额外请求。

    优先级：``snap``（今天的内存快照，可能有盘中修正）> 磁盘上从新到旧，
    同一日期先到先得 —— 11-03 那份文件里 11-05 还是盘中值，必须让 11-06 的覆盖它。

    窗口以「最新一条数据的日期」为锚点往前推 N 个自然日（不是以系统今天为准），
    这样周末 / 长假 / 盘前也不会把窗口白白吃掉。缺哪天就少哪根柱，**绝不补零**。
    """
    merged = {}

    def _eat(s):
        for d in ((s or {}).get('month') or {}).get('days') or []:
            k = d.get('date')
            if k and d.get('profit') is not None and k not in merged:
                merged[k] = d['profit']

    _eat(snap)
    today = _today()
    # 最多回看 20 个快照文件：跨月最多只需要「上个月最后一份 + 当月那几份」，
    # 不设上限的话窗口凑不满时会一路读到 400 天前的文件（每个都是一份 JSON）。
    for name in reversed(_snapshot_files()[-20:]):
        if len(merged) >= days:
            break
        if name[:-5] == today and snap:
            continue                    # 今天那份已在内存里用过（磁盘版可能更旧）
        _eat(_read_json(os.path.join(_DIR, name)))
    if not merged:
        return []
    keys = sorted(merged)
    try:
        anchor = datetime.strptime(keys[-1], '%Y-%m-%d')
    except ValueError:
        anchor = datetime.now()
    floor = (anchor - timedelta(days=max(1, days) - 1)).strftime('%Y-%m-%d')
    return [{'date': k, 'profit': merged[k]} for k in keys if k >= floor]


def monthly(refresh=False):
    snap, err = snapshot(force=refresh)
    if not snap:
        return {'ok': False, 'msg': err, 'months': []}
    return {'ok': True, 'months': snap.get('months') or [],
            'date': snap.get('date'), 'stale': bool(snap.get('stale'))}


def yearly(refresh=False):
    snap, err = snapshot(force=refresh)
    if not snap:
        return {'ok': False, 'msg': err, 'years': []}
    return {'ok': True, 'years': snap.get('years') or [], 'months': snap.get('months') or [],
            'date': snap.get('date'), 'stale': bool(snap.get('stale'))}


# ── 按粒度重采样（2026-11-24 收益 tab 改版：日 / 周 / 月 / 年）──────────────
# 数据源只有两种：日频（接口 P1Y，最近一年）与月频（快照 months / asset_monthly）。
#   D → 近一年逐日（原样）
#   W → 近一年按自然周聚合（ISO 周）
#   M → 全部月份（等价于 unit=ALL）
#   Y → 全部年份（yearly()），资产取当年最后一个月的 asset
# 聚合口径按 mode 分开：盈亏求和、资产取组内最后一个、收益率连乘（没有日收益率时
# 退回用累计收益率首尾相除）。**不补零、不插值** —— 没有数据就是没有。
GRAIN_MAP = {'D': '日', 'W': '周', 'M': '月', 'Y': '年'}


def _week_key(date_str):
    """'2026-11-24' → ('2026-W48', '11-24~11-28')；解析失败返回 (None, '')。"""
    try:
        dt = datetime.strptime(str(date_str)[:10], '%Y-%m-%d')
    except (ValueError, TypeError):
        return None, ''
    iso = dt.isocalendar()
    start = dt - timedelta(days=iso[2] - 1)
    end = start + timedelta(days=4)
    return ('%04d-W%02d' % (iso[0], iso[1]),
            '%s~%s' % (start.strftime('%m-%d'), end.strftime('%m-%d')))


def _agg_week(points, mode):
    """把日频点按自然周聚合成周频点（保序）。"""
    groups = {}
    order = []
    for p in points:
        key, span = _week_key(p.get('d'))
        if not key:
            continue
        if key not in groups:
            groups[key] = {'rows': [], 'span': span}
            order.append(key)
        groups[key]['rows'].append(p)
    out = []
    for key in order:
        rows = groups[key]['rows']
        last = rows[-1]
        row = {'d': key, 'span': groups[key]['span'], 'n': len(rows)}
        if mode == 'profit':
            vals = [x.get('profit') for x in rows if isinstance(x.get('profit'), (int, float))]
            row['profit'] = round(sum(vals), 2) if vals else None
            row['cum_profit'] = last.get('cum_profit')
        elif mode == 'asset':
            row['asset'] = last.get('asset')
            row['mktval'] = last.get('mktval')
        else:
            row['rate'] = last.get('rate')
            row['bench_rate'] = last.get('bench_rate')
            # 周收益率 = 日收益率连乘；缺日收益率就退回「周末累计 / 周初前一天累计 − 1」
            acc, acc_b, n = 1.0, 1.0, 0
            for x in rows:
                r, rb = x.get('period_rate'), x.get('bench_period_rate')
                if isinstance(r, (int, float)):
                    acc *= (1 + r)
                    n += 1
                if isinstance(rb, (int, float)):
                    acc_b *= (1 + rb)
            row['period_rate'] = (acc - 1) if n else None
            row['bench_period_rate'] = (acc_b - 1) if n else None
        out.append(row)
    return out


def _local_daily_points(days=120):
    """拿本地每日快照拼一条逐日盈亏（登录态失效时的兜底，**不是**补录）。

    只覆盖本地快照还留着的日子（每个文件存的是它那天的整月明细），拼不出整年。
    补上真正缺的那几天只能等会话恢复后重拉，见 ``backfill()``。
    """
    try:
        snap, _ = snapshot(force=False)
    except Exception:                           # noqa: BLE001
        snap = None
    out, cum = [], 0.0
    for r in recent_days(days, snap):
        v = r.get('profit')
        if v is None:
            continue
        cum += v
        out.append({'d': r.get('date'), 'profit': round(v, 2), 'cum_profit': round(cum, 2)})
    return out


def series(grain='M', mode='profit', index_code=None):
    """按粒度取一条趋势序列（收益 tab 的 日/周/月/年 切换）。

    返回统一结构：{ok, grain, grain_label, mode, points[], index_name, window_note}
    前端只按 mode 取字段，不关心数据是日频还是月频来的。
    """
    grain = (grain or 'M').strip().upper()[:1]
    if grain not in GRAIN_MAP:
        grain = 'M'
    mode = mode if mode in ('asset', 'profit', 'profitrate') else 'profit'
    code = (index_code or em_web.DEFAULT_BENCH) if mode == 'profitrate' else None
    base = {'grain': grain, 'grain_label': GRAIN_MAP[grain], 'mode': mode,
            'index_code': code, 'index_name': em_web.BENCH_MAP.get(code, '')}

    if grain in ('D', 'W'):
        r = trend('P1Y', mode, code)
        pts = [p for p in (r.get('points') or []) if p.get('d')]
        local = False
        if not pts and mode == 'profit':
            # 登录态失效 → 东财拉不到，先用本地快照把「有的日子」画出来（缺的那几天仍然缺）
            pts = _local_daily_points()
            local = bool(pts)
        if not pts:
            return dict(base, ok=False, msg=r.get('msg') or '近一年曲线取不到', points=[])
        if grain == 'W':
            pts = _agg_week(pts, mode)
            note = (('本地快照 · %d 周（登录态失效）' % len(pts)) if local
                    else ('近一年按周聚合 · %d 周' % len(pts)))
        else:
            note = (('本地快照 · %d 个交易日（登录态失效）' % len(pts)) if local
                    else ('近一年逐日 · %d 个交易日' % len(pts)))
        return dict(base, ok=True, points=pts, note=note, local=local,
                    cached=bool(r.get('cached')), missing=missing_days())

    if grain == 'M':
        r = trend('ALL', mode, code)
        pts = [p for p in (r.get('points') or []) if p.get('d')]
        return dict(base, ok=True, points=pts, note='全部月份 · %d 个月' % len(pts),
                    cached=bool(r.get('cached')))

    # 年：收益/收益率取 yearly()，资产取 asset_monthly 里每年最后一个月的值
    snap, err = snapshot(force=False)
    if not snap:
        return dict(base, ok=False, msg=err or '快照不可用', points=[])
    if mode == 'asset':
        last_by_year = {}
        for p in snap.get('asset_monthly') or []:
            m = str(p.get('d') or '')
            if len(m) >= 4:
                last_by_year[m[:4]] = p
        pts = [{'d': y, 'asset': v.get('asset'), 'mktval': v.get('mktval')}
               for y, v in sorted(last_by_year.items())]
    else:
        pts = []
        for y in snap.get('years') or []:
            row = {'d': str(y.get('year') or '')}
            if mode == 'profit':
                row['profit'] = y.get('profit')
                row['cum_profit'] = y.get('cum_profit')
            else:
                row['rate'] = y.get('rate')        # 年收益率（月度链式）
                row['period_rate'] = y.get('rate')
                row['bench_rate'] = y.get('bench_rate')
                row['bench_period_rate'] = y.get('bench_rate')
            pts.append(row)
    return dict(base, ok=True, points=pts, note='全部年份 · %d 年' % len(pts), cached=True)


# ─────────────────────────────────────────────
# 补录：登录态掉线那几天没抓到的收益
# ─────────────────────────────────────────────
# 为什么会缺：`.18.cn` 会话是服务端过期，客户端没开的那几天谁都拉不到数据，
# `_trend.json` 的日频序列里就少了那几个交易日。东财 P1Y 一次返回整年日频，
# 所以**重拉一次就补齐**——不需要按天递增地补。
_BACKFILL = {'ts': 0.0, 'busy': False, 'ok': None, 'msg': '', 'missing': [],
             'filled': 0, 'at': None}
_BACKFILL_GAP_SEC = 1800      # 两次尝试至少隔半小时（一次要打十几个接口）
_BACKFILL_WINDOW = 40         # 只回看最近 40 个交易日：更早的缺是开户前，不算缺
_miss_cache = {'ts': 0.0, 'list': []}


def _trend_daily_points():
    td = _read_json(_TREND_FILE) or {}
    got = ((td.get('series') or {}).get('P1Y|profit|') or {})
    return td, [p for p in (got.get('points') or []) if p.get('d')]


def missing_days(window=_BACKFILL_WINDOW, fresh=False):
    """日趋势里缺的交易日（对照本地交易日历，60 秒内复用结果）。

    🔴 只认「本地日历说是交易日、但曲线里没有」的日子。别按「工作日没数据 = 休市」
    倒推 —— 11-26/11-27 就是被这个口径误标成「休」的，实际是登录态失效没拉到。
    """
    now = time.time()
    if not fresh and now - _miss_cache['ts'] < 60:
        return list(_miss_cache['list'])
    _, pts = _trend_daily_points()
    have = {str(p['d'])[:10] for p in pts}
    if not have:
        # 趋势缓存是空的（登录态失效被清过）→ 用本地快照拼出来的日子当「已有」，
        # 这样仍然能算出「哪几个交易日没录到」，而不是一句「没缺口」糊过去。
        try:
            have = {r['d'] for r in _local_daily_points() if r.get('d')}
        except Exception:                       # noqa: BLE001
            have = set()
    out = []
    if have:
        try:
            from core import trading_utils
            if getattr(trading_utils, '_trading_days', None) is None:
                try:
                    trading_utils.warmup()          # 库里那张 qfq_daily 才是真日历
                except Exception:                   # noqa: BLE001
                    pass
            cal = getattr(trading_utils, '_trading_days', None)
            end = datetime.now().date()
            start = end - timedelta(days=window * 2)
            # 🔴 不能用 trading_utils.is_trading_day()：库里没有的工作日它当交易日，
            # 国庆（10-05~07）这种就会被误算成「缺数据」。直接查日历集合。
            days = sorted(d for d in cal if start <= d <= end) if cal else [
                start + timedelta(days=i) for i in range((end - start).days + 1)
                if (start + timedelta(days=i)).weekday() < 5]
            want = [d.strftime('%Y-%m-%d') for d in days][-window:]
            # 只算「已有数据覆盖范围内」的缺口：更早的日子本地压根没留（快照只回溯几十天），
            # 报出来只会让人以为丢了数据。
            head = min(have)
            out = [d for d in want if d >= head and d not in have]
        except Exception as e:                  # noqa: BLE001
            print('[em-store] 交易日历不可用: %s' % e, flush=True)
    _miss_cache.update(ts=now, list=out)
    return out


def backfill(force=False):
    """补录缺的交易日：重建趋势（`snapshot(force=True)` 内部会连 `_build_trend()` 一起跑）。

    返回 {ok, missing[], filled, rebuilt, msg, skipped}。**调用方负责放到后台线程**，
    这个函数会阻塞几秒（要打东财）。
    """
    now = time.time()
    if _BACKFILL['busy']:
        return {'ok': False, 'skipped': 'busy', 'missing': list(_BACKFILL['missing'])}
    miss = missing_days(fresh=True)
    empty = not _trend_daily_points()[1]        # 整条日曲线都是空的 → 更该补
    if not miss and not empty and not force:
        _BACKFILL['missing'] = []
        return {'ok': True, 'missing': [], 'rebuilt': False, 'msg': '没有缺口'}
    if not force and now - _BACKFILL['ts'] < _BACKFILL_GAP_SEC:
        return {'ok': False, 'skipped': 'cooldown', 'missing': miss,
                'retry_in': int(_BACKFILL_GAP_SEC - (now - _BACKFILL['ts']))}
    _BACKFILL.update(busy=True, ts=now)
    try:
        snap, err = snapshot(force=True)
        left = missing_days(fresh=True)
        filled = len(miss) - len(left)
        ok = bool(snap) and not left
        msg = ('已补齐 %d 天' % filled) if (snap and not left) else (
            ('仍缺 %d 天：%s' % (len(left), '、'.join(left[-3:]))) if snap
            else (err or '拉取失败（客户端未登录 / cookie 失效）'))
        _BACKFILL.update(ok=ok, msg=msg, missing=left, filled=filled, at=now)
        print('[em-store] 补录: %s（原缺 %d 天）' % (msg, len(miss)), flush=True)
        return {'ok': ok, 'missing': left, 'filled': filled, 'rebuilt': True, 'msg': msg}
    except Exception as e:                      # noqa: BLE001
        _BACKFILL.update(ok=False, msg=str(e), missing=miss, at=now)
        return {'ok': False, 'missing': miss, 'rebuilt': False, 'msg': str(e)}
    finally:
        _BACKFILL['busy'] = False


def backfill_status():
    """给接口/前端看：缺哪几天、上次补录的结果。"""
    miss = missing_days()
    return {'missing': miss, 'count': len(miss),
            'has_daily': bool(_trend_daily_points()[1]),
            'last_at': _BACKFILL['at'],
            'last_at_hms': (time.strftime('%Y-%m-%d %H:%M:%S',
                                          time.localtime(_BACKFILL['at']))
                            if _BACKFILL['at'] else ''),
            'last_ok': _BACKFILL['ok'], 'last_msg': _BACKFILL['msg'],
            'filled': _BACKFILL['filled'], 'busy': _BACKFILL['busy'],
            'loop_alive': bool(_backfill_thread and _backfill_thread.is_alive())}


def _backfill_loop(interval=3600):
    """每小时看一眼：有缺就补一次。失败（登录态还没续上）就等下一轮。"""
    time.sleep(90)                              # 启动宽限：别和 init_db / 建快照抢资源
    while True:
        try:
            if missing_days(fresh=True):
                r = backfill()
                if not r.get('ok'):
                    # 补不上基本就是会话失效 → 交给登录态守卫（自带 6h / 每天 2 次节流，
                    # 拉起客户端会抢鼠标 20~60s，不能由这里无节制地干）
                    from core import em_session_guard
                    em_session_guard.check(trigger='backfill', allow_wake=True)
        except Exception as e:                  # noqa: BLE001
            print('[em-store] 补录异常: %s' % e, flush=True)
        time.sleep(interval)


_backfill_thread = None


def start_backfill(interval=3600):
    """起后台补录线程（幂等）。server.py 启动时调一次。"""
    global _backfill_thread
    if _backfill_thread and _backfill_thread.is_alive():
        return _backfill_thread
    _backfill_thread = threading.Thread(target=_backfill_loop, args=(interval,),
                                        daemon=True, name='em-backfill')
    _backfill_thread.start()
    return _backfill_thread


def stats(unit='ALL', refresh=False):
    unit = em_web._norm_unit(unit)
    snap, err = snapshot(force=refresh)
    if not snap:
        return {'ok': False, 'msg': err, 'unit': unit}
    got = (snap.get('stats') or {}).get(unit)
    if not got:
        # 当天建快照时这个区间没取到（接口偶发失败）→ 现场补，不写盘
        got = em_web.trading_stats(unit, use_cache=False)
    out = dict(got or {})
    out['date'] = snap.get('date')
    out['stale'] = bool(snap.get('stale'))
    return out


def current_month(refresh=False):
    """当月明细（日历 + 今日收益），给「东财收益」页和账号页用。"""
    snap, err = snapshot(force=refresh)
    if not snap:
        return {'ok': False, 'msg': err}
    month = snap.get('month') or {}
    # 当月总收益/收益率以合并后的月度序列为准（和年度表同源）
    cur = None
    for m in snap.get('months') or []:
        if m.get('month') == _this_month():
            cur = m
    out = {
        'ok': bool(month) or bool(cur),
        'source': 'cache',
        'date': snap.get('date'),
        'stale': bool(snap.get('stale')),
        'total': snap.get('total') or {},
        'month': month,
        'today_profit': snap.get('today_profit'),
    }
    if cur:
        out['month'] = dict(month or {})
        out['month']['profit_total'] = cur.get('profit')
        out['month']['profit_rate_total'] = cur.get('rate')
    return out


def status():
    """缓存状态（设置页 / 排查用）。"""
    files = _snapshot_files()
    # 🔴 判「今天」必须只看今天的文件：files[-1] 在盘前是**昨天**的那份，
    # 拿它判断 today_cached 永远是 true（昨天当然有当日盈亏）。
    today_snap = _read_json(os.path.join(_DIR, _today() + '.json')) or {}
    td = _read_json(_TREND_FILE) or {}
    size = 0
    for n in files:
        try:
            size += os.path.getsize(os.path.join(_DIR, n))
        except OSError:
            pass
    return {
        'dir': _DIR,
        'files': len(files),
        'first': files[0][:-5] if files else None,
        'last': files[-1][:-5] if files else None,
        'today_file': bool(today_snap),
        # 「今天已定型」≠「今天有文件」：盘前那份半成品不算数（见 _settled）
        'today_cached': _settled(today_snap),
        'partial': bool(today_snap.get('partial')),
        'bytes': size,
        'trend_date': td.get('date'),
        'trend_series': len((td.get('series') or {})),
        'stale': bool(today_snap.get('stale')),
    }


if __name__ == '__main__':
    import sys
    act = sys.argv[1] if len(sys.argv) > 1 else 'status'
    if act == 'status':
        print(json.dumps(status(), ensure_ascii=False, indent=1))
    elif act == 'build':
        s, e = snapshot(force=True)
        print(json.dumps({'ok': bool(s), 'err': e,
                          'date': (s or {}).get('date'),
                          'months': len((s or {}).get('months') or []),
                          'years': (s or {}).get('years')}, ensure_ascii=False, indent=1))
    elif act == 'show':
        s, e = snapshot()
        print(json.dumps(s if s else {'err': e}, ensure_ascii=False, indent=1)[:4000])
