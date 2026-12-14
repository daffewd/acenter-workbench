# -*- coding: utf-8 -*-
"""最小化 connect 测试：验证 QMT 客户端 IPC 当前是否可用。"""
import sys, os, time

QMT_SITE = r"D:\国金QMT交易端模拟\bin.x64\Lib\site-packages"
if QMT_SITE not in sys.path:
    sys.path.insert(0, QMT_SITE)

LOG = os.path.join(os.path.dirname(os.path.abspath(__file__)), "qmt_diag_quick.log")
def log(msg):
    with open(LOG, "a", encoding="utf-8") as f:
        f.write("[%s] %s\n" % (time.strftime("%H:%M:%S"), msg))
    print(msg)

# 清理环境变量
for bad in ("PYTHONUTF8", "PYTHONIOENCODING"):
    os.environ.pop(bad, None)

try:
    from xtquant import xttrader
    from xtquant.xttype import StockAccount
except Exception as e:
    log("import 失败: %s" % e)
    sys.exit(1)

SESSION_ID = 88888
path = r"D:\国金QMT交易端模拟\userdata_mini"
log("Python: %s, SESSION_ID=%s, path=%s" % (sys.version.split()[0], SESSION_ID, path))
log("env PYTHONUTF8=%r PYTHONIOENCODING=%r" % (os.environ.get("PYTHONUTF8"), os.environ.get("PYTHONIOENCODING")))

try:
    trader = xttrader.XtQuantTrader(path, SESSION_ID)
    trader.start()
    log("start OK")
    ret = trader.connect()
    log("connect 返回: %s" % ret)
    if ret == 0:
        time.sleep(2)
        statuses = trader.query_account_status() or []
        log("account_status: %d 条" % len(statuses))
        for s in statuses:
            log("  account_id=%s status=%s" % (getattr(s,'account_id',''), getattr(s,'status','')))
        # 尝试查资金
        if statuses:
            aid = getattr(statuses[0], 'account_id', '')
            if aid:
                acc = StockAccount(aid, 'STOCK')
                asset = trader.query_stock_asset(acc)
                log("asset: %s" % asset)
        trader.stop()
        log("完成-成功")
    else:
        log("完成-失败")
        trader.stop()
except Exception as e:
    import traceback
    log("异常: %s" % traceback.format_exc())
