'use strict';
import { State } from './state.js';
import { apiGet, apiPost, apiDelete } from './api.js';
import { fmt, colorClass, pctStr, showToast } from './utils.js';
import { loadPositions } from './data.js';

export async function renderPositionsView() {
  const data = State.positions && State.positions.holdings !== undefined ? State.positions : null;
  if (!data) {
    document.getElementById('pos-summary').innerHTML = '<div class="summary-card"><div class="summary-label">数据加载失败</div></div>';
    return;
  }

  const holdings = data.holdings || [];
  const cash = +data.cash || 0;
  const totalMV = +data.total_market_value || 0;
  const totalAssets = +data.total_assets || cash;
  const totalProfit = +data.total_profit || 0;
  const totalCost = +data.total_cost || 0;
  const totalProfitPct = +data.total_profit_pct || 0;
  const todayProfit = +data.today_profit || 0;

  const dataDate = data.data_date || '';
  const isTrading = data.is_trading_day !== false;
  const todayLabel = isTrading ? '今日盈亏（元）' : `净值变化（基准: ${dataDate}）`;
  const todaySubLabel = isTrading
    ? (todayProfit >= 0 ? '今日盈利' : '今日亏损')
    : '非交易日，基于最近交易日收盘价';
  document.getElementById('pos-summary').innerHTML = `
    <div class="summary-card">
      <div class="summary-label">总资产（元）</div>
      <div class="summary-value">${fmt(totalAssets)}</div>
      <div class="summary-sub">可用 + 证券市值${isTrading ? '' : `<span style="color:var(--warn,#e2a04a);font-size:11px;"> (${dataDate}收盘)</span>`}</div>
    </div>
    <div class="summary-card">
      <div class="summary-label">证券市值（元）</div>
      <div class="summary-value">${fmt(totalMV)}</div>
      <div class="summary-sub">${holdings.length} 个品种持仓中</div>
    </div>
    <div class="summary-card">
      <div class="summary-label">${todayLabel}</div>
      <div class="summary-value ${colorClass(todayProfit)}">${todayProfit >= 0 ? '+' : ''}${fmt(todayProfit)}</div>
      <div class="summary-sub ${colorClass(todayProfit)}">${todaySubLabel}</div>
    </div>
    <div class="summary-card">
      <div class="summary-label">持仓总盈亏（元）</div>
      <div class="summary-value ${colorClass(totalProfit)}">${totalProfit >= 0 ? '+' : ''}${fmt(totalProfit)}</div>
      <div class="summary-sub ${colorClass(totalProfit)}">${pctStr(totalProfitPct)} · 成本 ${fmt(totalCost)}</div>
    </div>
    <div class="summary-card">
      <div class="summary-label">可用资产（元）</div>
      <div class="summary-value">${fmt(cash)}</div>
      <div class="summary-sub">占总资产 ${totalAssets > 0 ? fmt(cash / totalAssets * 100) : '0'}%</div>
    </div>
  `;

  const tbody = document.getElementById('pos-tbody');
  if (holdings.length === 0) {
    tbody.innerHTML = '<tr><td colspan="10" style="text-align:center;color:var(--text3);padding:24px">暂无持仓，使用右侧表单录入</td></tr>';
  } else {
    tbody.innerHTML = holdings.map(p => {
      const cls = colorClass(p.profit);
      const todayCls = colorClass(p.today_pnl);
      return `<tr>
        <td><code style="font-size:12px;color:var(--text2)">${p.symbol}</code></td>
        <td><b>${p.name}</b></td>
        <td class="num">${fmt(p.quantity, 0)}</td>
        <td class="num">${fmt(p.avg_cost, 3)}</td>
        <td class="num ${colorClass(p.change_pct)}">${fmt(p.current_price, 3)}</td>
        <td class="num">${fmt(p.market_value)}</td>
        <td class="num ${todayCls}">${p.today_pnl >= 0 ? '+' : ''}${fmt(p.today_pnl)}</td>
        <td class="num ${cls}">${p.profit >= 0 ? '+' : ''}${fmt(p.profit)}</td>
        <td class="num ${cls}">${pctStr(p.profit_pct)}</td>
        <td>
          <button class="btn-link" onclick="editHolding('${p.symbol}','${(p.name||'').replace(/'/g,'')}',${p.quantity},${p.avg_cost})">编辑</button>
          <button class="btn-link-danger" onclick="removeHolding('${p.symbol}','${(p.name||'').replace(/'/g,'')}')">删除</button>
        </td>
      </tr>`;
    }).join('');
  }

  const cashInput = document.getElementById('cash-input');
  if (cashInput && document.activeElement !== cashInput) cashInput.value = cash;
  fillHoldingSymbolList();
}

export async function fillHoldingSymbolList() {
  const dl = document.getElementById('hold-symbol-list');
  if (!dl) return;
  let opts = (State.stockList || []).slice(0, 600);
  try {
    const wl = await apiGet('/api/watchlist');
    const seen = new Set(opts.map(s => s.symbol));
    for (const w of wl) {
      if (!seen.has(w.symbol)) {
        opts.push({ symbol: w.symbol, name: w.name });
        seen.add(w.symbol);
      }
    }
  } catch (e) { /* ignore */ }
  dl.innerHTML = opts.map(s => `<option value="${s.symbol}">${s.name}</option>`).join('');
}

export function updateHoldingPreview() {
  const qty  = parseFloat(document.getElementById('hold-qty').value) || 0;
  const cost = parseFloat(document.getElementById('hold-cost').value) || 0;
  const el = document.getElementById('hold-preview');
  if (!qty || !cost) { el.textContent = '预计市值：— · 预计盈亏：—'; return; }
  const sym = (document.getElementById('hold-symbol').value || '').trim();
  const q = sym ? (State.stockData[sym] || null) : null;
  const price = q && q.price ? q.price : 0;
  const mv = price * qty;
  const profit = price ? (price - cost) * qty : 0;
  const profitTxt = price
    ? `${profit >= 0 ? '+' : ''}${fmt(profit)}（按现价 ${fmt(price, 3)}）`
    : '— （现价未知，保存后自动估值）';
  el.textContent = `预计市值：${price ? fmt(mv) : '—'} · 预计盈亏：${profitTxt}`;
}

export async function submitHolding(e) {
  e.preventDefault();
  const symbol = (document.getElementById('hold-symbol').value || '').trim();
  const name   = (document.getElementById('hold-name').value || '').trim();
  const qty    = parseFloat(document.getElementById('hold-qty').value);
  const cost   = parseFloat(document.getElementById('hold-cost').value);
  if (!symbol) { showToast('请输入股票代码', 'error'); return; }
  if (!qty || qty <= 0) { showToast('请输入持仓数量', 'error'); return; }
  if (!cost || cost <= 0) { showToast('请输入成本价', 'error'); return; }
  try {
    const data = await apiPost('/api/holdings', { symbol, name, quantity: qty, avg_cost: cost });
    showToast(`已保存：${data.name}（${data.symbol}）`, 'success');
    document.getElementById('hold-symbol').value = '';
    document.getElementById('hold-name').value = '';
    document.getElementById('hold-qty').value = '';
    document.getElementById('hold-cost').value = '';
    document.getElementById('hold-preview').textContent = '预计市值：— · 预计盈亏：—';
    await loadPositions();
    renderPositionsView();
  } catch (err) {
    showToast('保存失败：' + err.message, 'error');
  }
}

export function editHolding(symbol, name, qty, cost) {
  document.getElementById('hold-symbol').value = symbol;
  document.getElementById('hold-name').value = name;
  document.getElementById('hold-qty').value = qty;
  document.getElementById('hold-cost').value = cost;
  updateHoldingPreview();
  document.getElementById('hold-symbol').scrollIntoView({ behavior: 'smooth', block: 'center' });
}

export async function removeHolding(symbol, name) {
  if (!confirm(`确认删除持仓 ${name || symbol}？`)) return;
  try {
    await apiDelete(`/api/holdings?symbol=${encodeURIComponent(symbol)}`);
    showToast('已删除', 'success');
    await loadPositions();
    renderPositionsView();
  } catch (err) {
    showToast('删除失败：' + err.message, 'error');
  }
}

export async function saveCash(e) {
  e.preventDefault();
  const cash = parseFloat(document.getElementById('cash-input').value);
  if (isNaN(cash) || cash < 0) { showToast('请输入合法金额', 'error'); return; }
  try {
    await apiPost('/api/cash', { cash });
    showToast(`已保存可用资金：¥${fmt(cash)}`, 'success');
    await loadPositions();
    renderPositionsView();
  } catch (err) {
    showToast('保存失败：' + err.message, 'error');
  }
}

let _posCalMonth = { year: new Date().getFullYear(), month: new Date().getMonth() + 1 };
let _posCalData = [];

export async function loadHoldingCalendar() {
  try {
    const r = await fetch(`/api/holdings/calendar?months=6`);
    const j = await r.json();
    if (j.code !== 0) throw new Error(j.msg);
    _posCalData = j.data.days || [];
    renderHoldingCalendar();
  } catch (e) {
    console.error('calendar load error:', e);
  }
}

export function renderHoldingCalendar() {
  const { year, month } = _posCalMonth;
  document.getElementById('pos-cal-month').textContent = `${year}年${month}月`;
  const grid = document.getElementById('pos-cal-grid');
  if (!grid) return;

  const monthMap = {};
  const allPnls = [];
  for (const d of _posCalData) {
    monthMap[d.date] = { pnl: d.day_pnl || 0, assets: d.total_assets };
    allPnls.push(d.day_pnl || 0);
  }
  const maxP = allPnls.length > 0 ? Math.max(...allPnls.map(Math.abs)) : 1;

  const firstDay = new Date(year, month - 1, 1);
  const lastDay = new Date(year, month, 0);
  const startDow = firstDay.getDay();
  const daysInMonth = lastDay.getDate();

  const daysOfWeek = ['日', '一', '二', '三', '四', '五', '六'];
  let html = daysOfWeek.map(d => `<div style="text-align:center;font-weight:bold;padding:1px 0;color:var(--text2);font-size:10px;">${d}</div>`).join('');

  for (let i = 0; i < startDow; i++) html += '<div></div>';

  for (let d = 1; d <= daysInMonth; d++) {
    const dateStr = `${year}${String(month).padStart(2,'0')}${String(d).padStart(2,'0')}`;
    const info = monthMap[dateStr];
    let bg = 'var(--bg2)';
    let label = '';
    if (info !== undefined) {
      const pnl = info.pnl;
      if (pnl > 0) {
        const intensity = maxP > 0 ? Math.min(pnl / maxP, 1) : 1;
        const g = Math.round(80 + intensity * 100);
        bg = `rgb(30,${g},30)`;
      } else if (pnl < 0) {
        const intensity = maxP > 0 ? Math.min(Math.abs(pnl) / maxP, 1) : 1;
        const r = Math.round(80 + intensity * 120);
        bg = `rgb(${r},30,30)`;
      }
      label = pnl >= 0 ? `+${_fmtCal(pnl)}` : `${_fmtCal(pnl)}`;
    }
    html += `<div style="background:${bg};border-radius:2px;display:flex;flex-direction:column;align-items:center;justify-content:center;font-size:9px;cursor:pointer;padding:1px 0;" title="${dateStr}${info ? ' · 当日盈亏：¥' + info.pnl.toLocaleString() + ' · 总资产：¥' + info.assets.toLocaleString() : ''}" onclick="showCalDay('${dateStr}')">
      <span style="font-size:10px;font-weight:bold;">${d}</span>
      ${label ? `<span style="font-size:8px;color:var(--text);">${label}</span>` : ''}
    </div>`;
  }
  grid.innerHTML = html;
}

function _fmtCal(v) {
  if (v >= 10000) return (v / 10000).toFixed(1) + '万';
  return v.toFixed(0);
}

export function posCalPrev() {
  if (_posCalMonth.month === 1) {
    _posCalMonth = { year: _posCalMonth.year - 1, month: 12 };
  } else {
    _posCalMonth = { ..._posCalMonth, month: _posCalMonth.month - 1 };
  }
  renderHoldingCalendar();
}

export function posCalNext() {
  if (_posCalMonth.month === 12) {
    _posCalMonth = { year: _posCalMonth.year + 1, month: 1 };
  } else {
    _posCalMonth = { ..._posCalMonth, month: _posCalMonth.month + 1 };
  }
  renderHoldingCalendar();
}

export async function showCalDay(dateStr) {
  const day = _posCalData.find(d => d.date === dateStr);
  if (!day) { alert('该日无数据'); return; }
  const lines = [`📅 ${dateStr}`, `──`, `当日盈亏: ¥${_fmtCal(day.day_pnl || 0)}`, `总资产: ¥${_fmtCal(day.total_assets)}`];
  if (day.each_holding) {
    lines.push('──');
    for (const h of day.each_holding) {
      lines.push(`${h.name} (${h.symbol})`);
      lines.push(`  市值: ¥${_fmtCal(h.mv)}  盈亏: ¥${_fmtCal(h.pnl)}`);
    }
  }
  alert(lines.join('\n'));
}

export async function batchSubmitHoldings() {
  const text = document.getElementById('batch-hold-text').value.trim();
  if (!text) { showToast('请输入持仓数据', 'error'); return; }
  const resultEl = document.getElementById('batch-result');
  const lines = text.split('\n').filter(l => l.trim());
  let done = 0, failed = 0;
  for (const line of lines) {
    const trimmed = line.trim();
    if (trimmed.startsWith('cash=')) {
      const cashVal = parseFloat(trimmed.replace('cash=', ''));
      if (!isNaN(cashVal) && cashVal >= 0) {
        try {
          await apiPost('/api/cash', { cash: cashVal });
          document.getElementById('cash-input').value = cashVal;
          done++;
        } catch (e) { failed++; }
      } else { failed++; }
      continue;
    }
    const parts = trimmed.split(',').map(p => p.trim());
    if (parts.length < 3) { failed++; continue; }
    const [sym, qty, cost] = parts;
    if (!sym || isNaN(+qty) || isNaN(+cost) || +qty <= 0 || +cost <= 0) { failed++; continue; }
    try {
      await apiPost('/api/holdings', { symbol: sym, quantity: +qty, avg_cost: +cost, name: '' });
      done++;
    } catch (e) { failed++; }
  }
  resultEl.textContent = `完成: ${done} 项成功, ${failed} 项失败`;
  await loadPositions();
  renderPositionsView();
}

export function exportHoldings() {
  if (!State.positions) { showToast('无持仓数据', 'error'); return; }
  const lines = [];
  const holdings = State.positions.holdings || [];
  for (const h of holdings) {
    lines.push(`${h.symbol},${h.quantity},${h.avg_cost}`);
  }
  lines.push(`cash=${State.positions.cash || 0}`);
  const blob = new Blob([lines.join('\n')], {type: 'text/plain'});
  const url = URL.createObjectURL(blob);
  const a = document.createElement('a');
  a.href = url; a.download = 'holdings_backup.txt'; a.click();
  URL.revokeObjectURL(url);
  showToast('已导出');
}
