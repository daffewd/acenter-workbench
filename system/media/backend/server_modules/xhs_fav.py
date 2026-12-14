# -*- coding: utf-8 -*-
# Loaded by backend/server.py into the shared Flask runtime namespace.
"""小红书收藏 · 自动读取与总结。

设计：
- 与 value_analysis.py / risk_rules.py 同一套约定：exec 进共享命名空间，用 @app.route 注册。
- 复用 xhs_spider.py 的 _get_xhs_spider()（Cookie 缓存 / 失效提示 / 扫码登录），
  复用 call_glm_chat（glm_hotspot_publish.py）做摘要与汇总，复用 get_db() / app_log()。
- 全链路**只读**：不点赞、不评论、不发布、不取消收藏。仅读当前 Cookie 登录账号自己的收藏。
- 两阶段同步：列表便宜（1 次分页拉全），正文昂贵（逐篇请求）→ 正文必须节流 + 增量。

⚠️ 共享命名空间铁律（踩过）：
- 顶层常量一律 XHSFAV_ 前缀，避免遮蔽其它模块（如 PLATFORM_NAMES）。
- 顶层 `import datetime` 模块本体，用 datetime.datetime.xxx()；绝不 from datetime import datetime。
- 模块必须排在 xhs_spider.py / glm_hotspot_publish.py / value_analysis.py 之后加载。
"""

import base64
import datetime
import hashlib
import json
import os
import random
import re
import threading
import time
import traceback
import urllib.error
import urllib.request

# ── 常量（作默认参数用的必须定义在函数之前）──────────────────────────────────
XHSFAV_DETAIL_INTERVAL = 4.5          # 逐篇详情之间的基础间隔（秒）
XHSFAV_DETAIL_JITTER = 2.0            # 抖动，固定间隔最像机器人
# 间隔从 2.5s 提到 4.5s：实测 2.5s 节奏跑满一批后小红书会开始限流（空 items），
# 放慢能明显压低被限流的比例，总吞吐未必更差（被限流的请求等于白烧预算）。
XHSFAV_SYNC_LIMIT = 60                # 单轮补正文上限
XHSFAV_DAILY_CAP = 300                # 每日详情请求硬上限（落盘计数，重启不丢）
XHSFAV_MAX_FAIL = 3                   # 连续**硬**失败几次后转 gone
XHSFAV_SOFT_BACKOFF = (6, 15, 30, 45)  # 遇限流（空 items）时的退避阶梯（秒）
XHSFAV_SOFT_ABORT = 12                # 连续这么多次限流就放弃本轮（别把预算烧在被限流的请求上）
XHSFAV_AUTO_MAX_ATTEMPTS = 3          # 定时任务一天最多尝试几次（失败才重试，成功即销账）
XHSFAV_AUTO_RETRY_COOLDOWN = 1800     # 两次尝试之间至少间隔（秒），别一失败就 30s 一次空转
XHSFAV_SUMMARY_BATCH = 5              # 单篇摘要一次吃几篇
XHSFAV_DIGEST_MAX_NOTES = 120         # 一次汇总最多喂多少篇给 LLM
XHSFAV_DESC_LIMIT = 1500              # 单篇正文截断长度

XHSFAV_CONFIG_KEY = "xhs_fav_config"
# 注意：待办的 Flask 蓝图**没有** url_prefix（system/todo/server.py 里是裸 register_blueprint），
# 真实路径是根级的 /tasks，不是 /api/todo/tasks —— 后者会落到静态文件的 /<path:fname> 上返回 405。
XHSFAV_TODO_API = "http://127.0.0.1:58004/tasks"
XHSFAV_TODO_GRP = "小红书收藏"

XHSFAV_DEFAULT_CONFIG = {
    "enabled": True,
    "freq": "daily",       # daily = 每天跑一次；weekly = 只在 weekday 那天跑
    "weekday": 0,          # 0=周一（仅 freq=weekly 时生效）
    "hour": 9,
    "minute": 30,
    "limit": 300,          # 单轮补正文上限（上限 300）
    "fetch_detail": True,
    "daily_cap": 300,
    "auto_summarize": True,
}

# 同步进度（内存态；单进程 Flask，一个全局 dict + Lock 即可，与 xhs_spider 的 _xhs_login 一致）
XHSFAV_SYNC = {
    "running": False,
    "phase": "",           # list | detail | summarize | done | failed | cancelled
    "done": 0,
    "total": 0,
    "msg": "",
    "started_at": 0,
    "finished_at": 0,
    "cancel": False,
}
XHSFAV_SYNC_LOCK = threading.Lock()

# ── 登录过期 → 飞书推二维码（恢复流程）───────────────────────────────────────
# 背景：Cookie 会随时失效，而收藏同步一天只跑一次 —— 若两次之间过期，用户要等一整天
# 才会知道。这里把「扫码登录」接入飞书：过期即刻把二维码推到手机，用户远端扫一下就恢复。
XHSFAV_QR_ROUNDS = 5                  # 最多连推几张二维码（每张约 4~5 分钟）后放弃
XHSFAV_QR_POLL = 4                    # 轮询登录态间隔（秒）
XHSFAV_QR_WAIT = 300                  # 单张二维码等多久（秒），略大于 SDK 的 280s 轮询窗口
XHSFAV_SCAN_WAIT = 120                # 已扫码待确认时再多等一会（确认动作有延迟）
XHSFAV_LOGIN_WATCH_INTERVAL = 900     # 看门狗探活间隔：15 分钟
# 二维码 PNG 落盘位置。**必须是绝对路径**：data 是软链（见 MEMORY），
# 且通知中枢跑在主进程（:58990），拿到的路径要能被它直接打开。
XHSFAV_QR_DIR = os.path.join(
    globals().get("DATA_DIR") or os.path.join(os.getcwd(), "data"), "xhs_fav_qr")
# 恢复流程的内存态（单进程，一个 dict + Lock，与 XHSFAV_SYNC 一致）
XHSFAV_RECOVERY = {
    "active": False,        # 是否已有恢复会话在跑（幂等闸门，避免重复推码）
    "stop": False,          # 手动叫停（用户自己修好了 / 不想再收二维码）
    "gen": 0,               # 会话代号：force 重启时 +1，旧线程见代号变了就自行退出
    "started_at": 0,
    "rounds": 0,
    "state": "",            # waiting | scanned | success | failed | given_up | cancelled
    "msg": "",
}
XHSFAV_RECOVERY_LOCK = threading.Lock()


# ── 小工具 ────────────────────────────────────────────────────────────────
def _xhs_fav_now():
    return datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S")


def _xhs_fav_state_get(key, default=""):
    try:
        with get_db() as conn:
            row = conn.execute(
                "SELECT value FROM xhs_fav_sync_state WHERE key=?", (key,)
            ).fetchone()
        return row["value"] if row else default
    except Exception:
        return default


def _xhs_fav_state_set(key, value):
    with get_db() as conn:
        conn.execute(
            "INSERT OR REPLACE INTO xhs_fav_sync_state (key, value, updated_at) "
            "VALUES (?,?,?)", (key, str(value), _xhs_fav_now())
        )
        conn.commit()


def _xhs_fav_num(text):
    """'1.2万' / '3.5k' / '9876' → int；解析不出返回 0（不编造）。"""
    s = str(text or "").strip()
    if not s:
        return 0
    try:
        if s.endswith("万") or s.endswith("w") or s.endswith("W"):
            return int(float(s[:-1]) * 10000)
        if s.lower().endswith("k"):
            return int(float(s[:-1]) * 1000)
        return int(float(s))
    except Exception:
        return 0


def _xhs_fav_config():
    cfg = dict(XHSFAV_DEFAULT_CONFIG)
    try:
        with get_db() as conn:
            row = conn.execute(
                "SELECT value FROM app_settings WHERE key=?", (XHSFAV_CONFIG_KEY,)
            ).fetchone()
        if row:
            saved = json.loads(row["value"])
            if isinstance(saved, dict):
                for k, v in saved.items():
                    if k in cfg:
                        cfg[k] = v
    except Exception as exc:
        app_log("warn", "xhs_fav.config_load_failed", error=str(exc)[:120])
    return cfg


def _xhs_fav_save_config(raw):
    cfg = dict(XHSFAV_DEFAULT_CONFIG)
    for k, v in (raw or {}).items():
        if k in cfg:
            cfg[k] = v
    cfg["enabled"] = bool(cfg["enabled"])
    cfg["fetch_detail"] = bool(cfg["fetch_detail"])
    cfg["auto_summarize"] = bool(cfg["auto_summarize"])
    cfg["freq"] = "weekly" if str(cfg.get("freq")) == "weekly" else "daily"
    cfg["weekday"] = min(max(int(cfg["weekday"]), 0), 6)
    cfg["hour"] = min(max(int(cfg["hour"]), 0), 23)
    cfg["minute"] = min(max(int(cfg["minute"]), 0), 59)
    cfg["limit"] = min(max(int(cfg["limit"]), 1), 300)
    cfg["daily_cap"] = min(max(int(cfg["daily_cap"]), 10), 2000)
    with get_db() as conn:
        conn.execute(
            "INSERT OR REPLACE INTO app_settings (key, value, updated_at) "
            "VALUES (?,?,datetime('now','localtime'))",
            (XHSFAV_CONFIG_KEY, json.dumps(cfg, ensure_ascii=False)),
        )
        conn.commit()
    return cfg


def _xhs_fav_spider():
    """复用 xhs_spider.py 的 _get_xhs_spider()，返回 (spider, err)。"""
    try:
        return _get_xhs_spider()
    except Exception as exc:
        return None, "小红书登录态不可用（%s）" % exc


# ── 登录恢复：过期即推二维码到飞书，远端扫码后自动续跑 ──────────────────────
def _xhs_fav_login_expired_msg(msg):
    """判断一段错误信息是不是「登录态失效」（而不是限流/网络抖动）。

    只看已知的几种措辞，宁可漏报也不误报 —— 限流被当成登录失效会推一堆无用的二维码。
    """
    s = str(msg or "")
    return ("扫码登录" in s) or ("Cookie 已失效" in s) or ("登录态不可用" in s)


def _xhs_fav_pending_count():
    try:
        with get_db() as conn:
            return conn.execute(
                "SELECT COUNT(*) c FROM xhs_favorites WHERE detail_status='pending'"
            ).fetchone()["c"]
    except Exception:
        return None


def _xhs_fav_notify_login(reason="", expired=False, scanned=False,
                          image_path="", pending=None, dedup=""):
    """把登录告警投给通知中枢（error 级，不受免打扰/限流拦）。

    二维码不塞进卡片，而是给中枢一个 ``image_path``，让它**另发一条图片消息**
    —— 手机端能直接长按识别、点开看大图（见 hub._deliver）。
    """
    data = {"reason": str(reason or "")[:200],
            "expired": bool(expired), "scanned": bool(scanned)}
    if pending is not None:
        data["pending"] = pending
    title = "小红书登录已恢复" if scanned else "小红书需要重新登录"
    try:
        return _dp_notify("media.xhs_fav_login", "xhs_fav_login", data,
                          title=title, level="error",
                          dedup_key=dedup, image_path=image_path)
    except Exception as exc:                                     # noqa: BLE001
        app_log("warn", "xhs_fav.notify_login_failed", error=str(exc)[:150])
        return False


def _xhs_fav_qr_file(png_b64):
    """把二维码 PNG 落盘，返回绝对路径（失败返回 ""）。"""
    try:
        raw = base64.b64decode(png_b64 or "")
    except Exception:
        return ""
    if not raw:
        return ""
    try:
        os.makedirs(XHSFAV_QR_DIR, exist_ok=True)
        path = os.path.join(XHSFAV_QR_DIR, "xhs_login_qr.png")
        with open(path, "wb") as fh:
            fh.write(raw)
        return os.path.abspath(path)
    except Exception as exc:                                     # noqa: BLE001
        app_log("warn", "xhs_fav.qr_write_failed", error=str(exc)[:120])
        return ""


def _xhs_fav_rec_alive(gen):
    """本恢复会话是否仍然有效（未被叫停、未被新一代取代）。"""
    with XHSFAV_RECOVERY_LOCK:
        return (not XHSFAV_RECOVERY["stop"]) and int(XHSFAV_RECOVERY.get("gen") or 0) == int(gen)


def _xhs_fav_wait_login(timeout, gen=0):
    """等本轮扫码出结果，返回 (state, msg)。state ∈ success/failed/expired/timeout/cancelled。"""
    deadline = time.time() + timeout
    last = ""
    while time.time() < deadline:
        if gen and not _xhs_fav_rec_alive(gen):
            return "cancelled", "已叫停或被新会话取代"
        snap = _xhs_login_snapshot()
        state = str(snap.get("state") or "idle")
        if state != last:
            app_log("info", "xhs_fav.login_state", state=state, msg=str(snap.get("msg"))[:80])
            last = state
        if state in ("success", "failed", "expired"):
            return state, str(snap.get("msg") or "")
        time.sleep(XHSFAV_QR_POLL)
    return "timeout", ""


def _xhs_fav_wait_login_ready(max_wait=15):
    """等新 Cookie 真正生效，再自动续跑同步。

    为什么要等：SDK 的轮询线程是**先置 state=success、再写 .env**（见
    xhs_spider._xhs_qr_login_worker）。若我们一见 success 就起同步，spider
    会拿旧 Cookie 构造，白跑一轮（还可能被计成失败）。
    """
    deadline = time.time() + max_wait
    while time.time() < deadline:
        try:
            spider, err = _xhs_fav_spider()
            if not err:
                ok, _msg, _res = spider.xhs_apis.get_user_me()
                if ok:
                    return True
        except Exception:
            pass
        time.sleep(1.5)
    return False


def _xhs_fav_autostart_sync():
    """扫码恢复后自动续跑一轮完整同步（不占用定时口径）。"""
    with XHSFAV_SYNC_LOCK:
        if XHSFAV_SYNC["running"]:
            return False
        XHSFAV_SYNC.update({"running": True, "phase": "list", "done": 0, "total": 0,
                            "msg": "登录恢复，自动续跑同步", "cancel": False,
                            "started_at": time.time(), "finished_at": 0})
    limit = int(_xhs_fav_config().get("limit") or XHSFAV_SYNC_LIMIT)
    threading.Thread(target=_xhs_fav_sync_worker, args=("all", limit), daemon=True).start()
    app_log("info", "xhs_fav.login_recovered_autosync")
    return True


def _xhs_fav_login_recovery_worker(reason, gen):
    """恢复主线程：循环「推码 → 等扫 → 过期则重推」，成功后回执 + 自动续跑。

    为什么循环重推：二维码只活约 4~5 分钟，用户未必立刻看到通知。过期就换一张再推，
    最多 XHSFAV_QR_ROUNDS 轮（≈20 分钟），仍无果则停手（避免半夜无限刷屏）。
    """
    try:
        for rnd in range(XHSFAV_QR_ROUNDS):
            if not _xhs_fav_rec_alive(gen):
                return
            ok, err, png_b64 = _xhs_login_begin()
            if not ok:
                _xhs_fav_notify_login(reason="生成二维码失败：%s" % err,
                                      expired=(rnd > 0), dedup="xhs_fav.login.err")
                return
            path = _xhs_fav_qr_file(png_b64)
            if not path:
                _xhs_fav_notify_login(reason="二维码写入失败（%s）" % XHSFAV_QR_DIR,
                                      expired=(rnd > 0), dedup="xhs_fav.login.err")
                return
            with XHSFAV_RECOVERY_LOCK:
                # ⚠️ 这里**不能**调 _xhs_fav_rec_alive()：它自己会再拿一次
                # XHSFAV_RECOVERY_LOCK，而 threading.Lock 不可重入 → 直接死锁
                # （表现为恢复线程永久卡住、/login/recovery 也一起挂住）。
                if XHSFAV_RECOVERY["stop"] or int(XHSFAV_RECOVERY.get("gen") or 0) != int(gen):
                    return
                XHSFAV_RECOVERY.update({"rounds": rnd + 1, "state": "waiting",
                                        "msg": "已推送二维码（第 %d 张）" % (rnd + 1)})
            _xhs_fav_notify_login(reason=reason, expired=(rnd > 0),
                                  image_path=path, pending=_xhs_fav_pending_count(),
                                  dedup="xhs_fav.login.r%d" % rnd)
            state, msg = _xhs_fav_wait_login(XHSFAV_QR_WAIT, gen)
            if state == "scanned":
                # 已扫码但还没在手机上点确认：再多等一会
                with XHSFAV_RECOVERY_LOCK:
                    XHSFAV_RECOVERY.update({"state": "scanned", "msg": msg})
                state, msg = _xhs_fav_wait_login(XHSFAV_SCAN_WAIT, gen)
            if state == "success":
                with XHSFAV_RECOVERY_LOCK:
                    XHSFAV_RECOVERY.update({"state": "success", "msg": "登录已恢复"})
                _xhs_fav_notify_login(scanned=True, dedup="xhs_fav.login.ok")
                # 先回执（让用户立刻看到"恢复成功"），再等 Cookie 生效后续跑
                _xhs_fav_wait_login_ready()
                _xhs_fav_autostart_sync()
                return
            if state == "failed":
                with XHSFAV_RECOVERY_LOCK:
                    XHSFAV_RECOVERY.update({"state": "failed", "msg": msg})
                _xhs_fav_notify_login(reason="扫码登录失败：%s" % (msg or "未知原因"),
                                      dedup="xhs_fav.login.err")
                return
            if state == "cancelled":
                app_log("info", "xhs_fav.login_recovery_cancelled")
                return
            app_log("warn", "xhs_fav.qr_round_unfinished", round=rnd + 1, state=state)
        with XHSFAV_RECOVERY_LOCK:
            XHSFAV_RECOVERY.update({"state": "given_up", "msg": "二维码多轮未扫"})
        _xhs_fav_notify_login(
            reason="连续 %d 张二维码都没扫，先不推了；想恢复可在「小红书收藏」页点扫码登录。"
                   % XHSFAV_QR_ROUNDS, dedup="xhs_fav.login.giveup")
    except Exception as exc:                                     # noqa: BLE001
        traceback.print_exc()
        app_log("error", "xhs_fav.login_recovery_failed", error=str(exc)[:200])
    finally:
        with XHSFAV_RECOVERY_LOCK:
            if int(XHSFAV_RECOVERY.get("gen") or 0) == int(gen):
                XHSFAV_RECOVERY["active"] = False


def _xhs_fav_alert_login(reason, force=False):
    """登录过期入口：起一个恢复会话（幂等）。返回是否真的启动了。

    ``force=True`` 仅供手动「测试登录告警」/「重新推码」接口使用：它会把上一代会话
    作废（代号 +1，旧线程自行退出），而不是并发多推几条。
    """
    with XHSFAV_RECOVERY_LOCK:
        if XHSFAV_RECOVERY["active"] and not force:
            return False
        gen = int(XHSFAV_RECOVERY.get("gen") or 0) + 1
        XHSFAV_RECOVERY.update({"active": True, "stop": False, "gen": gen,
                                "started_at": time.time(), "rounds": 0,
                                "state": "waiting", "msg": "正在生成二维码"})
    threading.Thread(target=_xhs_fav_login_recovery_worker,
                     args=(str(reason or "小红书登录已过期")[:200], gen), daemon=True).start()
    return True


def _xhs_fav_cancel_login_recovery():
    """手动叫停恢复流程（不再推二维码）。返回是否确实叫停了一条会话。"""
    with XHSFAV_RECOVERY_LOCK:
        was = XHSFAV_RECOVERY["active"]
        XHSFAV_RECOVERY.update({"stop": True, "state": "cancelled", "msg": "已手动叫停"})
    return was


def _xhs_fav_login_watchdog_loop():
    """看门狗：每 15 分钟探一次登录态，失效就推二维码。

    为什么单独一条线程：收藏同步一天只跑一次，若两次之间 Cookie 失效，用户要等一整天
    才会被通知。看门狗把「过期 → 推码」压缩到 15 分钟内。探活本身就是一次 get_user_me；
    只有明确判为「登录失效」才动作，限流/网络错误一律放过（不误报）。
    """
    while True:
        try:
            if _xhs_fav_config().get("enabled"):
                with XHSFAV_RECOVERY_LOCK:
                    busy = XHSFAV_RECOVERY["active"]
                with XHSFAV_SYNC_LOCK:
                    syncing = XHSFAV_SYNC["running"]
                if not busy and not syncing:
                    bad = ""
                    spider, err = _xhs_fav_spider()
                    if err:
                        bad = err
                    else:
                        try:
                            ok, msg, _res = spider.xhs_apis.get_user_me()
                            if not ok:
                                bad = "Cookie 已失效：%s" % msg
                        except Exception:
                            bad = ""       # 网络异常不当登录失效
                    if bad and _xhs_fav_login_expired_msg(bad):
                        app_log("warn", "xhs_fav.login_watchdog_hit", detail=bad[:160])
                        _xhs_fav_alert_login(bad)
        except Exception as exc:                                 # noqa: BLE001
            app_log("warn", "xhs_fav.login_watchdog_failed", error=str(exc)[:150])
        time.sleep(XHSFAV_LOGIN_WATCH_INTERVAL)


def start_xhs_fav_login_watchdog():
    t = threading.Thread(target=_xhs_fav_login_watchdog_loop, daemon=True)
    t.start()
    app_log("info", "xhs_fav.login_watchdog_started")


def _xhs_fav_self_url(spider):
    """拿登录账号自己的 user_id，拼出 collect 接口需要的 user_url。"""
    ok, msg, res = spider.xhs_apis.get_user_me()
    if not ok or not res:
        return "", "获取本人信息失败：%s" % msg
    data = res.get("data") or {}
    user_id = (data.get("user_id")
               or (data.get("user_info") or {}).get("user_id")
               or (data.get("user") or {}).get("user_id")
               or "")
    if not user_id:
        return "", "未能从接口取到本人 user_id"
    return ("https://www.xiaohongshu.com/user/profile/%s?xsec_source=pc_feed" % user_id), ""


# ── 列表字段归一化（收藏接口与笔记接口返回结构可能不同，容错取）──────────────
def _xhs_fav_pick(item):
    card = item.get("note_card") or item
    user = card.get("user") or {}
    interact = card.get("interact_info") or {}
    note_id = (item.get("id") or card.get("note_id") or item.get("note_id") or "")
    xsec_token = (item.get("xsec_token") or card.get("xsec_token") or "")
    cover = card.get("cover") or {}
    return {
        "note_id": note_id,
        "title": (card.get("display_title") or card.get("title") or "").strip() or "无标题",
        "author": user.get("nickname") or "",
        "author_id": user.get("user_id") or "",
        "note_type": "视频" if card.get("type") == "video" else "图文",
        "cover": cover.get("url_default") or cover.get("url") or "",
        "liked_count": str(interact.get("liked_count") or ""),
        "url": ("https://www.xiaohongshu.com/explore/%s?xsec_token=%s" % (note_id, xsec_token)) if note_id else "",
    }


def _xhs_fav_risky(text):
    """调用共享的 detect_risk_terms；拿不到判定就放行（宁可多摘，不可静默吞）。"""
    try:
        hits = detect_risk_terms(text or "")
    except Exception:
        return False
    try:
        return bool(hits)
    except Exception:
        return False


# ── 阶段 1：拉收藏列表 ────────────────────────────────────────────────────
def _xhs_fav_sync_list(spider):
    """分页拉收藏列表。

    ⚠️ 不能直接用 xhs_apis.get_user_all_collect_note_info(user_url)：
    它对 xsec_source 的默认值是 "pc_search"，实测会被小红书拒（返回
    「啊哦，薯队长遇到一些小麻烦」）。改成自己翻页并显式传 "pc_user" 才拿得到数据。
    """
    user_url, err = _xhs_fav_self_url(spider)
    if err:
        return 0, err
    user_id = user_url.rsplit("/", 1)[-1].split("?")[0]
    notes = []
    cursor = ""
    for _ in range(200):
        ok, msg, res = spider.xhs_apis.get_user_collect_note_info(
            user_id, cursor, xsec_source="pc_user")
        if not ok:
            return 0, "拉取收藏列表失败：%s" % msg
        data = (res or {}).get("data") or {}
        batch = data.get("notes") or []
        notes.extend(batch)
        if not batch or not data.get("has_more") or not data.get("cursor"):
            break
        next_cursor = str(data.get("cursor"))
        if next_cursor == cursor:
            break
        cursor = next_cursor
    now = _xhs_fav_now()
    added = 0
    with get_db() as conn:
        for item in (notes or []):
            n = _xhs_fav_pick(item)
            if not n["note_id"]:
                continue
            row = conn.execute(
                "SELECT note_id FROM xhs_favorites WHERE note_id=?", (n["note_id"],)
            ).fetchone()
            if row:
                conn.execute(
                    "UPDATE xhs_favorites SET liked_count=?, last_sync_at=? WHERE note_id=?",
                    (n["liked_count"], now, n["note_id"]),
                )
                continue
            conn.execute(
                "INSERT INTO xhs_favorites (note_id,title,author,author_id,note_type,cover,url,"
                "liked_count,desc,tags_json,images_json,content_hash,summary_json,summary_at,"
                "board_name,first_seen_at,last_sync_at,detail_status,fail_count) "
                "VALUES (?,?,?,?,?,?,?,?,'','[]','[]','','',NULL,'',?,?,?,0)",
                (n["note_id"], n["title"], n["author"], n["author_id"], n["note_type"],
                 n["cover"], n["url"], n["liked_count"], now, now, "pending"),
            )
            added += 1
        conn.commit()
    _xhs_fav_state_set("last_list_sync_at", now)
    return added, ""


# ── 阶段 2：逐篇补正文（节流）──────────────────────────────────────────────
def _xhs_fav_daily_used(conn, today):
    row = conn.execute(
        "SELECT value FROM xhs_fav_sync_state WHERE key='daily_fetch_date'"
    ).fetchone()
    if not row or row["value"] != today:
        return 0
    row2 = conn.execute(
        "SELECT value FROM xhs_fav_sync_state WHERE key='daily_fetch_count'"
    ).fetchone()
    return int(row2["value"]) if row2 else 0


def _xhs_fav_bump_daily(conn, today, delta):
    used = _xhs_fav_daily_used(conn, today)
    conn.execute(
        "INSERT OR REPLACE INTO xhs_fav_sync_state (key,value,updated_at) VALUES ('daily_fetch_date',?,?)",
        (today, _xhs_fav_now()),
    )
    conn.execute(
        "INSERT OR REPLACE INTO xhs_fav_sync_state (key,value,updated_at) VALUES ('daily_fetch_count',?,?)",
        (str(used + delta), _xhs_fav_now()),
    )
    conn.commit()


def _xhs_fav_soft_fail(msg):
    """空 items/data = 小红书在限流，不是"这篇笔记抓不到"。

    `spider_note` 里 `note_info['data']['items'][0]` 抛 KeyError 时，msg 就是 `'items'`
    （或 `'data'`）。实测同一个 url 同一 xsec_source 不同时刻会一会成功一会空返回，
    所以必须把它和"真·坏笔记"分开：绝不能按笔记级失败计数，否则连续几轮限流会把
    好笔记误判成 gone（静默丢数据）。"""
    return str(msg).strip().strip("'\"").strip() in ("items", "data")


def _xhs_fav_sync_detail(spider, limit):
    today = datetime.datetime.now().strftime("%Y-%m-%d")
    cap = int(_xhs_fav_config().get("daily_cap") or XHSFAV_DAILY_CAP)
    with get_db() as conn:
        rows = conn.execute(
            "SELECT note_id,url FROM xhs_favorites "
            "WHERE detail_status='pending' AND fail_count<? AND url<>'' "
            "ORDER BY first_seen_at DESC LIMIT ?",
            (XHSFAV_MAX_FAIL, limit),
        ).fetchall()
        pending = [(r["note_id"], r["url"]) for r in rows]
        budget = max(cap - _xhs_fav_daily_used(conn, today), 0)
    todo = pending[:budget]
    ok_cnt = 0
    fail_cnt = 0
    soft_cnt = 0
    consec_soft = 0
    stop_reason = ""
    for idx, (note_id, url) in enumerate(todo):
        with XHSFAV_SYNC_LOCK:
            if XHSFAV_SYNC["cancel"]:
                return ok_cnt, fail_cnt, soft_cnt, True, ""
        try:
            ok, msg, note = spider.spider_note(url)
        except Exception as exc:
            ok, msg, note = False, str(exc), None
        if ok and note:
            desc = str(note.get("desc") or "")
            tags = note.get("tags") or []
            images = note.get("image_list") or []
            with get_db() as conn:
                conn.execute(
                    "UPDATE xhs_favorites SET title=?,desc=?,tags_json=?,images_json=?,"
                    "content_hash=?,detail_status='ok',fail_count=0,last_sync_at=? WHERE note_id=?",
                    (str(note.get("title") or "")[:200] or None,
                     desc,
                     json.dumps(tags, ensure_ascii=False)[:1000],
                     json.dumps(images, ensure_ascii=False)[:4000],
                     hashlib.md5(desc.encode("utf-8", "ignore")).hexdigest(),
                     _xhs_fav_now(), note_id),
                )
                conn.commit()
            ok_cnt += 1
            consec_soft = 0
        elif _xhs_fav_soft_fail(msg):
            # 限流：不动 fail_count（保持 pending），下次同步自然会再轮到
            soft_cnt += 1
            consec_soft += 1
            app_log("warn", "xhs_fav.detail_throttled", note_id=note_id, consec=consec_soft)
        else:
            with get_db() as conn:
                conn.execute(
                    "UPDATE xhs_favorites SET fail_count=fail_count+1, last_sync_at=?, "
                    "detail_status=CASE WHEN fail_count+1>=? THEN 'gone' ELSE 'pending' END "
                    "WHERE note_id=?",
                    (_xhs_fav_now(), XHSFAV_MAX_FAIL, note_id),
                )
                conn.commit()
            fail_cnt += 1
            consec_soft = 0
            app_log("warn", "xhs_fav.detail_failed", note_id=note_id, error=str(msg)[:120])
        with get_db() as conn:
            _xhs_fav_bump_daily(conn, today, 1)
        if consec_soft:
            # 被限流就退避（越连续退得越久），别继续猛敲
            delay = XHSFAV_SOFT_BACKOFF[min(consec_soft - 1, len(XHSFAV_SOFT_BACKOFF) - 1)]
            time.sleep(delay)
            if consec_soft >= XHSFAV_SOFT_ABORT:
                stop_reason = "连续 %d 次被限流，本轮提前收手（已成功的都留下了，剩下的稍后再来）" % consec_soft
                break
        elif idx < len(todo) - 1:
            time.sleep(XHSFAV_DETAIL_INTERVAL + random.uniform(0, XHSFAV_DETAIL_JITTER))
    return ok_cnt, fail_cnt, soft_cnt, False, stop_reason


# ── 同步主流程（后台线程）──────────────────────────────────────────────────
def _xhs_fav_sync_worker(mode, limit, mark_done=None):
    """mark_done=(state_key, ran_key)：只有**这一轮真的跑成功**才把「本周期已跑」置位。

    由定时器传入。失败不置位 → 调度器会按退避重试（见 _xhs_fav_scheduler_loop），
    不会因为一次网络抖动/登录过期就白丢一整天。手动同步传 None，不影响定时口径。
    """
    try:
        with XHSFAV_SYNC_LOCK:
            XHSFAV_SYNC.update({"phase": "list", "done": 0, "total": 0,
                                "msg": "正在拉取收藏列表…", "cancel": False,
                                "started_at": time.time(), "finished_at": 0})
        spider, err = _xhs_fav_spider()
        if err:
            raise RuntimeError(err)

        if mode in ("list", "all"):
            added, err = _xhs_fav_sync_list(spider)
            if err:
                raise RuntimeError(err)
            with XHSFAV_SYNC_LOCK:
                XHSFAV_SYNC["msg"] = "列表完成，新增 %d 条" % added

        ok_cnt = fail_cnt = soft_cnt = 0
        stop_reason = ""
        if mode in ("detail", "all") and _xhs_fav_config().get("fetch_detail", True):
            with XHSFAV_SYNC_LOCK:
                XHSFAV_SYNC.update({"phase": "detail", "msg": "正在逐篇补正文…"})
            ok_cnt, fail_cnt, soft_cnt, cancelled, stop_reason = _xhs_fav_sync_detail(spider, limit)
            if cancelled:
                with XHSFAV_SYNC_LOCK:
                    XHSFAV_SYNC.update({"running": False, "phase": "cancelled",
                                        "msg": "已中断（本轮已补 %d 篇）" % ok_cnt,
                                        "finished_at": time.time()})
                return

        if mode == "all" and _xhs_fav_config().get("auto_summarize", True):
            with XHSFAV_SYNC_LOCK:
                XHSFAV_SYNC.update({"phase": "summarize", "msg": "正在生成摘要…"})
            try:
                done = _xhs_fav_summarize_missing(XHSFAV_SUMMARY_BATCH * 8)
                with XHSFAV_SYNC_LOCK:
                    XHSFAV_SYNC["msg"] = "摘要完成 %d 篇" % done
            except Exception as exc:
                app_log("warn", "xhs_fav.auto_summary_failed", error=str(exc)[:150])

        _xhs_fav_state_set("last_full_sync_at", _xhs_fav_now())
        _xhs_fav_state_set("last_error", "")   # 成功了就把上次的报错条清掉，别一直挂着吓人
        if mark_done:
            _xhs_fav_state_set(mark_done[0], mark_done[1])   # 成功才销账，失败留给调度器重试
        done_msg = "完成：补正文 %d 篇，失败 %d 篇" % (ok_cnt, fail_cnt)
        if soft_cnt:
            done_msg += "，限流跳过 %d 篇（未计入失败，下次会重试）" % soft_cnt
        if stop_reason:
            done_msg += "；" + stop_reason
        with XHSFAV_SYNC_LOCK:
            XHSFAV_SYNC.update({"running": False, "phase": "done",
                                "msg": done_msg, "finished_at": time.time()})
        app_log("info", "xhs_fav.sync_done", mode=mode, detail_ok=ok_cnt,
                detail_fail=fail_cnt, detail_throttled=soft_cnt)
        # 同步完接一轮「收藏 → GitHub 下载」。默认关闭（配置 xhs_fav_gh_config.auto_after_sync），
        # 且整体包在 try 里：这条链路再怎么样也不能把收藏同步带崩。
        try:
            _xhsgh_maybe_auto()
        except Exception as _gh_exc:
            app_log("warn", "xhs_fav.gh_auto_hook_failed", error=str(_gh_exc)[:150])
    except Exception as exc:
        traceback.print_exc()
        with XHSFAV_SYNC_LOCK:
            XHSFAV_SYNC.update({"running": False, "phase": "failed",
                                "msg": str(exc)[:300], "finished_at": time.time()})
        _xhs_fav_state_set("last_error", str(exc)[:300])
        app_log("error", "xhs_fav.sync_failed", error=str(exc)[:200])
        # 登录失效 → 立刻把二维码推到飞书（幂等；watchdog 也会兜一道）。
        if _xhs_fav_login_expired_msg(exc):
            _xhs_fav_alert_login(str(exc))


# ── 摘要 / 汇总 ───────────────────────────────────────────────────────────
def _xhs_fav_summary_prompt(rows):
    lines = []
    for i, r in enumerate(rows, 1):
        lines.append("[%d] 标题：%s\n类型：%s\n正文：%s" % (
            i, r["title"], r["note_type"], (r["desc"] or "")[:XHSFAV_DESC_LIMIT]))
    body = "\n\n".join(lines)
    return (
        "你是内容分析师。下面是我收藏的 %d 条小红书笔记。\n"
        "对每一条输出：一句中文摘要（说清它讲什么、对谁有用）、3~5 个中文标签、"
        "内容归类（美食/穿搭/理财/职场/旅行/健身/家居/数码/情感/学习/其他）、"
        "收藏意图（实用干货/灵感参考/情绪共鸣/信息获取/种草）。\n"
        "只输出 JSON：{\"items\":[{\"idx\":1,\"summary\":\"...\",\"tags\":[\"...\"],"
        "\"category\":\"...\",\"intent\":\"...\"}]}\n"
        "禁止输出政治敏感内容；正文缺失就按标题判断并在摘要开头写「（仅标题）」。\n\n%s"
        % (len(rows), body)
    )


def _xhs_fav_summarize_missing(limit):
    """给还没有摘要、且正文已抓到的笔记补单篇摘要。返回成功篇数。"""
    with get_db() as conn:
        rows = [dict(r) for r in conn.execute(
            "SELECT note_id,title,note_type,desc FROM xhs_favorites "
            "WHERE detail_status='ok' AND (summary_json IS NULL OR summary_json='') "
            "AND COALESCE(desc,'')<>'' ORDER BY first_seen_at DESC LIMIT ?", (limit,)
        ).fetchall()]
    done = 0
    for i in range(0, len(rows), XHSFAV_SUMMARY_BATCH):
        batch = rows[i:i + XHSFAV_SUMMARY_BATCH]
        safe = []
        skipped = []
        for r in batch:
            if _xhs_fav_risky((r["title"] or "") + "\n" + (r["desc"] or "")):
                skipped.append(r)
            else:
                safe.append(r)
        for r in skipped:
            with get_db() as conn:
                conn.execute(
                    "UPDATE xhs_favorites SET summary_json=?, summary_at=? WHERE note_id=?",
                    (json.dumps({"skipped": "risk"}, ensure_ascii=False), _xhs_fav_now(), r["note_id"]),
                )
                conn.commit()
        if not safe:
            continue
        try:
            raw = call_glm_chat(
                [{"role": "user", "content": _xhs_fav_summary_prompt(safe)}],
                temperature=0.3, max_tokens=2000, response_format={"type": "json_object"},
            )
            text = str(raw or "").strip()
            data = json.loads(text[text.index("{"):text.rindex("}") + 1])
        except Exception as exc:
            app_log("warn", "xhs_fav.summary_llm_failed", error=str(exc)[:150])
            continue
        items = {int(x.get("idx", 0)): x for x in (data.get("items") or [])}
        now = _xhs_fav_now()
        with get_db() as conn:
            for pos, r in enumerate(safe, 1):
                item = items.get(pos)
                if not item:
                    continue
                payload = {
                    "summary": str(item.get("summary") or "")[:300],
                    "tags": [str(t)[:20] for t in (item.get("tags") or [])][:5],
                    "category": str(item.get("category") or "其他")[:20],
                    "intent": str(item.get("intent") or "")[:20],
                }
                conn.execute(
                    "UPDATE xhs_favorites SET summary_json=?, summary_at=? WHERE note_id=?",
                    (json.dumps(payload, ensure_ascii=False), now, r["note_id"]),
                )
                done += 1
            conn.commit()
    return done


def _xhs_fav_digest_prompt(rows, scope_label):
    lines = []
    for r in rows:
        s = {}
        try:
            s = json.loads(r["summary_json"] or "{}")
        except Exception:
            s = {}
        tags = "、".join(s.get("tags") or [])[:60]
        lines.append("- %s｜%s｜%s｜%s" % (
            r["note_id"], (r["title"] or "")[:40],
            (s.get("summary") or r["title"] or "")[:80], tags))
    return (
        "下面是我%s收藏的 %d 条小红书笔记（note_id｜标题｜摘要｜标签）。\n"
        "请输出 JSON：\n"
        "{\"themes\":[{\"name\":\"主题名\",\"count\":N,\"note_ids\":[\"...\"],\"insight\":\"一句话说明我在关心什么\"}],\n"
        " \"highlights\":[{\"note_id\":\"...\",\"why\":\"为什么值得回看\"}],\n"
        " \"takeaways\":[\"3~6 条我能拿走的结论或行动\"],\n"
        " \"suggested_topics\":[\"3~5 个可写成内容的选题方向\"],\n"
        " \"suggested_todos\":[{\"title\":\"具体可执行的待办标题（动词开头，不超过 30 字）\","
        "\"why\":\"为什么值得做\",\"note_ids\":[\"...\"],\"priority\":\"high|mid|low\"}],\n"
        " \"distribution\":{\"美食\":N,\"理财\":N}}\n"
        "要求：suggested_todos 必须是**真的能去做的具体动作**（如「照着收藏的 3 篇教程搭一个个人首页」），"
        "不要空泛建议；最多 5 条。禁止政治敏感内容。\n\n%s"
        % (scope_label, len(rows), "\n".join(lines))
    )


def _xhs_fav_week_key(dt=None):
    d = dt or datetime.datetime.now()
    return "%d-W%02d" % d.isocalendar()[:2]


def _xhs_fav_digest_rows(scope_key):
    with get_db() as conn:
        if scope_key == "all":
            rows = [dict(r) for r in conn.execute(
                "SELECT note_id,title,note_type,summary_json,first_seen_at FROM xhs_favorites "
                "WHERE COALESCE(summary_json,'')<>'' ORDER BY first_seen_at DESC LIMIT ?",
                (XHSFAV_DIGEST_MAX_NOTES,)).fetchall()]
        else:
            if re.match(r"^\d{4}-W\d{2}$", scope_key):
                year, week = scope_key.split("-W")
                # 必须用 ISO 周（%G-%V-%u），不能用 %W：%W 是「周一为第一天」的周序号，
                # 与 _xhs_fav_week_key() 的 isocalendar() 在年初/年末会对不上，
                # 结果就是「本周」筛选出来的笔记范围错位。
                start = datetime.datetime.strptime("%s-W%s-1" % (year, week), "%G-W%V-%u")
            else:
                start = datetime.datetime.strptime(scope_key + "-01", "%Y-%m-%d")
            since = start.strftime("%Y-%m-%d %H:%M:%S")
            rows = [dict(r) for r in conn.execute(
                "SELECT note_id,title,note_type,summary_json,first_seen_at FROM xhs_favorites "
                "WHERE COALESCE(summary_json,'')<>'' AND first_seen_at>=? "
                "ORDER BY first_seen_at DESC LIMIT ?",
                (since, XHSFAV_DIGEST_MAX_NOTES)).fetchall()]
    return rows


def _xhs_fav_build_digest(scope_key):
    rows = _xhs_fav_digest_rows(scope_key)
    if not rows:
        raise ValueError("这个周期还没有已生成摘要的收藏，先在「收藏列表」跑一次摘要")
    label = "本周" if scope_key == _xhs_fav_week_key() else ("全部" if scope_key == "all" else scope_key)
    prompt = _xhs_fav_digest_prompt(rows, label)
    data = None
    last_err = ""
    # 上游偶发空返回/思考 token 吃掉预算（仓库已知问题），失败自动重试一次，
    # 别让用户手动点第二下；max_tokens 给足，40 篇的 JSON 输出 2400 根本不够。
    for attempt in range(2):
        try:
            raw = call_glm_chat(
                [{"role": "user", "content": prompt}],
                temperature=0.4, max_tokens=4000, response_format={"type": "json_object"},
            )
            text = str(raw or "").strip()
            data = json.loads(text[text.index("{"):text.rindex("}") + 1])
            if isinstance(data, dict) and (data.get("themes") or data.get("takeaways")):
                break
            data = None
            last_err = "返回内容缺少 themes/takeaways"
        except Exception as exc:
            data = None
            last_err = str(exc)[:200]
        app_log("warn", "xhs_fav.digest_attempt_failed", attempt=attempt + 1, error=last_err)
    if not isinstance(data, dict):
        raise RuntimeError("汇总生成失败：%s" % (last_err or "未知错误"))
    # LLM 单独输出的 distribution 经常不完整（实测只给了 2 个类目，还出现过
    # name 为 null 的主题），前端的分布条就废了。类目少于 3 个时改用 themes 重建。
    themes = [t for t in (data.get("themes") or [])
              if str(t.get("name") or "").strip() and str(t.get("name")).strip().lower() != "none"]
    data["themes"] = themes
    dist = data.get("distribution")
    dist = {k: v for k, v in dist.items()
            if isinstance(dist, dict) and k and isinstance(v, int) and v > 0} if isinstance(dist, dict) else {}
    if len(dist) < 3 and themes:
        dist = {}
        for t in themes:
            dist[str(t["name"])] = int(t.get("count") or 0)
    data["distribution"] = dict(sorted(dist.items(), key=lambda kv: -kv[1]))
    # highlights 回填标题：前端不能光秃秃显示一串 note_id
    id2title = {r["note_id"]: (r["title"] or "") for r in rows}
    for h in (data.get("highlights") or []):
        h["title"] = id2title.get(h.get("note_id"), "")
    data["scope_key"] = scope_key
    data["source_count"] = len(rows)
    with get_db() as conn:
        conn.execute(
            "INSERT OR REPLACE INTO xhs_fav_summaries "
            "(scope,scope_key,result_json,model,source_count,generated_at) "
            "VALUES ('digest',?,?,?,?,?)",
            (scope_key, json.dumps(data, ensure_ascii=False), "", len(rows), _xhs_fav_now()),
        )
        conn.commit()
    return data


# ── 单篇提炼：主要内容 / 对我的帮助 / 可执行待办 ──────────────────────────────
XHSFAV_INSIGHT_DESC_LIMIT = 3000


def _xhs_fav_ensure_detail(spider, note_id):
    """单篇提炼前，如果正文还没抓到就先补抓一次（顺手，省得用户先去点同步）。"""
    with get_db() as conn:
        row = conn.execute(
            "SELECT note_id,url,detail_status,title,desc,tags_json,note_type "
            "FROM xhs_favorites WHERE note_id=?", (note_id,)).fetchone()
    if not row:
        return None, "笔记不存在"
    row = dict(row)
    if (row.get("detail_status") == "ok" and (row.get("desc") or "").strip()):
        return row, ""
    url = row.get("url") or ""
    if not url:
        return row, ""      # 没有链接就只能靠标题提炼，不报错
    try:
        ok, msg, note = spider.spider_note(url)
    except Exception as exc:
        return row, "补抓正文失败：%s" % str(exc)[:120]
    if not ok or not note:
        return row, "补抓正文失败：%s" % str(msg)[:120]
    desc = str(note.get("desc") or "")
    tags = note.get("tags") or []
    today = datetime.datetime.now().strftime("%Y-%m-%d")
    with get_db() as conn:
        conn.execute(
            "UPDATE xhs_favorites SET title=COALESCE(NULLIF(?,''),title), desc=?, tags_json=?, "
            "content_hash=?, detail_status='ok', fail_count=0, last_sync_at=? WHERE note_id=?",
            (str(note.get("title") or "")[:200], desc,
             json.dumps(tags, ensure_ascii=False)[:1000],
             hashlib.md5(desc.encode("utf-8", "ignore")).hexdigest(),
             _xhs_fav_now(), note_id))
        _xhs_fav_bump_daily(conn, today, 1)
    row["desc"] = desc
    row["detail_status"] = "ok"
    return row, ""


def _xhs_fav_insight_prompt(row, has_desc):
    tags = ""
    try:
        tags = "、".join(json.loads(row.get("tags_json") or "[]")[:8])
    except Exception:
        pass
    desc = (row.get("desc") or "").strip()[:XHSFAV_INSIGHT_DESC_LIMIT]
    body = desc if has_desc else "（正文抓取失败，只能看到标题）"
    return (
        "下面是我在小红书收藏的一篇笔记，请帮我把它变成「能用的东西」。\n\n"
        "标题：%s\n类型：%s\n标签：%s\n正文：\n%s\n\n"
        "输出 JSON（不要输出别的）：\n"
        "{\"gist\":\"3~5 句，说清这篇到底讲了什么：核心结论/方法/步骤/关键数据。"
        "不要复述标题，不要『本文介绍了』这种废话\",\n"
        " \"value\":\"1~3 句，说清对『我』有什么具体帮助（能解决什么问题、能省什么时间/钱、"
        "能学到一个什么技能）。如果这篇其实没什么用，就直接说『帮助有限』并说明原因\",\n"
        " \"todos\":[{\"title\":\"动词开头的具体动作，不超过 30 字，我自己一个人就能做完\","
        "\"why\":\"为什么值得做\",\"priority\":\"high|mid|low\"}],\n"
        " \"tags\":[\"3~5 个中文标签\"]}\n"
        "要求：todos 只放**真的值得我动手做的事**，没有就返回空数组 []，不要凑数；最多 3 条。"
        "禁止政治敏感内容。\n\n原始内容来自小红书，可能有营销或夸大成分，提炼时要保持克制。"
        % (row.get("title") or "无标题", row.get("note_type") or "图文", tags, body)
    )


def _xhs_fav_note_insight(note_id, force=False):
    with get_db() as conn:
        row = conn.execute("SELECT * FROM xhs_favorites WHERE note_id=?", (note_id,)).fetchone()
    if not row:
        raise ValueError("笔记不存在")
    row = dict(row)
    if not force and (row.get("insight_json") or "").strip():
        try:
            cached = json.loads(row["insight_json"])
            if isinstance(cached, dict) and cached.get("gist"):
                cached["cached"] = True
                return cached
        except Exception:
            pass

    spider, err = _xhs_fav_spider()
    if err:
        raise RuntimeError(err)
    row, derr = _xhs_fav_ensure_detail(spider, note_id)
    if row is None:
        raise ValueError(derr)
    has_desc = bool((row.get("desc") or "").strip())
    blob = (row.get("title") or "") + "\n" + (row.get("desc") or "")
    if _xhs_fav_risky(blob):
        data = {"skipped": "risk", "gist": "", "value": "", "todos": []}
        with get_db() as conn:
            conn.execute("UPDATE xhs_favorites SET insight_json=?, insight_at=? WHERE note_id=?",
                         (json.dumps(data, ensure_ascii=False), _xhs_fav_now(), note_id))
            conn.commit()
        return data

    prompt = _xhs_fav_insight_prompt(row, has_desc)
    data, last_err = None, ""
    for attempt in range(2):
        try:
            raw = call_glm_chat(
                [{"role": "user", "content": prompt}],
                temperature=0.3, max_tokens=2000, response_format={"type": "json_object"},
            )
            text = str(raw or "").strip()
            parsed = json.loads(text[text.index("{"):text.rindex("}") + 1])
            if isinstance(parsed, dict) and (parsed.get("gist") or parsed.get("value")):
                data = parsed
                break
            last_err = "返回缺少 gist/value"
        except Exception as exc:
            last_err = str(exc)[:200]
        app_log("warn", "xhs_fav.insight_attempt_failed",
                note_id=note_id, attempt=attempt + 1, error=last_err)
    if not isinstance(data, dict):
        raise RuntimeError("提炼失败：%s" % (last_err or "未知错误"))

    data.setdefault("tags", [])
    todos = []
    for t in (data.get("todos") or [])[:3]:
        title = str((t or {}).get("title") or "").strip()[:60]
        if not title:
            continue
        todos.append({
            "title": title,
            "why": str((t or {}).get("why") or "").strip()[:200],
            "priority": str((t or {}).get("priority") or "mid"),
        })
    data["todos"] = todos
    data["has_desc"] = has_desc
    data["detail_warning"] = derr
    with get_db() as conn:
        conn.execute("UPDATE xhs_favorites SET insight_json=?, insight_at=? WHERE note_id=?",
                     (json.dumps(data, ensure_ascii=False), _xhs_fav_now(), note_id))
        conn.commit()
    return data


@app.route("/api/xhs/fav/note-insight", methods=["POST"])
def xhs_fav_note_insight():
    data = request.get_json(force=True, silent=True) or {}
    note_id = str(data.get("note_id") or "").strip()
    if not note_id:
        return jsonify({"ok": False, "msg": "缺少 note_id"}), 400
    try:
        result = _xhs_fav_note_insight(note_id, force=bool(data.get("force")))
    except Exception as exc:
        return jsonify({"ok": False, "msg": str(exc)[:300]}), 400
    return jsonify({"ok": True, "insight": result})


# ── 待办打通 ──────────────────────────────────────────────────────────────
def _xhs_fav_post_todo(title, note, priority="mid"):
    """POST 到待办应用 :58004。走 urllib + 空 ProxyHandler（本机请求不能被代理劫持）。"""
    payload = json.dumps({
        "title": title[:200], "note": (note or "")[:500],
        "grp": XHSFAV_TODO_GRP, "priority": priority if priority in ("high", "mid", "low") else "mid",
        "due": "",
    }, ensure_ascii=False).encode("utf-8")
    req = urllib.request.Request(
        XHSFAV_TODO_API, data=payload,
        headers={"Content-Type": "application/json"}, method="POST")
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    with opener.open(req, timeout=10) as resp:
        return json.loads(resp.read().decode("utf-8", "ignore"))


# ── 路由 ──────────────────────────────────────────────────────────────────
@app.route("/api/xhs/fav/status", methods=["GET"])
def xhs_fav_status():
    cookie_ok = False
    nickname = ""
    cookie_msg = "未检查"
    try:
        cookie = _read_xhs_cookie()
        if not cookie:
            cookie_msg = "未配置 Cookie，请先扫码登录"
        else:
            spider, err = _xhs_fav_spider()
            if err:
                cookie_msg = err
            else:
                ok, msg, res = spider.xhs_apis.get_user_me()
                data = (res or {}).get("data") or {}
                nickname = data.get("nickname") or (data.get("user_info") or {}).get("nickname") or ""
                cookie_ok = bool(ok)
                cookie_msg = ("已登录：%s" % nickname) if ok else ("Cookie 已失效：%s" % msg)
    except Exception as exc:
        cookie_msg = "状态检查异常：%s" % str(exc)[:150]

    with get_db() as conn:
        total = conn.execute("SELECT COUNT(*) c FROM xhs_favorites").fetchone()["c"]
        with_desc = conn.execute(
            "SELECT COUNT(*) c FROM xhs_favorites WHERE detail_status='ok'").fetchone()["c"]
        pending = conn.execute(
            "SELECT COUNT(*) c FROM xhs_favorites WHERE detail_status='pending'").fetchone()["c"]
        summarized = conn.execute(
            "SELECT COUNT(*) c FROM xhs_favorites WHERE COALESCE(summary_json,'')<>''").fetchone()["c"]
    with XHSFAV_SYNC_LOCK:
        sync = dict(XHSFAV_SYNC)
    with XHSFAV_RECOVERY_LOCK:
        recovery = dict(XHSFAV_RECOVERY)
    # today_used 必须按"今天"算：直接读 daily_fetch_count 会显示昨天的残留（跨天后
    # 明明额度已重置却还显示 300/300，让人以为今天不能再抓）。
    _today = datetime.datetime.now().strftime("%Y-%m-%d")
    with get_db() as conn:
        today_used = _xhs_fav_daily_used(conn, _today)
    return jsonify({
        "ok": True,
        "cookie_ok": cookie_ok, "nickname": nickname, "cookie_msg": cookie_msg,
        "total": total, "with_desc": with_desc, "pending": pending, "summarized": summarized,
        "last_sync_at": _xhs_fav_state_get("last_full_sync_at", ""),
        "last_error": _xhs_fav_state_get("last_error", ""),
        "today_used": today_used,
        "config": _xhs_fav_config(),
        "sync": sync,
        "recovery": recovery,
    })


@app.route("/api/xhs/fav/sync/start", methods=["POST"])
def xhs_fav_sync_start():
    data = request.get_json(force=True, silent=True) or {}
    mode = str(data.get("mode") or "all").strip()
    if mode not in ("list", "detail", "all"):
        return jsonify({"ok": False, "msg": "mode 只支持 list/detail/all"}), 400
    limit = min(max(int(data.get("limit") or XHSFAV_SYNC_LIMIT), 1), 300)
    with XHSFAV_SYNC_LOCK:
        if XHSFAV_SYNC["running"]:
            return jsonify({"ok": False, "msg": "已有同步任务在跑，请先等待或中断"}), 400
        XHSFAV_SYNC.update({"running": True, "phase": "list", "done": 0, "total": 0,
                            "msg": "已启动", "cancel": False,
                            "started_at": time.time(), "finished_at": 0})
    threading.Thread(target=_xhs_fav_sync_worker, args=(mode, limit), daemon=True).start()
    app_log("info", "xhs_fav.sync_started", mode=mode, limit=limit)
    return jsonify({"ok": True, "msg": "已启动"})


@app.route("/api/xhs/fav/sync/status", methods=["GET"])
def xhs_fav_sync_status():
    with XHSFAV_SYNC_LOCK:
        return jsonify({"ok": True, **dict(XHSFAV_SYNC)})


@app.route("/api/xhs/fav/sync/cancel", methods=["POST"])
def xhs_fav_sync_cancel():
    with XHSFAV_SYNC_LOCK:
        if not XHSFAV_SYNC["running"]:
            return jsonify({"ok": False, "msg": "当前没有在跑的任务"}), 400
        XHSFAV_SYNC["cancel"] = True
    return jsonify({"ok": True, "msg": "已请求中断"})


@app.route("/api/xhs/fav/login/recover", methods=["POST"])
def xhs_fav_login_recover():
    """手动发起「登录恢复」：生成二维码 → 推飞书 → 远端扫码 → 自动续跑。

    正常由看门狗/同步失败自动触发；这里给一个手动入口，也用来端到端自测
    （body 传 ``{"force": true}`` 可绕过幂等闸门，重复验证流程）。
    """
    data = request.get_json(force=True, silent=True) or {}
    reason = str(data.get("reason") or "手动触发：小红书登录恢复").strip()
    force = bool(data.get("force"))
    started = _xhs_fav_alert_login(reason, force=force)
    if not started:
        with XHSFAV_RECOVERY_LOCK:
            rec = dict(XHSFAV_RECOVERY)
        return jsonify({"ok": False, "msg": "已有恢复会话在跑（state=%s）" % rec.get("state")}), 400
    return jsonify({"ok": True, "msg": "已启动登录恢复流程，二维码将推到飞书"})


@app.route("/api/xhs/fav/login/recovery", methods=["GET"])
def xhs_fav_login_recovery_status():
    with XHSFAV_RECOVERY_LOCK:
        rec = dict(XHSFAV_RECOVERY)
    snap = _xhs_login_snapshot()
    return jsonify({"ok": True, "recovery": rec,
                    "login_state": snap.get("state"), "login_msg": snap.get("msg")})


@app.route("/api/xhs/fav/login/recovery/cancel", methods=["POST"])
def xhs_fav_login_recovery_cancel():
    """叫停恢复流程（不再往飞书推二维码）。用户自己修好了、或嫌吵时用。"""
    was = _xhs_fav_cancel_login_recovery()
    return jsonify({"ok": True, "msg": "已叫停" if was else "当前没有恢复流程在跑"})


@app.route("/api/xhs/fav/list", methods=["GET"])
def xhs_fav_list():
    page = max(int(request.args.get("page") or 1), 1)
    size = min(max(int(request.args.get("size") or 24), 1), 100)
    q = (request.args.get("q") or "").strip()
    flt = (request.args.get("filter") or "all").strip()
    sort = (request.args.get("sort") or "new").strip()
    where, args = [], []
    if q:
        where.append("(title LIKE ? OR COALESCE(desc,'') LIKE ? OR author LIKE ?)")
        args += ["%%%s%%" % q, "%%%s%%" % q, "%%%s%%" % q]
    if flt == "with_desc":
        where.append("detail_status='ok'")
    elif flt == "no_desc":
        where.append("detail_status='pending'")
    elif flt == "note":
        where.append("note_type='图文'")
    elif flt == "video":
        where.append("note_type='视频'")
    elif flt == "summarized":
        where.append("COALESCE(summary_json,'')<>''")
    # 注意：xhs_favorites 没有 id 列（主键就是 note_id），ORDER BY 里不能写 id。
    order = {"new": "first_seen_at DESC, note_id DESC",
             "liked": "CAST(liked_count AS INTEGER) DESC, first_seen_at DESC"}.get(
        sort, "first_seen_at DESC, note_id DESC")
    sql_where = (" WHERE " + " AND ".join(where)) if where else ""
    with get_db() as conn:
        total = conn.execute("SELECT COUNT(*) c FROM xhs_favorites" + sql_where, args).fetchone()["c"]
        rows = [dict(r) for r in conn.execute(
            "SELECT note_id,title,author,note_type,cover,url,liked_count,detail_status,"
            "summary_json,first_seen_at,"
            # 只有真提炼出内容（gist 非空）才算「已提炼」；风控跳过的空壳不算，
            # 否则卡片会误显示「已提炼」徽标。json_valid + CASE 保证坏 JSON 不会炸查询。
            "CASE WHEN json_valid(insight_json) "
            "THEN (CASE WHEN COALESCE(json_extract(insight_json,'$.gist'),'')<>'' THEN 1 ELSE 0 END) "
            "ELSE 0 END AS has_insight "
            "FROM xhs_favorites" + sql_where +
            " ORDER BY " + order + " LIMIT ? OFFSET ?", args + [size, (page - 1) * size]).fetchall()]
    for r in rows:
        try:
            r["summary"] = json.loads(r.pop("summary_json") or "{}")
        except Exception:
            r["summary"] = {}
        r["has_insight"] = bool(r.get("has_insight"))
        r["liked_num"] = _xhs_fav_num(r["liked_count"])
    return jsonify({"ok": True, "total": total, "page": page, "size": size, "items": rows})


@app.route("/api/xhs/fav/summarize", methods=["POST"])
def xhs_fav_summarize():
    data = request.get_json(force=True, silent=True) or {}
    limit = min(max(int(data.get("limit") or XHSFAV_SUMMARY_BATCH * 4), 1), 200)
    try:
        done = _xhs_fav_summarize_missing(limit)
    except Exception as exc:
        return jsonify({"ok": False, "msg": "摘要失败：%s" % str(exc)[:200]}), 500
    return jsonify({"ok": True, "done": done, "msg": "已生成 %d 篇摘要" % done})


@app.route("/api/xhs/fav/digest", methods=["GET"])
def xhs_fav_digest_get():
    scope_key = (request.args.get("scope_key") or _xhs_fav_week_key()).strip()
    with get_db() as conn:
        row = conn.execute(
            "SELECT result_json, generated_at, source_count FROM xhs_fav_summaries "
            "WHERE scope='digest' AND scope_key=?", (scope_key,)).fetchone()
    if not row:
        return jsonify({"ok": True, "exists": False, "result": None})
    try:
        result = json.loads(row["result_json"])
    except Exception:
        return jsonify({"ok": True, "exists": False, "result": None})
    return jsonify({"ok": True, "exists": True, "result": result,
                    "generated_at": row["generated_at"], "source_count": row["source_count"]})


@app.route("/api/xhs/fav/digest", methods=["POST"])
def xhs_fav_digest_build():
    data = request.get_json(force=True, silent=True) or {}
    scope_key = str(data.get("scope_key") or _xhs_fav_week_key()).strip()
    try:
        result = _xhs_fav_build_digest(scope_key)
    except Exception as exc:
        return jsonify({"ok": False, "msg": str(exc)[:300]}), 400
    return jsonify({"ok": True, "result": result})


@app.route("/api/xhs/fav/push-todos", methods=["POST"])
def xhs_fav_push_todos():
    """把汇总里的建议事项推到待办应用（:58004）。按标题去重，重复推送不会重复建。"""
    data = request.get_json(force=True, silent=True) or {}
    items = data.get("items") or []
    if not items:
        return jsonify({"ok": False, "msg": "没有要推送的事项"}), 400
    created, skipped, failed = [], [], []
    with get_db() as conn:
        pushed = {r["title"] for r in conn.execute("SELECT title FROM xhs_fav_todos").fetchall()}
    for it in items:
        title = str(it.get("title") or "").strip()
        if not title:
            continue
        if title in pushed:
            skipped.append(title)
            continue
        note = str(it.get("why") or "")
        note_ids = it.get("note_ids") or []
        if note_ids:
            note = (note + "\n来源收藏：" + " ".join(
                "https://www.xiaohongshu.com/explore/%s" % n for n in note_ids[:3])).strip()
        try:
            res = _xhs_fav_post_todo(title, note, str(it.get("priority") or "mid"))
            if not res.get("ok"):
                failed.append({"title": title, "msg": res.get("msg", "未知错误")})
                continue
        except urllib.error.URLError as exc:
            failed.append({"title": title, "msg": "待办应用未启动或无法访问（%s）" % str(exc)[:80]})
            continue
        except Exception as exc:
            failed.append({"title": title, "msg": str(exc)[:120]})
            continue
        with get_db() as conn:
            conn.execute(
                "INSERT OR IGNORE INTO xhs_fav_todos (todo_id,title,note_ids,created_at) VALUES (?,?,?,?)",
                (res.get("id") or 0, title, json.dumps(note_ids, ensure_ascii=False), _xhs_fav_now()))
            conn.commit()
        pushed.add(title)
        created.append({"title": title, "todo_id": res.get("id")})
    app_log("info", "xhs_fav.push_todos", created=len(created), skipped=len(skipped), failed=len(failed))
    return jsonify({"ok": True, "created": created, "skipped": skipped, "failed": failed,
                    "msg": "已推送 %d 条，跳过 %d 条，失败 %d 条" % (len(created), len(skipped), len(failed))})


@app.route("/api/xhs/fav/cookie", methods=["POST"])
def xhs_fav_set_cookie():
    """手动粘贴 Cookie。

    扫码登录的二维码只有约 4 分钟有效期，且要 App 当场扫；实际用起来很容易错过。
    这里提供一条更稳的路：用户在浏览器里登录小红书后把整串 Cookie 粘过来，
    一次保存长期有效（写回 Spider_XHS/.env，与扫码登录共用同一份文件）。
    """
    data = request.get_json(force=True, silent=True) or {}
    cookie = re.sub(r"\s+", " ", str(data.get("cookie") or "")).strip()
    if not cookie:
        return jsonify({"ok": False, "msg": "Cookie 不能为空"}), 400
    try:
        _write_xhs_cookie(cookie)
    except Exception as exc:
        return jsonify({"ok": False, "msg": "保存失败：%s" % str(exc)[:150]}), 500
    spider, err = _xhs_fav_spider()
    if err:
        _xhs_fav_state_set("last_error", err)
        return jsonify({"ok": True, "valid": False, "msg": "已保存，但校验失败：%s" % err})
    try:
        check_ok, check_msg, res = spider.xhs_apis.get_user_me()
    except Exception as exc:
        return jsonify({"ok": True, "valid": False, "msg": "已保存，但校验异常：%s" % str(exc)[:150]})
    data_res = (res or {}).get("data") or {}
    nickname = data_res.get("nickname") or (data_res.get("user_info") or {}).get("nickname") or ""
    if check_ok:
        _xhs_fav_state_set("last_error", "")
        app_log("info", "xhs_fav.cookie_set", nickname=nickname)
        return jsonify({"ok": True, "valid": True, "nickname": nickname,
                        "msg": "Cookie 有效，已登录：%s" % (nickname or "（未知昵称）")})
    return jsonify({"ok": True, "valid": False, "msg": "已保存，但校验未通过：%s" % check_msg})


@app.route("/api/xhs/fav/config", methods=["GET", "POST"])
def xhs_fav_config_api():
    if request.method == "GET":
        return jsonify({"ok": True, "config": _xhs_fav_config()})
    data = request.get_json(force=True, silent=True) or {}
    cfg = _xhs_fav_save_config(data)
    return jsonify({"ok": True, "config": cfg, "msg": "已保存"})


# ── 定时同步（后台守护线程，失败不影响主服务）────────────────────────────────
def _xhs_fav_scheduler_loop():
    """到点就跑，但用「该跑时刻已过 + 本轮还没跑过」判定，而不是精确匹配小时:分钟。

    为什么不能用精确匹配：这是跑在个人电脑上的守护线程，机器会睡眠/休眠/重启，
    进程被冻结时正好跨过那一分钟，这次调度就**永远错过**了（实测 02:05 的触发
    因为电脑睡到 05:21 而整天没跑）。改成"补救式"判定后，只要醒来时已经过了
    今天的计划时刻且今天还没跑过，就会补跑 —— 睡眠/关机都不再丢一整天。
    """
    while True:
        try:
            cfg = _xhs_fav_config()
            now = datetime.datetime.now()
            # 心跳：调度线程到底活没活，看这个键有没有在走（排查时最省事）
            _xhs_fav_state_set("scheduler_heartbeat", now.strftime("%Y-%m-%d %H:%M:%S"))
            if cfg.get("enabled"):
                freq = "weekly" if str(cfg.get("freq")) == "weekly" else "daily"
                hh, mm = int(cfg["hour"]), int(cfg["minute"])
                if freq == "daily":
                    sched = now.replace(hour=hh, minute=mm, second=0, microsecond=0)
                    ran_key = now.strftime("%Y-%m-%d")
                    state_key = "last_daily_run"
                else:
                    # 本周（含今天）最近一次计划时刻：今天没到就回退到上周同一天
                    back = (now.weekday() - int(cfg["weekday"])) % 7
                    sched = (now.replace(hour=hh, minute=mm, second=0, microsecond=0)
                             - datetime.timedelta(days=back))
                    if sched > now:
                        sched -= datetime.timedelta(days=7)
                    ran_key = _xhs_fav_week_key() + "|%s" % cfg["weekday"]
                    state_key = "last_weekly_run"
                due = (now >= sched and _xhs_fav_state_get(state_key, "") != ran_key)
                if due:
                    # 失败重试：成功才销账（worker 里置位），失败按冷却重试到上限。
                    # 否则一次网络抖动/登录过期就把这一整天吞了。
                    att_key = "auto_attempts_" + ran_key
                    att_at_key = "auto_last_attempt_at_" + ran_key
                    try:
                        attempts = int(_xhs_fav_state_get(att_key, "0") or "0")
                    except Exception:
                        attempts = 0
                    try:
                        last_at = float(_xhs_fav_state_get(att_at_key, "0") or "0")
                    except Exception:
                        last_at = 0.0
                    cooled = (attempts == 0) or (time.time() - last_at >= XHSFAV_AUTO_RETRY_COOLDOWN)
                    if attempts >= XHSFAV_AUTO_MAX_ATTEMPTS or not cooled:
                        due = False
                if due:
                    with XHSFAV_SYNC_LOCK:
                        already = XHSFAV_SYNC["running"]
                    if not already:
                        _xhs_fav_state_set(att_key, attempts + 1)
                        _xhs_fav_state_set(att_at_key, "%.0f" % time.time())
                        with XHSFAV_SYNC_LOCK:
                            XHSFAV_SYNC.update({"running": True, "phase": "list", "done": 0,
                                                "total": 0, "msg": "自动同步已启动",
                                                "cancel": False, "started_at": time.time(),
                                                "finished_at": 0})
                        threading.Thread(
                            target=_xhs_fav_sync_worker,
                            args=("all", int(cfg.get("limit") or XHSFAV_SYNC_LIMIT),
                                  (state_key, ran_key)),
                            daemon=True).start()
                        app_log("info", "xhs_fav.auto_sync_kicked", freq=freq,
                                key=ran_key, attempt=attempts + 1,
                                scheduled=sched.strftime("%Y-%m-%d %H:%M"))
        except Exception as exc:
            app_log("warn", "xhs_fav.scheduler_tick_failed", error=str(exc)[:150])
        time.sleep(30)


def start_xhs_fav_scheduler():
    t = threading.Thread(target=_xhs_fav_scheduler_loop, daemon=True)
    t.start()
    app_log("info", "xhs_fav.scheduler_started")
