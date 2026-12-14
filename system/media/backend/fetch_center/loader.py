# -*- coding: utf-8 -*-
"""媒体抓取中心 —— 把 mideadata-standalone 的抓取栈原样嵌进媒体发帖平台。

设计要点（为什么这么做）：

1. **不动 media 现有代码**。standalone 的 discovery.py / chrome_baijiahao.py 是
   media 同名文件的另一次重构，函数名与 media 版已经分叉（media 用 _open_tab_fast /
   close_chrome_browser，standalone 用 open_chrome_tab / stop_chrome），互相覆盖谁都会炸。
   所以这里用**独立命名空间** exec 整套模块：函数、常量、锁、任务队列全在 ns 里，
   和 media 主服务的 globals 完全隔离。

2. **路由加前缀靠代理对象**。standalone 的 70 个路由全是 `@app.route(...)`，
   把命名空间里的 `app` 换成一个会改写 path 的代理，模块源码一个字都不用改，
   最终落到 `/mfetch/api/...`，不会和 media 的 `/api/discovery/...` 抢路由。

3. **数据独立、登录态共用**。SQLite 单独一个库（fetch_center.db），避免和
   media 的 media_publisher.db 表名撞车；但 Chrome profile 继续用 media 的
   `data/media/chrome-profile` + 9222 —— 抓取和发帖本来就该共用同一份登录态。
"""

import builtins
import copy
import datetime as _datetime_module
import hashlib
import html as html_lib
import ipaddress
import json
import os
import queue
import random
import re
import shutil
import socket
import sqlite3
import subprocess
import sys
import threading
import time
import urllib
import urllib.parse  # noqa: F401 —— standalone 各模块用 urllib.parse.xxx
import urllib.request  # noqa: F401

import requests
from flask import Response, jsonify, request, send_from_directory

# standalone 的模块相互之间靠「同一 globals」互相调用（core 定义 app_log，
# discovery 直接用）。这里按 server.py 原来的顺序加载，保证依赖先就位。
# 最后一项是本地扩展（嵌进工作台才需要的接口），不要动前面 10 个原文件，
# 方便以后拿上游交付包直接覆盖对照。
MODULES = (
    "server_modules/core.py",
    "server_modules/target_scope.py",
    "server_modules/chrome_baijiahao.py",
    "server_modules/settings_human.py",
    "server_modules/glm_hotspot_publish.py",
    "server_modules/post_insight.py",
    "server_modules/discovery.py",
    "server_modules/tasks.py",
    "server_modules/reddit_growth.py",
    "server_modules/slim_routes.py",
    # 本地扩展：抓取结果按主题自动吸收进收藏库（依赖 core 的 get_setting / add_favorite），
    # 必须在 core 之后、ext_routes 之前加载。
    "absorb.py",
    "ext_routes.py",
)

PREFIX = "/mfetch"


class _PrefixedApp(object):
    """改写 @app.route 的注册路径和 endpoint，其它属性原样透传给真实 Flask app。

    endpoint 必须一起改：Flask 默认用函数名当 endpoint，media 主命名空间里也有
    `generate_hotspot_article` 这类同名函数，不改就会撞
    `AssertionError: View function mapping is overwriting an existing endpoint`。
    """

    def __init__(self, real_app, prefix):
        self._real_app = real_app
        self._prefix = prefix.rstrip("/")

    def route(self, rule, **options):
        prefix = self._prefix
        endpoint = options.pop("endpoint", None)
        real_app = self._real_app

        def decorator(view_func):
            name = endpoint or ("%s__mfetch" % view_func.__name__)
            real_app.add_url_rule(prefix + rule, name, view_func, **options)
            return view_func

        return decorator

    def __getattr__(self, name):
        return getattr(self._real_app, name)


_NAMESPACE = None
_LOAD_ERROR = None
_LOAD_LOCK = threading.Lock()


def namespace():
    """已加载的命名空间；未加载返回 None。"""
    return _NAMESPACE


def load_error():
    return _LOAD_ERROR


def ensure_loaded(real_app, logger=None):
    """幂等加载。失败不抛，只记录（media 主服务不能因为抓取模块起不来就整体挂掉）。"""
    global _NAMESPACE, _LOAD_ERROR
    with _LOAD_LOCK:
        if _NAMESPACE is not None:
            return _NAMESPACE
        try:
            _NAMESPACE = _build(real_app)
        except Exception as exc:  # noqa: BLE001
            import traceback

            _LOAD_ERROR = "%s: %s" % (type(exc).__name__, exc)
            traceback.print_exc()
            if logger:
                try:
                    logger("error", "fetch_center.load_failed",
                           error=_LOAD_ERROR, trace=traceback.format_exc()[:2000])
                except Exception:
                    pass
        return _NAMESPACE


def _build(real_app):
    here = os.path.dirname(os.path.abspath(__file__))          # .../system/media/backend/fetch_center
    backend_dir = os.path.dirname(here)                        # .../system/media/backend
    repo_root = os.path.abspath(os.path.join(backend_dir, "..", "..", ".."))

    data_dir = os.path.join(backend_dir, "data")               # → data/media（symlink）
    db_path = os.path.join(data_dir, "fetch_center.db")
    frontend_dir = os.path.join(repo_root, "app", "media", "fetch")

    os.makedirs(data_dir, exist_ok=True)

    ns = {
        "__name__": "media_fetch_center",
        "__file__": os.path.join(here, "server.py"),
        "__doc__": "media fetch center (mideadata-standalone embedded)",
        "__builtins__": builtins,
        # standalone server.py 的 import 全集（各模块共享这些全局名）
        "os": os,
        "sys": sys,
        "re": re,
        "json": json,
        "sqlite3": sqlite3,
        "datetime": _datetime_module,
        "threading": threading,
        "subprocess": subprocess,
        "time": time,
        "random": random,
        "hashlib": hashlib,
        "urllib": urllib,
        "copy": copy,
        "html_lib": html_lib,
        "requests": requests,
        "queue": queue,
        "socket": socket,
        "shutil": shutil,
        "ipaddress": ipaddress,
        "Response": Response,
        "request": request,
        "jsonify": jsonify,
        "send_from_directory": send_from_directory,
        # 路径/应用（core.py 等直接读这些全局名，不在模块里自己定义）
        "app": _PrefixedApp(real_app, PREFIX),
        "BASE_DIR": backend_dir,
        "DATA_DIR": data_dir,
        "DB_PATH": db_path,
        "FRONTEND_DIR": frontend_dir,
        "RULES_DIR": os.path.join(backend_dir, "rules"),
        "EXAMPLE_DIR": os.path.join(backend_dir, "example"),
    }

    # post_insight.py 里是 `from llm_adapter import ...` —— 走 sys.modules。
    # 接的是 workbench 版 llm_adapter（读 data/setting/llm.json），不是环境变量那套。
    _register_llm_adapter(here)

    for filename in MODULES:
        path = os.path.join(here, filename)
        with open(path, "r", encoding="utf-8") as fh:
            code = compile(fh.read(), path, "exec")
        exec(code, ns)  # noqa: S102 —— 与 standalone server.py 完全一致的加载方式

    # 防御：某个模块若写了 `from datetime import datetime`，会把全局 datetime 从模块
    # 顶成类，后续 datetime.datetime.now() 全炸（media 侧历史事故）。统一还原。
    ns["datetime"] = _datetime_module

    ns["init_db"]()
    ns["load_settings"]()
    try:
        ns["ensure_task_worker"]()
    except Exception:  # noqa: BLE001
        try:
            ns["app_log"]("warn", "task.worker_boot_failed")
        except Exception:
            pass

    return ns


def _register_llm_adapter(here):
    """把 fetch_center/llm_adapter.py 注册成 `llm_adapter` 模块。"""
    if "llm_adapter" in sys.modules:
        return
    import importlib.util

    path = os.path.join(here, "llm_adapter.py")
    spec = importlib.util.spec_from_file_location("llm_adapter", path)
    module = importlib.util.module_from_spec(spec)
    sys.modules["llm_adapter"] = module
    spec.loader.exec_module(module)
