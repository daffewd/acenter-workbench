/* DataHub 控制台：目录 / 状态 / 读取结果 */
const $ = (s) => document.querySelector(s);

let catalog = [];
let health = null;

async function api(path, opts) {
  const r = await fetch(path, opts);
  if (!r.ok) throw new Error(r.status + " " + r.statusText);
  return r.json();
}

function esc(s) {
  return String(s == null ? "" : s).replace(/&/g, "&amp;").replace(/</g, "&lt;");
}

function renderCards() {
  const metrics = health ? health.adapters : [];
  const ok = metrics.filter((m) => m.ok).length;
  const failed = metrics.filter((m) => m.last_error).length;
  const cache = (health && health.cache) || {};
  const cards = [
    { label: "指标总数", value: catalog.length, sub: "catalog.json" },
    { label: "可用", value: ok, sub: failed ? failed + " 个最近失败" : "全部无错误" },
    { label: "缓存命中", value: (cache.hits || 0) + " / " + ((cache.hits || 0) + (cache.misses || 0)), sub: "条目 " + (cache.entries || 0) },
    { label: "运行时长", value: fmtDur(health ? health.uptime_seconds : 0), sub: "127.0.0.1:58023" },
  ];
  $("#cards").innerHTML = cards.map((c) =>
    `<div class="card"><div class="label">${c.label}</div>
     <div class="value">${esc(c.value)}</div><div class="sub">${esc(c.sub)}</div></div>`).join("");
}

function fmtDur(sec) {
  sec = Number(sec || 0);
  if (sec < 60) return sec + "s";
  if (sec < 3600) return Math.floor(sec / 60) + "m";
  return Math.floor(sec / 3600) + "h" + Math.floor((sec % 3600) / 60) + "m";
}

function renderTable() {
  const states = {};
  (health ? health.adapters : []).forEach((m) => { states[m.metric] = m; });
  $("#rows").innerHTML = catalog.map((m) => {
    const s = states[m.name] || {};
    const cls = !s.calls ? "s-idle" : (s.last_error ? "s-err" : "s-ok");
    const last = !s.calls ? "未读取" : (s.last_ms == null ? "—" : s.last_ms + "ms");
    return `<tr>
      <td class="name"><span class="dot-state ${cls}"></span>${esc(m.name)}</td>
      <td class="desc">${esc(m.desc || "")}</td>
      <td>${esc(m.source)}</td>
      <td>${esc(m.ttl)}s</td>
      <td><span class="badge">${esc(m.risk)}</span></td>
      <td>${esc(last)}</td>
      <td><button class="btn ghost" data-metric="${esc(m.name)}">读取</button></td>
    </tr>`;
  }).join("");
  $("#rows").querySelectorAll("button[data-metric]").forEach((b) => {
    b.onclick = () => readMetric(b.dataset.metric);
  });
}

async function readMetric(name, fresh) {
  show({ loading: true, metric: name });
  try {
    const d = await api("/api/data/metric/" + encodeURIComponent(name) + (fresh ? "?fresh=1" : ""));
    show(d);
  } catch (e) {
    show({ ok: false, error: String(e), metric: name });
  }
  loadHealth();
}

async function batchAll() {
  const names = catalog.slice(0, 10).map((m) => m.name);
  show({ loading: true, batch: names });
  try {
    const d = await api("/api/data/batch", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ metrics: names, days: 30, fresh: true }),
    });
    show(d);
    $("#result-meta").textContent =
      `批量 ${d.summary.requested} 项 · 成功 ${d.summary.ok} · 失败 ${d.summary.failed}`;
  } catch (e) {
    show({ ok: false, error: String(e) });
  }
  loadHealth();
}

function show(obj) {
  $("#result").textContent = JSON.stringify(obj, null, 2);
  $("#result-meta").textContent = obj && obj.metric ? "指标 " + obj.metric : "批量 / 状态结果";
}

async function loadHealth() {
  health = await api("/api/data/health");
  $("#updated").textContent = "更新 " + new Date().toLocaleTimeString();
  renderCards();
  renderTable();
}

async function boot() {
  const d = await api("/api/data/catalog");
  catalog = d.metrics || [];
  await loadHealth();
  $("#btn-refresh").onclick = () => loadHealth();
  $("#btn-batch").onclick = () => batchAll();
}

boot().catch((e) => show({ ok: false, error: String(e) }));
