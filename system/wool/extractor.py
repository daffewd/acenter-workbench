# -*- coding: utf-8 -*-
"""邮件 → 羊毛草稿。

两条路径，**规则优先、LLM 兜底**：
  1. 规则解析：认得「羊毛汇总」这类固定版式（每条都有 能领什么/条件/截止/步骤/官方链接），
     直接正则切，稳、免费、可复现；
  2. LLM 抽取：版式认不出来的邮件，走模型抽（走 llm.json 的 apps.wool 渠道），
     仍然**只产出草稿**，人工确认后才进 deal 表。

两者都遵守同一条底线（docs/wool_羊毛看板设计开发文档.md §1.4）：
  * 抽取结果一律是草稿，不直接入正式表；
  * verify_state 初始 unverified（未经官方页面核实）；
  * 不编数字：金额抽不到就记 0 并把原话留在 reward_desc。
"""
import datetime
import re

import llm

# ── 版式常量 ────────────────────────────────────────────────────────────────
SECTION_RE = re.compile(r"^([一二三四五六七八九十]+)、\s*(.+?)\s*$")
SEP_RE = re.compile(r"^[=\-─—_*]{3,}\s*$")
STEP_RE = re.compile(r"^\s*\d+[.、)]\s*")
FIELD_RE = re.compile(r"^\s*[-*•]\s*([^：:]{2,12})\s*[：:]\s*(.*)$")
URL_RE = re.compile(r"https?://[^\s，。）)、】\"'<>]+")
MONEY_RE = re.compile(
    r"(?:[$￥€£]\s?(\d[\d,]*(?:\.\d+)?)"
    r"|(\d[\d,]*(?:\.\d+)?)\s*(?:美元|美金|元|块|港币|港元|欧元|英镑|新台币"
    r"|USD|CNY|RMB|HKD|EUR|GBP|TWD))")
TOKEN_RE = re.compile(r"(\d[\d,\.]*)\s*([万亿]?)?\s*(?:亿|万)?\s*(?:个)?\s*(?:Muse\s*)?(token|tokens|词元)")

# 已知渠道 → 类型（用于推断 channel.kind）
DOMAIN_KIND = {
    "cmbchina.com": "bank", "icbc.com.cn": "bank", "ccb.com": "bank",
    "abchina.com": "bank", "boc.cn": "bank", "citicbank.com": "bank",
    "cmbchina.cn": "bank", "spdb.com.cn": "bank", "ceb.com.cn": "bank",
    "pingan.com": "bank", "unionpay.com": "bank",
    "alipay.com": "ecom", "tenpay.com": "ecom", "weixin.qq.com": "ecom",
    "jd.com": "ecom", "tmall.com": "ecom", "taobao.com": "ecom",
    "pinduoduo.com": "ecom", "meituan.com": "ecom", "ele.me": "ecom",
    "topcashback.com": "ecom", "selfridges.com": "ecom", "ebay.com": "ecom",
    "amazon.com": "ecom", "aliexpress.com": "ecom", "temu.com": "ecom",
    "etsy.com": "ecom", "smzdm.com": "ecom", "suning.com": "ecom",
    "juhuasuan.com": "ecom", "vip.com": "ecom", "moutai519.com.cn": "ecom",
    "10086.cn": "telecom", "10010.com": "telecom", "189.cn": "telecom",
    "10000.com": "telecom", "chinatelecom.com.cn": "telecom",
}
AI_HINTS = ("openrouter", "you.com", "cohere", "inceptionlabs", "packet.ai", "agentrouter",
            "cloudflare", "groq", "vercel", "modal", "runpod", "vast.ai", "together",
            "fireworks", "huggingface", "anthropic", "openai", "minimax", "siliconflow",
            "googleapis", "mistral", "deepseek", "moonshot", "aliyun", "volcengine", "baidu",
            "novita", "nebius", "braintrust", "pollinations", "daytona", "e2b", "prized",
            "amd.com", "z.ai", "dashscope", "doubao", "qwen", "perplexity", "exa.ai")
AI_WORDS = ("额度", "免费", "api", "模型", "token", "gpu", "沙箱", "试用", "推理", "key",
            "agents", "agent", "生成", "图像", "视频")
BANK_HINTS = ("银行", "信用卡", "借记卡", "刷卡", "首刷", "分期", "储蓄卡", "云闪付", "银联")


def _clean_url(text):
    m = URL_RE.search(text or "")
    return m.group(0).rstrip(".,;") if m else ""


def _infer_kind(text):
    """从标题/链接/正文猜渠道类型。猜不出就归 other，不硬编。"""
    blob = (text or "").lower()
    for dom, kind in DOMAIN_KIND.items():
        if dom in blob:
            return kind
    for hint in AI_HINTS:
        if hint in blob:
            return "ai"
    for hint in BANK_HINTS:
        if hint in (text or ""):
            return "bank"
    if any(w in blob for w in AI_WORDS):
        return "ai"
    return "other"


def _infer_channel_name(title, url=""):
    """从标题取品牌名，取不到再退化到域名。

    标题第一个词通常就是品牌（"Z.ai 免费 Flash 模型" → Z.ai、
    "八达通 Octopus 消费优惠" → 八达通、"Groq 免费档" → Groq），
    比「域名首段」靠谱得多 —— 后者会把 docs.z.ai 变成 DOCS、raw.githubusercontent.com 变成 RAW。
    """
    text = (title or "").strip()
    if text:
        token = re.split(r"[\s，,：:、。·|]+", text)[0].strip("：:，,。、（）()「」【】[]·|-—")
        # 排除明显不是品牌的（纯数字、太长、像路径）
        if token and len(token) <= 28 and not token.isdigit() and "/" not in token \
                and not token.lower().startswith("http"):
            return token
    url = _clean_url(url)
    if not url:
        return ""
    dom = re.sub(r"^https?://", "", url).split("/")[0].lower().replace("www.", "")
    return dom


# 币种识别：先看数字前面的货币标记（HK$ / US$ / NT$ / £ / € / ¥），再看后面的中文单位
CURRENCY_BEFORE = [
    (r"(?:HK|HKD)\s?\$", "HKD"),
    (r"(?:US|USD|S)\s?\$", "USD"),
    (r"(?:NT|TWD)\s?\$", "TWD"),
    (r"(?:A|AUD)\s?\$", "AUD"),
    (r"£", "GBP"),
    (r"€", "EUR"),
    (r"[¥￥]", "CNY"),
]
CURRENCY_AFTER = [
    (r"港币|港元|HKD", "HKD"),
    (r"美元|USD|dollars?", "USD"),
    (r"欧元|EUR", "EUR"),
    (r"英镑|GBP|pounds?", "GBP"),
    (r"新台币|TWD", "TWD"),
    (r"人民币|元|块|CNY|RMB", "CNY"),
]


def _detect_currency(text, number_pos):
    """按「数字前后的货币标记」判断币种，判不出就按符号猜。

    number_pos 是**数字本身**的位置（不是整个匹配的开头）——
    否则 "$50" 的 "$" 落在窗口之外，永远识别不出 USD。
    """
    before = text[max(0, number_pos - 10):number_pos]
    for pat, unit in CURRENCY_BEFORE:
        if re.search(pat, before):
            return unit
    after = text[number_pos:number_pos + 10]
    for pat, unit in CURRENCY_AFTER:
        if re.search(pat, after):
            return unit
    if "$" in before:
        return "USD"
    if "€" in before:
        return "EUR"
    if "£" in before:
        return "GBP"
    return ""


def _parse_money(text):
    """抽金额与原币。抽不到返回 (0.0, "")。**不折算汇率**。"""
    if not text:
        return 0.0, ""
    m = MONEY_RE.search(text)
    if not m:
        return 0.0, ""
    num = m.group(1) or m.group(2)
    if not num:
        return 0.0, ""
    try:
        value = float(num.replace(",", ""))
    except ValueError:
        return 0.0, ""
    num_pos = m.start(1) if m.group(1) else m.start(2)
    unit = _detect_currency(text, num_pos) or "元"
    return value, unit


def _parse_tokens(text):
    """抽 token 数量（按「亿/万」折算）。"""
    if not text:
        return 0.0
    m = TOKEN_RE.search(text)
    if not m:
        return 0.0
    try:
        value = float(m.group(1).replace(",", ""))
    except (ValueError, AttributeError):
        return 0.0
    scale = (m.group(2) or "") + (m.group(0)[m.start(1) + len(m.group(1)):][:1]
                                    if "亿" in m.group(0) else "")
    if "亿" in m.group(0):
        value *= 1e8
    elif "万" in m.group(0):
        value *= 1e4
    return value


def _parse_end_at(text, fallback_year=None):
    """从「截止：…」里抽绝对截止时间。认不出就返回空串（宁可空着也不猜）。

    时区口径：原文写了 UTC 就按 UTC，否则按本地时区（邮件一般用北京时间，
    本地解释比先转 UTC 再转回来更不容易错 8 小时）。
    """
    if not text:
        return ""
    raw = text.strip()
    if any(k in raw for k in ("未注明", "以官网为准", "长期", "随时", "截止不明")):
        return ""
    is_utc = "UTC" in raw.upper() or "GMT" in raw.upper()
    tz = datetime.timezone.utc if is_utc else datetime.datetime.now().astimezone().tzinfo
    m = re.search(r"(20\d{2})[-/年](\d{1,2})[-/月](\d{1,2})日?"
                  r"(?:\s*[ T](\d{1,2}):(\d{2}))?", raw)
    if m:
        y, mo, d = int(m.group(1)), int(m.group(2)), int(m.group(3))
        hh = int(m.group(4) or 0)
        mm = int(m.group(5) or 0)
        try:
            if hh == 24 and mm == 0:
                # 中文活动常写「24:00 到期」＝ 当天结束 → 折成次日 00:00
                dt = datetime.datetime(y, mo, d, tzinfo=tz) + datetime.timedelta(days=1)
            else:
                dt = datetime.datetime(y, mo, d, hh, mm, tzinfo=tz)
            return dt.astimezone().replace(microsecond=0).isoformat()
        except ValueError:
            return ""
    m = re.search(r"(\d{1,2})-(\d{1,2})\b", raw)
    if m and fallback_year:
        try:
            dt = datetime.datetime(fallback_year, int(m.group(1)), int(m.group(2)), tzinfo=tz)
            return dt.astimezone().replace(microsecond=0).isoformat()
        except ValueError:
            return ""
    return ""


def _blank_entry():
    return {"title": "", "reward_desc": "", "eligibility": "", "deadline_text": "",
            "steps": [], "url": "", "reference": "", "category": "", "section": "",
            "excluded": False}


def parse_newsletter(body):
    """规则解析「羊毛汇总」版式。返回条目列表（dict）。

    认得的字段：能领什么 / 条件 / 截止 / 步骤 / 官方链接 / 参考来源。
    「已结束 / 已排除」段落里的条目一律跳过（不算羊毛）。

    条目起点判定：**看下一行是不是字段行**（`- 能领什么：…`）。
    这个版式里字段都是单行长文本，条目标题后面紧跟字段行；
    而字段值的续行后面跟的是别的字段或空行 —— 靠这条规则区分「标题」与「续行」，
    比「看上一行是不是空行」稳（段落首条标题上面是分隔线而不是空行）。
    """
    entries = []
    if not body:
        return entries
    lines = body.splitlines()
    section = ""
    in_excluded = False
    current = None
    steps = []
    in_steps = False
    last_field = None

    def flush():
        nonlocal current, steps, in_steps, last_field
        if current and current["title"]:
            current["steps"] = steps[:]
            entries.append(current)
        current = None
        steps = []
        in_steps = False
        last_field = None

    def next_meaningful(idx):
        j = idx + 1
        while j < len(lines):
            s = lines[j].strip()
            if s and not SEP_RE.match(s):
                return s
            j += 1
        return ""

    i = 0
    while i < len(lines):
        raw_line = lines[i]
        stripped = raw_line.strip()

        if not stripped or SEP_RE.match(stripped):
            i += 1
            continue

        m = SECTION_RE.match(stripped)
        if m and len(stripped) < 40:
            flush()
            section = m.group(2).strip()
            in_excluded = "已结束" in section or "已排除" in section
            i += 1
            continue

        if stripped.startswith("已结束") or "已结束 / 已排除" in stripped:
            flush()
            in_excluded = True
            i += 1
            continue

        if in_excluded:
            # 「已结束 / 已排除」整段跳过，直到下一个章节标题
            i += 1
            continue

        fm = FIELD_RE.match(raw_line)
        if fm:
            in_steps = False
            key = fm.group(1).strip()
            value = fm.group(2).strip()
            if current is None:
                current = _blank_entry()
                current["title"] = "(未命名)"
                current["section"] = section
            low = key
            if "能领" in low or "价值" in low:
                current["reward_desc"] = value
                last_field = "reward_desc"
            elif "条件" in low or "要求" in low or "前提" in low:
                current["eligibility"] = value
                last_field = "eligibility"
            elif "截止" in low or "有效期" in low or "期限" in low:
                current["deadline_text"] = value
                last_field = "deadline_text"
            elif "步骤" in low or "怎么领" in low or "方法" in low:
                in_steps = True
                steps = []
                last_field = "steps"
            elif "链接" in low or "地址" in low or "官网" in low:
                current["url"] = _clean_url(value) or value.strip()
                last_field = "url"
            elif "来源" in low or "参考" in low or "核实" in low:
                current["reference"] = value
                last_field = "reference"
            else:
                current.setdefault("extra", []).append("%s：%s" % (key, value))
                last_field = "extra"
            i += 1
            continue

        if STEP_RE.match(stripped):
            if current is not None:
                steps.append(stripped)
                in_steps = True
            i += 1
            continue

        # 普通行：下一行是字段 → 条目标题；否则是上一个字段的续行
        nxt = next_meaningful(i)
        if current is None or FIELD_RE.match(nxt):
            flush()
            current = _blank_entry()
            current["title"] = stripped
            current["section"] = section
        elif in_steps:
            steps.append(stripped)
        elif last_field in ("reward_desc", "eligibility", "deadline_text", "reference"):
            current[last_field] = (current[last_field] + " " + stripped).strip()
        i += 1

    flush()
    return [e for e in entries
            if not ("已结束" in (e.get("section") or "") or "已排除" in (e.get("section") or ""))
            # 空壳条目（只有标题、没有任何字段）通常是正文开头的说明行，丢掉
            and (e.get("reward_desc") or e.get("url") or e.get("eligibility")
                 or e.get("deadline_text"))]


def _entry_to_draft(entry, mail, year_hint=None):
    reward_desc = entry.get("reward_desc") or ""
    eligibility = entry.get("eligibility") or ""
    amount, unit = _parse_money(reward_desc + " " + eligibility)
    tokens = _parse_tokens(reward_desc)
    if not amount and tokens:
        amount, unit = tokens, "token"
    url = entry.get("url") or ""
    kind = _infer_kind("%s %s %s" % (entry.get("title"), url, reward_desc))
    channel = _infer_channel_name(entry.get("title") or "", url)
    steps = entry.get("steps") or []
    note = ""
    if steps:
        note = "步骤：\n" + "\n".join(steps)
    if entry.get("reference"):
        note = (note + "\n" if note else "") + "参考来源：%s" % entry["reference"]
    if mail.get("subject"):
        note = (note + "\n" if note else "") + "来源邮件：%s" % mail["subject"]
    return {
        "title": entry.get("title") or "(未命名)",
        "channel_hint": channel,
        "channel_kind": kind,
        "category": entry.get("section") or entry.get("category") or "",
        "reward_type": "token" if unit == "token" else ("cash" if amount else "gift"),
        "reward_amount": amount,
        "reward_unit": unit if amount else "",
        "reward_desc": reward_desc,
        "threshold_amount": 0.0,
        "eligibility": eligibility,
        "end_at": _parse_end_at(entry.get("deadline_text"), year_hint),
        "deadline_text": entry.get("deadline_text") or "",
        "claim_url": url,
        "tags": entry.get("section") or "",
        "note": note,
        "confidence": 0.9 if amount or url else 0.6,
    }


# ── LLM 兜底 ────────────────────────────────────────────────────────────────
SYSTEM_PROMPT = (
    "你是「羊毛看板」的抽取器。任务：从一封邮件里抽出其中所有「限时可领的免费额度/优惠/返现」条目。"
    "只抽真实存在的优惠，不要补充、不要推测、不要编造金额和截止日期。"
    "严格输出 JSON，格式为 {\"items\":[...]}，每个元素字段为："
    "title, channel_hint, category, reward_type, reward_amount, reward_unit, reward_desc, "
    "threshold_amount, eligibility, end_at, deadline_text, claim_url, tags, confidence。"
    "reward_type 取值 cash/discount/credit/points/token/gift；reward_amount 是数字，"
    "reward_unit 填原币种（元/USD/token 等）；"
    "deadline_text 填邮件里关于截止时间的**原话**（例如「2026-12-16 起开始按 token 收费」）；"
    "end_at 若能确定就填 ISO8601，**不确定就留空字符串**（系统会用 deadline_text 自己换算，你不要硬猜）；"
    "claim_url 填官方活动页链接；confidence 是 0~1 的置信度。"
    "邮件若没有任何优惠，输出 {\"items\":[]}。"
)

USER_TEMPLATE = """发件人：{sender} <{addr}>
主题：{subject}
日期：{date}

正文：
{body}

请抽取其中所有可领的免费额度/优惠条目，只输出 JSON。"""


def _extract_json(text):
    """从模型输出里抠出 JSON（容忍 ```json 包裹和前后废话）。"""
    if not text:
        return None
    raw = text.strip()
    fence = re.search(r"```(?:json)?\s*(.+?)```", raw, re.S)
    if fence:
        raw = fence.group(1).strip()
    start = raw.find("{")
    if start < 0:
        return None
    depth = 0
    for i in range(start, len(raw)):
        if raw[i] == "{":
            depth += 1
        elif raw[i] == "}":
            depth -= 1
            if depth == 0:
                try:
                    import json as _json
                    return _json.loads(raw[start:i + 1])
                except Exception:
                    return None
    return None


def _normalize_items(data):
    """把模型输出的 {"items":[...]} 归一化成草稿 payload 列表。

    模型给的数字/置信度可能不是合法 JSON 类型（字符串、null、NaN），
    这里统一兜成 0；end_at 缺省时用 deadline_text 走规则换算（确定性，不编日期）。
    """
    items = []
    for raw in ((data or {}).get("items") or []):
        if not isinstance(raw, dict):
            continue
        try:
            amount = float(raw.get("reward_amount") or 0)
        except (TypeError, ValueError):
            amount = 0.0
        try:
            threshold = float(raw.get("threshold_amount") or 0)
        except (TypeError, ValueError):
            threshold = 0.0
        try:
            confidence = float(raw.get("confidence") or 0.5)
        except (TypeError, ValueError):
            confidence = 0.5
        channel_hint = str(raw.get("channel_hint") or "")
        blob = "%s %s %s" % (raw.get("title") or "", raw.get("claim_url") or "",
                             raw.get("reward_desc") or "")
        deadline_text = str(raw.get("deadline_text") or "")
        end_at = str(raw.get("end_at") or "")
        if not end_at and deadline_text:
            # 模型不确定就不给 ISO 时间，交给规则换算（确定性，不编日期）
            end_at = _parse_end_at(deadline_text)
        items.append({
            "title": str(raw.get("title") or "(未命名)"),
            "channel_hint": channel_hint,
            "channel_kind": _infer_kind(blob + " " + channel_hint),
            "category": str(raw.get("category") or ""),
            "reward_type": str(raw.get("reward_type") or "cash"),
            "reward_amount": amount,
            "reward_unit": str(raw.get("reward_unit") or "元"),
            "reward_desc": str(raw.get("reward_desc") or ""),
            "threshold_amount": threshold,
            "eligibility": str(raw.get("eligibility") or ""),
            "end_at": end_at,
            "deadline_text": deadline_text,
            "claim_url": str(raw.get("claim_url") or ""),
            "tags": str(raw.get("tags") or ""),
            "note": "",
            "confidence": max(0.0, min(1.0, confidence)),
        })
    return items


def extract_with_llm(mail, timeout=120):
    """LLM 抽取。返回 (items, error)。"""
    body = (mail.get("body") or "")[:12000]
    if not body.strip():
        return [], "邮件正文为空"
    user = USER_TEMPLATE.format(
        sender=mail.get("from_name") or "", addr=mail.get("from_addr") or "",
        subject=mail.get("subject") or "", date=mail.get("date") or "", body=body)
    try:
        text = llm.chat([{"role": "system", "content": SYSTEM_PROMPT},
                         {"role": "user", "content": user}],
                        app="wool", temperature=0.1, max_tokens=4000, timeout=timeout)
    except llm.LlmError as exc:
        return [], str(exc)
    data = _extract_json(text)
    if not data or not isinstance(data, dict):
        return [], "模型输出不是可解析的 JSON"
    return _normalize_items(data), ""


def extract(mail, prefer_llm=False, allow_llm=True):
    """总入口：返回 (items, mode, error)。

    mode: "rule"（规则解析）/ "llm"（模型抽取）/ "none"（没有可抽的）
    allow_llm=False 时即使规则解析失败也不调用模型（采集器按发件人白名单与单轮配额控制）。
    """
    body = mail.get("body") or ""
    year_hint = None
    dm = re.search(r"(20\d{2})", mail.get("subject") or "")
    if dm:
        year_hint = int(dm.group(1))

    if not prefer_llm:
        entries = parse_newsletter(body)
        if entries:
            return [_entry_to_draft(e, mail, year_hint) for e in entries], "rule", ""

    if not allow_llm:
        return [], "none", "已跳过 LLM 抽取（非白名单发件人或本轮配额用尽）"

    items, err = extract_with_llm(mail)
    if items:
        return items, "llm", ""
    # 规则也没抽到 → 再用 LLM 兜一次（已失败则把错误带回去）
    return [], "none", err
