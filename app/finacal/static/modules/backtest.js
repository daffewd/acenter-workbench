/**
 * backtest.js — 回测 tab：条件选股回测 + 单标的择时回测
 *
 * 成交口径：两套回测共用后端 core/trading_utils（T+1、100 股整手、
 * 涨跌停/停牌不成交、佣金/印花税/过户费/滑点）。
 *
 * TODO:
 *  - 条件构造器支持 AND/OR 嵌套
 *  - 加入基准对比线（沪深300）
 *  - 单标的择时支持更多策略类型（参数动态展示）
 *  - 结果可导出 CSV
 *  - QuantStats HTML 报告（当前 PyPI 不可达，指标已自实现）
 */
'use strict';

import { showToast, fmt } from './utils.js';

let _btMode = 'screener';
let _conditions = [];   // [{field, op, value}]
let _fields = [];
let _ops = [];
let _strategies = [];
let _fieldsLoaded = false;
let _scrChart = null;
let _tmEqChart = null;

/** 读取「计入交易成本」勾选状态并生成后端成本参数。 */
function _costPayload(id) {
  const el = document.getElementById(id);
  return { enabled: el ? !!el.checked : true };
}

/** 成本假设说明条（回测结果页统一展示）。 */
function _costLine(r) {
  const c = r.cost_model || {};
  const m = r.metrics || {};
  if (c.enabled === false) {
    return `<div style="font-size:11px;color:var(--text3);margin-bottom:10px;">
      成本假设：<b style="color:var(--down);">已关闭</b>（用于对比无成本收益）
    </div>`;
  }
  const deal = (Number(c.commission_rate || 0) * 10000).toFixed(1);
  const stamp = (Number(c.stamp_tax_rate || 0) * 100).toFixed(3);
  const transfer = (Number(c.transfer_fee_rate || 0) * 100).toFixed(3);
  return `<div style="font-size:11px;color:var(--text3);margin-bottom:10px;line-height:1.7;">
    成本假设：佣金 ${deal}‱（最低 ${c.min_commission || 0} 元）· 卖出印花税 ${stamp}% ·
    过户费 ${transfer}% · 滑点 ${c.slippage_bps || 0}bp（单边）· ${c.lot_size || 100} 股整手 · ${c.settlement || 'T+1'}
    ${r.execution ? `<br>成交口径：${r.execution}` : ''}
    ${m.total_fees != null ? `<br>累计费用 <b>${fmt(m.total_fees)}</b> 元 · 滑点损耗 <b>${fmt(m.slippage_cost || 0)}</b> 元` : ''}
    ${m.blocked_buys ? ` · 涨停放弃买入 <b>${m.blocked_buys}</b> 笔` : ''}
    ${m.deferred_sells ? ` · 跌停/停牌顺延卖出 <b>${m.deferred_sells}</b> 次` : ''}
  </div>`;
}

// 字段中文映射（用于下拉选项与条件构造器展示）
const FIELD_CN = {
  close: '收盘价',
  pct_chg: '涨跌幅(%)',
  volume: '成交量',
  turnover: '成交额',
  turnover_rate: '换手率(%)',
  vol_ratio: '量比',
  amplitude: '振幅(%)',
  pe: '市盈率(PE)',
  pb: '市净率(PB)',
  mkt_cap: '总市值(亿)',
  circ_mc: '流通市值(亿)',
};
// 历史快照可用字段（其他字段历史日期暂为 NULL，回测会全 0 命中）
const FIELD_HIST_OK = new Set(['close', 'pct_chg', 'volume', 'turnover', 'amplitude']);
const OP_CN = { '<': '<', '<=': '≤', '>': '>', '>=': '≥', '==': '=', '!=': '≠' };
const STRATEGY_CN = { double_ma: '双均线 (金叉买/死叉卖)' };
const _fLabel = f => {
  const cn = FIELD_CN[f] ? `${FIELD_CN[f]} (${f})` : f;
  return FIELD_HIST_OK.has(f) ? cn : `${cn} ⚠仅当日`;
};
const _opLabel = o => OP_CN[o] || o;
const _stLabel = s => STRATEGY_CN[s] || s;

async function _ensureFields() {
  if (_fieldsLoaded) return;
  const r = await fetch('/api/backtest/fields').then(r => r.json());
  _fields = r.fields || [];
  _ops = r.ops || [];
  _strategies = r.strategies || [];
  _fieldsLoaded = true;

  // 排序下拉（字段后附中文）
  const sortSel = document.getElementById('bt-scr-sort');
  if (sortSel) {
    sortSel.innerHTML = _fields.map(f => `<option value="${f}">${_fLabel(f)}</option>`).join('');
    sortSel.value = 'turnover';  // 历史快照可用字段
  }
  // 策略下拉
  const stSel = document.getElementById('bt-tm-strategy');
  if (stSel) {
    stSel.innerHTML = _strategies.map(s => `<option value="${s}">${_stLabel(s)}</option>`).join('');
  }
  // 默认日期：1 年前到今天
  const today = new Date();
  const yearAgo = new Date(today);
  yearAgo.setFullYear(today.getFullYear() - 1);
  const fmtDate = d => d.toISOString().slice(0, 10);
  const startEl = document.getElementById('bt-scr-start');
  const endEl = document.getElementById('bt-scr-end');
  if (startEl && !startEl.value) startEl.value = fmtDate(yearAgo);
  if (endEl && !endEl.value) endEl.value = fmtDate(today);

  // 默认 1 个示例条件（用历史快照可用字段：成交额 > 1亿，涨跌幅 > -5%）
  if (_conditions.length === 0) {
    _conditions.push({ field: 'turnover', op: '>', value: 100000000 });
    _conditions.push({ field: 'pct_chg', op: '>', value: -5 });
    _renderConditions();
  }
}

function _renderConditions() {
  const el = document.getElementById('bt-scr-conditions');
  if (!el) return;
  if (!_conditions.length) {
    el.innerHTML = '<div style="color:var(--text3);font-size:12px;">未添加条件，将选择全市场（按排序字段取 TopN）</div>';
    return;
  }
  el.innerHTML = _conditions.map((c, i) => `
    <div style="display:flex;gap:6px;align-items:center;margin-bottom:4px;font-size:12px;">
      <select onchange="_btUpdCond(${i},'field',this.value)" style="padding:4px;font-size:12px;">
        ${_fields.map(f => `<option value="${f}" ${f === c.field ? 'selected' : ''}>${_fLabel(f)}</option>`).join('')}
      </select>
      <select onchange="_btUpdCond(${i},'op',this.value)" style="padding:4px;font-size:12px;">
        ${_ops.map(o => `<option value="${o}" ${o === c.op ? 'selected' : ''}>${_opLabel(o)}</option>`).join('')}
      </select>
      <input type="number" step="any" value="${c.value}" onchange="_btUpdCond(${i},'value',this.value)" style="width:90px;padding:4px;font-size:12px;border:1px solid var(--border);border-radius:4px;">
      <button class="btn-sm" onclick="_btDelCond(${i})">×</button>
    </div>
  `).join('');
}

export function addCondition() {
  _conditions.push({ field: _fields[0] || 'pe', op: '<', value: 0 });
  _renderConditions();
}

export function _btUpdCond(idx, key, val) {
  if (!_conditions[idx]) return;
  _conditions[idx][key] = key === 'value' ? Number(val) : val;
}

export function _btDelCond(idx) {
  _conditions.splice(idx, 1);
  _renderConditions();
}

export function setBacktestMode(mode) {
  _btMode = mode;
  document.getElementById('bt-sub-screener').classList.toggle('active', mode === 'screener');
  document.getElementById('bt-sub-timing').classList.toggle('active', mode === 'timing');
  document.getElementById('bt-screener-panel').style.display = mode === 'screener' ? '' : 'none';
  document.getElementById('bt-timing-panel').style.display = mode === 'timing' ? '' : 'none';
}

export async function previewScreener() {
  const tip = document.getElementById('bt-scr-preview-tip');
  const box = document.getElementById('bt-scr-preview');
  if (tip) tip.textContent = '查询中...';
  if (box) box.innerHTML = '';
  const body = {
    conditions: _conditions,
    date: document.getElementById('bt-scr-end').value || null,
    sort_field: document.getElementById('bt-scr-sort').value,
    sort_desc: (document.getElementById('bt-scr-sort-dir')?.value || 'desc') === 'desc',
    top_n: Number(document.getElementById('bt-scr-topn').value) || 10,
  };
  try {
    const r = await fetch('/api/backtest/screener/preview', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(body),
    }).then(r => r.json());
    if (r.code !== 0) throw new Error(r.msg || '预览失败');
    const dateStr = r.date ? `${r.date.slice(0,4)}-${r.date.slice(4,6)}-${r.date.slice(6,8)}` : '—';
    if (tip) {
      tip.innerHTML = `基准日 <b>${dateStr}</b> · 命中 <b style="color:var(--accent);">${r.total}</b> 只 · 实际买入 Top ${body.top_n}`;
    }
    if (box) {
      if (!r.sample || !r.sample.length) {
        box.innerHTML = `<div style="font-size:12px;color:var(--down);padding:8px;">无股票满足条件，请放宽条件或检查字段是否有数据。</div>`;
        return;
      }
      const sf = r.sort_field || 'mkt_cap';
      const sfLabel = _fLabel(sf);
      box.innerHTML = `
        <div style="margin-bottom:8px;border:1px solid var(--border);border-radius:4px;max-height:220px;overflow:auto;">
          <table style="width:100%;font-size:11px;border-collapse:collapse;">
            <thead style="background:var(--surface3);position:sticky;top:0;">
              <tr>
                <th style="padding:4px;text-align:left;">代码</th><th style="text-align:left;">名称</th>
                <th>${sfLabel}</th><th>PE</th><th>PB</th><th>市值(亿)</th><th>涨跌幅</th>
              </tr>
            </thead>
            <tbody>
              ${r.sample.map(s => `
                <tr style="border-top:1px solid var(--border);">
                  <td style="padding:4px;">${s.symbol}</td>
                  <td>${s.name||''}</td>
                  <td>${s.sort_value!=null?Number(s.sort_value).toFixed(2):'—'}</td>
                  <td>${s.pe!=null?Number(s.pe).toFixed(2):'—'}</td>
                  <td>${s.pb!=null?Number(s.pb).toFixed(2):'—'}</td>
                  <td>${s.mkt_cap!=null?Number(s.mkt_cap).toFixed(1):'—'}</td>
                  <td style="color:${(s.pct_chg||0)>=0?'var(--up)':'var(--down)'};">${s.pct_chg!=null?Number(s.pct_chg).toFixed(2)+'%':'—'}</td>
                </tr>
              `).join('')}
            </tbody>
          </table>
        </div>
      `;
    }
  } catch (e) {
    if (tip) tip.innerHTML = `<span style="color:var(--down);">预览失败: ${e.message}</span>`;
  }
}

export async function runScreenerBacktest() {
  const start = document.getElementById('bt-scr-start').value;
  const end = document.getElementById('bt-scr-end').value;
  if (!start || !end) { showToast('请选择起止日期', 'error'); return; }
  const body = {
    conditions: _conditions,
    start, end,
    rebalance_days: Number(document.getElementById('bt-scr-rebal').value),
    hold_days: Number(document.getElementById('bt-scr-hold').value),
    top_n: Number(document.getElementById('bt-scr-topn').value),
    sort_field: document.getElementById('bt-scr-sort').value,
    sort_desc: (document.getElementById('bt-scr-sort-dir')?.value || 'desc') === 'desc',
    cost_model: _costPayload('bt-scr-cost'),
  };
  const resEl = document.getElementById('bt-scr-result');
  const t0 = Date.now();
  resEl.innerHTML = '<div id="bt-scr-loading" style="text-align:center;padding:20px;color:var(--text3);">回测中... <span id="bt-scr-elapsed">0.0s</span></div>';
  const timer = setInterval(() => {
    const el = document.getElementById('bt-scr-elapsed');
    if (el) el.textContent = ((Date.now() - t0) / 1000).toFixed(1) + 's';
  }, 100);
  try {
    const r = await fetch('/api/backtest/screener', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(body),
    }).then(r => r.json());
    clearInterval(timer);
    if (r.code !== 0) throw new Error(r.msg || '回测失败');
    _renderScreenerResult(r);
  } catch (e) {
    clearInterval(timer);
    resEl.innerHTML = `<div style="color:var(--down);">回测失败: ${e.message}</div>`;
  }
}

function _renderScreenerResult(r) {
  const m = r.metrics || {};
  const eq = r.equity || [];
  const zeroPickPeriods = eq.filter(e => (e.picks || 0) === 0).length;
  const totalPeriods = eq.length;
  let warn = '';
  const coverage = r.data_coverage || {};
  if (coverage.missing) {
    warn += `<div style="background:#fff3cd;color:#856404;border:1px solid #ffeeba;padding:8px 10px;border-radius:4px;margin-bottom:10px;font-size:12px;line-height:1.6;">
      ⚠️ 数据不全：${coverage.message || '前复权日线未覆盖完整回测区间，曲线可能不准确或出现横线。'}
    </div>`;
  }
  if (totalPeriods && zeroPickPeriods === totalPeriods) {
    warn += `<div style="background:#fff3cd;color:#856404;border:1px solid #ffeeba;padding:8px 10px;border-radius:4px;margin-bottom:10px;font-size:12px;line-height:1.6;">
      ⚠️ 回测区间内 <b>${totalPeriods}</b> 个调仓日全部 0 命中。常见原因：<br>
      1) 历史快照中 PE/PB/市值字段未填充（当前仅今日数据完整，往日多为 NULL）；<br>
      2) 条件过严，可点「🔍 预览命中」在最新快照日核对命中数；<br>
      3) 排序字段为空值时整批被过滤。
    </div>`;
  } else if (zeroPickPeriods > 0) {
    warn += `<div style="background:#fff3cd;color:#856404;border:1px solid #ffeeba;padding:6px 10px;border-radius:4px;margin-bottom:10px;font-size:12px;">
      ⚠️ ${totalPeriods} 个调仓日中有 <b>${zeroPickPeriods}</b> 个未命中任何股票（该期空仓）。
    </div>`;
  }
  const html = warn + `
    <div style="display:flex;gap:12px;margin-bottom:8px;flex-wrap:wrap;">
      <div class="metric-chip">总收益 <b style="color:${(m.total_return||0)>=0?'var(--up)':'var(--down)'};">${((m.total_return||0)*100).toFixed(2)}%</b></div>
      <div class="metric-chip">年化 <b style="color:${(m.annual_return||0)>=0?'var(--up)':'var(--down)'};">${((m.annual_return||0)*100).toFixed(2)}%</b></div>
      <div class="metric-chip">最大回撤 <b style="color:var(--down);">${((m.max_drawdown||0)*100).toFixed(2)}%</b></div>
      <div class="metric-chip">夏普 <b>${(m.sharpe||0).toFixed(2)}</b></div>
      <div class="metric-chip">Sortino <b>${(m.sortino||0).toFixed(2)}</b></div>
      <div class="metric-chip">Calmar <b>${(m.calmar||0).toFixed(2)}</b></div>
      <div class="metric-chip">年化波动 <b>${((m.volatility||0)*100).toFixed(1)}%</b></div>
      <div class="metric-chip">调仓次数 <b>${m.periods||0}</b></div>
      <div class="metric-chip">总交易 <b>${m.total_trades||0}</b></div>
    </div>
    ${_costLine(r)}
    <div id="bt-scr-chart" style="height:280px;"></div>
    <div style="margin-top:12px;">
      <div style="font-size:12px;color:var(--text3);margin-bottom:6px;">最近交易（最多 200 条）：</div>
      <div style="max-height:240px;overflow:auto;border:1px solid var(--border);border-radius:4px;">
        <table style="width:100%;font-size:11px;border-collapse:collapse;">
          <thead style="background:var(--surface3);position:sticky;top:0;">
            <tr><th style="padding:4px;text-align:left;">调仓日</th><th>卖出日</th><th>代码</th><th>名称</th><th>买入</th><th>卖出</th><th>费用(元)</th><th>净收益</th></tr>
          </thead>
          <tbody>
            ${(r.trades||[]).slice(-100).reverse().map(t => `
              <tr style="border-top:1px solid var(--border);">
                <td style="padding:4px;">${t.rebal_date}</td>
                <td>${t.sell_date}</td>
                <td>${t.symbol}</td>
                <td>${t.name||''}</td>
                <td>${t.buy.toFixed(2)}</td>
                <td>${t.sell.toFixed(2)}</td>
                <td>${((t.buy_fee||0)+(t.sell_fee||0)).toFixed(2)}</td>
                <td style="color:${t.ret>=0?'var(--up)':'var(--down)'};">${(t.ret*100).toFixed(2)}%</td>
              </tr>
            `).join('')}
          </tbody>
        </table>
      </div>
    </div>
  `;
  document.getElementById('bt-scr-result').innerHTML = html;
  // 净值曲线
  const ctx = document.getElementById('bt-scr-chart');
  if (window.echarts && ctx && r.equity && r.equity.length) {
    if (_scrChart) _scrChart.dispose();
    _scrChart = window.echarts.init(ctx);
    const pctData = r.equity.map(e => Number(((e.value - 1) * 100).toFixed(2)));
    _scrChart.setOption({
      tooltip: {
        trigger: 'axis',
        formatter: params => {
          const p = params && params[0];
          if (!p) return '';
          const color = p.value >= 0 ? 'var(--up)' : 'var(--down)';
          return `${p.axisValue}<br/>收益率：<span style="color:${color};font-weight:600;">${p.value.toFixed(2)}%</span>`;
        },
      },
      grid: { left: 50, right: 20, top: 20, bottom: 40 },
      xAxis: { type: 'category', data: r.equity.map(e => e.date), axisLabel: { fontSize: 10 } },
      yAxis: { type: 'value', scale: true, axisLabel: { fontSize: 10, formatter: '{value}%' } },
      series: [{ name: '收益率', type: 'line', data: pctData, smooth: true, areaStyle: { opacity: 0.15 } }],
    });
  }
}

export async function runTimingBacktest() {
  const symbol = document.getElementById('bt-tm-symbol').value.trim();
  if (!symbol) { showToast('请输入股票代码', 'error'); return; }
  const body = {
    symbol,
    strategy: document.getElementById('bt-tm-strategy').value,
    params: {
      fast: Number(document.getElementById('bt-tm-fast').value),
      slow: Number(document.getElementById('bt-tm-slow').value),
    },
    days: Number(document.getElementById('bt-tm-days').value),
    cost_model: _costPayload('bt-tm-cost'),
  };
  const resEl = document.getElementById('bt-tm-result');
  resEl.innerHTML = '<div style="text-align:center;padding:20px;color:var(--text3);">回测中...</div>';
  try {
    const r = await fetch('/api/backtest/timing', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(body),
    }).then(r => r.json());
    if (r.code !== 0) throw new Error(r.msg || '回测失败');
    _renderTimingResult(r);
  } catch (e) {
    resEl.innerHTML = `<div style="color:var(--down);">回测失败: ${e.message}</div>`;
  }
}

function _renderTimingResult(r) {
  const m = r.metrics || {};
  const html = `
    <div style="display:flex;gap:12px;margin-bottom:8px;flex-wrap:wrap;">
      <div class="metric-chip">总收益 <b style="color:${(m.total_return||0)>=0?'var(--up)':'var(--down)'};">${((m.total_return||0)*100).toFixed(2)}%</b></div>
      <div class="metric-chip">年化 <b style="color:${(m.annual_return||0)>=0?'var(--up)':'var(--down)'};">${((m.annual_return||0)*100).toFixed(2)}%</b></div>
      <div class="metric-chip">最大回撤 <b style="color:var(--down);">${((m.max_drawdown||0)*100).toFixed(2)}%</b></div>
      <div class="metric-chip">夏普 <b>${(m.sharpe||0).toFixed(2)}</b></div>
      <div class="metric-chip">Sortino <b>${(m.sortino||0).toFixed(2)}</b></div>
      <div class="metric-chip">Calmar <b>${(m.calmar||0).toFixed(2)}</b></div>
      <div class="metric-chip">年化波动 <b>${((m.volatility||0)*100).toFixed(1)}%</b></div>
      <div class="metric-chip">胜率 <b>${((m.win_rate||0)*100).toFixed(1)}%</b></div>
      <div class="metric-chip">交易次数 <b>${m.trade_count||0}</b></div>
    </div>
    ${_costLine(r)}
    <div id="bt-tm-eq-chart" style="height:240px;"></div>
    <div style="margin-top:12px;">
      <div style="font-size:12px;color:var(--text3);margin-bottom:6px;">交易明细：</div>
      <div style="max-height:200px;overflow:auto;border:1px solid var(--border);border-radius:4px;">
        <table style="width:100%;font-size:11px;border-collapse:collapse;">
          <thead style="background:var(--surface3);position:sticky;top:0;">
            <tr><th style="padding:4px;text-align:left;">买入日</th><th>买入价</th><th>卖出日</th><th>卖出价</th><th>股数</th><th>费用(元)</th><th>净收益</th></tr>
          </thead>
          <tbody>
            ${(r.trades||[]).slice().reverse().map(t => `
              <tr style="border-top:1px solid var(--border);">
                <td style="padding:4px;">${t.buy_date}</td>
                <td>${t.buy_px.toFixed(2)}</td>
                <td>${t.sell_date}</td>
                <td>${t.sell_px.toFixed(2)}</td>
                <td>${t.shares||0}</td>
                <td>${((t.buy_fee||0)+(t.sell_fee||0)).toFixed(2)}</td>
                <td style="color:${t.ret>=0?'var(--up)':'var(--down)'};">${(t.ret*100).toFixed(2)}%</td>
              </tr>
            `).join('')}
          </tbody>
        </table>
      </div>
    </div>
  `;
  document.getElementById('bt-tm-result').innerHTML = html;
  const ctx = document.getElementById('bt-tm-eq-chart');
  if (window.echarts && ctx && r.equity && r.equity.length) {
    if (_tmEqChart) _tmEqChart.dispose();
    _tmEqChart = window.echarts.init(ctx);
    const pctData = r.equity.map(e => Number(((e.value - 1) * 100).toFixed(2)));
    _tmEqChart.setOption({
      tooltip: {
        trigger: 'axis',
        formatter: params => {
          const p = params && params[0];
          if (!p) return '';
          const color = p.value >= 0 ? 'var(--up)' : 'var(--down)';
          return `${p.axisValue}<br/>收益率：<span style="color:${color};font-weight:600;">${p.value.toFixed(2)}%</span>`;
        },
      },
      grid: { left: 50, right: 20, top: 20, bottom: 40 },
      xAxis: { type: 'category', data: r.equity.map(e => e.date), axisLabel: { fontSize: 10 } },
      yAxis: { type: 'value', scale: true, axisLabel: { fontSize: 10, formatter: '{value}%' } },
      series: [{ name: '收益率', type: 'line', data: pctData, smooth: true, areaStyle: { opacity: 0.15 } }],
    });
  }
}

export async function initBacktestView() {
  await _ensureFields();
}
