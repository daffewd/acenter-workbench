// 星财智（复星财富 fosunxcz）OpenAPI —— 账号页只读卡片轮播
//
// 频率控制说明（重要）：
//   轮播完全是**前端本地切换**，每 6 秒移动一次卡片，不产生任何网络请求。
//   真正的数据请求只有两种：
//     1) 进入账号页时拉一次
//     2) 之后每 60 秒拉一次（且只在页面可见、视图激活时）
//   配合后端缓存（行情 30s / 资金 120s）与 90 次/分客户端限流，
//   稳态下约 1~2 次/分钟，远低于星财智 240 次/分（行情）、60 次/分（交易类）的限制。

import { showToast } from './utils.js';

const ROTATE_MS = 6000;
const POLL_MS = 60000;

const S = {
  data: null,
  idx: 0,
  rotTimer: null,
  pollTimer: null,
  loading: false,
  inited: false,
  lastLoad: 0,
  paused: false,
};

const $ = (id) => document.getElementById(id);

export function fmtNum(v, d = 2) {
  if (v === null || v === undefined || v === '') return '—';
  const n = Number(v);
  if (!isFinite(n)) return '—';
  return n.toLocaleString('zh-CN', { minimumFractionDigits: d, maximumFractionDigits: d });
}

export function fmtBig(v) {
  if (v === null || v === undefined) return '—';
  const n = Number(v);
  if (!isFinite(n)) return '—';
  if (Math.abs(n) >= 1e8) return (n / 1e8).toFixed(2) + '亿';
  if (Math.abs(n) >= 1e4) return (n / 1e4).toFixed(2) + '万';
  return n.toFixed(0);
}

// 行情时间：qtDate=YYYYMMDD，qtTime 位数不固定
//   港股 8 位 HHMMSSss（16080813 → 16:08）
//   美股 9 位 HHMMSSmmm（110715765 → 11:07）
export function fmtQt(d, t) {
  let ds = String(d || '').trim();
  if (/^\d{8}$/.test(ds)) ds = `${ds.slice(0, 4)}-${ds.slice(4, 6)}-${ds.slice(6, 8)}`;
  let ts = String(t || '').trim();
  if (/^\d{6,9}$/.test(ts)) ts = `${ts.slice(0, 2)}:${ts.slice(2, 4)}`;
  return [ds, ts].filter(Boolean).join(' ');
}

export function dirCls(v) {
  const n = Number(v);
  if (!isFinite(n) || n === 0) return '';
  return n > 0 ? 'up' : 'down';   // 涨红跌绿
}

function esc(s) {
  return String(s == null ? '' : s).replace(/[&<>"']/g, (c) => (
    { '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]
  ));
}

// ── 卡片构建 ────────────────────────────────────────────────
// 带符号金额：+10.90 / -28.65（涨红跌绿由 dirCls 给 class）
function signedNum(v, d = 2) {
  if (v === null || v === undefined) return '—';
  const n = Number(v);
  if (!isFinite(n)) return '—';
  return (n > 0 ? '+' : '') + n.toLocaleString('zh-CN',
    { minimumFractionDigits: d, maximumFractionDigits: d });
}

function cardAccount(a, p) {
  p = p || {};
  // 持仓是原币种报价，p.currencies 由后端汇总。多币种时金额直接相加没有意义，
  // 只能标出来，不能当「合计」糊过去。
  const curs = p.currencies || [];
  const cur0 = curs[0] || '';
  // 🔴 多币种（港股 HKD + 美股 USD）时后端是把原币金额直接相加的，没有折算，
  // 这种「合计」是错的 → 一律不显示金额，只留币种警告，绝不拿它冒充收益。
  const canSum = !p.multiCurrency;
  const curTag = cur0 && canSum ? ` <em class="fx-cur">${esc(cur0)}</em>` : '';
  const dayCls = dirCls(p.dayPnl);
  const dayCell = (p.ok && canSum && p.dayPnl != null)
    ? `<b class="${dayCls}">${signedNum(p.dayPnl)}${curTag}`
      + (p.dayPct != null ? ` <em class="${dayCls}">${signedNum(p.dayPct)}%</em>` : '')
      + '</b>'
    : '<b>—</b>';
  const pnlCell = (p.ok && canSum && p.floatPnl != null)
    ? `<b class="${dirCls(p.floatPnl)}">${signedNum(p.floatPnl)}${curTag}</b>`
    : '<b>—</b>';
  const mvCell = (p.ok && canSum && p.mktValue != null)
    ? `<b>${fmtNum(p.mktValue)}${curTag}</b>` : '<b>—</b>';

  const bd = (a.breakdown || []).slice(0, 3).map((b) =>
    `<span class="fx-chip">${esc(b.currency)} ${fmtNum(b.ledger)}</span>`).join('');
  const chips = [
    bd || '<span class="fx-chip fx-chip-dim">单币种</span>',
    p.ok ? `<span class="fx-chip">持仓 ${p.count || 0} 只${cur0 && canSum ? ' · ' + esc(cur0) : ''}</span>` : '',
    p.multiCurrency && curs.length
      ? `<span class="fx-chip fx-chip-warn">${esc(curs.join(' / '))} 未折算，收益不合计</span>` : '',
    a.frozen != null ? `<span class="fx-chip">冻结 ${fmtNum(a.frozen)}</span>` : '',
    a.excessLiquidity != null ? `<span class="fx-chip">流动性 ${fmtNum(a.excessLiquidity)}</span>` : '',
  ].filter(Boolean).join('');

  return `
  <div class="fx-card fx-card-acct" data-kind="acct">
    <div class="fx-card-top">
      <span class="fx-card-title">账户资金</span>
      <span class="fx-card-code">${esc(a.subAccountId || '')}${a.accountName ? ' · ' + esc(a.accountName) : ''}</span>
    </div>
    <div class="fx-card-main">
      <span class="fx-big">${fmtNum(a.ledger)}</span>
      <span class="fx-unit">${esc(a.currency || 'HKD')}</span>
    </div>
    <div class="fx-card-grid">
      <div><label>当日盈亏</label>${dayCell}</div>
      <div><label>持仓浮盈</label>${pnlCell}</div>
      <div><label>持仓市值</label>${mvCell}</div>
      <div><label>现金购买力</label><b>${fmtNum(a.cashPower)}</b></div>
    </div>
    <div class="fx-chips">${chips}</div>
  </div>`;
}

// 总资产卡：像券商手机 App 首页那样，一个 HKD 总价 + 等值 USD / CNY
function cardTotal(t, a) {
  t = t || {};
  a = a || {};
  const rateBits = [];
  const r = t.rates || {};
  if (r.USDHKD) rateBits.push(`USD/HKD ${Number(r.USDHKD).toFixed(4)}`);
  if (r.CNYHKD) rateBits.push(`CNY/HKD ${Number(r.CNYHKD).toFixed(4)}`);
  const chips = [
    `<span class="fx-chip">现金 ${fmtNum(t.cashHkd)} HKD</span>`,
    `<span class="fx-chip">持仓 ${fmtNum(t.mktHkd)} HKD</span>`,
    rateBits.length ? `<span class="fx-chip fx-chip-dim">${esc(rateBits.join(' · '))}</span>` : '',
    t.partial && (t.missing || []).length
      ? `<span class="fx-chip fx-chip-warn">${esc((t.missing || []).join(' / '))} 缺汇率，未计入</span>` : '',
    '<span class="fx-chip fx-chip-dim">点开看明细</span>',
  ].filter(Boolean).join('');
  return `
  <div class="fx-card fx-card-acct fx-card-total" data-kind="total">
    <div class="fx-card-top">
      <span class="fx-card-title">总资产（折 HKD）</span>
      <span class="fx-card-code">${esc(a.subAccountId || '')}${a.accountName ? ' · ' + esc(a.accountName) : ''}</span>
    </div>
    <div class="fx-card-main">
      <span class="fx-big">${fmtNum(t.hkd)}</span>
      <span class="fx-unit">HKD</span>
    </div>
    <div class="fx-card-grid">
      <div><label>等值 USD</label><b>${fmtNum(t.usd)}</b></div>
      <div><label>等值 CNY</label><b>${fmtNum(t.cny)}</b></div>
      <div><label>现金</label><b>${fmtNum(t.cashHkd)}</b></div>
      <div><label>持仓市值</label><b>${fmtNum(t.mktHkd)}</b></div>
    </div>
    <div class="fx-chips">${chips}</div>
  </div>`;
}

function cardQuote(q, i) {
  const cls = dirCls(q.chgPct);
  const sign = Number(q.chgPct) > 0 ? '+' : '';
  return `
  <div class="fx-card" data-kind="quote" data-i="${i}">
    <div class="fx-card-top">
      <span class="fx-card-title">${esc(q.name || q.code)}</span>
      <span class="fx-card-code">${esc(q.code || '')} · ${esc(q.currency || '')}</span>
    </div>
    <div class="fx-card-main">
      <span class="fx-big ${cls}">${fmtNum(q.price, q.price < 10 ? 4 : 2)}</span>
      <span class="fx-chg ${cls}">${sign}${fmtNum(q.chgPct)}%
        <em>${sign}${fmtNum(q.chgVal)}</em></span>
    </div>
    <div class="fx-card-grid">
      <div><label>今开</label><b>${fmtNum(q.open)}</b></div>
      <div><label>最高</label><b class="up">${fmtNum(q.high)}</b></div>
      <div><label>最低</label><b class="down">${fmtNum(q.low)}</b></div>
      <div><label>成交额</label><b>${fmtBig(q.turnover)}</b></div>
    </div>
    <div class="fx-chips">
      <span class="fx-chip">昨收 ${fmtNum(q.pClose)}</span>
      <span class="fx-chip">量 ${fmtBig(q.vol)}</span>
      <span class="fx-chip">${esc(fmtQt(q.qtDate, q.qtTime))}</span>
      ${q.delay ? '<span class="fx-chip fx-chip-warn">延时</span>' : ''}
    </div>
  </div>`;
}

function cardEmpty(msg) {
  return `
  <div class="fx-card fx-card-empty">
    <div class="fx-empty-title">星财智数据暂不可用</div>
    <div class="fx-empty-msg">${esc(msg || '未知错误')}</div>
    <div class="fx-empty-hint">只读接入 · 凭证在 C:/Users/<user>\\.secrets\\fosunxcz-openapi</div>
  </div>`;
}

// ── 渲染 ────────────────────────────────────────────────────
function render() {
  const track = $('fx-track');
  const dots = $('fx-dots');
  if (!track) return;

  const d = S.data;
  let cards = [];
  if (!d) {
    cards = ['<div class="fx-card fx-card-empty"><div class="fx-empty-title">读取中…</div></div>'];
  } else if (!d.ok && !(d.quotes || []).length) {
    const msg = (d.assets && d.assets.error) || d.error || d.quotes_error || '接口无响应';
    cards = [cardEmpty(msg)];
  } else {
    if (d.total && d.total.ok) cards.push(cardTotal(d.total, d.assets));
    if (d.assets && d.assets.ok) cards.push(cardAccount(d.assets, d.pnl));
    (d.quotes || []).forEach((q, i) => cards.push(cardQuote(q, i)));
    if (!cards.length) cards = [cardEmpty('没有可展示的标的')];
  }

  track.innerHTML = cards.join('');
  track.style.transform = 'translateX(0)';
  S.idx = 0;
  bindCardClicks();

  if (dots) {
    dots.innerHTML = cards.length > 1
      ? cards.map((_, i) => `<button class="fx-dot${i === 0 ? ' on' : ''}" data-i="${i}" aria-label="第${i + 1}张"></button>`).join('')
      : '';
  }
  updateMeta();
  startRotate();
}

function updateMeta() {
  const meta = $('fx-meta');
  if (!meta) return;
  const d = S.data;
  if (!d) { meta.textContent = '只读接入 · 读取中…'; return; }
  const m = d.meta || {};
  const age = d.assets && d.assets._cache_age;
  const parts = ['只读'];
  if (age !== undefined && age !== null) parts.push(age > 0.5 ? `缓存 ${Math.round(age)}s` : '实时');
  if (m.calls_last_min !== undefined) parts.push(`${m.calls_last_min}/${m.rate_limit_per_min}/分`);
  if (d.assets && d.assets._stale) parts.push('数据陈旧');
  parts.push(`${d.quotes ? d.quotes.length : 0} 只`);
  meta.textContent = parts.join(' · ');
}

// ── 详情弹层（点卡片看明细）─────────────────────────────────
function _cell(v, cls) {
  return `<td class="${cls || ''}">${v}</td>`;
}

function accountDetail(a, p, t, h) {
  const sign2 = (v) => (v === null || v === undefined ? '—' : signedNum(v));
  const cls2 = (v) => dirCls(v);

  const bdRows = (a.breakdown || []).map((b) => {
    const hkd = (b.ledger != null && b.fxToHKD) ? b.ledger * Number(b.fxToHKD) : null;
    return `<tr>${_cell(esc(b.currency))}${_cell(fmtNum(b.ledger), 'num')}`
      + `${_cell(fmtNum(b.power), 'num')}`
      + `${_cell(b.fxToHKD ? Number(b.fxToHKD).toFixed(4) : '—', 'num')}`
      + `${_cell(fmtNum(hkd), 'num')}</tr>`;
  }).join('') || `<tr><td colspan="5" class="dim">无币种明细</td></tr>`;

  const hs = (h.holdings || []);
  const holdRows = hs.map((x) => {
    const cur = x.currency ? ` <i class="fx-cur">${esc(x.currency)}</i>` : '';
    return `<tr>`
      + _cell(`<b>${esc(x.name || x.code || '')}</b><br><span class="dim">${esc(x.code || '')}</span>`)
      + _cell(fmtNum(x.qty, Number.isInteger(x.qty) ? 0 : 2), 'num')
      + _cell(fmtNum(x.avgCost, 2), 'num')
      + _cell(fmtNum(x.price, 2), 'num')
      + _cell(fmtNum(x.closePrice, 2), 'num')
      + _cell(fmtNum(x.mktValue) + cur, 'num')
      + _cell(`${sign2(x.pnl)}${x.pnlPct != null ? `<br><span class="${cls2(x.pnl)}">${sign2(x.pnlPct)}%</span>` : ''}`, `num ${cls2(x.pnl)}`)
      + _cell(`${sign2(x.dayPnl)}${x.dayPct != null ? `<br><span class="${cls2(x.dayPnl)}">${sign2(x.dayPct)}%</span>` : ''}`, `num ${cls2(x.dayPnl)}`)
      + `</tr>`;
  }).join('') || `<tr><td colspan="8" class="dim">当前空仓</td></tr>`;

  const pct = (v) => (v == null ? '—' : `${signedNum(v)}%`);
  return `
  <div class="fx-dt-sum">
    <div><label>总资产（折 HKD）</label><b>${fmtNum(t.hkd)}</b></div>
    <div><label>等值 USD</label><b>${fmtNum(t.usd)}</b></div>
    <div><label>等值 CNY</label><b>${fmtNum(t.cny)}</b></div>
    <div><label>账户资金</label><b>${fmtNum(a.ledger)} <i class="fx-cur">${esc(a.currency || '')}</i></b></div>
    <div><label>当日盈亏</label><b class="${cls2(p.dayPnl)}">${sign2(p.dayPnl)}${p.dayPct != null ? ` (${pct(p.dayPct)})` : ''}</b></div>
    <div><label>持仓浮盈</label><b class="${cls2(p.floatPnl)}">${sign2(p.floatPnl)}</b></div>
  </div>
  <h4 class="fx-dt-h">币种明细</h4>
  <table class="fx-dt">
    <thead><tr><th>币种</th><th class="num">余额</th><th class="num">可买力</th>
      <th class="num">折 HKD 汇率</th><th class="num">折 HKD</th></tr></thead>
    <tbody>${bdRows}</tbody>
  </table>
  <h4 class="fx-dt-h">持仓 ${hs.length} 只${p.currencies && p.currencies.length ? `（${esc(p.currencies.join(' / '))}）` : ''}</h4>
  <table class="fx-dt">
    <thead><tr><th>标的</th><th class="num">数量</th><th class="num">成本</th>
      <th class="num">现价</th><th class="num">昨收</th><th class="num">市值</th>
      <th class="num">浮动盈亏</th><th class="num">当日盈亏</th></tr></thead>
    <tbody>${holdRows}</tbody>
  </table>
  <p class="fx-dt-note">
    当日盈亏 = (现价 − 上一交易日收盘价) × 数量；浮动盈亏 = (现价 − 成本价) × 数量。
    券商资金汇总不返回任何收益字段，两者都是本地按持仓推算，不含已实现盈亏。
    ${t.partial ? `<br><b>注意</b>：${esc((t.missing || []).join(' / '))} 缺折算汇率，总资产未计入这部分持仓。` : ''}
    ${a._stale ? '<br><b>注意</b>：资金数据为上次成功读取的旧值（本次请求失败）。' : ''}
  </p>`;
}

function quoteDetail(q) {
  const cls = dirCls(q.chgPct);
  const sign = Number(q.chgPct) > 0 ? '+' : '';
  const row = (k, v, c) => `<div><label>${k}</label><b class="${c || ''}">${v}</b></div>`;
  return `
  <div class="fx-card-main" style="margin-bottom:14px;">
    <span class="fx-big ${cls}">${fmtNum(q.price, q.price < 10 ? 4 : 2)}</span>
    <span class="fx-chg ${cls}">${sign}${fmtNum(q.chgPct)}%<em>${sign}${fmtNum(q.chgVal)}</em></span>
    <span class="fx-unit">${esc(q.currency || '')}</span>
  </div>
  <div class="fx-dt-sum fx-dt-sum-4">
    ${row('今开', fmtNum(q.open))}${row('最高', fmtNum(q.high), 'up')}
    ${row('最低', fmtNum(q.low), 'down')}${row('昨收', fmtNum(q.pClose))}
    ${row('成交量', fmtBig(q.vol))}${row('成交额', fmtBig(q.turnover))}
    ${row('最小交易单位', q.minTradeUnit != null ? q.minTradeUnit : '—')}
    ${row('行情时间', esc(fmtQt(q.qtDate, q.qtTime)))}
  </div>
  <p class="fx-dt-note">
    ${esc(q.code || '')} · ${esc(q.mkt || '')} · ${esc(q.currency || '')}
    ${q.delay ? '<br><b>延时行情</b>：该标的不是实时报价，仅供参考。' : ''}
    ${q.tradeStatus != null && Number(q.tradeStatus) !== 0
      ? `<br>交易状态码：${esc(q.tradeStatus)}（非 0，可能停牌/竞价/未开盘）` : ''}
  </p>`;
}

function openFxDetail(kind, i) {
  const mask = $('fx-modal');
  const body = $('fx-modal-body');
  const title = $('fx-modal-title');
  if (!mask || !body) return;
  const d = S.data || {};
  let html = '';
  let t = '星财智';
  if (kind === 'quote') {
    const q = (d.quotes || [])[i];
    if (!q) return;
    t = `${q.name || q.code} · ${q.code || ''}`;
    html = quoteDetail(q);
  } else if (kind === 'total' || kind === 'acct') {
    t = kind === 'total' ? '总资产明细' : '账户资金明细';
    html = accountDetail(d.assets || {}, d.pnl || {}, d.total || {}, d.holdings || {});
  } else {
    return;
  }
  if (title) title.textContent = t;
  body.innerHTML = html;
  mask.style.display = 'flex';
  S.paused = true;              // 看详情时别让轮播把卡片转走
}

function closeFxModal() {
  const mask = $('fx-modal');
  if (mask) mask.style.display = 'none';
  S.paused = false;
}

function bindCardClicks() {
  const track = $('fx-track');
  if (!track || track.dataset.clickBound === '1') return;
  track.dataset.clickBound = '1';
  track.addEventListener('click', (e) => {
    const card = e.target.closest('.fx-card');
    if (!card || !card.dataset.kind) return;
    openFxDetail(card.dataset.kind, Number(card.dataset.i == null ? -1 : card.dataset.i));
  });
}

// ── 轮播 ────────────────────────────────────────────────────
function goTo(i) {
  const track = $('fx-track');
  const dots = $('fx-dots');
  if (!track) return;
  const n = track.children.length;
  if (!n) return;
  S.idx = ((i % n) + n) % n;
  track.style.transform = `translateX(-${S.idx * 100}%)`;
  if (dots) {
    [...dots.children].forEach((d, k) => d.classList.toggle('on', k === S.idx));
  }
}

function startRotate() {
  stopRotate();
  const track = $('fx-track');
  if (!track || track.children.length < 2) return;
  S.rotTimer = setInterval(() => {
    if (S.paused || document.hidden) return;
    goTo(S.idx + 1);
  }, ROTATE_MS);
}

function stopRotate() {
  if (S.rotTimer) { clearInterval(S.rotTimer); S.rotTimer = null; }
}

// ── 取数 ────────────────────────────────────────────────────
async function load(force = false) {
  if (S.loading) return;
  S.loading = true;
  const btn = $('fx-refresh');
  if (btn) { btn.disabled = true; btn.textContent = '读取中'; }
  try {
    const r = await fetch(`/api/fx/summary${force ? '?force=1' : ''}`, { cache: 'no-store' });
    const j = await r.json();
    S.data = j;
    S.lastLoad = Date.now();
    render();
    if (!j.ok && force) {
      showToast((j.assets && j.assets.error) || j.error || '星财智读取失败', 'error');
    }
  } catch (e) {
    S.data = { ok: false, error: '请求失败：' + e.message };
    render();
    if (force) showToast('星财智接口请求失败', 'error');
  } finally {
    S.loading = false;
    if (btn) { btn.disabled = false; btn.textContent = '刷新'; }
  }
}

function startPoll() {
  if (S.pollTimer) return;
  S.pollTimer = setInterval(() => {
    if (document.hidden) return;
    const view = $('view-qmtaccount');
    if (view && view.style.display === 'none') return;
    load(false);
  }, POLL_MS);
}

export function initFxView() {
  if (!S.inited) {
    S.inited = true;

    const dots = $('fx-dots');
    if (dots) {
      dots.addEventListener('click', (e) => {
        const b = e.target.closest('.fx-dot');
        if (b) { goTo(Number(b.dataset.i)); startRotate(); }
      });
    }

    const wrap = $('fx-carousel');
    if (wrap) {
      wrap.addEventListener('mouseenter', () => { S.paused = true; });
      wrap.addEventListener('mouseleave', () => { S.paused = false; });
    }

    const btn = $('fx-refresh');
    if (btn) {
      btn.addEventListener('click', () => {
        if (Date.now() - S.lastLoad < 5000) {
          showToast('刚刷新过，5 秒内不重复请求（保护限流）', 'info');
          return;
        }
        load(true);
      });
    }

    // 详情弹层：关闭按钮 / 点遮罩 / Esc 三种关法
    const mClose = $('fx-modal-close');
    if (mClose) mClose.addEventListener('click', closeFxModal);
    const mask = $('fx-modal');
    if (mask) {
      mask.addEventListener('click', (e) => { if (e.target === mask) closeFxModal(); });
    }
    document.addEventListener('keydown', (e) => {
      if (e.key === 'Escape' && mask && mask.style.display !== 'none') closeFxModal();
    });

    document.addEventListener('visibilitychange', () => {
      if (!document.hidden && Date.now() - S.lastLoad > POLL_MS) load(false);
    });

    startPoll();
  }

  // 每次切进账号页：数据超过 30 秒就重拉，否则用现有渲染
  if (!S.data || Date.now() - S.lastLoad > 30000) load(false);
  else { render(); }
}
