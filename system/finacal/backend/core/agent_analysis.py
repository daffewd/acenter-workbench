# -*- coding: utf-8 -*-
"""TradingAgents 分析作业管理。

负责拉起 agent venv 的 runner 子进程（scripts/agent_analysis_runner.py），
逐行解析其 stdout JSON 事件，维护内存中的作业状态，供路由层查询。
agent 本体在 agent/tradingagents（独立 venv + 独立依赖），不直接 import，
避免 langgraph 等重依赖混入 finacal 后端运行环境。
"""

import json
import os
import subprocess
import threading
import time
import uuid

_HERE = os.path.dirname(os.path.abspath(__file__))              # backend/core
BACKEND_DIR = os.path.dirname(_HERE)                            # backend
# backend -> finacal -> system -> gongzuotai
ROOT = os.path.dirname(os.path.dirname(os.path.dirname(BACKEND_DIR)))
AGENT_DIR = os.path.join(ROOT, "agent", "tradingagents")
AGENT_PY = os.path.join(AGENT_DIR, ".venv", "Scripts", "python.exe")
RUNNER = os.path.join(BACKEND_DIR, "scripts", "agent_analysis_runner.py")
DATA_DIR = os.path.join(BACKEND_DIR, "data")

_jobs = {}
_lock = threading.Lock()


def start_analysis(symbol, name="", date=None):
    """启动一次分析作业，返回作业 dict。

    同一时间只允许一个作业在跑：多智能体流水线要打几十次 LLM，
    并行多作业既烧 token 也容易把网关打满。
    """
    with _lock:
        for job in _jobs.values():
            if job["status"] == "running":
                raise RuntimeError("已有分析任务在运行（%s %s），请等待完成" % (
                    job["symbol"], job["date"]))

    job_id = uuid.uuid4().hex[:12]
    job = {
        "job_id": job_id,
        "symbol": symbol,
        "name": name or "",
        "date": date,
        "status": "running",
        "stages": [],            # [{"node","label","ts"}]
        "signal": "",
        "decision": "",
        "reports": {},
        "reports_path": "",
        "error": "",
        "started_at": time.strftime("%Y-%m-%d %H:%M:%S"),
        "finished_at": "",
    }
    _jobs[job_id] = job
    threading.Thread(target=_run_job, args=(job_id,), daemon=True).start()
    return _public(job)


def get_status(job_id):
    with _lock:
        job = _jobs.get(job_id)
        return _public(job) if job else None


def _public(job):
    return {k: job[k] for k in (
        "job_id", "symbol", "name", "date", "status", "stages",
        "signal", "decision", "reports", "reports_path", "error",
        "started_at", "finished_at",
    )}


def _run_job(job_id):
    job = _jobs.get(job_id)
    if not job:
        return
    env = os.environ.copy()
    env["PYTHONIOENCODING"] = "utf-8"
    env["TRADINGAGENTS_PROJECT_ROOT"] = AGENT_DIR
    # agent 产物（缓存/报告归档）收进 finacal data 目录，避免散落在 agent 仓库
    env["TRADINGAGENTS_CACHE_DIR"] = os.path.join(DATA_DIR, "agent_cache")
    env["TRADINGAGENTS_RESULTS_DIR"] = os.path.join(DATA_DIR, "agent_reports")

    try:
        proc = subprocess.Popen(
            [AGENT_PY, RUNNER, job["symbol"], job["date"]],
            cwd=AGENT_DIR, env=env,
            stdout=subprocess.PIPE, stderr=subprocess.PIPE,
            text=True, encoding="utf-8", errors="replace",
        )
        for line in proc.stdout:
            line = line.strip()
            if not line or not line.startswith("{"):
                continue
            try:
                event = json.loads(line)
            except ValueError:
                continue
            _apply_event(job, event)
        # 读到 EOF 才退出循环（不因 done 提前 break），确保子进程
        # stdout 缓冲被完全排空，否则 proc.wait() 可能因管道写阻塞而死等
        proc.wait()
        if job["status"] == "running":
            # 子进程退出但没发 done：把 stderr 尾部带出来方便定位
            err_tail = ""
            if proc.returncode != 0:
                try:
                    err_tail = proc.stderr.read()[-800:]
                except Exception:
                    pass
            job["status"] = "error"
            job["error"] = err_tail or ("子进程退出码 %s，未产出结果" % proc.returncode)
    except Exception as exc:
        job["status"] = "error"
        job["error"] = str(exc)
    finally:
        if job["status"] == "running":
            job["status"] = "error"
            job["error"] = job["error"] or "作业异常终止"
        if job["status"] in ("done", "error") and not job["finished_at"]:
            job["finished_at"] = time.strftime("%Y-%m-%d %H:%M:%S")


def _apply_event(job, event):
    etype = event.get("type")
    if etype in ("progress", "note"):
        job["stages"].append({
            "node": event.get("node", "note" if etype == "note" else ""),
            "label": event.get("label") or event.get("message", ""),
            "ts": time.strftime("%H:%M:%S"),
        })
    elif etype == "done":
        job["status"] = "done"
        job["signal"] = event.get("signal", "")
        job["decision"] = event.get("decision", "")
        job["reports"] = event.get("reports", {})
        job["reports_path"] = event.get("reports_path", "")
    elif etype == "error":
        job["status"] = "error"
        job["error"] = event.get("message", "")
