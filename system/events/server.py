# -*- coding: utf-8 -*-
"""重要事件（events）· 独立服务入口 —— 纯标准库，零第三方依赖。

- 端口 58019（Windows 保留段 57859-57958 之外，已核）
- 前端：app/events/（本服务直接托管）
- 数据：data/events/events.db（SQLite）
- 数据源：**只消费第三方接口** —— RSSHub（联播）+ 东方财富数据中心（宏观/日历）
  ⚠️ 运行时不请求任何 .gov.cn / cctv.com 域名；那些链接只作为人工审查外链出现在页面上
- 只读镜像：不含评论/解读/推算，写入的只有抓来的原始数值

运行: python server.py
"""
from __future__ import annotations

import datetime as dt
import json
import logging
import os
import sys
import threading
import time
import urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

BASE = os.path.dirname(os.path.abspath(__file__))               # system/events
ROOT = os.path.dirname(os.path.dirname(BASE))                   # gongzuotai
APP_FRONTEND = os.path.join(ROOT, "app", "events")              # 前端目录
PORT = int(os.environ.get("PORT", "58019"))
# 验收脚本用它起一个「空库 + 不同步」的实例，验证无数据时显示「暂无数据」而非 0
NO_SYNC = os.environ.get("EVENTS_NO_SYNC", "") not in ("", "0", "false")

sys.path.insert(0, BASE)

# 本机控制台默认 GBK，日志里的中文会花屏 —— 统一按 UTF-8 输出。
# ⚠️ 必须在 logging.basicConfig 之前做：basicConfig 会把当时的 sys.stderr 句柄
#    绑到 handler 上，之后再 reconfigure 就晚了（日志文件里仍是 GBK 乱码）。
for _stream in (sys.stdout, sys.stderr):
    try:
        _stream.reconfigure(encoding="utf-8", errors="replace")
    except (AttributeError, ValueError):
        pass

import db                                                        # noqa: E402
import fetch_akshare as fa                                      # noqa: E402
import fetch_announce as fan                                    # noqa: E402
import fetch_eastmoney as fe                                     # noqa: E402
import fetch_worldbank as fw                                      # noqa: E402
import fetch_xwlb as fx                                          # noqa: E402
from metrics import METRICS, REJECTED                            # noqa: E402

# 库与设置的落盘目录（db.DATA_DIR 支持 EVENTS_DATA_DIR 覆盖）
DATA_DIR = db.DATA_DIR
SETTINGS_PATH = os.path.join(DATA_DIR, "settings.json")

logging.basicConfig(level=logging.INFO,
                    format="%(asctime)s [%(levelname)s] %(message)s",
                    datefmt="%Y-%m-%d %H:%M:%S")
logger = logging.getLogger("events")

MIME = {
    ".html": "text/html; charset=utf-8",
    ".js": "application/javascript; charset=utf-8",
    ".css": "text/css; charset=utf-8",
    ".json": "application/json; charset=utf-8",
    ".svg": "image/svg+xml",
    ".png": "image/png",
    ".jpg": "image/jpeg",
    ".ico": "image/x-icon",
    ".woff2": "font/woff2",
}

# ── 数据源单元（各自独立健康状态与冷却） ─────────────────────────────────────
SOURCE_UNITS = {
    "rsshub": {
        "name": "RSSHub · 新闻联播",
        "host": "rsshub.rssforever.com",
        "desc": "RSSHub 聚合路由 /cctv/xwlb，一次返回 20 期，每期含全部条目（标题 + 时长 + 央视网原链）",
        "scope": "联播",
    },
    "eastmoney_metrics": {
        "name": "东方财富数据中心 · 宏观指标",
        "host": "datacenter-web.eastmoney.com",
        "desc": "reportName + 字段映射，字段表见 metrics.py（唯一事实源）",
        "scope": "指标",
    },
    "eastmoney_calendar": {
        "name": "东方财富数据中心 · 发布日历",
        "host": "datacenter-web.eastmoney.com",
        "desc": "reportName=RPT_CPH_FECALENDAR，filter 限定 CITY=中国",
        "scope": "日历",
    },
    "worldbank": {
        "name": "世界银行 · 年度人口指标",
        "host": "api.worldbank.org",
        "desc": "WDI 公开 API（SP.DYN.CBRT.IN 等），数值与官方逐年程序比对差 0",
        "scope": "指标",
    },
    "statsgov": {
        "name": "国家统计局官方机器接口 · 经 AKShare",
        "host": "data.stats.gov.cn",
        "desc": "AKShare 调官方 JSON 数据流接口取年末人口 / 商品房销售面积 / 城镇调查失业率。"
                "只取机器接口，不抓官网网页；AKShare 为可选依赖",
        "scope": "指标",
    },
    "announce": {
        "name": "官方公布数 · 第三方新闻聚合",
        "host": "search-api-web.eastmoney.com",
        "desc": "考研报名人数、国考过审人数这类「一年公布一次」的数：官方只发公告、"
                "没有时序接口，这里从第三方新闻聚合接口的官方通稿转载里严格抽取",
        "scope": "指标",
    },
}

TTL = {"rsshub": 1800, "eastmoney_metrics": 7200, "eastmoney_calendar": 1800,
       "worldbank": 86400, "statsgov": 21600, "announce": 21600}

# 东财源里需要专门取数的指标（通用 fetch_metric 搞不定：70 城房价要按城市过滤 + 指数换算）
CUSTOM_EASTMONEY = {
    "house_second_price": fe.fetch_house_second_price,
}
COOLDOWN_SEC = 1800            # 连续失败 3 次 → 冷却 30 分钟
MAX_FAILS = 3
SYNC_BUDGET = 40.0             # 单次同步总时长上限（秒）


# ══════════════════════════════════════════════════════════════════════════════
# 设置
# ══════════════════════════════════════════════════════════════════════════════
DEFAULT_SETTINGS = {
    "rsshub_endpoint": fx.DEFAULT_ENDPOINT,
    "auto_sync": True,
    "sync_interval_minutes": 30,
}


def load_settings() -> dict:
    data = dict(DEFAULT_SETTINGS)
    try:
        with open(SETTINGS_PATH, "r", encoding="utf-8") as f:
            raw = json.load(f)
        if isinstance(raw, dict):
            data.update({k: v for k, v in raw.items() if k in DEFAULT_SETTINGS})
    except (OSError, ValueError):
        pass
    return data


def save_settings(patch: dict) -> dict:
    data = load_settings()
    before = data.get("rsshub_endpoint")
    for k, v in (patch or {}).items():
        if k not in DEFAULT_SETTINGS:
            continue
        if k == "rsshub_endpoint":
            v = str(v or "").strip().rstrip("/")
            if not v.startswith(("http://", "https://")):
                v = fx.DEFAULT_ENDPOINT
        if k == "sync_interval_minutes":
            try:
                v = max(5, min(1440, int(v)))
            except (TypeError, ValueError):
                v = DEFAULT_SETTINGS[k]
        if k == "auto_sync":
            v = bool(v)
        data[k] = v
    os.makedirs(DATA_DIR, exist_ok=True)
    tmp = SETTINGS_PATH + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=2)
    os.replace(tmp, SETTINGS_PATH)

    # 换了 RSSHub 端点 = 换了上游，之前那个源的熔断状态跟新端点无关，清掉，
    # 否则用户改完端点还要干等 30 分钟冷却才生效。
    if data.get("rsshub_endpoint") != before:
        try:
            conn = db.connect()
            try:
                conn.execute(
                    "INSERT INTO source_state (source, last_ok_at, last_fail_at, last_error, "
                    "consecutive_fails) VALUES ('rsshub', NULL, NULL, NULL, 0) "
                    "ON CONFLICT(source) DO UPDATE SET last_fail_at=NULL, last_error=NULL, "
                    "consecutive_fails=0")
                conn.commit()
            finally:
                conn.close()
        except Exception:                              # noqa: BLE001
            pass
    return data


# ══════════════════════════════════════════════════════════════════════════════
# 同步管理
# ══════════════════════════════════════════════════════════════════════════════
class SyncManager:
    """按单元同步，带 TTL 缓存、连续失败熔断、总时长上限。

    失败**保留上次成功数据**（不删行），只把失败记到 source_state，
    让 UI 打「数据更新于 X 小时前（本次同步失败）」。
    """

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._last_run: dict[str, float] = {}
        self._running = False
        self._last_error: dict[str, str] = {}

    # ---- 状态 ----
    @property
    def running(self) -> bool:
        return self._running

    def status(self) -> dict:
        conn = db.connect()
        try:
            states = db.get_source_states(conn)
        finally:
            conn.close()
        out = {}
        for key, unit in SOURCE_UNITS.items():
            st = states.get(key, {})
            fails = int(st.get("consecutive_fails") or 0)
            last_ok = st.get("last_ok_at")
            age = None
            if last_ok:
                try:
                    age = int(time.time() - time.mktime(time.strptime(last_ok, "%Y-%m-%d %H:%M:%S")))
                except ValueError:
                    age = None
            cooled = fails >= MAX_FAILS and age is not None and age < COOLDOWN_SEC
            out[key] = {
                "key": key,
                "name": unit["name"],
                "host": unit["host"],
                "desc": unit["desc"],
                "scope": unit["scope"],
                "last_ok_at": last_ok,
                "last_fail_at": st.get("last_fail_at"),
                "last_error": st.get("last_error"),
                "consecutive_fails": fails,
                "stale": bool(age is not None and age > TTL[key] * 2),
                "cooling": cooled,
                "age_seconds": age,
                "endpoint": self._endpoint_for(key),
                "running": self._running,
            }
        return out

    @staticmethod
    def _endpoint_for(key: str) -> str:
        if key == "rsshub":
            return load_settings()["rsshub_endpoint"] + fx.ROUTE
        if key == "worldbank":
            return "api.worldbank.org · " + "、".join(
                m["report_name"] for m in METRICS if m.get("source") == "worldbank")
        if key == "statsgov":
            return "data.stats.gov.cn · 年度数据(人口) · 月度数据(房地产/失业率)"
        if key == "announce":
            return "search-api-web.eastmoney.com · 官方通稿转载抽取"
        report = "RPT_CPH_FECALENDAR" if key == "eastmoney_calendar" else "（多项）"
        return f"datacenter-web.eastmoney.com · {report}"

    # ---- 触发 ----
    def trigger(self, src: str = "all", force: bool = False) -> dict:
        """起后台线程跑同步（不阻塞 HTTP 响应）。"""
        with self._lock:
            if self._running:
                return {"ok": True, "started": False, "reason": "已有同步在跑"}
            self._running = True
        targets = self._resolve_targets(src)
        t = threading.Thread(target=self._run, args=(targets, force), daemon=True)
        t.start()
        return {"ok": True, "started": True, "targets": targets, "force": force}

    def sync_now(self, src: str = "all", force: bool = False) -> dict:
        """同步跑完再返回（给 probe / 脚本用）。"""
        with self._lock:
            if self._running:
                return {"ok": True, "started": False, "reason": "已有同步在跑"}
            self._running = True
        try:
            return self._run(self._resolve_targets(src), force)
        finally:
            self._running = False

    @staticmethod
    def _resolve_targets(src: str) -> list[str]:
        if not src or src == "all":
            return list(SOURCE_UNITS.keys())
        wanted = [s.strip() for s in str(src).split(",") if s.strip()]
        return [w for w in wanted if w in SOURCE_UNITS]

    # ---- 执行 ----
    def _run(self, targets: list[str], force: bool) -> dict:
        deadline = time.time() + SYNC_BUDGET
        results: dict[str, dict] = {}
        try:
            for key in targets:
                if time.time() > deadline:
                    results[key] = {"ok": False, "error": "超出同步总时长上限（40s），本次跳过"}
                    continue
                results[key] = self._sync_one(key, force)
        finally:
            with self._lock:
                self._running = False
        return {"ok": True, "results": results}

    def _sync_one(self, key: str, force: bool) -> dict:
        conn = db.connect()
        try:
            db.init_db(conn)
            states = db.get_source_states(conn)
            st = states.get(key, {})
            fails = int(st.get("consecutive_fails") or 0)
            last_ok = st.get("last_ok_at")

            # 熔断：连续失败 3 次 → 冷却 30 分钟，不再打上游
            # ⚠️ 冷却时间要从**最后一次失败**算起（last_fail_at），不是最后一次成功：
            #    从没成功过的源 last_ok_at 是 NULL，用它当基准就永远不会冷却，
            #    会一直去撞一个坏掉的上游。
            if not force and fails >= MAX_FAILS:
                since = 0.0
                if st.get("last_fail_at"):
                    try:
                        since = time.time() - time.mktime(
                            time.strptime(st["last_fail_at"], "%Y-%m-%d %H:%M:%S"))
                    except ValueError:
                        since = 0.0
                if since < COOLDOWN_SEC:
                    return {"ok": False, "skipped": True,
                            "error": f"连续失败 {fails} 次，冷却中"
                                      f"（{int(COOLDOWN_SEC - since)}s 后重试）"}

            # TTL 缓存
            if not force and key in self._last_run and (time.time() - self._last_run[key]) < TTL[key]:
                return {"ok": True, "skipped": True, "reason": "缓存未过期"}

            t0 = time.time()
            try:
                if key == "rsshub":
                    n = self._sync_xwlb(conn)
                elif key == "eastmoney_metrics":
                    n = self._sync_metrics(conn)
                elif key == "worldbank":
                    n = self._sync_worldbank(conn)
                elif key == "statsgov":
                    n = self._sync_statsgov(conn)
                elif key == "announce":
                    n = self._sync_announce(conn)
                else:
                    n = self._sync_calendar(conn)
            except fa.AkshareMissing as e:
                # AKShare 是可选依赖：没装不算「上游故障」，不该把熔断计数器打满
                msg = str(e)
                db.set_source_state(conn, key, False, msg, count_fail=False)
                conn.commit()
                logger.warning("跳过 %s：%s", key, msg)
                return {"ok": False, "skipped": True, "error": msg}
            except Exception as e:                       # noqa: BLE001
                msg = f"{type(e).__name__}: {e}"
                db.set_source_state(conn, key, False, msg)
                conn.commit()
                logger.warning("同步失败 %s: %s", key, msg)
                return {"ok": False, "error": msg}

            db.set_source_state(conn, key, True)
            conn.commit()
            self._last_run[key] = time.time()
            return {"ok": True, "rows": n, "seconds": round(time.time() - t0, 2)}
        finally:
            conn.close()

    def _sync_xwlb(self, conn) -> int:
        endpoint = load_settings()["rsshub_endpoint"]
        episodes = fx.fetch(endpoint)
        ts = db.now()
        total = 0
        for ep in episodes:
            db.upsert_episode(conn, {**ep, "fetched_at": ts})
            total += db.upsert_items(conn, ep["d"], ep["items"])
        conn.commit()
        logger.info("联播入库：%d 期 / %d 条", len(episodes), total)
        return total

    @staticmethod
    def _upsert_metric_def(conn, m: dict) -> None:
        """指标定义落库（改 metrics.py 后重跑同步即可更新口径说明）。"""
        conn.execute(
            """INSERT INTO metric_def (code,name,unit,freq,report_name,value_field,value_label,
                    value_kind,yoy_field,yoy_label,yoy_kind,value2_field,value2_label,value_scale,source,
                    verify,verify_note,org_note,official_url,sort)
               VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
               ON CONFLICT(code) DO UPDATE SET
                 name=excluded.name, unit=excluded.unit, freq=excluded.freq,
                 report_name=excluded.report_name, value_field=excluded.value_field,
                 value_label=excluded.value_label, value_kind=excluded.value_kind,
                 yoy_field=excluded.yoy_field, yoy_label=excluded.yoy_label,
                 yoy_kind=excluded.yoy_kind,
                 value2_field=excluded.value2_field, value2_label=excluded.value2_label,
                 value_scale=excluded.value_scale, source=excluded.source,
                 verify=excluded.verify, verify_note=excluded.verify_note,
                 org_note=excluded.org_note, official_url=excluded.official_url,
                 sort=excluded.sort""",
            (m["code"], m["name"], m.get("unit"), m["freq"], m["report_name"], m["value_field"],
             m.get("value_label"), m["value_kind"], m.get("yoy_field"), m.get("yoy_label"),
             m.get("yoy_kind") or "rate",
             m.get("value2_field"), m.get("value2_label"),
             float(m.get("value_scale") or 1), m.get("source") or "eastmoney",
             m["verify"], m.get("verify_note"), m.get("org_note"),
             m.get("official_url"), m.get("sort", 0)),
        )

    def _write_metric_defs(self, conn) -> None:
        """指标定义落库（改 metrics.py 后重跑同步即可更新口径说明）。

        准入指标 + 已剔除口径都要写：数据源页要能看到「为什么没有它」。
        """
        for m in METRICS:
            self._upsert_metric_def(conn, m)
        for m in REJECTED:
            conn.execute(
                """INSERT INTO metric_def (code,name,unit,freq,report_name,value_field,value_label,
                        value_kind,yoy_field,yoy_label,yoy_kind,value2_field,value2_label,value_scale,source,
                        verify,verify_note,org_note,official_url,sort)
                   VALUES (?,?,NULL,'',?,'','', 'level',NULL,NULL,'rate',NULL,NULL,1,'',?,?,?,?,?)
                   ON CONFLICT(code) DO UPDATE SET
                     name=excluded.name, report_name=excluded.report_name, verify=excluded.verify,
                     verify_note=excluded.verify_note, org_note=excluded.org_note,
                     official_url=excluded.official_url, sort=excluded.sort""",
                (m["code"], m["name"], m["report_name"], m["verify"], m["verify_note"],
                 m["org_note"], m["official_url"], m["sort"]),
            )
        # 注册表里删掉的指标，库里也要跟着走 —— metrics.py 是唯一事实源，
        # 不然数据源页会一直挂着过时的口径说明（例如早已改成可用的那条）。
        known = {m["code"] for m in METRICS} | {m["code"] for m in REJECTED}
        stale = [r[0] for r in conn.execute("SELECT code FROM metric_def")
                 if r[0] not in known]
        for code in stale:
            conn.execute("DELETE FROM metric_point WHERE code=?", (code,))
            conn.execute("DELETE FROM metric_def WHERE code=?", (code,))
        if stale:
            logger.info("清理已从注册表移除的指标：%s", "、".join(stale))
        conn.commit()

    def _sync_metrics(self, conn) -> int:
        # ⚠️ 顺序要紧：metric_point 外键指向 metric_def(code)，
        #    先写定义再写数据点，否则 FOREIGN KEY constraint failed。
        self._write_metric_defs(conn)

        total = 0
        errors = []
        for m in METRICS:
            if m.get("source") != "eastmoney":
                continue                      # 世行/官方/公告那几组由各自的 _sync_* 负责
            try:
                if m["code"] in CUSTOM_EASTMONEY:
                    points = CUSTOM_EASTMONEY[m["code"]]()
                else:
                    points = fe.fetch_metric(m)
            except Exception as e:                       # noqa: BLE001
                errors.append(f"{m['code']}: {type(e).__name__}: {e}")
                logger.warning("指标拉取失败 %s: %s", m["code"], e)
                continue
            total += db.upsert_metric_points(conn, m["code"], points)
        conn.commit()
        if errors and total == 0:
            raise RuntimeError("；".join(errors))
        logger.info("东财指标入库：%d 个数据点", total)
        return total

    def _sync_worldbank(self, conn) -> int:
        """世界银行那组：人口 / 出生率 / 死亡率 / ILO 失业率。"""
        self._write_metric_defs(conn)
        total = 0
        errors = []
        for m in METRICS:
            if m.get("source") != "worldbank":
                continue
            try:
                points = fw.fetch_series(m["report_name"])
            except Exception as e:                       # noqa: BLE001
                errors.append(f"{m['code']}: {type(e).__name__}: {e}")
                logger.warning("世行指标拉取失败 %s: %s", m["code"], e)
                continue
            total += db.upsert_metric_points(conn, m["code"], points)
        conn.commit()
        if errors and total == 0:
            raise RuntimeError("；".join(errors))
        logger.info("世行指标入库：%d 个数据点", total)
        return total

    def _sync_statsgov(self, conn) -> int:
        """国家统计局官方机器接口（经 AKShare）：人口 / 商品房销售 / 失业率 / 研究生招生。"""
        self._write_metric_defs(conn)
        if not fa.available():
            raise fa.AkshareMissing(
                "未安装 AKShare（可选依赖）：pip install akshare 后重跑同步即可取到"
                "年末人口、商品房销售面积、城镇调查失业率与研究生招生数")

        total = 0
        errors = []

        pop = fa.fetch_population_annual()
        pop_pts = pop["total"]
        total += db.upsert_metric_points(conn, "population", pop_pts)
        total += db.upsert_metric_points(conn, "pop_growth", fa.derive_growth(pop_pts))
        total += db.upsert_metric_points(conn, "urban_rate",
                                         fa.derive_urban_rate(pop_pts, pop["urban"]))

        try:
            total += db.upsert_metric_points(conn, "house_sale_area",
                                             fa.fetch_house_sale_area())
        except Exception as e:                       # noqa: BLE001
            errors.append(f"house_sale_area: {type(e).__name__}: {e}")

        try:
            total += db.upsert_metric_points(conn, "grad_enroll",
                                             fa.fetch_grad_enrollment())
        except Exception as e:                       # noqa: BLE001
            errors.append(f"grad_enroll: {type(e).__name__}: {e}")

        try:
            unemp_pts = fa.fetch_urban_unemployment()
            total += db.upsert_metric_points(conn, "unemployment_cn", unemp_pts)
        except Exception as e:                       # noqa: BLE001
            errors.append(f"unemployment_cn: {type(e).__name__}: {e}")

        conn.commit()
        if errors and total == 0:
            raise RuntimeError("；".join(errors))
        logger.info("官方机器接口指标入库：%d 个数据点", total)
        return total

    def _sync_announce(self, conn) -> int:
        """官方公布数（公告类）：从第三方新闻聚合接口严格抽取。

        两个指标共用一份语料（一次搜索、一次解析），省一半请求。
        """
        self._write_metric_defs(conn)
        total = 0
        errors = []
        try:
            fetched = fan.fetch_all()
        except Exception as e:                           # noqa: BLE001
            raise RuntimeError(f"announce 取数失败：{type(e).__name__}: {e}") from None
        for m in METRICS:
            if m.get("source") != "announce":
                continue
            try:
                points = fetched.get(m["code"]) or []
            except Exception as e:                       # noqa: BLE001
                errors.append(f"{m['code']}: {type(e).__name__}: {e}")
                continue
            total += db.upsert_metric_points(conn, m["code"], points)
            if points:
                media = points[-1].get("media") or []
                logger.info("公告指标 %s：%d 个年度点（最新 %s，佐证媒体 %s）",
                            m["code"], len(points), points[-1]["period"],
                            "/".join(media[:4]))
            else:
                logger.info("公告指标 %s：本期无可印证数据点（宁缺勿错，不补值）", m["code"])
        conn.commit()
        if errors and total == 0:
            raise RuntimeError("；".join(errors))
        logger.info("官方公布数入库：%d 个数据点", total)
        return total

    def _sync_calendar(self, conn) -> int:
        events = fe.fetch_calendar()
        n = db.upsert_calendar(conn, events)
        conn.commit()
        logger.info("日历入库：%d 条", n)
        return n


SYNC = SyncManager()


def _auto_sync_loop() -> None:
    """后台守护：按设置的间隔与 TTL 触发同步。"""
    while True:
        if NO_SYNC:
            time.sleep(60)
            continue
        try:
            s = load_settings()
            if s.get("auto_sync"):
                SYNC.trigger("all", force=False)
        except Exception as exc:                        # noqa: BLE001
            logger.warning("自动同步异常: %s", exc)
        time.sleep(60)


# ══════════════════════════════════════════════════════════════════════════════
# API
# ══════════════════════════════════════════════════════════════════════════════
def api_health(params, body, query):
    return {"ok": True, "app": "events", "port": PORT,
            "version": "2.0", "data_source": "third-party-only"}, 200


def _scale_point(p: dict | None, scale: float | None) -> dict | None:
    """展示缩放：库里存原始值，按 value_scale 折算成展示量纲。

    例：世界银行人口给的是「人」，value_scale=10000 → 展示成「万人」。
    只折算**量纲**（value / value2），同比、增长率本身是比率，不折算。
    """
    if not p:
        return p
    s = float(scale or 1)
    if s == 1:
        return dict(p)
    out = dict(p)
    for k in ("value", "value2"):
        if out.get(k) is not None:
            out[k] = round(out[k] / s, 4)
    return out


def api_dashboard(params, body, query):
    conn = db.connect()
    try:
        db.init_db(conn)
        eps = db.list_episodes(conn, 1)
        latest_ep = eps[0] if eps else None

        verified = [m for m in db.list_metrics(conn) if m["verify"] == "ok"]
        core_codes = ["cpi", "ppi", "indus", "retail"]
        latest = db.latest_points(conn, core_codes)

        today = dt.date.today().isoformat()
        upcoming = [e for e in db.list_calendar(conn) if e["start_at"][:10] >= today]
        recent30 = [e for e in db.list_calendar(conn)
                    if today <= e["start_at"][:10] <= (dt.date.today() + dt.timedelta(days=30)).isoformat()]

        sources = SYNC.status()
        ok_src = sum(1 for s in sources.values() if s["last_ok_at"] and not s["stale"])
        total_src = len(sources)

        latest_items = []
        if latest_ep:
            rows = conn.execute(
                "SELECT seq,title,url,duration FROM xwlb_item WHERE d=? AND is_full=0 ORDER BY seq ASC",
                (latest_ep["d"],)).fetchall()
            latest_items = [dict(r) for r in rows]

        core = []
        for code in core_codes:
            m = db.get_metric(conn, code)
            if not m or m["verify"] != "ok":
                continue
            p = _scale_point(latest.get(code), m["value_scale"])
            core.append({
                "code": code, "name": m["name"], "unit": m["unit"],
                "value": p["value"] if p else None,
                "yoy": p["yoy"] if p else None,
                "value_kind": m["value_kind"],
                "value_label": m["value_label"], "yoy_label": m["yoy_label"],
                "period": p["period"] if p else None,
                "period_text": p["period_text"] if p else None,
            })
        return {
            "ok": True,
            "data": {
                "latest_episode": latest_ep,
                "latest_items": latest_items,
                "verified_count": len(verified),
                "total_metrics": len(db.list_metrics(conn)),
                "upcoming": upcoming[:5],
                "upcoming_total": len(upcoming),
                "recent30_count": len(recent30),
                "core": core,
                "sources": sources,
                "source_ok": ok_src,
                "source_total": total_src,
                "freshness": db.data_freshness(conn),
                "syncing": SYNC.running,
            },
        }, 200
    finally:
        conn.close()


def api_xwlb_dates(params, body, query):
    try:
        limit = max(1, min(60, int(query.get("limit", 20))))
    except (TypeError, ValueError):
        limit = 20
    conn = db.connect()
    try:
        return {"ok": True, "data": {"items": db.list_episodes(conn, limit)}}, 200
    finally:
        conn.close()


def api_xwlb(params, body, query):
    raw = (query.get("d") or "").strip()
    d = raw.replace("-", "")
    if len(d) == 8 and d.isdigit():
        d = f"{d[:4]}-{d[4:6]}-{d[6:]}"
    if not d:
        return {"ok": False, "error": "缺少参数 d（日期，如 20261023）"}, 400
    conn = db.connect()
    try:
        ep = db.get_episode(conn, d)
        if not ep:
            return {"ok": False, "error": f"没有 {d} 这一期"}, 404
        return {"ok": True, "data": ep}, 200
    finally:
        conn.close()


def api_metrics(params, body, query):
    conn = db.connect()
    try:
        db.init_db(conn)
        defs = db.list_metrics(conn)
        latest = db.latest_points(conn, [d["code"] for d in defs])
        items = []
        for d in defs:
            p = latest.get(d["code"])
            items.append({
                "code": d["code"], "name": d["name"], "unit": d["unit"], "freq": d["freq"],
                "report_name": d["report_name"], "value_field": d["value_field"],
                "value_label": d["value_label"], "value_kind": d["value_kind"],
                "yoy_field": d["yoy_field"], "yoy_label": d["yoy_label"],
                "yoy_kind": d["yoy_kind"] or "rate",
                "value2_field": d["value2_field"], "value2_label": d["value2_label"],
                "verify": d["verify"], "verify_note": d["verify_note"],
                "org_note": d["org_note"], "official_url": d["official_url"],
                "source": d["source"], "value_scale": d["value_scale"],
                "latest": _scale_point(p, d["value_scale"]),
            })
        return {"ok": True, "data": {"items": items}}, 200
    finally:
        conn.close()


def api_metric_series(params, body, query):
    code = (query.get("code") or "").strip().lower()
    if not code:
        return {"ok": False, "error": "缺少参数 code"}, 400
    try:
        limit = max(1, min(240, int(query.get("limit", 36))))
    except (TypeError, ValueError):
        limit = 36
    conn = db.connect()
    try:
        m = db.get_metric(conn, code)
        if not m:
            return {"ok": False, "error": f"没有指标 {code}"}, 404
        return {"ok": True, "data": {"metric": m, "points": [_scale_point(p, m["value_scale"]) for p in db.metric_series(conn, code, limit)]}}, 200
    finally:
        conn.close()


def api_calendar(params, body, query):
    try:
        days = max(1, min(180, int(query.get("days", 30))))
    except (TypeError, ValueError):
        days = 30
    conn = db.connect()
    try:
        today = dt.date.today()
        since = (today - dt.timedelta(days=days)).isoformat()
        until = (today + dt.timedelta(days=days)).isoformat()
        items = db.list_calendar(conn, since, until)
        return {"ok": True, "data": {"items": items, "since": since, "until": until}}, 200
    finally:
        conn.close()


def api_sources(params, body, query):
    conn = db.connect()
    try:
        rejected = [dict(r) for r in conn.execute(
            "SELECT code,name,report_name,verify,verify_note,org_note,official_url "
            "FROM metric_def WHERE verify='rejected' ORDER BY sort")]
    finally:
        conn.close()
    return {"ok": True, "data": {
        "sources": list(SYNC.status().values()),
        "rejected": rejected,
        "syncing": SYNC.running,
    }}, 200


def api_sync(params, body, query):
    src = (query.get("src") or "all").strip()
    force = str(query.get("force", "")).lower() in ("1", "true", "yes")
    result = SYNC.trigger(src, force=force)
    return {"ok": True, "data": result}, 200


def api_search(params, body, query):
    q = (query.get("q") or "").strip()
    if not q:
        return {"ok": True, "data": {"items": [], "q": q}}, 200
    like = f"%{q}%"
    conn = db.connect()
    try:
        rows = conn.execute(
            """SELECT d, seq, title, url, duration, is_full FROM xwlb_item
               WHERE title LIKE ? ORDER BY d DESC, seq ASC LIMIT 60""", (like,)).fetchall()
        items = [{"kind": "xwlb", "date": r["d"], "seq": r["seq"], "title": r["title"],
                  "url": r["url"], "duration": r["duration"], "is_full": r["is_full"]}
                 for r in rows]
        mrows = conn.execute(
            """SELECT code, name, unit, verify, verify_note, org_note, official_url
               FROM metric_def WHERE verify IN ('ok','unverified')
               AND (name LIKE ? OR code LIKE ?) ORDER BY sort""", (like, like)).fetchall()
        metrics = [dict(r) for r in mrows]
        return {"ok": True, "data": {"items": items, "metrics": metrics, "q": q}}, 200
    finally:
        conn.close()


def api_settings(params, body, query):
    if params.get("method") == "POST" or body:
        patch = body if isinstance(body, dict) else {}
        data = save_settings(patch)
        return {"ok": True, "data": data}, 200
    return {"ok": True, "data": load_settings()}, 200


def api_cache_clear(params, body, query):
    """清缓存：只删派生数据（联播/日历/指标点），保留指标定义与源状态。"""
    conn = db.connect()
    try:
        db.init_db(conn)
        cur = conn.executescript(
            "DELETE FROM xwlb_item; DELETE FROM xwlb_episode;"
            " DELETE FROM metric_point; DELETE FROM calendar_event;")
        conn.commit()
        return {"ok": True, "data": {"cleared": True}}, 200
    finally:
        conn.close()


ROUTES = [
    ("GET", "/api/health", api_health),
    ("GET", "/api/dashboard", api_dashboard),
    ("GET", "/api/xwlb/dates", api_xwlb_dates),
    ("GET", "/api/xwlb", api_xwlb),
    ("GET", "/api/metrics", api_metrics),
    ("GET", "/api/metrics/series", api_metric_series),
    ("GET", "/api/calendar", api_calendar),
    ("GET", "/api/sources", api_sources),
    ("POST", "/api/sync", api_sync),
    ("GET", "/api/search", api_search),
    ("GET", "/api/settings", api_settings),
    ("POST", "/api/settings", api_settings),
    ("POST", "/api/cache/clear", api_cache_clear),
]


# ══════════════════════════════════════════════════════════════════════════════
# HTTP Handler
# ══════════════════════════════════════════════════════════════════════════════
def _safe_join(root, rel):
    rel = urllib.parse.unquote(rel).lstrip("/")
    target = os.path.normpath(os.path.join(root, rel))
    try:
        if os.path.commonpath([target, root]) != root:
            return None
    except ValueError:
        return None
    return target


class Handler(BaseHTTPRequestHandler):
    server_version = "Events/2.0"
    protocol_version = "HTTP/1.1"

    def _send(self, code, ctype, payload, cache=None):
        if isinstance(payload, (dict, list)):
            payload = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        elif isinstance(payload, str):
            payload = payload.encode("utf-8")
        try:
            self.send_response(code)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(payload)))
            if cache:
                self.send_header("Cache-Control", cache)
            else:
                self.send_header("Cache-Control", "no-store, no-cache, must-revalidate, max-age=0")
            self.end_headers()
            self.wfile.write(payload)
        except (BrokenPipeError, ConnectionResetError):
            pass

    def _dispatch(self, path, query, body, method):
        for rmethod, route, fn in ROUTES:
            if method == rmethod and path == route:
                return fn({"method": method}, body, query)
        return None

    def _handle(self):
        parsed = urllib.parse.urlparse(self.path)
        path = parsed.path.rstrip("/") or "/"
        query = {k: v[0] for k, v in urllib.parse.parse_qs(parsed.query).items()}

        length = int(self.headers.get("Content-Length") or 0)
        raw = self.rfile.read(length) if length else b""
        body = None
        if raw:
            try:
                body = json.loads(raw.decode("utf-8"))
            except (ValueError, UnicodeDecodeError):
                return self._send(400, "application/json; charset=utf-8",
                                  {"ok": False, "error": "请求体不是合法 JSON"})

        if path.startswith("/api/"):
            try:
                result = self._dispatch(path, query, body, self.command)
            except Exception as exc:                    # noqa: BLE001
                logger.exception("api error: %s", path)
                return self._send(500, "application/json; charset=utf-8",
                                  {"ok": False, "error": f"{type(exc).__name__}: {exc}"})
            if result is None:
                return self._send(404, "application/json; charset=utf-8",
                                  {"ok": False, "error": "not found"})
            payload, code = result
            logger.info("%s %s -> %s", self.command, self.path, code)
            return self._send(code, "application/json; charset=utf-8", payload)

        # ---- 静态文件（前端）
        if path == "/favicon.ico":
            self._send(204, "image/x-icon", b"", cache="public, max-age=86400")
            return
        target = _safe_join(APP_FRONTEND, parsed.path)
        if not target:
            return self._send(403, "application/json; charset=utf-8", {"ok": False, "error": "forbidden"})
        if os.path.isdir(target):
            target = os.path.join(target, "index.html")
        if not os.path.isfile(target):
            return self._send(404, "application/json; charset=utf-8", {"ok": False, "error": "not found"})
        with open(target, "rb") as fh:
            data = fh.read()
        ext = os.path.splitext(target)[1].lower()
        self._send(200, MIME.get(ext, "application/octet-stream"), data)

    do_GET = do_POST = _handle

    def log_message(self, fmt, *args):
        pass


def _port_in_use(port: int) -> bool:
    """本机是否已经有实例占着这个端口。

    ⚠️ 必须自己查：HTTPServer 会设 SO_REUSEADDR，Windows 上**第二个进程照样能
    bind 成功**（netstat 里就出现两条 LISTENING），请求随机落到哪个实例全看运气，
    而且跑的是旧代码。所以启动前先探一下，已经有人在跑就直接退，别装没听见。
    """
    import socket
    s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    try:
        s.settimeout(0.6)
        s.connect(("127.0.0.1", port))
        return True
    except OSError:
        return False
    finally:
        s.close()


def main():
    if _port_in_use(PORT):
        logger.error("端口 %d 已被另一个实例占用，本进程退出（别起两份）", PORT)
        raise SystemExit(1)

    os.makedirs(DATA_DIR, exist_ok=True)
    conn = db.connect()
    try:
        db.init_db(conn)
    finally:
        conn.close()

    threading.Thread(target=_auto_sync_loop, daemon=True).start()
    # 冷启动先拉一轮，别让用户对着空页面等
    if not NO_SYNC:
        SYNC.trigger("all", force=False)

    srv = ThreadingHTTPServer(("127.0.0.1", PORT), Handler)
    logger.info("重要事件服务启动: http://127.0.0.1:%d  (前端: %s, 库: %s)",
                PORT, APP_FRONTEND, db.DB_PATH)
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        srv.server_close()


if __name__ == "__main__":
    main()
