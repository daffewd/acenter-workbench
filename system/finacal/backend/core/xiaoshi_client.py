# -*- coding: utf-8 -*-
"""小石量化专家 API 客户端（只读金融数据源，2026-09-03 接入）。

接入契约（依据 Skill 2026-08-30.5，缓存于 backend/data/xiaoshi_skill/）：
- Manifest 每任务读一次（Cache-Control: no-store），进程内缓存；版本/哈希变化才下载正文
- 429 / bulk_download_required 是保护契约：抛 XiaoshiRateLimited 并停止循环，
  绝不换代码/换标的绕过限速窗口
- 401/403 抛 XiaoshiAuthError：停用旧 Key，不自动轮换，等待用户处理
- 空结果 / 缺失字段 / 停牌 / 非交易日 / 源失败 ≠ 0；调用方需区分
- Key 只存在于 app_config_local.py（受保护配置，不入版本库），
  永不出现在日志、报告、异常消息、URL 中；错误只报版本、接口、脱敏参数、错误指纹
"""

import hashlib
import json
import os
import threading
import time
import urllib.error
import urllib.parse
import urllib.request

from . import app_config_local

BASE = (getattr(app_config_local, "XIAOSHI_API_BASE", "") or "https://api.shizixi.com").rstrip("/")
_API_KEY = getattr(app_config_local, "XIAOSHI_API_KEY", "")

# Skill 包本地缓存目录（验签后原子替换）
CACHE_DIR = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                         "data", "xiaoshi_skill")
_MANIFEST_CACHE = os.path.join(CACHE_DIR, "manifest_cache.json")


class XiaoshiError(Exception):
    """通用错误（消息已脱敏，不含 Key）。"""

    def __init__(self, msg, status=None, fingerprint=None):
        super().__init__(msg)
        self.status = status
        self.fingerprint = fingerprint or ""


class XiaoshiRateLimited(XiaoshiError):
    """429 / bulk_download_required：保护契约，调用方必须停止循环。"""

    def __init__(self, detail):
        self.error = detail.get("error", "rate_limit_exceeded")
        self.retry_after = detail.get("retry_after_seconds") or detail.get("retry_after")
        self.alternative = detail.get("alternative")
        msg = "rate limited (%s), retry_after=%s" % (self.error, self.retry_after)
        super().__init__(msg, status=429)


class XiaoshiAuthError(XiaoshiError):
    """401/403：Key 失效或停用。""" 

    def __init__(self, status):
        super().__init__("auth failed (HTTP %s): key 可能已失效，请检查后更换" % status, status=status)


_lock = threading.Lock()
_manifest = None       # 本进程内缓存（每任务一次）
_last_poll = 0.0


def _headers(no_store=False):
    h = {
        "Authorization": "Bearer " + _API_KEY,
        "User-Agent": "finacal/1.0",
        "Accept": "application/json",
    }
    if no_store:
        h["Cache-Control"] = "no-store, no-cache"
    return h


def _request(path, params=None, method="GET", body=None, timeout=30, no_store=False,
             to_r2=False, attempts=3):
    """发起请求。to_r2=True 时不带任何鉴权头（R2 预签名 URL 契约）。

    链路抖动重试：本机到 api.shizixi.com 常出现 SSL EOF（~5s 断流），
    属瞬时网络故障而非契约错误，同一请求短退避重试数次即可通过；
    429/401/403/4xx 一律不重试（保护契约，调用方按错误类型处理）。
    """
    url = BASE + path
    if params:
        url += "?" + urllib.parse.urlencode(params)
    headers = {} if to_r2 else _headers(no_store)
    data = None
    if body is not None:
        data = json.dumps(body).encode("utf-8")
        headers["Content-Type"] = "application/json"
    fp = "sha256:" + hashlib.sha256(url.encode("utf-8")).hexdigest()[:12]
    last_exc = None
    for i in range(max(1, attempts)):
        req = urllib.request.Request(url, headers=headers, data=data, method=method)
        try:
            with urllib.request.urlopen(req, timeout=timeout) as r:
                payload = r.read()
                return json.loads(payload.decode("utf-8", "replace")) if not to_r2 else payload
        except urllib.error.HTTPError as e:
            if e.code == 429:
                try:
                    detail = json.loads(e.read().decode("utf-8", "replace")).get("detail", {})
                except Exception:
                    detail = {}
                raise XiaoshiRateLimited(detail if isinstance(detail, dict) else {})
            if e.code in (401, 403):
                raise XiaoshiAuthError(e.code)
            raise XiaoshiError("HTTP %s on %s" % (e.code, path), status=e.code, fingerprint=fp)
        except Exception as e:
            last_exc = e
            if i < attempts - 1:
                time.sleep(1.0 + 2.0 * i)
    raise XiaoshiError("network error on %s (%s)" % (path, type(last_exc).__name__),
                       fingerprint=fp)


def manifest(force=False, max_age=300):
    """读 Manifest。进程内缓存；force=True 或超过 max_age 秒时真正发起请求
    （契约：每任务一次 no-store 请求，同任务内不重复检查）。"""
    global _manifest, _last_poll
    with _lock:
        if _manifest is not None and not force and (time.time() - _last_poll) < max_age:
            return _manifest
        d = _request("/api/v3/manifest", no_store=True)
        _manifest = d
        _last_poll = time.time()
        try:
            os.makedirs(CACHE_DIR, exist_ok=True)
            with open(_MANIFEST_CACHE, "w", encoding="utf-8") as f:
                json.dump(d, f, ensure_ascii=False, indent=1)
        except Exception:
            pass
        return d


def cached_manifest():
    """上次成功拉取的 Manifest（进程启动后尚未联网时也可用）。"""
    if _manifest is not None:
        return _manifest
    try:
        with open(_MANIFEST_CACHE, "r", encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return None


def sync_skill_files():
    """按 Manifest skill_files 校验本地缓存；哈希变化才下载，原子替换。

    返回 {"version": ..., "updated": [path...], "verified": n}。
    下载/校验失败抛 XiaoshiError，但已验证文件保留（不破坏本地包）。
    """
    man = manifest(force=True)
    version = man.get("skill_version", "?")
    os.makedirs(CACHE_DIR, exist_ok=True)
    updated, verified = [], 0
    tmp_files = []
    try:
        for f in man.get("skill_files", []):
            dest = os.path.join(CACHE_DIR, f["path"].replace("/", "_"))
            want = (f.get("sha256") or "").lower()
            if os.path.exists(dest):
                with open(dest, "rb") as fh:
                    if hashlib.sha256(fh.read()).hexdigest() == want:
                        verified += 1
                        continue  # 未变化，不下载正文
            data = _request_url_bytes(f["url"])
            got = hashlib.sha256(data).hexdigest()
            if want and got != want:
                raise XiaoshiError("skill file hash mismatch: %s" % f["path"])
            tmp = dest + ".tmp"
            with open(tmp, "wb") as fh:
                fh.write(data)
            tmp_files.append((tmp, dest))
            updated.append(f["path"])
            verified += 1
        # 全部下载校验成功后原子替换（失败时旧版本完整保留）
        for tmp, dest in tmp_files:
            os.replace(tmp, dest)
    finally:
        for tmp, _ in tmp_files:
            try:
                if os.path.exists(tmp):
                    os.remove(tmp)
            except Exception:
                pass
    return {"version": version, "updated": updated, "verified": verified}


def _request_url_bytes(url, timeout=60):
    """下载指定 URL（Skill 文件，带鉴权头；不用于 R2）。"""
    req = urllib.request.Request(url, headers=_headers(), )
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return r.read()
    except urllib.error.HTTPError as e:
        raise XiaoshiError("HTTP %s on skill file" % e.code, status=e.code)
    except Exception as e:
        raise XiaoshiError("download failed (%s)" % type(e).__name__)


# ────────────────────────────────────────────
# 常用只读接口封装（薄封装，路径以 references/api.md 为准）
# ────────────────────────────────────────────

def api_key_check():
    """校验 Key 状态。"""
    return _request("/api/v3/auth/api-key/check")


def market_capabilities():
    return _request("/api/v3/market/capabilities")


def quote(symbol, market="CN", instrument="stock"):
    """单标的实时报价（market-quote-v1 契约）。"""
    return _request("/api/v3/market/quote/%s" % urllib.parse.quote(str(symbol)),
                    params={"market": market, "instrument": instrument})


def quotes_batch(requests):
    """批量报价：1-100 个 {symbol, market, instrument}。"""
    if not 1 <= len(requests) <= 100:
        raise XiaoshiError("quotes_batch 需要 1-100 个对象，收到 %d" % len(requests))
    return _request("/api/v3/market/quotes", method="POST", body={"requests": requests})


def kline(code, period="daily", adjust="qfq", limit=3000, since=None, to=None, offset=0):
    """A股/港美股日K（A股研究默认 qfq）。"""
    p = {"period": period, "adjust": adjust, "limit": limit, "offset": offset}
    if since: p["since"] = since
    if to: p["to"] = to
    return _request("/api/v3/data/kline/%s" % urllib.parse.quote(str(code)), params=p)


def intraday_kline(code, market="CN", period="5min", adjust=None, limit=250):
    """分钟K。HK/US 必须 adjust=none；返回的是交易所本地时区。"""
    p = {"market": market, "period": period, "limit": limit}
    if adjust:
        p["adjust"] = adjust
    return _request("/api/v3/stock/kline/%s" % urllib.parse.quote(str(code)), params=p)


def data_stocks(exchange=None, industry=None, offset=0, limit=6000):
    """冻结股票宇宙（回测第一步，一次调用，禁止逐股枚举）。"""
    p = {"offset": offset, "limit": limit}
    if exchange: p["exchange"] = exchange
    if industry: p["industry"] = industry
    return _request("/api/v3/data/stocks", params=p)


def search(q, limit=10):
    return _request("/api/v3/data/search", params={"q": q, "limit": limit})


def history_manifest():
    return _request("/api/v3/history/manifest")


def history_catalog(dataset=None, market=None, since=None, to=None):
    """历史数据集目录（回测前必读：catalog → schema → coverage）。"""
    p = {}
    if dataset: p["dataset"] = dataset
    if market: p["market"] = market
    if since: p["since"] = since
    if to: p["to"] = to
    return _request("/api/v3/history/catalog", params=p)


def quant_data_catalog():
    return _request("/api/v3/quant-data/catalog")


def quant_data(dataset, code=None, since=None, to=None, limit=500):
    """中低频数据（北向/两融/资金流/大宗/股东/解禁/可转债等）。"""
    p = {"limit": limit}
    if code: p["code"] = code
    if since: p["since"] = since
    if to: p["to"] = to
    return _request("/api/v3/quant-data/%s" % urllib.parse.quote(str(dataset)), params=p)


def market_snapshot(market="CN", offset=0, limit=20000):
    """全市场实时快照（全市场任务一次调用，勿逐股轮询）。"""
    return _request("/api/v3/data/market-snapshot",
                    params={"market": market, "offset": offset, "limit": limit})


def news(page_size=20, after_id=None, since=None, until=None, min_importance=None,
         industry=None, tag=None):
    """新闻流（增量消费用 after_id 键集分页，勿用深页码）。"""
    p = {"page_size": page_size}
    if after_id is not None: p["after_id"] = after_id
    if since: p["since"] = since
    if until: p["until"] = until
    if min_importance: p["min_importance"] = min_importance
    if industry: p["industry"] = industry
    if tag: p["tag"] = tag
    return _request("/api/v3/news", params=p)


def news_semantic(q, k=10, stock_code=None, stock_name=None):
    """RAG 语义检索（单股研究必须同时传 stock_code + stock_name）。"""
    p = {"q": q, "k": k}
    if stock_code: p["stock_code"] = stock_code
    if stock_name: p["stock_name"] = stock_name
    return _request("/api/v3/news/semantic", params=p)
