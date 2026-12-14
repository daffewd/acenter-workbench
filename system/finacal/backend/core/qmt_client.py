# -*- coding: utf-8 -*-
"""QMT 客户端封装（finacal 主进程侧）。

通过 TCP socket（127.0.0.1:57800）与独立运行的 QMT 网关进程通信。
网关用 QMT 自带 Python 3.6 跑，监听 socket，执行 xtquant 命令。

为什么网关必须独立运行（不作为 Flask 子进程）：
  TRAE 给 Flask 进程注入的 sandbox（Job Object）会限制子进程的系统 IPC
  访问，导致 xttrader.connect() 返回 -1。网关必须脱离 sandbox，由独立
  启动器（scripts/start_gw.py）启动。

使用方式：
  from core.qmt_client import qmt
  qmt.start()                  # 检测网关是否在线
  qmt.connect(account_id)      # 连接 QMT 客户端
  qmt.quotes(["600519"])       # 拉行情
  qmt.kline("600519", 30)      # 拉 K 线
  qmt.account()                # 查资金
  qmt.positions()              # 查持仓
  qmt.place_order(...)         # 下单
"""
import os
import json
import socket
import threading
import time

# 网关地址：本机直跑默认 127.0.0.1；Docker 容器内部署时通过环境变量
# QMT_GATEWAY_HOST=host.docker.internal 指向宿主机网关
GATEWAY_HOST = os.environ.get("QMT_GATEWAY_HOST", "127.0.0.1")
GATEWAY_PORT = int(os.environ.get("QMT_GATEWAY_PORT", "57800"))

# QMT 客户端 pythonw.exe 路径（供启动器使用）
QMT_PYTHON = r"D:\国金QMT交易端模拟\bin.x64\pythonw.exe"
# 网关脚本路径
GATEWAY_SCRIPT = os.path.join(
    os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
    "scripts", "qmt_gateway.py"
)


class QMTClient:
    """QMT 网关 socket 客户端（线程安全）。"""

    def __init__(self):
        self._lock = threading.Lock()
        self._started = False
        self._last_error = None

    # ─────────────────────────────────────────────
    # 网关连接管理
    # ─────────────────────────────────────────────

    def start(self):
        """检测网关是否在线（不启动网关，网关须由 start_gw.py 独立启动）。"""
        with self._lock:
            self._started = self._ping()
            if not self._started:
                self._last_error = "网关未启动，请先运行 scripts/start_gw.py 启动网关"
            else:
                self._last_error = None
            return self._started

    def _ping(self):
        resp = self._call("ping", timeout=3)
        return resp.get("ok") is True

    def is_started(self):
        """网关是否在线（返回缓存标志，_call 失败会清零）。"""
        return self._started

    def last_error(self):
        return self._last_error

    def stop(self):
        self._started = False

    # ─────────────────────────────────────────────
    # 命令调用（短连接：每次建立 TCP 连接，发请求读响应后关闭）
    # ─────────────────────────────────────────────

    def _call(self, cmd, args=None, timeout=20):
        req = {"id": "0", "cmd": cmd}
        if args:
            req["args"] = args
        data = json.dumps(req, ensure_ascii=False) + "\n"
        try:
            with socket.create_connection((GATEWAY_HOST, GATEWAY_PORT), timeout=timeout) as s:
                s.settimeout(timeout)
                s.sendall(data.encode("utf-8"))
                buf = b""
                while True:
                    chunk = s.recv(65536)
                    if not chunk:
                        break
                    buf += chunk
                    if b"\n" in buf:
                        break
                if not buf:
                    return {"ok": False, "error": "网关无响应"}
                line = buf.split(b"\n", 1)[0]
                return json.loads(line.decode("utf-8"))
        except (ConnectionRefusedError, ConnectionResetError, socket.timeout, OSError) as e:
            self._started = False
            self._last_error = "网关连接失败: %s" % e
            return {"ok": False, "error": self._last_error}
        except Exception as e:
            return {"ok": False, "error": "调用异常: %s" % e}

    # ─────────────────────────────────────────────
    # 业务封装
    # ─────────────────────────────────────────────

    def ping(self):
        return self._call("ping", timeout=5)

    def connect(self, account_id=""):
        return self._call("connect", {"account_id": account_id}, timeout=60)

    def status(self):
        return self._call("status", timeout=10)

    def quotes(self, symbols):
        return self._call("quotes", {"symbols": list(symbols)}, timeout=15)

    def kline(self, symbol, days=30):
        return self._call("kline", {"symbol": symbol, "days": days}, timeout=20)

    def kline_min(self, symbol, period="1m", days=1):
        return self._call("kline_min", {
            "symbol": symbol, "period": period, "days": days,
        }, timeout=20)

    def account(self):
        return self._call("account", timeout=15)

    def positions(self):
        return self._call("positions", timeout=15)

    def orders(self):
        return self._call("orders", timeout=15)

    def place_order(self, symbol, side, price, quantity, order_type="limit"):
        return self._call("place_order", {
            "symbol": symbol, "side": side, "price": float(price),
            "quantity": int(quantity), "order_type": order_type,
        }, timeout=15)

    def cancel_order(self, order_id):
        return self._call("cancel_order", {"order_id": order_id}, timeout=10)

    def diag_account(self):
        """诊断账户信息，列出所有可用账户。"""
        return self._call("diag_account", timeout=15)


# 单例
qmt = QMTClient()
