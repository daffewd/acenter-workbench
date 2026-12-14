# -*- coding: utf-8 -*-
"""QMT 网关子进程：用 QMT 自带 Python 3.6 跑，常驻。
通过 stdin/stdout 与 finacal 主进程（Python 3.13）通信。
协议：每行一个 JSON 请求，每行一个 JSON 响应。

请求：{"id": "<uuid>", "cmd": "<command>", "args": {...}}
响应：{"id": "<uuid>", "ok": true/false, "data": ..., "error": "..."}

支持命令：
  - ping                      健康检查
  - connect                   连接 QMT 客户端
  - status                    连接状态
  - quotes   args.symbols     批量实时行情
  - kline    args.symbol      日K线（前复权）
             args.days
  - account                   账户资金
  - positions                 实盘持仓
  - orders                    当日委托
  - trades                    当日成交
  - place_order  args.symbol  下单
                  args.side
                  args.price
                  args.quantity
                  args.order_type
  - cancel_order  args.order_id  撤单
"""
import sys
import os
import json
import time
import threading
import queue
import traceback

# 注意：之前认为 PYTHONUTF8=1 会干扰 connect()，实测相反——
# 保留 PYTHONUTF8=1 时 connect 成功，清理后反而失败。
# 因此不再清理环境变量。
# for _bad in ("PYTHONUTF8", "PYTHONIOENCODING"):
#     os.environ.pop(_bad, None)

# 路径解析（优先级：环境变量 > backend/data/qmt_gateway.json > 默认模拟端）
# 本机装了两套：模拟端带 xtquant，正式端（PTRADE）不带。xtquant 靠 userdata_mini
# 目录 + IPC 跟客户端通信，所以「模拟端的库 + 正式端的 home」是可行的组合。
_HERE = os.path.dirname(os.path.abspath(__file__))
_DEFAULT_SIM = r"D:\国金QMT交易端模拟"
_DEFAULT_LIVE = r"D:\国金证券QMT交易端PTRADE"
_HOME_MAP = {"sim": _DEFAULT_SIM, "live": _DEFAULT_LIVE}


def _read_cfg():
    p = os.path.normpath(os.path.join(_HERE, "..", "data", "qmt_gateway.json"))
    try:
        with open(p, "r", encoding="utf-8") as f:
            return json.load(f) or {}
    except Exception:
        return {}


_CFG = _read_cfg()
EDITION = (os.environ.get("QMT_EDITION") or _CFG.get("edition") or "sim").strip().lower()
if EDITION not in _HOME_MAP:
    EDITION = "sim"
# 客户端安装根目录（userdata_mini 在它下面）
QMT_PATH = (os.environ.get("QMT_HOME") or _CFG.get("home") or _HOME_MAP[EDITION]).strip()
# 带 xtquant 的安装根目录
QMT_LIB_HOME = (os.environ.get("QMT_LIB_HOME") or _CFG.get("lib_home") or _DEFAULT_SIM).strip()

# 把 QMT 的 site-packages 加入搜索路径（xtquant 在这里）
QMT_SITE = os.path.join(QMT_LIB_HOME, "bin.x64", "Lib", "site-packages")
if QMT_SITE not in sys.path:
    sys.path.insert(0, QMT_SITE)

# QMT 客户端路径（XtItClient.exe 所在目录）
QMT_BIN = os.path.join(QMT_PATH, "bin.x64")
# 会话 ID（任意整数，区分不同连接，用较大的随机值避免与残留连接冲突）
import random
SESSION_ID = random.randint(10000, 99999)
# 账户 ID（从 QMT 客户端获取，登录后在「交易」面板可见；占位先用空字符串）
ACCOUNT_ID = ""
# 输出锁，保证 socket 写入原子
_write_lock = threading.Lock()
# 线程局部：当前连接的 socket 文件对象（wfile）
_local = threading.local()

# 全局连接对象
_trader = None
_account = None
_connected = False
_connect_error = None

# 交易常量（延迟导入：模块顶部 import xtconstant 会导致 connect() 返回 -1，
# 必须在 place_order 时才动态获取）
STOCK_BUY = 23
STOCK_SELL = 24
FIX_PRICE = 11
MARKET_PEER_PRICE_FIRST = 44

def _load_xtconstant():
    """place_order 时动态加载 xtconstant 常量。"""
    global STOCK_BUY, STOCK_SELL, FIX_PRICE, MARKET_PEER_PRICE_FIRST
    try:
        from xtquant import xtconstant as _XC
        STOCK_BUY = getattr(_XC, "STOCK_BUY", 23)
        STOCK_SELL = getattr(_XC, "STOCK_SELL", 24)
        FIX_PRICE = getattr(_XC, "FIX_PRICE", 11)
        MARKET_PEER_PRICE_FIRST = getattr(_XC, "MARKET_PEER_PRICE_FIRST", 44)
    except Exception:
        pass


def _emit(obj):
    """原子地写一行 JSON 到当前线程绑定的 socket。"""
    sock = getattr(_local, "sock", None)
    if sock is None:
        return
    line = json.dumps(obj, ensure_ascii=False, default=str) + "\n"
    try:
        with _write_lock:
            sock.write(line.encode("utf-8"))
            sock.flush()
    except Exception:
        pass


def _ok(req_id, data):
    _emit({"id": req_id, "ok": True, "data": data})


def _err(req_id, msg):
    _emit({"id": req_id, "ok": False, "error": msg})


def _to_qmt_symbol(symbol):
    """将 finacal 代码转成 QMT 代码。

    A 股：6 位代码 + .SH / .SZ
    index 行情：000001.SH 等
    """
    s = str(symbol).strip().upper()
    if "." in s:
        return s
    if s.isdigit() and len(s) == 6:
        if s.startswith(("60", "68", "11", "13", "50", "51", "52", "56")):
            return s + ".SH"
        return s + ".SZ"
    return s


def cmd_ping(req):
    _ok(req["id"], {"pong": int(time.time() * 1000)})


def cmd_connect(req):
    """连接 QMT 客户端。

    需要 XtItClient.exe 已启动并登录。account_id 可在请求里传入。
    自动检测 userdata / userdata_mini 两个目录，优先使用有账户的目录。
    """
    global _trader, _account, _connected, _connect_error, ACCOUNT_ID
    # 已连接直接返回（_auto_connect 在启动时已完成连接）
    if _connected and _trader and _account:
        _ok(req["id"], {
            "connected": True,
            "path": os.path.join(QMT_PATH, "userdata_mini"),
            "account_id": ACCOUNT_ID,
            "session_id": SESSION_ID,
            "auto_connected": True,
        })
        return
    try:
        from xtquant import xttrader
    except Exception as e:
        _connect_error = f"导入 xttrader 失败: {e}"
        _err(req["id"], _connect_error)
        return

    args = req.get("args") or {}
    if args.get("account_id"):
        ACCOUNT_ID = args["account_id"]

    # StockAccount 在 xttype 模块（新版 xtquant），旧版在 xttrader
    try:
        from xtquant.xttype import StockAccount
    except ImportError:
        StockAccount = getattr(xttrader, "StockAccount", None)

    try:
        # 实测：xttrader 必须用 userdata_mini 路径才能返回账户状态
        # userdata 路径（XtItClient）连得上但查不到账户
        path = os.path.join(QMT_PATH, "userdata_mini")

        # 调试日志
        _gw_log = os.path.join(os.path.dirname(os.path.abspath(__file__)), "qmt_gateway.log")
        def _gw_log_write(msg):
            with open(_gw_log, "a", encoding="utf-8") as f:
                f.write("[%s] %s\n" % (time.strftime("%H:%M:%S"), msg))

        _gw_log_write("cmd_connect: session=%s, path=%s" % (SESSION_ID, path))

        _trader = xttrader.XtQuantTrader(path, SESSION_ID)
        _trader.start()
        _trader.register_callback(_TradeCallback())
        _gw_log_write("cmd_connect: trader.start() OK")

        # 只 connect 一次：反复 connect（不 stop trader）会导致 IPC 状态混乱，
        # 后续 connect 全部返回 -1。与独立脚本行为一致。
        connect_ret = _trader.connect()
        _gw_log_write("cmd_connect: connect 返回 %s" % connect_ret)
        if connect_ret != 0:
            _gw_log_write("cmd_connect: 失败")
            try:
                _trader.stop()
            except Exception:
                pass
            _trader = None
            _err(req["id"], f"connect 失败，返回 {connect_ret}")
            return

        # 等待连接建立（xttrader 是异步的，需要时间初始化）
        time.sleep(3)

        # 自动获取 account_id（如果未传入）
        if not ACCOUNT_ID:
            try:
                statuses = _trader.query_account_status() or []
                for s in statuses:
                    aid = getattr(s, 'account_id', '')
                    if aid:
                        ACCOUNT_ID = aid
                        break
            except Exception:
                pass

        if not ACCOUNT_ID:
            _err(req["id"], "连接成功但未找到任何账户，请确认 QMT 客户端已登录交易账号")
            try:
                _trader.stop()
            except Exception:
                pass
            return

        # StockAccount 构造函数签名: (account_id, account_type='STOCK')
        _account = StockAccount(ACCOUNT_ID, 'STOCK')
        # subscribe 需要 StockAccount 对象，失败不影响主流程
        _sub = getattr(_trader, "subscribe", None) or getattr(_trader, "subscribe_account", None)
        if _sub is not None:
            try:
                _sub(_account)
            except Exception:
                pass

        _connected = True
        _connect_error = None

        _ok(req["id"], {
            "connected": True,
            "path": path,
            "account_id": ACCOUNT_ID,
            "session_id": SESSION_ID,
        })
    except Exception as e:
        _connected = False
        _connect_error = traceback.format_exc()
        _err(req["id"], f"连接失败: {e}")


class _TradeCallback:
    """xttrader 异步回调（下单/撤单/成交推送）。"""
    def on_disconnected(self):
        global _connected
        _connected = False

    def on_stock_order(self, order):
        pass

    def on_stock_trade(self, trade):
        pass

    def on_stock_position(self, position):
        pass

    def on_order_error(self, order_error):
        pass

    def on_cancel_error(self, cancel_error):
        pass

    def on_account_status(self, status):
        pass


def cmd_status(req):
    # 尝试自动获取 account_id
    global ACCOUNT_ID, _account
    if _connected and _trader and not ACCOUNT_ID:
        try:
            statuses = _trader.query_account_status()
            for s in (statuses or []):
                if getattr(s, 'account_id', '') and getattr(s, 'status', -1) == 0:
                    ACCOUNT_ID = s.account_id
                    try:
                        from xtquant.xttype import StockAccount
                    except ImportError:
                        StockAccount = getattr(xttrader, "StockAccount", None)
                    _account = StockAccount(ACCOUNT_ID)
                    break
        except Exception:
            pass
    _ok(req["id"], {
        "connected": _connected,
        "error": _connect_error,
        "account_id": ACCOUNT_ID,
        "python": sys.version.split()[0],
        "edition": EDITION,
        "home": QMT_PATH,
        "userdata_mini": os.path.join(QMT_PATH, "userdata_mini"),
    })


def cmd_quotes(req):
    """批量实时行情。

    args.symbols: ["600519", "000001", ...]
    """
    args = req.get("args") or {}
    symbols = args.get("symbols") or []
    if not symbols:
        _ok(req["id"], {})
        return
    try:
        from xtquant import xtdata
        qmt_symbols = [_to_qmt_symbol(s) for s in symbols]
        # 订阅（幂等）
        xtdata.subscribe_quote(qmt_symbols)
        # 拉取快照
        data = xtdata.get_full_tick(qmt_symbols)
        result = {}
        for qs, raw in data.items():
            # 去掉 .SH/.SZ 后缀回传
            sym = qs.split(".")[0]
            if not raw:
                continue
            # get_full_tick 返回 dict: {fields: [...], value: [[...]]}
            if isinstance(raw, dict) and "fields" in raw and "value" in raw:
                fields = raw["fields"]
                values = raw["value"]
                row = dict(zip(fields, values[0])) if values else {}
            else:
                row = raw if isinstance(raw, dict) else {}
            # xtdata get_full_tick 返回的价格已经是元价（茅台 1251.06），
            # 不要再除 10000。只对 0 值兜底。
            price = float(row.get("lastPrice", 0) or 0)
            prev = float(row.get("lastClose", 0) or 0)
            if prev <= 0 and price > 0:
                prev = price
            result[sym] = {
                "symbol": sym,
                "name": row.get("stockName", "") or "",
                "price": price,
                "prev_close": prev,
                "open": float(row.get("open", 0) or 0),
                "high": float(row.get("high", 0) or 0),
                "low": float(row.get("low", 0) or 0),
                "volume": int(row.get("volume", 0) or 0),
                "amount": float(row.get("amount", 0) or 0),
                "change_pct": round((price - prev) / prev * 100, 3) if prev > 0 else 0,
            }
        _ok(req["id"], result)
    except Exception as e:
        _err(req["id"], f"quotes 失败: {traceback.format_exc()}")


def cmd_kline(req):
    """日K线（前复权）。

    args.symbol: "600519"
    args.days: 30
    """
    args = req.get("args") or {}
    symbol = args.get("symbol")
    days = int(args.get("days", 30))
    if not symbol:
        _err(req["id"], "缺少 symbol")
        return
    try:
        from xtquant import xtdata
        qs = _to_qmt_symbol(symbol)
        # 下载历史数据（幂等，返回 None 属正常）
        xtdata.download_history_data(qs, "1d")
        # 时间范围：用 YYYYMMDD 字符串格式
        end_dt = time.localtime()
        end_str = time.strftime("%Y%m%d", end_dt)
        start_str = time.strftime("%Y%m%d", time.localtime(time.time() - days * 86400))
        # field_list 必须传空数组才能返回全部字段；传具体字段会返回 None
        k = xtdata.get_market_data_ex(
            [],
            [qs],
            period="1d",
            start_time=start_str,
            end_time=end_str,
            count=-1,
            dividend_type="front",
        )
        if not k or qs not in k:
            _ok(req["id"], [])
            return
        df = k[qs]
        bars = []
        # DataFrame 的 index 是 YYYYMMDD 格式的整数（如 20250603）
        idx_list = list(df.index) if hasattr(df, 'index') else range(len(df))
        for i in range(len(df)):
            t = idx_list[i]
            # xtdata 的 index 是 YYYYMMDD 整数
            try:
                s = str(int(t))
                if len(s) == 8:
                    dt = f"{s[0:4]}-{s[4:6]}-{s[6:8]}"
                else:
                    dt = s
            except Exception:
                dt = str(t)
            bars.append({
                "date": dt,
                "open": round(float(df["open"].iloc[i]), 3),
                "high": round(float(df["high"].iloc[i]), 3),
                "low": round(float(df["low"].iloc[i]), 3),
                "close": round(float(df["close"].iloc[i]), 3),
                "volume": int(df["volume"].iloc[i]),
                "amount": float(df["amount"].iloc[i]),
            })
        _ok(req["id"], bars)
    except Exception as e:
        _err(req["id"], f"kline 失败: {traceback.format_exc()}")


def cmd_kline_min(req):
    """分时K线。

    args.symbol    "600519"
    args.period    "1m"/"5m"/"15m"/"30m"/"60m"  (默认 1m)
    args.days      拉取天数（默认 1，即当日）
    """
    args = req.get("args") or {}
    symbol = args.get("symbol")
    period = args.get("period", "1m")
    days = int(args.get("days", 1))
    if not symbol:
        _err(req["id"], "缺少 symbol")
        return
    if period not in ("1m", "5m", "15m", "30m", "60m"):
        _err(req["id"], f"不支持的周期: {period}")
        return
    try:
        from xtquant import xtdata
        qs = _to_qmt_symbol(symbol)
        # 下载历史分时数据（幂等）
        xtdata.download_history_data(qs, period)
        # 时间范围
        end_str = time.strftime("%Y%m%d")
        start_str = time.strftime("%Y%m%d", time.localtime(time.time() - days * 86400))
        k = xtdata.get_market_data_ex(
            [],
            [qs],
            period=period,
            start_time=start_str,
            end_time=end_str,
            count=-1,
            dividend_type="front",
        )
        if not k or qs not in k:
            _ok(req["id"], [])
            return
        df = k[qs]
        bars = []
        # 分时 index 是 YYYYMMDDHHMMSS 格式整数（如 20260715093000）
        idx_list = list(df.index) if hasattr(df, 'index') else range(len(df))
        for i in range(len(df)):
            t = idx_list[i]
            try:
                s = str(int(t))
                if len(s) == 14:
                    dt = f"{s[0:4]}-{s[4:6]}-{s[6:8]} {s[8:10]}:{s[10:12]}:{s[12:14]}"
                elif len(s) == 8:
                    dt = f"{s[0:4]}-{s[4:6]}-{s[6:8]}"
                else:
                    dt = s
            except Exception:
                dt = str(t)
            bars.append({
                "time": dt,
                "open": round(float(df["open"].iloc[i]), 3),
                "high": round(float(df["high"].iloc[i]), 3),
                "low": round(float(df["low"].iloc[i]), 3),
                "close": round(float(df["close"].iloc[i]), 3),
                "volume": int(df["volume"].iloc[i]),
                "amount": float(df["amount"].iloc[i]),
            })
        _ok(req["id"], bars)
    except Exception as e:
        _err(req["id"], f"kline_min 失败: {traceback.format_exc()}")


def cmd_account(req):
    """账户资金查询。"""
    if not _connected or not _trader or not _account:
        _err(req["id"], "未连接 QMT")
        return
    try:
        # xttrader 是异步的，query_stock_asset 可能首次返回 None，重试几次
        info = None
        for i in range(5):
            info = _trader.query_stock_asset(_account)
            if info:
                break
            time.sleep(0.5)
        if not info:
            _err(req["id"], "查询账户失败（query_stock_asset 返回 None，account_id=%s，可能账户未登录或 session 冲突）" % ACCOUNT_ID)
            return
        # 实测字段名：cash/m_dCash, market_value/m_dMarketValue, total_asset/m_dTotalAsset, frozen_cash/m_dFrozenCash
        cash = float(getattr(info, "cash", 0) or getattr(info, "m_dCash", 0) or 0)
        market_value = float(getattr(info, "market_value", 0) or getattr(info, "m_dMarketValue", 0) or 0)
        frozen = float(getattr(info, "frozen_cash", 0) or getattr(info, "m_dFrozenCash", 0) or 0)
        total_asset = float(getattr(info, "total_asset", 0) or getattr(info, "m_dTotalAsset", 0) or (cash + market_value))
        _ok(req["id"], {
            "account_id": getattr(info, "account_id", "") or getattr(info, "m_strAccountID", ""),
            "account_type": getattr(info, "account_type", 0) or getattr(info, "m_nAccountType", 0),
            "balance": cash,
            "available": cash,
            "cash": cash,
            "market_value": market_value,
            "frozen": frozen,
            "frozen_cash": frozen,
            "total_asset": total_asset,
            "position_profit": total_asset - cash - market_value + market_value,  # 占位
        })
    except Exception as e:
        _err(req["id"], f"account 失败: {traceback.format_exc()}")


def cmd_positions(req):
    """实盘持仓查询。"""
    if not _connected or not _trader or not _account:
        _err(req["id"], "未连接 QMT")
        return
    try:
        positions = _trader.query_stock_positions(_account)
        result = []
        for p in (positions or []):
            # 实测字段名：stock_code/m_strStockCode, volume/m_nVolume,
            # can_use_volume/m_nCanUseVolume, open_price/m_dOpenPrice, market_value/m_dMarketValue
            stock_code = getattr(p, "stock_code", "") or getattr(p, "m_strStockCode", "")
            volume = int(getattr(p, "volume", 0) or getattr(p, "m_nVolume", 0) or 0)
            can_use = int(getattr(p, "can_use_volume", 0) or getattr(p, "m_nCanUseVolume", 0) or 0)
            avg_price = float(getattr(p, "open_price", 0) or getattr(p, "m_dOpenPrice", 0) or 0)
            mv = float(getattr(p, "market_value", 0) or getattr(p, "m_dMarketValue", 0) or 0)
            # 盈亏字段可能没有，用 0 占位
            profit = float(getattr(p, "m_dProfit", 0) or 0)
            cost = avg_price * volume
            profit_pct = round(profit / cost * 100, 3) if cost > 0 else 0
            result.append({
                "symbol": stock_code,
                "volume": volume,
                "can_use_volume": can_use,
                "avg_price": avg_price,
                "market_value": mv,
                "profit": profit,
                "profit_pct": profit_pct,
            })
        _ok(req["id"], result)
    except Exception as e:
        _err(req["id"], f"positions 失败: {traceback.format_exc()}")


def cmd_orders(req):
    """当日委托查询。"""
    if not _connected or not _trader or not _account:
        _err(req["id"], "未连接 QMT")
        return
    try:
        orders = _trader.query_stock_orders(_account)
        result = []
        for o in (orders or []):
            # XtOrder 实测字段：数量在 order_volume（新版），旧版 volume；
            # 逐字段防御式读取，避免版本差异报错
            qty = getattr(o, "order_volume", None)
            if qty is None:
                qty = getattr(o, "volume", 0)
            traded = getattr(o, "traded_volume", None)
            if traded is None:
                traded = getattr(o, "traded", 0)
            result.append({
                "order_id": getattr(o, "order_id", 0),
                "symbol": getattr(o, "stock_code", ""),
                "side": "buy" if getattr(o, "order_type", 0) in (STOCK_BUY,) else "sell",
                "price": float(getattr(o, "price", 0) or 0),
                "quantity": int(qty or 0),
                "traded": int(traded or 0),
                "status": getattr(o, "order_status", -1),
                "status_msg": getattr(o, "status_msg", ""),
                "order_sysid": str(getattr(o, "order_sysid", "")),
                "order_time": getattr(o, "order_time", 0),
            })
        _ok(req["id"], result)
    except Exception as e:
        _err(req["id"], f"orders 失败: {traceback.format_exc()}")


def cmd_place_order(req):
    """下单。

    args.symbol    "600519"
    args.side      "buy"/"sell"
    args.price     1800.5
    args.quantity  100
    args.order_type "limit"/"market"  (默认 limit)
    """
    _load_xtconstant()
    if not _connected or not _trader or not _account:
        _err(req["id"], "未连接 QMT")
        return
    args = req.get("args") or {}
    symbol = args.get("symbol")
    side = args.get("side")
    price = float(args.get("price", 0))
    quantity = int(args.get("quantity", 0))
    order_type = args.get("order_type", "limit")
    if not symbol or side not in ("buy", "sell"):
        _err(req["id"], "参数错误：需要 symbol/side")
        return
    try:
        from xtquant import xttrader
        qs = _to_qmt_symbol(symbol)
        xt_side = STOCK_BUY if side == "buy" else STOCK_SELL
        if order_type == "market":
            price_type = MARKET_PEER_PRICE_FIRST
        else:
            price_type = FIX_PRICE
        order_id = _trader.order_stock(
            _account, qs, xt_side, quantity, price_type, price
        )
        if order_id < 0:
            _err(req["id"], f"下单失败，错误码: {order_id}")
            return
        _ok(req["id"], {"order_id": order_id, "symbol": qs, "side": side,
                        "price": price, "quantity": quantity})
    except Exception as e:
        _err(req["id"], f"place_order 失败: {traceback.format_exc()}")


def cmd_cancel_order(req):
    """撤单。args.order_id"""
    if not _connected or not _trader or not _account:
        _err(req["id"], "未连接 QMT")
        return
    args = req.get("args") or {}
    order_id = args.get("order_id")
    if not order_id:
        _err(req["id"], "缺少 order_id")
        return
    try:
        cancelled = _trader.cancel_order_stock(_account, int(order_id))
        _ok(req["id"], {"cancelled": bool(cancelled), "order_id": order_id})
    except Exception as e:
        _err(req["id"], f"cancel_order 失败: {traceback.format_exc()}")


def cmd_diag_account(req):
    """诊断账户信息 - 查询所有可用账户。"""
    result = {"connected": _connected, "account_id": ACCOUNT_ID}
    if not _connected or not _trader:
        _ok(req["id"], result)
        return
    # query_account_status
    try:
        statuses = _trader.query_account_status()
        sl = []
        for s in (statuses or []):
            sl.append({
                "account_id": getattr(s, "account_id", ""),
                "status": getattr(s, "status", -1),
                "account_type": getattr(s, "account_type", 0),
            })
        result["account_status"] = sl
    except Exception as e:
        result["account_status_error"] = str(e)
    # query_account_infos
    try:
        infos = _trader.query_account_infos()
        il = []
        for info in (infos or []):
            il.append({
                "account_id": getattr(info, "account_id", ""),
                "account_type": getattr(info, "account_type", 0),
            })
        result["account_infos"] = il
    except Exception as e:
        result["account_infos_error"] = str(e)
    # query_stock_asset 重试
    try:
        asset = None
        for i in range(3):
            asset = _trader.query_stock_asset(_account)
            if asset:
                break
            time.sleep(0.5)
        if asset:
            result["asset"] = {
                "account_id": getattr(asset, "account_id", ""),
                "cash": float(getattr(asset, "cash", 0) or 0),
                "market_value": float(getattr(asset, "market_value", 0) or 0),
                "total_asset": float(getattr(asset, "total_asset", 0) or 0),
            }
        else:
            result["asset_error"] = "query_stock_asset 返回 None（重试3次）"
    except Exception as e:
        result["asset_error"] = str(e)
    _ok(req["id"], result)


# 命令分发
_HANDLERS = {
    "ping": cmd_ping,
    "connect": cmd_connect,
    "status": cmd_status,
    "quotes": cmd_quotes,
    "kline": cmd_kline,
    "kline_min": cmd_kline_min,
    "account": cmd_account,
    "positions": cmd_positions,
    "orders": cmd_orders,
    "place_order": cmd_place_order,
    "cancel_order": cmd_cancel_order,
    "diag_account": cmd_diag_account,
}


# 主线程任务队列（用于 connect 等需要在主线程执行的命令）
_main_queue = queue.Queue()

# socket 监听端口
GATEWAY_PORT = 57800


import socketserver


class _GatewayHandler(socketserver.StreamRequestHandler):
    """每个 TCP 连接的请求处理：每行一个 JSON 请求，返回每行一个 JSON 响应。"""

    def handle(self):
        # 绑定当前连接的 wfile 到线程局部，供 _emit 写回
        _local.sock = self.wfile
        try:
            for line in self.rfile:
                line = line.strip()
                if not line:
                    continue
                try:
                    req = json.loads(line.decode("utf-8"))
                except Exception as e:
                    _emit({"id": "_parse", "ok": False, "error": "JSON 解析失败: %s" % e})
                    continue
                cmd = req.get("cmd")
                handler = _HANDLERS.get(cmd)
                if not handler:
                    _err(req.get("id", "_unknown"), "未知命令: %s" % cmd)
                    continue
                # connect 必须在主线程执行：xttrader.connect() 依赖主线程消息循环，
                # 在 socket handler 线程调用会返回 -1。通过 queue 转发到主线程。
                if cmd == "connect":
                    done = threading.Event()
                    _main_queue.put(("connect", req, _local.sock, done))
                    done.wait(timeout=90)
                    if not done.is_set():
                        _err(req.get("id", "_error"), "connect 主线程超时")
                    continue
                # 其他命令直接在连接线程执行
                try:
                    handler(req)
                except Exception as e:
                    _err(req.get("id", "_error"), "handler 异常: %s" % traceback.format_exc())
        finally:
            _local.sock = None


class _ThreadedTCPServer(socketserver.ThreadingTCPServer):
    allow_reuse_address = True
    daemon_threads = True


def _main_loop(server):
    """主线程循环：处理 connect 队列 + 监听 server 关闭。

    xttrader.connect() 必须在主线程执行（依赖 Windows 消息循环），
    socket handler 收到 connect 后通过 _main_queue 转发到这里执行。
    """
    while True:
        try:
            item = _main_queue.get(timeout=1)
        except queue.Empty:
            # 检查 server 是否已关闭
            if _server_shutdown.is_set():
                break
            continue
        if item is None:
            break
        cmd_name, req, sock, done = item
        # 临时把 socket handler 的 wfile 绑定到主线程的 _local.sock，
        # 让 cmd_connect 内部的 _emit/_ok/_err 能写回客户端
        _local.sock = sock
        try:
            if cmd_name == "connect":
                cmd_connect(req)
        except Exception as e:
            _err(req.get("id", "_error"), "主线程 connect 异常: %s" % traceback.format_exc())
        finally:
            _local.sock = None
            done.set()


_server_shutdown = threading.Event()


def _auto_connect():
    """网关启动时在主线程自动连接 QMT（无 socket server 子线程干扰）。

    实测：xttrader.connect() 在有 socket server 子线程运行时返回 -1，
    必须在没有其他线程干扰的主线程执行。因此在启动 socket server 之前
    完成 connect。
    """
    global _trader, _account, _connected, _connect_error, ACCOUNT_ID
    _gw_log = os.path.join(os.path.dirname(os.path.abspath(__file__)), "qmt_gateway.log")
    def _gw_log_write(msg):
        with open(_gw_log, "a", encoding="utf-8") as f:
            f.write("[%s] %s\n" % (time.strftime("%H:%M:%S"), msg))

    try:
        from xtquant import xttrader
    except Exception as e:
        _connect_error = "导入 xttrader 失败: %s" % e
        _gw_log_write("_auto_connect: %s" % _connect_error)
        return False

    try:
        from xtquant.xttype import StockAccount
    except ImportError:
        StockAccount = getattr(xttrader, "StockAccount", None)

    path = os.path.join(QMT_PATH, "userdata_mini")
    _gw_log_write("_auto_connect: session=%s, path=%s" % (SESSION_ID, path))

    _trader = xttrader.XtQuantTrader(path, SESSION_ID)
    _trader.start()
    _trader.register_callback(_TradeCallback())
    _gw_log_write("_auto_connect: trader.start() OK")

    ret = _trader.connect()
    _gw_log_write("_auto_connect: connect 返回 %s" % ret)
    if ret != 0:
        # connect 失败：不要创建新 trader 重试（反复 start/stop 会损坏 QMT IPC 通道）。
        # 直接返回失败，后续可通过 socket connect 命令重试。
        _connect_error = "自动连接失败，connect 返回 %s" % ret
        try:
            _trader.stop()
        except Exception:
            pass
        _trader = None
        return False

    time.sleep(3)

    # 自动获取 account_id
    if not ACCOUNT_ID:
        try:
            statuses = _trader.query_account_status() or []
            for s in statuses:
                aid = getattr(s, 'account_id', '')
                if aid:
                    ACCOUNT_ID = aid
                    break
        except Exception:
            pass

    if not ACCOUNT_ID:
        _connect_error = "连接成功但未找到账户"
        try:
            _trader.stop()
        except Exception:
            pass
        _trader = None
        return False

    _account = StockAccount(ACCOUNT_ID, 'STOCK')
    _sub = getattr(_trader, "subscribe", None) or getattr(_trader, "subscribe_account", None)
    if _sub is not None:
        try:
            _sub(_account)
        except Exception:
            pass

    _connected = True
    _connect_error = None
    _gw_log_write("_auto_connect: 成功, account=%s" % ACCOUNT_ID)
    return True


def main():
    # pythonw.exe 下 sys.stdout/stderr 为 None，重定向到 devnull 避免崩溃
    if sys.stdout is None:
        sys.stdout = open(os.devnull, "w")
    if sys.stderr is None:
        sys.stderr = open(os.devnull, "w")
    _gw_log = os.path.join(os.path.dirname(os.path.abspath(__file__)), "qmt_gateway.log")
    def _gw_log_write(msg):
        with open(_gw_log, "a", encoding="utf-8") as f:
            f.write("[%s] %s\n" % (time.strftime("%H:%M:%S"), msg))

    # 必须在启动 socket server 之前，在主线程完成 connect。
    # 实测：socket server 子线程运行时，主线程 connect 会返回 -1。
    # _auto_connect 内部不创建任何额外 trader（避免 IPC 残留），只创建一个 trader。
    _gw_log_write("main: edition=%s home=%s lib=%s" % (EDITION, QMT_PATH, QMT_LIB_HOME))
    _gw_log_write("main: 开始自动连接（主线程，socket server 未启动）...")
    connected = _auto_connect()
    _gw_log_write("main: 自动连接结果=%s" % connected)

    # 网关能下单，没有任何鉴权，默认只听回环。真要跨机访问再显式设 QMT_GW_BIND。
    bind_host = os.environ.get("QMT_GW_BIND", "127.0.0.1")
    server = _ThreadedTCPServer((bind_host, GATEWAY_PORT), _GatewayHandler)
    sys.stderr.write("[qmt-gw] 监听 %s:%s, session=%s, connected=%s\n" % (bind_host, GATEWAY_PORT, SESSION_ID, connected))
    sys.stderr.flush()
    # socket server 在子线程跑，主线程处理 connect 队列（用于后续重连）
    server_thread = threading.Thread(target=server.serve_forever, name="socket-server", daemon=True)
    server_thread.start()
    try:
        _main_loop(server)
    except KeyboardInterrupt:
        pass
    finally:
        _server_shutdown.set()
        server.shutdown()


if __name__ == "__main__":
    main()
