# -*- coding: utf-8 -*-
"""公考错题 · 电视版（gktv）—— 在小米电视上直接用遥控器刷错题

为什么单独一个子应用：
    公考助手（:58014）是 PC 布局，电视上字号太小、操作靠鼠标。
    这里给电视单独一套大字号单屏页面，遥控器 ↑↓ 选、OK 作答；
    作答结果直接写回公考助手的同一个错题本（data/gongkao/study/state.json），
    所以电视上做完的题，PC 端错题本 / 学习统计立刻可见。

电视怎么打开：
    ADB over TCP → `am start -a android.intent.action.VIEW -d <本机地址>/tv?k=<token>`
    电视自带浏览器 app.orchard.tvweb 会加载这个页面。做法沿用 tvremote（:58020）。

设计要点（都是踩过的坑）：
1) 监听 0.0.0.0（电视要访问），端口 58021；`allow_reuse_address = False`，
   否则 Windows 上撞端口会 bind 成功但请求被别的进程接走。
2) 错题口径**绝不在这里抄一份** —— 直接 import system/gongkao/study_engine.py，
   判分/写错题本/统计全走它的 submit_answer()，保证和 PC 端完全一致。
3) 电视浏览器可能自己处理 D-pad（不派发 keydown），所以页面同时兼容
   「原生 focus 移动 + Enter 点击」和「自己接 keydown 移动焦点」两条路。
4) ADB 只在投放/按键时用一次性 subprocess（低频，1~2s 可接受）；
   状态刷新放后台线程，HTTP 只读缓存，别让电视卡住控制台。

运行: python server.py   （由工作台按 app/apps.json 拉起）
"""
import json
import logging
import os
import random
import socket
import subprocess
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlsplit

BASE = os.path.dirname(os.path.abspath(__file__))            # system/gktv
ROOT = os.path.dirname(os.path.dirname(BASE))                # gongzuotai
FRONTEND = os.path.join(ROOT, "app", "gktv")
DATA = os.path.join(ROOT, "data", "gktv")
CONFIG_PATH = os.path.join(DATA, "config.json")
PORT = int(os.environ.get("PORT", "58021"))

# 错题/判分口径唯一来源：公考助手的备考引擎
sys.path.insert(0, os.path.join(ROOT, "system", "gongkao"))
import study_engine as SE  # noqa: E402

NO_WINDOW = 0x08000000

# 电视上「网页」容器的包名（自建 WebView 壳，见 _scan/tvapps/tvweb）
TVWEB = "app.orchard.tvweb"

logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(message)s",
                    datefmt="%Y-%m-%d %H:%M:%S")
logger = logging.getLogger("gktv")
try:
    os.makedirs(DATA, exist_ok=True)
    _fh = logging.FileHandler(os.path.join(DATA, "_server.log"), encoding="utf-8")
    _fh.setFormatter(logging.Formatter("%(asctime)s [%(levelname)s] %(message)s",
                                      datefmt="%Y-%m-%d %H:%M:%S"))
    logger.addHandler(_fh)
except Exception:
    pass

MIME = {".html": "text/html; charset=utf-8", ".js": "application/javascript; charset=utf-8",
        ".css": "text/css; charset=utf-8", ".svg": "image/svg+xml", ".png": "image/png"}

# ══════════════════════════════════════════════════════════════════════════════
# 题面图片代理（粉笔的资料分析题把图表放在图床上）
# ══════════════════════════════════════════════════════════════════════════════
# 为什么要代理而不是让电视直接连图床：
#   1) 电视浏览器没有我们的代理/Referer，粉笔图床可能直接 403；
#   2) 图床抖动时电视端只是白块，用户搞不清是题坏了还是网坏了；
#   3) 缓存到本机后，同一张图第二次打开是 0ms（一张图 100~300KB，adbd 那点带宽更别指望）。
IMG_DIR = os.path.join(DATA, "img")
IMG_HOSTS = ("fenbi.com", "fenbike.cn", "fbstatic.cn")   # 只放行粉笔自家图床，挡 SSRF
IMG_MAX_BYTES = 8 * 1024 * 1024
IMG_CTYPE = {".png": "image/png", ".jpg": "image/jpeg", ".gif": "image/gif",
             ".webp": "image/webp", ".bmp": "image/bmp"}
_IMG_LOCK = threading.Lock()


def _img_url_ok(url):
    try:
        p = urlsplit(url)
    except Exception:
        return False
    if p.scheme not in ("http", "https") or not p.hostname:
        return False
    host = p.hostname.lower()
    return any(host == h or host.endswith("." + h) for h in IMG_HOSTS)


def _img_cache_path(url):
    import hashlib
    return os.path.join(IMG_DIR, hashlib.sha1(url.encode("utf-8")).hexdigest()[:20] + ".img")


def _sniff_image(data):
    """按魔术字节判类型。**不能信 Content-Type 和扩展名**：
    实测 fb.fenbike.cn 会对 .png 回 `Content-Type: image/png` 但正文是 32KB 非图片二进制，
    照扩展名转发出去，电视上就是一个永远解不出来的图。"""
    if data[:8] == b"\x89PNG\r\n\x1a\n":
        return ".png"
    if data[:3] == b"\xff\xd8\xff":
        return ".jpg"
    if data[:6] in (b"GIF87a", b"GIF89a"):
        return ".gif"
    if data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return ".webp"
    if data[:2] == b"BM":
        return ".bmp"
    return None


def _img_variants(url):
    """同一张图粉笔挂了两个图床域名。fenbike 那边偶尔吐非图片二进制，
    换到 fbstatic 用同样的 path 就能拿到真图 —— 按顺序试。"""
    out = [url]
    p = urlsplit(url)
    host = (p.hostname or "").lower()
    if host.endswith("fenbike.cn"):
        out.append("%s://fb.fbstatic.cn%s%s" % (p.scheme, p.path,
                                                ("?" + p.query) if p.query else ""))
    return out


def _img_fetch(url):
    import urllib.request
    # 必须绕代理：本机 HTTP_PROXY 指向本地代理，直连图床更快且不依赖代理存活
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    req = urllib.request.Request(url, headers={
        "User-Agent": ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
                       "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"),
        "Referer": "https://www.fenbi.com/",
        "Accept": "image/avif,image/webp,image/png,image/*,*/*;q=0.8",
    })
    with opener.open(req, timeout=20) as resp:
        return resp.read(IMG_MAX_BYTES + 1)


def _img_download(url):
    """取图：先落本地缓存，缓存没有才走网络。失败返回 None（前端显示「图表加载失败」）。"""
    path = _img_cache_path(url)
    if os.path.isfile(path) and os.path.getsize(path) > 0:
        return path
    for i, u in enumerate(_img_variants(url)):
        try:
            data = _img_fetch(u)
        except Exception as exc:
            logger.warning("图片下载失败(%d) %s: %s", i, u, exc)
            continue
        if not data or len(data) > IMG_MAX_BYTES:
            logger.warning("图片过大或为空(%d) %s", i, u)
            continue
        if not _sniff_image(data):
            logger.warning("返回的不是图片(%d) %s 前12字节=%r", i, u, data[:12])
            continue
        os.makedirs(IMG_DIR, exist_ok=True)
        tmp = path + ".part"
        with open(tmp, "wb") as f:
            f.write(data)
        os.replace(tmp, path)
        return path
    return None


def serve_img(handler, url):
    """GET /img?u=<encoded>：给电视端提供图表的本机副本。"""
    if not _img_url_ok(url):
        handler.send_error(403, "host")
        return
    with _IMG_LOCK:                      # 同一张图并发请求只下一次
        path = _img_download(url)
    if not path:
        handler.send_error(502, "fetch")
        return
    with open(path, "rb") as f:
        content = f.read()
    ext = _sniff_image(content) or ".png"
    handler.send_response(200)
    handler.send_header("Content-Type", IMG_CTYPE.get(ext, "image/png"))
    handler.send_header("Cache-Control", "public, max-age=604800")
    handler.send_header("Content-Length", str(len(content)))
    handler.end_headers()
    handler.wfile.write(content)

# ══════════════════════════════════════════════════════════════════════════════
# 配置
# ══════════════════════════════════════════════════════════════════════════════
DEFAULT_CONFIG = {
    "lan": "",                       # 本机对电视可达的地址，空则自动探测
    "port": PORT,
    "tv_host": "<LAN_IP>",
    "tv_port": 5555,
    "adb": "D:/Android/android-sdk/platform-tools/adb.exe",
    "token": "",
    "keep_awake": True,        # 投放时自动延长电视锁屏
    "tv_settings_backup": {},  # 改之前记下原值，可一键还原
    "pending_open": False,     # 排队：电视一上线就自动投放（离线时用）
}
_CFG_LOCK = threading.Lock()


def _detect_lan(tv_host):
    """用 UDP connect 探出「到电视那一侧」的本机 IP（多网卡时比 ipconfig 猜靠谱）。"""
    try:
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        s.settimeout(1.5)
        s.connect((tv_host or "<LAN_IP>", 9))
        ip = s.getsockname()[0]
        s.close()
        return ip
    except Exception:
        return ""


def load_config():
    cfg = dict(DEFAULT_CONFIG)
    try:
        with open(CONFIG_PATH, "r", encoding="utf-8") as f:
            cfg.update(json.load(f) or {})
    except FileNotFoundError:
        pass
    except Exception as e:
        logger.warning("配置读取失败，用默认值: %s", e)
    # 只在缺字段时写盘：每次调用都写会在 Windows 上撞文件占用（并发接口偶发 500）
    changed = False
    if not cfg.get("token"):
        cfg["token"] = "%08x" % random.getrandbits(32)
        changed = True
    if not cfg.get("lan"):
        cfg["lan"] = _detect_lan(cfg.get("tv_host"))
        changed = True
    if changed:
        save_config(cfg)
    return cfg


def save_config(cfg):
    os.makedirs(DATA, exist_ok=True)
    tmp = CONFIG_PATH + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(cfg, f, ensure_ascii=False, indent=2)
    os.replace(tmp, CONFIG_PATH)


def cfg():
    with _CFG_LOCK:
        return load_config()


def tv_url():
    c = cfg()
    return "http://%s:%s/tv?k=%s" % (c["lan"], c["port"], c["token"])


# ══════════════════════════════════════════════════════════════════════════════
# ADB（一次性调用；投放和按键都是低频动作）
# ══════════════════════════════════════════════════════════════════════════════
KEYS = {"up": 19, "down": 20, "left": 21, "right": 22, "ok": 23, "back": 4, "home": 3}


def _adb_bin():
    c = cfg()
    path = c.get("adb") or ""
    if os.path.isfile(path):
        return path
    import shutil
    return shutil.which("adb") or path


def serial():
    c = cfg()
    return "%s:%s" % (c["tv_host"], c["tv_port"])


def adb(args, timeout=25):
    t = time.perf_counter()
    try:
        p = subprocess.run([_adb_bin(), "-s", serial()] + args, capture_output=True,
                           timeout=timeout, creationflags=NO_WINDOW)
        out = p.stdout.decode("utf-8", "ignore") + p.stderr.decode("utf-8", "ignore")
        return p.returncode, out.strip(), round((time.perf_counter() - t) * 1000)
    except subprocess.TimeoutExpired:
        return -1, "[超时]", round((time.perf_counter() - t) * 1000)
    except Exception as e:
        return -2, str(e)[:200], round((time.perf_counter() - t) * 1000)


def adb_connect():
    subprocess.run([_adb_bin(), "connect", serial()], capture_output=True, timeout=20,
                   creationflags=NO_WINDOW)


def tv_open(keep_awake=None):
    """把电视浏览器拉到 /tv 页面，并（默认）把屏幕锁时间延长。"""
    url = tv_url()
    adb_connect()
    refresh_tv()
    if not tv_status()["connected"]:
        # 别只说「待机中」：实测电视亮着、SSDP/DLNA 都应答，但 adbd 静默不应答，
        # 这种情况用户该去开 ADB 调试，而不是去按电源键。两种都给出来。
        return {"ok": False, "url": url, "ms": 0, "queued": True,
                "short_url": "http://%s" % cfg()["lan"],
                "out": ("电视的 ADB 没应答（不是没开机）。两条路：\n"
                        "① 电视上开「设置 → 系统 → 开发者选项 → ADB 调试」"
                        "（关一下再开=重启 adbd），我这边 8 秒一轮自动重连；\n"
                        "② 或者直接在电视浏览器里输 %s —— 不用敲端口号。\n"
                        "现在已排队，ADB 一通就自动投放。"
                        % ("http://%s" % cfg()["lan"]))}
    want = cfg().get("keep_awake", True) if keep_awake is None else keep_awake
    awake = None
    if want:
        try:
            awake = apply_keep_awake()
        except Exception as e:
            logger.warning("延长锁屏失败: %s", e)
    # 投放姿势（踩过坑，别改回去）：
    #   电视上的「网页」是自建容器 app.orchard.tvweb（源码 _scan/tvapps/tvweb），
    #   它只声明了 MAIN、没有 VIEW/BROWSABLE 过滤器，所以「-a VIEW -d url」这种隐式意图
    #   会 unable to resolve；而且它的 onCreate **不读** intent data，只有 onNewIntent 才读。
    #   所以必须：① 用 -n 显式指定 MainActivity；② 先把应用拉起来，再发一次带 data 的意图，
    #   让第二次走 onNewIntent → openSite(url)。共两次 am start，约 1 秒。
    adb(["shell", "am", "start", "-n", TVWEB + "/.MainActivity"], timeout=30)
    time.sleep(0.8)
    rc, out, ms = adb(["shell", "am", "start", "-a", "android.intent.action.VIEW",
                       "-d", url, "-n", TVWEB + "/.MainActivity"], timeout=30)
    # 应用已在运行时 am 会回「Warning: Activity not started, its current task has been
    # brought to the front」—— 这不是失败，恰恰是我们要的（onNewIntent 生效）。
    bad = "Error" in out or "Exception" in out or "unable to resolve" in out
    ok = rc == 0 and not bad
    if ok:
        threading.Thread(target=refresh_tv, daemon=True).start()
    return {"ok": ok, "url": url, "ms": ms, "out": out[:300], "keep_awake": awake}


def press_key(name):
    if name not in KEYS:
        return {"ok": False, "error": "未知按键"}
    rc, out, ms = adb(["shell", "input keyevent %d" % KEYS[name]], timeout=20)
    return {"ok": rc == 0, "key": name, "ms": ms, "out": out[:120]}


# ══════════════════════════════════════════════════════════════════════════════
# 电视显示设置 —— 做题途中别让屏幕自己熄掉
# ══════════════════════════════════════════════════════════════════════════════
# key: (namespace, 中文说明, 出厂/恢复默认值)
TV_SETTINGS = {
    "screen_off_timeout": ("system", "屏幕休眠超时（毫秒）", "600000"),
    "stay_on_while_plugged_in": ("global", "插电常亮位（7=AC/USB/无线全开）", "0"),
    "screensaver_enabled": ("secure", "屏保（1 开 / 0 关）", "1"),
}

# 「做题模式」要写入的值：一小时超时 + 插电常亮 + 关屏保
KEEP_AWAKE = {"screen_off_timeout": 3600000, "stay_on_while_plugged_in": 7,
              "screensaver_enabled": 0}


def tv_settings():
    out = {}
    for key, (ns, label, _default) in TV_SETTINGS.items():
        rc, val, ms = adb(["shell", "settings", "get", ns, key], timeout=15)
        v = val.strip() if rc == 0 else ""
        out[key] = {"value": None if v in ("", "null") else v, "namespace": ns,
                    "label": label, "ms": ms, "ok": rc == 0 and "offline" not in v.lower()}
    return out


def set_tv_setting(key, value):
    if key not in TV_SETTINGS:
        return {"ok": False, "error": "未知设置项: %s" % key}
    ns = TV_SETTINGS[key][0]
    rc, out, ms = adb(["shell", "settings", "put", ns, key, str(value)], timeout=15)
    return {"ok": rc == 0 and not out.strip(), "key": key, "value": str(value),
            "ms": ms, "out": out[:200]}


def _backup_settings():
    """第一次改动前把原始值存进 config，之后能一键还原。"""
    if cfg().get("tv_settings_backup"):
        return
    cur = {}
    for k, v in tv_settings().items():
        cur[k] = v["value"] if v["value"] is not None else TV_SETTINGS[k][2]
    with _CFG_LOCK:
        c = load_config()
        c["tv_settings_backup"] = cur
        save_config(c)


def apply_keep_awake():
    _backup_settings()
    return {k: set_tv_setting(k, v) for k, v in KEEP_AWAKE.items()}


def restore_settings():
    backup = cfg().get("tv_settings_backup") or {}
    if not backup:
        return {"ok": False, "error": "没有存过原始值，无法还原"}
    return {k: set_tv_setting(k, v) for k, v in backup.items()}


# ══════════════════════════════════════════════════════════════════════════════
# 电视状态（后台刷新，HTTP 只读）
# ══════════════════════════════════════════════════════════════════════════════
_TV_LOCK = threading.Lock()
_TV = {"ts": 0, "connected": False, "focus": "", "on_page": False, "error": ""}


def refresh_tv():
    rc, out, _ = adb(["shell", "dumpsys window | grep -m1 mCurrentFocus"], timeout=15)
    focus = ""
    for line in out.splitlines():
        if "mCurrentFocus" in line:
            focus = line.split("u0 ")[-1].strip().rstrip("}")
            break
    connected = rc == 0 and "mCurrentFocus" in out
    on_page = connected and ("tvweb" in focus or "browser" in focus.lower())
    with _TV_LOCK:
        _TV.update(ts=int(time.time()), connected=connected, focus=focus,
                   on_page=on_page, error="" if connected else
                   "ADB 无应答 —— 电视可能没开机，或「ADB 调试」被关了")


def tv_status():
    with _TV_LOCK:
        s = dict(_TV)
    s["url"] = tv_url()
    s["serial"] = serial()
    return s


def tv_loop():
    """后台刷电视状态；掉线时自动重连，连上后执行排队的投放动作。"""
    try:
        adb_connect()
    except Exception:
        pass
    offline = 0
    was_connected = False
    while True:
        try:
            refresh_tv()
            ok = tv_status()["connected"]
            if ok:
                offline = 0
                if not was_connected:
                    logger.info("电视已连接")
                    was_connected = True
                if cfg().get("pending_open"):
                    logger.info("执行排队动作：投放 /tv 并延长锁屏")
                    res = tv_open()
                    logger.info("排队投放结果: ok=%s %s", res.get("ok"), res.get("out", "")[:120])
                    with _CFG_LOCK:
                        c = load_config()
                        c["pending_open"] = False
                        save_config(c)
            else:
                was_connected = False
                offline += 1
                # 前 3 轮每轮都试，之后每 5 轮试一次（别把 adb 刷爆）
                if offline <= 3 or offline % 5 == 0:
                    adb_connect()
                    logger.info("电视离线，第 %d 次重连尝试", offline)
        except Exception as e:
            logger.warning("电视状态刷新异常: %s", e)
        time.sleep(8)


# ══════════════════════════════════════════════════════════════════════════════
# 错题队列（唯一口径来自 study_engine）
# ══════════════════════════════════════════════════════════════════════════════
_Q_LOCK = threading.Lock()
_Q = {"sig": None, "items": []}


def _state_sig():
    try:
        return (os.path.getmtime(SE.STATE_PATH), os.path.getsize(SE.STATE_PATH))
    except OSError:
        return None


def queue():
    """待复习错题（未 done），按最近出错时间倒序。带答案，只在服务端用。"""
    sig = _state_sig()
    with _Q_LOCK:
        if _Q["sig"] == sig:
            return _Q["items"]
    items = SE.wrong_list().get("items") or []
    with _Q_LOCK:
        _Q["sig"] = sig
        _Q["items"] = items
    return items


def _brief(q):
    """给电视的题面：**不含答案和解析**，防止偷看。"""
    return {
        "id": q["id"], "module": q.get("module") or "", "year": q.get("year") or "",
        "paper": q.get("paper") or "", "knowledge": q.get("knowledge") or "",
        "stem": q.get("stem") or "", "material": q.get("material") or "",
        "options": q.get("options") or [], "count": q.get("count") or 0,
        "your_answer": q.get("your_answer") or "",
    }


# 电视上按模块顺序连着做，比按时间乱序好复习
MODULE_ORDER = {"政治理论": 0, "常识判断": 1, "言语理解与表达": 2,
                "数量关系": 3, "判断推理": 4, "资料分析": 5}


def bootstrap(limit=30, module=""):
    items = queue()
    if module:
        items = [q for q in items if (q.get("module") or "") == module]
    # 模块顺序 + 模块内错得多的先做
    items = sorted(items, key=lambda q: (MODULE_ORDER.get(q.get("module") or "", 9),
                                         -(q.get("count") or 0)))
    briefs = [_brief(q) for q in items[:limit]] if limit else []
    st = SE._today_stats(SE.state())
    mods = {}
    for q in queue():
        m = q.get("module") or "其他"
        mods[m] = mods.get(m, 0) + 1
    return {
        "ok": True, "total": len(items), "today": st, "module": module,
        "by_module": sorted([{"module": k, "n": v} for k, v in mods.items()],
                            key=lambda x: MODULE_ORDER.get(x["module"], 9)),
        "questions": briefs,
    }


def answer(qid, choice, elapsed_ms=None):
    return SE.submit_answer(qid, choice, elapsed_ms)


# ══════════════════════════════════════════════════════════════════════════════
# HTTP
# ══════════════════════════════════════════════════════════════════════════════
# 电视类 UA 特征：命中就直接给做题页（/ 是入口，省得在电视上打长地址）
TV_UA_HINTS = ("smarttv", "smart-tv", "mitv", "appletv", "googletv", "android tv",
               "hbbtv", "netcast", "webos", "tizen", "orchard", "tvbox", "dangbei",
               "coocaa", "skyworth", "changhong", "hisense",
               "gktv-tvapp")   # 我们自己的电视 App 在 UA 尾部追加的标记，最可靠


def _is_tv(handler):
    ua = (handler.headers.get("User-Agent") or "").lower()
    if any(h in ua for h in TV_UA_HINTS):
        return True
    # 小米电视浏览器常见 UA 形如 "Linux; Android 9; MiTV4-ANSM0"，靠 android 且非 mobile 兜
    return "android" in ua and "mobile" not in ua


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


def serve_admin(handler):
    """控制台要注水 token：手机上打开 /admin 时，它的 fetch 也得带上 ?k=。"""
    path = os.path.join(FRONTEND, "index.html")
    if not os.path.isfile(path):
        handler.send_error(404)
        return
    with open(path, encoding="utf-8") as f:
        html = f.read().replace("__TOKEN__", cfg()["token"])
    body = html.encode("utf-8")
    handler.send_response(200)
    handler.send_header("Content-Type", "text/html; charset=utf-8")
    handler.send_header("Cache-Control", "no-store")
    handler.send_header("Content-Length", str(len(body)))
    handler.end_headers()
    handler.wfile.write(body)


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, fmt, *args):
        if "/api/" in self.path:
            logger.info("%s %s", self.command, self.path)

    def _json(self, obj, code=200):
        body = json.dumps(obj, ensure_ascii=False).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Cache-Control", "no-store")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _body(self):
        try:
            n = int(self.headers.get("Content-Length") or 0)
        except ValueError:
            n = 0
        raw = self.rfile.read(n) if n else b""
        try:
            return json.loads(raw.decode("utf-8")) if raw else {}
        except Exception:
            return {}

    def _local(self):
        return self.client_address[0] in ("127.0.0.1", "::1")

    def _token_ok(self, q):
        if self._local():
            return True
        return (q.get("k") or [""])[0] == cfg()["token"]

    def do_GET(self):
        parts = urlsplit(self.path)
        path, q = parts.path, parse_qs(parts.query)
        try:
            if path == "/":
                # 电视上一句话就能进：浏览器里打 http://<lan>:58021 即可
                # （ADB 叫不醒电视时的兜底路径，别让用户去背 token）
                if _is_tv(self):
                    self.send_response(302)
                    self.send_header("Location", "/tv?k=" + cfg()["token"])
                    self.send_header("Content-Length", "0")
                    self.end_headers()
                    return
                self.send_response(302)
                self.send_header("Location", "/admin")
                self.send_header("Content-Length", "0")
                self.end_headers()
                return
            if path in ("/admin", "/index.html"):
                serve_admin(self)
            elif path == "/tv":
                if not self._token_ok(q):
                    self.send_error(403, "token")
                    return
                serve_file(self, "tv.html")
            elif path in ("/tv.js", "/tv.css"):
                serve_file(self, path.lstrip("/"))
            elif path == "/img":
                # 图表代理：电视端 <img> 不带 cookie，靠 ?k= 过门；host 白名单挡 SSRF
                if not self._token_ok(q):
                    self.send_error(403, "token")
                    return
                serve_img(self, (q.get("u") or [""])[0])
            elif path == "/api/health":
                self._json({"ok": True, "app": "gktv", "port": PORT})
            elif path == "/api/status":
                c = cfg()
                self._json({"ok": True, "tv": tv_status(), "queue": bootstrap(0),
                            "url": tv_url(),
                            # 短地址走 80 端口跳转，遥控器手输时不用敲 :58021
                            "short_url": "http://%s" % c["lan"],
                            "pending_open": c.get("pending_open", False),
                            "keep_awake": c.get("keep_awake", True)})
            elif path == "/api/bootstrap":
                if not self._token_ok(q):
                    self._json({"ok": False, "detail": "token 无效"}, 403)
                    return
                limit = int((q.get("n") or ["30"])[0])
                module = (q.get("m") or [""])[0]
                self._json(bootstrap(limit, module))
            elif path == "/api/tv/settings":
                self._json({"ok": True, "settings": tv_settings(),
                            "keep_awake": cfg().get("keep_awake", True),
                            "backup": cfg().get("tv_settings_backup") or {}})
            else:
                self.send_error(404)
        except (BrokenPipeError, ConnectionResetError):
            pass

    def do_POST(self):
        parts = urlsplit(self.path)
        path, q = parts.path, parse_qs(parts.query)
        body = self._body()
        try:
            if path == "/api/answer":
                if not self._token_ok(q):
                    self._json({"ok": False, "detail": "token 无效"}, 403)
                    return
                res = answer(body.get("qid") or "", body.get("choice") or "",
                             body.get("elapsed_ms"))
                self._json(res)
            elif path == "/api/open":
                res = tv_open()
                if not res.get("ok"):
                    with _CFG_LOCK:
                        c = load_config()
                        c["pending_open"] = True
                        save_config(c)
                    res["queued"] = True
                    logger.info("电视离线，已排队等待上线后投放")
                self._json(res)
            elif path == "/api/tv/arm":
                with _CFG_LOCK:
                    c = load_config()
                    c["pending_open"] = bool(body.get("on", True))
                    save_config(c)
                self._json({"ok": True, "pending_open": c["pending_open"]})
            elif path == "/api/key":
                self._json(press_key(body.get("key") or ""))
            elif path == "/api/import-mock":
                mid = body.get("id") or ""
                self._json(SE.import_mock_wrong(mid, body.get("module") or ""))
            elif path == "/api/tv/settings":
                preset = body.get("preset") or ""
                if preset == "keep_awake":
                    self._json({"ok": True, "result": apply_keep_awake()})
                elif preset == "restore":
                    self._json({"ok": True, "result": restore_settings()})
                elif body.get("key"):
                    self._json(set_tv_setting(body["key"], body.get("value")))
                elif "keep_awake" in body:
                    with _CFG_LOCK:
                        c = load_config()
                        c["keep_awake"] = bool(body["keep_awake"])
                        save_config(c)
                    self._json({"ok": True, "keep_awake": c["keep_awake"]})
                else:
                    self._json({"ok": False, "error": "参数缺失"}, 400)
            elif path == "/api/refresh":
                refresh_tv()
                self._json({"ok": True, "tv": tv_status()})
            else:
                self.send_error(404)
        except (BrokenPipeError, ConnectionResetError):
            pass
        except Exception as e:
            logger.exception("POST %s 失败", path)
            self._json({"ok": False, "error": str(e)[:200]}, 500)


class ShortcutHandler(BaseHTTPRequestHandler):
    """80 端口的「短地址」入口：电视上只要输 192.168.0.x，不用敲 :58021。

    存在的理由：ADB 一挂就没法自动投放，只能让用户拿遥控器手输地址；
    遥控器打端口号（:58021 六个字符）非常反人类，去掉端口等于少一半按键。
    这里只做跳转，不提供任何数据。绑不上（80 被占/被策略限制）就静默跳过。
    """
    protocol_version = "HTTP/1.1"

    def log_message(self, fmt, *args):
        pass

    def do_GET(self):
        c = cfg()
        if _is_tv(self):
            loc = "/tv?k=" + c["token"]
        else:
            loc = "/admin"
        # 注意：跳到 58021，不是本服务的端口
        target = "http://%s:%s%s" % (c["lan"], c["port"], loc)
        self.send_response(302)
        self.send_header("Location", target)
        self.send_header("Content-Length", "0")
        self.end_headers()


def start_shortcut_listener():
    try:
        ThreadingHTTPServer.allow_reuse_address = False
        srv = ThreadingHTTPServer(("0.0.0.0", 80), ShortcutHandler)
    except Exception as exc:
        logger.warning("80 端口短地址不可用（不影响主功能）: %s", exc)
        return None
    srv.daemon_threads = True
    threading.Thread(target=srv.serve_forever, name="short", daemon=True).start()
    logger.info("短地址 http://%s（自动跳 %d）", cfg()["lan"], PORT)
    return srv


def main():
    os.makedirs(DATA, exist_ok=True)
    c = load_config()
    threading.Thread(target=tv_loop, name="tv", daemon=True).start()
    start_shortcut_listener()
    ThreadingHTTPServer.allow_reuse_address = False
    srv = ThreadingHTTPServer(("0.0.0.0", PORT), Handler)
    srv.daemon_threads = True
    logger.info("gktv listening on http://%s:%d  tv=%s  url=%s",
                "0.0.0.0", PORT, serial(), tv_url())
    print("gktv on %d -> %s" % (PORT, tv_url()), flush=True)
    srv.serve_forever()


if __name__ == "__main__":
    main()
