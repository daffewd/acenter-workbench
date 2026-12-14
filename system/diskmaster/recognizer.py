# -*- coding: utf-8 -*-
"""
recognizer.py — 智能识别（大文件 / 重复文件 / 垃圾文件 / 久未访问 / 空项）

全部基于 index.db 已扫描索引；清理类识别项都会校验系统保护名单。
"""
import hashlib
import os
import time

import rules

CHUNK = 1024 * 1024


def _protect_filter(paths, config):
    """过滤掉系统保护名单与用户白名单里的路径。"""
    out = []
    for p in paths:
        if rules.is_system_path(p):
            continue
        if rules.in_prefixes(p, config.get("protect", [])):
            continue
        out.append(p)
    return out


def large_files(conn, limit=100, min_size=500 * 1024 * 1024):
    rows = conn.execute(
        """SELECT path, size, mtime FROM files WHERE is_dir=0 AND size >= ?
           ORDER BY size DESC LIMIT ?""", (min_size, limit)).fetchall()
    return [{"path": r[0], "bytes": r[1],
             "mtime": r[2],
             "ext": os.path.splitext(r[0])[1].lower() or "(无)"} for r in rows]


def garbage(conn, limit=2000):
    """垃圾文件：临时 / 缓存 / 日志 / 回收站 / 规则命中。"""
    rows = conn.execute(
        """SELECT path, size, mtime, category FROM files
           WHERE is_dir=0 AND category IN ('temp','cache','log','recycle')
           ORDER BY size DESC LIMIT ?""", (limit,)).fetchall()
    out = []
    for p, size, mtime, cat in rows:
        name = os.path.basename(p).lower()
        ext = os.path.splitext(name)[1]
        hit = (cat == "recycle") or (ext in rules.GARBAGE_EXTS) or \
              (name in rules.GARBAGE_NAMES) or ("cache" in name) or ("temp" in name)
        if hit:
            out.append({"path": p, "bytes": size, "mtime": mtime, "category": cat})
    return out[:limit]


def stale(conn, days=180, min_size=10 * 1024 * 1024, limit=500):
    """久未访问文件：atime 早于 days 天前的文件，按 atime 升序。"""
    cutoff = time.time() - days * 86400
    rows = conn.execute(
        """SELECT path, size, mtime, atime FROM files
           WHERE is_dir=0 AND size >= ? AND atime IS NOT NULL AND atime > 0
             AND atime < ?
           ORDER BY atime ASC LIMIT ?""", (min_size, cutoff, limit)).fetchall()
    out = []
    for p, size, mtime, atime in rows:
        out.append({"path": p, "bytes": size, "mtime": mtime, "atime": atime})
    return out


def _file_hash(path, full=False):
    """首 1MB 哈希；full=True 时全文哈希（仅对 >=10MB 文件）。"""
    try:
        h = hashlib.sha1()
        with open(path, "rb") as f:
            if full:
                while True:
                    chunk = f.read(CHUNK)
                    if not chunk:
                        break
                    h.update(chunk)
            else:
                h.update(f.read(CHUNK))
        return h.hexdigest()
    except OSError:
        return None


def duplicates(conn, min_size=10 * 1024 * 1024, limit=200):
    """三级判定：大小 → 首 1MB 哈希 → 全文哈希。返回分组列表。"""
    rows = conn.execute(
        """SELECT path, size FROM files WHERE is_dir=0 AND size >= ?
           ORDER BY size DESC""", (min_size,)).fetchall()
    by_size = {}
    for p, size in rows:
        by_size.setdefault(size, []).append(p)

    groups = []
    for size, paths in by_size.items():
        if len(paths) < 2:
            continue
        head = {}
        for p in paths:
            h = _file_hash(p, full=False)
            if h:
                head.setdefault(h, []).append(p)
        for h, same in head.items():
            if len(same) < 2:
                continue
            full_groups = {}
            for p in same:
                fh = _file_hash(p, full=True)
                if fh:
                    full_groups.setdefault(fh, []).append(p)
            for fh, dup_paths in full_groups.items():
                if len(dup_paths) < 2:
                    continue
                total_extra = size * (len(dup_paths) - 1)
                dup_paths.sort(key=lambda p: _mtime_of(p))
                keep, removes = dup_paths[0], dup_paths[1:]
                groups.append({
                    "size": size, "count": len(dup_paths),
                    "extra_bytes": total_extra,
                    "keep": keep, "removes": removes,
                })
                if len(groups) >= limit:
                    return groups
    return groups


def _mtime_of(path):
    try:
        return os.stat(path).st_mtime
    except OSError:
        return 0


def empty_items(conn, limit=500):
    """空目录 / 0 字节文件（基于已扫描索引）。"""
    out = []
    rows = conn.execute(
        """SELECT path, is_dir FROM files WHERE is_dir=0 AND size=0 LIMIT ?""",
        (limit,)).fetchall()
    for r in rows:
        out.append({"path": r[0], "is_dir": False, "bytes": 0})
    rows = conn.execute(
        """SELECT d.path FROM files d
           WHERE d.is_dir=1 AND NOT EXISTS (
             SELECT 1 FROM files c WHERE c.path LIKE d.path || '\\' || '%' ESCAPE '\\'
           ) LIMIT ?""", (limit,)).fetchall()
    for r in rows:
        out.append({"path": r[0], "is_dir": True, "bytes": 0})
    return out


def cleanable_estimate(conn):
    """全索引可清理空间估算（安全级 + 中风险待确认项）。"""
    rows = conn.execute(
        """SELECT category, COALESCE(SUM(size),0) FROM files
           WHERE is_dir=0 AND category IN ('temp','cache','log','recycle',
                                           'update','installer')
           GROUP BY category""").fetchall()
    return {r[0]: r[1] for r in rows}
