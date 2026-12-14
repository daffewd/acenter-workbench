# -*- coding: utf-8 -*-
"""
tick-stock-panel (TSP) 启动器 —— 供 gongzuotai 工作台以子应用方式拉起。

工作台 spawn 机制（server.py:_spawn）：
  - 以 `python server.py` 形式调用，且会把 cmd[0] 替换为工作台自己的 Python；
  - 因此本文件必须是一个「python 脚本」，由它再去启动真正的 TSP 服务栈。

行为：
  - 优先用 backend/.venv 原生跑 uvicorn（依赖隔离，backend/.venv 已 uv sync）。
  - 若 venv 缺失或依赖不全（import uvicorn 失败），回退 Docker 单容器
    （前台 `docker compose up`，本进程常驻，工作台「停止」即连带停容器）。

TSP 在工作台内通过 <iframe src="http://127.0.0.1:3018"> 打开，同源(127.0.0.1)，
cookie/鉴权正常；TSP 未设置 X-Frame-Options / CSP frame-ancestors，iframe 不被拦。
"""
import os
import shutil
import subprocess
import sys

# 防御：清掉可能污染 Python 解释器搜索路径的环境变量（如某些 CLI shim 的 PYTHONPATH），
# 避免 sitecustomize 或标准库导入异常导致 TSP 起不来。
os.environ.pop("PYTHONPATH", None)
os.environ.pop("PYTHONHOME", None)

ROOT = os.path.dirname(os.path.abspath(__file__))


def _docker_compose_args():
    """返回 docker compose 命令前缀。优先 v2 插件 `docker compose`，其次独立 `docker-compose`。"""
    if shutil.which("docker"):
        # 探测是否支持 v2 子命令 `compose`
        probe = subprocess.run(["docker", "compose", "version"],
                               stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        if probe.returncode == 0:
            return ["docker", "compose"]
        return ["docker", "compose"]  # 多数现代 docker 都带 compose 插件
    if shutil.which("docker-compose"):
        return ["docker-compose"]
    return None


def run_docker():
    args = _docker_compose_args()
    if not args:
        return None
    # 前台运行：本进程 = compose 进程，工作台停止即停容器（语义对齐）。
    # 首次会触发镜像构建，可能超过工作台 90s 探活；属正常，构建完刷新即可。
    return subprocess.run(args + ["up"], cwd=ROOT, check=False).returncode


def _venv_python():
    for rel in ("Scripts/python.exe", "bin/python"):
        p = os.path.join(ROOT, "backend", ".venv", *rel.split("/"))
        if os.path.exists(p):
            return p
    return None


def _native_venv_ready():
    """venv 存在且依赖装全（能 import uvicorn）才算就绪。

    只建了 venv 没装依赖时返回 False，让 main() 回退 Docker，
    而不是启动即崩 ModuleNotFoundError。
    """
    venv_py = _venv_python()
    if not venv_py:
        return False
    probe = subprocess.run([venv_py, "-c", "import uvicorn"],
                           stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    return probe.returncode == 0


def run_native():
    """原生方式：用 backend/.venv 的解释器跑 uvicorn（backend/.venv 已装好依赖）。

    用 in-process 方式，使工作台「停止」杀掉本进程即停 TSP，不留孤儿子进程。
    若当前解释器不是 venv 的（如被系统 python 手动调用），先切过去再启动。
    """
    venv_py = _venv_python()
    if not venv_py:
        sys.stderr.write("[TSP] 未找到 backend/.venv，无法以原生方式启动。\n"
                         "       原生方式请先: cd backend && uv venv && uv sync && "
                         "cd ../frontend && pnpm i && pnpm build\n")
        return 2
    if os.path.abspath(sys.executable).lower() != os.path.abspath(venv_py).lower():
        return subprocess.run([venv_py, os.path.join(ROOT, "server.py")]).returncode
    backend_dir = os.path.join(ROOT, "backend")
    sys.path.insert(0, backend_dir)
    import uvicorn
    uvicorn.run("app.main:app", host="127.0.0.1", port=3018)
    return 0


def main():
    os.environ.setdefault("HOST", "127.0.0.1")
    os.environ.setdefault("PORT", "3018")
    # 原生优先：backend/.venv 已装好即走 uvicorn，不碰 Docker（即使本机有 docker）。
    if _native_venv_ready():
        return run_native()
    # 回退 Docker（未装原生 venv 或依赖不全时）
    rc = run_docker()
    if rc is not None:
        return rc
    return run_native()


if __name__ == "__main__":
    sys.exit(main())
