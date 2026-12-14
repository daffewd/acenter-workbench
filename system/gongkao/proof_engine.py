# -*- coding: utf-8 -*-
"""证明材料库：把本机某个目录下的证件/证明按目录分类盘出来，供「证明」页展示。

【为什么不做导入/上传】
这些是用户电脑上本来就有的文件（学历证、在职证明、离职证明、收入证明…），
再拷一份进 data/ 只会变成两份、改了一份另一份过期。这里只做**索引 + 打开**，
不搬文件、不复制、不改名。

【数据从哪来】
根目录默认 `D:\\Cdata\\Desktop\\资料\\材料`，可用 `data/gongkao/proofs_root.json`
的 {"root": "..."} 覆盖（换电脑/换目录不用改代码）。

分类规则：**哪个目录里直接放着文件，就把那个目录当一个分类**。
  - 根目录下直接放的文件 → 分类「根目录」
  - 一级目录（如「林存远材料」）自己就有文件 → 也算一个分类
  - 二级目录（如「林存远材料/学历材料」）→ 分类名取最后一段，归属「林存远材料」
只走 3 层，跳过隐藏目录与 node_modules/.git 这类，避免把整个盘爬一遍。
"""
import json
import mimetypes
import os
import subprocess
import sys
import threading

BASE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(os.path.dirname(BASE))
CFG_PATH = os.path.join(ROOT, "data", "gongkao", "proofs_root.json")
DEFAULT_ROOT = r"D:\Cdata\Desktop\资料\材料"

MAX_DEPTH = 3
SKIP_DIRS = {".git", "node_modules", "__pycache__", ".idea", ".vscode", "$RECYCLE.BIN"}
ROOT_CAT = "__root__"

# 扩展名 → 形态（前端按这个选图标配色，不靠猜）
KIND = {
    "pdf": "pdf",
    "doc": "doc", "docx": "doc", "wps": "doc", "rtf": "doc", "txt": "doc", "md": "doc",
    "xls": "sheet", "xlsx": "sheet", "csv": "sheet", "et": "sheet",
    "ppt": "slide", "pptx": "slide", "dps": "slide",
    "jpg": "image", "jpeg": "image", "png": "image", "gif": "image",
    "bmp": "image", "webp": "image", "heic": "image", "tif": "image", "tiff": "image",
    "mp4": "video", "mov": "video", "avi": "video", "mkv": "video", "wmv": "video", "flv": "video",
    "mp3": "audio", "wav": "audio", "m4a": "audio", "aac": "audio",
    "zip": "archive", "rar": "archive", "7z": "archive", "tar": "archive", "gz": "archive",
}

_cache = {"key": None, "data": None}
_lock = threading.Lock()


def root_dir():
    """证明库根目录：配置优先，其次默认路径。"""
    try:
        with open(CFG_PATH, encoding="utf-8") as f:
            p = (json.load(f) or {}).get("root") or ""
        if p:
            return p
    except (OSError, ValueError):
        pass
    return DEFAULT_ROOT


def _kind(ext):
    return KIND.get(ext.lower(), "other")


def _sig(root, depth=MAX_DEPTH):
    """缓存签名：根目录 + 各分类目录的 mtime。

    不能只看根目录的 mtime —— 在二级目录里加文件，根目录的 mtime 是不变的。
    """
    parts = [os.path.abspath(root)]
    if not os.path.isdir(root):
        return "|".join(parts)
    for dirpath, dirnames, _files in os.walk(root):
        rel = os.path.relpath(dirpath, root)
        if rel.count(os.sep) + (1 if rel != "." else 0) >= depth:
            dirnames[:] = []
            continue
        dirnames[:] = [d for d in dirnames if not d.startswith(".") and d not in SKIP_DIRS]
        try:
            parts.append("%s:%s" % (rel, os.path.getmtime(dirpath)))
        except OSError:
            pass
    return "|".join(parts)


def scan(force=False):
    """扫一遍证明库，返回 {root, categories, items, summary}。"""
    root = root_dir()
    sig = _sig(root)
    with _lock:
        if not force and _cache["key"] == sig and _cache["data"] is not None:
            return _cache["data"]

    data = {"ok": True, "root": root, "exists": os.path.isdir(root),
            "categories": [], "items": [], "summary": {}}
    if not data["exists"]:
        data["detail"] = "证明库目录不存在：%s（可在 data/gongkao/proofs_root.json 里改）" % root
        with _lock:
            _cache["key"] = sig
            _cache["data"] = data
        return data

    cats = {}
    items = []
    for dirpath, dirnames, filenames in os.walk(root):
        rel = os.path.relpath(dirpath, root)
        depth = 0 if rel == "." else rel.count(os.sep) + 1
        if depth >= MAX_DEPTH:
            dirnames[:] = []
        else:
            dirnames[:] = sorted(d for d in dirnames
                                 if not d.startswith(".") and d not in SKIP_DIRS)
        files = [f for f in sorted(filenames) if not f.startswith(".")]
        if not files:
            continue

        rel_key = ROOT_CAT if rel == "." else rel.replace(os.sep, "/")
        segs = [] if rel == "." else rel.split(os.sep)
        cat = {
            "key": rel_key,
            "name": "根目录" if rel == "." else segs[-1],
            "group": segs[0] if len(segs) > 1 else "",
            "path": dirpath,
            "count": 0,
            "size": 0,
        }
        for fn in files:
            full = os.path.join(dirpath, fn)
            try:
                st = os.stat(full)
            except OSError:
                continue
            ext = os.path.splitext(fn)[1].lstrip(".").lower()
            items.append({
                "name": fn,
                "rel": (fn if rel == "." else (rel.replace(os.sep, "/") + "/" + fn)),
                "cat": rel_key,
                "ext": ext,
                "kind": _kind(ext),
                "size": st.st_size,
                "mtime": int(st.st_mtime),
            })
            cat["count"] += 1
            cat["size"] += st.st_size
        cats[rel_key] = cat

    # 分类排序：先按 group（同组的排一起），根目录最前，组内按文件数降序
    def order(c):
        return (c["key"] != ROOT_CAT, c["group"] or "", -c["count"], c["name"])

    categories = sorted(cats.values(), key=order)
    by_kind = {}
    for it in items:
        by_kind[it["kind"]] = by_kind.get(it["kind"], 0) + 1

    data["categories"] = categories
    data["items"] = items
    data["summary"] = {
        "total": len(items),
        "categories": len(categories),
        "size": sum(it["size"] for it in items),
        "by_kind": by_kind,
        "groups": len({c["group"] for c in categories if c["group"]}) + (1 if ROOT_CAT in cats else 0),
    }
    with _lock:
        _cache["key"] = sig
        _cache["data"] = data
    return data


def list_items(cat="", q="", kind=""):
    """按分类 / 关键词 / 形态过滤。q 同时匹配文件名和相对路径。"""
    d = scan()
    rows = d["items"]
    if cat:
        rows = [r for r in rows if r["cat"] == cat]
    if kind:
        rows = [r for r in rows if r["kind"] == kind]
    if q:
        k = q.strip().lower()
        rows = [r for r in rows if k in r["name"].lower() or k in r["rel"].lower()]
    rows = sorted(rows, key=lambda r: (-r["mtime"], r["name"]))
    return {
        "ok": True, "root": d["root"], "exists": d["exists"],
        "detail": d.get("detail", ""),
        "items": rows, "total": len(rows),
        "categories": d["categories"], "summary": d["summary"],
        "all_total": d["summary"].get("total", 0),
    }


def resolve(rel):
    """把前端传来的相对路径解析成绝对路径，并挡掉越权（../ 之类）。"""
    if not rel:
        raise ValueError("缺少文件路径")
    root = os.path.abspath(root_dir())
    full = os.path.abspath(os.path.join(root, rel.replace("/", os.sep)))
    if os.path.commonpath([root, full]) != root:
        raise ValueError("路径越界：不在证明库目录内")
    if not os.path.isfile(full):
        raise ValueError("文件不存在：%s" % rel)
    return full


def open_local(rel):
    """用系统默认程序打开（PDF 进阅读器、docx 进 Word、mp4 进播放器）。

    这是「点一下直接打开」的本意；浏览器内预览是另一条路（serve 用）。
    """
    full = resolve(rel)
    try:
        if sys.platform.startswith("win"):
            os.startfile(full)                       # noqa: S606 - 本地可信路径
        elif sys.platform == "darwin":
            subprocess.Popen(["open", full])
        else:
            subprocess.Popen(["xdg-open", full])
    except OSError as e:
        return {"ok": False, "detail": "调用系统默认程序失败：%s" % e}
    return {"ok": True, "name": os.path.basename(full), "path": full}


def mime_of(full):
    ctype, _ = mimetypes.guess_type(full)
    return ctype or "application/octet-stream"


def set_root(path):
    """换证明库根目录（写配置，下次 scan 生效）。"""
    path = (path or "").strip().strip('"')
    if not path:
        return {"ok": False, "detail": "路径为空"}
    if not os.path.isdir(path):
        return {"ok": False, "detail": "目录不存在：%s" % path}
    os.makedirs(os.path.dirname(CFG_PATH), exist_ok=True)
    with open(CFG_PATH, "w", encoding="utf-8") as f:
        json.dump({"root": path}, f, ensure_ascii=False, indent=1)
    with _lock:
        _cache["key"] = None
    return {"ok": True, "root": path, **{"summary": scan(True)["summary"]}}
