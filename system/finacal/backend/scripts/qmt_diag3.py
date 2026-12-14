# -*- coding: utf-8 -*-
"""全面诊断：测试 userdata 和 userdata_mini 两个路径。"""
import sys
import os
import threading
import time
import traceback

QMT_SITE = r"D:\国金QMT交易端模拟\bin.x64\Lib\site-packages"
if QMT_SITE not in sys.path:
    sys.path.insert(0, QMT_SITE)

QMT_PATH = r"D:\国金QMT交易端模拟"
ACCOUNT_ID = "39134967"

def log(msg):
    print(msg)
    sys.stdout.flush()

def _watchdog(timeout):
    time.sleep(timeout)
    log("\n[watchdog] 超时 %ss，强制退出" % timeout)
    os._exit(1)

def test_path(path_name, path, session_id):
    log("\n========== 测试路径: %s (session=%s) ==========" % (path, session_id))
    try:
        from xtquant import xttrader
        from xtquant.xttype import StockAccount

        t = xttrader.XtQuantTrader(path, session_id)
        log("[1] 创建 trader OK")
        t.start()
        log("[2] start OK")
        t.connect()
        log("[3] connect OK")
        log("[4] 等待 3 秒...")
        time.sleep(3)

        # 查账户状态
        try:
            statuses = t.query_account_status()
            log("[5] query_account_status: %s 条" % (len(statuses) if statuses else 0))
            if statuses:
                for s in statuses:
                    log("    account_id=%s status=%s type=%s" % (
                        getattr(s, "account_id", ""),
                        getattr(s, "status", -1),
                        getattr(s, "account_type", 0),
                    ))
        except Exception as e:
            log("[5] 异常: %s" % e)

        # 查账户信息
        try:
            infos = t.query_account_infos()
            log("[6] query_account_infos: %s 条" % (len(infos) if infos else 0))
            if infos:
                for info in infos:
                    log("    account_id=%s type=%s" % (
                        getattr(info, "account_id", ""),
                        getattr(info, "account_type", 0),
                    ))
        except Exception as e:
            log("[6] 异常: %s" % e)

        # 查资金
        try:
            acc = StockAccount(ACCOUNT_ID, 'STOCK')
            asset = t.query_stock_asset(acc)
            log("[7] query_stock_asset: %s" % (asset,))
            if asset:
                log("    cash=%s total=%s" % (
                    getattr(asset, "cash", None),
                    getattr(asset, "total_asset", None),
                ))
        except Exception as e:
            log("[7] 异常: %s" % e)

        try:
            t.stop()
            log("[8] stop OK")
        except Exception:
            pass
    except Exception as e:
        log("路径 %s 失败: %s" % (path, e))
        log(traceback.format_exc())


if __name__ == "__main__":
    log_path = os.path.join(os.path.dirname(os.path.abspath(__file__)), "qmt_diag3.log")
    sys.stdout = open(log_path, "w", encoding="utf-8")
    sys.stderr = sys.stdout

    threading.Thread(target=_watchdog, args=(40,), daemon=True).start()

    log("Python: %s" % sys.version)
    log("ACCOUNT_ID: %s" % ACCOUNT_ID)
    log("时间: %s" % time.strftime("%Y-%m-%d %H:%M:%S"))

    # 检查 userdata 目录
    for d in ["userdata", "userdata_mini"]:
        full = os.path.join(QMT_PATH, d)
        log("\n目录 %s 存在=%s" % (full, os.path.isdir(full)))
        if os.path.isdir(full):
            users_dir = os.path.join(full, "users")
            if os.path.isdir(users_dir):
                log("  users/ 子目录: %s" % os.listdir(users_dir))

    # 测试 userdata_mini
    test_path("userdata_mini", os.path.join(QMT_PATH, "userdata_mini"), 7777)

    # 测试 userdata
    test_path("userdata", os.path.join(QMT_PATH, "userdata"), 7778)

    log("\n========== 全部完成 ==========")
    sys.stdout.close()
    os._exit(0)
