# -*- coding: utf-8 -*-
"""备考资料 / 行测题库同步（纯标准库，只读公开页面）。

数据源
------
1) 粉笔备考资料：https://m.fenbi.com/page/exams-preparation-materials-list/{分类}?page=N
   - 12 时政热点 / 178 行测小讲堂 / 181 申论小讲堂 / 177 公基小讲堂 …
   - 列表页与详情页都是服务端渲染，直接抓 HTML 即可，无需登录
2) 行测真题（开源仓库 ERRRC/xingcezhenti，2016–2026 国考 + 省考）
   - 按模块分目录，每套卷一个 Markdown，题干 / 选项 / 答案 / 官方解析齐全

产物（data/gongkao/study/）
- materials.jsonl   文章（id / 分类 / 标题 / 日期 / 正文段落 / 原文链接）
- questions.jsonl   题目（id / 试卷 / 地区 / 年份 / 模块 / 题干 / 选项 / 答案 / 解析）
- sync_meta.json    上次同步时间与数量

用法
----
  python tools/sync_study.py                        # 默认：粉笔三个分类各 2 页 + 2026 行测
  python tools/sync_study.py --fenbi-pages 5        # 多拉几页文章
  python tools/sync_study.py --gwy-years 2026,2025  # 多拉一年真题
  python tools/sync_study.py --skip-fenbi           # 只拉题库
"""
import argparse
import hashlib
import html as _html
import json
import os
import re
import sys
import time
import urllib.parse
import urllib.request
from concurrent.futures import ThreadPoolExecutor

BASE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))     # system/gongkao
ROOT = os.path.dirname(os.path.dirname(BASE))                          # gongzuotai
STUDY_DIR = os.path.join(ROOT, "data", "gongkao", "study")
MATERIALS_PATH = os.path.join(STUDY_DIR, "materials.jsonl")
QUESTIONS_PATH = os.path.join(STUDY_DIR, "questions.jsonl")
META_PATH = os.path.join(STUDY_DIR, "sync_meta.json")
# 题目配图（统计表、柱状图）落到前端目录，走 /bankimg/ 静态访问，不依赖外网
IMG_DIR = os.path.join(ROOT, "app", "gongkao", "bankimg")
IMG_PREFIX = "/bankimg/"
IMG_EXT = (".png", ".jpg", ".jpeg", ".gif", ".webp", ".bmp")

FENBI_LIST = "https://m.fenbi.com/page/exams-preparation-materials-list/%d?page=%d"
FENBI_DETAIL = "https://m.fenbi.com%s"
FENBI_CATEGORIES = {
    12: "时政热点",
    178: "行测小讲堂",
    181: "申论小讲堂",
    177: "公基小讲堂",
    164: "爱听干货",
}
GWY_REPO = "ERRRC/xingcezhenti"
# raw.githubusercontent 偶发连接重置，失败后依次换公开镜像
GWY_SOURCES = [
    "https://raw.githubusercontent.com/%s/main/%%s" % GWY_REPO,
    "https://ghfast.top/https://raw.githubusercontent.com/%s/main/%%s" % GWY_REPO,
    "https://gh-proxy.com/https://raw.githubusercontent.com/%s/main/%%s" % GWY_REPO,
    "https://ghproxy.net/https://raw.githubusercontent.com/%s/main/%%s" % GWY_REPO,
]
GWY_MODULES = [
    "01-政治理论", "02-常识判断", "03-言语理解与表达",
    "04-数量关系", "05-判断推理", "06-资料分析",
]
UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/122.0 Safari/537.36")


def use_repo(repo):
    """切换题库仓库：新题在 ERRRC/xingcezhenti，早期的北京/上海老卷在 ProfessorZhi/gwy-zhenti。"""
    global GWY_REPO, GWY_SOURCES
    GWY_REPO = repo
    GWY_SOURCES = [
        "https://ghfast.top/https://raw.githubusercontent.com/%s/main/%%s" % repo,
        "https://gh-proxy.com/https://raw.githubusercontent.com/%s/main/%%s" % repo,
        "https://ghproxy.net/https://raw.githubusercontent.com/%s/main/%%s" % repo,
    ]


def _log(msg):
    print(msg, flush=True)


def _get(url, timeout=30, retries=3):
    """GET 文本；失败退避重试。"""
    last = None
    for i in range(retries):
        try:
            req = urllib.request.Request(url, headers={
                "User-Agent": UA,
                "Accept": "text/html,application/json,text/plain,*/*",
                "Referer": "https://m.fenbi.com/" if "fenbi" in url else "https://github.com/",
            })
            with urllib.request.urlopen(req, timeout=timeout) as r:
                data = r.read()
            return data.decode("utf-8", "replace")
        except Exception as e:                                    # noqa: BLE001
            last = e
            if i + 1 < retries:
                time.sleep(1.2 * (i + 1))
    raise RuntimeError("请求失败 %s：%s" % (url, last))


def _get_any(urls, timeout=40):
    """按顺序尝试多个镜像，返回第一个成功的结果。"""
    err = None
    for u in urls:
        try:
            return _get(u, timeout=timeout, retries=2)
        except Exception as e:                                    # noqa: BLE001
            err = e
    raise RuntimeError("所有镜像均失败：%s" % err)


def _plain(fragment):
    """HTML 片段 → 纯文本（保留段落内换行，压缩多余空白）。"""
    text = re.sub(r"<(script|style)[^>]*>.*?</\1>", "", fragment, flags=re.S | re.I)
    text = re.sub(r"<br\s*/?>", "\n", text, flags=re.I)
    text = re.sub(r"</(p|div|li|h\d)>", "\n", text, flags=re.I)
    text = re.sub(r"<[^>]+>", "", text)
    text = _html.unescape(text)
    text = text.replace("\u00a0", " ").replace("\u3000", " ")
    text = re.sub(r"[ \t]+", " ", text)
    text = re.sub(r"\n\s*\n+", "\n", text)
    return text.strip()


def _load_jsonl(path):
    out = []
    if not os.path.isfile(path):
        return out
    with open(path, encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if line:
                try:
                    out.append(json.loads(line))
                except ValueError:
                    continue
    return out


def _write_jsonl(path, rows):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        for row in rows:
            f.write(json.dumps(row, ensure_ascii=False, separators=(",", ":")) + "\n")
    os.replace(tmp, path)


# ------------------------------------------------------------------ 粉笔资料

LIST_ITEM_RE = re.compile(
    r"<a\b([^>]*exam-preparation-materials-article[^>]*)>(.*?)</a>", re.S)
HREF_RE = re.compile(r'href="([^"]+)"')
TITLE_RE = re.compile(r'class="[^"]*article-title"[^>]*>(.*?)</div>', re.S)
SUB_RE = re.compile(r'class="[^"]*article-subtitle"[^>]*>(.*?)</div>', re.S)
TIME_RE = re.compile(r'class="[^"]*time-text"[^>]*>(.*?)</div>', re.S)


def parse_fenbi_list(page_html, cat_id, cat_name):
    items = []
    for m in LIST_ITEM_RE.finditer(page_html):
        attrs, body = m.group(1), m.group(2)
        hm = HREF_RE.search(attrs)
        if not hm:
            continue
        href = hm.group(1)
        dm = re.search(r"/exam-preparation-material-detail/(\d+)/(\d+)", href)
        if not dm or int(dm.group(1)) != cat_id:
            continue
        tm = TITLE_RE.search(body)
        sm = SUB_RE.search(body)
        timem = TIME_RE.search(body)
        items.append({
            "id": "fenbi:%s:%s" % (cat_id, dm.group(2)),
            "source": "粉笔",
            "category": cat_name,
            "category_id": cat_id,
            "title": _plain(tm.group(1)) if tm else "",
            "summary": _plain(sm.group(1)) if sm else "",
            "date": _plain(timem.group(1)) if timem else "",
            "url": "https://m.fenbi.com" + href.split("?")[0],
        })
    return [i for i in items if i["title"]]


def parse_fenbi_detail(page_html, title):
    # 正文容器在 SSR 里位于 <body> 之后；<head> 的 CSS 里也有同名 class，不能从头找
    body_i = page_html.find("<body")
    seg = page_html[body_i if body_i >= 0 else 0:]
    paras = []
    for m in re.finditer(r"<p[^>]*>(.*?)</p>", seg, re.S):
        txt = _plain(m.group(1))
        if not txt:
            continue
        if re.fullmatch(r"[\d一二三四五六七八九十]+[.、]?", txt):   # 小节编号，单独一行没信息量
            continue
        if title and txt.strip().rstrip("-") == title.strip().rstrip("-"):
            continue
        if paras and paras[-1] == txt:
            continue
        paras.append(txt)
    return paras


def sync_fenbi(categories, pages, prev_rows):
    by_id = {r["id"]: r for r in prev_rows}
    total = 0
    for cat_id in categories:
        cat_name = FENBI_CATEGORIES.get(cat_id, "分类%d" % cat_id)
        for page in range(1, pages + 1):
            try:
                page_html = _get(FENBI_LIST % (cat_id, page))
            except Exception as e:                                # noqa: BLE001
                _log("  [跳过] %s 第 %d 页：%s" % (cat_name, page, e))
                continue
            items = parse_fenbi_list(page_html, cat_id, cat_name)
            _log("  粉笔 %s 第 %d 页：%d 篇" % (cat_name, page, len(items)))
            for it in items:
                old = by_id.get(it["id"])
                if old and old.get("content"):
                    old["category"] = cat_name          # 分类表调整后同步修正旧记录
                    continue
                try:
                    detail = _get(FENBI_DETAIL % urllib.parse.urlparse(it["url"]).path)
                    it["content"] = parse_fenbi_detail(detail, it["title"])
                except Exception as e:                            # noqa: BLE001
                    _log("  [跳过] 详情 %s：%s" % (it["title"][:24], e))
                    continue
                if not it["content"]:
                    continue
                it["fetched_at"] = time.strftime("%Y-%m-%d %H:%M")
                by_id[it["id"]] = it
                total += 1
    rows = sorted(by_id.values(), key=lambda r: (r.get("category_id", 0), r.get("date", "")),
                  reverse=True)
    return rows, total


# ------------------------------------------------------------------ 行测题库

FM_RE = re.compile(r"\A---\s*\n(.*?)\n---\s*\n", re.S)
# 资料分析是 `## 材料 N` + `### 第 N 题`，其他模块题目标题是 `## 第 N 题`
HEAD_RE = re.compile(
    r"^(#{2,3})[ \t]*(材料[ \t]*\d+|第\s*(\d+)\s*题[　\s]*(?:<sub>(.*?)</sub>)?)[ \t]*$", re.M)
OPT_RE = re.compile(r"^[-*]\s*\*\*([A-E])\*\*[.．、:：]?\s*(.*)$", re.M)
ANS_RE = re.compile(r"\*\*答案\*\*[：:]\s*([A-Za-z]+)")
EXP_RE = re.compile(r"\*\*官方解析\*\*")


def _img_local(src, page=""):
    """把题目配图下载到 app/gongkao/bankimg，返回 /bankimg/xxx.png；失败返回空串。"""
    src = (src or "").strip()
    if not src:
        return ""
    if src.startswith("//"):
        src = "https:" + src
    if src.startswith("http"):
        ext = os.path.splitext(src.split("?")[0])[1].lower()
        key = src
        urls = [src]
    else:
        ext = os.path.splitext(src)[1].lower()
        key = os.path.normpath(os.path.join(os.path.dirname(page), src)).replace("\\", "/")
        urls = [s % urllib.parse.quote(key) for s in GWY_SOURCES]
    if ext not in IMG_EXT:
        ext = ".png"
    name = hashlib.md5(key.encode("utf-8")).hexdigest()[:20] + ext
    path = os.path.join(IMG_DIR, name)
    if os.path.isfile(path) and os.path.getsize(path) > 0:
        return IMG_PREFIX + name
    for u in urls[:2]:                 # 图片只试两个源，宁可缺图也别把同步卡死
        try:
            req = urllib.request.Request(u, headers={"User-Agent": UA,
                                                     "Referer": "https://github.com/"})
            with urllib.request.urlopen(req, timeout=20) as r:
                data = r.read()
            if not data:
                continue
            os.makedirs(IMG_DIR, exist_ok=True)
            with open(path, "wb") as f:
                f.write(data)
            return IMG_PREFIX + name
        except Exception:                                        # noqa: BLE001
            continue
    return ""


def _keep_images(text, page="", imgs="all"):
    """真实配图（统计表、柱状图）一律留成本地图片。

    imgs="text" 时公式截图仍交回 [图片]，由 study_engine 转成 LaTeX（解析段落用）；
    材料、题干、选项没有 LaTeX 通道，公式图也直接下载成本地图片，避免「配图缺失」。
    """
    tags = list(re.finditer(r"<img[^>]*>", text, flags=re.I))
    if not tags:
        return text
    plan, srcs = [], []
    for m in tags:
        tag = m.group(0)
        sm = re.search(r'src\s*=\s*["\']([^"\']+)', tag, re.I)
        src = sm.group(1) if sm else ""
        is_tex = bool(re.search(r'flag\s*=\s*["\']tex', tag, re.I)) or "公式图" in src
        plan.append((src, is_tex))
        if src and not (is_tex and imgs == "text"):
            srcs.append(src)
    uniq = list(dict.fromkeys(srcs))
    got = {}
    if uniq:                       # 一篇材料里十几张图，串行下载太慢，按批并发
        with ThreadPoolExecutor(max_workers=8) as ex:
            for s, loc in zip(uniq, ex.map(lambda s: _img_local(s, page), uniq)):
                got[s] = loc
    out, last = [], 0
    for m, (src, is_tex) in zip(tags, plan):
        out.append(text[last:m.start()])
        loc = "" if (is_tex and imgs == "text") else got.get(src, "")
        out.append("![图片](%s)" % loc if loc else "[图片]")
        last = m.end()
    out.append(text[last:])
    return "".join(out)


def _clean_md(text, page="", imgs="all"):
    text = _keep_images(text, page, imgs)
    text = re.sub(r"!\[[^\]]*\]\((?!\/bankimg\/)[^)]*\)", "[图片]", text)
    text = re.sub(r"<sub>(.*?)</sub>", r"\1", text)
    text = re.sub(r"<(script|style)[^>]*>.*?</\1>", " ", text, flags=re.S | re.I)
    text = re.sub(r"<[^>]+>", " ", text)
    text = text.replace("✅", "").replace("**", "")
    text = text.replace("&nbsp;", " ")
    text = re.sub(r"[ \t]+", " ", text)
    text = re.sub(r"\n\s*\n+", "\n", text)
    return text.strip()


def _parse_front(text):
    m = FM_RE.match(text)
    if not m:
        return {}
    meta = {}
    for line in m.group(1).splitlines():
        if ":" in line:
            k, v = line.split(":", 1)
            meta[k.strip()] = v.strip().strip('"').strip("'")
    return meta


def parse_md_questions(text, path):
    meta = _parse_front(text)
    paper = meta.get("试卷") or os.path.splitext(os.path.basename(path))[0]
    region = meta.get("地区") or ""
    year = meta.get("年份") or ""
    module = meta.get("模块") or ""
    source_tag = "gwy:%s:%s" % (GWY_REPO, path)

    heads = list(HEAD_RE.finditer(text))
    out = []
    material = ""            # 当前小节共用的材料（资料分析最常见）
    material_img_only = False
    for idx, hm in enumerate(heads):
        start = hm.end()
        end = heads[idx + 1].start() if idx + 1 < len(heads) else len(text)
        block = text[start:end]

        if hm.group(2).startswith("材料"):
            material = _clean_md(block, path)[:4000]
            material_img_only = len(material.replace("[图片]", "").strip()) < 20
            continue

        num = int(hm.group(3))
        sub = hm.group(4) or ""
        qm = re.search(r"qid\s*(\d+)", sub)
        km = re.search(r"·\s*(.+)$", sub)
        qid = qm.group(1) if qm else ""
        knowledge = _clean_md(km.group(1), path) if km else ""

        # 选项：每行一个 `- **A**. xxx`；遇到「答案 / 官方解析 / 分隔线」即止
        options = []
        for line in block.splitlines():
            s = line.strip()
            if not s:
                continue
            if ANS_RE.search(s) or EXP_RE.search(s) or s.startswith("---"):
                break
            om = OPT_RE.match(s)
            if om:
                options.append([om.group(1), _clean_md(om.group(2), path), om.group(2)])

        ans = ""
        am = ANS_RE.search(block)
        if am:
            ans = am.group(1).upper()[:1]
        if not ans:
            for k, _v, raw in options:
                if "✅" in raw:
                    ans = k
                    break

        # 题干：第一个选项之前的全部内容
        om_first = OPT_RE.search(block)
        first_opt = om_first.start() if om_first else len(block)
        stem = _clean_md(block[:first_opt], path)
        stem = re.sub(r"\*\*答案\*\*.*", "", stem).strip()
        stem = re.sub(r"\n---+\s*$", "", stem).strip()

        em = EXP_RE.search(block)
        # 解析里的图片也要落成本地图：形如“肯定[图片]否定”的符号图没法转 LaTeX，
        # 留成 [图片] 就会在前端显示「配图缺失」。
        explanation = _clean_md(block[em.end():], path) if em else ""
        explanation = re.sub(r"\s*---+\s*$", "", explanation).strip()

        if not stem or not options or not ans:
            continue

        text_opts = [v.replace("[图片]", "").strip() for _k, v, _raw in options]
        usable = (not material_img_only
                  and len(stem.replace("[图片]", "").strip()) >= 4
                  and sum(1 for t in text_opts if t) >= 2)

        out.append({
            "id": "%s#%s" % (source_tag, num),
            "qid": qid,
            "paper": paper,
            "region": region,
            "year": year,
            "module": module,
            "knowledge": knowledge,
            "stem": stem,
            "material": material if material else "",
            "options": [{"key": k, "text": v} for k, v, _raw in options],
            "answer": ans,
            "explanation": explanation,
            "usable": usable,
            "source": "行测真题库(ERRRC)",
            "source_url": "https://github.com/%s/blob/main/%s" % (GWY_REPO, urllib.parse.quote(path)),
        })
    return out


def _gwy_paths(years, modules):
    # 每个模块目录下都有 README.md，正文是一张「年份 | 地区 | 试卷」索引表，
    # 里面的 [[路径|标题]] 就是完整文件清单。比 api.github.com 稳（后者在部分网络下会被 TLS 重置）。
    # 镜像经常 SSL 断连，索引成功后落盘缓存，后续同步直接复用。
    cache_path = os.path.join(STUDY_DIR, "gwy_index.json")
    cache = {}
    try:
        with open(cache_path, encoding="utf-8") as f:
            cache = json.load(f).get("modules") or {}
    except (OSError, ValueError, AttributeError):
        cache = {}

    paths, changed = [], False
    for mod in modules:
        found = []
        err = None
        for attempt in range(3):
            try:
                readme = _get_any([s % urllib.parse.quote(mod + "/README.md") for s in GWY_SOURCES])
                found = [p if p.endswith(".md") else p + ".md"
                         for p in re.findall(r"\[\[([^|\]]+)\|", readme)]
                break
            except Exception as e:                                # noqa: BLE001
                err = e
                if attempt < 2:
                    time.sleep(2 * (attempt + 1))
        if found:
            cache[mod] = found
            changed = True
            _log("  模块 %s：索引 %d 套" % (mod, len(found)))
        elif cache.get(mod):
            found = cache[mod]
            _log("  模块 %s：索引拉取失败（%s），用本地缓存 %d 套" % (mod, err, len(found)))
        else:
            _log("  [跳过] 模块索引 %s：%s" % (mod, err))
            continue
        paths.extend(found)

    if changed:
        try:
            os.makedirs(STUDY_DIR, exist_ok=True)
            with open(cache_path, "w", encoding="utf-8") as f:
                json.dump({"at": time.strftime("%Y-%m-%d %H:%M"), "modules": cache},
                          f, ensure_ascii=False)
        except OSError:
            pass

    picked = []
    for p in paths:
        if not p.endswith(".md"):
            continue
        mod = p.split("/")[0] if "/" in p else ""
        if modules and mod not in modules:
            continue
        name = os.path.basename(p)
        if years and not any(name.startswith(str(y)) for y in years):
            continue
        picked.append(p)
    return picked


def sync_gwy(years, modules, prev_rows):
    rows = _gwy_paths(years, modules)
    _log("  行测真题待拉取：%d 个文件（年份 %s）" % (len(rows), ",".join(years) or "全部"))
    by_id = {r["id"]: r for r in prev_rows}

    def work(path):
        try:
            text = _get_any([s % urllib.parse.quote(path) for s in GWY_SOURCES])
        except Exception as e:                                    # noqa: BLE001
            _log("  [待重试] %s：%s" % (path, e))
            return path, [], False
        return path, parse_md_questions(text, path), True

    new = {}
    pending = list(rows)
    # 镜像并发高时偶发 SSL 断连，失败文件再补两轮（每轮降低并发）
    for rnd, workers in enumerate((12, 6, 3), 1):
        if not pending:
            break
        if rnd > 1:
            _log("  重试第 %d 轮：%d 个文件" % (rnd - 1, len(pending)))
            time.sleep(2)
        failed = []
        with ThreadPoolExecutor(max_workers=workers) as ex:
            for i, (path, part, ok) in enumerate(ex.map(work, pending), 1):
                for q in part:
                    new[q["id"]] = q
                if not ok:
                    failed.append(path)
                if rnd == 1 and (i % 20 == 0 or i == len(pending)):
                    _log("    进度 %d/%d，累计题目 %d" % (i, len(pending), len(new)))
        pending = failed
        if pending:
            _log("  本轮仍失败 %d 个文件" % len(pending))
    if pending:
        _log("  [放弃] %d 个文件三轮均失败：%s" % (len(pending), ", ".join(pending[:5])))
    by_id.update(new)
    return list(by_id.values()), len(new)


# ------------------------------------------------------------------ 入口

def main():
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    except Exception:                                             # noqa: BLE001
        pass

    ap = argparse.ArgumentParser(description="同步公考备考资料与行测题库")
    ap.add_argument("--fenbi-categories", default="12,178,181,177,164",
                    help="粉笔分类 ID：12 时政热点 / 178 行测 / 181 申论 / 177 公基 / 164 爱听干货")
    # 粉笔列表页的翻页是前端异步加载，SSR 只渲染首屏最新 N 篇；多页会重复，靠 id 去重
    ap.add_argument("--fenbi-pages", type=int, default=1, help="保留参数，列表页仅首屏可抓")
    ap.add_argument("--gwy-years", default="2026", help="行测真题年份，逗号分隔")
    ap.add_argument("--gwy-modules", default="", help="模块目录名，逗号分隔，默认全部")
    ap.add_argument("--skip-fenbi", action="store_true", help="跳过粉笔文章")
    ap.add_argument("--skip-gwy", action="store_true", help="跳过行测题库")
    args = ap.parse_args()

    os.makedirs(STUDY_DIR, exist_ok=True)
    prev_mats = _load_jsonl(MATERIALS_PATH)
    prev_qs = _load_jsonl(QUESTIONS_PATH)
    meta = {"at": time.strftime("%Y-%m-%d %H:%M")}

    if not args.skip_fenbi:
        cats = [int(x) for x in args.fenbi_categories.split(",") if x.strip()]
        _log("拉取粉笔备考资料：分类 %s，每类 %d 页" % (cats, args.fenbi_pages))
        rows, added = sync_fenbi(cats, args.fenbi_pages, prev_mats)
        _write_jsonl(MATERIALS_PATH, rows)
        _log("粉笔资料完成：新增 %d 篇，累计 %d 篇" % (added, len(rows)))
        meta["materials"] = len(rows)
        meta["fenbi"] = {"categories": cats, "pages": args.fenbi_pages, "added": added}

    if not args.skip_gwy:
        years = [y.strip() for y in args.gwy_years.split(",") if y.strip()]
        modules = [m.strip() for m in args.gwy_modules.split(",") if m.strip()] or GWY_MODULES
        _log("拉取行测真题：年份 %s" % (years or "全部"))
        rows, added = sync_gwy(years, modules, prev_qs)
        _write_jsonl(QUESTIONS_PATH, rows)
        _log("题库完成：新增 %d 题，累计 %d 题" % (added, len(rows)))
        meta["questions"] = len(rows)
        meta["gwy"] = {"years": years, "added": added}

    try:
        old = json.load(open(META_PATH, encoding="utf-8"))
        meta["materials"] = meta.get("materials", old.get("materials", 0))
        meta["questions"] = meta.get("questions", old.get("questions", 0))
    except (OSError, ValueError):
        meta.setdefault("materials", len(_load_jsonl(MATERIALS_PATH)))
        meta.setdefault("questions", len(_load_jsonl(QUESTIONS_PATH)))
    with open(META_PATH, "w", encoding="utf-8") as f:
        json.dump(meta, f, ensure_ascii=False, indent=2)
    _log("同步完成 → %s" % STUDY_DIR)


if __name__ == "__main__":
    main()
