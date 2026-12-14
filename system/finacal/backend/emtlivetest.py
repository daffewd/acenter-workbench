# -*- coding: utf-8 -*-
"""最小实盘仿真策略：run(MODE_LIVE) 内下单/查委托/撤单，验证完整链路。"""
import json
import os
import threading
import time

storage = os.path.join(os.environ.get('USERPROFILE', ''), '.emgm3', 'storage.json')
with open(storage, encoding='utf-8') as f:
    TOKEN = json.load(f).get('tokenMemo', '')

from gm.api import (run, stop, subscribe, set_account_id, order_volume, order_cancel,
                    get_orders, get_unfinished_orders, get_cash, get_position,
                    MODE_LIVE, OrderSide_Buy, OrderSide_Sell, OrderType_Limit,
                    PositionEffect_Open, PositionEffect_Close)

LOG = os.path.join(os.path.dirname(os.path.abspath(__file__)), '_tmp_gm_live.log')


def log(msg):
    line = '[%s] %s' % (time.strftime('%H:%M:%S'), msg)
    print(line, flush=True)
    with open(LOG, 'a', encoding='utf-8') as f:
        f.write(line + '\n')


def init(context):
    log('== init: mode live, account set ==')
    set_account_id('11939')
    context.account_id = '11939'
    subscribe(symbols='SHSE.601288', frequency='tick', count=1)


def on_tick(context, tick):
    # 只跑一次
    if getattr(context, 'tested', False):
        return
    context.tested = True
    try:
        log('tick price: %s' % (tick[0].get('price') if isinstance(tick, list) else tick.price))
    except Exception as e:
        log('tick parse err %s' % e)

    # 1. 资金 / 持仓
    try:
        log('cash: %s' % get_cash())
    except Exception as e:
        log('cash err: %s' % repr(e)[:150])
    try:
        pos = get_position() or []
        log('positions: %d' % len(pos))
        for p in pos[:6]:
            log('  pos %s vol=%s avail=%s' % (p.get('symbol'), p.get('volume'), p.get('available_now')))
    except Exception as e:
        log('pos err: %s' % repr(e)[:150])

    # 2. 买入（低价限价不成交）
    try:
        r = order_volume(symbol='SHSE.601288', volume=100, side=OrderSide_Buy,
                         order_type=OrderType_Limit, position_effect=PositionEffect_Open,
                         price=5.0)
        log('BUY -> %s' % r)
        context.buy_cl = r[0].get('cl_ord_id')
    except Exception as e:
        log('buy err: %s' % repr(e)[:250])

    # 3. 延迟 5s 后查委托并撤单
    threading.Timer(5.0, _check_and_cancel, args=(context,)).start()


def _check_and_cancel(context):
    try:
        ods = get_orders() or []
        log('get_orders: %d' % len(ods))
        for o in ods:
            log('  ord %s %s side=%s px=%s st=%s rej=%s' % (
                o.get('cl_ord_id'), o.get('symbol'), o.get('side'),
                o.get('price'), o.get('status'), o.get('ord_rej_reason_detail')))
    except Exception as e:
        log('orders err: %s' % repr(e)[:200])
    try:
        uf = get_unfinished_orders() or []
        log('unfinished: %d' % len(uf))
    except Exception as e:
        log('unfinished err: %s' % repr(e)[:200])
    # 撤单
    try:
        rc = order_cancel([{'cl_ord_id': context.buy_cl, 'account_id': '11939'}])
        log('cancel -> %s' % rc)
    except Exception as e:
        log('cancel err: %s' % repr(e)[:250])
    threading.Timer(4.0, lambda: stop()).start()


def on_order_status(context, order):
    for o in (order if isinstance(order, list) else [order]):
        log('[cb] order_status %s %s st=%s filled=%s rej=%s' % (
            o.get('cl_ord_id'), o.get('symbol'), o.get('status'),
            o.get('filled_volume'), o.get('ord_rej_reason_detail')))


if __name__ == '__main__':
    open(LOG, 'w').close()
    run(strategy_id='', filename=__file__, mode=MODE_LIVE, token=TOKEN)
