# -*- coding: utf-8 -*-
"""东财掘金(gm SDK) 一次性查询测试：资金 + 持仓。
用 finacal/venv_emt 的 python 运行（gm SDK 装在该 venv）。
"""
import json
import os
import sys

from gm.api import set_token, get_cash, get_position

STORAGE = os.path.join(os.environ.get("USERPROFILE", ""), ".emgm3", "storage.json")
ACCOUNT_ID = os.environ.get("EMT_ACCOUNT_ID", "d3c3bbcf-9031-4e67-871b-8fde10df7d59")

token = json.load(open(STORAGE, encoding="utf-8")).get("tokenMemo", "")
if not token:
    print("NO_TOKEN")
    sys.exit(1)
set_token(token)

try:
    cash = get_cash(account_id=ACCOUNT_ID)
    if isinstance(cash, dict):
        keys = ("account_id", "account_name", "nav", "cash", "frozen_cash",
                "market_value", "available", "pnl_ratio")
        print("CASH:", json.dumps({k: cash.get(k) for k in keys if k in cash},
                                  ensure_ascii=False, default=str))
    else:
        print("CASH:", repr(cash)[:300])
except Exception as e:
    print("CASH_ERR:", type(e).__name__, str(e)[:200])

try:
    pos = get_position(account_id=ACCOUNT_ID)
    print("POS_COUNT:", len(pos) if pos is not None else None)
    for p in (pos or [])[:20]:
        if isinstance(p, dict):
            print("POS:", json.dumps(
                {k: p.get(k) for k in ("symbol", "sec_name", "volume", "available",
                                        "price", "cost_price", "market_value",
                                        "pnl", "pnl_ratio", "side") if k in p},
                ensure_ascii=False, default=str))
        else:
            print("POS:", repr(p)[:300])
except Exception as e:
    print("POS_ERR:", type(e).__name__, str(e)[:200])
