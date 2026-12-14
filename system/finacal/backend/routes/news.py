"""新闻路由：AI简报（10次/天）+ 头条（50次/天）+ 同花顺快讯（无限制），3 QPS 共享。"""

import sys
import os
import time
import threading
import json
import csv
import requests as _requests
import warnings
from datetime import datetime, timedelta
from email.utils import parsedate_to_datetime
import xml.etree.ElementTree as ET
from flask import Blueprint, jsonify, request

# 引入同花顺快讯分析器
sys.path.insert(0, os.path.join(os.path.dirname(__file__), '..', '-finance-news-scraper-main'))
try:
    from scraper import InvestmentAdvisor as _Advisor
    _advisor = _Advisor()
except Exception:
    _advisor = None

# 禁用代理，避免干扰
os.environ.setdefault('HTTP_PROXY', '')
os.environ.setdefault('HTTPS_PROXY', '')

warnings.filterwarnings('ignore', message='Unverified HTTPS request')
try:
    import urllib3
    urllib3.disable_warnings(urllib3.exceptions.InsecureRequestWarning)
except ImportError:
    pass


def _fetch_flash(page=1, page_size=20):
    """从同花顺抓取快讯，返回标准化列表。"""
    url = f'https://news.10jqka.com.cn/tapp/news/push/stock/?page={page}&pageSize={page_size}'
    headers = {
        'User-Agent': 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36',
        'Accept': 'application/json, text/plain, */*',
        'Referer': 'https://news.10jqka.com.cn/',
    }
    r = _requests.get(url, headers=headers, timeout=10, verify=False)
    r.raise_for_status()
    items = r.json().get('data', {}).get('list', [])
    result = []
    for item in items:
        ctime = int(item.get('ctime', 0))
        dt = datetime.fromtimestamp(ctime)
        news_item = {
            'title': item.get('title', ''),
            'summary': item.get('short', '') or item.get('digest', ''),
            'publish_date': dt.strftime('%H:%M:%S'),
            'author_name': '同花顺',
            'url': item.get('url', ''),
            'analysis': None,
        }
        if _advisor:
            try:
                news_item['analysis'] = _advisor.analyze_single({
                    'title': news_item['title'],
                    'content': news_item['summary'],
                })
            except Exception:
                pass
        result.append(news_item)
    return result

# ── AI简报 ────────────────────────────────────────
_BRIEF_URL = 'https://apis.juhe.cn/fapigw/aibrief/list'
_BRIEF_KEY = 'eb1ad4521ba85232fe6dac8a6f52f1c9'
_BRIEF_DAY_LIMIT = 10

# ── 头条 ──────────────────────────────────────────
_HEADLINE_URL = 'https://v.juhe.cn/toutiao/index'
_HEADLINE_KEY = '4137c0fdc5f2453a60a2cfad1f4bfdc3'
_HEADLINE_DAY_LIMIT = 50

_QPS_LIMIT = 3

_lock = threading.Lock()
_state = {
    'brief':    {'count': 0, 'label': '', 'qps': []},
    'headline': {'count': 0, 'label': '', 'qps': []},
}


def _check(kind):
    s = _state[kind]
    limit = _BRIEF_DAY_LIMIT if kind == 'brief' else _HEADLINE_DAY_LIMIT
    now = time.time()
    today = time.strftime('%Y-%m-%d', time.localtime(now))
    with _lock:
        if s['label'] != today:
            s['label'] = today
            s['count'] = 0
            s['qps'] = []
        if s['count'] >= limit:
            return False, f'今日已达上限（{limit} 次/天）'
        s['qps'] = [t for t in s['qps'] if now - t < 1.0]
        if len(s['qps']) >= _QPS_LIMIT:
            return False, '请求过于频繁，请稍后重试'
        s['count'] += 1
        s['qps'].append(now)
        return True, ''


def _fetch_em_flash(limit=12):
    """东方财富 7×24 快讯（国内财经）。"""
    url = 'https://newsapi.eastmoney.com/kuaixun/v1/getlist_102_ajaxResult_50_1_.html'
    r = _requests.get(url, headers={
        'User-Agent': 'Mozilla/5.0 (Windows NT 10.0; Win64; x64)',
        'Referer': 'https://kuaixun.eastmoney.com/',
    }, timeout=10, verify=False)
    txt = r.text
    if '=' in txt[:60]:
        txt = txt.split('=', 1)[1]
    rows = (json.loads(txt).get('LivesList') or [])[:limit]
    out = []
    for row in rows:
        show = row.get('showtime') or ''
        out.append({
            'title': row.get('title') or '',
            'summary': row.get('digest') or '',
            'publish_date': show[5:16] if show else '',
            'ts': show,
            'author_name': '东方财富',
            'url': row.get('url_w') or row.get('url_unique') or '',
            'analysis': None,
        })
    return out


def _fetch_rss(url, source, limit=10):
    """解析国际财经媒体 RSS（CNBC / MarketWatch）。"""
    r = _requests.get(url, headers={'User-Agent': 'Mozilla/5.0'}, timeout=10, verify=False)
    root = ET.fromstring(r.content)
    out = []
    for item in root.iter('item'):
        title = (item.findtext('title') or '').strip()
        if not title:
            continue
        link = (item.findtext('link') or '').strip()
        pub = item.findtext('pubDate') or ''
        ts = ''
        try:
            local = parsedate_to_datetime(pub).astimezone()
            ts = local.strftime('%Y-%m-%d %H:%M:%S')
        except Exception:
            pass
        out.append({
            'title': title,
            'summary': (item.findtext('description') or '').strip()[:240],
            'publish_date': ts[5:16] if ts else '',
            'ts': ts,
            'author_name': source,
            'url': link,
            'analysis': None,
        })
        if len(out) >= limit:
            break
    return out


# (region, 东方财富 secid, 名称, 腾讯代码)：东财 K 线偶发整段拒连，用腾讯做备用源
_MARKET_INDEXES = (
    ('cn', '1.000001', '上证指数', 'sh000001'),
    ('cn', '0.399001', '深证成指', 'sz399001'),
    ('cn', '0.399006', '创业板指', 'sz399006'),
    ('hk', '100.HSI', '恒生指数', 'hkHSI'),
    ('us', '100.DJIA', '道琼斯', 'usDJI'),
    ('us', '100.NDX', '纳斯达克', 'usIXIC'),
    ('us', '100.SPX', '标普500', 'usINX'),
)
_REGION_LABEL = {'cn': 'A股', 'hk': '港股', 'us': '美股'}

# 东财 push2his 整段拒连时（2026-11 常见），每个指数还要白等 2 次重试。
# 失败后 2 分钟内直接走腾讯，省掉首屏那 1~2 秒。
_em_idx_down_until = 0.0


def _fetch_index_series(session, secid, name, region, days=60):
    """单个指数近 N 个交易日的收盘价与成交量（东方财富行情 K 线）。"""
    r = session.get('https://push2his.eastmoney.com/api/qt/stock/kline/get', params={
        'secid': secid,
        'fields1': 'f1,f2,f3,f4,f5,f6',
        'fields2': 'f51,f52,f53,f54,f55,f56,f57',
        'klt': 101, 'fqt': 1, 'end': '20500101', 'lmt': days,
    }, timeout=12, verify=False)
    data = (r.json() or {}).get('data') or {}
    series = []
    for line in data.get('klines') or []:
        f = line.split(',')
        if len(f) < 7:
            continue
        try:
            series.append({'d': f[0], 'c': float(f[2]),
                           'v': float(f[5] or 0), 'a': float(f[6] or 0)})
        except ValueError:
            continue
    if not series:
        return None
    last = series[-1]
    prev = series[-2] if len(series) > 1 else {}
    change = None
    if prev.get('c'):
        change = round((last['c'] - prev['c']) / prev['c'] * 100, 2)
    return {
        'name': name, 'region': region, 'region_label': _REGION_LABEL[region],
        'date': last['d'], 'price': last['c'], 'change_pct': change,
        'volume': last['v'], 'amount': last['a'], 'series': series,
        'source': '东方财富行情',
    }


def _tx_snapshot(session, tx_sym, region):
    """腾讯快照：补最新一日的成交量/成交额（K 线接口不带成交额）。"""
    r = session.get('https://qt.gtimg.cn/q=' + tx_sym, timeout=8, verify=False,
                    headers={'Referer': 'https://gu.qq.com/'})
    raw = r.content.decode('gbk', 'replace')
    parts = raw.split('="', 1)
    if len(parts) < 2:
        return None, None
    f = parts[1].rstrip('";\n').split('~')
    try:
        if region == 'us':
            return float(f[6]), None            # 美股指数：成交量（股），无成交额字段
        if region == 'hk':
            return None, float(f[37]) * 1e4     # 港股指数：成交额（万港元 → 港元）
        return float(f[6]), float(f[37]) * 1e4  # A股：成交量（手）/ 成交额（万元 → 元）
    except (IndexError, ValueError):
        return None, None


def _fetch_index_series_tx(session, tx_sym, name, region, days=60):
    """腾讯日 K（东财 push2his 整段拒连时的备用源），字段对齐 _fetch_index_series。"""
    url = ('https://web.ifzq.gtimg.cn/appstock/app/usfqkline/get' if region == 'us'
           else 'https://web.ifzq.gtimg.cn/appstock/app/fqkline/get')
    r = session.get(url, params={'param': '%s,day,,,%d,qfq' % (tx_sym, days)},
                    timeout=12, verify=False,
                    headers={'Referer': 'https://gu.qq.com/'})
    node = ((r.json() or {}).get('data') or {}).get(tx_sym) or {}
    rows = node.get('qfqday') or node.get('day') or []
    series = []
    for row in rows:
        if not isinstance(row, list) or len(row) < 6:
            continue
        try:
            series.append({'d': str(row[0]), 'c': float(row[2]),
                           'v': float(row[5] or 0), 'a': 0})
        except (TypeError, ValueError):
            continue
    if len(series) < 2:
        return None
    if region == 'hk':
        # 腾讯港股指数日 K 的“成交量”位其实是成交额，不能当成交量展示
        for p in series:
            p['v'] = None
    last, prev = series[-1], series[-2]
    vol, amt = _tx_snapshot(session, tx_sym, region)
    if vol is not None:
        last['v'] = vol
    last['a'] = amt or 0
    change = None
    if prev.get('c'):
        change = round((last['c'] - prev['c']) / prev['c'] * 100, 2)
    return {
        'name': name, 'region': region, 'region_label': _REGION_LABEL[region],
        'date': last['d'], 'price': last['c'], 'change_pct': change,
        'volume': last['v'], 'amount': amt, 'series': series,
        'source': '腾讯行情',
    }


def _fetch_markets():
    """A股 / 港股 / 美股主要指数的近 60 个交易日走势（东财优先，腾讯兜底）。

    7 个指数互不依赖，并发拉。串行时每个指数要「东财重试 2 次 + 腾讯兜底」，
    push2his 抖动时整页首屏能拖到 30s+；并发后只看最慢的那一个。
    """
    def _one(region, secid, name, tx_sym):
        global _em_idx_down_until
        s = _requests.Session()
        s.headers.update({'User-Agent': 'Mozilla/5.0 (Windows NT 10.0; Win64; x64)',
                          'Referer': 'https://gu.qq.com/'})
        # 腾讯优先：东财全局限流 ≥1.05s/次，7 个指数串/并都逃不掉，冷缓存下限 7s+；
        # 腾讯没有这层限流，7 个并发 ~1s 搞定。东财留作兜底。
        try:
            item = _fetch_index_series_tx(s, tx_sym, name, region)
        except Exception:
            item = None
        if item:
            return item
        if time.time() >= _em_idx_down_until:
            s.headers.update({'Referer': 'https://quote.eastmoney.com/'})
            for _attempt in range(2):
                try:
                    item = _fetch_index_series(s, secid, name, region)
                except Exception:
                    item = None
                if item:
                    break
            if not item:
                _em_idx_down_until = time.time() + 120
        return item

    from concurrent.futures import ThreadPoolExecutor
    pool = ThreadPoolExecutor(max_workers=len(_MARKET_INDEXES))
    try:
        futs = [pool.submit(_one, *args) for args in _MARKET_INDEXES]
        items = []
        for f in futs:
            try:
                items.append(f.result())
            except Exception:
                items.append(None)
    finally:
        pool.shutdown(wait=False)

    out = {'cn': [], 'overseas': []}
    for (region, _secid, _name, _tx), item in zip(_MARKET_INDEXES, items):
        if not item:
            continue
        out['cn' if region == 'cn' else 'overseas'].append(item)
    return out


def _fetch_fed():
    """美联储与美债：EFFR（纽约联储）+ 美国国债收益率（美国财政部）。"""
    out = {'effr': {}, 'ust': {}}

    # 1) 联邦基金有效利率（近半年）—— 外部接口偶发抖动，失败重试一次
    rows = []
    for _attempt in range(2):
        try:
            end = datetime.now()
            begin = end - timedelta(days=190)
            r = _requests.get(
                'https://markets.newyorkfed.org/api/rates/unsecured/effr/search.json',
                params={'startDate': begin.strftime('%Y-%m-%d'),
                        'endDate': end.strftime('%Y-%m-%d')},
                headers={'User-Agent': 'Mozilla/5.0'}, timeout=20, verify=False)
            rows = [x for x in (r.json() or {}).get('refRates') or []
                    if x.get('type') == 'EFFR' and x.get('percentRate') is not None]
            if rows:
                break
        except Exception:
            rows = []
    try:
        rows.sort(key=lambda x: x.get('effectiveDate') or '')
        if rows:
            last = rows[-1]
            out['effr'] = {
                'label': '联邦基金有效利率', 'short': 'EFFR',
                'date': last.get('effectiveDate'),
                'latest': last.get('percentRate'),
                'target_from': last.get('targetRateFrom'),
                'target_to': last.get('targetRateTo'),
                'series': [{'d': x['effectiveDate'], 'c': x['percentRate']}
                           for x in rows[-130:]],
            }
    except Exception:
        pass

    # 2) 美债收益率（年度 CSV，取近 60 个交易日）—— 同样失败重试一次
    pts = []
    for _attempt in range(2):
        try:
            year = datetime.now().year
            url = ('https://home.treasury.gov/resource-center/data-chart-center/interest-rates/'
                   f'daily-treasury-rates.csv/{year}/all?type=daily_treasury_yield_curve'
                   f'&field_tdr_date_value={year}&page&_format=csv')
            r = _requests.get(url, headers={'User-Agent': 'Mozilla/5.0'},
                              timeout=20, verify=False)
            pts = []
            for row in csv.DictReader(r.text.splitlines()):
                try:
                    d = datetime.strptime(row.get('Date') or '', '%m/%d/%Y').strftime('%Y-%m-%d')
                    pts.append({'d': d, 'c10': float(row['10 Yr']),
                                'c2': float(row['2 Yr']), 'c30': float(row['30 Yr'])})
                except (ValueError, KeyError, TypeError):
                    continue
            if pts:
                break
        except Exception:
            pts = []
    try:
        pts.sort(key=lambda x: x['d'])
        if pts:
            last = pts[-1]
            out['ust'] = {
                'label': '美国国债收益率', 'short': '10Y',
                'date': last['d'], 'd10': last['c10'],
                'd2': last['c2'], 'd30': last['c30'],
                'spread': round(last['c10'] - last['c2'], 2),
                'series': [{'d': p['d'], 'c': p['c10']} for p in pts[-60:]],
            }
    except Exception:
        pass

    return out


def _fetch_finance_board():
    """金融数据看板：两融 / 龙虎榜 / 研报 + 全球指数走势 + 美联储与美债。

    四块数据彼此独立，串行跑时（两融 3 次东财 + 7 个指数 + 美联储半年序列）
    冷缓存实测 7~33s；并发后取决于最慢的一块。
    """
    def _new_session(referer):
        s = _requests.Session()
        s.headers.update({'User-Agent': 'Mozilla/5.0 (Windows NT 10.0; Win64; x64)',
                          'Referer': referer})
        return s

    def _dc_block():
        s = _new_session('https://data.eastmoney.com/')
        dc_url = 'https://datacenter-web.eastmoney.com/api/data/v1/get'
        out = {'margin': {}, 'lhb': {'date': '', 'items': []}, 'reports': []}

        # 1) 两融余额（沪深北合计）与融资净买入
        try:
            r = s.get(dc_url, params={
                'reportName': 'RPTA_RZRQ_LSHJ', 'columns': 'ALL',
                'pageNumber': 1, 'pageSize': 2,
                'sortColumns': 'DIM_DATE', 'sortTypes': -1,
                'source': 'WEB', 'client': 'WEB',
            }, timeout=10, verify=False)
            rows = (r.json().get('result') or {}).get('data') or []
            if rows:
                cur = rows[0]
                prev = rows[1] if len(rows) > 1 else {}
                total = cur.get('RZRQYE')
                prev_total = prev.get('RZRQYE')
                out['margin'] = {
                    'date': (cur.get('DIM_DATE') or '')[:10],
                    'total': total,
                    'delta': (total - prev_total) if (total and prev_total) else None,
                    'rzjme': cur.get('RZJME'),
                }
        except Exception:
            pass

        # 2) 龙虎榜：先取最新交易日，再按净买入额取前 5 只（去重）
        try:
            r = s.get(dc_url, params={
                'reportName': 'RPT_DAILYBILLBOARD_DETAILSNEW', 'columns': 'TRADE_DATE',
                'pageNumber': 1, 'pageSize': 1,
                'sortColumns': 'TRADE_DATE', 'sortTypes': -1,
                'source': 'WEB', 'client': 'WEB',
            }, timeout=10, verify=False)
            rows = (r.json().get('result') or {}).get('data') or []
            trade_date = (rows[0].get('TRADE_DATE') or '')[:10] if rows else ''
            if trade_date:
                r2 = s.get(dc_url, params={
                    'reportName': 'RPT_DAILYBILLBOARD_DETAILSNEW',
                    'columns': 'SECURITY_CODE,SECURITY_NAME_ABBR,CHANGE_RATE,BILLBOARD_NET_AMT,EXPLANATION,TRADE_DATE',
                    'filter': f"(TRADE_DATE='{trade_date}')",
                    'pageNumber': 1, 'pageSize': 50,
                    'sortColumns': 'BILLBOARD_NET_AMT', 'sortTypes': -1,
                    'source': 'WEB', 'client': 'WEB',
                }, timeout=10, verify=False)
                rows2 = (r2.json().get('result') or {}).get('data') or []
                seen, items = set(), []
                for row in rows2:
                    code = row.get('SECURITY_CODE')
                    if not code or code in seen:
                        continue
                    seen.add(code)
                    items.append({
                        'code': code,
                        'name': row.get('SECURITY_NAME_ABBR'),
                        'change': row.get('CHANGE_RATE'),
                        'net': row.get('BILLBOARD_NET_AMT'),
                    })
                    if len(items) >= 5:
                        break
                out['lhb'] = {'date': trade_date, 'items': items}
        except Exception:
            pass

        # 3) 机构研报（近 7 天最新 5 篇）
        try:
            end = datetime.now()
            begin = end - timedelta(days=7)
            r = s.get('https://reportapi.eastmoney.com/report/list', params={
                'pageSize': 5, 'pageNo': 1, 'qType': 0, 'code': '*',
                'beginTime': begin.strftime('%Y-%m-%d'),
                'endTime': end.strftime('%Y-%m-%d'),
            }, timeout=10, verify=False)
            for row in (r.json().get('data') or [])[:5]:
                out['reports'].append({
                    'title': row.get('title') or '',
                    'stock': row.get('stockName') or '',
                    'code': row.get('stockCode') or '',
                    'org': row.get('orgSName') or '',
                    'rating': row.get('emRatingName') or '',
                    'date': (row.get('publishDate') or '')[:10],
                })
        except Exception:
            pass
        return out

    from concurrent.futures import ThreadPoolExecutor
    pool = ThreadPoolExecutor(max_workers=3)
    try:
        f_dc = pool.submit(_dc_block)
        f_mk = pool.submit(_fetch_markets)
        f_fed = pool.submit(_fetch_fed)
        try:
            out = f_dc.result()
        except Exception:
            out = {'margin': {}, 'lhb': {'date': '', 'items': []}, 'reports': []}
        try:
            out['markets'] = f_mk.result()
        except Exception:
            out['markets'] = {'cn': [], 'overseas': []}
        try:
            out['fed'] = f_fed.result()
        except Exception:
            out['fed'] = {'effr': {}, 'ust': {}}
    finally:
        # 某一源卡住时不能等它把请求拖到超时：有结果的先返回
        pool.shutdown(wait=False)
    return out


def create_news_blueprint(deps):
    news_bp = Blueprint('news', __name__)
    requests_mod = deps['requests_session']
    cache_get = deps['cache_get']
    cache_peek = deps['cache_peek']
    cache_set = deps['cache_set']

    @news_bp.route('/api/news')
    def api_news():
        news_type = request.args.get('type', '')
        page = request.args.get('page', '1')
        page_size = request.args.get('page_size', '10')

        cache_key = f'news_brief:{news_type}:{page}:{page_size}'
        cached_data, _ = cache_get(cache_key, ttl=300, stale_ttl=600)
        if cached_data is not None:
            return jsonify({'ok': True, 'data': cached_data, 'cached': True})

        allowed, reason = _check('brief')
        if not allowed:
            return jsonify({'ok': False, 'error': reason}), 429

        try:
            result = requests_mod.get(
                _BRIEF_URL,
                params={'key': _BRIEF_KEY, 'type': news_type,
                        'page': page, 'page_size': page_size},
                timeout=8,
            ).json()
        except Exception as e:
            return jsonify({'ok': False, 'error': str(e)}), 502

        if result.get('error_code') != 0:
            return jsonify({'ok': False, 'error': result.get('reason', '接口返回错误')}), 502

        data = result.get('result', {}).get('list', [])
        cache_set(cache_key, data)
        return jsonify({'ok': True, 'data': data})

    @news_bp.route('/api/news/headlines')
    def api_headlines():
        news_type = request.args.get('type', '')
        page = request.args.get('page', '1')
        page_size = request.args.get('page_size', '10')
        is_filter = request.args.get('is_filter', '')

        cache_key = f'news_headline:{news_type}:{page}:{page_size}:{is_filter}'
        cached_data, _ = cache_get(cache_key, ttl=300, stale_ttl=600)
        if cached_data is not None:
            return jsonify({'ok': True, 'data': cached_data, 'cached': True})

        allowed, reason = _check('headline')
        if not allowed:
            return jsonify({'ok': False, 'error': reason}), 429

        try:
            result = requests_mod.get(
                _HEADLINE_URL,
                params={'key': _HEADLINE_KEY, 'type': news_type,
                        'page': page, 'page_size': page_size,
                        'is_filter': is_filter},
                timeout=8,
            ).json()
        except Exception as e:
            return jsonify({'ok': False, 'error': str(e)}), 502

        if result.get('error_code') != 0:
            return jsonify({'ok': False, 'error': result.get('reason', '接口返回错误')}), 502

        data = result.get('result', {}).get('data', [])
        cache_set(cache_key, data)
        return jsonify({'ok': True, 'data': data})

    @news_bp.route('/api/news/flash')
    def api_flash():
        page = int(request.args.get('page', 1))
        page_size = int(request.args.get('page_size', 20))
        cache_key = f'news_flash:{page}:{page_size}'
        cached_data, _ = cache_get(cache_key, ttl=60, stale_ttl=300)
        if cached_data is not None:
            return jsonify({'ok': True, 'data': cached_data, 'cached': True})
        try:
            data = _fetch_flash(page, page_size)
        except Exception as e:
            return jsonify({'ok': False, 'error': str(e)}), 502
        cache_set(cache_key, data)
        return jsonify({'ok': True, 'data': data})

    @news_bp.route('/api/news/feed')
    def api_news_feed():
        """多源资讯流：同花顺/东方财富（国内）+ CNBC/MarketWatch（国际）。"""
        region = request.args.get('region', 'all')
        size = min(int(request.args.get('size', 40)), 80)
        cache_key = f'news_feed:{region}:{size}'
        cached_data, _ = cache_get(cache_key, ttl=90, stale_ttl=600)
        if cached_data is not None:
            return jsonify({'ok': True, 'data': cached_data, 'cached': True})

        items = []
        if region in ('all', 'cn'):
            try:
                for it in _fetch_flash(1, 12):
                    it = dict(it)
                    it['region'] = '国内'
                    it['ts'] = f"{datetime.now():%Y-%m-%d} {it.get('publish_date', '')}"
                    items.append(it)
            except Exception:
                pass
            try:
                for it in _fetch_em_flash(12):
                    it['region'] = '国内'
                    items.append(it)
            except Exception:
                pass
        if region in ('all', 'global'):
            for url, source, limit in (
                ('https://www.cnbc.com/id/100003114/device/rss/rss.html', 'CNBC', 10),
                ('https://feeds.content.dowjones.io/public/rss/mw_topstories', 'MarketWatch', 8),
            ):
                try:
                    for it in _fetch_rss(url, source, limit):
                        it['region'] = '国际'
                        items.append(it)
                except Exception:
                    pass

        items.sort(key=lambda x: x.get('ts') or '', reverse=True)
        # 同花顺与东方财富常报同一条快讯，按标题去重，避免资讯流里成对出现
        seen, uniq = set(), []
        for it in items:
            key = ''.join(ch for ch in (it.get('title') or '') if ch.isalnum())[:24]
            if key and key in seen:
                continue
            seen.add(key)
            uniq.append(it)
        data = uniq[:size]
        cache_set(cache_key, data)
        return jsonify({'ok': True, 'data': data})

    def _markets_ok(d):
        mk = (d or {}).get('markets') or {}
        return bool(mk.get('cn') or mk.get('overseas'))

    # 看板落盘：内存缓存是进程级的，重启就空。有这份文件，重启后第一次进
    # 概览/数据页也能立刻出图，而不是干等 3~8 秒的上游。
    _BOARD_SNAP = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                               'data', 'news_finance_last.json')
    _board_refresh = {'busy': False}

    def _read_board_snap():
        try:
            with open(_BOARD_SNAP, encoding='utf-8') as f:
                return json.load(f)
        except Exception:
            return None

    def _write_board_snap(data):
        try:
            os.makedirs(os.path.dirname(_BOARD_SNAP), exist_ok=True)
            tmp = _BOARD_SNAP + '.tmp'
            with open(tmp, 'w', encoding='utf-8') as f:
                json.dump(data, f, ensure_ascii=False)
            os.replace(tmp, _BOARD_SNAP)
        except Exception:
            pass

    def _refresh_board_async():
        if _board_refresh['busy']:
            return
        _board_refresh['busy'] = True

        def _go():
            try:
                data = _fetch_finance_board()
                if not _markets_ok(data):
                    prev = cache_peek('news_finance_board') or {}
                    data['markets'] = (prev.get('markets') if _markets_ok(prev)
                                       else {'cn': [], 'overseas': []})
                    cache_set('news_finance_markets_failed_at', time.time())
                cache_set('news_finance_board', data)
                _write_board_snap(data)
            except Exception:
                pass
            finally:
                _board_refresh['busy'] = False

        threading.Thread(target=_go, daemon=True, name='news-finance-refresh').start()

    @news_bp.route('/api/news/finance')
    def api_news_finance():
        """东财金融数据看板：两融 / 龙虎榜 / 研报 + 指数行情。

        有旧数据（内存或落盘快照）就立刻返回 + 后台刷新；只有全新进程的
        第一次请求才会同步等待上游。
        """
        cached_data, is_stale = cache_get('news_finance_board', ttl=300, stale_ttl=86400)
        if cached_data is None:
            snap = _read_board_snap()
            if snap is not None:
                cached_data = snap
                is_stale = True
                cache_set('news_finance_board', snap)
        if cached_data is not None:
            if _markets_ok(cached_data):
                if is_stale:
                    _refresh_board_async()
                return jsonify({'ok': True, 'data': cached_data, 'cached': True})
            # 缓存里只有空行情：60 秒内不重试，避免上游刚挂就每请求打 7 个指数
            failed_at = cache_peek('news_finance_markets_failed_at') or 0
            if time.time() - failed_at <= 60:
                return jsonify({'ok': True, 'data': cached_data, 'cached': True})
        try:
            data = _fetch_finance_board()
        except Exception as e:
            return jsonify({'ok': False, 'error': str(e)}), 502
        if not _markets_ok(data):
            # 这次指数行情没抓到：绝不拿空列表覆盖上一次的好数据
            prev = cache_peek('news_finance_board') or {}
            data['markets'] = prev.get('markets') if _markets_ok(prev) else {'cn': [], 'overseas': []}
            cache_set('news_finance_markets_failed_at', time.time())
        cache_set('news_finance_board', data)
        _write_board_snap(data)
        return jsonify({'ok': True, 'data': data})

    @news_bp.route('/api/news/quota')
    def api_news_quota():
        today = time.strftime('%Y-%m-%d')
        with _lock:
            brief_used = _state['brief']['count'] if _state['brief']['label'] == today else 0
            hl_used = _state['headline']['count'] if _state['headline']['label'] == today else 0
        return jsonify({
            'brief':    {'used': brief_used,  'limit': _BRIEF_DAY_LIMIT},
            'headline': {'used': hl_used, 'limit': _HEADLINE_DAY_LIMIT},
        })

    return news_bp
