# -*- coding: utf-8 -*-
"""东方财富证券「收益分析」HTTP 接口（替代 OCR 读屏抓取）。

为什么有这条路
--------------
客户端里那块「收益分析」不是原生控件，而是内嵌 web 页（`CefWebCore.dll`），
真实地址是 `https://jywgmix.18.cn/AccountAnalyze/Page/BasicAsset`（东方财富
证券网上交易），页面上的数字全部由下面这些 JSON 接口渲染出来：

  GET /AccountAnalyze/Api/getProfitInfo?unit=ALL
      累计收益：profitTotal / profitRateTotal / startDate（起算日）
  GET /AccountAnalyze/Api/getProfitSectionStatList?unit=M&indexKey=YYYYMM&profitType=1
      月视图：profitTotal（当月总收益）+ statList[]（逐日 profit）——收益日历
  GET /AccountAnalyze/Api/getProfitSectionStatList?unit=Y&indexKey=YYYY&profitType=1
      年视图：profitTotal（全年）+ statList[]（逐月 profit）
  GET /AccountAnalyze/Api/getSecProfitSectionStatList
      ?unit=M&indexKey=YYYYMMDD&profitType=1&orderFlag=2&pageNo=1&pageSize=50
      &totalNumFlag=1&cashProfitFlag=1&calFlag=
      某一天的收益贡献：secProfitDays[]（每只标的 profit / profitRate / 行业）
  GET /AccountAnalyze/Api/GetATradeDate?dateFrom=&dateTo=   交易日历（常超时，可选）

所以完全不用截图 OCR，直接请求就能拿结构化数据。

鉴权怎么来的
------------
登录态就是客户端 CEF 的 cookie（域 `.jywgmix.18.cn`）：
  <客户端>/NewCefEngine/EMWeb/Cache/Network/Cookies   ← SQLite
  <客户端>/NewCefEngine/EMWeb/Cache/LocalPrefs.json   ← os_crypt.encrypted_key
cookie 值是 `v10` + 12B nonce + AES-256-GCM 密文；AES key 被 DPAPI 加密存在
LocalPrefs.json 里。因此两个前提缺一不可：
  1. 东财客户端已登录（cookie 才有内容）
  2. 本进程与客户端跑在同一个 Windows 用户下（DPAPI 才能解）

注意：cookie 里还带设备指纹（Yjxx：MAC/CPU/内网 IP），服务端会校验，
所以必须原样带上全部 `.jywgmix.18.cn` 的 cookie，少一个就 302 到登录页。

只读：这里全部是 GET 查询接口，不含委托/撤单/转账。
"""

import base64
import ctypes
import json
import os
import shutil
import sqlite3
import tempfile
import threading
import time
import urllib.parse
from ctypes import wintypes

# 客户端安装目录（em_client：D:\program\dongfangcaifu\mainfree.exe）
EM_CLIENT_DIR = os.environ.get('EM_CLIENT_DIR', r'D:\program\dongfangcaifu')
CEF_CACHE = os.path.join(EM_CLIENT_DIR, 'NewCefEngine', 'EMWeb', 'Cache')
COOKIE_DB = os.path.join(CEF_CACHE, 'Network', 'Cookies')
LOCAL_PREFS = os.path.join(CEF_CACHE, 'LocalPrefs.json')

BASE = 'https://jywgmix.18.cn'
# 门户账号域（自选/我的）的登录态探针地址。注意是 /v4/state.html，**不带** webouter/
# （JS 里 s+="webouter/" 之后才拼业务接口，state.html 在拼接之前就用）
PORTAL_STATE = 'https://myfavor.eastmoney.com/v4/state.html?client=web'
COOKIE_HOST_SUFFIX = '.18.cn'
COOKIE_TTL = 30.0        # cookie 解密结果缓存（客户端会刷 session，别缓存太久）
DATA_TTL = 60.0          # 业务数据缓存（页面里点来点去别重复打接口）

_lock = threading.Lock()
# 按域后缀分别缓存：.18.cn 是证券交易（收益分析），.eastmoney.com 是门户账号（自选/股吧）
_ck_cache = {}
_data_cache = {}


# ─────────────────────────────────────────────
# cookie 解密（DPAPI + AES-GCM）
# ─────────────────────────────────────────────

class _BLOB(ctypes.Structure):
    _fields_ = [('cbData', wintypes.DWORD), ('pbData', ctypes.POINTER(ctypes.c_char))]


def _dpapi_unprotect(data):
    """CryptUnprotectData：同一 Windows 用户下才能解。"""
    buf = ctypes.create_string_buffer(data, len(data))
    pin = _BLOB(len(data), ctypes.cast(buf, ctypes.POINTER(ctypes.c_char)))
    pout = _BLOB()
    if not ctypes.windll.crypt32.CryptUnprotectData(
            ctypes.byref(pin), None, None, None, None, 0, ctypes.byref(pout)):
        raise OSError('DPAPI 解密失败（Windows 错误 %d）—— 多半不是同一个用户跑的进程'
                      % ctypes.GetLastError())
    try:
        return ctypes.string_at(pout.pbData, pout.cbData)
    finally:
        ctypes.windll.kernel32.LocalFree(pout.pbData)


def _master_key():
    from cryptography.hazmat.primitives.ciphers.aead import AESGCM  # noqa: F401  (可用性探测)
    with open(LOCAL_PREFS, 'r', encoding='utf-8') as f:
        enc = base64.b64decode(json.load(f)['os_crypt']['encrypted_key'])
    if enc[:5] != b'DPAPI':
        raise ValueError('LocalPrefs.json 里的 key 不是 DPAPI 格式（前 5 字节 %r）' % enc[:5])
    return _dpapi_unprotect(enc[5:])


def cookie_jar(force=False, host_suffix=COOKIE_HOST_SUFFIX):
    """读出 CEF cookie 里某个域后缀的全套 cookie（解密后）。

    默认 `.18.cn`（证券交易/收益分析）；`.eastmoney.com` 是门户账号域，
    自选股（myfavor）用的就是它。客户端没登录时返回 {}（不抛异常）。
    """
    now = time.time()
    cache = _ck_cache.get(host_suffix)
    if not force and cache and cache['data'] is not None and now - cache['ts'] < COOKIE_TTL:
        return cache['data']
    with _lock:
        cache = _ck_cache.get(host_suffix)
        if not force and cache and cache['data'] is not None and time.time() - cache['ts'] < COOKIE_TTL:
            return cache['data']
        jar = {}
        if not os.path.exists(COOKIE_DB):
            _ck_cache[host_suffix] = {'ts': time.time(), 'data': jar}
            return jar
        # 客户端在跑时会持锁，复制一份再读
        tmp = os.path.join(tempfile.gettempdir(), '_em_ck_%d.db' % os.getpid())
        try:
            shutil.copy2(COOKIE_DB, tmp)
            from cryptography.hazmat.primitives.ciphers.aead import AESGCM
            aes = AESGCM(_master_key())
            conn = sqlite3.connect(tmp)
            try:
                rows = conn.execute(
                    "select name, encrypted_value, value from cookies where host_key like ?",
                    ('%' + host_suffix,)).fetchall()
            finally:
                conn.close()
            for name, enc, plain in rows:
                raw = bytes(enc or b'')
                if not raw:
                    jar[name] = (plain or b'').decode('utf-8', 'replace')
                    continue
                try:
                    if raw[:3] in (b'v10', b'v11'):
                        jar[name] = aes.decrypt(raw[3:15], raw[15:], None).decode('utf-8', 'replace')
                    else:
                        jar[name] = raw.decode('utf-8', 'replace')
                except Exception:
                    continue
        except Exception:
            jar = {}
        finally:
            try:
                os.remove(tmp)
            except OSError:
                pass
        _ck_cache[host_suffix] = {'ts': time.time(), 'data': jar}
        return jar


# ─────────────────────────────────────────────
# HTTP
# ─────────────────────────────────────────────

def _session():
    import requests
    s = requests.Session()
    s.trust_env = False          # 本机必须绕代理（白名单会挡 eastmoney 域名）
    return s


def api_get(path, params=None, timeout=20):
    """打一发 jywgmix 的 JSON 接口。返回 (ok, data_or_msg)。

    cookie 显式放进 header（requests 的 jar 只认会话内自己 set 的，
    我们从 CEF 库里读出来的必须手动带）。缺一个设备指纹 cookie 就会 302。
    """
    jar = cookie_jar()
    if not jar.get('jyweb_session'):
        return False, '东财客户端未登录（cookie 里没有 jyweb_session）'
    headers = {
        'User-Agent': jar.get('UserAgent') or 'eastmoneypc_main_12.1.0.12110',
        'Referer': BASE + '/AccountAnalyze/Page/BasicAsset?color=w',
        'X-Requested-With': 'XMLHttpRequest',
        'Accept': 'application/json, text/javascript, */*; q=0.01',
        'Cookie': '; '.join('%s=%s' % (k, urllib.parse.quote(v, safe=''))
                            for k, v in jar.items() if v),
    }
    try:
        r = _session().get(BASE + path, params=params, headers=headers, timeout=timeout)
    except Exception as e:
        return False, '请求失败：%s' % e
    if r.status_code != 200:
        return False, 'HTTP %s' % r.status_code
    try:
        j = r.json()
    except Exception:
        return False, '返回不是 JSON（登录态失效，可能被重定向到登录页）'
    if j.get('Status') != 0:
        return False, j.get('Message') or ('接口返回 Status=%s' % j.get('Status'))
    return True, j.get('Data')


def _cached(key, ttl, fn, use_cache=True):
    if use_cache:
        hit = _data_cache.get(key)
        if hit and time.time() - hit[0] < ttl:
            return hit[1]
    val = fn()
    _data_cache[key] = (time.time(), val)
    return val


# ─────────────────────────────────────────────
# 业务封装
# ─────────────────────────────────────────────

def profit_total(use_cache=True):
    """累计收益（起算日至今）。"""
    def _f():
        ok, data = api_get('/AccountAnalyze/Api/getProfitInfo', {'unit': 'ALL'})
        if not ok:
            return {'ok': False, 'msg': data}
        row = (data or [{}])[0] if isinstance(data, list) and data else (data or {})
        return {
            'ok': True,
            'profit_total': _num(row.get('profitTotal')),
            'profit_rate_total': _num(row.get('profitRateTotal')),
            'hk_profit': _num(row.get('hkProfit')),
            'start_date': row.get('startDate') or '',
            'biz_date': row.get('bizDate') or '',
            'update_time': row.get('updateTime') or '',
        }
    return _cached('profit_total', DATA_TTL, _f, use_cache)


def profit_month(year=None, month=None, use_cache=True):
    """某月的收益日历（逐日）+ 当月总收益。indexKey=YYYYMM。"""
    today = time.localtime()
    y = int(year or today.tm_year)
    m = int(month or today.tm_mon)
    index_key = '%04d%02d' % (y, m)

    def _f():
        ok, data = api_get(
            '/AccountAnalyze/Api/getProfitSectionStatList',
            {'unit': 'M', 'indexKey': index_key, 'profitType': '1'})
        if not ok:
            return {'ok': False, 'msg': data, 'index_key': index_key}
        row = (data or [{}])[0] if isinstance(data, list) and data else (data or {})
        days = []
        for it in (row.get('statList') or []):
            d = str(it.get('bizDate') or '')
            if len(d) == 8:
                days.append({'date': '%s-%s-%s' % (d[:4], d[4:6], d[6:]),
                             'day': int(d[6:]), 'profit': _num(it.get('profit'))})
        days.sort(key=lambda x: x['date'])
        return {
            'ok': True, 'index_key': index_key, 'year': y, 'month': m,
            'profit_total': _num(row.get('profitTotal')),
            'profit_rate_total': _num(row.get('profitRateTotal')),
            'days': days,
        }
    return _cached('month:%s' % index_key, DATA_TTL, _f, use_cache)


def profit_year(year=None, use_cache=True):
    """某年的月度收益 + 全年总收益。indexKey=YYYY。"""
    y = int(year or time.localtime().tm_year)

    def _f():
        ok, data = api_get(
            '/AccountAnalyze/Api/getProfitSectionStatList',
            {'unit': 'Y', 'indexKey': str(y), 'profitType': '1'})
        if not ok:
            return {'ok': False, 'msg': data, 'index_key': str(y)}
        row = (data or [{}])[0] if isinstance(data, list) and data else (data or {})
        months = []
        for it in (row.get('statList') or []):
            d = str(it.get('bizDate') or '')
            if len(d) == 6:
                months.append({'month': int(d[4:6]), 'profit': _num(it.get('profit'))})
        months.sort(key=lambda x: x['month'])
        return {'ok': True, 'index_key': str(y), 'year': y,
                'profit_total': _num(row.get('profitTotal')), 'months': months}
    return _cached('year:%d' % y, DATA_TTL, _f, use_cache)


def profit_contrib(date_str, page_size=50):
    """某一天的收益贡献（按标的）。date_str: 'YYYY-MM-DD' 或 'YYYYMMDD'。"""
    d = date_str.replace('-', '')
    if len(d) != 8:
        return {'ok': False, 'msg': '日期格式应为 YYYYMMDD'}

    def _f():
        ok, data = api_get(
            '/AccountAnalyze/Api/getSecProfitSectionStatList',
            {'unit': 'M', 'indexKey': d, 'profitType': '1', 'orderFlag': '2',
             'pageNo': '1', 'pageSize': str(page_size),
             'totalNumFlag': '1', 'cashProfitFlag': '1', 'calFlag': ''})
        if not ok:
            return {'ok': False, 'msg': data, 'date': d}
        row = (data or [{}])[0] if isinstance(data, list) and data else (data or {})
        if str(row.get('dateSupport')) == '0':
            return {'ok': False, 'msg': '该日期客户端也不提供明细（dateSupport=0）',
                    'date': d, 'items': []}
        items = []
        for it in (row.get('secProfitDays') or []):
            items.append({
                'code': it.get('stkCode') or '',
                # stkName 是标的名称（农业银行），publishName 是所属行业（银行Ⅱ）
                'name': it.get('stkName') or '',
                'industry': it.get('publishName') or '',
                'market': it.get('market') or '',
                'profit': _num(it.get('profit')),
                'profit_rate': _num(it.get('profitRate')),
                'hold_flag': str(it.get('holdFlag') or ''),
            })
        return {'ok': True, 'date': d, 'items': items,
                'cash_profit': _num(row.get('cashProfit')),
                'total_num': _num(row.get('totalNum'))}
    return _cached('contrib:%s' % d, DATA_TTL, _f)


def _num(v):
    if v is None or v == '':
        return None
    try:
        return float(v)
    except (TypeError, ValueError):
        return None


def available():
    """可用性自检：cookie 有没有、接口通不通。"""
    jar = cookie_jar(force=True)
    if not jar:
        return False, '读不到客户端 cookie（客户端没装/没启动过？路径 %s）' % COOKIE_DB
    if not jar.get('jyweb_session'):
        return False, '客户端未登录（cookie 里没有 jyweb_session）'
    ok, data = api_get('/AccountAnalyze/Api/getProfitInfo', {'unit': 'ALL'})
    if not ok:
        return False, data
    return True, 'ok'


def probe(live=False):
    """登录态探针：两个域的 cookie 还在不在（掉了是**静默**失效，必须主动探）。

    为什么要它：`.18.cn` 的 cookie 只在客户端打开「收益分析」页时才写，久不访问
    就没了；`em_store` 那边只会退到旧快照并标 stale，不报错。等发现数据不更新时
    往往已经停更几天。这个函数给前端一个显式提示。

    Args:
        live: True 时额外打一发真实接口（多花 1 个请求），确认「cookie 在且能用」。
    """
    ts = int(time.time())
    db_ok = os.path.exists(COOKIE_DB)
    items = []
    specs = (
        (COOKIE_HOST_SUFFIX, '证券交易', 'jyweb_session', '收益分析 / 账户',
         '客户端 → 收益分析页'),
        ('.eastmoney.com', '门户账号', 'ut', '自选股 / 我的',
         '客户端 → 登录东方财富账号'),
    )
    for suffix, label, need, consumer, fix in specs:
        jar = cookie_jar(force=True, host_suffix=suffix) if db_ok else {}
        has = bool(jar.get(need))
        item = {
            'suffix': suffix, 'label': label, 'consumer': consumer,
            'cookie_count': len(jar), 'need': need, 'has_need': has,
            'ok': has, 'fix': fix, 'err': '',
        }
        if not db_ok:
            item['err'] = '找不到 cookie 库：%s' % COOKIE_DB
        elif not jar:
            item['err'] = '该域没有 cookie（客户端没登过 / 久未访问对应页面）'
        elif not has:
            item['err'] = '缺关键 cookie %s' % need
        items.append(item)

    if live:
        for it in items:
            if not it['ok']:
                continue
            try:
                if it['suffix'] == COOKIE_HOST_SUFFIX:
                    ok, d = api_get('/AccountAnalyze/Api/getProfitInfo', {'unit': 'ALL'})
                else:
                    # 门户（.eastmoney.com）的登录态探针：myfavor 会返回 var myfavor_sh = true;
                    s = _session()
                    r = s.get(PORTAL_STATE,
                              cookies=cookie_jar(host_suffix=it['suffix']),
                              headers={'User-Agent': 'Mozilla/5.0 (Windows NT 10.0; Win64; x64)',
                                       'Referer': 'https://quote.eastmoney.com/zixuan/'},
                              timeout=10)
                    ok, d = ('myfavor_sh' in (r.text or '')), (r.text or '')[:80]
                it['live_ok'] = bool(ok)
                if not ok:
                    it['ok'] = False
                    it['err'] = 'cookie 在但接口拒绝：%s' % (d if isinstance(d, str) else '')
            except Exception as e:
                it['live_ok'] = False
                it['ok'] = False
                it['err'] = '%s: %s' % (type(e).__name__, e)

    return {
        'ts': ts,
        'asof': time.strftime('%Y-%m-%d %H:%M:%S', time.localtime(ts)),
        'cookie_db': COOKIE_DB,
        'cookie_db_exists': db_ok,
        'live': bool(live),
        'ok': all(i['ok'] for i in items),
        'items': items,
    }


def snapshot(month=None, year=None):
    """账号页/收益页要的一整包：累计 + 本月日历 + 当日贡献。

    month='YYYY-MM' 可指定月份，缺省取本月。当日贡献只在看本月时附上。
    """
    y = m = None
    if month and len(month) >= 7:
        try:
            y, m = int(month[:4]), int(month[5:7])
        except ValueError:
            y = m = None
    tot = profit_total()
    cal = profit_month(y, m)
    today = time.strftime('%Y-%m-%d')
    cur_month = time.strftime('%Y-%m')
    is_current = cal.get('index_key') == cur_month.replace('-', '')
    today_profit = None
    if cal.get('ok'):
        for d in cal.get('days') or []:
            if d['date'] == today:
                today_profit = d['profit']
    contrib = profit_contrib(today) if is_current else {'ok': False, 'msg': '非本月不取当日贡献'}
    ok = bool(tot.get('ok') and cal.get('ok'))
    return {
        'ok': ok,
        'source': 'api',
        # 失败原因往外透一层：不掉的话上层只能显示「接口不可用」，
        # 看不出到底是没登录、超时还是网络问题。
        'msg': '' if ok else (tot.get('msg') or cal.get('msg') or '接口不可用'),
        'total': tot,
        'month': cal,
        'today_profit': today_profit,
        'contrib': contrib,
        'asof': time.time(),
    }


# ─────────────────────────────────────────────
# 区间曲线 / 月度年度 / 交易画像
# ─────────────────────────────────────────────

# getTrendChartData 的 unit 取值（来自收益分析页 #navIncomeShowTimeZone）
UNITS = [('W', '本周'), ('M', '本月'), ('Y', '今年'), ('P1Y', '近一年'), ('ALL', '至今')]
UNIT_MAP = dict(UNITS)

# 收益率曲线的对比基准（页面 #navIncomeShowIndex 里的固定 9 个）
BENCHMARKS = [
    ('000001.SH', '上证指数'), ('399001.SZ', '深证指数'), ('399006.SZ', '创业板指'),
    ('000300.SH', '沪深300'), ('HKI|HSI', '恒生指数'), ('000016.SH', '上证50'),
    ('000905.SH', '中证500'), ('000852.SH', '中证1000'), ('000985.SH', '中证全指'),
]
BENCH_MAP = dict(BENCHMARKS)
DEFAULT_BENCH = '000300.SH'


def _norm_unit(unit):
    u = (unit or 'ALL').upper()
    return u if u in UNIT_MAP else 'ALL'


def trend(unit='ALL', mode='profit', index_code=None, use_cache=True):
    """区间曲线。unit: W/M/Y/P1Y/ALL；mode: asset|profit|profitrate。

    - mode=asset      → asset（总资产）/ mktval（市值）
    - mode=profit     → profit（本期盈亏额）
    - mode=profitrate → rate（累计收益率）/ period_rate（本期收益率）
                        + bench_rate / bench_period_rate（基准累计/本期）
    全部是小数比率（-0.1195 = -11.95%）。

    粒度：unit=ALL 返回**按月**采样（bizDate=YYYYMM，自起算月起）；
          其余单位返回**按日**（bizDate=YYYYMMDD）。
    注意 indexKey 对 trend 无效（服务端忽略），历史逐日曲线只能拿到
    本周/本月/今年/近一年/至今这 5 个窗口；更早年份用 monthly_series() 月度口径。
    """
    unit = _norm_unit(unit)
    mode = mode if mode in ('asset', 'profit', 'profitrate') else 'profit'
    code = None
    if mode == 'profitrate':
        code = index_code or DEFAULT_BENCH
        if code not in BENCH_MAP:
            code = DEFAULT_BENCH

    def _f():
        params = {'unit': unit, 'mode': mode}
        if code:
            params['indexCode'] = code
        ok, data = api_get('/AccountAnalyze/Api/getTrendChartData', params)
        if not ok:
            return {'ok': False, 'msg': data, 'unit': unit, 'mode': mode,
                    'index_code': code, 'points': []}
        pts = []
        for it in (data or []):
            d = str(it.get('bizDate') or '')
            if len(d) == 6:
                label = '%s-%s' % (d[:4], d[4:6])
            elif len(d) == 8:
                label = '%s-%s-%s' % (d[:4], d[4:6], d[6:])
            else:
                continue
            row = {'d': label}
            if mode == 'asset':
                row['asset'] = _num(it.get('asset'))
                row['mktval'] = _num(it.get('mktval'))
            elif mode == 'profit':
                # profitDay = **本期**盈亏；profit 在 unit=ALL 下是累计值（别用错）
                v = _num(it.get('profitDay'))
                row['profit'] = v if v is not None else _num(it.get('profit'))
                row['cum_profit'] = _num(it.get('profit'))
            else:
                row['rate'] = _num(it.get('profitRate'))
                row['period_rate'] = _num(it.get('profitDayRate'))
                row['bench_rate'] = _num(it.get('indexProfitRate'))
                row['bench_period_rate'] = _num(it.get('indexDayRate'))
            pts.append(row)
        pts.sort(key=lambda x: x['d'])
        # 起算月之前服务端会塞一行全 0/全 null 的占位（资产 0.00），去掉
        keep = ('d', 'cum_profit')
        while pts and all(
                pts[0].get(k) in (None, 0) for k in pts[0] if k not in keep):
            pts.pop(0)
        # 本周/本月里「今天之后的交易日」接口也返回，值全是 null，尾部截掉
        while len(pts) > 1 and all(pts[-1].get(k) is None for k in pts[-1] if k != 'd'):
            pts.pop()
        return {
            'ok': True, 'unit': unit, 'unit_label': UNIT_MAP[unit], 'mode': mode,
            'index_code': code, 'index_name': BENCH_MAP.get(code, ''),
            'granularity': 'month' if unit == 'ALL' else 'day',
            'points': pts,
        }

    return _cached('trend:%s:%s:%s' % (unit, mode, code or ''), DATA_TTL, _f, use_cache)


def monthly_series(use_cache=True):
    """全历史逐月：收益额 + 月收益率 + 基准月收益率 + 累计收益率。

    两条接口拼起来（都是 unit=ALL 的月度采样，不需要额外反推）：
      mode=profit     → 当月盈亏额
      mode=profitrate → profitDayRate（当月收益率）/ profitRate（累计收益率）
                        indexDayRate / indexProfitRate（同口径基准）
    """
    def _f():
        p = trend('ALL', 'profit')
        r = trend('ALL', 'profitrate')
        if not p.get('ok'):
            return {'ok': False, 'msg': p.get('msg'), 'months': []}
        # 🔴 登录态失效时 getTrendChartData 会回一个 **ok=True 但 points 为空** 的空壳
        # （HTTP 200 + 空数组，不像别的接口那样给「登录已超时」文案）。
        # 当成功处理就会拼出 0 行的月度序列 → 上层拿它建快照 = 一份「没有总收益、
        # 没有当月、历史只到上上个月」的残废数据，还会把上一份好快照挡掉。
        if not p.get('points'):
            return {'ok': False,
                    'msg': '月度曲线为空（客户端登录态失效？需在客户端重新登录）',
                    'months': []}
        rmap = {x['d']: x for x in (r.get('points') or [])} if r.get('ok') else {}
        out = []
        for x in p['points']:
            rr = rmap.get(x['d']) or {}
            out.append({
                'month': x['d'],
                'profit': x.get('profit'),
                'cum_profit': x.get('cum_profit'),
                'rate': rr.get('period_rate'),
                'bench_rate': rr.get('bench_period_rate'),
                'cum_rate': rr.get('rate'),
                'bench_cum_rate': rr.get('bench_rate'),
            })
        return {'ok': True, 'months': out}
    return _cached('monthly', DATA_TTL, _f, use_cache)


def yearly_summary(use_cache=True):
    """按年汇总：年收益额 + 年收益率 + 涨跌月数 + 最好/最差月。

    年收益率 = 该年各月收益率的链式连乘（(1+r1)(1+r2)…-1），不是简单相加。
    实测与券商 unit=Y 的 profitRate 完全一致（2026 年：链式 -9.63% = 接口 -9.63%），
    所以这条口径可用；接口自己给的 profitRateTotal 在往年常常是 0.000000（没算），
    因此**不用**它。
    """
    ms = monthly_series()
    if not ms.get('ok'):
        return {'ok': False, 'msg': ms.get('msg'), 'years': []}
    buckets = {}
    for m in ms['months']:
        y = m['month'][:4]
        buckets.setdefault(y, []).append(m)
    years = []
    for y in sorted(buckets):
        rows = buckets[y]
        profit = sum(x['profit'] for x in rows if isinstance(x['profit'], (int, float)))
        has_profit = any(isinstance(x['profit'], (int, float)) for x in rows)
        rate = _chain([x['rate'] for x in rows])
        bench = _chain([x['bench_rate'] for x in rows])
        rated = [x for x in rows if isinstance(x['profit'], (int, float))]
        best = max(rated, key=lambda x: x['profit']) if rated else None
        worst = min(rated, key=lambda x: x['profit']) if rated else None
        years.append({
            'year': y,
            'profit': profit if has_profit else None,
            'rate': rate,
            'bench_rate': bench,
            'months': len(rated),
            'win_months': len([x for x in rated if x['profit'] > 0]),
            'loss_months': len([x for x in rated if x['profit'] < 0]),
            'best': ({'month': best['month'], 'profit': best['profit']} if best else None),
            'worst': ({'month': worst['month'], 'profit': worst['profit']} if worst else None),
        })
    return {'ok': True, 'years': years, 'months': ms['months']}


def _chain(rates):
    """收益率链式连乘；没有有效值返回 None（不编 0）。"""
    acc = 1.0
    n = 0
    for r in rates:
        if isinstance(r, (int, float)):
            acc *= (1.0 + r)
            n += 1
    return (acc - 1.0) if n else None


def trading_stats(unit='ALL', use_cache=True):
    """交易画像：交易次数/胜率/盈亏比 + 击败投资者比例 + 资产构成。

      getPositionSection      → tradesNum / gainNum / avgGain / avgLoss / maxProfit…
      getProfitRateRankInfo   → profitRate（区间收益率）/ defeatRate（击败比例）
      getAssetSection         → asset（期末）/ openAsset（期初）/ 划入划出 / profit
    本周/本月这些短窗口下 getPositionSection 可能返回 null（没有成交），照实给 None。
    """
    unit = _norm_unit(unit)

    def _f():
        okp, pos = api_get('/AccountAnalyze/Api/getPositionSection', {'unit': unit})
        okr, rank = api_get('/AccountAnalyze/Api/getProfitRateRankInfo', {'unit': unit})
        oka, ast = api_get('/AccountAnalyze/Api/getAssetSection', {'unit': unit})
        p = (pos or [{}])[0] if isinstance(pos, list) and pos else (pos or {}) if okp else {}
        r = (rank or [{}])[0] if isinstance(rank, list) and rank else (rank or {}) if okr else {}
        a = (ast or [{}])[0] if isinstance(ast, list) and ast else (ast or {}) if oka else {}
        trades = _num(p.get('tradesNum'))
        gain = _num(p.get('gainNum'))
        return {
            'ok': True, 'unit': unit, 'unit_label': UNIT_MAP[unit],
            'position': {
                'trades_num': trades,
                'gain_num': gain,
                'win_rate': (gain / trades) if (trades and gain is not None) else None,
                'avg_gain': _num(p.get('avgGain')),
                'avg_loss': _num(p.get('avgLoss')),
                'gain_profit': _num(p.get('gainProfit')),
                'loss_profit': _num(p.get('lossProfit')),
                'max_profit': _num(p.get('maxProfit')),
                'min_profit': _num(p.get('minProfit')),
                'avg_hold_days': _num(p.get('avgHolddays')),
                'trades_hold_days': _num(p.get('tradesHolddays')),
                'trades_security_num': _num(p.get('tradesSecurityNum')),
                'gain_security_num': _num(p.get('gainSecurityNum')),
                'profit': _num(p.get('profit')),
            } if p else None,
            'rank': {
                'profit_rate': _num(r.get('profitRate')),
                'defeat_rate': _num(r.get('defeatRate')),
                'gain_rate': _num(r.get('gainRate')),
                'loss_rate': _num(r.get('lossRate')),
                'all_avg': _num(r.get('allAvg')),
                'high_avg': _num(r.get('highAvg')),
                'middle_rate': _num(r.get('middleRate')),
                'user_active': str(r.get('userActive') or ''),
            } if r else None,
            'asset': {
                'asset': _num(a.get('asset')),
                'open_asset': _num(a.get('openAsset')),
                'otc_asset': _num(a.get('otcAsset')),
                'open_otc_asset': _num(a.get('openOtcAsset')),
                'shift_in': _num(a.get('shiftInTotal')),
                'shift_out': _num(a.get('shiftOutTotal')),
                'net_transfer': _num(a.get('netTransfer')),
                'other_net_transfer': _num(a.get('otherNetTransfer')),
                'profit': _num(a.get('profit')),
            } if a else None,
        }
    return _cached('stats:%s' % unit, DATA_TTL, _f, use_cache)


if __name__ == '__main__':
    import sys
    act = sys.argv[1] if len(sys.argv) > 1 else 'snapshot'
    if act == 'cookies':
        print(json.dumps({k: (v[:16] + '…' if len(v) > 16 else v) for k, v in cookie_jar(True).items()},
                         ensure_ascii=False, indent=1))
    elif act == 'check':
        print(available())
    elif act == 'month':
        print(json.dumps(profit_month(*(sys.argv[2:4] or [None, None])), ensure_ascii=False))
    elif act == 'contrib':
        print(json.dumps(profit_contrib(sys.argv[2]), ensure_ascii=False))
    elif act == 'trend':
        print(json.dumps(trend(*(sys.argv[2:5] or [None, None, None])), ensure_ascii=False))
    elif act == 'monthly':
        print(json.dumps(monthly_series(), ensure_ascii=False, indent=1))
    elif act == 'yearly':
        print(json.dumps(yearly_summary(), ensure_ascii=False, indent=1))
    elif act == 'stats':
        print(json.dumps(trading_stats(*(sys.argv[2:3] or [None])), ensure_ascii=False, indent=1))
    else:
        print(json.dumps(snapshot(*(sys.argv[2:3] or [None])), ensure_ascii=False, indent=1))
