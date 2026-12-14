# -*- coding: utf-8 -*-
"""events · 东方财富数据中心抓取（宏观指标 + 发布日历）。

数据源：datacenter-web.eastmoney.com（第三方接口），**不请求任何 .gov.cn**。

字段映射全部在 metrics.py，这里只管取数与形态转换。
"""
from __future__ import annotations

import datetime as dt
import json
import re
import urllib.parse
from typing import Any

from common import fetch_text
from metrics import METRICS

API = "https://datacenter-web.eastmoney.com/api/data/v1/get"
CITY_CN = "中国"

_RE_Q_CUM = re.compile(r"(\d{4})\s*年第\s*(\d)\s*-\s*(\d)\s*季度")
_RE_Q_ONE = re.compile(r"(\d{4})\s*年第\s*(\d)\s*季度")
_RE_YM = re.compile(r"(\d{4})\s*年\s*(\d{1,2})\s*月份?")
_RE_Y = re.compile(r"^(\d{4})\s*年$")


def _q(s: str) -> str:
    return urllib.parse.quote(s, safe="")


# 东财 filter 里要原样出现的记号（必须自己编码，不能交给 urlencode —— 它会把 % 再编码成 %25）
DQ = "%22"      # 双引号
SQ = "%27"      # 单引号
GE = "%3E%3D"   # >=
LE = "%3C%3D"   # <=


def _api_url(report_name: str, *, sort_col: str = "REPORT_DATE", sort_type: int = -1,
             page_size: int = 120, filt: str | None = None) -> str:
    """拼接口 URL。

    ⚠️ filter 必须**已经编码好**再拼进来：用 urlencode 会把已有的 %22 转成 %2522，
    接口直接报「filter字段中参数格式错误」。
    """
    url = (f"{API}?reportName={report_name}&columns=ALL&pageNumber=1"
           f"&pageSize={page_size}&sortColumns={sort_col}&sortTypes={sort_type}")
    if filt:
        url += f"&filter={filt}"
    return url


def _get_json(url: str, timeout: float = 25.0) -> dict[str, Any]:
    text, _info = fetch_text(url, timeout=timeout)
    try:
        data = json.loads(text)
    except ValueError as e:
        raise ValueError(f"响应不是合法 JSON: {e}") from None
    if not data.get("success"):
        raise ValueError(f"接口返回失败: {data.get('message') or '未知错误'}")
    return data


def derive_period(time_text: str, report_date: str, freq: str) -> str | None:
    """第三方原文期次 → 归一化期次键。

    '2026年第1-3季度' → '2026Q3'    '2026年09月份' → '2026-09'
    解析不出来就用 REPORT_DATE 兜底；再不行返回 None（不写行）。
    """
    t = (time_text or "").strip()
    m = _RE_Q_CUM.search(t)
    if m:
        return f"{m.group(1)}Q{int(m.group(3))}"
    m = _RE_Q_ONE.search(t)
    if m:
        return f"{m.group(1)}Q{int(m.group(2))}"
    m = _RE_YM.search(t)
    if m:
        return f"{m.group(1)}-{int(m.group(2)):02d}"
    m = _RE_Y.match(t)
    if m:
        return f"{m.group(1)}Y"
    if report_date:
        ym = report_date[:7]
        if len(ym) == 7:
            if freq == "quarter":
                month = int(ym[5:7])
                return f"{ym[:4]}Q{(month - 1) // 3 + 1}"
            return ym
    return None


def _num(row: dict[str, Any], field: str | None) -> float | None:
    """取数值字段；字段为空 / 非数值 / '-' 一律返回 None（不编数据）。"""
    if not field:
        return None
    v = row.get(field)
    if v is None or v == "" or v == "-":
        return None
    try:
        return float(v)
    except (TypeError, ValueError):
        return None


def fetch_metric(metric: dict[str, Any], timeout: float = 25.0) -> list[dict[str, Any]]:
    """按注册表配置拉一个指标的历史数据点。"""
    url = _api_url(metric["report_name"], page_size=120)
    data = _get_json(url, timeout=timeout)
    rows = (data.get("result") or {}).get("data") or []
    points: list[dict[str, Any]] = []
    for row in rows:
        value = _num(row, metric["value_field"])
        if value is None:
            continue                      # 主字段取不到 → 不写这一行
        period = derive_period(str(row.get("TIME") or ""),
                               str(row.get("REPORT_DATE") or ""),
                               metric["freq"])
        if not period:
            continue
        points.append({
            "period": period,
            "period_text": str(row.get("TIME") or period),
            "value": value,
            "value2": _num(row, metric.get("value2_field")),
            "yoy": _num(row, metric.get("yoy_field")),
            "report_date": str(row.get("REPORT_DATE") or ""),
        })
    # 同一期可能重复（不同 report 行），后写的覆盖先写的
    uniq: dict[str, dict[str, Any]] = {}
    for p in points:
        uniq[p["period"]] = p
    return sorted(uniq.values(), key=lambda p: p["period"])


def fetch_all_metrics(timeout: float = 25.0) -> dict[str, list[dict[str, Any]]]:
    """拉注册表里全部「准入 + 待验证」指标。单个失败不拖垮其它。"""
    out: dict[str, list[dict[str, Any]]] = {}
    errors: dict[str, str] = {}
    for m in METRICS:
        try:
            out[m["code"]] = fetch_metric(m, timeout=timeout)
        except Exception as e:                       # noqa: BLE001
            errors[m["code"]] = f"{type(e).__name__}: {e}"
    if errors and not out:
        raise RuntimeError("；".join(f"{k} {v}" for k, v in errors.items()))
    out["__errors__"] = errors                        # type: ignore[assignment]
    return out


def fetch_house_second_price(city: str = "北京", timeout: float = 25.0) -> list[dict[str, Any]]:
    """70 城二手住宅价格指数（同比）→ 已换算成同比百分比。

    统计局口径的原始值是**指数**（上年同月=100），例如 97.5 表示同比 -2.5%。
    这里直接换算成百分比，指标页面上就不用再解释一次「97.5 是什么意思」。

    ⚠ 按城市分列，官方没有「全国二手住宅价格指数」这个汇总口径。
    """
    filt = f"(CITY={DQ}{_q(city)}{DQ})"
    url = _api_url("RPT_ECONOMY_HOUSE_PRICE", page_size=200, filt=filt)
    data = _get_json(url, timeout=timeout)
    rows = (data.get("result") or {}).get("data") or []
    points: list[dict[str, Any]] = []
    for row in rows:
        idx = _num(row, "SECOND_HOUSE_SAME")
        if idx is None:
            continue
        rd = str(row.get("REPORT_DATE") or "")[:7]
        if len(rd) != 7:
            continue
        points.append({
            "period": rd,
            "period_text": f"{rd[:4]}年{int(rd[5:7])}月",
            "value": round(idx - 100, 2),      # 指数 → 同比百分比
            "value2": None,
            "yoy": None,
            "report_date": f"{rd}-01",
        })
    uniq = {p["period"]: p for p in points}
    return sorted(uniq.values(), key=lambda p: p["period"])


def fetch_calendar(days_back: int = 30, days_fwd: int = 120,
                   timeout: float = 25.0) -> list[dict[str, Any]]:
    """拉「中国」即将/已发布的经济数据日历。

    东财 filter 语法：字符串用双引号，日期用单引号，运算符要转义。
      (CITY="中国")(START_DATE>='2026-10-20')
    """
    since = (dt.date.today() - dt.timedelta(days=days_back)).isoformat()
    filt = (f"(CITY={DQ}{_q(CITY_CN)}{DQ})"
            f"(START_DATE{GE}{SQ}{since}{SQ})")
    url = _api_url("RPT_CPH_FECALENDAR", sort_col="START_DATE", sort_type=1,
                   page_size=800, filt=filt)
    data = _get_json(url, timeout=timeout)
    rows = (data.get("result") or {}).get("data") or []
    events: list[dict[str, Any]] = []
    for row in rows:
        fe_code = str(row.get("FE_CODE") or "").strip()
        start = str(row.get("START_DATE") or "").strip()
        name = str(row.get("FE_NAME") or "").strip()
        if not fe_code or not start or not name:
            continue
        events.append({
            "fe_code": fe_code,
            "start_at": start[:16],                    # '2026-10-27 09:30'
            "name": name,
            "city": row.get("CITY"),
            "fe_type": row.get("FE_TYPE"),
        })
    # 只留中国（filter 已限定，这里再兜一层，防止接口忽略 filter）
    events = [e for e in events if not e["city"] or e["city"] == CITY_CN]
    events.sort(key=lambda e: e["start_at"])
    return events
