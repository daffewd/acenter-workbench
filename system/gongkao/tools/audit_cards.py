# -*- coding: utf-8 -*-
"""审计已生成错题卡：是否还有空模板 / 占位符 / 笼统步骤。"""
import json
import re
import urllib.request

BAD = re.compile(
    r"（公式图）|\(公式图\)|公式图|分别为\s*[：:]?\s*$|，\s+(?:元|台|件|%|亿元)"
    r"|（\s*）|\(\s*\)|待补|暂无"
)
ELL = re.compile(r"……|\.\.\.")
GENERIC = re.compile(
    r"解析的落点是|每一项都算出来|先确认份数|定位→列式|必须把每一项都算出来"
)
WEAK = re.compile(r"重新理解|等等，|算错了|与选项不符|重新审题|需检查")


def text_of(v):
    if isinstance(v, str):
        return v
    if isinstance(v, dict):
        return v.get("d") or v.get("text") or ""
    return ""


def steps_text(a):
    return [text_of(s) for s in a["method"]["steps"]]


def audit(mid):
    url = "http://127.0.0.1:58014/api/study/mock?id=%s" % mid
    m = json.load(urllib.request.urlopen(url, timeout=300))["mock"]
    print("########", mid, m["name"], "错题", m.get("wrongCount"),
          "pending", m.get("stepsPending"))
    total = 0
    for q in m["questions"]:
        if q.get("correct") is not False:
            continue
        total += 1
        a = q["analysis"]
        hits = []

        def chk(tag, arr):
            for t in arr:
                t = text_of(t)
                if t and BAD.search(t):
                    hits.append((tag, BAD.search(t).group(0), t[:80]))
                elif t and GENERIC.search(t):
                    hits.append((tag + "/泛", GENERIC.search(t).group(0), t[:80]))
                elif t and ELL.search(t):
                    hits.append((tag + "/省略", ELL.search(t).group(0), t[:60]))

        chk("做法", steps_text(a))
        _all = " ".join(steps_text(a))
        _w = WEAK.search(_all)
        if _w:
            hits.append(("做法/自相矛盾", _w.group(0), _all[:80]))
        chk("速算", (a.get("fast") or {}).get("steps") or [])
        chk("依据", [text_of(s) for s in a["steps"]])
        chk("正确依据", [a.get("rightReason") or ""])
        chk("错因", [a.get("wrongReason") or "", a.get("yourNote") or ""])
        chk("排除", [d["note"] for d in a["distractors"]])
        if not a["method"].get("concrete"):
            hits.append(("未生成具体步骤", "", ""))
        if q["module"] in ("资料分析", "数量关系"):
            txt = " ".join(steps_text(a))
            if len(re.findall(r"\d", txt)) < 12:
                hits.append(("数字偏少", str(len(re.findall(r"\d", txt))), ""))
        # 正确答案依据 与 排除项 整段重复
        rr = re.sub(r"\s+", "", a.get("rightReason") or "")
        dup = [d["key"] for d in a["distractors"]
               if rr and re.sub(r"\s+", "", d["note"]) == rr]
        if dup:
            hits.append(("依据重复", ",".join(dup), ""))
        if hits:
            print("--", q["index"], q["module"], q["qid"])
            for tag, kw, snip in hits[:6]:
                print("     %-8s %-10s %s" % (tag, kw, snip))
    print("错题总数", total, "\n")


if __name__ == "__main__":
    for mid in (4346772777, 4344803007):
        audit(mid)
