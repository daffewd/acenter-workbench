# -*- coding: utf-8 -*-
"""模型接入适配层（唯一的模型出口）—— 嵌入工作台后改为走 data/setting/llm.json。

原来是独立部署包，只认环境变量 `LLM_BASE_URL / LLM_API_KEY / LLM_MODEL`。
搬进工作台后统一收口：**先按「应用模型分配」读 llm.json 的 `apps.media_fetch`**
（可在工作台「设置 → 模型配置」里给「媒体抓取」单独指定渠道+模型），
读不到再退回 default_provider，最后才用环境变量（兼容老部署）。

上游调用复用 system/finacal/backend/llm_client.py：那里已经有
「渠道级故障逐个换渠道试」的链式逻辑、UA 绕过 Cloudflare、4xx 不重试等处理，
自己再写一套只会更容易挂。

对外接口与 standalone 版完全一致，业务侧零改动：
    chat(messages|prompt, ...) -> str
    chat_json(prompt|messages, ...) -> dict
    is_configured() -> bool
    LLMNotConfigured
"""
import json
import os
import re
import sys

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "..", "..", ".."))
LLM_CFG = os.path.join(ROOT, "data", "setting", "llm.json")
APP_ID = "media_fetch"

DEFAULT_TIMEOUT = 120
DEFAULT_MAX_TOKENS = 1600

# llm_client 在 system/finacal/backend/ 下（media 主服务也是这么找的）
_CLIENT_DIR = os.path.join(ROOT, "system", "finacal", "backend")


class LLMNotConfigured(RuntimeError):
    """没有可用的模型渠道。"""


def _client():
    """延迟导入工作台 LLM 客户端；导入失败返回 None（退回环境变量直连）。"""
    try:
        if _CLIENT_DIR not in sys.path:
            sys.path.insert(0, _CLIENT_DIR)
        import llm_client  # noqa: WPS433

        return llm_client
    except Exception:
        return None


def _load_cfg():
    try:
        with open(LLM_CFG, "r", encoding="utf-8") as fh:
            cfg = json.load(fh)
        return cfg if isinstance(cfg, dict) else {}
    except Exception:
        return {}


def chain():
    """本应用要依次尝试的 [(provider, model, provider_cfg), ...]。

    apps.media_fetch.provider → default_provider，之后跟 apps.media_fetch.fallback。
    """
    cfg = _load_cfg()
    provs = cfg.get("providers") or {}
    assigned = (cfg.get("apps") or {}).get(APP_ID) or {}
    primary = assigned.get("provider") or cfg.get("default_provider")
    names = [primary] + list(assigned.get("fallback") or [])
    out, seen = [], set()
    for name in names:
        if not name or name in seen:
            continue
        seen.add(name)
        prov = provs.get(name)
        if not isinstance(prov, dict) or not prov.get("base_url") or not prov.get("api_key"):
            continue
        model = (assigned.get("model") if name == primary else None) or prov.get("model")
        if not model:
            continue
        out.append((name, model, prov))
    return out


def describe():
    """给前端「模型管理」页展示：当前用哪个渠道/模型、有没有配好。"""
    try:
        items = chain()
    except Exception:
        items = []
    if items:
        name, model, _ = items[0]
        return {"ok": True, "source": "workbench", "provider": name, "model": model,
                "fallback": [n for n, _m, _p in items[1:]]}
    env = _env_target()
    if env:
        return {"ok": True, "source": "env", "provider": "env", "model": env["model"],
                "fallback": []}
    return {"ok": False, "source": "none", "provider": "", "model": "",
            "fallback": [], "message": "未配置模型：请到工作台「设置 → 模型配置 → 应用模型分配」为「媒体抓取」选一个渠道"}


def _env_target():
    base = str(os.environ.get("LLM_BASE_URL") or "").strip().rstrip("/")
    key = str(os.environ.get("LLM_API_KEY") or "").strip()
    model = str(os.environ.get("LLM_MODEL") or "").strip()
    if base and key and model:
        return {"base_url": base, "api_key": key, "model": model}
    return None


def is_configured():
    return bool(chain()) or bool(_env_target())


def _via_env(messages, temperature, max_tokens, timeout, response_format):
    import requests

    cfg = _env_target()
    if not cfg:
        raise LLMNotConfigured(
            "未配置模型：请到工作台「设置 → 模型配置 → 应用模型分配」为「媒体抓取」选一个渠道")
    payload = {"model": cfg["model"], "messages": messages,
               "temperature": temperature, "max_tokens": max_tokens}
    if response_format:
        payload["response_format"] = response_format
    resp = requests.post(cfg["base_url"] + "/chat/completions",
                         headers={"Authorization": "Bearer " + cfg["api_key"],
                                  "Content-Type": "application/json"},
                         json=payload, timeout=timeout)
    if resp.status_code >= 400:
        raise RuntimeError("模型接口返回 %s: %s" % (resp.status_code, resp.text[:200]))
    data = resp.json()
    choices = data.get("choices") or []
    if not choices:
        raise RuntimeError("模型接口没有返回 choices")
    return str((choices[0].get("message") or {}).get("content") or "")


def chat(messages=None, prompt=None, model=None, temperature=0.0, timeout=None,
         response_format=None, max_tokens=DEFAULT_MAX_TOKENS):
    """调用一次对话补全，返回纯文本。渠道链里第一个成功的结果即返回。"""
    client = _client()
    target = _env_target()
    items = chain()
    if not items and not target:
        raise LLMNotConfigured(
            "未配置模型：请到工作台「设置 → 模型配置 → 应用模型分配」为「媒体抓取」选一个渠道")
    if messages is None:
        messages = [{"role": "user", "content": prompt or ""}]
    extra = {}
    if response_format:
        extra["response_format"] = response_format

    errors = []
    if client is not None:
        for name, name_model, _prov in items:
            try:
                text = client.chat(messages, model=model or name_model, provider=name,
                                   temperature=temperature, max_tokens=max_tokens,
                                   timeout=timeout or DEFAULT_TIMEOUT, **extra)
                text = str(text or "").strip()
                if not text:
                    raise RuntimeError("上游返回空文本")
                return text
            except Exception as exc:  # noqa: BLE001
                errors.append("%s: %s" % (name, str(exc)[:160]))
    if target:
        try:
            return _via_env(messages, temperature, max_tokens, timeout or DEFAULT_TIMEOUT,
                            response_format)
        except LLMNotConfigured:
            raise
        except Exception as exc:  # noqa: BLE001
            errors.append("env: %s" % str(exc)[:160])
    raise RuntimeError("所有模型渠道都失败（%s）" % "；".join(errors))


def chat_json(prompt=None, messages=None, model=None, temperature=0.0, timeout=None,
              max_tokens=DEFAULT_MAX_TOKENS):
    """要求模型只输出 JSON，并解析成 Python 对象（解析失败重试一次）。"""
    suffix = u"\n\n只输出一个合法的 JSON，不要任何解释，不要使用代码块。"
    if messages is None:
        messages = [{"role": "user", "content": prompt or ""}]
    messages = [dict(item) for item in messages]
    messages[-1]["content"] = u"%s%s" % (messages[-1].get("content") or "", suffix)
    last_error = ""
    for _ in range(2):
        text = chat(messages=messages, model=model, temperature=temperature,
                    timeout=timeout, max_tokens=max_tokens)
        cleaned = re.sub(r"^```(?:json)?\s*|\s*```$", "", str(text).strip(), flags=re.I)
        try:
            return json.loads(cleaned)
        except Exception as exc:  # noqa: BLE001
            last_error = str(exc)
    raise RuntimeError("模型没有返回合法 JSON: %s" % last_error)
