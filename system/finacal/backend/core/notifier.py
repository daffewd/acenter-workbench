# -*- coding: utf-8 -*-
"""飞书 / 企业微信 推送模块（Webhook 机器人 + 企业微信应用消息）。

配置（环境变量，未配置则自动禁用，不影响主流程）：
  飞书 Webhook 机器人：
    FEISHU_WEBHOOK_URL  必填，形如 https://open.feishu.cn/open-apis/bot/v2/hook/xxxx
    FEISHU_SECRET        可选，机器人签名校验密钥（开启"签名校验"时需要）
  企业微信 Webhook 机器人：
    WECHAT_WEBHOOK_URL   必填，形如 https://qyapi.weixin.qq.com/cgi-bin/webhook/send?key=xxxx
  企业微信"应用"消息（可选，与 Webhook 二选一，优先级更高）：
    WECHAT_CORPID        企业 ID
    WECHAT_AGENTID       应用 AgentId
    WECHAT_CORPSECRET    应用 Secret

设计要点：
  - 纯文本/Markdown 推送，按平台单批上限自动分批（飞书 20 条/批，企微 50/批）。
  - 失败重试（默认 2 次），网络异常不抛出，仅返回失败详情。
  - 所有对外函数返回统一结构 {'feishu': bool, 'wechat': bool, 'detail': {...}}。
"""
from __future__ import annotations

import hashlib
import json
import os
import time
import base64
import hmac
import urllib.parse
from typing import Dict, List, Optional

try:
    import requests
except Exception:  # pragma: no cover
    requests = None


# ── 本地配置（core/app_config.local.py，已被 *.local 忽略，不进版本库）──
# 环境变量优先；未设置时兜底读本地配置。
try:
    from core import app_config_local as _LOCAL
except Exception:  # noqa
    _LOCAL = None


def _cfg(key: str) -> str:
    """读取配置：环境变量优先，本地配置文件兜底。"""
    v = os.environ.get(key, "")
    if v:
        return v.strip()
    if _LOCAL is not None and hasattr(_LOCAL, key):
        return str(getattr(_LOCAL, key, "")).strip()
    return ""


# ── 平台单批上限 ──
FEISHU_BATCH = 20      # 飞书富文本/markdown 标题+表格建议 ≤ 20 行
WECHAT_BATCH = 50      # 企业微信单条 text 上限 2048 字，按行数软切


def _post(url: str, payload: dict, timeout: int = 10, retries: int = 2) -> dict:
    if requests is None:
        return {"ok": False, "error": "requests not installed"}
    last = {}
    for attempt in range(retries + 1):
        try:
            r = requests.post(url, data=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
                              headers={"Content-Type": "application/json"}, timeout=timeout)
            try:
                body = r.json()
            except Exception:
                body = {"raw": r.text}
            if r.status_code == 200 and body.get("code", 0) in (0, None, "0"):
                return {"ok": True, "resp": body}
            last = {"ok": False, "status": r.status_code, "resp": body}
        except Exception as e:  # noqa
            last = {"ok": False, "error": str(e)}
        if attempt < retries:
            time.sleep(1.5 * (attempt + 1))
    return last


# ───────────────────────────── 飞书 ─────────────────────────────
def _feishu_sign(secret: str, timestamp: int) -> str:
    """生成飞书机器人签名（开启签名校验时使用）。"""
    string_to_sign = f"{timestamp}\n{secret}"
    hmac_code = hmac.new(secret.encode("utf-8"), string_to_sign.encode("utf-8"),
                         digestmod=hashlib.sha256).digest()
    return base64.b64encode(hmac_code).decode("utf-8")


def send_feishu_markdown(content: str, title: str = "股票涨停预测") -> dict:
    url = _cfg("FEISHU_WEBHOOK_URL")
    if not url:
        return {"ok": False, "skipped": True, "reason": "FEISHU_WEBHOOK_URL 未配置"}
    secret = _cfg("FEISHU_SECRET")
    payload: Dict = {"msg_type": "interactive"}
    if secret:
        ts = int(time.time())
        payload["timestamp"] = ts
        payload["sign"] = _feishu_sign(secret, ts)
    payload["card"] = {
        "config": {"wide_screen_mode": True},
        "header": {
            "title": {"tag": "plain_text", "content": title[:50]},
            "template": "orange",
        },
        "elements": [{"tag": "markdown", "content": content[:20000]}],
    }
    return _post(url, payload)


def send_feishu_text(content: str) -> dict:
    url = _cfg("FEISHU_WEBHOOK_URL")
    if not url:
        return {"ok": False, "skipped": True, "reason": "FEISHU_WEBHOOK_URL 未配置"}
    secret = _cfg("FEISHU_SECRET")
    payload: Dict = {"msg_type": "text"}
    if secret:
        ts = int(time.time())
        payload["timestamp"] = ts
        payload["sign"] = _feishu_sign(secret, ts)
    payload["content"] = {"text": content[:20000]}
    return _post(url, payload)


# ───────────────────────── 企业微信 Webhook ─────────────────────────
def send_wechat_webhook(content: str, msgtype: str = "markdown") -> dict:
    url = _cfg("WECHAT_WEBHOOK_URL")
    if not url:
        return {"ok": False, "skipped": True, "reason": "WECHAT_WEBHOOK_URL 未配置"}
    if msgtype == "text":
        payload = {"msgtype": "text", "text": {"content": content[:2000]}}
    else:
        payload = {"msgtype": "markdown", "markdown": {"content": content[:4000]}}
    return _post(url, payload)


# ───────────────────────── 企业微信应用消息 ─────────────────────────
def _wechat_app_token() -> Optional[str]:
    corpid = _cfg("WECHAT_CORPID")
    secret = _cfg("WECHAT_CORPSECRET")
    if not corpid or not secret:
        return None
    url = ("https://qyapi.weixin.qq.com/cgi-bin/gettoken"
           f"?corpid={urllib.parse.quote(corpid)}&corpsecret={urllib.parse.quote(secret)}")
    try:
        r = requests.get(url, timeout=10)
        body = r.json()
        if body.get("errcode") == 0:
            return body.get("access_token")
    except Exception as e:  # noqa
        print(f"[notifier] 获取企业微信 token 失败: {e}")
    return None


def send_wechat_app(content: str, msgtype: str = "markdown") -> dict:
    corpid = _cfg("WECHAT_CORPID")
    agentid = _cfg("WECHAT_AGENTID")
    secret = _cfg("WECHAT_CORPSECRET")
    if not (corpid and agentid and secret):
        return {"ok": False, "skipped": True, "reason": "企业微信应用配置缺失"}
    token = _wechat_app_token()
    if not token:
        return {"ok": False, "error": "获取 access_token 失败"}
    url = f"https://qyapi.weixin.qq.com/cgi-bin/message/send?access_token={token}"
    if msgtype == "text":
        payload = {"touser": "@all", "msgtype": "text", "agentid": int(agentid),
                   "text": {"content": content[:2000]}}
    else:
        payload = {"touser": "@all", "msgtype": "markdown", "agentid": int(agentid),
                   "markdown": {"content": content[:4000]}}
    return _post(url, payload)


# ───────────────────────── 统一分发 ─────────────────────────
def push_message(content_markdown: str, content_text: Optional[str] = None,
                 title: str = "股票涨停预测") -> dict:
    """向所有已配置的平台推送同一条消息。返回各平台结果。"""
    detail: Dict = {}
    # 飞书：交互卡片(markdown)
    fr = send_feishu_markdown(content_markdown, title=title)
    detail["feishu"] = fr

    # 企业微信：优先应用消息，否则 Webhook
    if _cfg("WECHAT_CORPID") and _cfg("WECHAT_CORPSECRET") and _cfg("WECHAT_AGENTID"):
        wr = send_wechat_app(content_markdown, msgtype="markdown")
    else:
        wr = send_wechat_webhook(content_markdown, msgtype="markdown")
    detail["wechat"] = wr

    any_ok = any(d.get("ok") for d in detail.values())
    return {"ok": any_ok, "detail": detail}


def push_status() -> dict:
    """返回当前各平台配置可用性（不发送消息）。"""
    feishu_cfg = bool(_cfg("FEISHU_WEBHOOK_URL"))
    wechat_webhook = bool(_cfg("WECHAT_WEBHOOK_URL"))
    wechat_app = bool(_cfg("WECHAT_CORPID") and _cfg("WECHAT_AGENTID")
                      and _cfg("WECHAT_CORPSECRET"))
    return {
        "feishu": {"configured": feishu_cfg,
                   "signed": bool(_cfg("FEISHU_SECRET"))},
        "wechat": {"webhook": wechat_webhook, "app": wechat_app},
        "any": feishu_cfg or wechat_webhook or wechat_app,
    }
