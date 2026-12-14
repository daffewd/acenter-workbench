# -*- coding: utf-8 -*-
"""技能（程序性记忆）：Hermes Agent 的 skills 机制，本地零依赖实现。

为什么单独做一层：
  - 提示词里塞所有规则会越来越长，模型反而抓不住重点；
  - 技能按需加载（progressive disclosure）：先用 name/description/when 做匹配，
    命中才把正文注入，一次最多 2 个；
  - 文件就是普通 Markdown，带 YAML 头，格式对齐 agentskills.io，
    以后要搬去别的 agent 直接拷目录。

目录：
  system/agent/skills/   内置技能（随代码走）
  data/agent/skills/     自己沉淀的技能（不随代码走，可随时删）
"""
import os
import re

BASE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(os.path.dirname(BASE))
BUILTIN_DIR = os.path.join(BASE, "skills")
USER_DIR = os.path.join(ROOT, "data", "agent", "skills")
DIRS = [BUILTIN_DIR, USER_DIR]

_CACHE = {"at": 0.0, "items": []}
MAX_BODY = 1200          # 注入正文上限，避免把一段长文整段塞进提示词


def _bigrams(text):
    """中文按 2-gram、英文按词切，用于粗匹配。"""
    s = str(text or "").lower()
    out = set()
    for word in re.findall(r"[a-z0-9_]+", s):
        out.add(word)
    cjk = re.findall(r"[\u4e00-\u9fa5]+", s)
    for seg in cjk:
        if len(seg) == 1:
            out.add(seg)
        for i in range(len(seg) - 1):
            out.add(seg[i:i + 2])
    return out


def _parse_front(text):
    """极简 frontmatter 解析：只认 key: value 与 key: a, b 两种写法。"""
    meta, body = {}, text
    if text.startswith("---"):
        end = text.find("\n---", 3)
        if end != -1:
            head = text[3:end]
            body = text[end + 4:].lstrip("\n")
            for line in head.splitlines():
                if ":" not in line:
                    continue
                k, v = line.split(":", 1)
                v = v.strip().strip('"').strip("'")
                if k.strip() in ("when", "tags"):
                    meta[k.strip()] = [x.strip() for x in re.split(r"[,，]", v) if x.strip()]
                else:
                    meta[k.strip()] = v
    return meta, body


def _load_path(path, source):
    try:
        with open(path, "r", encoding="utf-8") as f:
            raw = f.read()
    except OSError:
        return None
    meta, body = _parse_front(raw)
    name = meta.get("name") or os.path.splitext(os.path.basename(path))[0]
    return {
        "name": name,
        "description": meta.get("description") or "",
        "when": meta.get("when") or [],
        "tags": meta.get("tags") or [],
        "body": body.strip(),
        "path": path,
        "source": source,
        "mtime": os.path.getmtime(path),
    }


def _scan():
    items = []
    for d, source in ((BUILTIN_DIR, "builtin"), (USER_DIR, "user")):
        if not os.path.isdir(d):
            continue
        for fn in sorted(os.listdir(d)):
            if not fn.lower().endswith(".md"):
                continue
            it = _load_path(os.path.join(d, fn), source)
            if it:
                items.append(it)
    return items


def list_skills(refresh=False):
    """列出全部技能（带 3s 缓存，避免每轮聊天都读磁盘）。"""
    import time
    now = time.time()
    if refresh or now - _CACHE["at"] > 3:
        _CACHE["items"] = _scan()
        _CACHE["at"] = now
    return _CACHE["items"]


def brief(items=None):
    return [{"name": s["name"], "description": s["description"],
             "source": s["source"]} for s in (items if items is not None else list_skills())]


def match(text, limit=2):
    """按问题文本挑最相关的技能；低于阈值不硬塞。"""
    q = _bigrams(text)
    if not q:
        return []
    scored = []
    for s in list_skills():
        score = 0
        for w in s["when"]:
            if w and (w in str(text or "") or _bigrams(w) <= q):
                score += 3
        head = _bigrams(s["name"].replace("-", " ") + " " + s["description"])
        score += len(head & q)
        for t in s["tags"]:
            if _bigrams(t) & q:
                score += 1
        if score >= 3:
            scored.append((score, s))
    scored.sort(key=lambda x: -x[0])
    return [s for _score, s in scored[:limit]]


def prompt_block(items):
    """把命中的技能拼成给模型看的片段；没有命中就返回空串。"""
    if not items:
        return ""
    parts = ["可用技能（来自本地技能库，按步骤执行；缺数据就停下来问）："]
    for s in items:
        body = s["body"]
        if len(body) > MAX_BODY:
            body = body[:MAX_BODY] + "\n…（技能过长，已截断）"
        parts.append("## %s\n%s\n%s" % (s["name"], s["description"], body))
    return "\n\n".join(parts)


def soul():
    """SOUL.md：人格与硬约束，每次对话都注入。"""
    path = os.path.join(BASE, "SOUL.md")
    try:
        with open(path, "r", encoding="utf-8") as f:
            return f.read().strip()
    except OSError:
        return ""
