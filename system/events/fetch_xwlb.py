# -*- coding: utf-8 -*-
"""events · 新闻联播抓取（RSSHub → 期与条目）。

数据源：**RSSHub**（第三方聚合），不是央视网。
央视网链接（tv.cctv.com）只作为**人工审查外链**存进库里，运行时不请求。

RSS 一次给 20 期，每期 description 里是全部条目（标题 + ⏱时长 + 央视网原链）。
"""
from __future__ import annotations

import html
import re
import time
from typing import Any

from common import fetch_text

# 默认公共镜像；本机自建 RSSHub 优先（见 settings 里的 rsshub_endpoint）
DEFAULT_ENDPOINT = "https://rsshub.rssforever.com"
ROUTE = "/cctv/xwlb"

_RE_ITEM = re.compile(r"<item>(.*?)</item>", re.S)
_RE_TITLE = re.compile(r"<title>(.*?)</title>", re.S)
_RE_LINK = re.compile(r"<link>(.*?)</link>", re.S)
_RE_DESC = re.compile(r"<description>(.*?)</description>", re.S)
_RE_ANCHOR = re.compile(r'<a\s+href="([^"]+)"\s*>(.*?)</a>', re.S)
_RE_DUR = re.compile(r"⏱\s*(\d{1,2}:\d{2}(?::\d{2})?)")
_RE_EP_DATE = re.compile(r"新闻联播\s*(\d{4})/(\d{1,2})/(\d{1,2})")
_RE_FULL = re.compile(r"《新闻联播》")


def _norm_duration(raw: str | None) -> str | None:
    """'01:47' → '00:01:47'；解析不出来返回 None（**不猜**）。"""
    if not raw:
        return None
    parts = raw.split(":")
    try:
        nums = [int(p) for p in parts]
    except ValueError:
        return None
    if len(nums) == 2:
        h, m, s = 0, nums[0], nums[1]
    elif len(nums) == 3:
        h, m, s = nums
    else:
        return None
    return f"{h:02d}:{m:02d}:{s:02d}"


def _clean_title(text: str) -> str:
    """去掉 '[视频]' 前缀，压缩空白。"""
    t = html.unescape(text)
    t = t.replace("", "").replace("\xa0", " ")
    t = re.sub(r"^\s*\[视频\]\s*", "", t)
    t = re.sub(r"\s*⏱\s*\d{1,2}:\d{2}(?::\d{2})?\s*$", "", t)
    return re.sub(r"\s+", " ", t).strip()


def parse_rss(xml_text: str) -> list[dict[str, Any]]:
    """把 RSS 文本解析成 [{d, title, page_url, item_count, total_dur, items:[...]}]。

    规则：
      · 一期 = 一个 <item>
      · description 里第一个 <a> 是「完整版」汇总行（is_full=1），它带整期时长
      · 其余 <a> 是正片条目，序号从 1 开始
      · 时长解析不出来 → duration=None，UI 不显示徽标
    """
    episodes: list[dict[str, Any]] = []
    for raw in _RE_ITEM.findall(xml_text):
        m_title = _RE_TITLE.search(raw)
        m_link = _RE_LINK.search(raw)
        m_desc = _RE_DESC.search(raw)
        if not (m_title and m_desc):
            continue

        title = html.unescape(m_title.group(1)).strip()
        m_date = _RE_EP_DATE.search(title)
        if not m_date:
            continue
        y, mo, da = (int(x) for x in m_date.groups())
        d = f"{y:04d}-{mo:02d}-{da:02d}"

        desc = html.unescape(m_desc.group(1))
        anchors = _RE_ANCHOR.findall(desc)
        if not anchors:
            continue

        items: list[dict[str, Any]] = []
        total_dur: str | None = None
        seq = 0
        for idx, (url, text) in enumerate(anchors):
            url = html.unescape(url).strip()
            text = html.unescape(text)
            m_dur = _RE_DUR.search(text)
            dur = _norm_duration(m_dur.group(1)) if m_dur else None
            item_title = _clean_title(text)
            if not item_title or not url:
                continue
            is_full = 1 if (idx == 0 and _RE_FULL.search(item_title)) else 0
            if is_full:
                total_dur = dur
                seq = 0
            else:
                seq += 1
            items.append({
                "seq": seq,
                "title": item_title,
                "url": url,
                "duration": dur,
                "is_full": is_full,
            })

        normal = [i for i in items if not i["is_full"]]
        if not normal:
            continue

        episodes.append({
            "d": d,
            "title": title,
            "page_url": html.unescape(m_link.group(1)).strip() if m_link else "",
            "item_count": len(normal),
            "total_dur": total_dur,
            "items": items,
        })
    return episodes


def fetch(endpoint: str | None = None, timeout: float = 12.0,
          attempts: int = 3) -> list[dict[str, Any]]:
    """拉一次 RSS，返回解析后的期列表。取不到就抛异常（调用方负责记失败）。

    ⚠️ 公共镜像偶发 SSL 中断（UNEXPECTED_EOF_WHILE_READING / 连接超时）——
    实测三次里大概挂一次，所以这里**重试几次**再放弃：宁可多等 2 秒，
    也别让「联播」这一格因为上游抖一下就变陈旧。
    单次超时给 12s：镜像正常响应只要 2s，超时基本等于连不上；
    3 次 × 12s + 2 次退避 ≈ 39s，正好卡在 40s 同步预算内。
    真失败还是照常抛，由调用方记失败、进熔断。
    """
    base = (endpoint or DEFAULT_ENDPOINT).rstrip("/")
    last: Exception | None = None
    for i in range(max(1, attempts)):
        try:
            text, _info = fetch_text(f"{base}{ROUTE}", timeout=timeout)
            episodes = parse_rss(text)
            if not episodes:
                raise ValueError("RSS 解析结果为空（结构可能已变）")
            return episodes
        except Exception as e:                            # noqa: BLE001
            last = e
            if i + 1 < attempts:
                time.sleep(1.5)
    raise last if last else ValueError("拉取失败")
