# -*- coding: utf-8 -*-
"""东财掘金（EMT）行情与交易路由（与 QMT 路由完全隔离）。

设计原则：
  - 所有接口 URL 以 /api/emt/* 开头
  - 数据全部来自东财掘金终端（gm SDK，经宿主机网关 emt_gateway.py）
  - 仿真盘交易接口带 confirm 二次确认 + 金额上限 + 交易日志
"""

import math

from flask import Blueprint, jsonify, request


def create_emt_blueprint(deps):
    """创建 EMT Blueprint。

    deps:
      emt_client: core.emt_client.EMTClient 实例
      get_db: 数据库连接函数（用于读取配置和写入交易日志）
    """
    emt_bp = Blueprint('emt', __name__)
    emt = deps['emt_client']
    get_db = deps.get('get_db')

    # 单笔下单金额上限（元），可在 user_config.emt_max_order_amount 配置
    DEFAULT_MAX_ORDER_AMOUNT = 500000.0

    # /api/emt/status 的短缓存：网关不在时每次连接探测 ~2s
    _status_cache = {'ts': 0.0, 'data': None}

    def _check_gateway():
        """检查网关在线（短连接，直接 ping）。"""
        resp = emt.ping()
        if not resp.get('ok'):
            return jsonify({
                'code': 1,
                'msg': resp.get('error', '东财网关未启动'),
                'hint': resp.get('hint', '请在宿主机运行 finacal\\venv_emt\\Scripts\\pythonw.exe '
                                        'finacal\\scripts\\emt_gateway.py'),
            }), 503
        return None

    # ─────────────────────────────────────────────
    # 网关与连接状态
    # ─────────────────────────────────────────────

    @emt_bp.route('/api/emt/status')
    def api_status():
        """网关与掘金仿真账户连接状态。

        网关没起时本机 connect 要等 ~2s（Windows 上连 127.0.0.1 未监听端口
        不一定立刻 RST），而状态查询会被多个页面反复打。结果缓存 30 秒，
        避免每次进页面都白等。
        """
        import time as _t
        cached_at = _status_cache.get('ts') or 0
        if _status_cache.get('data') is not None and _t.time() - cached_at < 30:
            return jsonify({'code': 0, 'data': _status_cache['data']})
        resp = emt.status()
        if not resp.get('ok'):
            data = {
                'gateway_started': False,
                'connected': False,
                'last_error': resp.get('error'),
                'hint': resp.get('hint'),
            }
        else:
            data = resp['data']
        _status_cache.update(ts=_t.time(), data=data)
        return jsonify({'code': 0, 'data': data})

    # ─────────────────────────────────────────────
    # 行情接口
    # ─────────────────────────────────────────────

    @emt_bp.route('/api/emt/quotes')
    def api_quotes():
        """批量实时行情。Query: ?symbols=601288,600000"""
        symbols_str = request.args.get('symbols', '')
        symbols = [s.strip() for s in symbols_str.split(',') if s.strip()]
        if not symbols:
            return jsonify({'code': 1, 'msg': '缺少 symbols 参数'}), 400
        err = _check_gateway()
        if err:
            return err
        resp = emt.quotes(symbols)
        if not resp.get('ok'):
            return jsonify({'code': 1, 'msg': resp.get('error', '行情获取失败')}), 500
        return jsonify({'code': 0, 'data': resp['data']})

    # ─────────────────────────────────────────────
    # 账户与持仓
    # ─────────────────────────────────────────────

    @emt_bp.route('/api/emt/account')
    def api_account():
        """仿真账户资金查询。"""
        err = _check_gateway()
        if err:
            return err
        resp = emt.account()
        if not resp.get('ok'):
            return jsonify({'code': 1, 'msg': resp.get('error', '账户查询失败')}), 500
        return jsonify({'code': 0, 'data': resp['data']})

    @emt_bp.route('/api/emt/positions')
    def api_positions():
        """仿真账户持仓查询。"""
        err = _check_gateway()
        if err:
            return err
        resp = emt.positions()
        if not resp.get('ok'):
            return jsonify({'code': 1, 'msg': resp.get('error', '持仓查询失败')}), 500
        return jsonify({'code': 0, 'data': resp['data']})

    @emt_bp.route('/api/emt/orders')
    def api_orders():
        """当日委托查询（网关会话缓存）。"""
        err = _check_gateway()
        if err:
            return err
        resp = emt.orders()
        if not resp.get('ok'):
            return jsonify({'code': 1, 'msg': resp.get('error', '委托查询失败')}), 500
        return jsonify({'code': 0, 'data': resp['data']})

    # ─────────────────────────────────────────────
    # 交易接口（仿真盘，带安全防护）
    # ─────────────────────────────────────────────

    def _get_max_order_amount():
        """从 user_config 读取单笔金额上限，缺省 50 万。"""
        if not get_db:
            return DEFAULT_MAX_ORDER_AMOUNT
        try:
            conn = get_db()
            c = conn.cursor()
            c.execute('SELECT emt_max_order_amount FROM user_config WHERE id=1')
            row = c.fetchone()
            conn.close()
            if row and row['emt_max_order_amount']:
                return float(row['emt_max_order_amount'])
        except Exception:
            pass
        return DEFAULT_MAX_ORDER_AMOUNT

    def _log_trade(symbol, side, price, quantity, order_id, status, msg=''):
        """写交易日志到 emt_trade_log 表。"""
        if not get_db:
            return
        try:
            conn = get_db()
            c = conn.cursor()
            c.execute('''
                CREATE TABLE IF NOT EXISTS emt_trade_log (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    order_id TEXT,
                    symbol TEXT NOT NULL,
                    side TEXT NOT NULL,
                    price REAL NOT NULL,
                    quantity REAL NOT NULL,
                    amount REAL NOT NULL,
                    status TEXT NOT NULL,
                    message TEXT,
                    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
                )
            ''')
            c.execute('''
                INSERT INTO emt_trade_log
                (order_id, symbol, side, price, quantity, amount, status, message)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            ''', (str(order_id), symbol, side, price, quantity,
                  price * quantity, status, msg))
            conn.commit()
            conn.close()
        except Exception:
            pass

    @emt_bp.route('/api/emt/place_order', methods=['POST'])
    def api_place_order():
        """仿真盘下单。

        Body: {
            symbol: "601288",
            side: "buy"/"sell",
            price: 6.78,
            quantity: 100,
            order_type: "limit"/"market",   (默认 limit)
            confirm: true   (必须为 true 才执行)
        }
        """
        req = request.get_json(silent=True) or {}
        symbol = str(req.get('symbol', '')).strip()
        side = str(req.get('side', '')).strip()
        try:
            price = float(req.get('price', 0))
            quantity = int(req.get('quantity', 0))
        except (ValueError, TypeError):
            return jsonify({'code': 1, 'msg': 'price/quantity 必须为数字'}), 400
        order_type = req.get('order_type', 'limit')
        confirm = bool(req.get('confirm', False))

        # 参数校验
        if not symbol or side not in ('buy', 'sell'):
            return jsonify({'code': 1, 'msg': '参数错误：需要 symbol/side'}), 400
        if quantity <= 0 or quantity % 100 != 0:
            return jsonify({'code': 1, 'msg': 'A 股下单数量必须是 100 的整数倍'}), 400
        if order_type not in ('limit', 'market'):
            return jsonify({'code': 1, 'msg': 'order_type 必须为 limit/market'}), 400
        if order_type == 'limit' and price <= 0:
            return jsonify({'code': 1, 'msg': '限价单价格必须大于 0'}), 400
        if not confirm:
            return jsonify({'code': 1, 'msg': '必须传 confirm=true 才能执行下单'}), 400

        # 金额上限校验（市价单用现价估算）
        est_price = price
        if order_type == 'market':
            q = emt.quotes([symbol])
            if q.get('ok'):
                est_price = float((q['data'].get(symbol) or {}).get('price') or 0) or price
        amount = est_price * quantity
        max_amount = _get_max_order_amount()
        if amount > max_amount:
            if not math.isfinite(amount) or amount <= 0:
                return jsonify({'code': 1, 'msg': '金额计算异常'}), 400
            return jsonify({
                'code': 1,
                'msg': '单笔金额 %.2f 超过上限 %.2f' % (amount, max_amount)
            }), 400

        err = _check_gateway()
        if err:
            return err

        # 调用下单
        resp = emt.place_order(symbol, side, price, quantity, order_type)
        if not resp.get('ok'):
            _log_trade(symbol, side, price, quantity, '', 'failed', resp.get('error', ''))
            return jsonify({'code': 1, 'msg': resp.get('error', '下单失败')}), 500

        order = (resp.get('data') or {}).get('order') or {}
        _log_trade(symbol, side, order.get('price', price), quantity,
                   order.get('cl_ord_id', ''), 'submitted', '已提交掘金仿真端')
        return jsonify({'code': 0, 'msg': 'ok', 'data': resp['data']})

    @emt_bp.route('/api/emt/cancel_order', methods=['POST'])
    def api_cancel_order():
        """撤单。Body: {"order_id": "<cl_ord_id>"}"""
        req = request.get_json(silent=True) or {}
        order_id = req.get('order_id')
        if not order_id:
            return jsonify({'code': 1, 'msg': '缺少 order_id'}), 400
        err = _check_gateway()
        if err:
            return err
        resp = emt.cancel_order(order_id)
        if not resp.get('ok'):
            _log_trade('', '', 0, 0, order_id, 'cancel_failed', resp.get('error', ''))
            return jsonify({'code': 1, 'msg': resp.get('error', '撤单失败')}), 500
        _log_trade('', '', 0, 0, order_id, 'cancelled', '已撤单')
        return jsonify({'code': 0, 'msg': 'ok', 'data': resp['data']})

    @emt_bp.route('/api/emt/trade_log')
    def api_trade_log():
        """EMT 交易日志查询。"""
        if not get_db:
            return jsonify({'code': 0, 'data': []})
        try:
            conn = get_db()
            c = conn.cursor()
            c.execute('SELECT * FROM emt_trade_log ORDER BY created_at DESC LIMIT 100')
            rows = [dict(r) for r in c.fetchall()]
            conn.close()
            return jsonify({'code': 0, 'data': rows})
        except Exception as e:
            return jsonify({'code': 0, 'data': []})

    return emt_bp
