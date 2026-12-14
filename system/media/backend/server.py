# -*- coding: utf-8 -*-
"""
社交媒体中心后端 - Flask 版（兼容 Python 3.6）
运行: python3 server.py
"""
import sys
import io
sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding='utf-8')
sys.stderr = io.TextIOWrapper(sys.stderr.buffer, encoding='utf-8')
import os
import re
import json
import sqlite3
import datetime
import threading
import subprocess
import time
import random
import hashlib
import urllib.parse
import urllib.request
import copy
import html as html_lib
import requests
from flask import Flask, request, jsonify, send_from_directory
from flask_cors import CORS

# ── 路径配置 ────────────────────────────────────────────────────────────────
BASE_DIR    = os.path.dirname(os.path.abspath(__file__))
DATA_DIR    = os.path.join(BASE_DIR, "data")
DB_PATH     = os.path.join(DATA_DIR, "media_publisher.db")
FRONTEND_DIR = os.path.join(BASE_DIR, "..", "frontend")
RULES_DIR = os.path.join(BASE_DIR, "rules")
EXAMPLE_DIR = os.path.join(BASE_DIR, "example")
DEFAULT_RULE_PATH = os.path.join(RULES_DIR, "rule1.md")
DEFAULT_TEST_ARTICLE_PATH = os.path.join(EXAMPLE_DIR, "test1.txt")
NEWSNOW_DIR = os.path.abspath(os.path.join(BASE_DIR, "..", "..", "newsnow"))
NEWSNOW_SOURCES_PATH = os.path.join(NEWSNOW_DIR, "shared", "sources.json")
NEWSNOW_ICON_DIR = os.path.join(NEWSNOW_DIR, "public", "icons")

os.makedirs(DATA_DIR, exist_ok=True)

app = Flask(__name__, static_folder=None)
CORS(app)


@app.before_request
def _log_request_start():
    """记录每个请求开始时间，便于在 after_request 中统计耗时。"""
    request._t0 = time.time()


@app.after_request
def _log_request_end(resp):
    """请求结束后写入访问日志（仅 /api/ 接口，跳过日志接口本身）。"""
    try:
        path = request.path or ""
        if path.startswith("/api/") and not path.startswith("/api/logs"):
            cost_ms = int((time.time() - getattr(request, "_t0", time.time())) * 1000)
            level = "info" if resp.status_code < 400 else "error"
            app_log(level, "http.request", method=request.method, path=path,
                    status=resp.status_code, cost_ms=cost_ms)
    except Exception:
        pass
    return resp



# ── 拆分模块加载 ───────────────────────────────────────────────────────────────
def _load_server_module(filename):
    path = os.path.join(BASE_DIR, "server_modules", filename)
    with open(path, "r", encoding="utf-8") as fh:
        code = compile(fh.read(), path, "exec")
    exec(code, globals())


_SERVER_MODULES = (
    "core.py",
    "chrome_baijiahao.py",
    "settings_human.py",
    "toutiao.py",
    "weixin.py",
    "routes_accounts_articles.py",
    "analytics.py",
    "discovery.py",
    "reddit_growth.py",
    "materials.py",
    "tasks_newsnow_hotspots.py",
    "glm_hotspot_publish.py",
    "auto_enqueue_hotspots.py",
    "xhs_spider.py",
    "wxoa_spider.py",
    "login_center.py",          # 工作台内扫码登录（依赖 core / chrome_baijiahao 已加载）
    "daily_pipeline.py",        # 每日流水线：热点→成稿存起来→到点统一发布（依赖上面全部）
    "article_platform_sync.py",  # 文章管理 ↔ 创作者平台：平台状态同步 + 平台侧删除（依赖各平台模块）
    "risk_rules.py",            # 配置中心「风控」页：选题内容风控规则只读展示 + 命中自测（依赖 core / tasks_newsnow_hotspots）
    "value_analysis.py",        # 价值分析 / 选题中心：平台选题/风格/变现/优化（依赖 core / analytics / call_glm_chat）
    "xhs_fav.py",               # 小红书收藏：只读收藏列表 + 逐篇补正文 + LLM 摘要/周期汇总 + 推待办（依赖 core / xhs_spider / call_glm_chat）
    "xhs_github.py",            # 收藏 → GitHub：抽项目线索 → 搜索确认 → codeload IP 绕行下载（依赖 core / xhs_fav / call_glm_chat）
    "notify_bridge.py",         # 配置中心「通知」页：代理工作台通知中枢的配置/状态/流水（依赖 core）
)

for _server_module in _SERVER_MODULES:
    _load_server_module(_server_module)

# 防御性恢复：若某个 server_module 顶层写了 `from datetime import datetime`，会把共享命名空间里的
# datetime 从「模块」遮蔽成「类」，导致其它模块的 datetime.datetime.now()/datetime.timedelta 全部
# AttributeError（历史事故：value_analysis.py 曾因此让 daily_pipeline/analytics 集体 500）。
# 全部模块加载完毕后，统一把全局 datetime 还原为模块本体。
import datetime as _datetime_guard
datetime = _datetime_guard


# ── 接入 control_center 统一 LLM 客户端（api.b.ai，兼容 OpenAI 协议）──────────────
# 加载后把 call_bai_chat / call_bai_chat_stream / test_bai_chat 等注入全局命名空间，
# 供各 server_module（glm_hotspot_publish 等）直接调用。
# 用量埋点：把仓库根塞进 sys.path，才能 import system.setting.llm_usage（子应用 cwd 是 system/media）
try:
    _REPO_DIR = os.path.abspath(os.path.join(BASE_DIR, "..", "..", ".."))
    if _REPO_DIR not in sys.path:
        sys.path.insert(0, _REPO_DIR)
except Exception:                                       # noqa: BLE001
    pass
_CONTROL_CENTER_DIR = os.path.abspath(os.path.join(BASE_DIR, "..", "..", "..", "control_center"))
if not os.path.isdir(_CONTROL_CENTER_DIR):
    # control_center 已经不在仓库里了，llm_client 现在由 system/finacal/backend 提供
    # （工作台版，读 data/setting/llm.json）。不回退的话 glm_hotspot_publish 里
    # `from llm_client import chat` 直接 ModuleNotFoundError，所有生成/发布一律 500。
    _CONTROL_CENTER_DIR = os.path.abspath(os.path.join(BASE_DIR, "..", "..", "finacal", "backend"))
if _CONTROL_CENTER_DIR not in sys.path:
    sys.path.insert(0, _CONTROL_CENTER_DIR)
try:
    from llm_client import install_into_globals as _install_bai_llm
    _install_bai_llm(globals(), "media")     # app_id：用量埋点记到 media 名下
    app_log("info", "bai_llm_loaded", base=BAI_API_BASE_URL, model=BAI_MODEL_DEFAULT)
except Exception as _e:  # noqa
    app_log("error", "bai_llm_load_failed", error=str(_e))

del _server_module

# ── 媒体抓取中心（mideadata-standalone 嵌入）────────────────────────────────
# 整套抓取栈（发现抓取 / 任务中心 / 收藏 / Cookie / 帖子 AI 摘要）跑在独立命名空间里，
# 路由统一挂在 /mfetch 前缀下，DB 独立（data/media/fetch_center.db），
# Chrome profile 与发帖共用（data/media/chrome-profile + 9222）。
# 加载失败只记日志，不能影响媒体发帖主服务启动。
try:
    if BASE_DIR not in sys.path:
        sys.path.insert(0, BASE_DIR)
    from fetch_center import loader as _fetch_loader
    _fetch_loader.ensure_loaded(app, logger=app_log)
except Exception as _fc_exc:  # noqa: BLE001
    try:
        app_log("error", "fetch_center.boot_failed", error=str(_fc_exc))
    except Exception:
        print("[warn] 媒体抓取中心加载失败:", _fc_exc)


# ── 启动 ─────────────────────────────────────────────────────────────────────
if __name__ == "__main__":
    init_db()
    load_settings()
    # 启动热点自动入队定时调度（后台守护线程，失败不影响主服务）
    try:
        start_auto_enqueue_scheduler()
    except Exception as _ae_exc:
        print("[warn] 自动入队调度启动失败:", _ae_exc)
    # 每日流水线（成稿滚动 + 到点统一发布）
    try:
        start_daily_pipeline_scheduler()
    except Exception as _dp_exc:
        print("[warn] 每日流水线调度启动失败:", _dp_exc)
    # 数据指标后台同步（文章管理那列「数据」默认就有值，不用手点）
    try:
        start_analytics_auto_sync()
    except Exception as _an_exc:
        print("[warn] 指标自动同步启动失败:", _an_exc)
    # 后台预热 NewsNow 本地服务，避免首次点击热点挖掘时冷启动阻塞请求
    try:
        start_newsnow_warmup()
    except Exception as _warmup_exc:
        print("[warn] NewsNow 预热启动失败:", _warmup_exc)
    try:
        start_newsnow_sources_warmup()
    except Exception as _warmup2_exc:
        print("[warn] NewsNow 源预热启动失败:", _warmup2_exc)
    # 小红书收藏每周自动同步
    try:
        start_xhs_fav_scheduler()
    except Exception as _xhs_fav_exc:
        print("[warn] 小红书收藏同步调度启动失败:", _xhs_fav_exc)
    print("=" * 48)
    print("  社交媒体中心")
    print("  访问地址: http://127.0.0.1:58005")
    print("  (请用 127.0.0.1 而非 localhost，可避免 Windows IPv6 解析延迟)")
    print("  API 文档: 查看 server.py 注释")
    print("=" * 48)
    app.run(host="0.0.0.0", port=58005, debug=False, threaded=True)
