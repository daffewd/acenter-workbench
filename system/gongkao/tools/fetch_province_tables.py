# -*- coding: utf-8 -*-
"""省考职位表抓取：给一个公告/专题页 URL，抽出页面上的附件并下载。

各省委的附件形式不一样（有的直链 .xls，有的走 /api-gateway/...download?fileUrl=），
这里统一处理：
  1. 抓页面（自带 UA / Referer，自动按 Content-Type 或 meta 判编码）
  2. 抽 href 里的 .xls/.xlsx/.zip/.doc/.docx 与 jpaas 网关下载链接
  3. 逐个下载到 data/gongkao/import/provinces/，文件名取 URL 的 fileName 参数或 href 末段

用法
----
  python tools/fetch_province_tables.py --prov js \\
      --page "https://www.jszzb.gov.cn/xxx.html"
  python tools/fetch_province_tables.py --prov sd --page "..." --only 职位
  python tools/fetch_province_tables.py --prov zj --page "..." --list
"""
import argparse
import html as html_mod
import os
import re
import sys
import urllib.parse
import urllib.request

BASE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))   # system/gongkao
ROOT = os.path.dirname(os.path.dirname(BASE))                        # 仓库根
OUT_DIR = os.path.join(ROOT, "data", "gongkao", "import", "provinces")

UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36")
ATT_EXT = (".xls", ".xlsx", ".zip", ".doc", ".docx")


def _opener():
    # 本机有代理白名单，一律绕代理直连
    return urllib.request.build_opener(urllib.request.ProxyHandler({}))


def fetch(url, referer=None, timeout=40):
    # 有些站点（如 files.offcn.com）的路径直接带中文，urllib 会抛
    # 'ascii' codec can't encode —— 先按 RFC3986 转义；'%' 留在 safe 里避免二次编码
    url = urllib.parse.quote(url, safe=":/?&=%#[]@!$'()*+,;~")
    req = urllib.request.Request(url, headers={
        "User-Agent": UA,
        "Accept": "*/*",
        "Accept-Language": "zh-CN,zh;q=0.9",
    })
    if referer:
        req.add_header("Referer", referer)
    with _opener().open(req, timeout=timeout) as r:
        return r.headers, r.read()


def decode_html(raw, headers):
    ctype = (headers.get("Content-Type") or "").lower()
    for enc in re.findall(r"charset=([\w-]+)", ctype):
        try:
            return raw.decode(enc, "replace")
        except LookupError:
            pass
    head = raw[:4096].decode("ascii", "ignore").lower()
    m = re.search(r'charset=["\']?([\w-]+)', head)
    if m:
        try:
            return raw.decode(m.group(1), "replace")
        except LookupError:
            pass
    for enc in ("utf-8", "gb18030"):
        try:
            return raw.decode(enc)
        except UnicodeDecodeError:
            continue
    return raw.decode("utf-8", "replace")


def extract_links(page_url, page_html):
    """→ [(绝对URL, 文件名)]，只留附件类。"""
    out, seen = [], set()
    for m in re.finditer(r'href\s*=\s*["\']([^"\']+)["\']', page_html, re.I):
        href = html_mod.unescape(m.group(1)).strip()
        if not href or href.startswith(("javascript:", "#", "mailto:")):
            continue
        absolute = urllib.parse.urljoin(page_url, href)
        q = urllib.parse.parse_qs(urllib.parse.urlparse(absolute).query)
        name = (q.get("fileName") or q.get("filename") or q.get("name") or [""])[0]
        if not name:
            tail = urllib.parse.unquote(os.path.basename(urllib.parse.urlparse(absolute).path))
            if tail.lower().endswith(ATT_EXT):
                name = tail
        if not name and "download" in absolute.lower() and q.get("fileUrl"):
            name = "attachment_%d" % (len(out) + 1)
        if not name.lower().endswith(ATT_EXT):
            continue
        name = re.sub(r'[\\/:*?"<>|]', "_", name)
        if name in seen:
            continue
        seen.add(name)
        out.append((absolute, name))
    return out


def download(url, dest, referer=None):
    headers, raw = fetch(url, referer=referer)
    os.makedirs(os.path.dirname(dest), exist_ok=True)
    with open(dest, "wb") as f:
        f.write(raw)
    return len(raw), headers.get("Content-Type") or ""


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--prov", required=True, help="省份 code：bj/tj/sd/js/zj")
    ap.add_argument("--page", required=True, help="公告或专题页 URL")
    ap.add_argument("--only", default="", help="文件名必须包含的关键字（多个用 , 分隔，任一命中）")
    ap.add_argument("--prefix", default="", help="下载文件名前缀（默认用 --prov）")
    ap.add_argument("--list", action="store_true", help="只列附件，不下载")
    args = ap.parse_args()

    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    headers, raw = fetch(args.page)
    page_html = decode_html(raw, headers)
    links = extract_links(args.page, page_html)
    if not links:
        print("页面里没找到附件链接：%s" % args.page)
        print("（页面可能由 JS 渲染，或者附件在子页面上，需要换页面 URL）")
        return 2

    kws = [k.strip() for k in args.only.split(",") if k.strip()]
    if kws:
        links = [x for x in links if any(k in x[1] for k in kws)] or links

    print("找到 %d 个附件：" % len(links))
    for u, n in links:
        print("  -", n)
    if args.list:
        return 0

    prefix = args.prefix or args.prov
    ok = 0
    for i, (u, n) in enumerate(links, 1):
        dest = os.path.join(OUT_DIR, "%s_%d_%s" % (prefix, i, n))
        try:
            size, ctype = download(u, dest, referer=args.page)
            print("  ✓ %6.1fKB  %s  (%s)" % (size / 1024.0, os.path.basename(dest), ctype))
            ok += 1
        except Exception as e:
            print("  ✗ %s  下载失败：%s" % (n, e))
    print("完成 %d/%d，目录：%s" % (ok, len(links), OUT_DIR))
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
