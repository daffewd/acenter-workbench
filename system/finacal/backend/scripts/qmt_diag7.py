# -*- coding: utf-8 -*-
"""测试：在 subprocess.PIPE 环境下 connect 是否成功。"""
import sys
import os
import time
import threading

QMT_SITE = r"D:\国金QMT交易端模拟\bin.x64\Lib\site-packages"
if QMT_SITE not in sys.path:
    sys.path.insert(0, QMT_SITE)

ACCOUNT_ID = "39134967"
LOG_FILE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "qmt_diag7.log")

def log(msg):
    with open(LOG_FILE, "a", encoding="utf-8") as f:
        f.write("[%s] %s\n" % (time.strftime("%H:%M:%S"), msg))

if __name__ == "__main__":
    # 清空日志
    open(LOG_FILE, "w").close()

    log("Python: %s" % sys.version)
    log("stdout type: %s" % type(sys.stdout))
    log("stdin type: %s" % type(sys.stdin))
    log("stdout fileno: %s" % (sys.stdout.fileno() if hasattr(sys.stdout, 'fileno') else 'N/A'))
    log("isatty stdout: %s" % (sys.stdout.isatty() if hasattr(sys.stdout, 'isatty') else 'N/A'))

    from xtquant import xttrader
    from xtquant.xttype import StockAccount

    path = os.path.join(r"D:\国金QMT交易端模拟", "userdata_mini")
    session = 7777
    log("session=%s, path=%s" % (session, path))

    t = xttrader.XtQuantTrader(path, session)
    t.start()
    log("start OK")

    # 加 register_callback（和网关一样）
    class CB:
        def on_disconnected(self): pass
        def on_stock_order(self, order): pass
        def on_stock_trade(self, trade): pass
        def on_stock_position(self, position): pass
        def on_order_error(self, order_error): pass
        def on_cancel_error(self, cancel_error): pass
        def on_account_status(self, status): pass
    t.register_callback(CB())
    log("register_callback OK")

    ret = t.connect()
    log("connect 返回: %s" % ret)

    if ret == 0:
        time.sleep(3)
        statuses = t.query_account_status()
        log("query_account_status: %s 条" % (len(statuses) if statuses else 0))

        acc = StockAccount(ACCOUNT_ID, 'STOCK')
        asset = t.query_stock_asset(acc)
        if asset:
            log("资金: cash=%s total=%s" % (getattr(asset, 'cash', None), getattr(asset, 'total_asset', None)))
        else:
            log("query_stock_asset: None")

    t.stop()
    log("完成")

    # 通过 stdout 输出一行（模拟网关通信）
    sys.stdout.write('{"done": true}\n')
    sys.stdout.flush()
