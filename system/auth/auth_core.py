# -*- coding: utf-8 -*-
"""
鉴权核心库：用户 / 会话 / 登录日志三张表 + 防爆破限流。

- 数据：data/auth/auth.db（sqlite3 标准库，无 ORM，风格同 system/todo）
- 密码：werkzeug.security 的 scrypt（盐内嵌在哈希串里，无需单独列）
- 会话：Cookie 里只放 32 字节随机 token，库里存 sha256 哈希 —— 库文件即使被
  拷走也还原不出可用会话；吊销 = 删行（按人 / 全部都能踢）
- 本模块被 server.py 的 before_request 网关和 auth_api 蓝图共同使用，
  所有操作都走短连接 + 写锁，单进程多线程下安全
"""
import os
import re
import io
import json
import time
import hmac
import base64
import struct
import hashlib
import secrets
import sqlite3
import datetime
import threading
import urllib.request
from urllib.parse import quote

from werkzeug.security import generate_password_hash, check_password_hash

BASE_DIR = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
AUTH_DIR = os.path.join(BASE_DIR, "data", "auth")
DB_PATH = os.path.join(AUTH_DIR, "auth.db")

SESSION_DAYS = 30                 # 会话有效期（滑动续期：用一次续 30 天）
SESSION_COOKIE = "wb_session"
DEVICE_DAYS = 365                 # 设备标识 Cookie：浏览器级长期身份，清 Cookie 才会变
DEVICE_COOKIE = "wb_device"

# 同类型设备的同时在线上限：电脑 1 台、手机 1 台、平板 1 台。
# 超出时踢掉最早登录的那条会话（而不是拒绝新登录）——丢设备时不会把自己锁在门外。
DEVICE_LIMITS = {"desktop": 1, "phone": 1, "tablet": 1}
# 管理员账号全系统只允许一个（其它账号一律普通用户）。
MAX_ADMINS = 1
TYPE_LABELS = {"desktop": "电脑", "phone": "手机", "tablet": "平板"}
USERNAME_RE = re.compile(r"^\S{2,32}$")     # 允许中文，只要不带空白；长度 2-32
PASSWORD_MIN = 6

# 写操作串行化：SQLite 写写冲突会抛 "database is locked"，这里量极小（个人工作台），
# 一把模块级锁换最简单的并发安全。
_LOCK = threading.RLock()
# 投递通知时绕开系统代理（127.0.0.1 走 Clash 一类代理会被劫持成 502）
_opener_noproxy = urllib.request.build_opener(urllib.request.ProxyHandler({}))


def _now():
    return datetime.datetime.now().isoformat(timespec="seconds")


def _connect():
    conn = sqlite3.connect(DB_PATH, timeout=8)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA busy_timeout=4000")
    return conn


def init_db():
    os.makedirs(AUTH_DIR, exist_ok=True)
    with _LOCK, _connect() as conn:
        conn.executescript("""
        CREATE TABLE IF NOT EXISTS users(
            id            INTEGER PRIMARY KEY AUTOINCREMENT,
            username      TEXT NOT NULL UNIQUE,
            pw_hash       TEXT NOT NULL,
            role          TEXT NOT NULL DEFAULT 'user',     -- admin | user
            enabled       INTEGER NOT NULL DEFAULT 1,
            note          TEXT NOT NULL DEFAULT '',
            created_at    TEXT NOT NULL,
            last_login_at TEXT NOT NULL DEFAULT '',
            last_login_ip TEXT NOT NULL DEFAULT '',
            totp_secret   TEXT NOT NULL DEFAULT '',           -- TOTP 密钥（base32），未开启时为空
            totp_enabled  INTEGER NOT NULL DEFAULT 0          -- 1 = 登录需动态验证码
        );
        CREATE TABLE IF NOT EXISTS sessions(
            token_hash   TEXT PRIMARY KEY,                  -- sha256(token) 的 hex
            sid          TEXT NOT NULL DEFAULT '',           -- 对外可见的会话 id（可精确踢单条）
            uid          INTEGER NOT NULL,
            created_at   TEXT NOT NULL,
            expires_at   REAL NOT NULL,                      -- epoch 秒，便于比较
            last_seen_at TEXT NOT NULL DEFAULT '',
            ip           TEXT NOT NULL DEFAULT '',
            ua           TEXT NOT NULL DEFAULT '',
            device_id    TEXT NOT NULL DEFAULT ''            -- 浏览器级设备标识（wb_device）
        );
        CREATE INDEX IF NOT EXISTS idx_sessions_uid ON sessions(uid);
        CREATE TABLE IF NOT EXISTS devices(
            uid           INTEGER NOT NULL,
            device_id     TEXT NOT NULL,
            name          TEXT NOT NULL DEFAULT '',          -- 管理员起的名字，空 = 用 auto_name
            auto_name     TEXT NOT NULL DEFAULT '',          -- 由 UA 自动识别，如 "Pixel 7 · Chrome"
            device_type   TEXT NOT NULL DEFAULT '',          -- desktop | phone | tablet
            os            TEXT NOT NULL DEFAULT '',
            browser       TEXT NOT NULL DEFAULT '',
            model         TEXT NOT NULL DEFAULT '',
            ua            TEXT NOT NULL DEFAULT '',
            first_seen_at TEXT NOT NULL,
            last_seen_at  TEXT NOT NULL,
            last_ip       TEXT NOT NULL DEFAULT '',
            PRIMARY KEY(uid, device_id)
        );
        CREATE TABLE IF NOT EXISTS login_log(
            id         INTEGER PRIMARY KEY AUTOINCREMENT,
            ts         TEXT NOT NULL,
            username   TEXT NOT NULL,
            ip         TEXT NOT NULL DEFAULT '',
            ok         INTEGER NOT NULL,
            reason     TEXT NOT NULL DEFAULT '',
            device_id  TEXT NOT NULL DEFAULT '',
            device     TEXT NOT NULL DEFAULT '',
            new_device INTEGER NOT NULL DEFAULT 0
        );
        """)
        # 老库升级：sessions 表早期没有 sid 列（只能按用户整批踢）。补列 + 用
        # token_hash 前缀回填，保证升级后既有的在线会话也能精确吊销。
        cols = {r["name"] for r in conn.execute("PRAGMA table_info(sessions)")}
        if "sid" not in cols:
            conn.execute("ALTER TABLE sessions ADD COLUMN sid TEXT NOT NULL DEFAULT ''")
            conn.execute("UPDATE sessions SET sid=substr(token_hash,1,12) WHERE sid=''")
        if "device_id" not in cols:
            conn.execute("ALTER TABLE sessions ADD COLUMN device_id TEXT NOT NULL DEFAULT ''")
        conn.execute("CREATE UNIQUE INDEX IF NOT EXISTS idx_sessions_sid ON sessions(sid)")
        # 登录日志同样兼容老库：设备识别是后加的能力，旧记录留空即可。
        log_cols = {r["name"] for r in conn.execute("PRAGMA table_info(login_log)")}
        for col, ddl in (("device_id", "TEXT NOT NULL DEFAULT ''"),
                         ("device", "TEXT NOT NULL DEFAULT ''"),
                         ("new_device", "INTEGER NOT NULL DEFAULT 0")):
            if col not in log_cols:
                conn.execute(f"ALTER TABLE login_log ADD COLUMN {col} {ddl}")
        # 两步验证是后加能力：老库没有这两列，补上即可（默认未开启，不影响登录）。
        user_cols = {r["name"] for r in conn.execute("PRAGMA table_info(users)")}
        for col, ddl in (("totp_secret", "TEXT NOT NULL DEFAULT ''"),
                         ("totp_enabled", "INTEGER NOT NULL DEFAULT 0")):
            if col not in user_cols:
                conn.execute(f"ALTER TABLE users ADD COLUMN {col} {ddl}")


# ---------------------------------------------------------------- 用户
def _safe_user(row):
    """对外输出的用户字段（绝不带 pw_hash）。"""
    return {"id": row["id"], "username": row["username"], "role": row["role"],
            "enabled": bool(row["enabled"]), "note": row["note"],
            "created_at": row["created_at"], "last_login_at": row["last_login_at"],
            "last_login_ip": row["last_login_ip"],
            "totp_enabled": bool(row["totp_enabled"])}


def has_users():
    with _connect() as conn:
        return conn.execute("SELECT 1 FROM users LIMIT 1").fetchone() is not None


def user_count():
    with _connect() as conn:
        return conn.execute("SELECT COUNT(*) c FROM users").fetchone()["c"]


def list_users():
    with _connect() as conn:
        rows = conn.execute("SELECT * FROM users ORDER BY id").fetchall()
        return [_safe_user(r) for r in rows]


def get_user(uid):
    with _connect() as conn:
        row = conn.execute("SELECT * FROM users WHERE id=?", (uid,)).fetchone()
        return _safe_user(row) if row else None


def create_user(username, password, role="user", note=""):
    """新建用户。用户名唯一（大小写不敏感）。返回 (用户dict, 错误信息)。"""
    username = (username or "").strip()
    if not USERNAME_RE.match(username):
        return None, "用户名需 2-32 个字符且不含空格"
    if not password or len(password) < PASSWORD_MIN:
        return None, f"密码至少 {PASSWORD_MIN} 位"
    if role not in ("admin", "user"):
        return None, "角色只能是 admin 或 user"
    pw_hash = generate_password_hash(password)          # 默认 scrypt，盐内嵌
    with _LOCK, _connect() as conn:
        dup = conn.execute("SELECT 1 FROM users WHERE lower(username)=lower(?)",
                           (username,)).fetchone()
        if dup:
            return None, "用户名已存在"
        if role == "admin" and _admin_count(conn) >= MAX_ADMINS:
            return None, "系统只允许一个管理员账号"
        cur = conn.execute(
            "INSERT INTO users(username, pw_hash, role, note, created_at)"
            " VALUES(?,?,?,?,?)", (username, pw_hash, role, (note or "")[:200], _now()))
        uid = cur.lastrowid
    return get_user(uid), None


def set_password(uid, new_password):
    """管理员重置密码：成功后吊销该用户全部会话（旧会话立即失效）。"""
    if not new_password or len(new_password) < PASSWORD_MIN:
        return f"密码至少 {PASSWORD_MIN} 位"
    with _LOCK, _connect() as conn:
        if not conn.execute("SELECT 1 FROM users WHERE id=?", (uid,)).fetchone():
            return "用户不存在"
        conn.execute("UPDATE users SET pw_hash=? WHERE id=?",
                     (generate_password_hash(new_password), uid))
        conn.execute("DELETE FROM sessions WHERE uid=?", (uid,))
    return None


def _enabled_admin_count(conn, exclude_uid=None):
    q = "SELECT COUNT(*) c FROM users WHERE role='admin' AND enabled=1"
    args = []
    if exclude_uid is not None:
        q += " AND id<>?"
        args.append(exclude_uid)
    return conn.execute(q, args).fetchone()["c"]


def _admin_count(conn, exclude_uid=None):
    """管理员账号总数（含停用的），用于「只有一个管理员」的硬约束。"""
    q = "SELECT COUNT(*) c FROM users WHERE role='admin'"
    args = []
    if exclude_uid is not None:
        q += " AND id<>?"
        args.append(exclude_uid)
    return conn.execute(q, args).fetchone()["c"]


def update_user(uid, enabled=None, role=None, note=None):
    """改启停 / 角色 / 备注。停用即踢该用户全部会话。

    最后一个启用的 admin 不允许停用或降级 —— 否则没人能进鉴权中心，
    整个工作台会被锁死在登录页（远端本来进不了管理接口）。
    """
    if role is not None and role not in ("admin", "user"):
        return "角色只能是 admin 或 user"
    with _LOCK, _connect() as conn:
        row = conn.execute("SELECT * FROM users WHERE id=?", (uid,)).fetchone()
        if not row:
            return "用户不存在"
        if enabled is not None and bool(enabled) != bool(row["enabled"]):
            if not enabled and row["role"] == "admin" and _enabled_admin_count(conn, exclude_uid=uid) == 0:
                return "不能停用最后一个启用的管理员"
            conn.execute("UPDATE users SET enabled=? WHERE id=?", (1 if enabled else 0, uid))
            if not enabled:
                conn.execute("DELETE FROM sessions WHERE uid=?", (uid,))
        if role is not None and role != row["role"]:
            if role == "admin" and _admin_count(conn, exclude_uid=uid) >= MAX_ADMINS:
                return "系统只允许一个管理员账号"
            if (row["role"] == "admin" and role != "admin"
                    and row["enabled"] and _enabled_admin_count(conn, exclude_uid=uid) == 0):
                return "不能降级最后一个启用的管理员"
            conn.execute("UPDATE users SET role=? WHERE id=?", (role, uid))
        if note is not None:
            conn.execute("UPDATE users SET note=? WHERE id=?", ((note or "")[:200], uid))
    return None


def delete_user(uid):
    with _LOCK, _connect() as conn:
        row = conn.execute("SELECT * FROM users WHERE id=?", (uid,)).fetchone()
        if not row:
            return "用户不存在"
        if row["role"] == "admin" and row["enabled"] and _enabled_admin_count(conn, exclude_uid=uid) == 0:
            return "不能删除最后一个启用的管理员"
        conn.execute("DELETE FROM users WHERE id=?", (uid,))
        conn.execute("DELETE FROM sessions WHERE uid=?", (uid,))
    return None


# ---------------------------------------------------------------- 两步验证（TOTP）
# 纯标准库实现 RFC 6238（HMAC-SHA1 / 30s / 6 位），不引第三方依赖：
# 认证器 App（Google Authenticator、Microsoft Authenticator、1Password 等）都支持。
# 密钥只在「已开启」后落库保存，接口从不明文回传已启用的密钥；关闭/重置即清零。
TOTP_STEP = 30
TOTP_DIGITS = 6
TOTP_WINDOW = 1                 # 允许前后各 1 个时间窗（应对手机时钟漂移）
TOTP_ISSUER = "个人工作台"


def new_totp_secret():
    """20 字节随机密钥，base32（无填充），与认证器 App 的 secret 格式一致。"""
    return base64.b32encode(secrets.token_bytes(20)).decode("ascii").rstrip("=")


def _totp_code(secret, ts):
    pad = "=" * ((8 - len(secret) % 8) % 8)
    key = base64.b32decode(secret.upper() + pad)
    digest = hmac.new(key, struct.pack(">Q", int(ts) // TOTP_STEP), hashlib.sha1).digest()
    off = digest[-1] & 0x0F
    num = (struct.unpack(">I", digest[off:off + 4])[0] & 0x7FFFFFFF) % (10 ** TOTP_DIGITS)
    return str(num).zfill(TOTP_DIGITS)


def totp_now(secret, ts=None):
    """当前时间对应的动态码（前端展示用/测试用）。"""
    return _totp_code(secret, time.time() if ts is None else ts)


def totp_verify(secret, code, window=TOTP_WINDOW):
    """校验动态码：前后 window 个时间窗内任一匹配即通过。"""
    code = re.sub(r"\s+", "", str(code or ""))
    if not secret or len(code) != TOTP_DIGITS or not code.isdigit():
        return False
    now = time.time()
    for delta in range(-window, window + 1):
        if hmac.compare_digest(_totp_code(secret, now + delta * TOTP_STEP), code):
            return True
    return False


def totp_uri(secret, username):
    """otpauth:// 链接：认证器 App 扫码或手动录入都能用。"""
    label = quote(f"{TOTP_ISSUER}:{username}", safe="")
    return ("otpauth://totp/%s?secret=%s&issuer=%s&algorithm=SHA1&digits=%d&period=%d"
            % (label, secret, quote(TOTP_ISSUER, safe=""), TOTP_DIGITS, TOTP_STEP))


def totp_qr_svg(uri):
    """服务端渲染二维码 SVG（qrcode 已装；缺失时返回空串，前端仍可手动录入密钥）。"""
    try:
        import qrcode
        import qrcode.image.svg
        img = qrcode.make(uri, image_factory=qrcode.image.svg.SvgPathImage,
                          box_size=8, border=2)
        buf = io.BytesIO()
        img.save(buf)
        return buf.getvalue().decode("utf-8")
    except Exception:                 # noqa: BLE001 —— 二维码只是展示辅助，失败不影响开启
        return ""


def _group_secret(secret):
    """密钥按 4 位分组，方便手动录入。"""
    s = secret or ""
    return " ".join(s[i:i + 4] for i in range(0, len(s), 4))


def _totp_payload(secret, username):
    uri = totp_uri(secret, username)
    return {"secret": secret, "secret_grouped": _group_secret(secret),
            "uri": uri, "svg": totp_qr_svg(uri)}


def totp_state(uid):
    """两步验证状态。已启用后不再回传密钥（只在前端「待验证」阶段展示）。"""
    with _connect() as conn:
        row = conn.execute("SELECT username, totp_secret, totp_enabled FROM users WHERE id=?",
                           (uid,)).fetchone()
    if not row:
        return None
    enabled = bool(row["totp_enabled"])
    secret = "" if enabled else (row["totp_secret"] or "")
    out = {"enabled": enabled, "pending": bool(secret)}
    if secret:
        out.update(_totp_payload(secret, row["username"]))
    return out


def totp_setup(uid):
    """生成待验证密钥（调用方须先校验当前密码）。返回 (payload, 错误)。"""
    with _LOCK, _connect() as conn:
        row = conn.execute("SELECT username, totp_enabled FROM users WHERE id=?",
                           (uid,)).fetchone()
        if not row:
            return None, "用户不存在"
        if row["totp_enabled"]:
            return None, "两步验证已开启，如需更换请先关闭"
        secret = new_totp_secret()
        conn.execute("UPDATE users SET totp_secret=?, totp_enabled=0 WHERE id=?", (secret, uid))
        username = row["username"]
    return _totp_payload(secret, username), None


def totp_enable(uid, code):
    """校验待验证密钥的动态码，通过后正式开启。返回错误信息或 None。"""
    with _connect() as conn:
        row = conn.execute("SELECT totp_secret, totp_enabled FROM users WHERE id=?",
                           (uid,)).fetchone()
    if not row:
        return "用户不存在"
    if row["totp_enabled"]:
        return "两步验证已开启"
    secret = row["totp_secret"] or ""
    if not secret:
        return "请先点击「开启两步验证」获取密钥"
    if not totp_verify(secret, code):
        return "验证码不正确（请确认手机时间已自动同步）"
    with _LOCK, _connect() as conn:
        conn.execute("UPDATE users SET totp_enabled=1 WHERE id=?", (uid,))
    return None


def totp_disable(uid):
    """关闭两步验证并清空密钥（管理员重置也走这里）。"""
    with _LOCK, _connect() as conn:
        if not conn.execute("SELECT 1 FROM users WHERE id=?", (uid,)).fetchone():
            return "用户不存在"
        conn.execute("UPDATE users SET totp_secret='', totp_enabled=0 WHERE id=?", (uid,))
    return None


def totp_verify_secret(uid, code):
    """校验某用户当前的动态码（自助关闭两步验证时用）。"""
    with _connect() as conn:
        row = conn.execute("SELECT totp_secret FROM users WHERE id=?", (uid,)).fetchone()
    if not row or not row["totp_secret"]:
        return False
    return totp_verify(row["totp_secret"], code)


def verify_password(uid, password):
    """敏感操作（开启/关闭两步验证）前的二次确认：只验密码，不签发会话。"""
    with _connect() as conn:
        row = conn.execute("SELECT pw_hash FROM users WHERE id=?", (uid,)).fetchone()
    if not row:
        return False
    return check_password_hash(row["pw_hash"], password or "")


# ---------------------------------------------------------------- 设备识别
# 思路：登录成功时浏览器拿一个长期 Cookie（wb_device），同一浏览器重复登录
# 都映射到同一个 device_id；再用 UA 解析出机型/系统/浏览器，作为自动设备名。
# 设备记录按 (uid, device_id) 存 —— 同一台电脑登两个账号，各算各的设备。
_BROWSER_KEYS = (
    ("micromessenger", "微信"), ("lark/", "飞书"), ("feishu", "飞书"),
    ("dingtalk", "钉钉"), ("alipayclient", "支付宝"),
    ("qqbrowser", "QQ浏览器"), ("mqqbrowser", "QQ浏览器"),
    ("edg/", "Edge"), ("opr/", "Opera"), ("firefox", "Firefox"),
    ("chrome", "Chrome"), ("safari", "Safari"),
)
_ANDROID_MODEL_RE = re.compile(r"Android\s+[\d.]+\s*;\s*([^;()]+)", re.I)
_UA_NOISE = {"mobile", "tablet", "wv", "k", "linux", "android", "u", "build"}


def new_device_id():
    return secrets.token_hex(16)       # 32 位十六进制，足够当长期设备标识


def parse_ua(ua):
    """把 UA 拆成设备类型 / 系统 / 浏览器 / 机型，并给出可读的自动设备名。

    只做常见客户端的启发式识别（手机、平板、桌面、微信/飞书/钉钉等），
    不做指纹（IP、Canvas 等），避免误伤正常的多网络使用。
    """
    s = ua or ""
    low = s.lower()
    model = ""
    m = _ANDROID_MODEL_RE.search(s)
    if m:
        cand = re.split(r"\s+Build/", m.group(1), maxsplit=1, flags=re.I)[0].strip()
        if cand and cand.lower() not in _UA_NOISE:
            model = cand[:32]
    if not model:
        if "iphone" in low:
            model = "iPhone"
        elif "ipad" in low:
            model = "iPad"
        elif "ipod" in low:
            model = "iPod"
        elif "windows" in low:
            model = "Windows PC"
        elif "macintosh" in low or "mac os x" in low:
            model = "Mac"
        elif "linux" in low:
            model = "Linux"
        elif "android" in low:
            model = "Android"
        elif "cfnetwork" in low or "darwin" in low:
            model = "iOS 设备"

    # 原生 App（URLSession/OkHttp）不会带 iPhone 字样，只留 CFNetwork + Darwin，
    # 识别不出来就会把手机算成「电脑」，撞掉电脑的在线名额。
    native_apple = (("cfnetwork" in low or "darwin" in low)
                    and "macintosh" not in low and "mac os x" not in low)

    if "ipad" in low or "tablet" in low or ("android" in low and "mobile" not in low):
        dtype = "tablet"
    elif any(k in low for k in ("iphone", "ipod", "android", "mobile", "phone")):
        dtype = "phone"
    elif native_apple:
        dtype = "phone"
    else:
        dtype = "desktop"

    if "harmonyos" in low or "hongmeng" in low:
        osname = "HarmonyOS"
    elif "ipad" in low:
        osname = "iPadOS"
    elif "iphone" in low or "ipod" in low:
        osname = "iOS"
    elif native_apple:
        osname = "iOS"
    elif "android" in low:
        osname = "Android"
    elif "windows" in low:
        osname = "Windows"
    elif "macintosh" in low or "mac os x" in low:
        osname = "macOS"
    elif "linux" in low:
        osname = "Linux"
    else:
        osname = ""

    # 脚本 / 命令行客户端（截图工具、探测脚本、curl 等）不是浏览器，单独归类，
    # 否则会以「未知设备 · 电脑」混进在线会话，还白占一个电脑名额。
    if not s or ("mozilla" not in low and not native_apple
                 and not any(k in low for k in ("iphone", "ipad", "ipod", "android"))):
        return {"type": "tool", "os": "", "browser": "",
                "model": "", "label": "自动化工具"}

    browser = next((name for key, name in _BROWSER_KEYS if key in low), "")
    label = " · ".join(x for x in (model or osname, browser) if x) or "未知设备"
    return {"type": dtype, "os": osname, "browser": browser,
            "model": model, "label": label}


def _device_dict(row):
    return {
        "uid": row["uid"], "device_id": row["device_id"],
        "name": row["name"] or row["auto_name"],       # 展示用
        "custom_name": row["name"], "auto_name": row["auto_name"],
        "type": row["device_type"], "os": row["os"], "browser": row["browser"],
        "model": row["model"],
        "ua": (row["ua"] or "")[:80] + ("…" if len(row["ua"] or "") > 80 else ""),
        "first_seen_at": row["first_seen_at"], "last_seen_at": row["last_seen_at"],
        "last_ip": row["last_ip"],
    }


def touch_device(uid, device_id, ua="", ip=""):
    """登录成功时登记设备。返回 (设备dict, 是否首次识别)。

    device_id 为空（老浏览器没带 Cookie）时不做设备识别，返回 (None, False)。
    """
    device_id = (device_id or "").strip()[:64]
    if not device_id:
        return None, False
    info = parse_ua(ua)
    now = _now()
    with _LOCK, _connect() as conn:
        row = conn.execute("SELECT * FROM devices WHERE uid=? AND device_id=?",
                           (uid, device_id)).fetchone()
        is_new = row is None
        if is_new:
            conn.execute(
                "INSERT INTO devices(uid, device_id, name, auto_name, device_type, os,"
                " browser, model, ua, first_seen_at, last_seen_at, last_ip)"
                " VALUES(?,?,?,?,?,?,?,?,?,?,?,?)",
                (uid, device_id, "", info["label"], info["type"], info["os"],
                 info["browser"], info["model"], (ua or "")[:200], now, now, (ip or "")[:64]))
        else:
            # 自定义名不会被 UA 变化覆盖，只刷新自动识别字段
            conn.execute(
                "UPDATE devices SET auto_name=?, device_type=?, os=?, browser=?, model=?,"
                " ua=?, last_seen_at=?, last_ip=? WHERE uid=? AND device_id=?",
                (info["label"], info["type"], info["os"], info["browser"], info["model"],
                 (ua or "")[:200], now, (ip or "")[:64], uid, device_id))
        row = conn.execute("SELECT * FROM devices WHERE uid=? AND device_id=?",
                           (uid, device_id)).fetchone()
        return _device_dict(row), is_new


def list_devices():
    """全部已识别设备（带用户名、会话数、在线状态），按最近使用排序。"""
    now = time.time()
    with _connect() as conn:
        rows = conn.execute(
            "SELECT d.*, u.username,"
            " (SELECT COUNT(*) FROM sessions s WHERE s.uid=d.uid AND s.device_id=d.device_id"
            "  AND s.expires_at>=?) sessions"
            " FROM devices d JOIN users u ON u.id=d.uid"
            " ORDER BY d.last_seen_at DESC", (now,)).fetchall()
        # 在线 = 该设备上有「最近 3 分钟发过请求」的会话
        live = conn.execute("SELECT sid, device_id FROM sessions WHERE expires_at>=?",
                            (now,)).fetchall()
        online_ids = {r["device_id"] for r in live if _is_online(r["sid"])}
        out = []
        for r in rows:
            item = _device_dict(r)
            item["username"] = r["username"]
            item["sessions"] = r["sessions"]
            item["online"] = r["device_id"] in online_ids
            item["type_label"] = TYPE_LABELS.get(r["device_type"], "电脑")
            out.append(item)
        return out


def device_usage(items=None):
    """各类型当前在线数与上限，供鉴权中心展示「电脑 1/1 · 手机 1/1」。

    按在线会话统计（而不是设备表）：老会话没有设备记录也能算进去。
    """
    rows = active_sessions() if items is None else items
    used = {k: 0 for k in DEVICE_LIMITS}
    for d in rows:
        kind = d.get("device_type") or d.get("type")
        if d.get("online") and kind in used:
            used[kind] += 1
    return {"limits": dict(DEVICE_LIMITS), "online": used,
            "labels": {k: TYPE_LABELS[k] for k in DEVICE_LIMITS}}


def rename_device(uid, device_id, name):
    """给设备起名（最多 40 字）；传空串恢复自动识别名。"""
    name = (name or "").strip()[:40]
    with _LOCK, _connect() as conn:
        cur = conn.execute("UPDATE devices SET name=? WHERE uid=? AND device_id=?",
                           (name, uid, device_id))
        if cur.rowcount == 0:
            return "设备不存在或已被移除"
    return None


def remove_device(uid, device_id):
    """移除设备记录并吊销该设备上的全部会话，返回吊销的会话数。"""
    with _LOCK, _connect() as conn:
        n = conn.execute("SELECT COUNT(*) c FROM sessions WHERE uid=? AND device_id=?",
                         (uid, device_id)).fetchone()["c"]
        conn.execute("DELETE FROM sessions WHERE uid=? AND device_id=?", (uid, device_id))
        conn.execute("DELETE FROM devices WHERE uid=? AND device_id=?", (uid, device_id))
    return n


# ---------------------------------------------------------------- 登录设备策略
# 电脑：只允许本机（本机网卡地址 / 回环直连）登录，且同时在线 1 台。
# 手机：只允许 iPhone，且同时在线 1 台。外网网页登录本来就要在电脑端看
#       6 位确认码，等于人工核对过设备，因此不按 Cookie 设备 ID 做白名单
#       （微信内置浏览器、Safari、App 各自独立 Cookie，同一个手机也会变新 ID）。
_APPLE_PHONE_KEYS = ("iphone", "ipod")


def _is_apple_phone(ua):
    low = (ua or "").lower()
    if any(k in low for k in _APPLE_PHONE_KEYS):
        return True
    # 原生 App（URLSession / CFNetwork）不带 iPhone 字样，同样算 iPhone
    return (("cfnetwork" in low or "darwin" in low)
            and "macintosh" not in low and "mac os x" not in low)


def check_login_device(ua, local=False):
    """校验本次登录的设备是否符合策略，返回错误信息（None = 放行）。

    - 电脑端只允许本机直连；手机端只允许 iPhone。
    """
    info = parse_ua(ua)
    if info["type"] == "desktop" and not local:
        return "电脑端只允许在本机登录"
    if info["type"] == "phone" and not _is_apple_phone(ua):
        return "手机端只允许 iPhone 登录"
    return None


# ---------------------------------------------------------------- 登录（验证 + 限流 + 记账）
# 未知用户名也做一次真实哈希比对（用模块导入时算好的一条假哈希），
# 让"用户不存在"和"密码错误"耗时一致，避免靠响应时间枚举用户名。
_DUMMY_HASH = generate_password_hash(secrets.token_hex(8))

_FAIL_WINDOW = 600        # 10 分钟窗口
_FAIL_MAX = 5             # 窗口内失败次数上限
_LOCK_SECS = 600          # 触发后锁定时长
_fails = {"ip": {}, "user": {}}       # key -> [失败时间戳...]（内存态，重启即清零）


def _prune(lst, now):
    return [t for t in lst if now - t < _FAIL_WINDOW]


def _lock_remaining(kind, key):
    """该 key（IP 或用户名）当前是否处于锁定期，返回剩余秒数（0 = 未锁）。"""
    now = time.time()
    with _LOCK:
        lst = _prune(_fails[kind].get(key, []), now)
        _fails[kind][key] = lst
        if len(lst) >= _FAIL_MAX:
            return max(0, int(lst[-1] + _LOCK_SECS - now))
    return 0


def _record_fail(kind, key):
    with _LOCK:
        now = time.time()
        lst = _prune(_fails[kind].get(key, []), now)
        lst.append(now)
        _fails[kind][key] = lst


def _clear_fails(ip, username):
    with _LOCK:
        _fails["ip"].pop(ip, None)
        _fails["user"].pop(username, None)


def log_login(username, ip, ok, reason="", device_id="", device="", new_device=False):
    try:
        with _LOCK, _connect() as conn:
            # 只留最近 2000 条，登录日志不值得无限增长
            conn.execute("DELETE FROM login_log WHERE id<="
                         " (SELECT COALESCE(MAX(id),0) FROM login_log) - 2000")
            conn.execute("INSERT INTO login_log(ts, username, ip, ok, reason, device_id,"
                         " device, new_device) VALUES(?,?,?,?,?,?,?,?)",
                         (_now(), username[:64], ip or "", 1 if ok else 0, reason[:120],
                          (device_id or "")[:64], (device or "")[:80], 1 if new_device else 0))
    except Exception:
        pass                        # 记账失败不影响登录本身


def login_log(limit=100, ok=None):
    """登录记录。ok=None 全部；True 只看成功；False 只看失败。"""
    sql = "SELECT ts, username, ip, ok, reason, device_id, device, new_device FROM login_log"
    args = []
    if ok is not None:
        sql += " WHERE ok=?"
        args.append(1 if ok else 0)
    sql += " ORDER BY id DESC LIMIT ?"
    args.append(min(int(limit), 500))
    with _connect() as conn:
        rows = conn.execute(sql, args).fetchall()
        return [{"ts": r["ts"], "username": r["username"], "ip": r["ip"],
                 "ok": bool(r["ok"]), "reason": r["reason"],
                 "device_id": r["device_id"], "device": r["device"],
                 "new_device": bool(r["new_device"])} for r in rows]


def _notify_new_device(username, device, fallback, ip, ua):
    """新设备登录 → 通知中枢（后台线程，失败静默，绝不影响登录）。"""
    name = (device or {}).get("name") or fallback or "未知设备"
    body = "%s 在新设备上登录：%s（IP %s）" % (username, name, ip or "-")
    payload = {
        "app": "auth",
        "event": "auth.new_device",
        "level": "warn",
        "template": "generic",
        "title": "新设备登录 · %s" % username,
        "dedup_key": "auth:newdev:%s:%s:%s" % (
            username, (device or {}).get("device_id") or fallback,
            datetime.date.today().isoformat()),
        "data": {"body": body, "title": "新设备登录 · %s" % username, "level": "warn"},
    }

    def _run():
        try:
            data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
            req = urllib.request.Request(
                "http://127.0.0.1:58990/api/notify/event", data=data, method="POST",
                headers={"Content-Type": "application/json; charset=utf-8"})
            with _opener_noproxy.open(req, timeout=5):
                pass
        except Exception:                                        # noqa: BLE001
            pass

    threading.Thread(target=_run, name="auth-newdev-notify", daemon=True).start()


def verify_login(username, password, ip="", device_id="", ua="", otp="", local=False):
    """完整登录校验：限流 → 取用户 → 验密码 →（已开启时）验动态码 → 设备策略 → 识别设备 → 记账。

    返回 (用户dict或None, 错误信息, 重试等待秒数, 设备meta)。
    meta 含 {device_id, device, new_device}，登录接口据此下发设备 Cookie。
    已开启两步验证但没带验证码时，meta.needs_otp=True：前端据此显示验证码输入框，
    此时**不算失败**（否则输错密码的人随手刷新就会把自己锁住）。
    local 表示请求是否真的来自本机。
    """
    username = (username or "").strip()
    ukey = username.lower()
    dev_label = parse_ua(ua)["label"]
    wait = max(_lock_remaining("ip", ip or "-"), _lock_remaining("user", ukey))
    if wait > 0:
        log_login(username, ip, False, f"锁定中，还需等 {wait}s",
                  device_id=device_id, device=dev_label)
        return None, f"尝试过于频繁，请 {wait // 60 + 1} 分钟后再试", wait, {}

    with _connect() as conn:
        row = conn.execute("SELECT * FROM users WHERE lower(username)=?", (ukey,)).fetchone()
    if row is None:
        check_password_hash(_DUMMY_HASH, password or "")    # 恒定耗时，防时序探测
        _record_fail("ip", ip or "-")
        _record_fail("user", ukey)
        log_login(username, ip, False, "用户不存在", device_id=device_id, device=dev_label)
        return None, "用户名或密码不正确", 0, {}
    if not row["enabled"]:
        log_login(username, ip, False, "已停用", device_id=device_id, device=dev_label)
        return None, "该账号已被停用", 0, {}
    if not check_password_hash(row["pw_hash"], password or ""):
        _record_fail("ip", ip or "-")
        _record_fail("user", ukey)
        log_login(username, ip, False, "密码错误", device_id=device_id, device=dev_label)
        return None, "用户名或密码不正确", 0, {}
    # 密码已对：已开启两步验证的用户先要动态码，再算这次登录成功
    if row["totp_enabled"]:
        otp = re.sub(r"\s+", "", str(otp or ""))
        if not otp:
            return None, "请输入认证器中的 6 位动态验证码", 0, {
                "needs_otp": True, "device": dev_label}
        if not totp_verify(row["totp_secret"], otp):
            _record_fail("ip", ip or "-")
            _record_fail("user", ukey)
            log_login(username, ip, False, "动态验证码错误",
                      device_id=device_id, device=dev_label)
            return None, "动态验证码不正确", 0, {"needs_otp": True, "device": dev_label}

    # 设备策略：电脑仅限本机、手机仅限 iPhone（不通过则不计入失败锁定）
    why = check_login_device(ua, local=local)
    if why:
        log_login(username, ip, False, why, device_id=device_id, device=dev_label)
        return None, why, 0, {}

    _clear_fails(ip or "-", ukey)
    device, is_new = touch_device(row["id"], device_id, ua, ip)
    with _LOCK, _connect() as conn:
        conn.execute("UPDATE users SET last_login_at=?, last_login_ip=? WHERE id=?",
                     (_now(), ip or "", row["id"]))
    log_login(username, ip, True, "",
              device_id=device_id, device=(device["name"] if device else dev_label),
              new_device=is_new)
    if is_new:
        _notify_new_device(username, device, dev_label, ip, ua)
    return _safe_user(row), None, 0, {
        "device_id": (device_id or "")[:64],
        "device": device,
        "new_device": is_new,
    }


def change_password(uid, old_password, new_password):
    """自助改密（需验旧密码）。成功后吊销本人会话，让所有设备重新登录。"""
    if not new_password or len(new_password) < PASSWORD_MIN:
        return f"新密码至少 {PASSWORD_MIN} 位", False
    with _LOCK, _connect() as conn:
        row = conn.execute("SELECT * FROM users WHERE id=?", (uid,)).fetchone()
        if not row:
            return "用户不存在", False
        if not check_password_hash(row["pw_hash"], old_password or ""):
            return "旧密码不正确", False
        conn.execute("UPDATE users SET pw_hash=? WHERE id=?",
                     (generate_password_hash(new_password), uid))
        conn.execute("DELETE FROM sessions WHERE uid=?", (uid,))
    return None, True


# ---------------------------------------------------------------- 会话
# 在线判定：会话有效期内最近 3 分钟有过请求即视为在线。只记内存（重启清零），
# 不落库 —— 会话表的 last_seen_at 一天才续一次，用它判断在线会全是假的。
_ACTIVE_WINDOW = 180
_activity = {}                    # sid -> 最近一次请求的 epoch 秒
_activity_lock = threading.Lock()


# ------------------------------------------------------------ 外网登录确认码
# 密码校验通过后**先不发会话**：生成一个 6 位确认码，展示在电脑端
# 「设置 → 鉴权 → 登录确认」里，手机上输入该码才真正签发会话。
# 目的：即使密码泄露，没有电脑端屏幕上那个码也进不来。
PENDING_TTL = 120                 # 确认码有效期（秒）
PENDING_MAX_TRY = 5               # 单条确认码最多试错次数
_pending = {}                     # cid -> {uid, username, code, ip, ua, device_id, ...}
_pending_lock = threading.Lock()


def _clean_pending():
    now = time.time()
    with _pending_lock:
        for cid, p in list(_pending.items()):
            if p["expires"] < now or p["tries"] >= PENDING_MAX_TRY:
                _pending.pop(cid, None)


def create_pending(uid, username, ip="", ua="", device_id="", device=None):
    """密码通过后登记一次待确认登录，返回 cid（确认码只在电脑端展示）。"""
    _clean_pending()
    cid = secrets.token_hex(8)
    code = "%06d" % secrets.randbelow(1000000)
    now = time.time()
    with _pending_lock:
        _pending[cid] = {
            "cid": cid, "uid": uid, "username": username, "code": code,
            "ip": ip or "-", "ua": ua or "", "device_id": device_id or "",
            "device": device or {}, "tries": 0,
            "created": now, "expires": now + PENDING_TTL,
        }
    return cid


def list_pending():
    """给鉴权中心看的待确认列表（含确认码）。按时间倒序，附剩余秒数。"""
    _clean_pending()
    now = time.time()
    with _pending_lock:
        items = []
        for p in _pending.values():
            item = {k: v for k, v in p.items() if k != "ua"}
            item["ttl"] = max(0, int(p["expires"] - now))
            items.append(item)
    items.sort(key=lambda x: x["created"], reverse=True)
    return items


def take_pending(cid, code):
    """校验手机提交的确认码。成功返回 (pending, None)，失败 (None, 原因)。"""
    _clean_pending()
    with _pending_lock:
        p = _pending.get(cid)
        if not p:
            return None, "确认码已失效，请重新登录"
        p["tries"] += 1
        if p["tries"] > PENDING_MAX_TRY:
            _pending.pop(cid, None)
            return None, "尝试次数过多，请重新登录"
        if not hmac.compare_digest(p.get("code", ""), (code or "").strip()):
            return None, "确认码不正确"
        _pending.pop(cid, None)
        return dict(p), None


def cancel_pending(cid):
    with _pending_lock:
        _pending.pop(cid, None)


# ------------------------------------------------------------ 原生 App 身份
# 手机网页登录要确认码，原生 App 不要 —— 但 UA 可以随便伪造，不能作为凭据。
# App 请求必须带 X-WB-Key（与服务端这份密钥一致），密钥只在首次生成时落盘，
# 不进仓库（data/auth 已被忽略）。
APP_KEY_FILE = os.path.join(AUTH_DIR, "app_key.txt")
_app_key = ""
_app_key_lock = threading.Lock()


def app_key():
    """读取（首次自动生成）App 与服务端共享的请求密钥。"""
    global _app_key
    with _app_key_lock:
        if _app_key:
            return _app_key
        try:
            with open(APP_KEY_FILE, "r", encoding="utf-8") as f:
                key = f.read().strip()
            if len(key) >= 32:
                _app_key = key
                return key
        except OSError:
            pass
        os.makedirs(AUTH_DIR, exist_ok=True)
        key = secrets.token_hex(24)
        with open(APP_KEY_FILE, "w", encoding="utf-8") as f:
            f.write(key)
        _app_key = key
        return key




def _mark_active(sid):
    if not sid:
        return
    now = time.time()
    with _activity_lock:
        _activity[sid] = now
        if len(_activity) > 512:          # 兜底：清掉早该过期的记录，别无限涨
            for key in [k for k, v in _activity.items() if now - v > _ACTIVE_WINDOW * 4]:
                _activity.pop(key, None)


def _is_online(sid):
    if not sid:
        return False
    with _activity_lock:
        ts = _activity.get(sid)
    return bool(ts and time.time() - ts <= _ACTIVE_WINDOW)


def _hash(token):
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def issue_session(uid, ip="", ua="", device_id=""):
    """签发会话，返回原始 token（只出现在 Cookie 里，库里存哈希）。

    sid 是对外可见的会话标识（鉴权中心列表 / 精确踢单条），与 token 无关，
    泄露它也伪造不出 Cookie。device_id 指向 devices 表，用于「按设备」管理。
    """
    token = secrets.token_urlsafe(32)
    sid = secrets.token_hex(6)          # 12 位十六进制，重复概率可忽略
    now = time.time()
    with _LOCK, _connect() as conn:
        conn.execute("DELETE FROM sessions WHERE expires_at < ?", (now,))   # 顺手清过期
        conn.execute("INSERT INTO sessions(token_hash, sid, uid, created_at, expires_at,"
                     " last_seen_at, ip, ua, device_id) VALUES(?,?,?,?,?,?,?,?,?)",
                     (_hash(token), sid, uid, _now(), now + SESSION_DAYS * 86400, _now(),
                      (ip or "")[:64], (ua or "")[:200], (device_id or "")[:64]))
    return token


def enforce_device_limits(keep_token=""):
    """同类型在线会话超过上限时，吊销最早登录的那些（单端登录，全系统口径）。

    电脑 / 手机各只保留 1 台，不区分账号 —— 与鉴权中心「设备上限」展示的一致。
    返回被踢下线的设备名列表，登录响应据此提示「已在另一台电脑下线」。
    keep_token 是刚签发的会话，永远不会被自己踢掉。
    """
    keep_hash = _hash(keep_token) if keep_token else ""
    now = time.time()
    kicked = []
    with _LOCK, _connect() as conn:
        rows = conn.execute(
            "SELECT s.token_hash, s.sid, s.created_at, s.device_id, s.ua,"
            " d.name d_name, d.auto_name d_auto, d.device_type d_type"
            " FROM sessions s LEFT JOIN devices d ON d.uid=s.uid AND d.device_id=s.device_id"
            " WHERE s.expires_at>=? ORDER BY s.created_at", (now,)).fetchall()
        buckets = {}
        for r in rows:
            dtype = r["d_type"] or parse_ua(r["ua"])["type"]
            buckets.setdefault(dtype, []).append(r)
        for dtype, items in buckets.items():
            limit = DEVICE_LIMITS.get(dtype)
            if not limit or len(items) <= limit:
                continue
            # 最早登录的先踢；新会话排在最后，天然保留
            for r in items[:len(items) - limit]:
                if keep_hash and r["token_hash"] == keep_hash:
                    continue
                conn.execute("DELETE FROM sessions WHERE token_hash=?", (r["token_hash"],))
                kicked.append(r["d_name"] or r["d_auto"] or parse_ua(r["ua"])["label"])
    return kicked


def session_sid(token):
    """Cookie 里的 token → 当前会话 sid（用于标记「本机」、禁止踢自己）。"""
    if not token:
        return ""
    with _connect() as conn:
        row = conn.execute("SELECT sid FROM sessions WHERE token_hash=?",
                           (_hash(token),)).fetchone()
    return row["sid"] if row else ""


def session_device(token):
    """Cookie 里的 token → 当前会话的 device_id（前端标记「本设备」）。"""
    if not token:
        return ""
    with _connect() as conn:
        row = conn.execute("SELECT device_id FROM sessions WHERE token_hash=?",
                           (_hash(token),)).fetchone()
    return row["device_id"] if row else ""


def revoke_session_sid(sid):
    """按 sid 精确吊销一条会话，返回是否真的删掉了。"""
    if not sid:
        return False
    with _LOCK, _connect() as conn:
        cur = conn.execute("DELETE FROM sessions WHERE sid=?", (sid,))
        return cur.rowcount > 0


def check_session(token):
    """校验会话。有效则返回用户 dict（并滑动续期），否则 None。

    续期策略：距上次使用超过 1 天才写库，避免每个请求都更新一行。
    """
    if not token:
        return None
    now = time.time()
    try:
        with _connect() as conn:
            row = conn.execute(
                "SELECT s.sid sid, s.expires_at expires_at, s.last_seen_at last_seen_at, u.*"
                " FROM sessions s JOIN users u ON u.id = s.uid"
                " WHERE s.token_hash=?", (_hash(token),)).fetchone()
            if row is None or row["expires_at"] < now or not row["enabled"]:
                return None
            _mark_active(row["sid"])          # 在线状态：内存里记一笔，不写库
            if _needs_refresh(row["last_seen_at"], now):
                with _LOCK:
                    conn.execute("UPDATE sessions SET expires_at=?, last_seen_at=?"
                                 " WHERE token_hash=?",
                                 (now + SESSION_DAYS * 86400, _now(), _hash(token)))
            return _safe_user(row)
    except Exception:
        return None


def _needs_refresh(last_seen_at, now):
    try:
        seen = datetime.datetime.fromisoformat(last_seen_at).timestamp()
    except (ValueError, TypeError):
        return True
    return now - seen > 86400          # 一天没用过才续期写库


def revoke_session(token):
    if not token:
        return
    with _LOCK, _connect() as conn:
        conn.execute("DELETE FROM sessions WHERE token_hash=?", (_hash(token),))


def revoke_user_sessions(uid):
    with _LOCK, _connect() as conn:
        conn.execute("DELETE FROM sessions WHERE uid=?", (uid,))


def revoke_all_sessions():
    with _LOCK, _connect() as conn:
        n = conn.execute("SELECT COUNT(*) c FROM sessions").fetchone()["c"]
        conn.execute("DELETE FROM sessions")
    return n


def active_sessions(online_only=False):
    """在线会话清单（带用户名），供鉴权中心展示与精确吊销。

    sid 是独立随机值，可以安全地给前端当「这条会话」的句柄；token 哈希
    只给前 8 位当辅助指纹，既够分辨设备又不至于把会话凭据暴露出去。

    online_only=True 只保留最近 3 分钟有请求的会话 —— 鉴权中心的「在线会话」
    要用这个口径，否则 30 天有效期内所有历史登录（含工具脚本临时签发）都会
    堆在列表里。
    """
    now = time.time()
    with _connect() as conn:
        rows = conn.execute(
            "SELECT s.token_hash, s.sid, s.uid, s.device_id, s.created_at, s.last_seen_at,"
            " s.ip, s.ua, u.username,"
            " d.name d_name, d.auto_name d_auto, d.device_type d_type,"
            " d.os d_os, d.browser d_browser, d.model d_model"
            " FROM sessions s JOIN users u ON u.id = s.uid"
            " LEFT JOIN devices d ON d.uid = s.uid AND d.device_id = s.device_id"
            " WHERE s.expires_at >= ? ORDER BY s.last_seen_at DESC", (now,)).fetchall()
        out = []
        for r in rows:
            info = parse_ua(r["ua"])
            if info["type"] == "tool":
                continue            # 自动化脚本会话不是设备，不进在线会话清单
            online = _is_online(r["sid"])
            if online_only and not online:
                continue
            out.append({"sid": r["sid"], "uid": r["uid"], "username": r["username"],
                        "created_at": r["created_at"],
                        "last_seen_at": r["last_seen_at"], "ip": r["ip"],
                        "ua": (r["ua"] or "")[:80] + ("…" if len(r["ua"] or "") > 80 else ""),
                        "fingerprint": r["token_hash"][:8],
                        "device_id": r["device_id"],
                        "online": online,
                        # 设备名优先用管理员起的名字；老会话没有设备记录就退回 UA 自动识别
                        "device_name": r["d_name"] or r["d_auto"] or info["label"],
                        "device_type": r["d_type"] or info["type"],
                        "device_model": r["d_model"] or info["model"],
                        "device_os": r["d_os"] or info["os"],
                        "device_browser": r["d_browser"] or info["browser"]})
        return out
