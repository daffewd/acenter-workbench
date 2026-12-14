# -*- coding: utf-8 -*-
"""抓取结果「自动吸收」：按主题判相关性 → 命中的自动进收藏库 → 作为日报素材。

为什么这么设计：

1. **一次批量判定，不逐条问模型**。20 条帖子拼成一个 prompt 调一次，token 和时间都可控；
   逐条调 20 次首尾相加要一两分钟，还会撞上游限流。
2. **判不出来就明说**。模型不可用时降级成关键词粗筛，返回里带 `degraded` 和原因，
   绝不假装「判过而且都不相关」——那会让用户以为内容质量差，其实是模型没接上。
3. **只写 post_favorites**（已有 UNIQUE(post_url)）。同一帖子重复抓只会更新，不会重复收藏；
   命中信息存在 payload_json.absorb 里，日报直接按日期查这个字段聚合即可。
4. **禁止模型编造**。prompt 里明确「只依据给出的标题和摘要，不要脑补」，理由要求可核对。
"""
import json

ABSORB_DEFAULTS = {
    "enabled": "1",
    "topic": "个人 AI Agent（智能体：自主规划、工具调用、多智能体协作、个人助理、工作流自动化）",
    "min_score": "60",
    "max_per_job": "10",
}

# 模型不可用时兜底用的词表。命中 >=2 个才算相关（单词命中太容易误收）。
ABSORB_FALLBACK_KEYWORDS = (
    "agent", "智能体", "ai助手", "ai 助手", "工作流", "自动化", "mcp", "rag",
    "prompt", "提示词", "大模型", "llm", "chatgpt", "claude", "copilot", "cursor",
    "多智能体", "langgraph", "autogen", "dify", "n8n", "coze", "扣子", "知识库",
    "个人助理", "浏览器自动化", "computer use",
)

JUDGE_PROMPT = """你在帮我筛选需要长期积累的资料。

主题：%s

下面是 %d 条社媒帖子（平台 | 标题 | 摘要）。请判断每条与上面主题的相关度，0-100 分：
- 80 以上：主题就是它（在讲这类产品的实现、用法、评测、踩坑、思路）
- 60-79：相关（涉及其中某个环节、或可迁移的做法）
- 40-59：弱相关（只沾到一点边）
- 40 以下：无关（只是泛泛提到 AI、或者完全无关）

要求：
1. 只依据给出的标题和摘要判断，不要脑补帖子内容。
2. 理由要能对着标题核对，不超过 30 字。
3. 只输出 score >= 40 的条目，按分数从高到低。

帖子列表：
%s

只输出这个 JSON：{"hits":[{"i":序号,"score":分数,"reason":"理由","tags":["标签1","标签2"]}]}"""


def absorb_settings():
    """读吸收配置（存 app_settings，页面可改）。"""
    out = {}
    for key, default in ABSORB_DEFAULTS.items():
        try:
            value = get_setting("absorb_" + key, default)
        except Exception:  # noqa: BLE001
            value = default
        out[key] = value if value not in (None, "") else default
    try:
        out["enabled"] = str(out["enabled"]).strip().lower() not in ("0", "false", "off", "no")
    except Exception:  # noqa: BLE001
        out["enabled"] = True
    for key, default in (("min_score", 60), ("max_per_job", 10)):
        try:
            out[key] = int(float(out[key]))
        except Exception:  # noqa: BLE001
            out[key] = default
    out["min_score"] = max(0, min(100, out["min_score"]))
    out["max_per_job"] = max(1, min(50, out["max_per_job"]))
    return out


def save_absorb_config(data):
    """页面改配置。只接受白名单字段，避免写脏 app_settings。"""
    data = data or {}
    saved = {}
    if "enabled" in data:
        saved["enabled"] = "1" if data.get("enabled") else "0"
    if "topic" in data:
        topic = str(data.get("topic") or "").strip()[:200]
        if topic:
            saved["topic"] = topic
    for key in ("min_score", "max_per_job"):
        if key in data:
            try:
                saved[key] = str(int(float(data.get(key))))
            except Exception:  # noqa: BLE001
                pass
    for key, value in saved.items():
        set_setting("absorb_" + key, value)
    return absorb_settings()


def _post_lines(posts, limit=25):
    """把帖子压成判定用的紧凑文本（标题 + 摘要，去掉换行）。"""
    lines = []
    for idx, post in enumerate(posts[:limit]):
        if not isinstance(post, dict):
            continue
        title = str(post.get("title") or "").strip().replace("\n", " ")
        snippet = str(post.get("source_text") or post.get("snippet") or "").strip().replace("\n", " ")
        platform = str(post.get("platform") or "")
        if not title and not snippet:
            continue
        lines.append("[%d] %s | %s | %s" % (idx, platform, title[:90], snippet[:180]))
    return "\n".join(lines)


def _fallback_hits(posts, min_score):
    """模型不可用时的关键词粗筛：命中 >=2 个词才算，分数封顶 65，如实标注。"""
    hits = []
    for idx, post in enumerate(posts):
        if not isinstance(post, dict):
            continue
        blob = ("%s %s" % (post.get("title") or "",
                           post.get("source_text") or post.get("snippet") or "")).lower()
        matched = [word for word in ABSORB_FALLBACK_KEYWORDS if word in blob]
        if len(matched) < 2:
            continue
        score = min(65, 45 + 5 * len(matched))
        if score < min_score:
            continue
        hits.append({"i": idx, "score": score,
                     "reason": "关键词命中：" + "、".join(matched[:4]),
                     "tags": matched[:3]})
    hits.sort(key=lambda item: item.get("score") or 0, reverse=True)
    return hits


def judge_relevance(posts, topic, min_score=60):
    """批量判定相关性。

    返回值:
        {"hits": [{"i","score","reason","tags"}], "degraded": bool, "error": str}
        degraded=True 表示模型没判成、走的是关键词兜底 —— 调用方必须如实告诉用户。
    """
    lines = _post_lines(posts)
    if not lines:
        return {"hits": [], "degraded": False, "error": "", "judged": 0}
    limit = len(lines.splitlines())
    try:
        import llm_adapter

        prompt = JUDGE_PROMPT % (topic, limit, lines)
        data = llm_adapter.chat_json(prompt=prompt, temperature=0.0, max_tokens=2000, timeout=150)
        raw_hits = data.get("hits") if isinstance(data, dict) else None
        if not isinstance(raw_hits, list):
            raise RuntimeError("模型没有返回 hits 数组")
        hits, seen = [], set()
        for item in raw_hits:
            if not isinstance(item, dict):
                continue
            try:
                idx = int(item.get("i"))
            except Exception:  # noqa: BLE001
                continue
            if idx < 0 or idx >= len(posts) or idx in seen:
                continue
            try:
                score = int(float(item.get("score")))
            except Exception:  # noqa: BLE001
                continue
            if score < min_score:
                continue
            seen.add(idx)
            tags = item.get("tags")
            hits.append({
                "i": idx,
                "score": max(0, min(100, score)),
                "reason": str(item.get("reason") or "")[:60],
                "tags": [str(tag)[:20] for tag in (tags if isinstance(tags, list) else [])][:5],
            })
        hits.sort(key=lambda item: item["score"], reverse=True)
        return {"hits": hits, "degraded": False, "error": "", "judged": limit}
    except Exception as exc:  # noqa: BLE001
        error = "%s: %s" % (type(exc).__name__, str(exc)[:160])
        return {"hits": _fallback_hits(posts, min_score), "degraded": True,
                "error": error, "judged": limit}


def absorb_posts(posts, platform="", job_id="", topic=None, min_score=None, max_save=None):
    """判定 + 收藏。返回可直接回给前端的摘要。"""
    cfg = absorb_settings()
    topic = topic or cfg["topic"]
    min_score = cfg["min_score"] if min_score is None else int(min_score)
    max_save = cfg["max_per_job"] if max_save is None else int(max_save)
    posts = posts or []
    if not posts:
        return {"ok": True, "checked": 0, "saved": 0, "items": [], "degraded": False}

    verdict = judge_relevance(posts, topic, min_score)
    saved = []
    for hit in verdict.get("hits") or []:
        if len(saved) >= max_save:
            break
        idx = hit["i"]
        post = posts[idx] if 0 <= idx < len(posts) else None
        if not isinstance(post, dict) or not post.get("url"):
            continue
        meta = {
            "topic": topic,
            "score": hit["score"],
            "reason": hit["reason"],
            "tags": hit["tags"],
            "job_id": job_id,
            "degraded": bool(verdict.get("degraded")),
            "absorbed_at": time.time(),
        }
        try:
            add_favorite(post, platform or str(post.get("platform") or ""), extra={"absorb": meta})
        except Exception as exc:  # noqa: BLE001
            app_log("warn", "absorb.favorite_failed", url=str(post.get("url"))[:120],
                    error=str(exc)[:120])
            continue
        saved.append({"url": post.get("url"), "title": str(post.get("title") or "")[:80],
                      "platform": post.get("platform") or platform,
                      "score": hit["score"], "reason": hit["reason"], "tags": hit["tags"]})
    return {
        "ok": True,
        "checked": verdict.get("judged") or 0,
        "saved": len(saved),
        "items": saved,
        "degraded": bool(verdict.get("degraded")),
        "error": verdict.get("error") or "",
        "topic": topic,
    }


def absorb_job(job_id):
    """抓取任务结束后的钩子：按任务自己的结果做吸收。配置关掉则直接返回。"""
    cfg = absorb_settings()
    if not cfg["enabled"]:
        app_log("info", "absorb.skipped", job_id=job_id, reason="disabled")
        return {"ok": True, "skipped": "disabled"}
    try:
        job = _discovery_job_snapshot(job_id) or {}
    except Exception:  # noqa: BLE001
        return {"ok": False, "error": "job_not_found"}
    status = job.get("status")
    if status not in ("done", None):
        app_log("info", "absorb.skipped", job_id=job_id, reason="status_" + str(status))
        return {"ok": True, "skipped": "status_" + str(status)}
    # posts 在内存快照里可能挂在 job.posts 而不是 job.result.posts（两条更新路径），都要试
    posts = (job.get("result") or {}).get("posts") or job.get("posts") or []
    if not posts:
        app_log("info", "absorb.skipped", job_id=job_id, reason="no_posts",
                has_result=bool(job.get("result")), keys=sorted(list(job.keys()))[:12])
        return {"ok": True, "skipped": "no_posts"}
    try:
        result = absorb_posts(posts, platform=job.get("platform") or "", job_id=job_id)
    except Exception as exc:  # noqa: BLE001
        app_log("warn", "absorb.job_failed", job_id=job_id, error=str(exc)[:160])
        return {"ok": False, "error": str(exc)[:160]}
    app_log("info", "absorb.job_done", job_id=job_id, saved=result.get("saved"),
            checked=result.get("checked"), degraded=result.get("degraded"))
    return result
