# -*- coding: utf-8 -*-
"""单只股票的历史成交（东财账户分析「持仓+交易合并流水」）。

数据源：`https://jywgmix.18.cn/AccountAnalyze/Api/getHoldPositionMergeTradeList`
—— 客户端 CEF cookie 里的 `jyweb_session` 直连，不需要读屏。
参数来自前端 JS（JsBundles/AccountAnalyzeBaseV2）：

    {stkCode, market, positionType, posiType, pageNo, pageSize, startDate, endDate}
    返回 Data[0].totalLogAsset = 流水列表（每条：bizDate/digestId/digestName/
    matchQty/matchPrice/matchAmt/feeTotal/matchTime）

⚠️ 前置条件：客户端必须**点开过交易面板并登录**，否则 cookie 库里没有
`jyweb_session`（详见 em_web.probe）。没登录时本模块一律返回 ok=False，不编数据。

分类不靠 digestId 白名单（东财自己也在 JS 里覆盖名称），一律按 `digestName`
中文语义归类；`matchQty` 在「红利入账」里是分红基数而不是成交股数，所以
dividend/interest/tax 不计入买卖统计。
"""
import time

from core import em_web
from core.em_watchlist import _market_of

PAGE_SIZE = 50
MAX_PAGES = 8              # 上限 400 条，覆盖绝大多数散户单只标的的历史
CACHE_TTL = 600.0          # 10 分钟（成交只在下单时变）
_CACHE = {}

MARKET_ID = {'SH': '1', 'SZ': '0', 'BJ': '2'}


def market_id(code):
    """6 位代码 → 东财 market 参数（0 深 / 1 沪 / 2 北）。认不出返回 ''。"""
    return MARKET_ID.get(_market_of(code) or '', '')


def classify(digest_name):
    """成交类别：buy / sell / dividend / interest / tax / fee / other。"""
    n = digest_name or ''
    if '买入' in n or '申购' in n:
        return 'buy'
    if '卖出' in n or '赎回' in n:
        return 'sell'
    if '红利' in n or '股息' in n or '派息' in n or '分红' in n:
        return 'dividend'
    if '利息' in n or '结息' in n:
        return 'interest'
    if '税' in n:
        return 'tax'
    if '费' in n or '佣金' in n or '过户' in n:
        return 'fee'
    return 'other'


def _num(v):
    try:
        return float(v)
    except (TypeError, ValueError):
        return 0.0


def _fmt_date(biz_date):
    d = str(biz_date or '')
    return '%s-%s-%s' % (d[:4], d[4:6], d[6:8]) if len(d) == 8 else d


def _fmt_time(t):
    """东财 matchTime 是 HHMMSSff（8 位，末两位为百分秒），常被截掉前导 0。

    实测：15000000 → 15:00:00；9531500 → 09:53:15；9505500 → 09:50:55。
    """
    s = str(t or '').strip()
    if not s or s == '0':
        return ''
    s = s.zfill(8)
    return '%s:%s:%s' % (s[0:2], s[2:4], s[4:6])


def fetch(code, use_cache=True):
    """抓单只股票的全部流水。返回 dict：

    {ok, code, market, name, records:[...], summary:{...}, total, fetched_at, msg}
    records 按时间倒序；每条形如
    {date, time, kind, kind_name, qty, price, amount, fee, digest_id}
    """
    code = (code or '').strip()
    if not code:
        return {'ok': False, 'msg': '缺少股票代码'}
    mkt = market_id(code)
    if not mkt:
        return {'ok': False, 'msg': '无法判断市场（只支持沪深北 6 位代码）', 'code': code}

    hit = _CACHE.get(code)
    if use_cache and hit and time.time() - hit[0] < CACHE_TTL:
        return hit[1]

    records = []
    for page in range(1, MAX_PAGES + 1):
        ok, data = em_web.api_get(
            '/AccountAnalyze/Api/getHoldPositionMergeTradeList',
            {'stkCode': code, 'market': mkt, 'positionType': '0', 'posiType': '0',
             'pageNo': page, 'pageSize': PAGE_SIZE,
             'startDate': '20000101', 'endDate': '20301231'})
        if not ok:
            return {'ok': False, 'code': code, 'market': mkt,
                    'msg': str(data), 'records': [], 'summary': {}}
        row = (data or [{}])[0] if isinstance(data, list) and data else {}
        batch = row.get('totalLogAsset') or []
        for it in batch:
            records.append({
                'date': _fmt_date(it.get('bizDate')),
                'time': _fmt_time(it.get('matchTime') or it.get('orderTime')),
                'kind': classify(it.get('digestName')),
                'kind_name': it.get('digestName') or '',
                'qty': _num(it.get('matchQty')),
                'price': _num(it.get('matchPrice')),
                'amount': _num(it.get('matchAmt')),
                'fee': _num(it.get('feeTotal')),
                'digest_id': str(it.get('digestId') or ''),
            })
        if len(batch) < PAGE_SIZE:
            break

    # 去重（翻页边界可能重复）+ 时间倒序
    seen, uniq = set(), []
    for r in records:
        k = (r['date'], r['time'], r['digest_id'], r['kind_name'], r['qty'], r['amount'])
        if k in seen:
            continue
        seen.add(k)
        uniq.append(r)
    uniq.sort(key=lambda r: (r['date'], r['time']), reverse=True)

    out = {
        'ok': True,
        'code': code,
        'market': mkt,
        'records': uniq,
        'summary': summarize(uniq),
        'total': len(uniq),
        'fetched_at': time.time(),
    }
    _CACHE[code] = (time.time(), out)
    return out


def summarize(records):
    """把流水压成「给人和给模型都看得懂」的画像。"""
    buys = [r for r in records if r['kind'] == 'buy']
    sells = [r for r in records if r['kind'] == 'sell']
    divs = [r for r in records if r['kind'] == 'dividend']

    def _agg(rows):
        qty = sum(r['qty'] for r in rows)
        amt = sum(r['amount'] for r in rows)
        fee = sum(r['fee'] for r in rows)
        return {
            'count': len(rows),
            'qty': round(qty, 2),
            'amount': round(amt, 2),
            'fee': round(fee, 2),
            'avg_price': round(amt / qty, 4) if qty else None,
        }

    b, s = _agg(buys), _agg(sells)
    out = {
        'buy': b,
        'sell': s,
        'total_count': len(records),
        'dividend': {
            'count': len(divs),
            'amount': round(sum(r['amount'] for r in divs), 2),
        },
        'fee_total': round(sum(r['fee'] for r in records), 2),
        'first_date': records[-1]['date'] if records else '',
        'last_date': records[0]['date'] if records else '',
        'last_kind': records[0]['kind_name'] if records else '',
        'net_invest': round(b['amount'] - s['amount'], 2),
        'net_qty': round(b['qty'] - s['qty'], 2),
    }
    if b['count'] and s['count']:
        out['pattern'] = '%d 买 / %d 卖' % (b['count'], s['count'])
    elif b['count']:
        out['pattern'] = '只买过 %d 次' % b['count']
    elif s['count']:
        out['pattern'] = '只卖过 %d 次' % s['count']
    else:
        out['pattern'] = '无主动买卖（仅分红/费用类流水）'
    return out


def position_of(code):
    """当前是否持仓（读 em_grab 的文件缓存，不触发读屏）。"""
    try:
        from core.em_grab import cached_positions
        d = cached_positions() or {}
        for p in (d.get('positions') or []):
            if p.get('code') == code:
                return dict(p)
    except Exception:
        pass
    return None


def analyze_context(code):
    """把「持仓 + 历史成交 + 口径换算」合成一份给 AI 和前端共用的上下文。

    🔴 关键口径：东财持仓表的「成本价」是**摊薄成本**（已把历史卖出盈亏摊到剩余
    持仓上），不等于历史买入均价。601288 实测：买入均价 7.34、卖出均价 6.76，
    摊薄成本被抬到 13.109，界面显示 -43% —— 单看这个数会把「高买低卖造成的
    摊薄」误读成「按 13 元成本套在 7 元」。所以这里额外给出：
      - avg_buy_price：真实买入均价
      - realized_est：已实现盈亏估算（卖出额 - 卖出股数×买入均价）
      - total_pnl：现金流口径的真实累计盈亏
        = 当前市值 + 累计卖出 - 累计买入 - 累计费用 + 累计分红
    """
    t = fetch(code)
    if not t.get('ok'):
        return t
    pos = position_of(code)
    s = t['summary']
    ctx = {
        'ok': True,
        'code': code,
        'position': pos,
        'summary': s,
        'records': t['records'],
        'total': t['total'],
        'fetched_at': t['fetched_at'],
        'cost_note': '东财「成本价」为摊薄成本（含历史卖出盈亏摊薄），非买入均价',
    }
    avg_buy = s.get('buy', {}).get('avg_price') or 0
    if avg_buy:
        ctx['realized_est'] = round(
            s['sell']['amount'] - s['sell']['qty'] * avg_buy - s['sell']['fee'], 2)
    if pos and isinstance(pos.get('price'), (int, float)) and pos.get('qty'):
        mv = pos['qty'] * pos['price']
        ctx['mkt_value'] = round(mv, 2)
        ctx['total_pnl'] = round(mv + s['sell']['amount'] - s['buy']['amount']
                                 - s['fee_total'] + s['dividend']['amount'], 2)
    return ctx
