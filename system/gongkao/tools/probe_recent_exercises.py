# -*- coding: utf-8 -*-
"""列出粉笔账号最近的行测练习/真题，找出还没入库的最新一场。"""
import json
import re
import time
from pathlib import Path

import fetch_fenbi_mock as F

DATA_DIR = F.DATA_DIR

known = set()
for p in DATA_DIR.glob("mock_*.json"):
    m = re.search(r"mock_(\d+)\.json$", p.name)
    if m:
        known.add(int(m.group(1)))

labels = F.api("/api/xingce/subLabels/v2") or []
items = []
for lb in labels:
    try:
        d = F.api("/combine/exercise/getExerciseBriefHistory?categoryId=%s&limit=20&cursor=0"
                  "&routecs=xingce" % lb["id"]).get("data") or {}
    except RuntimeError:
        continue
    for h in d.get("historyItems") or []:
        h["_label"] = lb.get("name")
        items.append(h)
    time.sleep(0.15)

items.sort(key=lambda x: x.get("updatedTime") or 0, reverse=True)
now = time.time() * 1000
print("最近 3 天的练习记录：")
seen = set()
for h in items:
    eid = h.get("exerciseId")
    if eid in seen:
        continue
    seen.add(eid)
    ut = h.get("updatedTime") or 0
    if now - ut > 3 * 86400 * 1000:
        continue
    ts = time.strftime("%m-%d %H:%M", time.localtime(ut / 1000))
    flag = "已入库" if eid in known else "★新"
    print("  %s  %-6s %-46s %s  [%s]" % (ts, flag, (h.get("sheetName") or "")[:46], eid, h["_label"]))
