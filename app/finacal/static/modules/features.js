'use strict';
import { State, FeatureState } from './state.js';
import { apiGet } from './api.js';
import { openThMenu } from './th_menu.js';
import { fmt, fmtVol, colorClass, pctStr, now, showToast } from './utils.js';
// 涨停板/红利股的列与 A 股行情表同源：标签、宽度、tip、格式化、排序取值、筛选口径全复用
import { A_COLS, aSortVal, aFilterText, aFilterMatch, getStockTier } from './market.js';
import { loadRange7, loadSectors } from './data.js';

// 暴露到 window，供预测页板块气泡 toggle 函数重置 chart 实例用
window.__featureState = FeatureState;

export async function toggleFeaturePanel(feat) {
  // 涨停板已经是独立整页 scope（见 showLimitUpPage），不再走小面板这条路。
  // 按钮若还被老代码调进来，直接转成 scope 切换，行为保持一致。
  if (feat === 'limit_up') {
    if (typeof window.switchAStockScope === 'function') window.switchAStockScope('limit_up');
    return;
  }
  if (FeatureState.active === feat) { closeFeaturePanel(); return; }
  // 从任何一个整页 scope（涨停板/热门板块/明日推荐/红利）切到浮层：先回全量，
  // 别让浮层压在整页表格上（「同时只展示 1 个 tab」）
  _leavePageScope();
  FeatureState.active = feat;
  document.querySelectorAll('.feat-btn').forEach(b => {
    b.classList.toggle('active', b.dataset.feat === feat);
  });
  const panel = document.getElementById('feature-panel');
  panel.style.display = '';
  const titleMap = {
    limit_up: '🚀 今日涨停板',
    hot_sectors: '🔥 热门板块（行业）',
    sector_bubbles: '◉ A股板块气泡图',
    recommend: '🎯 明日推荐（多因子打分）',
  };
  document.getElementById('feature-panel-title').textContent = titleMap[feat] || '—';
  document.getElementById('feature-panel-meta').textContent = '加载中...';
  document.getElementById('feature-thead').innerHTML = '';
  /* data-loading-text：有 ui-kit 进度条时这一行自动隐藏，不跟条同框 */
  document.getElementById('feature-tbody').innerHTML =
    '<tr data-loading-text><td colspan="9" style="text-align:center;color:var(--text3);padding:20px;">加载中...</td></tr>';

  const sourceMap = { limit_up: '东方财富', hot_sectors: '东方财富', sector_bubbles: '统一板块服务（平台优先/本地兜底）', recommend: '内部策略引擎' };
  const srcBadge = document.getElementById('feature-panel-source');
  if (srcBadge) srcBadge.textContent = `来源：${sourceMap[feat] || '—'}`;

  const tableWrap = document.getElementById('feature-table-wrap');
  const bubblePanel = document.getElementById('sector-bubble-panel');
  if (tableWrap) tableWrap.style.display = feat === 'sector_bubbles' ? 'none' : '';
  if (bubblePanel) bubblePanel.style.display = feat === 'sector_bubbles' ? '' : 'none';

  const tabs = document.getElementById('feature-panel-tabs');
  const actionBtn = document.getElementById('rec-action-btn');
  if (feat === 'recommend') {
    tabs.style.display = '';
    actionBtn.style.display = '';
    FeatureState.recTab = 'today';
    document.querySelectorAll('.rec-tab').forEach(t => t.classList.toggle('active', t.dataset.tab === 'today'));
    await loadRecTab('today');
    return;
  } else {
    tabs.style.display = 'none';
    actionBtn.style.display = 'none';
  }

  if (feat === 'sector_bubbles') {
    await initSectorBubbles();
    return;
  }

  const url = feat === 'limit_up' ? '/api/limit_up' : '/api/hot_sectors';
  try {
    const data = await apiGet(url);
    FeatureState.cache[feat] = data;
    renderFeaturePanel(feat, data);
    const cnt = (data || []).length;
    document.getElementById('feat-count-' + feat).textContent = cnt ? `(${cnt})` : '';
  } catch (e) {
    document.getElementById('feature-panel-meta').textContent = '数据源不可用';
    document.getElementById('feature-tbody').innerHTML =
      `<tr><td colspan="9" style="text-align:center;color:var(--down);padding:20px;">数据源不可用：${e.message || '请求失败'}</td></tr>`;
  }
}

export function closeFeaturePanel() {
  FeatureState.active = null;
  const panel = document.getElementById('feature-panel');
  if (panel) panel.style.display = 'none';
  const tableWrap = document.getElementById('feature-table-wrap');
  const bubblePanel = document.getElementById('sector-bubble-panel');
  if (tableWrap) tableWrap.style.display = '';
  if (bubblePanel) bubblePanel.style.display = 'none';
  document.querySelectorAll('.feat-btn').forEach(b => b.classList.remove('active'));
}

/* ══════════════════════════════════════════════════════════════════
   今日涨停板 —— 整页表格（不再走 #feature-panel 小浮层）
   scope 语义交给 nav.js（State.aStockScope === 'limit_up'），
   这里只负责「面板里的表」：列、排序、行、统计。
   ══════════════════════════════════════════════════════════════════ */
// 板块格 / 板块筛选都走 A 股那份（market.js 的 _boardCell / _filterText），
// 这里原来手写的 _LU_BOARD_TXT / _luBoardOf 已随列定义一起删掉（2026-11-17）。

/* ── 列定义（2026-11-17 晚重构）────────────────────────────────────────────
   涨停板不再自己写字段：除「封板时间 / 连板 / 开板次数」这三列是本页独有，
   其余全部 import 自 market.js 的 A_COLS —— 标签、宽度、tip 文案、数字格式化、
   页内排序取值、筛选口径都是同一份。用户切 tab 时看到的是同一张表，
   以后改 A 股一列，这里会跟着变，不会又跑偏。 */
const _LU_SPECIFIC = {
  fbt: {
    id: 'fbt', label: '封板时间', w: 84,
    tip: '当日首次封上涨停的时间（盘中 Clock）。越早封板通常代表承接越强；09:25 是集合竞价直接一字板。',
    get: it => String(it.fbt || ''),
    html: it => `<span class="q-dim">${it.fbt || '—'}</span>`,
    ftext: it => String(it.fbt || ''),
  },
  zbc: {
    id: 'zbc', label: '连板', w: 56, num: true,
    tip: '连续涨停天数。1 = 首板；≥2 为连板（数字越大越是接力高位票，风险也越大）。',
    get: it => Number(it.zbc || 0),
    html: it => {
      const n = Number(it.zbc || 0) || 1;
      return `<span class="lu-zbc${n >= 2 ? ' multi' : ''}">${n}</span>`;
    },
    ftext: it => String(Number(it.zbc || 0) || 1),
  },
  open_count: {
    id: 'open_count', label: '开板次数', w: 74, num: true,
    tip: '当日封板后被打开的次数。0 = 一直封死（最强）；次数越多说明抛压越重、封板越不牢。',
    get: it => Number(it.open_count || 0),
    html: it => { const n = Number(it.open_count || 0); return n ? String(n) : '<span class="q-dim">0</span>'; },
    ftext: it => String(Number(it.open_count || 0)),
  },
};

/* 列顺序：原有 10 列的位置一个都没动，A 股独有的列插在各自邻居旁边——
   行业/类型/性质 挨着板块（A 股也是这么排的），今开/最高/最低/成交量 挨着成交额，
   振幅/换手/量比/PE/近7日/总市值/市净率 按 A 股 pro 档的顺序接在后面。 */
const _LU_ORDER = ['code', 'name', 'board', 'industry', 'kind', 'tpos', 'price', 'pct',
                   'fbt', 'zbc', 'open_count',
                   'chg', 'open', 'high', 'low', 'vol', 'amount',
                   'amp', 'turn', 'vr', 'pe', 'd7', 'mcap', 'fmcap', 'pb'];

const _LU_COLS = _LU_ORDER.map(id => {
  if (_LU_SPECIFIC[id]) return _LU_SPECIFIC[id];
  const c = A_COLS[id];
  return {
    id, label: c.label, w: c.w, num: !!c.num, local: !!c.local, tip: c.tip,
    get: it => aSortVal(it, id),            // 排序取值同 A 股
    html: c.cell,                           // 单元格渲染同 A 股（连颜色口径都一样）
    ftext: it => aFilterText(it, id),       // 筛选文本同 A 股
  };
});
const _LU_BY_ID = new Map(_LU_COLS.map(c => [c.id, c]));

/* 列档位跟着工具栏那颗「精简 / 标准 / 专业」走，列数和 A 股对齐（12 / 17 / 全部）。 */
const _LU_TIERS = {
  lite: ['code', 'name', 'board', 'fbt', 'zbc', 'open_count', 'price', 'pct',
         'amount', 'turn', 'pe', 'd7'],
  std: ['code', 'name', 'board', 'industry', 'fbt', 'zbc', 'open_count', 'price', 'pct',
        'chg', 'open', 'high', 'low', 'vol', 'amount', 'turn', 'pe'],
  pro: _LU_ORDER,
};
function _luCols() {
  const tier = getStockTier();
  return (_LU_TIERS[tier] || _LU_TIERS.pro).map(id => _LU_BY_ID.get(id)).filter(Boolean);
}

// 数值列（筛选面板走「运算符 + 数值」，其余列走取值勾选 / 包含）
const _LU_NUM_COLS = new Set(_LU_COLS.filter(c => c.num).map(c => c.id));

/* 工具栏那两颗按钮（精简/标准/专业、搜索）对涨停板同样生效。
   market.js / nav.js 只负责广播，具体重画谁由这里判断「面板是否可见」。 */
function _luVisible() {
  const p = document.getElementById('limitup-panel');
  return !!p && p.offsetParent !== null;
}
(window.__wbTierHooks = window.__wbTierHooks || []).push(() => {
  if (_luVisible()) _renderLimitUp(_luRows);
});
(window.__wbSearchHooks = window.__wbSearchHooks || []).push(() => {
  if (_luVisible()) _renderLimitUp(_luRows);
});

// 每列的「筛选文本」：必须和格子里显示的一致，用户勾的才和看到的对得上。
// 共用列直接走 A 股那份（板块显示「深」、类型显示「场内 ETF」、行业显示二级行业…完全同口径）。
function _luFilterText(it, id) {
  const c = _LU_BY_ID.get(id);
  if (c && c.ftext) return c.ftext(it);
  return aFilterText(it, id);
}

// 列筛选：和 A 股表一样，只作用在**已加载的行**上（东财涨停池一次全给，等价于全量）
const _luFilters = new Map();   // colId -> {mode:'vals', vals:Set} | {mode:'num', op, v} | {mode:'txt', v}

function _luMatchFilter(it) {
  if (!_luFilters.size) return true;
  for (const [id, f] of _luFilters) {
    // 数值比较 / 勾选 / 包含 三态判断整个复用 A 股那条 —— 两页筛选行为不能有两套解释
    const c = _LU_BY_ID.get(id);
    if (!aFilterMatch(it, id, f, {
      text: x => _luFilterText(x, id),
      val: x => (c ? c.get(x) : aSortVal(x, id)),
    })) return false;
  }
  return true;
}

function _luFilterSummary() {
  if (!_luFilters.size) return '';
  const parts = [];
  _luFilters.forEach((f, id) => {
    const label = (_LU_BY_ID.get(id) || {}).label || id;
    if (f.mode === 'txt') parts.push(`${label}含「${f.v}」`);
    else if (f.mode === 'num') parts.push(`${label}${f.op}${f.v}`);
    else parts.push(`${label}=${[...f.vals].join('/')}`);
  });
  return parts.join('，');
}

// 默认按封板时间升序（越早封板越强），与东财涨停股池的排序口径一致
let _luSortKey = 'fbt';
let _luSortDir = 1;
let _luRows = [];
let _luSig = '';    // 上次渲染的数据指纹：60s 轮询回来一样就不重画（否则点行时节点被换掉，点击会丢）
let _luFetchAt = ''; // 上次抓取时间（排序重画时不要跟着变）

/** 搜索框对涨停池也生效：和 A 股表一样按「代码 / 名称」包含匹配（`State.searchQuery`）。 */
function _luSearchHit(it) {
  const q = String(State.searchQuery || '').trim().toLowerCase();
  if (!q) return true;
  return String(it.symbol || '').toLowerCase().includes(q)
    || String(it.name || '').toLowerCase().includes(q);
}

/** 头部统计行：格式照 #market-count（「东财自选共 889 支 · 已加载 200 · 按xx降序」）。 */
function _luCountHTML() {
  const all = _luRows;
  if (!all.length) return '今日涨停板 · <span class="q-dim">暂无数据（非交易日或数据源未更新）</span>';
  const rows = all.filter(it => _luSearchHit(it) && _luMatchFilter(it));
  // 统计口径用**全部**涨停股（不随筛选变），筛选的影响只体现在「→ N 行」上
  const total = all.length;
  const maxZbc = all.reduce((m, it) => Math.max(m, Number(it.zbc || 0) || 1), 0);
  const yizi = all.filter(it => {
    const t = String(it.fbt || '').replace(/:/g, '');
    return t && Number(t) <= 93000 && !Number(it.open_count || 0);
  }).length;
  const opened = all.filter(it => Number(it.open_count || 0) > 0).length;
  const col = _LU_BY_ID.get(_luSortKey) || _LU_BY_ID.get('fbt');
  const fTxt = _luFilters.size
    ? ` · <span class="q-filter-on" title="筛选只作用在已加载的 ${total} 行上">`
      + `筛选 ${_luFilterSummary()} → ${rows.length} 行</span>`
      + `<a href="javascript:void(0)" class="q-clear-filter">清除筛选</a>`
    : (State.searchQuery ? ` · 搜索「${State.searchQuery}」→ ${rows.length} 行` : '');
  return `今日涨停板共 <b>${total}</b> 只 · 连板最高 <b>${maxZbc}</b> 板`
    + ` · 一字板 <b>${yizi}</b> · 开板 <b>${opened}</b>`
    + ` · 按${col.label}${_luSortDir > 0 ? '升序' : '降序'}`
    + fTxt
    + ` · ${_luFetchAt || now()} 抓取`
    + ` · <a href="javascript:void(0)" class="lu-refresh" title="东财涨停股池缓存 60s，点这里强制重拉">刷新</a>`;
}

/** 行业 / 近7日 两列靠全局按代码缓存（State.sectors / State.range7，A 股表同一份）。
 *  涨停池就三四十只，补完再重画一次，列里就不会一直挂着「…」。 */
function _ensureLuExtras(codes) {
  const need = (codes || []).filter(Boolean);
  if (!need.length) return;
  loadSectors(need).then(() => { if (_luRows.length) _renderLimitUp(_luRows); }).catch(() => {});
  loadRange7(need, 7).then(() => { if (_luRows.length) _renderLimitUp(_luRows); }).catch(() => {});
}

/** 打开涨停板整页表格：先出缓存（切 tab 回来不再转圈），再拉最新。 */
export async function showLimitUpPage(force = false) {
  const thead = document.getElementById('lu-thead');
  const tbody = document.getElementById('lu-tbody');
  const cntLine = document.getElementById('market-count');   // 统计写进工具栏那颗计数，和 A 股同一个位置
  if (!thead || !tbody) return;
  const cached = FeatureState.cache.limit_up;
  if (!force && Array.isArray(cached) && cached.length) {
    _renderLimitUp(cached);
    _ensureLuExtras(cached.map(it => it.symbol));
  } else {
    /* 加载态只留面板中线那条扫动条（_panelBusy）。以前这里还写「加载中…」到计数行
       和表体第一行，跟条同框 —— 2026-11-20 老大：有一屏一条就够。 */
    thead.innerHTML = '';
    tbody.innerHTML = '';
    _panelBusy('limitup-panel', true);
  }
  try {
    const data = await apiGet('/api/limit_up');
    const list = Array.isArray(data) ? data : [];
    FeatureState.cache.limit_up = list;
    _luFetchAt = now();
    const badge = document.getElementById('feat-count-limit_up');
    if (badge) badge.textContent = list.length ? `(${list.length})` : '';
    // 数据没变就不重画：60s 轮询会一直打这个接口，每次 innerHTML 重建 tbody
    // 会把用户正在点的行换掉（鼠标按下和抬起之间节点被替换 → click 丢失）。
    const sig = list.map(it => `${it.symbol}:${it.price}:${it.change_pct}:${it.zbc}:${it.fbt}:${it.open_count}`).join('|');
    // 空列表时 sig 也是空串，和初始 _luSig 相等 → 会误判「数据没变」直接 return，页面停在加载中
    if (!force && list.length && sig === _luSig && document.querySelector('#lu-tbody tr')) return;
    _luSig = sig;
    _renderLimitUp(list);
    _ensureLuExtras(list.map(it => it.symbol));
  } catch (e) {
    if (cntLine) cntLine.textContent = '数据源不可用';
    thead.innerHTML = '';
    tbody.innerHTML = `<tr><td colspan="${_luCols().length}" class="lu-empty lu-err">`
      + `数据源不可用：${e.message || '请求失败'}</td></tr>`;
  } finally {
    _panelBusy('limitup-panel', false);
  }
}

export function refreshLimitUp() {
  return showLimitUpPage(true);
}

function _renderLimitUp(list) {
  const thead = document.getElementById('lu-thead');
  const tbody = document.getElementById('lu-tbody');
  const cntLine = document.getElementById('market-count');   // 统计写进工具栏那颗计数，和 A 股同一个位置
  if (!thead || !tbody) return;
  _luRows = Array.isArray(list) ? list.slice() : [];
  if (cntLine) cntLine.innerHTML = _luCountHTML();

  if (!_luRows.length) {
    thead.innerHTML = '';
    tbody.innerHTML = `<tr><td colspan="${_luCols().length}" class="lu-empty">`
      + `今日暂无涨停股（非交易日或数据源未更新）</td></tr>`;
    return;
  }

  // 表头：文案 + ? 说明 + .sort-ind 箭头 + 筛选圆点，和 A 股表头同一套结构。
  // 点击不再是「直接切排序」，而是弹同一个菜单（筛选 / ? / 升序 / 降序）——
  // 菜单本体是 modules/th_menu.js，A 股行情表和这里共用一份。
  const cols = _luCols();
  thead.innerHTML = '<tr>' + cols.map(c => {
    const on = _luSortKey === c.id;
    // 和 A 股表头一个语义：▲ = 升序（小→大），▼ = 降序。这里的 dir>0 就是升序
    const ind = on ? (_luSortDir > 0 ? '▲' : '▼') : '';
    const filt = _luFilters.has(c.id);
    return `<th class="${c.num ? 'num' : ''}${on ? ' sorted' : ''}${filt ? ' has-filter' : ''}"`
      + ` data-lu-sort="${c.id}" style="width:${c.w}px"`
      + ` title="点开${c.label}菜单：筛选 / 说明 / 升序 / 降序">`
      + `${c.label}<span class="qth" data-tip="${c.tip}">?</span>`
      + `<i class="sort-ind">${ind}</i></th>`;
  }).join('') + '</tr>';
  thead.querySelectorAll('th[data-lu-sort]').forEach(th => {
    th.addEventListener('click', (ev) => {
      ev.stopPropagation();
      _luOpenThMenu(th, th.dataset.luSort);
    });
  });

  // 过滤（搜索框 + 列筛选，只作用于已加载的行）+ 排序
  const filtered = _luRows.filter(it => _luSearchHit(it) && _luMatchFilter(it));
  if (!filtered.length) {
    const why = _luFilters.size ? `「${_luFilterSummary()}」`
      : (State.searchQuery ? `「${State.searchQuery}」` : '当前条件');
    tbody.innerHTML = `<tr><td colspan="${cols.length}" class="lu-empty">`
      + `当前 ${_luRows.length} 行里没有符合${why}的。`
      + `<a href="javascript:void(0)" class="q-clear-filter2" style="color:var(--accent);cursor:pointer">清除筛选</a>`
      + `</td></tr>`;
    const c2 = tbody.querySelector('.q-clear-filter2');
    if (c2) c2.addEventListener('click', () => {
      _luFilters.clear();
      State.searchQuery = '';
      const se = document.getElementById('market-search');
      if (se) se.value = '';
      _renderLimitUp(_luRows);
    });
    _bindLuClear();
    return;
  }

  const col = _LU_BY_ID.get(_luSortKey) || _LU_BY_ID.get('fbt');
  const dir = _luSortDir;
  const rows = filtered.slice().sort((a, b) => {
    const va = col.get(a), vb = col.get(b);
    // 涨停板这里 dir>0 就是升序（和 A 股 / 热门板块正好相反），别再统一成 (vb-va)
    if (typeof va === 'number' && typeof vb === 'number') return (va - vb) * dir;
    return String(va).localeCompare(String(vb)) * dir;
  });

  tbody.innerHTML = rows.map(it => {
    const multi = (Number(it.zbc || 0) || 1) >= 2;
    const name = String(it.name || '').replace(/'/g, "\\'").replace(/"/g, '');
    return `<tr data-symbol="${it.symbol}" data-name="${name}"${multi ? ' class="lu-multi"' : ''}`
      + ` onclick="showDetailView('${it.symbol}','${name}')">`
      + cols.map(c => `<td class="${c.num ? 'num' : ''}">${c.html(it)}</td>`).join('')
      + '</tr>';
  }).join('');

  _bindLuClear();
}

/** 计数行里的「清除筛选 / 刷新」链接：每次重画 innerHTML 后都要重新绑 */
function _bindLuClear() {
  const a = document.querySelector('#market-count .q-clear-filter');
  if (a) a.addEventListener('click', () => { _luFilters.clear(); _renderLimitUp(_luRows); });
  // 涨停池原来有个「刷新」按钮，为了和 A 股工具栏一样的结构收了，改成计数行末尾的链接
  const r = document.querySelector('#market-count .lu-refresh');
  if (r) r.addEventListener('click', () => refreshLimitUp());
}

/** 点表头 → 和 A 股表头一模一样的菜单（共用 modules/th_menu.js） */
function _luOpenThMenu(th, id) {
  const col = _LU_BY_ID.get(id);
  if (!col) return;
  const values = new Map();
  _luRows.forEach(it => {
    const t = _luFilterText(it, id);
    if (t !== '') values.set(t, (values.get(t) || 0) + 1);
  });
  openThMenu(th, {
    id,
    label: col.label,
    tip: col.tip,
    hint: '页内排序/筛选',
    numeric: _LU_NUM_COLS.has(id),
    values,
    curDir: _luSortKey === id ? _luSortDir : 0,
    curFilter: _luFilters.get(id) || null,
    onSort: (dir) => {
      // 菜单里「升序」给 dir=-1、「降序」给 1；本页 _luSortDir>0 就是升序，两边语义相反
      _luSortKey = id;
      _luSortDir = dir > 0 ? -1 : 1;
      _renderLimitUp(_luRows);
    },
    onFilter: (f) => {
      if (f) _luFilters.set(id, f); else _luFilters.delete(id);
      _renderLimitUp(_luRows);
    },
  });
}

/** 从涨停板整页离开（点到别的功能面板时用）：交给 nav 的 scope 切换统一收尾 */
/** 离开任何一个「整页表格」scope，回到全量（浮层面板打开前调用）。 */
function _leavePageScope() {
  const sc = State.aStockScope;
  // 离开热门板块时把下钻状态清掉：再进来应该看到板块榜，而不是上次那个板块的成分股
  if (sc === 'hot_sector') _hsDrill = null;
  if (!['limit_up', 'hot_sector', 'recommend', 'dividend'].includes(sc)) return;
  if (typeof window.switchAStockScope === 'function') { window.switchAStockScope('all'); return; }
  _leaveLimitUpPage();
}

function _leaveLimitUpPage() {
  if (State.aStockScope !== 'limit_up') return;
  if (typeof window.switchAStockScope === 'function') { window.switchAStockScope('all'); return; }
  const v = document.getElementById('view-market');
  if (v) v.classList.remove('lu-mode');
  const p = document.getElementById('limitup-panel');
  if (p) p.style.display = 'none';
}

/* ══════════════════════════════════════════════════════════════════
   热门板块 / 明日推荐 —— 整页表格（2026-11-18 晚）
   原来这两块是 #feature-panel 里的浮层，压在行情表/涨停板上，等于同一屏开着两套 tab。
   现在和涨停板、红利股一样各占一个 scope：
     · 共用工具栏那根（搜索框 / 计数 / 精简·标准·专业）
     · 共用 th_menu（筛选 / 字段说明 / 升序 / 降序）
     · 共用 .quote-table.q-fixed 的表头吸顶、行高、内边距
   四个整页面板（涨停板 / 红利 / 热门板块 / 明日推荐）由 nav.js 的 _setPagePanel 做互斥。
   ══════════════════════════════════════════════════════════════════ */
const _h = s => String(s == null ? '' : s).replace(/[&<>"']/g, c =>
  ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]));

/* 整页表格自己的加载条（2026-11-19）：
   用户要求「进度条放表格区域的中间，左边栏和 tab / 表头上面不用动」。
   ui-kit 那条 `.ui-progress` 只在「画面里没数据」时才露面，切 tab 时旧表格还挂在 DOM 里，
   它往往 100~200ms 就收工了（或者干脆不露面），所以这四张整页表各画一条自己的：
   panel 上加 `.is-busy`，CSS（.lu-panel.is-busy::after）在区域正中画一条扫动条。 */
function _panelBusy(id, on) {
  const p = document.getElementById(id);
  if (!p) return;
  p.classList.toggle('is-busy', !!on);
  /* 面板自带条一开就**压制**全局条（不是 end()）：两者都锚在同一块表格中心，
     首次加载时会同时露面。以前用 end()，但那是在请求发出之前调的 ——
     120ms 后 reveal 照样起来，实测并排两条（2026-11-20 美股热门板块）。
     面板条撤时再放开，若还有请求在飞、画面仍空，ui-kit 会把全局条补回来。 */
  if (window.UIProgress && UIProgress.suppress) {
    try { UIProgress.suppress(!!on); } catch (_) {}
  }
  /* 面板条也算「有进度条」：顺手把页面上的 data-loading-text 一起藏掉 */
  if (document.body) document.body.classList.toggle('wb-loading', !!on);
}

/* ── 热门板块（东财行业板块，m:90 t:2）───────────────────────────────
   维度是「板块」不是个股，所以列不复用 A_COLS：这里没有开高低、换手、PE。
   但表格规格、菜单、档位、计数行全部和另外三页同一套。 */
const _HS_COLS = [
  {
    id: 'rank', label: '排名', w: 52, num: true,
    tip: '按当日板块涨幅从高到低的名次。',
    get: it => Number(it._rank || 0),
    html: it => `<span class="q-dim">${it._rank}</span>`,
    ftext: it => String(it._rank || ''),
  },
  {
    id: 'name', label: '板块', w: 112,
    tip: '东财行业板块（二级行业口径）。点整行下钻到该板块成分股（领涨股会标出来）。',
    get: it => String(it.name || ''),
    html: it => `<b>${_h(it.name)}</b>`,
    ftext: it => String(it.name || ''),
  },
  {
    id: 'code', label: '板块代码', w: 84,
    tip: '东财板块代码（BKxxxx）。',
    get: it => String(it.symbol || ''),
    html: it => `<span class="q-dim">${_h(it.symbol)}</span>`,
    ftext: it => String(it.symbol || ''),
  },
  {
    id: 'index', label: '指数', w: 78, num: true,
    tip: '板块指数点位（东财 f2）。',
    get: it => Number(it.index || 0),
    html: it => fmt(it.index),
    ftext: it => (it.index == null ? '' : fmt(it.index)),
  },
  {
    id: 'pct', label: '涨跌幅', w: 74, num: true,
    tip: '板块整体涨跌幅（成分股按市值加权的指数涨幅）。',
    get: it => Number(it.change_pct || 0),
    html: it => `<span class="${colorClass(it.change_pct)}">${pctStr(it.change_pct)}</span>`,
    ftext: it => (it.change_pct == null ? '' : fmt(it.change_pct, 2)),
  },
  {
    id: 'turnover', label: '成交额', w: 80, num: true,
    tip: '板块成分股成交额合计。',
    get: it => Number(it.turnover || 0),
    html: it => `<span class="q-dim">${fmtVol(it.turnover)}</span>`,
    ftext: it => (it.turnover == null ? '' : fmtVol(it.turnover)),
  },
  {
    id: 'updown', label: '上涨/下跌', w: 88, num: true,
    tip: '板块内上涨家数 / 下跌家数。',
    get: it => Number(it.up_count || 0),
    html: it => `<span class="up">${it.up_count || 0}</span> / <span class="down">${it.down_count || 0}</span>`,
    ftext: it => `${it.up_count || 0}/${it.down_count || 0}`,
  },
  {
    id: 'uprate', label: '上涨占比', w: 76, num: true,
    tip: '上涨家数 ÷ (上涨 + 下跌)。衡量板块内部一致性：>70% 说明普涨，<30% 说明只有个别票在撑。',
    get: it => {
      const u = Number(it.up_count || 0), d = Number(it.down_count || 0);
      return (u + d) ? u / (u + d) * 100 : null;
    },
    html: it => {
      const u = Number(it.up_count || 0), d = Number(it.down_count || 0);
      if (!(u + d)) return '<span class="q-dim">—</span>';
      const r = u / (u + d) * 100;
      return `<span class="${r >= 70 ? 'up' : (r <= 30 ? 'down' : '')}">${r.toFixed(0)}%</span>`;
    },
    ftext: it => {
      const u = Number(it.up_count || 0), d = Number(it.down_count || 0);
      return (u + d) ? (u / (u + d) * 100).toFixed(0) : '';
    },
  },
  {
    id: 'leader', label: '领涨股', w: 100,
    tip: '板块内当日涨幅最大的成分股。点名字直接进个股详情；点整行下钻看该板块全部成分股。',
    get: it => String(it.leader_name || ''),
    // 名字和代码都包进同一个链接：整格点哪都进个股详情（不会误触「点行下钻」）
    html: it => (it.leader_name
      ? `<a href="javascript:void(0)" class="stock-link" onclick="event.stopPropagation();showDetailView('${_h(it.leader_symbol)}','${_h(it.leader_name)}')">`
        + `${_h(it.leader_name)}<span class="q-dim" style="margin-left:4px;font-size:10.5px">${_h(it.leader_symbol)}</span></a>`
      : '<span class="q-dim">—</span>'),
    ftext: it => String(it.leader_name || ''),
  },
  {
    id: 'leader_pct', label: '领涨涨幅', w: 78, num: true,
    tip: '领涨股当日涨跌幅。',
    get: it => Number(it.leader_pct || 0),
    html: it => `<span class="${colorClass(it.leader_pct)}">${pctStr(it.leader_pct)}</span>`,
    ftext: it => (it.leader_pct == null ? '' : fmt(it.leader_pct, 2)),
  },
];
const _HS_BY_ID = new Map(_HS_COLS.map(c => [c.id, c]));
const _HS_NUM = new Set(_HS_COLS.filter(c => c.num).map(c => c.id));
const _HS_TIERS = {
  lite: ['rank', 'name', 'pct', 'uprate', 'leader', 'leader_pct'],
  std: ['rank', 'name', 'code', 'index', 'pct', 'turnover', 'updown', 'leader', 'leader_pct'],
  pro: _HS_COLS.map(c => c.id),
};

/* ── 行内展开：板块 → 成分股 ────────────────────────────────────────────
   用户 2026-11-19：「这里需要点击可以下钻展示领涨股」，随后又改口：
   「这个点了下钻展示直接在行下面展开」。
   所以现在是**手风琴**：点热门板块的任意一行 → 该行下面长出一格（.hs-exp-row），
   里面是一张 8 列的成分股紧凑小表（`GET /api/sectors/constituents`，`sector_id` 直接给 BKxxxx，
   后端 `_parse_sector_id` 认裸码），默认涨跌幅降序所以领涨股在第一行并打「领涨」。
   点成分股行 → 个股详情；点同一板块行 / 「收起」 → 收回。板块榜本身从不换表。 */
const _ST_COLS = [
  {
    id: 'rank', label: '排名', w: 52,
    tip: '在当前排序下的名次。', get: it => Number(it._rank || 0),
    html: it => `<span class="q-dim">${it._rank || ''}</span>`,
    ftext: it => String(it._rank == null ? '' : it._rank),
  },
  {
    id: 'code', label: '代码', w: 76,
    tip: '标的代码（可点整行进详情）。', get: it => String(it.symbol || ''),
    html: it => `<span class="q-code">${_h(it.symbol)}</span>`,
    ftext: it => String(it.symbol || ''),
  },
  {
    id: 'name', label: '名称', w: 118,
    tip: '成分股名称；带「领涨」标签的是该板块当日涨幅第一。', get: it => String(it.name || ''),
    html: it => `<span>${_h(it.name)}</span>`
      + (_hsDrill && it.symbol === _hsDrill.leader_symbol ? '<span class="st-lead-tag">领涨</span>' : ''),
    ftext: it => String(it.name || ''),
  },
  {
    id: 'price', label: '现价', w: 78, num: true,
    tip: '最新价。', get: it => Number(it.price || 0),
    html: it => `<span class="${colorClass(it.change_pct)}">${it.price == null ? '—' : fmt(it.price, 2)}</span>`,
    ftext: it => (it.price == null ? '' : fmt(it.price, 2)),
  },
  {
    id: 'pct', label: '涨跌幅', w: 82, num: true,
    tip: '当日涨跌幅。', get: it => Number(it.change_pct || 0),
    html: it => `<span class="${colorClass(it.change_pct)}">${pctStr(it.change_pct)}</span>`,
    ftext: it => fmt(it.change_pct || 0, 2),
  },
  {
    id: 'amount', label: '成交额', w: 88, num: true,
    tip: '当日成交金额。', get: it => Number(it.turnover || 0),
    html: it => `<span>${it.turnover ? fmtVol(it.turnover) : '—'}</span>`,
    ftext: it => (it.turnover ? fmtVol(it.turnover) : ''),
  },
  {
    id: 'mcap', label: '总市值', w: 88, num: true,
    tip: '总市值（东财 f20）。', get: it => Number(it.mkt_cap || 0),
    html: it => `<span>${it.mkt_cap ? fmtVol(it.mkt_cap) : '—'}</span>`,
    ftext: it => (it.mkt_cap ? fmtVol(it.mkt_cap) : ''),
  },
  {
    id: 'inflow', label: '主力净流入', w: 100, num: true,
    tip: '主力资金净流入（东财 f62），正=净买入。', get: it => Number(it.net_inflow || 0),
    html: it => (it.net_inflow == null
      ? '<span class="q-dim">—</span>'
      : `<span class="${colorClass(it.net_inflow)}">${moneyFlowStr(it.net_inflow)}</span>`),
    ftext: it => (it.net_inflow == null ? '' : String(it.net_inflow)),
  },
];
const _ST_BY_ID = new Map(_ST_COLS.map(c => [c.id, c]));
const _ST_TIERS = {
  lite: ['rank', 'code', 'name', 'price', 'pct'],
  std: ['rank', 'code', 'name', 'price', 'pct', 'amount', 'mcap'],
  pro: _ST_COLS.map(c => c.id),
};

let _hsRows = [];
let _hsSortKey = 'pct';
let _hsSortDir = 1;          // 和 A 股同一语义：>0 降序（涨幅榜默认高的在前）
let _hsFilters = new Map();
let _hsAt = '';
let _hsSig = '';
/* 后端回了 stale（东财拉不到、用的是落盘快照）时这两项才有意义：
   _hsStale = 是不是快照，_hsDataTs = 快照的 Unix 秒。计数行要照这个写「数据截至 …」。 */
let _hsStale = false;
let _hsDataTs = 0;

/** Unix 秒 → 「HH:MM」；不是今天则带「MM-DD 」。 */
function _tsLabel(ts) {
  if (!ts) return '';
  const d = new Date(ts * 1000);
  const p = n => String(n).padStart(2, '0');
  const hm = `${p(d.getHours())}:${p(d.getMinutes())}`;
  const t = new Date();
  return (d.toDateString() === t.toDateString()) ? hm : `${p(d.getMonth() + 1)}-${p(d.getDate())} ${hm}`;
}
/* 展开状态：null = 全收起；否则 {code,name,leader_*,items,sortKey,sortDir,busy,err,at}
   2026-11-19 晚二改：原来是「整表换成成分股」，用户要的是「直接在行下面展开」，
   所以它现在是**手风琴**状态 —— 只记哪一个板块被展开、那份成分股数据是什么。 */
let _hsDrill = null;

function _hsVisible() {
  const p = document.getElementById('hotsector-panel');
  return !!p && p.offsetParent !== null;
}
/* 板块榜的列（永远这 10 列，不再因为下钻换列集） */
function _hsCols() {
  const tier = getStockTier();
  return (_HS_TIERS[tier] || _HS_TIERS.pro).map(id => _HS_BY_ID.get(id)).filter(Boolean);
}
/* 展开区里那张成分股小表的列 */
function _stCols() {
  const tier = getStockTier();
  return (_ST_TIERS[tier] || _ST_TIERS.pro).map(id => _ST_BY_ID.get(id)).filter(Boolean);
}
function _hsSearchHit(it) {
  const q = String(State.searchQuery || '').trim().toLowerCase();
  if (!q) return true;
  return String(it.name || '').toLowerCase().includes(q)
    || String(it.symbol || '').toLowerCase().includes(q)
    || String(it.leader_name || '').toLowerCase().includes(q);
}
function _hsMatch(it) {
  if (!_hsFilters || !_hsFilters.size) return true;
  for (const [id, f] of _hsFilters) {
    const c = _HS_BY_ID.get(id);
    if (!aFilterMatch(it, id, f, { text: x => (c ? c.ftext(x) : ''), val: x => (c ? c.get(x) : null) })) return false;
  }
  return true;
}
function _hsFilterSummary() {
  const filters = _hsFilters;
  if (!filters || !filters.size) return '';
  const parts = [];
  filters.forEach((f, id) => {
    const label = (_HS_BY_ID.get(id) || {}).label || id;
    if (f.mode === 'txt') parts.push(`${label}含「${f.v}」`);
    else if (f.mode === 'num') parts.push(`${label}${f.op}${f.v}`);
    else parts.push(`${label}=${[...f.vals].join('/')}`);
  });
  return parts.join('，');
}
function _hsCountHTML() {
  const all = _hsRows;
  if (!all.length) return '热门板块 · <span class="q-dim">暂无数据（非交易日或数据源未更新）</span>';
  const rows = all.filter(it => _hsSearchHit(it) && _hsMatch(it));
  const up = all.filter(it => Number(it.change_pct || 0) > 0).length;
  const down = all.filter(it => Number(it.change_pct || 0) < 0).length;
  const col = _HS_BY_ID.get(_hsSortKey) || _HS_BY_ID.get('pct');
  const fTxt = _hsFilters.size
    ? ` · <span class="q-filter-on">筛选 ${_hsFilterSummary()} → ${rows.length} 行</span>`
      + '<a href="javascript:void(0)" class="q-clear-filter">清除筛选</a>'
    : (State.searchQuery ? ` · 搜索「${State.searchQuery}」→ ${rows.length} 行` : '');
  return `热门板块共 <b>${all.length}</b> 个 · 上涨 <b class="up">${up}</b> / 下跌 <b class="down">${down}</b>`
    + ` · 按${col.label}${_hsSortDir > 0 ? '降序' : '升序'}`
    + fTxt
    + (_hsStale && _hsDataTs
      ? ` · <span class="hs-stale-tag">数据源未更新，榜单截至 ${_tsLabel(_hsDataTs)}</span>`
      : ` · ${_hsAt || now()} 抓取`)
    + ' · <a href="javascript:void(0)" class="hs-refresh" title="东财板块榜缓存 10 分钟，点这里强制重拉">刷新</a>';
}

/** 热门板块整页：先出缓存（切回来不转圈），再拉最新。 */
export async function showHotSectorPage(force = false) {
  const thead = document.getElementById('hs-thead');
  const tbody = document.getElementById('hs-tbody');
  const cnt = document.getElementById('market-count');
  if (!thead || !tbody) return;
  // 只有「显式刷新 / 重新点热门板块」才回到板块榜；
  // 从成分股点进个股详情再返回时 nav 也会走这里（force=false），必须留在下钻态。
  if (force) _hsDrill = null;
  const cached = FeatureState.cache.hot_sectors;
  if (!force && Array.isArray(cached) && cached.length) {
    _renderHotSector(cached);
  } else {
    thead.innerHTML = '';
    tbody.innerHTML = '';
    _panelBusy('hotsector-panel', true);
  }
  try {
    // 不走 apiGet：要把 msg / ts 一起读出来。东财 clist 断连后接口会回
    // {msg:'stale', data:[上一次落盘的榜单], ts:快照时间}，得让用户看出「这是几点的数据」，
    // 而不是拿当前时间当抓取时间（那样看起来像刚抓过却还是旧行情）。
    const res = await fetch('/api/hot_sectors').then(r => r.json());
    if (res && res.code !== 0) throw new Error((res && res.msg) || 'API error');
    const list = Array.isArray(res && res.data) ? res.data : [];
    _hsStale = !!(res && res.msg === 'stale');
    _hsDataTs = Number((res && res.ts) || 0);
    FeatureState.cache.hot_sectors = list;
    _hsAt = now();
    const badge = document.getElementById('feat-count-hot_sectors');
    if (badge) badge.textContent = list.length ? `(${list.length})` : '';
    const sig = list.map(it => `${it.symbol}:${it.change_pct}:${it.up_count}:${it.leader_symbol}`).join('|');
    // list 为空时 sig 也是空串，和初始的 _hsSig 相等 → 会误判成「数据没变」直接 return，
    // 页面就永远停在「加载中…」（东财挂了、接口返回 stale 空数组时实测会这样）。
    if (!force && list.length && sig === _hsSig && document.querySelector('#hs-tbody tr.hs-row')) return;
    _hsSig = sig;
    _renderHotSector(list);
  } catch (e) {
    // 已经有缓存渲染过就别把表擦掉：东财 push2 的 clist 会间歇性 RemoteDisconnected，
    // 这时候保留上一份数据 + 在计数行标一句「刷新失败」比整页空态有用得多。
    if (_hsRows.length) {
      if (cnt) cnt.innerHTML = _hsCountHTML()
        + ` <span class="div-err">刷新失败：${_h(e.message || '数据源不可用')}</span>`;
      return;
    }
    if (cnt) cnt.textContent = '热门板块 · 数据源不可用';
    thead.innerHTML = '';
    tbody.innerHTML = `<tr><td colspan="${_hsCols().length}" class="lu-empty lu-err">`
      + `数据源不可用：${_h(e.message || '请求失败')}</td></tr>`;
  } finally {
    _panelBusy('hotsector-panel', false);
  }
}

function _renderHotSector(list) {
  const thead = document.getElementById('hs-thead');
  const tbody = document.getElementById('hs-tbody');
  const cnt = document.getElementById('market-count');
  if (!thead || !tbody) return;
  _hsRows = (Array.isArray(list) ? list.slice() : []).map((it, i) => ({ ...it, _rank: i + 1 }));
  if (cnt) cnt.innerHTML = _hsCountHTML();

  const cols = _hsCols();
  if (!_hsRows.length) {
    thead.innerHTML = '';
    tbody.innerHTML = `<tr><td colspan="${cols.length}" class="lu-empty">暂无板块数据 · 东财板块榜接口暂时连不上`
      + '<a href="javascript:void(0)" class="hs-refresh" style="color:var(--accent);margin-left:6px">重试</a>'
      + '<span class="q-dim" style="margin-left:6px">（拿到一次之后会留快照，断源时显示收盘榜单）</span></td></tr>';
    _bindHsLinks();
    return;
  }

  thead.innerHTML = '<tr>' + cols.map(c => {
    const on = _hsSortKey === c.id;
    const ind = on ? (_hsSortDir > 0 ? '▼' : '▲') : '';
    const filt = _hsFilters.has(c.id);
    return `<th class="${c.num ? 'num' : ''}${on ? ' sorted' : ''}${filt ? ' has-filter' : ''}"`
      + ` data-hs-sort="${c.id}" style="width:${c.w}px"`
      + ` title="点开${c.label}菜单：筛选 / 说明 / 升序 / 降序">`
      + `${c.label}<span class="qth" data-tip="${c.tip}">?</span>`
      + `<i class="sort-ind">${ind}</i></th>`;
  }).join('') + '</tr>';
  thead.querySelectorAll('th[data-hs-sort]').forEach(th => {
    th.addEventListener('click', ev => { ev.stopPropagation(); _hsOpenThMenu(th, th.dataset.hsSort); });
  });

  const filtered = _hsRows.filter(it => _hsSearchHit(it) && _hsMatch(it));
  if (!filtered.length) {
    const why = _hsFilters.size ? `「${_hsFilterSummary()}」`
      : (State.searchQuery ? `「${State.searchQuery}」` : '当前条件');
    tbody.innerHTML = `<tr><td colspan="${cols.length}" class="lu-empty">没有符合${_h(why)}的板块，`
      + `<a href="javascript:void(0)" class="q-clear-filter2" style="color:var(--accent)">清除筛选</a></td></tr>`;
    const c2 = tbody.querySelector('.q-clear-filter2');
    if (c2) c2.addEventListener('click', () => {
      _hsFilters.clear(); State.searchQuery = '';
      const se = document.getElementById('market-search');
      if (se) se.value = '';
      _renderHotSector(_hsRows);
    });
    _bindHsLinks();
    return;
  }

  const col = _HS_BY_ID.get(_hsSortKey) || _HS_BY_ID.get('pct');
  const dir = _hsSortDir;
  const rows = filtered.slice().sort((a, b) => {
    const va = col.get(a), vb = col.get(b);
    if (va == null && vb == null) return 0;
    if (va == null) return 1;
    if (vb == null) return -1;
    if (typeof va === 'number' && typeof vb === 'number') return (vb - va) * dir;
    return String(va).localeCompare(String(vb)) * dir;
  });

  tbody.innerHTML = rows.map(it => {
    const open = !!_hsDrill && String(_hsDrill.code) === String(it.symbol);
    let html = `<tr class="hs-row${open ? ' is-open' : ''}"`
      + ` data-sector="${_h(it.symbol)}" data-name="${_h(it.name)}">`
      + cols.map(c => `<td class="${c.num ? 'num' : ''}">${c.html(it)}</td>`).join('')
      + '</tr>';
    // 展开行紧贴着板块行：整宽一格，里面是紧凑的成分股小表（_expHTML 负责画）
    if (open) html += `<tr class="hs-exp-row"><td colspan="${cols.length}">${_expHTML()}</td></tr>`;
    return html;
  }).join('');

  _bindHsLinks();
  _bindHsRowClicks();
}

/* 计数行 / 空态里的链接（展开区里的链接由 _bindHsRowClicks 的委托统一管） */
function _bindHsLinks() {
  const a = document.querySelector('#market-count .q-clear-filter');
  if (a) a.addEventListener('click', () => { _hsFilters.clear(); _renderHotSector(_hsRows); });
  // 计数行和空态各有一个「刷新 / 重试」，两处都绑（空态时计数行那个不一定在）
  document.querySelectorAll('#market-count .hs-refresh, #hs-tbody .hs-refresh').forEach(r => {
    r.addEventListener('click', ev => { ev.preventDefault(); showHotSectorPage(true); });
  });
}

/* 行点击（事件委托挂一次就够，tbody 每次重绘都会换 DOM）：
   板块行 → 展开/收起该板块的成分股；成分股行 → 个股详情；表头 → 小表排序。
   领涨股链接、计数行链接、展开区里的按钮都各自处理，别让它们顺带把行也切了。 */
function _bindHsRowClicks() {
  const panel = document.getElementById('hotsector-panel');
  if (!panel || panel.dataset.rowBound === '1') return;
  panel.dataset.rowBound = '1';
  panel.addEventListener('click', ev => {
    // 表头：点小表头只排序，点板块榜表头交给 th 自己的菜单
    const th = ev.target.closest('th[data-st-sort]');
    if (th) { ev.stopPropagation(); _stToggleSort(th.dataset.stSort); return; }
    if (ev.target.closest('th')) return;

    if (ev.target.closest('.hs-exp-close')) { ev.preventDefault(); closeHsDrill(); return; }
    if (ev.target.closest('.hs-retry')) {
      ev.preventDefault();
      const d = _hsDrill;
      if (d) openHsDrill({ symbol: d.code, name: d.name, leader_symbol: d.leader_symbol,
        leader_name: d.leader_name, leader_pct: d.leader_pct });
      return;
    }
    if (ev.target.closest('a.stock-link, .hs-refresh, .q-clear-filter, .q-clear-filter2')) return;
    if (ev.target.closest('#market-count')) return;

    // 展开区里的成分股行：必须**先**判它。`#hs-tbody tr` 也会命中嵌套小表的行
    // （它是 #hs-tbody 的后代），先取到的话会被当成板块行处理 → 点了没反应。
    const inner = ev.target.closest('.hs-exp-table tbody tr');
    if (inner) {
      const sym = inner.dataset.symbol;
      if (sym) window.showDetailView(sym, inner.dataset.name || sym);
      return;
    }

    const tr = ev.target.closest('#hs-tbody tr');
    if (!tr) return;
    // 展开行这一格里的空白处：什么都不做（别把展开收起来）
    if (tr.classList.contains('hs-exp-row')) return;
    if (tr.classList.contains('lu-empty')) return;

    const item = _hsRows.find(r => String(r.symbol) === tr.dataset.sector);
    if (!item) return;
    // 再点同一个板块 = 收起
    if (_hsDrill && String(_hsDrill.code) === String(item.symbol)) closeHsDrill();
    else openHsDrill(item);
  });
}

/* ── 展开：板块 → 成分股（行内手风琴）─────────────────────────────────
   2026-11-19 晚二改。原实现是「整表换成成分股 8 列」，用户看完说：
   「这个点了下钻展示直接在行下面展开」。
   现在点板块行只在该行下面插一条 .hs-exp-row（整宽一格），里面是紧凑的成分股小表：
   板块榜还在、位置不跳，再点同一行就收回去。同一时刻只展开一个板块。 */
export async function openHsDrill(item) {
  if (!item || !item.symbol) return;
  State.searchQuery = '';
  const se = document.getElementById('market-search');
  if (se) se.value = '';
  _hsDrill = {
    code: item.symbol, name: item.name || item.symbol,
    leader_symbol: item.leader_symbol || '', leader_name: item.leader_name || '',
    leader_pct: item.leader_pct,
    items: [], sortKey: 'pct', sortDir: 1,
    busy: true, err: '', at: '',
  };
  _renderHotSector(_hsRows);          // 先长出「加载中」的展开行
  try {
    // sector_id 直接给 BKxxxx：后端 _parse_sector_id 认裸码，走 push2 的 fs=b:BKxxxx
    const data = await apiGet(`/api/sectors/constituents?sector_id=${encodeURIComponent(item.symbol)}&limit=200`);
    if (!_hsDrill || _hsDrill.code !== item.symbol) return;   // 期间又点了别的板块 / 收起了
    _hsDrill.items = (Array.isArray(data.items) ? data.items : []).map((x, i) => ({ ...x, _rank: i + 1 }));
    _hsDrill.at = now();
    _hsDrill.busy = false;
    _renderHotSector(_hsRows);
  } catch (e) {
    if (!_hsDrill || _hsDrill.code !== item.symbol) return;
    _hsDrill.busy = false;
    _hsDrill.err = e.message || '请求失败';
    _renderHotSector(_hsRows);
  }
}

export function closeHsDrill() {
  if (!_hsDrill) return;
  _hsDrill = null;
  _renderHotSector(_hsRows);
}

/** 切到别的 scope / 别的市场时清掉展开状态（下次进热门板块应该是收起的）。 */
export function resetHotSectorDrill() { _hsDrill = null; }

/* 展开区里那张小表的排序：点表头切换，默认涨跌幅降序（领涨股天然第一行）。 */
function _stToggleSort(id) {
  const d = _hsDrill;
  if (!d || !_ST_BY_ID.has(id)) return;
  if (d.sortKey === id) d.sortDir = -d.sortDir;
  else { d.sortKey = id; d.sortDir = 1; }
  _renderHotSector(_hsRows);
}

/* 展开行里那一格的全部内容：标题行 + 成分股小表（或加载中 / 失败 / 空态） */
function _expHTML() {
  const d = _hsDrill;
  if (!d) return '';
  const n = d.items.length;
  const head = '<div class="hs-exp-head">'
    + `<b>${_h(d.name)}</b><span class="q-dim" style="margin-left:5px">${_h(d.code)}</span>`
    + (d.busy ? ' · 成分股加载中…' : ` · 共 <b>${n}</b> 只`)
    + (!d.busy && d.leader_name
      ? ` · 领涨 <b>${_h(d.leader_name)}</b> <span class="${colorClass(d.leader_pct)}">${pctStr(d.leader_pct)}</span>`
      : '')
    + (d.at ? ` · ${d.at} 抓取` : '')
    + '<a href="javascript:void(0)" class="hs-exp-close">收起</a></div>';

  if (d.busy) {
    return `<div class="hs-exp-box">${head}<div class="hs-exp-tip hs-exp-loading">正在拉取成分股…</div></div>`;
  }
  if (d.err) {
    return `<div class="hs-exp-box">${head}<div class="hs-exp-tip lu-err">成分股拉取失败：${_h(d.err)}`
      + '<a href="javascript:void(0)" class="hs-retry">重试</a></div></div>';
  }
  if (!n) {
    return `<div class="hs-exp-box">${head}<div class="hs-exp-tip">该板块暂无成分股数据（东财接口未返回）</div></div>`;
  }

  const cols = _stCols();
  const col = _ST_BY_ID.get(d.sortKey) || _ST_BY_ID.get('pct');
  const dir = d.sortDir;
  const rows = d.items.slice().sort((a, b) => {
    const va = col.get(a), vb = col.get(b);
    if (va == null && vb == null) return 0;
    if (va == null) return 1;
    if (vb == null) return -1;
    if (typeof va === 'number' && typeof vb === 'number') return (vb - va) * dir;   // dir>0 = 降序
    return String(va).localeCompare(String(vb)) * dir;
  });

  const ths = cols.map(c => {
    const on = d.sortKey === c.id;
    return `<th class="${c.num ? 'num' : ''}${on ? ' sorted' : ''}" data-st-sort="${c.id}"`
      + ` title="点一下按${c.label}排序">${c.label}<i class="sort-ind">${on ? (dir > 0 ? '▼' : '▲') : ''}</i></th>`;
  }).join('');

  const trs = rows.map(it => {
    const lead = it.symbol === d.leader_symbol;
    return `<tr data-symbol="${_h(it.symbol)}" data-name="${_h(it.name)}"${lead ? ' class="is-leader"' : ''}>`
      + cols.map(c => `<td class="${c.num ? 'num' : ''}">${c.html(it)}</td>`).join('')
      + '</tr>';
  }).join('');

  return `<div class="hs-exp-box">${head}`
    + '<div class="hs-exp-scroll">'
    + `<table class="hs-exp-table"><thead><tr>${ths}</tr></thead><tbody>${trs}</tbody></table>`
    + '</div></div>';
}

function _hsOpenThMenu(th, id) {
  const col = _HS_BY_ID.get(id);
  if (!col) return;
  const values = new Map();
  _hsRows.forEach(it => {
    const t = col.ftext(it);
    if (t !== '') values.set(t, (values.get(t) || 0) + 1);
  });
  openThMenu(th, {
    id, label: col.label, tip: col.tip, hint: '页内排序/筛选',
    numeric: _HS_NUM.has(id),
    values,
    curDir: _hsSortKey === id ? _hsSortDir : 0,
    curFilter: _hsFilters.get(id) || null,
    onSort: (dir) => {
      _hsSortKey = id;
      _hsSortDir = dir > 0 ? 1 : -1;     // 菜单语义 -1 升序 / 1 降序，与本页一致
      _renderHotSector(_hsRows);
    },
    onFilter: (f) => {
      if (f) _hsFilters.set(id, f); else _hsFilters.delete(id);
      _renderHotSector(_hsRows);
    },
  });
}

/* ── 明日推荐（多因子打分）─────────────────────────────────────────────
   三个视图：今日推荐 / 历史评估 / 因子权重。都用同一张整页表格渲染，
   区别只是列和行不同 —— 不再回 #feature-panel 浮层（那会跟整页表格叠在一起）。 */
const _REC_COLS = [
  {
    id: 'rank', label: '排名', w: 52, num: true,
    tip: '按多因子综合分从高到低的名次。',
    get: it => Number(it.rank || 0),
    html: it => `<span class="q-dim">${it.rank}</span>`,
    ftext: it => String(it.rank || ''),
  },
  {
    id: 'code', label: '代码', w: 72,
    tip: '股票代码。点行可进个股详情。',
    get: it => String(it.symbol || ''),
    html: it => `<span class="q-code">${_h(it.symbol)}</span>`,
    ftext: it => String(it.symbol || ''),
  },
  {
    id: 'name', label: '名称', w: 84,
    tip: '股票名称。',
    get: it => String(it.name || ''),
    html: it => `<span class="q-name">${_h(it.name)}</span>`,
    ftext: it => String(it.name || ''),
  },
  {
    id: 'board', label: '板块', w: 56,
    tip: '按代码前缀判定（与行情表同一套规则）。',
    get: it => A_COLS.board.cell(it).replace(/<[^>]+>/g, ''),
    html: it => A_COLS.board.cell({ ...it, board: it.board || null }),
    ftext: it => A_COLS.board.cell(it).replace(/<[^>]+>/g, ''),
  },
  {
    id: 'price', label: '现价', w: 70, num: true,
    tip: '推荐生成时的最新价。',
    get: it => (it.current_price == null ? null : Number(it.current_price)),
    html: it => (it.current_price == null ? '—' : fmt(it.current_price)),
    ftext: it => (it.current_price == null ? '' : fmt(it.current_price)),
  },
  {
    id: 'base', label: '基准价', w: 70, num: true,
    tip: '生成推荐当日的基准价（T 日收盘/最新价），用来算评估时的收益。',
    get: it => (it.base_price == null ? null : Number(it.base_price)),
    html: it => (it.base_price == null ? '—' : `<span class="q-dim">${fmt(it.base_price)}</span>`),
    ftext: it => (it.base_price == null ? '' : fmt(it.base_price)),
  },
  {
    id: 'pct', label: '今日涨跌', w: 78, num: true,
    tip: '相对基准价的涨跌幅（推荐后的表现）。',
    get: it => (it.pct_chg == null ? null : Number(it.pct_chg)),
    html: it => (it.pct_chg == null ? '—'
      : `<span class="${it.pct_chg > 0 ? 'up' : (it.pct_chg < 0 ? 'down' : '')}">`
        + `${it.pct_chg > 0 ? '+' : ''}${it.pct_chg.toFixed(2)}%</span>`),
    ftext: it => (it.pct_chg == null ? '' : it.pct_chg.toFixed(2)),
  },
  {
    id: 'score', label: '综合分', w: 76, num: true,
    tip: '多因子加权后的总分（0~100），越高越靠前。',
    get: it => Number(it.score || 0),
    html: it => `<b class="up">${fmt(it.score)}</b>`,
    ftext: it => fmt(it.score),
  },
  {
    id: 'factors', label: '因子明细', w: 292,
    tip: '各因子得分（0~100）。整行按分数排前 3 个显示，剩下的悬停看全量；'
       + '因子权重会按近 20 日 IC 迭代（见计数行「因子权重」）。',
    get: it => Number(it.score || 0),
    // 9 个因子全画成「60px 条 + 名」要 1000px，一列塞不下（原来被截成 3 个半）。
    // 改成排前 3 的紧凑 chip，完整清单挂在 title 上。
    html: it => {
      const ent = Object.entries(it.factors || {})
        .map(([k, v]) => [k, Number(v) || 0])
        .sort((a, b) => b[1] - a[1]);
      if (!ent.length) return '<span class="q-dim">—</span>';
      const top = ent.slice(0, 3).map(([k, v]) =>
        `<span class="factor-chip">${_h(k)} ${v.toFixed(0)}</span>`).join('');
      const more = ent.length > 3 ? `<span class="q-dim" style="font-size:10.5px">+${ent.length - 3}</span>` : '';
      const all = ent.map(([k, v]) => `${k} ${v.toFixed(0)}`).join(' · ');
      return `<span title="${_h(all)}">${top}${more}</span>`;
    },
    ftext: it => Object.entries(it.factors || {}).map(([k, v]) => `${k}${v}`).join(' '),
  },
];
const _REC_BY_ID = new Map(_REC_COLS.map(c => [c.id, c]));
const _REC_NUM = new Set(_REC_COLS.filter(c => c.num).map(c => c.id));
const _REC_TIERS = {
  lite: ['rank', 'code', 'name', 'pct', 'score'],
  std: ['rank', 'code', 'name', 'board', 'price', 'base', 'pct', 'score'],
  pro: _REC_COLS.map(c => c.id),
};
// 历史评估 / 因子权重：两套固定列（档位只对「今日推荐」有意义）
const _REC_EVAL_COLS = [
  { label: '预测日期', w: 110, num: false },
  { label: '推荐数', w: 80, num: true },
  { label: '命中', w: 72, num: true },
  { label: '命中率', w: 86, num: true },
  { label: '平均涨跌幅', w: 100, num: true },
];
const _REC_FACTOR_COLS = [
  { label: '因子', w: 120, num: false },
  { label: '当前权重', w: 96, num: true },
  { label: '权重条', w: 200, num: false },
  { label: '近20日IC', w: 100, num: true },
];

let _recView = 'today';       // today | eval | factors
let _recData = { today: null, eval: null, factors: null };
let _recRows = [];
let _recSortKey = 'rank';
let _recSortDir = -1;         // A 股语义：<0 升序（排名 1 在前）
let _recFilters = new Map();
let _recSig = '';

function _recVisible() {
  const p = document.getElementById('recommend-panel');
  return !!p && p.offsetParent !== null;
}
function _recCols() {
  const tier = getStockTier();
  return (_REC_TIERS[tier] || _REC_TIERS.pro).map(id => _REC_BY_ID.get(id)).filter(Boolean);
}
function _recSearchHit(it) {
  const q = String(State.searchQuery || '').trim().toLowerCase();
  if (!q) return true;
  return String(it.symbol || '').toLowerCase().includes(q)
    || String(it.name || '').toLowerCase().includes(q);
}
function _recMatch(it) {
  if (!_recFilters.size) return true;
  for (const [id, f] of _recFilters) {
    const c = _REC_BY_ID.get(id);
    if (!aFilterMatch(it, id, f, { text: x => (c ? c.ftext(x) : ''), val: x => (c ? c.get(x) : null) })) return false;
  }
  return true;
}
function _recFilterSummary() {
  if (!_recFilters.size) return '';
  const parts = [];
  _recFilters.forEach((f, id) => {
    const label = (_REC_BY_ID.get(id) || {}).label || id;
    if (f.mode === 'txt') parts.push(`${label}含「${f.v}」`);
    else if (f.mode === 'num') parts.push(`${label}${f.op}${f.v}`);
    else parts.push(`${label}=${[...f.vals].join('/')}`);
  });
  return parts.join('，');
}
const _recLink = (view, label) =>
  `<a href="javascript:void(0)" class="rec-view${_recView === view ? ' on' : ''}" data-view="${view}">${label}</a>`;

function _recCountHTML() {
  const head = '明日推荐'
    + (_recView === 'today' ? '' : (_recView === 'eval' ? ' · 历史评估' : ' · 因子权重'));
  const tabs = ` · ${_recLink('today', '今日推荐')} ${_recLink('eval', '历史评估')} ${_recLink('factors', '因子权重')}`;
  const d = _recData[_recView];
  if (_recView === 'today') {
    const items = (d && d.items) || [];
    if (!items.length) {
      return `${head} · <span class="q-dim">暂无推荐</span>${tabs} · <a href="javascript:void(0)" class="rec-run">立即生成</a>`;
    }
    const fd = s => (s ? `${s.slice(0, 4)}-${s.slice(4, 6)}-${s.slice(6, 8)}` : '—');
    const shown = _recRows.filter(it => _recSearchHit(it) && _recMatch(it)).length;
    const col = _REC_BY_ID.get(_recSortKey) || _REC_BY_ID.get('rank');
    const fTxt = _recFilters.size
      ? ` · <span class="q-filter-on">筛选 ${_recFilterSummary()} → ${shown} 行</span>`
        + '<a href="javascript:void(0)" class="q-clear-filter">清除筛选</a>'
      : (State.searchQuery ? ` · 搜索「${State.searchQuery}」→ ${shown} 行` : '');
    return `${head} · ${fd(d.date)} 生成 · 预测 ${fd(d.predicted_for)} · 共 <b>${items.length}</b> 只`
      + ` · 按${col.label}${_recSortDir > 0 ? '降序' : '升序'}${fTxt}${tabs}`
      + ' · <a href="javascript:void(0)" class="rec-run" title="拉全量行情重新打分（约 30~60 秒）">立即生成</a>';
  }
  if (_recView === 'eval') {
    const s = (d && d.summary) || {};
    if (!(d && (d.daily || []).length)) return `${head} · <span class="q-dim">尚无评估结果（需在 T 日推荐后，T+1 触发）</span>${tabs}`;
    return `${head} · 近 30 日 <b>${s.total}</b> 次预测，命中 <b>${s.hits}</b>`
      + `（<b class="${s.hit_rate >= 0.5 ? 'up' : 'down'}">${(s.hit_rate * 100).toFixed(1)}%</b>）`
      + ` · 平均收益 <b class="${s.avg_pct >= 0 ? 'up' : 'down'}">${pctStr(s.avg_pct)}</b>${tabs}`;
  }
  const hist = (d && d.history) || [];
  const ver = hist.length ? hist[0].version : null;
  return `${head} · ${ver ? `当前版本 <b>${_h(ver)}</b>` : '初始等权（尚未迭代）'}${tabs}`;
}

/** 明日推荐整页：按当前视图拉数据（三个视图各自缓存）。 */
export async function showRecommendPage(force = false) {
  const thead = document.getElementById('rec-thead');
  const tbody = document.getElementById('rec-tbody');
  const cnt = document.getElementById('market-count');
  if (!thead || !tbody) return;
  const view = _recView;
  if (!force && _recData[view]) {
    _renderRecommend();
  } else {
    thead.innerHTML = '';
    tbody.innerHTML = '';
    _panelBusy('recommend-panel', true);
  }
  try {
    let data;
    if (view === 'today') data = await apiGet('/api/recommendations');
    else if (view === 'eval') data = await apiGet('/api/recommendations/eval?days=30');
    else data = await apiGet('/api/recommendations/factors');
    _recData[view] = data;
    if (view === 'today') {
      const n = ((data && data.items) || []).length;
      const badge = document.getElementById('feat-count-recommend');
      if (badge) badge.textContent = n ? `(${n})` : '';
      const sig = ((data && data.items) || []).map(it => `${it.symbol}:${it.score}:${it.pct_chg}`).join('|');
      // 同上：没有推荐（周末 / 还没生成）时 sig 是空串，别被当成「没变化」卡在加载中
      if (!force && n && sig === _recSig && document.querySelector('#rec-tbody tr')) return;
      _recSig = sig;
    }
    if (view !== _recView) return;         // 请求期间用户又切了视图
    _renderRecommend();
  } catch (e) {
    if (_recRows.length && _recView === 'today') {      // 有旧数据就留着，别擦成空页
      if (cnt) cnt.innerHTML = _recCountHTML()
        + ` <span class="div-err">刷新失败：${_h(e.message || '请求失败')}</span>`;
      return;
    }
    if (cnt) cnt.textContent = '明日推荐 · 加载失败';
    thead.innerHTML = '';
    tbody.innerHTML = `<tr><td colspan="9" class="lu-empty lu-err">`
      + `${_h(e.message || '请求失败')}</td></tr>`;
  } finally {
    // 上面有两处提前 return（同样的签名不重绘 / 请求期间切了视图），finally 一定要兜住，
    // 否则条会一直扫下去。
    _panelBusy('recommend-panel', false);
  }
}

function _recSetView(view) {
  if (!['today', 'eval', 'factors'].includes(view)) return;
  if (_recView === view) return;
  _recView = view;
  _recFilters.clear();
  _recSortKey = view === 'today' ? 'rank' : '';
  _recSortDir = -1;
  showRecommendPage();
}

function _renderRecommend() {
  const thead = document.getElementById('rec-thead');
  const tbody = document.getElementById('rec-tbody');
  const cnt = document.getElementById('market-count');
  if (!thead || !tbody) return;
  if (cnt) cnt.innerHTML = _recCountHTML();
  _bindRecLinks();

  if (_recView === 'eval') return _renderRecEvalPage(thead, tbody);
  if (_recView === 'factors') return _renderRecFactorPage(thead, tbody);

  const d = _recData.today || {};
  const items = (d.items || []).slice();
  _recRows = items;
  const cols = _recCols();
  if (!items.length) {
    thead.innerHTML = '';
    tbody.innerHTML = `<tr><td colspan="${cols.length}" class="lu-empty">暂无推荐 · 点计数行末尾「立即生成」跑一次</td></tr>`;
    return;
  }

  thead.innerHTML = '<tr>' + cols.map(c => {
    const on = _recSortKey === c.id;
    const ind = on ? (_recSortDir > 0 ? '▼' : '▲') : '';
    const filt = _recFilters.has(c.id);
    return `<th class="${c.num ? 'num' : ''}${on ? ' sorted' : ''}${filt ? ' has-filter' : ''}"`
      + ` data-rec-sort="${c.id}" style="width:${c.w}px"`
      + ` title="点开${c.label}菜单：筛选 / 说明 / 升序 / 降序">`
      + `${c.label}<span class="qth" data-tip="${c.tip}">?</span>`
      + `<i class="sort-ind">${ind}</i></th>`;
  }).join('') + '</tr>';
  thead.querySelectorAll('th[data-rec-sort]').forEach(th => {
    th.addEventListener('click', ev => { ev.stopPropagation(); _recOpenThMenu(th, th.dataset.recSort); });
  });

  const filtered = items.filter(it => _recSearchHit(it) && _recMatch(it));
  const col = _REC_BY_ID.get(_recSortKey) || _REC_BY_ID.get('rank');
  const dir = _recSortDir;
  const rows = filtered.slice().sort((a, b) => {
    const va = col.get(a), vb = col.get(b);
    if (va == null && vb == null) return 0;
    if (va == null) return 1;
    if (vb == null) return -1;
    if (typeof va === 'number' && typeof vb === 'number') return (vb - va) * dir;
    return String(va).localeCompare(String(vb)) * dir;
  });

  tbody.innerHTML = rows.map(it => {
    const name = String(it.name || '').replace(/'/g, "\\'").replace(/"/g, '');
    return `<tr data-symbol="${_h(it.symbol)}" data-name="${_h(name)}"`
      + ` onclick="showDetailView('${_h(it.symbol)}','${_h(name)}')">`
      + cols.map(c => `<td class="${c.num ? 'num' : ''}">${c.html(it)}</td>`).join('')
      + '</tr>';
  }).join('') + `<tr><td colspan="${cols.length}" class="rec-disclaimer">`
    + '⚠ 仅供学习研究，不构成任何投资建议；策略尚未经长期回测验证，盈亏自负。</td></tr>';
}

function _renderRecEvalPage(thead, tbody) {
  const d = _recData.eval || {};
  const daily = d.daily || [];
  const cols = _REC_EVAL_COLS;
  if (!daily.length) {
    thead.innerHTML = '';
    tbody.innerHTML = `<tr><td colspan="${cols.length}" class="lu-empty">尚无评估结果</td></tr>`;
    return;
  }
  const fd = s => (s ? `${s.slice(0, 4)}-${s.slice(4, 6)}-${s.slice(6, 8)}` : '—');
  thead.innerHTML = '<tr>' + cols.map(c =>
    `<th class="${c.num ? 'num' : ''}" style="width:${c.w}px">${c.label}</th>`).join('') + '</tr>';
  tbody.innerHTML = daily.map(r => `<tr>
      <td>${fd(r.date)}</td>
      <td class="num">${r.n}</td>
      <td class="num">${r.hits}</td>
      <td class="num ${r.hit_rate >= 0.5 ? 'up' : 'down'}">${(r.hit_rate * 100).toFixed(1)}%</td>
      <td class="num ${r.avg_pct >= 0 ? 'up' : 'down'}">${pctStr(r.avg_pct)}</td>
    </tr>`).join('');
}

function _renderRecFactorPage(thead, tbody) {
  const d = _recData.factors || {};
  const cur = d.current || {};
  const history = d.history || [];
  const cols = _REC_FACTOR_COLS;
  const latestVer = history.length ? history[0].version : null;
  const icMap = {};
  history.filter(h => h.version === latestVer).forEach(h => { icMap[h.factor] = h.ic; });
  const keys = Object.keys(cur);
  if (!keys.length) {
    thead.innerHTML = '';
    tbody.innerHTML = `<tr><td colspan="${cols.length}" class="lu-empty">暂无因子数据</td></tr>`;
    return;
  }
  const maxW = Math.max(...Object.values(cur), 1);
  thead.innerHTML = '<tr>' + cols.map(c =>
    `<th class="${c.num ? 'num' : ''}" style="width:${c.w}px">${c.label}</th>`).join('') + '</tr>';
  tbody.innerHTML = keys.map(k => {
    const w = Number(cur[k]) || 0;
    const ic = icMap[k];
    const icCls = ic > 0 ? 'up' : (ic < 0 ? 'down' : '');
    return `<tr>
      <td><b>${_h(k)}</b></td>
      <td class="num">${w.toFixed(3)}</td>
      <td><span class="factor-bar" style="width:180px;"><i style="width:${(w / maxW * 100).toFixed(1)}%"></i></span></td>
      <td class="num ${icCls}">${ic !== undefined && ic !== null ? ic.toFixed(4) : '—'}</td>
    </tr>`;
  }).join('');
}

function _bindRecLinks() {
  const cnt = document.getElementById('market-count');
  if (!cnt) return;
  cnt.querySelectorAll('.rec-view').forEach(a => {
    a.addEventListener('click', () => _recSetView(a.dataset.view));
  });
  const run = cnt.querySelector('.rec-run');
  if (run) run.addEventListener('click', () => runRecommendation());
  const clr = cnt.querySelector('.q-clear-filter');
  if (clr) clr.addEventListener('click', () => { _recFilters.clear(); _renderRecommend(); });
}

function _recOpenThMenu(th, id) {
  const col = _REC_BY_ID.get(id);
  if (!col) return;
  const values = new Map();
  _recRows.forEach(it => {
    const t = col.ftext(it);
    if (t !== '') values.set(t, (values.get(t) || 0) + 1);
  });
  openThMenu(th, {
    id, label: col.label, tip: col.tip, hint: '页内排序/筛选',
    numeric: _REC_NUM.has(id),
    values,
    curDir: _recSortKey === id ? _recSortDir : 0,
    curFilter: _recFilters.get(id) || null,
    onSort: (dir) => {
      _recSortKey = id;
      _recSortDir = dir > 0 ? 1 : -1;
      _renderRecommend();
    },
    onFilter: (f) => {
      if (f) _recFilters.set(id, f); else _recFilters.delete(id);
      _renderRecommend();
    },
  });
}

// 档位 / 搜索广播：四个整页面板各自判断可见性再重画
(window.__wbTierHooks = window.__wbTierHooks || []).push(() => {
  if (_hsVisible()) _renderHotSector(_hsRows);
  if (_recVisible()) _renderRecommend();
});
(window.__wbSearchHooks = window.__wbSearchHooks || []).push(() => {
  if (_hsVisible()) _renderHotSector(_hsRows);
  if (_recVisible()) _renderRecommend();
});


export function renderFeaturePanel(feat, list) {
  const thead = document.getElementById('feature-thead');
  const tbody = document.getElementById('feature-tbody');
  const meta = document.getElementById('feature-panel-meta');
  if (!list || list.length === 0) {
    meta.textContent = '暂无数据（非交易日或数据源未更新）';
    thead.innerHTML = '';
    tbody.innerHTML = '<tr><td colspan="9" style="text-align:center;color:var(--text3);padding:20px;">暂无数据</td></tr>';
    return;
  }
  if (feat === 'limit_up') {
    meta.textContent = `共 ${list.length} 只 · ${now()}`;
    thead.innerHTML = `<tr>
      <th>代码</th><th>名称</th>
      <th class="num">最新价</th><th class="num">涨幅</th>
      <th>封板时间</th><th class="num">连板</th>
      <th class="num">开板次数</th><th class="num">成交额(亿)</th>
    </tr>`;
    tbody.innerHTML = list.map(it => {
      const turnover = it.turnover ? (it.turnover / 1e8).toFixed(2) : '—';
      return `<tr data-symbol="${it.symbol}" data-name="${it.name}" onclick="showDetailView('${it.symbol}','${it.name}')">
        <td><code>${it.symbol}</code></td>
        <td>${it.name}</td>
        <td class="num up">${fmt(it.price)}</td>
        <td class="num up">${pctStr(it.change_pct)}</td>
        <td>${it.fbt || '—'}</td>
        <td class="num">${it.zbc || 1}</td>
        <td class="num">${it.open_count || 0}</td>
        <td class="num">${turnover}</td>
      </tr>`;
    }).join('');
  } else {
    meta.textContent = `共 ${list.length} 个板块 · ${now()}`;
    thead.innerHTML = `<tr>
      <th>板块</th>
      <th class="num">涨跌幅</th>
      <th class="num">上涨/下跌</th>
      <th>领涨股</th>
      <th class="num">领涨股涨幅</th>
    </tr>`;
    tbody.innerHTML = list.map(it => {
      const cls = colorClass(it.change_pct);
      const lcls = colorClass(it.leader_pct);
      const codeStr = it.symbol ? ` <code style="color:var(--text3);font-size:11px;">${it.symbol}</code>` : '';
      return `<tr>
        <td><b>${it.name}</b>${codeStr}</td>
        <td class="num ${cls}">${pctStr(it.change_pct)}</td>
        <td class="num"><span class="up">${it.up_count || 0}</span> / <span class="down">${it.down_count || 0}</span></td>
        <td>${it.leader_name || '—'}</td>
        <td class="num ${lcls}">${pctStr(it.leader_pct)}</td>
      </tr>`;
    }).join('');
  }
}

export async function switchRecTab(tab) {
  FeatureState.recTab = tab;
  document.querySelectorAll('.rec-tab').forEach(t => t.classList.toggle('active', t.dataset.tab === tab));
  await loadRecTab(tab);
}

export async function loadRecTab(tab) {
  const meta = document.getElementById('feature-panel-meta');
  const thead = document.getElementById('feature-thead');
  const tbody = document.getElementById('feature-tbody');
  meta.textContent = '加载中...';
  thead.innerHTML = '';
  tbody.innerHTML = '<tr data-loading-text><td colspan="9" style="text-align:center;color:var(--text3);padding:20px;">加载中...</td></tr>';
  try {
    if (tab === 'today') {
      renderRecToday(await apiGet('/api/recommendations'));
    } else if (tab === 'eval') {
      renderRecEval(await apiGet('/api/recommendations/eval?days=30'));
    } else if (tab === 'factors') {
      renderRecFactors(await apiGet('/api/recommendations/factors'));
    }
  } catch (e) {
    meta.textContent = '加载失败';
    tbody.innerHTML = `<tr><td colspan="9" style="text-align:center;color:var(--down);padding:20px;">${e.message || '请求失败'}</td></tr>`;
  }
}

export function renderRecToday(data) {
  const meta = document.getElementById('feature-panel-meta');
  const thead = document.getElementById('feature-thead');
  const tbody = document.getElementById('feature-tbody');
  const items = (data && data.items) || [];
  if (!items.length) {
    meta.textContent = '暂无推荐 · 点击右侧"立即生成"';
    thead.innerHTML = '';
    tbody.innerHTML = '<tr><td colspan="9" style="text-align:center;color:var(--text3);padding:20px;">暂无数据，请先生成推荐</td></tr>';
    document.getElementById('feat-count-recommend').textContent = '';
    return;
  }
  const fmtDate = s => s ? `${s.slice(0,4)}-${s.slice(4,6)}-${s.slice(6,8)}` : '—';
  meta.textContent = `${fmtDate(data.date)} 生成 · 预测 ${fmtDate(data.predicted_for)} · 共 ${items.length} 只`;
  document.getElementById('feat-count-recommend').textContent = `(${items.length})`;
  thead.innerHTML = `<tr>
    <th>排名</th><th>代码</th><th>名称</th>
    <th class="num">基准价</th><th class="num">现价</th><th class="num">今日涨跌</th><th class="num">综合分</th>
    <th>因子明细</th>
  </tr>`;
  tbody.innerHTML = items.map(it => {
    const factorCells = Object.entries(it.factors || {}).map(([k, v]) =>
      `<span class="factor-cell" title="${k}: ${v}">
         <span class="factor-bar"><i style="width:${Math.max(0, Math.min(100, v))}%"></i></span>${k}
       </span>`
    ).join(' ');
    const sym = it.symbol || '';
    const tag = sym.startsWith('30') || sym.startsWith('68') ? '<span style="color:#ff6b6b;font-size:11px;margin-left:4px;border:1px solid #ff6b6b;border-radius:3px;padding:0 2px;">创</span>' :
                sym.startsWith('8') || sym.startsWith('4') ? '<span style="color:#4ecdc4;font-size:11px;margin-left:4px;border:1px solid #4ecdc4;border-radius:3px;padding:0 2px;">北</span>' : '';
    const pct = it.pct_chg;
    const pctClass = pct > 0 ? 'up' : (pct < 0 ? 'down' : '');
    const pctStrVal = pct != null ? (pct > 0 ? '+' : '') + pct.toFixed(2) + '%' : '—';
    const curPrice = it.current_price != null ? fmt(it.current_price) : '—';
    return `<tr onclick="showDetailView('${it.symbol}','${it.name}')" style="cursor:pointer;">
      <td><b>${it.rank}</b></td>
      <td><code>${it.symbol}</code></td>
      <td>${it.name}${tag}</td>
      <td class="num">${fmt(it.base_price)}</td>
      <td class="num">${curPrice}</td>
      <td class="num ${pctClass}"><b>${pctStrVal}</b></td>
      <td class="num up"><b>${fmt(it.score)}</b></td>
      <td>${factorCells}</td>
    </tr>`;
  }).join('') + `
    <tr><td colspan="8" class="rec-disclaimer">
      ⚠ 仅供学习研究，不构成任何投资建议；策略尚未经长期回测验证，盈亏自负。
    </td></tr>`;
}

export function renderRecEval(data) {
  const meta = document.getElementById('feature-panel-meta');
  const thead = document.getElementById('feature-thead');
  const tbody = document.getElementById('feature-tbody');
  const d = data || {};
  const s = d.summary || {};
  const daily = d.daily || [];
  if (!daily.length) {
    meta.textContent = '暂无回测数据（需在 T 日推荐后，T+1 触发评估）';
    thead.innerHTML = '';
    tbody.innerHTML = '<tr><td colspan="9" style="text-align:center;color:var(--text3);padding:20px;">尚无评估结果</td></tr>';
    return;
  }
  const fmtDate = s => s ? `${s.slice(0,4)}-${s.slice(4,6)}-${s.slice(6,8)}` : '—';
  meta.textContent = `近30日：${s.total} 次预测，命中 ${s.hits}（${(s.hit_rate*100).toFixed(1)}%），平均收益 ${(s.avg_pct).toFixed(2)}%`;
  thead.innerHTML = `<tr>
    <th>预测日期</th><th class="num">推荐数</th><th class="num">命中</th>
    <th class="num">命中率</th><th class="num">平均涨跌幅</th>
  </tr>`;
  tbody.innerHTML = daily.map(r => `<tr>
    <td>${fmtDate(r.date)}</td>
    <td class="num">${r.n}</td>
    <td class="num">${r.hits}</td>
    <td class="num ${r.hit_rate >= 0.5 ? 'up' : 'down'}">${(r.hit_rate*100).toFixed(1)}%</td>
    <td class="num ${r.avg_pct >= 0 ? 'up' : 'down'}">${pctStr(r.avg_pct)}</td>
  </tr>`).join('');
}

export function renderRecFactors(data) {
  const meta = document.getElementById('feature-panel-meta');
  const thead = document.getElementById('feature-thead');
  const tbody = document.getElementById('feature-tbody');
  const cur = (data && data.current) || {};
  const history = (data && data.history) || [];
  const latestVer = history.length ? history[0].version : null;
  const icMap = {};
  history.filter(h => h.version === latestVer).forEach(h => { icMap[h.factor] = h.ic; });
  meta.textContent = latestVer ? `当前版本：${latestVer}` : '使用初始等权（尚未迭代）';
  thead.innerHTML = `<tr>
    <th>因子</th><th class="num">当前权重</th><th>权重条</th>
    <th class="num">近20日IC</th>
  </tr>`;
  const maxW = Math.max(...Object.values(cur), 1);
  tbody.innerHTML = Object.entries(cur).map(([k, w]) => {
    const ic = icMap[k];
    const icCls = ic > 0 ? 'up' : (ic < 0 ? 'down' : '');
    return `<tr>
      <td><b>${k}</b></td>
      <td class="num">${w.toFixed(3)}</td>
      <td><span class="factor-bar" style="width:120px;"><i style="width:${(w/maxW*100).toFixed(1)}%"></i></span></td>
      <td class="num ${icCls}">${ic !== undefined ? ic.toFixed(4) : '—'}</td>
    </tr>`;
  }).join('');
}

export async function runRecommendation() {
  const btn = document.getElementById('rec-action-btn');
  if (!btn) return;
  if (!confirm('将拉取全量 A 股行情并计算推荐（约 30~60 秒），是否继续？')) return;
  btn.disabled = true;
  btn.textContent = '⏳ 计算中...';
  try {
    const res = await fetch('/api/recommendations/run?top=20', { method: 'POST' });
    const j = await res.json();
    if (j.code !== 0) throw new Error(j.msg || '失败');
    alert(`✅ 完成：扫描 ${j.data.universe} 只，推荐 ${j.data.recommended} 只`);
    _recData.today = null;
    _recView = 'today';
    await showRecommendPage(true);
  } catch (e) {
    alert('生成失败：' + (e.message || e));
  } finally {
    btn.disabled = false;
    btn.textContent = '▶ 立即生成';
  }
}

export async function initSectorBubbles() {
  const meta = document.getElementById('predictor-sector-meta') || document.getElementById('feature-panel-meta');
  const status = document.getElementById('sector-status');
  if (meta) meta.textContent = '加载板块元数据...';
  if (status) status.textContent = '加载中';
  try {
    if (!FeatureState.sector.meta) {
      FeatureState.sector.meta = await apiGet('/api/sectors/meta?category=all');
      _populateSectorCategorySelect();
    }
    await refreshSectorBubbles();
  } catch (e) {
    if (meta) meta.textContent = '板块气泡加载失败';
    if (status) status.textContent = e.message || '请求失败';
    const el = document.getElementById('sector-bubble-chart');
    if (el) el.innerHTML = `<div class="card-empty">板块气泡加载失败：${e.message || '请求失败'}</div>`;
  }
}

export async function refreshSectorBubbles(force = false) {
  const categoryEl = document.getElementById('sector-category');
  const sortEl = document.getElementById('sector-sort');
  const limitEl = document.getElementById('sector-limit');
  const category = categoryEl?.value || FeatureState.sector.category || 'concept';
  const sort = sortEl?.value || FeatureState.sector.sort || 'heat';
  const limit = Math.max(20, Math.min(300, Number(limitEl?.value || FeatureState.sector.limit || 80)));
  FeatureState.sector.category = category;
  FeatureState.sector.sort = sort;
  FeatureState.sector.limit = limit;

  const meta = document.getElementById('predictor-sector-meta') || document.getElementById('feature-panel-meta');
  const status = document.getElementById('sector-status');
  if (meta) meta.textContent = '聚合行情与热度计算中...';
  if (status) status.textContent = '刷新中';
  try {
    if (force) FeatureState.sector.items = [];
    // 前端参数级缓存：同参数 3 小时内直接用本地缓存，force=true 时跳过
    const cacheKey = `${category}|${sort}|${limit}`;
    const ttl = FeatureState.sector.aggregateCacheTtl;
    let data = null;
    let fromCache = false;
    if (!force) {
      const entry = FeatureState.sector.aggregateCache[cacheKey];
      if (entry && (Date.now() - entry.ts) < ttl) {
        data = entry.data;
        fromCache = true;
      }
    }
    if (!data) {
      data = await apiGet(`/api/sectors/aggregate?category=${encodeURIComponent(category)}&sort=${encodeURIComponent(sort)}&limit=${limit}`);
      FeatureState.sector.aggregateCache[cacheKey] = { data, ts: Date.now() };
    }
    FeatureState.sector.items = data.items || [];
    FeatureState.cache.sector_bubbles = data;
    const featCntEl = document.getElementById('feat-count-sector_bubbles');
    if (featCntEl) featCntEl.textContent =
      FeatureState.sector.items.length ? `(${FeatureState.sector.items.length})` : '';
    if (meta) meta.textContent = `${_categoryLabel(category)} · Top ${FeatureState.sector.items.length} · ${now()}${fromCache ? ' · 缓存' : ''}`;
    if (status) status.textContent = `按${_sortLabel(sort)}显示${fromCache ? '（缓存）' : ''}`;
    renderSectorFlowSummary(FeatureState.sector.items);
    renderSectorBubbleChart();
    const selected = FeatureState.sector.items[0];
    if (selected) await loadSectorConstituents(selected);
  } catch (e) {
    if (meta) meta.textContent = '板块气泡加载失败';
    if (status) status.textContent = e.message || '请求失败';
    showToast(`板块气泡加载失败：${e.message || '请求失败'}`, 'error');
  }
}

export function renderSectorBubbleChart() {
  const el = document.getElementById('sector-bubble-chart');
  if (!el) return;
  const items = FeatureState.sector.items || [];
  if (!items.length) {
    el.innerHTML = '<div class="card-empty">暂无板块聚合数据</div>';
    return;
  }
  if (!FeatureState.sector.bubbleChart) {
    FeatureState.sector.bubbleChart = echarts.init(el, 'dark');
    window.addEventListener('resize', () => FeatureState.sector.bubbleChart?.resize());
  }
  const maxTurnover = Math.max(...items.map(it => it.turnover || 0), 1);
  const option = {
    backgroundColor: 'transparent',
    grid: { left: 50, right: 28, top: 34, bottom: 44 },
    tooltip: {
      formatter: p => {
        const d = p?.data?.raw;
        if (!d) return p?.name || '';
        return `<b>${d.name}</b><br/>分类：${d.category_label}<br/>综合热度：${fmt(d.heat, 1)}<br/>成交额：${fmtVol(d.turnover)}<br/>资金净流入：${moneyFlowStr(d.net_inflow)}<br/>涨跌幅：${pctStr(d.change_pct)}<br/>上涨/下跌：${d.up_count || 0}/${d.down_count || 0}<br/>点击查看成分股`;
      },
    },
    xAxis: {
      type: 'value',
      name: '阶段涨跌幅',
      axisLabel: { formatter: v => `${v}%`, color: '#9aa4b2' },
      splitLine: { lineStyle: { color: 'rgba(255,255,255,.06)' } },
    },
    yAxis: {
      type: 'value',
      name: '综合热度',
      min: 0,
      max: 100,
      axisLabel: { color: '#9aa4b2' },
      splitLine: { lineStyle: { color: 'rgba(255,255,255,.06)' } },
    },
    dataZoom: [
      { type: 'inside', xAxisIndex: 0 },
      { type: 'inside', yAxisIndex: 0 },
    ],
    series: [{
      type: 'scatter',
      // 按成交额降序渲染：大气泡先绘制，标签重叠时优先保留大气泡名称
      data: [...items].sort((a, b) => (b.turnover || 0) - (a.turnover || 0)).map(it => ({
        name: it.name,
        value: [it.stage_pct ?? it.change_pct ?? 0, it.heat || 0, it.turnover || 0],
        raw: it,
      })),
      symbolSize: val => 12 + Math.sqrt((val[2] || 0) / maxTurnover) * 42,
      itemStyle: {
        color: p => {
          const pct = p.data.raw.change_pct || 0;
          if (pct > 3) return '#f85149';
          if (pct > 0) return '#ff9f43';
          if (pct < -3) return '#2ea043';
          if (pct < 0) return '#3fb950';
          return '#58a6ff';
        },
        opacity: 0.78,
        borderColor: 'rgba(255,255,255,.28)',
        borderWidth: 1,
      },
      label: {
        show: true,
        formatter: p => p?.data?.raw?.name || '',
        color: '#dce3ee',
        fontSize: 10,
        textBorderColor: 'rgba(0,0,0,.55)',
        textBorderWidth: 2,
      },
      // 重叠标签自动隐藏，鼠标悬停仍可在 tooltip 看到全部信息
      labelLayout: { hideOverlap: true },
      emphasis: {
        focus: 'self',
        label: { fontSize: 12, fontWeight: 700 },
      },
    }],
  };
  FeatureState.sector.bubbleChart.setOption(option, true);
  FeatureState.sector.bubbleChart.off('click');
  FeatureState.sector.bubbleChart.on('click', params => {
    if (params?.data?.raw) loadSectorConstituents(params.data.raw);
  });
}

export async function loadSectorConstituents(sector) {
  FeatureState.sector.selected = sector;
  const title = document.getElementById('sector-detail-title');
  const tbody = document.getElementById('sector-constituents-tbody');
  if (title) title.textContent = `${sector.name} · 成分股加载中...`;
  if (tbody) tbody.innerHTML = '<tr><td colspan="7" style="text-align:center;color:var(--text3);padding:16px;">加载中...</td></tr>';
  try {
    const data = await apiGet(`/api/sectors/constituents?sector_id=${encodeURIComponent(sector.id)}&limit=120`);
    const items = data.items || [];
    if (title) title.textContent = `${sector.name} · ${items.length} 只成分股 · ${sector.category_label} · ${moneyFlowStr(sector.net_inflow)}`;
    renderSectorTreemap(sector, items);
    renderSectorConstituentTable(items);
  } catch (e) {
    if (title) title.textContent = `${sector.name} · 成分股加载失败`;
    if (tbody) tbody.innerHTML = `<tr><td colspan="7" style="text-align:center;color:var(--down);padding:16px;">${e.message || '请求失败'}</td></tr>`;
  }
}

function renderSectorTreemap(sector, items) {
  const el = document.getElementById('sector-treemap');
  if (!el) return;
  if (!items.length) {
    el.innerHTML = '<div class="card-empty">暂无成分股</div>';
    return;
  }
  if (!FeatureState.sector.treemapChart) {
    FeatureState.sector.treemapChart = echarts.init(el, 'dark');
    window.addEventListener('resize', () => FeatureState.sector.treemapChart?.resize());
  }
  FeatureState.sector.treemapChart.setOption({
    backgroundColor: 'transparent',
    tooltip: {
      formatter: p => {
        const d = p?.data?.raw;
        if (!d) return p?.name || '';
        return `<b>${d.name}</b><br/>${d.symbol}<br/>涨跌幅：${pctStr(d.change_pct || 0)}<br/>成交额：${fmtVol(d.turnover)}<br/>资金净流入：${moneyFlowStr(d.net_inflow)}<br/>市值：${fmtVol(d.mkt_cap)}`;
      },
    },
    series: [{
      type: 'treemap',
      roam: false,
      nodeClick: false,
      breadcrumb: { show: false },
      label: { color: '#f0f4fb', fontSize: 11 },
      upperLabel: { show: false },
      itemStyle: { borderColor: '#101722', borderWidth: 1, gapWidth: 1 },
      levels: [{ itemStyle: { borderColor: '#101722', borderWidth: 1, gapWidth: 1 } }],
      data: items.map(it => ({
        name: it.name,
        value: Math.max(it.mkt_cap || it.circ_mc || it.turnover || 1, 1),
        raw: it,
        itemStyle: { color: (it.change_pct || 0) >= 0 ? '#b33a3a' : '#1f8f52' },
      })),
    }],
  }, true);
  FeatureState.sector.treemapChart.off('click');
  FeatureState.sector.treemapChart.on('click', params => {
    const d = params?.data?.raw;
    if (d?.symbol) window.showDetailView(d.symbol, d.name);
  });
}

function renderSectorConstituentTable(items) {
  const tbody = document.getElementById('sector-constituents-tbody');
  if (!tbody) return;
  if (!items.length) {
    tbody.innerHTML = '<tr><td colspan="7" style="text-align:center;color:var(--text3);padding:16px;">暂无成分股</td></tr>';
    return;
  }
  tbody.innerHTML = items.slice(0, 80).map(it => {
    const cls = colorClass(it.change_pct || 0);
    return `<tr onclick="showDetailView('${it.symbol}','${it.name}')">
      <td><code>${it.symbol}</code></td>
      <td><b>${it.name}</b></td>
      <td class="num">${fmt(it.price)}</td>
      <td class="num ${cls}">${pctStr(it.change_pct || 0)}</td>
      <td class="num">${fmtVol(it.turnover)}</td>
      <td class="num ${moneyFlowClass(it.net_inflow)}">${moneyFlowStr(it.net_inflow)}</td>
      <td class="num">${fmtVol(it.mkt_cap || it.circ_mc)}</td>
    </tr>`;
  }).join('');
}

function renderSectorFlowSummary(items) {
  const el = document.getElementById('sector-flow-summary');
  if (!el) return;
  if (!items.length) {
    el.innerHTML = '<span class="flow-chip muted">暂无资金流数据</span>';
    return;
  }
  const totalNet = items.reduce((sum, it) => sum + Number(it.net_inflow || 0), 0);
  const grossIn = items.reduce((sum, it) => sum + Math.max(Number(it.net_inflow || 0), 0), 0);
  const grossOut = items.reduce((sum, it) => sum + Math.max(-Number(it.net_inflow || 0), 0), 0);
  const topIn = [...items].sort((a, b) => Number(b.net_inflow || 0) - Number(a.net_inflow || 0))[0];
  const topOut = [...items].sort((a, b) => Number(a.net_inflow || 0) - Number(b.net_inflow || 0))[0];
  el.innerHTML = `
    <span class="flow-chip ${moneyFlowClass(totalNet)}"><b>Top合计</b>${moneyFlowStr(totalNet)}</span>
    <span class="flow-chip up"><b>流入</b>${fmtVol(grossIn)}</span>
    <span class="flow-chip down"><b>流出</b>${fmtVol(grossOut)}</span>
    <span class="flow-chip ${moneyFlowClass(topIn?.net_inflow)}"><b>最强流入</b>${topIn?.name || '—'} ${moneyFlowStr(topIn?.net_inflow)}</span>
    <span class="flow-chip ${moneyFlowClass(topOut?.net_inflow)}"><b>最大流出</b>${topOut?.name || '—'} ${moneyFlowStr(topOut?.net_inflow)}</span>
  `;
}

function _populateSectorCategorySelect() {
  const sel = document.getElementById('sector-category');
  if (!sel || !FeatureState.sector.meta) return;
  const categories = FeatureState.sector.meta.categories || [];
  sel.innerHTML = categories
    .map(c => `<option value="${c.id}">${c.label}</option>`)
    .join('');
  sel.value = FeatureState.sector.category || 'all';
}

function _categoryLabel(id) {
  const found = (FeatureState.sector.meta?.categories || []).find(c => c.id === id);
  return found ? found.label : id;
}

function _sortLabel(id) {
  return ({ heat: '综合热度', turnover: '成交额', change_pct: '涨跌幅', net_inflow: '资金净流入' })[id] || id;
}

function moneyFlowStr(v) {
  if (v === null || v === undefined || Number.isNaN(Number(v))) return '—';
  const n = Number(v);
  if (!n) return '0';
  const sign = n > 0 ? '+' : '-';
  return `${sign}${fmtVol(Math.abs(n))}`;
}

function moneyFlowClass(v) {
  const n = Number(v || 0);
  if (n > 0) return 'up';
  if (n < 0) return 'down';
  return 'flat';
}
