# -*- coding: utf-8 -*-
"""QMT 实盘收益的每日本地快照。

和 `core/em_store.py` 同构（一天一个文件、收盘后定型、失败回退旧快照），
但**数据源能力差得多**，口径必须说清楚：

  em_store：东财有官方「收益分析」接口，日/月/年收益、基准、交易画像直接拿。
  qmt_store：xtquant 的 `XtAsset` 只有 cash / market_value / total_asset / frozen，
             **没有任何收益字段**（见 routes/account.py 顶部注释）。所以收益只能
             用「每日总资产差分」倒推：

                 当日盈亏 = 今日总资产 − 上一快照总资产 − 当日净出入金
                 累计收益 = 今日总资产 − 首个快照总资产 − Σ净出入金
                 当日收益率 = 当日盈亏 / 上一快照总资产

             ⚠️ 出入金没有接口可查（xttrader 不提供资金流水），只能手工登记：
                backend/data/qmt_transfers.json
                {"transfers": [{"date": "2026-10-27", "amount": 10000, "note": "转入"}]}
                （amount 为正 = 转入，负 = 转出）
             不登记就等于假设「当天没有出入金」—— 转钱进来会被算成当日盈利。
             这是本模块唯一的已知口径风险，别拿它当官方收益宣传。

每日一个文件 `data/qmt_daily/YYYY-MM-DD.json`，留 400 天。当天数据
**收盘后（15:30）才定型写盘**，盘中的值只在内存里给 —— 否则开盘一分钟的
资产就会被锁死一整天，收盘后的真实收益再也进不来。
"""

import json
import os
import threading
import time

_DIR = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                    'data', 'qmt_daily')
_KEEP_DAYS = 400
_TRANSFER_FILE = os.path.join(os.path.dirname(_DIR), 'qmt_transfers.json')

# 和 em_store 保持一致：A 股 15:00 收盘，券商端资产/浮盈通常再晚半小时才结算
_SETTLE_HHMM = '1530'
_TRY_GAP = 600                  # 未定型时的重试间隔（盘中 10 分钟）
_TRY_GAP_IDLE = 21600           # 连续拉不到（网关没开）时的间隔，6 小时
_FAIL_COOLDOWN = 600

_lock = threading.Lock()
_mem = {'date': None, 'data': None, 'try_ts': 0.0, 'fail_ts': 0.0, 'fail_err': None}


def _today():
    return time.strftime('%Y-%m-%d')


def _read_json(path):
    try:
        with open(path, 'r', encoding='utf-8') as f:
            return json.load(f)
    except Exception:
        return None


def _write_json(path, data):
    tmp = path + '.tmp'
    try:
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(tmp, 'w', encoding='utf-8') as f:
            json.dump(data, f, ensure_ascii=False, separators=(',', ':'))
        os.replace(tmp, path)
    except Exception:
        try:
            os.remove(tmp)
        except OSError:
            pass
        raise


def _files():
    try:
        names = [n for n in os.listdir(_DIR) if n.endswith('.json') and not n.startswith('_')]
    except OSError:
        return []
    return sorted(names)


def _can_settle_now():
    return time.strftime('%H%M') >= _SETTLE_HHMM


def _settled(snap):
    """定型 = 收盘后 + 拿到过真实资产 + 不是 partial（同 em_store 的判据）。"""
    return (bool(snap) and snap.get('total_asset') is not None
            and not snap.get('partial'))


# ─────────────────────────────────────────────
# 出入金
# ─────────────────────────────────────────────

def _transfers():
    """手工登记的出入金 {date: net_amount}。"""
    raw = _read_json(_TRANSFER_FILE) or {}
    out = {}
    for it in raw.get('transfers') or []:
        d = str(it.get('date') or '')
        if len(d) < 10:
            continue
        try:
            amt = float(it.get('amount') or 0)
        except (TypeError, ValueError):
            continue
        out[d] = out.get(d, 0.0) + amt
    return out


def list_transfers():
    return (_read_json(_TRANSFER_FILE) or {}).get('transfers') or []


def add_transfer(date, amount, note=''):
    """登记一笔出入金（amount 正 = 转入，负 = 转出）。同一天同金额同备注视为重复，不重复加。"""
    d = str(date or '').strip()
    if len(d) != 10 or d[4] != '-' or d[7] != '-':
        return False, '日期要写成 YYYY-MM-DD'
    try:
        amt = float(amount)
    except (TypeError, ValueError):
        return False, '金额不是数字'
    if amt == 0:
        return False, '金额不能为 0'
    raw = _read_json(_TRANSFER_FILE) or {}
    items = list(raw.get('transfers') or [])
    for it in items:
        if (str(it.get('date')) == d and abs(float(it.get('amount') or 0) - amt) < 0.005
                and str(it.get('note') or '') == str(note or '')):
            return True, '这笔已经登记过'
    items.append({'date': d, 'amount': round(amt, 2), 'note': str(note or ''),
                  'ts': int(time.time())})
    items.sort(key=lambda x: (str(x.get('date')), float(x.get('ts') or 0)))
    _write_json(_TRANSFER_FILE, {'transfers': items})
    return True, '已登记'


# ─────────────────────────────────────────────
# 采集
# ─────────────────────────────────────────────

def _collect():
    """从 QMT 网关拉账户 + 持仓浮盈。失败抛异常（由调用方转成 stale 回退）。"""
    from core.qmt_client import qmt
    from core import qmt_terminal as qt

    if not qt.gateway_port_open():
        raise RuntimeError('QMT 网关未启动（57800 未监听）')
    st = qmt.status()
    if not st.get('ok'):
        raise RuntimeError(st.get('error') or '网关无响应')
    sd = st.get('data') or {}
    if not sd.get('connected'):
        raise RuntimeError(sd.get('last_error') or 'QMT 客户端未连接交易账号（需 MiniQMT 登录）')

    acc = qmt.account()
    if not acc.get('ok'):
        raise RuntimeError(acc.get('error') or '账户查询失败')
    a = acc.get('data') or {}
    total_asset = float(a.get('total_asset') or 0)
    if total_asset <= 0:
        raise RuntimeError('账户总资产为 0（客户端未登录到资金账户？）')

    # 持仓浮盈：成本价用 open_price（摊薄成本），市值用 market_value。
    # 无持仓（成本 0）时给 None —— 0 会被误读成「不赚不亏」。
    float_profit = None
    float_profit_pct = None
    pos_count = 0
    positions = []
    pos = qmt.positions()
    if pos.get('ok'):
        rows = pos.get('data') or []
        pos_count = len(rows)
        cost = mv = 0.0
        for r in rows:
            qty = int(r.get('volume') or 0)
            px = float(r.get('avg_price') or 0)
            m = float(r.get('market_value') or 0)
            cost += px * qty
            mv += m
            positions.append({
                'symbol': str(r.get('symbol') or ''),
                'name': str(r.get('name') or ''),
                'volume': qty,
                'avg_price': round(px, 3),
                'market_value': round(m, 2),
                'float_profit': round(m - px * qty, 2) if px and qty else None,
            })
        if cost > 0:
            float_profit = round(mv - cost, 2)
            float_profit_pct = round(float_profit / cost * 100, 2)
    positions.sort(key=lambda x: -(x.get('market_value') or 0))

    return {
        'account_id': str(a.get('account_id') or sd.get('account_id') or ''),
        'total_asset': round(total_asset, 2),
        'market_value': round(float(a.get('market_value') or 0), 2),
        'cash': round(float(a.get('cash') or a.get('available') or 0), 2),
        'frozen': round(float(a.get('frozen') or 0), 2),
        'float_profit': float_profit,
        'float_profit_pct': float_profit_pct,
        'position_count': pos_count,
        'positions': positions,
    }


def _build():
    """构建今天的快照。定型才写盘，未定型只返回 partial。"""
    raw = _collect()
    today = _today()
    snap = dict(raw)
    snap.update({
        'date': today,
        'built_at': int(time.time()),
        'source': 'xtquant XtAsset / XtPosition',
    })
    if _settled(snap) and _can_settle_now():
        _write_json(os.path.join(_DIR, today + '.json'), snap)
        _prune()
    else:
        snap['partial'] = True
    return snap


def _prune():
    files = _files()
    for n in files[:-_KEEP_DAYS]:
        try:
            os.remove(os.path.join(_DIR, n))
        except OSError:
            pass


def _prev_snapshot():
    """最近一个**不是今天**的快照。"""
    today = _today() + '.json'
    for n in reversed(_files()):
        if n != today:
            return _read_json(os.path.join(_DIR, n))
    return None


# ─────────────────────────────────────────────
# 对外：当日快照
# ─────────────────────────────────────────────

def snapshot(force=False):
    """今天的快照。当天已定型就直接读盘，**不会再打网关**。

    force=True：重拉一次（历史日不动）。
    返回 (snap, err)。snap 里的 `stale=True` 表示「拿的是旧日期的数据」。
    """
    today = _today()
    if not force and _mem['date'] == today and _settled(_mem['data']):
        return _mem['data'], None

    path = os.path.join(_DIR, today + '.json')
    if not force:
        got = _read_json(path)
        if got and _settled(got):
            _mem.update(date=today, data=got)
            return got, None

        if _mem['fail_ts'] and time.time() - _mem['fail_ts'] < _FAIL_COOLDOWN:
            base = (_mem['data'] if _mem['date'] == today and _mem['data'] else None) \
                or _read_json(path) or _prev_snapshot()
            if base:
                base = dict(base)
                base['stale'] = base.get('date') != today
                base['err'] = _mem['fail_err']
                return base, _mem['fail_err']
            return None, _mem['fail_err']

        # 收盘后 5 分钟试一次（等券商端结算），盘中 10 分钟
        gap = 300 if _can_settle_now() else _TRY_GAP
        if _mem['try_ts'] and time.time() - _mem['try_ts'] < gap:
            # 🔴 优先用内存里今天刚拉到的 partial，别退昨天（否则一奇一偶来回跳）
            base = (_mem['data'] if _mem['date'] == today and _mem['data'] else None) \
                or _read_json(path) or _prev_snapshot()
            if base:
                base = dict(base)
                base['partial'] = not _settled(base)
                base['stale'] = base.get('date') != today
                return base, None
            return None, 'QMT 今天的资产还没取到'

    with _lock:
        if not force and _mem['date'] == today and _settled(_mem['data']):
            return _mem['data'], None
        try:
            snap = _build()
        except Exception as e:
            snap = None
            # 自己抛的 RuntimeError 是**说给用户看的**，别带 "RuntimeError:" 前缀
            err = str(e) if isinstance(e, RuntimeError) else '%s: %s' % (e.__class__.__name__, e)
        else:
            err = None
    _mem['try_ts'] = time.time()
    if snap:
        _mem.update(date=today, data=snap, fail_ts=0.0, fail_err=None)
        return snap, None

    _mem.update(fail_ts=time.time(), fail_err=err)
    prev = _prev_snapshot()
    if prev:
        prev = dict(prev)
        prev['stale'] = True
        prev['err'] = err
        return prev, err
    return None, err


# ─────────────────────────────────────────────
# 对外：序列 / 曲线 / 汇总
# ─────────────────────────────────────────────

def series():
    """每日序列（升序），每天带上「当日盈亏 / 当日收益率 / 累计收益」。

    每天的点只认**定型**的快照文件；今天若还是 partial，就临时拼在末尾
    （标 partial=True），让界面能显示盘中值但不写进历史。
    """
    trans = _transfers()
    rows = []
    for n in _files():
        d = n[:-5]
        s = _read_json(os.path.join(_DIR, n))
        if not s or s.get('total_asset') is None:
            continue
        rows.append({'date': d, 'total_asset': float(s['total_asset']),
                     'market_value': float(s.get('market_value') or 0),
                     'cash': float(s.get('cash') or 0),
                     'float_profit': s.get('float_profit'),
                     'position_count': s.get('position_count'),
                     'partial': False})

    snap, _ = snapshot()
    if snap and snap.get('total_asset') is not None and not snap.get('stale'):
        d = str(snap.get('date') or '')
        if d and (not rows or rows[-1]['date'] != d):
            rows.append({'date': d, 'total_asset': float(snap['total_asset']),
                         'market_value': float(snap.get('market_value') or 0),
                         'cash': float(snap.get('cash') or 0),
                         'float_profit': snap.get('float_profit'),
                         'position_count': snap.get('position_count'),
                         'partial': bool(snap.get('partial'))})

    base = rows[0]['total_asset'] if rows else 0.0
    cum = 0.0
    for i, r in enumerate(rows):
        prev = rows[i - 1]['total_asset'] if i else None
        tf = trans.get(r['date'], 0.0)
        if prev and prev > 0:
            pnl = r['total_asset'] - prev - tf
            r['day_profit'] = round(pnl, 2)
            r['day_rate'] = round(pnl / prev, 8)
        else:
            r['day_profit'] = None
            r['day_rate'] = None
        cum = r['total_asset'] - base - sum(v for k, v in trans.items() if k <= r['date'])
        r['cum_profit'] = round(cum, 2)
        r['cum_rate'] = round(cum / base, 8) if base > 0 else None
    return rows


def daily(force=False):
    snap, err = snapshot(force=force)
    rows = series()
    return {'ok': bool(rows), 'msg': err, 'rows': rows,
            'date': snap.get('date') if snap else None,
            'stale': bool((snap or {}).get('stale')),
            'partial': bool((snap or {}).get('partial'))}


def monthly():
    """按自然月汇总（月收益、月收益率、涨跌天数、最好/最差日）。"""
    rows = [r for r in series() if r.get('day_profit') is not None]
    out = {}
    for r in rows:
        m = r['date'][:7]
        b = out.setdefault(m, {'month': m, 'profit': 0.0, 'days': 0,
                               'up': 0, 'down': 0, 'best': None, 'worst': None,
                               'open_asset': None, 'close_asset': None})
        b['profit'] += r['day_profit']
        b['days'] += 1
        if r['day_profit'] > 0:
            b['up'] += 1
        elif r['day_profit'] < 0:
            b['down'] += 1
        if b['best'] is None or r['day_profit'] > b['best']['profit']:
            b['best'] = {'date': r['date'], 'profit': r['day_profit']}
        if b['worst'] is None or r['day_profit'] < b['worst']['profit']:
            b['worst'] = {'date': r['date'], 'profit': r['day_profit']}
        b['close_asset'] = r['total_asset']
    # 月初资产 = 上一个月末；第一个月用序列首日
    months = sorted(out)
    for i, m in enumerate(months):
        b = out[m]
        if i == 0:
            b['open_asset'] = b['close_asset'] - b['profit']
        else:
            b['open_asset'] = out[months[i - 1]]['close_asset']
        b['profit'] = round(b['profit'], 2)
        b['rate'] = (round(b['profit'] / b['open_asset'], 8)
                     if b['open_asset'] and b['open_asset'] > 0 else None)
    return [out[m] for m in months]


def yearly():
    """按年汇总（收益 = 年内每月之和；收益率按年初资产）。"""
    months = monthly()
    out = {}
    for b in months:
        y = b['month'][:4]
        a = out.setdefault(y, {'year': y, 'profit': 0.0, 'months': 0,
                               'up': 0, 'down': 0, 'best': None, 'worst': None,
                               'open_asset': None, 'close_asset': None})
        a['profit'] += b['profit']
        a['months'] += 1
        a['up'] += b['up']
        a['down'] += b['down']
        if b['best'] and (a['best'] is None or b['best']['profit'] > a['best']['profit']):
            a['best'] = b['best']
        if b['worst'] and (a['worst'] is None or b['worst']['profit'] < a['worst']['profit']):
            a['worst'] = b['worst']
        a['close_asset'] = b['close_asset']
    years = sorted(out)
    for i, y in enumerate(years):
        a = out[y]
        a['open_asset'] = (out[years[i - 1]]['close_asset'] if i else
                           (a['close_asset'] - a['profit']))
        a['profit'] = round(a['profit'], 2)
        a['rate'] = (round(a['profit'] / a['open_asset'], 8)
                     if a['open_asset'] and a['open_asset'] > 0 else None)
    return [out[y] for y in years]


def trend(unit='ALL', mode='asset'):
    """曲线点。unit: W/M/Y/P1Y/ALL；mode: asset（总资产）/ profit（当日盈亏）/ cum（累计收益）。"""
    rows = series()
    if mode not in ('asset', 'profit', 'cum'):
        mode = 'asset'
    today = _today()
    if unit == 'W':
        cut = time.strftime('%Y-%m-%d', time.localtime(time.time() - 7 * 86400))
        rows = [r for r in rows if r['date'] >= cut]
    elif unit == 'M':
        rows = [r for r in rows if r['date'][:7] == today[:7]]
    elif unit == 'Y':
        rows = [r for r in rows if r['date'][:4] == today[:4]]
    elif unit == 'P1Y':
        cut = time.strftime('%Y-%m-%d', time.localtime(time.time() - 365 * 86400))
        rows = [r for r in rows if r['date'] >= cut]
    pts = []
    for r in rows:
        v = {'asset': r['total_asset'], 'profit': r.get('day_profit'),
             'cum': r.get('cum_profit')}[mode]
        if v is None:
            continue
        pts.append({'d': r['date'], 'v': v,
                    'cum': r.get('cum_profit'), 'day': r.get('day_profit')})
    return {'ok': bool(pts), 'unit': unit, 'mode': mode, 'points': pts,
            'cached': True, 'rows': len(rows), 'total_rows': len(series())}


def current():
    """当前快照（给账号页 / 卡片用）。"""
    snap, err = snapshot()
    rows = series()
    last = rows[-1] if rows else None
    prev = rows[-2] if len(rows) > 1 else None
    out = {
        'ok': bool(snap),
        'msg': err,
        'date': (snap or {}).get('date'),
        'stale': bool((snap or {}).get('stale')),
        'partial': bool((snap or {}).get('partial')),
        'account_id': (snap or {}).get('account_id'),
        'total_asset': (snap or {}).get('total_asset'),
        'market_value': (snap or {}).get('market_value'),
        'cash': (snap or {}).get('cash'),
        'frozen': (snap or {}).get('frozen'),
        'float_profit': (snap or {}).get('float_profit'),
        'float_profit_pct': (snap or {}).get('float_profit_pct'),
        'position_count': (snap or {}).get('position_count'),
        'positions': (snap or {}).get('positions') or [],
        'snap_days': len(rows),
    }
    if last:
        out['day_profit'] = last.get('day_profit')
        out['day_rate'] = last.get('day_rate')
        out['cum_profit'] = last.get('cum_profit')
        out['cum_rate'] = last.get('cum_rate')
        out['since'] = rows[0]['date']
        out['base_asset'] = rows[0]['total_asset']
        out['prev_asset'] = prev['total_asset'] if prev else None
        out['prev_date'] = prev['date'] if prev else None
    return out


def status():
    files = _files()
    today_snap = _read_json(os.path.join(_DIR, _today() + '.json')) or {}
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
        'today_cached': _settled(today_snap),
        'partial': bool(today_snap.get('partial')),
        'bytes': size,
        'transfers': len(_transfers()),
        'stale': bool(today_snap.get('stale')),
    }


if __name__ == '__main__':
    import sys
    cmd = sys.argv[1] if len(sys.argv) > 1 else 'status'
    if cmd == 'status':
        print(json.dumps(status(), ensure_ascii=False, indent=1))
    elif cmd == 'daily':
        print(json.dumps(daily(), ensure_ascii=False, indent=1)[:4000])
    elif cmd == 'current':
        print(json.dumps(current(), ensure_ascii=False, indent=1)[:4000])
    elif cmd == 'monthly':
        print(json.dumps(monthly(), ensure_ascii=False, indent=1)[:4000])
