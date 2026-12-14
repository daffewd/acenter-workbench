# -*- coding: utf-8 -*-
# Loaded by backend/server.py into the shared Flask runtime namespace.
"""小红书收藏 → GitHub 项目自动下载。

要解决的链路：小红书收藏里大量「推荐某个开源项目」的笔记，作者**通常不给链接**
（实测 515 篇有正文的收藏里，正文带 github.com/ 链接的只有 4 篇），项目名藏在
自然语言里（「叫 REA 的项目」「名为 omdrop-owl」「这个开源工具叫 FSearch」）。
所以本模块做三件事，各自是一个可单独重跑的阶段：

  1. scan     从笔记正文抽候选项目：先正则捞显式链接，再让 LLM 从自然语言里抽项目名
  2. resolve  拿候选名去 GitHub 搜索 API 确认到底对应哪个 repo（评分取最优）
  3. download 用 codeload 拉 tar.gz 解压到本地目录

⚠️ 共享命名空间铁律（与 xhs_fav.py 同）：
- 顶层常量/函数一律 XHSGH_ / _xhsgh_ 前缀，避免遮蔽其它模块的全局名。
- 顶层 `import datetime` 模块本体，用 datetime.datetime.xxx()。
- 必须排在 xhs_fav.py（取它的表）与 glm_hotspot_publish.py（call_glm_chat）之后加载。

⚠️ 本机网络：FlClash 会拦 GitHub 域名（CONNECT 返回 200 后 TLS 握手被掐断，
plain HTTP 返回 502），但**用 IP 当 URL host 就能通**。所以这里所有 GitHub 请求都
走 _xhsgh_open()：域名+代理 → IP+Host头+代理 → 域名直连，逐个试。
"""

import copy
import datetime
import difflib
import json
import os
import random
import re
import shutil
import socket
import tarfile
import tempfile
import threading
import time
import traceback
import urllib.parse

try:                       # 走 IP + Host 头时必须 verify=False，否则 urllib3 会刷一屏警告
    requests.packages.urllib3.disable_warnings()
except Exception:
    pass

# ── 常量 ──────────────────────────────────────────────────────────────────
XHSGH_CONFIG_KEY = "xhs_fav_gh_config"

XHSGH_DEFAULT_CONFIG = {
    "dest_dir": r"D:/code/<project>",     # 下载落地目录
    "proxy": "http://127.0.0.1:7890",  # 本机 FlClash 的 mixed 端口；留空则不走代理
    "use_llm": True,                   # 用 LLM 从自然语言里抽项目名
    "auto_after_sync": False,          # 收藏同步跑完自动接一轮（scan→resolve→download）
    "min_confidence": 0.5,             # 低于这个置信度的候选不下不发（只留档）
    "max_per_run": 20,                 # 单轮最多处理多少个候选
    "max_mb": 1024,                    # 单个仓库下载体积上限（MB），防意外拖爆磁盘
    "timeout_connect": 15,
    "timeout_read": 300,
}
# GitHub 域名 → 兜底 IP。之所以要兜底：本机 DNS 走 198.18.0.2（fake-IP），
# 解析结果可能是个**连不通的**地址（实测 api.github.com 解析到 20.205.243.168，
# 该地址此刻直连与经代理全部 SSLError，而 140.82.121.6 同一个请求 1.5s 就 200）。
# 所以每个域名要多备几个，靠逐个试兜住。
XHSGH_FALLBACK_IPS = {
    "github.com": ("20.205.243.166", "140.82.121.4", "140.82.112.4", "20.201.28.151"),
    "api.github.com": ("140.82.121.6", "140.82.112.6", "20.205.243.168", "20.201.28.151"),
    "codeload.github.com": ("20.205.243.165", "140.82.121.9", "140.82.112.9"),
    "raw.githubusercontent.com": ("185.199.108.133", "185.199.109.133",
                                  "185.199.110.133", "185.199.111.133"),
    "objects.githubusercontent.com": ("185.199.108.133", "185.199.109.133"),
}
# GitHub 各服务共用同一批边缘 IP（实测 IP+Host 头指向别的子域一样能通），
# 所以某个子域的专用 IP 全挂时，拿这个池子当最后一层兜底。
XHSGH_SHARED_IPS = ("140.82.121.6", "140.82.121.4", "20.205.243.166",
                    "20.205.243.165", "140.82.112.6")
# host -> 上次成功的 IP。命中就排到候选首位，避免每次都从坏 IP 开始重试。
XHSGH_GOOD_IP = {}
XHSGH_GOOD_LOCK = threading.Lock()
XHSGH_SESSION = None
XHSGH_SESSION_LOCK = threading.Lock()
# GitHub 未认证 search API 限 10 次/分钟 → 必须节流，否则 batch 到第 11 个就 403。
XHSGH_SEARCH_INTERVAL = 7.0
XHSGH_SEARCH_JITTER = 1.5
XHSGH_LLM_DESC_LIMIT = 2000
XHSGH_LLM_INTERVAL = 1.2             # 连续调 LLM 之间的最小间隔

# github.com/<owner>/<repo> —— owner/repo 之外的路径都是站点功能页，不能当项目
XHSGH_URL_RE = re.compile(
    r"(?:https?://)?(?:www\.)?github\.com[:/]"
    r"([A-Za-z0-9][A-Za-z0-9_.-]{0,38})/([A-Za-z0-9][A-Za-z0-9_.-]{0,99})",
    re.I)
XHSGH_RESERVED_OWNER = {
    "topics", "search", "explore", "features", "marketplace", "sponsors", "orgs",
    "users", "settings", "about", "pricing", "login", "join", "apps", "trending",
    "collections", "events", "readme", "security", "enterprise", "team", "customer-stories",
    "solutions", "resources", "github", "notifications", "issues", "pulls", "new", "site",
}
XHSGH_SIGNAL_RE = re.compile(
    r"github|开源|源码|仓库|repo\b|star|标星|星标|下载安装|自建|部署|self-?host|项目地址|项目页",
    re.I)
# 给 SQL 用的同一套词（LOOSE 一点，只用来**排序**，不做过滤）
XHSGH_SIGNAL_WORDS = ("github", "开源", "源码", "仓库", "repo", "star", "标星", "星标",
                      "下载安装", "自建", "部署", "项目地址", "项目页")


def _xhsgh_signal_where(alias="f"):
    """拼「标题/正文含项目信号词」的 SQL 条件 + 参数。

    用途是**排序不是过滤**：有信号的笔记先扫（它们才真可能藏项目），但没信号词的
    仍留在队尾 —— 否则「单日涨了两万星，AI 逆向一切的项目火了」这种正文里既没
    写 github 也没写开源的笔记，就会被永久跳过。实测 503 篇有正文的收藏里，
    只有 53 篇带信号词，按收藏时间新→旧排的话前面几百条全是无关内容。
    """
    parts, args = [], []
    for w in XHSGH_SIGNAL_WORDS:
        parts.append("COALESCE(%s.title,'') LIKE ?" % alias)
        args.append("%%%s%%" % w)
        parts.append("COALESCE(%s.desc,'') LIKE ?" % alias)
        args.append("%%%s%%" % w)
    return "(" + " OR ".join(parts) + ")", args


# 进度（与 xhs_fav 的 XHSFAV_SYNC 同构：单进程 Flask，全局 dict + Lock）
XHSGH_JOB = {
    "running": False,
    "phase": "",          # scan | resolve | download | done | failed | cancelled
    "done": 0,
    "total": 0,
    "msg": "",
    "current": "",
    "started_at": 0,
    "finished_at": 0,
    "cancel": False,
    "stats": {},          # 各阶段小结，前端直接展示
}
XHSGH_JOB_LOCK = threading.Lock()


# ── 小工具 ────────────────────────────────────────────────────────────────
def _xhsgh_now():
    return datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S")


def _xhsgh_job_set(**kw):
    with XHSGH_JOB_LOCK:
        XHSGH_JOB.update(kw)


def _xhsgh_job_stats(**kw):
    with XHSGH_JOB_LOCK:
        stats = dict(XHSGH_JOB.get("stats") or {})
        stats.update(kw)
        XHSGH_JOB["stats"] = stats


def _xhsgh_cancelled():
    with XHSGH_JOB_LOCK:
        return bool(XHSGH_JOB["cancel"])


def _xhsgh_config():
    cfg = dict(XHSGH_DEFAULT_CONFIG)
    try:
        with get_db() as conn:
            row = conn.execute(
                "SELECT value FROM app_settings WHERE key=?", (XHSGH_CONFIG_KEY,)
            ).fetchone()
        if row:
            saved = json.loads(row["value"])
            if isinstance(saved, dict):
                for k, v in saved.items():
                    if k in cfg:
                        cfg[k] = v
    except Exception as exc:
        app_log("warn", "xhs_gh.config_load_failed", error=str(exc)[:120])
    return cfg


def _xhsgh_save_config(raw):
    cfg = dict(XHSGH_DEFAULT_CONFIG)
    for k, v in (raw or {}).items():
        if k in cfg:
            cfg[k] = v
    cfg["dest_dir"] = str(cfg.get("dest_dir") or "").strip() or XHSGH_DEFAULT_CONFIG["dest_dir"]
    cfg["proxy"] = str(cfg.get("proxy") or "").strip()
    cfg["use_llm"] = bool(cfg["use_llm"])
    cfg["auto_after_sync"] = bool(cfg["auto_after_sync"])
    try:
        cfg["min_confidence"] = min(max(float(cfg["min_confidence"]), 0.0), 1.0)
    except Exception:
        cfg["min_confidence"] = XHSGH_DEFAULT_CONFIG["min_confidence"]
    for key, lo, hi, dflt in (("max_per_run", 1, 200, 20), ("max_mb", 1, 10240, 1024),
                              ("timeout_connect", 3, 120, 15), ("timeout_read", 10, 3600, 300)):
        try:
            cfg[key] = min(max(int(cfg[key]), lo), hi)
        except Exception:
            cfg[key] = dflt
    with get_db() as conn:
        conn.execute(
            "INSERT OR REPLACE INTO app_settings (key, value, updated_at) "
            "VALUES (?,?,datetime('now','localtime'))",
            (XHSGH_CONFIG_KEY, json.dumps(cfg, ensure_ascii=False)),
        )
        conn.commit()
    return cfg


def _xhsgh_risky(text):
    try:
        return bool(detect_risk_terms(text or ""))
    except Exception:
        return False


# ── GitHub 网络层：域名被拦 → IP + Host 头绕行 ─────────────────────────────
def _xhsgh_fake_ip(ip):
    """本机 DNS 是 fake-IP 模式（198.18.0.0/15），解析到这一段的是占位地址，连不通。"""
    try:
        a, b = ip.split(".")[:2]
        return int(a) == 198 and int(b) in (18, 19)
    except Exception:
        return False


def _xhsgh_host_ips(host):
    ips = []
    with XHSGH_GOOD_LOCK:
        good = XHSGH_GOOD_IP.get(host)
    if good:
        ips.append(good)
    try:
        for info in socket.getaddrinfo(host, 443, proto=socket.IPPROTO_TCP):
            ip = info[4][0]
            if ip not in ips and ":" not in ip and not _xhsgh_fake_ip(ip):
                ips.append(ip)
    except Exception:
        pass
    for ip in XHSGH_FALLBACK_IPS.get(host, ()):
        if ip not in ips:
            ips.append(ip)
    for ip in XHSGH_SHARED_IPS:
        if ip not in ips:
            ips.append(ip)
    return ips


def _xhsgh_remember_ip(host, ip):
    with XHSGH_GOOD_LOCK:
        XHSGH_GOOD_IP[host] = ip


def _xhsgh_session():
    """复用一个 Session。trust_env=False 是关键：否则 requests 会去读 HTTP_PROXY /
    HTTPS_PROXY 环境变量，把「显式传 proxies 参数」的走向搅乱（agent shell 和工作台
    拉起的进程里都可能注入了代理变量，而我们有三条不同走向的路径要精确控制）。"""
    global XHSGH_SESSION
    with XHSGH_SESSION_LOCK:
        if XHSGH_SESSION is None:
            s = requests.Session()
            s.trust_env = False
            # 自己管重试（下面的 plan 就是重试），别让 urllib3 再叠一层
            s.mount("https://", requests.adapters.HTTPAdapter(
                pool_connections=8, pool_maxsize=8, max_retries=0))
            XHSGH_SESSION = s
        return XHSGH_SESSION


def _xhsgh_open(method, host, path, cfg, extra_headers=None, stream=False, data=None):
    """请求 GitHub。返回 requests.Response（状态码 <400），全失败则抛 RuntimeError。

    三条路依次试：IP+Host头+代理 → 域名+代理 → 域名直连。
    为什么 IP 排第一：本机代理按**域名**分流，github.com 被规则导去了直连（被墙），
    CONNECT 拿到 200 之后 TLS 握手立刻被打断；而 CONNECT 一个裸 IP 不匹配任何域名
    规则，走默认代理组反而是通的（实测 301/200）。所以这条不是"备选"，是主路径。
    """
    proxy = (cfg.get("proxy") or "").strip()
    proxies = {"http": proxy, "https": proxy} if proxy else None
    base_headers = {"User-Agent": "Mozilla/5.0 (compatible; xhs-fav-gh/1.0)", "Accept": "*/*"}
    if extra_headers:
        base_headers.update(extra_headers)
    timeout = (int(cfg.get("timeout_connect") or 15), int(cfg.get("timeout_read") or 300))

    plan = []
    for ip in _xhsgh_host_ips(host):
        if proxy:
            plan.append(("https://%s%s" % (ip, path), host, proxies))
    if proxy:
        plan.append(("https://%s%s" % (host, path), host, proxies))
    plan.append(("https://%s%s" % (host, path), host, None))   # 直连（网络干净时最快）

    last_err = "未知错误"
    for url, want_host, px in plan:
        headers = dict(base_headers)
        used_host = urllib.parse.urlsplit(url).hostname
        if used_host != want_host:
            headers["Host"] = want_host          # URL 里是 IP，必须把 Host 显式写回域名
        try:
            resp = _xhsgh_session().request(
                method, url, headers=headers, proxies=(px or {}),
                timeout=timeout, stream=stream, data=data,
                verify=False, allow_redirects=True)
            if resp.status_code < 400:
                if used_host != want_host:
                    _xhsgh_remember_ip(host, used_host)   # 下次直接从这个 IP 开始
                return resp
            last_err = "HTTP %s" % resp.status_code
            try:
                body = resp.text[:200]
                if body:
                    last_err += " " + body.replace("\n", " ")
            except Exception:
                pass
            resp.close()
        except Exception as exc:
            last_err = "%s: %s" % (type(exc).__name__, str(exc)[:140])
    raise RuntimeError("GitHub 请求失败（%s）：%s" % (host, last_err))


def _xhsgh_api_json(path, cfg, extra_headers=None):
    headers = {"Accept": "application/vnd.github+json"}
    if extra_headers:
        headers.update(extra_headers)
    resp = _xhsgh_open("GET", "api.github.com", path, cfg, extra_headers=headers)
    try:
        return resp.json()
    finally:
        resp.close()


# ── 阶段 1 · scan：从正文里抽候选项目 ──────────────────────────────────────
def _xhsgh_extract_links(text):
    """抓正文里的显式 github.com/owner/repo（含 git@github.com:owner/repo.git）。"""
    out = []
    for m in XHSGH_URL_RE.finditer(text or ""):
        owner, repo = m.group(1), m.group(2)
        if owner.lower() in XHSGH_RESERVED_OWNER:
            continue
        repo = re.sub(r"\.git$", "", repo, flags=re.I)
        repo = re.sub(r"[.,;)]+$", "", repo)
        if not owner or not repo:
            continue
        full = "%s/%s" % (owner, repo)
        if full.lower() not in [f.lower() for f in out]:
            out.append(full)
    return out


XHSGH_EXTRACT_PROMPT = (
    "下面是一条小红书笔记的正文。作者可能在推荐 GitHub 上的一个开源项目，"
    "但**通常不会给出链接**，项目名夹在中文里。\n"
    "请判断它在不在讲某个具体的开源/软件项目，并抽出可用于 GitHub 搜索的关键词。\n\n"
    "只输出 JSON（不要别的）：\n"
    "{\"projects\":[{\"name\":\"能拿去 GitHub 搜的名字，优先英文原名\","
    "\"owner\":\"作者或组织，拿不准留空\",\"evidence\":\"正文里能定位它的一句原话\","
    "\"confidence\":0.0}],\"reason\":\"一句话说明判断依据\"}\n\n"
    "规则：\n"
    "- 正文没在讲具体项目就返回空数组，宁缺勿滥。\n"
    "- 名字优先用正文里出现的英文原名（如 REA、omdrop-owl、FSearch、Replica）。\n"
    "  只有中文名时保留中文原文（如「高性价比人生指南」）。\n"
    "- 绝对不要把 GitHub / 开源 / 项目 / 工具 这种通用词当项目名。\n"
    "- 最多 3 个，confidence 按你有多确定它是真实存在的开源项目来给。\n"
    "- 不要输出政治敏感内容。\n\n"
    "标题：%s\n正文：\n%s"
)


def _xhsgh_llm_extract(title, desc):
    """LLM 抽取。返回 [{name, owner, evidence, confidence}]；失败返回 None（区别于空列表）。"""
    prompt = XHSGH_EXTRACT_PROMPT % ((title or "无标题")[:120],
                                     (desc or "")[:XHSGH_LLM_DESC_LIMIT])
    try:
        raw = call_glm_chat(
            [{"role": "user", "content": prompt}],
            temperature=0.2, max_tokens=2000, response_format={"type": "json_object"},
        )
        text = str(raw or "").strip()
        data = json.loads(text[text.index("{"):text.rindex("}") + 1])
    except Exception as exc:
        app_log("warn", "xhs_gh.llm_extract_failed", error=str(exc)[:150])
        return None
    items = []
    for it in (data.get("projects") or [])[:3]:
        name = str((it or {}).get("name") or "").strip()
        if not name or len(name) > 80:
            continue
        if name.lower() in ("github", "开源", "项目", "工具", "repo", "repository"):
            continue
        try:
            conf = float((it or {}).get("confidence") or 0)
        except Exception:
            conf = 0.0
        items.append({
            "name": name,
            "owner": str((it or {}).get("owner") or "").strip()[:40],
            "evidence": str((it or {}).get("evidence") or "").strip()[:200],
            "confidence": round(min(max(conf, 0.0), 1.0), 3),
        })
    return items


def _xhsgh_insert_candidate(note_id, title, query, source, confidence, evidence, conn=None):
    """插一条候选（幂等）。返回 True 表示新插入。

    「无项目」和「风控跳过」也会落一行 —— 它们是占位，靠 NOT EXISTS 让这篇笔记
    不再被反复重扫。但状态必须跟真候选区分开，否则前端会显示一堆「待确认」空条目。
    """
    status = source if source in ("none", "risk") else "candidate"
    sql = ("INSERT OR IGNORE INTO xhs_fav_gh_repos "
           "(note_id,note_title,query,source,confidence,evidence,status,attempts,"
           "created_at,updated_at) VALUES (?,?,?,?,?,?,?,0,?,?)")

    def _do(c):
        cur = c.execute(sql, (note_id, (title or "")[:200], query, source, confidence,
                              (evidence or "")[:500], status, _xhsgh_now(), _xhsgh_now()))
        return cur.rowcount > 0

    if conn is not None:
        return _do(conn)
    with get_db() as c:
        ok = _do(c)
        c.commit()
    return ok


def _xhsgh_scan_worker(limit, use_llm):
    try:
        cfg = _xhsgh_config()
        use_llm = bool(use_llm and cfg.get("use_llm"))
        sig_sql, sig_args = _xhsgh_signal_where("f")
        with get_db() as conn:
            rows = [dict(r) for r in conn.execute(
                "SELECT f.note_id,f.title,COALESCE(f.desc,'') AS d FROM xhs_favorites f "
                "WHERE f.detail_status='ok' AND COALESCE(f.desc,'')<>'' "
                "AND NOT EXISTS (SELECT 1 FROM xhs_fav_gh_repos g WHERE g.note_id=f.note_id) "
                "ORDER BY CASE WHEN %s THEN 0 ELSE 1 END, f.first_seen_at DESC LIMIT ?" % sig_sql,
                sig_args + [limit]).fetchall()]
        _xhsgh_job_set(total=len(rows), done=0, phase="scan",
                       msg="正在从 %d 篇笔记里找项目线索…" % len(rows))
        n_link = n_llm = n_none = 0
        last_llm = 0.0
        for idx, r in enumerate(rows, 1):
            if _xhsgh_cancelled():
                break
            note_id = r["note_id"]
            title = r["title"] or ""
            desc = r["d"] or ""
            _xhsgh_job_set(done=idx - 1, current=(title or note_id)[:60])
            if _xhsgh_risky(title + "\n" + desc):
                _xhsgh_insert_candidate(note_id, title, "", "risk", 0.0, "命中风控词，跳过", None)
                n_none += 1
                continue
            inserted = 0
            # 1) 显式链接：置信度最高，直接落 full_name
            for full in _xhsgh_extract_links(desc + "\n" + title):
                if _xhsgh_insert_candidate(note_id, title, full, "link", 0.99, "", None):
                    inserted += 1
            n_link += inserted
            # 2) 自然语言：有信号词才值得花 LLM 的钱
            if not inserted and use_llm and XHSGH_SIGNAL_RE.search(title + "\n" + desc):
                gap = time.time() - last_llm
                if gap < XHSGH_LLM_INTERVAL:
                    time.sleep(XHSGH_LLM_INTERVAL - gap)
                items = _xhsgh_llm_extract(title, desc)
                last_llm = time.time()
                if items:
                    for it in items:
                        if _xhsgh_insert_candidate(note_id, title, it["name"],
                                                   "llm:%s" % it["owner"] if it["owner"] else "llm",
                                                   it["confidence"], it["evidence"], None):
                            inserted += 1
                    n_llm += inserted
            if not inserted:
                # 留一条空记录占位，否则这篇会被反复重扫（NOT EXISTS 依赖有行）
                _xhsgh_insert_candidate(note_id, title, "", "none", 0.0, "", None)
                n_none += 1
        _xhsgh_job_set(done=len(rows))
        _xhsgh_job_stats(scan_notes=len(rows), scan_link=n_link, scan_llm=n_llm, scan_none=n_none)
        app_log("info", "xhs_gh.scan_done", notes=len(rows), link=n_link, llm=n_llm, none=n_none)
        return "扫了 %d 篇：链接直接命中 %d 个、LLM 抽出 %d 个、其余 %d 篇无项目" % (
            len(rows), n_link, n_llm, n_none)
    except Exception as exc:
        traceback.print_exc()
        raise RuntimeError("扫描失败：%s" % str(exc)[:200])


# ── 阶段 2 · resolve：候选名 → 确认 repo ───────────────────────────────────
def _xhsgh_parse_full(name):
    """把 'owner/repo' 拆开；不是两段就返回 ("","")。"""
    s = (name or "").strip().strip("/")
    if "/" in s:
        a, b = s.split("/", 1)
        if a and b and "/" not in b:
            return a, b
    return "", ""


def _xhsgh_repo_meta(item):
    return {
        "full_name": item.get("full_name") or "",
        "html_url": item.get("html_url") or "",
        "description": (item.get("description") or "")[:300],
        "stars": int(item.get("stargazers_count") or 0),
        "default_branch": item.get("default_branch") or "main",
        "fork": bool(item.get("fork")),
        "archived": bool(item.get("archived")),
    }


def _xhsgh_score(query, item, owner_hint=""):
    """候选名和仓库名的匹配分。名字像不像为主，owner 命中/星标/归档做加减。"""
    q = (query or "").strip().lower().replace(" ", "-")
    name = (item.get("name") or "").lower()
    if not q or not name:
        return 0.0
    if q == name:
        score = 1.0
    elif q in name or name in q:
        score = 0.82
    else:
        score = difflib.SequenceMatcher(None, q, name).ratio() * 0.75
    full = (item.get("full_name") or "").lower()
    owner = full.split("/")[0] if "/" in full else ""
    if owner_hint and owner == owner_hint.strip().lower():
        score += 0.18
    if item.get("archived"):
        score -= 0.15
    if item.get("fork"):
        score -= 0.1
    desc = (item.get("description") or "").lower()
    if q and desc and q in desc:
        score += 0.05
    score += min(int(item.get("stargazers_count") or 0) / 300000.0, 0.12)
    # 故意**不**封顶到 1.0：名字完全相同时所有同名仓库都拿到 1.0，owner_hint 的加成
    # 会被 min() 吃掉，排序就退化成拼 star 数（实测搜 "Strata" 时 Niko1221 和
    # OpenGamma 并列 1.000，hint 形同虚设）。超 1 的值只在内部排序用，返回前再夹回 1。
    return round(max(score, 0.0), 3)


def _xhsgh_search(query, cfg, owner_hint=""):
    """搜仓库，返回按匹配分降序的候选列表（最多 5 条）。"""
    q = (query or "").strip()
    if not q:
        return []
    params = {"q": q, "per_page": 8, "sort": "stars", "order": "desc"}
    path = "/search/repositories?" + urllib.parse.urlencode(params)
    data = _xhsgh_api_json(path, cfg)
    items = data.get("items") or []
    out = []
    for it in items:
        meta = _xhsgh_repo_meta(it)
        if not meta["full_name"]:
            continue
        meta["match"] = _xhsgh_score(q, it, owner_hint)
        out.append(meta)
    out.sort(key=lambda m: -m["match"])
    for m in out:                    # 内部排序分可能 >1，对外展示夹回 0~1
        m["match"] = round(min(m["match"], 1.0), 3)
    return out[:5]


def _xhsgh_resolve_worker(limit, force=False, only_ids=None):
    try:
        cfg = _xhsgh_config()
        min_conf = float(cfg.get("min_confidence") or 0.5)
        cols = "id,note_id,note_title,query,source,confidence"
        if only_ids:
            # 手动点「确认仓库」：不再看 status / 置信度，用户点了就是要跑
            marks = ",".join("?" * len(only_ids))
            sql = ("SELECT %s FROM xhs_fav_gh_repos WHERE id IN (%s) "
                   "AND COALESCE(query,'')<>''" % (cols, marks))
            args = [int(i) for i in only_ids]
        else:
            cond = ("status='candidate'" if not force
                    else "status IN ('candidate','notfound')")
            sql = ("SELECT %s FROM xhs_fav_gh_repos WHERE %s AND COALESCE(query,'')<>'' "
                   "AND confidence>=? ORDER BY confidence DESC LIMIT ?" % (cols, cond))
            args = [min_conf, limit]
        with get_db() as conn:
            rows = [dict(r) for r in conn.execute(sql, args).fetchall()]
        _xhsgh_job_set(phase="resolve", total=len(rows), done=0,
                       msg="正在把 %d 个线索对上 GitHub 仓库…" % len(rows))
        ok = notfound = failed = 0
        for idx, r in enumerate(rows, 1):
            if _xhsgh_cancelled():
                break
            _xhsgh_job_set(done=idx - 1, current=(r["query"] or "")[:60])
            try:
                owner, repo = _xhsgh_parse_full(r["query"])
                meta = None
                owner_hint = ""
                if owner and repo:
                    # 已经是 owner/repo（来自显式链接）→ 直接问 API，不用搜索（省配额）
                    info = _xhsgh_api_json("/repos/%s/%s" % (owner, repo), cfg)
                    if info.get("full_name"):
                        meta = _xhsgh_repo_meta(info)
                        meta["match"] = 1.0
                else:
                    if ":" in (r["source"] or ""):
                        owner_hint = r["source"].split(":", 1)[1]
                    cands = _xhsgh_search(r["query"], cfg, owner_hint)
                    time.sleep(XHSGH_SEARCH_INTERVAL + random.uniform(0, XHSGH_SEARCH_JITTER))
                    if cands:
                        meta = cands[0]
                if not meta:
                    with get_db() as conn:
                        conn.execute(
                            "UPDATE xhs_fav_gh_repos SET status='notfound',attempts=attempts+1,"
                            "error='GitHub 上没有匹配的仓库',updated_at=? WHERE id=?",
                            (_xhsgh_now(), r["id"]))
                        conn.commit()
                    notfound += 1
                    continue
                with get_db() as conn:
                    conn.execute(
                        "UPDATE xhs_fav_gh_repos SET status='resolved',full_name=?,html_url=?,"
                        "description=?,stars=?,default_branch=?,confidence=?,attempts=attempts+1,"
                        "error='',updated_at=? WHERE id=?",
                        (meta["full_name"], meta["html_url"], meta["description"], meta["stars"],
                         meta["default_branch"], max(float(r["confidence"] or 0), meta["match"]),
                         _xhsgh_now(), r["id"]))
                    conn.commit()
                ok += 1
            except Exception as exc:
                failed += 1
                with get_db() as conn:
                    conn.execute(
                        "UPDATE xhs_fav_gh_repos SET attempts=attempts+1,error=?,updated_at=? "
                        "WHERE id=?", (str(exc)[:300], _xhsgh_now(), r["id"]))
                    conn.commit()
                app_log("warn", "xhs_gh.resolve_failed", query=r["query"], error=str(exc)[:150])
        _xhsgh_job_set(done=len(rows))
        _xhsgh_job_stats(resolve_ok=ok, resolve_notfound=notfound, resolve_failed=failed)
        app_log("info", "xhs_gh.resolve_done", ok=ok, notfound=notfound, failed=failed)
        return "对上 %d 个仓库，%d 个搜不到，%d 个出错" % (ok, notfound, failed)
    except Exception as exc:
        traceback.print_exc()
        raise RuntimeError("确认仓库失败：%s" % str(exc)[:200])


# ── 阶段 3 · download：拉 tar.gz 解压 ──────────────────────────────────────
def _xhsgh_safe_extract(tar_path, target_dir):
    """解压并剥掉 tar 包的顶层目录（GitHub 打的是 <repo>-<branch>/）。
    逐条校验成员名防路径穿越 —— 别信第三方压缩包里的路径。"""
    os.makedirs(target_dir, exist_ok=True)
    base = os.path.abspath(target_dir)
    n_files = 0
    with tarfile.open(tar_path, "r:gz") as tf:
        members = []
        for m in tf.getmembers():
            parts = m.name.split("/", 1)
            if len(parts) < 2 or not parts[1]:
                continue                      # 顶层目录本身，跳过
            rel = parts[1]
            segs = rel.replace("\\", "/").split("/")
            if os.path.isabs(rel) or ".." in segs:
                raise RuntimeError("压缩包内含非法路径：%s" % m.name[:120])
            m2 = copy.copy(m)
            m2.name = rel
            members.append(m2)
        try:
            tf.extractall(base, members=members, filter="data")
        except TypeError:                     # Python < 3.12 没有 filter 参数
            tf.extractall(base, members=members)
        n_files = sum(1 for m in members if m.isfile())
    return n_files


def _xhsgh_download_one(full_name, branch, cfg):
    """下单个仓库。返回 dict(auto_path, size, files, msg)。已存在则跳过。"""
    owner, repo = _xhsgh_parse_full(full_name)
    if not owner or not repo:
        raise RuntimeError("仓库名不合法：%s" % full_name)
    dest_root = os.path.abspath(cfg.get("dest_dir") or XHSGH_DEFAULT_CONFIG["dest_dir"])
    os.makedirs(dest_root, exist_ok=True)
    target = os.path.join(dest_root, repo)
    if os.path.isdir(target) and os.listdir(target):
        n = sum(len(fs) for _, _, fs in os.walk(target))
        return {"auto_path": target, "size": 0, "files": n, "skipped": True,
                "msg": "目录已存在（%d 个文件），跳过" % n}
    branch = (branch or "main").strip() or "main"
    max_bytes = int(cfg.get("max_mb") or 1024) * 1024 * 1024
    path = "/%s/%s/tar.gz/refs/heads/%s" % (owner, repo, branch)
    resp = _xhsgh_open("GET", "codeload.github.com", path, cfg, stream=True)
    tmp_fd, tmp_path = tempfile.mkstemp(suffix=".tar.gz", prefix="xhsgh_")
    os.close(tmp_fd)
    size = 0
    try:
        total = int(resp.headers.get("Content-Length") or 0)
        with open(tmp_path, "wb") as fh:
            for chunk in resp.iter_content(131072):
                if not chunk:
                    continue
                size += len(chunk)
                if size > max_bytes:
                    raise RuntimeError("超过体积上限 %d MB，已中止" % (max_bytes // 1048576))
                fh.write(chunk)
        if total and size < total:
            raise RuntimeError("下载不完整（%d/%d 字节）" % (size, total))
        resp.close()
        files = _xhsgh_safe_extract(tmp_path, target)
        return {"auto_path": target, "size": size, "files": files,
                "msg": "已下载 %s（%.1f MB，%d 个文件）" % (repo, size / 1048576.0, files)}
    except Exception:
        # 半成品目录留着比没有更糟：下次会误判成"已存在"而跳过
        if os.path.isdir(target):
            shutil.rmtree(target, ignore_errors=True)
        raise
    finally:
        try:
            os.remove(tmp_path)
        except Exception:
            pass


def _xhsgh_download_worker(limit, only_ids=None):
    try:
        cfg = _xhsgh_config()
        with get_db() as conn:
            if only_ids:
                marks = ",".join("?" * len(only_ids))
                rows = [dict(r) for r in conn.execute(
                    "SELECT DISTINCT full_name,default_branch FROM xhs_fav_gh_repos "
                    "WHERE full_name<>'' AND id IN (%s)" % marks, list(only_ids)).fetchall()]
            else:
                rows = [dict(r) for r in conn.execute(
                    "SELECT full_name,MAX(default_branch) AS default_branch FROM xhs_fav_gh_repos "
                    "WHERE status='resolved' AND full_name<>'' "
                    "GROUP BY full_name ORDER BY MAX(stars) DESC LIMIT ?", (limit,)).fetchall()]
        _xhsgh_job_set(phase="download", total=len(rows), done=0,
                       msg="准备下载 %d 个仓库…" % len(rows))
        ok = failed = skipped = 0
        for idx, r in enumerate(rows, 1):
            if _xhsgh_cancelled():
                break
            full = r["full_name"]
            _xhsgh_job_set(done=idx - 1, current=full)
            try:
                res = _xhsgh_download_one(full, r.get("default_branch"), cfg)
                if res.get("skipped"):
                    skipped += 1
                else:
                    ok += 1
                with get_db() as conn:
                    conn.execute(
                        "UPDATE xhs_fav_gh_repos SET status='ok',local_path=?,size_bytes=?,"
                        "file_count=?,error=?,updated_at=? WHERE full_name=?",
                        (res["auto_path"], res.get("size") or 0, res.get("files") or 0,
                         res.get("msg") or "", _xhsgh_now(), full))
                    conn.commit()
            except Exception as exc:
                failed += 1
                with get_db() as conn:
                    conn.execute(
                        "UPDATE xhs_fav_gh_repos SET status='failed',attempts=attempts+1,"
                        "error=?,updated_at=? WHERE full_name=?",
                        (str(exc)[:300], _xhsgh_now(), full))
                    conn.commit()
                app_log("warn", "xhs_gh.download_failed", repo=full, error=str(exc)[:160])
        _xhsgh_job_set(done=len(rows))
        _xhsgh_job_stats(dl_ok=ok, dl_skipped=skipped, dl_failed=failed)
        app_log("info", "xhs_gh.download_done", ok=ok, skipped=skipped, failed=failed)
        return "下载完成 %d 个（已存在跳过 %d，失败 %d）" % (ok, skipped, failed)
    except Exception as exc:
        traceback.print_exc()
        raise RuntimeError("下载失败：%s" % str(exc)[:200])


# ── 流水线 ────────────────────────────────────────────────────────────────
def _xhsgh_pipeline_worker(scan_limit, limit, use_llm):
    """一条龙。收尾（清 running）交给 _xhsgh_start 里的 _runner 统一做。"""
    parts = []
    if not _xhsgh_cancelled():
        parts.append(_xhsgh_scan_worker(scan_limit, use_llm))
    if not _xhsgh_cancelled():
        parts.append(_xhsgh_resolve_worker(limit))
    if not _xhsgh_cancelled():
        parts.append(_xhsgh_download_worker(limit))
    return "。".join(parts)


def _xhsgh_start(kind, **kw):
    """起一个后台任务。kind ∈ scan|resolve|download|pipeline。"""
    with XHSGH_JOB_LOCK:
        if XHSGH_JOB["running"]:
            return False, "已有任务在跑，先等它结束或中断"
        XHSGH_JOB.update({"running": True, "phase": kind, "done": 0, "total": 0,
                          "msg": "已启动", "current": "", "cancel": False,
                          "started_at": time.time(), "finished_at": 0, "stats": {}})
    if kind == "scan":
        target = _xhsgh_scan_worker
        args = (kw.get("limit") or 200, kw.get("use_llm", True))
    elif kind == "resolve":
        target = _xhsgh_resolve_worker
        args = (kw.get("limit") or 50, bool(kw.get("force")), kw.get("ids"))
    elif kind == "download":
        target = _xhsgh_download_worker
        args = (kw.get("limit") or 20, kw.get("ids"))
    else:
        target = _xhsgh_pipeline_worker
        args = (kw.get("scan_limit") or 200, kw.get("limit") or 20, kw.get("use_llm", True))

    def _runner():
        """统一收尾。踩过：早先只有 pipeline 分支清了 running，单跑 scan/resolve/
        download 时任务永远显示"运行中"，把后续所有任务都挡在"已有任务在跑"外面。"""
        try:
            msg = target(*args) or ""
            cancelled = _xhsgh_cancelled()
            if cancelled:
                msg = ("已中断。" + msg) if msg else "已中断"
            _xhsgh_job_set(running=False, current="", finished_at=time.time(),
                           phase=("cancelled" if cancelled else "done"), msg=msg[:400])
            app_log("info", "xhs_gh.job_done", kind=kind,
                    phase=("cancelled" if cancelled else "done"))
        except Exception as exc:
            traceback.print_exc()
            _xhsgh_job_set(running=False, current="", phase="failed",
                           finished_at=time.time(), msg=str(exc)[:300])
            app_log("error", "xhs_gh.job_failed", kind=kind, error=str(exc)[:200])

    threading.Thread(target=_runner, daemon=True).start()
    app_log("info", "xhs_gh.start", kind=kind)
    return True, "已启动"


def _xhsgh_maybe_auto():
    """收藏同步跑完后由 xhs_fav.py 调用（配置开启才动）。失败绝不影响收藏同步。"""
    try:
        cfg = _xhsgh_config()
        if not cfg.get("auto_after_sync"):
            return
        ok, msg = _xhsgh_start("pipeline", scan_limit=200,
                               limit=int(cfg.get("max_per_run") or 20), use_llm=True)
        if not ok:
            app_log("info", "xhs_gh.auto_skipped", reason=msg)
    except Exception as exc:
        app_log("warn", "xhs_gh.auto_failed", error=str(exc)[:150])


# ── 路由 ──────────────────────────────────────────────────────────────────
@app.route("/api/xhs/fav/gh/status", methods=["GET"])
def xhs_gh_status():
    with get_db() as conn:
        def cnt(sql, args=()):
            return conn.execute(sql, args).fetchone()["c"]
        total = cnt("SELECT COUNT(*) c FROM xhs_fav_gh_repos")
        cand = cnt("SELECT COUNT(*) c FROM xhs_fav_gh_repos WHERE status='candidate'")
        resolved = cnt("SELECT COUNT(*) c FROM xhs_fav_gh_repos WHERE status='resolved'")
        ok = cnt("SELECT COUNT(*) c FROM xhs_fav_gh_repos WHERE status='ok'")
        failed = cnt("SELECT COUNT(*) c FROM xhs_fav_gh_repos WHERE status='failed'")
        notfound = cnt("SELECT COUNT(*) c FROM xhs_fav_gh_repos WHERE status='notfound'")
        scanned = cnt("SELECT COUNT(DISTINCT note_id) c FROM xhs_fav_gh_repos")
        with_desc = cnt("SELECT COUNT(*) c FROM xhs_favorites WHERE detail_status='ok' "
                        "AND COALESCE(desc,'')<>''")
    with XHSGH_JOB_LOCK:
        job = dict(XHSGH_JOB)
    cfg = _xhsgh_config()
    return jsonify({
        "ok": True, "config": cfg, "job": job,
        "stats": {"total": total, "candidate": cand, "resolved": resolved, "ok": ok,
                  "failed": failed, "notfound": notfound,
                  "scanned_notes": scanned, "syncable_notes": with_desc,
                  "dest_dir": cfg.get("dest_dir")},
    })


@app.route("/api/xhs/fav/gh/list", methods=["GET"])
def xhs_gh_list():
    page = max(int(request.args.get("page") or 1), 1)
    size = min(max(int(request.args.get("size") or 30), 1), 200)
    flt = (request.args.get("filter") or "all").strip()
    q = (request.args.get("q") or "").strip()
    where, args = [], []
    if flt == "ok":
        where.append("status='ok'")
    elif flt == "actionable":
        where.append("status IN ('candidate','resolved','failed')")
    elif flt == "failed":
        where.append("status IN ('failed','notfound')")
    elif flt in ("candidate", "resolved", "ok", "failed", "notfound"):
        where.append("status=?")
        args.append(flt)
    if q:
        where.append("(query LIKE ? OR full_name LIKE ? OR note_title LIKE ?)")
        args += ["%%%s%%" % q] * 3
    sql_where = (" WHERE " + " AND ".join(where)) if where else ""
    order = ("ORDER BY CASE status WHEN 'resolved' THEN 0 WHEN 'candidate' THEN 1 "
             "WHEN 'failed' THEN 2 WHEN 'notfound' THEN 3 ELSE 4 END, confidence DESC, id DESC")
    with get_db() as conn:
        total = conn.execute("SELECT COUNT(*) c FROM xhs_fav_gh_repos" + sql_where,
                             args).fetchone()["c"]
        rows = [dict(r) for r in conn.execute(
            "SELECT * FROM xhs_fav_gh_repos" + sql_where + " " + order + " LIMIT ? OFFSET ?",
            args + [size, (page - 1) * size]).fetchall()]
    return jsonify({"ok": True, "total": total, "page": page, "size": size, "items": rows})


@app.route("/api/xhs/fav/gh/start", methods=["POST"])
def xhs_gh_start():
    data = request.get_json(force=True, silent=True) or {}
    kind = str(data.get("kind") or "pipeline").strip()
    if kind not in ("scan", "resolve", "download", "pipeline"):
        return jsonify({"ok": False, "msg": "kind 只支持 scan/resolve/download/pipeline"}), 400
    ids = data.get("ids")
    if ids is not None and not isinstance(ids, list):
        return jsonify({"ok": False, "msg": "ids 必须是数组"}), 400
    ok, msg = _xhsgh_start(
        kind,
        limit=int(data.get("limit") or 0) or None,
        scan_limit=int(data.get("scan_limit") or 0) or None,
        use_llm=bool(data.get("use_llm", True)),
        force=bool(data.get("force")),
        ids=[int(i) for i in (ids or [])] or None,
    )
    return jsonify({"ok": ok, "msg": msg}), (200 if ok else 400)


@app.route("/api/xhs/fav/gh/cancel", methods=["POST"])
def xhs_gh_cancel():
    with XHSGH_JOB_LOCK:
        if not XHSGH_JOB["running"]:
            return jsonify({"ok": False, "msg": "当前没有在跑的任务"}), 400
        XHSGH_JOB["cancel"] = True
    return jsonify({"ok": True, "msg": "已请求中断"})


@app.route("/api/xhs/fav/gh/job", methods=["GET"])
def xhs_gh_job():
    with XHSGH_JOB_LOCK:
        return jsonify({"ok": True, **dict(XHSGH_JOB)})


@app.route("/api/xhs/fav/gh/config", methods=["GET", "POST"])
def xhs_gh_config_api():
    if request.method == "GET":
        return jsonify({"ok": True, "config": _xhsgh_config()})
    data = request.get_json(force=True, silent=True) or {}
    cfg = _xhsgh_save_config(data)
    return jsonify({"ok": True, "config": cfg, "msg": "已保存"})


@app.route("/api/xhs/fav/gh/candidate", methods=["DELETE", "POST"])
def xhs_gh_candidate_edit():
    """手动改/删候选：用户看到 LLM 认错了，能自己纠正或丢掉。"""
    data = request.get_json(force=True, silent=True) or {}
    cid = int(data.get("id") or 0)
    if not cid:
        return jsonify({"ok": False, "msg": "缺少 id"}), 400
    if request.method == "DELETE" or data.get("action") == "delete":
        with get_db() as conn:
            conn.execute("DELETE FROM xhs_fav_gh_repos WHERE id=?", (cid,))
            conn.commit()
        return jsonify({"ok": True, "msg": "已删除"})
    query = str(data.get("query") or "").strip()
    full = str(data.get("full_name") or "").strip()
    with get_db() as conn:
        if full:
            conn.execute(
                "UPDATE xhs_fav_gh_repos SET query=?,full_name=?,status='resolved',"
                "error='',updated_at=? WHERE id=?",
                (query or full, full, _xhsgh_now(), cid))
        else:
            conn.execute(
                "UPDATE xhs_fav_gh_repos SET query=?,status='candidate',full_name='',"
                "error='',updated_at=? WHERE id=?", (query, _xhsgh_now(), cid))
        conn.commit()
    return jsonify({"ok": True, "msg": "已更新"})


@app.route("/api/xhs/fav/gh/open-dir", methods=["POST"])
def xhs_gh_open_dir():
    """在资源管理器里打开某个仓库目录（本地应用，直接 explorer 即可）。"""
    data = request.get_json(force=True, silent=True) or {}
    cid = int(data.get("id") or 0)
    with get_db() as conn:
        row = conn.execute("SELECT local_path FROM xhs_fav_gh_repos WHERE id=?",
                           (cid,)).fetchone()
    if not row or not row["local_path"] or not os.path.isdir(row["local_path"]):
        return jsonify({"ok": False, "msg": "目录不存在"}), 400
    try:
        os.startfile(row["local_path"])       # noqa: S606  仅本地个人应用
    except Exception as exc:
        return jsonify({"ok": False, "msg": str(exc)[:150]}), 500
    return jsonify({"ok": True, "msg": "已打开"})
