# -*- coding: utf-8 -*-
"""LLM 薄封装 —— 只用工作台自己的 llm.json 配好的渠道。

调用范式照抄 system/wool/llm.py（README 铁律 6「副本不共享」：每个子应用自带一份
LLM 客户端，不跨应用 import，避免踩别人的依赖与路径）。本文件额外支持**视觉**
调用（OpenAI 兼容的 content 图文数组），并按「显式指定 → llm.json 绑定 → 内置候选」
三级候选链依次回退。

不硬编码 Key，不读环境变量配渠道。
"""
import base64
import io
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

# 部分渠道挂在 Cloudflare 后面，默认 urllib UA 会被 403
_UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
       "(KHTML, like Gecko) Chrome/124.0 Safari/537.36")

# 图片最大边长与最大字节数：视觉模型对超大图会慢且贵，先在前端/后端压一遍
MAX_IMAGE_EDGE = 1280
MAX_IMAGE_BYTES = 3 * 1024 * 1024


class LlmError(RuntimeError):
    """模型调用失败（未配置 / 上游报错 / 返回为空）。"""


# ══════════════════════════════════════════════════════════════════════════════
# 配置
# ══════════════════════════════════════════════════════════════════════════════
def load_config():
    try:
        with open(LLM_JSON, "r", encoding="utf-8") as fh:
            return json.load(fh)
    except Exception as exc:
        raise LlmError("读取模型配置失败：%s" % exc) from exc


def _chain(cfg, app):
    """返回 [(provider_name, model, provider_cfg)]：主渠道 + fallback 链。"""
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


def target(app="foodsafe"):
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


# ══════════════════════════════════════════════════════════════════════════════
# 文本对话
# ══════════════════════════════════════════════════════════════════════════════
def _post(url, payload, provider, timeout):
    req = urllib.request.Request(
        url, data=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
        headers={"Content-Type": "application/json",
                 "Authorization": "Bearer " + provider.get("api_key", ""),
                 "User-Agent": _UA},
        method="POST")
    with _OPENER.open(req, timeout=timeout) as resp:
        return json.loads(resp.read().decode("utf-8", "replace"))


# 瞬时错误：网关抖动、限流、上游超时。这些原地重试比立刻换渠道划算 ——
# 实测 amd 网关偶发 502，换渠道反而是空跑（别的渠道可能没余额/不可达）。
TRANSIENT_CODES = {408, 425, 429, 500, 502, 503, 504}


def _is_transient(exc):
    if isinstance(exc, urllib.error.HTTPError):
        return exc.code in TRANSIENT_CODES
    return isinstance(exc, (urllib.error.URLError, TimeoutError, ConnectionError, OSError))


def _post_retry(url, payload, provider, timeout, attempts=2, backoff=1.2):
    """带瞬时重试的 POST。最后一次失败时把异常抛出去。"""
    last = None
    for i in range(max(1, attempts)):
        try:
            return _post(url, payload, provider, timeout)
        except Exception as exc:              # noqa: BLE001
            last = exc
            if not _is_transient(exc) or i == attempts - 1:
                raise
            time.sleep(backoff * (i + 1))
    raise last


def _extract_text(data):
    """从 OpenAI 兼容响应里取文本。

    兼容三种 content 形态：
      1. 字符串（绝大多数渠道）
      2. 分片数组 [{"type":"text","text":"..."}]（部分网关/OpenRouter 的多模态回复）
      3. content 为空但有 reasoning_content
    """
    choices = data.get("choices") or []
    if not choices:
        return ""
    message = choices[0].get("message") or {}
    content = message.get("content")
    if isinstance(content, list):
        parts = []
        for chunk in content:
            if isinstance(chunk, dict):
                text = chunk.get("text") or chunk.get("content") or ""
                if isinstance(text, str) and text.strip():
                    parts.append(text)
            elif isinstance(chunk, str):
                parts.append(chunk)
        content = "".join(parts)
    if isinstance(content, str) and content.strip():
        return content
    return message.get("reasoning_content") or ""


def chat(messages, app="foodsafe", temperature=0.2, max_tokens=2000, timeout=120):
    """调用文本模型，返回文本。失败抛 LlmError（已尝试过整条回退链）。"""
    cfg = load_config()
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
            data = _post_retry(url, payload, prov, timeout)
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
        text = _extract_text(data)
        if not text.strip():
            errors.append("%s: 返回内容为空" % name)
            continue
        return text
    raise LlmError("模型调用失败：" + "；".join(errors))


def chat_json(messages, app="foodsafe", temperature=0.1, max_tokens=2000, timeout=180):
    """调用文本模型并解析 JSON。模型偶发多话时做一次括号提取兜底。"""
    raw = chat(messages, app=app, temperature=temperature,
               max_tokens=max_tokens, timeout=timeout)
    return parse_json(raw), raw


# ══════════════════════════════════════════════════════════════════════════════
# 视觉
# ══════════════════════════════════════════════════════════════════════════════
# 内置视觉候选：llm.json 里没给 foodsafe_vision 分配时按这个顺序试。
# 顺序按「本机实测主机可达」排（2026-12-14）：
#   amd / internai / openrouter / bigmodel / bitdeer 主机可达；
#   agnes / nv / bai / tokenharbor / aihubmix 在本机 TLS 握手被重置（UNEXPECTED_EOF），
#   放最后 —— 仍保留，换网络环境时它们可能又能用了。
VISION_CANDIDATES = [
    ("amd", "MiniCPM-V-4.7-35B-A3B"),
    ("internai", "internvl-latest"),
    ("openrouter", "nvidia/nemotron-3.5-super-vl:free"),
    ("openrouter", "google/gemma-4-26b-a4b-it:free"),
    ("bigmodel", "glm-4.5v"),
    ("bitdeer", "nvidia/NVIDIA-Nemotron-3.5-Super-VL-120B-A12B"),
    ("agnes", "agnes-image-2.5-flash"),
    ("nv", "meta/llama-3.2-90b-vision-instruct"),
    ("bai", "deepseek-v4-flash-vision-exp"),
]


def vision_candidates(app="foodsafe_vision", want_provider="", want_model=""):
    """三级候选链：显式指定 → llm.json 绑定 → 内置候选。只保留配了 Key 的渠道。"""
    cfg = load_config()
    providers = cfg.get("providers") or {}
    assigned = (cfg.get("apps") or {}).get(app) or {}
    raw = [(want_provider, want_model),
           (assigned.get("provider"), assigned.get("model"))]
    raw.extend(VISION_CANDIDATES)
    seen = set()
    out = []
    for prov_name, model in raw:
        if not prov_name or not model:
            continue
        if (prov_name, model) in seen:
            continue
        seen.add((prov_name, model))
        prov = providers.get(prov_name)
        if not prov or not prov.get("api_key") or not prov.get("base_url"):
            continue
        out.append((prov_name, model, prov))
    return out


def vision_chat(data_url, prompt, app="foodsafe_vision", want_provider="", want_model="",
                temperature=0.1, max_tokens=3000, timeout=180, attempts=3):
    """把图片（data URL）与提示词发给视觉模型，返回文本。

    请求体与普通 chat/completions 同源，仅 content 为图文数组。
    失败时按候选链逐个重试；单个渠道内部还会做瞬时重试（网关 502 这类抖动），
    全部失败抛 LlmError。
    """
    cands = vision_candidates(app=app, want_provider=want_provider, want_model=want_model)
    if not cands:
        raise LlmError("没有已配置 Key 的视觉模型渠道（请在设置 → 模型配置里给 "
                       "「%s」分配）" % app)

    errors = []
    for name, model, prov in cands:
        url = prov["base_url"].rstrip("/") + "/chat/completions"
        payload = {
            "model": model,
            "messages": [{"role": "user", "content": [
                {"type": "image_url", "image_url": {"url": data_url}},
                {"type": "text", "text": prompt},
            ]}],
            "temperature": temperature,
            "max_tokens": max_tokens,
            "stream": False,
        }
        t0 = time.time()
        try:
            data = _post_retry(url, payload, prov, timeout, attempts=attempts)
        except urllib.error.HTTPError as exc:
            raw = ""
            try:
                raw = exc.read().decode("utf-8", "replace")[:200]
            except Exception:
                pass
            msg = "HTTP %s：%s" % (exc.code, raw or exc.reason)
            errors.append("%s/%s: %s" % (name, model, msg))
            _record(app, name, model, None, t0, False, msg)
            continue
        except Exception as exc:
            msg = "%s: %s" % (type(exc).__name__, exc)
            errors.append("%s/%s: %s" % (name, model, msg))
            _record(app, name, model, None, t0, False, msg)
            continue

        _record(app, name, model, data, t0, True, "")
        text = _extract_text(data)
        if not text.strip():
            errors.append("%s/%s: 返回内容为空" % (name, model))
            continue
        return text, {"provider": name, "model": model}

    raise LlmError("视觉识别失败：" + "；".join(errors))


def vision_chat_json(data_url, prompt, app="foodsafe_vision", **kw):
    """视觉识别 + JSON 解析，返回 (dict, 原始文本, 用到的渠道)。"""
    raw, used = vision_chat(data_url, prompt, app=app, **kw)
    return parse_json(raw), raw, used


# ══════════════════════════════════════════════════════════════════════════════
# 图片处理
# ══════════════════════════════════════════════════════════════════════════════
def normalize_image(data_url, max_edge=MAX_IMAGE_EDGE, max_bytes=MAX_IMAGE_BYTES):
    """把前端传来的 data URL 压到合适大小，返回新的 data URL。

    Pillow 存在就等比缩边长 + 转 JPEG；没有就原样返回（只做体积上限校验）。
    压缩不是必须，但超大图会拖慢视觉模型并可能超出部分渠道限制。
    """
    if not isinstance(data_url, str) or not data_url.startswith("data:"):
        raise LlmError("图片格式不对（需要 data:image/...;base64,）")
    head, _, b64 = data_url.partition(",")
    if not b64:
        raise LlmError("图片数据为空")
    if not head.startswith("data:image/"):
        raise LlmError("只支持图片 data URL")
    try:
        raw = base64.b64decode(b64, validate=False)
    except Exception as exc:
        raise LlmError("图片 base64 解码失败：%s" % exc) from exc
    if not raw:
        raise LlmError("图片数据为空")
    if len(raw) > 12 * 1024 * 1024:
        raise LlmError("图片太大（超过 12MB），请压缩后再传")

    try:
        from PIL import Image
    except Exception:
        if len(raw) > max_bytes:
            raise LlmError("图片过大（%.1fMB）且本机缺少 Pillow 无法压缩"
                           % (len(raw) / 1048576.0))
        return data_url

    try:
        img = Image.open(io.BytesIO(raw))
        img = img.convert("RGB")
        w, h = img.size
        if max(w, h) > max_edge:
            scale = max_edge / float(max(w, h))
            img = img.resize((max(1, int(w * scale)), max(1, int(h * scale))),
                             Image.LANCZOS)
        buf = io.BytesIO()
        quality = 82
        img.save(buf, format="JPEG", quality=quality, optimize=True)
        data = buf.getvalue()
        while len(data) > max_bytes and quality > 40:
            quality -= 12
            buf = io.BytesIO()
            img.save(buf, format="JPEG", quality=quality, optimize=True)
            data = buf.getvalue()
        return "data:image/jpeg;base64," + base64.b64encode(data).decode("ascii")
    except LlmError:
        raise
    except Exception as exc:
        # 压缩失败不致命：原图能用就用原图
        return data_url


# ══════════════════════════════════════════════════════════════════════════════
# 解析
# ══════════════════════════════════════════════════════════════════════════════
def parse_json(raw):
    """从模型输出里抠出 JSON 对象/数组。"""
    if isinstance(raw, (dict, list)):
        return raw
    text = (raw or "").strip()
    if not text:
        return {}
    if text.startswith("```"):
        parts = text.split("```")
        for part in parts:
            body = part.strip()
            if body.startswith("json"):
                body = body[4:].strip()
            if body.startswith("{") or body.startswith("["):
                text = body
                break
    try:
        return json.loads(text)
    except Exception:
        pass
    for opener, closer in (("{", "}"), ("[", "]")):
        start = text.find(opener)
        if start < 0:
            continue
        depth = 0
        in_str = False
        esc = False
        for i in range(start, len(text)):
            ch = text[i]
            if in_str:
                if esc:
                    esc = False
                elif ch == "\\":
                    esc = True
                elif ch == '"':
                    in_str = False
                continue
            if ch == '"':
                in_str = True
            elif ch == opener:
                depth += 1
            elif ch == closer:
                depth -= 1
                if depth == 0:
                    try:
                        return json.loads(text[start:i + 1])
                    except Exception:
                        break
    raise LlmError("模型返回的不是合法 JSON：%s" % text[:200])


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
