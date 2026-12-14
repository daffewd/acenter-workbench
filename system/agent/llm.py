# -*- coding: utf-8 -*-
"""LLM 收口：沿用工作台 data/setting/llm.json 的 provider 配置。

- 应用级分配优先取 apps.agent，没有就用 default_provider；
- 关闭方式：环境变量 AGENT_LLM=off；
- 任何失败都回退到规则回答，Agent 不会因为模型不可用而不响应。
"""
import json
import os
import re
import time
import urllib.error
import urllib.request

BASE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(os.path.dirname(BASE))
CONFIG = os.path.join(ROOT, "data", "setting", "llm.json")
_OPENER = urllib.request.build_opener(urllib.request.ProxyHandler({}))
_FAIL_UNTIL = [0.0]          # 连续失败后短暂熔断，避免每次聊天都等满超时
# 部分中转站会把「额度/充值」提示当成正文返回，这里识别后退回规则回答。
_ERROR_WORDS = ("prevent abuse", "recharge", "recharged", "insufficient",
                "quota", "rate limit", "exceeded", "billing", "free resources")


def _is_provider_error(text):
    if any("\u4e00" <= ch <= "\u9fff" for ch in text):
        return False
    low = text.lower()
    return any(w in low for w in _ERROR_WORDS)


def _cfg_from(cfg, name, pick):
    p = (cfg.get("providers") or {}).get(name)
    if not p or not p.get("api_key") or not p.get("base_url"):
        return None
    return {"provider": name, "base_url": p["base_url"].rstrip("/"),
            "api_key": p["api_key"], "model": pick.get("model") or p.get("model") or "",
            # 渠道单独指定代理（intern-ai 只放行境内 IP）；没配就走直连
            "proxy": (p.get("proxy") or "").strip()}


def resolve_all():
    """按 apps.agent 的 provider + fallback 顺序返回可用渠道（换渠道不用改代码）。"""
    if str(os.environ.get("AGENT_LLM") or "").lower() in ("off", "0", "false", "no"):
        return []
    if time.time() < _FAIL_UNTIL[0]:
        return []
    try:
        with open(CONFIG, "r", encoding="utf-8") as f:
            cfg = json.load(f)
    except Exception:                                          # noqa: BLE001
        return []
    pick = (cfg.get("apps") or {}).get("agent") or {}
    names = [pick.get("provider") or cfg.get("default_provider")]
    names += list(pick.get("fallback") or [])
    out = []
    for n in names:
        if n and all(c["provider"] != n for c in out):
            c = _cfg_from(cfg, n, pick)
            if c:
                out.append(c)
    # 上次成功的渠道排前面：默认渠道挂掉时不用每次都先等一轮超时
    if _LAST_GOOD[0] and time.time() < _LAST_GOOD[1]:
        out.sort(key=lambda c: 0 if c["provider"] == _LAST_GOOD[0] else 1)
    return out


def resolve():
    chain = resolve_all()
    return chain[0] if chain else None


def _opener_for(proxy):
    """默认直连；渠道配了 proxy 才走它（见 setting_api._llm_opener 的说明）。"""
    proxy = (proxy or "").strip()
    if not proxy:
        return _OPENER
    return urllib.request.build_opener(
        urllib.request.ProxyHandler({"http": proxy, "https": proxy}))


def available():
    return resolve() is not None


_LAST_GOOD = [None, 0.0]


def _post(messages, payload_extra, max_tokens, timeout, temperature):
    chain = resolve_all()
    if not chain:
        raise RuntimeError("LLM 未配置")
    last_exc = None
    for cfg in chain:
        body = {"model": cfg["model"], "messages": messages,
                "temperature": temperature, "max_tokens": max_tokens}
        body.update(payload_extra or {})
        req = urllib.request.Request(
            cfg["base_url"] + "/chat/completions",
            data=json.dumps(body, ensure_ascii=False).encode("utf-8"), method="POST",
            headers={"Content-Type": "application/json",
                     "Authorization": "Bearer " + cfg["api_key"]})
        try:
            with _opener_for(cfg.get("proxy")).open(req, timeout=timeout) as r:
                data = json.loads(r.read().decode("utf-8"))
        except Exception as exc:                               # noqa: BLE001
            last_exc = exc
            print("[agent] 渠道 %s 失败，试下一个：%s"
                  % (cfg["provider"], str(exc)[:90]), flush=True)
            continue
        choices = data.get("choices") or []
        if not choices:
            last_exc = RuntimeError("模型无返回")
            continue
        _LAST_GOOD[0] = cfg["provider"]
        _LAST_GOOD[1] = time.time() + 600
        return choices[0].get("message") or {}
    _FAIL_UNTIL[0] = time.time() + 180
    raise last_exc or RuntimeError("所有渠道均不可用")


def _reasoning_of(msg):
    """推理模型的思考过程字段并不统一（DeepSeek 用 reasoning_content，部分中转用 reasoning）。"""
    return str(msg.get("reasoning_content") or msg.get("reasoning") or "").strip()


def chat_meta(messages, max_tokens=380, timeout=10, temperature=0.3):
    """同 chat()，但一并带回模型的思考过程（没有就是空串）。"""
    msg = _post(messages, None, max_tokens, timeout, temperature)
    text = (msg.get("content") or "").strip()
    if text and _is_provider_error(text):
        _FAIL_UNTIL[0] = time.time() + 180
        raise RuntimeError("模型返回额度提示: %s" % text[:80])
    return {"content": text, "reasoning": _reasoning_of(msg)}


def chat(messages, max_tokens=380, timeout=10, temperature=0.3):
    return chat_meta(messages, max_tokens, timeout, temperature)["content"]


_INVOKE_RE = re.compile(r'invoke\s+name="([^"]+)"[^>]*>(.*?)</[^>]*invoke>', re.S)
_PARAM_RE = re.compile(r'parameter\s+name="([^"]+)"[^>]*>(.*?)</[^>]*parameter>', re.S)


def _raw_tool_markup(text):
    return "tool_calls" in (text or "") and "invoke name=" in (text or "")


def _parse_raw_tool_calls(text):
    """有的中转站/模型把工具调用当正文吐出来（DSML 标记），这里还原成标准 tool_calls。"""
    calls = []
    for i, m in enumerate(_INVOKE_RE.finditer(text or "")):
        args = {k: v.strip() for k, v in _PARAM_RE.findall(m.group(2) or "")}
        calls.append({"id": "raw_%d" % i, "type": "function",
                      "function": {"name": m.group(1),
                                   "arguments": json.dumps(args, ensure_ascii=False)}})
    return calls


def chat_tools(messages, tools, max_tokens=600, timeout=25, temperature=0.2):
    """带工具定义的一次调用：返回 {"content": str, "tool_calls": [...]}。

    不是所有中转站都支持 tools（有的直接 400），调用方要捕获异常退回纯文本。
    """
    msg = _post(messages, {"tools": tools, "tool_choice": "auto"},
                max_tokens, timeout, temperature)
    text = (msg.get("content") or "").strip()
    if text and _is_provider_error(text):
        _FAIL_UNTIL[0] = time.time() + 180
        raise RuntimeError("模型返回额度提示: %s" % text[:80])
    calls = msg.get("tool_calls") or []
    if not calls and _raw_tool_markup(text):
        calls = _parse_raw_tool_calls(text)
        if calls:
            return {"content": "", "tool_calls": calls,
                    "reasoning": _reasoning_of(msg)}
        raise RuntimeError("渠道返回了无法解析的工具标记")
    return {"content": text, "tool_calls": calls,
            "reasoning": _reasoning_of(msg)}


def describe():
    cfg = resolve()
    if not cfg:
        return {"ready": False, "provider": None, "model": None}
    return {"ready": True, "provider": cfg["provider"], "model": cfg["model"]}
