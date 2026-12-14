# -*- coding: utf-8 -*-
"""交易终端启动器 + QMT 接入编排（从 routes/qmt.py 抽出的公共能力）。

为什么要单独成模块：定时任务（live 模式的自动买卖）也需要「把 QMT 客户端和行情
网关拉起来再下单」，但定时任务 import 不到 Blueprint 工厂函数内部的闭包，
所以把这段逻辑下沉到 core，供 routes/qmt.py 与 routes/limit_up_predictor.py 共用。

判定与启动逻辑与原实现保持逐字一致，两个关键坑不能动：
  1. QMT 模拟/实盘、PTrade 模拟/实盘都是「同名不同目录」的 exe，**必须按完整
     路径判定**，按名粗判会把另一个客户端误报成「运行中」。
  2. tasklist 回退分支别用 text=True：tasklist 吐的是控制台 OEM 编码（中文
     Windows 是 GBK），Python 3.13+ 默认 UTF-8 模式会抛 UnicodeDecodeError，
     读取线程挂掉后 stdout 直接 None → 永远返回「未运行」。exe 名是纯 ASCII，
     直接拿 bytes 比对绕开编码问题。
"""

import json
import os
import subprocess
import time

_DATA_DIR = os.path.join(
    os.path.dirname(os.path.dirname(os.path.abspath(__file__))), 'data')
LAUNCHER_CONF = os.path.join(_DATA_DIR, 'terminal_launchers.json')

DEFAULT_LAUNCHERS = [
    {"id": "qmt_sim", "name": "QMT 模拟", "exe": r"D:\国金QMT交易端模拟\bin.x64\XtItClient.exe", "group": "交易终端"},
    {"id": "qmt_live", "name": "QMT 实盘", "exe": r"D:\国金证券QMT交易端PTRADE\bin.x64\XtItClient.exe", "group": "交易终端"},
    {"id": "ptrade_sim", "name": "PTrade 模拟", "exe": r"D:\program\ptrade_UAT\PTrade.exe", "group": "交易终端"},
    {"id": "ptrade_live", "name": "PTrade 实盘", "exe": r"D:\program\ptrade\PTrade.exe", "group": "交易终端"},
    {"id": "em_client", "name": "东方财富客户端", "exe": r"D:\program\dongfangcaifu\mainfree.exe", "group": "东方财富"},
    {"id": "em_juejin", "name": "东财量化掘金", "exe": r"D:\program\掘金量化\Eastmoney Goldminer3\emgm3.exe", "group": "东方财富"},
    # EMT 极速柜台的桌面客户端（机构版），2026-10-23 按桌面快捷方式「EMC机构端.lnk」接入
    {"id": "emc_client", "name": "EMC 机构端", "exe": r"D:\新建文件夹\EMCApp.exe", "group": "东方财富"},
]

# live 模式默认用「QMT 模拟」客户端（国金QMT交易端模拟），与 finacal 的模拟账号一致
DEFAULT_TERMINAL_ID = "qmt_sim"

# 行情网关：TCP 57800，必须用 QMT 自带的 pythonw.exe 跑（见 scripts/start_gw.py）
GATEWAY_PORT = 57800
# 路径交给 core/qmt_env 统一解析（支持模拟端/正式版切换，见 data/qmt_gateway.json）
from core import qmt_env as _qmt_env


def _qmt_python():
    return _qmt_env.python_exe()


QMT_PYTHON = _qmt_env.python_exe()


def load_launchers():
    """默认 + data/terminal_launchers.json 覆盖（按 id 合并）。"""
    items = [dict(x) for x in DEFAULT_LAUNCHERS]
    try:
        with open(LAUNCHER_CONF, encoding='utf-8') as f:
            conf = json.load(f)
        by_id = {x['id']: x for x in items}
        for k, v in (conf or {}).items():
            if k in by_id and isinstance(v, str):
                by_id[k]['exe'] = v
    except Exception:
        pass
    return items


def find_launcher(terminal_id):
    return next((x for x in load_launchers() if x['id'] == terminal_id), None)


_PROC_PATHS_CACHE = {}


def proc_exe_paths(image_name):
    """枚举指定映像名进程的完整路径，返回 (paths, ok)。

    ok=False 表示枚举失败，调用方回退 tasklist 按名粗判。
    结果缓存 2 秒（前端 5 秒轮询、一次请求查多个同名终端）。
    """
    now = time.time()
    hit = _PROC_PATHS_CACHE.get(image_name)
    if hit and now - hit[0] < 2.0:
        return hit[1], hit[2]
    paths, ok = [], False
    try:
        import ctypes
        from ctypes import wintypes
        psapi = ctypes.WinDLL('Psapi.dll')
        k32 = ctypes.WinDLL('kernel32.dll')
        need = wintypes.DWORD(4096)
        cb = wintypes.DWORD()
        while True:
            arr = (wintypes.DWORD * need.value)()
            if not psapi.EnumProcesses(arr, ctypes.sizeof(arr), ctypes.byref(cb)):
                break
            if cb.value < ctypes.sizeof(arr):
                ok = True
                break
            need = wintypes.DWORD(need.value * 2)
        if ok:
            count = cb.value // ctypes.sizeof(wintypes.DWORD)
            suffix = '\\' + image_name.lower()
            for i in range(count):
                pid = arr[i]
                if not pid:
                    continue
                h = k32.OpenProcess(0x1000, False, pid)  # PROCESS_QUERY_LIMITED_INFORMATION
                if not h:
                    continue
                try:
                    buf = ctypes.create_unicode_buffer(1024)
                    size = wintypes.DWORD(1024)
                    if k32.QueryFullProcessImageNameW(h, 0, buf, ctypes.byref(size)):
                        p = buf.value
                        if p and p.lower().endswith(suffix):
                            paths.append(p)
                finally:
                    k32.CloseHandle(h)
    except Exception as _e:
        ok = False
        try:
            print("[qmt] 进程枚举失败(%s): %r" % (image_name, _e), flush=True)
        except Exception:
            pass
    _PROC_PATHS_CACHE[image_name] = (now, paths, ok)
    return paths, ok


def proc_running(exe):
    """判断终端是否已在运行。exe 传完整路径（推荐）或仅文件名。"""
    exe = (exe or '').strip()
    if not exe:
        return False
    name = os.path.basename(exe)
    paths, ok = proc_exe_paths(name)
    if ok:
        if os.path.dirname(exe):
            return any(p.lower() == exe.lower() for p in paths)
        return bool(paths)
    try:
        out = subprocess.run(
            ['tasklist', '/FI', 'IMAGENAME eq %s' % name],
            capture_output=True, timeout=6).stdout or b''
        print("[qmt] 回退 tasklist 按名粗判: %s" % exe, flush=True)
        return name.encode('ascii', 'ignore').lower() in out.lower()
    except Exception:
        return False


def launch_terminal(terminal_id):
    """拉起指定终端。返回 {ok, msg, running, launched, exe, name}。

    与 /api/terminal/launch 完全同源，供定时任务复用（不做任何人工确认，
    调用方自己决定是否自动拉起）。
    """
    target = find_launcher(terminal_id)
    if not target:
        return {"ok": False, "msg": "未知终端: %s" % terminal_id, "running": False,
                "launched": False, "exe": "", "name": ""}
    exe = (target.get('exe') or '').strip()
    name = target.get('name') or terminal_id
    if not exe or not os.path.exists(exe):
        return {"ok": False, "running": False, "launched": False, "exe": exe,
                "name": name,
                "msg": "未配置可执行文件路径，请编辑 data/terminal_launchers.json"}
    if proc_running(exe):
        return {"ok": True, "msg": "%s 已在运行" % name, "running": True,
                "launched": False, "exe": exe, "name": name}
    # DETACHED：脱离 Flask 进程独立运行；优先尝试脱离 Job（sandbox），失败则原样启动
    flags = 0x00000008 | 0x00000200          # DETACHED_PROCESS | CREATE_NEW_PROCESS_GROUP
    try:
        subprocess.Popen([exe], cwd=os.path.dirname(exe) or None,
                         creationflags=flags | 0x01000000,  # + CREATE_BREAKAWAY_FROM_JOB
                         close_fds=True)
    except Exception:
        try:
            subprocess.Popen([exe], cwd=os.path.dirname(exe) or None,
                             creationflags=flags, close_fds=True)
        except Exception as e:
            return {"ok": False, "msg": "启动失败: %s" % e, "running": False,
                    "launched": False, "exe": exe, "name": name}
    return {"ok": True, "msg": "正在启动 %s ..." % name, "running": False,
            "launched": True, "exe": exe, "name": name}


def terminal_state(terminal_id=DEFAULT_TERMINAL_ID):
    """单个终端的当前状态（供接口与前端徽章用）。"""
    t = find_launcher(terminal_id) or {"id": terminal_id, "name": terminal_id, "exe": ""}
    exe = (t.get('exe') or '').strip()
    return {
        "id": t.get('id') or terminal_id,
        "name": t.get('name') or terminal_id,
        "exe": exe,
        "exists": bool(exe) and os.path.exists(exe),
        "running": bool(exe) and proc_running(exe),
    }


def ensure_gateway(qmt_client=None, wait_sec=25):
    """确保行情网关（TCP 57800）在跑。返回 (ok, msg)。

    注意 qmt_client.start() 只是「ping 一下 + 置标志」，**它不会拉起网关进程**，
    所以只调它是拉不起来的（以前 /api/qmt/start 就败在这里）。真正的拉起方式
    照抄 scripts/start_gw.py：

      - 必须用 QMT 自带的 pythonw.exe（3.6）
      - 必须 DETACHED + CREATE_BREAKAWAY_FROM_JOB 脱离进程 Job，否则
        xttrader.connect() 返回 -1（sandbox 限制了子进程的 IPC）
      - PYTHONUTF8=1 必须保留；SBOX_SHARED_DATA_NAME 要清掉
      - stderr 落 scripts/qmt_gateway_stderr.log，PID 落 qmt_gateway.pid
    """
    if gateway_port_open():
        return True, "网关已在运行"
    if qmt_client is not None:
        try:
            if qmt_client.is_started() and qmt_client.ping().get("ok"):
                return True, "网关已在线"
        except Exception:
            pass
    return start_gateway_process(wait_sec=wait_sec)


_port_down_until = 0.0


def gateway_port_open(port=None, timeout=0.3):
    """57800 是否已被监听（判断网关存活的地面真相，不信缓存标志）。

    🔴 timeout 必须短：Windows 上连 127.0.0.1 未监听端口不一定立刻 RST，
    实测 1s 超时就是等满 1s，而账号页每刷一次要问两三次。监听中的端口
    本机 connect 是毫秒级，0.3s 足够。失败结果再缓存 3 秒，避免连环探测。
    """
    global _port_down_until
    port = int(port or GATEWAY_PORT)
    if port == GATEWAY_PORT and time.time() < _port_down_until:
        return False
    try:
        import socket
        with socket.create_connection(("127.0.0.1", port), timeout=timeout):
            _port_down_until = 0.0
            return True
    except Exception:
        if port == GATEWAY_PORT:
            _port_down_until = time.time() + 3
        return False


def start_gateway_process(wait_sec=25):
    """把网关当独立进程拉起来，并等它监听端口。返回 (ok, msg)。"""
    if gateway_port_open():
        return True, "网关已在运行"
    qmt_python = _qmt_env.python_exe()
    if not os.path.exists(qmt_python):
        return False, "QMT Python 不存在：%s" % qmt_python
    gw_script = os.path.join(os.path.dirname(
        os.path.dirname(os.path.abspath(__file__))), 'scripts', 'qmt_gateway.py')
    if not os.path.exists(gw_script):
        return False, "网关脚本不存在：%s" % gw_script

    # 目标安装目录（模拟端/正式版）通过环境变量透传给网关
    env = _qmt_env.gateway_env()
    flags = 0x00000008 | 0x00000200        # DETACHED_PROCESS | CREATE_NEW_PROCESS_GROUP
    gw_dir = os.path.dirname(gw_script)
    err_log = os.path.join(gw_dir, "qmt_gateway_stderr.log")
    try:
        with open(err_log, "a", encoding="utf-8") as fp:
            fp.write("\n==== auto start_gw %s edition=%s home=%s ====\n"
                     % (time.strftime("%Y-%m-%d %H:%M:%S"),
                        _qmt_env.get_edition(), _qmt_env.home()))
            fp.flush()
            kw = dict(stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                      stderr=fp, cwd=gw_dir, env=env)
            try:
                proc = subprocess.Popen([qmt_python, gw_script],
                                        creationflags=flags | 0x01000000, **kw)
            except Exception:
                proc = subprocess.Popen([qmt_python, gw_script],
                                        creationflags=flags, **kw)
    except Exception as e:
        return False, "网关启动失败: %s" % e

    try:
        with open(os.path.join(gw_dir, "qmt_gateway.pid"), "w") as f:
            f.write(str(proc.pid))
    except Exception:
        pass

    deadline = time.time() + max(int(wait_sec), 3)
    while time.time() < deadline:
        if gateway_port_open():
            print("[qmt] 网关已自动拉起 PID=%s" % proc.pid, flush=True)
            return True, "网关已自动拉起（PID %s）" % proc.pid
        if proc.poll() is not None:
            return False, "网关进程已退出 code=%s，见 scripts/qmt_gateway_stderr.log" % proc.returncode
        time.sleep(0.5)
    return False, "网关启动后 %ds 内未监听 %s" % (wait_sec, GATEWAY_PORT)


def gateway_pids():
    """占用 57800 的进程 PID 列表（顺带带上 pid 文件里记的那个）。"""
    pids = []
    pid_file = os.path.join(os.path.dirname(os.path.dirname(
        os.path.abspath(__file__))), "scripts", "qmt_gateway.pid")
    try:
        with open(pid_file, "r") as f:
            v = (f.read() or "").strip()
        if v.isdigit():
            pids.append(int(v))
    except Exception:
        pass
    try:
        out = subprocess.run(["netstat", "-ano", "-p", "tcp"],
                             capture_output=True, text=True, timeout=15).stdout or ""
        for line in out.splitlines():
            parts = line.split()
            if len(parts) >= 5 and parts[1].endswith(":%d" % GATEWAY_PORT) and parts[3] == "LISTENING":
                if parts[4].isdigit():
                    p = int(parts[4])
                    if p not in pids:
                        pids.append(p)
    except Exception:
        pass
    return pids


def stop_gateway():
    """结束网关进程（切版本/强重启用）。返回 (ok, killed_pids)。"""
    killed = []
    for pid in gateway_pids():
        if pid <= 0:
            continue
        try:
            subprocess.run(["taskkill", "/F", "/PID", str(pid)],
                           capture_output=True, timeout=10)
            killed.append(pid)
        except Exception:
            pass
    # 等端口真的释放
    for _ in range(20):
        if not gateway_port_open():
            break
        time.sleep(0.3)
    try:
        os.remove(os.path.join(os.path.dirname(os.path.dirname(
            os.path.abspath(__file__))), "scripts", "qmt_gateway.pid"))
    except Exception:
        pass
    return (not gateway_port_open()), killed


def ensure_ready(qmt_client, terminal_id=DEFAULT_TERMINAL_ID,
                 auto_launch=True, wait_sec=150, poll_sec=6, on_step=None):
    """live 模式前置：客户端在跑 → 网关在跑 → 交易连接成功。

    客户端登录是人工的（客户端自己记住登录态），所以拉起后要轮询等它登录完成；
    wait_sec 内连不上就返回 ok=False，调用方记 skip、不要静默。

    返回 {ok, steps:[{step,ok,msg}], client, gateway, connected, account_id, msg}
    """
    steps = []

    def rec(step, ok, msg=""):
        steps.append({"step": step, "ok": bool(ok), "msg": msg})
        if on_step:
            try:
                on_step(step, ok, msg)
            except Exception:
                pass

    st = terminal_state(terminal_id)
    if not st['exists']:
        rec("client", False, "未配置可执行文件路径（%s）" % LAUNCHER_CONF)
    elif st['running']:
        rec("client", True, "%s 已在运行" % st['name'])
    elif not auto_launch:
        rec("client", False, "%s 未运行（未开启自动拉起）" % st['name'])
    else:
        r = launch_terminal(terminal_id)
        rec("client", r['ok'], r['msg'])

    # 客户端刚拉起时网关连不上客户端（要等它初始化/登录），所以网关起好后仍要在下面轮询连接
    gw_ok, gw_msg = ensure_gateway(qmt_client)
    rec("gateway", gw_ok, gw_msg)

    connected, account_id, last_err = False, "", ""
    if gw_ok:
        deadline = time.time() + max(int(wait_sec), 0)
        while True:
            try:
                resp = qmt_client.connect("")   # 空账号 = 网关自动取客户端登录账号
            except Exception as e:
                resp = {"ok": False, "error": str(e)}
            if resp.get("ok"):
                data = resp.get("data") or {}
                connected = True
                account_id = str(data.get("account_id") or "")
                rec("connect", True, "已连接%s" % (" (%s)" % account_id if account_id else ""))
                break
            last_err = resp.get("error") or "连接失败"
            if time.time() >= deadline:
                rec("connect", False, last_err)
                break
            time.sleep(max(int(poll_sec), 1))
    else:
        rec("connect", False, "网关未就绪，跳过连接")

    ok = connected
    return {
        "ok": ok,
        "steps": steps,
        "client": terminal_state(terminal_id),
        "gateway": gw_ok,
        "connected": connected,
        "account_id": account_id,
        "msg": "" if ok else (last_err or _first_fail(steps)),
    }


def _first_fail(steps):
    for s in steps:
        if not s.get("ok"):
            return "%s: %s" % (s.get("step"), s.get("msg"))
    return "接入未完成"
