# -*- coding: utf-8 -*-
"""SQLite 在线备份 + 完整性校验 + 恢复演练（P1-5）。

要点：
- 用 sqlite3 的 backup API（不是文件拷贝）：WAL 模式下也能拿到一致快照；
- 每个库备份后立刻跑 `PRAGMA integrity_check` + 记录各表行数；
- 备份目录按 `YYYYMMDD_HHMMSS` 分代，保留最近 N 代；
- 恢复演练只把备份复制到临时文件校验并比对行数，不覆盖任何在线库。
"""
import json
import os
import shutil
import sqlite3
import tempfile
from datetime import datetime, timedelta, timezone

TZ = timezone(timedelta(hours=8))
BASE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(os.path.dirname(BASE))
BACKUP_ROOT = os.path.join(ROOT, "backups", "ops")
CONFIG_PATH = os.path.join(BASE, "ops_config.json")
DEFAULT_KEEP = 14
SKIP_DIRS = {".git", "node_modules", "__pycache__", ".venv", "venv", "backups",
             "dist", "build", ".idea", ".vscode"}


def now_iso():
    return datetime.now(TZ).isoformat(timespec="seconds")


def load_config():
    defaults = {"keep": DEFAULT_KEEP, "extra_db_dirs": [], "max_db_mb": 800}
    try:
        with open(CONFIG_PATH, "r", encoding="utf-8") as f:
            cfg = json.load(f) or {}
        merged = dict(defaults)
        merged.update(cfg)
        return merged
    except Exception:                                          # noqa: BLE001
        return defaults


def _skip(path):
    return any(part in SKIP_DIRS for part in path.split(os.sep))


def discover_dbs():
    """扫描工作台内的 data 目录 + 配置里的额外目录，返回 .db 路径列表。"""
    cfg = load_config()
    found = []
    for base, dirs, files in os.walk(ROOT):
        if _skip(base):
            dirs[:] = []
            continue
        dirs[:] = [d for d in dirs if d not in SKIP_DIRS]
        if os.path.basename(base) != "data":
            continue
        for name in files:
            if not name.endswith(".db"):
                continue
            path = os.path.join(base, name)
            if os.path.isfile(path) and os.path.getsize(path) > 0:
                found.append(os.path.abspath(path))
    for extra in cfg.get("extra_db_dirs") or []:
        if not os.path.isdir(extra):
            continue
        for name in os.listdir(extra):
            path = os.path.join(extra, name)
            if name.endswith(".db") and os.path.isfile(path) and os.path.getsize(path) > 0:
                found.append(os.path.abspath(path))
    # 去重且按路径排序，避免 scans 顺序变化导致 manifest 抖动
    return sorted(set(found))


def _rel(path):
    """相对工作台的展示路径；工作台外的库只显示文件名（不泄露绝对路径）。"""
    try:
        rel = os.path.relpath(path, ROOT)
        return rel.replace(os.sep, "/")
    except ValueError:
        return os.path.basename(path)


def _table_counts(conn):
    names = [r[0] for r in conn.execute(
        "SELECT name FROM sqlite_master WHERE type='table' "
        "AND name NOT LIKE 'sqlite_%'").fetchall()]
    rows = []
    for name in names:
        try:
            count = conn.execute('SELECT COUNT(*) FROM "%s"' % name.replace('"', '""')).fetchone()[0]
        except sqlite3.Error:
            count = -1
        rows.append({"name": name, "rows": count})
    return rows


def backup_one(src_path, dst_path):
    """在线备份单个 SQLite 库，返回校验结果。"""
    os.makedirs(os.path.dirname(dst_path), exist_ok=True)
    src = sqlite3.connect(src_path, timeout=15)
    dst = sqlite3.connect(dst_path)
    try:
        src.execute("PRAGMA wal_checkpoint(PASSIVE)")
    except sqlite3.Error:
        pass
    try:
        src.backup(dst)
        dst.execute("PRAGMA journal_mode=DELETE")
        integrity = dst.execute("PRAGMA integrity_check").fetchone()
        integrity_ok = bool(integrity and integrity[0] == "ok")
        tables = _table_counts(dst)
        size = os.path.getsize(dst_path)
        return {"ok": integrity_ok, "integrity": integrity[0] if integrity else "unknown",
                "bytes": size, "tables": tables, "error": ""}
    finally:
        dst.close()
        src.close()


def run_backup(label=""):
    """执行一次全量备份，返回 manifest；保留最近 N 代。"""
    cfg = load_config()
    keep = int(cfg.get("keep") or DEFAULT_KEEP)
    max_bytes = int(float(cfg.get("max_db_mb") or 800) * 1024 * 1024)
    stamp = datetime.now(TZ).strftime("%Y%m%d_%H%M%S")
    run_id = "bk_" + stamp
    run_dir = os.path.join(BACKUP_ROOT, stamp)
    manifest = {"id": run_id, "label": label or "manual", "started_at": now_iso(),
                "dir": run_dir, "dbs": [], "errors": [], "skipped": [],
                "total_bytes": 0, "finished_at": "", "ok": False}

    sources = discover_dbs()
    if not sources:
        manifest["errors"].append("没有发现可备份的数据库")
    for src in sources:
        if os.path.getsize(src) > max_bytes:
            manifest["skipped"].append("%s 超过单库上限（%.0f MB），已跳过"
                                       % (_rel(src), os.path.getsize(src) / 1048576))
            continue
        dst_name = _rel(src).replace("/", "__")
        dst = os.path.join(run_dir, dst_name)
        try:
            result = backup_one(src, dst)
            record = {"path": _rel(src), "file": dst_name, "bytes": result["bytes"],
                      "integrity": result["integrity"], "ok": result["ok"],
                      "tables": result["tables"]}
            if not result["ok"]:
                manifest["errors"].append("%s 完整性校验失败" % _rel(src))
            manifest["dbs"].append(record)
            manifest["total_bytes"] += result["bytes"]
        except Exception as exc:                                # noqa: BLE001
            manifest["errors"].append("%s: %s" % (_rel(src), str(exc)[:180]))

    os.makedirs(run_dir, exist_ok=True)
    manifest["finished_at"] = now_iso()
    manifest["ok"] = bool(manifest["dbs"]) and not manifest["errors"]
    manifest_path = os.path.join(run_dir, "manifest.json")
    _write_manifest(manifest_path, manifest)

    # P2-1：落盘后立刻回读做一次自动校验（与「写入时那次 integrity_check」独立，
    # 能顺带发现文件缺失、内容被截断、行数与 manifest 不一致）
    verify = auto_verify(run_dir, manifest)
    failed = [r["path"] for r in verify["results"] if not r.get("ok")]
    manifest["verified"] = verify["ok"]
    manifest["verify_summary"] = {"ok": verify["ok"], "checked": verify["checked"],
                                  "at": verify["at"], "failed": failed,
                                  "results": verify["results"]}
    if not verify["ok"]:
        manifest["ok"] = False
        manifest["errors"].append("自动校验失败：%s" % (
            "、".join(_rel_name(p) for p in failed) or "无可用备份文件"))
    _write_manifest(manifest_path, manifest)
    _prune(keep)
    return manifest


def _write_manifest(path, manifest):
    with open(path, "w", encoding="utf-8") as f:
        json.dump(manifest, f, ensure_ascii=False, indent=2)


def _rel_name(path):
    """错误信息里只放展示路径，但传入的可能是展示路径本身。"""
    return str(path or "")


def auto_verify(run_dir, manifest):
    """回读备份文件做 integrity_check，并与 manifest 记录的表行数比对。

    返回结果结构与 verify_backup 一致，可直接展示。
    """
    results = []
    for db in (manifest or {}).get("dbs") or []:
        path_label = db.get("path")
        target = os.path.join(run_dir, db.get("file") or "")
        if not os.path.isfile(target):
            results.append({"path": path_label, "ok": False, "error": "备份文件缺失"})
            continue
        try:
            conn = sqlite3.connect(target, timeout=10)
            try:
                integrity = conn.execute("PRAGMA integrity_check").fetchone()
                counts = {t["name"]: t["rows"] for t in _table_counts(conn)}
            finally:
                conn.close()
        except Exception as exc:                                # noqa: BLE001
            results.append({"path": path_label, "ok": False, "error": str(exc)[:180]})
            continue
        expected = {t.get("name"): t.get("rows") for t in (db.get("tables") or [])}
        problems = []
        if not integrity or integrity[0] != "ok":
            problems.append("integrity_check 未通过")
        for name, exp in expected.items():
            if isinstance(exp, int) and exp >= 0 and counts.get(name) != exp:
                problems.append("%s 备份 %s 行 / manifest %s 行"
                                % (name, counts.get(name, "缺"), exp))
        ok = not problems
        results.append({"path": path_label, "ok": ok,
                        "integrity": integrity[0] if integrity else "unknown",
                        "tables": len(counts),
                        "rows": sum(max(0, v) for v in counts.values()),
                        "mismatch": [p for p in problems if "integrity_check" not in p],
                        "error": "；".join(problems)})
    return {"ok": bool(results) and all(r.get("ok") for r in results),
            "checked": len(results), "at": now_iso(), "results": results}


def _prune(keep):
    """只保留最近 keep 代备份目录（按目录名时间序）。"""
    if not os.path.isdir(BACKUP_ROOT):
        return
    runs = sorted(d for d in os.listdir(BACKUP_ROOT)
                  if os.path.isdir(os.path.join(BACKUP_ROOT, d)) and d[:8].isdigit())
    for name in runs[:-keep] if keep > 0 else []:
        shutil.rmtree(os.path.join(BACKUP_ROOT, name), ignore_errors=True)


def list_backups(limit=20):
    if not os.path.isdir(BACKUP_ROOT):
        return []
    out = []
    for name in sorted(os.listdir(BACKUP_ROOT), reverse=True):
        path = os.path.join(BACKUP_ROOT, name)
        mf = os.path.join(path, "manifest.json")
        if not os.path.isdir(path) or not name[:8].isdigit():
            continue
        item = {"id": "bk_" + name, "dir": path, "files": [], "size": 0,
                "ok": False, "created_at": "", "errors": [],
                "verified": None, "verify_summary": None}
        if os.path.isfile(mf):
            try:
                with open(mf, "r", encoding="utf-8") as f:
                    data = json.load(f)
                item.update({"ok": data.get("ok"), "created_at": data.get("finished_at"),
                             "size": data.get("total_bytes") or 0,
                             "dbs": len(data.get("dbs") or []),
                             "errors": data.get("errors") or [],
                             "skipped": data.get("skipped") or [],
                             "label": data.get("label"),
                             "verified": data.get("verified"),
                             "verify_summary": data.get("verify_summary")})
            except Exception:                                  # noqa: BLE001
                item["errors"] = ["manifest 读取失败"]
        else:
            item["errors"] = ["缺少 manifest"]
        out.append(item)
        if len(out) >= int(limit):
            break
    return out


def backup_dir_size():
    total = 0
    if os.path.isdir(BACKUP_ROOT):
        for base, _dirs, files in os.walk(BACKUP_ROOT):
            for name in files:
                try:
                    total += os.path.getsize(os.path.join(base, name))
                except OSError:
                    pass
    return total


def verify_backup(run_id):
    """手工校验某代备份：逐库 integrity_check + 表行数（与自动校验同一套逻辑）。"""
    name = str(run_id or "").replace("bk_", "").strip()
    path = os.path.join(BACKUP_ROOT, name)
    mf = os.path.join(path, "manifest.json")
    if not os.path.isfile(mf):
        return {"ok": False, "error": "备份不存在或缺少 manifest"}
    with open(mf, "r", encoding="utf-8") as f:
        manifest = json.load(f)
    out = auto_verify(path, manifest)
    return {"ok": out["ok"], "id": run_id, "checked": out["checked"],
            "at": out["at"], "results": out["results"]}


def restore_drill(run_id):
    """恢复演练：把备份复制到临时目录，校验完整性并比对当前库行数。

    不覆盖在线库；只验证「备份可读、表可查、行数合理」。
    """
    name = str(run_id or "").replace("bk_", "").strip()
    path = os.path.join(BACKUP_ROOT, name)
    mf = os.path.join(path, "manifest.json")
    if not os.path.isfile(mf):
        return {"ok": False, "error": "备份不存在或缺少 manifest"}
    with open(mf, "r", encoding="utf-8") as f:
        manifest = json.load(f)
    results = []
    tmp_root = tempfile.mkdtemp(prefix="restore_drill_")
    try:
        for db in manifest.get("dbs") or []:
            src = os.path.join(path, db.get("file") or "")
            if not os.path.isfile(src):
                results.append({"path": db.get("path"), "ok": False,
                                "error": "备份文件缺失"})
                continue
            tmp = os.path.join(tmp_root, os.path.basename(src))
            shutil.copy2(src, tmp)
            try:
                conn = sqlite3.connect(tmp, timeout=10)
                integrity = conn.execute("PRAGMA integrity_check").fetchone()
                counts = _table_counts(conn)
                conn.close()
                current_rows = None
                live = os.path.join(ROOT, db.get("path") or "")
                if os.path.isfile(live):
                    lc = sqlite3.connect(live, timeout=10)
                    current_rows = sum(max(0, t["rows"])
                                       for t in _table_counts(lc))
                    lc.close()
                results.append({"path": db.get("path"),
                                "ok": integrity and integrity[0] == "ok",
                                "integrity": integrity[0] if integrity else "unknown",
                                "rows": sum(max(0, t["rows"]) for t in counts),
                                "live_rows": current_rows,
                                "note": "" if current_rows is None
                                else ("行数一致" if current_rows == sum(
                                    max(0, t["rows"]) for t in counts)
                                      else "当前库有新增，备份为旧快照")})
            except Exception as exc:                            # noqa: BLE001
                results.append({"path": db.get("path"), "ok": False,
                                "error": str(exc)[:180]})
    finally:
        shutil.rmtree(tmp_root, ignore_errors=True)
    ok = bool(results) and all(r.get("ok") for r in results)
    return {"ok": ok, "id": run_id, "checked": len(results), "results": results,
            "at": now_iso()}
