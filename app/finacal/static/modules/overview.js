/**
 * 概览页：A股 / 港股 / 美股 最新情况一屏看完。
 * 顶部指数卡片与「数据」tab 共用 /api/news/finance + 同一套 .nfb-card / 详情弹窗；
 * 下方三列来自 /api/overview/depth（一列一个市场）。
 * 三列常驻、不做切换：一眼要能横向比出哪个市场强、哪个在杀。
 */
import { isTradingHours } from './market.js';
import { apiGet, apiPost } from './api.js';
import { renderFinanceIndexBoard } from './news.js';

const REFRESH_MS = 30000;

// 首屏快照：上一轮成功拿到的 /api/overview + 三个 depth 落 localStorage，
// 下次进页面先把它画出来（0 网络等待），再等真实请求覆盖。
// 超过 SNAP_MAX_AGE 的不用——隔夜的旧行情摆在「今日」上就是编数。
const SNAP_KEY = 'finacal_ov_snap_v2';
const SNAP_MAX_AGE = 12 * 3600 * 1000;

let _pollTimer = null;
let _loading = false;
let _depthSeq = 0;          // 请求序号，避免慢请求覆盖新结果
const _depths = {};         // market -> data：先渲染缓存秒开，再后台刷新
let _lastOverview = null;   // 最近一次成功的 /api/overview，用于落快照

export function stopOverviewPolling() {
  if (_pollTimer) {
    clearInterval(_pollTimer);
    _pollTimer = null;
  }
}

function _snapRead() {
  try {
    const raw = localStorage.getItem(SNAP_KEY);
    if (!raw) return null;
    const o = JSON.parse(raw);
    if (!o || !o.ts || Date.now() - o.ts > SNAP_MAX_AGE) return null;
    return o;
  } catch (e) {
    return null;
  }
}

function _snapWrite() {
  if (!_lastOverview && !Object.keys(_depths).length) return;
  try {
    localStorage.setItem(SNAP_KEY, JSON.stringify({
      ts: Date.now(), overview: _lastOverview, depths: _depths,
    }));
  } catch (e) {
    // 配额满 / 隐私模式：快照只是加速手段，失败不影响功能
  }
}

/** 用快照先把页面画满（灰色提示"缓存"），网络结果到了再覆盖 */
function _paintSnapshot() {
  const snap = _snapRead();
  if (!snap) return false;
  let painted = false;
  if (snap.overview && snap.overview.markets) {
    _lastOverview = snap.overview;
    renderMarkets(snap.overview);
    painted = true;
  }
  if (snap.depths && Object.keys(snap.depths).length) {
    Object.assign(_depths, snap.depths);
    renderDepthAll();
    painted = true;
  }
  if (painted) {
    const meta = document.getElementById('ov-meta');
    if (meta) {
      const t = new Date(snap.ts).toLocaleTimeString('zh-CN', { hour12: false });
      meta.textContent = `显示上次缓存（${t}），正在读取最新行情…`;
    }
    window.__ovSnapMs = Math.round(performance.now());
  }
  return painted;
}

export async function initOverviewView() {
  // 秒开：先画 localStorage 快照，再并行拉三份数据（原来是串行等两轮）
  try { localStorage.removeItem('finacal_ov_snap_v1'); } catch (e) { /* 旧版快照格式舍去 */ }
  try { _paintSnapshot(); } catch (e) { /* 快照坏了就当没有 */ }
  await Promise.all([refreshOverview(), loadDepths(), loadPortfolio()]);
  if (_pollTimer) return;
  _pollTimer = setInterval(() => {
    // 非交易时段（周末/夜间）不轮询，避免空转
    if (isTradingHours()) {
      refreshOverview();
      loadDepths();
      loadPortfolio();
    }
  }, REFRESH_MS);
}

export async function refreshOverview() {
  if (_loading) return;
  _loading = true;
  try {
    const res = await fetch('/api/news/finance').then(r => r.json());
    if (res && res.ok && res.data) {
      // 快照只留顶部卡片要用的 markets，接口里的 fed/研报等不往 localStorage 里塞
      _lastOverview = { markets: res.data.markets || {} };
      renderMarkets(_lastOverview);
      const meta = document.getElementById('ov-meta');
      if (meta) {
        meta.textContent = `数据来源：东方财富 / 腾讯行情（日线，近 60 个交易日） · `
          + `交易时段每 30 秒刷新 · 点击卡片查看详情`;
      }
      _snapWrite();
      window.__ovNetMs = Math.round(performance.now());
    } else {
      _renderError('概览数据获取失败');
    }
  } catch (e) {
    _renderError('概览数据获取失败');
  } finally {
    _loading = false;
  }
}

/** 三个市场的深度数据并发拉取（服务端各自有 30/60s 缓存）。
 *  有缓存就先画出来（秒开），拿到新值再覆盖。 */
async function loadDepths() {
  const root = document.getElementById('ov-depth');
  if (!root) return;
  const seq = ++_depthSeq;
  if (Object.keys(_depths).length) renderDepthAll();
  else if (!root.children.length) root.innerHTML = '<div class="ov-empty">读取中…</div>';
  const keys = ['cn', 'hk', 'us'];
  const results = await Promise.all(keys.map(k => (
    fetch('/api/overview/depth?market=' + k)
      .then(r => r.json())
      .catch(() => null)
  )));
  if (seq !== _depthSeq) return;     // 已经有更新的一轮在跑了
  let got = false;
  keys.forEach((k, i) => {
    const j = results[i];
    if (j && j.code === 0 && j.data) { _depths[k] = j.data; got = true; }
  });
  if (got || !root.children.length) renderDepthAll();
  if (got) {
    _snapWrite();
    window.__ovDepthMs = Math.round(performance.now());
  }
}

function _renderError(msg) {
  const root = document.getElementById('ov-markets');
  if (root && !root.children.length) {
    root.innerHTML = `<div class="ov-empty">${msg}，稍后自动重试</div>`;
  }
}

// ── 格式化 helper ───────────────────────────────────────────────────────────

function _pct(v) {
  if (v === null || v === undefined || isNaN(v)) return '—';
  return (v > 0 ? '+' : '') + Number(v).toFixed(2) + '%';
}

function _price(v, digits = 2) {
  if (v === null || v === undefined || isNaN(v)) return '—';
  return Number(v).toLocaleString('zh-CN', {
    minimumFractionDigits: digits, maximumFractionDigits: digits,
  });
}

function _dirClass(v) {
  if (!v) return '';
  return v > 0 ? 'up' : 'down';
}

function _esc(s) {
  return String(s == null ? '' : s).replace(/[&<>"']/g, c => (
    { '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]
  ));
}

// ── 渲染：顶部指数卡片 ──────────────────────────────────────────────────────
// 与「数据」tab 的金融看板完全同一套 markup（.nfb-card.nfb-index + 成交量柱），
// 点击后走同一个 openNfbDetail → #nfb-detail-modal。数据源也统一到 /api/news/finance，
// 两边看到的数字和详情表逐项一致。版式上是方形卡，A股/港股/美股 三列与下方逐列对齐，
// 每列两列并排（宽屏一行最多 6 张）。

function renderMarkets(data) {
  const root = document.getElementById('ov-markets');
  if (!root) return;
  renderFinanceIndexBoard(root, data || {});
}

// ── 渲染：下方三列，一列一个市场 ────────────────────────────────────────────
// A股：宽度条 + 成交/涨跌停/两融/涨跌比 + 行业领涨/领跌/概念领涨
// 港股、美股：指数（振幅 + 20日）+ 涨幅榜/跌幅榜
// 排得密是刻意的：这三列是拿来看「哪个市场在杀、哪个还在涨」的，不是看大数字用的。

const _MKT_META = {
  cn: { name: 'A股', sub: '沪深两市 · 不含北交所' },
  hk: { name: '港股', sub: '恒指 / 恒生科技 / 国企' },
  us: { name: '美股', sub: '道指 / 纳指 / 标普' },
};

function renderDepthAll() {
  const root = document.getElementById('ov-depth');
  if (!root) return;
  root.innerHTML = ['cn', 'hk', 'us'].map(k => {
    const d = _depths[k];
    const meta = _MKT_META[k];
    const head = `<div class="ov-mk-head">
        <b>${meta.name}</b><span>${meta.sub}</span>
        ${d && d.updated ? `<em>${_esc(d.updated)}</em>` : ''}
      </div>`;
    const body = !d
      ? '<div class="ov-empty">数据获取失败，稍后自动重试</div>'
      : (k === 'cn' ? _cnBody(d) : (k === 'hk' ? _hkBody(d) : _usBody(d)));
    return `<section class="ov-mk ov-mk-${k}" data-mk="${k}">${head}${body}</section>`;
  }).join('');
}

function _secHead(title, right) {
  return `<div class="ov-mk-sec"><span>${title}</span>${right ? `<em>${right}</em>` : ''}</div>`;
}

/** 红绿对比条（三个市场共用）：涨/平/跌家数占比 */
function _barHtml(b) {
  const up = (b && b.up) || 0;
  const flat = (b && b.flat) || 0;
  const down = (b && b.down) || 0;
  // 未开盘/休市时全市场都是 0.00%，别把「平 2808」摆出来当成行情
  if (!up && !down) return '<div class="ov-mk-none">暂无涨跌（未开盘 / 休市）</div>';
  const total = up + flat + down || 1;
  return `<div class="ov-mk-bar">
      <span class="up" style="width:${(up / total * 100).toFixed(1)}%"></span>
      <span class="flat" style="width:${(flat / total * 100).toFixed(1)}%"></span>
      <span class="down" style="width:${(down / total * 100).toFixed(1)}%"></span>
    </div>
    <div class="ov-mk-nums">
      <span class="up">↑ ${up}</span><span class="flat">平 ${flat}</span><span class="down">↓ ${down}</span>
    </div>`;
}

function _ratio(b) {
  const up = (b && b.up) || 0;
  const down = (b && b.down) || 0;
  return down ? (up / down).toFixed(2) : (up ? '∞' : '—');
}

/** A股：指数明细 + 宽度 + 四个总量指标 + 板块领涨领跌 */
function _cnBody(d) {
  const b = d.breadth || {};
  const idx = _indexRows(d.indexes || []);
  const up = b.up || 0;
  const down = b.down || 0;
  const margin = d.margin || {};
  const upN = b.limit_up === null || b.limit_up === undefined ? '—' : b.limit_up;
  const downN = b.limit_down === null || b.limit_down === undefined ? '—' : b.limit_down;
  const marginHtml = margin.balance == null
    ? '—'
    : `${(margin.balance / 10000).toFixed(2)}<small>万亿</small>`
      + (margin.delta == null ? ''
        : ` <i class="${_dirClass(margin.delta)}">${margin.delta > 0 ? '+' : ''}${margin.delta.toFixed(1)}亿</i>`);

  return `
    ${_secHead('指数', idx.hasAmp ? '振幅 / 20日' : '近 20 日')}${idx.html}
    ${_secHead('涨跌家数', b.sample ? `全市场 ${b.sample} 只` : '全市场')}
    ${_barHtml(b)}
    <div class="ov-mk-kv">
      <div><label>两市成交</label><b>${b.amount == null ? '—' : _price(b.amount, 0) + '<small>亿</small>'}</b></div>
      <div><label>涨停 / 跌停</label><b><i class="up">${upN}</i><u>/</u><i class="down">${downN}</i></b></div>
      <div><label>两融余额</label><b>${marginHtml}</b></div>
      <div><label>涨跌比</label><b class="${up >= down ? 'up' : 'down'}">${_ratio(b)}</b></div>
    </div>
    ${_secHead('行业领涨', '前 3')}${_sectorRows(d.sectors && d.sectors.industry_up)}
    ${_secHead('行业领跌', '前 3')}${_sectorRows(d.sectors && d.sectors.industry_down)}
    ${_secHead('概念领涨', '前 3')}${_sectorRows(d.sectors && d.sectors.concept_up)}
    ${d.note ? `<div class="ov-mk-note">${_esc(d.note)}</div>` : ''}
  `;
}

function _sectorRows(items) {
  const rows = (items || []).slice(0, 3);
  if (!rows.length) return '<div class="ov-mk-none">—</div>';
  return rows.map(it => `<div class="ov-mk-row sec">
      <span class="nm">${_esc(it.name)}</span>
      ${it.leader ? `<span class="ld">${_esc(it.leader)}</span>` : '<span class="ld"></span>'}
      <i class="${_dirClass(it.change_pct)}">${_pct(it.change_pct)}</i>
    </div>`).join('');
}

/** 指数三行（港股/美股共用）：名称 | 现价 | 涨跌 | 振幅 | 20日 */
function _indexRows(rows) {
  // 美股行情源偶尔不给当日最高/最低 → 振幅恒空，那一列就别占位
  const hasAmp = rows.some(r => typeof r.amplitude === 'number');
  const html = rows.map(r => `
    <div class="ov-mk-row idx${hasAmp ? '' : ' no-amp'}">
      <span class="nm">${_esc(r.name)}</span>
      <b class="${_dirClass(r.change_pct)}">${_price(r.price)}</b>
      <i class="${_dirClass(r.change_pct)}">${_pct(r.change_pct)}</i>
      ${hasAmp ? `<span class="amp">${r.amplitude == null ? '—' : '振 ' + r.amplitude.toFixed(2) + '%'}</span>` : ''}
      <span class="amp ${_dirClass(r.chg20)}">20日 ${_pct(r.chg20)}</span>
    </div>`).join('');
  return { html: html || '<div class="ov-mk-none">—</div>', hasAmp };
}

/** 港股：大市成交 + 全市场红绿 + 涨跌榜 */
function _hkBody(d) {
  const b = d.breadth;
  const idx = _indexRows(d.indexes || []);
  const full = b && b.scope === '全市场';
  const cover = (!full && b && b.amount && d.turnover)
    ? `样本成交 ${_price(b.amount, 0)} 亿 / 占大市 ${(b.amount / d.turnover * 100).toFixed(0)}%`
    : '';
  const scope = b ? `${b.scope || ''} ${b.sample} 只`.trim() : '—';
  return `
    ${_secHead('指数', idx.hasAmp ? '振幅 / 20日' : '近 20 日')}${idx.html}
    ${_secHead('红绿对比', scope)}
    ${b ? _barHtml(b) : '<div class="ov-mk-none">—</div>'}
    <div class="ov-mk-kv">
      <div><label>大市成交</label><b>${d.turnover == null ? '—' : _price(d.turnover, 0) + '<small>亿港元</small>'}</b></div>
      <div><label>涨跌比</label><b class="${(b && b.up >= b.down) ? 'up' : 'down'}">${_ratio(b)}</b></div>
    </div>
    ${cover ? `<div class="ov-mk-none">${cover}</div>` : ''}
    ${_secHead('涨幅榜', '前 5')}${_rankRows(d.up)}
    ${_secHead('跌幅榜', '前 5')}${_rankRows(d.down)}
    ${d.note ? `<div class="ov-mk-note">${_esc(d.note)}</div>` : ''}
  `;
}

/** 美股：三大指数 + 11 个板块的红绿 + 板块全览 */
function _usBody(d) {
  const idx = _indexRows(d.indexes || []);
  const b = d.breadth;
  const secs = d.sectors || [];
  const best = secs.length ? `${_esc(secs[0].name)} <i class="${_dirClass(secs[0].change_pct)}">${_pct(secs[0].change_pct)}</i>` : '—';
  const worst = secs.length ? `${_esc(secs[secs.length - 1].name)} <i class="${_dirClass(secs[secs.length - 1].change_pct)}">${_pct(secs[secs.length - 1].change_pct)}</i>` : '—';
  return `
    ${_secHead('指数', idx.hasAmp ? '振幅 / 20日' : '近 20 日')}${idx.html}
    ${_secHead('红绿对比', b ? `${b.scope || ''} ${b.sample} 只`.trim() : '—')}
    ${b ? _barHtml(b) : '<div class="ov-mk-none">—</div>'}
    <div class="ov-mk-kv">
      <div><label>最强板块</label><b>${best}</b></div>
      <div><label>最弱板块</label><b>${worst}</b></div>
    </div>
    ${_secHead('板块全览', '11 个')}${_sectorChips(secs)}
    ${d.note ? `<div class="ov-mk-note">${_esc(d.note)}</div>` : ''}
  `;
}

/** 11 个板块压成两列小格，颜色直接表达红绿 */
function _sectorChips(secs) {
  if (!secs || !secs.length) return '<div class="ov-mk-none">—</div>';
  return `<div class="ov-mk-chips">${secs.map(s => `
    <div class="ov-chip ${_dirClass(s.change_pct)}">
      <span>${_esc(s.name)}</span><i>${_pct(s.change_pct)}</i>
    </div>`).join('')}</div>`;
}

function _rankRows(rows) {
  const list = rows || [];
  if (!list.length) return '<div class="ov-mk-none">—</div>';
  return list.map(r => `<div class="ov-mk-row rank">
      <span class="nm">${_esc(r.name)}</span>
      <span class="cd">${_esc(r.code)}</span>
      <i class="${_dirClass(r.change_pct)}">${_pct(r.change_pct)}</i>
    </div>`).join('');
}

// ── 渲染：持仓情况 / 持仓分析 ────────────────────────────────────────────
// 两个来源，按市场分开显示：
//   A股      ← 东财持仓（core.em_grab 的读屏缓存，只读，不触发抓取）
//   港股/美股 ← 星财富 OpenAPI（core.fx_client，只读）
// 所有金额统一折人民币，汇率取自星财富 assets.breakdown[].fxToHKD。

async function loadPortfolio() {
  const root = document.getElementById('ov-portfolio');
  if (!root) return;
  // /api/fx/summary 是裸 JSON（不带 {code,data} 包装），不能用 apiGet（它按 code!==0 抛错）
  const raw = p => fetch(p).then(r => r.json()).catch(() => null);
  const draw = (em, fx, rt) => {
    try {
      renderPortfolio(root, em || {}, fx || {}, (rt && rt.em) || {});
    } catch (e) {
      root.innerHTML = `<div class="ov-card">
        <div class="ov-card-head"><h3>持仓情况</h3><span class="ov-sub">渲染失败</span></div>
        <div class="ov-empty">${_esc(e.message)}</div>
      </div>`;
    }
  };

  // 两段式：持仓 + 汇率先画（≈100ms），东财实盘收益（≈1s，页面上只用来校正
  // A股「当日盈亏」一个数）到了再补。首屏不该为它干等一秒。
  const [em, fx] = await Promise.all([
    apiGet('/api/em/positions').catch(() => null),
    raw('/api/fx/summary'),
  ]);
  draw(em, fx, null);
  const rt = await apiGet('/api/account/realtime').catch(() => null);
  if (rt && rt.em) draw(em, fx, rt);
}

/** 星财富汇率：1 单位外币折人民币 */
function _fxRates(fx) {
  const t = fx.total || {};
  const rates = t.rates || {};
  const cnyHkd = Number(rates.CNYHKD) || 1.16781502;   // 1 CNY = x HKD
  const usdHkd = Number(rates.USDHKD) || 7.8446806;    // 1 USD = x HKD
  return { hkd2cny: 1 / cnyHkd, usd2cny: usdHkd / cnyHkd };
}

/** 星财富持仓 → 统一行结构（金额已折人民币，同时保留原币供页面标注） */
function _fxRows(fx) {
  const { hkd2cny, usd2cny } = _fxRates(fx);
  const toCny = (v, cur) => {
    if (typeof v !== 'number') return null;
    if (cur === 'USD') return v * usd2cny;
    if (cur === 'CNH' || cur === 'CNY') return v;   // 离岸人民币≈人民币，别再按港币折（差 17%）
    return v * hkd2cny;                             // HKD
  };
  const list = ((fx.holdings || {}).holdings) || [];
  return list.map(h => {
    const cur = h.currency || 'HKD';
    const mkt = h.mkt === 'us' ? 'us' : (h.mkt === 'hk' ? 'hk' : 'mf');
    const mktval = toCny(h.mktValue, cur);
    const pnl = toCny(h.pnl, cur);
    return {
      market: mkt,
      code: String(h.code || ''),
      name: h.name || '',
      qty: typeof h.qty === 'number' ? h.qty : null,
      cost: typeof h.avgCost === 'number' ? h.avgCost : null,
      price: typeof h.price === 'number' ? h.price : null,
      mktval,
      invested: (mktval != null && pnl != null) ? mktval - pnl : null,
      pnl,
      pct: typeof h.pnlPct === 'number' ? h.pnlPct : null,   // 星财富给的就是百分数
      dayPnl: toCny(h.dayPnl, cur),
      // 原币金额：页面要标「US$688.17」这种，光写「元」看不出折算基数
      rawMktval: typeof h.mktValue === 'number' ? h.mktValue : null,
      rawPnl: typeof h.pnl === 'number' ? h.pnl : null,
      rawDay: typeof h.dayPnl === 'number' ? h.dayPnl : null,
      cur,
      isCN: false,
    };
  });
}

/** 东财持仓 → 统一行结构（本身就是人民币） */
function _emRows(positions) {
  return (positions || []).map(p => {
    const qty = typeof p.qty === 'number' ? p.qty : null;
    const price = typeof p.price === 'number' ? p.price : null;
    const cost = typeof p.cost === 'number' ? p.cost : null;
    const pnl = typeof p.pnl === 'number' ? p.pnl : null;
    return {
      market: 'cn',
      code: String(p.code || ''),
      name: p.name || '',
      qty, price, cost, pnl,
      mktval: (qty != null && price != null) ? qty * price : null,
      invested: (qty != null && cost != null) ? qty * cost : null,
      pct: typeof p.pct === 'number' ? p.pct : null,         // 东财给的也是百分数
      dayPnl: null,
      cur: 'CNY',
      isCN: true,
    };
  });
}

const _MKT_LABEL = { cn: 'A股', hk: '港股', us: '美股', mf: '货基/现金' };

function renderPortfolio(root, j, fx, emRt) {
  const grabbed = j.grabbed_at ? new Date(j.grabbed_at * 1000).toLocaleString() : '';
  const staleTag = j.stale && grabbed ? '（已过期）' : '';
  const { hkd2cny, usd2cny } = _fxRates(fx);
  const cnRows = _emRows(j.positions || []);
  const fxRows = _fxRows(fx);
  const stockRows = cnRows.concat(fxRows.filter(r => r.market !== 'mf'));
  const cashRows = fxRows.filter(r => r.market === 'mf');

  if (!cnRows.length && !fxRows.length) {
    root.innerHTML = `<div class="ov-card">
      <div class="ov-card-head">
        <h3>持仓情况</h3>
        <span class="ov-sub">${grabbed ? `缓存 · 抓取于 ${_esc(grabbed)}` : '暂无缓存'}</span>
      </div>
      <div class="ov-empty">暂无持仓数据：到「东财持仓」页点「抓取持仓」，或到设置里开星财富 OpenAPI</div>
    </div>`;
    return;
  }

  const sum = list => {
    const raw = list.filter(r => r.rawMktval != null);
    return {
      n: list.length,
      mktval: list.reduce((a, r) => a + (r.mktval || 0), 0),
      cost: list.reduce((a, r) => a + (r.invested || 0), 0),
      pnl: list.reduce((a, r) => a + (r.pnl || 0), 0),
      day: list.some(r => r.dayPnl != null)
        ? list.reduce((a, r) => a + (r.dayPnl || 0), 0) : null,
      // 原币合计（港美股用）：只有单一币种才算，混币种不硬加
      raw: raw.length && raw.every(r => r.cur === raw[0].cur) ? {
        cur: raw[0].cur,
        mktval: raw.reduce((a, r) => a + (r.rawMktval || 0), 0),
        pnl: raw.reduce((a, r) => a + (r.rawPnl || 0), 0),
        day: raw.some(r => r.rawDay != null)
          ? raw.reduce((a, r) => a + (r.rawDay || 0), 0) : null,
      } : null,
    };
  };
  const sCn = sum(cnRows);
  const sHk = sum(fxRows.filter(r => r.market === 'hk'));
  const sUs = sum(fxRows.filter(r => r.market === 'us'));
  const sAll = sum(stockRows);
  // A股当日盈亏只有账户级（东财收益快照），持仓行里没有昨收
  if (sCn.n && emRt && typeof emRt.today_profit === 'number') sCn.day = emRt.today_profit;

  const totalMkt = sAll.mktval;
  const totalCost = sAll.cost;
  const totalPnl = sAll.pnl;
  const wins = stockRows.filter(r => (r.pnl || 0) > 0);
  const losses = stockRows.filter(r => (r.pnl || 0) < 0);
  const avgRate = totalCost > 0 ? totalPnl / totalCost * 100 : null;

  const byVal = stockRows.slice().sort((a, b) => (b.mktval || 0) - (a.mktval || 0));

  const share = r => (totalMkt && r.mktval != null) ? (r.mktval / totalMkt * 100) : null;

  // ── 收益榜/集中度：一列一个市场 ──────────────────────────────
  // A 股仓位体量压倒性，全市场 Top3 永远被 A 股占满 → 三列各管一个市场，
  // 每列里再分「盈利贡献 / 浮亏拖累 / 持仓集中度」三节。
  const pnlLine = r => `<div class="ov-pos-row">
      <span class="ov-pos-name">${_esc(r.name || r.code || '—')}<em>${_esc(r.code || '')}</em></span>
      <span class="ov-pos-sub">${(r.pnl > 0 ? '+' : '') + _price(r.pnl, 0)} 元</span>
      <i class="${_dirClass(r.pnl)}">${typeof r.pct === 'number' ? _pct(r.pct) : '—'}</i>
    </div>`;

  // 条宽按「占全市场市值」画：三列并排时能直接看出哪个市场才是大头
  const concLine = r => {
    const s = share(r);
    return `<div class="ov-conc-row">
        <div class="ov-conc-head">
          <span class="ov-pos-name">${_esc(r.name || r.code || '—')}</span>
          <span class="ov-pos-sub">${s == null ? '—' : s.toFixed(1) + '%'}</span>
        </div>
        <div class="ov-conc-bar"><span style="width:${s == null ? 0 : s.toFixed(1)}%"></span></div>
      </div>`;
  };

  const analysisCol = key => {
    const rows = stockRows.filter(r => r.market === key);
    const mktv = rows.reduce((a, r) => a + (r.mktval || 0), 0);
    const gWin = rows.filter(r => (r.pnl || 0) > 0).sort((a, b) => b.pnl - a.pnl).slice(0, 2);
    const gLoss = rows.filter(r => (r.pnl || 0) < 0).sort((a, b) => a.pnl - b.pnl).slice(0, 2);
    const gBig = rows.slice().sort((a, b) => (b.mktval || 0) - (a.mktval || 0)).slice(0, 2);
    const pctAll = totalMkt ? (mktv / totalMkt * 100).toFixed(1) + '%' : '—';
    const head = `<div class="ov-card-head">
        <h3><span class="ov-mk-dot mk-${key}"></span>${_MKT_LABEL[key]}</h3>
        <span class="ov-sub">${rows.length ? `${rows.length} 只 · ${_price(mktv, 0)} 元 · 占 ${pctAll}` : '无持仓'}</span>
      </div>`;
    if (!rows.length) {
      return `<div class="ov-ana-col">${head}<div class="ov-empty">该市场暂无持仓</div></div>`;
    }
    return `<div class="ov-ana-col">
      ${head}
      ${_secHead('盈利贡献', '前 2')}${gWin.length
        ? gWin.map(pnlLine).join('') : '<div class="ov-pg-none">暂无盈利持仓</div>'}
      ${_secHead('浮亏拖累', '前 2')}${gLoss.length
        ? gLoss.map(pnlLine).join('') : '<div class="ov-pg-none">暂无亏损持仓</div>'}
      ${_secHead('持仓集中度', '占全市场')}${gBig.map(concLine).join('')}
    </div>`;
  };

  // 数据源拿到了就显示 0（真的空仓），源没拿到才显示 —（不知道）
  const cnKnown = Array.isArray(j.positions);
  const fxKnown = Array.isArray((fx.holdings || {}).holdings);

  // 三个市场各一列（与上面的三列市场卡对齐）：只数 / 市值 / 浮动盈亏 / 当日盈亏
  // 港美股主数值统一折人民币（方便横向比），后面跟原币金额，避免「美股 4,623 元」看不出折算基数
  const CCY_PREFIX = { USD: 'US$', HKD: 'HK$', CNH: 'CNH ' };
  const rawTxt = (raw, key, sign) => {
    if (!raw || raw[key] == null) return '';
    const v = raw[key];
    const s = (sign && v > 0 ? '+' : '') + _price(v, 2);
    return `<small class="cur">${CCY_PREFIX[raw.cur] || raw.cur + ' '}${s}</small>`;
  };
  const mktCol = (key, s, known) => {
    const day = s.day != null ? s.day : (known && !s.n ? 0 : null);
    const num = v => (known ? (v > 0 ? '+' : '') + _price(v, 0) + '<small>元</small>' : '—');
    const raw = s.n ? s.raw : null;   // 空仓就别写 US$0.00
    return `<div class="ov-pc">
      <div class="ov-pc-head">
        <span class="ov-mk-tag mk-${key}">${_MKT_LABEL[key]}</span>
        <em>${known ? s.n + ' 只' : '—'}</em>
      </div>
      <div class="ov-pc-kv">
        <label>市值</label>
        <b>${known ? _price(s.mktval, 0) + '<small>元</small>' : '—'}${rawTxt(raw, 'mktval')}</b>
      </div>
      <div class="ov-pc-kv">
        <label>浮动盈亏</label>
        <b class="${_dirClass(s.pnl)}">${known ? num(s.pnl) : '—'}${rawTxt(raw, 'pnl', true)}</b>
      </div>
      <div class="ov-pc-kv">
        <label>当日盈亏</label>
        <b class="${_dirClass(day)}">${day == null ? '—' : num(day)}${day == null ? '' : rawTxt(raw, 'day', true)}</b>
      </div>
    </div>`;
  };

  // ── 持仓明细：一列一个市场，三张卡 ────────────────────────────
  // 原来是一整张卡里的 10 列长表：横向挤、和上面三列市场卡又对不齐。
  // 改成每市场一张卡（与 .ov-mkt-analyses 同列宽），卡内用两行式紧凑行：
  //   第一行 名称+代码+占比 / 盈亏比例 / （A股）AI 按钮
  //   第二行 持仓·成本·现价 / 市值·盈亏
  // 点行或卡头「详情」→ 跳对应市场的持仓详情页（A股=东财持仓，港美股=星财富持仓）。
  const holdRowHTML = r => {
    const code = _esc(r.code || '');
    const cls = _dirClass(r.pnl);
    const s = share(r);
    const ccy = r.isCN ? '' : (CCY_PREFIX[r.cur] || '');
    const nameCell = r.isCN
      ? `<a class="pos-name-link" data-symbol="${code}" data-name="${_esc(r.name || '')}"
             title="查看 K 线 · AI 复盘">${_esc(r.name || '—')}</a>`
      : `<span class="ov-hrow-plain" title="${_esc(r.name || '')}">${_esc(r.name || '—')}</span>`;
    return `<div class="ov-hrow" data-code="${code}" data-mkt="${r.market}"
          title="点击查看${_MKT_LABEL[r.market]}持仓详情">
        <div class="ov-hrow-top">
          <span class="ov-hrow-name">${nameCell}<em>${code}</em>${s == null ? '' : `<u>${s.toFixed(1)}%</u>`}</span>
          <span class="ov-hrow-pct ${cls}">${typeof r.pct === 'number' ? _pct(r.pct) : '—'}</span>
          ${r.isCN ? _aiBtnHtml(code) : ''}
        </div>
        <div class="ov-hrow-sub">
          <span>${r.qty == null ? '—' : r.qty.toLocaleString() + ' 股'}
            · 成本 ${r.cost == null ? '—' : ccy + _price(r.cost, 3)}
            · 现价 ${r.price == null ? '—' : ccy + _price(r.price, 3)}</span>
          <span>市值 ${_price(r.mktval, 0)}
            · 盈亏 <b class="${cls}">${r.pnl == null ? '—' : (r.pnl > 0 ? '+' : '') + _price(r.pnl, 0)}</b></span>
        </div>
      </div>
      ${r.isCN ? `<div class="ov-hold-ai" data-code="${code}" style="${_aiOpen.has(code) ? '' : 'display:none;'}">
        <div class="ov-ai-box">${_aiBoxHtml(code)}</div>
      </div>` : ''}`;
  };

  const holdColHTML = key => {
    const rows = byVal.filter(r => r.market === key);
    const mv = rows.reduce((a, r) => a + (r.mktval || 0), 0);
    const pnl = rows.reduce((a, r) => a + (r.pnl || 0), 0);
    const known = key === 'cn' ? cnKnown : fxKnown;
    const pct = totalMkt ? (mv / totalMkt * 100) : null;
    // 数据源没取到就别写「0 只 · 占 0.0%」——那是编数，不是空仓
    const cntTxt = known ? `${rows.length} 只` : '— 只';
    const pctTxt = (!known || pct == null) ? '—' : pct.toFixed(1) + '%';
    const head = `<div class="ov-card-head">
        <h3><span class="ov-mk-dot mk-${key}"></span>${_MKT_LABEL[key]}</h3>
        <span class="ov-sub">${cntTxt} · 占 ${pctTxt}</span>
        ${key === 'cn' ? `<button class="ov-ai-all" id="ov-ai-all"
            title="对每只 A 股持仓各跑一次 AI 简评（技术面 + 资金面 + 真实成交流水）">AI 逐票</button>` : ''}
        <button class="ov-hold-more" data-mkt="${key}"
          title="打开${_MKT_LABEL[key]}持仓详情">详情 →</button>
      </div>`;
    // 空市场不摆空行：一句话说清是「真没持仓」还是「数据没取到」
    if (!rows.length) {
      return `<div class="ov-hold-col" data-mkt="${key}">${head}
        <div class="ov-hold-empty">${known ? '该市场暂无持仓' : '该市场数据未取到'}</div>
      </div>`;
    }
    return `<div class="ov-hold-col" data-mkt="${key}">${head}
      <div class="ov-hold-sum">
        <span>市值 <b>${_price(mv, 0)}</b> 元</span>
        <span>浮动盈亏 <b class="${_dirClass(pnl)}">${pnl > 0 ? '+' : ''}${_price(pnl, 0)}</b> 元</span>
      </div>
      <div class="ov-hold-list">${rows.map(holdRowHTML).join('')}</div>
    </div>`;
  };

  const cashMkt = cashRows.reduce((a, r) => a + (r.mktval || 0), 0);
  const dayParts = [sCn.day, sHk.day, sUs.day].filter(v => typeof v === 'number');
  const sAllDay = dayParts.length ? dayParts.reduce((a, v) => a + v, 0) : null;

  root.innerHTML = `
    <div class="ov-card">
      <div class="ov-card-head">
        <h3>持仓情况</h3>
        <span class="ov-sub">A股：东财缓存${grabbed ? ` · 抓取于 ${_esc(grabbed)}` : ''}${staleTag} · 港美股：星财富</span>
      </div>
      <div class="ov-pos-cols">
        ${mktCol('cn', sCn, cnKnown)}${mktCol('hk', sHk, fxKnown)}${mktCol('us', sUs, fxKnown)}
      </div>
      <div class="ov-pos-total">
        <span>合计 · ${sAll.n} 只</span>
        <span>市值 ${_price(totalMkt, 0)} 元</span>
        <span>浮动盈亏 <b class="${_dirClass(totalPnl)}">${totalPnl > 0 ? '+' : ''}${_price(totalPnl, 0)} 元</b></span>
        <span>当日盈亏 <b class="${_dirClass(sAllDay)}">${sAllDay == null ? '—' : (sAllDay > 0 ? '+' : '') + _price(sAllDay, 0) + ' 元'}</b></span>
      </div>
      <div class="ov-pos-foot">
        盈利 ${wins.length} / 亏损 ${losses.length} · 平均收益率 <b class="${_dirClass(avgRate)}">${_pct(avgRate)}</b>
        · 港美股按星财富汇率折人民币：<b>1 USD = ${usd2cny.toFixed(4)} 元</b> · <b>1 HKD = ${hkd2cny.toFixed(4)} 元</b>
        （括号里的原币金额为券商原始数值，未折算）
        ${cashMkt ? ` · 货基/现金 ${_price(cashMkt, 0)} 元` : ''}
      </div>
    </div>

    <div class="ov-card">
      <div class="ov-card-head">
        <h3>持仓分析</h3>
        <span class="ov-sub">盈利贡献 / 浮亏拖累 / 持仓集中度 · 一列一个市场</span>
      </div>
      <div class="ov-mkt-analyses">
        ${analysisCol('cn')}${analysisCol('hk')}${analysisCol('us')}
      </div>
    </div>

    <div class="ov-card">
      <div class="ov-card-head">
        <h3>持仓明细</h3>
        <span class="ov-sub">分市场列示 · 卡内按市值排序 · 共 ${stockRows.length} 只 · 点行看持仓详情</span>
      </div>
      <div class="ov-hold-cols">
        ${['cn', 'hk', 'us'].map(holdColHTML).join('')}
      </div>
    </div>`;

  // 点名称 → K 线详情页（那里有结合历史成交的 AI 复盘）。事件委托，避免每行写 onclick
  root.querySelectorAll('.pos-name-link').forEach(a => {
    a.addEventListener('click', () => {
      const sym = a.dataset.symbol;
      if (!sym) return;
      if (typeof window.showDetailView === 'function') {
        window.showDetailView(sym, a.dataset.name || '');
      }
    });
  });

  _bindAi(root, byVal.filter(r => r.isCN));
  _hydrateBrief(byVal.filter(r => r.isCN).map(r => ({ code: String(r.code || ''), name: r.name || '' })));
}

// ── 持仓明细的「AI 观点」────────────────────────────────────────────────
// 结论和展开态必须存在模块作用域：概览每 30s 重绘一次 DOM（renderPortfolio），
// 状态放在 DOM 上会被轮询冲掉，用户刚点开的结论会莫名收起。

const _aiData = {};         // code -> {ok, text, ...} | {ok:false, msg}
const _aiOpen = new Set();  // 已展开的 code
const _aiBusy = new Set();  // 正在生成的 code
let _aiAllBusy = false;
let _aiDefaulted = false;   // 首行默认展开只做一次，用户收起后别再自己弹开

const _AI_KEYS = ['判断', '关键', '动作'];

/** 把「判断：xxx」三行拆成 {判断,关键,动作}；模型偶尔不守格式，拆不出就整段显示。 */
function _parseBrief(text) {
  const out = {};
  String(text || '').split(/\r?\n/).map(s => s.trim()).filter(Boolean).forEach(line => {
    for (const k of _AI_KEYS) {
      const m = line.match(new RegExp('^' + k + '\\s*[:：]\\s*(.*)$'));
      if (m) { out[k] = m[1].trim(); break; }
    }
  });
  return out;
}

function _aiBtnHtml(code) {
  if (!code) return '';
  if (_aiBusy.has(code)) return `<button class="ov-ai-btn busy" data-code="${code}" disabled></button>`;
  const d = _aiData[code];
  if (d && d.ok) {
    return `<button class="ov-ai-btn done${_aiOpen.has(code) ? ' on' : ''}" data-code="${code}"`
      + ` title="展开/收起 AI 观点">AI 分析</button>`;
  }
  if (d && d.msg) {
    return `<button class="ov-ai-btn err" data-code="${code}" title="${_esc(d.msg)}">重试</button>`;
  }
  return `<button class="ov-ai-btn" data-code="${code}" title="展开并生成这只持仓的 AI 观点">AI 分析</button>`;
}

/** 客观事实条：不依赖 LLM，点开就秒出（AI 结论要几十秒，不能让人干等空白）。 */
function _factsHtml(f) {
  if (!f) return '';
  const pos = f.position || {};
  const t = f.tech || {};
  const fl = f.flow || {};
  const wan = v => (v == null ? '—' : (v >= 0 ? '+' : '') + (v / 1e4).toFixed(0) + ' 万');
  const chips = [];
  if (pos.qty != null) {
    chips.push(`<span><label>持仓</label>${_price(pos.qty, 0)} 股`
      + ` · 摊薄 ${_price(pos.cost, 3)} / 买均 ${_price(f.avg_buy_price, 3)}</span>`);
  }
  if (pos.price != null) {
    chips.push(`<span><label>现价</label>${_price(pos.price, 3)}`
      + ` · 真实累计 <b class="${_dirClass(f.total_pnl)}">${_price(f.total_pnl, 0)}</b>`
      + `（已实现 ${_price(f.realized_est, 0)}）</span>`);
  }
  if (t.ma20 != null) {
    chips.push(`<span><label>技术</label>MA20 ${_price(t.ma20, 3)}（${_pct(t.ma20_gap)}）`
      + ` · 60日分位 ${t.pos60 == null ? '—' : t.pos60 + '%'}`
      + ` · 距高点 ${_pct(t.dd_from_high)} · 量比 ${_price(t.vol_ratio, 2)}</span>`);
  }
  if (fl.netamount != null) {
    chips.push(`<span><label>资金</label>主力净额 <b class="${_dirClass(fl.netamount)}">${wan(fl.netamount)}</b></span>`);
  }
  return chips.length ? `<div class="ov-ai-facts">${chips.join('')}</div>` : '';
}

function _aiBoxHtml(code) {
  const d = _aiData[code] || {};
  const facts = _factsHtml(d.facts);
  if (d.ok) {
    const p = _parseBrief(d.text);
    const lines = _AI_KEYS.filter(k => p[k])
      .map(k => `<div class="ov-ai-line"><b>${k}</b><span>${_esc(p[k])}</span></div>`).join('');
    const body = lines || `<div class="ov-ai-line"><span>${_esc(d.text)}</span></div>`;
    const when = d.generated_at ? ' · ' + new Date(d.generated_at * 1000).toLocaleTimeString() : '';
    const prov = d.llm_provider ? ' · ' + _esc(d.llm_provider) : '';
    return `${facts}${body}
      <div class="ov-ai-foot">
        <span>依据：真实成交流水 + 技术面 + 资金面${when}${prov}</span>
        <a href="javascript:void(0)" class="ov-ai-more" data-code="${code}">看完整复盘 →</a>
      </div>`;
  }
  if (d.msg) {
    return `${facts}<div class="ov-ai-msg">${_esc(d.msg)}`
      + ` · <a href="javascript:void(0)" class="ov-ai-more" data-code="${code}">改看 K 线详情页 →</a></div>`;
  }
  if (d._loading) {
    return `${facts}
      <div class="ov-ai-line skel"><b>判断</b><span></span></div>
      <div class="ov-ai-line skel"><b>关键</b><span></span></div>
      <div class="ov-ai-line skel"><b>动作</b><span></span></div>
      <div class="ov-ai-foot"><span>正在结合成交流水 / 技术面 / 资金面分析…</span></div>`;
  }
  // 只展开了事实条、还没生成结论
  return `${facts}
    <div class="ov-ai-idle">点行内「AI 分析」让它给出判断 / 关键理由 / 动作</div>`;
}

/** 持仓明细点行 / 点「详情」→ 对应市场的持仓详情页（数据源跟卡片一致）。 */
function _openHoldDetail(mkt) {
  const view = { cn: 'empos', hk: 'fxpos', us: 'fxpos' }[mkt];
  if (!view || typeof window.switchFeature !== 'function') return;
  window.switchFeature(view);
}

/** 事件委托只挂一次：卡片内 DOM 每次重绘都会重建，但 #ov-portfolio 这个容器不变。 */
function _bindAi(root) {
  if (root._aiBound) return;
  root._aiBound = true;
  root.addEventListener('click', ev => {
    const t = ev.target;
    if (!t || !t.closest) return;
    const btn = t.closest('.ov-ai-btn');
    if (btn && btn.dataset.code) { _aiToggle(btn.dataset.code); return; }
    if (t.closest('#ov-ai-all')) { _aiRunAll(); return; }
    const more = t.closest('.ov-ai-more');
    if (more && typeof window.showDetailView === 'function') {
      const code = more.dataset.code;
      const a = root.querySelector(`.pos-name-link[data-symbol="${code}"]`);
      window.showDetailView(code, a ? (a.dataset.name || '') : '');
      return;
    }
    // 名称/代码链接自己跳 K 线详情（元素上单独绑过），别在这再触发一次
    if (t.closest('.pos-name-link')) return;
    // 点整行 / 卡头 / 「详情」→ 该市场持仓详情
    const hit = t.closest('.ov-hold-more') || t.closest('.ov-hrow')
      || t.closest('.ov-hold-col .ov-card-head');
    if (!hit) return;
    const col = hit.closest('.ov-hold-col');
    const mkt = hit.dataset.mkt || (col ? col.dataset.mkt : '');
    if (mkt) _openHoldDetail(mkt);
  });
}

/** 只重画这一行的按钮和展开区，别整块重绘（会丢滚动位置）。 */
function _aiPaint(code) {
  const root = document.getElementById('ov-portfolio');
  if (!root) return;
  const btn = root.querySelector(`.ov-ai-btn[data-code="${code}"]`);
  if (btn) btn.outerHTML = _aiBtnHtml(code);
  const panel = root.querySelector(`.ov-hold-ai[data-code="${code}"]`);
  if (!panel) return;
  const d = _aiData[code];
  const open = _aiOpen.has(code) && d;
  panel.style.display = open ? '' : 'none';
  const box = panel.querySelector('.ov-ai-box');
  if (box && open) box.innerHTML = _aiBoxHtml(code);
}

function _aiCodes(root) {
  return Array.prototype.slice.call(root.querySelectorAll('.ov-ai-btn'))
    .map(b => b.dataset.code).filter(Boolean);
}

async function _aiGen(code) {
  if (_aiBusy.has(code)) return null;
  const cur = (_aiData[code] = _aiData[code] || {});
  cur._loading = true;
  _aiBusy.add(code);
  _aiOpen.add(code);          // 点开就先展开：立刻有骨架和事实条，不是干等
  _aiPaint(code);

  // 客观事实卡（技术面/资金面/口径）走另一条更快的路，先回来先渲染
  apiGet('/api/em/stock/brief/facts?code=' + encodeURIComponent(code))
    .then(f => {
      if (!f) return;
      const cur2 = _aiData[code];     // 可能已被 POST 结果整体替换，重新取引用
      if (!cur2) return;
      cur2.facts = f;
      if (_aiOpen.has(code)) _aiPaint(code);
    })
    .catch(() => { /* 事实卡失败不影响 AI 结论 */ });

  try {
    const d = await apiPost('/api/em/stock/brief', { code });
    if (d && d.ok) { _aiData[code] = { ...cur, ...d, _loading: false }; }
    else { cur._loading = false; cur.msg = (d && d.msg) || '生成失败'; }
  } catch (e) {
    cur._loading = false;
    cur.msg = e.message || '生成失败';
  } finally {
    _aiBusy.delete(code);
  }
  _aiPaint(code);
  return _aiData[code];
}

async function _aiToggle(code) {
  const d = _aiData[code];
  // 已有结论 / 已展开 / 已失败 → 只是收起展开
  if (d && (d.ok || d.msg) && !d._loading) {
    if (_aiOpen.has(code)) { _aiOpen.delete(code); _aiPaint(code); return; }
    _aiOpen.add(code);
    _aiPaint(code);
    return;
  }
  await _aiGen(code);
}

function _setAllBtn(text, busy) {
  const b = document.getElementById('ov-ai-all');
  if (!b) return;
  b.textContent = text;
  b.disabled = !!busy;
  b.classList.toggle('busy', !!busy);
}

/**
 * 逐票分析：按 2 只一批串行发（后端每批也是 2 并发）。
 * 不一次性发全部——单只 15~50s，4 只挤在一起容易被网关限流，
 * 分批还能给按钮报「2/4」这种进度，比干等一分钟好。
 */
async function _aiRunAll() {
  if (_aiAllBusy) return;
  const root = document.getElementById('ov-portfolio');
  if (!root) return;
  const codes = _aiCodes(root).filter(c => !(_aiData[c] && _aiData[c].ok));
  if (!codes.length) {
    _setAllBtn('已全部生成', false);
    setTimeout(() => _setAllBtn('AI 逐票', false), 1500);
    return;
  }
  _aiAllBusy = true;
  const CHUNK = 2;
  try {
    for (let i = 0; i < codes.length; i += CHUNK) {
      const batch = codes.slice(i, i + CHUNK);
      _setAllBtn(`分析中 ${i}/${codes.length}`, true);
      batch.forEach(c => { _aiBusy.add(c); _aiPaint(c); });
      let res = null;
      try {
        res = await apiPost('/api/em/stock/brief/batch', { items: batch.map(c => ({ code: c })) });
      } catch (e) {
        batch.forEach(c => { _aiData[c] = { ok: false, msg: e.message || '生成失败' }; });
      }
      if (res) {
        const ok = res.ok || {};
        const errs = res.errors || {};
        batch.forEach(c => {
          _aiData[c] = ok[c] || { ok: false, msg: errs[c] || '生成失败' };
        });
      }
      batch.forEach(c => { _aiBusy.delete(c); _aiPaint(c); });
      _setAllBtn(`分析中 ${Math.min(i + CHUNK, codes.length)}/${codes.length}`, true);
    }
  } finally {
    _aiAllBusy = false;
    _setAllBtn('AI 逐票', false);
  }
}

/** 进页面先读服务端缓存（不烧 token）：有结论的直接点亮按钮。 */
async function _hydrateBrief(items) {
  const all = items.map(i => i.code).filter(c => /^\d{6}$/.test(c || ''));
  if (!all.length) return;
  const codes = all.filter(c => !_aiData[c]);
  if (codes.length) {
    try {
      const d = await apiGet('/api/em/stock/brief?codes=' + codes.join(','));
      if (d) {
        Object.keys(d).forEach(c => { if (d[c] && d[c].ok) _aiData[c] = d[c]; });
        codes.forEach(c => { if (_aiData[c]) _aiPaint(c); });
      }
    } catch (e) { /* 没缓存是常态，不打扰用户 */ }
  }

  // 明细改成三列窄卡后，自动展开某一只会把 A 股卡撑得比港美股高一大截，三列就不齐了。
  // 所以只在「已经有缓存结论」时才默认摊开（有货才展示），没结论就让按钮自己说话。
  if (!_aiDefaulted && all[0]) {
    _aiDefaulted = true;
    const c0 = all.find(c => _aiData[c] && _aiData[c].ok);
    if (c0) {
      _aiOpen.add(c0);
      _aiPaint(c0);
    }
  }
}
