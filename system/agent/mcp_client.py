# -*- coding: utf-8 -*-
"""MCP（Model Context Protocol）客户端：把外部 MCP 工具接进个人智能体。

为什么自己写：
  - 只需要 stdio 传输 + initialize / tools/list / tools/call 三个方法，纯 JSON-RPC，
    不值得为此引入官方 SDK（会给这个零依赖项目再加一套 pydantic/anyio 依赖）；
  - 配置走 data/setting/mcp.json，默认空，不影响现有功能。

安全：
  - 默认 read_only=true：工具名命中写动词（write/create/delete/update/...）直接拒绝，
    需要显式把该 server 的 read_only 设为 false 才放行；
  - 不做自动安装（命令必须预先存在于 PATH），避免被配置劫持去下载执行未知包。
"""
import json
import os
import queue
import subprocess
import threading
import time

BASE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(os.path.dirname(BASE))
CONFIG = os.environ.get("AGENT_MCP_CONFIG") or os.path.join(
    ROOT, "data", "setting", "mcp.json")

PROTOCOL = "2025-06-18"
WRITE_WORDS = ("write", "create", "delete", "remove", "update", "rename", "move",
               "upload", "post", "send", "execute", "run", "install", "set_",
               "commit", "push", "drop", "insert")


def load_config():
    try:
        with open(CONFIG, "r", encoding="utf-8") as f:
            cfg = json.load(f)
        servers = cfg.get("servers") if isinstance(cfg, dict) else None
        return servers if isinstance(servers, dict) else {}
    except (OSError, ValueError):
        return {}


def _is_write_tool(name):
    low = str(name or "").lower()
    return any(w in low for w in WRITE_WORDS)


class Client:
    """一个 stdio MCP server 的连接。惰性启动，进程挂了下次调用自动重拉。"""

    def __init__(self, name, cfg):
        self.name = name
        self.cfg = cfg or {}
        self.proc = None
        self.lock = threading.Lock()
        self.lines = queue.Queue()
        self.seq = 0
        self.tools = []
        self.error = ""

    # ---- 进程生命周期
    def _reader(self):
        assert self.proc and self.proc.stdout
        for line in self.proc.stdout:
            line = line.strip()
            if line:
                self.lines.put(line)
        self.lines.put("")

    def _start(self):
        cmd = self.cfg.get("command")
        if not cmd:
            raise RuntimeError("未配置 command")
        args = [str(a) for a in (self.cfg.get("args") or [])]
        env = os.environ.copy()
        env.update({str(k): str(v) for k, v in (self.cfg.get("env") or {}).items()})
        cwd = self.cfg.get("cwd") or ROOT
        flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
        self.proc = subprocess.Popen(
            [str(cmd)] + args, cwd=cwd, env=env,
            stdin=subprocess.PIPE, stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL, creationflags=flags)
        threading.Thread(target=self._reader, daemon=True).start()
        self._rpc("initialize", {
            "protocolVersion": PROTOCOL,
            "capabilities": {},
            "clientInfo": {"name": "workbench-agent", "version": "1.0"},
        }, timeout=int(self.cfg.get("timeout") or 25))
        self._notify("notifications/initialized", {})

    def _alive(self):
        return self.proc is not None and self.proc.poll() is None

    def close(self):
        if self.proc and self.proc.poll() is None:
            try:
                self.proc.terminate()
            except OSError:
                pass
        self.proc = None

    # ---- JSON-RPC
    def _send(self, obj):
        assert self.proc and self.proc.stdin
        self.proc.stdin.write((json.dumps(obj, ensure_ascii=False) + "\n").encode("utf-8"))
        self.proc.stdin.flush()

    def _notify(self, method, params):
        self._send({"jsonrpc": "2.0", "method": method, "params": params})

    def _rpc(self, method, params, timeout=25):
        self.seq += 1
        rid = self.seq
        self._send({"jsonrpc": "2.0", "id": rid, "method": method, "params": params})
        deadline = time.time() + timeout
        while time.time() < deadline:
            try:
                line = self.lines.get(timeout=max(0.2, deadline - time.time()))
            except queue.Empty:
                break
            if line == "":
                break
            try:
                msg = json.loads(line)
            except ValueError:
                continue
            if msg.get("id") != rid:
                continue                       # 可能是服务端通知，忽略
            if msg.get("error"):
                raise RuntimeError((msg["error"] or {}).get("message") or "MCP 调用失败")
            return msg.get("result") or {}
        raise RuntimeError("MCP 超时或连接已断（%s）" % method)

    def ensure(self):
        with self.lock:
            if not self._alive():
                self.close()
                self._start()
            return True

    def list_tools(self):
        self.ensure()
        with self.lock:
            res = self._rpc("tools/list", {})
        items = res.get("tools") or []
        self.tools = [{"server": self.name, "name": t.get("name"),
                       "title": t.get("title") or t.get("name"),
                       "description": t.get("description") or "",
                       "schema": t.get("inputSchema") or {},
                       "read_only": bool(self.cfg.get("read_only", True))}
                      for t in items if t.get("name")]
        return self.tools

    def call(self, tool, arguments=None):
        self.ensure()
        if self.cfg.get("read_only", True) and _is_write_tool(tool):
            return {"ok": False,
                    "error": "该 MCP 工具可能产生写操作，已按只读策略拒绝；"
                             "确认安全后可在 mcp.json 把该 server 的 read_only 设为 false"}
        with self.lock:
            res = self._rpc("tools/call", {"name": tool,
                                           "arguments": arguments or {}})
        content = res.get("content") or []
        text = "\n".join(c.get("text") or "" for c in content
                         if isinstance(c, dict) and c.get("type") == "text").strip()
        return {"ok": not res.get("isError"), "text": text,
                "structured": res.get("structuredContent"), "raw": res}


_CLIENTS = {}
_CLIENTS_LOCK = threading.Lock()


def client(name):
    with _CLIENTS_LOCK:
        cfg = load_config().get(name)
        if not cfg:
            return None
        if name not in _CLIENTS:
            _CLIENTS[name] = Client(name, cfg)
        return _CLIENTS[name]


def servers():
    out = []
    for name, cfg in load_config().items():
        c = client(name)
        item = {"name": name, "enabled": bool(cfg.get("enabled", True)),
                "read_only": bool(cfg.get("read_only", True)),
                "command": cfg.get("command") or "",
                "tools": len(c.tools) if c else 0,
                "error": (c.error if c else "")}
        out.append(item)
    return out


def enabled_servers():
    return [n for n, c in load_config().items() if c.get("enabled", True)]


def allowed_paths():
    """配置里出现的本地目录（filesystem 类 server 的入参），给提示词用。"""
    out = []
    for cfg in load_config().values():
        for a in cfg.get("args") or []:
            if isinstance(a, str) and os.path.isabs(a) and os.path.isdir(a) \
                    and a not in out:
                out.append(a)
    return out


def list_tools(server=""):
    """汇总各 server 的工具；单个 server 失败只记错误，不影响其它。"""
    names = [server] if server else enabled_servers()
    out, errors = [], {}
    for n in names:
        c = client(n)
        if not c:
            errors[n] = "未配置"
            continue
        try:
            out.extend(c.list_tools())
        except Exception as exc:                                  # noqa: BLE001
            c.error = str(exc)[:160]
            errors[n] = c.error
    return {"ok": True, "items": out, "errors": errors}


def call(qualified, arguments=None):
    """qualified 形如 mcp.<server>.<tool>。"""
    parts = str(qualified or "").split(".")
    if len(parts) < 3 or parts[0] != "mcp":
        return {"ok": False, "error": "工具名应形如 mcp.<server>.<tool>"}
    server, tool = parts[1], ".".join(parts[2:])
    c = client(server)
    if not c:
        return {"ok": False, "error": "未配置的 MCP server: %s" % server}
    try:
        res = c.call(tool, arguments)
    except Exception as exc:                                      # noqa: BLE001
        c.error = str(exc)[:160]
        return {"ok": False, "error": c.error}
    res["tool"] = qualified
    return res
