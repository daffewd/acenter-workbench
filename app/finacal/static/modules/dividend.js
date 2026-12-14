/**
 * 红利股子 tab：按股息率筛蓝筹（东财选股器）+ 本地评分 + 动量风险标记 + AI 组合判断。
 *
 * 三个接口分三波拉，是有意的：
 *   /api/em/dividend           选股器一次查询 ~0.5s → 表格先出
 *   /api/em/dividend/momentum  K 线要一只只拉（12 只 ~4s）→ 回来再补「近20日/60日位置」
 *   /api/em/dividend/ai        模型 20~40s → 单独点、单独出，别卡住表格
 * 合成一个接口的话，用户得盯空白等 40 秒（持仓 AI 观点那轮踩过这个坑）。
 *
 * 2026-11-18：顶部那块（标题 + 条件选择器、4 张统计卡、AI 判断卡）整块删了。
 * 那三块讲的全是「某一行的属性」——股息率落在哪一档、评分哪个档、模型给什么结论——
 * 摊成表格列看更直接，也不用先滚过 200px 卡片才看到数据；形态上跟 A 股/涨停板
 * （表头即全部信息）对齐。条件筛选本来就能用表头菜单做（股息率/ROE/市盈率/总市值
 * 都是数值列，菜单里有 >= <=），「重新筛选」「AI 分析」收进计数行。
 */
'use strict';
import { apiGet, apiPost } from './api.js';
import { fmt, pctStr, colorClass } from './utils.js';
import { showDetailView } from './nav.js';
import { State } from './state.js';
// 列定义 / 排序取值 / 筛选口径 / 当前档位 全部复用 A 股行情表那份
import { A_COLS, aSortVal, aFilterText, aFilterMatch, getStockTier } from './market.js';
import { openThMenu } from './th_menu.js';
import { loadRange7 } from './data.js';

const DEFAULTS = { min_yield: 3, min_cap: 300, min_roe: 8, max_pe: 25, limit: 40 };
const MOM_LIMIT = 18;        // 只给前 18 只补动量：K 线源扛不住整表拉

const _st = {
  params: { ...DEFAULTS },
  rows: [],
  count: 0,
  ts: 0,
  loading: false,
  err: '',
  ai: { text: '', provider: '', busy: false, err: '', carried: '' },
};

/** AI 结论按代码落到行上：{ code: { v: '首选'|'次选'|'回避', why: '原文那句' } } */
let _aiMap = new Map();

function _panel() { return document.getElementById('dividend-panel'); }

function _qs(p) {
  return Object.entries(p).map(([k, v]) => `${encodeURIComponent(k)}=${encodeURIComponent(v)}`).join('&');
}

export async function showDividend(force = false) {
  const el = _panel();
  if (!el) return;
  if (!_st.rows.length || force) {
    _st.loading = true;
    _render();
    /* 加载反馈只留 ui-kit 那条居中进度条：表体换成透明占位撑高度，
       不再挂 .is-busy 扫动条（两条叠一起位置差 53px，看着像影子，2026-11-20）。 */
    try {
      await _fetchRows();
    } finally {
      _st.loading = false;
    }
  }
  _render();
  if (_st.rows.length) {
    _fillMomentum();
    _loadAiCache();
  }
}

// ── 数据 ──────────────────────────────────────────────────────────────
async function _fetchRows() {
  try {
    const d = await apiGet('/api/em/dividend?' + _qs(_st.params));
    _st.rows = d.rows || [];
    _st.count = d.count || _st.rows.length;
    _st.ts = d.ts || 0;
    _st.err = '';
    // 行业 / 性质 两列读的是全局 State.sectors（和 A 股表同一份）。选股器本来就给了
    // 行业，先塞进去，用户不用等一次额外的东财请求就能看到字。
    _st.rows.forEach(r => {
      if (r.industry) State.sectors[r.code] = { ind: r.industry, ind_full: r.industry };
    });
    _rebuildAi();          // 换了股票池，旧的 AI 结论可能对不上了
    loadRange7(_st.rows.map(r => r.code), 7)
      .then(() => { if (_st.rows.length) _paintTable(); })
      .catch(() => {});
  } catch (e) {
    _st.rows = [];
    _st.err = e.message || '筛选失败';
  }
}

/** 补动量：只打一次批量接口，回来就地改单元格，不重绘整表（重绘会丢滚动位置） */
async function _fillMomentum(retry) {
  const codes = _st.rows.slice(0, MOM_LIMIT).map(r => r.code);
  if (!codes.length) return;
  let missing = [];
  try {
    const d = await apiGet('/api/em/dividend/momentum?codes=' + codes.join(','));
    for (const [code, m] of Object.entries(d || {})) {
      _applyMom(code, m);
      if (m.chg20 === null || m.chg20 === undefined) missing.push(code);
    }
  } catch (e) {
    missing = codes;
  }
  // 服务刚重启时 K 线源首连容易空返（实测整批全 null），隔 2.5s 补一次就正常了
  if (missing.length && !retry) {
    setTimeout(() => _fillMomentum(true), 2500);
  }
}

function _applyMom(code, m) {
  const row = _st.rows.find(r => r.code === code);
  if (row) {
    row.chg20 = m.chg20;
    row.pos60 = m.pos60;
    row.flags = m.flags || row.flags || [];
  }
  const tr = _panel()?.querySelector(`tr.div-row[data-code="${code}"]`);
  if (!tr) return;
  const chg = tr.querySelector('[data-cell="chg20"]');
  if (chg) {
    chg.innerHTML = m.chg20 === null || m.chg20 === undefined
      ? '<span class="dim">—</span>'
      : `<span class="${colorClass(m.chg20)}">${pctStr(m.chg20)}</span>`;
  }
  const pos = tr.querySelector('[data-cell="pos60"]');
  if (pos) {
    if (m.pos60 === null || m.pos60 === undefined) {
      pos.innerHTML = '<span class="dim">—</span>';
    } else {
      const cls = m.pos60 >= 90 ? 'div-hot' : (m.pos60 <= 20 ? 'div-cold' : '');
      pos.innerHTML = `<span class="${cls}">${fmt(m.pos60, 0)}%</span>`;
    }
  }
  const fl = tr.querySelector('[data-cell="flags"]');
  if (fl) fl.innerHTML = _flags(m.flags || []);
}

async function _loadAiCache() {
  try {
    const r = await fetch('/api/em/dividend/ai?' + _qs(_st.params)).then(x => x.json());
    if (r && r.code === 0 && r.data && r.data.text) {
      _st.ai.text = r.data.text;
      _st.ai.provider = r.data.llm_provider || '';
      _st.ai.carried = r.data.carried_from || '';
      _st.ai.busy = false;
      _st.ai.err = '';
      _rebuildAi();
      _paintTable();
    }
  } catch (_) { /* 没缓存就保持链接态 */ }
}

async function _runAi() {
  if (_st.ai.busy) return;
  _st.ai.busy = true;
  _st.ai.err = '';
  _st.ai.warn = '';
  _syncHead();
  try {
    const d = await apiPost('/api/em/dividend/ai?' + _qs(_st.params), { force: true });
    _st.ai.text = d.text || '';
    _st.ai.provider = d.llm_provider || '';
    _st.ai.carried = d.carried_from || '';
    _st.ai.warn = d.warn || '';
  } catch (e) {
    _st.ai.err = e.message || 'AI 判断失败';
  } finally {
    _st.ai.busy = false;
    _rebuildAi();
    _paintTable();          // 结论直接落到「AI 分析」列，不再有单独一张卡要重画
  }
}

/**
 * 把模型那四行（结论/首选/次选/回避）拆成逐行结论。
 * 模型被要求写成「代码 名称」，所以先抓 6 位代码，再用名称兜底（它有时只写名称）。
 * 「首选」先于「次选」「回避」入表，同代码只认第一次出现的档位。
 */
const AI_KEYS = ['首选', '次选', '回避'];

function _parseAi(text) {
  const map = new Map();
  const s = String(text || '');
  if (!s || !_st.rows.length) return map;
  const codes = new Set(_st.rows.map(r => r.code));
  s.split('\n').forEach(raw => {
    const line = raw.trim();
    if (!line) return;
    const v = AI_KEYS.find(k => line.startsWith(k));
    if (!v) return;
    const body = line.slice(v.length).replace(/^[：:]\s*/, '');
    const hits = new Set();
    (body.match(/\b\d{6}\b/g) || []).forEach(c => { if (codes.has(c)) hits.add(c); });
    _st.rows.forEach(r => { if (r.name && body.includes(r.name)) hits.add(r.code); });
    hits.forEach(code => {
      if (!map.has(code)) map.set(code, { v, why: body });
    });
  });
  return map;
}

function _rebuildAi() { _aiMap = _parseAi(_st.ai.text); }

/** 结论一行（有没有适合买的），放在计数行的 AI 链接 title 里 */
function _aiSummary() {
  const line = String(_st.ai.text || '').split('\n').map(x => x.trim())
    .find(x => x.startsWith('结论'));
  return line ? line.replace(/^结论[：:]\s*/, '') : '';
}

// ── 渲染 ──────────────────────────────────────────────────────────────
function _render() {
  const el = _panel();
  if (!el) return;
  const old = el.querySelector('.div-table-wrap');
  const top = old ? old.scrollTop : 0;
  const left = old ? old.scrollLeft : 0;
  el.innerHTML = _tableHtml();
  const nw = el.querySelector('.div-table-wrap');
  if (nw) { nw.scrollTop = top; nw.scrollLeft = left; }
  _bind();            // 事件委托挂在 #dividend-panel 上，dataset.bound 保证只挂一次
  _syncHead();
}

/** 只重画表格（保留滚动位置），排序 / 筛选 / 档位 / 搜索都走这里 */
function _paintTable() { _render(); }

function _syncHead() {
  const cnt = document.getElementById('market-count');
  if (cnt) cnt.innerHTML = _countHTML();
  _bindHeadLinks();
}

function _metaText() {
  if (_st.loading) return '正在筛选…';
  if (_st.err) return `<span class="div-err">${_esc(_st.err)}</span>`;
  const t = _st.ts ? new Date(_st.ts * 1000).toLocaleTimeString('zh-CN', { hour12: false }) : '—';
  return `命中 ${_st.count} 只，按评分取前 ${_st.rows.length} 只 · 更新于 ${t}`;
}

function _countHTML() {
  const shown = _st.rows.filter(r => _divSearchHit(r) && _divMatch(r)).length;
  const base = _metaText();
  const f = _divFilters.size
    ? ` · <span class="q-filter-on">筛选 ${_divFilterSummary()} → ${shown} 行</span>`
      + '<a href="javascript:void(0)" class="q-clear-filter">清除筛选</a>'
    : (State.searchQuery ? ` · 搜索「${State.searchQuery}」→ ${shown} 行` : '');
  let ai = '';
  if (_st.ai.busy) {
    ai = '<span class="div-ai-busy">AI 分析生成中…</span>';
  } else {
    const sum = _aiSummary();
    const tip = sum
      ? ` title="${_esc(sum)}"`              // 结论原文挂在链接上，不额外占一行
      : ' title="模型结合股息率/估值/质量/市值与近期位置，给出首选/次选/回避"';
    const label = _st.ai.text ? '重新分析' : 'AI 分析';
    ai = `<a href="javascript:void(0)" class="div-ai-run"${tip}>${label}</a>`
      + (_st.ai.err ? ` <span class="div-err">${_esc(_st.ai.err)}</span>` : '')
      + (_st.ai.carried ? ` <span class="dim">沿用 ${_esc(_st.ai.carried)}</span>` : '');
  }
  return `${base}${f} · <a href="javascript:void(0)" class="div-refresh">重新筛选</a> · ${ai}`;
}

function _bindHeadLinks() {
  const cnt = document.getElementById('market-count');
  if (!cnt) return;
  const c = cnt.querySelector('.q-clear-filter');
  if (c) c.addEventListener('click', () => { _divFilters.clear(); _paintTable(); });
  const r = cnt.querySelector('.div-refresh');
  if (r) r.addEventListener('click', () => showDividend(true));
  const a = cnt.querySelector('.div-ai-run');
  if (a) a.addEventListener('click', () => _runAi());
}

function _flags(flags) {
  if (!flags || !flags.length) return '<span class="dim">—</span>';
  return flags.map(f => {
    const cls = f === '近月走弱' ? 'div-flag warn'
      : (f === '60日高位' ? 'div-flag hot' : 'div-flag');
    return `<span class="${cls}">${_esc(f)}</span>`;
  }).join('');
}

/* ── 股息档 / 评级 / AI 分析：原来顶部那三块的内容 ───────────────────────
   统计卡「股息率 ≥5%（21）/ ≥4%（40）」「优选 7 / 可关注 9」和 AI 判断卡，
   讲的都是单只票的属性 —— 拆成列之后每行自己带，不用回头对着卡片数。 */
function _bandInfo(y) {
  if (y == null || y === '') return null;
  const n = Number(y);
  if (isNaN(n)) return null;
  if (n >= 5) return { label: '≥5%', rank: 4, cls: 'b5' };
  if (n >= 4) return { label: '≥4%', rank: 3, cls: 'b4' };
  if (n >= 3) return { label: '≥3%', rank: 2, cls: 'b3' };
  return { label: '<3%', rank: 1, cls: 'b0' };
}

function _rateInfo(tag) {
  if (!tag) return null;
  if (tag === '优选') return { rank: 3, cls: 'p' };
  if (tag === '可关注') return { rank: 2, cls: 'w' };
  return { rank: 1, cls: '' };
}

function _aiInfo(r) {
  const hit = _aiMap.get(r.code);
  if (!hit) return null;
  const rank = hit.v === '首选' ? 3 : (hit.v === '次选' ? 2 : 1);
  const cls = hit.v === '首选' ? 'buy' : (hit.v === '次选' ? 'mid' : 'avoid');
  return { rank, cls, v: hit.v, why: hit.why };
}

/* ── 列定义 ────────────────────────────────────────────────────────────
   除下面这几列是红利独有的，其余全部 import 自 market.js 的 A_COLS：
   标签 / 宽度 / tip / 颜色 / 筛选口径同源。 */
const _DIV_SPECIFIC = {
  yield: {
    id: 'yield', label: '股息率', w: 74, num: true,
    tip: '东财「最新股息率」：最近 12 个月每股分红 ÷ 现价。偏高可能是股价跌出来的，'
       + '或含一次性特别分红，要核实。',
    get: r => (r.yield == null ? null : Number(r.yield)),
    html: r => (r.yield == null ? '—' : `<span class="div-yield">${fmt(r.yield, 2)}%</span>`),
    ftext: r => (r.yield == null ? '' : fmt(r.yield, 2)),
  },
  band: {
    id: 'band', label: '股息档', w: 64,
    tip: '按股息率分档：≥5% / ≥4% / ≥3% / <3%（原来是顶部两张大卡的计数，现在每行自己标）。',
    get: r => { const b = _bandInfo(r.yield); return b ? b.rank : null; },
    html: r => {
      const b = _bandInfo(r.yield);
      return b ? `<span class="div-band ${b.cls}">${b.label}</span>` : '<span class="dim">—</span>';
    },
    ftext: r => { const b = _bandInfo(r.yield); return b ? b.label : ''; },
  },
  rating: {
    id: 'rating', label: '评级', w: 76,
    tip: '本地评分（股息率 40 + 估值 25 + 质量 25 + 规模 10）的档位：'
       + '≥80 优选 / 70~80 可关注 / <70 观察。只用于排序，不构成投资建议。',
    get: r => { const x = _rateInfo(r.tag); return x ? x.rank : null; },
    html: r => {
      const x = _rateInfo(r.tag);
      return x ? `<span class="div-tag ${x.cls}">${_esc(r.tag)}</span>` : '<span class="dim">—</span>';
    },
    ftext: r => r.tag || '',
  },
  ai: {
    id: 'ai', label: 'AI 分析', w: 92, local: true,
    tip: '模型对这批票给的结论：首选 / 次选 / 回避。只覆盖模型点名的那几只（前 12 只里挑），'
       + '其余显示「—」。点计数行末尾「AI 分析」生成，结论按筛选条件缓存 4 小时。',
    get: r => { const x = _aiInfo(r); return x ? x.rank : null; },
    html: r => {
      const x = _aiInfo(r);
      if (!x) return '<span class="dim">—</span>';
      const why = x.why.length > 120 ? x.why.slice(0, 120) + '…' : x.why;
      return `<span class="div-ai-tag ${x.cls}" title="${_esc(x.v)}：${_esc(why)}">${x.v}</span>`;
    },
    ftext: r => { const x = _aiInfo(r); return x ? x.v : ''; },
  },
  roe: {
    id: 'roe', label: 'ROE', w: 66, num: true,
    tip: '加权净资产收益率，衡量赚钱能力。红利策略要求 ROE 稳定，低于 8% 的分红难持续。',
    get: r => (r.roe == null ? null : Number(r.roe)),
    html: r => (r.roe == null ? '—' : `<span class="q-dim">${fmt(r.roe, 2)}%</span>`),
    ftext: r => (r.roe == null ? '' : fmt(r.roe, 2)),
  },
  score: {
    id: 'score', label: '评分', w: 72, num: true,
    tip: '股息率 40 + 估值 25 + 质量 25 + 规模 10，仅用于排序，不构成投资建议。档位见「评级」列。',
    get: r => Number(r.score || 0),
    html: r => `<span class="div-score">${fmt(r.score, 1)}</span>`,
    ftext: r => fmt(r.score, 1),
  },
  chg20: {
    id: 'chg20', label: '近20日', w: 74, num: true, local: true,
    tip: '近 20 个交易日累计涨幅（前复权日线）。只给前 18 只补，其余显示「—」。',
    get: r => (typeof r.chg20 === 'number' ? r.chg20 : null),
    html: r => (typeof r.chg20 === 'number'
      ? `<span class="${colorClass(r.chg20)}">${pctStr(r.chg20)}</span>`
      : '<span class="dim">—</span>'),
    ftext: r => (typeof r.chg20 === 'number' ? fmt(r.chg20, 2) : ''),
    tdAttr: () => ' data-cell="chg20"',
  },
  pos60: {
    id: 'pos60', label: '60日位置', w: 84, num: true, local: true,
    tip: '现价在过去 60 个交易日高低区间里的位置：≥90% 偏高、≤20% 偏低。只给前 18 只补。',
    get: r => (typeof r.pos60 === 'number' ? r.pos60 : null),
    html: r => (typeof r.pos60 === 'number'
      ? `<span class="${r.pos60 >= 90 ? 'div-hot' : (r.pos60 <= 20 ? 'div-cold' : '')}">${fmt(r.pos60, 0)}%</span>`
      : '<span class="dim">—</span>'),
    ftext: r => (typeof r.pos60 === 'number' ? fmt(r.pos60, 0) : ''),
    tdAttr: () => ' data-cell="pos60"',
  },
  flags: {
    id: 'flags', label: '标记', w: 120,
    tip: '动量风险标记：近月走弱 / 60日高位 / 放量滞涨等，来自日线位置与量能。',
    get: r => (r.flags || []).join(' '),
    html: r => _flags(r.flags),
    ftext: r => (r.flags || []).join(' '),
    tdAttr: () => ' data-cell="flags"',
  },
};

/* 顺序：股息率后面紧跟「股息档 / 评级 / AI 分析」——这三列是同一件事的三层判断，
   挨着放一眼能连着读；A 股独有的行情列插在各自邻居旁边。
   原来的「市值(亿)」和 A 股的「总市值」是同一个数（还少两位小数），合并成一列。 */
const _DIV_ORDER = ['code', 'name', 'board', 'industry', 'kind', 'tpos',
                    'price', 'pct', 'yield', 'band', 'rating', 'ai',
                    'chg', 'open', 'high', 'low', 'vol', 'amount',
                    'amp', 'turn', 'vr', 'pe', 'd7', 'mcap', 'fmcap', 'pb',
                    'roe', 'score', 'chg20', 'pos60', 'flags'];

const _DIV_COLS = _DIV_ORDER.map(id => {
  if (_DIV_SPECIFIC[id]) return _DIV_SPECIFIC[id];
  const c = A_COLS[id];
  return {
    id, label: c.label, w: c.w, num: !!c.num, local: !!c.local, tip: c.tip,
    get: r => aSortVal(r, id),
    html: c.cell,
    ftext: r => aFilterText(r, id),
  };
});
const _DIV_BY_ID = new Map(_DIV_COLS.map(c => [c.id, c]));

// 档位跟工具栏那颗「精简 / 标准 / 专业」走，列数和 A 股对齐（12 / 17 / 全部）
const _DIV_TIERS = {
  lite: ['code', 'name', 'board', 'price', 'pct', 'yield', 'band', 'rating', 'ai', 'pe', 'roe', 'd7'],
  std: ['code', 'name', 'board', 'industry', 'price', 'pct', 'yield', 'band', 'rating', 'ai',
        'chg', 'open', 'high', 'low', 'amount', 'pe', 'roe'],
  pro: _DIV_ORDER,
};
function _divCols() {
  const tier = getStockTier();
  return (_DIV_TIERS[tier] || _DIV_TIERS.pro).map(id => _DIV_BY_ID.get(id)).filter(Boolean);
}

// 默认按评分降序（保持原来的行为：进来就是评分最高的在前）
let _divSortKey = 'score';
let _divSortDir = -1;
const _divFilters = new Map();

function _divSearchHit(r) {
  const q = String(State.searchQuery || '').trim().toLowerCase();
  if (!q) return true;
  return String(r.code || '').toLowerCase().includes(q)
    || String(r.name || '').toLowerCase().includes(q);
}

function _divMatch(r) {
  if (!_divFilters.size) return true;
  for (const [id, f] of _divFilters) {
    const c = _DIV_BY_ID.get(id);
    if (!aFilterMatch(r, id, f, { text: x => (c && c.ftext ? c.ftext(x) : aFilterText(x, id)),
                                  val: x => (c ? c.get(x) : null) })) return false;
  }
  return true;
}

function _divFilterSummary() {
  if (!_divFilters.size) return '';
  const parts = [];
  _divFilters.forEach((f, id) => {
    const label = (_DIV_BY_ID.get(id) || {}).label || id;
    if (f.mode === 'txt') parts.push(`${label}含「${f.v}」`);
    else if (f.mode === 'num') parts.push(`${label}${f.op}${f.v}`);
    else parts.push(`${label}=${[...f.vals].join('/')}`);
  });
  return parts.join('，');
}

/** 表头点击 → 和 A 股/涨停板同一份菜单（modules/th_menu.js） */
function _divOpenThMenu(th, id) {
  const col = _DIV_BY_ID.get(id);
  if (!col) return;
  const values = new Map();
  _st.rows.forEach(r => {
    const t = col.ftext ? col.ftext(r) : '';
    if (t !== '') values.set(t, (values.get(t) || 0) + 1);
  });
  openThMenu(th, {
    id,
    label: col.label,
    tip: col.tip,
    hint: '页内排序/筛选',
    numeric: !!col.num,
    values,
    curDir: _divSortKey === id ? _divSortDir : 0,
    curFilter: _divFilters.get(id) || null,
    onSort: (dir) => {
      _divSortKey = id;
      // 菜单语义：-1 = 升序、1 = 降序。这里 dir 越大越靠前，正好一致
      _divSortDir = dir > 0 ? -1 : 1;
      _paintTable();
    },
    onFilter: (f) => {
      if (f) _divFilters.set(id, f); else _divFilters.delete(id);
      _paintTable();
    },
  });
}

function _tableHtml() {
  // 加载中只留一块**透明占位**：撑住表格区高度，好让 ui-kit 那条居中的进度条有地方落；
  // 不再画灰块骨架，也不再叠面板自绘的扫动条（用户 2026-11-20：「只能有中间的进度条」）。
  if (_st.loading) return '<div class="div-loading-hold"></div>';
  if (!_st.rows.length) {
    return `<div class="div-empty">${_st.err || '这个条件下没有筛出股票，放宽股息率或市值门槛试试'}</div>`;
  }
  const cols = _divCols();
  const rows = _st.rows.filter(r => _divSearchHit(r) && _divMatch(r));
  const col = _DIV_BY_ID.get(_divSortKey) || _DIV_BY_ID.get('score');
  const dir = _divSortDir;
  const sorted = rows.slice().sort((a, b) => {
    const va = col.get(a), vb = col.get(b);
    if (va == null && vb == null) return 0;
    if (va == null) return 1;                 // 空值永远沉底，不管升序降序
    if (vb == null) return -1;
    if (typeof va === 'number' && typeof vb === 'number') return (va - vb) * dir;
    return String(va).localeCompare(String(vb)) * dir;
  });

  const head = '<tr>' + cols.map(c => {
    const on = _divSortKey === c.id;
    const ind = on ? (_divSortDir > 0 ? '▼' : '▲') : '';
    const filt = _divFilters.has(c.id);
    return `<th class="${c.num ? 'num' : ''}${on ? ' sorted' : ''}${filt ? ' has-filter' : ''}"`
      + ` data-div-sort="${c.id}" style="width:${c.w}px"`
      + ` title="点开${c.label}菜单：筛选 / 说明 / 升序 / 降序">`
      + `${c.label}<span class="qth" data-tip="${c.tip}">?</span>`
      + `<i class="sort-ind">${ind}</i></th>`;
  }).join('') + '</tr>';

  const body = sorted.map(r => {
    const name = String(r.name || '').replace(/'/g, "\\'").replace(/"/g, '');
    return `<tr class="div-row" data-code="${_esc(r.code)}" data-name="${_esc(name)}"`
      + ` title="点一下看 K 线与该票 AI 复盘">`
      + cols.map(c => `<td class="${c.num ? 'num' : ''}"${c.tdAttr ? c.tdAttr(r) : ''}>${c.html(r)}</td>`).join('')
      + '</tr>';
  }).join('');

  if (!sorted.length) {
    const why = _divFilters.size ? `「${_divFilterSummary()}」`
      : (State.searchQuery ? `「${State.searchQuery}」` : '当前条件');
    return `<div class="table-wrap div-table-wrap"><table class="quote-table q-fixed div-table">`
      + `<thead>${head}</thead><tbody><tr><td colspan="${cols.length}" class="lu-empty">`
      + `没有符合${why}的行，<a href="javascript:void(0)" class="q-clear-filter2" style="color:var(--accent)">清除筛选</a>`
      + `</td></tr></tbody></table></div>`;
  }

  return `<div class="table-wrap div-table-wrap">
    <table class="quote-table q-fixed div-table">
      <thead>${head}</thead>
      <tbody>${body}</tbody>
    </table></div>`;
}

function _esc(s) {
  return String(s == null ? '' : s).replace(/[&<>"']/g, c =>
    ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]));
}

// ── 交互 ──────────────────────────────────────────────────────────────
function _bind() {
  _bindOnce(_panel());
}

function _bindOnce(el) {
  if (!el || el.dataset.bound) return;
  el.dataset.bound = '1';
  // 事件委托：容器里的控件随 innerHTML 重建，绑在容器上不用重复挂
  el.addEventListener('click', e => {
    const th = e.target.closest('th[data-div-sort]');
    if (th) { _divOpenThMenu(th, th.dataset.divSort); return; }
    const tr = e.target.closest('tr.div-row');
    if (!tr) return;
    const code = tr.dataset.code;
    const name = tr.dataset.name || code;
    if (!code) return;
    showDetailView(code, name);
  });
}

/* 工具栏那颗「精简/标准/专业」和搜索框对红利股同样生效（market.js / nav.js 只负责广播） */
function _divVisible() {
  const p = _panel();
  return !!p && p.offsetParent !== null;
}
(window.__wbTierHooks = window.__wbTierHooks || []).push(() => { if (_divVisible()) _paintTable(); });
(window.__wbSearchHooks = window.__wbSearchHooks || []).push(() => { if (_divVisible()) _paintTable(); });
