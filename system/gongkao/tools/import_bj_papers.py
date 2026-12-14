# -*- coding: utf-8 -*-
"""导入「北京市考真题」（行测）→ data/gongkao/study/questions.jsonl

数据源
------
`ProfessorZhi/gwy-zhenti`（申论同步 sync_shenlun.py 已经在用同一个仓库，这里复用它的清单口径）
- catalog/manifest.jsonl：每行一卷，字段 area / year / subject / path / declared_questions / has_answer_content
- 单卷 .md：YAML frontmatter + `## 第 N 题　<sub>qid x</sub>` + `- **A**. …` + `<details>` 里的参考答案与解析
- 材料型题目（资料分析/综合分析）用 `### 材料 1（第10、11题共用）` 单独成块，标题里写明共用题号

为什么单独一个 importer 而不是塞进 sync_study.py
- sync_study 的解析器是给 ERRRC 那套「按模块拆成 N 个 md」写的：一个文件只有一个模块，
  题目在 `## 1.` 这种标题下。ProfessorZhi 是「一卷一个文件、没有模块标签」，
  模块只能靠题号区间猜 —— 那不叫数据，叫猜。所以这里 **module 统一记「行测」**，
  真正的分组靠 paper（卷名），前端按「地区 + 卷名」筛。
- 只写新行，不动 ERRRC 已入库的题（按 id 合并，重复跑幂等）。

产物
----
data/gongkao/study/questions.jsonl  合并写入（region=北京）
data/gongkao/study/bj_papers.json   本次导入的卷宗清单（卷名/年份/题数/可用题数）

用法
----
  python tools/import_bj_papers.py                 # 全量（2008–2026）
  python tools/import_bj_papers.py --years 2025,2026
  python tools/import_bj_papers.py --dry           # 只解析不入库，打印统计
"""
import argparse
import json
import os
import re
import sys
import time
import urllib.parse
import urllib.request
from concurrent.futures import ThreadPoolExecutor

ROOT = os.path.abspath(os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "..", ".."))
STUDY_DIR = os.path.join(ROOT, "data", "gongkao", "study")
QUESTIONS_PATH = os.path.join(STUDY_DIR, "questions.jsonl")
PAPERS_PATH = os.path.join(STUDY_DIR, "bj_papers.json")
MANIFEST_CACHE = os.path.join(STUDY_DIR, "gwy_zhenti_manifest.jsonl")

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import sync_study as S                                            # noqa: E402

REPO = "ProfessorZhi/gwy-zhenti"
# jsdelivr 放在最前：raw.githubusercontent 在部分网络下回 200 + 0 字节（空 body），
# 看 status 会误判成「仓库没了」。
RAW_MIRRORS = [
    "https://cdn.jsdelivr.net/gh/%s@main/%%s" % REPO,
    "https://ghfast.top/https://raw.githubusercontent.com/%s/main/%%s" % REPO,
    "https://raw.githubusercontent.com/%s/main/%%s" % REPO,
]
UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/122.0 Safari/537.36")

# 两代格式都要认：
#   新（2024+）：`## 第 N 题　<sub>qid x</sub>`、选项 `- **A**. xxx`、材料 `### 材料 N（第10、11题共用）`
#   旧（2008–2023）：`### 第 N 题`、选项 `A. xxx`、材料 `## 材料 N` + 正文里写「阅读之后回答41-45题」
Q_HEAD_RE = re.compile(r"^#{2,3}\s*第\s*(\d+)\s*题[　 ]*(?:<sub>\s*qid\s*(\d+)\s*</sub>)?\s*$", re.M)
MAT_HEAD_RE = re.compile(r"^#{2,3}\s*材料\s*(\d+)\s*(?:（([^）]*)）)?\s*$", re.M)
# 选项必须是 `A.` / `A．` / `- **A**.`；**不能**放 `A、` —— 题干里「A、B两条生产线…」这种
# 句子会被误当选项，整题就废了（2025 卷第 32、34 题踩过）。
OPT_RE = re.compile(r"^(?:-\s*)?(?:\*\*)?([A-D])(?:\*\*)?\s*[.．]\s*(.+)$")
ANS_HEAD_RE = re.compile(r"\*\*参考答案[^*]*\*\*")
EXP_HEAD_RE = re.compile(r"\*\*解析\*\*")
KP_RE = re.compile(r"\*\*考点\*\*[：:]\s*(.+)")
SRC_LINE_RE = re.compile(r"^\*\*(来源|考点)\*\*[：:].*$", re.M)
# 概览表：`| 常识判断 | 35 | 1–35 |` → 题号区间反推模块
RANGE_ROW_RE = re.compile(r"^\|\s*([^|*]+?)\s*\|\s*\d+\s*\|\s*(\d+)\s*[-–—~至]\s*(\d+)\s*\|", re.M)


def _log(msg):
    print(msg, flush=True)


def _get(path, timeout=45, retries=3):
    """按镜像顺序取文本；空 body 也当失败重试（见文件头说明）。"""
    err = None
    for attempt in range(retries):
        for tpl in RAW_MIRRORS:
            url = tpl % urllib.parse.quote(path)
            try:
                req = urllib.request.Request(url, headers={
                    "User-Agent": UA, "Accept": "text/plain,*/*"})
                with urllib.request.urlopen(req, timeout=timeout) as r:
                    data = r.read()
                if not data:
                    err = "空响应 %s" % url
                    continue
                return data.decode("utf-8", "replace")
            except Exception as e:                                # noqa: BLE001
                err = e
        if attempt + 1 < retries:
            time.sleep(1.5 * (attempt + 1))
    raise RuntimeError("拉取失败 %s：%s" % (path, err))


def load_manifest():
    """清单 1.5MB，缓存本地；--refresh 才重新拉。"""
    if os.path.isfile(MANIFEST_CACHE) and \
            time.time() - os.path.getmtime(MANIFEST_CACHE) < 86400 * 7:
        rows = []
        with open(MANIFEST_CACHE, encoding="utf-8") as f:
            for line in f:
                line = line.strip()
                if line:
                    rows.append(json.loads(line))
        return rows
    text = _get("catalog/manifest.jsonl", timeout=60)
    os.makedirs(STUDY_DIR, exist_ok=True)
    with open(MANIFEST_CACHE, "w", encoding="utf-8", newline="") as f:
        f.write(text)
    return [json.loads(l) for l in text.splitlines() if l.strip()]


def _front_meta(text):
    """YAML frontmatter（简单 key: "value" / [a, b]）→ dict。"""
    if not text.startswith("---"):
        return {}
    end = text.find("\n---", 3)
    if end < 0:
        return {}
    meta = {}
    for line in text[3:end].splitlines():
        if ":" not in line or line.startswith(" "):
            continue
        k, v = line.split(":", 1)
        v = v.strip()
        if v[:1] == '"' and v[-1:] == '"':
            v = v[1:-1]
        meta[k.strip()] = v
    return meta


def _clean(fragment, page=""):
    """md 片段 → 纯文本：图片下载到本地留成 ![](/bankimg/…)，其余去标记。"""
    s = S._keep_images(fragment, page, "all")
    s = s.replace("**", "")
    s = re.sub(r"<[^>]+>", "", s)
    s = s.replace("\u3000", " ").replace("\u00a0", " ")
    s = re.sub(r"[ \t]+", " ", s)
    s = re.sub(r"\n\s*\n+", "\n", s)
    return s.strip()


def _module_ranges(text):
    """概览表的「模块 | 题量 | 题号区间」→ [(起, 止, 模块名)]。没有就返回空。"""
    out = []
    for m in RANGE_ROW_RE.finditer(text):
        name = m.group(1).replace("**", "").strip()
        if not name or name in ("题型模块", "合计"):
            continue
        a, b = int(m.group(2)), int(m.group(3))
        if a <= b:
            out.append((a, b, name))
    return out


def _module_of(num, ranges):
    for a, b, name in ranges:
        if a <= num <= b:
            return name
    return ""


def parse_paper(text, rel_path, meta):
    """一卷 md → 题目行列表。材料按「共用题号」精确挂到题上，不靠题干顺序猜。"""
    year = meta.get("年份") or ""
    paper_type = meta.get("卷型") or ""
    h1 = re.search(r"^#\s+(.+)$", text, re.M)
    title = (meta.get("试卷") or (h1.group(1).strip() if h1 else "") or
             os.path.splitext(os.path.basename(rel_path))[0])
    ranges = _module_ranges(text)

    # 材料：题号集合 → 文本
    mat_by_num = {}
    mat_heads = list(MAT_HEAD_RE.finditer(text))
    for i, mh in enumerate(mat_heads):
        nxt = mat_heads[i + 1].start() if i + 1 < len(mat_heads) else len(text)
        body_end = Q_HEAD_RE.search(text, mh.end())
        body = text[mh.end(): min(body_end.start() if body_end else nxt, nxt)]
        clean = _clean(body, rel_path)
        if len(re.sub(r"!\[[^\]]*\]\([^)]*\)", "", clean).replace("[图片]", "").strip()) < 20:
            continue                       # 纯图材料，挂上去也没用
        nums = [int(x) for x in re.findall(r"(\d+)\s*题", mh.group(2) or "")]
        if not nums:
            # 旧格式：题干正文里写「阅读之后回答41-45题」
            head_txt = text[mh.start(): (body_end.start() if body_end else nxt)]
            for a, b in re.findall(r"(\d+)\s*[-–—~至]\s*(\d+)\s*题", head_txt[:400]):
                nums.extend(range(int(a), int(b) + 1))
        for n in nums:
            mat_by_num[n] = clean[:4000]

    heads = list(Q_HEAD_RE.finditer(text))
    out = []
    for idx, hm in enumerate(heads):
        start = hm.end()
        end = heads[idx + 1].start() if idx + 1 < len(heads) else len(text)
        block = text[start:end]
        # 下一段的材料标题要切掉，否则会混进上一题
        cut = MAT_HEAD_RE.search(block)
        if cut:
            block = block[:cut.start()]
        num = int(hm.group(1))
        qid = hm.group(2) or ""

        options = []
        stem_lines = []
        for line in block.splitlines():
            s = line.strip()
            if not s:
                continue
            if s.startswith("<details") or ANS_HEAD_RE.search(s):
                break
            om = OPT_RE.match(s)
            if om:
                options.append({"key": om.group(1), "text": _clean(om.group(2), rel_path)})
            elif not options:
                stem_lines.append(s)
        stem = _clean("\n".join(stem_lines), rel_path)

        ans = ""
        am = ANS_HEAD_RE.search(block)
        exp = ""
        kp = KP_RE.search(block)
        knowledge = kp.group(1).strip() if kp else ""
        if am:
            rest = block[am.end():]
            dm = re.search(r"</details>", rest)
            inner = rest[:dm.start()] if dm else rest
            em = EXP_HEAD_RE.search(inner)
            head_part = inner[:em.start()] if em else inner
            letter = re.findall(r"(?m)^\s*([A-D]{1,4})\s*$", head_part)
            if not letter:
                letter = re.findall(r"正确答案[：:]\s*([A-D]{1,4})", inner)
            ans = letter[0] if letter else ""
            if em:
                exp = _clean(SRC_LINE_RE.sub("", inner[em.end():]), rel_path)
                exp = re.sub(r"^\s*答案与解析\s*", "", exp).strip()

        if not stem or len(options) < 2 or not ans:
            continue
        multi = len(ans) > 1
        text_opts = [o["text"].replace("[图片]", "").strip() for o in options]
        # 现有答题 UI 是单选（study_engine 判分只看 answer 的首字母），多选答案（ACD）
        # 放进去必然被判错 → 仍保留在题库里并打 multi 标记，但不进抽题池。
        usable = (not multi
                  and len(stem.replace("[图片]", "").strip()) >= 4
                  and sum(1 for t in text_opts if t) >= 2)

        out.append({
            "id": "bjzt:%s#%d" % (rel_path, num),
            "qid": qid,
            "paper": title,
            "region": "北京",
            "year": year,
            "module": _module_of(num, ranges) or "行测",
            "knowledge": knowledge,
            "stem": stem,
            "material": mat_by_num.get(num, ""),
            "options": options,
            "answer": ans,
            "multi": multi,
            "explanation": exp,
            "usable": usable,
            "source": "北京市考真题(gwy-zhenti)",
            "source_url": "https://cdn.jsdelivr.net/gh/%s@main/%s" % (REPO, urllib.parse.quote(rel_path)),
            "paper_type": paper_type,
        })
    return out


def _load_jsonl(path):
    rows = []
    if not os.path.isfile(path):
        return rows
    with open(path, encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if line:
                try:
                    rows.append(json.loads(line))
                except ValueError:
                    continue
    return rows


def _write_jsonl(path, rows):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        for row in rows:
            f.write(json.dumps(row, ensure_ascii=False, separators=(",", ":")) + "\n")
    os.replace(tmp, path)


def main():
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    except Exception:                                             # noqa: BLE001
        pass
    ap = argparse.ArgumentParser(description="导入北京市考行测真题")
    ap.add_argument("--years", default="", help="年份，逗号分隔；空 = 全部")
    ap.add_argument("--dry", action="store_true", help="只解析不入库")
    args = ap.parse_args()

    want = [y.strip() for y in args.years.split(",") if y.strip()]
    S.use_repo(REPO)                     # 图片也从这个仓库下，落到 app/gongkao/bankimg
    man = load_manifest()
    rows = [r for r in man
            if r.get("area") == "北京" and r.get("subject") == "行测"
            and (not want or str(r.get("year")) in want)]
    rows.sort(key=lambda r: (str(r.get("year")), str(r.get("path"))))
    _log("北京行测卷：%d 个（年份 %s）" % (len(rows), ",".join(want) or "全部"))

    def work(r):
        path = r.get("path") or ""
        try:
            text = _get(path)
        except Exception as e:                                    # noqa: BLE001
            _log("  [失败] %s：%s" % (path, e))
            return [], None
        meta = _front_meta(text)
        qs = parse_paper(text, path, meta)
        _log("  %s → %d 题（声明 %s，可用 %d）" % (
            path, len(qs), r.get("declared_questions"),
            sum(1 for q in qs if q["usable"])))
        return qs, {"path": path, "title": meta.get("试卷") or path,
                    "year": meta.get("年份"), "paper_type": meta.get("卷型"),
                    "questions": len(qs), "usable": sum(1 for q in qs if q["usable"]),
                    "declared": r.get("declared_questions")}

    all_q, papers = [], []
    with ThreadPoolExecutor(max_workers=6) as ex:
        for qs, info in ex.map(work, rows):
            all_q.extend(qs)
            if info:
                papers.append(info)

    usable = sum(1 for q in all_q if q["usable"])
    _log("合计 %d 题（可用 %d，%d 卷）" % (len(all_q), usable, len(papers)))
    if args.dry:
        for p in papers[:5]:
            _log("  样例：%s" % json.dumps(p, ensure_ascii=False))
        # 抽两条带材料的看看挂得对不对
        mats = [q for q in all_q if q["material"]]
        for q in (mats[:1] + all_q[:1]):
            _log("  --- %s | ans=%s | 材料 %d 字 | 选项 %d" % (
                q["paper"], q["answer"], len(q["material"]), len(q["options"])))
            _log("      stem: %s" % q["stem"][:90].replace("\n", " "))
            _log("      opts: %s" % " / ".join("%s.%s" % (o["key"], o["text"][:18]) for o in q["options"]))
            _log("      exp : %s" % q["explanation"][:80].replace("\n", " "))
        return

    prev = _load_jsonl(QUESTIONS_PATH)
    by_id = {q.get("id"): q for q in prev}
    before = len(by_id)
    for q in all_q:
        by_id[q["id"]] = q
    _write_jsonl(QUESTIONS_PATH, list(by_id.values()))
    with open(PAPERS_PATH, "w", encoding="utf-8", newline="") as f:
        json.dump({"at": time.strftime("%Y-%m-%d %H:%M"), "papers": papers},
                  f, ensure_ascii=False, indent=1)
    _log("入库完成：题库 %d → %d 题（本次新增/更新 %d 题）"
         % (before, len(by_id), len(all_q)))


if __name__ == "__main__":
    main()
