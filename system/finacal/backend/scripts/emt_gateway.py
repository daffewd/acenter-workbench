# -*- coding: utf-8 -*-
"""东财掘金（Eastmoney Goldminer3 / gm SDK）网关：用 venv_emt Python 3.8 跑，常驻。
通过 TCP socket 与 finacal（本机或 Docker 容器）通信。
协议与 qmt_gateway.py 一致：每行一个 JSON 请求，每行一个 JSON 响应。

请求：{"id": "<uuid>", "cmd": "<command>", "args": {...}}
响应：{"id": "<uuid>", "ok": true/false, "data": ..., "error": "..."}

支持命令：
  - ping                      健康检查
  - status                    连接状态（账户/资金校验）
  - quotes   args.symbols     批量实时行情（current）
  - account                   账户资金
  - positions                 持仓
  - orders                    当日委托（网关会话缓存；gm 查询接口不适用于独立模式）
  - place_order  args.symbol  下单（limit/market）
                  args.side   buy / sell
                  args.price
                  args.quantity
                  args.order_type
  - cancel_order  args.order_id  撤单（cl_ord_id）

独立模式要点（实测结论）：
  - set_token 后无需 run()，order_volume / get_cash / get_position / current 直接可用；
  - 账户 ID 是 UUID（非交易数据目录名 '11939'，那其实是用户 ID），下单 account 参数
    传 UUID 或用户 ID 均可被服务端接受，查询接口只认 UUID；
  - get_orders/get_unfinished_orders 走策略会话，独立模式返回空，故用会话内缓存替代。

启动：用 finacal/venv_emt 的 python.exe 运行本脚本（gm SDK 装在该 venv）。
"""
import sys
import os
import json
import time
import threading
import traceback

if sys.stdout is None:
    sys.stdout = open(os.devnull, "w")
if sys.stderr is None:
    sys.stderr = open(os.devnull, "w")

# gm SDK 依赖的常量
from gm.api import (set_token, get_cash, get_position, order_volume, order_cancel,
                    current, OrderSide_Buy, OrderSide_Sell, OrderType_Limit,
                    OrderType_Market, PositionEffect_Open, PositionEffect_Close)

# 仿真账户 ID（UUID，用户 11939 的默认仿真账户，账户名 840100001105）
# 可用环境变量 EMT_ACCOUNT_ID 覆盖
ACCOUNT_ID = os.environ.get("EMT_ACCOUNT_ID", "d3c3bbcf-9031-4e67-871b-8fde10df7d59")
# token 来源：掘金终端 Electron storage
STORAGE_PATH = os.path.join(os.environ.get("USERPROFILE", ""), ".emgm3", "storage.json")

GATEWAY_PORT = int(os.environ.get("EMT_GW_PORT", "57801"))
BIND_HOST = os.environ.get("EMT_GW_BIND", "0.0.0.0")

# gm C SDK 调用串行化锁（C 层非线程安全）
_gm_lock = threading.Lock()
# 输出锁，保证 socket 写入原子
_write_lock = threading.Lock()
# 线程局部：当前连接的 socket 文件对象
_local = threading.local()

_connected = False
_connect_error = None

# 网关会话内委托缓存（替代不可用的 get_orders）
_session_orders = []

LOG_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)), "emt_gateway.log")


def _log(msg):
    try:
        with open(LOG_PATH, "a", encoding="utf-8") as f:
            f.write("[%s] %s\n" % (time.strftime("%Y-%m-%d %H:%M:%S"), msg))
    except Exception:
        pass


def _emit(obj):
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
    _emit({"id": req_id, "ok": False, "error": str(msg)[:500]})


def _to_gm_symbol(symbol):
    """finacal 6 位代码 -> gm 代码（SHSE.600519 / SZSE.000001）。"""
    s = str(symbol).strip().upper()
    if "." in s:
        # 已带后缀：600519.SH -> SHSE.600519
        if s.endswith(".SH") or s.endswith(".SZ"):
            code, _, suf = s.partition(".")
            return ("SHSE." if suf == "SH" else "SZSE.") + code
        return s
    if s.isdigit() and len(s) == 6:
        if s.startswith(("60", "68", "11", "50", "51", "52", "56", "58")):
            return "SHSE." + s
        return "SZSE." + s
    return s


def _from_gm_symbol(gs):
    """gm 代码 -> 6 位纯数字代码。"""
    s = str(gs or "")
    if "." in s:
        return s.split(".", 1)[1]
    return s


# ─────────────────────────────────────────────
# 命令实现
# ─────────────────────────────────────────────

def cmd_ping(req):
    _ok(req["id"], {"pong": True, "ts": time.time()})


def cmd_status(req):
    result = {
        "connected": _connected,
        "account_id": ACCOUNT_ID,
        "error": _connect_error,
        "n_session_orders": len(_session_orders),
    }
    if _connected:
        with _gm_lock:
            try:
                cash = get_cash(account_id=ACCOUNT_ID)
                result["nav"] = cash.get("nav")
                result["available"] = cash.get("available")
                result["account_name"] = cash.get("account_name")
            except Exception as e:
                result["error"] = "资金查询失败: %s" % e
    _ok(req["id"], result)


def cmd_account(req):
    if not _connected:
        _err(req["id"], "网关未连接掘金交易服务")
        return
    with _gm_lock:
        try:
            cash = get_cash(account_id=ACCOUNT_ID)
        except Exception as e:
            _err(req["id"], "资金查询失败: %s" % e)
            return
    _ok(req["id"], {
        "account_id": cash.get("account_id"),
        "account_name": cash.get("account_name"),
        "nav": cash.get("nav"),
        "available": cash.get("available"),
        "market_value": cash.get("market_value"),
        "frozen": cash.get("frozen"),
        "order_frozen": cash.get("order_frozen"),
        "pnl": cash.get("pnl"),
        "cum_pnl": cash.get("cum_pnl"),
        "cum_commission": cash.get("cum_commission"),
        "updated_at": cash.get("updated_at"),
    })


def cmd_positions(req):
    if not _connected:
        _err(req["id"], "网关未连接掘金交易服务")
        return
    with _gm_lock:
        try:
            pos = get_position(account_id=ACCOUNT_ID) or []
        except Exception as e:
            _err(req["id"], "持仓查询失败: %s" % e)
            return
    out = []
    for p in pos:
        out.append({
            "symbol": _from_gm_symbol(p.get("symbol")),
            "gm_symbol": p.get("symbol"),
            "side": p.get("side"),
            "volume": p.get("volume"),
            "available_now": p.get("available_now"),
            "vwap": p.get("vwap"),
            "market_value": p.get("market_value"),
            "fpnl": p.get("fpnl"),
        })
    _ok(req["id"], {"positions": out})


def cmd_quotes(req):
    if not _connected:
        _err(req["id"], "网关未连接掘金行情服务")
        return
    symbols = (req.get("args") or {}).get("symbols") or []
    if not symbols:
        _ok(req["id"], {})
        return
    gm_syms = ",".join(_to_gm_symbol(s) for s in symbols)
    with _gm_lock:
        try:
            ticks = current(symbols=gm_syms) or []
        except Exception as e:
            _err(req["id"], "行情查询失败: %s" % e)
            return
    out = {}
    for t in ticks:
        quotes = t.get("quotes") or []
        out[_from_gm_symbol(t.get("symbol"))] = {
            "symbol": _from_gm_symbol(t.get("symbol")),
            "price": t.get("price"),
            "open": t.get("open"),
            "high": t.get("high"),
            "low": t.get("low"),
            "cum_volume": t.get("cum_volume"),
            "cum_amount": t.get("cum_amount"),
            "bid_p": quotes[0].get("bid_p") if quotes else None,
            "bid_v": quotes[0].get("bid_v") if quotes else None,
            "ask_p": quotes[0].get("ask_p") if quotes else None,
            "ask_v": quotes[0].get("ask_v") if quotes else None,
            "created_at": t.get("created_at"),
        }
    _ok(req["id"], out)


def cmd_orders(req):
    """当日委托：返回网关会话内缓存（gm 独立模式无法查询服务端委托）。"""
    _ok(req["id"], {"orders": list(reversed(_session_orders)),
                    "note": "独立模式委托为网关会话缓存，不含终端手工委托"})


def cmd_place_order(req):
    if not _connected:
        _err(req["id"], "网关未连接掘金交易服务")
        return
    args = req.get("args") or {}
    symbol = _to_gm_symbol(args.get("symbol", ""))
    side = str(args.get("side", "buy")).lower()
    price = float(args.get("price") or 0)
    volume = int(args.get("quantity") or 0)
    order_type = str(args.get("order_type") or "limit").lower()

    if not symbol or volume <= 0:
        _err(req["id"], "参数无效：symbol=%s quantity=%s" % (symbol, volume))
        return
    if order_type == "limit" and price <= 0:
        _err(req["id"], "限价单价格必须大于 0")
        return

    if side == "buy":
        gm_side, effect = OrderSide_Buy, PositionEffect_Open
    elif side == "sell":
        gm_side, effect = OrderSide_Sell, PositionEffect_Close
    else:
        _err(req["id"], "side 必须为 buy / sell")
        return

    gm_ot = OrderType_Limit if order_type == "limit" else OrderType_Market
    px = price if order_type == "limit" else 0

    with _gm_lock:
        try:
            r = order_volume(symbol=symbol, volume=volume, side=gm_side,
                             order_type=gm_ot, position_effect=effect,
                             price=px, account=ACCOUNT_ID)
        except Exception as e:
            _log("place_order err: %s" % traceback.format_exc())
            _err(req["id"], "下单失败: %s" % e)
            return
    if not r:
        _err(req["id"], "下单返回空")
        return
    o = r[0] if isinstance(r, list) else r
    # 记入会话缓存
    rec = {
        "order_id": o.get("cl_ord_id"),
        "cl_ord_id": o.get("cl_ord_id"),
        "symbol": _from_gm_symbol(o.get("symbol")),
        "gm_symbol": o.get("symbol"),
        "side": "buy" if o.get("side") == OrderSide_Buy else "sell",
        "price": o.get("price"),
        "volume": o.get("volume"),
        "filled_volume": o.get("filled_volume"),
        "status": o.get("status"),
        "ord_rej_reason_detail": o.get("ord_rej_reason_detail"),
        "created_at": o.get("created_at"),
    }
    _session_orders.append(rec)
    if len(_session_orders) > 500:
        del _session_orders[:len(_session_orders) - 500]
    _log("place_order: %s %s %s x%s @%s -> %s" % (
        side, symbol, volume, rec["symbol"], px, rec["cl_ord_id"]))
    _ok(req["id"], {"order": rec})


def cmd_cancel_order(req):
    if not _connected:
        _err(req["id"], "网关未连接掘金交易服务")
        return
    args = req.get("args") or {}
    oid = str(args.get("order_id") or "")
    if not oid:
        _err(req["id"], "缺少 order_id（cl_ord_id）")
        return
    with _gm_lock:
        try:
            order_cancel([{"cl_ord_id": oid, "account_id": ACCOUNT_ID}])
        except Exception as e:
            _log("cancel err: %s" % traceback.format_exc())
            _err(req["id"], "撤单失败: %s" % e)
            return
    # 更新会话缓存状态（5 = 已撤）
    for rec in _session_orders:
        if rec.get("cl_ord_id") == oid:
            rec["status"] = 5
    _log("cancel_order: %s" % oid)
    _ok(req["id"], {"cancelled": True, "order_id": oid})


_HANDLERS = {
    "ping": cmd_ping,
    "status": cmd_status,
    "quotes": cmd_quotes,
    "account": cmd_account,
    "positions": cmd_positions,
    "orders": cmd_orders,
    "place_order": cmd_place_order,
    "cancel_order": cmd_cancel_order,
}


# ─────────────────────────────────────────────
# socket 服务
# ─────────────────────────────────────────────

import socketserver


class _GatewayHandler(socketserver.StreamRequestHandler):
    """每个 TCP 连接的请求处理：每行一个 JSON 请求，返回每行一个 JSON 响应。"""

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
                except Exception as e:
                    _err(req.get("id", "_error"), "命令异常: %s" % traceback.format_exc()[-400:])
        except Exception:
            pass
        finally:
            _local.sock = None


class _ThreadedTCPServer(socketserver.ThreadingTCPServer):
    allow_reuse_address = True
    daemon_threads = True


def _auto_connect():
    """set_token + 等待 C 层就绪 + get_cash 校验。"""
    global _connected, _connect_error
    try:
        with open(STORAGE_PATH, encoding="utf-8") as f:
            token = json.load(f).get("tokenMemo", "")
        if not token:
            _connect_error = "storage.json 中无 tokenMemo（掘金终端未登录？）"
            return False
        set_token(token)
        # C 层连接交易/行情服务需要数秒
        for i in range(15):
            time.sleep(1)
            try:
                with _gm_lock:
                    cash = get_cash(account_id=ACCOUNT_ID)
                if cash and cash.get("account_id"):
                    _connected = True
                    _connect_error = None
                    _log("_auto_connect: 成功 account=%s name=%s nav=%s" % (
                        cash.get("account_id"), cash.get("account_name"), cash.get("nav")))
                    return True
            except Exception as e:
                _connect_error = "get_cash 重试 %d: %s" % (i, e)
        _connect_error = _connect_error or "15s 内资金查询未成功"
        return False
    except Exception as e:
        _connect_error = "连接异常: %s" % e
        return False


def main():
    _log("main: 启动，账户=%s，开始自动连接..." % ACCOUNT_ID)
    connected = _auto_connect()
    _log("main: 自动连接结果=%s err=%s" % (connected, _connect_error))
    server = _ThreadedTCPServer((BIND_HOST, GATEWAY_PORT), _GatewayHandler)
    sys.stderr.write("[emt-gw] 监听 %s:%s, connected=%s\n" % (BIND_HOST, GATEWAY_PORT, connected))
    sys.stderr.flush()
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.shutdown()


if __name__ == "__main__":
    main()
