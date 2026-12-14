'use strict';

/**
 * 选股策略模块：全市场动态选股 + 回测 + 对比。
 * 走独立 /api/picker/* 接口，与 paper 模块（固定标的池选时）隔离。
 *
 * 4 个选股策略：
 *   - momentum_top    动量选股（N 日涨幅 Top K）
 *   - oversold_bounce 超跌反弹（RSI 超卖 + 量比放大）
 *   - breakout_select 突破选股（创 N 日新高）
 *   - limit_up_select 涨停板选股（当日涨停，次日开盘买）
 */

import { apiGet, apiPost } from './api.js';
import { showToast, fmt, colorClass, pctStr } from './utils.js';

let _strategies = [];
let _compareChart = null;
let _compareReturnChart = null;
let _currentDetailChart = null;
let _pollingTimer = null;    // 选股回测任务轮询定时器

const COMPARE_COLORS = ['#2563eb', '#e23b52', '#16a34a', '#f59e0b', '#8b5cf6', '#06b6d4', '#ec4899', '#84cc16'];

// ─────────────────────────────────────────────
// 进度条
// ─────────────────────────────────────────────
function showProgress(title = '选股回测进行中') {
  const panel = document.getElementById('picker-progress-panel');
  document.getElementById('picker-progress-title').textContent = title;
  updateProgress(0, '排队中...');
  panel.classList.remove('done', 'error');
  panel.style.display = '';
}

function hideProgress() {
  setTimeout(() => {
    const panel = document.getElementById('picker-progress-panel');
    if (panel) panel.style.display = 'none';
  }, 1200);
}

function updateProgress(pct, msg) {
  const fill = document.getElementById('picker-progress-fill');
  const pctEl = document.getElementById('picker-progress-pct');
  const msgEl = document.getElementById('picker-progress-msg');
  const panel = document.getElementById('picker-progress-panel');
  if (fill) fill.style.width = pct + '%';
  if (pctEl) pctEl.textContent = pct + '%';
  if (msgEl && msg) msgEl.textContent = msg;
  if (panel) panel.classList.remove('done', 'error');
}

function markProgressDone(msg) {
  const panel = document.getElementById('picker-progress-panel');
  const msgEl = document.getElementById('picker-progress-msg');
  const pctEl = document.getElementById('picker-progress-pct');
  const fill = document.getElementById('picker-progress-fill');
  if (pctEl) pctEl.textContent = '100%';
  if (fill) fill.style.width = '100%';
  if (msgEl && msg) msgEl.textContent = msg;
  if (panel) panel.classList.add('done');
}

function markProgressError(msg) {
  const panel = document.getElementById('picker-progress-panel');
  const msgEl = document.getElementById('picker-progress-msg');
  if (msgEl && msg) msgEl.textContent = msg;
  if (panel) panel.classList.add('error');
}

/**
 * 轮询选股回测任务进度直到完成。
 * @param {string} jobId
 * @param {function} onDone - 完成回调，参数为 result
 * @param {function} [onError] - 失败回调，参数为 error message
 */
function pollJob(jobId, onDone, onError) {
  if (_pollingTimer) clearInterval(_pollingTimer);
  _pollingTimer = setInterval(async () => {
    try {
      const job = await apiGet(`/api/picker/job/${jobId}`);
      if (!job) return;
      updateProgress(job.progress || 0, job.message || '');
      if (job.status === 'done') {
        clearInterval(_pollingTimer);
        _pollingTimer = null;
        markProgressDone(job.message);
        onDone(job.result);
      } else if (job.status === 'error') {
        clearInterval(_pollingTimer);
        _pollingTimer = null;
        markProgressError(job.message || job.error || '失败');
        if (onError) onError(job.error || job.message);
      }
    } catch (_) {
      // 网络瞬时错误，继续轮询
    }
  }, 800);
}

// ─────────────────────────────────────────────
// 初始化
// ─────────────────────────────────────────────
export async function initPickerView() {
  bindEvents();
  await Promise.all([loadStrategies(), loadRuns(), setDefaultDates()]);
}

// 默认结束日期设为数据库最新交易日（避免硬编码过期日期）
async function setDefaultDates() {
  try {
    const data = await apiGet('/api/picker/date_range');
    if (!data || !data.max_date) return;
    const endEl = document.getElementById('picker-strategy-end');
    const startEl = document.getElementById('picker-strategy-start');
    if (endEl && (!endEl.value || endEl.value === '2025-12-31')) {
      endEl.value = data.max_date;
      endEl.max = data.max_date;  // 限制不能选未来日期
    }
    if (startEl) startEl.max = data.max_date;
    // 同步动量表构建状态
    updateMomentumStatus(data.momentum_table);
    updateIndicatorStatus(data.indicator_table);
  } catch (_) { /* 静默，保留默认值 */ }
}

function updateMomentumStatus(info) {
  const el = document.getElementById('picker-momentum-status');
  if (!el) return;
  if (!info || !info.days) {
    el.textContent = '未构建';
    el.classList.remove('built');
    return;
  }
  el.textContent = `已构建 ${info.days} 天（${info.min} ~ ${info.max}）`;
  el.classList.add('built');
}

function updateIndicatorStatus(info) {
  const el = document.getElementById('picker-indicator-status');
  if (!el) return;
  if (!info || !info.days) {
    el.textContent = '未构建';
    el.classList.remove('built');
    return;
  }
  // symbols 是「最新一天覆盖多少只」。后端不再算 COUNT(DISTINCT symbol)（328 万行上
  // 实测 1234 ms，拖得 /api/picker/date_range 整个接口 65 秒），文案跟着说清楚。
  el.textContent = `已构建 ${info.days} 天（${info.min} ~ ${info.max}），最新一天 ${info.symbols} 只`;
  el.classList.add('built');
}

function bindEvents() {
  const root = document.getElementById('view-picker');
  if (!root || root.dataset.bound === '1') return;
  root.dataset.bound = '1';

  root.querySelector('#picker-strategy-refresh').addEventListener('click', loadRuns);
  root.querySelector('#picker-strategy-select').addEventListener('change', onStrategyChange);
  root.querySelector('#picker-strategy-run').addEventListener('click', onRunStrategy);
  root.querySelector('#picker-compare-btn').addEventListener('click', onCompareSelected);
  root.querySelector('#picker-runs-all').addEventListener('change', e => {
    document.querySelectorAll('.picker-run-check').forEach(cb => cb.checked = e.target.checked);
  });
  // 构建动量表
  const buildBtn = root.querySelector('#picker-build-momentum');
  if (buildBtn) buildBtn.addEventListener('click', onBuildMomentum);
  // 构建指标表
  const buildIndBtn = root.querySelector('#picker-build-indicator');
  if (buildIndBtn) buildIndBtn.addEventListener('click', onBuildIndicator);
  // 勾选历史记录时显示明细
  root.addEventListener('change', e => {
    if (e.target.classList.contains('picker-run-check')) {
      onRunCheckChange(e.target);
    }
  });
}

// 构建动量预计算表（异步任务 + 进度轮询）
async function onBuildMomentum() {
  const startEl = document.getElementById('picker-strategy-start');
  const endEl = document.getElementById('picker-strategy-end');
  const body = {
    start_date: startEl ? startEl.value : null,
    end_date: endEl ? endEl.value : null,
  };
  const btn = document.getElementById('picker-build-momentum');
  if (btn) btn.disabled = true;
  showProgress('构建动量表中');
  try {
    const data = await apiPost('/api/picker/build_momentum', body);
    if (!data || !data.job_id) {
      showToast('启动构建失败', 'error');
      if (btn) btn.disabled = false;
      return;
    }
    pollJob(data.job_id, async (res) => {
      if (btn) btn.disabled = false;
      try {
        const fresh = await apiGet('/api/picker/date_range');
        updateMomentumStatus(fresh.momentum_table);
      } catch (_) {}
      showToast('动量表构建完成', 'success');
      hideProgress();
    }, (err) => {
      if (btn) btn.disabled = false;
      showToast('构建失败: ' + (err || ''), 'error');
    });
  } catch (e) {
    if (btn) btn.disabled = false;
    showToast('请求失败: ' + e.message, 'error');
  }
}

// 构建综合指标表（异步任务 + 进度轮询）
async function onBuildIndicator() {
  const startEl = document.getElementById('picker-strategy-start');
  const endEl = document.getElementById('picker-strategy-end');
  const body = {
    start_date: startEl ? startEl.value : null,
    end_date: endEl ? endEl.value : null,
  };
  const btn = document.getElementById('picker-build-indicator');
  if (btn) btn.disabled = true;
  showProgress('构建指标表中');
  try {
    const data = await apiPost('/api/picker/build_indicator', body);
    if (!data || !data.job_id) {
      showToast('启动构建失败', 'error');
      if (btn) btn.disabled = false;
      return;
    }
    pollJob(data.job_id, async (res) => {
      if (btn) btn.disabled = false;
      try {
        const fresh = await apiGet('/api/picker/date_range');
        updateIndicatorStatus(fresh.indicator_table);
      } catch (_) {}
      showToast('指标表构建完成', 'success');
      hideProgress();
    }, (err) => {
      if (btn) btn.disabled = false;
      showToast('构建失败: ' + (err || ''), 'error');
    });
  } catch (e) {
    if (btn) btn.disabled = false;
    showToast('请求失败: ' + e.message, 'error');
  }
}

// ─────────────────────────────────────────────
// 策略列表
// ─────────────────────────────────────────────
async function loadStrategies() {
  try {
    const data = await apiGet('/api/picker/strategies');
    _strategies = data || [];
    const sel = document.getElementById('picker-strategy-select');
    sel.innerHTML = _strategies.map(s =>
      `<option value="${s.id}">${s.name}</option>`
    ).join('');
    if (_strategies.length > 0) onStrategyChange();
  } catch (e) {
    showToast('加载策略失败: ' + e.message, 'error');
  }
}

function onStrategyChange() {
  const sel = document.getElementById('picker-strategy-select');
  const sid = sel.value;
  const s = _strategies.find(x => x.id === sid);
  if (!s) return;
  document.getElementById('picker-strategy-desc').textContent = s.desc;

  // 渲染参数表单
  const formEl = document.getElementById('picker-strategy-params');
  formEl.innerHTML = Object.entries(s.params).map(([k, p]) => {
    const isFloat = p.default % 1 !== 0;
    const step = isFloat ? '0.1' : '1';
    return `
      <div class="form-group">
        <label>${p.desc}</label>
        <input type="number" class="qmt-input picker-param" data-key="${k}"
               value="${p.default}" min="${p.min}" max="${p.max}" step="${step}" />
      </div>
    `;
  }).join('');
}

// ─────────────────────────────────────────────
// 运行策略（异步 + 进度条）
// ─────────────────────────────────────────────
async function onRunStrategy() {
  const sid = document.getElementById('picker-strategy-select').value;
  const startDate = document.getElementById('picker-strategy-start').value;
  const endDate = document.getElementById('picker-strategy-end').value;
  const initCash = parseFloat(document.getElementById('picker-strategy-cash').value) || 1000000;
  // float 类参数保留小数，其他取整
  const floatKeys = ['volume_ratio', 'limit_pct', 'stop_loss_pct', 'take_profit_pct',
                     'take_profit', 'rsi_oversold'];
  const params = {};
  document.querySelectorAll('.picker-param').forEach(inp => {
    const k = inp.dataset.key;
    const v = parseFloat(inp.value);
    params[k] = floatKeys.includes(k) ? v : Math.round(v);
  });

  if (!sid) return showToast('请选择策略', 'error');
  if (!startDate || !endDate) return showToast('请填写日期区间', 'error');

  const btn = document.getElementById('picker-strategy-run');
  btn.disabled = true;
  const oldText = btn.textContent;
  btn.textContent = '运行中...';
  showProgress('选股回测进行中');
  try {
    const data = await apiPost('/api/picker/run', {
      strategy_id: sid, params, start_date: startDate, end_date: endDate, init_cash: initCash,
    });
    pollJob(data.job_id, (res) => {
      btn.disabled = false;
      btn.textContent = oldText;
      if (res) {
        renderCurrentRun(res);
        showToast(`策略完成：${res.strategy_name} 收益 ${pctStr(res.return_pct)}`);
        loadRuns();
      }
      hideProgress();
    }, (errMsg) => {
      btn.disabled = false;
      btn.textContent = oldText;
      showToast('策略运行失败: ' + errMsg, 'error');
      hideProgress();
    });
  } catch (e) {
    btn.disabled = false;
    btn.textContent = oldText;
    showToast('策略运行失败: ' + e.message, 'error');
    hideProgress();
  }
}

function renderCurrentRun(res) {
  const el = document.getElementById('picker-current-stats');
  const cls = colorClass(res.return_pct);
  el.innerHTML = `
    <div class="summary-card">
      <div class="summary-label">期末资产</div>
      <div class="summary-value">${fmt(res.final_value)}</div>
      <div class="summary-sub">初始 ${fmt(res.init_cash)}</div>
    </div>
    <div class="summary-card">
      <div class="summary-label">总收益率</div>
      <div class="summary-value ${cls}">${pctStr(res.return_pct)}</div>
      <div class="summary-sub">最大回撤 ${res.max_drawdown.toFixed(2)}%</div>
    </div>
    <div class="summary-card">
      <div class="summary-label">夏普比率</div>
      <div class="summary-value">${res.sharpe.toFixed(3)}</div>
      <div class="summary-sub">风险调整收益</div>
    </div>
    <div class="summary-card">
      <div class="summary-label">胜率</div>
      <div class="summary-value">${(res.win_rate * 100).toFixed(1)}%</div>
      <div class="summary-sub">交易 ${res.n_trades} 次（买${res.n_buys}/卖${res.n_sells}）</div>
    </div>
  `;
  document.getElementById('picker-current-title').textContent =
    `Run #${res.run_id} · ${res.strategy_name}`;
  document.getElementById('picker-current-meta').textContent =
    `${res.start_date} ~ ${res.end_date}`;

  // 渲染本次回测的净值曲线
  renderEquityChart(res.equity || []);
}

function renderEquityChart(equity) {
  const el = document.getElementById('picker-current-chart');
  if (!el || !equity.length) return;
  if (!_currentDetailChart) _currentDetailChart = echarts.init(el);
  const dates = equity.map(e => e.date);
  const values = equity.map(e => e.total_value);
  const returns = equity.map(e => e.return_pct);
  _currentDetailChart.setOption({
    tooltip: { trigger: 'axis' },
    legend: { data: ['总资产', '收益率%'], top: 4, textStyle: { fontSize: 12 } },
    grid: { left: 60, right: 60, top: 36, bottom: 28 },
    xAxis: { type: 'category', data: dates, axisLabel: { fontSize: 11 } },
    yAxis: [
      { type: 'value', name: '资产', position: 'left', scale: true, axisLabel: { fontSize: 11 } },
      { type: 'value', name: '%', position: 'right', axisLabel: { fontSize: 11 } },
    ],
    series: [
      { name: '总资产', type: 'line', smooth: true, data: values,
        itemStyle: { color: '#2563eb' }, areaStyle: { color: 'rgba(37,99,235,0.08)' } },
      { name: '收益率%', type: 'line', smooth: true, yAxisIndex: 1, data: returns,
        itemStyle: { color: '#e23b52' } },
    ],
  });
}

// ─────────────────────────────────────────────
// 历史回测列表
// ─────────────────────────────────────────────
async function loadRuns() {
  try {
    const data = await apiGet('/api/picker/runs');
    renderRuns(data || []);
  } catch (e) {
    showToast('加载历史失败: ' + e.message, 'error');
  }
}

function renderRuns(runs) {
  const tbody = document.querySelector('#picker-runs-table tbody');
  if (!runs.length) {
    tbody.innerHTML = '<tr><td colspan="11" style="text-align:center;color:var(--text3);padding:14px;">暂无回测记录</td></tr>';
    return;
  }
  tbody.innerHTML = runs.map(r => {
    const retCls = colorClass(r.return_pct);
    return `
      <tr>
        <td><input type="checkbox" class="picker-run-check" data-id="${r.id}" /></td>
        <td>${r.id}</td>
        <td>${r.strategy_name}</td>
        <td>${r.start_date} ~ ${r.end_date}</td>
        <td class="num">${fmt(r.init_cash)}</td>
        <td class="num">${fmt(r.final_value)}</td>
        <td class="num ${retCls}">${pctStr(r.return_pct)}</td>
        <td class="num">${r.max_drawdown.toFixed(2)}%</td>
        <td class="num">${r.sharpe.toFixed(3)}</td>
        <td class="num">${(r.win_rate * 100).toFixed(1)}%</td>
        <td class="num">${r.n_trades}</td>
      </tr>
    `;
  }).join('');
}

// ─────────────────────────────────────────────
// 勾选历史记录 → 加载明细（交易 + 持仓）
// ─────────────────────────────────────────────
async function onRunCheckChange(checkbox) {
  if (!checkbox.checked) return;
  const runId = parseInt(checkbox.dataset.id);
  try {
    const detail = await apiGet(`/api/picker/run/${runId}/detail`);
    renderDetailTables(detail);
  } catch (e) {
    showToast('加载明细失败: ' + e.message, 'error');
  }
}

function renderDetailTables(detail) {
  // 标题
  const titleEl = document.getElementById('picker-detail-title');
  if (titleEl) {
    titleEl.textContent = `Run #${detail.run_id} · ${detail.strategy_name}`;
  }

  // 持仓表
  const posTbody = document.querySelector('#picker-positions-table tbody');
  const positions = detail.positions || [];
  if (!positions.length) {
    posTbody.innerHTML = '<tr><td colspan="8" style="text-align:center;color:var(--text3);padding:14px;">无持仓</td></tr>';
  } else {
    posTbody.innerHTML = positions.map(p => {
      const pnlCls = colorClass(p.pnl || 0);
      const pctCls = colorClass(p.pnl_pct || 0);
      return `
        <tr>
          <td>${p.symbol}</td>
          <td>${p.name || '—'}</td>
          <td class="num">${p.qty}</td>
          <td class="num">${fmt(p.avg_cost)}</td>
          <td class="num">${fmt(p.current_price)}</td>
          <td class="num">${fmt(p.market_value)}</td>
          <td class="num ${pnlCls}">${(p.pnl || 0) >= 0 ? '+' : ''}${fmt(p.pnl || 0)}</td>
          <td class="num ${pctCls}">${pctStr(p.pnl_pct || 0)}</td>
        </tr>
      `;
    }).join('');
  }

  // 交易表
  const trTbody = document.querySelector('#picker-trades-table tbody');
  const trades = detail.trades || [];
  const metaEl = document.getElementById('picker-trades-meta');
  if (metaEl) metaEl.textContent = `共 ${trades.length} 条`;

  if (!trades.length) {
    trTbody.innerHTML = '<tr><td colspan="10" style="text-align:center;color:var(--text3);padding:14px;">无交易记录</td></tr>';
    return;
  }
  // 只显示最近 100 条
  const recent = trades.slice(-100).reverse();
  trTbody.innerHTML = recent.map(t => {
    const sideText = t.action === 'buy' ? '买入' : '卖出';
    const sideCls = t.action === 'buy' ? 'up' : 'down';
    const pnlStr = t.pnl == null ? '—' : `${t.pnl >= 0 ? '+' : ''}${fmt(t.pnl)}`;
    const pnlCls = t.pnl == null ? '' : colorClass(t.pnl);
    return `
      <tr>
        <td>${t.date}</td>
        <td class="${sideCls}" style="font-weight:600;">${sideText}</td>
        <td>${t.symbol}</td>
        <td>${t.name || '—'}</td>
        <td class="num">${fmt(t.price)}</td>
        <td class="num">${t.qty}</td>
        <td class="num">${fmt(t.amount)}</td>
        <td class="num">${fmt(t.fee)}</td>
        <td class="num ${pnlCls}">${pnlStr}</td>
        <td>${t.reason || '—'}</td>
      </tr>
    `;
  }).join('');
}

// ─────────────────────────────────────────────
// 策略对比
// ─────────────────────────────────────────────
function onCompareSelected() {
  const ids = Array.from(document.querySelectorAll('.picker-run-check:checked'))
    .map(cb => parseInt(cb.dataset.id));
  if (ids.length < 1) return showToast('请至少勾选 1 条记录', 'error');

  apiGet(`/api/picker/compare?ids=${ids.join(',')}`).then(data => {
    renderCompareChart(data);
    renderCompareReturnChart(data);
    renderCompareTable(data);
  }).catch(e => showToast('对比失败: ' + e.message, 'error'));
}

function renderCompareChart(runs) {
  const el = document.getElementById('picker-compare-chart');
  if (!_compareChart) _compareChart = echarts.init(el);
  const allDates = new Set();
  runs.forEach(r => (r.equity || []).forEach(e => allDates.add(e.date)));
  const dates = Array.from(allDates).sort();

  const series = runs.map((r, idx) => {
    const eqMap = {};
    (r.equity || []).forEach(e => eqMap[e.date] = e.total_value);
    let last = null;
    const data = dates.map(d => {
      if (eqMap[d] != null) last = eqMap[d];
      return last;
    });
    return {
      name: `${r.strategy_name}#${r.run_id}`,
      type: 'line', smooth: true, data,
      itemStyle: { color: COMPARE_COLORS[idx % COMPARE_COLORS.length] },
      lineStyle: { width: 1.8 }, symbol: 'none',
    };
  });

  _compareChart.setOption({
    tooltip: { trigger: 'axis' },
    legend: { top: 4, textStyle: { fontSize: 12 } },
    grid: { left: 60, right: 20, top: 36, bottom: 28 },
    xAxis: { type: 'category', data: dates, axisLabel: { fontSize: 11 } },
    yAxis: { type: 'value', name: '总资产', scale: true, axisLabel: { fontSize: 11 } },
    series,
  }, true);
}

function renderCompareReturnChart(runs) {
  const el = document.getElementById('picker-compare-return-chart');
  if (!_compareReturnChart) _compareReturnChart = echarts.init(el);
  const allDates = new Set();
  runs.forEach(r => (r.equity || []).forEach(e => allDates.add(e.date)));
  const dates = Array.from(allDates).sort();

  const series = runs.map((r, idx) => {
    const eqMap = {};
    (r.equity || []).forEach(e => eqMap[e.date] = e.return_pct);
    let last = null;
    const data = dates.map(d => {
      if (eqMap[d] != null) last = eqMap[d];
      return last;
    });
    return {
      name: `${r.strategy_name}#${r.run_id}`,
      type: 'line', smooth: true, data,
      itemStyle: { color: COMPARE_COLORS[idx % COMPARE_COLORS.length] },
      lineStyle: { width: 1.8 }, symbol: 'none',
      markLine: r.return_pct >= 0 ? {
        symbol: 'none', silent: true,
        data: [{ yAxis: 0, lineStyle: { color: '#94a9c4', type: 'dashed', width: 1 } }],
      } : undefined,
    };
  });

  _compareReturnChart.setOption({
    tooltip: {
      trigger: 'axis',
      valueFormatter: v => v == null ? '-' : `${v.toFixed(2)}%`,
    },
    legend: { top: 4, textStyle: { fontSize: 12 } },
    grid: { left: 50, right: 20, top: 36, bottom: 28 },
    xAxis: { type: 'category', data: dates, axisLabel: { fontSize: 11 } },
    yAxis: {
      type: 'value', name: '收益率%', scale: true,
      axisLabel: { formatter: '{value}%', fontSize: 11 },
    },
    series,
  }, true);
}

function renderCompareTable(runs) {
  const el = document.getElementById('picker-compare-detail');
  el.innerHTML = runs.map(r => {
    const retCls = colorClass(r.return_pct);
    return `
      <tr>
        <td>${r.run_id}</td>
        <td>${r.strategy_name}</td>
        <td>${r.start_date} ~ ${r.end_date}</td>
        <td class="num">${fmt(r.init_cash)}</td>
        <td class="num">${fmt(r.final_value)}</td>
        <td class="num ${retCls}">${pctStr(r.return_pct)}</td>
        <td class="num">${r.max_drawdown.toFixed(2)}%</td>
        <td class="num">${r.sharpe.toFixed(3)}</td>
        <td class="num">${(r.win_rate * 100).toFixed(1)}%</td>
        <td class="num">${r.n_trades}</td>
      </tr>
    `;
  }).join('');
}
