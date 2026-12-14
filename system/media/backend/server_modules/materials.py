# -*- coding: utf-8 -*-
# Loaded by backend/server.py into the shared Flask runtime namespace.

MATERIALS_DIR = os.path.join(DATA_DIR, "materials")
os.makedirs(MATERIALS_DIR, exist_ok=True)

MATERIAL_ALLOWED_IMAGE_MIME = {
    "image/jpeg": ".jpg",
    "image/png": ".png",
    "image/webp": ".webp",
    "image/gif": ".gif",
    "image/svg+xml": ".svg",
}


def _safe_material_text(value, fallback="", max_len=500):
    text = str(value if value is not None else fallback).strip()
    if not text:
        text = str(fallback or "").strip()
    return text[:max_len]


def _material_abs_path(local_path):
    if not local_path:
        return ""
    path = local_path if os.path.isabs(local_path) else os.path.join(DATA_DIR, local_path)
    path = os.path.abspath(path)
    root = os.path.abspath(MATERIALS_DIR)
    if not (path == root or path.startswith(root + os.sep)):
        raise RuntimeError("素材路径越界")
    return path


def _guess_material_ext(mime_type, url):
    mime = (mime_type or "").split(";")[0].strip().lower()
    if mime in MATERIAL_ALLOWED_IMAGE_MIME:
        return MATERIAL_ALLOWED_IMAGE_MIME[mime]
    parsed_path = urllib.parse.urlparse(url or "").path.lower()
    _, ext = os.path.splitext(parsed_path)
    if ext in (".jpg", ".jpeg", ".png", ".webp", ".gif", ".svg"):
        return ".jpg" if ext == ".jpeg" else ext
    return ".jpg"


def _normalize_material_url(url, base_url=""):
    url = str(url or "").strip()
    if not url:
        return ""
    if base_url:
        url = urllib.parse.urljoin(base_url, url)
    parsed = urllib.parse.urlparse(url)
    if parsed.scheme in ("http", "https", "data"):
        return url
    return ""


def _read_data_url_image(data_url):
    match = re.match(r"^data:([^;,]+)(;base64)?,(.*)$", str(data_url or ""), re.I | re.S)
    if not match:
        raise RuntimeError("data URL 格式不正确")
    mime = match.group(1).strip().lower()
    if mime not in MATERIAL_ALLOWED_IMAGE_MIME:
        raise RuntimeError("暂不支持该图片类型: " + mime)
    payload = match.group(3)
    if match.group(2):
        import base64
        data = base64.b64decode(payload)
    else:
        data = urllib.parse.unquote_to_bytes(payload)
    return data, mime


def _download_material_image(url):
    url = str(url or "").strip()
    if not url:
        raise RuntimeError("图片 URL 不能为空")
    if url.startswith("data:"):
        return _read_data_url_image(url)
    parsed = urllib.parse.urlparse(url)
    if parsed.scheme not in ("http", "https"):
        raise RuntimeError("图片 URL 必须是 http/https 或 data URL")
    try:
        resp = requests.get(url, timeout=18, headers={
            "User-Agent": "Mozilla/5.0 MediaPublisherMaterialBot/1.0",
            "Accept": "image/avif,image/webp,image/apng,image/svg+xml,image/*,*/*;q=0.8",
        })
    except Exception as exc:
        raise RuntimeError("下载图片失败: " + str(exc))
    if resp.status_code >= 400:
        raise RuntimeError("下载图片失败: HTTP " + str(resp.status_code))
    mime = (resp.headers.get("Content-Type") or "").split(";")[0].strip().lower()
    if not mime or mime == "application/octet-stream":
        ext = os.path.splitext(urllib.parse.urlparse(url).path.lower())[1]
        mime = {
            ".jpg": "image/jpeg",
            ".jpeg": "image/jpeg",
            ".png": "image/png",
            ".webp": "image/webp",
            ".gif": "image/gif",
            ".svg": "image/svg+xml",
        }.get(ext, "image/jpeg")
    if mime not in MATERIAL_ALLOWED_IMAGE_MIME:
        raise RuntimeError("下载结果不是支持的图片类型: " + mime)
    return resp.content, mime


def _image_dimensions(data, mime):
    try:
        if mime == "image/png" and data[:8] == b"\x89PNG\r\n\x1a\n" and len(data) >= 24:
            import struct
            return struct.unpack(">II", data[16:24])
        if mime == "image/jpeg" and data[:2] == b"\xff\xd8":
            idx = 2
            while idx + 9 < len(data):
                if data[idx] != 0xFF:
                    idx += 1
                    continue
                marker = data[idx + 1]
                idx += 2
                if marker in (0xD8, 0xD9):
                    continue
                if idx + 2 > len(data):
                    break
                size = int.from_bytes(data[idx:idx + 2], "big")
                if marker in (0xC0, 0xC1, 0xC2, 0xC3, 0xC5, 0xC6, 0xC7, 0xC9, 0xCA, 0xCB, 0xCD, 0xCE, 0xCF):
                    if idx + 7 <= len(data):
                        h = int.from_bytes(data[idx + 3:idx + 5], "big")
                        w = int.from_bytes(data[idx + 5:idx + 7], "big")
                        return w, h
                idx += max(size, 2)
        if mime == "image/svg+xml":
            text = data[:3000].decode("utf-8", "ignore")
            w = re.search(r'\bwidth=["\']?([0-9.]+)', text)
            h = re.search(r'\bheight=["\']?([0-9.]+)', text)
            if w and h:
                return int(float(w.group(1))), int(float(h.group(1)))
            vb = re.search(r'\bviewBox=["\'][^"\']*?\s+([0-9.]+)\s+([0-9.]+)["\']', text)
            if vb:
                return int(float(vb.group(1))), int(float(vb.group(2)))
    except Exception:
        pass
    return None, None


def _insert_material_asset(title, source_type, source_url, page_url, data, mime_type, tags="", description="", raw=None):
    ext = _guess_material_ext(mime_type, source_url)
    digest = hashlib.sha256(data[:1024 * 1024] + str(time.time()).encode("utf-8")).hexdigest()[:18]
    filename = "%s%s" % (digest, ext)
    abs_path = os.path.join(MATERIALS_DIR, filename)
    with open(abs_path, "wb") as fh:
        fh.write(data)
    width, height = _image_dimensions(data, mime_type)
    public_url = "/materials-files/" + filename
    rel_path = os.path.relpath(abs_path, DATA_DIR)
    now = datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    with get_db() as conn:
        cur = conn.execute(
            """
            INSERT INTO material_assets
            (title, kind, source_type, source_url, page_url, local_path, public_url, mime_type,
             width, height, file_size, tags, description, status, raw_json, created_at, updated_at)
            VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
            """,
            (
                _safe_material_text(title, "未命名素材", 180),
                "image",
                source_type,
                source_url[:1200],
                page_url[:1200] if page_url else "",
                rel_path,
                public_url,
                mime_type,
                width,
                height,
                len(data),
                _safe_material_text(tags, "", 300),
                _safe_material_text(description, "", 1000),
                "ready",
                json.dumps(raw or {}, ensure_ascii=False),
                now,
                now,
            ),
        )
        conn.commit()
        row = conn.execute("SELECT * FROM material_assets WHERE id=?", (cur.lastrowid,)).fetchone()
    app_log("info", "materials.asset_saved", asset_id=row["id"], source_type=source_type, mime=mime_type, size=len(data))
    return material_asset_to_dict(row)


def material_asset_to_dict(row):
    item = dict(row)
    if item.get("raw_json"):
        try:
            item["raw"] = json.loads(item["raw_json"])
        except Exception:
            item["raw"] = None
    else:
        item["raw"] = None
    # 列表只需要小图，缩略图路由会按需生成并长缓存
    public_url = str(item.get("public_url") or "")
    item["thumb_url"] = public_url.replace("/materials-files/", "/materials-thumbs/", 1) if public_url.startswith("/materials-files/") else public_url
    return item


def extract_image_urls_from_html(raw_html, base_url):
    html = str(raw_html or "")
    images = []
    seen = set()

    def add(url, title="", alt="", source="html"):
        full = _normalize_material_url(html_lib.unescape(url or ""), base_url)
        if not full or full in seen:
            return
        seen.add(full)
        images.append({
            "url": full,
            "title": _safe_material_text(title or alt or "网页图片", "网页图片", 160),
            "alt": _safe_material_text(alt, "", 240),
            "source": source,
        })

    for m in re.finditer(r"<img\b[^>]*>", html, re.I):
        tag = m.group(0)
        attrs = {}
        for am in re.finditer(r'([\w:-]+)\s*=\s*["\']([^"\']*)["\']', tag):
            attrs[am.group(1).lower()] = am.group(2)
        src = attrs.get("src") or attrs.get("data-src") or attrs.get("data-original") or attrs.get("data-url")
        srcset = attrs.get("srcset") or attrs.get("data-srcset")
        alt = attrs.get("alt") or attrs.get("title") or ""
        if src:
            add(src, alt or "网页图片", alt, "img")
        if srcset:
            candidates = []
            for part in srcset.split(","):
                bits = part.strip().split()
                if not bits:
                    continue
                weight = 0
                if len(bits) > 1:
                    try:
                        weight = int(re.sub(r"\D+", "", bits[1]) or "0")
                    except Exception:
                        weight = 0
                candidates.append((weight, bits[0]))
            if candidates:
                add(sorted(candidates, reverse=True)[0][1], alt or "网页图片", alt, "srcset")
    for m in re.finditer(r'<meta\b[^>]*(?:property|name)=["\'](?:og:image|twitter:image)["\'][^>]*content=["\']([^"\']+)["\']', html, re.I):
        add(m.group(1), "社交封面图", "", "meta")
    return images


def fetch_material_page_images(page_url, limit=12):
    page_url = str(page_url or "").strip()
    parsed = urllib.parse.urlparse(page_url)
    if parsed.scheme not in ("http", "https"):
        raise RuntimeError("网页链接必须是 http/https 地址")
    try:
        resp = requests.get(page_url, timeout=18, headers={
            "User-Agent": "Mozilla/5.0 MediaPublisherMaterialBot/1.0",
            "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
        })
    except Exception as exc:
        raise RuntimeError("读取网页失败: " + str(exc))
    if resp.status_code >= 400:
        raise RuntimeError("读取网页失败: HTTP " + str(resp.status_code))
    if not resp.encoding or resp.encoding.lower() in ("iso-8859-1", "latin-1"):
        resp.encoding = resp.apparent_encoding or "utf-8"
    images = extract_image_urls_from_html(resp.text or "", page_url)
    return images[:max(1, min(30, int(limit or 12)))]


MATERIAL_IMAGE_SEARCH_ENGINES = {
    "bing": "必应图片",
    "google": "Google 图片",
    "baidu": "百度图片",
}


def _normalize_google_domain(value):
    # Copied from the local googleads scraper and kept dependency-free here.
    raw = (value or "google.com").strip().lower()
    if raw.startswith("https://"):
        raw = raw[len("https://"):]
    if raw.startswith("http://"):
        raw = raw[len("http://"):]
    raw = raw.split("/", 1)[0].split("?", 1)[0]
    if raw.startswith("www."):
        raw = raw[4:]
    if not re.fullmatch(r"(?:[a-z0-9-]+\.)*google\.[a-z.]+", raw):
        return "google.com"
    return raw


def _material_search_headers(referer=""):
    headers = {
        "User-Agent": (
            "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
            "AppleWebKit/537.36 (KHTML, like Gecko) "
            "Chrome/124.0.0.0 Safari/537.36"
        ),
        "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,image/avif,image/webp,*/*;q=0.8",
        "Accept-Language": "zh-CN,zh;q=0.9,en;q=0.7",
    }
    if referer:
        headers["Referer"] = referer
    return headers


def _baidu_image_search_headers():
    """百度图片接口的请求头。

    说明:
        UA 必须是完整的浏览器 UA。裸的 "Mozilla/5.0" 会被判成爬虫，百度回的是
        HTTP 200 + {"antiFlag":1,"message":"Forbid spider access"}（82 字节，data 为空），
        代码看到 200 不当失败，只表现为「没有抓到可用图片」，跟关键词无关。
        换成真实 Chrome UA 后同一个 URL 返回 141KB、data 37 条。
    """
    return {
        "User-Agent": ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
                       "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"),
        "Referer": "https://image.baidu.com/",
        "Accept": "application/json, text/plain, */*",
        "Accept-Language": "zh-CN,zh;q=0.9",
    }


def _strip_material_html(text):
    text = html_lib.unescape(str(text or ""))
    text = re.sub(r"<[^>]+>", "", text)
    return re.sub(r"\s+", " ", text).strip()


def _clean_material_image_url(raw_url, base_url=""):
    text = html_lib.unescape(str(raw_url or "")).strip()
    if not text:
        return ""
    text = text.replace("\\/", "/").replace("\\u0026", "&").replace("\\u003d", "=")
    text = text.strip(" \t\r\n\"'()[]{};,")
    if text.startswith("//"):
        text = "https:" + text
    if base_url:
        text = urllib.parse.urljoin(base_url, text)
    parsed = urllib.parse.urlparse(text)
    if parsed.scheme not in ("http", "https", "data"):
        return ""
    if parsed.scheme in ("http", "https"):
        qs = urllib.parse.parse_qs(parsed.query)
        for key in ("imgurl", "mediaurl", "url"):
            nested = (qs.get(key) or [""])[0]
            if nested:
                nested_clean = _clean_material_image_url(nested)
                if nested_clean:
                    return nested_clean
    return text


def _is_probable_search_image_url(url):
    url = str(url or "").strip()
    if url.startswith("data:image/"):
        return not url.startswith("data:image/gif")
    parsed = urllib.parse.urlparse(url)
    if parsed.scheme not in ("http", "https"):
        return False
    host = parsed.netloc.lower()
    path = parsed.path.lower()
    full = url.lower()
    if any(bad in full for bad in (
        "googlelogo", "/logos/", "/branding/", "/favicon", "sprite", "blank.gif",
        "baidu_jgylogo", "static/common",
    )):
        return False
    if re.search(r"\.(?:jpe?g|png|webp|gif|svg)(?:$|[?#])", path):
        return True
    if "encrypted-tbn" in host or "gstatic.com" in host and "/images" in path:
        return True
    if any(domain in host for domain in ("bdimg.com", "bdstatic.com", "baidu.com")) and any(
        token in full for token in ("image", "thumb", "img", "pic", "it/u=")
    ):
        return True
    return any(token in full for token in ("/image/", "/images/", "/img/", "/photo/", "thumbnail", "thumburl"))


def _append_search_image_candidate(candidates, seen, url, keyword, title="", source="", page_url=""):
    cleaned = _clean_material_image_url(url, page_url)
    if not cleaned or cleaned in seen or not _is_probable_search_image_url(cleaned):
        return
    seen.add(cleaned)
    candidates.append({
        "url": cleaned,
        "title": _safe_material_text(_strip_material_html(title) or (keyword + " 相关图片"), keyword + " 相关图片", 180),
        "source": _safe_material_text(source, "", 80),
        "page_url": page_url,
    })


def _extract_images_from_search_html(raw_html, keyword, page_url, limit=30):
    html = str(raw_html or "")
    candidates = []
    seen = set()

    for m in re.finditer(r"<img\b[^>]*>", html, re.I):
        tag = m.group(0)
        attrs = {}
        for am in re.finditer(r'([\w:-]+)\s*=\s*["\']([^"\']*)["\']', tag):
            attrs[am.group(1).lower()] = am.group(2)
        title = attrs.get("alt") or attrs.get("title") or keyword
        for key in ("src", "data-src", "data-iurl", "data-original", "data-lazy-src"):
            _append_search_image_candidate(candidates, seen, attrs.get(key), keyword, title, "img", page_url)
        srcset = attrs.get("srcset") or attrs.get("data-srcset")
        if srcset:
            for part in srcset.split(","):
                bits = part.strip().split()
                if bits:
                    _append_search_image_candidate(candidates, seen, bits[0], keyword, title, "srcset", page_url)
        if len(candidates) >= limit:
            return candidates[:limit]

    for key in ("thumbURL", "thumbnailUrl", "middleURL", "objURL", "hoverURL", "replaceUrl"):
        pattern = r'["\']%s["\']\s*:\s*["\']([^"\']+)["\']' % re.escape(key)
        for m in re.finditer(pattern, html, re.I):
            _append_search_image_candidate(candidates, seen, m.group(1), keyword, keyword, key, page_url)
            if len(candidates) >= limit:
                return candidates[:limit]

    for m in re.finditer(r'https?:\\?/\\?/[^"\'<>\s]+', html):
        _append_search_image_candidate(candidates, seen, m.group(0), keyword, keyword, "embedded_url", page_url)
        if len(candidates) >= limit:
            return candidates[:limit]
    return candidates[:limit]


def _keyword_image_search_bing(keyword, limit=12):
    """必应图片：HTML 页面里每个结果都带一段 JSON（murl=原图、turl=缩略图），无需 key。
    百度的 acjson 接口已经返回 Forbid spider access，必应目前是最稳的免鉴权来源。"""
    page_url = "https://www.bing.com/images/search?" + urllib.parse.urlencode({
        "q": keyword,
        "form": "HDRSC2",
        "first": "1",
        # photo-photo 只要「照片」类结果，能挡掉相当一部分海报、宣传图、插画
        "qft": "+filterui:imagesize-large+filterui:photo-photo",
    })
    try:
        resp = requests.get(page_url, timeout=(5, 12), headers=_material_search_headers("https://www.bing.com/"))
    except Exception as exc:
        raise RuntimeError("必应图片搜索失败: " + str(exc))
    if resp.status_code >= 400:
        raise RuntimeError("必应图片搜索失败: HTTP " + str(resp.status_code))
    if not resp.encoding or resp.encoding.lower() in ("iso-8859-1", "latin-1"):
        resp.encoding = resp.apparent_encoding or "utf-8"
    html = resp.text or ""
    candidates = []
    seen = set()
    # 每个结果块是一段 HTML 转义后的 JSON：m="{&quot;murl&quot;:&quot;原图&quot;,
    # &quot;turl&quot;:&quot;缩略图&quot;,&quot;t&quot;:&quot;标题&quot;,&quot;purl&quot;:&quot;来源页&quot;}"
    # 整块解析才能把标题/来源页和图片对上，调用方要靠标题做涉政、宣传物料过滤。
    for m in re.finditer(r'm="(\{&quot;.*?\})"', html):
        try:
            info = json.loads(html_lib.unescape(m.group(1)))
        except Exception:
            continue
        if not isinstance(info, dict):
            continue
        title = _strip_material_html(info.get("t") or "") or keyword
        source_page = str(info.get("purl") or "") or page_url
        for key in ("murl", "turl"):
            url = str(info.get(key) or "").replace("\\/", "/")
            if not url:
                continue
            _append_search_image_candidate(candidates, seen, url, keyword, title, key, source_page)
            break
        if len(candidates) >= max(limit, 30):
            return candidates[:max(limit, 30)]
    if not candidates:
        # 兜底：页面结构变了就退回按 murl/turl 直接抓 URL（此时拿不到真实标题）
        for m in re.finditer(r"&quot;murl&quot;:&quot;(.*?)&quot;", html):
            url = html_lib.unescape(m.group(1)).replace("\\/", "/")
            _append_search_image_candidate(candidates, seen, url, keyword, keyword, "murl", page_url)
            if len(candidates) >= max(limit, 30):
                break
    if not candidates:
        candidates = _extract_images_from_search_html(html, keyword, page_url, limit=max(limit, 30))
    return candidates[:max(limit, 30)]


def _keyword_image_search_google(keyword, limit=12):
    domain = _normalize_google_domain(os.environ.get("MATERIAL_GOOGLE_DOMAIN", "google.com"))
    base = "https://www.%s/search" % domain
    params = {
        "tbm": "isch",
        "q": keyword,
        "hl": os.environ.get("MATERIAL_GOOGLE_HL", "zh-CN"),
        "pws": "0",
        "safe": "active",
        "ijn": "0",
    }
    gl = os.environ.get("MATERIAL_GOOGLE_GL", "").strip().lower()
    if gl:
        params["gl"] = gl
    page_url = base + "?" + urllib.parse.urlencode(params)
    try:
        resp = requests.get(page_url, timeout=(5, 10), headers=_material_search_headers("https://www.%s/" % domain))
    except Exception as exc:
        raise RuntimeError("Google 图片搜索失败: " + str(exc))
    if resp.status_code >= 400:
        raise RuntimeError("Google 图片搜索失败: HTTP " + str(resp.status_code))
    if not resp.encoding or resp.encoding.lower() in ("iso-8859-1", "latin-1"):
        resp.encoding = resp.apparent_encoding or "utf-8"
    html = resp.text or ""
    lowered = html.lower()
    if "/sorry/" in resp.url or "unusual traffic" in lowered or "异常流量" in html:
        raise RuntimeError("Google 图片搜索触发验证，请切换百度或稍后重试")
    return _extract_images_from_search_html(html, keyword, resp.url or page_url, limit=max(limit, 30))


def _keyword_image_search_baidu(keyword, limit=12):
    api_url = "https://image.baidu.com/search/acjson"
    # Baidu's image JSON endpoint is parameter-sensitive; keep this aligned with
    # the minimal query verified in the local googleads-style scraper workflow.
    params = {
        "tn": "resultjson_com",
        "ipn": "rj",
        "ct": "201326592",
        "queryWord": keyword,
        "word": keyword,
        "pn": "0",
        "rn": str(max(10, min(60, int(limit or 12) * 3))),
        "ie": "utf-8",
        "oe": "utf-8",
    }
    page_url = api_url + "?" + urllib.parse.urlencode(params)
    try:
        resp = requests.get(page_url, timeout=(5, 10), headers=_baidu_image_search_headers())
    except Exception as exc:
        raise RuntimeError("百度图片搜索失败: " + str(exc))
    if resp.status_code >= 400:
        raise RuntimeError("百度图片搜索失败: HTTP " + str(resp.status_code))
    candidates = []
    seen = set()
    try:
        data = resp.json()
    except Exception:
        data = None
    if data:
        for item in data.get("data") or []:
            if not isinstance(item, dict):
                continue
            title = item.get("fromPageTitleEnc") or item.get("fromPageTitle") or item.get("di") or keyword
            for key in ("thumbURL", "middleURL", "hoverURL"):
                _append_search_image_candidate(candidates, seen, item.get(key), keyword, title, key, page_url)
                if len(candidates) >= max(limit, 30):
                    return candidates[:max(limit, 30)]
    if not candidates:
        if not resp.encoding or resp.encoding.lower() in ("iso-8859-1", "latin-1"):
            resp.encoding = resp.apparent_encoding or "utf-8"
        candidates = _extract_images_from_search_html(resp.text or "", keyword, page_url, limit=max(limit, 30))
    return candidates[:max(limit, 30)]


def search_material_images_by_keyword(keyword, engine="google", limit=8):
    keyword = _safe_material_text(keyword, "", 120)
    if not keyword:
        raise RuntimeError("关键词不能为空")
    engine = str(engine or "google").strip().lower()
    if engine not in MATERIAL_IMAGE_SEARCH_ENGINES:
        raise RuntimeError("暂不支持该搜图来源")
    limit = max(1, min(12, int(limit or 8)))
    if engine == "baidu":
        candidates = _keyword_image_search_baidu(keyword, limit=limit)
    elif engine == "bing":
        candidates = _keyword_image_search_bing(keyword, limit=limit)
    else:
        candidates = _keyword_image_search_google(keyword, limit=limit)
    if not candidates:
        raise RuntimeError("没有抓到可用图片，请换一个关键词或切换搜图来源")
    return candidates


def _existing_material_by_source_url(source_url):
    if not source_url or str(source_url).startswith("data:"):
        return None
    with get_db() as conn:
        row = conn.execute(
            "SELECT * FROM material_assets WHERE source_url=? AND kind='image' AND status='ready' ORDER BY id DESC LIMIT 1",
            (source_url,),
        ).fetchone()
    return material_asset_to_dict(row) if row else None


def _material_link_context(data):
    def clean_int(value):
        try:
            n = int(value)
            return n if n > 0 else None
        except Exception:
            return None

    return {
        "article_id": clean_int(data.get("article_id")),
        "task_id": clean_int(data.get("task_id")),
        "queue_id": clean_int(data.get("queue_id")),
        "role": _safe_material_text(data.get("role") or "body", "body", 40),
    }


def link_material_asset(asset_id, article_id=None, task_id=None, queue_id=None, role="body", sort_order=0):
    if not asset_id or not (article_id or task_id or queue_id):
        return False
    now = datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    with get_db() as conn:
        conn.execute(
            """
            INSERT OR IGNORE INTO material_asset_links
            (asset_id, article_id, task_id, queue_id, role, sort_order, created_at)
            VALUES (?,?,?,?,?,?,?)
            """,
            (
                int(asset_id),
                article_id,
                task_id,
                queue_id,
                _safe_material_text(role or "body", "body", 40),
                int(sort_order or 0),
                now,
            ),
        )
        conn.commit()
    return True


def link_material_assets_to_context(assets, context, role="body"):
    linked = 0
    for idx, asset in enumerate(assets or []):
        if link_material_asset(
            asset.get("id"),
            article_id=context.get("article_id"),
            task_id=context.get("task_id"),
            queue_id=context.get("queue_id"),
            role=role,
            sort_order=idx,
        ):
            linked += 1
    return linked


def load_material_assets_for_article(article_id=None, task_id=None, queue_id=None, role="body", limit=6):
    role = _safe_material_text(role or "body", "body", 40)
    limit = max(1, min(12, int(limit or 6)))
    where = ["l.role=?"]
    params = [role]
    if article_id:
        where.append("l.article_id=?")
        params.append(int(article_id))
    elif task_id:
        where.append("l.task_id=?")
        params.append(int(task_id))
    elif queue_id:
        where.append("l.queue_id=?")
        params.append(int(queue_id))
    else:
        return []
    params.append(limit)
    with get_db() as conn:
        rows = conn.execute(
            """
            SELECT a.*, l.sort_order, l.article_id AS linked_article_id, l.task_id AS linked_task_id,
                   l.queue_id AS linked_queue_id, l.role AS linked_role
            FROM material_asset_links l
            JOIN material_assets a ON a.id = l.asset_id
            WHERE %s AND a.kind='image' AND a.status='ready'
            ORDER BY l.sort_order ASC, l.id ASC
            LIMIT ?
            """ % " AND ".join(where),
            params,
        ).fetchall()
    return [material_asset_to_dict(r) for r in rows]


def attach_body_materials_to_article(article, article_id=None, task_id=None, queue_id=None):
    assets = load_material_assets_for_article(article_id=article_id, task_id=task_id, queue_id=queue_id, role="body", limit=6)
    if not assets:
        return article
    article["body_materials"] = assets
    article["body_material_ids"] = [item.get("id") for item in assets if item.get("id")]
    return article


def copy_queue_material_links_to_article(queue_id, article_id, role="body"):
    if not queue_id or not article_id:
        return 0
    assets = load_material_assets_for_article(queue_id=queue_id, role=role, limit=12)
    return link_material_assets_to_context(assets, {"article_id": int(article_id)}, role=role)


def material_asset_to_data_url(asset):
    path = _material_abs_path(asset.get("local_path") or "")
    if not path or not os.path.exists(path):
        raise RuntimeError("正文插图素材文件不存在: %s" % (asset.get("id") or ""))
    mime = (asset.get("mime_type") or "image/jpeg").split(";")[0].strip().lower()
    if mime not in MATERIAL_ALLOWED_IMAGE_MIME:
        raise RuntimeError("正文插图素材类型不支持: " + mime)
    import base64
    with open(path, "rb") as fh:
        payload = base64.b64encode(fh.read()).decode("ascii")
    return "data:%s;base64,%s" % (mime, payload)


@app.route("/materials-files/<path:filename>")
def serve_material_file(filename):
    # 文件名是内容哈希，改内容必然换名，所以可以长缓存。
    # 之前没给 max_age，Werkzeug 会发 Cache-Control: no-cache，
    # 每次进素材中心都要为每张图再走一次 304 往返。
    return send_from_directory(MATERIALS_DIR, filename, max_age=604800)


@app.route("/materials-thumbs/<path:filename>")
def serve_material_thumb(filename):
    """列表用的缩略图：原图动辄 1MB+，而卡片只有 180px 宽。

    第一次访问时生成并落盘到 materials/_thumbs/，之后直接发文件。
    gif/svg 不缩（动图和矢量缩了反而出问题），直接回退原图。
    """
    ext = os.path.splitext(filename)[1].lower()
    if ext in (".gif", ".svg"):
        return send_from_directory(MATERIALS_DIR, filename, max_age=604800)
    thumb_dir = os.path.join(MATERIALS_DIR, "_thumbs")
    thumb_name = os.path.splitext(os.path.basename(filename))[0] + ".jpg"
    thumb_path = os.path.join(thumb_dir, thumb_name)
    if not os.path.exists(thumb_path):
        src = _material_abs_path(os.path.join("materials", filename))
        if not os.path.exists(src):
            return jsonify({"ok": False, "msg": "素材文件不存在"}), 404
        try:
            from PIL import Image
            os.makedirs(thumb_dir, exist_ok=True)
            with Image.open(src) as im:
                im = im.convert("RGB")
                im.thumbnail((480, 480), Image.LANCZOS)
                im.save(thumb_path, "JPEG", quality=82, optimize=True)
        except Exception as exc:
            app_log("warn", "material.thumb_failed", filename=filename, error=str(exc))
            return send_from_directory(MATERIALS_DIR, filename, max_age=604800)
    return send_from_directory(thumb_dir, thumb_name, max_age=604800)


@app.route("/api/materials", methods=["GET"])
def list_materials_api():
    limit = min(200, max(1, int(request.args.get("limit", 80) or 80)))
    kind = str(request.args.get("kind") or "image").strip()
    query = str(request.args.get("q") or "").strip()
    where = ["kind=?"]
    params = [kind]
    if query:
        where.append("(title LIKE ? OR tags LIKE ? OR description LIKE ? OR source_url LIKE ?)")
        like = "%" + query + "%"
        params.extend([like, like, like, like])
    sql = "SELECT * FROM material_assets WHERE " + " AND ".join(where) + " ORDER BY id DESC LIMIT ?"
    params.append(limit)
    with get_db() as conn:
        rows = conn.execute(sql, params).fetchall()
    return jsonify({"items": [material_asset_to_dict(r) for r in rows]})


@app.route("/api/materials/from-url", methods=["POST"])
def add_material_from_url_api():
    data = request.get_json() or {}
    url = str(data.get("url") or "").strip()
    try:
        image_data, mime = _download_material_image(url)
        asset = _insert_material_asset(
            title=data.get("title") or "图片素材",
            source_type="url" if not url.startswith("data:") else "data_url",
            source_url=url,
            page_url=data.get("page_url") or "",
            data=image_data,
            mime_type=mime,
            tags=data.get("tags") or "",
            description=data.get("description") or "",
            raw={"manual": True},
        )
        return jsonify({"ok": True, "asset": asset}), 201
    except RuntimeError as exc:
        app_log("warn", "materials.add_url_failed", url=url[:200], error=str(exc))
        return jsonify({"detail": str(exc)}), 400


@app.route("/api/materials/crawl", methods=["POST"])
def crawl_materials_api():
    data = request.get_json() or {}
    page_url = str(data.get("url") or "").strip()
    limit = min(20, max(1, int(data.get("limit") or 8)))
    saved = []
    failed = []
    try:
        candidates = fetch_material_page_images(page_url, limit=limit)
        for idx, item in enumerate(candidates[:limit]):
            try:
                image_data, mime = _download_material_image(item["url"])
                saved.append(_insert_material_asset(
                    title=item.get("title") or ("网页图片 %s" % (idx + 1)),
                    source_type="crawl",
                    source_url=item["url"],
                    page_url=page_url,
                    data=image_data,
                    mime_type=mime,
                    tags=data.get("tags") or "网页抓取",
                    description=data.get("description") or "",
                    raw=item,
                ))
            except Exception as img_exc:
                failed.append({"url": item.get("url"), "error": str(img_exc)})
        app_log("info", "materials.crawl_done", page_url=page_url[:200], saved=len(saved), failed=len(failed))
        return jsonify({
            "ok": True,
            "page_url": page_url,
            "candidates": candidates,
            "saved": saved,
            "failed": failed,
            "msg": "已抓取 %s 张图片素材" % len(saved),
        }), 201
    except RuntimeError as exc:
        app_log("warn", "materials.crawl_failed", page_url=page_url[:200], error=str(exc))
        return jsonify({"detail": str(exc)}), 400


@app.route("/api/materials/search", methods=["POST"])
def search_materials_api():
    data = request.get_json() or {}
    keyword = _safe_material_text(data.get("keyword"), "", 120)
    engine = str(data.get("engine") or "google").strip().lower()
    limit = min(12, max(1, int(data.get("limit") or 6)))
    link_context = _material_link_context(data)
    task_context = dict(link_context, context_type=data.get("context_type") or "")
    saved = []
    reused = []
    failed = []
    try:
        try:
            candidates = search_material_images_by_keyword(keyword, engine=engine, limit=limit)
        except RuntimeError as search_exc:
            if engine != "google":
                raise
            app_log("warn", "materials.google_search_fallback", keyword=keyword, error=str(search_exc))
            engine = "baidu"
            candidates = search_material_images_by_keyword(keyword, engine=engine, limit=limit)
        for idx, item in enumerate(candidates):
            if len(saved) + len(reused) >= limit:
                break
            source_url = item.get("url") or ""
            existing = _existing_material_by_source_url(source_url)
            if existing:
                reused.append(existing)
                continue
            try:
                image_data, mime = _download_material_image(source_url)
                saved.append(_insert_material_asset(
                    title=item.get("title") or ("%s 相关图片 %s" % (keyword, idx + 1)),
                    source_type="keyword_" + engine,
                    source_url=source_url,
                    page_url=item.get("page_url") or "",
                    data=image_data,
                    mime_type=mime,
                    tags=data.get("tags") or ("关键词搜图,%s,%s" % (keyword, engine)),
                    description=data.get("description") or ("按文章关键词“%s”从%s搜索入库" % (
                        keyword,
                        MATERIAL_IMAGE_SEARCH_ENGINES.get(engine, engine),
                    )),
                    raw=dict(item, keyword=keyword, engine=engine, task_context=task_context),
                ))
            except Exception as img_exc:
                failed.append({"url": source_url, "title": item.get("title") or "", "error": str(img_exc)})
        app_log(
            "info",
            "materials.keyword_search_done",
            keyword=keyword,
            engine=engine,
            candidates=len(candidates),
            saved=len(saved),
            reused=len(reused),
            failed=len(failed),
        )
        linked = link_material_assets_to_context(saved + reused, link_context, role=link_context.get("role") or "body")
        return jsonify({
            "ok": True,
            "keyword": keyword,
            "engine": engine,
            "engine_label": MATERIAL_IMAGE_SEARCH_ENGINES.get(engine, engine),
            "candidates": candidates,
            "saved": saved,
            "reused": reused,
            "failed": failed,
            "assets": saved + reused,
            "linked": linked,
            "role": link_context.get("role") or "body",
            "msg": "已入库 %s 张，复用 %s 张" % (len(saved), len(reused)),
        }), 201
    except RuntimeError as exc:
        app_log("warn", "materials.keyword_search_failed", keyword=keyword, engine=engine, error=str(exc))
        return jsonify({"detail": str(exc)}), 400


@app.route("/api/materials/<int:asset_id>", methods=["DELETE"])
def delete_material_api(asset_id):
    with get_db() as conn:
        row = conn.execute("SELECT * FROM material_assets WHERE id=?", (asset_id,)).fetchone()
        if not row:
            return jsonify({"detail": "素材不存在"}), 404
        conn.execute("DELETE FROM material_assets WHERE id=?", (asset_id,))
        conn.commit()
    try:
        path = _material_abs_path(row["local_path"])
        if path and os.path.exists(path):
            os.remove(path)
        thumb = os.path.join(MATERIALS_DIR, "_thumbs", os.path.splitext(os.path.basename(path or ""))[0] + ".jpg")
        if os.path.basename(path or "") and os.path.exists(thumb):
            os.remove(thumb)
    except Exception as exc:
        app_log("warn", "materials.file_delete_failed", asset_id=asset_id, error=str(exc))
    return jsonify({"ok": True})


@app.route("/api/materials/article/<int:article_id>", methods=["GET"])
def list_article_materials_api(article_id):
    role = request.args.get("role") or "body"
    assets = load_material_assets_for_article(article_id=article_id, role=role, limit=12)
    return jsonify({
        "ok": True,
        "article_id": article_id,
        "role": role,
        "items": assets,
        "count": len(assets),
    })
