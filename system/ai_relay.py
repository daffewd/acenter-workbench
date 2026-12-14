# -*- coding: utf-8 -*-
"""本机 AI 应用中继（通过 CDP 读对话、写输入框并发送）。

为什么必须走 CDP：
  WorkBuddy / Qoder CN / MiniMax Code 都是 Chromium 桌面端，聊天区没有
  暴露 UI Automation 控件（Document/Edit/Text 全为 0），只能从渲染进程的
  DOM 里拿消息；而读取 DOM / 模拟输入需要 DevTools 协议。

三款应用需要以 ``--remote-debugging-port`` 启动（launch() 负责拉起）：
    WorkBuddy  9331
    Qoder CN   9332
    MiniMax    9333
CDP 只监听 127.0.0.1，手机端通过工作台 /api/m/ai/* 间接访问。

接口：
    list_apps()                 每个应用的运行 / 当前会话状态
    launch(app_id)              以调试端口拉起应用（开机后手机端不用碰电脑）
    history(app_id, limit)      最近消息（必要时向上滚动补历史，读完回到底部）
    send(app_id, text)          写入输入框并发送，返回是否已出现在对话里

设计取舍：
  - 虚拟列表：三款应用都只挂载视口附近的消息，所以最多向上滚 3 轮收集，
    再按 WorkBuddy 的 data-index / 其余应用的出现顺序还原时间线。
  - 每次调用新建一条 WebSocket（握手 ~20ms），避免长期连接在应用重启后失效。
  - 任何失败都抛 RelayError，由 Web 层统一转成「应用未运行 / 没打开会话」。
"""
import json
import os
import re
import time
import subprocess
import urllib.request

try:
    import websocket                                   # websocket-client
except ImportError:                                    # pragma: no cover
    websocket = None

_NO_PROXY = urllib.request.build_opener(urllib.request.ProxyHandler({}))
WS_TIMEOUT = 12

APPS = {
    "workbuddy": {
        "name": "WorkBuddy", "port": 9331, "kind": "workbuddy",
        "exe": r"D:\program\workbuddy\WorkBuddy.exe",
    },
    "qoder": {
        "name": "Qoder CN", "port": 9332, "kind": "qoder",
        "exe": r"D:\program\Qoder CN\.qoder-versions\0.5.5\Qoder CN.exe",
    },
    "minimax": {
        "name": "MiniMax Code", "port": 9333, "kind": "minimax",
        "exe": r"D:\program\minimax\MiniMax Code\MiniMax Code.exe",
    },
}

# 有没有真正打开一个会话（输入框在主页也有，不能只凭它判断）
SESSION_SEL = {
    "workbuddy": ".cr-message-list-viewport",
    "qoder": "[data-chat-turn]",
    "minimax": ".message-container-viewport",
}

# 输入框选择器（各应用自己的编辑器实现）
EDITOR = {
    "workbuddy": 'div[contenteditable="true"][role="textbox"]',
    "qoder": '.loop-rich-editor[contenteditable="true"]',
    "minimax": '.ProseMirror[contenteditable="true"]',
}

# 历史消息提取：返回 [{role, text, idx?}]
EXTRACT = {
    "workbuddy": r"""
(() => {
  const clean = (s) => (s || '')
    .replace(/\u200b/g, '')
    .replace(/\d{1,2}月\d{1,2}日\s*\d{2}:\d{2}/g, '')
    .replace(/^WorkBuddy\s*(已完成|正在处理|思考中)[^\n]*$/gm, '')
    .replace(/\n{3,}/g, '\n\n').trim();
  return [...document.querySelectorAll('[data-cr-frame]')].map((f) => {
    const self = !!f.querySelector('.cr-self-message');
    const box = self ? f.querySelector('.cr-self-message') : f;
    return {role: self ? 'user' : 'assistant', text: clean(box ? box.innerText : ''),
            idx: Number(f.closest('[data-index]') ? f.closest('[data-index]').getAttribute('data-index') : 0)};
  }).filter((m) => m.text);
})()
""",
    "qoder": r"""
(() => {
  const clean = (s) => (s || '').replace(/\u200b/g, '')
    .replace(/\d{4}-\d{2}-\d{2}\s+\d{2}:\d{2}/g, '')
    .replace(/执行工具[^\n]*/g, '').replace(/\n{3,}/g, '\n\n').trim();
  const out = [];
  [...document.querySelectorAll('[data-chat-turn]')].forEach((t) => {
    const u = t.querySelector('[data-message-kind="user"]');
    if (u) { const txt = clean(u.innerText); if (txt) out.push({role: 'user', text: txt}); }
    const a = t.querySelector('article[data-message-kind="assistant"]');
    if (a) {
      const md = a.querySelector('.markdown-body, .markdown-presentation');
      const txt = clean((md || a).innerText); if (txt) out.push({role: 'assistant', text: txt});
    }
  });
  return out;
})()
""",
    "minimax": r"""
(() => {
  const v = document.querySelector('.message-container-viewport');
  if (!v) return [];
  const clean = (s) => (s || '').replace(/\u200b/g, '')
    .replace(/\d{1,2}\/\d{1,2}\s+\d{2}:\d{2}$/g, '')
    .replace(/^共执行[^\n]*$/gm, '').replace(/^输出速度[:：][^\n]*$/gm, '')
    .replace(/\n{3,}/g, '\n\n').trim();
  return [...v.querySelectorAll('[data-message-role]')]
    .filter((e) => !e.parentElement.closest('[data-message-role]'))
    .map((e) => ({role: e.getAttribute('data-message-role'), text: clean(e.innerText)}))
    .filter((m) => m.text && (m.role === 'user' || m.role === 'assistant'));
})()
""",
}

SCROLLER = {
    "workbuddy": "'.cr-message-list-viewport'",
    "qoder": "'[data-message-scroller-content]'",
    "minimax": "'.message-container-viewport'",
}

# 找真正可滚动的祖先（视口元素本身未必是滚动容器）
SCROLL_JS = r"""
(() => {
  let e = document.querySelector(%s);
  while (e && e !== document.body) {
    if (e.scrollHeight > e.clientHeight + 40) { e.scrollTop = %s; return e.scrollTop + '/' + e.scrollHeight; }
    e = e.parentElement;
  }
  return 'no-scroller';
})()
"""

SEND_BUTTON_JS = r"""
(() => {
  const ed = document.querySelector(%s);
  if (!ed) return 'no-editor';
  let root = ed.closest('form') || ed.closest('[class*="composer"]') || document.body;
  let btns = [...root.querySelectorAll('button')].filter((b) => {
    if (b.disabled) return false;
    const s = (b.getAttribute('aria-label') || '') + ' ' + (b.getAttribute('title') || '') + ' ' + (b.innerText || '');
    return /发送|send/i.test(s);
  });
  if (!btns.length) {
    btns = [...document.querySelectorAll('button')].filter((b) => !b.disabled &&
      /^(发送|send)$/i.test(((b.getAttribute('aria-label') || '') + ' ' + (b.getAttribute('title') || '')).trim()));
  }
  if (!btns.length) return 'no-button';
  const b = btns[btns.length - 1];
  if (!b.offsetWidth && !b.offsetHeight) return 'no-button';
  b.click();
  return 'clicked';
})()
"""


# 助手消息里的「运行态 / 计费尾部」噪声：这些行在电脑端是状态徽标与用量统计，
# 手机上原样显示会把对话刷成一堆「思考中 · 不再显示 · 0.99 · 136 token/s」。
# 只对助手消息做行级过滤（用户自己发的数字不能动）。
_NOISE_LINE = re.compile(
    r"^\s*(?:"
    r"已(?:处理|思考|生成|完成|运行|停止)[^\n]{0,8}"
    r"|思考过程|思考中|准备中|正在思考[，,][^\n]*|正在执行中[^\n]*|不再显示|停止生成|已停止"
    r"|共消耗(?:\s*[\d.]+)?|共执行[^\n]*|消耗\s*[\d.]+\s*[kK]?\s*tokens?"
    r"|输出速度[:：][^\n]*|\d+(?:\.\d+)?\s*tokens?/[sS]"
    r"|由\s*AI\s*生成|AI\s*生成[，,][^\n]*|本回答由[^\n]*"
    r"|编辑(?:了)?\s*\d+\s*个文件[^\n]*"
    r"|[\d.]+|\d{1,2}:\d{2}"
    r"|[|｜/]"
    r"|(?:WorkBuddy|Qoder(?:\s*CN)?|MiniMax(?:\s*Code)?|Code|Assistant)"
    r"|(?:DeepSeek|GPT|Claude|Gemini|Qwen|Kimi|GLM|MiniMax)[-\w.]*"
    r")\s*$", re.I)

# 「思考 1 次, 查看 2 个文件, 执行 1 条命令」这类工具计数行（MiniMax / Qoder 都有）
_COUNT_HINT = re.compile(r"\d+\s*(?:次|个文件|个|条命令)")


def _is_tool_line(line):
    """整行只有工具计数、没有句子标点 → 视作运行轨迹而不是回答正文。"""
    s = line.strip()
    if not s or len(s) > 60 or not _COUNT_HINT.search(s):
        return False
    if re.search(r"[。！？!?]", s):
        return False
    return bool(re.fullmatch(r"[\u4e00-\u9fa5A-Za-z0-9\s,，、·:：+\-\.]+", s))


def _tidy(text, kind=""):
    """助手消息去噪：状态行 / 计费行 / 工具计数行 / 孤立模型名。"""
    text = (text or "").replace("\u200b", "")
    # Qoder 运行中的一轮只有工具轨迹、还没有正文，替换成一句状态，别把轨迹糊上来
    if kind == "qoder" and "正在执行中" in text:
        return "正在执行中…"
    lines = [ln for ln in text.splitlines()
             if not _NOISE_LINE.match(ln) and not _is_tool_line(ln)]
    return re.sub(r"\n{3,}", "\n\n", "\n".join(lines)).strip()


class RelayError(Exception):
    """中继失败：not_running（端口不通）/ no_session（没打开会话）/ cdp（协议错误）。"""

    def __init__(self, code, msg):
        super().__init__(msg)
        self.code = code
        self.msg = msg


def _app(app_id):
    app = APPS.get(app_id)
    if not app:
        raise RelayError("bad_app", "未知应用")
    return app


def _targets(port):
    try:
        with _NO_PROXY.open("http://127.0.0.1:%d/json/list" % port, timeout=3.5) as r:
            return json.loads(r.read().decode("utf-8"))
    except Exception as exc:                                   # noqa: BLE001
        raise RelayError("not_running", "应用未开启调试端口（可能没启动）") from exc


def _candidate_targets(app):
    pages = [t for t in _targets(app["port"]) if t.get("type") == "page"]
    if app["kind"] == "qoder":
        chat = [t for t in pages if "#/chat/" in (t.get("url") or "")]
        pages = chat + [t for t in pages if t not in chat]
    elif app["kind"] == "minimax":
        pages = [t for t in pages if "archon" in (t.get("url") or "")] or pages
    if not pages:
        raise RelayError("no_session", "没有可用的页面")
    return pages


class _CDP:
    def __init__(self, app):
        if websocket is None:
            raise RelayError("no_dep", "缺少 websocket-client 依赖")
        self.target = None
        self.ws = None
        last = None
        for t in _candidate_targets(app):
            try:
                self.ws = websocket.create_connection(
                    t["webSocketDebuggerUrl"], timeout=WS_TIMEOUT, suppress_origin=True)
                self.target = t
                break
            except Exception as exc:                           # noqa: BLE001
                last = exc
        if self.ws is None:
            raise RelayError("not_running", "调试端口拒绝连接") from last
        self._id = 0

    def call(self, method, params=None):
        self._id += 1
        mid = self._id
        self.ws.send(json.dumps({"id": mid, "method": method, "params": params or {}}))
        deadline = time.time() + WS_TIMEOUT
        while time.time() < deadline:
            try:
                msg = json.loads(self.ws.recv())
            except Exception as exc:                           # noqa: BLE001
                raise RelayError("cdp", "调试通道中断") from exc
            if msg.get("id") != mid:
                continue                                       # 事件通知，忽略
            if msg.get("error"):
                raise RelayError("cdp", msg["error"].get("message") or "CDP 错误")
            return msg.get("result") or {}
        raise RelayError("cdp", "调试通道响应超时")

    def eval(self, expr):
        res = self.call("Runtime.evaluate", {"expression": expr, "returnByValue": True})
        if res.get("exceptionDetails"):
            desc = res["exceptionDetails"].get("exception", {}).get("description") or "页面脚本异常"
            raise RelayError("cdp", desc[:200])
        return (res.get("result") or {}).get("value")

    def close(self):
        try:
            self.ws.close()
        except Exception:                                      # noqa: BLE001
            pass


def list_apps():
    """三款应用的状态：端口是否在、当前标题、是否有会话。"""
    out = []
    for app_id, app in APPS.items():
        item = {"id": app_id, "name": app["name"], "running": False, "title": "", "session": False}
        try:
            cdp = _CDP(app)
            try:
                item["running"] = True
                item["title"] = (cdp.target.get("title") or "").strip()
                item["session"] = bool(cdp.eval(
                    "(!!document.querySelector(%s))" % json.dumps(SESSION_SEL[app["kind"]])))
            finally:
                cdp.close()
        except RelayError as exc:
            item["error"] = exc.msg
        out.append(item)
    return out


def _scroll(app, top=True):
    js = SCROLL_JS % (SCROLLER[app["kind"]], "0" if top else "e.scrollHeight")
    cdp = _CDP(app)
    try:
        return cdp.eval(js)
    finally:
        cdp.close()


def _extract(app):
    cdp = _CDP(app)
    try:
        return cdp.eval(EXTRACT[app["kind"]]) or []
    finally:
        cdp.close()


def _clean(text, limit=3000):
    text = (text or "").strip()
    if len(text) > limit:
        text = text[:limit] + "\n…（已截断）"
    return text


def launch(app_id, wait=18):
    """以调试端口拉起应用；已经开着调试端口就直接返回。

    Electron 应用是单实例的：如果用户已经用普通方式打开过，再带参数启动只
    会聚焦旧窗口、调试端口并不会出现 —— 这种情况明确报错，让用户先退出应用。
    """
    app = _app(app_id)
    try:
        _targets(app["port"])
        return {"ok": True, "already": True, "app": app_id, "name": app["name"]}
    except RelayError:
        pass
    exe = app["exe"]
    if not os.path.exists(exe):
        raise RelayError("no_exe", "找不到应用：%s" % exe)
    flags = 0
    if hasattr(subprocess, "DETACHED_PROCESS"):
        flags = subprocess.DETACHED_PROCESS | subprocess.CREATE_NEW_PROCESS_GROUP
    try:
        subprocess.Popen([exe, "--remote-debugging-port=%d" % app["port"]],
                         cwd=os.path.dirname(exe), close_fds=True,
                         creationflags=flags)
    except Exception as exc:                                   # noqa: BLE001
        raise RelayError("no_exe", "启动失败：%s" % exc) from exc
    deadline = time.time() + wait
    while time.time() < deadline:
        time.sleep(1)
        try:
            _targets(app["port"])
            return {"ok": True, "already": False, "app": app_id, "name": app["name"]}
        except RelayError:
            continue
    raise RelayError("no_cdp", "应用已在运行但没有调试端口，请先在电脑上退出 %s 后重试"
                     % app["name"])


def history(app_id, limit=40):
    app = _app(app_id)
    rounds = []
    # 先看当前视口，再最多向上翻 3 轮（虚拟列表，翻一次多一段）
    for i in range(4):
        try:
            rounds.append(_extract(app))
        except RelayError:
            if i == 0:
                raise
            break
        if i == 3:
            break
        try:
            state = _scroll(app, top=True)
        except RelayError:
            break
        if isinstance(state, str) and state.startswith("0/"):
            break                    # 已经到顶，不用再滚
        time.sleep(0.5)

    merged, seen = [], set()
    for r in reversed(rounds):       # 越晚的轮次包含越早的消息
        for m in r:
            role = m.get("role") or "assistant"
            # 用户自己说的话原样保留（哪怕是数字），只清零宽字符
            text = (m.get("text") or "").replace("\u200b", "").replace("\ufeff", "").strip() \
                if role == "user" else _tidy(m.get("text"), app["kind"])
            text = _clean(text)
            key = (role, text[:80], len(text))
            if not text or key in seen:
                continue
            seen.add(key)
            merged.append({"role": role, "text": text, "idx": m.get("idx") or 0})
    if any(m["idx"] for m in merged):
        merged.sort(key=lambda m: m["idx"])

    try:
        _scroll(app, top=False)      # 读完回到最新消息
    except RelayError:
        pass

    msgs = merged[-max(1, min(int(limit or 40), 120)):]
    try:
        title = (_candidate_targets(app)[0].get("title") or "").strip()
    except RelayError:
        title = ""
    return {
        "ok": True,
        "app": app_id,
        "name": app["name"],
        "title": title,
        "count": len(msgs),
        "messages": [{"role": m["role"], "text": m["text"]} for m in msgs],
        "ts": time.strftime("%H:%M:%S"),
    }


def send(app_id, text):
    app = _app(app_id)
    text = (text or "").strip()
    if not text:
        raise RelayError("bad_text", "内容为空")
    if len(text) > 4000:
        raise RelayError("bad_text", "内容过长（上限 4000 字）")

    cdp = _CDP(app)
    try:
        editor = json.dumps(EDITOR[app["kind"]])
        focus = r"""
(() => {
  const el = document.querySelector(%s);
  if (!el) return 'no-editor';
  el.focus();
  const sel = window.getSelection();
  const range = document.createRange();
  range.selectNodeContents(el);
  sel.removeAllRanges(); sel.addRange(range);
  document.execCommand('delete');
  return 'ok';
})()
""" % editor
        if cdp.eval(focus) != "ok":
            raise RelayError("no_session", "电脑端没有打开会话输入框")

        cdp.call("Input.insertText", {"text": text})
        # 有些应用把插入当成纯文本节点，需要再触发一次 input 让框架同步状态
        cdp.eval("""(() => { const el = document.querySelector(%s);
          if (el) el.dispatchEvent(new InputEvent('input', {bubbles: true, inputType: 'insertText', data: %s}));
          return true; })()""" % (editor, json.dumps(text[-1])))

        clicked = cdp.eval(SEND_BUTTON_JS % editor)
        if clicked != "clicked":
            for typ in ("keyDown", "keyUp"):
                cdp.call("Input.dispatchKeyEvent", {
                    "type": typ, "key": "Enter", "code": "Enter",
                    "windowsVirtualKeyCode": 13, "nativeVirtualKeyCode": 13,
                    "text": "\r", "unmodifiedText": "\r",
                })
    finally:
        cdp.close()

    # 等消息落到列表里再回报，手机端好判断是否真的发出去了
    verified = False
    probe = text[:30]
    for _ in range(6):
        time.sleep(0.5)
        try:
            doc = history(app_id, limit=6)
        except RelayError:
            break
        if any(m["role"] == "user" and probe in m["text"] for m in doc["messages"]):
            verified = True
            break
    return {"ok": True, "app": app_id, "name": app["name"],
            "verified": verified, "via": clicked if clicked == "clicked" else "enter"}
