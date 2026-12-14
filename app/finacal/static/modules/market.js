'use strict';
import { State } from './state.js';
import { openThMenu } from './th_menu.js';
import { apiGet } from './api.js';
import { fmt, fmtVol, now, colorClass, pctStr, showToast } from './utils.js';
import { loadKline, loadKlineBatch, loadQuotes, loadRange7,
         loadSectors, loadAllAStocksIfNeeded, loadQuotesByCodes } from './data.js';

// avoid circular import — showDetailView is assigned to window in app.js and called via window
const showDetailView = (...args) => window.showDetailView(...args);

// 'card' | 'table'。A股默认表格：卡片墙要逐只画 sparkline，全量 5000 只管不过来，
// 表格一屏 50 行直接扫数字更快。
// 2026-11-21：右上角的「卡片 / 表格」切换按钮已按需求去掉 → 固定表格。
// 不再读 localStorage：老用户浏览器里存的 'card' 会让页面变成卡片墙、又没有任何入口切回来。
let _stockViewMode = 'table';

// 表格档位：lite 9 列 / std 14 列 / pro 17 列（见 docs/finacal_A股表格字段设计.md）
// 2026-11-21：「精简 / 标准 / 专业」按钮已去掉 → 固定 pro，同样不再读 localStorage
// （否则以前选过 lite 的浏览器会静默少掉一半列，且没地方改回来）。
let _stockTier = 'pro';

// 表头排序：1=降序，-1=升序。
// 2026-11-24：默认按涨跌幅降序（涨得最猛的在最前），必须和 State.aStockSort 保持同值 ——
// 前者决定箭头/页内排序，后者决定发给后端的参数，两边不一致会出现「箭头指着涨幅、
// 行却是代码序」这种鬼状态。全量 scope 由服务端排全市场，自选类 scope 由 _sortRows 页内排。
let _sortKey = 'pct';
let _sortDir = 1;

export function setStockViewMode(mode) {
  _stockViewMode = mode === 'table' ? 'table' : 'card';
  try { localStorage.setItem('finacal_stock_view', _stockViewMode); } catch (_) {}
  // 表格是无限滚动（aStockPage 会涨到很大），切回卡片要按 50 张一页重新切
  if (_stockViewMode === 'card') State.aStockPage = 1;
  document.querySelectorAll('#view-mode-tabs .view-mode-btn').forEach(b =>
    b.classList.toggle('active', b.dataset.mode === _stockViewMode)
  );
  renderQuoteTable();
}

export function setStockTableTier(tier) {
  if (!['lite', 'std', 'pro'].includes(tier)) return;
  _stockTier = tier;
  try { localStorage.setItem('finacal_stock_tier', tier); } catch (_) {}
  document.querySelectorAll('#table-tier .tier-btn').forEach(b =>
    b.classList.toggle('active', b.dataset.tier === tier)
  );
  if (State.currentMarket === 'A股') renderQuoteTable();
  // 涨停板 / 红利股 两个 tab 也用这根工具栏，档位要同样生效（它们各自 push 进这个数组）
  if (Array.isArray(window.__wbTierHooks)) window.__wbTierHooks.forEach(fn => { try { fn(tier); } catch (_) {} });
}
window.__wbTierHooks = window.__wbTierHooks || [];

export function toggleStockView() {
  setStockViewMode(_stockViewMode === 'table' ? 'card' : 'table');
}

// ── A股表格列定义 ─────────────────────────────────────────────────────
// 数据来源：新浪批量（价/昨收/开/高/低/量）+ 腾讯补齐（额/换手/量比/PE/振幅/市值/PB）。
// 每列负责一件事：取值 + 着色 + tooltip，表头宽度按 table-layout:fixed 锁死。
const _chg = q => (q.price != null && q.prev_close) ? q.price - q.prev_close : 0;

function _amp(q) {
  if (q.amplitude != null) return q.amplitude;                 // 腾讯直接给百分数
  if (q.high != null && q.low != null && q.prev_close) {
    return (q.high - q.low) / q.prev_close * 100;
  }
  return null;
}

/** 股 → 手（1 手 = 100 股），再按万/亿缩写。接口给的原值单位是股。 */
function _lotsTxt(v) {
  if (v == null || isNaN(v)) return '—';
  const lots = v / 100;
  if (lots >= 1e8) return (lots / 1e8).toFixed(2) + '亿手';
  if (lots >= 1e4) return (lots / 1e4).toFixed(2) + '万手';
  return Math.round(lots).toLocaleString() + '手';
}

/** 元 → 万/亿（成交额、市值共用） */
function _bigTxt(v, unit) {
  if (v == null || isNaN(v)) return '—';
  if (v >= 1e8) return (v / 1e8).toFixed(2) + '亿' + (unit || '');
  if (v >= 1e4) return (v / 1e4).toFixed(2) + '万' + (unit || '');
  return Math.round(v).toLocaleString() + (unit || '');
}

const _sign = v => (v > 0 ? '+' : '');

// 排序键统一用**列 id**（不是行情字段名）：后端 data_service._SINA_SORT 也是按列 id
// 映射到新浪排行字段。两套键名曾经对不上（前端传 change_pct、后端认 pct），点表头没反应。
const _A_COLS = {
  code: {
    label: '代码', w: 64,
    tip: '证券挂牌交易代码：沪市 6/9/5 开头，深市 0/2/3 开头，北交所 8/4 开头。',
    cell: q => `<code class="q-code">${q.symbol}</code>`,
  },
  name: {
    label: '名称', w: 84,
    tip: '证券简称。ST/*ST 为风险警示（涨跌幅限 ±5%），带「退」为退市整理期。',
    cell: q => {
      const n = q.name || '—';
      const cls = /ST/i.test(n) ? ' st' : (n.includes('退') ? ' del' : '');
      return `<span class="q-name${cls}" title="${n}">${n}</span>`;
    },
  },
  board: {
    label: '板块', w: 56, local: true,
    tip: '按代码前缀判定：沪主板 60x、深主板 000/001/002/003、创业板 300/301、科创板 688/689、北交所 8/4/92、场内基金 5/15/16/18。'
       + '排序只在当前页内；筛选走服务端排行（单选一个板块 = 全市场筛，多选退化为页内）。',
    cell: q => _boardCell(q),
  },
  industry: {
    label: '行业', w: 74, local: true,
    tip: '东财 F10 基础资料（EM2016 三级行业）的二级行业，如「消费电子设备」「半导体」。'
       + '鼠标悬停看完整三级分类。ETF/基金显示所跟踪的指数。只在当前页内排序。',
    cell: q => _indCell(q),
  },
  kind: {
    label: '类型', w: 46, local: true,
    tip: '按代码段判定：51/52/56/58/159 为场内 ETF，50/15/16/17/18 为 LOF 或封基，其余为股票。',
    cell: q => _kindCell(q),
  },
  tpos: {
    label: '性质', w: 52, local: true,
    tip: '回转交易制度。A 股股票一律 T+1；场内基金按东财基金类型分：'
       + '货币/债券(固收)/跨境(海外)/黄金商品类 T+0，股票型 ETF 与 LOF 为 T+1。悬停看依据。',
    cell: q => _tposCell(q),
  },
  price: {
    label: '最新价', w: 70, num: true,
    tip: '最新一笔成交价。',
    cell: q => `<span class="${colorClass(q.change_pct)}">${fmt(q.price)}</span>`,
  },
  pct: {
    label: '涨跌幅', w: 74, num: true,
    tip: '（最新价 − 昨收）÷ 昨收 × 100%。主板 ±10%，创业板/科创板 ±20%，ST 股 ±5%，红涨绿跌。排序走全市场。',
    cell: q => `<span class="${colorClass(q.change_pct)}">${pctStr(q.change_pct)}</span>`,
  },
  chg: {
    label: '涨跌额', w: 68, num: true,
    tip: '最新价 − 昨收（元）。正值上涨、负值下跌。',
    cell: q => { const v = _chg(q); return `<span class="${colorClass(v)}">${_sign(v)}${fmt(v)}</span>`; },
  },
  open: {
    label: '今开', w: 64, num: true,
    tip: '今日集合竞价产生的第一笔成交价。',
    cell: q => fmt(q.open),
  },
  high: {
    label: '最高', w: 64, num: true,
    tip: '今日盘中最高成交价。',
    cell: q => fmt(q.high),
  },
  low: {
    label: '最低', w: 64, num: true,
    tip: '今日盘中最低成交价。',
    cell: q => fmt(q.low),
  },
  vol: {
    label: '成交量', w: 72, num: true,
    tip: '今日累计成交量（1 手 = 100 股）。接口原始单位为股，这里已换算成手。',
    cell: q => _lotsTxt(q.volume),
  },
  amount: {
    label: '成交额', w: 74, num: true,
    tip: '今日累计成交金额（元），超万显示万、超亿显示亿。成交额越大交投越活跃。',
    cell: q => _bigTxt(q.amount),
  },
  amp: {
    label: '振幅', w: 64, num: true, local: true,
    tip: '（今日最高 − 今日最低）÷ 昨收 × 100%。新浪排行接口没有此字段，只在当前页内排序。',
    cell: q => { const v = _amp(q); return v == null ? '—' : `<span class="q-dim">${v.toFixed(2)}%</span>`; },
  },
  turn: {
    label: '换手率', w: 66, num: true,
    tip: '成交量 ÷ 流通股本 × 100%。反映筹码交换活跃度，也用于判断流通盘的承接力。',
    cell: q => q.turnover_rate == null ? '—' : `<span class="q-dim">${fmt(q.turnover_rate, 2)}%</span>`,
  },
  vr: {
    label: '量比', w: 56, num: true, local: true,
    tip: '开市后平均每分钟成交量 ÷ 过去 5 日平均每分钟成交量。>1 放量，<1 缩量。只有当前页补了腾讯数据，页内排序。',
    cell: q => {
      if (q.vol_ratio == null) return '—';
      const cls = q.vol_ratio >= 1.5 ? 'up' : (q.vol_ratio < 0.8 ? 'down' : 'q-dim');
      return `<span class="${cls}">${fmt(q.vol_ratio, 2)}</span>`;
    },
  },
  pe: {
    label: '市盈率TTM', w: 82, num: true,
    tip: '总市值 ÷ 最近四个季度净利润。负值代表公司亏损（显示「亏损」），需与同行业横向比较。',
    cell: q => q.pe == null ? '—'
      : (q.pe <= 0 ? '<span class="q-loss">亏损</span>' : `<span class="q-dim">${fmt(q.pe, 2)}</span>`),
  },
  d7: {
    label: '近7日', w: 68, num: true, local: true,
    tip: '近 7 个交易日累计涨幅（腾讯前复权日线收盘价）。逐只计算、当日缓存，只支持当前页内排序。',
    cell: q => _d7Cell(q.symbol),
  },
  mcap: {
    label: '总市值', w: 72, num: true,
    tip: '总股本 × 最新价。',
    cell: q => `<span class="q-dim">${_bigTxt(q.mkt_cap)}</span>`,
  },
  fmcap: {
    label: '流通市值', w: 74, num: true,
    tip: '流通股本 × 最新价。决定同样一笔资金对股价的实际撬动力。',
    cell: q => `<span class="q-dim">${_bigTxt(q.circ_mc)}</span>`,
  },
  pb: {
    label: '市净率', w: 66, num: true,
    tip: '总市值 ÷ 净资产。小于 1 为破净，常见于银行、地产等重资产行业。',
    cell: q => `<span class="q-dim">${fmt(q.pb, 2)}</span>`,
  },
};
// 把 key 补成 id：渲染/排序/后端映射全按 id 走，不用再手写一遍 sortKey
Object.entries(_A_COLS).forEach(([id, c]) => { c.id = id; });

// 表格档位：lite 12 列 / std 17 列 / pro 22 列（默认 pro，见 docs/finacal_A股表格字段设计.md）
const _A_TIERS = {
  lite: ['code', 'name', 'board', 'kind', 'tpos', 'price', 'pct', 'amount', 'amp', 'turn', 'pe', 'd7'],
  std: ['code', 'name', 'board', 'industry', 'kind', 'tpos', 'price', 'pct', 'chg', 'open', 'high', 'low',
        'vol', 'amount', 'turn', 'pe', 'd7'],
  pro: ['code', 'name', 'board', 'industry', 'kind', 'tpos', 'price', 'pct', 'chg', 'open', 'high', 'low',
        'vol', 'amount', 'amp', 'turn', 'vr', 'pe', 'd7', 'mcap', 'fmcap', 'pb'],
};

const _BOARD_TXT = { sh: '沪', sz: '深', cyb: '创', kcb: '科', bj: '北',
                     sh_fund: '沪基', sz_fund: '深基' };
const _BOARD_FULL = { sh: '沪市主板', sz: '深市主板', cyb: '创业板', kcb: '科创板',
                      bj: '北交所', sh_fund: '上交所场内基金/ETF',
                      sz_fund: '深交所场内基金/ETF', other: '其他' };

/** 代码 → 板块（与后端 data_service.board_of 同一套规则，卡片模式本地筛也用得上）。 */
function _boardOf(code) {
  const c = String(code || '');
  if (c.startsWith('688') || c.startsWith('689')) return 'kcb';
  if (c.startsWith('300') || c.startsWith('301')) return 'cyb';
  if (c.startsWith('6')) return 'sh';
  if (c.startsWith('000') || c.startsWith('001') || c.startsWith('002') || c.startsWith('003')) return 'sz';
  if (c.startsWith('5')) return 'sh_fund';
  if (c.startsWith('15') || c.startsWith('16') || c.startsWith('18')) return 'sz_fund';
  if (c.startsWith('8') || c.startsWith('4') || c.startsWith('92')) return 'bj';
  return 'other';
}

function _boardCell(q) {
  // 后端已经给了就信后端；万一没给（老缓存/自选历史数据）按代码前缀兜底，别直接显示「—」
  const b = q.board || _boardOf(q.symbol);
  if (!b || b === 'other') return '<span class="q-dim">—</span>';
  return `<span class="q-board b-${b}" title="${_BOARD_FULL[b] || b}">${_BOARD_TXT[b] || '—'}</span>`;
}

/** 行业：东财 F10 的二级行业。还没拉到时「…」，回来按 data-code 定点回填。 */
function _indCell(q) {
  const s = State.sectors[q.symbol];
  if (s === undefined) return '<span class="q-dim">…</span>';
  if (!s || !s.ind) {
    return '<span class="q-dim" title="东财 F10 没有该证券的行业（ETF/基金、B股常见）">—</span>';
  }
  return `<span class="q-ind" title="${s.ind_full || s.ind}">${s.ind}</span>`;
}

// ── 类型（股票 / ETF / LOF）──────────────────────────────────────────────
// 只看代码段，不需要任何请求：
//   51/52/56/58 + 159 → ETF（沪市 5xxxxx 场内基金，深市 159 开头）
//   50/15/16/17/18    → LOF / 封基（15 开头但非 159 的，就是 150/151 那些分级、封闭）
//   其余               → 股票
const _KIND_TXT = { stock: '股', etf: 'ETF', lof: 'LOF' };
const _KIND_FULL = { stock: '股票', etf: '场内 ETF', lof: 'LOF / 场外转场内基金' };

function _kindOf(code) {
  const c = String(code || '');
  if (c.startsWith('159')) return 'etf';
  if (c.startsWith('51') || c.startsWith('52') || c.startsWith('56') || c.startsWith('58')) return 'etf';
  if (c.startsWith('50') || c.startsWith('15') || c.startsWith('16') ||
      c.startsWith('17') || c.startsWith('18')) return 'lof';
  return 'stock';
}

function _kindCell(q) {
  const k = _kindOf(q.symbol);
  return `<span class="q-kind k-${k}">${_KIND_TXT[k]}</span>`;
}

// ── 性质（T+0 / T+1）────────────────────────────────────────────────────
// 规则有依据，不是猜的：
//   A 股股票（沪深主板/创业板/科创板/北交所）→ T+1
//   场内基金按东财基金类型（FTYPE）分：
//     货币型 / 指数型-固收（债） / 指数型-海外股票（跨境QDII） / 指数型-其他（黄金、商品）→ T+0
//     指数型-股票 / 股票型 / 混合型 → T+1（股票型 ETF、LOF 都是 T+1）
// 没取到 FTYPE 就显示「—」，不硬猜。
function _tplus(q) {
  if (_kindOf(q.symbol) === 'stock') return 'T+1';
  const s = State.sectors[q.symbol];
  if (s === undefined) return null;                 // 还没拉
  const ft = (s && s.ftype) || '';
  if (!ft) return '';                               // 拉过但没这个字段 → 「—」
  if (/货币|固收|债券|海外|QDII|商品|黄金|其他/.test(ft)) return 'T+0';
  return 'T+1';
}

function _tposCell(q) {
  const t = _tplus(q);
  if (t === null) return '<span class="q-dim">…</span>';
  if (!t) {
    return '<span class="q-dim" title="没取到基金类型，无法判断 T+0/T+1">—</span>';
  }
  const s = State.sectors[q.symbol] || {};
  const why = t === 'T+0'
    ? `${s.ftype || ''}·当日可回转`.replace(/^·/, '')
    : (s.ftype ? `${s.ftype}·当日买入次日可卖` : 'A股股票·当日买入次日可卖');
  return `<span class="q-tpos t-${t.replace('+', 'p')}" title="${why}">${t}</span>`;
}

/** 近 7 日涨幅：还没算出来时显示「…」，后端回来再回填（不重绘整表）。 */
function _d7Cell(code) {
  const v = State.range7[code];
  if (v === undefined) return '<span class="q-dim">…</span>';
  if (v === null) return '<span class="q-dim" title="新股/数据不足">—</span>';
  return `<span class="${colorClass(v)}">${v > 0 ? '+' : ''}${v.toFixed(2)}%</span>`;
}

/** 列 id → 排序取值。后端排的列到前端不再用，这里只服务「页内」四列。 */
const _sortVal = (q, id) => {
  switch (id) {
    case 'code':  return String(q.symbol || '');
    case 'name':  return String(q.name || '');
    case 'board': return _BOARD_FULL[q.board] || '';
    case 'industry': return (State.sectors[q.symbol] || {}).ind || null;
    case 'kind': return _KIND_TXT[_kindOf(q.symbol)] || '';
    case 'tpos': return _tplus(q);
    case 'price': return q.price == null ? null : Number(q.price);
    case 'pct':   return q.change_pct == null ? null : Number(q.change_pct);
    case 'chg':   return _chg(q);
    case 'open':  return q.open == null ? null : Number(q.open);
    case 'high':  return q.high == null ? null : Number(q.high);
    case 'low':   return q.low == null ? null : Number(q.low);
    case 'vol':   return q.volume == null ? null : Number(q.volume);
    case 'amount': return q.amount == null ? null : Number(q.amount);
    case 'amp':   return _amp(q);
    case 'turn':  return q.turnover_rate == null ? null : Number(q.turnover_rate);
    case 'vr':    return q.vol_ratio == null ? null : Number(q.vol_ratio);
    case 'pe':    return q.pe == null ? null : Number(q.pe);
    case 'd7': {
      const v = State.range7[q.symbol];
      return typeof v === 'number' ? v : null;
    }
    case 'mcap':  return q.mkt_cap == null ? null : Number(q.mkt_cap);
    case 'fmcap': return q.circ_mc == null ? null : Number(q.circ_mc);
    case 'pb':    return q.pb == null ? null : Number(q.pb);
    default:      return null;
  }
};

/** 当前表格里真正渲染出来的代码 —— 页内排序只补这些，别拿整份名单去拉数据。 */function _renderedCodes() {
  const list = Array.from(document.querySelectorAll('#quote-tbody tr'))
    .map(tr => tr.dataset && tr.dataset.symbol).filter(Boolean);
  return list.length ? list : _pageCodes();
}

/** 排当前页：只给 col.local 那几列用（振幅/量比/近7日/板块/代码/名称在自选里也走这里）。
 *  _sortDir：1 = 降序（大在前，涨幅榜习惯），-1 = 升序。 */
function _sortRows(rows) {
  if (!_sortKey || !_sortDir) return rows;
  const dir = _sortDir;
  return rows.slice().sort((a, b) => {
    const va = _sortVal(a, _sortKey);
    const vb = _sortVal(b, _sortKey);
    if (va == null && vb == null) return 0;
    if (va == null) return 1;      // 缺值永远沉底，不管升降序
    if (vb == null) return -1;
    if (typeof va === 'string' || typeof vb === 'string') {
      return String(va).localeCompare(String(vb)) * -dir;
    }
    return (vb - va) * dir;
  });
}

/** 当前页可见的代码（按近7日排序前要先有值，否则整列都是 null 排不动）。 */
function _pageCodes() {
  const query = State.searchQuery.trim().toLowerCase();
  if (State.aStockScope === 'all' && !query) {
    return (State.quotes['A股'] || []).map(q => String(q.symbol || '')).filter(Boolean);
  }
  let list = State.stockList;
  if (query) list = list.filter(s => s.symbol.includes(query) || s.name.includes(query));
  if (_pagedScope()) {
    const start = (State.aStockPage - 1) * State.aStockPageSize;
    list = list.slice(start, start + State.aStockPageSize);
  }
  return list.map(s => s.symbol);
}

/** 只重画排序箭头/高亮，不重建表头（近7日要先拉数据，别让人以为点了没反应）。 */function _paintSortInd() {
  document.querySelectorAll('#stock-table-wrap thead th').forEach(th => {
    const on = !!_sortKey && th.dataset.sort === _sortKey && !!_sortDir;
    th.classList.toggle('sorted', on);
    const i = th.querySelector('.sort-ind');
    if (i) i.textContent = on ? (_sortDir > 0 ? '▼' : '▲') : '';
  });
}

/** 服务端排序/切板块要等一次往返（0.7～2s），给表格降个透明度，
 *  否则点完表头箭头变了、行还是旧数字，看着像没生效。 */
function _setBusy(on) {
  const wrap = document.getElementById('stock-table-wrap');
  if (wrap) wrap.classList.toggle('q-loading', !!on);
}

/**
 * 应用某一列的排序（表头菜单里的「升序 / 降序」调它，dir=1 降序、-1 升序、0 取消）。
 * 关键分叉：多数列交给服务端（新浪排行接口）排，排的是**全市场 5500+ 只**；
 * 振幅 / 量比 / 近7日 / 板块 / 行业 / 类型 / 性质这些字段新浪排行接口没有，只能排当前页（col.local）。
 */
async function _setSort(id, dir) {
  const col = _A_COLS[id];
  if (!col) return;
  _sortKey = dir ? id : '';
  _sortDir = dir ? (dir > 0 ? 1 : -1) : 0;
  _paintSortInd();

  // 只有「全量 + 无搜索词 + 服务端有该字段」才让后端排全市场；
  // 自选/东财自选/搜索结果本来就是本地一小撮，直接页内排。
  const serverSide = !col.local
    && State.aStockScope === 'all'
    && !State.searchQuery.trim()
    && !!State.quotes['A股'] && State.quotes['A股'].length > 0;

  if (!serverSide) {
    // 近7日 / 行业这两列得先有值，否则整列 null，点了看着没反应。
    // 只补**表格里已经渲染出来的行**：`_pageCodes()` 在东财自选下给的是整份名单
    // （889 只），照它一次拉 5 批 ≈ 40s，而排序只排显示出来的那些。
    const codes = _renderedCodes();
    if (_sortKey === 'd7') await loadRange7(codes);
    if (_sortKey === 'industry') await loadSectors(codes);
    renderAStockList();
    return;
  }

  State.aStockSort = _sortKey;                                   // '' = 回到默认（代码升序）
  State.aStockOrder = _sortDir === 1 ? 'desc' : 'asc';
  State.aStockPage = 1;
  _setBusy(true);
  try {
    await loadQuotes('A股', { scope: 'all', page: 1, pageSize: State.aStockPageSize });
  } finally {
    _setBusy(false);
  }
  renderQuoteTable();
  const wrap = document.getElementById('stock-table-wrap');
  if (wrap) wrap.scrollTop = 0;                                  // 换排序回到顶部
}

// ── 列筛选 / 表头菜单 ─────────────────────────────────────────────────────
// 服务端排行接口只认固定几个字段，不支持任意条件，所以筛选作用在**当前已加载的行**上，
// 计数条会写清「已加载 N 行内筛出 M 行」，不会假装是全市场筛选。
const _filters = new Map();   // colId -> {mode:'vals', vals:Set} | {mode:'num', op, v} | {mode:'txt', v}
let _lastRows = [];           // 上次渲染用的未筛选行，表头菜单统计候选取值用

const _NUM_COLS = new Set(['price', 'pct', 'chg', 'open', 'high', 'low', 'vol', 'amount',
                           'amp', 'turn', 'vr', 'pe', 'd7', 'mcap', 'fmcap', 'pb']);

/** 单元格的「筛选文本」——必须和表格里显示的一致，用户勾的才和看到的对得上。 */
function _filterText(q, id) {
  if (id === 'kind') return _KIND_FULL[_kindOf(q.symbol)] || '';
  if (id === 'tpos') return _tplus(q) || '';
  if (id === 'name') return String(q.name || '');
  if (id === 'code') return String(q.symbol || '');
  const v = _sortVal(q, id);
  if (v == null) return '';
  return typeof v === 'string' ? v : String(v);
}

/** 单列筛选匹配。`get` 可选：{ text(item), val(item) } —— 涨停板/红利股自己的列
 *  （封板时间、连板、股息率…）不在 _sortVal 的 switch 里，得由调用方把自己那套传进来。 */
/** 计数行只在「A 股自己的 scope」下由 market.js 写。
 *  红利股 / 涨停板复用同一根工具栏的 #market-count，但各有自己的统计与刷新入口；
 *  A 股这边晚到的 loadQuotes / 分页响应会把别人的统计整行覆盖掉（实测切到红利后
 *  被刷成「自选共 5605 支」，AI 分析链接和「重新筛选」一起消失），所以这里直接不写。 */
const _PAGE_SCOPES = ['dividend', 'limit_up', 'hot_sector', 'recommend'];

function _countEl() {
  if (_PAGE_SCOPES.includes(State.aStockScope)) return null;
  return document.getElementById('market-count');
}

function _filterMatch(q, id, f, get) {
  const tf = (get && get.text) || (x => _filterText(x, id));
  const vf = (get && get.val) || (x => _sortVal(x, id));
  if (f.mode === 'txt') {
    return String(tf(q)).toLowerCase().includes(f.v.toLowerCase());
  }
  if (f.mode === 'num') {
    const v0 = vf(q);
    if (v0 == null) return false;
    const n = Number(v0);
    if (isNaN(n)) return false;
    if (f.op === '>=') return n >= f.v;
    if (f.op === '<=') return n <= f.v;
    if (f.op === '>') return n > f.v;
    if (f.op === '<') return n < f.v;
    return Math.abs(n - f.v) < 1e-9;
  }
  return f.vals.has(tf(q));
}

function _applyFilters(rows) {
  if (!_filters.size) return rows;
  const list = [..._filters.entries()];
  return rows.filter(q => list.every(([id, f]) => _filterMatch(q, id, f)));
}

/** 计数条上的筛选摘要（「行业=半导体,银行」），一眼能看出当前套了什么条件。 */
function _filterSummary() {
  if (!_filters.size) return '';
  const parts = [];
  _filters.forEach((f, id) => {
    const label = (_A_COLS[id] || {}).label || id;
    if (f.mode === 'txt') parts.push(`${label}含「${f.v}」`);
    else if (f.mode === 'num') parts.push(`${label}${f.op}${f.v}`);
    else parts.push(`${label}=${[...f.vals].join('/')}`);
  });
  return parts.join('，');
}

// ── 表头菜单：筛选 / ? / 升序 / 降序 ───────────────────────────────────────
// 菜单本体在 modules/th_menu.js（涨停板也用同一份），这里只负责把「这一列的数据 + 回调」喂进去：
//   values   —— 该列在已加载行里的取值分布，勾选列表用
//   onSort   —— 服务端/页内排序都走 _setSort
//   onFilter —— 写进 _filters 后重画表格（筛选只作用于已加载的行，见文件头的说明）
// 例外：板块列。它单选时直接改服务端 node（setStockBoard），才是「全市场按板块筛」；
// 页内筛只有已加载的 50 行，筛创业板会得出「只剩 3 只」这种假结论。
const _BOARD_KEYS = ['sh', 'sz', 'cyb', 'kcb', 'bj'];
const _boardCodeOf = label =>
  _BOARD_KEYS.find(k => _BOARD_FULL[k] === label) || '';

/** 板块列筛选：单选 → 服务端 node；多选 → 服务端一次只认一个 node，退化成页内筛。 */
function _applyBoardFilter(f) {
  const codes = (f && f.mode === 'vals')
    ? [...f.vals].map(_boardCodeOf).filter(Boolean) : [];
  _filters.delete('board');
  if (codes.length === 1) { setStockBoard(codes[0]); return; }
  if (codes.length > 1) { _filters.set('board', f); renderAStockList(); return; }
  if (State.aStockBoard !== 'all') { setStockBoard('all'); return; }
  renderAStockList();
}

function _openThMenu(th, id) {
  const col = _A_COLS[id];
  if (!col) return;
  const values = new Map();
  if (id === 'board') {
    // 固定全集：正按「创业板」筛时池子里只有创业板，用已加载行统计就换不了板块了。
    // 计数给空串 —— 板块是服务端筛的，页内计数会误导（会显示 0）。
    _BOARD_KEYS.forEach(k => values.set(_BOARD_FULL[k], ''));
  } else {
    (_lastRows || []).forEach(q => {
      const t = _filterText(q, id);
      if (t === '') return;
      values.set(t, (values.get(t) || 0) + 1);
    });
  }
  const srvBoard = id === 'board' && State.aStockBoard !== 'all' ? State.aStockBoard : '';
  openThMenu(th, {
    id,
    label: col.label,
    tip: col.tip,
    hint: id === 'board' ? '全市场筛选（服务端）' : (col.local ? '页内排序/筛选' : '全市场排序'),
    numeric: _NUM_COLS.has(id),
    values,
    curDir: _sortKey === id ? _sortDir : 0,
    curFilter: _filters.get(id)
      || (srvBoard ? { mode: 'vals', vals: new Set([_BOARD_FULL[srvBoard]]) } : null),
    onSort: (dir) => _setSort(id, dir),
    onFilter: (f) => {
      if (id === 'board') { _applyBoardFilter(f); return; }
      if (f) _filters.set(id, f); else _filters.delete(id);
      renderAStockList();
    },
  });
}

// 菜单的「点别处 / Esc 收起」由 th_menu.js 统一处理，这里不用再挂 document 监听。

/** 板块筛选（全部/沪/深/创业/科创/北证）：走服务端 node，顺带让排序在板块内也成立。 *  「全量 A 股」胶囊去掉后，这条也是从东财自选/红利股回到全量的入口 —— 点任何板块都先切回全量。 */
export async function setStockBoard(board) {
  if (!['all', 'sh', 'sz', 'cyb', 'kcb', 'bj'].includes(board)) return;
  State.aStockBoard = board;
  State.aStockPage = 1;
  if (State.aStockScope !== 'all') {
    // 自选/红利股下点板块 = 先回全量（否则筛选套在自选列表上，出来的结果没法解释）
    State.aStockScope = 'all';
    State.searchQuery = '';
    const searchEl = document.getElementById('market-search');
    if (searchEl) searchEl.value = '';
    updateSearchClearBtn();
    // 四个整页面板一起收（原来只关了红利/涨停板，热门板块、明日推荐会留在屏上，
    // 于是「点全部 → 表格回来了但热门板块面板还盖着」）。
    ['limitup-panel', 'dividend-panel', 'hotsector-panel', 'recommend-panel'].forEach(id => {
      const el = document.getElementById(id);
      if (el) el.style.display = 'none';
    });
    const mv = document.getElementById('view-market');
    if (mv) ['lu-mode', 'div-mode', 'hs-mode', 'rec-mode'].forEach(c => mv.classList.remove(c));
    if (typeof window.closeFeaturePanel === 'function') window.closeFeaturePanel();
    const toolbar = document.getElementById('market-toolbar');
    if (toolbar) toolbar.style.display = '';
  }
  updateAStockSubtabs();
  _syncBoardTabs();
  _setBusy(true);
  try {
    await loadAllAStocksIfNeeded();
    await loadQuotes('A股', { scope: 'all', page: 1, pageSize: State.aStockPageSize });
  } finally {
    _setBusy(false);
  }
  renderQuoteTable();
  const wrap = document.getElementById('stock-table-wrap');
  if (wrap) wrap.scrollTop = 0;
}

const INDEX_KLINE_SYMBOL = {
  '000001': 'sh000001',
  '399001': 'sz399001',
  '399006': 'sz399006',
  'HSI':    'hkHSI',
};

/* 期货 tab 顶栏：用四大股指期货顶掉上证/深证/创业板/恒生。
   期货表和顶栏共用 State.quotes['期货']，切 tab / 15s 轮询后都会重画一次。 */
const FUT_BAR_KEYS = [
  ['nf_IF0', '沪深300期指'],
  ['nf_IH0', '上证50期指'],
  ['nf_IC0', '中证500期指'],
  ['nf_IM0', '中证1000期指'],
];
export function renderFuturesIndexBar() {
  const bar = document.getElementById('index-bar');
  if (!bar) return;
  bar.dataset.owner = 'futures';
  const list = State.quotes['期货'] || [];
  if (!list.length) {
    bar.innerHTML = '<div class="idx-item" style="color:var(--text3)">期货行情加载中…</div>';
    return;
  }
  const bySym = new Map(list.map(q => [String(q.symbol || ''), q]));
  const picks = FUT_BAR_KEYS.map(([sym, label]) => {
    const q = bySym.get(sym);
    return q ? { q, label } : null;
  }).filter(Boolean);
  // 股指期货整组缺失（数据源改口径）时退回前四只有报价的合约，别让顶栏空着
  const rest = list.filter(q => q && q.price != null
    && !FUT_BAR_KEYS.some(([s]) => s === String(q.symbol || '')));
  for (let i = 0; picks.length < 4 && i < rest.length; i++) {
    picks.push({ q: rest[i], label: rest[i].name || rest[i].symbol });
  }
  bar.innerHTML = picks.map(({ q, label }) => {
    const cls = colorClass(q.change_pct);
    const d = _futDec(q.price, q.digits);
    return `<div class="idx-item" style="cursor:pointer;" title="点击查看 ${q.name || label} 日K"
        onclick="showIndexDetail('${q.symbol}','${q.name || label}')">
      <span class="idx-name">${label}</span>
      <span class="idx-price ${cls}">${fmt(q.price, d)}</span>
      <span class="idx-chg ${cls}">${pctStr(q.change_pct)}</span>
    </div>`;
  }).join('');
}

export function renderIndexBar() {
  const bar = document.getElementById('index-bar');
  if (!bar) return;
  // 美股 / 贵金属 / 期货 各自接管这条栏（美股渲染道指/纳指/标普500；贵金属渲染国际金价/国内金价/汇率/金银比；
  // 期货渲染四大股指期货）。A股 的 30s 轮询（admin.js startPolling）和手动刷新都会走到这里，
  // 必须无条件让路，否则每隔一轮就把占用方的内容刷回上证/深证。切回其它市场时 currentMarket 已变，这里照常重画。
  if (State.currentMarket === '美股' || State.currentMarket === '黄金') return;
  if (State.currentMarket === '期货') { renderFuturesIndexBar(); return; }
  delete bar.dataset.owner;
  if (!State.indices || State.indices.length === 0) {
    bar.innerHTML = '<div class="idx-item" style="color:var(--text3)">指数数据暂不可用</div>';
    return;
  }
  bar.innerHTML = State.indices.map(idx => {
    const cls = colorClass(idx.change_pct);
    const priceStr = idx.price === 0
      ? '<span class="idx-price" style="color:var(--text3)">--</span>'
      : `<span class="idx-price ${cls}">${fmt(idx.price)}</span>`;
    const chgStr = idx.price === 0
      ? '<span class="idx-chg" style="color:var(--text3)">--</span>'
      : `<span class="idx-chg ${cls}">${pctStr(idx.change_pct)}</span>`;
    const klineSym = INDEX_KLINE_SYMBOL[idx.symbol] || idx.symbol;
    return `<div class="idx-item" style="cursor:pointer;" onclick="showIndexDetail('${klineSym}','${idx.name}')">
      <span class="idx-name">${idx.name}</span>
      ${priceStr}
      ${chgStr}
    </div>`;
  }).join('');
}

export function updateSearchClearBtn() {
  const clearBtn = document.getElementById('market-search-clear');
  if (clearBtn) clearBtn.style.display = State.searchQuery ? '' : 'none';
}

/** 板块筛选条：「全量 A 股」胶囊去掉后，「全部」兼任回到全量的入口，所以 A 股这边一直显示
 *  （非全量 scope 淡化、无选中项，提示当前没在按板块筛）。
 *  涨停板 / 红利股整条藏掉：这两页是独立数据集（涨停池 / 选股器结果），
 *  board 是服务端排行接口的过滤参数，对它们不生效 —— 留着就是一排点了没反应的按钮。 */
function _syncBoardTabs() {
  const el = document.getElementById('board-tabs');
  if (!el) return;
  const sc = State.aStockScope;
  // 四个整页面板下也留着这条：它现在只剩「全部」一颗，是「回到全量 A 股」的唯一入口。
  // （2026-11-18 晚藏掉过，用户点了涨停板/红利/热门/明日之后回不去了。）
  el.style.display = '';
  const isAll = sc === 'all';
  el.classList.toggle('is-off', !isAll);
  el.querySelectorAll('.board-btn').forEach(b =>
    b.classList.toggle('active', isAll && b.dataset.board === State.aStockBoard));
}

export function updateAStockSubtabs() {
  const sc = State.aStockScope;
  document.querySelectorAll('#top-scope-tabs .scope-pill').forEach(btn => {
    btn.classList.toggle('active', btn.dataset.scope === sc);
  });
  // 热门板块 / 明日推荐是点 feat-btn 进来的（data-feat），原来只有浮层那套会点亮它们，
  // 改成 scope 之后要在这里同步；板块气泡仍是浮层，选中态由 toggleFeaturePanel 管。
  document.querySelectorAll('.feat-btn[data-feat="hot_sectors"], .feat-btn[data-feat="recommend"]')
    .forEach(btn => {
      const want = btn.dataset.feat === 'hot_sectors' ? 'hot_sector' : 'recommend';
      btn.classList.toggle('active', sc === want);
    });
  _syncBoardTabs();      // scope 变了板块条的选中态/淡化也要跟着变
}

// 需要分页的 scope：全量 / 东财自选（几百上千只）；本地自选就那么几只，不翻页
function _pagedScope() {
  return State.aStockScope === 'all' || State.aStockScope === 'emwatch';
}
function _scopeLabel() {
  return State.aStockScope === 'all' ? '全量'
    : (State.aStockScope === 'emwatch' ? '东财自选' : '自选');
}
function _scopeEmpty() {
  return State.aStockScope === 'all' ? '全量股票列表暂无数据'
    : (State.aStockScope === 'emwatch' ? '东财自选里没有 A 股（客户端未登录，或自选只加了港美股）'
                                       : '暂无 A 股自选股，请先到「自选」页添加');
}

export function renderQuoteTable() {
  _syncMarketUpdated();   // 首屏别等 5s 轮询，「更新于」一开始就该有值
  // 胶囊按钮也跟状态走（localStorage 里可能是 card/table 任一个）
  document.querySelectorAll('#view-mode-tabs .view-mode-btn').forEach(b =>
    b.classList.toggle('active', b.dataset.mode === _stockViewMode)
  );
  if (State.currentMarket === 'A股') {
    _stockViewMode === 'table' ? renderAStockList() : renderAStockCards();
  } else {
    renderMarketQuotes();
  }
}

// 卡片：一次画多少张 / 上限。滚动到底再续 50 张。
const CARD_STEP = 50;
const CARD_MAX = 500;
let _cardSig = '';        // scope|board|query 变了就重置，否则沿用已加载数量
let _cardLimit = CARD_STEP;   // 当前打算显示多少张（<= DOM 里已画的张数）

export function renderAStockCards() {
  const grid = document.getElementById('stock-grid');
  const tableWrap = document.getElementById('stock-table-wrap');
  if (!grid || !tableWrap) { renderAStockList(); return; }
  grid.style.display = '';
  tableWrap.style.display = 'none';
  const tierEl = document.getElementById('table-tier');
  if (tierEl) tierEl.style.display = 'none';   // 档位只对表格有意义
  // 板块筛选条两种视图都保留
  _syncBoardTabs();

  const query = State.searchQuery.trim().toLowerCase();
  const sig = `${State.aStockScope}|${State.aStockBoard}|${query}`;
  if (sig !== _cardSig) { _cardSig = sig; _cardLimit = CARD_STEP; }
  // 全量 / 东财自选都按「服务端已加载到第几页」出卡（滚动到底再要下一页）；
  // 本地自选 / 搜索结果：本地列表，本来就小，一次给全。
  const serverPaged = _cardServerPaged();
  const pool = _cardPool();
  const totalCount = State.aStockScope === 'all'
    ? (State.aStockTotal || pool.length)
    : (State.aStockScope === 'emwatch' ? (State.emWatchTotal || State.stockList.length || pool.length)
                                       : pool.length);
  const display = pool.slice(0, _cardLimit);

  const countEl = _countEl();
  if (countEl) {
    const scopeText = _scopeLabel();
    const boardTxt = State.aStockScope === 'all' && State.aStockBoard !== 'all'
      ? `（${_BOARD_FULL[State.aStockBoard] || ''}）` : '';
    const capTxt = (display.length >= CARD_MAX && totalCount > display.length)
      ? ` · 到上限 ${CARD_MAX}（用搜索或板块缩小范围）` : '';
    countEl.innerHTML = query
      ? `${scopeText}搜索到 ${totalCount} 支，已加载 ${display.length}`
      : `${scopeText}${boardTxt}共 ${totalCount} 支 · 已加载 ${display.length}${capTxt}`;
  }

  if (display.length === 0) {
    _disposeCards(grid);
    /* 同表格：请求还在飞就留白，别把「还没回来」写成「暂无数据」 */
    if (window.UIProgress && UIProgress.busy && UIProgress.busy()) {
      grid.innerHTML = '';
      return;
    }
    grid.innerHTML = `<div class="card-empty">${_scopeEmpty()}</div>`;
    return;
  }

  _disposeCards(grid);                 // 整墙重绘前先把 ECharts 实例销毁，否则内存只涨不落
  grid.innerHTML = display.map(q => buildStockCard(q)).join('');
  _bindCardEvents(grid);
  _bindCardScroll(grid, serverPaged);
  _observeCards(grid);
  _cardAutoFill(grid, serverPaged);
}

/** 重绘前清场：观察器断开 + 每张卡的 ECharts 销毁。 */
function _disposeCards(grid) {
  if (_cardObserver) { _cardObserver.disconnect(); _cardObserver = null; }
  grid.querySelectorAll('.sc-spark').forEach(el => {
    const inst = window.echarts && echarts.getInstanceByDom(el);
    if (inst) inst.dispose();
  });
  _cardKline.clear();
}

/** 再续一屏卡片：只往后面追加，已经画好的 K 线不动（整表重绘会把 ECharts 全销毁重建，很卡）。
 *  返回 true 表示确实追加到了新卡片。 */
function _appendCards(grid, serverPaged) {
  const pool = _cardPool();
  const have = grid.querySelectorAll('.stock-card').length;
  const next = pool.slice(have, _cardLimit);
  if (!next.length) return false;
  grid.insertAdjacentHTML('beforeend', next.map(q => buildStockCard(q)).join(''));
  _bindCardEvents(grid);
  _observeCards(grid);
  // 行业只为卡片标题的 tooltip 服务，异步补、不挡渲染（表格模式同一份缓存）
  _ensureSectors(next.map(q => String(q.symbol || '')), [{ id: 'industry' }]);
  const countEl = _countEl();
  if (countEl) {
    const total = State.aStockScope === 'all'
      ? (State.aStockTotal || pool.length)
      : (State.aStockScope === 'emwatch' ? (State.emWatchTotal || State.stockList.length || pool.length)
                                         : pool.length);
    const shown = have + next.length;
    const boardTxt = State.aStockScope === 'all' && State.aStockBoard !== 'all'
      ? `（${_BOARD_FULL[State.aStockBoard] || ''}）` : '';
    const capTxt = (shown >= CARD_MAX && total > shown)
      ? ` · 到上限 ${CARD_MAX}（用搜索或板块缩小范围）` : '';
    countEl.innerHTML = `${_scopeLabel()}${boardTxt}共 ${total} 支 · 已加载 ${shown}${capTxt}`;
  }
  _cardAutoFill(grid, serverPaged);
  return true;
}

/** 一屏没填满（宽屏、卡片小）就自己再要一批，不然用户看不到滚动条、以为只有 50 只。
 *  另外「停在底部」也要再要一批：滚太快时滚动事件只来一次，加载回来人还在底部，
 *  不补的话要再手动滚一下才继续（实测过，表格和卡片都会卡这一下）。 */
let _cardFillTimer = null;
function _cardAutoFill(grid, serverPaged) {
  clearTimeout(_cardFillTimer);
  if (!serverPaged) return;
  _cardFillTimer = setTimeout(async () => {
    if (_stockViewMode !== 'card' || !_moreAvailable() || _loadingMore) return;
    const notScrollable = grid.scrollHeight - grid.clientHeight <= 80;
    const atBottom = grid.scrollTop + grid.clientHeight >= grid.scrollHeight - 120;
    if (!notScrollable && !atBottom) return;
    const have = grid.querySelectorAll('.stock-card').length;
    if (have >= CARD_MAX) return;
    _cardLimit = Math.min(CARD_MAX, have + CARD_STEP);
    const ok = await loadMoreAStock({ render: false });
    if (!ok || _stockViewMode !== 'card') return;
    const g = document.getElementById('stock-grid');
    if (g) _appendCards(g, _cardServerPaged());
  }, 80);
}

function _bindCardEvents(grid) {
  grid.querySelectorAll('.stock-card:not([data-bound])').forEach(card => {
    card.dataset.bound = '1';
    card.addEventListener('click', () => {
      const symbol = card.dataset.symbol;
      const name = card.dataset.name;
      if (!State.stockData[symbol] || !State.stockData[symbol].price) {
        import('./data.js').then(m => m.loadSingleQuote(symbol));
      }
      showDetailView(symbol, name);
    });
  });
}

function _cardServerPaged() {
  const scope = State.aStockScope;
  return (scope === 'all' || scope === 'emwatch') && !State.searchQuery.trim();
}

/** 卡片数据源。
 *  全量：后端这一页一页的行情（页面池）；东财自选：本地名单前「已加载页 × 每页条数」条，
 *  行情从 stockData 补，缺的显示「点击加载行情」，滚到底再由 loadMoreAStock 灌下一页。 */
function _cardPool() {
  const query = State.searchQuery.trim().toLowerCase();
  const scope = State.aStockScope;
  if (scope === 'all') {
    // 表格里设了列筛选，切到卡片也要一致（否则同一份数据两种看法）
    const all = State.quotes['A股'] || [];
    return _filters.size ? _applyFilters(all.filter(q => q && q.price)) : all;
  }
  let list = State.stockList;
  if (scope === 'emwatch' && !query) {
    const size = Math.max(1, State.aStockPage) * State.aStockPageSize;
    list = list.slice(0, size);
  } else if (query) {
    list = list.filter(s => s.symbol.includes(query) || s.name.includes(query));
  }
  const pool = list.map(s => State.stockData[s.symbol] || { symbol: s.symbol, name: s.name, price: null });
  return _filters.size ? _applyFilters(pool.filter(q => q && q.price)) : pool;
}

function _bindCardScroll(grid, serverPaged) {
  if (grid.dataset.scrollBound === '1') return;
  grid.dataset.scrollBound = '1';
  grid.addEventListener('scroll', () => {
    if (grid.scrollTop + grid.clientHeight < grid.scrollHeight - 300) return;
    const have = grid.querySelectorAll('.stock-card').length;
    if (have >= CARD_MAX) return;
    // 本地池还有没画的 → 直接续
    if (_cardLimit > have && _appendCards(grid, serverPaged)) return;
    // 本地池抽干了（服务端那页去重后不足 CARD_STEP 条，_cardLimit 会比实际多）→ 继续问服务端
    if (!serverPaged || !_moreAvailable() || _loadingMore) return;
    _cardLimit = Math.min(CARD_MAX, have + CARD_STEP);
    _moreCards(grid);
  }, { passive: true });
}

/** 服务端拉下一批，回来只追加卡片（不整墙重绘，已画的 K 线保留）。 */
async function _moreCards(grid) {
  const ok = await loadMoreAStock({ render: false });
  if (!ok) return;
  if (_stockViewMode !== 'card') return;      // 期间用户切到表格了，上面已经自己重画
  const g = document.getElementById('stock-grid');
  if (g !== grid || g.style.display === 'none') return;
  _appendCards(g, _cardServerPaged());
}

// ── 卡片小 K 线：只画进入视口的，滚出去就 dispose，避免几百个 ECharts 实例把内存吃光 ──
let _cardObserver = null;
const _cardKline = new Map();      // symbol → 是否已经画过

function _observeCards(grid) {
  if (!('IntersectionObserver' in window)) {
    _queueDraw(Array.from(grid.querySelectorAll('.stock-card')));
    return;
  }
  if (!_cardObserver) {
    _cardObserver = new IntersectionObserver(entries => {
      const entering = [];
      entries.forEach(en => {
        const card = en.target;
        if (en.isIntersecting) entering.push(card);
        else _dropCardKline(card);
      });
      if (entering.length) _queueDraw(entering);
    }, { root: grid, rootMargin: '240px 0px' });
  }
  grid.querySelectorAll('.stock-card:not([data-obs])').forEach(c => {
    c.dataset.obs = '1';
    _cardObserver.observe(c);
  });
}

// 一次滚动会同时进十几张卡：把它们攒 60ms 合成一次批量请求，别一张卡打一次上游
const _drawQueue = new Set();
let _drawTimer = null;
function _queueDraw(cards) {
  cards.forEach(c => _drawQueue.add(c));
  clearTimeout(_drawTimer);
  _drawTimer = setTimeout(async () => {
    const list = Array.from(_drawQueue).filter(c => c.isConnected);
    _drawQueue.clear();
    if (!list.length) return;
    const codes = list.map(c => c.dataset.symbol).filter(Boolean).slice(0, 60);
    try { await loadKlineBatch(codes, 30); } catch (_) { /* 失败就让单只兜底 */ }
    list.forEach(c => { if (c.isConnected) _drawCardKline(c); });
  }, 60);
}

function _dropCardKline(card) {
  const el = card.querySelector('.sc-spark');
  if (!el) return;
  const inst = window.echarts ? echarts.getInstanceByDom(el) : null;
  if (inst) inst.dispose();
  el.dataset.drawn = '';             // 滚回来要能重画
  _cardKline.delete(card.dataset.symbol);
}

async function _drawCardKline(card) {
  const symbol = card.dataset.symbol;
  const el = card.querySelector('.sc-spark');
  if (!el || el.dataset.drawn === '1') return;
  if (!window.echarts) return;
  el.dataset.drawn = '1';
  try {
    const kl = await loadKline(symbol, 30);
    if (el.dataset.drawn !== '1') return;          // 已经滚出去被回收了
    if (!kl || kl.length < 2) {
      el.innerHTML = '<span class="sc-nochart">无K线</span>';
      return;
    }
    const bars = kl.map(k => [k.open, k.close, k.low, k.high]);
    const inst = echarts.getInstanceByDom(el) || echarts.init(el);
    inst.setOption({
      backgroundColor: 'transparent',
      animation: false,
      grid: { left: 0, right: 0, top: 4, bottom: 0 },
      xAxis: { type: 'category', show: false, data: kl.map(k => k.date),
               boundaryGap: true },
      yAxis: { type: 'value', show: false, scale: true },
      tooltip: {
        trigger: 'axis', axisPointer: { type: 'none' },
        backgroundColor: 'rgba(20,22,26,.92)', borderWidth: 0,
        textStyle: { color: '#e6e6e6', fontSize: 11 },
        formatter: p => {
          const i = p[0].dataIndex, k = kl[i];
          return `${k.date}<br/>开 ${k.open}　收 ${k.close}<br/>高 ${k.high}　低 ${k.low}`;
        },
      },
      series: [{
        type: 'candlestick', data: bars, barMaxWidth: 8,
        itemStyle: {
          color: '#f85149', color0: '#3fb950',          // 阳线红 / 阴线绿（A股习惯）
          borderColor: '#f85149', borderColor0: '#3fb950',
        },
      }],
    }, true);
    _cardKline.set(symbol, true);
  } catch (e) {
    el.dataset.drawn = '';
  }
}

function buildStockCard(q) {
  const hasPrice = q.price != null && q.price !== 0;
  const cls = hasPrice ? colorClass(q.change_pct) : 'flat';
  const chgAmt = (hasPrice && q.prev_close) ? q.price - q.prev_close : null;
  const name = q.name || '';
  const inWatchlist = (State.watchCodes || []).indexOf(q.symbol) >= 0;
  const addBtn = inWatchlist ? '' :
    `<button class="sc-add-btn" title="加自选" onclick="event.stopPropagation();addToWatchlist('${q.symbol}','${name.replace(/'/g, '')}')">+</button>`;
  // 卡片头补一枚板块角标（沪/深/创/科/北/沪基/深基），跟表格「板块」列同一套判定
  const bd = q.board || _boardOf(q.symbol);
  const boardTag = (bd && bd !== 'other')
    ? `<span class="sc-tag b-${bd}" title="${_BOARD_FULL[bd] || bd}">${_BOARD_TXT[bd] || ''}</span>` : '';
  const ind = (State.sectors[q.symbol] || {}).ind || '';
  const nameTip = ind ? `${name} · ${ind}` : name;
  return `<div class="stock-card" data-symbol="${q.symbol}" data-name="${name.replace(/"/g, '')}">
    <div class="sc-header">
      <span class="sc-code">${q.symbol}</span>${boardTag}
      <span class="sc-name" title="${nameTip}">${name || '—'}</span>
      ${addBtn}
    </div>
    <div class="sc-price ${cls}">${hasPrice ? fmt(q.price) : '—'}</div>
    <div class="sc-chart"><div class="sc-spark"></div><span class="sc-ktag">日K</span></div>
    <div class="sc-footer">${hasPrice
      ? `<span class="sc-pct ${cls}">${pctStr(q.change_pct)}</span>
         <span class="sc-amt ${cls}">${chgAmt >= 0 ? '+' : ''}${fmt(chgAmt)}</span>`
      : '<span class="sc-nodata">点击加载行情</span>'}</div>
  </div>`;
}

export async function addToWatchlist(symbol, name) {
  try {
    const { apiPost } = await import('./api.js');
    const { showToast } = await import('./utils.js');
    const data = await apiPost('/api/watchlist', { symbol, market: 'A股', name });
    if (!State.watchCodes) State.watchCodes = [];
    if (State.watchCodes.indexOf(symbol) < 0) State.watchCodes.push(symbol);
    // 自选视图要出现这一行；全量视图的 stockList 是 5000+ 全名单，别往里塞
    if (State.aStockScope !== 'all') State.stockList.push({ symbol, name: data.name || name });
    showToast(`已加自选：${data.name || name}`, 'success');
    // 卡片模式只把这个「+」摘掉，不整墙重绘（重绘会把已画的 K 线全销毁）
    const btn = document.querySelector(`#stock-grid .stock-card[data-symbol="${symbol}"] .sc-add-btn`);
    if (btn) btn.remove();
    else renderQuoteTable();
  } catch (e) {
    const { showToast } = await import('./utils.js');
    showToast(`添加失败：${e.message}`, 'error');
  }
}

// 判断是否在交易时间（工作日 9:30-15:00，含午休合并为连续判断）
function _isTradingHours() {
  const now = new Date();
  const day = now.getDay(); // 0=Sun, 6=Sat
  if (day === 0 || day === 6) return false;
  const h = now.getHours(), m = now.getMinutes();
  const t = h * 60 + m;
  return (t >= 9 * 60 + 30 && t <= 15 * 60);
}

export function isTradingHours() {
  return _isTradingHours();
}

/* 行情时效状态徽标 —— 2026-11-22 按老大要求从工具栏整颗去掉。
 *
 * 原来胶囊行右侧挂着一颗「🟢 实时行情 / ⏸ 非交易时段 / ⚠ 行情获取失败」的徽标，
 * 失败态还会把整行撑成两行、把右边的搜索框挤走。现在工具栏不显示任何状态文字：
 *   - 成功：什么都不显示（左侧栏底部还有一颗「实时行情 / 后端离线」指示灯）
 *   - 失败：弹一次 toast，且只在「成功过之后又失败」那一下弹，避免 30 秒轮询反复弹
 * 状态本身照旧记在 State.quotesOk / State.quotesTs 上，别处还要用，不要删。
 */
let _quoteErrNotified = false;

/** 「更新于 hh:mm:ss」胶囊（2026-11-22 晚新增，和美股 #us-ts 同款）。
 *  语义只有一条：本机最后一次**成功**拿到行情的时刻，不是交易所成交时间 ——
 *  tooltip 里也这么写，别让人误以为收盘后还在跳就是实时。
 *  失败态不往这里画（那会有歧义：时间还停在旧值），失败仍然只走一次 toast。 */
function _syncMarketUpdated() {
  const el = document.getElementById('market-updated');
  if (!el) return;
  if (!State.quotesTs) { el.textContent = '更新于 —'; return; }
  const d = new Date(State.quotesTs * 1000);
  const p = n => String(n).padStart(2, '0');
  const hms = `${p(d.getHours())}:${p(d.getMinutes())}:${p(d.getSeconds())}`;
  el.textContent = `更新于 ${hms}`;
  el.title = `本机最后一次成功拿到行情的时刻 ${hms}（不是交易所成交时间；行情每 5 秒自动刷新）`;
}

export function updateQuoteStatus() {
  _syncMarketUpdated();
  if (State.quotesOk) { _quoteErrNotified = false; return; }
  // 刚打开页面、一次都还没成功过时不弹：那是「还没回来」不是「失败了」，
  // 左侧栏的「后端离线」灯和表格空态已经说明情况，再弹就是吓人。
  if (!State.quotesTs || _quoteErrNotified) return;
  _quoteErrNotified = true;
  showToast('行情获取失败：暂时访问不到行情源，稍后会自动重试', 'error');
}

/** 表头：按当前档位重画，点击整列排序。首次进来先把原 12 列表头存起来给港美股用。
 *  排序键就是列 id（c.id）——后端 _SINA_SORT 也按列 id 映射，别再用行情字段名。 */
function _renderAHead(cols) {
  const thead = document.querySelector('#stock-table-wrap thead');
  if (!thead) return;
  if (thead.dataset.orig == null) thead.dataset.orig = thead.innerHTML;
  thead.innerHTML = '<tr>' + cols.map(c => {
    const on = _sortKey === c.id && !!_sortDir;
    const ind = on ? (_sortDir > 0 ? '▼' : '▲') : '';
    // 板块的「筛选中」态由服务端 node 表示（State.aStockBoard），不在 _filters 里
    const filt = _filters.has(c.id) || (c.id === 'board' && State.aStockBoard !== 'all');
    const menuTip = `点开${c.label}菜单：筛选 / 说明 / 升序 / 降序`;
    return `<th class="${c.num ? 'num' : ''}${on ? ' sorted' : ''}${c.local ? ' q-local' : ''}`
      + `${filt ? ' has-filter' : ''}" data-sort="${c.id}" style="width:${c.w}px" title="${menuTip}">`
      + `${c.label}${c.tip ? `<span class="qth" data-tip="${c.tip}">?</span>` : ''}`
      + `<i class="sort-ind">${ind}</i></th>`;
  }).join('') + '</tr>';
  thead.querySelectorAll('th').forEach(th => {
    th.addEventListener('click', (ev) => {
      ev.stopPropagation();
      _openThMenu(th, th.dataset.sort);
    });
  });
  // 列宽之和当下限：宽屏撑满，窄屏横向滚动（按比例压缩会把「流通市值」这类挤成一团）
  const tbl = thead.closest('table');
  if (tbl) {
    tbl.style.minWidth = cols.reduce((a, c) => a + c.w, 0) + 'px';
    _syncStickyOffset(tbl);
  }
}

/** 冻结第二列的 left 偏移 = 第一列实际宽度。
 *  table-layout:fixed 在宽屏下会把 19 列按比例撑开（64 → 78 都有可能），
 *  写死 left:64px 就会压到「代码」上，所以每次渲染/改窗口都重量一次。 */
function _syncStickyOffset(tbl) {
  const th0 = tbl.querySelector('thead th');
  if (!th0) return;
  const w = Math.round(th0.getBoundingClientRect().width);
  if (w > 0) tbl.style.setProperty('--q-c0w', w + 'px');
  if (tbl.dataset.stickyObs !== '1') {
    tbl.dataset.stickyObs = '1';
    window.addEventListener('resize', () => _syncStickyOffset(tbl));
  }
}

function _aRow(q, cols) {
  return `<tr data-symbol="${q.symbol}" data-name="${(q.name || '').replace(/"/g, '')}"`
    + ` data-price="${q.price}">`
    + cols.map(c => {
        // 近7日 / 行业 / 性质（基金要看 FTYPE）这几格先出「…」，数据回来按 data-code 定点回填
        const lazyCells = { d7: ' q-d7-td', industry: ' q-ind-td', tpos: ' q-tpos-td' };
        const mark = lazyCells[c.id] || '';
        const code = mark ? ` data-code="${q.symbol}"` : '';
        return `<td class="${c.num ? 'num' : ''}${mark}"${code}>${c.cell(q)}</td>`;
      }).join('')
    + '</tr>';
}

/** 还没拉过行情的行：列数跟着档位走，别写死。 */
function _lazyRow(s, cols) {
  return `<tr class="lazy-row" data-symbol="${s.symbol}" data-name="${(s.name || '').replace(/"/g, '')}" data-price="0">`
    + cols.map((c, i) => {
      if (i === 0) return `<td><code class="q-code">${s.symbol}</code></td>`;
      if (i === 1) return `<td><span class="q-name">${s.name}</span></td>`;
      return `<td class="${c.num ? 'num' : ''}"><span class="q-dim">—</span></td>`;
    }).join('')
    + '</tr>';
}

/* 搜索补行情：全量 5579 只只加载了前几十行，行情在 State.stockData 里。
   搜一个还没加载的代码（比如 600519）时，表格以前只画一行「—」，得自己点一下才加载。
   搜索本来就只有一两行结果，全显示「—」等于搜了个寂寞，所以这里自动补一次。
   两个闸门防打转：_searchHydrating 拦住并发重入，_searchHydrated 记住补过的代码
   （补失败也不反复重试），补回来后再整表重绘一次就收敛了。 */
const _searchHydrated = new Set();
let _searchHydrating = false;

async function _hydrateSearchRows(lazyRows) {
  if (_searchHydrating) return;
  const codes = lazyRows.map(s => String(s.symbol || ''))
    .filter(c => /^\d{6}$/.test(c) && !_searchHydrated.has(c))
    .slice(0, 60);
  if (!codes.length) return;
  codes.forEach(c => _searchHydrated.add(c));
  _searchHydrating = true;
  let ok = 0;
  try {
    ok = await loadQuotesByCodes(codes);
  } catch (_) {
    ok = 0;
  }
  _searchHydrating = false;
  if (ok > 0) renderQuoteTable();
}

export function renderAStockList() {  const grid = document.getElementById('stock-grid');
  const tableWrap = document.getElementById('stock-table-wrap');
  if (grid) grid.style.display = 'none';
  if (tableWrap) tableWrap.style.display = '';

  const tierEl = document.getElementById('table-tier');
  if (tierEl) tierEl.style.display = '';
  document.querySelectorAll('#table-tier .tier-btn').forEach(b =>
    b.classList.toggle('active', b.dataset.tier === _stockTier)
  );

  const query = State.searchQuery.trim().toLowerCase();
  const cols = _A_TIERS[_stockTier].map(id => ({ id, ..._A_COLS[id] }));
  _renderAHead(cols);
  const tbl = tableWrap ? tableWrap.querySelector('table') : null;
  if (tbl) tbl.classList.add('q-fixed');        // 锁列宽，30s 刷新时列不抖

  // 板块筛选条一直显示：非全量 scope 下淡化，「全部」就是回全量的入口
  _syncBoardTabs();

  // 两条取数路径：
  //   1) 全量且没搜索词 —— 直接用后端排好序的这一页（服务端分页 + 全市场排序）；
  //   2) 自选 / 搜索 —— 还是从代码列表里切片，行情靠 State.stockData 缓存。
  const serverPaged = State.aStockScope === 'all' && !query;
  let rows = [];          // [{q}] 已带行情
  let lazyRows = [];      // [{symbol,name}] 还没行情
  let totalCount = 0;
  let pageNo = State.aStockPage;
  let pageSize = State.aStockPageSize;
  let filteredCount = 0;

  if (serverPaged) {
    rows = (State.quotes['A股'] || []).filter(q => q && q.price);
    totalCount = State.aStockTotal || rows.length;
    filteredCount = totalCount;
    pageNo = State.aStockPage;
    pageSize = State.aStockPageSize;
  } else {
    const list = State.stockList;
    const filtered = query
      ? list.filter(s => s.symbol.includes(query) || s.name.includes(query))
      : list;
    filteredCount = filtered.length;
    totalCount = list.length;
    let display = filtered;
    if (State.aStockScope === 'emwatch' && !query) {
      // 东财自选也走滚动加载：显示「已加载的页 × 每页条数」，滚到底再要下一页（不再有页码）
      const loaded = Math.min(filtered.length, Math.max(1, pageNo) * pageSize);
      display = filtered.slice(0, loaded);
    } else if (_pagedScope()) {
      const totalPages = Math.max(1, Math.ceil(filtered.length / pageSize));
      if (pageNo > totalPages) pageNo = totalPages;
      State.aStockPage = pageNo;
      const start = (pageNo - 1) * pageSize;
      display = filtered.slice(start, start + pageSize);
      pageSize = State.aStockPageSize;
    }
    display.forEach(s => {
      const q = State.stockData[s.symbol];
      (q && q.price) ? rows.push(q) : lazyRows.push(s);
    });
  }

  // 全量 / 东财自选都是「滚动到底自动加载」，没有上一页/下一页；
  // 本地自选（就那几只）和搜索结果不分页。所以 pager 彻底不渲染了（changeAStockPage 保留给外部调用）。
  const useInfinite = serverPaged || (State.aStockScope === 'emwatch' && !query);
  const pagerHtml = '';

  // 列筛选：作用在「已加载的行」上（服务端排行接口不支持任意条件），
  // 先留一份未筛选的给表头菜单统计取值，再按条件收窄。
  const loadedCount = rows.length + lazyRows.length;
  const rawRows = rows.slice();
  _lastRows = rawRows;
  if (_filters.size) {
    rows = _applyFilters(rows);
    lazyRows = [];                       // 没行情的行没法参与筛选，先不显示
  }

  const countEl = _countEl();
  if (countEl) {
    const scopeText = _scopeLabel();
    const col = _sortKey ? _A_COLS[_sortKey] : null;
    // 「（页内）」= 这一列只排已加载的几十上百行，不是全市场。col.local 是字段本身不支持
    // 服务端排；!serverPaged 是自选/搜索这类本来就只加载了一小撮的场景 —— 两种都得点明，
    // 否则默认按涨幅降序时，东财自选会让人以为 889 只都排过了。
    const sortTxt = col
      ? ` · 按${col.label}${_sortDir > 0 ? '降序' : '升序'}${(col.local || !serverPaged) ? '（页内）' : ''}` : '';
    const boardTxt = serverPaged && State.aStockBoard !== 'all'
      ? ` · ${_BOARD_FULL[State.aStockBoard] || ''}` : '';
    const shown = rows.length + lazyRows.length;
    // 无限滚动时给的是「已加载 / 总数」，没有页码
    const capTxt = (useInfinite && shown >= A_MAX_ROWS && totalCount > shown)
      ? ` · 到上限 ${A_MAX_ROWS}（用搜索或板块缩小范围）` : '';
    const loadTxt = _filters.size
      ? ` · 已加载 ${loadedCount} 行`
      : (useInfinite ? ` · 已加载 ${shown}${capTxt}` : ` · 显示 ${shown}`);
    const fTxt = _filters.size
      ? ` · <span class="q-filter-on" title="筛选只作用在已加载的 ${loadedCount} 行上">`
        + `筛选 ${_filterSummary()} → ${shown} 行</span>`
        + `<a href="javascript:void(0)" class="q-clear-filter">清除筛选</a>`
      : '';
    countEl.innerHTML = query
      ? `${scopeText}搜索到 ${filteredCount} 支，当前显示 ${shown}${pagerHtml}${fTxt}`
      : `${scopeText}共 ${serverPaged ? totalCount : filteredCount} 支${loadTxt}${boardTxt}${sortTxt}${pagerHtml}${fTxt}`;
    const clr = countEl.querySelector('.q-clear-filter');
    if (clr) clr.addEventListener('click', () => { _filters.clear(); renderAStockList(); });
  }

  const tbody = document.getElementById('quote-tbody');
  const span = cols.length;
  if (rows.length === 0 && lazyRows.length === 0) {
    /* 还有请求在飞 = 「还没回来」，不是「真的没有」。这时只留进度条，一个字的空态都不写
       （原来首屏会先渲染「全量股票列表暂无数据」，半秒后才被真数据盖掉，2026-11-21 老大截图）。 */
    if (window.UIProgress && UIProgress.busy && UIProgress.busy()) {
      tbody.innerHTML = '';
      return;
    }
    const isCode = /^\d{6}$/.test(query.trim());
    tbody.innerHTML = `<tr><td colspan="${span}" style="text-align:center;color:var(--text3);padding:24px">
      ${_filters.size
        ? `当前${loadedCount}行里没有符合「${_filterSummary()}」的。
             <a href="javascript:void(0)" class="q-clear-filter2" style="color:var(--accent);cursor:pointer">清除筛选</a>`
        : (query
        ? `未在列表中找到"${query}"。${isCode
            ? `<a href="javascript:void(0)" style="color:var(--accent);cursor:pointer"
                 onclick="loadSingleQuoteAndShow('${query.trim()}')">点击直接加载 ${query.trim()} 行情</a>`
            : '请尝试输入6位股票代码'}`
        : _scopeEmpty())}
    </td></tr>`;
    const c2 = tbody.querySelector('.q-clear-filter2');
    if (c2) c2.addEventListener('click', () => { _filters.clear(); renderAStockList(); });
    return;
  }

  // 服务端排的列不要在前端再排（数据已经是全市场排好的第 N 页）；
  // 页内列（振幅/量比/近7日/板块）和「非全量」场景才在这里排。
  const col = _sortKey ? _A_COLS[_sortKey] : null;
  const needLocalSort = !!col && (!serverPaged || col.local);
  const ordered = needLocalSort ? _sortRows(rows) : rows;
  tbody.innerHTML = ordered.map(q => _aRow(q, cols)).join('')
    + lazyRows.map(s => _lazyRow(s, cols)).join('');

  tbody.querySelectorAll('tr').forEach(tr => {
    tr.addEventListener('click', async () => {
      const symbol = tr.dataset.symbol;
      const name   = tr.dataset.name;
      if (!State.stockData[symbol] || !State.stockData[symbol].price) {
        import('./data.js').then(m => m.loadSingleQuote(symbol));
      }
      showDetailView(symbol, name);
    });
  });

  // 搜索命中「没行情」的行 → 自动补一次，别让用户对着一屏「—」
  if (query && lazyRows.length) _hydrateSearchRows(lazyRows);

  // 近 7 日涨幅按当前页惰性补（后端 16 路并发 + 当日缓存），回来只改这一格
  _ensureRange7(ordered.map(q => String(q.symbol || '')), cols);
  // 行业同理：东财 F10 一批 50 只，服务端缓存一周，回来只改「行业」那一格
  _ensureSectors(ordered.map(q => String(q.symbol || '')), cols);

  if (useInfinite) {
    _bindScrollLoad();
    _autoFill();            // 一屏没填满就再拉一页，别让底部留白
  }
}

// ── 全量表「滚动到底自动加载」────────────────────────────────────────────
// 分页按钮去掉了：一行 32px、一屏能放十几行，翻页反而要点两次。
// 现在是滚到底自动续 50 条，直到加载完 5578 只（或碰到 DOM 上限）。
let _loadingMore = false;
const A_MAX_ROWS = 1500;      // DOM 行数上限，再多就该用搜索/板块缩小范围了

function _moreAvailable() {
  /* 期货 / 港股 / 现货 复用同一张 #stock-table-wrap，滚动监听是 A股 装的、切市场不摘。
     不看 currentMarket 的话，期货表滚到底会触发 loadMoreAStock()，把 A股 第二页拉回来
     再 renderAStockList() 整车重绘 —— 表现就是「滑到底变白，然后冒出股票」（2026-11-22）。 */
  if (State.currentMarket !== 'A股') return false;
  if (State.searchQuery.trim()) return false;
  const scope = State.aStockScope;
  if (scope === 'emwatch') {
    // 东财自选没有服务端 total 兜底可用时按本地名单长度算
    const loaded = Math.max(1, State.aStockPage) * State.aStockPageSize;
    const total = State.emWatchTotal || State.stockList.length || 0;
    return loaded > 0 && loaded < total;
  }
  if (scope !== 'all') return false;
  const loaded = (State.quotes['A股'] || []).length;
  return loaded > 0 && loaded < (State.aStockTotal || 0);
}

export async function loadMoreAStock(opts = {}) {
  if (_loadingMore || !_moreAvailable()) return false;
  // DOM 上限只对全量有意义（东财自选 889 只，全加载也没问题）
  if (State.aStockScope === 'all' && (State.quotes['A股'] || []).length >= A_MAX_ROWS) return false;
  _loadingMore = true;
  const before = (State.quotes['A股'] || []).length;
  const beforePage = State.aStockPage;
  const scope = State.aStockScope === 'emwatch' ? 'emwatch' : 'all';
  _setBusy(true);
  try {
    await loadQuotes('A股', {
      scope, page: State.aStockPage + 1,
      pageSize: State.aStockPageSize, append: true,
    });
  } finally {
    _loadingMore = false;
    _setBusy(false);
  }
  // 东财自选是把行情灌进 stockData，条数不一定变（名单本来就在），按页码涨没涨判断
  const grown = scope === 'emwatch'
    ? State.aStockPage > beforePage
    : (State.quotes['A股'] || []).length > before;
  if (opts.render !== false) {
    // 表格走整表重绘（成本低）；卡片由调用方 _appendCards 增量追加，保住已画的 K 线
    if (_stockViewMode === 'table') renderAStockList();
    else {
      const g = document.getElementById('stock-grid');
      if (g) _appendCards(g, _cardServerPaged());
    }
  }
  return grown;
}

let _fillTimer = null;
function _autoFill() {
  clearTimeout(_fillTimer);
  _fillTimer = setTimeout(() => {
    const wrap = document.getElementById('stock-table-wrap');
    if (!wrap || !_moreAvailable() || _loadingMore) return;
    const notScrollable = wrap.scrollHeight - wrap.clientHeight < 120;
    // 停在底部也要接着补：滚太快时滚动事件只来一次，加载回来后人不滚就卡在页尾
    const atBottom = wrap.scrollTop + wrap.clientHeight >= wrap.scrollHeight - 120;
    if (notScrollable || atBottom) loadMoreAStock();
  }, 60);
}

function _bindScrollLoad() {
  const wrap = document.getElementById('stock-table-wrap');
  if (!wrap || wrap.dataset.loadBound === '1') return;
  wrap.dataset.loadBound = '1';
  wrap.addEventListener('scroll', () => {
    if (_loadingMore || !_moreAvailable()) return;
    if (wrap.scrollTop + wrap.clientHeight >= wrap.scrollHeight - 200) loadMoreAStock();
  }, { passive: true });
}

// 正在请求中的代码：避免 30s 刷新重绘时对同一批代码重复发请求，
// 又不能像单个 busy 标志那样把新一批挡住（那样翻页后这列就永远是「…」）。
const _rangeInflight = new Set();

async function _ensureRange7(codes, cols) {
  if (!cols.some(c => c.id === 'd7')) return;
  const todo = codes.filter(c => c && State.range7[c] === undefined && !_rangeInflight.has(c));
  if (!todo.length) return;
  todo.forEach(c => _rangeInflight.add(c));
  try {
    await loadRange7(todo);
    todo.forEach(c => {
      const td = document.querySelector(`.q-d7-td[data-code="${c}"]`);
      if (td) td.innerHTML = _d7Cell(c);
    });
  } catch (e) {
    /* 拿不到就保持「—」，不影响主表 */
  } finally {
    todo.forEach(c => _rangeInflight.delete(c));
  }
}

// 行业同上：同样按代码去重，避免滚动/30s 刷新把同一批反复请求
const _sectorInflight = new Set();

async function _ensureSectors(codes, cols) {
  if (!cols || !cols.some(c => c.id === 'industry')) return;
  const todo = codes.filter(c => c && State.sectors[c] === undefined && !_sectorInflight.has(c));
  if (!todo.length) return;
  todo.forEach(c => _sectorInflight.add(c));
  try {
    await loadSectors(todo);
    todo.forEach(c => {
      const td = document.querySelector(`.q-ind-td[data-code="${c}"]`);
      if (td) td.innerHTML = _indCell({ symbol: c });
      // 「性质」列对基金要靠 FTYPE 判 T+0/T+1，同一批数据回来一起补
      const tp = document.querySelector(`.q-tpos-td[data-code="${c}"]`);
      if (tp) tp.innerHTML = _tposCell({ symbol: c });
      // 卡片模式没有行业格，只有标题 tooltip 能带上，回来一并补
      const nm = document.querySelector(`#stock-grid .stock-card[data-symbol="${c}"] .sc-name`);
      const ind = (State.sectors[c] || {}).ind;
      if (nm && ind) nm.title = `${nm.textContent} · ${ind}`;
    });
  } catch (e) {
    /* 拿不到就保持「—」，不影响主表 */
  } finally {
    todo.forEach(c => _sectorInflight.delete(c));
  }
}

/* ── 期货表（2026-11-22）─────────────────────────────────────────────────────
 * 期货 tab 复用 #stock-table-wrap 那张 12 列表，但列含义完全不同：
 * A股 的「现量 / 市盈率 / 信号」对期货没有对应概念（现量批量源不给、期货没有市盈率、
 * 也没有程序化买卖信号），全画成「—」就是三格噪音。这里换成期货真实有的三样：
 * 持仓量（open_interest）、板块、交易所。涨跌幅口径 = 最新价 ÷ 昨结算（后端算好）。
 * ─────────────────────────────────────────────────────────────────────────── */
const _FUT_HEAD_HTML = `<tr>
  <th>代码</th>
  <th>名称</th>
  <th class="num">最新价</th>
  <th class="num">涨跌幅<span class="qth" data-tip="（最新价 − 昨结算价）÷ 昨结算价 × 100%。期货的官方涨跌幅口径是昨结算，不是昨收盘。">?</span></th>
  <th class="num">涨跌额</th>
  <th class="num">成交量<span class="qth" data-tip="当日累计成交手数（双边）。">?</span></th>
  <th class="num">持仓量<span class="qth" data-tip="未平仓合约手数，反映资金参与深度。">?</span></th>
  <th class="num">成交额<span class="qth" data-tip="当日累计成交金额。商品期货快照不提供该字段，显示为 —。">?</span></th>
  <th>单位</th>
  <th>板块</th>
  <th>交易所</th>
  <th class="num">行情时间<span class="qth" data-tip="交易所最后一笔快照的时间（不是页面刷新时间）。商品期货收盘后有夜盘，所以常常显示的是前一交易日夜盘结束时刻。">?</span></th>
</tr>`;

/** 期货价格小数位：优先用后端给的「原始报价小数位」（digits），拿不到再按量级兜。 */
function _futDec(p, digits) {
  if (digits != null && !isNaN(digits)) return Number(digits);
  const v = Math.abs(Number(p) || 0);
  if (v >= 1000) return 0;
  if (v >= 200) return 2;
  return 3;
}

/** 新浪两种布局的时间格式不一：商品是 HHMMSS（023000），中金所是 HH:MM:SS。 */
function _futTime(t) {
  const s = String(t || '');
  if (/^\d{6}$/.test(s)) return `${s.slice(0, 2)}:${s.slice(2, 4)}`;
  return s.slice(0, 5);
}

function _futRow(q) {
  const d = _futDec(q.price, q.digits);
  const chgAmt = (q.price != null && q.prev_close != null) ? q.price - q.prev_close : null;
  const cls = colorClass(q.change_pct);
  const ox = q.open_interest != null ? fmtVol(q.open_interest) : '—';
  const amt = q.amount != null ? fmtVol(q.amount) : '—';
  const code = String(q.symbol || '').replace(/^nf_/, '');
  return `<tr data-symbol="${q.symbol}" data-name="${q.name}" data-price="${q.price}">
    <td><code style="color:var(--text2);font-size:12px">${code}</code></td>
    <td><b>${q.name}</b></td>
    <td class="num ${cls}" id="price-${q.symbol}">${fmt(q.price, d)}</td>
    <td class="num ${cls}">${pctStr(q.change_pct)}</td>
    <td class="num ${cls}">${chgAmt == null ? '—'
      : (chgAmt > 0 ? '+' : '') + fmt(chgAmt, d)}</td>
    <td class="num" style="color:var(--text2)">${q.volume ? fmtVol(q.volume) : '—'}</td>
    <td class="num" style="color:var(--text2)">${ox}</td>
    <td class="num" style="color:var(--text2)">${amt}</td>
    <td style="color:var(--text3);font-size:12px">${q.unit || '—'}</td>
    <td style="color:var(--text2);font-size:12px">${q.board || '—'}</td>
    <td style="color:var(--text3);font-size:12px">${q.exchange || '—'}</td>
    <td class="num" style="color:var(--text3);font-size:12px">${q.date
      ? q.date.slice(5) + ' ' + _futTime(q.time) : '—'}</td>
  </tr>`;
}

export function renderMarketQuotes() {
  const grid = document.getElementById('stock-grid');
  const tableWrap = document.getElementById('stock-table-wrap');
  if (grid) {
    grid.style.display = 'none';
    grid.innerHTML = '';
  }
  if (tableWrap) tableWrap.style.display = '';
  const tierEl = document.getElementById('table-tier');
  if (tierEl) tierEl.style.display = 'none';   // A股表格档位，其他市场不适用
  const boardEl = document.getElementById('board-tabs');
  if (boardEl) boardEl.style.display = 'none'; // 板块筛选只对 A 股

  // 港美股/期货用的是老 12 列：把 A股 覆盖掉的表头还原回去
  const thead = document.querySelector('#stock-table-wrap thead');
  if (thead && thead.dataset.orig != null) thead.innerHTML = thead.dataset.orig;
  // 期货再盖一层自己的表头：原 12 列里的「现量 / 市盈率」对期货无意义（永远 —），
  // 换成「持仓量 / 单位 / 交易所」这三样期货才有的东西。
  if (thead && State.currentMarket === '期货') thead.innerHTML = _FUT_HEAD_HTML;
  const tbl = tableWrap ? tableWrap.querySelector('table') : null;
  if (tbl) {
    tbl.classList.remove('q-fixed');
    // A股 19 列时 _renderAHead 写过 tbl.style.minWidth，切到期货（12 列）还留着它，
    // 结果表格比容器宽、最右边的「行情时间」被裁掉。这里清掉，让 12 列自己铺满。
    if (State.currentMarket === '期货') tbl.style.minWidth = '';
  }

  const list  = State.quotes[State.currentMarket] || [];
  const tbody = document.getElementById('quote-tbody');
  if (list.length === 0) {
    tbody.innerHTML = '<tr><td colspan="12" style="text-align:center;color:var(--text3);padding:24px">暂无数据（后端离线或该市场无数据）</td></tr>';
    return;
  }
  tbody.innerHTML = State.currentMarket === '期货'
    ? list.map(q => _futRow(q)).join('')
    : list.map(q => buildQuoteRow(q)).join('');
  tbody.querySelectorAll('tr').forEach(tr => {
    tr.addEventListener('click', () => {
      showDetailView(tr.dataset.symbol, tr.dataset.name);
    });
  });
}

export function buildQuoteRow(q) {
  const chgAmt = q.price && q.prev_close ? q.price - q.prev_close : 0;
  const cls = colorClass(q.change_pct);
  const rsi = q.rsi14 || 50;
  const rsiCls = rsi < 30 ? 'up' : rsi > 70 ? 'down' : 'flat';
  const rsiPct = Math.min(Math.max(rsi, 0), 100);
  const rsiColor = rsi < 30 ? 'var(--up)' : rsi > 70 ? 'var(--down)' : 'var(--accent)';
  const signalMap = {
    buy:  '<span class="signal-badge signal-buy">▲ 买入</span>',
    sell: '<span class="signal-badge signal-sell">▼ 卖出</span>',
    hold: '<span class="signal-badge signal-hold">— 观望</span>',
  };
  // 金额（成交额，元）→ 万/亿 展示；市盈率（动）；现量当前行情源不提供
  // 后端 sina 行情带 amount（=价×量，量单位为股）；腾讯兜底行自带 turnover
  // no_amount：期货这类「量不是股数」的品种，价×量算出来的不是成交额（乘数不同，
  // 螺纹钢差 10 倍），后端标了这个键就老实显示「—」，不拿错误数字凑。
  const amount = q.amount != null ? q.amount
    : (q.turnover != null ? q.turnover
      : (q.no_amount ? null
        : (q.source !== 'tencent' && q.price && q.volume ? q.price * q.volume : null)));
  const peStr = q.pe == null ? '—'
    : (q.pe <= 0 ? '<span style="color:var(--text3)">亏损</span>' : fmt(q.pe, 1));
  return `<tr data-symbol="${q.symbol}" data-name="${q.name}" data-price="${q.price}">
    <td><code style="color:var(--text2);font-size:12px">${q.symbol}</code></td>
    <td><b>${q.name}</b></td>
    <td class="num ${cls}" id="price-${q.symbol}">${fmt(q.price)}</td>
    <td class="num ${cls}">${pctStr(q.change_pct)}</td>
    <td class="num ${cls}">${chgAmt >= 0 ? '+' : ''}${fmt(chgAmt)}</td>
    <td class="num" style="color:var(--text2)">${fmtVol(q.volume)}</td>
    <td class="num" style="color:var(--text3)">—</td>
    <td class="num" style="color:var(--text2)">${fmtVol(amount)}</td>
    <td class="num" style="color:var(--text2)">${peStr}</td>
    <td class="num">
      <div class="rsi-cell">
        <span class="${rsiCls}">${fmt(rsi, 1)}</span>
        <div class="rsi-bar"><div class="rsi-fill" style="width:${rsiPct}%;background:${rsiColor}"></div></div>
      </div>
    </td>
    <td>${signalMap[q.signal] || signalMap.hold}</td>
    <td class="num" style="color:var(--text3);font-size:12px">${now()}</td>
  </tr>`;
}

export async function renderWatchSparkline(w) {
  const el = document.getElementById(`wl-spark-${w.symbol}`);
  if (!el) return;
  try {
    const kl = await loadKline(w.symbol, 30);
    if (!kl || !kl.length) {
      el.innerHTML = '<span class="hint-text" style="font-size:11px;">无数据</span>';
      return;
    }
    const closes = kl.map(k => k.close);
    const up = closes[closes.length - 1] >= closes[0];
    const color = up ? '#f85149' : '#3fb950';
    const chart = echarts.init(el, 'dark');
    chart.setOption({
      backgroundColor: 'transparent',
      grid: { left: 0, right: 0, top: 2, bottom: 2 },
      xAxis: { type: 'category', show: false, data: closes.map((_, i) => i) },
      yAxis: { type: 'value', show: false, scale: true },
      tooltip: { trigger: 'axis', formatter: p => `${kl[p[0].dataIndex].date}<br/>收盘: ${closes[p[0].dataIndex]}` },
      series: [{
        type: 'line', data: closes, smooth: true, showSymbol: false,
        lineStyle: { width: 1.5, color },
        areaStyle: { color: { type: 'linear', x: 0, y: 0, x2: 0, y2: 1,
          colorStops: [{ offset: 0, color: color + '55' }, { offset: 1, color: color + '00' }] } },
      }],
    });
  } catch (e) {
    el.innerHTML = '<span class="hint-text" style="font-size:11px;">—</span>';
  }
}

/* ── 给其它 tab 复用（2026-11-17）───────────────────────────────────────────
   涨停板 / 红利股 这两页的列必须和 A 股行情表「完全一致」。
   所以它们不另写字段，直接 import 这里的 A_COLS 拼自己的列：
   标签、宽度、tip 文案、数字格式化、页内排序取值全部同源，改一处三处一起变。
   （之前两页各写一套，结果就是涨停板 10 列、红利 13 列，同一列字号/宽度/口径都不一样） */
export const A_COLS = _A_COLS;
export const A_TIERS = _A_TIERS;
export const aSortVal = _sortVal;
export const getStockTier = () => _stockTier;
export const aFilterText = _filterText;
export const aFilterMatch = _filterMatch;
