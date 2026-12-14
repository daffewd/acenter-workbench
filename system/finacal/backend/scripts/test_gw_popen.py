# -*- coding: utf-8 -*-
"""对照实验2：用 subprocess.Popen(PIPE) 启动 qmt_gateway.py 并发 connect 命令。
区分"网关脚本问题"还是"Flask父进程问题"。
"""
import subprocess, os, time, json, sys

QMT_PYTHON = r"D:\国金QMT交易端模拟\bin.x64\pythonw.exe"
GW = os.path.join(os.path.dirname(os.path.abspath(__file__)), "qmt_gateway.py")

child_env = dict(os.environ)
child_env.pop("PYTHONUTF8", None)
child_env.pop("PYTHONIOENCODING", None)

print("启动网关子进程（PIPE 模式, 独立父进程）...")
proc = subprocess.Popen(
    [QMT_PYTHON, GW],
    stdin=subprocess.PIPE,
    stdout=subprocess.PIPE,
    stderr=subprocess.PIPE,
    cwd=os.path.dirname(GW),
    env=child_env,
)

def read_line(timeout=15):
    """读一行 stdout。"""
    deadline = time.time() + timeout
    line = b""
    while time.time() < deadline:
        ch = proc.stdout.read(1)
        if not ch:
            time.sleep(0.05)
            continue
        if ch == b"\n":
            return line.decode("utf-8", "replace")
        line += ch
    return None

# 读 _start
print("等待 _start...")
line = read_line(15)
print("_start:", line)

# 发 connect
print("发送 connect 命令...")
req = json.dumps({"id": "test1", "cmd": "connect", "args": {"account_id": "39134967"}}) + "\n"
proc.stdin.write(req.encode("utf-8"))
proc.stdin.flush()

# 读响应
print("等待 connect 响应...")
line = read_line(40)
print("resp:", line)

# 停止网关
try:
    proc.stdin.close()
    proc.terminate()
    proc.wait(timeout=3)
except Exception:
    proc.kill()

print("\n--- 网关日志最后10行 ---")
gw_log = os.path.join(os.path.dirname(os.path.abspath(__file__)), "qmt_gateway.log")
try:
    lines = open(gw_log, "r", encoding="utf-8").read().splitlines()
    for l in lines[-10:]:
        print(l)
except Exception as e:
    print("读日志失败:", e)
