# -*- coding: utf-8 -*-
"""events · 国家统计局官方机器接口取数（**经 AKShare**）。

════════ 口径与合规说明（这一段别删）════════
本应用**不自己爬官网网页**。国家统计局的数值只通过 AKShare 调它的
**官方机器接口**取得 —— 那是 JSON 数据流接口（`data.stats.gov.cn` 的
`/dg/website/publicrelease/web/external/stream/esData`），不是抓 HTML 页面。
用户已明确认可这条路径：「调用 AKShare 是可以的，不要直接抓官网」。

对比：
  ✗ 我们自己请求 stats.gov.cn 的网页并解析 HTML —— 风险高、脆、算「爬官网」
  ✓ AKShare → 官方机器接口 → 结构化 JSON —— 取数，不爬页面

依赖：**AKShare 是可选依赖**。没装时这几条指标只显示「需安装 akshare」，
不伪造数值，也不影响其余指标（世界银行 / 东方财富那几条照常工作）。
"""
from __future__ import annotations

import re
from typing import Any

# 官方数据目录路径（AKShare 的全国数据通用接口）
NBS_POP_PATH = "人口 > 总人口"
NBS_VITAL_PATH = "人口 > 人口出生率、死亡率和自然增长率"
NBS_HOUSE_PATH = "房地产 > 新建商品房销售面积"        # 月度数据
NBS_GRAD_PATH = "教育 > 研究生和留学生数"           # 年度数据

_YEAR_RE = re.compile(r"(19|20)\d{2}")
# ⚠ 年份整体要捕获：写成 (19|20) 会只拿到「20」两位，期次键会变成 '20-07'
_MONTH_RE = re.compile(r"((?:19|20)\d{2})\s*年\s*(\d{1,2})\s*月")


class AkshareMissing(Exception):
    """AKShare 没装（或装不上）——不是上游故障，是环境缺件。"""


def available() -> bool:
    """AKShare 在不在。"""
    try:
        import akshare  # noqa: F401
        return True
    except Exception:                                   # noqa: BLE001
        return False


def _ak():
    try:
        import akshare
    except Exception as e:                              # noqa: BLE001
        raise AkshareMissing(
            f"未安装 AKShare（{type(e).__name__}）：pip install akshare") from None
    return akshare


def _nbs_data(kind: str, path: str, period: str = "LAST20"):
    """官方数据（AKShare 全国数据通用接口）→ DataFrame。"""
    ak = _ak()
    return ak.macro_china_nbs_nation(kind=kind, path=path, period=period)


def _nbs_annual(path: str, period: str = "LAST20"):
    """官方年度数据 → DataFrame（行=指标名，列='2024年' 这种年份）。"""
    return _nbs_data("年度数据", path, period)


def _row_by_keyword(df, keyword: str) -> dict[str, float]:
    """从 DataFrame 里挑出指标名含 keyword 的那一行 → {期次: 数值}。"""
    if df is None or getattr(df, "empty", True):
        return {}
    names = [str(i) for i in df.index]
    hit = next((n for n in names if keyword in n), None)
    if hit is None:
        raise ValueError(f"官方数据里没有「{keyword}」，实际指标：{names[:12]}")
    row = df.loc[hit]
    out: dict[str, float] = {}
    for col in df.columns:
        key = _period_key(str(col))
        if not key:
            continue
        try:
            val = float(row[col])
        except (TypeError, ValueError):
            continue
        out[key] = val
    return dict(sorted(out.items()))


def _period_key(col: str) -> str | None:
    """列名 → 期次键：'2026年9月' → '2026-09'；'2025年' → '2025'。"""
    m = _MONTH_RE.search(col)
    if m:
        return f"{m.group(1)}-{int(m.group(2)):02d}"
    m = _YEAR_RE.search(col)
    if m:
        return m.group(0)
    return None


def _period_text(col: str) -> str:
    return col.strip()


def _to_points(series: dict[str, float], unit: str, period_text: str) -> list[dict[str, Any]]:
    """{期次: 数值} → 指标库的数据点。

    模板可用 {year} / {month} / {period}；月度期次键形如 '2026-09'。
    """
    points: list[dict[str, Any]] = []
    for period, val in sorted(series.items()):
        year = period[:4]
        month = int(period[5:7]) if len(period) == 7 else 0
        points.append({
            "period": period,
            "period_text": period_text.format(year=year, month=month, period=period),
            "value": val,
            "value2": None,
            "yoy": None,
            "report_date": _report_date(period),
        })
    return points


def _report_date(period: str) -> str:
    if len(period) == 7:                       # '2026-09' → 该月末
        y, m = period.split("-")
        last = [31, 29 if (int(y) % 4 == 0 and int(y) % 100 != 0) or int(y) % 400 == 0
                else 28, 31, 30, 31, 30, 31, 31, 30, 31, 30, 31][int(m) - 1]
        return f"{y}-{m}-{last}"
    return f"{period}-12-31"


# ══════════════════════════════════════════════════════════════════════════
# 城镇调查失业率（月度）
# ══════════════════════════════════════════════════════════════════════════
def fetch_urban_unemployment() -> list[dict[str, Any]]:
    """国家统计局月度「城镇调查失业率」→ [{period, period_text, value, report_date}]。

    AKShare 返回 DataFrame：date='202601' / item='城镇调查失业率' / value='5.2'。
    取不到的行直接丢掉 —— 不拿 0 占位。
    """
    ak = _ak()
    df = ak.macro_china_urban_unemployment()
    points: list[dict[str, Any]] = []
    for row in df.to_dict("records"):
        name = str(row.get("item") or "")
        if "城镇调查失业率" not in name:
            continue
        raw_date = str(row.get("date") or "").strip()
        if len(raw_date) != 6 or not raw_date.isdigit():
            continue
        try:
            val = float(row.get("value"))
        except (TypeError, ValueError):
            continue
        year, month = raw_date[:4], raw_date[4:]
        points.append({
            "period": f"{year}-{month}",
            "period_text": f"{year}年{month}月份",
            "value": val,
            "value2": None,
            "yoy": None,
            "report_date": f"{year}-{month}-01",
        })
    points.sort(key=lambda p: p["period"])
    return points


# ══════════════════════════════════════════════════════════════════════════
# 年末人口（年度）
# ══════════════════════════════════════════════════════════════════════════
def _fill_delta(points: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """把「较上年增减」填进 yoy 字段（万人）。

    由官方年末人口序列相减得到，与官方公报表述一致（2024 年 −139 万人）。
    第一年没有上年，置 None。
    """
    for i in range(1, len(points)):
        points[i]["yoy"] = round(points[i]["value"] - points[i - 1]["value"], 2)
    return points


def fetch_population_annual() -> dict[str, list[dict[str, Any]]]:
    """官方年度「人口 > 总人口」→ {'total': [...], 'urban': [...]}。

    total = 年末总人口（万人，官方年末口径，yoy = 较上年增减/万人）
    urban = 城镇人口（万人，用于算官方口径的城镇化率）
    """
    df = _nbs_annual(NBS_POP_PATH)
    total = _fill_delta(_to_points(_row_by_keyword(df, "年末总人口"), "万人", "{year}年末"))
    urban = _to_points(_row_by_keyword(df, "城镇人口"), "万人", "{year}年末")
    return {"total": total, "urban": urban}


def fetch_vital_rates() -> dict[str, list[dict[str, Any]]]:
    """官方年度「人口出生率、死亡率和自然增长率」→ {'birth_rate': [...], 'death_rate': [...]}。

    只用来**交叉核对**世界银行那组出生率/死亡率（核对完不入库），
    这样「第三方值 == 官方值」这件事是程序比出来的，不是人肉记忆。
    """
    df = _nbs_annual(NBS_VITAL_PATH)
    return {
        "birth_rate": _to_points(_row_by_keyword(df, "人口出生率"), "‰", "{year}年"),
        "death_rate": _to_points(_row_by_keyword(df, "人口死亡率"), "‰", "{year}年"),
    }


# ══════════════════════════════════════════════════════════════════════════
# 由官方序列推导的两条（口径与官方一致，逐项比对过）
# ══════════════════════════════════════════════════════════════════════════
def derive_growth(points: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """由年末人口序列算出「人口增长率（%）」。

    = (本年末 − 上年末) ÷ 上年末 × 100，与官方公布的年末人口降幅一致
    （2024 年：140828 − 140967 = −139 万人 → −0.10%）。
    第一年算不出（上一年没有），不出点 —— 不拿 0 占位。
    """
    out: list[dict[str, Any]] = []
    for i in range(1, len(points)):
        prev, cur = points[i - 1]["value"], points[i]["value"]
        if not prev:
            continue
        out.append({
            "period": points[i]["period"],
            "period_text": points[i]["period_text"].replace("年末", "年"),
            "value": round((cur - prev) / prev * 100, 4),
            "value2": None,
            "yoy": None,
            "report_date": points[i]["report_date"],
        })
    return out


def derive_urban_rate(total: list[dict[str, Any]],
                      urban: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """官方口径「常住人口城镇化率」= 城镇人口 ÷ 年末总人口。

    世行的 SP.URB.TOTL.IN.ZS（65.89%）用的是联合国国家定义 + 平滑，
    和官方口径（67.00%）对不上，所以本条只按官方序列自己算。
    """
    urban_map = {p["period"]: p["value"] for p in urban}
    out: list[dict[str, Any]] = []
    for p in total:
        u = urban_map.get(p["period"])
        if u is None or not p["value"]:
            continue
        out.append({
            "period": p["period"],
            "period_text": p["period_text"].replace("年末", "年"),
            "value": round(u / p["value"] * 100, 2),
            "value2": None,
            "yoy": None,
            "report_date": p["report_date"],
        })
    return out


# ══════════════════════════════════════════════════════════════════════════
# 房地产：新建商品房销售面积（月度累计，全国）
# ══════════════════════════════════════════════════════════════════════════
def fetch_house_sale_area() -> list[dict[str, Any]]:
    """官方月度「新建商品房销售面积」→ [{period, period_text, value, yoy}]。

    value = 累计值（万平方米，1-9 月累计那种）
    yoy   = 累计增长（%）
    口径：全国·**新房**（不含二手房）· 房地产开发企业口径。
    """
    df = _nbs_data("月度数据", NBS_HOUSE_PATH, period="LAST24")
    value_series = _row_by_keyword(df, "销售面积_累计值")
    yoy_series = _row_by_keyword(df, "销售面积累计增长")
    points = _to_points(value_series, "万平方米", "{year}年{month}月")
    for p in points:
        p["yoy"] = yoy_series.get(p["period"])
    return points


# ══════════════════════════════════════════════════════════════════════════
# 教育：研究生招生数（年度，全国）
# ══════════════════════════════════════════════════════════════════════════
def fetch_grad_enrollment() -> list[dict[str, Any]]:
    """官方年度「研究生招生数」→ [{period, period_text, value}]（万人）。

    ⚠️ 口径提醒：这是**招生数**（当年录取的研究生，含博士/硕士/非全日制），
       **不是**「考研报名人数」（当年报名参加初试的人数）—— 两者差一个量级。
    """
    df = _nbs_annual(NBS_GRAD_PATH, period="LAST20")
    series = _row_by_keyword(df, "研究生招生数")
    return _to_points(series, "万人", "{year}年")


# ══════════════════════════════════════════════════════════════════════════
# 统一入口（server.py 按 code 调用）
# ══════════════════════════════════════════════════════════════════════════
def fetch_metric(code: str) -> list[dict[str, Any]]:
    """按指标 code 取序列（与 fetch_eastmoney.fetch_metric 同签名）。"""
    if code == "unemployment_cn":
        return fetch_urban_unemployment()
    if code == "population":
        return fetch_population_annual()["total"]
    if code == "house_sale_area":
        return fetch_house_sale_area()
    if code == "grad_enroll":
        return fetch_grad_enrollment()
    raise KeyError(f"AKShare 没有指标 {code}")
