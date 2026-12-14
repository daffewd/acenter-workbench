# -*- coding: utf-8 -*-
"""ptrade agent：跑在 PTrade 客户端内置 Python（研究/策略环境）里的对端脚本。

PTrade 的交易 API（get_trades / get_positions / order / cancel_order 等）只能在
PTrade 客户端进程内调用，无法像 xtquant / gm SDK 那样外部直连，所以：
  ptrade_gateway.py（本机常驻，57802 给 finacal / 57803 收 agent）
      ^____ 本脚本在 PTrade 客户端内反向 TCP 连入 57803，把网关转发来的命令
            用 ptrade API 执行后回传。

用法（PTrade 研究环境/策略里）：
  1. 把本文件内容粘到 PTrade 研究环境执行，或放进策略目录；
  2. 确保本机已运行 ptrade_gateway.py；
  3. 运行 main() —— agent 常驻反向连接，断线自动重连。

注意：
  - PTrade 内置 Python 通常无第三方库，本脚本只用标准库；
  - 阻塞式 while 循环在策略环境里会占住线程，推荐在「研究环境」里跑；
  - 不同券商 PTrade 版本 API 略有差异，_handle 里的函数按需适配。
"""
import socket
import json
import time
import traceback

GW_HOST = "127.0.0.1"
GW_PORT = 57803
ACCOUNT = ""          # 资金账号，登录后可在 PTrade 里查看；留空则上报空串
RECONNECT_WAIT = 5    # 断线重连间隔秒


# ── ptrade API 适配层：按你的 PTrade 版本实现/调整 ─────────────────────────
def api_account():
    # PTrade: get_balance() / get_cash() 视版本
    from ptrade_api import get_balance   # noqa: 占位，按实际环境调整 import 方式
    b = get_balance()
    return {"available": b.m_dAvailable, "total": b.m_dBalance,
            "market_value": b.m_dMarketValue}


def api_positions():
    from ptrade_api import get_positions
    return [{"symbol": p.m_strInstrumentID, "qty": p.m_nVolume,
             "can_use": p.m_nCanUseVolume, "avg_cost": p.m_dOpenPrice,
             "market_value": p.m_dMarketValue}
            for p in (get_positions() or [])]


def api_orders():
    from ptrade_api import get_orders
    return [{"order_id": o.m_strOrderID, "symbol": o.m_strInstrumentID,
             "side": o.m_EntrustDirection, "price": o.m_dPrice,
             "qty": o.m_nVolume, "status": o.m_EnOrderStatus}
            for o in (get_orders() or [])]


def api_trades():
    from ptrade_api import get_trades
    return [{"trade_id": t.m_strTrdBizIndex, "symbol": t.m_strInstrumentID,
             "side": t.m_EntrustDirection, "price": t.m_dTrdPrice,
             "qty": t.m_nTrdVolume} for t in (get_trades() or [])]


def api_place_order(args):
    from ptrade_api import order
    side = 23 if str(args.get("side", "buy")).lower() == "buy" else 24
    oid = order(symbol=args["symbol"], side=side,
                price=float(args["price"]), volume=int(args["quantity"]))
    return {"order_id": oid}


def api_cancel_order(args):
    from ptrade_api import cancel_order
    cancel_order(args["order_id"])
    return {"cancelled": args["order_id"]}


def api_quotes(args):
    # PTrade 行情接口按版本差异较大（get_snapshot / get_market_data），按需适配
    from ptrade_api import get_snapshot
    syms = args.get("symbols") or []
    return get_snapshot(syms)


def api_kline(args):
    from ptrade_api import get_market_data
    return get_market_data(symbol=args["symbol"], count=int(args.get("days", 120)),
                           period="1d")


# ── 命令分发 ────────────────────────────────────────────────────────────────
HANDLERS = {
    "account": lambda a: api_account(),
    "positions": lambda a: api_positions(),
    "orders": lambda a: api_orders(),
    "trades": lambda a: api_trades(),
    "place_order": api_place_order,
    "cancel_order": api_cancel_order,
    "quotes": api_quotes,
    "kline": api_kline,
}


def _handle(msg):
    cmd = msg.get("cmd", "")
    fn = HANDLERS.get(cmd)
    if fn is None:
        return {"id": msg.get("id", ""), "ok": False, "error": "unknown cmd: %s" % cmd}
    try:
        return {"id": msg.get("id", ""), "ok": True, "data": fn(msg.get("args") or {})}
    except Exception as e:
        return {"id": msg.get("id", ""), "ok": False,
                "error": "%s: %s" % (type(e).__name__, e)}


def serve_once(sock):
    """连上网关后：先发 _hello，然后循环读命令、执行、回传。返回 False 表示断开。"""
    sock.sendall((json.dumps({"id": "", "cmd": "_hello",
                              "args": {"account": ACCOUNT}}) + "\n").encode("utf-8"))
    buf = b""
    while True:
        chunk = sock.recv(4096)
        if not chunk:
            return False
        buf += chunk
        while b"\n" in buf:
            line, buf = buf.split(b"\n", 1)
            line = line.decode("utf-8", "replace").strip()
            if not line:
                continue
            try:
                msg = json.loads(line)
            except Exception:
                continue
            resp = _handle(msg)
            sock.sendall((json.dumps(resp, ensure_ascii=False) + "\n").encode("utf-8"))


def main():
    while True:
        try:
            s = socket.create_connection((GW_HOST, GW_PORT), timeout=10)
            s.settimeout(None)
            print("[ptrade-agent] 已连入网关 %s:%d" % (GW_HOST, GW_PORT))
            alive = serve_once(s)
            if not alive:
                print("[ptrade-agent] 网关断开，%ds 后重连" % RECONNECT_WAIT)
        except Exception as e:
            print("[ptrade-agent] 连接失败: %s，%ds 后重连" % (e, RECONNECT_WAIT))
            traceback.print_exc()
        time.sleep(RECONNECT_WAIT)


if __name__ == "__main__":
    main()
