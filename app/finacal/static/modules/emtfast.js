'use strict';

/**
 * 东财 EMT 极速柜台面板（账号 tab 内，/api/emtfast/*）。
 *
 * 数据链路：这里 → Flask(/api/emtfast/*) → TCP 57802 → scripts/emtfast_gateway.py
 *          → ctypes → emt_trader_api_c.dll → 券商极速柜台
 *
 * 注意与同页「东方财富」启动器里的掘金量化（gm SDK）不是一套东西。
 * 柜台接口不提供持仓现价/浮盈（EMT 的 unrealized_pnl 是保留字段），
 * 所以持仓表只显示成本，不编盈亏。
 */

import { apiGet, apiPost } from './api.js';

let _bound = false;
let _status = null;
let _busy = false;

const $ = id => document.getElementById(id);

/**
 * 「东方财富」第 4 张 EMT 卡片点击：首次展开才初始化面板（懒加载），再次点击收起。
 */
export function toggleEmtFastPanel() {
  const panel = $('emtfast-panel');
  if (!panel) return;
  const show = panel.style.display === 'none';
  panel.style.display = show ? '' : 'none';
  if (!show) return;
  if (_bound) refreshAll(false);
  else initEmtFastPanel();
}

export function initEmtFastPanel() {
  if (_bound) return;
  const panel = $('emtfast-panel');
  if (!panel) return;
  _bound = true;

  $('emtfast-cfg-btn').addEventListener('click', toggleConfig);
  $('emtfast-cfg-save').addEventListener('click', saveConfig);
  $('emtfast-cfg-demo').addEventListener('click', () => {
    // 官方 demo（demo/trade_demo.cpp）里写死的示例交易柜台地址，用于验证网络可达
    $('emtfast-host').value = '61.152.230.41';
    $('emtfast-port').value = '19088';
    if (!$('emtfast-clientid').value) $('emtfast-clientid').value = '1';
  });
  $('emtfast-conn-btn').addEventListener('click', onConnectClick);
  $('emtfast-refresh-btn').addEventListener('click', () => refreshAll(true));
  $('emtfast-order-tbody').addEventListener('click', onOrderTableClick);

  refreshAll(false);
}

// ─────────────────────────────────────────────
// 状态
// ─────────────────────────────────────────────

async function loadStatus() {
  try {
    _status = await apiGet('/api/emtfast/status');
  } catch (e) {
    _status = { gateway_started: false, connected: false, last_error: e.message };
  }
  renderStatus();
  return _status;
}

function renderStatus() {
  const s = _status || {};
  const badge = $('emtfast-badge');
  const connBtn = $('emtfast-conn-btn');
  if (badge) {
    let txt;
    if (!s.gateway_started) txt = '网关未启动';
    else if (!s.connected) txt = '网关在线 · 未登录';
    else txt = `已连接 ${s.account || ''} · 交易日 ${s.trading_day || '—'}`;
    badge.textContent = txt;
  }
  if (connBtn) {
    connBtn.textContent = s.connected ? '断开' : '连接';
    connBtn.disabled = _busy;
  }
  const hint = $('emtfast-pos-hint');
  if (hint) {
    const c = s.conf || {};
    if (!c.configured) {
      hint.textContent = '未配置柜台地址/账号：点右上「配置」填券商给的 IP、端口、资金账号';
    } else if (!s.connected) {
      hint.textContent = `目标 ${c.host}:${c.port} · 账号 ${c.user} · ${s.last_error || '未登录'}`;
    } else {
      hint.textContent = `EMT API ${s.api_version || '—'} · ${s.server || ''} · client_id ${s.client_id || '-'}`;
    }
  }
}

async function refreshAll(force) {
  const s = await loadStatus();
  if (!s.connected) {
    if (force) {
      $('emtfast-summary').style.display = 'none';
      $('emtfast-pos-tbody').innerHTML = '<tr><td colspan="6" style="color:var(--text3);padding:14px;">未连接 · 点「连接」登录柜台后自动拉取</td></tr>';
      $('emtfast-order-tbody').innerHTML = '<tr><td colspan="8" style="color:var(--text3);padding:14px;">未连接</td></tr>';
    }
    return;
  }
  await Promise.all([loadAsset(), loadPositions(), loadOrders()]);
}

// ─────────────────────────────────────────────
// 连接 / 断开
// ─────────────────────────────────────────────

async function onConnectClick() {
  if (_busy) return;
  const connected = (_status || {}).connected;
  setBusy(true, connected ? '断开中…' : '连接中…');
  try {
    if (connected) {
      await apiPost('/api/emtfast/disconnect', {});
      await refreshAll(true);
      return;
    }
    // 后端会自动拉起网关，登录是同步阻塞调用（几秒）
    const r = await apiPost('/api/emtfast/connect', {});
    await refreshAll(true);
    if (!r) return;
  } catch (e) {
    alert('连接失败：' + e.message);
    await loadStatus();
  } finally {
    setBusy(false);
  }
}

function setBusy(on, text) {
  _busy = on;
  const btn = $('emtfast-conn-btn');
  if (!btn) return;
  btn.disabled = on;
  if (on) btn.textContent = text;
}

// ─────────────────────────────────────────────
// 配置
// ─────────────────────────────────────────────

async function toggleConfig() {
  const box = $('emtfast-cfg');
  const show = box.style.display === 'none';
  box.style.display = show ? '' : 'none';
  if (!show) return;
  try {
    const c = await apiGet('/api/emtfast/config');
    $('emtfast-host').value = c.host || '';
    $('emtfast-port').value = c.port || '';
    $('emtfast-user').value = c.user || '';
    $('emtfast-clientid').value = c.client_id || 1;
    $('emtfast-socktype').value = String(c.sock_type || 1);
    $('emtfast-maxamt').value = c.max_order_amount || 500000;
    $('emtfast-pwd').value = '';
    // 柜台按 IP 白名单鉴权，不校验密码（官方 FAQ Q48），所以默认提示是「可留空」
    $('emtfast-pwd').placeholder = c.password_set
      ? '已存密码，留空 = 不修改'
      : '柜台按 IP 白名单鉴权，不校验密码';
  } catch (e) {
    alert('读取配置失败：' + e.message);
  }
}

async function saveConfig() {
  const body = {
    host: $('emtfast-host').value.trim(),
    port: parseInt($('emtfast-port').value, 10) || 0,
    user: $('emtfast-user').value.trim(),
    password: $('emtfast-pwd').value,
    client_id: parseInt($('emtfast-clientid').value, 10) || 1,
    sock_type: parseInt($('emtfast-socktype').value, 10) || 1,
    max_order_amount: parseFloat($('emtfast-maxamt').value) || 500000,
  };
  if (!body.host || !body.port || !body.user) {
    alert('柜台地址 / 端口 / 资金账号必填');
    return;
  }
  try {
    await apiPost('/api/emtfast/config', body);
    $('emtfast-pwd').value = '';
    $('emtfast-cfg').style.display = 'none';
    await loadStatus();
  } catch (e) {
    alert('保存失败：' + e.message);
  }
}

// ─────────────────────────────────────────────
// 资金 / 持仓 / 委托
// ─────────────────────────────────────────────

const _money = v => (typeof v === 'number' && isFinite(v))
  ? v.toLocaleString('zh-CN', { minimumFractionDigits: 2, maximumFractionDigits: 2 })
  : '—';

async function loadAsset() {
  const box = $('emtfast-summary');
  if (!box) return;
  try {
    const a = await apiGet('/api/emtfast/asset');
    const cards = [
      ['总资产', _money(a.total_asset), '含证券资产与预扣资金'],
      ['可用资金', _money(a.buying_power), '可下单金额'],
      ['证券资产', _money(a.security_asset), '柜台口径'],
      ['预扣资金', _money(a.withholding_amount), '在途委托冻结'],
    ];
    box.innerHTML = cards.map(([label, val, sub]) =>
      `<div class="summary-card">
        <div class="summary-label">${label}</div>
        <div class="summary-value">${val}</div>
        <div class="summary-sub">${sub}</div>
      </div>`).join('');
    box.style.display = '';
  } catch (e) {
    box.style.display = 'none';
  }
}

async function loadPositions() {
  const tbody = $('emtfast-pos-tbody');
  if (!tbody) return;
  tbody.innerHTML = '<tr><td colspan="6" style="color:var(--text3);padding:14px;">查询中…</td></tr>';
  try {
    const d = await apiGet('/api/emtfast/positions');
    const rows = d.positions || [];
    if (!rows.length) {
      tbody.innerHTML = '<tr><td colspan="6" style="color:var(--text3);padding:14px;">柜台返回 0 条持仓</td></tr>';
      return;
    }
    tbody.innerHTML = rows.map(r => `<tr>
      <td>${r.ticker || '—'}</td>
      <td>${r.name || '<span style="color:var(--text3)">—</span>'}</td>
      <td class="num">${(r.total_qty || 0).toLocaleString()}</td>
      <td class="num">${(r.sellable_qty || 0).toLocaleString()}</td>
      <td class="num">${_money(r.avg_price)}</td>
      <td class="num">${_money(r.cost_amount)}</td>
    </tr>`).join('');
  } catch (e) {
    tbody.innerHTML = `<tr><td colspan="6" style="color:var(--down);padding:14px;">持仓查询失败：${e.message}</td></tr>`;
  }
}

async function loadOrders() {
  const tbody = $('emtfast-order-tbody');
  if (!tbody) return;
  tbody.innerHTML = '<tr><td colspan="8" style="color:var(--text3);padding:14px;">查询中…</td></tr>';
  try {
    const d = await apiGet('/api/emtfast/orders');
    const rows = d.orders || [];
    if (!rows.length) {
      tbody.innerHTML = '<tr><td colspan="8" style="color:var(--text3);padding:14px;">当日无委托</td></tr>';
      return;
    }
    tbody.innerHTML = rows.map(o => {
      const t = String(o.insert_time || '');
      const hhmmss = t.length >= 14 ? `${t.slice(8, 10)}:${t.slice(10, 12)}:${t.slice(12, 14)}` : '—';
      // 与全站一致：买红卖绿
      const sideTxt = o.side === 1 ? '<span class="up">买</span>' : '<span class="down">卖</span>';
      // 只有「未成交 / 部分成交」和「已报」可撤
      const canCancel = o.status === 0 || o.status === 2 || o.status === 4;
      const act = canCancel
        ? `<button class="btn-sm" data-cancel="${o.order_emt_id}">撤</button>`
        : '<span style="color:var(--text3)">—</span>';
      return `<tr>
        <td>${hhmmss}</td>
        <td>${o.ticker || '—'}</td>
        <td>${sideTxt}</td>
        <td class="num">${_money(o.price)}</td>
        <td class="num">${(o.quantity || 0).toLocaleString()}</td>
        <td class="num">${(o.qty_traded || 0).toLocaleString()}</td>
        <td>${o.status_text || '—'}</td>
        <td>${act}</td>
      </tr>`;
    }).join('');
  } catch (e) {
    tbody.innerHTML = `<tr><td colspan="8" style="color:var(--down);padding:14px;">委托查询失败：${e.message}</td></tr>`;
  }
}

async function onOrderTableClick(ev) {
  const btn = ev.target.closest('button[data-cancel]');
  if (!btn) return;
  const oid = btn.dataset.cancel;
  if (!confirm(`确认撤销委托 ${oid}？`)) return;
  btn.disabled = true;
  btn.textContent = '…';
  try {
    await apiPost('/api/emtfast/cancel', { order_emt_id: Number(oid), confirm: true });
    await loadOrders();
  } catch (e) {
    alert('撤单失败：' + e.message);
    btn.disabled = false;
    btn.textContent = '撤';
  }
}
