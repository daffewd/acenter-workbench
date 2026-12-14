# -*- coding: utf-8 -*-
"""东财 EMT 极速柜台客户端（finacal 主进程侧）。

通过 TCP socket 与独立运行的 emtfast_gateway.py（纯 ctypes 驱动
emt_trader_api_c.dll，监听 57802）通信。

⚠️ 与传统「东财掘金」emt_client.py（57801 / gm SDK）是两套东西，别混：
  - emt_client.py   : 掘金 Goldminer3 仿真/实盘，Python 3.8 + gm SDK
  - emtfast_client  : 东财证券 EMT 极速柜台 C API（本文件）

使用方式：
  from core.emtfast_client import emtfast
  emtfast.status()                     # 网关 + 登录状态
  emtfast.ensure_gateway()             # 拉起网关进程（幂等）
  emtfast.connect(cfg)                 # 登录柜台
  emtfast.asset() / positions() / orders() / trades()
  emtfast.insert_order(...) / cancel_order(...)

配置存 backend/data/emtfast.json（含密码明文，仓库 .gitignore 应覆盖 data/）。
"""
import json
import os
import socket
import subprocess
import sys
import threading
import time

GATEWAY_HOST = os.environ.get("EMTFAST_GATEWAY_HOST", "127.0.0.1")
GATEWAY_PORT = int(os.environ.get("EMTFAST_GATEWAY_PORT", "57802"))

_BACKEND_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
_DATA_DIR = os.path.join(_BACKEND_DIR, "data")
CONF_PATH = os.path.join(_DATA_DIR, "emtfast.json")
GATEWAY_SCRIPT = os.path.join(_BACKEND_DIR, "scripts", "emtfast_gateway.py")
_ERR_LOG = os.path.join(_BACKEND_DIR, "scripts", "emtfast_gateway_stderr.log")
_PID_FILE = os.path.join(_BACKEND_DIR, "scripts", "emtfast_gateway.pid")

DEFAULT_CONF = {
    "host": "",
    "port": 0,
    "user": "",
    "password": "",
    "client_id": 1,
    "sock_type": 1,            # 1=TCP（仿真测试环境必须用 TCP）
    "max_order_amount": 500000.0,
    "updated_at": "",
}


def load_conf():
    """读配置。缺字段用默认值补，不抛异常。"""
    conf = dict(DEFAULT_CONF)
    try:
        with open(CONF_PATH, encoding="utf-8") as f:
            conf.update(json.load(f) or {})
    except Exception:
        pass
    return conf


def save_conf(patch):
    """合并写配置（只接受白名单字段）。返回合并后的配置。"""
    conf = load_conf()
    for k in DEFAULT_CONF:
        if k in patch:
            conf[k] = patch[k]
    conf["updated_at"] = time.strftime("%Y-%m-%d %H:%M:%S")
    os.makedirs(_DATA_DIR, exist_ok=True)
    tmp = CONF_PATH + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(conf, f, ensure_ascii=False, indent=2)
    os.replace(tmp, CONF_PATH)
    return conf


class EMTFastClient:
    """EMT 网关 socket 客户端（短连接，线程安全）。"""

    def __init__(self):
        self._lock = threading.Lock()
        self._last_error = None

    # ── 底层通信 ──────────────────────────────
    def _call(self, cmd, args=None, timeout=30):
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
            self._last_error = str(e)
            return {"ok": False, "error": "网关不可达（%s）：%s" % (GATEWAY_HOST + ":" + str(GATEWAY_PORT), e)}

    def _simple(self, cmd, args=None, timeout=30):
        with self._lock:
            resp = self._call(cmd, args, timeout)
        return resp

    # ── 业务命令 ──────────────────────────────
    def ping(self):
        return self._simple("ping", timeout=3)

    def status(self):
        return self._simple("status", timeout=5)

    def connect(self, conf=None, timeout=90):
        """登录柜台。Login 是同步阻塞调用，超时给足（实测错地址 2.6s 返回，正常几秒）。"""
        c = conf or load_conf()
        missing = [k for k in ("host", "port", "user") if not c.get(k)]
        if missing:
            return {"ok": False, "error": "缺少配置项：%s" % "、".join(missing)}
        return self._simple("connect", {
            "host": c["host"], "port": int(c["port"]), "user": c["user"],
            "password": c.get("password") or "",
            "client_id": int(c.get("client_id") or 1),
            "sock_type": int(c.get("sock_type") or 1),
        }, timeout=timeout)

    def disconnect(self):
        return self._simple("disconnect", timeout=15)

    def asset(self):
        return self._simple("asset", timeout=25)

    def positions(self):
        return self._simple("positions", timeout=25)

    def orders(self):
        return self._simple("orders", timeout=25)

    def trades(self):
        return self._simple("trades", timeout=25)

    def insert_order(self, ticker, side, price, quantity, market=0, business_type=0):
        return self._simple("insert_order", {
            "ticker": ticker, "side": int(side), "price": float(price),
            "quantity": int(quantity), "market": int(market),
            "business_type": int(business_type),
        }, timeout=25)

    def cancel_order(self, order_emt_id):
        return self._simple("cancel_order", {"order_emt_id": int(order_emt_id)}, timeout=25)

    # ── 网关进程管理 ──────────────────────────
    def gateway_port_open(self, timeout=1.0):
        try:
            with socket.create_connection((GATEWAY_HOST, GATEWAY_PORT), timeout=timeout):
                return True
        except Exception:
            return False

    def ensure_gateway(self, wait_sec=25):
        """拉起网关进程（幂等）。返回 (ok, msg)。

        用 sys.executable（backend 的解释器，3.13）跑脚本 —— 本网关只依赖
        标准库 ctypes，不需要 QMT/掘金那种带 SDK 的专用 venv。
        DETACHED_PROCESS + CREATE_NEW_PROCESS_GROUP，避免父进程退出时被回收。
        """
        if self.gateway_port_open():
            return True, "网关已在运行"
        if not os.path.exists(GATEWAY_SCRIPT):
            return False, "网关脚本不存在：%s" % GATEWAY_SCRIPT
        py = sys.executable
        env = dict(os.environ)
        env.pop("SBOX_SHARED_DATA_NAME", None)
        env["PYTHONUTF8"] = "1"
        flags = 0x00000008 | 0x00000200        # DETACHED_PROCESS | CREATE_NEW_PROCESS_GROUP
        try:
            os.makedirs(os.path.dirname(_ERR_LOG), exist_ok=True)
            with open(_ERR_LOG, "a", encoding="utf-8") as fp:
                fp.write("\n==== start emtfast_gateway %s (py=%s) ====\n"
                         % (time.strftime("%Y-%m-%d %H:%M:%S"), py))
                fp.flush()
                kw = dict(stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                          stderr=fp, cwd=_BACKEND_DIR, env=env)
                try:
                    proc = subprocess.Popen([py, GATEWAY_SCRIPT],
                                            creationflags=flags | 0x01000000, **kw)
                except Exception:
                    proc = subprocess.Popen([py, GATEWAY_SCRIPT], creationflags=flags, **kw)
        except Exception as e:
            return False, "网关启动失败：%s" % e
        try:
            with open(_PID_FILE, "w") as f:
                f.write(str(proc.pid))
        except Exception:
            pass
        deadline = time.time() + max(int(wait_sec), 3)
        while time.time() < deadline:
            if self.gateway_port_open():
                return True, "网关已拉起（PID %s）" % proc.pid
            if proc.poll() is not None:
                return False, "网关进程已退出 code=%s，见 scripts/emtfast_gateway_stderr.log" % proc.returncode
            time.sleep(0.4)
        return False, "网关启动后 %ds 内未监听 %d" % (wait_sec, GATEWAY_PORT)


emtfast = EMTFastClient()
