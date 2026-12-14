# -*- coding: utf-8 -*-
"""东财 EMT 极速柜台网关（东方财富证券 EMT_API_CPP V2.27）。

与已有的 emt_gateway.py（掘金 gm SDK）**完全无关**，那是另一套东西：
  - emt_gateway.py  : 掘金 Goldminer3 (gm SDK)，Python 3.8 venv_emt，端口 57801
  - 本文件          : 东财 EMT 极速柜台 C API，纯 ctypes 调 DLL，端口 57802

为什么走独立进程（而不是塞进 Flask）：
  1. EMT C API 是进程级单例（官方 FAQ Q3：重复 CreateTraderApi 返回同一句柄），
     Flask 多线程 + dev reloader 双进程会撞 client_id（报错 4104）。
  2. Login 是同步阻塞调用（数秒~数十秒），不能在 HTTP 请求线程里做。
  3. DLL 崩了不能带崩整个看板。

协议与 qmt_gateway / emt_gateway 一致：每行一个 JSON 请求，每行一个 JSON 响应。

请求：{"id": "<uuid>", "cmd": "<command>", "args": {...}}
响应：{"id": "<uuid>", "ok": true/false, "data": ..., "error": "..."}

命令：
  - ping
  - status                      网关 + 登录状态
  - connect   args: host/port/user/password/client_id/sock_type
  - disconnect
  - asset                       资金（QueryAsset）
  - positions                   持仓（QueryPosition）
  - orders                      当日委托（QueryOrders）
  - trades                      当日成交（QueryTrades）
  - insert_order  args: ticker/market/side/price/quantity/business_type
  - cancel_order  args: order_emt_id

实测结论（2026-10-23，本机 Python 3.13 + emt_trader_api_c.dll）：
  - emt_api.dll        只导出 C++ mangled 符号，ctypes 用不了；
  - emt_trader_api_c.dll 有 91 个未修饰 C 导出，ctypes 可直接驱动 → 用它；
  - 行情（emt_quote_api.dll）**只有 C++ class**，无 C 接口，本网关不做行情。
  - 所有 API 必须在 CreateTraderApi 之后调用（GetApiVersion 提前调会访问违例）。
  - #pragma pack(1)：所有结构体按 1 字节对齐，ctypes 必须 _pack_ = 1。
"""
import json
import os
import socketserver
import sys
import threading
import time
import traceback

if sys.stdout is None:
    sys.stdout = open(os.devnull, "w")
if sys.stderr is None:
    sys.stderr = open(os.devnull, "w")

try:
    import ctypes
except ImportError:
    ctypes = None

# ─────────────────────────────────────────────
# 配置
# ─────────────────────────────────────────────
LIB_DIR = os.environ.get("EMTFAST_LIB_DIR", r"D:\files\量化\emt_api\lib\windows\x64")
GATEWAY_PORT = int(os.environ.get("EMTFAST_GW_PORT", "57802"))
BIND_HOST = os.environ.get("EMTFAST_GW_BIND", "127.0.0.1")
API_VERSION_FILE = "EMT_API_CPP_V2.27.0"

LOG_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)), "emtfast_gateway.log")

# ─────────────────────────────────────────────
# 常量（对照 emt_api_data_type.h）
# ─────────────────────────────────────────────
EMT_ERR_MSG_LEN = 124
EMT_TICKER_LEN = 16
EMT_TICKER_NAME_LEN = 64
EMT_LOCAL_ORDER_LEN = 11

EMT_LOG_LEVEL_ERROR = 1
EMT_PROTOCOL_TCP = 1

MKT_SZ_A, MKT_SH_A, MKT_BJ_A = 1, 2, 5

SIDE_BUY, SIDE_SELL = 1, 2
PRICE_LIMIT = 1                  # EMT_PRICE_LIMIT

ORDER_STATUS_TEXT = {
    0: "未报", 1: "全部成交", 2: "部分成交", 3: "部分撤单",
    4: "已报", 5: "已撤", 6: "废单", 7: "未知",
}

# 登录常见错误码 → 人话（对照 doc/EMTTraderApi错误编码列表.md）
LOGIN_ERR_HINT = {
    4101: "API 版本不被柜台接受（本机 DLL 是 V2.27.0）",
    4102: "IP 白名单检测失败：要把本机公网 IP 报给券商加进 EMT 白名单",
    4105: "客户端与柜台版本不匹配，找券商要对应版本的 DLL",
    4109: "非法资金账户：该账号不在这个 EMT 柜台里。EMT 是独立极速柜台，普通证券账户默认不开，"
          "需券商单独开通并把你的公网 IP 加白名单，同时会给你专属的服务器地址（demo 那个只服务演示账号）",
    1008: "TCP 连接没建立：IP / 端口不对，或本机网络到不了柜台",
    1003: "消息发送失败（多半是心跳超时），重新连一次",
}

_write_lock = threading.Lock()
_local = threading.local()

_log_lock = threading.Lock()


def _log(msg):
    line = "[%s] %s" % (time.strftime("%H:%M:%S"), msg)
    with _log_lock:
        try:
            with open(LOG_PATH, "a", encoding="utf-8") as f:
                f.write(line + "\n")
        except Exception:
            pass


def _emit(obj):
    sock = getattr(_local, "sock", None)
    if sock is None:
        return
    line = json.dumps(obj, ensure_ascii=False, default=str) + "\n"
    with _write_lock:
        try:
            sock.write(line.encode("utf-8"))
            sock.flush()
        except Exception:
            pass


def _ok(rid, data):
    _emit({"id": rid, "ok": True, "data": data})


def _err(rid, msg):
    _emit({"id": rid, "ok": False, "error": msg})


# ─────────────────────────────────────────────
# ctypes 结构体（全部 pack=1）
# ─────────────────────────────────────────────
if ctypes:

    class EMTRI(ctypes.Structure):
        _pack_ = 1
        _fields_ = [("error_id", ctypes.c_int32),
                    ("error_msg", ctypes.c_char * EMT_ERR_MSG_LEN)]

    class EMTQueryAssetRsp(ctypes.Structure):
        _pack_ = 1
        _fields_ = [
            ("total_asset", ctypes.c_double),
            ("buying_power", ctypes.c_double),
            ("security_asset", ctypes.c_double),
            ("fund_buy_amount", ctypes.c_double),
            ("fund_buy_fee", ctypes.c_double),
            ("fund_sell_amount", ctypes.c_double),
            ("fund_sell_fee", ctypes.c_double),
            ("withholding_amount", ctypes.c_double),
            ("account_type", ctypes.c_int32),
            ("frozen_margin", ctypes.c_double),
            ("frozen_exec_cash", ctypes.c_double),
            ("frozen_exec_fee", ctypes.c_double),
            ("pay_later", ctypes.c_double),
            ("preadva_pay", ctypes.c_double),
            ("orig_banlance", ctypes.c_double),
            ("banlance", ctypes.c_double),
            ("deposit_withdraw", ctypes.c_double),
            ("trade_netting", ctypes.c_double),
            ("captial_asset", ctypes.c_double),
            ("force_freeze_amount", ctypes.c_double),
            ("preferred_amount", ctypes.c_double),
            ("repay_stock_aval_banlance", ctypes.c_double),
            ("fund_order_data_charges", ctypes.c_double),
            ("fund_cancel_data_charges", ctypes.c_double),
            ("hkex_fund_available", ctypes.c_double),
            ("hkex_fund_frozen", ctypes.c_double),
            ("query_type", ctypes.c_int64),
            ("unknown", ctypes.c_uint64 * 25),
        ]

    class EMTQueryStkPositionRsp(ctypes.Structure):
        _pack_ = 1
        _fields_ = [
            ("ticker", ctypes.c_char * EMT_TICKER_LEN),
            ("ticker_name", ctypes.c_char * EMT_TICKER_NAME_LEN),
            ("market", ctypes.c_int32),
            ("total_qty", ctypes.c_int64),
            ("sellable_qty", ctypes.c_int64),
            ("avg_price", ctypes.c_double),
            ("unrealized_pnl", ctypes.c_double),
            ("yesterday_position", ctypes.c_int64),
            ("purchase_redeemable_qty", ctypes.c_int64),
            ("position_direction", ctypes.c_int32),
            ("reserved1", ctypes.c_uint32),
            ("executable_option", ctypes.c_int64),
            ("lockable_position", ctypes.c_int64),
            ("executable_underlying", ctypes.c_int64),
            ("locked_position", ctypes.c_int64),
            ("usable_locked_position", ctypes.c_int64),
            ("creditstkbal", ctypes.c_int64),
            ("creditstkavl", ctypes.c_int64),
            ("unknown", ctypes.c_uint64 * 42),
        ]

    class EMTOrderInfo(ctypes.Structure):
        """EMTOrderInfo / EMTQueryOrderRsp（同一结构）。"""
        _pack_ = 1
        _fields_ = [
            ("order_emt_id", ctypes.c_uint64),
            ("order_client_id", ctypes.c_uint32),
            ("order_cancel_client_id", ctypes.c_uint32),
            ("order_cancel_emt_id", ctypes.c_uint64),
            ("ticker", ctypes.c_char * EMT_TICKER_LEN),
            ("market", ctypes.c_int32),
            ("price", ctypes.c_double),
            ("quantity", ctypes.c_int64),
            ("price_type", ctypes.c_int32),
            ("side", ctypes.c_uint8),
            ("position_effect", ctypes.c_uint8),
            ("order_source", ctypes.c_uint8),
            ("client_id", ctypes.c_uint8),
            ("business_type", ctypes.c_uint8),
            ("algorithm_type", ctypes.c_uint8),
            ("reserved", ctypes.c_char),
            ("ep_id", ctypes.c_uint8),
            ("qty_traded", ctypes.c_int64),
            ("qty_left", ctypes.c_int64),
            ("insert_time", ctypes.c_int64),
            ("update_time", ctypes.c_int64),
            ("cancel_time", ctypes.c_int64),
            ("trade_amount", ctypes.c_double),
            ("order_local_id", ctypes.c_char * EMT_LOCAL_ORDER_LEN),
            ("order_status", ctypes.c_int32),
            ("order_submit_status", ctypes.c_int32),
            ("order_type", ctypes.c_char),
        ]

    class EMTOrderInsertInfo(ctypes.Structure):
        _pack_ = 1
        _fields_ = [
            ("order_emt_id", ctypes.c_uint64),
            ("order_client_id", ctypes.c_uint32),
            ("ticker", ctypes.c_char * EMT_TICKER_LEN),
            ("market", ctypes.c_int32),
            ("price", ctypes.c_double),
            ("stop_price", ctypes.c_double),
            ("quantity", ctypes.c_int64),
            ("price_type", ctypes.c_int32),
            ("side", ctypes.c_uint8),
            ("position_effect", ctypes.c_uint8),
            ("order_source", ctypes.c_uint8),
            ("client_id", ctypes.c_uint8),
            ("business_type", ctypes.c_uint8),
            ("algorithm_type", ctypes.c_uint8),
            ("ep_id", ctypes.c_uint8),
            ("reserved", ctypes.c_char),
        ]

    class EMTQueryOrderReq(ctypes.Structure):
        _pack_ = 1
        _fields_ = [
            ("ticker", ctypes.c_char * EMT_TICKER_LEN),
            ("begin_time", ctypes.c_int64),
            ("end_time", ctypes.c_int64),
        ]


_SID_T = ctypes.CFUNCTYPE(None, ctypes.c_void_p, ctypes.POINTER(EMTRI), ctypes.c_int,
                          ctypes.c_bool, ctypes.c_uint64) if ctypes else None

# ─────────────────────────────────────────────
# API 状态
# ─────────────────────────────────────────────
_lib = None
_api_lock = threading.RLock()          # C API 非线程安全，所有调用串行
_created = False
_session_id = 0
_account = ""
_server = ""
_client_id = 1
_last_error = ""
_connect_error = ""
_connecting = False
_trading_day = ""

# request_id -> {"rows": [...], "event": Event, "err": str}
_waiters = {}
_waiter_lock = threading.Lock()
_req_seq = [0]

# 回调引用必须常驻，否则被 GC 后 C 层回调野指针
_cbs = []


def _next_rid():
    with _waiter_lock:
        _req_seq[0] += 1
        return _req_seq[0]


def _new_waiter():
    rid = _next_rid()
    w = {"rows": [], "event": threading.Event(), "err": ""}
    with _waiter_lock:
        _waiters[rid] = w
    return rid, w


def _drop_waiter(rid):
    with _waiter_lock:
        _waiters.pop(rid, None)


def _push(rid, row, is_last, err_info):
    with _waiter_lock:
        w = _waiters.get(rid)
    if w is None:
        return
    if err_info is not None:
        try:
            if err_info.contents.error_id:
                w["err"] = "%s %s" % (err_info.contents.error_id,
                                      err_info.contents.error_msg.decode("utf-8", "replace"))
        except Exception:
            pass
    if row is not None:
        w["rows"].append(row)
    if is_last:
        w["event"].set()


def _wait(w, timeout=15):
    got = w["event"].wait(timeout)
    if not got:
        return None, "查询超时（%.0fs 无响应）" % timeout
    return w["rows"], (w["err"] or None)


# ─────────────────────────────────────────────
# 回调实现
# ─────────────────────────────────────────────
if ctypes:

    @ctypes.CFUNCTYPE(None)
    def _cb_on_connected():
        _log("cb OnConnected")

    @ctypes.CFUNCTYPE(None, ctypes.c_int)
    def _cb_on_disconnected(reason):
        _log("cb OnDisconnected reason=%s" % reason)

    @ctypes.CFUNCTYPE(None, ctypes.POINTER(EMTRI))
    def _cb_on_error(err_info):
        try:
            if err_info and err_info.contents.error_id:
                _log("cb OnError %s %s" % (err_info.contents.error_id,
                                           err_info.contents.error_msg.decode("utf-8", "replace")))
        except Exception:
            pass

    @ctypes.CFUNCTYPE(None, ctypes.POINTER(EMTQueryAssetRsp), ctypes.POINTER(EMTRI),
                      ctypes.c_int, ctypes.c_bool, ctypes.c_uint64)
    def _cb_query_asset(asset, err_info, rid, is_last, sid):
        row = None
        if asset:
            a = asset.contents
            row = {
                "total_asset": a.total_asset,
                "buying_power": a.buying_power,
                "security_asset": a.security_asset,
                "withholding_amount": a.withholding_amount,
                "fund_buy_amount": a.fund_buy_amount,
                "fund_buy_fee": a.fund_buy_fee,
                "fund_sell_amount": a.fund_sell_amount,
                "fund_sell_fee": a.fund_sell_fee,
                "account_type": a.account_type,
            }
        _push(rid, row, is_last, err_info)

    @ctypes.CFUNCTYPE(None, ctypes.POINTER(EMTQueryStkPositionRsp), ctypes.POINTER(EMTRI),
                      ctypes.c_int, ctypes.c_bool, ctypes.c_uint64)
    def _cb_query_position(pos, err_info, rid, is_last, sid):
        row = None
        if pos:
            p = pos.contents
            qty = int(p.total_qty)
            cost = float(p.avg_price)
            row = {
                "ticker": p.ticker.decode("utf-8", "replace").strip("\x00 "),
                "name": p.ticker_name.decode("utf-8", "replace").strip("\x00 "),
                "market": p.market,
                "total_qty": qty,
                "sellable_qty": int(p.sellable_qty),
                "avg_price": cost,
                "yesterday_position": int(p.yesterday_position),
                # 成本金额：柜台不算这个，自己乘出来（仅用于持仓市值权重，不做盈亏）
                "cost_amount": round(cost * qty, 2) if qty else 0.0,
            }
        _push(rid, row, is_last, err_info)

    @ctypes.CFUNCTYPE(None, ctypes.POINTER(EMTOrderInfo), ctypes.POINTER(EMTRI),
                      ctypes.c_int, ctypes.c_bool, ctypes.c_uint64)
    def _cb_query_order(order, err_info, rid, is_last, sid):
        row = None
        if order:
            o = order.contents
            st = int(o.order_status)
            row = {
                "order_emt_id": int(o.order_emt_id),
                "ticker": o.ticker.decode("utf-8", "replace").strip("\x00 "),
                "market": o.market,
                "side": int(o.side),
                "price": float(o.price),
                "quantity": int(o.quantity),
                "qty_traded": int(o.qty_traded),
                "qty_left": int(o.qty_left),
                "trade_amount": float(o.trade_amount),
                "status": st,
                "status_text": ORDER_STATUS_TEXT.get(st, "未知(%s)" % st),
                "insert_time": str(int(o.insert_time)),
                "local_id": o.order_local_id.decode("utf-8", "replace").strip("\x00 "),
            }
        _push(rid, row, is_last, err_info)

    @ctypes.CFUNCTYPE(None, ctypes.POINTER(EMTOrderInfo), ctypes.POINTER(EMTRI),
                      ctypes.c_int, ctypes.c_bool, ctypes.c_uint64)
    def _cb_query_trade(trade, err_info, rid, is_last, sid):
        row = None
        if trade:
            o = trade.contents
            row = {
                "order_emt_id": int(o.order_emt_id),
                "ticker": o.ticker.decode("utf-8", "replace").strip("\x00 "),
                "market": o.market,
                "side": int(o.side),
                "price": float(o.price),
                "quantity": int(o.quantity),
                "trade_amount": float(o.trade_amount),
                "insert_time": str(int(o.insert_time)),
            }
        _push(rid, row, is_last, err_info)


def _api_last_error():
    """读 GetApiLastError，返回 (code, msg)。"""
    try:
        _lib.GetApiLastError.restype = ctypes.POINTER(EMTRI)
        p = _lib.GetApiLastError()
        if not p:
            return 0, ""
        return int(p.contents.error_id), p.contents.error_msg.decode("utf-8", "replace")
    except Exception as e:
        return -1, "读取错误信息失败: %s" % e


# ─────────────────────────────────────────────
# 初始化 / 登录
# ─────────────────────────────────────────────
def _ensure_api():
    """CreateTraderApi + RegistCallBack + 心跳。幂等。"""
    global _lib, _created, _last_error
    if _created:
        return True, ""
    if ctypes is None:
        return False, "ctypes 不可用"
    if not os.path.isdir(LIB_DIR):
        return False, "EMT 库目录不存在：%s" % LIB_DIR
    dll = os.path.join(LIB_DIR, "emt_trader_api_c.dll")
    if not os.path.exists(dll):
        return False, "找不到 emt_trader_api_c.dll（%s）" % dll
    try:
        os.add_dll_directory(LIB_DIR)      # emt_api.dll 同目录依赖
        _lib = ctypes.WinDLL(dll)
        # 订阅信息落盘目录（与 backend/data/terminal_launchers.json 同级的 data 目录）
        save_dir = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                                "data", "emtfast_session")
        os.makedirs(save_dir, exist_ok=True)
        _lib.CreateTraderApi.restype = ctypes.c_int
        _lib.CreateTraderApi.argtypes = [ctypes.c_uint8, ctypes.c_char_p, ctypes.c_int]
        r = _lib.CreateTraderApi(int(_client_id), save_dir.encode("mbcs"), EMT_LOG_LEVEL_ERROR)
        if r != 0:
            return False, "CreateTraderApi 失败（返回 %s），检查 msvcp140.dll / vcruntime140.dll 是否与 DLL 同目录" % r
        _created = True

        # 69 个回调：只挂用得到的，其余传 NULL（官方允许）
        slots = [None] * 69
        slots[0] = _cb_on_connected
        slots[1] = _cb_on_disconnected
        slots[2] = _cb_on_error
        slots[6] = _cb_query_order
        slots[8] = _cb_query_trade
        slots[10] = _cb_query_position
        slots[11] = _cb_query_asset
        # argtypes 必须用 c_void_p：各回调的 CFUNCTYPE 签名不同，ctypes 会按类型
        # 严格校验（实测报 argument N: expected CFunctionType instance），
        # 统一 cast 成裸指针传入（64 位下是 8 字节，截断会崩）。
        args = [ctypes.cast(s, ctypes.c_void_p) if s is not None else ctypes.c_void_p(None)
                for s in slots]
        _lib.RegistCallBack.restype = ctypes.c_int
        _lib.RegistCallBack.argtypes = [ctypes.c_void_p] * 69
        r = _lib.RegistCallBack(*args)
        if r != 0:
            return False, "RegistCallBack 失败（返回 %s）" % r

        _lib.SetHeartBeatInterval.restype = None
        _lib.SetHeartBeatInterval(10)

        _lib.GetApiVersion.restype = ctypes.c_char_p
        _log("初始化成功 api_version=%s client_id=%s save_dir=%s" % (
            _lib.GetApiVersion().decode(), _client_id, save_dir))
        return True, ""
    except OSError as e:
        _last_error = "DLL 加载失败: %s" % e
        return False, _last_error
    except Exception as e:
        _last_error = "初始化异常: %s" % traceback.format_exc()[-300:]
        return False, _last_error


def _do_connect(host, port, user, password, client_id=1, sock_type=EMT_PROTOCOL_TCP):
    global _session_id, _account, _server, _client_id, _connect_error, _trading_day, _connecting
    if _connecting:
        return False, "上一个连接请求仍在进行中"
    _connecting = True
    try:
        ok, msg = _ensure_api()
        if not ok:
            _connect_error = msg
            return False, msg
        with _api_lock:
            if _session_id:
                try:
                    _lib.Logout.restype = ctypes.c_int
                    _lib.Logout.argtypes = [ctypes.c_uint64]
                    _lib.Logout(_session_id)
                except Exception:
                    pass
                _session_id = 0
            _lib.Login.restype = ctypes.c_uint64
            _lib.Login.argtypes = [ctypes.c_char_p, ctypes.c_int, ctypes.c_char_p,
                                   ctypes.c_char_p, ctypes.c_int, ctypes.c_char_p,
                                   ctypes.c_void_p]
            t0 = time.time()
            sid = _lib.Login(host.encode("mbcs"), int(port), user.encode("mbcs"),
                             password.encode("mbcs"), int(sock_type), None, None)
            cost = time.time() - t0
            if not sid:
                code, emsg = _api_last_error()
                hint = LOGIN_ERR_HINT.get(code, "")
                _connect_error = "登录失败（%.1fs）：%s %s%s" % (
                    cost, code, emsg, ("　→ " + hint) if hint else "")
                _log(_connect_error)
                return False, _connect_error
            _session_id = int(sid)
            _account = user
            _server = "%s:%s" % (host, port)
            _client_id = int(client_id)
            _connect_error = ""
            try:
                _lib.GetTradingDay.restype = ctypes.c_char_p
                _trading_day = _lib.GetTradingDay().decode()
            except Exception:
                _trading_day = ""
            _log("登录成功 session_id=%s server=%s 交易日=%s 耗时%.1fs" % (
                _session_id, _server, _trading_day, cost))
            return True, ""
    finally:
        _connecting = False


def _do_disconnect():
    global _session_id
    with _api_lock:
        if not _session_id:
            return True, "本来就未连接"
        try:
            _lib.Logout.restype = ctypes.c_int
            _lib.Logout.argtypes = [ctypes.c_uint64]
            _lib.Logout(_session_id)
        except Exception as e:
            _log("Logout 异常: %s" % e)
        _session_id = 0
    return True, ""


def _require_login():
    if not _created:
        return "网关未初始化（先 connect）"
    if not _session_id:
        return "未登录（先 connect）"
    return ""


# ─────────────────────────────────────────────
# 命令实现
# ─────────────────────────────────────────────
def cmd_ping(req):
    _ok(req.get("id"), {"pong": True, "api_version": API_VERSION_FILE})


def cmd_status(req):
    ver = ""
    if _created:
        try:
            _lib.GetApiVersion.restype = ctypes.c_char_p
            ver = _lib.GetApiVersion().decode()
        except Exception:
            ver = ""
    _ok(req.get("id"), {
        "gateway_started": True,
        "api_ready": _created,
        "connected": bool(_session_id),
        "session_id": _session_id,
        "account": _account,
        "server": _server,
        "client_id": _client_id,
        "api_version": ver,
        "trading_day": _trading_day,
        "lib_dir": LIB_DIR,
        "last_error": _connect_error or _last_error,
    })


def cmd_connect(req):
    a = req.get("args") or {}
    host = (a.get("host") or "").strip()
    port = int(a.get("port") or 0)
    user = (a.get("user") or "").strip()
    pwd = a.get("password") or ""
    if not host or not port or not user:
        _err(req.get("id"), "缺少 host / port / user")
        return
    ok, msg = _do_connect(host, port, user, pwd, int(a.get("client_id") or 1),
                          int(a.get("sock_type") or EMT_PROTOCOL_TCP))
    if not ok:
        _err(req.get("id"), msg)
        return
    _ok(req.get("id"), {"session_id": _session_id, "trading_day": _trading_day,
                        "account": _account, "server": _server})


def cmd_disconnect(req):
    ok, msg = _do_disconnect()
    if not ok:
        _err(req.get("id"), msg)
        return
    _ok(req.get("id"), {"connected": False, "msg": msg})


def cmd_asset(req):
    e = _require_login()
    if e:
        _err(req.get("id"), e)
        return
    rid, w = _new_waiter()
    try:
        with _api_lock:
            _lib.QueryAsset.restype = ctypes.c_int
            _lib.QueryAsset.argtypes = [ctypes.c_uint64, ctypes.c_int]
            r = _lib.QueryAsset(_session_id, rid)
        if r != 0:
            _err(req.get("id"), "QueryAsset 发送失败（%s）" % r)
            return
        rows, err = _wait(w)
        if rows is None:
            _err(req.get("id"), err)
            return
        if err and not rows:
            _err(req.get("id"), err)
            return
        _ok(req.get("id"), rows[0] if rows else {})
    finally:
        _drop_waiter(rid)


def cmd_positions(req):
    e = _require_login()
    if e:
        _err(req.get("id"), e)
        return
    rid, w = _new_waiter()
    try:
        with _api_lock:
            _lib.QueryPosition.restype = ctypes.c_int
            _lib.QueryPosition.argtypes = [ctypes.c_char_p, ctypes.c_uint64, ctypes.c_int, ctypes.c_int]
            r = _lib.QueryPosition(None, _session_id, rid, 0)
        if r != 0:
            _err(req.get("id"), "QueryPosition 发送失败（%s）" % r)
            return
        rows, err = _wait(w)
        if rows is None:
            _err(req.get("id"), err)
            return
        if err and not rows:
            _err(req.get("id"), err)
            return
        _ok(req.get("id"), {"positions": rows, "count": len(rows)})
    finally:
        _drop_waiter(rid)


def cmd_orders(req):
    e = _require_login()
    if e:
        _err(req.get("id"), e)
        return
    rid, w = _new_waiter()
    try:
        q = EMTQueryOrderReq()
        ctypes.memset(ctypes.byref(q), 0, ctypes.sizeof(q))
        with _api_lock:
            _lib.QueryOrders.restype = ctypes.c_int
            _lib.QueryOrders.argtypes = [ctypes.POINTER(EMTQueryOrderReq), ctypes.c_uint64, ctypes.c_int]
            r = _lib.QueryOrders(ctypes.byref(q), _session_id, rid)
        if r != 0:
            _err(req.get("id"), "QueryOrders 发送失败（%s）" % r)
            return
        rows, err = _wait(w)
        if rows is None:
            _err(req.get("id"), err)
            return
        if err and not rows:
            _err(req.get("id"), err)
            return
        _ok(req.get("id"), {"orders": rows, "count": len(rows)})
    finally:
        _drop_waiter(rid)


def cmd_trades(req):
    e = _require_login()
    if e:
        _err(req.get("id"), e)
        return
    rid, w = _new_waiter()
    try:
        with _api_lock:
            _lib.QueryTrades.restype = ctypes.c_int
            _lib.QueryTrades.argtypes = [ctypes.c_void_p, ctypes.c_uint64, ctypes.c_int]
            r = _lib.QueryTrades(None, _session_id, rid)
        if r != 0:
            _err(req.get("id"), "QueryTrades 发送失败（%s）" % r)
            return
        rows, err = _wait(w)
        if rows is None:
            _err(req.get("id"), err)
            return
        if err and not rows:
            _err(req.get("id"), err)
            return
        _ok(req.get("id"), {"trades": rows, "count": len(rows)})
    finally:
        _drop_waiter(rid)


def cmd_insert_order(req):
    """下单。调用方（Flask 路由）必须先做二次确认 + 金额上限校验。"""
    e = _require_login()
    if e:
        _err(req.get("id"), e)
        return
    a = req.get("args") or {}
    ticker = (a.get("ticker") or "").strip()
    side = int(a.get("side") or 0)
    price = float(a.get("price") or 0)
    qty = int(a.get("quantity") or 0)
    market = int(a.get("market") or 0)
    if not ticker or side not in (SIDE_BUY, SIDE_SELL) or price <= 0 or qty <= 0:
        _err(req.get("id"), "参数不合法：需要 ticker / side(1买2卖) / price>0 / quantity>0")
        return
    if not market:
        # 按代码前缀推市场：6 开头沪，4/8 开头北，其余深
        if ticker.startswith("6"):
            market = MKT_SH_A
        elif ticker.startswith(("4", "8")):
            market = MKT_BJ_A
        else:
            market = MKT_SZ_A
    o = EMTOrderInsertInfo()
    ctypes.memset(ctypes.byref(o), 0, ctypes.sizeof(o))
    o.ticker = ticker.encode()
    o.market = market
    o.price = price
    o.quantity = qty
    o.price_type = PRICE_LIMIT
    o.side = side
    o.position_effect = 0
    o.business_type = int(a.get("business_type") or 0)      # 0 = 普通股票
    with _api_lock:
        _lib.InsertOrder.restype = ctypes.c_uint64
        _lib.InsertOrder.argtypes = [ctypes.POINTER(EMTOrderInsertInfo), ctypes.c_uint64]
        oid = _lib.InsertOrder(ctypes.byref(o), _session_id)
    if not oid:
        code, emsg = _api_last_error()
        _err(req.get("id"), "下单失败：%s %s" % (code, emsg))
        return
    _log("下单成功 order_emt_id=%s %s %s %s@%s" % (oid, "买" if side == 1 else "卖", ticker, qty, price))
    _ok(req.get("id"), {"order_emt_id": int(oid), "ticker": ticker, "side": side,
                        "price": price, "quantity": qty, "market": market})


def cmd_cancel_order(req):
    e = _require_login()
    if e:
        _err(req.get("id"), e)
        return
    oid = int((req.get("args") or {}).get("order_emt_id") or 0)
    if not oid:
        _err(req.get("id"), "缺少 order_emt_id")
        return
    with _api_lock:
        _lib.CancelOrder.restype = ctypes.c_uint64
        _lib.CancelOrder.argtypes = [ctypes.c_uint64, ctypes.c_uint64]
        cid = _lib.CancelOrder(oid, _session_id)
    if not cid:
        code, emsg = _api_last_error()
        _err(req.get("id"), "撤单失败：%s %s" % (code, emsg))
        return
    _ok(req.get("id"), {"order_cancel_emt_id": int(cid), "order_emt_id": oid})


_HANDLERS = {
    "ping": cmd_ping,
    "status": cmd_status,
    "connect": cmd_connect,
    "disconnect": cmd_disconnect,
    "asset": cmd_asset,
    "positions": cmd_positions,
    "orders": cmd_orders,
    "trades": cmd_trades,
    "insert_order": cmd_insert_order,
    "cancel_order": cmd_cancel_order,
}


# ─────────────────────────────────────────────
# socket 服务
# ─────────────────────────────────────────────
class _GatewayHandler(socketserver.StreamRequestHandler):
    def handle(self):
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
                handler = _HANDLERS.get(req.get("cmd"))
                if not handler:
                    _err(req.get("id", "_unknown"), "未知命令: %s" % req.get("cmd"))
                    continue
                try:
                    handler(req)
                except Exception:
                    _err(req.get("id", "_error"), "命令异常: %s" % traceback.format_exc()[-400:])
        except Exception:
            pass
        finally:
            _local.sock = None


class _ThreadedTCPServer(socketserver.ThreadingTCPServer):
    allow_reuse_address = True
    daemon_threads = True


def main():
    _log("== emtfast 网关启动 port=%s lib=%s ==" % (GATEWAY_PORT, LIB_DIR))
    ok, msg = _ensure_api()
    _log("预初始化: %s %s" % (ok, msg))
    server = _ThreadedTCPServer((BIND_HOST, GATEWAY_PORT), _GatewayHandler)
    sys.stderr.write("[emtfast-gw] 监听 %s:%s api_ready=%s %s\n" % (BIND_HOST, GATEWAY_PORT, ok, msg))
    sys.stderr.flush()
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.shutdown()


if __name__ == "__main__":
    main()
