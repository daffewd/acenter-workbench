# -*- coding: utf-8 -*-
# Workbench QMT data pump (QMT built-in Python strategy, CPython 3.6 compatible)
# ---------------------------------------------------------------------------
# Purpose
#   Runs INSIDE the QMT full client (XtItClient) so it can read the logged-in
#   trading session WITHOUT the miniQMT (xtquant IPC) permission.
#   Every tick of the timer it writes account / positions / orders / deals
#   to a JSON file that the workbench reads.
#
# Output
#   <REPO>\data\qmt\live.json        (atomic, utf-8)
#   <REPO>\data\qmt\fields.txt       (field names, 1st run)
#
# How to load in QMT
#   Model Trading / Strategy Trading -> New Strategy -> Python -> pick this
#   file -> Run.
#   Keep it running; the window may be minimized.
#
# Notes
#   - File is pure ASCII on purpose: QMT reads strategy files with GBK,
#     non-ASCII comments/strings would be garbled or break parsing.
#   - QMT injects globals: ContextInfo, get_trade_detail_data, print ...
# ---------------------------------------------------------------------------
import os
import json
import time
import traceback

ACCOUNT_ID = '8884808965'
ACCOUNT_TYPE = 'STOCK'
OUT_DIR = r'<REPO>\data\finacal'
OUT_FILE = 'qmt_live.json'
FIELDS_FILE = 'qmt_fields.txt'
HEARTBEAT_SEC = 10

# Fallback field names when dir() on the wrapped object returns nothing.
CAND_ACC = [
    'm_strAccountID', 'm_dBalance', 'm_dAvailable', 'm_dInstrumentValue',
    'm_dTotalAsset', 'm_dPositionProfit', 'm_dCloseProfit', 'm_dFrozenCash',
    'm_dOrderFrozen', 'm_dFetchBalance', 'm_dCashBalance', 'm_dAssureAsset',
    'm_dMarketValue', 'm_dCredit', 'm_dProfit', 'm_dTodayProfit',
    'm_dRealCredit', 'm_strStatus',
]
CAND_POS = [
    'm_strInstrumentID', 'm_strExchangeID', 'm_strInstrumentName', 'm_nVolume',
    'm_nCanUseVolume', 'm_dOpenPrice', 'm_dAvgPrice', 'm_dMarketValue',
    'm_dPositionProfit', 'm_dFloatProfit', 'm_dLastPrice', 'm_dCostPrice',
    'm_nFrozenVolume', 'm_strAccountID',
]
CAND_ORD = [
    'm_strInstrumentID', 'm_strExchangeID', 'm_nOrderVolume', 'm_nTradedVolume',
    'm_dLimitPrice', 'm_nOrderStatus', 'm_strRemark', 'm_nOrderSysID',
    'm_strOrderTime', 'm_dTradedPrice',
]
CAND_DEAL = [
    'm_strInstrumentID', 'm_strExchangeID', 'm_nVolume', 'm_dPrice',
    'm_strTradeTime', 'm_nTradeType', 'm_strTradeID', 'm_dTradeAmount',
]


def _plain(v):
    """Make a QMT field value JSON-safe."""
    if v is None or isinstance(v, (bool, int, float, str)):
        return v
    if isinstance(v, (bytes, bytearray)):
        try:
            return v.decode('gbk', 'replace')
        except Exception:
            return repr(v)
    try:
        return str(v)
    except Exception:
        return None


def _fields(obj, cand):
    """Discover m_* attributes, fall back to the candidate list."""
    names = []
    try:
        names = [n for n in dir(obj) if n.startswith('m_')]
    except Exception:
        names = []
    if not names:
        names = [n for n in cand if hasattr(obj, n)]
    return names


def _dump_one(obj, cand, seen):
    out = {}
    for n in _fields(obj, cand):
        try:
            v = getattr(obj, n)
        except Exception:
            continue
        if callable(v):
            continue
        out[n] = _plain(v)
        seen.add(n)
    return out


def _query(kind, cand, seen):
    """kind in ACCOUNT / POSITION / ORDER / DEAL. Never raises."""
    try:
        rows = get_trade_detail_data(ACCOUNT_ID, ACCOUNT_TYPE, kind)
    except Exception as e:
        return {'error': '%s: %s' % (type(e).__name__, e), 'rows': []}
    try:
        rows = list(rows) if rows else []
    except Exception:
        rows = []
    data = [_dump_one(o, cand, seen) for o in rows]
    return {'count': len(data), 'rows': data}


def _write_atomic(path, text):
    tmp = path + '.tmp'
    f = open(tmp, 'wb')
    try:
        f.write(text.encode('utf-8'))
    finally:
        f.close()
    try:
        os.replace(tmp, path)
    except Exception:
        try:
            os.remove(path)
        except Exception:
            pass
        os.rename(tmp, path)


def pump(ContextInfo=None, tag='timer'):
    """Collect everything and write live.json. Returns the payload dict."""
    t0 = time.time()
    if not os.path.isdir(OUT_DIR):
        try:
            os.makedirs(OUT_DIR)
        except Exception:
            pass

    seen = set()
    payload = {
        'ok': True,
        'source': 'qmt_builtin_strategy',
        'tag': tag,
        'account_id': ACCOUNT_ID,
        'account_type': ACCOUNT_TYPE,
        'ts': int(t0),
        'time': time.strftime('%Y-%m-%d %H:%M:%S', time.localtime(t0)),
        'positions': _query('POSITION', CAND_POS, seen),
        'account': _query('ACCOUNT', CAND_ACC, seen),
    }

    # Orders / deals are best-effort: a stale client build may reject the kind.
    try:
        payload['orders'] = _query('ORDER', CAND_ORD, seen)
    except Exception as e:
        payload['orders'] = {'error': str(e), 'rows': []}
    try:
        payload['deals'] = _query('DEAL', CAND_DEAL, seen)
    except Exception as e:
        payload['deals'] = {'error': str(e), 'rows': []}

    # Convenience aliases so the workbench does not re-guess field names.
    acc = (payload['account'].get('rows') or [{}])[0]
    payload['summary'] = {
        'total_asset': _pick(acc, ['m_dBalance', 'm_dTotalAsset', 'm_dBalanceAsset']),
        'cash': _pick(acc, ['m_dAvailable', 'm_dCashBalance', 'm_dFetchBalance']),
        'market_value': _pick(acc, ['m_dInstrumentValue', 'm_dMarketValue']),
        'position_profit': _pick(acc, ['m_dPositionProfit', 'm_dFloatProfit']),
        'frozen': _pick(acc, ['m_dFrozenCash', 'm_dOrderFrozen']),
    }
    payload['elapsed_ms'] = int((time.time() - t0) * 1000)

    try:
        _write_atomic(os.path.join(OUT_DIR, OUT_FILE), json.dumps(payload, ensure_ascii=True, indent=1))
    except Exception:
        payload['write_error'] = traceback.format_exc()

    # One-shot field inventory, written once per run for diagnostics.
    try:
        fp = os.path.join(OUT_DIR, FIELDS_FILE)
        if not os.path.isfile(fp):
            _write_atomic(fp, 'discovered fields (%s)\n%s\n' % (
                time.strftime('%Y-%m-%d %H:%M:%S'), '\n'.join(sorted(seen))))
    except Exception:
        pass

    print('[wb_qmt_pump] %s acc=%d pos=%d ord=%d deal=%d %dms' % (
        tag,
        payload['account'].get('count', 0),
        payload['positions'].get('count', 0),
        payload['orders'].get('count', 0),
        payload['deals'].get('count', 0),
        payload['elapsed_ms'],
    ))
    return payload


def _pick(d, keys):
    for k in keys:
        v = d.get(k)
        if isinstance(v, (int, float)):
            return float(v)
    return None


# ---------------------------------------------------------------------------
# Order bridge: file in -> real order -> file out
#
#   in : data/finacal/qmt_order_req.json   external request, written by finacal
#   out: data/finacal/qmt_order_ack.json   one ack per id, accumulated
#
# Request shape (single dict or a list of them):
#   {"id":"20261030-001","symbol":"513330.SH","side":"buy",
#    "price":0.312,"qty":100,"price_type":"fix"}
#
# Why a file and not a socket: the builtin strategy runs inside the client
# process, cannot listen on a port, and cannot be reached from outside.
# Live trading requires run-mode = live AND the account ticked in settings.
# ---------------------------------------------------------------------------
ORDER_REQ = 'qmt_order_req.json'
ORDER_ACK = 'qmt_order_ack.json'
_ORDER_SEEN = set()


def _load_json(name, default):
    p = os.path.join(OUT_DIR, name)
    try:
        f = open(p, 'r')
        try:
            return json.load(f)
        finally:
            f.close()
    except Exception:
        return default


def _order_acks():
    d = _load_json(ORDER_ACK, {})
    return d if isinstance(d, dict) else {}


def _apply_order(req, ContextInfo):
    """Place one order. Returns (ok, detail)."""
    sym = str(req.get('symbol') or '').strip().upper()
    side = str(req.get('side') or 'buy').strip().lower()
    try:
        qty = int(req.get('qty') or 0)
    except Exception:
        qty = 0
    try:
        price = float(req.get('price') or 0)
    except Exception:
        price = 0.0
    ptype = str(req.get('price_type') or 'fix').lower()

    if not sym or '.' not in sym:
        return False, 'symbol must look like 513330.SH'
    if qty <= 0:
        return False, 'qty must be > 0 (shares, not lots)'
    if price <= 0:
        return False, 'price must be > 0'
    if side not in ('buy', 'sell'):
        return False, 'side must be buy/sell'

    signed = qty if side == 'buy' else -qty
    try:
        order_shares(sym, signed, ptype, price, ContextInfo, ACCOUNT_ID)
    except NameError:
        return False, 'order_shares not available in this client build'
    except Exception as e:
        return False, '%s: %s' % (type(e).__name__, e)
    return True, 'sent %s %s %d @ %.3f' % (side, sym, qty, price)


def _expired(req):
    """A stale request must never fire. Default TTL 300s when not given."""
    try:
        exp = float(req.get('expire_ts') or 0)
    except Exception:
        exp = 0
    if not exp:
        exp = time.time() + 300
    return time.time() > exp


def bridge(ContextInfo=None):
    """Poll the request file and execute new orders. Runs on its own timer."""
    data = _load_json(ORDER_REQ, None)
    if data is None:
        return 0
    reqs = data if isinstance(data, list) else [data]
    acks = _order_acks()
    done = 0
    for req in reqs:
        if not isinstance(req, dict):
            continue
        rid = str(req.get('id') or '')
        if not rid or rid in _ORDER_SEEN or rid in acks:
            continue
        if _expired(req):
            ok, detail = False, 'expired before execution'
        else:
            try:
                ok, detail = _apply_order(req, ContextInfo)
            except Exception:
                ok, detail = False, traceback.format_exc()
        acks[rid] = {
            'id': rid, 'ok': bool(ok), 'detail': detail,
            'ts': int(time.time()),
            'time': time.strftime('%Y-%m-%d %H:%M:%S'),
            'req': req,
        }
        _ORDER_SEEN.add(rid)
        done += 1
        print('[wb_qmt_bridge] %s -> %s (%s)' % (rid, 'OK' if ok else 'FAIL', detail))
    if done:
        try:
            _write_atomic(os.path.join(OUT_DIR, ORDER_ACK),
                          json.dumps(acks, ensure_ascii=True, indent=1, sort_keys=True))
        except Exception:
            print('[wb_qmt_bridge] ack write failed: %s' % traceback.format_exc())
    return done


# ---------------------------------------------------------------------------
# QMT entry points
# ---------------------------------------------------------------------------
def init(ContextInfo):
    try:
        ContextInfo.set_account(ACCOUNT_ID)
    except Exception:
        pass
    # Immediate first dump (account may not be ready yet; the timer retries).
    try:
        pump(ContextInfo, 'init')
    except Exception:
        print('[wb_qmt_pump] init dump failed: %s' % traceback.format_exc())
    # Order bridge after the client session is up.
    try:
        ContextInfo.run_time('bridge', '5nSecond', '2020-01-01 09:00:00')
        print('[wb_qmt_bridge] timer scheduled: 5nSecond')
    except Exception as e:
        print('[wb_qmt_bridge] run_time failed: %s' % e)
    # Timer: QMT built-in scheduler, interval string like "10nSecond".
    for spec in ('%dnSecond' % HEARTBEAT_SEC, '%dnMin' % 1):
        try:
            ContextInfo.run_time('pump', spec, '2020-01-01 09:00:00')
            print('[wb_qmt_pump] timer scheduled: %s' % spec)
            break
        except Exception as e:
            print('[wb_qmt_pump] run_time(%s) failed: %s' % (spec, e))


def handlebar(ContextInfo):
    # Fallback path: also dump on every bar in case the timer is unsupported.
    try:
        pump(ContextInfo, 'bar')
    except Exception:
        print('[wb_qmt_pump] bar dump failed: %s' % traceback.format_exc())
