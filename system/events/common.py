# -*- coding: utf-8 -*-
"""events · 抓取公共层（纯标准库，零第三方依赖）。

只做三件事：发请求、把字节解成文本、按 meta 声明的编码兜底。
不写解析规则 —— 那些在 parsers.py，分开是为了 probe 可以单测解析。
"""
from __future__ import annotations

import gzip
import io
import json
import re
import time
import urllib.error
import urllib.request
import zlib

UA = ('Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 '
      '(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36')

# ── A1 铁律：只请求第三方接口，域名白名单 ────────────────────────────────
# 不靠注释自觉，靠代码拦：任何不在白名单里的域名直接抛错，连请求都发不出去。
# 白名单里的都是「给机器看的接口」，官网只作为页面上的核对外链存在。
ALLOW_EXACT = {
    "datacenter-web.eastmoney.com",   # 东方财富数据中心（宏观指标 / 发布日历）
    "search-api-web.eastmoney.com",   # 东方财富全网搜索（官方公布数转载通稿）
    "api.worldbank.org",               # 世界银行公开 API（人口 / 出生率 / 死亡率）
    "localhost", "127.0.0.1", "::1",   # 本机自建 RSSHub
}
ALLOW_SUFFIX = (".rsshub.app", ".rssforever.com")   # RSSHub 公共镜像
# 出现这些就一定是官网 —— 单独再拉一道黑名单，白名单改了也拦得住
DENY_SUBSTR = ("gov.cn", "cctv.com")


class FetchError(Exception):
    def __init__(self, url: str, msg: str, status: int | None = None):
        self.url = url
        self.status = status
        super().__init__(f'{msg} (status={status}) {url}')


def host_of(url: str) -> str:
    return re.sub(r'^https?://([^/:]+).*$', r'\1', url or '').lower()


def host_allowed(host: str) -> bool:
    h = (host or '').lower()
    if not h:
        return False
    if any(bad in h for bad in DENY_SUBSTR):
        return False
    if h in ALLOW_EXACT:
        return True
    if any(h.endswith(s) for s in ALLOW_SUFFIX):
        return True
    if h.startswith("rsshub."):        # 其它公共镜像域名
        return True
    return False


def _guard_url(url: str) -> str:
    """出网前的最后一道闸：不在白名单的域名直接拒掉。"""
    host = host_of(url)
    if any(bad in host for bad in DENY_SUBSTR):
        raise FetchError(url, f'被拒的域名（A1 铁律：不碰官网）：{host}')
    if not host_allowed(host):
        raise FetchError(url, f'域名不在白名单内：{host}')
    return host


# 空 ProxyHandler：本机 shell 注入了 HTTP_PROXY，不绕会被劫持成 502
_OPENER = urllib.request.build_opener(urllib.request.ProxyHandler({}))

_LAST_HIT: dict[str, float] = {}
MIN_INTERVAL = 1.2          # 同域名最小间隔（秒）
MAX_BYTES = 4 * 1024 * 1024


def _throttle(host: str) -> None:
    last = _LAST_HIT.get(host)
    if last is not None:
        gap = MIN_INTERVAL - (time.time() - last)
        if gap > 0:
            time.sleep(gap)
    _LAST_HIT[host] = time.time()


def _decompress(raw: bytes, encoding: str) -> bytes:
    encoding = (encoding or '').lower()
    if 'gzip' in encoding:
        try:
            return gzip.decompress(raw)
        except OSError:
            return raw
    if 'deflate' in encoding:
        try:
            return zlib.decompress(raw)
        except zlib.error:
            try:
                return zlib.decompress(raw, -zlib.MAX_WBITS)
            except zlib.error:
                return raw
    return raw


def fetch_text(url: str, timeout: float = 12.0, referer: str | None = None):
    """返回 (text, info)。info 里带 status/编码/字节数/耗时。

    编码判定顺序：HTTP 头 charset → 页面 meta charset → utf-8 → gbk。
    ⚠️ 本应用只消费第三方接口（RSSHub / 东财数据中心），**不请求任何 .gov.cn 或 cctv.com**。
    """
    host = _guard_url(url)
    _throttle(host)

    req = urllib.request.Request(url, headers={
        'User-Agent': UA,
        'Accept': 'text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8',
        'Accept-Language': 'zh-CN,zh;q=0.9',
        'Accept-Encoding': 'gzip, deflate',
        **({'Referer': referer} if referer else {}),
    })

    started = time.time()
    try:
        with _OPENER.open(req, timeout=timeout) as resp:
            status = resp.status
            # ⚠️ 必须用 Message 自身的 get()（大小写不敏感），不能先转成 dict 再 get()：
            #    有些镜像站返回小写 `content-encoding: gzip`，dict.get('Content-Encoding') 会
            #    取不到 → 压缩字节被当成 utf-8 解 → 页面全是乱码。踩过，别改回 dict。
            headers = resp.headers
            raw = resp.read(MAX_BYTES)
    except urllib.error.HTTPError as e:
        raise FetchError(url, f'HTTP {e.code}', e.code) from None
    except urllib.error.URLError as e:
        raise FetchError(url, f'网络错误 {e.reason}') from None
    except Exception as e:                                    # noqa: BLE001
        raise FetchError(url, f'{type(e).__name__}: {e}') from None

    raw = _decompress(raw, headers.get('Content-Encoding', '') or '')
    text, enc = decode_html(raw, headers.get('Content-Type', '') or '')

    return text, {
        'status': status,
        'encoding': enc,
        'bytes': len(raw),
        'seconds': round(time.time() - started, 2),
    }


def decode_html(raw: bytes, content_type: str = '') -> tuple[str, str]:
    """按「头 charset → meta charset → utf-8 → gbk」的顺序解码。"""
    candidates: list[str] = []

    m = re.search(r'charset=["\']?([\w-]+)', content_type or '', re.I)
    if m:
        candidates.append(m.group(1))

    head = raw[:4096].decode('latin-1', 'ignore')
    m = re.search(r'<meta[^>]+charset=["\']?([\w-]+)', head, re.I)
    if m:
        candidates.append(m.group(1))

    candidates += ['utf-8', 'gbk']

    seen = set()
    for enc in candidates:
        enc = enc.lower()
        if enc in seen:
            continue
        seen.add(enc)
        try:
            return raw.decode(enc), enc
        except (UnicodeDecodeError, LookupError):
            continue

    return raw.decode('utf-8', 'ignore'), 'utf-8(ignore)'


def strip_tags(html: str) -> str:
    """去标签、压空白，用于取纯文字摘要。"""
    s = re.sub(r'<script[\s\S]*?</script>', '', html, flags=re.I)
    s = re.sub(r'<style[\s\S]*?</style>', '', s, flags=re.I)
    s = re.sub(r'<[^>]+>', '', s)
    s = (s.replace('&nbsp;', ' ').replace('&amp;', '&')
          .replace('&lt;', '<').replace('&gt;', '>').replace('&quot;', '"')
          .replace('&#39;', "'"))
    return re.sub(r'[ \t\r\f\v]+', ' ', s).strip()


def write_json(path, obj) -> None:
    import os
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with io.open(path, 'w', encoding='utf-8', newline='\n') as f:
        json.dump(obj, f, ensure_ascii=False, indent=2)
