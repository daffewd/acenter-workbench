'use strict';

/**
 * 东财模块：自选股（客户端本地 self_stock.db）+ 持仓（仿真人操作客户端读屏 OCR）。
 * 自选走 GET /api/em/watchlist[/refresh]；持仓走 POST /api/em/positions（抓取约 10-40 秒，
 * 期间后端会短暂接管鼠标，前端按钮置灰提示）。
 */

import { apiGet, apiPost } from './api.js';
import { showToast } from './utils.js';

// ─────────────────────────────────────────────
// 登录态探针（cookie 掉了是**静默**失效，必须显式提示）
//   .18.cn        证券交易（收益分析）—— 只在客户端打开收益分析页时才写
//   .eastmoney.com 门户账号（自选）    —— 登录后长期有效
// 两种情况都不会报错：收益退旧快照、自选拉不到。所以每次进东财页主动探一次。
// ─────────────────────────────────────────────

let _cookieProbeAt = 0;
let _cookieProbeBound = false;

// 自动拉起（2026-11-24）：登录态失效时不用人点按钮，直接把客户端拉起来续会话。
// 只在**东财收益**页自动触发 —— 那边一进来就是在等数据；自选页只是提示，别无缘无故抢鼠标。
// 真正的节流在后端（两次间隔 6h、每天最多 2 次），前端只管别重复发。
let _autoWaking = false;
let _autoWakeDone = false;      // 本次会话已自动处理过：失败了也别反复抢鼠标
let _autoWakeAllowed = false;   // 只有收益页会把它置 true

export async function renderEmCookieAlert(force = false, opts = {}) {
  if (opts.auto) _autoWakeAllowed = true;
  const boxes = document.querySelectorAll('.em-cookie-alert');
  if (!boxes.length) return;
  if (!force && Date.now() - _cookieProbeAt < 60000) return;
  let d = null;
  try {
    d = await apiGet('/api/em/cookie/probe' + (force ? '?live=1' : ''));
  } catch (e) {
    boxes.forEach(b => { b.style.display = 'none'; });
    return;
  }
  _cookieProbeAt = Date.now();
  const bad = ((d && d.items) || []).filter(i => !i.ok);
  if (!bad.length) {
    boxes.forEach(b => { b.style.display = 'none'; b.innerHTML = ''; });
    return;
  }
  /* 能靠「拉起客户端」自愈的只有 .18.cn（证券交易/收益分析）这一条：
     会话过期 → 打开一次收益分析页就续上。门户账号（.eastmoney.com）掉了要人输密码，
     拉起客户端修不了，只能提示。 */
  const tradeBad = bad.find(i => i.need === 'jyweb_session');
  if (tradeBad && _autoWakeAllowed && !_autoWakeDone && !_autoWaking) {
    autoWakeEmSession('page');        // 先让提示条出现，再去后台跑
  }
  const rows = bad.map(i =>
    `<div class="em-cookie-row">
       <b>${i.label}</b>（${i.suffix}）：${i.err || '不可用'}
       <span class="em-cookie-fix">→ ${i.fix}</span>
     </div>`).join('');
  const autoTxt = _autoWaking
    ? '<div class="em-cookie-auto">正在自动拉起东财客户端续会话（约 20~60 秒，期间请不要动鼠标键盘）…</div>'
    : (_autoWakeDone && tradeBad
      ? '<div class="em-cookie-auto">已自动拉起过一次；仍失败就点「唤醒登录」重试，或在客户端手动登录。</div>'
      : '');
  const html = `
    <div class="em-cookie-head">
      <span>东财登录态失效</span>
      <span class="em-cookie-ts">${d && d.asof ? '探测于 ' + d.asof : ''}</span>
      <button class="btn-sm em-cookie-wake" title="让东财客户端打开一次「收益分析」页，续上 .18.cn 的服务端会话（约 20~60s，期间会接管鼠标键盘）">唤醒登录</button>
      <button class="btn-sm em-cookie-reprobe">重新探测</button>
    </div>
    ${autoTxt}
    ${rows}
    <div class="em-cookie-note">cookie 是从客户端 CEF 库解出来的；服务端不会因此报错，只会悄悄退到旧数据。后台每天 18:00 会自动校验一次并拉起客户端修复。</div>`;
  boxes.forEach(b => { b.style.display = ''; b.innerHTML = html; });
  if (!_cookieProbeBound) {
    _cookieProbeBound = true;
    document.addEventListener('click', (e) => {
      if (!e.target.closest('.em-cookie-reprobe')) return;
      _cookieProbeAt = 0;
      renderEmCookieAlert(true);
    });
  }
}

/** 自动拉起：走守卫接口（后端决定要不要真拉，节流也在后端）。 */
async function autoWakeEmSession(reason) {
  if (_autoWaking || _autoWakeDone) return null;
  _autoWaking = true;
  document.querySelectorAll('.em-cookie-alert').forEach(b => {
    b.style.display = '';
    b.innerHTML = `<div class="em-cookie-head"><span>东财登录态失效</span>
      <span class="em-cookie-ts">正在自动拉起东财客户端续会话（约 20~60 秒，期间请不要动鼠标键盘）…</span></div>`;
  });
  let out = null;
  try {
    out = (await apiPost('/api/em/session/guard/check', { allow_wake: true, trigger: reason || 'page' })) || {};
    if (out.woke && out.ok_after) {
      showToast('东财登录态已自动续上', 'success');
      if (document.getElementById('em-profit-refresh')) refreshAllEm();
    } else if (out.skipped) {
      showToast('未自动拉起：' + out.skipped, '');
    } else if (out.woke) {
      showToast('已拉起客户端，但会话未续上：' + (out.msg_after || ''), 'error');
    } else if (out.ok) {
      showToast('东财登录态正常', 'success');
    }
  } catch (e) {
    showToast('自动拉起失败：' + e.message, 'error');
  } finally {
    _autoWaking = false;
    _autoWakeDone = true;
    _cookieProbeAt = 0;
    renderEmCookieAlert(true);
  }
  return out;
}

// 唤醒 `.18.cn` 会话：后端让客户端真打开一次收益分析页（约 20~60s，会抢鼠标）
let _waking = false;
async function wakeEmSession(btn) {
  if (_waking) return;
  _waking = true;
  if (btn) { btn.disabled = true; btn.textContent = '唤醒中…'; }
  let ok = false;
  try {
    const r = (await apiPost('/api/em/session/wake', {})) || {};
    ok = true;
    btn && (btn.textContent = '已唤醒');
    console.info('东财会话唤醒', r);
  } catch (e) {
    alert('唤醒失败：' + e.message + '\n\n兜底：手动在东财客户端点开「账户分析 → 收益分析」页，再回来点「刷新」。');
  } finally {
    _waking = false;
  }
  _cookieProbeAt = 0;
  renderEmCookieAlert(true);
  if (ok && document.getElementById('em-profit-refresh')) refreshAllEm();
}

// 唤醒按钮全局只绑一次（提示框可能压根没显示，不能依赖 renderEmCookieAlert 里的绑定）
document.addEventListener('click', (e) => {
  const btn = e.target.closest('.em-cookie-wake');
  if (btn) wakeEmSession(btn);
});

// ─────────────────────────────────────────────
// 东财自选（客户端本地 self_stock.db + 公开行情补充名称/现价/涨跌幅）
// ─────────────────────────────────────────────

let _emGroups = null;
let _emGroupKey = null;

export function initEmWatchView() {
  bindEmWatchRefresh();
  bindEmWatchPosRefresh();
  renderEmCookieAlert();
  loadEmWatchlist();
  loadEmWatchPositions();
}

let _emRefreshBound = false;
function bindEmWatchRefresh() {
  if (_emRefreshBound) return;
  const btn = document.getElementById('em-watch-refresh');
  if (!btn) return;
  _emRefreshBound = true;
  btn.addEventListener('click', () => loadEmWatchlist(true));
}

async function loadEmWatchlist(force = false) {
  const tbody = document.getElementById('em-watch-tbody');
  if (!tbody) return;
  if (!force && _emGroups) return;   // 本次会话已加载过（后端另有 60s 缓存）
  tbody.innerHTML = '<tr data-loading-text><td colspan="6" style="color:var(--text3);padding:14px;">加载中…</td></tr>';
  try {
    const j = await apiGet(force ? '/api/em/watchlist/refresh' : '/api/em/watchlist');
    _emGroups = j.groups || [];
    const meta = document.getElementById('em-watch-meta');
    if (meta) {
      const mt = j.source_mtime ? new Date(j.source_mtime * 1000).toLocaleString() : '';
      meta.textContent = `${j.group_count} 组 / ${j.stock_total} 只 · 库更新于 ${mt}`;
    }
    if (!_emGroups.length) {
      tbody.innerHTML = '<tr><td colspan="6" style="color:var(--text3);padding:14px;">自选为空</td></tr>';
      return;
    }
    // 默认选主组（后端已按股数降序，第一个即主自选）
    if (!_emGroupKey || !_emGroups.some(g => g.key === _emGroupKey)) {
      _emGroupKey = _emGroups[0].key;
    }
    renderEmGroupPills();
    renderEmWatchTable();
  } catch (e) {
    tbody.innerHTML = `<tr><td colspan="6" style="color:var(--down);padding:14px;">加载失败：${e.message}</td></tr>`;
  }
}

function renderEmGroupPills() {
  const box = document.getElementById('em-group-pills');
  if (!box) return;
  box.innerHTML = _emGroups.map(g =>
    `<button class="qmt-period-btn${g.key === _emGroupKey ? ' active' : ''}" data-gkey="${g.key}">${g.name} (${g.count})</button>`
  ).join('');
  if (!box.dataset.bound) {
    box.dataset.bound = '1';
    box.addEventListener('click', e => {
      const btn = e.target.closest('button[data-gkey]');
      if (!btn || btn.dataset.gkey === _emGroupKey) return;
      _emGroupKey = btn.dataset.gkey;
      box.querySelectorAll('button').forEach(b => b.classList.remove('active'));
      btn.classList.add('active');
      renderEmWatchTable();
    });
  }
}

function renderEmWatchTable() {
  const tbody = document.getElementById('em-watch-tbody');
  if (!tbody) return;
  const g = (_emGroups || []).find(x => x.key === _emGroupKey);
  if (!g) return;
  tbody.innerHTML = g.stocks.map(s => {
    const pct = s.pct;
    const pctCls = typeof pct === 'number' ? (pct > 0 ? 'up' : (pct < 0 ? 'down' : '')) : '';
    const pctTxt = typeof pct === 'number' ? (pct > 0 ? '+' : '') + pct.toFixed(2) + '%' : '—';
    const price = typeof s.price === 'number' ? s.price : '—';
    const added = typeof s.added_price === 'number' ? s.added_price : '—';
    const name = s.name ? s.name : '<span style="color:var(--text3)">—</span>';
    return `<tr>
      <td>${s.code}</td>
      <td>${name}</td>
      <td><span class="hint-badge">${s.type}</span></td>
      <td class="num">${price}</td>
      <td class="num ${pctCls}">${pctTxt}</td>
      <td class="num">${added}</td>
    </tr>`;
  }).join('');
}

// ─────────────────────────────────────────────
// 东财自选页底部的「已有持仓」：只读 /api/em/positions 的 GET 缓存，不触发客户端读屏
// ─────────────────────────────────────────────

let _watchPosBound = false;

function bindEmWatchPosRefresh() {
  if (_watchPosBound) return;
  const btn = document.getElementById('em-watch-pos-refresh');
  if (!btn) return;
  _watchPosBound = true;
  btn.addEventListener('click', () => loadEmWatchPositions());
}

async function loadEmWatchPositions() {
  const tbody = document.getElementById('em-watch-pos-tbody');
  const meta = document.getElementById('em-watch-pos-meta');
  if (!tbody) return;
  tbody.innerHTML = '<tr data-loading-text><td colspan="8" style="color:var(--text3);padding:14px;">加载中…</td></tr>';
  try {
    const j = await apiGet('/api/em/positions');
    const rows = (j && j.positions) || [];
    if (!rows.length) {
      tbody.innerHTML = '<tr><td colspan="8" style="color:var(--text3);padding:14px;">暂无缓存持仓，可到「东财持仓」页点「抓取持仓」</td></tr>';
      if (meta) meta.textContent = '暂无缓存 · 到「东财持仓」页抓取一次即可';
      return;
    }
    if (meta) {
      const t = j.grabbed_at ? new Date(j.grabbed_at * 1000).toLocaleString() : '';
      meta.textContent = `缓存 · 抓取于 ${t}${j.note ? '（' + j.note + '）' : ''}`;
    }
    tbody.innerHTML = rows.map(r => {
      const pct = r.pct;
      const pnl = r.pnl;
      const cls = (typeof pct === 'number' && pct !== 0) ? (pct > 0 ? 'up' : 'down')
        : (typeof pnl === 'number' && pnl !== 0) ? (pnl > 0 ? 'up' : 'down') : '';
      return `<tr>
        <td>${r.code || '—'}</td>
        <td>${r.name || '<span style="color:var(--text3)">—</span>'}</td>
        <td class="num">${r.qty != null ? r.qty.toLocaleString() : '—'}</td>
        <td class="num">${r.avail != null ? r.avail.toLocaleString() : '—'}</td>
        <td class="num">${_fmtNum(r.cost, 3)}</td>
        <td class="num">${_fmtNum(r.price, 3)}</td>
        <td class="num ${cls}">${typeof pct === 'number' ? (pct > 0 ? '+' : '') + pct.toFixed(3) + '%' : '—'}</td>
        <td class="num ${cls}">${typeof pnl === 'number' ? _fmtNum(pnl, 2) : '—'}</td>
      </tr>`;
    }).join('');
  } catch (e) {
    tbody.innerHTML = `<tr><td colspan="8" style="color:var(--down);padding:14px;">加载失败：${e.message}</td></tr>`;
    if (meta) meta.textContent = '加载失败';
  }
}

// ─────────────────────────────────────────────
// 东财持仓（仿真人抓取：POST /api/em/positions，后端操作客户端 + OCR）
// ─────────────────────────────────────────────

let _posBound = false;
let _posLast = null;      // 本次会话最近一次抓取结果（切 tab 回来直接渲染）
let _posRows = [];        // 最近一次渲染的持仓行（下钻算占比要用全表）
let _posGrabAt = 0;       // 这份持仓是什么时候从客户端抓的（秒）—— 成本价的时间口径
const _posExpanded = new Set();   // 已展开的代码（重抓/切 tab 回来保持展开）

export function initEmPosView() {
  if (_posBound) return;
  const btn = document.getElementById('em-pos-grab');
  if (!btn) return;
  _posBound = true;
  btn.addEventListener('click', () => grabEmPositions(true));
  // 进页面先用后端缓存预热（不触发真抓）
  apiGet('/api/em/positions').then(c => {
    if (c && c.positions && !_posLast) {
      _posLast = c;
      renderEmPositions(c);
      const meta = document.getElementById('em-pos-meta');
      if (meta) meta.innerHTML = _posMeta(c, '缓存 · ');
    }
  }).catch(() => {});
}

function _fmtNum(v, digits = 2) {
  if (typeof v !== 'number' || !isFinite(v)) return '—';
  return v.toLocaleString('zh-CN', { minimumFractionDigits: digits, maximumFractionDigits: digits });
}

/** 秒时间戳 → 人话时间。今天只写 HH:MM:SS，跨天补「M月D日」，跨年补年份。
    必须带日期：持仓缓存会放十几天，只写时分秒会被当成今天抓的。 */
function _tsLabel(sec) {
  if (!sec) return '—';
  const d = new Date(sec * 1000);
  const now = new Date();
  const hm = d.toLocaleTimeString('zh-CN', { hour12: false });
  const sameDay = d.getFullYear() === now.getFullYear()
    && d.getMonth() === now.getMonth() && d.getDate() === now.getDate();
  if (sameDay) return hm;
  const y = d.getFullYear() === now.getFullYear() ? '' : `${d.getFullYear()}年`;
  return `${y}${d.getMonth() + 1}月${d.getDate()}日 ${hm}`;
}

/** 距今天数（今天 = 0）。用于判断成本/数量这份读数过期到什么程度。 */
function _ageDays(sec) {
  if (!sec) return 0;
  return Math.max(0, Math.floor((Date.now() / 1000 - sec) / 86400));
}

async function grabEmPositions(force) {
  const btn = document.getElementById('em-pos-grab');
  const tbody = document.getElementById('em-pos-tbody');
  const meta = document.getElementById('em-pos-meta');
  if (!btn || !tbody || btn.disabled) return;
  const oldText = btn.textContent;
  btn.disabled = true;
  btn.textContent = '抓取中… 勿动鼠标';
  if (meta) meta.textContent = '正在操作客户端：读持仓表（必要时开交易面板/登录）…';
  tbody.innerHTML = '<tr><td colspan="8" style="color:var(--text3);padding:14px;">抓取中（约 10-40 秒，期间请勿动鼠标）…</td></tr>';
  try {
    const j = await apiPost('/api/em/positions', { force: force === true });
    _posLast = j;
    renderEmPositions(j);
    if (meta) {
      meta.innerHTML = _posMeta(j, '') + ` · 耗时 ${(j.elapsed_ms / 1000).toFixed(1)}s`;
    }
  } catch (e) {
    tbody.innerHTML = `<tr><td colspan="8" style="color:var(--down);padding:14px;">抓取失败：${e.message}</td></tr>`;
    if (meta) meta.textContent = '抓取失败 · 可重试一次';
  } finally {
    btn.disabled = false;
    btn.textContent = oldText;
  }
}

function renderEmPositions(j) {
  const tbody = document.getElementById('em-pos-tbody');
  const sum = document.getElementById('em-pos-summary');
  if (!tbody) return;
  const rows = j.positions || [];
  _posRows = rows;
  _posGrabAt = j.grabbed_at || 0;
  if (!rows.length) {
    tbody.innerHTML = '<tr><td colspan="8" style="color:var(--text3);padding:14px;">未识别到持仓行（客户端可能无持仓，或识别失败可重试）</td></tr>';
    if (sum) sum.style.display = 'none';
    _posExpanded.clear();
    return;
  }
  tbody.innerHTML = rows.map(r => {
    const pct = r.pct;
    const pnl = r.pnl;
    const cls = (typeof pct === 'number' && pct !== 0) ? (pct > 0 ? 'up' : 'down')
      : (typeof pnl === 'number' && pnl !== 0) ? (pnl > 0 ? 'up' : 'down') : '';
    const name = r.name || '<span style="color:var(--text3)">—</span>';
    const code = String(r.code || '').trim();
    const nm = String(r.name || '').trim();
    /* 名称 → K线（.em-pos-name 自己挡掉冒泡）；行其它位置 → 下钻明细。
       两件事必须分开：整行都能点开明细，但点名称是「去看图」。 */
    const nameCell = nm
      ? `<span class="em-pos-name" data-code="${_escAttr(code)}" data-name="${_escAttr(nm)}"
             title="点击查看 ${_escAttr(nm)} 的 K 线">${_escAttr(nm)}</span>`
      : name;
    /* 最新价：后端已经用实时行情覆盖过（r.live=true），拿不到时才回落到
       客户端抓取那一刻的价格 —— 那种情况必须标出来，别让人当成实时价。 */
    const liveTxt = j.live_at
      ? new Date(j.live_at * 1000).toLocaleTimeString('zh-CN', { hour12: false })
      : '';
    const pxTitle = r.live
      ? `实时行情 ${liveTxt}` + (r.ocr_price != null ? ` · 抓取时 ${_fmtNum(r.ocr_price, 3)}` : '')
      : `行情未取到，这里是客户端抓取时的价格${r.ocr_price != null ? '' : '（可能已过期）'}`;
    const pxCls = r.live ? '' : ' is-stale';
    return `<tr class="em-pos-row" data-code="${_escAttr(code)}">
      <td>${code || '—'}</td>
      <td>${nameCell}</td>
      <td class="num">${r.qty != null ? r.qty.toLocaleString() : '—'}</td>
      <td class="num">${r.avail != null ? r.avail.toLocaleString() : '—'}</td>
      <td class="num">${_fmtNum(r.cost, 3)}</td>
      <td class="num${pxCls}" title="${_escAttr(pxTitle)}">${_fmtNum(r.price, 3)}</td>
      <td class="num ${cls}">${typeof pct === 'number' ? (pct > 0 ? '+' : '') + pct.toFixed(3) + '%' : '—'}</td>
      <td class="num ${cls}">${typeof pnl === 'number' ? _fmtNum(pnl, 2) : '—'}</td>
    </tr>`;
  }).join('');
  _bindPosRows();
  _restorePosExpand();
  _syncPosWrap();
  if (sum) {
    const totalPnl = rows.reduce((a, r) => a + (typeof r.pnl === 'number' ? r.pnl : 0), 0);
    const totalPct = rows.reduce((a, r) => a + (typeof r.pct === 'number' ? r.pct : 0), 0);
    const cls = totalPnl > 0 ? 'up' : (totalPnl < 0 ? 'down' : '');
    const nLive = rows.filter(r => r.live).length;
    const liveAt = j.live_at
      ? new Date(j.live_at * 1000).toLocaleTimeString('zh-CN', { hour12: false }) : '';
    /* 成本/数量来自客户端读屏（抓取时刻），价格是实时行情 —— 两个口径必须分开写在卡里，
       否则「盈亏合计」看着像客户端那个数，其实已经按现在的价重算过了。 */
    const pnlSub = nLive
      ? `按实时价（${liveAt}）重算 ${nLive}/${rows.length} 只`
      : '各持仓盈亏相加（抓取时价格）';
    sum.style.display = '';
    sum.innerHTML = `
      <div class="summary-card">
        <div class="summary-label">持仓只数</div>
        <div class="summary-value">${rows.length}</div>
        <div class="summary-sub">${j.note || '客户端读屏抓取'}</div>
      </div>
      <div class="summary-card">
        <div class="summary-label">持仓盈亏合计（元）</div>
        <div class="summary-value ${cls}">${totalPnl > 0 ? '+' : ''}${_fmtNum(totalPnl)}</div>
        <div class="summary-sub ${cls}">${pnlSub}</div>
      </div>
      <div class="summary-card">
        <div class="summary-label">盈亏比例合计</div>
        <div class="summary-value ${cls}">${(totalPct > 0 ? '+' : '') + totalPct.toFixed(2)}%</div>
        <div class="summary-sub ${cls}">各持仓比例相加（非精确加权）</div>
      </div>
      <div class="summary-card">
        <div class="summary-label">抓取时间</div>
        <div class="summary-value" style="font-size:15px;">${_tsLabel(j.grabbed_at)}</div>
        <div class="summary-sub">${liveAt ? `现价更新于 ${liveAt}` : '现价未取到实时行情'} · 耗时 ${(j.elapsed_ms / 1000).toFixed(1)} 秒${_ageDays(j.grabbed_at) >= 1 ? ` · <span class="em-pos-warn">${_ageDays(j.grabbed_at)}天前</span>` : ''}</div>
      </div>`;
  }
}

// ───────────────── 东财持仓：行内交互（名称→K线 / 点行→下钻明细） ─────────────────
/* 2026-11-22 新增。两件事必须分开：
   - 点**名称** → 跳 K 线详情（.em-pos-name 自己 stopPropagation，不然会同时展开明细）
   - 点**行的其它位置** → 在下面插一条 .em-pos-exp-row 展示拆解明细（不换表、不弹窗，
     跟热门板块的 .hs-exp-row 一个套路）
   客户端读屏只给 8 列（代码/名称/持仓/可用/成本价/最新价/盈亏比例/持仓盈亏），
   所以成本市值、最新市值、每股价差、占比这些**全部按这 4 个数推算**，
   推算不出来的（比如客户端没给可用数量 → 冻结数量）一律显示 —，不猜。 */

function _escAttr(s) {
  return String(s == null ? '' : s)
    .replace(/&/g, '&amp;').replace(/"/g, '&quot;')
    .replace(/</g, '&lt;').replace(/>/g, '&gt;');
}

function _fmtMoney2(v) {
  if (typeof v !== 'number' || !isFinite(v)) return '—';
  return v.toLocaleString('zh-CN', { minimumFractionDigits: 2, maximumFractionDigits: 2 });
}

/** 面板口径行：成本/持仓来自客户端读屏，价格来自实时行情，两条时间写清楚。 */
function _posMeta(j, prefix = '') {
  const grab = _tsLabel(j.grabbed_at);
  const live = _tsLabel(j.live_at);
  const n = j.live_count;
  const total = (j.positions || []).length;
  const age = _ageDays(j.grabbed_at);
  /* 成本/数量是抓取那一刻的账户事实，价格能实时叠，但成本不会自己变。
     缓存放到第二天还照旧展示，用户会以为成本也是今天的读数 —— 跨天必须点明。 */
  const old = age >= 1
    ? ` · <span class="em-pos-warn">成本/数量是 ${age} 天前的读数，可能已过期，建议重新抓取</span>`
    : '';
  return `${prefix}持仓/成本抓取于 ${grab}（${_escAttr(j.note || '客户端读屏 OCR')}）${old}`
    + ` · 现价${n ? `实时更新 ${n}/${total} 只 @ ${live}` : '未取到实时行情，用抓取时价格'}`;
}

/** 这份持仓是什么时候抓的（跨天带日期，今天只写 HH:MM:SS）；空串表示不知道。 */
function _grabTime() {
  if (!_posGrabAt) return '';
  return _tsLabel(_posGrabAt);
}

function _posSigned(v, digits = 2) {
  if (typeof v !== 'number' || !isFinite(v)) return '—';
  const s = Math.abs(v).toLocaleString('zh-CN',
    { minimumFractionDigits: digits, maximumFractionDigits: digits });
  return (v > 0 ? '+' : (v < 0 ? '-' : '')) + s;
}

/** 明细面板：输入一只持仓行，输出一整条 <tr class="em-pos-exp-row">。 */
function _posExpHTML(r) {
  const code = String(r.code || '').trim();
  const name = String(r.name || '').trim();
  const qty = typeof r.qty === 'number' ? r.qty : null;
  const avail = typeof r.avail === 'number' ? r.avail : null;
  const cost = typeof r.cost === 'number' ? r.cost : null;
  const price = typeof r.price === 'number' ? r.price : null;

  const costMv = (qty != null && cost != null) ? qty * cost : null;
  const nowMv = (qty != null && price != null) ? qty * price : null;
  const floatPnl = (costMv != null && nowMv != null) ? nowMv - costMv : null;
  const floatPct = (costMv && nowMv != null) ? (nowMv / costMv - 1) * 100 : null;
  const unitDiff = (cost != null && price != null) ? price - cost : null;
  const frozen = (qty != null && avail != null) ? qty - avail : null;

  // 占比：分母是「整张表」的市值，不是单行 —— 所以要用 _posRows
  const totNow = _posRows.reduce((a, x) => a
    + ((typeof x.qty === 'number' && typeof x.price === 'number') ? x.qty * x.price : 0), 0);
  const totCost = _posRows.reduce((a, x) => a
    + ((typeof x.qty === 'number' && typeof x.cost === 'number') ? x.qty * x.cost : 0), 0);
  const nowShare = (nowMv != null && totNow > 0) ? nowMv / totNow * 100 : null;
  const costShare = (costMv != null && totCost > 0) ? costMv / totCost * 100 : null;

  const cls = v => (typeof v === 'number' && v !== 0 ? (v > 0 ? 'up' : 'down') : '');
  const kv = (k, v, sub, c) => `<div class="em-pos-kv">
      <div class="k">${k}</div>
      <div class="v ${c || ''}">${v}</div>
      ${sub ? `<div class="k em-pos-kv-sub">${sub}</div>` : ''}
    </div>`;

  /* 2026-11-22 晚：价格改成实时行情覆盖后，这里比较的对象变成「客户端抓取时那个数」
     （r.ocr_pnl），差异主要来自价格波动，不再一律说成识别误差。 */
  const ocrPnl = typeof r.ocr_pnl === 'number' ? r.ocr_pnl
    : (typeof r.pnl === 'number' ? r.pnl : null);
  const gap = (ocrPnl != null && floatPnl != null) ? Math.abs(floatPnl - ocrPnl) : null;
  const gapBad = gap != null && gap > Math.max(1, Math.abs(ocrPnl) * 0.01);

  const notes = [];
  if (r.live && r.ocr_price != null && Number(r.ocr_price) !== Number(r.price)) {
    const t = _grabTime();
    notes.push(`现价 ${_fmtNum(r.price, 3)} 为实时行情${t ? `（${t} 抓取的客户端显示 ${_fmtNum(r.ocr_price, 3)}）` : ''}；`
      + '成本价仍是客户端读数，不随行情变。');
  }
  if (gapBad && !r.live) {
    notes.push(`<span class="em-pos-warn">客户端显示盈亏 ${_posSigned(ocrPnl)}，按数量×价差推算为 ${_posSigned(floatPnl)}（差 ${_fmtMoney2(gap)}），可能是读屏识别误差，以客户端为准。</span>`);
  }
  if (avail == null) notes.push('客户端没给「可用数量」，冻结数量算不出来。');
  /* 成本/数量不会自己更新：缓存放了几天还照旧画，盈亏的「分母」就是错的。 */
  const grabAge = _ageDays(_posGrabAt);
  if (grabAge >= 1) {
    notes.push(`<span class="em-pos-warn">成本价/持仓数量是 ${grabAge} 天前的读数，`
      + '期间若有成交，成本市值、浮动盈亏都会跟着偏，建议重新抓取一次。</span>');
  }

  return `<tr class="em-pos-exp-row"><td colspan="8">
    <div class="em-pos-exp-box">
      <div class="em-pos-exp-head">
        <b>${_escAttr(code)} ${_escAttr(name)}</b>
        <span class="em-pos-exp-tip">成本市值 / 最新市值 / 占比是按「持仓数量 × 成本价（实时价）」推算的</span>
        <span class="em-pos-exp-tip">${r.live
          ? `现价 ${_fmtNum(r.price, 3)} 来自实时行情；成本价 ${_fmtNum(cost, 3)} 是客户端 ${_grabTime() || '抓取时'} 的读数`
          : '实时行情未取到，当前用的是客户端抓取时的价格'}</span>
        <span class="em-pos-exp-actions">
          <button class="btn-sm em-pos-kline" data-code="${_escAttr(code)}" data-name="${_escAttr(name)}">看 K 线</button>
          <button class="btn-sm em-pos-exp-close">收起</button>
        </span>
      </div>
      <div class="em-pos-exp-grid">
        ${kv('成本市值（元）', _fmtMoney2(costMv), `成本价 ${_fmtNum(cost, 3)} × ${qty != null ? qty.toLocaleString() : '—'} 股`)}
        ${kv('最新市值（元）', _fmtMoney2(nowMv), `最新价 ${_fmtNum(price, 3)} × ${qty != null ? qty.toLocaleString() : '—'} 股`)}
        ${kv('浮动盈亏（元）', _fmtSigned(floatPnl), '最新市值 − 成本市值', cls(floatPnl))}
        ${kv('盈亏比例', floatPct == null ? '—' : `${floatPct > 0 ? '+' : ''}${floatPct.toFixed(2)}%`, '最新价 ÷ 成本价 − 1', cls(floatPct))}
        ${kv('每股价差（元）', _fmtSigned(unitDiff, 3), '最新价 − 成本价', cls(unitDiff))}
        ${kv('冻结数量（股）', frozen == null ? '—' : frozen.toLocaleString(), avail == null ? '客户端未给可用数量' : `持仓 − 可用（可用 ${avail.toLocaleString()}）`)}
        ${kv('占持仓市值', nowShare == null ? '—' : `${nowShare.toFixed(1)}%`, '本行最新市值 ÷ 全部持仓最新市值')}
        ${kv('占持仓成本', costShare == null ? '—' : `${costShare.toFixed(1)}%`, '本行成本市值 ÷ 全部持仓成本市值')}
      </div>
      ${notes.length ? `<div class="em-pos-exp-note">${notes.join(' ')}</div>` : ''}
      <div class="em-pos-ai" data-code="${_escAttr(code)}" data-name="${_escAttr(name)}">
        <div class="em-pos-ai-head">
          <b>AI 分析</b>
          <span class="em-pos-ai-sub">技术面 · 消息面 · 持仓面，只喂真实抓到的数据</span>
          <button class="btn-sm em-pos-ai-run">重新分析</button>
        </div>
        <div class="em-pos-ai-body"><div class="em-pos-ai-loading">准备中…</div></div>
      </div>
    </div>
  </td></tr>`;
}

/* ── 下钻里的 AI 分析（2026-11-22）─────────────────────────────────────────
   后端 core/pos_ai.py 会把「技术面（日K算出来的均线/RSI/MACD/量能/区间分位）、
   消息面（东财公告 + 新闻标题）、持仓面（读屏那 8 列）」整理成提示词再让模型写，
   所以这里只负责：展开时拉一次（有缓存秒回）、渲染分节、失败给重试。 */
const _posAiBusy = new Set();

/* 同时展开好几行会并发打模型。实测这条渠道 3 并发开始偶发 429/断连，
   所以 POST 一律排队（缓存命中不排队，秒回）。 */
let _posAiLock = Promise.resolve();
function _withPosAiLock(fn) {
  const run = _posAiLock.then(fn, fn);
  _posAiLock = run.then(() => {}, () => {});
  return run;
}

/** 把这只票的持仓字段整理成后端要的形状（占比按整张表算）。 */
function _posOf(code) {
  const r = _posRows.find(x => String(x.code || '').trim() === code);
  if (!r) return {};
  const totNow = _posRows.reduce((a, x) => a
    + ((typeof x.qty === 'number' && typeof x.price === 'number') ? x.qty * x.price : 0), 0);
  const mv = (typeof r.qty === 'number' && typeof r.price === 'number') ? r.qty * r.price : null;
  return {
    qty: r.qty, cost: r.cost, price: r.price, pnl: r.pnl, pct: r.pct,
    share: (mv != null && totNow > 0) ? +(mv / totNow * 100).toFixed(2) : null,
  };
}

/** 纯文本 → 分节 HTML。模型输出是「1) 2) 3)」编号 + 短横线，只把编号行加粗。
    提示词里要求不要 Markdown，但模型偶尔还是吐 `**加粗**`，这里统一剥掉再判断标题。 */
function _aiHTML(text) {
  return String(text || '').split(/\r?\n/).map(raw => {
    let ln = raw.trim();
    if (!ln) return '<div class="em-pos-ai-gap"></div>';
    const head = /^\*{0,2}\d\)/.test(ln) || /^\*{0,2}【/.test(ln);
    ln = ln.replace(/\*\*/g, '');
    return `<div class="em-pos-ai-line${head ? ' is-head' : ''}">${_escAttr(ln)}</div>`;
  }).join('');
}

function _aiBodyHTML(d, code) {
  const meta = [];
  if (d.asof) meta.push(`数据截至 ${d.asof}`);
  if (d.llm_provider) meta.push(`模型 ${d.llm_provider}`);
  if (d.cached) meta.push('缓存结果');
  if (d.warn) meta.push(d.warn);
  const nAnn = (d.ann || []).length;
  const nNews = (d.news || []).length;
  const src = `消息面 ${nAnn} 条公告 / ${nNews} 条新闻`;
  const techOk = d.tech && d.tech.ok;
  return `<div class="em-pos-ai-text">${_aiHTML(d.text)}</div>
    <div class="em-pos-ai-foot">
      ${meta.concat([src, techOk ? '技术指标由日K 现算' : '技术面未取到']).join(' · ')}
      <span class="em-pos-ai-disc">未取到的维度（财报/估值/主力资金等）模型不会展开；内容仅供参考，不构成投资建议。</span>
    </div>`;
}

async function _loadPosAI(code, force = false) {
  const box = document.querySelector(`.em-pos-ai[data-code="${CSS.escape(code)}"]`);
  if (!box) return;
  const body = box.querySelector('.em-pos-ai-body');
  const btn = box.querySelector('.em-pos-ai-run');
  if (!body || _posAiBusy.has(code)) return;
  _posAiBusy.add(code);
  if (btn) btn.disabled = true;
  if (!box.dataset.loaded) {
    body.innerHTML = `<div class="em-pos-ai-loading">正在抓技术面 / 公告 / 新闻并生成分析…`
      + `<span class="em-pos-ai-hint">首次约 10~30 秒，已有当日缓存会秒回</span></div>`;
  }
  try {
    let d = null;
    if (!force) {
      try {
        d = await apiGet(`/api/em/pos/ai?code=${encodeURIComponent(code)}`);
      } catch (_) { /* 没缓存是正常路径，落到 POST */ }
    }
    if (!d || !d.text) {
      d = await _withPosAiLock(() => apiPost('/api/em/pos/ai', {
        code, name: box.dataset.name || '', pos: _posOf(code), force: !!force,
      }));
    }
    body.innerHTML = _aiBodyHTML(d || {}, code);
    box.dataset.loaded = '1';
  } catch (e) {
    body.innerHTML = `<div class="em-pos-ai-err">AI 分析失败：${_escAttr(e.message || '未知错误')}`
      + `<button class="btn-sm em-pos-ai-run em-pos-ai-retry">重试</button></div>`;
  } finally {
    _posAiBusy.delete(code);
    if (btn) btn.disabled = false;
  }
}

async function _gotoKline(code, name) {
  if (!/^\d{6}$/.test(String(code || ''))) {
    showToast(`「${code || name || '—'}」不是 6 位 A 股代码，看不了 K 线`, 'error');
    return;
  }
  // 动态 import：em.js 是东财页自己的模块，为一个跳转把 nav 静态拖进来不划算
  const { showDetailView } = await import('./nav.js');
  showDetailView(code, name);
}

/** 展开/收起后同步表格容器高度：有话展开时放开 max-height，
    否则 AI 分析那一千多字会被 560px 的内层滚动区截断，得在小框里翻。 */
function _syncPosWrap() {
  const wrap = document.querySelector('#view-empos .table-wrap');
  if (!wrap) return;
  wrap.classList.toggle('is-expanded', !!document.querySelector('#em-pos-tbody tr.em-pos-exp-row'));
}

function _togglePosExpand(code) {
  const tbody = document.getElementById('em-pos-tbody');
  if (!tbody || !code) return;
  const row = tbody.querySelector(`tr.em-pos-row[data-code="${CSS.escape(code)}"]`);
  if (!row) return;
  const next = row.nextElementSibling;
  if (next && next.classList.contains('em-pos-exp-row')) {   // 已展开 → 收起
    next.remove();
    row.classList.remove('is-open');
    _posExpanded.delete(code);
    _syncPosWrap();
    return;
  }
  const r = _posRows.find(x => String(x.code || '').trim() === code);
  if (!r) return;
  row.insertAdjacentHTML('afterend', _posExpHTML(r));
  row.classList.add('is-open');
  _posExpanded.add(code);
  _syncPosWrap();
  _loadPosAI(code);      // 展开即生成：有当日缓存秒回，没有就跑一次
}

/** 重抓 / 切 tab 回来：按代码把之前展开的明细补回去（清仓的代码顺手丢掉）。 */
function _restorePosExpand() {
  if (!_posExpanded.size) return;
  [..._posExpanded].forEach(code => {
    if (!_posRows.some(x => String(x.code || '').trim() === code)) {
      _posExpanded.delete(code);
      return;
    }
    _togglePosExpand(code);
  });
}

function _bindPosRows() {
  const tbody = document.getElementById('em-pos-tbody');
  if (!tbody || tbody.dataset.bound === '1') return;
  tbody.dataset.bound = '1';
  tbody.addEventListener('click', e => {
    // ① 名称：去看 K 线（挡掉冒泡，不然行点击也会跟着展开）
    const nm = e.target.closest('.em-pos-name');
    if (nm) {
      e.stopPropagation();
      _gotoKline(nm.dataset.code, nm.dataset.name);
      return;
    }
    // ② 明细里的「看 K 线」
    const kl = e.target.closest('.em-pos-kline');
    if (kl) {
      e.stopPropagation();
      _gotoKline(kl.dataset.code, kl.dataset.name);
      return;
    }
    // ③ 明细里的「收起」
    const close = e.target.closest('.em-pos-exp-close');
    if (close) {
      e.stopPropagation();
      const exp = close.closest('tr.em-pos-exp-row');
      const prev = exp && exp.previousElementSibling;
      if (prev && prev.classList.contains('em-pos-row')) _togglePosExpand(prev.dataset.code);
      return;
    }
    // ③b AI 区块的「重新分析 / 重试」
    const rerun = e.target.closest('.em-pos-ai-run');
    if (rerun) {
      e.stopPropagation();
      const box = rerun.closest('.em-pos-ai');
      if (box) {
        box.dataset.loaded = '';
        _loadPosAI(box.dataset.code, true);
      }
      return;
    }
    // ④ 点行的其它位置 → 下钻 / 收起
    const tr = e.target.closest('tr.em-pos-row');
    if (tr) _togglePosExpand(tr.dataset.code || '');
  });
}

// ───────────────── 东财收益（直连 jywgmix.18.cn 收益分析接口，不抓屏） ─────────────────

let _profitBound = false;

export function initEmProfitView() {
  const refreshBtn = document.getElementById('em-profit-refresh');
  if (!refreshBtn) return;
  if (!_profitBound) {
    _profitBound = true;
    document.getElementById('em-profit-prev').addEventListener('click', () => shiftEmMonth(-1));
    document.getElementById('em-profit-next').addEventListener('click', () => shiftEmMonth(1));
    document.getElementById('em-profit-refresh').addEventListener('click', refreshAllEm);
  }
  if (_emYear == null) {
    const now = new Date();
    _emYear = now.getFullYear();
    _emMonth = now.getMonth() + 1;
  }
  _initTrendView();
  // 收益页允许自动拉起：这一页进来就是在等数据，登录态失效时别让人干等
  renderEmCookieAlert(false, { auto: true });
  loadEmProfitApi(false);
}

// ── 接口版：收益日历 + 当月总收益 + 每日贡献（替代读屏 OCR） ──
let _emYear = null;       // 当前查看的年
let _emMonth = null;      // 当前查看的月
let _emSnap = null;       // 最近一次 /api/em/profit/api 的返回
let _emSelDate = null;    // 收益贡献选中的日期 YYYY-MM-DD

const _pad2 = n => String(n).padStart(2, '0');
const _fmtMoney = v => (typeof v === 'number'
  ? v.toLocaleString('zh-CN', { minimumFractionDigits: 2, maximumFractionDigits: 2 })
  : '—');
const _fmtSigned = v => (typeof v === 'number' ? (v > 0 ? '+' : (v < 0 ? '-' : '')) + _fmtMoney(Math.abs(v)) : '—');
const _trend = v => (typeof v === 'number' && v !== 0 ? (v > 0 ? 'up' : 'down') : '');
const _pctStr = v => (typeof v === 'number' ? `${v > 0 ? '+' : ''}${(v * 100).toFixed(2)}%` : '—');

function shiftEmMonth(delta) {
  let y = _emYear, m = _emMonth + delta;
  if (m < 1) { m = 12; y -= 1; }
  if (m > 12) { m = 1; y += 1; }
  _emYear = y; _emMonth = m;
  _emSelDate = null;
  loadEmProfitApi(false);
}

async function loadEmProfitApi(force) {
  const meta = document.getElementById('em-profit-meta');
  const key = `${_emYear}-${_pad2(_emMonth)}`;
  if (meta) meta.textContent = '读取中…';
  try {
    const snap = await apiGet(`/api/em/profit/api?month=${key}`);
    _emSnap = snap;
    renderEmProfitApi(snap);
    if (meta) {
      const isCur = key === `${new Date().getFullYear()}-${_pad2(new Date().getMonth() + 1)}`;
      const st = snap.stale ? ' · 快照已过期（显示的是历史本地数据）' : '';
      if (!isCur) {
        meta.textContent = `历史月份 ${key} · 历史数据不会再变，直接读接口（1 分钟内存缓存）`;
      } else if (snap.date) {
        meta.textContent = `本地缓存 ${snap.date}${st} · 每天只拉一次东财，点「刷新」立即同步`;
      } else {
        meta.textContent = '正在建立今日快照…（首次约 2-3 秒）';
      }
    }
  } catch (e) {
    // 接口不可用 → 提示 + 保留 OCR 兜底入口
    if (meta) meta.textContent = '收益接口不可用：' + e.message + '（点「唤醒登录」或右上「抓取(OCR)」兜底）';
    renderEmApiUnavailable(e.message);
  }
}

function renderEmApiUnavailable(msg) {
  // 「您的登录已超时」= .18.cn 的**服务端**会话过期（cookie 还在、甚至没过期），
  // 客户端停在行情页不会续期，只有真打开一次「收益分析」页才会续上。
  const lapsed = /登录|超时|timeout|401|403/i.test(msg || '');
  // 既然人已经在等这份收益数据，就别让他再点一次按钮 —— 自动拉起（后端有节流）
  if (lapsed) { _autoWakeAllowed = true; autoWakeEmSession('profit'); }
  const sum = document.getElementById('em-profit-summary');
  if (sum) {
    sum.innerHTML = `<div class="summary-card" style="grid-column:1/-1;">
      <div class="summary-label">收益接口不可用</div>
      <div class="summary-value" style="font-size:14px;">${msg || '未知原因'}</div>
      <div class="summary-sub">${lapsed
        ? '东财 .18.cn 的会话是服务端过期。正在自动拉起客户端打开「收益分析」页续会话（约 20~60s，期间别动鼠标键盘）；也可以手动点下面的按钮，或在客户端点开「账户分析 → 收益分析」再回来刷新。后台每天 18:00 也会自动校验一次。'
        : '前提：东财客户端已登录 + 本进程与客户端同一 Windows 用户（读它 CEF 里的登录 cookie）'}</div>
      ${lapsed ? '<div style="margin-top:10px;"><button class="btn-sm em-cookie-wake">唤醒登录（打开收益分析页）</button></div>' : ''}
    </div>`;
  }
  const pick = document.getElementById('em-profit-daypick');
  if (pick) pick.innerHTML = '';
  document.querySelector('#em-contrib-table tbody').innerHTML =
    '<tr><td colspan="4" style="text-align:center;color:var(--text3);">—</td></tr>';
}

function renderEmProfitApi(snap) {
  const m = snap.month || {};
  const t = snap.total || {};
  const monthEl = document.getElementById('em-profit-month');
  if (monthEl) monthEl.textContent = `${m.year || _emYear}年${m.month || _emMonth}月`;
  // 不允许翻到未来月份（接口只会返回空）
  const nextBtn = document.getElementById('em-profit-next');
  if (nextBtn) {
    const now = new Date();
    const atLatest = _emYear > now.getFullYear()
      || (_emYear === now.getFullYear() && _emMonth >= now.getMonth() + 1);
    nextBtn.disabled = atLatest;
    nextBtn.style.opacity = atLatest ? '.4' : '';
    nextBtn.style.cursor = atLatest ? 'not-allowed' : '';
  }

  const days = m.days || [];
  const win = days.filter(d => (d.profit || 0) > 0).length;
  const loss = days.filter(d => (d.profit || 0) < 0).length;
  const sum = document.getElementById('em-profit-summary');
  if (sum) {
    sum.style.display = '';
    sum.innerHTML = `
      <div class="summary-card">
        <div class="summary-label">${m.year || _emYear}年${m.month || _emMonth}月总收益（元）</div>
        <div class="summary-value ${_trend(m.profit_total)}">${_fmtSigned(m.profit_total)}</div>
        <div class="summary-sub">${days.length} 个交易日 · ${win} 涨 ${loss} 跌</div>
      </div>
      <div class="summary-card">
        <div class="summary-label">当日收益</div>
        <div class="summary-value ${_trend(snap.today_profit)}">${_fmtSigned(snap.today_profit)}</div>
        <div class="summary-sub">今日实时（收盘前会变）</div>
      </div>
      <div class="summary-card">
        <div class="summary-label">累计收益（元）</div>
        <div class="summary-value ${_trend(t.profit_total)}">${_fmtSigned(t.profit_total)}</div>
        <div class="summary-sub">${t.start_date ? '自 ' + t.start_date : ''}起算</div>
      </div>
      <div class="summary-card">
        <div class="summary-label">累计收益率</div>
        <div class="summary-value ${_trend(t.profit_rate_total)}">${_pctStr(t.profit_rate_total)}</div>
        <div class="summary-sub">${t.biz_date ? '截至 ' + t.biz_date : '券商累计口径'}</div>
      </div>`;
  }
  // 默认选中：本月选今天（若有），否则选最后一个有数据的日子
  const today = new Date();
  const todayStr = `${today.getFullYear()}-${_pad2(today.getMonth() + 1)}-${_pad2(today.getDate())}`;
  if (!_emSelDate || !days.some(d => d.date === _emSelDate)) {
    const hit = days.find(d => d.date === todayStr);
    _emSelDate = hit ? hit.date : (days.length ? days[days.length - 1].date : null);
  }
  renderEmDayPick(m);
  if (_emSelDate) loadEmContrib(_emSelDate);
}

// 2026-11-29：原来这里是一整份「当月收益日历」，跟上方趋势区的「日历」视图完全重复，
// 已删。只留一排日期胶囊，作用是给下面的「收益贡献」选哪天 —— 日历本体看上面那份。
function renderEmDayPick(m) {
  const box = document.getElementById('em-profit-daypick');
  if (!box) return;
  const days = (m.days || []).filter(d => d && d.date);
  if (!days.length) {
    box.innerHTML = '<span class="em-daypick-empty">本月没有记录</span>';
    return;
  }
  box.innerHTML = days.map(d => {
    const p = d.profit;
    const cls = (typeof p === 'number' && p !== 0) ? (p > 0 ? 'win' : 'loss') : '';
    const tip = `${d.date} 收益 ${_fmtMoney(p)}`;
    return `<button class="em-daypick-btn${cls ? ' ' + cls : ''}${d.date === _emSelDate ? ' sel' : ''}"`
      + ` data-date="${d.date}" title="${tip}">${Number(String(d.date).slice(8))}</button>`;
  }).join('');
  box.querySelectorAll('.em-daypick-btn').forEach(btn => btn.addEventListener('click', () => {
    _emSelDate = btn.dataset.date;
    box.querySelectorAll('.em-daypick-btn').forEach(x => x.classList.toggle('sel', x === btn));
    loadEmContrib(_emSelDate);
  }));
}

async function loadEmContrib(date) {
  const dateEl = document.getElementById('em-contrib-date');
  const tbody = document.querySelector('#em-contrib-table tbody');
  const metaEl = document.getElementById('em-contrib-meta');
  if (!tbody) return;
  if (dateEl) dateEl.textContent = date;
  tbody.innerHTML = '<tr><td colspan="5" class="hint">读取中…</td></tr>';
  try {
    const r = await apiGet(`/api/em/profit/api/contrib?date=${date}`);
    const items = r.items || [];
    if (metaEl) {
      metaEl.textContent = items.length
        ? `共 ${r.total_num != null ? r.total_num : items.length} 只 · 现金收益 ${_fmtMoney(r.cash_profit)}`
        : (r.msg || '该日无明细');
    }
    if (!items.length) {
      tbody.innerHTML = `<tr><td colspan="5" style="text-align:center;color:var(--text3);">${r.msg || '该日无明细'}</td></tr>`;
      return;
    }
    const sorted = items.slice().sort((a, b) => Math.abs(b.profit || 0) - Math.abs(a.profit || 0));
    tbody.innerHTML = sorted.map(x => `<tr>
      <td>${x.name || '—'}</td>
      <td>${x.code || '—'}</td>
      <td class="hint">${x.industry || '—'}</td>
      <td class="num ${_trend(x.profit_rate)}">${_pctStr(x.profit_rate)}</td>
      <td class="num ${_trend(x.profit)}">${_fmtSigned(x.profit)}</td>
    </tr>`).join('');
  } catch (e) {
    if (metaEl) metaEl.textContent = '读取失败';
    tbody.innerHTML = `<tr><td colspan="5" style="text-align:center;color:var(--text3);">${e.message}</td></tr>`;
  }
}

// ═══════════════════════════════════════════════════════════
// 东财收益 · 趋势曲线 / 月度年度 / 交易画像（2026-10-26）
// 数据来源：core/em_web.py 的 trend() / yearly_summary() / trading_stats()
//   GET /api/em/profit/api/trend?unit=&mode=&index=
//   GET /api/em/profit/api/yearly
//   GET /api/em/profit/api/stats?unit=
// ═══════════════════════════════════════════════════════════

const EM_UNITS = [['W', '本周'], ['M', '本月'], ['Y', '今年'], ['P1Y', '近一年'], ['ALL', '至今']];
// 2026-11-24 收益 tab 改版：粒度（日/周/月/年）+ 视图（曲线/柱状/日历）。
// 2026-11-25：原「曲线」与「面积」合并成一个「曲线」（面积式填充），另加「日历」视图（红绿方块那种）。
const EM_GRAINS = [['D', '日'], ['W', '周'], ['M', '月'], ['Y', '年']];
const EM_VIEWS = [['area', '曲线'], ['bar', '柱状'], ['cal', '日历']];
const EM_MODES = [['asset', '资产'], ['profit', '盈亏'], ['profitrate', '收益率']];
const EM_BENCHES = [
  ['000001.SH', '上证指数'], ['399001.SZ', '深证指数'], ['399006.SZ', '创业板指'],
  ['000300.SH', '沪深300'], ['HKI|HSI', '恒生指数'], ['000016.SH', '上证50'],
  ['000905.SH', '中证500'], ['000852.SH', '中证1000'], ['000985.SH', '中证全指'],
];

let _emUnit = 'ALL';                  // 区间：只给「交易画像」用（趋势图改成粒度了）
let _emGrain = 'M';                   // 趋势粒度：D/W/M/Y
let _emView = 'area';                 // 趋势视图：area（曲线，面积式填充）/ bar / cal（日历）
let _emMode = 'profit';
let _emBench = '000300.SH';
let _emStatsUnit = 'ALL';
let _emTrendChart = null;
let _emTrendLast = null;      // 最近一次趋势结果：切视图时不用重新请求
let _emCalPage = null;        // 日历当前页：日粒度=YYYY-MM，周/月粒度=YYYY，年='ALL'
let _emTrendBound = false;

const _cssVar = (name, fb) => {
  const v = getComputedStyle(document.documentElement).getPropertyValue(name).trim();
  return v || fb;
};

function _segRender(el, items, active, onPick) {
  if (!el) return;
  el.innerHTML = items
    .map(([v, label]) => `<button class="qmt-period-btn${v === active ? ' active' : ''}" data-v="${v}">${label}</button>`)
    .join('');
  // 点完自己点亮：以前是各调用方在回调里再 _segRender 一次，漏一处就出现「点了没高亮」
  const paint = (v) => el.querySelectorAll('button')
    .forEach(b => b.classList.toggle('active', b.dataset.v === v));
  el.querySelectorAll('button').forEach(b => {
    b.addEventListener('click', () => {
      if (b.dataset.v === active) return;
      active = b.dataset.v;
      paint(active);
      onPick(active);
    });
  });
}

function _chartTheme() {
  return {
    up: _cssVar('--up', '#e23b52'),
    down: _cssVar('--down', '#12a36a'),
    accent: _cssVar('--accent', '#2563eb'),
    text2: _cssVar('--text2', '#475569'),
    text3: _cssVar('--text3', '#7890aa'),
    border: _cssVar('--border', '#d8e5f5'),
    surface: _cssVar('--surface', '#fff'),
  };
}

function _initTrendView() {
  if (!_emTrendBound) {
    _emTrendBound = true;
    const sel = document.getElementById('em-trend-bench');
    if (sel) {
      sel.innerHTML = EM_BENCHES.map(([v, n]) => `<option value="${v}">${n}</option>`).join('');
      sel.value = _emBench;
      sel.addEventListener('change', () => { _emBench = sel.value; loadEmTrend(); });
    }
    window.addEventListener('resize', () => {
      if (_emTrendChart) _emTrendChart.resize();
    });
  }
  _segRender(document.getElementById('em-trend-grains'), EM_GRAINS, _emGrain, v => {
    _emGrain = v;
    _emCalPage = null;          // 页 key 格式随粒度变（YYYY-MM / YYYY / ALL）
    loadEmTrend();
  });
  _segRender(document.getElementById('em-trend-view'), EM_VIEWS, _emView, v => {
    _emView = v;
    _syncTrendBar();
    // 图 -> 图：只换画法不重拉；图 -> 日历：用当前粒度的数据，没取过就现取
    if (v === 'cal') {
      if (_emTrendLast && _emTrendLast.grain === _emGrain) renderEmCal(_emTrendLast);
      else loadEmTrend();
    } else if (_emTrendLast) renderEmTrend(_emTrendLast);
  });
  _segRender(document.getElementById('em-trend-modes'), EM_MODES, _emMode, v => {
    _emMode = v;
    _syncTrendBar();
    loadEmTrend();
  });
  // _segRender 现在自己点亮，回调里只需改状态 + 取数（别再递归 _segRender，会重复绑监听）
  _segRender(document.getElementById('em-stats-units'), EM_UNITS, _emStatsUnit, v => {
    _emStatsUnit = v;
    loadEmStats();
  });
  const benchSel = document.getElementById('em-trend-bench');
  if (benchSel) benchSel.style.display = _emMode === 'profitrate' ? '' : 'none';

  _syncTrendBar();
  loadEmTrend();
  loadEmStats();
}

// 日历也吃粒度和口径（一格 = 1 天/周/月/年），所以工具栏三组在任何视图下都照常可用。
// 只有「收益率」才有基准下拉，日历里不画基准 → 那边藏掉。
function _syncTrendBar() {
  const cal = _emView === 'cal';
  const g = document.getElementById('em-trend-grains');
  const m = document.getElementById('em-trend-modes');
  const sel = document.getElementById('em-trend-bench');
  [g, m].forEach(el => {
    if (!el) return;
    el.classList.remove('is-off');
    el.querySelectorAll('button').forEach(b => { b.disabled = false; });
  });
  if (g) g.title = '粒度：日=近一年逐日，周=近一年按周汇总，月=全部月份，年=全部年份';
  if (m) m.title = '口径：资产 / 盈亏 / 收益率';
  if (sel) sel.style.display = (!cal && _emMode === 'profitrate') ? '' : 'none';
}

// 刷新：让后端重建今天的快照（历史月仍沿用旧值），再把三个区块重读一遍
async function refreshAllEm() {
  const btn = document.getElementById('em-profit-refresh');
  const meta = document.getElementById('em-profit-meta');
  if (btn) { btn.disabled = true; btn.textContent = '同步中…'; }
  if (meta) meta.textContent = '正在从东财拉取最新数据并重建今日快照…';
  try {
    // refresh=1 会顺便把趋势缓存（_trend.json）一并重建
    await apiGet('/api/em/profit/api?refresh=1');
  } catch (e) {
    if (meta) meta.textContent = '刷新失败：' + e.message;
  } finally {
    if (btn) { btn.disabled = false; btn.textContent = '刷新'; }
  }
  _emCalPage = null;            // 刷新后页码可能已不存在，让日历自己回到最新
  loadEmTrend();
  loadEmStats();
  loadEmProfitApi(false);
}

// ── ⓪ 日历视图：按当前粒度的格子看红绿（日=月历，周/月=年历，年=全部） ──────
// 日历也吃粒度和口径：一格 = 1 个日/周/月/年，格里的值 = 盈亏 / 期末资产 / 本期收益率
const _CAL_UNIT = { D: '天', W: '周', M: '月', Y: '年' };
const _CAL_COLS = { D: 7, W: 7, M: 6, Y: 4 };

// 分页：日按月分，周/月按年分，年不分页
const _calGroupKey = (ds, grain) => {
  const s = String(ds);
  if (grain === 'D') return s.slice(0, 7);
  if (grain === 'W' || grain === 'M') return s.slice(0, 4);
  return 'ALL';
};
const _calPageLabel = (key, grain) => {
  if (key === 'ALL') return '全部年份';
  if (grain === 'D') { const [y, m] = key.split('-'); return `${y} 年 ${Number(m)} 月`; }
  return `${key} 年`;
};
const _ymd = dt => `${dt.getFullYear()}-${_pad2(dt.getMonth() + 1)}-${_pad2(dt.getDate())}`;
const _wan = v => (Math.abs(v) >= 10000 ? (v / 10000).toFixed(2) + '万' : v.toFixed(0));
// 中文量词：18 天 / 47 周 / 11 个月 / 2 年（写「11 月」会被当成 11 月份）
const _calCount = (n, unit) => (unit === '月' ? `${n} 个月` : `${n} ${unit}`);

function renderEmCal(d) {
  const box = document.getElementById('em-trend-chart');
  const kpi = document.getElementById('em-trend-kpi');
  const foot = document.getElementById('em-trend-foot');
  if (!box) return;
  const src = (d && d.points) ? d : _emTrendLast;
  const grain = (src && src.grain) || _emGrain;
  const mode = (src && src.mode) || _emMode;
  const pts = ((src && src.points) || []).filter(p => p && p.d);
  if (_emTrendChart) { _emTrendChart.dispose(); _emTrendChart = null; }
  box.classList.add('is-cal');
  if (!pts.length) {
    if (kpi) kpi.innerHTML = '<div class="em-kpi"><div class="k">暂无数据</div><div class="v">—</div></div>';
    box.innerHTML = '<div class="em-chart-empty">该区间没有数据</div>';
    return;
  }

  // ── 分页 ──
  const pages = [];
  const map = new Map();
  for (const p of pts) {
    const k = _calGroupKey(p.d, grain);
    if (!map.has(k)) { map.set(k, []); pages.push(k); }
    map.get(k).push(p);
  }
  if (!_emCalPage || !map.has(_emCalPage)) _emCalPage = pages[pages.length - 1];
  const pi = pages.indexOf(_emCalPage);
  const items = map.get(_emCalPage);
  const pageLabel = _calPageLabel(_emCalPage, grain);
  const unit = _CAL_UNIT[grain] || '期';

  // ── 每格的取值 / 文案 ──
  const valOf = p => (mode === 'asset' ? p.asset : (mode === 'profitrate' ? p.period_rate : p.profit));
  const txtOf = v => {
    if (typeof v !== 'number') return '—';
    if (mode === 'asset') return _wan(v);
    if (mode === 'profitrate') return `${v > 0 ? '+' : ''}${(v * 100).toFixed(2)}%`;
    return _fmtSigned(v);
  };
  const tipOf = p => {
    const bits = [p.span ? `${p.d}（${p.span}）` : String(p.d)];
    if (mode === 'asset') bits.push(`资产 ${_fmtMoney(p.asset)}`, `市值 ${_fmtMoney(p.mktval)}`);
    else if (mode === 'profitrate') bits.push(`本期 ${_pctStr(p.period_rate)}`, `累计 ${_pctStr(p.rate)}`);
    else bits.push(`盈亏 ${_fmtSigned(p.profit)}`, `累计 ${_fmtSigned(p.cum_profit)}`);
    return bits.join('　');
  };
  const cellFor = (p, label, prevV) => {
    const v = valOf(p);
    let cls = 'em-cal-cell';
    if (typeof v === 'number') {
      if (mode === 'asset') {           // 资产看「比上一格涨没涨」，不看绝对值正负
        if (typeof prevV === 'number' && v !== prevV) cls += v > prevV ? ' win' : ' loss';
      } else {
        cls += v > 0 ? ' win' : (v < 0 ? ' loss' : '');
      }
    }
    if (grain === 'D' && String(p.d).slice(0, 10) === _ymd(new Date())) cls += ' today';
    return `<div class="${cls}" title="${tipOf(p)}"><div class="d">${label}</div>`
      + `<div class="p">${txtOf(v)}</div></div>`;
  };

  // ── 格子 ──
  const todayK = _ymd(new Date());
  let cells = '';
  if (grain === 'D') {
    const [yy, mm] = _emCalPage.split('-').map(Number);
    const daysIn = new Date(yy, mm, 0).getDate();
    const lead = (new Date(yy, mm - 1, 1).getDay() + 6) % 7;   // 周一为第一列
    const byDate = new Map(items.map(p => [String(p.d).slice(0, 10), p]));
    for (let i = 0; i < lead; i++) cells += '<div class="em-cal-cell empty"></div>';
    for (let dd = 1; dd <= daysIn; dd++) {
      const key = `${_emCalPage}-${_pad2(dd)}`;
      const p = byDate.get(key);
      if (!p) {
        const face = new Date(yy, mm - 1, dd);
        const wk = face.getDay() === 0 || face.getDay() === 6;
        // 🔴 过去的交易日没数据 = 那天没拉到（登录态失效），**不是休市**。
        // 是节假日还是漏抓，前端分不清，所以只写「—」，不下结论。
        const gap = !wk && key <= todayK;
        const cls = wk ? ' plain weekend' : (gap ? ' plain gap' : ' plain future');
        cells += `<div class="em-cal-cell${cls}" title="${key}${gap ? ' 当天没有记录（未拉取到，后台会自动补）' : ''}">`
          + `<div class="d">${dd}</div><div class="p">${gap ? '—' : ''}</div></div>`;
        continue;
      }
      cells += cellFor(p, dd, null);
    }
  } else {
    items.forEach((p, i) => {
      const s = String(p.d);
      const label = grain === 'W'
        ? ((p.span || '').split('~')[0] || s.slice(5))                // 周：显示当周起始日 11-24（原 W48）
        : (grain === 'M' ? `${Number(s.slice(5, 7))} 月` : s);        // 2026-11 -> 11 月
      cells += cellFor(p, label, i ? valOf(items[i - 1]) : null);
    });
  }

  // ── 头（翻页） ──
  const navHtml = pages.length > 1
    ? `<button class="em-cal-nav" data-nav="-1" title="上一${grain === 'D' ? '月' : '年'}"${pi <= 0 ? ' disabled' : ''}>‹</button>`
      + `<span class="em-cal-month">${pageLabel}</span>`
      + `<button class="em-cal-nav" data-nav="1" title="下一${grain === 'D' ? '月' : '年'}"${pi >= pages.length - 1 ? ' disabled' : ''}>›</button>`
    : `<span class="em-cal-month">${pageLabel}</span>`;
  const cols = _CAL_COLS[grain] || 7;
  box.innerHTML = `<div class="em-cal-bar">${navHtml}</div>`
    + (grain === 'D'
      ? '<div class="em-cal-head">' + ['一', '二', '三', '四', '五', '六', '日'].map(w => `<span>${w}</span>`).join('') + '</div>'
      : '')
    + `<div class="em-cal" style="grid-template-columns:repeat(${cols},minmax(0,1fr))">${cells}</div>`;

  box.querySelectorAll('.em-cal-nav').forEach(b => b.addEventListener('click', () => {
    const i = pages.indexOf(_emCalPage) + Number(b.dataset.nav);
    if (i < 0 || i >= pages.length) return;
    _emCalPage = pages[i];
    renderEmCal(src);
  }));

  // ── KPI（跟着翻页 + 口径走） ──
  const nums = items.map(valOf).filter(v => typeof v === 'number');
  let cards;
  if (mode === 'asset') {
    const first = items.find(p => typeof p.asset === 'number');
    const last = [...items].reverse().find(p => typeof p.asset === 'number');
    const delta = (first && last) ? last.asset - first.asset : null;
    cards = [
      ['期末总资产', _fmtMoney(last && last.asset), last ? `${last.d} 收盘` : '', ''],
      [`${pageLabel}变化`, _fmtSigned(delta), '首尾差额（含划入划出）', _trend(delta)],
      ['区间最高', _fmtMoney(nums.length ? Math.max(...nums) : null), '', ''],
      ['区间最低', _fmtMoney(nums.length ? Math.min(...nums) : null), '', ''],
    ];
  } else if (mode === 'profitrate') {
    let chain = 1;
    items.forEach(p => { if (typeof p.period_rate === 'number') chain *= 1 + p.period_rate; });
    chain -= 1;
    const last = items[items.length - 1] || {};
    cards = [
      [`${pageLabel}收益率`, _pctStr(chain), `${_calCount(items.length, unit)}连乘`, _trend(chain)],
      ['最好一期', _pctStr(nums.length ? Math.max(...nums) : null), '', _trend(nums.length ? Math.max(...nums) : null)],
      ['最差一期', _pctStr(nums.length ? Math.min(...nums) : null), '', _trend(nums.length ? Math.min(...nums) : null)],
      ['累计收益率', _pctStr(last.rate), '自起算日', ''],
    ];
  } else {
    const sum = nums.reduce((a, b) => a + b, 0);
    const win = nums.filter(v => v > 0).length;
    cards = [
      [`${pageLabel}盈亏合计`, _fmtSigned(sum), _calCount(nums.length, unit), _trend(sum)],
      [`盈利${unit}数`, `${win} / ${nums.length}`, '', ''],
      [`最好一${unit}`, _fmtSigned(nums.length ? Math.max(...nums) : null), '', _trend(nums.length ? Math.max(...nums) : null)],
      [`最差一${unit}`, _fmtSigned(nums.length ? Math.min(...nums) : null), '', _trend(nums.length ? Math.min(...nums) : null)],
    ];
  }
  if (kpi) {
    kpi.innerHTML = cards.map(([k, v, s, cls]) => `<div class="em-kpi"><div class="k">${k}</div>
        <div class="v ${cls || ''}">${v == null ? '—' : v}</div>
        <div class="s">${s || '&nbsp;'}</div></div>`).join('');
  }
  if (foot) {
    const modeTxt = mode === 'asset' ? '期末资产' : (mode === 'profitrate' ? '本期收益率' : '盈亏');
    foot.innerHTML = `日历视图 · 一格 1 ${unit}（红涨绿跌）· ${pageLabel} · ${_calCount(items.length, unit)} · 值=${modeTxt}`
      + (pages.length > 1 ? ` · 点 ‹ › 换${grain === 'D' ? '月' : '年'}` : '')
      + _missHtml((src && src.missing) || []);
  }
}

// ── ① 趋势曲线 ────────────────────────────
async function loadEmTrend() {
  const box = document.getElementById('em-trend-chart');
  const foot = document.getElementById('em-trend-foot');
  if (!box) return;
  if (!_emTrendChart || _emTrendChart.isDisposed?.()) {
    box.innerHTML = '<div class="em-chart-empty">读取中…</div>';
  }
  try {
    const q = `grain=${_emGrain}&mode=${_emMode}`
      + (_emMode === 'profitrate' ? `&index=${encodeURIComponent(_emBench)}` : '');
    const d = (await apiGet(`/api/em/profit/api/series?${q}`)) || {};
    _emTrendLast = d;
    renderEmTrend(d);
    if (foot && _emView !== 'cal') foot.innerHTML = _trendFootTxt(d) + _missHtml(d.missing);
  } catch (e) {
    if (box) box.innerHTML = `<div class="em-chart-empty">趋势接口不可用：${e.message}</div>`;
    if (foot) foot.textContent = '接口不可用（客户端未登录 / cookie 失效）';
  }
}

function _trendFootTxt(d) {
  const bench = d.index_name ? ` · 基准 ${d.index_name}` : '';
  const tag = d.cached ? '本地缓存' : '实时';
  return `${d.note || ''}${bench} · ${tag}`;
}

// 缺的交易日（登录态失效那几天没拉到）要写在脚注上，别让人以为那是休市
function _missHtml(miss) {
  if (!miss || !miss.length) return '';
  const show = miss.slice(-5).map(m => String(m).slice(5)).join('、');
  return ` · <span class="em-pos-warn">缺 ${miss.length} 个交易日：${show}${miss.length > 5 ? ' 等' : ''}</span>`
    + '<span class="em-miss-hint">（会话失效期间没录到，恢复后自动补）</span>';
}

function renderEmTrend(d) {
  const kpi = document.getElementById('em-trend-kpi');
  const box = document.getElementById('em-trend-chart');
  if (_emView === 'cal') { renderEmCal(d); return; }   // 日历视图不走 echarts
  if (box) box.classList.remove('is-cal');
  // 从日历切回图表时脚注还挂着「日历视图…」→ 这里统一重写
  const foot = document.getElementById('em-trend-foot');
  if (foot) foot.innerHTML = _trendFootTxt(d) + _missHtml(d.missing);
  const pts = (d.points || []).filter(p => p.d != null);
  if (!pts.length) {
    if (kpi) kpi.innerHTML = '<div class="em-kpi"><div class="k">暂无数据</div><div class="v">—</div></div>';
    if (box) box.innerHTML = '<div class="em-chart-empty">该区间没有数据</div>';
    return;
  }
  const mode = d.mode;
  const C = _chartTheme();

  // ── KPI ──
  if (kpi) {
    let cards = [];
    if (mode === 'asset') {
      const first = pts.find(p => typeof p.asset === 'number');
      const last = [...pts].reverse().find(p => typeof p.asset === 'number');
      const vals = pts.map(p => p.asset).filter(v => typeof v === 'number');
      const delta = (first && last) ? last.asset - first.asset : null;
      cards = [
        ['期末总资产', _fmtMoney(last && last.asset), last ? last.d + ' 收盘' : '', ''],
        ['区间资产变化', _fmtSigned(delta), '首尾差额（含划入划出）', _trend(delta)],
        ['区间最高', _fmtMoney(vals.length ? Math.max(...vals) : null), '', ''],
        ['区间最低', _fmtMoney(vals.length ? Math.min(...vals) : null), '', ''],
      ];
    } else if (mode === 'profit') {
      const vals = pts.map(p => p.profit).filter(v => typeof v === 'number');
      const sum = vals.reduce((a, b) => a + b, 0);
      const win = vals.filter(v => v > 0).length;
      cards = [
        ['区间盈亏合计', _fmtSigned(sum), `${vals.length} 期`, _trend(sum)],
        ['盈利期数', `${win} / ${vals.length}`, '', ''],
        ['最好一期', _fmtSigned(vals.length ? Math.max(...vals) : null), '',
          _trend(vals.length ? Math.max(...vals) : null)],
        ['最差一期', _fmtSigned(vals.length ? Math.min(...vals) : null), '',
          _trend(vals.length ? Math.min(...vals) : null)],
      ];
    } else {
      const last = [...pts].reverse().find(p => typeof p.rate === 'number') || {};
      const excess = (typeof last.rate === 'number' && typeof last.bench_rate === 'number')
        ? last.rate - last.bench_rate : null;
      cards = [
        ['区间收益率', _pctStr(last.rate), last.d || '', _trend(last.rate)],
        [`基准 ${d.index_name || ''}`, _pctStr(last.bench_rate), '同期', ''],
        ['超额收益', _pctStr(excess), '我 − 基准', _trend(excess)],
        ['最近一期收益率', _pctStr(last.period_rate), last.d || '', _trend(last.period_rate)],
      ];
    }
    kpi.innerHTML = cards.map(([k, v, s, cls]) => `<div class="em-kpi"><div class="k">${k}</div>
        <div class="v ${cls || ''}">${v == null ? '—' : v}</div>
        <div class="s">${s || '&nbsp;'}</div></div>`).join('');
  }

  // ── 图 ──
  if (typeof echarts === 'undefined') {
    box.innerHTML = '<div class="em-chart-empty">图表库未加载（CDN 不可达），数据在下方表格里</div>';
    return;
  }
  if (_emTrendChart) { _emTrendChart.dispose(); _emTrendChart = null; }
  box.innerHTML = '';
  const ch = echarts.init(box);
  _emTrendChart = ch;

  // X 轴按粒度缩写：日 11-24 / 周 11-24（当周起始日）/ 月 26-11 / 年 2026
  //（完整值仍在 tooltip 里，周还会带上 2026-W48（11-24~11-28））
  const _spanOf = new Map(pts.map(p => [String(p.d), p.span || '']));
  const _fmtX = v => {
    const s = String(v == null ? '' : v);
    // 周：原来显示 ISO 周号（2026-W48 -> W48），看着像代号，改成当周起始日 11-24
    //（完整周号 + 区间仍在 tooltip 里，例：2026-W48（11-24~11-28））
    if (d.grain === 'W') {
      const span = _spanOf.get(s) || '';
      return span ? span.split('~')[0] : s.replace(/^\d{4}-/, 'W');
    }
    if (d.grain === 'M') return s.slice(2);                           // 2026-11 -> 26-11
    if (d.grain === 'Y') return s;                                    // 2026
    return s.length >= 10 ? s.slice(5) : s;                           // 2026-11-24 -> 11-24
  };
  const xs = pts.map(p => p.d);
  const isBar = _emView === 'bar';
  const useArea = !isBar;      // 曲线视图 = 面积式填充（原「曲线」「面积」已合并）
  /* 两种视图共用同一份数据，只换画法：
       area = 曲线 + 面积填充，bar = 柱状（盈亏按红涨绿跌上色） */
  const mk = (name, data, color, opts = {}) => {
    const base = { name, type: opts.type || (isBar ? 'bar' : 'line'), data,
      itemStyle: opts.itemStyle || { color },
      emphasis: { focus: 'series' } };
    if (base.type === 'bar') {
      base.barMaxWidth = 26;
      base.itemStyle = { color, opacity: .88, borderRadius: 2, ...(opts.itemStyle || {}) };
    } else {
      base.smooth = true;
      base.symbol = 'none';
      base.lineStyle = { width: opts.width || 2, color, type: opts.dashed ? 'dashed' : 'solid' };
      // 对照线（市值/基准）不要填充，否则两条面积糊在一起
      if (useArea && opts.areaOpacity !== 0) {
        base.areaStyle = { color, opacity: opts.areaOpacity == null ? .18 : opts.areaOpacity };
      }
    }
    return base;
  };
  let series = [];
  let yAxis = {};
  const baseAxis = {
    axisLine: { lineStyle: { color: C.border } },
    axisLabel: { color: C.text3, fontSize: 10 },
    splitLine: { lineStyle: { color: C.border, type: 'dashed', opacity: .6 } },
  };

  if (mode === 'asset') {
    series = [
      mk('总资产', pts.map(p => p.asset), C.accent),
      mk('市值', pts.map(p => p.mktval), C.text3, { width: 1.3, dashed: true, areaOpacity: 0 }),
    ];
    yAxis = { type: 'value', scale: true, ...baseAxis, axisLabel: { ...baseAxis.axisLabel, formatter: v => (v / 10000).toFixed(1) + '万' } };
  } else if (mode === 'profit') {
    // 柱状 = 每期盈亏（红涨绿跌）；曲线/面积 = **累计**盈亏（每期盈亏连起来是锯齿，没法看走势）
    series = isBar
      ? [{
        name: '本期盈亏', type: 'bar', barMaxWidth: 26,
        data: pts.map(p => ({
          value: p.profit,
          itemStyle: { color: (p.profit || 0) >= 0 ? C.up : C.down, opacity: .88, borderRadius: 2 },
        })),
      }]
      : [mk('累计盈亏', pts.map(p => p.cum_profit), C.accent)];
    yAxis = { type: 'value', scale: true, ...baseAxis };
  } else {
    series = [
      mk('我的累计收益率', pts.map(p => (typeof p.rate === 'number' ? +(p.rate * 100).toFixed(2) : null)), C.accent),
      mk(`${d.index_name || '基准'}`, pts.map(p => (typeof p.bench_rate === 'number' ? +(p.bench_rate * 100).toFixed(2) : null)),
        C.text3, { width: 1.4, dashed: true, areaOpacity: 0 }),
    ];
    yAxis = { type: 'value', scale: true, ...baseAxis, axisLabel: { ...baseAxis.axisLabel, formatter: v => v + '%' } };
  }

  ch.setOption({
    animationDuration: 400,
    grid: { left: 12, right: 30, top: 34, bottom: 8, containLabel: true },
    legend: { top: 0, right: 0, textStyle: { color: C.text2, fontSize: 11 }, itemWidth: 14, itemHeight: 8 },
    tooltip: {
      trigger: 'axis',
      axisPointer: { type: isBar ? 'shadow' : 'line' },
      backgroundColor: C.surface,
      borderColor: C.border,
      textStyle: { color: C.text2, fontSize: 12 },
      formatter: params => {
        const p = pts[params[0].dataIndex] || {};
        const lines = [`<b>${p.d}${p.span ? `（${p.span}）` : ''}</b>`];
        if (mode === 'asset') {
          lines.push(`总资产 ${_fmtMoney(p.asset)}`, `市值 ${_fmtMoney(p.mktval)}`);
        } else if (mode === 'profit') {
          lines.push(`盈亏 ${_fmtSigned(p.profit)}`, `累计 ${_fmtSigned(p.cum_profit)}`);
        } else {
          lines.push(`我的累计 ${_pctStr(p.rate)}`, `本期 ${_pctStr(p.period_rate)}`,
            `基准累计 ${_pctStr(p.bench_rate)}`, `基准本期 ${_pctStr(p.bench_period_rate)}`);
        }
        return lines.join('<br/>');
      },
    },
    xAxis: {
      type: 'category', data: xs.map(_fmtX), boundaryGap: isBar,
      axisLine: baseAxis.axisLine, axisTick: { show: false },
      axisLabel: { color: C.text3, fontSize: 10, hideOverlap: true },
    },
    yAxis,
    series,
  }, true);
}

// ── ③ 交易画像 ──────────────────────────────
async function loadEmStats() {
  const grid = document.getElementById('em-stats-grid');
  const meta = document.getElementById('em-stats-meta');
  if (!grid) return;
  grid.innerHTML = '<div class="em-kpi"><div class="k">读取中…</div><div class="v">—</div></div>';
  try {
    const d = (await apiGet(`/api/em/profit/api/stats?unit=${_emStatsUnit}`)) || {};
    renderEmStats(d);
    if (meta) {
      const u = (EM_UNITS.find(x => x[0] === _emStatsUnit) || ['', ''])[1];
      const when = d.date ? `本地缓存 ${d.date}${d.stale ? '（过期）' : ''} · ` : '';
      meta.textContent = `${when}${u}区间 · 交易次数与胜率来自 getPositionSection，击败比例来自 getProfitRateRankInfo`;
    }
  } catch (e) {
    grid.innerHTML = `<div class="em-kpi"><div class="k">交易画像不可用</div><div class="v">—</div><div class="s">${e.message}</div></div>`;
    if (meta) meta.textContent = '接口不可用';
  }
}

function renderEmStats(d) {
  const grid = document.getElementById('em-stats-grid');
  if (!grid) return;
  const p = d.position || {};
  const r = d.rank || {};
  const a = d.asset || {};
  const pnl = p.profit != null ? p.profit : a.profit;
  const cards = [
    ['交易次数', p.trades_num != null ? `${p.trades_num} 笔` : '—', p.trades_security_num != null ? `涉及 ${p.trades_security_num} 只标的` : '', ''],
    ['交易胜率', p.win_rate != null ? _pctStr(p.win_rate) : '—', p.gain_num != null ? `盈利 ${p.gain_num} 次` : '', ''],
    ['平均盈利 / 亏损', (p.avg_gain != null && p.avg_loss != null) ? `${_fmtMoney(p.avg_gain)} / ${_fmtMoney(p.avg_loss)}` : '—',
      (p.avg_gain != null && p.avg_loss) ? `盈亏比 ${(p.avg_gain / Math.abs(p.avg_loss)).toFixed(2)}` : '', ''],
    ['单笔最大盈利 / 亏损', (p.max_profit != null && p.min_profit != null) ? `${_fmtMoney(p.max_profit)} / ${_fmtMoney(p.min_profit)}` : '—', '', ''],
    ['平均持仓天数', p.avg_hold_days != null ? `${p.avg_hold_days.toFixed(1)} 天` : '—', p.trades_hold_days != null ? `累计 ${p.trades_hold_days} 天` : '', ''],
    ['击败投资者', r.defeat_rate != null ? _pctStr(r.defeat_rate) : '—',
      r.user_active === '0' ? '东财未开通该统计' : `区间收益率 ${_pctStr(r.profit_rate)}`, ''],
    ['区间收益额', _fmtSigned(pnl), p.profit != null ? '已平仓+浮动' : '资产口径', _trend(pnl)],
    ['期末资产 / 净转入', `${_fmtMoney(a.asset)} / ${_fmtMoney(a.net_transfer)}`,
      `期初 ${_fmtMoney(a.open_asset)} · 划入 ${_fmtMoney(a.shift_in)} · 划出 ${_fmtMoney(a.shift_out)}`, ''],
  ];
  grid.innerHTML = cards.map(([k, v, s, cls]) => `<div class="em-kpi"><div class="k">${k}</div>
      <div class="v ${cls || ''}">${v == null ? '—' : v}</div>
      <div class="s">${s || '&nbsp;'}</div></div>`).join('');
}
