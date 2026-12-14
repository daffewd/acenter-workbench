# -*- coding: utf-8 -*-
"""通知中枢 · 飞书出站通道（纯标准库，无第三方依赖）

两条路：
    1. ``feishu_app``     —— 企业自建应用。用 ``tenant_access_token`` 调
       ``im/v1/messages`` 发卡片。**只有这条路的卡片按钮能回传动作**。
    2. ``feishu_webhook`` —— 群自定义机器人 Webhook。一条 POST 就完事，
       但**卡片上的按钮只能跳转 URL，收不到点击回调**（飞书官方限制）。

⚠️ 代理：本机常驻 Clash 一类代理时，``open.feishu.cn`` 走代理容易 SSL EOF / 502。
   因此默认用**空 ProxyHandler** 的 opener 直连（配置 ``feishu.bypass_proxy``）。
   注意这和「探本机端口必须绕代理」是同一个坑的两面：本机进程的 urllib 会读环境变量
   里的代理，所以这里从不依赖环境，一律显式建 opener。
"""
from __future__ import annotations

import json
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid

_TIMEOUT = 12
_token_lock = threading.Lock()
_token_cache = {"token": "", "expire_at": 0.0, "app_id": ""}


def _opener(bypass_proxy=True):
    """每次现建一个 opener，不依赖全局环境。"""
    if bypass_proxy:
        return urllib.request.build_opener(urllib.request.ProxyHandler({}))
    return urllib.request.build_opener()


def _post_json(url, payload, headers=None, timeout=_TIMEOUT, bypass_proxy=True):
    data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    req = urllib.request.Request(url, data=data, method="POST")
    req.add_header("Content-Type", "application/json; charset=utf-8")
    for key, value in (headers or {}).items():
        req.add_header(key, value)
    try:
        with _opener(bypass_proxy).open(req, timeout=timeout) as resp:
            body = resp.read().decode("utf-8", errors="replace")
        try:
            return True, json.loads(body)
        except ValueError:
            return False, {"detail": "响应非 JSON：%s" % body[:200]}
    except urllib.error.HTTPError as exc:
        body = ""
        try:
            body = exc.read().decode("utf-8", errors="replace")
        except Exception:
            pass
        return False, {"detail": "HTTP %s：%s" % (exc.code, body[:300])}
    except Exception as exc:                                    # noqa: BLE001
        return False, {"detail": "%s: %s" % (type(exc).__name__, exc)}


def _get_json(url, headers=None, timeout=_TIMEOUT, bypass_proxy=True):
    req = urllib.request.Request(url, method="GET")
    for key, value in (headers or {}).items():
        req.add_header(key, value)
    try:
        with _opener(bypass_proxy).open(req, timeout=timeout) as resp:
            body = resp.read().decode("utf-8", errors="replace")
        try:
            return True, json.loads(body)
        except ValueError:
            return False, {"detail": "响应非 JSON：%s" % body[:200]}
    except urllib.error.HTTPError as exc:
        body = ""
        try:
            body = exc.read().decode("utf-8", errors="replace")
        except Exception:
            pass
        return False, {"detail": "HTTP %s：%s" % (exc.code, body[:300])}
    except Exception as exc:                                    # noqa: BLE001
        return False, {"detail": "%s: %s" % (type(exc).__name__, exc)}


def api_base(cfg):
    return (cfg.get("feishu", {}).get("api_base") or "https://open.feishu.cn").rstrip("/")


def bypass(cfg):
    return bool(cfg.get("feishu", {}).get("bypass_proxy", True))


# ── token ────────────────────────────────────────────────────────────────────
def tenant_token(cfg, force=False):
    """取 tenant_access_token（带缓存，提前 5 分钟续期）。

    返回 (token, err)。err 非空表示失败。
    """
    fs = cfg.get("feishu") or {}
    app_id = (fs.get("app_id") or "").strip()
    app_secret = (fs.get("app_secret") or "").strip()
    if not app_id or not app_secret:
        return "", "缺少 app_id / app_secret"
    now = time.time()
    with _token_lock:
        if (not force and _token_cache["token"]
                and _token_cache["app_id"] == app_id
                and now < _token_cache["expire_at"]):
            return _token_cache["token"], ""
    ok, resp = _post_json(
        "%s/open-apis/auth/v3/tenant_access_token/internal" % api_base(cfg),
        {"app_id": app_id, "app_secret": app_secret},
        bypass_proxy=bypass(cfg))
    if not ok:
        return "", resp.get("detail", "请求失败")
    if resp.get("code") not in (0, None):
        return "", "code=%s %s" % (resp.get("code"), resp.get("msg"))
    token = resp.get("tenant_access_token") or ""
    if not token:
        return "", "响应里没有 tenant_access_token"
    expire = int(resp.get("expire") or 7200)
    with _token_lock:
        _token_cache.update({"token": token, "app_id": app_id,
                             "expire_at": time.time() + max(60, expire - 300)})
    return token, ""


# ── 发送 ─────────────────────────────────────────────────────────────────────
def send_card(cfg, card, receive_id=None):
    """按当前渠道发一张卡片。返回 (ok, detail)。"""
    channel = (cfg.get("channel") or "local").strip()
    fs = cfg.get("feishu") or {}
    if channel == "feishu_app":
        token, err = tenant_token(cfg)
        if err:
            return False, "取 token 失败：%s" % err
        rid = (receive_id or fs.get("chat_id") or "").strip()
        if not rid:
            return False, "缺少 chat_id"
        rid_type = (fs.get("receive_id_type") or "chat_id").strip() or "chat_id"
        url = ("%s/open-apis/im/v1/messages?receive_id_type=%s"
               % (api_base(cfg), urllib.parse.quote(rid_type)))
        ok, resp = _post_json(url, {
            "receive_id": rid,
            "msg_type": "interactive",
            # 关键：content 必须是**字符串化后的 JSON**，直接塞对象飞书会报 400
            "content": json.dumps(card, ensure_ascii=False),
        }, headers={"Authorization": "Bearer %s" % token}, bypass_proxy=bypass(cfg))
        if not ok:
            return False, resp.get("detail", "请求失败")
        if resp.get("code") not in (0, None):
            return False, "code=%s %s" % (resp.get("code"), resp.get("msg"))
        return True, "已发送"
    if channel == "feishu_webhook":
        url = (fs.get("webhook_url") or "").strip()
        if not url:
            return False, "缺少 webhook_url"
        ok, resp = _post_json(url, {"msg_type": "interactive", "card": card},
                              bypass_proxy=bypass(cfg))
        if not ok:
            return False, resp.get("detail", "请求失败")
        # 自定义机器人成功回 {"code":0,"msg":"success"}，失败回 {"code":19024,...}
        if resp.get("code") not in (0, None):
            return False, "code=%s %s" % (resp.get("code"), resp.get("msg") or resp.get("StatusMessage"))
        return True, "已发送"
    return False, "当前渠道不是飞书（%s）" % channel


def _post_multipart(url, fields, file_field, filename, file_bytes, content_type,
                    headers=None, timeout=_TIMEOUT, bypass_proxy=True):
    """发一个 multipart/form-data 请求（纯标准库拼 body）。

    飞书的图片上传接口只收 multipart，标准的 urllib 没有现成封装，
    所以这里手工拼 boundary —— 注意每个 part 之间必须是 ``\\r\\n``，
    且结尾要有 ``--boundary--``，否则飞书返回 ``code=1234001 文件上传失败``。
    """
    boundary = "----WBNotifyBoundary%s" % uuid.uuid4().hex
    buf = bytearray()

    def _w(text):
        buf.extend(text.encode("utf-8"))

    for name, value in (fields or {}).items():
        _w("--%s\r\n" % boundary)
        _w('Content-Disposition: form-data; name="%s"\r\n\r\n' % name)
        _w(str(value))
        _w("\r\n")
    _w("--%s\r\n" % boundary)
    _w('Content-Disposition: form-data; name="%s"; filename="%s"\r\n'
       % (file_field, filename))
    _w("Content-Type: %s\r\n\r\n" % content_type)
    buf.extend(file_bytes)
    _w("\r\n--%s--\r\n" % boundary)

    req = urllib.request.Request(url, data=bytes(buf), method="POST")
    req.add_header("Content-Type",
                   "multipart/form-data; boundary=%s" % boundary)
    for key, value in (headers or {}).items():
        req.add_header(key, value)
    try:
        with _opener(bypass_proxy).open(req, timeout=timeout) as resp:
            body = resp.read().decode("utf-8", errors="replace")
        try:
            return True, json.loads(body)
        except ValueError:
            return False, {"detail": "响应非 JSON：%s" % body[:200]}
    except urllib.error.HTTPError as exc:
        body = ""
        try:
            body = exc.read().decode("utf-8", errors="replace")
        except Exception:
            pass
        return False, {"detail": "HTTP %s：%s" % (exc.code, body[:300])}
    except Exception as exc:                                    # noqa: BLE001
        return False, {"detail": "%s: %s" % (type(exc).__name__, exc)}


def upload_image(cfg, image_bytes, image_type="message"):
    """上传一张图片，拿回 ``image_key``。返回 (image_key, err)。

    只有**自建应用**能上传（要 tenant_access_token）；纯 Webhook 渠道拿不到凭证，
    调用方应据此优雅降级（退化成纯文字卡片，而不是整条通知失败）。
    """
    fs = cfg.get("feishu") or {}
    if not (fs.get("app_id") or "").strip() or not (fs.get("app_secret") or "").strip():
        return "", "缺少 app_id / app_secret（纯 Webhook 渠道无法上传图片）"
    token, err = tenant_token(cfg)
    if err:
        return "", "取 token 失败：%s" % err
    ok, resp = _post_multipart(
        "%s/open-apis/im/v1/images" % api_base(cfg),
        {"image_type": image_type},
        "image", "image.png", image_bytes, "image/png",
        headers={"Authorization": "Bearer %s" % token},
        bypass_proxy=bypass(cfg))
    if not ok:
        return "", resp.get("detail", "上传失败")
    if resp.get("code") not in (0, None):
        return "", "code=%s %s" % (resp.get("code"), resp.get("msg"))
    key = ((resp.get("data") or {}).get("image_key") or "").strip()
    if not key:
        return "", "响应里没有 image_key"
    return key, ""


def send_image(cfg, image_key, receive_id=None):
    """按当前渠道发一条图片消息。返回 (ok, detail)。"""
    channel = (cfg.get("channel") or "local").strip()
    fs = cfg.get("feishu") or {}
    content = json.dumps({"image_key": image_key}, ensure_ascii=False)
    if channel == "feishu_app":
        token, err = tenant_token(cfg)
        if err:
            return False, "取 token 失败：%s" % err
        rid = (receive_id or fs.get("chat_id") or "").strip()
        if not rid:
            return False, "缺少 chat_id"
        rid_type = (fs.get("receive_id_type") or "chat_id").strip() or "chat_id"
        url = ("%s/open-apis/im/v1/messages?receive_id_type=%s"
               % (api_base(cfg), urllib.parse.quote(rid_type)))
        ok, resp = _post_json(url, {
            "receive_id": rid,
            "msg_type": "image",
            "content": content,
        }, headers={"Authorization": "Bearer %s" % token}, bypass_proxy=bypass(cfg))
        if not ok:
            return False, resp.get("detail", "请求失败")
        if resp.get("code") not in (0, None):
            return False, "code=%s %s" % (resp.get("code"), resp.get("msg"))
        return True, "已发送图片"
    if channel == "feishu_webhook":
        url = (fs.get("webhook_url") or "").strip()
        if not url:
            return False, "缺少 webhook_url"
        ok, resp = _post_json(url, {"msg_type": "image",
                                    "content": {"image_key": image_key}},
                              bypass_proxy=bypass(cfg))
        if not ok:
            return False, resp.get("detail", "请求失败")
        if resp.get("code") not in (0, None):
            return False, "code=%s %s" % (resp.get("code"), resp.get("msg") or resp.get("StatusMessage"))
        return True, "已发送图片"
    return False, "当前渠道不是飞书（%s）" % channel


def list_chats(cfg, page_size=50):
    """列出机器人所在的群，用于自动填 chat_id。返回 (ok, data)。"""
    token, err = tenant_token(cfg)
    if err:
        return False, {"detail": "取 token 失败：%s" % err}
    ok, resp = _get_json(
        "%s/open-apis/im/v1/chats?page_size=%d" % (api_base(cfg), int(page_size)),
        headers={"Authorization": "Bearer %s" % token}, bypass_proxy=bypass(cfg))
    if not ok:
        return False, resp
    if resp.get("code") not in (0, None):
        return False, {"detail": "code=%s %s" % (resp.get("code"), resp.get("msg")),
                       "hint": "需要给应用开通 im:chat:readonly 权限并重新发布版本"}
    items = ((resp.get("data") or {}).get("items") or [])
    return True, {"items": [{"chat_id": c.get("chat_id"), "name": c.get("name"),
                            "chat_mode": c.get("chat_mode")} for c in items]}


def bot_info(cfg):
    """取这个应用「机器人」自己的信息：名字、头像、是否已启用。

    上手时很有用 —— 你要在飞书里把机器人拉进群，得先在「添加机器人」列表里认出它。
    同时它也是**权限探针**：能返回 = token 有效且机器人已启用。
    """
    token, err = tenant_token(cfg)
    if err:
        return False, {"detail": "取 token 失败：%s" % err}
    ok, resp = _get_json("%s/open-apis/bot/v3/info" % api_base(cfg),
                         headers={"Authorization": "Bearer %s" % token},
                         bypass_proxy=bypass(cfg))
    if not ok:
        return False, resp
    if resp.get("code") not in (0, None):
        return False, {"detail": "code=%s %s" % (resp.get("code"), resp.get("msg"))}
    bot = resp.get("bot") or {}
    status = bot.get("activate_status")
    return True, {
        "app_name": bot.get("app_name"),
        "open_id": bot.get("open_id"),
        "avatar_url": bot.get("avatar_url"),
        "activate_status": status,
        "activated": status == 2 if isinstance(status, int) else None,
        "ip_white_list": bot.get("ip_white_list"),
    }


def probe(cfg):
    """探一次凭证是否可用（取 token，不真发消息）。

    关键设计：**按「填了什么」验，而不是按「当前渠道」验**。
    上手阶段的典型场景就是「自建应用凭证刚填好，但渠道还挂在 Webhook 上（怕推送断）」，
    这时必须能单独验证 app_secret 对不对 —— 否则只能等到切渠道那一刻才发现填错了。
    """
    cfg = cfg or {}
    fs = cfg.get("feishu") or {}
    app_id = (fs.get("app_id") or "").strip()
    app_secret = (fs.get("app_secret") or "").strip()
    webhook = (fs.get("webhook_url") or "").strip()
    channel = (cfg.get("channel") or "local").strip()

    notes = []
    app_ok = False
    if app_id and app_secret:
        _token, err = tenant_token(cfg, force=True)
        if err:
            notes.append("自建应用 ✗ %s" % err)
        else:
            app_ok = True
            notes.append("自建应用 ✓ 凭证可用（%s）" % app_id)
    elif app_id or app_secret:
        notes.append("自建应用 ✗ app_id / app_secret 只填了一个")
    else:
        notes.append("自建应用 · 未填")

    web_ok = bool(webhook)
    notes.append("Webhook %s" % ("✓ 已填（发送时才真正校验）" if web_ok else "· 未填"))
    notes.append("当前渠道 %s" % channel)

    ready = app_ok or web_ok or channel == "local"
    return ready, "；".join(notes)
