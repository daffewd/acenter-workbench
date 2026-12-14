"""农业银行历史行情路由。

包含以下接口：
- /api/agbank/history    近5年日线数据（东方财富优先，自动降级 TuShare）
"""

import time
from datetime import datetime, timedelta

from flask import Blueprint, jsonify


def create_agbank_blueprint(deps):
    """创建农业银行历史行情 Blueprint。

    Args:
        deps (dict): 依赖字典，包含：
            fetch_eastmoney (callable): 东方财富通用数据拉取函数。

    Returns:
        Blueprint: Flask Blueprint 实例。
    """
    fetch_eastmoney = deps['fetch_eastmoney']

    AGBANK_SYMBOL = "601288"
    AGBANK_TS_CODE = "601288.SH"
    TUSHARE_TOKEN = "2e10cfa4a54ebd4fa67aa57302a495635ca2920d299f3f05d9b6c69a"

    agbank_bp = Blueprint('agbank', __name__)

    def _fetch_eastmoney():
        """通过东方财富 API 获取农业银行近5年日线数据（前复权）。

        Returns:
            list[dict] | None: K 线记录列表；拉取失败返回 None。
        """
        try:
            start_dt = datetime.now() - timedelta(days=5 * 365)
            start_str = start_dt.strftime("%Y%m%d")
            data = fetch_eastmoney(
                "http://push2his.eastmoney.com/api/qt/stock/kline/get",
                {
                    "secid": f"1.{AGBANK_SYMBOL}",
                    "fields1": "f1,f2,f3,f4,f5,f6",
                    "fields2": "f51,f52,f53,f54,f55,f56,f57,f58,f59,f60,f61",
                    "klt": 101, "fqt": 1,
                    "beg": start_str, "end": "20500101",
                    "ut": "fa5fd1943c7b386f172d6893dbfba10b",
                }
            )
            if not data:
                return None
            klines = data.get("data", {}).get("klines", [])
            if not klines:
                return None
            records = []
            for line in klines:
                parts = line.split(",")
                if len(parts) < 6:
                    continue
                records.append({
                    "date": parts[0],
                    "open": float(parts[1]),
                    "close": float(parts[2]),
                    "high": float(parts[3]),
                    "low": float(parts[4]),
                    "volume": float(parts[5]),
                })
            return records
        except Exception as e:
            print(f"[EastMoney AgBank Error] {e}")
            return None

    def _fetch_tushare():
        """通过 TuShare Pro 获取农业银行近5年日线数据。

        Returns:
            list[dict] | None: K 线记录列表；拉取失败返回 None。
        """
        try:
            import tushare as ts
            pro = ts.pro_api(TUSHARE_TOKEN)
            end_date = datetime.now().strftime("%Y%m%d")
            start_date = (datetime.now() - timedelta(days=5 * 365)).strftime("%Y%m%d")
            df = pro.daily(ts_code=AGBANK_TS_CODE, start_date=start_date, end_date=end_date)
            if df is None or df.empty:
                return None
            df = df.sort_values("trade_date").reset_index(drop=True)
            df["date"] = df["trade_date"].apply(lambda x: f"{x[:4]}-{x[4:6]}-{x[6:]}")
            records = df[["date", "open", "close", "high", "low", "vol"]].rename(
                columns={"vol": "volume"}
            ).to_dict(orient="records")
            return records
        except Exception as e:
            print(f"[TuShare AgBank Error] {e}")
            return None

    @agbank_bp.route('/api/agbank/history')
    def api_agbank_history():
        """农业银行近5年日线数据，东方财富优先，失败自动切换 TuShare Pro。

        Returns:
            JSON: {code, source, data: list[{date, open, close, high, low, volume}], ts}

        Raises:
            500: 两个数据源均失败。
        """
        data = _fetch_eastmoney()
        source = "eastmoney"
        if not data:
            data = _fetch_tushare()
            source = "tushare"
        if not data:
            return jsonify({"code": 1, "msg": "两个数据源均获取失败，请检查网络或 API 密钥"}), 500
        return jsonify({"code": 0, "msg": "ok", "source": source, "data": data, "ts": int(time.time())})

    return agbank_bp
