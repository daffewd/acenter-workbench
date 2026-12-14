# -*- coding: utf-8 -*-
"""LLM 薄封装 —— 只用工作台自己的 llm.json 配好的渠道。

为什么不用 finacal 的 llm_client：那是 finacal 自带 venv 的内部模块，跨应用 import
会踩依赖与路径问题（README §4 铁律 6「副本不共享」同类坑）。
调用范式照抄 todo / gongkao：读 llm.json → OpenAI 兼容 /chat/completions →
用量记 system/setting/llm_usage.py（工作台用量的唯一事实源）。

不硬编码 Key，不读环境变量配渠道。
"""
import json
import os
import sys
import time
import urllib.error
import urllib.request

BASE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(os.path.dirname(BASE))
SETTING_DIR = os.path.join(ROOT, "system", "setting")
LLM_JSON = os.path.join(ROOT, "data", "setting", "llm.json")

if SETTING_DIR not in sys.path:
    sys.path.insert(0, SETTING_DIR)
try:
    import llm_usage
except Exception:          # pragma: no cover - 用量统计挂掉不该影响主流程
    llm_usage = None

_OPENER = urllib.request.build_opener(urllib.request.ProxyHandler({}))

# 部分渠道挂在 Cloudflare 后面，默认 urllib UA 会被 403（见 setting_api._llm_headers 的注释）
_UA = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0 Safari/537.36"


class LlmError(RuntimeError):
    """模型调用失败（未配置 / 上游报错 / 返回为空）。"""


def load_config():
    try:
        with open(LLM_JSON, "r", encoding="utf-8") as fh:
            return json.load(fh)
    except Exception as exc:
        raise LlmError("读取模型配置失败：%s" % exc) from exc


def _chain(cfg, app):
    """返回 [(provider_name, model, provider_cfg)]，主渠道 + fallback 链。"""
    apps = cfg.get("apps") or {}
    assigned = apps.get(app) or {}
    names = []
    main = assigned.get("provider") or cfg.get("default_provider")
    if main:
        names.append(main)
    for name in (assigned.get("fallback") or []):
        if name and name not in names:
            names.append(name)
    providers = cfg.get("providers") or {}
    out = []
    for name in names:
        prov = providers.get(name)
        if not prov:
            continue
        model = assigned.get("model") or prov.get("model")
        if not model:
            continue
        out.append((name, model, prov))
    return out


def target(app="wool"):
    """返回 (provider, model, error)。"""
    try:
        cfg = load_config()
    except LlmError as exc:
        return "", "", str(exc)
    chain = _chain(cfg, app)
    if not chain:
        return "", "", ("未在设置 → 模型配置里给「%s」指定可用渠道"
                        "（apps.%s.provider），请先在设置页分配模型" % (app, app))
    name, model, prov = chain[0]
    if not prov.get("api_key"):
        return name, model, "渠道 %s 缺少 API Key" % name
    if not prov.get("base_url"):
        return name, model, "渠道 %s 缺少 base_url" % name
    return name, model, ""


def chat(messages, app="wool", temperature=0.2, max_tokens=2000, timeout=120):
    """调用模型，返回文本。失败抛 LlmError。"""
    try:
        cfg = load_config()
    except LlmError:
        raise
    chain = _chain(cfg, app)
    if not chain:
        raise LlmError("未在设置 → 模型配置里给「%s」指定可用渠道" % app)

    errors = []
    for name, model, prov in chain:
        if not prov.get("api_key") or not prov.get("base_url"):
            errors.append("%s: 配置不全" % name)
            continue
        url = prov["base_url"].rstrip("/") + "/chat/completions"
        payload = {"model": model, "messages": messages,
                   "temperature": temperature, "max_tokens": max_tokens, "stream": False}
        t0 = time.time()
        try:
            req = urllib.request.Request(
                url, data=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
                headers={"Content-Type": "application/json",
                         "Authorization": "Bearer " + prov.get("api_key", ""),
                         "User-Agent": _UA},
                method="POST")
            with _OPENER.open(req, timeout=timeout) as resp:
                data = json.loads(resp.read().decode("utf-8", "replace"))
        except urllib.error.HTTPError as exc:
            raw = ""
            try:
                raw = exc.read().decode("utf-8", "replace")[:200]
            except Exception:
                pass
            msg = "HTTP %s：%s" % (exc.code, raw or exc.reason)
            errors.append("%s: %s" % (name, msg))
            _record(app, name, model, None, t0, False, msg)
            continue
        except Exception as exc:
            msg = "%s: %s" % (type(exc).__name__, exc)
            errors.append("%s: %s" % (name, msg))
            _record(app, name, model, None, t0, False, msg)
            continue

        _record(app, name, model, data, t0, True, "")
        choices = data.get("choices") or []
        if not choices:
            errors.append("%s: 返回没有 choices" % name)
            continue
        message = choices[0].get("message") or {}
        text = message.get("content") or message.get("reasoning_content") or ""
        if not text.strip():
            errors.append("%s: 返回内容为空" % name)
            continue
        return text

    raise LlmError("模型调用失败：" + "；".join(errors))


def _record(app, provider, model, data, t0, ok, err):
    """记用量。失败不抛——用量统计不该反过来搞崩业务。"""
    if llm_usage is None:
        return
    try:
        llm_usage.init()
        usage = (data or {}).get("usage")
        llm_usage.record(app=app, provider=provider, model=model, usage=usage,
                         latency_ms=int((time.time() - t0) * 1000), ok=ok, err=err,
                         source="call")
    except Exception:
        pass
