# -*- coding: utf-8 -*-
"""用东财客户端 CEF Cookie 回放证券 Web 交易接口（jywgmix.18.cn），验证真实持仓可拉。

只读探测：只调查询类接口（GetAsset / GetPosition），不下单、不撤单、不做任何写操作。
"""
import os
import shutil
import sqlite3
import sys
import tempfile
import urllib.request

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from em_cookie_peek import COOKIES, get_aes_key, decrypt_cookie  # noqa: E402


def load_cookies(suffix: str) -> dict:
    tmp = os.path.join(tempfile.gettempdir(), "_em_cookies_probe.db")
    shutil.copy2(COOKIES, tmp)
    con = sqlite3.connect(tmp)
    key = get_aes_key()
    out = {}
    for host, name, val, enc in con.execute(
            "SELECT host_key, name, value, encrypted_value FROM cookies"):
        if not host.endswith(suffix):
            continue
        v = val
        if not v and enc:
            v = decrypt_cookie(enc, key).decode("utf-8", "replace")
        if v:
            out[name] = v
    con.close()
    os.remove(tmp)
    return out


def call(url: str, headers: dict, timeout=12) -> tuple:
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    req = urllib.request.Request(url, headers=headers)
    try:
        with opener.open(req, timeout=timeout) as r:
            return r.status, r.read().decode("utf-8", "replace")
    except urllib.error.HTTPError as e:
        return e.code, e.read().decode("utf-8", "replace")[:600]
    except Exception as e:
        return -1, "%s: %s" % (type(e).__name__, e)


def main():
    ck = load_cookies(".jywgmix.18.cn")
    print("COOKIES:", ", ".join(sorted(ck)))
    if "jyweb_session" not in ck:
        print("!! 无交易会话 cookie，回放不可行")
        return
    cookie_hdr = "; ".join("%s=%s" % (k, v) for k, v in ck.items())
    base_headers = {
        "Cookie": cookie_hdr,
        "User-Agent": ck.get("UserAgent", "Mozilla/5.0"),
        "Referer": "https://jywgmix.18.cn/Trade/Position",
        "Accept": "application/json, text/javascript, */*; q=0.01",
        "X-Requested-With": "XMLHttpRequest",
    }
    endpoints = [
        "https://jywgmix.18.cn/Trade/GetAsset?moneyType=RMB",
        "https://jywgmix.18.cn/Trade/GetPosition",
        "https://jywgmix.18.cn/Trade/GetPositionList",
    ]
    for url in endpoints:
        st, body = call(url, base_headers)
        print("\n=== %s -> HTTP %s" % (url, st))
        print(body[:500])
        # 带 validatekey 再试一次
        if "ValidateKey" in ck:
            sep = "&" if "?" in url else "?"
            st2, body2 = call(url + sep + "validatekey=" + ck["ValidateKey"], base_headers)
            if st2 == 200 and st2 == st and body2[:5] != body[:5]:
                print("  [with validatekey] ->", body2[:500])


if __name__ == "__main__":
    main()
