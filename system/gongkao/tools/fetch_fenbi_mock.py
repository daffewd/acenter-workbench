# -*- coding: utf-8 -*-
"""拉取粉笔账号最近一次模考的题目、答案与解析。

用法:
    python fetch_fenbi_mock.py --new          # 自动探测并拉取所有未入库的新场次（推荐，每期跑这个）
    python fetch_fenbi_mock.py --new --dry    # 只列出待拉取场次，不下载
    python fetch_fenbi_mock.py                # 自动取历史记录里最近一次模考
    python fetch_fenbi_mock.py 3049205391     # 指定 exerciseId
    python fetch_fenbi_mock.py --jam 3529     # 指定模考大赛场次（网页练习历史不同步时用这个）

注意：粉笔的 jamId 不连续（一周一期，中间夹别的考试，实测每期约 +3），
所以 --new 是从本地最大 jamId 往后逐个试 report 接口，靠 report.answerCount
判断「这场是不是本人做过的」——练习历史列表里根本看不到模考大赛。
"""
import argparse
import html
import http.cookiejar
import json
import re
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

DATA_DIR = Path(r"<REPO>\data\gongkao\study")
UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/126.0 Safari/537.36")
COMMON = "app=web&kav=131&av=134&hav=128&version=3.0.0.0&gav=2&apcId=0"
DEFAULT_DEVICE = "v1_38m0e647d2140_cd6"


def load_device():
    p = DATA_DIR / "fenbi_device.json"
    try:
        return json.loads(p.read_text(encoding="utf-8"))["deviceId"]
    except Exception:  # noqa: BLE001
        return DEFAULT_DEVICE


def make_opener():
    cookies = json.loads((DATA_DIR / "fenbi_cookies.json").read_text(encoding="utf-8"))
    jar = http.cookiejar.CookieJar()
    for c in cookies:
        jar.set_cookie(http.cookiejar.Cookie(
            0, c["name"], c["value"], None, False, ".fenbi.com", True, False, "/",
            True, False, None, False, None, None, {}))
    jar.set_cookie(http.cookiejar.Cookie(
        0, "device_id", load_device(), None, False, ".fenbi.com", True, False, "/",
        True, False, None, False, None, None, {}))
    return urllib.request.build_opener(urllib.request.HTTPCookieProcessor(jar))


OPENER = make_opener()


def api(path):
    url = "https://tiku.fenbi.com" + path + ("&" if "?" in path else "?") + \
        COMMON + "&deviceId=" + load_device()
    req = urllib.request.Request(url, headers={
        "User-Agent": UA, "Referer": "https://spa.fenbi.com/tiku"})
    try:
        with OPENER.open(req, timeout=40) as r:
            return json.loads(r.read().decode("utf-8", "replace"))
    except urllib.error.HTTPError as e:
        raise RuntimeError("HTTP %s %s %s" % (e.code, path, e.read()[:200]))
    except Exception as e:  # noqa: BLE001
        raise RuntimeError("%s %s %s" % (type(e).__name__, path, str(e)[:120]))


def text(raw):
    if isinstance(raw, dict):
        raw = raw.get("content") or raw.get("material") or raw.get("text") or ""
    if not raw:
        return ""
    s = re.sub(r"<br\s*/?>", "\n", raw, flags=re.I)
    s = re.sub(r"</p>", "\n", s, flags=re.I)
    s = re.sub(r"<img[^>]*\ssrc=[\"']?([^\"'\s>]+)[^>]*>",
               lambda m: "\n![图片](%s)\n" % m.group(1), s, flags=re.I)
    s = re.sub(r"<[^>]+>", "", s)
    s = html.unescape(s)
    s = re.sub(r"[ \t\u00a0]+", " ", s)
    s = re.sub(r"\n{3,}", "\n\n", s)
    return s.strip()


def find_latest_mock():
    labels = api("/api/xingce/subLabels/v2") or []
    latest = None
    for lb in labels:
        try:
            d = api("/combine/exercise/getExerciseBriefHistory?categoryId=%s&limit=30&cursor=0"
                    "&routecs=xingce" % lb["id"]).get("data") or {}
        except RuntimeError:
            continue
        for h in d.get("historyItems") or []:
            if "模考" not in (h.get("sheetName") or ""):
                continue
            if (h.get("updatedTime") or 0) > ((latest or {}).get("updatedTime") or 0):
                latest = h
        time.sleep(0.2)
    return latest


def build_payload(meta, qids, chapters, correct_map, sol_map):
    modules = []
    for ch in chapters or []:
        modules += [ch.get("name") or ""] * (ch.get("questionCount") or 0)
    questions = []
    for idx, qid in enumerate(qids):
        q = sol_map.get(qid) or {}
        opts = []
        for acc in q.get("accessories") or []:
            if acc.get("type") in (101, 102):
                opts = [{"key": chr(65 + j), "text": text(o)} for j, o in enumerate(acc.get("options") or [])]
                break
        ca = q.get("correctAnswer") or {}
        try:
            ans = chr(65 + int(ca.get("choice"))) if ca.get("choice") is not None else ""
        except (TypeError, ValueError):
            ans = ""
        correct = correct_map.get(qid)
        questions.append({
            "qid": qid,
            "index": idx + 1,
            "module": modules[idx] if idx < len(modules) else "",
            "stem": text(q.get("content")),
            "material": text(q.get("material")),
            "options": opts,
            "answer": ans,
            "explanation": text(q.get("solution")),
            "source": q.get("source") or "",
            "knowledge": [k.get("name") for k in (q.get("keypoints") or [])],
            "correct": correct,
        })
    payload = dict(meta)
    payload["chapters"] = chapters
    payload["questions"] = questions
    return payload


SOLUTIONS_CACHE = DATA_DIR / "solutions_cache.json"


def _load_sol_cache():
    try:
        return json.loads(SOLUTIONS_CACHE.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def _save_sol_cache(cache):
    SOLUTIONS_CACHE.write_text(json.dumps(cache, ensure_ascii=False), encoding="utf-8")


def fetch_solutions(qids, on_batch=None, max_wait_hours=4):
    """拉解析。粉笔对 /api/xingce/solutions 限流（403 频率过高），所以：
    1) 已拉过的题走磁盘缓存，绝不重复请求；
    2) 小批量、慢节奏；
    3) 被限流就等 10 分钟再试，直到拉完或超过 max_wait_hours。
    on_batch(cache)：每批成功后回调，便于先把已到手的题落库。"""
    cache = _load_sol_cache()
    missing = [q for q in qids if str(q) not in cache]
    print("  解析缓存 %d 题，待拉 %d 题" % (len(cache), len(missing)), flush=True)
    deadline = time.time() + max_wait_hours * 3600
    for i in range(0, len(missing), 10):
        chunk = missing[i:i + 10]
        attempt = 0
        while True:
            try:
                sols = api("/api/xingce/solutions?ids=" + "%2C".join(map(str, chunk)))
                for q in sols:
                    cache[str(q.get("id"))] = q
                _save_sol_cache(cache)
                print("  [%s] 解析进度 %d/%d" % (time.strftime("%H:%M:%S"),
                      min(i + 10, len(missing)), len(missing)), flush=True)
                if on_batch:
                    on_batch(cache)
                break
            except RuntimeError as e:
                if "403" not in str(e):
                    raise
                if time.time() > deadline:
                    print("  限流超过 %d 小时，先停下" % max_wait_hours, flush=True)
                    return {int(k): v for k, v in cache.items() if int(k) in set(qids)}
                attempt += 1
                print("  [%s] 限流，等 600s 重试（第 %d 次）…" % (
                    time.strftime("%H:%M:%S"), attempt), flush=True)
                time.sleep(600)
        time.sleep(3)
    return {int(k): v for k, v in cache.items() if int(k) in set(qids)}


def jam_key(jam_id):
    """模考历史接口每场都带 combineKey，可直接当解析页的 key 用。"""
    try:
        data = (api("/api/xingce/jammy/label/history") or {}).get("data") or {}
    except RuntimeError:
        return ""
    for it in data.get("jamBriefReportList") or []:
        if it.get("jamId") == jam_id and it.get("combineKey"):
            return it["combineKey"]
    return ""


def fill_user_answers(questions, key):
    """解析接口的 userAnswers 里有本人所选选项，按题目 ID 补回 userAnswer。"""
    params = "format=html&routecs=xingce&kav=125&av=127&hav=125&apcid=0&gav=2"
    data = (api("/combine/exercise/getSolution?key=%s&%s" % (key, params)) or {}).get("data") or {}
    by_id = {}
    for v in (data.get("userAnswers") or {}).values():
        if v.get("id") is not None:
            by_id[int(v["id"])] = v
    hit = 0
    for q in questions:
        v = by_id.get(int(q.get("qid") or 0))
        if not v:
            continue
        hit += 1
        ch = (v.get("answer") or {}).get("choice")
        try:
            q["userAnswer"] = chr(65 + int(ch)) if ch not in (None, "") else ""
        except (TypeError, ValueError):
            q["userAnswer"] = ""
        if isinstance(v.get("time"), (int, float)):
            q["answerTime"] = v["time"]
    return hit


def fetch_jam(jam_id):
    """模考大赛：按场次 ID 取本人报告 + 题目解析。"""
    data = (api("/api/xingce/jammy/%s/report" % jam_id) or {}).get("data") or {}
    rep = data.get("report") or {}
    if not rep.get("answerCount"):
        raise RuntimeError("场次 %s 没有你的作答记录" % jam_id)
    qids = [a["questionId"] for a in rep.get("answers") or []]
    sol_map = fetch_solutions(qids)
    correct_map = {a["questionId"]: a.get("correct") for a in rep.get("answers") or []}
    meta = {
        "jamId": jam_id,
        "jamName": rep.get("jamName"),
        "name": rep.get("jamName"),
        "position": data.get("position"),
        "score": rep.get("score"),
        "fullMark": rep.get("fullMark"),
        "scoreRank": rep.get("scoreRank"),
        "answerCount": rep.get("answerCount"),
        "elapsedTime": rep.get("elapsedTime"),
        "presetTime": rep.get("presetTime"),
        "createdTime": rep.get("createdTime"),
        "difficulty": rep.get("difficulty"),
        "jamStat": rep.get("jamStat"),
        "shareUrl": rep.get("shareUrl"),
        "questionCount": rep.get("questionCount"),
        # 官方知识点树（带层级与每题用时），比从解析里拆知识点更准
        "keypointTree": rep.get("keypoints") or [],
    }
    payload = build_payload(meta, qids, rep.get("chapters"), correct_map, sol_map)
    # 报告接口只有对错，解析接口才有了你勾的选项；有 key 就顺手补上
    key = jam_key(jam_id)
    if key:
        payload["_solutionKey"] = key
        fill_user_answers(payload["questions"], key)
    out = DATA_DIR / ("mock_jam_%s.json" % jam_id)
    out.write_text(json.dumps(payload, ensure_ascii=False, indent=1), encoding="utf-8")
    return payload, out


def fetch(exercise_id):
    ex = api("/api/xingce/exercises/%s" % exercise_id)
    if not ex or "sheet" not in ex:
        raise RuntimeError("未取到练习: %s" % ex)
    report = api("/api/xingce/exercises/%s/report/v2" % exercise_id)
    sheet = ex["sheet"]
    qids = sheet["questionIds"]
    ua = ex.get("userAnswers") or {}
    correct_map = {a["questionId"]: a.get("correct") for a in report.get("answers") or []}

    meta = {
        "exerciseId": exercise_id,
        "exerciseKey": ex.get("key"),
        "name": sheet.get("name") or report.get("name"),
        "paperId": sheet.get("paperId"),
        "createdTime": ex.get("createdTime"),
        "updatedTime": ex.get("updatedTime"),
        "client": ex.get("client"),
        "questionCount": sheet.get("questionCount"),
        "score": report.get("score"),
        "fullMark": report.get("fullMark"),
        "correctCount": report.get("correctCount"),
        "elapsedTime": report.get("elapsedTime"),
        "paperAverageScore": report.get("paperAverageScore"),
        "paperScoreRank": report.get("paperScoreRank"),
    }
    out = DATA_DIR / ("mock_%s.json" % exercise_id)
    wrong = [q for q in qids if not correct_map.get(q)]

    def _build_and_save(sol_map):
        payload = build_payload(meta, qids, report.get("chapters"), correct_map, sol_map)
        # 练习详情里带本人所选答案，补回题目上
        ua_map = {}
        for v in ua.values():
            if isinstance(v, dict):
                ua_map[v.get("questionId")] = v.get("answer") or {}
        for q in payload["questions"]:
            mine = (ua_map.get(q["qid"]) or {}).get("choice")
            try:
                q["userAnswer"] = chr(65 + int(mine)) if mine is not None else ""
            except (TypeError, ValueError):
                q["userAnswer"] = ""
        out.write_text(json.dumps(payload, ensure_ascii=False, indent=1), encoding="utf-8")
        return payload

    # 配额紧张时先保错题：错题排前面，每拉完一批就落库一次（先让卷子能看、能复盘）
    order = wrong + [q for q in qids if q not in set(wrong)]
    done = {"flag": False}

    def _on_batch(cache):
        if done["flag"]:
            return
        if all(str(q) in cache for q in wrong):
            done["flag"] = True
            _build_and_save({int(k): v for k, v in cache.items()})
            print("  ✓ 错题解析已齐，卷子已可用", flush=True)

    sol_map = fetch_solutions(order, on_batch=_on_batch)
    # 一条解析都没拉到就别写文件，否则会生成一张只有题号、没有题干/选项的空卷
    if not sol_map:
        raise RuntimeError("解析接口仍被限流，本次未写入任何数据")
    payload = _build_and_save(sol_map)
    return payload, out


def known_jam_ids():
    """本地已入库的模考大赛场次 ID。"""
    ids = set()
    for p in DATA_DIR.glob("mock_jam_*.json"):
        m = re.search(r"mock_jam_(\d+)\.json$", p.name)
        if m:
            ids.add(int(m.group(1)))
    return ids


def discover_jams(span=40):
    """从本地最大场次往后探，返回所有「有本人作答」且未入库的场次（按 ID 升序）。

    粉笔的 jamId 不是严格 +1（一周一期但中间夹别的考试），实测每期大约 +3，
    所以只能逐个试 report 接口，靠 report.answerCount 判断这场是不是本人做过的。
    """
    known = known_jam_ids()
    if not known:
        return []
    # 从本地最早的场次往后全扫一遍（跳过已入库的），这样中间漏掉的期次也能补上
    start = min(known) + 1
    hits = []
    for jam in range(start, max(known) + span + 1):
        if jam in known:
            continue
        try:
            d = api("/api/xingce/jammy/%s/report" % jam)
        except RuntimeError:
            continue
        rep = ((d or {}).get("data") or {}).get("report") or {}
        if rep.get("answerCount"):
            hits.append({"jamId": jam, "name": rep.get("jamName"),
                         "score": rep.get("score"), "createdTime": rep.get("createdTime")})
        time.sleep(0.15)
    return hits


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("exercise_id", nargs="?")
    ap.add_argument("--jam", type=int, help="模考大赛场次 ID，例如 3529")
    ap.add_argument("--new", action="store_true",
                    help="自动探测本地最新场次之后还没入库的模考，全部拉下来")
    ap.add_argument("--span", type=int, default=40, help="--new 时往后探多少个 ID（默认 40）")
    ap.add_argument("--dry", action="store_true", help="只列出待拉取场次，不下载")
    args = ap.parse_args()

    if args.new:
        todo = discover_jams(args.span)
        if not todo:
            print("没有新场次：本地已是最新（已知 %s）"
                  % (sorted(known_jam_ids()) or "无"))
            return 0
        print("发现 %d 个未入库场次：" % len(todo))
        for t in todo:
            ts = time.strftime("%Y-%m-%d", time.localtime((t["createdTime"] or 0) / 1000)) if t["createdTime"] else "?"
            print("  %s  %-40s %s 分  %s" % (t["jamId"], (t["name"] or "")[:40], t["score"], ts))
        if args.dry:
            return 0
        failed = []
        for t in todo:
            try:
                payload, out = fetch_jam(t["jamId"])
                qs = payload["questions"]
                print("  ✓ %s 题量 %d 有解析 %d 得分 %s 答对 %s → %s"
                      % (t["jamId"], len(qs), sum(1 for q in qs if q["explanation"]),
                         payload.get("score"), payload.get("correctCount"), out.name))
            except RuntimeError as e:
                failed.append((t["jamId"], str(e)[:120]))
                print("  ✗ %s 失败：%s" % (t["jamId"], str(e)[:120]))
        if failed:
            print("失败 %d 个：%s" % (len(failed), failed))
            return 1
        return 0

    if args.jam:
        payload, out = fetch_jam(args.jam)
        mode = "模考大赛 %s" % args.jam
    else:
        if args.exercise_id:
            eid = args.exercise_id
        else:
            h = find_latest_mock()
            if not h:
                print("历史记录中没有找到模考，请用 exerciseId 或 --jam 指定")
                return 1
            eid = h["exerciseId"]
            print("最近模考:", h["sheetName"], time.strftime("%Y-%m-%d", time.localtime(h["updatedTime"] / 1000)))
        payload, out = fetch(eid)
        mode = "练习 %s" % eid

    qs = payload["questions"]
    print(mode, "|", payload["name"])
    print("题量:", len(qs), "有解析:", sum(1 for q in qs if q["explanation"]),
          "有答案:", sum(1 for q in qs if q["answer"]), "有选项:", sum(1 for q in qs if q["options"]),
          "有我选的:", sum(1 for q in qs if q.get("userAnswer")))
    print("得分:", payload.get("score"), "/", payload.get("fullMark"),
          "答对:", payload.get("correctCount") or sum(1 for q in qs if q["correct"]))
    print("保存:", out)
    return 0


if __name__ == "__main__":
    sys.exit(main())
