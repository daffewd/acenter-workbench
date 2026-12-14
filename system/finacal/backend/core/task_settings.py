# -*- coding: utf-8 -*-
"""数据拉取任务设置（backend/data/task_settings.json，与默认值合并返回）。

结构：
{
  "daily_snapshot":     {"enabled": true,  "time": "15:35"},
  "qfq_daily_refresh":  {"enabled": true,  "time": "16:30", "qps": 7.0},
  "predictor_verify":   {"enabled": true,  "time": "18:00"}
}

qfq.py 的 _build_scheduler 按这里的 time 建 cron 触发器；enabled 变更由
tasks.py 的 settings API 实时应用到调度器；predictor_verify 由
routes/limit_up_predictor.py 的 _build_scheduler 读取。
"""
import json
import os
import threading

_HERE = os.path.dirname(os.path.abspath(__file__))
SETTINGS_PATH=

DEFAULTS = {
    "daily_snapshot": {"enabled": True, "time": "15:35"},
    "qfq_daily_refresh": {"enabled": True, "time": "16:30", "qps": 7.0},
    # 涨停预测验证：收盘后自动验证 D+1 摸板 / 5 日窗口命中率。
    # 定在 18:00 而不是 16:00：当日 qfq 日K 16:30 才开始拉、实测要近 30 分钟，
    # 16:00 跑只能看到「数据未就绪」。18:00 时数据必已入库，验证结果就是最终值。
    # 更早的兜底是 qfq 抓取完成后的链式再验证（见 routes/qfq.py _chain_verify）。
    "predictor_verify": {"enabled": True, "time": "18:00"},
    # 美股快照同步：美股周一~五交易、收盘 16:00 ET = 北京时间次日 04:00/05:00，
    # 触发日取周二~周六 08:30（此时盘后也结束，快照为当日完整 OHLC）。
    "us_daily_sync": {"enabled": True, "time": "08:30"},
}

_lock = threading.Lock()


def load():
    """读取设置（文件缺失/损坏时返回默认值副本）。"""
    with _lock:
        merged = {k: dict(v) for k, v in DEFAULTS.items()}
        try:
            with open(SETTINGS_PATH, "r", encoding="utf-8") as f:
                saved = json.load(f)
        except Exception:
            saved = {}
        for k, v in (saved or {}).items():
            if k in merged and isinstance(v, dict):
                merged[k].update({kk: vv for kk, vv in v.items() if kk in merged[k]})
        return merged


def save(settings):
    """保存设置（只接受已知任务的已知键），返回清洗后的生效值。异常时返回 None。"""
    merged = load()
    for job_id, conf in (settings or {}).items():
        if job_id not in merged or not isinstance(conf, dict):
            continue
        for key, val in conf.items():
            if key not in merged[job_id]:
                continue
            if key == "enabled":
                merged[job_id][key] = bool(val)
            elif key == "qps":
                try:
                    merged[job_id][key] = max(0.5, min(9.0, float(val)))
                except Exception:
                    pass
            elif key == "time":
                t = str(val or "").strip()
                # HH:MM 校验
                parts = t.split(":")
                if len(parts) == 2 and parts[0].isdigit() and parts[1].isdigit() \
                        and 0 <= int(parts[0]) <= 23 and 0 <= int(parts[1]) <= 59:
                    merged[job_id][key] = "%02d:%02d" % (int(parts[0]), int(parts[1]))
    try:
        with _lock:
            os.makedirs(os.path.dirname(SETTINGS_PATH), exist_ok=True)
            with open(SETTINGS_PATH, "w", encoding="utf-8") as f:
                json.dump(merged, f, ensure_ascii=False, indent=2)
        return merged
    except Exception:
        return None
