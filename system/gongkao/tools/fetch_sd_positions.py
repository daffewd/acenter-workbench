# -*- coding: utf-8 -*-
"""山东省考职位表批量抓取：16 市 + 省直，各自灯塔分站单独发布。

分站地址来源：2027 年度山东省考试录用公务员报名平台
（https://gwy.sdrsks.org.cn/skbm2027.html）上的「公务员招录信息查询入口」，
不是猜的 URL。

⚠️ 坑：dtdjzx 系站点的列表里，每条市级公告都同时镜像了「省直」的两条
（`/web/dtdjzx/dtrdtzgg/131235.html` 公告、`131239.html` 职位表）。
所以市级爬取里要排除 `/dtdjzx/dtrdtzgg/`，否则同一个省直表会被下载 6 遍
并错标成淄博/泰安/威海/德州/临沂/菏泽的职位表。

流程（每个站）：
  1. 打开栏目首页，收集标题含「职位表」的详情页链接
     （列表页直接给 .xlsx 的，也算进来）
  2. 进详情页抽 .xls/.xlsx 附件
  3. 按 URL + 内容 sha1 去重后下载到 data/gongkao/import/provinces/

用法
----
  python tools/fetch_sd_positions.py --list          # 只探不下载
  python tools/fetch_sd_positions.py                 # 全抓
  python tools/fetch_sd_positions.py --only sd_sheng,sd_zibo
"""
import argparse
import hashlib
import os
import re
import sys
import urllib.parse

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from fetch_province_tables import OUT_DIR, decode_html, fetch  # noqa: E402

# 市级爬取时排除的路径：省直公告/职位表的镜像
EXCLUDE = "/dtdjzx/dtrdtzgg/"

SITES = [
    ("sd_sheng", "省直", "https://www.dtdjzx.gov.cn/web/dtdjzx/dtrdtzgg/131239.html"),
    ("sd_jinan", "济南", "https://jinan.dtdjzx.gov.cn/cmsx/p582/lygwy.html?siteId=582"),
    ("sd_qingdao", "青岛", "http://zzb.qingdao.gov.cn/ztzl/gwykszl/"),
    ("sd_zibo", "淄博", "https://zb.dtdjzx.gov.cn/cmsx/p926/gwygl.html?siteId=926"),
    ("sd_zaozhuang", "枣庄", "https://zz.dtdjzx.gov.cn/cmsx/p958/gwyzl.html?siteId=958"),
    ("sd_dongying", "东营", "http://www.dongyingdj.gov.cn/home/list/index/main/2/term/45"),
    ("sd_yantai", "烟台", "https://ytdangjian.yantai.gov.cn/col/col101367/index.html"),
    ("sd_weifang", "潍坊", "http://www.wfzzb.cn/html/gwy/list1.html"),
    ("sd_jining", "济宁", "http://jnswzzb.jndq.gov.cn/col/col36297/index.html"),
    ("sd_taian", "泰安", "https://taian.dtdjzx.gov.cn/web/p896/gzdt22.html?siteId=896"),
    ("sd_weihai", "威海", "https://wh.dtdjzx.gov.cn/cmsx/p1012/lygwy.html"),
    ("sd_rizhao", "日照", "http://www.rzzzb.gov.cn/web/webModules?category=83"),
    ("sd_binzhou", "滨州", "http://www.bzzzb.gov.cn/channels/364.html"),
    ("sd_dezhou", "德州", "https://dz.dtdjzx.gov.cn/cmsx/p922/gggs.html"),
    ("sd_liaocheng", "聊城", "http://www.lczgw.gov.cn/Display_News_545_1.html"),
    ("sd_linyi", "临沂", "https://linyi.dtdjzx.gov.cn/cmsx/p883/lygwy.html?siteId=883"),
    ("sd_heze", "菏泽", "https://hz.dtdjzx.gov.cn/"),
]


def anchors(page_url, page_html):
    """→ [(绝对URL, 标题)]。两种来源：
    A. 正常 <a href>（青岛/潍坊/济宁/日照/滨州/聊城）；顺带收直接的附件链接
    B. dtdjzx 系把列表塞在 JS 里：list.push({link: `…`, title: `…`})
    """
    import html as html_mod
    out = []
    for m in re.finditer(r'<a[^>]*href\s*=\s*["\']([^"\']+)["\'][^>]*>(.*?)</a>', page_html, re.I | re.S):
        href = html_mod.unescape(m.group(1)).strip()
        if not href or href.startswith(("javascript:", "#", "mailto:")):
            continue
        title = re.sub(r"<[^>]+>", "", m.group(2))
        title = html_mod.unescape(re.sub(r"\s+", " ", title)).strip()
        out.append((urllib.parse.urljoin(page_url, href), title))

    for blk in re.findall(r"list\.push\(\{([\s\S]{0,1500}?)\}\)", page_html):
        lt = re.search(r"link\s*:\s*[`'\"]([^`'\"]+)[`'\"]", blk)
        tt = re.search(r"title\s*:\s*[`'\"]([^`'\"]*)[`'\"]", blk)
        if lt and tt:
            out.append((urllib.parse.urljoin(page_url, lt.group(1).strip()),
                        html_mod.unescape(tt.group(1)).strip()))
    return out


def att_links(page_url, page_html):
    """页面里所有附件链接 → [(绝对URL, 文件名)]"""
    import html as html_mod
    out = []
    for m in re.finditer(r'href\s*=\s*["\']([^"\']+)["\']', page_html, re.I):
        href = html_mod.unescape(m.group(1)).strip()
        if not href:
            continue
        absolute = urllib.parse.urljoin(page_url, href)
        path = urllib.parse.unquote(urllib.parse.urlparse(absolute).path)
        if not path.lower().endswith((".xls", ".xlsx")):
            continue
        q = urllib.parse.parse_qs(urllib.parse.urlparse(absolute).query)
        fn = (q.get("fileName") or [""])[0] or os.path.basename(path)
        out.append((absolute, re.sub(r'[\\/:*?"<>|]', "_", fn)))
    return out


def crawl_site(prefix, name, index_url, dry=False, seen_sha=None):
    print("\n== %s  %s\n   %s" % (name, prefix, index_url))
    try:
        headers, raw = fetch(index_url, timeout=30)
    except Exception as e:
        print("   ✗ 打不开：%s" % e)
        return 0
    page = decode_html(raw, headers)
    seen_sha = seen_sha if seen_sha is not None else set()

    # 情况 A：这个 URL 本身就是详情页 / 列表页直接挂附件
    files = att_links(index_url, page)

    # 情况 B：列表页里的「职位表」详情链接
    details, dup = [], 0
    for u, title in anchors(index_url, page):
        if "职位表" not in title:
            continue
        if EXCLUDE in u and EXCLUDE not in index_url:
            dup += 1          # 市级列表里镜像的省直表，跳过
            continue
        if u.rstrip("/") == index_url.rstrip("/"):
            continue
        if u not in [d[0] for d in details]:
            details.append((u, title))
    if dup:
        print("   · 跳过 %d 条省直镜像条目" % dup)

    for u, title in details[:24]:
        try:
            h2, r2 = fetch(u, referer=index_url, timeout=30)
        except Exception as e:
            print("   ✗ 详情页 %s（%s）" % (u[:75], e))
            continue
        atts = att_links(u, decode_html(r2, h2))
        if atts:
            print("   · %s" % title[:60])
            files.extend(atts)
        else:
            print("   · %s → 无附件" % title[:60])

    if not files:
        print("   ✗ 没找到职位表附件")
        return 0

    ok = 0
    for u, fn in files:
        key = hashlib.sha1(u.encode("utf-8")).hexdigest()[:12]
        dest = os.path.join(OUT_DIR, "%s__%s__%s" % (prefix, key, fn))
        tail = " (%s)" % prefix
        if dry:
            print("   [dry] %s%s" % (os.path.basename(dest), tail))
            ok += 1
            continue
        try:
            h3, body = fetch(u, referer=index_url, timeout=60)
        except Exception as e:
            print("   ✗ 下载 %s：%s" % (fn, e))
            continue
        sha = hashlib.sha1(body).hexdigest()
        if sha in seen_sha:
            print("   = 内容重复，跳过 %s" % fn)
            continue
        seen_sha.add(sha)
        os.makedirs(OUT_DIR, exist_ok=True)
        with open(dest, "wb") as f:
            f.write(body)
        print("   ✓ %6.1fKB %s" % (len(body) / 1024.0, os.path.basename(dest)))
        ok += 1
    return ok


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--list", action="store_true")
    ap.add_argument("--only", default="")
    args = ap.parse_args()
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")

    only = [x.strip() for x in args.only.split(",") if x.strip()]
    seen_sha, total = set(), 0
    for prefix, name, url in SITES:
        if only and prefix not in only:
            continue
        total += crawl_site(prefix, name, url, dry=args.list, seen_sha=seen_sha)
    print("\n共 %d 个文件 → %s" % (total, OUT_DIR))


if __name__ == "__main__":
    main()
