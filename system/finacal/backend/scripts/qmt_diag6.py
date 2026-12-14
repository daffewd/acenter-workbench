# -*- coding: utf-8 -*-
"""完整账户信息测试。"""
import sys
import os
import time

QMT_SITE = r"D:\国金QMT交易端模拟\bin.x64\Lib\site-packages"
if QMT_SITE not in sys.path:
    sys.path.insert(0, QMT_SITE)

ACCOUNT_ID = "39134967"

def log(msg):
    print(msg)
    sys.stdout.flush()

if __name__ == "__main__":
    log_path = os.path.join(os.path.dirname(os.path.abspath(__file__)), "qmt_diag6.log")
    sys.stdout = open(log_path, "w", encoding="utf-8")
    sys.stderr = sys.stdout

    log("时间: %s" % time.strftime("%Y-%m-%d %H:%M:%S"))
    log("ACCOUNT_ID: %s" % ACCOUNT_ID)

    from xtquant import xttrader
    from xtquant.xttype import StockAccount

    path = os.path.join(r"D:\国金QMT交易端模拟", "userdata_mini")
    t = xttrader.XtQuantTrader(path, 9999)
    t.start()
    ret = t.connect()
    log("[1] connect 返回: %s" % ret)
    time.sleep(3)

    # 账户状态
    statuses = t.query_account_status()
    log("[2] query_account_status: %s 条" % (len(statuses) if statuses else 0))
    if statuses:
        for s in statuses:
            log("    account_id=%s status=%s type=%s" % (
                getattr(s, "account_id", ""),
                getattr(s, "status", -1),
                getattr(s, "account_type", 0),
            ))

    # 账户信息
    try:
        infos = t.query_account_infos()
        log("[3] query_account_infos: %s 条" % (len(infos) if infos else 0))
        if infos:
            for info in infos:
                log("    account_id=%s type=%s" % (
                    getattr(info, "account_id", ""),
                    getattr(info, "account_type", 0),
                ))
    except Exception as e:
        log("[3] 异常: %s" % e)

    # 资金
    acc = StockAccount(ACCOUNT_ID, 'STOCK')
    for i in range(3):
        asset = t.query_stock_asset(acc)
        if asset:
            log("[4] query_stock_asset (第%s次): cash=%s frozen=%s total=%s market=%s" % (
                i+1,
                getattr(asset, "cash", None),
                getattr(asset, "frozen_cash", None),
                getattr(asset, "total_asset", None),
                getattr(asset, "market_value", None),
            ))
            break
        log("[4] query_stock_asset (第%s次): None" % (i+1))
        time.sleep(1)

    # 持仓
    try:
        positions = t.query_stock_positions(acc)
        log("[5] query_stock_positions: %s 条" % (len(positions) if positions else 0))
        if positions:
            for p in positions[:5]:
                log("    symbol=%s volume=%s can_sell=%s cost=%s" % (
                    getattr(p, "stock_code", ""),
                    getattr(p, "volume", 0),
                    getattr(p, "can_use_volume", 0),
                    getattr(p, "open_price", 0),
                ))
    except Exception as e:
        log("[5] 异常: %s" % e)

    t.stop()
    log("\n完成")
    sys.stdout.close()
    os._exit(0)
