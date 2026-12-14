'use strict';

/**
 * 东财掘金（EMT）仿真盘模块：行情与买卖调试。
 * 所有数据走 /api/emt/* 接口（宿主机 emt_gateway.py → gm SDK → 掘金仿真账户）。
 */

import { apiGet, apiPost } from './api.js';
import { showToast, fmt, fmtVol } from './utils.js';

// gm OrderStatus 枚举 → 中文
const STATUS_MAP = {
  1: '已报', 2: '部分成交', 3: '全部成交', 5: '已撤',
  6: '已挂起', 8: '待报', 9: '已提交至柜台', 10: '已提交',
  12: '已拒绝', 14: '柜台已拒绝',
};

function _statusText(s) {
  return STATUS_MAP[s] || (s == null ? '-' : String(s));
}

function _esc(v) {
  return String(v == null ? '' : v)
    .replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;')
    .replace(/"/g, '&quot;');
}

// ─────────────────────────────────────────────
// 初始化
// ─────────────────────────────────────────────

export async function initEmtView() {
  bindEvents();
  await refreshStatus();
  // 网关在线时自动拉取账户/持仓/委托
  try {
    const st = await apiGet('/api/emt/status');
    if (st && st.connected) {
      loadAccount();
      loadPositions();
      loadOrders();
      loadTradeLog();
      const input = document.getElementById('emt-symbol-input');
      if (input && !input.value) {
        input.value = '601288,600000';
        loadQuotes();
      }
    }
  } catch (e) { /* 忽略 */ }
}

function bindEvents() {
  const root = document.getElementById('view-emt');
  if (!root || root.dataset.bound === '1') return;
  root.dataset.bound = '1';

  root.querySelector('#emt-refresh-status').addEventListener('click', refreshStatus);
  root.querySelector('#emt-query-all').addEventListener('click', () => {
    loadAccount(); loadPositions(); loadOrders(); loadTradeLog();
  });
  root.querySelector('#emt-refresh-quotes').addEventListener('click', () => loadQuotes(true));
  root.querySelector('#emt-query-positions').addEventListener('click', loadPositions);
  root.querySelector('#emt-query-orders').addEventListener('click', loadOrders);
  root.querySelector('#emt-query-log').addEventListener('click', loadTradeLog);
  root.querySelector('#emt-place-order').addEventListener('click', onPlaceOrder);
  root.querySelector('#emt-symbol-input').addEventListener('keydown', (e) => {
    if (e.key === 'Enter') loadQuotes(true);
  });
}

// ─────────────────────────────────────────────
// 状态
// ─────────────────────────────────────────────

async function refreshStatus() {
  const el = document.getElementById('emt-status-text');
  try {
    const data = await apiGet('/api/emt/status');
    const gwCls = data.connected ? 'ok' : 'err';
    const acc = data.account_name ? ` (${data.account_name})` : '';
    el.innerHTML = `<span class="qmt-badge ${gwCls}">` +
      (data.connected ? `仿真账户已连接${_esc(acc)}` : '网关未连接') + '</span>';
    if (!data.connected) {
      const hint = data.hint || '请在宿主机启动 finacal\\scripts\\emt_gateway.py';
      el.innerHTML += `<span class="qmt-err">${_esc(data.last_error || hint)}</span>`;
    }
  } catch (e) {
    el.innerHTML = '<span class="qmt-badge err">状态查询失败</span>';
  }
}

// ─────────────────────────────────────────────
// 行情
// ─────────────────────────────────────────────

async function loadQuotes(manual = false) {
  const input = document.getElementById('emt-symbol-input').value.trim();
  if (!input) {
    if (manual) showToast('请输入股票代码');
    return;
  }
  const symbols = input.split(/[,，\s]+/).filter(Boolean);
  const tbody = document.querySelector('#emt-quotes-table tbody');
  tbody.innerHTML = '<tr data-loading-text><td colspan="6" class="hint">加载中...</td></tr>';
  try {
    const data = await apiGet('/api/emt/quotes?symbols=' + encodeURIComponent(symbols.join(',')));
    const rows = Object.values(data || {});
    if (!rows.length) {
      tbody.innerHTML = '<tr><td colspan="6" class="hint">无数据</td></tr>';
      return;
    }
    tbody.innerHTML = rows.map(r => {
      const pct = r.open ? (r.price - r.open) / r.open * 100 : 0;
      const pctClass = pct > 0 ? 'up' : (pct < 0 ? 'down' : '');
      const pctSign = pct > 0 ? '+' : '';
      return `<tr>
        <td>${_esc(r.symbol)}</td>
        <td>${fmt(r.price)}</td>
        <td>${fmt(r.bid_p)} / ${fmt(r.ask_p)}</td>
        <td>${fmt(r.open)}</td>
        <td>${fmt(r.high)} / ${fmt(r.low)}</td>
        <td>${fmtVol(r.cum_volume)}</td>
      </tr>`;
    }).join('');
    // 点击行自动填入下单代码与价格
    tbody.querySelectorAll('tr').forEach((tr, i) => {
      tr.style.cursor = 'pointer';
      tr.onclick = () => {
        const r = rows[i];
        document.getElementById('emt-order-symbol').value = r.symbol;
        document.getElementById('emt-order-price').value = r.price;
      };
    });
  } catch (e) {
    tbody.innerHTML = `<tr><td colspan="6" class="hint err">${_esc(e.message)}</td></tr>`;
  }
}

// ─────────────────────────────────────────────
// 账户与持仓
// ─────────────────────────────────────────────

async function loadAccount() {
  const el = document.getElementById('emt-account-info');
  el.innerHTML = '';
  try {
    const data = await apiGet('/api/emt/account');
    el.innerHTML = `
      <div class="summary-card">
        <div class="summary-label">总资产</div>
        <div class="summary-value">${fmt(data.nav)}</div>
      </div>
      <div class="summary-card">
        <div class="summary-label">可用资金</div>
        <div class="summary-value">${fmt(data.available)}</div>
      </div>
      <div class="summary-card">
        <div class="summary-label">持仓市值</div>
        <div class="summary-value">${fmt(data.market_value)}</div>
      </div>
      <div class="summary-card">
        <div class="summary-label">冻结资金</div>
        <div class="summary-value">${fmt(data.frozen)}</div>
      </div>
      <div class="summary-card">
        <div class="summary-label">账户</div>
        <div class="summary-value" style="font-size:16px;">${_esc(data.account_name || data.account_id || '-')}</div>
        <div class="summary-sub">掘金仿真盘</div>
      </div>`;
  } catch (e) {
    el.innerHTML = `<div class="qmt-empty">${_esc(e.message)}</div>`;
  }
}

async function loadPositions() {
  const tbody = document.querySelector('#emt-positions-table tbody');
  tbody.innerHTML = '<tr><td colspan="6" class="hint">查询中...</td></tr>';
  try {
    const data = await apiGet('/api/emt/positions');
    const list = (data && data.positions) || [];
    if (!list.length) {
      tbody.innerHTML = '<tr><td colspan="6" class="hint">无持仓</td></tr>';
      return;
    }
    tbody.innerHTML = list.map(p => {
      const pctClass = p.fpnl >= 0 ? 'up' : 'down';
      return `<tr>
        <td>${_esc(p.symbol)}</td>
        <td>${p.volume}</td>
        <td>${p.available_now}</td>
        <td>${fmt(p.vwap)}</td>
        <td>${fmt(p.market_value)}</td>
        <td class="${pctClass}">${fmt(p.fpnl)}</td>
      </tr>`;
    }).join('');
    // 点击行填入卖出表单
    tbody.querySelectorAll('tr').forEach((tr, i) => {
      tr.style.cursor = 'pointer';
      tr.onclick = () => {
        const p = list[i];
        document.getElementById('emt-order-symbol').value = p.symbol;
        document.getElementById('emt-order-side').value = 'sell';
        document.getElementById('emt-order-quantity').value = Math.min(p.available_now, 1000);
        showToast(`已填入 ${p.symbol} 卖出表单（可用 ${p.available_now}）`);
      };
    });
  } catch (e) {
    tbody.innerHTML = `<tr><td colspan="6" class="hint err">${_esc(e.message)}</td></tr>`;
  }
}

// ─────────────────────────────────────────────
// 委托与撤单
// ─────────────────────────────────────────────

async function loadOrders() {
  const tbody = document.querySelector('#emt-orders-table tbody');
  tbody.innerHTML = '<tr><td colspan="7" class="hint">查询中...</td></tr>';
  try {
    const data = await apiGet('/api/emt/orders');
    const list = (data && data.orders) || [];
    if (!list.length) {
      tbody.innerHTML = '<tr><td colspan="7" class="hint">无委托（独立模式仅显示网关会话内的委托）</td></tr>';
      return;
    }
    tbody.innerHTML = list.map(o => {
      const sideText = o.side === 'buy' ? '买入' : '卖出';
      const sideCls = o.side === 'buy' ? 'up' : 'down';
      const canCancel = o.status !== 5 && o.status !== 3;
      const oid = _esc(o.cl_ord_id || '');
      return `<tr>
        <td title="${oid}">${oid.slice(0, 8)}…</td>
        <td>${_esc(o.symbol)}</td>
        <td class="${sideCls}">${sideText}</td>
        <td>${fmt(o.price)}</td>
        <td>${o.volume}</td>
        <td>${_statusText(o.status)}</td>
        <td>${canCancel ? `<button class="btn-sm" data-cancel="${oid}">撤单</button>` : '-'}</td>
      </tr>`;
    }).join('');
    tbody.querySelectorAll('button[data-cancel]').forEach(btn => {
      btn.addEventListener('click', () => onCancelOrder(btn.dataset.cancel));
    });
  } catch (e) {
    tbody.innerHTML = `<tr><td colspan="7" class="hint err">${_esc(e.message)}</td></tr>`;
  }
}

async function onCancelOrder(orderId) {
  if (!window.confirm(`确认撤单 ${String(orderId).slice(0, 8)}… ？`)) return;
  try {
    await apiPost('/api/emt/cancel_order', { order_id: orderId });
    showToast('撤单请求已发送');
    setTimeout(loadOrders, 800);
    setTimeout(loadTradeLog, 800);
  } catch (e) {
    showToast('撤单失败: ' + e.message);
  }
}

async function loadTradeLog() {
  const tbody = document.querySelector('#emt-log-table tbody');
  tbody.innerHTML = '<tr><td colspan="7" class="hint">查询中...</td></tr>';
  try {
    const data = await apiGet('/api/emt/trade_log');
    if (!data || !data.length) {
      tbody.innerHTML = '<tr><td colspan="7" class="hint">无记录</td></tr>';
      return;
    }
    tbody.innerHTML = data.map(l => `
      <tr>
        <td>${_esc(l.created_at || '')}</td>
        <td>${_esc(l.symbol)}</td>
        <td class="${l.side === 'buy' ? 'up' : 'down'}">${l.side === 'buy' ? '买入' : l.side === 'sell' ? '卖出' : _esc(l.side)}</td>
        <td>${fmt(l.price)}</td>
        <td>${l.quantity}</td>
        <td>${fmt(l.amount)}</td>
        <td>${_esc(l.status)} ${_esc(l.message || '')}</td>
      </tr>`).join('');
  } catch (e) {
    tbody.innerHTML = `<tr><td colspan="7" class="hint err">${_esc(e.message)}</td></tr>`;
  }
}

// ─────────────────────────────────────────────
// 下单
// ─────────────────────────────────────────────

async function onPlaceOrder() {
  const symbol = document.getElementById('emt-order-symbol').value.trim();
  const side = document.getElementById('emt-order-side').value;
  const price = parseFloat(document.getElementById('emt-order-price').value);
  const quantity = parseInt(document.getElementById('emt-order-quantity').value);
  const orderType = document.getElementById('emt-order-type').value;
  const confirm = document.getElementById('emt-order-confirm').checked;

  if (!symbol) return showToast('请输入代码');
  if (!side) return showToast('请选择方向');
  if (orderType === 'limit' && (!price || price <= 0)) return showToast('限价单请输入价格');
  if (!quantity || quantity <= 0) return showToast('请输入数量');
  if (quantity % 100 !== 0) return showToast('数量必须是 100 的整数倍');
  if (!confirm) return showToast('请勾选"确认下单（仿真盘）"');

  const amount = (orderType === 'market' ? 0 : price * quantity);
  const amountText = amount ? `，金额约 ${amount.toFixed(2)} 元` : '';
  if (!window.confirm(`确认仿真盘${side === 'buy' ? '买入' : '卖出'} ${symbol} ${quantity}股` +
      (orderType === 'limit' ? ` @ ${price}` : '（市价）') + `${amountText}？`)) {
    return;
  }

  try {
    const data = await apiPost('/api/emt/place_order', {
      symbol, side, price: price || 0, quantity, order_type: orderType, confirm: true
    });
    const o = (data && data.order) || {};
    showToast(`下单成功，订单号: ${String(o.cl_ord_id || '').slice(0, 8)}…`);
    document.getElementById('emt-order-confirm').checked = false;
    setTimeout(loadOrders, 800);
    setTimeout(loadTradeLog, 800);
    setTimeout(loadAccount, 1500);
  } catch (e) {
    showToast('下单失败: ' + e.message);
  }
}
