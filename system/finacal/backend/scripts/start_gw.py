# -*- coding: utf-8 -*-
"""QMT 网关独立启动器。

由 TRAE RunCommand（blocking=true，不在 sandbox 内）运行，用 QMT 自带
Python 3.6 启动网关脚本（qmt_gateway.py）作为独立进程，然后本启动器退出。
网关作为孤儿进程继续运行，监听 TCP 57800。

为什么需要独立启动器：
  TRAE 给 Flask 进程注入的 sandbox（Job Object）会限制其所有子进程的系统
  IPC 访问，导致网关（Flask 子进程）的 xttrader.connect() 返回 -1。
  本启动器由 RunCommand 直接运行（不在 sandbox），它启动的网关脱离 sandbox
  限制，能正常与 QMT 客户端 IPC。

用法（在 TRAE 里执行）：
  python scripts/start_gw.py
"""
import os
import sys
import time
import socket
import subprocess

HERE = os.path.dirname(os.path.abspath(__file__))
# 路径解析统一由 core/qmt_env 负责（支持模拟端/正式版切换）
_BACKEND = os.path.dirname(HERE)
if _BACKEND not in sys.path:
    sys.path.insert(0, _BACKEND)
from core import qmt_env  # noqa: E402

QMT_PYTHON = qmt_env.python_exe()
GW = os.path.join(HERE, "qmt_gateway.py")
GATEWAY_PORT = 57800

# stderr 日志文件
stderr_log = os.path.join(HERE, "qmt_gateway_stderr.log")


def is_port_open(port, host="127.0.0.1", timeout=1):
    try:
        with socket.create_connection((host, port), timeout=timeout):
            return True
    except Exception:
        return False


def main():
    # 如果端口已监听，说明网关已在运行
    if is_port_open(GATEWAY_PORT):
        print("[start_gw] 网关已在运行（57800 已监听）")
        return 0

    if not os.path.exists(QMT_PYTHON):
        print("[start_gw] QMT Python 不存在: %s" % QMT_PYTHON)
        return 1
    if not os.path.exists(GW):
        print("[start_gw] 网关脚本不存在: %s" % GW)
        return 1

    # 环境变量管理：实测 PYTHONUTF8=1 必须保留，清理会导致 connect() 返回 -1
    # 只清理 SBOX_SHARED_DATA_NAME（TRAE sandbox 共享数据，可能干扰 IPC）
    # QMT_HOME / QMT_LIB_HOME 由 qmt_env 按当前版本（模拟/正式）注入
    env = qmt_env.gateway_env()

    # DETACHED_PROCESS + CREATE_NEW_PROCESS_GROUP：网关独立运行，不依赖本启动器
    err_fp = open(stderr_log, "a", encoding="utf-8")
    err_fp.write("\n==== start_gw %s ====\n" % time.strftime("%Y-%m-%d %H:%M:%S"))
    err_fp.flush()
    try:
        proc = subprocess.Popen(
            [QMT_PYTHON, GW],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=err_fp,
            cwd=HERE,
            env=env,
            creationflags=subprocess.DETACHED_PROCESS | subprocess.CREATE_NEW_PROCESS_GROUP,
        )
    except Exception as e:
        print("[start_gw] 启动失败: %s" % e)
        err_fp.close()
        return 1

    # 记录 PID
    pid_file = os.path.join(HERE, "qmt_gateway.pid")
    with open(pid_file, "w") as f:
        f.write(str(proc.pid))

    # 等待网关监听端口（最多 15 秒）
    for i in range(30):
        if is_port_open(GATEWAY_PORT):
            print("[start_gw] 网关已启动, PID=%s, 监听 127.0.0.1:%s" % (proc.pid, GATEWAY_PORT))
            return 0
        # 检查进程是否意外退出
        if proc.poll() is not None:
            print("[start_gw] 网关进程已退出, code=%s，请查看 %s" % (proc.returncode, stderr_log))
            return 1
        time.sleep(0.5)

    print("[start_gw] 警告: PID=%s 启动但 57800 未监听（15s），请查看 %s" % (proc.pid, stderr_log))
    return 1


if __name__ == "__main__":
    sys.exit(main())
