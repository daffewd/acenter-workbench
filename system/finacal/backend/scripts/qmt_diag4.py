# -*- coding: utf-8 -*-
"""回调诊断：注册完整回调，等待 on_account_status 事件。"""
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

_events = []
_events_lock = threading.Lock()

def log(msg):
    print(msg)
    sys.stdout.flush()

def _watchdog(timeout):
    time.sleep(timeout)
    log("\n[watchdog] 超时 %ss，强制退出" % timeout)
    os._exit(1)

if __name__ == "__main__":
    log_path = os.path.join(os.path.dirname(os.path.abspath(__file__)), "qmt_diag4.log")
    sys.stdout = open(log_path, "w", encoding="utf-8")
    sys.stderr = sys.stdout

    threading.Thread(target=_watchdog, args=(30,), daemon=True).start()

    log("Python: %s" % sys.version)
    log("ACCOUNT_ID: %s" % ACCOUNT_ID)
    log("时间: %s" % time.strftime("%Y-%m-%d %H:%M:%S"))

    try:
        from xtquant import xttrader
        from xtquant.xttype import StockAccount
        log("[1] 导入 OK")
    except Exception as e:
        log("[1] 导入失败: %s" % e)
        os._exit(1)

    # 回调类
    class MyCallback:
        def on_disconnected(self):
            log("[回调] on_disconnected")
        def on_stock_order(self, order):
            log("[回调] on_stock_order")
        def on_stock_trade(self, trade):
            log("[回调] on_stock_trade")
        def on_stock_position(self, position):
            log("[回调] on_stock_position")
        def on_order_error(self, order_error):
            log("[回调] on_order_error: %s" % order_error)
        def on_cancel_error(self, cancel_error):
            log("[回调] on_cancel_error")
        def on_account_status(self, status):
            aid = getattr(status, "account_id", "")
            st = getattr(status, "status", -1)
            log("[回调] on_account_status: account_id=%s status=%s" % (aid, st))
            with _events_lock:
                _events.append(("account_status", aid, st))
        def on_stock_position_async(self, position):
            log("[回调] on_stock_position_async")

    try:
        path = os.path.join(QMT_PATH, "userdata_mini")
        log("[2] 路径: %s" % path)

        t = xttrader.XtQuantTrader(path, 6666)
        log("[3] 创建 trader OK")

        cb = MyCallback()
        t.register_callback(cb)
        log("[4] register_callback OK")

        t.start()
        log("[5] start OK")

        ret = t.connect()
        log("[6] connect 返回: %s" % ret)

        log("[7] 等待 10 秒，观察回调...")
        time.sleep(10)
        log("[7] 等待完成")

        # 查账户状态
        try:
            statuses = t.query_account_status()
            log("[8] query_account_status: %s 条" % (len(statuses) if statuses else 0))
            if statuses:
                for s in statuses:
                    log("    account_id=%s status=%s type=%s" % (
                        getattr(s, "account_id", ""),
                        getattr(s, "status", -1),
                        getattr(s, "account_type", 0),
                    ))
        except Exception as e:
            log("[8] 异常: %s" % e)

        # 查资金
        try:
            acc = StockAccount(ACCOUNT_ID, 'STOCK')
            for i in range(3):
                asset = t.query_stock_asset(acc)
                if asset:
                    log("[9] query_stock_asset (第%s次): cash=%s total=%s" % (
                        i+1,
                        getattr(asset, "cash", None),
                        getattr(asset, "total_asset", None),
                    ))
                    break
                log("[9] query_stock_asset (第%s次): None" % (i+1))
                time.sleep(1)
        except Exception as e:
            log("[9] 异常: %s" % e)

        # 事件汇总
        with _events_lock:
            log("[10] 收到回调事件: %s 条" % len(_events))
            for ev in _events:
                log("    %s" % (ev,))

        try:
            t.stop()
            log("[11] stop OK")
        except Exception:
            pass

    except Exception as e:
        log("异常: %s" % e)
        log(traceback.format_exc())

    log("\n========== 完成 ==========")
    sys.stdout.close()
    os._exit(0)
