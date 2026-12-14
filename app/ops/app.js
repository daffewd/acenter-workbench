'use strict';

const $ = (id) => document.getElementById(id);
const esc = (s) => String(s == null ? '' : s)
  .replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;')
  .replace(/"/g, '&quot;');

let LAST = null;
let TIMER = null;

function sizeText(n) {
  const v = Number(n);
  if (!isFinite(v) || v <= 0) return '0 B';
  if (v < 1024) return v + ' B';
  if (v < 1024 * 1024) return (v / 1024).toFixed(1) + ' KB';
  if (v < 1024 * 1024 * 1024) return (v / 1024 / 1024).toFixed(1) + ' MB';
  return (v / 1024 / 1024 / 1024).toFixed(2) + ' GB';
}

function timeText(s) {
  if (!s) return '—';
  return String(s).replace('T', ' ').replace('+08:00', '');
}

async function getJSON(url, opt) {
  const res = await fetch(url, opt);
  const data = await res.json().catch(() => ({ ok: false, error: 'HTTP ' + res.status }));
  return data;
}

function tabSwitch(name) {
  document.querySelectorAll('.tab').forEach((b) => b.classList.toggle('on', b.dataset.tab === name));
  ['apps', 'services', 'scheduler', 'backup'].forEach((k) => {
    const el = $('tab-' + k);
    if (el) el.hidden = k !== name;
  });
  if (name === 'backup') {
    loadBackups();
    loadOffsite();
  }
}

// ---------------------------------------------------------------- 渲染
function renderKpi(d) {
  const apps = d.apps || {};
  $('kpi-apps').textContent = (apps.up || 0) + '/' + (apps.total || 0);
  const down = (apps.list || []).filter((a) => a.enabled && a.autostart && !a.up);
  $('kpi-apps-sub').textContent = down.length
    ? '未监听 ' + down.length + ' 个（自启动）'
    : '自启动全部在线';

  const svcs = d.services || {};
  const names = Object.keys(svcs);
  const okN = names.filter((k) => svcs[k].ok).length;
  $('kpi-services').textContent = okN + '/' + names.length;
  $('kpi-services-sub').textContent = names.filter((k) => !svcs[k].ok).join('、') || '全部可用';

  const sc = d.scheduler || {};
  $('kpi-jobs').textContent = sc.jobs || 0;
  $('kpi-jobs-sub').textContent = '待审批 ' + (sc.pending_approvals || 0) +
    ' · 死信 ' + (sc.dead_letters || 0);

  const bk = d.backup || {};
  $('kpi-backup').textContent = bk.count || 0;
  const latest = bk.latest;
  $('kpi-backup-sub').textContent = latest
    ? (latest.ok ? '最近成功' : '最近失败') + ' · ' + timeText(latest.created_at) + ' · ' + sizeText(bk.size)
    : '尚无备份';
}

function renderWarnings(d) {
  const box = $('warnings');
  const list = d.warnings || [];
  if (!list.length) {
    box.innerHTML = '<div class="empty">暂无异常，所有检查通过。</div>';
    return;
  }
  box.innerHTML = list.map((w) => {
    const bad = /失败|不可用|断裂|死信|0 条/.test(w);
    return '<div class="warn-row' + (bad ? ' bad' : '') + '"><span class="bar"></span><div>' +
      esc(w) + '</div></div>';
  }).join('');
}

function renderApps(d) {
  const rows = (d.apps && d.apps.list) || [];
  $('apps').innerHTML = rows.map((a) => {
    const state = a.up
      ? '<span class="dot-state s-ok"></span>在线'
      : '<span class="dot-state ' + (a.enabled ? 's-err' : 's-idle') + '"></span>' +
        (a.enabled ? '未监听' : '已禁用');
    const url = a.url
      ? '<a class="mono" href="' + esc(a.url) + '" target="_blank" rel="noopener">' + esc(a.url) + '</a>'
      : '<span class="mono">—</span>';
    return '<tr><td>' + esc(a.name || a.id) + '</td><td class="mono">' +
      (a.port == null ? '—' : esc(a.port)) + '</td><td>' + state + '</td><td>' +
      (a.autostart ? '是' : '否') + '</td><td>' + url + '</td></tr>';
  }).join('') || '<tr><td colspan="5" class="empty">无应用</td></tr>';
}

function serviceDetail(name, svc) {
  const data = svc.data || {};
  if (name === 'agent') {
    const llm = data.llm;
    const model = llm && typeof llm === 'object' ? (llm.model || llm.provider || '') : (llm || '');
    return '会话 ' + (data.sessions == null ? '—' : data.sessions) +
      (model ? ' · 模型 ' + esc(model) : '');
  }
  if (name === 'scheduler') {
    return '任务 ' + (data.jobs == null ? '—' : data.jobs) +
      ' · 待审批 ' + (data.pending_approvals == null ? '—' : data.pending_approvals);
  }
  if (name === 'datahub') {
    return data.catalog_count == null ? '只读网关' :
      '指标 ' + data.catalog_count + ' · 可用 ' + (data.metrics_ok || 0);
  }
  if (name === 'ingest') {
    const st = data.stats || {};
    return '今日 ' + (st.items_today == null ? '—' : st.items_today) +
      ' 条 · 事件簇 ' + (st.clusters == null ? '—' : st.clusters);
  }
  return data.time ? esc(timeText(data.time)) : '—';
}

function renderServices(d) {
  const svcs = d.services || {};
  const names = ['datahub', 'agent', 'scheduler', 'ingest'];
  $('services').innerHTML = names.map((name) => {
    const svc = svcs[name] || { ok: false, error: '未探测' };
    const state = svc.ok
      ? '<span class="dot-state s-ok"></span>可用'
      : '<span class="dot-state s-err"></span>不可用';
    return '<tr><td>' + esc(name) + '</td><td>' + state + '</td><td class="mono">' +
      (svc.ms == null ? '—' : svc.ms + ' ms') + '</td><td>' +
      (svc.ok ? serviceDetail(name, svc) : '<span class="err">' + esc(svc.error || '') + '</span>') +
      '</td></tr>';
  }).join('');

  const ing = d.ingest || {};
  const bad = ing.bad_sources || [];
  if (!ing.ok) {
    $('connectors').innerHTML = '<div class="empty">采集服务不可用：' + esc(ing.error || '') + '</div>';
    return;
  }
  const st = ing.stats || {};
  const head = '<div class="meta" style="padding:6px 0 10px">今日 ' + esc(st.items_today || 0) +
    ' 条 · 累计 ' + esc(st.items_total || 0) + ' 条 · 事件簇 ' + esc(st.clusters || 0) +
    ' · 失败连接器 ' + bad.length + '</div>';
  const rows = bad.map((s) => '<div class="warn-row bad"><span class="bar"></span><div>' +
    esc(s.label || s.source) + '<div class="meta">' + esc(s.error || '') + '</div></div></div>').join('');
  $('connectors').innerHTML = head + (rows || '<div class="empty">所有连接器最近一轮正常。</div>');
}

function renderRequests(d) {
  const r = d.requests || {};
  const box = $('requests');
  if (!r.ok) {
    box.innerHTML = '<div class="empty">主进程请求观测不可用：' + esc(r.error || '') + '</div>';
    return;
  }
  if (!r.total) {
    box.innerHTML = '<div class="empty">近 5 分钟暂无请求记录。</div>';
    return;
  }
  const head = '<div class="meta" style="padding:6px 0 10px">请求 ' + esc(r.total) +
    ' · ' + esc(r.rps) + ' req/s · 平均 ' + esc(r.avg_ms) + ' ms · P50 ' + esc(r.p50_ms) +
    ' ms · P95 ' + esc(r.p95_ms) + ' ms · 慢请求 ' + esc(r.slow) +
    ' · 4xx ' + esc(r.s4xx) + ' · 5xx ' + esc(r.s5xx) + '</div>';
  const routes = (r.top_routes || []).map((t) => {
    const bad = t.errors > 0;
    return '<div class="warn-row' + (bad ? ' bad' : '') + '"><span class="bar"></span><div>' +
      '<div class="mono">' + esc(t.method) + ' ' + esc(t.route) + '</div>' +
      '<div class="meta">' + esc(t.count) + ' 次 · 平均 ' + esc(t.avg_ms) + ' ms · P95 ' +
      esc(t.p95_ms) + ' ms · 最慢 ' + esc(t.max_ms) + ' ms' +
      (bad ? ' · 错误 ' + esc(t.errors) : '') + '</div></div></div>';
  }).join('');
  const slow = (r.slowest || []).filter((s) => s.ms >= 200).slice(0, 4).map((s) =>
    '<div class="warn-row bad"><span class="bar"></span><div>' +
    esc(s.method) + ' ' + esc(s.route) +
    '<div class="meta">' + esc(s.ms) + ' ms · HTTP ' + esc(s.status) + ' · ' +
    esc(s.ago_seconds) + ' 秒前</div></div></div>').join('');
  box.innerHTML = head + (routes || '') + slow;
}

function renderScheduler(d) {
  const sc = d.scheduler || {};
  const jobs = sc.jobs_preview || [];
  $('jobs').innerHTML = jobs.map((j) => {
    const bad = j.last_status && !['ok', 'skipped'].includes(j.last_status);
    return '<tr><td class="mono">' + esc(j.id) + '</td><td>' + esc(j.name) + '</td><td>' +
      esc(j.type) + '</td><td class="mono">' + esc(j.schedule || '—') + '</td><td>' +
      (j.enabled ? '是' : '否') + '</td><td class="mono">' + esc(timeText(j.next_run_at)) +
      '</td><td>' + (j.last_status
        ? '<span class="badge ' + (bad ? 'bad' : 'ok') + '">' + esc(j.last_status) + '</span>'
        : '<span class="muted">—</span>') + '</td></tr>';
  }).join('') || '<tr><td colspan="7" class="empty">无任务</td></tr>';

  const runs = sc.recent_runs || [];
  $('runs').innerHTML = runs.map((r) => {
    const bad = r.status && !['ok', 'skipped'].includes(r.status);
    return '<tr><td class="mono">' + esc(r.job_id) + '</td><td class="mono">' +
      esc(timeText(r.started_at)) + '</td><td><span class="badge ' + (bad ? 'bad' : 'ok') + '">' +
      esc(r.status || '—') + '</span></td><td class="mono">' + esc(r.http_status == null ? '—' : r.http_status) +
      '</td><td class="err">' + esc(r.error || '') + '</td></tr>';
  }).join('') || '<tr><td colspan="5" class="empty">暂无运行记录</td></tr>';

  const audit = sc.audit || {};
  if (!sc.ok) {
    $('audit').innerHTML = '<div class="empty">调度服务不可用：' +
      esc((sc.errors || []).join('；') || '未知错误') + '</div>';
    return;
  }
  const ok = audit.ok;
  $('audit').innerHTML =
    '<div class="meta" style="padding:6px 0 10px">' +
    '<span class="badge ' + (ok ? 'ok' : 'bad') + '">' + (ok ? '审计链完整' : '审计链断裂') + '</span>' +
    ' 校验 ' + esc(audit.checked == null ? '—' : audit.checked) + ' 条' +
    (audit.head ? ' · 头部 ' + esc(String(audit.head).slice(0, 16)) : '') +
    (audit.broken_at ? ' · 断裂于 ' + esc(audit.broken_at) : '') + '</div>' +
    '<div class="meta">死信 ' + esc(sc.dead_letters || 0) + ' 条 · 任务 ' + esc(sc.jobs || 0) + ' 个</div>';
}

function renderBackups(items, size) {
  $('backup-info').textContent = '共 ' + items.length + ' 代备份 · 占用 ' + sizeText(size);
  $('backups').innerHTML = items.map((b) => {
    const auto = b.verified === true
      ? '<span class="badge ok">自动校验通过</span>'
      : b.verified === false
        ? '<span class="badge bad">自动校验失败</span>'
        : '<span class="badge warn">未自动校验</span>';
    const state = auto + (b.ok
      ? ''
      : ' <span class="badge bad">' + esc((b.errors || ['异常'])[0]) + '</span>');
    const skipped = (b.skipped || []).length;
    return '<tr><td class="mono">' + esc(b.id) + '</td><td class="mono">' +
      esc(timeText(b.created_at)) + '</td><td>' + esc(b.dbs == null ? '—' : b.dbs) +
      (skipped ? ' <span class="badge warn">跳过 ' + skipped + '</span>' : '') +
      '</td><td class="mono">' + sizeText(b.size) + '</td><td>' + state + '</td>' +
      '<td><button class="link-btn" data-act="verify" data-id="' + esc(b.id) + '">校验</button>' +
      '<button class="link-btn" data-act="drill" data-id="' + esc(b.id) + '">恢复演练</button></td></tr>';
  }).join('') || '<tr><td colspan="6" class="empty">暂无备份</td></tr>';
}

function renderOffsite(d) {
  const cfg = d.config || {};
  const items = d.items || [];
  const keyName = String(d.key_path || '').split(/[\\/]/).pop() || 'offsite.key';
  $('offsite-info').textContent = (cfg.enabled ? '已开启' : '已关闭') +
    ' · ' + (cfg.sync_dir ? '同步目录 ' + cfg.sync_dir : '仅本地加密归档') +
    ' · 密钥 ' + keyName;
  $('offsite').innerHTML = items.map((a) => {
    const v = a.verified === true
      ? '<span class="badge ok">解密校验通过</span>'
      : a.verified === false
        ? '<span class="badge bad">解密校验失败</span>'
        : '<span class="badge warn">未校验</span>';
    const sy = cfg.sync_dir
      ? ((a.sync && a.sync.ok)
        ? '<span class="badge ok">已同步</span>'
        : '<span class="badge bad">同步失败</span>')
      : '';
    return '<div class="item"><div class="head">' + v + ' ' + sy +
      '<div style="flex:1"><div class="title mono">' + esc(a.file) + '</div>' +
      '<div class="meta">' + esc(timeText(a.created_at)) + ' · ' + sizeText(a.bytes) +
      ' · 源备份 ' + esc((a.source && a.source.id) || '—') + '</div></div>' +
      '<button class="link-btn" data-oact="verify" data-name="' + esc(a.file) + '">校验</button>' +
      '<a class="link-btn" href="/api/ops/backup/offsite/download?name=' +
      encodeURIComponent(a.file) + '">下载</a></div></div>';
  }).join('') || '<div class="empty">暂无加密归档，备份后会自动生成。</div>';
}

function renderVerifyResult(title, data) {
  const box = $('verify');
  if (!data) {
    box.innerHTML = '<div class="empty">' + esc(title) + '</div>';
    return;
  }
  if (data.error) {
    box.innerHTML = '<div class="empty err">' + esc(title) + '：' + esc(data.error) + '</div>';
    return;
  }
  const rows = (data.results || []).map((r) => {
    const ok = r.ok;
    const extra = r.note || (r.error || '');
    const lines = 'integrity ' + esc(r.integrity || '—') +
      (r.rows == null ? '' : ' · 行数 ' + r.rows) +
      (r.live_rows == null ? '' : ' · 当前库 ' + r.live_rows) +
      (extra ? ' · ' + esc(extra) : '');
    return '<div class="item"><div class="head"><span class="badge ' + (ok ? 'ok' : 'bad') + '">' +
      (ok ? '通过' : '失败') + '</span><div><div class="title">' + esc(r.path) +
      '</div><div class="meta">' + lines + '</div></div></div></div>';
  }).join('');
  box.innerHTML = '<div class="result">' + esc(title) + '：' + esc(data.id || '') +
    ' · 检查 ' + esc(data.checked || 0) + ' 个库 · ' + (data.ok ? '全部通过' : '存在失败项') +
    '</div>' + (rows || '<div class="empty">无数据库记录</div>');
}

// ---------------------------------------------------------------- 载入
async function loadOverview() {
  try {
    const d = await getJSON('/api/ops/overview');
    if (!d.ok) throw new Error(d.error || '概览失败');
    LAST = d;
    renderKpi(d);
    renderWarnings(d);
    renderApps(d);
    renderServices(d);
    renderRequests(d);
    renderScheduler(d);
    $('last-refresh').textContent = '更新于 ' + timeText(d.at) +
      ' · 运行 ' + Math.floor((d.uptime_seconds || 0) / 60) + ' 分';
  } catch (err) {
    $('last-refresh').textContent = '载入失败：' + err.message;
  }
}

async function loadBackups() {
  try {
    const d = await getJSON('/api/ops/backups?limit=24');
    renderBackups(d.items || [], d.size || 0);
  } catch (err) {
    $('backups').innerHTML = '<tr><td colspan="6" class="empty">载入失败：' +
      esc(err.message) + '</td></tr>';
  }
}

async function loadOffsite() {
  try {
    const d = await getJSON('/api/ops/backup/offsite');
    renderOffsite(d.ok ? d : { config: {}, items: [], key_path: '' });
  } catch (err) {
    $('offsite').innerHTML = '<div class="empty">载入失败：' + esc(err.message) + '</div>';
  }
}

async function createOffsite(btn) {
  const old = btn.textContent;
  btn.disabled = true;
  btn.textContent = '生成中…';
  try {
    const d = await getJSON('/api/ops/backup/offsite', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({})
    });
    if (d.ok) {
      const sync = (d.archive.sync && d.archive.sync.ok)
        ? '已复制到 ' + d.archive.sync.dir
        : (d.archive.sync && d.archive.sync.error) || '未配置同步目录';
      renderVerifyResult('加密归档已生成', {
        ok: true, id: d.archive.file, checked: 1,
        results: [{ path: d.archive.file, ok: true, integrity: 'AES-256-GCM',
          rows: null, note: sizeText(d.archive.bytes) + ' · ' + sync }]
      });
    } else {
      renderVerifyResult('加密归档失败', { error: d.error || '未知错误' });
    }
    await loadOffsite();
  } catch (err) {
    renderVerifyResult('加密归档失败', { error: err.message });
  } finally {
    btn.textContent = old;
    btn.disabled = false;
  }
}

async function offsiteAction(name) {
  renderVerifyResult('归档校验 ' + name + ' 执行中…', null);
  try {
    const d = await getJSON('/api/ops/backup/offsite/verify', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ name })
    });
    renderVerifyResult('归档校验 ' + name, {
      ok: !!d.ok, id: d.file || name, checked: 1,
      results: [{ path: d.file || name, ok: !!d.ok,
        integrity: d.ok ? '解密 + zip 校验通过' : '失败',
        rows: null,
        note: d.error || ('条目 ' + (d.entries || 0) + ' · 内部备份 ' +
          ((d.manifest && d.manifest.id) || '—')) }]
    });
    await loadOffsite();
  } catch (err) {
    renderVerifyResult('归档校验失败', { error: err.message });
  }
}

async function runBackup(btn) {
  const buttons = [$('btn-backup'), $('btn-backup-2')];
  buttons.forEach((b) => { b.disabled = true; });
  const old = btn.textContent;
  btn.textContent = '备份中…';
  try {
    const d = await getJSON('/api/ops/backup/run', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ label: 'manual' })
    });
    const m = d.manifest;
    if (m) {
      const vr = (m.verify_summary && m.verify_summary.results) || [];
      const good = m.ok !== false && m.verified !== false;
      renderVerifyResult(m.verified === false ? '备份完成，但自动校验未通过'
        : (good ? '备份完成' : '备份失败'), {
        ok: good,
        id: m.id,
        checked: vr.length || (m.dbs || []).length,
        results: vr.length ? vr : (m.dbs || []).map((r) => ({
          path: r.path, ok: r.ok, integrity: r.integrity,
          rows: (r.tables || []).reduce((a, t) => a + Math.max(0, t.rows || 0), 0),
          error: r.ok ? '' : '完整性校验失败'
        }))
      });
    } else {
      renderVerifyResult('备份失败', { error: d.error || '未知错误' });
    }
    await Promise.all([loadBackups(), loadOverview()]);
  } catch (err) {
    renderVerifyResult('备份失败', { error: err.message });
  } finally {
    btn.textContent = old;
    buttons.forEach((b) => { b.disabled = false; });
  }
}

async function backupAction(act, id) {
  const url = act === 'verify' ? '/api/ops/backup/verify' : '/api/ops/backup/restore_drill';
  const title = act === 'verify' ? '校验 ' + id : '恢复演练 ' + id;
  renderVerifyResult(title + ' 执行中…', null);
  try {
    const d = await getJSON(url, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ id })
    });
    renderVerifyResult(title, d);
  } catch (err) {
    renderVerifyResult(title, { error: err.message });
  }
}

// ---------------------------------------------------------------- 绑定
document.addEventListener('click', (ev) => {
  const tab = ev.target.closest('.tab');
  if (tab) return tabSwitch(tab.dataset.tab);
  const oact = ev.target.closest('[data-oact]');
  if (oact) return offsiteAction(oact.dataset.name);
  const act = ev.target.closest('[data-act]');
  if (act) return backupAction(act.dataset.act, act.dataset.id);
});

$('btn-refresh').addEventListener('click', () => {
  loadOverview();
  loadBackups();
  loadOffsite();
});
$('btn-backup').addEventListener('click', (ev) => runBackup(ev.currentTarget));
$('btn-backup-2').addEventListener('click', (ev) => runBackup(ev.currentTarget));
$('btn-offsite').addEventListener('click', (ev) => createOffsite(ev.currentTarget));

loadOverview().then(() => { loadBackups(); loadOffsite(); });
TIMER = setInterval(() => { loadOverview(); }, 30000);
window.addEventListener('beforeunload', () => { if (TIMER) clearInterval(TIMER); });
