"""外网访问：把本机工作台通过反向隧道映射到公网（手机在外面也能连）。

三条路，按优先级自动选：
1. 命名隧道（固定域名）—— `~/.cloudflared/cert.pem` 与 `config.yml` 都在时使用，
   地址是配置里 ingress 的 hostname（例如 https://wb.flyff.cc.cd），重启不变。
2. cloudflared Quick Tunnel —— 没有命名隧道配置时用，地址随机
   （xxx.trycloudflare.com），每次启动都会变。
3. ssh（兜底）—— 只用 Windows 自带的 OpenSSH，连 localhost.run 的免费隧道。

隧道只是「把请求送进来」，鉴权仍然是 server.py 的网关说了算：带转发头的请求
一律按「非本机」处理，只放行 /m、/api/m/*、/static/mobile/*，桌面全功能不会
因为开了外网访问而暴露出去。
"""
import os
import re
import shutil
import subprocess
import threading
import time

BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
CLOUDFLARED_PATH = os.path.join(BASE_DIR, "data", "tools", "cloudflared.exe")

# 命名隧道（固定域名）放在用户目录，cloudflared 自身也用这个位置
CF_DIR = os.path.join(os.path.expanduser("~"), ".cloudflared")
CF_CERT = os.path.join(CF_DIR, "cert.pem")
CF_CONFIG = os.path.join(CF_DIR, "config.yml")

WINDOWS = os.name == "nt"
_NO_WINDOW = 0x08000000 if WINDOWS else 0        # CREATE_NO_WINDOW：别弹黑框

# 三条隧道各自在 stderr 里打印的地址格式（named 的地址直接由配置给出，不用匹配）
URL_RE = {
    "cloudflared": re.compile(r"https://[a-z0-9-]+\.trycloudflare\.com"),
    "named": re.compile(r"https://[a-z0-9.-]+"),
    "ssh": re.compile(r"https://[a-z0-9-]+\.lhr\.life"),
}

_lock = threading.Lock()
_proc = None
_reader = None
_state = {
    "running": False,
    "url": "",
    "ready": False,     # 公网地址是否已经能从外网真实连通
    "provider": "",
    "started_at": "",
    "error": "",
    "log": [],          # 最近几十行输出，排障用
}


def _set(**kwargs):
    with _lock:
        _state.update(kwargs)


def _append_log(line):
    line = (line or "").rstrip()
    if not line:
        return
    with _lock:
        _state["log"].append(line[:300])
        del _state["log"][:-40]


def _cloudflared_exe():
    if os.path.exists(CLOUDFLARED_PATH) and os.path.getsize(CLOUDFLARED_PATH) > 1024 * 1024:
        return CLOUDFLARED_PATH
    return shutil.which("cloudflared")


def named_config():
    """有命名隧道配置就返回 (config 路径, 固定地址)，否则 (None, "")。

    判定条件：cert.pem（授权凭证）与 config.yml 同时存在，且 config 里写了
    ingress 的 hostname。地址固定，重启不变，手机上填一次就够。
    """
    if not (os.path.exists(CF_CERT) and os.path.exists(CF_CONFIG)):
        return None, ""
    host = ""
    try:
        with open(CF_CONFIG, "r", encoding="utf-8") as f:
            for line in f:
                m = re.match(r"\s*-\s*hostname:\s*([A-Za-z0-9.-]+)", line)
                if m:
                    host = m.group(1).strip().lower()
                    break
    except Exception:                                       # noqa: BLE001
        return None, ""
    if not host:
        return None, ""
    return CF_CONFIG, "https://" + host


def _build_command(port):
    exe = _cloudflared_exe()
    cfg, _url = named_config()
    if exe and cfg:
        # 命名隧道：域名、DNS、凭证都在 Cloudflare 侧，命令里只给配置文件
        return "named", [
            exe, "--config", cfg, "tunnel", "run", "--protocol", "http2",
        ]
    if exe:
        return "cloudflared", [
            exe, "tunnel", "--url", "http://127.0.0.1:%d" % port,
            "--no-autoupdate", "--protocol", "http2",
        ]
    return "ssh", [
        "ssh", "-o", "StrictHostKeyChecking=accept-new",
        "-o", "ExitOnForwardFailure=yes",
        "-o", "ServerAliveInterval=30", "-o", "ServerAliveCountMax=3",
        "-R", "80:localhost:%d" % port,
        "nokey@localhost.run",
    ]


def _read_output(proc, provider):
    """读子进程输出：解析公网地址、留日志、进程退出时更新状态。"""
    pattern = URL_RE[provider]
    try:
        for raw in proc.stdout:
            line = (raw or "").strip()
            if not line:
                continue
            _append_log(line)
            if provider == "named":
                continue                    # 固定地址由配置给出，不从日志里猜
            m = pattern.search(line)
            if m and not _state.get("url"):
                _set(url=m.group(0))
    except Exception:                                       # noqa: BLE001
        pass
    code = proc.poll()
    with _lock:
        still_same = _proc is proc
        had_url = bool(_state["url"])
    if not still_same:
        return                                              # 是我们主动 stop 掉的
    _set(running=False, provider="", error="" if had_url else
         "隧道进程已退出（code=%s），请重试或改用 cloudflared" % code)


def _probe(url):
    """从本机以外打不到，但可以验证 Cloudflare 边缘是否已经把请求转回本地：
    打通就说明公网地址对外可用。绕开系统代理，否则会被本地代理返回假 502。"""
    import urllib.request
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    try:
        with opener.open(url + "/api/m/v2/ping", timeout=6) as resp:
            return 200 <= resp.status < 400
    except Exception:                                       # noqa: BLE001
        return False


def _wait_ready(url, seconds=45):
    """地址刚生成时 Cloudflare 还要建连，前十几秒访问会 1033；等到真通再返回。"""
    deadline = time.time() + seconds
    while time.time() < deadline:
        if not status()["running"]:
            return status()
        if _probe(url):
            _set(ready=True, error="")
            return status()
        time.sleep(2)
    _set(error="地址已生成，但 45 秒内仍未连通（网络受限），可点刷新再试")
    return status()


def status():
    with _lock:
        st = dict(_state)
        st["log"] = list(_state["log"][-12:])
    st["fixed"] = st["provider"] == "named"      # 固定域名（重启不变）
    proc = _proc
    if proc is not None and proc.poll() is not None and st["running"]:
        st["running"] = False
    if st["running"] and not st["ready"] and st["url"]:
        _recheck_async()            # 首次等待没打通时，后续刷新也能自动补上「已就绪」
    return st


_recheck_lock = threading.Lock()
_rechecking = False


def _recheck_async():
    """后台补一次连通性探测，避免一次 45 秒探测失败后就一直显示「边缘连接中」。"""
    global _rechecking
    with _recheck_lock:
        if _rechecking or not _state["running"] or _state["ready"] or not _state["url"]:
            return
        _rechecking = True

    def work():
        global _rechecking
        try:
            if _probe(_state["url"]):
                _set(ready=True, error="")
        finally:
            with _recheck_lock:
                _rechecking = False

    threading.Thread(target=work, name="tunnel-recheck", daemon=True).start()


def start(port):
    """启动隧道并等公网地址出现（最多 25 秒）。返回最新状态。"""
    global _proc, _reader
    with _lock:
        if _proc is not None and _proc.poll() is None and _state["url"]:
            return status()
    stop()                                                  # 先清掉残留进程

    provider, cmd = _build_command(port)
    fixed = named_config()[1] if provider == "named" else ""
    _set(running=True, url=fixed, ready=False, provider=provider, error="",
         started_at=time.strftime("%Y-%m-%d %H:%M:%S"), log=[])
    try:
        _proc = subprocess.Popen(
            cmd, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT, text=True, encoding="utf-8", errors="replace",
            bufsize=1, creationflags=_NO_WINDOW)
    except FileNotFoundError:
        _set(running=False, provider="", error="找不到 ssh / cloudflared，无法建立隧道")
        return status()
    except Exception as exc:                                # noqa: BLE001
        _set(running=False, provider="", error=str(exc)[:160])
        return status()

    _reader = threading.Thread(target=_read_output, args=(_proc, provider),
                               name="tunnel-reader", daemon=True)
    _reader.start()

    deadline = time.time() + 25
    while time.time() < deadline:
        st = status()
        if st["url"] or st["error"] or not st["running"]:
            break
        time.sleep(0.3)
    st = status()
    if st["url"] and st["running"]:
        return _wait_ready(st["url"])
    _set(error=st["error"] or "25 秒内没拿到公网地址，可看下面的原始输出")
    return status()


def stop():
    """停掉隧道（幂等）。"""
    global _proc, _reader
    proc, _proc = _proc, None
    _reader = None
    if proc is not None and proc.poll() is None:
        try:
            proc.terminate()
            proc.wait(timeout=3)
        except Exception:                                   # noqa: BLE001
            try:
                proc.kill()
            except Exception:                               # noqa: BLE001
                pass
    # 清掉历史遗留的 cloudflared：反复启停会在内存外留下孤儿进程
    # （之前后台同时跑过 20 多个，互相抢连接反而更慢）。只认这个 exe，不误伤别的。
    try:
        subprocess.run(["taskkill", "/F", "/IM", "cloudflared.exe"],
                       stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                       creationflags=_NO_WINDOW)
    except Exception:                                       # noqa: BLE001
        pass
    _set(running=False, url="", ready=False, provider="", error="", started_at="")
    return status()
