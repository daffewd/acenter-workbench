'use strict';
import { apiGet } from './api.js';
import { showToast } from './utils.js';

let _pollTimer = null;
let _covChart = null;
let _bfTimer = null;
let _lastData = null;

export async function initDataCenterView() {
  clearTimeout(_pollTimer);
  const refreshBtn = document.getElementById('dc-refresh');
  if (refreshBtn) refreshBtn.onclick = () => _load(false, true);
  _initBackfill();
  await _load(false, false);
}

/** 切走视图时停止盘点轮询（由 switchFeature 调用）。 */
export function stopDataCenterPolling() {
  clearTimeout(_pollTimer);
  _pollTimer = null;
}

// ══ 补数据 ══════════════════════════════════════════

function _initBackfill() {
  const runBtn = document.getElementById('dc-bf-run');
  const cancelBtn = document.getElementById('dc-bf-cancel');
  const gapBtn = document.getElementById('dc-bf-gap');
  if (runBtn) runBtn.onclick = _startBackfill;
  if (cancelBtn) cancelBtn.onclick = _cancelBackfill;
  if (gapBtn) gapBtn.onclick = _startLatestGap;
  // 默认日期：DB 最新日期 ~ 今天，并探测是否已有任务在跑
  fetch('/api/qfq/status').then(r => r.json()).then(st => {
    const startEl = document.getElementById('dc-bf-start');
    const endEl = document.getElementById('dc-bf-end');
    if (startEl && !startEl.value) startEl.value = st.db_max_date || '';
    if (endEl && !endEl.value) endEl.value = new Date().toISOString().slice(0, 10);
    if (st.running) {
      _trackJob();
    } else {
      // 任务已结束时确保按钮可用（防止上次页面残留 disabled 状态）
      _updateBfButtons(false);
      // 进程刚重启时 _qfq_job 是空的（total=0），别渲染「已完成 0/0」这种空壳
      if (st.total > 0) {
        _renderJobProgress(st);
        document.getElementById('dc-bf-progress-wrap').style.display = '';
      }
      _refreshGapMeta();
    }
  }).catch(() => {});
}

/** 读一次缺口盘点，把它写在按钮旁边：点之前就知道这次要请求几十只还是几千只。 */
async function _refreshGapMeta() {
  const meta = document.getElementById('dc-bf-meta');
  if (!meta) return;
  try {
    const [st, gap] = await Promise.all([
      fetch('/api/qfq/status').then(r => r.json()),
      fetch('/api/qfq/gaps').then(r => r.json()),
    ]);
    if (st && st.running) return;   // 跑着的时候交给进度条说，别抢
    const bits = [`库内最新 ${st.db_max_date || '—'}`];
    if (gap && gap.target_date) {
      bits.push(`目标日 ${gap.target_date}`);
      bits.push(`缺 ${_fmtInt(gap.missing)}/${_fmtInt(gap.universe_total)} 只`);
      if (gap.muted) bits.push(`静默 ${_fmtInt(gap.muted)} 只`);
    }
    meta.textContent = bits.join(' · ');
  } catch (_) { /* 盘点失败就留着上次的文案，不影响补数 */ }
}

/** 补齐最新交易日：只请求缺口那几十只，不发日期（目标日由后端按交易日算）。 */
async function _startLatestGap() {
  const gapBtn = document.getElementById('dc-bf-gap');
  if (gapBtn) gapBtn.disabled = true;
  try {
    const res = await fetch('/api/qfq/refresh', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ mode: 'refresh' }),
    });
    const j = await res.json();
    if (res.status === 409) {
      showToast('已有补数任务在运行，已切换到进度跟踪');
      _trackJob();
      return;
    }
    if (res.status === 202 && j.started) {
      showToast(`目标日 ${j.target_date}：全市场 ${j.universe_total} 只，待补 ${j.total} 只`);
      _trackJob();
      return;
    }
    if (res.status === 200 && j.noop) {
      showToast(j.msg || '无需补数', 'success');
      if (gapBtn) gapBtn.disabled = false;
      _refreshGapMeta();
      return;
    }
    showToast(j.error || j.msg || '启动失败', 'error');
    if (gapBtn) gapBtn.disabled = false;
  } catch (e) {
    showToast('启动失败：' + e.message, 'error');
    if (gapBtn) gapBtn.disabled = false;
  }
}

async function _startBackfill() {
  const startEl = document.getElementById('dc-bf-start');
  const endEl = document.getElementById('dc-bf-end');
  const start = startEl && startEl.value;
  const end = endEl && endEl.value;
  if (!start || !end) { showToast('请先选择开始和结束日期', 'error'); return; }
  if (start > end) { showToast('开始日期不能晚于结束日期', 'error'); return; }
  const runBtn = document.getElementById('dc-bf-run');
  runBtn.disabled = true;
  try {
    const res = await fetch('/api/qfq/refresh', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ mode: 'backfill', start_date: start, end_date: end }),
    });
    const j = await res.json();
    if (res.status === 202 && j.started) {
      showToast(`补数据已启动，共 ${j.total} 只股票`);
      _trackJob();
      return;  // 任务运行中保持禁用，由轮询结束后恢复
    }
    if (res.status === 409) {
      showToast('已有补数任务在运行，已切换到进度跟踪');
      _trackJob();
      return;
    }
    showToast(j.error || j.msg || '启动失败', 'error');
    runBtn.disabled = false;
  } catch (e) {
    showToast('启动失败：' + e.message, 'error');
    runBtn.disabled = false;
  }
}

async function _cancelBackfill() {
  try {
    await fetch('/api/qfq/cancel', { method: 'POST' });
    showToast('已请求取消，待当前股票处理完退出');
  } catch (e) {
    showToast('取消失败：' + e.message, 'error');
  }
}

function _trackJob() {
  clearTimeout(_bfTimer);
  document.getElementById('dc-bf-progress-wrap').style.display = '';
  _updateBfButtons(true);
  _pollJob();
}

async function _pollJob() {
  let st;
  try {
    st = await (await fetch('/api/qfq/status')).json();
  } catch (_) {
    _bfTimer = setTimeout(_pollJob, 3000);
    return;
  }
  _renderJobProgress(st);
  if (st.running) {
    _bfTimer = setTimeout(_pollJob, 2000);
  } else {
    _updateBfButtons(false);
    _refreshGapMeta();
    // 结束后刷新盘点（qfq_date_stats 已更新）
    _load(false, true);
  }
}

function _updateBfButtons(running) {
  const runBtn = document.getElementById('dc-bf-run');
  const cancelBtn = document.getElementById('dc-bf-cancel');
  const gapBtn = document.getElementById('dc-bf-gap');
  if (runBtn) runBtn.disabled = running;
  if (gapBtn) gapBtn.disabled = running;
  if (cancelBtn) cancelBtn.style.display = running ? '' : 'none';
}

function _fmtEta(sec) {
  if (sec == null || sec <= 0) return '—';
  if (sec >= 3600) return `${Math.floor(sec / 3600)} 时 ${Math.round(sec % 3600 / 60)} 分`;
  if (sec >= 60) return `${Math.floor(sec / 60)} 分 ${sec % 60} 秒`;
  return `${sec} 秒`;
}

function _renderJobProgress(st) {
  const pct = st.pct || 0;
  const fill = document.getElementById('dc-bf-progress-fill');
  const pctEl = document.getElementById('dc-bf-progress-pct');
  const label = document.getElementById('dc-bf-progress-label');
  const stats = document.getElementById('dc-bf-stats');
  if (fill) fill.style.width = pct + '%';
  if (pctEl) pctEl.textContent = pct.toFixed(1) + '%';
  if (label) {
    const tgt = st.target_date || st.end_date;
    if (st.running) {
      label.textContent = `处理中 ${st.current || ''}（${st.done}/${st.total}）· 目标日 ${tgt || '—'}`;
    } else if (st.cancelled) {
      label.textContent = `已取消（处理 ${st.done}/${st.total}）· 目标日 ${tgt || '—'}`;
    } else if (st.last_error && st.done === 0) {
      label.textContent = '任务异常：' + st.last_error;
    } else {
      // 说清这次到底补了什么：目标交易日 + 「全市场 N 只里只挑了缺口 M 只」
      const scope = (st.universe_total && st.universe_total !== st.total)
        ? ` · 全市场 ${_fmtInt(st.universe_total)} 只，只补缺口 ${_fmtInt(st.total)} 只`
        : '';
      const muted = st.muted ? ` · 静默 ${_fmtInt(st.muted)} 只` : '';
      label.textContent = `已完成（${st.done}/${st.total}）· 目标日 ${tgt || '—'}${scope}${muted}` +
        ` · 耗时 ${_fmtEta(st.elapsed_seconds)}`;
    }
  }
  if (stats) {
    const etaTxt = st.running ? _fmtEta(st.eta_seconds) : '—';
    const parts = [
      `✅ 补齐 <b style="color:var(--up);">${_fmtInt(st.fetched)}</b> 行`,
      `更新 ${_fmtInt(st.ok)} 只`,
      `跳过 ${_fmtInt(st.skipped)} 只`,
      `失败 ${_fmtInt(st.failed)} 只`,
    ];
    if (st.muted) parts.push(`静默 ${_fmtInt(st.muted)} 只`);
    parts.push(`⏱ 预计剩余 <b>${etaTxt}</b>`);
    stats.innerHTML = parts.map(s => `<span>${s}</span>`).join('');
  }
}

// ══ 盘点 ══════════════════════════════════════════

async function _load(_, force) {
  const body = document.getElementById('dc-body');
  if (!body) return;
  try {
    const d = await apiGet('/api/data_center/overview' + (force ? '?refresh=1' : ''));
    if (!d || d.status === 'computing') {
      body.innerHTML = '<div style="padding:30px;text-align:center;color:var(--text2);">' +
        '⏳ 正在盘点库表结构（大表聚合约需 1 分钟），请稍候…</div>';
      _pollTimer = setTimeout(() => _load(false, false), 3000);
      return;
    }
    _render(d);
    if (d.refreshing) _pollTimer = setTimeout(() => _load(false, false), 5000);
  } catch (e) {
    body.innerHTML = `<div style="padding:30px;text-align:center;color:var(--down);">加载失败：${e.message}</div>`;
  }
}

function _esc(s) {
  return String(s).replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;');
}

function _fmtInt(n) {
  return (n == null) ? '—' : Number(n).toLocaleString('zh-CN');
}

function _fmtSize(bytes) {
  if (bytes == null) return '—';
  if (bytes >= 1e9) return (bytes / 1e9).toFixed(2) + ' GB';
  if (bytes >= 1e6) return (bytes / 1e6).toFixed(1) + ' MB';
  if (bytes >= 1e3) return (bytes / 1e3).toFixed(1) + ' KB';
  return bytes + ' B';
}

function _densityCell(density) {
  if (density == null) return '<span class="text-muted">—</span>';
  const pct = density * 100;
  const color = pct >= 99 ? 'var(--up)' : pct >= 90 ? 'var(--accent)' : pct >= 50 ? '#f59e0b' : 'var(--down)';
  return `<div style="display:flex;align-items:center;gap:6px;min-width:110px;">
    <div style="flex:1;height:6px;background:var(--border);border-radius:3px;overflow:hidden;">
      <div style="width:${Math.min(pct, 100)}%;height:100%;background:${color};"></div>
    </div>
    <span style="font-size:12px;color:${color};font-weight:600;">${pct.toFixed(1)}%</span>
  </div>`;
}

/** 图表主题色：跟随 CSS 变量（暗色模式自适应）。 */
function _chartColors() {
  const dark = document.documentElement.getAttribute('data-theme') === 'dark';
  const cs = getComputedStyle(document.documentElement);
  const v = name => (cs.getPropertyValue(name) || '').trim();
  return {
    text: v('--text3') || (dark ? '#64748b' : '#8e8e93'),
    split: dark ? 'rgba(84,84,88,.45)' : 'rgba(148,163,184,.18)',
  };
}

function _render(d) {
  const body = document.getElementById('dc-body');
  _lastData = d;
  let html = '';

  // ── 概览卡片 ──────────────────────────────
  html += `<div style="display:grid;grid-template-columns:repeat(auto-fit,minmax(150px,1fr));gap:10px;margin-bottom:14px;">
    ${_card('数据库', d.databases.length + ' 个')}
    ${_card('数据表', _fmtInt(d.total_tables) + ' 张')}
    ${_card('总记录', _fmtInt(d.total_rows) + ' 行')}
    ${_card('总占用', (d.total_size_mb / 1024).toFixed(2) + ' GB')}
    ${_card('盘点时间', d.generated_at || '—')}
  </div>`;

  // ── qfq 近 30 日逐日覆盖 ──────────────────
  if (d.qfq_recent && d.qfq_recent.length) {
    const last = d.qfq_recent[0];
    const covPct = d.universe ? (last.n_rows / d.universe * 100).toFixed(1) : '—';
    html += `<div style="border:1px solid var(--border);border-radius:8px;padding:10px 12px;margin-bottom:14px;">
      <div style="font-size:13px;font-weight:600;margin-bottom:4px;">
        📈 行情主表 qfq_daily 近 ${d.qfq_recent.length} 日覆盖
        <span style="font-weight:400;color:var(--text2);font-size:12px;">
          （最新 ${last.date}：${_fmtInt(last.n_rows)} / ${_fmtInt(d.universe)} 只，覆盖 ${covPct}%）
        </span>
      </div>
      <div id="dc-cov-chart" style="width:100%;height:180px;"></div>
    </div>`;
  }

  // ── 各库明细 ──────────────────────────────
  d.databases.forEach((db, di) => {
    // 异常表：拉取报错 或 覆盖密度明显偏低；异常排前，库头打徽标
    const isIssue = t => t.error || (t.density != null && t.density < 0.9);
    const tables = (db.tables || []).slice().sort((a, b) => (isIssue(b) ? 1 : 0) - (isIssue(a) ? 1 : 0));
    const nIssue = (db.tables || []).filter(isIssue).length;
    html += `<div style="border:1px solid var(--border);border-radius:8px;margin-bottom:14px;overflow:hidden;">
      <div style="padding:8px 12px;background:rgba(37,99,235,.08);font-weight:600;font-size:13px;">
        🗄️ ${_esc(db.name)}
        <span style="font-weight:400;color:var(--text2);font-size:12px;margin-left:8px;">
          ${db.size_mb >= 1024 ? (db.size_mb / 1024).toFixed(2) + ' GB' : db.size_mb + ' MB'}
          · ${db.n_tables || 0} 张表 · ${_fmtInt(db.total_rows)} 行
        </span>
        ${nIssue ? `<span title="含报错或覆盖密度低于 90% 的表" style="float:right;font-weight:600;font-size:12px;color:var(--warn);cursor:default;">⚠ ${nIssue} 项异常</span>` : ''}
      </div>`;
    if (!db.tables || !db.tables.length) {
      html += '<div style="padding:12px;color:var(--text2);font-size:12px;">（空库，无数据表）</div></div>';
      return;
    }
    html += `<div class="table-wrap" style="border:none;border-radius:0;">
      <table class="quote-table small">
        <thead><tr>
          <th>表名</th><th>功能</th><th class="num">行数</th><th class="num">大小</th><th>日期范围</th>
          <th class="num">天数</th><th class="num">股票数</th>
          <th>覆盖密度</th><th style="width:30px;"></th>
        </tr></thead><tbody>`;
    tables.forEach((t, ti) => {
      if (t.error) {
        html += `<tr><td style="font-weight:600;">${_esc(t.name)}</td>
          <td colspan="8" style="color:var(--err);">⚠ ${_esc(t.error)}</td></tr>`;
        return;
      }
      const detailId = `dc-detail-${di}-${ti}`;
      const dateRange = t.date_min
        ? `${t.date_min} ~ ${t.date_max}${t.date_col ? `（${t.date_col}）` : ''}`
        : '<span class="text-muted">—</span>';
      html += `<tr class="dc-trow" data-detail="${detailId}" title="点击展开字段明细"
        style="cursor:pointer;">
        <td style="font-weight:600;white-space:nowrap;">${_esc(t.name)}</td>
        <td style="font-size:12px;color:var(--text2);max-width:260px;">${_esc(t.desc || '')}</td>
        <td class="num">${_fmtInt(t.rows)}</td>
        <td class="num" style="white-space:nowrap;">${_fmtSize(t.size_bytes)}</td>
        <td style="white-space:nowrap;font-size:12px;">${dateRange}</td>
        <td class="num">${_fmtInt(t.n_dates)}</td>
        <td class="num">${_fmtInt(t.n_symbols)}</td>
        <td>${_densityCell(t.density)}</td>
        <td class="dc-arrow" style="color:var(--text2);">▸</td>
      </tr>
      <tr id="${detailId}" style="display:none;">
        <td colspan="9" style="background:rgba(128,128,128,.05);padding:10px 16px;">
          <div style="font-size:12px;font-weight:600;margin-bottom:6px;color:var(--text2);">
            字段明细（${(t.columns || []).length} 个）
          </div>
          <table class="quote-table small" style="max-width:760px;">
            <thead><tr><th style="width:170px;">字段</th><th style="width:90px;">类型</th><th>含义</th></tr></thead>
            <tbody>${(t.columns || []).map(c => `<tr>
              <td style="font-weight:600;">${_esc(c.name)}</td>
              <td style="color:var(--text2);">${_esc(c.type)}</td>
              <td>${_esc(c.desc || '—')}</td>
            </tr>`).join('')}</tbody>
          </table>
        </td>
      </tr>`;
    });
    html += '</tbody></table></div></div>';
  });

  body.innerHTML = html;
  // 行点击展开/收起字段明细
  body.querySelectorAll('tr.dc-trow').forEach(tr => {
    tr.addEventListener('click', () => {
      const detail = document.getElementById(tr.dataset.detail);
      if (!detail) return;
      const open = detail.style.display !== 'none';
      detail.style.display = open ? 'none' : '';
      const arrow = tr.querySelector('.dc-arrow');
      if (arrow) arrow.textContent = open ? '▸' : '▾';
    });
  });
  _renderCovChart(d);
}

function _card(label, value) {
  return `<div style="border:1px solid var(--border);border-radius:8px;padding:8px 12px;">
    <div style="font-size:11px;color:var(--text2);">${label}</div>
    <div style="font-size:16px;font-weight:700;margin-top:2px;">${value}</div>
  </div>`;
}

function _renderCovChart(d) {
  const el = document.getElementById('dc-cov-chart');
  if (!el || !window.echarts) return;
  if (_covChart) { _covChart.dispose(); _covChart = null; }
  const rows = d.qfq_recent.slice().reverse();
  const cc = _chartColors();
  _covChart = echarts.init(el);
  _covChart.setOption({
    grid: { left: 50, right: 16, top: 24, bottom: 26 },
    tooltip: {
      trigger: 'axis',
      formatter: p => {
        const it = p[0];
        const uni = d.universe || 0;
        const pct = uni ? (it.value / uni * 100).toFixed(1) : '—';
        return `${it.name}<br/>行情记录：${Number(it.value).toLocaleString()} 只（覆盖 ${pct}%）`;
      },
    },
    xAxis: {
      type: 'category',
      data: rows.map(r => r.date.slice(5)),
      axisLabel: { fontSize: 10, color: cc.text },
    },
    yAxis: {
      type: 'value',
      min: v => Math.floor(v.min * 0.98),
      axisLabel: { fontSize: 10, color: cc.text },
      splitLine: { lineStyle: { color: cc.split } },
    },
    series: [{
      type: 'bar',
      data: rows.map(r => r.n_rows),
      itemStyle: { color: '#2563eb', borderRadius: [2, 2, 0, 0] },
      markLine: d.universe ? {
        silent: true, symbol: 'none',
        data: [{ yAxis: d.universe, name: '全市场股票数' }],
        lineStyle: { color: '#f59e0b', type: 'dashed' },
        label: { formatter: '全市场 ' + d.universe, fontSize: 10, color: '#f59e0b' },
      } : undefined,
    }],
  });
  // 渲染瞬间容器宽度可能尚未就绪（视图刚切换/上方面板收展），下一帧校正一次；
  // 再挂 ResizeObserver 持续跟随容器尺寸变化（侧栏收起、面板高度变化等），避免画布按旧宽度渲染被挤压。
  requestAnimationFrame(() => { try { _covChart && _covChart.resize(); } catch (_) {} });
  if (!el.__dcCovRO && typeof ResizeObserver !== 'undefined') {
    el.__dcCovRO = new ResizeObserver(() => { try { _covChart && _covChart.resize(); } catch (_) {} });
    el.__dcCovRO.observe(el);
  }
}
