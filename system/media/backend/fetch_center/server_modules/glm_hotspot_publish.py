# -*- coding: utf-8 -*-
# Loaded by backend/server.py into the shared Flask runtime namespace.

def call_glm_chat(messages, model=None, temperature=0.7, max_tokens=1500, response_format=None):
    """大模型调用统一入口：走 backend/llm_adapter.py（OpenAI 兼容接口）。"""
    import json as _json
    import re as _re
    from llm_adapter import chat as _adapter_chat

    want_json = bool(response_format and response_format.get("type") == "json_object")
    msgs = [dict(m) for m in messages]
    if want_json and msgs:
        msgs[-1]["content"] = str(msgs[-1].get("content") or "") + "\n\n只输出一个合法的 JSON，不要任何解释，不要使用代码块。"
    app_log("info", "llm.adapter.request", model=model or "default",
            msg_len=sum(len(str(m.get("content", ""))) for m in messages))
    text = _adapter_chat(messages=msgs, model=model, temperature=temperature).strip()
    if not text:
        raise RuntimeError("模型返回空内容")
    if want_json:
        cleaned = _re.sub(r"^```(?:json)?\s*|\s*```$", "", text, flags=_re.I).strip()
        _json.loads(cleaned)
        text = cleaned
    app_log("info", "llm.adapter.response", length=len(text), preview=text[:120])
    return text


def _call_glm_chat_direct(messages, model=None, temperature=0.7, max_tokens=1500, response_format=None):
    """
    调用智谱 GLM Chat Completions 接口生成内容，使用全局信号量控制并发为 2。

    参数:
        messages: list[dict]，对话消息列表，例如 [{"role": "user", "content": "..."}]。
        model: str，可选，模型名称，默认 GLM_DEFAULT_MODEL。
        temperature: float，可选，采样温度。
        max_tokens: int，可选，最大生成 token 数。
        response_format: dict，可选，例如 {"type": "json_object"} 强制 JSON 输出。

    返回值:
        str，模型生成的文本内容（已 strip）。

    异常:
        RuntimeError: GLM API 返回错误状态、网络异常或响应为空时抛出。
    """
    payload = {
        "model": model or GLM_DEFAULT_MODEL,
        "messages": messages,
        "temperature": temperature,
        "max_tokens": max_tokens,
    }
    if response_format:
        payload["response_format"] = response_format
    headers = {
        "Authorization": "Bearer " + GLM_API_KEY,
        "Content-Type": "application/json",
    }
    app_log("info", "glm.request", model=payload["model"], msg_len=sum(len(m.get("content", "")) for m in messages))
    with GLM_CONCURRENCY_SEMAPHORE:
        try:
            resp = requests.post(GLM_API_URL, json=payload, headers=headers, timeout=60)
        except Exception as exc:
            app_log("error", "glm.exception", error=str(exc))
            raise RuntimeError("GLM 请求异常: " + str(exc))
    if resp.status_code != 200:
        app_log("error", "glm.http_error", status=resp.status_code, body=resp.text[:300])
        raise RuntimeError("GLM 返回 HTTP " + str(resp.status_code) + ": " + resp.text[:300])
    try:
        data = resp.json()
    except Exception as exc:
        app_log("error", "glm.bad_json", error=str(exc), body=resp.text[:300])
        raise RuntimeError("GLM 响应不是 JSON: " + str(exc))
    if "error" in data and data.get("error"):
        app_log("error", "glm.api_error", error=data.get("error"))
        raise RuntimeError("GLM 错误: " + json.dumps(data["error"], ensure_ascii=False))
    choices = data.get("choices") or []
    if not choices:
        app_log("error", "glm.no_choices", data=str(data)[:300])
        raise RuntimeError("GLM 无返回 choices: " + json.dumps(data, ensure_ascii=False)[:300])
    content = (choices[0].get("message") or {}).get("content") or ""
    content = content.strip()
    if not content:
        app_log("error", "glm.empty_content")
        raise RuntimeError("GLM 返回空内容")
    app_log("info", "glm.response", length=len(content), preview=content[:120])
    return content


def get_style_preset_profile(target_platform, style_key=None):
    platform = target_platform if target_platform in DEFAULT_STYLE_PROFILES else "baijiahao"
    presets = STYLE_PRESETS.get(platform) or []
    preferred = str(style_key or ACTIVE_STYLE_PRESET.get(platform) or "").strip()
    selected = next((p for p in presets if p.get("key") == preferred), None)
    if not selected and presets:
        selected = presets[0]
    return copy.deepcopy(selected) if selected else None


def get_style_profile(target_platform, style_key=None):
    platform = target_platform if target_platform in DEFAULT_STYLE_PROFILES else "baijiahao"
    if style_key:
        preset = get_style_preset_profile(platform, style_key)
        if preset:
            return preset
    return copy.deepcopy(STYLE_PROFILES.get(platform) or DEFAULT_STYLE_PROFILES[platform])


def build_style_prompt(profile):
    min_words = _to_int(profile.get("min_words"), 700, 80, 5000)
    max_words = _to_int(profile.get("max_words"), 900, 100, 5000)
    if max_words < min_words:
        min_words, max_words = max_words, min_words
    parts = [
        "标题规则：" + _clean_setting_text(profile.get("title_rule"), "标题不超过 30 个汉字，吸引人但不夸张", 500),
        "正文长度：%s~%s 字" % (min_words, max_words),
        "语气风格：" + _clean_setting_text(profile.get("tone"), "客观、稳健、事实导向", 700),
        "结构要求：" + _clean_setting_text(profile.get("structure"), "结构清晰，分段适合手机阅读", 900),
    ]
    forbidden = _clean_setting_text(profile.get("forbidden"), "", 700)
    if forbidden:
        parts.append("禁止出现或尽量规避：" + forbidden)
    extra_prompt = _clean_setting_text(profile.get("extra_prompt"), "", 1200)
    if extra_prompt:
        parts.append("额外要求：" + extra_prompt)
    advanced_fields = [
        ("目标读者", "audience"),
        ("选题角度", "angle"),
        ("开头方式", "opening"),
        ("段落节奏", "paragraph_rule"),
        ("结尾方式", "ending"),
        ("话题标签规则", "hashtag_rule"),
        ("参考素材使用", "material_usage"),
        ("安全边界", "safety_rule"),
    ]
    for label, key in advanced_fields:
        value = _clean_setting_text(profile.get(key), "", 900)
        if value:
            parts.append(label + "：" + value)
    return "\n".join("- " + p for p in parts if p)


def parse_glm_article_json(raw, context="GLM 输出"):
    text = str(raw or "").strip()
    fence_match = re.match(r"^```(?:json)?\s*([\s\S]*?)\s*```$", text, re.IGNORECASE)
    if fence_match:
        text = fence_match.group(1).strip()
    obj = None
    try:
        obj = json.loads(text)
    except Exception:
        try:
            start = text.index("{")
            end = text.rindex("}")
            obj = json.loads(text[start:end + 1])
        except Exception:
            title_m = re.search(r'(?:^|\n)\s*[#＃]?\s*(?:标题|title)\s*[:：]\s*(.+)', text, re.IGNORECASE)
            body_m = re.search(r'(?:^|\n)\s*[#＃]?\s*(?:正文|content|body)\s*[:：]\s*([\s\S]+)', text, re.IGNORECASE)
            if title_m and body_m:
                obj = {"title": title_m.group(1).strip(), "content": body_m.group(1).strip()}
            else:
                app_log("error", "glm.parse_fail", context=context, raw=str(raw or "")[:500])
                raise RuntimeError("无法解析 %s 为 JSON\n原文前300字: %s" % (context, str(raw or "")[:300]))
    if not isinstance(obj, dict):
        raise RuntimeError("%s 不是 JSON 对象" % context)
    return obj


def generate_hotspot_commentary(hotspot_title, platform_label="微博热搜", target_platform="baijiahao", style_key=None):
    """
    基于热榜词条调用 GLM 生成可发布的点评文章（含标题与正文）。

    参数:
        hotspot_title: str，热榜原始词条。
        platform_label: str，可选，热点来源描述，用于提示词。
        target_platform: str，可选，目标发布平台。

    返回值:
        dict，包含 title（不超过 30 字）和 content（800 字左右正文）字段。

    异常:
        RuntimeError: 调用 GLM 失败或解析结果失败时抛出。
    """
    if not hotspot_title or not str(hotspot_title).strip():
        raise RuntimeError("热点标题不能为空")
    hotspot_title = str(hotspot_title).strip()
    target_platform = target_platform if target_platform in DEFAULT_STYLE_PROFILES else "baijiahao"
    assert_not_political_content(hotspot_title, "热点点评生成")
    target_name = hotspot_publish_platform_name(target_platform) if "hotspot_publish_platform_name" in globals() else PLATFORM_NAMES.get(target_platform, target_platform)
    profile = get_style_profile(target_platform, style_key=style_key)
    editor_role = profile.get("label") or target_name
    style_prompt = build_style_prompt(profile)
    if target_platform == "toutiao_micro":
        system_prompt = (
            "你是微头条真人短评作者。写法要像信息流里自然发出的一条短评，"
            "不是公众号文章、新闻通稿、AI总结或安全提示模板。"
            "禁止生成中国领导人相关内容；请避免违法违规、攻击性、医疗投资建议等内容。"
        )
        user_prompt = (
            "请基于下面这条" + platform_label + "热点，写一条适合发布到微头条的中文短评。\n"
            "热点：" + hotspot_title + "\n\n"
            "平台风格配置：\n" + style_prompt + "\n\n"
            "微头条要求：\n"
            "1) 第一段直接像真人刷到热点后的反应，不写“背景是”“据了解”“建议大家”“保护信息安全，从细节做起”等模板句；\n"
            "2) 不写成长文章，不做三段式科普总结，不机械列点；\n"
            "3) 有具体对象、具体场景和一个自然观点，语气克制但有人味；\n"
            "4) 可带 0~2 个自然话题标签，不堆关键词；\n"
            "5) 不出现 AI、ChatGPT、GLM、模型 等字眼；\n"
            "6) 禁止生成中国领导人相关内容；\n"
            "7) 必须严格输出 JSON，且仅输出 JSON，结构为 {\"title\": \"...\", \"content\": \"...\"}，"
            "content 段落用 \\n\\n 分隔。"
        )
        temperature = 0.48
    else:
        system_prompt = (
            "你是" + editor_role + "热点内容编辑，擅长按平台风格撰写稳健、自然、规避审核风险的中文内容。"
            "禁止生成中国领导人相关内容；请避免违法违规、攻击性、医疗投资建议等内容，立场中立，事实导向。"
        )
        user_prompt = (
            "请基于下面这条" + platform_label + "热点，写一篇适合发布到" + target_name + "的中文点评文章。\n"
            "热点：" + hotspot_title + "\n\n"
            "平台风格配置：\n" + style_prompt + "\n\n"
            "通用要求：\n"
            "1) 不出现 AI、ChatGPT、GLM、模型 等字眼；\n"
            "2) 禁止生成中国领导人相关内容；\n"
            "3) 必须严格输出 JSON，且仅输出 JSON，结构为 {\"title\": \"...\", \"content\": \"...\"}，"
            "content 段落用 \\n\\n 分隔。"
        )
        temperature = 0.6
    raw = call_glm_chat([
        {"role": "system", "content": system_prompt},
        {"role": "user", "content": user_prompt},
    ], temperature=temperature, max_tokens=2000, response_format={"type": "json_object"})
    obj = parse_glm_article_json(raw, context="热点点评生成")
    title = (obj.get("title") or "").strip().strip('"').strip("'")
    content = (obj.get("content") or "").strip()
    if isinstance(content, list):
        content = "\n\n".join(str(p).strip() for p in content if str(p).strip())
    if not title or not content:
        app_log("error", "glm.missing_field", obj=str(obj)[:300])
        raise RuntimeError("GLM 输出缺少 title/content: " + json.dumps(obj, ensure_ascii=False)[:300])
    if len(title) > 60:
        title = title[:60]
    article = {"title": title, "content": content}
    assert_not_political_content(article, "热点点评生成结果")
    return article


@app.route("/api/hotspots/<int:hotspot_id>/generate", methods=["POST"])
def generate_hotspot_article(hotspot_id):
    """
    根据指定热点条目生成 GLM 点评文章并落库到 articles 表，便于后续编辑发布。

    参数:
        hotspot_id: int，hotspots 表主键。

    返回值:
        Flask JSON 响应，包含新建的 article 记录。

    异常:
        本接口不向外抛出异常；找不到热点或 GLM 调用失败时返回 JSON 错误。
    """
    with get_db() as conn:
        row = conn.execute("SELECT * FROM hotspots WHERE id=?", (hotspot_id,)).fetchone()
    if not row:
        return jsonify({"detail": "热点不存在"}), 404
    hotspot = row_to_dict(row)
    try:
        data = request.get_json(silent=True) or {}
        target_platform = data.get("platform") or "baijiahao"
        style_key = data.get("style_key") or None
        article = generate_hotspot_commentary(
            hotspot["title"],
            platform_label=hotspot_source_label(hotspot.get("platform")),
            target_platform=target_platform,
            style_key=style_key,
        )
    except RuntimeError as exc:
        status = 400 if "禁止生成或发布中国领导人相关内容" in str(exc) else 500
        return jsonify({"detail": str(exc), "blocked": status == 400}), status
    summary = "热点点评 - " + (hotspot.get("platform") or "") + " - " + hotspot["title"]
    with get_db() as conn:
        cur = conn.execute(
            "INSERT INTO articles (title, content, summary) VALUES (?,?,?)",
            (article["title"], article["content"], summary[:240])
        )
        conn.commit()
        new_row = conn.execute("SELECT * FROM articles WHERE id=?", (cur.lastrowid,)).fetchone()
    return jsonify({"ok": True, "article": row_to_dict(new_row), "hotspot": hotspot})


HOTSPOT_PUBLISH_PLATFORMS = ("baijiahao", "weixin", "toutiao", "toutiao_micro")


def hotspot_publish_platform_name(platform):
    if platform == "toutiao_micro":
        return "微头条"
    return PLATFORM_NAMES.get(platform, platform)


def list_hotspot_queue_rows():
    with get_db() as conn:
        rows = conn.execute("""
            SELECT q.*,
                   h.title AS hotspot_title,
                   h.platform AS hotspot_platform,
                   h.heat_score AS hotspot_heat_score,
                   a.title AS article_title
            FROM hotspot_publish_queue q
            LEFT JOIN hotspots h ON q.hotspot_id = h.id
            LEFT JOIN articles a ON q.article_id = a.id
            ORDER BY
                CASE q.status
                    WHEN 'running' THEN 0
                    WHEN 'queued' THEN 1
                    WHEN 'failed' THEN 2
                    ELSE 3
                END,
                q.id ASC
        """).fetchall()
    result = []
    for row in rows:
        item = dict(row)
        item["target_platform_label"] = hotspot_publish_platform_name(item.get("target_platform"))
        item["style_label"] = style_preset_label(item.get("target_platform"), item.get("style_key"))
        raw_result = item.get("result_json")
        if raw_result:
            try:
                item["result"] = json.loads(raw_result)
            except Exception:
                item["result"] = raw_result
        else:
            item["result"] = None
        result.append(item)
    return result


def mark_hotspot_queue_status(queue_id, status, article_id=None, result=None, error_msg=None, started=False, finished=False):
    fields = ["status=?"]
    values = [status]
    now = datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    if article_id is not None:
        fields.append("article_id=?")
        values.append(article_id)
    if result is not None:
        fields.append("result_json=?")
        values.append(json.dumps(result, ensure_ascii=False))
    if error_msg is not None:
        fields.append("error_msg=?")
        values.append(str(error_msg)[:1000])
    if status in ("running", "success"):
        fields.append("error_msg=?")
        values.append(None)
    if status == "running":
        fields.append("result_json=?")
        values.append(None)
        fields.append("finished_at=?")
        values.append(None)
    if started:
        fields.append("started_at=?")
        values.append(now)
    if finished:
        fields.append("finished_at=?")
        values.append(now)
    values.append(queue_id)
    with get_db() as conn:
        conn.execute("UPDATE hotspot_publish_queue SET " + ", ".join(fields) + " WHERE id=?", values)
        conn.commit()


def start_hotspot_queue_worker():
    global _hotspot_queue_running
    with _hotspot_queue_lock:
        if _hotspot_queue_running:
            return False, "running"
        with get_db() as conn:
            count = conn.execute(
                "SELECT COUNT(*) AS c FROM hotspot_publish_queue WHERE status IN ('queued','stopped')"
            ).fetchone()["c"]
        if count <= 0:
            return False, "empty"
        _hotspot_queue_running = True
    clear_hotspot_queue_stop()
    thread = threading.Thread(target=execute_hotspot_queue_worker, daemon=True)
    thread.start()
    return True, "started"


def execute_hotspot_queue_worker():
    global _hotspot_queue_running
    app_log("info", "hotspot_queue.start")
    try:
        while True:
            if hotspot_queue_should_stop():
                app_log("info", "hotspot_queue.stop_before_next")
                break
            with get_db() as conn:
                row = conn.execute(
                    "SELECT * FROM hotspot_publish_queue WHERE status IN ('queued','stopped') ORDER BY id ASC LIMIT 1"
                ).fetchone()
            if not row:
                break
            if hotspot_queue_should_stop():
                app_log("info", "hotspot_queue.stop_before_item", queue_id=row["id"])
                break
            item = dict(row)
            queue_id = item["id"]
            app_log("info", "hotspot_queue.item_start", queue_id=queue_id, hotspot_id=item.get("hotspot_id"), platform=item.get("target_platform"))
            mark_hotspot_queue_status(queue_id, "running", started=True)
            try:
                result = run_hotspot_comment_publish(
                    item["hotspot_id"],
                    target_platform=item.get("target_platform") or "baijiahao",
                    risk_level=item.get("risk_level") or DEFAULT_RISK_LEVEL,
                    article_id=item.get("article_id"),
                    queue_id=queue_id,
                    style_key=item.get("style_key") or None,
                )
                if hotspot_queue_should_stop():
                    mark_hotspot_queue_status(
                        queue_id,
                        "stopped",
                        result=result,
                        error_msg="用户已停止队列，可再次开启继续",
                        finished=True,
                    )
                    app_log("info", "hotspot_queue.item_stopped", queue_id=queue_id)
                    break
                article_id = (result.get("article") or {}).get("id")
                mark_hotspot_queue_status(queue_id, "success", article_id=article_id, result=result, finished=True)
                app_log("info", "hotspot_queue.item_success", queue_id=queue_id, article_id=article_id)
            except HotspotPublishError as exc:
                payload = exc.payload or {"detail": str(exc)}
                article_id = (payload.get("article") or {}).get("id") if isinstance(payload, dict) else None
                detail = payload.get("detail") if isinstance(payload, dict) else str(exc)
                mark_hotspot_queue_status(queue_id, "failed", article_id=article_id, result=payload, error_msg=detail, finished=True)
                app_log("error", "hotspot_queue.item_failed", queue_id=queue_id, error=detail)
            except Exception as exc:
                mark_hotspot_queue_status(queue_id, "failed", error_msg=str(exc), finished=True)
                app_log("error", "hotspot_queue.item_exception", queue_id=queue_id, error=str(exc))
    finally:
        with _hotspot_queue_lock:
            _hotspot_queue_running = False
        app_log("info", "hotspot_queue.finish")


def stop_hotspot_queue_worker():
    was_running = request_hotspot_queue_stop()
    stopped_count = 0
    with get_db() as conn:
        cur = conn.execute(
            """
            UPDATE hotspot_publish_queue
            SET status='stopped',
                error_msg='用户已停止队列，可再次开启继续',
                finished_at=datetime('now','localtime')
            WHERE status='running'
            """
        )
        stopped_count = cur.rowcount or 0
        conn.commit()
    if not was_running and stopped_count <= 0:
        clear_hotspot_queue_stop()
    app_log("info", "hotspot_queue.stop_requested", running=was_running, stopped=stopped_count)
    return was_running, stopped_count


@app.route("/api/hotspot-queue", methods=["GET"])
def list_hotspot_queue():
    return jsonify({
        "running": hotspot_queue_is_running(),
        "stop_requested": hotspot_queue_should_stop(),
        "items": list_hotspot_queue_rows(),
    })


@app.route("/api/hotspots/<int:hotspot_id>/queue", methods=["POST"])
def add_hotspot_to_queue(hotspot_id):
    data = request.get_json() or {}
    target_platform = data.get("platform") or "baijiahao"
    risk_level = data.get("risk_level") or DEFAULT_RISK_LEVEL
    style_key = normalize_style_key(target_platform, data.get("style_key") or None)
    if target_platform not in HOTSPOT_PUBLISH_PLATFORMS:
        return jsonify({"detail": "热点队列暂只支持百家号、微信公众号、头条文章和微头条"}), 400
    with get_db() as conn:
        hotspot = conn.execute("SELECT id, title FROM hotspots WHERE id=?", (hotspot_id,)).fetchone()
        if not hotspot:
            return jsonify({"detail": "热点不存在"}), 404
        cur = conn.execute(
            "INSERT INTO hotspot_publish_queue (hotspot_id, target_platform, style_key, risk_level) VALUES (?,?,?,?)",
            (hotspot_id, target_platform, style_key, risk_level),
        )
        conn.commit()
        queue_id = cur.lastrowid
    app_log("info", "hotspot_queue.add", queue_id=queue_id, hotspot_id=hotspot_id, platform=target_platform, style_key=style_key)
    return jsonify({
        "ok": True,
        "queue_id": queue_id,
        "running": hotspot_queue_is_running(),
        "items": list_hotspot_queue_rows(),
    }), 201


@app.route("/api/hotspot-queue/start", methods=["POST"])
def start_hotspot_queue():
    started, state = start_hotspot_queue_worker()
    return jsonify({
        "ok": True,
        "started": started,
        "state": state,
        "running": hotspot_queue_is_running(),
        "stop_requested": hotspot_queue_should_stop(),
        "items": list_hotspot_queue_rows(),
    })


@app.route("/api/hotspot-queue/stop", methods=["POST"])
def stop_hotspot_queue():
    was_running, stopped_count = stop_hotspot_queue_worker()
    return jsonify({
        "ok": True,
        "stopped": bool(was_running or stopped_count),
        "running": hotspot_queue_is_running(),
        "stop_requested": hotspot_queue_should_stop(),
        "stopped_count": stopped_count,
        "items": list_hotspot_queue_rows(),
    })


@app.route("/api/hotspot-queue/<int:queue_id>", methods=["DELETE"])
def delete_hotspot_queue_item(queue_id):
    with get_db() as conn:
        row = conn.execute("SELECT status FROM hotspot_publish_queue WHERE id=?", (queue_id,)).fetchone()
        if not row:
            return jsonify({"detail": "队列任务不存在"}), 404
        if row["status"] == "running":
            return jsonify({"detail": "任务执行中，暂不能删除"}), 400
        conn.execute("DELETE FROM hotspot_publish_queue WHERE id=?", (queue_id,))
        conn.commit()
    return jsonify({"ok": True, "running": hotspot_queue_is_running(), "items": list_hotspot_queue_rows()})


def style_preset_label(platform, style_key=None):
    preset = get_style_preset_profile(platform, style_key)
    return (preset or {}).get("name") or (style_key or "默认风格")


def normalize_style_key(platform, style_key=None):
    platform = platform if platform in DEFAULT_STYLE_PROFILES else "baijiahao"
    presets = STYLE_PRESETS.get(platform) or []
    keys = [p.get("key") for p in presets if p.get("key")]
    candidate = str(style_key or ACTIVE_STYLE_PRESET.get(platform) or "").strip()
    return candidate if candidate in keys else (keys[0] if keys else None)


def run_hotspot_comment_publish(hotspot_id, target_platform="baijiahao", risk_level=None, article_id=None, style_key=None, queue_id=None):
    """
    一键基于指定热点生成点评文章，并按目标平台自动写入发布后台。

    参数:
        hotspot_id: int，hotspots 表主键。
        target_platform: baijiahao / weixin / toutiao / toutiao_micro。
        risk_level: 风控等级。
        article_id: 已生成草稿 ID；重试队列时传入可复用草稿，避免重复生成。
        queue_id: 热点发布队列 ID，用于把队列上绑定的正文插图复制到生成文章。

    返回值:
        dict，包含生成文章、写入校验结果和热点信息。

    异常:
        HotspotPublishError: 找不到热点、GLM 失败或写入失败时抛出，payload 可直接 JSON 返回。
    """
    with get_db() as conn:
        row = conn.execute("SELECT * FROM hotspots WHERE id=?", (hotspot_id,)).fetchone()
    if not row:
        raise HotspotPublishError("热点不存在", 404, {"detail": "热点不存在"})
    hotspot = row_to_dict(row)
    target_platform = target_platform or "baijiahao"
    risk_level = risk_level or DEFAULT_RISK_LEVEL
    if target_platform not in HOTSPOT_PUBLISH_PLATFORMS:
        raise HotspotPublishError(
            "热点一键发布暂只支持百家号、微信公众号、头条文章和微头条",
            400,
            {"detail": "热点一键发布暂只支持百家号、微信公众号、头条文章和微头条"},
        )
    target_name = hotspot_publish_platform_name(target_platform)
    style_key = normalize_style_key(target_platform, style_key)
    app_log("info", "comment_publish.start", hotspot_id=hotspot_id, title=hotspot.get("title"), platform=target_platform, style_key=style_key)
    article_row = None
    if article_id:
        with get_db() as conn:
            article_row = conn.execute("SELECT * FROM articles WHERE id=?", (article_id,)).fetchone()
        if article_row:
            article = {
                "title": article_row["title"],
                "content": article_row["content"] or "",
                "summary": article_row["summary"] or "",
            }
            app_log("info", "comment_publish.reuse_article", article_id=article_id, title=article["title"])
        else:
            app_log("warn", "comment_publish.reuse_article_missing", article_id=article_id)
    if not article_row:
        try:
            article = generate_hotspot_commentary(
                hotspot["title"],
                platform_label=hotspot_source_label(hotspot.get("platform")),
                target_platform=target_platform,
                style_key=style_key,
            )
        except RuntimeError as exc:
            app_log("error", "comment_publish.glm_fail", error=str(exc))
            status = 400 if "禁止生成或发布中国领导人相关内容" in str(exc) else 500
            prefix = "" if status == 400 else "GLM 生成失败: "
            raise HotspotPublishError(prefix + str(exc), status, {"detail": prefix + str(exc), "blocked": status == 400})
        app_log("info", "comment_publish.glm_ok", title=article["title"], content_len=len(article["content"]))
        # 落库一份，便于后续追溯
        with get_db() as conn:
            cur = conn.execute(
                "INSERT INTO articles (title, content, summary) VALUES (?,?,?)",
                (article["title"], article["content"], ("热点点评 - " + target_name + " - " + style_preset_label(target_platform, style_key) + " - " + hotspot["title"])[:240])
            )
            conn.commit()
            article_row = conn.execute("SELECT * FROM articles WHERE id=?", (cur.lastrowid,)).fetchone()
    if queue_id and article_row:
        linked = copy_queue_material_links_to_article(queue_id, article_row["id"], role="body")
        if linked:
            app_log("info", "comment_publish.materials_linked", queue_id=queue_id, article_id=article_row["id"], linked=linked)
    if article_row:
        article["id"] = article_row["id"]
        attach_body_materials_to_article(article, article_id=article_row["id"], queue_id=queue_id)
    if target_platform == "weixin":
        try:
            publish_result = publish_weixin_article(article, action="publish", risk_level=risk_level)
            app_log("info", "comment_publish.weixin_ok", result=publish_result.get("submit_result"))
        except RuntimeError as exc:
            app_log("error", "comment_publish.weixin_fail", error=str(exc))
            raise HotspotPublishError("写入微信公众号失败: " + str(exc), 500, {
                "detail": "写入微信公众号失败: " + str(exc),
                "hotspot": hotspot,
                "article": row_to_dict(article_row),
                "platform": target_platform,
            })
        msg = "已生成文章，并通过“内容管理-草稿箱-新的创作-文章”写入微信公众号后尝试发布"
        if (publish_result.get("submit_result") or {}).get("manual_required"):
            msg += "；当前需要人工扫码、管理员确认或页面复核"
        elif publish_result.get("ok"):
            mark_article_published(article_row["id"], source="hotspot_publish:%s" % target_platform)
        return {
            "ok": True,
            "msg": msg,
            "hotspot": hotspot,
            "article": row_to_dict(article_row),
            "platform": target_platform,
            "style_key": style_key,
            "style_label": style_preset_label(target_platform, style_key),
            "publish_result": publish_result,
        }
    if target_platform == "toutiao":
        try:
            publish_result = publish_toutiao_article(article, action="publish", risk_level=risk_level)
            app_log("info", "comment_publish.toutiao_ok", result=publish_result.get("submit_result"))
        except RuntimeError as exc:
            app_log("error", "comment_publish.toutiao_fail", error=str(exc))
            raise HotspotPublishError("写入今日头条失败: " + str(exc), 500, {
                "detail": "写入今日头条失败: " + str(exc),
                "hotspot": hotspot,
                "article": row_to_dict(article_row),
                "platform": target_platform,
            })
        msg = "已生成文章，并写入今日头条发布页后尝试发布"
        if (publish_result.get("submit_result") or {}).get("manual_required"):
            msg += "；当前需要人工扫码、验证或页面复核"
        elif publish_result.get("ok"):
            mark_article_published(article_row["id"], source="hotspot_publish:%s" % target_platform)
        return {
            "ok": True,
            "msg": msg,
            "hotspot": hotspot,
            "article": row_to_dict(article_row),
            "platform": target_platform,
            "style_key": style_key,
            "style_label": style_preset_label(target_platform, style_key),
            "publish_result": publish_result,
        }
    if target_platform == "toutiao_micro":
        try:
            publish_result = publish_toutiao_micro_post(article, action="publish", risk_level=risk_level)
            app_log("info", "comment_publish.toutiao_micro_ok", result=publish_result.get("submit_result"))
        except RuntimeError as exc:
            app_log("error", "comment_publish.toutiao_micro_fail", error=str(exc))
            raise HotspotPublishError("写入微头条失败: " + str(exc), 500, {
                "detail": "写入微头条失败: " + str(exc),
                "hotspot": hotspot,
                "article": row_to_dict(article_row),
                "platform": target_platform,
            })
        msg = "已生成短评，并写入微头条发布页后尝试发布"
        if (publish_result.get("submit_result") or {}).get("manual_required"):
            msg += "；当前需要人工扫码、验证或页面复核"
        elif publish_result.get("ok"):
            mark_article_published(article_row["id"], source="hotspot_publish:%s" % target_platform)
        return {
            "ok": True,
            "msg": msg,
            "hotspot": hotspot,
            "article": row_to_dict(article_row),
            "platform": target_platform,
            "style_key": style_key,
            "style_label": style_preset_label(target_platform, style_key),
            "publish_result": publish_result,
        }
    # 打开百家号发文页
    try:
        open_publish_page("baijiahao")
        wait_for_chrome_debug_port(timeout=15)
        app_log("info", "comment_publish.opened_baijiahao")
    except RuntimeError as exc:
        app_log("error", "comment_publish.open_fail", error=str(exc))
        raise HotspotPublishError(
            "打开百家号发文页失败: " + str(exc),
            500,
            {"detail": "打开百家号发文页失败: " + str(exc), "article": row_to_dict(article_row), "platform": target_platform},
        )
    # 等待页面就绪后切换图文 tab，并对失败做容错
    try:
        graphic_state = click_baijiahao_graphic_tab(force_new=True)
        app_log("info", "comment_publish.graphic_tab", state=graphic_state)
    except RuntimeError as exc:
        app_log("error", "comment_publish.graphic_fail", error=str(exc))
        detail = "切换\"图文\"入口失败: " + str(exc) + "（可能页面未登录或被弹窗遮挡，请手动点击图文后重试）"
        raise HotspotPublishError(detail, 500, {
            "detail": detail,
            "article": row_to_dict(article_row),
            "platform": target_platform,
        })
    # 如果是从工作台跳转，需要等待编辑器完成跳转与水合，节奏放慢避免卡在首页
    try:
        editor_page = wait_for_baijiahao_editor(timeout=45)
        app_log("info", "comment_publish.editor_ready", url=editor_page.get("url"))
        close_extra_baijiahao_pages(editor_page)
    except RuntimeError as exc:
        app_log("error", "comment_publish.editor_wait_fail", error=str(exc))
        raise HotspotPublishError(
            "等待百家号编辑页失败: " + str(exc),
            500,
            {"detail": "等待百家号编辑页失败: " + str(exc), "article": row_to_dict(article_row), "platform": target_platform},
        )
    time.sleep(3.0)
    try:
        reset_state = reset_baijiahao_editor_scroll(editor_page)
        app_log("info", "comment_publish.reset_scroll", state=reset_state)
        time.sleep(1.0)
    except RuntimeError as exc:
        app_log("warn", "comment_publish.reset_scroll_failed", error=str(exc))
    try:
        fill_result = fill_baijiahao_article(article, page=editor_page)
        app_log("info", "comment_publish.fill_ok", result_keys=list(fill_result.keys()) if isinstance(fill_result, dict) else None)
    except RuntimeError as exc:
        app_log("error", "comment_publish.fill_fail", error=str(exc))
        raise HotspotPublishError(
            "写入百家号失败: " + str(exc),
            500,
            {"detail": "写入百家号失败: " + str(exc), "article": row_to_dict(article_row), "platform": target_platform},
        )
    cover_result = {"ok": False, "reason": "未执行"}
    try:
        cover_result = select_baijiahao_ai_cover_image(article, risk_level=risk_level)
        if cover_result.get("ok"):
            app_log("info", "cover.select_ok", result=cover_result)
        else:
            app_log("warn", "cover.select_failed", result=cover_result)
            detail = "封面选择失败，已停止自动发布: " + str(cover_result.get("reason") or "未知原因")
            raise HotspotPublishError(detail, 500, {
                "detail": detail,
                "hotspot": hotspot,
                "article": row_to_dict(article_row),
                "platform": target_platform,
                "fill_result": fill_result,
                "cover_result": cover_result,
            })
    except HotspotPublishError:
        raise
    except RuntimeError as exc:
        cover_result = {"ok": False, "reason": str(exc)}
        app_log("warn", "cover.select_failed", error=str(exc))
        raise HotspotPublishError("封面选择失败，已停止自动发布: " + str(exc), 500, {
            "detail": "封面选择失败，已停止自动发布: " + str(exc),
            "hotspot": hotspot,
            "article": row_to_dict(article_row),
            "platform": target_platform,
            "fill_result": fill_result,
            "cover_result": cover_result,
        })
    try:
        publish_result = click_baijiahao_bottom_publish_button(fast_after_cover=True)
        app_log("info", "comment_publish.publish_ok", result=publish_result)
    except RuntimeError as exc:
        app_log("error", "comment_publish.publish_fail", error=str(exc))
        raise HotspotPublishError("封面已选择，但点击发布失败: " + str(exc), 500, {
            "detail": "封面已选择，但点击发布失败: " + str(exc),
            "hotspot": hotspot,
            "article": row_to_dict(article_row),
            "platform": target_platform,
            "fill_result": fill_result,
            "cover_result": cover_result,
        })
    close_result = close_chrome_page(editor_page, reason="baijiahao_publish_complete", delay=2.0)
    mark_article_published(article_row["id"], source="hotspot_publish:baijiahao")
    return {
        "ok": True,
        "msg": "已生成文章、写入百家号、选择 AI 封图并点击发布",
        "hotspot": hotspot,
        "article": row_to_dict(article_row),
        "platform": target_platform,
        "style_key": style_key,
        "style_label": style_preset_label(target_platform, style_key),
        "fill_result": fill_result,
        "cover_result": cover_result,
        "publish_result": publish_result,
        "close_result": close_result,
    }


@app.route("/api/hotspots/<int:hotspot_id>/comment-publish", methods=["POST"])
def comment_and_publish_hotspot(hotspot_id):
    """
    一键基于指定热点生成点评文章，并按请求平台自动写入发布后台。
    """
    data = request.get_json() or {}
    try:
        result = run_hotspot_comment_publish(
            hotspot_id,
            target_platform=data.get("platform") or "baijiahao",
            risk_level=data.get("risk_level") or DEFAULT_RISK_LEVEL,
            style_key=data.get("style_key") or None,
        )
        return jsonify(result)
    except HotspotPublishError as exc:
        return jsonify(exc.payload), exc.status
