# -*- coding: utf-8 -*-
"""Agent 编排：LangGraph 状态图版（缺失依赖时自动退回 router.answer）。

为什么用它：
  - 原来 answer() 是一条直线：取数 → 拼文案 → 模型润色。加了「写操作」「MCP 工具」
    之后分支变多（写走审批、读走工具、工具失败回退），用图把分支和顺序写清楚，
    以后加节点（例如二次核对、跨应用联动）不用再改主流程。

图结构：
    START → prepare ─┬─(写)→ write ────────────────┐
                     └─(读)→ read → polish ───────┴→ persist → END

checkpoint 不接（会话消息已经落在 store 的 SQLite 里，再接一套 checkpoint 属于重复存储）。
"""
import json
import time

import llm
import mcp_client
import router
import skills as skills_mod
import store
import tools

try:
    from langgraph.graph import END, START, StateGraph
    HAS_LANGGRAPH = True
except Exception as _exc:                                      # noqa: BLE001
    HAS_LANGGRAPH = False
    _IMPORT_ERROR = str(_exc)
else:
    _IMPORT_ERROR = ""
from typing import Any, TypedDict


class AgentState(TypedDict, total=False):
    message: str
    session_id: str
    domain: str
    intent: dict
    mode: str
    skills: list
    recall: list
    results: dict
    steps: list
    reply: str
    reasoning: str
    approvals: list
    payload: dict


def _prepare(state: AgentState) -> dict:
    text = str(state.get("message") or "").strip()
    sid = state.get("session_id") or store.new_session(text[:60])
    intent = router.classify_ex(text)
    return {
        "session_id": sid,
        "domain": intent["domain"],
        "intent": intent,
        # 写入必须能解析出标题；模型说要写但解析不出时按只读处理，避免空审批
        "mode": "write" if router.parse_write(text, intent) else "read",
        "skills": skills_mod.match(text),
        "recall": store.recall(text, limit=3, exclude_session=sid),
        "steps": [],
        "results": {},
    }


def _branch(state: AgentState) -> str:
    return "write" if state.get("mode") == "write" else "read"


def _write(state: AgentState) -> dict:
    steps = list(state.get("steps") or [])
    reply = router.try_write(state.get("message") or "", steps,
                             state.get("intent")) or "没有识别到可执行的写入动作。"
    lst = tools.list_approvals("pending")
    approvals = (lst.get("items") or [])[:5] if lst.get("ok") else []
    return {"reply": reply, "steps": steps, "approvals": approvals}


def _read(state: AgentState) -> dict:
    domain = state.get("domain") or "general"
    names = router.DOMAIN_METRICS.get(domain) or router.DOMAIN_METRICS["general"]
    res, step = tools.timed(tools.batch, names, 30)
    results = (res.get("results") or {}) if res.get("ok") else {}
    steps = list(state.get("steps") or []) + [step.as_dict()]
    return {"results": results, "steps": steps,
            "reply": router.compose(domain, results)}


def _tool_defs():
    """把已启用 MCP server 的工具转成 OpenAI function 定义（顺带返回映射）。"""
    try:
        listed = mcp_client.list_tools()
    except Exception:                                          # noqa: BLE001
        return [], {}
    defs, mapping = [], {}
    for t in listed.get("items") or []:
        fname = ("mcp__%s__%s" % (t["server"], t["name"])).replace(".", "_")
        defs.append({"type": "function", "function": {
            "name": fname,
            "description": (t.get("description") or t.get("title") or "")[:300],
            "parameters": t.get("schema") or {"type": "object", "properties": {}},
        }})
        mapping[fname] = t
    return defs, mapping


def _mcp_answer(state: AgentState, system: str, hist: list, user: str):
    """带 MCP 工具的一次问答；模型不调工具或渠道不支持就返回 None 走普通润色。"""
    defs, mapping = _tool_defs()
    if not defs or not llm.available():
        return None, [], ""
    msgs = [{"role": "system", "content": system}] + hist + \
           [{"role": "user", "content": user}]
    steps = []
    try:
        first = llm.chat_tools(msgs, defs, timeout=40)
    except Exception as exc:                                   # noqa: BLE001
        print("[agent] 该渠道不支持 tools，跳过 MCP：%s" % str(exc)[:120], flush=True)
        return None, [], ""
    calls = first.get("tool_calls") or []
    if not calls:
        return first.get("content"), steps, first.get("reasoning") or ""
    msgs.append({"role": "assistant", "content": first.get("content") or "",
                 "tool_calls": calls})
    for c in calls[:3]:
        fn = (c.get("function") or {})
        fname = fn.get("name") or ""
        meta = mapping.get(fname)
        t0 = time.time()
        if not meta:
            result = {"ok": False, "error": "未知工具 %s" % fname}
        else:
            try:
                args = json.loads(fn.get("arguments") or "{}")
            except ValueError:
                args = {}
            result = mcp_client.call("mcp.%s.%s" % (meta["server"], meta["name"]), args)
        text = result.get("text") or result.get("error") or "（无返回）"
        steps.append({"name": "mcp." + (meta["name"] if meta else fname),
                      "ok": bool(result.get("ok")),
                      "ms": int((time.time() - t0) * 1000)})
        msgs.append({"role": "tool", "tool_call_id": c.get("id") or fname,
                     "content": text[:1500]})
    try:
        final = llm.chat_meta(msgs, max_tokens=520, timeout=30)
    except Exception:                                          # noqa: BLE001
        return None, steps, ""
    return final["content"], steps, final.get("reasoning") or ""


def _polish(state: AgentState) -> dict:
    text = state.get("message") or ""
    domain = state.get("domain") or "general"
    results = state.get("results") or {}
    steps = list(state.get("steps") or [])
    base = state.get("reply") or ""
    if not llm.available():
        return {"reply": base, "steps": steps}

    soul = skills_mod.soul()
    system = (soul + "\n\n" if soul else "") + (
        "你是工作台里的个人智能体。只能依据「数据」回答，数据里没有的就直说没有，"
        "不要编造数字，不要提供投资/医疗建议。用简洁中文，结论先行，最多 6 句。"
        "涉及跨境身份/开户时只给信息与清单，不承诺代办。")
    sk = skills_mod.prompt_block(state.get("skills") or [])
    if sk:
        system += "\n\n" + sk

    paths = mcp_client.allowed_paths()
    if paths:
        system += ("\n\n本地可读目录（MCP files，相对路径以该目录为基准）："
                   + "；".join(paths))

    facts = {n: r.get("data") for n, r in results.items() if r.get("ok")}
    memo = ""
    if state.get("recall"):
        memo = "\n以前相关对话（只作参考，别当作新事实）：\n" + "\n".join(
            "- [%s] %s" % (r.get("at") or "", r.get("text") or "")
            for r in (state.get("recall") or [])[:3])
    user = "问题：%s\n领域：%s\n数据：%s%s" % (
        text, router.DOMAIN_NAME.get(domain, domain),
        json.dumps(facts, ensure_ascii=False)[:3000], memo)

    hist = [{"role": m["role"], "content": m["content"]}
            for m in store.messages(state.get("session_id") or "", 20)[-4:]]

    out, mcp_steps, reasoning = _mcp_answer(state, system, hist, user)
    if out and "invoke name=" not in out:      # 防止把未解析的工具标记当正文返回
        return {"reply": out, "steps": steps + mcp_steps, "reasoning": reasoning}
    # MCP 没接或没调工具：走原来的单次润色
    try:
        final = llm.chat_meta([{"role": "system", "content": system}] + hist +
                              [{"role": "user", "content": user}], timeout=25)
        out = final["content"]
        if out and "invoke name=" in out:
            out = ""
        return {"reply": out or base, "steps": steps + mcp_steps,
                "reasoning": reasoning or final.get("reasoning") or ""}
    except Exception as exc:                                   # noqa: BLE001
        print("[agent] LLM 失败，回退规则: %s" % exc, flush=True)
        return {"reply": base, "steps": steps, "reasoning": reasoning}


def _persist(state: AgentState) -> dict:
    sid = state.get("session_id") or store.new_session()
    text = state.get("message") or ""
    reply = state.get("reply") or ""
    domain = state.get("domain") or "general"
    steps = state.get("steps") or []
    store.add_message(sid, "user", text)
    store.add_message(sid, "assistant", reply, domain, steps)
    store.touch_session(sid, domain)
    return {"payload": {
        "ok": True, "session_id": sid, "route": domain,
        "route_label": router.DOMAIN_NAME.get(domain, domain),
        "intent": state.get("intent") or {},
        "reply": reply, "steps": steps,
        "reasoning": str(state.get("reasoning") or "")[:4000],
        "approvals": state.get("approvals") or [],
        "used": {k: {"ok": v.get("ok"), "as_of": v.get("as_of"), "error": v.get("error")}
                 for k, v in (state.get("results") or {}).items()},
        "llm": llm.describe(),
        "skills": skills_mod.brief(state.get("skills") or []),
        "recall": state.get("recall") or [],
        "engine": "langgraph",
    }}


_GRAPH = None


def _graph():
    global _GRAPH
    if _GRAPH is not None:
        return _GRAPH
    g = StateGraph(AgentState)
    g.add_node("prepare", _prepare)
    g.add_node("write", _write)
    g.add_node("read", _read)
    g.add_node("polish", _polish)
    g.add_node("persist", _persist)
    g.add_edge(START, "prepare")
    g.add_conditional_edges("prepare", _branch, {"write": "write", "read": "read"})
    g.add_edge("write", "persist")
    g.add_edge("read", "polish")
    g.add_edge("polish", "persist")
    g.add_edge("persist", END)
    _GRAPH = g.compile()
    return _GRAPH


def run(message, session_id=None):
    """统一入口：LangGraph 可用就走图，任何异常都退回原直线实现。"""
    if not HAS_LANGGRAPH:
        out = router.answer(message, session_id)
        out["engine"] = "router"
        return out
    try:
        res = _graph().invoke({"message": str(message or "").strip(),
                               "session_id": session_id or ""})
        payload = res.get("payload")
        if payload:
            return payload
        raise RuntimeError("状态图没有产出 payload")
    except Exception as exc:                                   # noqa: BLE001
        print("[agent] LangGraph 执行失败，回退 router: %s" % exc, flush=True)
        out = router.answer(message, session_id)
        out["engine"] = "router-fallback"
        return out


def status():
    info: dict[str, Any] = {
        "engine": "langgraph" if HAS_LANGGRAPH else "router",
        "error": _IMPORT_ERROR,
        "mcp_servers": mcp_client.servers(),
    }
    if HAS_LANGGRAPH:
        try:
            info["version"] = __import__("langgraph").__version__
        except Exception:                                      # noqa: BLE001
            info["version"] = ""
        try:
            info["mermaid"] = _graph().get_graph().draw_mermaid()
        except Exception:                                      # noqa: BLE001
            info["mermaid"] = ""
    return info
