'use strict';

/**
 * us_stock.js — 「美股」看板（2026-11-20 重构，风格与 A股 tab 对齐）
 *
 * 结构照搬 A股行情视图：
 *   指数卡片 → scope 胶囊行（星财富自选 / 全市场 / 涨幅榜 ‖ 热门板块 / 明日推荐 / 板块气泡）
 *   → 工具栏（搜索 / 计数 / 排序）→ 行情表（.quote-table.q-fixed）
 *   → 三个整页面板（热门板块 / 明日推荐 / 板块气泡，.lu-panel，同一时刻只显示一个）
 *
 * 数据源：
 *   /api/us/overview            指数 + 涨跌/成交额榜 + 数据状态
 *   /api/us/quotes              scope=all 全市场分页（本机 watchlist tab 2026-11-21 已删）
 *   /api/us/fxwatch             星财富自选（fx 配置里的 us* 码，星财智→新浪两级兜底）
 *   /api/fx/watchlist/add|remove 星财富自选增删（写本地 fx_openapi.json，券商无自选接口）
 *   /api/us/sectors             热门板块（东财 GICS 一级行业聚合，快照数据）
 *   /api/us/sectors/constituents 板块成分股（快照）
 *   /api/us/recommend           明日推荐（透明多因子打分）
 *   /api/us/predict/*           动量预测（ML）—— 前端卡片已删（2026-11-20），接口保留
 *
 * 铁律：没有数据就写「暂无数据 / —」，不编价格。
 */

import { apiGet, apiPost } from './api.js';
import { fmt, fmtVol, colorClass, pctStr, showToast, now } from './utils.js';
// 表头菜单（筛选 / ? 说明 / 升序 / 降序）—— 与 A股 共用同一份实现，见 modules/th_menu.js
import { openThMenu, closeThMenu } from './th_menu.js';

const PAGE_SIZE = 50;
const QUOTE_SCOPES = new Set(['fxwatch', 'all', 'gainers']);
const PAGE_SCOPES = new Set(['hot_sector', 'recommend', 'bubbles']);
const SORTS = [
  ['amount', '成交额'], ['chg_desc', '涨幅榜'], ['chg_asc', '跌幅榜'],
  ['mcap', '市值'], ['volume', '成交量'], ['price', '价格'],
];
const SIG_META = { buy: ['▲ 买入', 'up'], sell: ['▼ 卖出', 'down'], hold: ['— 观望', 'flat'] };

let _timer = null;        // 30s 轮询
let _shelled = false;

let _scope = 'all';     // 默认全市场（对齐 A股 默认「全量 A 股」，一进来就有满屏数据）
let _sort = 'amount';
let _page = 1;
let _pages = 1;
let _searchQ = '';
let _rows = [];           // 当前行情行
let _total = 0;
// 行情来源标注（2026-11-21）：后端非盘中返回收盘快照/库内收盘会话 →
// 计数行要写清「哪天的收盘数据」，不能装作实时。
let _src = '';            // snapshot | db_session | live | ''
let _srcSession = '';     // 该批数据的交易日（YYYY-MM-DD）
let _srcLag = false;      // 落后于最近已收盘交易日
let _srcPartial = false;  // 快照没抓全
let _qSort = { key: '', dir: 0 };      // 行情表页内排序（空 = 后端顺序）
let _watchSet = new Set();
let _fx = null;           // 星财富自选响应
let _fxRows = [];
let _hsAt = '';

// 热门板块
let _hs = { rows: [], meta: null, sortKey: 'pct', sortDir: -1, drill: null, at: '', ts: 0 };
// 明日推荐
let _rec = { data: null, rows: [], sortKey: 'score', sortDir: -1, at: '' };
// 板块气泡
let _bub = { rows: [], meta: null, sort: 'pct', limit: 60, sel: null, chart: null, tm: null };

function esc(s) {
  return String(s == null ? '' : s).replace(/[&<>"']/g, c =>
    ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]));
}
const _hit = (txt) => {
  const q = String(_searchQ || '').trim().toLowerCase();
  return !q || String(txt || '').toLowerCase().includes(q);
};

/** 初始化美股视图（首次渲染骨架，之后仅刷新数据），30s 轮询。 */
export async function initUsView() {
  if (!_shelled) { _shelled = true; renderShell(); }
  // 顶部指数栏是公共的，A股 那套会先画上证/深证。这里立刻贴上美股占位，
  // 免得进 tab 先看到 1~3 秒 A股 指数再跳成道指/纳指（overview 接口偶尔慢）。
  const bar = document.getElementById('index-bar');
  if (bar && bar.dataset.owner !== 'us') {
    bar.dataset.owner = 'us';
    bar.innerHTML = '<div class="idx-item" data-loading-text style="color:var(--text3)">美股指数加载中…</div>';
  }
  _applyScopeUI();
  await refreshUs();
  if (_timer) clearInterval(_timer);
  _timer = setInterval(refreshUs, 30000);
}

/** 停止美股轮询（切走视图时调用）。 */
export function stopUsPolling() {
  if (_timer) { clearInterval(_timer); _timer = null; }
}

/** 全量刷新：概览 / 任务状态 / 当前 scope 并行跑（各块失败互不影响）。
 *  行情表别等前面两个（任务状态偶尔要好几秒），否则一进 tab 就是一张空表。 */
export async function refreshUs() {
  const el = document.getElementById('view-us');
  if (!el || el.style.display === 'none') return;
  const jobs = [_refreshOverview(), _refreshJobs()];
  if (_scope === 'hot_sector') {
    // 热门板块 60s 自己刷一次；气泡/推荐是快照派生的静态结果，不跟着 30s 轮询重画
    if (!_hs.ts || Date.now() - _hs.ts > 60000) jobs.push(loadHotSectors());
  } else if (!PAGE_SCOPES.has(_scope)) {
    jobs.push(loadQuotes());
  }
  await Promise.all(jobs);
  const ts = document.getElementById('us-ts');
  if (ts) ts.textContent = '更新于 ' + now();
}

// ── 骨架 ────────────────────────────────────────────────────────────────────
function renderShell() {
  const el = document.getElementById('view-us');
  if (!el) return;
  el.innerHTML = `
    <div class="us-body">
      <div id="us-progress" class="panel" style="display:none;padding:10px 14px;">
        <div style="display:flex;gap:10px;align-items:center;font-size:12.5px;color:var(--text2);margin-bottom:6px;">
          <span id="us-progress-label">任务进行中…</span>
          <span id="us-progress-meta" class="hint-badge" style="margin-left:auto;"></span>
        </div>
        <div class="us-progress"><div id="us-progress-fill" class="us-progress-fill" style="width:0%"></div></div>
      </div>

      <!-- 工具栏 + scope 胶囊行并成一行（2026-11-22：搜索框移到行尾贴右）。
           同一轮里从工具栏撤掉三样：
             · #us-count 计数文字（「涨幅榜 · 全市场按涨跌幅降序 · 共 12,897 只 …」）——
               太长，把一条工具栏挤成三段
             · 「⟳ 刷新」——页面本来就 30s 自动轮询，状态栏也有全局刷新
             · 「⇅ 同步快照」——低频动作不该占首屏最显眼的位置；同步入口挪到右上角
               数据胶囊上（数据落后 ⚠ 时点它，见 _refreshOverview） -->
      <div class="market-toolbar" id="us-toolbar">
        <!-- scope 胶囊行：与 A股 .market-scope-row 同一套 chip 规格（h28 / 999px / 白底） -->
        <div class="market-scope-row" id="us-scope-row">
          <div class="top-scope-tabs" style="display:flex;align-items:center;">
            <button class="scope-pill" data-scope="fxwatch" onclick="us.setScope('fxwatch')"
                    title="星财智 OpenAPI 自选里的美股部分（usAAPL 这种码），行情优先券商、缺失兜底新浪">星财富自选</button>
            <button class="scope-pill" data-scope="all" onclick="us.setScope('all')"
                    title="东财美股全市场（纳斯达克 / 纽交所 / 美交所），可按成交额·涨幅·市值等排序分页">全市场</button>
            <button class="scope-pill" data-scope="gainers" onclick="us.setScope('gainers')"
                    title="全市场按当日涨跌幅降序（涨幅榜整页表）">涨幅榜</button>
            <span class="pill-sep"></span>
            <div class="market-features" style="display:flex;align-items:center;gap:6px;">
              <button class="feat-btn" data-scope="hot_sector" onclick="us.setScope('hot_sector')"
                      title="按东财 GICS 一级行业聚合：市值加权涨跌幅 / 涨跌家数 / 成交额 / 领涨股，点行展开成分股">
                <span class="feat-icon"><svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.7" stroke-linecap="round" stroke-linejoin="round"><path d="M12 3c2.9 3.4 5.6 5.9 5.6 9.2a5.6 5.6 0 0 1-11.2 0C6.4 8.9 9.1 6.4 12 3z"/><path d="M12 12.2c1.2 1.5 2.1 2.6 2.1 3.8a2.1 2.1 0 0 1-4.2 0c0-1.2.9-2.3 2.1-3.8z"/></svg></span>热门板块
                <span class="feat-count" id="us-count-hot_sector"></span>
              </button>
              <button class="feat-btn" data-scope="recommend" onclick="us.setScope('recommend')"
                      title="透明多因子打分（20/60 日动量 + RSI 位置 + 低波动 + 流动性 + 当日涨幅），每个分都能追溯到因子值">
                <span class="feat-icon"><svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.7" stroke-linecap="round" stroke-linejoin="round"><circle cx="12" cy="12" r="8.2"/><circle cx="12" cy="12" r="3.2"/></svg></span>明日推荐
                <span class="feat-count" id="us-count-recommend"></span>
              </button>
              <button class="feat-btn" data-scope="bubbles" onclick="us.setScope('bubbles')"
                      title="行业气泡：X = 涨跌幅，Y = 热度，大小 = 成交额，点气泡看成分股">
                <span class="feat-icon"><svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.7" stroke-linecap="round" stroke-linejoin="round"><circle cx="7.4" cy="15.2" r="4.4"/><circle cx="17.2" cy="8.6" r="3.4"/></svg></span>板块气泡
              </button>
            </div>
          </div>
          <!-- 排序（2026-11-22 晚）：原来这里是「排序 · 成交额 ▾」一颗胶囊 + 浮层菜单，
               按需求去掉 —— 排序改到表头（和 A股 同一套 th_menu：漏斗 / ? / ▲ / ▼）。
               服务端默认仍按成交额排，表头点了就是页内本地排序。 -->
        </div>
        <!-- 右侧组（2026-11-22 用户要求）：搜索框右移到行尾、贴右上角；
             右上角只留「覆盖数量 · 更新时间」一枚胶囊，「日K」字样去掉，
             完整口径（最近完整交易日 / 落后提示 / 点胶囊同步快照）放进 tooltip。
             2026-11-22 晚：这一枚再拆成两枚独立胶囊，且整体挪到搜索框**前面**
             （和 A股 #market-count / #market-updated 同序同款 .q-chip）。 -->
        <div class="us-toolbar-right">
          <!-- 计数徽标：只在「整页面板」scope 显示（热门板块 / 明日推荐 / 板块气泡）。
               全市场 / 涨幅榜 / 星财富自选 那一行长文字太占地方，2026-11-21 按用户要求撤掉；
               但面板 scope 的这行里挂着「刷新」「立即计算 / 重新计算」入口，删了就没法重算。
               显隐见 _applyScopeUI()。 -->
          <span id="us-count" class="hint-badge"></span>
          <span class="q-chip" id="us-dbstat">—</span>
          <span class="q-chip" id="us-ts"
                title="本机最后一次拿到行情快照的时刻。美股收盘后价格不再变动，这里仍会随轮询往前走。">更新于 —</span>
          <input id="us-search" type="text" placeholder="搜索代码 / 名称 / 行业…" autocomplete="off" />
          <button id="us-search-clear" style="display:none;" onclick="us.clearSearch()">✕</button>
        </div>
      </div>

      <!-- 行情表（自选 / 星财富自选 / 全市场 / 涨幅榜）-->
      <div id="us-quote-wrap" style="display:flex;flex-direction:column;">
        <div class="table-wrap full-table">
          <table class="quote-table q-fixed" id="us-table">
            <thead id="us-thead"></thead>
            <tbody id="us-tbody"></tbody>
          </table>
        </div>
      </div>

      <!-- 热门板块整页（行内展开成分股）-->
      <div id="us-hs-panel" class="lu-panel" style="display:none;">
        <div class="table-wrap full-table lu-table-wrap">
          <table class="quote-table q-fixed" id="us-hs-table">
            <thead id="us-hs-thead"></thead>
            <tbody id="us-hs-tbody"></tbody>
          </table>
        </div>
      </div>

      <!-- 明日推荐整页 -->
      <div id="us-rec-panel" class="lu-panel" style="display:none;">
        <div class="table-wrap full-table lu-table-wrap">
          <table class="quote-table q-fixed" id="us-rec-table">
            <thead id="us-rec-thead"></thead>
            <tbody id="us-rec-tbody"></tbody>
          </table>
        </div>
      </div>

      <!-- 板块气泡整页 -->
      <div id="us-bubble-panel" class="lu-panel" style="display:none;overflow:auto;">
        <div class="sector-controls" style="padding:8px 2px;">
          <label>排序
            <select id="us-bub-sort" onchange="us.setBubbleSort(this.value)">
              <option value="pct">涨跌幅</option>
              <option value="heat">综合热度</option>
              <option value="turnover">成交额</option>
            </select>
          </label>
          <label>Top N
            <input id="us-bub-limit" type="number" min="10" max="80" step="10" value="60"
                   onchange="us.setBubbleLimit(this.value)" />
          </label>
          <button class="btn-sm" onclick="us.refreshBubbles()">刷新</button>
          <span class="hint-badge" id="us-bub-status">—</span>
        </div>
        <div id="us-bubble-chart" class="sector-bubble-chart"></div>
        <div class="sector-drill-layout">
          <div id="us-bubble-treemap" class="sector-treemap"></div>
          <div class="sector-detail">
            <div class="sector-detail-title" id="us-bubble-detail-title">点击气泡查看成分股</div>
            <div class="table-wrap sector-table-wrap">
              <table class="quote-table small">
                <thead><tr>
                  <th>代码</th><th>名称</th>
                  <th class="num">最新价</th><th class="num">涨跌幅</th>
                  <th class="num">成交额</th><th class="num">总市值</th><th class="num">市盈率</th>
                </tr></thead>
                <tbody id="us-bubble-const-tbody"></tbody>
              </table>
            </div>
          </div>
        </div>
      </div>
    </div>
  `;
  _bindEvents();
  _bindUsScrollLoad();    // 表尾自动续页的滚动监听（data-us-load 保证只绑一次）
}

function _bindEvents() {
  const inp = document.getElementById('us-search');
  if (inp) {
    inp.addEventListener('input', () => {
      _searchQ = inp.value;
      const clr = document.getElementById('us-search-clear');
      if (clr) clr.style.display = _searchQ ? '' : 'none';
      _renderScope();
    });
    inp.addEventListener('keydown', e => { if (e.key === 'Escape') clearSearch(); });
  }

  // 行情表：行点击进详情；自选增删按钮各管各的
  const tb = document.getElementById('us-tbody');
  if (tb) tb.addEventListener('click', e => {
    const del = e.target.closest('.us-wl-del');
    if (del) { removeWatch(del.dataset.watch); return; }
    const add = e.target.closest('.us-wl-add');
    if (add) { addWatch(add.dataset.watch, add.dataset.wname); return; }
    const tr = e.target.closest('[data-symbol]');
    if (tr) window.showDetailView(tr.dataset.symbol, tr.dataset.name || tr.dataset.symbol);
  });

  // 热门板块：板块行展开/收起，成分股行进详情
  const hs = document.getElementById('us-hs-panel');
  if (hs) hs.addEventListener('click', e => {
    if (e.target.closest('a.stock-link, .hs-exp-close, .hs-refresh, .q-clear-filter')) return;
    const inner = e.target.closest('.hs-exp-table tbody tr');
    if (inner && inner.dataset.symbol) {
      window.showDetailView(inner.dataset.symbol, inner.dataset.name || inner.dataset.symbol);
      return;
    }
    const tr = e.target.closest('#us-hs-tbody tr.hs-row');
    if (!tr) return;
    const ind = tr.dataset.industry;
    if (!ind) return;
    if (_hs.drill && _hs.drill.name === ind) { _hs.drill = null; _renderHotSectors(); }
    else openHsDrill(ind);
  });

  const rec = document.getElementById('us-rec-tbody');
  if (rec) rec.addEventListener('click', e => {
    const tr = e.target.closest('[data-symbol]');
    if (tr) window.showDetailView(tr.dataset.symbol, tr.dataset.name || tr.dataset.symbol);
  });

}

// ── scope 切换 ──────────────────────────────────────────────────────────────
function _applyScopeUI() {
  document.querySelectorAll('#us-scope-row [data-scope]').forEach(b =>
    b.classList.toggle('active', b.dataset.scope === _scope));
  const page = PAGE_SCOPES.has(_scope);
  const qw = document.getElementById('us-quote-wrap');
  if (qw) qw.style.display = page ? 'none' : 'flex';
  const hs = document.getElementById('us-hs-panel');
  if (hs) hs.style.display = _scope === 'hot_sector' ? '' : 'none';
  const rec = document.getElementById('us-rec-panel');
  if (rec) rec.style.display = _scope === 'recommend' ? '' : 'none';
  const bub = document.getElementById('us-bubble-panel');
  if (bub) bub.style.display = _scope === 'bubbles' ? '' : 'none';
  /* 计数徽标只在整页面板 scope 显示（2026-11-21）：
     行情表那三个 scope 的计数文字（「涨幅榜 · 全市场按涨跌幅降序 · 共 12,897 只 …」）
     太长、占地方，按用户要求撤掉；
     但面板 scope 的这行里挂着「刷新」「立即计算 / 重新计算」入口，必须留着。
     切面板时先清空，免得闪一下上一个 scope 的旧文字。 */
  const cnt = document.getElementById('us-count');
  if (cnt) {
    cnt.style.display = page ? '' : 'none';
    if (page) cnt.textContent = '';
  }
}

async function loadScope(force = false) {
  if (_scope === 'hot_sector') return loadHotSectors(force);
  if (_scope === 'recommend') return loadRecommend(force);
  if (_scope === 'bubbles') return loadBubbles(force);
  return loadQuotes();
}

/** 搜索只重画当前 scope（不重新请求）。 */
function _renderScope() {
  if (_scope === 'hot_sector') _renderHotSectors();
  else if (_scope === 'recommend') _renderRecommend();
  else if (_scope === 'bubbles') _renderBubbleAll();
  else _renderQuote();
}

async function setScope(scope) {
  if (!QUOTE_SCOPES.has(scope) && !PAGE_SCOPES.has(scope)) return;
  if (_scope === scope) {
    // 再点一次当前 tab：整页面板当刷新（和 A股 switchAStockScope 的约定一致）
    if (scope === 'hot_sector') return loadHotSectors(true);
    if (scope === 'recommend') return loadRecommend(true);
    if (scope === 'bubbles') return loadBubbles(true);
    return loadQuotes();
  }
  _scope = scope;
  _searchQ = '';
  closeThMenu();          // 切 scope 时把表头菜单收掉，别留个浮层挂在新页面上
  _qFilters = new Map();  // 筛选是页内的，换 scope 就没有意义了
  _qSort = { key: '', dir: 0 };
  const inp = document.getElementById('us-search');
  if (inp) inp.value = '';
  const clr = document.getElementById('us-search-clear');
  if (clr) clr.style.display = 'none';
  _page = 1;
  _autoFills = 0;
  _applyScopeUI();
  await loadScope();
}

function clearSearch() {
  _searchQ = '';
  const inp = document.getElementById('us-search');
  if (inp) inp.value = '';
  const clr = document.getElementById('us-search-clear');
  if (clr) clr.style.display = 'none';
  _renderScope();
}

async function setSort(val) {
  _sort = val;
  _page = 1;
  _autoFills = 0;
  await loadQuotes();
}

async function page(delta) {
  const next = Math.min(Math.max(1, _page + delta), _pages);
  if (next === _page) return;
  _page = next;
  await loadQuotes();
}

/* ── 全市场「滚到底自动续」──────────────────────────────────────────────
   老大 2026-11-20：右下角那个浮动分页去掉。A股 早就是这个玩法 ——
   一行 32px、一屏十几行，翻页要点两次，不如滚到表尾自动补一页。
   DOM 上限 1500 行（再多请用搜索 / 排序缩小范围，和 A股 A_MAX_ROWS 对齐）。 */
const US_MAX_ROWS = 1500;
const US_MAX_AUTOFILL = 3;      // 自动补页次数上限（切 scope / 排序时重置）
let _loadingMore = false;
let _autoFills = 0;

/* 视图是不是真的露在屏幕上。隐藏时 scrollHeight/clientHeight 全是 0，
   「表格没填满」会永远成立 → 会把 1500 行一路拉完（实测日志里 page 12~21 连发就是这么来的）。 */
function _usVisible() {
  const v = document.getElementById('view-us');
  if (!v || v.style.display === 'none') return false;
  return v.offsetParent !== null;
}

function _moreAvailable() {
  if (!_usVisible()) return false;
  if (_searchQ.trim()) return false;
  if (_scope !== 'all' && _scope !== 'gainers') return false;
  if (_qSort.key && _qSort.dir) return false;   // 表头本地排序时续页会把顺序搅乱
  if (_qFilters.size) return false;             // 页内筛选中，续页会把不满足条件的行又搜出来
  if (_rows.length >= US_MAX_ROWS) return false;
  return _rows.length > 0 && _rows.length < _total;
}

async function loadMore() {
  if (_loadingMore || !_moreAvailable()) return false;
  _loadingMore = true;
  try {
    const sort = _scope === 'gainers' ? 'chg_desc' : _sort;
    const d = await apiGet(`/api/us/quotes?scope=all&page=${_page + 1}&page_size=${PAGE_SIZE}&sort=${encodeURIComponent(sort)}`);
    const items = (d && d.items) || [];
    if (!items.length) { _total = _rows.length; return false; }
    _page += 1;
    _rows = _rows.concat(items);
    _total = (d && d.total) || _total;
    _pages = Math.max(1, Math.ceil(_total / PAGE_SIZE));
    _renderQuote();
    return true;
  } catch (_) {
    return false;
  } finally {
    _loadingMore = false;
  }
}

let _fillTimer = null;
/* 一屏没填满就自己再拉一页：表格有滚动条之前滚动事件永远不会触发，会卡在 50 行 */
function _autoFillUs() {
  clearTimeout(_fillTimer);
  _fillTimer = setTimeout(() => {
    const wrap = document.querySelector('#us-quote-wrap .table-wrap');
    if (!wrap || !_moreAvailable() || _loadingMore) return;
    if (_autoFills >= US_MAX_AUTOFILL) return;     // 已经补过几次还填不满，就别再拉了
    const notScrollable = wrap.scrollHeight - wrap.clientHeight < 120;
    const atBottom = wrap.scrollTop + wrap.clientHeight >= wrap.scrollHeight - 120;
    if (notScrollable || atBottom) { _autoFills++; loadMore(); }
  }, 60);
}

function _bindUsScrollLoad() {
  const wrap = document.querySelector('#us-quote-wrap .table-wrap');
  if (!wrap || wrap.dataset.usLoad === '1') return;
  wrap.dataset.usLoad = '1';
  wrap.addEventListener('scroll', () => {
    if (_loadingMore || !_moreAvailable()) return;
    if (wrap.scrollTop + wrap.clientHeight >= wrap.scrollHeight - 200) loadMore();
  }, { passive: true });
}

// ── 概览：指数 ──────────────────────────────────────────────────────────────
async function _refreshOverview() {
  let d;
  try {
    d = await apiGet('/api/us/overview');
  } catch (e) {
    const bar = document.getElementById('index-bar');
    if (bar) { bar.dataset.owner = 'us'; bar.innerHTML = `<div class="idx-item" style="color:var(--text3)">美股总览加载失败：${esc(e.message)}</div>`; }
    return;
  }
  _renderIndices(d.indices || []);
  const st = d.stats || {};
  const el = document.getElementById('us-dbstat');
  if (el) {
    const sym = (d.sync_job && d.sync_job.running)
      ? ` · 同步中 ${d.sync_job.done || 0}/${d.sync_job.total || 0}` : '';
    /* 展示「最近一个覆盖够全的交易日」（session_date），不是 MAX(date)：
       MAX(date) 可能只是个 100 行的残片，那样覆盖数会自相矛盾（2026-11-21 修）。
       2026-11-22：右上角胶囊只留「数量 · 更新时间」，「日K」字样去掉，
       完整口径与同步说明放进胶囊的 tooltip。 */
    const day = st.session_date || st.last_date;
    const cov = st.session_date ? (st.session_syms || 0) : (st.syms_last_date || 0);
    el.textContent = `${cov}/${st.symbols || 0}` + (st.fresh ? ' ✓' : ' ⚠') + sym;
    const tip = `日K 覆盖 ${String(day || '—').slice(5)} · ${cov}/${st.symbols || 0}`
      + `\n库内首日 ${st.first_date || '—'} · 最近已收盘交易日 ${st.latest_session || '—'}`
      + `\n最近完整交易日 ${st.session_date || '—'}（${st.session_syms || 0} 只）`
      + `\n最新写入日 ${st.last_date || '—'}（${st.syms_last_date || 0} 只）`
      + (st.fresh ? '\n数据已跟上最近收盘交易日' : '\n数据落后于最近收盘交易日，点这枚胶囊同步全市场快照');
    /* 「⇅ 同步快照」按钮 2026-11-21 从工具栏撤掉了（用户嫌右上角挤）。
       同步入口挂在这枚数据胶囊上 —— 它本来就是数据新鲜度指示器。
       2026-11-22 晚：胶囊已从「一枚合成」拆成「覆盖数量 / 更新时间」两枚，
       同步入口跟覆盖数量那枚（#us-dbstat）走。 */
    if (el) {
      el.title = tip;
      el.style.cursor = st.fresh ? '' : 'pointer';
      el.onclick = st.fresh ? null : () => syncNow();
    }
  }
}

/** 三大指数写进页面顶部那条公共指数栏（与 A股 .idx-item 同一套 DOM/CSS，不再单独占一层大卡）。 */
function _renderIndices(list) {
  const bar = document.getElementById('index-bar');
  if (!bar) return;
  bar.dataset.owner = 'us';
  if (!list.length) {
    bar.innerHTML = '<div class="idx-item" style="color:var(--text3)">美股指数暂不可用</div>';
    return;
  }
  bar.innerHTML = list.map(it => {
    const cls = colorClass(it.change_pct);
    return `<div class="idx-item" title="${esc(it.name || it.symbol)} 涨跌 ${it.change_amt >= 0 ? '+' : ''}${fmt(it.change_amt)}">`
      + `<span class="idx-name">${esc(it.name || it.symbol)}</span>`
      + `<span class="idx-price ${cls}">${fmt(it.price)}</span>`
      + `<span class="idx-chg ${cls}">${pctStr(it.change_pct)}</span>`
      + '</div>';
  }).join('');
}

// ── 行情表（四个 scope 共用一套列） ─────────────────────────────────────────
/* ── 行情表列定义 ────────────────────────────────────────────────────────────
 * 2026-11-22 晚按需求对齐 A股：
 *   ① 补齐 A股 那套能对上的字段 —— 今开 / 最高 / 最低 / 振幅（数据来自库内 us_daily
 *      最新一根 bar，后端 _enrich_page 补；快照本身不存这三项）；
 *   ② 每列带 tip（表头「?」里的字段说明），点击表头弹 th_menu 的四选项
 *      （漏斗筛选 / 问号说明 / ▲升序 / ▼降序），和 A股 共用 modules/th_menu.js；
 *   ③ txt 是筛选/取值分布用的文本口径，get 是排序用的取值口径 —— 两者分开，
 *      否则数值列做勾选列表时会列出 12,897 个数字。
 * 换手率 / 量比 / 市净率 没加：东财美股 clist 不给 f8/f10/f23，库里也没有，加了只能挂「—」。
 * ─────────────────────────────────────────────────────────────────────────── */
const QCOLS = [
  { id: 'symbol', label: '代码', w: 80,
    get: r => String(r.symbol || ''), txt: r => String(r.symbol || ''),
    tip: '美股交易代码。同一只票在不同交易所可能重名，代码本身在美股是唯一的。',
    html: r => `<code>${esc(r.symbol)}</code>` },
  { id: 'name', label: '名称', w: 140,
    get: r => String(r.name || ''), txt: r => String(r.name || ''),
    tip: '证券简称。带「ETF / ETN / 基金 / 信托」字样的不是个股，没有 GICS 行业分类。',
    html: r => `<span title="${esc(r.name)}">${esc(r.name)}</span>` },
  { id: 'industry', label: '行业', w: 96,
    get: r => _indText(r), txt: r => _indText(r),
    tip: '东财 GICS 一级行业（信息技术 / 医疗保健 / 金融…）。ETF、ETN、基金、信托这类品种东财不返回行业，这里改显品种类型；其余没有就是真的没有。',
    html: r => _indCell(r) },
  { id: 'price', label: '最新价', num: true, w: 78,
    get: r => (r.price == null ? null : +r.price),
    tip: '最新一笔成交价（美元）。收盘后展示的是该交易日收盘价。',
    html: r => `<span class="${colorClass(r.change_pct)}">${fmt(r.price)}</span>` },
  { id: 'pct', label: '涨跌幅', num: true, w: 76,
    get: r => (r.change_pct == null ? null : +r.change_pct),
    tip: '（最新价 − 昨收）÷ 昨收 × 100%。红涨绿跌。',
    html: r => `<span class="${colorClass(r.change_pct)}">${pctStr(r.change_pct)}</span>` },
  { id: 'chg', label: '涨跌额', num: true, w: 70,
    get: r => (r.change_amt == null ? null : +r.change_amt),
    tip: '最新价 − 昨收（美元）。',
    html: r => `<span class="${colorClass(r.change_amt)}">${r.change_amt == null ? '—' : (r.change_amt > 0 ? '+' : '') + fmt(r.change_amt)}</span>` },
  { id: 'open', label: '今开', num: true, w: 72,
    get: r => (r.open == null ? null : +r.open),
    tip: '当日开盘价（美元）。来自库内该交易日日K 的开盘，不是快照字段。',
    html: r => (r.open == null ? '<span class="q-dim">—</span>' : fmt(r.open)) },
  { id: 'high', label: '最高', num: true, w: 72,
    get: r => (r.high == null ? null : +r.high),
    tip: '当日最高价（美元）。',
    html: r => (r.high == null ? '<span class="q-dim">—</span>' : fmt(r.high)) },
  { id: 'low', label: '最低', num: true, w: 72,
    get: r => (r.low == null ? null : +r.low),
    tip: '当日最低价（美元）。',
    html: r => (r.low == null ? '<span class="q-dim">—</span>' : fmt(r.low)) },
  { id: 'vol', label: '成交量', num: true, w: 80,
    get: r => Number(r.volume || 0),
    tip: '当日累计成交股数（外盘+内盘）。',
    html: r => (r.volume ? fmtVol(r.volume) : '—') },
  { id: 'amount', label: '成交额', num: true, w: 84,
    get: r => Number(r.amount || 0),
    tip: '当日累计成交金额（美元）。',
    html: r => (r.amount ? fmtVol(r.amount) : '—') },
  { id: 'amplitude', label: '振幅', num: true, w: 68,
    get: r => (r.amplitude == null ? null : +r.amplitude),
    tip: '（当日最高 − 当日最低）÷ 昨收 × 100%，反映盘中波动幅度。库内没有昨收时留空。',
    html: r => (r.amplitude == null ? '<span class="q-dim">—</span>' : `${fmt(r.amplitude)}%`) },
  { id: 'mcap', label: '总市值', num: true, w: 88,
    get: r => Number(r.mcap || 0),
    tip: '总股本 × 现价（美元）。总股本取自新浪美股名册，按当前显示价现算，所以跟价格列是同一天；拿不到股本的代码显示 —。',
    html: r => (r.mcap ? _fmtMcap(r.mcap) : '—') },
  { id: 'pe', label: '市盈率', num: true, w: 70,
    get: r => (r.pe == null ? null : +r.pe),
    tip: '市盈率 = 现价 ÷ 每股收益(EPS)，分母取新浪给的 EPS。ETF/基金没有 EPS、亏损股 EPS ≤ 0，一律显示 —。',
    html: r => (r.pe == null ? '<span class="q-dim">—</span>' : fmt(r.pe)) },
  { id: 'rsi', label: 'RSI(14)', num: true, w: 70,
    get: r => (r.rsi14 == null ? null : +r.rsi14),
    tip: '14 日相对强弱指标（0~100）：>70 超买、<30 超卖、50 附近中性。按库内日K 计算。',
    html: r => (r.rsi14 == null ? '<span class="q-dim">—</span>' : fmt(r.rsi14)) },
  { id: 'signal', label: '信号', w: 66,
    get: r => String(r.signal || ''), txt: r => String(r.signal || ''),
    tip: '综合 RSI / 均线 / 动量给出的参考信号，仅为程序化规则，不构成投资建议。',
    html: r => {
      const sig = SIG_META[r.signal];
      return sig
        ? `<span class="${sig[1]}" title="RSI14 ${r.rsi14 != null ? r.rsi14 : '—'}">${sig[0]}</span>`
        : '<span class="flat">—</span>';
    } },
  /* 「自选」列 2026-11-22 按用户要求撤掉：全市场表里一排 ＋/✓ 按钮太吵，
     加自选统一去「星财富自选」那页操作（那页自带移除按钮，由 _renderFxWatch 渲染）。 */
];

/* 市值走「万亿 / 亿 / 万」三档：fmtVol 只到「亿」，NVDA 3.03 万亿会显示成 30311.73亿，读不出来。 */
function _fmtMcap(v) {
  const n = Number(v || 0);
  if (!n || isNaN(n)) return '—';
  if (n >= 1e12) return (n / 1e12).toFixed(2) + '万亿';
  if (n >= 1e8) return (n / 1e8).toFixed(2) + '亿';
  if (n >= 1e4) return (n / 1e4).toFixed(2) + '万';
  return n.toLocaleString();
}

/* 基金类品种没有 GICS 行业（东财 f100 对它们返回空），但名字里就写着品种类型，
   直接显示类型而不是留个「—」——这是读名称，不是猜行业。 */
function _kindOf(r) {
  const n = String(r.name || '');
  if (!n) return '';
  if (/ETN/i.test(n)) return 'ETN';
  if (/ETF/i.test(n)) return 'ETF';
  if (/信托|Trust/i.test(n)) return '信托';
  if (/基金|Fund/i.test(n)) return '基金';
  return '';
}

function _indText(r) {
  return r.industry ? String(r.industry) : _kindOf(r);
}

function _indCell(r) {
  if (r.industry) return `<span class="us-ind">${esc(r.industry)}</span>`;
  const k = _kindOf(r);
  if (k) {
    return `<span class="us-ind us-ind-kind" title="基金类品种没有 GICS 行业分类（东财不返回），这里显示名称里的品种类型">${k}</span>`;
  }
  return '<span class="q-dim">—</span>';
}

/* 星财富自选的加/删只认本地配置（data/finacal/fx_openapi.json 的 watchlist）：
   星财智 OpenAPI 没有「自选列表」接口，券商账户里的自选拉不到。
   2026-11-22 起全市场行情表不再带「自选」操作列，增删只在 fxwatch 表里做
   （_renderFxWatch 自己渲染，带「移除」按钮，data-watch）。 */

async function loadQuotes() {
  const tb = document.getElementById('us-tbody');
  if (!tb) return;
  if (PAGE_SCOPES.has(_scope)) return;   // 面板 scope 不拉行情表
  const cnt = document.getElementById('us-count');
  /* 行情表只有 ui-kit 那条居中条；打标记让它转的时候把这行字藏掉（2026-11-20） */
  if (cnt) { cnt.dataset.loadingText = ''; cnt.textContent = '加载中…'; }
  try {
    if (_scope === 'fxwatch') {
      const d = await apiGet('/api/us/fxwatch');
      _fx = d;
      _fxRows = (d && d.items) || [];
      _renderFxWatch();
      return;
    }
    if (!_watchSet.size) await _refreshWatchSet();
    const sort = _scope === 'gainers' ? 'chg_desc' : _sort;
    const d = await apiGet(`/api/us/quotes?scope=all&page=${_page}&page_size=${PAGE_SIZE}&sort=${encodeURIComponent(sort)}`);
    _rows = (d && d.items) || [];
    _total = (d && d.total) || 0;
    _pages = Math.max(1, Math.ceil(_total / PAGE_SIZE));
    _takeSrc(d);
    _renderQuote();
  } catch (e) {
    /* 别把「加载失败」写进表格：ui-kit 那条进度条还在转的时候（还有别请求在飞），
       空态文案会跟它同框；真没数据才写中性提示，且交给 busy() 先让一步。 */
    if (window.UIProgress && UIProgress.busy && UIProgress.busy()) {
      if (tb) tb.innerHTML = '';
      if (cnt) cnt.textContent = '';
      return;
    }
    _src = ''; _srcSession = ''; _srcLag = false; _srcPartial = false;
    if (tb) {
      tb.innerHTML = `<tr><td colspan="${QCOLS.length}" class="lu-empty">`
        + '行情接口暂不可用（收盘数据也没取到），可点右上角数据胶囊同步快照后重试：'
        + `${esc(e.message)}</td></tr>`;
    }
    if (cnt) cnt.textContent = '行情暂不可用';
  }
}

/** 记下后端给的数据来源，供计数行标注（快照/库内收盘/实时）。 */
function _takeSrc(d) {
  _src = (d && d.source) || '';
  _srcSession = (d && d.session) || '';
  _srcLag = !!(d && d.session_lag);
  _srcPartial = !!(d && d.snap_partial);
}

/** 数据来源一句话（实时不写，免得每行都挂个标签）。 */
function _srcTxt() {
  if (_src !== 'snapshot' && _src !== 'db_session') return '';
  const day = _srcSession ? esc(_srcSession) : '最近收盘';
  const kind = _src === 'snapshot' ? '收盘快照' : '库内收盘';
  const lag = _srcLag ? '（落后 1 个交易日）' : '';
  const part = _srcPartial ? ' · 快照未抓全，可点「同步快照」补全' : '';
  const tip = _src === 'snapshot'
    ? '美股当前未开盘，直接展示已落盘的收盘快照，不再实时请求行情接口'
    : '美股当前未开盘，展示库内最近一个完整交易日的收盘数据；'
      + '总市值/市盈率由新浪总股本与 EPS 按该收盘价现算，ETF 与亏损股没有 PE';
  return ` · <span class="us-src-tag" title="${esc(tip)}">${kind} ${day}${lag}${part}</span>`;
}

async function _refreshWatchSet() {
  try {
    const d = await apiGet('/api/us/fxwatch');
    /* 只认「真·自选」（写进 fx_openapi.json 的）；持仓自动并进来的那几行不算，
       否则全市场表格里持仓票也会挂个「✓ 自选」，会误导。 */
    _watchSet = new Set(((d && d.items) || [])
      .filter(it => !it.from_holding)
      .map(it => String(it.symbol || '').toUpperCase()).filter(Boolean));
  } catch (_) { /* 自选读失败不影响行情展示 */ }
}

function _sortRows(rows, cols, sortState) {
  const col = cols.find(c => c.id === sortState.key);
  if (!col || !sortState.dir) return rows;
  const dir = sortState.dir;
  return rows.slice().sort((a, b) => {
    const va = col.get(a), vb = col.get(b);
    if (va == null && vb == null) return 0;
    if (va == null) return 1;
    if (vb == null) return -1;
    if (typeof va === 'number' && typeof vb === 'number') return (va - vb) * dir;
    return String(va).localeCompare(String(vb)) * dir;
  });
}

function _thead(cols, sortState, attr) {
  return '<tr>' + cols.map(c => {
    const on = sortState.key === c.id && !!sortState.dir;
    const ind = on ? (sortState.dir > 0 ? '▲' : '▼') : '';
    const filt = _qFilters.has(c.id);
    return `<th class="${c.num ? 'num' : ''}${on ? ' sorted' : ''}${filt ? ' has-filter' : ''}"`
      + ` data-${attr}="${c.id}"${c.w ? ` style="width:${c.w}px"` : ''}`
      + ` title="点开${esc(c.label)}菜单：筛选 / 说明 / 升序 / 降序">`
      + `${c.label}${c.tip ? `<span class="qth" data-tip="${esc(c.tip)}">?</span>` : ''}`
      + `<i class="sort-ind">${ind}</i></th>`;
  }).join('') + '</tr>';
}

/* 行情表的表头菜单（2026-11-22）：和 A股 共用 modules/th_menu.js 的四个选项 ——
   漏斗（筛选）/ ?（说明）/ ▲（升序）/ ▼（降序）。
   注意这里是**页内**排序筛选（当前已加载的那几百上千行），不是全市场 ——
   美股全量 12,897 只由服务端按成交额排序分页，前端拿不到全量，所以菜单标题写「页内」，
   免得看成「全市场按行业筛」。 */
let _qFilters = new Map();

function _bindQHeadMenu() {
  const th = document.getElementById('us-thead');
  if (!th) return;
  th.querySelectorAll('th[data-q-sort]').forEach(el => {
    el.addEventListener('click', () => _openQThMenu(el, el.dataset.qSort));
  });
}

function _openQThMenu(th, id) {
  const col = QCOLS.find(c => c.id === id);
  if (!col) return;
  const values = new Map();
  (_rows || []).forEach(r => {
    const t = col.txt ? String(col.txt(r) ?? '') : String(col.get(r) ?? '');
    if (!t || t === 'null' || t === 'undefined') return;
    values.set(t, (values.get(t) || 0) + 1);
  });
  openThMenu(th, {
    id, label: col.label, tip: col.tip,
    hint: '页内排序/筛选',
    numeric: !!col.num,
    values,
    curDir: _qSort.key === id ? _qSort.dir : 0,
    curFilter: _qFilters.get(id) || null,
    onSort: (dir) => { _qSort = { key: id, dir }; _renderQuote(); },
    onFilter: (f) => {
      if (f) _qFilters.set(id, f); else _qFilters.delete(id);
      _renderQuote();
    },
  });
}

/** 单行是否命中某列的筛选条件（口径与 A股 _filterMatch 一致）。 */
function _matchQFilter(r, col, f) {
  if (f.mode === 'txt') {
    const t = col.txt ? col.txt(r) : col.get(r);
    return String(t == null ? '' : t).toLowerCase().includes(String(f.v || '').toLowerCase());
  }
  if (f.mode === 'num') {
    const v0 = col.get(r);
    if (v0 == null) return false;
    const n = Number(v0);
    if (isNaN(n)) return false;
    if (f.op === '>=') return n >= f.v;
    if (f.op === '<=') return n <= f.v;
    if (f.op === '>') return n > f.v;
    if (f.op === '<') return n < f.v;
    return Math.abs(n - f.v) < 1e-9;
  }
  const t = col.txt ? col.txt(r) : col.get(r);
  return f.vals.has(String(t == null ? '' : t));
}

function _applyQFilters(rows) {
  if (!_qFilters.size) return rows;
  const list = [..._qFilters.entries()];
  return rows.filter(r => list.every(([id, f]) => {
    const col = QCOLS.find(c => c.id === id);
    return !col || _matchQFilter(r, col, f);
  }));
}

/** 计数行上的筛选摘要（「行业=信息技术，市盈率<=30」），一眼看出套了什么条件。 */
function _qFilterSummary() {
  if (!_qFilters.size) return '';
  const parts = [];
  _qFilters.forEach((f, id) => {
    const label = (QCOLS.find(c => c.id === id) || {}).label || id;
    if (f.mode === 'txt') parts.push(`${label}含「${f.v}」`);
    else if (f.mode === 'num') parts.push(`${label}${f.op}${f.v}`);
    else parts.push(`${label}=${[...f.vals].join('/')}`);
  });
  return parts.join('，');
}

function _bindSort(theadId, cols, state, rerender) {
  const th = document.getElementById(theadId);
  if (!th) return;
  th.querySelectorAll('th[data-hs-sort], th[data-rec-sort]').forEach(el => {
    el.addEventListener('click', () => {
      const id = el.dataset.qSort || el.dataset.hsSort || el.dataset.recSort;
      if (state.key === id) state.dir = state.dir > 0 ? -1 : 1;
      else { state.key = id; state.dir = 1; }     // dir>0 = 升序（表格通用语义）
      rerender();
    });
  });
}

function _renderQuote() {
  const thead = document.getElementById('us-thead');
  const tbody = document.getElementById('us-tbody');
  const cnt = document.getElementById('us-count');
  if (!thead || !tbody) return;
  // 面板 scope 下迟到的 loadQuotes 响应不许回写表格/计数（否则会盖掉板块/推荐/气泡的计数行）
  if (PAGE_SCOPES.has(_scope)) return;

  if (_scope === 'fxwatch') { _renderFxWatch(); return; }

  thead.innerHTML = _thead(QCOLS, _qSort, 'q-sort');
  _bindQHeadMenu();
  _bindUsScrollLoad();

  const filtered = _applyQFilters(
    _rows.filter(r => _hit(r.symbol) || _hit(r.name) || _hit(r.industry)));
  const rows = _sortRows(filtered, QCOLS, _qSort);
  const loadedTxt = (_rows.length && _total && _rows.length < _total)
    ? ` · 已加载 <b>${fmt(_rows.length, 0)}</b> 只（滚到底继续）` : '';
  const filtTxt = _qFilterSummary() ? ` · 筛选 ${esc(_qFilterSummary())} → ${rows.length} 行` : '';
  /* 排序口径写清楚：没点表头时是**服务端**按成交额排的全市场；
     点了表头就只是**页内**本地排序（前端只拿到已加载的那几百上千行）。 */
  const localSortTxt = (_qSort.key && _qSort.dir)
    ? ` · 页内按「${(QCOLS.find(c => c.id === _qSort.key) || {}).label || _qSort.key}」`
      + `${_qSort.dir > 0 ? '升' : '降'}序`
    : '';

  if (cnt) {
    if (_scope === 'gainers') {
      cnt.innerHTML = `涨幅榜 · 全市场按涨跌幅降序 · 共 <b>${fmt(_total, 0)}</b> 只`
        + _srcTxt() + loadedTxt + localSortTxt + filtTxt
        + (_searchQ ? ` · 搜索「${esc(_searchQ)}」→ ${rows.length} 行` : '');
    } else {
      cnt.innerHTML = `全市场 <b>${fmt(_total, 0)}</b> 只 · ${(SORTS.find(s => s[0] === _sort) || ['', '成交额'])[1]}降序`
        + _srcTxt() + loadedTxt + localSortTxt + filtTxt
        + (_searchQ ? ` · 搜索「${esc(_searchQ)}」→ ${rows.length} 行` : '');
    }
  }

  if (!rows.length) {
    tbody.innerHTML = `<tr><td colspan="${QCOLS.length}" class="lu-empty">`
      + (_searchQ ? `没有匹配「${esc(_searchQ)}」的标的`
        : '暂无数据：可先点右上角数据胶囊同步快照，拉取全市场行情')
      + '</td></tr>';
    return;
  }
  tbody.innerHTML = rows.map(r => {
    return `<tr data-symbol="${esc(r.symbol)}" data-name="${esc(r.name)}">`
      + QCOLS.map(c => `<td class="${c.num ? 'num' : ''}">${c.html(r)}</td>`).join('')
      + '</tr>';
  }).join('');
  _autoFillUs();     // 一屏没填满就自动再补一页，别让底部留白
}

// ── 星财富自选（美股部分） ──────────────────────────────────────────────────
function _renderFxWatch() {
  const thead = document.getElementById('us-thead');
  const tbody = document.getElementById('us-tbody');
  const cnt = document.getElementById('us-count');
  if (!thead || !tbody) return;
  if (PAGE_SCOPES.has(_scope)) return;
  const d = _fx || {};
  const rows = _fxRows.filter(r => _hit(r.symbol) || _hit(r.name) || _hit(r.code));
  const nHold = _fxRows.filter(r => r.from_holding).length;
  if (cnt) {
    const src = d.enabled ? '星财智' : '星财智未登录';
    /* 星财智 OpenAPI 没有「券商自选列表」接口，自选只能是本地配置 + 持仓自动并入，
       这一点必须写在计数行里，否则「怎么才 3 只」会被当成数据缺失。 */
    cnt.innerHTML = `星财富自选 · 美股 <b>${_fxRows.length - nHold}</b> 只`
      + (nHold ? ` + 持仓 <b>${nHold}</b> 只` : '')
      + ` · 行情源 ${src}`
      + (d.error ? ` · <span class="us-warn" title="${esc(d.error)}">部分缺失</span>` : '')
      + ` · <span class="q-dim" title="星财智 OpenAPI 不提供券商自选列表，这里的自选是本机配置（fx_openapi.json）加持仓自动并入">自选为本机配置</span>`
      + ` · 行尾 ✕ 移除（添加去「星财富 → 自选」加 usAAPL 这种码）`;
  }
  thead.innerHTML = '<tr><th style="width:96px">代码</th><th>名称</th><th>行业</th>'
    + '<th class="num">最新价</th><th class="num">涨跌幅</th>'
    + '<th class="num">成交额</th><th>币种</th><th>行情源</th><th style="width:44px">操作</th></tr>';
  if (!rows.length) {
    tbody.innerHTML = `<tr><td colspan="9" class="lu-empty">`
      + (d.count === 0
        ? '星财富自选里还没有美股。去「星财富 → 自选」加 usAAPL 这种码（行情表不再提供 ＋ 按钮）。'
        : `没有匹配「${esc(_searchQ)}」的标的`)
      + '</td></tr>';
    return;
  }
  tbody.innerHTML = rows.map(r => {
    const cls = colorClass(r.change_pct);
    return `<tr data-symbol="${esc(r.symbol)}" data-name="${esc(r.name)}">`
      + `<td><code>${esc(r.symbol)}</code></td>`
      + `<td>${esc(r.name)}${r.from_holding
        ? '<span class="hint-badge" style="margin-left:5px" '
          + 'title="来自星财富持仓，自动并入自选（清仓后自然消失）">持仓</span>' : ''}</td>`
      + `<td>${r.industry ? `<span class="us-ind">${esc(r.industry)}</span>` : '<span class="q-dim">—</span>'}</td>`
      + `<td class="num ${cls}">${fmt(r.price)}</td>`
      + `<td class="num ${cls}">${r.change_pct == null ? '—' : pctStr(r.change_pct)}</td>`
      + `<td class="num">${r.amount ? fmtVol(r.amount) : '—'}</td>`
      + `<td>${esc(r.currency || '—')}</td>`
      + `<td>${r.source === 'fx' ? '<span class="hint-badge">券商</span>'
        : (r.source === 'sina' ? '<span class="hint-badge">新浪</span>' : '<span class="q-dim">暂无</span>')}</td>`
      + (r.from_holding
        ? '<td><span class="q-dim" title="这行来自持仓，不在本地自选里，无需移除">—</span></td>'
        : `<td><button class="btn-sm us-wl-del" data-watch="${esc(r.symbol)}"
              title="从星财富自选移除（写本地 fx_openapi.json）" style="padding:1px 7px;">✕</button></td>`)
      + '</tr>';
  }).join('');
}

// ── 热门板块 ────────────────────────────────────────────────────────────────
const HSCOLS = [
  { id: 'rank', label: '排名', w: 52, num: true, get: r => Number(r._rank || 0),
    html: r => `<span class="q-dim">${r._rank}</span>` },
  { id: 'name', label: '板块', w: 150, get: r => String(r.name || ''),
    html: r => `<b>${esc(r.name)}</b>` },
  { id: 'pct', label: '涨跌幅', w: 82, num: true, get: r => (r.pct == null ? null : +r.pct),
    html: r => `<span class="${colorClass(r.pct)}">${r.pct == null ? '—' : pctStr(r.pct)}</span>` },
  { id: 'count', label: '成分数', w: 74, num: true, get: r => Number(r.count || 0),
    html: r => `<span class="q-dim">${r.count || 0}</span>` },
  { id: 'updown', label: '上涨/下跌', w: 92, num: true, get: r => Number(r.up || 0),
    html: r => `<span class="up">${r.up || 0}</span> / <span class="down">${r.down || 0}</span>` },
  { id: 'uprate', label: '上涨占比', w: 82, num: true,
    get: r => ((r.up + r.down) ? r.up / (r.up + r.down) * 100 : null),
    html: r => {
      const t = (r.up || 0) + (r.down || 0);
      if (!t) return '<span class="q-dim">—</span>';
      const v = r.up / t * 100;
      return `<span class="${v >= 70 ? 'up' : (v <= 30 ? 'down' : '')}">${v.toFixed(0)}%</span>`;
    } },
  { id: 'turnover', label: '成交额', w: 92, num: true, get: r => Number(r.turnover || 0),
    html: r => `<span class="q-dim">${fmtVol(r.turnover)}</span>` },
  { id: 'heat', label: '热度', w: 68, num: true, get: r => Number(r.heat || 0),
    html: r => `<span class="us-heat"><i style="width:${Math.max(2, Math.min(100, Number(r.heat) || 0))}%"></i></span>`
      + `<span class="q-dim" style="margin-left:4px">${r.heat == null ? '—' : r.heat}</span>` },
  { id: 'leader', label: '领涨股', w: 150, get: r => String(r.leader_name || ''),
    html: r => (r.leader_name
      ? `<a href="javascript:void(0)" class="stock-link" onclick="event.stopPropagation();showDetailView('${esc(r.leader_symbol)}','${esc(r.leader_name)}')">`
        + `${esc(r.leader_name)}<span class="q-dim" style="margin-left:4px;font-size:10.5px">${esc(r.leader_symbol)}</span></a>`
      : '<span class="q-dim">—</span>') },
  { id: 'leader_pct', label: '领涨涨幅', w: 84, num: true,
    get: r => (r.leader_pct == null ? null : +r.leader_pct),
    html: r => `<span class="${colorClass(r.leader_pct)}">${r.leader_pct == null ? '—' : pctStr(r.leader_pct)}</span>` },
];

// 展开区成分股小表
const STCOLS = [
  { id: 'rank', label: '排名', w: 52, get: r => Number(r._rank || 0),
    html: r => `<span class="q-dim">${r._rank}</span>` },
  { id: 'symbol', label: '代码', w: 80, get: r => String(r.symbol || ''),
    html: r => `<span class="q-code">${esc(r.symbol)}</span>` },
  { id: 'name', label: '名称', w: 160, get: r => String(r.name || ''),
    html: r => `${esc(r.name)}${(r._lead ? '<span class="st-lead-tag">领涨</span>' : '')}` },
  { id: 'price', label: '现价', w: 80, num: true, get: r => (r.price == null ? null : +r.price),
    html: r => `<span class="${colorClass(r.change_pct)}">${fmt(r.price)}</span>` },
  { id: 'pct', label: '涨跌幅', w: 84, num: true, get: r => (r.change_pct == null ? null : +r.change_pct),
    html: r => `<span class="${colorClass(r.change_pct)}">${r.change_pct == null ? '—' : pctStr(r.change_pct)}</span>` },
  { id: 'amount', label: '成交额', w: 90, num: true, get: r => Number(r.amount || 0),
    html: r => (r.amount ? fmtVol(r.amount) : '—') },
  { id: 'mcap', label: '总市值', w: 90, num: true, get: r => Number(r.mcap || 0),
    html: r => (r.mcap ? _fmtMcap(r.mcap) : '—') },
];

async function loadHotSectors(force = false) {
  const thead = document.getElementById('us-hs-thead');
  const tbody = document.getElementById('us-hs-tbody');
  if (!thead || !tbody) return;
  _hs.at = '';
  _panelBusy('us-hs-panel', true);
  const cnt = document.getElementById('us-count');
  if (!_hs.rows.length) {
    // 面板中线已有扫动条，不再写「加载中」（一屏一条，2026-11-20）
    thead.innerHTML = '';
    tbody.innerHTML = '';
  }
  try {
    const d = await apiGet('/api/us/sectors') || {};
    _hs.rows = (d.sectors || []).map((s, i) => ({ ...s, _rank: i + 1 }));
    _hs.meta = d.meta || null;
    if (force) _hs.drill = null;
    _hs.at = now();
    _hs.ts = Date.now();
    const badge = document.getElementById('us-count-hot_sector');
    if (badge) badge.textContent = _hs.rows.length ? `(${_hs.rows.length})` : '';
    _renderHotSectors();
  } catch (e) {
    if (cnt) cnt.textContent = '热门板块 · 数据源不可用';
    tbody.innerHTML = `<tr><td colspan="${HSCOLS.length}" class="lu-empty lu-err">`
      + `热门板块加载失败：${esc(e.message)}</td></tr>`;
  } finally {
    _panelBusy('us-hs-panel', false);
  }
}

function _renderHotSectors() {
  const thead = document.getElementById('us-hs-thead');
  const tbody = document.getElementById('us-hs-tbody');
  const cnt = document.getElementById('us-count');
  if (!thead || !tbody) return;
  const all = _hs.rows;
  const rows = _sortRows(all.filter(r => _hit(r.name) || _hit(r.leader_name)),
    HSCOLS, { key: _hs.sortKey, dir: _hs.sortDir });

  if (cnt) {
    const up = all.filter(r => Number(r.pct) > 0).length;
    const down = all.filter(r => Number(r.pct) < 0).length;
    const m = _hs.meta || {};
    const tsTxt = m.ts ? _tsLabel(m.ts) : '—';
    /* 来源是库内收盘时别写「快照」——那是两个不同的东西，写错等于骗人 */
    const srcName = m.source === 'db_session' ? '库内收盘' : '快照';
    cnt.innerHTML = `热门板块共 <b>${all.length}</b> 个 · 上涨 <b class="up">${up}</b> / 下跌 <b class="down">${down}</b>`
      + ` · 按${(HSCOLS.find(c => c.id === _hs.sortKey) || { label: '涨跌幅' }).label}${_hs.sortDir > 0 ? '升序' : '降序'}`
      + (_searchQ ? ` · 搜索「${esc(_searchQ)}」→ ${rows.length} 行` : '')
      + ` · ${srcName} ${esc(m.session || '—')} ${tsTxt}`
      + (m.stale ? ' <span class="hs-stale-tag">（快照较旧，收盘同步后更新）</span>' : '')
      + ' · <a href="javascript:void(0)" class="hs-refresh" title="重新读取板块聚合">刷新</a>';
    const r = cnt.querySelector('.hs-refresh');
    if (r) r.addEventListener('click', () => loadHotSectors(true));
  }

  if (!all.length) {
    thead.innerHTML = '';
    tbody.innerHTML = `<tr><td colspan="${HSCOLS.length}" class="lu-empty">暂无板块数据`
      + `<span class="q-dim" style="margin-left:6px">（需要一次全市场快照：点右上角数据胶囊可同步）</span></td></tr>`;
    return;
  }

  thead.innerHTML = _thead(HSCOLS, { key: _hs.sortKey, dir: _hs.sortDir }, 'hs-sort');
  _bindSort('us-hs-thead', HSCOLS, {
    get key() { return _hs.sortKey; }, set key(v) { _hs.sortKey = v; },
    get dir() { return _hs.sortDir; }, set dir(v) { _hs.sortDir = v; },
  }, _renderHotSectors);

  tbody.innerHTML = rows.map(r => {
    const open = !!_hs.drill && _hs.drill.name === r.name;
    let html = `<tr class="hs-row${open ? ' is-open' : ''}" data-industry="${esc(r.name)}">`
      + HSCOLS.map(c => `<td class="${c.num ? 'num' : ''}">${c.html(r)}</td>`).join('')
      + '</tr>';
    if (open) html += `<tr class="hs-exp-row"><td colspan="${HSCOLS.length}">${_expHTML()}</td></tr>`;
    return html;
  }).join('');
}

async function openHsDrill(industry) {
  const sector = _hs.rows.find(r => r.name === industry) || { name: industry };
  _hs.drill = {
    name: industry, items: [], sortKey: 'pct', sortDir: -1, busy: true, err: '',
    leader_symbol: sector.leader_symbol, leader_name: sector.leader_name,
    leader_pct: sector.leader_pct, at: '',
  };
  _renderHotSectors();
  try {
    const d = await apiGet('/api/us/sectors/constituents?industry=' + encodeURIComponent(industry) + '&limit=300');
    if (!_hs.drill || _hs.drill.name !== industry) return;
    _hs.drill.items = (d.items || []).map((x, i) => ({ ...x, _rank: i + 1 }));
    _hs.drill.at = now();
    _hs.drill.busy = false;
    _hs.drill.err = d.items && d.items.length ? '' : '该行业暂无成分股数据';
    _renderHotSectors();
  } catch (e) {
    if (!_hs.drill || _hs.drill.name !== industry) return;
    _hs.drill.busy = false;
    _hs.drill.err = e.message || '请求失败';
    _renderHotSectors();
  }
}

function _expHTML() {
  const d = _hs.drill;
  if (!d) return '';
  const head = '<div class="hs-exp-head">'
    + `<b>${esc(d.name)}</b>`
    + (d.busy ? ' · 成分股加载中…' : ` · 共 <b>${d.items.length}</b> 只`)
    + (!d.busy && d.leader_name
      ? ` · 领涨 <b>${esc(d.leader_name)}</b> ${pctStr(d.leader_pct)}` : '')
    + (d.at ? ` · ${d.at} 抓取` : '')
    + '<a href="javascript:void(0)" class="hs-exp-close">收起</a></div>';
  if (d.busy) return `<div class="hs-exp-box">${head}<div class="hs-exp-tip hs-exp-loading">正在拉取成分股…</div></div>`;
  if (d.err && !d.items.length) {
    return `<div class="hs-exp-box">${head}<div class="hs-exp-tip">${esc(d.err)}</div></div>`;
  }
  const col = STCOLS.find(c => c.id === d.sortKey) || STCOLS[4];
  const dir = d.sortDir;
  const rows = d.items.slice().sort((a, b) => {
    const va = col.get(a), vb = col.get(b);
    if (va == null && vb == null) return 0;
    if (va == null) return 1;
    if (vb == null) return -1;
    if (typeof va === 'number' && typeof vb === 'number') return (va - vb) * dir;
    return String(va).localeCompare(String(vb)) * dir;
  }).map(r => ({ ...r, _lead: r.symbol === d.leader_symbol }));

  const ths = STCOLS.map(c => {
    const on = d.sortKey === c.id;
    return `<th class="${c.num ? 'num' : ''}${on ? ' sorted' : ''}" data-st-sort="${c.id}">`
      + `${c.label}<i class="sort-ind">${on ? (dir > 0 ? '▲' : '▼') : ''}</i></th>`;
  }).join('');
  const trs = rows.map(r => `<tr data-symbol="${esc(r.symbol)}" data-name="${esc(r.name)}">`
    + STCOLS.map(c => `<td class="${c.num ? 'num' : ''}">${c.html(r)}</td>`).join('')
    + '</tr>').join('');
  return `<div class="hs-exp-box">${head}<div class="hs-exp-scroll">`
    + `<table class="hs-exp-table"><thead><tr>${ths}</tr></thead><tbody>${trs}</tbody></table>`
    + '</div></div>';
}

// 成分股小表排序（委托给面板）
document.addEventListener('click', e => {
  const th = e.target.closest('#us-hs-panel th[data-st-sort]');
  if (!th || !_hs.drill) return;
  const id = th.dataset.stSort;
  if (_hs.drill.sortKey === id) _hs.drill.sortDir = -_hs.drill.sortDir;
  else { _hs.drill.sortKey = id; _hs.drill.sortDir = 1; }
  _renderHotSectors();
});

// ── 明日推荐 ────────────────────────────────────────────────────────────────
const RECCOLS = [
  { id: 'rank', label: '排名', w: 52, num: true, get: r => Number(r.rank || 0),
    html: r => `<span class="q-dim">${r.rank}</span>` },
  { id: 'symbol', label: '代码', w: 82, get: r => String(r.symbol || ''),
    html: r => `<span class="q-code">${esc(r.symbol)}</span>` },
  { id: 'name', label: '名称', w: 168, get: r => String(r.name || ''), html: r => esc(r.name) },
  { id: 'industry', label: '行业', w: 112, get: r => String(r.industry || ''),
    html: r => (r.industry ? `<span class="us-ind">${esc(r.industry)}</span>` : '<span class="q-dim">—</span>') },
  { id: 'price', label: '现价', w: 80, num: true, get: r => (r.price == null ? null : +r.price),
    html: r => fmt(r.price) },
  { id: 'pct', label: '今日涨跌', w: 84, num: true, get: r => (r.change_pct == null ? null : +r.change_pct),
    html: r => `<span class="${colorClass(r.change_pct)}">${r.change_pct == null ? '—' : pctStr(r.change_pct)}</span>` },
  { id: 'score', label: '综合分', w: 76, num: true, get: r => Number(r.score || 0),
    html: r => `<b class="up">${fmt(r.score)}</b>` },
  { id: 'factors', label: '因子明细', w: 300, get: r => Number(r.score || 0),
    html: r => {
      const ent = Object.entries(r.factors || {}).map(([k, v]) => [k, Number(v) || 0])
        .sort((a, b) => b[1] - a[1]);
      if (!ent.length) return '<span class="q-dim">—</span>';
      const top = ent.slice(0, 3).map(([k, v]) => `<span class="factor-chip">${esc(k)} ${v.toFixed(0)}</span>`).join('');
      const more = ent.length > 3 ? `<span class="q-dim" style="font-size:10.5px">+${ent.length - 3}</span>` : '';
      const all = ent.map(([k, v]) => `${k} ${v.toFixed(0)}`).join(' · ');
      return `<span title="${esc(all)}">${top}${more}</span>`;
    } },
  { id: 'mom20', label: '20日动量', w: 88, num: true, get: r => (r.mom20 == null ? null : +r.mom20),
    html: r => (r.mom20 == null ? '<span class="q-dim">—</span>'
      : `<span class="${colorClass(r.mom20)}">${pctStr(r.mom20)}</span>`) },
  { id: 'rsi', label: 'RSI(14)', w: 76, num: true, get: r => (r.rsi == null ? null : +r.rsi),
    html: r => (r.rsi == null ? '<span class="q-dim">—</span>' : fmt(r.rsi)) },
  { id: 'amount', label: '成交额', w: 92, num: true, get: r => Number(r.amount || 0),
    html: r => (r.amount ? fmtVol(r.amount) : '—') },
];

async function loadRecommend(force = false) {
  const thead = document.getElementById('us-rec-thead');
  const tbody = document.getElementById('us-rec-tbody');
  if (!thead || !tbody) return;
  _panelBusy('us-rec-panel', true);
  const cnt = document.getElementById('us-count');
  if (!_rec.data) {
    // 面板中线已有扫动条，不再写「计算中」（一屏一条，2026-11-20）
    thead.innerHTML = '';
    tbody.innerHTML = '';
  }
  try {
    const d = await apiGet('/api/us/recommend?top=30' + (force ? '&force=1' : ''));
    _rec.data = d;
    _rec.rows = (d.items || []).map((r, i) => ({ ...r, rank: r.rank || i + 1 }));
    _rec.at = now();
    const badge = document.getElementById('us-count-recommend');
    if (badge) badge.textContent = _rec.rows.length ? `(${_rec.rows.length})` : '';
    _renderRecommend();
  } catch (e) {
    if (cnt) cnt.textContent = '明日推荐 · 计算失败';
    tbody.innerHTML = `<tr><td colspan="${RECCOLS.length}" class="lu-empty lu-err">`
      + `明日推荐计算失败：${esc(e.message)}</td></tr>`;
  } finally {
    _panelBusy('us-rec-panel', false);
  }
}

function _renderRecommend() {
  const thead = document.getElementById('us-rec-thead');
  const tbody = document.getElementById('us-rec-tbody');
  const cnt = document.getElementById('us-count');
  if (!thead || !tbody) return;
  const d = _rec.data || {};
  const all = _rec.rows;
  const rows = _sortRows(all.filter(r => _hit(r.symbol) || _hit(r.name) || _hit(r.industry)),
    RECCOLS, { key: _rec.sortKey, dir: _rec.sortDir });

  if (cnt) {
    if (!all.length) {
      cnt.innerHTML = '明日推荐 · <span class="q-dim">暂无推荐（需要一次全市场快照 + 库内日K）</span>'
        + ' · <a href="javascript:void(0)" class="us-rec-run">立即计算</a>';
    } else {
      const wTxt = Object.entries(d.weights || {}).map(([k, v]) => `${k} ${(v * 100).toFixed(0)}%`).join(' / ');
      cnt.innerHTML = `明日推荐 · ${esc(d.date || '—')} 计算 · 预测 ${esc(d.predicted_for || '—')}`
        + ` · 候选 <b>${fmt(d.universe || 0, 0)}</b> 只 → 取前 <b>${all.length}</b>`
        + ` · 按${(RECCOLS.find(c => c.id === _rec.sortKey) || { label: '综合分' }).label}${_rec.sortDir > 0 ? '升序' : '降序'}`
        + (_searchQ ? ` · 搜索「${esc(_searchQ)}」→ ${rows.length} 行` : '')
        + ` · <span class="us-w" title="${esc(wTxt)}">权重 ⓘ</span>`
        + ' · <a href="javascript:void(0)" class="us-rec-run" title="重新打分（缓存 10 分钟，点这里强制重算）">重新计算</a>';
    }
    const r = cnt.querySelector('.us-rec-run');
    if (r) r.addEventListener('click', () => loadRecommend(true));
  }

  if (!all.length) {
    thead.innerHTML = '';
    tbody.innerHTML = `<tr><td colspan="${RECCOLS.length}" class="lu-empty">`
      + `暂无推荐数据${d.snapshot && d.snapshot.total ? '' : '（还没有全市场快照：点右上角数据胶囊可同步）'}</td></tr>`;
    return;
  }

  thead.innerHTML = _thead(RECCOLS, { key: _rec.sortKey, dir: _rec.sortDir }, 'rec-sort');
  _bindSort('us-rec-thead', RECCOLS, {
    get key() { return _rec.sortKey; }, set key(v) { _rec.sortKey = v; },
    get dir() { return _rec.sortDir; }, set dir(v) { _rec.sortDir = v; },
  }, _renderRecommend);

  tbody.innerHTML = rows.map(r => `<tr data-symbol="${esc(r.symbol)}" data-name="${esc(r.name)}">`
    + RECCOLS.map(c => `<td class="${c.num ? 'num' : ''}">${c.html(r)}</td>`).join('')
    + '</tr>').join('')
    + `<tr><td colspan="${RECCOLS.length}" class="rec-disclaimer">`
    + '⚠ 规则打分模型，仅供研究参考，不构成任何投资建议；未做长期回测验证，盈亏自负。</td></tr>';
}

// ── 板块气泡 ────────────────────────────────────────────────────────────────
async function loadBubbles(force = false) {
  const status = document.getElementById('us-bub-status');
  _panelBusy('us-bubble-panel', true);   // 加载反馈只走面板中线那条条，不再写「加载中」
  try {
    const d = await apiGet('/api/us/sectors') || {};
    _bub.rows = d.sectors || [];
    _bub.meta = d.meta || null;
    if (status) status.textContent = `共 ${_bub.rows.length} 个行业`;
    _renderBubbleAll();
  } catch (e) {
    if (status) status.textContent = '加载失败';
    const el = document.getElementById('us-bubble-chart');
    if (el) el.innerHTML = `<div class="card-empty">板块气泡加载失败：${esc(e.message)}</div>`;
  } finally {
    _panelBusy('us-bubble-panel', false);
  }
}

function setBubbleSort(v) { _bub.sort = v; _renderBubbleAll(); }
function setBubbleLimit(v) {
  _bub.limit = Math.max(10, Math.min(80, Number(v) || 60));
  _renderBubbleAll();
}

function _bubItems() {
  const key = _bub.sort === 'heat' ? 'heat' : (_bub.sort === 'turnover' ? 'turnover' : 'pct');
  return _bub.rows.slice()
    .sort((a, b) => (Number(b[key]) || 0) - (Number(a[key]) || 0))
    .slice(0, _bub.limit);
}

function _renderBubbleAll() {
  const cnt = document.getElementById('us-count');
  if (cnt) {
    const m = _bub.meta || {};
    cnt.innerHTML = `美股板块气泡 · ${_bub.rows.length} 个行业 · 显示 Top ${Math.min(_bub.limit, _bub.rows.length)}`
      + ` · 按${({ pct: '涨跌幅', heat: '综合热度', turnover: '成交额' })[_bub.sort]}`
      + ` · ${m.source === 'db_session' ? '库内收盘' : '快照'} ${esc(m.session || '—')}`
      + (m.stale ? ' <span class="hs-stale-tag">（快照较旧）</span>' : '');
  }
  _renderBubbleChart();
  _renderBubbleDrill();
}

function _renderBubbleChart() {
  const el = document.getElementById('us-bubble-chart');
  if (!el) return;
  const items = _bubItems();
  if (!items.length) {
    el.innerHTML = '<div class="card-empty">暂无板块数据（需要一次全市场快照）</div>';
    return;
  }
  if (typeof echarts === 'undefined') {
    el.innerHTML = '<div class="card-empty">图表库未加载</div>';
    return;
  }
  if (!_bub.chart) {
    _bub.chart = echarts.init(el);
    window.addEventListener('resize', () => _bub.chart && _bub.chart.resize());
  }
  const maxTurn = Math.max(...items.map(it => Number(it.turnover) || 0), 1);
  const cs = getComputedStyle(document.documentElement);
  const text3 = cs.getPropertyValue('--text3').trim() || '#8b949e';
  const border = cs.getPropertyValue('--border2').trim() || 'rgba(0,0,0,.08)';
  _bub.chart.setOption({
    backgroundColor: 'transparent',
    grid: { left: 62, right: 46, top: 34, bottom: 48 },
    tooltip: {
      formatter: p => {
        const d = p && p.data && p.data.raw;
        if (!d) return p.name || '';
        return `<b>${d.name}</b><br/>涨跌幅：${pctStr(d.pct)}<br/>综合热度：${d.heat}<br/>`
          + `成交额：${fmtVol(d.turnover)}<br/>上涨/下跌：${d.up || 0}/${d.down || 0}<br/>`
          + `领涨：${d.leader_name || '—'} ${d.leader_pct == null ? '' : pctStr(d.leader_pct)}<br/>点击查看成分股`;
      },
    },
    xAxis: {
      type: 'value', name: '涨跌幅', nameLocation: 'middle', nameGap: 26,
      nameTextStyle: { color: text3, fontSize: 11 },
      axisLabel: { formatter: v => `${v}%`, color: text3, fontSize: 10 },
      splitLine: { lineStyle: { color: border } },
    },
    yAxis: {
      type: 'value', name: '热度', min: 0, max: 100,
      nameLocation: 'middle', nameGap: 40, nameRotate: 90,
      nameTextStyle: { color: text3, fontSize: 11 },
      axisLabel: { color: text3, fontSize: 10 },
      splitLine: { lineStyle: { color: border } },
    },
    dataZoom: [
      { type: 'inside', xAxisIndex: 0 },
      { type: 'inside', yAxisIndex: 0 },
    ],
    series: [{
      type: 'scatter',
      data: items.map(it => ({
        name: it.name,
        value: [Number(it.pct) || 0, Number(it.heat) || 0, Number(it.turnover) || 0],
        raw: it,
      })),
      symbolSize: v => 12 + Math.sqrt((v[2] || 0) / maxTurn) * 40,
      itemStyle: {
        opacity: 0.78,
        borderColor: 'rgba(255,255,255,.5)',
        borderWidth: 1,
        color: p => {
          const pct = Number(p.data.raw.pct) || 0;
          if (pct > 3) return '#f85149';
          if (pct > 0) return '#ff9f43';
          if (pct < -3) return '#2ea043';
          if (pct < 0) return '#3fb950';
          return '#58a6ff';
        },
      },
      label: {
        show: true, formatter: p => (p.data && p.data.raw ? p.data.raw.name : ''),
        color: text3, fontSize: 10, position: 'top',
      },
      labelLayout: { hideOverlap: true },
      emphasis: { focus: 'self', label: { fontSize: 12, fontWeight: 700 } },
    }],
  }, true);
  _bub.chart.off('click');
  _bub.chart.on('click', p => {
    const d = p && p.data && p.data.raw;
    if (d) _selectBubble(d);
  });
}

async function _selectBubble(sector) {
  _bub.sel = { name: sector.name, items: [], busy: true, err: '' };
  _renderBubbleDrill();
  try {
    const d = await apiGet('/api/us/sectors/constituents?industry=' + encodeURIComponent(sector.name) + '&limit=300');
    if (!_bub.sel || _bub.sel.name !== sector.name) return;
    _bub.sel.items = d.items || [];
    _bub.sel.busy = false;
    _renderBubbleDrill();
  } catch (e) {
    if (!_bub.sel || _bub.sel.name !== sector.name) return;
    _bub.sel.busy = false;
    _bub.sel.err = e.message || '请求失败';
    _renderBubbleDrill();
  }
}

function _renderBubbleDrill() {
  const title = document.getElementById('us-bubble-detail-title');
  const tb = document.getElementById('us-bubble-const-tbody');
  const tmEl = document.getElementById('us-bubble-treemap');
  const sel = _bub.sel;
  if (!title || !tb) return;
  if (!sel) {
    title.textContent = '点击气泡查看成分股';
    tb.innerHTML = '<tr><td colspan="7" class="lu-empty">点上方气泡选一个行业</td></tr>';
    if (tmEl) tmEl.innerHTML = '<div class="card-empty">选一个行业看成分股市值分布</div>';
    return;
  }
  if (sel.busy) {
    title.textContent = `${sel.name} · 成分股加载中…`;
    tb.innerHTML = '<tr><td colspan="7" class="lu-empty">加载中…</td></tr>';
    return;
  }
  if (!sel.items.length) {
    title.textContent = `${sel.name} · 暂无成分股`;
    tb.innerHTML = `<tr><td colspan="7" class="lu-empty">${esc(sel.err || '该行业暂无成分股数据')}</td></tr>`;
    return;
  }
  title.textContent = `${sel.name} · ${sel.items.length} 只成分股`;
  tb.innerHTML = sel.items.slice(0, 100).map(it => {
    const cls = colorClass(it.change_pct);
    return `<tr data-symbol="${esc(it.symbol)}" data-name="${esc(it.name)}" onclick="showDetailView('${esc(it.symbol)}','${esc(it.name)}')">`
      + `<td><code>${esc(it.symbol)}</code></td><td><b>${esc(it.name)}</b></td>`
      + `<td class="num ${cls}">${fmt(it.price)}</td>`
      + `<td class="num ${cls}">${it.change_pct == null ? '—' : pctStr(it.change_pct)}</td>`
      + `<td class="num">${it.amount ? fmtVol(it.amount) : '—'}</td>`
      + `<td class="num">${it.mcap ? fmtVol(it.mcap) : '—'}</td>`
      + `<td class="num">${it.pe == null ? '—' : fmt(it.pe)}</td></tr>`;
  }).join('');

  if (tmEl && typeof echarts !== 'undefined') {
    if (!_bub.tm) {
      _bub.tm = echarts.init(tmEl);
      window.addEventListener('resize', () => _bub.tm && _bub.tm.resize());
    }
    _bub.tm.setOption({
      backgroundColor: 'transparent',
      tooltip: {
        formatter: p => {
          const d = p && p.data && p.data.raw;
          if (!d) return p.name || '';
          return `<b>${d.name}</b><br/>${d.symbol}<br/>涨跌幅：${pctStr(d.change_pct)}<br/>`
            + `成交额：${fmtVol(d.amount)}<br/>市值：${fmtVol(d.mcap)}`;
        },
      },
      series: [{
        type: 'treemap', roam: false, nodeClick: false,
        breadcrumb: { show: false },
        label: { color: '#f0f4fb', fontSize: 11 },
        upperLabel: { show: false },
        itemStyle: { borderColor: 'rgba(0,0,0,.25)', borderWidth: 1 },
        data: sel.items.map(it => ({
          name: it.name,
          value: Math.max(Number(it.mcap) || Number(it.amount) || 1, 1),
          raw: it,
          itemStyle: { color: (Number(it.change_pct) || 0) >= 0 ? '#b33a3a' : '#1f8f52' },
        })),
      }],
    }, true);
    _bub.tm.off('click');
    _bub.tm.on('click', p => {
      const d = p && p.data && p.data.raw;
      if (d && d.symbol) window.showDetailView(d.symbol, d.name);
    });
  }
}

// ── 任务状态 ────────────────────────────────────────────────────────────────
async function _refreshJobs() {
  let s;
  try {
    s = await apiGet('/api/us/status');
  } catch (_) { return; }
  /* 动量预测卡片 2026-11-20 已删（老大要求），这里只留任务进度条：
     后端 job 可能被定时任务触发，跑起来时仍然要能看到进度。 */
  _updateProgress(s);
}

function _updateProgress(s) {
  const wrap = document.getElementById('us-progress');
  if (!wrap) return;
  const pj = s.predict_job || {};
  const vj = s.verify_job || {};
  const bf = s.backfill_job || {};
  const sy = s.sync_job || {};
  let label = '', meta = '', pct = 0;
  if (pj.running) {
    label = '🧠 预测生成中：' + (pj.stage || '处理中');
    pct = pj.pct || 0;
    meta = pct ? pct + '%' : '';
  } else if (bf.running) {
    label = '📥 日K回填中：' + (bf.current || '');
    pct = bf.pct || (bf.total ? Math.round((bf.done || 0) * 100 / bf.total) : 0);
    meta = `${bf.done || 0}/${bf.total || 0} 只` +
      (bf.eta_seconds ? ` · 剩余约 ${Math.round(bf.eta_seconds / 60)} 分钟` : '') + ` · 已入库 ${fmt(bf.fetched || 0, 0)} 根`;
  } else if (sy.running) {
    label = '⇅ 全市场快照同步中…';
    pct = sy.total ? Math.round((sy.done || 0) * 100 / sy.total) : 0;
    meta = `${sy.done || 0}/${sy.total || 0}`;
  } else if (vj.running) {
    label = '✅ 命中率验证中…';
  }
  if (!label) { wrap.style.display = 'none'; return; }
  wrap.style.display = '';
  const lb = document.getElementById('us-progress-label');
  const mt = document.getElementById('us-progress-meta');
  const fl = document.getElementById('us-progress-fill');
  if (lb) lb.textContent = label;
  if (mt) mt.textContent = meta;
  if (fl) fl.style.width = Math.max(0, Math.min(100, pct)) + '%';
}

/** 整页面板的加载条：给面板加 .is-busy（CSS ::after 在区域正中画一条扫动条）。 */
function _panelBusy(id, on) {
  const p = document.getElementById(id);
  if (!p) return;
  p.classList.toggle('is-busy', !!on);
  /* 压制全局条（不是 end()）：end() 在请求发出前调，压不住 120ms 后重新露面的那条，
     实测会并排两条（2026-11-20）。撤面板条时放开，必要时 ui-kit 自己补回全局条。 */
  if (window.UIProgress && UIProgress.suppress) {
    try { UIProgress.suppress(!!on); } catch (_) {}
  }
  /* 面板条也算「有进度条」：把页面上的 data-loading-text（比如工具栏那行「加载中…」）
     一并藏掉，别一条条加一堆文字提示。 */
  if (document.body) document.body.classList.toggle('wb-loading', !!on);
}

// ── 交互动作 ────────────────────────────────────────────────────────────────
async function syncNow() {
  try {
    await apiPost('/api/us/sync', {});
    showToast('已触发美股快照同步（异步，全市场约 2~3 分钟）');
  } catch (e) {
    showToast('同步触发失败：' + e.message, 'error');
  }
}

/* 星财富自选增删：写本地 fx_openapi.json（券商 OpenAPI 没有自选列表接口）。
   返回体是 {ok, watchlist}，没有 code 字段，不能用 apiPost。 */
async function _fxPost(url, body) {
  const r = await fetch(url, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(body || {}),
  });
  if (!r.ok) {
    let detail = '';
    try { detail = (await r.json()).error || ''; } catch (_) { /* 非 JSON 就算了 */ }
    throw new Error(detail || `HTTP ${r.status}`);
  }
  return r.json();
}

async function addWatch(symbol, name) {
  const sym = String(symbol || '').toUpperCase();
  const code = 'us' + sym;
  try {
    const r = await _fxPost('/api/fx/watchlist/add', { code });
    if (r && r.ok === false) throw new Error(r.error || '添加失败');
    _watchSet.add(sym);
    showToast(r && r.already ? `${code} 已在星财富自选里` : `${code} 已加入星财富自选`,
      r && r.already ? 'info' : 'success');
    _renderQuote();
  } catch (e) {
    showToast('加入星财富自选失败：' + e.message, 'error');
  }
}

async function removeWatch(symbol) {
  const sym = String(symbol || '').toUpperCase();
  const code = 'us' + sym;
  try {
    const r = await _fxPost('/api/fx/watchlist/remove', { code });
    if (r && r.ok === false) throw new Error(r.error || '移除失败');
    _watchSet.delete(sym);
    showToast(`${code} 已移出星财富自选`, 'success');
    await loadQuotes();
  } catch (e) {
    showToast('移出星财富自选失败：' + e.message, 'error');
  }
}

function _tsLabel(ts) {
  if (!ts) return '';
  const d = new Date(ts * 1000);
  const p = n => String(n).padStart(2, '0');
  const hm = `${p(d.getHours())}:${p(d.getMinutes())}`;
  const t = new Date();
  return (d.toDateString() === t.toDateString()) ? hm : `${p(d.getMonth() + 1)}-${p(d.getDate())} ${hm}`;
}

// index.html 内联 onclick 入口
window.us = {
  refresh: refreshUs, sync: syncNow, setScope, setSort, page, clearSearch,
  setBubbleSort, setBubbleLimit,
  refreshBubbles: () => loadBubbles(true),
};
