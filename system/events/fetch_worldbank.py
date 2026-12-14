# -*- coding: utf-8 -*-
"""events · 世界银行取数（人口 / 出生率 / 死亡率 / 失业率）。

数据源：**世界银行公开 API**（api.worldbank.org），第三方，不碰官网。

为什么用世行而不是东财：
  · 东财宏观栏目把 196 个指标全枚举过一遍，中国的人口、城镇调查失业率**它根本没有**
    （它页面上的「失业率」全是外国的 foreign_* 系列）；
  · 而世行给的是**中国国家统计局的原始数值**：年末总人口、出生率、死亡率逐年与官方公布值一致。

⚠️ 口径提醒：
  · SP.POP.TOTL 世行元数据里写的是「midyear estimates / UN WPP」，但对华它取的就是
    国家统计局的**年末人口**（2021~2025 逐年与官方值完全吻合），本项目按官方年末口径使用；
  · SP.URB.TOTL.IN.ZS（城镇化率）与官方「常住人口城镇化率」口径不一致 → 已剔除，见 metrics.py；
  · SL.UEM.TOTL.ZS 是 **ILO 模型估算**，≠ 中国城镇调查失业率 → 只作参考，不进概览 KPI。
"""
from __future__ import annotations

import json
import time
from typing import Any

from common import fetch_text

API = "https://api.worldbank.org/v2"
COUNTRY = "CHN"
MAX_RETRY = 3


def _get_json(url: str, timeout: float = 25.0) -> Any:
    """世行接口偶尔超时，重试几次再放弃。"""
    last: Exception | None = None
    for attempt in range(MAX_RETRY):
        try:
            text, _ = fetch_text(url, timeout=timeout)
            return json.loads(text)
        except Exception as e:                          # noqa: BLE001
            last = e
            time.sleep(1.0 + attempt)
    raise last if last else RuntimeError("未知错误")


def fetch_series(indicator: str, per_page: int = 30,
                 timeout: float = 25.0) -> list[dict[str, Any]]:
    """取一个指标的中国历史序列 → [{period, period_text, value, report_date}]。

    世行的响应是 `[meta, [rows...]]`，每行有 date(年) / value / unit。
    value 为 null 的行直接丢掉 —— 取不到就不写行，不拿 0 占位。
    """
    url = (f"{API}/country/{COUNTRY}/indicator/{indicator}"
           f"?format=json&per_page={per_page}")
    data = _get_json(url, timeout=timeout)
    if not (isinstance(data, list) and len(data) > 1 and isinstance(data[1], list)):
        raise ValueError(f"世行返回结构异常：{str(data)[:120]}")

    points: list[dict[str, Any]] = []
    for row in data[1]:
        value = row.get("value")
        if value is None:
            continue
        year = str(row.get("date") or "").strip()
        if not year:
            continue
        try:
            val = float(value)
        except (TypeError, ValueError):
            continue
        points.append({
            "period": year,                       # '2025'
            "period_text": f"{year}年",
            "value": val,
            "value2": None,
            "yoy": None,
            "report_date": year,                  # 年度序列没有发布日期，年份即期次
        })
    points.sort(key=lambda p: p["period"])
    return points


def fetch_indicator_meta(indicator: str, timeout: float = 20.0) -> dict[str, Any]:
    """取指标元数据（口径说明 sourceNote / 数据来源 organization）。

    只用于写进 metric_def 的口径说明，不参与数值计算。
    """
    url = f"{API}/indicator/{indicator}?format=json"
    data = _get_json(url, timeout=timeout)
    if isinstance(data, list) and len(data) > 1 and isinstance(data[1], list) and data[1]:
        return data[1][0]
    return {}
