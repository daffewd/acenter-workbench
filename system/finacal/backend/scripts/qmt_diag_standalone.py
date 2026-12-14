# -*- coding: utf-8 -*-
"""独立诊断脚本：用 QMT Python 3.6 直接跑，绕过网关，看真实账户状态。"""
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


def _watchdog(timeout):
    """ watchdog：timeout 秒后强制退出进程，避免 xttrader 阻塞"""
    time.sleep(timeout)
    print("\n[watchdog] 超时 %ss，强制退出" % timeout)
    sys.stdout.flush()
    os._exit(1)


def try_path(path):
    print("\n========== 尝试路径: %s ==========" % path)
    sys.stdout.flush()
    try:
        from xtquant import xttrader
        try:
            from xtquant.xttype import StockAccount
        except ImportError:
            StockAccount = getattr(xttrader, "StockAccount", None)

        print("  xttrader 模块: %s" % xttrader.__file__)
        print("  XtQuantTrader: %s" % xttrader.XtQuantTrader)
        print("  StockAccount: %s" % StockAccount)
        # 看 StockAccount 构造函数签名
        import inspect
        try:
            print("  StockAccount init 签名: %s" % inspect.signature(StockAccount.__init__))
        except Exception as e:
            print("  StockAccount init 签名获取失败: %s" % e)
        sys.stdout.flush()

        t = xttrader.XtQuantTrader(path, 1)
        print("  [1] 创建 trader OK")
        sys.stdout.flush()

        t.start()
        print("  [2] start OK")
        sys.stdout.flush()

        try:
            t.register_callback(type("CB", (), {
                "on_disconnected": lambda self: None,
                "on_stock_order": lambda self, o: None,
                "on_stock_trade": lambda self, tr: None,
                "on_stock_position": lambda self, p: None,
                "on_order_error": lambda self, e: None,
                "on_cancel_error": lambda self, e: None,
                "on_account_status": lambda self, s: None,
            })())
            print("  [3] register_callback OK")
        except Exception as e:
            print("  [3] register_callback 失败: %s" % e)
        sys.stdout.flush()

        t.connect()
        print("  [4] connect OK")
        sys.stdout.flush()

        # 等一下让连接建立
        time.sleep(2)

        # subscribe
        _sub = getattr(t, "subscribe", None) or getattr(t, "subscribe_account", None)
        if _sub:
            try:
                _sub(ACCOUNT_ID)
                print("  [5] subscribe(%s) OK" % ACCOUNT_ID)
            except Exception as e:
                print("  [5] subscribe 失败: %s" % e)
        sys.stdout.flush()

        # 查账户状态
        try:
            statuses = t.query_account_status()
            print("  [6] query_account_status 返回: %s" % (statuses,))
            if statuses:
                for s in statuses:
                    print("    account_id=%s status=%s type=%s" % (
                        getattr(s, "account_id", ""),
                        getattr(s, "status", -1),
                        getattr(s, "account_type", 0),
                    ))
        except Exception as e:
            print("  [6] query_account_status 异常: %s" % e)
        sys.stdout.flush()

        # 查资金（尝试两种 StockAccount 构造方式）
        try:
            # 方式1：只传 account_id
            acc1 = StockAccount(ACCOUNT_ID)
            asset1 = t.query_stock_asset(acc1)
            print("  [7a] query_stock_asset(StockAccount(id)) 返回: %s" % (asset1,))
        except Exception as e:
            print("  [7a] 异常: %s" % e)
            asset1 = None
        sys.stdout.flush()
        try:
            # 方式2：传 account_id + account_type=2（A股）
            acc2 = StockAccount(ACCOUNT_ID, 2)
            asset2 = t.query_stock_asset(acc2)
            print("  [7b] query_stock_asset(StockAccount(id,2)) 返回: %s" % (asset2,))
            if asset2:
                attrs = [a for a in dir(asset2) if not a.startswith('_')]
                print("    所有属性: %s" % attrs)
                for a in attrs:
                    try:
                        v = getattr(asset2, a)
                        if not callable(v):
                            print("    %s = %s" % (a, v))
                    except Exception:
                        pass
        except Exception as e:
            print("  [7b] 异常: %s" % e)
            asset2 = None
        sys.stdout.flush()

        # 查账户信息列表
        try:
            infos = t.query_account_infos()
            print("  [8] query_account_infos 返回: %s" % (infos,))
            if infos:
                for info in infos:
                    print("    account_id=%s type=%s" % (
                        getattr(info, "account_id", ""),
                        getattr(info, "account_type", 0),
                    ))
        except Exception as e:
            print("  [8] query_account_infos 异常: %s" % e)
        sys.stdout.flush()

        # 查持仓
        try:
            positions = t.query_stock_positions(acc)
            print("  [9] query_stock_positions 返回: %s" % (positions,))
            if positions:
                for p in positions:
                    attrs = [a for a in dir(p) if not a.startswith('_')]
                    print("    持仓属性: %s" % attrs)
                    for a in attrs:
                        try:
                            v = getattr(p, a)
                            if not callable(v):
                                print("      %s = %s" % (a, v))
                        except Exception:
                            pass
                    break  # 只看第一个
        except Exception as e:
            print("  [9] query_stock_positions 异常: %s" % e)
        sys.stdout.flush()

        try:
            t.stop()
            print("  [10] stop OK")
        except Exception as e:
            print("  [9] stop 失败: %s" % e)
    except Exception as e:
        print("  路径 %s 失败: %s" % (path, e))
        print(traceback.format_exc())
    sys.stdout.flush()


if __name__ == "__main__":
    # 重定向 stdout/stderr 到文件，pythonw.exe 无控制台
    log_path = os.path.join(os.path.dirname(os.path.abspath(__file__)), "qmt_diag.log")
    sys.stdout = open(log_path, "w", encoding="utf-8")
    sys.stderr = sys.stdout

    # 启动 watchdog：30 秒后强制退出
    threading.Thread(target=_watchdog, args=(30,), daemon=True).start()

    print("Python: %s" % sys.version)
    print("QMT_PATH: %s" % QMT_PATH)
    print("ACCOUNT_ID: %s" % ACCOUNT_ID)
    sys.stdout.flush()

    # 列出 userdata 目录
    for d in ["userdata", "userdata_mini"]:
        full = os.path.join(QMT_PATH, d)
        print("\n检查目录: %s 存在=%s" % (full, os.path.isdir(full)))
        if os.path.isdir(full):
            users_dir = os.path.join(full, "users")
            if os.path.isdir(users_dir):
                print("  users/ 子目录: %s" % os.listdir(users_dir))
    sys.stdout.flush()

    # 只跑 userdata_mini（已确认这个路径才能返回账户状态）
    full = os.path.join(QMT_PATH, "userdata_mini")
    if os.path.isdir(full):
        try_path(full)

    print("\n========== 全部完成 ==========")
    sys.stdout.flush()
    sys.stdout.close()
    os._exit(0)
