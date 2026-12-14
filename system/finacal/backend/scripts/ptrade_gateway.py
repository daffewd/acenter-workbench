# -*- coding: utf-8 -*-
"""ptrade 网关：恒生 PTrade 量化交易接入（2026-09-02 新建，接入骨架）。

与 qmt_gateway.py / emt_gateway.py 协议一致：每行一个 JSON 请求，每行一个 JSON 响应。
本网关是「桥」：finacal 主进程（或手工测试）连本网关 57802，本网关再转发给
ptrade 端 agent（ptrade_agent.py，需在 PTrade 客户端内置 Python 的研究/策略环境里运行，
它反向 TCP 连入本网关 57803）。ptrade 的交易 API 只存在于 PTrade 客户端进程内，
无法像 xtquant / gm SDK 那样从外部直接调用，因此必须有一个跑在客户端里的 agent。

协议（finacal -> 网关，与 qmt/emt 一致）：
  请求：{"id": "<uuid>", "cmd": "<command>", "args": {...}}
  响应：{"id": "<uuid>", "ok": true/false, "data": ..., "error": "..."}

支持命令：
  - ping                      健康检查（不依赖 ptrade 端）
  - status                    agent 连接状态
  - connect                   触发 agent 侧登录/连接校验
  - quotes   args.symbols     批量实时行情
  - kline    args.symbol      日K线
  - account                   账户资金
  - positions                 持仓
  - orders                    当日委托
  - trades                    当日成交
  - place_order  args.symbol / side / price / quantity / order_type
  - cancel_order args.order_id

agent 协议（agent -> 网关，同一 JSON-lines 格式，复用 57803）：
  agent 首包发 {"id":"", "cmd":"_hello", "args":{"account":"<资金账号>"}}
  网关回应 {"id":"", "ok":true}；之后网关把 finacal 的请求原文转发给 agent，
  把 agent 的响应原样回给对应的 finacal 连接（按 id 匹配）。

启动：python ptrade_gateway.py   （纯标准库，任何 Python 3.8+ 均可）
"""
import socket
import socketserver
import threading
import json
import time
import os
import sys

FINACAL_PORT = int(os.environ.get("PTRADE_GW_PORT", "57802"))   # finacal / 测试客户端连这里
AGENT_PORT = int(os.environ.get("PTRADE_AGENT_PORT", "57803"))  # ptrade 客户端内 agent 连这里

_write_lock = threading.Lock()
_state_lock = threading.Lock()
_agent_sock = None           # ptrade 端 agent 的 socket
_agent_account = None
_pending = {}                 # req_id -> (finacal wfile, event)；agent 响应按 id 回填
_pending_lock = threading.Lock()


def log(msg):
    sys.stderr.write("[%s] %s\n" % (time.strftime("%Y-%m-%d %H:%M:%S"), msg))
    sys.stderr.flush()


def _send_line(wfile, obj):
    data = json.dumps(obj, ensure_ascii=False) + "\n"
    with _write_lock:
        wfile.write(data.encode("utf-8"))
        wfile.flush()


def _send_agent(obj):
    """向 ptrade 端 agent 发一行 JSON（agent 连接直接用 socket sendall，避免 makefile 缓冲坑）。"""
    data = json.dumps(obj, ensure_ascii=False) + "\n"
    with _state_lock:
        sock = _agent_sock
    if sock is None:
        return False
    try:
        sock.sendall(data.encode("utf-8"))
        return True
    except Exception:
        return False


def agent_online():
    with _state_lock:
        return _agent_sock is not None


def wait_agent_response(req_id, timeout=30):
    """把请求转给 agent 并等待其响应（按 id 回填）。"""
    if not agent_online():
        return {"ok": False, "error": "ptrade 端未连接（请先在 PTrade 客户端里运行 ptrade_agent.py）"}
    ev = threading.Event()
    with _pending_lock:
        _pending[req_id] = ev
    try:
        ok = ev.wait(timeout)
        if ok and req_id in _pending_result:
            return _pending_result.pop(req_id)
        return {"ok": False, "error": "agent 响应超时（%ss）" % timeout}
    finally:
        with _pending_lock:
            _pending.pop(req_id, None)
            _pending_result.pop(req_id, None)


_pending_result = {}


class FinacalHandler(socketserver.StreamRequestHandler):
    """finacal 主进程 / 手工测试客户端的连接。"""

    def handle(self):
        log("finacal 连入: %s" % (self.client_address,))
        for raw in self.rfile:
            line = raw.decode("utf-8", "replace").strip()
            if not line:
                continue
            try:
                req = json.loads(line)
            except Exception as e:
                _send_line(self.wfile, {"id": "", "ok": False, "error": "bad json: %s" % e})
                continue
            rid = req.get("id", "")
            cmd = req.get("cmd", "")
            if cmd == "ping":
                _send_line(self.wfile, {"id": rid, "ok": True, "data": {
                    "pong": time.time(), "agent_online": agent_online()}})
            elif cmd == "status":
                _send_line(self.wfile, {"id": rid, "ok": True, "data": {
                    "agent_online": agent_online(), "account": _agent_account,
                    "agent_port": AGENT_PORT}})
            elif cmd == "connect":
                # 连接校验实际发生在 agent 侧（ptrade 客户端内登录态天然存在），
                # 这里只透传给 agent 做一次 account 查询
                if not agent_online():
                    _send_line(self.wfile, {"id": rid, "ok": False,
                                            "error": "ptrade 端未连接，请在 PTrade 客户端里运行 ptrade_agent.py"})
                else:
                    _send_agent({"id": rid, "cmd": cmd, "args": req.get("args") or {}})
                    r = wait_agent_response(rid)
                    _send_line(self.wfile, r)
            else:
                # quotes/kline/account/positions/orders/trades/place_order/cancel_order
                # 全部透传给 ptrade agent
                if not agent_online():
                    _send_line(self.wfile, {"id": rid, "ok": False,
                                            "error": "ptrade 端未连接，请在 PTrade 客户端里运行 ptrade_agent.py"})
                    continue
                _send_agent({"id": rid, "cmd": cmd, "args": req.get("args") or {}})
                r = wait_agent_response(rid, timeout=60)
                _send_line(self.wfile, r)


class AgentHandler(socketserver.StreamRequestHandler):
    """ptrade 客户端内 agent 的反向连入。"""

    def handle(self):
        global _agent_sock, _agent_account
        log("agent 连入: %s" % (self.client_address,))
        hello_seen = False
        for raw in self.rfile:
            line = raw.decode("utf-8", "replace").strip()
            if not line:
                continue
            try:
                msg = json.loads(line)
            except Exception:
                continue
            if not hello_seen:
                # 首包必须是 _hello
                if msg.get("cmd") == "_hello":
                    with _state_lock:
                        _agent_sock = self.connection
                        _agent_account = (msg.get("args") or {}).get("account", "")
                    hello_seen = True
                    _send_line(self.wfile, {"id": "", "ok": True})
                    log("agent 就绪, account=%s" % _agent_account)
                else:
                    _send_line(self.wfile, {"id": msg.get("id", ""), "ok": False,
                                            "error": "agent 首包必须是 _hello"})
                continue
            # agent 对 finacal 请求的响应：按 id 回填
            rid = msg.get("id", "")
            with _pending_lock:
                ev = _pending.pop(rid, None)
                if ev is not None:
                    _pending_result[rid] = msg
            if ev is not None:
                ev.set()

        # agent 断开
        with _state_lock:
            _agent_sock = None
        log("agent 断开")


class Server(socketserver.ThreadingTCPServer):
    allow_reuse_address = True
    daemon_threads = True


def main():
    finacal_srv = Server(("127.0.0.1", FINACAL_PORT), FinacalHandler)
    agent_srv = Server(("127.0.0.1", AGENT_PORT), AgentHandler)
    threading.Thread(target=finacal_srv.serve_forever, daemon=True).start()
    log("监听 127.0.0.1:%d（finacal 端）、127.0.0.1:%d（ptrade agent 端）" % (FINACAL_PORT, AGENT_PORT))
    agent_srv.serve_forever()


if __name__ == "__main__":
    main()
