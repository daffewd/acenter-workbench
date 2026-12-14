# -*- coding: utf-8 -*-
"""
网络监控（netmon）· 独立服务入口 —— 纯标准库，零第三方依赖

- 与工作台解耦：独立进程、独立端口（58018），可从工作台 设置 → 应用管理 启停
- 前端：app/netmon/（原生 HTML/CSS/JS，本服务直接托管）
- 采集：网关 ICMP 延迟、外网 TCP 443 延迟（多目标取最小）、抖动/丢包、
        WiFi 信号与协商速率、代理状态（TUN / 系统代理 / 混合端口）、
        出口 IP（直连 + 走 7890 代理两条路径）
- 采样在后台线程完成（1s 一次），HTTP 接口只读缓存，保证页面 1s 轮询不卡

运行: python server.py   （由工作台按 app/apps.json 拉起）
"""
import ctypes
import json
import logging
import os
import socket
import struct
import subprocess
import threading
import time
import urllib.request
from collections import deque
from concurrent.futures import ThreadPoolExecutor
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlsplit

BASE = os.path.dirname(os.path.abspath(__file__))          # system/netmon
ROOT = os.path.dirname(os.path.dirname(BASE))              # gongzuotai
FRONTEND = os.path.join(ROOT, "app", "netmon")             # 前端目录
PORT = int(os.environ.get("PORT", "58018"))

PROXY_MIXED_PORT = 7890
# 探测目标分两组：国内直连 TCP 443；海外走本机 7890 发真实 HTTPS 请求，
# 这样在 TUN / 系统代理任意模式下都能量到「打开该站点的响应时延」。
DOMESTIC_TARGETS = [("223.5.5.5", 443), ("www.qq.com", 443), ("www.taobao.com", 443), ("www.baidu.com", 443)]
# 海外站点：走本机 7890 发真实 HTTPS 请求（含 TLS 与节点往返），
# 注意不能用 HTTP CONNECT 计时——FlClash 对任意域名都立即回 200，测不出真实延迟。
OVERSEAS_TARGETS = [
    ("www.google.com", "https://www.google.com/generate_204"),
    ("www.youtube.com", "https://www.youtube.com/favicon.ico"),
    ("github.com", "https://github.com/favicon.ico"),
    ("www.cloudflare.com", "https://www.cloudflare.com/cdn-cgi/trace"),
    ("api.openai.com", "https://api.openai.com/v1/models"),
    ("www.instagram.com", "https://www.instagram.com/favicon.ico"),
]
HISTORY_LEN = 180
NO_WINDOW = 0x08000000

logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(message)s",
                    datefmt="%Y-%m-%d %H:%M:%S")
logger = logging.getLogger("netmon")

MIME = {".html": "text/html; charset=utf-8", ".js": "application/javascript; charset=utf-8",
        ".css": "text/css; charset=utf-8", ".svg": "image/svg+xml", ".png": "image/png"}

# ══════════════════════════════════════════════════════════════════════════════
# 全局状态（后台线程只写、HTTP 只读，统一加锁）
# ══════════════════════════════════════════════════════════════════════════════
_LOCK = threading.Lock()
_HISTORY = deque(maxlen=HISTORY_LEN)      # [(ts, gw_ms, wan_ms)]，None 表示探测失败
_STATE = {
    "ts": 0,
    "gateway": {"ip": "", "latency": None},
    "wan": {"latency": None, "targets": []},
    "stats": {"jitter": None, "loss": 0.0, "samples": 0},
    "wifi": {"state": "unknown", "ssid": "", "signal": None, "rx": None, "tx": None,
             "channel": None, "band": "", "radio": ""},
    "proxy": {"mixed": False, "tun": False, "tun_gw": "", "sys_proxy": False, "sys_server": ""},
    "outbound": {"direct": None, "proxy": None, "ts": 0},
}

_OVERSEAS = {"ts": 0, "targets": []}      # 独立线程每 3s 更新，主采样直接复用

# ── ICMP（iphlpapi 的 IcmpSendEcho，免提权、免起进程、亚毫秒开销）────────────


class _IP_OPTION_INFORMATION(ctypes.Structure):
    _fields_ = [("Ttl", ctypes.c_ubyte), ("Tos", ctypes.c_ubyte), ("Flags", ctypes.c_ubyte),
                ("OptionsSize", ctypes.c_ubyte), ("OptionsData", ctypes.c_void_p)]


class _ICMP_ECHO_REPLY(ctypes.Structure):
    _fields_ = [("Address", ctypes.c_ulong), ("Status", ctypes.c_ulong),
                ("RoundTripTime", ctypes.c_ulong), ("DataSize", ctypes.c_ushort),
                ("Reserved", ctypes.c_ushort), ("Data", ctypes.c_void_p),
                ("Options", _IP_OPTION_INFORMATION)]


_icmp = ctypes.WinDLL("icmp.dll")
_icmp.IcmpCreateFile.restype = ctypes.c_void_p
_icmp.IcmpSendEcho.argtypes = [ctypes.c_void_p, ctypes.c_ulong, ctypes.c_void_p, ctypes.c_ushort,
                               ctypes.c_void_p, ctypes.c_void_p, ctypes.c_ulong, ctypes.c_ulong]
_icmp.IcmpSendEcho.restype = ctypes.c_ulong
_icmp.IcmpCloseHandle.argtypes = [ctypes.c_void_p]


def icmp_latency(host, timeout_ms=1000):
    try:
        addr = ctypes.c_ulong(int.from_bytes(socket.inet_aton(host), "little"))
    except OSError:
        return None
    handle = _icmp.IcmpCreateFile()
    if not handle:
        return None
    try:
        payload = ctypes.create_string_buffer(b"netmon-ping" * 3)
        reply = ctypes.create_string_buffer(len(payload) + 64)
        n = _icmp.IcmpSendEcho(handle, addr, payload, len(payload), None,
                               reply, len(reply), timeout_ms)
        if not n:
            return None
        rep = ctypes.cast(reply, ctypes.POINTER(_ICMP_ECHO_REPLY)).contents
        return int(rep.RoundTripTime) if rep.Status == 0 else None
    finally:
        _icmp.IcmpCloseHandle(handle)


# ── 基础探测 ────────────────────────────────────────────────────────────────
def tcp_latency(host, port=443, timeout=0.9):
    start = time.perf_counter()
    try:
        with socket.create_connection((host, port), timeout=timeout):
            return round((time.perf_counter() - start) * 1000, 1)
    except OSError:
        return None


def proxy_http_latency(url, timeout=8):
    """经 127.0.0.1:7890 发一次真实 HTTPS 请求，用 curl 的 time_starttransfer 计时（ms）。

    包含 DNS、节点往返、TLS 握手与首包，等于「打开该站点的响应时延」。
    不用 urllib：FlClash 混合端口对 CONNECT 是懒建立，Python 的 TLS 栈会握手失败，
    curl 则能正常工作。
    """
    curl = os.path.join(os.environ.get("SystemRoot", r"C:\Windows"), "System32", "curl.exe")
    try:
        p = subprocess.run([curl, "-s", "-o", "NUL", "-x", f"http://127.0.0.1:{PROXY_MIXED_PORT}",
                            "-m", str(timeout), "-w", "%{time_starttransfer} %{http_code}", url],
                           capture_output=True, timeout=timeout + 3, creationflags=NO_WINDOW)
        parts = p.stdout.decode("utf-8", "ignore").strip().split()
        # 只要拿到了真实 HTTP 状态码就算可达（401/403 也说明站点已回应）
        if len(parts) >= 2 and parts[1] != "000":
            return round(float(parts[0]) * 1000, 1)
        return None
    except Exception:
        return None


def _run(cmd, timeout=4):
    try:
        p = subprocess.run(cmd, capture_output=True, timeout=timeout, creationflags=NO_WINDOW)
        data = p.stdout
        for enc in ("utf-8", "gbk", "mbcs"):
            try:
                return data.decode(enc)
            except (UnicodeDecodeError, LookupError):
                continue
        return data.decode("utf-8", "ignore")
    except Exception:
        return ""


def detect_gateway():
    """从默认路由里取网关：0.0.0.0 掩码 0.0.0.0 那条，取 metric 最小的。"""
    best, best_metric = "", 10 ** 9
    for line in _run(["route", "print", "-4"]).splitlines():
        parts = line.split()
        if len(parts) >= 5 and parts[0] == "0.0.0.0" and parts[1] == "0.0.0.0":
            gw, metric = parts[2], parts[4]
            if gw == "On-link":
                continue
            try:
                metric = int(metric)
            except ValueError:
                continue
            if metric < best_metric:
                best, best_metric = gw, metric
    return best


def detect_proxy():
    """TUN 判定：默认路由网关落在 198.18.0.0/16（Clash/mihomo TUN 固定用这个网段）。

    系统代理从注册表读（HKCU，无需提权）。混合端口用 TCP connect 探测。
    """
    tun, tun_gw = False, ""
    for line in _run(["route", "print", "-4"]).splitlines():
        parts = line.split()
        if len(parts) >= 3 and parts[0] == "0.0.0.0" and parts[1] == "0.0.0.0":
            gw = parts[2]
            if gw.startswith("198.18.") or gw.startswith("198.19."):
                tun, tun_gw = True, gw
                break
    mixed = tcp_latency("127.0.0.1", PROXY_MIXED_PORT, timeout=0.25) is not None
    sys_proxy, sys_server = False, ""
    try:
        import winreg
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER,
                            r"Software\Microsoft\Windows\CurrentVersion\Internet Settings") as k:
            sys_proxy = bool(winreg.QueryValueEx(k, "ProxyEnable")[0])
            sys_server = winreg.QueryValueEx(k, "ProxyServer")[0]
    except Exception:
        pass
    return {"mixed": mixed, "tun": tun, "tun_gw": tun_gw,
            "sys_proxy": sys_proxy, "sys_server": sys_server}


def wifi_info():
    """解析 netsh 输出。系统语言不同键名也不同（英文 State / 中文 状态），
    所以每个字段都给一组别名；数值统一去掉 % 和单位。"""
    out = _run(["netsh", "wlan", "show", "interfaces"], timeout=5)
    aliases = {
        "state": ("state", "状态"),
        "ssid": ("ssid",),
        "signal": ("signal", "信号"),
        "rx": ("receive rate (mbps)", "接收速率(mbps)", "接收速率"),
        "tx": ("transmit rate (mbps)", "传输速率 (mbps)", "传输速率"),
        "channel": ("channel", "通道"),
        "band": ("band", "波段"),
        "radio": ("radio type", "无线电类型"),
    }

    fields = {}
    for line in out.splitlines():
        if ":" not in line:
            continue
        key, val = line.split(":", 1)
        fields[key.strip().lower()] = val.strip()

    def grab(name):
        for alias in aliases[name]:
            if alias in fields:
                return fields[alias]
        return ""

    def num(name):
        import re
        m = re.search(r"-?\d+(\.\d+)?", grab(name))
        return float(m.group()) if m else None

    state = grab("state").lower()
    return {
        "state": "connected" if state in ("connected", "已连接") else (state or "unknown"),
        "ssid": grab("ssid"),
        "signal": num("signal"),
        "rx": num("rx"),
        "tx": num("tx"),
        "channel": num("channel"),
        "band": grab("band"),
        "radio": grab("radio"),
    }


def fetch_exit_ip(via_proxy):
    """出口 IP + 归属地，数据源 api.ip.sb（国内可达；ip-api.com 直连会超时）。

    via_proxy=True 时经 127.0.0.1:7890；False 时强制不走代理。
    同样用 curl 而不是 urllib：Clash 的混合端口对 Python TLS 不友好。
    """
    if via_proxy and tcp_latency("127.0.0.1", PROXY_MIXED_PORT, timeout=0.3) is None:
        return {"ok": False, "error": "代理端口未监听"}
    curl = os.path.join(os.environ.get("SystemRoot", r"C:\Windows"), "System32", "curl.exe")
    cmd = [curl, "-s", "-m", "8"]
    cmd += ["-x", f"http://127.0.0.1:{PROXY_MIXED_PORT}"] if via_proxy else ["--noproxy", "*"]
    cmd.append("https://api.ip.sb/geoip")
    try:
        p = subprocess.run(cmd, capture_output=True, timeout=10, creationflags=NO_WINDOW)
        data = json.loads(p.stdout.decode("utf-8", "ignore"))
        return {"ok": True, "ip": data.get("ip"), "country": data.get("country"),
                "region": data.get("region"), "city": data.get("city"),
                "isp": data.get("isp") or data.get("organization"),
                "ts": int(time.time())}
    except Exception as e:
        return {"ok": False, "error": str(e)[:80]}


# ══════════════════════════════════════════════════════════════════════════════
# 后台采样
# ══════════════════════════════════════════════════════════════════════════════
def _compute_stats():
    items = list(_HISTORY)[-60:]
    if not items:
        return {"jitter": None, "loss": 0.0, "samples": 0}
    wan = [x[2] for x in items]
    ok = [v for v in wan if v is not None]
    loss = round((len(wan) - len(ok)) / len(wan) * 100, 1)
    jitter = None
    if len(ok) >= 2:
        diffs = [abs(ok[i] - ok[i - 1]) for i in range(1, len(ok))]
        jitter = round(sum(diffs) / len(diffs), 1)
    return {"jitter": jitter, "loss": loss, "samples": len(wan)}


def sampler_loop():
    pool = ThreadPoolExecutor(max_workers=8)
    while True:
        try:
            with _LOCK:
                gw_ip = _STATE["gateway"]["ip"]
            if not gw_ip:
                gw_ip = detect_gateway()
            gw = icmp_latency(gw_ip) if gw_ip else None

            targets = []
            futs = {pool.submit(tcp_latency, h, p): (h, p) for h, p in DOMESTIC_TARGETS}
            for fut, (h, p) in futs.items():
                targets.append({"host": h, "port": p, "group": "domestic",
                                "via": "direct", "latency": fut.result()})
            with _LOCK:
                targets.extend(json.loads(json.dumps(_OVERSEAS["targets"])))

            dom = [t["latency"] for t in targets if t["group"] == "domestic" and t["latency"] is not None]
            ovs = [t["latency"] for t in targets if t["group"] == "overseas" and t["latency"] is not None]
            wan = min(dom) if dom else None
            oversea = min(ovs) if ovs else None

            ts = int(time.time())
            with _LOCK:
                _HISTORY.append((ts, gw, wan, oversea))
                _STATE["ts"] = ts
                _STATE["gateway"] = {"ip": gw_ip, "latency": gw}
                _STATE["wan"] = {"latency": wan, "overseas": oversea, "targets": targets}
                _STATE["stats"] = _compute_stats()
        except Exception as e:
            logger.warning("sampler error: %s", e)
        time.sleep(1)


def overseas_loop():
    """海外站点独立探测：每 3s 一轮真实 HTTPS 请求（并行），结果供主采样复用。"""
    pool = ThreadPoolExecutor(max_workers=len(OVERSEAS_TARGETS))
    while True:
        try:
            with _LOCK:
                proxy_on = _STATE["proxy"]["mixed"]
            if proxy_on:
                pending = [(pool.submit(proxy_http_latency, url), name) for name, url in OVERSEAS_TARGETS]
                res = [{"host": name, "port": 443, "group": "overseas",
                        "via": "proxy", "latency": fut.result()} for fut, name in pending]
            else:
                res = [{"host": name, "port": 443, "group": "overseas",
                        "via": "none", "latency": None} for name, _ in OVERSEAS_TARGETS]
            with _LOCK:
                _OVERSEAS["targets"] = res
                _OVERSEAS["ts"] = int(time.time())
        except Exception as e:
            logger.warning("overseas error: %s", e)
        time.sleep(3)


def meta_loop():
    last_proxy = last_out = 0.0
    while True:
        try:
            wifi = wifi_info()
            with _LOCK:
                _STATE["wifi"] = wifi
            now = time.time()
            if now - last_proxy > 5:
                proxy = detect_proxy()
                with _LOCK:
                    _STATE["proxy"] = proxy
                last_proxy = now
            if now - last_out > 30:
                last_out = now
                direct, via = fetch_exit_ip(False), fetch_exit_ip(True)
                with _LOCK:
                    _STATE["outbound"] = {"direct": direct, "proxy": via, "ts": int(now)}
        except Exception as e:
            logger.warning("meta error: %s", e)
        time.sleep(2)


def status_snapshot():
    with _LOCK:
        snap = json.loads(json.dumps(_STATE))
        snap["history"] = [{"t": t, "gw": g, "wan": w, "ovs": o} for t, g, w, o in _HISTORY]
    return snap


# ══════════════════════════════════════════════════════════════════════════════
# HTTP
# ══════════════════════════════════════════════════════════════════════════════
def serve_file(handler, name):
    path = os.path.join(FRONTEND, name)
    if not os.path.isfile(path):
        handler.send_error(404)
        return
    with open(path, "rb") as f:
        content = f.read()
    ext = os.path.splitext(path)[1].lower()
    handler.send_response(200)
    handler.send_header("Content-Type", MIME.get(ext, "application/octet-stream"))
    handler.send_header("Cache-Control", "no-store")
    handler.send_header("Content-Length", str(len(content)))
    handler.end_headers()
    handler.wfile.write(content)


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, fmt, *args):
        if "/api/" in self.path and "status" not in self.path:
            logger.info("%s %s", self.command, self.path)

    def do_GET(self):
        path = urlsplit(self.path).path
        try:
            if path in ("/", "/index.html"):
                serve_file(self, "index.html")
            elif path in ("/app.js", "/style.css"):
                serve_file(self, path.lstrip("/"))
            elif path == "/api/health":
                self._json({"ok": True, "app": "netmon", "port": PORT})
            elif path == "/api/net/status":
                self._json(status_snapshot())
            else:
                self.send_error(404)
        except (BrokenPipeError, ConnectionResetError):
            pass

    def _json(self, obj):
        body = json.dumps(obj, ensure_ascii=False).encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Cache-Control", "no-store")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)


def main():
    threading.Thread(target=sampler_loop, name="sampler", daemon=True).start()
    threading.Thread(target=overseas_loop, name="overseas", daemon=True).start()
    threading.Thread(target=meta_loop, name="meta", daemon=True).start()
    server = ThreadingHTTPServer(("127.0.0.1", PORT), Handler)
    server.daemon_threads = True
    logger.info("netmon listening on http://127.0.0.1:%d", PORT)
    server.serve_forever()


if __name__ == "__main__":
    main()
