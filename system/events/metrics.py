# -*- coding: utf-8 -*-
"""events · 指标注册表 —— **唯一事实源**。

东财数据中心接口一改，最可能要改的就是这里：一张表写清
「取哪个报表 reportName / 取哪个字段 / 这个数是什么口径 / 验证到什么程度」。
别在别处再写一份字段映射。

════════ 准入铁律（不可绕过）════════
每个接进指标库的数值字段，**必须先拿同一期的官方原文比对，数字对得上才准入**。
`verify` 三态：
  ok          —— 已与官方原文逐项比对一致，可进概览 KPI
  unverified  —— 没比对过，UI 标灰，**不进概览 KPI**
  rejected    —— 比对过但对不上（或口径未确认），剔除，只在「数据源」页留档

口径含义（value_kind）：
  level  —— value 是绝对量，yoy 是它的同比增速（GDP、社零）
  rate   —— value 本身就是同比率（CPI、PPI、规上工业增加值）
  index  —— value 是扩散指数（PMI）
  level_yoy —— value 是绝对量，yoy 是它的**同比增速**（GDP、社零）

数据源（source）：
  eastmoney —— 取自东方财富数据中心，字段映射看 report_name + value_field
  worldbank —— 取自世界银行公开 API，report_name 存世行指标码，value_field 固定 'value'
"""
from __future__ import annotations

# 官方核对入口：只作为**外链**给用户人工审查用。
# ⚠️ 运行时代码**绝不请求**这些域名（A1 验收：日志/抓包里没有任何 .gov.cn 请求）。
STATS_RELEASE = "https://www.stats.gov.cn/sj/zxfb/"          # 国家统计局 · 数据发布
STATS_MONTHLY = "https://data.stats.gov.cn/easyquery.htm?cn=A01"   # 月度数据查询
STATS_QUARTER = "https://data.stats.gov.cn/easyquery.htm?cn=B01"   # 季度数据查询
STATS_ANNUAL = "https://data.stats.gov.cn/easyquery.htm?cn=C01"    # 年度数据查询
STATS_COMMON = "https://data.stats.gov.cn/easyquery.htm?cn=hgnd"   # 国民经济核算 / 人口等

# ── 准入指标 ────────────────────────────────────────────────────────────────
METRICS: list[dict] = [
    {
        "code": "gdp",
        "name": "国内生产总值 GDP",
        "unit": "亿元",
        "freq": "quarter",
        "report_name": "RPT_ECONOMY_GDP",
        "value_field": "DOMESTICL_PRODUCT_BASE",
        "value_label": "累计值",
        "value_kind": "level",
        "yoy_field": "SUM_SAME",
        "yoy_label": "同比",
        "value2_field": None,
        "value2_label": None,
        "verify": "ok",
        "verify_note": "已与 2026 前三季度官方原文比对一致：第三方 1071071.2 亿元 / 4.6%，官方 1071071 亿元 / 4.6%",
        "org_note": "原始口径：国家统计局",
        "official_url": STATS_QUARTER,
        "sort": 10,
    },
    {
        "code": "cpi",
        "name": "居民消费价格指数 CPI",
        "unit": "%",
        "freq": "month",
        "report_name": "RPT_ECONOMY_CPI",
        "value_field": "NATIONAL_SAME",
        "value_label": "同比",
        "value_kind": "rate",
        "yoy_field": None,
        "yoy_label": None,
        "value2_field": None,
        "value2_label": None,
        "verify": "ok",
        "verify_note": "已与 2026-09 官方原文比对一致：第三方 0.9%，官方「居民消费价格同比上涨0.9%」",
        "org_note": "原始口径：国家统计局",
        "official_url": STATS_MONTHLY,
        "sort": 20,
    },
    {
        "code": "ppi",
        "name": "工业生产者出厂价格指数 PPI",
        "unit": "%",
        "freq": "month",
        "report_name": "RPT_ECONOMY_PPI",
        "value_field": "BASE_SAME",
        "value_label": "同比",
        "value_kind": "rate",
        "yoy_field": None,
        "yoy_label": None,
        "value2_field": None,
        "value2_label": None,
        "verify": "ok",
        "verify_note": "已与 2026-09 官方原文比对一致：第三方 5.0%，官方「工业生产者出厂价格同比上涨5.0%」",
        "org_note": "原始口径：国家统计局",
        "official_url": STATS_MONTHLY,
        "sort": 30,
    },
    {
        "code": "indus",
        "name": "规模以上工业增加值",
        "unit": "%",
        "freq": "month",
        "report_name": "RPT_ECONOMY_INDUS_GROW",
        "value_field": "BASE_SAME",
        "value_label": "当月同比",
        "value_kind": "rate",
        "yoy_field": "BASE_ACCUMULATE",
        "yoy_label": "累计同比",
        "value2_field": None,
        "value2_label": None,
        "verify": "ok",
        "verify_note": "已与 2026-09 官方原文比对一致：第三方当月同比 5.5%，官方「规模以上工业增加值增长5.5%」",
        "org_note": "原始口径：国家统计局",
        "official_url": STATS_MONTHLY,
        "sort": 40,
    },
    {
        "code": "retail",
        "name": "社会消费品零售总额",
        "unit": "亿元",
        "freq": "month",
        "report_name": "RPT_ECONOMY_TOTAL_RETAIL",
        "value_field": "RETAIL_TOTAL",
        "value_label": "当月总额",
        "value_kind": "level",
        "yoy_field": "RETAIL_ACCUMULATE_SAME",
        "yoy_label": "累计同比",
        "value2_field": None,
        "value2_label": None,
        "verify": "ok",
        "verify_note": "已与 2026-09 官方原文比对一致：第三方累计同比 1.1%，官方「社会消费品零售总额增长1.1%」",
        "org_note": "原始口径：国家统计局",
        "official_url": STATS_MONTHLY,
        "sort": 50,
    },
    {
        "code": "pmi",
        "name": "制造业采购经理指数 PMI",
        "unit": "",
        "freq": "month",
        "report_name": "RPT_ECONOMY_PMI",
        "value_field": "MAKE_INDEX",
        "value_label": "制造业",
        "value_kind": "index",
        "yoy_field": None,
        "yoy_label": None,
        "value2_field": "NMAKE_INDEX",
        "value2_label": "非制造业",
        "verify": "unverified",
        "verify_note": "未与官方原文交叉验证，仅供参考（第三方 2026-09 制造业 50.1 / 非制造业 50.2）",
        "org_note": "原始口径：国家统计局",
        "official_url": STATS_MONTHLY,
        "sort": 60,
    },
]

# ── 人口组（世界银行 API） ───────────────────────────────────────────────
# 为什么这组不走东财：东财宏观栏目 196 个指标全枚举过，中国的人口/城镇调查失业率
# 它根本没有（页面上的「失业率」全是外国的 foreign_* 系列）。
#
# ⚠️ 世行口径提醒（踩过的坑）：
#   SP.POP.TOTL / SP.POP.GROW 的元数据原文写着 "The values shown are midyear
#   estimates" —— 是**年中人口估计**，不是官方「年末常住人口」。
#   2024 年：世行 140897 万（年中） vs 官方年末 140828 万，对不上 → 这两条
#   已在 REJECTED 里留档，不混用。
#   出生率/死亡率是年度平均率，世行值与官方《统计公报》逐年一致 → 保留。
WORLD_BANK_METRICS: list[dict] = [
    {
        "code": "birth_rate",
        "name": "出生率",
        "unit": "‰",
        "freq": "year",
        "source": "worldbank",
        "report_name": "SP.DYN.CBRT.IN",
        "value_field": "value",
        "value_label": "粗出生率",
        "value_kind": "rate",
        "yoy_field": None,
        "yoy_label": None,
        "value2_field": None,
        "value2_label": None,
        "value_scale": 1,
        "verify": "ok",
        "verify_note": "已与官方逐年程序比对一致（世行值 vs 官方机器接口「人口出生率」，2017~2024 逐年差 0）："
                       "2019 年 10.41‰、2020 年 8.52‰、2021 年 7.52‰、2022 年 6.77‰、"
                       "2023 年 6.39‰、2024 年 6.77‰",
        "org_note": "原始口径：国家统计局（世界银行 WDI 收录）",
        "official_url": STATS_ANNUAL,
        "sort": 72,
    },
    {
        "code": "death_rate",
        "name": "死亡率",
        "unit": "‰",
        "freq": "year",
        "source": "worldbank",
        "report_name": "SP.DYN.CDRT.IN",
        "value_field": "value",
        "value_label": "粗死亡率",
        "value_kind": "rate",
        "yoy_field": None,
        "yoy_label": None,
        "value2_field": None,
        "value2_label": None,
        "value_scale": 1,
        "verify": "ok",
        "verify_note": "已与官方逐年程序比对一致（世行值 vs 官方机器接口「人口死亡率」，2017~2024 逐年差 0）："
                       "2019 年 7.09‰、2020 年 7.07‰、2021 年 7.18‰、2022 年 7.37‰、"
                       "2023 年 7.87‰、2024 年 7.76‰",
        "org_note": "原始口径：国家统计局（世界银行 WDI 收录）",
        "official_url": STATS_ANNUAL,
        "sort": 73,
    },
    {
        "code": "unemployment_ilo",
        "name": "失业率（ILO 模型估算）",
        "unit": "%",
        "freq": "year",
        "source": "worldbank",
        "report_name": "SL.UEM.TOTL.ZS",
        "value_field": "value",
        "value_label": "占劳动力比重",
        "value_kind": "rate",
        "yoy_field": None,
        "yoy_label": None,
        "value2_field": None,
        "value2_label": None,
        "value_scale": 1,
        # ⚠️ 口径不同：中国官方的「城镇调查失业率」是月度值（见 unemployment_cn），
        #    世行这个是 ILO 的**模型估算**且为年度值，与官方值对不上
        #    （2023 年官方 5.2% vs 世行 4.67%）。所以只作参考，不进概览 KPI。
        "verify": "unverified",
        "verify_note": "⚠ 国际劳工组织（ILO）模型估算口径，不等于中国官方「城镇调查失业率」"
                       "（2023 年官方月度 5.0~5.6% vs 本值 4.67%），且为年度值。仅作国际口径参考",
        "org_note": "原始口径：国际劳工组织 ILOSTAT 模型估算",
        "official_url": "https://ilostat.ilo.org/data/bulk/",
        "sort": 79,
    },
]

# ── 人口组（国家统计局官方机器接口，经 AKShare） ────────────────────────────
# 为什么走官方机器接口：
#   · 东财没有中国人口；世行那个是**年中估计**，口径对不上官方年末常住人口；
#   · 官方机器接口（AKShare → data.stats.gov.cn 的 JSON 数据流接口）给的是
#     官方年末口径原值，正是文档 §1.1 要求的「官方原文」本身。
#   ⚠️ 这**不是**我们爬官网：数值由 AKShare 调官方机器接口取得，我们不请求任何
#      官网网页（common.py 的出网白名单仍然挡着 stats.gov.cn / cctv.com）。
STATS_GOV_METRICS: list[dict] = [
    {
        "code": "population",
        "name": "年末总人口",
        "unit": "万人",
        "freq": "year",
        "source": "statsgov",
        "report_name": "年度数据 › 人口 › 年末总人口",
        "value_field": "年末总人口",
        "value_label": "年末常住人口",
        "value_kind": "level",
        "yoy_field": "较上年增减",
        "yoy_label": "较上年增减",
        "yoy_kind": "delta",             # 增减是绝对量（万人），不是百分比
        "value2_field": None,
        "value2_label": None,
        "value_scale": 1,               # 官方年度数据本身就是「万人」
        "verify": "ok",
        "verify_note": "取自官方机器接口的年度「年末总人口」原值，与官方《统计公报》逐年比对一致："
                       "2021 年末 141260 万人、2022 年末 141175 万人、2023 年末 140967 万人、"
                       "2024 年末 140828 万人、2025 年末 140489 万人；"
                       "「较上年增减」与官方「比上年末减少 208 万人」等表述一致",
        "org_note": "原始口径：国家统计局（官方机器接口取值）",
        "official_url": STATS_ANNUAL,
        "sort": 70,
    },
    {
        "code": "pop_growth",
        "name": "人口增长率",
        "unit": "%",
        "freq": "year",
        "source": "statsgov",
        "report_name": "年度数据 › 人口 › 年末总人口（按年末人口计算）",
        "value_field": "较上年增减 ÷ 上年末人口",
        "value_label": "较上年末",
        "value_kind": "rate",
        "yoy_field": None,
        "yoy_label": None,
        "value2_field": None,
        "value2_label": None,
        "value_scale": 1,
        "verify": "ok",
        "verify_note": "由官方年末总人口逐年相除得到，与官方公布口径一致："
                       "2023 年 -0.15%（较上年末减少 208 万人）、2024 年 -0.10%（减少 139 万人）、"
                       "2025 年 -0.24%（减少 339 万人）",
        "org_note": "原始口径：国家统计局（由官方年末人口序列计算）",
        "official_url": STATS_ANNUAL,
        "sort": 71,
    },
    {
        "code": "urban_rate",
        "name": "城镇化率",
        "unit": "%",
        "freq": "year",
        "source": "statsgov",
        "report_name": "年度数据 › 人口 › 总人口（城镇人口 ÷ 年末总人口）",
        "value_field": "城镇人口 ÷ 年末总人口",
        "value_label": "常住人口城镇化率",
        "value_kind": "rate",
        "yoy_field": None,
        "yoy_label": None,
        "value2_field": None,
        "value2_label": None,
        "value_scale": 1,
        "verify": "ok",
        "verify_note": "由官方「城镇人口 ÷ 年末总人口」算得，与官方公布口径一致："
                       "2024 年 67.00%（官方「常住人口城镇化率 67.00%」）、2025 年 67.89%",
        "org_note": "原始口径：国家统计局（由官方年末人口序列计算）",
        "official_url": STATS_ANNUAL,
        "sort": 75,
    },
    {
        "code": "unemployment_cn",
        "name": "城镇调查失业率",
        "unit": "%",
        "freq": "month",
        "source": "statsgov",
        "report_name": "月度数据 › 城镇调查失业率",
        "value_field": "城镇调查失业率",
        "value_label": "城镇调查失业率",
        "value_kind": "rate",
        "yoy_field": None,
        "yoy_label": None,
        "value2_field": None,
        "value2_label": None,
        "value_scale": 1,
        "verify": "ok",
        "verify_note": "取自官方机器接口的月度「城镇调查失业率」原值，与官方月度发布数值一致"
                       "（如 2026-09 为 5.2%）",
        "org_note": "原始口径：国家统计局（官方机器接口取值）",
        "official_url": STATS_MONTHLY,
        "sort": 78,
    },
    {
        "code": "grad_enroll",
        "name": "研究生招生数",
        "unit": "万人",
        "freq": "year",
        "source": "statsgov",
        "report_name": "年度数据 › 教育 › 研究生和留学生数 › 研究生招生数",
        "value_field": "研究生招生数",
        "value_label": "招生数",
        "value_kind": "level",
        "yoy_field": None,
        "yoy_label": None,
        "value2_field": None,
        "value2_label": None,
        "value_scale": 1,
        "verify": "ok",
        "verify_note": "已与官方公布值程序比对一致：2025 年 143.85 万人（其中博士 20.16 万、"
                       "硕士 123.68 万），2023 年 130.17 万人。"
                       "⚠ 这是**招生数**，不是「考研报名人数」——后者是当年报名参加初试的人数",
        "org_note": "原始口径：教育部（经官方机器接口取值）",
        "official_url": STATS_ANNUAL,
        "sort": 80,
    },
    {
        "code": "house_sale_area",
        "name": "新建商品房销售面积",
        "unit": "万平方米",
        "freq": "month",
        "source": "statsgov",
        "report_name": "月度数据 › 房地产 › 新建商品房销售面积",
        "value_field": "新建商品房销售面积_累计值",
        "value_label": "累计值",
        "value_kind": "level",
        "yoy_field": "新建商品房销售面积累计增长",
        "yoy_label": "累计同比",
        "value2_field": None,
        "value2_label": None,
        "value_scale": 1,
        "verify": "ok",
        "verify_note": "取自官方机器接口的月度「新建商品房销售面积」原值（累计值 + 累计增长 %）。"
                       "⚠ 口径为全国·**新房**·房地产开发企业口径，不含二手房",
        "org_note": "原始口径：国家统计局（官方机器接口取值）",
        "official_url": STATS_MONTHLY,
        "sort": 81,
    },
]

# ── 官方公布数（公告类，经第三方新闻聚合接口抽取） ──────────────────────────
# 这类数官方一年只公布一次、只以公告形式发布，没有任何时序接口。
# 取值路径：第三方新闻聚合接口（东财全网搜索）→ 官方通稿转载 → 严格规则抽取。
# 规则见 fetch_announce.py：≥2 家媒体一致 + 口径关键词 + 排除预测词 + 同年冲突整年丢弃。
# verify 统一标 unverified —— 值来自媒体转载的官方通稿，应用不请求官网，
# 没有直接比对官方原文的机会；页面给官方核对入口供人工确认。
ANNOUNCE_METRICS: list[dict] = [
    {
        "code": "postgrad_apply",
        "name": "考研报名人数",
        "unit": "万人",
        "freq": "year",
        "source": "announce",
        "report_name": "官方公布数 · 全国硕士研究生招生考试报名人数",
        "value_field": "报名人数",
        "value_label": "报名人数",
        "value_kind": "level",
        "yoy_field": None,
        "yoy_label": None,
        "value2_field": None,
        "value2_label": None,
        "value_scale": 1,
        "verify": "unverified",
        "verify_note": "⚠ 官方公布数，经**第三方新闻聚合接口**抽取（≥2 家媒体且 ≥2 种表述一致 + "
                       "口径关键词就近归属 + 排除约数/增量/预测词 + 同年数值冲突整年丢弃 + "
                       "同稿通发只算一次）。应用不请求官网，因此未直接比对官方原文，"
                       "标未验证；数值以官方公告为准，核对入口见下方。"
                       "⚠ 年度标签是**录取年度**（「2026 年考研」= 2025 年 12 月考试那一届）",
        "org_note": "原始口径：教育部（研招网）公布，本应用取自媒体转载通稿",
        "official_url": "https://yz.chsi.com.cn/kyzx/",
        "sort": 82,
    },
    {
        "code": "civil_apply",
        "name": "国考通过资格审查人数",
        "unit": "万人",
        "freq": "year",
        "source": "announce",
        "report_name": "官方公布数 · 国家公务员考试资格审查通过人数",
        "value_field": "资格审查通过人数",
        "value_label": "通过资格审查人数",
        "value_kind": "level",
        "yoy_field": None,
        "yoy_label": None,
        "value2_field": None,
        "value2_label": None,
        "value_scale": 1,
        "verify": "unverified",
        "verify_note": "⚠ 官方公布数，经**第三方新闻聚合接口**抽取（≥2 家媒体且 ≥2 种表述一致 + "
                       "口径关键词就近归属 + 排除约数/增量/预测词 + 「参考人数」等其它口径剔除 + "
                       "同年数值冲突整年丢弃 + 同稿通发只算一次）。"
                       "应用不请求官网，未直接比对官方原文，标未验证。"
                       "⚠ 年度标签是**考试年度**（如「2026 年度国考」在 2025 年 10 月公告）",
        "org_note": "原始口径：国家公务员局公布，本应用取自媒体转载通稿",
        "official_url": "http://www.scs.gov.cn/",
        "sort": 83,
    },
]

# ── 二手房维度（东财 70 城，统计局源数据） ─────────────────────────────────
HOUSE_METRICS: list[dict] = [
    {
        "code": "house_second_price",
        "name": "二手住宅价格指数·同比（北京）",
        "unit": "%",
        "freq": "month",
        "source": "eastmoney",
        "report_name": "RPT_ECONOMY_HOUSE_PRICE",
        "value_field": "SECOND_HOUSE_SAME",
        "value_label": "二手住宅价格指数同比",
        "value_kind": "rate",
        "yoy_field": None,
        "yoy_label": None,
        "value2_field": None,
        "value2_label": None,
        "value_scale": 1,
        "verify": "unverified",
        "verify_note": "⚠ 统计局「70 个大中城市商品住宅销售价格变动情况」的第三方转述（东财）。"
                       "原始值是**指数**（上年同月=100），本指标已换算为同比百分比"
                       "（如 97.5 → -2.5%）。官方原文未直接核对（应用不请求官网），标未验证。"
                       "⚠ 是**价格**不是**成交量**；按城市分列，此处取北京",
        "org_note": "原始口径：国家统计局（经东方财富转述）",
        "official_url": "https://data.stats.gov.cn/",
        "sort": 84,
    },
]

# ── 已剔除的候选口径（比对不通过或字段语义未确认，保留记录以备复查）────────
REJECTED: list[dict] = [
    {
        "code": "asset_invest",
        "name": "固定资产投资",
        "report_name": "RPT_ECONOMY_ASSET_INVEST",
        "verify": "rejected",
        "verify_note": "BASE_SAME 为 -9.69%，与固定资产投资口径明显不符，字段语义未确认，剔除",
        "org_note": "原始口径：国家统计局",
        "official_url": STATS_MONTHLY,
        "sort": 90,
    },
    {
        "code": "income",
        "name": "居民人均可支配收入",
        "report_name": "RPT_ECONOMY_INCOME",
        "verify": "rejected",
        "verify_note": "第三方给 172292 / 5.1%，官方 34230 元 / 5.3%，对不上 —— 该报表不是这个口径，剔除",
        "org_note": "原始口径：国家统计局",
        "official_url": STATS_MONTHLY,
        "sort": 91,
    },
    {
        "code": "urban_rate_wb",
        "name": "城镇化率（世行口径）",
        "report_name": "SP.URB.TOTL.IN.ZS",
        "verify": "rejected",
        "verify_note": "世行口径（城市人口/总人口，联合国国家定义并平滑）与官方「常住人口城镇化率」"
                       "对不上：2024 年世行 65.89% vs 官方 67.00%。口径不一致，剔除；"
                       "本应用的城镇化率按官方「城镇人口 ÷ 年末总人口」计算",
        "org_note": "原始口径：联合国人居署 / 国家统计局",
        "official_url": STATS_ANNUAL,
        "sort": 92,
    },
    {
        "code": "population_midyear",
        "name": "人口（年中估计）",
        "report_name": "SP.POP.TOTL",
        "verify": "rejected",
        "verify_note": "世行元数据原文写着「The values shown are midyear estimates」—— 是年中人口估计，"
                       "不是官方「年末常住人口」：2024 年世行 140897 万 vs 官方年末 140828 万，对不上。"
                       "口径不一致，剔除；本应用的人口走官方年末口径",
        "org_note": "原始口径：联合国人口司 WPP（年中估计）",
        "official_url": STATS_ANNUAL,
        "sort": 94,
    },
    {
        "code": "pop_growth_midyear",
        "name": "人口增长率（年中口径）",
        "report_name": "SP.POP.GROW",
        "verify": "rejected",
        "verify_note": "跟 SP.POP.TOTL 一样是年中口径：2024 年 -0.12%，官方年末口径为 -0.10%"
                       "（较上年末减少 139 万人）。口径不一致，剔除",
        "org_note": "原始口径：联合国人口司 WPP（年中估计）",
        "official_url": STATS_ANNUAL,
        "sort": 95,
    },
    {
        "code": "second_hand_deal",
        "name": "二手房成交量",
        "report_name": "—",
        "verify": "rejected",
        "verify_note": "没有合规的机器接口：官方机器接口只发布**新建**商品房销售面积（无二手房成交量）；"
                       "二手房网签成交量只在住建部与各城市住建部门的公告/网页上公布，"
                       "而本应用不请求官网网页。可用替代：①「新建商品房销售面积」（新房成交量，官方机器接口）"
                       "②「二手住宅价格指数·同比」（二手房维度，但是价格不是量）",
        "org_note": "原始口径：住建部门网签数据",
        "official_url": "https://www.mohurd.gov.cn/",
        "sort": 96,
    },
]

METRICS = METRICS + WORLD_BANK_METRICS + STATS_GOV_METRICS + ANNOUNCE_METRICS + HOUSE_METRICS

# 补默认值：source 决定取数走哪个抓取器，value_scale 只影响展示（库里存原始值）
for _m in METRICS:
    _m.setdefault("source", "eastmoney")
    _m.setdefault("value_scale", 1)
    # yoy_kind：rate = 同比是百分比；delta = 同比是绝对增减（用指标自身单位）
    _m.setdefault("yoy_kind", "rate")

BY_CODE: dict[str, dict] = {m["code"]: m for m in METRICS}
BY_CODE.update({m["code"]: m for m in REJECTED})

# 概览 KPI 只数「已准入」的指标
VERIFIED_CODES: list[str] = [m["code"] for m in METRICS if m["verify"] == "ok"]


def is_admitted(code: str) -> bool:
    """能否进指标库/概览 KPI：只有 verify='ok' 算数。"""
    m = BY_CODE.get(code)
    return bool(m and m.get("verify") == "ok")
