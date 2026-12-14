# -*- coding: utf-8 -*-
"""从粉笔题库批量补充行测真题（资料分析 / 数量关系）。

题库来源：粉笔 tiku 接口（复用 fetch_fenbi_mock.py 的登录态与请求封装）
- /api/xingce/subLabels/v2                各考试分类下的试卷 ID 清单
- /api/xingce/papers/<paperId>            试卷元信息（名称 / 日期 / combineKey）
- /api/xingce/papers/<paperId>/sheet      题号顺序与章节（模块）划分
- /api/xingce/solutions?ids=...           题干 / 材料 / 选项 / 答案 / 解析

产物并入 data/gongkao/study/questions.jsonl，图片落到 app/gongkao/bankimg，
格式与 sync_study.py 完全一致，公考助手和密码本的行测验证都能直接使用。

用法：
    python fetch_fenbi_papers.py --dry --years 2024,2025     # 只统计将导入的试卷
    python fetch_fenbi_papers.py --years 2024,2025           # 实际导入
    python fetch_fenbi_papers.py --years 2023,2024,2025
    python fetch_fenbi_papers.py --years 2025 --labels 1,3,6 # 只导国考/北京/广东
"""
import argparse
import json
import os
import re
import sys
import time
import threading
from concurrent.futures import ThreadPoolExecutor

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import fetch_fenbi_mock as F
import sync_study as S

WANT_MODULES = ("资料分析", "数量关系")
MOCK_LABELS = {2972, 2906}          # 国考模拟题 / 省考模拟题，不是真题
IMG_RE = re.compile(r"!\[图片\]\(([^)]+)\)")
_SEEN_LOCK = threading.Lock()


def _log(msg):
    print(msg, flush=True)


def discover_papers(labels):
    """返回 {paperId: {name,date,combineKey,region}}，按分类名补地区。"""
    out = {}
    for lb in labels:
        if lb.get("id") in MOCK_LABELS:
            continue
        region = lb.get("name") or ""
        for pid in (lb.get("labelMeta") or {}).get("paperIds") or []:
            out.setdefault(int(pid), {"region": region})

    def meta(pid):
        try:
            p = F.api("/api/xingce/papers/%d" % pid)
            return pid, p
        except Exception as e:                                    # noqa: BLE001
            _log("  [跳过] 试卷 %s 元信息：%s" % (pid, str(e)[:60]))
            return pid, None

    with ThreadPoolExecutor(max_workers=8) as ex:
        for pid, p in ex.map(meta, list(out.keys())):
            if not p:
                out.pop(pid, None)
                continue
            out[pid].update({
                "name": p.get("name") or "",
                "date": p.get("date") or "",
                "combineKey": p.get("combineKey") or "",
            })
    return out


def _year(name, date):
    m = re.search(r"(20\d{2})\s*年", name or "")
    if m:
        return m.group(1)
    m = re.search(r"(20\d{2})", date or "")
    return m.group(1) if m else ""


def _remote(text):
    """粉笔 CDN 图片国内可直连，保留远程地址，避免几万张图把同步拖成几小时。"""
    text = text or ""
    text = re.sub(r"!\[图片\]\(//", "![图片](https://", text)
    return _dedupe_imgs(text)


def _options(q):
    for acc in q.get("accessories") or []:
        if acc.get("type") in (101, 102):
            out = []
            for i, opt in enumerate(acc.get("options") or []):
                if isinstance(opt, dict):
                    raw = opt.get("content") or opt.get("text") or ""
                else:
                    raw = opt
                out.append({"key": chr(65 + i), "text": F.text(raw)})
            return out
    return []


def _answer(q):
    ca = q.get("correctAnswer") or {}
    try:
        return chr(65 + int(ca.get("choice")))
    except (TypeError, ValueError):
        return ""


def _material_id(q):
    m = q.get("material")
    return str(m.get("id") or "") if isinstance(m, dict) else ""


def _img_key(url):
    """同一张图粉笔会同时给 fbstatic / fenbike 两个域名，按文件名去重。"""
    return (url or "").split("?")[0].rstrip("/").rsplit("/", 1)[-1]


def _dedupe_imgs(text):
    seen = set()

    def repl(m):
        key = _img_key(m.group(1))
        if key in seen:
            return ""
        seen.add(key)
        return m.group(0)

    return IMG_RE.sub(repl, text or "")


def _merge_materials(texts):
    """同组各题只带本题用到的那张图，这里按出现顺序并回完整材料。"""
    texts = [_dedupe_imgs(t.strip()) for t in texts if t and t.strip()]
    if not texts:
        return ""
    base = max(texts, key=len)
    seen = {_img_key(u) for u in IMG_RE.findall(base)}
    extra = []
    for t in texts:
        for u in IMG_RE.findall(t):
            key = _img_key(u)
            if key not in seen:
                seen.add(key)
                extra.append(u)
    if extra:
        base = base.rstrip() + "\n" + "\n".join("![图片](%s)" % u for u in extra)
    return base.strip()


def parse_paper(pid, meta, seen_stems):
    """拉一张卷并解析成题库行；返回 (rows, stats)。"""
    try:
        sheet = F.api("/api/xingce/papers/%d/sheet" % pid)
    except Exception as e:                                        # noqa: BLE001
        return [], {"error": "sheet %s" % str(e)[:60]}
    qids = sheet.get("questionIds") or []
    if not qids:
        return [], {"error": "空卷"}

    modules = []
    for ch in sheet.get("chapters") or []:
        modules += [ch.get("name") or ""] * int(ch.get("questionCount") or 0)
    if len(modules) < len(qids):
        modules += [""] * (len(qids) - len(modules))

    try:
        sols = F.fetch_solutions(qids)
    except Exception as e:                                        # noqa: BLE001
        return [], {"error": "solutions %s" % str(e)[:60]}

    paper_name = sheet.get("name") or meta.get("name") or ""
    year = _year(paper_name, meta.get("date"))
    region = meta.get("region") or ""
    source_url = ("https://spa.fenbi.com/ti/view/paper/%s?paperId=%d"
                  % (meta.get("combineKey") or "", pid)) if meta.get("combineKey") else ""

    items = []
    for idx, qid in enumerate(qids):
        module = modules[idx] if idx < len(modules) else ""
        q = sols.get(qid)
        if module not in WANT_MODULES or not q:
            continue
        items.append({"qid": qid, "module": module, "q": q})

    rows = []
    for it in items:
        q = it["q"]
        it["stem"] = _remote(F.text(q.get("content")))
        it["material_raw"] = _remote(F.text(q.get("material"))) if q.get("material") else ""
        it["explanation"] = _remote(F.text(q.get("solution")))
        it["options"] = _options(q)
        for opt in it["options"]:
            opt["text"] = _remote(opt["text"])
        it["answer"] = _answer(q)
        it["material"] = ""
        it["material_group"] = ""
        it["mid"] = _material_id(q)

    # 资料分析：同一材料在粉笔里按题拆成不同配图，按 material.id 归组后再合并
    groups = {}
    for it in items:
        if it["module"] != "资料分析":
            continue
        if it["mid"]:
            key = it["mid"]
        else:
            key = "txt:" + re.sub(r"\s+", "", IMG_RE.sub("[图片]", it["material_raw"]))
        groups.setdefault(key, []).append(it)
    for key, grp in groups.items():
        merged = _merge_materials([it["material_raw"] for it in grp])
        for it in grp:
            it["material"] = merged
            it["material_group"] = "fenbi:%d:%s" % (pid, key)

    for it in items:
        stem_key = re.sub(r"\s+", "", IMG_RE.sub("[图片]", it["stem"]))
        if (not stem_key or len(stem_key) < 4 or not it["answer"]
                or sum(1 for o in it["options"] if o["text"].strip()) < 2):
            continue
        if it["module"] == "资料分析" and not it["material"].strip():
            continue
        with _SEEN_LOCK:
            if stem_key in seen_stems:
                continue
            seen_stems.add(stem_key)
        rows.append({
            "id": "fenbi:%d:%d" % (pid, it["qid"]),
            "qid": str(it["qid"]),
            "paper": paper_name,
            "region": region,
            "year": year,
            "module": it["module"],
            "knowledge": "",
            "stem": it["stem"],
            "material": it["material"],
            "material_group": it["material_group"],
            "options": it["options"],
            "answer": it["answer"],
            "explanation": it["explanation"],
            "usable": True,
            "source": "粉笔真题",
            "source_url": source_url,
        })
    return rows, {"questions": len(qids), "kept": len(rows)}


def main():
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    except Exception:                                             # noqa: BLE001
        pass

    ap = argparse.ArgumentParser(description="从粉笔批量补充行测真题（资料分析 / 数量关系）")
    ap.add_argument("--years", default="2024,2025", help="只导这些年份的试卷，逗号分隔")
    ap.add_argument("--labels", default="", help="粉笔分类 ID，默认全部真题分类（排除模拟题）")
    ap.add_argument("--dry", action="store_true", help="只统计，不写入")
    ap.add_argument("--workers", type=int, default=4, help="并发试卷数")
    args = ap.parse_args()

    years = {y.strip() for y in args.years.split(",") if y.strip()}
    labels = F.api("/api/xingce/subLabels/v2") or []
    if args.labels:
        want = {int(x) for x in args.labels.split(",") if x.strip()}
        labels = [lb for lb in labels if int(lb.get("id") or 0) in want]

    _log("发现试卷分类 %d 个，正在读取试卷清单…" % len(labels))
    papers = discover_papers(labels)
    picked = {pid: m for pid, m in papers.items() if _year(m.get("name"), m.get("date")) in years}
    _log("真题试卷 %d 套，%s 年命中 %d 套" % (len(papers), "/".join(sorted(years)), len(picked)))
    if args.dry:
        by_region = {}
        for m in picked.values():
            by_region[m.get("region")] = by_region.get(m.get("region"), 0) + 1
        _log("按地区：" + "，".join("%s %d" % (k, v) for k, v in sorted(by_region.items())))
        return

    prev = S._load_jsonl(S.QUESTIONS_PATH)
    by_id = {q["id"]: q for q in prev if q.get("id")}
    seen_stems = set()
    for q in prev:
        if q.get("usable", True) and q.get("module") in WANT_MODULES:
            seen_stems.add(re.sub(r"\s+", "", IMG_RE.sub("[图片]", q.get("stem") or "")))

    added = 0
    failed = []
    t0 = time.time()

    def work(item):
        pid, meta = item
        rows, st = parse_paper(pid, meta, seen_stems)
        return pid, meta, rows, st

    with ThreadPoolExecutor(max_workers=max(1, args.workers)) as ex:
        for n, (pid, meta, rows, st) in enumerate(ex.map(work, picked.items()), 1):
            if st.get("error"):
                failed.append(pid)
                _log("  [失败] %s %s：%s" % (pid, (meta.get("name") or "")[:24], st["error"]))
            else:
                for q in rows:
                    by_id[q["id"]] = q
                added += len(rows)
                _log("  [%d/%d] %s %s：保留 %d/%d 题" % (
                    n, len(picked), (meta.get("name") or "")[:30],
                    meta.get("region") or "", len(rows), st.get("questions", 0)))

    S._write_jsonl(S.QUESTIONS_PATH, list(by_id.values()))
    _log("完成：新增 %d 题，题库累计 %d 题，用时 %.1f 分钟%s" % (
        added, len(by_id), (time.time() - t0) / 60,
        ("，失败 %d 套" % len(failed)) if failed else ""))
    if failed:
        _log("失败试卷 ID：" + ",".join(map(str, failed[:20])))


if __name__ == "__main__":
    main()
