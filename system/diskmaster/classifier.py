# -*- coding: utf-8 -*-
"""
classifier.py — 占用分类 + 目录树聚合

分类优先级：system > userdata > recycle > swap > temp > cache > log > update > installer > other
（高的优先；system/userdata 只展示不清理）
"""
import os

import rules


def classify(path, size, is_dir, config, user_home):
    """返回类别字符串。"""
    p = rules.norm(path)
    name = os.path.basename(p)
    lower_name = name.lower()
    ext = os.path.splitext(lower_name)[1]

    # 系统与程序（含保护名单里的任何路径）
    if rules.is_system_path(p) or rules.in_prefixes(p, config.get("protect", [])):
        return "system"
    # 页面/休眠文件
    if lower_name in ("hiberfil.sys", "pagefile.sys", "swapfile.sys"):
        return "swap"
    # 回收站
    if "$recycle.bin" in p:
        return "recycle"
    # 用户数据（在用户目录的常见数据子目录下）
    if user_home and p.startswith(rules.norm(user_home) + "\\"):
        rel = p[len(rules.norm(user_home)) + 1:].split("\\", 1)[0].lower()
        if rel in rules.USER_DATA_DIRS:
            return "userdata"
    # 系统更新残留
    if "softwaredistribution" in p or "windows.old" in p:
        return "update"
    # 缓存目录
    if rules.in_prefixes(p, config.get("cache_dirs", [])):
        return "cache"
    # 临时
    if "\\temp\\" in p or "\\temp" == p or ext in (".tmp", ".temp", ".~tmp"):
        return "temp"
    # 日志
    if ext in (".log", ".log1", ".log2", ".dmp", ".etl", ".evtx", ".wevt"):
        return "log"
    # 安装包/压缩包（在下载目录或用户目录下）
    if ext in rules.INSTALLER_EXTS and (user_home and p.startswith(rules.norm(user_home) + "\\")):
        return "installer"
    return "other"


CATEGORY_LABELS = {
    "system": "系统与程序",
    "userdata": "用户数据",
    "cache": "应用缓存",
    "temp": "临时文件",
    "recycle": "回收站",
    "log": "日志",
    "update": "系统更新残留",
    "installer": "安装包/压缩包",
    "swap": "休眠/页面文件",
    "other": "其他",
}

CLEANABLE_ORDER = ["temp", "cache", "log", "recycle", "update", "installer"]


def category_aggregate(conn, root_prefix=None):
    """按类别聚合索引（只统计文件，不含目录）。返回 [{category, label, files, bytes}]"""
    sql = ("SELECT category, COUNT(*), COALESCE(SUM(size),0) FROM files "
           "WHERE is_dir=0")
    args = []
    if root_prefix:
        p = root_prefix.replace("\\", "\\\\")
        sql += " AND path LIKE ? ESCAPE '\\'"
        args.append(p + "%")
    sql += " GROUP BY category"
    rows = conn.execute(sql, args).fetchall()
    out = []
    for cat, n, b in rows:
        out.append({"category": cat,
                    "label": CATEGORY_LABELS.get(cat, cat),
                    "files": n, "bytes": b,
                    "cleanable": cat in CLEANABLE_ORDER})
    out.sort(key=lambda x: -x["bytes"])
    return out


def dir_tree(conn, path, depth=1):
    """目录下钻：返回 path 的直接子目录聚合 + 直系文件统计。

    path 为空/None 时返回根级（各盘符）聚合，作为下钻入口。
    [{name, path, is_dir, bytes, files}] 按字节倒序；单层最多 200 项。
    """
    p = rules.norm(path) if path else ""
    prefix = p if p.endswith("\\") else (p + "\\" if p else "")
    esc_prefix = prefix.replace("\\", "\\\\")

    rows = conn.execute(
        """SELECT path, is_dir, size FROM files WHERE path LIKE ? ESCAPE '\\'
           AND length(path) > ?""", (esc_prefix + "%", len(p))).fetchall()

    agg = {}
    direct_files = []
    for fp, is_dir, size in rows:
        fp = fp.replace("/", "\\")
        rest = fp[len(prefix):]
        if "\\" in rest:
            child = rest.split("\\", 1)[0]
            # 用原始大小写的 fp 切片做 path，避免下钻后面包屑显示成全小写
            d = agg.setdefault(child, {"name": child,
                                       "path": fp[:len(prefix) + len(child)],
                                       "is_dir": 1, "bytes": 0, "files": 0})
            d["bytes"] += size or 0
            if not is_dir:
                d["files"] += 1
        else:
            direct_files.append({"name": rest, "path": fp, "is_dir": bool(is_dir),
                                 "bytes": size or 0, "files": 1 if not is_dir else 0})
    items = sorted(agg.values(), key=lambda x: -x["bytes"]) + sorted(
        direct_files, key=lambda x: -x["bytes"])
    return items[:200]
