# -*- coding: utf-8 -*-
"""验证：启动 socket server 子线程后，主线程 connect 是否失败。"""
import sys
import os
import time
import random
import threading
import queue
import socketserver

QMT_SITE = r"D:\国金QMT交易端模拟\bin.x64\Lib\site-packages"
if QMT_SITE not in sys.path:
    sys.path.insert(0, QMT_SITE)

QMT_PATH = r"D:\国金QMT交易端模拟"
ACCOUNT_ID = "39134967"
SESSION_ID = random.randint(10000, 99999)

LOG = os.path.join(os.path.dirname(os.path.abspath(__file__)), "qmt_test_with_server.log")
def log(msg):
    with open(LOG, "a", encoding="utf-8") as f:
        f.write("[%s] %s\n" % (time.strftime("%H:%M:%S"), msg))

class _Handler(socketserver.StreamRequestHandler):
    def handle(self):
        pass

class _Server(socketserver.ThreadingTCPServer):
    allow_reuse_address = True
    daemon_threads = True

class _CB:
    def on_disconnected(self): pass
    def on_stock_order(self, order): pass
    def on_stock_trade(self, trade): pass
    def on_stock_position(self, position): pass
    def on_order_error(self, order_error): pass
    def on_cancel_error(self, cancel_error): pass
    def on_account_status(self, status): pass

if __name__ == "__main__":
    open(LOG, "w").close()
    log("Python: %s, SESSION_ID=%s" % (sys.version.split()[0], SESSION_ID))

    # 启动 socket server 子线程
    server = _Server(("127.0.0.1", 57850), _Handler)
    server_thread = threading.Thread(target=server.serve_forever, name="socket-server", daemon=True)
    server_thread.start()
    log("socket server 已启动, active_threads=%s" % threading.active_count())

    # 主线程 connect
    from xtquant import xttrader
    from xtquant.xttype import StockAccount
    log("xttrader imported")

    path = os.path.join(QMT_PATH, "userdata_mini")
    t = xttrader.XtQuantTrader(path, SESSION_ID)
    t.start()
    t.register_callback(_CB())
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
    server.shutdown()
    log("完成")
