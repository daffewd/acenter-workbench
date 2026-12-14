# -*- coding: utf-8 -*-
"""TradingAgents 多智能体分析运行器（由 finacal 后端用 agent venv 的 python 启动）。

用法: python agent_analysis_runner.py <symbol> <date>
- symbol: 6 位 A 股代码（自动映射 Yahoo 后缀），或其它 Yahoo 原生代码
- date  : 分析基准日 YYYY-MM-DD

通过 stdout 逐行输出 JSON 事件，供 finacal 后端解析并推给前端：
  {"type":"progress","node":"Bull Researcher","label":"多头研究员","order":5}
  {"type":"done","signal":"Buy","decision":"...","reports":{...}}
  {"type":"error","message":"..."}
"""

import json
import os
import re
import sys

sys.stdout.reconfigure(encoding="utf-8")


def emit(obj):
    """输出一行 JSON 事件并立即刷新（父进程逐行读取）。"""
    print(json.dumps(obj, ensure_ascii=False), flush=True)


def to_yahoo_symbol(raw):
    """把用户代码映射为 Yahoo Finance 代码（仅做 A 股/港股常见映射，其余原样返回）。"""
    s = str(raw).strip().upper()
    if re.fullmatch(r"\d{6}", s):
        if s.startswith(("600", "601", "603", "605", "688", "689")):
            return s + ".SS"
        if s.startswith(("000", "001", "002", "003", "300", "301")):
            return s + ".SZ"
        return s + ".BJ"  # 北交所（8/4 开头），Yahoo 覆盖有限，交给数据层降级
    if re.fullmatch(r"\d{5}", s):
        return s + ".HK"
    return s


def effective_trade_date(ticker, date):
    """收敛分析基准日到最近一个有收盘价的交易日。

    Yahoo 对 A 股当日未结算的 bar 返回全 NaN（Close 为空），行情校验器会
    直接判 NoMarketDataError。选“今天”分析时把基准日回退到最近已收盘
    交易日，仅对 6 位 A 股代码启用；失败时静默返回原日期。
    """
    if not re.fullmatch(r"\d{6}", str(ticker).split(".")[0]):
        return date  # 仅 6 位 A 股代码需要收敛基准日
    try:
        import datetime as _dt
        import yfinance as yf

        d = _dt.datetime.strptime(date, "%Y-%m-%d").date()
        df = yf.Ticker(ticker).history(
            start=(d - _dt.timedelta(days=15)).isoformat(),
            end=(d + _dt.timedelta(days=1)).isoformat(),
            interval="1d",
        )
        if df is None or df.empty:
            return date
        df = df[df["Close"].notna()]
        df = df[[ts.date() <= d for ts in df.index]]
        if df.empty:
            return date
        eff = df.index[-1].date().isoformat()
        if eff != date:
            emit({"type": "note", "message":
                  "分析基准日调整为 %s（最近有收盘价的交易日）" % eff})
        return eff
    except Exception:
        return date


# 节点名 -> 前端展示的中文阶段名（与 graph/setup.py 的 add_node 名称一一对应；
# 工具节点 / Msg Clear 等内部节点不在表内，进度事件里跳过）
NODE_LABELS = {
    "Market Analyst": "技术面分析",
    "Fundamentals Analyst": "基本面分析",
    "News Analyst": "新闻分析",
    "Sentiment Analyst": "情绪分析",
    "Bull Researcher": "多头研究员",
    "Bear Researcher": "空头研究员",
    "Research Manager": "研究经理裁定",
    "Trader": "交易员计划",
    "Aggressive Analyst": "激进风控观点",
    "Neutral Analyst": "中性风控观点",
    "Conservative Analyst": "保守风控观点",
    "Portfolio Manager": "投资经理最终决策",
}


def main():
    if len(sys.argv) < 3:
        emit({"type": "error", "message": "用法: agent_analysis_runner.py <symbol> <date>"})
        return 2
    symbol, date = sys.argv[1].strip(), sys.argv[2].strip()
    ticker = to_yahoo_symbol(symbol)
    date = effective_trade_date(ticker, date)

    # agent 项目根（.env / tradingagents 包所在），由父进程通过环境变量传入
    agent_root = os.environ.get("TRADINGAGENTS_PROJECT_ROOT")
    if agent_root:
        os.chdir(agent_root)
        from dotenv import load_dotenv
        load_dotenv(os.path.join(agent_root, ".env"))

    from tradingagents.default_config import DEFAULT_CONFIG
    from tradingagents.graph.trading_graph import TradingAgentsGraph

    config = DEFAULT_CONFIG.copy()
    ta = TradingAgentsGraph(debug=False, config=config)

    emit({"type": "progress", "node": "__start__", "label": "启动多智能体流水线", "order": 0})

    # 复用 _run_graph 的状态初始化逻辑，但用 stream(updates) 逐节点产出进度
    past_context = ta.memory_log.get_past_context(ticker, as_of=ta._memory_as_of(date))
    instrument_context = ta.resolve_instrument_context(ticker, "stock")
    init_state = ta.propagator.create_initial_state(
        ticker, date, past_context=past_context, instrument_context=instrument_context
    )
    args = ta.propagator.get_graph_args()
    args["stream_mode"] = "updates"

    merged = {}
    seen_nodes = set()
    order = 0
    try:
        for chunk in ta.graph.stream(init_state, **args):
            for node, delta in chunk.items():
                if node in ("__start__", "__end__") or not isinstance(delta, dict):
                    continue
                # 增量合并出最终 state（dict 值按键合并，其余以最后一次为准）
                for k, v in delta.items():
                    if isinstance(v, dict) and isinstance(merged.get(k), dict):
                        merged[k].update(v)
                    else:
                        merged[k] = v
                if node not in seen_nodes and node in NODE_LABELS:
                    seen_nodes.add(node)
                    order += 1
                    emit({"type": "progress", "node": node,
                          "label": NODE_LABELS[node], "order": order})
    except Exception as exc:
        emit({"type": "error", "message": "%s: %s" % (type(exc).__name__, exc)})
        return 1

    # ── 汇总报告与最终决策 ────────────────────────────────────────────────
    debate = merged.get("investment_debate_state") or {}
    risk = merged.get("risk_debate_state") or {}
    reports = {}
    for key, val in (
        ("market", merged.get("market_report")),
        ("fundamentals", merged.get("fundamentals_report")),
        ("news", merged.get("news_report")),
        ("sentiment", merged.get("sentiment_report")),
        ("bull", debate.get("bull_history")),
        ("bear", debate.get("bear_history")),
        ("research_manager", debate.get("judge_decision")),
        ("trader", merged.get("trader_investment_plan")),
        ("risk_aggressive", risk.get("aggressive_history")),
        ("risk_neutral", risk.get("neutral_history")),
        ("risk_conservative", risk.get("conservative_history")),
    ):
        if val:
            reports[key] = val

    pm_decision = risk.get("judge_decision") or merged.get("trader_investment_plan") or ""
    if not pm_decision:
        emit({"type": "error", "message": "流水线结束但未产出投资经理决策"})
        return 1

    try:
        signal = ta.signal_processor.process_signal(pm_decision)
    except Exception:
        signal = "REVIEW"

    # 归档完整报告（与 CLI 相同的报告树格式），失败不影响结果返回
    try:
        from datetime import datetime
        from tradingagents.reporting import write_report_tree
        stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
        save_path = os.path.join(config.get("results_dir", "."), "reports", "%s_%s" % (symbol, stamp))
        write_report_tree(merged, ticker, save_path)
        reports_path = os.path.join(save_path, "complete_report.md")
    except Exception:
        reports_path = ""

    emit({"type": "done", "signal": signal, "decision": pm_decision,
          "reports": reports, "reports_path": reports_path})
    return 0


if __name__ == "__main__":
    sys.exit(main())
