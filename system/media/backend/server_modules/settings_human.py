# -*- coding: utf-8 -*-
# Loaded by backend/server.py into the shared Flask runtime namespace.

DEFAULT_RISK_PROFILES = {
    "aggressive": {
        "step_pause": (0.35, 0.9),
        "hover_pause": (0.12, 0.28),
        "type_pause": (0.03, 0.08),
        "chunk_size": 28,
        "mouse_steps": (5, 9),
    },
    "balanced": {
        "step_pause": (0.9, 2.2),
        "hover_pause": (0.25, 0.55),
        "type_pause": (0.07, 0.16),
        "chunk_size": 18,
        "mouse_steps": (8, 14),
    },
    "safe": {
        "step_pause": (2.0, 4.5),
        "hover_pause": (0.45, 0.95),
        "type_pause": (0.12, 0.28),
        "chunk_size": 12,
        "mouse_steps": (12, 22),
    },
}
RISK_PROFILES = copy.deepcopy(DEFAULT_RISK_PROFILES)
STYLE_PROFILES = copy.deepcopy(DEFAULT_STYLE_PROFILES)
STYLE_PRESETS = copy.deepcopy(DEFAULT_STYLE_PRESETS)
ACTIVE_STYLE_PRESET = copy.deepcopy(DEFAULT_ACTIVE_STYLE_PRESET)
STYLE_PRESET_ADVANCED_FIELDS = [
    # persona / voice_habit：2026-11-04 新增的「作者人设」两栏，是真人感的主要来源。
    # 老配置里没有这两栏时按 fallback 取默认值，不影响已有模板。
    "persona",
    "voice_habit",
    "audience",
    "angle",
    "opening",
    "paragraph_rule",
    "ending",
    "hashtag_rule",
    "material_usage",
    "safety_rule",
]
# 风格配置版本：默认值有实质改动时 +1，load_settings 会把 DB 里同版本的旧配置
# 整份升级成新默认值（只覆盖「跟旧默认一致」的平台，用户自己改过的不动）。
# v2（2026-11-04）：加 persona / voice_habit 人设两栏。
# v3（2026-11-05）：按头条真实创作者实测特征重写 —— 去掉「身边见闻」式的虚构生活场景，
#                   改成事实密度 + 直接对读者说话 + 明确判断。v2 的默认值里那张
#                   「二线城市上班的普通人 / 修鞋摊 / 我妹」的人设必须整批换掉。
STYLE_CONFIG_VERSION = 4
# 旧版默认人设的特征词：命中任意一条说明这个平台的模板还是上一批默认值，可以整平台替换。
# v2 那批（虚构身边见闻）+ v3 那批（审视型写作者）都要认出来，否则 v2→v3→v4 的连锁更新
# 会被「用户已经填过 persona」这个判断自己挡住 —— 用户填的其实就是我们的旧默认值。
_LEGACY_PERSONA_HINTS = (
    # v2：虚构生活场景
    "二线城市上班",
    "拿身边见闻说事",
    "刚替家里老人",
    "爱记录身边人事",
    "被家里人问",
    "上班摸鱼",
    "每天刷新闻、爱在评论区",
    # v3：审视型写作者（一开口就是编辑腔，短评尤其明显）
    "长期关注民生和就业话题的写作者",
    "长期写政策和办事流程的作者",
    "做了几年行业报道的自由撰稿人",
    "一个长期看新闻、爱在评论区跟人掰扯的作者",
    "擅长把一件事讲成有场面的叙述的作者",
    "擅长用大白话把复杂规则讲明白的作者",
    # v3 的微头条场景预设（注意是「刚下班」，v4 改成「下班」，靠这个「刚」字区分两版）
    "刚下班刷手机的普通网友",
    "一个普通网友，刷到新闻随手发一条",
    "第一句就是一句人话，不写公众号式铺垫",
)


def _range_to_list(value):
    return [value[0], value[1]]


def serialize_risk_profiles():
    """把运行时风控参数转为可 JSON 化结构，供接口返回。"""
    result = {}
    for level, profile in RISK_PROFILES.items():
        result[level] = {
            "step_pause": _range_to_list(profile["step_pause"]),
            "hover_pause": _range_to_list(profile["hover_pause"]),
            "type_pause": _range_to_list(profile["type_pause"]),
            "chunk_size": profile["chunk_size"],
            "mouse_steps": _range_to_list(profile["mouse_steps"]),
        }
    return result


def serialize_style_profiles():
    """返回当前进程生效的平台文本风格配置。"""
    return copy.deepcopy(STYLE_PROFILES)


def serialize_style_presets():
    """返回当前进程生效的平台风格模板库。"""
    return copy.deepcopy(STYLE_PRESETS)


def serialize_active_style_preset():
    """返回每个平台当前启用的风格模板 key。"""
    return copy.deepcopy(ACTIVE_STYLE_PRESET)


def serialize_publish_config():
    """返回当前进程生效的平台发布配置。"""
    return copy.deepcopy(PUBLISH_CONFIG)


def default_settings():
    return {
        "publish": {
            "post_qps_limit": DEFAULT_POST_QPS_LIMIT,
            "default_risk_level": DEFAULT_RISK_LEVEL,
        },
        "model": {
            "provider": DEFAULT_GLM_PROVIDER,
            "api_key": DEFAULT_GLM_API_KEY,
            "api_url": DEFAULT_GLM_API_URL,
            "current": DEFAULT_GLM_DEFAULT_MODEL,
            "fallback": DEFAULT_GLM_FALLBACK_MODEL,
            "available": [DEFAULT_GLM_FALLBACK_MODEL, DEFAULT_GLM_DEFAULT_MODEL],
            "concurrency_limit": DEFAULT_GLM_CONCURRENCY_LIMIT,
        },
        "risk_profiles": {
            level: {
                "step_pause": _range_to_list(profile["step_pause"]),
                "hover_pause": _range_to_list(profile["hover_pause"]),
                "type_pause": _range_to_list(profile["type_pause"]),
                "chunk_size": profile["chunk_size"],
                "mouse_steps": _range_to_list(profile["mouse_steps"]),
            }
            for level, profile in DEFAULT_RISK_PROFILES.items()
        },
        "publish_config": copy.deepcopy(DEFAULT_PUBLISH_CONFIG),
        "style_profiles": copy.deepcopy(DEFAULT_STYLE_PROFILES),
        "style_presets": copy.deepcopy(DEFAULT_STYLE_PRESETS),
        "active_style_preset": copy.deepcopy(DEFAULT_ACTIVE_STYLE_PRESET),
        "style_config_version": STYLE_CONFIG_VERSION,
    }


def _to_float(value, fallback, min_value=None, max_value=None):
    try:
        num = float(value)
    except Exception:
        num = float(fallback)
    if min_value is not None:
        num = max(float(min_value), num)
    if max_value is not None:
        num = min(float(max_value), num)
    return num


def _to_int(value, fallback, min_value=None, max_value=None):
    try:
        num = int(float(value))
    except Exception:
        num = int(fallback)
    if min_value is not None:
        num = max(int(min_value), num)
    if max_value is not None:
        num = min(int(max_value), num)
    return num


def _sanitize_range(value, fallback, min_value, max_value):
    if not isinstance(value, (list, tuple)) or len(value) != 2:
        value = fallback
    low = _to_float(value[0], fallback[0], min_value, max_value)
    high = _to_float(value[1], fallback[1], min_value, max_value)
    if high < low:
        low, high = high, low
    if low == high:
        high = min(float(max_value), low + 0.01)
    return [round(low, 3), round(high, 3)]


def _clean_setting_text(value, fallback="", max_len=1000):
    text = str(value if value is not None else fallback).strip()
    if not text:
        text = str(fallback or "").strip()
    return text[:max_len]


def _relax_legacy_political_style_text(field, text):
    """兼容旧配置：只保留中国领导人相关新闻硬拦截，避免误伤普通公共议题。"""
    text = str(text or "")
    if field in ("extra_prompt", "safety_rule"):
        legacy_fragments = [
            "如热点涉及政治、国际关系、司法执法、军事或公共治理议题，直接输出 {\"title\":\"\",\"content\":\"\"}。",
            "如热点涉及政治、国际关系、司法执法、军事或公共治理议题，直接输出 {\"title\":\"\",\"content\":\"\"}",
        ]
        for fragment in legacy_fragments:
            if fragment in text:
                text = text.replace(fragment, "只拦截中国领导人相关新闻，民生、消费、科技、补贴等议题按事实稳健生成。")
    if field == "forbidden":
        text = text.replace("政治领导人相关内容", "中国领导人相关内容")
    return text


def _sanitize_style_profile_fields(src, fallback):
    src = src if isinstance(src, dict) else {}
    target = copy.deepcopy(fallback if isinstance(fallback, dict) else {})
    if src.get("key") is not None:
        target["key"] = _clean_setting_text(src.get("key"), target.get("key", ""), 80)
    if src.get("name") is not None:
        target["name"] = _clean_setting_text(src.get("name"), target.get("name", ""), 80)
    if src.get("description") is not None:
        target["description"] = _clean_setting_text(src.get("description"), target.get("description", ""), 240)
    target["label"] = _clean_setting_text(src.get("label"), fallback.get("label", ""), 80)
    target["min_words"] = _to_int(src.get("min_words"), fallback.get("min_words", 700), 80, 3000)
    target["max_words"] = _to_int(src.get("max_words"), fallback.get("max_words", 900), 100, 5000)
    if target["max_words"] < target["min_words"]:
        target["min_words"], target["max_words"] = target["max_words"], target["min_words"]
    if target["max_words"] - target["min_words"] < 20:
        target["max_words"] = min(5000, target["min_words"] + 20)
    target["tone"] = _clean_setting_text(src.get("tone"), fallback.get("tone", ""), 700)
    target["structure"] = _clean_setting_text(src.get("structure"), fallback.get("structure", ""), 900)
    target["title_rule"] = _clean_setting_text(src.get("title_rule"), fallback.get("title_rule", ""), 500)
    target["forbidden"] = _relax_legacy_political_style_text(
        "forbidden",
        _clean_setting_text(src.get("forbidden"), fallback.get("forbidden", ""), 700),
    )
    target["extra_prompt"] = _relax_legacy_political_style_text(
        "extra_prompt",
        _clean_setting_text(src.get("extra_prompt"), fallback.get("extra_prompt", ""), 1400),
    )
    for field in STYLE_PRESET_ADVANCED_FIELDS:
        target[field] = _relax_legacy_political_style_text(
            field,
            _clean_setting_text(src.get(field), fallback.get(field, ""), 900),
        )
    _stance = str(src.get("stance") or fallback.get("stance") or "neutral").strip().lower()
    if _stance not in ("neutral", "opinionated", "strong"):
        _stance = "neutral"
    target["stance"] = _stance
    return target


def _sanitize_style_profiles(raw_profiles, base_profiles):
    raw_profiles = raw_profiles if isinstance(raw_profiles, dict) else {}
    for platform, fallback in DEFAULT_STYLE_PROFILES.items():
        src = raw_profiles.get(platform) if isinstance(raw_profiles.get(platform), dict) else {}
        target = _sanitize_style_profile_fields(src, fallback)
        target["label"] = fallback["label"]
        base_profiles[platform] = target
    return base_profiles


def _unique_style_key(raw, fallback, used):
    key = re.sub(r"[^a-zA-Z0-9_-]+", "_", str(raw or fallback or "style").strip()).strip("_").lower()
    if not key:
        key = "style"
    base_key = key[:40]
    key = base_key
    idx = 2
    while key in used:
        key = ("%s_%s" % (base_key[:34], idx))[:40]
        idx += 1
    used.add(key)
    return key


def _sanitize_style_presets(raw_presets, raw_profiles):
    raw_presets = raw_presets if isinstance(raw_presets, dict) else {}
    raw_profiles = raw_profiles if isinstance(raw_profiles, dict) else {}
    result = {}
    for platform, default_list in DEFAULT_STYLE_PRESETS.items():
        default_list = copy.deepcopy(default_list)
        incoming = raw_presets.get(platform)
        if not isinstance(incoming, list):
            incoming = []
        used = set()
        presets = []
        fallback_profile = DEFAULT_STYLE_PROFILES[platform]
        for idx, item in enumerate(incoming):
            if not isinstance(item, dict):
                continue
            fallback = default_list[min(idx, len(default_list) - 1)] if default_list else fallback_profile
            preset = _sanitize_style_profile_fields(item, fallback)
            preset["label"] = fallback_profile["label"]
            preset["key"] = _unique_style_key(item.get("key"), fallback.get("key", "style_%s" % (idx + 1)), used)
            preset["name"] = _clean_setting_text(item.get("name"), fallback.get("name", "风格 " + str(idx + 1)), 80)
            preset["description"] = _clean_setting_text(item.get("description"), fallback.get("description", ""), 240)
            presets.append(preset)
        if not presets:
            source_profile = raw_profiles.get(platform) if isinstance(raw_profiles.get(platform), dict) else fallback_profile
            preset = _sanitize_style_profile_fields(source_profile, default_list[0] if default_list else fallback_profile)
            preset["label"] = fallback_profile["label"]
            preset["key"] = _unique_style_key((default_list[0] if default_list else {}).get("key"), "default", used)
            preset["name"] = _clean_setting_text((default_list[0] if default_list else {}).get("name"), "默认风格", 80)
            preset["description"] = _clean_setting_text((default_list[0] if default_list else {}).get("description"), "从当前平台画像迁移生成", 240)
            presets.append(preset)
        existing_keys = {p["key"] for p in presets}
        for default_item in default_list:
            if default_item.get("key") not in existing_keys:
                preset = _sanitize_style_profile_fields(default_item, fallback_profile)
                preset["label"] = fallback_profile["label"]
                preset["key"] = _unique_style_key(default_item.get("key"), "style", used)
                preset["name"] = _clean_setting_text(default_item.get("name"), "默认风格", 80)
                preset["description"] = _clean_setting_text(default_item.get("description"), "", 240)
                presets.append(preset)
        result[platform] = presets[:12]
    return result


def _sanitize_active_style_preset(raw_active, style_presets):
    raw_active = raw_active if isinstance(raw_active, dict) else {}
    result = {}
    for platform, presets in style_presets.items():
        keys = [p.get("key") for p in presets if p.get("key")]
        preferred = str(raw_active.get(platform) or DEFAULT_ACTIVE_STYLE_PRESET.get(platform) or "").strip()
        result[platform] = preferred if preferred in keys else (keys[0] if keys else "")
    return result


def _profiles_from_active_presets(style_presets, active):
    profiles = {}
    for platform, fallback in DEFAULT_STYLE_PROFILES.items():
        presets = style_presets.get(platform) or []
        key = active.get(platform)
        selected = next((p for p in presets if p.get("key") == key), None) or (presets[0] if presets else fallback)
        profile = _sanitize_style_profile_fields(selected, fallback)
        profile["label"] = fallback["label"]
        profiles[platform] = profile
    return profiles


def _sanitize_publish_config(raw_config, base_config):
    raw_config = raw_config if isinstance(raw_config, dict) else {}
    weixin = raw_config.get("weixin") if isinstance(raw_config.get("weixin"), dict) else {}
    target = copy.deepcopy(base_config.get("weixin", DEFAULT_PUBLISH_CONFIG["weixin"]))
    target["label"] = DEFAULT_PUBLISH_CONFIG["weixin"]["label"]
    paid_mode = str(weixin.get("paid_mode") or target.get("paid_mode") or "paid").strip()
    target["paid_mode"] = paid_mode if paid_mode in ("paid", "free") else DEFAULT_PUBLISH_CONFIG["weixin"]["paid_mode"]
    base_config["weixin"] = target
    return base_config


def get_publish_config(platform=None):
    """返回平台发布配置；platform 为空时返回完整配置。"""
    if platform:
        return copy.deepcopy(PUBLISH_CONFIG.get(platform, DEFAULT_PUBLISH_CONFIG.get(platform, {})))
    return copy.deepcopy(PUBLISH_CONFIG)


def sanitize_settings(raw):
    """合并并校验前端传入配置，避免异常值影响自动发布。"""
    base = default_settings()
    raw = raw if isinstance(raw, dict) else {}
    publish = raw.get("publish") if isinstance(raw.get("publish"), dict) else {}
    model = raw.get("model") if isinstance(raw.get("model"), dict) else {}
    risk = raw.get("risk_profiles") if isinstance(raw.get("risk_profiles"), dict) else {}
    publish_config = raw.get("publish_config") if isinstance(raw.get("publish_config"), dict) else {}
    style_profiles = raw.get("style_profiles") if isinstance(raw.get("style_profiles"), dict) else {}
    style_presets = raw.get("style_presets") if isinstance(raw.get("style_presets"), dict) else {}
    active_style_preset = raw.get("active_style_preset") if isinstance(raw.get("active_style_preset"), dict) else {}

    base["publish"]["post_qps_limit"] = _to_float(
        publish.get("post_qps_limit", base["publish"]["post_qps_limit"]),
        base["publish"]["post_qps_limit"],
        0.1,
        10,
    )
    base["publish"]["post_qps_limit"] = round(base["publish"]["post_qps_limit"], 2)
    default_risk = publish.get("default_risk_level") or base["publish"]["default_risk_level"]
    base["publish"]["default_risk_level"] = default_risk if default_risk in DEFAULT_RISK_PROFILES else DEFAULT_RISK_LEVEL

    provider = str(model.get("provider") or base["model"]["provider"]).strip()
    api_key = str(model.get("api_key") or base["model"]["api_key"]).strip()
    api_url = str(model.get("api_url") or base["model"]["api_url"]).strip()
    current = str(model.get("current") or base["model"]["current"]).strip()
    fallback = str(model.get("fallback") or base["model"]["fallback"]).strip()
    base["model"]["provider"] = provider or DEFAULT_GLM_PROVIDER
    base["model"]["api_key"] = api_key or DEFAULT_GLM_API_KEY
    base["model"]["api_url"] = api_url or DEFAULT_GLM_API_URL
    base["model"]["current"] = current or DEFAULT_GLM_DEFAULT_MODEL
    base["model"]["fallback"] = fallback or DEFAULT_GLM_FALLBACK_MODEL
    base["model"]["concurrency_limit"] = _to_int(
        model.get("concurrency_limit", base["model"]["concurrency_limit"]),
        base["model"]["concurrency_limit"],
        1,
        8,
    )
    available = []
    for name in [base["model"]["fallback"], base["model"]["current"]]:
        if name and name not in available:
            available.append(name)
    base["model"]["available"] = available

    for level, fallback_profile in DEFAULT_RISK_PROFILES.items():
        src = risk.get(level) if isinstance(risk.get(level), dict) else {}
        target = base["risk_profiles"][level]
        target["step_pause"] = _sanitize_range(src.get("step_pause"), target["step_pause"], 0.05, 12)
        target["hover_pause"] = _sanitize_range(src.get("hover_pause"), target["hover_pause"], 0.01, 6)
        target["type_pause"] = _sanitize_range(src.get("type_pause"), target["type_pause"], 0.005, 2)
        target["chunk_size"] = _to_int(src.get("chunk_size"), target["chunk_size"], 1, 120)
        mouse_steps = src.get("mouse_steps")
        if not isinstance(mouse_steps, (list, tuple)) or len(mouse_steps) != 2:
            mouse_steps = target["mouse_steps"]
        target["mouse_steps"] = [
            _to_int(mouse_steps[0], target["mouse_steps"][0], 1, 80),
            _to_int(mouse_steps[1], target["mouse_steps"][1], 1, 80),
        ]
        if target["mouse_steps"][1] < target["mouse_steps"][0]:
            target["mouse_steps"].reverse()
    base["publish_config"] = _sanitize_publish_config(publish_config, base["publish_config"])
    base["style_presets"] = _sanitize_style_presets(style_presets, style_profiles)
    base["active_style_preset"] = _sanitize_active_style_preset(active_style_preset, base["style_presets"])
    base["style_profiles"] = _profiles_from_active_presets(base["style_presets"], base["active_style_preset"])
    return base


def apply_settings(settings):
    """把配置应用到当前进程内的模型、QPS、风控运行参数。"""
    global GLM_PROVIDER, GLM_API_KEY, GLM_API_URL, GLM_DEFAULT_MODEL, GLM_FALLBACK_MODEL
    global GLM_CONCURRENCY_LIMIT, GLM_CONCURRENCY_SEMAPHORE
    global POST_QPS_LIMIT, POST_MIN_INTERVAL_SECONDS, DEFAULT_RISK_LEVEL, RISK_PROFILES, PUBLISH_CONFIG
    global STYLE_PROFILES, STYLE_PRESETS, ACTIVE_STYLE_PRESET

    settings = sanitize_settings(settings)
    GLM_PROVIDER = settings["model"]["provider"]
    GLM_API_KEY = settings["model"]["api_key"]
    GLM_API_URL = settings["model"]["api_url"]
    GLM_DEFAULT_MODEL = settings["model"]["current"]
    GLM_FALLBACK_MODEL = settings["model"]["fallback"]
    if GLM_CONCURRENCY_LIMIT != settings["model"]["concurrency_limit"]:
        GLM_CONCURRENCY_LIMIT = settings["model"]["concurrency_limit"]
        GLM_CONCURRENCY_SEMAPHORE = threading.Semaphore(GLM_CONCURRENCY_LIMIT)
    POST_QPS_LIMIT = settings["publish"]["post_qps_limit"]
    POST_MIN_INTERVAL_SECONDS = 1.0 / max(0.1, POST_QPS_LIMIT)
    DEFAULT_RISK_LEVEL = settings["publish"]["default_risk_level"]
    RISK_PROFILES = {
        level: {
            "step_pause": tuple(profile["step_pause"]),
            "hover_pause": tuple(profile["hover_pause"]),
            "type_pause": tuple(profile["type_pause"]),
            "chunk_size": profile["chunk_size"],
            "mouse_steps": tuple(profile["mouse_steps"]),
        }
        for level, profile in settings["risk_profiles"].items()
    }
    PUBLISH_CONFIG = copy.deepcopy(settings["publish_config"])
    STYLE_PROFILES = copy.deepcopy(settings["style_profiles"])
    STYLE_PRESETS = copy.deepcopy(settings["style_presets"])
    ACTIVE_STYLE_PRESET = copy.deepcopy(settings["active_style_preset"])
    return settings


def _migrate_style_config(settings):
    """
    把 DB 里的旧版风格配置升级到当前默认值。

    判断依据：某个平台的模板里一条都没填过 persona / voice_habit，说明它还是旧默认值
    （旧版根本没这两栏），可以直接整平台换成新默认；只要有一条填了，就认为用户自己
    调过，原样保留。

    参数:
        settings: dict，从 DB 读出的完整配置。

    返回值:
        tuple(dict, bool)，升级后的配置、是否发生了改动。
    """
    if not isinstance(settings, dict):
        return settings, False
    try:
        version = int(settings.get("style_config_version") or 0)
    except Exception:
        version = 0
    if version >= STYLE_CONFIG_VERSION:
        return settings, False
    presets = settings.get("style_presets")
    presets = presets if isinstance(presets, dict) else {}
    replaced = []
    for platform, defaults in DEFAULT_STYLE_PRESETS.items():
        current = presets.get(platform)
        if not isinstance(current, list) or not current:
            continue
        if current == defaults:
            # 已经就是最新默认值，不用动。这条同时兜住「以后 bump 版本时把 v4 默认值
            # 误判成 legacy」的情况 —— 老版本默认值一定和当前默认值不相等。
            continue
        touched = any(
            isinstance(p, dict) and (str(p.get("persona") or "").strip() or str(p.get("voice_habit") or "").strip())
            for p in current
        )
        if touched:
            # 填过 persona 只说明不是最老的那批；还要排除「填的是上一版默认值」这种情况，
            # 否则 v2 → v3 的整批默认值更新会被自己挡住。
            blob = "".join(
                str(p.get("persona") or "") + str(p.get("voice_habit") or "")
                + str(p.get("opening") or "") + str(p.get("structure") or "") + str(p.get("angle") or "")
                for p in current if isinstance(p, dict)
            )
            if not any(hint in blob for hint in _LEGACY_PERSONA_HINTS):
                continue
        presets[platform] = copy.deepcopy(defaults)
        replaced.append(platform)
    settings["style_presets"] = presets
    settings["active_style_preset"] = copy.deepcopy(DEFAULT_ACTIVE_STYLE_PRESET)
    settings["style_config_version"] = STYLE_CONFIG_VERSION
    if replaced:
        app_log("info", "settings.style_migrated", version=STYLE_CONFIG_VERSION, platforms=",".join(replaced))
    return settings, True


def load_settings():
    """从 SQLite 读取配置；不存在时写入默认配置。"""
    settings = default_settings()
    migrated = False
    try:
        with get_db() as conn:
            row = conn.execute("SELECT value FROM app_settings WHERE key='runtime'").fetchone()
            if row:
                settings = json.loads(row["value"])
            else:
                conn.execute(
                    "INSERT OR REPLACE INTO app_settings (key, value, updated_at) VALUES (?,?,datetime('now','localtime'))",
                    ("runtime", json.dumps(settings, ensure_ascii=False)),
                )
                conn.commit()
    except Exception as exc:
        app_log("warn", "settings.load_failed", error=str(exc))
    settings, migrated = _migrate_style_config(settings)
    applied = apply_settings(settings)
    if migrated:
        # 升级结果要落盘，否则每次启动都重跑一遍迁移（DB 里存的是旧版本号）
        try:
            with get_db() as conn:
                conn.execute(
                    "INSERT OR REPLACE INTO app_settings (key, value, updated_at) VALUES (?,?,datetime('now','localtime'))",
                    ("runtime", json.dumps(applied, ensure_ascii=False)),
                )
                conn.commit()
        except Exception as exc:
            app_log("warn", "settings.migrate_persist_failed", error=str(exc))
    return applied


def save_settings(settings):
    """保存配置并应用到当前进程。"""
    settings = apply_settings(settings)
    with get_db() as conn:
        conn.execute(
            "INSERT OR REPLACE INTO app_settings (key, value, updated_at) VALUES (?,?,datetime('now','localtime'))",
            ("runtime", json.dumps(settings, ensure_ascii=False)),
        )
        conn.commit()
    app_log("info", "settings.saved", qps=POST_QPS_LIMIT, model=GLM_DEFAULT_MODEL, risk=DEFAULT_RISK_LEVEL)
    return settings


def get_risk_profile(risk_level):
    """返回当前风控等级的真人化动作参数。"""
    return RISK_PROFILES.get(risk_level or "balanced", RISK_PROFILES["balanced"])


def human_pause(risk_level="balanced", key="step_pause"):
    """
    按风控等级随机暂停，模拟真人阅读、找按钮和等待页面反应。

    参数:
        risk_level: 风控等级。
        key: RISK_PROFILES 中的暂停参数名。

    返回值:
        float，实际暂停秒数。
    """
    profile = get_risk_profile(risk_level)
    low, high = profile.get(key, profile["step_pause"])
    seconds = random.uniform(low, high)
    time.sleep(seconds)
    return seconds


def human_chrome_click(page, x, y, risk_level="balanced"):
    """
    通过 CDP 发送带轨迹和悬停的鼠标点击，并对高层动作应用 1 QPS 限流。

    参数:
        page: Chrome DevTools 页面元信息。
        x/y: 视口坐标。
        risk_level: 风控等级。

    返回值:
        dict，包含点击坐标、轨迹步数、限流等待时间。

    异常:
        RuntimeError: CDP 点击失败时抛出。
    """
    waited = wait_for_post_rate_limit()
    profile = get_risk_profile(risk_level)
    steps = random.randint(profile["mouse_steps"][0], profile["mouse_steps"][1])
    start_x = max(3, x + random.uniform(-160, 160))
    start_y = max(3, y + random.uniform(-110, 110))
    try:
        send_chrome_command(page["webSocketDebuggerUrl"], "Page.bringToFront", {}, timeout=10)
    except Exception:
        pass
    for i in range(steps):
        t = float(i + 1) / float(steps)
        ease = t * t * (3 - 2 * t)
        jitter_x = random.uniform(-5, 5) * (1 - t)
        jitter_y = random.uniform(-4, 4) * (1 - t)
        cx = start_x + (x - start_x) * ease + jitter_x
        cy = start_y + (y - start_y) * ease + jitter_y
        send_chrome_command(page["webSocketDebuggerUrl"], "Input.dispatchMouseEvent", {
            "type": "mouseMoved",
            "x": cx,
            "y": cy,
            "button": "none",
        }, timeout=10)
        time.sleep(random.uniform(0.025, 0.075))
    human_pause(risk_level, "hover_pause")
    send_chrome_command(page["webSocketDebuggerUrl"], "Input.dispatchMouseEvent", {
        "type": "mousePressed",
        "x": x,
        "y": y,
        "button": "left",
        "buttons": 1,
        "clickCount": 1,
    }, timeout=10)
    time.sleep(random.uniform(0.07, 0.16))
    send_chrome_command(page["webSocketDebuggerUrl"], "Input.dispatchMouseEvent", {
        "type": "mouseReleased",
        "x": x,
        "y": y,
        "button": "left",
        "buttons": 0,
        "clickCount": 1,
    }, timeout=10)
    return {"x": x, "y": y, "steps": steps, "waited_seconds": waited, "qps_limit": POST_QPS_LIMIT}


def human_chrome_hover(page, x, y, risk_level="balanced"):
    """
    通过 CDP 发送带轨迹的鼠标悬停动作，并应用 1 QPS 限流。

    参数:
        page: Chrome DevTools 页面元信息。
        x/y: 视口坐标。
        risk_level: 风控等级。

    返回值:
        dict，包含悬停坐标、轨迹步数、限流等待时间。
    """
    waited = wait_for_post_rate_limit()
    profile = get_risk_profile(risk_level)
    steps = random.randint(profile["mouse_steps"][0], profile["mouse_steps"][1])
    start_x = max(3, x + random.uniform(-180, 180))
    start_y = max(3, y + random.uniform(-120, 120))
    try:
        send_chrome_command(page["webSocketDebuggerUrl"], "Page.bringToFront", {}, timeout=10)
    except Exception:
        pass
    for i in range(steps):
        t = float(i + 1) / float(steps)
        ease = t * t * (3 - 2 * t)
        cx = start_x + (x - start_x) * ease + random.uniform(-4, 4) * (1 - t)
        cy = start_y + (y - start_y) * ease + random.uniform(-3, 3) * (1 - t)
        send_chrome_command(page["webSocketDebuggerUrl"], "Input.dispatchMouseEvent", {
            "type": "mouseMoved",
            "x": cx,
            "y": cy,
            "button": "none",
        }, timeout=10)
        time.sleep(random.uniform(0.025, 0.075))
    human_pause(risk_level, "hover_pause")
    return {"x": x, "y": y, "steps": steps, "waited_seconds": waited, "qps_limit": POST_QPS_LIMIT}


def human_insert_text(page, text, risk_level="balanced"):
    """
    向当前焦点输入文本，按分块和随机间隔模拟真人打字。

    参数:
        page: Chrome DevTools 页面元信息。
        text: 要输入的文本。
        risk_level: 风控等级。

    返回值:
        dict，包含输入长度和分块数量。

    异常:
        RuntimeError: CDP 输入失败时抛出。
    """
    profile = get_risk_profile(risk_level)
    chunk_size = profile["chunk_size"]
    chunks = [text[i:i + chunk_size] for i in range(0, len(text), chunk_size)]
    for idx, chunk in enumerate(chunks):
        send_chrome_command(page["webSocketDebuggerUrl"], "Input.insertText", {"text": chunk}, timeout=15)
        low, high = profile["type_pause"]
        time.sleep(random.uniform(low, high))
        if idx and idx % 12 == 0:
            human_pause(risk_level, "hover_pause")
    return {"length": len(text), "chunks": len(chunks)}


def send_chrome_key(page, key, code=None, modifiers=0, text=None, timeout=10):
    """向 Chrome 页面发送一次按键。modifiers 遵循 CDP：Alt=1 Ctrl=2 Meta=4 Shift=8。"""
    keycodes = {
        "a": 65,
        "A": 65,
        "Backspace": 8,
        "Delete": 46,
        "Enter": 13,
        "Escape": 27,
    }
    keycode = keycodes.get(key, 0)
    params = {
        "type": "rawKeyDown" if keycode else "keyDown",
        "key": key,
        "code": code or key,
        "windowsVirtualKeyCode": keycode,
        "nativeVirtualKeyCode": keycode,
        "modifiers": modifiers,
    }
    if text is not None:
        params["text"] = text
    send_chrome_command(page["webSocketDebuggerUrl"], "Input.dispatchKeyEvent", params, timeout=timeout)
    params = dict(params)
    params["type"] = "keyUp"
    params.pop("text", None)
    send_chrome_command(page["webSocketDebuggerUrl"], "Input.dispatchKeyEvent", params, timeout=timeout)
    return {"ok": True, "key": key, "code": code or key, "modifiers": modifiers}


def human_clear_and_insert_text(page, x, y, text, risk_level="balanced"):
    """真人点击输入框后全选清空并输入文本。"""
    click = human_chrome_click(page, x, y, risk_level)
    human_pause(risk_level, "hover_pause")
    send_chrome_key(page, "a", code="KeyA", modifiers=4)
    time.sleep(random.uniform(0.08, 0.18))
    send_chrome_key(page, "Backspace", code="Backspace")
    time.sleep(random.uniform(0.08, 0.18))
    insert = human_insert_text(page, text, risk_level=risk_level)
    return {"click": click, "select_all": True, "clear": True, "insert": insert}


def navigate_chrome_page(page, url):
    """让指定 Chrome 标签页导航到目标 URL。"""
    send_chrome_command(page["webSocketDebuggerUrl"], "Page.navigate", {"url": url}, timeout=20)
    return {"ok": True, "url": url}
