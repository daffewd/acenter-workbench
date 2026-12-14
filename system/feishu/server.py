# -*- coding: utf-8 -*-
"""飞书桥 · 独立服务入口（:58013）

职责边界（刻意压到最小）：
    - **入站**：跑一条飞书长连接，收卡片按钮点击，回传工作台的动作接口；
    - 侧门：只提供健康和状态接口，供工作台「资源管理」页显示连接是否正常。
    出站（发卡片）不在这里 —— 那只是几个 JSON POST，纯标准库就能做，
    放在主进程的通知中枢里更省一个进程（见 system/notify/）。

为什么这个应用自带 venv：
    它需要 ``lark-oapi``（飞书官方 SDK，封装了长连接私有协议）。
    工作台主进程跑在系统 Python 上，没有也不该有第三方包 ——
    这是工作台既有约定（finacal / tsp / weather 同样自带 venv）。

运行: 由工作台按 app/apps.json 拉起（venv/Scripts/python.exe server.py）
端口: 58013（58012 归 diskmaster；工作台拉起子应用**不会**注入 PORT，
      所以这里的默认值必须和 apps.json 的 port 一致）
"""
import json
import logging
import os
import sys
import urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

BASE = os.path.dirname(os.path.abspath(__file__))                 # system/feishu
PORT = int(os.environ.get("PORT", "58013"))

sys.path.insert(0, BASE)
import bridge                                                     # noqa: E402

logging.basicConfig(level=logging.INFO,
                    format="%(asctime)s [%(levelname)s] %(message)s",
                    datefmt="%Y-%m-%d %H:%M:%S")
logger = logging.getLogger("feishu")


# ── API ──────────────────────────────────────────────────────────────────────
def api_health(params, body, query):
    return {"ok": True, "app": "feishu", "port": PORT,
            "connected": bridge.status()["connected"]}, 200


def api_status(params, body, query):
    return bridge.status(), 200


def api_reload(params, body, query):
    """凭证改了之后重连长连接。

    飞书**同一条长连接只能有一个**：新连接一建立就会把旧的踢掉，
    所以不能直接再 start 一次，必须先 stop（见 bridge.reload）。
    """
    return bridge.reload(), 200


def api_simulate(params, body, query):
    """离线自测：喂一个假的卡片回调，走完整条「收事件 → 白名单 → 回传工作台」链路。

    不接触飞书网络，只用来验证本机这一段是通的（真机上点按钮走的是同一条代码路径）。
    body 形如 {"value": {...}, "open_id": "ou_xxx"}。
    """
    body = body or {}
    value = body.get("value") or {"action": "media.approve", "app": "media"}
    open_id = body.get("open_id") or "ou_simulate"
    data = {"event": {"operator": {"open_id": open_id},
                      "action": {"value": value},
                      "context": {"open_chat_id": "oc_simulate"}}}
    import lark_oapi as lark
    resp = bridge.handle_card_action(lark, data)
    toast = getattr(resp, "toast", None)
    msg = toast.get("content") if isinstance(toast, dict) else getattr(toast, "content", None)
    return {"ok": True, "response_made": resp is not None, "toast": msg,
            "status": bridge.status()}, 200


ROUTES = [
    ("GET", "/api/health", api_health),
    ("GET", "/api/feishu/status", api_status),
    ("POST", "/api/feishu/reload", api_reload),
    ("POST", "/api/feishu/simulate", api_simulate),
]


# ── 状态页 ───────────────────────────────────────────────────────────────────
# 本应用没有「界面」，但工作台里点开它总得看到点有用的东西 —— 一坨 JSON 不算。
# 自绘一个极简状态页：长连接死活 + 收到过几次回调 + 一键重连。
# 跨源 iframe 拿不到工作台的主题变量，所以这里自己按 prefers-color-scheme 兜底。
PAGE = """<!DOCTYPE html>
<html lang="zh-CN"><head><meta charset="UTF-8">
<meta name="viewport" content="width=device-width, initial-scale=1.0">
<title>飞书桥</title>
<style>
  :root{--bg:#fff;--fg:#1c1c1e;--fg2:#6b6b70;--line:#e6e6ea;--card:#f7f7f9;--ok:#0f9d58;--bad:#d93025;--btn:#eeeef2}
  @media (prefers-color-scheme: dark){
    :root{--bg:#1c1c1e;--fg:#f2f2f7;--fg2:#9a9aa0;--line:#3a3a3c;--card:#2c2c2e;--ok:#30d158;--bad:#ff453a;--btn:#3a3a3c}
  }
  *{box-sizing:border-box}
  body{margin:0;padding:22px;background:var(--bg);color:var(--fg);
    font:13px/1.6 -apple-system,"Segoe UI","Microsoft YaHei",sans-serif}
  h1{font-size:15px;font-weight:500;margin:0 0 4px}
  .sub{color:var(--fg2);font-size:12px;margin-bottom:18px}
  .row{display:flex;justify-content:space-between;gap:14px;padding:9px 12px;
    border-top:1px solid var(--line)}
  .row:first-child{border-top:0}
  .box{border:1px solid var(--line);border-radius:10px;overflow:hidden;background:var(--card)}
  .k{color:var(--fg2)}
  .v{font-family:ui-monospace,Consolas,monospace;text-align:right;word-break:break-all}
  .dot{display:inline-block;width:8px;height:8px;border-radius:50%;margin-right:6px;vertical-align:1px}
  .ok{background:var(--ok)}.bad{background:var(--bad)}
  button{margin-top:16px;padding:6px 14px;border:0;border-radius:7px;background:var(--btn);
    color:var(--fg);font:inherit;cursor:pointer}
  button:hover{filter:brightness(.95)}
  .note{margin-top:18px;color:var(--fg2);font-size:12px}
  code{background:var(--card);padding:1px 5px;border-radius:4px}
</style></head><body>
<h1>飞书桥</h1>
<div class="sub">接收飞书卡片按钮点击 → 回传工作台执行（长连接，不需要公网 IP）</div>
<div class="box" id="box"><div class="row"><span class="k">加载中…</span><span class="v"></span></div></div>
<button onclick="reload_()">重连长连接</button>
<div class="note" id="note"></div>
<script>
function esc(s){return String(s==null?"":s).replace(/[&<>"]/g,c=>({"&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;"}[c]));}
async function tick(){
  let j={};
  try{ j = await (await fetch("/api/feishu/status",{cache:"no-store"})).json(); }
  catch(e){ document.getElementById("box").innerHTML =
    '<div class="row"><span class="k">状态接口不可达</span><span class="v">'+esc(e.message)+'</span></div>'; return; }
  const on = !!j.connected;
  document.getElementById("box").innerHTML = [
    ["长连接", '<span class="dot '+(on?"ok":"bad")+'"></span>'+(on?"已连接":"未连接")],
    ["App ID", j.app_id_configured ? "已填" : "未填"],
    ["App Secret", j.secret_configured ? "已填" : "未填"],
    ["按钮白名单", j.allow_check ? esc((j.allow_open_ids||[]).join(", ")) : "未校验（任何人都能点）"],
    ["收到回调", (j.events||0)+" 次"+(j.last_event_at?("　最近 "+esc(j.last_event_at)):"")],
    ["执行动作", (j.actions||0)+" 次"+(j.last_action?("　最近 "+esc(j.last_action)):"")],
    ["最近错误", esc(j.last_error)||"—"],
  ].map(([k,v])=>'<div class="row"><span class="k">'+k+'</span><span class="v">'+v+'</span></div>').join("");
  document.getElementById("note").innerHTML = "配置文件：<code>"+esc(j.config_path)+"</code><br>"
    + "凭证在「设置 → 通知推送」里填。飞书后台需要：订阅方式选<b>使用长连接</b>，"
    + "回调加 <code>card.action.trigger</code>，然后<b>发布版本</b>。";
}
async function reload_(){
  const b=document.querySelector("button"); b.disabled=true; b.textContent="重连中…";
  try{ await fetch("/api/feishu/reload",{method:"POST"}); }catch(e){}
  b.disabled=false; b.textContent="重连长连接"; tick();
}
tick(); setInterval(tick,3000);
</script></body></html>"""


# ── HTTP Handler ─────────────────────────────────────────────────────────────
class Handler(BaseHTTPRequestHandler):
    server_version = "FeishuBridge/1.0"
    protocol_version = "HTTP/1.1"

    def _send(self, code, payload, ctype="application/json; charset=utf-8"):
        if isinstance(payload, (dict, list)):
            payload = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        elif isinstance(payload, str):
            payload = payload.encode("utf-8")
        try:
            self.send_response(code)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(payload)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(payload)
        except (BrokenPipeError, ConnectionResetError):
            pass

    def _handle(self):
        parsed = urllib.parse.urlparse(self.path)
        path = parsed.path.rstrip("/") or "/"
        query = {k: v[0] for k, v in urllib.parse.parse_qs(parsed.query).items()}
        length = int(self.headers.get("Content-Length") or 0)
        body = None
        if length:
            raw = self.rfile.read(length)
            try:
                body = json.loads(raw.decode("utf-8"))
            except (ValueError, UnicodeDecodeError):
                body = None

        if path == "/":
            return self._send(200, PAGE, "text/html; charset=utf-8")
        for method, route, fn in ROUTES:
            if self.command == method and path == route:
                try:
                    payload, code = fn({}, body, query)
                except Exception as exc:                          # noqa: BLE001
                    logger.exception("api error: %s", path)
                    return self._send(500, {"ok": False,
                                            "error": "%s: %s" % (type(exc).__name__, exc)})
                return self._send(code, payload)
        if path == "/favicon.ico":
            return self._send(204, b"", "image/x-icon")
        return self._send(404, {"ok": False, "error": "not found"})

    do_GET = do_POST = _handle

    def log_message(self, fmt, *args):
        pass


def main():
    os.chdir(BASE)
    # 先把 HTTP 服务起来再连长连接：飞书后台保存「长连接」订阅方式时会做连通性校验，
    # 但我们自己这边哪怕凭证还没配好，健康检查也必须能应答（否则工作台会判它「挂了」）。
    started = bridge.start()
    logger.info("飞书桥启动: http://127.0.0.1:%d（长连接: %s）",
                PORT, "已启动" if started else "未启动，去 设置 → 通知推送 填凭证")
    srv = ThreadingHTTPServer(("127.0.0.1", PORT), Handler)
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        srv.server_close()
        bridge.stop()


if __name__ == "__main__":
    main()
