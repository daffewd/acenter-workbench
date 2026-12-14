# -*- coding: utf-8 -*-
# Loaded by backend/server.py into the shared Flask runtime namespace.
"""配置中心「风控」页：把当前生效的「文章内容风控」规则集中暴露出来（只读 + 命中自测）。

这些规则写死在代码里、不是可编辑配置项，以前只存在于源码中，配置页只能看到
「操作拟人档位（步骤暂停/打字间隔）」，用户无从知道选题会被哪些词拦。

规则来源（core.py）：
- 涉政 / 时政    POLITICAL_KEYWORDS / POLITICAL_PATTERNS / POLICY_TOPIC_KEYWORDS / POLICY_TOPIC_PATTERNS
- 其他内容风险   RISK_CONTENT_GROUPS（色情低俗 / 暴力血腥 / 赌博 / 诈骗黑产 / 毒品违禁品 / 迷信邪教 / 危害未成年人）
- 配图搜图侧     tasks_newsnow_hotspots.py STYLE_IMAGE_BLOCK_WORDS

统一检测入口 detect_risk_terms()；命中 block 级即硬拦截（生成前置 + 发布前闸门），
watch 级只记录提示，避免「暴力破解」「算命」这类正常表述被误伤。
"""

RISK_RULE_FIELDS = ["热点标题", "文章标题", "作者", "摘要", "正文", "配图提示词"]

RISK_RULE_STAGES = [
    {"title": "热点自动入队", "detail": "热点标题命中即不入队：auto_enqueue_hotspots"},
    {"title": "成稿生成", "detail": "热点点评/复盘生成前校验标题、生成后再校验全文：glm_hotspot_publish"},
    {"title": "发布任务创建", "detail": "创建发布任务时校验文章：tasks_newsnow_hotspots"},
    {"title": "发布前硬闸门", "detail": "任务执行与各平台发布前统一拦截，命中直接失败：core / toutiao / weixin"},
    {"title": "正文配图", "detail": "搜图候选的标题/来源页/URL/搜图词命中就换下一张：tasks_newsnow_hotspots"},
    {"title": "风格调试", "detail": "风格中心试写同样走这套校验：tasks_newsnow_hotspots"},
    {"title": "海外账号养号", "detail": "Reddit 发帖与评论草稿走同一套拦截：reddit_growth"},
    {"title": "发现热帖", "detail": "热帖分析与结果落库前校验：discovery"},
]

# 命中后的行为说明（各入口均为硬拦截，不做降级放行）
RISK_RULE_SUMMARY = "命中即硬拦截：不生成、不配图、不入队、不发布；提示级词只记录不拦截"


def _risk_words(words):
    """关键词常量的统一规整：去掉空项、保持原顺序、转字符串。"""
    out = []
    for w in (words or []):
        s = str(w).strip()
        if s:
            out.append(s)
    return out


def _risk_patterns(patterns):
    """(pattern, label) 元组 -> [{label, pattern}]。"""
    return [{"label": str(label), "pattern": str(pattern)} for pattern, label in (patterns or [])]


def build_risk_rules_payload():
    """汇总当前生效的内容风控规则（供配置页只读展示）。"""
    # 涉政 / 时政（历史规则，拆成「领导人」「政策时政」两卡更好读）
    leader_words = _risk_words(POLITICAL_KEYWORDS)
    policy_words = _risk_words(POLICY_TOPIC_KEYWORDS)
    try:
        image_words = _risk_words(STYLE_IMAGE_BLOCK_WORDS)
    except Exception:
        image_words = []
    groups = [
        {
            "key": "political_leader",
            "title": "中国领导人（涉政，硬拦截）",
            "desc": "任职表述与具体姓名，任一扫描字段出现即拦截；裸词「领导人」不拦，避免误伤",
            "block_keywords": leader_words,
            "block_patterns": _risk_patterns(POLITICAL_PATTERNS),
            "watch_keywords": [],
        },
        {
            "key": "political_policy",
            "title": "政策 / 时政（硬拦截）",
            "desc": "政治、时政、政策、政务、军队、涉港涉台涉疆涉藏等",
            "block_keywords": policy_words,
            "block_patterns": _risk_patterns(POLICY_TOPIC_PATTERNS),
            "watch_keywords": [],
        },
    ]
    # 其他内容风险类别（色情/暴力/赌博/诈骗/毒品/迷信/未成年人）
    for g in RISK_CONTENT_GROUPS:
        groups.append({
            "key": g["key"],
            "title": "%s（硬拦截）" % g["label"],
            "desc": g.get("desc") or "",
            "block_keywords": _risk_words(g.get("keywords")),
            "block_patterns": _risk_patterns(g.get("patterns")),
            "watch_keywords": _risk_words(g.get("watch_keywords")),
        })
    # 配图搜图侧黑名单（正文配图环节，单独一类）
    groups.append({
        "key": "image_block",
        "title": "配图搜图黑名单（换图）",
        "desc": "搜图结果的标题/来源页/URL/搜图词命中就换下一张，并叠加上面全部硬拦截词",
        "block_keywords": image_words,
        "block_patterns": [],
        "watch_keywords": [],
    })
    block_count = sum(len(g["block_keywords"]) for g in groups)
    watch_count = sum(len(g["watch_keywords"]) for g in groups)
    pattern_count = sum(len(g["block_patterns"]) for g in groups)
    return {
        "ok": True,
        "mode": "hard_block",
        "summary": RISK_RULE_SUMMARY,
        "fields": RISK_RULE_FIELDS,
        "stages": RISK_RULE_STAGES,
        "groups": groups,
        "stats": {
            "category_count": len(groups),
            "keyword_count": block_count,
            "watch_count": watch_count,
            "pattern_count": pattern_count,
        },
    }


@app.route("/api/risk/rules", methods=["GET"])
def risk_rules_api():
    """当前生效的「文章内容」风控规则（只读展示用）。"""
    try:
        return jsonify(build_risk_rules_payload())
    except Exception as exc:
        app_log("error", "risk.rules_failed", error=str(exc))
        return jsonify({"ok": False, "error": str(exc)[:200]}), 500


@app.route("/api/risk/check", methods=["POST"])
def risk_check_api():
    """命中自测：粘贴标题/正文，看会不会被拦。payload {"text": "..."}。

    返回 block_hits（会拦截）/ watch_hits（只提示）/ categories（命中类别）。
    只读检测，不写业务日志（闸门函数会打 warn 日志，这里直接用检测函数）。
    """
    payload = request.get_json(silent=True) or {}
    text = str(payload.get("text") or "").strip()
    if not text:
        return jsonify({"ok": False, "error": "text_required"}), 400
    hits = detect_risk_terms(text)
    block_hits = [h for h in hits if h["level"] == "block"]
    watch_hits = [h for h in hits if h["level"] == "watch"]
    try:
        image_hits = [w for w in _risk_words(STYLE_IMAGE_BLOCK_WORDS) if w in re.sub(r"\s+", "", text)]
    except Exception:
        image_hits = []
    blocked_terms = {h["term"] for h in block_hits}
    image_hits = [w for w in image_hits if w not in blocked_terms]
    return jsonify({
        "ok": True,
        "blocked": bool(block_hits),
        "hits": [h["term"] for h in block_hits],
        "categories": sorted({h["category_label"] for h in block_hits}),
        "categorized": block_hits,
        "watch_hits": [h["term"] for h in watch_hits],
        "image_hits": image_hits,
        "summary": RISK_RULE_SUMMARY if block_hits else "未命中，可以正常走生成与发布",
    })


@app.route("/api/risk/block-log", methods=["GET"])
def risk_block_log_api():
    """风控拦截历史（配置中心 → 风控 → 拦截历史）。

    只记「真正被硬拦下来」的事件（生成 / 入队 / 发布 / 自检），手动自测不进这个列表。
    """
    try:
        limit = int(request.args.get("limit") or 100)
    except (TypeError, ValueError):
        limit = 100
    items = risk_block_log_load(limit)
    return jsonify({"ok": True, "items": items, "total": len(items)})


@app.route("/api/risk/block-log", methods=["DELETE"])
def risk_block_log_clear_api():
    ok = risk_block_log_clear()
    return jsonify({"ok": bool(ok)})
