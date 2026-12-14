/* 手机端智体：非流式对话 + 审批 */
const $ = (s) => document.querySelector(s);
const esc = (s) => String(s == null ? "" : s).replace(/&/g, "&amp;").replace(/</g, "&lt;");
let sessionId = "";

async function api(path, opts) {
  const r = await fetch(path, Object.assign({ headers: { "Content-Type": "application/json" } }, opts || {}));
  return r.json().catch(() => ({ ok: false, error: r.statusText }));
}

function bubble(role, text) {
  const row = document.createElement("div");
  row.className = "a-msg " + role;
  row.innerHTML = `<div class="a-bubble"></div>`;
  row.querySelector(".a-bubble").textContent = text;
  $("#msgs").appendChild(row);
  scrollBottom();
  return row.querySelector(".a-bubble");
}

function scrollBottom() {
  const el = $("#scroll");
  el.scrollTop = el.scrollHeight;
}

async function send(text) {
  if (!text.trim()) return;
  bubble("user", text);
  $("#input").value = "";
  const b = bubble("bot", "…");
  try {
    const d = await api("/api/m/agent/chat", {
      method: "POST",
      body: JSON.stringify({ message: text, session_id: sessionId }),
    });
    if (!d.ok) {
      b.textContent = d.error || "请求失败";
      return;
    }
    sessionId = d.session_id || sessionId;
    b.textContent = d.reply || "";
    if (d.steps && d.steps.length) {
      const meta = document.createElement("div");
      meta.className = "a-meta";
      meta.textContent = (d.route_label || "") + " · " +
        d.steps.map((s) => `${s.name}${s.ok ? "" : "(fail)"}`).join(" · ");
      b.parentElement.appendChild(meta);
    }
    scrollBottom();
  } catch (e) {
    b.textContent = "网络异常：" + e;
  }
  loadApprovals();
}

async function loadApprovals() {
  const d = await api("/api/m/agent/approvals");
  const items = (d.items || []).filter((a) => a.status === "pending");
  if (!items.length) {
    $("#approvals").innerHTML = "";
    return;
  }
  $("#approvals").innerHTML = items.map((a) => `<div class="a-card">
    <div class="t">${esc(a.title)}</div>
    <div class="m">${esc(a.id)} · ${esc(a.risk)} · 到期 ${esc((a.expires_at || "").replace("T", " "))}</div>
    <div class="btns">
      <button class="ok" data-act="approve" data-id="${esc(a.id)}">批准</button>
      <button class="no" data-act="reject" data-id="${esc(a.id)}">拒绝</button>
    </div></div>`).join("");
  $("#approvals").querySelectorAll("button").forEach((bt) => {
    bt.onclick = async () => {
      bt.disabled = true;
      await api(`/api/m/agent/approvals/${bt.dataset.id}/decide`, {
        method: "POST", body: JSON.stringify({ decision: bt.dataset.act }),
      });
      loadApprovals();
    };
  });
}

/* 快捷指令：控制电脑进全屏遥控页，其余直接预填问题发出去 */
const QUICK_Q = {
  brief: '生成今天的晨报',
  sort: '帮我整理今天的待办并按优先级排序',
  review: '帮我做今天的复盘：完成了什么、卡在哪里、明天重点是什么',
};
$("#quick").querySelectorAll("button").forEach((b) => {
  b.onclick = () => {
    const cmd = b.dataset.cmd;
    if (cmd === "remote") { location.href = "/m/?tab=remote"; return; }
    send(QUICK_Q[cmd] || b.textContent);
  };
});

$("#form").onsubmit = (e) => { e.preventDefault(); send($("#input").value); };
$("#chips").querySelectorAll("button").forEach((b) => {
  b.onclick = () => send(b.dataset.q);
});
$("#btn-back").onclick = () => { location.href = "/m"; };
$("#btn-refresh").onclick = () => loadApprovals();

loadApprovals();
