"""Dynamic A-share sector metadata, aggregate heat, and constituent service."""

import math
import sqlite3
import time


class SectorDataService:
    """Unified sector data service.

    The public payload keeps provider/category fields so future Shenwan,
    Tonghuashun, or custom index adapters can plug in without frontend changes.
    """

    BOARD_SOURCES = {
        "industry": {
            "label": "行业分类",
            "fs": "m:90+t:2",
            "source": "东方财富行业板块",
            "default_group": "行业分类",
        },
        "concept": {
            "label": "全部概念",
            "fs": "m:90+t:3",
            "source": "东方财富概念板块",
            "default_group": "概念板块",
        },
        "region": {
            "label": "地域板块",
            "fs": "m:90+t:1",
            "source": "东方财富地域板块",
            "default_group": "地域板块",
        },
    }

    FIELDS = (
        "f1,f2,f3,f4,f5,f6,f7,f8,f10,f12,f13,f14,"
        "f20,f21,f62,f100,f102,f103,f104,f105,f128,f136,f140"
    )

    LOCAL_THEME_RULES = [
        ("local_bank", "银行金融", "行业分类", ["银行", "证券", "保险", "信托", "金融"]),
        ("local_li_battery", "锂电池", "概念板块", ["锂", "电池", "天赐", "多氟多", "赣锋", "宁德", "亿纬", "璞泰来"]),
        ("local_new_energy", "新能源", "概念板块", ["新能源", "光伏", "风电", "储能", "太阳能", "晶科", "隆基", "通威"]),
        ("local_chip", "半导体芯片", "概念板块", ["芯", "半导体", "集成", "晶圆", "微电", "兆易", "中芯"]),
        ("local_ai", "人工智能", "概念板块", ["智能", "AI", "算力", "云", "数据", "软件", "科大讯飞", "浪潮"]),
        ("local_robot", "机器人", "概念板块", ["机器人", "机电", "自动化", "埃斯顿", "汇川"]),
        ("local_auto", "汽车产业链", "行业分类", ["汽车", "车", "汽配", "比亚迪", "长城", "赛力斯"]),
        ("local_baijiu", "白酒消费", "概念板块", ["酒", "茅台", "五粮液", "泸州", "汾酒", "舍得"]),
        ("local_medicine", "医药医疗", "行业分类", ["药", "医", "生物", "制药", "医疗", "恒瑞"]),
        ("local_defense", "军工航天", "概念板块", ["军", "航天", "航空", "兵器", "中航"]),
        ("local_real_estate", "地产建筑", "行业分类", ["地产", "置业", "建筑", "建材", "水泥", "保利"]),
        ("local_bj", "北交所", "风格聚类", []),
        ("local_star", "科创板", "风格聚类", []),
        ("local_chinext", "创业板", "风格聚类", []),
    ]

    def __init__(self, fetch_eastmoney, fetch_sina_quotes=None, cache_get=None, cache_set=None, db_path=None):
        self.fetch_eastmoney = fetch_eastmoney
        self.fetch_sina_quotes = fetch_sina_quotes
        self.cache_get = cache_get
        self.cache_set = cache_set
        self.db_path = db_path
        self._refreshing = set()

    def list_categories(self):
        """Return frontend-selectable sector categories."""
        return [
            {"id": "all", "label": "全部板块", "provider": "eastmoney"},
            {"id": "concept", "label": self.BOARD_SOURCES["concept"]["label"], "provider": "eastmoney"},
            {"id": "industry", "label": self.BOARD_SOURCES["industry"]["label"], "provider": "eastmoney"},
            {"id": "style", "label": "风格聚类", "provider": "finacal_local"},
            {"id": "region", "label": self.BOARD_SOURCES["region"]["label"], "provider": "eastmoney"},
        ]

    def get_sector_meta(self, category="all"):
        """Return today's effective sector universe metadata."""
        rows = self.get_sector_aggregates(category=category, limit=500, sort_by="heat")
        meta = [
            {
                "id": r["id"],
                "code": r["code"],
                "name": r["name"],
                "provider": r["provider"],
                "category": r["category"],
                "category_label": r["category_label"],
                "group": r["group"],
                "source": r["source"],
            }
            for r in rows
        ]
        return {
            "categories": self.list_categories(),
            "items": meta,
            "count": len(meta),
            "ts": int(time.time()),
        }

    def get_sector_aggregates(self, category="all", limit=200, sort_by="heat"):
        """Return sector aggregate quote and heat rows.

        Heat is a bounded composite score using stage pct change, turnover,
        board breadth, leader strength, and net inflow when available.
        """
        category = (category or "all").strip()
        categories = list(self.BOARD_SOURCES.keys()) + ["style"] if category == "all" else [category]
        rows = []
        for cat in categories:
            if cat == "style":
                rows.extend(self._build_local_rank_rows(cat))
                continue
            if cat not in self.BOARD_SOURCES:
                continue
            rows.extend(self._fetch_board_rank(cat))
        for row in rows:
            self._ensure_money_flow_fields(row)
        self._apply_heat_scores(rows)
        if sort_by == "turnover":
            rows.sort(key=lambda x: -(x.get("turnover") or 0))
        elif sort_by == "change_pct":
            rows.sort(key=lambda x: -(x.get("change_pct") or 0))
        elif sort_by in ("net_inflow", "money_flow"):
            rows.sort(key=lambda x: -(x.get("net_inflow") or 0))
        else:
            rows.sort(key=lambda x: -(x.get("heat") or 0))
        if limit:
            rows = rows[: max(1, min(int(limit), 500))]
        return rows

    def get_aux_heat(self, category="all", limit=200):
        """Return heat helper fields used by the bubble chart."""
        rows = self.get_sector_aggregates(category=category, limit=limit, sort_by="heat")
        return [
            {
                "id": r["id"],
                "name": r["name"],
                "heat": r["heat"],
                "sentiment_heat": r["sentiment_heat"],
                "money_heat": r["money_heat"],
                "net_inflow": r.get("net_inflow"),
                "inflow_amount": r.get("inflow_amount"),
                "outflow_amount": r.get("outflow_amount"),
                "money_flow_label": r.get("money_flow_label"),
                "breadth_heat": r["breadth_heat"],
                "momentum_heat": r["momentum_heat"],
            }
            for r in rows
        ]

    def get_constituents(self, sector_id, limit=80):
        """Return latest constituent list for a board id or raw EastMoney board code."""
        info = self._parse_sector_id(sector_id)
        if not info:
            return None
        provider, category, code = info
        if provider == "local":
            rows = self._fetch_local_constituents(code, limit=limit)
            for row in rows:
                self._ensure_money_flow_fields(row, default_source="local_proxy")
            return {
                "id": f"local:{category}:{code}",
                "code": code,
                "provider": "finacal_local",
                "category": category,
                "category_label": self._local_category_label(category),
                "source": "本地快照主题聚类",
                "items": rows,
                "count": len(rows),
                "ts": int(time.time()),
            }
        source = self.BOARD_SOURCES.get(category) or {}
        rows = self._fetch_constituent_rows(code, limit=limit)
        for row in rows:
            self._ensure_money_flow_fields(row)
        return {
            "id": f"eastmoney:{category}:{code}",
            "code": code,
            "provider": "eastmoney",
            "category": category,
            "category_label": source.get("label", category),
            "source": source.get("source", "东方财富"),
            "items": rows,
            "count": len(rows),
            "ts": int(time.time()),
        }

    def _cache_read(self, key, ttl, stale_ttl=900):
        if not self.cache_get:
            return None, False
        return self.cache_get(key, ttl=ttl, stale_ttl=stale_ttl)

    def _cache_write(self, key, value):
        if self.cache_set:
            self.cache_set(key, value)

    def _fetch_board_rank(self, category):
        cache_key = f"sector_rank:{category}"
        cached, is_stale = self._cache_read(cache_key, ttl=60, stale_ttl=1800)
        if not is_stale and cached is not None:
            return cached
        # 过期了先把旧榜单给出去，后台再打东财（clist 断连时要白等好几秒）
        if cached is not None:
            if category not in self._refreshing:
                self._refreshing.add(category)

                def _bg():
                    try:
                        self._fetch_board_rank_fresh(category, cache_key)
                    except Exception:
                        pass
                    finally:
                        self._refreshing.discard(category)

                import threading
                threading.Thread(target=_bg, daemon=True,
                                 name=f'sector-rank-{category}').start()
            return cached
        return self._fetch_board_rank_fresh(category, cache_key)

    def _fetch_board_rank_fresh(self, category, cache_key):
        source = self.BOARD_SOURCES[category]
        data = self.fetch_eastmoney(
            "https://push2.eastmoney.com/api/qt/clist/get",
            {
                "pn": 1,
                "pz": 500,
                "po": 1,
                "np": 1,
                "fltt": 2,
                "invt": 2,
                "fid": "f3",
                "fs": source["fs"],
                "fields": self.FIELDS,
                "_": int(time.time() * 1000),
            },
            timeout=15,
        )
        rows = self._normalize_rank_rows(data, category)
        if rows:
            self._cache_write(cache_key, rows)
            return rows
        prev, _ = self._cache_read(cache_key, ttl=0, stale_ttl=1800)
        if prev is not None:
            return prev
        return self._build_local_rank_rows(category)

    def _normalize_rank_rows(self, data, category):
        raw = ((data or {}).get("data") or {}).get("diff") or []
        item_list = list(raw.values()) if isinstance(raw, dict) else raw
        source = self.BOARD_SOURCES[category]
        rows = []
        for item in item_list or []:
            code = str(item.get("f12") or "").strip()
            name = str(item.get("f14") or "").strip()
            if not code or not name:
                continue
            up_count = self._to_int(item.get("f104"))
            down_count = self._to_int(item.get("f105"))
            flat_count = self._to_int(item.get("f103"))
            member_count = (up_count or 0) + (down_count or 0) + (flat_count or 0)
            turnover = self._to_float(item.get("f6"))
            net_inflow = self._to_float(item.get("f62"))
            change_pct = self._to_float(item.get("f3")) or 0.0
            leader_pct = self._to_float(item.get("f136")) or 0.0
            row = {
                "id": f"eastmoney:{category}:{code}",
                "code": code,
                "symbol": code,
                "name": name,
                "provider": "eastmoney",
                "category": category,
                "category_label": source["label"],
                "group": self._group_for(category, name),
                "source": source["source"],
                "price": self._to_float(item.get("f2")),
                "change_pct": round(change_pct, 3),
                "stage_pct": round(change_pct, 3),
                "turnover": turnover or 0,
                "volume": self._to_float(item.get("f5")) or 0,
                "turnover_rate": self._to_float(item.get("f8")),
                "net_inflow": net_inflow,
                "member_count": member_count,
                "up_count": up_count or 0,
                "down_count": down_count or 0,
                "leader_name": item.get("f140") or item.get("f128") or "",
                "leader_pct": round(leader_pct, 3),
                "constituent_codes": [],
                "heat": 0,
                "sentiment_heat": 0,
                "money_heat": 0,
                "breadth_heat": 0,
                "momentum_heat": 0,
            }
            self._ensure_money_flow_fields(row)
            rows.append(row)
        return rows

    def _fetch_constituent_rows(self, board_code, limit=80):
        cache_key = f"sector_constituents:{board_code}:{limit}"
        cached, is_stale = self._cache_read(cache_key, ttl=60, stale_ttl=1800)
        if not is_stale and cached is not None:
            return cached
        # 东财 push2 的 clist 在本机是**间歇性**失败：同一个 URL 连两次，一次空一次正常
        # （实测单次成功率约 40%）。热门板块榜那边只是列表，抖一下看不出来；
        # 这里点一下"下钻"却是空表，用户会以为功能坏了 —— 所以这条路径单独重试，
        # 5 次大约能到 90%+，中间退避 0.3/0.6/0.9/1.2 秒，仍不行再退回 slist 口。
        rows = []
        for attempt in range(5):
            data = self.fetch_eastmoney(
                "https://push2.eastmoney.com/api/qt/clist/get",
                {
                    "pn": 1,
                    "pz": max(10, min(int(limit or 80), 300)),
                    "po": 1,
                    "np": 1,
                    "fltt": 2,
                    "invt": 2,
                    "fid": "f3",
                    "fs": f"b:{board_code}",
                    "fields": self.FIELDS,
                    "_": int(time.time() * 1000),
                },
                timeout=15,
            )
            rows = self._normalize_constituents(data)
            if rows:
                break
            time.sleep(0.3 * (attempt + 1))
        if not rows:
            rows = self._fetch_constituent_rows_by_secid(board_code, limit=limit)
        if rows:
            self._cache_write(cache_key, rows)
            return rows
        return cached if cached is not None else []

    def _fetch_constituent_rows_by_secid(self, board_code, limit=80):
        data = self.fetch_eastmoney(
            "https://push2.eastmoney.com/api/qt/slist/get",
            {
                "pn": 1,
                "pz": max(10, min(int(limit or 80), 300)),
                "po": 1,
                "np": 1,
                "fltt": 2,
                "invt": 2,
                "fid": "f3",
                "secid": f"90.{board_code}",
                "fields": self.FIELDS,
                "_": int(time.time() * 1000),
            },
            timeout=15,
        )
        return self._normalize_constituents(data)

    def _normalize_constituents(self, data):
        raw = ((data or {}).get("data") or {}).get("diff") or []
        item_list = list(raw.values()) if isinstance(raw, dict) else raw
        rows = []
        for item in item_list or []:
            symbol = str(item.get("f12") or "").strip()
            name = str(item.get("f14") or "").strip()
            if not symbol or not name:
                continue
            row = {
                "symbol": symbol,
                "name": name,
                "price": self._to_float(item.get("f2")),
                "change_pct": self._to_float(item.get("f3")) or 0,
                "turnover": self._to_float(item.get("f6")) or 0,
                "volume": self._to_float(item.get("f5")) or 0,
                "mkt_cap": self._to_float(item.get("f20")),
                "circ_mc": self._to_float(item.get("f21")),
                "net_inflow": self._to_float(item.get("f62")),
            }
            self._ensure_money_flow_fields(row)
            rows.append(row)
        return rows

    def _apply_heat_scores(self, rows):
        if not rows:
            return
        max_turnover = max([r.get("turnover") or 0 for r in rows] + [1])
        max_abs_inflow = max([abs(r.get("net_inflow") or 0) for r in rows] + [1])
        for row in rows:
            total = max(1, (row.get("up_count") or 0) + (row.get("down_count") or 0))
            breadth = (row.get("up_count") or 0) / total
            momentum = self._clamp(50 + (row.get("change_pct") or 0) * 8 + (row.get("leader_pct") or 0) * 1.2)
            liquidity = self._clamp(100 * math.sqrt(max(row.get("turnover") or 0, 0) / max_turnover))
            money_heat = self._clamp(50 + ((row.get("net_inflow") or 0) / max_abs_inflow) * 50)
            breadth_heat = self._clamp(breadth * 100)
            sentiment_heat = self._clamp(momentum * 0.55 + breadth_heat * 0.30 + money_heat * 0.15)
            heat = self._clamp(momentum * 0.34 + liquidity * 0.28 + breadth_heat * 0.20 + money_heat * 0.10 + sentiment_heat * 0.08)
            row["momentum_heat"] = round(momentum, 1)
            row["money_heat"] = round(money_heat, 1)
            row["breadth_heat"] = round(breadth_heat, 1)
            row["sentiment_heat"] = round(sentiment_heat, 1)
            row["heat"] = round(heat, 1)

    def _parse_sector_id(self, sector_id):
        raw = str(sector_id or "").strip()
        if not raw:
            return None
        parts = raw.split(":")
        if len(parts) == 3 and parts[0] == "eastmoney":
            category, code = parts[1], parts[2]
            if category in self.BOARD_SOURCES and code:
                return "eastmoney", category, code
        if len(parts) == 3 and parts[0] == "local":
            category, code = parts[1], parts[2]
            if category in ("concept", "industry", "region", "style") and code:
                return "local", category, code
        if raw.startswith("BK"):
            return "eastmoney", "concept", raw
        return None

    def _build_local_rank_rows(self, category):
        if category == "region":
            return []
        cache_key = f"sector_rank_local:{category}"
        cached, is_stale = self._cache_read(cache_key, ttl=300, stale_ttl=3600)
        if not is_stale and cached is not None:
            return cached
        snapshots = self._latest_snapshot_map()
        stocks = self._load_stock_names()
        rows = []
        for code, name, group, keywords in self.LOCAL_THEME_RULES:
            if group == "行业分类":
                local_category = "industry"
            elif group == "风格聚类":
                local_category = "style"
            else:
                local_category = "concept"
            if category != local_category:
                continue
            members = self._match_local_members(code, keywords, stocks, snapshots)
            row = self._aggregate_local_theme(code, name, group, local_category, members)
            if row:
                rows.append(row)
        if rows:
            self._apply_heat_scores(rows)
            rows.sort(key=lambda x: -(x.get("heat") or 0))
            self._cache_write(cache_key, rows)
        return rows

    def _fetch_local_constituents(self, code, limit=80):
        category = "concept"
        rule = next((r for r in self.LOCAL_THEME_RULES if r[0] == code), None)
        if not rule:
            return []
        _, _, group, keywords = rule
        if group == "行业分类":
            category = "industry"
        elif group == "风格聚类":
            category = "style"
        snapshots = self._latest_snapshot_map()
        stocks = self._load_stock_names()
        members = self._match_local_members(code, keywords, stocks, snapshots)
        rows = []
        for sym, name in members[: max(10, min(int(limit or 80), 300))]:
            snap = snapshots.get(sym, {})
            row = {
                "symbol": sym,
                "name": snap.get("name") or name,
                "price": snap.get("close"),
                "change_pct": snap.get("pct_chg") or 0,
                "turnover": snap.get("turnover") or 0,
                "volume": snap.get("volume") or 0,
                "mkt_cap": snap.get("mkt_cap"),
                "circ_mc": snap.get("circ_mc"),
                "net_inflow": self._estimate_net_inflow(snap.get("turnover"), snap.get("pct_chg")),
                "category": category,
            }
            self._ensure_money_flow_fields(row, default_source="local_proxy")
            rows.append(row)
        rows.sort(key=lambda x: -(x.get("turnover") or 0))
        return rows

    def _aggregate_local_theme(self, code, name, group, category, members):
        if not members:
            return None
        snapshots = self._latest_snapshot_map()
        rows = [snapshots.get(sym, {"name": stock_name, "pct_chg": 0, "turnover": 0}) for sym, stock_name in members]
        pct_values = [r.get("pct_chg") for r in rows if r.get("pct_chg") is not None]
        change_pct = sum(pct_values) / len(pct_values) if pct_values else 0
        turnover = sum((r.get("turnover") or 0) for r in rows)
        up_count = sum(1 for r in rows if (r.get("pct_chg") or 0) > 0)
        down_count = sum(1 for r in rows if (r.get("pct_chg") or 0) < 0)
        leader = max(rows, key=lambda r: r.get("pct_chg") or -999)
        net_inflow = sum(self._estimate_net_inflow(r.get("turnover"), r.get("pct_chg")) for r in rows)
        result = {
            "id": f"local:{category}:{code}",
            "code": code,
            "symbol": code,
            "name": name,
            "provider": "finacal_local",
            "category": category,
            "category_label": self._local_category_label(category),
            "group": group,
            "source": "本地快照主题聚类",
            "price": None,
            "change_pct": round(change_pct, 3),
            "stage_pct": round(change_pct, 3),
            "turnover": turnover,
            "volume": sum((r.get("volume") or 0) for r in rows),
            "turnover_rate": None,
            "net_inflow": net_inflow,
            "member_count": len(members),
            "up_count": up_count,
            "down_count": down_count,
            "leader_name": leader.get("name") or "",
            "leader_pct": round(leader.get("pct_chg") or 0, 3),
            "constituent_codes": [sym for sym, _ in members[:50]],
            "heat": 0,
            "sentiment_heat": 0,
            "money_heat": 0,
            "breadth_heat": 0,
            "momentum_heat": 0,
        }
        self._ensure_money_flow_fields(result, default_source="local_proxy")
        return result

    def _match_local_members(self, code, keywords, stocks, snapshots):
        if code == "local_bj":
            matched = [(s, n) for s, n in stocks if s.startswith(("4", "8", "920", "92"))]
        elif code == "local_star":
            matched = [(s, n) for s, n in stocks if s.startswith("688")]
        elif code == "local_chinext":
            matched = [(s, n) for s, n in stocks if s.startswith("300")]
        else:
            matched = [(s, n) for s, n in stocks if any(k and k in n for k in keywords)]
        matched.sort(key=lambda pair: snapshots.get(pair[0], {}).get("turnover") or 0, reverse=True)
        return matched[:160]

    def _latest_snapshot_map(self):
        if not self.db_path:
            return {}
        cache_key = "sector_local_latest_snapshot"
        cached, is_stale = self._cache_read(cache_key, ttl=300, stale_ttl=3600)
        if not is_stale and cached is not None:
            return cached
        conn = sqlite3.connect(self.db_path, timeout=10)
        conn.row_factory = sqlite3.Row
        try:
            c = conn.cursor()
            c.execute("SELECT MAX(date) FROM daily_snapshot")
            latest = c.fetchone()[0]
            if not latest:
                return {}
            c.execute("""
                SELECT symbol, name, close, pct_chg, volume, turnover, mkt_cap, circ_mc
                FROM daily_snapshot
                WHERE date=?
            """, (latest,))
            rows = {
                r["symbol"]: {
                    "name": r["name"],
                    "close": r["close"],
                    "pct_chg": r["pct_chg"],
                    "volume": r["volume"],
                    "turnover": r["turnover"],
                    "mkt_cap": r["mkt_cap"],
                    "circ_mc": r["circ_mc"],
                }
                for r in c.fetchall()
            }
            self._cache_write(cache_key, rows)
            return rows
        except Exception:
            return {}
        finally:
            conn.close()

    def _load_stock_names(self):
        if not self.db_path:
            return []
        cache_key = "sector_local_stock_names"
        cached, is_stale = self._cache_read(cache_key, ttl=3600, stale_ttl=86400)
        if not is_stale and cached is not None:
            return cached
        conn = sqlite3.connect(self.db_path, timeout=10)
        try:
            rows = conn.execute(
                "SELECT symbol, name FROM stock_names WHERE market='A股' ORDER BY symbol"
            ).fetchall()
            stocks = [(r[0], r[1]) for r in rows]
            self._cache_write(cache_key, stocks)
            return stocks
        except Exception:
            return []
        finally:
            conn.close()

    @staticmethod
    def _local_category_label(category):
        if category == "industry":
            return "行业分类"
        if category == "style":
            return "风格聚类"
        return "全部概念"

    def _group_for(self, category, name):
        if category == "industry":
            return "行业分类"
        if category == "region":
            return "地域板块"
        for key in ("AI", "人工智能", "机器人", "芯片", "半导体", "新能源", "汽车", "医药", "消费", "军工", "算力"):
            if key in name:
                return key
        return "概念板块"

    def _ensure_money_flow_fields(self, row, default_source=None):
        """Normalize net-flow fields for provider data and local snapshot fallbacks."""
        net_inflow = self._to_float(row.get("net_inflow"))
        source = row.get("money_flow_source")
        if net_inflow is None:
            net_inflow = self._estimate_net_inflow(row.get("turnover"), row.get("change_pct") or row.get("stage_pct"))
            source = default_source or "estimated"
        elif not source:
            source = default_source or ("eastmoney" if row.get("provider") == "eastmoney" else "snapshot")
        inflow = max(net_inflow or 0, 0)
        outflow = max(-(net_inflow or 0), 0)
        row["net_inflow"] = round(net_inflow, 2) if net_inflow is not None else None
        row["main_net_inflow"] = row["net_inflow"]
        row["inflow_amount"] = round(inflow, 2)
        row["outflow_amount"] = round(outflow, 2)
        row["money_flow_label"] = "净流入" if (net_inflow or 0) > 0 else ("净流出" if (net_inflow or 0) < 0 else "持平")
        row["money_flow_source"] = source
        return row

    def _estimate_net_inflow(self, turnover, change_pct):
        turnover = self._to_float(turnover) or 0
        change_pct = self._to_float(change_pct) or 0
        if not turnover or not change_pct:
            return 0
        direction = 1 if change_pct > 0 else -1
        strength = min(abs(change_pct) / 10, 0.35)
        return turnover * strength * direction

    @staticmethod
    def _to_float(value):
        if value in (None, "", "-", "--"):
            return None
        try:
            v = float(value)
        except (TypeError, ValueError):
            return None
        if v <= -1e9:
            return None
        return v

    @classmethod
    def _to_int(cls, value):
        v = cls._to_float(value)
        return int(v) if v is not None else None

    @staticmethod
    def _clamp(value, lo=0, hi=100):
        return max(lo, min(hi, value))
