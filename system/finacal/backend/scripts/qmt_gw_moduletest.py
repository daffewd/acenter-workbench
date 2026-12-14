# -*- coding: utf-8 -*-
"""决定性实验：复制 qmt_gateway.py 的全部模块级代码，然后直接 connect。
不启动 socket server。如果 connect 失败，说明模块级代码是元凶。
"""
import sys
import os
import json
import time
import threading
import queue
import traceback
import random

QMT_SITE = r"D:\国金QMT交易端模拟\bin.x64\Lib\site-packages"
if QMT_SITE not in sys.path:
    sys.path.insert(0, QMT_SITE)

QMT_BIN = r"D:\国金QMT交易端模拟\bin.x64"
QMT_PATH = r"D:\国金QMT交易端模拟"
SESSION_ID = random.randint(10000, 99999)
ACCOUNT_ID = "39134967"
_write_lock = threading.Lock()
_local = threading.local()
_trader = None
_account = None
_connected = False
_connect_error = None

STOCK_BUY = 23
STOCK_SELL = 24
FIX_PRICE = 11
MARKET_PEER_PRICE_FIRST = 44

def _load_xtconstant():
    global STOCK_BUY, STOCK_SELL, FIX_PRICE, MARKET_PEER_PRICE_FIRST
    try:
        from xtquant import xtconstant as _XC
        STOCK_BUY = getattr(_XC, "STOCK_BUY", 23)
        STOCK_SELL = getattr(_XC, "STOCK_SELL", 24)
        FIX_PRICE = getattr(_XC, "FIX_PRICE", 11)
        MARKET_PEER_PRICE_FIRST = getattr(_XC, "MARKET_PEER_PRICE_FIRST", 44)
    except Exception:
        pass

def _emit(obj):
    pass

def _ok(req_id, data):
    pass

def _err(req_id, msg):
    pass

def _to_qmt_symbol(symbol):
    s = str(symbol).strip().upper()
    if "." in s:
        return s
    if s.isdigit() and len(s) == 6:
        if s.startswith(("60", "68", "11", "13", "50", "51", "52", "56")):
            return s + ".SH"
        return s + ".SZ"
    return s

def cmd_ping(req): pass
def cmd_connect(req): pass
def cmd_status(req): pass
def cmd_quotes(req): pass
def cmd_kline(req): pass
def cmd_kline_min(req): pass
def cmd_account(req): pass
def cmd_positions(req): pass
def cmd_orders(req): pass
def cmd_place_order(req): pass
def cmd_cancel_order(req): pass
def cmd_diag_account(req): pass

class _TradeCallback:
    def on_disconnected(self): pass
    def on_stock_order(self, order): pass
    def on_stock_trade(self, trade): pass
    def on_stock_position(self, position): pass
    def on_order_error(self, order_error): pass
    def on_cancel_error(self, cancel_error): pass
    def on_account_status(self, status): pass

_HANDLERS = {
    "ping": cmd_ping, "connect": cmd_connect, "status": cmd_status,
    "quotes": cmd_quotes, "kline": cmd_kline, "kline_min": cmd_kline_min,
    "account": cmd_account, "positions": cmd_positions, "orders": cmd_orders,
    "place_order": cmd_place_order, "cancel_order": cmd_cancel_order,
    "diag_account": cmd_diag_account,
}

_main_queue = queue.Queue()
GATEWAY_PORT = 57800

import socketserver

class _GatewayHandler(socketserver.StreamRequestHandler):
    def handle(self): pass

class _ThreadedTCPServer(socketserver.ThreadingTCPServer):
    allow_reuse_address = True
    daemon_threads = True

_server_shutdown = threading.Event()

# ===== 以上完全复制 qmt_gateway.py 模块级代码 =====

LOG = os.path.join(os.path.dirname(os.path.abspath(__file__)), "qmt_gw_moduletest.log")
def log(msg):
    with open(LOG, "a", encoding="utf-8") as f:
        f.write("[%s] %s\n" % (time.strftime("%H:%M:%S"), msg))

if __name__ == "__main__":
    open(LOG, "w").close()
    log("Python: %s, SESSION_ID=%s" % (sys.version.split()[0], SESSION_ID))
    log("active_threads=%s" % threading.active_count())

    from xtquant import xttrader
    from xtquant.xttype import StockAccount
    log("xttrader imported")

    path = os.path.join(QMT_PATH, "userdata_mini")
    t = xttrader.XtQuantTrader(path, SESSION_ID)
    t.start()
    t.register_callback(_TradeCallback())
    log("start + register_callback OK")

    ret = t.connect()
    log("connect 返回: %s" % ret)

    if ret == 0:
        time.sleep(2)
        statuses = t.query_account_status()
        log("account_status: %s 条" % (len(statuses) if statuses else 0))
        acc = StockAccount(ACCOUNT_ID, 'STOCK')
        asset = t.query_stock_asset(acc)
        if asset:
            log("资金: cash=%s total=%s" % (getattr(asset, 'cash', None), getattr(asset, 'total_asset', None)))
    t.stop()
    log("完成")
