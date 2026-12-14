# -*- coding: utf-8 -*-
"""帖子 AI 总结（只做「摘要 + 分类标签」，不含商业价值分析）。

输出写回 job["posts"][i]["ai_summary"]：
    {"status": "done", "summary": "...", "category": "...", "tags": ["..."]}

模型接入见 backend/llm_adapter.py（OpenAI 兼容接口，用环境变量配置）；
未配置模型时不报错，只是不产出摘要。
"""
import concurrent.futures as _cf
import copy
import hashlib as _hashlib
import json
import os
import threading
import time

from llm_adapter import LLMNotConfigured, chat_json as _llm_chat_json, is_configured as _llm_configured

INSIGHT_ENABLED = False          # 商业分析已从交付包移除，保留常量兼容旧引用
INSIGHT_WORKERS = max(1, int(os.environ.get("MIDEADATA_SUMMARY_WORKERS") or 3))
INSIGHT_MAX_PER_JOB = max(1, int(os.environ.get("MIDEADATA_SUMMARY_MAX") or 60))
INSIGHT_FINISH_WAIT = max(10, int(os.environ.get("MIDEADATA_SUMMARY_WAIT") or 120))

SUMMARY_CATEGORIES = ("产品/工具推荐", "求助提问", "经验分享", "行业资讯", "测评对比",
                      "教程攻略", "吐槽抱怨", "闲聊娱乐", "其他")

_LOCK = threading.Lock()
_STATE = {}      # job_id -> {key: {"status":..., "summary": {...}, "future": Future}}
_CACHE = {}      # digest -> (ts, summary)
_EXECUTOR = None
_EXECUTOR_WORKERS = None
_JOB_FLAGS = {}


def _cfg(key, default=""):
    try:
        getter = globals().get("get_setting")
        if callable(getter):
            return getter(key, default)
    except Exception:
        pass
    return default


def _cfg_bool(key, env_key, default="1"):
    raw = _cfg(key, "")
    if raw is None or str(raw).strip() == "":
        raw = os.environ.get(env_key, default)
    return str(raw).strip().lower() in ("1", "true", "yes", "on")


def _cfg_int(key, env_key, default):
    raw = _cfg(key, "")
    if raw is None or str(raw).strip() == "":
        raw = os.environ.get(env_key, "")
    try:
        return max(1, int(raw))
    except Exception:
        return default


def insight_enabled():
    """AI 总开关（页面「模型管理」可改）。"""
    return _cfg_bool("summary_enabled", "MIDEADATA_POST_SUMMARY", "1") and _llm_configured()


def insight_workers():
    return _cfg_int("insight_workers", "MIDEADATA_SUMMARY_WORKERS", INSIGHT_WORKERS)


def insight_max_per_job():
    return _cfg_int("insight_max_per_job", "MIDEADATA_SUMMARY_MAX", INSIGHT_MAX_PER_JOB)


def insight_llm_config():
    """兼容旧接口：交付包里只有「模型名」一项可配。"""
    return {"provider": "openai-compatible", "model": str(_cfg("llm_model", "") or os.environ.get("LLM_MODEL") or ""), "fallback_glm": False}


def insight_configure(job_id, enabled=None, summary=None):
    """登记任务级开关；enabled（商业分析）在交付包里恒为关闭。"""
    if not job_id:
        return
    with _LOCK:
        if enabled is None and summary is None:
            _JOB_FLAGS.pop(job_id, None)
            return
        entry = _JOB_FLAGS.get(job_id)
        if not isinstance(entry, dict):
            entry = {}
        entry["insight"] = False
        if summary is not None:
            entry["summary"] = bool(summary)
        _JOB_FLAGS[job_id] = entry


def insight_enabled_for(job_id, mode="summary"):
    if mode != "summary":
        return False
    if not insight_enabled():
        return False
    if not job_id:
        return True
    with _LOCK:
        entry = _JOB_FLAGS.get(job_id)
    if isinstance(entry, dict):
        return bool(entry.get("summary", True))
    return True


# 商业分析已移除，保留空实现避免旧的调用点报错
def insight_schedule(job_id, platform, posts, force=False):
    return None


def insight_attach(job_id, posts):
    return None


def insight_finish(job_id, platform, posts, timeout=None):
    return {"enabled": False, "reason": "commercial_analysis_removed"}


def insight_forget(job_id):
    with _LOCK:
        _STATE.pop(job_id, None)
        _JOB_FLAGS.pop(job_id, None)


def _executor():
    global _EXECUTOR, _EXECUTOR_WORKERS
    workers = insight_workers()
    with _LOCK:
        if _EXECUTOR is None or _EXECUTOR_WORKERS != workers:
            if _EXECUTOR is not None:
                try:
                    _EXECUTOR.shutdown(wait=False)
                except Exception:
                    pass
            _EXECUTOR = _cf.ThreadPoolExecutor(max_workers=workers, thread_name_prefix="post-summary")
            _EXECUTOR_WORKERS = workers
        return _EXECUTOR


def _key(post):
    if not isinstance(post, dict):
        return ""
    key = post.get("identity_key") or post.get("url") or post.get("id")
    if key:
        return str(key)
    raw = u"{}|{}".format(post.get("author") or "", (post.get("title") or "")[:80])
    return _hashlib.md5(raw.encode("utf-8")).hexdigest() if raw.strip("|") else ""


def _post_text(post):
    return (post.get("source_text") or post.get("snippet") or post.get("raw_text")
            or post.get("body") or post.get("content") or post.get("text")
            or post.get("caption") or post.get("description") or "")


def _ready(platform, post):
    if not isinstance(post, dict) or not _key(post):
        return False
    if not (post.get("title") or _post_text(post)):
        return False
    strategy = discovery_platform_strategy(platform)   # noqa: F821 （server 全局）
    if strategy.get("detail") and not post.get("detail_fetched"):
        return False
    return True


def _prompt(platform, post):
    title = (post.get("title") or "").strip()
    author = (post.get("author") or "").strip()
    body = _post_text(post)[:2000]
    comments = []
    for item in (post.get("comment_list") or [])[:5]:
        text = str((item or {}).get("text") or "").strip()
        if text:
            comments.append("- " + text[:120])
    return (
        u"阅读下面这条{platform}帖子，用中文做内容总结。\n"
        u"要求：\n"
        u"1. summary：3 句以内，说清这条帖子主要讲了什么（客观复述，不要评价）。\n"
        u"2. category：从这些里选最贴切的一个：{cats}。\n"
        u"3. tags：2~4 个主题标签，每个不超过 8 个字。\n"
        u"只输出 JSON，格式：{{\"summary\": \"...\", \"category\": \"...\", \"tags\": [\"...\"]}}\n\n"
        u"标题：{title}\n作者：{author}\n正文：{body}\n评论摘录：\n{comments}"
    ).format(platform=platform, cats=u"、".join(SUMMARY_CATEGORIES),
             title=title[:200], author=author[:60], body=body,
             comments=u"\n".join(comments) or u"（无）")


def _normalize(raw):
    if not isinstance(raw, dict):
        raise ValueError("模型返回的不是 JSON 对象")
    summary = str(raw.get("summary") or "").strip()
    category = str(raw.get("category") or "").strip()
    if category not in SUMMARY_CATEGORIES:
        category = "其他"
    tags = [str(x).strip()[:20] for x in (raw.get("tags") or []) if str(x).strip()][:5]
    return {"status": "done", "summary": summary, "category": category, "tags": tags}


def _push(job_id, key, summary):
    with DISCOVERY_JOBS_LOCK:      # noqa: F821 （server 全局）
        job = DISCOVERY_JOBS.get(job_id)   # noqa: F821
        if not job:
            return
        for post in (job.get("posts") or []):
            if _key(post) == key:
                post["ai_summary"] = copy.deepcopy(summary)


def _run_one(job_id, platform, post, key):
    started = time.time()
    digest = _hashlib.md5(u"summary|{}|{}".format(key, _post_text(post)[:400]).encode("utf-8")).hexdigest()
    cached = _CACHE.get(digest)
    if cached and time.time() - cached[0] < 86400:
        summary = copy.deepcopy(cached[1])
    else:
        try:
            summary = _normalize(_llm_chat_json(_prompt(platform, post)))
            _CACHE[digest] = (time.time(), copy.deepcopy(summary))
            if len(_CACHE) > 800:
                for old in sorted(_CACHE, key=lambda k: _CACHE[k][0])[:200]:
                    _CACHE.pop(old, None)
        except LLMNotConfigured as exc:
            summary = {"status": "skipped", "error": str(exc)}
        except Exception as exc:
            summary = {"status": "failed", "error": str(exc)[:160]}
            app_log("warn", "summary.failed", key=key[:80], error=str(exc)[:200])   # noqa: F821
    with _LOCK:
        entry = _STATE.get(job_id, {}).get(key)
        if entry is not None:
            entry["status"] = summary.get("status")
            entry["summary"] = summary
    _push(job_id, key, summary)
    app_log("info", "summary.done", key=key[:80], status=summary.get("status"),   # noqa: F821
            category=summary.get("category"), cost=round(time.time() - started, 1))


def summary_schedule(job_id, platform, posts, force=False):
    if not job_id or not posts or not insight_enabled_for(job_id, "summary"):
        return
    for post in posts:
        key = _key(post)
        if not key or not (force or _ready(platform, post)):
            continue
        with _LOCK:
            while len(_STATE) > 30 and job_id not in _STATE:
                _STATE.pop(next(iter(_STATE)), None)
            state = _STATE.setdefault(job_id, {})
            if key in state or len(state) >= insight_max_per_job():
                continue
            state[key] = {"status": "pending", "summary": {"status": "pending"}}
        snapshot = copy.deepcopy(post)
        state[key]["future"] = _executor().submit(_run_one, job_id, platform, snapshot, key)


def summary_attach(job_id, posts):
    if not job_id or not posts:
        return
    with _LOCK:
        state = _STATE.get(job_id) or {}
        for post in posts:
            entry = state.get(_key(post))
            if entry is not None and isinstance(post, dict):
                post["ai_summary"] = copy.deepcopy(entry["summary"])


def summary_finish(job_id, platform, posts, timeout=None):
    if not job_id or not insight_enabled_for(job_id, "summary"):
        return {"enabled": False}
    summary_schedule(job_id, platform, posts, force=True)
    with _LOCK:
        futures = [e["future"] for e in (_STATE.get(job_id) or {}).values() if e.get("future")]
    done, pending = _cf.wait(futures, timeout=timeout or INSIGHT_FINISH_WAIT) if futures else (set(), set())
    summary_attach(job_id, posts)
    return {"enabled": True, "total": len(futures), "done": len(done), "pending": len(pending)}
