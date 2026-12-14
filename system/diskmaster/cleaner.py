# -*- coding: utf-8 -*-
"""
cleaner.py — 清理引擎（预览 / 执行 / 保护 / 历史）

- preview：与 execute 同一套保护判定，保证预览数字与实际一致；
- execute：默认移入回收站（可撤销），可切换直接删除；
- 系统保护名单 / 用户白名单 / 占用中文件自动跳过；
- 单次清理写入 clean_history。
"""
import os
import shutil
import time
from concurrent.futures import ThreadPoolExecutor

import rules
import win_api

SIZE_WORKERS = 8


def _sizes_parallel(paths):
    """并行测量多个路径体积（A 档往往有一个 10GB 级大目录，串行会被它拖住）。"""
    if not paths:
        return {}
    if len(paths) == 1:
        return {paths[0]: _size_of(paths[0])}
    with ThreadPoolExecutor(max_workers=min(SIZE_WORKERS, len(paths))) as pool:
        got = list(pool.map(_size_of, paths))
    return dict(zip(paths, got))


def _protect_check(paths, config, allow_system=None):
    """返回 (pass_list, blocked_list)。

    allow_system: 显式放行清单（审计中标记 allow_protected 的目标），
    可越过系统黑名单，但仍受用户白名单约束。
    """
    allow = list(allow_system or [])
    ok, blocked = [], []
    for p in paths:
        if rules.in_prefixes(p, config.get("protect", [])):
            blocked.append({"path": p, "reason": "用户白名单"})
            continue
        if rules.is_system_path(p) and not rules.in_prefixes(p, allow):
            blocked.append({"path": p, "reason": "系统保护目录"})
            continue
        ok.append(p)
    return ok, blocked


def _size_of(path):
    """返回路径体积。目录用 scandir 递归：复用目录枚举里的大小，省掉每文件一次 stat。"""
    try:
        if os.path.isfile(path):
            return os.path.getsize(path)
        total = 0
        stack = [path]
        while stack:
            try:
                with os.scandir(stack.pop()) as it:
                    for e in it:
                        try:
                            if e.is_dir(follow_symlinks=False):
                                stack.append(e.path)
                            elif e.is_file(follow_symlinks=False):
                                total += e.stat(follow_symlinks=False).st_size
                        except OSError:
                            pass
            except OSError:
                pass
        return total
    except OSError:
        return 0


def preview(paths, config, allow_system=None):
    """清理预览：将释放空间 / 涉及项数（与执行同一保护判定）。"""
    ok, blocked = _protect_check(paths, config, allow_system)
    exist, missing = [], []
    for p in ok:
        (exist if os.path.exists(p) else missing).append(p)
    total = sum(_sizes_parallel(exist).values())
    return {
        "ok": True,
        "items": len(exist),
        "bytes": total,
        "blocked": blocked,
        "missing": [{"path": p, "reason": "不存在"} for p in missing],
    }


def execute(paths, config, mode="recycle", category="其他", allow_system=None,
            progress=None, batch_size=8):
    """执行清理。mode: recycle（默认，可撤销）| delete（直接删除）。

    progress: 可选回调，每处理完一批就回调一次真实进度（用于前端进度条）：
        {"stage": "measuring|cleaning", "total", "processed", "done",
         "failed", "freed_bytes", "current"}
    batch_size: 移入回收站时每批多少个（SHFileOperationW 按批调用才能报进度）。
    """
    ok, blocked = _protect_check(paths, config, allow_system)
    exist = [p for p in ok if os.path.exists(p)]
    missing = [{"path": p, "reason": "不存在"} for p in ok if not os.path.exists(p)]
    # 回收站模式必须先量（进了回收站就没法再量）；直删模式边删边累计，省一遍全量遍历
    sizes = _sizes_parallel(exist) if mode != "delete" else {}
    freed_now = [0]

    def _freed():
        if mode == "delete":
            return freed_now[0]
        return sum(sizes.get(p, 0) for p in done)

    def _report(stage, last=""):
        if not progress:
            return
        try:
            progress({
                "stage": stage,
                "total": len(exist),
                "processed": len(done) + len(failed),
                "done": len(done),
                "failed": len(failed),
                "freed_bytes": _freed(),
                "current": last,
            })
        except Exception:  # noqa: BLE001 — 进度回调失败不能影响清理本身
            pass

    done, failed = [], []
    _report("cleaning")
    if mode == "recycle":
        step = max(1, int(batch_size or 8))
        for i in range(0, len(exist), step):
            chunk = exist[i:i + step]
            res = win_api.recycle_paths(chunk)
            done.extend(res["ok"])
            failed.extend(res["fail"])
            _report("cleaning", chunk[-1] if chunk else "")
    else:
        for p in exist:
            got, leftover = _remove_counting(p)
            freed_now[0] += got
            if leftover:
                failed.append({"path": p, "reason": "部分文件被占用，已跳过"})
            else:
                done.append(p)
            _report("cleaning", p)

    freed = _freed()
    _report("done")
    return {
        "ok": True,
        "mode": mode,
        "done": done,
        "failed": failed,
        "blocked": blocked,
        "missing": missing,
        "freed_bytes": freed,
        "freed_items": len(done),
        "summary": {
            "category": category, "count": len(exist),
            "bytes": freed, "mode": mode,
            "ok_n": len(done), "fail_n": len(failed),
        },
    }


def _remove_counting(path):
    """直接删除并返回释放字节数：边删边累计，省掉删除前的一遍全量测量。

    与 shutil.rmtree 的差别：单个文件被占用时跳过继续删，不整体放弃，
    这样已删掉的部分空间也是真的释放了。返回 (freed_bytes, leftover)。
    """
    if not os.path.isdir(path) or os.path.islink(path):
        try:
            size = os.path.getsize(path)
            os.remove(path)
            return size, False
        except OSError:
            return 0, True
    total = 0
    for root, _dirs, files in os.walk(path, topdown=False):
        for f in files:
            fp = os.path.join(root, f)
            try:
                size = os.path.getsize(fp)
                os.remove(fp)
                total += size
            except OSError:
                pass
        try:
            os.rmdir(root)
        except OSError:
            pass
    return total, os.path.exists(path)


def _fixed_roots(roots=None):
    """默认只统计本地固定盘，避免 root=None 时扫描可移动/网络盘导致长时间卡住。"""
    if roots:
        return list(roots)
    return [d["root"] for d in win_api.list_drives() if d["type"] == "fixed"]


def recycle_bin_info(roots=None):
    """回收站当前占用（用于提示「清空后才会真正释放空间」）。"""
    total_b, total_i, per = 0, 0, {}
    for r in _fixed_roots(roots):
        info = win_api.recycle_bin_info(r)
        per[r] = info
        total_b += info["bytes"]
        total_i += info["items"]
    return {"bytes": total_b, "items": total_i, "drives": per}


def empty_recycle_bin(roots=None):
    """清空回收站，返回实际释放字节数（不可撤销）。"""
    rs = _fixed_roots(roots)
    before = recycle_bin_info(rs)
    rets = {r: win_api.empty_recycle_bin(r) for r in rs}
    ok = all(v == 0 for v in rets.values())
    return {
        "ok": ok,
        "ret": rets,
        "freed_bytes": before["bytes"] if ok else 0,
        "items": before["items"] if ok else 0,
    }


def record_history(db, summary):
    db.add_clean_record(
        at=time.strftime("%Y-%m-%d %H:%M:%S"),
        category=summary["category"],
        count=summary["count"],
        bytes_=summary["bytes"],
        mode=summary["mode"],
        ok_n=summary["ok_n"],
        fail_n=summary["fail_n"],
    )
