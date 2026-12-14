'use strict';

/**
 * 策略优化模块：网格搜索自动寻找最优参数组合。
 *
 * 支持三个模块：
 *  - paper_strategy: 固定池选时策略
 *  - stock_picker: 全市场选股策略
 *  - limit_up_predictor: 涨停预测模型
 *
 * 优化目标：综合得分 = 0.6×收益率 - 0.4×最大回撤（predictor 用命中率）
 * 流程：选模块→选策略→勾选待优化参数→开始优化→进度条→结果排名表
 */

import { apiGet, apiPost } from './api.js';
import { showToast, fmt, colorClass, pctStr } from './utils.js';

let _pollingTimer = null;
let _currentStrategies = [];  // 当前模块的策略列表（含参数 schema）
let _modulesLoaded = false;

// ─────────────────────────────────────────────
// 初始化
// ─────────────────────────────────────────────
export async function initOptimizerView() {
  bindEvents();
  if (!_modulesLoaded) {
    await loadModules();
    _modulesLoaded = true;
  }
}

function bindEvents() {
  const root = document.getElementById('view-optimizer');
  if (!root || root.dataset.bound === '1') return;
  root.dataset.bound = '1';

  root.querySelector('#optimizer-module').addEventListener('change', onModuleChange);
  root.querySelector('#optimizer-strategy').addEventListener('change', onStrategyChange);
  root.querySelector('#optimizer-run-btn').addEventListener('click', onRun);
  root.querySelector('#optimizer-history-btn').addEventListener('click', onShowHistory);
  root.querySelector('#optimizer-history-close').addEventListener('click', () => {
    document.getElementById('optimizer-history-panel').style.display = 'none';
  });
}

// ─────────────────────────────────────────────
// 加载模块列表
// ─────────────────────────────────────────────
async function loadModules() {
  try {
    const data = await apiGet('/api/optimize/modules');
    const sel = document.getElementById('optimizer-module');
    sel.innerHTML = '<option value="">— 选择模块 —</option>' +
      data.map(m => `<option value="${m.id}">${m.name}</option>`).join('');
  } catch (e) {
    showToast('加载模块失败: ' + e.message, 'error');
  }
}

// ─────────────────────────────────────────────
// 模块切换 → 加载策略列表
// ─────────────────────────────────────────────
async function onModuleChange() {
  const module = document.getElementById('optimizer-module').value;
  const stratSel = document.getElementById('optimizer-strategy');
  const paramsEl = document.getElementById('optimizer-params');
  stratSel.innerHTML = '<option value="">— 选择策略 —</option>';
  paramsEl.innerHTML = '<span class="form-hint">选择策略后显示可调参数</span>';
  updateGridPreview(0);
  if (!module) {
    _currentStrategies = [];
    return;
  }
  try {
    _currentStrategies = await apiGet(`/api/optimize/strategies?module=${module}`);
    stratSel.innerHTML = '<option value="">— 选择策略 —</option>' +
      _currentStrategies.map(s => `<option value="${s.id}">${s.name}</option>`).join('');
  } catch (e) {
    showToast('加载策略失败: ' + e.message, 'error');
  }
}

// ─────────────────────────────────────────────
// 策略切换 → 渲染参数勾选列表
// ─────────────────────────────────────────────
function onStrategyChange() {
  const sid = document.getElementById('optimizer-strategy').value;
  const paramsEl = document.getElementById('optimizer-params');
  if (!sid) {
    paramsEl.innerHTML = '<span class="form-hint">选择策略后显示可调参数</span>';
    updateGridPreview(0);
    return;
  }
  const strat = _currentStrategies.find(s => s.id === sid);
  if (!strat || !strat.params) {
    paramsEl.innerHTML = '<span class="form-hint">该策略无可调参数</span>';
    updateGridPreview(0);
    return;
  }
  // 渲染参数勾选列表
  // 策略参数默认勾选；风控参数（is_risk）默认不勾选（用默认值），避免组合数爆炸
  paramsEl.innerHTML = Object.entries(strat.params).map(([name, schema]) => {
    const isRisk = schema.is_risk === true;
    const checked = isRisk ? '' : 'checked';
    const riskTag = isRisk ? '<span class="risk-tag">风控</span>' : '';
    const riskCls = isRisk ? ' optimizer-param-risk' : '';
    return `<div class="optimizer-param-item${riskCls}">
      <input type="checkbox" id="opt-param-${name}" data-param="${name}" ${checked} />
      <span class="param-name">${name}</span>
      ${riskTag}
      <span class="param-desc">${escapeHtml(schema.desc || '')}</span>
      <span class="param-default">默认 ${schema.default} [${schema.min}~${schema.max}]</span>
    </div>`;
  }).join('');

  // 勾选变化时更新网格预览
  paramsEl.querySelectorAll('input[type="checkbox"]').forEach(cb => {
    cb.addEventListener('change', updateGridPreviewFromUI);
  });
  updateGridPreviewFromUI();
}

// ─────────────────────────────────────────────
// 网格组合数预览
// ─────────────────────────────────────────────
function getSelectedParams() {
  const sid = document.getElementById('optimizer-strategy').value;
  if (!sid) return {};
  const strat = _currentStrategies.find(s => s.id === sid);
  if (!strat) return {};
  const selected = {};
  // 对勾选的参数，传空数组让后端自动生成候选值
  document.querySelectorAll('#optimizer-params input[type="checkbox"]:checked').forEach(cb => {
    const name = cb.dataset.param;
    selected[name] = [];  // 空数组 = 后端自动生成 4 个候选值
  });
  return selected;
}

async function updateGridPreviewFromUI() {
  const module = document.getElementById('optimizer-module').value;
  const sid = document.getElementById('optimizer-strategy').value;
  if (!module || !sid) {
    updateGridPreview(0);
    return;
  }
  const selected = getSelectedParams();
  const checkedCount = Object.keys(selected).length;
  if (checkedCount === 0) {
    updateGridPreview(0, '请至少勾选一个参数');
    return;
  }
  try {
    const data = await apiPost('/api/optimize/preview_grid', {
      module, strategy_id: sid, selected,
    });
    updateGridPreview(data.n_combos);
  } catch (e) {
    updateGridPreview(0, '预览失败');
  }
}

function updateGridPreview(n, msg) {
  const el = document.getElementById('optimizer-grid-preview');
  if (n === 0) {
    el.textContent = msg || '—';
    el.classList.remove('warn');
    return;
  }
  el.textContent = `${n} 组参数组合`;
  el.classList.toggle('warn', n > 50);  // 超过 50 组警告
}

// ─────────────────────────────────────────────
// 进度条
// ─────────────────────────────────────────────
function showProgress(title = '网格搜索进行中') {
  const panel = document.getElementById('optimizer-progress-panel');
  document.getElementById('optimizer-progress-title').textContent = title;
  updateProgress(0, '排队中...');
  panel.classList.remove('done', 'error');
  panel.style.display = '';
}

function hideProgress() {
  setTimeout(() => {
    const panel = document.getElementById('optimizer-progress-panel');
    if (panel) panel.style.display = 'none';
  }, 1500);
}

function updateProgress(pct, msg) {
  const fill = document.getElementById('optimizer-progress-fill');
  const pctEl = document.getElementById('optimizer-progress-pct');
  const msgEl = document.getElementById('optimizer-progress-msg');
  const panel = document.getElementById('optimizer-progress-panel');
  if (fill) fill.style.width = pct + '%';
  if (pctEl) pctEl.textContent = pct + '%';
  if (msgEl && msg) msgEl.textContent = msg;
  if (panel) panel.classList.remove('done', 'error');
}

function markProgressDone(msg) {
  const panel = document.getElementById('optimizer-progress-panel');
  const fill = document.getElementById('optimizer-progress-fill');
  const pctEl = document.getElementById('optimizer-progress-pct');
  const msgEl = document.getElementById('optimizer-progress-msg');
  if (fill) fill.style.width = '100%';
  if (pctEl) pctEl.textContent = '100%';
  if (msgEl && msg) msgEl.textContent = msg;
  if (panel) panel.classList.add('done');
}

function markProgressError(msg) {
  const panel = document.getElementById('optimizer-progress-panel');
  const msgEl = document.getElementById('optimizer-progress-msg');
  if (msgEl && msg) msgEl.textContent = msg;
  if (panel) panel.classList.add('error');
}

function pollJob(jobId, onDone, onError) {
  if (_pollingTimer) clearInterval(_pollingTimer);
  _pollingTimer = setInterval(async () => {
    try {
      const job = await apiGet(`/api/optimize/job/${jobId}`);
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
    } catch (_) { /* 瞬时错误，继续 */ }
  }, 1000);
}

// ─────────────────────────────────────────────
// 开始优化
// ─────────────────────────────────────────────
async function onRun() {
  const module = document.getElementById('optimizer-module').value;
  const sid = document.getElementById('optimizer-strategy').value;
  const start = document.getElementById('optimizer-start').value;
  const end = document.getElementById('optimizer-end').value;
  const cash = parseFloat(document.getElementById('optimizer-cash').value);
  const maxDd = parseFloat(document.getElementById('optimizer-max-dd').value) || 25;
  if (!module || !sid) {
    showToast('请选择模块和策略', 'error');
    return;
  }
  if (!start || !end) {
    showToast('请选择回测区间', 'error');
    return;
  }
  const selected = getSelectedParams();
  if (Object.keys(selected).length === 0) {
    showToast('请至少勾选一个待优化参数', 'error');
    return;
  }

  const btn = document.getElementById('optimizer-run-btn');
  btn.disabled = true;
  const oldText = btn.textContent;
  btn.textContent = '优化中...';

  showProgress('网格搜索');
  try {
    const data = await apiPost('/api/optimize/run', {
      module, strategy_id: sid,
      start_date: start, end_date: end,
      init_cash: cash || 1_000_000,
      max_drawdown: maxDd,
      selected,
    });
    showToast(`已启动优化：${data.n_combos} 组参数`, '');
    pollJob(data.job_id, (result) => {
      btn.disabled = false;
      btn.textContent = oldText;
      if (result) {
        renderResults(result);
      }
      hideProgress();
    }, (errMsg) => {
      btn.disabled = false;
      btn.textContent = oldText;
      showToast('优化失败: ' + errMsg, 'error');
      hideProgress();
    });
  } catch (e) {
    btn.disabled = false;
    btn.textContent = oldText;
    showToast('启动优化失败: ' + e.message, 'error');
    hideProgress();
  }
}

// ─────────────────────────────────────────────
// 渲染结果
// ─────────────────────────────────────────────
function renderResults(data) {
  const results = data.results || [];
  if (results.length === 0) {
    showToast('无有效结果', 'error');
    return;
  }

  // 最优结果卡片
  const best = data.best || results[0];
  renderBestCards(best, data.module);

  // 全部结果表
  const metaEl = document.getElementById('optimizer-results-meta');
  const nElim = data.n_eliminated || 0;
  metaEl.textContent = `${data.module} / ${data.strategy_id} · ${data.n_combos} 组 · `
    + `淘汰 ${nElim} 组 · 回撤阈值 ${data.max_drawdown || 25}% · `
    + `${data.start_date} ~ ${data.end_date}`;

  const tbody = document.querySelector('#optimizer-results-table tbody');
  tbody.innerHTML = results.map((r, i) => {
    const m = r.metrics || {};
    const isPredictor = data.module === 'limit_up_predictor';
    const retText = isPredictor ? '—' : (m.return_pct != null ? fmt(m.return_pct, 2) : '—');
    const ddText = isPredictor ? '—' : (m.max_drawdown != null ? fmt(m.max_drawdown, 2) : '—');
    const winText = isPredictor ? '—' : (m.win_rate != null ? (m.win_rate * 100).toFixed(1) : '—');
    const sharpeText = isPredictor ? '—' : (m.sharpe != null ? fmt(m.sharpe, 2) : '—');
    const paramStr = Object.entries(r.params || {}).map(([k, v]) => `${k}=${v}`).join(', ');
    const statusCell = r.ok
      ? '<span style="color:var(--up,#16a34a);">✓</span>'
      : `<span style="color:var(--down,#e23b52);" title="${escapeHtml(r.error || '')}">✗</span>`;
    // 风控列：淘汰标记 + 止损/熔断触发次数
    const isEliminated = m.eliminated === true;
    let riskCell;
    if (isEliminated) {
      riskCell = '<span style="color:var(--down,#e23b52);font-weight:600;">淘汰</span>';
    } else if (isPredictor) {
      riskCell = '—';
    } else {
      const nSl = m.n_stop_loss || 0;
      const nCb = m.n_circuit || 0;
      if (nSl > 0 || nCb > 0) {
        const parts = [];
        if (nSl > 0) parts.push(`止损${nSl}`);
        if (nCb > 0) parts.push(`熔断${nCb}`);
        const color = nCb > 0 ? 'var(--down,#e23b52)' : 'var(--text2)';
        riskCell = `<span style="color:${color};font-size:11px;">${parts.join('/')}</span>`;
      } else if (m.max_drawdown > 15) {
        riskCell = '<span style="color:var(--down,#e23b52);">⚠</span>';
      } else {
        riskCell = '<span style="color:var(--up,#16a34a);">✓</span>';
      }
    }
    const scoreClass = i === 0 && !isEliminated ? 'up' : (i < 3 && !isEliminated ? '' : 'text2');
    const rowStyle = isEliminated ? 'opacity:0.5;' : '';
    return `<tr style="${rowStyle}">
      <td class="num"><b class="${scoreClass}">${i + 1}</b></td>
      <td style="font-size:11.5px;">${escapeHtml(paramStr)}</td>
      <td class="num"><b>${isEliminated ? '—' : fmt(m.score, 4)}</b></td>
      <td class="num ${colorClass(m.return_pct)}">${retText}</td>
      <td class="num ${m.max_drawdown > 20 ? 'down' : ''}">${ddText}</td>
      <td class="num">${winText}</td>
      <td class="num">${sharpeText}</td>
      <td class="num">${m.n_trades || 0}</td>
      <td>${statusCell}</td>
      <td>${riskCell}</td>
    </tr>`;
  }).join('');
}

function renderBestCards(best, module) {
  const panel = document.getElementById('optimizer-best-panel');
  panel.style.display = '';
  const cards = panel.querySelectorAll('.summary-card');
  const m = best.metrics || {};
  const isPredictor = module === 'limit_up_predictor';

  if (isPredictor) {
    cards[0].querySelector('.summary-value').textContent = fmt(m.hit_rate * 100, 2) + '%';
    cards[0].querySelector('.summary-sub').textContent = '命中率';
    cards[1].querySelector('.summary-value').textContent = m.n_days || '—';
    cards[1].querySelector('.summary-sub').textContent = '回测天数';
    cards[2].querySelector('.summary-value').textContent = m.n_trades || 0;
    cards[2].querySelector('.summary-sub').textContent = '总预测数';
    cards[3].querySelector('.summary-value').textContent = '—';
    cards[3].querySelector('.summary-sub').textContent = '—';
  } else {
    cards[0].querySelector('.summary-value').textContent = fmt(m.score, 4);
    cards[0].querySelector('.summary-sub').textContent = '综合得分';
    cards[1].querySelector('.summary-value').textContent = fmt(m.return_pct, 2) + '%';
    cards[1].querySelector('.summary-sub').textContent = colorClass(m.return_pct) === 'up' ? '盈利' : '亏损';
    cards[2].querySelector('.summary-value').textContent = fmt(m.max_drawdown, 2) + '%';
    cards[2].querySelector('.summary-sub').textContent = m.max_drawdown > 20 ? '高风险' : '可控';
    const winText = m.win_rate != null ? (m.win_rate * 100).toFixed(1) + '%' : '—';
    cards[3].querySelector('.summary-value').textContent = `${winText} / ${m.n_trades || 0}`;
    cards[3].querySelector('.summary-sub').textContent = '胜率 / 交易数';
  }

  // 最优参数标签（风控参数用橙色高亮）
  const paramsEl = document.getElementById('optimizer-best-params');
  paramsEl.innerHTML = '<span style="color:var(--text2);font-size:12px;margin-right:8px;">最优参数：</span>' +
    Object.entries(best.params || {}).map(([k, v]) => {
      const riskCls = k.startsWith('risk_') ? ' param-tag-risk' : '';
      return `<span class="param-tag${riskCls}">${k}=<b>${v}</b></span>`;
    }).join('');

  const metaEl = document.getElementById('optimizer-best-meta');
  metaEl.textContent = `综合得分 ${fmt(m.score, 4)}`;
}

// ─────────────────────────────────────────────
// 历史记录
// ─────────────────────────────────────────────
async function onShowHistory() {
  const panel = document.getElementById('optimizer-history-panel');
  panel.style.display = '';
  const tbody = document.querySelector('#optimizer-history-table tbody');
  tbody.innerHTML = '<tr data-loading-text><td colspan="8" style="text-align:center;color:var(--text2);">加载中...</td></tr>';
  try {
    const data = await apiGet('/api/optimize/history?limit=20');
    if (!data || data.length === 0) {
      tbody.innerHTML = '<tr><td colspan="8" style="text-align:center;color:var(--text2);">暂无历史记录</td></tr>';
      return;
    }
    tbody.innerHTML = data.map(r => {
      const paramStr = Object.entries(r.best_params || {}).map(([k, v]) => `${k}=${v}`).join(', ');
      return `<tr>
        <td class="num">${r.id}</td>
        <td>${r.module}</td>
        <td>${r.strategy_id}</td>
        <td>${r.start_date} ~ ${r.end_date}</td>
        <td class="num">${r.n_combos}</td>
        <td class="num"><b>${fmt(r.best_score, 4)}</b></td>
        <td style="font-size:11px;">${escapeHtml(paramStr)}</td>
        <td>${r.created_at}</td>
      </tr>`;
    }).join('');
  } catch (e) {
    tbody.innerHTML = `<tr><td colspan="8" style="text-align:center;color:var(--down);">加载失败: ${escapeHtml(e.message)}</td></tr>`;
  }
}

// ─────────────────────────────────────────────
// 工具
// ─────────────────────────────────────────────
function escapeHtml(s) {
  if (s == null) return '';
  return String(s).replace(/[&<>"']/g, c => ({
    '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;',
  }[c]));
}
