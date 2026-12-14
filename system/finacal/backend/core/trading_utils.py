"""交易日与 A 股成交规则工具。

交易日：优先从 qfq_daily 表的 distinct date 推导（零外部依赖），
qfq_daily 未覆盖的日期用周末规则降级判断。

成交模型：T+1、100 股整手、涨跌停/停牌不可成交、佣金（含最低 5 元）、
卖出印花税、过户费、滑点。两套回测共用本模块，保证成本口径一致。
"""

from __future__ import annotations

import json
import sqlite3
from dataclasses import dataclass, asdict
from datetime import date, datetime, timedelta
from functools import lru_cache
from pathlib import Path

# 工作日到中文
_WEEKDAY_CN = {0: "一", 1: "二", 2: "三", 3: "四", 4: "五", 5: "六", 6: "日"}

# qfq_daily 表中的所有交易日集合（惰性加载，启动时预热）
_trading_days: set[date] | None = None
_db_path: str | None = None


@lru_cache(maxsize=256)
def is_weekend(d: date) -> bool:
    """True 表示周六或周日（非交易日）。"""
    return d.weekday() >= 5


@lru_cache(maxsize=1024)
def is_trading_day_from_db(d: date) -> bool:
    """基于内存缓存的 qfq_daily 交易日集合判断。"""
    if _trading_days is not None:
        return d in _trading_days
    return False


def set_db_path(path: str):
    """设置 qfq_daily 数据库路径，供预热使用。"""
    global _db_path
    _db_path = path


# 交易日集合的 sidecar 缓存（跟 DB 同目录，几十 KB）
_TRADE_CACHE_NAME = "trading_days_cache.json"


def _cache_path() -> str | None:
    if not _db_path:
        return None
    return str(Path(_db_path).with_name(_TRADE_CACHE_NAME))


def _load_cache() -> tuple[str, set[date]] | None:
    """读 sidecar 缓存，损坏/缺失一律返回 None（调用方退化为全量扫描）。"""
    p = _cache_path()
    if not p:
        return None
    try:
        with open(p, "r", encoding="utf-8") as f:
            raw = json.load(f)
        mx = str(raw.get("max") or "")
        days = set()
        for s in raw.get("days") or []:
            try:
                days.add(date.fromisoformat(str(s)))
            except ValueError:
                pass
        return (mx, days) if days else None
    except Exception:
        return None


def _save_cache(mx: str, days: set[date]):
    p = _cache_path()
    if not p:
        return
    try:
        tmp = p + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump({"max": mx, "days": sorted(d.isoformat() for d in days)}, f)
        Path(tmp).replace(p)
    except Exception:
        pass


def warmup(conn: sqlite3.Connection | None = None):
    """预热：从 qfq_daily 加载所有交易日到内存（带磁盘缓存，冷启不再全表扫描）。

    qfq_daily 有 1600 万行，`SELECT DISTINCT date` 走索引也要 8~29s（冷页缓存更久），
    而这一步卡在 Flask 开始监听之前 —— 整个服务就等它，页面期间连 58006 被拒（WinError 10061）。
    改为三级策略：
      1. 先读 sidecar 缓存（`trading_days_cache.json`，几十 KB，毫秒级）；
      2. `SELECT MAX(date)` 走 idx_qfq_date，O(1)，判断缓存是否已最新；
      3. 只在新交易日出现时增量查 `date > 缓存最大日`（只扫索引尾部，通常几毫秒）。
    缓存缺失/损坏 → 退化为全量 DISTINCT，行为与旧版完全一致。
    """
    global _trading_days
    conn2 = None
    try:
        if conn:
            c = conn.cursor()
        elif _db_path:
            conn2 = sqlite3.connect(_db_path, timeout=10)
            c = conn2.cursor()
        else:
            return  # 没有路径也没有 conn，无法预热

        cached = _load_cache()
        try:
            db_max = c.execute("SELECT MAX(date) FROM qfq_daily").fetchone()[0]
        except sqlite3.OperationalError:
            db_max = None                       # 表不存在 → 退化为周末判断

        if db_max is None:
            _trading_days = cached[1] if cached else set()
            return

        db_max = str(db_max)

        # 缓存已是最新：直接用，零扫描
        if cached and cached[0] and cached[0] >= db_max:
            _trading_days = cached[1]
            return

        # 增量：只取缓存之后的新日期
        if cached and cached[0]:
            rows = c.execute("SELECT DISTINCT date FROM qfq_daily WHERE date > ?",
                             (cached[0],)).fetchall()
            days = set(cached[1])
        else:
            rows = c.execute("SELECT DISTINCT date FROM qfq_daily").fetchall()
            days = set()

        for (dstr,) in rows:
            try:
                days.add(date.fromisoformat(str(dstr)))
            except ValueError:
                pass

        _trading_days = days
        _save_cache(db_max, days)
    except sqlite3.OperationalError:
        # 表不存在，退化为周末判断
        pass
    finally:
        if conn2 is not None:
            conn2.close()


def is_trading_day(d: date) -> bool:
    """判断某天是否为 A 股交易日。

    优先查 qfq_daily 内存集合，未命中时降级为周末判断。
    """
    if is_trading_day_from_db(d):
        return True
    # 降级：qfq_daily 里没有这一天（可能是未来日期或表为空），用周末判断
    return not is_weekend(d)


def is_today_trading_day() -> bool:
    """判断今天是否为交易日。"""
    return is_trading_day(date.today())


def last_trading_day(ref: date | None = None) -> date | None:
    """返回 ref（默认昨天）向前最近的一个交易日。"""
    if ref is None:
        ref = date.today() - timedelta(days=1)
    d = ref
    for _ in range(30):  # 最多回溯 30 天，防止死循环
        if is_trading_day(d):
            return d
        d -= timedelta(days=1)
    return None


def latest_trading_day() -> date | None:
    """返回最近一个已过去的交易日（含今天如果今天是交易日）。"""
    td = date.today()
    if is_trading_day(td):
        return td
    return last_trading_day(td)


def latest_trading_day_str(fmt: str = "%Y-%m-%d") -> str | None:
    """最近交易日，返回字符串。"""
    d = latest_trading_day()
    return d.strftime(fmt) if d else None


def list_trading_days(start: date, end: date) -> list[date]:
    """返回 [start, end] 范围内的交易日列表（递增）。"""
    result = []
    d = start
    while d <= end:
        if is_trading_day(d):
            result.append(d)
        d += timedelta(days=1)
    return result


def _next_trading_day(date_str: str) -> str:
    """向后查找下一个交易日 (YYYMMDD 入，YYYMMDD 出)。"""
    try:
        d = datetime.strptime(date_str, "%Y%m%d").date()
    except ValueError:
        d = datetime.strptime(date_str, "%Y-%m-%d").date()
    for _ in range(30):
        d += timedelta(days=1)
        if is_trading_day(d):
            return d.strftime("%Y%m%d")
    return date_str  # fallback


def weekday_cn(d: date | None = None) -> str:
    """返回中文星期，如'周二'。"""
    if d is None:
        d = date.today()
    return _WEEKDAY_CN.get(d.weekday(), "")


# ─────────────────────────────────────────────────────────────
# A 股成交模型
# ─────────────────────────────────────────────────────────────

LOT_SIZE = 100  # A 股买入必须 100 股整数倍
DEFAULT_INITIAL_CASH = 100_000.0


@dataclass(frozen=True)
class CostModel:
    """A 股交易成本假设（默认值贴近 2026 年常见券商与监管口径）。

    Attributes:
        commission_rate: 佣金费率（双边），默认万 2.5。
        min_commission: 单笔最低佣金（元），默认 5 元。
        stamp_tax_rate: 印花税（仅卖出），默认 0.05%。
        transfer_fee_rate: 过户费（双边），默认 0.001%。
        slippage_bps: 单边滑点（基点，1bp=0.0001），默认 2bp。
        enabled: False 时全部成本与滑点归零，用于对比「关掉成本」的收益差。
    """

    commission_rate: float = 0.00025
    min_commission: float = 5.0
    stamp_tax_rate: float = 0.0005
    transfer_fee_rate: float = 0.00001
    slippage_bps: float = 2.0
    enabled: bool = True

    @property
    def slippage_rate(self) -> float:
        return self.slippage_bps / 10000.0 if self.enabled else 0.0

    def buy_fee(self, amount: float) -> float:
        """买入费用：佣金（含最低 5 元）+ 过户费。"""
        if not self.enabled or amount <= 0:
            return 0.0
        return max(amount * self.commission_rate, self.min_commission) + amount * self.transfer_fee_rate

    def sell_fee(self, amount: float) -> float:
        """卖出费用：佣金（含最低 5 元）+ 印花税 + 过户费。"""
        if not self.enabled or amount <= 0:
            return 0.0
        return (
            max(amount * self.commission_rate, self.min_commission)
            + amount * self.stamp_tax_rate
            + amount * self.transfer_fee_rate
        )

    def buy_price(self, px: float) -> float:
        """买入成交价（含滑点）。"""
        return px * (1.0 + self.slippage_rate)

    def sell_price(self, px: float) -> float:
        """卖出成交价（含滑点）。"""
        return px * (1.0 - self.slippage_rate)

    def to_dict(self) -> dict:
        d = asdict(self)
        d["lot_size"] = LOT_SIZE
        d["settlement"] = "T+1"
        return d


DEFAULT_COST_MODEL = CostModel()


def normalize_cost_model(raw: dict | CostModel | None) -> CostModel:
    """把前端传入的成本参数归一化为 ``CostModel``。

    Args:
        raw: None、``CostModel``，或形如 ``{"commission_rate":..., "slippage_bps":...}``
            的字典；兼容旧字段 ``commission``。

    Returns:
        ``CostModel`` 实例。
    """
    if isinstance(raw, CostModel):
        return raw
    if not raw:
        return DEFAULT_COST_MODEL
    base = DEFAULT_COST_MODEL
    commission = raw.get("commission_rate", raw.get("commission", base.commission_rate))
    return CostModel(
        commission_rate=float(commission),
        min_commission=float(raw.get("min_commission", base.min_commission)),
        stamp_tax_rate=float(raw.get("stamp_tax_rate", base.stamp_tax_rate)),
        transfer_fee_rate=float(raw.get("transfer_fee_rate", base.transfer_fee_rate)),
        slippage_bps=float(raw.get("slippage_bps", base.slippage_bps)),
        enabled=bool(raw.get("enabled", True)),
    )


def price_limit_ratio(symbol: str) -> float:
    """返回涨跌停幅度：创业板/科创板 20%，北交所 30%，其余 10%。"""
    s = (symbol or "").strip()
    if s.startswith(("300", "301", "688", "689")):
        return 0.20
    if s.startswith(("4", "8", "920")):
        return 0.30
    return 0.10


def is_limit_up(px: float, prev_close: float | None, symbol: str, tol: float = 0.002) -> bool:
    """判断开盘/成交价是否已触及涨停（触及即视为买不到）。"""
    if not prev_close or prev_close <= 0 or px <= 0:
        return False
    return px >= prev_close * (1.0 + price_limit_ratio(symbol)) * (1.0 - tol)


def is_limit_down(px: float, prev_close: float | None, symbol: str, tol: float = 0.002) -> bool:
    """判断开盘/成交价是否已触及跌停（触及即视为卖不出）。"""
    if not prev_close or prev_close <= 0 or px <= 0:
        return False
    return px <= prev_close * (1.0 - price_limit_ratio(symbol)) * (1.0 + tol)


def affordable_lot_shares(cash: float, raw_px: float, cm: CostModel, lot: int = LOT_SIZE) -> int:
    """按可用现金 + 成本模型计算可买的最大整手股数。"""
    px = cm.buy_price(raw_px)
    if px <= 0 or cash <= 0:
        return 0
    shares = int(cash / px / lot) * lot
    while shares > 0:
        amount = shares * px
        if amount + cm.buy_fee(amount) <= cash + 1e-9:
            break
        shares -= lot
    return max(shares, 0)
