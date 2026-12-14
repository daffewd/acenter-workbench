# -*- coding: utf-8 -*-
"""东财客户端 CEF Cookie 侦察/解密工具（只读，不写回任何文件到客户端目录）。

用途：验证「东财客户端运行中，直接从本地提取其 Web 会话」的可行性。
原理：EMWeb 的 CEF profile 在 NewCefEngine/EMWeb/Cache/，Cookies 为标准
Chromium 格式（v10/v11 = AES-256-GCM，密钥经 DPAPI 包裹存于 LocalPrefs.json
的 os_crypt.encrypted_key）。DPAPI 与当前 Windows 用户绑定，本用户进程可解。

用法：
    python em_cookie_peek.py            # 列出全部 cookie（域名/名称/有效期）
    python em_cookie_peek.py --decrypt  # 额外对每个加密 cookie 试解密（只打印长度+前8字符）
"""
import base64
import ctypes
import ctypes.wintypes as wt
import json
import os
import shutil
import sqlite3
import sys
import tempfile

PROFILE = r"D:\program\dongfangcaifu\NewCefEngine\EMWeb\Cache"
COOKIES = os.path.join(PROFILE, "Network", "Cookies")
LOCAL_PREFS = os.path.join(PROFILE, "LocalPrefs.json")

sys.path.insert(0, r"<REPO>\system\password")
from aes_gcm_pure import AESGCM  # noqa: E402


class _BLOB(ctypes.Structure):
    _fields_ = [("cbData", wt.DWORD), ("pbData", ctypes.POINTER(ctypes.c_char))]


def dpapi_unwrap(data: bytes) -> bytes:
    buf = ctypes.create_string_buffer(data, len(data))
    bin_ = _BLOB(len(data), ctypes.cast(buf, ctypes.POINTER(ctypes.c_char)))
    bout = _BLOB()
    if not ctypes.windll.crypt32.CryptUnprotectData(
            ctypes.byref(bin_), None, None, None, None, 0, ctypes.byref(bout)):
        raise OSError("CryptUnprotectData failed")
    out = ctypes.string_at(bout.pbData, bout.cbData)
    ctypes.windll.kernel32.LocalFree(bout.pbData)
    return out


def chrome_time(us: int) -> str:
    """Chromium 时间(1601-01-01 起的微秒) -> 可读时间；0 表示会话 cookie。"""
    if not us:
        return "session"
    unix = us / 1e6 - 11644473600
    if unix <= 0:
        return "session"
    import time as _t
    t = _t.strftime("%Y-%m-%d %H:%M", _t.localtime(unix))
    return t + (" (已过期)" if unix < _t.time() else "")


def get_aes_key() -> bytes:
    with open(LOCAL_PREFS, encoding="utf-8") as f:
        enc = base64.b64decode(json.load(f)["os_crypt"]["encrypted_key"])
    assert enc[:5] == b"DPAPI", "unexpected key prefix"
    return dpapi_unwrap(enc[5:])


def decrypt_cookie(blob: bytes, key: bytes) -> bytes:
    ver, nonce, rest = blob[:3], blob[3:15], blob[15:]
    if ver not in (b"v10", b"v11"):
        raise ValueError("version %r" % ver)
    ct, tag = rest[:-16], rest[-16:]
    return AESGCM(key).decrypt(nonce, ct + tag, None)


def main():
    do_decrypt = "--decrypt" in sys.argv
    tmp = os.path.join(tempfile.gettempdir(), "_em_cookies_peek.db")
    shutil.copy2(COOKIES, tmp)
    con = sqlite3.connect(tmp)
    cols = [r[1] for r in con.execute("PRAGMA table_info(cookies)")]
    print("SCHEMA:", ", ".join(cols))
    sel = "host_key, name, length(encrypted_value), length(value), expires_utc, %s" % (
        "last_update_utc" if "last_update_utc" in cols else "last_access_utc")
    rows = con.execute("SELECT %s FROM cookies ORDER BY host_key, name" % sel).fetchall()
    print("TOTAL COOKIES:", len(rows))
    key = get_aes_key() if do_decrypt else None
    print("AES key unwrapped OK (DPAPI)" if do_decrypt else "", "\n")

    hosts = {}
    for host, name, elen, vlen, exp, upd in rows:
        hosts.setdefault(host, []).append((name, elen, vlen, exp, upd))
    for host in sorted(hosts):
        print("== %s  (%d cookies)" % (host, len(hosts[host])))
        for name, elen, vlen, exp, upd in hosts[host]:
            line = "   %-28s enc=%-4d expires=%s" % (name, elen, chrome_time(exp))
            if do_decrypt:
                blob = con.execute(
                    "SELECT encrypted_value FROM cookies WHERE host_key=? AND name=?",
                    (host, name)).fetchone()[0]
                if elen:
                    try:
                        val = decrypt_cookie(blob, key)
                        line += "  DECRYPTED len=%d val=%r" % (len(val), val[:8])
                    except Exception as e:
                        line += "  DECRYPT-FAIL: %s" % e
                else:
                    line += "  plain len=%d val=%r" % (vlen, con.execute(
                        "SELECT value FROM cookies WHERE host_key=? AND name=?",
                        (host, name)).fetchone()[0][:8])
            print(line)
    con.close()
    os.remove(tmp)


if __name__ == "__main__":
    main()
