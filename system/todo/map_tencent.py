# -*- coding: utf-8 -*-
"""旅游 tab · 腾讯位置服务调用层（静态图 + 地点名转坐标）

为什么单独一层：这些接口都是**按日计费/限量**的，直接在前端拼 URL 会出现
「打开一次卡片打十几次请求、翻来翻去把额度刷光」的情况。所以统一在服务端做四件事：

1. **额度账本**：每次调用前先查今天用了多少，到上限直接拒绝（不发给腾讯，避免 403 刷屏）。
2. **调用记录**：每次真实发出的请求追加一行 JSONL（时间/接口/查询词/HTTP 码/耗时/是否命中缓存）。
   供事后核对「今天到底打了哪几次、为什么打」。
3. **本地缓存**：
   - 地点名 → 坐标：落 `map_geo` 表（命中就不再发请求，查不到也缓存成 miss，避免反复试错）
   - 静态图：按「参数指纹」存 PNG（同一天同尺寸永远只花 1 次额度）
4. **并发/节奏**：同接口最小间隔 1/qps 秒（官方并发 5，本地取更保守的串行节奏）。
   单进程 Flask(threaded) 下用锁 + 时间戳即可，不需要复杂信号量。

额度（腾讯位置服务「配额说明」页，个人开发者，2026-11 核对）：
    /ws/staticmap/v2         6000 PV/日，并发 5
    /ws/geocoder/v1          6000 PV/日，并发 5（address 解析 / location 逆解析 各算一条）
    /ws/place/v1/suggestion  6000 PV/日，并发 5
    /ws/place/v1/search       200 PV/日，并发 5   ← 只有 200，**禁止**用于批量解析
    /ws/direction/v1/*       6000 PV/日，并发 5
企业开发者额度高得多（静态图 300 万/日），换身份只需改 cfg 里的 limits。
"""
import os
import json
import time
import hashlib
import threading
import urllib.parse
import urllib.request
import urllib.error
import datetime

BASE_DIR = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
CFG_PATH = os.path.join(BASE_DIR, "data", "setting", "map.json")
QUOTA_PATH = os.path.join(BASE_DIR, "data", "todo", "map_quota.json")
LOG_PATH = os.path.join(BASE_DIR, "data", "todo", "map_calls.jsonl")
IMG_DIR = os.path.join(BASE_DIR, "data", "todo", "mapimg")
DB_PATH = os.path.join(BASE_DIR, "data", "todo", "todo.db")

API = "https://apis.map.qq.com/ws"

# 腾讯 status：120=该 key 每秒请求量到上限，121=该 key 每日调用量到上限。
# 这两个是「额度问题」，跟「key 不对/没权限」不是一回事：换接口还能跑，第二天自动恢复。
QUOTA_CODES = ("api120", "api121")
# 348 = 参数错误。geocoder 对「庙街」这种过短的地名就回 348（换成完整地址就正常），
# 所以它是「这个写法解不出来」，既不是 key 的问题，也不该阻断整条链。
PARAM_CODES = ("api348",)


def _is_quota(msg):
    m = str(msg or "")
    return m.startswith(QUOTA_CODES) or "调用量已达到上限" in m


def _is_param(msg):
    return str(msg or "").startswith(PARAM_CODES)

# 官方配额（个人开发者）。daily 是硬上限，到线即拒；qps 用于本地放慢节奏。
LIMITS = {
    "staticmap":  {"pv": 6000, "qps": 5, "label": "静态图"},
    "suggestion": {"pv": 6000, "qps": 5, "label": "地点候选"},
    "geocoder":   {"pv": 6000, "qps": 5, "label": "地址解析"},
    "place":      {"pv": 200,  "qps": 5, "label": "地点搜索(禁用)"},
    "direction":  {"pv": 6000, "qps": 5, "label": "路线规划"},
}

DEFAULT_CFG = {
    "provider": "tencent",
    "key": "",
    "enabled": True,
    "scale": 2,                       # 2 = 高清（返回像素 = size × 2）
    "size": {"w": 244, "h": 252},     # 右栏卡片里显示的地图尺寸（CSS 像素）
    "zoom_single": 15,                # 只有一个点时的缩放
    "pad_ratio": 0.12,                # bounds 外扩比例，免得标注贴边
    "daily_cap": {},                  # 覆盖 LIMITS 里某个接口的日上限，如 {"staticmap": 200}
    "log_keep": 500,                  # 账本里保留的最近记录条数（JSONL 全量保留）
}

_LOCK = threading.Lock()
_LAST = {}          # ep -> 上次调用时间戳（节奏控制）
_STATE = None       # {"date": "2026-11-02", "used": {ep: n}}


# ---------------------------------------------------------------- 配置
def load_cfg():
    cfg = dict(DEFAULT_CFG)
    try:
        with open(CFG_PATH, "r", encoding="utf-8") as f:
            raw = json.load(f) or {}
        for k, v in raw.items():
            if k == "size" and isinstance(v, dict):
                cfg["size"] = {"w": int(v.get("w") or cfg["size"]["w"]),
                               "h": int(v.get("h") or cfg["size"]["h"])}
            elif k == "daily_cap" and isinstance(v, dict):
                cfg["daily_cap"] = {str(a): int(b) for a, b in v.items()}
            else:
                cfg[k] = v
    except FileNotFoundError:
        pass
    except Exception:
        pass                        # 配置坏了就当默认，不要让整个 app 挂
    return cfg


def save_cfg(patch):
    """只改传入的键，其余保留（前端/命令行改 key 用）。"""
    try:
        with open(CFG_PATH, "r", encoding="utf-8") as f:
            cur = json.load(f) or {}
    except Exception:
        cur = {}
    cur.update(patch or {})
    os.makedirs(os.path.dirname(CFG_PATH), exist_ok=True)
    with open(CFG_PATH, "w", encoding="utf-8") as f:
        json.dump(cur, f, ensure_ascii=False, indent=2)
    return cur


def key_ready():
    return bool(str(load_cfg().get("key") or "").strip())


def _key():
    return str(load_cfg().get("key") or "").strip()


def limit_of(ep):
    cfg = load_cfg()
    cap = (cfg.get("daily_cap") or {}).get(ep)
    base = LIMITS.get(ep, {}).get("pv", 0)
    return int(cap) if cap else base


# ---------------------------------------------------------------- 账本
def _today():
    return datetime.date.today().isoformat()


def _load_state():
    global _STATE
    if _STATE and _STATE.get("date") == _today():
        return _STATE
    try:
        with open(QUOTA_PATH, "r", encoding="utf-8") as f:
            st = json.load(f) or {}
    except Exception:
        st = {}
    if st.get("date") != _today():
        # 跨天：用量清零，但保留一份「昨天」快照便于核对
        prev = {"date": st.get("date"), "used": st.get("used") or {}}
        st = {"date": _today(), "used": {}, "prev": prev}
    st.setdefault("used", {})
    _STATE = st
    return st


def _save_state(st):
    os.makedirs(os.path.dirname(QUOTA_PATH), exist_ok=True)
    try:
        with open(QUOTA_PATH, "w", encoding="utf-8") as f:
            json.dump(st, f, ensure_ascii=False, indent=2)
    except Exception:
        pass


def usage():
    """给前端看的额度快照。"""
    with _LOCK:
        st = _load_state()
        used = dict(st.get("used") or {})
    out = {}
    for ep, meta in LIMITS.items():
        out[ep] = {"label": meta["label"], "used": int(used.get(ep, 0)),
                   "limit": limit_of(ep), "cooling": _cooling(ep)}
    return {"date": _today(), "items": out,
            "prev": (st.get("prev") or {}) if st else {},
            "breaker": dict(_COOLDOWN)}


# ------------------------------------------------ 熔断（腾讯侧额度到顶时别再撞）
_COOLDOWN = {}          # ep -> 解禁时间戳
COOL_SEC = 600


def _cooling(ep):
    return _COOLDOWN.get(ep, 0) > time.time()


def _trip_breaker(ep, msg):
    """腾讯回 121/120：记下冷却时间和原因，冷却期内直接返回这句话，不再发请求。"""
    with _LOCK:
        _COOLDOWN[ep] = time.time() + COOL_SEC
        _COOLDOWN["#" + ep] = msg
    return _COOLDOWN.get("#" + ep, msg)


def _blocked_msg(ep):
    return _COOLDOWN.get("#" + ep) or "腾讯接口额度已到上限，稍后再试"


def _reserve(ep):
    """占一次额度。返回 (ok, reason)。到上限不发文，直接拒。"""
    with _LOCK:
        st = _load_state()
        used = st.setdefault("used", {})
        cap = limit_of(ep)
        n = int(used.get(ep, 0))
        if cap and n >= cap:
            return False, "今日额度已用完（%s %d/%d）" % (LIMITS.get(ep, {}).get("label", ep), n, cap)
        used[ep] = n + 1
        _save_state(st)
        return True, ""


def _pace(ep):
    """同接口最小间隔 1/qps，避免瞬间并发触发限流。"""
    qps = max(1, int(LIMITS.get(ep, {}).get("qps") or 5))
    gap = 1.0 / qps
    with _LOCK:
        last = _LAST.get(ep, 0)
        now = time.time()
        wait = gap - (now - last)
        if wait > 0:
            _LAST[ep] = last + gap
        else:
            _LAST[ep] = now
            wait = 0
    if wait > 0:
        time.sleep(min(wait, 1.0))


def _log(ep, query, status, ms, cached=False, note=""):
    """调用记录：一行一条 JSONL，永不覆盖，方便事后对额度。"""
    row = {"t": datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
           "ep": ep, "q": (query or "")[:120], "st": status,
           "ms": int(ms), "cached": bool(cached), "note": (note or "")[:200]}
    try:
        os.makedirs(os.path.dirname(LOG_PATH), exist_ok=True)
        with open(LOG_PATH, "a", encoding="utf-8") as f:
            f.write(json.dumps(row, ensure_ascii=False) + "\n")
    except Exception:
        pass


def recent_log(n=40):
    """最近 n 条调用记录（新的在前）。"""
    try:
        with open(LOG_PATH, "r", encoding="utf-8") as f:
            lines = f.readlines()[-n:]
    except Exception:
        return []
    out = []
    for ln in reversed(lines):
        try:
            out.append(json.loads(ln))
        except Exception:
            continue
    return out


# ---------------------------------------------------------------- HTTP
_OPENER = urllib.request.build_opener(urllib.request.ProxyHandler({}))


def _get(url, timeout=8, binary=False):
    t0 = time.time()
    req = urllib.request.Request(url, headers={"User-Agent": "gongzuotai-todo/1.0"})
    try:
        with _OPENER.open(req, timeout=timeout) as r:
            body = r.read()
            return (body if binary else body.decode("utf-8", "replace")), None, int((time.time() - t0) * 1000)
    except urllib.error.HTTPError as e:
        return None, "HTTP %s" % e.code, int((time.time() - t0) * 1000)
    except Exception as e:
        return None, "%s" % type(e).__name__, int((time.time() - t0) * 1000)


# ---------------------------------------------------------------- 地点名 → 坐标
def init_geo_table(conn):
    conn.execute("""
        CREATE TABLE IF NOT EXISTS map_geo (
            id   INTEGER PRIMARY KEY AUTOINCREMENT,
            qkey TEXT UNIQUE NOT NULL,   -- 「城市|名称」归一化
            name TEXT NOT NULL DEFAULT '',
            city TEXT NOT NULL DEFAULT '',
            lat  REAL,
            lng  REAL,
            addr TEXT NOT NULL DEFAULT '',
            src  TEXT NOT NULL DEFAULT '',   -- suggestion / geocoder / manual
            ok   INTEGER NOT NULL DEFAULT 0, -- 0 = 解析过但没结果（也缓存，避免反复烧额度）
            at   TEXT DEFAULT (datetime('now','localtime'))
        )
    """)


def _qkey(city, name):
    return (str(city or "").strip() + "|" + str(name or "").strip()).lower()


def geo_lookup(conn, city, name):
    """查缓存。「解析不到」也缓存，但只认最近 30 天——
    负缓存不该是永久的：key 一度失效、城市填错这类黑历史，过一阵要允许重试。"""
    row = conn.execute(
        "SELECT * FROM map_geo WHERE qkey=? "
        "AND (ok=1 OR at > datetime('now','localtime','-30 days'))",
        (_qkey(city, name),)).fetchone()
    if not row:
        return None
    if not row["ok"]:
        return {"ok": False, "src": "cache-miss", "name": name, "city": city}
    return {"ok": True, "lat": row["lat"], "lng": row["lng"], "addr": row["addr"],
            "src": "cache", "name": name, "city": city}


def _geo_save(conn, city, name, ok, lat=None, lng=None, addr="", src=""):
    conn.execute(
        "INSERT INTO map_geo(qkey,name,city,lat,lng,addr,src,ok) VALUES(?,?,?,?,?,?,?,?) "
        "ON CONFLICT(qkey) DO UPDATE SET lat=excluded.lat, lng=excluded.lng, "
        "addr=excluded.addr, src=excluded.src, ok=excluded.ok, at=datetime('now','localtime')",
        (_qkey(city, name), str(name)[:80], str(city)[:40], lat, lng, str(addr)[:200], src, 1 if ok else 0))
    conn.commit()


def geocode(conn, city, name):
    """地点名 → GCJ-02 坐标。先 suggestion（POI 语义准），不行再 geocoder（地址语义）。

    三条原则：
    1. 结果（包括「解析不到」）都写库，同一地名一辈子只花一次额度；
    2. 「额度到顶 / key 没权限」和「这个地名查不到」严格区分——前者绝不能写进 miss 缓存，
       否则额度恢复后也永远不再试（这个坑踩过：假 key 把三个地名锁死了）；
    3. 额度到顶后熔断一段时间，免得每开一次卡片就撞一次腾讯。
    """
    cached = geo_lookup(conn, city, name)
    if cached is not None:
        return cached
    if not key_ready():
        return {"ok": False, "src": "no-key", "name": name, "city": city}

    lat = lng = None
    addr = ""
    api_err = ""        # 配置类（key 不对 / 没开通）→ 整条链停
    quota_err = ""      # 额度类（120/121）→ 换接口试，试不出来就回腾讯原文

    def _suggest(with_region):
        """打一次候选搜索，返回 (lat, lng, addr, api_err, quota_err)。"""
        okq, whyq = _reserve("suggestion")
        if not okq:
            return None, None, "", "", whyq
        _pace("suggestion")
        q = {"keyword": name, "page_size": 1, "page_index": 1, "key": _key()}
        if with_region and city:
            q.update({"region": city, "region_fix": 1})
        body, err, ms = _get(API + "/place/v1/suggestion/?" + urllib.parse.urlencode(q))
        la = ln = None
        ad = aerr = ""
        if body:
            try:
                d = json.loads(body)
                st = d.get("status")
                if st == 0 and d.get("data"):
                    p = d["data"][0]
                    loc = p.get("location") or {}
                    la, ln = loc.get("lat"), loc.get("lng")
                    ad = (p.get("address") or "") or (p.get("title") or "")
                elif st:
                    aerr = "api%d %s" % (st, str(d.get("message") or "")[:80])
            except Exception as e:
                err = "parse:" + type(e).__name__
        _log("suggestion", "%s|%s%s" % (city, name, "" if with_region and city else "（去城市）"),
             err or aerr or ("ok" if la else "empty"), ms, note=(ad or aerr)[:80])
        if aerr and _is_quota(aerr):
            _trip_breaker("suggestion", aerr)
        return la, ln, ad, aerr, ""

    # ---- 1) 候选搜索：关键词 + 城市取第一条
    if _cooling("suggestion"):
        quota_err = _blocked_msg("suggestion")
    else:
        lat, lng, addr, e1, qe1 = _suggest(True)
        if qe1:
            quota_err = qe1
        elif e1 and _is_quota(e1):
            quota_err = e1
        elif e1:
            api_err = e1
        elif lat is None and city:
            # 带了城市反而搜不到（典型：香港行程里的出发地「深圳北站」被 region_fix 筛掉）
            lat, lng, addr, e2, qe2 = _suggest(False)
            if qe2:
                quota_err = qe2
            elif e2 and _is_quota(e2):
                quota_err = e2
            elif e2:
                api_err = e2

    if api_err:
        return {"ok": False, "src": "api", "msg": api_err, "name": name, "city": city}

    # ---- 2) 地址解析兜底（纯地址型地名，如「花园道 33 号」）
    if lat is None and not _cooling("geocoder"):
        okg, whyg = _reserve("geocoder")
        if not okg:
            quota_err = quota_err or whyg
        else:
            for tail in ([""] + ([city] if city else [])):
                _pace("geocoder")
                qs2 = urllib.parse.urlencode({"address": tail + name,
                                              "region": city or "", "key": _key()})
                body2, err2, ms2 = _get(API + "/geocoder/v1/?" + qs2)
                api2 = ""
                if body2:
                    try:
                        d2 = json.loads(body2)
                        r2 = d2.get("result") or {}
                        loc2 = r2.get("location") or {}
                        if d2.get("status") == 0 and loc2.get("lat"):
                            lat, lng = loc2["lat"], loc2["lng"]
                            addr = r2.get("title") or r2.get("address") or ""
                        elif d2.get("status"):
                            api2 = "api%d %s" % (d2.get("status"),
                                                 str(d2.get("message") or "")[:80])
                    except Exception as e:
                        err2 = "parse:" + type(e).__name__
                _log("geocoder", tail + name,
                     err2 or api2 or ("ok" if lat else "empty"), ms2, note=(addr or api2)[:80])
                if lat is not None:
                    break
                if api2 and _is_quota(api2):
                    quota_err = api2
                    _trip_breaker("geocoder", api2)
                    break
                if api2 and _is_param(api2):
                    continue          # 这个写法不像地址（如「庙街」），换带城市的那种再试
                if api2:
                    api_err = api2
                    break
    elif lat is None and _cooling("geocoder"):
        quota_err = quota_err or _blocked_msg("geocoder")

    if api_err:
        return {"ok": False, "src": "api", "msg": api_err, "name": name, "city": city}

    if lat is None:
        if quota_err:
            return {"ok": False, "src": "quota", "msg": quota_err, "name": name, "city": city}
        _geo_save(conn, city, name, False, src="miss")
        return {"ok": False, "src": "miss", "name": name, "city": city}
    _geo_save(conn, city, name, True, lat, lng, addr, src="auto")
    return {"ok": True, "lat": lat, "lng": lng, "addr": addr, "src": "live",
            "name": name, "city": city}


# ---------------------------------------------------------------- 静态图
def _fmt(v):
    return ("%.6f" % float(v)).rstrip("0").rstrip(".")


def _bounds(points, pad_ratio):
    lats = [p["lat"] for p in points]
    lngs = [p["lng"] for p in points]
    w, e = min(lngs), max(lngs)
    s, n = min(lats), max(lats)
    dy = max((n - s) * pad_ratio, 0.004)      # 单点或同点时给个最小视野
    dx = max((e - w) * pad_ratio, 0.004)
    return (max(3.6, s - dy), max(73.6, w - dx), min(53.0, n + dy), min(135.0, e + dx))


MARK_COLORS = ("blue", "orange", "green", "purple", "red", "yellow", "gray")

# 条目类型 → 标注颜色。⚠️ markers 的 color 只认官方那 10 个颜色名
# （black/brown/green/purple/yellow/blue/gray/orange/red/white），写 0xRRGGBB 不生效；
# 十六进制只有 path / labels 支持，所以这里跟 path 的 0x0D9488 不是一套。
KIND_COLOR = {
    "sight": "green", "food": "orange", "trans": "blue",
    "hotel": "purple", "shop": "red", "act": "yellow",
    "other": "gray",
}


def build_static_url(points, size, scale, zoom_single, pad_ratio, key, numbered=True):
    """拼静态图 URL。points = [{lat,lng,label,color}]，按顺序（也就是行程顺序）。"""
    w = max(50, min(1680, int(size["w"])))
    h = max(50, min(1200, int(size["h"])))
    parts = ["size=%d*%d" % (w, h), "maptype=roadmap", "format=png"]
    if int(scale) == 2:
        parts.append("scale=2")
    if len(points) >= 2:
        s, ww, n, e = _bounds(points, pad_ratio)
        parts.append("bounds=%s,%s;%s,%s" % (_fmt(s), _fmt(ww), _fmt(n), _fmt(e)))
    else:
        parts.append("center=%s,%s" % (_fmt(points[0]["lat"]), _fmt(points[0]["lng"])))
        parts.append("zoom=%d" % max(4, min(18, int(zoom_single))))

    # 标注：总共最多 50 个；label 只支持 [0-9] / [A-Z] / 单个中文，第 10 个起改用字母
    # 点多了就缩小图标——全程视图里十几个点挤在一平方公里内，mid 会糊成一团
    def lab(i):
        return str(i + 1) if i < 9 else chr(ord("A") + (i - 9) % 26)
    n = len(points)
    msize = "mid" if n <= 6 else ("small" if n <= 10 else "tiny")
    for i, p in enumerate(points[:50]):
        c = p.get("color") or MARK_COLORS[i % len(MARK_COLORS)]
        # 每个点单独一组样式，颜色/编号才能跟着条目走（样式是整组共用的，不能一批混色）
        style = ["size:" + msize, "color:" + c] + (["label:" + lab(i)] if numbered else [])
        parts.append("markers=" + urllib.parse.quote("|".join(style + ["%s,%s" % (_fmt(p["lat"]), _fmt(p["lng"]))]), safe=""))

    if len(points) >= 2:
        # path 支持 24/32 位十六进制；这里用 24 位（不带 alpha）＝完全不透明
        line = ["color:0x0D9488", "weight:3"]
        pts = "|".join("%s,%s" % (_fmt(p["lat"]), _fmt(p["lng"])) for p in points[:800])
        parts.append("path=" + urllib.parse.quote("|".join(line + [pts]), safe=""))
    parts.append("key=" + urllib.parse.quote(key, safe=""))
    return API + "/staticmap/v2/?" + "&".join(parts)


def _img_name(sig):
    return hashlib.sha1(sig.encode("utf-8")).hexdigest()[:20] + ".png"


def render_day_map(points, size=None, scale=None, force=False):
    """出图（带磁盘缓存）。返回 {ok, img, cached, size, msg}。"""
    cfg = load_cfg()
    if not points:
        return {"ok": False, "msg": "这天没有带地点的条目"}
    if not key_ready():
        return {"ok": False, "msg": "未配置腾讯位置服务 key", "need_key": True}

    size = size or cfg["size"]
    scale = int(scale or cfg.get("scale") or 2)
    sig = "|".join(["%s,%s" % (_fmt(p["lat"]), _fmt(p["lng"])) for p in points])
    sig += "|%dx%d|s%d|z%d|p%s|m%s" % (size["w"], size["h"], scale,
                                       int(cfg.get("zoom_single") or 15),
                                       cfg.get("pad_ratio"), cfg.get("provider"))
    name = _img_name(sig)
    path = os.path.join(IMG_DIR, name)
    if os.path.exists(path) and not force:
        return {"ok": True, "img": name, "cached": True, "size": size}

    ok, why = _reserve("staticmap")
    if not ok:
        return {"ok": False, "msg": why}
    if _cooling("staticmap"):
        return {"ok": False, "msg": _blocked_msg("staticmap"), "need_quota": True}
    _pace("staticmap")
    url = build_static_url(points, size, scale, cfg.get("zoom_single") or 15,
                           cfg.get("pad_ratio") or 0.12, _key())
    body, err, ms = _get(url, timeout=10, binary=True)
    good = bool(body) and body[:8] == b"\x89PNG\r\n\x1a\n"
    _log("staticmap", "%d 点 %dx%d" % (len(points), size["w"], size["h"]),
         err or ("ok" if good else "not-png"), ms, note=name)
    if not good:
        # 返回错误时腾讯会给 JSON（status/msg），尽量把原因带回去
        detail, code = "", 0
        if body and body[:1] == b"{":
            try:
                d = json.loads(body.decode("utf-8", "replace"))
                code = int(d.get("status") or 0)
                detail = (d.get("message") or d.get("msg") or "")[:120]
            except Exception:
                pass
        if code in (120, 121):
            _trip_breaker("staticmap", "api%d %s" % (code, detail))
            return {"ok": False, "need_quota": True,
                    "msg": "今日额度已用完 · 今晚 0 点自动恢复",
                    "detail": "api%d %s" % (code, detail)}
        return {"ok": False, "msg": ("出图失败：" + (err or detail or "响应不是图片"))}
    os.makedirs(IMG_DIR, exist_ok=True)
    with open(path, "wb") as f:
        f.write(body)
    return {"ok": True, "img": name, "cached": False, "size": size}
