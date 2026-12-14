#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""意图识别评测：跑 tests/intent_cases.json 的常用 case，核对领域与动作。

用法（在 system/agent 目录或其上层均可）：
    python tests/eval_intent.py                 # 默认并发 4，走模型
    python tests/eval_intent.py --no-llm        # 只测规则兜底
    python tests/eval_intent.py --limit 20      # 冒烟
    python tests/eval_intent.py --workers 1     # 渠道限速时降并发
"""
import argparse
import json
import os
import sys
import threading
import time
from collections import Counter, defaultdict
from concurrent.futures import ThreadPoolExecutor

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))

import llm                                                    # noqa: E402
import router                                                 # noqa: E402

CASES_PATH = os.path.join(HERE, "intent_cases.json")
REPORT_PATH = os.path.join(HERE, "intent_eval_report.json")


def _load_cases(limit=0, offset=0):
    with open(CASES_PATH, "r", encoding="utf-8") as f:
        cases = json.load(f)
    cases = cases[offset:]
    return cases[:limit] if limit else cases


_CALL_LOCK = threading.Lock()
_LAST_CALL = [0.0]


def _run_one(case, use_llm, interval=0.0, retries=2):
    t0 = time.time()
    got = None
    # 只有一条免费渠道可用：调用串行化 + 最小间隔，避免突发 429
    with _CALL_LOCK:
        for attempt in range(retries + 1):
            if interval:
                wait = _LAST_CALL[0] + interval - time.time()
                if wait > 0:
                    time.sleep(wait)
            _LAST_CALL[0] = time.time()
            got = router.classify_ex(case["text"], use_llm=use_llm)
            if not use_llm or got.get("source") == "llm":
                break
            llm._FAIL_UNTIL[0] = 0.0          # 清掉熔断，退避后重试
            if attempt < retries:
                time.sleep(3.0 * (attempt + 1))
    return {
        "text": case["text"],
        "expect_domain": case["domain"],
        "expect_action": case["action"],
        "got_domain": got["domain"],
        "got_action": got["action"],
        "confidence": got.get("confidence"),
        "source": got.get("source"),
        "reason": got.get("reason") or "",
        "ms": int((time.time() - t0) * 1000),
    }


def _pct(a, b):
    return (100.0 * a / b) if b else 0.0


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--limit", type=int, default=0)
    ap.add_argument("--offset", type=int, default=0,
                    help="从第几条开始，便于长跑分段")
    ap.add_argument("--report", default=REPORT_PATH,
                    help="报告输出路径（分段跑时各写各的）")
    ap.add_argument("--workers", type=int, default=1,
                    help="调用已串行化，并发只在无模型模式下有意义")
    ap.add_argument("--interval", type=float, default=2.0,
                    help="两次模型调用的最小间隔秒数，限速渠道用")
    ap.add_argument("--retries", type=int, default=2)
    ap.add_argument("--no-llm", action="store_true")
    ap.add_argument("--gate", type=float, default=90.0,
                    help="联合准确率低于该值返回非 0（默认 90）")
    args = ap.parse_args()

    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    except Exception:                                          # noqa: BLE001
        pass

    router._INTENT_CACHE.clear()                               # 评测必须真调模型
    cases = _load_cases(args.limit, args.offset)
    print("意图评测：%d 条（offset=%d）· 模型=%s · 并发=%d"
          % (len(cases), args.offset,
             "off" if args.no_llm else str(llm.describe()), args.workers),
          flush=True)

    t0 = time.time()
    with ThreadPoolExecutor(max_workers=max(1, args.workers)) as pool:
        rows = list(pool.map(
            lambda c: _run_one(c, not args.no_llm, args.interval, args.retries),
            cases))
    elapsed = time.time() - t0

    dom_ok = sum(r["got_domain"] == r["expect_domain"] for r in rows)
    act_ok = sum(r["got_action"] == r["expect_action"] for r in rows)
    both_ok = sum(r["got_domain"] == r["expect_domain"]
                  and r["got_action"] == r["expect_action"] for r in rows)
    llm_rows = [r for r in rows if r["source"] == "llm"]
    avg_ms = int(sum(r["ms"] for r in rows) / len(rows)) if rows else 0

    per_domain = defaultdict(lambda: [0, 0])
    for r in rows:
        per_domain[r["expect_domain"]][1] += 1
        if r["got_domain"] == r["expect_domain"]:
            per_domain[r["expect_domain"]][0] += 1

    print("\n总体")
    print("  领域准确率：%d/%d = %.1f%%" % (dom_ok, len(rows), _pct(dom_ok, len(rows))))
    print("  动作准确率：%d/%d = %.1f%%" % (act_ok, len(rows), _pct(act_ok, len(rows))))
    print("  联合准确率：%d/%d = %.1f%%" % (both_ok, len(rows), _pct(both_ok, len(rows))))
    print("  模型判定占比：%d/%d（%.1f%%）；平均耗时 %d ms/条；总耗时 %.1fs"
          % (len(llm_rows), len(rows), _pct(len(llm_rows), len(rows)), avg_ms, elapsed))
    if len(llm_rows) < len(rows):
        print("  ⚠ %d 条走了规则兜底（模型不可用或输出不合法）"
              % (len(rows) - len(llm_rows)))

    print("\n分领域（领域准确率）")
    for name in router.DOMAIN_KEYS:
        ok, total = per_domain.get(name, [0, 0])
        if total:
            print("  %-12s %2d/%2d = %5.1f%%" % (name, ok, total, _pct(ok, total)))

    action_conf = Counter((r["expect_action"], r["got_action"]) for r in rows)
    print("\n动作混淆（期望→实际）")
    for (exp, got), n in sorted(action_conf.items(), key=lambda x: -x[1]):
        mark = "" if exp == got else "  <--"
        print("  %-6s -> %-6s %3d%s" % (exp, got, n, mark))

    failures = [r for r in rows
                if r["got_domain"] != r["expect_domain"]
                or r["got_action"] != r["expect_action"]]
    if failures:
        print("\n未通过（%d 条）" % len(failures))
        for r in failures:
            print("  [%s/%s -> %s/%s] %s%s"
                  % (r["expect_domain"], r["expect_action"],
                     r["got_domain"], r["got_action"], r["text"],
                     ("  # " + r["reason"]) if r["reason"] else ""))
    else:
        print("\n全部通过。")

    report = {
        "at": time.strftime("%Y-%m-%d %H:%M:%S"),
        "total": len(rows),
        "llm": None if args.no_llm else llm.describe(),
        "domain_accuracy": round(_pct(dom_ok, len(rows)), 1),
        "action_accuracy": round(_pct(act_ok, len(rows)), 1),
        "joint_accuracy": round(_pct(both_ok, len(rows)), 1),
        "llm_ratio": round(_pct(len(llm_rows), len(rows)), 1),
        "avg_ms": avg_ms,
        "elapsed_s": round(elapsed, 1),
        "per_domain": {k: {"ok": v[0], "total": v[1]} for k, v in per_domain.items()},
        "failures": failures,
        "rows": rows,
    }
    with open(args.report, "w", encoding="utf-8") as f:
        json.dump(report, f, ensure_ascii=False, indent=2)
    print("\n报告已写入 %s" % args.report)

    if _pct(both_ok, len(rows)) < args.gate:
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
