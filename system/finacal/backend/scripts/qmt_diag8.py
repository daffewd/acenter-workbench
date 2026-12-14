# -*- coding: utf-8 -*-
"""模拟网关行为：_emit + stdin-reader 线程 + 主线程 connect。"""
import sys
import os
import json
import time
import threading
import queue
import random

QMT_SITE = r"D:\国金QMT交易端模拟\bin.x64\Lib\site-packages"
if QMT_SITE not in sys.path:
    sys.path.insert(0, QMT_SITE)

# 模块级别导入 xtconstant（和网关一样）
try:
    from xtquant import xtconstant as _XC
except Exception:
    _XC = None
STOCK_BUY = getattr(_XC, "STOCK_BUY", 23)
STOCK_SELL = getattr(_XC, "STOCK_SELL", 24)
FIX_PRICE = getattr(_XC, "FIX_PRICE", 11)
MARKET_PEER_PRICE_FIRST = getattr(_XC, "MARKET_PEER_PRICE_FIRST", 44)

QMT_PATH = r"D:\国金QMT交易端模拟"
ACCOUNT_ID = "39134967"
SESSION_ID = random.randint(10000, 99999)

_write_lock = threading.Lock()
_main_queue = queue.Queue()
LOG_FILE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "qmt_diag8.log")

def log(msg):
    with open(LOG_FILE, "a", encoding="utf-8") as f:
        f.write("[%s] %s\n" % (time.strftime("%H:%M:%S"), msg))

def _emit(obj):
    line = json.dumps(obj, ensure_ascii=False, default=str)
    with _write_lock:
        sys.stdout.write(line + "\n")
        sys.stdout.flush()

class _TradeCallback:
    def on_disconnected(self): pass
    def on_stock_order(self, order): pass
    def on_stock_trade(self, trade): pass
    def on_stock_position(self, position): pass
    def on_order_error(self, order_error): pass
    def on_cancel_error(self, cancel_error): pass
    def on_account_status(self, status): pass

def cmd_connect():
    from xtquant import xttrader
    try:
        from xtquant.xttype import StockAccount
    except ImportError:
        StockAccount = getattr(xttrader, "StockAccount", None)

    path = os.path.join(QMT_PATH, "userdata_mini")
    log("cmd_connect: session=%s, path=%s" % (SESSION_ID, path))

    t = xttrader.XtQuantTrader(path, SESSION_ID)
    t.start()
    t.register_callback(_TradeCallback())
    log("start + register_callback OK")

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

    t.stop()
    log("完成")

def _stdin_loop():
    for line in sys.stdin:
        line = line.strip()
        if not line:
            continue
        try:
            req = json.loads(line)
        except:
            continue
        if req.get("cmd") == "connect":
            _main_queue.put(req)

if __name__ == "__main__":
    open(LOG_FILE, "w").close()
    log("Python: %s, SESSION_ID=%s" % (sys.version.split()[0], SESSION_ID))

    # 模拟网关：_emit _start
    _emit({"id": "_start", "ok": True, "data": {
        "python": sys.version.split()[0],
        "qmt_path": QMT_PATH,
        "account_id": ACCOUNT_ID,
    }})
    log("_start emitted")

    # 启动 stdin-reader 线程
    t = threading.Thread(target=_stdin_loop, name="stdin-reader", daemon=True)
    t.start()
    log("stdin-reader 线程已启动")

    # 主线程循环
    log("主线程开始等待 connect 命令...")
    while True:
        try:
            req = _main_queue.get(timeout=1)
            log("收到 connect 命令")
            cmd_connect()
            break
        except queue.Empty:
            pass
