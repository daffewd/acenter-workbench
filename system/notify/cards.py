# -*- coding: utf-8 -*-
"""通知中枢 · 飞书卡片模板

统一用飞书**消息卡片 1.0 schema**（``elements`` 结构）：
    - 1.0 的按钮把回调数据直接写在按钮的 ``value`` 里，配 ``card.action.trigger``
      回调即可收到，行为最稳定；
    - 2.0（``body.elements`` + ``behaviors``）也能用，但字段更多、更容易写错，
      这里没有必要。
所以卡片里按钮的 ``value`` 就是我们要回传的动作：
    ``{"app": "media", "action": "media.approve", "platform": "weixin", "queue_id": 123}``
"""
from __future__ import annotations


def _btn(label, value, btype="default", url=None):
    item = {"tag": "button", "type": btype,
            "text": {"tag": "plain_text", "content": label}}
    if url:
        item["url"] = url
        item["type"] = "default"
    else:
        item["value"] = value
    return item


def _md(content):
    return {"tag": "div", "text": {"tag": "lark_md", "content": content}}


def _hr():
    return {"tag": "hr"}


def _note(content):
    return {"tag": "note", "elements": [{"tag": "plain_text", "content": content}]}


def _card(title, template, elements):
    return {
        "config": {"wide_screen_mode": True, "enable_forward": True},
        "header": {"template": template,
                   "title": {"tag": "plain_text", "content": title}},
        "elements": elements,
    }


def _footer(extra=""):
    base = "工作台通知中枢"
    return _note(("%s · %s" % (extra, base)) if extra else base)


def _clip(text, n=60):
    text = (text or "").strip().replace("\n", " ")
    return text if len(text) <= n else text[:n] + "…"


# ── 图表（曲线）────────────────────────────────────────────────────────────
def _chart(spec, aspect_ratio="16:9", theme="brand"):
    """飞书卡片的**原生图表**组件。

    好消息：1.0 卡片（本文件用的就是 1.0）也支持 ``tag: chart``，所以不用把整张卡
    迁到 2.0。代价是客户端版本：**飞书 7.1+** 才画得出来，更低版本会显示一句
    「请升级客户端后查看图表」的占位图（不至于整张卡失败）。

    ``spec`` 是 VChart 的图表定义；单张卡片建议最多 5 个图表组件。
    移动端不吃 texture、conical 渐变、词云 grid 布局、extensionMark repeat 这几类属性。
    """
    return {"tag": "chart", "aspect_ratio": aspect_ratio,
            "color_theme": theme, "chart_spec": spec, "preview": True}


def _line(points, x_key="date", y_key="value", title="", curve="monotone"):
    """折线图 spec。``points`` 形如 ``[{"date": "10-16", "value": 1408.0}, …]``。

    spec 只写声明式配置——**卡片里的图表不支持 JavaScript**，所以不能用
    ``formatMethod`` 之类。几个关键点都踩过坑：

    * ``axes[].zero = False``：股价这类数据离 0 很远，从 0 起头会把曲线压成一条直线；
    * X 轴 ``label.autoHide/autoLimit``：40 个日期不收敛就是一堆竖排小字；
    * 关掉 ``label``：否则图上会散落一串数值。
    """
    spec = {
        "type": "line",
        "data": [{"id": "d1", "values": points}],
        "xField": x_key,
        "yField": y_key,
        "padding": {"top": 10, "bottom": 0, "left": 4, "right": 10},
        "legends": {"visible": False},
        "tooltip": {"visible": True},
        "label": {"visible": False},
        "line": {"style": {"lineWidth": 2, "curveType": curve}},
        "point": {"style": {"size": 3}},
        "axes": [
            {"orient": "left", "zero": False,
             "grid": {"style": {"lineDash": [3, 3], "lineWidth": 0.5}},
             "label": {"style": {"fontSize": 10, "fill": "#8c8c8c"}}},
            {"orient": "bottom", "grid": {"visible": False},
             "label": {"autoHide": True, "autoLimit": True,
                       "style": {"fontSize": 10, "fill": "#8c8c8c"}}},
        ],
    }
    if title:
        spec["title"] = {"text": title, "textStyle": {"fontSize": 13, "fill": "#646a73"}}
    return spec


# ── media：待发稿审批 ────────────────────────────────────────────────────────
def media_drafted(d):
    """一张卡片一个平台。

    data:
        platform_label 平台中文名 / platform 平台 key
        drafts   [{"queue_id", "title", "hotspot", "content_len", "article_id"}]
        publish_at "12:00" / mode "notify_only"

    正文**不走局域网链接**：手机和电脑经常不在同一个 WiFi（实测就踩到了），
    ``http://<内网IP>:58990/m/article`` 在手机上就是「无法加载网页」。
    改成按钮回调 → 正文以**新消息**发回飞书，连流量都能读。
    """
    label = d.get("platform_label") or d.get("platform") or "未知平台"
    drafts = d.get("drafts") or []
    publish_at = d.get("publish_at") or ""
    lines = ["**待发稿 %d 篇**" % len(drafts)]
    for i, row in enumerate(drafts[:4], 1):
        title = _clip(row.get("title") or "(无标题)", 46)
        hot = _clip(row.get("hotspot"), 24)
        head = "%d. %s" % (i, title)
        if hot and hot != title:
            head += "\n　热点：%s" % hot
        if row.get("content_len"):
            head += "　（%d 字）" % int(row["content_len"])
        lines.append(head)
    if len(drafts) > 4:
        lines.append("　…另有 %d 篇" % (len(drafts) - 4))
    if publish_at:
        tail = ("定时发布 %s，不操作也会照发" % publish_at
                if (d.get("mode") or "notify_only") == "notify_only"
                else "未批准不会发布")
        lines.append("———\n%s" % tail)
    elements = [_md("\n".join(lines)), _hr()]

    # 「看全文」：点一下，把这一篇的正文**单独发一条飞书消息**回来。
    # 不用 url 按钮 —— 那条路要求手机能直连电脑，正是踩坑的地方。
    read_btns = []
    for i, row in enumerate(drafts[:4], 1):
        try:
            aid = int(row.get("article_id"))
        except (TypeError, ValueError):
            continue            # 没有 article_id 就不放按钮，别给个点了必报错的假按钮
        if aid <= 0:
            continue
        read_btns.append(_btn("看全文" if len(drafts) == 1 else "看第%d篇" % i,
                              {"app": "media", "action": "media.read",
                               "article_id": aid,
                               "platform": d.get("platform"),
                               "platform_label": label}))
    if read_btns:
        elements.append({"tag": "action", "actions": read_btns})

    elements.append({"tag": "action", "actions": [
        _btn("立即发布", {"app": "media", "action": "media.approve",
                          "platform": d.get("platform")}, "primary"),
        _btn("换一篇", {"app": "media", "action": "media.regenerate",
                        "platform": d.get("platform")}),
        _btn("全部丢弃", {"app": "media", "action": "media.discard",
                          "platform": d.get("platform")}, "danger"),
    ]})
    elements.append(_footer("%s · 发帖中心" % label))
    return _card("待发稿：%s" % label, "blue", elements)


# ── media：正文（飞书内阅读，作为独立一条消息）────────────────────────────────
def article_view(d):
    """一篇稿子的正文。

    data: 发帖中心 ``GET /api/articles/<id>`` 的返回**原样**（title/status/
    summary/content/platform_names/created_at），外加一个 platform_label。

    单独发一条、**不替换审批卡**：审批卡上还有「立即发布 / 换一篇 / 全部丢弃」，
    换卡就等于把按钮弄没了。看完正文回到上面那张卡点按钮，各不打扰。
    """
    title = d.get("title") or "(无标题)"
    status_text = {"draft": "待发稿", "published": "已发布",
                   "discarded": "已丢弃", "failed": "发布失败"}.get(d.get("status")) or d.get("status") or ""
    raw_plats = d.get("platform_names")
    if not isinstance(raw_plats, list):
        raw_plats = d.get("platforms") if isinstance(d.get("platforms"), list) else []
    names = [p if isinstance(p, str) else (p or {}).get("name") or "" for p in raw_plats]
    names = [n for n in names if n]
    if not names and d.get("platform_label"):
        names = [d["platform_label"]]

    meta = [x for x in (status_text, " / ".join(names),
                        str(d["created_at"])[:16] if d.get("created_at") else "") if x]
    elements = []
    if meta:
        elements += [_note(" · ".join(meta)), _hr()]
    if d.get("summary"):
        elements += [_md("**摘要**　%s" % _clip(d["summary"], 200)), _hr()]

    body = (d.get("content") or "").strip()
    # 飞书卡片整包有大小上限，长文先截断，别整个请求被打回。
    if len(body) > 3000:
        body = body[:3000] + "\n\n…（正文过长，已截断）"
    elements.append(_md(body or "（正文为空）"))
    elements.append(_footer("看完回到上面那张卡片点「立即发布 / 换一篇 / 全部丢弃」"))
    return _card(_clip(title, 40), "turquoise", elements)


# ── media：发布结果 ──────────────────────────────────────────────────────────
def media_published(d):
    published = int(d.get("published") or 0)
    failed = int(d.get("failed") or 0)
    deferred = int(d.get("deferred") or 0)
    skipped = int(d.get("skipped") or 0)
    lines = ["**已发布 %d 篇**" % published]
    if failed:
        lines.append("**失败 %d 篇**" % failed)
    if deferred:
        lines.append("退回待发 %d 篇（临时故障，下一轮自动重试）" % deferred)
    if skipped:
        lines.append("跳过 %d 个平台（未登录）" % skipped)
    reasons = []
    for item in (d.get("details") or []):
        if item.get("action") in ("failed",):
            reasons.append("· %s《%s》— %s" % (
                item.get("platform_label") or item.get("platform") or "",
                _clip(item.get("title"), 26), _clip(item.get("reason"), 60)))
    if reasons:
        lines.append("———")
        lines.extend(reasons[:4])
    elements = [_md("\n".join(lines)), _hr()]
    actions = []
    if d.get("mobile_url"):
        actions.append(_btn("打开工作台", None, url=d["mobile_url"]))
    if actions:
        elements.append({"tag": "action", "actions": actions})
    elements.append(_footer("发帖中心"))
    template = "red" if failed else ("orange" if (deferred or skipped) else "green")
    title = "发布完成" if not (failed or deferred or skipped) else "发布结果（有异常）"
    return _card(title, template, elements)


# ── media：需要扫码登录 ──────────────────────────────────────────────────────
def media_login_required(d):
    labels = d.get("platform_labels") or []
    reason = _clip(d.get("reason"), 120)
    lines = ["**发布被登录态拦住了，稿子还在队列里没丢。**"]
    if labels:
        lines.append("受影响平台：%s" % "、".join(labels))
    if reason:
        lines.append("———\n%s" % reason)
    lines.append("到电脑上打开飞书扫码 / 或重新登录对应平台后，下一轮会自动接着发。")
    elements = [_md("\n".join(lines))]
    if d.get("mobile_url"):
        elements.append({"tag": "action",
                         "actions": [_btn("打开工作台", None, url=d["mobile_url"])]})
    elements.append(_footer("发帖中心"))
    return _card("需要重新登录", "red", elements)


# ── media：小红书收藏同步 · 登录过期（附图二维码）────────────────────────────
def xhs_fav_login(d):
    """小红书登录过期告警。二维码**不在这张卡里**，而是紧随其后单独发一条图片消息。

    这样手机端能直接长按识别/点开看大图，卡片本身保持可读的说明文本。
    """
    reason = _clip(d.get("reason"), 140)
    scanned = d.get("scanned")
    lines = []
    if scanned:
        lines.append("**已扫码，登录已恢复，收藏同步继续。**")
    elif d.get("expired"):
        lines.append("**上一张二维码已过期，下面是新的一张。**")
    else:
        lines.append("**小红书登录已过期，收藏同步已暂停。**")
        lines.append("二维码见下一条消息，用小红书 App 扫一下即可恢复。")
    if reason and not scanned:
        lines.append("———\n%s" % reason)
    elements = [_md("\n".join(lines))]
    if d.get("pending") is not None and not scanned:
        elements.append(_md("还有 **%s** 条收藏正文没抓。" % d.get("pending")))
    elements.append(_footer("收藏同步"))
    tmpl = "green" if scanned else "red"
    title = "小红书登录已恢复" if scanned else "小红书需要重新登录"
    return _card(title, tmpl, elements)


# ── hotlist：热点速递 ────────────────────────────────────────────────────────
def hotlist_digest(d):
    items = d.get("items") or []
    lines = []
    for it in items[:8]:
        head = "**【%s%s】%s**" % (
            it.get("source_label") or it.get("source") or "",
            (" #%s" % it["rank"]) if it.get("rank") else "",
            _clip(it.get("title"), 44))
        heat = (it.get("heat_text") or "").strip()
        lines.append(head + (("　%s" % heat) if heat else ""))
    if not lines:
        lines = ["本轮没有命中新热点。"]
    elements = [_md("\n".join(lines)), _hr()]
    actions = []
    if d.get("mobile_url"):
        actions.append(_btn("打开热榜", None, url=d["mobile_url"]))
    if actions:
        elements.append({"tag": "action", "actions": actions})
    elements.append(_footer("热榜聚合 · 只推新出现的"))
    return _card(d.get("title") or "热榜速递", "turquoise", elements)


# ── todo：每日待办提醒 ──────────────────────────────────────────────────────
def todo_daily(d):
    """待办的每日汇总卡。data:
        date "2026-10-11" / overdue [{title,due}] / today_due [{title,priority}]
        high [{title}] / daily_total, daily_done / empty_demo（测试且无待办时为 True）
    没逾期也没今日到期时 todo 侧根本不会投递 —— 只有手动测试会走到空卡兜底。
    """
    date = (d.get("date") or "")[5:]
    overdue = d.get("overdue") or []
    today_due = d.get("today_due") or []
    high = d.get("high") or []

    head = []
    if overdue:
        head.append("**逾期 %d**" % len(overdue))
    head.append("今日到期 %d" % len(today_due))
    if high:
        head.append("高优未完 %d" % len(high))

    def task_lines(items, mark, show_due=False):
        out = []
        for row in items[:4]:
            text = _clip(row.get("title") or "(无标题)", 42)
            if show_due and row.get("due"):
                text += "（应完成 %s）" % str(row["due"])[5:]
            out.append("%s %s" % (mark, text))
        if len(items) > 4:
            out.append("　…另有 %d 条" % (len(items) - 4))
        return out

    lines = [" · ".join(head)]
    if overdue:
        lines.append("———\n**逾期**")
        lines.extend(task_lines(overdue, "🔴", True))
    if today_due:
        lines.append("———\n**今日到期**")
        lines.extend(task_lines(today_due, "🟠"))
    if d.get("empty_demo"):
        lines.append("———\n今天没有到期任务，清清爽爽（这是一张测试卡）。")
    if d.get("daily_total"):
        lines.append("———\n✅ 打卡 %d/%d" % (int(d.get("daily_done") or 0), int(d["daily_total"])))

    elements = [_md("\n".join(lines)), _hr()]
    # 「看全部」点一下另发一条完整清单（hub 的 todo.list → todo_items），
    # 每日提醒只讲逾期/今天到期，想翻全量就靠这个按钮。
    buttons = [_btn("看全部待办", {"app": "todo", "action": "todo.list"}, "primary")]
    if d.get("mobile_url"):
        buttons.append(_btn("打开待办", None, url=d["mobile_url"]))
    elements.append({"tag": "action", "actions": buttons})
    elements.append(_footer("待办事项 · 每日提醒"))
    title = "今日待办（有逾期）：%s" % date if overdue else "今日待办：%s" % date
    return _card(title, "red" if overdue else "blue", elements)


# ── todo：待办清单卡片（一行一条，点圆圈完成）────────────────────────────────
def _task_row(row, full=False):
    """一条任务 ⇒ 一个分栏：最前面是可点的圆圈，右边是标题。**行尾不再有按钮。**

    圆圈为什么是个 button：飞书卡片里只有 button 能带回调 ``value``，
    纯文本点不动。所以用 ``type: "text"`` 的**无边框**按钮 + 大号空心圈 ``◯``，
    看上去就是个能点的圆圈，跟本地 app 的勾选圈一个观感；行尾那个「完成」按钮撤掉。
    没有 id 时（理论上不会）就退回纯文本圆圈，点不动但至少不报错。
    """
    text = _clip(row.get("title") or "(无标题)", 40)
    due = str(row.get("due") or "")[5:]
    if due:
        text += "（%s）" % due

    if row.get("id"):
        value = {"app": "todo", "action": "todo.done", "id": int(row["id"])}
        if full:
            value["full"] = 1                      # 勾完还回到「全部」这个视图
        mark = {"tag": "button", "type": "text", "size": "medium",
                "text": {"tag": "plain_text", "content": "◯"},
                "hover_tips": {"tag": "plain_text", "content": "点一下标记完成"},
                "value": value}
    else:
        mark = _md("◯")

    return {"tag": "column_set", "flex_mode": "none", "horizontal_spacing": "small",
            "columns": [
                {"tag": "column", "width": "auto", "vertical_align": "center",
                 "elements": [mark]},
                {"tag": "column", "width": "weighted", "weight": 1,
                 "vertical_align": "center", "elements": [_md(text)]},
            ]}


def todo_items(d):
    """待办清单卡。data::

        date "2026-10-18"
        groups [{"label": "逾期", "items": [{"id", "title", "due"}]}, …]
        done / total   完成进度（可选）
        full   True = 这是「全部待办」视图（点按钮发回来的那条）

    和 ``todo_daily`` 的分工：那张是**每日提醒**（只挑逾期/今天到期，语气是催办）；
    这张是**清单**本身，每条前面一个可点的圆圈，点一下就完成。
    """
    groups = d.get("groups") or []
    full = bool(d.get("full"))
    head = []
    for grp in groups:
        head.append("%s %d" % (grp.get("label") or "", len(grp.get("items") or [])))
    if d.get("total"):
        head.append("完成 %d/%d" % (int(d.get("done") or 0), int(d["total"])))

    elements = [_md(" · ".join(head) or "没有待办事项")]
    limit = 20 if full else 8          # 「看全部」时多列几条
    shown = 0
    for grp in groups:
        items = grp.get("items") or []
        if not items:
            continue
        elements.append(_md("**%s %d 条**" % (grp.get("label") or "", len(items))))
        for row in items[:limit]:
            elements.append(_task_row(row, full))
            shown += 1
        if len(items) > limit:
            elements.append(_md("　…另有 %d 条" % (len(items) - limit)))
    if not shown:
        elements.append(_md("没有待办事项，清清爽爽。"))

    # 底部只留「看全部待办」这个导航：清单本身每行都有「完成」，点完当场换卡，
    # 不需要再挂一个「刷新」占位按钮。
    if not full:
        elements.append(_hr())
        elements.append({"tag": "action", "actions": [
            _btn("看全部待办", {"app": "todo", "action": "todo.list"}, "primary")]})
    elements.append(_footer("待办事项" + (" · 全部" if full else "")))
    if full:
        return _card("全部待办事项", "blue", elements)
    title = "待办事项：%s" % (d.get("date") or "")[5:] if d.get("date") else "待办事项"
    return _card(title, "blue", elements)


# ── todo：单条 🔔 提醒 ───────────────────────────────────────────────────────
def todo_task(d):
    """用户点了铃铛的那一条待办，单独推一张卡。data::

        id / title / due / note / grp / priority_label
        days_left  距今天几天（负数 = 已逾期几天）
        kind       "on" = 刚点亮铃铛的确认卡；"due" = 到期/逾期提醒
        mobile_url

    和 ``todo_daily`` 的分工：那张是**全量汇总**（逾期 + 今日到期，一张卡带走）；
    这张是**单条**——只有他自己点了 🔔 的那件事才值得单独占一条消息。
    """
    title = _clip(d.get("title") or "(无标题)", 36)
    days = d.get("days_left")
    days = int(days) if isinstance(days, (int, float)) else None
    due = str(d.get("due") or "")
    kind = d.get("kind") or "due"

    if days is None:
        when = "没有截止日期"
    elif days < 0:
        when = "**已逾期 %d 天**（应完成 %s）" % (-days, due[5:] or due)
    elif days == 0:
        when = "**今天到期**"
    else:
        when = "**还有 %d 天**（应完成 %s）" % (days, due[5:] or due)

    meta = []
    if d.get("grp"):
        meta.append(d["grp"])
    if d.get("priority_label"):
        meta.append("%s优先级" % d["priority_label"])
    lines = [when]
    if meta:
        lines.append(" · ".join(meta))
    if d.get("note"):
        lines.append("———\n备注：%s" % _clip(d["note"], 60))
    if kind == "on":
        lines.append("———\n🔔 已点亮这条的提醒：到期当天会单独推一条给你。")
    else:
        lines.append("———\n这条是你单独订阅的提醒。")

    elements = [_md("\n".join(lines)), _hr()]
    actions = []
    if d.get("id"):
        actions.append(_btn("标记完成",
                            {"app": "todo", "action": "todo.task_done",
                             "id": int(d["id"])}, "primary"))
    if d.get("mobile_url"):
        actions.append(_btn("打开待办", None, url=d["mobile_url"]))
    if actions:
        elements.append({"tag": "action", "actions": actions})
    elements.append(_footer("待办事项 · 单条提醒"))

    if days is not None and days < 0:
        tmpl = "red"
    elif days == 0:
        tmpl = "orange"
    else:
        tmpl = "blue"
    return _card("🔔 %s" % title, tmpl, elements)


def todo_task_done(d):
    """飞书卡上点「标记完成」之后的回执卡。"""
    title = _clip(d.get("title") or "(无标题)", 40)
    elements = [_md("**%s**" % title),
                _md("这条已经标记完成，工作台里的待办也同步更新了。"),
                _hr()]
    if d.get("mobile_url"):
        elements.append({"tag": "action", "actions": [
            _btn("打开待办", None, url=d["mobile_url"])]})
    elements.append(_footer("待办事项 · 单条提醒"))
    return _card("✅ 已完成：%s" % title, "green", elements)


# ── 行情：曲线卡片 ──────────────────────────────────────────────────────────
def stock_curve(d):
    """行情曲线卡：一行摘要 + 一张折线 + 按钮。data::

        name / symbol   「贵州茅台 600519」
        summary         一行关键数字（收盘、区间涨跌、最新日期）
        chart_title     图表内的标题（可选）
        points          [{"date": "08-20", "value": 1380.0}, …]
        source          footer 右边的小字（数据来源）
    """
    name = d.get("name") or "行情"
    label = ("%s %s" % (name, d.get("symbol") or "")).strip()
    points = d.get("points") or []
    # 标题已经在 header 上写了名字，正文只留一行关键数字，别重复
    summary = _clip(d.get("summary") or "", 120)

    elements = []
    if summary:
        elements.append(_md(summary))
    if points:
        elements.append(_chart(_line(points, d.get("x_key") or "date",
                                     d.get("y_key") or "value",
                                     d.get("chart_title") or "")))
    elif not summary:
        elements.append(_md("没取到行情序列。"))
    elements.append(_footer(d.get("source") or "行情曲线"))
    return _card(label, "indigo", elements)


# ── 免打扰攒批 ───────────────────────────────────────────────────────────────
def quiet_digest(d):
    lines = ["**免打扰期间攒下 %d 条**" % int(d.get("count") or 0)]
    for line in (d.get("lines") or [])[:10]:
        lines.append("· " + _clip(line, 70))
    elements = [_md("\n".join(lines))]
    if d.get("mobile_url"):
        elements.append({"tag": "action",
                         "actions": [_btn("打开工作台", None, url=d["mobile_url"])]})
    elements.append(_footer("免打扰汇总"))
    return _card("夜间汇总", "grey", elements)


# ── 测试 ─────────────────────────────────────────────────────────────────────
def test_card(d):
    lines = ["**通知链路已打通。**",
             "渠道：%s" % (d.get("channel_label") or d.get("channel") or "-")]
    if d.get("note"):
        lines.append("———\n%s" % _clip(d["note"], 160))
    elements = [_md("\n".join(lines))]
    if d.get("mobile_url"):
        elements.append({"tag": "action",
                         "actions": [_btn("打开工作台", None, url=d["mobile_url"])]})
    elements.append(_footer("测试推送"))
    return _card("工作台测试推送", "violet", elements)


# ── 通用兜底 ─────────────────────────────────────────────────────────────────
def generic(d):
    lines = []
    if d.get("body"):
        lines.append(_clip(d["body"], 400))
    if d.get("url"):
        lines.append("[打开链接](%s)" % d["url"])
    if not lines:
        lines = ["（无正文）"]
    elements = [_md("\n".join(lines))]
    if d.get("mobile_url") and not d.get("url"):
        elements.append({"tag": "action",
                         "actions": [_btn("打开工作台", None, url=d["mobile_url"])]})
    elements.append(_footer(d.get("app") or ""))
    level = (d.get("level") or "info").lower()
    template = {"error": "red", "warn": "orange"}.get(level, "blue")
    return _card(d.get("title") or "工作台通知", template, elements)


# ── 运维自检 / 情报高分 ─────────────────────────────────────────────────────
def ops_alert(d):
    """Ops 自检告警：一次扫描里发现的问题合成一张卡（不逐条刷屏）。

    `lines` 是本次扫描「新出现」的问题列表；已推过的同类问题按天去重，
    不会每 15 分钟重复一遍。
    """
    level = (d.get("level") or "warn").lower()
    color = "red" if level == "error" else "orange"
    lines = ["**%s**" % _clip(d.get("heading") or "工作台自检发现问题", 90)]
    for line in (d.get("lines") or [])[:8]:
        lines.append("· " + _clip(line, 120))
    if d.get("note"):
        lines.append("———\n" + _clip(d["note"], 160))
    elements = [_md("\n".join(lines))]
    if d.get("mobile_url"):
        elements.append({"tag": "action",
                         "actions": [_btn("打开工作台", None, url=d["mobile_url"])]})
    elements.append(_footer("Ops 自检"))
    return _card(d.get("title") or "工作台需要处理", color, elements)


def intel_digest(d):
    """情报高分速递：只列新出现、相关度最高的几条，附原文链接。"""
    items = (d.get("items") or [])[:5]
    lines = []
    for it in items:
        try:
            score = float(it.get("score") or 0)
        except (TypeError, ValueError):
            score = 0.0
        lines.append("**%s**\n%s · 相关度 %.0f%%" % (
            _clip(it.get("title") or "", 90),
            _clip(it.get("source") or "情报", 40), score * 100))
        if it.get("url"):
            lines.append("[看原文](%s)" % it["url"])
    if not lines:
        lines = ["（本轮没有高分新情报）"]
    elements = [_md("\n".join(lines))]
    if d.get("mobile_url"):
        elements.append({"tag": "action",
                         "actions": [_btn("打开工作台", None, url=d["mobile_url"])]})
    elements.append(_footer("情报采集 · 高分速递"))
    return _card(d.get("title") or "情报高分速递", "blue", elements)


def action_probe(d):
    """按钮链路自检卡。

    为什么需要它：真正业务卡的按钮**都有副作用**（「立即发布」会真发内容、「全部丢弃」会删稿），
    所以第一次验证「手机上点按钮能不能回传」时不该拿它们试。这张卡的按钮走
    ``notify.ping`` —— 只回个时间戳，**不碰任何数据**，专门用来单独验这条链路：
    飞书把点击推给长连接 → 桥回传工作台 → 工作台应答 → 手机上弹出结果。
    """
    lines = [
        "这是**按钮链路自检**卡。点下面的按钮**不会改动任何数据**。",
        "",
        "它验证的是这条链路：飞书 → 长连接 → 工作台 → 原路返回一条 toast。",
        "如果点了没反应，说明飞书后台的**回调 `card.action.trigger` 没配**或**版本没发布**。",
    ]
    elements = [
        _md("\n".join(lines)),
        _hr(),
        {"tag": "action", "actions": [
            _btn("点我自检", {"app": "notify", "action": "notify.ping"}, "primary"),
        ]},
        _footer("通知中枢 · 按钮自检"),
    ]
    return _card("按钮链路自检", "turquoise", elements)


def wool_deal_expiring(d):
    """羊毛看板：临近截止的优惠提醒。

    只给**人可操作**的信息：是什么、值多少、还剩几天、去哪领。
    卡上不放「一键领取」按钮 —— 羊毛看板的红线是不代操作（不代绑卡、不代下单），
    只放官方活动页链接，由用户自己点开自己领。
    """
    title = _clip(d.get("title") or "羊毛即将截止", 80)
    channel = _clip(d.get("channel") or "", 30)
    days = d.get("days_left")
    label = d.get("deadline_label") or ("还剩 %s 天" % days if days is not None else "")
    amount = d.get("reward_amount")
    lines = ["**%s**" % title]
    bits = []
    if channel:
        bits.append("渠道：%s" % channel)
    if amount:
        try:
            bits.append("收益：¥%s" % amount)
        except Exception:
            pass
    if label:
        bits.append("**%s**" % label)
    if bits:
        lines.append(" · ".join(bits))
    if d.get("url"):
        lines.append("[去官方活动页](%s)" % d["url"])
    lines.append("———\n在羊毛看板里核实后标记参与，别错过截止时间。")
    elements = [_md("\n".join(lines)), _footer("羊毛看板")]
    return _card("羊毛看板 · 即将截止", "orange", elements)


def wool_digest(d):
    """羊毛看板：一轮采集/一周汇总的摘要卡。"""
    items = (d.get("items") or [])[:8]
    lines = []
    for it in items:
        lines.append("· **%s**%s" % (_clip(it.get("title") or "", 70),
                                    ("　" + _clip(it.get("note") or "", 50)) if it.get("note") else ""))
    if not lines:
        lines = ["（本轮没有新的羊毛）"]
    elements = [_md("\n".join(lines))]
    if d.get("mobile_url"):
        elements.append({"tag": "action",
                         "actions": [_btn("打开工作台", None, url=d["mobile_url"])]})
    elements.append(_footer("羊毛看板"))
    return _card(d.get("title") or "羊毛看板 · 摘要", "orange", elements)


TEMPLATES = {
    "media_drafted": media_drafted,
    "article": article_view,
    "media_published": media_published,
    "media_login_required": media_login_required,
    "xhs_fav_login": xhs_fav_login,
    "hotlist_digest": hotlist_digest,
    "todo_daily": todo_daily,
    "todo_items": todo_items,
    "todo_task": todo_task,
    "todo_task_done": todo_task_done,
    "stock_curve": stock_curve,
    "quiet_digest": quiet_digest,
    "test": test_card,
    "action_probe": action_probe,
    "ops_alert": ops_alert,
    "intel_digest": intel_digest,
    "wool_deal_expiring": wool_deal_expiring,
    "wool_digest": wool_digest,
    "generic": generic,
}


def build(template, data):
    fn = TEMPLATES.get(template or "generic") or generic
    return fn(data or {})
