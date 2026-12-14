'use strict';
import { SimState, StrategyState } from './state.js';
import { apiGet } from './api.js';
import { fmt, showToast } from './utils.js';

export async function refreshSim() {
  if (SimState.tab === 'compare') {
    await loadStrategiesCompare();
  } else {
    await loadSingleSim();
  }
}

export function switchSimTab(tab) {
  SimState.tab = tab;
  document.querySelectorAll('.sim-tab').forEach(b => b.classList.toggle('active', b.dataset.tab === tab));
  document.getElementById('sim-compare-view').style.display = tab === 'compare' ? '' : 'none';
  document.getElementById('sim-single-view').style.display = tab === 'single' ? '' : 'none';
  if (tab === 'compare') {
    loadStrategiesCompare();
  } else {
    loadSingleSim();
  }
}

export async function loadStrategiesCompare() {
  const chartEl = document.getElementById('sim-compare-chart');
  const tableEl = document.getElementById('sim-compare-table');
  chartEl.innerHTML = '<div style="text-align:center;padding:40px;color:var(--text3);" data-loading-text>加载中...</div>';
  try {
    const data = await apiGet('/api/strategies/sim/compare');
    SimState.strategies = data || [];
    renderCompareChart(data);
    renderCompareTable(data);
  } catch (e) {
    chartEl.innerHTML = `<div style="text-align:center;padding:40px;color:var(--down);">加载失败: ${e.message}</div>`;
  }
}

function renderCompareChart(strategies) {
  const chartEl = document.getElementById('sim-compare-chart');
  if (!strategies || !strategies.length) {
    chartEl.innerHTML = '<div style="text-align:center;padding:40px;color:var(--text3);">暂无数据，请先生成各策略推荐</div>';
    return;
  }
  const colors = ['#ff6b6b', '#4ecdc4', '#45b7d1', '#96ceb4', '#ffeaa7'];
  const allDates = new Set();
  strategies.forEach(s => (s.equity || []).forEach(e => allDates.add(e.date)));
  const sortedDates = Array.from(allDates).sort();
  if (sortedDates.length < 2) {
    chartEl.innerHTML = '<div style="text-align:center;padding:40px;color:var(--text3);">数据点不足，至少需要 2 天</div>';
    return;
  }
  const W = 700, H = 280, PAD_L = 50, PAD_R = 20, PAD_T = 20, PAD_B = 40;
  const chartW = W - PAD_L - PAD_R, chartH = H - PAD_T - PAD_B;
  let minRet = 0, maxRet = 0;
  strategies.forEach(s => {
    (s.equity || []).forEach(e => {
      minRet = Math.min(minRet, e.return_pct);
      maxRet = Math.max(maxRet, e.return_pct);
    });
  });
  const rangeRet = maxRet - minRet || 10;
  const x = (i) => PAD_L + i * chartW / (sortedDates.length - 1);
  const y = (ret) => PAD_T + (maxRet - ret) / rangeRet * chartH;
  let svg = `<svg viewBox="0 0 ${W} ${H}" style="width:100%;height:100%;">`;
  const ySteps = 5;
  for (let i = 0; i <= ySteps; i++) {
    const ret = minRet + i * rangeRet / ySteps;
    const yPos = y(ret);
    svg += `<line x1="${PAD_L}" y1="${yPos}" x2="${W-PAD_R}" y2="${yPos}" stroke="var(--border)" stroke-dasharray="2,2"/>`;
    svg += `<text x="${PAD_L-5}" y="${yPos+4}" text-anchor="end" font-size="10" fill="var(--text3)">${ret.toFixed(1)}%</text>`;
  }
  const xStep = Math.ceil(sortedDates.length / 6);
  sortedDates.forEach((d, i) => {
    if (i % xStep === 0 || i === sortedDates.length - 1) {
      const xPos = x(i);
      svg += `<text x="${xPos}" y="${H-10}" text-anchor="middle" font-size="10" fill="var(--text3)">${d.slice(4,6)}/${d.slice(6,8)}</text>`;
    }
  });
  strategies.forEach((s, idx) => {
    const color = colors[idx % colors.length];
    const equity = s.equity || [];
    const points = [];
    sortedDates.forEach((date, i) => {
      const e = equity.find(eq => eq.date === date);
      if (e) points.push(`${x(i).toFixed(1)},${y(e.return_pct).toFixed(1)}`);
    });
    if (points.length > 1) {
      svg += `<polyline points="${points.join(' ')}" fill="none" stroke="${color}" stroke-width="2"/>`;
    }
  });
  const legendY = PAD_T + 10;
  strategies.forEach((s, idx) => {
    const color = colors[idx % colors.length];
    const lx = PAD_L + idx * 100;
    svg += `<rect x="${lx}" y="${legendY-5}" width="12" height="12" fill="${color}" rx="2"/>`;
    svg += `<text x="${lx+16}" y="${legendY+4}" font-size="11" fill="var(--text1)">${s.strategy_id == StrategyState.currentStrategyId ? '●' : ''}策略${s.strategy_id}</text>`;
  });
  svg += '</svg>';
  chartEl.innerHTML = svg;
}

function renderCompareTable(strategies) {
  const tableEl = document.getElementById('sim-compare-table');
  if (!strategies || !strategies.length) {
    tableEl.innerHTML = '<div style="text-align:center;padding:20px;color:var(--text3);">暂无数据</div>';
    return;
  }
  tableEl.innerHTML = `
    <table class="data-table" style="width:100%;font-size:12px;">
      <thead><tr><th>策略</th><th class="num">初始资金</th><th class="num">当前权益</th><th class="num">累计收益</th><th class="num">胜率</th><th class="num">持仓数</th></tr></thead>
      <tbody>
        ${strategies.map(s => {
          const ret = s.return_pct || 0;
          const retCls = ret >= 0 ? 'up' : 'down';
          const isCurrent = s.strategy_id === StrategyState.currentStrategyId;
          return `<tr style="${isCurrent ? 'background:rgba(0,123,255,0.08);' : ''}">
            <td><b>策略${s.strategy_id}</b>${isCurrent ? '<span style="color:var(--accent);font-size:10px;margin-left:4px;">当前</span>' : ''}</td>
            <td class="num">${fmt(s.init_cash, 0)}</td>
            <td class="num">${fmt(s.total_value)}</td>
            <td class="num ${retCls}"><b>${ret >= 0 ? '+' : ''}${ret.toFixed(2)}%</b></td>
            <td class="num">${(s.win_rate * 100).toFixed(1)}%</td>
            <td class="num">${s.n_positions || 0}</td>
          </tr>`;
        }).join('')}
      </tbody>
    </table>
  `;
}

export async function loadSingleSim() {
  const sumEl = document.getElementById('sim-summary');
  if (!sumEl) return;
  // 先渲染策略选择器
  await renderStrategyPicker();
  sumEl.dataset.loadingText = '';
  sumEl.textContent = '加载中…';
  try {
    const data = await apiGet(`/api/strategies/sim/${SimState.currentStrategy}?trade_limit=60`);
    renderSim(data);
  } catch (e) {
    sumEl.textContent = '加载失败：' + (e.message || e);
  }
}

async function renderStrategyPicker() {
  const pickerEl = document.getElementById('sim-strategy-picker');
  if (!pickerEl) return;
  // 缓存策略列表，避免重复请求（与 compare 视图的 strategies 数据分开存储）
  if (!SimState.strategyList.length) {
    try {
      const info = await apiGet('/api/predict/limit_up/strategies') || {};
      SimState.strategyList = info.strategies || [];
    } catch (e) {
      SimState.strategyList = [];
    }
    if (!SimState.strategyList.length) {
      SimState.strategyList = [
        { id: 's1', name: '策略1' }, { id: 's2', name: '策略2' },
        { id: 's3', name: '策略3' }, { id: 's4', name: '策略4' },
        { id: 's5', name: '策略5' },
      ];
    }
  }
  pickerEl.innerHTML = SimState.strategyList.map(s => {
    const isActive = s.id === SimState.currentStrategy;
    const label = s.name || `策略${s.id}`;
    return `<button class="sim-strategy-btn ${isActive ? 'active' : ''}" data-sid="${s.id}" onclick="selectSimStrategy('${s.id}')">${label}</button>`;
  }).join('');
}

export function selectSimStrategy(sid) {
  SimState.currentStrategy = sid;
  document.querySelectorAll('.sim-strategy-btn').forEach(b => {
    b.classList.toggle('active', b.dataset.sid === sid);
  });
  loadSingleSim();
}

export function renderSim(d) {
  const a = d.account, s = d.stats;
  const cls = (v) => v > 0 ? 'up' : (v < 0 ? 'down' : '');
  const sign = (v) => (v > 0 ? '+' : '') + v;
  const fmtN = (v, n=2) => Number(v || 0).toLocaleString('zh-CN', {minimumFractionDigits: n, maximumFractionDigits: n});
  document.getElementById('sim-summary').innerHTML = `
    <div class="kv"><span class="k">总权益</span><span class="v">¥${fmtN(a.total_value)}</span></div>
    <div class="kv"><span class="k">累计收益</span><span class="v ${cls(a.return_pct)}">${sign(a.return_pct.toFixed(2))}%</span></div>
    <div class="kv"><span class="k">可用现金</span><span class="v">¥${fmtN(a.cash)}</span></div>
    <div class="kv"><span class="k">持仓市值</span><span class="v">¥${fmtN(a.position_value)}</span></div>
    <div class="kv"><span class="k">初始资金</span><span class="v">¥${fmtN(a.init_cash, 0)}</span></div>
    <div class="kv"><span class="k">每期建仓</span><span class="v">Top ${a.top_k}</span></div>
    <div class="kv"><span class="k">累计交易</span><span class="v">${s.n_buy} 买 / ${s.n_sell} 卖</span></div>
    <div class="kv"><span class="k">已平仓胜率</span><span class="v">${s.closed ? (s.win_rate*100).toFixed(1)+'% (' + s.wins + '/' + s.closed + ')' : '—'}</span></div>
  `;
  const posEl = document.getElementById('sim-positions');
  document.getElementById('sim-pos-count').textContent = d.positions.length ? `共 ${d.positions.length} 只` : '';
  if (!d.positions.length) {
    posEl.innerHTML = '<div class="empty">暂无持仓</div>';
  } else {
    posEl.innerHTML = d.positions.map(p => `
      <div class="row" title="${p.symbol} ${p.name||''}">
        <span class="sym">${p.symbol}</span>
        <span class="nm">${p.name || ''}</span>
        <span class="px">${p.qty}股 @${(+p.buy_price).toFixed(3)}</span>
        <span class="pnl ${cls(p.pnl)}">${sign((+p.pnl).toFixed(2))}<br><span style="font-size:10px;">${sign((+p.pnl_pct).toFixed(2))}%</span></span>
      </div>
    `).join('');
  }
  const trEl = document.getElementById('sim-trades');
  if (!d.trades.length) {
    trEl.innerHTML = '<div class="empty">暂无交易</div>';
  } else {
    trEl.innerHTML = d.trades.map(t => {
      const isSell = t.action !== 'BUY';
      const pnl = t.pnl != null ? +t.pnl : null;
      const pnlPct = t.pnl_pct != null ? +t.pnl_pct : null;
      const rightInfo = isSell && pnl != null
        ? `<span class="pnl ${cls(pnl)}">${sign(pnl.toFixed(2))}<br><span style="font-size:10px;">${sign(pnlPct.toFixed(2))}%</span></span>`
        : `<span class="pnl" style="color:var(--text3);font-size:11px;">${t.date}</span>`;
      return `<div class="row" title="${t.note || ''}">
        <span class="tag ${t.action==='BUY' ? 'buy' : 'sell'}">${t.action==='BUY' ? '买' : '卖'}</span>
        <span class="sym">${t.symbol}</span>
        <span class="nm">${t.name || ''}</span>
        <span class="px">${(+t.price).toFixed(3)}×${t.qty}</span>
        ${rightInfo}
      </div>`;
    }).join('');
  }
  renderSimEquity(d.equity, a.init_cash);
}

export function renderSimEquity(eq, initCash) {
  const el = document.getElementById('sim-equity-chart');
  if (!eq || eq.length < 2) {
    el.innerHTML = '<div class="empty">数据不足，至少需要 2 天</div>';
    return;
  }
  const W = 600, H = 200, PAD = 8;
  // 真实日历 x 轴：x 按「距首日实际天数」定位，周末/停牌会在曲线上自然留白
  const ymdMs = (s) => { const p = String(s).split('-'); return Date.UTC(+p[0], +p[1]-1, +p[2]); };
  const msYmd = (t) => { const d = new Date(t); const z = (n)=>String(n).padStart(2,'0'); return d.getUTCFullYear()+'-'+z(d.getUTCMonth()+1)+'-'+z(d.getUTCDate()); };
  const baseMs = ymdMs(eq[0].date);
  const lastMs = ymdMs(eq[eq.length-1].date);
  const totalDays = Math.round((lastMs - baseMs)/86400000) + 1;
  // 按真实日历补全每一天：交易日用真实权益，非交易日（周末/停牌/未跑）沿用上一日值 → 阶梯线，保证每天都有点
  const byDate = new Map();
  eq.forEach(p => byDate.set(p.date, p));
  const series = [];
  let carry = null;
  for (let k = 0; k < totalDays; k++) {
    const ds = msYmd(baseMs + k*86400000);
    const rec = byDate.get(ds);
    if (rec) carry = rec;
    const val = carry ? +carry.total_value : +eq[0].total_value;
    series.push({ date: ds, value: val, real: !!rec });
  }
  const vals = series.map(s => s.value);
  const minV = Math.min(initCash, ...vals);
  const maxV = Math.max(initCash, ...vals);
  const range = maxV - minV || 1;
  const x = (i) => PAD + i * (W - 2*PAD) / (totalDays - 1);
  const y = (v) => H - PAD - (v - minV) / range * (H - 2*PAD);
  const path = series.map((s, i) => (i === 0 ? 'M' : 'L') + x(i).toFixed(1) + ',' + y(s.value).toFixed(1)).join(' ');
  const baseY = y(initCash).toFixed(1);
  const last = eq[eq.length - 1];
  const clr = last.return_pct > 0 ? 'var(--up)' : (last.return_pct < 0 ? 'var(--down)' : 'var(--text2)');
  // 日期刻度自适应密度：标签宽约 30px 时不重叠；范围小则每天都标，始终含首/尾
  const step = Math.max(1, Math.ceil(30 / (W / totalDays)));
  const tickIdx = new Set();
  for (let i = 0; i < totalDays; i += step) tickIdx.add(i);
  tickIdx.add(totalDays - 1);
  const ticks = [...tickIdx].sort((a,b)=>a-b).map((i, k, arr) => {
    const d = series[i].date;
    const align = i === 0 ? 'transform:translateX(0);' : (i === arr.length-1 ? 'transform:translateX(-100%);' : 'transform:translateX(-50%);');
    return `<span style="position:absolute;left:${(x(i)/W*100).toFixed(2)}%;${align}white-space:nowrap;">${d.slice(5)}</span>`;
  }).join('');
  // 悬停热区：每一天一个透明圆，title 显示 日期/总资产/累计收益（非交易日注明沿用前一日）
  const dots = series.map((s, i) => {
    const retPct = (s.value / initCash - 1) * 100;
    return `<circle cx="${x(i).toFixed(1)}" cy="${y(s.value).toFixed(1)}" r="${s.real ? 7 : 4}" fill="transparent">` +
      `<title>${s.date}${s.real ? '' : '（非交易日，沿用前一日）'}  总资产 ¥${s.value.toFixed(2)}  累计收益 ${retPct >= 0 ? '+' : ''}${retPct.toFixed(2)}%</title></circle>`;
  }).join('');
  el.innerHTML = `
    <svg viewBox="0 0 ${W} ${H}" preserveAspectRatio="none">
      <line x1="${PAD}" y1="${baseY}" x2="${W-PAD}" y2="${baseY}" stroke="var(--border)" stroke-dasharray="3,3"/>
      <path d="${path}" fill="none" stroke="${clr}" stroke-width="1.5"/>
      ${dots}
    </svg>
    <div style="position:relative;height:14px;font-size:10px;color:var(--text3);margin-top:1px;overflow:hidden;">${ticks}</div>
    <div class="legend">
      <span>起 ${eq[0].date}</span><span>讫 ${last.date}</span>
      <span style="margin-left:auto;">${totalDays} 天 · ${eq.length} 个交易日</span>
    </div>
  `;
}

export async function resetSim() {
  if (!confirm('确认重置模拟账户？所有持仓和交易记录将清空。')) return;
  try {
    const r = await fetch('/api/sim/reset', { method: 'POST' });
    const j = await r.json();
    if (j.code !== 0) throw new Error(j.msg || '失败');
    showToast('✅ 已重置', 'success');
    await refreshSim();
  } catch (e) {
    showToast('重置失败：' + (e.message || e), 'error');
  }
}
