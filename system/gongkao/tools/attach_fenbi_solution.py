# -*- coding: utf-8 -*-
"""把粉笔解析页里的「我选的哪项」合并进本地模考数据。

【为什么需要这个】
模考大赛的 web 报告接口（`/api/xingce/jammy/<jamId>/report`）只回每题对错，
**不返回你勾的选项**。但解析页走的是老接口 `/combine/exercise/getSolution?key=<key>`，
那个接口的 `data.userAnswers` 里有每题的 `answer.choice`（0=A）和逐题耗时 `time`。
所以只要拿到解析页 URL（地址栏里 `/solution/<key>` 那一段），就能把作答补齐。

【用法】
    python attach_fenbi_solution.py --all      # 自动补齐本地所有缺作答的模考（推荐）
    python attach_fenbi_solution.py --jam 3542 # 补指定场次
    python attach_fenbi_solution.py --url "https://spa.fenbi.com/ti/exam/solution/5_1_3es?routecs=xingce"
    python attach_fenbi_solution.py --key 5_1_3es
    python attach_fenbi_solution.py            # 列出本地还没补作答的模考

模考历史页（www.fenbi.com/page/mokaodasai/history/xingce）背后的接口
`/api/xingce/jammy/label/history` 会给出每场的 combineKey，所以 --all / --jam
不用手工找解析页 URL。脚本靠 `data.ancientExerciseId.id`（= jamId）认领本地
`mock_jam_<jamId>.json`，不用手工指定是哪一套；认不到就按卷名匹配，都不行就报错退出，不瞎写。
"""
import argparse
import glob
import io
import json
import os
import re
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import fetch_fenbi_mock as F  # noqa: E402  复用它的 cookie/deviceId 会话

DATA_DIR = F.DATA_DIR
SOLUTION_PATH = "/combine/exercise/getSolution"
HISTORY_PATH = "/api/xingce/jammy/label/history"
# 解析页用的参数包（kav/av 是题库客户端的版本号，缺了会 453/400）
SOLUTION_Q = "format=html&routecs=xingce&kav=125&av=127&hav=125&apcid=0&gav=2"


def jam_keys():
    """模考历史接口里每场都带 combineKey，可直接当解析 key 用。"""
    try:
        data = (F.api(HISTORY_PATH) or {}).get("data") or {}
    except Exception:  # noqa: BLE001
        return {}
    out = {}
    for it in data.get("jamBriefReportList") or []:
        if it.get("jamId") and it.get("combineKey"):
            out[int(it["jamId"])] = it["combineKey"]
    return out


def parse_key(value):
    """支持整条 URL 或裸 key。"""
    if not value:
        return ""
    m = re.search(r"/solution/([A-Za-z0-9_\-]+)", value)
    if m:
        return m.group(1)
    m = re.search(r"[?&]key=([A-Za-z0-9_\-]+)", value)
    if m:
        return m.group(1)
    return value.strip() if re.fullmatch(r"[A-Za-z0-9_\-]{3,40}", value.strip()) else ""


def local_files():
    return sorted(glob.glob(os.path.join(DATA_DIR, "mock_*.json")))


def pick_local(data):
    """按 ancientExerciseId.id（jamId）找本地文件，找不到再按卷名匹配。"""
    anc = data.get("ancientExerciseId") or {}
    jid = anc.get("id")
    name = data.get("name") or ""
    files = local_files()
    if jid:
        p = os.path.join(DATA_DIR, "mock_jam_%s.json" % jid)
        if os.path.isfile(p):
            return p, "jamId=%s" % jid
    for p in files:
        try:
            d = json.load(io.open(p, encoding="utf-8"))
        except (OSError, ValueError):
            continue
        if name and (d.get("name") == name or d.get("jamName") == name):
            return p, "卷名匹配"
    return "", ""


def merge(path, data, key):
    """把 userAnswers 按 questionId 合并进 questions[]。"""
    raw = json.load(io.open(path, encoding="utf-8"))
    qs = raw.get("questions") or []
    by_id = {}
    for v in (data.get("userAnswers") or {}).values():
        if v.get("id") is not None:
            by_id[int(v["id"])] = v

    hit = no_answer = switched = 0
    for q in qs:
        v = by_id.get(int(q.get("qid") or 0))
        if not v:
            q["userAnswer"] = ""
            continue
        hit += 1
        ans = v.get("answer") or {}
        ch = ans.get("choice")
        q["userAnswer"] = chr(65 + int(ch)) if ch not in (None, "") else ""
        if ch in (None, ""):
            no_answer += 1
        if isinstance(v.get("time"), (int, float)):
            q["answerTime"] = v["time"]
        # 远端 status 是官方判定，冲突时以它为准
        st = v.get("status")
        if st in (-1, 1):
            correct = (st == 1)
            if q.get("correct") != correct:
                switched += 1
                q["correct"] = correct

    raw["_solutionKey"] = key
    raw["_solutionMergedAt"] = int(__import__("time").time())
    tmp = path + ".tmp"
    with io.open(tmp, "w", encoding="utf-8", newline="") as f:
        json.dump(raw, f, ensure_ascii=False, indent=1)
    os.replace(tmp, path)
    return {"path": os.path.basename(path), "questions": len(qs), "matched": hit,
            "noAnswer": no_answer, "fixed": switched,
            "wrong": sum(1 for q in qs if q.get("correct") is False)}


def apply_key(key):
    """按解析 key 拉作答并合并，返回 0 表示成功。"""
    raw = F.api("%s?key=%s&%s" % (SOLUTION_PATH, key, SOLUTION_Q))
    data = (raw or {}).get("data") or {}
    if (raw or {}).get("code") != 1 or not data:
        print("接口返回异常：code=%s msg=%s" % ((raw or {}).get("code"), (raw or {}).get("msg")))
        return 3
    if not data.get("userAnswers"):
        print("这个 key 下没有作答记录（可能不是本人答的，或解析页未开放）。")
        return 4

    path, why = pick_local(data)
    if not path:
        print("认不出这套卷是本地哪一份（jamId=%s / 卷名=%s）。"
              % ((data.get("ancientExerciseId") or {}).get("id"), data.get("name")))
        print("先用 fetch_fenbi_mock.py 把这套卷的题目拉下来，再跑本脚本。")
        return 5

    out = merge(path, data, key)
    print("已合并 → %s（%s）" % (out["path"], why))
    print("  题数 %d / 匹配到作答 %d / 未作答 %d / 修正对错 %d"
          % (out["questions"], out["matched"], out["noAnswer"], out["fixed"]))
    print("  当前错题 %d 道，现在可以在「错题复盘」看到你选的选项了。" % out["wrong"])
    return 0


def pending_jams():
    """本地还没有作答记录的模考大赛场次（jamId, 文件名, 卷名）。"""
    rows = []
    for p in local_files():
        try:
            d = json.load(io.open(p, encoding="utf-8"))
        except (OSError, ValueError):
            continue
        qs = d.get("questions") or []
        if not d.get("jamId") or not qs:
            continue
        if any((q.get("userAnswer") or "").strip() for q in qs):
            continue
        rows.append((int(d["jamId"]), os.path.basename(p), d.get("name") or ""))
    return rows


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--url", help="解析页整条 URL")
    ap.add_argument("--key", help="只给 key（/solution/ 后面那段）")
    ap.add_argument("--jam", type=int, help="模考场次 ID，自动去模考历史里找 key")
    ap.add_argument("--all", action="store_true", help="把本地缺作答的模考全部补齐")
    a = ap.parse_args()

    keys = jam_keys()

    if a.all:
        todo = pending_jams()
        if not todo:
            print("本地模考都已有作答记录，无需补。")
            return 0
        print("待补作答 %d 套：" % len(todo))
        for jid, fn, name in todo:
            print("  %-24s %s" % (fn, name[:30]))
        failed = 0
        for jid, fn, name in todo:
            key = keys.get(jid)
            if not key:
                print("  ✗ %s 模考历史里找不到 key" % fn)
                failed += 1
                continue
            print("  → %s（key=%s）" % (fn, key))
            if apply_key(key) != 0:
                failed += 1
        return 1 if failed else 0

    if a.jam:
        key = keys.get(a.jam)
        if not key:
            print("模考历史里没有找到场次 %s 的解析 key。" % a.jam)
            return 2
        print("场次 %s 的解析 key：%s" % (a.jam, key))
        return apply_key(key)

    if not (a.url or a.key):
        pending = pending_jams()
        print("本地还没补作答记录的模考：%d 套" % len(pending))
        for jid, fn, name in pending:
            key = keys.get(jid)
            print("  %-24s %s  %s" % (fn, name[:30], ("key=" + key) if key else "（历史里没 key）"))
        print("\n直接跑 --all 就能全部补齐；也可以给单场 --jam，或传解析页 URL / key。")
        return 0

    key = parse_key(a.url or a.key)
    if not key:
        print("没能从参数里解析出 key：%s" % (a.url or a.key))
        return 2
    return apply_key(key)


if __name__ == "__main__":
    sys.exit(main())
