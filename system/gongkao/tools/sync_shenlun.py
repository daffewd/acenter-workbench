# -*- coding: utf-8 -*-
"""申论素材 + 真题同步（纯标准库，只抓公开页面）。

数据源
------
A. 评论文章（申论范文/素材）
   1) 人民日报评论版  http://paper.people.com.cn/rmrb/pc/layout/YYYYMM/DD/node_05.html
      栏目：人民时评 / 人民论坛 / 评论员观察 / 金台随笔 / 微观 / 人民锐评 / 来论 …
   2) 人民网评（壹时评） http://opinion.people.com.cn/GB/223228/index.html
   3) 半月谈评论        http://www.banyuetan.org/byt/banyuetanpinglun/index.html

B. 申论真题（结构化 Markdown 题库，ProfessorZhi/gwy-zhenti）
   - catalog/manifest.jsonl 给出全部卷宗清单（含年份/地区/卷型/是否有答案）
   - 单卷 .md：YAML frontmatter + `## 给定材料` + `## 题目`（题干/作答要求/参考答案折叠块）

产物（data/gongkao/shenlun/）
- essays.jsonl     评论文章（id/source/column/title/date/url/paragraphs/themes/quotes/chars）
- questions.jsonl  申论题目（id/卷/题号/题型/题干/要求/参考答案/关联材料）
- papers.json      卷宗索引
- sync_meta.json   上次同步时间与数量

用法
----
  python tools/sync_shenlun.py                     # 默认：评论 10 天 + 真题 2023–2026（+国考全部）
  python tools/sync_shenlun.py --essay-days 30
  python tools/sync_shenlun.py --skip-essays
  python tools/sync_shenlun.py --papers-years 2026 --skip-essays
  python tools/sync_shenlun.py --limit-papers 60
"""
import argparse
import json
import os
import re
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta

BASE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))   # system/gongkao
ROOT = os.path.dirname(os.path.dirname(BASE))                        # gongzuotai
OUT_DIR = os.path.join(ROOT, "data", "gongkao", "shenlun")
ESSAYS_PATH = os.path.join(OUT_DIR, "essays.jsonl")
QUESTIONS_PATH = os.path.join(OUT_DIR, "questions.jsonl")
PAPERS_PATH = os.path.join(OUT_DIR, "papers.json")
META_PATH = os.path.join(OUT_DIR, "sync_meta.json")

UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/122.0 Safari/537.36")

RMRB_LAYOUT = "http://paper.people.com.cn/rmrb/pc/layout/%s/node_%02d.html"
RMRB_CONTENT = "http://paper.people.com.cn/rmrb/pc/content/%s/%s"
PEOPLE_LIST = "http://opinion.people.com.cn/GB/223228/index.html"
BYT_LIST = "http://www.banyuetan.org/byt/banyuetanpinglun/index.html"

REPO = "ProfessorZhi/gwy-zhenti"
RAW_MIRRORS = [
    "https://ghfast.top/https://raw.githubusercontent.com/%s/main/%%s" % REPO,
    "https://gh-proxy.com/https://raw.githubusercontent.com/%s/main/%%s" % REPO,
    "https://cdn.jsdelivr.net/gh/%s@main/%%s" % REPO,
    "https://raw.githubusercontent.com/%s/main/%%s" % REPO,
]

# 申论常考主题 → 关键词（命中即打标，可多标签）
THEMES = [
    ("基层治理", ["基层", "社区", "网格", "治理效能", "枫桥", "下沉"]),
    ("乡村振兴", ["乡村", "三农", "农村", "农业", "种粮", "农民", "驻村"]),
    ("科技创新", ["创新", "科技", "科研", "人工智能", "新质生产力", "芯片", "攻关"]),
    ("数字经济", ["数字", "数据", "平台经济", "人工智能", "算力", "线上"]),
    ("生态文明", ["生态", "绿色", "低碳", "环境", "碳", "污染", "山水林田"]),
    ("文化自信", ["文化", "文明", "传统", "非遗", "文脉", "精神", "文艺"]),
    ("民生保障", ["民生", "就业", "教育", "医疗", "养老", "社保", "住房", "托育"]),
    ("法治建设", ["法治", "依法", "法律", "执法", "司法", "监管", "制度"]),
    ("营商环境", ["营商", "企业", "市场", "民营", "招商", "经营主体", "减负"]),
    ("青年成长", ["青年", "年轻人", "大学生", "成才", "奋斗", "就业观"]),
    ("公共服务", ["公共服务", "服务", "办事", "政务", "一网通办", "便民"]),
    ("改革开放", ["改革", "开放", "制度型开放", "自贸", "试点", "敢闯"]),
    ("党的建设", ["党建", "从严治党", "作风", "干部", "担当", "党风", "群众路线"]),
    ("消费内需", ["消费", "内需", "扩大内需", "以旧换新", "文旅"]),
    ("安全发展", ["安全", "风险", "应急", "防灾", "底线", "隐患"]),
]

# 申论只有五大题型，判定顺序＝先认「最不会认错」的特征，剩下的兜底给归纳概括。
RE_WRITING = re.compile(
    r"自拟(题目|标题)|写一篇(文章|作文|议论文|策论文)|文章写作|议论文|策论文|"
    r"以.{2,20}为主题.{0,14}(写|作文)|联系实际|结合.{0,12}(全部|全篇|给定)材料.{0,16}(写|作文)")
RE_EXECUTE = re.compile(
    r"拟写|拟定|草拟|起草|撰写|写一份|写一篇(?!作文|文章)|撰写一份|"
    r"倡议书|讲话稿|发言稿|发言材料|宣讲稿|讲解稿|汇报提纲|汇报材料|公开信|回信|"
    r"工作方案|实施方案|宣传稿|新闻稿|推介材料|信息专报|编者按|短评|简报|"
    r"情况报告|调研报告|工作汇报|内容要点|提纲|建议书|意见书|通知书|通报|纪要|致辞|开场白")
RE_ANALYZE = re.compile(
    r"谈(谈|一谈).{0,34}(理解|认识|看法|启示|观点)|如何理解|怎么理解|的?意思|含义|内涵|"
    r"评析|解释|如何看待|说明了什么|分析.{0,12}(原因|影响|意义|作用)|之间的关系")
RE_PROPOSE = re.compile(
    r"对策|建议|措施|如何解决|怎么解决|解决办法|怎么办|改进意见|提出.{0,8}(意见|思路|办法)")


_log_lock = threading.Lock()


def _log(msg):
    with _log_lock:
        print(msg, flush=True)


def _opener():
    return urllib.request.build_opener(urllib.request.ProxyHandler({}))


def _get(url, timeout=25, retries=3, referer=None):
    last = None
    headers = {"User-Agent": UA, "Accept": "text/html,application/json,text/plain,*/*"}
    if referer:
        headers["Referer"] = referer
    for i in range(retries):
        try:
            req = urllib.request.Request(url, headers=headers)
            with _opener().open(req, timeout=timeout) as r:
                return r.read()
        except Exception as e:      # noqa: BLE001
            last = e
            time.sleep(0.6 * (i + 1))
    raise last


def _text(url, timeout=25, retries=3, referer=None):
    raw = _get(url, timeout=timeout, retries=retries, referer=referer)
    head = raw[:3000].decode("latin-1", "ignore").lower()
    enc = "utf-8"
    m = re.search(r'charset=["\']?([\w-]+)', head)
    if m and m.group(1).lower() in ("gb2312", "gbk", "gb18030"):
        enc = "gbk"
    return raw.decode(enc, "ignore")


# ---------------------------------------------------------------- 正文抽取
BTN_WORDS = re.compile(r"^(返回目录|放大|缩小|全文复制|上一篇|下一篇|分享到|打印本页|关闭|"
                       r"返回顶部|字体|默认|大|中|小)+[：:]?$")
JS_NOISE = re.compile(r"content\s*\+=|innerHTML|getElementById|document\.|function\s*\(|"
                      r"querySelector|window\.|var\s+\w+\s*=|</?\w+")
PAPER_DATE = re.compile(r"《人民日报》[（(].*?版[）)]|^\d{4}年\d{1,2}月\d{1,2}日\s*(Mon|Tue|Wed|Thu|Fri|Sat|Sun)?$")
ENTITIES = (("&nbsp;", " "), ("&amp;", "&"), ("&quot;", '"'), ("&ldquo;", "“"),
            ("&rdquo;", "”"), ("&hellip;", "…"), ("&mdash;", "—"), ("&#39;", "'"),
            ("&lt;", "<"), ("&gt;", ">"), ("&ensp;", " "), ("&emsp;", "　"))


def _clean_frag(frag):
    """单个 HTML 片段 → 段落文本；不像是正文就返回 None。"""
    t = re.sub(r"(?is)<[^>]+>", "", frag)
    for a, b in ENTITIES:
        t = t.replace(a, b)
    t = re.sub(r"[\s\u3000\xa0]+", " ", t).strip(" 　")
    if len(t) < 14:
        return None
    if BTN_WORDS.match(t):
        return None
    if JS_NOISE.search(t):
        return None
    if PAPER_DATE.search(t):
        return None
    if "http://" in t or "https://" in t:      # 正文里不会有链接，出现即页面统计串
        return None
    if not re.search(r"[\u4e00-\u9fa5]", t):
        return None
    return t


def _paras(fragment):
    """只认 <p> 标签——正文的天然载体，导航/脚本都在 div/script 里。"""
    out = []
    for m in re.finditer(r"(?is)<p[^>]*>(.*?)</p>", fragment):
        t = _clean_frag(m.group(1))
        if t and (not out or out[-1] != t):
            out.append(t)
    return out


CONTAINER_START = re.compile(
    r'(?is)<div[^>]*class="[^"]*(?:rm_txt_con|article|content|detail|TRS_Editor|show_content)[^"]*"[^>]*>')
CONTAINER_END = re.compile(
    r'(?is)<div[^>]*class="[^"]*(?:foot|share|comment|related|recommend|copy|editor)[^"]*"')


def _strip_scripts(html):
    html = re.sub(r"(?is)<script[^>]*>.*?</script>", " ", html)
    html = re.sub(r"(?is)<style[^>]*>.*?</style>", " ", html)
    # 兜底：标签没闭合时，从开头删到末尾，避免整段 JS 当成正文
    html = re.sub(r"(?is)<script[^>]*>.*\Z", " ", html)
    html = re.sub(r"(?is)<style[^>]*>.*\Z", " ", html)
    return html


def extract_paras(html):
    html = _strip_scripts(html)
    for m in CONTAINER_START.finditer(html):
        frag = html[m.end():]
        e = CONTAINER_END.search(frag)
        if e and e.start() > 200:
            frag = frag[:e.start()]
        paras = _paras(frag)
        if sum(len(p) for p in paras) > 200:
            return paras
    paras = _paras(html)
    if sum(len(p) for p in paras) > 200:
        return paras
    # 最后兜底：按块切
    return [_t for _t in (html_to_paras(html) or []) if _t]


def html_to_paras(fragment):
    """按块切分（只在 <p> 抽取失败时兜底）。"""
    chunks = re.split(r"(?i)<br\s*/?>|</p>|</div>", fragment)
    out = []
    for c in chunks:
        t = _clean_frag(c)
        if t and (not out or out[-1] != t):
            out.append(t)
    return out


# ---------------------------------------------------------------- 标签 / 金句
def themes_of(*texts):
    blob = " ".join(texts)
    hit = []
    for name, kws in THEMES:
        if any(k in blob for k in kws):
            hit.append(name)
    return hit[:4]


QUOTE_RULES = [
    re.compile(r"既要.{2,20}又要"), re.compile(r"不仅.{2,20}(?:更|还|也)"),
    re.compile(r"只有.{2,20}才"), re.compile(r"不是.{2,16}而是"),
    re.compile(r"以.{2,10}促.{2,10}"), re.compile(r"越.{2,8}越.{2,8}"),
    # 议论性标记：有这些才是「能用的句子」，纯新闻陈述不要
    re.compile(r"关键(?:在于)?|根本(?:在于|上)|核心(?:在于)?|本质上?|说到底|归根结底"),
    re.compile(r"意味着|表明|说明.{0,6}(道理|问题|趋势)|离不开|得益于|关键在于|前提是"),
    re.compile(r"必须|应当|需要|亟需|有待|理应"),
]
# 新闻式开头：陈述事实的句子，不是金句
QUOTE_REJECT = re.compile(
    r"^(?:最近|近日|日前|目前，|记者|据悉|据.{0,8}报道|数据显示|统计|今年|去年|"
    r"20\d\d年|大会|会议|活动|开幕|举行|发布|截至)")
QUOTE_ATTR = re.compile(r"(?:指出|强调|表示|认为|谈到)[：:]?\s*[“\"]")


def quotes_of(paras, limit=5):
    """挑「能直接套进作文」的议论句：要有观点、有结构，不是新闻陈述。"""
    out = []
    seen = set()
    for p in paras:
        for sent in re.split(r"[。！？]", p):
            sent = sent.strip(" 　，、；")
            if not (18 <= len(sent) <= 72) or "http" in sent:
                continue
            if QUOTE_REJECT.match(sent):
                continue
            good = any(r.search(sent) for r in QUOTE_RULES) or QUOTE_ATTR.search(sent)
            if not good:
                continue
            if sent in seen:
                continue
            seen.add(sent)
            out.append(sent)
            break
        if len(out) >= limit:
            break
    return out


def _date_str(y, m, d):
    return "%04d-%02d-%02d" % (y, m, d)


# ---------------------------------------------------------------- 源 1：人民日报评论版
RMRB_COLUMN_RE = re.compile(r"[（(]([^（）()]{2,8})[）)]\s*$")


def fetch_rmrb_day(day):
    """抓某一天的人民日报评论版。返回文章列表。"""
    ds = day.strftime("%Y%m/%d")
    md = day.strftime("%Y%m%d")
    picked = None
    for node in (5, 6, 4, 3, 7, 2):
        try:
            html = _text(RMRB_LAYOUT % (ds, node), timeout=20, retries=2)
        except Exception:                                          # noqa: BLE001
            continue
        m = re.search(r"第(\d+)版[：:]\s*([^<\s|]{2,10})", html)
        if m and "评论" in m.group(2):
            picked = (node, html, m.group(2))
            break
    if not picked:
        return []
    _, html, page_name = picked
    arts = []
    seen = set()
    for m in re.finditer(r'(?is)<a[^>]+href="([^"]*content_\d+\.html)"[^>]*>(.*?)</a>', html):
        href, inner = m.group(1), m.group(2)
        title = re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", inner)).strip()
        if len(title) < 6 or title.startswith("第") or "PDF" in title:
            continue
        if "责编" in title or title in seen:
            continue
        seen.add(title)
        cid = re.search(r"content_(\d+)\.html", href).group(1)
        column = "评论"
        cm = RMRB_COLUMN_RE.search(title)
        if cm:
            column = cm.group(1)
            title = RMRB_COLUMN_RE.sub("", title).strip()
        m2 = re.match(r"(\d{4})(\d{2})/(\d{2})/", href.split("content/")[-1] if "content/" in href else ds)
        # href 形如 ../../../content/202611/02/content_30188772.html
        mm = re.search(r"content/(\d{4})(\d{2})/(\d{2})/", href)
        ymd = (mm.group(1), mm.group(2), mm.group(3)) if mm else (md[:4], md[4:6], md[6:])
        url = RMRB_CONTENT % ("%s%s/%s" % (ymd[0], ymd[1], ymd[2]), "content_%s.html" % cid)
        arts.append({
            "id": "rmrb:%s" % cid, "source": "人民日报", "column": column,
            "page": page_name, "title": title,
            "date": _date_str(int(ymd[0]), int(ymd[1]), int(ymd[2])), "url": url,
        })
    return arts


def enrich_rmrb(art):
    try:
        html = _text(art["url"], timeout=20, retries=2)
    except Exception as e:                                        # noqa: BLE001
        art["error"] = str(e)[:80]
        return art
    art["paragraphs"] = extract_paras(html)
    return art


# ---------------------------------------------------------------- 源 2：人民网评
PEOPLE_COLUMN_RE = re.compile(r"^(?:([^：:丨|]{2,8})[丨|])?\s*(壹时评|人民网评|人民锐评|金台锐评)\s*[：:]\s*(.+)$")


def fetch_people():
    try:
        html = _text(PEOPLE_LIST, timeout=20, retries=2)
    except Exception as e:                                        # noqa: BLE001
        _log("  [人民网评] 列表失败：%s" % str(e)[:60])
        return []
    arts, seen = [], set()
    for m in re.finditer(r'(?is)<a[^>]+href="(http://opinion\.people\.com\.cn/n1/\d{4}/\d{4}/c\d+-\d+\.html)"[^>]*>(.*?)</a>', html):
        url, inner = m.group(1), m.group(2)
        title = re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", inner)).strip()
        if len(title) < 6 or url in seen:
            continue
        seen.add(url)
        cid = re.search(r"(c\d+-\d+)\.html", url).group(1)
        dm = re.search(r"n1/(\d{4})/(\d{4})/", url)
        date = _date_str(int(dm.group(1)), int(dm.group(2)[:2]), int(dm.group(2)[2:])) if dm else ""
        column, prefix = "人民网评", ""
        cm = PEOPLE_COLUMN_RE.match(title)
        if cm:
            prefix = cm.group(1) or ""
            column = cm.group(2)
            title = cm.group(3).strip()
        arts.append({"id": "people:%s" % cid, "source": "人民网", "column": column,
                     "prefix": prefix, "page": "观点频道", "title": title,
                     "date": date, "url": url})
    return arts


def enrich_people(art):
    try:
        html = _text(art["url"], timeout=20, retries=2, referer=PEOPLE_LIST)
    except Exception as e:                                        # noqa: BLE001
        art["error"] = str(e)[:80]
        return art
    art["paragraphs"] = extract_paras(html)
    return art


# ---------------------------------------------------------------- 源 3：半月谈评论
def fetch_byt(pages=2):
    arts, seen = [], set()
    urls = [BYT_LIST] + [BYT_LIST.replace("index.html", "index_%d.html" % i) for i in range(2, pages + 1)]
    for u in urls:
        try:
            html = _text(u, timeout=20, retries=2)
        except Exception as e:                                    # noqa: BLE001
            _log("  [半月谈] 列表失败 %s：%s" % (u[-24:], str(e)[:50]))
            continue
        n0 = len(arts)
        # 该列表页混着全站要闻，只认 /pl/detail/（评论频道）
        for m in re.finditer(r'(?is)<a[^>]+href="((?:https?:)?//www\.banyuetan\.org/pl/detail/(\d{8})/(\d+_\d+)\.html)"[^>]*>(.*?)</a>', html):
            href, d8, mid, inner = m.group(1), m.group(2), m.group(3), m.group(4)
            url = href if href.startswith("http") else "http:" + href
            title = re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", inner)).strip()
            if url in seen:
                continue
            seen.add(url)
            arts.append({
                "id": "byt:%s" % mid, "source": "半月谈", "column": "半月谈评论",
                "page": "评论", "title": title,
                "date": "%s-%s-%s" % (d8[:4], d8[4:6], d8[6:]), "url": url,
            })
        _log("  [半月谈] %s → +%d 条" % (u[-28:], len(arts) - n0))
    return arts


def enrich_byt(art):
    try:
        html = _text(art["url"], timeout=20, retries=2, referer=BYT_LIST)
    except Exception as e:                                        # noqa: BLE001
        art["error"] = str(e)[:80]
        return art
    if len(art.get("title") or "") < 4:
        tm = re.search(r"(?is)<h1[^>]*>(.*?)</h1>", html) or re.search(r"(?is)<title>(.*?)</title>", html)
        if tm:
            art["title"] = re.sub(r"\s+", " ", re.sub(r"<[^>]+>", "", tm.group(1))).split("-半月谈")[0].strip()
    art["paragraphs"] = extract_paras(html)
    return art


# ---------------------------------------------------------------- 真题
def raw_github(path, timeout=45):
    p = urllib.parse.quote(path)
    last = None
    for tpl in RAW_MIRRORS:
        try:
            return _text(tpl % p, timeout=timeout, retries=1, referer="https://github.com/")
        except Exception as e:                                    # noqa: BLE001
            last = e
    raise last


def classify_question(stem, requirement=""):
    """按申论五大题型归类。判定顺序：文章写作 → 贯彻执行 → 综合分析 → 提出对策 → 归纳概括。"""
    s = (stem or "").strip()
    blob = s + " " + (requirement or "")
    if RE_WRITING.search(blob):
        return "文章写作"
    if RE_EXECUTE.search(blob):
        return "贯彻执行"
    if RE_ANALYZE.search(blob):
        return "综合分析"
    # 「概括…采取了哪些措施」是归纳概括题，不是提对策——只要不是明确要求「提出」
    if re.search(r"概括|概述|归纳|梳理|提炼|总结", s) and \
            not re.search(r"提出.{0,8}(对策|建议|措施)|对策建议|怎么办", s):
        return "归纳概括"
    if RE_PROPOSE.search(blob):
        return "提出对策"
    return "归纳概括"


def clean_answer(ans):
    """参考答案去噪：题库里的图片引用、加粗记号、多余空行。"""
    if not ans:
        return ""
    ans = re.sub(r"\[\s*!\[[^\]]*\]\([^)]*\)\s*\]\([^)]*\)", "", ans)   # 图片链接
    ans = re.sub(r"!\[[^\]]*\]\([^)]*\)", "", ans)                     # 裸图片
    ans = re.sub(r"(?m)^\s*\[[^\]]*\]\([^)]*\)\s*$", "", ans)          # 独占一行的链接
    ans = re.sub(r"\*\*([^*\n]+)\*\*", r"\1", ans)                     # **加粗** → 纯文本
    ans = re.sub(r"(?m)^\s*>\s?", "", ans)                            # 引用符号
    ans = re.sub(r"\n{3,}", "\n\n", ans)
    return ans.strip()


def parse_paper(path, md):
    """解析一份申论卷 markdown。"""
    meta = {}
    m = re.match(r"(?s)^---\s*\n(.*?)\n---\s*\n", md)
    body = md
    if m:
        for line in m.group(1).splitlines():
            if ":" in line:
                k, v = line.split(":", 1)
                meta[k.strip()] = v.strip().strip('"').strip("'")
        body = md[m.end():]

    title_m = re.search(r"(?m)^#\s+(.+)$", body)
    title = title_m.group(1).strip() if title_m else path

    # 材料
    materials = {}
    mat_sec = re.search(r"(?s)##\s*给定材料\s*(.*?)(?=\n##\s|\Z)", body)
    if mat_sec:
        cur, buf = None, []
        for line in mat_sec.group(1).splitlines():
            hm = re.match(r"###\s*材料\s*(\d+)", line)
            if hm:
                if cur:
                    materials[cur] = "\n".join(buf).strip()
                cur, buf = hm.group(1), []
            elif cur is not None:
                buf.append(line)
        if cur:
            materials[cur] = "\n".join(buf).strip()

    q_sec = re.search(r"(?s)##\s*题目\s*(.*)\Z", body)
    if not q_sec:
        return None
    qtext = q_sec.group(1)
    blocks = re.split(r"(?m)^###\s*第\s*(\d+)\s*题\s*$", qtext)
    # blocks = [前言, "1", 内容, "2", 内容, ...]
    qs = []
    for i in range(1, len(blocks) - 1, 2):
        no = int(blocks[i])
        chunk = blocks[i + 1]
        ans = ""
        dm = re.search(r"(?s)<details>.*?<summary>.*?</summary>(.*?)</details>", chunk)
        if dm:
            ans = dm.group(1)
            chunk = chunk[:dm.start()] + chunk[dm.end():]
        ans = re.sub(r"(?m)^\s*", "", ans).strip()
        ans = clean_answer(ans)
        rest = chunk.strip()
        rest = re.sub(r"(?m)^\s*\[.*?\]\(.*?\)\s*$", "", rest)
        # 题干：第一段（可能是 **加粗**）
        paras = [p.strip() for p in re.split(r"\n\s*\n", rest) if p.strip()]
        stem = ""
        requirement = ""
        rel = ""
        for p in paras:
            if re.match(r"^关联材料", p):
                rel = p.split("：", 1)[-1].strip()
            elif re.match(r"^作答要求", p):
                requirement = p.split("：", 1)[-1].strip()
            elif not stem and not p.startswith("<!--"):
                stem = p
        stem = stem.replace("**", "").strip()
        if not stem:
            continue
        qs.append({
            "no": no, "stem": stem, "requirement": requirement,
            "materials": rel, "answer": ans,
            "type": classify_question(stem, requirement),
        })

    qids = []
    out = []
    pid = re.sub(r"[^\w\u4e00-\u9fa5]+", "-", path.replace(".md", "")).strip("-")
    for q in qs:
        qid = "%s#%d" % (pid, q["no"])
        qids.append(qid)
        rel_nums = re.findall(r"\d+", q["materials"] or "")
        mat = "\n\n".join(materials[n] for n in rel_nums if n in materials)
        out.append({
            "id": qid, "paper_id": pid,
            "area": meta.get("地区") or meta.get("考试", ""),
            "year": int(meta.get("年份") or 0) or None,
            "paper_type": meta.get("卷型", ""),
            "paper_title": title, "path": path,
            "no": q["no"], "type": q["type"],
            "stem": q["stem"], "requirement": q["requirement"],
            "materials": mat[:12000], "material_nos": rel_nums,
            "answer": q["answer"][:9000],
            "answer_note": "参考答案与解析来自公开题库整理，非官方答案",
            "chars": len(q["stem"]),
        })
    paper = {
        "id": pid, "title": title, "area": meta.get("地区") or meta.get("考试", ""),
        "year": int(meta.get("年份") or 0) or None,
        "paper_type": meta.get("卷型", ""), "path": path,
        "question_count": len(out), "question_ids": qids,
        "material_count": len(materials),
        "has_answer": any(x["answer"] for x in out),
        "source_url": meta.get("来源", ""),
    }
    return paper, out


def sync_papers(args):
    _log("[真题] 拉取清单 …")
    man = raw_github("catalog/manifest.jsonl", timeout=60)
    rows = [json.loads(l) for l in man.splitlines() if l.strip()]
    sl = [r for r in rows if r.get("subject") == "申论"]
    _log("[真题] 题库共 %d 卷申论（总 %d）" % (len(sl), len(rows)))

    areas = {x.strip() for x in (args.area or "").split(",") if x.strip()}
    if areas:
        sl = [r for r in sl if (r.get("area") or "") in areas]
        _log("[真题] 限定地区 %s → %d 卷" % ("/".join(sorted(areas)), len(sl)))

    years = set()
    if args.papers_years:
        years = {int(x) for x in args.papers_years.split(",") if x.strip().isdigit()}
    sel = []
    for r in sl:
        try:
            y = int(r.get("year"))
        except (TypeError, ValueError):
            continue
        if r.get("area") == "国考" and not areas:
            if not years or y in years or y >= max(years):
                sel.append(r)
            continue
        if years and y in years:
            sel.append(r)
    if not years:
        sel = sl
    sel.sort(key=lambda r: (-(int(r.get("year") or 0)), r["path"]))
    if args.limit_papers:
        sel = sel[:args.limit_papers]
    _log("[真题] 本次抓取 %d 卷" % len(sel))

    done = [0]
    lock = threading.Lock()

    def work(r):
        try:
            md = raw_github(r["path"], timeout=40)
            parsed = parse_paper(r["path"], md)
        except Exception as e:                                    # noqa: BLE001
            with lock:
                done[0] += 1
                if done[0] % 20 == 0:
                    _log("  [真题] %d/%d …" % (done[0], len(sel)))
            return None
        with lock:
            done[0] += 1
            if done[0] % 20 == 0:
                _log("  [真题] %d/%d …" % (done[0], len(sel)))
        return parsed

    papers, questions = [], []
    with ThreadPoolExecutor(max_workers=6) as ex:
        for res in ex.map(work, sel):
            if not res:
                continue
            paper, qs = res
            papers.append(paper)
            questions.extend(qs)
    _log("[真题] 解析成功 %d 卷 / %d 题" % (len(papers), len(questions)))
    return papers, questions


# ---------------------------------------------------------------- 主流程
def load_existing(path):
    rows = []
    if os.path.exists(path):
        with open(path, encoding="utf-8") as f:
            for line in f:
                line = line.strip()
                if not line:
                    continue
                try:
                    rows.append(json.loads(line))
                except Exception:                                 # noqa: BLE001
                    continue
    return rows


def write_jsonl(path, rows):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8", newline="\n") as f:
        for r in rows:
            f.write(json.dumps(r, ensure_ascii=False) + "\n")
    os.replace(tmp, path)


def sync_essays(args):
    arts = []
    # 1) 人民日报评论版
    days = []
    today = datetime.now()
    for i in range(args.essay_days):
        days.append(today - timedelta(days=i))
    _log("[评论] 人民日报评论版 %d 天 …" % len(days))
    meta_list = []
    with ThreadPoolExecutor(max_workers=4) as ex:
        for lst in ex.map(fetch_rmrb_day, days):
            meta_list.extend(lst)
    _log("[评论] 人民日报当日列表共 %d 篇，抓正文 …" % len(meta_list))
    with ThreadPoolExecutor(max_workers=6) as ex:
        arts.extend(ex.map(enrich_rmrb, meta_list))

    # 2) 人民网评
    _log("[评论] 人民网评列表 …")
    pl = fetch_people()
    _log("[评论] 人民网评 %d 篇" % len(pl))
    with ThreadPoolExecutor(max_workers=4) as ex:
        arts.extend(ex.map(enrich_people, pl))

    # 3) 半月谈评论
    _log("[评论] 半月谈评论 …")
    bt = fetch_byt(pages=2)
    with ThreadPoolExecutor(max_workers=4) as ex:
        arts.extend(ex.map(enrich_byt, bt))
    _log("[评论] 半月谈 %d 篇" % len(bt))

    # 定型
    out = []
    for a in arts:
        paras = a.pop("paragraphs", None) or []
        if len("".join(paras)) < 200:
            continue
        a["paragraphs"] = paras
        a["chars"] = len("".join(paras))
        a["themes"] = themes_of(a.get("title", ""), " ".join(paras[:3]))
        a["quotes"] = quotes_of(paras)
        a.setdefault("column", "评论")
        a.pop("error", None)
        out.append(a)

    old = load_existing(ESSAYS_PATH)
    merged = {r["id"]: r for r in old}
    added = 0
    for r in out:
        if r["id"] not in merged:
            added += 1
        merged[r["id"]] = r            # 新抓的覆盖旧的（正文可能修正）
    rows = sorted(merged.values(), key=lambda r: (r.get("date") or "", r.get("id") or ""), reverse=True)
    write_jsonl(ESSAYS_PATH, rows)
    _log("[评论] 本次 %d 篇（新增 %d），库内共 %d 篇" % (len(out), added, len(rows)))
    return rows


def reclassify():
    """只按最新规则重算题型，不重新下载（改分类规则后用）。"""
    rows = load_existing(QUESTIONS_PATH)
    if not rows:
        raise SystemExit("questions.jsonl 不存在或为空，先跑一次完整同步")
    before = {}
    after = {}
    for r in rows:
        before[r.get("type")] = before.get(r.get("type"), 0) + 1
        r["type"] = classify_question(r.get("stem"), r.get("requirement"))
        after[r["type"]] = after.get(r["type"], 0) + 1
    write_jsonl(QUESTIONS_PATH, rows)
    _log("[重算] %d 题" % len(rows))
    _log("  之前 %s" % json.dumps(before, ensure_ascii=False, sort_keys=True))
    _log("  之后 %s" % json.dumps(after, ensure_ascii=False, sort_keys=True))


def rerender():
    """只按最新规则重算主题标签与金句，不重新抓网络（改规则后用）。"""
    rows = load_existing(ESSAYS_PATH)
    if not rows:
        raise SystemExit("essays.jsonl 不存在或为空，先跑一次完整同步")
    n_q = 0
    for r in rows:
        paras = r.get("paragraphs") or []
        r["themes"] = themes_of(r.get("title", ""), " ".join(paras[:3]))
        r["quotes"] = quotes_of(paras)
        n_q += len(r["quotes"])
    rows.sort(key=lambda r: (r.get("date") or "", r.get("id") or ""), reverse=True)
    write_jsonl(ESSAYS_PATH, rows)
    _log("[重算] %d 篇 / %d 条摘句（平均 %.1f 条）"
         % (len(rows), n_q, n_q / max(1, len(rows))))


def clean_answers():
    """只清洗已有 questions.jsonl 的参考答案（去图片/加粗记号），不重新下载。"""
    rows = load_existing(QUESTIONS_PATH)
    if not rows:
        raise SystemExit("questions.jsonl 不存在或为空，先跑一次完整同步")
    changed = 0
    for r in rows:
        old = r.get("answer") or ""
        new = clean_answer(old)
        if new != old:
            r["answer"] = new
            changed += 1
    write_jsonl(QUESTIONS_PATH, rows)
    _log("[清答案] %d / %d 题有改动" % (changed, len(rows)))


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--essay-days", type=int, default=10)
    ap.add_argument("--papers-years", default="2023,2024,2025,2026")
    ap.add_argument("--area", default="", help="只抓指定地区（逗号分隔，如 北京）；为空=全地区")
    ap.add_argument("--merge", action="store_true", help="增量合并到现有库，不整体重建")
    ap.add_argument("--limit-papers", type=int, default=0)
    ap.add_argument("--skip-essays", action="store_true")
    ap.add_argument("--skip-papers", action="store_true")
    ap.add_argument("--reclassify-only", action="store_true")
    ap.add_argument("--rerender-only", action="store_true")
    ap.add_argument("--clean-answers", action="store_true")
    args = ap.parse_args()

    os.makedirs(OUT_DIR, exist_ok=True)
    if args.reclassify_only:
        reclassify()
        return
    if args.rerender_only:
        rerender()
        return
    if args.clean_answers:
        clean_answers()
        return
    t0 = time.time()
    meta = {}
    if os.path.exists(META_PATH):
        try:
            meta = json.load(open(META_PATH, encoding="utf-8"))
        except Exception:                                         # noqa: BLE001
            meta = {}

    essay_count = None
    if not args.skip_essays:
        rows = sync_essays(args)
        essay_count = len(rows)
        meta["essays_at"] = datetime.now().strftime("%Y-%m-%d %H:%M")

    if not args.skip_papers:
        papers, questions = sync_papers(args)
        if args.merge:
            # 增量回填：按 id 合并，不影响库里已有卷（补某地区/某年份时用）
            old_q = load_existing(QUESTIONS_PATH)
            mm = {r["id"]: r for r in old_q if r.get("id")}
            added_q = 0
            for r in questions:
                if r["id"] not in mm:
                    added_q += 1
                mm[r["id"]] = r
            write_jsonl(QUESTIONS_PATH, list(mm.values()))
            old_p = {}
            if os.path.exists(PAPERS_PATH):
                try:
                    old_p = {p["id"]: p for p in json.load(open(PAPERS_PATH, encoding="utf-8")).get("papers", [])
                             if p.get("id")}
                except Exception:                                 # noqa: BLE001
                    old_p = {}
            added_p = 0
            for p in papers:
                if p["id"] not in old_p:
                    added_p += 1
                old_p[p["id"]] = p
            merged_papers = sorted(old_p.values(),
                                   key=lambda p: (-(p.get("year") or 0), p.get("area") or "", p.get("id") or ""))
            with open(PAPERS_PATH, "w", encoding="utf-8", newline="\n") as f:
                json.dump({"papers": merged_papers,
                           "updated_at": datetime.now().strftime("%Y-%m-%d %H:%M")},
                          f, ensure_ascii=False, indent=1)
            _log("[真题] 增量合并：新增 %d 卷 / %d 题，库内共 %d 卷 / %d 题"
                 % (added_p, added_q, len(merged_papers), len(mm)))
            papers, questions = merged_papers, list(mm.values())
        else:
            # 真题整体重建（题号口径可能变化），不做增量合并
            write_jsonl(QUESTIONS_PATH, questions)
            with open(PAPERS_PATH, "w", encoding="utf-8", newline="\n") as f:
                json.dump({"papers": papers,
                           "updated_at": datetime.now().strftime("%Y-%m-%d %H:%M")},
                          f, ensure_ascii=False, indent=1)
        meta["papers_at"] = datetime.now().strftime("%Y-%m-%d %H:%M")
        meta["papers"] = len(papers)
        meta["questions"] = len(questions)

    if essay_count is not None:
        meta["essays"] = essay_count
    meta["elapsed"] = round(time.time() - t0, 1)
    with open(META_PATH, "w", encoding="utf-8", newline="\n") as f:
        json.dump(meta, f, ensure_ascii=False, indent=1)
    _log("完成，用时 %.1fs → %s" % (meta["elapsed"], OUT_DIR))


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    main()
