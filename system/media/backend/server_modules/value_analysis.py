# -*- coding: utf-8 -*-
# Loaded by backend/server.py into the shared Flask runtime namespace.
"""价值分析 / 选题中心：平台选题建议、文章风格指南、变现路径、本账号优化方向。

设计：
- 与 analytics.py / risk_rules.py 同一套约定：exec 进共享命名空间，用 @app.route 注册。
- 四大分析函数复用 call_glm_chat（b.ai 免费模型）、共享 get_db()、detect_risk_terms 风控扫描。
- 结果缓存进 topic_center_analysis 表，TTL 12h（与概览「每 12 小时刷新一次」一致），避免重复 LLM 成本。
- LLM 不可用时退化为内置静态平台知识，保证 UI 始终有内容（标注为通用建议）。
"""

import json
# 必须导入 datetime 模块本体：共享命名空间里其他模块都用 datetime.datetime.now()/datetime.timedelta，
# 若这里写 `from datetime import datetime` 会把全局 datetime 从模块遮蔽成类，导致所有 datetime.datetime 调用崩。
import datetime

# 选题中心的平台中文名（本地兜底，不依赖 core.py 的 PLATFORM_NAMES 加载顺序）。
# 变量名**必须**带 TOPIC_ 前缀：server_modules 各文件是 exec 进同一命名空间的，
# 若这里直接叫 PLATFORM_NAMES 就会把 core.py 的完整平台名单覆盖掉——曾因此让
# 「我的账号」只剩 8 个平台、海外平台（YouTube/X/Instagram/TikTok/…）全消失、
# 抖音/快手被误分到「海外平台」组。详见 core.py 里 PLATFORM_NAMES 的注释。
TOPIC_PLATFORM_NAMES = {
    "weixin": "微信公众号",
    "baijiahao": "百家号",
    "toutiao": "今日头条",
    "xiaohongshu": "小红书",
    "zhihu": "知乎",
    "bilibili": "B站",
    "douyin": "抖音",
    "kuaishou": "快手",
}

TOPIC_TTL_HOURS = 12


# ── 平台选题偏向配置（用户手动设置，生成选题时最高优先级遵循） ─────────────────
TOPIC_PREFS_KEY = "topic_platform_preferences"


def _sanitize_topic_preferences(raw):
    """规范化偏好配置：只收已知平台，preferred/avoided 去重限 8 个，note 限 200 字。"""
    out = {}
    if not isinstance(raw, dict):
        return out
    for platform, cfg in raw.items():
        if platform not in TOPIC_PLATFORM_NAMES or not isinstance(cfg, dict):
            continue
        pref, avoid = [], []
        for t in (cfg.get("preferred") or []):
            t = str(t).strip()
            if t and t not in pref and t not in avoid and len(pref) < 8:
                pref.append(t)
        for t in (cfg.get("avoided") or []):
            t = str(t).strip()
            if t and t not in pref and t not in avoid and len(avoid) < 8:
                avoid.append(t)
        note = str(cfg.get("note") or "").strip()[:200]
        if pref or avoid or note:
            out[platform] = {"preferred": pref, "avoided": avoid, "note": note}
    return out


def get_topic_preferences():
    try:
        with get_db() as conn:
            row = conn.execute(
                "SELECT value FROM app_settings WHERE key=?", (TOPIC_PREFS_KEY,)
            ).fetchone()
        if row:
            return _sanitize_topic_preferences(json.loads(row["value"]))
    except Exception as exc:
        app_log("warn", "topic.prefs_load_failed", error=str(exc)[:120])
    return {}


def save_topic_preferences(raw):
    prefs = _sanitize_topic_preferences(raw)
    with get_db() as conn:
        conn.execute(
            "INSERT OR REPLACE INTO app_settings (key, value, updated_at) VALUES (?,?,datetime('now','localtime'))",
            (TOPIC_PREFS_KEY, json.dumps(prefs, ensure_ascii=False)),
        )
        # 偏好变了，平台选题缓存必须整体失效，避免旧建议里继续出现被回避的方向
        conn.execute("DELETE FROM topic_center_analysis WHERE analysis_type='platform_topics'")
        conn.commit()
    app_log("info", "topic.prefs_saved", platforms=len(prefs))
    return prefs


def _pref_block_for_prompt(platforms, prefs):
    """把用户配置拼成注入 LLM 的文本块；无配置返回空串。"""
    if not prefs:
        return ""
    lines = []
    for p in platforms:
        cfg = prefs.get(p)
        if not cfg:
            continue
        parts = []
        if cfg["preferred"]:
            parts.append("多推荐【%s】" % "、".join(cfg["preferred"]))
        if cfg["avoided"]:
            parts.append("回避【%s】（一个都不要出现）" % "、".join(cfg["avoided"]))
        if cfg["note"]:
            parts.append("原因：%s" % cfg["note"])
        if parts:
            lines.append("- %s：%s" % (TOPIC_PLATFORM_NAMES.get(p, p), "；".join(parts)))
    if not lines:
        return ""
    return ("\n用户手动设置的各平台选题偏向（最高优先级，必须严格遵守，优先级高于平台通用调性）：\n"
            + "\n".join(lines))


# ── 缓存 ──────────────────────────────────────────────────────────────────
def _topic_cache_get(analysis_type, platform):
    try:
        with get_db() as conn:
            # 必须把 generated_at 一起 SELECT 出来——下面 row["generated_at"] 取不到会抛 IndexError，
            # 被外层 except 吞掉后 _topic_cache_get 永远返回 None，缓存形同虚设（每次全量重跑 LLM）。
            row = conn.execute(
                "SELECT result_json, generated_at FROM topic_center_analysis "
                "WHERE analysis_type=? AND COALESCE(platform,'')=COALESCE(?, '') "
                "ORDER BY generated_at DESC LIMIT 1",
                (analysis_type, platform or ""),
            ).fetchone()
        if not row:
            return None
        gen = row["generated_at"]
        try:
            gen_dt = datetime.datetime.strptime(gen, "%Y-%m-%d %H:%M:%S")
        except Exception:
            return None
        if datetime.datetime.now() - gen_dt > datetime.timedelta(hours=TOPIC_TTL_HOURS):
            return None
        return json.loads(row["result_json"])
    except Exception:
        return None


def _topic_cache_set(analysis_type, platform, result):
    try:
        with get_db() as conn:
            conn.execute(
                "INSERT INTO topic_center_analysis (analysis_type, platform, result_json, generated_at) "
                "VALUES (?,?,?,datetime('now','localtime'))",
                (analysis_type, platform or "", json.dumps(result, ensure_ascii=False)),
            )
    except Exception as exc:
        app_log("warn", "topic.cache_set_failed", analysis_type=analysis_type, error=str(exc)[:120])


def _now():
    return datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S")


def _llm_json(messages, temperature=0.3, max_tokens=1600):
    """复用共享命名空间的 call_glm_chat，解析 JSON 对象；失败返回 None。"""
    try:
        raw = call_glm_chat(
            messages,
            temperature=temperature,
            max_tokens=max_tokens,
            response_format={"type": "json_object"},
        )
        text = str(raw or "").strip()
        if "{" in text and "}" in text:
            return json.loads(text[text.index("{"):text.rindex("}") + 1])
    except Exception as exc:
        app_log("warn", "topic.llm_failed", error=str(exc)[:150])
    return None


# ── 数据聚合 ────────────────────────────────────────────────────────────────
def _account_platforms(conn):
    rows = conn.execute(
        "SELECT DISTINCT platform FROM accounts WHERE status='active'"
    ).fetchall()
    return [r["platform"] for r in rows]


def _platform_metrics_summary(conn, days=90):
    since = (datetime.datetime.now() - datetime.timedelta(days=days)).strftime("%Y-%m-%d")
    out = {}
    for r in conn.execute(
        "SELECT platform, COUNT(*) AS posts, COALESCE(SUM(reads),0) AS reads, "
        "COALESCE(SUM(likes),0) AS likes, COALESCE(SUM(comments),0) AS comments, "
        "COALESCE(SUM(shares),0) AS shares, COALESCE(SUM(impressions),0) AS impressions "
        "FROM article_metrics WHERE metric_date>=? GROUP BY platform", (since,)
    ).fetchall():
        d = dict(r)
        out[d["platform"]] = d
    for r in conn.execute(
        "SELECT platform, COALESCE(SUM(income),0) AS income FROM platform_daily_income "
        "WHERE income_date>=? GROUP BY platform", (since,)
    ).fetchall():
        out.setdefault(r["platform"], {})["income"] = r["income"]
    return out


def _top_articles(conn, limit=12):
    # 注意：article_metrics 没有 income 列（收入只在 platform_daily_income 按平台/日聚合），
    # 这里只取标题/平台/阅读，income 由调用方按需用 platform_daily_income 汇总。
    rows = conn.execute(
        "SELECT COALESCE(a.title, m.title) AS title, m.platform, "
        "COALESCE(SUM(m.reads),0) AS reads "
        "FROM article_metrics m LEFT JOIN articles a ON a.id=m.article_id "
        "GROUP BY m.article_id, m.platform ORDER BY reads DESC LIMIT ?", (limit,)
    ).fetchall()
    return [dict(r) for r in rows]


def _published_titles(conn, limit=40):
    rows = conn.execute(
        "SELECT title FROM articles WHERE status='published' ORDER BY updated_at DESC LIMIT ?",
        (limit,),
    ).fetchall()
    return [r["title"] for r in rows if r["title"]]


# ── 模块 A：平台选题建议 ──────────────────────────────────────────────────────
def _analyze_platform_topics(conn):
    platforms = _account_platforms(conn) or list(TOPIC_PLATFORM_NAMES.keys())
    metrics = _platform_metrics_summary(conn)
    titles = _published_titles(conn)
    prefs = get_topic_preferences()
    pref_block = _pref_block_for_prompt(platforms, prefs)
    plat_block = "\n".join(
        "- {name}：近90天阅读{reads}、点赞{likes}、收入{income}、发文{posts}篇".format(
            name=TOPIC_PLATFORM_NAMES.get(p, p),
            reads=metrics.get(p, {}).get("reads", 0),
            likes=metrics.get(p, {}).get("likes", 0),
            income=metrics.get(p, {}).get("income", 0),
            posts=metrics.get(p, {}).get("posts", 0),
        )
        for p in platforms
    )
    title_block = "；".join(titles[:20]) if titles else "（暂无已发文章）"
    data_note = (
        "以下为该账号真实运营数据（无数据则按平台通用规律给建议）：\n" + plat_block +
        "\n已发文章标题示例：" + title_block
    )
    prompt = [
        {"role": "system", "content": (
            "你是多平台内容策略专家，为自媒体运营者分析各平台最适合发的内容主题方向。"
            "必须基于平台调性：公众号重深度与私域沉淀、百家号重时效资讯与百度搜索分发、头条重算法推荐与热点、"
            "小红书重种草/生活方式/女性向、知乎重专业问答与长文、B站重年轻化与视频叙事。"
            "若用户提供了各平台选题偏向，必须以偏向为准：倾向的方向优先出、回避的方向绝不出现。"
            "不要任何政治、时政、色情、暴力、赌博、诈骗、毒品、迷信、未成年人违规内容。"
            "只输出 JSON，不要解释。"
        )},
        {"role": "user", "content": data_note + pref_block + "\n\n请输出 "
         '{"platforms":[{"platform":"weixin","platform_name":"微信公众号",'
         '"topics":[{"theme":"主题名","why_fit":"为什么适合该平台","example_title":"示例标题","risk_note":""}]}]}'},
    ]
    obj = _llm_json(prompt, temperature=0.4, max_tokens=2000)
    if not obj or not obj.get("platforms"):
        return {"platforms": _fallback_platform_topics(platforms, prefs), "source": "fallback"}
    for p in obj["platforms"]:
        kept = []
        avoided = prefs.get(p.get("platform"), {}).get("avoided") or []
        for t in (p.get("topics") or []):
            blob = (t.get("theme") or "") + " " + (t.get("example_title") or "")
            if avoided and any(a in blob for a in avoided):
                # 双保险：LLM 偶尔无视 prompt 里的回避指令，这里兜底剔除
                app_log("info", "topic.pref_filtered", platform=p.get("platform"))
                continue
            risk = detect_risk_terms(blob)
            t["risk"] = bool(risk)
            t["risk_terms"] = [r["term"] for r in risk][:5]
            if risk:
                app_log("info", "topic.risk_filtered", platform=p.get("platform"),
                        term=str(risk[0]["term"])[:20])
                continue
            kept.append(t)
        p["topics"] = kept[:6]
        p["platform_name"] = TOPIC_PLATFORM_NAMES.get(p.get("platform"), p.get("platform_name") or p.get("platform"))
    obj["preferences"] = prefs
    obj["source"] = "llm"
    return obj


def _fallback_platform_topics(platforms, prefs=None):
    default = {
        "weixin": [
            {"theme": "行业深度复盘", "why_fit": "订阅用户愿读长文，适合沉淀专业认知", "example_title": "我做XXX三年，踩过的5个坑", "risk_note": ""},
            {"theme": "实用教程/工具清单", "why_fit": "收藏转发率高，利于私域扩散", "example_title": "2026年最值得用的10个效率工具", "risk_note": ""},
            {"theme": "观点评论", "why_fit": "激发留言互动，提升打开率", "example_title": "为什么我不再盲目跟风XXX", "risk_note": ""},
        ],
        "baijiahao": [
            {"theme": "时效资讯解读", "why_fit": "百度搜索分发，热点新闻易获量", "example_title": "XXX新规落地，普通人该注意什么", "risk_note": ""},
            {"theme": "民生实用", "why_fit": "搜索量大、受众广", "example_title": "XX补贴怎么领？一篇说清", "risk_note": ""},
            {"theme": "知识科普", "why_fit": "百度生态偏爱干货", "example_title": "一分钟看懂XXX原理", "risk_note": ""},
        ],
        "toutiao": [
            {"theme": "热点事件追踪", "why_fit": "算法推荐吃热点，易上量", "example_title": "XXX事件最新进展", "risk_note": ""},
            {"theme": "情感/共鸣故事", "why_fit": "转发率高", "example_title": "普通人XXX的365天", "risk_note": ""},
            {"theme": "实用信息流", "why_fit": "完读率友好", "example_title": "XX城市最新便民通知", "risk_note": ""},
        ],
        "xiaohongshu": [
            {"theme": "种草测评", "why_fit": "核心调性，转化好", "example_title": "平价XXX测评｜踩雷预警", "risk_note": ""},
            {"theme": "生活方式vlog", "why_fit": "女性向社区活跃", "example_title": "打工人周末治愈routine", "risk_note": ""},
            {"theme": "干货攻略", "why_fit": "搜索流量稳", "example_title": "新手XXX避坑指南", "risk_note": ""},
        ],
        "zhihu": [
            {"theme": "专业长答", "why_fit": "权重高，易沉淀", "example_title": "如何系统性理解XXX？", "risk_note": ""},
            {"theme": "行业洞察", "why_fit": "吸引关注与收藏", "example_title": "2026年XXX行业会怎样", "risk_note": ""},
        ],
        "bilibili": [
            {"theme": "年轻化科普", "why_fit": "视频叙事友好", "example_title": "用动画讲清XXX", "risk_note": ""},
            {"theme": "吐槽/二创", "why_fit": "互动强", "example_title": "当我XXX之后…", "risk_note": ""},
        ],
    }
    out = []
    for p in platforms:
        topics = default.get(p, default.get("toutiao"))
        avoided = (prefs or {}).get(p, {}).get("avoided") or []
        if avoided:
            def _hit(t):
                blob = (t.get("theme") or "") + " " + (t.get("example_title") or "")
                return any(a in blob for a in avoided)
            topics = [t for t in topics if not _hit(t)]
        out.append({"platform": p, "platform_name": TOPIC_PLATFORM_NAMES.get(p, p), "topics": topics})
    return out


# ── 模块 B：文章风格指南 ──────────────────────────────────────────────────────
def _analyze_style_guide(conn):
    platforms = _account_platforms(conn) or list(TOPIC_PLATFORM_NAMES.keys())
    top = _top_articles(conn, 8)
    top_block = "；".join(
        ["%s（%s，阅读%s）" % (t["title"], TOPIC_PLATFORM_NAMES.get(t["platform"], t["platform"]), t["reads"]) for t in top]
    ) or "（暂无）"
    prompt = [
        {"role": "system", "content": (
            "你是多平台内容风格教练。针对每个平台给出可落地的文章写法。"
            "不要任何违规内容。只输出 JSON，不要解释。"
        )},
        {"role": "user", "content": (
            "平台列表：" + "、".join(TOPIC_PLATFORM_NAMES.get(p, p) for p in platforms) +
            "\n该账号高互动文章示例：" + top_block +
            "\n请输出 {\"guides\":{平台key:{title_formula:标题公式,opening:开头写法,hook:钩子技巧,"
            "structure:结构模板,tone:语气,length:建议字数,cover_tip:配图建议}}}"
            "，平台key用 weixin/baijiahao/toutiao/xiaohongshu/zhihu/bilibili。"
        )},
    ]
    obj = _llm_json(prompt, temperature=0.3, max_tokens=1800)
    if not obj or not obj.get("guides"):
        return {"guides": _fallback_style_guide(platforms), "source": "fallback"}
    guides = {}
    for p in platforms:
        g = obj["guides"].get(p) or _fallback_style_guide([p]).get(p, {})
        risk = detect_risk_terms((g.get("title_formula") or "") + " " + (g.get("opening") or ""))
        g["risk"] = bool(risk)
        guides[p] = g
    obj["guides"] = guides
    obj["source"] = "llm"
    return obj


def _fallback_style_guide(platforms):
    default = {
        "weixin": {
            "title_formula": "数字/痛点 + 身份 + 结果，如「做了X年，我总结出N条」",
            "opening": "从自身真实经历或读者痛点切入，前3句点明价值",
            "hook": "抛一个反常识结论或悬念，引导读完",
            "structure": "引言→分点干货(3-5个)→总结行动清单",
            "tone": "专业但亲切，像朋友聊经验",
            "length": "1200-2500字",
            "cover_tip": "用正文实拍图或信息图，避免网图雷同",
        },
        "baijiahao": {
            "title_formula": "时效词 + 具体人群 + 利益，如「XX新规，这类人注意」",
            "opening": "直接说清这件事与读者的关系",
            "hook": "用『很多人还不知道』制造信息差",
            "structure": "背景→影响→怎么做→提醒",
            "tone": "权威、实用、克制",
            "length": "800-1500字",
            "cover_tip": "配新闻感/示意截图，突出关键数字",
        },
        "toutiao": {
            "title_formula": "悬念/冲突 + 结果，如「没想到，XXX竟然…」",
            "opening": "前2句给出事件核心",
            "hook": "情绪词+反转，提升点击",
            "structure": "事件→多角度→结论",
            "tone": "口语、快节奏",
            "length": "600-1200字",
            "cover_tip": "单图大标题，人物/现场优先",
        },
        "xiaohongshu": {
            "title_formula": "emoji + 痛点 + 数字，如「😭踩雷N次才懂」",
            "opening": "第一人称真实体验开场",
            "hook": "『亲测』『避雷』建立信任",
            "structure": "痛点→实测→清单→购买建议",
            "tone": "闺蜜感、口语、多用emoji",
            "length": "400-800字 + 多图",
            "cover_tip": "封面大字标题+真人/实物图，统一滤镜",
        },
        "zhihu": {
            "title_formula": "问题式，如「如何系统地理解XXX？」",
            "opening": "先给结论再展开论证",
            "hook": "用『谢邀』『利益相关』建立专业感",
            "structure": "结论→分论点(论证)→案例→总结",
            "tone": "理性、严谨、有依据",
            "length": "1500-3000字",
            "cover_tip": "图表/示意图辅助，少花哨",
        },
        "bilibili": {
            "title_formula": "悬念+利益，如「用X分钟讲清XXX」",
            "opening": "前5秒抛出最炸的点",
            "hook": "『干货预警』『建议收藏』",
            "structure": "钩子→讲解→总结",
            "tone": "年轻、活泼、有梗",
            "length": "稿子800-1500字(配视频)",
            "cover_tip": "高对比大字封面，人物表情夸张",
        },
    }
    return {p: default.get(p, default.get("toutiao")) for p in platforms}


# ── 模块 C：变现路径 ────────────────────────────────────────────────────────
def _analyze_monetization(conn):
    platforms = _account_platforms(conn) or list(TOPIC_PLATFORM_NAMES.keys())
    income_rows = conn.execute(
        "SELECT platform, COALESCE(SUM(income),0) AS income FROM platform_daily_income GROUP BY platform"
    ).fetchall()
    income_by_platform = {r["platform"]: r["income"] for r in income_rows}
    prompt = [
        {"role": "system", "content": (
            "你是自媒体变现顾问。针对每个平台列出可行的变现方式，并基于账号体量给优先级。"
            "方式包括：流量主/广告分成、赞赏、付费专栏/付费文、带货(橱窗/小程序)、星图/商单接单、知识付费、私域转化。"
            "不要违规承诺收益。只输出 JSON，不要解释。"
        )},
        {"role": "user", "content": (
            "平台列表：" + "、".join(TOPIC_PLATFORM_NAMES.get(p, p) for p in platforms) +
            "\n各平台已产生收入：" + ("；".join("%s=%.2f元" % (TOPIC_PLATFORM_NAMES.get(p, p), v) for p, v in income_by_platform.items()) or "（暂无）") +
            "\n请输出 {\"items\":[{platform:平台key,methods:[{name:方式,threshold:门槛,estimate:预估,priority:高/中/低}],summary:一句话建议}]}"
        )},
    ]
    obj = _llm_json(prompt, temperature=0.3, max_tokens=1600)
    if not obj or not obj.get("items"):
        return {"items": _fallback_monetization(platforms, income_by_platform), "source": "fallback"}
    obj["source"] = "llm"
    return obj


def _fallback_monetization(platforms, income_by_platform):
    default = {
        "weixin": {"methods": [
            {"name": "流量主(文中/文末广告)", "threshold": "500粉丝+实名", "estimate": "阅读量决定，千次阅读约数元", "priority": "高"},
            {"name": "付费文章/专栏", "threshold": "有一定铁粉", "estimate": "单篇几元至几十元", "priority": "中"},
            {"name": "带货(小程序/返佣)", "threshold": "开通小店或返佣", "estimate": "佣金分成", "priority": "中"},
            {"name": "赞赏", "threshold": "邀请开通", "estimate": "随缘", "priority": "低"},
        ], "summary": "公众号变现靠流量主+私域带货，先扩阅读再谈转化"},
        "baijiahao": {"methods": [
            {"name": "广告分成(百享/动态收益)", "threshold": "过原创+实名", "estimate": "阅读量决定", "priority": "高"},
            {"name": "内容电商/挂货", "threshold": "开通权限", "estimate": "佣金", "priority": "中"},
            {"name": "补贴/活动奖励", "threshold": "参与官方活动", "estimate": "不定", "priority": "低"},
        ], "summary": "百家号以广告分成为主，冲阅读量最实在"},
        "toutiao": {"methods": [
            {"name": "创作收益(广告分成)", "threshold": "过原创", "estimate": "阅读量决定", "priority": "高"},
            {"name": "微头条/问答收益", "threshold": "开通", "estimate": "小", "priority": "中"},
            {"name": "星图/商单", "threshold": "粉丝门槛", "estimate": "按单结算", "priority": "中"},
            {"name": "带货(橱窗)", "threshold": "开通", "estimate": "佣金", "priority": "中"},
        ], "summary": "头条靠分成+商单，爆款阅读直接变现"},
        "xiaohongshu": {"methods": [
            {"name": "品牌合作(蒲公英)", "threshold": "1000粉丝", "estimate": "按笔记/粉丝报价", "priority": "高"},
            {"name": "带货(笔记挂车)", "threshold": "开通", "estimate": "佣金", "priority": "高"},
            {"name": "私域/引流", "threshold": "无", "estimate": "间接", "priority": "中"},
        ], "summary": "小红书变现靠商单+带货，垂直人设溢价高"},
        "zhihu": {"methods": [
            {"name": "知任务/商单", "threshold": "等级门槛", "estimate": "按单", "priority": "高"},
            {"name": "好物推荐(带货)", "threshold": "开通", "estimate": "佣金", "priority": "中"},
            {"name": "盐选/付费专栏", "threshold": "邀请/达标", "estimate": "分成", "priority": "中"},
        ], "summary": "知乎靠商单+好物，专业人设变现稳"},
        "bilibili": {"methods": [
            {"name": "创作激励", "threshold": "1000粉丝", "estimate": "播放量", "priority": "高"},
            {"name": "花火商单", "threshold": "粉丝门槛", "estimate": "按单", "priority": "高"},
            {"name": "充电/带货", "threshold": "开通", "estimate": "不定", "priority": "中"},
        ], "summary": "B站靠激励+花火，视频爆款变现快"},
    }
    items = []
    for p in platforms:
        d = default.get(p, default.get("toutiao"))
        items.append({"platform": p, "platform_name": TOPIC_PLATFORM_NAMES.get(p, p),
                      "methods": d["methods"], "summary": d["summary"],
                      "income_so_far": round(income_by_platform.get(p, 0), 2)})
    return items


# ── 模块 D：本账号优化方向 ─────────────────────────────────────────────────────
def _analyze_optimize(conn):
    platforms = _account_platforms(conn) or list(TOPIC_PLATFORM_NAMES.keys())
    metrics = _platform_metrics_summary(conn, days=90)
    top = _top_articles(conn, 12)
    titles = _published_titles(conn, 30)
    income_rows = conn.execute(
        "SELECT platform, COALESCE(SUM(income),0) AS income FROM platform_daily_income GROUP BY platform"
    ).fetchall()
    income_by_platform = {r["platform"]: r["income"] for r in income_rows}
    total_posts = sum(m.get("posts", 0) for m in metrics.values())
    total_reads = sum(m.get("reads", 0) for m in metrics.values())
    total_income = sum(income_by_platform.values())
    data = {
        "platforms": platforms,
        "total_posts": total_posts,
        "total_reads": total_reads,
        "total_income": round(total_income, 2),
        "per_platform": {p: {"reads": metrics.get(p, {}).get("reads", 0),
                             "income": round(income_by_platform.get(p, 0), 2),
                             "posts": metrics.get(p, {}).get("posts", 0)} for p in platforms},
        "top_articles": [{"title": t["title"], "platform": t["platform"],
                          "reads": t["reads"], "income": round(t.get("income", 0), 2)} for t in top],
        "sample_titles": titles[:15],
    }
    if total_posts < 5:
        return {
            "confidence": "low",
            "note": "历史样本不足（已发/已同步文章少于 5 篇），以下为通用优化建议；请先多发文并在概览同步各平台数据后再看本页。",
            "strengths": ["暂无可分析的优势数据"],
            "gaps": ["数据样本不足，无法定位优势平台与主题", "部分平台可能尚未同步昨日数据"],
            "actions": [
                "保持每日稳定更新，优先在表现最好的平台加码",
                "在概览页点「同步平台数据」补齐各平台昨日汇总，提升分析准确度",
                "尝试不同主题方向，2~4 周后回看本页对比哪类阅读/收入更高",
            ],
            "source": "fallback",
        }
    prompt = [
        {"role": "system", "content": (
            "你是自媒体运营诊断师。基于账号真实数据，给出优势、差距与 3 条可执行优化建议。"
            "只输出 JSON，不要解释。"
        )},
        {"role": "user", "content": (
            "数据：" + json.dumps(data, ensure_ascii=False) +
            "\n请输出 {\"strengths\":[优势],\"gaps\":[差距],\"actions\":[3条行动项]}"
        )},
    ]
    obj = _llm_json(prompt, temperature=0.3, max_tokens=1400)
    if not obj:
        return _fallback_optimize(data)
    obj["confidence"] = "medium" if total_posts < 30 else "high"
    obj["data_summary"] = {"total_posts": total_posts, "total_reads": total_reads,
                            "total_income": round(total_income, 2)}
    obj["source"] = "llm"
    return obj


def _fallback_optimize(data):
    best_platform = max(data["per_platform"].items(), key=lambda kv: kv[1]["reads"])[0] \
        if data["per_platform"] else None
    return {
        "confidence": "low",
        "note": "LLM 生成暂不可用，已基于真实数据给出基础诊断。",
        "strengths": ["已积累 %d 篇同步数据，可初步对比平台表现" % data["total_posts"]],
        "gaps": ["单篇互动/收入结构还需更多样本", "部分平台可能尚未同步"],
        "actions": [
            ("在表现最好的 %s 上加大更新频率与选题投入" % TOPIC_PLATFORM_NAMES.get(best_platform, best_platform))
            if best_platform else "优先补齐各平台数据同步",
            "将高阅读笔记/文章复用为图文或短视频，跨平台分发",
            "每周固定复盘本页，逐步把资源压到高 ROI 平台与主题",
        ],
        "data_summary": {"total_posts": data["total_posts"], "total_reads": data["total_reads"],
                         "total_income": data["total_income"]},
        "source": "fallback",
    }


# ── 缓存编排 ────────────────────────────────────────────────────────────────
def _get_or_build(analysis_type, platform, builder, force):
    if not force:
        c = _topic_cache_get(analysis_type, platform)
        if c is not None:
            c["cached"] = True
            return c
    with get_db() as conn:
        result = builder(conn)
    result["cached"] = False
    result["generated_at"] = _now()
    _topic_cache_set(analysis_type, platform, result)
    return result


# ── 路由 ──────────────────────────────────────────────────────────────────────
@app.route("/api/topic/analyze", methods=["GET"])
def topic_analyze_api():
    force = request.args.get("force") == "1"
    return jsonify({
        "platform_topics": _get_or_build("platform_topics", None, _analyze_platform_topics, force),
        "style_guide": _get_or_build("style_guide", None, _analyze_style_guide, force),
        "monetization": _get_or_build("monetization", None, _analyze_monetization, force),
        "optimize": _get_or_build("optimize", None, _analyze_optimize, force),
        "generated_at": _now(),
    })


@app.route("/api/topic/platform-topics", methods=["GET"])
def topic_platform_topics_api():
    force = request.args.get("force") == "1"
    return jsonify(_get_or_build("platform_topics", None, _analyze_platform_topics, force))


@app.route("/api/topic/style-guide", methods=["GET"])
def topic_style_guide_api():
    force = request.args.get("force") == "1"
    result = _get_or_build("style_guide", None, _analyze_style_guide, force)
    platform = request.args.get("platform")
    if platform:
        return jsonify({"platform": platform, "guide": (result.get("guides") or {}).get(platform),
                        "cached": result.get("cached"), "generated_at": result.get("generated_at"),
                        "source": result.get("source")})
    return jsonify(result)


@app.route("/api/topic/monetization", methods=["GET"])
def topic_monetization_api():
    force = request.args.get("force") == "1"
    return jsonify(_get_or_build("monetization", None, _analyze_monetization, force))


@app.route("/api/topic/optimize", methods=["GET"])
def topic_optimize_api():
    force = request.args.get("force") == "1"
    return jsonify(_get_or_build("optimize", None, _analyze_optimize, force))


@app.route("/api/topic/preferences", methods=["GET"])
def topic_preferences_api():
    return jsonify({"preferences": get_topic_preferences()})


@app.route("/api/topic/preferences", methods=["POST"])
def topic_preferences_save_api():
    data = request.get_json(silent=True) or {}
    raw = data.get("preferences") if isinstance(data, dict) else data
    prefs = save_topic_preferences(raw or {})
    return jsonify({"preferences": prefs,
                    "msg": "选题偏向已保存，平台选题缓存已失效，重新生成后生效"})


# ── 手动选题：关键词 / 自然语言 → 热点匹配 ──────────────────────────────────
# 场景：用户明确知道想写什么（如「秋季养生」），但热榜上不一定有同名条目，
# 或者池子太大懒得翻。两段式判定：先本地 n-gram 命中（免费、快、可解释），
# 命中不够再让 LLM 判语义相关（同一件事的不同说法也算）。
MATCH_MAX_CANDIDATES = 240     # 参与匹配的候选热点上限
MATCH_LOCAL_RATIO = 0.34       # 本地命中比例达到该值即视为相关
MATCH_LLM_POOL = 48            # 送 LLM 的候选条数上限（省 token）
MATCH_LLM_MIN_SCORE = 50       # LLM 相关度低于该值不收
MATCH_DEFAULT_HOURS = 72
MATCH_DEFAULT_LIMIT = 30
MATCH_MAX_LIMIT = 120
MATCH_MAX_QUERY = 120


def _match_tokens(text):
    """切匹配 token：CJK 单字 + 相邻二字 + ASCII 词。

    中文没有词边界，纯单字会把「生」这类高频字匹配进来，加 2-gram 能显著压噪音；
    同时保留单字，短查询（如「高考」）不至于只剩一个 gram 时过于严格。
    """
    s = str(text or "").lower()
    tokens = set()
    cjk, word = [], []

    def flush_cjk():
        if not cjk:
            return
        run = "".join(cjk)
        for i, ch in enumerate(run):
            tokens.add(ch)
            if i + 1 < len(run):
                tokens.add(run[i:i + 2])
        cjk.clear()

    def flush_word():
        w = "".join(word)
        if len(w) >= 2:
            tokens.add(w)
        if len(w) >= 4:
            # 英文/数字没有词形变化提示，再补 3-gram，让「Spac」这种前缀查询也能命中 «SpaceX»
            for i in range(len(w) - 2):
                tokens.add(w[i:i + 3])
        word.clear()

    for ch in s:
        if "\u4e00" <= ch <= "\u9fff":
            flush_word()
            cjk.append(ch)
        elif ch.isalnum():
            flush_cjk()
            word.append(ch)
        else:
            flush_cjk()
            flush_word()
    flush_cjk()
    flush_word()
    return tokens


def _hotspot_source_label(platform):
    """newsnow:weibo → 微博；查不到就退回冒号后半段。"""
    sid = str(platform or "").split(":", 1)[-1]
    try:
        src = (_newsnow_source_map() or {}).get(sid) or {}
        name = str(src.get("name") or "").strip()
        if name:
            return name
    except Exception:
        pass
    return sid


def _match_candidates(platform="", hours=MATCH_DEFAULT_HOURS, min_heat=0,
                      limit=MATCH_MAX_CANDIDATES):
    """取候选热点：近 N 小时、可选限定平台、按热度倒序，同标题去重留热度最高那条。"""
    sql = ("SELECT * FROM hotspots WHERE datetime(fetched_at) >= datetime('now','localtime',?) "
           "AND COALESCE(heat_score,0) >= ?")
    params = ["-%d hours" % max(1, int(hours)), max(0, int(min_heat))]
    if platform:
        params.append(platform if str(platform).startswith("newsnow:") else "newsnow:" + str(platform))
        sql += " AND platform = ?"
    sql += " ORDER BY COALESCE(heat_score,0) DESC, id DESC LIMIT ?"
    params.append(max(1, int(limit)))
    with get_db() as conn:
        rows = conn.execute(sql, tuple(params)).fetchall()
    out, seen = [], set()
    for row in rows:
        item = row_to_dict(row)
        title = (item.get("title") or "").strip()
        if not title or title in seen:
            continue
        seen.add(title)
        out.append(item)
    return out


def _match_local(query, cands):
    """本地 n-gram 命中打分，返回 [(score, item)]，按 (score, 热度) 降序。"""
    qt = _match_tokens(query)
    if not qt:
        return []
    scored = []
    for item in cands:
        tt = _match_tokens(item.get("title") or "")
        if not tt:
            continue
        score = len(qt & tt) / float(len(qt))
        if score >= MATCH_LOCAL_RATIO:
            scored.append((round(score, 3), item))
    scored.sort(key=lambda x: (x[0], x[1].get("heat_score") or 0), reverse=True)
    return scored


def _match_llm(query, cands):
    """让 LLM 从候选里挑语义相关的。返回 {标题: (归一化分数, 理由)}；失败返回 {}。"""
    if not cands:
        return {}
    lines = ["%d. %s" % (i, (c.get("title") or "")[:80]) for i, c in enumerate(cands)]
    prompt = [
        {"role": "system", "content": (
            "你是自媒体选题助手。用户想写某个主题，你要从候选热点里挑出【语义相关】的条目——"
            "不要求字面重合，同一件事的不同说法、上下游相关话题都算，但绝不能凑数。"
            "只输出 JSON，不要解释。"
        )},
        {"role": "user", "content": (
            "用户想写的主题：%s\n\n候选热点：\n%s\n\n"
            '请输出 {"matches":[{"index":序号,"score":相关度0-100整数,"reason":"为什么相关，20字内"}]}，'
            "只保留相关度 >= %d 的，按相关度降序，最多 12 条；一条都不相关就输出空数组。"
            % (query, "\n".join(lines), MATCH_LLM_MIN_SCORE)
        )},
    ]
    obj = _llm_json(prompt, temperature=0.2, max_tokens=1200)
    if not isinstance(obj, dict):
        return {}
    out = {}
    for m in (obj.get("matches") or []):
        try:
            idx = int(m.get("index"))
            score = int(m.get("score"))
        except Exception:
            continue
        if not (0 <= idx < len(cands)) or score < MATCH_LLM_MIN_SCORE:
            continue
        title = (cands[idx].get("title") or "").strip()
        if title:
            out[title] = (score / 100.0, str(m.get("reason") or "").strip()[:40])
    return out


def _match_item_payload(item, score, source, reason=""):
    return {
        "id": item.get("id"),
        "title": (item.get("title") or "").strip(),
        "platform": item.get("platform") or "",
        "platform_label": _hotspot_source_label(item.get("platform")),
        "heat_score": int(item.get("heat_score") or 0),
        "fetched_at": item.get("fetched_at") or "",
        "url": item.get("url") or "",
        "score": round(float(score), 3),
        "match_source": source,
        "reason": reason,
    }


@app.route("/api/topic/match-hotspots", methods=["POST"])
def topic_match_hotspots_api():
    """手动输入主题 → 匹配热点；query 为空时退化成「按热度列热点池」。"""
    data = request.get_json(silent=True) or {}
    query = str(data.get("query") or "").strip()[:MATCH_MAX_QUERY]
    platform = str(data.get("platform") or "").strip()
    try:
        hours = int(data.get("hours") or MATCH_DEFAULT_HOURS)
    except Exception:
        hours = MATCH_DEFAULT_HOURS
    try:
        min_heat = int(data.get("min_heat") or 0)
    except Exception:
        min_heat = 0
    try:
        limit = max(1, min(MATCH_MAX_LIMIT, int(data.get("limit") or MATCH_DEFAULT_LIMIT)))
    except Exception:
        limit = MATCH_DEFAULT_LIMIT

    cands = _match_candidates(platform=platform, hours=hours, min_heat=min_heat)

    # 没有关键词：按热度返回热点池（前端「浏览池子」走这条）
    if not query:
        items = [_match_item_payload(c, 0.0, "pool") for c in cands[:limit]]
        return jsonify({"ok": True, "query": "", "platform": platform,
                        "candidates": len(cands), "source": "pool",
                        "message": "共 %d 条候选热点，按热度排序" % len(cands),
                        "items": items})

    # 用标题做 key：候选已按标题去重，标题在本次结果里唯一
    hits = {}
    local = _match_local(query, cands)
    for score, item in local:
        hits[(item.get("title") or "").strip()] = (score, item, "local", "")

    # 本地命中不足才上 LLM：命中够了就意味着字面已经很接近，不必再花钱
    llm_used = False
    if len(local) < 3:
        pool = cands[:MATCH_LLM_POOL]
        llm = _match_llm(query, pool)
        if llm:
            llm_used = True
            for c in pool:
                key = (c.get("title") or "").strip()
                if key not in llm:
                    continue
                score, reason = llm[key]
                prev = hits.get(key)
                if prev and prev[0] >= score:
                    continue
                hits[key] = (score, c, "llm", reason)

    rows = sorted(hits.values(), key=lambda r: (r[0], r[1].get("heat_score") or 0), reverse=True)
    items, dropped = [], 0
    for score, item, src, reason in rows:
        try:
            risk = detect_risk_terms({"title": item.get("title") or ""})
            blocked = [t for t in risk if t.get("level") == "block"]
        except Exception:
            blocked = []
        if blocked:
            # 和自动成稿同一道风控：涉政等硬拦题材不要出现在「可选题」里
            dropped += 1
            app_log("info", "topic.match_risk_filtered", title=(item.get("title") or "")[:40],
                    terms=",".join(str(t.get("term")) for t in blocked[:3]))
            continue
        items.append(_match_item_payload(item, score, src, reason))
        if len(items) >= limit:
            break

    if items:
        source = "llm" if llm_used else "local"
        msg = "匹配到 %d 条相关热点（候选 %d 条，本地命中 %d 条）" % (len(items), len(cands), len(local))
        if dropped:
            msg += "，另有 %d 条因风控已剔除" % dropped
    else:
        source = "none"
        msg = ("热点池里没找到和「%s」相关的热点（候选 %d 条）——"
               "可以直接把它作为自定义主题加入偏好话题" % (query, len(cands)))
    app_log("info", "topic.match_hotspots", query=query[:40], platform=platform,
            candidates=len(cands), local=len(local), llm=llm_used, hits=len(items))
    return jsonify({"ok": True, "query": query, "platform": platform,
                    "candidates": len(cands), "source": source,
                    "message": msg, "items": items})
