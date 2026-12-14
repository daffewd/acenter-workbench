# -*- coding: utf-8 -*-
"""精简诊断脚本：跳过 subscribe，直接测试 query_account_status 和 query_stock_asset。
每次 print 后立即 flush，确保日志完整。"""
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

# 自动 flush 的 print
def log(msg):
    print(msg)
    sys.stdout.flush()

def _watchdog(timeout):
    time.sleep(timeout)
    log("\n[watchdog] 超时 %ss，强制退出" % timeout)
    os._exit(1)

if __name__ == "__main__":
    log_path = os.path.join(os.path.dirname(os.path.abspath(__file__)), "qmt_diag2.log")
    sys.stdout = open(log_path, "w", encoding="utf-8")
    sys.stderr = sys.stdout

    threading.Thread(target=_watchdog, args=(20,), daemon=True).start()

    log("Python: %s" % sys.version)
    log("ACCOUNT_ID: %s" % ACCOUNT_ID)

    try:
        from xtquant import xttrader
        from xtquant.xttype import StockAccount
        log("[1] 导入 xtquant OK: %s" % xttrader.__file__)
    except Exception as e:
        log("[1] 导入失败: %s" % e)
        os._exit(1)

    try:
        path = os.path.join(QMT_PATH, "userdata_mini")
        log("[2] 使用路径: %s" % path)

        # 用不同的 session id 避免冲突
        t = xttrader.XtQuantTrader(path, 8888)
        log("[3] 创建 trader OK")

        t.start()
        log("[4] start OK")

        t.connect()
        log("[5] connect OK")

        # 等待连接建立
        log("[6] 等待 3 秒...")
        time.sleep(3)
        log("[6] 等待完成")

        # 直接查账户状态（不 subscribe）
        try:
            statuses = t.query_account_status()
            log("[7] query_account_status 返回: %s" % (statuses,))
            if statuses:
                for s in statuses:
                    log("    account_id=%s status=%s type=%s" % (
                        getattr(s, "account_id", ""),
                        getattr(s, "status", -1),
                        getattr(s, "account_type", 0),
                    ))
            else:
                log("[7] 返回空列表！xttrader 看不到任何账户")
        except Exception as e:
            log("[7] query_account_status 异常: %s" % e)
            log(traceback.format_exc())

        # 尝试 query_account_infos
        try:
            infos = t.query_account_infos()
            log("[8] query_account_infos 返回: %s" % (infos,))
            if infos:
                for info in infos:
                    log("    account_id=%s type=%s" % (
                        getattr(info, "account_id", ""),
                        getattr(info, "account_type", 0),
                    ))
        except Exception as e:
            log("[8] query_account_infos 异常: %s" % e)

        # 尝试用 account_id 查资金
        try:
            acc = StockAccount(ACCOUNT_ID, 'STOCK')
            log("[9] StockAccount 创建 OK: account_id=%s" % ACCOUNT_ID)
            asset = t.query_stock_asset(acc)
            log("[10] query_stock_asset 返回: %s" % (asset,))
            if asset:
                log("    cash=%s total=%s" % (
                    getattr(asset, "cash", None),
                    getattr(asset, "total_asset", None),
                ))
        except Exception as e:
            log("[10] query_stock_asset 异常: %s" % e)
            log(traceback.format_exc())

        # 尝试 subscribe（放在最后，如果卡住也不影响前面的诊断）
        try:
            _sub = getattr(t, "subscribe", None)
            if _sub:
                log("[11] 尝试 subscribe(%s)..." % ACCOUNT_ID)
                _sub(ACCOUNT_ID)
                log("[11] subscribe OK")
        except Exception as e:
            log("[11] subscribe 异常: %s" % e)

        try:
            t.stop()
            log("[12] stop OK")
        except Exception:
            pass

    except Exception as e:
        log("异常: %s" % e)
        log(traceback.format_exc())

    log("\n========== 诊断完成 ==========")
    sys.stdout.close()
    os._exit(0)
