# -*- coding: utf-8 -*-
"""从工作台账号库（:58003）取凭据。

设计约束（对齐 docs/wool_羊毛看板设计开发文档.md §1.4 合规红线）：
  * 羊毛看板自己的库里**不存任何密码**，只存 account_id 引用；
  * 需要连邮箱时，运行时到账号应用（sqlcipher 加密库）**只读取**一次，
    明文只在内存里过一遍，不落盘、不进日志、不进任何响应体；
  * 账号应用没起 → 明确报错，不静默失败。

用法:
    cred = accounts.get_credential("gmail")     # -> {"username":..., "password":..., "id":...}
"""
import json
import urllib.request

ACCOUNTS_API = "http://127.0.0.1:58003/api/accounts"
TIMEOUT = 10

# 本机 HTTP_PROXY 会把 127.0.0.1 也代理出去，必须空 ProxyHandler
_OPENER = urllib.request.build_opener(urllib.request.ProxyHandler({}))


class AccountError(RuntimeError):
    """账号库不可用或条目不存在。"""


def _get(url):
    try:
        with _OPENER.open(url, timeout=TIMEOUT) as resp:
            return json.loads(resp.read().decode("utf-8"))
    except Exception as exc:
        raise AccountError("账号应用不可用（%s）：%s" % (url, exc)) from exc


def list_accounts():
    """返回账号库全部条目（不含密码字段，调用方需要时自行取）。"""
    payload = _get(ACCOUNTS_API)
    return payload.get("items") or []


def get_account(name):
    """按 name 精确取一个条目（含 password）。大小写不敏感。"""
    want = (name or "").strip().lower()
    hits = [a for a in list_accounts() if str(a.get("name", "")).strip().lower() == want]
    if not hits:
        raise AccountError("账号库里没有名为 %r 的条目" % name)
    if len(hits) > 1:
        raise AccountError("账号库里 %r 匹配到 %d 条，请先改名去重" % (name, len(hits)))
    return hits[0]


def get_credential(name):
    """取某条目的连接凭据。返回 {"id","name","username","password"}。

    密码为空时抛 AccountError——不要拿空密码去撞服务端，那只会浪费一次限流配额。
    """
    acc = get_account(name)
    username = (acc.get("username") or "").strip()
    password = (acc.get("password") or "").strip()
    if not username or not password:
        raise AccountError("账号 %r 缺少用户名或密码" % name)
    return {
        "id": acc.get("id"),
        "name": acc.get("name"),
        "username": username,
        "password": password,
        "url": acc.get("url") or "",
        "note": acc.get("note") or "",
    }
