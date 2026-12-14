/* 个人智能体控制台 */
const $ = (s) => document.querySelector(s);
const esc = (s) => String(s == null ? "" : s).replace(/&/g, "&amp;").replace(/</g, "&lt;");
let sessionId = "";

async function api(path, opts) {
  const r = await fetch(path, Object.assign({ headers: { "Content-Type": "application/json" } }, opts || {}));
  return r.json().catch(() => ({ ok: false, error: r.statusText }));
}

function addMsg(role, text) {
  const wrap = document.createElement("div");
  wrap.className = "msg " + role;
  wrap.innerHTML = `<div class="avatar">${role === "user" ? "我" : "AI"}</div>
    <div><div class="bubble"></div></div>`;
  wrap.querySelector(".bubble").textContent = text;
  $("#messages").appendChild(wrap);
  $("#messages").scrollTop = $("#messages").scrollHeight;
  return wrap.querySelector(".bubble");
}

function setMeta(bubble, routeLabel, steps, extra) {
  const box = bubble.parentElement;
  const tags = (steps || []).map((s) =>
    `<span class="tool-tag">${esc(s.name)} · ${s.ok ? "ok" : "fail"} · ${s.ms}ms</span>`)
    .concat((extra || []).map((t) => `<span class="tool-tag">${esc(t)}</span>`));
  if (!tags.length) return;
  const div = document.createElement("div");
  div.className = "meta";
  div.innerHTML = `${esc(routeLabel || "")} ${tags.join("")}`;
  box.appendChild(div);
}

async function send(text) {
  if (!text.trim()) return;
  addMsg("user", text);
  $("#input").value = "";
  const bubble = addMsg("bot", "");
  bubble.textContent = "…";
  let acc = "";
  let steps = [];
  try {
    const resp = await fetch("/api/chat/stream", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ message: text, session_id: sessionId }),
    });
    const reader = resp.body.getReader();
    const dec = new TextDecoder();
    let buf = "";
    let finalInfo = null;
    while (true) {
      const { value, done } = await reader.read();
      if (done) break;
      buf += dec.decode(value, { stream: true });
      const parts = buf.split("\n\n");
      buf = parts.pop();
      for (const p of parts) {
        const line = p.trim();
        if (!line.startsWith("data:")) continue;
        let ev;
        try { ev = JSON.parse(line.slice(5).trim()); } catch (e) { continue; }
        if (ev.type === "delta") {
          acc += ev.text;
          bubble.textContent = acc;
          $("#messages").scrollTop = $("#messages").scrollHeight;
        } else if (ev.type === "route") {
          sessionId = ev.session_id || sessionId;
          $("#session-label").textContent = "会话 " + sessionId;
        } else if (ev.type === "tool") {
          steps.push(ev);
        } else if (ev.type === "final") {
          finalInfo = ev;
        } else if (ev.type === "error") {
          bubble.textContent = "出错了：" + (ev.error || "未知");
        }
      }
    }
    if (finalInfo) {
      const extra = (finalInfo.skills || []).map((s) => "技能 " + s.name);
      if (finalInfo.recall) extra.push("召回记忆 " + finalInfo.recall);
      setMeta(bubble, finalInfo.route_label || finalInfo.route, steps, extra);
      if (!acc) bubble.textContent = finalInfo.reply || "";
    }
  } catch (e) {
    bubble.textContent = "请求失败：" + e;
  }
  loadApprovals();
}

async function loadApprovals() {
  const d = await api("/api/approvals?status=pending");
  const items = d.items || [];
  $("#pending-pill").textContent = String(d.pending || items.length || 0);
  if (!items.length) {
    $("#approvals").innerHTML = `<p class="muted">暂无待批准动作</p>`;
    return;
  }
  $("#approvals").innerHTML = items.map((a) => `<div class="appr">
    <div class="title">${esc(a.title)}</div>
    <div class="muted">${esc(a.id)} · ${esc(a.action)} · ${esc(a.risk)}</div>
    <div class="row">
      <button class="btn ghost" data-a="approve" data-id="${esc(a.id)}">批准</button>
      <button class="btn ghost danger" data-a="reject" data-id="${esc(a.id)}">拒绝</button>
      <button class="btn ghost" data-a="detail" data-id="${esc(a.id)}">详情</button>
    </div></div>`).join("");
  $("#approvals").querySelectorAll("button").forEach((b) => {
    b.onclick = async () => {
      if (b.dataset.a === "detail") {
        const d2 = await api("/api/approvals/" + b.dataset.id);
        const a = d2.approval || {};
        alert(JSON.stringify({ dry_run: a.dry_run, payload: a.payload, impact: a.impact,
          expires_at: a.expires_at }, null, 2));
        return;
      }
      await api(`/api/approvals/${b.dataset.id}/decide`, {
        method: "POST", body: JSON.stringify({ decision: b.dataset.a }),
      });
      loadApprovals();
    };
  });
}

async function loadTools() {
  const d = await api("/api/tools");
  $("#tools").innerHTML = (d.items || []).map((t) => `<div class="tool-item">
    <span>${esc(t.title)}</span><span class="badge">${esc(t.risk)}</span></div>`).join("");
}

async function loadSkills() {
  const d = await api("/api/skills");
  const items = d.items || [];
  $("#skill-count").textContent = items.length + " 个";
  $("#skills").innerHTML = items.map((s) => `<div class="tool-item">
    <span title="${esc(s.description)}">${esc(s.name)}</span>
    <span class="badge">${s.source === "user" ? "自建" : "内置"}</span></div>`).join("")
    || `<p class="muted">暂无技能</p>`;
}

async function loadHealth() {
  const h = await api("/api/health");
  $("#llm-badge").textContent = h.llm && h.llm.ready
    ? "模型 · " + h.llm.model
    : "规则模式 · 未启用模型";
}

$("#form").onsubmit = (e) => { e.preventDefault(); send($("#input").value); };
$("#chips").querySelectorAll("button").forEach((b) => {
  b.onclick = () => send(b.dataset.q);
});
$("#btn-new").onclick = () => {
  sessionId = "";
  $("#session-label").textContent = "新会话";
  $("#messages").innerHTML = `<div class="welcome"><h2>新会话</h2>
    <p>数据仍来自同一套指标，历史记录可在会话列表查看。</p></div>`;
};
$("#btn-refresh-ap").onclick = () => loadApprovals();
$("#btn-briefing").onclick = async () => {
  $("#briefing").textContent = "生成中…";
  const d = await api("/api/briefing");
  $("#briefing").textContent = d.ok ? d.text : (d.error || "生成失败");
};

loadHealth();
loadTools();
loadSkills();
loadApprovals();
