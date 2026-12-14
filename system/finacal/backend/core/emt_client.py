# -*- coding: utf-8 -*-
"""东财掘金（EMT）客户端封装（finacal 主进程侧）。

通过 TCP socket 与独立运行的东财网关进程（scripts/emt_gateway.py，
venv_emt Python 3.8 + gm SDK，监听 57801）通信。

网关启动方式（宿主机）：
  finacal\\venv_emt\\Scripts\\pythonw.exe finacal\\scripts\\emt_gateway.py

使用方式：
  from core.emt_client import emt
  emt.ping()                  # 健康检查
  emt.status()                # 连接状态
  emt.quotes(["601288"])      # 拉行情
  emt.account()               # 查资金
  emt.positions()             # 查持仓
  emt.orders()                # 查委托（网关会话缓存）
  emt.place_order(...)        # 下单
  emt.cancel_order(...)       # 撤单
"""
import os
import json
import socket
import threading

# 网关地址：本机直跑默认 127.0.0.1；Docker 容器内部署时通过环境变量
# EMT_GATEWAY_HOST=host.docker.internal 指向宿主机网关
GATEWAY_HOST = os.environ.get("EMT_GATEWAY_HOST", "127.0.0.1")
GATEWAY_PORT = int(os.environ.get("EMT_GATEWAY_PORT", "57801"))


class EMTClient:
    """东财网关 socket 客户端（线程安全，短连接）。"""

    def __init__(self):
        self._lock = threading.Lock()
        self._last_error = None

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
            self._last_error = "网关连接失败: %s" % e
            return {"ok": False, "error": self._last_error,
                    "hint": "东财网关未启动，请运行 finacal\\venv_emt\\Scripts\\pythonw.exe "
                            "finacal\\scripts\\emt_gateway.py"}
        except Exception as e:
            return {"ok": False, "error": "调用异常: %s" % e}

    def last_error(self):
        return self._last_error

    # ─────────────────────────────────────────────
    # 业务封装
    # ─────────────────────────────────────────────

    def ping(self):
        return self._call("ping", timeout=5)

    def status(self):
        return self._call("status", timeout=15)

    def quotes(self, symbols):
        return self._call("quotes", {"symbols": list(symbols)}, timeout=15)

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
        return self._call("cancel_order", {"order_id": order_id}, timeout=15)


# 单例
emt = EMTClient()
