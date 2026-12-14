'use strict';

/**
 * tasks.js — 定时任务 tab
 * 展示数据拉取定时任务状态、数据新鲜度概览，支持一键补齐缺失数据。
 */

import { apiGet, apiPost } from './api.js';
import { showToast } from './utils.js';
import { confirmAction, renderStaleBanner } from './ui.js';

let _tasksTimer = null;
let _tasksRendered = false;

const STATUS_META = {
  ok:    { cls: 'ok',   icon: '✓', text: '正常' },
  fail:  { cls: 'fail', icon: '✗', text: '失败' },
  running: { cls: 'doing', icon: '⏳', text: '运行中' },
  skipped_weekend: { cls: 'idle', icon: '—', text: '周末跳过' },
  skipped_holiday: { cls: 'idle', icon: '—', text: '假期跳过' },
  skipped_already_today: { cls: 'idle', icon: '—', text: '今日已完成' },
  skipped_session_open: { cls: 'idle', icon: '—', text: '美收盘后再生成' },
  disabled: { cls: 'idle', icon: '—', text: '未启用' },
};

function statusMeta(s) {
  return STATUS_META[s] || { cls: 'idle', icon: '—', text: s || '待执行' };
}

/** 初始化定时任务视图（首次渲染 shell，之后仅刷新数据）。 */
export function initTasksView() {
  if (!_tasksRendered) {
    _tasksRendered = true;
    renderShell();
  }
  refreshTasks();
  if (_tasksTimer) clearInterval(_tasksTimer);
  _tasksTimer = setInterval(pollTasks, 5000);
}

/** 停止轮询（切走视图时由 switchFeature 调用）。 */
export function stopTasksPolling() {
  if (_tasksTimer) { clearInterval(_tasksTimer); _tasksTimer = null; }
}

/** 骨架屏占位：n 张任务卡片。 */
function _skeletonCards(n) {
  return Array.from({ length: n }, () => `
    <div class="panel task-job-card">
      <div style="display:flex;gap:10px;align-items:center;">
        <div class="skeleton" style="width:120px;height:16px;"></div>
        <div class="skeleton" style="width:70px;height:14px;"></div>
      </div>
      <div class="skeleton-lines" style="padding:8px 0 0;">
        <div class="skeleton" style="width:70%;height:12px;"></div>
        <div class="skeleton" style="width:45%;height:12px;"></div>
      </div>
    </div>`).join('');
}

function renderShell() {
  const el = document.getElementById('view-tasks');
  if (!el) return;
  el.innerHTML = `
    <div class="agent-toolbar">
      <span class="agent-title">⏰ 定时任务</span>
      <span class="hint-badge">数据自动拉取调度 · 缺口补齐 · 执行历史</span>
      <span id="tasks-ts" class="hint-badge" style="margin-left:auto;"></span>
    </div>
    <div id="tasks-stale" class="stale-banner"></div>
    <div id="tasks-timeline" class="panel task-timeline-panel"></div>
    <div id="tasks-jobs" class="tasks-jobs">${_skeletonCards(3)}</div>
    <div id="tasks-data" class="panel tasks-data-panel"></div>
    <div id="tasks-repair-progress" class="agent-progress" style="display:none;">
      <div class="panel-header">
        <span>🔄 补数进度</span>
        <span id="tasks-repair-meta" class="hint-badge"></span>
        <button class="btn-sm" style="margin-left:auto;" onclick="cancelTasksRepair()">✕ 取消</button>
      </div>
      <div class="tasks-progress-bar"><div id="tasks-repair-bar" class="tasks-progress-fill"></div></div>
      <ul class="agent-steps" id="tasks-repair-steps"></ul>
    </div>
    <div id="tasks-settings" class="panel tasks-settings-panel"></div>
    <div id="tasks-history" class="panel tasks-history-panel"></div>
  `;
  loadTaskSettings();
}

async function refreshTasks() {
  const el = document.getElementById('view-tasks');
  if (!el || el.style.display === 'none') { stopTasksPolling(); return; }
  let data;
  try {
    data = await apiGet('/api/tasks/overview');
  } catch (e) {
    const jobs = document.getElementById('tasks-jobs');
    if (jobs) jobs.innerHTML = `<div class="gold-error">⚠ 加载失败：${e.message}</div>`;
    return;
  }
  renderTimeline(data.jobs || []);
  renderJobs(data.jobs || []);
  renderDataStatus(data.data_status || {});
  renderRepairProgress(data.qfq_job || {});
  renderHistory();
  // 数据过期提示：qfq 最新日期落后于今天（工作日）则提醒
  renderStaleBanner('tasks-stale', data.data_status?.qfq_max_date || '', repairTasksData);
  const ts = document.getElementById('tasks-ts');
  if (ts) ts.textContent = '更新于 ' + new Date().toLocaleTimeString('zh-CN', { hour12: false });
}

async function pollTasks() {
  const el = document.getElementById('view-tasks');
  if (!el || el.style.display === 'none') { stopTasksPolling(); return; }
  refreshTasks();
}

/** 当日时间线：快照 → 日K增量 → 涨停预测（一眼看懂今天跑到哪了）。 */
function renderTimeline(jobs) {
  const el = document.getElementById('tasks-timeline');
  if (!el) return;
  const today = new Date().toISOString().slice(0, 10);
  const byId = {};
  (jobs || []).forEach(j => { byId[j.id] = j; });
  const nodes = [
    { id: 'daily_snapshot',      icon: '📦', fallbackTime: '15:35' },
    { id: 'qfq_daily_refresh',   icon: '📈', fallbackTime: '16:30' },
    { id: 'predictor_generate',  icon: '🔮', fallbackTime: '拉完后' },
    { id: 'predictor_verify',    icon: '🎯', fallbackTime: '18:00' },
  ].map(n => {
    const j = byId[n.id] || {};
    let cls = 'idle', dot = '·';
    if (j.last_status === 'running') { cls = 'doing'; dot = '⏳'; }
    else if (j.last_run && String(j.last_run).slice(0, 10) === today) {
      if (j.last_status === 'ok') { cls = 'done'; dot = '✓'; }
      else if (j.last_status === 'fail') { cls = 'fail'; dot = '✗'; }
      else { cls = 'done'; dot = '✓'; }
    }
    const time = (j.schedule || n.fallbackTime).replace('日K拉完后自动', '拉完后自动');
    return `<div class="task-tl-node ${cls}">
      <div class="task-tl-dot">${dot}</div>
      <div class="task-tl-name">${n.icon} ${j.name || n.id}</div>
      <div class="task-tl-time">${time}</div>
    </div>`;
  });
  el.innerHTML = `<div class="panel-header"><span>🗓 今日数据链</span>
    <span class="hint-badge" style="margin-left:auto;">${today}</span></div>
    <div class="task-timeline">${nodes.join('')}</div>`;
}

function renderJobs(jobs) {
  const wrap = document.getElementById('tasks-jobs');
  if (!wrap) return;
  wrap.innerHTML = jobs.map(j => {
    const st = statusMeta(j.last_status);
    return `
      <div class="panel task-job-card">
        <div class="task-job-head">
          <span class="task-job-name">📅 ${j.name}</span>
          <span class="hint-badge">${j.schedule}</span>
          <label class="task-switch" title="${j.enabled ? '点击禁用' : '点击启用'}">
            <input type="checkbox" ${j.enabled ? 'checked' : ''}
                   onchange="toggleTaskJob('${j.id}', this.checked)" />
            <span class="task-slider"></span>
          </label>
        </div>
        <div class="task-job-meta">
          <span class="task-st ${st.cls}">${st.icon} ${st.text}</span>
          ${j.next_run ? `<span>下次执行 ${String(j.next_run).replace('T', ' ').slice(0, 16)}</span>` : ''}
          ${j.last_run ? `<span>上次 ${String(j.last_run).replace('T', ' ').slice(0, 16)}</span>` : ''}
          ${j.last_message ? `<span class="task-job-msg">${j.last_message}</span>` : ''}
        </div>
        <div class="task-job-actions">
          <button class="btn-sm" onclick="runTaskJob('${j.id}')">▶ 立即执行</button>
        </div>
      </div>
    `;
  }).join('');
}

function renderDataStatus(ds) {
  const el = document.getElementById('tasks-data');
  if (!el) return;
  const fmt = s => s ? String(s).replace('T', ' ').slice(0, 10) : '—';
  el.innerHTML = `
    <div class="panel-header">
      <span>📊 数据新鲜度</span>
      <button class="btn-sm" style="margin-left:auto;" onclick="repairTasksData()">⬇ 拉取缺失数据</button>
    </div>
    <div class="task-stat-grid">
      <div class="task-stat">
        <span class="task-stat-label">日K线最新日期</span>
        <span class="task-stat-value">${fmt(ds.qfq_max_date)}</span>
      </div>
      <div class="task-stat">
        <span class="task-stat-label">日K线覆盖股票</span>
        <span class="task-stat-value">${ds.qfq_symbols != null ? ds.qfq_symbols.toLocaleString() : '—'}</span>
      </div>
      <div class="task-stat">
        <span class="task-stat-label">行情快照最新日期</span>
        <span class="task-stat-value">${fmt(ds.snapshot_max_date)}</span>
      </div>
      <div class="task-stat">
        <span class="task-stat-label">美股日K最新日期</span>
        <span class="task-stat-value">${fmt(ds.us_max_date)}</span>
      </div>
    </div>
  `;
}

function renderRepairProgress(job) {
  const wrap = document.getElementById('tasks-repair-progress');
  if (!wrap) return;
  if (!job.running && !job.started_at) { wrap.style.display = 'none'; return; }
  wrap.style.display = '';
  const pct = job.pct || 0;
  const bar = document.getElementById('tasks-repair-bar');
  if (bar) bar.style.width = pct + '%';
  const meta = document.getElementById('tasks-repair-meta');
  if (meta) {
    meta.textContent = job.running
      ? `${job.done || 0} / ${job.total || 0}（${pct}%）` +
        (job.eta_seconds ? ` · 剩余约 ${Math.round(job.eta_seconds / 60)} 分钟` : '')
      : (job.cancelled ? '已取消' : '已完成');
  }
  const steps = document.getElementById('tasks-repair-steps');
  if (steps) {
    const okN = job.ok || 0, skipN = job.skipped || 0, failN = job.failed || 0;
    steps.innerHTML = `
      <li class="agent-step done"><span class="agent-step-icon">✓</span>
        <span class="agent-step-label">成功 ${okN} · 跳过 ${skipN} · 失败 ${failN}${job.fetched ? ` · 拉取 ${job.fetched} 条` : ''}</span>
      </li>
      ${job.current && job.running ? `<li class="agent-step doing"><span class="agent-step-icon">⏳</span>
        <span class="agent-step-label">正在拉取 ${job.current}</span></li>` : ''}
      ${job.last_error ? `<li class="agent-step" style="color:var(--down);"><span class="agent-step-icon">✗</span>
        <span class="agent-step-label">${job.last_error}</span></li>` : ''}
    `;
  }
}

const JOB_LABEL = { daily_snapshot: '全A快照', qfq_daily_refresh: '日K增量', predictor_generate: '涨停预测', predictor_verify: '命中率验证',
  us_daily_sync: '美股同步', us_daily_watchdog: '美股看门狗', us_daily_backfill: '美股日K回填',
  us_predict: '美股动量预测', us_predict_verify: '美股预测验证' };
const HIST_STATUS_META = {
  ok:    { cls: 'ok',   text: '✓ 成功' },
  fail:  { cls: 'fail', text: '✗ 失败' },
  running: { cls: 'doing', text: '⏳ 运行中' },
  interrupted: { cls: 'fail', text: '⊘ 被中断' },
  cancelled: { cls: 'idle', text: '⊘ 已取消' },
};
let _histRuns = [];
let _histFilter = '';

/** 执行历史（随 5s 轮询一起刷新，失败静默）。支持按任务筛选 + 耗时占比条。 */
async function renderHistory() {
  const el = document.getElementById('tasks-history');
  if (!el) return;
  try {
    const r = await apiGet('/api/tasks/history?limit=30');
    _histRuns = (r && r.runs) || [];
  } catch (e) { /* 历史拉取失败不打扰主界面，保留旧数据 */ if (!_histRuns.length) return; }
  if (!_histRuns.length) {
    el.innerHTML = `<div class="panel-header"><span>🕘 执行历史</span></div>
      <div class="empty-guide">
        <div class="eg-icon">🕘</div>
        <div class="eg-title">还没有执行记录</div>
        <div class="eg-sub">定时任务运行后（每天 15:35 / 16:30 / 日K拉完后自动）会自动记录在这里；<br/>也可以手动触发一次试试。</div>
        <div class="eg-action"><button class="btn-sm" onclick="runTaskJob('daily_snapshot')">▶ 立即执行全A快照</button></div>
      </div>`;
    return;
  }
  const jobs = [...new Set(_histRuns.map(r => r.job_id))];
  const chip = (val, label) =>
    `<button class="chip ${_histFilter === val ? 'active' : ''}" onclick="_histFilterTo('${val}')">${label}</button>`;
  const durOf = r => (r.started_at && r.finished_at)
    ? Math.max(1, (new Date(r.finished_at) - new Date(r.started_at)) / 1000) : 0;
  const maxDur = Math.max(1, ..._histRuns.map(durOf));
  const runs = _histFilter ? _histRuns.filter(r => r.job_id === _histFilter) : _histRuns;
  el.innerHTML = `
    <div class="panel-header"><span>🕘 执行历史</span>
      <span class="hint-badge" style="margin-left:auto;">最近 ${_histRuns.length} 条</span></div>
    <div class="chip-row">${chip('', '全部')}${jobs.map(j => chip(j, JOB_LABEL[j] || j)).join('')}</div>
    <div class="task-history-table-wrap"><table class="task-history-table">
      <thead><tr><th>时间</th><th>任务</th><th>触发</th><th>状态</th><th>耗时</th><th>结果</th></tr></thead>
      <tbody>${runs.map(r => {
        const m = HIST_STATUS_META[r.status] || { cls: 'idle', text: r.status || '—' };
        const job = JOB_LABEL[r.job_id] || r.job_id;
        const trig = r.trigger === 'schedule' ? '⏰ 定时'
          : (String(r.trigger || '').startsWith('chain_') ? '🔗 链式' : '👤 手动');
        const dur = durOf(r);
        const durTxt = dur ? (dur >= 60 ? Math.round(dur / 60) + '分' + Math.round(dur % 60) + '秒' : Math.round(dur) + '秒') : '—';
        const w = Math.round(dur / maxDur * 100);
        const bar = dur ? `<span class="task-hist-durbar"><i style="width:${w}%"></i></span>` : '';
        const res = `${r.rows ? r.rows + ' 条' : ''}${r.rows ? ' · ' : ''}${r.message || ''}`;
        return `<tr>
          <td class="task-hist-time">${String(r.started_at || '').replace('T', ' ').slice(5, 16)}</td>
          <td>${job}</td><td>${trig}</td>
          <td><span class="task-st ${m.cls}">${m.text}</span></td>
          <td class="num">${durTxt}${bar}</td>
          <td class="task-hist-msg" title="${(r.message || '').replace(/"/g, '&quot;')}">${res || '—'}</td>
        </tr>`;
      }).join('')}</tbody>
    </table></div>`;
}

/** 执行历史筛选（window 供 chip onclick 调用）。 */
window._histFilterTo = function (val) {
  _histFilter = val;
  renderHistory();
};

/** 拉取设置并渲染设置面板（首次 + 保存后）。 */
async function loadTaskSettings() {
  const el = document.getElementById('tasks-settings');
  if (!el) return;
  let s;
  try {
    const r = await apiGet('/api/tasks/settings');
    s = r || {};
  } catch (e) {
    el.innerHTML = `<div class="panel-header"><span>⚙ 数据拉取设置</span></div>
      <div class="task-history-empty">加载失败：${e.message}</div>`;
    return;
  }
  const snap = s.daily_snapshot || {};
  const qfq = s.qfq_daily_refresh || {};
  const ver = s.predictor_verify || {};
  el.innerHTML = `
    <div class="panel-header"><span>⚙ 数据拉取设置</span>
      <button class="btn-sm" style="margin-left:auto;" onclick="saveTaskSettings()">💾 保存设置</button></div>
    <div class="task-settings-grid">
      <div class="task-setting-item">
        <div class="task-setting-name">📅 全A快照</div>
        <label class="task-setting-field">执行时间
          <input type="time" id="set-snap-time" value="${snap.time || '15:35'}" /></label>
        <label class="task-setting-field">启用
          <input type="checkbox" id="set-snap-enabled" ${snap.enabled !== false ? 'checked' : ''} /></label>
      </div>
      <div class="task-setting-item">
        <div class="task-setting-name">📈 日K线增量</div>
        <label class="task-setting-field">执行时间
          <input type="time" id="set-qfq-time" value="${qfq.time || '16:30'}" /></label>
        <label class="task-setting-field">限速 qps
          <input type="number" id="set-qfq-qps" value="${qfq.qps != null ? qfq.qps : 7}" min="0.5" max="9" step="0.5" /></label>
        <label class="task-setting-field">启用
          <input type="checkbox" id="set-qfq-enabled" ${qfq.enabled !== false ? 'checked' : ''} /></label>
      </div>
      <div class="task-setting-item">
        <div class="task-setting-name">🎯 命中率验证</div>
        <label class="task-setting-field">执行时间
          <input type="time" id="set-ver-time" value="${ver.time || '18:00'}" /></label>
        <label class="task-setting-field">启用
          <input type="checkbox" id="set-ver-enabled" ${ver.enabled !== false ? 'checked' : ''} /></label>
      </div>
    </div>
    <div class="task-settings-note">修改时间/开关保存后实时生效（重设调度器）；qps 为数据源限速（0.5–9），下次任务启动时生效。命中率验证在收盘后自动跑，日K线拉完后再复验一次——D+1 口径次日可见，5 日窗口口径要等窗口走完。</div>
  `;
}

/** 保存设置。 */
export async function saveTaskSettings() {
  const body = {
    daily_snapshot: {
      enabled: document.getElementById('set-snap-enabled')?.checked ?? true,
      time: document.getElementById('set-snap-time')?.value || '15:35',
    },
    qfq_daily_refresh: {
      enabled: document.getElementById('set-qfq-enabled')?.checked ?? true,
      time: document.getElementById('set-qfq-time')?.value || '16:30',
      qps: Number(document.getElementById('set-qfq-qps')?.value || 7),
    },
    predictor_verify: {
      enabled: document.getElementById('set-ver-enabled')?.checked ?? true,
      time: document.getElementById('set-ver-time')?.value || '18:00',
    },
  };
  try {
    const r = await apiPost('/api/tasks/settings', body);
    showToast(r.msg || '已保存', 'ok');
  } catch (e) {
    showToast('保存失败：' + e.message, 'error');
  }
  loadTaskSettings();
  refreshTasks();
}

/** 立即执行指定定时任务（长耗时任务需二次确认）。 */
export async function runTaskJob(jobId) {
  if (jobId === 'qfq_daily_refresh') {
    const go = await confirmAction(
      '日K增量需逐股拉取，全量约需数小时（受数据源限速影响）。确定现在执行？',
      '执行长耗时任务', '仍要执行');
    if (!go) return;
  }
  try {
    const r = await apiPost('/api/tasks/run', { job_id: jobId });
    showToast(r.msg || '已触发', 'ok');
    refreshTasks();
  } catch (e) {
    showToast('触发失败：' + e.message, 'error');
  }
}

/** 启用/禁用定时任务（禁用需二次确认）。 */
export async function toggleTaskJob(jobId, enabled) {
  if (!enabled) {
    const go = await confirmAction(
      `禁用后定时调度将跳过「${JOB_LABEL[jobId] || jobId}」，手动触发仍可用。确定禁用？`,
      '禁用定时任务', '确认禁用');
    if (!go) { refreshTasks(); return; }
  }
  try {
    await apiPost('/api/tasks/toggle', { job_id: jobId, enabled });
    showToast(enabled ? '已启用' : '已禁用', 'ok');
  } catch (e) {
    showToast('操作失败：' + e.message, 'error');
  }
  refreshTasks();
}

/** 一键补齐最近缺失数据（增量日K线 + 快照，长耗时需二次确认）。 */
export async function repairTasksData() {
  const go = await confirmAction(
    '补数任务会逐股拉取缺失日K线，全量可能需要数小时。确定现在执行？',
    '执行缺口补齐', '开始补齐');
  if (!go) return;
  try {
    await apiPost('/api/tasks/repair', {});
    showToast('补数任务已触发，日K线增量 + 快照并行执行', 'ok');
    refreshTasks();
  } catch (e) {
    showToast('触发失败：' + e.message, 'error');
  }
}

/** 取消运行中的补数任务。 */
export async function cancelTasksRepair() {
  try {
    await apiPost('/api/tasks/cancel', {});
    showToast('已请求取消，完成当前股票后退出', 'ok');
  } catch (e) {
    showToast(e.message, 'error');
  }
  refreshTasks();
}
