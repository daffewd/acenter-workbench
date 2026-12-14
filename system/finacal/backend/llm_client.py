# -*- coding: utf-8 -*-
"""LLM 客户端（工作台版）——原来这里 import 的是兄弟项目 personal/control_center/llm_client.py，
那份客户端把渠道和密钥硬编码在代码里，已经退役。

现在改成直接读工作台的统一配置 data/setting/llm.json：
- 渠道清单 = llm.json 的 providers
- 本应用用哪个渠道+模型 = llm.json 的 apps.finacal（在「设置 → 模型配置 → 应用模型分配」里选），
  没单独分配就回落 default_provider
- 每次调用都重新读文件，所以设置页改完立即生效，不用重启金融看板

对外保持与原 llm_client 相同的公开接口（chat / chat_stream / test_call / image_generate /
configure / PROVIDERS / DEFAULT_PROVIDER / BASE_URL / MODEL），调用方一行不用改。
"""
import json
import os
import time
import sys
import urllib.error
import urllib.request
from collections.abc import Mapping

# backend → system/finacal → system → gongzuotai
_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "..", ".."))
LLM_CFG = os.path.join(_ROOT, "data", "setting", "llm.json")
APP_ID = "finacal"
# 用量埋点记到哪个应用名下：默认本应用；media 用同一个客户端（install_into_globals），
# 由它自己声明成 "media"，否则媒体的消耗会算到金融看板头上。
USAGE_APP = APP_ID

# 工作台用量埋点（system/setting/llm_usage.py）：记账失败不影响行情/简报本身
try:
    if _ROOT not in sys.path:
        sys.path.insert(0, _ROOT)
    from system.setting.llm_usage import record_resp as _usage_record
except Exception:                                        # pragma: no cover
    _usage_record = None

DEFAULT_TIMEOUT = 120
DEFAULT_RETRIES = 2
RETRY_BACKOFF = 1.5

# configure() 写进来的临时覆盖（保留原接口语义：进程内临时改渠道/模型）
_OVERRIDE = {}


def _load():
    """读工作台统一配置。文件坏了就抛，让调用方的 502 带上真实原因。"""
    with open(LLM_CFG, "r", encoding="utf-8") as f:
        cfg = json.load(f)
    return cfg if isinstance(cfg, dict) else {}


class _LiveProviders(Mapping):
    """PROVIDERS 的替身：每次访问都实时读 llm.json，别把配置钉死在 import 那一刻。"""

    def _all(self):
        return _load().get("providers") or {}

    def __getitem__(self, key):
        return self._all()[key]

    def __iter__(self):
        return iter(self._all())

    def __len__(self):
        return len(self._all())


PROVIDERS = _LiveProviders()


def current_target():
    """本应用当前该用的 (provider, model, provider_cfg)。

    优先 configure() 的进程内覆盖 → apps.finacal → default_provider。
    找不到可用渠道时抛 RuntimeError（提示去设置页分配）。
    """
    cfg = _load()
    provs = cfg.get("providers") or {}
    assigned = (cfg.get("apps") or {}).get(APP_ID) or {}
    name = (_OVERRIDE.get("provider") or assigned.get("provider")
            or cfg.get("default_provider"))
    prov = provs.get(name)
    if not prov:
        raise RuntimeError("未配置可用渠道，请到工作台「设置 → 模型配置」为金融看板分配")
    model = _OVERRIDE.get("model") or assigned.get("model") or prov.get("model")
    if not model:
        raise RuntimeError("渠道 %s 没有可用模型，请到「设置 → 模型配置」选一个" % name)
    return name, model, prov


def target_chain():
    """本应用的渠道链：分配渠道打头，其后是 apps.finacal.fallback 里列的兜底渠道。

    为什么要链：上游是「整渠道级」故障，不是单次抖动。2026-11 实测
    apihub.agnes-ai.com / integrate.api.nvidia.com / api-inference.bitdeer.ai
    同时整段 TLS EOF（curl 直连也是 000），只有 developer.amd.com.cn 通。
    单个渠道挂了不该让整个功能不可用，所以给一条有序链，逐个试。

    返回 [(provider, model, provider_cfg), ...]；一个可用渠道都没有时抛 RuntimeError。
    """
    cfg = _load()
    provs = cfg.get("providers") or {}
    assigned = (cfg.get("apps") or {}).get(APP_ID) or {}
    primary = (_OVERRIDE.get("provider") or assigned.get("provider")
               or cfg.get("default_provider"))
    names = [primary]
    for n in (assigned.get("fallback") or []):
        if n not in names:
            names.append(n)
    chain, seen = [], set()
    for n in names:
        prov = provs.get(n)
        if not n or n in seen or not isinstance(prov, dict):
            continue
        seen.add(n)
        if n == primary:
            model = _OVERRIDE.get("model") or assigned.get("model") or prov.get("model")
        else:
            model = prov.get("model")
        if not model:
            continue
        chain.append((n, model, prov))
    if not chain:
        raise RuntimeError("未配置可用渠道，请到工作台「设置 → 模型配置」为金融看板分配")
    return chain


def chat_chain(messages, temperature=0.7, max_tokens=1000, timeout=DEFAULT_TIMEOUT,
               retries=0, validate=None, source="chain", **extra):
    """按 target_chain() 顺序逐个渠道试，第一个「有内容且通过 validate」的结果即返回。

    validate(text) 用来判定内容是否可用（比如要求结尾有免责声明，缺了说明被 max_tokens 截断）。
    返回 (text, provider_name)。全部渠道失败时抛 RuntimeError，消息里带上各渠道的失败原因。
    """
    errs = []
    for name, model, prov in target_chain():
        try:
            payload = {"model": model, "messages": messages,
                       "temperature": temperature, "max_tokens": max_tokens}
            payload.update({k: v for k, v in extra.items() if v is not None})
            _t0 = time.time()
            resp = _post(prov, "/chat/completions", payload, timeout, retries)
            data = json.loads(resp.read().decode("utf-8", "replace"))
            if _usage_record:
                _usage_record(USAGE_APP, name, model, data, _t0, source=source)
            choices = data.get("choices") or []
            if not choices:
                raise RuntimeError("上游未返回内容")
            txt = _text_of(choices[0]).strip()
            if not txt:
                raise RuntimeError("上游返回空文本")
            if validate is not None and not validate(txt):
                raise RuntimeError("内容不完整（疑似被 max_tokens 截断）")
            return txt, name
        except Exception as e:
            errs.append("%s: %s" % (name, str(e)[:160]))
    raise RuntimeError("所有模型渠道都失败（%s）" % "；".join(errs))


def _resolve(provider=None, model=None):
    """把调用方传入的 provider/model 补全成 (provider, model, provider_cfg)。

    只传渠道、没传模型时：如果正好是设置页分配给本应用的那个渠道，就用分配的模型
    （否则会退回渠道的全局默认模型，等于把分配悄悄忽略掉）。
    """
    if not provider:
        return current_target()
    prov = (_load().get("providers") or {}).get(provider)
    if not prov:
        raise RuntimeError("未知渠道: %s" % provider)
    if not model:
        try:
            cur_name, cur_model, _ = current_target()
            if cur_name == provider:
                model = cur_model
        except Exception:
            pass
    return provider, (model or prov.get("model")), prov


def _headers(prov):
    """User-Agent 必须带：bitdeer 挂在 Cloudflare 后面，urllib 默认 UA 会被拦成 403（1010）。"""
    return {"Content-Type": "application/json",
            "Authorization": "Bearer " + (prov.get("api_key") or ""),
            "Accept": "*/*",
            "User-Agent": "gongzuotai-finacal/1.0"}


def _post(prov, path, payload, timeout=DEFAULT_TIMEOUT, retries=DEFAULT_RETRIES,
          stream=False):
    """POST 到上游，返回 urllib 的 response（stream=True 时由调用方逐行读）。"""
    url = (prov.get("base_url") or "").rstrip("/") + path
    body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    last = None
    for i in range(retries + 1):
        req = urllib.request.Request(url, data=body, headers=_headers(prov),
                                     method="POST")
        try:
            return urllib.request.urlopen(req, timeout=timeout)
        except urllib.error.HTTPError as e:
            detail = ""
            try:
                detail = e.read().decode("utf-8", "replace")[:400]
            except Exception:
                pass
            last = RuntimeError("上游 HTTP %s：%s" % (e.code, detail or e.reason))
            if e.code < 500:            # 4xx 是请求本身有问题，重试没意义
                raise last
        except Exception as e:
            last = RuntimeError("%s: %s" % (type(e).__name__, e))
        if i < retries:
            time.sleep(RETRY_BACKOFF ** i)
    raise last


def _text_of(choice, with_reasoning=False):
    msg = (choice or {}).get("message") or {}
    txt = msg.get("content") or ""
    if with_reasoning:
        rsn = msg.get("reasoning_content") or msg.get("reasoning") or ""
        if rsn:
            txt = "【思考】\n%s\n\n【回答】\n%s" % (rsn.strip(), txt)
    return txt


def chat(messages, model=None, provider=None, temperature=0.7, max_tokens=1000,
         timeout=DEFAULT_TIMEOUT, retries=DEFAULT_RETRIES, with_reasoning=False,
         source="chat", **extra):
    """非流式对话，返回文本。

    source 只用于用量埋点（区分「同一应用里的哪个任务」），不会发给上游。
    """
    pname, model, prov = _resolve(provider, model)
    payload = {"model": model, "messages": messages,
               "temperature": temperature, "max_tokens": max_tokens}
    payload.update({k: v for k, v in extra.items() if v is not None})
    _t0 = time.time()
    resp = _post(prov, "/chat/completions", payload, timeout, retries)
    data = json.loads(resp.read().decode("utf-8", "replace"))
    if _usage_record:
        _usage_record(USAGE_APP, pname or "", model, data, _t0, source=source)
    choices = data.get("choices") or []
    if not choices:
        raise RuntimeError("上游未返回内容：%s" % json.dumps(data, ensure_ascii=False)[:300])
    return _text_of(choices[0], with_reasoning)


def chat_stream(messages, model=None, provider=None, temperature=0.7,
                max_tokens=1000, timeout=DEFAULT_TIMEOUT, on_token=None,
                with_reasoning=False, **extra):
    """流式对话：每收到一段就回调 on_token(text, kind)，kind 为 'content' 或 'reason'。
    返回拼好的完整正文。"""
    _, model, prov = _resolve(provider, model)
    payload = {"model": model, "messages": messages, "stream": True,
               "temperature": temperature, "max_tokens": max_tokens}
    payload.update({k: v for k, v in extra.items() if v is not None})
    resp = _post(prov, "/chat/completions", payload, timeout, retries=0)
    parts = []
    for raw in resp:
        line = raw.decode("utf-8", "replace").strip()
        if not line.startswith("data:"):
            continue
        chunk = line[5:].strip()
        if not chunk or chunk == "[DONE]":
            continue
        try:
            delta = ((json.loads(chunk).get("choices") or [{}])[0].get("delta") or {})
        except Exception:
            continue
        rsn = delta.get("reasoning_content") or delta.get("reasoning")
        if rsn and with_reasoning and on_token:
            on_token(rsn, "reason")
        txt = delta.get("content")
        if txt:
            parts.append(txt)
            if on_token:
                on_token(txt, "content")
    return "".join(parts)


def test_call(provider=None, model=None, prompt="用一句话介绍你自己",
              timeout=60):
    """连通性自测，返回 {ok, provider, model, reply/error, ms}。"""
    t0 = time.time()
    name = provider
    try:
        name, model, _ = _resolve(provider, model)
        reply = chat([{"role": "user", "content": prompt}], model=model,
                     provider=name, max_tokens=200, timeout=timeout, retries=0,
                     source="probe")
        return {"ok": True, "provider": name, "model": model, "reply": reply,
                "ms": int((time.time() - t0) * 1000)}
    except Exception as exc:
        return {"ok": False, "provider": name, "model": model,
                "error": str(exc), "ms": int((time.time() - t0) * 1000)}


def image_generate(prompt, model="agnes-image-2.1-flash", provider="agnes", n=1,
                   size="1024x1024", timeout=180):
    """文生图，返回图片 URL 列表（走 OpenAI 兼容的 /images/generations）。"""
    _, model, prov = _resolve(provider, model)
    payload = {"model": model, "prompt": prompt, "n": n, "size": size}
    resp = _post(prov, "/images/generations", payload, timeout, retries=0)
    data = json.loads(resp.read().decode("utf-8", "replace"))
    urls = []
    for item in data.get("data") or []:
        u = item.get("url") or item.get("b64_json")
        if u:
            urls.append(u)
    if not urls:
        raise RuntimeError("上游未返回图片：%s" % json.dumps(data, ensure_ascii=False)[:300])
    return urls


def configure(provider=None, model=None, base_url=None, api_key=None, **_):
    """兼容原接口：进程内临时切换渠道/模型（不写文件）。
    base_url / api_key 由工作台统一管理，这里只接受但不再生效。"""
    if provider:
        _OVERRIDE["provider"] = provider
    if model:
        _OVERRIDE["model"] = model


# 兼容原模块的两个全局量（import 时的快照，仅供展示用；真实取值走 current_target()）
try:
    _n, MODEL, _p = current_target()
    BASE_URL = _p.get("base_url", "")
    DEFAULT_PROVIDER = _n
except Exception:
    MODEL, BASE_URL, DEFAULT_PROVIDER = "", "", ""


def install_into_globals(ns, app_id=None):
    """把 LLM 调用函数与默认配置以 media 后端期望的名字注入目标命名空间。

    media 的 server.py 调用 `_install_bai_llm(globals())`，而各 server_module
    经 `exec(code, globals())` 共享 server.py 的全局命名空间，因此注入一次即可被
    glm_hotspot_publish / reddit_growth 等模块直接调用。

    glm_hotspot_publish 自带 call_bai_chat / call_agnes_chat 的函数体内
    `return chat(...)`，运行时依赖全局的 `chat` / `chat_stream` / `test_call`
    与 `BAI_MODEL_DEFAULT` / `AGNES_MODEL_DEFAULT`，这些必须在此注入；
    call_glm_chat 内部则是 `from llm_client import chat` 局部导入，不依赖全局 chat。

    用 setdefault 不覆盖目标已有定义（如各模块自带的 call_* 函数），向后兼容。
    """
    global USAGE_APP
    if app_id:
        USAGE_APP = str(app_id)          # 共用本客户端的应用（media）在这里声明自己的名字
    try:
        _agnes_model = MODEL  # 当前分配给本应用的默认模型（多为 agnes-*）
    except Exception:
        _agnes_model = ""
    aliases = {
        # 核心：glm_hotspot_publish 自带 call_bai_chat / call_agnes_chat 运行时依赖
        "chat": chat,
        "chat_stream": chat_stream,
        "test_call": test_call,
        # 默认模型 / 渠道常量
        "BAI_API_BASE_URL": BASE_URL,
        "BAI_MODEL_DEFAULT": MODEL,
        "AGNES_MODEL_DEFAULT": _agnes_model,
        "DEFAULT_PROVIDER": DEFAULT_PROVIDER,
        # 兼容别名（目标已自带同名函数时 setdefault 不覆盖）
        "call_glm_chat": chat,
        "call_glm_chat_stream": chat_stream,
        "call_bai_chat": chat,
        "call_bai_chat_stream": chat_stream,
        "call_agnes_chat": chat,
        "test_bai_chat": test_call,
    }
    for _name, _fn in aliases.items():
        ns.setdefault(_name, _fn)
