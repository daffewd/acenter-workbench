# -*- coding: utf-8 -*-
# Loaded by backend/server.py into the shared Flask runtime namespace.
#
# 文章管理 ↔ 创作者平台的联动：把本地文章和平台作品对上号，同步平台真实状态，支持平台侧删除。
#
# 为什么需要 article_platform_posts 这张表：
#   在它之前，本地和平台之间只有 analytics 的标题模糊匹配（阈值 6 个字，analytics.py:149）。
#   同一热点生成的几篇稿子标题高度相似，拿标题去平台删文章会删错。所以平台侧删除**只认 item_id**，
#   item_id 由发布成功后的平台反查（verify_*）拿到并落库。

PLATFORM_POST_LABELS = {
    "baijiahao": "百家号",
    "weixin": "微信公众号",
    "toutiao": "今日头条",
    "toutiao_micro": "微头条",
}

# 由 item_id 拼出「读者能直接打开的那篇」的地址。
# 百家号 verify 有时回的是后台预览地址（/builder/preview/s?id=...），那种要登录、不是读者页，
# 所以带后台特征的一律按 item_id 重拼；头条/微头条只回 item_id，也走这里。
# 公众号不在此列：mp 文章地址要 appmsgid+idx+sn 签名，光靠 item_id 拼不出来。
PLATFORM_POST_URL_BUILDERS = {
    "baijiahao": "https://baijiahao.baidu.com/s?id=%s",
    "toutiao": "https://www.toutiao.com/item/%s/",
    "toutiao_micro": "https://www.toutiao.com/w/%s/",
}

# 命中这些片段说明是创作者后台/预览地址，不是读者能直接看的那篇
BACKSTAGE_URL_HINTS = ("/builder/", "/preview/", "mp.weixin.qq.com/cgi-bin", "mp.toutiao.com")


def platform_post_url(platform, item_id, url=None):
    """返回读者可直接访问的文章地址；拿不到就返回空串。"""
    url = str(url or "").strip()
    item_id = str(item_id or "").strip()
    tpl = PLATFORM_POST_URL_BUILDERS.get(platform)
    if url and not any(hint in url for hint in BACKSTAGE_URL_HINTS):
        return url.replace("http://baijiahao.", "https://baijiahao.")
    if item_id and tpl:
        return tpl % item_id
    return ""




def _app_now():
    return datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S")


def _norm_title(text):
    return re.sub(r"\s+", "", str(text or ""))


def record_article_platform_post(article_id, platform, item_id=None, url=None, title=None,
                                 platform_status=None, status_code=None, is_draft=None, raw=None):
    """写入/更新一条「本地文章 → 平台作品」的对应关系。

    说明:
        item_id 可能拿不到（比如微头条现在没有反查接口），这时也先落一行占位，
        后面同步时再按标题把 item_id 补上；有 item_id 的行永远优先。
    """
    if not article_id or not platform:
        return None
    now = _app_now()
    with get_db() as conn:
        row = None
        if item_id:
            row = conn.execute(
                "SELECT id FROM article_platform_posts WHERE article_id=? AND platform=? AND item_id=?",
                (article_id, platform, str(item_id))).fetchone()
        if row is None:
            # 没有 item_id 的占位行：同一 (文章, 平台) 只留一条，拿到 item_id 后补写
            row = conn.execute(
                "SELECT id FROM article_platform_posts"
                " WHERE article_id=? AND platform=? AND (item_id IS NULL OR item_id='')",
                (article_id, platform)).fetchone()
        if row:
            conn.execute(
                "UPDATE article_platform_posts SET"
                " item_id=COALESCE(?, item_id), url=COALESCE(?, url),"
                " title_snapshot=COALESCE(?, title_snapshot),"
                " platform_status=COALESCE(?, platform_status), status_code=COALESCE(?, status_code),"
                " is_draft=COALESCE(?, is_draft), raw_json=COALESCE(?, raw_json),"
                " synced_at=?, updated_at=? WHERE id=?",
                (str(item_id) if item_id else None, url, title, platform_status,
                 str(status_code) if status_code is not None else None,
                 int(is_draft) if is_draft is not None else None,
                 json.dumps(raw, ensure_ascii=False) if raw else None,
                 now, now, row["id"]))
            post_id = row["id"]
        else:
            cur = conn.execute(
                "INSERT INTO article_platform_posts"
                " (article_id, platform, item_id, url, title_snapshot, platform_status, status_code,"
                "  is_draft, raw_json, synced_at) VALUES (?,?,?,?,?,?,?,?,?,?)",
                (article_id, platform, str(item_id) if item_id else None, url, title,
                 platform_status, str(status_code) if status_code is not None else None,
                 int(is_draft) if is_draft is not None else 0,
                 json.dumps(raw, ensure_ascii=False) if raw else None, now))
            post_id = cur.lastrowid
        conn.commit()
    return post_id


def record_platform_post_from_verify(article_id, platform, verify_result, url=None):
    """从 verify_* 的返回里把平台 item_id / 状态抠出来落库。

    说明:
        头条 verify 返回 found={title,status,status_desc,is_draft,id}，
        百家号返回 found={title,status,publish_at,id}，字段名不同但都有 id。
        以前这个 id 一路传到 hotspot_publish_queue.result_json 就被丢掉了，没人读。
    """
    found = (verify_result or {}).get("found") or {}
    if not found:
        return None
    return record_article_platform_post(
        article_id, platform,
        item_id=found.get("id"),
        url=url or found.get("url"),
        title=found.get("title"),
        platform_status=str(found.get("status_desc") or found.get("status") or "") or None,
        status_code=found.get("status"),
        is_draft=1 if found.get("is_draft") else 0,
        raw=found,
    )


# ── 平台侧列表 / 删除适配器 ──────────────────────────────────────────────────
TOUTIAO_LIST_EXPR = r"""
(async () => {
  const u = '/mp/agw/article/list?status=all&from_time=0&start_time=0&search='
    + '&page=1&size=__SIZE__&feature=0&order_by=create_time&aid=1231';
  const r = await fetch(u, {credentials: 'include', headers: {'Accept': 'application/json'}});
  const j = await r.json();
  const list = (j && j.data && j.data.content) || [];
  return list.map(it => ({
    id: String(it.item_id || it.article_id || it.id || ''),
    title: it.title || '',
    status: it.status_desc || String(it.status || ''),
    status_code: it.status,
    is_draft: !!it.is_draft,
    url: it.article_url || '',
    create_time: it.create_time,
  }));
})()
"""

BAIJIAHAO_LIST_EXPR = r"""
(async () => {
  const u = 'https://baijiahao.baidu.com/pcui/article/lists?currentPage=1&pageSize=__SIZE__'
    + '&search=&type=&collection=&startDate=&endDate=';
  const r = await fetch(u, {credentials: 'include', headers: {'Accept': 'application/json'}});
  const j = await r.json();
  const list = ((j || {}).data || {}).list || [];
  return list.map(it => ({
    id: String(it.id || ''),
    title: it.title || '',
    status: String(it.status || ''),
    status_code: it.status,
    is_draft: /草稿/.test(String(it.status || '')),
    url: it.url || it.detail_url || '',
    create_time: it.publish_at || it.created_at,
  }));
})()
"""

WEIXIN_LIST_EXPR = r"""
(async () => {
  const token = (location.href.match(/token=(\d+)/) || [])[1] || '';
  if (!token) return {error: '页面上取不到 token，需要先打开公众号后台'};
  const u = '/cgi-bin/appmsgpublish?sub=list&begin=0&count=__SIZE__&token=' + token + '&lang=zh_CN&f=json';
  const r = await fetch(u, {credentials: 'include'});
  const j = await r.json();
  const raw = j && j.publish_page ? JSON.parse(j.publish_page) : null;
  const out = [];
  ((raw && raw.publish_list) || []).forEach(row => {
    let info = {};
    try { info = JSON.parse(row.publish_info || '{}'); } catch (e) {}
    (info.appmsgex || []).forEach(art => out.push({
      id: String(art.appmsgid || info.appmsg_id || ''),
      title: art.title || '',
      status: (info.sent_status && info.sent_status.progress === 100) ? '已群发' : '已发表',
      status_code: info.msg_status,
      is_draft: false,
      url: art.link || '',
      create_time: art.update_time,
    }));
  });
  return out;
})()
"""

TOUTIAO_DELETE_EXPR = r"""
(async () => {
  const resp = await fetch('/mp/agw/article/delete?aid=1231', {
    method: 'POST', credentials: 'include',
    headers: {'Content-Type': 'application/x-www-form-urlencoded'},
    body: 'item_id=' + __ID__,
  });
  const text = (await resp.text()).slice(0, 200);
  let ok = false;
  try { const j = JSON.parse(text); ok = (j.code === 0 || j.message === 'success'); } catch (e) {}
  return {ok, resp: text};
})()
"""

# 每个平台一套适配器。delete 为 None 表示删除接口还没接进来——
# 宁可让接口明确回「该平台的平台侧删除还没接入」，也不要拿标题去猜着删。
PLATFORM_POST_ADAPTERS = {
    "toutiao": {"host": "mp.toutiao.com", "list": TOUTIAO_LIST_EXPR, "delete": TOUTIAO_DELETE_EXPR},
    "toutiao_micro": {"host": "mp.toutiao.com", "list": None, "delete": None},
    "baijiahao": {"host": "baijiahao.baidu.com", "list": BAIJIAHAO_LIST_EXPR, "delete": None},
    "weixin": {"host": "mp.weixin.qq.com", "list": WEIXIN_LIST_EXPR, "delete": None},
}


def _platform_page_eval(host, expression, timeout=40, platform=None):
    """在该平台已登录的标签页里执行一段 JS（带 cookie 的同源 fetch）。

    说明:
        专用 Chrome 经常是关着的（发布流程成功后会关掉自己那个标签页，关到最后一个就整个退出）。
        所以拿不到标签页时先按平台开一个创作者中心页再重试一次，别直接把错误抛给界面。
    """
    def _run():
        page = get_target_chrome_page(host)
        result = send_chrome_command(page["webSocketDebuggerUrl"], "Runtime.evaluate", {
            "expression": expression, "returnByValue": True, "awaitPromise": True,
        }, timeout=timeout)
        detail = result.get("result", {})
        if detail.get("exceptionDetails"):
            raise RuntimeError("平台页执行失败: "
                               + json.dumps(detail["exceptionDetails"], ensure_ascii=False)[:200])
        return detail.get("result", {}).get("value")

    try:
        return _run()
    except RuntimeError:
        url = (PLATFORM_CREATOR_URLS.get(platform or "")
               or PLATFORM_LOGIN_URLS.get(platform or "")
               or ("https://%s/" % host))
        app_log("info", "article_platform.open_page", platform=platform, url=url)
        open_in_chrome(url)
        for _ in range(20):
            time.sleep(1.5)
            try:
                return _run()
            except RuntimeError:
                continue
        raise


def fetch_platform_post_list(platform, size=50):
    """拉某个平台最近的作品列表（统一成 id/title/status/is_draft/url）。"""
    adapter = PLATFORM_POST_ADAPTERS.get(platform) or {}
    expr = adapter.get("list")
    if not expr:
        return {"ok": False, "reason": "该平台的作品列表接口还没接入", "platform": platform}
    try:
        rows = _platform_page_eval(adapter["host"], expr.replace("__SIZE__", str(int(size))),
                                   platform=platform)
    except RuntimeError as exc:
        return {"ok": False, "reason": str(exc), "platform": platform}
    if isinstance(rows, dict) and rows.get("error"):
        # 公众号的列表接口要页面 URL 里的 token，只有后台首页才带。
        # 落在别的页（比如编辑器）上就取不到，这里开一次首页再试。
        try:
            open_in_chrome(PLATFORM_CREATOR_URLS.get(platform) or "https://%s/" % adapter["host"])
        except Exception:
            pass
        for _ in range(15):
            time.sleep(1.5)
            try:
                rows = _platform_page_eval(adapter["host"], expr.replace("__SIZE__", str(int(size))),
                                           platform=platform)
            except RuntimeError:
                continue
            if not (isinstance(rows, dict) and rows.get("error")):
                break
    if isinstance(rows, dict) and rows.get("error"):
        return {"ok": False, "reason": rows["error"], "platform": platform}
    return {"ok": True, "platform": platform, "items": rows or []}


def sync_platform_posts(platforms=None, size=50):
    """把各平台作品列表同步到 article_platform_posts，并按标题给存量文章补对应关系。

    说明:
        匹配优先级：已存 item_id 精确对上 > 标题完全相等（去空白）。
        不做模糊匹配——宁可漏关联，也不能把 A 文章的 item_id 记到 B 文章上，
        那会导致后面平台侧删除删错东西。
    """
    platforms = [p for p in (platforms or PLATFORM_POST_ADAPTERS.keys())
                 if p in PLATFORM_POST_ADAPTERS]
    stats = {"platforms": [], "updated": 0, "linked": 0, "missing": 0}
    with get_db() as conn:
        articles = [dict(r) for r in conn.execute(
            "SELECT id, title FROM articles ORDER BY id DESC LIMIT 500").fetchall()]
        known = [dict(r) for r in conn.execute(
            "SELECT id, article_id, platform, item_id FROM article_platform_posts").fetchall()]
    by_title = {}
    for art in articles:
        by_title.setdefault(_norm_title(art["title"]), art["id"])
    known_ids = {(k["platform"], str(k["item_id"] or "")): k for k in known if k["item_id"]}

    for platform in platforms:
        result = fetch_platform_post_list(platform, size=size)
        entry = {"platform": platform, "label": PLATFORM_POST_LABELS.get(platform, platform),
                 "ok": result.get("ok"), "reason": result.get("reason"),
                 "items": len(result.get("items") or []), "updated": 0, "linked": 0}
        for item in result.get("items") or []:
            item_id = str(item.get("id") or "")
            article_id = None
            hit = known_ids.get((platform, item_id)) if item_id else None
            if hit:
                article_id = hit["article_id"]
            else:
                article_id = by_title.get(_norm_title(item.get("title")))
                if article_id:
                    entry["linked"] += 1
                    stats["linked"] += 1
            if not article_id:
                continue
            record_article_platform_post(
                article_id, platform, item_id=item_id or None, url=item.get("url") or None,
                title=item.get("title"), platform_status=item.get("status") or None,
                status_code=item.get("status_code"),
                is_draft=1 if item.get("is_draft") else 0, raw=item)
            entry["updated"] += 1
            stats["updated"] += 1
        stats["platforms"].append(entry)

    app_log("info", "article_platform.sync_done", stats=stats)
    return stats


def delete_platform_post(article_id, platform):
    """在平台侧删除这篇文章对应的作品。只认 item_id，查不到就明确失败。"""
    adapter = PLATFORM_POST_ADAPTERS.get(platform) or {}
    if not adapter.get("delete"):
        return {"ok": False, "reason": "%s 的平台侧删除还没接入（列表接口有、删除接口未验证）"
                                       % PLATFORM_POST_LABELS.get(platform, platform)}
    with get_db() as conn:
        row = conn.execute(
            "SELECT * FROM article_platform_posts"
            " WHERE article_id=? AND platform=? AND item_id IS NOT NULL AND item_id!=''"
            " ORDER BY id DESC LIMIT 1", (article_id, platform)).fetchone()
    if not row:
        return {"ok": False, "reason": "本地没有记到这篇在该平台的 item_id，先点「同步平台状态」把对应关系补上"}
    try:
        result = _platform_page_eval(adapter["host"],
                                     adapter["delete"].replace("__ID__", json.dumps(str(row["item_id"]))),
                                     platform=platform)
    except RuntimeError as exc:
        return {"ok": False, "reason": str(exc), "item_id": row["item_id"]}
    if not (result or {}).get("ok"):
        return {"ok": False, "reason": "平台返回未成功: " + json.dumps(result, ensure_ascii=False)[:200],
                "item_id": row["item_id"]}
    now = _app_now()
    with get_db() as conn:
        conn.execute("UPDATE article_platform_posts SET deleted_at=?, platform_status='已在平台删除',"
                     " updated_at=? WHERE id=?", (now, now, row["id"]))
        conn.commit()
    app_log("info", "article_platform.deleted", article_id=article_id, platform=platform,
            item_id=row["item_id"])
    return {"ok": True, "platform": platform, "item_id": row["item_id"], "resp": result}


def backfill_platform_posts_from_queue():
    """从历史 hotspot_publish_queue.result_json 里把平台 item_id 回捞出来。

    说明:
        verify_* 早就把平台 id 塞进 result_json 了，只是从来没人读。
        这里一次性回填，让存量文章也能用上平台侧删除。
    """
    filled = 0
    with get_db() as conn:
        rows = conn.execute(
            "SELECT id, article_id, target_platform, result_json FROM hotspot_publish_queue"
            " WHERE result_json IS NOT NULL AND article_id IS NOT NULL").fetchall()
    for row in rows:
        try:
            payload = json.loads(row["result_json"] or "{}")
        except Exception:
            continue
        verify = (payload.get("publish_result") or {}).get("verify_result") or payload.get("verify_result")
        if not verify:
            continue
        if record_platform_post_from_verify(row["article_id"], row["target_platform"], verify):
            filled += 1
    app_log("info", "article_platform.backfilled", filled=filled, scanned=len(rows))
    return {"ok": True, "filled": filled, "scanned": len(rows)}


def load_article_platform_posts(article_ids):
    """批量取文章的平台对应关系，给列表页渲染状态列用。"""
    if not article_ids:
        return {}
    marks = ",".join("?" for _ in article_ids)
    with get_db() as conn:
        rows = conn.execute(
            "SELECT * FROM article_platform_posts WHERE article_id IN (%s)"
            " ORDER BY article_id, platform, id DESC" % marks, tuple(article_ids)).fetchall()
    out = {}
    for row in rows:
        item = dict(row)
        item["platform_label"] = PLATFORM_POST_LABELS.get(item["platform"], item["platform"])
        # 存量记录多数只有 item_id，这里按平台规则补出可访问地址（不回写库，读时算）
        item["url"] = platform_post_url(item["platform"], item.get("item_id"), item.get("url"))
        out.setdefault(item["article_id"], []).append(item)
    return out


# ── 路由 ─────────────────────────────────────────────────────────────────────
@app.route("/api/articles/platform-posts", methods=["GET"])
def api_article_platform_posts():
    """一批文章的平台对应关系（前端列表页状态列用）。"""
    ids = [int(x) for x in (request.args.get("ids") or "").split(",") if x.strip().isdigit()]
    return jsonify({"ok": True, "posts": load_article_platform_posts(ids),
                    "labels": PLATFORM_POST_LABELS,
                    "delete_supported": [p for p, a in PLATFORM_POST_ADAPTERS.items() if a.get("delete")]})


@app.route("/api/articles/sync-platform-status", methods=["POST"])
def api_sync_platform_status():
    """拉各平台作品列表，同步平台真实状态；顺手把存量文章按标题对上号。"""
    data = request.get_json(silent=True) or {}
    platforms = data.get("platforms") or None
    if data.get("backfill"):
        backfill_platform_posts_from_queue()
    try:
        stats = sync_platform_posts(platforms=platforms, size=int(data.get("size") or 50))
    except Exception as exc:
        app_log("error", "article_platform.sync_failed", error=str(exc))
        return jsonify({"ok": False, "detail": str(exc)}), 500
    return jsonify({"ok": True, "stats": stats})


@app.route("/api/articles/<int:article_id>/platform-delete", methods=["POST"])
def api_article_platform_delete(article_id):
    """在平台侧删除这篇文章的作品（本地记录保留，只标 deleted_at）。"""
    data = request.get_json(silent=True) or {}
    platform = str(data.get("platform") or "").strip()
    if platform not in PLATFORM_POST_ADAPTERS:
        return jsonify({"ok": False, "detail": "不支持的平台: %s" % platform}), 400
    result = delete_platform_post(article_id, platform)
    return jsonify(result), (200 if result.get("ok") else 400)
