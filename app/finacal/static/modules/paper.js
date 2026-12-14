'use strict';

/**
 * 模拟实盘模块：手工下单、持仓联动、净值曲线、可同步到 QMT 实盘。
 * 走独立 /api/paper/* 接口，与 core/sim.py（策略自动模拟）和 routes/portfolio.py（简单交易记录）隔离。
 * 另含策略对比功能：可选不同内置策略跑到 paper 账户，结果持久化供横向对比。
 */

import { apiGet, apiPost } from './api.js';
import { showToast, fmt, fmtVol, colorClass, pctStr } from './utils.js';
import { State } from './state.js';

let _compareChart = null;
let _compareReturnChart = null;
let _strategies = [];

// ─────────────────────────────────────────────
// 初始化
// ─────────────────────────────────────────────
export async function initPaperView() {
  bindEvents();
  bindStrategyEvents();
  fillSymbolList();
  await Promise.all([loadSummary(), loadStrategies(), loadRuns()]);
}

function fillSymbolList() {
  const dl = document.getElementById('paper-symbol-list');
  if (!dl) return;
  const opts = (State.stockList || []).slice(0, 600).map(s =>
    `<option value="${s.symbol}">${s.name || ''}</option>`
  ).join('');
  dl.innerHTML = opts;
}

function bindEvents() {
  const root = document.getElementById('view-paper');
  if (!root || root.dataset.bound === '1') return;
  root.dataset.bound = '1';

  root.querySelector('#paper-refresh').addEventListener('click', loadSummary);
  root.querySelector('#paper-submit-order').addEventListener('click', onSubmitOrder);
  root.querySelector('#paper-reset-btn').addEventListener('click', onReset);
  root.querySelector('#paper-sync-btn').addEventListener('click', onSyncQmt);
  root.querySelector('#paper-sync-all').addEventListener('change', onSyncSelectAll);

  // 价格/数量变化时预览
  ['paper-order-price', 'paper-order-quantity', 'paper-order-side'].forEach(id => {
    const el = document.getElementById(id);
    if (el) el.addEventListener('input', updateOrderPreview);
  });

  // 代码失焦时自动补名称
  const symInput = document.getElementById('paper-order-symbol');
  if (symInput) {
    symInput.addEventListener('blur', autoFillName);
    symInput.addEventListener('input', () => {
      const nameEl = document.getElementById('paper-order-name');
      if (nameEl) nameEl.value = '';
    });
  }
}

// ─────────────────────────────────────────────
// 概况加载
// ─────────────────────────────────────────────
async function loadSummary() {
  try {
    const data = await apiGet('/api/paper/summary');
    renderSummaryCards(data);
    renderPositions(data.positions || []);
    renderTrades(data.trades || []);
    renderStats(data.stats || {});
  } catch (e) {
    showToast('加载模拟实盘失败: ' + e.message, 'error');
  }
}

function renderSummaryCards(data) {
  const acc = data.account || {};
  const stats = data.stats || {};
  const cls = colorClass(acc.return_pct);
  const el = document.getElementById('paper-summary-cards');
  const cards = [
    { label: '总资产', value: fmt(acc.total_value), sub: `初始 ${fmt(acc.init_cash)}` },
    { label: '可用资金', value: fmt(acc.cash), sub: `${acc.n_positions || 0} 只持仓` },
    { label: '持仓市值', value: fmt(acc.position_value), sub: '实时估值' },
    { label: '总收益率', value: pctStr(acc.return_pct), sub: `最大回撤 ${fmt(stats.max_drawdown || 0)}%`, cls },
  ];
  el.innerHTML = cards.map(c => `
    <div class="summary-card">
      <div class="summary-label">${c.label}</div>
      <div class="summary-value ${c.cls || ''}">${c.value}</div>
      <div class="summary-sub">${c.sub}</div>
    </div>
  `).join('');
}

function renderStats(stats) {
  const el = document.getElementById('paper-equity-meta');
  if (el) {
    el.textContent = `交易 ${stats.n_trades || 0} 次 · 买 ${stats.n_buy || 0} / 卖 ${stats.n_sell || 0} ` +
                     `· 胜率 ${((stats.win_rate || 0) * 100).toFixed(1)}% · 已实现盈亏 ${fmt(stats.realized_pnl || 0)}`;
  }
}

function renderPositions(positions) {
  const tbody = document.querySelector('#paper-positions-table tbody');
  if (!positions.length) {
    tbody.innerHTML = '<tr><td colspan="9" style="text-align:center;color:var(--text3);padding:14px;">暂无持仓</td></tr>';
    return;
  }
  tbody.innerHTML = positions.map(p => {
    const pnlCls = colorClass(p.pnl);
    const pctCls = colorClass(p.pnl_pct);
    return `
      <tr data-symbol="${p.symbol}">
        <td>${p.symbol}</td>
        <td>${p.name || '—'}</td>
        <td class="num">${p.qty}</td>
        <td class="num">${fmt(p.avg_cost)}</td>
        <td class="num">${fmt(p.current_price)}</td>
        <td class="num">${fmt(p.market_value)}</td>
        <td class="num ${pnlCls}">${p.pnl >= 0 ? '+' : ''}${fmt(p.pnl)}</td>
        <td class="num ${pctCls}">${pctStr(p.pnl_pct)}</td>
        <td><button class="btn-sm paper-quick-sell" data-symbol="${p.symbol}" data-name="${p.name || ''}" data-price="${p.current_price}" data-qty="${p.qty}">卖出</button></td>
      </tr>
    `;
  }).join('');
  // 绑定快速卖出
  tbody.querySelectorAll('.paper-quick-sell').forEach(btn => {
    btn.addEventListener('click', () => {
      document.getElementById('paper-order-symbol').value = btn.dataset.symbol;
      document.getElementById('paper-order-name').value = btn.dataset.name;
      document.getElementById('paper-order-side').value = 'sell';
      document.getElementById('paper-order-price').value = btn.dataset.price;
      document.getElementById('paper-order-quantity').value = '';
      document.getElementById('paper-order-quantity').focus();
      updateOrderPreview();
    });
  });
}

function renderTrades(trades) {
  const tbody = document.querySelector('#paper-trades-table tbody');
  const metaEl = document.getElementById('paper-trades-meta');
  if (metaEl) metaEl.textContent = `最近 ${trades.length} 条`;

  if (!trades.length) {
    tbody.innerHTML = '<tr><td colspan="12" style="text-align:center;color:var(--text3);padding:14px;">暂无交易记录</td></tr>';
    return;
  }
  tbody.innerHTML = trades.map(t => {
    const sideText = t.action === 'buy' ? '买入' : '卖出';
    const sideCls = t.action === 'buy' ? 'up' : 'down';
    const pnlStr = t.pnl === null ? '—' : `${t.pnl >= 0 ? '+' : ''}${fmt(t.pnl)}`;
    const pnlCls = t.pnl === null ? '' : colorClass(t.pnl);
    const pctStr_ = t.pnl_pct === null ? '—' : pctStr(t.pnl_pct);
    const pctCls = t.pnl_pct === null ? '' : colorClass(t.pnl_pct);
    const syncCell = t.synced
      ? `<span class="paper-synced" title="QMT 订单号: ${t.qmt_order_id || ''}">已同步</span>`
      : `<input type="checkbox" class="paper-sync-check" data-id="${t.id}" />`;
    return `
      <tr>
        <td style="text-align:center;">${syncCell}</td>
        <td>${t.date}</td>
        <td class="${sideCls}" style="font-weight:600;">${sideText}</td>
        <td>${t.symbol}</td>
        <td>${t.name || '—'}</td>
        <td class="num">${fmt(t.price)}</td>
        <td class="num">${t.qty}</td>
        <td class="num">${fmt(t.amount)}</td>
        <td class="num">${fmt(t.fee)}</td>
        <td class="num ${pnlCls}">${pnlStr}</td>
        <td class="num ${pctCls}">${pctStr_}</td>
        <td>${t.synced ? '✓' : '—'}</td>
      </tr>
    `;
  }).join('');
}

// ─────────────────────────────────────────────
// 下单
// ─────────────────────────────────────────────
function updateOrderPreview() {
  const price = parseFloat(document.getElementById('paper-order-price').value) || 0;
  const qty = parseInt(document.getElementById('paper-order-quantity').value) || 0;
  const side = document.getElementById('paper-order-side').value;
  const el = document.getElementById('paper-order-preview');
  if (price <= 0 || qty <= 0) {
    el.textContent = '预计金额：— · 预计费用：—';
    return;
  }
  const amount = price * qty;
  const fee = side === 'sell'
    ? amount * 0.0003 + amount * 0.001
    : amount * 0.0003;
  el.textContent = `预计金额：${fmt(amount)} · 预计费用：${fmt(fee)}`;
}

async function autoFillName() {
  const symbol = document.getElementById('paper-order-symbol').value.trim();
  const nameEl = document.getElementById('paper-order-name');
  if (!symbol || nameEl.value) return;
  // 从前端缓存的股票列表中查找名称
  const found = (State.stockList || []).find(s => s.symbol === symbol) ||
                (State.allStockList || []).find(s => s.symbol === symbol);
  if (found && found.name) {
    nameEl.value = found.name;
    return;
  }
  // 兜底查 watchlist
  try {
    const wl = await apiGet('/api/watchlist');
    const w = (wl || []).find(x => x.symbol === symbol);
    if (w && w.name) nameEl.value = w.name;
  } catch (e) { /* 静默 */ }
}

async function onSubmitOrder() {
  const symbol = document.getElementById('paper-order-symbol').value.trim();
  const name = document.getElementById('paper-order-name').value.trim();
  const side = document.getElementById('paper-order-side').value;
  const price = parseFloat(document.getElementById('paper-order-price').value);
  const qty = parseInt(document.getElementById('paper-order-quantity').value);

  if (!symbol) return showToast('请填写股票代码', 'error');
  if (!price || price <= 0) return showToast('价格必须 > 0', 'error');
  if (!qty || qty <= 0) return showToast('数量必须 > 0', 'error');
  if (qty % 100 !== 0) return showToast('A 股必须按 100 股整数倍下单', 'error');

  const sideText = side === 'buy' ? '买入' : '卖出';
  if (!window.confirm(`确认${sideText} ${symbol} ${qty} 股 @ ${price}？\n（模拟单，不会产生真实委托）`)) return;

  try {
    const res = await apiPost('/api/paper/order', { symbol, name, side, price, quantity: qty });
    let msg = `${sideText}成功：${symbol} ${qty}股 @ ${price}，费用 ${fmt(res.fee)}`;
    if (res.pnl !== undefined) msg += `，盈亏 ${res.pnl >= 0 ? '+' : ''}${fmt(res.pnl)}`;
    showToast(msg);
    // 清空数量
    document.getElementById('paper-order-quantity').value = '';
    updateOrderPreview();
    await loadSummary();
  } catch (e) {
    showToast('下单失败: ' + e.message, 'error');
  }
}

// ─────────────────────────────────────────────
// 重置
// ─────────────────────────────────────────────
async function onReset() {
  const initCash = parseFloat(document.getElementById('paper-reset-cash').value) || 1000000;
  if (!window.confirm(`确认重置模拟账户？\n初始资金：${fmt(initCash)}\n所有持仓、交易、净值将被清空！`)) return;
  try {
    await apiPost('/api/paper/reset', { init_cash: initCash });
    showToast('账户已重置');
    await loadSummary();
  } catch (e) {
    showToast('重置失败: ' + e.message, 'error');
  }
}

// ─────────────────────────────────────────────
// 同步到 QMT
// ─────────────────────────────────────────────
function onSyncSelectAll(e) {
  const checked = e.target.checked;
  document.querySelectorAll('.paper-sync-check').forEach(cb => {
    cb.checked = checked;
  });
}

async function onSyncQmt() {
  const ids = Array.from(document.querySelectorAll('.paper-sync-check:checked')).map(cb => parseInt(cb.dataset.id));
  if (ids.length === 0) return showToast('请勾选要同步的订单', 'error');
  if (!window.confirm(`确认把选中的 ${ids.length} 笔模拟单同步到 QMT 实盘？\n⚠️ 这将产生真实委托！`)) return;

  try {
    const res = await apiPost('/api/paper/sync_qmt', { trade_ids: ids, confirm: true });
    showToast(res.message || `同步完成：${res.data.n_ok}/${res.data.n_total}`);
    await loadSummary();
  } catch (e) {
    showToast('同步失败: ' + e.message, 'error');
  }
}


// ════════════════════════════════════════════
// 策略对比
// ════════════════════════════════════════════
function bindStrategyEvents() {
  const root = document.getElementById('view-paper');
  if (!root || root.dataset.stratBound === '1') return;
  root.dataset.stratBound = '1';

  root.querySelector('#paper-strategy-refresh').addEventListener('click', loadRuns);
  root.querySelector('#paper-strategy-select').addEventListener('change', onStrategyChange);
  root.querySelector('#paper-strategy-run').addEventListener('click', onRunStrategy);
  root.querySelector('#paper-compare-btn').addEventListener('click', onCompareSelected);
  root.querySelector('#paper-runs-all').addEventListener('change', e => {
    document.querySelectorAll('.paper-run-check').forEach(cb => cb.checked = e.target.checked);
  });
}

async function loadStrategies() {
  try {
    const data = await apiGet('/api/paper/strategies');
    _strategies = data || [];
    const sel = document.getElementById('paper-strategy-select');
    sel.innerHTML = _strategies.map(s =>
      `<option value="${s.id}">${s.name}</option>`
    ).join('');
    if (_strategies.length > 0) onStrategyChange();
  } catch (e) {
    showToast('加载策略失败: ' + e.message, 'error');
  }
}

function onStrategyChange() {
  const sel = document.getElementById('paper-strategy-select');
  const sid = sel.value;
  const s = _strategies.find(x => x.id === sid);
  if (!s) return;
  // 描述
  document.getElementById('paper-strategy-desc').textContent = s.desc;
  // 参数表单
  const paramsEl = document.getElementById('paper-strategy-params');
  paramsEl.innerHTML = Object.entries(s.params).map(([k, v]) => `
    <div class="form-group">
      <label>${v.desc}（${k}）</label>
      <input type="number" class="qmt-input paper-param" data-key="${k}"
             value="${v.default}" min="${v.min}" max="${v.max}" step="${k === 'boll_k' ? '0.1' : '1'}" />
    </div>
  `).join('');
}

async function onRunStrategy() {
  const sid = document.getElementById('paper-strategy-select').value;
  const startDate = document.getElementById('paper-strategy-start').value;
  const endDate = document.getElementById('paper-strategy-end').value;
  const initCash = parseFloat(document.getElementById('paper-strategy-cash').value) || 1000000;
  const params = {};
  document.querySelectorAll('.paper-param').forEach(inp => {
    const k = inp.dataset.key;
    const v = parseFloat(inp.value);
    params[k] = k === 'boll_k' ? v : Math.round(v);
  });

  if (!sid) return showToast('请选择策略', 'error');
  if (!startDate || !endDate) return showToast('请填写日期区间', 'error');

  const btn = document.getElementById('paper-strategy-run');
  btn.disabled = true;
  btn.textContent = '运行中...';
  try {
    const res = await apiPost('/api/paper/run_strategy', {
      strategy_id: sid, params, start_date: startDate, end_date: endDate, init_cash: initCash,
    });
    // 渲染本次结果
    renderCurrentRun(res);
    showToast(`策略完成：${res.strategy_name} 收益 ${pctStr(res.return_pct)}`);
    await Promise.all([loadRuns(), loadSummary()]);  // 策略跑了会重置 paper 账户，需刷新
  } catch (e) {
    showToast('策略运行失败: ' + e.message, 'error');
  } finally {
    btn.disabled = false;
    btn.textContent = '运行策略';
  }
}

function renderCurrentRun(res) {
  const el = document.getElementById('paper-strategy-current');
  const cls = colorClass(res.return_pct);
  const paramsStr = Object.entries(res.params || {}).map(([k, v]) => `${k}=${v}`).join(' · ');
  el.innerHTML = `
    <div class="paper-current-card">
      <div class="paper-current-title">${res.strategy_name} <span class="hint-badge">#${res.run_id}</span></div>
      <div class="paper-current-meta">${res.start_date} ~ ${res.end_date} · ${paramsStr}</div>
      <div class="paper-current-stats">
        <div><span class="summary-label">最终资产</span><span class="summary-value">${fmt(res.final_value)}</span></div>
        <div><span class="summary-label">收益率</span><span class="summary-value ${cls}">${pctStr(res.return_pct)}</span></div>
        <div><span class="summary-label">最大回撤</span><span class="summary-value">${fmt(res.max_drawdown)}%</span></div>
        <div><span class="summary-label">夏普比率</span><span class="summary-value">${res.sharpe}</span></div>
        <div><span class="summary-label">胜率</span><span class="summary-value">${(res.win_rate * 100).toFixed(1)}%</span></div>
        <div><span class="summary-label">交易数</span><span class="summary-value">${res.n_trades} (买${res.n_buys}/卖${res.n_sells})</span></div>
      </div>
    </div>
  `;
}

async function loadRuns() {
  try {
    const rows = await apiGet('/api/paper/runs');
    const tbody = document.querySelector('#paper-runs-table tbody');
    document.getElementById('paper-runs-meta').textContent = `共 ${rows.length} 条`;
    if (!rows.length) {
      tbody.innerHTML = '<tr><td colspan="10" style="text-align:center;color:var(--text3);padding:14px;">暂无历史回测，运行策略后将自动保存</td></tr>';
      return;
    }
    tbody.innerHTML = rows.map(r => {
      const retCls = colorClass(r.return_pct);
      const wrCls = colorClass(r.win_rate * 100);
      return `
        <tr>
          <td style="text-align:center;"><input type="checkbox" class="paper-run-check" data-id="${r.id}" /></td>
          <td>${r.id}</td>
          <td title="${r.params ? JSON.stringify(r.params) : ''}">${r.strategy_name}</td>
          <td class="num" style="font-size:11px;">${r.start_date}~${r.end_date}</td>
          <td class="num">${fmt(r.final_value)}</td>
          <td class="num ${retCls}">${pctStr(r.return_pct)}</td>
          <td class="num">${fmt(r.max_drawdown)}%</td>
          <td class="num">${r.sharpe}</td>
          <td class="num ${wrCls}">${(r.win_rate * 100).toFixed(1)}%</td>
          <td class="num">${r.n_trades}</td>
        </tr>
      `;
    }).join('');
    // 勾选某行时加载该次回测的交易和持仓到下方
    tbody.querySelectorAll('.paper-run-check').forEach(cb => {
      cb.addEventListener('change', () => {
        if (cb.checked) loadRunDetail(parseInt(cb.dataset.id));
      });
    });
  } catch (e) {
    showToast('加载历史失败: ' + e.message, 'error');
  }
}

async function loadRunDetail(runId) {
  try {
    const detail = await apiGet(`/api/paper/run/${runId}/detail`);
    renderPositions(detail.positions || []);
    renderTrades(detail.trades || []);
    // 更新统计信息
    const trades = detail.trades || [];
    const sells = trades.filter(t => t.action === 'sell');
    const wins = sells.filter(t => (t.pnl || 0) > 0).length;
    const realized = sells.reduce((s, t) => s + (t.pnl || 0), 0);
    const winRate = sells.length > 0 ? (wins / sells.length * 100) : 0;
    const metaEl = document.getElementById('paper-equity-meta');
    if (metaEl) {
      metaEl.textContent = `交易 ${trades.length} 次 · 买 ${trades.filter(t=>t.action==='buy').length} / 卖 ${sells.length} · 胜率 ${winRate.toFixed(1)}% · 已实现盈亏 ${fmt(realized)}`;
    }
    const tradesMeta = document.getElementById('paper-trades-meta');
    if (tradesMeta) tradesMeta.textContent = `Run #${runId} · ${detail.strategy_name} · ${trades.length} 条`;
  } catch (e) {
    showToast('加载回测明细失败: ' + e.message, 'error');
  }
}

async function onCompareSelected() {
  const ids = Array.from(document.querySelectorAll('.paper-run-check:checked')).map(cb => parseInt(cb.dataset.id));
  if (ids.length < 1) return showToast('请至少勾选 1 条进行查看', 'error');
  try {
    const data = await apiGet(`/api/paper/compare?ids=${ids.join(',')}`);
    renderCompareChart(data);
    renderCompareReturnChart(data);
    renderCompareDetail(data);
  } catch (e) {
    showToast('对比失败: ' + e.message, 'error');
  }
}

const COMPARE_COLORS = ['#2563eb', '#e23b52', '#12a36a', '#d97706', '#7c3aed', '#0891b2'];

function renderCompareChart(runs) {
  const el = document.getElementById('paper-compare-chart');
  if (!_compareChart) {
    _compareChart = echarts.init(el);
  }
  // 取所有日期并集
  const allDates = new Set();
  runs.forEach(r => (r.equity || []).forEach(e => allDates.add(e.date)));
  const dates = Array.from(allDates).sort();

  const series = runs.map((r, idx) => {
    const eqMap = {};
    (r.equity || []).forEach(e => eqMap[e.date] = e.total_value);
    // 前向填充
    let last = null;
    const data = dates.map(d => {
      if (eqMap[d] != null) last = eqMap[d];
      return last;
    });
    const paramsStr = Object.entries(r.params || {}).map(([k, v]) => `${v}`).join('/');
    return {
      name: `${r.strategy_name}#${r.run_id}`,
      type: 'line', smooth: true, data,
      itemStyle: { color: COMPARE_COLORS[idx % COMPARE_COLORS.length] },
      lineStyle: { width: 1.8 },
      symbol: 'none',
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
  const el = document.getElementById('paper-compare-return-chart');
  if (!_compareReturnChart) {
    _compareReturnChart = echarts.init(el);
  }
  // 取所有日期并集
  const allDates = new Set();
  runs.forEach(r => (r.equity || []).forEach(e => allDates.add(e.date)));
  const dates = Array.from(allDates).sort();

  const series = runs.map((r, idx) => {
    const eqMap = {};
    (r.equity || []).forEach(e => eqMap[e.date] = e.return_pct);
    // 前向填充
    let last = null;
    const data = dates.map(d => {
      if (eqMap[d] != null) last = eqMap[d];
      return last;
    });
    return {
      name: `${r.strategy_name}#${r.run_id}`,
      type: 'line', smooth: true, data,
      itemStyle: { color: COMPARE_COLORS[idx % COMPARE_COLORS.length] },
      lineStyle: { width: 1.8 },
      symbol: 'none',
      markLine: r.return_pct >= 0 ? {
        symbol: 'none', silent: true,
        data: [{ yAxis: 0, lineStyle: { color: '#94a9c4', type: 'dashed', width: 1 } }]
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

function renderCompareDetail(runs) {
  const el = document.getElementById('paper-compare-detail');
  // 排序：收益率降序
  const sorted = [...runs].sort((a, b) => b.return_pct - a.return_pct);
  el.innerHTML = `
    <div class="panel-header" style="padding:8px 0;"><span style="font-size:13px;">对比明细（按收益率排序）</span></div>
    <div class="table-wrap" style="border:1px solid var(--border);max-height:200px;">
      <table class="quote-table small">
        <thead><tr>
          <th>排名</th><th>策略</th>
          <th class="num">收益率%</th><th class="num">最大回撤%</th>
          <th class="num">夏普</th><th class="num">胜率%</th>
          <th class="num">交易数</th>
        </tr></thead>
        <tbody>
          ${sorted.map((r, i) => {
            const retCls = colorClass(r.return_pct);
            return `
              <tr>
                <td>${i + 1}</td>
                <td>${r.strategy_name} #${r.run_id}</td>
                <td class="num ${retCls}">${pctStr(r.return_pct)}</td>
                <td class="num">${fmt(r.max_drawdown)}%</td>
                <td class="num">${r.sharpe}</td>
                <td class="num">${(r.win_rate * 100).toFixed(1)}%</td>
                <td class="num">${r.n_trades}</td>
              </tr>
            `;
          }).join('')}
        </tbody>
      </table>
    </div>
  `;
}

