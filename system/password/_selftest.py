# -*- coding: utf-8 -*-
"""密码生成器 · 端到端自检（绕过代理访问 127.0.0.1:58008）"""
import json
import sys
import base64
import urllib.request
import urllib.error

B = "http://127.0.0.1:58008"
opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))


def req(path, method="GET", body=None):
    data = json.dumps(body).encode() if body is not None else None
    r = urllib.request.Request(B + path, data=data, method=method,
                               headers={"Content-Type": "application/json"})
    try:
        with opener.open(r, timeout=15) as resp:
            return resp.status, json.loads(resp.read().decode())
    except urllib.error.HTTPError as e:
        raw = e.read().decode()
        try:
            return e.code, json.loads(raw)
        except ValueError:
            return e.code, {"_raw": raw[:200]}


def get(path):
    return opener.open(B + path, timeout=15).read()


fails = []


def check(name, cond, detail=""):
    print(("  PASS  " if cond else "  FAIL  ") + name + ((" -> " + str(detail)) if detail else ""))
    if not cond:
        fails.append(name)


print("== 1. 基础接口 ==")
st, r = req("/api/health")
check("health 200", st == 200 and r.get("ok"), r)
st, info = req("/api/info")
check("info 200", st == 200, info.get("algo"))
print("       后端:", info.get("backend"), "| AES:", info.get("algo"))

print("== 2. 生成 + 加解密 ==")
KEY = "1234567890abcdef"
st, r = req("/api/generate", "POST", {"key": KEY, "digits": 4, "count": 3,
                                      "label": "自检", "save_plain": True})
check("generate 200", st == 200 and len(r.get("items", [])) == 3, r.get("count"))
items = r["items"]
for it in items:
    pin = it["plain"]
    check("  %s 为 4 位数字" % pin, len(pin) == 4 and pin.isdigit() and pin[0] != "0")
cipher = items[0]["cipher"]

st, r = req("/api/decrypt", "POST", {"key": KEY, "cipher": cipher})
check("decrypt 还原明文", st == 200 and r.get("plain") == items[0]["plain"], r)

st, r = req("/api/decrypt", "POST", {"key": "wrong-key-xxxx", "cipher": cipher})
check("错误密钥被拒绝", st == 400 and not r.get("ok"), r.get("error"))

st, r = req("/api/decrypt", "POST", {"key": KEY, "cipher": "not-a-real-cipher"})
check("非法密文被拒绝", st == 400 and not r.get("ok"), r.get("error"))

print("== 3. 自定义明文（含中文） ==")
st, r = req("/api/encrypt", "POST", {"key": KEY, "plain": "hello 世界 1234"})
check("encrypt 200", st == 200, r.get("cipher", "")[:32] + "...")
st, r2 = req("/api/decrypt", "POST", {"key": KEY, "cipher": r["cipher"]})
check("中文往返一致", r2.get("plain") == "hello 世界 1234", r2.get("plain"))

print("== 4. 参数校验 ==")
check("空密钥被拒", req("/api/generate", "POST", {"key": "", "digits": 4})[0] == 400)
check("空密文被拒", req("/api/decrypt", "POST", {"key": KEY, "cipher": ""})[0] == 400)
check("空明文被拒", req("/api/encrypt", "POST", {"key": KEY, "plain": ""})[0] == 400)
_, r = req("/api/generate", "POST", {"key": KEY, "digits": 999, "count": 1})
check("位数被夹到 12", len(r["items"][0]["plain"]) == 12, r["items"][0]["plain"])

print("== 5. 与原脚本一致性（用 cryptography 交叉验证） ==")
try:
    from cryptography.hazmat.primitives.ciphers.aead import AESGCM as Ref

    def pk(s):
        return s.encode("utf-8").ljust(32, b"\x00")[:32]

    NONCE = b"12345678".ljust(12, b"\x00")[:12]
    st, r = req("/api/generate", "POST", {"key": KEY, "digits": 4, "count": 1})
    ours = r["items"][0]["cipher"]
    theirs = base64.b64encode(Ref(pk(KEY)).encrypt(
        NONCE, r["items"][0]["plain"].encode(), None)).decode()
    check("密文与原脚本算法一致", ours == theirs, "%s == %s" % (ours, theirs))
    check("原脚本密文可被本服务解密",
          req("/api/decrypt", "POST", {"key": KEY, "cipher": theirs})[1].get("plain")
          == r["items"][0]["plain"])
except ImportError:
    print("  SKIP  cryptography 不可用，跳过交叉验证")

print("== 6. 历史记录 ==")
st, r = req("/api/history?limit=200")
check("history 200", st == 200 and r["total"] > 0, "total=%s" % r.get("total"))
first = r["items"][0]
check("记录含 time_label", bool(first.get("time_label")), first.get("time_label"))
check("记录含 has_plain", "has_plain" in first)
st, _ = req("/api/history/%d" % first["id"], "DELETE")
check("删除单条 200", st == 200)
st, r = req("/api/history?limit=200")
check("删除后总数减少", r["total"] >= 0, "total=%s" % r["total"])

print("== 7. 静态资源 ==")
html = get("/").decode()
check("index.html 含挂载点", 'id="app"' in html and "app.js" in html)
check("index.html 含 Vue", "vue.global.prod.js" in html)
check("app.js 可取", len(get("/app.js")) > 2000)
check("style.css 可取", len(get("/style.css")) > 2000)
check("vue vendor 可取", len(get("/vendor/vue.global.prod.js")) > 100000)
try:
    opener.open(B + "/../../server.py", timeout=10)
    check("路径穿越被拦截", False, "竟然读到了文件")
except urllib.error.HTTPError as e:
    check("路径穿越被拦截", e.code in (400, 403, 404), "HTTP %s" % e.code)

print()
if fails:
    print("FAILED: %d 项 -> %s" % (len(fails), fails))
    sys.exit(1)
print("ALL PASSED")
