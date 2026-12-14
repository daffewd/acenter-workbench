# -*- coding: utf-8 -*-
"""账号页「实盘收益」聚合（QMT 实盘 / 东方财富实盘）。

账号页（视图 qmtaccount）顶部两块卡片只打这一个接口，避免前端串 4 个请求
各自降级。两路数据源能力边界完全不同，所以分开返回、各自带状态：

  qmt：xtquant 网关（127.0.0.1:57800）→ 账户资产 + 持仓浮盈。
       前提是「网关在跑 + QMT 客户端已登录交易账号」，任缺一项就给 state
       与原因，前端照原样显示，不猜数。
       ⚠️ xtquant 的 XtAsset 只给 cash/market_value/total_asset/frozen，
          **没有任何收益字段**。所以：
          · 持仓浮盈 = Σ市值 − Σ(成本价×数量)，由持仓自己算（成本价 open_price）
          · 当日盈亏 / 累计收益只能靠每日资产快照（data/qmt_asset_snap.json）
            差分出来。每次成功拉到账户就顺手记一条今日快照，同日覆盖。
            首次使用没有历史 → 返回 null，前端显示「—」，绝不拿市值顶替。

  em ：东财客户端「收益分析」页 OCR（core.em_grab 文件缓存，TTL 1 天）。
       过期缓存不丢，标 stale=true 让前端显示「抓取于 X · 已过期」。
"""

import time

from flask import Blueprint, jsonify

def _qmt_known():
    """QMT 未连接时展示的「上次已知」资产，两级来源，都没有就返回 None。

    1) data/qmt_live.json —— QMT 内置策略 wb_qmt_pump.py 的实时 dump（首选，
       数据是客户端自己读出来的）
    2) data/qmt_basis.json —— 手工核对录入的基准（对着客户端交易页核过账）

    原则：宁可返回 None 让前端显示空态，也不拿东财/市值之类的字段顶替。
    返回的每一项都带 source / asof，前端必须标出「非实时」。
    """
    import json
    import os

    data_dir = os.path.join(
        os.path.dirname(os.path.dirname(os.path.abspath(__file__))), 'data')

    def _load(name):
        try:
            with open(os.path.join(data_dir, name), 'r', encoding='utf-8') as f:
                return json.load(f)
        except Exception:
            return None

    live = _load('qmt_live.json')
    if isinstance(live, dict):
        s = live.get('summary') or {}
        if s.get('total_asset') is not None:
            pos = live.get('positions') or {}
            return {
                'source': 'strategy',
                'source_label': 'QMT 内置策略',
                'account_id': str(live.get('account_id') or ''),
                'total_asset': s.get('total_asset'),
                'cash': s.get('cash'),
                'market_value': s.get('market_value'),
                'frozen': s.get('frozen'),
                'float_profit': s.get('position_profit'),
                'position_count': pos.get('count'),
                'asof': live.get('ts'),
                'asof_text': live.get('time') or '',
            }

    basis = _load('qmt_basis.json')
    if isinstance(basis, dict) and basis.get('total_asset') is not None:
        return {
            'source': 'manual',
            'source_label': basis.get('source') or '手工核对',
            'account_id': str(basis.get('account_id') or ''),
            'total_asset': basis.get('total_asset'),
            'cash': basis.get('cash'),
            'market_value': basis.get('market_value'),
            'frozen': basis.get('frozen'),
            'float_profit': basis.get('float_profit'),
            'position_count': basis.get('position_count'),
            'asof': basis.get('asof_ts'),
            'asof_text': basis.get('asof') or '',
            'note': basis.get('note') or '',
        }
    return None


def _qmt_income(qmt):
    """QMT 实盘：状态预检 → 交给 core.qmt_store（每日本地快照）算收益。

    ⚠️ 收益口径统一由 qmt_store 负责（总资产差分 + 手工出入金），
       这里只做「网关通不通 / 客户端登没登」的分级提示，不再自己算快照。
       连不上时附 last_known（上次已知资产），前端灰显并标注非实时。
    """
    base = {'ok': False, 'state': '', 'msg': '', 'account_id': '', 'asof': time.time()}
    try:
        from core import qmt_terminal as qt
        gateway_up = qt.gateway_port_open()
    except Exception as e:
        base.update(state='error', msg='网关探测失败：%s' % e,
                    last_known=_qmt_known())
        return base
    if not gateway_up:
        base.update(state='no_gateway', msg='QMT 网关未启动（qmt_gateway.py 未监听 57800）',
                    last_known=_qmt_known())
        return base

    try:
        from core import qmt_store
        cur = qmt_store.current()
    except Exception as e:
        base.update(state='error', msg='快照读取失败：%s' % e,
                    last_known=_qmt_known())
        return base

    if not cur.get('ok'):
        msg = cur.get('msg') or 'QMT 账户读取失败'
        state = 'no_client' if ('未连接' in msg or '登录' in msg) else 'error'
        base.update(state=state, msg=msg, account_id=str(cur.get('account_id') or ''),
                    last_known=_qmt_known())
        return base

    base.update({
        'ok': True, 'state': 'ok', 'msg': '',
        'account_id': str(cur.get('account_id') or ''),
        'total_asset': cur.get('total_asset'),
        'market_value': cur.get('market_value'),
        'cash': cur.get('cash'),
        'frozen': cur.get('frozen'),
        'float_profit': cur.get('float_profit'),
        'float_profit_pct': cur.get('float_profit_pct'),
        'position_count': cur.get('position_count'),
        'positions_error': '',
        # 与旧的 _snap_delta 字段名保持一致，前端不用改
        'day_profit': cur.get('day_profit'),
        'day_profit_base': cur.get('prev_date'),
        'cum_profit': cur.get('cum_profit'),
        'cum_profit_base': cur.get('since'),
        'since': cur.get('since'),
        'snap_days': cur.get('snap_days'),
        'snap_date': cur.get('date'),
        'stale': cur.get('stale'),
        'partial': cur.get('partial'),
    })
    return base


def _pct(v):
    """接口给的收益率是小数比例（-0.1183 = -11.83%），统一转成百分数。"""
    if v is None:
        return None
    try:
        return round(float(v) * 100, 2)
    except (TypeError, ValueError):
        return None


_contrib_cache = {}          # date_str -> (ts, items)


def _contrib_items(date_str):
    """当日收益贡献（按标的）。东财客户端没开时这一枪要等 1s+，
    而它只是快照的补充信息 —— 按日期缓存 5 分钟，别让整页跟着等。"""
    import time as _t
    hit = _contrib_cache.get(date_str)
    if hit and _t.time() - hit[0] < 300:
        return hit[1]
    items = []
    try:
        from core import em_web
        c = em_web.profit_contrib(date_str)
        if c.get('ok'):
            items = c.get('items') or []
    except Exception:
        pass
    _contrib_cache[date_str] = (_t.time(), items)
    return items


def _em_income_from_store(s):
    """把 core.em_store 的每日快照转成账号页要的字段（与 api 分支同构）。"""
    import time as _t
    m = s.get('month') or {}
    t = s.get('total') or {}
    days = m.get('days') or []
    if not days and s.get('today_profit') is None:
        return None
    out = {
        'ok': True, 'state': 'ok', 'source': 'store',
        # 过期时把「为什么停在快照日」一起透出去（前端显示在脚注里）
        'msg': (s.get('err') or '') if s.get('stale') else '',
        'stale': bool(s.get('stale')),
        'snap_date': s.get('date'),
        'month': m.get('index_key') or '',
        'month_profit': m.get('profit_total'),
        'today_profit': s.get('today_profit'),
        'total_profit': t.get('profit_total'),
        'total_rate': _pct(t.get('profit_rate_total')),
        'start_date': t.get('start_date') or '',
        'trading_days': len(days),
        'win_days': len([d for d in days if (d.get('profit') or 0) > 0]),
        'loss_days': len([d for d in days if (d.get('profit') or 0) < 0]),
        'days': days,
        'contrib': [],
        'asof': s.get('built_at') or _t.time(),
    }
    # 当日贡献没进快照（要单独算），尽力补一次；失败不影响主数据
    out['contrib'] = _contrib_items(s.get('date') or _t.strftime('%Y-%m-%d'))
    return out


def _em_income(month=None, force=False):
    """东财实盘收益。

    取数优先级（越靠前越稳、越结构化）：
      0. **core.em_store 本地每日快照** —— 与工作台「金融看板」卡片同源，
         一天只拉一次东财、失败有冷却和旧快照兜底，抖动最小。只覆盖当月。
      1. core.em_web.py HTTP 接口 —— 读客户端 CEF 的登录 cookie 直连
         jywgmix.18.cn，秒级、不抢鼠标。翻历史月份只能走这条。
      2. core.em_grab.py 读屏 OCR 缓存 —— 2-5 分钟且抢鼠标，只抓得到 5 个
         周期的汇总，没有收益日历。**只在前面都不可用时兜底**。
    """
    fallback = []

    # ── 0) 本地每日快照（不指定月份时才用：em_store 只存当月）──
    if not month:
        try:
            from core import em_store
            # force 只在用户手点「刷新」时传：绕过 em_store 的失败冷却，
            # 客户端重新登录后不用等 10 分钟才能看到数。
            s, s_err = em_store.snapshot(force=force)
            out = _em_income_from_store(s) if s else None
            if out:
                return out
            fallback.append('本地快照：%s' % (s_err or '无快照'))
        except Exception as e:
            fallback.append('本地快照：%s' % e)

    # ── 1) HTTP 接口直连 ────────────────────────────────────
    try:
        from core import em_web
        snap = em_web.snapshot(month)
    except Exception as e:
        snap = {'ok': False, 'msg': 'em_web 不可用：%s' % e}
    if snap.get('ok'):
        m = snap.get('month') or {}
        t = snap.get('total') or {}
        days = m.get('days') or []
        contrib = (snap.get('contrib') or {}).get('items') or []
        return {
            'ok': True, 'state': 'ok', 'source': 'api', 'msg': '',
            'month': m.get('index_key') or '',
            'month_profit': m.get('profit_total'),
            'today_profit': snap.get('today_profit'),
            'total_profit': t.get('profit_total'),
            'total_rate': _pct(t.get('profit_rate_total')),
            'start_date': t.get('start_date') or '',
            'trading_days': len(days),
            'win_days': len([d for d in days if (d.get('profit') or 0) > 0]),
            'loss_days': len([d for d in days if (d.get('profit') or 0) < 0]),
            'days': days,
            'contrib': contrib,
            'asof': snap.get('asof'),
        }
    fallback.append('直连接口：%s' % (snap.get('msg') or '接口不可用'))

    # ── 2) 回落：老的 OCR 缓存 ──────────────────────────────
    try:
        from core import em_grab
        c = em_grab.cached_profit_any()
    except Exception as e:
        return {'ok': False, 'state': 'error',
                'msg': '；'.join(fallback + ['OCR 缓存也读不了：%s' % e])}
    if not c:
        return {'ok': False, 'state': 'empty',
                'msg': '；'.join(fallback + ['也还没抓过 OCR 数据'])}
    periods = c.get('periods') or {}
    return {
        'ok': bool(periods), 'state': 'ok' if periods else 'empty',
        'source': 'ocr',
        'msg': '；'.join(fallback + ['显示的是读屏 OCR 旧缓存']),
        'grabbed_at': c.get('grabbed_at'),
        'stale': bool(c.get('stale')),
        'note': c.get('note') or '',
        'periods': periods,
        'rank': c.get('rank'),
        'lower': c.get('lower') or {},
    }


def create_account_blueprint(deps):
    """创建账号页收益 Blueprint。

    deps:
      qmt_client: core.qmt_client.QMTClient 实例
    """
    bp = Blueprint('account', __name__)
    qmt = deps['qmt_client']

    @bp.route('/api/account/realtime')
    def api_realtime():
        """账号页实盘收益（QMT + 东财各一块）。GET 只读，不会触发任何抓取。

        ``?force=1``：绕过东财快照的失败冷却，立刻重打一次接口（用户手点刷新时用）。
        """
        from flask import request
        force = str(request.args.get('force') or '') in ('1', 'true', 'yes')
        return jsonify({'code': 0,
                        'data': {'qmt': _qmt_income(qmt),
                                 'em': _em_income(force=force)}})

    return bp
