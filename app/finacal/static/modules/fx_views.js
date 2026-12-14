// 星财富（星财智 OpenAPI）三个子页：持仓 / 自选 / 仿真
//
// 频率控制：
//   本模块只在「切进对应子页」时拉一次，之后手动点刷新才重拉。
//   没有自动轮询 —— 这三页不是实时盯盘页，省接口额度。
//   同一次点击 5 秒内不会重复发请求（保护客户端 90 次/分硬上限）。
//
// 安全边界：
//   后端 core/fx_client.py 用 _ALLOWED 白名单把下单/撤单/申购这类写接口全部拦截。
//   本模块也**只有**自选增删（改本地配置）与「建模拟子账户」两种写操作，
//   都不涉及真实资金。

import { showToast } from './utils.js';
import { fmtNum, fmtBig, dirCls } from './fx.js';

const GUARD_MS = 5000;

const $ = (id) => document.getElementById(id);

const esc = (s) => String(s == null ? '' : s).replace(/[&<>"']/g, (c) => (
  { '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]
));

const priceDp = (p) => (Number(p) < 10 ? 4 : 2);
const sign = (v) => (Number(v) > 0 ? '+' : '');

const S = {
  pos: { data: null, loading: false, last: 0, inited: false },
  watch: { data: null, loading: false, last: 0, inited: false },
  sim: { data: null, loading: false, last: 0, inited: false, detail: {} },
  profit: { data: null, loading: false, last: 0, inited: false },
};

// ── 通用：带节流的 JSON 请求 ──────────────────────────────────
async function jget(url) {
  const r = await fetch(url, { cache: 'no-store' });
  if (!r.ok) throw new Error(`HTTP ${r.status}`);
  return r.json();
}

async function jpost(url, body) {
  const r = await fetch(url, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(body || {}),
  });
  // 后端异常会返 500 + {"ok":false,"error":...}，把券商给的原因带出来，别只留一个 HTTP 500
  if (!r.ok) {
    let detail = '';
    try { detail = (await r.json()).error || ''; } catch (_) { /* 非 JSON 就算了 */ }
    throw new Error(detail || `HTTP ${r.status}`);
  }
  return r.json();
}

function spin(btnId, on, label) {
  const b = $(btnId);
  if (!b) return;
  if (on) {
    b.dataset._label = b.textContent;
    b.disabled = true;
    b.textContent = label || '读取中';
  } else {
    b.disabled = false;
    b.textContent = b.dataset._label || '刷新';
  }
}

// ══════════════════════════════════════════════════════════
// 持仓
// ══════════════════════════════════════════════════════════

// 金额列的单位：单币种直接标出来（USD / HKD），混币种标「原币」并在行内标每只票的币种
function curBadge(rows) {
  const set = new Set(rows.map((r) => String(r.currency || '').toUpperCase()).filter(Boolean));
  if (!set.size) return '';
  if (set.size === 1) return ' (' + [...set][0] + ')';
  return ' (原币)';
}

function posHeadHtml(rows) {
  const b = curBadge(rows);
  return `<tr>
    <th>代码</th><th>名称</th><th>市场</th>
    <th class="num">持仓</th><th class="num">可卖</th>
    <th class="num">成本价${b}</th><th class="num">昨收${b}</th><th class="num">现价${b}</th>
    <th class="num">市值${b}</th>
    <th class="num">当日盈亏${b}</th><th class="num">当日%</th>
    <th class="num">浮动盈亏${b}</th><th class="num">盈亏%</th>
  </tr>`;
}

function renderPos() {
  const tb = $('fxpos-tbody');
  const kpi = $('fxpos-kpi');
  const note = $('fxpos-note');
  const meta = $('fxpos-meta');
  if (!tb) return;

  const d = S.pos.data;
  if (meta) {
    const parts = ['官方 OpenAPI', '只读'];
    if (d && d.subAccountId) parts.push('账户 ' + d.subAccountId);
    if (d && d._cache_age !== undefined) {
      parts.push(d._cache_age > 0.5 ? `缓存 ${Math.round(d._cache_age)}s` : '实时');
    }
    if (d && d._stale) parts.push('数据陈旧');
    meta.textContent = parts.join(' · ');
  }

  if (!d) {
    tb.innerHTML = '<tr><td colspan="13" class="fx-empty-cell">读取中…</td></tr>';
    return;
  }
  if (!d.ok) {
    tb.innerHTML = `<tr><td colspan="13" class="fx-empty-cell">持仓读取失败：${esc(d.error || '接口无响应')}</td></tr>`;
    if (kpi) kpi.innerHTML = '';
    if (note) note.textContent = '';
    return;
  }

  const rows = d.holdings || [];
  const sum = d.sum || {};
  _posRows = rows;
  _posSum = sum;
  _posMultiCur = new Set(rows.map((r) => String(r.currency || '').toUpperCase())
    .filter(Boolean)).size > 1;
  const multiCur = _posMultiCur;

  // 表头单位跟着持仓币种走：单币种 → (USD)，混币种 → (原币) 且每行标币种
  const thead = document.querySelector('#fxpos-table thead');
  if (thead) thead.innerHTML = posHeadHtml(rows);

  // KPI：总市值 / 当日盈亏 / 浮动盈亏 / 标的数 / 来源
  const mv = sum.mktValue != null ? sum.mktValue : 0;
  const cur = (rows.find((r) => r.currency) || {}).currency || '';
  if (kpi) {
    const dc = dirCls(sum.dayPnl);
    kpi.innerHTML = `
      <div class="fx-kpi"><label>总市值</label><b>${fmtNum(mv)}</b><small>${esc(cur)}</small></div>
      <div class="fx-kpi"><label>当日盈亏</label><b class="${dc}">${sum.dayPnl == null ? '—' : sign(sum.dayPnl) + fmtNum(sum.dayPnl)}</b>
        <small>${sum.dayPct == null ? '缺昨收价' : sign(sum.dayPct) + fmtNum(sum.dayPct) + '%'}</small></div>
      <div class="fx-kpi"><label>浮动盈亏</label><b class="${dirCls(sum.pnl)}">${sum.pnl == null ? '—' : sign(sum.pnl) + fmtNum(sum.pnl)}</b>
        <small>成本口径，不含费用</small></div>
      <div class="fx-kpi"><label>持仓标的</label><b>${rows.length}</b><small>共 ${d.total ?? rows.length} 条</small></div>
      <div class="fx-kpi"><label>数据来源</label><b style="font-size:14px;">官方 OpenAPI</b>
        <small>不抓屏 · 不涉下单</small></div>`;
  }

  if (!rows.length) {
    tb.innerHTML = '<tr><td colspan="13" class="fx-empty-cell">当前账户无持仓（空仓）</td></tr>';
    _posExpanded.clear();
  } else {
    tb.innerHTML = rows.map((r) => posRowHtml(r, multiCur, true)).join('');
    bindPosRows();
    restorePosExpand();
    _syncPosWrap();
  }

  if (note) {
    const ts = d._ts ? `数据时间 ${String(d._ts).replace('T', ' ')}` : '';
    note.textContent = [
      ts,
      '点名称看 K 线，点行的其它位置展开明细。',
      '当日盈亏 = (现价 − 昨收) × 持仓，未扣佣金与平台费。',
      '「成本价」为持仓均价，鼠标悬停可看摊薄成本。',
      multiCur ? '⚠ 该账户多币种持仓，市值/盈亏为各币种原币直接相加，未折算汇率。' : '',
    ].filter(Boolean).join(' · ');
  }
}

async function loadPos(force) {
  if (S.pos.loading) return;
  if (!force && S.pos.data && Date.now() - S.pos.last < 30000) { renderPos(); return; }
  if (force && Date.now() - S.pos.last < GUARD_MS) {
    showToast('刚刷新过，5 秒内不重复请求（保护限流）', 'info');
    return;
  }
  S.pos.loading = true;
  spin('fxpos-refresh', true);
  try {
    S.pos.data = await jget(`/api/fx/holdings${force ? '?force=1' : ''}`);
    S.pos.last = Date.now();
    renderPos();
    if (force && !S.pos.data.ok) showToast(S.pos.data.error || '持仓读取失败', 'error');
  } catch (e) {
    S.pos.data = { ok: false, error: '请求失败：' + e.message };
    renderPos();
    if (force) showToast('持仓接口请求失败', 'error');
  } finally {
    S.pos.loading = false;
    spin('fxpos-refresh', false);
  }
}

export function initFxPosView() {
  if (!S.pos.inited) {
    S.pos.inited = true;
    const b = $('fxpos-refresh');
    if (b) b.addEventListener('click', () => loadPos(true));
  }
  loadPos(false);
}

// ══════════════════════════════════════════════════════════
// 自选
// ══════════════════════════════════════════════════════════
function renderWatch() {
  const tb = $('fxwatch-tbody');
  const meta = $('fxwatch-meta');
  if (!tb) return;

  const d = S.watch.data;
  if (!d) {
    tb.innerHTML = '<tr><td colspan="11" class="fx-empty-cell">读取中…</td></tr>';
    return;
  }
  const rows = d.quotes || [];
  if (meta) {
    const parts = ['官方 OpenAPI 行情'];
    if (d._cache_age !== undefined) parts.push(d._cache_age > 0.5 ? `缓存 ${Math.round(d._cache_age)}s` : '实时');
    parts.push(`${rows.length} 只`);
    meta.textContent = parts.join(' · ');
  }
  if (!d.ok) {
    tb.innerHTML = `<tr><td colspan="11" class="fx-empty-cell">行情读取失败：${esc(d.error || '接口无响应')}</td></tr>`;
    return;
  }
  if (!rows.length) {
    tb.innerHTML = '<tr><td colspan="11" class="fx-empty-cell">自选为空。上面输入 hk00700 / usAAPL 添加。</td></tr>';
    return;
  }

  tb.innerHTML = rows.map((q) => {
    const cls = dirCls(q.chgPct);
    return `<tr>
      <td class="code">${esc(q.code || '')}</td>
      <td class="name" title="${esc(q.name || '')}">${esc(q.name || '—')}</td>
      <td>${esc(String(q.mkt || '').toUpperCase())}</td>
      <td class="num ${cls}" style="font-weight:600;">${fmtNum(q.price, priceDp(q.price))}</td>
      <td class="num ${cls}">${sign(q.chgPct)}${fmtNum(q.chgPct)}%</td>
      <td class="num ${cls}">${sign(q.chgVal)}${fmtNum(q.chgVal, priceDp(q.price))}</td>
      <td class="num">${fmtNum(q.open, priceDp(q.open))}</td>
      <td class="num up">${fmtNum(q.high, priceDp(q.high))}</td>
      <td class="num down">${fmtNum(q.low, priceDp(q.low))}</td>
      <td class="num">${fmtBig(q.turnover)}</td>
      <td><button class="fx-btn-del" data-del="${esc(q.code || '')}">删除</button></td>
    </tr>`;
  }).join('');
}

async function loadWatch(force) {
  if (S.watch.loading) return;
  if (force && Date.now() - S.watch.last < GUARD_MS) {
    showToast('刚刷新过，5 秒内不重复请求（保护限流）', 'info');
    return;
  }
  S.watch.loading = true;
  spin('fxwatch-refresh', true);
  try {
    S.watch.data = await jget(`/api/fx/quotes${force ? '?force=1' : ''}`);
    S.watch.last = Date.now();
    renderWatch();
    if (force && !S.watch.data.ok) showToast(S.watch.data.error || '行情读取失败', 'error');
  } catch (e) {
    S.watch.data = { ok: false, error: '请求失败：' + e.message };
    renderWatch();
    if (force) showToast('行情接口请求失败', 'error');
  } finally {
    S.watch.loading = false;
    spin('fxwatch-refresh', false);
  }
}

function normCode(raw) {
  const s = String(raw || '').trim().replace(/\s+/g, '');
  if (!s) return '';
  // 允许 "HK.00700" / "00700.HK" 这类写法 → hk00700
  const m = s.match(/^([A-Za-z]{2})[.\-_]?([A-Za-z0-9]+)$/);
  if (m) return m[1].toLowerCase() + m[2].toUpperCase();
  return s;
}

async function addWatch() {
  const inp = $('fxwatch-input');
  const hint = $('fxwatch-hint');
  const raw = inp ? inp.value : '';
  const code = normCode(raw);
  if (!code) { showToast('请输入代码，如 hk00700 / usAAPL', 'info'); return; }
  if (!/^(hk|us|sh|sz)\w+$/i.test(code)) {
    if (hint) hint.textContent = `「${raw.trim()}」格式不对：应为 市场代码 + 标的，如 hk00700、usAAPL`;
    showToast('代码格式不对', 'error');
    return;
  }
  try {
    const r = await jpost('/api/fx/watchlist/add', { code });
    if (!r.ok) { showToast(r.error || '添加失败', 'error'); return; }
    if (inp) inp.value = '';
    if (hint) hint.textContent = r.already ? `${code} 已在自选里` : `已添加 ${code}`;
    if (S.watch.data) S.watch.data = null;   // 强制重拉
    await loadWatch(false);
  } catch (e) {
    showToast('添加失败：' + e.message, 'error');
  }
}

async function delWatch(code) {
  if (!code) return;
  try {
    const r = await jpost('/api/fx/watchlist/remove', { code });
    if (!r.ok) { showToast(r.error || '删除失败', 'error'); return; }
    showToast(`已移除 ${code}`, 'success');
    S.watch.data = null;
    await loadWatch(false);
  } catch (e) {
    showToast('删除失败：' + e.message, 'error');
  }
}

export function initFxWatchView() {
  if (!S.watch.inited) {
    S.watch.inited = true;
    const b = $('fxwatch-refresh');
    if (b) b.addEventListener('click', () => loadWatch(true));

    const add = $('fxwatch-add');
    if (add) add.addEventListener('click', addWatch);

    const inp = $('fxwatch-input');
    if (inp) {
      inp.addEventListener('keydown', (e) => {
        if (e.key === 'Enter') { e.preventDefault(); addWatch(); }
      });
    }

    const tb = $('fxwatch-tbody');
    if (tb) {
      tb.addEventListener('click', (e) => {
        const b2 = e.target.closest('[data-del]');
        if (b2) delWatch(b2.dataset.del);
      });
    }
  }
  loadWatch(false);
}

// 单行持仓 —— 持仓页与仿真页共用，避免两套口径
// interactive=true 时（只给持仓页用）额外挂：行 class + 名称可点（→ K 线）。
function posRowHtml(r, multiCur, interactive) {
  const pc = dirCls(r.pnl);
  const dc = dirCls(r.dayPnl);
  const mkt = String(r.mkt || '').toUpperCase() || '—';
  const mktCell = multiCur && r.currency ? `${esc(mkt)} · ${esc(String(r.currency).toUpperCase())}` : esc(mkt);
  const code = String(r.code || r.stockCode || '').trim();
  const nm = String(r.name || '');
  const sym = interactive ? posKlineSym(r) : '';
  /* 名称：只有能取到 K 线的标的才做成可点。货币基金按净值计价，
     点了也是一张空图 —— 不如不点，用 title 说明原因。 */
  const nameCell = !interactive
    ? esc(nm || '—')
    : (sym
      ? `<span class="fx-pos-name" data-sym="${esc(sym)}" data-name="${esc(nm)}"
             title="点击查看 ${esc(nm || sym)} 的 K 线">${esc(nm || sym)}</span>`
      : `<span title="${esc(noKlineWhy(r))}">${esc(nm || '—')}</span>`);
  return `<tr${interactive ? ` class="fx-pos-row" data-code="${esc(code)}"` : ''}>
    <td class="code">${esc(code)}</td>
    <td class="name" title="${esc(nm)}">${nameCell}</td>
    <td>${mktCell}</td>
    <td class="num">${fmtNum(r.qty, 0)}</td>
    <td class="num">${fmtNum(r.avail, 0)}</td>
    <td class="num" title="摊薄成本 ${fmtNum(r.dilutedCost, priceDp(r.dilutedCost))}">${fmtNum(r.avgCost, priceDp(r.avgCost))}</td>
    <td class="num">${fmtNum(r.closePrice, priceDp(r.closePrice))}</td>
    <td class="num ${dc}">${fmtNum(r.price, priceDp(r.price))}</td>
    <td class="num">${fmtNum(r.mktValue)}</td>
    <td class="num ${dc}">${r.dayPnl == null ? '—' : sign(r.dayPnl) + fmtNum(r.dayPnl)}</td>
    <td class="num ${dc}">${r.dayPct == null ? '—' : sign(r.dayPct) + fmtNum(r.dayPct) + '%'}</td>
    <td class="num ${pc}">${r.pnl == null ? '—' : sign(r.pnl) + fmtNum(r.pnl)}</td>
    <td class="num ${pc}">${r.pnlPct == null ? '—' : sign(r.pnlPct) + fmtNum(r.pnlPct) + '%'}</td>
  </tr>`;
}

// ──────────────────────────────────────────────────────────────
// 星财富持仓：名称→K 线 / 点行→下钻明细（2026-11-22，对齐东财持仓那套）
//   为什么不复用 em.js 的实现：那边的字段是 OCR 读屏出来的 8 列，
//   这边是 OpenAPI 原样给的 13 列（含昨收、当日盈亏、摊薄成本、币种），
//   推算的口径和「谁更可信」的判断都不一样，硬套会算错。
// ──────────────────────────────────────────────────────────────

let _posRows = [];          // 最近一次渲染的持仓行（下钻要按 code 回查）
let _posSum = {};           // 汇总（占比要用总市值）
let _posMultiCur = false;   // 多币种：市值/盈亏按原币相加，占比跨币种不可比
const _posExpanded = new Set();   // 已展开的 code（刷新/切 tab 回来保持）

/** 该标的能拿来做 K 线的代码；取不到就返回空串。
    实测口径：mkt=us 的裸代码能走 core/us_market（QQQ 已验证）；
    mf 是基金净值，日 K 没有意义；港股 hk 前缀目前 get_kline 不支持，别假装能看。 */
function posKlineSym(r) {
  const mkt = String(r.mkt || '').toLowerCase();
  const sc = String(r.stockCode || '').trim().toUpperCase();
  if (!sc) return '';
  if (mkt === 'us') return sc;
  if (/^\d{6}$/.test(sc) && /^[603]/.test(sc)) return sc;   // A 股：6/0/3 开头六位
  return '';
}

function noKlineWhy(r) {
  const mkt = String(r.mkt || '').toLowerCase();
  if (mkt === 'mf') return '货币/债券基金按净值计价，没有日 K 线';
  if (mkt === 'hk') return '港股 K 线暂未接入（get_kline 不支持 hk 前缀）';
  return '该标的没有可用的 K 线数据';
}

function _qtyTxt(v, dp) {
  if (typeof v !== 'number' || !isFinite(v)) return '—';
  return fmtNum(v, dp != null ? dp : (Number.isInteger(v) ? 0 : 4));
}

function posExpHtml(r) {
  const qty = typeof r.qty === 'number' ? r.qty : null;
  const avail = typeof r.avail === 'number' ? r.avail : null;
  const cost = typeof r.avgCost === 'number' ? r.avgCost : null;
  const price = typeof r.price === 'number' ? r.price : null;
  const close = typeof r.closePrice === 'number' ? r.closePrice : null;
  const cur = String(r.currency || '').toUpperCase();
  const dp = priceDp(price);

  const costMv = (qty != null && cost != null) ? qty * cost : null;
  /* 最新市值优先用券商返回的 mktValue：它可能带估值口径/汇率差异，
     按 数量×现价 重算只作对照。 */
  const nowMv = typeof r.mktValue === 'number' ? r.mktValue
    : ((qty != null && price != null) ? qty * price : null);
  const nowMvCalc = (qty != null && price != null) ? qty * price : null;
  const unitDiff = (price != null && cost != null) ? price - cost : null;
  const floatCal = (nowMv != null && costMv != null) ? nowMv - costMv : null;
  const dayCal = (price != null && close != null && qty != null) ? (price - close) * qty : null;
  const share = (!_posMultiCur && nowMv != null && _posSum.mktValue) ? (nowMv / _posSum.mktValue) * 100 : null;
  const availPct = (avail != null && qty) ? (avail / qty) * 100 : null;

  const kv = (k, v, sub, c) => `<div class="fx-pos-kv">
      <div class="k">${k}</div>
      <div class="v ${c || ''}">${v}</div>
      ${sub ? `<div class="k fx-pos-kv-sub">${sub}</div>` : ''}
    </div>`;

  const notes = [];
  if (_posMultiCur) {
    notes.push('该账户多币种持仓：市值/盈亏是各币种原币直接相加，未折算汇率，所以「占持仓市值」不给数字。');
  }
  if (floatCal != null && typeof r.pnl === 'number') {
    const gap = Math.abs(floatCal - r.pnl);
    if (gap > Math.max(1, Math.abs(r.pnl) * 0.01)) {
      notes.push(`<span class="fx-pos-warn">券商浮动盈亏 ${sign(r.pnl)}${fmtNum(r.pnl)}，按「最新市值 − 成本市值」推算 ${sign(floatCal)}${fmtNum(floatCal)}（差 ${fmtNum(gap)}）。`
        + '券商口径可能含费用/汇率，以其为准。</span>');
    }
  }
  if (nowMvCalc != null && nowMv != null && Math.abs(nowMvCalc - nowMv) > Math.max(0.01, Math.abs(nowMv) * 0.002)) {
    notes.push(`券商最新市值 ${fmtNum(nowMv)}，按「数量 × 现价」为 ${fmtNum(nowMvCalc)}（差 ${fmtNum(nowMv - nowMvCalc)}），市值列以券商为准。`);
  }
  if (close == null) notes.push('券商未给昨收价，当日盈亏/当日% 算不出来。');
  if (!posKlineSym(r)) notes.push(`${noKlineWhy(r)}，因此不提供「看 K 线」。`);

  const ts = S.pos.data && S.pos.data._ts ? String(S.pos.data._ts).replace('T', ' ') : '';
  return `<tr class="fx-pos-exp-row"><td colspan="13">
    <div class="fx-pos-exp-box">
      <div class="fx-pos-exp-head">
        <b>${esc(String(r.name || r.code || ''))}</b>
        <span class="fx-pos-exp-tag">${esc(String(r.mkt || '').toUpperCase())}${cur ? ' · ' + esc(cur) : ''}</span>
        <span class="fx-pos-exp-tip">市值/占比是按「数量 × 成本价（现价）」推算，最新市值优先用券商返回值</span>
        ${ts ? `<span class="fx-pos-exp-tip">快照 ${esc(ts)}</span>` : ''}
        <span class="fx-pos-exp-actions">
          ${posKlineSym(r) ? `<button class="btn-sm fx-pos-kline" data-sym="${esc(posKlineSym(r))}" data-name="${esc(String(r.name || ''))}">看 K 线</button>` : ''}
          <button class="btn-sm fx-pos-exp-close">收起</button>
        </span>
      </div>
      <div class="fx-pos-exp-grid">
        ${kv('成本市值', fmtNum(costMv), `成本价 ${fmtNum(cost, dp)} × ${_qtyTxt(qty)}`)}
        ${kv('最新市值', fmtNum(nowMv), nowMvCalc != null ? `现价 ${fmtNum(price, dp)} × ${_qtyTxt(qty)} = ${fmtNum(nowMvCalc)}` : '按现价推算不可用')}
        ${kv('每股价差', unitDiff == null ? '—' : sign(unitDiff) + fmtNum(unitDiff, dp), `现价 ${fmtNum(price, dp)} − 成本价 ${fmtNum(cost, dp)}`, dirCls(unitDiff))}
        ${kv('浮动盈亏（按市值）', floatCal == null ? '—' : sign(floatCal) + fmtNum(floatCal), `券商给的是 ${r.pnl == null ? '—' : sign(r.pnl) + fmtNum(r.pnl)}`, dirCls(floatCal))}
        ${kv('当日盈亏（推算）', dayCal == null ? '—' : sign(dayCal) + fmtNum(dayCal), `(现价 − 昨收 ${fmtNum(close, dp)}) × ${_qtyTxt(qty)}`, dirCls(dayCal))}
        ${kv('摊薄成本', fmtNum(r.dilutedCost, priceDp(r.dilutedCost)), r.dilutedCost == null
    ? '券商未给（通常等于成本价）'
    : (cost != null && Math.abs(r.dilutedCost - cost) < 1e-6 ? '与成本价相同' : '含费用的摊薄口径'))}
        ${kv('占持仓市值', share == null ? '—' : share.toFixed(1) + '%', _posMultiCur ? '多币种不折算，占比不可比' : `本行 ${fmtNum(nowMv)} ÷ 全部 ${fmtNum(_posSum.mktValue)}`)}
        ${kv('可卖 / 持仓', avail == null ? '—' : `${_qtyTxt(avail)} / ${_qtyTxt(qty)}`,
    availPct == null ? '券商未给可卖数量' : `可卖占 ${availPct.toFixed(1)}%${availPct < 99.99 ? '（差额多为冻结/在途）' : ''}`)}
      </div>
      ${notes.length ? `<div class="fx-pos-exp-note">${notes.join(' ')}</div>` : ''}
    </div>
  </td></tr>`;
}

function _syncPosWrap() {
  const wrap = document.querySelector('#view-fxpos .table-wrap');
  if (!wrap) return;
  // .table-wrap 默认 max-height:42%，不放开的话展开的明细会被内层滚动截掉
  wrap.classList.toggle('is-expanded', !!document.querySelector('#fxpos-tbody tr.fx-pos-exp-row'));
}

function togglePosExpand(code) {
  const tb = $('fxpos-tbody');
  if (!tb || !code) return;
  const row = tb.querySelector(`tr.fx-pos-row[data-code="${CSS.escape(code)}"]`);
  if (!row) return;
  const next = row.nextElementSibling;
  if (next && next.classList.contains('fx-pos-exp-row')) {
    next.remove();
    row.classList.remove('is-open');
    _posExpanded.delete(code);
    _syncPosWrap();
    return;
  }
  const r = _posRows.find((x) => String(x.code || x.stockCode || '').trim() === code);
  if (!r) return;
  row.insertAdjacentHTML('afterend', posExpHtml(r));
  row.classList.add('is-open');
  _posExpanded.add(code);
  _syncPosWrap();
}

/** 刷新/切 tab 回来：把之前展开的明细补回去（清仓的代码顺手丢掉）。 */
function restorePosExpand() {
  if (!_posExpanded.size) return;
  [..._posExpanded].forEach((code) => {
    if (!_posRows.some((x) => String(x.code || x.stockCode || '').trim() === code)) {
      _posExpanded.delete(code);
      return;
    }
    togglePosExpand(code);
  });
}

function bindPosRows() {
  const tb = $('fxpos-tbody');
  if (!tb || tb.dataset.bound === '1') return;
  tb.dataset.bound = '1';
  tb.addEventListener('click', (e) => {
    /* ① 名称 → K 线（必须 stopPropagation，否则行点击也会展开明细） */
    const nm = e.target.closest('.fx-pos-name');
    if (nm) {
      e.stopPropagation();
      if (nm.dataset.sym && window.showDetailView) {
        window.showDetailView(nm.dataset.sym, nm.dataset.name || nm.dataset.sym);
      }
      return;
    }
    /* ② 明细里的「看 K 线」 */
    const kl = e.target.closest('.fx-pos-kline');
    if (kl) {
      e.stopPropagation();
      if (kl.dataset.sym && window.showDetailView) {
        window.showDetailView(kl.dataset.sym, kl.dataset.name || kl.dataset.sym);
      }
      return;
    }
    /* ③ 明细里的「收起」 */
    const close = e.target.closest('.fx-pos-exp-close');
    if (close) {
      e.stopPropagation();
      const exp = close.closest('tr.fx-pos-exp-row');
      const prev = exp && exp.previousElementSibling;
      if (prev && prev.classList.contains('fx-pos-row')) togglePosExpand(prev.dataset.code);
      return;
    }
    /* ④ 行其它位置 → 下钻/收起 */
    const tr = e.target.closest('tr.fx-pos-row');
    if (tr) togglePosExpand(tr.dataset.code || '');
  });
}


// ══════════════════════════════════════════════════════════
// 仿真
// ══════════════════════════════════════════════════════════
function simCard(sub, cur) {
  const a = S.sim.detail[sub.subAccountId] || {};
  const h = a.holdings || {};
  const assets = a.assets || null;
  const isCur = cur === sub.subAccountId;

  const rows = (h && h.ok) ? (h.holdings || []) : [];
  const sum = (h && h.sum) || {};
  const mv = sum.mktValue != null ? sum.mktValue : 0;
  const multiCur = new Set(rows.map((r) => String(r.currency || '').toUpperCase())
    .filter(Boolean)).size > 1;

  const bdChips = (assets && assets.ok && (assets.breakdown || []).length)
    ? `<div class="fx-chips" style="margin:-2px 0 10px;">${(assets.breakdown || []).map((b) =>
        `<span class="fx-chip">${esc(b.currency)} ${fmtNum(b.ledger)}</span>`).join('')}</div>`
    : '';

  const kpi = `<div class="fx-kpi-row" style="padding-bottom:6px;">
    <div class="fx-kpi"><label>账面资金</label><b>${assets && assets.ok ? fmtNum(assets.ledger) : '—'}</b>
      <small>${assets && assets.ok ? '折合 ' + esc(assets.currency || 'HKD') : ''}</small></div>
    <div class="fx-kpi"><label>持仓市值</label><b>${fmtNum(mv)}</b><small>${rows.length} 只</small></div>
    <div class="fx-kpi"><label>当日盈亏</label><b class="${dirCls(sum.dayPnl)}">${sum.dayPnl == null ? '—' : sign(sum.dayPnl) + fmtNum(sum.dayPnl)}</b>
      <small>${!rows.length ? '空仓' : (sum.dayPct == null ? '缺昨收价' : sign(sum.dayPct) + fmtNum(sum.dayPct) + '%')}</small></div>
    <div class="fx-kpi"><label>浮动盈亏</label><b class="${dirCls(sum.pnl)}">${sum.pnl == null ? '—' : sign(sum.pnl) + fmtNum(sum.pnl)}</b>
      <small>成本口径</small></div>
  </div>${bdChips}`;

  let body;
  if (!h || !h.ok) {
    body = `<div class="fx-empty-cell">${h ? '持仓读取失败：' + esc(h.error || '接口无响应') : '读取中…'}</div>`;
  } else if (!rows.length) {
    body = '<div class="fx-empty-cell">该模拟账户空仓</div>';
  } else {
    body = `<div class="table-wrap" style="max-height:none;border:none;background:transparent;">
      <table class="fx-table"><thead>${posHeadHtml(rows)}</thead><tbody>${rows.map((r) => posRowHtml(r, multiCur)).join('')}</tbody></table>
    </div>`;
  }

  return `<div class="fx-sim-card${isCur ? ' cur' : ''}" style="margin-bottom:12px;">
    <div class="fx-sim-head">
      <b>${esc(sub.subAccountId)}</b>
      <span class="fx-sim-tag">模拟</span>
      ${isCur ? '<span class="fx-sim-tag muted">当前</span>' : ''}
      <span style="margin-left:auto;font-size:11.5px;color:var(--text3);">
        ${esc(sub.name || '—')}${sub.openDate ? ' · 开户 ' + esc(String(sub.openDate).slice(0, 10)) : ''}
      </span>
    </div>
    ${kpi}
    ${body}
  </div>`;
}

function renderSim() {
  const box = $('fxsim-body');
  const meta = $('fxsim-meta');
  if (!box) return;
  const d = S.sim.data;
  if (!d) { box.innerHTML = '<div class="fx-empty-cell">读取中…</div>'; return; }
  if (!d.ok) { box.innerHTML = `<div class="fx-empty-cell">读取失败：${esc(d.error || '接口无响应')}</div>`; return; }

  const sims = d.sim || [];
  const reals = d.real || [];
  if (meta) meta.textContent = `模拟子账户 ${sims.length} 个 · 真实账户 ${reals.length} 个（不在此页操作）`;

  const head = `<div class="fx-warn-box">
    <b>本页只观测，不下单。</b>后端在 <code>core/fx_client.py</code> 用白名单
    （<code>_ALLOWED</code>）把 <code>create_order</code> / <code>cancel_order</code> 等写接口全部拦死，
    真实账户不可能被这个页面动到。仿真页唯一能做的写操作是「新建模拟子账户」。
  </div>`;

  const toolbar = `<div class="fx-toolbar">
    <button class="btn-sm" id="fxsim-create">＋ 新建模拟子账户</button>
    <span class="fx-toolbar-hint">模拟盘由券商侧独立记账，与真实资金物理隔离</span>
  </div>`;

  const body = sims.length
    ? `<div class="fx-sim-grid">${sims.map((s, i) => simCard(s, i === 0 ? s.subAccountId : null)).join('')}</div>`
    : `<div class="fx-empty-cell" style="padding:6px 12px 16px;text-align:left;line-height:1.9;">
        还没有模拟子账户${d.known_ids && d.known_ids.length ? '（配置里记的 id 已不在券商账户列表里，可能被重置过）' : ''}。<br>
        星财富的模拟盘是<b>券商侧独立记账的模拟子账户</b>，和真实账户资金隔离：
        建完以后这一页会显示它的模拟资金、模拟持仓与开户日。<br>
        <span style="color:var(--text3);">点上方「＋ 新建模拟子账户」创建；建完 id 会写进
        <code>system/finacal/backend/data/fx_openapi.json</code> 的 <code>sim_account_ids</code>。</span>
      </div>`;

  const realBox = reals.length
    ? `<div class="fx-foot-note">
        <b>真实账户（只读展示，不提供任何操作入口）：</b><br>
        ${reals.map((r) => {
          const od = String(r.openDate || '').slice(0, 10);
          return `${esc(r.subAccountId)} · ${esc(r.name || '—')}${od ? ' · 开户 ' + od : ''}`;
        }).join('<br>')}
        <br>真实账户的持仓请看「星财富持仓」页。
      </div>`
    : '';

  box.innerHTML = head + toolbar + body + realBox;

  const cb = $('fxsim-create');
  if (cb) cb.addEventListener('click', createSim);
}

async function loadSimDetail(sims) {
  // 每个模拟账户 2 个请求（资金 120s 缓存 / 持仓 60s 缓存）
  const out = {};
  for (const s of sims) {
    const sid = s.subAccountId;
    const [a, h] = await Promise.all([
      jget(`/api/fx/assets?sub=${encodeURIComponent(sid)}`).catch((e) => ({ ok: false, error: e.message })),
      jget(`/api/fx/holdings?sub=${encodeURIComponent(sid)}`).catch((e) => ({ ok: false, error: e.message })),
    ]);
    out[sid] = { assets: a, holdings: h };
  }
  S.sim.detail = out;
}

async function loadSim(force) {
  if (S.sim.loading) return;
  if (force && Date.now() - S.sim.last < GUARD_MS) {
    showToast('刚刷新过，5 秒内不重复请求（保护限流）', 'info');
    return;
  }
  S.sim.loading = true;
  spin('fxsim-refresh', true);
  try {
    S.sim.data = await jget('/api/fx/sim');
    S.sim.last = Date.now();
    renderSim();
    if (S.sim.data.ok && (S.sim.data.sim || []).length) {
      await loadSimDetail(S.sim.data.sim);
      renderSim();
    }
    if (force && !S.sim.data.ok) showToast(S.sim.data.error || '读取失败', 'error');
  } catch (e) {
    S.sim.data = { ok: false, error: '请求失败：' + e.message };
    renderSim();
    if (force) showToast('仿真接口请求失败', 'error');
  } finally {
    S.sim.loading = false;
    spin('fxsim-refresh', false);
  }
}

async function createSim() {
  const have = (S.sim.data && S.sim.data.sim || []).length;
  const ok = window.confirm(
    `新建一个券商侧的「模拟」子账户？${have ? `\n\n注意：你已经有 ${have} 个模拟子账户了，再建会多出一个（各 100 万 HKD + 100 万 USD 初始资金）。` : ''}\n\n`
    + '· 只影响模拟盘，不会动用真实资金\n'
    + '· 建完会把 id 记进本地配置 data/fx_openapi.json\n'
    + '· 本工作台不下单，建了只用于观测',
  );
  if (!ok) return;
  const btn = $('fxsim-create');
  if (btn) { btn.disabled = true; btn.textContent = '创建中…'; }
  try {
    const r = await jpost('/api/fx/sim/create', {});
    if (!r.ok) { showToast(r.error || '创建失败', 'error'); }
    else { showToast(`已创建模拟子账户 ${r.subAccountId || ''}`, 'success'); S.sim.data = null; }
    await loadSim(false);
  } catch (e) {
    showToast('创建失败：' + e.message, 'error');
  } finally {
    if (btn) { btn.disabled = false; btn.textContent = '＋ 新建模拟子账户'; }
  }
}

export function initFxSimView() {
  if (!S.sim.inited) {
    S.sim.inited = true;
    const b = $('fxsim-refresh');
    if (b) b.addEventListener('click', () => loadSim(true));
  }
  loadSim(false);
}
// ══════════════════════════════════════════════════════════
// 收益（卡片骨架对齐东财收益页：账户总览 / 当日收益贡献 / 币种分布）
//
// 券商资金汇总接口**不给区间收益**（没有「本月收益/年收益」这种字段），
// 所以这一页不做「收益趋势 / 月度与年度」—— 宁可少两块，也不拿当日盈亏去凑
// 一条月度曲线。
//   当日盈亏 = (现价 − 上一交易日收盘 closePrice) × 持仓   ← 逐票从持仓推
//   浮动盈亏 = (现价 − 成本价) × 持仓
//   折 HKD   = 原币金额 × breakdown[].fxRateToHKD（券商给的汇率，唯一来源）
// 任一票缺昨收价 / 缺汇率 → 那个合计直接显示 —，不拿「部分之和」冒充总额。
// ══════════════════════════════════════════════════════════

function rateMap(d) {
  const m = { HKD: 1 };
  for (const b of ((d && d.assets && d.assets.breakdown) || [])) {
    const c = String(b.currency || '').toUpperCase();
    const r = Number(b.fxToHKD);
    if (c && isFinite(r) && r) m[c] = r;
  }
  // 离岸/在岸人民币互兜底（券商给哪个用哪个，两者对本页展示差异可忽略）
  if (!m.CNY && m.CNH) m.CNY = m.CNH;
  if (!m.CNH && m.CNY) m.CNH = m.CNY;
  return m;
}

function toHkd(v, cur, rmap) {
  if (v === null || v === undefined) return null;
  const n = Number(v);
  if (!isFinite(n)) return null;
  const r = rmap[String(cur || 'HKD').toUpperCase()];
  return r ? n * r : null;
}

const sgn = (v, d) => (v === null || v === undefined ? '—' : sign(v) + fmtNum(v, d));

function profitKpiHtml(d) {
  const t = d.total || {};
  const p = d.pnl || {};
  const rmap = rateMap(d);
  const rows = ((d.holdings || {}).holdings) || [];

  // 折 HKD 的当日盈亏：逐票换算再相加。缺价/缺汇率 → 不合计
  let dayHkd = 0;
  let dayOk = rows.length > 0;
  let missPrice = 0;
  const missRate = [];
  for (const h of rows) {
    if (h.dayPnl === null || h.dayPnl === undefined) { missPrice += 1; dayOk = false; continue; }
    const v = toHkd(h.dayPnl, h.currency, rmap);
    if (v === null) {
      const c = String(h.currency || '').toUpperCase();
      if (!missRate.includes(c)) missRate.push(c);
      dayOk = false;
      continue;
    }
    dayHkd += v;
  }
  const mktHkd = t.mktHkd;
  // 分母 = 昨日市值折 HKD = 今日市值 − 当日盈亏
  const dayPctHkd = (dayOk && mktHkd != null && (mktHkd - dayHkd))
    ? (dayHkd / (mktHkd - dayHkd)) * 100 : null;

  // 浮盈折 HKD（同一套口径）
  let floatHkd = 0;
  let floatOk = rows.length > 0;
  for (const h of rows) {
    if (h.pnl === null || h.pnl === undefined) { floatOk = false; break; }
    const v = toHkd(h.pnl, h.currency, rmap);
    if (v === null) { floatOk = false; break; }
    floatHkd += v;
  }

  const dayCls = dirCls(dayOk ? dayHkd : null);
  const floatCls = dirCls(floatOk ? floatHkd : null);
  const rateBits = [];
  if (t.rates && t.rates.USDHKD) rateBits.push('USD/HKD ' + Number(t.rates.USDHKD).toFixed(4));
  if (t.rates && t.rates.CNYHKD) rateBits.push('CNY/HKD ' + Number(t.rates.CNYHKD).toFixed(4));

  const daySmall = dayOk
    ? (dayPctHkd == null ? '按昨收市值口径' : sgn(dayPctHkd) + '%')
    : (missPrice ? missPrice + ' 只缺昨收价' : (missRate.length ? missRate.join('/') + ' 缺汇率' : '暂无持仓'));
  const floatSmall = floatOk ? '成本口径 · 不含费用' : '缺成本价，不合计';

  return [
    '<div class="fx-kpi"><label>总资产（折 HKD）</label><b>' + fmtNum(t.hkd) + '</b>'
      + '<small>' + (esc((d.assets || {}).accountName || '') || '现金 + 持仓') + '</small></div>',
    '<div class="fx-kpi"><label>等值 USD</label><b>' + fmtNum(t.usd) + '</b>'
      + '<small>' + esc(rateBits[0] || '缺 USD 汇率') + '</small></div>',
    '<div class="fx-kpi"><label>等值 CNY</label><b>' + fmtNum(t.cny) + '</b>'
      + '<small>' + esc(rateBits[1] || '缺 CNY 汇率') + '</small></div>',
    '<div class="fx-kpi"><label>当日盈亏（折 HKD）</label><b class="' + dayCls + '">'
      + (dayOk ? sgn(dayHkd) : '—') + '</b><small>' + esc(daySmall) + '</small></div>',
    '<div class="fx-kpi"><label>持仓浮盈（折 HKD）</label><b class="' + floatCls + '">'
      + (floatOk ? sgn(floatHkd) : '—') + '</b><small>' + esc(floatSmall) + '</small></div>',
    '<div class="fx-kpi"><label>持仓市值（折 HKD）</label><b>' + fmtNum(mktHkd) + '</b>'
      + '<small>' + rows.length + ' 只 · ' + esc((p.currencies || []).join(' / ') || '—') + '</small></div>',
    '<div class="fx-kpi"><label>现金（折 HKD）</label><b>' + fmtNum(t.cashHkd) + '</b>'
      + '<small>券商 ledgerBalance</small></div>',
  ].join('');
}

function profitContribHtml(d) {
  const rmap = rateMap(d);
  const rows = (((d.holdings || {}).holdings) || []).slice();
  if (!rows.length) return '<tr><td colspan="9" class="fx-empty-cell">当前账户无持仓（空仓）</td></tr>';

  // 先算每票折 HKD 当日盈亏，再排序 —— 排序依据和「贡献占比」必须是同一个数
  let sum = 0;
  let ok = rows.length > 0;
  for (const r of rows) {
    r._dayHkd = toHkd(r.dayPnl, r.currency, rmap);
    if (r._dayHkd === null) ok = false;
    else sum += r._dayHkd;
  }
  rows.sort((a, b) => {
    if (a._dayHkd === null && b._dayHkd === null) return 0;
    if (a._dayHkd === null) return 1;
    if (b._dayHkd === null) return -1;
    return b._dayHkd - a._dayHkd;
  });

  return rows.map((r) => {
    const cur = String(r.currency || '').toUpperCase();
    const dc = dirCls(r.dayPnl);
    const fc = dirCls(r.pnl);
    const share = (ok && sum) ? (r._dayHkd / sum) * 100 : null;
    const shareTxt = share === null ? '—' : (share >= 0 ? '+' : '') + share.toFixed(1) + '%';
    const dp = Number(r.price) < 10 ? 4 : 2;
    return '<tr>'
      + '<td class="name" title="' + esc(r.code || '') + '">' + esc(r.name || r.code || '—')
      + ' <span style="color:var(--text3);font-size:11px;">' + esc(r.code || '') + '</span></td>'
      + '<td>' + esc(cur || '—') + '</td>'
      + '<td class="num">' + fmtNum(r.qty, 0) + '</td>'
      + '<td class="num">' + fmtNum(r.mktValue, dp) + '</td>'
      + '<td class="num ' + dc + '">' + sgn(r.dayPnl, dp) + '</td>'
      + '<td class="num ' + dc + '">' + (r.dayPct == null ? '—' : sign(r.dayPct) + fmtNum(r.dayPct) + '%') + '</td>'
      + '<td class="num ' + dirCls(r._dayHkd) + '">' + (r._dayHkd === null ? '—' : sgn(r._dayHkd)) + '</td>'
      + '<td class="num ' + dirCls(share) + '">' + shareTxt + '</td>'
      + '<td class="num ' + fc + '">' + sgn(r.pnl, dp) + '</td>'
      + '</tr>';
  }).join('');
}

function profitCurHtml(d) {
  const rmap = rateMap(d);
  const bd = ((d.assets || {}).breakdown) || [];
  if (!bd.length) return { html: '<tr><td colspan="6" class="fx-empty-cell">无币种明细</td></tr>', totalHkd: null };
  const rows = bd.map((b) => {
    const cur = String(b.currency || '').toUpperCase();
    return { cur, ledger: b.ledger, power: b.power, rate: rmap[cur], hkd: toHkd(b.ledger, cur, rmap) };
  });
  const totalHkd = rows.every((r) => r.hkd !== null)
    ? rows.reduce((s, r) => s + r.hkd, 0) : null;
  const html = rows.map((r) => '<tr>'
      + '<td class="code">' + esc(r.cur || '—') + '</td>'
      + '<td class="num">' + fmtNum(r.ledger) + '</td>'
      + '<td class="num">' + fmtNum(r.power) + '</td>'
      + '<td class="num">' + (r.rate ? Number(r.rate).toFixed(4) : '—') + '</td>'
      + '<td class="num">' + fmtNum(r.hkd) + '</td>'
      + '<td class="num">' + ((totalHkd && r.hkd !== null) ? (r.hkd / totalHkd * 100).toFixed(1) + '%' : '—') + '</td>'
      + '</tr>').join('');
  return { html: html, totalHkd: totalHkd };
}

function renderProfit() {
  const kpi = $('fxprofit-kpi');
  const note = $('fxprofit-note');
  const tb = $('fxprofit-contrib-tbody');
  const meta = $('fxprofit-contrib-meta');
  const curTb = $('fxprofit-cur-tbody');
  const curNote = $('fxprofit-cur-note');
  if (!tb) return;

  const d = S.profit.data;
  if (!d) {
    if (kpi) kpi.innerHTML = '';
    tb.innerHTML = '<tr><td colspan="9" class="fx-empty-cell">读取中…</td></tr>';
    if (curTb) curTb.innerHTML = '<tr><td colspan="6" class="fx-empty-cell">读取中…</td></tr>';
    return;
  }

  // ok 口径：资金通了才谈总资产；持仓单独判（持仓挂了只是没有收益，不该整页空白）
  const assets = d.assets || {};
  const hold = d.holdings || {};
  if (!assets.ok) {
    if (kpi) kpi.innerHTML = '';
    const msg = esc(assets.error || d.error || '接口无响应');
    tb.innerHTML = '<tr><td colspan="9" class="fx-empty-cell">资金汇总读取失败：' + msg + '</td></tr>';
    if (curTb) curTb.innerHTML = '<tr><td colspan="6" class="fx-empty-cell">资金汇总读取失败</td></tr>';
    if (note) note.textContent = '星财智接入异常 · 凭证 C:/Users/<user>\\.secrets\\fosunxcz-openapi';
    if (curNote) curNote.textContent = '';
    return;
  }

  if (kpi) kpi.innerHTML = profitKpiHtml(d);

  if (!hold.ok) {
    tb.innerHTML = '<tr><td colspan="9" class="fx-empty-cell">持仓读取失败：'
      + esc(hold.error || '接口无响应') + '</td></tr>';
  } else {
    tb.innerHTML = profitContribHtml(d);
  }

  if (meta) {
    const parts = ['官方 OpenAPI', '只读'];
    if (hold._stale) parts.push('持仓陈旧');
    if (hold.sum && hold.sum.currencies && hold.sum.currencies.length > 1) {
      parts.push(hold.sum.currencies.join(' / ') + ' 混币种，已折 HKD');
    }
    meta.textContent = parts.join(' · ');
  }

  // 币种分布
  if (curTb) {
    const r = profitCurHtml(d);
    curTb.innerHTML = r.html;
    if (curNote) {
      const bits = [];
      if (r.totalHkd != null) bits.push('现金合计折 HKD ' + fmtNum(r.totalHkd));
      if (assets.ledger != null) {
        bits.push('券商 ledgerBalance ' + fmtNum(assets.ledger) + ' (' + esc(assets.currency || 'HKD') + ')');
        // 自己加出来的现金合计和券商给的总数对不上 → 明说，别假装一致
        if (r.totalHkd != null && Math.abs(r.totalHkd - assets.ledger) > 1) {
          bits.push('⚠ 两者不一致，券商汇总可能按交易日折算');
        }
      }
      // 持仓按币种拆（原币），让「为什么总资产要折 HKD」一眼可见
      const byCur = {};
      for (const h of (hold.holdings || [])) {
        const c = String(h.currency || '').toUpperCase() || '—';
        if (h.mktValue == null) continue;
        byCur[c] = (byCur[c] || 0) + Number(h.mktValue);
      }
      const mvBits = Object.keys(byCur).map((c) => c + ' ' + fmtNum(byCur[c]));
      if (mvBits.length) bits.push('持仓市值（原币）：' + mvBits.join(' / '));
      curNote.textContent = bits.join(' · ');
    }
  }

  // 页脚：说清口径 + 数据时间
  if (note) {
    const t = d.total || {};
    const bits = [];
    if (assets._ts) bits.push('资金汇总 ' + String(assets._ts).replace('T', ' '));
    if (hold._ts) bits.push('持仓 ' + String(hold._ts).replace('T', ' '));
    bits.push('当日盈亏 = (现价 − 昨收) × 持仓，未扣佣金/平台费');
    bits.push('区间收益（本月/本年）券商接口不给，本页不展示');
    if (t.partial && (t.missing || []).length) {
      bits.push('⚠ ' + t.missing.join(' / ') + ' 缺汇率，该币种持仓未计入总资产');
    }
    if (assets.frozen != null && Number(assets.frozen)) bits.push('冻结 ' + fmtNum(assets.frozen));
    note.textContent = bits.join(' · ');
  }
}

async function loadProfit(force) {
  if (S.profit.loading) return;
  if (force && Date.now() - S.profit.last < GUARD_MS) {
    showToast('刚刷新过，5 秒内不重复请求（保护限流）', 'info');
    return;
  }
  S.profit.loading = true;
  spin('fxprofit-refresh', true);
  try {
    S.profit.data = await jget('/api/fx/summary' + (force ? '?force=1' : ''));
    S.profit.last = Date.now();
    renderProfit();
    if (force && !(S.profit.data.assets || {}).ok) {
      showToast((S.profit.data.assets || {}).error || '星财智读取失败', 'error');
    }
  } catch (e) {
    S.profit.data = { ok: false, assets: { ok: false, error: '请求失败：' + e.message } };
    renderProfit();
    if (force) showToast('星财富收益接口请求失败', 'error');
  } finally {
    S.profit.loading = false;
    spin('fxprofit-refresh', false);
  }
}

export function initFxProfitView() {
  if (!S.profit.inited) {
    S.profit.inited = true;
    const b = $('fxprofit-refresh');
    if (b) b.addEventListener('click', () => loadProfit(true));
  }
  loadProfit(false);
}
