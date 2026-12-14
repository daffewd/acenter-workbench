# -*- coding: utf-8 -*-
"""对照实验：用 subprocess.Popen(PIPE) 启动 diag_quick，复现网关启动条件。
如果这个方式 connect 失败，就确认是 PIPE 导致的。
"""
import subprocess, os, time, sys

QMT_PYTHON = r"D:\国金QMT交易端模拟\bin.x64\pythonw.exe"
SCRIPT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "qmt_diag_quick.py")

# 清空 diag_quick 日志
diag_log = os.path.join(os.path.dirname(os.path.abspath(__file__)), "qmt_diag_quick.log")
try:
    open(diag_log, "w").close()
except Exception:
    pass

# 模拟网关的启动方式：stdin/stdout/stderr 全是 PIPE，传清理过的 env
child_env = dict(os.environ)
child_env.pop("PYTHONUTF8", None)
child_env.pop("PYTHONIOENCODING", None)

print("启动子进程（PIPE 模式）...")
proc = subprocess.Popen(
    [QMT_PYTHON, SCRIPT],
    stdin=subprocess.PIPE,
    stdout=subprocess.PIPE,
    stderr=subprocess.PIPE,
    cwd=os.path.dirname(SCRIPT),
    env=child_env,
)
# 等待完成
try:
    out, err = proc.communicate(timeout=30)
    print("exit code:", proc.returncode)
    print("STDOUT:", out.decode("utf-8", "replace") if out else "(empty)")
    print("STDERR:", err.decode("utf-8", "replace") if err else "(empty)")
except subprocess.TimeoutExpired:
    proc.kill()
    print("超时！")
print("\n--- diag_quick 日志 ---")
time.sleep(1)
try:
    with open(diag_log, "r", encoding="utf-8") as f:
        print(f.read())
except Exception as e:
    print("读日志失败:", e)
