# -*- coding: utf-8 -*-
"""Ingest 分类与实体抽取（规则优先）。

- 主题：关键词命中，可解释；LLM 只在 P2 用于「主题/实体补充」，不参与打分。
- 实体：只抽「像机构 / 产品 / 英文专名」的片段，宁缺毋滥，避免把数字当实体。
"""
import re

# 主题关键词（与 sources.json 的配置合并，代码里的作为兜底）
TOPIC_RULES = {
    "macro": ["美联储", "央行", "利率", "加息", "降息", "cpi", "gdp", "通胀",
              "关税", "汇率", "国债", "非农", "货币政策", "财政"],
    "wealth": ["净值", "基金", "股票", "a股", "港股", "美股", "理财", "资产",
               "债券", "黄金", "分红", "估值", "持仓", "券商", "银行"],
    "health": ["睡眠", "体重", "运动", "血压", "心率", "体检", "饮食", "吸烟",
               "饮酒", "疫苗", "医院", "医保", "传染病"],
    "career": ["招聘", "面试", "岗位", "薪资", "公考", "考公", "事业编", "国企",
               "简历", "猎头", "校招", "社招", "公务员", "编制"],
    "city": ["房价", "租房", "公积金", "落户", "地铁", "通勤", "限购", "城市规划",
             "二手房", "新房", "房贷"],
    "tech": ["ai", "人工智能", "芯片", "大模型", "开源", "算力", "机器人",
             "半导体", "算法", "数据中心", "自动驾驶"],
    "crossborder": ["香港", "签证", "开户", "跨境", "外汇", "移民", "海外",
                    "护照", "永居", "境外", "离岸"],
    "policy": ["政策", "监管", "新规", "公告", "通知", "办法", "条例", "征求意见",
               "实施细则", "国务院", "部委"],
}

_ORG_SUFFIX = ("银行", "证券", "基金", "集团", "公司", "交易所", "委员会", "法院",
               "管理局", "研究院", "大学", "医院")
_ORG_RE = re.compile(r"[\u4e00-\u9fa5]{2,12}(?:%s)" % "|".join(_ORG_SUFFIX))
_EN_RE = re.compile(r"\b[A-Z][A-Za-z0-9&.\-]{2,20}\b")
_EN_STOP = {"The", "This", "That", "New", "China", "Chinese", "Breaking",
            "President", "Government", "Monday", "Tuesday", "Wednesday",
            "Thursday", "Friday", "Saturday", "Sunday", "January", "February",
            "March", "April", "May", "June", "July", "August", "September",
            "October", "November", "December"}


def classify(text, topic_rules=None, title=""):
    """返回命中主题列表（最多 4 个）。

    标题命中权重 ×2；命中只出现在正文时要求至少 2 个关键词，
    避免「正文提了一句面试」就把科技新闻归到职业。
    """
    rules = topic_rules or TOPIC_RULES
    title_low = (title or "").lower()
    body_low = (text or "").lower()
    hits = []
    for topic, words in rules.items():
        title_hits = sum(1 for w in words if w.lower() in title_low)
        body_hits = sum(1 for w in words if w.lower() in body_low)
        weight = title_hits * 2 + body_hits
        if title_hits or body_hits >= 2:
            hits.append((topic, weight))
    hits.sort(key=lambda x: (-x[1], x[0]))
    return [t for t, _ in hits[:4]]


def entities(text, limit=6):
    """抽实体：中文机构名 + 英文专名；去重、去停用词。"""
    text = text or ""
    out = []
    for m in _ORG_RE.findall(text):
        out.append(m)
    for m in _EN_RE.findall(text):
        if m in _EN_STOP:
            continue
        out.append(m)
    seen = set()
    result = []
    for e in out:
        key = e.lower()
        if key in seen:
            continue
        seen.add(key)
        result.append(e)
        if len(result) >= limit:
            break
    return result
