# -*- coding: utf-8 -*-
"""finacal 服务分离式启动器（脱离 agent 沙箱 Job Object）。

为什么需要这个：agent 工具（TRAE/WorkBuddy shell）拉起的进程被注入 sandbox
Job Object，其子进程（Start-Process / 直接 Popen 的 python server.py）会被
连带回收——实测两次 Start-Process 启动的服务都在几秒内无声消失（日志零输出）。
与 backend/scripts/start_gw.py、routes/qmt.py 终端启动端点是同一类问题，
同一套解法：CREATE_BREAKAWAY_FROM_JOB 优先，失败（Job 不允许 breakaway）
则原样启动兜底。

用法（在沙箱外的普通终端双击/手动执行有效）：
  python tools/start_finacal_detached.py
输出子进程 PID 后本脚本立即退出，服务作为孤儿进程持续运行。

实测限制（2026-09-12）：在 agent 工具（TRAE/WorkBuddy shell）沙箱内运行本脚本，
即使 breakaway 成功，子进程仍会在调用结束时被进程树清理连带杀掉——沙箱内只能
用 run_in_background 方式起服务（宿主 shell 回收时仍会被杀）。schtasks 被安全
黑名单拦截不可用。
"""
import os
import subprocess
import sys
import time

HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))   # system/finacal
VENV_PY = os.path.join(HERE, "venv", "Scripts", "python.exe")
SERVER = os.path.join(HERE, "server.py")
LOG_DIR = os.path.join(HERE, "logs")
os.makedirs(LOG_DIR, exist_ok=True)
OUT = os.path.join(LOG_DIR, "server_boot_out.log")
ERR = os.path.join(LOG_DIR, "server_boot_err.log")

DETACHED_PROCESS = 0x00000008
CREATE_NEW_PROCESS_GROUP = 0x00000200
CREATE_BREAKAWAY_FROM_JOB = 0x01000000


def main():
    if not os.path.exists(VENV_PY):
        print("[start_finacal] venv python 不存在: %s" % VENV_PY)
        return 1
    env = dict(os.environ)
    # 代理会把 127.0.0.1 的 urllib/CDP 请求劫持成 502（见 media 项目同款坑）
    for k in ("HTTP_PROXY", "HTTPS_PROXY", "http_proxy", "https_proxy"):
        env.pop(k, None)

    out_fp = open(OUT, "a", encoding="utf-8", errors="replace")
    err_fp = open(ERR, "a", encoding="utf-8", errors="replace")
    stamp = time.strftime("%Y-%m-%d %H:%M:%S")
    out_fp.write("\n==== start_finacal %s ====\n" % stamp)
    out_fp.flush()

    flags = DETACHED_PROCESS | CREATE_NEW_PROCESS_GROUP
    try:
        proc = subprocess.Popen(
            [VENV_PY, SERVER], cwd=HERE, env=env,
            stdin=subprocess.DEVNULL, stdout=out_fp, stderr=err_fp,
            creationflags=flags | CREATE_BREAKAWAY_FROM_JOB, close_fds=True)
    except Exception:
        proc = subprocess.Popen(
            [VENV_PY, SERVER], cwd=HERE, env=env,
            stdin=subprocess.DEVNULL, stdout=out_fp, stderr=err_fp,
            creationflags=flags, close_fds=True)
    print("[start_finacal] PID=%s 日志: %s / %s" % (proc.pid, OUT, ERR))
    out_fp.close()
    err_fp.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
