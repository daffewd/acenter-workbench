# -*- coding: utf-8 -*-
"""Ingest 去重与聚类。

两层：
1. 精确去重：raw_id（来源 + 规范化 URL + 标题 + 日期），由 items 表的 UNIQUE 约束兜底。
2. 近似聚类：64 位 SimHash + 标题词元 Jaccard，同一事件的多源报道归到一个 cluster。

约束：
- 只在最近 72 小时的 cluster 里找，避免旧闻被新报道「吸附」。
- 聚类不修改原文，cluster 只是聚合视图；digest 每个 cluster 只出一条。
"""
import hashlib
import re

_TOKEN_RE = re.compile(r"[a-z0-9]+|[\u4e00-\u9fa5]+")


def _tokens(text):
    """中英文混合分词：英文按词，中文按 2 字滑窗（无第三方分词依赖）。"""
    text = (text or "").lower()
    out = []
    for chunk in _TOKEN_RE.findall(text):
        if re.fullmatch(r"[a-z0-9]+", chunk):
            if len(chunk) > 1:
                out.append(chunk)
        else:
            if len(chunk) <= 2:
                out.append(chunk)
            else:
                out.extend(chunk[i:i + 2] for i in range(len(chunk) - 1))
    return out


def simhash(text):
    """64 位 SimHash。特征不足时返回 0（0 不参与聚类比较）。"""
    tokens = _tokens(text)
    if not tokens:
        return 0
    weights = {}
    for t in tokens:
        weights[t] = weights.get(t, 0) + 1
    bits = [0] * 64
    for token, weight in weights.items():
        h = _hash64(token + "|" + str(weight))
        for i in range(64):
            bits[i] += weight if (h >> i) & 1 else -weight
    value = 0
    for i in range(64):
        if bits[i] > 0:
            value |= 1 << i
    return value


def _hash64(text):
    digest = hashlib.blake2b(text.encode("utf-8"), digest_size=8).digest()
    return int.from_bytes(digest, "big")


def hamming(a, b):
    if not a or not b:
        return 64
    # SQLite INTEGER 是有符号 64 位，写库时会转成负数，比较前统一回无符号
    mask = (1 << 64) - 1
    return bin((int(a) & mask) ^ (int(b) & mask)).count("1")


def jaccard(a, b):
    ta, tb = set(_tokens(a)), set(_tokens(b))
    if not ta or not tb:
        return 0.0
    return len(ta & tb) / len(ta | tb)


def containment(a, b):
    """短标题被长标题覆盖的比例：同一事件不同写法（含副标题/疑问句）更稳。"""
    ta, tb = set(_tokens(a)), set(_tokens(b))
    if len(ta) < 4 or len(tb) < 4:
        return 0.0
    return len(ta & tb) / min(len(ta), len(tb))


def new_cluster_id(title, published_at=""):
    day = (published_at or "")[:10].replace("-", "") or "now"
    key = hashlib.sha1((title or "").lower().encode("utf-8")).hexdigest()[:8]
    return "evt_%s_%s" % (day, key), key


def pick_cluster(item, recent_clusters):
    """在最近 cluster 中找同事件；返回 (cluster_id, is_new)。

    recent_clusters: [{cluster_id, simhash, title_norm, title, last_at}]
    判定：同标题归一化 或 (SimHash 汉明距离 ≤ 3 且标题 Jaccard ≥ 0.55)
          或 (SimHash ≤ 6 且 Jaccard ≥ 0.8)
    """
    if item.get("title_norm"):
        for c in recent_clusters:
            if c.get("title_norm") and c["title_norm"] == item["title_norm"]:
                return c["cluster_id"], False

    sh = item.get("simhash") or 0
    if sh:
        for c in recent_clusters:
            dist = hamming(sh, c.get("simhash") or 0)
            title = item.get("title")
            if dist <= 3 and jaccard(title, c.get("title")) >= 0.55:
                return c["cluster_id"], False
            if dist <= 6 and jaccard(title, c.get("title")) >= 0.8:
                return c["cluster_id"], False
            # 中文短标题的 SimHash 不稳定，用「覆盖度」兜底（阈值从严，
            # 避免把「美股收涨 / A股收跌」这类对立标题误并）。
            if containment(title, c.get("title")) >= 0.9:
                return c["cluster_id"], False
    return new_cluster_id(item.get("title"), item.get("published_at"))[0], True
