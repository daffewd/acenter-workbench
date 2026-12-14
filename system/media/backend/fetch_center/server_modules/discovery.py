# -*- coding: utf-8 -*-
# Loaded by backend/server.py into the shared Flask runtime namespace.

import copy
import hashlib
import random
import threading
import time
import urllib.parse

def discovery_platform_items():
    items = []
    for key, url in PLATFORM_DISCOVERY_URLS.items():
        if key not in PLATFORM_NAMES:
            continue
        group = PLATFORM_GROUPS.get(key, "overseas")
        items.append({
            "value": key,
            "label": PLATFORM_NAMES.get(key, key),
            "group": group,
            "group_label": PLATFORM_GROUP_LABELS.get(group, group),
            "discover_url": url,
            "login_url": PLATFORM_LOGIN_URLS.get(key, url),
            "creator_url": PLATFORM_CREATOR_URLS.get(key, url),
            "icon_url": PLATFORM_ICON_URLS.get(key),
        })
    items.sort(key=lambda item: (
        0 if item["group"] == "domestic" else 1,
        item["label"],
        item["value"],
    ))
    return items


DISCOVERY_JOB_TTL_SECONDS = 1800
DISCOVERY_JOBS = {}
DISCOVERY_JOBS_LOCK = threading.Lock()
DISCOVERY_ACTIVE_PAGES = {}
DISCOVERY_ACTIVE_PAGES_LOCK = threading.Lock()


def _new_discovery_job_id():
    raw = "%s-%s-%s" % (time.time(), random.random(), threading.get_ident())
    return hashlib.md5(raw.encode("utf-8")).hexdigest()[:16]


def _trim_discovery_jobs():
    cutoff = time.time() - DISCOVERY_JOB_TTL_SECONDS
    with DISCOVERY_JOBS_LOCK:
        for job_id in list(DISCOVERY_JOBS.keys()):
            if DISCOVERY_JOBS.get(job_id, {}).get("updated_at", 0) < cutoff:
                DISCOVERY_JOBS.pop(job_id, None)


def _discovery_job_update(job_id, **updates):
    if not job_id:
        return
    now = time.time()
    with DISCOVERY_JOBS_LOCK:
        job = DISCOVERY_JOBS.get(job_id)
        if not job:
            return
        for key, value in updates.items():
            if key == "progress" and isinstance(value, list):
                job[key] = copy.deepcopy(value)
            elif key == "posts" and isinstance(value, list):
                job[key] = copy.deepcopy(value)
                job["actual_count"] = len(value)
            else:
                job[key] = copy.deepcopy(value)
        job["updated_at"] = now
    try:
        persist = globals().get("persist_task_snapshot")
        if callable(persist):
            persist(job_id)
    except Exception:
        pass


def _discovery_job_snapshot(job_id):
    with DISCOVERY_JOBS_LOCK:
        job = DISCOVERY_JOBS.get(job_id)
        return copy.deepcopy(job) if job else None


def _discovery_job_stop_requested(job_id):
    if not job_id:
        return False
    with DISCOVERY_JOBS_LOCK:
        job = DISCOVERY_JOBS.get(job_id) or {}
        return bool(job.get("stop_requested"))


def _raise_if_discovery_job_stopped(job_id):
    if _discovery_job_stop_requested(job_id):
        raise RuntimeError("discovery_stopped_by_user")


def _set_discovery_active_page(job_id, page):
    if not job_id:
        return
    with DISCOVERY_ACTIVE_PAGES_LOCK:
        if page:
            DISCOVERY_ACTIVE_PAGES[job_id] = page
        else:
            DISCOVERY_ACTIVE_PAGES.pop(job_id, None)


def _stop_discovery_active_page(job_id):
    with DISCOVERY_ACTIVE_PAGES_LOCK:
        page = DISCOVERY_ACTIVE_PAGES.get(job_id)
    if not page:
        return {"ok": False, "reason": "page_not_open"}
    return close_chrome_page(page, reason="discovery_stopped_by_user", delay=0)


def _discovery_progress_snapshot(progress, extra_step=None):
    steps = copy.deepcopy(progress or [])
    if extra_step:
        keys = [step.get("key") for step in steps if isinstance(step, dict)]
        if extra_step.get("key") in keys:
            for step in steps:
                if isinstance(step, dict) and step.get("key") == extra_step.get("key"):
                    step.update(copy.deepcopy(extra_step))
                    break
        else:
            steps.append(copy.deepcopy(extra_step))
    return steps


def _discovery_job_live_update(job_id, progress=None, posts=None, platform=None, msg=None, target_count=None, **extra):
    if not job_id:
        return
    updates = {}
    if progress is not None:
        updates["progress"] = _discovery_progress_snapshot(progress)
    if posts is not None:
        live_posts = list(posts or [])
        if platform:
            live_posts = sort_discovery_posts_for_display(live_posts, platform=platform)
        # 帖子信息一抓完就排队做 AI 总结，已有结果（含「分析中」占位）挂回帖子，前端旁边即时显示
        try:
            insight_platform = platform or (DISCOVERY_JOBS.get(job_id) or {}).get("platform")
            summary_schedule(job_id, insight_platform, live_posts)
            summary_attach(job_id, live_posts)
        except Exception as exc:
            app_log("warn", "insight.hook_failed", error=str(exc)[:200])
        updates["posts"] = live_posts
    if msg:
        updates["msg"] = msg
    if target_count is not None:
        updates["target_count"] = target_count
    updates.update(extra)
    _discovery_job_update(job_id, **updates)


def _clean_discovery_search_keyword(value):
    keyword = _clean_discovery_text(value, 160)
    keyword = re.sub(r"\s+", " ", keyword).strip()
    return keyword[:120]


def instagram_hashtag(keyword):
    """关键词 → IG 话题标签（不含 #）。

    话题不能带空格/标点：「muse ai」「#Muse」→ museai / muse，保留字母数字下划线（含中文等）。
    """
    value = _clean_discovery_search_keyword(keyword).lstrip("#＃").strip()
    return re.sub(r"[^\w]", "", value, flags=re.UNICODE).lower()


def discovery_search_url(platform, keyword):
    keyword = _clean_discovery_search_keyword(keyword)
    if not keyword:
        return ""
    encoded = urllib.parse.quote(keyword)
    if platform == "reddit":
        return "https://www.reddit.com/search/?q=%s&type=link" % encoded
    if platform == "tiktok":
        return "https://www.tiktok.com/search/video?q=%s" % encoded
    if platform == "instagram":
        tag = instagram_hashtag(keyword)
        return "https://www.instagram.com/explore/tags/%s/" % urllib.parse.quote(tag) if tag else ""
    if platform == "x":
        return "https://x.com/search?q=%s&src=typed_query" % encoded
    if platform == "product_hunt":
        return "https://www.producthunt.com/search?q=%s" % encoded
    if platform == "bilibili":
        # B 站搜索页不登录也能拿到列表（视频卡片结构稳定）
        return "https://search.bilibili.com/all?keyword=%s" % encoded
    if platform == "xiaohongshu":
        # 小红书网页搜索必须登录；把来源固定成 web_explore_feed，结果页结构最稳定
        return ("https://www.xiaohongshu.com/search_result?keyword=%s"
                "&source=web_explore_feed&type=51") % encoded
    return ""


# ── Reddit 社区（subreddit）搜索 ───────────────────────────────────────────
# /subreddits/search.json 在本机出口会被 Reddit 直接 403，只能借桌面那个已登录的
# Chrome 打开「社区」标签页，读服务端渲染出来的卡片（和人工搜索看到的一致）。
REDDIT_COMMUNITY_CACHE = {}
REDDIT_COMMUNITY_CACHE_TTL = 900
REDDIT_COMMUNITY_LOCK = threading.Lock()
REDDIT_COMMUNITY_MAX_LIMIT = 30
REDDIT_COMMUNITY_STAT_LABELS = (
    ("weekly visitors", "周访客"),
    ("周访客", "周访客"),
    ("weekly contributions", "周贡献"),
    ("周贡献", "周贡献"),
    ("members", "成员"),
    ("成员", "成员"),
    ("subscribers", "订阅"),
    ("订阅", "订阅"),
)
REDDIT_COMMUNITY_EXTRACT_JS = r"""
(() => {
  const seen = new Set();
  const out = [];
  for (const a of Array.from(document.querySelectorAll('a[href^="/r/"]'))) {
    const m = (a.getAttribute('href') || '').match(/^\/r\/([A-Za-z0-9_\-]+)\/?$/);
    if (!m) continue;
    const name = m[1];
    if (seen.has(name.toLowerCase())) continue;
    let card = null, node = a;
    for (let i = 0; i < 7 && node.parentElement; i++) {
      node = node.parentElement;
      const t = node.innerText || '';
      if (t.length < 2000 && /(weekly visitors|weekly contributions|周访客|周贡献)/.test(t)) { card = node; break; }
    }
    if (!card) continue;
    seen.add(name.toLowerCase());
    const lines = (card.innerText || '').split('\n').map(s => s.trim()).filter(s => s && s !== '·');
    const statIdx = lines.findIndex(s => /(weekly visitors|weekly contributions|周访客|周贡献)/.test(s));
    const stats = statIdx >= 0 ? lines.slice(statIdx, statIdx + 2) : [];
    const body = statIdx >= 0 ? lines.slice(0, statIdx) : lines;
    const img = card.querySelector('img');
    // 人数在 <faceplate-number number="8355"> 的属性里，文字是懒渲染的，读属性才稳
    const nums = Array.from(card.querySelectorAll('faceplate-number')).map(x => x.getAttribute('number') || '');
    out.push({
      nums: nums,
      name: name,
      url: 'https://www.reddit.com/r/' + name + '/',
      prefixed: body[1] || ('r/' + name),
      description: body.slice(2).join(' ').trim().slice(0, 400),
      stats: stats,
      icon: img ? img.src : ''
    });
  }
  return JSON.stringify({count: out.length, items: out});
})()
"""


def normalize_reddit_community(value):
    """把 r/xxx、完整链接、裸社区名统一成 xxx。"""
    name = str(value or "").strip()
    name = re.sub(r"^https?://([a-z0-9]+\.)?reddit\.com/", "", name, flags=re.I)
    name = name.split("?")[0].strip("/")
    if name.lower().startswith("r/"):
        name = name[2:]
    return re.sub(r"[^0-9A-Za-z_\-]", "", name)


def reddit_community_url(name, sort="hot"):
    return "https://www.reddit.com/r/%s/%s/" % (name, sort)


def reddit_community_search_url(name, keyword):
    """社区内搜索（Reddit 搜索框里的「在 r/xxx 中搜索」）。"""
    return "https://www.reddit.com/r/%s/search/?q=%s&restrict_sr=1&sort=relevance" % (
        name, urllib.parse.quote_plus(str(keyword or "").strip()),
    )


def discovery_url_for(platform, keyword, community=""):
    """社区优先：社区内搜索 > 社区热帖 > 平台内搜索 > 平台发现流。"""
    if community:
        return reddit_community_search_url(community, keyword) if keyword else reddit_community_url(community)
    return discovery_search_url(platform, keyword)


def _reddit_community_stat_value(line):
    """取统计行开头的数字（8.4K / 542）；只有标签没有数字时返回空串。"""
    text = str(line or "").strip()
    if not text:
        return ""
    head = re.split(r"\s+", text, 1)[0]
    return head if re.match(r"^[\d][\d.,]*\s*[KkMm万wW]?$", head) else ""


def _reddit_pretty_number(value):
    """8355 -> 8.4K，18000 -> 18K，与 Reddit 页面的缩写一致。"""
    try:
        num = float(str(value).replace(",", ""))
    except Exception:
        return ""
    for unit, size in (("M", 1e6), ("K", 1e3)):
        if num >= size:
            text = "%.1f" % (num / size)
            if text.endswith(".0") or num / size >= 100:
                text = str(int(round(num / size)))
            return text + unit
    return str(int(num))


def _reddit_fill_stats(item):
    """统计行缺数字时（页面还没渲染完）用 faceplate-number 的属性补上。"""
    stats = [str(s) for s in (item.get("stats") or [])]
    nums = [n for n in (item.get("nums") or []) if str(n).strip()]
    labels = ("weekly visitors", "weekly contributions")
    filled = []
    for idx, label in enumerate(labels):
        line = stats[idx] if idx < len(stats) else ""
        if line and _reddit_community_stat_value(line):
            filled.append(line)
        elif idx < len(nums):
            filled.append("%s %s" % (_reddit_pretty_number(nums[idx]), label))
        elif line:
            filled.append(line)
    return filled


def _reddit_community_stats_cn(stats):
    out = []
    for line in stats or []:
        text = str(line or "").strip()
        low = text.lower()
        label = ""
        for needle, cn in REDDIT_COMMUNITY_STAT_LABELS:
            if needle in low:
                label = cn
                break
        value = _reddit_community_stat_value(text)
        if label:
            out.append(("%s %s" % (label, value)).strip())
        elif text:
            out.append(text)
    return out


def _discovery_page_busy():
    with DISCOVERY_JOBS_LOCK:
        for job in DISCOVERY_JOBS.values():
            if str(job.get("status") or "") in ("running", "stopping"):
                return True
    return False


def _reddit_community_stats_ready(items):
    """社区卡片刚出现时数字那行还是骨架，等一帧确认人数已经渲染出来。"""
    if not items:
        return False
    ready = 0
    for item in items:
        stats = _reddit_fill_stats(item)
        if stats and _reddit_community_stat_value(stats[0]):
            ready += 1
    return ready >= max(1, int(len(items) * 0.6))


def _reddit_community_page():
    """复用桌面上已有的 reddit 标签页；没有就打开一个。"""
    try:
        pages = get_chrome_pages()
    except RuntimeError:
        pages = []
    for page in pages:
        if "reddit.com" in str(page.get("url") or ""):
            return page
    open_in_chrome("https://www.reddit.com/")
    wait_for_chrome_debug_port(timeout=20)
    return find_chrome_page_by_url("https://www.reddit.com/", timeout=15)


def _reddit_community_extract(page):
    response = send_chrome_command(
        page.get("webSocketDebuggerUrl"),
        "Runtime.evaluate",
        {"expression": REDDIT_COMMUNITY_EXTRACT_JS, "returnByValue": True},
        timeout=20,
    )
    value = ((response.get("result") or {}).get("result") or {}).get("value") or ""
    try:
        parsed = json.loads(value)
    except Exception:
        return []
    return [item for item in (parsed.get("items") or []) if isinstance(item, dict)]


def record_community_search(query, limit, items=None, cached=False, error=""):
    """记一次「关键词搜社区」，失败也记，便于回看搜过什么。"""
    try:
        with get_db() as conn:
            conn.execute(
                "INSERT INTO community_search_log"
                " (query, limit_n, count, cached, ok, error, items_json, client_ip, created_at)"
                " VALUES (?,?,?,?,?,?,?,?,?)",
                (
                    str(query or "")[:200], int(limit or 0), len(items or []),
                    1 if cached else 0, 0 if error else 1, str(error or "")[:300],
                    json.dumps(items or [], ensure_ascii=False),
                    str(getattr(request, "remote_addr", "") or "")[:64],
                    time.time(),
                ),
            )
            conn.execute(
                "DELETE FROM community_search_log WHERE id NOT IN"
                " (SELECT id FROM community_search_log ORDER BY id DESC LIMIT 200)"
            )
    except Exception as exc:
        app_log("warn", "discovery.community_log_failed", error=str(exc)[:160])


def _community_log_row(row, with_items=False):
    created = row["created_at"] or 0
    item = {
        "id": row["id"],
        "query": row["query"] or "",
        "limit": row["limit_n"] or 0,
        "count": row["count"] or 0,
        "cached": bool(row["cached"]),
        "ok": bool(row["ok"]),
        "error": row["error"] or "",
        "created_at": created,
        "time_text": time.strftime("%m-%d %H:%M", time.localtime(created)) if created else "",
    }
    try:
        items = json.loads(row["items_json"] or "[]")
    except Exception:
        items = []
    item["top"] = [x.get("prefixed") or ("r/" + str(x.get("name") or "")) for x in items[:3]]
    if with_items:
        item["items"] = items
    return item


def search_reddit_communities(keyword, limit=20):
    """按关键词搜 Reddit 社区，返回 (items, cached)。"""
    keyword = str(keyword or "").strip()
    if not keyword:
        raise ValueError("请输入要搜索的社区关键词")
    try:
        limit = int(limit)
    except Exception:
        limit = 20
    limit = max(1, min(REDDIT_COMMUNITY_MAX_LIMIT, limit))
    cache_key = keyword.lower()
    with REDDIT_COMMUNITY_LOCK:
        cached = REDDIT_COMMUNITY_CACHE.get(cache_key)
        if cached and time.time() - cached.get("ts", 0) < REDDIT_COMMUNITY_CACHE_TTL:
            return (cached.get("items") or [])[:limit], True
    if _discovery_page_busy():
        raise RuntimeError("抓取任务正在使用浏览器，等它跑完再搜社区")
    page = _reddit_community_page()
    send_chrome_command(
        page.get("webSocketDebuggerUrl"),
        "Page.navigate",
        {"url": "https://www.reddit.com/search/?q=%s&type=communities" % urllib.parse.quote_plus(keyword)},
        timeout=20,
    )
    items = []
    for attempt in range(3):
        deadline = time.time() + (20 if attempt == 0 else 10)
        while time.time() < deadline:
            time.sleep(1.0)
            current = _reddit_community_extract(page)
            if current:
                items = current
                if _reddit_community_stats_ready(current):
                    break
        if len(items) >= limit:
            break
        if attempt < 2:
            send_chrome_command(
                page.get("webSocketDebuggerUrl"),
                "Runtime.evaluate",
                {"expression": "window.scrollTo(0, document.body.scrollHeight); true", "returnByValue": True},
                timeout=15,
            )
            time.sleep(1.5)
    if not items:
        raise RuntimeError("社区搜索结果为空，可能页面被拦截或关键词太生僻")
    normalized = []
    for item in items[:limit]:
        stats = _reddit_fill_stats(item)
        name = item.get("name") or ""
        normalized.append({
            "name": name,
            "url": item.get("url") or reddit_community_url(name),
            "prefixed": item.get("prefixed") or ("r/" + name),
            "description": item.get("description") or "",
            "stats": stats,
            "stats_cn": _reddit_community_stats_cn(stats),
            "visitors": _reddit_community_stat_value(stats[0]) if stats else "",
            "contributions": _reddit_community_stat_value(stats[1]) if len(stats) > 1 else "",
            "icon": item.get("icon") or "",
            # 图标本身在 redditmedia，需要走本服务代理才能访问
            "icon_proxy": "/api/media/proxy?url=%s" % urllib.parse.quote(item.get("icon") or "", safe=""),
        })
    with REDDIT_COMMUNITY_LOCK:
        REDDIT_COMMUNITY_CACHE[cache_key] = {"ts": time.time(), "items": normalized}
    return normalized, False


def reddit_post_json_url(url):
    value = str(url or "").strip()
    if not value:
        return ""
    try:
        parsed = urllib.parse.urlparse(value)
    except Exception:
        return ""
    host = (parsed.netloc or "").lower()
    if "reddit.com" not in host:
        return ""
    path = re.sub(r"/+$", "", parsed.path or "")
    if not path:
        return ""
    if path.endswith(".json"):
        json_path = path
    else:
        json_path = path + ".json"
    query = parsed.query or ""
    if query:
        query += "&raw_json=1"
    else:
        query = "raw_json=1"
    return urllib.parse.urlunparse((parsed.scheme or "https", parsed.netloc, json_path, "", query, ""))


def _reddit_json_num(value):
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value
    if isinstance(value, float):
        return int(value)
    return None


def _reddit_json_media_items(data):
    data = data if isinstance(data, dict) else {}
    items = []

    def add(item):
        if not isinstance(item, dict) or not item.get("url"):
            return
        key = "%s|%s" % (item.get("type") or "", item.get("url") or "")
        if any("%s|%s" % (old.get("type") or "", old.get("url") or "") == key for old in items):
            return
        items.append(item)

    url = _clean_discovery_text(data.get("url_overridden_by_dest") or data.get("url"), 1000)
    if url and re.search(r"\.(jpg|jpeg|png|gif|webp)(\?|$)", url, re.I):
        add({"type": "image", "url": url})
    if url and re.search(r"\.(mp4|m3u8|mov|webm)(\?|$)", url, re.I):
        add({"type": "video", "url": url})

    preview = data.get("preview") if isinstance(data.get("preview"), dict) else {}
    for image in preview.get("images") or []:
        if not isinstance(image, dict):
            continue
        source = image.get("source") if isinstance(image.get("source"), dict) else {}
        image_url = _clean_discovery_text(html_lib.unescape(source.get("url") or ""), 1000)
        if image_url:
            add({
                "type": "image",
                "url": image_url,
                "width": _reddit_json_num(source.get("width")),
                "height": _reddit_json_num(source.get("height")),
            })

    media = data.get("media") if isinstance(data.get("media"), dict) else {}
    reddit_video = media.get("reddit_video") if isinstance(media.get("reddit_video"), dict) else {}
    video_url = _clean_discovery_text(reddit_video.get("fallback_url") or reddit_video.get("hls_url"), 1000)
    if video_url:
        add({
            "type": "video",
            "url": html_lib.unescape(video_url),
            "width": _reddit_json_num(reddit_video.get("width")),
            "height": _reddit_json_num(reddit_video.get("height")),
        })
    return items[:8]


def fetch_reddit_post_json_detail(url):
    json_url = reddit_post_json_url(url)
    if not json_url:
        return {"ok": False, "url": url, "error": "invalid_reddit_url"}
    headers = {
        "User-Agent": "Mozilla/5.0 DataFetch/1.0 (+https://www.reddit.com)",
        "Accept": "application/json,text/plain,*/*",
    }
    try:
        resp = requests.get(json_url, headers=headers, timeout=15)
    except Exception as exc:
        return {"ok": False, "url": url, "json_url": json_url, "error": "request_failed: %s" % str(exc)[:180]}
    text = resp.text or ""
    if resp.status_code != 200:
        return {"ok": False, "url": url, "json_url": json_url, "status": resp.status_code, "error": text[:180]}
    try:
        payload = resp.json()
    except Exception as exc:
        return {"ok": False, "url": url, "json_url": json_url, "error": "json_parse_failed: %s" % str(exc)[:180], "sample": text[:180]}
    listing = payload[0] if isinstance(payload, list) and payload else payload
    children = ((listing or {}).get("data") or {}).get("children") if isinstance(listing, dict) else None
    first = children[0] if isinstance(children, list) and children else {}
    data = first.get("data") if isinstance(first, dict) else {}
    if not isinstance(data, dict):
        return {"ok": False, "url": url, "json_url": json_url, "error": "missing_post_data"}

    permalink = _clean_discovery_text(data.get("permalink"), 1000)
    final_url = "https://www.reddit.com" + permalink if permalink.startswith("/") else (permalink or url)
    body = _clean_discovery_source_text(data.get("selftext") or data.get("selftext_html") or "", 5000)
    title = _clean_discovery_text(data.get("title"), 180)
    return {
        "ok": bool(title or body or data.get("url")),
        "source": "reddit_json",
        "url": final_url,
        "json_url": json_url,
        "title": title,
        "community": ("r/" + _clean_discovery_text(data.get("subreddit"), 120).lstrip("r/")) if data.get("subreddit") else "",
        "author": _clean_discovery_text(data.get("author"), 120),
        "author_url": "https://www.reddit.com/user/%s/" % urllib.parse.quote(str(data.get("author"))) if data.get("author") else "",
        "score": _reddit_json_num(data.get("score")),
        "comments": _reddit_json_num(data.get("num_comments")),
        "created_at": _clean_discovery_text(data.get("created_utc"), 80),
        "source_text": body,
        "raw_text": body,
        "media_items": _reddit_json_media_items(data),
        "content_type": "video" if data.get("is_video") else ("text" if body else "link"),
    }


def apply_reddit_detail_to_post(post, detail):
    if not isinstance(post, dict) or not isinstance(detail, dict) or not detail.get("ok"):
        return False
    title = _clean_discovery_text(detail.get("title"), 180)
    if title and len(title) >= 2:
        post["title"] = title
    for key in ("score", "comments"):
        if isinstance(detail.get(key), int):
            post[key] = detail.get(key)
    for key in ("community", "author", "author_url", "content_type", "created_at"):
        text = _clean_discovery_text(detail.get(key), 500 if key == "author_url" else 120)
        if text:
            post[key] = text
    source_text = _clean_discovery_source_text(detail.get("source_text"), 5000)
    if source_text:
        post["source_text"] = source_text
        post["body"] = source_text
        post["content"] = source_text
        post["snippet"] = _clean_discovery_text(source_text, 500)
    raw_text = _clean_discovery_text(detail.get("raw_text"), 5000)
    if raw_text and len(raw_text) > len(post.get("raw_text") or ""):
        post["raw_text"] = raw_text
    captions = _clean_discovery_string_list(detail.get("image_captions"), limit=8, text_limit=180)
    if captions:
        post["image_captions"] = captions
    media_items = _clean_discovery_media_items(detail.get("media_items"), limit=8)
    if media_items:
        post["media_items"] = media_items
        first_image = next((item for item in media_items if isinstance(item, dict) and item.get("type") == "image" and item.get("url")), None)
        if first_image:
            post["image_url"] = first_image.get("url")
            post["media_url"] = first_image.get("url")
        first_video = next((item for item in media_items if isinstance(item, dict) and item.get("type") == "video" and item.get("url")), None)
        if first_video:
            post["video_url"] = first_video.get("url")
            if first_video.get("poster"):
                post["poster"] = first_video.get("poster")
            post["is_video"] = True
    comment_list = _clean_discovery_comment_list(detail.get("comment_list"))
    if comment_list:
        post["comment_list"] = comment_list
    if isinstance(post.get("score"), int):
        post["likes"] = post["score"]
        post["upvotes"] = post["score"]
    post["detail_fetched"] = True
    post["detail_source"] = detail.get("source") or "browser"
    if detail.get("json_url"):
        post["reddit_json_url"] = detail.get("json_url")
    return True


def fetch_reddit_popular_listing(page, limit=20, after=""):
    """Fetch one small Reddit popular-listing page through the active browser session."""
    target = max(1, min(50, int(limit or 20)))
    params = {"raw_json": "1", "limit": str(target)}
    if after:
        params["after"] = str(after)
    listing_url = "https://www.reddit.com/r/popular/hot.json?%s" % urllib.parse.urlencode(params)
    try:
        expression = """
fetch(%s, {credentials: 'include', headers: {Accept: 'application/json'}})
  .then(async response => ({status: response.status, text: await response.text()}))
  .catch(error => ({status: 0, error: String(error)}))
""" % json.dumps(listing_url)
        value = send_chrome_command(page["webSocketDebuggerUrl"], "Runtime.evaluate", {
            "expression": expression,
            "returnByValue": True,
            "awaitPromise": True,
        }, timeout=12).get("result", {}).get("result", {}).get("value") or {}
        if int(value.get("status") or 0) != 200:
            return {"ok": False, "url": listing_url, "posts": [], "after": after, "status": value.get("status"), "error": _clean_discovery_text(value.get("error") or value.get("text"), 180)}
        payload = json.loads(value.get("text") or "{}")
        children = ((payload.get("data") or {}).get("children") or [])
    except Exception as exc:
        return {"ok": False, "url": listing_url, "posts": [], "after": after, "error": str(exc)[:180]}

    posts = []
    for child in children:
        data = child.get("data") if isinstance(child, dict) else None
        if not isinstance(data, dict):
            continue
        permalink = str(data.get("permalink") or "")
        url = "https://www.reddit.com" + permalink if permalink.startswith("/") else str(data.get("url") or "")
        title = _clean_discovery_text(data.get("title"), 180)
        if not title or not url:
            continue
        body = _clean_discovery_source_text(data.get("selftext") or data.get("selftext_html") or "", 5000)
        author = _clean_discovery_text(data.get("author"), 120)
        posts.append({
            "platform": "reddit",
            "identity_key": "reddit:%s" % (data.get("name") or permalink or url),
            "title": title,
            "url": url,
            "community": ("r/" + _clean_discovery_text(data.get("subreddit"), 120).lstrip("r/")) if data.get("subreddit") else "",
            "author": author,
            "author_url": "https://www.reddit.com/user/%s/" % urllib.parse.quote(author) if author else "",
            "score": _reddit_json_num(data.get("score")),
            "comments": _reddit_json_num(data.get("num_comments")),
            "created_at": _clean_discovery_text(data.get("created_utc"), 80),
            "snippet": _clean_discovery_text(body, 500),
            "source_text": body,
            "raw_text": body,
            "media_items": _reddit_json_media_items(data),
            "content_type": "video" if data.get("is_video") else ("text" if body else "link"),
            # 列表 JSON 不含评论，不能标成已补详情，否则详情页评论抓取会被跳过
            "detail_fetched": False,
            "detail_source": "reddit_popular_listing_json",
        })
        if len(posts) >= target:
            break
    return {
        "ok": True,
        "url": listing_url,
        "posts": posts,
        "count": len(posts),
        "after": after,
        "next_after": ((payload.get("data") or {}).get("after") or ""),
    }


def fetch_reddit_popular_listing_batches(page, target_count, batch_size=3):
    """Retrieve small, cursor-paginated batches and leave a diagnostic trail."""
    target = max(1, min(50, int(target_count or 1)))
    batch_size = max(1, min(10, int(batch_size or 3)))
    posts = []
    batches = []
    after = ""
    max_batches = max(1, (target + batch_size - 1) // batch_size + 1)
    for index in range(max_batches):
        result = fetch_reddit_popular_listing(page, limit=batch_size, after=after)
        batches.append({
            "batch": index + 1,
            "after": after,
            "next_after": result.get("next_after") or "",
            "count": result.get("count") or 0,
            "ok": bool(result.get("ok")),
            "error": result.get("error") or "",
        })
        if not result.get("ok"):
            break
        posts, _ = merge_discovery_candidate_posts(posts, result.get("posts") or [], limit=target)
        after = result.get("next_after") or ""
        if len(posts) >= target or not after:
            break
    return {
        "ok": bool(posts),
        "posts": posts,
        "count": len(posts),
        "batch_size": batch_size,
        "batches": batches,
    }


def _is_missing_or_suspicious_tiktok_followers(value):
    if value is None:
        return True
    if not isinstance(value, int):
        return True
    return value <= 1


def _has_tiktok_video_url(post):
    return bool(isinstance(post, dict) and re.search(r"tiktok\.com/@[^/]+/video/\d+", str(post.get("url") or "")))


def _filter_valid_tiktok_posts(posts):
    out = []
    seen = set()
    for item in posts or []:
        if not _has_tiktok_video_url(item):
            continue
        _ensure_tiktok_author_from_url(item)
        key = _tiktok_discovery_post_identity(item) or str(item.get("url") or "")
        if key and key in seen:
            continue
        if key:
            seen.add(key)
        out.append(item)
    return out


def _tiktok_author_from_video_url(url):
    match = re.search(r"tiktok\.com/@([^/?#]+)/video/\d+", str(url or ""))
    if not match:
        match = re.search(r"/@([^/?#]+)/video/\d+", str(url or ""))
    if not match:
        return ""
    try:
        author = urllib.parse.unquote(match.group(1))
    except Exception:
        author = match.group(1)
    author = _clean_discovery_text(author, 120).lstrip("@")
    return ("@" + author) if author else ""


def _ensure_tiktok_author_from_url(post):
    if not isinstance(post, dict):
        return post
    if _clean_discovery_text(post.get("author"), 120):
        return post
    author = _tiktok_author_from_video_url(post.get("url"))
    if author:
        post["author"] = author
        if not post.get("author_url"):
            post["author_url"] = "https://www.tiktok.com/%s" % author
    return post


def _run_discovery_job(job_id, data):
    started_at = time.time()
    if _discovery_job_stop_requested(job_id):
        _discovery_job_update(job_id, status="stopped", finished_at=started_at, msg="任务已停止")
        return
    _discovery_job_update(job_id, status="running", started_at=started_at, msg="抓取任务已启动")
    try:
        result, status_code = _run_discovery_browse(data, job_id=job_id)
        if _discovery_job_stop_requested(job_id):
            _discovery_job_update(job_id, status="stopped", finished_at=time.time(), msg="任务已停止", result=result)
            return
        if status_code >= 400 or not result.get("ok"):
            _discovery_job_update(
                job_id,
                status="error",
                error=result.get("detail") or result.get("msg") or "抓取失败",
                result=result,
                finished_at=time.time(),
                msg=result.get("detail") or "抓取失败",
            )
            return
        finished_at = time.time()
        if isinstance(result, dict):
            result["analysis_payload"] = build_discovery_analysis_payload(
                result,
                started_at=started_at,
                finished_at=finished_at,
                job_id=job_id,
            )
        _discovery_job_update(
            job_id,
            status="done",
            result=result,
            posts=result.get("posts") or [],
            progress=result.get("progress") or [],
            actual_count=result.get("actual_count") or len(result.get("posts") or []),
            target_count=result.get("target_count"),
            shortfall=result.get("shortfall"),
            finished_at=finished_at,
            msg=result.get("msg") or "抓取完成",
        )
    except Exception as exc:
        app_log("error", "discovery.job_failed", job_id=job_id, error=str(exc))
        if _discovery_job_stop_requested(job_id) or str(exc) == "discovery_stopped_by_user":
            _discovery_job_update(job_id, status="stopped", finished_at=time.time(), msg="任务已停止")
            return
        _discovery_job_update(
            job_id,
            status="error",
            error=str(exc),
            finished_at=time.time(),
            msg="抓取任务异常: %s" % str(exc),
        )
    finally:
        # 记账：无论成功/停止/失败，把实际抓到的条数累加到当天额度
        try:
            job = _discovery_job_snapshot(job_id) or {}
            account_id = job.get("quota_account_id")
            posts = int(job.get("actual_count") or 0)
            if not posts:
                result_posts = (job.get("result") or {}).get("posts") or []
                posts = len(result_posts)
            got = record_scrape_usage(account_id, job.get("platform"), posts)
            if got:
                app_log("info", "discovery.quota_used", account_id=account_id,
                        platform=job.get("platform"), posts=got)
        except Exception as exc:
            app_log("warn", "discovery.quota_record_failed", error=str(exc)[:160])
        try:
            save_discovery_history(_discovery_job_snapshot(job_id) or {})
        except Exception as exc:
            app_log("warn", "discovery.history_save_failed", job_id=job_id, error=str(exc)[:160])
        if _discovery_job_stop_requested(job_id):
            _stop_discovery_active_page(job_id)
        _set_discovery_active_page(job_id, None)
        # 本地扩展钩子：按主题自动吸收进收藏库（配置关掉时 absorb_job 内部直接返回）。
        # 放后台线程跑 —— 它要调模型判定，几十秒都可能，不能占着任务线程。
        try:
            if callable(globals().get("absorb_job")):
                threading.Thread(target=absorb_job, args=(job_id,), daemon=True).start()
                app_log("info", "absorb.hook_start", job_id=job_id)
            else:
                app_log("warn", "absorb.hook_missing", job_id=job_id)
        except Exception as exc:  # noqa: BLE001
            app_log("warn", "absorb.hook_failed", job_id=job_id, error=str(exc)[:160])


def find_chrome_page_by_url(url, timeout=12, exclude_ids=None):
    return find_chrome_page_by_url_on_port(url, timeout=timeout, port=CHROME_REMOTE_DEBUGGING_PORT, exclude_ids=exclude_ids)


def get_chrome_pages_for_port(port):
    url = "http://127.0.0.1:%d/json" % int(port)
    try:
        with urllib.request.urlopen(url, timeout=5) as response:
            return json.loads(response.read().decode("utf-8"))
    except Exception as exc:
        raise RuntimeError("无法连接 Chrome 调试端口 %s: %s" % (port, exc))


def wait_for_chrome_debug_port_for(port, timeout=15):
    deadline = time.time() + timeout
    last_error = None
    while time.time() < deadline:
        try:
            pages = get_chrome_pages_for_port(port)
            return pages
        except RuntimeError as exc:
            last_error = exc
            time.sleep(0.5)
    raise RuntimeError(str(last_error or "Chrome 调试端口 %s 启动超时" % port))


def find_chrome_page_by_url_on_port(url, timeout=12, port=CHROME_REMOTE_DEBUGGING_PORT, exclude_ids=None):
    started_at = time.time()
    deadline = time.time() + timeout
    target = urllib.parse.urlparse(url)
    target_host = target.netloc
    target_path = (target.path or "/").rstrip("/") or "/"
    exclude_ids = set(exclude_ids or [])
    last_page = None
    path_page = None
    fallback_last_page = None
    fallback_path_page = None
    while time.time() < deadline:
        pages = [p for p in get_chrome_pages_for_port(port) if p.get("type") == "page" and p.get("webSocketDebuggerUrl")]
        for page in pages:
            page_url = page.get("url") or ""
            is_excluded = page.get("id") in exclude_ids
            if page_url.rstrip("/") == url.rstrip("/"):
                if is_excluded:
                    fallback_path_page = fallback_path_page or page
                    continue
                return page
            parsed = urllib.parse.urlparse(page_url)
            if target_host and parsed.netloc == target_host:
                page_path = (parsed.path or "/").rstrip("/") or "/"
                if is_excluded:
                    if page_path == target_path:
                        fallback_path_page = fallback_path_page or page
                    fallback_last_page = fallback_last_page or page
                    continue
                if page_path == target_path:
                    path_page = page
                last_page = page
        if path_page and time.time() - started_at >= 0.8:
            return path_page
        if last_page and time.time() - started_at >= 2.0:
            return last_page
        time.sleep(0.5)
    if path_page:
        return path_page
    if last_page:
        return last_page
    if fallback_path_page:
        return fallback_path_page
    if fallback_last_page:
        return fallback_last_page
    raise RuntimeError("未找到可控制的发现页，请确认 Chrome 已打开")


def create_chrome_page_on_port(url, port):
    create_url = "http://127.0.0.1:%d/json/new?%s" % (int(port), urllib.parse.quote(url, safe=""))
    request_obj = urllib.request.Request(create_url, method="PUT")
    try:
        with urllib.request.urlopen(request_obj, timeout=600) as response:
            page = json.loads(response.read().decode("utf-8"))
    except Exception as exc:
        raise RuntimeError("无法在 Chrome 调试端口创建页面: " + str(exc))
    if not page.get("webSocketDebuggerUrl"):
        raise RuntimeError("Chrome 已启动但未返回可控制页面")
    return page


def hide_chrome_page_window(page):
    try:
        bounds = send_chrome_command(page["webSocketDebuggerUrl"], "Browser.getWindowForTarget", {}, timeout=5)
        window_id = bounds.get("result", {}).get("windowId")
        if window_id is None:
            return {"ok": False, "reason": "missing_window_id"}
        send_chrome_command(page["webSocketDebuggerUrl"], "Browser.setWindowBounds", {
            "windowId": window_id,
            "bounds": {
                "left": -32000,
                "top": -32000,
                "width": 1365,
                "height": 900,
                "windowState": "normal",
            },
        }, timeout=5)
        return {"ok": True, "windowId": window_id, "mode": "offscreen"}
    except Exception as exc:
        return {"ok": False, "reason": "hide_failed", "error": str(exc)[:220]}


def show_chrome_page_window_for_capture(page):
    try:
        bounds = send_chrome_command(page["webSocketDebuggerUrl"], "Browser.getWindowForTarget", {}, timeout=5)
        window_id = bounds.get("result", {}).get("windowId")
        if window_id is None:
            return {"ok": False, "reason": "missing_window_id"}
        send_chrome_command(page["webSocketDebuggerUrl"], "Browser.setWindowBounds", {
            "windowId": window_id,
            "bounds": {
                "left": 0,
                "top": 0,
                "width": 1365,
                "height": 900,
                "windowState": "normal",
            },
        }, timeout=5)
        return {"ok": True, "windowId": window_id, "mode": "capture_visible"}
    except Exception as exc:
        return {"ok": False, "reason": "show_failed", "error": str(exc)[:220]}


def _find_available_local_port(start=9335, span=200):
    import socket
    for _ in range(30):
        port = start + random.randint(0, span)
        sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        try:
            sock.bind(("127.0.0.1", port))
            return port
        except Exception:
            pass
        finally:
            try:
                sock.close()
            except Exception:
                pass
    return start + random.randint(span + 1, span + 400)


def open_discovery_headless_chrome(url):
    chrome_binary = "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome"
    if not os.path.exists(chrome_binary):
        raise RuntimeError("无法启动无头 Chrome，请确认已安装谷歌浏览器")
    port = _find_available_local_port()
    user_data_dir = os.path.join(DATA_DIR, "discovery-headless-profile-%s-%s" % (os.getpid(), int(time.time() * 1000)))
    os.makedirs(user_data_dir, exist_ok=True)
    chrome_args = [
        chrome_binary,
        "--headless=new",
        "--disable-gpu",
        "--no-sandbox",
        "--window-size=1365,900",
        "--user-data-dir=" + user_data_dir,
        "--remote-debugging-port=%d" % port,
        "--remote-allow-origins=*",
        "--disable-blink-features=AutomationControlled",
        url,
    ]
    try:
        proc = subprocess.Popen(chrome_args, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    except OSError as exc:
        raise RuntimeError("无法启动无头 Chrome: " + str(exc))
    return {
        "ok": True,
        "browser": "Google Chrome Headless",
        "url": url,
        "user_data_dir": user_data_dir,
        "remote_debugging_port": port,
        "headless": True,
    }, proc, port


def open_discovery_hidden_chrome(url):
    chrome_binary = "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome"
    if not os.path.exists(chrome_binary):
        raise RuntimeError("无法启动隐藏有头 Chrome，请确认已安装谷歌浏览器")
    port = _find_available_local_port()
    user_data_dir = os.path.join(DATA_DIR, "discovery-hidden-profile-%s-%s" % (os.getpid(), int(time.time() * 1000)))
    os.makedirs(user_data_dir, exist_ok=True)
    chrome_args = [
        chrome_binary,
        "--disable-gpu",
        "--no-sandbox",
        "--window-size=1365,900",
        "--window-position=-32000,-32000",
        "--user-data-dir=" + user_data_dir,
        "--remote-debugging-port=%d" % port,
        "--remote-allow-origins=*",
        "--disable-blink-features=AutomationControlled",
        "--new-window",
        url,
    ]
    try:
        proc = subprocess.Popen(chrome_args, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    except OSError as exc:
        raise RuntimeError("无法启动隐藏有头 Chrome: " + str(exc))
    return {
        "ok": True,
        "browser": "Google Chrome Hidden",
        "url": url,
        "user_data_dir": user_data_dir,
        "remote_debugging_port": port,
        "headless": False,
        "hidden": True,
    }, proc, port


def close_discovery_headless_chrome(proc, open_result=None):
    if not proc:
        return {"ok": False, "reason": "missing_process"}
    try:
        proc.terminate()
        proc.wait(timeout=3)
        try:
            import shutil
            shutil.rmtree((open_result or {}).get("user_data_dir") or "", ignore_errors=True)
        except Exception:
            pass
        reason = "hidden_done" if (open_result or {}).get("hidden") else "headless_done"
        return {"ok": True, "reason": reason, "remote_debugging_port": (open_result or {}).get("remote_debugging_port")}
    except Exception:
        try:
            proc.kill()
            proc.wait(timeout=3)
        except Exception:
            pass
        try:
            import shutil
            shutil.rmtree((open_result or {}).get("user_data_dir") or "", ignore_errors=True)
        except Exception:
            pass
        reason = "hidden_killed" if (open_result or {}).get("hidden") else "headless_killed"
        return {"ok": False, "reason": reason, "remote_debugging_port": (open_result or {}).get("remote_debugging_port")}


def discovery_page_state(page):
    return send_chrome_command(page["webSocketDebuggerUrl"], "Runtime.evaluate", {
        "expression": "(() => ({title: document.title, url: location.href, readyState: document.readyState, scrollY: Math.round(window.scrollY || document.documentElement.scrollTop || 0), w: window.innerWidth || 1280, h: window.innerHeight || 800}))()",
        "returnByValue": True,
        "awaitPromise": True,
    }, timeout=10).get("result", {}).get("result", {}).get("value") or {}


def wait_for_discovery_page_ready(page, expected_url="", timeout=12):
    deadline = time.time() + timeout
    expected_host = urllib.parse.urlparse(expected_url or "").netloc
    last_state = {}
    while time.time() < deadline:
        try:
            state = discovery_page_state(page)
            last_state = state
            current_url = state.get("url") or ""
            if current_url and current_url != "about:blank":
                if not expected_host or expected_host in current_url:
                    if state.get("readyState") in ("interactive", "complete"):
                        return state
        except Exception:
            pass
        time.sleep(0.4)
    return last_state


def _to_bool(value, default=False):
    if value is None:
        return default
    if isinstance(value, bool):
        return value
    return str(value).strip().lower() in ("1", "true", "yes", "y", "on")


def _clean_discovery_text(value, limit=500):
    text = re.sub(r"\s+", " ", str(value or "")).strip()
    if limit and len(text) > limit:
        return text[:limit].rstrip() + "..."
    return text


def _is_text_heavy_image_item(item):
    if not isinstance(item, dict):
        return False
    if str(item.get("type") or "").strip().lower() != "image":
        return False
    text = _clean_discovery_text(" ".join(str(item.get(key) or "") for key in (
        "alt",
        "title",
        "aria_label",
        "description",
        "ocr_text",
        "text",
    )), limit=400)
    compact = re.sub(r"\s+", "", text)
    if len(compact) >= 45:
        return True
    if len(re.findall(r"[\u4e00-\u9fff]", compact)) >= 24:
        return True
    return bool(re.search(r"(长按|扫码|二维码|关注|全文|截图|聊天记录|声明|通知|公告|第[一二三四五六七八九十0-9]+条)", compact))


def _media_identity(url):
    """图片身份键：同一张图在不同 CDN 域名 / 不同变换后缀下 URL 完全不同。

    小红书最典型 —— 同一张图，列表页给的是
        .../54e782d6…/1040g2sg3279snjob…qpo!nc_n_webp_mw_1     （缩略图）
    详情页给的是
        .../f471a2f6…/1040g2sg3279snjob…qpo!nd_dft_wlteh_webp_3（大图）
    时间戳目录、签名段、后缀三处都不一样，只有最后那串 image id 相同。
    按整条 URL 去重必然漏，前端就会把同一张图渲染两遍（用户看到「图片重复」）。
    """
    text = str(url or "").strip()
    if not text:
        return ""
    text = text.split("#")[0].split("?")[0].split("!")[0]
    seg = text.rstrip("/").split("/")[-1]
    if re.fullmatch(r"[0-9A-Za-z_-]{16,}", seg):
        return seg.lower()
    return text


def _dedupe_discovery_media_items(items):
    """按图片身份去重，保留第一次出现的那条（调用方按顺序优先放清晰版本）。"""
    result = []
    seen = set()
    for item in items or []:
        if not isinstance(item, dict):
            continue
        key = _media_identity(item.get("url") or item.get("poster") or item.get("frame_data_url") or "")
        if not key:
            continue
        if key in seen:
            continue
        seen.add(key)
        result.append(item)
    return result


def _clean_discovery_media_items(value, limit=6, drop_text_heavy_images=False):
    result = []
    if not isinstance(value, list):
        return result
    # 注意：这里不预先 `value[:limit]` —— 同一张图的不同变体现在会在后面被合并，
    # 先截断会让「8 张里有 2 张重复」变成只剩 7 张。
    for item in value:
        if not isinstance(item, dict):
            continue
        media_type = str(item.get("type") or "").strip().lower()
        if media_type not in ("image", "video"):
            continue
        if drop_text_heavy_images and _is_text_heavy_image_item(item):
            continue
        url = _clean_discovery_text(item.get("url"), 1000)
        poster = _clean_discovery_text(item.get("poster"), 1000)
        # blob: 是页面内临时地址，换个页面/进程就打不开
        if url.startswith("blob:"):
            url = ""
        if poster.startswith("blob:"):
            poster = ""
        if not url and not poster and not item.get("frame_data_url"):
            continue
        if media_type == "image" and (
            url.startswith("data:image/svg")
            or url.startswith("data:image/gif")
            or url == "about:blank"
        ):
            continue
        frame_data_url = str(item.get("frame_data_url") or "")
        if frame_data_url and (not frame_data_url.startswith("data:image/") or len(frame_data_url) > 900000):
            frame_data_url = ""
        result.append({
            "type": media_type,
            "url": url,
            "poster": poster,
            "frame_data_url": frame_data_url,
            "alt": _clean_discovery_text(item.get("alt"), 160),
            "width": item.get("width") if isinstance(item.get("width"), int) else None,
            "height": item.get("height") if isinstance(item.get("height"), int) else None,
        })
    return _dedupe_discovery_media_items(
        [item for item in result if item.get("url") or item.get("poster") or item.get("frame_data_url")]
    )[:max(1, int(limit or 6))]


def _clean_discovery_comment_list(value, limit=30):
    """统一评论结构：作者/头像/正文/点赞/回复数/层级/时间。"""
    result = []
    if not isinstance(value, list):
        return result
    for item in value:
        if not isinstance(item, dict):
            continue
        text = _clean_discovery_text(item.get("text"), 1000)
        if not text:
            continue
        depth = item.get("depth")
        result.append({
            "author": _clean_discovery_text(item.get("author"), 80),
            "author_url": _clean_discovery_text(item.get("author_url"), 300),
            "avatar": _clean_discovery_text(item.get("avatar"), 1000),
            "text": text,
            "likes": item.get("likes") if isinstance(item.get("likes"), int) else None,
            "replies": item.get("replies") if isinstance(item.get("replies"), int) else 0,
            "depth": max(0, min(6, int(depth))) if isinstance(depth, int) else 0,
            "created_at": _clean_discovery_text(item.get("created_at"), 60),
        })
        if len(result) >= max(1, int(limit or 30)):
            break
    return result


def _clean_discovery_string_list(value, limit=8, text_limit=80):
    result = []
    if not isinstance(value, list):
        return result
    seen = set()
    for item in value:
        text = _clean_discovery_text(item, text_limit)
        if not text or text in seen:
            continue
        seen.add(text)
        result.append(text)
        if len(result) >= limit:
            break
    return result


def _clean_discovery_source_text(value, limit=5000):
    text = str(value or "").replace("\u00a0", " ")
    if not text.strip():
        return ""
    text = re.split(
        r"(?:查看全部\s*\d*\s*条评论|请先\s*登录\s*后发表评论|热门评论|全部评论|相关推荐|"
        r"TA的热门作品|相关视频|更多精彩|最新评论|写下你的评论|发表评论|打开今日头条)",
        text,
        maxsplit=1,
    )[0]
    text = re.sub(r"\r\n?", "\n", text)
    lines = []
    seen = set()
    noisy_patterns = [
        r"^(登录|注册|搜索|首页|推荐|关注|热榜|视频|图片|问答|发布|消息|反馈|下载|顶部|打开)$",
        r"^(赞|点赞|评论|收藏|分享|举报|阅读|浏览|播放|粉丝|关注者)\s*[\d.,万亿kKmMwW-]*$",
        r"^(查看全部.*评论|请先.*登录.*评论|热门评论|全部评论|相关推荐|TA的热门作品|相关视频|更多精彩|最新评论)$",
        r"^(收起|展开|复制链接|举报|不感兴趣|写评论|发表评论|回复|热评|置顶)$",
        r"^(官方账号|官方帐号|已认证|认证|关注|已关注|粉丝\s*[\d.,万亿kKmMwW]+)$",
    ]
    for raw_line in text.splitlines():
        line = re.sub(r"\s+", " ", raw_line).strip()
        if not line:
            continue
        if len(line) <= 1:
            continue
        if any(re.search(pattern, line, re.IGNORECASE) for pattern in noisy_patterns):
            continue
        if re.match(r"^[\d.,万亿kKmMwW]+\s*(赞|评论|收藏|分享|阅读|浏览|播放)$", line):
            continue
        if len(line) <= 28 and re.search(r"(评论|收藏|分享|举报|点赞|关注|粉丝|认证|官方账号|官方帐号|相关推荐|热门评论)", line):
            continue
        key = line.lower()
        if key in seen:
            continue
        seen.add(key)
        lines.append(line)
    text = "\n".join(lines)
    text = re.sub(r"\n{3,}", "\n\n", text).strip()
    if len(text) > limit:
        text = text[:limit].rstrip()
    return text


def _is_blocked_xiaohongshu_post(post):
    if not isinstance(post, dict):
        return False
    if str(post.get("platform") or "").strip().lower() != "xiaohongshu":
        return False
    text = _clean_discovery_text(" ".join([
        str(post.get("title") or ""),
        str(post.get("snippet") or ""),
        str(post.get("source_text") or ""),
        str(post.get("raw_text") or ""),
    ]), 3000)
    if not text:
        return False
    blocked_markers = (
        "当前笔记暂时无法浏览",
        "请打开小红书App扫码查看",
        "小红书如何扫码",
        "返回首页",
    )
    if not any(marker in text for marker in blocked_markers):
        return False
    meaningful = re.sub(r"(网页版|创作中心|业务合作|发现|RED|直播|发布|通知|登录|问题反馈|返回首页|活动)", "", text)
    meaningful = re.sub(r"沪ICP[^|。]*|营业执照|增值电信业务经营许可证|违法不良信息举报电话|©\s*2014-2026|行吟信息科技.*", "", meaningful)
    return "当前笔记暂时无法浏览" in text or len(re.sub(r"\s+", "", meaningful)) < 80


def _is_blocked_weixin_video_post(post):
    if not isinstance(post, dict):
        return False
    if str(post.get("platform") or "").strip().lower() != "weixin_video":
        return False
    url = str(post.get("url") or "")
    text = _clean_discovery_text(" ".join([
        str(post.get("title") or ""),
        str(post.get("snippet") or ""),
        str(post.get("source_text") or ""),
        str(post.get("raw_text") or ""),
    ]), 2000)
    login_markers = (
        "多人运营",
        "可邀请设置20个运营者微信号",
        "共同发表和管理视频号",
        "扫码登录",
        "视频号助手",
    )
    if "channels.weixin.qq.com/login" in url:
        return True
    return any(marker in text for marker in login_markers) and not (
        post.get("author") or post.get("media_items") or post.get("score") is not None or post.get("comments") is not None
    )



TIKTOK_JUNK_TITLES = (
    "tiktok",
    "tiktok video",
    "make your day",
    "tiktok - make your day",
    "tiktok make your day",
)


def _is_junk_tiktok_title(value):
    text = _clean_discovery_text(value, 200).strip().lower()
    # 网页标题前面会带未读消息数，如 "(3)TikTok - Make Your Day"
    text = re.sub(r"^\(\d+\)\s*", "", text)
    if not text:
        return True
    if text in TIKTOK_JUNK_TITLES:
        return True
    return bool(re.match(r"^tiktok\s*[-|–]\s*make your day$", text))


def _tiktok_title_from_post(post):
    """详情页没给标题时，用正文/描述的第一行兜底。"""
    for key in ("source_text", "snippet", "raw_text"):
        text = _clean_discovery_text(post.get(key), 1000)
        if not text:
            continue
        for line in text.split("\n"):
            line = _clean_discovery_text(line, 180)
            if not line or _is_junk_tiktok_title(line):
                continue
            if len(line) < 2 or re.match(r"^(Like|Comment|Share|Follow|Following|Reply)$", line, re.I):
                continue
            return line[:180]
    return ""


def _clean_tiktok_source_text(value, author="", title="", limit=5000):
    text = str(value or "").replace("\u00a0", " ")
    if not text.strip():
        return ""
    text = re.sub(r"\r\n?", "\n", text)
    text = re.sub(r"[ \t\f\v]+", " ", text)
    text = re.sub(r"\n\s+", "\n", text).strip()
    # TikTok often renders caption, translation button, music, progress and
    # metrics inside one DOM text block. Keep the caption; drop UI chrome.
    cut_patterns = [
        r"\s*(?:查看翻译|See translation|View translation)\b.*$",
        r"\s*(?:original sound|sonido original|som original|son original|原声|原创音乐)\s*[-–—].*$",
        r"\s*\d{1,2}:\d{2}\s*/\s*\d{1,2}:\d{2}.*$",
    ]
    for pattern in cut_patterns:
        text = re.sub(pattern, "", text, flags=re.I | re.S).strip()
    text = re.sub(
        r"(?:\s+[\d.,]+[kKmMbBwW万亿]?){2,}\s*(?:收起|展开|展开全文|more|less)?\s*$",
        "",
        text,
        flags=re.I,
    ).strip()
    text = re.sub(r"\s*(?:收起|展开|展开全文|more|less)\s*$", "", text, flags=re.I).strip()

    author_candidates = []
    for raw in (author,):
        raw_text = _clean_discovery_text(raw, 160)
        if raw_text:
            author_candidates.extend([
                raw_text,
                raw_text.lstrip("@"),
                "@" + raw_text.lstrip("@"),
            ])
    cleaned_author_candidates = []
    for item in author_candidates:
        item = re.sub(r"\s+", " ", item or "").strip()
        if item and item not in cleaned_author_candidates:
            cleaned_author_candidates.append(item)
    for item in sorted(cleaned_author_candidates, key=len, reverse=True):
        escaped = re.escape(item)
        text = re.sub(r"^%s\s+" % escaped, "", text, flags=re.I).strip()

    lines = []
    seen = set()
    for raw_line in text.splitlines():
        line = re.sub(r"\s+", " ", raw_line).strip()
        if not line:
            continue
        if re.search(r"(?:查看翻译|See translation|View translation|original sound|sonido original)", line, re.I):
            line = re.split(r"(?:查看翻译|See translation|View translation|original sound|sonido original)", line, maxsplit=1, flags=re.I)[0].strip()
        if not line:
            continue
        if re.match(r"^\d{1,2}:\d{2}\s*/\s*\d{1,2}:\d{2}", line):
            continue
        if re.match(r"^(?:收起|展开|展开全文|more|less)$", line, re.I):
            continue
        if re.match(r"^[\d.,]+[kKmMbBwW万亿]?$", line):
            continue
        if re.match(r"^[\d.,kKmMbBwW万亿]+\s*(?:likes?|comments?|shares?|views?|plays?|赞|评论|分享|播放)$", line, re.I):
            continue
        key = line.lower()
        if key in seen:
            continue
        seen.add(key)
        lines.append(line)
    text = "\n".join(lines).strip()
    if not text:
        return ""
    text = _clean_discovery_source_text(text, limit)
    if len(text) > limit:
        text = text[:limit].rstrip()
    return text


def _title_from_discovery_text(*values):
    for value in values:
        text = _clean_discovery_source_text(value, 600)
        if not text:
            continue
        for line in text.splitlines():
            line = _clean_discovery_text(line, 180)
            if len(line) >= 2 and line.lower() not in ("tiktok", "tiktok video"):
                return line
        compact = _clean_discovery_text(text, 180)
        if compact and compact.lower() not in ("tiktok", "tiktok video"):
            return compact
    return ""


def wait_for_discovery_text_signal(page, pattern, timeout=5):
    deadline = time.time() + max(0.5, float(timeout or 5))
    expression = """
(() => {
  const text = String(document.body && (document.body.innerText || document.body.textContent) || '').replace(/\\s+/g, ' ').trim();
  const pattern = new RegExp(%s);
  return { ok: pattern.test(text), text_len: text.length, title: document.title, url: location.href };
})()
""" % json.dumps(str(pattern or "."))
    last = {}
    while time.time() < deadline:
        try:
            last = send_chrome_command(page["webSocketDebuggerUrl"], "Runtime.evaluate", {
                "expression": expression,
                "returnByValue": True,
                "awaitPromise": True,
            }, timeout=4).get("result", {}).get("result", {}).get("value") or {}
            if last.get("ok"):
                return last
        except Exception:
            pass
        time.sleep(0.35)
    return last


def wait_for_reddit_search_results(page, timeout=20):
    """Wait for the dynamic Reddit search result cards, not just the page shell."""
    deadline = time.time() + max(3.0, float(timeout or 20))
    last = {}
    expression = r"""
(() => {
  const visible = (el) => {
    if (!el) return false;
    const rect = el.getBoundingClientRect();
    const style = getComputedStyle(el);
    return rect.width > 24 && rect.height > 16 && style.display !== 'none' && style.visibility !== 'hidden';
  };
  const posts = Array.from(document.querySelectorAll('shreddit-post, article[data-testid="post-container"], [data-testid="post-container"]'))
    .filter(visible);
  const commentLinks = Array.from(document.querySelectorAll('a[href*="/comments/"]')).filter(visible);
  return {
    ok: posts.length > 0 || commentLinks.length > 0,
    posts: posts.length,
    comment_links: commentLinks.length,
    title: document.title,
    url: location.href,
  };
})()
"""
    while time.time() < deadline:
        try:
            last = send_chrome_command(page["webSocketDebuggerUrl"], "Runtime.evaluate", {
                "expression": expression,
                "returnByValue": True,
                "awaitPromise": True,
            }, timeout=4).get("result", {}).get("result", {}).get("value") or {}
            if last.get("ok"):
                return last
        except Exception:
            pass
        time.sleep(0.5)
    return last


def wait_for_tiktok_feed_ready(page, timeout=28, min_video_links=1):
    deadline = time.time() + max(3.0, float(timeout or 28))
    last = {}
    expression = r"""
(() => {
  const clean = (value) => String(value || '').replace(/\s+/g, ' ').trim();
  const anchors = Array.from(document.querySelectorAll('a[href]'));
  const videoLinks = anchors
    .map(a => a.href || a.getAttribute('href') || '')
    .filter(href => /tiktok\.com\/@[^/]+\/video\/\d+/.test(href) || /\/@[^/]+\/video\/\d+/.test(href));
	  const videos = Array.from(document.querySelectorAll('video'));
	  const descNodes = Array.from(document.querySelectorAll('[data-e2e*="video-desc"], [class*="video-desc"], [class*="DivVideoDesc"]'));
	  const bodyText = clean(document.body && (document.body.innerText || document.body.textContent) || '');
	  const scriptText = Array.from(document.scripts || []).map(s => s && s.textContent || '').join('\n').slice(0, 900000);
	  const structuredItems = (
	    /ItemModule|itemStruct|aweme_id|awemeId|diggCount|playCount|commentCount|shareCount|uniqueId/.test(scriptText) ||
	    /\/@[^/]+\/video\/\d{8,25}/.test(scriptText) ||
	    Boolean(window.SIGI_STATE || window.__SIGI_STATE__)
	  );
	  const title = document.title || '';
	  const url = location.href;
	  const challenge = /captcha|challenge|verify|验证|机器人|稍后再试|Too many requests/i.test(bodyText + ' ' + url + ' ' + title);
	  const login = /Log in|Sign up|登录|注册/i.test(bodyText) && !videoLinks.length && !videos.length;
		  const ok = videoLinks.length >= %d || videos.length > 0 || descNodes.length >= 1 || structuredItems;
	  return {
	    ok,
	    video_links: videoLinks.length,
	    videos: videos.length,
	    desc_nodes: descNodes.length,
	    structured_items: Boolean(structuredItems),
	    body_len: bodyText.length,
    title,
    url,
    readyState: document.readyState,
    challenge,
    login,
    sample: bodyText.slice(0, 180),
  };
})()
""" % max(1, int(min_video_links or 1))
    while time.time() < deadline:
        try:
            last = send_chrome_command(page["webSocketDebuggerUrl"], "Runtime.evaluate", {
                "expression": expression,
                "returnByValue": True,
                "awaitPromise": True,
            }, timeout=6).get("result", {}).get("result", {}).get("value") or {}
            if last.get("ok"):
                return last
            if last.get("challenge"):
                return last
        except Exception as exc:
            last = {"ok": False, "error": str(exc)[:220]}
        time.sleep(0.75)
    return last


def reset_tiktok_to_home(page, timeout=18):
    home_url = PLATFORM_DISCOVERY_URLS.get("tiktok") or "https://www.tiktok.com/"
    result = {"ok": False, "target_url": home_url}
    if not page or not page.get("webSocketDebuggerUrl"):
        result["error"] = "missing_page"
        return result
    try:
        before = discovery_page_state(page)
        result["before"] = before
    except Exception as exc:
        result["before_error"] = str(exc)[:180]
    try:
        send_chrome_command(page["webSocketDebuggerUrl"], "Page.navigate", {"url": home_url}, timeout=10)
    except Exception as exc:
        result["navigate_error"] = str(exc)[:180]
    deadline = time.time() + max(3.0, float(timeout or 18))
    last = {}
    expression = r"""
(() => {
  const url = String(location.href || '');
  const path = String(location.pathname || '');
  const links = Array.from(document.querySelectorAll('a[href]')).map(a => a.href || a.getAttribute('href') || '');
  const videoLinks = links.filter(href => /tiktok\.com\/@[^/]+\/video\/\d+/.test(href) || /\/@[^/]+\/video\/\d+/.test(href));
  const hasSidebar = !!document.querySelector('[data-e2e="nav-profile"], [data-e2e="nav-home"], nav, aside');
  const hasVideo = document.querySelectorAll('video').length > 0;
  const onVideoDetail = /\/@[^/]+\/video\/\d+/.test(path) || /\/video\/\d+/.test(path);
  return {
    ok: !onVideoDetail && (/^\/(foryou)?\/?$/.test(path) || url === 'https://www.tiktok.com/' || url === 'https://www.tiktok.com') && (hasSidebar || hasVideo || videoLinks.length > 0),
    url,
    path,
    onVideoDetail,
    hasSidebar,
    hasVideo,
    videoLinks: videoLinks.length,
    readyState: document.readyState,
    title: document.title || ''
  };
})()
"""
    while time.time() < deadline:
        try:
            last = send_chrome_command(page["webSocketDebuggerUrl"], "Runtime.evaluate", {
                "expression": expression,
                "returnByValue": True,
                "awaitPromise": True,
            }, timeout=4).get("result", {}).get("result", {}).get("value") or {}
            if last.get("ok"):
                result.update(last)
                result["ok"] = True
                return result
        except Exception as exc:
            last = {"error": str(exc)[:180]}
        time.sleep(0.4)
    result.update(last if isinstance(last, dict) else {})
    return result


def capture_tiktok_visible_frame(page, max_bytes=900000, browser_mode="headed"):
    if not page or not page.get("webSocketDebuggerUrl"):
        return ""
    hidden = str(browser_mode or "").strip().lower() == "hidden"
    try:
        canvas_frame = send_chrome_command(page["webSocketDebuggerUrl"], "Runtime.evaluate", {
            "expression": r"""
(() => {
  const visible = (el) => {
    if (!el) return false;
    const r = el.getBoundingClientRect();
    const s = getComputedStyle(el);
    return r.width >= 120 && r.height >= 160 && s.display !== 'none' && s.visibility !== 'hidden';
  };
  const videos = Array.from(document.querySelectorAll('video')).filter(visible).map(video => {
    const r = video.getBoundingClientRect();
    const area = Math.max(0, Math.min(r.right, window.innerWidth) - Math.max(r.left, 0)) * Math.max(0, Math.min(r.bottom, window.innerHeight) - Math.max(r.top, 0));
    return {video, area};
  }).sort((a, b) => b.area - a.area);
  const video = videos[0] && videos[0].video;
  if (!video || video.readyState < 2) return '';
  try {
    const r = video.getBoundingClientRect();
    const sourceW = video.videoWidth || Math.round(r.width) || 360;
    const sourceH = video.videoHeight || Math.round(r.height) || 640;
    const scale = Math.min(1, 640 / Math.max(sourceW, sourceH));
    const canvas = document.createElement('canvas');
    canvas.width = Math.max(1, Math.round(sourceW * scale));
    canvas.height = Math.max(1, Math.round(sourceH * scale));
    const ctx = canvas.getContext('2d');
    ctx.drawImage(video, 0, 0, canvas.width, canvas.height);
    return canvas.toDataURL('image/jpeg', 0.72);
  } catch (_) {
    return '';
  }
})()
""",
            "returnByValue": True,
            "awaitPromise": True,
        }, timeout=8).get("result", {}).get("result", {}).get("value") or ""
        if isinstance(canvas_frame, str) and canvas_frame.startswith("data:image/") and len(canvas_frame) <= max_bytes:
            return canvas_frame
        box = send_chrome_command(page["webSocketDebuggerUrl"], "Runtime.evaluate", {
            "expression": r"""
(() => {
  const visible = (el) => {
    if (!el) return false;
    const r = el.getBoundingClientRect();
    const s = getComputedStyle(el);
    return r.width >= 120 && r.height >= 160 && s.display !== 'none' && s.visibility !== 'hidden' && r.bottom > 0 && r.right > 0 && r.top < window.innerHeight && r.left < window.innerWidth;
  };
  const videos = Array.from(document.querySelectorAll('video')).filter(visible).map(video => {
    const r = video.getBoundingClientRect();
    const area = Math.max(0, Math.min(r.right, window.innerWidth) - Math.max(r.left, 0)) * Math.max(0, Math.min(r.bottom, window.innerHeight) - Math.max(r.top, 0));
    return {x: Math.max(0, r.left), y: Math.max(0, r.top), width: Math.min(r.width, window.innerWidth), height: Math.min(r.height, window.innerHeight), area};
  }).sort((a, b) => b.area - a.area);
  const first = videos[0];
  if (!first) return {ok: false, reason: 'no_visible_video'};
  const scale = Math.min(1, 640 / Math.max(first.width, first.height));
  return {
    ok: true,
    clip: {
      x: Math.max(0, first.x),
      y: Math.max(0, first.y),
      width: Math.max(80, first.width),
      height: Math.max(80, first.height),
      scale
    }
  };
})()
""",
            "returnByValue": True,
            "awaitPromise": True,
        }, timeout=5).get("result", {}).get("result", {}).get("value") or {}
        clip = box.get("clip") if isinstance(box, dict) else None
        if not (box.get("ok") and isinstance(clip, dict)):
            return ""
        shot = send_chrome_command(page["webSocketDebuggerUrl"], "Page.captureScreenshot", {
            "format": "jpeg",
            "quality": 72,
            "clip": {
                "x": max(0, float(clip.get("x") or 0)),
                "y": max(0, float(clip.get("y") or 0)),
                "width": max(80, float(clip.get("width") or 320)),
                "height": max(80, float(clip.get("height") or 480)),
                "scale": max(0.1, min(1.0, float(clip.get("scale") or 1))),
            },
            "fromSurface": True,
            "captureBeyondViewport": False,
        }, timeout=8).get("result", {})
        data = shot.get("data") if isinstance(shot, dict) else ""
        if not data:
            return ""
        data_url = "data:image/jpeg;base64," + data
        return data_url if len(data_url) <= max_bytes else ""
    except Exception as exc:
        app_log("warn", "discovery.tiktok_frame_capture_failed", browser_mode=browser_mode, hidden=hidden, error=str(exc)[:180])
        return ""


def wait_for_tiktok_sidebar_ready(page, timeout=24):
    deadline = time.time() + max(2.0, float(timeout or 24))
    last = {}
    expression = r"""
(() => {
  const clean = (value) => String(value || '').replace(/\s+/g, ' ').trim();
  const visible = (el) => {
    if (!el) return false;
    const r = el.getBoundingClientRect();
    const s = getComputedStyle(el);
    return r.width > 28 && r.height > 18 && s.display !== 'none' && s.visibility !== 'hidden' && r.left < Math.max(360, window.innerWidth * 0.36);
  };
  const navNodes = Array.from(document.querySelectorAll('nav, aside, [role="navigation"], [data-e2e*="nav"], [data-e2e*="sidebar"], [class*="Side"], [class*="side"], [class*="Nav"], [class*="nav"]'))
    .filter(visible);
  const linkNodes = Array.from(document.querySelectorAll('a[href], button, [role="button"]')).filter(visible);
  const text = clean(navNodes.map(el => el.innerText || el.textContent || '').join(' ') || document.body && (document.body.innerText || document.body.textContent) || '');
  const leftText = clean(linkNodes
    .filter(el => {
      const r = el.getBoundingClientRect();
      return r.left < Math.max(340, window.innerWidth * 0.34);
    })
    .map(el => el.innerText || el.textContent || el.getAttribute('aria-label') || el.getAttribute('title') || '')
    .join(' '));
  const source = clean(text + ' ' + leftText);
  const hasNavText = /(For You|Following|Friends|Explore|LIVE|Profile|More|Home|推荐|关注|朋友|探索|直播|个人资料|更多|首页)/i.test(source);
  const videoCount = document.querySelectorAll('video').length;
  const ok = navNodes.length > 0 && hasNavText;
  return {
    ok,
    nav_count: navNodes.length,
    left_link_count: linkNodes.length,
    video_count: videoCount,
    title: document.title || '',
    url: location.href,
    readyState: document.readyState,
    sample: source.slice(0, 240),
  };
})()
"""
    while time.time() < deadline:
        try:
            last = send_chrome_command(page["webSocketDebuggerUrl"], "Runtime.evaluate", {
                "expression": expression,
                "returnByValue": True,
                "awaitPromise": True,
            }, timeout=5).get("result", {}).get("result", {}).get("value") or {}
            if last.get("ok"):
                return last
        except Exception as exc:
            last = {"ok": False, "error": str(exc)[:220]}
        time.sleep(0.45)
    return last


def wait_for_tiktok_video_info_ready(page, timeout=18):
    deadline = time.time() + max(2.0, float(timeout or 18))
    last = {}
    expression = r"""
(() => {
  const clean = (value) => String(value || '').replace(/\s+/g, ' ').trim();
  const visible = (el) => {
    if (!el) return false;
    const r = el.getBoundingClientRect();
    const s = getComputedStyle(el);
    return r.width > 8 && r.height > 8 && s.display !== 'none' && s.visibility !== 'hidden';
  };
  const textOf = (el) => clean([
    el && (el.innerText || el.textContent),
    el && el.getAttribute && el.getAttribute('aria-label'),
    el && el.getAttribute && el.getAttribute('title'),
  ].filter(Boolean).join(' '));
  const descNodes = Array.from(document.querySelectorAll('[data-e2e*="video-desc"], [class*="video-desc"], [class*="DivVideoDesc"], h1, h2, p'))
    .filter(visible)
    .map(textOf)
    .filter(text => text && text.length >= 2 && !/^(For You|Following|LIVE|Explore|Friends|Upload|Log in|Sign up|Search|Home|Profile|Inbox)$/i.test(text));
  const metricNodes = Array.from(document.querySelectorAll('[data-e2e*="like"], [data-e2e*="comment"], [data-e2e*="share"], button[aria-label], strong, span'))
    .filter(visible)
    .map(textOf)
    .filter(Boolean);
  const metricText = clean(metricNodes.join(' '));
  const hasMetrics = /(\d[\d.,]*\s*([kKmMwW万亿])?|[点赞评论分享喜欢]|likes?|comments?|shares?)/i.test(metricText);
  const anchors = Array.from(document.querySelectorAll('a[href]')).map(a => a.href || a.getAttribute('href') || '');
  const videoLinks = anchors.filter(href => /tiktok\.com\/@[^/]+\/video\/\d{8,25}/.test(href) || /\/@[^/]+\/video\/\d{8,25}/.test(href));
  const scriptText = Array.from(document.scripts || []).map(s => s && s.textContent || '').join('\n').slice(0, 900000);
	  const structuredVideoLinks = (scriptText.match(/\/@[^/]+\/video\/\d{8,25}/g) || []).length;
	  const structuredItems = /ItemModule|itemStruct|aweme_id|awemeId|diggCount|playCount|commentCount|shareCount|uniqueId/.test(scriptText) || structuredVideoLinks > 0 || Boolean(window.SIGI_STATE || window.__SIGI_STATE__);
	  const videos = Array.from(document.querySelectorAll('video')).filter(visible);
		  const ok = videoLinks.length > 0 || structuredVideoLinks > 0;
  return {
    ok,
    videos: videos.length,
    desc_nodes: descNodes.length,
    has_metrics: hasMetrics,
	    video_links: videoLinks.length,
	    structured_video_links: structuredVideoLinks,
    structured_items: Boolean(structuredItems),
    title: document.title || '',
    url: location.href,
    readyState: document.readyState,
    sample: clean(descNodes.concat(metricNodes).join(' ')).slice(0, 260),
  };
})()
"""
    while time.time() < deadline:
        try:
            last = send_chrome_command(page["webSocketDebuggerUrl"], "Runtime.evaluate", {
                "expression": expression,
                "returnByValue": True,
                "awaitPromise": True,
            }, timeout=5).get("result", {}).get("result", {}).get("value") or {}
            if last.get("ok"):
                return last
        except Exception as exc:
            last = {"ok": False, "error": str(exc)[:220]}
        time.sleep(0.45)
    return last


def _looks_foreign_text(text):
    text = str(text or "")
    if not text.strip():
        return False
    latin = len(re.findall(r"[A-Za-z]", text))
    cjk = len(re.findall(r"[\u4e00-\u9fff]", text))
    return latin >= 24 and latin > cjk * 2


def translate_discovery_posts(posts, platform=""):
    targets = []
    for idx, item in enumerate(posts[:20]):
        source = " ".join([
            str(item.get("title") or ""),
            str(item.get("snippet") or item.get("raw_text") or ""),
        ]).strip()
        if _looks_foreign_text(source):
            targets.append({"idx": idx, "text": _clean_discovery_text(source, 900)})
    if not targets:
        return {"ok": True, "translated_count": 0, "skipped": True}
    try:
        raw = call_glm_chat([
            {
                "role": "system",
                "content": "你是社媒内容翻译助手。把外文社媒帖子译成自然中文，只翻译用户提供文本，不扩写，不添加观点。",
            },
            {
                "role": "user",
                "content": (
                    "平台：" + (PLATFORM_NAMES.get(platform, platform) or platform) + "\n"
                    "请严格输出 JSON，且仅输出 JSON，结构为 {\"items\":[{\"idx\":0,\"translation\":\"中文翻译\"}]}。\n"
                    "待翻译文本：\n" + json.dumps(targets, ensure_ascii=False)
                ),
            },
        ], temperature=0.2, max_tokens=2200, response_format={"type": "json_object"})
        obj = parse_glm_article_json(raw, context="发现外文翻译")
        translated = 0
        for row in obj.get("items") or []:
            if not isinstance(row, dict):
                continue
            try:
                idx = int(row.get("idx"))
            except Exception:
                continue
            if 0 <= idx < len(posts):
                text = _clean_discovery_text(row.get("translation"), 700)
                if text:
                    posts[idx]["translation"] = text
                    translated += 1
        return {"ok": True, "translated_count": translated}
    except Exception as exc:
        app_log("warn", "discovery.translate_failed", platform=platform, error=str(exc))
        return {"ok": False, "translated_count": 0, "error": str(exc)}


def warmup_login_page(page, risk_level="balanced"):
    try:
        send_chrome_command(page["webSocketDebuggerUrl"], "Page.bringToFront", {}, timeout=10)
    except Exception:
        pass
    first_pause = human_pause(risk_level, "step_pause")
    state = discovery_page_state(page)
    width = max(640, int(state.get("w") or 1280))
    height = max(520, int(state.get("h") or 800))
    x = random.randint(int(width * 0.42), int(width * 0.58))
    y = random.randint(int(height * 0.36), int(height * 0.62))
    hover = human_chrome_hover(page, x, y, risk_level)
    second_pause = human_pause(risk_level, "step_pause")
    return {
        "ok": True,
        "state": state,
        "hover": hover,
        "pause_seconds": round(first_pause + second_pause, 3),
    }


def extract_discovery_posts(page, platform, limit=20):
    limit = max(1, min(50, int(limit or 20)))
    expression = r"""
(() => {
  const platform = %s;
  const limit = %d;
  const clean = (value) => String(value || '').replace(/\s+/g, ' ').trim();
  const visible = (el) => {
    if (!el) return false;
    const r = el.getBoundingClientRect();
    const s = getComputedStyle(el);
    return r.width > 24 && r.height > 16 && s.display !== 'none' && s.visibility !== 'hidden';
  };
  const absUrl = (href) => {
    try { return href ? new URL(href, location.href).href : ''; } catch (_) { return href || ''; }
  };
  const parseNum = (value) => {
    const raw = clean(value).replace(/,/g, '');
    if (!raw) return null;
    const m = raw.match(/(-?\d+(?:\.\d+)?)\s*([kKmMwW万亿]?)/);
    if (!m) return null;
    let n = parseFloat(m[1]);
    const u = m[2] || '';
    if (/k/i.test(u)) n *= 1000;
    if (/m/i.test(u)) n *= 1000000;
    if (/w/i.test(u) || u === '万') n *= 10000;
    if (u === '亿') n *= 100000000;
    return Number.isFinite(n) ? Math.round(n) : null;
  };
  const metricFromText = (text, patterns) => {
    for (const pattern of patterns) {
      const m = clean(text).match(pattern);
      if (m) {
        const n = parseNum(m[1]);
        if (n !== null) return n;
      }
    }
    return null;
  };
  const firstText = (root, selectors) => {
    for (const selector of selectors) {
      const el = (root.matches && root.matches(selector)) ? root : root.querySelector(selector);
      const text = clean(el && (el.innerText || el.textContent));
      if (text) return text;
    }
    return '';
  };
  const firstHref = (root, selectors) => {
    for (const selector of selectors) {
      const el = (root.matches && root.matches(selector)) ? root : root.querySelector(selector);
      const href = el && (el.href || el.getAttribute('href'));
      if (href) return absUrl(href);
    }
    return '';
  };
  const textOf = (el) => clean([
    el && (el.innerText || el.textContent),
    el && el.getAttribute && el.getAttribute('aria-label'),
    el && el.getAttribute && el.getAttribute('title'),
    el && el.title,
  ].filter(Boolean).join(' '));
  const metricFromElements = (root, names, patterns) => {
    const scope = root || document;
    const selectors = [];
    (names || []).forEach(name => {
      selectors.push(`[data-e2e="${name}"]`);
      selectors.push(`[data-e2e*="${name}"]`);
      selectors.push(`[aria-label*="${name}" i]`);
      selectors.push(`[title*="${name}" i]`);
    });
    const nodes = [];
    selectors.forEach(selector => {
      try { nodes.push(...Array.from(scope.querySelectorAll(selector))); } catch (_) {}
    });
    for (const el of nodes) {
      const direct = parseNum(textOf(el));
      if (direct !== null) return direct;
      const parentText = textOf(el.parentElement || el);
      const fromParent = metricFromText(parentText, patterns);
      if (fromParent !== null) return fromParent;
    }
    const attrText = Array.from(scope.querySelectorAll('[aria-label], [title], [data-e2e]')).slice(0, 220)
      .map(el => textOf(el))
      .join(' ');
    const fromAttrs = metricFromText(attrText, patterns);
    if (fromAttrs !== null) return fromAttrs;
    return metricFromText(textOf(scope), patterns);
  };
  const tiktokMetricRoot = (seed) => {
    let best = seed || document.body;
    let cur = seed;
    for (let depth = 0; cur && depth < 12; depth += 1, cur = cur.parentElement) {
      const rect = cur.getBoundingClientRect ? cur.getBoundingClientRect() : { width: 0, height: 0 };
      const hasVideo = !!cur.querySelector && !!cur.querySelector('video');
      const hasMetrics = !!cur.querySelector && !!cur.querySelector('[data-e2e*="like"], [data-e2e*="comment"], [data-e2e*="share"], [aria-label*="like" i], [aria-label*="comment" i], [aria-label*="share" i]');
      if (hasVideo && hasMetrics && rect.width >= 240 && rect.height >= 220) return cur;
      if (hasVideo && rect.width >= 240 && rect.height >= 220) best = cur;
    }
    return best || document.body;
  };
  const tiktokMetrics = (root, fallbackText) => {
    const scope = root || document;
    const metricText = clean([
      fallbackText || '',
      textOf(scope),
      Array.from(scope.querySelectorAll('[aria-label], [title], [data-e2e]')).slice(0, 220).map(el => textOf(el)).join(' '),
    ].join(' '));
    const scorePatterns = [
      /([\d.,]+[kKmMwW万亿]?)\s*(?:likes?|赞|点赞)/i,
      /(?:likes?|赞|点赞)\s*([\d.,]+[kKmMwW万亿]?)/i,
    ];
    const commentPatterns = [
      /([\d.,]+[kKmMwW万亿]?)\s*(?:comments?|评论)/i,
      /(?:comments?|评论)\s*([\d.,]+[kKmMwW万亿]?)/i,
    ];
    const sharePatterns = [
      /([\d.,]+[kKmMwW万亿]?)\s*(?:shares?|分享)/i,
      /(?:shares?|分享)\s*([\d.,]+[kKmMwW万亿]?)/i,
    ];
    const readPatterns = [
      /([\d.,]+[kKmMwW万亿]?)\s*(?:views?|plays?|播放|观看)/i,
      /(?:views?|plays?|播放|观看)\s*([\d.,]+[kKmMwW万亿]?)/i,
    ];
    return {
      score: metricFromElements(scope, ['like-count', 'like', 'digg'], scorePatterns) ?? metricFromText(metricText, scorePatterns),
      comments: metricFromElements(scope, ['comment-count', 'comment'], commentPatterns) ?? metricFromText(metricText, commentPatterns),
      shares: metricFromElements(scope, ['share-count', 'share'], sharePatterns) ?? metricFromText(metricText, sharePatterns),
      reads: metricFromElements(scope, ['play-count', 'view-count', 'views', 'plays'], readPatterns) ?? metricFromText(metricText, readPatterns),
    };
  };
  const mediaFromRoot = (root) => {
    const items = [];
    const add = (item) => {
      if (!item || !item.url) return;
      const key = item.type + '|' + item.url;
      if (items.some(v => (v.type + '|' + v.url) === key)) return;
      items.push(item);
    };
	    Array.from(root.querySelectorAll('img')).slice(0, 8).forEach(img => {
	      const r = img.getBoundingClientRect();
	      const src = img.currentSrc || img.src || img.getAttribute('src') || '';
	      if (!src || r.width < 40 || r.height < 40) return;
	      if (/^data:image\/gif/i.test(src)) return;
	      add({
        type: 'image',
        url: absUrl(src),
        alt: clean(img.alt || img.getAttribute('aria-label') || img.title || ''),
        width: Math.round(r.width),
        height: Math.round(r.height),
      });
    });
    Array.from(root.querySelectorAll('video')).slice(0, 4).forEach(video => {
      const r = video.getBoundingClientRect();
      const src = video.currentSrc || video.src || (video.querySelector('source') && video.querySelector('source').src) || '';
      const poster = video.poster || '';
      let frameDataUrl = '';
      try {
        if (r.width >= 40 && r.height >= 40 && video.readyState >= 2) {
          const canvas = document.createElement('canvas');
          canvas.width = Math.min(640, Math.max(1, Math.round(video.videoWidth || r.width)));
          canvas.height = Math.min(640, Math.max(1, Math.round(video.videoHeight || r.height)));
          const ctx = canvas.getContext('2d');
          ctx.drawImage(video, 0, 0, canvas.width, canvas.height);
          frameDataUrl = canvas.toDataURL('image/jpeg', 0.72);
        }
      } catch (_) {
        frameDataUrl = '';
      }
      add({
        type: 'video',
        url: absUrl(src || poster || location.href),
        poster: poster ? absUrl(poster) : '',
        frame_data_url: frameDataUrl && frameDataUrl.length < 900000 ? frameDataUrl : '',
        width: Math.round(r.width),
        height: Math.round(r.height),
      });
    });
    return items.slice(0, 8);
  };
  const identityText = (value) => clean(String(value || '').replace(/[\u200b-\u200f\u202a-\u202e]/g, '')).toLowerCase();
  const tiktokItemKey = (item) => {
    if (!item) return '';
    const candidates = [item.identity_key, item.url];
    for (const value of candidates) {
      const text = String(value || '');
      let m = text.match(/\/@([^/]+)\/video\/(\d{8,25})/);
      if (m) return 'video:' + identityText(m[1]).replace(/^@/, '') + ':' + m[2];
      m = text.match(/tiktok-video:([^:|]+):(\d{8,25})/i);
      if (m) return 'video:' + identityText(m[1]).replace(/^@/, '') + ':' + m[2];
    }
    const title = identityText(item.title || item.source_text || item.snippet);
    const author = identityText(item.author || '').replace(/^@/, '');
    if (title && !title.startsWith('pc_web_') && author) return 'author-title:' + author + ':' + title;
    const source = String(item.identity_key || item.url || '');
    const marker = '#tiktok-';
    const idx = source.indexOf(marker);
    if (idx >= 0) {
      const parts = decodeURIComponent(source.slice(idx + marker.length)).split('|')
        .map(part => identityText(part))
        .filter(part => part && !/^(blob:|https?:\/\/|data:)/i.test(part) && !part.startsWith('pc_web_'));
      if (parts.length >= 2 && parts[1].length <= 80) return 'author-title:' + parts[1].replace(/^@/, '') + ':' + parts[0];
      if (parts[0]) return 'title:' + parts[0];
    }
    if (title && !title.startsWith('pc_web_')) return 'title-metrics:' + title + ':' + [item.score, item.comments, item.shares, item.reads].map(v => Number.isInteger(v) ? v : '-').join(':');
    return identityText(item.identity_key || item.url || item.title || '');
  };
	  const uniq = (items) => {
	    const seen = new Set();
	    return items.filter(item => {
	      const key = platform === 'tiktok' ? tiktokItemKey(item) : clean(item.identity_key || item.url || item.title || '').toLowerCase();
	      if (!key || seen.has(key)) return false;
	      seen.add(key);
	      return true;
	    });
	  };
  const reddit = () => {
	    let nodes = Array.from(document.querySelectorAll('shreddit-post')).filter(visible);
    if (!nodes.length) {
      nodes = Array.from(document.querySelectorAll('article[data-testid="post-container"], [data-testid="post-container"], article')).filter(visible);
    }
    if (!nodes.length) {
      // Current Reddit search can expose links before it upgrades result cards to shreddit-post.
      const seen = new Set();
      nodes = Array.from(document.querySelectorAll('a[href*="/comments/"]'))
        .filter(visible)
        .map(link => link.closest('shreddit-post, article[data-testid="post-container"], [data-testid="post-container"], article') || link)
        .filter(node => {
          if (seen.has(node)) return false;
          seen.add(node);
          return true;
        });
    }
    nodes = nodes.slice(0, limit * 3);
    const cleanRedditBody = (value, title) => {
      const titleKey = clean(title).toLowerCase();
      const seen = new Set();
      const badLine = /^(Because you['’]ve shown interest|Because you visited|Similar to|Popular on Reddit|Trending now|Promoted|Sponsored|Join|Joined|Share|Award|Reply|Vote|Upvote|Downvote|Log in|Sign up|Open menu|More options|Skip to|Sort by|Add a comment|View community info|See more)$/i;
      const metricLine = /^(\d[\d.,]*\s*)?(upvotes?|comments?|points?|replies|awards?)$/i;
      const out = [];
      String(value || '').split(/\n+/).forEach(line => {
        const text = clean(line);
        if (!text || text.length < 2) return;
        if (titleKey && text.toLowerCase() === titleKey) return;
        if (badLine.test(text)) return;
        if (metricLine.test(text)) return;
        if (/^r\/[A-Za-z0-9_]{2,30}$/.test(text) || /^u\/[A-Za-z0-9_-]{2,30}$/.test(text)) return;
        const key = text.toLowerCase();
        if (seen.has(key)) return;
        seen.add(key);
        out.push(text);
      });
      return out.join('\n').trim();
    };
    const redditBodyText = (el, title) => {
      const selectors = [
        '[slot="text-body"]',
        'div[slot="text-body"]',
        '[data-testid="post-content"]',
        '[data-post-click-location="text-body"]',
        'shreddit-post-body',
        '.md',
      ];
      for (const selector of selectors) {
        const texts = Array.from(el.querySelectorAll(selector))
          .filter(visible)
          .map(node => clean(node.innerText || node.textContent))
          .filter(Boolean);
        const body = cleanRedditBody(texts.join('\n'), title);
        if (body) return body;
      }
      const paragraphs = Array.from(el.querySelectorAll('p'))
        .filter(visible)
        .filter(node => !node.closest('a[slot="title"], [slot="title"], a[href*="/comments/"]'))
        .map(node => clean(node.innerText || node.textContent))
        .filter(Boolean);
      return cleanRedditBody(paragraphs.join('\n'), title);
    };
    return uniq(nodes.map((el, idx) => {
      const allText = clean(el.innerText || el.textContent);
      const title = clean(
        el.getAttribute('post-title') ||
        firstText(el, ['a[slot="title"]', '[slot="title"]', 'h1', 'h2', 'h3', 'a[data-click-id="body"]', 'a[href*="/comments/"]'])
      );
      const url = absUrl(
        el.getAttribute('permalink') ||
        firstHref(el, ['a[slot="title"]', 'a[href*="/comments/"]', 'a[data-click-id="body"]']) ||
        el.getAttribute('content-href')
      );
      let score = parseNum(el.getAttribute('score') || el.getAttribute('upvote-count') || '');
      let comments = parseNum(el.getAttribute('comment-count') || '');
      if (score === null) {
        score = metricFromText(allText, [
          /([\d.,]+[kKmM万亿]?)\s*(?:upvotes?|points?|赞|点赞)/i,
          /(?:upvotes?|points?|赞|点赞)\s*([\d.,]+[kKmM万亿]?)/i,
        ]);
      }
      if (comments === null) {
        comments = metricFromText(allText, [
          /([\d.,]+[kKmM万亿]?)\s*(?:comments?|评论|条评论)/i,
          /(?:comments?|评论|条评论)\s*([\d.,]+[kKmM万亿]?)/i,
        ]);
      }
      let community = clean(el.getAttribute('subreddit-prefixed-name') || '');
      if (!community) {
        const m = allText.match(/\br\/[A-Za-z0-9_]{2,30}\b/);
        community = m ? m[0] : '';
      }
      const author = clean(
        el.getAttribute('author') ||
        firstText(el, ['a[href^="/user/"]', 'a[href*="/user/"]', 'a[href^="/u/"]'])
      );
      const bodyText = redditBodyText(el, title);
      const snippet = bodyText.slice(0, 420);
      return {
        platform,
        rank: idx + 1,
        title,
        url,
        community,
        author,
        score,
        comments,
        created_at: clean(el.getAttribute('created-timestamp') || ''),
        snippet,
        source_text: bodyText.slice(0, 5000),
        raw_text: bodyText.slice(0, 5000),
        media_items: mediaFromRoot(el),
      };
	    }).filter(item => item.title || item.snippet)).slice(0, limit);
	  };
		  const toutiao = () => {
		    const isArticleHref = (href) => {
	      const url = absUrl(href);
	      if (!url) return false;
	      try {
	        const u = new URL(url, location.href);
	        if (!/(\.|^)toutiao\.com$/.test(u.hostname)) return false;
	        const path = u.pathname || '';
	        return /\/(article|group|video|w)\//.test(path) || /\/a\d+/.test(path) || /group\/\d+/.test(path);
	      } catch (_) {
	        return /toutiao\.com\/(article|group|video|w|a\d+)/.test(url);
	      }
	    };
	    const meaningfulTitle = (text) => {
	      const value = clean(text);
	      if (value.length < 8 || value.length > 120) return '';
	      if (/^(登录|注册|搜索|发布|首页|视频|图片|问答|热榜|更多|推荐|关注)$/.test(value)) return '';
	      return value;
	    };
	    const containerFor = (anchor) => {
	      if (anchor.closest('li')) return anchor.closest('li');
	      let cur = anchor;
	      for (let depth = 0; cur && depth < 5; depth += 1, cur = cur.parentElement) {
	        const text = clean(cur.innerText || cur.textContent);
	        const rect = cur.getBoundingClientRect();
	        if (rect.width >= 160 && rect.height >= 24 && text.length >= 8 && text.length <= 700) {
	          const linkCount = cur.querySelectorAll('a[href]').length;
	          if (linkCount <= 4 || /feed|card|item|article|cell|media/i.test(String(cur.className || ''))) return cur;
	        }
	      }
	      return anchor.parentElement || anchor;
	    };
		    const candidates = [];
	    Array.from(document.querySelectorAll('a[href]')).forEach(anchor => {
	      const href = anchor.href || anchor.getAttribute('href') || '';
	      if (!isArticleHref(href)) return;
	      const container = containerFor(anchor);
	      const allText = clean(container.innerText || container.textContent);
	      const anchorText = meaningfulTitle(anchor.innerText || anchor.textContent);
	      const title = meaningfulTitle(
	        anchorText ||
	        firstText(container, ['h1', 'h2', 'h3', '[class*="title"]', '[class*="Title"]', 'a[href*="/article/"]', 'a[href*="/group/"]'])
	      );
	      if (!title && allText.length < 24) return;
	      const url = absUrl(anchor.href || anchor.getAttribute('href'));
	      const author = firstText(container, ['[class*="source"]', '[class*="author"]', '[class*="user"]', '[class*="name"]']);
	      const comments = metricFromText(allText, [
	        /([\d.,]+[kKmMwW万亿]?)\s*(?:评论|条评论|回复)/i,
	        /(?:评论|条评论|回复)\s*([\d.,]+[kKmMwW万亿]?)/i,
	      ]);
	      const score = metricFromText(allText, [
	        /([\d.,]+[kKmMwW万亿]?)\s*(?:赞|点赞|喜欢)/i,
	        /(?:赞|点赞|喜欢)\s*([\d.,]+[kKmMwW万亿]?)/i,
	      ]);
	      const reads = metricFromText(allText, [
	        /([\d.,]+[kKmMwW万亿]?)\s*(?:阅读|浏览|播放|展现)/i,
	        /(?:阅读|浏览|播放|展现)\s*([\d.,]+[kKmMwW万亿]?)/i,
	      ]);
	      candidates.push({
	        platform,
	        rank: candidates.length + 1,
	        title: title || meaningfulTitle(allText.slice(0, 80)),
	        url,
	        community: '今日头条',
	        author: clean(author),
	        score,
	        comments,
	        reads,
	        created_at: firstText(container, ['time', '[class*="time"]', '[class*="date"]']),
	        snippet: (allText === title ? '' : allText).slice(0, 420),
	        raw_text: allText.slice(0, 5000),
	        media_items: mediaFromRoot(container),
	      });
		    });
		    return uniq(candidates.filter(item => item.title || item.snippet)).slice(0, limit);
		  };
			  const tiktok = () => {
			    const isInternalTikTokStateText = (value) => /^(?:pc_web_|web_|Web_|explorePage_|.*_explorePage_|.*explorePage_)/.test(clean(value));
			    const isVideoHref = (href) => {
		      const url = absUrl(href);
		      if (!url) return false;
		      try {
		        const u = new URL(url, location.href);
		        return /(^|\.)tiktok\.com$/.test(u.hostname) && /\/@[^/]+\/video\/\d+/.test(u.pathname);
		      } catch (_) {
		        return /tiktok\.com\/@[^/]+\/video\/\d+/.test(url);
		      }
		    };
			    const meaningfulText = (text) => {
			      const value = clean(text);
			      if (!value || value.length < 2) return '';
			      if (isInternalTikTokStateText(value)) return '';
			      if (/^(For You|Following|LIVE|Explore|Friends|Upload|Log in|Sign up|TikTok|Search|Home|Profile|Inbox|Share|Copy link|Report)$/i.test(value)) return '';
			      return value;
			    };
		    const cleanDescription = (value) => {
		      const seen = new Set();
		      const lines = String(value || '')
		        .split(/\n+/)
		        .map(meaningfulText)
		        .filter(Boolean)
		        .filter(line => {
		          if (/^(Like|Comment|Share|收藏|点赞|评论|分享|Follow|Following)$/i.test(line)) return false;
		          if (/^[\d.,kKmMwW万亿]+\s*(likes?|comments?|shares?|views?|赞|评论|分享|播放)$/i.test(line)) return false;
		          const key = line.toLowerCase();
		          if (seen.has(key)) return false;
		          seen.add(key);
		          return true;
		        });
		      return lines.join('\n').trim();
		    };
			    const meta = (...names) => {
		      for (const name of names) {
		        const el = document.querySelector(`meta[property="${name}"], meta[name="${name}"]`);
		        const value = clean(el && el.getAttribute('content'));
		        if (value) return value;
		      }
			      return '';
			    };
			    const canonicalVideoUrl = () => {
			      const values = [
			        location.href,
			        document.querySelector('link[rel="canonical"]') && document.querySelector('link[rel="canonical"]').href,
			        meta('og:url', 'twitter:url'),
			      ];
			      for (const value of values) {
			        const url = absUrl(value);
			        if (url && isVideoHref(url)) return url;
			      }
			      return '';
			    };
		    const decodeMaybeJson = (value) => {
		      const raw = String(value || '');
		      try { return JSON.parse('"' + raw.replace(/"/g, '\\"') + '"'); } catch (_) { return raw; }
		    };
		    const scriptDescriptionHints = () => {
		      const text = Array.from(document.scripts || []).map(s => s && s.textContent || '').join('\n').slice(0, 700000);
		      const out = [];
		      const patterns = [
		        /"desc"\s*:\s*"([^"]{2,500})"/g,
		        /"description"\s*:\s*"([^"]{2,500})"/g,
		        /"shareDesc"\s*:\s*"([^"]{2,500})"/g,
		        /"text"\s*:\s*"([^"]{2,500})"/g
		      ];
		      for (const pattern of patterns) {
		        let m;
		        while ((m = pattern.exec(text)) && out.length < 8) {
		          const value = cleanDescription(decodeMaybeJson(m[1]));
		          if (value && !out.includes(value)) out.push(value);
		        }
		      }
		      return out;
		    };
		    const titleFromSources = (...values) => {
		      for (const value of values) {
		        const cleaned = cleanDescription(value)
		          .replace(/^TikTok video from [^:：]+[:：]\s*/i, '')
		          .replace(/\s*\|\s*TikTok.*$/i, '')
		          .replace(/^["“]|["”]$/g, '')
		          .trim();
		        if (!cleaned) continue;
		        const line = cleaned.split(/\n+/).map(meaningfulText).find(text =>
		          text &&
		          text.length >= 2 &&
		          !/^(TikTok|TikTok video|Make Your Day|TikTok - Make Your Day)$/i.test(text) &&
		          !/^(For You|Following|LIVE|Explore|Friends|Upload|Log in|Sign up|Search|Home|Profile|Inbox)$/i.test(text)
		        );
		        if (line) return line.slice(0, 180);
		      }
		      return '';
		    };
		    const videoIdFromUrl = (url) => {
		      const m = String(url || '').match(/\/@([^/]+)\/video\/(\d+)/);
		      return m ? ('tiktok-video:' + decodeURIComponent(m[1]) + ':' + m[2]) : '';
		    };
		    const videoIdValue = (...values) => {
		      for (const value of values) {
		        if (Array.isArray(value)) {
		          const nested = videoIdValue(...value);
		          if (nested) return nested;
		          continue;
		        }
		        if (value && typeof value === 'object') continue;
		        const text = String(value || '').trim();
		        if (!text) continue;
		        const fromUrl = text.match(/\/video\/(\d{8,25})/);
		        if (fromUrl) return fromUrl[1];
		        if (/^\d{8,25}$/.test(text)) return text;
		      }
		      return '';
		    };
		    const identityFor = (parts) => {
		      const joined = (parts || []).map(v => clean(v)).filter(Boolean).join('|').slice(0, 480);
		      return joined || ('tiktok-position:' + Math.round(window.scrollY || document.documentElement.scrollTop || 0));
		    };
		    const firstString = (...values) => {
		      for (const value of values) {
		        if (Array.isArray(value)) {
		          const nested = firstString(...value);
		          if (nested) return nested;
		        } else if (typeof value === 'string' || typeof value === 'number') {
		          const text = clean(value);
		          if (text) return text;
		        }
		      }
		      return '';
		    };
			    const structuredNum = (...values) => {
			      for (const value of values) {
			        if (value === 0) return 0;
			        if (typeof value === 'number' && Number.isFinite(value)) return Math.round(value);
		        if (typeof value === 'string') {
		          const parsed = parseNum(value);
		          if (parsed !== null) return parsed;
		        }
			      }
			      return null;
			    };
			    const firstStructuredNum = (...values) => {
			      for (const value of values) {
			        const parsed = structuredNum(value);
			        if (parsed !== null) return parsed;
			      }
			      return null;
			    };
		    const collectMediaValues = (value, out) => {
		      if (!value || out.length >= 8) return;
		      if (typeof value === 'string') {
		        const text = value.trim();
		        if (/^(https?:)?\/\//.test(text) || /^data:image\//.test(text)) out.push(absUrl(text));
		        return;
		      }
		      if (Array.isArray(value)) {
		        value.forEach(item => collectMediaValues(item, out));
		        return;
		      }
		      if (typeof value === 'object') {
		        ['url', 'uri', 'src', 'cover', 'originCover', 'dynamicCover', 'playAddr', 'downloadAddr'].forEach(key => collectMediaValues(value[key], out));
		        if (value.urlList) collectMediaValues(value.urlList, out);
		      }
		    };
		    const structuredMedia = (item) => {
		      const urls = [];
		      collectMediaValues(item && item.video, urls);
		      collectMediaValues(item && item.imagePost, urls);
		      collectMediaValues(item && item.cover, urls);
		      const seen = new Set();
		      return urls
		        .filter(url => url && !/^data:image\/gif/i.test(url))
		        .filter(url => {
		          const key = url.split('#')[0];
		          if (seen.has(key)) return false;
		          seen.add(key);
		          return true;
		        })
		        .slice(0, 6)
		        .map(url => ({
		          type: /\.(mp4|m3u8)(\?|$)/i.test(url) || /playAddr|video/i.test(url) ? 'video' : 'image',
		          url,
		          alt: clean(item && (item.desc || item.description || item.title) || ''),
		        }));
		    };
		    const normalizeStructuredItem = (value) => {
		      if (!value || typeof value !== 'object') return null;
		      const item = value.itemStruct && typeof value.itemStruct === 'object' ? value.itemStruct : value;
			      const stats = item.stats || item.statsV2 || item.statistics || item.statsInfo || item.statisticsInfo || {};
			      const author = item.author || item.authorInfo || item.user || {};
			      const authorStats = item.authorStats || item.authorStatsV2 || author.stats || author.statsV2 || {};
			      const video = item.video || item.videoInfo || item.videoData || {};
		      const id = videoIdValue(
		        item.id,
		        item.itemId,
		        item.videoId,
		        item.awemeId,
		        item.aweme_id,
			        item.groupId,
			        item.item_id,
			        item.video_id,
			        item.videoID,
			        item.aweme_id,
			        item.awemeId,
			        item.url,
		        item.shareUrl,
		        item.share_url,
		        video.id
		      );
			      const rawDesc = firstString(item.desc, item.description, item.title, item.shareTitle, item.shareDesc, item.caption, item.text);
			      if (isInternalTikTokStateText(rawDesc)) return null;
			      const title = titleFromSources(rawDesc);
			      const authorUnique = firstString(author.uniqueId, author.unique_id, author.username, author.id, author.secUid, author.sec_uid, item.authorUniqueId, item.author_unique_id, item.authorId, item.author_id);
		      const authorName = firstString(author.nickname, author.nickName, author.name, authorUnique);
		      const hasSignal = Boolean(
		        value.itemStruct ||
		        item.video ||
		        item.stats ||
		        item.statsV2 ||
		        item.statistics ||
			        item.author ||
			        item.authorInfo ||
			        item.itemId ||
			        item.groupId ||
			        item.videoId ||
			        item.video_id ||
			        item.videoID ||
			        item.awemeId ||
			        item.aweme_id
			      );
		      if (!id) return null;
		      if ((!title && !rawDesc) || !hasSignal) return null;
			      const mediaItems = structuredMedia(item);
			      const authorPath = authorUnique ? ('/@' + String(authorUnique).replace(/^@/, '')) : '';
			      const sourceUrl = firstString(item.url, item.shareUrl, item.share_url, item.canonicalUrl, item.canonical_url);
			      const sourceVideoUrl = isVideoHref(sourceUrl) ? absUrl(sourceUrl) : '';
			      const url = sourceVideoUrl || (authorPath ? absUrl(authorPath + '/video/' + id) : '');
		      return {
		        platform,
		        rank: 0,
		        identity_key: 'tiktok-video:' + (authorUnique || authorName || 'home-feed') + ':' + id,
		        title: title || firstString(authorName, authorUnique, 'TikTok video'),
			        url,
		        community: 'TikTok',
		        author: authorName ? (String(authorName).startsWith('@') ? authorName : authorName) : (authorUnique ? '@' + String(authorUnique).replace(/^@/, '') : ''),
		        author_url: authorPath ? absUrl(authorPath) : '',
			        author_followers: firstStructuredNum(author.followerCount, author.follower_count, author.followers, author.followersCount, author.followers_count, author.fans, author.fansCount, author.fans_count, authorStats.followerCount, authorStats.follower_count, authorStats.followers, authorStats.followersCount, authorStats.followers_count, authorStats.fans, authorStats.fansCount, authorStats.fans_count),
			        author_badge: author.verified ? 'Verified account' : '',
			        author_certification: author.verified ? 'Verified account' : '',
			        author_badge_kinds: author.verified ? ['official'] : [],
			        score: firstStructuredNum(stats.diggCount, stats.digg_count, stats.likeCount, stats.like_count, stats.likes, stats.like, item.diggCount, item.likeCount),
			        comments: firstStructuredNum(stats.commentCount, stats.comment_count, stats.comments, stats.comment, item.commentCount),
			        shares: firstStructuredNum(stats.shareCount, stats.share_count, stats.shares, stats.share, item.shareCount),
			        reads: firstStructuredNum(stats.playCount, stats.play_count, stats.viewCount, stats.view_count, stats.views, stats.plays, item.playCount, item.viewCount),
		        content_type: 'video',
		        created_at: firstString(item.createTime, item.create_time),
		        snippet: (title || rawDesc).slice(0, 420),
		        source_text: (title || rawDesc).slice(0, 5000),
		        raw_text: (title || rawDesc).slice(0, 5000),
		        post_tags: ((title || rawDesc).match(/#[^\s#.,!?，。！？:：;；]{2,40}/g) || []).map(tag => tag.replace(/^#/, '')).slice(0, 8),
		        media_items: mediaItems,
		      };
		    };
		    const collectStructuredCandidates = () => {
		      const roots = [];
		      const pushRoot = (value) => {
		        if (value && typeof value === 'object' && !roots.includes(value)) roots.push(value);
		      };
		      [
		        window.SIGI_STATE,
		        window.__SIGI_STATE__,
		        window.__UNIVERSAL_DATA_FOR_REHYDRATION__,
		        window.__DEFAULT_SCOPE__,
		        window.__INIT_PROPS__,
		        window.__NEXT_DATA__
		      ].forEach(pushRoot);
		      Array.from(document.querySelectorAll('script')).forEach(script => {
		        const text = (script && script.textContent || '').trim();
		        if (!text || text.length < 20) return;
		        const scriptId = script.id || '';
		        if (/SIGI_STATE|UNIVERSAL_DATA|NEXT_DATA|REHYDRATION|INIT_PROPS/i.test(scriptId) || /^[{\[]/.test(text)) {
		          try { pushRoot(JSON.parse(text)); } catch (_) {}
		        }
		      });
		      const out = [];
		      const seenObjects = new Set();
		      const seenItems = new Set();
		      const addItem = (item) => {
		        if (!item) return;
		        const key = item.identity_key || item.url || item.title;
		        if (!key || seenItems.has(key)) return;
		        seenItems.add(key);
		        item.rank = out.length + 1;
		        out.push(item);
		      };
		      const visit = (node, depth) => {
			        if (!node || depth > 12 || out.length >= Math.max(limit * 8, 48)) return;
		        if (typeof node !== 'object') return;
		        if (seenObjects.has(node)) return;
		        seenObjects.add(node);
		        if (Array.isArray(node)) {
		          node.forEach(item => visit(item, depth + 1));
		          return;
		        }
		        if (node.ItemModule && typeof node.ItemModule === 'object') {
		          Object.keys(node.ItemModule).forEach(key => addItem(normalizeStructuredItem(node.ItemModule[key])));
		        }
		        if (node.itemModule && typeof node.itemModule === 'object') {
		          Object.keys(node.itemModule).forEach(key => addItem(normalizeStructuredItem(node.itemModule[key])));
		        }
		        addItem(normalizeStructuredItem(node));
		        Object.keys(node).slice(0, 80).forEach(key => {
			          if (out.length >= Math.max(limit * 8, 48)) return;
		          const child = node[key];
		          if (child && typeof child === 'object') visit(child, depth + 1);
		        });
		      };
			      roots.forEach(root => visit(root, 0));
			      return out
			        .sort((a, b) => (isVideoHref(b && b.url || '') ? 1 : 0) - (isVideoHref(a && a.url || '') ? 1 : 0))
			        .slice(0, Math.max(limit * 4, 24));
			    };
			    const structuredCandidates = collectStructuredCandidates();
			    const comparableText = (value) => cleanDescription(value).toLowerCase().replace(/\s+/g, ' ').slice(0, 220);
			    const comparableAuthor = (value) => clean(value).replace(/^@/, '').toLowerCase();
			    const comparableMedia = (value) => {
			      const text = String(value || '');
			      if (!text) return '';
			      try {
			        const u = new URL(text, location.href);
			        return (u.hostname + u.pathname).replace(/\/+$/, '').toLowerCase();
			      } catch (_) {
			        return text.split('?')[0].split('#')[0].toLowerCase();
			      }
			    };
			    const matchStructuredCandidate = ({title, allText, authorText, mediaItems, mediaUrl, strict}) => {
			      const visibleText = comparableText(title || allText);
			      const visibleAuthor = comparableAuthor(authorText);
			      const visibleMedia = (mediaItems || [])
			        .map(item => comparableMedia(item && (item.url || item.poster || item.frame_data_url)))
			        .concat(comparableMedia(mediaUrl))
			        .filter(Boolean);
			      let best = null;
			      let bestScore = 0;
			      structuredCandidates.forEach(item => {
			        if (!item || !isVideoHref(item.url || '')) return;
			        let score = 0;
			        const itemText = comparableText(item.title || item.source_text || item.snippet || item.raw_text);
			        const itemAuthor = comparableAuthor(item.author || '');
			        const itemMedia = (Array.isArray(item.media_items) ? item.media_items : [])
			          .map(media => comparableMedia(media && (media.url || media.poster || media.frame_data_url)))
			          .filter(Boolean);
			        if (visibleText && itemText) {
			          if (itemText.includes(visibleText) || visibleText.includes(itemText)) score += 7;
			          else if (visibleText.slice(0, 48) && itemText.includes(visibleText.slice(0, 48))) score += 5;
			        }
			        if (visibleAuthor && itemAuthor && (visibleAuthor === itemAuthor || visibleAuthor.includes(itemAuthor) || itemAuthor.includes(visibleAuthor))) score += 4;
			        if (visibleMedia.length && itemMedia.some(source => visibleMedia.some(target => source.includes(target) || target.includes(source)))) score += 4;
			        if (score > bestScore) {
			          best = item;
			          bestScore = score;
			        }
			      });
			      if (best && bestScore >= (strict ? 8 : 6)) return best;
			      if (!strict && structuredCandidates.length === 1 && (visibleText || visibleAuthor || visibleMedia.length) && isVideoHref(structuredCandidates[0].url || '')) {
			        return structuredCandidates[0];
			      }
			      return null;
			    };
			    const containerFor = (anchor) => {
		      let cur = anchor;
		      for (let depth = 0; cur && depth < 8; depth += 1, cur = cur.parentElement) {
		        const text = clean(cur.innerText || cur.textContent);
		        const rect = cur.getBoundingClientRect();
		        const hasVideo = !!cur.querySelector('video, [data-e2e*="video"], img');
		        if (rect.width >= 180 && rect.height >= 120 && (hasVideo || text.length >= 8)) return cur;
		      }
		      return anchor.parentElement || anchor;
		    };
		    const onSearchPage = /^\/search/.test(location.pathname);
		    const videoLinkCount = (el) => new Set(Array.from(el.querySelectorAll('a[href]')).map(a => a.getAttribute('href') || '').filter(h => /\/video\/\d+/.test(h)).map(h => (h.match(/\/video\/(\d+)/) || [])[1])).size;
		    const searchCardFor = (anchor) => {
		      let cur = anchor;
		      let best = anchor;
		      for (let depth = 0; cur && depth < 10; depth += 1, cur = cur.parentElement) {
		        if (videoLinkCount(cur) === 1) best = cur; else if (videoLinkCount(cur) > 1) break;
		      }
		      return best;
		    };
		    const searchCardViews = (el) => parseNum(firstText(el, ['[data-e2e="video-views"]', '[class*="VideoCount"]']));
		    // 搜索结果卡片没有 video 元素，封面是 img。两个坑：
		    // 1) 封面 alt 是整段文案，后端会当成"纯文字图"过滤掉，这里清空 alt；
		    // 2) 懒加载的封面可能还没撑开尺寸，mediaFromRoot 的 40px 门槛会把它们丢掉，所以按 src 判断、只排除头像。
		    const searchCardMedia = (el) => {
		      const items = [];
		      Array.from(el.querySelectorAll('img')).forEach(img => {
		        const src = img.currentSrc || img.src || img.getAttribute('src') || '';
		        if (!src || /^data:/i.test(src) || /\/avt-|cropcenter:100:100/.test(src)) return;
		        const rect = img.getBoundingClientRect();
		        items.push({type: 'image', url: absUrl(src), alt: '', width: Math.round(rect.width), height: Math.round(rect.height)});
		      });
		      Array.from(el.querySelectorAll('video')).forEach(video => {
		        const poster = video.poster || '';
		        if (!poster) return;
		        items.push({type: 'video', url: absUrl(poster), poster: absUrl(poster), frame_data_url: '', alt: '', width: 0, height: 0});
		      });
		      return items.slice(0, 3);
		    };
		    const searchCardDesc = (el) => {
		      const desc = clean(firstText(el, ['[data-e2e="new-desc-span"]', '[data-e2e="search-card-desc"]']));
		      const tags = [];
		      Array.from(el.querySelectorAll('[data-e2e="search-card-video-caption"] strong, [data-e2e="search-card-video-caption"] a')).forEach(node => {
		        const text = clean(node.textContent || '');
		        if (/^#\S+/.test(text) && tags.indexOf(text) < 0) tags.push(text);
		      });
		      return clean([desc, tags.join(' ')].filter(Boolean).join(' '));
		    };
		    const candidates = [];
		    Array.from(document.querySelectorAll('a[href]')).forEach(anchor => {
		      if (candidates.length >= limit) return;
		      const href = anchor.href || anchor.getAttribute('href') || '';
		      if (!isVideoHref(href)) return;
		      const url = absUrl(href);
		      const container = onSearchPage ? searchCardFor(anchor) : containerFor(anchor);
		      const allText = cleanDescription(container.innerText || container.textContent || anchor.innerText || anchor.textContent);
		      const searchDesc = onSearchPage ? searchCardDesc(container) : '';
		      const desc = searchDesc || meaningfulText(
		        firstText(container, [
		          '[data-e2e="video-desc"]',
		          '[data-e2e="browse-video-desc"]',
		          '[data-e2e*="video-desc"]',
		          '[class*="DivVideoDesc"]',
		          '[class*="video-desc"]',
		          'h1',
		          'h2',
		          'p'
		        ]) || anchor.getAttribute('title') || anchor.getAttribute('aria-label') || allText
		      );
		      const scriptHints = onSearchPage ? [] : scriptDescriptionHints();
		      const title = onSearchPage ? (titleFromSources(desc) || titleFromSources(allText)) : titleFromSources(
		        desc,
		        allText,
		        meta('og:description', 'description', 'twitter:description'),
		        meta('og:title', 'twitter:title'),
		        document.title,
		        scriptHints[0]
		      );
		      const authorFromUrl = (() => {
		        try {
		          const m = new URL(url).pathname.match(/\/@([^/]+)/);
		          return m ? '@' + decodeURIComponent(m[1]) : '';
		        } catch (_) {
		          const m = String(url).match(/\/@([^/]+)/);
		          return m ? '@' + decodeURIComponent(m[1]) : '';
		        }
		      })();
		      const authorText = meaningfulText(firstText(container, [
		        '[data-e2e="search-card-user-unique-id"]',
		        '[data-e2e="browse-username"]',
		        '[data-e2e="video-author-uniqueid"]',
		        '[data-e2e="user-title"]',
		        'a[href^="/@"]',
		        'a[href*="tiktok.com/@"]'
		      ]));
		      const authorUrl = firstHref(container, ['a[href^="/@"]', 'a[href*="tiktok.com/@"]']) || (authorFromUrl ? absUrl('/' + authorFromUrl) : '');
		      const metrics = onSearchPage ? {score: null, comments: null, shares: null, reads: searchCardViews(container)} : tiktokMetrics(tiktokMetricRoot(container), allText);
		      candidates.push({
		        platform,
		        rank: candidates.length + 1,
		        identity_key: videoIdFromUrl(url) || identityFor([title, authorText || authorFromUrl, url]),
		        title: title || authorFromUrl || 'TikTok video',
		        url,
		        community: 'TikTok',
		        author: authorText || authorFromUrl,
		        author_url: authorUrl,
		        score: metrics.score,
		        comments: metrics.comments,
		        shares: metrics.shares,
		        reads: metrics.reads,
		        content_type: 'video',
		        created_at: firstText(container, ['[class*="DivTimeTag"]', 'time', '[datetime]', '[class*="time"]']),
		        snippet: (searchDesc || allText || title).slice(0, 420),
		        source_text: (searchDesc || allText || title).slice(0, 5000),
		        raw_text: clean(container.innerText || container.textContent || '').slice(0, 5000),
			        media_items: onSearchPage ? searchCardMedia(container) : mediaFromRoot(container),
			      });
			    });
			    const addVisibleVideoCandidates = () => {
			      const seenKeys = new Set(candidates.map(item => item && (item.identity_key || item.url || item.title)).filter(Boolean));
			      Array.from(document.querySelectorAll('video')).filter(visible).slice(0, 3).forEach((video) => {
			        let container = tiktokMetricRoot(video);
			        const rawText = clean(container.innerText || container.textContent || '');
			        const allText = cleanDescription(rawText);
		        const desc = meaningfulText(firstText(container, [
		          '[data-e2e="video-desc"]',
		          '[data-e2e="browse-video-desc"]',
		          '[data-e2e*="video-desc"]',
			          '[class*="DivVideoDesc"]',
			          '[class*="video-desc"]',
			          'h1',
			          'h2',
		          'p'
		        ]) || allText);
		        const mediaItems = mediaFromRoot(container);
			        const mediaUrl = (mediaItems[0] && (mediaItems[0].url || mediaItems[0].poster || mediaItems[0].frame_data_url)) || video.currentSrc || video.src || video.poster || '';
			        const videoHref = firstHref(container, ['a[href*="/video/"]', 'a[href^="/@"][href*="/video/"]', 'a[href*="tiktok.com/@"][href*="/video/"]']);
		        const scriptHints = scriptDescriptionHints();
		        const title = titleFromSources(
		          desc,
		          allText,
		          video.getAttribute('aria-label'),
		          video.getAttribute('title'),
		          meta('og:description', 'description', 'twitter:description'),
		          meta('og:title', 'twitter:title'),
		          document.title,
		          scriptHints[0]
		        );
		        if (!title && !allText) return;
		        const authorFromHref = (() => {
		          try {
		            const m = String(videoHref || '').match(/\/@([^/?#]+)\/video\/\d+/);
		            return m ? '@' + decodeURIComponent(m[1]) : '';
		          } catch (_) { return ''; }
		        })();
		        const authorText = meaningfulText(firstText(container, [
			          '[data-e2e="browse-username"]',
			          '[data-e2e="video-author-uniqueid"]',
			          '[data-e2e="user-title"]',
			          'a[href^="/@"]',
			          'a[href*="tiktok.com/@"]'
			        ]) || authorFromHref);
			        const authorUrl = firstHref(container, ['a[href^="/@"]', 'a[href*="tiktok.com/@"]']) || (authorFromHref ? absUrl('/' + authorFromHref) : '');
				        const metrics = tiktokMetrics(container, rawText);
				        const titleForIdentity = title || allText || mediaUrl;
				        const matchedStructured = matchStructuredCandidate({title, allText, authorText, mediaItems, mediaUrl, strict: true});
				        const url = videoHref ? absUrl(videoHref) : ((matchedStructured && matchedStructured.url) || '');
				        const identityKey = videoIdFromUrl(url || videoHref || '') || (matchedStructured && matchedStructured.identity_key) || identityFor([titleForIdentity, authorText, videoHref, mediaUrl, Math.round(window.scrollY || document.documentElement.scrollTop || 0)]);
				        const safeUrl = isVideoHref(url) ? url : '';
				        if (seenKeys.has(identityKey) || (safeUrl && seenKeys.has(safeUrl))) return;
				        seenKeys.add(identityKey);
				        if (safeUrl) seenKeys.add(safeUrl);
			        candidates.push({
			          platform,
			          rank: candidates.length + 1,
			          identity_key: identityKey,
				          title: (title || (matchedStructured && matchedStructured.title) || 'TikTok video').slice(0, 180),
				          url: safeUrl,
				          candidate_url: safeUrl ? '' : (url || videoHref || ''),
				          community: 'TikTok',
				          author: authorText || (matchedStructured && matchedStructured.author) || '',
				          author_url: authorUrl || (matchedStructured && matchedStructured.author_url) || '',
				          author_followers: matchedStructured && matchedStructured.author_followers,
				          score: metrics.score ?? (matchedStructured && matchedStructured.score),
				          comments: metrics.comments ?? (matchedStructured && matchedStructured.comments),
				          shares: metrics.shares ?? (matchedStructured && matchedStructured.shares),
				          reads: metrics.reads ?? (matchedStructured && matchedStructured.reads),
			          content_type: 'video',
			          created_at: firstText(container, ['time', '[datetime]', '[class*="time"]']),
		          snippet: (allText || title).slice(0, 420),
		          source_text: (allText || title).slice(0, 5000),
			          raw_text: rawText.slice(0, 5000),
			          media_items: mediaItems,
				        });
				      });
			    };
				    addVisibleVideoCandidates();
					    structuredCandidates.forEach(item => {
				      if (candidates.length >= limit * 4) return;
				      if (!item) return;
				      const normalized = {...item};
				      const validStructuredUrl = isVideoHref(normalized.url || '');
				      const validStructuredText = Boolean(comparableText(normalized.title || normalized.source_text || normalized.snippet || normalized.raw_text));
				      if (isInternalTikTokStateText(normalized.title) || isInternalTikTokStateText(normalized.source_text) || isInternalTikTokStateText(normalized.snippet) || isInternalTikTokStateText(normalized.raw_text)) return;
					      if (normalized.url && !(validStructuredUrl && validStructuredText)) {
					        normalized.candidate_url = normalized.url;
					        normalized.url = '';
					      }
			      const key = item.identity_key || item.url || item.title || '';
			      const url = item.url || '';
			      const already = candidates.some(existing => {
			        if (!existing) return false;
				        return (
				          (key && (existing.identity_key === key || existing.url === key)) ||
				          (url && existing.url === url) ||
				          (url && existing.candidate_url === url) ||
				          (item.identity_key && existing.identity_key === item.identity_key)
				        );
			      });
				      if (!already) candidates.push(normalized);
				    });
					    return uniq(candidates.filter(item => {
					      if (!item) return false;
					      if (isInternalTikTokStateText(item.title) || isInternalTikTokStateText(item.source_text) || isInternalTikTokStateText(item.snippet) || isInternalTikTokStateText(item.raw_text)) return false;
						      const hasRealText = Boolean(comparableText(item.title || item.source_text || item.snippet || item.raw_text));
					      const hasMetric = item.score != null || item.comments != null || item.shares != null || item.reads != null;
					      const hasAuthor = !!(item.author || item.author_url);
					      const hasMedia = Array.isArray(item.media_items) && item.media_items.some(media => media && (media.url || media.poster || media.frame_data_url));
					      const hasRealVideoUrl = item.url && /\/@[^/]+\/video\/\d+/.test(item.url || '');
				      return hasRealVideoUrl && (hasRealText || hasMetric || hasAuthor || hasMedia);
				    })).slice(0, limit);
			  };
		  const xiaohongshu = () => {
		    const isNoteHref = (href) => {
		      const url = absUrl(href);
		      if (!url) return false;
		      try {
		        const u = new URL(url, location.href);
		        return /(^|\.)xiaohongshu\.com$/.test(u.hostname) && /\/(explore|discovery\/item|search_result)\/[A-Za-z0-9]+/.test(u.pathname);
		      } catch (_) {
		        return /xiaohongshu\.com\/(explore|discovery\/item|search_result)\//.test(url);
		      }
		    };
		    const meaningful = (text) => {
		      const value = clean(text);
		      if (!value || value.length < 2) return '';
		      if (/^(首页|发现|发布|消息|我|登录|注册|搜索|展开|收起|赞|评论|分享|收藏|更多|小红书)$/i.test(value)) return '';
		      return value;
		    };
		    const noteId = (url) => {
		      const m = String(url || '').match(/\/(?:explore|discovery\/item|search_result)\/([A-Za-z0-9]+)/);
		      return m ? m[1] : '';
		    };
		    const containerFor = (anchor) => {
		      let cur = anchor;
		      for (let depth = 0; cur && depth < 8; depth += 1, cur = cur.parentElement) {
		        const rect = cur.getBoundingClientRect ? cur.getBoundingClientRect() : {width:0,height:0};
		        const text = clean(cur.innerText || cur.textContent);
		        const hasImage = !!cur.querySelector && !!cur.querySelector('img, video');
		        if (rect.width >= 120 && rect.height >= 90 && (hasImage || text.length >= 8)) return cur;
		      }
		      return anchor.parentElement || anchor;
		    };
		    // 笔记详情必须有 xsec_token，卡片上的封面链接常常没带，这里按 noteId 补齐
		    const tokenHref = {};
		    Array.from(document.querySelectorAll('a[href*="xsec_token="]')).forEach(anchor => {
		      const href = absUrl(anchor.href || anchor.getAttribute('href') || '');
		      const m = String(href).match(/\/(?:explore|discovery\/item|search_result)\/([A-Za-z0-9]+)/);
		      if (m && !tokenHref[m[1]]) tokenHref[m[1]] = href;
		    });
		    const candidates = [];
		    Array.from(document.querySelectorAll('a[href]')).forEach(anchor => {
		      const href = anchor.href || anchor.getAttribute('href') || '';
		      if (!isNoteHref(href)) return;
		      let url = absUrl(href);
		      const noteKey = noteId(url);
		      if (noteKey && tokenHref[noteKey] && !/[?&]xsec_token=/.test(url)) url = tokenHref[noteKey];
		      const root = containerFor(anchor);
		      const allText = clean(root.innerText || root.textContent || anchor.innerText || anchor.textContent);
		      const title = meaningful(
		        firstText(root, ['[class*="title" i]', '[class*="name" i]', '[class*="desc" i]', 'h1', 'h2', 'h3', 'p']) ||
		        anchor.getAttribute('title') ||
		        anchor.getAttribute('aria-label') ||
		        anchor.innerText ||
		        allText.split(/\n+/)[0]
		      );
		      if (!title && allText.length < 8) return;
			      const authorRaw = meaningful(firstText(root, ['[class*="author" i]', '[class*="user" i]', '[class*="name" i]', 'a[href*="/user/profile/"]']));
			      const authorMetricMatch = authorRaw.match(/^(.+?)\s+([\d.,]+[kKmMwW万亿]?)$/);
			      const author = authorMetricMatch ? meaningful(authorMetricMatch[1]) : authorRaw;
			      const authorMetric = authorMetricMatch ? parseNum(authorMetricMatch[2]) : null;
			      const authorUrl = firstHref(root, ['a[href*="/user/profile/"]', 'a[href*="/user/"]']);
			      let score = authorMetric ?? metricFromText(allText, [
			        /([\d.,]+[kKmMwW万亿]?)\s*(?:赞|点赞|喜欢|收藏)/i,
			        /(?:赞|点赞|喜欢|收藏)\s*([\d.,]+[kKmMwW万亿]?)/i,
			      ]);
			      if (score === null) {
			        // 搜索结果卡片的点赞数是纯数字（图标代替了「赞」字），从 like 节点或卡片末尾数字兜底
			        const likeEl = root.querySelector('[class*="like" i], [class*="praise" i], [class*="count" i]');
			        const likeNum = likeEl ? parseNum(textOf(likeEl)) : null;
			        if (likeNum !== null) {
			          score = likeNum;
			        } else {
			          const tail = clean(allText).match(/(\d[\d.,]*\s*[kKmMwW万亿]?)\s*$/);
			          if (tail) score = parseNum(tail[1]);
			        }
			      }
		      const comments = metricFromText(allText, [
		        /([\d.,]+[kKmMwW万亿]?)\s*(?:评论|回复)/i,
		        /(?:评论|回复)\s*([\d.,]+[kKmMwW万亿]?)/i,
		      ]);
		      const tags = (allText.match(/#[^\s#，。,.!?！？:：;；]{2,40}/g) || []).map(tag => tag.replace(/^#/, '')).slice(0, 8);
		      candidates.push({
		        platform,
		        rank: candidates.length + 1,
		        identity_key: 'xiaohongshu-note:' + (noteId(url) || url),
		        title: (title || allText.slice(0, 80)).slice(0, 180),
		        url,
		        community: '小红书',
		        author,
		        author_url: authorUrl,
		        score,
		        comments,
		        content_type: root.querySelector('video') ? 'video' : 'image_text',
		        created_at: firstText(root, ['time', '[datetime]', '[class*="time" i]', '[class*="date" i]']),
		        snippet: allText.slice(0, 420),
		        source_text: allText.slice(0, 5000),
		        raw_text: allText.slice(0, 5000),
		        post_tags: tags,
		        media_items: mediaFromRoot(root),
		      });
		    });
		    return uniq(candidates.filter(item => item.title || item.snippet || item.media_items.length)).slice(0, limit);
		  };
		  const weixinArticle = () => {
		    const isArticleHref = (href) => {
		      const url = absUrl(href);
		      if (!url) return false;
		      try {
		        const u = new URL(url, location.href);
		        if (/(^|\.)mp\.weixin\.qq\.com$/.test(u.hostname) && /\/s/.test(u.pathname)) return true;
		        if (/(^|\.)weixin\.sogou\.com$/.test(u.hostname) && /(\/link|\/websearch\/art\.jsp|\/weixin)/.test(u.pathname)) return true;
		        return false;
		      } catch (_) {
		        return /mp\.weixin\.qq\.com\/s|weixin\.sogou\.com\/(link|websearch\/art\.jsp|weixin)/.test(url);
		      }
		    };
		    const meaningful = (text) => {
		      const value = clean(text);
		      if (!value || value.length < 2) return '';
		      if (/^(微信|微信公众平台|搜狗搜索|搜索|登录|注册|更多|阅读原文)$/i.test(value)) return '';
		      return value;
		    };
		    const extractSogouMeta = (root, allText) => {
		      const lines = clean(allText).split(/\s*\n+\s*|\s{2,}/).map(meaningful).filter(Boolean);
		      const timeLine = lines.find(line => /\d+\s*(?:秒|分钟|小时|天)前|\d{4}[-/年]\d{1,2}|\d{1,2}[-/月]\d{1,2}/.test(line)) || '';
		      const account = meaningful(
		        firstText(root, ['.s-p', '.account', '.source', '[class*="account" i]', '[class*="source" i]', '[class*="author" i]', '[class*="name" i]'])
		      );
		      if (account) {
		        return { author: account, createdAt: timeLine };
		      }
		      if (timeLine) {
		        const withoutTime = timeLine.replace(/\d+\s*(?:秒|分钟|小时|天)前.*$/, '').replace(/\d{4}[-/年]\d{1,2}.*$/, '').trim();
		        if (withoutTime) return { author: meaningful(withoutTime), createdAt: timeLine.replace(withoutTime, '').trim() };
		      }
		      const titleCandidate = lines[0] || '';
		      const tail = lines.slice(1).reverse().find(line => (
		        line !== titleCandidate &&
		        !line.includes('...') &&
		        line.length <= 40 &&
		        !/[。！？!?]/.test(line)
		      )) || '';
		      return { author: meaningful(tail), createdAt: timeLine };
		    };
		    const candidates = [];
		    const resultRoots = Array.from(document.querySelectorAll('.news-box, .txt-box, li, article, section, .results > *, .vrwrap, .wx-rb'))
		      .filter(visible);
		    const anchors = resultRoots.length
		      ? resultRoots.flatMap(root => Array.from(root.querySelectorAll('a[href]')))
		      : Array.from(document.querySelectorAll('a[href]'));
		    anchors.forEach(anchor => {
		      const href = anchor.href || anchor.getAttribute('href') || '';
		      if (!isArticleHref(href)) return;
		      const url = absUrl(href);
		      let root = anchor.closest('.news-box, .txt-box, li, article, section, .weui_msg_card, .appmsg_card, .vrwrap, .wx-rb') || anchor.parentElement || anchor;
		      const allText = clean(root.innerText || root.textContent || anchor.innerText || anchor.textContent);
		      const title = meaningful(firstText(root, ['h1', 'h2', 'h3', '[class*="title" i]', 'a[href]']) || anchor.innerText || anchor.getAttribute('title') || allText.split(/\n+/)[0]);
		      if (!title && allText.length < 10) return;
		      const metaInfo = extractSogouMeta(root, allText);
		      const author = metaInfo.author;
		      const reads = metricFromText(allText, [
		        /([\d.,]+[kKmMwW万亿]?)\s*(?:阅读|浏览)/i,
		        /(?:阅读|浏览)\s*([\d.,]+[kKmMwW万亿]?)/i,
		      ]);
		      const score = metricFromText(allText, [
		        /([\d.,]+[kKmMwW万亿]?)\s*(?:赞|点赞|在看|喜欢)/i,
		        /(?:赞|点赞|在看|喜欢)\s*([\d.,]+[kKmMwW万亿]?)/i,
		      ]);
		      candidates.push({
		        platform,
		        rank: candidates.length + 1,
		        identity_key: 'weixin-article:' + url.split('#')[0],
		        title: (title || allText.slice(0, 80)).slice(0, 180),
		        url,
		        community: '微信公众号',
		        author,
		        author_domain: '公众号',
		        score,
		        comments: null,
		        reads,
		        content_type: 'article',
		        created_at: metaInfo.createdAt || firstText(root, ['time', '[datetime]', '[class*="time" i]', '[class*="date" i]']),
		        snippet: allText.slice(0, 420),
		        source_text: allText.slice(0, 5000),
		        raw_text: allText.slice(0, 5000),
		        media_items: mediaFromRoot(root),
		      });
		    });
		    if (!candidates.length && /mp\.weixin\.qq\.com\/s/.test(location.href)) {
		      const meta = (name) => clean((document.querySelector(`meta[property="${name}"], meta[name="${name}"]`) || {}).content);
		      const title = firstText(document, ['#activity-name', 'h1', '.rich_media_title']) || meta('og:title') || document.title;
		      const author = firstText(document, ['#js_name', '.rich_media_meta_text', '.account_nickname']) || meta('author');
		      const body = firstText(document, ['#js_content', '.rich_media_content', 'article']) || clean(document.body && document.body.innerText);
		      candidates.push({
		        platform,
		        rank: 1,
		        identity_key: 'weixin-article:' + location.href.split('#')[0],
		        title: clean(title).slice(0, 180),
		        url: location.href,
		        community: '微信公众号',
		        author: clean(author),
		        author_domain: '公众号',
		        score: null,
		        comments: null,
		        reads: null,
		        content_type: 'article',
		        created_at: firstText(document, ['#publish_time', '#js_publish_time', 'time', '[datetime]']),
		        snippet: clean(body).slice(0, 420),
		        source_text: clean(body).slice(0, 5000),
		        raw_text: clean(body).slice(0, 5000),
		        media_items: mediaFromRoot(document.body || document),
		      });
		    }
		    return uniq(candidates.filter(item => item.title || item.snippet)).slice(0, limit);
		  };
		  const weixinVideo = () => {
		    const candidates = [];
		    const nodes = Array.from(document.querySelectorAll('article, [role="article"], [class*="feed" i], [class*="card" i], [class*="video" i], section, li'))
		      .filter(visible)
		      .filter(el => {
		        const text = clean(el.innerText || el.textContent);
		        return text.length >= 6 || !!el.querySelector('video,img');
		      })
		      .slice(0, limit * 6);
		    nodes.forEach((root) => {
		      const allText = clean(root.innerText || root.textContent);
		      const media = mediaFromRoot(root);
		      if (!allText && !media.length) return;
		      const title = firstText(root, ['[class*="title" i]', '[class*="desc" i]', '[class*="content" i]', 'h1', 'h2', 'h3', 'p']) || allText.split(/\n+/)[0] || '视频号内容';
		      const url = firstHref(root, ['a[href]']) || location.href + '#wxvideo-' + candidates.length;
		      const author = firstText(root, ['[class*="author" i]', '[class*="nickname" i]', '[class*="name" i]']);
		      const score = metricFromText(allText, [
		        /([\d.,]+[kKmMwW万亿]?)\s*(?:赞|点赞|喜欢)/i,
		        /(?:赞|点赞|喜欢)\s*([\d.,]+[kKmMwW万亿]?)/i,
		      ]);
		      const comments = metricFromText(allText, [
		        /([\d.,]+[kKmMwW万亿]?)\s*(?:评论|回复)/i,
		        /(?:评论|回复)\s*([\d.,]+[kKmMwW万亿]?)/i,
		      ]);
		      candidates.push({
		        platform,
		        rank: candidates.length + 1,
		        identity_key: 'weixin-video:' + clean(url).split('#')[0] + ':' + clean(title).slice(0, 80),
		        title: clean(title).slice(0, 180),
		        url,
		        community: '微信视频号',
		        author: clean(author),
		        score,
		        comments,
		        content_type: media.some(item => item.type === 'video') ? 'video' : 'image_text',
		        created_at: firstText(root, ['time', '[datetime]', '[class*="time" i]', '[class*="date" i]']),
		        snippet: allText.slice(0, 420),
		        source_text: allText.slice(0, 5000),
		        raw_text: allText.slice(0, 5000),
		        media_items: media,
		      });
		    });
		    return uniq(candidates.filter(item => item.title || item.snippet || item.media_items.length)).slice(0, limit);
		  };
		  const instagram = () => {
		      const seen = new Set();
		      const candidates = [];
		      // 只认真正的帖子 permalink：/p/<code>/ 与 /reel[s]/<code>/。
		      // code 限 6 位以上是为了排除 /reels/audio/<id>/ 这种同名子路径（audio 只有 5 位）。
		      const shortcodeOf = (href) => {
		        const raw = String(href || '').replace(/^https?:\/\/[^/]+/i, '');
		        const m = raw.match(/^\/(?:p|reels?)\/([A-Za-z0-9_-]{6,})(?:\/|$)/);
		        return m ? m[1] : '';
		      };
		      const addCandidate = (root, href, shortcode) => {
		        if (!root || !shortcode || seen.has(shortcode)) return;
		        seen.add(shortcode);
		        const allText = clean(root.innerText || root.textContent || '');
		        const alt = clean(Array.from(root.querySelectorAll('img')).map(img => img.alt).filter(Boolean).join(' '));
		        const authorAnchor = Array.from(root.querySelectorAll('a[href]')).find(link => {
		          const linkHref = (link.getAttribute('href') || '').replace(/^https?:\/\/[^/]+/i, '');
		          return /^\/[A-Za-z0-9._]+\/?$/.test(linkHref)
		            && !/^(p|reel|reels|explore|accounts|direct|stories|about|legal|popular|web|language|privacy|terms)$/i.test(linkHref.replace(/\//g, ''));
		        });
		        let author = clean(authorAnchor && (authorAnchor.innerText || authorAnchor.textContent));
		        if (!author && alt) {
		          const m = alt.match(/^(?:帖子由|Photo shared by|Video shared by|Reel shared by)\s*(.+?)(?:\s*(?:分享|on|·|$))/);
		          if (m) author = clean(m[1]);
		        }
		        let handle = '';
		        if (authorAnchor) {
		          try { handle = decodeURIComponent((authorAnchor.getAttribute('href') || '').split('?')[0].replace(/\//g, '')); } catch (_) { handle = ''; }
		        }
		        const metricText = clean(
		          Array.from(root.querySelectorAll('[aria-label], [title]'))
		            .map(el => clean(el.getAttribute('aria-label') || el.getAttribute('title')))
		            .join(' ')
		        ) + ' ' + allText;
		        const score = metricFromText(metricText, [
		          /([\d.,]+[kKmM万亿]?)\s*(?:次)?(?:赞|likes?)/i,
		          /(?:likes?|赞)\s*([\d.,]+[kKmM万亿]?)/i,
		        ]);
		        const comments = metricFromText(metricText, [
		          /([\d.,]+[kKmM万亿]?)\s*(?:条)?(?:评论|comments?)/i,
		          /(?:comments?|评论)\s*([\d.,]+[kKmM万亿]?)/i,
		        ]);
		        // 网格页拿不到正文，但 IG 会把文案写进 img.alt，这就是最好的标题来源
		        const titleText = (alt || allText).slice(0, 180);
		        candidates.push({
		          platform,
		          rank: candidates.length + 1,
		          identity_key: 'instagram-post:' + shortcode,
		          title: titleText,
		          url: absUrl(href),
		          community: 'Instagram',
		          author: author || handle,
		          author_url: authorAnchor ? absUrl(authorAnchor.getAttribute('href')) : '',
		          score,
		          comments,
		          content_type: (root.querySelector('video') || /^\/(?:reel|reels)\//.test(String(href || '').replace(/^https?:\/\/[^/]+/i, ''))) ? 'video' : 'image_text',
		          created_at: firstText(root, ['time', '[datetime]', '[class*="time" i]', '[class*="date" i]']),
		          snippet: (alt || allText).slice(0, 420),
		          source_text: (alt || allText).slice(0, 5000),
		          raw_text: (alt || allText).slice(0, 5000),
		          media_items: mediaFromRoot(root),
		        });
		      };
		      // 先扫首页 feed：帖子是 <article>，permalink 藏在里面一个 20x11 的「4w」时间戳链接上，
		      // 对锚点套 visible()（>24x16）会把它全部滤掉 —— 这正是「登录了却抓不到」的根因。
		      Array.from(document.querySelectorAll('article')).forEach(article => {
		        const link = Array.from(article.querySelectorAll('a[href]'))
		          .find(a => shortcodeOf(a.getAttribute('href')));
		        if (link) addCandidate(article, link.getAttribute('href'), shortcodeOf(link.getAttribute('href')));
		      });
		      // 再扫网格页（/explore/、关键词搜索、个人页）：格子本身就是 a[href="/p/xxx/"]，尺寸 263x350，
		      // 但只有滚到可视区才加载 img（懒加载），所以不要求一定带图。
		      Array.from(document.querySelectorAll('a[href*="/p/"], a[href*="/reel/"], a[href*="/reels/"]')).forEach(anchor => {
		        const href = anchor.getAttribute('href') || '';
		        const shortcode = shortcodeOf(href);
		        if (!shortcode) return;
		        let root = anchor.closest('article');
		        if (!root) {
		          if (anchor.querySelector('img, video')) {
		            root = anchor;
		          } else {
		            let cur = anchor;
		            for (let depth = 0; cur && depth < 6; depth += 1, cur = cur.parentElement) {
		              const rect = cur.getBoundingClientRect ? cur.getBoundingClientRect() : { width: 0, height: 0 };
		              if (rect.width >= 120 && rect.height >= 120) { root = cur; break; }
		            }
		            root = root || anchor.parentElement || anchor;
		          }
		        }
		        addCandidate(root, href, shortcode);
		      });
		      return uniq(candidates.filter(item => item.url)).slice(0, limit);
		    };
	  const xPosts = () => {
	    const nodes = Array.from(document.querySelectorAll('article[data-testid="tweet"]')).filter(visible).slice(0, limit * 3);
	    const metricFromGroup = (el, allText) => {
	      const groupText = clean(Array.from(el.querySelectorAll('[role="group"][aria-label]'))
	        .map(node => node.getAttribute('aria-label')).join(' '));
	      const source = (groupText + ' ' + allText).trim();
	      const pick = (patterns) => metricFromText(source, patterns);
	      return {
	        comments: pick([/([\d.,]+[kKmM万亿]?)\s*(?:replies?|回复)/i, /(?:replies?|回复)\s*([\d.,]+[kKmM万亿]?)/i]),
	        shares: pick([/([\d.,]+[kKmM万亿]?)\s*(?:reposts?|转发)/i, /(?:reposts?|转发)\s*([\d.,]+[kKmM万亿]?)/i]),
	        score: pick([/([\d.,]+[kKmM万亿]?)\s*(?:likes?|赞)/i, /(?:likes?|赞)\s*([\d.,]+[kKmM万亿]?)/i]),
	        reads: pick([/([\d.,]+[kKmM万亿]?)\s*(?:views?|浏览|观看)/i, /(?:views?|浏览|观看)\s*([\d.,]+[kKmM万亿]?)/i]),
	      };
	    };
	    return uniq(nodes.map((el, idx) => {
	      const allText = clean(el.innerText || el.textContent);
	      const timeLink = Array.from(el.querySelectorAll('a[href*="/status/"]')).find(link => link.querySelector('time')) || null;
	      const permalink = timeLink ? absUrl(timeLink.getAttribute('href')) : firstHref(el, ['a[href*="/status/"]']);
	      const statusId = (permalink.match(/\/status\/(\d+)/) || [])[1] || '';
	      const tweetText = clean(firstText(el, ['[data-testid="tweetText"]']));
	      const nameNode = el.querySelector('[data-testid="User-Name"]');
	      const nameText = clean(nameNode && (nameNode.innerText || nameNode.textContent));
	      const handleMatch = nameText.match(/@([A-Za-z0-9_]{1,20})/);
	      const displayName = clean((nameText.split(/\n+/)[0] || '').replace(/@\S+$/, ''));
	      const author = displayName || (handleMatch ? '@' + handleMatch[1] : '');
	      const metrics = metricFromGroup(el, allText);
	      return {
	        platform,
	        rank: idx + 1,
	        identity_key: 'x-tweet:' + (statusId || permalink),
	        title: (tweetText || allText).slice(0, 180),
	        url: permalink,
	        community: 'X',
	        author,
	        author_url: handleMatch ? absUrl('/' + handleMatch[1]) : '',
	        score: metrics.score,
	        comments: metrics.comments,
	        shares: metrics.shares,
	        reads: metrics.reads,
	        content_type: el.querySelector('video') ? 'video' : (el.querySelector('img[src*="pbs.twimg.com/media"]') ? 'image_text' : 'text'),
	        created_at: (el.querySelector('time') && el.querySelector('time').getAttribute('datetime')) || '',
	        snippet: tweetText.slice(0, 420),
	        source_text: (tweetText || allText).slice(0, 5000),
	        raw_text: allText.slice(0, 5000),
	        media_items: mediaFromRoot(el),
	      };
	    }).filter(item => item.title || item.snippet)).slice(0, limit);
	  };
	  const productHuntSearch = () => {
	    // 搜索结果行是无 href 的 <button>，但页面内嵌的 Apollo JSON 里带完整的 Product 节点（含 slug）
	    const blob = Array.from(document.scripts).map(node => node.textContent || '').join('\n').replace(/\\"/g, '"');
	    const re = /"__typename":"Product","id":"(\d+)","name":"((?:[^"\\]|\\.)*)","tagline":"((?:[^"\\]|\\.)*)","slug":"([A-Za-z0-9_-]+)","reviewsRating":([\d.]+),"reviewsCount":(\d+)(?:,"logoUuid":"([^"]*)")?/g;
	    const unesc = (text) => { try { return JSON.parse('"' + text + '"'); } catch (_) { return text; } };
	    const seen = new Set();
	    const out = [];
	    let m;
	    while ((m = re.exec(blob)) !== null) {
	      const slug = m[4];
	      if (seen.has(slug)) continue;
	      seen.add(slug);
	      const reviews = parseInt(m[6], 10);
	      out.push({
	        platform,
	        rank: out.length + 1,
	        identity_key: 'producthunt-product:' + slug,
	        title: clean(unesc(m[2])).slice(0, 180),
	        url: absUrl('/products/' + slug),
	        community: 'Product Hunt',
	        author: '',
	        score: null,
	        comments: Number.isFinite(reviews) ? reviews : null,
	        content_type: 'image_text',
	        created_at: '',
	        snippet: clean(unesc(m[3])).slice(0, 420),
	        source_text: clean(unesc(m[3])).slice(0, 5000),
	        raw_text: clean(unesc(m[2]) + ' ' + unesc(m[3])).slice(0, 5000),
	        media_items: m[7] ? [{ type: 'image', url: 'https://ph-files.imgix.net/' + m[7] + '?auto=compress&codec=mozjpeg&cs=strip&fit=crop&h=96&w=96', alt: clean(unesc(m[2])), width: 96, height: 96 }] : [],
	      });
	      if (out.length >= limit) break;
	    }
	    return out;
	  };
	  const productHunt = () => {
	    const seen = new Set();
	    if (/^\/search/.test(location.pathname)) {
	      const searched = productHuntSearch();
	      if (searched.length) return searched;
	    }
	    const isPromotedPix = (img) => {
	      const src = String((img && (img.currentSrc || img.src)) || '');
	      if (!src) return true;
	      if (/^data:/i.test(src)) return true;
	      if (/\/i\/[0-9a-f]{16,}$/i.test(src)) return true;
	      if (/promoted/i.test(img.alt || '')) return true;
	      return false;
	    };
	    const anchors = Array.from(document.querySelectorAll('a[href^="/products/"]')).filter(visible);
	    const candidates = [];
	    anchors.forEach(anchor => {
	      const url = absUrl(anchor.getAttribute('href') || '');
	      const slugMatch = url.match(/\/products\/([A-Za-z0-9_-]+)/);
	      const slug = slugMatch ? slugMatch[1] : '';
	      if (!slug || seen.has(slug)) return;
	      // 往上找到真正的卡片容器（首页导航里的 /products 链接没有卡片高度）
	      let root = anchor;
	      for (let depth = 0; root && depth < 10; depth += 1, root = root.parentElement) {
	        const rect = root.getBoundingClientRect ? root.getBoundingClientRect() : { width: 0, height: 0 };
	        if (rect.width >= 300 && rect.height >= 100) break;
	      }
	      root = root || anchor.parentElement || anchor;
	      const rect = root.getBoundingClientRect ? root.getBoundingClientRect() : { width: 0, height: 0 };
	      if (rect.width < 300 || rect.height < 100) return;
	      seen.add(slug);
	      const lines = String(root.innerText || '').split(/\n+/).map(clean).filter(Boolean);
	      const headLine = lines.find(line => line && !/^\d+\.$/.test(line)) || '';
	      const title = clean(headLine.replace(/^\d+\.\s*/, ''));
	      const topicish = /^(Open Source|Developer Tools|Artificial Intelligence|Productivity|Marketing|Design|Social|Software Engineering|Tech|Finance|Health|Education|Web3|No-Code|SaaS|Mobile|Hardware|Other)$/i;
	      const tagline = lines.find(line => line && line !== headLine && !/^\d+\.$/.test(line) && line !== '•' && !topicish.test(line) && !/^[\d.,kKmM]+$/.test(line)) || '';
	      const numbers = Array.from(root.querySelectorAll('button, [role="button"]'))
	        .map(el => clean(el.innerText || ''))
	        .filter(text => text && /^[\d.,]+[kKmM]?$/.test(text))
	        .map(text => parseNum(text))
	        .filter(n => n !== null);
	      const votes = numbers.length ? numbers[0] : null;
	      const comments = numbers.length > 1 ? numbers[1] : null;
	      const mediaItems = Array.from(root.querySelectorAll('img'))
	        .filter(img => !isPromotedPix(img))
	        .slice(0, 3)
	        .map(img => ({
	          type: 'image',
	          url: absUrl(img.currentSrc || img.src || ''),
	          alt: clean(img.alt || ''),
	          width: img.naturalWidth || null,
	          height: img.naturalHeight || null,
	        }));
	      candidates.push({
	        platform,
	        rank: candidates.length + 1,
	        identity_key: 'producthunt-product:' + slug,
	        title: title.slice(0, 180),
	        url,
	        community: 'Product Hunt',
	        author: '',
	        score: votes,
	        comments,
	        content_type: 'product',
	        created_at: '',
	        snippet: (tagline || title).slice(0, 420),
	        source_text: (tagline || '').slice(0, 5000),
	        raw_text: lines.join('\n').slice(0, 5000),
	        media_items: mediaItems,
	      });
	    });
	    return uniq(candidates.filter(item => item.title && item.title.length >= 2)).slice(0, limit);
	  };
	  const bilibili = () => {
	    const cards = Array.from(document.querySelectorAll('.bili-video-card'));
	    const seen = new Set();
	    const out = [];
	    for (const card of cards) {
	      const link = card.querySelector('a[href*="/video/BV"]');
	      if (!link) continue;
	      const url = absUrl(link.href);
	      if (!url || seen.has(url)) continue;
	      seen.add(url);
	      const title = firstText(card, ['h3', '[class*="tit" i]']) || textOf(link);
	      const authorText = clean(firstText(card, ['[class*="owner" i]', '[class*="up-name" i]']));
	      const stats = Array.from(card.querySelectorAll('.bili-video-card__stats--item')).map(el => clean(textOf(el))).filter(Boolean);
	      const img = card.querySelector('img');
	      const imgSrc = img ? (img.currentSrc || img.src || img.getAttribute('data-src') || '') : '';
	      out.push({
	        platform: platform,
	        rank: out.length + 1,
	        identity_key: 'bilibili:' + url,
	        title: clean(title).slice(0, 180),
	        url: url,
	        community: 'B站',
	        author: authorText.split(/[·|]/)[0].trim(),
	        author_url: firstHref(card, ['a[href*="space.bilibili.com"]']),
	        score: parseNum(stats[0] || ''),
	        comments: parseNum(stats[1] || ''),
	        content_type: 'video',
	        created_at: (authorText.split(/[·|]/)[1] || '').trim(),
	        snippet: clean(card.innerText || card.textContent).slice(0, 420),
	        source_text: clean(card.innerText || card.textContent).slice(0, 2000),
	        media_items: imgSrc ? [{type: 'image', url: absUrl(imgSrc), poster: '', alt: clean(img.alt || ''), width: 0, height: 0}] : []
	      });
	      if (out.length >= limit) break;
	    }
	    return out;
	  };
	  const generic = () => {
    const nodes = Array.from(document.querySelectorAll('article, [role="article"], [data-testid*="post"], .feed-card, .post, section'))
      .filter(visible)
      .slice(0, limit * 4);
    return uniq(nodes.map((el, idx) => {
      const allText = clean(el.innerText || el.textContent);
      if (allText.length < 12) return null;
      const title = firstText(el, ['h1', 'h2', 'h3', 'h4', 'a']);
      const url = firstHref(el, ['a[href]']);
      const score = metricFromText(allText, [/([\d.,]+[kKmM万亿]?)\s*(?:赞|点赞|喜欢|likes?|upvotes?)/i]);
      const comments = metricFromText(allText, [/([\d.,]+[kKmM万亿]?)\s*(?:评论|回复|comments?)/i]);
      return {
        platform,
        rank: idx + 1,
        title: clean(title || allText.slice(0, 80)),
        url,
        community: '',
        author: '',
        score,
        comments,
        created_at: '',
        snippet: allText.slice(0, 420),
        raw_text: allText.slice(0, 5000),
        media_items: mediaFromRoot(el),
      };
    }).filter(Boolean).filter(item => item.title || item.snippet)).slice(0, limit);
  };
		  const postsByName = {
	    reddit: reddit, toutiao: toutiao, tiktok: tiktok, xiaohongshu: xiaohongshu,
	    bilibili: bilibili, weixin: weixinArticle, weixin_video: weixinVideo,
	    instagram: instagram, x: xPosts, product_hunt: productHunt
	  };
	  const posts = (postsByName[platform] || generic)();
  return {
    ok: true,
    platform,
    count: posts.length,
    posts,
    state: {
      title: document.title,
      url: location.href,
      scrollY: Math.round(window.scrollY || document.documentElement.scrollTop || 0),
    },
  };
})()
""" % (json.dumps(platform), limit)
    result = send_chrome_command(page["webSocketDebuggerUrl"], "Runtime.evaluate", {
        "expression": expression,
        "returnByValue": True,
        "awaitPromise": True,
    }, timeout=15).get("result", {}).get("result", {}).get("value") or {}
    posts = result.get("posts") if isinstance(result, dict) else []
    clean_posts = []
    for idx, item in enumerate(posts or []):
        if not isinstance(item, dict):
            continue
        author = _clean_discovery_text(item.get("author"), 120)
        if platform == "tiktok":
            source_text = _clean_tiktok_source_text(
                item.get("source_text") or item.get("snippet") or item.get("title"),
                author=author,
                title=item.get("title"),
                limit=5000,
            )
            title = _clean_discovery_text(_clean_tiktok_source_text(item.get("title"), author=author, limit=180), 180)
            snippet = _clean_discovery_text(source_text or item.get("snippet"), 500)
        else:
            title = _clean_discovery_text(item.get("title"), 180)
            snippet = _clean_discovery_text(item.get("snippet"), 500)
            source_text = _clean_discovery_source_text(item.get("source_text") or item.get("snippet"), 5000)
        raw_text = _clean_discovery_text(item.get("raw_text"), 5000)
        media_items = _clean_discovery_media_items(item.get("media_items"), drop_text_heavy_images=(platform == "tiktok"))
        if not title:
            title = _title_from_discovery_text(source_text, snippet, raw_text)
        if platform == "xiaohongshu" and _is_blocked_xiaohongshu_post({
            "platform": platform,
            "title": title,
            "snippet": snippet,
            "source_text": source_text,
            "raw_text": raw_text,
        }):
            continue
        if platform == "weixin_video" and _is_blocked_weixin_video_post({
            "platform": platform,
            "title": title,
            "url": item.get("url"),
            "author": author,
            "score": item.get("score"),
            "comments": item.get("comments"),
            "media_items": media_items,
            "snippet": snippet,
            "source_text": source_text,
            "raw_text": raw_text,
        }):
            continue
        if platform == "tiktok" and not title and not snippet and not source_text:
            continue
        if not title and not snippet and not media_items:
            if not (platform == "instagram" and item.get("url")):
                continue
        clean_post = {
            "platform": platform,
            "rank": idx + 1,
            "identity_key": _clean_discovery_text(item.get("identity_key"), 500),
            "title": title,
            "url": _clean_discovery_text(item.get("url"), 500),
            "community": _clean_discovery_text(item.get("community"), 120),
            "author": author,
            "author_url": _clean_discovery_text(item.get("author_url"), 500),
            "author_followers": item.get("author_followers") if isinstance(item.get("author_followers"), int) else None,
            "author_domain": _clean_discovery_text(item.get("author_domain"), 120),
            "author_badge": _clean_discovery_text(item.get("author_badge"), 120),
            "author_certification": _clean_discovery_text(item.get("author_certification"), 120),
            "author_badge_kinds": _clean_discovery_filter_badges(item.get("author_badge_kinds") or []),
            "content_type": _clean_discovery_text(item.get("content_type"), 40) or "unknown",
            "score": item.get("score") if isinstance(item.get("score"), int) else None,
            "comments": item.get("comments") if isinstance(item.get("comments"), int) else None,
            "shares": item.get("shares") if isinstance(item.get("shares"), int) else None,
            "reads": item.get("reads") if isinstance(item.get("reads"), int) else None,
            "created_at": _clean_discovery_text(item.get("created_at"), 80),
            "snippet": snippet,
            "source_text": source_text,
            "raw_text": raw_text,
            "post_tags": _clean_discovery_string_list(item.get("post_tags")),
            "detail_fetched": bool(item.get("detail_fetched")),
            "media_items": media_items,
        }
        if source_text:
            clean_post["body"] = source_text
            clean_post["content"] = source_text
        if isinstance(clean_post.get("score"), int):
            clean_post["likes"] = clean_post["score"]
            clean_post["upvotes"] = clean_post["score"]
        first_image = next((media for media in media_items if isinstance(media, dict) and media.get("type") == "image" and media.get("url")), None)
        if first_image:
            clean_post["image_url"] = first_image.get("url")
            clean_post["media_url"] = first_image.get("url")
        first_video = next((media for media in media_items if isinstance(media, dict) and media.get("type") == "video" and media.get("url")), None)
        if first_video:
            clean_post["video_url"] = first_video.get("url")
            if first_video.get("poster"):
                clean_post["poster"] = first_video.get("poster")
            clean_post["is_video"] = True
        clean_posts.append(clean_post)
    result["posts"] = clean_posts[:limit]
    result["count"] = len(result["posts"])
    return result


def enrich_reddit_post_details(page, posts, limit=10, risk_level="balanced", browser_mode="headed"):
    candidates = []
    for idx, item in enumerate(posts or []):
        if (item or {}).get("detail_fetched"):
            continue
        url = (item or {}).get("url") or ""
        if not url or "reddit.com/" not in url:
            continue
        candidates.append((idx, item, url))
        if len(candidates) >= max(0, int(limit or 0)):
            break
    if not candidates:
        return {"ok": True, "count": 0, "items": [], "skipped": True}

    original_state = {}
    try:
        original_state = discovery_page_state(page)
    except Exception:
        original_state = {}

    expression = r"""
(() => {
  const clean = (value) => String(value || '').replace(/\u00a0/g, ' ').replace(/[ \t\r\f\v]+/g, ' ').replace(/\n\s+/g, '\n').trim();
  const visible = (el) => {
    if (!el) return false;
    const r = el.getBoundingClientRect();
    const s = getComputedStyle(el);
    return r.width > 8 && r.height > 8 && s.display !== 'none' && s.visibility !== 'hidden';
  };
  const absUrl = (href) => {
    try { return href ? new URL(href, location.href).href : ''; } catch (_) { return href || ''; }
  };
  const parseNum = (value) => {
    const raw = clean(value).replace(/,/g, '');
    const m = raw.match(/(-?\d+(?:\.\d+)?)\s*([kKmMwW万亿千]?)/);
    if (!m) return null;
    let n = parseFloat(m[1]);
    const u = m[2] || '';
    if (/k/i.test(u) || u === '千') n *= 1000;
    if (/m/i.test(u)) n *= 1000000;
    if (/w/i.test(u) || u === '万') n *= 10000;
    if (u === '亿') n *= 100000000;
    return Number.isFinite(n) ? Math.round(n) : null;
  };
  const textOf = (el) => clean([
    el && (el.innerText || el.textContent),
    el && el.getAttribute && el.getAttribute('aria-label'),
    el && el.getAttribute && el.getAttribute('title'),
    el && el.title,
  ].filter(Boolean).join(' '));
  const firstText = (selectors) => {
    for (const selector of selectors) {
      const el = document.querySelector(selector);
      const text = textOf(el);
      if (text) return text;
    }
    return '';
  };
  const firstHref = (selectors) => {
    for (const selector of selectors) {
      const el = document.querySelector(selector);
      const href = el && (el.href || el.getAttribute('href'));
      if (href) return absUrl(href);
    }
    return '';
  };
  const meta = (...names) => {
    for (const name of names) {
      const el = document.querySelector(`meta[property="${name}"], meta[name="${name}"]`);
      const value = clean(el && el.getAttribute('content'));
      if (value) return value;
    }
    return '';
  };
  const metricFromText = (text, patterns) => {
    const source = clean(text);
    for (const pattern of patterns) {
      const m = source.match(pattern);
      if (m) {
        const n = parseNum(m[1]);
        if (n !== null) return n;
      }
    }
    return null;
  };
  const badLine = /^(Because you['’]ve shown interest|Because you visited|Similar to|Popular on Reddit|Trending now|Promoted|Sponsored|Join|Joined|Share|Award|Reply|Vote|Upvote|Downvote|Log in|Sign up|Open menu|More options|Skip to|Sort by|Add a comment|View community info|See more|View all comments|Top|Best|New|Old|Q&A|Reddit Rules|Privacy Policy|User Agreement|Accessibility|GAMES ON REDDIT|CUSTOM FEEDS)$/i;
  const metricLine = /^(\d[\d.,]*\s*)?(upvotes?|comments?|points?|replies|awards?)$/i;
  const cleanBody = (value, title) => {
    const titleKey = clean(title).toLowerCase();
    const seen = new Set();
    const out = [];
    String(value || '').split(/\n+/).forEach(line => {
      const text = clean(line);
      if (!text || text.length < 2) return;
      if (titleKey && text.toLowerCase() === titleKey) return;
      if (titleKey && /^r\/[A-Za-z0-9_]{2,30}\s*-\s*/.test(text) && text.toLowerCase().includes(titleKey)) return;
      if (badLine.test(text) || metricLine.test(text)) return;
      if (/Reddit Rules\s+Privacy Policy\s+User Agreement\s+Accessibility/i.test(text)) return;
      if (/^Reddit,\s*Inc\.\s*©/i.test(text)) return;
      if (/^[\d.,]+\s+members$/i.test(text)) return;
      if (/^r\/[A-Za-z0-9_]{2,30}$/.test(text) || /^u\/[A-Za-z0-9_-]{2,30}$/.test(text)) return;
      if (/^https?:\/\/\S+$/.test(text)) return;
      const key = text.toLowerCase();
      if (seen.has(key)) return;
      seen.add(key);
      out.push(text);
    });
    return out.join('\n').trim();
  };
  const looksLikeGeneratedImageAlt = (text) => {
    const value = clean(text);
    if (!value) return true;
    if (/^r\/[A-Za-z0-9_]{2,30}\s*-\s*/.test(value)) return true;
    if (/^u\/[A-Za-z0-9_-]{2,30}\s*-\s*/.test(value)) return true;
    if (/^(image|photo|preview|post image|reddit image)$/i.test(value)) return true;
    return false;
  };
  const unique = (items, max) => {
    const seen = new Set();
    const out = [];
    for (const item of items || []) {
      const text = clean(item);
      if (!text || seen.has(text.toLowerCase())) continue;
      seen.add(text.toLowerCase());
      out.push(text);
      if (out.length >= max) break;
    }
    return out;
  };
  const title = clean(
    document.querySelector('shreddit-title')?.getAttribute('title') ||
    firstText(['h1[slot="title"]', 'h1', '[slot="title"]', '[data-testid="post-title"]']) ||
    meta('og:title', 'twitter:title') ||
    document.title
  ).replace(/\s*:\s*r\/[^|]+.*$/i, '').replace(/\s*\|\s*Reddit.*$/i, '');
  const root = document.querySelector('shreddit-post') || document.querySelector('article') || document.body;
  const queryPost = (selector) => Array.from((root || document).querySelectorAll(selector))
    .filter(visible)
    .filter(el => !el.closest('shreddit-comment, [slot="comment"], aside, nav, header, footer, faceplate-hovercard'));
  const bodySelectors = [
    '[slot="text-body"]',
    'div[slot="text-body"]',
    'shreddit-post-body',
    '[data-testid="post-content"]',
    '[data-post-click-location="text-body"]',
    '.md',
    '[id*="post-content"]',
  ];
  const bodyChunks = [];
  for (const selector of bodySelectors) {
    queryPost(selector).forEach(el => {
      const text = cleanBody(el.innerText || el.textContent, title);
      if (text) bodyChunks.push(text);
    });
  }
  const paragraphText = bodyChunks.length ? '' : queryPost('p, li')
    .filter(el => !el.closest('a, button'))
    .map(el => clean(el.innerText || el.textContent))
    .filter(Boolean)
    .join('\n');
  const sourceText = cleanBody(bodyChunks.concat([paragraphText]).join('\n'), title);
  const captionSelectors = [
    'figcaption',
    '[data-testid*="caption"]',
    '[class*="caption" i]',
    '[slot*="caption" i]',
    '[aria-label*="caption" i]',
  ];
  const captions = [];
  captionSelectors.forEach(selector => {
    try {
      queryPost(selector).forEach(el => {
        const text = cleanBody(el.innerText || el.textContent || el.getAttribute('aria-label') || el.getAttribute('title'), title);
        if (text) captions.push(text);
      });
    } catch (_) {}
  });
  queryPost('img').forEach(img => {
    const alt = cleanBody(img.alt || img.getAttribute('aria-label') || img.title || '', title);
    if (alt && !looksLikeGeneratedImageAlt(alt)) captions.push(alt);
  });
  const allText = clean(document.body && (document.body.innerText || document.body.textContent) || '');
  const score = parseNum(root && (root.getAttribute('score') || root.getAttribute('upvote-count') || '')) ?? metricFromText(allText, [
    /([\d.,]+[kKmMwW万亿]?)\s*(?:upvotes?|points?)/i,
    /(?:upvotes?|points?)\s*([\d.,]+[kKmMwW万亿]?)/i,
  ]);
  const comments = parseNum(root && (root.getAttribute('comment-count') || '')) ?? metricFromText(allText, [
    /([\d.,]+[kKmMwW万亿]?)\s*(?:comments?|replies)/i,
    /(?:comments?|replies)\s*([\d.,]+[kKmMwW万亿]?)/i,
  ]);
  const community = clean(root && root.getAttribute('subreddit-prefixed-name')) || (allText.match(/\br\/[A-Za-z0-9_]{2,30}\b/) || [])[0] || '';
  const author = clean(root && root.getAttribute('author')) || firstText(['a[href^="/user/"]', 'a[href*="/user/"]', 'a[href^="/u/"]']);
  const authorUrl = firstHref(['a[href^="/user/"]', 'a[href*="/user/"]', 'a[href^="/u/"]']);
  const mediaItems = [];
  const addMedia = (item) => {
    if (!item || !item.url) return;
    const key = item.type + '|' + item.url;
    if (mediaItems.some(v => (v.type + '|' + v.url) === key)) return;
    mediaItems.push(item);
  };
  queryPost('img').slice(0, 12).forEach(img => {
    const rect = img.getBoundingClientRect();
    const src = img.currentSrc || img.src || img.getAttribute('src') || '';
    if (!src || rect.width < 80 || rect.height < 80) return;
    const alt = cleanBody(img.alt || img.getAttribute('aria-label') || img.title || '', title);
    addMedia({ type: 'image', url: absUrl(src), alt: looksLikeGeneratedImageAlt(alt) ? '' : alt, width: Math.round(rect.width), height: Math.round(rect.height) });
  });
  queryPost('video').slice(0, 4).forEach(video => {
    const rect = video.getBoundingClientRect();
    const src = video.currentSrc || video.src || (video.querySelector('source') && video.querySelector('source').src) || video.poster || '';
    if (!src || rect.width < 80 || rect.height < 80) return;
    addMedia({ type: 'video', url: absUrl(src), poster: video.poster ? absUrl(video.poster) : '', alt: clean(video.getAttribute('aria-label') || video.title || ''), width: Math.round(rect.width), height: Math.round(rect.height) });
  });
  const commentList = [];
  const seenComments = new Set();
  Array.from(document.querySelectorAll('shreddit-comment')).forEach((el) => {
    if (commentList.length >= 30) return;
    const name = clean(el.getAttribute('author') || '');
    if (!name || /^\[(deleted|removed)\]$/i.test(name)) return;
    const scoreAttr = el.getAttribute('score');
    const cScore = scoreAttr !== null && scoreAttr !== '' ? parseNum(scoreAttr) : null;
    const depthValue = parseInt(el.getAttribute('depth') || '0', 10) || 0;
    const bodyEl = el.querySelector('[slot="comment"]');
    let cText = String((bodyEl ? (bodyEl.innerText || bodyEl.textContent || '') : '') || '')
      .split('\n')
      .map(line => clean(line))
      .filter(line => line && !/^\(\(\)\s*=>/.test(line) && line.indexOf('SML.load(') === -1)
      .join('\n');
    cText = clean(cText);
    const escaped = name.replace(/[.*+?^${}()|[\]\\]/g, '\\$&');
    cText = cText.replace(new RegExp('^' + escaped + '\\s*[•·]?\\s*'), '').trim();
    if (!cText) return;
    const timeMatch = clean(el.innerText || '').match(/(\d+\s*(?:s|m|h|d|w|mo|y)\s*ago)/i);
    const permalink = el.getAttribute('permalink') || '';
    const key = name + '|' + cText.slice(0, 80);
    if (seenComments.has(key)) return;
    seenComments.add(key);
    commentList.push({
      author: name,
      author_url: permalink ? absUrl(permalink) : '',
      avatar: '',
      text: cText.slice(0, 1000),
      likes: cScore,
      replies: 0,
      depth: Math.max(0, Math.min(6, depthValue)),
      created_at: timeMatch ? timeMatch[1] : '',
    });
  });
  const cleanCaptions = unique(captions.filter(item => !looksLikeGeneratedImageAlt(item)), 8);
  const captionText = cleanCaptions.join('\n');
  const combinedText = cleanBody([sourceText, captionText].filter(Boolean).join('\n'), title);
  return {
    ok: Boolean(title || combinedText || mediaItems.length),
    title: title.slice(0, 180),
    url: location.href,
    community,
    author,
    author_url: authorUrl,
    score,
    comments,
    source_text: combinedText.slice(0, 5000),
    raw_text: combinedText.slice(0, 5000),
    image_captions: cleanCaptions,
    media_items: mediaItems.slice(0, 8),
    comment_list: commentList,
  };
})()
"""

    items = []
    headless = str(browser_mode or "").strip().lower() == "headless"
    for idx, post, url in candidates:
        detail = {"ok": False, "url": url}
        try:
            json_detail = fetch_reddit_post_json_detail(url)
            if json_detail.get("ok"):
                apply_reddit_detail_to_post(post, json_detail)
                items.append({"rank": post.get("rank"), "url": url, "detail": json_detail})
                app_log("info", "discovery.reddit_json_detail_done", rank=post.get("rank"), url=url, ok=True, text_len=len(post.get("source_text") or ""))
                continue

            navigate_chrome_page(page, url)
            wait_for_discovery_page_ready(page, url, timeout=10 if headless else 14)
            wait_for_discovery_text_signal(page, "Reddit|comment|upvote|r/|u/", timeout=4 if headless else 6)
            # 评论是滚动懒加载的：一直往下滚到条数不再增长（最多 8 屏）
            last_comment_count = -1
            for scroll_round in range(8):
                try:
                    current_count = send_chrome_command(page["webSocketDebuggerUrl"], "Runtime.evaluate", {
                        "expression": "document.querySelectorAll('shreddit-comment').length",
                        "returnByValue": True,
                    }, timeout=4).get("result", {}).get("result", {}).get("value")
                except Exception:
                    current_count = 0
                if scroll_round >= 2 and (current_count or 0) <= last_comment_count:
                    break
                last_comment_count = current_count or 0
                send_chrome_command(page["webSocketDebuggerUrl"], "Runtime.evaluate", {
                    "expression": "window.scrollBy(0, Math.round(window.innerHeight * %s)); true" % ("0.4" if headless else "0.9"),
                    "returnByValue": True,
                    "awaitPromise": True,
                }, timeout=4)
                time.sleep(0.3 if headless else 0.55)
            if not headless:
                human_pause(risk_level, "step_pause")
            value = send_chrome_command(page["webSocketDebuggerUrl"], "Runtime.evaluate", {
                "expression": expression,
                "returnByValue": True,
                "awaitPromise": True,
            }, timeout=12).get("result", {}).get("result", {}).get("value") or {}
            detail = value if isinstance(value, dict) else {"ok": False, "url": url}
            if detail.get("ok"):
                apply_reddit_detail_to_post(post, detail)
            items.append({"rank": post.get("rank"), "url": url, "detail": detail})
            app_log("info", "discovery.reddit_detail_done", rank=post.get("rank"), url=url, ok=bool(detail.get("ok")), text_len=len(post.get("source_text") or ""))
        except Exception as exc:
            error = str(exc)[:220]
            items.append({"rank": post.get("rank"), "url": url, "detail": {"ok": False, "error": error}})
            app_log("warn", "discovery.reddit_detail_failed", rank=post.get("rank"), url=url, error=error)
        finally:
            wait_for_post_rate_limit()

    original_url = original_state.get("url") or PLATFORM_DISCOVERY_URLS.get("reddit")
    try:
        if original_url:
            navigate_chrome_page(page, original_url)
            wait_for_discovery_page_ready(page, original_url, timeout=6)
    except Exception:
        pass
    return {"ok": True, "count": len(items), "items": items}


INSTAGRAM_DETAIL_JS = r"""
(() => {
  const root = document.querySelector('article') || document.querySelector('main') || document.body;
  const meta = (n) => ((document.querySelector('meta[property="' + n + '"]') || {}).content || '').trim();
  const ogTitle = meta('og:title');
  const ogDesc = meta('og:description');
  const ogImage = meta('og:image');
  const cleaned = (t) => String(t || '').replace(/\u00a0/g, ' ').replace(/[ \t]+/g, ' ').replace(/\n{2,}/g, '\n').trim();
  const flat = (t) => cleaned(String(t || '').replace(/\n/g, ' '));
  const toNum = (raw) => {
    if (raw === null || raw === undefined) return null;
    let s = String(raw).trim().replace(/,/g, '');
    if (!s) return null;
    let mul = 1;
    if (/万$/.test(s)) { mul = 10000; s = s.replace(/万$/, ''); }
    else if (/[kK]$/.test(s)) { mul = 1000; s = s.replace(/[kK]$/, ''); }
    else if (/[mM]$/.test(s)) { mul = 1000000; s = s.replace(/[mM]$/, ''); }
    const n = parseFloat(s);
    return Number.isFinite(n) ? Math.round(n * mul) : null;
  };
  const USER_HREF = /^\/[A-Za-z0-9._]{2,}\/$/;

  // ---- 媒体：轮播图 / 视频 ----
  const mediaItems = [];
  const seenMedia = new Set();
  const pushMedia = (item) => {
    const key = item.url || item.poster;
    if (!key || seenMedia.has(key)) return;
    seenMedia.add(key);
    mediaItems.push(item);
  };
  const mediaList = [...root.querySelectorAll('ul')].find(u => u.querySelector('li img, li video')) ||
                    [...root.querySelectorAll('ul')].find(u => u.querySelector('img, video'));
  if (mediaList) {
    mediaList.querySelectorAll('li img, li video').forEach((el) => {
      if (el.tagName === 'VIDEO') {
        pushMedia({ type: 'video', url: el.currentSrc || el.src || '', poster: el.poster || ogImage || '' });
        return;
      }
      const url = el.currentSrc || el.src || '';
      if (!url) return;
      if (el.naturalWidth && el.naturalWidth < 300) return;
      pushMedia({ type: 'image', url: url, alt: (el.alt || '').slice(0, 120),
                  width: el.naturalWidth || null, height: el.naturalHeight || null });
    });
    if (!mediaItems.length) {
      mediaList.querySelectorAll('img').forEach((el) => {
        const url = el.currentSrc || el.src || '';
        if (!url || (el.naturalWidth && el.naturalWidth < 300)) return;
        pushMedia({ type: 'image', url: url, alt: (el.alt || '').slice(0, 120),
                    width: el.naturalWidth || null, height: el.naturalHeight || null });
      });
    }
  }
  if (!mediaItems.length) {
    root.querySelectorAll('video').forEach((el) => {
      if (el.poster || el.src) pushMedia({ type: 'video', url: el.currentSrc || el.src || '', poster: el.poster || ogImage || '' });
    });
  }
  if (!mediaItems.length && ogImage) {
    pushMedia({ type: 'image', url: ogImage, alt: '', width: null, height: null });
  }

  // ---- 互动数：点赞 / 评论 / 分享 ----
  const engagement = { likes: null, comments: null, shares: null };
  for (const s of root.querySelectorAll('section')) {
    const lines = cleaned(s.innerText).split('\n').map(cleaned).filter(Boolean);
    if (lines.length >= 2 && lines.length <= 3 && lines.every(l => /^[\d.,]+\s*[KkMm万]?$/.test(l))) {
      engagement.likes = toNum(lines[0]);
      engagement.comments = toNum(lines[1]);
      if (lines[2]) engagement.shares = toNum(lines[2]);
      break;
    }
  }

  // ---- 作者 / 头像 ----
  let author = '';
  const am = ogDesc.match(/-\s*([A-Za-z0-9._]+)\s+on\s+/);
  if (am) author = am[1];
  const authorLink = [...root.querySelectorAll('a[href]')].find(a => USER_HREF.test(a.getAttribute('href') || '') && cleaned(a.innerText));
  if (!author && authorLink) author = cleaned(authorLink.innerText).replace(/^@/, '');
  let authorAvatar = '';
  const avatarImg = [...root.querySelectorAll('img')].find(i => /profile picture/i.test(i.alt || '') && !/^(data:)/.test(i.src || ''));
  if (avatarImg) authorAvatar = avatarImg.currentSrc || avatarImg.src || '';

  // ---- 时间 ----
  let created = '';
  const timeEl = root.querySelector('time[datetime]');
  if (timeEl) created = timeEl.getAttribute('datetime') || '';
  if (!created) {
    const dm = ogDesc.match(/\bon\s+([A-Z][a-z]+ \d{1,2},\s*\d{4})\b/);
    if (dm) {
      const parsed = new Date(dm[1]);
      if (!isNaN(parsed.getTime())) created = parsed.toISOString();
    }
  }

  // ---- 文案 ----
  let caption = '';
  const cm = ogTitle.match(/on Instagram:\s*"([\s\S]*)$/);
  if (cm) caption = cm[1];
  if (!caption) {
    const dm = ogDesc.match(/:\s*"([\s\S]*)$/);
    if (dm) caption = dm[1];
  }
  caption = caption.replace(/"\s*$/, '').trim();
  if (!caption) {
    const h1 = root.querySelector('h1');
    if (h1) caption = cleaned(h1.innerText);
  }

  // ---- 评论 ----
  const comments = [];
  const seenComments = new Set();
  const replyBtns = [...root.querySelectorAll('[role="button"], button')]
    .filter(b => /^(reply|回复)$/i.test(cleaned(b.innerText)));
  replyBtns.forEach((btn) => {
    let row = btn.parentElement;
    let guard = 0;
    while (row && row !== root && guard < 5) {
      if ([...row.querySelectorAll('a[href]')].some(a => USER_HREF.test(a.getAttribute('href') || ''))) break;
      row = row.parentElement;
      guard += 1;
    }
    if (!row || row === root) return;
    const links = [...row.querySelectorAll('a[href]')];
    const aLink = links.find(a => USER_HREF.test(a.getAttribute('href') || '') && cleaned(a.innerText));
    if (!aLink) return;
    const name = cleaned(aLink.innerText).replace(/^@/, '');
    const timeEl = row.querySelector('time[datetime], time[title], [title]');
    const tLink = timeEl;
    const content = row.firstElementChild || row;
    const block = content.parentElement || content;
    const clone = content.cloneNode(true);
    clone.querySelectorAll('[role="button"], button, time').forEach(e => e.remove());
    clone.querySelectorAll('a[href]').forEach((a) => {
      if (!cleaned(a.innerText) || cleaned(a.innerText) === name) a.remove();
    });
    clone.querySelectorAll('svg, img').forEach(e => e.remove());
    let text = flat(clone.innerText);
    if (text.indexOf(name) === 0) text = text.slice(name.length).trim();
    if (!name || !text) return;
    const rowText = flat(block.innerText);
    let likes = null;
    const lm = rowText.match(/([\d.,]+\s*[KkMm万]?)\s*(?:likes?|次赞|个赞)/i);
    if (lm) likes = toNum(lm[1]);
    const rm = rowText.match(/(?:View all|查看所有)\s*(\d+)\s*(?:repl|条回复)/i);
    const replies = rm ? parseInt(rm[1], 10) : 0;
    let commentCreated = '';
    if (tLink) {
      const dt = tLink.getAttribute('datetime') || '';
      const title = tLink.getAttribute('title') || '';
      const parsed = dt ? new Date(dt) : (title ? new Date(title) : null);
      commentCreated = parsed && !isNaN(parsed.getTime()) ? parsed.toISOString() : '';
    }
    const key = name + '|' + text + '|' + commentCreated;
    if (seenComments.has(key)) return;
    seenComments.add(key);
    const img = [...row.querySelectorAll('img')].find(i => (i.naturalWidth || 0) <= 80);
    comments.push({
      author: name,
      author_url: aLink.getAttribute('href') || '',
      avatar: img ? (img.currentSrc || img.src || '') : '',
      text: text.slice(0, 1000),
      likes: likes,
      replies: replies,
      created_at: commentCreated
    });
  });

  const isVideo = mediaItems.some(m => m.type === 'video') || /^\/reel/.test(location.pathname);
  return JSON.stringify({
    ok: Boolean(caption || author || ogImage || mediaItems.length || comments.length),
    url: location.href,
    title: (caption || '').slice(0, 180),
    author: author,
    author_url: authorLink ? (authorLink.getAttribute('href') || '') : '',
    author_avatar: authorAvatar,
    score: engagement.likes,
    comments: engagement.comments,
    shares: engagement.shares,
    engagement: engagement,
    comment_list: comments.slice(0, 30),
    created_at: created,
    source_text: caption.slice(0, 5000),
    raw_text: caption.slice(0, 5000),
    is_video: isVideo,
    media_items: mediaItems.slice(0, 12)
  });
})()
"""


INSTAGRAM_COMMENT_SCROLL_JS = r"""
(() => {
  const root = document.querySelector('article') || document.querySelector('main');
  if (!root) return false;
  const scrollers = [...root.querySelectorAll('div')]
    .filter(d => d.scrollHeight > d.clientHeight + 40 && d.clientHeight > 150);
  const target = scrollers[scrollers.length - 1];
  if (!target) return false;
  target.scrollTop = target.scrollHeight;
  return true;
})()
"""


def apply_instagram_detail_to_post(post, detail):
    """把详情页读到的 og 信息合并进帖子。"""
    if not isinstance(post, dict) or not isinstance(detail, dict) or not detail.get("ok"):
        return False
    title = _clean_discovery_text(detail.get("title"), 180)
    if title and len(title) >= 2:
        post["title"] = title
    for key in ("score", "comments"):
        if isinstance(detail.get(key), int):
            post[key] = detail[key]
    for key in ("author", "author_url", "created_at"):
        text = _clean_discovery_text(detail.get(key), 500 if key == "author_url" else 120)
        if text:
            post[key] = text
    source_text = _clean_discovery_source_text(detail.get("source_text"), 5000)
    if source_text:
        post["source_text"] = source_text
        post["body"] = source_text
        post["content"] = source_text
        post["snippet"] = _clean_discovery_text(source_text, 500)
    raw_text = _clean_discovery_text(detail.get("raw_text"), 5000)
    if raw_text and len(raw_text) > len(post.get("raw_text") or ""):
        post["raw_text"] = raw_text
    media_items = _clean_discovery_media_items(detail.get("media_items"), limit=12)
    if media_items:
        post["media_items"] = media_items
        first_image = next(
            (item for item in media_items if isinstance(item, dict) and item.get("type") == "image" and item.get("url")),
            None,
        )
        if first_image:
            post["image_url"] = first_image["url"]
            post["media_url"] = first_image["url"]
    author_avatar = _clean_discovery_text(detail.get("author_avatar"), 1000)
    if author_avatar:
        post["author_avatar"] = author_avatar
    if isinstance(detail.get("shares"), int):
        post["shares"] = detail["shares"]
    engagement = detail.get("engagement")
    if isinstance(engagement, dict):
        post["engagement"] = {
            "likes": engagement.get("likes") if isinstance(engagement.get("likes"), int) else None,
            "comments": engagement.get("comments") if isinstance(engagement.get("comments"), int) else None,
            "shares": engagement.get("shares") if isinstance(engagement.get("shares"), int) else None,
        }
    comment_list = []
    for item in detail.get("comment_list") or []:
        if not isinstance(item, dict):
            continue
        text = _clean_discovery_text(item.get("text"), 1000)
        if not text:
            continue
        comment_list.append({
            "author": _clean_discovery_text(item.get("author"), 80),
            "author_url": _clean_discovery_text(item.get("author_url"), 300),
            "avatar": _clean_discovery_text(item.get("avatar"), 1000),
            "text": text,
            "likes": item.get("likes") if isinstance(item.get("likes"), int) else None,
            "replies": item.get("replies") if isinstance(item.get("replies"), int) else 0,
            "created_at": _clean_discovery_text(item.get("created_at"), 60),
        })
        if len(comment_list) >= 30:
            break
    if comment_list:
        post["comment_list"] = comment_list
    if detail.get("is_video"):
        post["is_video"] = True
    post["detail_fetched"] = True
    post["detail_source"] = "dom"
    return True


def _instagram_post_needs_detail(post):
    """详情页同时承担评论/互动数采集，因此每条帖子都要打开一次。"""
    return isinstance(post, dict)


X_POST_DETAIL_JS = r"""
(() => {
  const clean = (value) => String(value || '').replace(/\u00a0/g, ' ').replace(/[ \t\r\f\v]+/g, ' ').replace(/\n\s+/g, '\n').trim();
  const flat = (value) => clean(String(value || '').replace(/\n/g, ' '));
  const toNum = (raw) => {
    if (raw === null || raw === undefined) return null;
    const m = String(raw).replace(/,/g, '').match(/([\d.]+)\s*([KkMmBb万亿])?/);
    if (!m) return null;
    let n = parseFloat(m[1]);
    const u = m[2] || '';
    if (/k/i.test(u)) n *= 1000;
    else if (/m/i.test(u)) n *= 1000000;
    else if (/b/i.test(u)) n *= 1000000000;
    else if (u === '万') n *= 10000;
    else if (u === '亿') n *= 100000000;
    return Number.isFinite(n) ? Math.round(n) : null;
  };
  const metricOf = (root, testid) => {
    const el = root.querySelector('[data-testid="' + testid + '"]');
    if (!el) return null;
    const fromText = toNum(flat(el.innerText));
    if (fromText !== null) return fromText;
    return toNum(flat(el.getAttribute('aria-label')));
  };
  const nameParts = (root) => {
    const el = root.querySelector('[data-testid="User-Name"]');
    const lines = el ? String(el.innerText || '').split('\n').map(clean).filter(Boolean) : [];
    const handleLine = lines.find(line => line.indexOf('@') === 0) || '';
    const display = lines.find(line => line && line.indexOf('@') !== 0) || '';
    return { display: display, handle: handleLine.replace(/^@/, '') };
  };
  const arts = Array.from(document.querySelectorAll('article[data-testid="tweet"]'));
  if (!arts.length) {
    return JSON.stringify({ ok: false, url: location.href, error: 'no_tweet_article' });
  }
  const main = arts[0];
  const textEl = main.querySelector('[data-testid="tweetText"]');
  const text = textEl ? clean(textEl.innerText) : '';
  const mainName = nameParts(main);
  const timeEl = main.querySelector('time');
  const mediaItems = [];
  main.querySelectorAll('[data-testid="tweetPhoto"] img').forEach((img) => {
    const src = img.currentSrc || img.src || '';
    if (!src) return;
    mediaItems.push({ type: 'image', url: src, alt: clean(img.alt || ''), width: img.naturalWidth || null, height: img.naturalHeight || null });
  });
  main.querySelectorAll('[data-testid="videoComponent"] video, video').forEach((video) => {
    const src = video.currentSrc || video.src || '';
    if (!src) return;
    mediaItems.push({ type: 'video', url: src, poster: video.poster || '' });
  });
  const commentList = [];
  const seen = new Set();
  arts.slice(1).forEach((art) => {
    if (commentList.length >= 30) return;
    const name = nameParts(art);
    const body = art.querySelector('[data-testid="tweetText"]');
    const bodyText = body ? clean(body.innerText) : '';
    if (!bodyText) return;
    const key = (name.handle || name.display) + '|' + bodyText.slice(0, 80);
    if (seen.has(key)) return;
    seen.add(key);
    const t = art.querySelector('time');
    commentList.push({
      author: name.display || name.handle,
      author_url: name.handle ? ('https://x.com/' + name.handle) : '',
      avatar: '',
      text: bodyText.slice(0, 1000),
      likes: metricOf(art, 'like'),
      replies: metricOf(art, 'reply') || 0,
      depth: 0,
      created_at: t ? (t.getAttribute('datetime') || '') : '',
    });
  });
  return JSON.stringify({
    ok: Boolean(text || commentList.length),
    url: location.href,
    author: mainName.display,
    author_handle: mainName.handle,
    author_url: mainName.handle ? ('https://x.com/' + mainName.handle) : '',
    title: text.slice(0, 180),
    source_text: text.slice(0, 5000),
    raw_text: text.slice(0, 5000),
    score: metricOf(main, 'like'),
    comments: metricOf(main, 'reply'),
    shares: metricOf(main, 'retweet'),
    created_at: timeEl ? (timeEl.getAttribute('datetime') || '') : '',
    media_items: mediaItems.slice(0, 8),
    comment_list: commentList,
  });
})()
"""


def apply_x_detail_to_post(post, detail):
    if not isinstance(post, dict) or not isinstance(detail, dict) or not detail.get("ok"):
        return False
    title = _clean_discovery_text(detail.get("title"), 180)
    if title and len(title) >= 2:
        post["title"] = title
    source_text = _clean_discovery_source_text(detail.get("source_text"), 5000)
    if source_text:
        post["source_text"] = source_text
        post["body"] = source_text
        post["content"] = source_text
        post["snippet"] = _clean_discovery_text(source_text, 500)
    for key in ("score", "comments", "shares"):
        value = detail.get(key)
        # 详情页偶尔拿到 0（未渲染），别把列表页已有的正数覆盖掉
        if isinstance(value, int) and (value > 0 or not post.get(key)):
            post[key] = value
    if isinstance(post.get("score"), int):
        post["likes"] = post["score"]
    for key in ("author_handle", "author_url", "created_at"):
        text = _clean_discovery_text(detail.get(key), 500 if key == "author_url" else 120)
        if text:
            post[key] = text
    if not _clean_discovery_text(post.get("author"), 120):
        author_name = _clean_discovery_text(detail.get("author"), 120)
        if author_name:
            post["author"] = author_name
    media_items = _clean_discovery_media_items(detail.get("media_items"), limit=8)
    if media_items:
        post["media_items"] = media_items
        first_image = next((item for item in media_items if isinstance(item, dict) and item.get("type") == "image" and item.get("url")), None)
        if first_image:
            post["image_url"] = first_image["url"]
            post["media_url"] = first_image["url"]
    comment_list = _clean_discovery_comment_list(detail.get("comment_list"))
    if comment_list:
        post["comment_list"] = comment_list
        # 详情页的回复数与实际抓到的评论数可能对不上，取大值避免「展示 14 条 · 共 1 条」
        if isinstance(post.get("comments"), int) and post["comments"] < len(comment_list):
            post["comments"] = len(comment_list)
    post["detail_fetched"] = True
    post["detail_source"] = "x_dom"
    return True


def _x_fetch_post_detail(page, url, risk_level="balanced", headless=False):
    """打开 X 帖子页，等 SPA 渲染完并滚动加载回复，返回详情 dict。"""
    navigate_chrome_page(page, url)
    wait_for_discovery_page_ready(page, url, timeout=10 if headless else 14)
    if not headless:
        human_pause(risk_level, "step_pause")
    expression = "document.querySelectorAll('article[data-testid=\"tweet\"]').length"
    status_id = ""
    for part in str(url).split("?")[0].split("/"):
        if part.isdigit():
            status_id = part
    # X 是 SPA：等地址切到目标推文、且正文真的渲染出来
    for _ in range(25):
        try:
            ready_state = send_chrome_command(page["webSocketDebuggerUrl"], "Runtime.evaluate", {
                "expression": "(() => ({ href: location.href, texts: document.querySelectorAll('[data-testid=\"tweetText\"]').length }))()",
                "returnByValue": True,
            }, timeout=4).get("result", {}).get("result", {}).get("value") or {}
        except Exception:
            ready_state = {}
        href = str(ready_state.get("href") or "")
        if (not status_id or status_id in href) and (ready_state.get("texts") or 0) > 0:
            break
        time.sleep(0.4)
    # 回复是滚动懒加载的：连续 3 轮没有新增才收手（最多 12 屏）
    last_count = 0
    stagnant_rounds = 0
    for scroll_round in range(12):
        try:
            current_count = send_chrome_command(page["webSocketDebuggerUrl"], "Runtime.evaluate", {
                "expression": expression,
                "returnByValue": True,
            }, timeout=4).get("result", {}).get("result", {}).get("value") or 0
        except Exception:
            current_count = 0
        if current_count > last_count:
            stagnant_rounds = 0
            last_count = current_count
        else:
            stagnant_rounds += 1
        if stagnant_rounds >= 3 and last_count > 0:
            break
        send_chrome_command(page["webSocketDebuggerUrl"], "Runtime.evaluate", {
            "expression": "window.scrollBy(0, Math.round(window.innerHeight * 0.9)); true",
            "returnByValue": True,
            "awaitPromise": True,
        }, timeout=4)
        time.sleep(0.35 if headless else 0.6)
    time.sleep(0.4)
    raw = send_chrome_command(page["webSocketDebuggerUrl"], "Runtime.evaluate", {
        "expression": X_POST_DETAIL_JS,
        "returnByValue": True,
        "awaitPromise": True,
    }, timeout=12).get("result", {}).get("result", {}).get("value")
    return json.loads(raw) if isinstance(raw, str) else (raw or {})


PRODUCT_HUNT_DETAIL_JS = r"""
(() => {
  const clean = (value) => String(value || '').replace(/\u00a0/g, ' ').replace(/[ \t\r\f\v]+/g, ' ').replace(/\n\s+/g, '\n').trim();
  const flat = (value) => clean(String(value || '').replace(/\n/g, ' '));
  const toNum = (raw) => {
    if (raw === null || raw === undefined) return null;
    const m = String(raw).replace(/,/g, '').match(/([\d.]+)\s*([KkMmBb])?/);
    if (!m) return null;
    let n = parseFloat(m[1]);
    const u = (m[2] || '').toLowerCase();
    if (u === 'k') n *= 1000;
    else if (u === 'm') n *= 1000000;
    else if (u === 'b') n *= 1000000000;
    return Number.isFinite(n) ? Math.round(n) : null;
  };
  const bodyText = String(document.body && document.body.innerText || '');
  const h1 = document.querySelector('h1');
  const title = clean(h1 && h1.innerText);
  const tagline = (() => {
    const lines = bodyText.split('\n').map(clean).filter(Boolean);
    const idx = lines.findIndex(line => /^launching (today|tomorrow)|^launched/i.test(line));
    const start = idx >= 0 ? idx + 1 : (lines.indexOf(title) >= 0 ? lines.indexOf(title) + 1 : 0);
    for (let i = start; i < Math.min(lines.length, start + 6); i += 1) {
      const line = lines[i];
      if (!line || line === title) continue;
      if (/^[\d.]+$|^•$|review|follower|visit website/i.test(line)) continue;
      return line;
    }
    return '';
  })();
  const ratingMatch = bodyText.match(/(\d(?:\.\d)?)\s*•\s*([\d,]+)\s*reviews?/i);
  const rating = ratingMatch ? parseFloat(ratingMatch[1]) : null;
  const reviews = ratingMatch ? toNum(ratingMatch[2]) : null;
  const followersMatch = bodyText.match(/([\d.,]+[KkMm]?)\s*followers?/i);
  const followers = followersMatch ? toNum(followersMatch[1]) : null;
  const launchMatch = bodyText.match(/(Launching today|Launched today|Launching tomorrow|Launching soon)/i);
  const launchStatus = launchMatch ? launchMatch[1] : '';
  const pricingMatch = bodyText.match(/\n(Free|Paid|Freemium|\$[\d.,]+[^\n]*)\nLaunch tags:/i);
  const pricing = pricingMatch ? clean(pricingMatch[1]) : '';
  const tagsMatch = bodyText.match(/Launch tags:\s*([\s\S]*?)(?:\n\n|Launch Team|Show more)/i);
  const launchTags = tagsMatch
    ? tagsMatch[1].split(/[•\n]/).map(clean).filter(Boolean).slice(0, 10)
    : [];
  // 产品分类从详情正文里取（见下方 categoryLines），不要用全站导航的分类链接
  let topics = [];
  const isBulletLine = (value) => /^[•·\u2022\u00b7]$/.test(String(value || '').trim());
  // 描述就在 "Visit website + 分类" 之后、"Overview/Launches/Reviews" 之前，取其中最长的整段
  let description = '';
  const visitIdx = bodyText.indexOf('Visit website');
  if (visitIdx >= 0) {
    const tail = bodyText.slice(visitIdx + 'Visit website'.length);
    const stopMatch = tail.match(/\nOverview\b|\nLaunches\b|\nReviews\b/);
    const block = stopMatch ? tail.slice(0, stopMatch.index) : tail.slice(0, 3000);
    const candidates = block.split('\n')
      .map(line => clean(line))
      .filter(line => line && line !== '•' && line !== 'see more' && line.length >= 60);
    candidates.sort((a, b) => b.length - a.length);
    description = candidates[0] || '';
  }
  if (!description) {
    const paragraphs = Array.from(document.querySelectorAll('p'))
      .map(el => clean(el.innerText || el.textContent))
      .filter(text => text.length >= 120 && !/^launch tags/i.test(text));
    paragraphs.sort((a, b) => b.length - a.length);
    description = paragraphs[0] || '';
  }
  // 产品自己的分类就在 "Visit website" 之后、简介之前的短行里，别把全站导航分类算进来
  const visitTailLines = (() => {
    const idx2 = bodyText.indexOf('Visit website');
    if (idx2 < 0) return [];
    const tail2 = bodyText.slice(idx2 + 'Visit website'.length);
    const stop2 = tail2.match(/\nOverview\b|\nLaunches\b|\nReviews\b/);
    return (stop2 ? tail2.slice(0, stop2.index) : tail2.slice(0, 1500)).split('\n').map(clean).filter(Boolean);
  })();
  const categoryLines = visitTailLines
    .filter(line => !isBulletLine(line) && line !== 'see more' && line.length > 1 && line.length < 60 && line !== description)
    .slice(0, 4);
  if (categoryLines.length) topics = categoryLines;
  const websiteLink = Array.from(document.querySelectorAll('a[href]'))
    .find(a => /^visit website$/i.test(clean(a.innerText)));
  const websiteUrl = websiteLink ? (websiteLink.href || '') : '';
  const gallery = [];
  const seenGallery = new Set();
  Array.from(document.querySelectorAll('img')).forEach((img) => {
    const src = img.currentSrc || img.src || '';
    if (!src || seenGallery.has(src)) return;
    const alt = clean(img.alt || '');
    const isGallery = /gallery image|screenshot/i.test(alt);
    const bigEnough = (img.naturalWidth || 0) >= 280;
    if (!isGallery && !(bigEnough && /ph-files\.imgix\.net/i.test(src))) return;
    if (!isGallery && (img.naturalWidth || 0) < 280) return;
    seenGallery.add(src);
    gallery.push({ type: 'image', url: src, alt: alt.slice(0, 160), width: img.naturalWidth || null, height: img.naturalHeight || null });
  });
  // 评论：以 "Reply" 按钮为锚点，往上找到含作者链接的卡片
  const commentList = [];
  const seenComments = new Set();
  Array.from(document.querySelectorAll('button, [role="button"], a'))
    .filter(el => /^reply$/i.test(clean(el.innerText)))
    .forEach((btn) => {
      if (commentList.length >= 20) return;
      let root = btn.parentElement;
      for (let depth = 0; depth < 6 && root; depth += 1) {
        if (root.querySelector('a[href^="/@"]')) break;
        root = root.parentElement;
      }
      if (!root) return;
      const authorLink = root.querySelector('a[href^="/@"]');
      const author = authorLink ? clean(authorLink.innerText) : '';
      if (!author) return;
      const rawText = clean(root.innerText);
      const clone = root.cloneNode(true);
      clone.querySelectorAll('button, [role="button"], svg, img').forEach(el => el.remove());
      clone.querySelectorAll('a[href^="/@"]').forEach((el) => {
        if (clean(el.innerText) === author) el.remove();
      });
      let text = clean(clone.innerText);
      if (text.indexOf(author) === 0) text = text.slice(author.length).trim();
      text = text.replace(/^(?:Maker|Hunter|📌|✓|\s)+/i, '').trim();
      text = text.replace(/Upvote\s*\(\d+\)/gi, ' ')
        .replace(/\b(Reply|Report|Share)\b/gi, ' ')
        .replace(/\d+\s*[smhdw]\s*ago/gi, ' ')
        .replace(/just now/gi, ' ')
        .replace(/\s+/g, ' ')
        .trim();
      if (!text) return;
      const key = author + '|' + text.slice(0, 60);
      if (seenComments.has(key)) return;
      seenComments.add(key);
      const likeMatch = rawText.match(/Upvote\s*\((\d+)\)/i);
      const timeMatch = rawText.match(/(\d+\s*[smhdw]\s*ago|just now)/i);
      const avatarImg = root.querySelector('img');
      const productLink = root.querySelector('a[href^="/products/"]');
      commentList.push({
        author: author,
        author_url: authorLink.getAttribute('href') || '',
        avatar: avatarImg ? (avatarImg.currentSrc || avatarImg.src || '') : '',
        text: text.slice(0, 1000),
        likes: likeMatch ? parseInt(likeMatch[1], 10) : null,
        replies: 0,
        depth: 0,
        created_at: timeMatch ? clean(timeMatch[1]) : '',
        product: productLink ? clean(productLink.innerText) : '',
      });
    });

  // 团队 / Built with：小尺寸头像链接
  const team = [];
  const seenTeam = new Set();
  Array.from(document.querySelectorAll('a[href^="/@"], a[href^="/products/"]')).forEach((link) => {
    const img = link.querySelector('img');
    if (!img) return;
    const wide = img.naturalWidth || 0;
    if (wide > 72) return;
    const name = clean(img.alt || link.innerText);
    if (!name || seenTeam.has(name)) return;
    const href = link.getAttribute('href') || '';
    seenTeam.add(name);
    team.push({
      name: name,
      avatar: img.currentSrc || img.src || '',
      url: href.indexOf('http') === 0 ? href : ('https://www.producthunt.com' + href),
      kind: href.indexOf('/products/') === 0 ? 'company' : 'person',
    });
  });
  return JSON.stringify({
    ok: Boolean(title || description),
    url: location.href,
    title: title,
    tagline: tagline,
    comment_list: commentList,
    team: team.slice(0, 12),
    rating: rating,
    reviews: reviews,
    followers: followers,
    launch_status: launchStatus,
    pricing: pricing,
    launch_tags: launchTags,
    topics: topics,
    description: description.slice(0, 5000),
    website_url: websiteUrl,
    media_items: gallery.slice(0, 10),
  });
})()
"""


PRODUCT_HUNT_REVIEWS_JS = r"""
(() => {
  const clean = (value) => String(value || '').replace(/\u00a0/g, ' ').replace(/[ \t\r\f\v]+/g, ' ').replace(/\n\s+/g, '\n').trim();
  const bodyText = String(document.body && document.body.innerText || '');
  const lines = bodyText.split('\n').map(clean).filter(Boolean);
  const isBulletLine = (value) => /^[•·\u2022\u00b7]$/.test(String(value || '').trim());
  const reviews = [];
  const startIdx = lines.findIndex(line => /^Other Reviews \(\d+\)$/i.test(line));
  if (startIdx >= 0) {
    let i = startIdx + 1;
    while (i < lines.length && reviews.length < 15) {
      const next = lines[i + 1] || '';
      const isAuthor = (isBulletLine(next) || /^\d+\s+reviews?$/i.test(next))
        && lines[i].length < 60 && !isBulletLine(lines[i]) && !/^\d/.test(lines[i]);
      if (!isAuthor) { i += 1; continue; }
      const author = lines[i];
      let j = i + 1;
      const tags = [];
      while (j < lines.length) {
        const line = lines[j];
        if (isBulletLine(line) || /^\d+\s+reviews?$/i.test(line) || /^what'?s great$/i.test(line)) { j += 1; continue; }
        if (/\(\d+\)$/.test(line) && line.length < 40) { tags.push(line.replace(/\s*\(\d+\)$/, '')); j += 1; continue; }
        break;
      }
      const bodyLines = [];
      while (j < lines.length) {
        const line = lines[j];
        const nxt = lines[j + 1] || '';
        if (isBulletLine(nxt) && line.length < 60) break;
        if (/^(Was this review helpful|Helpful|Reply|Report|Share|Load more|Leave a review)$/i.test(line)) { j += 1; continue; }
        if (/^\d+\s+reviews?$/i.test(line)) { j += 1; continue; }
        if (/^(What needs improvement|vs Alternatives|Ratings|Read more|View all|Launching Today|Day Rank)$/i.test(line)) break;
        bodyLines.push(line);
        j += 1;
        if (bodyLines.join(' ').length > 2500) break;
      }
      const text = clean(bodyLines.join('\n'));
      if (text) reviews.push({ author: author, tags: tags, text: text.slice(0, 2000), rating: null });
      i = j;
    }
  }
  const ratingMatch = bodyText.match(/(\d(?:\.\d)?)\s*\n?\s*Based on\s+(\d+)\s+reviews?/i);
  return JSON.stringify({
    ok: true,
    rating: ratingMatch ? parseFloat(ratingMatch[1]) : null,
    review_total: ratingMatch ? parseInt(ratingMatch[2], 10) : null,
    reviews: reviews,
    debug: { lines: lines.length, start: startIdx, has_other: bodyText.indexOf('Other Reviews'), body_len: bodyText.length },
  });
})()
"""


def apply_product_hunt_detail_to_post(post, detail):
    if not isinstance(post, dict) or not isinstance(detail, dict) or not detail.get("ok"):
        return False
    title = _clean_discovery_text(detail.get("title"), 180)
    if title and len(title) >= 2:
        post["title"] = title
    tagline = _clean_discovery_text(detail.get("tagline"), 400)
    if tagline:
        post["snippet"] = tagline
        post["tagline"] = tagline
    description = _clean_discovery_source_text(detail.get("description"), 5000)
    if description:
        post["source_text"] = description
        post["body"] = description
        post["content"] = description
    for key in ("rating",):
        value = detail.get(key)
        if isinstance(value, (int, float)):
            post[key] = value
    for key in ("reviews", "followers"):
        if isinstance(detail.get(key), int):
            post[key] = detail[key]
    for key in ("launch_status", "pricing", "website_url"):
        text = _clean_discovery_text(detail.get(key), 500 if key == "website_url" else 120)
        if text:
            post[key] = text
    topics = _clean_discovery_string_list(detail.get("topics"), limit=8, text_limit=60)
    if topics:
        post["topics"] = topics
    launch_tags = _clean_discovery_string_list(detail.get("launch_tags"), limit=10, text_limit=60)
    if launch_tags:
        post["launch_tags"] = launch_tags
    media_items = _clean_discovery_media_items(detail.get("media_items"), limit=10)
    if media_items:
        post["media_items"] = media_items
        first_image = next((item for item in media_items if isinstance(item, dict) and item.get("type") == "image" and item.get("url")), None)
        if first_image:
            post["image_url"] = first_image["url"]
            post["media_url"] = first_image["url"]
    comment_list = _clean_discovery_comment_list(detail.get("comment_list"))
    if comment_list:
        post["comment_list"] = comment_list
    team = []
    for item in detail.get("team") or []:
        if not isinstance(item, dict):
            continue
        name = _clean_discovery_text(item.get("name"), 80)
        if not name:
            continue
        team.append({
            "name": name,
            "avatar": _clean_discovery_text(item.get("avatar"), 1000),
            "url": _clean_discovery_text(item.get("url"), 500),
            "kind": _clean_discovery_text(item.get("kind"), 20) or "person",
        })
    if team:
        post["team"] = team[:12]
    post["detail_fetched"] = True
    post["detail_source"] = "product_hunt_dom"
    return True


def enrich_product_hunt_details(page, posts, limit=10, risk_level="balanced", browser_mode="headed"):
    candidates = []
    for idx, item in enumerate(posts or []):
        if not isinstance(item, dict) or item.get("detail_fetched"):
            continue
        url = item.get("url") or ""
        if not url or "producthunt.com/products/" not in url:
            continue
        candidates.append((idx, item, url))
        if len(candidates) >= max(0, int(limit or 0)):
            break
    if not candidates:
        return {"ok": True, "count": 0, "items": [], "skipped": True}

    original_url = ""
    try:
        original_url = discovery_page_state(page).get("url") or ""
    except Exception:
        original_url = ""

    items = []
    headless = str(browser_mode or "").strip().lower() == "headless"
    for idx, post, url in candidates:
        detail = {"ok": False, "url": url}
        try:
            navigate_chrome_page(page, url)
            wait_for_discovery_page_ready(page, url, timeout=10 if headless else 14)
            # PH 详情页是 SSR + 客户端补全，等 h1 和正文
            for _ in range(30):
                try:
                    ready = send_chrome_command(page["webSocketDebuggerUrl"], "Runtime.evaluate", {
                        "expression": "(() => { const t = document.body.innerText || ''; "
                                      "return Boolean(document.querySelector('h1')) && t.length > 1200 "
                                      "&& (t.indexOf('Launch tags') >= 0 || t.indexOf('Visit website') >= 0); })()",
                        "returnByValue": True,
                    }, timeout=4).get("result", {}).get("result", {}).get("value")
                except Exception:
                    ready = False
                if ready:
                    break
                time.sleep(0.4)
            if not headless:
                human_pause(risk_level, "step_pause")
            # 评论/画廊在首屏之外，先往下滚几屏把它们带出来
            for _ in range(3):
                try:
                    send_chrome_command(page["webSocketDebuggerUrl"], "Runtime.evaluate", {
                        "expression": "window.scrollBy(0, Math.round(window.innerHeight * 0.9)); true",
                        "returnByValue": True,
                    }, timeout=4)
                except Exception:
                    break
                time.sleep(0.45)
            raw = send_chrome_command(page["webSocketDebuggerUrl"], "Runtime.evaluate", {
                "expression": PRODUCT_HUNT_DETAIL_JS,
                "returnByValue": True,
                "awaitPromise": True,
            }, timeout=15).get("result", {}).get("result", {}).get("value")
            detail = json.loads(raw) if isinstance(raw, str) else (raw or {})
            if detail.get("ok"):
                apply_product_hunt_detail_to_post(post, detail)
                # 评价在 /products/<slug>/reviews 子页
                try:
                    reviews_url = url.rstrip("/") + "/reviews"
                    # 评价子页在主标签里经常只渲染出空白壳（客户端路由 + 复用 tab），改开新标签抓
                    reviews_tab = open_chrome_tab(reviews_url, timeout=20)
                    marker = False
                    review_detail = {}
                    try:
                        tab_ws = reviews_tab.get("webSocketDebuggerUrl")
                        marker_expr = ("(() => { const t = document.body.innerText || ''; "
                                       "return t.indexOf('Other Reviews') >= 0 || t.indexOf('No reviews yet') >= 0; })()")
                        for _ in range(30):
                            try:
                                marker = send_chrome_command(tab_ws, "Runtime.evaluate", {
                                    "expression": marker_expr,
                                    "returnByValue": True,
                                }, timeout=4).get("result", {}).get("result", {}).get("value")
                            except Exception:
                                marker = False
                            if marker:
                                break
                            time.sleep(0.4)
                        time.sleep(0.3)
                        raw_reviews = send_chrome_command(tab_ws, "Runtime.evaluate", {
                            "expression": PRODUCT_HUNT_REVIEWS_JS,
                            "returnByValue": True,
                            "awaitPromise": True,
                        }, timeout=12).get("result", {}).get("result", {}).get("value")
                        review_detail = json.loads(raw_reviews) if isinstance(raw_reviews, str) else (raw_reviews or {})
                    finally:
                        try:
                            urllib.request.urlopen(
                                "http://127.0.0.1:%d/json/close/%s" % (
                                    CHROME_REMOTE_DEBUGGING_PORT, reviews_tab.get("id")),
                                timeout=5,
                            ).read()
                        except Exception:
                            pass
                    review_list = []
                    for item in review_detail.get("reviews") or []:
                        if not isinstance(item, dict):
                            continue
                        text = _clean_discovery_text(item.get("text"), 2000)
                        if not text:
                            continue
                        review_list.append({
                            "author": _clean_discovery_text(item.get("author"), 80),
                            "tags": _clean_discovery_string_list(item.get("tags"), limit=8, text_limit=40),
                            "text": text,
                            "rating": item.get("rating") if isinstance(item.get("rating"), (int, float)) else None,
                        })
                    if review_list:
                        post["review_list"] = review_list[:15]
                    if isinstance(review_detail.get("rating"), (int, float)) and not post.get("rating"):
                        post["rating"] = review_detail["rating"]
                    if isinstance(review_detail.get("review_total"), int) and not post.get("reviews"):
                        post["reviews"] = review_detail["review_total"]
                    detail["reviews_info"] = {
                        "marker": bool(marker),
                        "count": len(review_list),
                        "debug": review_detail.get("debug"),
                    }
                except Exception as review_exc:
                    app_log("warn", "discovery.product_hunt_reviews_failed", url=url, error=str(review_exc)[:160])
            items.append({"rank": post.get("rank"), "url": url, "detail": detail})
            app_log("info", "discovery.product_hunt_detail_done", rank=post.get("rank"), url=url,
                    ok=bool(detail.get("ok")), gallery=len(detail.get("media_items") or []))
        except Exception as exc:
            error = str(exc)[:220]
            items.append({"rank": post.get("rank"), "url": url, "detail": {"ok": False, "error": error}})
            app_log("warn", "discovery.product_hunt_detail_failed", rank=post.get("rank"), url=url, error=error)
        finally:
            wait_for_post_rate_limit()

    if original_url:
        try:
            navigate_chrome_page(page, original_url)
            wait_for_discovery_page_ready(page, original_url, timeout=6)
        except Exception:
            pass
    return {"ok": True, "count": len(items), "items": items}


def enrich_x_post_details(page, posts, limit=10, risk_level="balanced", browser_mode="headed"):
    candidates = []
    for idx, item in enumerate(posts or []):
        if not isinstance(item, dict) or item.get("detail_fetched"):
            continue
        url = item.get("url") or ""
        if not url or ("x.com/" not in url and "twitter.com/" not in url):
            continue
        candidates.append((idx, item, url))
        if len(candidates) >= max(0, int(limit or 0)):
            break
    if not candidates:
        return {"ok": True, "count": 0, "items": [], "skipped": True}

    original_url = ""
    try:
        original_url = discovery_page_state(page).get("url") or ""
    except Exception:
        original_url = ""

    items = []
    headless = str(browser_mode or "").strip().lower() == "headless"
    for idx, post, url in candidates:
        detail = {"ok": False, "url": url}
        error_text = ""
        for attempt in range(2):
            try:
                detail = _x_fetch_post_detail(page, url, risk_level=risk_level, headless=headless)
            except Exception as exc:
                error_text = str(exc)[:220]
                detail = {"ok": False, "url": url, "error": error_text}
            if detail.get("ok"):
                break
            if attempt == 0:
                # SPA 偶发首屏没渲染出来：退回发现流、歇一秒再进一次
                try:
                    navigate_chrome_page(page, PLATFORM_DISCOVERY_URLS.get("x") or "https://x.com/explore")
                except Exception:
                    pass
                time.sleep(1.4)
        if detail.get("ok"):
            apply_x_detail_to_post(post, detail)
        items.append({"rank": post.get("rank"), "url": url, "detail": detail})
        if detail.get("ok"):
            app_log("info", "discovery.x_detail_done", rank=post.get("rank"), url=url,
                    comments=len(detail.get("comment_list") or []))
        else:
            app_log("warn", "discovery.x_detail_failed", rank=post.get("rank"), url=url,
                    error=detail.get("error") or error_text or "ok_false")
        wait_for_post_rate_limit()

    if original_url:
        try:
            navigate_chrome_page(page, original_url)
            wait_for_discovery_page_ready(page, original_url, timeout=6)
        except Exception:
            pass
    return {"ok": True, "count": len(items), "items": items}


def enrich_instagram_post_details(page, posts, limit=10, risk_level="balanced", browser_mode="headed"):
    """打开帖子详情页读 og 标签，补齐文案/作者/点赞/评论/时间/封面。"""
    candidates = []
    for idx, item in enumerate(posts or []):
        if not isinstance(item, dict) or item.get("detail_fetched"):
            continue
        url = item.get("url") or ""
        if not url or "instagram.com/" not in url:
            continue
        if not _instagram_post_needs_detail(item):
            continue
        candidates.append((idx, item, url))
        if len(candidates) >= max(0, int(limit or 0)):
            break
    if not candidates:
        return {"ok": True, "count": 0, "items": [], "skipped": True}

    original_url = ""
    try:
        original_url = discovery_page_state(page).get("url") or ""
    except Exception:
        original_url = ""

    items = []
    headless = str(browser_mode or "").strip().lower() == "headless"
    for idx, post, url in candidates:
        detail = {"ok": False, "url": url}
        try:
            navigate_chrome_page(page, url)
            wait_for_discovery_page_ready(page, url, timeout=8 if headless else 12)
            if not headless:
                human_pause(risk_level, "step_pause")
            # 评论/互动数在客户端异步渲染，等 main 真正有内容再抓
            for _ in range(18):
                try:
                    ready_raw = send_chrome_command(page["webSocketDebuggerUrl"], "Runtime.evaluate", {
                        "expression": "(() => { const m = document.querySelector('main'); "
                                      "return Boolean(m && m.innerText && m.innerText.length > 200); })()",
                        "returnByValue": True,
                    }, timeout=6).get("result", {}).get("result", {}).get("value")
                except Exception:
                    ready_raw = False
                if ready_raw:
                    break
                time.sleep(0.35)
            # 评论区懒加载：往下滚 2 次，把首屏之外的评论带出来
            for _ in range(2):
                try:
                    send_chrome_command(page["webSocketDebuggerUrl"], "Runtime.evaluate", {
                        "expression": INSTAGRAM_COMMENT_SCROLL_JS,
                        "returnByValue": True,
                    }, timeout=6)
                except Exception:
                    break
                time.sleep(0.45)
            raw = send_chrome_command(page["webSocketDebuggerUrl"], "Runtime.evaluate", {
                "expression": INSTAGRAM_DETAIL_JS,
                "returnByValue": True,
                "awaitPromise": True,
            }, timeout=12).get("result", {}).get("result", {}).get("value")
            detail = json.loads(raw) if isinstance(raw, str) else (raw or {})
            if detail.get("ok"):
                apply_instagram_detail_to_post(post, detail)
            items.append({"rank": post.get("rank"), "url": url, "detail": detail})
            app_log("info", "discovery.instagram_detail_done", rank=post.get("rank"), url=url,
                    ok=bool(detail.get("ok")), text_len=len(post.get("source_text") or ""))
        except Exception as exc:
            error = str(exc)[:220]
            items.append({"rank": post.get("rank"), "url": url, "detail": {"ok": False, "error": error}})
            app_log("warn", "discovery.instagram_detail_failed", rank=post.get("rank"), url=url, error=error)
        finally:
            wait_for_post_rate_limit()

    if original_url:
        try:
            navigate_chrome_page(page, original_url)
            wait_for_discovery_page_ready(page, original_url, timeout=6)
        except Exception:
            pass
    return {"ok": True, "count": len(items), "items": items}


XHS_DETAIL_SIGNAL_JS = r"""
(() => {
  const clean = (v) => String(v || '').replace(/\u00a0/g, ' ').replace(/\s+/g, ' ').trim();
  const num = (v) => {
    const raw = clean(v).replace(/,/g, '');
    const m = raw.match(/(-?\d+(?:\.\d+)?)\s*([kKmMwW万亿]?)/);
    if (!m) return null;
    let n = parseFloat(m[1]);
    const u = m[2] || '';
    if (/k/i.test(u)) n *= 1000;
    if (/m/i.test(u)) n *= 1000000;
    if (/w/i.test(u) || u === '万') n *= 10000;
    if (u === '亿') n *= 100000000;
    return Number.isFinite(n) ? Math.round(n) : null;
  };
  // .like-wrapper 在评论项里也存在（评论点赞），只能取笔记互动栏 .buttons 内的
  const bar = document.querySelector('.buttons.engage-bar-style')
    || document.querySelector('.engage-bar .buttons')
    || document.querySelector('.interactions .buttons');
  const pick = (cls) => {
    if (!bar) return null;
    const el = bar.querySelector(cls + ' .count');
    return el ? num(el.innerText || el.textContent) : null;
  };
  const commentsRoot = document.querySelector('.comments-el') || document.querySelector('.comments-container');
  const commentsText = clean((commentsRoot && commentsRoot.innerText) || '');
  const totalMatch = commentsText.match(/共\s*([\d.,]+[万wkK]?)\s*条评论/);
  const noteEl = document.querySelector('#noteContainer')
    || document.querySelector('[class*="note-content" i]')
    || document.querySelector('[class*="detail" i]');
  const head = clean((document.body && document.body.innerText) || '').slice(0, 2000);
  return {
    like: pick('.like-wrapper'),
    collect: pick('.collect-wrapper'),
    comment: pick('.chat-wrapper'),
    comment_total: totalMatch ? num(totalMatch[1]) : null,
    comment_items: document.querySelectorAll('.comment-item').length,
    comment_root: Boolean(commentsRoot),
    note_len: clean((noteEl && noteEl.innerText) || '').length,
    login_wall: /扫码登录|手机号登录|登录后查看|登录后推荐/.test(head),
    unavailable: /当前笔记暂时无法浏览|你访问的页面不见了/.test(head),
  };
})()
"""


def _xhs_detail_signals(page):
    """读一次小红书详情页的渲染进度（结构信号，不做全量抓取）。"""
    try:
        value = send_chrome_command(page["webSocketDebuggerUrl"], "Runtime.evaluate", {
            "expression": XHS_DETAIL_SIGNAL_JS,
            "returnByValue": True,
            "awaitPromise": True,
        }, timeout=8).get("result", {}).get("result", {}).get("value")
    except Exception:
        return {}
    return value if isinstance(value, dict) else {}


def wait_for_xhs_detail_ready(page, timeout=24, poll=0.45):
    """
    等小红书笔记详情页真正渲染出来再返回：互动数字、评论区、正文三者齐了才算就绪。

    背景（2026-11-07 实测）：readyState=interactive 出现在约 1.1s，而互动数字 1.9s、
    评论列表 2.3s 才有；原先「小红书|赞|评论」这种全页文本信号在 1.1s 就命中（页面到处都有
    「小红书」字样），等于没等，于是点赞读成评论点赞、评论列表为空、评论总数拿不到。

    参数:
        page: Chrome DevTools 页面元信息。
        timeout: 最长等待秒数（慢网下自动用满，快网下拿到就返回）。
        poll: 轮询间隔。

    返回值:
        (signals, ready, waited_seconds)；ready=False 表示等到超时仍不完整。
    """
    started = time.time()
    deadline = started + max(4.0, float(timeout or 24))
    last = {}
    prev_key = None
    while True:
        snap = _xhs_detail_signals(page)
        if snap:
            last = snap
            # 被墙/不可见时没必要继续等
            if snap.get("unavailable") or snap.get("login_wall"):
                return last, True, time.time() - started
            key = (
                snap.get("like"), snap.get("collect"), snap.get("comment"),
                snap.get("comment_total"), min(int(snap.get("comment_items") or 0), 20),
                snap.get("note_len"),
            )
            ready = (
                snap.get("like") is not None
                and (snap.get("comment_total") is not None or int(snap.get("comment_items") or 0) > 0)
                and int(snap.get("note_len") or 0) > 120
            )
            # 连续两次采样一致才算稳定，避免数字还在往上跳时抓到中间值
            if ready and key == prev_key:
                return last, True, time.time() - started
            prev_key = key if ready else None
        if time.time() >= deadline:
            return last, False, time.time() - started
        time.sleep(poll)


def enrich_xiaohongshu_post_details(page, posts, limit=10, risk_level="balanced", browser_mode="headed", restore=True):
    candidates = []
    for idx, item in enumerate(posts or []):
        url = (item or {}).get("url") or ""
        if not url or "xiaohongshu.com/" not in url:
            continue
        candidates.append((idx, item, url))
        if len(candidates) >= max(0, int(limit or 0)):
            break
    if not candidates:
        return {"ok": True, "count": 0, "items": [], "skipped": True}

    original_state = {}
    try:
        original_state = discovery_page_state(page)
    except Exception:
        original_state = {}

    expression = r"""
(() => {
  const clean = (value) => String(value || '').replace(/\u00a0/g, ' ').replace(/[ \t\r\f\v]+/g, ' ').replace(/\n\s+/g, '\n').trim();
  const visible = (el) => {
    if (!el) return false;
    const r = el.getBoundingClientRect();
    const s = getComputedStyle(el);
    return r.width > 8 && r.height > 8 && s.display !== 'none' && s.visibility !== 'hidden';
  };
  const absUrl = (href) => {
    try { return href ? new URL(href, location.href).href : ''; } catch (_) { return href || ''; }
  };
  const parseNum = (value) => {
    const raw = clean(value).replace(/,/g, '');
    const m = raw.match(/(-?\d+(?:\.\d+)?)\s*([kKmMwW万亿千]?)/);
    if (!m) return null;
    let n = parseFloat(m[1]);
    const u = m[2] || '';
    if (/k/i.test(u) || u === '千') n *= 1000;
    if (/m/i.test(u)) n *= 1000000;
    if (/w/i.test(u) || u === '万') n *= 10000;
    if (u === '亿') n *= 100000000;
    return Number.isFinite(n) ? Math.round(n) : null;
  };
  const textOf = (el) => clean([
    el && (el.innerText || el.textContent),
    el && el.getAttribute && el.getAttribute('aria-label'),
    el && el.getAttribute && el.getAttribute('title'),
    el && el.title,
  ].filter(Boolean).join(' '));
  const firstText = (selectors) => {
    for (const selector of selectors) {
      const el = document.querySelector(selector);
      const text = textOf(el);
      if (text) return text;
    }
    return '';
  };
  const firstHref = (selectors) => {
    for (const selector of selectors) {
      const el = document.querySelector(selector);
      const href = el && (el.href || el.getAttribute('href'));
      if (href) return absUrl(href);
    }
    return '';
  };
  const metric = (text, names) => {
    for (const name of names) {
      const patterns = [
        new RegExp('([\\\\d.,]+[kKmMwW万亿]?)\\\\s*' + name, 'i'),
        new RegExp(name + '\\\\s*([\\\\d.,]+[kKmMwW万亿]?)', 'i'),
      ];
      for (const pattern of patterns) {
        const m = clean(text).match(pattern);
        if (m) {
          const n = parseNum(m[1]);
          if (n !== null) return n;
        }
      }
    }
    return null;
  };
  const meta = (...names) => {
    for (const name of names) {
      const el = document.querySelector(`meta[property="${name}"], meta[name="${name}"]`);
      const value = clean(el && el.getAttribute('content'));
      if (value) return value;
    }
    return '';
  };
	  const root = document.querySelector('[class*="note" i], [class*="detail" i], article, main') || document.body;
	  const allText = clean(root.innerText || root.textContent || document.body.innerText || '');
	  // 互动栏精确取数：.like-wrapper 在评论项里也存在（那是评论点赞，实测会把 2863 读成 51），
	  // 必须限定在笔记互动栏 .buttons 作用域内；.buttons 的文本顺序是「赞 收藏 评论」
	  const engageBar = document.querySelector('.buttons.engage-bar-style')
	    || document.querySelector('.engage-bar .buttons')
	    || document.querySelector('.interactions .buttons');
	  const pickCount = (cls) => {
	    if (!engageBar) return null;
	    const el = engageBar.querySelector(cls + ' .count');
	    return el ? parseNum(el.innerText || el.textContent) : null;
	  };
	  const likeCount = pickCount('.like-wrapper');
	  const collectCount = pickCount('.collect-wrapper');
	  const commentCount = pickCount('.chat-wrapper');
	  // 评论区根节点的「共 N 条评论」比互动栏计数更权威，也是判断评论区是否渲染的依据
	  const commentsRootEl = document.querySelector('.comments-el') || document.querySelector('.comments-container');
	  const commentsBlob = clean((commentsRootEl && commentsRootEl.innerText) || '');
	  const totalMatch = commentsBlob.match(/共\s*([\d.,]+[万wkK]?)\s*条评论/);
	  const commentTotal = totalMatch ? parseNum(totalMatch[1]) : null;
	  // 登录弹窗里也有 class 带 title 的节点，优先取笔记自己的标题，并过滤掉登录文案
	  const rawTitle = firstText(['#detail-title', '[class*="note-title" i]', '[class*="noteTitle" i]', '[class*="title" i]', 'h1', 'h2'])
	    || meta('og:title', 'twitter:title') || document.title;
	  const title = /手机号登录|扫码登录|验证码登录|登录后查看|登录后推荐|小红书如何扫码|新用户可直接登录/.test(rawTitle) ? '' : rawTitle;
	  const author = firstText(['[class*="author" i]', '[class*="username" i]', '[class*="nickname" i]', 'a[href*="/user/profile/"]']);
	  const authorUrl = firstHref(['a[href*="/user/profile/"]', 'a[href*="/user/"]']);
	  const content = firstText(['[class*="desc" i]', '[class*="content" i]', '[class*="note-text" i]', 'article']) || allText;
	  const blocked = /当前笔记暂时无法浏览|请打开小红书App扫码查看|小红书如何扫码|返回首页/.test([title, content, allText].join(' '));
	  const tags = (content.match(/#[^\s#，。,.!?！？:：;；]{2,40}/g) || []).map(tag => tag.replace(/^#/, '')).slice(0, 12);
  const mediaItems = [];
  const add = (item) => {
    if (!item || !item.url) return;
    const key = item.type + '|' + item.url;
    if (mediaItems.some(v => (v.type + '|' + v.url) === key)) return;
    mediaItems.push(item);
  };
  // 只取笔记自己的图床容器，整页 img 会把评论头像/相关推荐都算进来
  const mediaRoot = document.querySelector('.media-container, .swiper') || document.querySelector('#noteContainer') || root;
  Array.from(mediaRoot.querySelectorAll('img')).filter(visible).slice(0, 14).forEach(img => {
    const r = img.getBoundingClientRect();
    const src = img.currentSrc || img.src || img.getAttribute('src') || '';
    if (!src || r.width < 80 || r.height < 80 || /^data:image\/gif/i.test(src)) return;
    if (/avatar|fe-static/i.test(String(img.className) + ' ' + src)) return;
    add({type:'image', url:absUrl(src), alt:clean(img.alt || img.title || img.getAttribute('aria-label')), width:Math.round(r.width), height:Math.round(r.height)});
  });
  Array.from(mediaRoot.querySelectorAll('video')).filter(visible).slice(0, 4).forEach(video => {
    const r = video.getBoundingClientRect();
    const src = video.currentSrc || video.src || (video.querySelector('source') && video.querySelector('source').src) || video.poster || '';
    if (!src || r.width < 80 || r.height < 80) return;
    add({type:'video', url:absUrl(src), poster: video.poster ? absUrl(video.poster) : '', alt:clean(video.getAttribute('aria-label') || video.title), width:Math.round(r.width), height:Math.round(r.height)});
  });
	  // 评论区：匿名也能读到已渲染的前 20 条
	  // 评论项的 .info 形如「4小时前江苏 51 7」= 时间地区 + 点赞数 + 回复数，中间没有分隔符，
	  // 所以按「纯数字段」拆开：数字段给 likes/replies，其余拼回时间地区
	  const comments = Array.from(document.querySelectorAll('.comment-item')).slice(0, 20).map(item => {
	    const authorEl = item.querySelector('.author a, .author .name, .author');
	    const contentEl = item.querySelector('.content, .note-text');
	    const avatarEl = item.querySelector('.avatar img');
	    const infoText = clean((item.querySelector('.info') || {}).innerText || '');
	    const segs = infoText.split(/\s+/).filter(Boolean);
	    // 点赞/回复数超过 10 会渲染成「10+」、过千渲染成「1千+」，都算数字段
	    const isNum = (s) => /^[\d.,]+[千kKmMwW万亿]?\+?$/.test(s);
	    // .info 里没点赞数时会渲染「赞」「回复」这些按钮文案，它们不是时间地区
	    const isButtonWord = (s) => /^(赞|已赞|回复|分享|收藏|举报|删除|展开)$/.test(s);
	    const metricNums = segs.filter(isNum).map(s => parseNum(s)).filter(n => n !== null);
	    return {
	      author: clean((authorEl || {}).innerText || '').replace(/\s*(作者|楼主)$/, ''),
	      author_url: (item.querySelector('a[href*="/user/profile/"]') || {}).href || '',
	      avatar: avatarEl ? (avatarEl.src || avatarEl.currentSrc || '') : '',
	      text: clean((contentEl || {}).innerText || '').slice(0, 800),
	      likes: metricNums.length ? metricNums[0] : null,
	      replies: metricNums.length > 1 ? metricNums[1] : 0,
	      created_at: segs.filter(s => !isNum(s) && !isButtonWord(s)).join(' '),
	      depth: /comment-item-sub/.test(String(item.className)) ? 1 : 0
	    };
	  }).filter(c => c.text);
	  return {
	    comment_list: comments,
	    ok: !blocked && Boolean(title || content || mediaItems.length),
	    blocked,
	    title: clean(title).replace(/\s*-\s*小红书.*$/i, '').slice(0, 180),
    url: location.href,
    community: '小红书',
    author,
    author_url: authorUrl,
    score: likeCount !== null ? likeCount : metric(allText, ['赞', '点赞', '喜欢']),
    collects: collectCount,
    comments: commentTotal !== null ? commentTotal
      : (commentCount !== null ? commentCount : metric(allText, ['评论', '回复'])),
    shares: metric(allText, ['分享', '转发']),
    reads: metric(allText, ['浏览', '阅读']),
    source_text: clean(content).slice(0, 5000),
    raw_text: clean(allText).slice(0, 5000),
    post_tags: tags,
    media_items: mediaItems.slice(0, 8),
  };
})()
"""

    items = []
    headless = str(browser_mode or "").strip().lower() == "headless"
    detail_timeout = 24 if headless else 32
    for idx, post, url in candidates:
        detail = {"ok": False, "url": url}
        signals = {}
        try:
            navigate_chrome_page(page, url)
            wait_for_discovery_page_ready(page, url, timeout=12 if headless else 16)
            if _xhs_rate_limited(page):
                # 被限流时先歇一会儿再来一次，别硬刷
                app_log("warn", "discovery.xhs_rate_limited", url=url[:120])
                time.sleep(25)
                navigate_chrome_page(page, url)
                wait_for_discovery_page_ready(page, url, timeout=16)
            # 等互动数字 + 评论区 + 正文真的渲染出来（原先的文本信号 1.1s 就假命中）
            signals, ready, waited = wait_for_xhs_detail_ready(page, timeout=detail_timeout)
            if not ready and int(signals.get("comment_total") or 0) > 0 and not int(signals.get("comment_items") or 0):
                # 知道有评论但一条都没渲染：轻滚一下触发懒加载，只补一次
                try:
                    send_chrome_command(page["webSocketDebuggerUrl"], "Runtime.evaluate", {
                        "expression": "(() => { window.scrollBy(0, 420); return true; })()",
                        "returnByValue": True,
                    }, timeout=6)
                except Exception:
                    pass
                signals, ready, waited2 = wait_for_xhs_detail_ready(page, timeout=8)
                waited += waited2
            app_log("info", "discovery.xhs_detail_ready", rank=post.get("rank"), url=url[:120],
                    ready=ready, waited=round(waited, 1), like=signals.get("like"),
                    comments_total=signals.get("comment_total"), comment_items=signals.get("comment_items"))
            if not headless:
                human_pause(risk_level, "step_pause")
            value = send_chrome_command(page["webSocketDebuggerUrl"], "Runtime.evaluate", {
                "expression": expression,
                "returnByValue": True,
                "awaitPromise": True,
            }, timeout=20).get("result", {}).get("result", {}).get("value") or {}
            detail = value if isinstance(value, dict) else {"ok": False, "url": url}
            # 抓取瞬间被抢跑的字段，用等待阶段已经拿到的结构信号兜底
            for src_key, dst_key in (("like", "score"), ("comment_total", "comments"), ("comment", "comments")):
                if not isinstance(detail.get(dst_key), int) and isinstance(signals.get(src_key), int):
                    detail[dst_key] = signals[src_key]
            if detail.get("ok"):
                title = _clean_discovery_text(detail.get("title"), 180)
                if title:
                    post["title"] = title
                for key in ("score", "comments", "shares", "reads"):
                    if isinstance(detail.get(key), int):
                        post[key] = detail.get(key)
                for key in ("community", "author", "author_url"):
                    text = _clean_discovery_text(detail.get(key), 500 if key == "author_url" else 120)
                    if text:
                        post[key] = text
                source_text = _clean_discovery_source_text(detail.get("source_text"), 5000)
                if source_text:
                    post["source_text"] = source_text
                    post["snippet"] = _clean_discovery_text(source_text, 500)
                raw_text = _clean_discovery_text(detail.get("raw_text"), 5000)
                if raw_text and len(raw_text) > len(post.get("raw_text") or ""):
                    post["raw_text"] = raw_text
                tags = _clean_discovery_string_list(detail.get("post_tags"), limit=12, text_limit=60)
                if tags:
                    post["post_tags"] = tags
                media_items = _clean_discovery_media_items(detail.get("media_items"), limit=8)
                if media_items:
                    post["media_items"] = media_items
                comment_list = _clean_discovery_comment_list(detail.get("comment_list"), limit=20)
                if comment_list:
                    post["comment_list"] = comment_list
                post["detail_fetched"] = True
            items.append({"rank": post.get("rank"), "url": url, "detail": detail})
            app_log("info", "discovery.xiaohongshu_detail_done", rank=post.get("rank"), url=url, ok=bool(detail.get("ok")),
                    text_len=len(post.get("source_text") or ""), comments=len(detail.get("comment_list") or []))
        except Exception as exc:
            error = str(exc)[:220]
            items.append({"rank": post.get("rank"), "url": url, "detail": {"ok": False, "error": error}})
            app_log("warn", "discovery.xiaohongshu_detail_failed", rank=post.get("rank"), url=url, error=error)
        finally:
            wait_for_post_rate_limit()

    original_url = original_state.get("url") or PLATFORM_DISCOVERY_URLS.get("xiaohongshu")
    if restore:
        try:
            if original_url:
                navigate_chrome_page(page, original_url)
                wait_for_discovery_page_ready(page, original_url, timeout=6)
        except Exception:
            pass
    return {"ok": True, "count": len(items), "items": items}


def enrich_bilibili_post_details(page, posts, limit=10, risk_level="balanced", browser_mode="headed", restore=True):
    """B 站视频详情：标题/简介/播放/点赞/投币/收藏/UP 主 + 评论区（走站内 reply 接口）。"""
    candidates = []
    for idx, item in enumerate(posts or []):
        url = (item or {}).get("url") or ""
        if not url or "bilibili.com/video/" not in url:
            continue
        candidates.append((idx, item, url))
        if len(candidates) >= max(0, int(limit or 0)):
            break
    if not candidates:
        return {"ok": True, "count": 0, "items": [], "skipped": True}

    original_state = {}
    try:
        original_state = discovery_page_state(page)
    except Exception:
        original_state = {}

    expression = r"""
(async () => {
  const clean = (value) => String(value || '').replace(/\s+/g, ' ').trim();
  const num = (text) => {
    const m = clean(text).match(/(-?\d+(?:\.\d+)?)\s*([kKmMwW万亿]?)/);
    if (!m) return null;
    let n = parseFloat(m[1]);
    const u = m[2] || '';
    if (/k/i.test(u)) n *= 1000;
    if (/m/i.test(u)) n *= 1000000;
    if (/w/i.test(u) || u === '万') n *= 10000;
    if (u === '亿') n *= 100000000;
    return Math.round(n);
  };
  const q = (selector) => document.querySelector(selector);
  const title = clean((q('h1') || {}).innerText || document.title.replace(/_哔哩哔哩.*$/, ''));
  const desc = clean((q('.desc-info-text, .basic-desc-info') || {}).innerText);
  const upEl = q('a.up-name, .up-name, .username');
  const state = window.__INITIAL_STATE__ || {};
  const aid = (state.videoData && state.videoData.aid) || state.aid || null;
  let commentList = [];
  let commentTotal = null;
  if (aid) {
    try {
      const resp = await fetch('https://api.bilibili.com/x/v2/reply?type=1&oid=' + aid + '&pn=1&ps=20&sort=2', {credentials: 'include'});
      const payload = await resp.json();
      const data = payload.data || {};
      commentTotal = (data.page && data.page.count) || null;
      commentList = (data.replies || []).map((item) => ({
        author: (item.member && item.member.uname) || '',
        author_url: (item.member && item.member.mid) ? ('https://space.bilibili.com/' + item.member.mid) : '',
        avatar: (item.member && item.member.avatar) || '',
        text: clean((item.content && item.content.message) || '').slice(0, 800),
        likes: item.like || 0,
        replies: item.rcount || 0,
        depth: 0,
        created_at: item.ctime ? new Date(item.ctime * 1000).toISOString().slice(0, 16).replace('T', ' ') : ''
      })).filter((c) => c.text);
    } catch (err) {}
  }
  return {
    ok: Boolean(title || desc),
    title: title,
    source_text: desc,
    raw_text: clean(title + ' ' + desc),
    author: clean((upEl || {}).innerText || ''),
    author_url: (upEl && upEl.href) || '',
    created_at: clean((q('.pubdate-ip-text, .pubdate') || {}).innerText || ''),
    score: num((q('.view-text') || {}).innerText),
    reads: num((q('.view-text') || {}).innerText),
    comments: commentTotal,
    likes: num((q('.video-like-info') || {}).innerText),
    coins: num((q('.video-coin-info') || {}).innerText),
    favorites: num((q('.video-fav-info') || {}).innerText),
    shares: num((q('.video-share-info') || {}).innerText),
    danmaku: num((q('.dm-text') || {}).innerText),
    community: 'B站',
    comment_list: commentList
  };
})()
"""

    items = []
    headless = str(browser_mode or "").strip().lower() == "headless"
    for idx, post, url in candidates:
        detail = {"ok": False, "url": url}
        try:
            navigate_chrome_page(page, url)
            wait_for_discovery_page_ready(page, url, timeout=10 if headless else 14)
            wait_for_discovery_text_signal(page, "哔哩哔哩|播放|弹幕|评论", timeout=4 if headless else 6)
            if not headless:
                human_pause(risk_level, "step_pause")
            value = send_chrome_command(page["webSocketDebuggerUrl"], "Runtime.evaluate", {
                "expression": expression,
                "returnByValue": True,
                "awaitPromise": True,
            }, timeout=25).get("result", {}).get("result", {}).get("value") or {}
            detail = value if isinstance(value, dict) else {"ok": False, "url": url}
            if detail.get("ok"):
                title = _clean_discovery_text(detail.get("title"), 180)
                if title:
                    post["title"] = title
                for key in ("score", "comments", "shares", "reads", "likes", "coins", "favorites", "danmaku"):
                    if isinstance(detail.get(key), int):
                        post[key] = detail.get(key)
                for key in ("community", "author", "author_url", "created_at"):
                    text = _clean_discovery_text(detail.get(key), 500 if key == "author_url" else 120)
                    if text:
                        post[key] = text
                source_text = _clean_discovery_source_text(detail.get("source_text"), 5000)
                if source_text:
                    post["source_text"] = source_text
                    post["snippet"] = _clean_discovery_text(source_text, 500)
                raw_text = _clean_discovery_text(detail.get("raw_text"), 5000)
                if raw_text and len(raw_text) > len(post.get("raw_text") or ""):
                    post["raw_text"] = raw_text
                comment_list = _clean_discovery_comment_list(detail.get("comment_list"), limit=20)
                if comment_list:
                    post["comment_list"] = comment_list
                post["detail_fetched"] = True
            items.append({"rank": post.get("rank"), "url": url, "detail": detail})
            app_log("info", "discovery.bilibili_detail_done", rank=post.get("rank"), url=url,
                    ok=bool(detail.get("ok")), comments=len(detail.get("comment_list") or []))
        except Exception as exc:
            error = str(exc)[:220]
            items.append({"rank": post.get("rank"), "url": url, "detail": {"ok": False, "error": error}})
            app_log("warn", "discovery.bilibili_detail_failed", rank=post.get("rank"), url=url, error=error)
        finally:
            wait_for_post_rate_limit()

    original_url = original_state.get("url") or PLATFORM_DISCOVERY_URLS.get("bilibili")
    if restore:
        try:
            if original_url:
                navigate_chrome_page(page, original_url)
                wait_for_discovery_page_ready(page, original_url, timeout=6)
        except Exception:
            pass
    return {"ok": True, "count": len(items), "items": items}


def enrich_weixin_article_details(page, posts, limit=10, risk_level="balanced", browser_mode="headed"):
    candidates = []
    for idx, item in enumerate(posts or []):
        url = (item or {}).get("url") or ""
        if not url or not ("mp.weixin.qq.com/" in url or "weixin.sogou.com/" in url):
            continue
        candidates.append((idx, item, url))
        if len(candidates) >= max(0, int(limit or 0)):
            break
    if not candidates:
        return {"ok": True, "count": 0, "items": [], "skipped": True}

    original_state = {}
    try:
        original_state = discovery_page_state(page)
    except Exception:
        original_state = {}

    expression = r"""
(() => {
  const clean = (value) => String(value || '').replace(/\u00a0/g, ' ').replace(/[ \t\r\f\v]+/g, ' ').replace(/\n\s+/g, '\n').trim();
  const visible = (el) => {
    if (!el) return false;
    const r = el.getBoundingClientRect();
    const s = getComputedStyle(el);
    return r.width > 8 && r.height > 8 && s.display !== 'none' && s.visibility !== 'hidden';
  };
  const absUrl = (href) => {
    try { return href ? new URL(href, location.href).href : ''; } catch (_) { return href || ''; }
  };
  const meta = (...names) => {
    for (const name of names) {
      const el = document.querySelector(`meta[property="${name}"], meta[name="${name}"]`);
      const value = clean(el && el.getAttribute('content'));
      if (value) return value;
    }
    return '';
  };
  const firstText = (selectors) => {
    for (const selector of selectors) {
      const el = document.querySelector(selector);
      const text = clean(el && (el.innerText || el.textContent));
      if (text) return text;
    }
    return '';
  };
  const mediaItems = [];
  const add = (item) => {
    if (!item || !item.url) return;
    const key = item.type + '|' + item.url;
    if (mediaItems.some(v => (v.type + '|' + v.url) === key)) return;
    mediaItems.push(item);
  };
  const root = document.querySelector('#js_content, .rich_media_content, article') || document.body;
  Array.from(root.querySelectorAll('img')).filter(visible).slice(0, 16).forEach(img => {
    const r = img.getBoundingClientRect();
    const src = img.currentSrc || img.dataset.src || img.src || img.getAttribute('data-src') || img.getAttribute('src') || '';
    if (!src || r.width < 60 || r.height < 60 || /^data:image\/gif/i.test(src)) return;
    add({type:'image', url:absUrl(src), alt:clean(img.alt || img.title || img.getAttribute('aria-label')), width:Math.round(r.width), height:Math.round(r.height)});
  });
  Array.from(root.querySelectorAll('video')).filter(visible).slice(0, 4).forEach(video => {
    const r = video.getBoundingClientRect();
    const src = video.currentSrc || video.src || (video.querySelector('source') && video.querySelector('source').src) || video.poster || '';
    if (!src || r.width < 60 || r.height < 60) return;
    add({type:'video', url:absUrl(src), poster: video.poster ? absUrl(video.poster) : '', alt:clean(video.getAttribute('aria-label') || video.title), width:Math.round(r.width), height:Math.round(r.height)});
  });
  const title = firstText(['#activity-name', '.rich_media_title', 'h1']) || meta('og:title', 'twitter:title') || document.title;
  const author = firstText(['#js_name', '.rich_media_meta_text', '.account_nickname']) || meta('author');
  const publishTime = firstText(['#publish_time', '#js_publish_time', 'time', '[datetime]']);
  const body = clean(root.innerText || root.textContent || '');
  return {
    ok: Boolean(title || body || mediaItems.length),
    title: clean(title).replace(/\s*-\s*微信公众号.*$/i, '').slice(0, 180),
    url: location.href,
    community: '微信公众号',
    author: clean(author),
    author_domain: '公众号',
    created_at: clean(publishTime),
    source_text: body.slice(0, 5000),
    raw_text: body.slice(0, 5000),
    media_items: mediaItems.slice(0, 8),
  };
})()
"""

    items = []
    headless = str(browser_mode or "").strip().lower() == "headless"
    for idx, post, url in candidates:
        detail = {"ok": False, "url": url}
        try:
            navigate_chrome_page(page, url)
            wait_for_discovery_page_ready(page, url, timeout=10 if headless else 14)
            wait_for_discovery_text_signal(page, "微信|公众号|阅读|发表于|原创", timeout=4 if headless else 6)
            if not headless:
                human_pause(risk_level, "step_pause")
            value = send_chrome_command(page["webSocketDebuggerUrl"], "Runtime.evaluate", {
                "expression": expression,
                "returnByValue": True,
                "awaitPromise": True,
            }, timeout=12).get("result", {}).get("result", {}).get("value") or {}
            detail = value if isinstance(value, dict) else {"ok": False, "url": url}
            if detail.get("ok"):
                title = _clean_discovery_text(detail.get("title"), 180)
                if title:
                    post["title"] = title
                for key in ("community", "author", "author_domain", "created_at"):
                    text = _clean_discovery_text(detail.get(key), 120)
                    if text:
                        post[key] = text
                source_text = _clean_discovery_source_text(detail.get("source_text"), 5000)
                if source_text:
                    post["source_text"] = source_text
                    post["snippet"] = _clean_discovery_text(source_text, 500)
                raw_text = _clean_discovery_text(detail.get("raw_text"), 5000)
                if raw_text and len(raw_text) > len(post.get("raw_text") or ""):
                    post["raw_text"] = raw_text
                media_items = _clean_discovery_media_items(detail.get("media_items"), limit=8)
                if media_items:
                    post["media_items"] = media_items
                post["detail_fetched"] = True
            items.append({"rank": post.get("rank"), "url": url, "detail": detail})
            app_log("info", "discovery.weixin_detail_done", rank=post.get("rank"), url=url, ok=bool(detail.get("ok")), text_len=len(post.get("source_text") or ""))
        except Exception as exc:
            error = str(exc)[:220]
            items.append({"rank": post.get("rank"), "url": url, "detail": {"ok": False, "error": error}})
            app_log("warn", "discovery.weixin_detail_failed", rank=post.get("rank"), url=url, error=error)
        finally:
            wait_for_post_rate_limit()

    original_url = original_state.get("url") or PLATFORM_DISCOVERY_URLS.get("weixin")
    try:
        if original_url:
            navigate_chrome_page(page, original_url)
            wait_for_discovery_page_ready(page, original_url, timeout=6)
    except Exception:
        pass
    return {"ok": True, "count": len(items), "items": items}


def enrich_toutiao_post_details(page, posts, limit=10, risk_level="balanced", browser_mode="headed", fetch_author_profile=True):
    candidates = []
    for idx, item in enumerate(posts or []):
        url = (item or {}).get("url") or ""
        if not url or "toutiao.com/" not in url:
            continue
        candidates.append((idx, item, url))
        if len(candidates) >= max(0, int(limit or 0)):
            break
    if not candidates:
        return {"ok": True, "count": 0, "items": [], "skipped": True}

    original_state = {}
    try:
        original_state = discovery_page_state(page)
    except Exception:
        original_state = {}

    expression = r"""
(() => {
  const clean = (value) => String(value || '').replace(/\s+/g, ' ').trim();
  const badLabel = /(关注|粉丝|评论|点赞|赞|收藏|分享|举报|登录|注册|推荐|北京|视频|财经|科技|热点|国际|更多|搜索|消息|发布|首页|反馈|下载|顶部)/;
  const fieldWords = '(财经|科技|汽车|体育|娱乐|历史|军事|国际|教育|健康|美食|旅游|三农|社会|文化|科学|数码|情感|职场|房产|游戏|时尚|育儿|气象|法律|政务|传媒|新闻|生活|家居|心理|财经科技)';
  const parseNum = (value) => {
    const raw = clean(value).replace(/,/g, '');
    if (!raw) return null;
    const m = raw.match(/(-?\d+(?:\.\d+)?)\s*([kKmMwW万亿]?)/);
    if (!m) return null;
    let n = parseFloat(m[1]);
    const u = m[2] || '';
    if (/k/i.test(u)) n *= 1000;
    if (/m/i.test(u)) n *= 1000000;
    if (/w/i.test(u) || u === '万') n *= 10000;
    if (u === '亿') n *= 100000000;
    return Number.isFinite(n) ? Math.round(n) : null;
  };
  const firstNum = (...values) => {
    for (const value of values) {
      if (Number.isInteger(value)) return value;
    }
    return null;
  };
	  const metricFromText = (text, patterns) => {
	    const source = clean(text);
	    for (const pattern of patterns) {
	      const m = source.match(pattern);
	      if (m) {
	        const n = parseNum(m[1]);
	        if (n !== null) return n;
	      }
	    }
	    return null;
	  };
	  const countFromValue = (value) => {
	    if (Number.isInteger(value)) return value;
	    if (typeof value === 'number' && Number.isFinite(value)) return Math.round(value);
	    if (typeof value === 'string') return parseNum(value);
	    return null;
	  };
	  const looksLikeFollowerKey = (key) => {
	    const k = String(key || '').toLowerCase();
	    return /fans[_-]?(count|num|total)?/.test(k) ||
	      /follower(s)?[_-]?(count|num|total)?/.test(k) ||
	      /粉丝/.test(String(key || ''));
	  };
	  const findFollowerCount = (root) => {
	    const seen = new WeakSet();
	    const walk = (value, depth) => {
	      const direct = countFromValue(value);
	      if (direct !== null && depth === 0) return direct;
	      if (!value || typeof value !== 'object' || depth > 6 || seen.has(value)) return null;
	      seen.add(value);
	      const entries = Array.isArray(value) ? value.entries() : Object.entries(value);
	      let scanned = 0;
	      for (const [key, child] of entries) {
	        scanned += 1;
	        if (scanned > 220) break;
	        if (looksLikeFollowerKey(key)) {
	          const n = countFromValue(child);
	          if (n !== null) return n;
	        }
	        if (child && typeof child === 'object') {
	          const n = walk(child, depth + 1);
	          if (n !== null) return n;
	        }
	      }
	      return null;
	    };
	    try { return walk(root, 0); } catch (_) { return null; }
	  };
	  const followerCountFromScripts = () => {
	    const scriptText = Array.from(document.scripts || [])
	      .map(s => s && s.textContent || '')
	      .join('\n')
	      .slice(0, 1800000);
	    return metricFromText(scriptText, [
	      /["'](?:fans_count|fansCount|fans_num|fansNum|follower_count|followers_count|followerCount|followersCount)["']\s*:\s*["']?([\d.,]+[kKmMwW万亿]?)/i,
	      /(?:粉丝数|粉丝|fans_count|followers_count|followerCount|followersCount)[^0-9]{0,28}([\d.,]+[kKmMwW万亿]?)/i,
	    ]);
	  };
  const visible = (el) => {
    if (!el) return false;
    const r = el.getBoundingClientRect();
    const s = getComputedStyle(el);
    return r.width > 8 && r.height > 8 && s.display !== 'none' && s.visibility !== 'hidden';
  };
  const absUrl = (href) => {
    try { return href ? new URL(href, location.href).href : ''; } catch (_) { return href || ''; }
  };
  const textOf = (el) => clean([
    el && (el.innerText || el.textContent),
    el && el.getAttribute && el.getAttribute('aria-label'),
    el && el.getAttribute && el.getAttribute('title'),
    el && el.title,
  ].filter(Boolean).join(' '));
  const texts = (selector) => Array.from(document.querySelectorAll(selector))
    .filter(visible)
    .map(textOf)
    .filter(Boolean);
  const unique = (items, max) => {
    const seen = new Set();
    const out = [];
    for (const item of items) {
      const text = clean(item).replace(/^领域[:：]/, '').replace(/^#|#$/g, '');
      if (!text || seen.has(text)) continue;
      seen.add(text);
      out.push(text);
      if (out.length >= max) break;
    }
    return out;
  };
  const title = clean(document.querySelector('h1') && document.querySelector('h1').innerText);
  const bodyText = clean(document.body && (document.body.innerText || document.body.textContent));
  const blockText = (el) => {
    if (!el) return '';
    const direct = Array.from(el.querySelectorAll('p, [class*="paragraph"], [class*="article-content"], [class*="articleContent"], [class*="content-detail"], [class*="contentDetail"], [class*="weitoutiao-content"], [class*="micro-content"]'))
      .filter(visible)
      .map(node => clean(node.innerText || node.textContent))
      .filter(Boolean)
      .join('\n');
    return direct || clean(el.innerText || el.textContent || '');
  };
  const sourceStopPattern = /(查看全部\s*\d*\s*条评论|请先\s*登录\s*后发表评论|热门评论|全部评论|相关推荐|TA的热门作品|相关视频|更多精彩|最新评论|写下你的评论|发表评论|打开今日头条)/;
  const badSourceLine = /^(登录|注册|搜索|首页|推荐|关注|热榜|视频|图片|问答|发布|消息|反馈|下载|顶部|打开|查看全部.*评论|热门评论|全部评论|相关推荐|TA的热门作品|相关视频|更多精彩|最新评论|写评论|发表评论|回复|热评|置顶)$/;
  const cleanSourceText = (value) => {
    const seen = new Set();
    const out = [];
    const head = String(value || '').split(sourceStopPattern)[0] || '';
    head.split(/\n+/).forEach(line => {
      const text = clean(line);
      if (!text || text.length < 2) return;
      if (badSourceLine.test(text)) return;
      if (/^(赞|点赞|评论|收藏|分享|举报|阅读|浏览|播放|粉丝|关注者)\s*[\d.,万亿kKmMwW-]*$/.test(text)) return;
      if (/^[\d.,万亿kKmMwW]+\s*(赞|评论|收藏|分享|阅读|浏览|播放)$/.test(text)) return;
      if (/^(官方账号|官方帐号|已认证|认证|关注|已关注|粉丝\s*[\d.,万亿kKmMwW]+)$/.test(text)) return;
      if (text.length <= 28 && /(评论|收藏|分享|举报|点赞|关注|粉丝|认证|官方账号|官方帐号|相关推荐|热门评论)/.test(text)) return;
      const key = text.toLowerCase();
      if (seen.has(key)) return;
      seen.add(key);
      out.push(text);
    });
    return out.join('\n').trim();
  };
  const sourceTextFromDom = (() => {
    const selectors = [
      'article',
      '[class*="article-content"]',
      '[class*="articleContent"]',
      '[class*="content-detail"]',
      '[class*="contentDetail"]',
      '[class*="weitoutiao-content"]',
      '[class*="micro-content"]',
      '[class*="post-content"]',
      '[data-testid*="content"]'
    ];
    const candidates = [];
    for (const selector of selectors) {
      Array.from(document.querySelectorAll(selector)).filter(visible).forEach(el => {
        const text = cleanSourceText(blockText(el) || (el.innerText || el.textContent || ''));
        if (!text) return;
        const rect = el.getBoundingClientRect();
        if (rect.width < 220 || rect.height < 20) return;
        const hasTitle = title && text.includes(title);
        const noise = (text.match(/评论|收藏|分享|推荐|登录|关注|相关推荐|热门评论|粉丝|认证|官方账号|官方帐号/g) || []).length;
        const paragraphBonus = (text.match(/\n/g) || []).length * 35;
        const tooHugePenalty = text.length > 2600 ? 800 : 0;
        const score = text.length + paragraphBonus + (hasTitle ? 240 : 0) - noise * 90 - tooHugePenalty;
        if (text.length >= 12 && text.length <= 5000) candidates.push({ text, score });
      });
    }
    candidates.sort((a, b) => b.score - a.score);
    const best = candidates[0] && candidates[0].text;
    if (best) return best;
    const head = clean((bodyText.split(sourceStopPattern)[0] || bodyText).slice(0, 2200));
    if (title && head.includes(title)) {
      return cleanSourceText(head.slice(head.indexOf(title) + title.length));
    }
    return cleanSourceText(head);
  })();
  const nodes = Array.from(document.querySelectorAll('button, [role="button"], span, div, a, [aria-label], [title]'))
    .filter(visible)
    .map(el => ({ text: textOf(el), href: absUrl(el.href || (el.getAttribute && el.getAttribute('href')) || ''), cls: String(el.className || '') }))
    .filter(item => item.text);
  const actionText = clean(nodes
    .filter(item => /赞|点赞|评论|收藏|分享|阅读|浏览|播放|粉丝|关注者/.test(item.text))
    .map(item => item.text)
    .slice(0, 180)
    .join(' '));
  const metricText = actionText + ' ' + bodyText.slice(0, 3000);
  const titleIndex = title ? bodyText.indexOf(title) : -1;
  const beforeTitle = titleIndex > 0 ? bodyText.slice(0, titleIndex) : bodyText.slice(0, 700);
  const actionCluster = clean(beforeTitle.replace(/^.*?登录\s*/, '登录 '));
  const clusterMetrics = (() => {
    const two = actionCluster.match(/登录\s+([\d.,]+[kKmMwW万亿]?)\s+([\d.,]+[kKmMwW万亿]?)\s+(?:收藏|分享)/);
    if (two) return { score: parseNum(two[1]), comments: parseNum(two[2]) };
    const oneComment = actionCluster.match(/登录\s+([\d.,]+[kKmMwW万亿]?)\s*(?:评论|条评论)\s+(?:收藏|分享)/);
    if (oneComment) return { score: null, comments: parseNum(oneComment[1]) };
    return { score: null, comments: null };
  })();
  const score = firstNum(
    metricFromText(metricText, [
      /([\d.,]+[kKmMwW万亿]?)\s*(?:赞|点赞|喜欢)/i,
      /(?:赞|点赞|喜欢)\s*([\d.,]+[kKmMwW万亿]?)/i,
    ]),
    clusterMetrics.score
  );
  const comments = firstNum(
    metricFromText(metricText, [
      /([\d.,]+[kKmMwW万亿]?)\s*(?:评论|条评论|回复)/i,
      /(?:评论|条评论|回复)\s*([\d.,]+[kKmMwW万亿]?)/i,
    ]),
    clusterMetrics.comments
  );
  const reads = metricFromText(metricText, [
    /([\d.,]+[kKmMwW万亿]?)\s*(?:阅读|浏览|播放|展现)/i,
    /(?:阅读|浏览|播放|展现)\s*([\d.,]+[kKmMwW万亿]?)/i,
  ]);
  const contentHeadText = clean((bodyText.split(/查看全部\s*\d*\s*条评论|请先\s*登录\s*后发表评论～?|热门评论|全部评论|相关推荐|TA的热门作品|相关视频|更多精彩/)[0] || bodyText).slice(0, 2200));
  const titleNode = document.querySelector('h1');
  const titleRoot = (() => {
    let el = titleNode;
    for (let i = 0; el && i < 6; i += 1, el = el.parentElement) {
      const text = clean(el.innerText || el.textContent);
      if (!text || (title && !text.includes(title))) continue;
      if (text.length <= 2600 && /作者|来源|发布|关注|粉丝|阅读|浏览|点赞|评论|收藏|分享|·|\d{4}[-年]\d{1,2}/.test(text)) return el;
    }
    return titleNode ? titleNode.parentElement : null;
  })();
  const headerText = clean([
    titleRoot && (titleRoot.innerText || titleRoot.textContent),
    contentHeadText,
  ].filter(Boolean).join(' ')).slice(0, 2600);
  const metaAuthor = clean(Array.from(document.querySelectorAll('meta[name="author"], meta[property="article:author"], meta[name="bytedance:author"], meta[itemprop="author"]'))
    .map(el => el.getAttribute('content') || '')
    .find(Boolean) || '');
  const jsonLdAuthor = (() => {
    for (const script of Array.from(document.querySelectorAll('script[type="application/ld+json"]'))) {
      try {
        const data = JSON.parse(script.textContent || 'null');
        const stack = Array.isArray(data) ? data.slice() : [data];
        while (stack.length) {
          const item = stack.shift();
          if (!item || typeof item !== 'object') continue;
          if (item.author) {
            const authorObj = Array.isArray(item.author) ? item.author[0] : item.author;
            const name = typeof authorObj === 'string' ? authorObj : clean(authorObj && authorObj.name);
            if (name) return name;
          }
          Object.values(item).forEach(value => {
            if (value && typeof value === 'object') stack.push(value);
          });
        }
      } catch (_) {}
    }
    return '';
  })();
  const headerNodes = titleRoot ? Array.from(titleRoot.querySelectorAll('a[href], span, div, [aria-label], [title]'))
    .filter(visible)
    .map(el => ({ text: textOf(el), href: absUrl(el.href || (el.getAttribute && el.getAttribute('href')) || ''), cls: String(el.className || '') }))
    .filter(item => item.text) : [];
  const likelyAuthorLink = (item) => item.href &&
    /toutiao\.com\/(?:c\/user|c\/|user|m)\//.test(item.href) &&
    item.text.length >= 2 &&
    item.text.length <= 42 &&
    !badLabel.test(item.text) &&
    (!title || item.text !== title) &&
    (headerText.includes(item.text) || contentHeadText.includes(item.text));
  const metaAuthorMatch = headerText.match(/\d{4}[-年]\d{1,2}[-月]\d{1,2}日?\s+\d{1,2}:\d{2}\s*·\s*([^\s·]{2,30})/);
  const sourceAuthorMatch = headerText.match(/(?:来源[:：]\s*)([^\s，。()（）]{2,40})/);
  const authorLinks = nodes
    .filter(likelyAuthorLink);
  const headerAuthorLinks = headerNodes.filter(likelyAuthorLink);
  const authorHints = texts('[class*="author"], [class*="source"], a[href*="/c/user"], a[href*="/user"]')
    .filter(t => t.length >= 2 && t.length <= 42 && !badLabel.test(t) && (headerText.includes(t) || contentHeadText.includes(t)));
  const author = clean(
    metaAuthor ||
    jsonLdAuthor ||
    (headerAuthorLinks[0] && headerAuthorLinks[0].text) ||
    (metaAuthorMatch && metaAuthorMatch[1]) ||
    (sourceAuthorMatch && sourceAuthorMatch[1].replace(/客户端$/, '')) ||
    (authorLinks[0] && authorLinks[0].text) ||
    authorHints[0] ||
    ''
  );
  const authorUrl = (headerAuthorLinks.find(item => item.text === author) || authorLinks.find(item => item.text === author) || headerAuthorLinks[0] || authorLinks[0] || {}).href || '';
  const authorIndexes = [];
  if (author) {
    let seek = -1;
    while ((seek = bodyText.indexOf(author, seek + 1)) >= 0 && authorIndexes.length < 8) authorIndexes.push(seek);
  }
  const authorCardIndex = authorIndexes.find(pos => /官方账号|官方帐号|认证|创作者|作者|博主|达人|领域|TA的热门作品/.test(bodyText.slice(pos, pos + 180)));
  const authorIndex = Number.isInteger(authorCardIndex) ? authorCardIndex : (authorIndexes[0] ?? -1);
  const authorWindow = authorIndex >= 0 ? bodyText.slice(Math.max(0, authorIndex - 140), authorIndex + 620) : bodyText.slice(0, 1800);
	  const authorFollowers = firstNum(
	    metricFromText(authorWindow, [
	      /([\d.,]+[kKmMwW万亿]?)\s*(?:粉丝|关注者)/i,
	      /(?:粉丝|关注者|粉丝数)\s*[:：]?\s*([\d.,]+[kKmMwW万亿]?)/i,
	    ]),
	    findFollowerCount(window.__SSR_HYDRATED_DATA),
	    findFollowerCount(window.__INITIAL_STATE__),
	    findFollowerCount(window.__NEXT_DATA__),
	    findFollowerCount(window._SSR_HYDRATED_DATA),
	    followerCountFromScripts()
	  );
  const fieldRegex = new RegExp('(?:优质)?' + fieldWords + '(?:领域)?(?:创作者|作者|博主|达人|专家|认证)', 'g');
  const authorDomainCandidates = (authorWindow.match(fieldRegex) || []);
  const authorBadgeCandidates = []
    .concat((authorWindow.match(/(?:官方账号|官方帐号|官方认证|已认证|认证|蓝V|蓝v|机构认证|媒体认证|企业认证|政务|媒体号|机构号|签约作者|创作者|博主|达人)/g) || []));
  const authorCertification = unique(authorBadgeCandidates, 4).join(' / ');
  const authorBadgeKinds = [];
  if (/官方账号|官方帐号|官方认证|已认证|认证|蓝V|蓝v|机构认证|媒体认证|企业认证|政务|媒体号|机构号/.test(authorWindow)) authorBadgeKinds.push('official');
  if (/创作者|签约作者|博主|达人|优质.*作者|优质.*创作者|领域创作者/.test(authorWindow)) authorBadgeKinds.push('creator');
  const isDomain = (text) => new RegExp(fieldWords).test(text || '');
  const metaTags = Array.from(document.querySelectorAll('meta[name="keywords"], meta[property*="tag"], meta[name*="tag"]'))
    .map(el => clean(el.getAttribute('content') || ''))
    .flatMap(text => text.split(/[,，、|]/))
    .map(clean);
  const postTags = texts('a[href*="keyword"], a[href*="search"], [class*="tag"], [class*="label"], [class*="topic"]')
    .concat(metaTags)
    .concat((bodyText.match(/#[^#\s]{2,24}#/g) || []))
    .map(t => t.replace(/^#|#$/g, ''))
    .filter(t => t.length >= 2 && t.length <= 32 && !badLabel.test(t) && t !== author && t !== title);
  return {
    ok: true,
    title,
    url: location.href,
    score,
    comments,
    reads,
    author,
    author_url: authorUrl,
    author_confidence: author ? 'header' : 'none',
    author_followers: authorFollowers,
    author_domain: unique(authorDomainCandidates.filter(isDomain), 3).join(' / '),
    author_badge: authorCertification,
    author_certification: authorCertification,
    author_badge_kinds: unique(authorBadgeKinds, 2),
    content_type: /\/video\//.test(location.pathname) || /视频[丨|｜]/.test(title) || /视频/.test(actionCluster.slice(0, 160)) ? 'video' : 'article',
    post_tags: unique(postTags, 8),
    source_text: sourceTextFromDom.slice(0, 5000),
    raw_text: bodyText.slice(0, 5000),
  };
})()
"""

    author_expression = r"""
(() => {
  const clean = (value) => String(value || '').replace(/\s+/g, ' ').trim();
  const badLabel = /(关注|粉丝|评论|点赞|赞|收藏|分享|举报|登录|注册|推荐|北京|视频|财经|科技|热点|国际|更多|搜索|消息|发布|首页|反馈|下载|顶部)/;
  const fieldWords = '(财经|科技|汽车|体育|娱乐|历史|军事|国际|教育|健康|美食|旅游|三农|社会|文化|科学|数码|情感|职场|房产|游戏|时尚|育儿|气象|法律|政务|传媒|新闻|生活|家居|心理|财经科技)';
  const parseNum = (value) => {
    const raw = clean(value).replace(/,/g, '');
    const m = raw.match(/(-?\d+(?:\.\d+)?)\s*([kKmMwW万亿千]?)/);
    if (!m) return null;
    let n = parseFloat(m[1]);
    const u = m[2] || '';
    if (/k/i.test(u) || u === '千') n *= 1000;
    if (/m/i.test(u)) n *= 1000000;
    if (/w/i.test(u) || u === '万') n *= 10000;
    if (u === '亿') n *= 100000000;
    return Number.isFinite(n) ? Math.round(n) : null;
  };
  const metricFromText = (text, patterns) => {
    const source = clean(text);
    for (const pattern of patterns) {
      const m = source.match(pattern);
      if (m) {
        const n = parseNum(m[1]);
        if (n !== null) return n;
      }
    }
    return null;
  };
  const countFromValue = (value) => {
    if (Number.isInteger(value)) return value;
    if (typeof value === 'number' && Number.isFinite(value)) return Math.round(value);
    if (typeof value === 'string') return parseNum(value);
    return null;
  };
  const looksLikeFollowerKey = (key) => {
    const k = String(key || '').toLowerCase();
    return /fans[_-]?(count|num|total)?/.test(k) ||
      /follower(s)?[_-]?(count|num|total)?/.test(k) ||
      /粉丝/.test(String(key || ''));
  };
  const findFollowerCount = (root) => {
    const seen = new WeakSet();
    const walk = (value, depth) => {
      const direct = countFromValue(value);
      if (direct !== null && depth === 0) return direct;
      if (!value || typeof value !== 'object' || depth > 6 || seen.has(value)) return null;
      seen.add(value);
      const entries = Array.isArray(value) ? value.entries() : Object.entries(value);
      let scanned = 0;
      for (const [key, child] of entries) {
        scanned += 1;
        if (scanned > 220) break;
        if (looksLikeFollowerKey(key)) {
          const n = countFromValue(child);
          if (n !== null) return n;
        }
        if (child && typeof child === 'object') {
          const n = walk(child, depth + 1);
          if (n !== null) return n;
        }
      }
      return null;
    };
    try { return walk(root, 0); } catch (_) { return null; }
  };
  const followerCountFromScripts = () => {
    const scriptText = Array.from(document.scripts || [])
      .map(s => s && s.textContent || '')
      .join('\n')
      .slice(0, 1800000);
    return metricFromText(scriptText, [
      /["'](?:fans_count|fansCount|fans_num|fansNum|follower_count|followers_count|followerCount|followersCount)["']\s*:\s*["']?([\d.,]+[kKmMwW万亿]?)/i,
      /(?:粉丝数|粉丝|fans_count|followers_count|followerCount|followersCount)[^0-9]{0,28}([\d.,]+[kKmMwW万亿]?)/i,
    ]);
  };
  const visible = (el) => {
    if (!el) return false;
    const r = el.getBoundingClientRect();
    const s = getComputedStyle(el);
    return r.width > 8 && r.height > 8 && s.display !== 'none' && s.visibility !== 'hidden';
  };
  const textOf = (el) => clean([
    el && (el.innerText || el.textContent),
    el && el.getAttribute && el.getAttribute('aria-label'),
    el && el.getAttribute && el.getAttribute('title'),
    el && el.title,
  ].filter(Boolean).join(' '));
  const texts = (selector) => Array.from(document.querySelectorAll(selector))
    .filter(visible)
    .map(textOf)
    .filter(Boolean);
  const unique = (items, max) => {
    const seen = new Set();
    const out = [];
    for (const item of items) {
      const text = clean(item).replace(/^领域[:：]/, '').replace(/^#|#$/g, '');
      if (!text || seen.has(text)) continue;
      seen.add(text);
      out.push(text);
      if (out.length >= max) break;
    }
    return out;
  };
  const bodyText = clean(document.body && (document.body.innerText || document.body.textContent));
  const titleName = clean(document.title || '').replace(/的主页.*$/, '').replace(/[-_｜|].*今日头条.*$/, '').replace(/今日头条.*$/, '');
  const nameHints = texts('h1, h2, [class*="name"], [class*="Name"], [class*="user"], [class*="author"]')
    .filter(t => t.length >= 2 && t.length <= 42 && !badLabel.test(t));
  const author = nameHints[0] || titleName;
  const followers = (
    metricFromText(bodyText, [
      /([\d.,]+[kKmMwW万亿]?)\s*(?:粉丝|关注者)/i,
      /(?:粉丝|关注者|粉丝数)\s*[:：]?\s*([\d.,]+[kKmMwW万亿]?)/i,
    ]) ??
    findFollowerCount(window.__SSR_HYDRATED_DATA) ??
    findFollowerCount(window.__INITIAL_STATE__) ??
    findFollowerCount(window.__NEXT_DATA__) ??
    findFollowerCount(window._SSR_HYDRATED_DATA) ??
    followerCountFromScripts()
  );
  const fieldRegex = new RegExp('(?:优质)?' + fieldWords + '(?:领域)?(?:创作者|作者|博主|达人|专家|认证)', 'g');
  const domainCandidates = (bodyText.match(fieldRegex) || []);
  const badgeCandidates = (bodyText.match(/(?:官方账号|官方帐号|官方认证|已认证|认证|蓝V|蓝v|机构认证|媒体认证|企业认证|政务|媒体号|机构号|签约作者|创作者|博主|达人)/g) || []);
  const authorCertification = unique(badgeCandidates, 4).join(' / ');
  const badgeKinds = [];
  if (/官方账号|官方帐号|官方认证|已认证|认证|蓝V|蓝v|机构认证|媒体认证|企业认证|政务|媒体号|机构号/.test(bodyText)) badgeKinds.push('official');
  if (/创作者|签约作者|博主|达人|优质.*作者|优质.*创作者|领域创作者/.test(bodyText)) badgeKinds.push('creator');
  const tags = texts('[class*="tag"], [class*="label"], [class*="topic"]')
    .filter(t => t.length >= 2 && t.length <= 32 && !badLabel.test(t) && t !== author);
  const hasProfileSignal = bodyText.length > 80 || Boolean(author) || Number.isInteger(followers);
  return {
    ok: hasProfileSignal,
    url: location.href,
    author,
    author_followers: followers,
    author_domain: unique(domainCandidates.concat(tags.filter(t => new RegExp(fieldWords).test(t))), 3).join(' / '),
    author_badge: authorCertification,
    author_certification: authorCertification,
    author_badge_kinds: unique(badgeKinds, 2),
    author_tags: unique(tags, 6),
    raw_text: bodyText.slice(0, 5000),
  };
})()
"""

    items = []
    author_cache = {}
    headless = str(browser_mode or "").strip().lower() == "headless"
    for idx, post, url in candidates:
        detail = {"ok": False, "url": url}
        try:
            navigate_chrome_page(page, url)
            wait_for_discovery_page_ready(page, url, timeout=10 if headless else 14)
            wait_for_discovery_text_signal(page, "评论|收藏|分享|官方账号|官方帐号|TA的热门作品", timeout=5 if headless else 7)
            if headless:
                send_chrome_command(page["webSocketDebuggerUrl"], "Runtime.evaluate", {
                    "expression": "window.scrollBy(0, Math.round(window.innerHeight * 0.45)); true",
                    "returnByValue": True,
                    "awaitPromise": True,
                }, timeout=4)
            else:
                human_pause(risk_level, "step_pause")
            captured_frame = capture_tiktok_visible_frame(page, browser_mode=browser_mode)
            value = send_chrome_command(page["webSocketDebuggerUrl"], "Runtime.evaluate", {
                "expression": expression,
                "returnByValue": True,
                "awaitPromise": True,
            }, timeout=12).get("result", {}).get("result", {}).get("value") or {}
            detail = value if isinstance(value, dict) else {"ok": False, "url": url}
            if detail.get("ok"):
                if detail.get("title") and len(str(detail.get("title"))) >= 4:
                    post["title"] = _clean_discovery_text(detail.get("title"), 180) or post.get("title")
                for key in ("score", "comments", "reads", "author_followers"):
                    if isinstance(detail.get(key), int):
                        post[key] = detail.get(key)
                existing_author = _clean_discovery_text(post.get("author"), 120)
                detail_author = _clean_discovery_text(detail.get("author"), 120)
                detail_author_url = _clean_discovery_text(detail.get("author_url"), 500)
                if detail_author:
                    if not existing_author:
                        post["author"] = detail_author
                    elif detail_author != existing_author:
                        detail["author_skipped"] = {
                            "existing": existing_author,
                            "candidate": detail_author,
                            "reason": "candidate_differs_from_list_author",
                        }
                if detail_author_url and (not post.get("author_url") or not existing_author or detail_author == existing_author):
                    post["author_url"] = detail_author_url
                for key in ("author_domain", "author_badge", "author_certification"):
                    text = _clean_discovery_text(detail.get(key), 120)
                    if text:
                        post[key] = text
                detail_badge_kinds = _clean_discovery_filter_badges(detail.get("author_badge_kinds") or [])
                if detail_badge_kinds:
                    post["author_badge_kinds"] = _clean_discovery_filter_badges(
                        list(post.get("author_badge_kinds") or []) + detail_badge_kinds
                    )
                tags = _clean_discovery_string_list(detail.get("post_tags"))
                if tags:
                    post["post_tags"] = tags
                source_text = _clean_discovery_source_text(detail.get("source_text"), 5000)
                if source_text and len(source_text) >= len(post.get("source_text") or ""):
                    post["source_text"] = source_text
                    post["snippet"] = _clean_discovery_text(source_text, 500)
                raw_text = _clean_discovery_text(detail.get("raw_text"), 5000)
                if raw_text and len(raw_text) > len(post.get("raw_text") or ""):
                    post["raw_text"] = raw_text
                post["detail_fetched"] = True
                author_url = post.get("author_url") or ""
                needs_author_profile = (
                    fetch_author_profile
                    and
                    author_url
                    and "toutiao.com/" in author_url
                    and (post.get("author_followers") is None or not post.get("author_domain"))
                )
                if needs_author_profile:
                    if author_url not in author_cache:
                        try:
                            navigate_chrome_page(page, author_url)
                            wait_for_discovery_page_ready(page, author_url, timeout=8 if headless else 12)
                            wait_for_discovery_text_signal(page, "粉丝|关注|作品|认证|官方账号|官方帐号|创作者", timeout=5 if headless else 7)
                            if headless:
                                send_chrome_command(page["webSocketDebuggerUrl"], "Runtime.evaluate", {
                                    "expression": "window.scrollBy(0, Math.round(window.innerHeight * 0.35)); true",
                                    "returnByValue": True,
                                    "awaitPromise": True,
                                }, timeout=4)
                            else:
                                human_pause(risk_level, "step_pause")
                            author_value = send_chrome_command(page["webSocketDebuggerUrl"], "Runtime.evaluate", {
                                "expression": author_expression,
                                "returnByValue": True,
                                "awaitPromise": True,
                            }, timeout=12).get("result", {}).get("result", {}).get("value") or {}
                            author_cache[author_url] = author_value if isinstance(author_value, dict) else {"ok": False}
                            app_log(
                                "info",
                                "discovery.toutiao_author_detail_done",
                                rank=post.get("rank"),
                                url=author_url,
                                ok=bool(author_cache[author_url].get("ok")),
                                followers=author_cache[author_url].get("author_followers"),
                            )
                        except Exception as author_exc:
                            author_cache[author_url] = {"ok": False, "error": str(author_exc)[:220]}
                            app_log("warn", "discovery.toutiao_author_detail_failed", rank=post.get("rank"), url=author_url, error=str(author_exc)[:220])
                        finally:
                            wait_for_post_rate_limit()
                    author_detail = author_cache.get(author_url) or {}
                    detail["author_detail"] = author_detail
                    if author_detail.get("ok"):
                        for key in ("author_followers",):
                            if isinstance(author_detail.get(key), int):
                                post[key] = author_detail.get(key)
                        for key in ("author", "author_domain", "author_badge", "author_certification"):
                            text = _clean_discovery_text(author_detail.get(key), 120)
                            if text and (key != "author" or not post.get("author")):
                                post[key] = text
                        author_badge_kinds = _clean_discovery_filter_badges(author_detail.get("author_badge_kinds") or [])
                        if author_badge_kinds:
                            post["author_badge_kinds"] = _clean_discovery_filter_badges(
                                list(post.get("author_badge_kinds") or []) + author_badge_kinds
                            )
                        author_tags = _clean_discovery_string_list(author_detail.get("author_tags"))
                        if author_tags and not post.get("post_tags"):
                            post["post_tags"] = author_tags
            items.append({"rank": post.get("rank"), "url": url, "detail": detail})
            app_log("info", "discovery.toutiao_detail_done", rank=post.get("rank"), url=url, ok=bool(detail.get("ok")), score=post.get("score"), comments=post.get("comments"))
        except Exception as exc:
            error = str(exc)[:220]
            items.append({"rank": post.get("rank"), "url": url, "detail": {"ok": False, "error": error}})
            app_log("warn", "discovery.toutiao_detail_failed", rank=post.get("rank"), url=url, error=error)
        finally:
            wait_for_post_rate_limit()

    original_url = original_state.get("url") or PLATFORM_DISCOVERY_URLS.get("toutiao")
    try:
        if original_url:
            navigate_chrome_page(page, original_url)
            wait_for_discovery_page_ready(page, original_url, timeout=6)
    except Exception:
        pass

    return {"ok": True, "count": len(items), "items": items}


def enrich_tiktok_post_details(page, posts, limit=10, risk_level="balanced", browser_mode="headed"):
    candidates = []
    for idx, item in enumerate(posts or []):
        url = (item or {}).get("url") or ""
        if not url or "tiktok.com/" not in url or "/video/" not in url:
            continue
        candidates.append((idx, item, url))
        if len(candidates) >= max(0, int(limit or 0)):
            break
    if not candidates:
        return {"ok": True, "count": 0, "items": [], "skipped": True}

    original_state = {}
    try:
        original_state = discovery_page_state(page)
    except Exception:
        original_state = {}

    if "/search" in str((original_state or {}).get("url") or ""):
        # 搜索结果页直接用卡片数据；逐条进详情页会触发 WAF 挑战
        for _idx, _item, _url in candidates:
            _item["detail_fetched"] = True
            _item["detail_source"] = "search_card"
        return {"ok": True, "count": 0, "items": [], "skipped": True, "reason": "search_card"}

    expression = r"""
(() => {
  const clean = (value) => String(value || '').replace(/\u00a0/g, ' ').replace(/[ \t\r\f\v]+/g, ' ').replace(/\n\s+/g, '\n').trim();
  const visible = (el) => {
    if (!el) return false;
    const r = el.getBoundingClientRect();
    const s = getComputedStyle(el);
    return r.width > 8 && r.height > 8 && s.display !== 'none' && s.visibility !== 'hidden';
  };
  const absUrl = (href) => {
    try { return href ? new URL(href, location.href).href : ''; } catch (_) { return href || ''; }
  };
  const parseNum = (value) => {
    const raw = clean(value).replace(/,/g, '');
    if (!raw) return null;
    const m = raw.match(/(-?\d+(?:\.\d+)?)\s*([kKmMbBwW万亿]?)/);
    if (!m) return null;
    let n = parseFloat(m[1]);
    const u = m[2] || '';
    if (/k/i.test(u)) n *= 1000;
    if (/m/i.test(u)) n *= 1000000;
    if (/b/i.test(u)) n *= 1000000000;
    if (/w/i.test(u) || u === '万') n *= 10000;
    if (u === '亿') n *= 100000000;
    return Number.isFinite(n) ? Math.round(n) : null;
  };
  const metricFromText = (text, patterns) => {
    const source = clean(text);
    for (const pattern of patterns) {
      const m = source.match(pattern);
      if (m) {
        const n = parseNum(m[1]);
        if (n !== null) return n;
      }
    }
    return null;
  };
  const firstNum = (...values) => {
    for (const value of values) {
      if (Number.isInteger(value)) return value;
      if (typeof value === 'number' && Number.isFinite(value)) return Math.round(value);
      if (typeof value === 'string') {
        const parsed = parseNum(value);
        if (parsed !== null) return parsed;
      }
    }
    return null;
  };
  const metricFromScripts = (scriptText, keys) => {
    const source = String(scriptText || '');
    for (const key of keys || []) {
      const escaped = String(key).replace(/[.*+?^${}()|[\]\\]/g, '\\$&');
      const patterns = [
        new RegExp("[\\\"']" + escaped + "[\\\"']\\\\s*:\\\\s*[\\\"']?([\\\\d.,]+[kKmMbBwW万亿]?)", "i"),
        new RegExp("\\\\b" + escaped + "\\\\b\\\\s*:\\\\s*[\\\"']?([\\\\d.,]+[kKmMbBwW万亿]?)", "i"),
      ];
      for (const pattern of patterns) {
        const m = source.match(pattern);
        if (m) {
          const parsed = parseNum(m[1]);
          if (parsed !== null) return parsed;
        }
      }
    }
    return null;
  };
  const metricByE2E = (names) => {
    for (const name of names || []) {
      const nodes = Array.from(document.querySelectorAll(`[data-e2e*="${name}"], [aria-label*="${name}" i], [title*="${name}" i]`));
      for (const el of nodes) {
        const parsed = parseNum(textOf(el));
        if (parsed !== null) return parsed;
      }
    }
    return null;
  };
  const meta = (...names) => {
    for (const name of names) {
      const el = document.querySelector(`meta[property="${name}"], meta[name="${name}"]`);
      const value = clean(el && el.getAttribute('content'));
      if (value) return value;
    }
    return '';
  };
  const textOf = (el) => clean([
    el && (el.innerText || el.textContent),
    el && el.getAttribute && el.getAttribute('aria-label'),
    el && el.getAttribute && el.getAttribute('title'),
    el && el.title,
  ].filter(Boolean).join(' '));
  const firstText = (selectors) => {
    for (const selector of selectors) {
      const el = document.querySelector(selector);
      const text = textOf(el);
      if (text) return text;
    }
    return '';
  };
  const firstHref = (selectors) => {
    for (const selector of selectors) {
      const el = document.querySelector(selector);
      const href = el && (el.href || el.getAttribute('href'));
      if (href) return absUrl(href);
    }
    return '';
  };
  const unique = (items, max) => {
    const seen = new Set();
    const out = [];
    for (const item of items || []) {
      const text = clean(item).replace(/^#|#$/g, '');
      if (!text || seen.has(text.toLowerCase())) continue;
      seen.add(text.toLowerCase());
      out.push(text);
      if (out.length >= max) break;
    }
    return out;
  };
  const cleanSourceText = (value) => {
    const badLine = /^(For You|Following|LIVE|Explore|Friends|Upload|Log in|Sign up|TikTok|Search|Home|Profile|Inbox|Share|Copy link|Report|Like|Comment|Follow|Following)$/i;
    const seen = new Set();
    const out = [];
    String(value || '').split(/\n+/).forEach(line => {
      let text = clean(line);
      if (!text || text.length < 2) return;
      if (badLine.test(text)) return;
      if (/^[\d.,kKmMbBwW万亿]+\s*(likes?|comments?|shares?|views?|plays?|赞|评论|分享|播放)$/i.test(text)) return;
      if (/^(likes?|comments?|shares?|views?|plays?|赞|评论|分享|播放)\s*[\d.,kKmMbBwW万亿]+$/i.test(text)) return;
      const key = text.toLowerCase();
      if (seen.has(key)) return;
      seen.add(key);
      out.push(text);
    });
    return out.join('\n').trim();
  };
  const mediaFromRoot = (root) => {
    const items = [];
    const add = (item) => {
      if (!item || !item.url) return;
      const key = item.type + '|' + item.url;
      if (items.some(v => (v.type + '|' + v.url) === key)) return;
      items.push(item);
    };
    Array.from(root.querySelectorAll('video')).slice(0, 4).forEach(video => {
      const r = video.getBoundingClientRect();
      const src = video.currentSrc || video.src || (video.querySelector('source') && video.querySelector('source').src) || '';
      const poster = video.poster || meta('og:image', 'twitter:image') || '';
      let frameDataUrl = '';
      try {
        if (r.width >= 40 && r.height >= 40 && video.readyState >= 2) {
          const canvas = document.createElement('canvas');
          canvas.width = Math.min(640, Math.max(1, Math.round(video.videoWidth || r.width)));
          canvas.height = Math.min(640, Math.max(1, Math.round(video.videoHeight || r.height)));
          const ctx = canvas.getContext('2d');
          ctx.drawImage(video, 0, 0, canvas.width, canvas.height);
          frameDataUrl = canvas.toDataURL('image/jpeg', 0.72);
        }
      } catch (_) {
        frameDataUrl = '';
      }
      add({
        type: 'video',
        url: absUrl(src || poster || location.href),
        poster: poster ? absUrl(poster) : '',
        frame_data_url: frameDataUrl && frameDataUrl.length < 900000 ? frameDataUrl : '',
        width: Math.round(r.width),
        height: Math.round(r.height),
      });
    });
    Array.from(root.querySelectorAll('img')).slice(0, 10).forEach(img => {
      const r = img.getBoundingClientRect();
      const src = img.currentSrc || img.src || img.getAttribute('src') || '';
      if (!src || r.width < 60 || r.height < 60) return;
      add({
        type: 'image',
        url: absUrl(src),
        alt: clean(img.alt || img.getAttribute('aria-label') || img.title || ''),
        width: Math.round(r.width),
        height: Math.round(r.height),
      });
    });
    const ogImage = meta('og:image', 'twitter:image');
    if (ogImage) add({ type: 'image', url: absUrl(ogImage), alt: 'TikTok cover' });
    return items.slice(0, 8);
  };
  const bodyText = clean(document.body && (document.body.innerText || document.body.textContent) || '');
  const ogDescription = meta('og:description', 'description', 'twitter:description');
  const metaDescription = cleanSourceText(
    ogDescription
      .replace(/^[\d.,kKmMbBwW万亿]+\s+Likes?,\s*[\d.,kKmMbBwW万亿]+\s+Comments?\.\s*/i, '')
      .replace(/^TikTok video from [^:：]+[:：]\s*/i, '')
      .replace(/^["“]|["”]$/g, '')
  );
  const domDescription = cleanSourceText(firstText([
    '[data-e2e="browse-video-desc"]',
    '[data-e2e="video-desc"]',
    '[data-e2e*="video-desc"]',
    '[class*="DivVideoDesc"]',
    '[class*="video-desc"]',
    'h1',
    'p'
  ]));
  const sourceText = (domDescription && domDescription.length >= 2 ? domDescription : metaDescription).slice(0, 5000);
  const titleText = clean(sourceText || meta('og:title', 'twitter:title') || document.title || '').replace(/\s*\|\s*TikTok.*$/i, '');
  const authorFromPath = (() => {
    const m = location.pathname.match(/\/@([^/]+)/);
    return m ? '@' + decodeURIComponent(m[1]) : '';
  })();
  const authorText = clean(
    firstText([
      '[data-e2e="browse-username"]',
      '[data-e2e="video-author-uniqueid"]',
      '[data-e2e="user-title"]',
      'a[href^="/@"]',
      'a[href*="tiktok.com/@"]'
    ]) ||
    (ogDescription.match(/from\s+([^()：:]{2,50})\s+\(@/) || [])[1] ||
    authorFromPath
  );
  const authorUrl = firstHref(['a[href^="/@"]', 'a[href*="tiktok.com/@"]']) || (authorFromPath ? absUrl('/' + authorFromPath) : '');
	  const metricText = clean([
	    bodyText.slice(0, 5000),
	    ogDescription,
	    Array.from(document.querySelectorAll('[aria-label], [title]')).map(el => el.getAttribute('aria-label') || el.getAttribute('title') || '').join(' ')
	  ].join(' '));
	  const scriptText = Array.from(document.scripts || []).map(s => s && s.textContent || '').join('\n').slice(0, 1800000);
	  const byE2E = (selector) => parseNum(textOf(document.querySelector(selector)));
	  const score = firstNum(metricFromScripts(scriptText, ['diggCount', 'digg_count', 'likeCount', 'like_count', 'likes', 'like']), metricByE2E(['like-count', 'like', 'digg']), byE2E('[data-e2e="like-count"]'), metricFromText(metricText, [
	    /([\d.,]+[kKmMbBwW万亿]?)\s*(?:Likes?|likes?|赞|点赞)/i,
	    /(?:Likes?|likes?|赞|点赞)\s*([\d.,]+[kKmMbBwW万亿]?)/i,
	  ]));
	  const comments = firstNum(metricFromScripts(scriptText, ['commentCount', 'comment_count', 'comments', 'comment']), metricByE2E(['comment-count', 'comment']), byE2E('[data-e2e="comment-count"]'), metricFromText(metricText, [
	    /([\d.,]+[kKmMbBwW万亿]?)\s*(?:Comments?|comments?|评论)/i,
	    /(?:Comments?|comments?|评论)\s*([\d.,]+[kKmMbBwW万亿]?)/i,
	  ]));
	  const shares = firstNum(metricFromScripts(scriptText, ['shareCount', 'share_count', 'shares', 'share']), metricByE2E(['share-count', 'share']), byE2E('[data-e2e="share-count"]'), metricFromText(metricText, [
	    /([\d.,]+[kKmMbBwW万亿]?)\s*(?:Shares?|shares?|分享)/i,
	    /(?:Shares?|shares?|分享)\s*([\d.,]+[kKmMbBwW万亿]?)/i,
	  ]));
	  const reads = firstNum(metricFromScripts(scriptText, ['playCount', 'play_count', 'viewCount', 'view_count', 'views', 'plays']), metricByE2E(['play-count', 'view-count', 'views', 'plays']), metricFromText(metricText, [
	    /([\d.,]+[kKmMbBwW万亿]?)\s*(?:Views?|views?|Plays?|plays?|播放|观看)/i,
	    /(?:Views?|views?|Plays?|plays?|播放|观看)\s*([\d.,]+[kKmMbBwW万亿]?)/i,
	  ]));
	  const authorFollowers = firstNum(metricFromScripts(scriptText, ['followerCount', 'follower_count', 'followers_count', 'followersCount', 'fans_count', 'fansCount', 'fans']), metricFromText(bodyText + ' ' + scriptText, [
	    /["'](?:followerCount|follower_count|followers_count|followersCount|fans_count|fansCount)["']\s*:\s*["']?([\d.,]+[kKmMbBwW万亿]?)/i,
	    /([\d.,]+[kKmMbBwW万亿]?)\s*(?:Followers?|followers?|粉丝|关注者)/i,
	    /(?:Followers?|followers?|粉丝|关注者)\s*([\d.,]+[kKmMbBwW万亿]?)/i,
	  ]));
  const verified = /Verified account|verified account|已认证|认证/i.test(metricText);
  const creator = /creator|创作者|达人|博主/i.test(metricText);
  const authorBadgeKinds = [];
  if (verified) authorBadgeKinds.push('official');
  if (creator) authorBadgeKinds.push('creator');
  const postTags = unique(
    (sourceText.match(/#[^\s#.,!?，。！？:：;；]{2,40}/g) || []).map(t => t.replace(/^#/, ''))
      .concat(Array.from(document.querySelectorAll('a[href*="/tag/"], a[href*="keyword"], [class*="tag"], [data-e2e*="tag"]')).map(textOf)),
    10
  );
  return {
    ok: Boolean(sourceText || titleText || authorText || score !== null || comments !== null || mediaFromRoot(document).length),
    title: titleText.slice(0, 180),
    url: location.href,
    score,
    comments,
    shares,
    reads,
    author: authorText,
    author_url: authorUrl,
    author_followers: authorFollowers,
    author_badge: verified ? 'Verified account' : '',
    author_certification: verified ? 'Verified account' : '',
    author_badge_kinds: unique(authorBadgeKinds, 2),
    content_type: 'video',
    post_tags: postTags,
    source_text: sourceText,
    raw_text: bodyText.slice(0, 5000),
    media_items: mediaFromRoot(document),
  };
})()
"""

    items = []
    headless = str(browser_mode or "").strip().lower() == "headless"
    for idx, post, url in candidates:
        detail = {"ok": False, "url": url}
        captured_frame = ""
        try:
            navigate_chrome_page(page, url)
            wait_for_discovery_page_ready(page, url, timeout=10 if headless else 16)
            wait_for_discovery_text_signal(page, "TikTok|Like|Comment|Share|@|赞|评论|分享", timeout=5 if headless else 8)
            if headless:
                send_chrome_command(page["webSocketDebuggerUrl"], "Runtime.evaluate", {
                    "expression": "window.scrollBy(0, Math.round(window.innerHeight * 0.28)); true",
                    "returnByValue": True,
                    "awaitPromise": True,
                }, timeout=4)
            else:
                human_pause(risk_level, "step_pause")
            captured_frame = capture_tiktok_visible_frame(page, browser_mode=browser_mode)
            value = send_chrome_command(page["webSocketDebuggerUrl"], "Runtime.evaluate", {
                "expression": expression,
                "returnByValue": True,
                "awaitPromise": True,
            }, timeout=12).get("result", {}).get("result", {}).get("value") or {}
            detail = value if isinstance(value, dict) else {"ok": False, "url": url}
            if detail.get("ok"):
                title = _clean_discovery_text(detail.get("title"), 180)
                if title and len(title) >= 2:
                    post["title"] = title
                for key in ("score", "comments", "shares", "reads", "author_followers"):
                    if isinstance(detail.get(key), int):
                        post[key] = detail.get(key)
                for key in ("author", "author_url", "author_badge", "author_certification", "content_type"):
                    text = _clean_discovery_text(detail.get(key), 500 if key == "author_url" else 120)
                    if text:
                        post[key] = text
                detail_badge_kinds = _clean_discovery_filter_badges(detail.get("author_badge_kinds") or [])
                if detail_badge_kinds:
                    post["author_badge_kinds"] = _clean_discovery_filter_badges(
                        list(post.get("author_badge_kinds") or []) + detail_badge_kinds
                    )
                tags = _clean_discovery_string_list(detail.get("post_tags"), limit=10, text_limit=60)
                if tags:
                    post["post_tags"] = tags
                source_text = _clean_tiktok_source_text(
                    detail.get("source_text"),
                    author=post.get("author") or detail.get("author"),
                    title=post.get("title") or detail.get("title"),
                    limit=5000,
                )
                if source_text:
                    post["source_text"] = source_text
                    post["snippet"] = _clean_discovery_text(source_text, 500)
                raw_text = _clean_discovery_text(detail.get("raw_text"), 5000)
                if raw_text and len(raw_text) > len(post.get("raw_text") or ""):
                    post["raw_text"] = raw_text
                media_items = _clean_discovery_media_items(detail.get("media_items"), limit=8, drop_text_heavy_images=True)
                if captured_frame:
                    attached = False
                    for media in media_items:
                        if media.get("type") == "video":
                            if not media.get("frame_data_url"):
                                media["frame_data_url"] = captured_frame
                            attached = True
                            break
                    if not attached:
                        media_items.insert(0, {
                            "type": "video",
                            "url": url,
                            "poster": "",
                            "frame_data_url": captured_frame,
                            "alt": "TikTok video frame",
                            "width": None,
                            "height": None,
                        })
                if media_items:
                    post["media_items"] = media_items
                if _is_junk_tiktok_title(post.get("title")):
                    fallback_title = _tiktok_title_from_post(post)
                    if fallback_title:
                        post["title"] = fallback_title
                post["detail_fetched"] = True
            items.append({"rank": post.get("rank"), "url": url, "detail": detail})
            app_log("info", "discovery.tiktok_detail_done", rank=post.get("rank"), url=url, ok=bool(detail.get("ok")), score=post.get("score"), comments=post.get("comments"))
        except Exception as exc:
            error = str(exc)[:220]
            items.append({"rank": post.get("rank"), "url": url, "detail": {"ok": False, "error": error}})
            app_log("warn", "discovery.tiktok_detail_failed", rank=post.get("rank"), url=url, error=error)
        finally:
            wait_for_post_rate_limit()

    original_url = original_state.get("url") or PLATFORM_DISCOVERY_URLS.get("tiktok")
    try:
        if original_url:
            navigate_chrome_page(page, original_url)
            wait_for_discovery_page_ready(page, original_url, timeout=6)
    except Exception:
        pass

    return {"ok": True, "count": len(items), "items": items}


def enrich_tiktok_author_profiles(page, posts, limit=8, risk_level="balanced", browser_mode="headed"):
    candidates = []
    seen = set()
    for item in posts or []:
        if not isinstance(item, dict):
            continue
        author_url = _clean_discovery_text(item.get("author_url"), 500)
        if not author_url or "tiktok.com/" not in author_url or author_url in seen:
            continue
        if not _is_missing_or_suspicious_tiktok_followers(item.get("author_followers")):
            continue
        seen.add(author_url)
        candidates.append((item, author_url))
        if len(candidates) >= max(0, int(limit or 0)):
            break
    if not candidates:
        return {"ok": True, "count": 0, "items": [], "skipped": True}

    original_state = {}
    try:
        original_state = discovery_page_state(page)
    except Exception:
        original_state = {}

    expression = r"""
(() => {
  const clean = (value) => String(value || '').replace(/\s+/g, ' ').trim();
  const parseNum = (value) => {
    const raw = clean(value).replace(/,/g, '');
    const m = raw.match(/(-?\d+(?:\.\d+)?)\s*([kKmMbBwW万亿]?)/);
    if (!m) return null;
    let n = parseFloat(m[1]);
    const u = m[2] || '';
    if (/k/i.test(u)) n *= 1000;
    if (/m/i.test(u)) n *= 1000000;
    if (/b/i.test(u)) n *= 1000000000;
    if (/w/i.test(u) || u === '万') n *= 10000;
    if (u === '亿') n *= 100000000;
    return Number.isFinite(n) ? Math.round(n) : null;
  };
	  const metricFromText = (text, patterns) => {
	    const source = clean(text);
    for (const pattern of patterns) {
      const m = source.match(pattern);
      if (m) {
        const n = parseNum(m[1]);
        if (n !== null) return n;
      }
    }
	    return null;
	  };
	  const parseScriptJsonCandidates = () => {
	    const out = [];
	    const push = (value) => {
	      if (value && typeof value === 'object') out.push(value);
	    };
	    Array.from(document.scripts || []).forEach(script => {
	      const text = script && script.textContent || '';
	      if (!text || text.length < 20) return;
	      const type = (script.getAttribute('type') || '').toLowerCase();
	      const id = script.id || '';
	      if (type.includes('json') || /SIGI_STATE|UNIVERSAL_DATA|__NEXT_DATA__|hydration/i.test(id)) {
	        try { push(JSON.parse(text)); } catch (_) {}
	      }
	    });
	    return out;
	  };
	  const findFollowerValue = (root) => {
	    const seen = new Set();
	    const stack = [root];
	    const keyRe = /^(?:followerCount|follower_count|followers_count|followersCount|fans_count|fansCount|fans)$/i;
	    while (stack.length) {
	      const cur = stack.pop();
	      if (!cur || typeof cur !== 'object' || seen.has(cur)) continue;
	      seen.add(cur);
	      if (Array.isArray(cur)) {
	        for (const item of cur) stack.push(item);
	        continue;
	      }
	      for (const [key, value] of Object.entries(cur)) {
	        if (keyRe.test(key)) {
	          const parsed = parseNum(value);
	          if (parsed !== null) return parsed;
	        }
	        if (value && typeof value === 'object') stack.push(value);
	      }
	    }
	    return null;
	  };
	  const followerCountFromJson = () => {
	    for (const candidate of parseScriptJsonCandidates()) {
	      const value = findFollowerValue(candidate);
	      if (value !== null) return value;
	    }
	    return null;
	  };
	  const scriptText = Array.from(document.scripts || []).map(s => s && s.textContent || '').join('\n').slice(0, 1400000);
  const bodyText = clean(document.body && (document.body.innerText || document.body.textContent) || '');
  const attrText = Array.from(document.querySelectorAll('[title], [aria-label], [data-e2e]')).slice(0, 180)
    .map(el => clean([el.innerText || el.textContent, el.getAttribute('title'), el.getAttribute('aria-label')].filter(Boolean).join(' ')))
    .join(' ');
  const followerPatterns = [
    /["'](?:followerCount|follower_count|followers_count|followersCount|fans_count|fansCount|fans)["']\s*:\s*["']?([\d.,]+[kKmMbBwW万亿]?)/i,
    /([\d.,]+[kKmMbBwW万亿]?)\s*(?:Followers?|followers?|粉丝|关注者)/i,
    /(?:Followers?|followers?|粉丝|关注者)\s*([\d.,]+[kKmMbBwW万亿]?)/i,
  ];
  const followingPatterns = [
    /([\d.,]+[kKmMbBwW万亿]?)\s*(?:Following|following|正在关注)/i,
    /(?:Following|following|正在关注)\s*([\d.,]+[kKmMbBwW万亿]?)/i,
  ];
  const likesPatterns = [
    /([\d.,]+[kKmMbBwW万亿]?)\s*(?:Likes?|likes?|获赞)/i,
    /(?:Likes?|likes?|获赞)\s*([\d.,]+[kKmMbBwW万亿]?)/i,
  ];
  const text = [bodyText, attrText, scriptText].join(' ');
	  return {
	    ok: true,
	    url: location.href,
	    author_followers: followerCountFromJson() ?? metricFromText(text, followerPatterns),
    author_following: metricFromText(text, followingPatterns),
    author_likes: metricFromText(text, likesPatterns),
  };
})()
"""
    items = []
    for post, author_url in candidates:
        detail = {"ok": False, "url": author_url}
        try:
            navigate_chrome_page(page, author_url)
            wait_for_discovery_page_ready(page, author_url, timeout=8 if str(browser_mode).lower() == "headless" else 12)
            wait_for_discovery_text_signal(page, "Followers|Following|Likes|粉丝|关注|获赞", timeout=4 if str(browser_mode).lower() == "headless" else 6)
            human_pause(risk_level, "step_pause")
            value = send_chrome_command(page["webSocketDebuggerUrl"], "Runtime.evaluate", {
                "expression": expression,
                "returnByValue": True,
                "awaitPromise": True,
            }, timeout=10).get("result", {}).get("result", {}).get("value") or {}
            detail = value if isinstance(value, dict) else {"ok": False, "url": author_url}
            if isinstance(detail.get("author_followers"), int):
                post["author_followers"] = detail.get("author_followers")
            items.append({"rank": post.get("rank"), "url": author_url, "detail": detail})
            app_log("info", "discovery.tiktok_author_profile_done", rank=post.get("rank"), url=author_url, ok=bool(detail.get("ok")), followers=post.get("author_followers"))
        except Exception as exc:
            error = str(exc)[:220]
            items.append({"rank": post.get("rank"), "url": author_url, "detail": {"ok": False, "error": error}})
            app_log("warn", "discovery.tiktok_author_profile_failed", rank=post.get("rank"), url=author_url, error=error)
        finally:
            wait_for_post_rate_limit()

    original_url = original_state.get("url") or PLATFORM_DISCOVERY_URLS.get("tiktok")
    try:
        if original_url:
            navigate_chrome_page(page, original_url)
            wait_for_discovery_page_ready(page, original_url, timeout=6)
    except Exception:
        pass
    return {"ok": True, "count": len(items), "items": items}


def enrich_toutiao_author_profiles(page, posts, limit=20, risk_level="balanced", browser_mode="headed"):
    candidates = []
    seen = set()
    for item in posts or []:
        if not isinstance(item, dict):
            continue
        author_url = _clean_discovery_text(item.get("author_url"), 500)
        if not author_url or "toutiao.com/" not in author_url or author_url in seen:
            continue
        if item.get("author_followers") is not None and item.get("author_domain") and item.get("author_badge"):
            continue
        seen.add(author_url)
        candidates.append((item, author_url))
        if len(candidates) >= max(0, int(limit or 0)):
            break
    if not candidates:
        return {"ok": True, "count": 0, "items": [], "skipped": True}

    original_state = {}
    try:
        original_state = discovery_page_state(page)
    except Exception:
        original_state = {}

    author_expression = r"""
(() => {
  const clean = (value) => String(value || '').replace(/\s+/g, ' ').trim();
  const badLabel = /(关注|粉丝|评论|点赞|赞|收藏|分享|举报|登录|注册|推荐|北京|视频|财经|科技|热点|国际|更多|搜索|消息|发布|首页|反馈|下载|顶部)/;
  const fieldWords = '(财经|科技|汽车|体育|娱乐|历史|军事|国际|教育|健康|美食|旅游|三农|社会|文化|科学|数码|情感|职场|房产|游戏|时尚|育儿|气象|法律|政务|传媒|新闻|生活|家居|心理|财经科技)';
  const parseNum = (value) => {
    const raw = clean(value).replace(/,/g, '');
    const m = raw.match(/(-?\d+(?:\.\d+)?)\s*([kKmMwW万亿千]?)/);
    if (!m) return null;
    let n = parseFloat(m[1]);
    const u = m[2] || '';
    if (/k/i.test(u) || u === '千') n *= 1000;
    if (/m/i.test(u)) n *= 1000000;
    if (/w/i.test(u) || u === '万') n *= 10000;
    if (u === '亿') n *= 100000000;
    return Number.isFinite(n) ? Math.round(n) : null;
  };
  const metricFromText = (text, patterns) => {
    const source = clean(text);
    for (const pattern of patterns) {
      const m = source.match(pattern);
      if (m) {
        const n = parseNum(m[1]);
        if (n !== null) return n;
      }
    }
    return null;
  };
  const countFromValue = (value) => {
    if (Number.isInteger(value)) return value;
    if (typeof value === 'number' && Number.isFinite(value)) return Math.round(value);
    if (typeof value === 'string') return parseNum(value);
    return null;
  };
  const looksLikeFollowerKey = (key) => {
    const k = String(key || '').toLowerCase();
    return /fans[_-]?(count|num|total)?/.test(k) ||
      /follower(s)?[_-]?(count|num|total)?/.test(k) ||
      /粉丝/.test(String(key || ''));
  };
  const findFollowerCount = (root) => {
    const seen = new WeakSet();
    const walk = (value, depth) => {
      const direct = countFromValue(value);
      if (direct !== null && depth === 0) return direct;
      if (!value || typeof value !== 'object' || depth > 6 || seen.has(value)) return null;
      seen.add(value);
      const entries = Array.isArray(value) ? value.entries() : Object.entries(value);
      let scanned = 0;
      for (const [key, child] of entries) {
        scanned += 1;
        if (scanned > 220) break;
        if (looksLikeFollowerKey(key)) {
          const n = countFromValue(child);
          if (n !== null) return n;
        }
        if (child && typeof child === 'object') {
          const n = walk(child, depth + 1);
          if (n !== null) return n;
        }
      }
      return null;
    };
    try { return walk(root, 0); } catch (_) { return null; }
  };
  const followerCountFromScripts = () => {
    const scriptText = Array.from(document.scripts || [])
      .map(s => s && s.textContent || '')
      .join('\n')
      .slice(0, 1800000);
    return metricFromText(scriptText, [
      /["'](?:fans_count|fansCount|fans_num|fansNum|follower_count|followers_count|followerCount|followersCount)["']\s*:\s*["']?([\d.,]+[kKmMwW万亿]?)/i,
      /(?:粉丝数|粉丝|fans_count|followers_count|followerCount|followersCount)[^0-9]{0,28}([\d.,]+[kKmMwW万亿]?)/i,
    ]);
  };
  const visible = (el) => {
    if (!el) return false;
    const r = el.getBoundingClientRect();
    const s = getComputedStyle(el);
    return r.width > 8 && r.height > 8 && s.display !== 'none' && s.visibility !== 'hidden';
  };
  const textOf = (el) => clean([
    el && (el.innerText || el.textContent),
    el && el.getAttribute && el.getAttribute('aria-label'),
    el && el.getAttribute && el.getAttribute('title'),
    el && el.title,
  ].filter(Boolean).join(' '));
  const texts = (selector) => Array.from(document.querySelectorAll(selector))
    .filter(visible)
    .map(textOf)
    .filter(Boolean);
  const unique = (items, max) => {
    const seen = new Set();
    const out = [];
    for (const item of items) {
      const text = clean(item).replace(/^领域[:：]/, '').replace(/^#|#$/g, '');
      if (!text || seen.has(text)) continue;
      seen.add(text);
      out.push(text);
      if (out.length >= max) break;
    }
    return out;
  };
  const bodyText = clean(document.body && (document.body.innerText || document.body.textContent));
  const titleName = clean(document.title || '').replace(/的主页.*$/, '').replace(/[-_｜|].*今日头条.*$/, '').replace(/今日头条.*$/, '');
  const nameHints = texts('h1, h2, [class*="name"], [class*="Name"], [class*="user"], [class*="author"]')
    .filter(t => t.length >= 2 && t.length <= 42 && !badLabel.test(t));
  const author = nameHints[0] || titleName;
	  const followers = (
	    metricFromText(bodyText, [
	      /([\d.,]+[kKmMwW万亿]?)\s*(?:粉丝|关注者)/i,
	      /(?:粉丝|关注者|粉丝数)\s*[:：]?\s*([\d.,]+[kKmMwW万亿]?)/i,
	    ]) ??
	    findFollowerCount(window.__SSR_HYDRATED_DATA) ??
	    findFollowerCount(window.__INITIAL_STATE__) ??
	    findFollowerCount(window.__NEXT_DATA__) ??
	    findFollowerCount(window._SSR_HYDRATED_DATA) ??
	    followerCountFromScripts()
	  );
  const fieldRegex = new RegExp('(?:优质)?' + fieldWords + '(?:领域)?(?:创作者|作者|博主|达人|专家|认证)', 'g');
  const domainCandidates = (bodyText.match(fieldRegex) || []);
  const badgeCandidates = (bodyText.match(/(?:官方账号|官方帐号|官方认证|已认证|认证|蓝V|蓝v|机构认证|媒体认证|企业认证|政务|媒体号|机构号|签约作者|创作者|博主|达人)/g) || []);
  const authorCertification = unique(badgeCandidates, 4).join(' / ');
  const badgeKinds = [];
  if (/官方账号|官方帐号|官方认证|已认证|认证|蓝V|蓝v|机构认证|媒体认证|企业认证|政务|媒体号|机构号/.test(bodyText)) badgeKinds.push('official');
  if (/创作者|签约作者|博主|达人|优质.*作者|优质.*创作者|领域创作者/.test(bodyText)) badgeKinds.push('creator');
  const tags = texts('[class*="tag"], [class*="label"], [class*="topic"]')
    .filter(t => t.length >= 2 && t.length <= 32 && !badLabel.test(t) && t !== author);
  const hasProfileSignal = bodyText.length > 80 || Boolean(author) || Number.isInteger(followers);
  return {
    ok: hasProfileSignal,
    url: location.href,
    author,
    author_followers: followers,
    author_domain: unique(domainCandidates.concat(tags.filter(t => new RegExp(fieldWords).test(t))), 3).join(' / '),
    author_badge: authorCertification,
    author_certification: authorCertification,
    author_badge_kinds: unique(badgeKinds, 2),
    author_tags: unique(tags, 6),
    raw_text: bodyText.slice(0, 5000),
  };
})()
"""

    items = []
    headless = str(browser_mode or "").strip().lower() == "headless"
    for post, author_url in candidates:
        detail = {"ok": False, "url": author_url}
        try:
            navigate_chrome_page(page, author_url)
            wait_for_discovery_page_ready(page, author_url, timeout=8 if headless else 12)
            wait_for_discovery_text_signal(page, "粉丝|关注|作品|认证|官方账号|官方帐号|创作者", timeout=5 if headless else 7)
            if headless:
                send_chrome_command(page["webSocketDebuggerUrl"], "Runtime.evaluate", {
                    "expression": "window.scrollBy(0, Math.round(window.innerHeight * 0.35)); true",
                    "returnByValue": True,
                    "awaitPromise": True,
                }, timeout=4)
            else:
                human_pause(risk_level, "step_pause")
            value = send_chrome_command(page["webSocketDebuggerUrl"], "Runtime.evaluate", {
                "expression": author_expression,
                "returnByValue": True,
                "awaitPromise": True,
            }, timeout=12).get("result", {}).get("result", {}).get("value") or {}
            detail = value if isinstance(value, dict) else {"ok": False, "url": author_url}
            if detail.get("ok"):
                if isinstance(detail.get("author_followers"), int):
                    post["author_followers"] = detail.get("author_followers")
                for key in ("author", "author_domain", "author_badge", "author_certification"):
                    text = _clean_discovery_text(detail.get(key), 120)
                    if text and (key != "author" or not post.get("author")):
                        post[key] = text
                detail_badge_kinds = _clean_discovery_filter_badges(detail.get("author_badge_kinds") or [])
                if detail_badge_kinds:
                    post["author_badge_kinds"] = _clean_discovery_filter_badges(
                        list(post.get("author_badge_kinds") or []) + detail_badge_kinds
                    )
                author_tags = _clean_discovery_string_list(detail.get("author_tags"))
                if author_tags and not post.get("post_tags"):
                    post["post_tags"] = author_tags
                post["author_profile_fetched"] = True
            items.append({"rank": post.get("rank"), "url": author_url, "detail": detail})
            app_log("info", "discovery.toutiao_author_profile_done", rank=post.get("rank"), url=author_url, ok=bool(detail.get("ok")), followers=post.get("author_followers"))
        except Exception as exc:
            error = str(exc)[:220]
            items.append({"rank": post.get("rank"), "url": author_url, "detail": {"ok": False, "error": error}})
            app_log("warn", "discovery.toutiao_author_profile_failed", rank=post.get("rank"), url=author_url, error=error)
        finally:
            wait_for_post_rate_limit()

    original_url = original_state.get("url") or PLATFORM_DISCOVERY_URLS.get("toutiao")
    try:
        if original_url:
            navigate_chrome_page(page, original_url)
            wait_for_discovery_page_ready(page, original_url, timeout=6)
    except Exception:
        pass

    return {"ok": True, "count": len(items), "items": items}


def _clean_discovery_filter_badges(value):
    if not isinstance(value, list):
        value = [value] if value else []
    allowed = {"official", "creator"}
    result = []
    for item in value:
        key = str(item or "").strip().lower()
        if key in allowed and key not in result:
            result.append(key)
    return result


def _discovery_author_badge_kinds(post):
    existing = (post or {}).get("author_badge_kinds")
    kinds = []
    if isinstance(existing, list):
        for item in existing:
            key = str(item or "").strip().lower()
            if key in ("official", "creator") and key not in kinds:
                kinds.append(key)
    text = " ".join([
        str((post or {}).get("author_badge") or ""),
        str((post or {}).get("author_domain") or ""),
        str((post or {}).get("author_certification") or ""),
    ])
    raw_hint = str((post or {}).get("raw_text") or "")[:1200]
    if (
        re.search(r"官方账号|官方帐号|官方认证|已认证|认证|蓝V|蓝v|机构认证|媒体认证|企业认证|政务|媒体号|机构号", text)
        or re.search(r"官方账号|官方帐号|官方认证|蓝V|蓝v|机构认证|媒体认证|企业认证|政务号|媒体号|机构号", raw_hint)
    ) and "official" not in kinds:
        kinds.append("official")
    if re.search(r"创作者|签约作者|博主|达人|优质.*作者|优质.*创作者|领域创作者", text) and "creator" not in kinds:
        kinds.append("creator")
    return kinds


def _discovery_post_content_type(post):
    raw_type = str((post or {}).get("content_type") or "").strip().lower()
    if raw_type in ("video", "article"):
        return raw_type
    url = str((post or {}).get("url") or "")
    title = str((post or {}).get("title") or "")
    raw_text = str((post or {}).get("raw_text") or "")
    media_items = (post or {}).get("media_items") or []
    if "/video/" in url or re.search(r"视频[丨|｜]", title) or any((item or {}).get("type") == "video" for item in media_items):
        return "video"
    if re.search(r"(^|\s)视频(\s|$)", raw_text[:120]):
        return "video"
    return "article"


def _is_empty_instagram_post(post, strict=False):
    """IG 网格里的空壳：标题是 Reel/Video/空，且没作者、没互动数、没封面。"""
    if not isinstance(post, dict):
        return False
    # 网格格子（含关键词搜索）列表阶段本来就没有正文，要等详情页补抓后才能判空
    if not strict and post.get("url") and not post.get("detail_fetched"):
        return False
    title = _clean_discovery_text(post.get("title"), 120).strip()
    junk_title = (not title) or title.lower() in ("reel", "reels", "video")
    if not junk_title:
        return False
    author = _clean_discovery_text(post.get("author"), 120).strip()
    has_metrics = isinstance(post.get("score"), int) or isinstance(post.get("comments"), int)
    media = post.get("media_items") or []
    # /explore/ 的格子几乎全是 Reels，缩略图是 <video src=...>，没有 <img>：
    # 视频格子带着可播放地址也算有内容，否则整页 20 个真格子都被判成空壳，
    # 白白退回首页，只抓到一条广告（2026-10-26 实测）。
    has_image = bool(post.get("image_url") or post.get("poster")) or any(
        isinstance(m, dict) and m.get("type") in ("image", "video") and m.get("url") for m in media
    )
    return (not author) and (not has_metrics) and (not has_image)


def apply_discovery_post_filters(posts, exclude_badges=None, content_filter="all"):
    exclude_badges = _clean_discovery_filter_badges(exclude_badges)
    content_filter = str(content_filter or "all").strip().lower()
    if content_filter not in ("all", "video", "non_video"):
        content_filter = "all"
    source = list(posts or [])
    kept = []
    removed = []
    for post in source:
        if not isinstance(post, dict):
            continue
        content_type = _discovery_post_content_type(post)
        post["content_type"] = content_type
        badge_kinds = _discovery_author_badge_kinds(post)
        post["author_badge_kinds"] = badge_kinds
        reason = ""
        if content_filter == "video" and content_type != "video":
            reason = "non_video"
        elif content_filter == "non_video" and content_type == "video":
            reason = "video"
        elif exclude_badges and any(kind in exclude_badges for kind in badge_kinds):
            reason = "author_badge"
        elif _is_blocked_xiaohongshu_post(post):
            reason = "blocked_xiaohongshu_note"
        elif _is_blocked_weixin_video_post(post):
            reason = "weixin_video_login_page"
        elif str(post.get("platform") or "").strip().lower() == "instagram" and _is_empty_instagram_post(post):
            reason = "empty_instagram_post"
        if reason:
            removed.append({
                "rank": post.get("rank"),
                "title": _clean_discovery_text(post.get("title"), 120),
                "reason": reason,
                "content_type": content_type,
                "author_badge": _clean_discovery_text(post.get("author_badge") or post.get("author_domain"), 120),
            })
        else:
            kept.append(post)
    return {
        "ok": True,
        "before": len(source),
        "after": len(kept),
        "removed": len(removed),
        "removed_items": removed[:20],
        "exclude_badges": exclude_badges,
        "content_filter": content_filter,
        "posts": kept,
    }


def _discovery_post_identity(post):
    if not isinstance(post, dict):
        return ""
    platform = str(post.get("platform") or "").strip().lower()
    if platform == "tiktok":
        key = _tiktok_discovery_post_identity(post)
        if key:
            return key
    identity = _clean_discovery_text(post.get("identity_key"), 500)
    if identity:
        return "identity:" + identity.lower()
    url = _clean_discovery_text(post.get("url"), 500)
    if url:
        try:
            parsed = urllib.parse.urlparse(url)
            path = (parsed.path or "/").rstrip("/") or "/"
            return "url:" + urllib.parse.urlunparse((parsed.scheme, parsed.netloc, path, "", "", ""))
        except Exception:
            return "url:" + url.split("?", 1)[0].rstrip("/")
    title = _clean_discovery_text(post.get("title"), 180).lower()
    return ("title:" + title) if title else ""


def _normalize_discovery_identity_text(value, limit=180):
    text = _clean_discovery_text(value, limit).lower()
    if not text:
        return ""
    text = urllib.parse.unquote(text)
    text = re.sub(r"\s+", " ", text).strip()
    text = re.sub(r"[\u200b-\u200f\u202a-\u202e]", "", text)
    return text


def _tiktok_discovery_post_identity(post):
    identity = _clean_discovery_text(post.get("identity_key"), 500)
    url = _clean_discovery_text(post.get("url"), 1000)
    for value in (identity, url):
        match = re.search(r"/@([^/]+)/video/(\d{8,25})", value or "")
        if match:
            return "tiktok-video:%s:%s" % (match.group(1).lower(), match.group(2))
        match = re.search(r"tiktok-video:([^:|]+):(\d{8,25})", value or "", re.I)
        if match:
            return "tiktok-video:%s:%s" % (match.group(1).lower(), match.group(2))
    title = _normalize_discovery_identity_text(post.get("title") or post.get("source_text") or post.get("snippet"), 220)
    if title.startswith("pc_web_") or title in ("tiktok", "tiktok video"):
        title = ""
    author = _normalize_discovery_identity_text(post.get("author"), 120).lstrip("@")
    author_url = _clean_discovery_text(post.get("author_url"), 500)
    if not author and author_url:
        match = re.search(r"/@([^/?#]+)", author_url)
        if match:
            author = _normalize_discovery_identity_text(match.group(1), 120).lstrip("@")
    if title and author:
        return "tiktok-author-title:%s:%s" % (author, title)
    hash_source = ""
    for value in (identity, url):
        marker = "#tiktok-"
        if value and marker in value:
            hash_source = value.split(marker, 1)[1]
            break
    if hash_source:
        hash_text = urllib.parse.unquote(hash_source)
        parts = [
            _normalize_discovery_identity_text(part, 220)
            for part in hash_text.split("|")
            if part and not re.search(r"^(?:blob:|https?://|data:)", part, re.I)
        ]
        parts = [part for part in parts if part and not part.startswith("pc_web_")]
        if parts:
            hash_title = parts[0]
            hash_author = parts[1].lstrip("@") if len(parts) > 1 and len(parts[1]) <= 80 else ""
            if hash_author:
                return "tiktok-author-title:%s:%s" % (hash_author, hash_title)
            return "tiktok-title:%s" % hash_title
    if title:
        metric_bits = []
        for field in ("score", "comments", "shares", "reads"):
            value = post.get(field)
            metric_bits.append(str(value) if isinstance(value, int) else "-")
        return "tiktok-title-metrics:%s:%s" % (title, ":".join(metric_bits))
    return ""


def merge_discovery_candidate_posts(existing, incoming, limit=100):
    limit = max(1, int(limit or 100))
    merged = []
    index = {}
    for item in existing or []:
        if not isinstance(item, dict):
            continue
        key = _discovery_post_identity(item)
        if key and key in index:
            continue
        merged.append(item)
        if key:
            index[key] = item
        if len(merged) >= limit:
            break

    added = []
    for item in incoming or []:
        if not isinstance(item, dict) or len(merged) >= limit:
            continue
        key = _discovery_post_identity(item)
        if key and key in index:
            target = index[key]
            for field in (
                "identity_key", "title", "url", "community", "author", "author_url", "author_domain",
                "author_badge", "author_certification", "content_type", "created_at", "snippet", "source_text", "raw_text",
            ):
                if not target.get(field) and item.get(field):
                    target[field] = item.get(field)
            for field in ("score", "comments", "shares", "reads", "author_followers"):
                if target.get(field) is None and item.get(field) is not None:
                    target[field] = item.get(field)
            if not target.get("post_tags") and item.get("post_tags"):
                target["post_tags"] = item.get("post_tags")
            if item.get("author_badge_kinds"):
                merged_kinds = _clean_discovery_filter_badges(
                    list(target.get("author_badge_kinds") or []) + list(item.get("author_badge_kinds") or [])
                )
                if merged_kinds:
                    target["author_badge_kinds"] = merged_kinds
            if not target.get("media_items") and item.get("media_items"):
                target["media_items"] = item.get("media_items")
            if item.get("detail_fetched"):
                target["detail_fetched"] = True
            continue
        clone = dict(item)
        merged.append(clone)
        added.append(clone)
        if key:
            index[key] = clone

    for idx, item in enumerate(merged):
        item["rank"] = idx + 1
    return merged, added


def combine_discovery_detail_results(current, extra):
    current = current if isinstance(current, dict) else {}
    extra = extra if isinstance(extra, dict) else {}
    items = list(current.get("items") or [])
    items.extend(extra.get("items") or [])
    return {
        "ok": bool(current.get("ok", True) and extra.get("ok", True)),
        "count": len(items),
        "items": items,
        "skipped": False if items else bool(current.get("skipped") and extra.get("skipped")),
    }


def sort_discovery_posts_for_display(posts, platform=""):
    result = [item for item in (posts or []) if isinstance(item, dict)]
    if str(platform or "").lower() == "tiktok":
        def has_tiktok_video_url(item):
            return bool(re.search(r"tiktok\.com/@[^/]+/video/\d+", str(item.get("url") or "")))
        result.sort(key=lambda item: (1 if has_tiktok_video_url(item) else 0), reverse=True)
    if discovery_platform_strategy(platform).get("sort_by_metrics"):
        def metric_value(item, key):
            value = item.get(key)
            return value if isinstance(value, int) else -1
        result.sort(key=lambda item: (
            1 if str(platform or "").lower() == "tiktok" and re.search(r"tiktok\.com/@[^/]+/video/\d+", str(item.get("url") or "")) else 0,
            metric_value(item, "reads"),
            metric_value(item, "score"),
            metric_value(item, "comments"),
            metric_value(item, "shares"),
        ), reverse=True)
        for idx, item in enumerate(result):
            item["rank"] = idx + 1
    return result


def adaptive_discovery_sample_attempts(platform, target_count, risk_level="balanced"):
    try:
        target = max(1, min(50, int(target_count or 20)))
    except Exception:
        target = 20
    platform = str(platform or "").strip().lower()
    risk_level = str(risk_level or "").strip().lower()
    if platform == "tiktok":
        attempts = max(14, target + 10, int(target * 1.35))
        cap = 60
    elif platform == "reddit":
        attempts = max(8, target // 2 + 8, int(target * 0.8))
        cap = 42
    else:
        attempts = max(6, target // 2 + 6)
        cap = 30
    if risk_level == "safe":
        attempts = int(attempts * 1.15) + 1
    elif risk_level == "aggressive":
        attempts = max(6, int(attempts * 0.9))
    return min(cap, max(1, attempts))


def adaptive_discovery_browse_rounds(platform, target_count, risk_level="balanced"):
    try:
        target = max(1, min(50, int(target_count or 20)))
    except Exception:
        target = 20
    if discovery_platform_strategy(platform).get("sample_during_extract"):
        return 1
    rounds = max(2, min(12, int((target + 7) / 8)))
    if str(risk_level or "").lower() == "safe":
        rounds = min(12, rounds + 1)
    return rounds


def _analysis_iso(ts):
    if not ts:
        return None
    try:
        return datetime.datetime.fromtimestamp(float(ts)).astimezone().isoformat(timespec="seconds")
    except Exception:
        return None


def _analysis_num(value):
    return value if isinstance(value, int) and not isinstance(value, bool) else None


def _analysis_metric_text(value):
    if not isinstance(value, int) or isinstance(value, bool):
        return ""
    abs_value = abs(value)
    if abs_value >= 100000000:
        text = ("%.1f" if abs_value >= 1000000000 else "%.2f") % (value / 100000000.0)
        return re.sub(r"\.0+$", "", text).rstrip(".") + "亿"
    if abs_value >= 10000:
        text = ("%.1f" if abs_value >= 100000 else "%.2f") % (value / 10000.0)
        return re.sub(r"\.0+$", "", text).rstrip(".") + "万"
    return str(value)


def _analysis_text(value, limit=4000):
    return _clean_discovery_text(value, limit)


def _analysis_media_items(post):
    items = []
    for media in post.get("media_items") or []:
        if not isinstance(media, dict):
            continue
        items.append({
            "type": _analysis_text(media.get("type"), 40) or "image",
            "url": _analysis_text(media.get("url"), 1200),
            "poster": _analysis_text(media.get("poster") or media.get("thumbnail_url") or media.get("thumb_url"), 1200),
            "alt": _analysis_text(media.get("alt"), 500),
            "caption": _analysis_text(media.get("caption"), 1000),
            "has_frame": bool(media.get("frame_data_url")),
        })
    return items


def _analysis_tiktok_video_id(post):
    for value in (post.get("identity_key"), post.get("url")):
        text = str(value or "")
        match = re.search(r"/video/(\d{8,25})", text)
        if match:
            return match.group(1)
        match = re.search(r"tiktok-video:[^:|]+:(\d{8,25})", text, re.I)
        if match:
            return match.group(1)
    return ""


def _analysis_reddit_subreddit(post):
    community = _analysis_text(post.get("community"), 120)
    if community.lower().startswith("r/"):
        return community[2:]
    url = _analysis_text(post.get("url"), 1000)
    match = re.search(r"/r/([^/]+)/", url)
    return match.group(1) if match else ""


def _format_discovery_post_for_analysis(post, platform, captured_at=None):
    post = post if isinstance(post, dict) else {}
    platform = str(post.get("platform") or platform or "").strip().lower()
    score = _analysis_num(post.get("score"))
    comments = _analysis_num(post.get("comments"))
    shares = _analysis_num(post.get("shares"))
    reads = _analysis_num(post.get("reads"))
    author_followers = _analysis_num(post.get("author_followers"))
    captions = [
        _analysis_text(item, 1200)
        for item in (post.get("image_captions") or [])
        if _analysis_text(item, 1200)
    ]
    tags = [
        _analysis_text(item, 120)
        for item in (post.get("post_tags") or [])
        if _analysis_text(item, 120)
    ]
    item = {
        "rank": _analysis_num(post.get("rank")),
        "id": _analysis_text(post.get("identity_key") or _discovery_post_identity(post), 500),
        "dedupe_key": _discovery_post_identity(post),
        "platform": platform,
        "url": _analysis_text(post.get("url"), 1200),
        "title": _analysis_text(post.get("title"), 800),
        "author": _analysis_text(post.get("author"), 300),
        "author_id": _analysis_text(post.get("author_id") or post.get("author_unique_id"), 200),
        "author_url": _analysis_text(post.get("author_url"), 1200),
        "community": _analysis_text(post.get("community"), 300),
        "created_at": _analysis_text(post.get("created_at"), 120),
        "captured_at": captured_at,
        "content_type": _analysis_text(post.get("content_type"), 60),
        "source_text": _analysis_text(post.get("source_text") or post.get("snippet") or post.get("raw_text"), 6000),
        "snippet": _analysis_text(post.get("snippet"), 1200),
        "raw_text": _analysis_text(post.get("raw_text"), 6000),
        "image_captions": captions,
        "post_tags": tags,
        "metrics": {
            "likes": score,
            "comments": comments,
            "shares": shares,
            "plays": reads,
            "reads": reads,
            "author_followers": author_followers,
        },
        "metrics_text": {
            "likes": _analysis_metric_text(score),
            "comments": _analysis_metric_text(comments),
            "shares": _analysis_metric_text(shares),
            "plays": _analysis_metric_text(reads),
            "reads": _analysis_metric_text(reads),
            "author_followers": _analysis_metric_text(author_followers),
        },
        "media_items": _analysis_media_items(post),
        "detail_fetched": bool(post.get("detail_fetched")),
        "translation": _analysis_text(post.get("translation"), 4000),
        "language": _analysis_text(post.get("language") or post.get("detected_language"), 80),
    }
    if platform == "reddit":
        item.update({
            "subreddit": _analysis_reddit_subreddit(post),
            "post_kind": _analysis_text(post.get("post_kind") or post.get("content_type"), 80),
            "permalink": _analysis_text(post.get("permalink") or post.get("url"), 1200),
            "upvotes": score,
            "comment_count": comments,
            "is_promoted": bool(post.get("is_promoted") or post.get("promoted")),
            "detail_text_fetched": bool(post.get("detail_fetched") and item.get("source_text")),
        })
    if platform == "tiktok":
        item.update({
            "video_id": _analysis_tiktok_video_id(post),
            "author_unique_id": _analysis_text(post.get("author_unique_id") or post.get("author_id") or post.get("author"), 200).lstrip("@"),
            "hashtags": [tag.lstrip("#") for tag in tags if tag],
            "likes": score,
            "comments": comments,
            "shares": shares,
            "plays": reads,
            "author_followers": author_followers,
            "frame_captured": any(media.get("has_frame") for media in item["media_items"]),
        })
    return item


def build_discovery_analysis_payload(result, started_at=None, finished_at=None, job_id=None):
    result = result if isinstance(result, dict) else {}
    platform = str(result.get("platform") or "").strip().lower()
    posts = result.get("posts") if isinstance(result.get("posts"), list) else []
    captured_at = _analysis_iso(finished_at or time.time())
    target = _analysis_num(result.get("target_count")) or len(posts)
    actual = _analysis_num(result.get("actual_count")) or len(posts)
    payload = {
        "ok": bool(result.get("ok", True)),
        "job_id": job_id or "",
        "platform": platform,
        "platform_name": result.get("platform_name") or PLATFORM_NAMES.get(platform, platform),
        "browser_mode": result.get("browser_mode"),
        "search_keyword": result.get("search_keyword") or "",
        "search_url": result.get("search_url") or "",
        "search_mode": bool(result.get("search_mode")),
        "target_count": target,
        "actual_count": actual,
        "shortfall": max(0, int(target or 0) - int(actual or 0)),
        "started_at": _analysis_iso(started_at),
        "finished_at": captured_at,
        "duration_ms": int(max(0, (float(finished_at or time.time()) - float(started_at or time.time())) * 1000)) if started_at else None,
        "warnings": list(result.get("warnings") or []),
        "filter_result": result.get("filter_result") or {},
        "items": [
            _format_discovery_post_for_analysis(post, platform, captured_at=captured_at)
            for post in posts
            if isinstance(post, dict)
        ],
    }
    if platform not in ("reddit", "tiktok"):
        payload["note"] = "当前 JSON 汇总主要用于 Reddit/TikTok，其他平台字段可能不完整"
    return payload


def navigate_from_login_to_discovery(page, discover_url, risk_level="balanced"):
    try:
        nav = navigate_chrome_page(page, discover_url)
    except Exception as exc:
        app_log("warn", "discovery.navigate_failed_open_new", url=discover_url, error=str(exc))
        open_result = open_in_chrome(discover_url)
        page = find_chrome_page_by_url(discover_url, timeout=12)
        return page, {
            "ok": True,
            "mode": "open_new",
            "url": discover_url,
            "open_result": open_result,
        }
    human_pause(risk_level, "step_pause")
    try:
        page = find_chrome_page_by_url(discover_url, timeout=8)
    except Exception:
        pass
    return page, {
        "ok": True,
        "mode": "same_tab",
        "url": discover_url,
        "navigate_result": nav,
    }


# 关键词搜索：不拼搜索页 URL，而是在站内真人点击搜索框、输入关键词、回车/点「查看全部」
SEARCH_BOX_SPECS = {
    "reddit": {
        "inputs": ['textarea[name="q"]', 'faceplate-search-input textarea', 'input[name="q"]', 'faceplate-search-input input', 'input[type="search"]', 'input[placeholder*="Search" i]', 'input[placeholder*="搜索"]'],
        "triggers": ['faceplate-search-input', 'reddit-search-large', 'form[role="search"]'],
        "submit": "enter",
    },
    "tiktok": {
        "inputs": ['input[data-e2e="search-user-input"]', 'input[type="search"]'],
        "triggers": ['button[data-e2e="nav-search"]', '[data-e2e="nav-search"]', 'button[data-e2e="search-box-button"]'],
        "submit": "enter",
    },
    "instagram": {
        "inputs": ['input[placeholder="Search"]', 'input[placeholder="搜索"]', 'input[aria-label="Search input"]', 'input[type="text"]'],
        "triggers": ['svg[aria-label="Search"]', 'svg[aria-label="搜索"]'],
        "submit": "enter",
    },
    "x": {
        "inputs": ['input[data-testid="SearchBox_Search_Input"]', 'input[aria-label="Search query"]'],
        "triggers": ['a[href="/explore"]'],
        "submit": "enter",
    },
    "product_hunt": {
        "inputs": ['input[placeholder^="Search"]'],
        "triggers": [],
        "submit": "link",
        "submit_link": 'a[href^="/search?q="]',
    },
}

SEARCH_FIND_JS = r"""
(() => {
  const selectors = %s;
  const deepAll = (root, sel, out) => {
    try { root.querySelectorAll(sel).forEach(el => out.push(el)); } catch (_) {}
    root.querySelectorAll('*').forEach(el => { if (el.shadowRoot) deepAll(el.shadowRoot, sel, out); });
    return out;
  };
  for (const sel of selectors) {
    const hits = deepAll(document, sel, []);
    for (const el of hits) {
      const target = el.closest ? (el.closest('a,button,[role="button"]') || el) : el;
      const r = (sel.indexOf('svg') === 0 ? target : el).getBoundingClientRect();
      if (r.width >= 8 && r.height >= 8 && r.bottom > 0 && r.right > 0 && r.top < innerHeight) {
        return { ok: true, selector: sel, x: Math.round(r.left + r.width / 2), y: Math.round(r.top + r.height / 2), w: Math.round(r.width), h: Math.round(r.height) };
      }
    }
  }
  return { ok: false };
})()
"""


def _search_find(page, selectors):
    expr = SEARCH_FIND_JS % json.dumps(selectors)
    try:
        return send_chrome_command(page["webSocketDebuggerUrl"], "Runtime.evaluate", {
            "expression": expr, "returnByValue": True,
        }, timeout=8).get("result", {}).get("result", {}).get("value") or {"ok": False}
    except Exception:
        return {"ok": False}


def _search_focused_input(page):
    try:
        return bool(send_chrome_command(page["webSocketDebuggerUrl"], "Runtime.evaluate", {
            "expression": "(() => { let a = document.activeElement; while (a && a.shadowRoot && a.shadowRoot.activeElement) a = a.shadowRoot.activeElement; "
                          "return !!a && (a.tagName === 'INPUT' || a.tagName === 'TEXTAREA' || a.isContentEditable); })()",
            "returnByValue": True,
        }, timeout=5).get("result", {}).get("result", {}).get("value"))
    except Exception:
        return False


def _instagram_pick_hashtag(page, tag, risk_level, steps):
    """搜索面板里点「#tag」话题项（精确匹配优先，其次同前缀的第一个话题），等待进入话题页。"""
    exact = '/explore/tags/%s/' % tag
    expr = SEARCH_FIND_JS % json.dumps(['a[href="%s"]' % exact])
    prefix_expr = SEARCH_FIND_JS % json.dumps(['a[href^="/explore/tags/"]'])
    item = {"ok": False}
    for attempt in range(20):
        for js in (expr, prefix_expr):
            try:
                item = send_chrome_command(page["webSocketDebuggerUrl"], "Runtime.evaluate", {
                    "expression": js, "returnByValue": True,
                }, timeout=8).get("result", {}).get("result", {}).get("value") or {"ok": False}
            except Exception:
                item = {"ok": False}
            if item.get("ok"):
                steps.append("hashtag_exact" if js is expr else "hashtag_prefix")
                break
        if item.get("ok"):
            break
        time.sleep(0.5)
    if not item.get("ok"):
        return {"ok": False, "error": "搜索联想里没有话题「#%s」（可能该话题不存在或联想未加载）" % tag, "steps": steps}
    human_chrome_click(page, item["x"], item["y"], risk_level)
    steps.append("click_hashtag")
    final_url = ""
    for _ in range(25):
        time.sleep(0.5)
        try:
            final_url = (discovery_page_state(page) or {}).get("url") or ""
        except Exception:
            final_url = ""
        # 当前网页版点话题会跳到 /explore/search/keyword/?q=%23tag（话题帖子搜索页），
        # 老版本是 /explore/tags/<tag>/，两种都认
        if "/explore/tags/" in final_url or "/explore/search" in final_url:
            break
    if "/explore/tags/" not in final_url and "/explore/search" not in final_url:
        return {"ok": False, "error": "点击话题后没有进入话题页", "steps": steps, "url": final_url}
    time.sleep(2.0)
    return {"ok": True, "steps": steps, "url": final_url, "hashtag": tag}


def human_search_by_box(page, platform, keyword, risk_level="balanced"):
    """站内真人搜索：点搜索框 → 输入关键词 → 回车（PH 点「View All Products」）。失败返回 ok=False 和原因。"""
    spec = SEARCH_BOX_SPECS.get(platform)
    if not spec:
        return {"ok": False, "error": "该平台没有配置搜索框"}
    steps = []
    box = {"ok": False}
    for _ in range(25):
        box = _search_find(page, spec["inputs"])
        if box.get("ok"):
            break
        time.sleep(0.4)
    if not box.get("ok"):
        trigger = {"ok": False}
        for _ in range(10):
            trigger = _search_find(page, spec["triggers"]) if spec.get("triggers") else {"ok": False}
            if trigger.get("ok"):
                break
            time.sleep(0.4)
        if not trigger.get("ok"):
            return {"ok": False, "error": "页面上找不到搜索框（可能未登录或被拦截）", "steps": steps}
        human_chrome_click(page, trigger["x"], trigger["y"], risk_level)
        steps.append("click_trigger:" + str(trigger.get("selector")))
        human_pause(risk_level, "step_pause")
        for _ in range(15):
            box = _search_find(page, spec["inputs"])
            if box.get("ok"):
                break
            time.sleep(0.4)
        if not box.get("ok"):
            return {"ok": False, "error": "点开搜索入口后仍找不到输入框", "steps": steps}
    ig_tag = ""
    if platform == "instagram":
        # IG 帖子搜索：像真人一样输入「#话题」，再点下拉里的话题项进话题页
        ig_tag = instagram_hashtag(keyword)
        if not ig_tag:
            return {"ok": False, "error": "Instagram 搜索词里没有可用的话题字符", "steps": steps}
        keyword = "#" + ig_tag
    human_clear_and_insert_text(page, box["x"], box["y"], keyword, risk_level=risk_level)
    steps.append("typed:" + keyword)
    if not _search_focused_input(page):
        return {"ok": False, "error": "点击搜索框后输入框没有获得焦点", "steps": steps}
    human_pause(risk_level, "step_pause")
    time.sleep(1.2)
    if platform == "instagram":
        return _instagram_pick_hashtag(page, ig_tag, risk_level, steps)
    if spec.get("submit") == "link":
        link = {"ok": False}
        for _ in range(15):
            link = _search_find(page, [spec["submit_link"]])
            if link.get("ok"):
                break
            time.sleep(0.4)
        if not link.get("ok"):
            return {"ok": False, "error": "搜索下拉里没有「查看全部」入口", "steps": steps}
        human_chrome_click(page, link["x"], link["y"], risk_level)
        steps.append("click_view_all")
        # 站内点击是客户端路由，页面里没有内嵌的搜索结果 JSON；在搜索页上刷新一次让服务端把结果带出来
        time.sleep(2.0)
        try:
            send_chrome_command(page["webSocketDebuggerUrl"], "Page.reload", {}, timeout=15)
            steps.append("reload")
            time.sleep(3.0)
        except Exception:
            pass
    elif platform == "tiktok":
        # TikTok 的搜索框回车不会提交（实测停在首页，抓到的是推荐流）；
        # 输入后下拉里有「View all results for “xx”」，像真人一样点它才会进入 /search?q=xx
        link = {"ok": False}
        for _ in range(15):
            link = _search_find(page, ['li[data-e2e="sug-more"]', '[data-e2e="sug-more"]'])
            if link.get("ok"):
                break
            time.sleep(0.4)
        if link.get("ok"):
            human_chrome_click(page, link["x"], link["y"], risk_level)
            steps.append("click_view_all")
        else:
            send_chrome_key(page, "Enter", code="Enter", text="\r")
            steps.append("enter")
    else:
        send_chrome_key(page, "Enter", code="Enter", text="\r")
        steps.append("enter")
    time.sleep(2.0)
    state = {}
    try:
        state = discovery_page_state(page) or {}
    except Exception:
        state = {}
    final_url = state.get("url") or ""
    if platform == "tiktok":
        # TikTok 回车后必须进入 /search 页；之前没校验，回车没提交时停在首页，
        # 后面抓到的是推荐流（和关键词无关）却被判成搜索成功。SPA 跳转可能慢，轮询几秒。
        for _ in range(10):
            if "/search" in final_url:
                break
            time.sleep(0.8)
            try:
                final_url = (discovery_page_state(page) or {}).get("url") or final_url
            except Exception:
                pass
        if "/search" not in final_url:
            return {"ok": False, "error": "TikTok 回车后没有进入搜索结果页（停在 %s），已停止以免抓到推荐流" % final_url[:80],
                    "steps": steps, "url": final_url}
    if platform == "instagram" and "/explore/search" not in final_url and "/explore/tags/" not in final_url:
        return {"ok": False, "error": "Instagram 回车后只出现账号联想，没有进入帖子搜索结果页", "steps": steps, "url": final_url}
    return {"ok": True, "steps": steps, "url": final_url}


def _xhs_click_text(page, text, min_left=0, max_left=99999, risk_level="balanced"):
    """按可见文本找元素并真人点击（可限定左侧区域，避开同名菜单）。"""
    expression = """
    (() => {
      const want = %s;
      const norm = (s) => (s || '').replace(/\\s+/g, '').trim();
      const nodes = Array.from(document.querySelectorAll('a,div,span,li,button'))
        .filter((el) => {
          const r = el.getBoundingClientRect();
          if (r.width < 8 || r.height < 8) return false;
          if (r.left < %d || r.left > %d) return false;
          if (r.top < 0 || r.bottom > innerHeight + 2 || r.right > innerWidth + 2) return false;
          return norm(el.innerText || el.textContent) === want;
        });
      if (!nodes.length) return null;
      nodes.sort((a, b) => {
        const ra = a.getBoundingClientRect(), rb = b.getBoundingClientRect();
        return (ra.top - rb.top) || (ra.left - rb.left);
      });
      // 同位置常有容器/文本多层，优先点带 href 的 <a>，否则点最内层
      const inner = nodes.find((el) => el.closest && el.closest('a[href]')) || nodes[nodes.length - 1] || nodes[0];
      const el = (inner.closest && inner.closest('a[href]')) || inner;
      el.scrollIntoView({block: 'center'});
      const r = el.getBoundingClientRect();
      return {x: r.left + r.width / 2, y: r.top + r.height / 2, cls: String(el.className || '').slice(0, 40), tag: el.tagName};
    })()
    """ % (json.dumps(text), int(min_left), int(max_left))
    raw = send_chrome_command(page["webSocketDebuggerUrl"], "Runtime.evaluate",
                              {"expression": expression, "returnByValue": True}, timeout=10)
    value = ((raw.get("result") or {}).get("result") or {}).get("value")
    if not value:
        return {"ok": False, "detail": "没找到可见文本：%s" % text}
    human_chrome_click(page, value["x"], value["y"], risk_level)
    return {"ok": True, "text": text, "x": value["x"], "y": value["y"], "cls": value.get("cls")}


def _xhs_rate_limited(page):
    """页面出现「访问频繁/安全验证」等文案时认为被限流。"""
    try:
        raw = send_chrome_command(
            page["webSocketDebuggerUrl"], "Runtime.evaluate",
            {"expression": "JSON.stringify({limited: /访问频繁|操作频繁|安全验证|请完成验证|休息一下|稍后再试/.test(document.body.innerText || '')})",
             "returnByValue": True}, timeout=6)
        value = ((raw.get("result") or {}).get("result") or {}).get("value") or "{}"
        return bool(json.loads(value).get("limited"))
    except Exception:
        return False


def _xhs_wait_profile_tab(page, timeout=12):
    """等个人页的 笔记/收藏/点赞 标签栏渲染出来（点得太早会点空）。"""
    deadline = time.time() + timeout
    while time.time() < deadline:
        try:
            raw = send_chrome_command(
                page["webSocketDebuggerUrl"], "Runtime.evaluate",
                {"expression": "document.querySelectorAll('.reds-tab-item').length", "returnByValue": True},
                timeout=6)
            if int(((raw.get("result") or {}).get("result") or {}).get("value") or 0) >= 2:
                return True
        except Exception:
            pass
        time.sleep(0.8)
    return False


def _xhs_current_url(page):
    try:
        return str(discovery_page_state(page).get("url") or "")
    except Exception:
        return ""


def open_xiaohongshu_favorites(page, risk_level="balanced", timeout=30):
    """按真人路径进收藏页：点左侧「我」→ 个人页点「收藏」→ 校验真的切到 tab=fav。"""
    steps = []
    click_me = _xhs_click_text(page, "我", min_left=0, max_left=220, risk_level=risk_level)
    steps.append({"step": "click_me", **click_me})
    if click_me.get("ok"):
        deadline = time.time() + 14
        while time.time() < deadline:
            time.sleep(1.2)
            if "/user/profile/" in _xhs_current_url(page):
                break
        human_pause(risk_level, "step_pause")
        time.sleep(2.0)

    tab_ready = _xhs_wait_profile_tab(page, timeout=12)
    steps.append({"step": "wait_tabs", "ok": tab_ready})
    switched = False
    for attempt in range(2):
        click_fav = _xhs_click_text(page, "收藏", min_left=260, risk_level=risk_level)
        steps.append({"step": "click_favorites_tab_%d" % (attempt + 1), **click_fav})
        if not click_fav.get("ok"):
            break
        deadline = time.time() + 8
        while time.time() < deadline:
            time.sleep(1.2)
            if "tab=fav" in _xhs_current_url(page):
                switched = True
                break
        if switched:
            break
        app_log("warn", "discovery.xhs_favorites_tab_not_switched", attempt=attempt + 1,
                url=_xhs_current_url(page)[:120])
        human_pause(risk_level, "step_pause")
        time.sleep(2.0)
    steps.append({"step": "tab_switched", "ok": switched})

    # 点不动就用 uid 直接开收藏页（此时已经在个人页，URL 里就带 uid）
    fav_url = _xhs_current_url(page)
    if not switched:
        try:
            target = resolve_xiaohongshu_favorites_url(page)
            navigate_chrome_page(page, target)
            wait_for_discovery_page_ready(page, target, timeout=14)
            fav_url = _xhs_current_url(page)
            steps.append({"step": "navigate_fallback", "ok": True, "url": fav_url[:120]})
        except Exception as exc:
            steps.append({"step": "navigate_fallback", "ok": False, "error": str(exc)[:120]})

    # 收藏页是图文瀑布流，多给点时间加载
    human_pause(risk_level, "step_pause")
    time.sleep(3.0)
    ready = wait_for_xiaohongshu_notes(page, timeout=timeout)
    url = _xhs_current_url(page)
    on_fav = "tab=fav" in url
    ok = on_fav   # 已经在收藏标签就算成功；收藏为空是业务上的空，不该反复重开页面
    app_log("info", "discovery.xhs_favorites_opened", ok=ok, on_fav=on_fav, url=url[:120],
            notes=(ready.get("state") or {}).get("notes"), steps=[s.get("step") for s in steps])
    return {"ok": ok, "on_fav": on_fav, "steps": steps, "state": ready.get("state") or {}, "url": url}


def resolve_xiaohongshu_favorites_url(page):
    """从已登录的小红书页面读 userId，拼出「我的收藏」地址。"""
    # uid 取法按可靠性排序：左侧「我」链接 > 当前 URL > __INITIAL_STATE__ 里的嵌套字段
    script = ("(() => {"
              "  const pick = (v) => (v && String(v).trim()) || '';"
              "  let uid = '';"
              "  const meA = Array.from(document.querySelectorAll('a[href*=\"/user/profile/\"]'))"
              "    .find((a) => a.getBoundingClientRect().left < 220);"
              "  if (meA) { const m = (meA.getAttribute('href') || '').match(/\\/user\\/profile\\/([0-9a-zA-Z]+)/); if (m) uid = m[1]; }"
              "  if (!uid) { const m = location.href.match(/\\/user\\/profile\\/([0-9a-zA-Z]+)/); if (m) uid = m[1]; }"
              "  const st = window.__INITIAL_STATE__ || {};"
              "  if (!uid) uid = pick(st.user && st.user.userId)"
              "    || pick(st.user && st.user.userInfo && st.user.userInfo.userId)"
              "    || pick(st.userInfo && st.userInfo.userId);"
              "  return JSON.stringify({uid: uid,"
              "    logged_out: /登录后查看|扫码登录|手机号登录/.test(document.body.innerText || '')});"
              "})()")
    raw = send_chrome_command(page["webSocketDebuggerUrl"], "Runtime.evaluate",
                              {"expression": script, "returnByValue": True}, timeout=10)
    value = ((raw.get("result") or {}).get("result") or {}).get("value") or "{}"
    state = json.loads(value)
    uid = str(state.get("uid") or "").strip()
    if not uid:
        raise RuntimeError("小红书收藏页需要先登录：请在「Cookie 管理」里扫码登录后再抓")
    return "https://www.xiaohongshu.com/user/profile/%s?tab=fav" % uid


def wait_for_xiaohongshu_notes(page, timeout=20):
    """等小红书笔记卡片出现；同时识别「登录后查看搜索结果」的遮挡。"""
    deadline = time.time() + max(4, timeout)
    last = {"notes": 0, "login_required": False}
    while time.time() < deadline:
        try:
            raw = send_chrome_command(
                page["webSocketDebuggerUrl"], "Runtime.evaluate",
                {"expression": "JSON.stringify({n: document.querySelectorAll('a[href*=\"/explore/\"], a[href*=\"/search_result/\"]').length,"
                               " wall: (document.body.innerText||'').indexOf('登录后查看搜索结果') >= 0 || (document.body.innerText||'').indexOf('登录后查看更多') >= 0})",
                 "returnByValue": True}, timeout=8)
            value = ((raw.get("result") or {}).get("result") or {}).get("value") or "{}"
            last = json.loads(value)
        except Exception as exc:
            last = {"notes": 0, "login_required": False, "error": str(exc)[:120]}
        if last.get("notes"):
            return {"ok": True, "state": last}
        if last.get("login_required"):
            return {"ok": False, "reason": "login_required", "state": last}
        time.sleep(1.2)
    return {"ok": False, "reason": "no_notes", "state": last}


def prepare_discovery_platform(platform, page, progress, login_warmup, browser_mode="headed", search_mode=False):
    if platform == "xiaohongshu" and search_mode:
        progress.append({"key": "xhs_search_ready", "label": "等待小红书搜索结果", "status": "running", "percent": 12})
        ready = wait_for_xiaohongshu_notes(page, timeout=25)
        login_warmup["xhs_search_ready"] = ready
        progress[-1]["status"] = "done" if ready.get("ok") else "warn"
        if not ready.get("ok") and ready.get("reason") == "login_required":
            raise RuntimeError("小红书搜索需要登录，请先点「打开登录页」扫码登录后再抓")
        return ready
    if platform == "reddit" and search_mode:
        progress.append({
            "key": "reddit_search_ready",
            "label": "等待 Reddit 搜索结果加载",
            "status": "running",
            "percent": 12,
        })
        result_ready = wait_for_reddit_search_results(
            page,
            timeout=12 if str(browser_mode).lower() == "hidden" else 20,
        )
        login_warmup["reddit_search_ready"] = result_ready
        progress[-1]["status"] = "done" if result_ready.get("ok") else "warn"
        if not result_ready.get("ok"):
            app_log("warn", "discovery.reddit_search_not_ready", browser_mode=browser_mode, state=result_ready)
        return {"ok": bool(result_ready.get("ok")), "reddit_search_ready": result_ready}
    if platform != "tiktok":
        return {"ok": True, "skipped": True}
    hidden = str(browser_mode or "").strip().lower() == "hidden"
    progress.append({
        "key": "feed_ready",
        "label": "等待 TikTok 搜索结果加载" if search_mode else "等待 TikTok 首页加载",
        "status": "running",
        "percent": 12,
    })
    if search_mode:
        home_reset = {"ok": True, "skipped": True, "reason": "search_mode"}
    else:
        home_reset = reset_tiktok_to_home(page, timeout=18 if browser_mode == "headless" else 24)
        if not home_reset.get("ok"):
            app_log("warn", "discovery.tiktok_home_reset_incomplete", browser_mode=browser_mode, state=home_reset)
    login_warmup["home_reset"] = home_reset
    feed_ready = wait_for_tiktok_feed_ready(page, timeout=10 if search_mode else (18 if hidden else (36 if browser_mode == "headless" else 48)))
    login_warmup["feed_ready"] = feed_ready
    if not feed_ready.get("ok"):
        app_log("warn", "discovery.tiktok_feed_not_ready", browser_mode=browser_mode, state=feed_ready)
    progress[-1]["label"] = "等待 TikTok 搜索结果渲染" if search_mode else "等待 TikTok 左侧栏目渲染"
    if search_mode:
        sidebar_ready = {"ok": True, "skipped": True, "reason": "search_mode"}
    else:
        sidebar_ready = wait_for_tiktok_sidebar_ready(page, timeout=8 if hidden else (32 if browser_mode == "headless" else 45))
    login_warmup["sidebar_ready"] = sidebar_ready
    if not sidebar_ready.get("ok"):
        app_log("warn", "discovery.tiktok_sidebar_not_ready", browser_mode=browser_mode, state=sidebar_ready)
    progress[-1]["label"] = "等待 TikTok 视频信息渲染"
    video_info_ready = wait_for_tiktok_video_info_ready(page, timeout=8 if hidden else (24 if browser_mode == "headless" else 36))
    login_warmup["video_info_ready"] = video_info_ready
    if not video_info_ready.get("ok"):
        app_log("warn", "discovery.tiktok_video_info_not_ready", browser_mode=browser_mode, state=video_info_ready)
    progress[-1]["status"] = "done" if (sidebar_ready.get("ok") and video_info_ready.get("ok")) else "warn"
    return {
        "ok": bool(feed_ready.get("ok") and sidebar_ready.get("ok") and video_info_ready.get("ok")),
        "feed_ready": feed_ready,
        "sidebar_ready": sidebar_ready,
        "video_info_ready": video_info_ready,
    }


def advance_tiktok_feed(page, risk_level="balanced", browser_mode="headed", round_index=1):
    headless = str(browser_mode or "").strip().lower() == "headless"
    try:
        state = discovery_page_state(page)
    except Exception as exc:
        state = {"w": 1280, "h": 800, "error": str(exc)[:180]}
    width = max(640, int(state.get("w") or 1280))
    height = max(520, int(state.get("h") or 800))
    x = random.randint(int(width * 0.46), int(width * 0.62))
    y = random.randint(int(height * 0.46), int(height * 0.68))
    waited = wait_for_post_rate_limit()
    action = {
        "round": round_index,
        "mode": "headless_tiktok_scroll" if headless else "headed_tiktok_scroll",
        "waited_seconds": waited,
        "state_before": state,
    }
    if not headless:
        try:
            send_chrome_command(page["webSocketDebuggerUrl"], "Page.bringToFront", {}, timeout=3)
        except Exception as exc:
            action["bring_error"] = str(exc)[:180]
        try:
            action["hover"] = human_chrome_hover(page, x, y, risk_level)
        except Exception as exc:
            action["hover_error"] = str(exc)[:180]
    try:
        for key_name, code_name, vk_code in (("ArrowDown", "ArrowDown", 40), ("PageDown", "PageDown", 34)):
            for event_type in ("keyDown", "keyUp"):
                send_chrome_command(page["webSocketDebuggerUrl"], "Input.dispatchKeyEvent", {
                    "type": event_type,
                    "key": key_name,
                    "code": code_name,
                    "windowsVirtualKeyCode": vk_code,
                    "nativeVirtualKeyCode": vk_code,
                }, timeout=3)
            time.sleep(0.15)
        action["key_advance"] = True
    except Exception as exc:
        action["key_advance_error"] = str(exc)[:180]
    try:
        send_chrome_command(page["webSocketDebuggerUrl"], "Runtime.evaluate", {
            "expression": """
(() => {
  try { document.body && document.body.focus && document.body.focus(); } catch (_) {}
  const target = document.querySelector('video') || document.querySelector('[data-e2e*="feed"], main, body');
  try {
    target && target.dispatchEvent(new WheelEvent('wheel', {bubbles: true, cancelable: true, deltaY: Math.round(window.innerHeight * 0.96)}));
  } catch (_) {}
  return {
    url: location.href,
    scrollY: Math.round(window.scrollY || document.documentElement.scrollTop || document.body.scrollTop || 0),
    active: document.activeElement ? document.activeElement.tagName : ''
  };
})()
""",
            "returnByValue": True,
            "awaitPromise": True,
        }, timeout=4).get("result", {}).get("result", {}).get("value")
    except Exception as exc:
        action["wheel_event_error"] = str(exc)[:180]
    if headless:
        try:
            scroll_result = send_chrome_command(page["webSocketDebuggerUrl"], "Runtime.evaluate", {
                "expression": """
(() => {
  const before = Math.round(window.scrollY || document.documentElement.scrollTop || document.body.scrollTop || 0);
  const delta = Math.round((window.innerHeight || 900) * 0.96);
  const scrollers = Array.from(document.querySelectorAll('body, body *')).filter(el => {
    try {
      const style = getComputedStyle(el);
      const overflow = style.overflowY || style.overflow;
      return /(auto|scroll)/.test(overflow) && el.scrollHeight > el.clientHeight + 120;
    } catch (_) {
      return false;
    }
  }).sort((a, b) => (b.scrollHeight - b.clientHeight) - (a.scrollHeight - a.clientHeight));
  const scroller = scrollers[0] || null;
  const containerBefore = scroller ? Math.round(scroller.scrollTop || 0) : null;
  window.scrollBy(0, delta);
  document.documentElement.scrollTop = Math.max(document.documentElement.scrollTop || 0, before + delta);
  document.body.scrollTop = Math.max(document.body.scrollTop || 0, before + delta);
  if (scroller) scroller.scrollTop = Math.max(scroller.scrollTop || 0, containerBefore + delta);
  window.dispatchEvent(new Event('scroll'));
  if (scroller) scroller.dispatchEvent(new Event('scroll', {bubbles: true}));
  return {
    mode: 'js_scroll',
    before,
    after: Math.round(window.scrollY || document.documentElement.scrollTop || document.body.scrollTop || 0),
    delta,
    containerBefore,
    containerAfter: scroller ? Math.round(scroller.scrollTop || 0) : null,
    containerTag: scroller ? scroller.tagName : ''
  };
})()
""",
                "returnByValue": True,
                "awaitPromise": True,
            }, timeout=4).get("result", {}).get("result", {}).get("value")
            action["scroll_result"] = scroll_result
        except Exception as exc:
            action["scroll_error"] = str(exc)[:180]
    else:
        try:
            send_chrome_command(page["webSocketDebuggerUrl"], "Input.dispatchMouseEvent", {
                "type": "mouseWheel",
                "x": x,
                "y": y,
                "deltaX": 0,
                "deltaY": int(height * random.uniform(0.84, 1.08)),
            }, timeout=5)
        except Exception as exc:
            action["wheel_error"] = str(exc)[:180]
    action["pause_seconds"] = round(human_pause(risk_level, "step_pause"), 3)
    try:
        action["state_after"] = discovery_page_state(page)
    except Exception as exc:
        action["state_after"] = {"error": str(exc)[:180]}
    return action


def sample_tiktok_discovery_posts(page, extract_limit, candidate_limit, target_count=None, browse_result=None, progress=None, rounds=None, risk_level="balanced", browser_mode="headed", job_id=None, search_mode=False):
    progress = progress if isinstance(progress, list) else []
    browse_result = browse_result if isinstance(browse_result, dict) else {}
    candidate_posts = []
    added_total = []
    sample_counts = []
    target = max(1, min(50, int(target_count or extract_limit or candidate_limit or 5)))
    candidate_limit_value = max(target, int(candidate_limit or target))
    collect_limit = min(candidate_limit_value, max(target, target + max(6, target // 2)))
    max_attempts = adaptive_discovery_sample_attempts("tiktok", target, risk_level=risk_level)
    stop_after_no_new = 4 if target >= 12 else 3
    min_attempts_before_no_new_stop = min(max_attempts, max(4, min(target // 2, 12)))
    no_new_rounds = 0
    last_extract = {"ok": True, "count": 0, "posts": []}
    sample_progress_index = None
    if progress is not None:
        progress.append({
            "key": "tiktok_sample",
            "label": "逐条采样 TikTok",
            "status": "running",
            "percent": 22,
        })
        sample_progress_index = len(progress) - 1
        _discovery_job_live_update(
            job_id,
            progress=progress,
            posts=candidate_posts[:target],
            platform="tiktok",
            target_count=target,
            msg="开始逐条采样 TikTok 0/%s" % target,
        )
    start_reset = (
        {"ok": True, "skipped": True, "reason": "search_mode"}
        if search_mode
        else reset_tiktok_to_home(page, timeout=10 if str(browser_mode).lower() == "headless" else 14)
    )
    browse_result["tiktok_sample_home_reset"] = start_reset
    if not start_reset.get("ok"):
        app_log("warn", "discovery.tiktok_sample_home_reset_incomplete", state=start_reset)
    ready = (browse_result.get("tiktok_sample_ready") or {})
    if not ready:
        ready = wait_for_tiktok_feed_ready(page, timeout=6 if str(browser_mode).lower() == "headless" else 8)
    browse_result["tiktok_sample_ready"] = ready
    for attempt in range(max_attempts):
        if attempt > 0:
            action = advance_tiktok_feed(page, risk_level=risk_level, browser_mode=browser_mode, round_index=attempt)
            browse_result.setdefault("tiktok_sample_actions", []).append(action)
            ready_timeout = 3 if str(risk_level or "").lower() in ("fast", "aggressive") else (4 if str(browser_mode).lower() == "headless" else 5)
            ready = wait_for_tiktok_video_info_ready(page, timeout=ready_timeout)
        extract = extract_discovery_posts(page, "tiktok", limit=max(extract_limit, target))
        last_extract = extract if isinstance(extract, dict) else last_extract
        before_count = len(candidate_posts)
        extracted_posts = _filter_valid_tiktok_posts((extract or {}).get("posts") or [])
        candidate_posts, added_posts = merge_discovery_candidate_posts(
            candidate_posts,
            extracted_posts,
            limit=collect_limit,
        )
        added_total.extend(added_posts)
        state = (extract or {}).get("state") or {}
        sample_counts.append({
	            "attempt": attempt + 1,
	            "extracted": (extract or {}).get("count", 0),
	            "extracted_with_url": len(extracted_posts),
	            "added": len(added_posts),
            "candidate_count": len(candidate_posts),
            "url": state.get("url"),
            "scrollY": state.get("scrollY"),
            "ready": bool((ready or {}).get("ok")),
        })
        if sample_progress_index is not None:
            progress[sample_progress_index]["label"] = "逐条采样 TikTok %s/%s（第 %s 轮）" % (
                min(len(candidate_posts), target),
                target,
                attempt + 1,
            )
            progress[sample_progress_index]["percent"] = min(55, 22 + int((min(len(candidate_posts), target) / max(1, target)) * 33))
        _discovery_job_live_update(
            job_id,
            progress=progress,
            posts=candidate_posts[:target],
            platform="tiktok",
            target_count=target,
            sample_rounds=attempt + 1,
            msg="TikTok 已抓 %s/%s 条，第 %s 轮新增 %s 条" % (
                min(len(candidate_posts), target),
                target,
                attempt + 1,
                len(added_posts),
            ),
        )
        if len(candidate_posts) >= target:
            break
        if len(candidate_posts) == before_count:
            no_new_rounds += 1
        else:
            no_new_rounds = 0
        if (
            candidate_posts
            and attempt + 1 >= min_attempts_before_no_new_stop
            and no_new_rounds >= stop_after_no_new
        ):
            break
    if search_mode and any(not (post or {}).get("media_items") for post in candidate_posts[:target]):
        # 搜索卡片封面是懒加载的，第一轮提取时常常还没出图；停一下再提一次补封面
        time.sleep(1.2)
        retry_extract = extract_discovery_posts(page, "tiktok", limit=max(extract_limit, target))
        if isinstance(retry_extract, dict) and retry_extract.get("posts"):
            candidate_posts, retry_added = merge_discovery_candidate_posts(
                candidate_posts,
                _filter_valid_tiktok_posts(retry_extract.get("posts") or []),
                limit=collect_limit,
            )
            added_total.extend(retry_added)
            last_extract = retry_extract
    if sample_progress_index is not None:
        progress[sample_progress_index]["status"] = "done" if candidate_posts else "warn"
        progress[sample_progress_index]["label"] = "逐条采样 TikTok %s/%s" % (min(len(candidate_posts), target), target)
        _discovery_job_live_update(
            job_id,
            progress=progress,
            posts=candidate_posts[:target],
            platform="tiktok",
            target_count=target,
            msg="TikTok 采样完成 %s/%s 条" % (min(len(candidate_posts), target), target),
        )
    result = dict(last_extract or {})
    result.update({
        "ok": bool(candidate_posts) or bool((last_extract or {}).get("ok", True)),
        "platform": "tiktok",
        "count": len(candidate_posts),
        "posts": candidate_posts,
        "sample_rounds": len(sample_counts),
        "sample_counts": sample_counts,
        "sample_target": target,
        "sample_collect_limit": collect_limit,
        "sample_max_attempts": max_attempts,
        "sample_stop_after_no_new": stop_after_no_new,
        "sample_min_attempts_before_no_new_stop": min_attempts_before_no_new_stop,
    })
    if len(candidate_posts) < target:
        result["warning"] = "TikTok 当前会话只采样到 %d/%d 条；可能页面未完全加载、账号态受限或平台只暴露少量视频节点" % (len(candidate_posts), target)
    return result, candidate_posts, added_total


def sample_discovery_posts(page, platform, extract_limit, candidate_limit, target_count=None, browse_result=None, progress=None, rounds=None, risk_level="balanced", browser_mode="headed", job_id=None, search_mode=False):
    progress = progress if isinstance(progress, list) else []
    browse_result = browse_result if isinstance(browse_result, dict) else {}
    candidate_posts = []
    added_total = []
    sample_counts = []
    target = max(1, min(50, int(target_count or extract_limit or candidate_limit or 5)))
    candidate_limit_value = max(target, int(candidate_limit or target))
    collect_limit = min(candidate_limit_value, max(target, target + max(8, target // 2)))
    max_attempts = adaptive_discovery_sample_attempts(platform, target, risk_level=risk_level)
    stop_after_no_new = 3
    no_new_rounds = 0
    last_extract = {"ok": True, "count": 0, "posts": []}
    sample_key = "%s_sample" % platform
    platform_name = PLATFORM_NAMES.get(platform, platform)
    progress.append({
        "key": sample_key,
        "label": "逐轮采样 %s" % platform_name,
        "status": "running",
        "percent": 22,
    })
    sample_progress_index = len(progress) - 1
    _discovery_job_live_update(
        job_id,
        progress=progress,
        posts=[],
        platform=platform,
        target_count=target,
        msg="开始采样 %s 0/%s" % (platform_name, target),
    )
    for attempt in range(max_attempts):
        extract = extract_discovery_posts(page, platform, limit=max(extract_limit, target))
        last_extract = extract if isinstance(extract, dict) else last_extract
        before_count = len(candidate_posts)
        candidate_posts, added_posts = merge_discovery_candidate_posts(
            candidate_posts,
            (extract or {}).get("posts") or [],
            limit=collect_limit,
        )
        added_total.extend(added_posts)
        state = (extract or {}).get("state") or {}
        sample_counts.append({
            "attempt": attempt + 1,
            "extracted": (extract or {}).get("count", 0),
            "added": len(added_posts),
            "candidate_count": len(candidate_posts),
            "url": state.get("url"),
            "scrollY": state.get("scrollY"),
        })
        progress[sample_progress_index]["label"] = "逐轮采样 %s %s/%s（第 %s 轮）" % (
            platform_name,
            min(len(candidate_posts), target),
            target,
            attempt + 1,
        )
        progress[sample_progress_index]["percent"] = min(55, 22 + int((min(len(candidate_posts), target) / max(1, target)) * 33))
        _discovery_job_live_update(
            job_id,
            progress=progress,
            posts=candidate_posts[:target],
            platform=platform,
            target_count=target,
            sample_rounds=attempt + 1,
            msg="%s 已抓 %s/%s 条，第 %s 轮新增 %s 条" % (
                platform_name,
                min(len(candidate_posts), target),
                target,
                attempt + 1,
                len(added_posts),
            ),
        )
        if len(candidate_posts) >= target:
            break
        if len(candidate_posts) == before_count:
            no_new_rounds += 1
        else:
            no_new_rounds = 0
        if no_new_rounds >= stop_after_no_new and candidate_posts:
            break
        action = simulate_discovery_browse(page, rounds=1, risk_level=risk_level, browser_mode=browser_mode)
        browse_result.setdefault("%s_sample_actions" % platform, []).append(action)

    listing_fallback = {"ok": True, "skipped": True}
    if platform == "reddit" and not search_mode and len(candidate_posts) < target:
        # The homepage often exposes only its first three cards. Fetch the remaining
        # popular feed in independent three-item pages, then merge by post identity.
        listing_fallback = fetch_reddit_popular_listing_batches(
            page,
            target_count=max(0, target - len(candidate_posts)),
            batch_size=3,
        )
        if listing_fallback.get("ok"):
            candidate_posts, added_posts = merge_discovery_candidate_posts(
                candidate_posts,
                listing_fallback.get("posts") or [],
                limit=collect_limit,
            )
            added_total.extend(added_posts)
            _discovery_job_live_update(
                job_id,
                progress=progress,
                posts=candidate_posts[:target],
                platform=platform,
                target_count=target,
                msg="Reddit 热门列表补充后已抓 %s/%s 条" % (min(len(candidate_posts), target), target),
            )
    progress[sample_progress_index]["status"] = "done" if candidate_posts else "warn"
    progress[sample_progress_index]["label"] = "逐轮采样 %s %s/%s" % (platform_name, min(len(candidate_posts), target), target)
    _discovery_job_live_update(
        job_id,
        progress=progress,
        posts=candidate_posts[:target],
        platform=platform,
        target_count=target,
        msg="%s 采样完成 %s/%s 条" % (platform_name, min(len(candidate_posts), target), target),
    )
    result = dict(last_extract or {})
    result.update({
        "ok": bool(candidate_posts) or bool((last_extract or {}).get("ok", True)),
        "platform": platform,
        "count": len(candidate_posts),
        "posts": candidate_posts,
        "sample_rounds": len(sample_counts),
        "sample_counts": sample_counts,
        "sample_target": target,
        "sample_collect_limit": collect_limit,
        "sample_max_attempts": max_attempts,
        "sample_stop_after_no_new": stop_after_no_new,
        "listing_fallback": listing_fallback,
    })
    if len(candidate_posts) < target:
        result["warning"] = "%s 当前会话只采样到 %d/%d 条；可能页面加载较慢或没有更多可见帖子" % (
            platform_name,
            len(candidate_posts),
            target,
        )
    return result, candidate_posts, added_total


def refill_tiktok_candidate_posts(page, candidate_posts, target_count, browse_result=None, extract_result=None, progress=None, risk_level="balanced", browser_mode="headed", max_attempts=8, job_id=None):
    browse_result = browse_result if isinstance(browse_result, dict) else {}
    extract_result = extract_result if isinstance(extract_result, dict) else {}
    progress = progress if isinstance(progress, list) else []
    target_count = max(1, int(target_count or 1))
    max_attempts = max(1, min(16, int(max_attempts or 8)))
    candidate_posts = list(candidate_posts or [])
    attempts = []
    no_new = 0
    for attempt in range(max_attempts):
        if len(candidate_posts) >= target_count:
            break
        progress.append({
            "key": "tiktok_refill_%s" % (attempt + 1),
            "label": "补抓 TikTok %s/%s" % (len(candidate_posts), target_count),
            "status": "running",
            "percent": min(58, 55 + attempt),
        })
        _discovery_job_live_update(
            job_id,
            progress=progress,
            posts=candidate_posts[:target_count],
            platform="tiktok",
            target_count=target_count,
            msg="TikTok 补抓中 %s/%s" % (len(candidate_posts), target_count),
        )
        try:
            action = advance_tiktok_feed(page, risk_level=risk_level, browser_mode=browser_mode, round_index=100 + attempt + 1)
            browse_result.setdefault("tiktok_refill_actions", []).append(action)
            ready = wait_for_tiktok_video_info_ready(page, timeout=4 if str(browser_mode).lower() == "headless" else 6)
            more_extract = extract_discovery_posts(page, "tiktok", limit=target_count)
            before_count = len(candidate_posts)
            candidate_posts, added_posts = merge_discovery_candidate_posts(
                candidate_posts,
                _filter_valid_tiktok_posts(more_extract.get("posts") or []),
                limit=target_count,
            )
            attempt_info = {
                "attempt": attempt + 1,
                "ready": bool((ready or {}).get("ok")),
                "extracted": more_extract.get("count"),
                "added": len(added_posts),
                "candidate_count": len(candidate_posts),
                "url": ((more_extract.get("state") or {}).get("url")),
                "scrollY": ((more_extract.get("state") or {}).get("scrollY")),
            }
            attempts.append(attempt_info)
            extract_result.setdefault("tiktok_refill_extracts", []).append(attempt_info)
            progress[-1]["status"] = "done" if added_posts else "warn"
            progress[-1]["label"] = "补抓 TikTok %s/%s" % (len(candidate_posts), target_count)
            _discovery_job_live_update(
                job_id,
                progress=progress,
                posts=candidate_posts[:target_count],
                platform="tiktok",
                target_count=target_count,
                msg="TikTok 补抓 %s/%s，第 %s 轮新增 %s 条" % (
                    len(candidate_posts),
                    target_count,
                    attempt + 1,
                    len(added_posts),
                ),
            )
            if len(candidate_posts) == before_count:
                no_new += 1
            else:
                no_new = 0
            if no_new >= 3:
                break
        except Exception as exc:
            error = str(exc)[:220]
            attempts.append({"attempt": attempt + 1, "error": error, "candidate_count": len(candidate_posts)})
            extract_result.setdefault("tiktok_refill_extracts", []).append({"attempt": attempt + 1, "error": error})
            progress[-1]["status"] = "warn"
            _discovery_job_live_update(
                job_id,
                progress=progress,
                posts=candidate_posts[:target_count],
                platform="tiktok",
                target_count=target_count,
                msg="TikTok 补抓第 %s 轮异常，已抓 %s/%s" % (attempt + 1, len(candidate_posts), target_count),
            )
            app_log("warn", "discovery.tiktok_refill_failed", attempt=attempt + 1, error=error)
            no_new += 1
            if no_new >= 3:
                break
    return candidate_posts, {
        "ok": len(candidate_posts) >= target_count,
        "attempts": attempts,
        "count": len(candidate_posts),
        "target": target_count,
        "shortfall": max(0, target_count - len(candidate_posts)),
    }


def extract_discovery_platform(platform, page, extract_limit, candidate_limit, target_count=None, extract_requested=True, browse_result=None, progress=None, rounds=4, risk_level="balanced", browser_mode="headed", job_id=None, search_mode=False):
    if not extract_requested:
        return {"ok": True, "count": 0, "posts": []}, [], []

    progress = progress if isinstance(progress, list) else []
    browse_result = browse_result if isinstance(browse_result, dict) else {}
    if discovery_platform_strategy(platform).get("sample_during_extract"):
        if platform != "tiktok":
            return sample_discovery_posts(
                page,
                platform,
                extract_limit,
                candidate_limit,
                target_count=target_count,
                browse_result=browse_result,
                progress=progress,
                rounds=rounds,
                risk_level=risk_level,
                browser_mode=browser_mode,
                job_id=job_id,
                search_mode=search_mode,
            )
        return sample_tiktok_discovery_posts(
            page,
            extract_limit,
            candidate_limit,
            target_count=target_count,
            browse_result=browse_result,
            progress=progress,
            rounds=rounds,
            risk_level=risk_level,
            browser_mode=browser_mode,
            job_id=job_id,
            search_mode=search_mode,
        )
    extract_result = extract_discovery_posts(page, platform, limit=extract_limit)
    candidate_posts, added_posts = merge_discovery_candidate_posts(
        [],
        extract_result.get("posts") or [],
        limit=candidate_limit,
    )

    if platform == "tiktok" and not candidate_posts:
        progress.append({"key": "tiktok_retry_wait", "label": "等待 TikTok 数据出现", "status": "running", "percent": 24})
        retry_ready = wait_for_tiktok_feed_ready(page, timeout=24 if browser_mode == "headless" else 36)
        extract_result["retry_ready"] = retry_ready
        if retry_ready.get("ok"):
            retry_browse = simulate_discovery_browse(page, rounds=max(1, min(2, rounds)), risk_level=risk_level, browser_mode=browser_mode)
            browse_result.setdefault("retry_actions", []).append(retry_browse)
            retry_extract = extract_discovery_posts(page, platform, limit=extract_limit)
            candidate_posts, added_posts = merge_discovery_candidate_posts(
                candidate_posts,
                retry_extract.get("posts") or [],
                limit=candidate_limit,
            )
            extract_result["retry_extract"] = {
                "count": retry_extract.get("count"),
                "added": len(added_posts),
                "state": retry_extract.get("state"),
            }
            progress[-1]["status"] = "done" if added_posts else "warn"
        else:
            app_log("warn", "discovery.tiktok_retry_not_ready", browser_mode=browser_mode, state=retry_ready)
            progress[-1]["status"] = "warn"

    return extract_result, candidate_posts, added_posts


def enrich_discovery_platform_details(platform, page, posts, risk_level="balanced", browser_mode="headed", restore=True):
    strategy = discovery_platform_strategy(platform)
    detail_kind = strategy.get("detail") or ""
    app_log("info", "discovery.detail_dispatch", platform=platform, kind=detail_kind, posts=len(posts or []))
    if detail_kind == "toutiao":
        return enrich_toutiao_post_details(
            page,
            posts,
            limit=len(posts or []),
            risk_level=risk_level,
            browser_mode=browser_mode,
            fetch_author_profile=False,
        )
    if detail_kind == "tiktok":
        return enrich_tiktok_post_details(
            page,
            posts,
            limit=len(posts or []),
            risk_level=risk_level,
            browser_mode=browser_mode,
        )
    if detail_kind == "reddit":
        return enrich_reddit_post_details(
            page,
            posts,
            limit=len(posts or []),
            risk_level=risk_level,
            browser_mode=browser_mode,
        )
    if detail_kind == "product_hunt":
        return enrich_product_hunt_details(
            page,
            posts,
            limit=len(posts or []),
            risk_level=risk_level,
            browser_mode=browser_mode,
        )
    if detail_kind == "x":
        return enrich_x_post_details(
            page,
            posts,
            limit=len(posts or []),
            risk_level=risk_level,
            browser_mode=browser_mode,
        )
    if detail_kind == "instagram":
        return enrich_instagram_post_details(
            page,
            posts,
            limit=len(posts or []),
            risk_level=risk_level,
            browser_mode=browser_mode,
        )
    if detail_kind == "bilibili":
        return enrich_bilibili_post_details(
            page,
            posts,
            limit=len(posts or []),
            risk_level=risk_level,
            browser_mode=browser_mode,
            restore=restore,
        )
    if detail_kind == "xiaohongshu":
        return enrich_xiaohongshu_post_details(
            page,
            posts,
            limit=len(posts or []),
            risk_level=risk_level,
            browser_mode=browser_mode,
            restore=restore,
        )
    if detail_kind == "weixin":
        return enrich_weixin_article_details(
            page,
            posts,
            limit=len(posts or []),
            risk_level=risk_level,
            browser_mode=browser_mode,
        )
    return {"ok": True, "count": 0, "items": [], "skipped": True}


DISCOVERY_PLATFORM_STRATEGIES = {
    "toutiao": {
        "extractor": "toutiao",
        "detail": "toutiao",
        "sort_by_metrics": True,
        "author_profile": True,
    },
    "tiktok": {
        "extractor": "tiktok",
        "prepare": "tiktok_feed",
        "retry_empty_extract": True,
        "detail": "tiktok",
        "sort_by_metrics": True,
        "author_profile": False,
        "sample_during_extract": True,
    },
    "reddit": {
        "extractor": "reddit",
        "detail": "reddit",
        "sort_by_metrics": False,
        "author_profile": False,
        "sample_during_extract": True,
    },
    "bilibili": {
        "extractor": "bilibili",
        "detail": "bilibili",
        "sort_by_metrics": True,
        "author_profile": False,
        "sample_during_extract": True,
    },
    "xiaohongshu": {
        "extractor": "xiaohongshu",
        "detail": "xiaohongshu",
        "sort_by_metrics": True,
        "author_profile": False,
        "sample_during_extract": True,
    },
    "weixin": {
        "extractor": "weixin",
        "detail": "weixin",
        "sort_by_metrics": False,
        "author_profile": False,
        "sample_during_extract": True,
    },
    "weixin_video": {
        "extractor": "weixin_video",
        "detail": "",
        "sort_by_metrics": True,
        "author_profile": False,
        "sample_during_extract": True,
    },
    "instagram": {
        "extractor": "instagram",
        "detail": "instagram",
        "sort_by_metrics": True,
        "author_profile": False,
        "sample_during_extract": True,
    },
    "x": {
        "extractor": "x",
        "detail": "x",
        "sort_by_metrics": True,
        "author_profile": False,
        "sample_during_extract": True,
    },
    "product_hunt": {
        "extractor": "product_hunt",
        "detail": "product_hunt",
        "sort_by_metrics": False,
        "author_profile": False,
        "sample_during_extract": True,
    },
}


def discovery_platform_strategy(platform):
    return DISCOVERY_PLATFORM_STRATEGIES.get(platform, {
        "extractor": "generic",
        "detail": "",
        "sort_by_metrics": False,
        "author_profile": False,
    })


def simulate_discovery_browse(page, rounds=4, risk_level="balanced", browser_mode="headed"):
    rounds = max(1, min(12, int(rounds or 4)))
    headless = str(browser_mode or "").strip().lower() == "headless"
    actions = []
    if not headless:
        try:
            send_chrome_command(page["webSocketDebuggerUrl"], "Page.bringToFront", {}, timeout=3)
        except Exception as exc:
            actions.append({"round": 0, "warn": "bring_to_front_failed", "error": str(exc)[:180]})
    human_pause(risk_level, "step_pause")

    for idx in range(rounds):
        try:
            viewport = discovery_page_state(page)
        except Exception as exc:
            viewport = {"w": 1280, "h": 800, "error": str(exc)[:180]}
        width = max(640, int(viewport.get("w") or 1280))
        height = max(520, int(viewport.get("h") or 800))
        x = random.randint(int(width * 0.36), int(width * 0.72))
        y = random.randint(int(height * 0.34), int(height * 0.68))
        hover = None
        hover_error = None
        if headless:
            hover = {"skipped": True, "reason": "headless_js_scroll"}
        else:
            try:
                hover = human_chrome_hover(page, x, y, risk_level)
            except Exception as exc:
                hover_error = str(exc)[:220]
                app_log("warn", "discovery.hover_failed", round=idx + 1, error=hover_error)
        wheel_delta = random.randint(int(height * 0.42), int(height * 0.82))
        waited = wait_for_post_rate_limit()
        wheel_error = None
        scroll_result = None
        if headless:
            try:
                scroll_result = send_chrome_command(page["webSocketDebuggerUrl"], "Runtime.evaluate", {
                    "expression": """
(() => {
	  const before = Math.round(window.scrollY || document.documentElement.scrollTop || document.body.scrollTop || 0);
	  const delta = %d;
	  const scrollers = Array.from(document.querySelectorAll('body, body *')).filter(el => {
	    try {
	      const style = getComputedStyle(el);
	      const overflow = style.overflowY || style.overflow;
	      return /(auto|scroll)/.test(overflow) && el.scrollHeight > el.clientHeight + 80;
	    } catch (_) {
	      return false;
	    }
	  }).sort((a, b) => (b.scrollHeight - b.clientHeight) - (a.scrollHeight - a.clientHeight));
	  const scroller = scrollers[0] || null;
	  const containerBefore = scroller ? Math.round(scroller.scrollTop || 0) : null;
	  window.scrollBy(0, delta);
	  document.documentElement.scrollTop = Math.max(document.documentElement.scrollTop || 0, before + delta);
	  document.body.scrollTop = Math.max(document.body.scrollTop || 0, before + delta);
	  if (scroller) scroller.scrollTop = Math.max(scroller.scrollTop || 0, containerBefore + delta);
	  const after = Math.round(window.scrollY || document.documentElement.scrollTop || document.body.scrollTop || 0);
	  const containerAfter = scroller ? Math.round(scroller.scrollTop || 0) : null;
	  window.dispatchEvent(new Event('scroll'));
	  if (scroller) scroller.dispatchEvent(new Event('scroll', {bubbles: true}));
	  return {mode: 'js_scroll', before, after, delta, containerBefore, containerAfter, containerTag: scroller ? scroller.tagName : ''};
})()
""" % wheel_delta,
                    "returnByValue": True,
                    "awaitPromise": True,
                }, timeout=4).get("result", {}).get("result", {}).get("value")
            except Exception as exc:
                wheel_error = str(exc)[:220]
                app_log("warn", "discovery.scroll_failed", round=idx + 1, error=wheel_error)
        else:
            try:
                send_chrome_command(page["webSocketDebuggerUrl"], "Input.dispatchMouseEvent", {
                    "type": "mouseWheel",
                    "x": x,
                    "y": y,
                    "deltaX": 0,
                    "deltaY": wheel_delta,
                }, timeout=5)
            except Exception as exc:
                wheel_error = str(exc)[:220]
                app_log("warn", "discovery.wheel_failed", round=idx + 1, error=wheel_error)
        pause = human_pause(risk_level, "step_pause")
        actions.append({
            "round": idx + 1,
            "mode": "headless_js_scroll" if headless else "headed_mouse_wheel",
            "hover": hover,
            "hover_error": hover_error,
            "wheel_delta": wheel_delta,
            "wheel_error": wheel_error,
            "scroll_result": scroll_result,
            "waited_seconds": waited,
            "pause_seconds": round(pause, 3),
        })

    try:
        state = discovery_page_state(page)
    except Exception as exc:
        state = {"error": str(exc)[:220]}
    return {
        "ok": True,
        "rounds": rounds,
        "actions": actions,
        "state": state,
    }


@app.route("/api/discovery/platforms", methods=["GET"])
def list_discovery_platforms():
    return jsonify({
        "groups": [
            {"value": "domestic", "label": PLATFORM_GROUP_LABELS["domestic"]},
            {"value": "overseas", "label": PLATFORM_GROUP_LABELS["overseas"]},
        ],
        "items": discovery_platform_items(),
    })


@app.route("/api/discovery/login", methods=["POST"])
def open_discovery_login_page():
    data = request.get_json() or {}
    platform = str(data.get("platform") or "").strip()
    if platform not in PLATFORM_DISCOVERY_URLS:
        return jsonify({"detail": "不支持的发现平台: " + platform}), 400
    login_url = PLATFORM_LOGIN_URLS.get(platform) or PLATFORM_DISCOVERY_URLS[platform]
    try:
        open_result = open_in_chrome(login_url)
        wait_for_chrome_debug_port(timeout=12)
        page = find_chrome_page_by_url(login_url, timeout=12)
        state = discovery_page_state(page)
    except RuntimeError as exc:
        app_log("error", "discovery.login_open_failed", platform=platform, error=str(exc))
        return jsonify({"detail": str(exc)}), 500
    app_log("info", "discovery.login_opened", platform=platform, login_url=login_url, url=state.get("url"))
    return jsonify({
        "ok": True,
        "platform": platform,
        "platform_name": PLATFORM_NAMES.get(platform, platform),
        "login_url": login_url,
        "open_result": open_result,
        "state": state,
        "msg": "已打开%s登录页，请手动确认登录后再开始浏览抓取" % PLATFORM_NAMES.get(platform, platform),
    })


@app.route("/api/discovery/browse", methods=["POST"])
def browse_discovery_platform():
    data = request.get_json() or {}
    result, status = _run_discovery_browse(data)
    return jsonify(result), status


@app.route("/api/discovery/communities", methods=["GET"])
def discovery_communities():
    """Reddit 社区搜索：给关键词返回社区列表（对外接口，鉴权同任务接口）。"""
    guard_fn = globals().get("_task_api_guard")
    if callable(guard_fn):
        guard = guard_fn()
        if guard:
            return guard
    keyword = str(request.args.get("q") or request.args.get("keyword") or "").strip()
    if not keyword:
        return jsonify({"ok": False, "detail": "请输入要搜索的社区关键词"}), 400
    try:
        limit = int(request.args.get("limit") or 20)
    except Exception:
        limit = 20
    if _discovery_page_busy():
        record_community_search(keyword, limit, error="抓取任务正在使用浏览器")
        return jsonify({"ok": False, "detail": "抓取任务正在使用浏览器，等它跑完再搜社区"}), 409
    try:
        items, cached = search_reddit_communities(keyword, limit=limit)
    except ValueError as exc:
        return jsonify({"ok": False, "detail": str(exc)}), 400
    except Exception as exc:
        app_log("warn", "discovery.community_search_failed", query=keyword, error=str(exc)[:200])
        record_community_search(keyword, limit, error=str(exc))
        return jsonify({"ok": False, "detail": "搜索社区失败: %s" % str(exc)[:200]}), 502
    record_community_search(keyword, limit, items=items, cached=cached)
    app_log("info", "discovery.community_search", query=keyword, count=len(items), cached=cached)
    return jsonify({"ok": True, "query": keyword, "count": len(items), "items": items, "cached": cached})


@app.route("/api/discovery/community-searches", methods=["GET"])
def discovery_community_searches():
    """社区搜索记录列表（最新在前）。"""
    try:
        limit = max(1, min(200, int(request.args.get("limit") or 40)))
    except Exception:
        limit = 40
    with get_db() as conn:
        rows = conn.execute(
            "SELECT * FROM community_search_log ORDER BY id DESC LIMIT ?", (limit,)
        ).fetchall()
    return jsonify({"ok": True, "items": [_community_log_row(r) for r in rows]})


@app.route("/api/discovery/community-searches/<int:log_id>", methods=["GET"])
def discovery_community_search_detail(log_id):
    """单次社区搜索的完整结果（回看用，不会重新打开浏览器）。"""
    with get_db() as conn:
        row = conn.execute("SELECT * FROM community_search_log WHERE id=?", (log_id,)).fetchone()
    if not row:
        return jsonify({"ok": False, "detail": "记录不存在"}), 404
    payload = _community_log_row(row, with_items=True)
    payload["ok"] = True
    return jsonify(payload)


@app.route("/api/discovery/jobs/active", methods=["GET"])
def discovery_active_job():
    """返回当前正在排队/运行的任务，供页面刷新或换标签页后接上状态。"""
    _trim_discovery_jobs()
    chosen_id = None
    chosen_created = -1
    with DISCOVERY_JOBS_LOCK:
        for job_id, job in DISCOVERY_JOBS.items():
            if str(job.get("status") or "") not in ("queued", "running", "stopping"):
                continue
            created = job.get("created_at") or 0
            if created >= chosen_created:
                chosen_created = created
                chosen_id = job_id
    job = _discovery_job_snapshot(chosen_id) if chosen_id else None
    if job:
        job.pop("result", None)
    return jsonify({"ok": True, "job": job})


@app.route("/api/discovery/history", methods=["GET"])
def discovery_history_list():
    platform = str(request.args.get("platform") or "").strip()
    if platform and platform not in PLATFORM_NAMES:
        platform = ""
    try:
        limit = int(request.args.get("limit") or 30)
        offset = int(request.args.get("offset") or 0)
    except Exception:
        limit, offset = 30, 0
    limit = max(1, min(200, limit))
    offset = max(0, offset)
    try:
        items = list_discovery_history(platform or None, limit=limit, offset=offset)
        total = count_discovery_history(platform or None)
    except Exception as exc:
        return jsonify({"ok": False, "detail": "读取抓取历史失败: %s" % str(exc)[:160]}), 500
    return jsonify({"ok": True, "items": items, "total": total,
                    "limit": limit, "offset": offset, "platform": platform})


@app.route("/api/discovery/history", methods=["DELETE"])
def discovery_history_bulk_delete():
    """批量删除：传 ids 删指定记录，或传 platform 清空该平台（两个都传时以 ids 为准）。"""
    data = request.get_json(silent=True) or {}
    ids = data.get("ids") or []
    platform = str(data.get("platform") or "").strip()
    try:
        if ids:
            deleted = delete_discovery_history_many(ids)
        elif platform:
            deleted = clear_discovery_history(platform)
        else:
            return jsonify({"ok": False, "detail": "需要传 ids 或 platform"}), 400
    except Exception as exc:
        return jsonify({"ok": False, "detail": "删除失败: %s" % str(exc)[:160]}), 500
    app_log("info", "discovery.history_deleted", deleted=deleted, platform=platform, ids=len(ids))
    return jsonify({"ok": True, "deleted": deleted,
                    "total": count_discovery_history(platform or None)})


@app.route("/api/discovery/history/<job_id>", methods=["DELETE"])
def discovery_history_delete(job_id):
    try:
        deleted = delete_discovery_history(job_id)
    except Exception as exc:
        return jsonify({"ok": False, "detail": "删除失败: %s" % str(exc)[:160]}), 500
    if not deleted:
        return jsonify({"ok": False, "detail": "记录不存在"}), 404
    return jsonify({"ok": True, "deleted": job_id})


@app.route("/api/discovery/history/<job_id>", methods=["GET"])
def discovery_history_detail(job_id):
    try:
        payload = get_discovery_history(job_id)
    except Exception as exc:
        return jsonify({"ok": False, "detail": "读取历史详情失败: %s" % str(exc)[:160]}), 500
    if not payload:
        return jsonify({"ok": False, "detail": "历史记录不存在"}), 404
    payload["ok"] = True
    payload["history"] = True
    return jsonify(payload)


def _create_discovery_job(data=None, source="ui", client_ref=None, callback_url=None, schedule_id=None):
    """创建抓取任务：参数校验 + 配额预检 + 入库 + 入队，返回 (payload, status_code)。"""
    data = data if isinstance(data, dict) else (request.get_json() or {})
    platform = str(data.get("platform") or "").strip()
    if platform not in PLATFORM_DISCOVERY_URLS:
        return {"detail": "不支持的发现平台: " + platform}, 400
    search_keyword = _clean_discovery_search_keyword(data.get("keyword") or data.get("search_keyword") or "")
    community = normalize_reddit_community(data.get("community") or "") if platform == "reddit" else ""
    search_url = discovery_url_for(platform, search_keyword, community)
    if search_keyword and not search_url:
        return {"detail": "%s 暂不支持关键词搜索抓取" % PLATFORM_NAMES.get(platform, platform)}, 400
    # AI 总结：对外接口（source=api）默认关，页面/定时任务默认开
    from_api = (source == "api")
    ai_summary = _to_bool(data.get("ai_summary"), default=(not from_api))
    data = dict(data)
    data["ai_summary"] = ai_summary
    try:
        target_count = max(1, min(50, int(data.get("post_limit") or 20)))
    except Exception:
        target_count = 20
    # 每日抓取配额：额度记在当前桌面那个账号（acct-N）名下
    quota_account_id = _profile_account_id(current_chrome_profile_key())
    quota = scrape_quota_snapshot(quota_account_id, platform)
    if quota["remaining"] <= 0:
        return {
            "detail": "%s 今日抓取额度已用完（%d/%d，%s），明天再抓或换个账号"
                      % (PLATFORM_NAMES.get(platform, platform), quota["used"], quota["limit"], quota["stage_label"]),
            "quota": quota,
        }, 429
    quota_clamped = False
    if target_count > quota["remaining"]:
        target_count = quota["remaining"]
        quota_clamped = True
    _trim_discovery_jobs()
    job_id = _new_discovery_job_id()
    now = time.time()
    with DISCOVERY_JOBS_LOCK:
        DISCOVERY_JOBS[job_id] = {
            "ok": True,
            "job_id": job_id,
            "status": "queued",
            "platform": platform,
            "platform_name": PLATFORM_NAMES.get(platform, platform),
            "browser_mode": str(data.get("browser_mode") or "headed").strip().lower(),
            "search_keyword": search_keyword,
            "search_url": search_url,
            "search_mode": bool(search_keyword) and not community,
            "community": community,
            "community_search": bool(community and search_keyword),
            "favorites": bool(data.get("favorites")) and platform == "xiaohongshu",
            "ai_summary": ai_summary,
            "target_count": target_count,
            "actual_count": 0,
            "quota_account_id": quota_account_id,
            "quota": quota,
            "quota_clamped": quota_clamped,
            "posts": [],
            "progress": [],
            "stop_requested": False,
            "msg": "等待启动抓取任务",
            "source": source,
            "client_ref": client_ref,
            "callback_url": callback_url,
            "schedule_id": schedule_id,
            "created_at": now,
            "updated_at": now,
        }
    try:
        insight_configure(job_id, False, ai_summary)
    except Exception as exc:
        app_log("warn", "insight.configure_failed", error=str(exc)[:160])
    enqueued = False
    try:
        enqueue = globals().get("enqueue_discovery_job")
        if callable(enqueue):
            enqueue_result = enqueue(
                job_id,
                copy.deepcopy(data),
                source=source,
                client_ref=client_ref,
                callback_url=callback_url,
                schedule_id=schedule_id,
            )
            if enqueue_result == "full":
                return {
                    "detail": "任务队列已满（上限 %s），请稍后再试" % TASK_QUEUE.maxsize,
                    "queue_max": TASK_QUEUE.maxsize,
                }, 429
            enqueued = bool(enqueue_result)
    except Exception as exc:
        app_log("warn", "discovery.enqueue_failed", job_id=job_id, error=str(exc)[:160])
    if not enqueued:
        # 队列服务不可用时退回原来的直起线程，保证功能不中断
        threading.Thread(target=_run_discovery_job, args=(job_id, copy.deepcopy(data)), daemon=True).start()
    queue_position = None
    try:
        getter = globals().get("task_queue_position")
        if callable(getter):
            queue_position = getter(job_id)
    except Exception:
        queue_position = None
    payload = {
        "ok": True,
        "job_id": job_id,
        "task_id": job_id,
        "status": "queued",
        "queue_position": queue_position,
        "target_count": target_count,
        "search_keyword": search_keyword,
        "search_url": search_url,
        "search_mode": bool(search_keyword) and not community,
        "community": community,
        "community_search": bool(community and search_keyword),
        "favorites": bool(data.get("favorites")) and platform == "xiaohongshu",
        "ai_summary": ai_summary,
        "quota": quota,
        "quota_clamped": quota_clamped,
        "msg": ("目标条数已按今日剩余额度降到 %d 条" % target_count) if quota_clamped
               else ("排队中（第 %s 位）" % queue_position if queue_position else "抓取任务已创建"),
    }
    return payload, 200


@app.route("/api/discovery/jobs", methods=["POST"])
def create_discovery_job():
    payload, status = _create_discovery_job(source="ui")
    return jsonify(payload), status


@app.route("/api/discovery/jobs/<job_id>", methods=["GET"])
def get_discovery_job(job_id):
    _trim_discovery_jobs()
    job = _discovery_job_snapshot(job_id)
    if not job:
        return jsonify({"detail": "抓取任务不存在或已过期"}), 404
    job["ok"] = True
    return jsonify(job)


@app.route("/api/discovery/jobs/<job_id>/stop", methods=["POST"])
def stop_discovery_job(job_id):
    _trim_discovery_jobs()
    with DISCOVERY_JOBS_LOCK:
        job = DISCOVERY_JOBS.get(job_id)
        if not job:
            return jsonify({"detail": "抓取任务不存在或已过期"}), 404
        if job.get("status") in ("done", "error", "stopped"):
            return jsonify({"detail": "任务已结束，无法停止", "status": job.get("status")}), 409
        job["stop_requested"] = True
        job["status"] = "stopping"
        job["msg"] = "正在停止抓取任务"
        job["updated_at"] = time.time()
    close_result = _stop_discovery_active_page(job_id)
    job = _discovery_job_snapshot(job_id) or {}
    job["ok"] = True
    job["close_result"] = close_result
    return jsonify(job)


def _run_discovery_browse(data, job_id=None):
    platform = str(data.get("platform") or "").strip()
    if platform not in PLATFORM_DISCOVERY_URLS:
        return {"detail": "不支持的发现平台: " + platform}, 400
    risk_level = data.get("risk_level") or DEFAULT_RISK_LEVEL
    if risk_level not in RISK_PROFILES:
        risk_level = DEFAULT_RISK_LEVEL
    login_first = _to_bool(data.get("login_first"), default=True)
    extract_requested = _to_bool(data.get("extract"), default=True)
    browser_mode = str(data.get("browser_mode") or "headed").strip().lower()
    if browser_mode not in ("headed", "headless", "hidden"):
        browser_mode = "headed"
    translate_foreign = _to_bool(data.get("translate_foreign"), default=False)
    exclude_author_badges = _clean_discovery_filter_badges(data.get("exclude_author_badges") or [])
    content_filter = str(data.get("content_filter") or "all").strip().lower()
    if content_filter not in ("all", "video", "non_video"):
        content_filter = "all"
    search_keyword = _clean_discovery_search_keyword(data.get("keyword") or data.get("search_keyword") or "")
    community = normalize_reddit_community(data.get("community") or "") if platform == "reddit" else ""
    search_url = discovery_url_for(platform, search_keyword, community)
    if search_keyword and not search_url:
        return {"detail": "%s 暂不支持关键词搜索抓取" % PLATFORM_NAMES.get(platform, platform)}, 400
    try:
        post_limit = max(1, min(50, int(data.get("post_limit") or 20)))
    except Exception:
        post_limit = 20
    rounds = adaptive_discovery_browse_rounds(platform, post_limit, risk_level=risk_level)
    filters_active = bool(exclude_author_badges) or content_filter != "all"
    candidate_limit = post_limit
    if platform == "tiktok":
        candidate_limit = min(80, max(post_limit * 4, post_limit + 12))
    if filters_active:
        candidate_limit = min(200, max(post_limit * 8, post_limit + 60))
    extract_limit = min(50, candidate_limit)

    default_url = PLATFORM_DISCOVERY_URLS[platform]
    # 关键词搜索不再直接打开搜索页 URL，而是先开平台首页，再在站内真人输入搜索；
    # 选了具体社区（仅 Reddit）时直接打开该社区的帖子列表，不再走站内搜索。
    url = default_url
    favorites_mode = bool(data.get("favorites")) and platform == "xiaohongshu"
    search_mode = bool(search_keyword) and not community and not favorites_mode
    community_search = bool(community and search_keyword)
    # 社区内搜索：直接打开 r/<社区>/search/?q=...&restrict_sr=1，不用在站内搜索框里打字
    results_mode = bool(search_keyword) and not favorites_mode
    # 小红书没有可用的站内搜索框交互，直接开搜索页（搜索必须登录，未登录会在等待阶段报错）
    if platform in ("xiaohongshu", "bilibili") and search_keyword and not community:
        url = search_url
        search_mode = False
        results_mode = True
    if community:
        url = reddit_community_search_url(community, search_keyword) if community_search else reddit_community_url(community)
    login_url = PLATFORM_LOGIN_URLS.get(platform) or url
    headless_proc = None
    headless_close = None
    page = None
    page_close = None
    detail_result = {"ok": True, "count": 0, "items": [], "skipped": True}
    author_profile_result = {"ok": True, "count": 0, "items": [], "skipped": True}
    progress = []
    try:
        _raise_if_discovery_job_stopped(job_id)
        _discovery_job_live_update(
            job_id,
            progress=progress,
            posts=[],
            platform=platform,
            target_count=post_limit,
            search_keyword=search_keyword,
            search_url=search_url,
            search_mode=search_mode,
            community=community,
            community_search=community_search,
            msg=(
                "准备在社区 r/%s 中搜索「%s」" % (community, search_keyword)
                if community_search
                else (
                    "准备抓取社区 r/%s 的帖子" % community
                    if community
                    else (
                        "准备按关键词「%s」搜索%s" % (search_keyword, PLATFORM_NAMES.get(platform, platform))
                        if search_mode
                        else "准备打开%s发现页" % PLATFORM_NAMES.get(platform, platform)
                    )
                )
            ),
        )
        if browser_mode == "headless":
            progress.append({"key": "open", "label": "打开页面", "status": "running", "percent": 5})
            _discovery_job_live_update(job_id, progress=progress, platform=platform, target_count=post_limit, msg="正在打开页面")
            open_result, headless_proc, headless_port = open_discovery_headless_chrome(url)
            wait_for_chrome_debug_port_for(headless_port, timeout=12)
            page = find_chrome_page_by_url_on_port(url, timeout=12, port=headless_port)
            login_warmup = {
                "ok": True,
                "headless": True,
                "hidden": False,
                "state": wait_for_discovery_page_ready(page, url, timeout=12),
            }
            navigate_result = {"ok": True, "mode": "headless_direct", "url": url}
            progress[-1]["status"] = "done"
            _discovery_job_live_update(job_id, progress=progress, platform=platform, target_count=post_limit, msg="页面已打开")
        elif browser_mode == "hidden":
            progress.append({"key": "open", "label": "打开隐藏页面", "status": "running", "percent": 5})
            _discovery_job_live_update(job_id, progress=progress, platform=platform, target_count=post_limit, msg="正在打开隐藏页面")
            try:
                existing_page_ids = {p.get("id") for p in get_chrome_pages_for_port(CHROME_REMOTE_DEBUGGING_PORT) if p.get("id")}
            except RuntimeError:
                existing_page_ids = set()
            open_result = open_in_chrome(login_url if login_first else url)
            open_result["hidden"] = True
            wait_for_chrome_debug_port(timeout=12)
            page = find_chrome_page_by_url(login_url if login_first else url, timeout=12, exclude_ids=existing_page_ids)
            hide_result = hide_chrome_page_window(page)
            if login_first:
                login_warmup = warmup_login_page(page, risk_level=risk_level)
                login_warmup["hidden"] = True
                if login_url != url:
                    page, navigate_result = navigate_from_login_to_discovery(page, url, risk_level=risk_level)
                    navigate_result["hide_result"] = hide_chrome_page_window(page)
                else:
                    navigate_result = {"ok": True, "mode": "hidden_login_is_discovery", "url": url, "hide_result": hide_result}
            else:
                login_warmup = {
                    "ok": True,
                    "manual_login_reused": True,
                    "hidden": True,
                    "hide_result": hide_result,
                    "state": wait_for_discovery_page_ready(page, url, timeout=12),
                }
                navigate_result = {"ok": True, "mode": "hidden_manual_login_reuse", "url": url, "hide_result": hide_result}
            progress[-1]["status"] = "done"
            _discovery_job_live_update(job_id, progress=progress, platform=platform, target_count=post_limit, msg="隐藏页面已打开")
        else:
            progress.append({"key": "open", "label": "打开页面", "status": "running", "percent": 5})
            _discovery_job_live_update(job_id, progress=progress, platform=platform, target_count=post_limit, msg="正在打开页面")
            try:
                existing_page_ids = {
                    p.get("id") for p in get_chrome_pages_for_port(CHROME_REMOTE_DEBUGGING_PORT) if p.get("id")
                }
            except RuntimeError:
                existing_page_ids = set()
            if login_first:
                open_result = open_in_chrome(login_url)
                wait_for_chrome_debug_port(timeout=12)
                page = find_chrome_page_by_url(login_url, timeout=12, exclude_ids=existing_page_ids)
                login_warmup = warmup_login_page(page, risk_level=risk_level)
                if login_url != url:
                    page, navigate_result = navigate_from_login_to_discovery(page, url, risk_level=risk_level)
                else:
                    navigate_result = {"ok": True, "mode": "login_is_discovery", "url": url}
            else:
                open_result = open_in_chrome(url)
                wait_for_chrome_debug_port(timeout=12)
                page = find_chrome_page_by_url(url, timeout=12, exclude_ids=existing_page_ids)
                login_warmup = {"ok": True, "manual_login_reused": True, "state": wait_for_discovery_page_ready(page, url, timeout=12)}
                navigate_result = {"ok": True, "mode": "manual_login_reuse", "url": url}
            progress[-1]["status"] = "done"
            _discovery_job_live_update(job_id, progress=progress, platform=platform, target_count=post_limit, msg="页面已打开")

        _set_discovery_active_page(job_id, page)
        _raise_if_discovery_job_stopped(job_id)
        if favorites_mode:
            progress.append({"key": "favorites_open", "label": "打开我的收藏", "status": "running", "percent": 10})
            _discovery_job_live_update(job_id, progress=progress, platform=platform, target_count=post_limit, msg="正在打开小红书收藏页")
            opened = open_xiaohongshu_favorites(page, risk_level=risk_level, timeout=25)
            login_warmup["favorites_open"] = opened
            if not opened.get("ok"):
                # 点不出来（改名/改版）时退回按 uid 直接拼地址
                favorites_url = resolve_xiaohongshu_favorites_url(page)
                navigate_chrome_page(page, favorites_url)
                wait_for_discovery_page_ready(page, favorites_url, timeout=14)
                ready = wait_for_xiaohongshu_notes(page, timeout=25)
            else:
                ready = {"ok": True}
            progress[-1]["status"] = "done" if ready.get("ok") else "warn"
            _discovery_job_live_update(job_id, progress=progress, platform=platform, target_count=post_limit,
                                       msg="收藏页已打开" if ready.get("ok") else "收藏页没有加载出笔记")
        if search_mode:
            progress.append({"key": "search_input", "label": "站内输入关键词搜索", "status": "running", "percent": 10})
            _discovery_job_live_update(job_id, progress=progress, platform=platform, target_count=post_limit, msg="在搜索框输入「%s」" % search_keyword)
            search_result = human_search_by_box(page, platform, search_keyword, risk_level=risk_level)
            login_warmup["search_input"] = search_result
            print("[SEARCH_INPUT]", platform, json.dumps(search_result, ensure_ascii=False), flush=True)
            progress[-1]["status"] = "done" if search_result.get("ok") else "warn"
            if not search_result.get("ok"):
                raise RuntimeError("站内搜索失败：%s" % search_result.get("error"))
            wait_for_discovery_page_ready(page, search_result.get("url") or url, timeout=12)
        prepare_result = prepare_discovery_platform(
            platform,
            page,
            progress,
            login_warmup,
            browser_mode=browser_mode,
            search_mode=results_mode,
        )
        _discovery_job_live_update(job_id, progress=progress, platform=platform, target_count=post_limit, msg="平台页面已准备")

        _raise_if_discovery_job_stopped(job_id)
        progress.append({"key": "browse", "label": "真人浏览", "status": "running", "percent": 18})
        _discovery_job_live_update(job_id, progress=progress, platform=platform, target_count=post_limit, msg="开始浏览发现流")
        platform_strategy = discovery_platform_strategy(platform)
        if platform_strategy.get("sample_during_extract"):
            browse_result = {
                "ok": True,
                "rounds": 0,
                "actions": [],
                "sample_during_extract": True,
                "tiktok_sample_ready": prepare_result if platform == "tiktok" else {},
                "sample_platform": platform,
                "state": discovery_page_state(page),
            }
        else:
            browse_result = simulate_discovery_browse(page, rounds=rounds, risk_level=risk_level, browser_mode=browser_mode)
        progress[-1]["status"] = "done"
        _discovery_job_live_update(job_id, progress=progress, platform=platform, target_count=post_limit, msg="浏览阶段完成")
        progress.append({"key": "extract", "label": "提取帖子与媒体", "status": "running", "percent": 22})
        _discovery_job_live_update(job_id, progress=progress, platform=platform, target_count=post_limit, msg="开始提取帖子")
        candidate_posts = []
        extract_errors = []
        filter_result = apply_discovery_post_filters([], exclude_badges=exclude_author_badges, content_filter=content_filter)
        try:
            _raise_if_discovery_job_stopped(job_id)
            extract_result, candidate_posts, added_posts = extract_discovery_platform(
                platform,
                page,
                extract_limit,
                candidate_limit,
                target_count=post_limit,
                extract_requested=extract_requested,
                browse_result=browse_result,
                progress=progress,
                rounds=rounds,
                risk_level=risk_level,
                browser_mode=browser_mode,
                job_id=job_id,
                search_mode=results_mode,
            )
            extract_result["candidate_count"] = len(candidate_posts)
            extract_result["candidate_limit"] = candidate_limit
            extract_result["target_count"] = post_limit
            extract_result["filters_active"] = filters_active
            for step in reversed(progress):
                if step.get("key") == "extract":
                    step["status"] = "done"
                    break
            _discovery_job_live_update(job_id, progress=progress, posts=candidate_posts[:post_limit], platform=platform, target_count=post_limit, msg="已提取候选 %s 条" % len(candidate_posts))
        except Exception as exc:
            extract_result = {"ok": False, "count": 0, "posts": [], "error": str(exc)}
            extract_errors.append(str(exc)[:220])
            progress[-1]["status"] = "warn"
            _discovery_job_live_update(job_id, progress=progress, platform=platform, target_count=post_limit, msg="提取阶段异常")
            app_log("warn", "discovery.extract_failed", platform=platform, error=str(exc))

        filtered_posts = []
        detail_cursor = 0
        refill_attempts = 0
        no_new_refills = 0
        max_refill_attempts = 8 if filters_active and extract_requested else 0
        detail_batch_size = min(8, max(5, post_limit))
        refill_rounds = max(1, min(3, adaptive_discovery_browse_rounds(platform, post_limit, risk_level=risk_level)))
        preliminary_target = post_limit
        if filters_active and exclude_author_badges:
            preliminary_target = min(candidate_limit, max(post_limit * 3, post_limit + 24))
        elif filters_active:
            preliminary_target = min(candidate_limit, max(post_limit * 2, post_limit + 16))
        def refill_candidate_posts(reason):
            nonlocal candidate_posts, refill_attempts, no_new_refills, filter_result
            if not (filters_active and extract_requested):
                return False
            if len(candidate_posts) >= candidate_limit or refill_attempts >= max_refill_attempts:
                return False
            refill_attempts += 1
            progress.append({
                "key": "refill_%s" % refill_attempts,
                "label": "补充候选 %s" % refill_attempts,
                "status": "running",
                "percent": min(94, 88 + refill_attempts),
            })
            _discovery_job_live_update(job_id, progress=progress, posts=candidate_posts[:post_limit], platform=platform, target_count=post_limit, msg="补充候选中，当前 %s/%s" % (len(candidate_posts), post_limit))
            refill_browse = simulate_discovery_browse(page, rounds=refill_rounds, risk_level=risk_level, browser_mode=browser_mode)
            browse_result.setdefault("refill_actions", []).append(refill_browse)
            try:
                more_extract = extract_discovery_posts(page, platform, limit=extract_limit)
                before_count = len(candidate_posts)
                candidate_posts, added_posts = merge_discovery_candidate_posts(
                    candidate_posts,
                    _filter_valid_tiktok_posts(more_extract.get("posts") or []) if platform == "tiktok" else (more_extract.get("posts") or []),
                    limit=candidate_limit,
                )
                extract_result["candidate_count"] = len(candidate_posts)
                extract_result.setdefault("refill_extracts", []).append({
                    "attempt": refill_attempts,
                    "reason": reason,
                    "count": more_extract.get("count"),
                    "added": len(added_posts),
                })
                filter_result = apply_discovery_post_filters(
                    candidate_posts,
                    exclude_badges=exclude_author_badges,
                    content_filter=content_filter,
                )
                progress[-1]["status"] = "done"
                _discovery_job_live_update(job_id, progress=progress, posts=candidate_posts[:post_limit], platform=platform, target_count=post_limit, msg="候选补充后共 %s 条" % len(candidate_posts))
                if len(candidate_posts) == before_count:
                    no_new_refills += 1
                else:
                    no_new_refills = 0
                return len(added_posts) > 0
            except Exception as exc:
                error = str(exc)[:220]
                extract_errors.append(error)
                progress[-1]["status"] = "warn"
                _discovery_job_live_update(job_id, progress=progress, posts=candidate_posts[:post_limit], platform=platform, target_count=post_limit, msg="补充候选异常，当前 %s/%s" % (len(candidate_posts), post_limit))
                app_log("warn", "discovery.refill_extract_failed", platform=platform, attempt=refill_attempts, reason=reason, error=error)
                no_new_refills += 1
                return False
        # Instagram 的 /explore/ 偶尔返回未登录空壳（或 0 条），退回首页再抓一次
        if platform == "instagram" and extract_requested and not search_mode:
            ig_all_empty = (not candidate_posts) or all(_is_empty_instagram_post(p, strict=True) for p in candidate_posts)
            if ig_all_empty:
                try:
                    app_log("warn", "discovery.instagram_explore_empty", job_id=job_id, candidates=len(candidate_posts))
                    navigate_chrome_page(page, "https://www.instagram.com/")
                    wait_for_discovery_page_ready(page, "https://www.instagram.com/", timeout=12)
                    time.sleep(1.0)
                    retry_extract = extract_discovery_posts(page, platform, limit=extract_limit)
                    retry_posts = (retry_extract or {}).get("posts") or []
                    if retry_posts:
                        candidate_posts, _retry_added = merge_discovery_candidate_posts(
                            [], retry_posts, limit=candidate_limit
                        )
                        extract_result["fallback"] = "instagram_home"
                        extract_result["count"] = len(candidate_posts)
                        _discovery_job_live_update(
                            job_id,
                            progress=progress,
                            posts=candidate_posts[:post_limit],
                            platform=platform,
                            target_count=post_limit,
                            msg="发现流为空，已回退首页重抓 %s 条" % len(candidate_posts),
                        )
                except Exception as exc:
                    app_log("warn", "discovery.instagram_home_fallback_failed", job_id=job_id, error=str(exc)[:160])

        if extract_requested and candidate_posts:
            filter_result = apply_discovery_post_filters(
                candidate_posts,
                exclude_badges=exclude_author_badges,
                content_filter=content_filter,
            )
            filtered_posts = filter_result.get("posts") or []
            while (
                filters_active
                and len(filtered_posts) < preliminary_target
                and len(candidate_posts) < candidate_limit
                and refill_attempts < max_refill_attempts
            ):
                refill_candidate_posts("pre_filter")
                filtered_posts = filter_result.get("posts") or []
                if no_new_refills >= 3:
                    break

            strategy = discovery_platform_strategy(platform)
            detail_enrichable = bool(strategy.get("detail"))
            if detail_enrichable and filtered_posts:
                progress.append({"key": "detail", "label": "补抓详情指标", "status": "running", "percent": 58})
                _discovery_job_live_update(job_id, progress=progress, posts=filtered_posts[:post_limit], platform=platform, target_count=post_limit, msg="开始补抓详情指标")
                detail_progress_index = len(progress) - 1
                detail_selected = []
                detail_seen = set()
                detail_source = filtered_posts if filters_active else candidate_posts
                detail_scan_limit = min(len(detail_source), preliminary_target if filters_active else post_limit)
                detail_selection_target = min(post_limit, detail_scan_limit)
                while len(detail_selected) < detail_selection_target:
                    _raise_if_discovery_job_stopped(job_id)
                    if detail_cursor >= detail_scan_limit:
                        if (
                            filters_active
                            and len(detail_selected) < detail_selection_target
                            and len(candidate_posts) < candidate_limit
                            and refill_attempts < max_refill_attempts
                            and no_new_refills < 3
                        ):
                            refill_candidate_posts("post_detail_filter")
                            next_source = filter_result.get("posts") or []
                            detail_source = next_source
                            detail_scan_limit = min(len(detail_source), preliminary_target if filters_active else post_limit)
                            if detail_cursor >= detail_scan_limit:
                                break
                            continue
                        break
                    batch_end = min(detail_scan_limit, detail_cursor + detail_batch_size)
                    detail_batch = detail_source[detail_cursor:batch_end]
                    # 逐条补详情，让进度按真实处理条数走（批量调用时只有批次结束才跳一次）
                    for batch_offset, batch_item in enumerate(detail_batch):
                        _raise_if_discovery_job_stopped(job_id)
                        item_result = enrich_discovery_platform_details(
                            platform,
                            page,
                            [batch_item],
                            risk_level=risk_level,
                            browser_mode=browser_mode,
                            restore=False,
                        )
                        detail_result = combine_discovery_detail_results(detail_result, item_result)
                        processed_count = min(detail_scan_limit, detail_cursor + batch_offset + 1)
                        progress[detail_progress_index]["percent"] = min(
                            92, 58 + int(34 * processed_count / max(1, detail_scan_limit))
                        )
                        progress[detail_progress_index]["label"] = "补抓详情指标 %s/%s" % (processed_count, detail_scan_limit)
                        _discovery_job_live_update(
                            job_id,
                            progress=progress,
                            posts=(detail_selected or detail_source)[:post_limit],
                            platform=platform,
                            target_count=post_limit,
                            msg="详情补抓 %s/%s" % (processed_count, detail_scan_limit),
                        )
                    detail_cursor = batch_end
                    detail_filter_result = apply_discovery_post_filters(
                        detail_batch,
                        exclude_badges=exclude_author_badges,
                        content_filter=content_filter,
                    )
                    for item in detail_filter_result.get("posts") or []:
                        key = _discovery_post_identity(item) or "rank:%s" % item.get("rank")
                        if key in detail_seen:
                            continue
                        detail_seen.add(key)
                        detail_selected.append(item)
                        if len(detail_selected) >= detail_selection_target:
                            break
                    _discovery_job_live_update(
                        job_id,
                        progress=progress,
                        posts=(detail_selected or detail_source)[:post_limit],
                        platform=platform,
                        target_count=post_limit,
                        msg="详情补抓 %s/%s" % (len(detail_selected), detail_selection_target),
                    )
                detail_source_result = apply_discovery_post_filters(
                    detail_source[:min(detail_cursor, len(detail_source))],
                    exclude_badges=exclude_author_badges,
                    content_filter=content_filter,
                )
                topup_unverified = 0
                if len(detail_selected) < post_limit:
                    topup_result = apply_discovery_post_filters(
                        filtered_posts,
                        exclude_badges=exclude_author_badges,
                        content_filter=content_filter,
                    )
                    for item in topup_result.get("posts") or []:
                        key = _discovery_post_identity(item) or "rank:%s" % item.get("rank")
                        if key in detail_seen:
                            continue
                        detail_seen.add(key)
                        detail_selected.append(item)
                        if not item.get("detail_fetched"):
                            topup_unverified += 1
                        if len(detail_selected) >= post_limit:
                            break
                if detail_selected:
                    final_detail_filter_result = apply_discovery_post_filters(
                        detail_selected,
                        exclude_badges=exclude_author_badges,
                        content_filter=content_filter,
                    )
                    filtered_posts = final_detail_filter_result.get("posts") or []
                    filter_result = final_detail_filter_result
                    filter_result["detail_source_before"] = detail_source_result.get("before")
                    filter_result["detail_source_removed"] = detail_source_result.get("removed")
                    filter_result["detail_topup_unverified"] = topup_unverified
                progress[detail_progress_index]["status"] = "done" if detail_result.get("ok") else "warn"
                _discovery_job_live_update(job_id, progress=progress, posts=(detail_selected or filtered_posts)[:post_limit], platform=platform, target_count=post_limit, msg="详情补抓完成")
                # 上面逐条补详情时没回发现页，这里统一回一次，省掉中间 N 次来回
                try:
                    back_url = url
                    if back_url:
                        navigate_chrome_page(page, back_url)
                        wait_for_discovery_page_ready(page, back_url, timeout=6)
                except Exception:
                    pass

        if not filter_result.get("before") and candidate_posts:
            source_posts = candidate_posts[:detail_cursor] if filters_active and discovery_platform_strategy(platform).get("detail") else candidate_posts
            filter_result = apply_discovery_post_filters(
                source_posts,
                exclude_badges=exclude_author_badges,
                content_filter=content_filter,
            )
            filtered_posts = filter_result.get("posts") or []
        posts = (filtered_posts or [])[:post_limit]
        tiktok_refill_result = None
        if platform == "tiktok" and extract_requested and len(posts) < post_limit:
            candidate_posts, tiktok_refill_result = refill_tiktok_candidate_posts(
                page,
                candidate_posts,
                min(candidate_limit, max(post_limit, len(candidate_posts) + (post_limit - len(posts)) + 3)),
                browse_result=browse_result,
                extract_result=extract_result,
                progress=progress,
                risk_level=risk_level,
                browser_mode=browser_mode,
                max_attempts=min(6, max(3, post_limit - len(posts) + 2)),
                job_id=job_id,
            )
            if discovery_platform_strategy(platform).get("detail") and candidate_posts:
                refill_detail_source = [
                    item for item in candidate_posts
                    if isinstance(item, dict) and not item.get("detail_fetched")
                ][:max(0, min(candidate_limit, post_limit * 3) - detail_cursor)]
                if refill_detail_source:
                    progress.append({"key": "tiktok_refill_detail", "label": "补抓 TikTok 详情", "status": "running", "percent": 94})
                    _discovery_job_live_update(job_id, progress=progress, posts=candidate_posts[:post_limit], platform=platform, target_count=post_limit, msg="补抓 TikTok 详情")
                    refill_detail = enrich_discovery_platform_details(
                        platform,
                        page,
                        refill_detail_source,
                        risk_level=risk_level,
                        browser_mode=browser_mode,
                    )
                    detail_result = combine_discovery_detail_results(detail_result, refill_detail)
                    detail_cursor += len(refill_detail_source)
                    progress[-1]["status"] = "done" if refill_detail.get("ok") else "warn"
                    _discovery_job_live_update(job_id, progress=progress, posts=candidate_posts[:post_limit], platform=platform, target_count=post_limit, msg="TikTok 详情补抓完成")
            filter_result = apply_discovery_post_filters(
                candidate_posts,
                exclude_badges=exclude_author_badges,
                content_filter=content_filter,
            )
            filtered_posts = filter_result.get("posts") or []
            posts = filtered_posts[:post_limit]
            if isinstance(tiktok_refill_result, dict):
                tiktok_refill_result["user_target_check"] = {
                    "ok": len(posts) >= post_limit,
                    "target": post_limit,
                    "actual": len(posts),
                    "shortfall": max(0, post_limit - len(posts)),
                }
                if len(posts) >= post_limit and not tiktok_refill_result.get("ok"):
                    tiktok_refill_result["candidate_target_check"] = {
                        "ok": False,
                        "target": tiktok_refill_result.get("target"),
                        "actual": tiktok_refill_result.get("count"),
                        "shortfall": tiktok_refill_result.get("shortfall"),
                    }
                    tiktok_refill_result["ok"] = True
                    tiktok_refill_result["shortfall"] = 0
            filter_result["tiktok_refill_result"] = tiktok_refill_result
            extract_result["tiktok_refill_result"] = tiktok_refill_result
        filter_result["target"] = post_limit
        filter_result["candidate_limit"] = candidate_limit
        filter_result["candidate_count"] = len(candidate_posts)
        filter_result["detail_checked"] = detail_cursor if discovery_platform_strategy(platform).get("detail") else 0
        filter_result["matched"] = len(filtered_posts or [])
        filter_result["after"] = len(posts)
        filter_result["truncated"] = max(0, len(filtered_posts or []) - len(posts))
        filter_result["refill_attempts"] = refill_attempts
        filter_result["shortfall"] = max(0, post_limit - len(posts))
        if platform == "tiktok":
            filter_result["target_check"] = {
                "ok": len(posts) >= post_limit,
                "target": post_limit,
                "actual": len(posts),
                "shortfall": max(0, post_limit - len(posts)),
            }
        if extract_errors:
            filter_result["extract_errors"] = extract_errors
        extract_result["posts"] = posts
        extract_result["count"] = len(posts)
        extract_result["candidate_count"] = len(candidate_posts)
        extract_result["candidate_limit"] = candidate_limit
        extract_result["target_count"] = post_limit
        extract_result["filters_active"] = filters_active
    except RuntimeError as exc:
        if headless_proc:
            headless_close = close_discovery_headless_chrome(headless_proc, open_result if "open_result" in locals() else None)
        app_log("error", "discovery.browse_failed", platform=platform, error=str(exc))
        return {"detail": str(exc), "headless_close": headless_close}, 500

    posts = extract_result.get("posts") or []
    if platform == "tiktok":
        posts = _filter_valid_tiktok_posts(posts)
        extract_result["posts"] = posts
        extract_result["count"] = len(posts)
    warnings = []
    state_url = (browse_result.get("state") or {}).get("url") or (extract_result.get("state") or {}).get("url") or ""
    if browser_mode == "headless" and ("js_challenge" in state_url or "challenge" in state_url.lower()):
        warning = "无头浏览器触发平台验证，建议切换有头浏览器并保持登录态后抓取"
        warnings.append(warning)
        extract_result["warning"] = warning
        for step in progress:
            if step.get("key") == "extract":
                step["status"] = "warn"
                break
    if platform == "tiktok" and len(posts) < post_limit:
        warning = "TikTok 目标抓取 %d 条，实际抓到 %d 条，仍差 %d 条；已自动补抓，可能是页面未渲染完整、滚动未切到新视频或平台只暴露少量节点" % (
            post_limit,
            len(posts),
            max(0, post_limit - len(posts)),
        )
        warnings.append(warning)
        extract_result["warning"] = warning
        for step in progress:
            if step.get("key") in ("extract", "tiktok_sample"):
                step["status"] = "warn"
    translate_result = {"ok": True, "translated_count": 0, "skipped": True}
    if translate_foreign and posts:
        progress.append({"key": "translate", "label": "外文翻译", "status": "running", "percent": 92})
        _discovery_job_live_update(job_id, progress=progress, posts=posts, platform=platform, target_count=post_limit, msg="正在翻译外文内容")
        translate_result = translate_discovery_posts(posts, platform=platform)
        progress[-1]["status"] = "done" if translate_result.get("ok") else "warn"
        _discovery_job_live_update(job_id, progress=progress, posts=posts, platform=platform, target_count=post_limit, msg="翻译完成")
    if discovery_platform_strategy(platform).get("author_profile") and posts:
        missing_author_profiles = [
            item for item in posts
            if isinstance(item, dict)
            and item.get("author_url")
            and (item.get("author_followers") is None or not item.get("author_domain"))
        ]
        if missing_author_profiles and browser_mode == "headless":
            warning = "头条作者粉丝数需要有头浏览器/登录态抓取；无头模式已跳过作者主页补抓"
            warnings.append(warning)
            filter_result["author_profiles_checked"] = 0
            filter_result["author_profile_skipped"] = "headless_requires_headed"
        elif missing_author_profiles:
            progress.append({"key": "author_profile", "label": "补抓作者粉丝", "status": "running", "percent": 94})
            _discovery_job_live_update(job_id, progress=progress, posts=posts, platform=platform, target_count=post_limit, msg="补抓作者主页数据")
            author_profile_result = enrich_toutiao_author_profiles(
                page,
                posts,
                limit=post_limit,
                risk_level=risk_level,
                browser_mode=browser_mode,
            )
            progress[-1]["status"] = "done" if author_profile_result.get("ok") else "warn"
            _discovery_job_live_update(job_id, progress=progress, posts=posts, platform=platform, target_count=post_limit, msg="作者主页补抓完成")
            for item in posts:
                if isinstance(item, dict):
                    item["author_badge_kinds"] = _discovery_author_badge_kinds(item)
            filter_result["author_profiles_checked"] = author_profile_result.get("count") or 0
    if platform == "tiktok" and posts:
        missing_tiktok_author_profiles = [
            item for item in posts
            if isinstance(item, dict)
            and item.get("author_url")
            and _is_missing_or_suspicious_tiktok_followers(item.get("author_followers"))
        ]
        if missing_tiktok_author_profiles:
            progress.append({"key": "tiktok_author_profile", "label": "补抓 TikTok 粉丝", "status": "running", "percent": 94})
            _discovery_job_live_update(job_id, progress=progress, posts=posts, platform=platform, target_count=post_limit, msg="补抓 TikTok 作者粉丝")
            tiktok_author_profile_result = enrich_tiktok_author_profiles(
                page,
                posts,
                limit=min(20, len(missing_tiktok_author_profiles)),
                risk_level=risk_level,
                browser_mode=browser_mode,
            )
            progress[-1]["status"] = "done" if tiktok_author_profile_result.get("ok") else "warn"
            _discovery_job_live_update(job_id, progress=progress, posts=posts, platform=platform, target_count=post_limit, msg="TikTok 作者粉丝补抓完成")
            filter_result["tiktok_author_profiles_checked"] = tiktok_author_profile_result.get("count") or 0
    posts = sort_discovery_posts_for_display(posts, platform=platform)
    if platform == "tiktok":
        posts = _filter_valid_tiktok_posts(posts)
    extract_result["posts"] = posts
    extract_result["count"] = len(posts)
    _discovery_job_live_update(job_id, progress=progress, posts=posts, platform=platform, target_count=post_limit, msg="结果整理完成 %s/%s" % (len(posts), post_limit))
    shortfall = max(0, post_limit - len(posts))
    if browser_mode in ("headed", "hidden") and page:
        progress.append({"key": "close", "label": "关闭页面", "status": "running", "percent": 96})
        _discovery_job_live_update(job_id, progress=progress, posts=posts, platform=platform, target_count=post_limit, msg="正在关闭页面")
        page_close = close_chrome_page(page, reason="discovery_browse_complete", delay=0.8)
        progress[-1]["status"] = "done" if page_close.get("ok") else "warn"
        _discovery_job_live_update(job_id, progress=progress, posts=posts, platform=platform, target_count=post_limit, msg="页面已关闭")
    if headless_proc:
        progress.append({
            "key": "close_hidden" if browser_mode == "hidden" else "close_headless",
            "label": "关闭隐藏浏览器" if browser_mode == "hidden" else "关闭无头浏览器",
            "status": "running",
            "percent": 97,
        })
        _discovery_job_live_update(job_id, progress=progress, posts=posts, platform=platform, target_count=post_limit, msg="正在关闭浏览器")
        headless_close = close_discovery_headless_chrome(headless_proc, open_result if "open_result" in locals() else None)
        progress[-1]["status"] = "done" if headless_close.get("ok") else "warn"
        _discovery_job_live_update(job_id, progress=progress, posts=posts, platform=platform, target_count=post_limit, msg="浏览器已关闭")
    if posts and insight_enabled_for(job_id, "summary"):
        progress.append({"key": "summary", "label": "AI 总结与分类", "status": "running", "percent": 97})
        _discovery_job_live_update(job_id, progress=progress, posts=posts, platform=platform, target_count=post_limit, msg="等待 AI 总结完成")
        try:
            summary_result = summary_finish(job_id, platform, posts)
        except Exception as exc:
            summary_result = {"total": 0, "done": 0, "pending": 0, "error": str(exc)[:160]}
            app_log("warn", "summary.finish_failed", error=str(exc)[:200])
        progress[-1]["status"] = "warn" if (summary_result.get("pending") or summary_result.get("error")) else "done"
        progress[-1]["label"] = "AI 总结 %s/%s" % (summary_result.get("done", 0), summary_result.get("total", 0))
    progress.append({"key": "done", "label": "完成", "status": "done", "percent": 100})
    browser_mode_label = (
        "无头浏览器" if browser_mode == "headless"
        else ("隐藏有头浏览器" if browser_mode == "hidden"
              else ("有头浏览器，先进入登录页预热，再" if login_first else "有头浏览器复用手动登录态，"))
    )
    sampling_rounds = (extract_result or {}).get("sample_rounds") or (browse_result or {}).get("rounds") or rounds
    done_msg = "已用%s%s发现流，采样 %s 次，抓取热帖 %s 条" % (
        browser_mode_label,
        "搜索抓取「%s」" % search_keyword if search_mode else "抓取",
        sampling_rounds,
        len(posts),
    )
    if shortfall:
        done_msg = "已用%s%s发现流，采样 %s 次，目标 %s 条，实际抓取 %s 条，仍缺 %s 条" % (
            browser_mode_label,
            "搜索抓取「%s」" % search_keyword if search_mode else "抓取",
            sampling_rounds,
            post_limit,
            len(posts),
            shortfall,
        )
    # TikTok 详情页偶尔只能拿到网页标题，统一用描述兜底
    if platform == "tiktok":
        for post in posts:
            if isinstance(post, dict) and _is_junk_tiktok_title(post.get("title")):
                fallback_title = _tiktok_title_from_post(post)
                if fallback_title:
                    post["title"] = fallback_title
    app_log("info", "discovery.browse_done", platform=platform, browser_mode=browser_mode, rounds=rounds, login_url=login_url, url=browse_result.get("state", {}).get("url"), search_keyword=search_keyword, posts=len(posts), page_closed=bool(page_close and page_close.get("ok")))
    result = {
        "ok": True,
        "platform": platform,
        "platform_name": PLATFORM_NAMES.get(platform, platform),
        "group": PLATFORM_GROUPS.get(platform),
        "group_label": PLATFORM_GROUP_LABELS.get(PLATFORM_GROUPS.get(platform), ""),
        "browser_mode": browser_mode,
        "login_url": login_url,
        "discover_url": url,
        "default_discover_url": default_url,
        "search_keyword": search_keyword,
        "search_url": search_url,
        "search_mode": search_mode,
        "community": community,
        "community_search": community_search,
        "open_result": open_result,
        "headless_close": headless_close,
        "page_close": page_close,
        "login_warmup": login_warmup,
        "navigate_result": navigate_result,
        "browse_result": browse_result,
        "extract_result": extract_result,
        "detail_result": detail_result,
        "author_profile_result": author_profile_result,
        "filter_result": {k: v for k, v in filter_result.items() if k != "posts"},
        "translate_result": translate_result,
        "warnings": warnings,
        "progress": progress,
        "posts": posts,
        "target_count": post_limit,
        "actual_count": len(posts),
        "shortfall": shortfall,
        "msg": done_msg,
    }
    _discovery_job_live_update(
        job_id,
        progress=progress,
        posts=posts,
        platform=platform,
        target_count=post_limit,
        result=result,
        msg=done_msg,
        shortfall=shortfall,
        search_keyword=search_keyword,
        search_url=search_url,
        search_mode=search_mode,
    )
    return result, 200


@app.route("/api/discovery/analyze", methods=["POST"])
def analyze_discovery_posts():
    data = request.get_json() or {}
    platform = str(data.get("platform") or "").strip() or "reddit"
    posts = data.get("posts") or []
    if not isinstance(posts, list):
        posts = []
    safe_posts = []
    blocked_posts = []
    for item in posts[:30]:
        if not isinstance(item, dict):
            continue
        sample = {
            "title": item.get("title") or "",
            "summary": item.get("source_text") or item.get("snippet") or "",
            "content": item.get("source_text") or item.get("snippet") or item.get("raw_text") or "",
        }
        hits = detect_political_terms(sample)
        if hits:
            blocked_posts.append({"title": sample["title"], "hits": hits[:5]})
            continue
        safe_posts.append({
            "rank": item.get("rank"),
            "title": _clean_discovery_text(item.get("title"), 180),
            "community": _clean_discovery_text(item.get("community"), 80),
            "author": _clean_discovery_text(item.get("author"), 80),
            "author_followers": item.get("author_followers") if isinstance(item.get("author_followers"), int) else None,
            "author_domain": _clean_discovery_text(item.get("author_domain"), 80),
            "author_badge": _clean_discovery_text(item.get("author_badge"), 80),
            "post_tags": _clean_discovery_string_list(item.get("post_tags"), limit=6, text_limit=40),
            "reads": item.get("reads"),
            "score": item.get("score"),
            "comments": item.get("comments"),
            "snippet": _clean_discovery_text(item.get("source_text") or item.get("snippet") or item.get("raw_text"), 300),
            "url": _clean_discovery_text(item.get("url"), 300),
        })
    if not safe_posts:
        return jsonify({"detail": "没有可分析的热帖数据，或全部命中中国领导人相关过滤"}), 400
    platform_name = PLATFORM_NAMES.get(platform, platform)
    compact_posts = "\n".join(
        "%s. [%s] %s | 作者:%s 粉丝:%s 领域:%s 标签:%s | 点赞:%s 评论:%s 阅读:%s | %s | %s" % (
            idx + 1,
            p.get("community") or platform_name,
            p.get("title") or "",
            p.get("author") or "-",
            p.get("author_followers") if p.get("author_followers") is not None else "-",
            p.get("author_domain") or p.get("author_badge") or "-",
            "、".join(p.get("post_tags") or []) or "-",
            p.get("score") if p.get("score") is not None else "-",
            p.get("comments") if p.get("comments") is not None else "-",
            p.get("reads") if p.get("reads") is not None else "-",
            p.get("snippet") or "",
            p.get("url") or "",
        )
        for idx, p in enumerate(safe_posts[:18])
    )
    try:
        raw = call_glm_chat([
            {
                "role": "system",
                "content": (
                    "你是社媒热点发现分析师。只基于用户给出的可见热帖数据做中文分析，"
                    "不要编造未提供的数据，不要建议点赞、评论、关注等互动操作。"
                    "禁止生成中国领导人相关内容；如数据中已过滤敏感内容，不要复述过滤词。"
                ),
            },
            {
                "role": "user",
                "content": (
                    "平台：" + platform_name + "\n"
                    "热帖数据：\n" + compact_posts + "\n\n"
                    "请严格输出 JSON，且仅输出 JSON，结构为："
                    "{\"summary\":\"整体趋势，80字以内\","
                    "\"opportunities\":[{\"topic\":\"可跟进选题\",\"reason\":\"为什么值得做\",\"source_rank\":1,\"heat\":\"高/中/低\"}],"
                    "\"risk_notes\":[\"需要规避的内容或表达风险\"],"
                    "\"next_actions\":[\"下一步建议\"]}。"
                    "opportunities 给 3~6 条，优先选择点赞和评论都较高、讨论空间大的内容。"
                ),
            },
        ], temperature=0.35, max_tokens=1800, response_format={"type": "json_object"})
        analysis = parse_glm_article_json(raw, context="发现热帖分析")
        assert_not_political_content(json.dumps(analysis, ensure_ascii=False), "发现热帖分析结果")
    except RuntimeError as exc:
        status = 400 if "禁止生成或发布中国领导人相关内容" in str(exc) else 500
        app_log("error" if status >= 500 else "warn", "discovery.analysis_failed", platform=platform, error=str(exc))
        return jsonify({"detail": str(exc), "blocked": "禁止生成或发布中国领导人相关内容" in str(exc)}), status
    return jsonify({
        "ok": True,
        "platform": platform,
        "platform_name": platform_name,
        "used_count": len(safe_posts),
        "blocked_count": len(blocked_posts),
        "blocked_posts": blocked_posts[:8],
        "analysis": analysis,
        "msg": "已完成%s热帖 AI 分析" % platform_name,
    })
