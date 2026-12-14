/* 调度中心控制台 */
const $ = (s) => document.querySelector(s);
const esc = (s) => String(s == null ? "" : s).replace(/&/g, "&amp;").replace(/</g, "&lt;");

async function api(path, opts) {
  const r = await fetch(path, Object.assign({ headers: { "Content-Type": "application/json" } }, opts || {}));
  const j = await r.json().catch(() => ({ ok: false, error: r.statusText }));
  return j;
}

let currentTab = "jobs";
let approvals = [];

function badge(status) {
  const map = { ok: "b-ok", running: "b-warn", fail: "b-bad", dead: "b-bad",
    missed: "b-warn", pending: "b-warn", approved: "b-ok", executed: "b-ok",
    rejected: "b-bad", expired: "", revoked: "b-warn", failed: "b-bad", blocked: "b-bad" };
  return `<span class="badge ${map[status] || ""}">${esc(status)}</span>`;
}

function fmt(t) { return t ? t.replace("T", " ").slice(5, 16) : "—"; }

async function loadAll() {
  const [health, jobs, aps, audits, events, dead] = await Promise.all([
    api("/api/health"), api("/api/jobs"), api("/api/approvals?status="),
    api("/api/audit?limit=50"), api("/api/events?limit=30"), api("/api/dead-letter?limit=20"),
  ]);
  $("#updated").textContent = "更新 " + new Date().toLocaleTimeString();
  $("#pill-pending").textContent = aps.pending || 0;
  renderCards(health, jobs, events, dead);
  renderJobs(jobs.items || []);
  approvals = aps.items || [];
  renderApprovals(approvals);
  renderAudit(audits.items || []);
  renderEvents(events.items || [], dead.items || []);
}

function renderCards(h, jobs, events, dead) {
  const jl = jobs.items || [];
  const running = jl.filter((j) => j.enabled).length;
  const cards = [
    { label: "任务", value: jl.length, sub: running + " 个启用" },
    { label: "待批准", value: h.pending_approvals || 0, sub: "审批闸门" },
    { label: "事件", value: (events.items || []).length, sub: "最近 30 条" },
    { label: "死信", value: (dead.items || []).length, sub: "失败任务" },
  ];
  $("#cards").innerHTML = cards.map((c) =>
    `<div class="card"><div class="label">${c.label}</div>
     <div class="value">${esc(c.value)}</div>
     <div class="muted">${esc(c.sub)}</div></div>`).join("");
}

function renderJobs(items) {
  $("#jobs").innerHTML = items.map((j) => `<tr>
    <td>${j.id}</td>
    <td>${esc(j.name)}<div class="muted">${esc(j.note || "")}</div></td>
    <td class="mono">${esc(j.type)} · ${esc(j.schedule)}</td>
    <td class="mono">${fmt(j.next_run_at)}</td>
    <td class="mono">${fmt(j.last_run_at)} ${badge(j.last_status || "idle")}</td>
    <td>${j.enabled ? badge("ok") : badge("missed")}<div class="muted">${esc(j.last_error || "")}</div></td>
    <td><div class="row-actions">
      <button class="btn ghost" data-act="run" data-id="${j.id}">运行</button>
      <button class="btn ghost" data-act="${j.enabled ? "pause" : "resume"}" data-id="${j.id}">${j.enabled ? "暂停" : "恢复"}</button>
    </div></td></tr>`).join("");
  $("#jobs").querySelectorAll("button").forEach((b) => {
    b.onclick = async () => {
      b.disabled = true;
      const r = await api(`/api/jobs/${b.dataset.id}/${b.dataset.act}`, { method: "POST", body: "{}" });
      if (!r.ok) alert(r.error || "操作失败");
      await loadAll();
    };
  });
}

function renderApprovals(items) {
  $("#approvals").innerHTML = items.map((a) => {
    const canDecide = a.status === "pending";
    const canExec = a.status === "approved";
    const canUndo = a.status === "executed";
    return `<tr>
      <td class="mono">${esc(a.id)}</td>
      <td>${esc(a.title)}<div class="muted">${esc(a.action)}</div></td>
      <td>${esc(a.risk)}</td>
      <td>${badge(a.status)}<div class="muted">${esc(a.note || "")}</div></td>
      <td class="mono">${fmt(a.expires_at)}</td>
      <td><div class="row-actions">
        ${canDecide ? `<button class="btn ghost" data-a="approve" data-id="${esc(a.id)}">批准</button>
        <button class="btn ghost danger" data-a="reject" data-id="${esc(a.id)}">拒绝</button>` : ""}
        ${canExec ? `<button class="btn ghost" data-a="execute" data-id="${esc(a.id)}">执行</button>` : ""}
        ${canUndo ? `<button class="btn ghost danger" data-a="undo" data-id="${esc(a.id)}">撤销</button>` : ""}
        <button class="btn ghost" data-a="detail" data-id="${esc(a.id)}">详情</button>
      </div></td></tr>`;
  }).join("") || `<tr><td colspan="6" class="muted">暂无审批</td></tr>`;

  $("#approvals").querySelectorAll("button").forEach((b) => {
    b.onclick = async () => {
      const id = b.dataset.id;
      const a = approvals.find((x) => x.id === id);
      if (b.dataset.a === "detail") {
        $("#approval-detail").textContent = JSON.stringify(a, null, 2);
        return;
      }
      if (b.dataset.a === "approve" || b.dataset.a === "reject") {
        await api(`/api/approvals/${id}/decide`, {
          method: "POST", body: JSON.stringify({ decision: b.dataset.a }),
        });
      } else {
        await api(`/api/approvals/${id}/${b.dataset.a}`, { method: "POST", body: "{}" });
      }
      await loadAll();
    };
  });
}

function renderAudit(items) {
  $("#audit").innerHTML = items.map((r) => `<tr>
    <td>${r.id}</td>
    <td class="mono">${fmt(r.at)}</td>
    <td>${esc(r.actor)}</td>
    <td>${esc(r.action)}</td>
    <td class="mono">${esc(r.target)}</td>
    <td class="mono">${esc(r.approval_id || "")}</td>
    <td class="mono">${esc((r.hash || "").slice(0, 10))}…</td></tr>`).join("")
    || `<tr><td colspan="7" class="muted">暂无审计</td></tr>`;
}

function renderEvents(items, dead) {
  $("#events").innerHTML = items.map((e) => `<tr>
    <td>${e.id}</td><td class="mono">${esc(e.type)}</td>
    <td class="mono">${esc(e.key)}</td><td>${esc(e.source)}</td>
    <td class="mono">${fmt(e.received_at)}</td>
    <td>${esc(e.note || "")}</td></tr>`).join("")
    || `<tr><td colspan="6" class="muted">暂无事件</td></tr>`;
  $("#dead").innerHTML = dead.map((d) => `<tr>
    <td>${d.id}</td><td>${d.job_id}</td>
    <td>${esc(d.reason)}</td><td class="mono">${fmt(d.created_at)}</td></tr>`).join("")
    || `<tr><td colspan="4" class="muted">暂无死信</td></tr>`;
}

document.querySelectorAll(".tab").forEach((t) => {
  t.onclick = () => {
    document.querySelectorAll(".tab").forEach((x) => x.classList.remove("active"));
    document.querySelectorAll(".panel").forEach((p) => p.classList.add("hidden"));
    t.classList.add("active");
    document.querySelector(`[data-panel="${t.dataset.tab}"]`).classList.remove("hidden");
    currentTab = t.dataset.tab;
  };
});

$("#btn-refresh").onclick = () => loadAll();
$("#btn-verify").onclick = async () => {
  const r = await api("/api/audit/verify");
  $("#audit-verify").textContent = r.ok
    ? `链完整 · 校验 ${r.checked} 条`
    : `链断裂于 #${r.broken_at}（已校验 ${r.checked} 条）`;
};
$("#btn-publish").onclick = async () => {
  const type = $("#e-type").value.trim();
  if (!type) return alert("请填事件 type");
  const r = await api("/api/events/publish", {
    method: "POST",
    body: JSON.stringify({ type, key: $("#e-key").value.trim(), source: "console",
      payload: {} }),
  });
  if (!r.ok) alert(r.error || "发布失败");
  await loadAll();
};
$("#btn-add-job").onclick = async () => {
  const name = $("#j-name").value.trim();
  const sched = $("#j-sched").value.trim();
  const url = $("#j-url").value.trim();
  if (!name || !sched) return alert("名称与周期必填");
  const isCron = sched.split(" ").length >= 5;
  const r = await api("/api/jobs", {
    method: "POST",
    body: JSON.stringify({ name, type: isCron ? "cron" : "interval",
      schedule: sched, target_url: url, enabled: false, risk: "L2" }),
  });
  if (!r.ok) return alert(r.error || "新增失败");
  $("#j-name").value = $("#j-sched").value = $("#j-url").value = "";
  await loadAll();
};

loadAll().catch((e) => alert(String(e)));
