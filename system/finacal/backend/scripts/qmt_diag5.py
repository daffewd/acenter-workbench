# -*- coding: utf-8 -*-
"""快速测试：xtdata 是否可用 + xttrader connect 返回值含义。"""
import sys
import os
import time

QMT_SITE = r"D:\国金QMT交易端模拟\bin.x64\Lib\site-packages"
if QMT_SITE not in sys.path:
    sys.path.insert(0, QMT_SITE)

def log(msg):
    print(msg)
    sys.stdout.flush()

if __name__ == "__main__":
    log_path = os.path.join(os.path.dirname(os.path.abspath(__file__)), "qmt_diag5.log")
    sys.stdout = open(log_path, "w", encoding="utf-8")
    sys.stderr = sys.stdout

    log("时间: %s" % time.strftime("%Y-%m-%d %H:%M:%S"))

    # 测试1：xtdata 是否可用（不需要 connect）
    try:
        from xtquant import xtdata
        log("[1] xtdata 导入 OK")
        # 试获取茅台实时行情
        xtdata.subscribe_quote(["600519.SH"])
        time.sleep(1)
        data = xtdata.get_full_tick(["600519.SH"])
        if data:
            log("[2] xtdata 行情获取 OK: %s" % str(data)[:200])
        else:
            log("[2] xtdata 行情获取返回空")
    except Exception as e:
        log("[1-2] xtdata 失败: %s" % e)

    # 测试2：xttrader connect 返回值
    try:
        from xtquant import xttrader
        from xtquant.xttype import StockAccount

        path = os.path.join(r"D:\国金QMT交易端模拟", "userdata_mini")
        t = xttrader.XtQuantTrader(path, 9999)
        t.start()
        ret = t.connect()
        log("[3] connect 返回: %s (0=成功, -1=失败)" % ret)
        log("    self.connected = %s" % t.connected)

        # 等待更长时间
        time.sleep(5)

        # 再查一次
        statuses = t.query_account_status()
        log("[4] query_account_status: %s" % (statuses,))

        # 尝试 connect 多次
        for i in range(3):
            ret = t.connect()
            log("[5.%s] connect 第%s次返回: %s" % (i+1, i+1, ret))
            if ret == 0:
                break
            time.sleep(2)

        time.sleep(2)
        statuses = t.query_account_status()
        log("[6] 最终 query_account_status: %s" % (statuses,))

        t.stop()
    except Exception as e:
        import traceback
        log("异常: %s" % e)
        log(traceback.format_exc())

    log("\n完成")
    sys.stdout.close()
    os._exit(0)
