# -*- coding: utf-8 -*-
"""
scanner.py — 扫描引擎（后台线程 + 增量缓存）

- 全量模式：逐目录扫描并重建索引；
- 增量模式：目录指纹（mtime + 子项数）未变的子树直接跳过，保留已有索引；
  变化目录只更新【直接子文件】，子目录索引由子目录自身递归处理，
  避免父目录重扫误删未变化子目录的索引；
- 符号链接 / Junction 一律不跟随（防死循环）；
- 无权限目录自动跳过并计数；
- 进度（已扫文件 / 字节 / 速度 / 跳过数）线程安全，供前端轮询。
"""
import os
import threading
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from queue import Queue, Empty

import classifier
import rules

SCAN_WORKERS = 6     # 并行扫描线程数（每个线程处理一个目录，任务队列自动分发）


class Scanner:
    def __init__(self, db, config_getter):
        self.db = db
        self.config_getter = config_getter
        self._lock = threading.Lock()
        self._run_start = 0.0
        self._state = {
            "running": False,
            "cancel": False,
            "drives": [],
            "mode": "full",
            "stage": "idle",          # idle / scanning / done / cancelled
            "files_scanned": 0,
            "bytes_scanned": 0,
            "dirs_scanned": 0,
            "skipped": 0,
            "speed": 0,
            "elapsed": 0,
            "eta_sec": None,
            "expected_files": 0,       # 上次扫描的总文件数，用于粗估剩余时间
            "started_at": 0,
            "drives_done": [],
            "error": None,
        }
        self._run_ids = {}

    # ------------------------------------------------------------ 状态
    def status(self):
        with self._lock:
            return dict(self._state)

    def start(self, drives, mode="incremental"):
        with self._lock:
            if self._state["running"]:
                return {"ok": False, "error": "已有扫描在进行中"}
            self._run_start = time.time()
            self._state.update({
                "running": True, "cancel": False, "drives": list(drives),
                "mode": mode, "stage": "scanning", "files_scanned": 0,
                "bytes_scanned": 0, "dirs_scanned": 0, "skipped": 0, "speed": 0, "elapsed": 0,
                "eta_sec": None, "started_at": self._run_start, "drives_done": [],
                "error": None, "expected_files": 0,
            })
        t = threading.Thread(target=self._run_all, daemon=True)
        t.start()
        return {"ok": True}

    def cancel(self):
        with self._lock:
            self._state["cancel"] = True
        return {"ok": True}

    # ------------------------------------------------------------ 内部
    def _run_all(self):
        with self._lock:
            drives = list(self._state["drives"])
            mode = self._state["mode"]
        started_at = self._state["started_at"]
        try:
            with ThreadPoolExecutor(max_workers=min(4, len(drives) or 1)) as pool:
                futures = {pool.submit(self._scan_drive, d, mode): d for d in drives}
                for fut in as_completed(futures):
                    d = futures[fut]
                    try:
                        fut.result()
                        with self._lock:
                            self._state["drives_done"].append(d)
                    except Exception as e:  # noqa: BLE001
                        with self._lock:
                            self._state["error"] = "%s: %s" % (d, e)
        finally:
            with self._lock:
                self._state["stage"] = "done" if not self._state["cancel"] else "cancelled"
                self._state["running"] = False
                self._state["elapsed"] = round(time.time() - started_at, 1)
            self._snapshot()

    def _scan_drive(self, root, mode):
        """扫描单个盘（根目录为 'C:\\' 或任意目录）。"""
        root = os.path.normpath(root).rstrip("\\/") + "\\"
        run_id = self.db.record_run(
            root, mode, self._run_start, 0, 0, 0)
        last = self.db.last_run(root)
        if last and last.get("files_scanned"):
            with self._lock:
                self._state["expected_files"] += last["files_scanned"]
        try:
            self._parallel_walk(root, mode)
            with self._lock:
                st = self._state
                files, bytes_, skipped = st["files_scanned"], st["bytes_scanned"], st["skipped"]
            self.db.finish_run(run_id, files, bytes_, skipped)
        except Exception as e:  # noqa: BLE001
            with self._lock:
                self._state["error"] = "%s: %s" % (root, e)
            self.db.finish_run(run_id, 0, 0, 0)

    def _parallel_walk(self, root, mode):
        """工作队列并行扫描。

        原来按「顶层目录」静态切分，遇到 WinSxS 这种一个目录下几十万个子目录的
        结构就退化成单线程（实测扫描后期只剩 2 个文件/秒）。改成队列后，
        任何一级目录都会变成新任务，自动分给空闲线程。
        """
        q = Queue()
        pending = [1]                     # 已入队但还没处理完的目录数
        cond = threading.Condition()
        q.put(root)

        def enqueue(path):
            with cond:
                pending[0] += 1
            q.put(path)

        def finish_one():
            with cond:
                pending[0] -= 1
                if pending[0] <= 0:
                    cond.notify_all()

        def worker():
            conn = self.db.conn_index()
            try:
                while True:
                    with cond:
                        if pending[0] <= 0:
                            return
                    try:
                        path = q.get(timeout=0.5)
                    except Empty:
                        continue
                    try:
                        self._walk_dir(conn, path, mode, enqueue)
                    except Exception:  # noqa: BLE001 — 单目录异常不影响整体
                        pass
                    finally:
                        finish_one()
            finally:
                conn.close()

        with ThreadPoolExecutor(max_workers=self._workers()) as pool:
            for fut in [pool.submit(worker) for _ in range(self._workers())]:
                try:
                    fut.result()
                except Exception:  # noqa: BLE001
                    pass

    def _workers(self):
        """单盘线程数：多盘同时扫时按盘数摊分，避免几十个线程一起写同一个库。"""
        with self._lock:
            n = len(self._state["drives"]) or 1
        return max(2, SCAN_WORKERS // n)

    def _walk_dir(self, conn, dirpath, mode, enqueue):
        """处理单个目录：写本目录【直接子文件】索引，子目录交给队列。"""
        if self._cancelled():
            return
        try:
            entries = list(os.scandir(dirpath))
        except OSError:
            with self._lock:
                self._state["skipped"] += 1
            return
        try:
            st = os.stat(dirpath)
        except OSError:
            return
        fp = (st.st_mtime, len(entries))

        # 增量：目录指纹未变 → 整树跳过（保留该子树全部索引）
        if mode == "incremental":
            old = self.db.get_dir(conn, dirpath)
            if old is not None and (old[0], old[1]) == fp:
                return

        cfg = self.config_getter()
        user_home = os.path.expanduser("~")
        scanned = 0
        rows = []

        for e in entries:
            try:
                if e.is_dir(follow_symlinks=False):
                    # 真实目录：交给队列（内部决定重扫或跳过）；junction/symlink 不跟随
                    enqueue(e.path)
                    continue
                st2 = e.stat()
                size, mtime, atime = st2.st_size, st2.st_mtime, st2.st_atime
                cat = classifier.classify(e.path, size, False, cfg, user_home)
                rows.append((e.path, size, mtime, atime, 0, cat, "", self._run_start))
                scanned += 1
            except OSError:
                with self._lock:
                    self._state["skipped"] += 1

        # 批量写入：整目录一次 executemany，代替逐文件 execute
        try:
            self.db.upsert_files(conn, rows)
        except Exception:
            for row in rows:
                try:
                    self.db.upsert_file(conn, row)
                except Exception:
                    pass
        self._count(scanned, sum(r[1] for r in rows))

        # 清理本目录【直接子文件】中已消失的项（子目录索引各自管理）
        try:
            self.db.delete_stale_direct(conn, dirpath, self._run_start)
            self.db.upsert_dir(conn, dirpath, fp[0], fp[1])
            conn.commit()
        except Exception:
            pass
        self._count(0, 0, 1)

    def _count(self, files, bytes_, dirs=0):
        """累计进度。原来每个文件都查一次 last_run 算 ETA，百万文件就是百万次 SQL——
        改成扫描开始时查一次，这里只做加法。"""
        with self._lock:
            st = self._state
            st["files_scanned"] += files
            st["bytes_scanned"] += bytes_
            st["dirs_scanned"] += dirs
            run_s = time.time() - st["started_at"]
            if run_s > 2:
                # 速度按「文件 + 目录」算：WinSxS 这种只有目录没有文件的区域也能看出进度
                st["speed"] = round((st["files_scanned"] + st["dirs_scanned"]) / run_s, 1)
            expected = st.get("expected_files") or 0
            if expected and st["speed"]:
                st["eta_sec"] = int(max(0, expected - st["files_scanned"]) / max(st["speed"], 0.1))

    def _cancelled(self):
        with self._lock:
            return self._state["cancel"]

    def _snapshot(self):
        """扫描结束后更新每日快照（cleanable 估算），按实际扫描的盘记录。"""
        cfg = self.config_getter()
        with self._lock:
            scan_drives = list(self._state["drives"])
        if not scan_drives:
            return

        def root_of(d):
            d = os.path.normpath(d).rstrip("\\/")
            if len(d) >= 2 and d[1] == ":":
                return d[:2] + "\\"
            return d + "\\"

        est_by_drive = {}
        conn_i = self.db.conn_index()
        try:
            for d in scan_drives:
                p = root_of(d)
                q = p.replace("\\", "\\\\")
                rows = conn_i.execute(
                    """SELECT COALESCE(SUM(size),0) FROM files WHERE is_dir=0
                       AND path LIKE ? ESCAPE '\\' AND category IN
                       ('temp','cache','log','recycle')""", (q + "%",)).fetchone()
                est_by_drive[p] = rows[0] or 0
        finally:
            conn_i.close()
        from win_api import list_drives
        today = time.strftime("%Y-%m-%d")
        for d in list_drives():
            if d["root"] in est_by_drive:
                self.db.upsert_snapshot(today, d["root"], d["total"], d["used"],
                                        d["free"], est_by_drive.get(d["root"], 0))
