# -*- coding: utf-8 -*-
"""QMT 安装目录解析（模拟端 / 正式版）。

背景：
  这台机器装了两套 QMT：
    - 模拟：D:\\国金QMT交易端模拟          （带 xtquant：bin.x64\\Lib\\site-packages）
    - 正式：D:\\国金证券QMT交易端PTRADE    （**不带** xtquant，只有客户端 exe）
  xtquant 只是纯 Python 封装，靠「userdata_mini 目录 + IPC 队列」跟客户端通信，
  所以完全可以「用模拟端的 xtquant 库，连正式端的 userdata_mini」。差别只在于
  QMT_HOME 指向哪个根目录。

配置：
  data/finacal/qmt_gateway.json
    {"edition": "live"}   # sim | live
  环境变量 QMT_HOME / QMT_LIB_HOME 优先级最高（给网关子进程透传用）。

术语：
  home      客户端安装根目录（userdata_mini 在它下面）
  lib_home  带 xtquant 的安装根目录
  python    bin.x64\\pythonw.exe（3.6，跑网关）
"""
import json
import os

# 两台安装的默认位置
SIM_HOME = r"D:\国金QMT交易端模拟"
LIVE_HOME = r"D:\国金证券QMT交易端PTRADE"
# xtquant 只在模拟端随安装包附带；正式端没有 Lib\site-packages
DEFAULT_LIB_HOME = SIM_HOME

EDITIONS = {
    "sim": {"key": "sim", "name": "模拟盘", "home": SIM_HOME},
    "live": {"key": "live", "name": "实盘", "home": LIVE_HOME},
}
DEFAULT_EDITION = "sim"

_BACKEND_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
_CONFIG_FILE = os.path.join(_BACKEND_DIR, "data", "qmt_gateway.json")


def _read_config():
    try:
        with open(_CONFIG_FILE, "r", encoding="utf-8") as f:
            return json.load(f) or {}
    except Exception:
        return {}


def _write_config(cfg):
    try:
        os.makedirs(os.path.dirname(_CONFIG_FILE), exist_ok=True)
        with open(_CONFIG_FILE, "w", encoding="utf-8") as f:
            json.dump(cfg, f, ensure_ascii=False, indent=2)
        return True
    except Exception:
        return False


def get_edition():
    """当前选中的版本：sim / live。"""
    env = (os.environ.get("QMT_EDITION") or "").strip().lower()
    if env in EDITIONS:
        return env
    ed = (str(_read_config().get("edition") or "")).strip().lower()
    return ed if ed in EDITIONS else DEFAULT_EDITION


def set_edition(edition):
    """切换版本（写配置文件）。返回 (ok, msg)。"""
    ed = (edition or "").strip().lower()
    if ed not in EDITIONS:
        return False, "未知版本: %s（可选 sim / live）" % edition
    home = home_for(ed)
    if not os.path.isdir(home):
        return False, "%s 安装目录不存在：%s" % (EDITIONS[ed]["name"], home)
    cfg = _read_config()
    cfg["edition"] = ed
    if not _write_config(cfg):
        return False, "写配置失败：%s" % _CONFIG_FILE
    return True, "已切换到%s" % EDITIONS[ed]["name"]


def home_for(edition):
    return (EDITIONS.get(edition) or EDITIONS[DEFAULT_EDITION])["home"]


def home(edition=None):
    """客户端根目录（userdata_mini 的父目录）。"""
    env = (os.environ.get("QMT_HOME") or "").strip()
    if env:
        return env
    return home_for(edition or get_edition())


def lib_home():
    """带 xtquant 的根目录。"""
    env = (os.environ.get("QMT_LIB_HOME") or "").strip()
    if env and os.path.isdir(os.path.join(env, "bin.x64", "Lib", "site-packages")):
        return env
    cfg = str(_read_config().get("lib_home") or "").strip()
    if cfg and os.path.isdir(os.path.join(cfg, "bin.x64", "Lib", "site-packages")):
        return cfg
    return DEFAULT_LIB_HOME


def python_exe():
    """跑网关用的 pythonw.exe（必须找带 xtquant 的那套）。"""
    return os.path.join(lib_home(), "bin.x64", "pythonw.exe")


def client_exe(edition=None):
    return os.path.join(home(edition), "bin.x64", "XtItClient.exe")


def mini_exe(edition=None):
    return os.path.join(home(edition), "bin.x64", "XtMiniQmt.exe")


def userdata_mini(edition=None):
    return os.path.join(home(edition), "userdata_mini")


def gateway_env(base_env=None):
    """给网关子进程准备环境变量（透传目标安装目录）。"""
    env = dict(base_env if base_env is not None else os.environ)
    env.pop("SBOX_SHARED_DATA_NAME", None)
    env["PYTHONUTF8"] = "1"
    env["QMT_HOME"] = home()
    env["QMT_LIB_HOME"] = lib_home()
    env["QMT_EDITION"] = get_edition()
    return env


def status():
    """当前配置快照（给接口/前端展示）。"""
    ed = get_edition()
    h = home()
    return {
        "edition": ed,
        "edition_name": EDITIONS[ed]["name"],
        "home": h,
        "lib_home": lib_home(),
        "python": python_exe(),
        "client_exe": client_exe(),
        "mini_exe": mini_exe(),
        "userdata_mini": userdata_mini(),
        "userdata_mini_exists": os.path.isdir(userdata_mini()),
        "client_running": _proc_running("XtItClient.exe", os.path.join(h, "bin.x64")),
        "mini_running": _proc_running("XtMiniQmt.exe", os.path.join(h, "bin.x64")),
    }


def _proc_running(name, dir_hint=""):
    """进程是否在跑（带 exe 目录校验，区分模拟端和正式端）。

    复用 qmt_terminal.proc_exe_paths（ctypes 枚举 + 全路径，绕开 tasklist/wmic
    的中文编码坑）。dir_hint 为空时只判「有没有同名进程」。
    """
    try:
        from core import qmt_terminal as _qt
        paths, ok = _qt.proc_exe_paths(name)
        if not ok:
            return bool(paths)
        if not dir_hint:
            return bool(paths)
        hint = os.path.normcase(os.path.normpath(dir_hint))
        for p in paths:
            if os.path.normcase(os.path.normpath(os.path.dirname(p))).startswith(hint):
                return True
        return False
    except Exception:
        return False
