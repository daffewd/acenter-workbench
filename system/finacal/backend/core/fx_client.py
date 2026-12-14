# -*- coding: utf-8 -*-
"""星财智（复星财富 fosunxcz）OpenAPI 只读接入。

设计约束（2026-11-03 定稿）：

1. **只读**。本模块只允许调用「行情报价 / 账户列表 / 资金汇总 / 持仓」四个只读接口。
   下单、撤单、改单、条件单、订阅一律不暴露；`_ALLOWED` 是白名单，越界调用直接抛错。
   要动真实账户必须先改这里，属于显式决策，不会误触。

2. **限流**。星财智按 API Key + IP **双维度**限流（行情及其他 240 次/分、交易类 60 次/分、
   下单类 30 次/分，60 秒滚动窗口）。本模块在客户端侧再加一层：
   默认 90 次/分钟硬上限，超限不再发请求、直接吃缓存 —— 宁可数据旧，也不去撞服务端的 42901。

3. **缓存**。行情 30s / 资金 120s / 账户 3600s。前端轮播是纯本地切换，不产生任何请求。

4. **会话复用**。SDK 会话 12 小时，进程内单例复用；过期由 SDK 自动续，
   被别处踢掉（40009）时本模块自动重建客户端。

5. **代理**。SDK 走 requests，会读 HTTP(S)_PROXY 环境变量。一旦走到代理出口，
   出口 IP 就不是白名单里的那个，握手会被拒。因此启动时强制剥离代理变量。

凭证不进仓库，放在 %SECRETS_DIR%（默认 C:/Users/<user>/.secrets/fosunxcz-openapi）：
    config.json           base_url / api_key
    client_private.pem    客户端长期私钥（PKCS#8）
    server_public.pem     券商服务端公钥（SPKI）
"""

import json
import logging
import os
import sys
import threading
import time
from collections import deque
from datetime import datetime

logger = logging.getLogger(__name__)

_BACKEND_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
_VENDOR_DIR = os.path.join(_BACKEND_DIR, "vendor")
_DATA_DIR = os.path.join(_BACKEND_DIR, "data")
CFG_PATH = os.path.join(_DATA_DIR, "fx_openapi.json")

# 只读接口白名单：方法名 → 说明。改这里等于改权限，务必慎重。
# sim_account_create 是唯一放行的写操作：仅在**模拟盘子账户**上建户，不动真实资金；
# 真正的下单/撤单/改单仍然全部禁止（见 _FORBIDDEN）。
_ALLOWED = {
    ("market", "quote"): "批量行情报价",
    ("account", "list_accounts"): "账户列表",
    ("account", "sim_account_create"): "创建模拟子账户（不涉真实资金）",
    ("portfolio", "get_assets_summary"): "资金汇总",
    ("portfolio", "get_holdings"): "持仓",
}

# 明确禁止的写操作，命中即抛错（双保险：SDK 里本来也不该被调用）
# 注意：sim_account_create 故意**不**在这里 —— 它是唯一被放行的写操作，
#       只建券商侧的模拟子账户，不涉任何真实资金；reset 会清空模拟持仓，仍然禁止。
_FORBIDDEN = (
    "create_order", "cancel_order", "order_modify", "create_subscription",
    "update_subscription", "delete_subscription",
    "sim_account_reset", "transfer", "deposit", "withdraw",
)

DEFAULT_CFG = {
    "enabled": True,
    "base_url": "https://openapi.fosunxcz.com",
    "secrets_dir": "C:/Users/<user>/.secrets/fosunxcz-openapi",
    "watchlist": ["hk00700", "usAAPL", "hk09988", "usNVDA", "hk03690", "usTSLA"],
    "cache": {"quote_sec": 30, "assets_sec": 120, "accounts_sec": 3600, "holdings_sec": 60},
    "sim_account_ids": [],
    "rate_limit_per_min": 90,
    "strip_proxy": True,
}


def _load_cfg():
    cfg = json.loads(json.dumps(DEFAULT_CFG))  # deep copy
    if os.path.exists(CFG_PATH):
        try:
            with open(CFG_PATH, "r", encoding="utf-8") as f:
                user = json.load(f)
            for k, v in user.items():
                if isinstance(v, dict) and isinstance(cfg.get(k), dict):
                    cfg[k].update(v)
                else:
                    cfg[k] = v
        except Exception as e:
            logger.warning("[fx] 配置读取失败，用默认值：%s", e)
    return cfg


def _scale(val, power):
    """星财智价格类字段是整数 + power 编码，实际值 = 值 / 10^power。"""
    if val is None:
        return None
    try:
        return round(float(val) / (10 ** int(power or 0)), 6)
    except (TypeError, ValueError):
        return None


def _num(val, div=1.0, nd=4):
    if val is None:
        return None
    try:
        return round(float(val) / div, nd)
    except (TypeError, ValueError):
        return None


def _f(val):
    """字符串数字转 float（星财智的持仓/成本字段都是字符串）。"""
    if val is None:
        return None
    try:
        return float(val)
    except (TypeError, ValueError):
        return None


class FxClient:
    """进程级单例。所有对外方法都返回 dict，不抛异常（错误放在 ok/error 里）。"""

    _inst = None
    _inst_lock = threading.Lock()

    @classmethod
    def instance(cls):
        if cls._inst is None:
            with cls._inst_lock:
                if cls._inst is None:
                    cls._inst = cls()
        return cls._inst

    def __init__(self):
        self.cfg = _load_cfg()
        self.enabled = bool(self.cfg.get("enabled", True))
        self.secrets_dir = self.cfg.get("secrets_dir") or ""
        self.base_url = (self.cfg.get("base_url") or "").rstrip("/")
        self.watchlist = [str(c) for c in (self.cfg.get("watchlist") or [])]
        c = self.cfg.get("cache") or {}
        self.ttl_quote = float(c.get("quote_sec", 30))
        self.ttl_assets = float(c.get("assets_sec", 120))
        self.ttl_accounts = float(c.get("accounts_sec", 3600))
        self.ttl_holdings = float(c.get("holdings_sec", 60))
        self.rate_limit = int(self.cfg.get("rate_limit_per_min", 90))

        self._lock = threading.RLock()
        self._client = None
        self._api_key = None
        self._calls = deque()          # 近 60s 的调用时间戳
        self._cache = {}               # key -> (ts, payload)
        self._last_error = None
        self._last_error_at = None
        self._session_expires_at = 0
        self._session_id = None
        self._call_count = 0
        self._cfg_mtime = self._cur_mtime()

        self._prepare_env()

    def _cur_mtime(self):
        try:
            return os.path.getmtime(CFG_PATH)
        except OSError:
            return 0

    def _reload_if_changed(self):
        """配置文件改了就地热更 watchlist / 缓存 TTL / 限流阈值，不重建会话。"""
        m = self._cur_mtime()
        if m == self._cfg_mtime:
            return
        with self._lock:
            if m == self._cfg_mtime:
                return
            cfg = _load_cfg()
            self.cfg = cfg
            self.enabled = bool(cfg.get("enabled", True))
            self.watchlist = [str(c) for c in (cfg.get("watchlist") or [])]
            c = cfg.get("cache") or {}
            self.ttl_quote = float(c.get("quote_sec", 30))
            self.ttl_assets = float(c.get("assets_sec", 120))
            self.ttl_accounts = float(c.get("accounts_sec", 3600))
            self.ttl_holdings = float(c.get("holdings_sec", 60))
            self.rate_limit = int(cfg.get("rate_limit_per_min", 90))
            self._cfg_mtime = m
            self._cache.pop("quotes", None)
            logger.info("[fx] 配置已热重载：watchlist=%s", ",".join(self.watchlist))

    # ── 环境与凭证 ────────────────────────────────────────────────
    def _prepare_env(self):
        """剥离代理：出口 IP 必须是白名单里的那个，走代理直接握手失败。"""
        if self.cfg.get("strip_proxy", True):
            for k in ("HTTP_PROXY", "HTTPS_PROXY", "http_proxy", "https_proxy",
                      "ALL_PROXY", "all_proxy"):
                if os.environ.pop(k, None):
                    logger.info("[fx] 已剥离环境变量 %s（保证直连出口 IP）", k)

    def _read_pem(self, name):
        p = os.path.join(self.secrets_dir, name)
        if not os.path.exists(p):
            return None
        with open(p, "r", encoding="utf-8") as f:
            return f.read()

    def _load_credentials(self):
        conf_path = os.path.join(self.secrets_dir, "config.json")
        api_key = None
        if os.path.exists(conf_path):
            try:
                with open(conf_path, "r", encoding="utf-8") as f:
                    api_key = (json.load(f) or {}).get("api_key")
            except Exception as e:
                logger.warning("[fx] config.json 读取失败：%s", e)
        api_key = api_key or self.cfg.get("api_key")
        priv = self._read_pem("client_private.pem")
        srv = self._read_pem("server_public.pem")
        return api_key, priv, srv

    def _ensure_client(self):
        if self._client is not None:
            return self._client
        if _VENDOR_DIR not in sys.path:
            sys.path.insert(0, _VENDOR_DIR)
        api_key, priv, srv = self._load_credentials()
        if not (api_key and priv and srv):
            missing = [n for n, v in (("config.json#api_key", api_key),
                                      ("client_private.pem", priv),
                                      ("server_public.pem", srv)) if not v]
            raise RuntimeError("凭证缺失：%s（目录 %s）" % ("、".join(missing), self.secrets_dir))
        # SDK 只从环境变量读密钥，这里注入（不打印、不落盘）
        os.environ["FSOPENAPI_CLIENT_PRIVATE_KEY"] = priv
        os.environ["FSOPENAPI_SERVER_PUBLIC_KEY"] = srv
        os.environ.setdefault("FSOPENAPI_LANG", "zhCn")

        from fsopenapi import SDKClient  # 延迟导入，SDK 缺失不影响 finacal 其他功能
        self._api_key = api_key
        self._client = SDKClient(self.base_url, api_key)
        logger.info("[fx] SDK 客户端已创建：%s", self.base_url)
        return self._client

    def _reset_client(self, reason=""):
        with self._lock:
            self._client = None
            self._session_id = None
            self._session_expires_at = 0
            logger.warning("[fx] 重建客户端：%s", reason or "unknown")

    # ── 限流 ────────────────────────────────────────────────────
    def _rate_ok(self):
        now = time.time()
        while self._calls and now - self._calls[0] > 60:
            self._calls.popleft()
        return len(self._calls) < self.rate_limit

    def _note_call(self):
        self._calls.append(time.time())
        self._call_count += 1

    def calls_last_minute(self):
        now = time.time()
        while self._calls and now - self._calls[0] > 60:
            self._calls.popleft()
        return len(self._calls)

    # ── 统一调用入口（唯一允许碰 SDK 的地方）─────────────────────
    def _call(self, group, name, *args, **kwargs):
        if name in _FORBIDDEN or (group, name) not in _ALLOWED:
            raise PermissionError("[fx] 接口 %s.%s 不在只读白名单内，已拒绝" % (group, name))
        if not self._rate_ok():
            raise RuntimeError("客户端限流：近 60 秒已调用 %d 次（上限 %d）"
                               % (self.calls_last_minute(), self.rate_limit))
        cli = self._ensure_client()
        self._note_call()
        try:
            api = getattr(cli, group)
            return getattr(api, name)(*args, **kwargs)
        except Exception as e:
            code = getattr(e, "code", None)
            # 40009 会话过期 / 40010 握手异常 / 40011 签名异常 → 下次重建
            if code in (40009, 40010, 40011):
                self._reset_client("code=%s" % code)
            self._last_error = "%s: %s" % (getattr(e, "message", None) or type(e).__name__, code or "")
            self._last_error_at = datetime.now().isoformat(timespec="seconds")
            raise

    def _cached(self, key, ttl, producer, force=False):
        """带缓存的取数。producer 抛错时返回旧缓存（若有）。"""
        now = time.time()
        hit = self._cache.get(key)
        if hit and not force and now - hit[0] < ttl:
            payload = dict(hit[1])
            payload["_cache_age"] = round(now - hit[0], 1)
            payload["_cached"] = True
            return payload
        try:
            payload = producer()
            payload["_ts"] = datetime.now().isoformat(timespec="seconds")
            self._cache[key] = (now, payload)
            out = dict(payload)
            out["_cache_age"] = 0
            out["_cached"] = False
            return out
        except Exception as e:
            if hit:
                payload = dict(hit[1])
                payload["_cache_age"] = round(now - hit[0], 1)
                payload["_cached"] = True
                payload["_stale"] = True
                payload["_error"] = str(e)[:200]
                return payload
            return {"ok": False, "error": str(e)[:300],
                    "_ts": datetime.now().isoformat(timespec="seconds")}

    # ── 账户 ────────────────────────────────────────────────────
    def _fetch_accounts(self):
        raw = self._call("account", "list_accounts")
        data = (raw or {}).get("data") or {}
        subs = data.get("subAccounts") or []
        out = []
        for s in subs:
            out.append({
                "subAccountId": str(s.get("subAccountId") or ""),
                "name": s.get("chineseName") or s.get("englishName") or "",
                "status": s.get("status"),
                "openDate": s.get("openDate"),
                "type": s.get("subAccountType"),
            })
        return {"ok": True, "clientId": data.get("clientId"),
                "clientStatus": data.get("clientStatus"), "accounts": out}

    def accounts(self, force=False):
        with self._lock:
            return self._cached("accounts", self.ttl_accounts,
                                self._fetch_accounts, force=force)

    # ── 资金 ────────────────────────────────────────────────────
    def _is_sim_account(self, s):
        """模拟子账户判定：配置记过的 id，或实测的 subAccountType==2。"""
        known = {str(x) for x in (self.cfg.get("sim_account_ids") or [])}
        if str(s.get("subAccountId")) in known:
            return True
        try:
            return int(s.get("type") or 0) == 2
        except (TypeError, ValueError):
            return False

    def _pick_account(self, subs, sub_id=None):
        """选账户：指定 id 优先；否则**默认挑真实账户**。

        必须排除模拟户 —— 券商把新建的模拟子账户排在列表第一位，
        不加这个过滤，持仓/资金页会直接显示模拟盘的 100 万空仓。
        """
        if sub_id:
            hit = next((s for s in subs if str(s.get("subAccountId")) == str(sub_id)), None)
            if hit:
                return hit
        real = [s for s in subs if not self._is_sim_account(s)]
        return (real or subs)[0] if (real or subs) else None

    def _fetch_assets(self, sub_id=None):
        acc = self.accounts()
        subs = acc.get("accounts") or []
        if not subs:
            return {"ok": False, "error": "无可用子账户"}
        target = self._pick_account(subs, sub_id)
        if target is None:
            return {"ok": False, "error": "无可用子账户"}
        sub_id = str(target["subAccountId"])
        raw = self._call("portfolio", "get_assets_summary", sub_account_id=sub_id)
        data = (raw or {}).get("data") or {}
        sm = data.get("summary") or {}
        bd = data.get("breakdown") or []
        out = {
            "ok": True,
            "subAccountId": sub_id,
            "accountName": target.get("name"),
            "currency": sm.get("currency"),
            "ledger": _num(sm.get("ledgerBalance"), nd=2),
            "frozen": _num(sm.get("frozenBalance"), nd=2),
            "purchasingPower": _num(sm.get("maxPurchasingPower"), nd=2),
            "cashPower": _num(sm.get("cashPurchasingPower"), nd=2),
            "excessLiquidity": _num(sm.get("excessLiquidity"), nd=2),
            "settled": _num(sm.get("settdayBalance"), nd=2),
            "breakdown": [{
                "currency": b.get("currency"),
                "ledger": _num(b.get("ledgerBalance"), nd=2),
                "power": _num(b.get("maxPurchasingPower"), nd=2),
                "fxToHKD": b.get("fxRateToHKD"),
            } for b in bd],
        }
        return out

    def assets(self, sub_id=None, force=False):
        self._reload_if_changed()
        sid = str(sub_id) if sub_id else "default"
        with self._lock:
            return self._cached("assets:%s" % sid, self.ttl_assets,
                                lambda: self._fetch_assets(sub_id), force=force)

    # ── 持仓 ────────────────────────────────────────────────────
    def _fetch_holdings(self, sub_id):
        raw = self._call("portfolio", "get_holdings",
                         sub_account_id=sub_id, start=0, count=100)
        data = (raw or {}).get("data") or {}
        rows = data.get("list") or []
        out = []
        for r in rows:
            qty = _f(r.get("quantity"))
            cost = _f(r.get("avgCost"))
            price = _f(r.get("price"))
            # closePrice = 上一交易日收盘价 —— 「当日盈亏」的唯一可信基准
            close = _f(r.get("closePrice"))
            mv = round(qty * price, 2) if (qty is not None and price is not None) else None
            pnl = (round((price - cost) * qty, 2)
                   if (qty is not None and price is not None and cost) else None)
            pnl_pct = round((price / cost - 1) * 100, 2) if (price and cost) else None
            # 当日盈亏：拿不到 closePrice（新股/停牌/接口缺字段）就返 None，绝不填 0 冒充实平
            day_pnl = (round((price - close) * qty, 2)
                       if (qty is not None and price is not None and close) else None)
            day_pct = round((price / close - 1) * 100, 2) if (price and close) else None
            out.append({
                "code": r.get("symbol") or r.get("mktStockCode"),
                "stockCode": r.get("stockCode"),
                "name": r.get("name"),
                "mkt": r.get("marketCode"),
                "currency": r.get("currency"),
                "qty": qty,
                "avail": _f(r.get("quantityAvail")),
                "avgCost": cost,
                "dilutedCost": _f(r.get("dilutedCost")),
                "closePrice": close,
                "price": price,
                "mktValue": mv,
                "pnl": pnl,
                "pnlPct": pnl_pct,
                "dayPnl": day_pnl,
                "dayPct": day_pct,
                "productType": r.get("productType"),
            })
        # 汇总口径放在后端算，前端直接显示，免得两边各算一套
        def _sum(key):
            vals = [h[key] for h in out if h.get(key) is not None]
            return round(sum(vals), 2) if vals else None

        mv_sum = _sum("mktValue")
        day_sum = _sum("dayPnl")
        # 当日收益率的分母 = 昨日市值 = 今日市值 − 当日盈亏
        day_base = round(mv_sum - day_sum, 2) if (mv_sum is not None and day_sum is not None) else None
        day_pct = round(day_sum / day_base * 100, 2) if (day_base and day_sum is not None) else None

        # 🔴 币种口径：券商按原币种返回价格，这里**直接相加**（不折算）。
        # 单币种没问题；一旦多币种（港股 HKD + 美股 USD），金额相加没有意义，
        # 必须让前端标出来，不能当「合计」展示。
        curs = sorted({str(h["currency"]) for h in out if h.get("currency")})

        return {"ok": True, "subAccountId": sub_id,
                "total": data.get("total", len(out)), "holdings": out,
                "sum": {"mktValue": mv_sum, "pnl": _sum("pnl"),
                        "dayPnl": day_sum, "dayPct": day_pct,
                        "count": len(out),
                        "currencies": curs,
                        "multiCurrency": len(curs) > 1}}

    def holdings(self, sub_id=None, force=False):
        self._reload_if_changed()
        acc = self.accounts()
        subs = acc.get("accounts") or []
        if not subs:
            return {"ok": False, "error": "无可用子账户"}
        target = self._pick_account(subs, sub_id)   # 默认真实账户，不是模拟盘
        if target is None:
            return {"ok": False, "error": "无可用子账户"}
        sid = str(target["subAccountId"])
        with self._lock:
            return self._cached("holdings:%s" % sid, self.ttl_holdings,
                                lambda: self._fetch_holdings(sid), force=force)

    # ── 模拟盘 ──────────────────────────────────────────────────
    def sim_accounts(self):
        """已建过的模拟子账户。

        识别双判据（任一命中即算模拟）：
          1. 配置里记下的 id（`sim_account_ids`，create 时写入）—— 主判据，可追溯
          2. `subAccountType == 2` —— 实测建出来的模拟户就是这个类型（接口没给
             官方枚举，属观察值），仅作配置丢失时的兜底
        """
        self._reload_if_changed()          # 刚 create 过要能看到新写进去的 id
        acc = self.accounts()
        subs = acc.get("accounts") or []
        known = [str(x) for x in (self.cfg.get("sim_account_ids") or [])]
        sims = [s for s in subs if self._is_sim_account(s)]
        return {"ok": True, "all": subs, "sim": sims,
                "known_ids": known,
                "real": [s for s in subs if not self._is_sim_account(s)]}

    def sim_create(self):
        """创建模拟子账户。只动模拟盘，不碰真实资金；建完把 id 记进配置。"""
        self._reload_if_changed()
        with self._lock:
            raw = self._call("account", "sim_account_create")
            data = (raw or {}).get("data") or {}
            sid = data.get("subAccountId")
            if sid:
                known = [str(x) for x in (self.cfg.get("sim_account_ids") or [])]
                if str(sid) not in known:
                    known.append(str(sid))
                    self._patch_cfg({"sim_account_ids": known})
                    self.cfg["sim_account_ids"] = known   # 内存里也同步，别等下次读盘
            self._cache.pop("accounts", None)   # 账户列表变了，清缓存
            return {"ok": True, "subAccountId": sid,
                    "name": data.get("subAccountName"),
                    "initBalance": data.get("initBalance"),
                    "cashBalances": data.get("cashBalances"),
                    "raw": data}

    # ── 自选（改配置文件，热重载生效）───────────────────────────
    def watchlist_add(self, code):
        code = (code or "").strip()
        if not code:
            return {"ok": False, "error": "代码为空"}
        self._reload_if_changed()
        wl = list(self.watchlist)
        if code in wl:
            return {"ok": True, "watchlist": wl, "already": True}
        if len(wl) >= 40:
            return {"ok": False, "error": "自选上限 40 只"}
        wl.append(code)
        self._patch_cfg({"watchlist": wl})
        self.watchlist = wl
        self._cache.pop("quotes", None)
        return {"ok": True, "watchlist": wl}

    def watchlist_remove(self, code):
        code = (code or "").strip()
        self._reload_if_changed()
        wl = [c for c in self.watchlist if c != code]
        self._patch_cfg({"watchlist": wl})
        self.watchlist = wl
        self._cache.pop("quotes", None)
        return {"ok": True, "watchlist": wl}

    def _patch_cfg(self, patch):
        cur = {}
        if os.path.exists(CFG_PATH):
            try:
                with open(CFG_PATH, "r", encoding="utf-8") as f:
                    cur = json.load(f) or {}
            except Exception:
                cur = {}
        cur.update(patch)
        try:
            with open(CFG_PATH, "w", encoding="utf-8") as f:
                json.dump(cur, f, ensure_ascii=False, indent=2)
        except Exception as e:
            logger.warning("[fx] 配置写回失败：%s", e)
            return False
        self._cfg_mtime = 0     # 触发下次热重载
        return True

    # ── 行情 ────────────────────────────────────────────────────
    def _fetch_quotes(self):
        codes = self.watchlist
        if not codes:
            return {"ok": True, "quotes": []}
        raw = self._call("market", "quote", codes=codes)
        rows = (raw or {}).get("data") or []
        out = []
        for q in rows:
            power = q.get("power") or 0
            out.append({
                "code": (q.get("mkt") or "") + (q.get("rawSymbol") or ""),
                "mkt": q.get("mkt"),
                "symbol": q.get("rawSymbol"),
                "name": q.get("name"),
                "price": _scale(q.get("price"), power),
                "pClose": _scale(q.get("pClose"), power),
                "open": _scale(q.get("open"), power),
                "high": _scale(q.get("high"), power),
                "low": _scale(q.get("low"), power),
                "chgPct": _num(q.get("chgPct"), 100, 2),
                "chgVal": _scale(q.get("chgVal"), power),
                "vol": q.get("vol"),
                "turnover": _scale(q.get("turnover"), power),
                "currency": q.get("currency"),
                "delay": q.get("delay"),
                "tradeStatus": q.get("tradeStatus"),
                "qtDate": q.get("qtDate"),
                "qtTime": q.get("qtTime"),
                "logo": q.get("logo"),
                "minTradeUnit": q.get("minTradeUnit"),
            })
        return {"ok": True, "quotes": out}

    def quotes(self, force=False):
        self._reload_if_changed()
        with self._lock:
            return self._cached("quotes", self.ttl_quote,
                                self._fetch_quotes, force=force)

    # ── 汇总（前端一次拿全）─────────────────────────────────────
    def summary(self, force=False):
        self._reload_if_changed()
        if not self.enabled:
            return {"ok": False, "disabled": True, "error": "星财智接入已在配置中关闭"}
        with self._lock:
            assets = self.assets(force=force)
            # 持仓：当日盈亏 / 浮动盈亏的唯一来源（券商资金汇总不给收益字段，
            # 只能用「现价 vs 上一交易日收盘 closePrice」自己算，见 _fetch_holdings）
            holdings = self.holdings(force=force)
            quotes = self.quotes(force=force)
        ok = bool(assets.get("ok")) and bool(quotes.get("ok"))
        hs = holdings.get("sum") or {}
        pnl = {
            "ok": bool(holdings.get("ok")),
            "dayPnl": hs.get("dayPnl"),
            "dayPct": hs.get("dayPct"),
            # 持仓浮动盈亏（现价 vs 成本价），对应东财卡的「累计收益」
            "floatPnl": hs.get("pnl"),
            "mktValue": hs.get("mktValue"),
            "count": hs.get("count"),
            "currencies": hs.get("currencies") or [],
            "multiCurrency": bool(hs.get("multiCurrency")),
            "asof": holdings.get("_ts"),
            "stale": bool(holdings.get("_stale")),
            "error": holdings.get("error"),
        }
        return {
            "ok": ok,
            "ts": datetime.now().isoformat(timespec="seconds"),
            "assets": assets,
            "holdings": holdings,
            "pnl": pnl,
            # 总资产（统一折 HKD）+ 等值 USD / CNY，给「像券商 App 首页那样」的卡片用
            "total": self._total_block(assets, holdings),
            "quotes": quotes.get("quotes") or [],
            "quotes_error": quotes.get("error"),
            "meta": self.status(),
        }

    def _total_block(self, assets, holdings):
        """总资产（统一折 HKD）+ 等值 USD / CNY。

        汇率唯一来源 = 券商资金汇总里 breakdown[].fxRateToHKD（每个币种现金余额那一行
        自带的折算率）。不接第三方汇价、不猜。缺某个币种的汇率时，该币种的持仓
        不计入并标 `partial`，宁可少算也不编一笔。
        """
        rate = {}
        for b in (assets.get("breakdown") or []):
            cur = str(b.get("currency") or "").upper()
            r = b.get("fxToHKD")
            if cur and r:
                try:
                    rate[cur] = float(r)
                except (TypeError, ValueError):
                    pass
        rate.setdefault("HKD", 1.0)
        # 离岸/在岸人民币：券商给的是 CNH，缺 CNY 就复用（两者对本卡片的展示差异可忽略）
        if "CNY" in rate:
            rate.setdefault("CNH", rate["CNY"])
        elif "CNH" in rate:
            rate["CNY"] = rate["CNH"]

        cash_hkd = assets.get("ledger")      # 券商的 ledgerBalance 已经是折算后的 HKD 合计
        mkt_hkd = 0.0
        missing = []
        for h in (holdings.get("holdings") or []):
            mv = h.get("mktValue")
            if mv is None:
                continue
            cur = str(h.get("currency") or "HKD").upper()
            r = rate.get(cur)
            if not r:
                if cur not in missing:
                    missing.append(cur)
                continue
            mkt_hkd += float(mv) * r

        total = round(cash_hkd + mkt_hkd, 2) if cash_hkd is not None else None
        usd_rate = rate.get("USD")
        cny_rate = rate.get("CNY")
        return {
            "ok": cash_hkd is not None,
            "hkd": total,
            "cashHkd": cash_hkd,
            "mktHkd": round(mkt_hkd, 2),
            "usd": round(total / usd_rate, 2) if (total is not None and usd_rate) else None,
            "cny": round(total / cny_rate, 2) if (total is not None and cny_rate) else None,
            "rates": {"USDHKD": usd_rate, "CNYHKD": cny_rate},
            "partial": bool(missing),
            "missing": missing,
            "asof": assets.get("_ts"),
        }

    def status(self):
        return {
            "enabled": self.enabled,
            "base_url": self.base_url,
            "watchlist": self.watchlist,
            "calls_last_min": self.calls_last_minute(),
            "rate_limit_per_min": self.rate_limit,
            "total_calls": self._call_count,
            "cache_ttl": {"quote": self.ttl_quote, "assets": self.ttl_assets,
                          "accounts": self.ttl_accounts, "holdings": self.ttl_holdings},
            "last_error": self._last_error,
            "last_error_at": self._last_error_at,
            "credentials_dir": self.secrets_dir,
            "readonly": True,
        }
