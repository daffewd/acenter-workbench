# -*- coding: utf-8 -*-
"""东方财富「自选股」HTTP 接口（走客户端门户账号的 .eastmoney.com 登录态）。

为什么有这条路
--------------
客户端里没有「自选」界面，但自选是挂在**东方财富通行证账号**下的，网页版
`quote.eastmoney.com/zixuan/` 能读。它的数据接口在 `build/index.js` 里，逆向出来是：

  base = https://myfavor.eastmoney.com/v4/ + ("webouter/" | "anonymwebouter/")
        已登录走 webouter，未登录走 anonymwebouter（后者要 bid，本模块不用）
  GET ggdefstkindexinfos?appkey=<APPKEY>&cb=?   -> data.ginfolist[]
       分组：{"gid":"6","gname":"自选股","ver":923,"fromclient":"ios",...}
  GET gstkinfos?appkey=<APPKEY>&cb=?&g=<gid>    -> data.stkinfolist[]
       某分组的股票：{"security":"1$600519","price":...,"updatetime":...}
       security 是「市场$代码」，市场 1=沪 0=深（港股组是 116$00700 这类）

鉴权
----
跟收益分析（`.18.cn`）是**两套 cookie**，别混：
  - `.18.cn`        证券交易域（收益分析 / 交易页）
  - `.eastmoney.com` 门户账号域（自选 / 股吧 / 我的）← 本模块用这个
都从客户端 CEF 的 cookie 库里解（DPAPI + AES-GCM，逻辑复用 `em_web.cookie_jar`）。
登录态判定：GET state.html?client=web 返回 `var myfavor_sh = true;`。

只读：这里只有查询，不含增删改自选。
"""

import json
import os
import re
import shutil
import sqlite3
import tempfile
import threading
import time

from core import em_web

APPKEY = 'e9166c7e9cdfad3aa3fd7d93b757e9b1'
BASE = 'https://myfavor.eastmoney.com/v4/'
COOKIE_SUFFIX = '.eastmoney.com'
TTL = 120.0

# 客户端本地自选库（与收益分析用的 CEF cookie 同一个安装目录）
EM_CLIENT_DIR = em_web.EM_CLIENT_DIR

UA = ('Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 '
      '(KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36')

_cache = {}
_lock = threading.Lock()


# ─────────────────────────────────────────────
# HTTP / JSONP
# ─────────────────────────────────────────────

def _session(jar):
    import requests
    s = requests.Session()
    s.trust_env = False          # 本机必须绕代理（白名单会挡 eastmoney 域名）
    s.headers.update({
        'User-Agent': UA,
        'Referer': 'https://quote.eastmoney.com/zixuan/',
    })
    s.cookies.update(jar)
    return s


def _jsonp(text):
    """`cb1({...});` -> dict。解析不出返回 None。"""
    m = re.search(r'^[^(]*\((.*)\)\s*;?\s*$', (text or '').strip(), re.S)
    if not m:
        return None
    try:
        return json.loads(m.group(1))
    except Exception:
        return None


def api_get(path, params=None, timeout=15):
    """打一发 myfavor 接口。返回 (ok, data_or_msg)。"""
    jar = em_web.cookie_jar(host_suffix=COOKIE_SUFFIX)
    if not jar.get('ut'):
        return False, ('没读到 .eastmoney.com 的登录 cookie——'
                       '东财客户端要处于登录状态，且本进程与客户端同一 Windows 用户')
    p = {'appkey': APPKEY, 'cb': 'cb1'}
    p.update(params or {})
    try:
        r = _session(jar).get(BASE + path, params=p, timeout=timeout)
    except Exception as e:
        return False, '%s: %s' % (type(e).__name__, e)
    d = _jsonp(r.text)
    if d is None:
        return False, '响应不是 JSONP（HTTP %d，前 120 字：%s）' % (
            r.status_code, (r.text or '')[:120].replace('\n', ' '))
    if d.get('state') != 0:
        return False, d.get('message') or ('state=%s' % d.get('state'))
    return True, d.get('data') or {}


def _cached(key, fn, use_cache=True):
    now = time.time()
    if use_cache:
        hit = _cache.get(key)
        if hit and now - hit[0] < TTL:
            return hit[1]
    val = fn()
    _cache[key] = (time.time(), val)
    return val


# ─────────────────────────────────────────────
# 业务
# ─────────────────────────────────────────────

def _market_of(code):
    """按代码规则推市场。别指望接口给：security 里没有市场位。

    实测格式是 `601138$23906059421275`（代码 + '$' + 内部 stockid），
    港股 `02589$...`、美股 `NVDA$...`、期货 `lh2603$...`。
    """
    c = (code or '').upper()
    if not c:
        return ''
    if c.isalpha():
        return 'US'
    if c.isdigit():
        if len(c) == 5:
            return 'HK'
        if len(c) == 6:
            if c[0] in ('6', '5', '9'):
                return 'SH'          # 60/68 股票、51x/58x ETF、900 B股
            if c[0] in ('0', '1', '2', '3'):
                return 'SZ'          # 00/30 股票、15x/16x 基金
            if c[0] in ('4', '8'):
                return 'BJ'
        return ''
    return ''                        # lh2603 这类期货/期权，不进行情链路


_MK = {'1': 'SH', '0': 'SZ', '116': 'HK', '105': 'US', '106': 'US', '107': 'US'}


def _split_security(sec):
    """把 security 拆成 (code, market)。接口有两种返回，都要能吃：

        1$601288$11601376473019   三段：市场$代码$内部id（银行组实测）
        601138$23906059421275     两段：代码$内部id（自选股组实测）
    """
    parts = [p for p in str(sec or '').split('$')]
    if len(parts) >= 3:
        mk, code = parts[0], parts[1]
        return code, _MK.get(mk) or _market_of(code)
    if len(parts) == 2:
        a, b = parts
        if a in _MK and b:
            return b, _MK[a]
        return a, _market_of(a)
    s = str(sec or '')
    return s, _market_of(s)


def groups(use_cache=True):
    """分组列表。返回 (ok, [{gid, gname, ver, fromclient}] | msg)。"""
    def _run():
        ok, data = api_get('webouter/ggdefstkindexinfos')
        if not ok:
            return False, data
        out = []
        for g in (data.get('ginfolist') or []):
            out.append({
                'gid': str(g.get('gid') or ''),
                'gname': g.get('gname') or '',
                'ver': g.get('ver'),
                'from': g.get('fromclient') or '',
            })
        return True, out
    return _cached('groups', _run, use_cache)


def stocks(gid, use_cache=True):
    """某个分组的股票。返回 (ok, [{code, market, secid, security, ...}] | msg)。"""
    def _run():
        ok, data = api_get('webouter/gstkinfos', {'g': str(gid)})
        if not ok:
            return False, data
        out = []
        for x in (data.get('stkinfolist') or []):
            code, market = _split_security(x.get('security'))
            note = x.get('note')
            if not isinstance(note, dict):
                note = {}
            out.append({
                'code': code,
                'market': market,
                # 东财行情接口要的 secid：1.600519 / 0.000001 / 116.00700
                'secid': '%s.%s' % (
                    {'SH': '1', 'SZ': '0', 'HK': '116', 'US': '105'}.get(market, '0'), code),
                'security': x.get('security'),
                'add_price': x.get('price'),
                'add_time': str(x.get('updatetime') or ''),
                'star': bool(x.get('star')),
                'cost': note.get('Price'),
                'qty': note.get('Count'),
            })
        return True, out
    return _cached('stk:%s' % gid, _run, use_cache)


def snapshot(use_cache=True):
    """全部自选：分组 + 每组股票。返回 dict（ok/error/groups/total/asof）。"""
    ok, gs = groups(use_cache=use_cache)
    if not ok:
        return {'ok': False, 'error': gs, 'groups': [], 'total': 0,
                'source': 'eastmoney.myfavor'}
    out, total = [], 0
    for g in gs:
        sok, st = stocks(g['gid'], use_cache=use_cache)
        g2 = dict(g)
        g2['stocks'] = st if sok else []
        g2['count'] = len(g2['stocks'])
        if not sok:
            g2['error'] = st
        total += g2['count']
        out.append(g2)
    return {
        'ok': True,
        'source': 'eastmoney.myfavor',
        'account': em_web.cookie_jar(host_suffix=COOKIE_SUFFIX).get('uname', ''),
        'groups': out,
        'group_count': len(out),
        'total': total,
        'asof': int(time.time()),
        'asof_text': time.strftime('%Y-%m-%d %H:%M:%S'),
    }


def codes(gid=None, use_cache=True):
    """扁平代码列表：['600519.SH', ...]，gid 为空则取「自选股」组（第一个分组）。"""
    snap = snapshot(use_cache=use_cache)
    if not snap.get('ok'):
        return []
    target = gid
    if not target and snap['groups']:
        target = snap['groups'][0]['gid']
    out = []
    for g in snap['groups']:
        if target and g['gid'] != target:
            continue
        for s in g['stocks']:
            if s.get('market') in ('SH', 'SZ'):
                out.append('%s.%s' % (s['code'], s['market']))
    return out


def available():
    """给前端/卡片用的轻量状态（不拉全量股票）。"""
    jar = em_web.cookie_jar(host_suffix=COOKIE_SUFFIX)
    if not jar.get('ut'):
        return {'ok': False, 'state': 'no_login',
                'msg': '没读到东财门户 cookie（客户端未登录或不同用户）'}
    ok, gs = groups()
    if not ok:
        return {'ok': False, 'state': 'api_error', 'msg': gs}
    return {'ok': True, 'state': 'ok', 'account': jar.get('uname', ''),
            'group_count': len(gs), 'groups': [g['gname'] for g in gs]}


# ─────────────────────────────────────────────
# 本机 self_stock.db（客户端同步下来的那份，最快、不依赖网络）
# ─────────────────────────────────────────────

def find_self_stock_db():
    """找客户端 config/User/*/self_stock.db，多个用户目录取 mtime 最新的。"""
    base = os.path.join(EM_CLIENT_DIR, 'config', 'User')
    if not os.path.isdir(base):
        return None
    best, best_m = None, 0.0
    try:
        for uid in os.listdir(base):
            p = os.path.join(base, uid, 'self_stock.db')
            if os.path.isfile(p):
                m = os.path.getmtime(p)
                if m > best_m:
                    best, best_m = p, m
    except OSError:
        return None
    return best


def local_groups():
    """读本地自选库。返回 [{gid, gname, codes:[原样 '1.601138', ...]}]；失败返回 []。"""
    src = find_self_stock_db()
    if not src:
        return []
    tmp = os.path.join(tempfile.gettempdir(), '_em_wl_%d.db' % os.getpid())
    try:
        shutil.copy2(src, tmp)      # 客户端持写锁，先 copy
        con = sqlite3.connect(tmp)
        try:
            rows = con.execute(
                'SELECT group_id, group_name, stock_code_arr FROM selfstock'
            ).fetchall()
        finally:
            con.close()
    except Exception:
        return []
    finally:
        try:
            os.remove(tmp)
        except OSError:
            pass
    out = []
    for gid, gname, codes in rows:
        lst = [c.strip() for c in (codes or '').split(',') if c.strip()]
        out.append({'gid': str(gid or ''), 'gname': gname or '', 'codes': lst})
    out.sort(key=lambda g: len(g['codes']), reverse=True)
    return out


def local_a_codes(gname='自选股'):
    """本地库里某个分组的 A 股代码（6 位）。找不到该组就取最大的组。"""
    gs = local_groups()
    if not gs:
        return []
    target = None
    if gname:
        for g in gs:
            if g['gname'] == gname:
                target = g
                break
    target = target or gs[0]
    out = []
    for c in target['codes']:
        mkt, _, code = c.partition('.')
        if mkt in ('1', '0') and len(code) == 6:
            out.append(code)
    return out


def a_codes(gname='自选股'):
    """东财自选的 A 股代码：先本地库（毫秒级），空了再走官方接口。

    返回 6 位代码列表，可直接喂 `/api/quotes?scope=...` 那条新浪批量链路。
    """
    local = local_a_codes(gname)
    if local:
        return local
    ok, gs = groups()
    if not ok:
        return []
    gid = None
    for g in gs:
        if not gname or g['gname'] == gname:
            gid = g['gid']
            break
    if gid is None and gs:
        gid = gs[0]['gid']
    ok, st = stocks(gid) if gid else (False, '')
    if not ok:
        return []
    return [s['code'] for s in st if s.get('market') in ('SH', 'SZ')]
