# -*- coding: utf-8 -*-
"""补题库配图：把历史 questions.jsonl 里的 [图片] 还原成真实统计表/柱状图。

早期 sync_study.py 把所有 <img> 一律替换成 [图片]，导致材料里的统计表、
柱状图全部丢失（页面上显示「配图缺失」）。本脚本按试卷重新抓一次来源
Markdown，配图下载到 app/gongkao/bankimg/，再按题目 id 覆盖回题库。

用法
----
  python tools/fix_bank_images.py                # 只补还有 [图片] 的试卷
  python tools/fix_bank_images.py --limit 5      # 先试 5 套
"""
import argparse
import json
import os
import re
import sys
import time
import urllib.parse
from concurrent.futures import ThreadPoolExecutor, as_completed

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import sync_study as S                                            # noqa: E402

_MISSING = re.compile(r"\[图片\](?!\()")


def _nid(qid):
    """老卷的 id 带 bjzt:/shzt: 前缀，解析出来的没有，比对时统一去掉。"""
    head = qid.split("#", 1)[0]
    return qid.split(":", 1)[1] if head.count(":") and qid.startswith(("bjzt:", "shzt:")) else qid


def _split_url(url):
    """从 source_url 拆出 (仓库, 仓库内路径)。"""
    if "github.com/" in url and "/blob/main/" in url:
        repo, path = url.split("github.com/", 1)[1].split("/blob/main/", 1)
        return repo, urllib.parse.unquote(path)
    if "/gh/" in url and "@main/" in url:                      # cdn.jsdelivr.net/gh/<repo>@main/<path>
        repo, path = url.split("/gh/", 1)[1].split("@main/", 1)
        return repo, urllib.parse.unquote(path)
    if "raw.githubusercontent.com/" in url:
        repo, path = url.split("raw.githubusercontent.com/", 1)[1].split("/main/", 1)
        return repo, urllib.parse.unquote(path)
    return "", ""


def _needs(r):
    """材料 / 题干 / 选项 / 解析里还有孤零零的 [图片] 就要补。"""
    if _MISSING.search(r.get("material") or "") or _MISSING.search(r.get("stem") or ""):
        return True
    if _MISSING.search(r.get("explanation") or ""):
        return True
    for o in r.get("options") or []:
        if _MISSING.search(str(o.get("text", ""))):
            return True
    return False


def _pages(rows):
    """返回 {仓库: {试卷路径: 受影响题目 id 集合}}。"""
    need = {}
    for r in rows:
        if not _needs(r):                     # 只认孤零零的 [图片]，别把 ![图片](/bankimg/…) 也算进来
            continue
        repo, path = _split_url(r.get("source_url") or "")
        if not repo or not path:
            continue
        need.setdefault(repo, {}).setdefault(path, set()).add(r["id"])
    return need


def _fetch(path, tries=2):
    urls = [s % urllib.parse.quote(path) for s in S.GWY_SOURCES]
    for i in range(tries):
        try:
            return S._get_any(urls)
        except Exception as e:                                     # noqa: BLE001
            if i + 1 < tries:
                time.sleep(1.5 * (i + 1))
            else:
                print("  [失败] %s：%s" % (path, e), flush=True)
    return ""


def main():
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    except Exception:                                             # noqa: BLE001
        pass
    ap = argparse.ArgumentParser(description="还原题库里的题目配图")
    ap.add_argument("--limit", type=int, default=0, help="最多处理几套试卷（0=全部）")
    ap.add_argument("--workers", type=int, default=5, help="并发试卷数")
    ap.add_argument("--repo", default="", help="只处理指定仓库，如 ProfessorZhi/gwy-zhenti")
    args = ap.parse_args()

    rows = S._load_jsonl(S.QUESTIONS_PATH)
    groups = _pages(rows)
    if args.repo:
        groups = {k: v for k, v in groups.items() if k == args.repo}
    total = sum(len(v) for v in groups.values())
    print("需要补图的试卷：%d 套（%d 个仓库）" % (total, len(groups)), flush=True)

    def work(path):
        text = _fetch(path)
        if not text:
            return path, {}
        try:
            qs = S.parse_md_questions(text, path)
        except Exception as e:                                     # noqa: BLE001
            print("  [解析失败] %s：%s" % (path, e), flush=True)
            return path, {}
        return path, {_nid(q["id"]): q for q in qs}

    fixed_rows, fixed_imgs, done = 0, 0, 0
    by_id = {r["id"]: r for r in rows}
    for repo, need in groups.items():
        if args.limit:
            need = dict(list(need.items())[:args.limit])
        S.use_repo(repo)                     # 并发前切好源，避免线程里改全局
        print("→ %s：%d 套" % (repo, len(need)), flush=True)
        with ThreadPoolExecutor(max_workers=max(1, args.workers)) as ex:
            futures = {ex.submit(work, p): p for p in need}
            for fut in as_completed(futures):          # 谁先好谁先落盘，避免个别慢试卷卡住整体
                path, qmap = fut.result()
                done += 1
                for qid in need[path]:
                    q = qmap.get(_nid(qid))
                    if not q:
                        continue
                    old = by_id.get(qid)
                    if not old:
                        continue
                    old["material"] = q.get("material") or ""
                    old["stem"] = q.get("stem") or ""
                    if q.get("options"):
                        old["options"] = q["options"]
                    if q.get("explanation") is not None:
                        old["explanation"] = q.get("explanation") or ""
                    fixed_rows += 1
                    fixed_imgs += json.dumps(old, ensure_ascii=False).count("/bankimg/")
                if done % 5 == 0 or done == total:
                    print("  进度 %d/%d，已修 %d 题、%d 张图" % (done, total, fixed_rows, fixed_imgs),
                          flush=True)
                    S._write_jsonl(S.QUESTIONS_PATH, rows)   # 边跑边落盘，中断也不白干

    S._write_jsonl(S.QUESTIONS_PATH, rows)
    print("完成：修 %d 题、落 %d 张本地配图 → %s" % (fixed_rows, fixed_imgs, S.IMG_DIR), flush=True)


if __name__ == "__main__":
    main()
