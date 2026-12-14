# -*- coding: utf-8 -*-
"""
电视遥控（tvremote）· 独立服务入口 —— 纯标准库，零第三方依赖

- 通过 ADB over TCP 直接给小米电视发按键（KEYCODE_*），等价于物理遥控器
- 前端：app/tvremote/（原生 HTML/CSS/JS，本服务直接托管）
- 配置：data/tvremote/config.json（电视 IP / 端口 / adb 路径）

设计要点：
1) **按键低延迟**：不为每次按键起一个 adb 进程 —— 那是 1.5~3s（adbd 每次都要握手）。
   改为常驻一条 `adb shell` 管道，按键只是往里写一行，实测 30~120ms。
2) **状态不卡 UI**：dumpsys 很慢（1~3s），放后台线程每 4s 刷新一次，HTTP 只读缓存。
3) **截图慢是物理限制**：这台电视 adbd 传输约 0.2MB/s，一张 1080p PNG 要 15~20s。
   故截图做成异步任务（后台跑），前端轮询状态，绝不阻塞按键。
   注意：HDMI 信号源等硬件叠加层 screencap 抓不到，会是全黑 —— 这是系统层面的，不是 bug。

运行: python server.py   （由工作台按 app/apps.json 拉起）
"""
import json
import logging
import os
import shutil
import subprocess
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlsplit, parse_qs

BASE = os.path.dirname(os.path.abspath(__file__))            # system/tvremote
ROOT = os.path.dirname(os.path.dirname(BASE))                # gongzuotai
FRONTEND = os.path.join(ROOT, "app", "tvremote")             # 前端目录
DATA = os.path.join(ROOT, "data", "tvremote")                # 配置与截图缓存
CONFIG_PATH = os.path.join(DATA, "config.json")
SHOT_PATH = os.path.join(DATA, "shot.png")
PORT = int(os.environ.get("PORT", "58020"))

NO_WINDOW = 0x08000000

logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(message)s",
                    datefmt="%Y-%m-%d %H:%M:%S")
logger = logging.getLogger("tvremote")
# pythonw 启动时 sys.stderr 是 None，控制台 handler 会静默失效 —— 必须再挂一个文件 handler
try:
    os.makedirs(DATA, exist_ok=True)
    _fh = logging.FileHandler(os.path.join(DATA, "_server.log"), encoding="utf-8")
    _fh.setFormatter(logging.Formatter("%(asctime)s [%(levelname)s] %(message)s",
                                       datefmt="%Y-%m-%d %H:%M:%S"))
    logger.addHandler(_fh)
except Exception:
    pass

MIME = {".html": "text/html; charset=utf-8", ".js": "application/javascript; charset=utf-8",
        ".css": "text/css; charset=utf-8", ".svg": "image/svg+xml", ".png": "image/png",
        ".ico": "image/x-icon"}

# ══════════════════════════════════════════════════════════════════════════════
# 按键表（ADB KEYCODE，实测自 MiTV4-ANSM0）
# ══════════════════════════════════════════════════════════════════════════════
KEYS = {
    # 导航
    "up": 19, "down": 20, "left": 21, "right": 22, "ok": 23,
    "back": 4, "home": 3, "menu": 82,
    # 音量 / 频道
    "vol_up": 24, "vol_down": 25, "mute": 164,
    "ch_up": 166, "ch_down": 167,
    # 系统
    "power": 26, "sleep": 223, "wakeup": 224,
    "input": 178, "settings": 176, "info": 165, "search": 84, "delete": 67,
    # 播放
    "play_pause": 85, "stop": 86, "prev": 88, "next": 87,
    "rewind": 89, "forward": 90,
}

# 快捷动作：直接起 Activity，比导航找图标快
ACTIONS = {
    "home":    ["am", "start", "-n", "app.orchard.tv/.MainActivity"],
    "web":     ["am", "start", "-n", "app.orchard.tvweb/.MainActivity"],
    "srcpick": ["am", "start", "-n", "app.orchard.srcpick/.PickActivity"],
    # 「全部信号源」：不指定 input，由小米 tvplayer 自己列出全部
    "sources": ["am", "start", "-a", "com.xiaomi.mitv.tvplayer.EXTSRC_PLAY",
                "-n", "com.xiaomi.mitv.tvplayer/.ExternalSourceActivity"],
    "hdmi1":   ["am", "start", "-a", "com.xiaomi.mitv.tvplayer.EXTSRC_PLAY",
                "-n", "com.xiaomi.mitv.tvplayer/.ExternalSourceActivity", "--ei", "input", "23"],
    "hdmi2":   ["am", "start", "-a", "com.xiaomi.mitv.tvplayer.EXTSRC_PLAY",
                "-n", "com.xiaomi.mitv.tvplayer/.ExternalSourceActivity", "--ei", "input", "24"],
    "hdmi3":   ["am", "start", "-a", "com.xiaomi.mitv.tvplayer.EXTSRC_PLAY",
                "-n", "com.xiaomi.mitv.tvplayer/.ExternalSourceActivity", "--ei", "input", "25"],
    # 电视原生设置（部分固件无此 Activity，失败前端会提示）
    "settings": ["am", "start", "-a", "android.settings.SETTINGS"],
}


# ══════════════════════════════════════════════════════════════════════════════
# 配置
# ══════════════════════════════════════════════════════════════════════════════
DEFAULT_CONFIG = {
    "host": "<LAN_IP>",
    "port": 5555,
    "adb": "D:/Android/android-sdk/platform-tools/adb.exe",
}
_CFG_LOCK = threading.Lock()


def load_config():
    cfg = dict(DEFAULT_CONFIG)
    try:
        with open(CONFIG_PATH, "r", encoding="utf-8") as f:
            cfg.update(json.load(f) or {})
    except FileNotFoundError:
        save_config(cfg)
    except Exception as e:
        logger.warning("配置读取失败，用默认值: %s", e)
    if not os.path.isfile(cfg["adb"]):
        cfg["adb"] = shutil.which("adb") or cfg["adb"]
    return cfg


def save_config(cfg):
    os.makedirs(DATA, exist_ok=True)
    with open(CONFIG_PATH, "w", encoding="utf-8") as f:
        json.dump(cfg, f, ensure_ascii=False, indent=2)


def cfg():
    with _CFG_LOCK:
        return load_config()


def serial():
    c = cfg()
    return "%s:%s" % (c["host"], c["port"])


def adb_bin():
    return cfg()["adb"]


def run_adb(args, timeout=20):
    """一次性执行 adb 命令，返回 (rc, stdout_text, 用时ms)。用后即焚，适合非高频操作。"""
    t = time.perf_counter()
    try:
        p = subprocess.run([adb_bin(), "-s", serial()] + args, capture_output=True,
                           timeout=timeout, creationflags=NO_WINDOW)
        out = p.stdout
        for enc in ("utf-8", "gbk", "mbcs"):
            try:
                text = out.decode(enc)
                break
            except (UnicodeDecodeError, LookupError):
                continue
        else:
            text = out.decode("utf-8", "ignore")
        return p.returncode, text, round((time.perf_counter() - t) * 1000)
    except subprocess.TimeoutExpired:
        return -1, "[超时]", round((time.perf_counter() - t) * 1000)
    except Exception as e:
        return -2, str(e)[:200], round((time.perf_counter() - t) * 1000)


# ══════════════════════════════════════════════════════════════════════════════
# 常驻 shell 管道 —— 按键低延迟的核心
# ══════════════════════════════════════════════════════════════════════════════
class ShellPipe:
    """一条长活的 `adb shell`，按键只往 stdin 写一行。

    为什么要这样：每次 subprocess 起 adb.exe 都要和 adbd 重新握手，实测 1.5~3s；
    常驻管道第一次 2s，之后每次 30~120ms。

    注意：设备待机/掉线时管道不会立刻报错（写缓冲区仍成功），
    所以调用方仍需靠 status 轮询判断真实连通性。
    """

    def __init__(self):
        self._lock = threading.Lock()
        self._proc = None
        self.restarts = 0

    def _alive(self):
        return self._proc is not None and self._proc.poll() is None

    def _ensure(self):
        if self._alive():
            return
        self._close()
        cmd = [adb_bin(), "-s", serial(), "shell"]
        self._proc = subprocess.Popen(cmd, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                      stderr=subprocess.STDOUT, bufsize=0,
                                      creationflags=NO_WINDOW)
        threading.Thread(target=self._drain, args=(self._proc,), daemon=True,
                         name="shell-drain").start()
        self.restarts += 1

    @staticmethod
    def _drain(proc):
        """必须把 stdout 读干净，否则缓冲区满会把 adbd 堵死。"""
        try:
            while True:
                if not proc.stdout.read(4096):
                    break
        except Exception:
            pass

    def _close(self):
        proc, self._proc = self._proc, None
        if proc and proc.poll() is None:
            try:
                proc.kill()
            except Exception:
                pass

    def send(self, line):
        """写入一行命令，返回写入耗时 ms；管道异常时重建并重试一次。"""
        with self._lock:
            for attempt in (0, 1):
                try:
                    self._ensure()
                    t = time.perf_counter()
                    self._proc.stdin.write((line + "\n").encode("utf-8"))
                    self._proc.stdin.flush()
                    return round((time.perf_counter() - t) * 1000)
                except Exception as e:
                    logger.warning("shell 管道异常（第 %d 次），重建: %s", attempt + 1, e)
                    self._close()
                    if attempt:
                        raise
            return -1

    def close(self):
        with self._lock:
            self._close()


PIPE = ShellPipe()


def press_key(name, repeat=1, longpress=False):
    """发按键。repeat 用于连点（如长按方向键翻页）。"""
    if name not in KEYS:
        return {"ok": False, "error": "未知按键: %s" % name}
    code = KEYS[name]
    flag = "--longpress " if longpress else ""
    total = 0
    try:
        for _ in range(max(1, min(int(repeat), 20))):
            total += PIPE.send("input keyevent %s%d" % (flag, code))
    except Exception as e:
        return {"ok": False, "error": "管道写入失败: %s" % str(e)[:120]}
    return {"ok": True, "key": name, "code": code, "ms": total, "repeat": repeat}


def send_text(text):
    """input text 不支持空格与部分符号，空格要写成 %s。中文在多数固件上无效（只支持 ASCII）。"""
    safe = (text or "").replace(" ", "%s")
    safe = safe.replace("'", "").replace('"', "").replace("\\", "")
    if not safe:
        return {"ok": False, "error": "内容为空"}
    ms = PIPE.send("input text '%s'" % safe)
    return {"ok": True, "ms": ms}


# ══════════════════════════════════════════════════════════════════════════════
# 状态缓存（后台线程刷新，HTTP 只读）
# ══════════════════════════════════════════════════════════════════════════════
_STATE_LOCK = threading.Lock()
_STATE = {
    "ts": 0,
    "connected": False,
    "model": "",
    "serial": "",
    "focus": "",
    "focus_label": "",
    "wake": "",
    "volume": None,
    "muted": False,
    "error": "",
    "adb_ms": 0,
}

# 包名 → 中文显示名（这台电视上装过的）
APP_LABELS = {
    "app.orchard.tv": "Aerial 桌面",
    "app.orchard.tvweb": "网页",
    "app.orchard.srcpick": "信号源",
    "com.mitv.tvhome": "PatchWall",
    "com.xiaomi.mitv.tvplayer": "信号源播放器",
    "com.xiaomi.mitv.settings": "电视设置",
    "com.cibn.tv": "酷喵",
    "com.hunantv.license": "芒果TV",
    "com.hunantv.market": "芒果TV",
    "com.bilibili.tv": "云视听小电视",
    "com.xiaohongshu.tv": "小红书TV",
    "com.netease.cloudmusic.tv": "网易云音乐",
    "com.xiaodianshi.tv.yst": "小电视",
}

# 广告 / 升级 / 插件类包，列出来只会误点，直接不进列表
APP_HIDDEN = {
    "com.xiaomi.mitv.advertise", "com.mitv.codec.update", "com.mitv.contenttemplate",
    "com.mitv.shoplugin", "com.mitv.care", "com.xm.webcontent",
}


def _label(component):
    pkg = (component or "").split("/")[0]
    short = (component or "").split("/")[-1].split(".")[-1]
    return APP_LABELS.get(pkg) or (short or pkg or "-")


def refresh_status():
    global _STATE
    rc, out, ms = run_adb(["shell", "dumpsys window | grep -m1 mCurrentFocus"], timeout=12)
    focus = ""
    for line in out.splitlines():
        if "mCurrentFocus" in line:
            focus = line.split("u0 ")[-1].strip().rstrip("}")
            break
    connected = rc == 0 and "mCurrentFocus" in out

    model = _STATE["model"]
    wake = _STATE["wake"]
    vol = _STATE["volume"]
    muted = _STATE["muted"]
    err = ""

    if connected:
        if not model:
            _, model, _ = run_adb(["shell", "getprop ro.product.model"], timeout=10)
            model = model.strip()
        _, out_w, _ = run_adb(["shell", "dumpsys power | grep -m1 mWakefulness"], timeout=10)
        for line in out_w.splitlines():
            if "mWakefulness=" in line:
                wake = line.split("mWakefulness=")[-1].strip()
                break
        _, out_v, _ = run_adb(["shell", "settings get system volume_music_speaker"], timeout=10)
        try:
            vol = int(out_v.strip())
        except ValueError:
            vol = None
        _, out_m, _ = run_adb(["shell", "settings get system mute_music_speaker"], timeout=10)
        muted = out_m.strip() == "1"
    else:
        err = "设备未连接（检查电视是否开机、ADB 是否打开）"

    with _STATE_LOCK:
        _STATE.update({
            "ts": int(time.time()), "connected": connected, "model": model,
            "serial": serial(), "focus": focus, "focus_label": _label(focus),
            "wake": wake, "volume": vol, "muted": muted, "error": err, "adb_ms": ms,
        })


def status_loop():
    # 启动时先把 adb server 拉起来并 connect，避免第一次按键等 2s
    run_adb(["shell", "echo", "ready"], timeout=15)
    subprocess.run([adb_bin(), "connect", serial()], capture_output=True,
                   timeout=15, creationflags=NO_WINDOW)
    while True:
        try:
            refresh_status()
        except Exception as e:
            logger.warning("状态刷新异常: %s", e)
        time.sleep(4)


def snapshot():
    with _STATE_LOCK:
        snap = dict(_STATE)
    snap["shot"] = shot_status()
    return snap


# ══════════════════════════════════════════════════════════════════════════════
# 截图（异步；这台电视 adbd 只有 ~0.2MB/s，一张 PNG 要 15~20s）
# ══════════════════════════════════════════════════════════════════════════════
_SHOT_LOCK = threading.Lock()
_SHOT = {"state": "idle", "ts": 0, "ms": 0, "bytes": 0, "error": ""}
_shot_busy = False


def shot_status():
    with _SHOT_LOCK:
        s = dict(_SHOT)
    if os.path.isfile(SHOT_PATH):
        # 进程重启后内存态丢了，但磁盘上的图还在 —— 当成 ok，别让前端以为「没截过」
        if s["state"] == "idle":
            s["state"] = "ok"
        s["ts"] = s["ts"] or int(os.path.getmtime(SHOT_PATH))
        s["bytes"] = s["bytes"] or os.path.getsize(SHOT_PATH)
    return s


def _set_shot(**kw):
    with _SHOT_LOCK:
        _SHOT.update(kw)


def _shrink_png(path):
    """可选：PIL 在就缩到 1280 宽（2.8MB → ~400KB），不在就保持原图。

    工作台主进程用的解释器不一定装了 Pillow，所以不能硬依赖。
    """
    try:
        from PIL import Image
    except Exception:
        return
    try:
        im = Image.open(path)
        if im.width <= 1280:
            return
        im = im.convert("RGB")
        im = im.resize((1280, round(im.height * 1280 / im.width)), Image.LANCZOS)
        im.save(path, "PNG", optimize=True)
    except Exception as e:
        logger.warning("缩图失败（保留原图）: %s", e)


def _shot_worker():
    global _shot_busy
    try:
        _set_shot(state="running", error="")
        t = time.perf_counter()
        rc, out, _ = run_adb(["shell", "screencap -p /sdcard/.tvremote_shot.png"], timeout=40)
        if rc != 0:
            raise RuntimeError("截屏失败 rc=%s %s" % (rc, out[:120]))
        tmp = SHOT_PATH + ".tmp"
        rc2, out2, _ = run_adb(["pull", "/sdcard/.tvremote_shot.png", tmp], timeout=120)
        if rc2 != 0 or not os.path.isfile(tmp):
            raise RuntimeError("回传失败 %s" % out2[:160])
        os.replace(tmp, SHOT_PATH)
        _shrink_png(SHOT_PATH)
        _set_shot(state="ok", ts=int(time.time()), ms=round((time.perf_counter() - t) * 1000),
                  bytes=os.path.getsize(SHOT_PATH), error="")
    except Exception as e:
        logger.warning("截图失败: %s", e)
        _set_shot(state="error", error=str(e)[:200])
    finally:
        _shot_busy = False


def trigger_shot():
    global _shot_busy
    if _shot_busy:
        return {"ok": True, "busy": True}
    _shot_busy = True
    threading.Thread(target=_shot_worker, daemon=True, name="shot").start()
    return {"ok": True, "busy": False, "note": "已开始，约 15-25 秒"}


# ══════════════════════════════════════════════════════════════════════════════
# 应用列表
# ══════════════════════════════════════════════════════════════════════════════
_APPS_CACHE = {"ts": 0, "items": []}
_APPS_LOCK = threading.Lock()


def list_apps():
    with _APPS_LOCK:
        if _APPS_CACHE["items"] and time.time() - _APPS_CACHE["ts"] < 120:
            return _APPS_CACHE["items"]
    rc, out, _ = run_adb(["shell", "pm list packages -3"], timeout=25)
    items = []
    if rc == 0:
        for line in out.splitlines():
            line = line.strip()
            if not line.startswith("package:"):
                continue
            pkg = line[len("package:"):].strip()
            if pkg in APP_HIDDEN:
                continue
            items.append({"pkg": pkg, "label": APP_LABELS.get(pkg, pkg)})
    items.sort(key=lambda x: (x["label"] == x["pkg"], x["label"]))
    with _APPS_LOCK:
        _APPS_CACHE.update(ts=time.time(), items=items)
    return items


def launch_app(pkg):
    if not pkg or any(ch in pkg for ch in " ;&|$`\"'\\"):
        return {"ok": False, "error": "包名不合法"}
    ms = PIPE.send("monkey -p %s -c android.intent.category.LAUNCHER 1" % pkg)
    return {"ok": True, "ms": ms, "pkg": pkg}


# ══════════════════════════════════════════════════════════════════════════════
# HTTP
# ══════════════════════════════════════════════════════════════════════════════
def serve_file(handler, name, ctype=None):
    path = os.path.join(FRONTEND, name)
    if not os.path.isfile(path):
        handler.send_error(404)
        return
    with open(path, "rb") as f:
        content = f.read()
    ext = os.path.splitext(path)[1].lower()
    handler.send_response(200)
    handler.send_header("Content-Type", ctype or MIME.get(ext, "application/octet-stream"))
    handler.send_header("Cache-Control", "no-store")
    handler.send_header("Content-Length", str(len(content)))
    handler.end_headers()
    handler.wfile.write(content)


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, fmt, *args):
        if "/api/" in self.path and "status" not in self.path:
            logger.info("%s %s", self.command, self.path)

    # ── 工具 ────────────────────────────────────────────────────────────────
    def _json(self, obj, code=200):
        body = json.dumps(obj, ensure_ascii=False).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Cache-Control", "no-store")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _body(self):
        """必须读干净请求体，否则 HTTP/1.1 keep-alive 下残留字节会污染下一个请求。"""
        try:
            n = int(self.headers.get("Content-Length") or 0)
        except ValueError:
            n = 0
        raw = self.rfile.read(n) if n else b""
        try:
            return json.loads(raw.decode("utf-8")) if raw else {}
        except Exception:
            return {}

    # ── 路由 ────────────────────────────────────────────────────────────────
    def do_GET(self):
        path = urlsplit(self.path).path
        try:
            if path in ("/", "/index.html"):
                serve_file(self, "index.html")
            elif path in ("/app.js", "/style.css"):
                serve_file(self, path.lstrip("/"))
            elif path == "/api/health":
                self._json({"ok": True, "app": "tvremote", "port": PORT})
            elif path == "/api/status":
                self._json(snapshot())
            elif path == "/api/keys":
                self._json({"keys": KEYS, "actions": sorted(ACTIONS)})
            elif path == "/api/apps":
                self._json({"apps": list_apps()})
            elif path == "/api/shot":
                if os.path.isfile(SHOT_PATH):
                    self._send_shot()
                else:
                    self._json({"error": "还没截过图"}, 404)
            else:
                self.send_error(404)
        except (BrokenPipeError, ConnectionResetError):
            pass

    def _send_shot(self):
        with open(SHOT_PATH, "rb") as f:
            content = f.read()
        self.send_response(200)
        self.send_header("Content-Type", "image/png")
        self.send_header("Cache-Control", "no-store")
        self.send_header("Content-Length", str(len(content)))
        self.end_headers()
        self.wfile.write(content)

    def do_POST(self):
        path = urlsplit(self.path).path
        body = self._body()
        try:
            if path == "/api/key":
                res = press_key(body.get("key", ""), int(body.get("repeat") or 1),
                                bool(body.get("longpress")))
                self._json(res)
            elif path == "/api/text":
                self._json(send_text(body.get("text", "")))
            elif path == "/api/action":
                name = body.get("action", "")
                if name not in ACTIONS:
                    self._json({"ok": False, "error": "未知动作"}, 400)
                    return
                ms = PIPE.send(" ".join(ACTIONS[name]))
                # 动作会切前台，状态立刻过期，催一次刷新
                threading.Thread(target=refresh_status, daemon=True).start()
                self._json({"ok": True, "ms": ms, "action": name})
            elif path == "/api/launch":
                self._json(launch_app(body.get("pkg", "")))
            elif path == "/api/shot":
                self._json(trigger_shot())
            elif path == "/api/config":
                cur = cfg()
                for k in ("host", "port", "adb"):
                    if body.get(k):
                        cur[k] = body[k] if k != "port" else int(body[k])
                with _CFG_LOCK:
                    save_config(cur)
                PIPE.close()
                threading.Thread(target=refresh_status, daemon=True).start()
                self._json({"ok": True, "config": cur})
            else:
                self.send_error(404)
        except (BrokenPipeError, ConnectionResetError):
            pass
        except Exception as e:
            logger.exception("POST %s 失败", path)
            self._json({"ok": False, "error": str(e)[:200]}, 500)


def main():
    os.makedirs(DATA, exist_ok=True)
    load_config()
    threading.Thread(target=status_loop, name="status", daemon=True).start()
    # allow_reuse_address=True 在 Windows 上会让 bind 悄悄「劫持」已被占用的端口
    # （表现为进程正常启动，但请求被另一个进程接走）。这里显式关掉，撞端口就报错。
    ThreadingHTTPServer.allow_reuse_address = False
    server = ThreadingHTTPServer(("127.0.0.1", PORT), Handler)
    server.daemon_threads = True
    logger.info("tvremote listening on http://127.0.0.1:%d → %s", PORT, serial())
    server.serve_forever()


if __name__ == "__main__":
    main()
