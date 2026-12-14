# -*- coding: utf-8 -*-
"""股票名称表（stock_names）同步 + 预测记录名称回填。

背景:
    stock_names 只在首次打开股票列表（/api/stocklist）时从外部源整表写入，
    之后没有任何任务维护它。实测表内 5530 行全部停留在写入当天（2026-06-01），
    此后上市的新股（如 001232 嘉立创）在涨停预测表格里名称列一直空白——
    而 limit_up_predictor._enrich_name 只认这张表，没有别的兜底。

策略:
    增量 upsert（INSERT OR REPLACE），绝不 DELETE 旧行。外部名册接口抖动时保持
    原表不动——一次网络失败就把 5500 只股票清空是不可接受的。

调用点:
    - routes/qfq.py：每日 16:30 定时增量本来就要拉一次名册（fetch_zzshare_a_stocks），
      顺手把返回的 name 落库，零额外请求。
    - scripts/sync_stock_names.py：手动/一次性补齐。
    - 涨停预测的验证任务：顺带回填历史预测里空白的 name。
"""

from datetime import datetime


def sync_stock_names(conn, names=None, market="A股"):
    """把名册数据增量写入 stock_names。

    Args:
        conn: sqlite 连接（本函数不 commit，由调用方决定事务边界）。
        names: [{"symbol": str, "name": str}]；None 时现场调用 zzshare 名册接口。
        market: 市场标签，默认「A股」。

    Returns:
        dict: {"upserted": int, "total": int, "source": str}
              source ∈ {"given", "zzshare", "none"}；none 表示拿不到数据、未做改动。
    """
    rows = names
    source = "given"
    if not rows:
        try:
            from core.data_service import fetch_zzshare_a_stocks
            rows = fetch_zzshare_a_stocks()
            source = "zzshare"
        except Exception as e:  # 网络/依赖缺失都不该让调用方崩
            print(f"[stock_name_sync] 拉取名册失败: {e}")
            rows = []
    pairs = []
    seen = set()
    for item in (rows or []):
        if isinstance(item, dict):
            code = str(item.get("symbol") or "").strip()
            name = str(item.get("name") or "").strip()
        else:
            continue
        if code and name and code not in seen:
            pairs.append((code, market, name, datetime.now().isoformat(timespec="seconds")))
            seen.add(code)
    if not pairs:
        return {"upserted": 0, "total": 0, "source": "none"}
    conn.executemany(
        "INSERT OR REPLACE INTO stock_names(symbol, market, name, updated_at) "
        "VALUES(?,?,?,?)",
        pairs,
    )
    return {"upserted": len(pairs), "total": len(pairs), "source": source}


def backfill_prediction_names(conn):
    """把 limit_up_predictions 里空名称的行按 stock_names 回填。

    只改 name 为空的行，已有名称（含生成时写对的、含 ST/退市标记）一律不动——
    避免用新名称覆盖掉历史记录里的「*ST」等当时状态。

    Returns:
        int: 回填行数（调用方负责 commit）。
    """
    try:
        cur = conn.execute(
            "UPDATE limit_up_predictions "
            "SET name = (SELECT n.name FROM stock_names n "
            "           WHERE n.symbol = limit_up_predictions.symbol) "
            "WHERE (name IS NULL OR TRIM(name) = '') "
            "  AND EXISTS (SELECT 1 FROM stock_names n2 "
            "              WHERE n2.symbol = limit_up_predictions.symbol "
            "                AND TRIM(COALESCE(n2.name,'')) <> '')"
        )
        return cur.rowcount or 0
    except Exception as e:
        print(f"[stock_name_sync] 回填预测名称失败: {e}")
        return 0
