# -*- coding: utf-8 -*-
"""最小化网关：socket server + connect，定位 connect 失败原因。"""
import sys
import os
import json
import time
import random
import threading
import queue
import traceback
import socketserver

QMT_SITE = r"D:\国金QMT交易端模拟\bin.x64\Lib\site-packages"
if QMT_SITE not in sys.path:
    sys.path.insert(0, QMT_SITE)

QMT_PATH = r"D:\国金QMT交易端模拟"
SESSION_ID = random.randint(10000, 99999)
GATEWAY_PORT = 57801  # 用不同端口避免冲突

_trader = None
_account = None
_connected = False
_connect_error = None
ACCOUNT_ID = ""

LOG = os.path.join(os.path.dirname(os.path.abspath(__file__)), "qmt_gateway_min.log")
def log(msg):
    with open(LOG, "a", encoding="utf-8") as f:
        f.write("[%s] %s\n" % (time.strftime("%H:%M:%S"), msg))

_write_lock = threading.Lock()
_local = threading.local()
_main_queue = queue.Queue()


def _emit(obj):
    sock = getattr(_local, "sock", None)
    if sock is None:
        return
    line = json.dumps(obj, ensure_ascii=False, default=str) + "\n"
    try:
        with _write_lock:
            sock.write(line.encode("utf-8"))
            sock.flush()
    except Exception:
        pass


def _ok(req_id, data):
    _emit({"id": req_id, "ok": True, "data": data})


def _err(req_id, msg):
    _emit({"id": req_id, "ok": False, "error": msg})


class _TradeCallback:
    def on_disconnected(self): pass
    def on_stock_order(self, order): pass
    def on_stock_trade(self, trade): pass
    def on_stock_position(self, position): pass
    def on_order_error(self, order_error): pass
    def on_cancel_error(self, cancel_error): pass
    def on_account_status(self, status): pass


def cmd_connect(req):
    global _trader, _account, _connected, _connect_error, ACCOUNT_ID
    if _connected and _trader and _account:
        _ok(req["id"], {"connected": True, "account_id": ACCOUNT_ID})
        return
    try:
        from xtquant import xttrader
        from xtquant.xttype import StockAccount
    except Exception as e:
        _err(req["id"], "import 失败: %s" % e)
        return

    path = os.path.join(QMT_PATH, "userdata_mini")
    log("cmd_connect: session=%s, path=%s" % (SESSION_ID, path))
    _trader = xttrader.XtQuantTrader(path, SESSION_ID)
    _trader.start()
    _trader.register_callback(_TradeCallback())
    log("cmd_connect: start OK")

    ret = _trader.connect()
    log("cmd_connect: connect 返回 %s" % ret)
    if ret != 0:
        _err(req["id"], "connect 失败，返回 %s" % ret)
        try:
            _trader.stop()
        except Exception:
            pass
        _trader = None
        return

    time.sleep(3)
    if not ACCOUNT_ID:
        try:
            statuses = _trader.query_account_status() or []
            for s in statuses:
                aid = getattr(s, 'account_id', '')
                if aid:
                    ACCOUNT_ID = aid
                    break
        except Exception:
            pass
    if not ACCOUNT_ID:
        ACCOUNT_ID = "39134967"
    _account = StockAccount(ACCOUNT_ID, 'STOCK')
    _connected = True
    _ok(req["id"], {"connected": True, "account_id": ACCOUNT_ID, "session_id": SESSION_ID})


def cmd_ping(req):
    _ok(req["id"], {"pong": int(time.time() * 1000)})


def cmd_status(req):
    _ok(req["id"], {"connected": _connected, "account_id": ACCOUNT_ID})


_HANDLERS = {
    "ping": cmd_ping,
    "connect": cmd_connect,
    "status": cmd_status,
}


class _GatewayHandler(socketserver.StreamRequestHandler):
    def handle(self):
        _local.sock = self.wfile
        try:
            for line in self.rfile:
                line = line.strip()
                if not line:
                    continue
                try:
                    req = json.loads(line.decode("utf-8"))
                except Exception:
                    continue
                cmd = req.get("cmd")
                handler = _HANDLERS.get(cmd)
                if not handler:
                    _err(req.get("id", "_unknown"), "未知命令: %s" % cmd)
                    continue
                if cmd == "connect":
                    done = threading.Event()
                    _main_queue.put(("connect", req, _local.sock, done))
                    done.wait(timeout=90)
                    continue
                try:
                    handler(req)
                except Exception as e:
                    _err(req.get("id", "_error"), "handler 异常: %s" % traceback.format_exc())
        finally:
            _local.sock = None


class _ThreadedTCPServer(socketserver.ThreadingTCPServer):
    allow_reuse_address = True
    daemon_threads = True


def _main_loop():
    while True:
        try:
            item = _main_queue.get(timeout=1)
        except queue.Empty:
            continue
        if item is None:
            break
        cmd_name, req, sock, done = item
        _local.sock = sock
        try:
            if cmd_name == "connect":
                cmd_connect(req)
        except Exception as e:
            _err(req.get("id", "_error"), "主线程异常: %s" % traceback.format_exc())
        finally:
            _local.sock = None
            done.set()


def main():
    log("main: 启动，session=%s" % SESSION_ID)
    server = _ThreadedTCPServer(("127.0.0.1", GATEWAY_PORT), _GatewayHandler)
    sys.stderr.write("[qmt-gw-min] 监听 127.0.0.1:%s, session=%s\n" % (GATEWAY_PORT, SESSION_ID))
    sys.stderr.flush()
    server_thread = threading.Thread(target=server.serve_forever, name="socket-server", daemon=True)
    server_thread.start()
    try:
        _main_loop()
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
