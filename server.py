# -*- coding: utf-8 -*-
"""
个人工作台后端 (Workbench Server)
- 提供工作台单页与只读数据接口（前端零运算，聚合统计全部在这里完成）
- 只读连接各子项目 SQLite 数据库（WAL 模式并发安全）
- 管理子服务进程：按 apps.json 拉起 / 健康检查 / 停止
运行: python server.py   （端口 58990，由 launch.vbs 静默拉起）
"""
import os
import re
import sys
import json
import time
import gzip as _gzip
import base64
import hashlib
import shlex
import shutil
import socket
import sqlite3
import logging
import datetime
import threading
import subprocess
import urllib.request
import urllib.error
from urllib.parse import urlsplit, urlencode
from concurrent.futures import ThreadPoolExecutor

from flask import Flask, g, jsonify, request, redirect, send_from_directory, send_file, Response

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
LOG_DIR = os.path.join(BASE_DIR, "logs")
STATIC_DIR = os.path.join(BASE_DIR, "static")
DATA_DIR = os.path.join(BASE_DIR, "data")      # 迁移应用的数据（data/<name>/<name>.db，工作台只读）
os.makedirs(LOG_DIR, exist_ok=True)
os.makedirs(DATA_DIR, exist_ok=True)


def _redirect_output():
    """launch.vbs 用 pythonw 静默启动时 sys.stdout 为 None，
    这里把输出落到 logs/，方便排查启动失败。控制台运行时保持原样。"""
    if sys.stdout is not None and sys.stderr is not None:
        return
    sys.stdout = open(os.path.join(LOG_DIR, "workbench_stdout.log"),
                      "a", encoding="utf-8", errors="replace")
    sys.stderr = open(os.path.join(LOG_DIR, "workbench_stderr.log"),
                      "a", encoding="utf-8", errors="replace")


_redirect_output()
logging.getLogger("werkzeug").setLevel(logging.WARNING)   # 访问日志不落盘

STARTED_AT = datetime.datetime.now().isoformat(timespec="seconds")
_SRC = os.path.abspath(__file__)
# 启动时 import 进来的本地模块也要一并监视：只盯 server.py 的话，改了 setting_api.py
# （APP_LABELS / PROVIDER_MODELS / 路由）进程不会被认为是旧代码 —— 设置页会**静默跑旧逻辑**，
# 表现为「新注册的应用在设置页里看不见、新加的模型选不了」，而且没有任何报错。
_WATCHED = [_SRC,
            os.path.join(BASE_DIR, "system", "setting", "setting_api.py"),
            # 鉴权中心同理：改了 auth_core/auth_api 而不重启，登录逻辑还是旧的
            os.path.join(BASE_DIR, "system", "auth", "auth_core.py"),
            os.path.join(BASE_DIR, "system", "auth", "auth_api.py"),
            # 通知中枢的四个模块同理：改了 notify_api/hub/cards/config 而不重启，
            # 表现是「测试推送还是老样式」「改了限流没生效」，一样没有任何报错。
            *[os.path.join(BASE_DIR, "system", "notify", name)
              for name in ("notify_api.py", "hub.py", "cards.py", "config.py", "feishu.py")],
            # 请求级可观测：改了采样/聚合逻辑同样需要重启才生效
            os.path.join(BASE_DIR, "system", "obs", "reqstats.py"),
            # 桌面卡片聚合器：改了这儿也要重启，否则卡片跑的是旧 builder
            os.path.join(BASE_DIR, "system", "widgets.py"),
            # 外网访问隧道管理
            os.path.join(BASE_DIR, "system", "tunnel.py"),
            # AI 中继：改了选择器/端口必须重启，否则手机端读的仍是旧 DOM 规则
            os.path.join(BASE_DIR, "system", "ai_relay.py")]
_SRC_MTIME_AT_BOOT = {p: os.path.getmtime(p) for p in _WATCHED if os.path.exists(p)}


def _stale():
    """被监视的源文件在本进程启动之后被改过 → 当前进程跑的是旧代码。

    Windows 允许第二个 socket 重复 bind 127.0.0.1:58990（连接只会进先绑定的那个），
    所以「端口活着」并不等于「跑的是最新代码」。launch.vbs 靠这个标记决定先停再起。
    """
    for path, mtime0 in _SRC_MTIME_AT_BOOT.items():
        try:
            if os.path.getmtime(path) > mtime0:
                return True
        except OSError:
            continue
    return False


APPS_PATH = os.path.join(BASE_DIR, "app", "apps.json")
PORT = int(os.environ.get("WORKBENCH_PORT", "58990"))
# 监听地址：默认只听回环（桌面模式）。要让手机接入时设 WORKBENCH_HOST=0.0.0.0，
# 或启动参数带 --public —— WMI/计划任务这类方式拉起进程时环境变量不好传，参数更可靠。
HOST = os.environ.get("WORKBENCH_HOST") or ("0.0.0.0" if "--public" in sys.argv else "127.0.0.1")
HEALTH_TTL = 2.0          # 端口状态缓存秒数
HEALTH_TIMEOUT = 3.0      # 单次健康探测超时（子服务响应可能较慢）
LAUNCH_WAIT = 90          # 拉起子服务后最长等待就绪秒数（finacal 初始化约 45s）

# 移动端接入：非回环来源必须持登录会话（system/auth 签发），且只能访问 /m 与 /api/m/*
MOBILE_DIR = os.path.join(STATIC_DIR, "mobile")
LOCAL_ADDRS = ("127.0.0.1", "::1")

app = Flask(__name__, static_folder=None)
app.json.ensure_ascii = False          # Flask 2.3+ 写法，保证中文不被转义


@app.after_request
def _gzip_text(resp):
    """文本 / JSON 响应统一 gzip。

    手机走蜂窝时 m.js(70KB)、todo/bootstrap(109KB) 这类未压缩响应是「卡」的主因；
    走隧道时省流量的同时首屏也快一截。只压文本类，图片等二进制原样透传。"""
    try:
        if resp.direct_passthrough or resp.status_code >= 300:
            return resp
        ct = (resp.headers.get("Content-Type") or "").lower()
        if not (ct.startswith("text/") or ct.startswith("application/json")
                or "javascript" in ct or "xml" in ct):
            return resp
        if resp.headers.get("Content-Encoding"):
            return resp
        if "gzip" not in (request.headers.get("Accept-Encoding") or "").lower():
            return resp
        data = resp.get_data()
        if len(data) < 1024:
            return resp
        resp.set_data(_gzip.compress(data, 6))
        resp.headers["Content-Encoding"] = "gzip"
        resp.headers["Vary"] = "Accept-Encoding"
        resp.headers.pop("ETag", None)       # 压缩后原 ETag 已不代表当前字节
        resp.headers["Content-Length"] = str(len(resp.get_data()))
    except Exception:
        pass
    return resp

# 应用与系统解耦：各应用是独立服务（system/<name>/server.py，独立端口），
# 由工作台按 app/apps.json 拉起/停止；工作台不内嵌任何应用代码。
# 设置（LLM/Logo）属于系统本身，留在工作台内：system/setting 蓝图。
from system.setting import setting_api                     # noqa: E402
app.register_blueprint(setting_api.bp, url_prefix="/api/setting")

# 通知中枢：子应用投递事件 → 按策略（去重/限流/免打扰）推到飞书/桌面。
# 挂在主进程而不是单独起服务：出站只是几个 JSON POST（纯标准库），
# 单独起进程白白多一个端口 + 一套启停；入站的飞书长连接才需要独立进程（见 system/feishu）。
from system.notify import notify_api                       # noqa: E402
app.register_blueprint(notify_api.bp, url_prefix="/api/notify")

# 鉴权中心：用户名+密码登录、会话管理、登录日志（data/auth/auth.db）。
# 同样挂在主进程：网关鉴权必须在每个请求进来时做（before_request），
# 独立进程做不到 —— 主进程不认识别家的会话 Cookie。
from system.auth import auth_api, auth_core                # noqa: E402
auth_core.init_db()
app.register_blueprint(auth_api.bp, url_prefix="/api/auth")
auth_api.bind_workbench(HOST, PORT)

# 请求级可观测：内存环形缓冲记账，供 Ops 汇总展示（P2-2，不落盘）
from system.obs import reqstats                          # noqa: E402

# 桌面卡片 · 扩展聚合器（tsp/password/black/weather/feishu/tvremote/gktv/
# crossborder/datahub/scheduler/agent/ingest/ops 这 13 张卡）
from system import widgets                                # noqa: E402
from system import tunnel                                 # noqa: E402
# 考试节点 → 日历 / 倒计时（数据只读 data/gongkao/schedules.json）
from system import exam_sched                             # noqa: E402
# 电脑端 AI 应用（WorkBuddy / Qoder CN / MiniMax）的 CDP 中继
from system import ai_relay                               # noqa: E402

# 系统指标采样器（内存 / CPU / 进程占用）：与「系统大师」应用页共用同一份实现
# （system/sysinfo.py），后台 1s 采一次，卡片只读快照，不在请求里现采。
from system import sysinfo                                # noqa: E402


def _bind_setting_runtime():
    """把工作台运行时状态交给设置模块（资源管理页用），避免循环导入。"""
    setting_api.bind_workbench(load_apps=load_apps, procs=_procs,
                               pid_by_port=_pid_by_port, refresh_states=_refresh_states,
                               log_dir=LOG_DIR, port=PORT)

_pool = ThreadPoolExecutor(max_workers=16)
_health_cache = {"ts": 0.0, "states": {}}
_health_lock = threading.Lock()
_procs = {}               # id -> subprocess.Popen（仅记录由工作台拉起的进程）


# ---------------------------------------------------------------- 统一鉴权网关
# 所有来源（含本机桌面）都要用户名+密码登录（会话由 system/auth 签发，
# Cookie 名见 auth_core.SESSION_COOKIE）。两条规则：
#   1. 未登录：页面跳 /login（本机）或 /m/login（非本机），接口一律 401 JSON
#   2. 已登录的非本机会话只允许 /m、/api/m/*、/static/mobile/* —— 拉起进程、
#      模型配置、桌面页面等一律不对外开放（白名单而非黑名单，新增接口默认不暴露）
MOBILE_ALLOW = ("/m/", "/api/m/", "/static/mobile/")

# 免登录白名单：健康检查（launch.vbs 就绪探测）、登录页与登录接口、
# iOS 连通性探针（App 的 WebView 是跨源的）、描述文件下载。
# 全是"不含任何业务数据"的端点 —— 多一个都是攻击面，新增接口默认不放进来。
AUTH_EXEMPT = ("/api/health", "/favicon.ico", "/api/m/ping",
               "/api/m/v2/ping", "/api/m/v2/login",
               "/login", "/api/auth/login", "/api/auth/verify", "/m/login",
               "/m/doh.mobileconfig")
AUTH_EXEMPT_PREFIX = ("/ios/",)

# 通知中枢的**内部投递口**：这些是「本机子应用 ↔ 主进程」的进程间通道，
# 调用方是独立进程（待办 / 媒体 / 热点 / 情报 / 运维），拿不到浏览器的会话 Cookie。
# 鉴权中心上线后它们全被 401 挡在门外 —— 表现是「通知一条都发不出去」，
# 而且子应用侧只留一行 HTTPError，没有任何业务报错，很难一眼看出是网关挡的。
# 这里只给**本机**放行，远端一律走正常鉴权（理由同 /api/obs/ 那一节：
# 本机进程本来就能直连各子应用端口，没有新增暴露面）。
# 注意 /api/notify/action 放行后仍要过蓝图自己的 X-Notify-Token 校验 ——
# 这里只是让它**够得着**那道校验，不是把它撤掉。
NOTIFY_LOCAL_PATHS = ("/api/notify/event", "/api/notify/send", "/api/notify/action")


# 反向代理 / 隧道（cloudflared、nginx、frp 的 http 模式等）都会带上这些头之一。
# 它们是从本机回连工作台的，request.remote_addr 会是 127.0.0.1 ——
# 若只看 remote_addr，公网流量会被误判成「本机」而完全跳过鉴权。
FORWARD_HEADERS = ("X-Forwarded-For", "X-Forwarded-Host", "X-Forwarded-Proto",
                   "Forwarded", "X-Real-IP", "CF-Connecting-IP", "CF-Ray")


def _is_local():
    """请求是否真的来自本机：回环地址，且不带任何转发头。

    局域网客户端自己伪造转发头只会让判定更严（需要口令），没有提权空间。
    已知局限：裸 TCP 转发（socat、ssh -L 这类不改写 HTTP 头的方式）在请求里
    留不下痕迹，无法识别——不要用那种方式把工作台暴露到公网。
    """
    if any(h in request.headers for h in FORWARD_HEADERS):
        return False
    return request.remote_addr in LOCAL_ADDRS or request.remote_addr is None


def _is_https():
    """本次请求最终是否走 HTTPS：经隧道时看 X-Forwarded-Proto，直连时看 scheme。"""
    proto = (request.headers.get("X-Forwarded-Proto") or "").split(",")[0].strip().lower()
    return (proto or request.scheme) == "https"


MOBILE_ACCESS_LOG = os.path.join(LOG_DIR, "mobile_access.log")


def _log_mobile_hit(path):
    """把「非本机来的请求」落一行盘。

    工作台的 werkzeug 被压到 WARNING（见文件头），平时**不记访问日志**——
    手机连不上时就完全无法判断请求到底有没有到达服务端（只能靠 netstat 蹲守）。
    这里只记非本机请求，量极小，而且正好是排查手机/隧道问题时唯一需要的那部分。
    记账失败绝不冒泡：日志问题不能影响请求本身。
    """
    try:
        if os.path.exists(MOBILE_ACCESS_LOG) and os.path.getsize(MOBILE_ACCESS_LOG) > 2 * 1024 * 1024:
            os.replace(MOBILE_ACCESS_LOG, MOBILE_ACCESS_LOG + ".1")     # 留一份上一次的，别把盘吃满
        with open(MOBILE_ACCESS_LOG, "a", encoding="utf-8") as f:
            f.write("%s\t%s\t%s\t%s\n" % (
                datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
                request.remote_addr or "-", request.method, path))
    except Exception:                                           # noqa: BLE001
        pass


def _auth_deny(path):
    """未登录的统一出口：API 401 JSON；页面 302 到登录页并记住原地址。

    本机去桌面登录页 /login，非本机去手机登录页 /m/login。
    """
    if path.startswith("/api/"):
        return jsonify({"ok": False, "msg": "未登录或会话已过期", "need_login": True}), 401
    orig = path + (("?" + request.query_string.decode("utf-8", "ignore"))
                   if request.query_string else "")
    target = "/m/login" if not _is_local() else "/login"
    return redirect(target + "?" + urlencode({"next": orig}))


@app.before_request
def _auth_guard():
    """每个请求的鉴权门（含本机）。身份写入 flask.g 供蓝图使用：
    g.auth_user（已登录用户 dict 或 None）、g.auth_bootstrap（零用户引导态）。"""
    path = request.path
    g.req_t0 = time.perf_counter()          # P2-2 请求耗时起点（放最前，鉴权耗时也算进去）
    g.req_path = path
    g.auth_user = None
    g.auth_bootstrap = False
    if not _is_local():
        _log_mobile_hit(path)   # 放最前面：哪怕待会儿被 401/302 挡掉，也要留下「它来过」的证据

    # 1) 免登录白名单（健康检查 / 登录页 / 登录接口 / iOS 描述文件）
    if path in AUTH_EXEMPT or path.startswith(AUTH_EXEMPT_PREFIX):
        return None

    # 1.5) 请求观测接口：只给本机（Ops 汇总用）。远端仍按未登录/无权限处理，
    #      绝不能不鉴权地暴露路由名与调用量。
    if path.startswith("/api/obs/"):
        return None if _is_local() else _auth_deny(path)

    # 1.6) 通知中枢的内部投递口（事件投递 / 同步发卡 / 飞书按钮回传）：
    #      调用方是本机独立进程，没有会话 Cookie —— 只给本机放行，远端照常鉴权。
    if path.rstrip("/") in NOTIFY_LOCAL_PATHS:
        return None if _is_local() else _auth_deny(path)

    # 2) 零用户引导：一个用户都还没有时，仅本机放行（设置页会提示创建第一个
    #    管理员，建号接口就在白名单之外、靠这个引导态获得临时管理员权）。
    #    非本机绝不放行 —— 远端永远不可能越过「创建管理员」这道门。
    if not auth_core.has_users():
        if _is_local():
            g.auth_bootstrap = True
            return None
        return _auth_deny(path)

    # 3) 会话校验（库里存 token 哈希；用户被停用/会话被吊销/过期都进不来）
    user = auth_core.check_session(request.cookies.get(auth_core.SESSION_COOKIE) or "")
    if user is None:
        return _auth_deny(path)
    g.auth_user = user

    # 4) 已登录的非本机会话：只放行移动端白名单（桌面全功能仅限本机会话）
    if not _is_local() and not (path == "/m" or path.startswith(MOBILE_ALLOW)):
        # 接口给 JSON 403，页面才跳转——别让 API 调用方收到一个 HTML 重定向
        if path.startswith("/api/"):
            return jsonify({"ok": False, "msg": "该接口不对移动端开放"}), 403
        return redirect("/m/")
    return None


@app.after_request
def _req_metrics(resp):
    """请求级可观测：只记内存（不落盘），静态资源与观测接口自身跳过（P2-2）。"""
    try:
        t0 = getattr(g, "req_t0", None)
        path = getattr(g, "req_path", "")
        if t0 is not None and not reqstats.skip(path):
            reqstats.record(request.method, path, resp.status_code,
                            (time.perf_counter() - t0) * 1000)
    except Exception:                                          # noqa: BLE001
        pass
    return resp


# ---------------------------------------------------------------- 配置
def load_apps():
    with open(APPS_PATH, "r", encoding="utf-8") as f:
        cfg = json.load(f)
    return cfg


_APPS_LOCK = threading.Lock()


def save_apps(cfg):
    """原子写回 apps.json（先写 .tmp 再 replace，避免写完一半被读到）。

    只改「随工作台启动」这类开关，其余字段与顺序原样保留。两个坑都要显式处理，
    否则每次点开关都会整文件重写、diff 里全是噪音：

      - newline=""  关掉文本模式的行尾翻译（Windows 下会把 \\n 写成 \\r\\n）；
      - 不补末尾换行，与原文件保持一致。
    """
    with _APPS_LOCK:
        tmp = APPS_PATH + ".tmp"
        with open(tmp, "w", encoding="utf-8", newline="") as f:
            json.dump(cfg, f, ensure_ascii=False, indent=2)
        os.replace(tmp, APPS_PATH)


def child_python(app_cfg):
    """子服务使用的 Python 解释器：优先项目自带 venv，其次 python.exe（避免继承 pythonw）。"""
    root = load_apps().get("root", "<PERSONAL_ROOT>")
    if app_cfg.get("venv"):
        venv_py = os.path.join(root, app_cfg["workdir"], app_cfg["venv"].replace("/", os.sep))
        if os.path.exists(venv_py):
            return venv_py
    base = sys.executable
    sibling = os.path.join(os.path.dirname(base), "python.exe")
    if os.path.exists(sibling):
        return sibling
    return base


def child_node(app_cfg):
    """Node 子服务的解释器：node_bin → PATH → 常见安装位置。

    工作台由 launch.vbs 用 pythonw 拉起，PATH 不一定含 Node（本机 node 装在
    D:/nodejs，既不在用户 PATH 也不在默认系统 PATH 里），不能只靠 which。
    """
    candidates = [app_cfg.get("node_bin") or os.environ.get("WORKBENCH_NODE_BIN"),
                  shutil.which("node"),
                  "D:/nodejs/node.exe",
                  os.path.join(os.environ.get("ProgramFiles", "C:/Program Files"),
                               "nodejs", "node.exe"),
                  os.path.join(os.environ.get("LOCALAPPDATA", ""),
                               "Programs", "nodejs", "node.exe")]
    for path in candidates:
        if path and os.path.exists(path):
            return path
    return "node"


# ---------------------------------------------------------------- 健康检查
# 探测目标全是 127.0.0.1，绝不能走代理：urllib 默认会读环境变量/注册表里的代理
# 设置（HTTP_PROXY、系统代理等）。工作台若在带代理变量的环境里启动（或注册表
# 系统代理开着而代理进程已关），localhost 探测会被劫持到死代理上，SYN_SENT 卡
# 死、所有应用被误判"未运行"（2026-09-13 实锤事故：探测连接全部卡在
# 127.0.0.1:7890，Clash 已关）。因此这里用空 ProxyHandler 的专用 opener 直连。
_OPENER_NO_PROXY = urllib.request.build_opener(urllib.request.ProxyHandler({}))


def _http_ok(url, timeout=HEALTH_TIMEOUT):
    try:
        req = urllib.request.Request(url, method="GET",
                                     headers={"User-Agent": "workbench/1.0"})
        _OPENER_NO_PROXY.open(req, timeout=timeout)
        return True
    except urllib.error.HTTPError:
        return True          # 服务有响应即视为在线（404/500 也说明端口活着）
    except Exception:
        return False


def _port_open(port, timeout=0.25):
    """端口有没有人在 listen —— 只做 TCP connect，不发 HTTP。

    用途：启动等待时先廉价预检。本机对**未监听**端口的 connect 实测要 ~2s 才
    返回 ECONNREFUSED（安全软件/驱动层把 SYN 扣住了，不是正常的立即 refused），
    直接调 _http_ok 等于每轮白等 2s。这里用 0.25s 超时把单轮压到 0.25s。
    """
    if not port:
        return False
    try:
        with socket.create_connection(("127.0.0.1", int(port)), timeout=timeout):
            return True
    except OSError:
        return False


def _probe(a):
    """先探测 health_url，超时/失败再回落到站点根路径。

    控制中台的 /api/projects 会串行轮询 8 个子项目端口，实测响应可达 2s 以上，
    因此这里放宽超时并增加一层根路径兜底，避免"已在运行却被判定为未启动"。
    """
    if _http_ok(a["health_url"]):
        return True
    parts = urlsplit(a.get("open_url") or "")
    if not (parts.scheme and parts.netloc):
        return False
    root = f"{parts.scheme}://{parts.netloc}/"
    return root != a["health_url"] and _http_ok(root)


def _refresh_states(force=False):
    """各应用运行状态：一次 netstat 取全部监听端口（实测 ~50ms，自带缓存），
    端口在监听即视为运行。

    原实现对每个应用 HTTP 探测 health_url，而多数应用的 health_url 是重数据
    接口（/api/indices、/api/articles 等），一次全量刷新实测可达 15s——
    这是工作台启动慢、应用打开慢的主因（2026-09-17 实测 /api/apps 15s、
    /api/widgets/apps 21s）。HTTP 探测只保留在 launch 等待就绪一处。"""
    now = time.time()
    with _health_lock:
        if not force and now - _health_cache["ts"] < HEALTH_TTL:
            return _health_cache["states"]
    cfg = load_apps()
    ports = _listening_pids(force=force)
    states = {a["id"]: bool(a.get("enabled") and a.get("port") in ports)
              for a in cfg["apps"]}
    with _health_lock:
        _health_cache["ts"] = now
        _health_cache["states"] = states
    return states


def is_running(app_id):
    return _refresh_states().get(app_id, False)


def app_by_id(app_id):
    cfg = load_apps()
    for a in cfg["apps"]:
        if a["id"] == app_id:
            return a, cfg
    return None, cfg


def public_app(a, states):
    # hosted：工作台内建应用（无独立端口/进程，如鉴权中心），恒"运行"，
    # url 置空 —— 前端点击时不走 iframe，而是打开对应的设置分区。
    hosted = bool(a.get("hosted"))
    return {
        "id": a["id"],
        "name": a["name"],
        "description": a.get("description", ""),
        "icon": a.get("icon", "📦"),
        "color": a.get("color", "#888"),
        "port": None if hosted else a.get("port"),
        "url": "" if hosted else a.get("open_url", f"http://127.0.0.1:{a.get('port')}"),
        "hosted": hosted,
        "internal": bool(a.get("internal")),
        "enabled": bool(a.get("enabled")),
        "autostart": bool(a.get("autostart")),
        "running": True if hosted else bool(states.get(a["id"])),
        "managed": False if hosted else a["id"] in _procs,
    }


# ---------------------------------------------------------------- 子进程管理
def _spawn(a, cfg):
    prev = _procs.get(a["id"])
    if prev is not None and prev.poll() is None:
        return prev                     # 前一次拉起仍存活，避免重复启动
    if _pid_by_port(a.get("port")):
        return None                     # 端口已在监听（上次残留 / 手动启动 / 健康探测抖动），
                                        # 不再重复拉起——否则同一个应用会堆出多个进程
    root = cfg.get("root", "<PERSONAL_ROOT>")
    cwd = os.path.join(root, a["workdir"].replace("/", os.sep))
    cmd = shlex.split(a["command"], posix=False)
    runtime = (a.get("runtime") or "python").lower()
    if runtime == "node":
        cmd[0] = child_node(a)
    elif runtime == "python":
        cmd[0] = child_python(a)
    else:
        cmd[0] = shutil.which(cmd[0]) or cmd[0]
    log = open(os.path.join(LOG_DIR, f"{a['id']}.log"), "ab")
    env = os.environ.copy()
    env["CC_NO_BROWSER"] = "1"          # 控制中台被拉起时不自动弹浏览器
    env["PYTHONUNBUFFERED"] = "1"
    flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    proc = subprocess.Popen(cmd, cwd=cwd, stdout=log, stderr=log,
                            creationflags=flags, env=env)
    _procs[a["id"]] = proc
    return proc


_PORT_PID_TTL = 10.0      # 端口->PID 缓存秒数；避免每次请求对每个应用各 spawn 一次 netstat
_port_pid_cache = {"ts": 0.0, "map": {}}
_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)   # pythonw 下 spawn 控制台程序必须加，
                                                          # 否则每次都会在桌面弹出 cmd 窗口


def _listening_pids(force=False):
    """一次 netstat 拿到全部监听端口->PID 映射（带短缓存）。force=True 绕过缓存，
    供停止/启动应用后立即取最新状态。"""
    now = time.time()
    if not force and now - _port_pid_cache["ts"] < _PORT_PID_TTL:
        return _port_pid_cache["map"]
    mapping = {}
    try:
        out = subprocess.run(["netstat", "-ano", "-p", "TCP"], capture_output=True,
                             timeout=10, creationflags=_NO_WINDOW).stdout
        for line in out.decode("utf-8", "ignore").splitlines():
            parts = line.split()
            # 形如：TCP  127.0.0.1:58004  0.0.0.0:0  LISTENING  63712
            if len(parts) >= 5 and parts[3] == "LISTENING":
                try:
                    mapping[int(parts[1].rsplit(":", 1)[-1])] = int(parts[4])
                except ValueError:
                    pass
    except Exception:
        pass
    _port_pid_cache["ts"] = now
    _port_pid_cache["map"] = mapping
    return mapping


def _pid_by_port(port, force=False):
    """通过 netstat 找到监听该端口的进程 PID。
    服务可能由工作台、控制中台或手动启动，只要端口在监听就能定位到进程。

    force=True 绕开 10s 的端口缓存——判定「子进程退出后端口是不是真没了」
    必须用实时数据，否则拿到旧缓存会把已死的进程当成还活着。"""
    if not port:
        return None
    return _listening_pids(force=force).get(int(port))


def _kill(a):
    """停止服务：优先杀工作台自己拉起的进程；否则按端口定位 PID（/T 连子进程）。"""
    proc = _procs.pop(a["id"], None)
    pid = proc.pid if proc is not None else _pid_by_port(a.get("port"))
    if pid is None:
        return False, "服务未在运行"
    try:
        if sys.platform == "win32":
            subprocess.run(["taskkill", "/F", "/T", "/PID", str(pid)],
                           capture_output=True, timeout=10, creationflags=_NO_WINDOW)
        elif proc is not None:
            proc.terminate()
        else:
            import signal as _signal
            import os as _os
            _os.kill(pid, _signal.SIGTERM)
        return True, "已停止"
    except Exception as e:
        return False, f"停止失败：{e}"


# ---------------------------------------------------------------- 看门狗：子应用崩溃自动重拉
_WATCHDOG_INTERVAL = 180.0     # 巡检周期（秒）
_WATCHDOG_MIN_GAP = 60.0       # 同一应用两次重拉的最小间隔（防崩溃风暴）
_watchdog_restart_ts = {}      # app_id -> 上次重拉时间戳
_user_stopped = set()          # 用户主动 quit 的应用：看门狗不碰，尊重停止意图


def _watchdog_tick():
    """巡检 autostart 且 enabled 的子应用，端口掉了就自动重拉。

    判定依据（与「用户主动 quit」严格区分）：
      - 仅看护 apps.json 里 autostart=true 且 enabled=true 的应用；
      - 只看「端口是否还在监听」这唯一可靠的存活判据：端口没了 = 挂了（崩溃、
        主进程重启留下的孤儿进程死亡都算），重拉即可；
      - 用户主动 quit 的应用会被 api_quit 加进 _user_stopped，看门狗跳过，不会被
        无脑拉起；再次 launch 时从集合移除，恢复看护。
    依赖 _spawn 自带的「端口已在监听就不重复拉起」守卫，对正在运行的孤儿进程
    （端口在监听）完全不会动，也不要求子进程必须由本主进程 spawn。
    """
    try:
        cfg = load_apps()
    except Exception:
        return
    now = time.time()
    for a in cfg["apps"]:
        if not (a.get("enabled") and a.get("autostart")):
            continue
        if a["id"] in _user_stopped:
            continue  # 用户主动停，尊重意图
        port = a.get("port")
        if port and _pid_by_port(port):
            continue  # 端口在监听，活着
        # 端口没监听 = 挂了 → 重拉，带最小间隔保护防崩溃风暴
        last = _watchdog_restart_ts.get(a["id"], 0)
        if now - last < _WATCHDOG_MIN_GAP:
            continue
        print(f"[watchdog] {a['id']} 端口 {port} 未监听，自动重拉", flush=True)
        _watchdog_restart_ts[a["id"]] = now
        try:
            _spawn(a, cfg)
        except Exception as e:
            print(f"[watchdog] {a['id']} 重拉失败：{e}", flush=True)


def _watchdog_loop():
    """看门狗后台线程主体。"""
    while True:
        try:
            time.sleep(_WATCHDOG_INTERVAL)
        except Exception:
            break
        try:
            _watchdog_tick()
        except Exception:
            pass


# ---------------------------------------------------------------- 只读数据源
ROOT = load_apps().get("root", "<PERSONAL_ROOT>")


def _p(rel):
    """把 apps.json / 数据源表里的相对路径拼成绝对路径。"""
    return os.path.join(ROOT, *rel.split("/"))


def _src_path(cfg):
    """数据源绝对路径。已迁入工作台的应用标 abs=true，路径相对本仓库根。"""
    if cfg.get("abs"):
        return os.path.join(BASE_DIR, *cfg["path"].split("/"))
    return _p(cfg["path"])


# 已迁移进工作台的应用数据：每个应用一个目录 data/<name>/<name>.db，读写均在工作台内完成
TODO_DB = os.path.join(DATA_DIR, "todo", "todo.db")
# 金融看板已迁入：数据入口统一走 data/finacal/（Junction 回指原库，见 system/finacal/server.py）
FINACAL_DB = os.path.join(DATA_DIR, "finacal", "stock_wealth.db")
# 金融看板服务（行情现算走它：指数/COMEX/持仓昨收，主进程不重复实现抓取）
FINACAL_API = "http://127.0.0.1:58006"

# 各子应用的数据源（全部只读）。加密库 / 缺失 / 结构变化时，
# 对应卡片会自动降级为"仅显示运行状态"，不会让整个接口失败。
DATA_SOURCES = {
    "todo":     {"kind": "sqlite", "path": "todo/app/data/todo.db"},
    "health":   {"kind": "sqlite", "path": "health/app/data/health.db"},
    "career":   {"kind": "sqlite", "path": "career/app/backend/data/career.db"},
    "assets":   {"kind": "sqlite", "path": "assets/app/data/assets.db"},
    "accounts": {"kind": "sqlite", "path": "accounts/app/data/accounts.db"},
    "media":    {"kind": "sqlite", "path": "media/app/backend/data/media_publisher.db"},
    "finacal":  {"kind": "sqlite", "path": "data/finacal/stock_wealth.db", "abs": True},
    "housing":  {"kind": "json",   "path": "house/data/house_price.json"},
}

PRIO_LABEL = {"high": "高", "mid": "中", "low": "低"}


def due_label(due, today):
    """截止日期的展示文案，全部在后端算好，前端不再做任何日期比较。"""
    if not due:
        return "无期限"
    if due < today:
        return f"逾期 {due[5:]}"
    if due == today:
        return "今天"
    return due[5:]


def ro_connect(db_path):
    if not os.path.exists(db_path):
        return None
    conn = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True, timeout=5)
    conn.row_factory = sqlite3.Row
    return conn


def _tables(conn):
    """列出表名（失败返回空列表）。"""
    try:
        return [r[0] for r in conn.execute(
            "SELECT name FROM sqlite_master WHERE type='table' ORDER BY name")]
    except Exception:
        return []


def _scalar(conn, sql, args=()):
    """取单个标量值，任何异常都返回 None（数据源结构不确定时的安全兜底）。"""
    try:
        row = conn.execute(sql, args).fetchone()
        return None if row is None else row[0]
    except Exception:
        return None


# ---------------------------------------------------------------- 应用卡片指标
def _num(v):
    """把后端算出的值格式化成展示字符串（前端拿到什么显示什么，不做运算）。"""
    if v is None:
        return "--"
    if isinstance(v, str):
        if len(v) == 10 and v[4] == "-" and v[7] == "-":   # YYYY-MM-DD → MM-DD
            return v[5:]
        return v
    try:
        f = float(v)
        if f == int(f):
            n = int(f)
            return f"{n:,}" if abs(n) >= 10000 else str(n)
        return f"{f:,.1f}"
    except Exception:
        return str(v)


# ---------------------------------------------------------------- 应用卡片
# 卡片形态与待办大卡片完全一致：标题栏 + 环形图(可选) + 4 个统计数字 + 明细列表 + 进度条。
# 输出结构：{"ok", "ring":{"pct","label"}|None, "metrics":[{"k","v","cls"}],
#            "rows":[{"l","r","s"}], "bars":[{"k","pct"}], "note"}
# 所有数字、百分比、状态色标记都在这里算好，前端只渲染。

def _card_limit(rows, n=5):
    return rows[:n]


def _card_sql(rel, metrics_sql, rows_sql, note, row_fmt, ring=None, bars=None):
    """通用 SQLite 卡片：metrics_sql = [(标签, SQL[, 色级])]；row_fmt 把行转成 {l,r,s}。
    bars = 进度条 [{"k": 标签, "pct": 0-100}]，与待办卡片底部的计划进度条同款式。"""
    # rel 可以是仓库内相对路径（走 _p 拼到数据源根），也可以是已迁移应用的绝对路径
    path = rel if os.path.isabs(rel) else _p(rel)
    empty = {"ok": False, "note": "数据源不存在", "metrics": [], "rows": [], "ring": None, "bars": []}
    if not os.path.exists(path):
        return empty
    try:
        conn = ro_connect(path)
        if conn is None:
            return empty
        try:
            metrics = []
            for item in metrics_sql:
                k, sql = item[0], item[1]
                cls = item[2] if len(item) > 2 else ""
                metrics.append({"k": k, "v": _num(_scalar(conn, sql)), "cls": cls})
            raw = conn.execute(rows_sql).fetchall()
        finally:
            conn.close()
        return {"ok": True, "note": note, "metrics": metrics, "ring": ring,
                "bars": bars or [],
                "rows": _card_limit([row_fmt(dict(r)) for r in raw])}
    except Exception as e:
        empty["note"] = f"读取失败：{type(e).__name__}"
        return empty


def _clip(s, n=15):
    s = str(s or "")
    return s if len(s) <= n else s[: n - 1] + "…"


MEDIA_DB = "media/app/backend/data/media_publisher.db"
# 发布渠道中文名（卡片明细行右侧展示发布渠道）
MEDIA_PLATFORM_CN = {"baijiahao": "百家号", "weixin": "微信", "toutiao": "头条",
                     "toutiao_micro": "微头条", "xiaohongshu": "小红书",
                     "zhihu": "知乎", "reddit": "Reddit"}


def _card_media():
    """媒体发帖平台：今日发布次数 + 昨日收入，明细为今天发布的文章。
    （不画环形/进度条——今日口径下没有「率」可算）

    收入口径（2026-10-19 修）：platform_daily_income 里混着两种语义 ——
    `source='weixin_ad_cum'` 是微信流量主的**累计收入**台账（48.61 那种，每天一行），
    其它 source 才是**当日/昨日增量**。直接 SUM 当天会把累计当收入 → 卡片显示 48.6。
    所以必须排除累计行，取 base（昨日）的增量；昨日还没结算时回退到最近有收入的结算日，
    并把真实结算日写进副标题，绝不静默把别的日期当成昨日。
    """
    empty = {"ok": False, "note": "数据源不存在", "metrics": [], "rows": [],
             "ring": None, "bars": []}
    conn = ro_connect(_p(MEDIA_DB))
    if conn is None:
        return empty
    today = income = income_date = cum = None
    rows = []
    NOT_CUM = "(source IS NULL OR source<>'weixin_ad_cum')"
    try:
        today = _scalar(conn, "SELECT COUNT(*) FROM hotspot_publish_queue "
                              "WHERE status='success' AND date(finished_at)=date('now','localtime')")
        # 昨日增量（平台收入都是 T+1 结算）：只取增量口径，不带累计台账
        inc = conn.execute(
            "SELECT COALESCE(SUM(income),0) AS s, MAX(income_date) AS d "
            "FROM platform_daily_income "
            "WHERE income_date=date('now','localtime','-1 day') AND " + NOT_CUM).fetchone()
        income, income_date = (inc[0] or 0), inc[1]
        # 累计台账单独取一条，只放到副标题当参照——绝不参与「收入」数值
        cum = _scalar(conn, "SELECT income FROM platform_daily_income "
                            "WHERE source='weixin_ad_cum' ORDER BY income_date DESC LIMIT 1")
        rows = conn.execute(
            "SELECT q.target_platform p, a.title t, a.id aid "
            "FROM hotspot_publish_queue q LEFT JOIN articles a ON a.id = q.article_id "
            "WHERE q.status='success' AND date(q.finished_at)=date('now','localtime') "
            "ORDER BY q.finished_at DESC LIMIT 5").fetchall()
    except Exception as e:
        empty["note"] = f"读取失败：{type(e).__name__}"
        return empty
    finally:
        conn.close()

    def _yuan(v, digits=None):
        v = float(v or 0)
        if digits is None:
            digits = 2 if abs(v) < 10 else 1
        return f"{v:,.{digits}f}"

    # 收入是 T+1 结算的 → 卡片给「昨日收入」，今日永远拿不到；
    # 副标题把微信累计和结算日一起带上，避免再把 48.6 那种累计数当成日收入
    money = _yuan(income)
    if cum is not None:
        note = f"累计 ¥{_yuan(cum)} · 至 {income_date[5:] if income_date else '--'}"
    elif income_date:
        note = f"结算至 {income_date[5:]}"
    else:
        note = "收入未结算"

    def row_fmt(r):
        # id 一起带上：手机端靠它跳 /m/article?id=… 看全文（文章已删时为 None，前端就不做成可点）
        return {"l": _clip(r.get("t"), 18),
                "r": MEDIA_PLATFORM_CN.get((r.get("p") or "").strip(), r.get("p") or ""),
                "s": "ok",
                "id": r.get("aid")}

    return {
        "ok": True, "note": note, "ring": None,
        "metrics": [
            {"k": "今日发布", "v": _num(today), "cls": "ok"},
            {"k": "昨日收入(元)", "v": money},
        ],
        "bars": [],
        "rows": _card_limit([row_fmt(dict(r)) for r in rows]),
    }


def _card_finacal():
    """金融看板卡片：上证 / 纳指 / 黄金 / 今日收益 / 今日收益率。

    行情要现算（三大指数 + COMEX 黄金 + 每只持仓的昨收），主进程不重复实现抓取逻辑
    —— 直接问 finacal 的 `/api/card/overview`，那边并发取完再一次性返回（实测 ~0.8s）。
    卡片网格是一次性整体响应的，所以宁可在子应用里并发一次，也不在主进程串四枪。

    finacal 没起时回落到纯 SQLite 的持仓概况（原来的样子）—— 服务挂了也要能看见持仓。
    """
    try:
        # 子应用内部已给行情加 2s 硬截止（超时的源留空显「—」），正常 0.1s 返回；
        # 这里留 8s 余量只为兜住「跨天首建东财快照」（~4s）那种一次性开销。
        payload = _hotlist_get(FINACAL_API + "/api/card/overview", 8.0)
        d = payload.get("data") or {}
    except Exception as e:
        # 🔴 超时 ≠ 没启动：前者说明服务在跑、只是行情慢，文案别误导成「未启动」
        slow = isinstance(e, TimeoutError) or "timeout" in e.__class__.__name__.lower()
        return _card_finacal_db(slow and "金融看板行情超时（库内概况）" or None)
    if not d:
        return _card_finacal_db()

    def tone(x):
        """涨红跌绿（A 股习惯）→ 前端 .tn.up / .tn.down。0 和取不到值不上色。"""
        try:
            x = float(x)
        except (TypeError, ValueError):
            return ""
        return "up" if x > 0 else ("down" if x < 0 else "")

    metrics = []
    for key, label in (("asi", "上证"), ("nasdaq", "纳指"), ("gold", "黄金")):
        it = d.get(key) or {}
        price, chg = it.get("price"), it.get("chg")
        # 标签带涨跌幅：只有点位看不出今天的幅度，颜色只说方向
        k = f"{label} {float(chg):+.2f}%" if chg is not None else label
        metrics.append({"k": k,
                        "v": f"{float(price):,.0f}" if price else "—",
                        "cls": tone(chg)})

    # 收益一律走东财实盘收益的**每日本地快照**（finacal 的 core/em_store，
    # 一天只拉一次）；快照不可用时才退回模拟盘持仓的实时盈亏。
    em = d.get("em") or {}
    has_em = bool(em.get("ok"))
    # 🔴 「实盘今日」只在快照就是**今天**的时候才给数。
    # em_store 拿不到今天的数据时会退回最近一份成功快照（现在停在 11-06），
    # 把 11-06 那天的盈亏摆在「今日」上，看一眼就是「今天亏了 1990」—— 那是编数。
    _today = time.strftime("%Y-%m-%d")
    em_today = str(em.get("date") or "") == _today
    if has_em:
        profit, rate = em.get("today_profit"), em.get("cum_rate")
        metrics.append({"k": "实盘今日(元)",
                        "v": f"{float(profit):+,.0f}" if (profit is not None and em_today) else "—",
                        "cls": tone(profit) if em_today else ""})
        # 本月收益 = 当月累计盈亏（em_store 月度序列里当月那条，与「月度与年度」同源）
        mprofit = em.get("month_profit")
        metrics.append({"k": "实盘本月(元)",
                        "v": f"{float(mprofit):+,.0f}" if mprofit is not None else "—",
                        "cls": tone(mprofit)})
        metrics.append({"k": "实盘累计收益率",
                        "v": f"{float(rate) * 100:+.2f}%" if rate is not None else "—",
                        "cls": tone(rate)})
    else:
        profit, pct = d.get("today_profit"), d.get("today_pct")
        metrics.append({"k": "今日收益(元)",
                        "v": f"{float(profit):+,.0f}" if profit is not None else "—",
                        "cls": tone(profit)})
        metrics.append({"k": "收益率",
                        "v": f"{float(pct):+.2f}%" if pct is not None else "—",
                        "cls": tone(pct)})

    # 底部图：近 30 天（自然日，约 22 个交易日）的每日盈亏柱状图（零轴双向、红涨绿跌）。
    # 「近 30 天」的跨月拼接在 finacal 侧完成（em_store.recent_days），这里不再按笔数截断。
    columns = None
    rows = []
    em_days = (em.get("days") or []) if has_em else []
    if has_em:
        picked = [it for it in em_days if it.get("profit") is not None][-30:]
        if len(picked) >= 2:
            columns = {"points": [{"l": str(it.get("date") or "")[5:],
                                   "v": round(float(it["profit"]), 0)}
                                  for it in picked],
                       "unit": "日"}
    if not columns and em_days:
        # 天数不够画图 → 退回最近几个交易日的文字行
        picked = [it for it in reversed(em_days) if it.get("profit") is not None][:4]
        for it in picked:
            pnl = float(it["profit"])
            rows.append({"l": str(it.get("date") or "")[5:],
                         "r": f"{pnl:+,.0f}",
                         "s": tone(pnl) or "off"})
    elif not has_em:
        # 没有实盘快照 → 退回模拟盘持仓明细
        for h in (d.get("holdings") or [])[:4]:
            pnl = h.get("today_pnl") or 0
            # 没有行情的标的（停牌/退市/代码没对上）不编一个 +0 —— 直接说明「无行情」
            if not h.get("has_quote"):
                rows.append({"l": _clip(h.get("name") or h.get("symbol"), 10),
                             "r": "无行情", "s": "off"})
                continue
            rows.append({"l": _clip(h.get("name") or h.get("symbol"), 10),
                         "r": f"{pnl:+,.0f} · {h.get('chg') or 0:+.2f}%",
                         "s": tone(pnl) or "off"})

    if has_em:
        day = str(em.get("date") or "")
        # 卡片头部空间只有 ~150px，note 太长会被省略号截掉 —— 只留「哪天更新的」
        note = (f"实盘日更 {day[5:]}" if len(day) >= 10 else "实盘日更") \
            if em_today else (f"实盘停在 {day[5:]}" if len(day) >= 10 else "实盘未更新")
    else:
        day = str(d.get("data_date") or "")
        note = f"行情 {day[5:]} · 金价 $/盎司" if len(day) >= 10 else "行情"
    # rowsFill：明细行均分剩余高度
    # columns：底部柱状图（月度盈亏，红涨绿跌，零轴双向）
    return {"ok": True, "note": note, "rowsFill": True, "columns": columns,
            "ring": None, "metrics": metrics, "rows": rows, "bars": []}


def _card_finacal_db(note=None):
    """金融看板卡片的降级形态：finacal 不可达 / 行情超时时只看库里的持仓、交易数。

    ``note`` 由调用方指定（区分「未启动」和「行情超时」），不传用默认文案。
    """
    # 进度条 = 持仓/自选 覆盖比
    pos = wl = None
    conn = ro_connect(FINACAL_DB)
    if conn is not None:
        pos = _scalar(conn, "SELECT COUNT(*) FROM paper_positions")
        wl = _scalar(conn, "SELECT COUNT(*) FROM watchlist")
        conn.close()
    bars = []
    if pos is not None and wl:
        bars = [{"k": f"持仓/自选 {pos}/{wl}", "pct": round(pos * 100 / wl)}]
    return _card_sql(
        FINACAL_DB,
        [("持仓", "SELECT COUNT(*) FROM paper_positions"),
         ("交易", "SELECT COUNT(*) FROM paper_trades"),
         ("策略", "SELECT COUNT(*) FROM paper_strategy_runs"),
         ("自选", "SELECT COUNT(*) FROM watchlist")],
        "SELECT name, symbol, qty, avg_cost FROM paper_positions ORDER BY updated_at DESC LIMIT 5",
        "金融看板未启动（库内概况）" if not note else note,
        lambda r: {"l": _clip(r.get("name") or r.get("symbol")),
                   "r": f"{_num(r.get('qty'))}股 · {r.get('avg_cost')}"},
        bars=bars)


def _card_finhelper():
    """金融助手卡片：行情 tab 的 Vue 版，数据源与金融看板同源（finacal :58006）。

    不重复抓行情 —— 金融助手后端只是 finacal 的反向代理，本身无状态无库，
    这里直接问 finacal 的 /api/card/overview（那边已并发+2s 硬截止）。
    """
    try:
        d = (_hotlist_get(FINACAL_API + "/api/card/overview", 8.0) or {}).get("data") or {}
    except Exception:
        return {"ok": False, "note": "行情数据源启动中…", "metrics": [], "rows": [], "ring": None, "bars": []}
    if not d:
        return {"ok": False, "note": "行情数据源启动中…", "metrics": [], "rows": [], "ring": None, "bars": []}

    def tone(x):
        try:
            x = float(x)
        except (TypeError, ValueError):
            return ""
        return "up" if x > 0 else ("down" if x < 0 else "")

    metrics = []
    for key, label in (("asi", "上证"), ("nasdaq", "纳指"), ("gold", "黄金")):
        it = d.get(key) or {}
        price, chg = it.get("price"), it.get("chg")
        k = f"{label} {float(chg):+.2f}%" if chg is not None else label
        metrics.append({"k": k, "v": f"{float(price):,.0f}" if price else "—", "cls": tone(chg)})
    day = str(d.get("data_date") or "")
    note = f"Vue 行情版 · {day[5:]}" if len(day) >= 10 else "Vue 行情版"
    return {"ok": True, "note": note, "ring": None, "metrics": metrics, "rows": [], "bars": []}


def _health_age(birth):
    """按生日算周岁（与健康子应用 /api/dashboard 同一算法）。没填/格式不对 → None。"""
    s = str(birth or "").strip()
    if not s:
        return None
    try:
        b = datetime.datetime.strptime(s, "%Y-%m-%d").date()
    except ValueError:
        return None
    t = datetime.date.today()
    if b > t:
        return None
    return t.year - b.year - ((t.month, t.day) < (b.month, b.day))


def _card_health():
    """健康管理卡片：年龄 / 最新体重 / 近 7 天锻炼次数 / BMI + 体重曲线（spark）。

    口径与子应用 /api/dashboard 完全一致（同一份库、同一套算法），避免桌面卡片
    和健康页面对同一件事给出两个不同的数：
      - 体重曲线取最近 14 条记录，按日期升序；
      - 「近 7 天锻炼次数」= 最近 7 个自然日里有记录且 value>0 的**天数**（同日多条算一次）；
      - 年龄 / BMI 依赖 health.db 的 profile 表，没填就返回 None，卡片显示「未填」，绝不猜。
    """
    empty = {"ok": False, "note": "数据源不存在", "metrics": [], "rows": [],
             "ring": None, "bars": [], "spark": None}
    conn = ro_connect(_p("health/app/data/health.db"))
    if conn is None:
        return empty
    try:
        try:
            row = conn.execute("SELECT * FROM profile WHERE id=1").fetchone()
            prof = dict(row) if row else {}
        except Exception:
            prof = {}          # 老库没有 profile 表 → 年龄/BMI 显示未填，不影响别的数字
        wrows = [dict(r) for r in conn.execute(
            "SELECT date, value FROM records WHERE type='weight' "
            "ORDER BY date ASC, id ASC").fetchall()]
        ex = conn.execute(
            "SELECT COUNT(DISTINCT date) AS days, COALESCE(SUM(value),0) AS mins "
            "FROM records WHERE type='exercise' AND value > 0 "
            "AND date >= date('now','localtime','-6 day')").fetchone()
        last_date = _scalar(conn, "SELECT MAX(date) FROM records")
    except Exception as e:
        conn.close()
        empty["note"] = f"读取失败：{type(e).__name__}"
        return empty
    conn.close()

    w = wrows[-1]["value"] if wrows else None
    try:
        w = round(float(w), 1) if w is not None else None
    except (TypeError, ValueError):
        w = None
    age = _health_age(prof.get("birth_date"))
    height = float(prof.get("height") or 0)
    bmi = round(w / (height / 100.0) ** 2, 1) if (w and height > 0) else None
    days = int(ex["days"] or 0) if ex is not None else 0
    mins = float((ex["mins"] if ex is not None else 0) or 0)
    goal = float(prof.get("weekly_goal_minutes") or 0) or 150.0

    metrics = [
        # 值为文字时加 mini，避免 26px 的「未填」把 4 列格子撑开
        {"k": "年龄", "v": str(age) if age is not None else "未填",
         "cls": "" if age is not None else "mini"},
        {"k": "体重(kg)", "v": f"{w:.1f}" if w is not None else "--", "cls": ""},
        {"k": "近7天锻炼", "v": str(days), "cls": ""},
        {"k": "BMI", "v": f"{bmi:.1f}" if bmi is not None else "未填",
         "cls": "" if bmi is not None else "mini"},
    ]

    spark = None
    tail = wrows[-14:]
    if len(tail) >= 2:
        spark = {
            "label": "体重曲线", "unit": "kg", "color": "#f2456a",
            "dates": [r["date"] for r in tail],
            "values": [round(float(r["value"] or 0), 1) for r in tail],
        }

    bars = [{"k": "近7天 %d/%d 分钟" % (mins, goal),
             "pct": min(100, round(mins * 100 / goal))}]

    return {"ok": True, "note": f"最近 {last_date[5:]}" if last_date else "暂无记录",
            "ring": None, "metrics": metrics, "rows": [], "bars": bars, "spark": spark}


def _card_career():
    def fmt(r):
        cnt = r.get("last_count")
        right = f"上次 {cnt} 条" if cnt not in (None, "") else ("启用中" if r.get("enabled") else "已停用")
        return {"l": _clip(r.get("name")), "r": right, "s": "ok" if r.get("enabled") else "off"}
    # 环形 = 信息源启用率；进度条 = 启用率 + 抓取覆盖（有结果的源占比）
    conn = ro_connect(_p("career/app/backend/data/career.db"))
    ring = bars = None
    if conn is not None:
        total = _scalar(conn, "SELECT COUNT(*) FROM sources") or 0
        en = _scalar(conn, "SELECT COUNT(*) FROM sources WHERE enabled=1") or 0
        fetched = _scalar(conn, "SELECT COUNT(*) FROM sources WHERE last_count>0") or 0
        conn.close()
        if total:
            ring = {"pct": round(en * 100 / total), "label": "启用率"}
            bars = [{"k": "启用率", "pct": round(en * 100 / total)},
                    {"k": f"抓取覆盖 {fetched}/{total}", "pct": round(fetched * 100 / total)}]
    return _card_sql(
        "career/app/backend/data/career.db",
        [("信息源", "SELECT COUNT(*) FROM sources"),
         ("抓取", "SELECT COUNT(*) FROM items"),
         ("趋势", "SELECT COUNT(*) FROM career_trends"),
         ("项目", "SELECT COUNT(*) FROM career_projects")],
        "SELECT name, enabled, last_count FROM sources ORDER BY id LIMIT 5",
        "career.db（只读）",
        fmt, ring=ring, bars=bars or [])


def _card_assets():
    # 进度条 = 资产水位（最新总资产 / 历史最高）
    conn = ro_connect(_p("assets/app/data/assets.db"))
    latest = peak = None
    if conn is not None:
        latest = _scalar(conn, "SELECT value FROM fund_records ORDER BY date DESC, id DESC LIMIT 1")
        peak = _scalar(conn, "SELECT MAX(value) FROM fund_records")
        conn.close()
    bars = []
    if latest is not None and peak:
        bars = [{"k": f"资产水位 {round(latest * 100 / peak)}%",
                 "pct": min(100, round(latest * 100 / peak))}]
    return _card_sql(
        "assets/app/data/assets.db",
        [("资金账户", "SELECT COUNT(*) FROM fund_accounts"),
         ("流水", "SELECT COUNT(*) FROM fund_records"),
         ("福利", "SELECT COUNT(*) FROM welfare_records"),
         ("最新资产", "SELECT value FROM fund_records ORDER BY date DESC, id DESC LIMIT 1")],
        """SELECT a.name AS acc, f.date, f.value FROM fund_records f
           LEFT JOIN fund_accounts a ON a.id = f.account_id
           ORDER BY f.date DESC, f.id DESC LIMIT 5""",
        "assets.db（只读）",
        lambda r: {"l": _clip(r.get("acc") or "账户"), "r": f"{(r.get('date') or '')[5:]} · {r.get('value')}"},
        bars=bars)


def _card_housing():
    """房价监测：读 house_price.json，环形 = 环比上涨城市占比。"""
    path = _p("house/data/house_price.json")
    try:
        with open(path, "r", encoding="utf-8") as f:
            d = json.load(f)
        provs, cities = d.get("provinces") or [], d.get("cities") or []
        priced = [c for c in cities if (c.get("avgPrice") or 0) > 0]
        avg = round(sum(c["avgPrice"] for c in priced) / len(priced)) if priced else 0
        up = sum(1 for c in priced if float(c.get("mom") or 0) > 0)
        strong = sum(1 for c in priced if float(c.get("mom") or 0) >= 1.0)
        top = sorted(priced, key=lambda c: c["avgPrice"], reverse=True)[:5]
        rows = [{"l": _clip(c.get("name")),
                 "r": f"{c['avgPrice']:,} · 环比{float(c.get('mom') or 0):+.1f}%",
                 "s": "ok" if float(c.get("mom") or 0) > 0 else "off"} for c in top]
        pct_up = round(up * 100 / len(priced)) if priced else 0
        return {"ok": True, "note": "house_price.json（只读）· 元/㎡",
                "ring": {"pct": pct_up, "label": "上涨占比"},
                "metrics": [
                    {"k": "省份", "v": str(len(provs))},
                    {"k": "城市", "v": str(len(cities))},
                    {"k": "均价", "v": f"{avg:,}"},
                    {"k": "上涨城市", "v": str(up), "cls": "ok"},
                ], "rows": rows,
                "bars": [{"k": "上涨占比", "pct": pct_up},
                         {"k": f"强涨城市(≥1%) {strong}", "pct": round(strong * 100 / len(priced)) if priced else 0}]}
    except Exception as e:
        return {"ok": False, "note": f"读取失败：{type(e).__name__}", "metrics": [], "rows": [], "ring": None}


def _card_diskmaster():
    """系统大师卡片：磁盘空间 + 系统内存/CPU 占用 + 占用最高的进程。

    磁盘容量用 ctypes 直接读（这张卡**不依赖** diskmaster 子服务在跑，服务挂了照样有数）；
    内存 / CPU / 进程走 system/sysinfo.py 的后台采样器 —— 与「系统大师」应用页
    共用同一份实现，口径一致（CPU% 与进程 CPU% 都是两次采样做差算的，不是开机平均值）。

    指标 4 格：可用空间 / 磁盘使用率 / 内存占用 / CPU 占用；
    明细行：各盘使用率（带进度条）+ 内存占用最高的几个进程。
    """
    try:
        import ctypes
        drives = []
        mask = ctypes.windll.kernel32.GetLogicalDrives()
        for i in range(26):
            if not (mask & (1 << i)):
                continue
            letter = chr(65 + i)
            root = "%s:\\" % letter
            if ctypes.windll.kernel32.GetDriveTypeW(root) != 3:   # 仅固定磁盘
                continue
            free = ctypes.c_ulonglong(0)
            total = ctypes.c_ulonglong(0)
            tfree = ctypes.c_ulonglong(0)
            if ctypes.windll.kernel32.GetDiskFreeSpaceExW(
                    root, ctypes.byref(free), ctypes.byref(total), ctypes.byref(tfree)):
                drives.append({"root": root, "total": int(total.value), "free": int(free.value)})
        if not drives:
            return {"ok": False, "note": "未检测到磁盘", "metrics": [], "rows": [],
                    "ring": None, "bars": []}
        total = sum(d["total"] for d in drives)
        free = sum(d["free"] for d in drives)
        used = total - free
        usage = round(used * 100 / total) if total else 0

        # 可清理估算原来占了一个指标格，现在指标格让给内存 / CPU；估算仍在应用页总览里看。
        def fmt(n):
            n = float(n or 0)
            for unit in ("B", "KB", "MB", "GB", "TB"):
                if n < 1024 or unit == "TB":
                    return "%.1f%s" % (n, unit) if unit != "B" else "%d B" % int(n)
                n /= 1024

        # ---- 系统指标（内存 / CPU / 进程）：采样器没跑出第一轮时给「—」，不编数字
        try:
            snap = sysinfo.snapshot(top=3) or {}
        except Exception:
            snap = {}
        mem = snap.get("memory") or {}
        cpu = snap.get("cpu") or {}
        procs = snap.get("mem_processes") or snap.get("processes") or []

        def _tone(v, warn, bad):
            if v is None:
                return ""
            return "ok" if v < warn else ("warn" if v < bad else "bad")

        metrics = [
            {"k": "可用", "v": fmt(free), "cls": "ok"},
            # pct → 卡片指标格下方那条细进度条；bcls 只决定条的颜色
            # （取值 ok/warn/bad，与 .tn 的配色档位一致），
            # 数字本身的颜色仍由 cls 决定（磁盘 91% 不想整块变红，就不给 cls）
            {"k": "磁盘", "v": "%d%%" % usage, "pct": usage,
             "bcls": "bad" if usage >= 85 else ("warn" if usage >= 70 else "ok")},
            {"k": "内存", "v": ("%d%%" % mem["pct"]) if mem.get("pct") is not None else "—",
             "cls": _tone(mem.get("pct"), 75, 90), "pct": mem.get("pct"),
             "bcls": _tone(mem.get("pct"), 75, 90)},
            {"k": "CPU", "v": ("%s%%" % cpu["pct"]) if cpu.get("pct") is not None else "—",
             "cls": _tone(cpu.get("pct"), 60, 85), "pct": cpu.get("pct"),
             "bcls": _tone(cpu.get("pct"), 60, 85)},
        ]

        rows, bars = [], []
        # 行预算：带进度条的磁盘行约 49px、普通行约 26px，卡片明细区（333px 见方）
        # 只剩 180px 左右。超出预算的盘/进程就不画 —— 宁可少列，也不能让最后一行被裁掉。
        budget = 182
        for d in sorted(drives, key=lambda x: x["root"]):
            if budget < 49:
                break
            du = d["total"] - d["free"]
            pct = round(du * 100 / d["total"]) if d["total"] else 0
            s = "danger" if pct >= 85 else ("warn" if pct >= 70 else "ok")
            rows.append({"l": d["root"], "r": "使用率 %d%% · 可用 %s" % (pct, fmt(d["free"])), "s": s})
            bars.append({"k": "%s 使用率" % d["root"], "pct": pct})
            budget -= 49
        # 进程行：内存占用最高的几个（没有进度条 → bars 里给 null 占位，保持行序一一对应）
        for p in procs[:3]:
            if budget < 26:
                break
            name = p.get("name") or ("PID %s" % p.get("pid"))
            cp = p.get("cpu_pct")
            rows.append({
                "l": name,
                "r": "CPU %s · 内存 %s" % ("—" if cp is None else "%s%%" % cp, p.get("mem_fmt") or "—"),
                "s": "off",
            })
            bars.append(None)
            budget -= 26
        # barsInline：每个盘的使用率条直接画在该盘明细行内（前端按行序一一对应），
        # 不再单独占用卡片最下面那一段；行数/条数不等时前端自动回退到旧的独立进度条区。
        # 副标题给内存的绝对值（百分比格子里放不下 GB 数）
        note = "已用 %s / %s" % (fmt(used), fmt(total))
        if mem.get("used_fmt") and mem.get("total_fmt"):
            note = "内存 %s / %s" % (mem["used_fmt"], mem["total_fmt"])
        return {"ok": True, "note": note, "ring": None, "barsInline": True,
                "metrics": metrics, "rows": rows, "bars": bars}
    except Exception as e:
        return {"ok": False, "note": "读取失败：%s" % type(e).__name__, "metrics": [],
                "rows": [], "ring": None, "bars": []}


def _card_gongkao():
    """公考助手：只读 data/gongkao 下的导入统计与上次匹配结果（不调 HTTP，避免拖慢整屏）。

    注意：卡片**不触发匹配**（跑一次要几百毫秒且要写文件），只展示已算好的结果。
    没跑过匹配时给一句引导，而不是空白。
    """
    def _fail(note):
        return {"ok": False, "note": note, "metrics": [], "rows": [], "ring": None, "bars": []}

    imp = os.path.join(DATA_DIR, "gongkao", "import")
    try:
        with open(os.path.join(imp, "stats.json"), "r", encoding="utf-8") as f:
            stats = json.load(f)
    except Exception:
        return _fail("职位表未导入")

    total = stats.get("total_rows") or 0
    if not total:
        return _fail("职位表未导入")
    # 岗位口径跟应用里保持一致：参公岗位要剔掉（pool_stats.json 由 gongkao 应用算好落下，
    # 卡片不自己解析 27MB 的 jsonl）。文件缺失时退回原始口径，不阻塞卡片。
    try:
        with open(os.path.join(DATA_DIR, "gongkao", "pool_stats.json"), "r", encoding="utf-8") as f:
            pool = json.load(f) or {}
    except Exception:
        pool = {}
    if pool.get("total"):
        total = pool["total"]

    last = None
    try:
        with open(os.path.join(DATA_DIR, "gongkao", "last_match.json"), "r", encoding="utf-8") as f:
            last = json.load(f)
    except Exception:
        last = None

    exam = stats.get("exam_id") or ""
    if not last:
        return {"ok": True, "note": f"{exam} · {total} 岗位（尚未匹配）", "ring": None,
                "metrics": [{"k": "岗位池", "v": str(total)},
                            {"k": "招录", "v": str(pool.get("headcount_total") or stats.get("headcount_total") or 0)},
                            {"k": "状态", "v": "待匹配", "cls": "mini"}],
                "rows": [{"l": "打开应用 → 选岗 → 开始匹配", "r": "", "s": "warn"}],
                "bars": []}

    rows = []
    for j in (last.get("top") or [])[:5]:
        rows.append({"l": _clip(j.get("dept_name"), 15),
                     "r": "%s %.1f" % (_clip(j.get("work_city"), 6), j.get("total") or 0),
                     "s": "ok"})
    return {"ok": True, "note": f"{exam} · 上次匹配 {last.get('at', '')}（只读）", "ring": None,
            "metrics": [{"k": "岗位池", "v": str(total)},
                        {"k": "可报岗", "v": str(last.get("candidate_count") or 0), "cls": "ok"},
                        {"k": "最高分", "v": "%.1f" % (last.get("max_score") or 0)}],
            "rows": rows or [{"l": "无岗位通过硬条件过滤", "r": "", "s": "warn"}],
            "bars": []}


def _card_news():
    """全球舆情：读 system/news/quota.json（news 服务运行时维护），显示 API 配额使用情况。"""
    path = os.path.join(BASE_DIR, "system", "news", "quota.json")
    try:
        with open(path, "r", encoding="utf-8") as f:
            d = json.load(f)
        today = datetime.date.today().isoformat()
        rows, metrics = [], []
        for api in ("gnews", "thenewsapi"):
            q = d.get(api) or {}
            if q.get("date") != today:
                continue
            used = int(q.get("used") or 0)
            pct = round(used * 100 / (int(q.get("limit") or 100)))
            rows.append({"l": f"{api} 今日配额", "r": f"{used}/100",
                         "s": "ok" if pct < 80 else "warn"})
        rows.append({"l": "GDELT（免费无限制）", "r": "可用", "s": "ok"})
        if not any(r["l"].startswith(("gnews", "thenewsapi")) for r in rows):
            metrics.append({"k": "配额", "v": "今日未使用"})
        return {"ok": True, "note": "quota.json（只读）· GNews/TheNewsAPI 日限100次",
                "ring": None, "metrics": metrics, "rows": rows,
                "bars": [{"k": r["l"], "pct": round(int(r["r"].split("/")[0]) * 100 / 100)}
                         for r in rows if "/" in r["r"]]}
    except Exception:
        return {"ok": False, "note": "服务未启动（无配额记录）", "metrics": [],
                "rows": [], "ring": None, "bars": []}


def _card_control_center(states):
    """控制中台：读 projects.json，环形 = 运行率，明细 = 各子项目运行状态。"""
    path = _p("control_center/projects.json")
    try:
        with open(path, "r", encoding="utf-8") as f:
            d = json.load(f)
        projs = d.get("projects") or []
        running = sum(1 for p in projs if states.get(p.get("id")))
        stopped = len(projs) - running
        rows = [{"l": _clip(p.get("name")),
                 "r": "运行中" if states.get(p.get("id")) else "已停止",
                 "s": "ok" if states.get(p.get("id")) else "off"}
                for p in projs]
        pct_run = round(running * 100 / len(projs)) if projs else 0
        return {"ok": True, "note": f"projects.json · 端口 {d.get('control_center_port', '')}",
                "ring": {"pct": pct_run, "label": "运行率"},
                "metrics": [
                    {"k": "子项目", "v": str(len(projs))},
                    {"k": "运行中", "v": str(running), "cls": "ok"},
                    {"k": "已停止", "v": str(stopped), "cls": "bad" if stopped else ""},
                    {"k": "工作台", "v": f":{PORT}"},
                ], "rows": rows,
                "bars": [{"k": "运行率", "pct": pct_run}]}
    except Exception as e:
        return {"ok": False, "note": f"读取失败：{type(e).__name__}", "metrics": [], "rows": [], "ring": None}


def _card_accounts(a, states):
    """账号管理：库用 sqlcipher 加密，无密钥无法只读打开，卡片只显示运行信息。"""
    up = bool(states.get(a["id"]))
    return {"ok": True, "metrics": [
        {"k": "服务", "v": "运行中" if up else "已停止", "cls": "ok" if up else ""},
        {"k": "端口", "v": str(a.get("port") or "")},
    ], "rows": [
        {"l": "存储", "r": "SQLCipher 加密", "s": "off"},
        {"l": "工作台访问", "r": "仅运行状态", "s": "off"},
    ], "ring": None,
       "bars": [{"k": "服务在线", "pct": 100 if up else 0}],
       "note": "数据库已加密，仅显示运行状态"}


HOTLIST_API = "http://127.0.0.1:58011"
HOTLIST_CARD_ALL = "__all__"
# 拿不到榜单清单时的兜底（hotlist 本身挂了也得有东西可点）
HOTLIST_FALLBACK_SOURCES = [("weibo", "微博"), ("zhihu", "知乎"), ("baidu", "百度"),
                            ("douyin", "抖音"), ("toutiao", "头条")]
_HL_SRC_CACHE = {"ts": 0.0, "pairs": [], "popular": []}
_HL_SRC_TTL = 300.0


def _local_gate(url, timeout=0.25):
    """本机子服务没监听时立刻失败，别让 HTTP 客户端去等那 ~2s 的连接超时。

    卡片网格是「整屏一次响应」，任何一张卡卡 2~3s 都会把首屏一起拖住；
    实测 tsp / 黑名单 / 网盾 / 程序启动器等几个子服务没起时，
    /api/widgets/apps 首屏从 0.5s 变成 2.7s。这里只对 127.0.0.1/localhost 生效。
    """
    try:
        parts = urlsplit(url)
    except Exception:
        return
    host = (parts.hostname or "").lower()
    port = parts.port
    if host not in ("127.0.0.1", "localhost", "::1") or not port:
        return
    if not _port_open(port, timeout=timeout):
        raise TimeoutError("本机端口 %d 未监听（%s）" % (port, host))


def _hotlist_get(url, timeout=3.0):
    """打 hotlist 本应用（:58011）的接口。

    超时压到 3s：卡片网格由 `/api/widgets/apps` **一次响应**整体渲染，冷启动
    （NewsNow 未就绪）时若在这里等满，整屏卡片都会跟着卡住 —— 宁可先显示
    「启动中」，60s 后的下次刷新再出数据。**单卡接口（点胶囊）不在此列**，另传更长的值。
    """
    _local_gate(url)
    req = urllib.request.Request(url, headers={"User-Agent": "workbench/1.0"})
    with _OPENER_NO_PROXY.open(req, timeout=timeout) as resp:
        return json.loads(resp.read().decode("utf-8", "replace"))


def _hotlist_sources():
    """可切换的榜单清单 `[(id, label)]`，带 300s 缓存。

    取自 hotlist 的 `/api/newsnow/sources`（98 个源）。做两件清洗：
    1. **丢掉 redirect 别名源**（`cls` → `cls-telegraph`）—— 与目标同数据、同名，
       列出来只会多出几个一模一样的胶囊；hotlist 也明确说「由前端决定是否隐藏」。
    2. **同名不同榜用 title 拆开**（财联社 → 电报/深度/热门、YouTube → 美国/日本/香港），
       否则几个胶囊文字完全相同、分不清点的是哪个。名字唯一的源不加后缀。
    **常用源排最前**（NewsNow 启动时已预热、点开秒出），其余保持源清单「列 → 名称」顺序。
    拿不到清单时回落内置常用源 —— 「列榜单」失败不能把整张卡拖成空卡。
    """
    now = time.time()
    if _HL_SRC_CACHE["pairs"] and now - _HL_SRC_CACHE["ts"] < _HL_SRC_TTL:
        return _HL_SRC_CACHE["pairs"]
    try:
        payload = _hotlist_get(HOTLIST_API + "/api/newsnow/sources", timeout=3.0)
        popular = list(payload.get("popular") or [])
        rank = {sid: i for i, sid in enumerate(popular)}
        items = [x for x in (payload.get("items") or [])
                 if x.get("id") and not x.get("disabled")]
        real = [x for x in items if not x.get("redirect")]
        name_n = {}
        for x in real:
            nm = x.get("name") or x["id"]
            name_n[nm] = name_n.get(nm, 0) + 1
        pairs = []
        for x in real:
            nm = x.get("name") or x["id"]
            title = (x.get("title") or "").strip()
            label = "%s·%s" % (nm, title) if (name_n.get(nm, 0) > 1 and title) else nm
            pairs.append((x["id"], label, x["id"] in rank))
        # 常用源按热度顺序前置；其余保持原顺序（稳定排序 → 它们的 key 全相等）
        pairs.sort(key=lambda t: (0, rank[t[0]]) if t[2] else (1, 0))
        pairs = [(sid, label) for sid, label, _ in pairs]
        if pairs:
            kept = {sid for sid, _ in pairs}
            _HL_SRC_CACHE.update(ts=now, pairs=pairs,
                                 popular=[s for s in popular if s in kept])
            return pairs
    except Exception:
        pass
    return _HL_SRC_CACHE["pairs"] or list(HOTLIST_FALLBACK_SOURCES)


def _hotlist_popular():
    """「综合」视图要合并的源：常用源（已预热）优先，拿不到就用兜底五源。"""
    _hotlist_sources()
    ids = [s for s in _HL_SRC_CACHE["popular"] if s]
    return ids or [sid for sid, _ in HOTLIST_FALLBACK_SOURCES]


def _hotlist_rotate():
    """卡片自动轮播用的榜单池：综合 + 常用源。

    卡片已不再提供手动切换（胶囊条去掉），改由前端按固定间隔自动换榜 —— 所以池子
    只放已预热的常用源：全量 98 个源里冷门源现抓实测要 8s+，轮播到那些榜只会长时间
    空着卡片。
    """
    return [HOTLIST_CARD_ALL] + _hotlist_popular()


def _card_hotlist(source=None, timeout=3.0):
    """热榜聚合卡片：只显示「榜单名 + 榜单内容」，榜单名由前端定时自动轮播切换。

    `source` 只接受榜单清单里的 id（非法/缺省一律回落「综合」）—— 前端传什么都不
    会被拼进 URL，没有注入面。数据源未就绪时优雅降级为「启动中」。
    `timeout` 由调用方给：网格聚合用 3s（等久了拖住整屏），单卡轮播可以给更长。
    """
    src = (source or "").strip()
    labels = dict(_hotlist_sources())
    active = src if src in labels else HOTLIST_CARD_ALL
    rotate = _hotlist_rotate()          # 前端轮播用的榜单池（综合 + 常用源）

    def _fail(note):
        return {"ok": False, "note": note, "rotate": rotate, "metrics": [],
                "rows": [], "ring": None, "bars": []}

    if active == HOTLIST_CARD_ALL:
        merged = _hotlist_popular()
        url = "%s/api/newsnow/hot/batch?sources=%s&limit=8&sort=rank" % (
            HOTLIST_API, ",".join(merged))
        label = "综合"
    else:
        url = "%s/api/newsnow/hot?source=%s&limit=12" % (HOTLIST_API, active)
        label = labels.get(active, active)

    try:
        payload = _hotlist_get(url, timeout)
    except Exception:
        return _fail("热榜数据源启动中…")

    items = payload.get("items") or []
    if not items:
        return _fail("暂无热榜数据（数据源启动中）")

    rows = []
    for it in items[:7]:          # 卡片是严格 333×333：没有指标区后，7 行正好铺满不裁行
        if active == HOTLIST_CARD_ALL:
            platform = it.get("platform") or it.get("source_name") or it.get("source_id") or ""
            heat = it.get("heat_text") or ""
            right = "%s · %s" % (platform, heat) if heat else platform
        else:
            right = it.get("heat_text") or ""
        # u：原文链接。前端点中这一行就跳原文（点卡片其它地方仍然是打开「热榜聚合」应用）
        rows.append({"l": _clip(it.get("title"), 16), "r": _clip(right, 16), "s": "ok",
                     "u": it.get("url") or ""})

    # 榜单名只在卡片右上角（副标题）显示：note 就是纯榜单名，卡片里不再放「榜单」指标区
    # （metrics 留空，前端整块跳过 stats）。rowsFill：明细行均分卡片剩余高度，胶囊条与
    # 指标区都去掉后腾出的空间全给内容，底部不留空。
    return {"ok": True, "note": label,
            "rotate": rotate, "rowsFill": True, "ring": None,
            "metrics": [], "rows": rows, "bars": []}


LAUNCHER_API = "http://127.0.0.1:58015"


def _card_launcher(timeout=3.0):
    """程序启动器卡片：扫到的程序数 / 已标注用途数 / 还没写用途的那几个。

    「有几个程序」只有真扫过目录才知道，而扫一次要遍历几百个文件（实测约 1s）——
    在这里现算会把整屏卡片一起拖住。所以直接问 :58015 要它缓存好的结果：
    服务没起就明说「未运行」，3s 拿不到就降级，不连累其它卡片。
    """
    def _fail(note):
        return {"ok": False, "note": note, "metrics": [], "rows": [], "ring": None, "bars": []}

    try:
        payload = _hotlist_get(LAUNCHER_API + "/api/launcher/list", timeout)
    except Exception:
        return _fail("启动器未运行")

    items = payload.get("items") or []
    total = int(payload.get("count") or len(items))
    if not total:
        return _fail("还没扫到程序（去「管理扫描目录」加个文件夹）")
    known = int(payload.get("with_purpose") or 0)
    pct = round(known * 100 / total)
    live_dirs = [d for d in (payload.get("dirs") or []) if d.get("exists")]

    rows = []
    for it in items:
        if it.get("purpose"):
            continue
        right = it.get("group") or it.get("group_name") or it.get("kind") or ""
        rows.append({"l": _clip(it.get("name"), 15), "r": _clip(right, 12), "s": "warn"})
        if len(rows) >= 8:
            break

    if rows:
        note = "%d 个程序 · %d 个还没标注用途" % (total, total - known)
    else:
        note = "%d 个程序 · 用途都写过了" % total

    return {"ok": True, "note": note, "rows": rows,
            "metrics": [{"k": "程序", "v": str(total)},
                        {"k": "已标注", "v": str(known)},
                        {"k": "目录", "v": str(len(live_dirs))}],
            "ring": {"pct": pct, "label": "标注率"},
            "bars": [{"k": "标注率", "pct": pct}]}


def _card_bookmarks():
    """收藏夹整理卡片：只读 data/bookmarks/plan.json（不调 HTTP、不重跑分析）。

    分析一次要读 600KB JSON 并跑 600+ 条规则，桌面卡片不该触发这个开销，
    所以只展示上次算好的结果。没扫过就给引导文案。
    """
    def _fail(note):
        return {"ok": False, "note": note, "metrics": [], "rows": [], "ring": None, "bars": []}

    plan = None
    try:
        with open(os.path.join(DATA_DIR, "bookmarks", "plan.json"), "r", encoding="utf-8") as f:
            plan = json.load(f)
    except Exception:
        return _fail("还没扫描过，去应用里点「扫描并整理」")

    summary = plan.get("summary") or {}
    tops = summary.get("tops") or []
    total = int(summary.get("total") or 0)
    if not total:
        return _fail("还没扫描过，去应用里点「扫描并整理」")

    origin = summary.get("origin") or {}
    keep = int(origin.get("frozen") or 0)
    moved = total - keep

    rows = []
    for t in tops[:8]:
        frozen = bool(t.get("frozen"))
        rows.append({"l": _clip(t.get("name"), 14), "r": str(t.get("total") or 0),
                     "s": "" if frozen else "warn"})

    return {"ok": True,
            "note": "%d 条 · %d 原位不动 / %d 待调整" % (total, keep, moved),
            "rows": rows,
            "metrics": [{"k": "书签", "v": str(total)},
                        {"k": "分类", "v": str(len(tops))},
                        {"k": "待调整", "v": str(moved)}],
            "ring": None,
            "bars": []}


NETMON_API = "http://127.0.0.1:58018"


def _card_netmon():
    """网络监控卡片：国内延迟 / 抖动 / 丢包 / WiFi 信号 + 延迟走势。

    采样在 netmon 的后台线程里跑（1s 一次），这里只读它的内存快照，**不触发任何
    探测** —— 实测单次 ~2ms，超时给 1.5s 纯属兜底。连不上就明说服务没起，不编数字。

    阈值按家用/办公宽带的体感定的：延迟 <60ms 顺、<150ms 能忍、再高就是有问题；
    抖动同理；丢包 0.5% 以内算干净（TCP 重传能吸收）。

    卡片与 netmon 页面口径一致：内网（<LAN_IP> 网关）/ 国内（直连国内站点）/
    外网（海外站点走代理）—— 2026-11-12 起统一这套叫法。
    """
    def _fail(note):
        return {"ok": False, "note": note, "metrics": [], "rows": [],
                "ring": None, "bars": []}

    try:
        s = _hotlist_get(NETMON_API + "/api/net/status", 1.5)
    except Exception:
        return _fail("网络监控未启动")

    wan = s.get("wan") or {}
    stats = s.get("stats") or {}
    wifi = s.get("wifi") or {}
    gw = s.get("gateway") or {}
    proxy = s.get("proxy") or {}
    out = s.get("outbound") or {}

    lat, jit = wan.get("latency"), stats.get("jitter")
    loss, sig = stats.get("loss"), wifi.get("signal")
    if (wifi.get("state") or "") != "connected":
        sig = None

    def _val(v, unit="", digits=0):
        if v is None:
            return "—"
        try:
            return ("%." + str(digits) + "f%s") % (float(v), unit)
        except (TypeError, ValueError):
            return "—"

    def _tone_lat(v):
        return "" if v is None else ("ok" if v < 60 else "warn" if v < 150 else "bad")

    def _tone_jit(v):
        return "" if v is None else ("ok" if v < 15 else "warn" if v < 40 else "bad")

    def _tone_loss(v):
        return "" if v is None else ("ok" if v < 0.5 else "warn" if v < 5 else "bad")

    def _tone_sig(v):
        if v is None:
            return ""
        return "ok" if v >= 60 else "warn" if v >= 35 else "bad"

    metrics = [
        {"k": "国内延迟", "v": _val(lat, "ms"), "cls": _tone_lat(lat)},
        {"k": "抖动", "v": _val(jit, "ms"), "cls": _tone_jit(jit)},
        {"k": "丢包", "v": _val(loss, "%", 1), "cls": _tone_loss(loss)},
        # 标签只放「信号」：卡片 333 宽平分 4 格，再加频段会挤成一团，频段放副标题
        {"k": "信号", "v": _val(sig, "%"), "cls": _tone_sig(sig)},
    ]

    # 明细三行：内网 / 代理 / 出口 IP。落不下来的只写「未启用」「直连失败」，
    # 绝不拿 0ms 或空字符串冒充正常。
    rows = []
    gw_lat = gw.get("latency")
    rows.append({
        "l": "内网",
        "r": ("%s · %s" % (gw.get("ip") or "—", _val(gw_lat, "ms")))
             if gw.get("ip") else "未获取",
        "s": ("ok" if gw_lat is not None and gw_lat < 30
              else "warn" if gw_lat is not None and gw_lat < 100
              else "danger" if gw_lat is not None else "off"),
    })
    if proxy.get("tun"):
        rows.append({"l": "代理", "r": "TUN 接管" + (
            " · " + str(proxy.get("tun_gw")) if proxy.get("tun_gw") else ""), "s": "ok"})
    elif proxy.get("sys_proxy"):
        rows.append({"l": "代理", "r": "系统代理 " + str(proxy.get("sys_server") or ""), "s": "ok"})
    elif proxy.get("mixed"):
        rows.append({"l": "代理", "r": "混合端口已开", "s": "warn"})
    else:
        rows.append({"l": "代理", "r": "未启用", "s": "off"})

    direct = out.get("direct") or {}
    if direct.get("ok"):
        # 只显示 IP：卡片一行就 293px，塞上 ISP 国名会被裁成「China Chi…」这种废文本
        rows.append({"l": "出口", "r": str(direct.get("ip") or "—"), "s": "ok"})
    else:
        rows.append({"l": "出口", "r": "直连探测失败", "s": "danger"})

    # 走势：国内延迟序列（netmon 保留 180 个采样点，取最近 60 个 ≈ 1 分钟）
    hist = [h.get("wan") for h in (s.get("history") or []) if h.get("wan") is not None]
    spark = None
    if len(hist) >= 2:
        tone = _tone_lat(lat)
        spark = {"label": "国内延迟", "unit": "ms", "values": hist[-60:],
                 "color": {"ok": "#30d158", "warn": "#ff9f0a", "bad": "#ff453a"}.get(tone, "#3b82f6")}

    ssid = wifi.get("ssid") or ("未连接 WiFi" if not sig else "有线")
    band = (wifi.get("band") or "").replace(" ", "")
    # 副标题只留 SSID + 频段：802.11n 那种协商协议在卡片宽度里必然被省略号吃掉
    note = " · ".join(x for x in (ssid, band) if x)

    return {"ok": True, "note": note, "metrics": metrics, "rows": rows,
            "ring": None, "bars": [], "spark": spark}


EVENTS_DB = os.path.join(BASE_DIR, "data", "events", "events.db")


def _card_events():
    """重要事件卡片：像热榜一样**直接列事件条目**（不再只给几个统计数字）。

    取数顺序（谁有数据用谁）：
      1) 最新一期《新闻联播》的分条（xwlb_item，is_full=0）—— 每条就是一条事件，
         左标题右时长，点一下直接打开央视网原文（rows[].u，热榜卡用的是同一套逻辑）；
      2) 没有联播 → 退回「中国数据发布日历」里还没到点的发布条目；
      3) 再没有 → 退回已验证的宏观指标（取每个指标最近一期）。

    直接只读 data/events/events.db，**不触发同步** —— 卡片要秒回，抓数据是子应用
    自己的活。子应用没起也不影响：库里最后一次成功的结果照样显示。

    口径与子应用 /api/dashboard 完全一致（同一份库、同一套算法），不另算一遍。
    """
    conn = ro_connect(EVENTS_DB)
    if conn is None:
        return {"ok": False, "note": "重要事件尚未同步", "metrics": [], "rows": [],
                "ring": None, "bars": []}
    try:
        latest = conn.execute("SELECT MAX(d) d FROM xwlb_item").fetchone()["d"]
        rows = []
        note = ""

        # ── 1) 新闻联播分条
        if latest:
            items = conn.execute(
                "SELECT title, url, duration FROM xwlb_item "
                "WHERE d=? AND is_full=0 ORDER BY seq", (latest,)).fetchall()
            total = len(items)
            for it in items[:7]:          # 卡片严格 333×333：7 行正好铺满不裁行
                rows.append({"l": _clip(it["title"], 16),
                             "r": it["duration"] or "",
                             "s": "ok",
                             "u": it["url"] or ""})
            note = "新闻联播 %s · %d 条" % (latest[5:], total)

        # ── 2) 数据发布日历（时间已过的折叠掉，不删）
        if not rows:
            now = datetime.datetime.now().strftime("%Y-%m-%d %H:%M")
            for c in conn.execute(
                    "SELECT start_at, name FROM calendar_event WHERE start_at >= ? "
                    "ORDER BY start_at ASC LIMIT 7", (now,)).fetchall():
                rows.append({"l": _clip(c["name"], 16),
                             "r": c["start_at"][5:16] if c["start_at"] else "",
                             "s": "warn"})
            if rows:
                note = "数据发布日历"

        # ── 3) 宏观指标（已与官方原文核对过的那几个）
        if not rows:
            names = {r["code"]: r["name"] for r in
                     conn.execute("SELECT code, name FROM metric_def").fetchall()}
            for code in ("gdp", "cpi", "ppi", "retail", "indus"):
                r = conn.execute(
                    "SELECT period, value FROM metric_point WHERE code=? "
                    "ORDER BY period DESC LIMIT 1", (code,)).fetchone()
                if not r or r["value"] is None:
                    continue
                rows.append({"l": _clip(names.get(code, code), 16),
                             "r": "%s · %s" % (_clip(r["value"], 10),
                                              r["period"][5:] if r["period"] else ""),
                             "s": "ok"})
            if rows:
                note = "宏观指标"

        if not rows:
            return {"ok": False, "note": "暂无事件数据", "metrics": [], "rows": [],
                    "ring": None, "bars": []}

        # 与热榜卡同款：metrics 留空 + rowsFill，明细行均分卡片剩余高度，底部不留空
        return {"ok": True, "note": note, "rowsFill": True, "metrics": [],
                "rows": rows, "ring": None, "bars": []}
    except Exception as exc:                            # noqa: BLE001
        return {"ok": False, "note": "读取失败：%s" % type(exc).__name__,
                "metrics": [], "rows": [], "ring": None, "bars": []}
    finally:
        try:
            conn.close()
        except Exception:
            pass


def _card_authcenter():
    """鉴权中心卡片：账号数 / 在线会话 / 今日登录（读 data/auth/auth.db，只读）。"""
    try:
        today = datetime.date.today().isoformat()
        with auth_core._connect() as conn:
            today_logins = conn.execute(
                "SELECT COUNT(*) c FROM login_log WHERE ok=1 AND substr(ts,1,10)=?",
                (today,)).fetchone()["c"]
        return {"ok": True, "note": "用户名 + 密码登录",
                "metrics": [
                    {"k": "账号", "v": str(auth_core.user_count())},
                    {"k": "在线会话", "v": str(len(auth_core.active_sessions()))},
                    {"k": "今日登录", "v": str(today_logins)},
                ], "rows": [], "ring": None, "bars": []}
    except Exception:
        return {"ok": False, "note": "数据不可用", "metrics": [], "rows": [], "ring": None, "bars": []}


@app.route("/api/dock/badges")
def api_dock_badges():
    """程序坞图标右上角的角标数字（现在只有待办：未完成条数）。
    前端 30s 轮一次，所以只做一次 COUNT —— 别换成 todo_widget_data()，那套还要捞 7 条明细。"""
    badges = {}
    conn = ro_connect(TODO_DB)
    if conn is not None:
        try:
            n = _scalar(conn, "SELECT COUNT(*) FROM tasks WHERE parent_type='' AND done=0")
            if n:
                badges["todo"] = int(n)
        finally:
            conn.close()
    return jsonify({"ok": True, "badges": badges})


NETGUARD_API = "http://127.0.0.1:8090"


def _card_netguard():
    """网盾卡片：过滤量 / 规则规模 / 站点实测（只读 /api/status，不触发抓取）。

    网盾自己持有代理计数器与站点实测统计，工作台不重算、不读它的数据目录。
    超时给 2s：控制台首页还要拉全量名单，状态接口本身很轻。
    """
    def _fail(note):
        return {"ok": False, "note": note, "metrics": [], "rows": [],
                "ring": None, "bars": []}

    try:
        s = _hotlist_get(NETGUARD_API + "/api/status", 2.0)
    except Exception:
        return _fail("网盾未启动")
    if not s.get("ok"):
        return _fail("网盾状态不可用")

    stats = s.get("stats") or {}
    counts = s.get("counts") or {}
    site = s.get("siteTest") or {}
    filters = s.get("filters") or {}

    blocked_keys = ("blockedAddress", "blockedWord", "blockedAd",
                    "blockedImage", "blockedPicture", "blockedConnect")
    blocked = sum(int(stats.get(k) or 0) for k in blocked_keys)
    words = (counts.get("word") or {}).get("total") or 0
    domains = (counts.get("blackdomain") or {}).get("total") or 0
    total = int(stats.get("requests") or 0)
    rate = ("%.1f%%" % (blocked * 100.0 / total)) if total else "—"

    on = [k for k in ("address", "words", "ads", "images", "picture") if filters.get(k)]
    note = "拦截 %s · 规则 %s 条 · 实测 %s 站" % (
        "{:,}".format(blocked), "{:,}".format(domains + words), site.get("total") or 0)

    return {"ok": True, "note": note,
            "metrics": [
                {"k": "已拦截", "v": "{:,}".format(blocked)},
                {"k": "拦截率", "v": rate},
                {"k": "实测站点", "v": str(site.get("total") or 0)},
            ],
            "rows": [
                {"l": "代理请求", "r": "{:,}".format(total), "s": "ok"},
                {"l": "黑名单域名", "r": "{:,}".format(domains), "s": "ok"},
                {"l": "敏感词", "r": "{:,}".format(words), "s": "warn" if words else "off"},
                {"l": "启用的过滤", "r": "%d / 5" % len(on), "s": "warn" if len(on) < 5 else "ok"},
            ],
            "ring": None, "bars": []}


def card_data(a, states):
    """聚合出单个应用卡片所需的全部内容（前端零运算）。"""
    app_id = a["id"]
    if app_id == "todo":
        d = todo_widget_data()
        if not d.get("ok"):
            return {"ok": False, "note": d.get("reason", "数据不可用"), "metrics": [], "rows": [], "ring": None}
        s = d["stats"]
        return {"ok": True, "note": f"完成率 {s['completion']}%", "ring": None, "metrics": [
            {"k": "未完成", "v": str(s["open"])},
            {"k": "今日到期", "v": str(s["today_due"])},
            {"k": "已逾期", "v": str(s["overdue"])},
        ], "rows": [], "bars": []}
    if app_id == "housing":
        return _card_housing()
    if app_id == "news":
        return _card_news()
    if app_id == "control_center":
        return _card_control_center(states)
    if app_id == "accounts":
        return _card_accounts(a, states)
    builders = {"media": _card_media, "finacal": _card_finacal,
                "finhelper": _card_finhelper,
                "health": _card_health, "career": _card_career,
                "assets": _card_assets, "diskmaster": _card_diskmaster,
                "hotlist": _card_hotlist, "gongkao": _card_gongkao,
                "bookmarks": _card_bookmarks,
                "netmon": _card_netmon,
                "launcher": _card_launcher,
                "events": _card_events,
                "netguard": _card_netguard,
                "authcenter": _card_authcenter}
    # 2026-11-08 新增的 13 张卡（tsp/password/black/weather/feishu/tvremote/
    # gktv/crossborder/datahub/scheduler/agent/ingest/ops）原先在这里直接落到
    # 「暂无数据源」—— 它们其实都有真数据，只是主进程没去取。实现放在
    # system/widgets.py（那边已经 500 行，再堆进 server.py 会更难读）。
    builders.update(widgets.CARD_BUILDERS)
    fn = builders.get(app_id)
    if fn is None:
        return {"ok": False, "note": "暂无数据源", "metrics": [], "rows": [], "ring": None, "bars": []}
    return fn()


def todo_widget_data():
    """只读 todo.db，聚合出待办小组件所需的全部数字（前端直接渲染）。"""
    conn = ro_connect(TODO_DB)
    if conn is None:
        return {"ok": False, "reason": "todo.db 不存在"}
    try:
        with conn:
            today = datetime.date.today().isoformat()
            q = lambda sql, args=(): [dict(r) for r in conn.execute(sql, args).fetchall()]

            stat = q("""SELECT COUNT(*) total,
                               SUM(done) done_n,
                               SUM(CASE WHEN done=0 THEN 1 ELSE 0 END) open_n,
                               SUM(CASE WHEN done=0 AND due<>'' AND due=:t THEN 1 ELSE 0 END) today_due,
                               SUM(CASE WHEN done=0 AND due<>'' AND due<:t THEN 1 ELSE 0 END) overdue,
                               SUM(CASE WHEN done=0 AND priority='high' THEN 1 ELSE 0 END) high_open
                        FROM tasks WHERE parent_type='' """, {"t": today})
            stat = stat[0] if stat else {}
            total, done_n = stat.get("total") or 0, stat.get("done_n") or 0
            open_n = stat.get("open_n") or 0

            recent = q("""SELECT id, title, grp, priority, due, done FROM tasks
                          WHERE parent_type='' AND done=0
                          ORDER BY (due<>'' AND due<:t) DESC, due='', due ASC,
                                   CASE priority WHEN 'high' THEN 0 WHEN 'mid' THEN 1 ELSE 2 END
                          LIMIT 7""", {"t": today})
            for r in recent:
                r["priority_label"] = PRIO_LABEL.get(r["priority"], r["priority"])
                r["overdue"] = bool(r["due"] and r["due"] < today)
                r["due_label"] = due_label(r["due"], today)

            goals = q("SELECT COUNT(*) total, SUM(done) done_n FROM goals")[0]
            plans = q("SELECT title, progress FROM plans ORDER BY id DESC LIMIT 3")
            # 每日打卡：enabled/done_today 汇总 + 每项今日是否已完成
            dailies = q("""SELECT
                             (SELECT COUNT(*) FROM dailies WHERE enabled=1) enabled,
                             (SELECT COUNT(*) FROM daily_logs l JOIN dailies d ON d.id=l.daily_id
                               WHERE l.log_date=:t AND l.done=1 AND d.enabled=1) done_today""", {"t": today})[0]
            daily_list = q("""SELECT d.id, d.title, d.icon,
                                     EXISTS(SELECT 1 FROM daily_logs l
                                             WHERE l.daily_id=d.id AND l.log_date=:t AND l.done=1) done
                              FROM dailies d WHERE d.enabled=1
                              ORDER BY d.sort_order, d.id""", {"t": today})
            for r in daily_list:
                r["done"] = bool(r["done"])
            # 分组分布（未完成数 Top4）
            groups = q("""SELECT grp, COUNT(*) open_n FROM tasks
                          WHERE parent_type='' AND done=0
                          GROUP BY grp ORDER BY open_n DESC, grp LIMIT 4""")
    finally:
        conn.close()
    # 底部进度条（与其他应用卡片同款式）：目标完成 / 今日打卡 / 各计划进度
    g_total, g_done = goals.get("total") or 0, goals.get("done_n") or 0
    d_enabled = dailies.get("enabled") or 0
    d_done = dailies.get("done_today") or 0
    bars = []
    if g_total:
        bars.append({"k": f"🎯 目标 {g_done}/{g_total}", "pct": round(g_done * 100 / g_total)})
    if d_enabled:
        bars.append({"k": f"🔁 打卡 {d_done}/{d_enabled}", "pct": round(d_done * 100 / d_enabled)})
    for p in plans[:3]:
        bars.append({"k": f"🗓 {_clip(p.get('title'), 10)}", "pct": int(p.get("progress") or 0)})
    return {
        "ok": True,
        "db": "todo.db",
        "updated_at": datetime.datetime.now().strftime("%H:%M:%S"),
        "stats": {
            "total": total, "open": open_n, "done": done_n,
            "today_due": stat.get("today_due") or 0,
            "overdue": stat.get("overdue") or 0,
            "high_open": stat.get("high_open") or 0,
            "completion": round(done_n * 100 / total) if total else 0,
        },
        "recent": recent,
        "goals": {"total": g_total, "done": g_done},
        "plans": plans,
        "bars": bars,
        "dailies": {
            "enabled": d_enabled,
            "done_today": d_done,
            "items": daily_list,
        },
        "groups": groups,
    }


# ---------------------------------------------------------------- 路由
# 首页静态资源的 ?v= 按文件 mtime 动态注入：style.css / dock.js 一改盘，
# 下次刷新页面就自动拉新，不用手工 bump index.html 里的版本号。
_ASSET_V_RE = re.compile(r"([\w./-]+\.(?:css|js)\?v=)[A-Za-z0-9_-]+")


def _index_html_fresh():
    """读 index.html，把其中 *.{css,js}?v=xxx 的版本号换成对应文件的 mtime。"""
    path = os.path.join(STATIC_DIR, "index.html")
    with open(path, "r", encoding="utf-8") as f:
        html = f.read()

    def _sub(m):
        name = m.group(0).split("?")[0].rsplit("/", 1)[-1]
        try:
            return m.group(1) + str(int(os.path.getmtime(os.path.join(STATIC_DIR, name))))
        except OSError:
            return m.group(0)

    return _ASSET_V_RE.sub(_sub, html)


@app.route("/")
def index():
    resp = Response(_index_html_fresh(), mimetype="text/html")
    # index.html 本身不许缓存（每次回源校验），配合上面的 mtime ?v= 才能做到「刷新即最新」
    resp.headers["Cache-Control"] = "no-cache, must-revalidate"
    return resp


@app.route("/api/ui/refresh", methods=["POST"])
def api_ui_refresh():
    """强制刷新支持接口：返回前端主要文件的当前版本（mtime）。
    前端点「刷新」按钮时先打这里确认服务在位，拿到版本后 reload。"""
    build = {}
    for name in ("index.html", "style.css", "dock.js"):
        try:
            build[name] = int(os.path.getmtime(os.path.join(STATIC_DIR, name)))
        except OSError:
            build[name] = 0
    return jsonify({"ok": True, "build": build})


@app.route("/static/<path:fname>")
def static_files(fname):
    return send_from_directory(STATIC_DIR, fname)


@app.route("/favicon.ico")
def favicon():
    """Chrome 应用窗口（launch.vbs 的 --app）会直接要 /favicon.ico。

    给多尺寸 ICO（16/24/32/48/64/128/256 全在内）：Chrome 只拿单张 256 PNG
    缩到 16/32 时，Windows 任务栏和 Alt-Tab 上就是糊的。"""
    return send_from_directory(os.path.join(STATIC_DIR, "icons"), "app-logo.ico",
                               mimetype="image/x-icon", max_age=86400)


# 注：迁移应用的前端由各自独立服务托管（如待办 http://127.0.0.1:58004/），
# 工作台不提供 /app/<name>/ 托管路由，保持系统与应用解耦。


@app.route("/api/health")
def api_health():
    """工作台自身健康检查。附加字段供「设置 → 通用」展示（launch.vbs 只看 ok）。

    外网（隧道）访问时只回最小字段：root 是本机绝对路径，没必要暴露给公网。
    """
    info = {
        "ok": True,
        "now": datetime.datetime.now().isoformat(timespec="seconds"),
        "version": "1.1",
        "stale": _stale(),
    }
    if _is_local():
        info.update({"started_at": STARTED_AT, "port": PORT, "root": ROOT})
    return jsonify(info)


@app.route("/api/obs/requests")
def api_obs_requests():
    """请求级可观测快照（P2-2）：近 window 秒的 QPS/P50/P95/慢请求/4xx/5xx。

    只读内存统计数据，不查库；仅供本机 Ops 汇总（鉴权门里有本机限定）。
    """
    try:
        window = int(request.args.get("window") or 300)
    except (TypeError, ValueError):
        window = 300
    return jsonify(reqstats.snapshot(window))


@app.route("/api/shutdown", methods=["POST"])
def api_shutdown():
    """仅回环可用。launch.vbs 发现进程跑的是旧代码时调它退出，避免端口被旧实例占着。"""
    if not _is_local():
        return jsonify({"ok": False, "msg": "仅本机可用"}), 403
    threading.Timer(0.4, lambda: os._exit(0)).start()   # 先把响应发回去再退
    return jsonify({"ok": True, "msg": "正在退出"})


@app.route("/api/apps")
def api_apps():
    cfg = load_apps()
    states = _refresh_states()
    apps = [public_app(a, states) for a in cfg["apps"]]
    return jsonify({"ok": True, "demo": False, "apps": apps})


@app.route("/api/agent/chat", methods=["POST"])
def api_agent_chat():
    """悬浮球对话入口：转发到个人智能体服务（:58022）。

    悬浮球在工作台页面（:58990）里，直连智能体是跨源；统一走主进程代理，
    鉴权也只在这里做一次。"""
    body = request.get_json(silent=True) or {}
    payload = json.dumps({"message": body.get("message") or "",
                          "session_id": body.get("session_id") or ""}).encode("utf-8")
    req = urllib.request.Request("http://127.0.0.1:58022/api/chat", data=payload,
                                 headers={"Content-Type": "application/json"}, method="POST")
    try:
        with _OPENER_NO_PROXY.open(req, timeout=30) as resp:
            return jsonify(json.loads(resp.read().decode("utf-8")))
    except Exception as exc:                                  # noqa: BLE001
        return jsonify({"ok": False, "error": "agent_unavailable: %s" % str(exc)[:160]}), 502


def _log_tail(app_id, limit=2000):
    """取子应用日志末尾若干字节，用于启动失败时把真实原因带回去。"""
    path = os.path.join(LOG_DIR, f"{app_id}.log")
    try:
        with open(path, "rb") as f:
            f.seek(0, os.SEEK_END)
            size = f.tell()
            f.seek(max(0, size - limit))
            return f.read().decode("utf-8", "ignore").strip()
    except Exception:
        return ""


def _last_log_line(app_id):
    for line in reversed(_log_tail(app_id).splitlines()):
        line = line.strip()
        if line:
            return line[:200]
    return ""


@app.route("/api/apps/<app_id>/launch", methods=["POST"])
def api_launch(app_id):
    a, cfg = app_by_id(app_id)
    if not a:
        return jsonify({"ok": False, "error": "未知应用"}), 404
    if a.get("hosted"):
        return jsonify({"ok": True, "running": True, "started": False})   # 内建应用，无进程可拉
    if not a.get("enabled"):
        return jsonify({"ok": False, "error": "该应用尚未接入（即将上线）", "enabled": False})
    if is_running(app_id):
        _user_stopped.discard(app_id)   # 用户在「已运行」时按启动，解除停止意图
        return jsonify({"ok": True, "running": True, "started": False})
    proc = None
    try:
        proc = _spawn(a, cfg)
        _user_stopped.discard(app_id)   # 成功拉起，恢复看门狗看护
    except Exception as e:
        return jsonify({"ok": False, "error": f"启动失败: {e}"})
    # 等待服务就绪：只探测目标应用（连接拒绝是瞬时的，就绪即返回），
    # 不再走 is_running() 全量刷新所有应用状态——那会被其他慢应用拖住。
    #
    # 两个细节（2026-10-24 加，职业系统那次故障暴露的）：
    #  1) 轮询间隔自适应：前 0.5s 每 80ms 探一次，之后逐步放宽到 400ms。
    #     子应用冷启动大多在 1s 内完成，原来固定 400ms 白等最多 0.4s。
    #  2) 子进程已退出就别再等：原来的实现会一直探到 LAUNCH_WAIT(90s) 才报
    #     「启动超时」。职业系统当时缺 flask + 端口被系统保留，进程秒退，
    #     用户看到的就是转一分半然后失败。现在秒退就立刻返回真实原因。
    deadline = time.time() + LAUNCH_WAIT
    interval = 0.08
    port = a.get("port")
    while time.time() < deadline:
        # 端口还没 listen 时先别做 HTTP 探测（本机那次 connect 要吃 2s，见 _port_open）
        if not port or _port_open(port):
            if _probe(a):
                _refresh_states(force=True)
                return jsonify({"ok": True, "running": True, "started": True})
        if proc is not None and proc.poll() is not None and not _pid_by_port(port, force=True):
            time.sleep(0.15)                 # 等子进程把 traceback 写完
            tail = _last_log_line(app_id)
            return jsonify({
                "ok": False,
                "error": "启动即退出（exit %s）%s" % (
                    proc.returncode, "：" + tail if tail else "，详见 logs/%s.log" % app_id),
                "log": _log_tail(app_id),
            })
        time.sleep(interval)
        interval = min(interval * 1.5, 0.3)
    return jsonify({"ok": False, "error": "启动超时，请查看 logs/ 下日志",
                    "log": _log_tail(app_id)})


@app.route("/api/apps/<app_id>/quit", methods=["POST"])
def api_quit(app_id):
    a, _ = app_by_id(app_id)
    if not a:
        return jsonify({"ok": False, "error": "未知应用"}), 404
    if a.get("hosted"):
        return jsonify({"ok": False, "error": "内建应用随工作台运行，无需停止"})
    ok, msg = _kill(a)
    _user_stopped.add(app_id)        # 告知看门狗：这是用户主动停，别无脑拉起
    _refresh_states(force=True)
    return jsonify({"ok": ok, "message": msg})


@app.route("/api/apps/<app_id>/autostart", methods=["POST"])
def api_app_autostart(app_id):
    """设置「随工作台启动」：写 app/apps.json 的 autostart 字段（唯一权威）。

    load_apps() 每次读盘，所以改完立即生效、无需重启；工作台下次启动时按这个字段拉起。
    """
    a, cfg = app_by_id(app_id)
    if not a:
        return jsonify({"ok": False, "error": "未知应用"}), 404
    if a.get("hosted"):
        return jsonify({"ok": False, "error": "内建应用随工作台启动，不能单独设置"}), 400
    data = request.get_json(silent=True) or {}
    want = bool(data.get("enabled"))
    if want and not a.get("enabled"):
        return jsonify({"ok": False, "error": "该应用尚未接入，不能设为随工作台启动"}), 400
    a["autostart"] = want
    try:
        save_apps(cfg)
    except Exception as e:
        return jsonify({"ok": False, "error": f"保存配置失败：{e}"}), 500
    return jsonify({"ok": True, "id": app_id, "autostart": want,
                    "note": "下次工作台启动时生效"})


@app.route("/api/apps/<app_id>/open-browser", methods=["POST"])
def api_open_browser(app_id):
    a, _ = app_by_id(app_id)
    if not a:
        return jsonify({"ok": False, "error": "未知应用"}), 404
    if a.get("hosted"):
        return jsonify({"ok": False, "error": "内建应用请在工作台内打开"}), 400
    import webbrowser
    webbrowser.open(a["open_url"])
    return jsonify({"ok": True})


# ---------------------------------------------------------------- 控制中台（已下线）
# 原 /api/cc/* 转发接口已移除：LLM 配置与 Logo 库由 system/setting 原生接管
# （数据在 data/setting/llm.json 与 data/setting/icons/）。


@app.route("/api/widgets/todo")
def api_widget_todo():
    return jsonify(todo_widget_data())


@app.route("/api/widgets/todo/month")
def api_widget_todo_month():
    """桌面月历联动：某个月里带截止日期的顶层待办（只读 todo.db）。

    返回按 due 分好组的结构，前端直接拿日期当 key 用，不必再缓存整表。
    口径和桌面待办卡片一致：只看 parent_type=''（顶层任务），子任务不单独占格子。
    """
    today = datetime.date.today()
    y = request.args.get("y", type=int) or today.year
    m = request.args.get("m", type=int) or today.month
    if not (1970 <= y <= 2999 and 1 <= m <= 12):
        return jsonify({"ok": False, "error": "月份不合法"}), 400
    days, err = _todo_month_days(y, m)
    if err:
        return err
    return jsonify({"ok": True, "y": y, "m": m, "days": days,
                    "count": sum(len(v) for v in days.values())})


def _todo_month_days(y, m):
    """某月的待办（按 due 分组）。返回 (days, 错误响应 or None)。"""
    today = datetime.date.today()
    try:
        first = datetime.date(y, m, 1)
        last = datetime.date(y + (1 if m == 12 else 0), 1 if m == 12 else m + 1, 1) - datetime.timedelta(days=1)
    except ValueError:
        return {}, (jsonify({"ok": False, "error": "月份不合法"}), 400)
    iso_today = today.isoformat()
    days = {}
    conn = ro_connect(TODO_DB)
    if conn is None:
        return {}, (jsonify({"ok": False, "reason": "todo.db 不存在", "days": {}}), 200)
    try:
        rows = conn.execute("""SELECT id, title, grp, priority, due, done FROM tasks
                               WHERE parent_type='' AND due BETWEEN ? AND ?
                               ORDER BY due,
                                        CASE priority WHEN 'high' THEN 0 WHEN 'mid' THEN 1 ELSE 2 END,
                                        id""", (first.isoformat(), last.isoformat())).fetchall()
    finally:
        conn.close()
    for r in rows:
        d = dict(r)
        item = {"id": d["id"], "title": d["title"], "grp": d["grp"] or "",
                "priority": d["priority"] or "low",
                "priority_label": PRIO_LABEL.get(d["priority"] or "", "低"),
                "done": bool(d["done"]),
                "overdue": bool(not d["done"] and d["due"] < iso_today)}
        days.setdefault(d["due"], []).append(item)
    return days, None


@app.route("/api/widgets/calendar/month")
def api_widget_calendar_month():
    """月历的完整数据：待办（todo.db）+ 考试节点（schedules.json）+ 倒计时。

    待办走 /api/widgets/todo/month 同一套口径；考试节点来自 `system/exam_sched.py`，
    只读公考助手那份人工核对过的时间线，不在主进程里另存一份日期。
    """
    today = datetime.date.today()
    y = request.args.get("y", type=int) or today.year
    m = request.args.get("m", type=int) or today.month
    if not (1970 <= y <= 2999 and 1 <= m <= 12):
        return jsonify({"ok": False, "error": "月份不合法"}), 400
    days, err = _todo_month_days(y, m)
    if err:
        return err
    try:
        events, month_only = exam_sched.month_events(y, m)
    except Exception as exc:                      # 时间线坏了：日历照常，只是没有节点
        events, month_only = {}, []
        print("[calendar] 考试节点读取失败：%s" % exc)
    return jsonify({"ok": True, "y": y, "m": m, "days": days,
                    "count": sum(len(v) for v in days.values()),
                    "events": events, "month_events": month_only,
                    "countdowns": exam_sched.countdowns(today)})


@app.route("/api/widgets/exam/countdown")
def api_widget_exam_countdown():
    """桌面时钟下面那行倒计时（轻量接口，不查 todo.db）。"""
    try:
        return jsonify({"ok": True, **exam_sched.countdowns()})
    except Exception as exc:
        return jsonify({"ok": False, "error": str(exc)[:200], "exams": [], "deadlines": []})



@app.route("/api/widgets/todo/toggle/<int:tid>", methods=["POST"])
def api_widget_todo_toggle(tid):
    """月历里勾掉一条待办：转发给待办子应用（写库只在它那儿做，主进程不碰）。"""
    url = TODO_SERVICE + "/tasks/%d/toggle" % tid
    try:
        req = urllib.request.Request(url, method="POST", data=b"",
                                     headers={"User-Agent": "workbench/1.0"})
        with _OPENER_NO_PROXY.open(req, timeout=6.0) as resp:
            raw = json.loads(resp.read().decode("utf-8", "replace"))
        if raw.get("ok"):
            return jsonify({"ok": True, "done": bool(raw.get("done"))})
        return jsonify({"ok": False, "error": raw.get("msg") or "待办应用拒绝了这次操作"}), 400
    except Exception as exc:          # 待办应用没起 / 超时
        return jsonify({"ok": False, "error": str(exc)[:120]}), 502


@app.route("/api/widgets/panel")
def api_widget_panel():
    cfg = load_apps()
    states = _refresh_states()
    apps = [public_app(a, states) for a in cfg["apps"]]
    running = sum(1 for a in apps if a["running"])
    return jsonify({"ok": True, "apps": apps, "running": running,
                    "total": len(apps),
                    "updated_at": datetime.datetime.now().strftime("%H:%M:%S")})


_CARDS_TTL = 15.0                 # 卡片数字的新鲜度；运行状态不受它影响（每次实时叠加）
_cards_cache = {"ts": 0.0, "payload": None}
_cards_refreshing = False
_cards_lock = threading.Lock()
_CARDS_SNAP = os.path.join(DATA_DIR, "cache", "widgets_apps.json")


def _build_cards_payload():
    """整屏卡片一次算完。各卡片数据源互相独立，并行聚合避免串行累加。"""
    cfg = load_apps()
    states = _refresh_states()
    futures = [(a, _pool.submit(card_data, a, states)) for a in cfg["apps"]]
    cards = []
    for a, fu in futures:
        item = public_app(a, states)
        try:
            item["data"] = fu.result()
        except Exception:
            item["data"] = {"ok": False, "note": "数据不可用", "metrics": [],
                            "rows": [], "ring": None, "bars": []}
        cards.append(item)
    return {"ok": True, "cards": cards,
            "updated_at": datetime.datetime.now().strftime("%H:%M:%S")}


def _cards_snap_read():
    try:
        with open(_CARDS_SNAP, encoding="utf-8") as f:
            obj = json.load(f)
        if isinstance(obj, dict) and obj.get("cards"):
            return obj
    except Exception:
        pass
    return None


def _cards_snap_write(payload):
    try:
        os.makedirs(os.path.dirname(_CARDS_SNAP), exist_ok=True)
        tmp = _CARDS_SNAP + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(payload, f, ensure_ascii=False)
        os.replace(tmp, _CARDS_SNAP)
    except Exception:
        pass


def _cards_refresh_async():
    """后台重算整屏卡片（单飞）。首页轮询很密，不能每个请求都重算。"""
    global _cards_refreshing
    with _cards_lock:
        if _cards_refreshing:
            return
        _cards_refreshing = True

    def _work():
        global _cards_refreshing
        try:
            payload = _build_cards_payload()
            with _cards_lock:
                _cards_cache["ts"] = time.time()
                _cards_cache["payload"] = payload
            _cards_snap_write(payload)
        except Exception:
            pass
        finally:
            with _cards_lock:
                _cards_refreshing = False

    threading.Thread(target=_work, daemon=True, name="widgets-apps-refresh").start()


def _cards_cached_view(payload, states):
    """缓存里的卡片数字 + 当前的运行状态/配置：点开应用后能立刻看到状态变化。"""
    data_by_id = {c.get("id"): c.get("data") for c in payload.get("cards") or []}
    cards = []
    for a in load_apps()["apps"]:
        item = public_app(a, states)
        item["data"] = data_by_id.get(a["id"]) or {"ok": False, "note": "数据加载中",
                                                   "metrics": [], "rows": [],
                                                   "ring": None, "bars": []}
        cards.append(item)
    out = dict(payload)
    out["cards"] = cards
    return out


@app.route("/api/widgets/apps")
def api_widget_apps():
    """所有应用的桌面卡片：运行状态 + 后端聚合好的指标数字。

    SWR：首屏直接给上一次的结果（进程重启后从磁盘快照起），后台再重算。
    ops 卡实测 0.8s、智能体晨报冷启动 2s+、finacal 冷启动 4s，31 张卡并行
    取最大者，串进首屏就是 1~3s 的白屏；卡片数字晚十几秒没有感知。
    """
    now = time.time()
    with _cards_lock:
        payload = _cards_cache["payload"]
        age = now - _cards_cache["ts"]
    if payload is not None:
        if age >= _CARDS_TTL:
            _cards_refresh_async()
        states = _refresh_states()
        out = _cards_cached_view(payload, states)
        out.update({"cached": True, "ts": int(_cards_cache["ts"])})
        return jsonify(out)

    snap = _cards_snap_read()
    if snap is not None:
        with _cards_lock:
            if _cards_cache["payload"] is None:
                _cards_cache["payload"] = snap
        _cards_refresh_async()
        out = _cards_cached_view(snap, _refresh_states())
        out["cached"] = True
        return jsonify(out)

    payload = _build_cards_payload()
    with _cards_lock:
        _cards_cache["payload"] = payload
        _cards_cache["ts"] = time.time()
    _cards_snap_write(payload)
    return jsonify(payload)


@app.route("/api/widgets/hotlist")
def api_widget_hotlist():
    """单张热榜卡片：支持 ?source=<榜单>，供桌面卡片点击分类「胶囊」时局部刷新。

    只重算这一张卡（不动其余卡片），前端拿到 data 后原地替换该卡片 DOM。
    这里**故意给足超时**（9s）：整屏卡片不受影响，而非常用源第一次拉要等上游。
    """
    # 单卡刷新不挡整屏，可以等久一点：冷门榜单 NewsNow 现抓实测要 8s+（常用源已预热 ~0.2s）
    return jsonify({"ok": True, "data": _card_hotlist(request.args.get("source"), timeout=20.0)})


# ---------------------------------------------------------------- 桌面右侧快讯时间线
# 卡片改成每行 3 个之后，右边空出来的竖条做成 7×24 财经快讯。
# 数据源：金十数据快讯 + 东方财富快讯，两个上游都是公开 JSON 接口、支持直连。
# 🔴 必须走 _OPENER_NO_PROXY：这台机器的系统代理带域名白名单，走代理访问这两个域名
#    一个 502 一个 567（实测），绕过去直连才 200。
NEWS_UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
           "(KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36")
JIN10_FLASH_URL = "https://flash-api.jin10.com/get_flash_list?channel=-8200&vip=1"
EM_FLASH_URL = "https://newsapi.eastmoney.com/kuaixun/v1/getlist_102_ajaxResult_50_1_.html"
NEWS_TTL = 45.0                      # 快讯滚动很快，45s 内复用同一批
_news_cache = {}                     # src -> {"at": 拉取时间戳, "items": [...], "err": ""}
_news_lock = threading.Lock()


def _news_get(url, timeout=8.0, headers=None):
    hdr = {"User-Agent": NEWS_UA, "Accept": "*/*"}
    hdr.update(headers or {})
    req = urllib.request.Request(url, headers=hdr, method="GET")
    with _OPENER_NO_PROXY.open(req, timeout=timeout) as resp:
        return resp.read().decode("utf-8", "replace")


def _news_ts(s):
    """把 '2026-11-07 07:41:00' 之类转成时间戳；解析不了返回 0（排序沉底）。"""
    for fmt in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%d %H:%M"):
        try:
            return datetime.datetime.strptime((s or "").strip(), fmt).timestamp()
        except (ValueError, TypeError):
            continue
    return 0.0


def _news_clean(text, limit=280):
    """去 HTML 标签 / 压空白 / 截断。快讯原文里常带 <b>、&nbsp; 和一串换行。"""
    t = re.sub(r"<[^>]{0,80}>", "", str(text or ""))
    t = t.replace("&nbsp;", " ").replace("\u3000", " ")
    t = re.sub(r"\s+", " ", t).strip()
    return t if len(t) <= limit else t[:limit - 1].rstrip() + "…"


def _fetch_jin10_flash(limit=40):
    raw = _news_get(JIN10_FLASH_URL, 8.0,
                    {"Referer": "https://www.jin10.com/",
                     "x-app-id": "bVBF4FyRTn5NJF5n", "x-version": "1.0.0"})
    obj = json.loads(raw)
    if obj.get("status") not in (200, "200", None):
        raise RuntimeError("金十返回 status=%s" % obj.get("status"))
    out = []
    for it in (obj.get("data") or []):
        if (it.get("extras") or {}).get("ad"):          # 广告位
            continue
        d = it.get("data") or {}
        text = _news_clean(d.get("content") or d.get("title"))
        if not text:
            continue
        t = it.get("time") or ""
        out.append({"src": "jin10", "source": "金十",
                    "time": t[11:16] or "--:--", "day": t[5:10],
                    "ts": _news_ts(t), "text": text, "title": "",
                    "reg": _news_region(text),
                    "imp": 1 if it.get("important") else 0, "url": ""})
    return out[:limit]


def _fetch_em_flash(limit=40):
    raw = _news_get(EM_FLASH_URL, 8.0, {"Referer": "https://finance.eastmoney.com/"})
    m = re.search(r"var\s+ajaxResult\s*=\s*(\{.*\})", raw, re.S)
    if not m:
        raise RuntimeError("东财返回不是 ajaxResult 格式")
    obj = json.loads(m.group(1))
    out = []
    for it in (obj.get("LivesList") or []):
        title = _news_clean(it.get("title"), 100)
        digest = _news_clean(it.get("digest"), 300)
        digest = re.sub(r"^【[^】]{0,60}】", "", digest).strip()   # 摘要开头的【标题】去掉
        text = digest or title
        if not text:
            continue
        t = (it.get("showtime") or "").strip()
        out.append({"src": "eastmoney", "source": "东财",
                    "time": t[11:16] or "--:--", "day": t[5:10],
                    "ts": _news_ts(t), "text": text, "title": title,
                    "reg": _news_region(title + " " + text),
                    "imp": 0, "url": it.get("url_m") or it.get("url_w") or ""})
    return out[:limit]


NEWS_SOURCES = {"jin10": _fetch_jin10_flash, "eastmoney": _fetch_em_flash}


def _news_shingles(text):
    """正文去掉标点后切成 3-gram 集合，用来判「同一条消息被两家都发了」。"""
    t = re.sub(r"[^\u4e00-\u9fa5A-Za-z0-9]", "", text or "")
    return {t[i:i + 3] for i in range(max(0, len(t) - 2))}


def _news_dedupe(items, thresh=0.55):
    """跨源去重：同一条消息金十和东财都会发，措辞还不一样（「【谷神星二号…发射成功】7时37分…」
    vs「7时37分，谷神星二号…在酒泉…」），所以按 3-gram 重合率判，不按字符串前缀。"""
    kept, seen = [], []
    for it in items:
        sh = _news_shingles(it.get("text"))
        if len(sh) >= 8:
            dup = False
            for prev in seen:
                inter = len(sh & prev)
                if inter and inter / max(1, min(len(sh), len(prev))) >= thresh:
                    dup = True
                    break
            if dup:
                continue
        kept.append(it)
        seen.append(sh)
    return kept


def news_flash(src="all", limit=40, timeout=9.0):
    """合并多源快讯，按时间倒序。单源失败只丢它自己（errors 里带原因），不影响另一源。"""
    want = list(NEWS_SOURCES) if src in ("", "all", None) else \
        [s for s in str(src).split(",") if s in NEWS_SOURCES]
    if not want:
        want = list(NEWS_SOURCES)

    def one(name):
        now = time.time()
        with _news_lock:
            c = _news_cache.get(name)
            if c and now - c["at"] < NEWS_TTL:
                return name, c["items"], ""
        items, err = [], ""
        try:
            items = NEWS_SOURCES[name](limit=limit) or []
        except Exception as exc:                       # 上游超时 / 代理拦 / 格式变
            err = "%s: %s" % (name, str(exc)[:120])
        with _news_lock:
            prev = _news_cache.get(name)
            # 失败但还有上一批 → 继续用旧的（标记 stale），绝不把时间线清空
            if items:
                _news_cache[name] = {"at": now, "items": items, "err": ""}
            elif prev:
                items = prev["items"]
                err = (err + "（沿用上次数据）") if err else ""
        return name, items, err

    merged, errors = [], {}
    with ThreadPoolExecutor(max_workers=len(want)) as pool:
        for name, items, err in pool.map(one, want):
            merged.extend(items)
            if err:
                errors[name] = err
    merged.sort(key=lambda x: x.get("ts") or 0, reverse=True)
    merged = _news_dedupe(merged)          # 两家都发的同一条消息只留一条
    return {"items": merged[:limit], "errors": errors,
            "at": datetime.datetime.now().strftime("%H:%M"),
            "stale": bool(errors)}


@app.route("/api/desk/news")
def api_desk_news():
    """桌面右侧快讯时间线：?src=all|jin10|eastmoney & ?limit=40"""
    src = (request.args.get("src") or "all").strip()
    try:
        limit = max(10, min(80, int(request.args.get("limit") or 40)))
    except (TypeError, ValueError):
        limit = 40
    try:
        payload = news_flash(src, limit)
        payload["ok"] = True
    except Exception as exc:
        payload = {"ok": False, "error": str(exc)[:160], "items": [], "errors": {}}
    return jsonify(payload)


# ---------------------------------------------------------------- 快讯 AI 研判
# 「国内 / 国外」归属走关键词打分（不调模型）：一条一句的标签如果每次都问模型，
# 25 条 × 每次刷新，又慢又贵，而且这活儿规则足够准。AI 只负责**研判**（挑重点 + 讲影响）。
_NEWS_INTL_WORDS = (
    "美国", "美方", "白宫", "美联储", "鲍威尔", "特朗普", "拜登", "美国国会", "美国财政部",
    "欧盟", "欧洲央行", "欧央行", "英国", "德国", "法国", "意大利", "西班牙", "荷兰",
    "日本", "日本央行", "韩国", "俄罗斯", "乌克兰", "以色列", "伊朗", "加沙", "巴勒斯坦",
    "印度", "巴西", "阿根廷", "智利", "澳大利亚", "加拿大", "墨西哥", "沙特", "阿联酋",
    "土耳其", "南非", "越南", "泰国", "新加坡", "印尼", "马来西亚", "菲律宾", "巴拉圭",
    "卡塔尔", "科威特", "伊拉克", "叙利亚", "黎巴嫩", "约旦", "埃及", "利比亚", "苏丹",
    "尼日利亚", "肯尼亚", "希腊", "葡萄牙", "瑞典", "挪威", "丹麦", "芬兰", "波兰",
    "捷克", "奥地利", "瑞士", "比利时", "爱尔兰", "新西兰", "哥伦比亚", "秘鲁",
    "委内瑞拉", "古巴", "哈萨克斯坦", "巴基斯坦", "孟加拉", "斯里兰卡", "缅甸",
    "柬埔寨", "朝鲜", "蒙古", "阿塞拜疆", "塞尔维亚", "匈牙利", "罗马尼亚",
    "欧洲", "欧元区", "德国央行", "法国央行", "英国央行", "俄央行",
    "欧佩克", "OPEC", "北约", "联合国", "IMF", "世界银行", "世贸组织", "WTO", "G7", "G20",
    "纳斯达克", "道琼斯", "标普", "纽交所", "伦敦", "特斯拉", "苹果", "英伟达", "微软",
    "谷歌", "OpenAI", "亚马逊", "Meta", "SpaceX", "三星", "台积电", "阿斯麦", "高盛",
    "摩根", "花旗", "贝莱德", "桥水", "马斯克", "巴菲特", "Coinbase", "波音",
    # 美股财报快讯里最常见的公司名（「伯克希尔哈撒韦(BRK.A.N)」这种没有国名词，
    # 只靠上面的国名/机构词表永远判不出来，之前一律落到默认值「国内」）
    "伯克希尔", "哈撒韦", "可口可乐", "麦当劳", "星巴克", "奈飞", "迪士尼", "沃尔玛",
    "宝洁", "强生", "辉瑞", "默沙东", "英特尔", "高通", "美光", "博通", "甲骨文",
    "通用汽车", "福特", "瑞银", "德意志银行", "软银", "索尼", "丰田", "本田", "大众",
    "宝马", "奔驰", "空客", "西门子", "汇丰", "渣打", "飞利浦", "诺基亚", "爱立信",
    "路透", "彭博", "华尔街", "纽约", "芝加哥", "芝商所", "CME", "LME", "COMEX",
    "美股", "美元", "美债", "欧元", "日元", "英镑", "标普500", "道指", "纳指",
)
_NEWS_DOM_WORDS = (
    "中国", "中方", "国务院", "发改委", "财政部", "央行", "人民银行", "中国央行", "证监会", "金融监管总局",
    "国家外汇管理局", "外汇局", "工信部", "商务部", "海关总署", "国家统计局", "统计局",
    "国资委", "银保监", "住建部", "生态环境部", "国家能源局", "十五五", "两会", "进博会",
    "A股", "沪深", "上证", "深证", "创业板", "科创板", "北交所", "中证", "港股", "恒生",
    "人民币", "在岸", "离岸", "国债期货", "上期所", "大商所", "郑商所", "中金所",
    "北京", "上海", "广东", "深圳", "浙江", "江苏", "山东", "河南", "四川", "湖北", "湖南",
    "福建", "安徽", "河北", "陕西", "重庆", "天津", "海南", "江西", "云南", "贵州", "山西",
    "辽宁", "吉林", "黑龙江", "内蒙古", "广西", "新疆", "西藏", "甘肃", "青海", "宁夏",
    "广州", "杭州", "成都", "武汉", "西安", "南京", "苏州", "青岛", "厦门", "长沙",
    "郑州", "合肥", "济南", "沈阳", "大连", "宁波", "无锡", "佛山", "东莞", "珠海", "雄安",
    "我国", "全国", "新闻联播", "央视", "新华社", "新华通讯社", "人民日报", "解放军", "我军",
    "沪指", "深成指", "北向资金", "社融", "MLF", "LPR", "逆回购", "降准",
    # A 股个股快讯（「XX股份在互动平台表示…」「股东总户数…」）里没有任何地名/机构名，
    # 但这些词是 A 股生态专属，用来兜这一大类。
    "互动平台", "互动易", "股东户数", "股东总户数", "龙虎榜", "涨停", "跌停",
    "机构调研", "业绩预告", "定增", "解禁", "股权激励", "董监高", "上市公司", "招股书",
    "楼市", "房贷", "公积金", "保交楼", "城中村", "社保", "医保",
    "央企", "国企", "地方债", "一线城市", "二手房",
)


# 「美方对中国企业采取单边制裁」「美国对华加征关税」这类：正文里「中国」出现得比「美国」多，
# 但事件主体在境外 —— 单纯按关键词计数会误判成国内，所以先判一条强规则。
_NEWS_FOREIGN_ACTORS = ("美方", "美国", "欧盟", "美对", "美商务部", "美国财政部", "美财政部长",
                        "特朗普", "白宫", "英国", "日本", "韩国", "德国", "法国", "澳洲", "澳大利亚")
_NEWS_FOREIGN_ACTS = ("制裁", "关税", "出口管制", "实体清单", "反倾销", "加征", "禁令", "断供")

# 「伯克希尔哈撒韦(BRK.A.N、BRK.B.N)」这类海外公司的快讯正文里一个国名都没有，
# 但括号里挂着交易所后缀的代码：.N 纽交所 / .O 纳斯达克 / .K / .P / .AM / .NQ。
# 这条最硬，命中即国外；比补一堆公司名可靠。
_NEWS_TICKER_RE = re.compile(
    r"(?<![A-Za-z0-9])[A-Z]{1,5}(?:\.[A-Z]){1,3}\.(?:N|O|K|P|AM|NQ)(?![A-Za-z])")

# 「俄罗斯联邦国家统计局」里的「国家统计局」是俄国的，裸词表会把整条判成国内。
# dom 计数前先把「<外国>（联邦）（国家）<机构>」这种组合抹掉。
_NEWS_FOREIGN_ORG_RE = re.compile(
    r"(?:俄罗斯|美国|英国|日本|法国|德国|印度|韩国|巴西|加拿大|澳大利亚|墨西哥|土耳其|南非"
    r"|意大利|西班牙|欧盟|欧洲|瑞士|瑞典|挪威|丹麦)(?:联邦)?(?:国家|中央)?"
    r"(?:统计局|央行|财政部|商务部|证监会|能源部|农业部|工业部)")


def _news_region(text):
    """国内 / 国外 / ""（判不出来就不贴标签）。

    依据从硬到软：
      1. 海外证券代码（BRK.A.N / AAPL.O）→ 国外；
      2. 境外主体 + 境外动作（「美方对华加征关税」这种主体在境外的）→ 国外；
      3. 词表加权，每个词最多计 3 次，免得长文里同一个国名刷屏压死另一方；
      4. 两边都零命中 → 返回空串。**不再默认「国内」** —— 金十的海外公司财报
         全都没有国名词，原来一律落到默认值，就成了满屏「国内」的错标签。
    """
    t = text or ""
    if _NEWS_TICKER_RE.search(t):
        return "国外"
    if any(w in t for w in _NEWS_FOREIGN_ACTORS) and any(w in t for w in _NEWS_FOREIGN_ACTS):
        return "国外"
    t_dom = _NEWS_FOREIGN_ORG_RE.sub("", t)
    intl = sum(min(t.count(w), 3) for w in _NEWS_INTL_WORDS)
    dom = sum(min(t_dom.count(w), 3) for w in _NEWS_DOM_WORDS)
    if intl > dom:
        return "国外"
    if dom > intl:
        return "国内"
    return "国外" if intl else ""


LLM_CFG_PATH = os.path.join(DATA_DIR, "setting", "llm.json")
NEWS_AI_TTL = 600.0                 # 同一批快讯 10 分钟内不再调模型
_news_ai = {"key": "", "at": 0.0, "data": None, "busy": False}
_news_ai_lock = threading.Lock()


def _llm_targets():
    """按 llm.json 的 apps.desk_news（含 fallback）排出可用渠道；读不到就空列表。"""
    try:
        with open(LLM_CFG_PATH, "r", encoding="utf-8") as f:
            cfg = json.load(f)
    except (OSError, ValueError):
        return []
    provs = cfg.get("providers") or {}
    pick = (cfg.get("apps") or {}).get("desk_news") or {}
    chain = []
    if pick.get("provider"):
        chain.append((pick["provider"], pick.get("model")))
    for name in (pick.get("fallback") or []):
        chain.append((name, None))
    if not chain and cfg.get("default_provider"):
        chain.append((cfg["default_provider"], None))
    out = []
    for name, model in chain:
        pv = provs.get(name) or {}
        m = model or pv.get("model")
        if pv.get("base_url") and pv.get("api_key") and m:
            out.append({"provider": name, "model": m,
                        "base_url": str(pv["base_url"]).rstrip("/"), "api_key": pv["api_key"]})
    return out


def _llm_chat(messages, max_tokens=900, temperature=0.4, timeout=45.0):
    """最小可用的 OpenAI 兼容对话：按渠道链逐个试，返回 (文本, "渠道 / 模型")。"""
    errs = []
    for t in _llm_targets():
        try:
            body = json.dumps({"model": t["model"], "messages": messages,
                               "temperature": temperature, "max_tokens": max_tokens},
                              ensure_ascii=False).encode("utf-8")
            req = urllib.request.Request(
                t["base_url"] + "/chat/completions", data=body, method="POST",
                headers={"Content-Type": "application/json", "Accept": "*/*",
                         "Authorization": "Bearer " + t["api_key"], "User-Agent": NEWS_UA})
            _t0 = time.time()
            with _OPENER_NO_PROXY.open(req, timeout=timeout) as resp:
                data = json.loads(resp.read().decode("utf-8", "replace"))
            try:      # 用量埋点（工作台统一收口，见 system/setting/llm_usage.py）
                from system.setting.llm_usage import record as _usage_record
                _usage_record(app="desk_news", provider=t["provider"], model=t["model"],
                              usage=data.get("usage"),
                              latency_ms=int((time.time() - _t0) * 1000), source="call")
            except Exception:
                pass
            txt = ((data.get("choices") or [{}])[0].get("message") or {}).get("content") or ""
            if txt.strip():
                return txt.strip(), "%s / %s" % (t["provider"], t["model"])
            errs.append("%s: 空返回" % t["provider"])
        except Exception as exc:
            errs.append("%s: %s" % (t["provider"], str(exc)[:100]))
    raise RuntimeError("；".join(errs) or "llm.json 里没有可用的渠道")


NEWS_AI_SYS = (
    "你是财经快讯编辑。只能依据用户给出的快讯内容做判断，"
    "不得补充材料里没有的数字、机构名、人名或时间点。"
    "判断要具体、可执行，不要写「可能」「有望」「值得关注」这类空话。"
)


def _news_ai_prompt(items):
    lines = []
    for it in items[:26]:
        txt = re.sub(r"\s+", " ", it.get("text") or "")[:150]
        lines.append("%s [%s] %s" % (it.get("time") or "--:--", it.get("reg") or "未定", txt))
    return (
        "下面是最近的一批财经快讯（时间 [国内/国外] 正文）：\n\n"
        + "\n".join(lines)
        + "\n\n请挑出真正会影响市场或政策的 4 条，只输出 JSON，格式：\n"
        '{"summary":"一句话说清当下最值得关注的主线（35~50 字）",'
        '"points":[{"text":"判断，讲清影响方向，25~45 字","reg":"国内或国外",'
        '"impact":"利多或利空或中性"}]}\n'
        "要求：\n"
        "1) points 恰好 4 条，按重要性从高到低；每条只讲一件事，不重复原文措辞。\n"
        "2) reg 按事件发生地/影响范围判断；impact 站在中国投资者视角给方向。\n"
        "3) 不许出现快讯里没有的数字、公司名、人名、政策条款。\n"
        "4) 只输出 JSON，不要代码块、不要解释。"
    )


def _news_ai_parse(text):
    """模型不一定老实：剥掉 ```json 围栏，取第一个 {...} 再试。"""
    raw = (text or "").strip()
    raw = re.sub(r"^```(?:json)?|```$", "", raw, flags=re.M).strip()
    m = re.search(r"\{.*\}", raw, re.S)
    if not m:
        raise ValueError("模型没有返回 JSON")
    obj = json.loads(m.group(0))
    summary = str(obj.get("summary") or "").strip()
    pts = []
    for p in (obj.get("points") or [])[:4]:
        if not isinstance(p, dict):
            continue
        txt = str(p.get("text") or "").strip()
        if not txt:
            continue
        reg = str(p.get("reg") or "").strip()
        imp = str(p.get("impact") or "").strip()
        pts.append({"text": txt[:90],
                    "reg": "国外" if "外" in reg else ("国内" if reg else ""),
                    "impact": imp if imp in ("利多", "利空", "中性") else "中性"})
    if not summary and not pts:
        raise ValueError("模型返回内容为空")
    return {"summary": summary[:120], "points": pts}


def news_ai_brief(src="all", force=False, limit=50):
    """对当前这屏快讯做一次研判。缓存按「这批快讯的指纹」算，内容一变就重新分析。"""
    snap = news_flash(src, limit)
    items = snap.get("items") or []
    if not items:
        return {"ok": False, "error": "还没有快讯数据", "points": []}

    h = hashlib.sha1()
    for it in items[:26]:
        h.update(("%s|%s|%s" % (it.get("src"), it.get("ts"), (it.get("text") or "")[:40]))
                 .encode("utf-8", "replace"))
    key = h.hexdigest()
    now = time.time()

    with _news_ai_lock:
        cur = _news_ai
        if (not force and cur["data"] and cur["key"] == key
                and now - cur["at"] < NEWS_AI_TTL):
            out = dict(cur["data"])
            out["cached"] = True
            return out
        if cur["busy"]:
            if cur["data"]:                      # 有旧的就先给旧的，别让人干等
                out = dict(cur["data"])
                out["cached"] = True
                out["pending"] = True
                return out
            return {"ok": False, "pending": True, "error": "正在分析…", "points": []}
        cur["busy"] = True

    try:
        body, model = _llm_chat([
            {"role": "system", "content": NEWS_AI_SYS},
            {"role": "user", "content": _news_ai_prompt(items)},
        ], max_tokens=1000, temperature=0.35, timeout=45.0)
        parsed = _news_ai_parse(body)
        out = {"ok": True, "summary": parsed["summary"], "points": parsed["points"],
               "model": model, "at": datetime.datetime.now().strftime("%H:%M"),
               "cached": False, "count": len(items)}
        with _news_ai_lock:
            _news_ai.update({"key": key, "at": now, "data": out})
        return out
    except Exception as exc:
        with _news_ai_lock:
            if _news_ai["data"]:                 # 失败了也别把上一次的研判擦掉
                out = dict(_news_ai["data"])
                out.update({"cached": True, "error": str(exc)[:140]})
                return out
        return {"ok": False, "error": str(exc)[:160], "points": []}
    finally:
        with _news_ai_lock:
            _news_ai["busy"] = False


@app.route("/api/desk/news/ai")
def api_desk_news_ai():
    """快讯 AI 研判：?src=all|jin10|eastmoney & ?force=1 强制重算。"""
    src = (request.args.get("src") or "all").strip()
    force = str(request.args.get("force") or "").lower() in ("1", "true", "yes")
    return jsonify(news_ai_brief(src, force=force))


# ---------------------------------------------------------------- 桌面天气（时钟右侧）
WEATHER_SERVICE = "http://127.0.0.1:58010"
WEATHER_CITY = "北京"
_weather_cache = {"at": 0.0, "ttl": 0.0, "data": None, "city": ""}
_weather_lock = threading.Lock()


def weather_brief(city=WEATHER_CITY, timeout=4.0):
    """时钟右侧那块小天气：转发本地「天气穿搭」子应用（:58010 /weather）并缓存。

    成功缓存 10 分钟、失败 60 秒（服务没起时也别每次刷新都去敲一遍）。
    任何异常都只返回 ok=False —— 前端把这块藏掉就行，不影响桌面其它卡片。
    """
    now = time.time()
    with _weather_lock:
        c = _weather_cache
        if c["data"] is not None and c["city"] == city and now - c["at"] < c["ttl"]:
            return c["data"]
    out = {"ok": False, "city": city}
    ttl = 60.0

    def _num(key):
        try:
            return int(round(float(snap.get(key))))
        except (TypeError, ValueError):
            return None

    snap = {}
    try:
        url = WEATHER_SERVICE + "/weather?" + urlencode({"city": city})
        req = urllib.request.Request(url, method="GET",
                                     headers={"User-Agent": "workbench/1.0"})
        with _OPENER_NO_PROXY.open(req, timeout=timeout) as resp:
            raw = json.loads(resp.read().decode("utf-8", "replace"))
        snap = (raw or {}).get("snapshot") or {}
        if raw.get("ok") and snap.get("temp") is not None:
            out = {"ok": True, "city": raw.get("city") or city,
                   "temp": _num("temp"), "text": snap.get("text") or "",
                   "min": _num("temp_min"), "max": _num("temp_max"),
                   "feels": _num("feels_like"), "humidity": _num("humidity"),
                   "wind": snap.get("wind_scale") or "",
                   "updated_at": datetime.datetime.now().strftime("%H:%M")}
            ttl = 600.0
        else:
            out["error"] = "天气服务没有返回数据"
    except Exception as exc:  # 子应用没起 / 超时 / 上游失败
        out["error"] = str(exc)[:120]
    with _weather_lock:
        _weather_cache.update({"at": now, "ttl": ttl, "data": out, "city": city})
    return out


@app.route("/api/widgets/weather")
def api_widget_weather():
    return jsonify(weather_brief(request.args.get("city") or WEATHER_CITY))


_wx_daily_cache = {"at": 0.0, "ttl": 0.0, "data": None, "city": "", "days": 0}


def weather_daily(city=WEATHER_CITY, days=7, timeout=6.0):
    """未来 N 天预报（桌面天气胶囊里的迷你走势 + 点开的「7 天」弹层用）。

    转发 :58010 /weather?days=N，只留前端画图要的字段，温度统一取整（上游给的是 16.32 这种）。
    预测失败/服务没起 → ok=False + 空列表，前端把走势图藏掉即可，绝不编造数据。
    """
    days = max(1, min(int(days or 7), 10))          # 子应用最多给 10 天
    now = time.time()
    with _weather_lock:
        c = _wx_daily_cache
        if (c["data"] is not None and c["city"] == city and c["days"] == days
                and now - c["at"] < c["ttl"]):
            return c["data"]
    out = {"ok": False, "city": city, "days": [], "updated_at": ""}
    ttl = 60.0

    def _r(v):
        try:
            return int(round(float(v)))
        except (TypeError, ValueError):
            return None

    try:
        url = WEATHER_SERVICE + "/weather?" + urlencode({"city": city, "days": days})
        req = urllib.request.Request(url, method="GET",
                                     headers={"User-Agent": "workbench/1.0"})
        with _OPENER_NO_PROXY.open(req, timeout=timeout) as resp:
            raw = json.loads(resp.read().decode("utf-8", "replace"))
        items = (raw or {}).get("daily") or []
        rows = []
        for it in items[:days]:
            if not isinstance(it, dict) or not it.get("date"):
                continue
            rows.append({
                "date": it.get("date"),
                "text": it.get("text") or "",
                "min": _r(it.get("temp_min")), "max": _r(it.get("temp_max")),
                "avg": _r(it.get("temp")),
                "precip": _r(it.get("precip_prob")),
                "humidity": _r(it.get("humidity")),
                "wind": it.get("wind_scale"),
            })
        if raw.get("ok") and rows:
            out = {"ok": True, "city": raw.get("city") or city, "days": rows,
                   "source": raw.get("source") or "",
                   "updated_at": datetime.datetime.now().strftime("%H:%M")}
            ttl = 600.0
        else:
            out["error"] = "天气服务没有返回预报"
    except Exception as exc:  # 子应用没起 / 超时 / 上游失败
        out["error"] = str(exc)[:120]
    with _weather_lock:
        _wx_daily_cache.update({"at": now, "ttl": ttl, "data": out, "city": city, "days": days})
    return out


@app.route("/api/widgets/weather/daily")
def api_widget_weather_daily():
    return jsonify(weather_daily(request.args.get("city") or WEATHER_CITY,
                                 request.args.get("days", 7, type=int)))


# ---------------------------------------------------------------- 移动端页面与接口
TODO_SERVICE = "http://127.0.0.1:58004"
MEDIA_SERVICE = "http://127.0.0.1:58005"


@app.route("/m/login")
def m_login():
    """手机登录页（用户名+密码表单，提交走统一接口 /api/auth/login）。"""
    return send_from_directory(MOBILE_DIR, "login.html")


@app.route("/m/logout", methods=["POST"])
def m_logout():
    """登出（保留 /m 路径给手机端习惯）：与会话吊销同款逻辑，顺带清掉旧口令 Cookie。"""
    auth_core.revoke_session(request.cookies.get(auth_core.SESSION_COOKIE) or "")
    resp = jsonify({"ok": True})
    resp.delete_cookie(auth_core.SESSION_COOKIE, path="/")
    resp.delete_cookie("mb_token", path="/")
    return resp


@app.route("/login")
def login_page():
    """桌面登录页。自包含内联样式 —— 未登录状态下 /static/* 是被网关挡住的，
    页面引任何外部资源都加载不出来（与手机 login.html 同一约束）。"""
    return send_from_directory(STATIC_DIR, "login.html")


@app.route("/ios/install.mobileconfig")
def ios_install_mobileconfig():
    """给 iPhone 直接下载安装包（Web Clip）：Safari 打开即提示安装到主屏幕。

    文件由 ``python tools/make_ios_webclip.py`` 生成，入口地址用的是本机局域网 IP。
    描述文件不含口令等敏感信息，因此不需要移动端登录。
    """
    path = os.path.join(BASE_DIR, "dist", "工作台.mobileconfig")
    if not os.path.exists(path):
        return jsonify({"ok": False,
                        "msg": "安装包还没生成，先在电脑上运行 python tools/make_ios_webclip.py"}), 404
    return send_file(path, mimetype="application/x-apple-aspen-config",
                     as_attachment=True, download_name="workbench.mobileconfig")


@app.route("/m")
@app.route("/m/")
def m_index():
    return send_from_directory(MOBILE_DIR, "index.html")


@app.route("/m/article")
def m_article():
    """手机「看全文」页。要一条显式路由：下面的 ``/m/<path:fname>`` 找的是
    **无扩展名的文件名**，``/m/article`` 会被它当成文件 "article" → 404。
    （静态规则优先于动态规则，所以顺序无所谓，放这儿是为了读着顺。）
    """
    return send_from_directory(MOBILE_DIR, "article.html")


@app.route("/m/doh.mobileconfig")
def m_doh_profile():
    """iOS 加密 DNS 配置：蜂窝网络下运营商 DNS 解析不了外网域名时，
    手机装这个描述文件改走阿里 DoH。必须显式给 MIME，Safari 才会认成描述文件。"""
    return send_from_directory(MOBILE_DIR, "doh.mobileconfig",
                               mimetype="application/x-apple-aspen-config")


@app.route("/m/<path:fname>")
def m_files(fname):
    resp = send_from_directory(MOBILE_DIR, fname)
    resp.direct_passthrough = False      # 交回内存，才能被 _gzip_text 压缩
    # 静态资源地址里带版本号（?v=...），可以放心让手机/Cloudflare 长期缓存；
    # HTML 不在此列（每次都要拿到最新的入口页）。
    if fname.endswith((".css", ".js", ".svg", ".woff2", ".png", ".jpg")):
        resp.headers["Cache-Control"] = "public, max-age=604800"
    return resp


@app.route("/api/m/ping", methods=["GET", "OPTIONS"])
def api_m_ping():
    """免口令的连通性探针：iOS App / 登录页在输入口令前先确认「电脑上的工作台在跑」。

    只返回服务身份与端口，不含任何业务数据，因此不需要鉴权，也允许跨源
    （App 的 WebView 来源是 capacitor://localhost，属于跨源请求）。
    """
    resp = jsonify({"ok": True, "app": "workbench", "version": "1.1",
                    "port": PORT, "host": HOST,
                    "now": datetime.datetime.now().isoformat(timespec="seconds")})
    resp.headers["Access-Control-Allow-Origin"] = "*"
    resp.headers["Access-Control-Allow-Methods"] = "GET, OPTIONS"
    resp.headers["Access-Control-Allow-Headers"] = "Content-Type"
    resp.headers["Cache-Control"] = "no-store"
    return resp


@app.route("/api/m/bootstrap")
def api_m_bootstrap():
    """手机「应用」页：各应用只读指标（复用桌面同一套 card_data，前端零运算）。

    待办自己有独立页面，数据走 /api/m/todo/*（唯一写入方），这里不重复。
    """
    cfg = load_apps()
    states = _refresh_states()
    # 待办、个人智能体在手机上有独立 tab，不重复出现在应用网格里；
    # internal:true 的 5 个后台应用（跨境/数据网关/调度/情报/运维）也不对外展示
    todo = [a for a in cfg["apps"]
            if a.get("enabled") and not a.get("internal")
            and a["id"] not in ("todo", "agent")]
    # 与 /api/widgets/apps 一致：各卡片数据源互相独立，并行聚合
    futures = [(a, _pool.submit(card_data, a, states)) for a in todo]
    cards = []
    for a, fu in futures:
        item = public_app(a, states)
        try:
            item["data"] = fu.result(timeout=1.5)
        except Exception:
            item["data"] = {"ok": False, "note": "数据加载超时", "metrics": [],
                            "rows": [], "ring": None, "bars": []}
        cards.append(item)
    return jsonify({"ok": True, "cards": cards,
                    "updated_at": datetime.datetime.now().strftime("%H:%M:%S")})


# ---------------------------------------------------------------- 手机 · 应用详情
# 详情页只读：单个应用复用桌面同一套 card_data，2.5s 硬超时。
# 某个子应用卡住只影响这一页，不拖累 /api/m/bootstrap 的整屏聚合。
M_APP_TIMEOUT = 2.5


def _m_ago(ts):
    """最近活跃时间的相对文案（会话列表用）。"""
    try:
        d = max(0, int(time.time() - float(ts)))
    except (TypeError, ValueError):
        return ""
    if d < 60:
        return "刚刚"
    if d < 3600:
        return "%d 分钟前" % (d // 60)
    if d < 86400:
        return "%d 小时前" % (d // 3600)
    return "%d 天前" % (d // 86400)


# ---------------------------------------------------------------- 手机 · 应用明细
# 详情页的第二层数据：只读、直接查各应用的既有库（和桌面卡片同一份库）。
# 全部走主键/小结果集查询；磁盘的分类汇总实测 0.4s，子应用的 /api/overview
# 要 18s，所以这里绝不能转发 HTTP，否则详情页必然超时。

HEALTH_TYPES = [("weight", "体重", "kg"), ("heart", "心率", "bpm"),
                ("sleep", "睡眠", "小时"), ("steps", "步数", "步"),
                ("exercise", "运动", "分钟"), ("water", "饮水", "ml"),
                ("calories", "热量", "kcal"), ("bp_sys", "收缩压", "mmHg"),
                ("bp_dia", "舒张压", "mmHg"), ("mood", "心情", "")]


def _m_extra_finacal():
    """模拟账户 + 持仓 + 最近成交 + 最新一日涨停预测（全部只读）。"""
    conn = ro_connect(FINACAL_DB)
    if conn is None:
        return None
    try:
        acc = conn.execute(
            "SELECT init_cash, cash, updated_at FROM paper_account WHERE id=1").fetchone()
        pos = [dict(r) for r in conn.execute(
            "SELECT name, symbol, qty, avg_cost, buy_date FROM paper_positions "
            "ORDER BY qty * avg_cost DESC LIMIT 20").fetchall()]
        tr = [dict(r) for r in conn.execute(
            "SELECT trade_date, action, name, symbol, qty, price, amount, pnl "
            "FROM paper_trades ORDER BY id DESC LIMIT 15").fetchall()]
        row = conn.execute("SELECT MAX(predict_date) FROM limit_up_predictions").fetchone()
        pdate = row[0] if row else None
        pred = []
        if pdate:
            # 同一天多套策略会重复推荐同一只票，按 symbol 取最好排名 / 最高分
            pred = [dict(r) for r in conn.execute(
                "SELECT name, symbol, MAX(score) AS score, MIN(rank) AS rank "
                "FROM limit_up_predictions WHERE predict_date=? GROUP BY symbol "
                "ORDER BY rank ASC LIMIT 20", (pdate,)).fetchall()]
    finally:
        conn.close()
    return {
        "account": ({"init": acc[0], "cash": acc[1], "updated": acc[2]} if acc else None),
        "positions": pos, "trades": tr,
        "predictions": pred, "predict_date": pdate,
    }


def _m_extra_media():
    """最近 20 篇文章（含草稿）+ 已发布 / 草稿总数，点进去走 /m/article。"""
    conn = ro_connect(_p(MEDIA_DB))
    if conn is None:
        return None
    try:
        arts = [dict(r) for r in conn.execute(
            "SELECT id, title, status, created_at FROM articles "
            "ORDER BY id DESC LIMIT 20").fetchall()]
        pub = conn.execute("SELECT COUNT(*) FROM articles WHERE status='published'").fetchone()[0]
        draft = conn.execute("SELECT COUNT(*) FROM articles WHERE status='draft'").fetchone()[0]
    finally:
        conn.close()
    return {"articles": arts, "published": pub, "draft": draft}


def _m_extra_health():
    """体重全量曲线（比卡片多，卡片只取 14 点）+ 每种指标的最新一条。"""
    conn = ro_connect(_p("health/app/data/health.db"))
    if conn is None:
        return None
    try:
        wrows = [dict(r) for r in conn.execute(
            "SELECT date, value FROM records WHERE type='weight' "
            "ORDER BY date ASC, id ASC").fetchall()]
        latest = {}
        for t, _cn, _unit in HEALTH_TYPES:
            r = conn.execute(
                "SELECT value, date FROM records WHERE type=? "
                "ORDER BY date DESC, id DESC LIMIT 1", (t,)).fetchone()
            if r and r[0] is not None:
                latest[t] = r
        total = conn.execute("SELECT COUNT(*) FROM records").fetchone()[0]
    finally:
        conn.close()
    series = None
    if len(wrows) >= 2:
        series = {"label": "体重曲线", "unit": "kg",
                  "dates": [r["date"] for r in wrows],
                  "values": [round(float(r["value"] or 0), 1) for r in wrows]}
    records = [{"k": cn, "v": latest[t][0], "unit": unit, "date": latest[t][1]}
               for t, cn, unit in HEALTH_TYPES if t in latest]
    return {"series": series, "records": records, "total": total}


def _m_extra_disk():
    """分类占用 Top8 + 最大文件 Top10 + 最近一次扫描统计（直读 index.db）。"""
    conn = ro_connect(os.path.join(DATA_DIR, "diskmaster", "index.db"))
    if conn is None:
        return None
    try:
        cats = [dict(r) for r in conn.execute(
            "SELECT category AS cat, SUM(size) AS bytes, COUNT(*) AS files "
            "FROM files WHERE is_dir=0 GROUP BY category "
            "ORDER BY bytes DESC LIMIT 8").fetchall()]
        files = [dict(r) for r in conn.execute(
            "SELECT path, size FROM files WHERE is_dir=0 "
            "ORDER BY size DESC LIMIT 10").fetchall()]
        run = conn.execute(
            "SELECT drive, mode, started_at, finished_at, "
            "files_scanned AS n_files, bytes_scanned AS n_bytes "
            "FROM scan_runs ORDER BY id DESC LIMIT 1").fetchone()
    finally:
        conn.close()
    return {"categories": cats, "files": files,
            "run": dict(run) if run else None}


_M_APP_EXTRA = {"finacal": _m_extra_finacal, "media": _m_extra_media,
                "health": _m_extra_health, "diskmaster": _m_extra_disk}


@app.route("/api/m/app/<app_id>")
def api_m_app_detail(app_id):
    """手机「应用详情」：应用元信息 + 完整只读卡片数据（metrics/rows/bars/note…）。"""
    a, _cfg = app_by_id(app_id)
    if not a or not a.get("enabled") or a.get("internal"):
        return jsonify({"ok": False, "msg": "应用不存在"}), 404
    states = _refresh_states()
    item = public_app(a, states)
    fu = _pool.submit(card_data, a, states)
    try:
        item["data"] = fu.result(timeout=M_APP_TIMEOUT)
    except Exception:                     # 超时 / 数据源抛错：只让这一页降级
        item["data"] = {"ok": False, "note": "数据读取超时，可点刷新重试",
                        "metrics": [], "rows": [], "bars": [], "ring": None}
    extra_fn = _M_APP_EXTRA.get(app_id)
    if extra_fn:
        try:
            item["extra"] = extra_fn()
        except Exception:
            item["extra"] = None          # 明细缺失不影响上面的摘要
    if app_id == "authcenter":
        my_sid = auth_core.session_sid(request.cookies.get(auth_core.SESSION_COOKIE) or "")
        try:
            item["sessions"] = [{
                "sid": s["sid"],
                "name": s["device_name"] or "未知设备",
                "type": s["device_type"] or "",
                "os": s["device_os"] or "",
                "model": s["device_model"] or "",
                "last": _m_ago(s.get("last_seen_at")),
                "online": bool(s.get("online")),
                "self": s["sid"] == my_sid,
            } for s in auth_core.active_sessions(online_only=True)]
        except Exception:
            item["sessions"] = []
    return jsonify({"ok": True, "app": item,
                    "updated_at": datetime.datetime.now().strftime("%H:%M:%S")})


@app.route("/api/m/app/<app_id>/launch", methods=["POST"])
def api_m_app_launch(app_id):
    """手机端启动应用：和桌面同一个入口（含就绪等待与失败原因回传）。"""
    return api_launch(app_id)


@app.route("/api/m/app/authcenter/revoke", methods=["POST"])
def api_m_app_revoke():
    """手机端吊销一条会话（鉴权中心唯一下放的写操作）。"""
    body = request.get_json(silent=True) or {}
    sid = (body.get("sid") or "").strip()
    if not sid:
        return jsonify({"ok": False, "msg": "缺少会话"}), 400
    my_sid = auth_core.session_sid(request.cookies.get(auth_core.SESSION_COOKIE) or "")
    if sid == my_sid:
        return jsonify({"ok": False, "msg": "这是当前设备正在用的会话，请用退出登录"}), 400
    if not auth_core.revoke_session_sid(sid):
        return jsonify({"ok": False, "msg": "该会话已失效，请刷新"}), 404
    return jsonify({"ok": True, "msg": "已吊销该会话"})


@app.route("/api/m/app/password/reveals")
def api_m_app_password_reveals():
    """手机端读取「密码查看授权」队列：电脑端申请查看后，这里返回 6 位验证码。"""
    req = urllib.request.Request("http://127.0.0.1:58008/api/vault/pending", method="GET")
    try:
        with _OPENER_NO_PROXY.open(req, timeout=6) as resp:
            return jsonify(json.loads(resp.read().decode("utf-8")))
    except Exception:
        return jsonify({"ok": False, "msg": "密码生成服务未运行或超时", "items": []}), 502


@app.route("/api/m/app/password/generate", methods=["POST"])
def api_m_app_password_generate():
    """手机端生成随机数字码并加密（密钥只随本次请求走，主进程不保存）。"""
    body = request.get_json(silent=True) or {}
    payload = json.dumps({"key": body.get("key") or "",
                          "digits": body.get("digits") or 6,
                          "count": 1, "label": "手机生成"},
                         ensure_ascii=False).encode("utf-8")
    req = urllib.request.Request("http://127.0.0.1:58008/api/generate", data=payload,
                                 headers={"Content-Type": "application/json"}, method="POST")
    try:
        with _OPENER_NO_PROXY.open(req, timeout=8) as resp:
            return jsonify(json.loads(resp.read().decode("utf-8")))
    except Exception:
        return jsonify({"ok": False, "msg": "密码生成服务未运行或超时"}), 502


# ---------------------------------------------------------------- 手机 · 首页壁纸
# 照片动辄几 MB，前端先用 canvas 缩到 ≤1600px、转 JPEG 再传；这里只做兜底限流，
# 不引第三方图像库。壁纸按扩展名存一个文件，换图时清掉旧扩展名避免残留。
WALL_DIR = os.path.join(DATA_DIR, "mobile")
WALL_MAX_BYTES = 4 * 1024 * 1024
WALL_MIMES = {"image/jpeg": "jpg", "image/jpg": "jpg",
              "image/png": "png", "image/webp": "webp"}
# 回发时用标准 MIME（image/jpg 是非标准写法，部分浏览器不认）
WALL_MIME_OF = {"jpg": "image/jpeg", "png": "image/png", "webp": "image/webp"}


def _wall_path():
    for ext in ("jpg", "png", "webp"):
        p = os.path.join(WALL_DIR, "wallpaper." + ext)
        if os.path.exists(p):
            return p
    return None


def _wall_url():
    """带 mtime 版本号：换图后手机不会继续用旧缓存。"""
    p = _wall_path()
    if not p:
        return None
    try:
        # 毫秒级：同一秒内连换两张图也不会拿到同一个缓存地址
        return "/api/m/wallpaper/file?v=%d" % int(os.path.getmtime(p) * 1000)
    except OSError:
        return None


@app.route("/api/m/wallpaper")
def api_m_wallpaper_get():
    url = _wall_url()
    return jsonify({"ok": True, "url": url, "custom": bool(url)})


@app.route("/api/m/wallpaper", methods=["POST"])
def api_m_wallpaper_save():
    # base64 会膨胀 4/3，正常压缩后的照片 0.3–1.5MB；超过 8MB 直接拒，别先读进内存
    if (request.content_length or 0) > 8 * 1024 * 1024:
        return jsonify({"ok": False, "msg": "图片太大（上限 4MB）"}), 413
    body = request.get_json(silent=True) or {}
    data = body.get("data")
    if not isinstance(data, str) or not data.startswith("data:"):
        return jsonify({"ok": False, "msg": "图片数据无效"}), 400
    head, _, b64 = data.partition(",")
    mime = head[5:].split(";")[0].strip().lower()
    ext = WALL_MIMES.get(mime)
    if not ext:
        return jsonify({"ok": False, "msg": "只支持 JPG / PNG / WebP 图片"}), 400
    try:
        raw = base64.b64decode(b64, validate=True)
    except (ValueError, TypeError):
        return jsonify({"ok": False, "msg": "图片解码失败"}), 400
    if not raw:
        return jsonify({"ok": False, "msg": "图片为空"}), 400
    if len(raw) > WALL_MAX_BYTES:
        return jsonify({"ok": False, "msg": "图片太大（上限 4MB）"}), 413
    # 校验文件头：别把随便一段二进制改名成 .jpg 就存下来当图片发回去
    ok = raw.startswith(b"\xff\xd8\xff") if ext == "jpg" else (
        raw.startswith(b"\x89PNG\r\n\x1a\n") if ext == "png"
        else raw.startswith(b"RIFF") and raw[8:12] == b"WEBP")
    if not ok:
        return jsonify({"ok": False, "msg": "图片内容与格式不符"}), 400
    os.makedirs(WALL_DIR, exist_ok=True)
    tmp = os.path.join(WALL_DIR, "wallpaper.tmp")
    with open(tmp, "wb") as f:
        f.write(raw)
    for old in ("jpg", "png", "webp"):
        if old != ext:
            try:
                os.remove(os.path.join(WALL_DIR, "wallpaper." + old))
            except OSError:
                pass
    os.replace(tmp, os.path.join(WALL_DIR, "wallpaper." + ext))
    return jsonify({"ok": True, "url": _wall_url()})


@app.route("/api/m/wallpaper", methods=["DELETE"])
def api_m_wallpaper_reset():
    for old in ("jpg", "png", "webp"):
        try:
            os.remove(os.path.join(WALL_DIR, "wallpaper." + old))
        except OSError:
            pass
    return jsonify({"ok": True, "url": None})


@app.route("/api/m/wallpaper/file")
def api_m_wallpaper_file():
    """壁纸文件。路径里带版本号，可以长缓存；文件不在就 404，前端回默认图。"""
    p = _wall_path()
    if not p:
        return jsonify({"ok": False, "msg": "未设置壁纸"}), 404
    ext = p.rsplit(".", 1)[-1]
    resp = send_file(p, mimetype=WALL_MIME_OF.get(ext, "image/jpeg"))
    resp.headers["Cache-Control"] = "private, max-age=31536000, immutable"
    resp.headers["X-Content-Type-Options"] = "nosniff"
    return resp


# ---------------------------------------------------------------- 手机 · 公考助手
# 公考助手是独立服务（127.0.0.1:58014，纯标准库），手机经工作台转发：
#   /api/m/gongkao/summary      概览（本地读 data/gongkao，服务没起也能看）
#   /api/m/gongkao/recommend    上次匹配结果（读 last_match_full.json，不动用 27MB 职位表）
#   /api/m/gongkao/<rest>       其余只读/写接口转发到公考助手 /api/<rest>
# 只转发 /api/ 下的接口，路径里不允许 ..，避免把转发器变成任意 URL 访问器。
GONGKAO_DIR = os.path.join(DATA_DIR, "gongkao")
GONGKAO_BASE = "http://127.0.0.1:58014"
M_GK_TIMEOUT = 6.0          # 转发超时：岗位检索要遍历 1.8 万行，实测 0.3s 内
M_GK_QUICK = 2.5            # 概览里的两个附带请求，服务没起时别把整页拖住


def _gk_read(rel, default=None):
    """读 data/gongkao 下的小 JSON（统计/上次匹配），失败一律给默认值。"""
    try:
        with open(os.path.join(GONGKAO_DIR, rel), "r", encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return default


def _gk_fetch(path, timeout=M_GK_QUICK):
    """GET 公考助手的 JSON 接口；失败返回 None（调用方据此判断服务是否在跑）。"""
    try:
        with _OPENER_NO_PROXY.open(GONGKAO_BASE + path, timeout=timeout) as r:
            return json.loads(r.read().decode("utf-8"))
    except (urllib.error.URLError, OSError, ValueError):
        return None


@app.route("/api/m/gongkao/summary")
def api_m_gongkao_summary():
    """手机公考首页：岗位池 / 上次匹配 / 今日学习 / 最近考试节点。

    统计与匹配结果直接读本地文件（桌面卡片同一份数据），只有学习状态和考试
    时间线需要公考服务在线 —— 它没起时这两块返回 null，页面提示启动，不白屏。
    """
    stats = _gk_read(os.path.join("import", "stats.json"), {}) or {}
    pool = _gk_read("pool_stats.json", {}) or {}
    last = _gk_read("last_match.json")
    prof = _gk_read("profile.json", {}) or {}

    f_study = _pool.submit(_gk_fetch, "/api/study/status")
    f_sched = _pool.submit(_gk_fetch, "/api/schedule?exam=guokao")
    try:
        study = f_study.result(timeout=M_GK_QUICK + 1)
    except Exception:
        study = None
    try:
        sched = f_sched.result(timeout=M_GK_QUICK + 1)
    except Exception:
        sched = None

    out = {
        "ok": True,
        "running": bool(study or sched),
        "positions": {
            "total": pool.get("total") or stats.get("total_rows") or 0,
            "raw_total": pool.get("raw_total") or stats.get("total_rows") or 0,
            "cangong": pool.get("cangong") or 0,
            "headcount": pool.get("headcount_total") or stats.get("headcount_total") or 0,
            "exam": stats.get("exam_id") or "",
        },
        "match": None,
        "study": None,
        "exam": None,
        "profile": {"exists": bool(prof), "name": (prof or {}).get("name") or "",
                    "major": (prof or {}).get("major") or ""},
    }
    if last:
        out["match"] = {
            "exists": True,
            "at": last.get("at") or "",
            "candidate_count": last.get("candidate_count") or 0,
            "kept_total": last.get("kept_total") or len(last.get("top") or []),
            "max_score": last.get("max_score") or 0,
            "avg_score": last.get("avg_score") or 0,
            "profile_name": (last.get("profile") or {}).get("name") or "",
        }
    if isinstance(study, dict) and study.get("ok"):
        latest = ((study.get("mocks") or {}).get("latest") or {})
        out["study"] = {
            "today": study.get("today") or {},
            "wrong": study.get("wrong") or 0,
            "reads": study.get("reads") or 0,
            "questions": (study.get("questions") or {}).get("total") or 0,
            "materials": (study.get("materials") or {}).get("total") or 0,
            "mocks": (study.get("mocks") or {}).get("total") or 0,
            "latest_mock": {"name": latest.get("name") or "", "date": latest.get("date") or ""}
                           if latest else None,
        }
    if isinstance(sched, dict) and sched.get("ok"):
        out["exam"] = {
            "code": sched.get("exam") or "guokao",
            "name": sched.get("name") or "",
            "short": sched.get("short") or "",
            "today": sched.get("today") or "",
            "next": sched.get("next"),
            "badges": sched.get("badges") or [],
        }
    resp = jsonify(out)
    resp.headers["Cache-Control"] = "no-store"
    return resp


@app.route("/api/m/gongkao/recommend")
def api_m_gongkao_recommend():
    """上次匹配的推荐岗位（分页）。只读缓存，绝不在这里触发匹配。"""
    try:
        page = max(1, int(request.args.get("page") or 1))
        size = max(1, min(int(request.args.get("size") or 20), 50))
    except (TypeError, ValueError):
        page, size = 1, 20
    full = _gk_read("last_match_full.json")
    last = full or _gk_read("last_match.json")
    if not last:
        return jsonify({"ok": False, "msg": "还没有匹配结果，请先在电脑端「选岗」里跑一次"})
    rows = last.get("top") or []
    start = (page - 1) * size
    items = []
    for it in rows[start:start + size]:
        ins = it.get("insight") or {}
        items.append({
            "uid": it.get("uid") or "",
            "dept": it.get("dept_name") or "",
            "position": it.get("position_name") or "",
            "city": it.get("work_city") or "",
            "headcount": it.get("headcount") or 0,
            "total": it.get("total") or 0,
            "education": it.get("education") or "",
            "political": it.get("political") or "",
            "grassroots": it.get("grassroots_years") or "",
            "category": it.get("exam_category") or "",
            "ratio": it.get("interview_ratio") or "",
            "exam": it.get("exam_id") or "",
            "why": it.get("match_why") or "",
            "brief": ins.get("brief") or "",
            "major": it.get("major") or "",
            "remark": it.get("remark") or "",
            "phone": it.get("phone1") or "",
            "website": it.get("dept_website") or "",
            "job_code": it.get("job_code") or "",
        })
    resp = jsonify({
        "ok": True,
        "total": len(rows),
        "page": page,
        "size": size,
        "pages": (len(rows) + size - 1) // size,
        "truncated": bool(not full),
        "at": last.get("at") or "",
        "candidate_count": last.get("candidate_count") or 0,
        "max_score": last.get("max_score") or 0,
        "avg_score": last.get("avg_score") or 0,
        "profile_name": (last.get("profile") or {}).get("name") or "",
        "items": items,
    })
    resp.headers["Cache-Control"] = "no-store"
    return resp


@app.route("/api/m/gkasset/<path:rest>")
def api_m_gkasset(rest):
    """题库/公告配图转发（题干里的 /bankimg/xxx.png、/anno/xxx.png 是公考服务的本地静态图）。

    题目正文里的图片地址是相对路径，手机页面同源在工作台，不转发会 404；
    只放行这两个目录，避免变成任意文件读取。
    """
    if not rest.startswith(("bankimg/", "anno/")) or ".." in rest:
        return jsonify({"ok": False, "msg": "无效资源路径"}), 404
    try:
        with _OPENER_NO_PROXY.open(GONGKAO_BASE + "/" + rest, timeout=8) as r:
            body = r.read()
            ctype = r.headers.get("Content-Type") or "application/octet-stream"
            resp = Response(body, status=r.status, content_type=ctype)
            resp.headers["Cache-Control"] = "public, max-age=604800"
            return resp
    except (urllib.error.URLError, OSError):
        return jsonify({"ok": False, "msg": "图片不可用"}), 404


@app.route("/api/m/gongkao/<path:rest>", methods=["GET", "POST"])
def api_m_gongkao_proxy(rest):
    """把手机请求原样转发给公考助手（岗位检索 / 时间线 / 学习模块）。

    只允许 /api/ 下的相对路径；公考服务未启动时返回 503 + need_start，
    前端据此显示「启动应用」，而不是一个看不懂的网络错误。
    """
    if not rest or rest.startswith("/") or ".." in rest:
        return jsonify({"ok": False, "msg": "无效接口路径"}), 400
    url = GONGKAO_BASE + "/api/" + rest
    qs = request.query_string.decode("utf-8", "ignore")
    if qs:
        url += "?" + qs
    data = None
    if request.method == "POST":
        payload = request.get_json(silent=True)
        data = json.dumps(payload if payload is not None else {},
                          ensure_ascii=False).encode("utf-8")
    req = urllib.request.Request(url, data=data, method=request.method,
                                 headers={"Content-Type": "application/json"})
    try:
        with _OPENER_NO_PROXY.open(req, timeout=M_GK_TIMEOUT) as r:
            body = r.read()
            ctype = r.headers.get("Content-Type") or "application/json; charset=utf-8"
            resp = Response(body, status=r.status, content_type=ctype)
            resp.headers["Cache-Control"] = "no-store"
            return resp
    except urllib.error.HTTPError as e:
        body = e.read()
        ctype = e.headers.get("Content-Type") or "application/json; charset=utf-8"
        return Response(body, status=e.code, content_type=ctype)
    except (urllib.error.URLError, OSError):
        return jsonify({"ok": False, "need_start": True,
                        "msg": "公考助手未运行，请先在「应用」页启动"}), 503


# ---------------------------------------------------------------- 手机 · 电脑端 AI 对话
# 三款桌面 AI 应用（WorkBuddy / Qoder CN / MiniMax）由工作台带 CDP 调试口拉起，
# 手机通过这里读当前会话、发消息。实现细节见 system/ai_relay.py。
# 这三个应用不在 apps.json 里（是外部安装的桌面程序），所以单独一个端点报状态。
@app.route("/api/m/ai/apps")
def api_m_ai_apps():
    resp = jsonify({"ok": True, "apps": ai_relay.list_apps()})
    resp.headers["Cache-Control"] = "no-store"
    return resp


@app.route("/api/m/ai/history")
def api_m_ai_history():
    app = request.args.get("app") or "workbuddy"
    try:
        limit = int(request.args.get("limit") or 40)
    except (TypeError, ValueError):
        limit = 40
    try:
        out = ai_relay.history(app, limit)
    except ai_relay.RelayError as exc:
        return jsonify({"ok": False, "app": app, "code": exc.code, "msg": exc.msg})
    resp = jsonify(out)
    resp.headers["Cache-Control"] = "no-store"
    return resp


@app.route("/api/m/ai/launch", methods=["POST"])
def api_m_ai_launch():
    body = request.get_json(silent=True) or {}
    app = (body.get("app") or "").strip()
    if not app:
        return jsonify({"ok": False, "msg": "缺少应用"}), 400
    try:
        return jsonify(ai_relay.launch(app))
    except ai_relay.RelayError as exc:
        return jsonify({"ok": False, "app": app, "code": exc.code, "msg": exc.msg})


@app.route("/api/m/ai/send", methods=["POST"])
def api_m_ai_send():
    body = request.get_json(silent=True) or {}
    app = (body.get("app") or "").strip()
    text = (body.get("text") or "").strip()
    if not app or not text:
        return jsonify({"ok": False, "msg": "缺少应用或内容"}), 400
    try:
        out = ai_relay.send(app, text)
    except ai_relay.RelayError as exc:
        return jsonify({"ok": False, "app": app, "code": exc.code, "msg": exc.msg})
    return jsonify(out)


# ── 手机端原生 App（v2）─────────────────────────────────────────────────
# 与 /m/ 网页共用同一套会话（wb_session Cookie）。原生 URLSession 默认共享
# HTTPCookieStorage，登录一次后 Cookie 会自己持久化 —— 不额外发 Bearer token，
# 少一套凭证就少一处泄露面。所有 v2 接口都落在 /api/m/ 前缀内，自动受
# MOBILE_ALLOW 约束；只有 ping / login 进免登录白名单。
def _mv2_json(payload, status=200):
    resp = jsonify(payload)
    resp.status_code = status
    resp.headers["Cache-Control"] = "no-store"
    return resp


@app.route("/api/m/v2/ping", methods=["GET", "OPTIONS"])
def api_m_v2_ping():
    """原生 App 的连通性探针 + 服务身份（不含任何业务数据）。"""
    resp = _mv2_json({"ok": True, "app": "workbench", "version": "2",
                      "port": PORT, "host": HOST,
                      "now": datetime.datetime.now().isoformat(timespec="seconds")})
    resp.headers["Access-Control-Allow-Origin"] = "*"
    resp.headers["Access-Control-Allow-Methods"] = "GET, OPTIONS"
    resp.headers["Access-Control-Allow-Headers"] = "Content-Type"
    return resp


@app.route("/api/m/v2/login", methods=["POST"])
def api_m_v2_login():
    """原生 App 登录：直接复用统一登录（含两步验证 / 设备识别 / 失败锁定）。"""
    return auth_api.login()


@app.route("/api/m/v2/logout", methods=["POST"])
def api_m_v2_logout():
    return auth_api.logout()


@app.route("/api/m/v2/session")
def api_m_v2_session():
    """会话探针：启动时判断 Cookie 是否仍然有效（无效由网关返回 401）。"""
    return auth_api.me()


@app.route("/api/m/v2/feed")
def api_m_v2_feed():
    """「今日」页聚合：市场三指数 + 待办摘要 + 健康卡片 + 今日发布 + 应用运行数。

    行情走 finacal 的 /api/card/overview（那边已并发取数并带 2s 硬截止），
    放线程池里和本地库卡片并行，避免行情慢拖住整页。
    """
    fut = _pool.submit(_mv2_market)

    tw = todo_widget_data()
    todo = None
    if tw.get("ok"):
        todo = {"stats": tw["stats"], "recent": tw.get("recent") or []}

    health = _card_health()
    media = _card_media()

    try:
        market = fut.result(timeout=6)
    except Exception:                                            # noqa: BLE001
        market = []

    cfg = load_apps()
    states = _refresh_states()
    apps = [public_app(a, states) for a in cfg["apps"]
            if a.get("enabled") and not a.get("internal")]
    u = getattr(g, "auth_user", None) or {}

    return _mv2_json({
        "ok": True,
        "today": datetime.date.today().isoformat(),
        "updated_at": datetime.datetime.now().strftime("%H:%M:%S"),
        "user": {"username": u.get("username") or "", "role": u.get("role") or ""},
        "market": market,
        "todo": todo,
        "health": {"ok": bool(health.get("ok")),
                   "metrics": health.get("metrics") or [],
                   "spark": health.get("spark")},
        "media": {"metrics": media.get("metrics") or [], "rows": media.get("rows") or []},
        "apps": {"running": sum(1 for a in apps if a["running"]), "total": len(apps)},
    })


def _mv2_market():
    """三指数原始数值（客户端自己排版）：[{'key','label','price','chg'}]。"""
    try:
        payload = _hotlist_get(FINACAL_API + "/api/card/overview", 4.0)
        d = payload.get("data") or {}
    except Exception:                                            # noqa: BLE001
        return []
    out = []
    for key, label in (("asi", "上证"), ("nasdaq", "纳指"), ("gold", "黄金")):
        it = d.get(key) or {}
        if it.get("price") is None:
            continue
        out.append({"key": key, "label": label,
                    "price": it.get("price"), "chg": it.get("chg")})
    return out


@app.route("/api/m/v2/hot")
def api_m_v2_hot():
    """「资讯」页：热榜只读代理（hotlist 只监听 127.0.0.1，手机连不上）。

    source 只接受榜单清单里的 id；缺省 / 非法一律回落「综合」合并榜。
    """
    src = (request.args.get("source") or "").strip()
    try:
        limit = int(request.args.get("limit") or 20)
    except (TypeError, ValueError):
        limit = 20
    limit = max(1, min(limit, 30))

    labels = dict(_hotlist_sources())
    if src and re.fullmatch(r"[A-Za-z0-9_-]{1,40}", src) and src in labels:
        url = "%s/api/newsnow/hot?source=%s&limit=%d" % (HOTLIST_API, src, limit)
        label = labels[src]
    else:
        src = ""
        url = "%s/api/newsnow/hot/batch?sources=%s&limit=%d&sort=rank" % (
            HOTLIST_API, ",".join(_hotlist_popular()), limit)
        label = "综合"

    try:
        payload = _hotlist_get(url, 10.0)
    except Exception:                                            # noqa: BLE001
        return _mv2_json({"ok": False, "msg": "热榜数据源启动中，请稍后再试",
                          "label": label, "source": src,
                          "sources": [{"id": s, "name": n} for s, n in labels.items()],
                          "items": []}, 503)

    items = []
    for it in (payload.get("items") or [])[:limit]:
        items.append({
            "title": it.get("title") or "",
            "url": it.get("url") or "",
            "platform": it.get("platform") or it.get("source_name") or it.get("source_id") or "",
            "heat": it.get("heat_text") or "",
            "rank": it.get("rank"),
        })
    return _mv2_json({"ok": True, "label": label, "source": src,
                      "sources": [{"id": s, "name": n} for s, n in labels.items()],
                      "items": items})


@app.route("/api/m/media_article")
def api_m_media_article():
    """手机「看全文」：把发帖中心的一篇文章读出来给手机看（只读）。

    为什么非要走主进程代理：
      - media 只监听 ``127.0.0.1:58005``，**手机根本连不上它**（也不该为了看一篇文章
        把整个 media 暴露到局域网）；
      - 主进程监听 ``0.0.0.0:58990``，``/api/m/*`` 又在移动端白名单内 ——
        这是唯一一条「手机能读、暴露面又最小」的路。
    ``id`` 强制转 int：不给路径拼接留任何口子。
    """
    try:
        article_id = int(request.args.get("id") or 0)
    except (TypeError, ValueError):
        article_id = 0
    if article_id <= 0:
        return jsonify({"ok": False, "msg": "缺少文章 id"}), 400
    req = urllib.request.Request(f"{MEDIA_SERVICE}/api/articles/{article_id}", method="GET")
    try:
        with _OPENER_NO_PROXY.open(req, timeout=25) as r:
            return Response(r.read(), status=r.status,
                            content_type=r.headers.get("Content-Type", "application/json"))
    except urllib.error.HTTPError as e:
        return Response(e.read(), status=e.code,
                        content_type=e.headers.get("Content-Type", "application/json"))
    except Exception:
        return jsonify({"ok": False, "msg": "发帖中心未运行"}), 503


@app.route("/m/agent")
def m_agent():
    """手机端个人智能体页。

    单独一条显式路由，理由同 /m/article：下面的 ``/m/<path:fname>``
    会把 "agent" 当成无扩展名文件名去找。
    """
    return send_from_directory(MOBILE_DIR, "agent.html")


# ── 手机端：个人智能体代理 ──────────────────────────────────────────────
# Agent 只监听 127.0.0.1:58022，手机连不上；这里按「接口白名单」转发，
# 鉴权沿用 /m/ 会话。白名单写死，避免变成任意 URL 代理。
AGENT_SERVICE = "http://127.0.0.1:58022/api/"
AGENT_GET = {"health", "tools", "briefing", "approvals", "audit", "sessions"}
AGENT_POST = {"chat", "briefing", "review"}
AGENT_AP_RE = re.compile(r"^approvals/ap_[0-9]{8}_[0-9]{3}/(decide|execute|undo)$")


@app.route("/api/m/agent/<path:rest>", methods=["GET", "POST"])
def api_m_agent(rest):
    if request.method == "GET" and not (rest in AGENT_GET or AGENT_AP_RE.match(rest)):
        return jsonify({"ok": False, "msg": "不支持的智能体接口"}), 404
    if request.method == "POST" and not (rest in AGENT_POST or AGENT_AP_RE.match(rest)):
        return jsonify({"ok": False, "msg": "不支持的智能体接口"}), 404
    body = request.get_data() if request.method == "POST" else None
    url = AGENT_SERVICE + rest
    if request.query_string:
        url += "?" + request.query_string.decode("utf-8", "ignore")
    req = urllib.request.Request(url, data=body, method=request.method)
    if body is not None:
        req.add_header("Content-Type", "application/json")
    try:
        with _OPENER_NO_PROXY.open(req, timeout=50 if rest == "chat" else 20) as r:
            return Response(r.read(), status=r.status,
                            content_type=r.headers.get("Content-Type", "application/json"))
    except urllib.error.HTTPError as e:
        return Response(e.read(), status=e.code,
                        content_type=e.headers.get("Content-Type", "application/json"))
    except Exception:
        return jsonify({"ok": False, "msg": "智能体未运行"}), 503


# ── 手机端：电视遥控代理 ────────────────────────────────────────────────
# 与 media_article 同一套理由：tvremote 只监听 127.0.0.1:58020，手机连不上它，
# 也不该为了遥控把整个子应用暴露到局域网。这里按「接口白名单」转发，鉴权沿用
# /m/ 会话（MOBILE_ALLOW 已放行 /api/m/ 前缀）。
TVREMOTE_SERVICE = "http://127.0.0.1:58020/api/"
# 白名单必须写死：有它才不会变成「任意 URL 代理」。
# shot 同时对应 GET（取图）与 POST（触发抓图），故两种方法都放行。
TVREMOTE_ALLOW = {"status", "key", "action", "text", "apps", "launch", "shot"}


@app.route("/api/m/tvremote/<path:rest>", methods=["GET", "POST"])
def api_m_tvremote(rest):
    if rest not in TVREMOTE_ALLOW:
        return jsonify({"ok": False, "msg": "不支持的遥控接口"}), 404
    body = None
    if request.method == "POST":
        body = request.get_data() or b"{}"
    req = urllib.request.Request(TVREMOTE_SERVICE + rest, data=body, method=request.method)
    if body is not None:
        req.add_header("Content-Type", "application/json")
    try:
        with _OPENER_NO_PROXY.open(req, timeout=35) as r:
            return Response(r.read(), status=r.status,
                            content_type=r.headers.get("Content-Type", "application/json"))
    except urllib.error.HTTPError as e:
        return Response(e.read(), status=e.code,
                        content_type=e.headers.get("Content-Type", "application/json"))
    except Exception:
        return jsonify({"ok": False, "msg": "电视遥控服务未运行"}), 503


@app.route("/api/m/todo/<path:rest>", methods=["GET", "POST", "PATCH", "DELETE"])
def api_m_todo(rest):
    """待办读写一律转发给待办服务：写库始终只由 system/todo 一家完成（工作台保持只读）。

    待办服务把蓝图挂在根路径（system/todo/server.py 的 register_blueprint 无 url_prefix），
    所以目标是 /bootstrap、/tasks/... 而不是 /api/todo/...。
    """
    req = urllib.request.Request(
        f"{TODO_SERVICE}/{rest}",
        data=request.get_data() or None,
        method=request.method,
        headers={"Content-Type": request.headers.get("Content-Type", "application/json")})
    try:
        with _OPENER_NO_PROXY.open(req, timeout=90) as r:
            return Response(r.read(), status=r.status,
                            content_type=r.headers.get("Content-Type", "application/json"))
    except urllib.error.HTTPError as e:
        return Response(e.read(), status=e.code,
                        content_type=e.headers.get("Content-Type", "application/json"))
    except Exception:
        return jsonify({"ok": False, "msg": "待办服务未运行，请在电脑上启动待办"}), 503


@app.route("/api/debug/sources")
def api_debug_sources():
    """临时排障用：列出各子应用数据源的表与行数（只读）。"""
    out = {}
    for aid, cfg in DATA_SOURCES.items():
        path = _src_path(cfg)
        info = {"path": cfg["path"], "exists": os.path.exists(path)}
        if info["exists"] and cfg["kind"] == "sqlite":
            try:
                conn = ro_connect(path)
                info["tables"] = {t: _scalar(conn, f'SELECT COUNT(*) FROM "{t}"')
                                  for t in _tables(conn)[:24]}
                info["cols"] = {t: [r[1] for r in conn.execute(
                    f'PRAGMA table_info("{t}")')] for t in _tables(conn)[:24]}
                conn.close()
            except Exception as e:
                info["error"] = f"{type(e).__name__}: {e}"
        out[aid] = info
    return jsonify(out)


# ---------------------------------------------------------------- 随工作台启动
AUTOSTART_GAP = 0.8      # 相邻两个应用的拉起间隔（秒）：避免同时 fork 一堆进程抢 CPU


def _autostart_apps():
    """工作台启动时拉起 apps.json 里 autostart=true 且 enabled=true 的应用。

    - 在后台线程里跑：拉起是 Popen（快），但 netstat 探测 + 多个应用连起来仍会拖慢启动，
      没必要让工作台窗口等它们。
    - 只 spawn 不等就绪：应用自己初始化要几十秒（finacal 约 45s），等它们会把
      工作台窗口卡住；就绪状态由前端 4 秒轮询自然收敛。
    - _spawn 自带「已在监听就不重复拉起」的守卫，所以手动开过的应用不会堆出第二份。
    """
    try:
        cfg = load_apps()
    except Exception as e:
        print(f"[autostart] 读取 apps.json 失败，跳过：{e}", flush=True)
        return
    targets = [a for a in cfg["apps"] if a.get("enabled") and a.get("autostart")]
    if not targets:
        return
    # pythonw 下 stdout 被重定向到文件、默认块缓冲：不 flush 的话这几行要等攒满 8KB
    # 才落盘，排查「到底起没起」时看不到。
    print(f"[autostart] 待拉起 {len(targets)} 个：{[a['id'] for a in targets]}", flush=True)
    for a in targets:
        try:
            proc = _spawn(a, cfg)
            state = "已在运行，跳过" if proc is None else f"已拉起 PID {proc.pid}"
            print(f"[autostart] {a['id']}: {state}", flush=True)
        except Exception as e:
            print(f"[autostart] {a['id']} 拉起失败：{e}", flush=True)
        time.sleep(AUTOSTART_GAP)


# ── 外网访问（反向隧道）────────────────────────────────────────────────
# 只允许在电脑本机操作：隧道本身会把手机用的 /m 页面带到公网，但绝不能让
# 远端请求反过来启动/停止隧道。
def _tunnel_denied():
    if not _is_local():
        return jsonify({"ok": False, "msg": "外网访问只能在电脑本机管理"}), 403
    u = getattr(g, "auth_user", None)
    if u is None and not getattr(g, "auth_bootstrap", False):
        return jsonify({"ok": False, "msg": "需要管理员权限"}), 403
    if u is not None and u.get("role") != "admin":
        return jsonify({"ok": False, "msg": "需要管理员权限"}), 403
    return None


@app.route("/api/tunnel/status")
def api_tunnel_status():
    denied = _tunnel_denied()
    if denied:
        return denied
    return jsonify({"ok": True, **tunnel.status()})


@app.route("/api/tunnel/start", methods=["POST"])
def api_tunnel_start():
    denied = _tunnel_denied()
    if denied:
        return denied
    st = tunnel.start(PORT)
    return jsonify({"ok": bool(st.get("url")), **st,
                    "msg": "已开启外网访问" if st.get("url") else (st.get("error") or "启动失败")})


@app.route("/api/tunnel/stop", methods=["POST"])
def api_tunnel_stop():
    denied = _tunnel_denied()
    if denied:
        return denied
    tunnel.stop()
    return jsonify({"ok": True, **tunnel.status(), "msg": "已关闭外网访问"})


def _autostart_tunnel():
    """开机自动拉起固定域名隧道（只有配置过命名隧道才会生效）。

    Quick Tunnel 不自动开：它的地址每次都变，自动开只会让手机端对不上。
    """
    cfg, url = tunnel.named_config()
    if not cfg:
        return
    time.sleep(3)                             # 等 Flask 先绑定端口
    st = tunnel.start(PORT)
    if st.get("ready"):
        print("[tunnel] 外网访问已就绪：%s" % st.get("url"), flush=True)
    else:
        print("[tunnel] 外网访问启动失败：%s" % (st.get("error") or "未知原因"), flush=True)


def _autostart_model_relay():
    """ChatGPT 桌面版只肯发它自家的模型名（gpt-5.6-sol 等），
    这里起本地中继把 model 改写成工作台渠道的真实模型再转发。
    端口被占用说明已有实例在跑，直接跳过。"""
    sys.path.insert(0, os.path.join(BASE_DIR, "tools"))
    try:
        import model_relay
        model_relay.serve()
    except OSError as e:
        if getattr(e, "winerror", None) == 10048 or getattr(e, "errno", None) == 98:
            print("[relay] 已在运行（127.0.0.1:15722）", flush=True)
        else:
            print("[relay] 启动失败：%s" % e, flush=True)
    except Exception as e:
        print("[relay] 启动失败：%s" % e, flush=True)


def run():
    _bind_setting_runtime()                   # 设置模块的资源页需要工作台运行时状态
    threading.Thread(target=_autostart_apps, daemon=True).start()
    threading.Thread(target=_watchdog_loop, daemon=True).start()
    threading.Thread(target=_autostart_tunnel, daemon=True).start()
    threading.Thread(target=_autostart_model_relay, daemon=True, name="model-relay").start()
    # 系统指标采样器（内存 / CPU / 进程占用）——「系统大师」卡片用。
    # 提前起：占用率是两次采样做差算的，等第一张卡来请求才开始采的话，
    # 首屏会是「—」，刷新一次才有数。
    sysinfo.get_sampler(top=3)
    print("[watchdog] 子应用崩溃自动重拉已启用（每 %.0f 秒巡检）" % _WATCHDOG_INTERVAL, flush=True)
    print(f"Workbench server on http://127.0.0.1:{PORT}")
    if HOST != "127.0.0.1":
        print(f"Mobile entry  on http://<本机IP>:{PORT}/m  （用户名+密码登录，账号在 设置 → 鉴权 管理）")
    app.run(host=HOST, port=PORT, debug=False, threaded=True)


if __name__ == "__main__":
    run()
