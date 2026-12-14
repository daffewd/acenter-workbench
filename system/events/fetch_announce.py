# -*- coding: utf-8 -*-
"""events · 官方公布数（公告类）取数 —— 第三方新闻聚合接口。

════════ 为什么要这样取 ════════
考研报名人数、国考通过资格审查人数这类数，官方**一年只公布一次**，且只以「公告/新闻通稿」
形式发布，没有任何时序接口（官方机器接口里查不到，东财/世行也没有）。
机器可读的只剩**第三方新闻聚合接口**（东方财富全网搜索）——它收录了官方通稿的转载。

所以这组指标的口径是「**官方公布数（媒体转载）**」，不是时序接口数据：
值随公告发布而出现，一年一个点；拿不到就那个年份没有点，不补 0。

════════ 七条硬规则（宁缺勿错）════════
① 句子必须含「口径短语」（报名人数 / 资格审查），且数字前 60 字内必须出现该指标的
   口径关键词（考研|研究生 / 国考|公务员）。**关键词就近归属**：若对方口径的关键词
   （如「国考」）更靠近数字，则该数字属于对方口径，丢掉。
② 数字前的修饰词命中即丢：约/近/超过/增长了/减少了/突破…——
   那是约数、增量或阈值，不是公布的水平值。
③ 年份必须与数字**同句**，且取**数字前最近**的年份标记（年度/届 也算年份）；
   句中若出现「分别」，说明是「2025年、2026年……分别为甲、乙」的枚举句，
   改为**按出现顺序**一一对应（数量对不上就整句弃用，绝不猜）。
④ 时间闸：值所属年份的**上一年**报名截止（研考 10 月下旬）/公告日（国考 10 月中）之前
   发布的文章不算最终值 —— 报名没结束时媒体报的是实时数。
⑤ **同一年度出现两个不同数值 → 该年度整年丢弃**（媒体口径打架，不猜）。
⑥ **同一数值若同时归属多个年度 → 这些年度全部丢弃**（媒体错位一年的典型表现：
   把 2026 年的数说成 2025 年，值会同时出现在两个年份上）。
   ⑤⑥ 都在**印证通过之后**才生效：只有一家媒体说的那个数，先被⑦淘汰，
   不会拖累同一年份里被多家媒体证实的正主。
⑦ 印证要求：**至少 2 家不同媒体，且至少 2 种不同表述**。
   同稿通发（4 家媒体一字不差转载同一篇通稿）只算 **1 次**印证 ——
   否则一条错稿能被「多家报道」包装成共识。

另加：预测/未定说法（预计/截至/实时/网报…）与其它口径（参考人数/实际参考…）命中即丢。

════════ 年份标签约定（实证，见 docs v2.2 §1.4）════════
研考「20XX 年」= 该年度**录取**年，考试在 20XX-1 年 12 月、报名在 20XX-1 年 10 月；
国考「20XX 年度」= 考试在 20XX-1 年 11 月、公告与报名在 20XX-1 年 10 月。
两者一致：**值所属年度的次年 10 月中下旬才可能有最终值**，更早的文章只能更早。
"""
from __future__ import annotations

import datetime as dt
import json
import re
import urllib.parse
from typing import Any

from common import fetch_text

SEARCH_API = "https://search-api-web.eastmoney.com/search/jsonp?cb=&param="

# 数字前多少字内必须出现口径关键词
CTX_WINDOW = 60
# 年份标记与数字的最大距离（字）
YEAR_WINDOW = 30

# 预测 / 未定说法 —— 命中即丢整句
HEDGE = ("预计", "预估", "有望", "或将", "或超", "据估算", "估算", "预测", "机构预测",
         "老师", "专家", "称将", "正在", "目前", "截至", "实时", "网报", "已报名",
         "或将达", "有望达")

# 「参考人数」「实考人数」是另一个口径，不能当「资格审查通过人数」
OTHER_CALIBER = ("参考人数", "实际参考", "实际参加", "缺考", "缴费人数",
                 "网上报名人数", "实考人数", "参加考试人数")

# 数字前的修饰词：命中即丢这个数字（约数 / 增量 / 阈值，不是公布水平值）
#   约/近/接近/超过 → 约数或阈值（「约 260 万」「突破 300 万」）
#   增长了/减少了 → 增量（「减少了 131 万」不是水平值）
#   注意用锚定匹配：「增长至 371 万」「下降至 343 万」是水平值，不能误杀。
BAD_MOD = re.compile(
    r"(?:约|近|接近|大约|将近|不足|超过|超|逾|多出|新增|突破|"
    r"增长了|增长|增加了|增加|减少了|减少|上升了|上升|下降了|下降|"
    r"少了|多了|相差|差额|净增|净减)\s*$")

NUM_RE = re.compile(r"(\d+(?:\.\d+)?)\s*万")


def _search(keyword: str, pages: int = 2, page_size: int = 30,
            timeout: float = 25.0) -> list[dict[str, Any]]:
    """东财全网搜索（第三方聚合接口）。"""
    out: list[dict[str, Any]] = []
    seen: set[str] = set()
    for page in range(1, pages + 1):
        param = {
            "uid": "", "keyword": keyword, "type": ["cmsArticleWebOld"],
            "client": "web", "clientType": "web", "clientVersion": "curr",
            "param": {"cmsArticleWebOld": {"searchScope": "default", "sort": "default",
                                           "pageIndex": page, "pageSize": page_size,
                                           "preTag": "", "postTag": ""}},
        }
        url = SEARCH_API + urllib.parse.quote(json.dumps(param, ensure_ascii=False))
        try:
            text, _ = fetch_text(url, timeout=timeout)
            data = json.loads(text)
        except Exception as e:                            # noqa: BLE001
            print(f"[fetch_announce] 搜索失败 {keyword} p{page}: {type(e).__name__}: {e}")
            continue
        items = ((data.get("result") or {}).get("cmsArticleWebOld") or [])
        for it in items:
            key = str(it.get("code") or it.get("url") or "")
            if key and key in seen:
                continue
            seen.add(key)
            out.append(it)
    return out


def _clean(s: Any) -> str:
    return re.sub(r"<[^>]+>", "", str(s or ""))


def _sentences(text: str) -> list[str]:
    parts = re.split(r"[。！？!?；;\n]", text)
    return [p.strip() for p in parts if p.strip()]


def _article_date(item: dict[str, Any]) -> dt.date | None:
    raw = str(item.get("date") or "")[:10]
    try:
        return dt.date.fromisoformat(raw)
    except ValueError:
        return None


def _norm(s: str) -> str:
    """表述指纹：数字统一成 #、去掉标点空格 —— 同一段话 = 同一个指纹。"""
    s = re.sub(r"\d", "#", s)
    return re.sub(r"[^#一-鿿A-Za-z]", "", s)


def _claim_fingerprint(sent: str, spec: dict[str, Any]) -> str:
    """一句话的「主张指纹」。

    只取**第一个口径关键词之后**的部分：同稿通发时各家往往只改开头（「但一组…」
    vs「此外，一组…」），整句指纹会把一篇通稿算成几种表述，从而伪造多源印证。
    """
    pos = len(sent)
    for kw in spec["context"]:
        p = sent.find(kw)
        if p >= 0:
            pos = min(pos, p)
    return _norm(sent[pos:])


def _context_pos(sent: str, num_start: int, keywords: list[str]) -> int | None:
    """数字前窗口内最后一个口径关键词的起始位置（没有则 None）。"""
    win_start = max(0, num_start - CTX_WINDOW)
    win = sent[win_start:num_start]
    best: int | None = None
    for kw in keywords:
        p = win.rfind(kw)
        if p >= 0 and (best is None or p > best):
            best = p + win_start
    return best


def _year_of(sent: str, num_start: int, years: list[tuple[int, int]]) -> int | None:
    """数字**前面最近**的年份标记（前面没有才看后面最近的）。

    中文里年份写在数字前面是常态（「2024年的383万」），所以先看前面；
    只看「最近」会出错：「2024年的383万和2025年的343万」里 383 离 2025 更近。
    """
    before = [(p, y) for p, y in years if p < num_start]
    if before:
        p, y = max(before, key=lambda t: t[0])
        if num_start - p <= YEAR_WINDOW:
            return y
        return None
    after = [(p, y) for p, y in years if p >= num_start]
    if after:
        p, y = min(after, key=lambda t: t[0])
        if p - num_start <= YEAR_WINDOW:
            return y
    return None


def _pairs(sent: str, spec: dict[str, Any]) -> list[tuple[int, float]]:
    """一句里可信的「年份 → 数值」配对。

    逐个数字过三关：口径关键词就近归属 → 修饰词（约数/增量/阈值）→ 量级合理；
    再按年份标记配对（枚举句按顺序对应）。
    """
    years = [(m.start(), int(m.group(1))) for m in re.finditer(spec["year_re"], sent)]
    if not years:
        return []

    cands: list[tuple[int, float]] = []
    lo, hi = spec["range"]
    for nm in NUM_RE.finditer(sent):
        prefix = sent[max(0, nm.start() - 8):nm.start()]
        if BAD_MOD.search(prefix):
            continue                                    # 约数 / 增量 / 阈值
        ctx = _context_pos(sent, nm.start(), spec["context"])
        if ctx is None:
            continue                                    # 数字前没有本指标口径词
        blocked = _context_pos(sent, nm.start(), spec["block_context"])
        if blocked is not None and blocked > ctx:
            continue                                    # 对方口径更贴近这个数字
        try:
            value = float(nm.group(1))
        except ValueError:
            continue
        if not (lo <= value <= hi):
            continue
        cands.append((nm.start(), value))
    if not cands:
        return []

    if "分别" in sent:
        # 枚举句：年份与数字按出现顺序一一对应，数量对不上就整句弃用
        if len(years) != len(cands):
            return []
        return [(years[i][1], cands[i][1]) for i in range(len(years))]

    out: list[tuple[int, float]] = []
    for start, value in cands:
        year = _year_of(sent, start, years)
        if year is not None:
            out.append((year, value))
    return out


def extract(spec: dict[str, Any], timeout: float = 25.0) -> list[dict[str, Any]]:
    """按配置抽取「年份 → 公布值」（自带取语料）。

    返回 [{period, period_text, value, report_date, media, evidence}]。
    """
    return _extract_from(_corpus(timeout=timeout), spec)


def _corpus(timeout: float = 25.0) -> list[dict[str, Any]]:
    """公告类语料：一次性取回，两个指标共用（省请求，也互相看得见对方的报道）。

    6 条查询 × 2 页 ≈ 12 个请求 ≈ 15 秒（同域名 1.2s 限速），卡在 40s 同步预算内。
    """
    out: list[dict[str, Any]] = []
    seen: set[str] = set()
    for kw in CORPUS_QUERIES:
        for item in _search(kw, pages=2, timeout=timeout):
            key = str(item.get("code") or item.get("url") or "")
            if key and key in seen:
                continue
            seen.add(key)
            out.append(item)
    return out


def _extract_from(items: list[dict[str, Any]], spec: dict[str, Any]) -> list[dict[str, Any]]:
    """在给定语料上按配置抽取「年份 → 公布值」。

    返回 [{period, period_text, value, report_date, media, evidence}]。
    """
    # (年份, 数值) → {媒体: {表述指纹: 最早文章日期}}
    hits: dict[tuple[int, float], dict[str, dict[str, dt.date]]] = {}

    for item in items:
        adate = _article_date(item)
        if not adate:
            continue
        media = str(item.get("mediaName") or "未知来源")
        blob = _clean(item.get("title")) + "。" + _clean(item.get("content"))
        for sent in _sentences(blob):
            if not any(p in sent for p in spec["phrase"]):
                continue
            if any(w in sent for w in HEDGE):
                continue
            if any(w in sent for w in OTHER_CALIBER):
                continue
            for year, value in _pairs(sent, spec):
                # 时间闸：最终值最早出现在「值所属年度的上一年」10 月中下旬
                off, mo, day = spec["gate"]
                if adate < dt.date(year + off, mo, day):
                    continue
                media_map = hits.setdefault((year, value), {})
                per_media = media_map.setdefault(media, {})
                fp = _claim_fingerprint(sent, spec)
                per_media[fp] = min(per_media.get(fp, adate), adate)

    # 规则⑦先过：≥2 家不同媒体，且 ≥2 种不同表述（同稿通发只算一次）
    corroborated: dict[tuple[int, float], dict[str, dict[str, dt.date]]] = {}
    for key, media_map in hits.items():
        variants = {fp for fps in media_map.values() for fp in fps}
        if len(media_map) < spec.get("min_media", 2):
            continue
        if len(variants) < spec.get("min_variants", 2):
            continue
        corroborated[key] = media_map

    # 规则⑤：同一年度出现多个不同数值 → 该年度整年丢弃
    by_year: dict[int, set[float]] = {}
    for (year, value) in corroborated:
        by_year.setdefault(year, set()).add(value)

    # 规则⑥：同一数值同时归属多个年度 → 这些年度全部丢弃（媒体错位一年）
    by_value: dict[float, set[int]] = {}
    for (year, value) in corroborated:
        by_value.setdefault(value, set()).add(year)
    dup_years: set[int] = set()
    for value, years in by_value.items():
        if len(years) > 1:
            dup_years |= years

    points: list[dict[str, Any]] = []
    for (year, value), media_map in corroborated.items():
        if len(by_year[year]) > 1 or year in dup_years:
            continue
        variants = {fp for fps in media_map.values() for fp in fps}
        dates = [d for fps in media_map.values() for d in fps.values()]
        first = min(dates)
        points.append({
            "period": str(year),
            "period_text": spec.get("period_text", "{year}年").format(year=year),
            "value": value,
            "value2": None,
            "yoy": None,
            "report_date": first.isoformat(),
            "media": sorted(media_map),
            "evidence": len(variants),
        })
    points.sort(key=lambda p: p["period"])
    return points


# ── 语料查询（两个指标共用一份，避免重复请求）────────────────────────────
# 注意「考研报名人数 峰值」这条：国考那条「2021年度157.6万 → 2026年度371.8万」的
# 历年趋势句，只有这个查询能命中（换任何国考关键词都搜不到），
# 但它带「峰值」是因为那篇稿子同时在讲考研的峰值曲线。取回的句子再由口径规则裁决。
CORPUS_QUERIES = [
    "考研报名人数",
    "考研报名人数 峰值",
    "全国硕士研究生招生考试报名人数",
    "硕士研究生考试报名人数",
    "国考资格审查通过人数",
    "公务员考试 资格审查 万人",
]


# ── 两个公告类指标的抽取配置 ────────────────────────────────────────────────
SPECS: dict[str, dict[str, Any]] = {
    "postgrad_apply": {
        "phrase": ["报名人数"],
        "context": ["考研", "研究生"],
        "block_context": ["国考", "公务员", "省考", "事业单位"],
        "year_re": r"(20\d{2})\s*(?:年度|年|届)",
        "range": (100, 600),          # 万人，考研量级
        "min_media": 2,
        "min_variants": 2,
        "gate": (-1, 10, 20),         # 研考报名截止（上年 10 月下旬）→ 之前无最终值
        "period_text": "{year}年",
    },
    "civil_apply": {
        "phrase": ["资格审查", "报名人数"],
        "context": ["国考", "公务员"],
        "block_context": ["考研", "研究生"],
        "year_re": r"(20\d{2})\s*(?:年度|年|届)",
        "range": (100, 500),          # 万人，国考量级
        "min_media": 2,
        "min_variants": 2,
        "gate": (-1, 10, 14),         # 国考公告日（上年 10 月中）→ 之前无公布值
        "period_text": "{year}年度",
    },
}


def fetch_metric(code: str, timeout: float = 25.0) -> list[dict[str, Any]]:
    """按指标 code 取公告类序列（与 fetch_eastmoney.fetch_metric 同签名）。"""
    spec = SPECS.get(code)
    if spec is None:
        raise KeyError(f"公告类没有指标 {code}")
    return extract(spec, timeout=timeout)


def fetch_all(timeout: float = 25.0) -> dict[str, list[dict[str, Any]]]:
    """一次取语料，抽取全部公告类指标（省请求：两个指标共用一份语料）。"""
    items = _corpus(timeout=timeout)
    return {code: _extract_from(items, spec) for code, spec in SPECS.items()}
