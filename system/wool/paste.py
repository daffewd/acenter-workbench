# -*- coding: utf-8 -*-
"""粘贴解析：把一段从银行 App / 微信群 / 短信复制来的文字拆成草稿条目。

为什么要有这个口子（docs/wool_羊毛看板设计开发文档.md §14.5）：
邮件能覆盖电商与 AI 订阅，但银行信用卡、运营商的优惠往往**只出现在 App 里**，
没有邮件可采 —— 没有这个入口，最该抓的一类反而录不进来。

规矩跟邮件通道完全一致（文档 §1.4）：
  * 解析结果一律是**草稿**，人工点「确认入库」才进 deal 表；
  * 金额只记原币/原单位，不折算汇率；折扣记「折」或「%」；
  * 截止时间认不出就留空（宁可空着也不猜）；
  * 「满X减Y」里 X 是门槛、Y 才是到手金额，不许把门槛当收益。

解析分两条路：
  1. 规则解析（默认，纯本地、瞬时、不花钱）：识别中文促销句式
     （满X减Y / 返X / 送X / 8折 / 9.5% off / 截止…）。
  2. LLM 兜底（可选）：规则认不出，或一段文字里混了好几个活动时，用模型拆。
"""
import re

import extractor
import llm

MAX_TEXT = 20000

# 中文促销句式
BENEFIT_RE = re.compile(
    r"(?:立减|减|返|返现|送|赠|抵扣|补贴|直降|省)\s*(?:￥|¥|\$)?\s*(\d+(?:\.\d+)?)\s*"
    r"(元|块|美元|美金|港币|港元|欧元|英镑|新台币|%)?")
THRESHOLD_RE = re.compile(r"满\s*(\d+(?:\.\d+)?)\s*(元|块|美元|港币|港元)?")
DISCOUNT_RE = re.compile(r"(\d+(?:\.\d+)?)\s*折")
PERCENT_OFF_RE = re.compile(r"(\d+(?:\.\d+)?)\s*%\s*off|off\s*(\d+(?:\.\d+)?)\s*%")

REWARD_HINTS = ("能领", "优惠", "返现", "立减", "券", "礼", "权益", "奖励", "补贴",
                "免", "折扣", "折", "送", "赠", "减", "返", "省")
COND_HINTS = ("条件", "要求", "门槛", "需", "满", "新用户", "首刷", "仅限", "限",
              "参与", "方式", "怎么", "如何", "步骤", "入口", "点击", "前往")
DEADLINE_HINTS = ("截止", "有效期", "截至", "结束", "到期", "之前", "活动至", "活动期至")
DATE_IN_LINE_RE = re.compile(r"(20\d{2})[-/年]|\d{1,2}\s*月\s*\d{1,2}\s*日|\d{1,2}[-/]\d{1,2}\b")

TITLE_NOISE_RE = re.compile(r"^[\s\-*•·>#、,，。.!！?？)）\]】>》★☆\U0001F600-\U0001FAFF\u3000]+")
UNIT_MAP = {"元": "CNY", "块": "CNY", "美元": "USD", "美金": "USD", "港币": "HKD",
            "港元": "HKD", "欧元": "EUR", "英镑": "GBP", "新台币": "TWD", "%": "%"}

# 已知品牌 → 渠道名 + 类型。粘贴文本多半没有空格分隔，「标题第一个词」当品牌用
# 会把「您有一张招商银行信用卡专属券」整个当成渠道名，所以这里用白名单先认品牌。
BRAND_LIST = [
    ("中国农业银行", "bank"), ("中国工商银行", "bank"), ("中国建设银行", "bank"),
    ("中国银行", "bank"), ("交通银行", "bank"), ("邮储银行", "bank"),
    ("招商银行", "bank"), ("中信银行", "bank"), ("浦发银行", "bank"),
    ("兴业银行", "bank"), ("平安银行", "bank"), ("广发银行", "bank"),
    ("民生银行", "bank"), ("光大银行", "bank"), ("华夏银行", "bank"),
    ("北京银行", "bank"), ("上海银行", "bank"), ("农业银行", "bank"),
    ("工商银行", "bank"), ("建设银行", "bank"), ("掌上生活", "bank"),
    ("中国移动", "telecom"), ("中国联通", "telecom"), ("中国电信", "telecom"),
    ("云闪付", "other"), ("银联", "other"), ("支付宝", "ecom"), ("微信支付", "ecom"),
]


def _clean_title(line):
    title = TITLE_NOISE_RE.sub("", (line or "").strip())
    title = title.strip("。.；;，,、 ")
    return title[:60]


def _pick_deadline(lines):
    """挑截止时间所在行。

    优先挑**带日期**的那行 —— 「活动期间消费满100返20元」里有「活动」字样，
    但它不是截止时间；真带日期的那行才是要的。
    """
    cand = [ln for ln in lines if any(h in ln for h in DEADLINE_HINTS)]
    dated = [ln for ln in cand if DATE_IN_LINE_RE.search(ln)]
    if dated:
        return dated[0]
    return cand[0] if cand else ""


def _channel_from_title(title, url):
    """渠道名：标题首词（像品牌才用）→ 域名 → 空。

    中文标题没有空格分词，「星巴克咖啡券」整个当渠道名没意义，
    这种时候退到域名（starbucks.com）更可读。
    """
    text = (title or "").strip()
    token = re.split(r"[\s，,：:、。·|]+", text)[0].strip("：:，,。、（）()「」【】[]·|-—")
    if token and len(token) <= 28 and not token.isdigit() and "/" not in token \
            and not token.lower().startswith("http"):
        # 纯中文首词往往是整个标题，判不出品牌就别硬用
        if re.search(r"[A-Za-z0-9]", token):
            return token
    dom = extractor._clean_url(url)
    if dom:
        return re.sub(r"^https?://", "", dom).split("/")[0].lower().replace("www.", "")
    return token or ""


def _pick(lines, hints, skip=0):
    """挑第一条命中关键词的行（skip 用于跳过已用作标题的行）。"""
    seen = 0
    for ln in lines:
        if any(h in ln for h in hints):
            if seen < skip:
                seen += 1
                continue
            return ln.strip()
    return ""


def _money(text):
    """从促销句式里抽「到手金额 + 单位 + 门槛 + 收益形式」。

    顺序很重要：先找「减/返/送」这种**受益金额**，再退回带货币符号的金额。
    「满500元减50元」里 500 是门槛不是收益，靠这个顺序才不会认错。
    """
    threshold = 0.0
    m = THRESHOLD_RE.search(text or "")
    if m:
        try:
            threshold = float(m.group(1))
        except (TypeError, ValueError):
            threshold = 0.0

    m = BENEFIT_RE.search(text or "")
    if m:
        try:
            value = float(m.group(1))
        except (TypeError, ValueError):
            value = 0.0
        unit_raw = (m.group(2) or "").strip()
        if unit_raw == "%":
            return value, "%", threshold, "discount"
        unit = UNIT_MAP.get(unit_raw, "CNY" if unit_raw else "")
        return value, unit, threshold, "cash"

    m = DISCOUNT_RE.search(text or "")
    if m:
        try:
            value = float(m.group(1))
        except (TypeError, ValueError):
            value = 0.0
        return value, "折", threshold, "discount"

    m = PERCENT_OFF_RE.search(text or "")
    if m:
        raw = m.group(1) or m.group(2)
        try:
            value = float(raw)
        except (TypeError, ValueError):
            value = 0.0
        return value, "%", threshold, "discount"

    amount, unit = extractor._parse_money(THRESHOLD_RE.sub(" ", text or ""))
    if amount:
        return amount, unit or "CNY", threshold, "cash"
    tokens = extractor._parse_tokens(text or "")
    if tokens:
        return tokens, "token", threshold, "token"
    return 0.0, "", threshold, ""


def _rule(text):
    """规则解析一段粘贴文本。返回草稿 payload 列表（认不出就返回空）。"""
    lines = [ln.strip() for ln in (text or "").splitlines() if ln.strip()]
    if not lines:
        return []

    # 整段如果就是「羊毛汇总」那种带字段的版式，直接复用邮件规则解析器
    if any(k in text for k in ("能领什么", "截止：", "截止:")):
        entries = extractor.parse_newsletter(text)
        if entries:
            pseudo = {"subject": lines[0][:80]}
            return [extractor._entry_to_draft(e, pseudo) for e in entries]

    reward_lines = [ln for ln in lines if any(h in ln for h in REWARD_HINTS)]
    title_line = reward_lines[0] if reward_lines else lines[0]
    title = _clean_title(title_line)
    if not title:
        return []

    rest = [ln for ln in reward_lines if ln != title_line]
    reward_desc = "；".join(rest[:3]) if rest else title_line
    cond_line = _pick(lines, COND_HINTS)
    deadline_text = _pick_deadline(lines)
    url = extractor._clean_url(text)

    amount, unit, threshold, reward_type = _money(reward_desc + " " + cond_line)
    if not amount:
        amount, unit, threshold, reward_type = _money(text)

    eligibility = cond_line
    if threshold and "满" not in (eligibility or ""):
        eligibility = ("；".join(x for x in [eligibility, "门槛：满%s" % ("%g" % threshold)] if x))

    kind = extractor._infer_kind("%s %s %s" % (title, url, reward_desc))
    channel = ""
    for name, brand_kind in BRAND_LIST:
        if name in text:
            channel = name
            kind = brand_kind
            break
    if not channel:
        channel = _channel_from_title(title, url)

    note = "手动粘贴原文：\n%s" % (text or "")[:600]
    if not reward_type:
        reward_type = "gift" if reward_desc else "cash"

    payload = {
        "title": title,
        "channel_hint": channel,
        "channel_kind": kind,
        "category": "",
        "reward_type": reward_type,
        "reward_amount": amount,
        "reward_unit": unit if amount else "",
        "reward_desc": reward_desc[:300],
        "threshold_amount": threshold,
        "eligibility": (eligibility or "")[:300],
        "end_at": extractor._parse_end_at(deadline_text),
        "deadline_text": deadline_text[:200],
        "claim_url": url,
        "tags": "手动粘贴",
        "note": note,
        "confidence": 0.75 if (amount or url) else 0.55,
    }
    return [payload]


PASTE_SYSTEM_PROMPT = (
    "你是「羊毛看板」的抽取器。任务：从用户粘贴的一段活动文本（可能来自银行 App、微信群、"
    "短信截图的文字）里抽出其中所有「限时可领的优惠/返现/券/额度」条目。"
    "只抽真实存在的内容，不要补充、不要推测、不要编造金额和截止日期。"
    "严格输出 JSON，格式为 {\"items\":[...]}，每个元素字段为："
    "title, channel_hint, category, reward_type, reward_amount, reward_unit, reward_desc, "
    "threshold_amount, eligibility, end_at, deadline_text, claim_url, tags, confidence。"
    "reward_type 取值 cash/discount/credit/points/token/gift；"
    "reward_amount 只填数字（不带单位），reward_unit 填原币种或单位（元/USD/HKD/%/折/token）；"
    "「满X减Y」里 reward_amount 填 Y（实际到手/减免的金额），threshold_amount 填 X（门槛）；"
    "「8折」reward_amount 填 8、reward_unit 填 折、reward_type 填 discount；"
    "deadline_text 填原文里关于截止时间的原话；"
    "end_at 能确定就填 ISO8601，不确定就留空字符串（不要硬猜）；"
    "claim_url 填活动页链接；confidence 是 0~1 的置信度。"
    "文本里没有任何优惠就输出 {\"items\":[]}。"
)

PASTE_USER_TEMPLATE = """以下是用户粘贴的活动文本：

{text}

请抽取其中所有可领的优惠条目，只输出 JSON。"""


def _llm(text):
    """LLM 兜底。返回 (items, mode, error)。"""
    try:
        out = llm.chat([{"role": "system", "content": PASTE_SYSTEM_PROMPT},
                        {"role": "user", "content": PASTE_USER_TEMPLATE.format(text=text[:12000])}],
                       app="wool", temperature=0.1, max_tokens=3000, timeout=120)
    except llm.LlmError as exc:
        return [], "none", str(exc)
    data = extractor._extract_json(out)
    if not data or not isinstance(data, dict):
        return [], "none", "模型输出不是可解析的 JSON"
    items = extractor._normalize_items(data)
    if not items:
        return [], "none", "模型没解析出优惠条目"
    for item in items:
        item["tags"] = (item.get("tags") or "") or "手动粘贴"
        item["note"] = "手动粘贴原文：\n%s" % (text or "")[:600]
    return items, "llm", ""


def parse(text, mode="auto"):
    """总入口。返回 (items, mode, error)。

    mode: "auto"（规则优先，认不出再问模型）/ "rule"（只用规则）/ "llm"（只用模型）
    """
    text = (text or "").strip()
    if not text:
        return [], "none", "内容为空"
    if len(text) > MAX_TEXT:
        text = text[:MAX_TEXT]
    if mode == "llm":
        return _llm(text)
    items = _rule(text)
    if items:
        return items, "rule", ""
    if mode == "rule":
        return [], "none", "规则没认出活动（可以试试「用模型解析」）"
    return _llm(text)
