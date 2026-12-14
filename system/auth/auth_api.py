# -*- coding: utf-8 -*-
"""
鉴权中心接口（Blueprint，server.py 注册为 /api/auth）。

两类端点，安全边界不同：
- 登录类：/login /logout /me /password —— 任何已过网关的会话可用
  （/login 本身在网关白名单里，无需会话）
- 管理类：/admin/* —— 需要 admin 角色；且非本机请求在 server.py 网关就被
  移动端白名单挡掉，双重保险（隧道场景下也进不来）

网关（server.py _auth_guard）会把当前身份放在 flask.g：
- g.auth_user：已登录用户 dict（未登录为 None）
- g.auth_bootstrap：用户表为空时的本机引导态（视为临时管理员）
"""
import datetime
import hmac
import socket

from flask import Blueprint, jsonify, request, g

from . import auth_core

bp = Blueprint("auth_api", __name__)

# server.py 启动时注入的运行时信息（overview 页展示监听模式用）
_WB = {"host": "127.0.0.1", "port": 58990}


def bind_workbench(host, port):
    _WB["host"], _WB["port"] = host, port


def _is_https():
    """与 server.py 同逻辑：隧道看 X-Forwarded-Proto，直连看 scheme。"""
    proto = (request.headers.get("X-Forwarded-Proto") or "").split(",")[0].strip().lower()
    return (proto or request.scheme) == "https"


def _client_ip():
    """限流与记账用的客户端 IP：直连取 remote_addr，隧道取转发头第一跳。"""
    fwd = request.headers.get("X-Forwarded-For") or ""
    if fwd:
        return fwd.split(",")[0].strip()
    return request.remote_addr or "-"


# 与 server.py 同一份转发头清单：带任何一个就不算本机
_FORWARD_HEADERS = ("X-Forwarded-For", "X-Forwarded-Host", "X-Forwarded-Proto",
                    "Forwarded", "X-Real-IP", "CF-Connecting-IP", "CF-Ray")


def _local_ips():
    """本机全部网卡 IPv4（含回环）。用局域网 IP 打开工作台也算本机。"""
    global _LOCAL_IPS
    if _LOCAL_IPS is None:
        ips = {"127.0.0.1", "::1"}
        try:
            ips.update(socket.gethostbyname_ex(socket.gethostname())[2])
        except OSError:
            pass
        try:
            s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
            try:
                s.connect(("8.8.8.8", 80))     # 不实际发包，只为拿默认出口 IP
                ips.add(s.getsockname()[0])
            finally:
                s.close()
        except OSError:
            pass
        _LOCAL_IPS = ips
    return _LOCAL_IPS


_LOCAL_IPS = None


def _is_local_request():
    """只有本机地址且不带转发头才算本机直连（隧道 / 局域网其他设备算外部）。"""
    if any(request.headers.get(h) for h in _FORWARD_HEADERS):
        return False
    addr = request.remote_addr
    return addr is None or addr in _local_ips()


def _is_native_app():
    """原生 App 而不是手机浏览器。

    只认请求头（UA 客户端随便写，不能当凭据）：App 必须带
    `X-WB-Client: ios` 与 `X-WB-Key: <服务端 app_key>` 两个头，
    密钥按常量时间比较，避免被逐字节试探。
    """
    if (request.headers.get("X-WB-Client") or "").strip().lower() != "ios":
        return False
    key = (request.headers.get("X-WB-Key") or "").strip()
    if not key:
        return False
    return hmac.compare_digest(key, auth_core.app_key())



def _set_session_cookie(resp, token):
    resp.set_cookie(auth_core.SESSION_COOKIE, token,
                    max_age=auth_core.SESSION_DAYS * 86400,
                    httponly=True, samesite="Strict", path="/",
                    secure=_is_https())     # HTTPS 时禁止明文回传，局域网 http 下不设


def _is_admin():
    if getattr(g, "auth_bootstrap", False):
        return True
    u = getattr(g, "auth_user", None)
    return bool(u) and u.get("role") == "admin"


def _admin_denied():
    return jsonify({"ok": False, "msg": "需要管理员权限"}), 403


# ---------------------------------------------------------------- 登录类
@bp.route("/login", methods=["POST"])
def login():
    """统一登录：桌面 /login 页与手机 /m/login 页都打这里。"""
    data = request.get_json(silent=True) or request.form or {}
    username = (data.get("username") or "").strip()
    password = data.get("password") or ""
    otp = data.get("otp") or ""
    if not username or not password:
        return jsonify({"ok": False, "msg": "请输入用户名和密码"}), 400
    # 设备识别：沿用浏览器里的长期设备 Cookie，没有就生成一个随登录下发。
    device_id = (request.cookies.get(auth_core.DEVICE_COOKIE) or "").strip()
    if not 16 <= len(device_id) <= 64:
        device_id = auth_core.new_device_id()
    ua = request.headers.get("User-Agent", "")
    local = _is_local_request()
    native = _is_native_app()
    user, err, wait, meta = auth_core.verify_login(
        username, password, ip=_client_ip(), device_id=device_id, ua=ua, otp=otp,
        local=local)
    if user is None:
        # 已开启两步验证、还没带验证码：401 + needs_otp，前端显示验证码输入框
        if meta.get("needs_otp"):
            return jsonify({"ok": False, "msg": err, "needs_otp": True}), 401
        # 锁定期返回 429，其余 401；前端直接展示 msg
        code = 429 if wait > 0 else 401
        return jsonify({"ok": False, "msg": err, "retry_after": wait or None}), code
    # 外网（隧道 / 局域网）网页登录：密码正确也先不发会话，等电脑端给出确认码。
    # 原生 App 登录、本机直连不要求确认码 —— 前者是用户自己的设备，后者就在本机。
    if not local and not native:
        cid = auth_core.create_pending(
            user["id"], user["username"], ip=_client_ip(), ua=ua,
            device_id=device_id, device=meta.get("device"))
        return jsonify({
            "ok": False, "need_code": True, "cid": cid,
            "ttl": auth_core.PENDING_TTL, "username": user["username"],
            "device": meta.get("device"),
            "msg": "密码正确，请在电脑端「设置 → 鉴权 → 登录确认」查看 6 位确认码",
        }), 202
    token = auth_core.issue_session(user["id"], ip=_client_ip(), ua=ua, device_id=device_id)
    # 单端登录：同类设备（电脑/手机/平板）全系统各只保留一台，超出就踢最早的那条
    kicked = auth_core.enforce_device_limits(keep_token=token)
    resp = jsonify({"ok": True, "username": user["username"], "role": user["role"],
                    "new_device": meta.get("new_device", False),
                    "device": meta.get("device"), "kicked": kicked})
    _set_session_cookie(resp, token)
    # 设备 Cookie 一年有效，HttpOnly；清浏览器 Cookie 会被识别成新设备
    resp.set_cookie(auth_core.DEVICE_COOKIE, device_id, max_age=auth_core.DEVICE_DAYS * 86400,
                    httponly=True, samesite="Lax", path="/")
    return resp


@bp.route("/verify", methods=["POST"])
def verify_login_code():
    """外网登录第二步：提交电脑端显示的 6 位确认码，通过后才签发会话。"""
    data = request.get_json(silent=True) or request.form or {}
    cid = (data.get("cid") or "").strip()
    code = (data.get("code") or "").strip()
    if not cid or not code:
        return jsonify({"ok": False, "msg": "缺少确认码"}), 400
    p, err = auth_core.take_pending(cid, code)
    if p is None:
        return jsonify({"ok": False, "msg": err}), 401
    token = auth_core.issue_session(p["uid"], ip=p["ip"], ua=p["ua"], device_id=p["device_id"])
    kicked = auth_core.enforce_device_limits(keep_token=token)
    resp = jsonify({"ok": True, "username": p["username"], "kicked": kicked})
    _set_session_cookie(resp, token)
    if p["device_id"]:
        resp.set_cookie(auth_core.DEVICE_COOKIE, p["device_id"],
                        max_age=auth_core.DEVICE_DAYS * 86400,
                        httponly=True, samesite="Lax", path="/")
    return resp


@bp.route("/admin/pending", methods=["GET"])
def admin_pending():
    """鉴权中心「登录确认」：外网登录等待中的确认码（仅管理员、仅本机）。"""
    if not _is_admin():
        return _admin_denied()
    return jsonify({"ok": True, "items": auth_core.list_pending(),
                    "ttl": auth_core.PENDING_TTL})


@bp.route("/logout", methods=["POST"])
def logout():
    auth_core.revoke_session(request.cookies.get(auth_core.SESSION_COOKIE) or "")
    resp = jsonify({"ok": True})
    resp.delete_cookie(auth_core.SESSION_COOKIE, path="/")
    return resp


@bp.route("/me", methods=["GET"])
def me():
    """前端启动时探测会话是否有效（401 由网关统一返回，这里只会有已登录态）。"""
    u = getattr(g, "auth_user", None)
    if u:
        return jsonify({
            "ok": True, "id": u["id"], "username": u["username"], "role": u["role"],
            "note": u["note"], "created_at": u["created_at"],
            "last_login_at": u["last_login_at"], "last_login_ip": u["last_login_ip"],
            "totp_enabled": u.get("totp_enabled", False),
            "session": auth_core.session_sid(request.cookies.get(auth_core.SESSION_COOKIE) or ""),
            "device": auth_core.session_device(request.cookies.get(auth_core.SESSION_COOKIE) or ""),
        })
    return jsonify({"ok": True, "bootstrap": True})       # 引导态：还没有任何用户


@bp.route("/password", methods=["POST"])
def change_own_password():
    """自助改密：验旧密码。改完本人所有会话被吊销，需重新登录。"""
    u = getattr(g, "auth_user", None)
    if not u:
        return jsonify({"ok": False, "msg": "引导态无需改密，请先创建管理员账号"}), 400
    data = request.get_json(silent=True) or {}
    err, _ok = auth_core.change_password(u["id"], data.get("old") or "", data.get("new") or "")
    if err:
        return jsonify({"ok": False, "msg": err}), 400
    resp = jsonify({"ok": True, "msg": "密码已修改，所有设备需重新登录"})
    resp.delete_cookie(auth_core.SESSION_COOKIE, path="/")   # 本设备也登出，去重新登录
    return resp


# ---------------------------------------------------------------- 两步验证（TOTP）
# 全部要求先有登录会话；开启与关闭还要再验一次密码（会话被盗时也不能直接改 2FA）。
def _me_or_none():
    return getattr(g, "auth_user", None)


@bp.route("/2fa", methods=["GET"])
def totp_status():
    """本人两步验证状态；未开启（含待验证）时附带密钥与二维码，供继续完成绑定。"""
    u = _me_or_none()
    if not u:
        return jsonify({"ok": False, "msg": "引导态无需两步验证，请先创建管理员账号"}), 400
    st = auth_core.totp_state(u["id"]) or {"enabled": False, "pending": False}
    return jsonify(dict(st, ok=True))


@bp.route("/2fa/setup", methods=["POST"])
def totp_setup():
    u = _me_or_none()
    if not u:
        return jsonify({"ok": False, "msg": "引导态无需两步验证，请先创建管理员账号"}), 400
    data = request.get_json(silent=True) or {}
    if not auth_core.verify_password(u["id"], data.get("password") or ""):
        return jsonify({"ok": False, "msg": "密码不正确"}), 400
    payload, err = auth_core.totp_setup(u["id"])
    if err:
        return jsonify({"ok": False, "msg": err}), 400
    return jsonify(dict(payload, ok=True, enabled=False, pending=True))


@bp.route("/2fa/enable", methods=["POST"])
def totp_enable():
    u = _me_or_none()
    if not u:
        return jsonify({"ok": False, "msg": "引导态无需两步验证，请先创建管理员账号"}), 400
    data = request.get_json(silent=True) or {}
    err = auth_core.totp_enable(u["id"], data.get("code") or "")
    if err:
        return jsonify({"ok": False, "msg": err}), 400
    return jsonify({"ok": True, "msg": "两步验证已开启，下次登录需输入动态码"})


@bp.route("/2fa/disable", methods=["POST"])
def totp_disable():
    """关闭：需密码 + 当前动态码（手机丢了请用管理员重置）。"""
    u = _me_or_none()
    if not u:
        return jsonify({"ok": False, "msg": "引导态无需两步验证，请先创建管理员账号"}), 400
    data = request.get_json(silent=True) or {}
    if not auth_core.verify_password(u["id"], data.get("password") or ""):
        return jsonify({"ok": False, "msg": "密码不正确"}), 400
    st = auth_core.totp_state(u["id"]) or {}
    if st.get("enabled") and not auth_core.totp_verify_secret(u["id"], data.get("code") or ""):
        return jsonify({"ok": False, "msg": "动态验证码不正确"}), 400
    err = auth_core.totp_disable(u["id"])
    if err:
        return jsonify({"ok": False, "msg": err}), 400
    return jsonify({"ok": True, "msg": "两步验证已关闭"})


# ---------------------------------------------------------------- 管理类（admin）
@bp.route("/admin/overview", methods=["GET"])
def admin_overview():
    if not _is_admin():
        return _admin_denied()
    today = datetime.date.today().isoformat()
    with auth_core._connect() as conn:
        today_logins = conn.execute(
            "SELECT COUNT(*) c FROM login_log WHERE ok=1 AND substr(ts,1,10)=?",
            (today,)).fetchone()["c"]
        today_fails = conn.execute(
            "SELECT COUNT(*) c FROM login_log WHERE ok=0 AND substr(ts,1,10)=?",
            (today,)).fetchone()["c"]
        today_new_devices = conn.execute(
            "SELECT COUNT(*) c FROM login_log WHERE ok=1 AND new_device=1 AND substr(ts,1,10)=?",
            (today,)).fetchone()["c"]
    return jsonify({
        "ok": True,
        "host": _WB["host"],
        "host_mode": "public" if _WB["host"] not in ("127.0.0.1", "localhost") else "local",
        "port": _WB["port"],
        "users": auth_core.user_count(),
        # 「在线会话」按最近 3 分钟有请求统计，不能把 30 天有效期内的历史登录都算进来
        "sessions": len(auth_core.active_sessions(online_only=True)),
        "today_logins": today_logins,
        "today_fails": today_fails,
        "today_new_devices": today_new_devices,
        "bootstrap": not auth_core.has_users(),
    })


@bp.route("/admin/users", methods=["GET"])
def admin_users():
    if not _is_admin():
        return _admin_denied()
    return jsonify({"ok": True, "users": auth_core.list_users()})


@bp.route("/admin/users", methods=["POST"])
def admin_create_user():
    if not _is_admin():
        return _admin_denied()
    data = request.get_json(silent=True) or {}
    # 引导态（一个用户都没有）只允许建管理员，避免误建普通用户后把自己锁外面
    role = "admin" if not auth_core.has_users() else (data.get("role") or "user")
    user, err = auth_core.create_user(data.get("username") or "",
                                      data.get("password") or "",
                                      role=role, note=data.get("note") or "")
    if err:
        return jsonify({"ok": False, "msg": err}), 400
    return jsonify({"ok": True, "user": user})


@bp.route("/admin/users/<int:uid>", methods=["PATCH"])
def admin_update_user(uid):
    if not _is_admin():
        return _admin_denied()
    data = request.get_json(silent=True) or {}
    kwargs = {}
    for key in ("enabled", "role", "note"):
        if key in data:
            kwargs[key] = data[key]
    err = auth_core.update_user(uid, **kwargs)
    if err:
        return jsonify({"ok": False, "msg": err}), 400
    return jsonify({"ok": True, "user": auth_core.get_user(uid)})


@bp.route("/admin/users/<int:uid>/password", methods=["POST"])
def admin_reset_password(uid):
    """管理员重置任意用户密码（同时吊销其全部会话）。"""
    if not _is_admin():
        return _admin_denied()
    data = request.get_json(silent=True) or {}
    err = auth_core.set_password(uid, data.get("password") or "")
    if err:
        return jsonify({"ok": False, "msg": err}), 400
    return jsonify({"ok": True, "msg": "密码已重置，该用户所有设备需重新登录"})


@bp.route("/admin/users/<int:uid>/2fa/reset", methods=["POST"])
def admin_reset_totp(uid):
    """管理员重置两步验证（手机丢失/换机时的逃生口）。同时踢掉该用户全部会话。"""
    if not _is_admin():
        return _admin_denied()
    err = auth_core.totp_disable(uid)
    if err:
        return jsonify({"ok": False, "msg": err}), 400
    auth_core.revoke_user_sessions(uid)
    return jsonify({"ok": True, "msg": "已重置两步验证，该用户所有设备需重新登录"})


@bp.route("/admin/users/<int:uid>", methods=["DELETE"])
def admin_delete_user(uid):
    if not _is_admin():
        return _admin_denied()
    err = auth_core.delete_user(uid)
    if err:
        return jsonify({"ok": False, "msg": err}), 400
    return jsonify({"ok": True})


@bp.route("/admin/sessions", methods=["GET"])
def admin_sessions():
    if not _is_admin():
        return _admin_denied()
    return jsonify({"ok": True, "sessions": auth_core.active_sessions(),
                    "usage": auth_core.device_usage()})


@bp.route("/admin/sessions/revoke", methods=["POST"])
def admin_revoke_sessions():
    """踢会话：带 sid 精确踢一条，带 uid 踢一个人，都不带踢全部。

    sid 优先 —— 前端列表里的「踢下线」只针对那一台设备，不会误伤同一账号
    在其他设备上的登录。
    """
    if not _is_admin():
        return _admin_denied()
    data = request.get_json(silent=True) or {}
    me = getattr(g, "auth_user", None)
    my_sid = auth_core.session_sid(request.cookies.get(auth_core.SESSION_COOKIE) or "")
    sid = (data.get("sid") or "").strip()
    if sid:
        # 踢自己正在用的这条 = 当前页面立刻 401，走登出更清晰
        if sid == my_sid:
            return jsonify({"ok": False, "msg": "不能踢自己正在用的会话，请用登出"}), 400
        if not auth_core.revoke_session_sid(sid):
            return jsonify({"ok": False, "msg": "该会话已失效，请刷新列表"}), 404
        return jsonify({"ok": True, "msg": "已踢出该会话"})

    uid = data.get("uid")
    if uid:
        # 管理员在设置页里踢自己 = 自锁门外，拒绝并提示（要退出用「修改密码」或登出）
        if me and me["id"] == int(uid):
            return jsonify({"ok": False, "msg": "不能踢自己正在用的会话，请用登出"}), 400
        auth_core.revoke_user_sessions(int(uid))
        return jsonify({"ok": True, "msg": "已踢出该用户全部会话"})
    if me is None:                    # 引导态没有会话可踢
        return jsonify({"ok": True, "msg": "当前没有活跃会话"})
    n = auth_core.revoke_all_sessions()
    return jsonify({"ok": True, "msg": f"已吊销全部 {n} 个会话，本机也需重新登录"})


# ---------------------------------------------------------------- 设备识别
@bp.route("/admin/devices", methods=["GET"])
def admin_devices():
    """已识别设备清单：按 (用户, 浏览器设备) 聚合，带类型/型号/在线状态。"""
    if not _is_admin():
        return _admin_denied()
    devices = auth_core.list_devices()
    return jsonify({"ok": True, "devices": devices,
                    "usage": auth_core.device_usage(devices)})


@bp.route("/admin/devices/rename", methods=["POST"])
def admin_rename_device():
    """给设备起名；name 传空串表示恢复 UA 自动识别名。"""
    if not _is_admin():
        return _admin_denied()
    data = request.get_json(silent=True) or {}
    try:
        uid = int(data.get("uid"))
    except (TypeError, ValueError):
        return jsonify({"ok": False, "msg": "缺少用户 id"}), 400
    device_id = (data.get("device_id") or "").strip()
    if not device_id:
        return jsonify({"ok": False, "msg": "缺少设备 id"}), 400
    err = auth_core.rename_device(uid, device_id, data.get("name") or "")
    if err:
        return jsonify({"ok": False, "msg": err}), 400
    return jsonify({"ok": True, "msg": "设备名已更新"})


@bp.route("/admin/devices/remove", methods=["POST"])
def admin_remove_device():
    """移除设备：删档案 + 吊销该设备上的全部会话（下次登录会重新识别为新设备）。"""
    if not _is_admin():
        return _admin_denied()
    data = request.get_json(silent=True) or {}
    try:
        uid = int(data.get("uid"))
    except (TypeError, ValueError):
        return jsonify({"ok": False, "msg": "缺少用户 id"}), 400
    device_id = (data.get("device_id") or "").strip()
    if not device_id:
        return jsonify({"ok": False, "msg": "缺少设备 id"}), 400
    n = auth_core.remove_device(uid, device_id)
    return jsonify({"ok": True, "msg": f"设备已移除，同时吊销 {n} 个会话"})


@bp.route("/admin/logins", methods=["GET"])
def admin_logins():
    if not _is_admin():
        return _admin_denied()
    limit = request.args.get("limit", 100, type=int) or 100
    okarg = (request.args.get("ok") or "").strip().lower()
    ok = None if okarg in ("", "all") else okarg in ("1", "true", "success")
    return jsonify({"ok": True, "logins": auth_core.login_log(limit, ok=ok)})
