'use strict';
import { State } from './state.js';
import { loadIndices, loadQuotes, loadPositions, loadKnowledge, loadAlertLog, loadWatchlistStocks, loadAllAStocksIfNeeded, loadEmWatchStocks } from './data.js';
import { renderIndexBar, renderFuturesIndexBar, renderQuoteTable, updateAStockSubtabs, updateSearchClearBtn, updateQuoteStatus, isTradingHours } from './market.js';
import { renderPositionsView } from './positions.js';
import { renderKnowledgeList } from './knowledge.js';
import { renderAlertLog, startPolling, refreshApiStats } from './admin.js';
import { loadHoldingCalendar } from './positions.js';
import { closeFeaturePanel, showLimitUpPage, showHotSectorPage, showRecommendPage,
         resetHotSectorDrill } from './features.js';
import { renderWatchlistView } from './admin.js';
import { refreshStrategies } from './strategies.js';
import { refreshSim } from './sim.js';
import { loadAndShowKline } from './kline.js';
import { updateHoldingPreview } from './positions.js';
import { loadNews } from './news.js';
import { initGoldView, stopGoldPolling, refreshGold } from './gold.js';
import { initUsView, stopUsPolling } from './us_stock.js';
import { initAgentAnalysisView, stopAgentPolling } from './agent_analysis.js';
import { initTasksView, stopTasksPolling } from './tasks.js';
import { initOverviewView, stopOverviewPolling } from './overview.js';

// 子模块改动后 bump 这里，绕开浏览器对动态 import 的强缓存（改完记得同步 index.html 的 ?v=）
const MOD_VER = '20261130a';

export async function init() {
  // 行情表骨架屏：数据回来前先显示骨架行（9 列）
  const qtbody = document.getElementById('quote-tbody');
  if (qtbody) {
    qtbody.innerHTML = Array.from({ length: 12 }, () =>
      '<tr>' + '<td><div class="skeleton" style="height:12px;"></div></td>'.repeat(9) + '</tr>').join('');
  }

  await Promise.all([
    loadIndices(),
    loadKnowledge(),
    loadAlertLog(),
  ]);

  renderIndexBar();
  renderQuoteTable();
  bindEvents();
  startPolling(updateBackendStatus);
  updateQuoteStatus();
  startQuotePolling();   // 交易时段每 5s 自动刷新 A股行情并维护状态徽标

  document.getElementById('market-toolbar').style.display = '';
  const featBar = document.getElementById('market-features');
  if (featBar) featBar.style.display = '';
  updateAStockSubtabs();

  document.getElementById('version-btn').onclick = () => switchFeature('admin');
  // 管理页「运行状态」面板的刷新按钮（onclick 内联调用）
  window.refreshRunStatus = async () => {
    await Promise.all([refreshApiStats(), _refreshSnapshotStatus()]);
  };
  updateBackendStatus();

  // 后台预取终端启动器，打开账号页时可立即显示卡片（避免面板先空一会儿）
  import('./qmt.js').then(m => m.prefetchTerminalLaunchers()).catch(() => {});

  // 默认进入概览（A股/港股/美股指数与市场速览）——首页要一眼看到全局，
  // 原来默认落在「涨停预测」上，进门先看一张当日预测，不像看板该有的样子。
  // ?feature=xxx 可直达某个子页（工作台「AI 任务」清单的「打开」按钮用这个）。
  const deep = new URLSearchParams(location.search).get('feature');
  switchFeature(deep || 'overview');

  // 检查今日快照是否更新，有更新则提示
  _checkSnapshotUpdate();
}

async function _checkSnapshotUpdate() {
  await _refreshSnapshotStatus();
  // 后台任务可能在跑，每 3s 轮询一次直到结束
  const id = setInterval(async () => {
    const job = await _refreshSnapshotStatus();
    if (!job || job.last_status !== 'running') clearInterval(id);
  }, 3000);
  // 兜底：60s 后强制停止轮询
  setTimeout(() => clearInterval(id), 60000);
}

// 行情自动轮询：交易时段每 5s 刷新 A股自选股/全量行情并刷新状态徽标。
// setInterval 已被 smart_interval 接管——页面不可见自动暂停、长时间无操作自动降频。
function startQuotePolling() {
  let _luLastRefresh = 0;
  let _futLastRefresh = 0;
  const tick = async () => {
    try {
      /* 期货 tab 有自己的刷新节奏（15s，后端 8s 缓存）。
         商品期货有夜盘（21:00 起）、中金所白天收盘，全天都不在 A股 的
         9:30–15:00 判定里，所以这段放在 isTradingHours 之外：
         收盘时段后端返回的仍是最后一笔快照，价格不会变，只是多读一次缓存。 */
      if (State.currentMarket === '期货' && State.currentView === 'market'
          && Date.now() - _futLastRefresh > 15000) {
        _futLastRefresh = Date.now();
        await loadQuotes('期货');
        renderQuoteTable();
        renderFuturesIndexBar();
      }
      if (isTradingHours()) {
        const scope = State.aStockScope || 'watchlist';
        // 涨停板是独立整页：不参与个股行情轮询（loadQuotes 不认这个 scope），
        // 改成 60s 自己拉一次（服务端就是 60s 缓存，等于白拿）
        if (scope === 'limit_up') {
          const lu = document.getElementById('limitup-panel');
          if (lu && lu.offsetParent !== null && Date.now() - _luLastRefresh > 60000) {
            _luLastRefresh = Date.now();
            showLimitUpPage();
          }
          updateQuoteStatus();
          return;
        }
        // 概览页不在这个轮询里拉个股行情（它自己按 /api/news/finance + /api/overview/depth 刷新）；
        // 红利股是选股器筛选结果，10 分钟自己缓存，也不用 5 秒刷一次
        // 红利 / 热门板块 / 明日推荐 都不是「个股行情列表」，不参与 5 秒轮询：
        // 前两个走选股器/板块榜，明日推荐是每天生成一次的静态结果
        const noQuote = ['overview', 'dividend', 'hot_sector', 'recommend'];
        if (!noQuote.includes(scope)) await loadQuotes('A股', { scope });
        // 仅当行情视图可见时才重渲染，避免对隐藏元素做无谓 DOM 操作
        const grid = document.getElementById('stock-grid');
        const tableWrap = document.getElementById('stock-table-wrap');
        const visible = (grid && grid.offsetParent !== null) || (tableWrap && tableWrap.offsetParent !== null);
        if (visible) renderQuoteTable();
      }
      updateQuoteStatus();
    } catch (e) {
      State.quotesOk = false;
      updateQuoteStatus();
    }
  };
  setInterval(tick, 5000);
}

async function _refreshSnapshotStatus() {
  const el = document.getElementById('snapshot-status');
  try {
    const r = await fetch('/api/snapshot/job').then(res => res.json());
    const job = r && r.data;
    if (!job || !el) return job;
    const map = {
      running: { cls: 'running', txt: '⏳ 快照补数中' },
      ok:      { cls: 'ok',      txt: '✓ 今日快照已更新' },
      fail:    { cls: 'fail',    txt: '✗ 快照失败' },
      skipped_holiday: { cls: 'idle', txt: '— 假期跳过' },
      skipped_weekend: { cls: 'idle', txt: '— 周末跳过' },
    };
    const m = map[job.last_status] || { cls: 'idle', txt: '— 待执行' };
    el.className = 'snapshot-status ' + m.cls;
    el.textContent = m.txt;
    el.title = (job.last_message || '') + (job.last_run ? `\n最近: ${job.last_run}` : '');
    return job;
  } catch (_) {
    return null;
  }
}

export function updateBackendStatus() {
  const dot = document.getElementById('status-dot');
  const text = document.getElementById('status-text');
  const backendStatus = document.getElementById('backend-status');

  if (State.backendOnline) {
    dot.classList.add('live');
    text.textContent = '实时行情';
    if (backendStatus) { backendStatus.textContent = '在线'; backendStatus.className = 'badge-online'; }
  } else {
    dot.classList.remove('live');
    text.textContent = '后端离线';
    if (backendStatus) { backendStatus.textContent = '离线'; backendStatus.className = 'badge-offline'; }
  }
}

function syncMarketNavActive(market = State.currentMarket || 'A股') {
  // 同上：切市场也要清掉 .feature-tab，否则从数据中心切到行情，数据中心那块蓝底会赖着不走
  document.querySelectorAll('.nav-tab, .nav-market-subtab, .nav-feature-subtab, .feature-tab')
    .forEach(b => b.classList.remove('active'));
  const activeSubtab = document.querySelector(`.market-tab[data-market="${market}"]`);
  if (activeSubtab) {
    activeSubtab.classList.add('active');
    activeSubtab.closest('.sb-group')?.classList.add('open');
  }
}

// 展开子项所在的所有分组层级（账号 > QMT/东财 为两级分组）
function _openNavGroupChain(el) {
  let group = el.closest('.sb-group');
  while (group) {
    group.classList.add('open');
    group = group.parentElement ? group.parentElement.closest('.sb-group') : null;
  }
}

export function bindEvents() {
  document.querySelectorAll('.nav-market-subtab').forEach(btn => {
    btn.addEventListener('click', () => switchMarket(btn.dataset.market));
  });
  // 分组标题:点击展开 / 收起子菜单(公众号后台同款交互)
  document.querySelectorAll('.sb-group-btn').forEach(btn => {
    // 账号分组标题额外承担“进入账号页”，单独处理
    if (btn.id === 'account-root-tab') return;
    btn.addEventListener('click', () => btn.closest('.sb-group').classList.toggle('open'));
  });
  const accountBtn = document.getElementById('account-root-tab');
  if (accountBtn) {
    accountBtn.addEventListener('click', () => {
      const group = accountBtn.closest('.sb-group');
      if (State.currentView === 'qmtaccount') {
        group.classList.toggle('open');
      } else {
        group.classList.add('open');
        switchFeature('qmtaccount');
      }
    });
  }
  // 账号行右侧 EMT 极速柜台图标已移到「东方财富」启动器卡片行
  // 侧栏收起 / 悬浮球展开(窄屏下悬浮球改为拉出抽屉)
  const collapseBtn = document.getElementById('sb-collapse-btn');
  if (collapseBtn) collapseBtn.addEventListener('click', () => document.body.classList.add('sb-collapsed'));
  const floatBtn = document.getElementById('sb-float');
  if (floatBtn) floatBtn.addEventListener('click', () => {
    if (window.matchMedia('(max-width: 900px)').matches) {
      document.body.classList.toggle('sb-open');
    } else {
      document.body.classList.remove('sb-collapsed');
    }
  });
  document.querySelectorAll('.feature-tab').forEach(btn => {
    btn.addEventListener('click', () => switchFeature(btn.dataset.feature));
  });
  document.querySelectorAll('.nav-feature-subtab').forEach(btn => {
    btn.addEventListener('click', () => switchFeature(btn.dataset.feature));
  });
  document.querySelectorAll('.kline-range-btn').forEach(btn => {
    btn.addEventListener('click', () => {
      if (!State.selectedSymbol) return;
      // 分时按钮 data-mode="intraday"（1=当日 1 分钟，5=近 5 日 5 分钟），其余为日线
      const mode = btn.dataset.mode || 'daily';
      loadAndShowKline(State.selectedSymbol, State.selectedName, Number(btn.dataset.days), mode);
    });
  });

  const searchEl = document.getElementById('market-search');
  if (searchEl) {
    let composing = false;
    searchEl.addEventListener('compositionstart', () => { composing = true; });
    searchEl.addEventListener('compositionend', e => {
      composing = false;
      State.searchQuery = e.target.value;
      if (State.searchQuery.trim()) _ensureAllStocksLoaded();
      renderQuoteTable();
      updateSearchClearBtn();
    });
    searchEl.addEventListener('input', e => {
      if (!composing) {
        State.searchQuery = e.target.value;
        if (State.searchQuery.trim()) _ensureAllStocksLoaded();
        renderQuoteTable();
        updateSearchClearBtn();
      }
    });
    searchEl.addEventListener('keydown', e => {
      if (e.key === 'Enter') doMarketSearch();
    });
  }

  ['hold-qty', 'hold-cost'].forEach(id => {
    const el = document.getElementById(id);
    if (el) el.addEventListener('input', updateHoldingPreview);
  });
}

export async function switchMarket(market) {
  if (market === '黄金') { return showGoldView(); }
  if (market === '美股') { return showUsView(); }
  stopGoldPolling();
  stopUsPolling();
  stopOverviewPolling();
  State.currentMarket = market;
  State.currentView = 'market';
  State.selectedSymbol = null;
  State.searchQuery = '';

  syncMarketNavActive(market);

  const toolbar = document.getElementById('market-toolbar');
  toolbar.style.display = market === 'A股' ? '' : 'none';
  const featBar = document.getElementById('market-features');
  if (featBar) featBar.style.display = market === 'A股' ? '' : 'none';
  if (market !== 'A股') closeFeaturePanel();
  updateAStockSubtabs();
  // 公共指数栏可能正被美股页占着（道指/纳指/标普），切回其它市场要立刻还原成上证/深证
  renderIndexBar();
  const searchEl = document.getElementById('market-search');
  if (searchEl) searchEl.value = '';
  updateSearchClearBtn();

  // 四个整页面板（红利 / 涨停板 / 热门板块 / 明日推荐）都是独立 scope：
  // 从详情页返回、或从别的市场切回 A股 时要还原它，而不是掉回行情表。
  // 工具栏（搜索 / 计数 / 档位）四个页面共用，这里不再隐藏 —— 以前 div/lu 分支把
  // toolbar 关掉，从美股切回来会看到「没有搜索框的另一张表」，和 switchAStockScope 不一致。
  if (market === 'A股' && ['dividend', 'limit_up', 'hot_sector', 'recommend'].includes(State.aStockScope)) {
    showView('market');
    closeFeaturePanel();
    if (State.aStockScope === 'dividend') {
      _setPagePanel('div');
      import('./dividend.js').then(m => m.showDividend()).catch(() => {});
    } else if (State.aStockScope === 'limit_up') {
      _setPagePanel('lu');
      showLimitUpPage();
    } else if (State.aStockScope === 'hot_sector') {
      _setPagePanel('hs');
      showHotSectorPage();
    } else {
      _setPagePanel('rec');
      showRecommendPage();
    }
    return;
  }
  _setPagePanel(null);

  showView('market');

  if (market === 'A股') {
    if (State.aStockScope === 'watchlist') {
      await loadWatchlistStocks();
      await loadQuotes('A股', { scope: 'watchlist' });
    } else {
      await loadAllAStocksIfNeeded();
      await loadQuotes('A股', { scope: 'all', page: State.aStockPage, pageSize: State.aStockPageSize });
    }
  } else if (!State.quotes[market] || State.quotes[market].length === 0) {
    await loadQuotes(market);
  }
  renderQuoteTable();
  if (market === '期货') {
    renderFuturesIndexBar();
    // 从 A股 滚到很底部切过来时，长表留下的 scrollTop 会把期货短表直接顶到页尾
    const wrap = document.getElementById('stock-table-wrap');
    if (wrap) wrap.scrollTop = 0;
  }
}

/** 概览视图：隐藏搜索工具栏，加载三地市场数据 */
async function showOverviewView() {
  showView('overview');
  const toolbar = document.getElementById('market-toolbar');
  if (toolbar) toolbar.style.display = 'none';
  closeFeaturePanel();
  await initOverviewView();
}

/** 左侧「概览」独立 tab：不走 switchFeature 的通用清理链，自己维护侧栏高亮 */
async function showOverviewTab() {
  State.currentView = 'overview';
  stopGoldPolling();
  stopUsPolling();
  stopAgentPolling();
  stopTasksPolling();
  _setDivPanel(false);        // 从红利股面板切过来时先把互斥类摘掉
  document.querySelectorAll('.nav-tab, .nav-market-subtab, .nav-feature-subtab, .feature-tab')
    .forEach(b => b.classList.remove('active'));
  const btn = document.querySelector('.nav-feature-subtab[data-feature="overview"]');
  if (btn) {
    btn.classList.add('active');
    _openNavGroupChain(btn);
  }
  await showOverviewView();
}

export async function switchFeature(feature) {
  if (feature === 'gold') { return showGoldView(); }
  if (feature === 'us') { return showUsView(); }
  // 概览现在是左侧独立 tab（原来是 A股 scope 里的一颗胶囊）
  if (feature === 'overview') { return showOverviewTab(); }
  stopGoldPolling();
  stopUsPolling();
  stopOverviewPolling();
  stopAgentPolling();
  stopTasksPolling();
  // 切离数据中心时停止盘点轮询（懒加载模块，动态引入）
  if (feature !== 'datacenter' && State.currentView === 'datacenter') {
    import('./data_center.js').then(m => m.stopDataCenterPolling());
  }
  State.currentView = feature;

  // 清除时必须把 .feature-tab 一起算进来：它和 .nav-feature-subtab 是同一层级的
  // 「当前页」指示器，只是有子菜单的 feature 用 subTab 亮、没子菜单的用 feature-tab
  // 自己亮。原来只清 subtab，导致点过的 feature-tab 永远留着 active ——
  // 连点 AI决策/数据中心/定时任务/管理 之后，侧栏会同时亮起五块蓝底。
  document.querySelectorAll('.nav-tab, .nav-market-subtab, .nav-feature-subtab, .feature-tab')
    .forEach(b => b.classList.remove('active'));
  const subBtn = document.querySelector(`.nav-feature-subtab[data-feature="${feature}"]`);
  if (subBtn) {
    subBtn.classList.add('active');
    _openNavGroupChain(subBtn);
  } else {
    const featBtn = document.querySelector(`.feature-tab[data-feature="${feature}"]`);
    if (featBtn) {
      featBtn.classList.add('active');
      featBtn.closest('.sb-group')?.classList.add('open');
    }
  }

  showView(feature);

  if (feature === 'positions') {
    await loadPositions();
    renderPositionsView();
    loadHoldingCalendar();
  }
  if (feature === 'knowledge') {
    await loadKnowledge();
    renderKnowledgeList();
  }
  if (feature === 'watchlist') {
    await renderWatchlistView();
  }
  if (feature === 'strategies') {
    refreshStrategies();
  }
  if (feature === 'sim') {
    refreshSim();
  }
  if (feature === 'admin') {
    await loadAlertLog();
    renderAlertLog();
    // 运行状态（API 调用统计 / 快照状态，原侧栏徽标移入管理页）
    refreshApiStats();
    _refreshSnapshotStatus();
  }
  if (feature === 'news') {
    loadNews();
  }
  if (feature === 'newsdata') {
    loadNews('data');
  }
  if (feature === 'backtest') {
    import('./backtest.js').then(m => m.initBacktestView());
  }
  if (feature === 'qmt') {
    import('./qmt.js').then(m => m.initQmtView());
  }
  if (feature === 'qmtlive') {
    import('./limit_up_predictor.js').then(m => m.initQmtLiveView());
  }
  if (feature === 'qmtsim') {
    import('./qmt.js').then(m => m.initQmtSimView());
  }
  if (feature === 'qmtaccount') {
    import('./qmt.js').then(m => m.initQmtAccountView());
    import('./fx.js').then(m => m.initFxView());
  }
  // 星财富三个子页：持仓 / 自选 / 仿真（模块内自带 5s 节流，不轮询）
  if (feature === 'fxpos') {
    import('./fx_views.js').then(m => m.initFxPosView());
  }
  if (feature === 'fxwatch') {
    import('./fx_views.js').then(m => m.initFxWatchView());
  }
  if (feature === 'fxsim') {
    import('./fx_views.js').then(m => m.initFxSimView());
  }
  if (feature === 'fxprofit') {
    import('./fx_views.js').then(m => m.initFxProfitView());
  }
  if (feature === 'emt') {
    import('./emt.js').then(m => m.initEmtView());
  }
  if (feature === 'emwatch') {
    import('./em.js?v=' + MOD_VER).then(m => m.initEmWatchView());
  }
  if (feature === 'empos') {
    import('./em.js?v=' + MOD_VER).then(m => m.initEmPosView());
  }
  if (feature === 'emprofit') {
    import('./em.js?v=' + MOD_VER).then(m => m.initEmProfitView());
  }
  if (feature === 'paper') {
    import('./paper.js').then(m => m.initPaperView());
  }
  if (feature === 'picker') {
    import('./stock_picker.js').then(m => m.initPickerView());
  }
  if (feature === 'predictor') {
    import('./limit_up_predictor.js').then(m => m.initPredictorView());
  }
  if (feature === 'optimizer') {
    import('./strategy_optimizer.js').then(m => m.initOptimizerView());
  }
  if (feature === 'datacenter') {
    import('./data_center.js').then(m => m.initDataCenterView());
  }
  if (feature === 'tasks') {
    initTasksView();
  }
  if (feature === 'agent') {
    initAgentAnalysisView();
  }
  if (feature === 'tsp') {
    import('./tsp.js').then(m => m.initTspView());
  }
}

export async function showGoldView() {
  State.currentMarket = '黄金';
  State.currentView = 'gold';
  syncMarketNavActive('黄金');
  const toolbar = document.getElementById('market-toolbar');
  if (toolbar) toolbar.style.display = 'none';
  const featBar = document.getElementById('market-features');
  if (featBar) featBar.style.display = 'none';
  closeFeaturePanel();
  showView('gold');
  await initGoldView();
}

export async function showUsView() {
  State.currentMarket = '美股';
  State.currentView = 'us';
  syncMarketNavActive('美股');
  const toolbar = document.getElementById('market-toolbar');
  if (toolbar) toolbar.style.display = 'none';
  const featBar = document.getElementById('market-features');
  if (featBar) featBar.style.display = 'none';
  closeFeaturePanel();
  showView('us');
  await initUsView();
}

export function showView(name) {
  const views = {
    gold: 'view-gold',
    us: 'view-us',
    market: 'view-market', overview: 'view-overview', detail: 'view-detail',
    positions: 'view-positions', knowledge: 'view-knowledge',
    watchlist: 'view-watchlist', admin: 'view-admin',
    strategies: 'view-strategies', sim: 'view-sim', news: 'view-news', newsdata: 'view-newsdata',
    backtest: 'view-backtest', qmt: 'view-qmt', paper: 'view-paper', emt: 'view-emt',
    picker: 'view-picker', predictor: 'view-predictor', optimizer: 'view-optimizer',
    qmtlive: 'view-qmtlive', qmtaccount: 'view-qmtaccount', qmtsim: 'view-qmtsim',
    emwatch: 'view-emwatch', empos: 'view-empos', emprofit: 'view-emprofit',
    datacenter: 'view-datacenter', agent: 'view-agent', tasks: 'view-tasks', tsp: 'view-tsp',
    fxpos: 'view-fxpos', fxwatch: 'view-fxwatch', fxsim: 'view-fxsim',
    fxprofit: 'view-fxprofit',
  };
  for (const [k, id] of Object.entries(views)) {
    const el = document.getElementById(id);
    if (el) el.style.display = (k === name) ? '' : 'none';
  }
  // 进度条只认「当前视图」：ui-kit 的 pageHasData() 读 body.dataset.uiMain。
  // 不限定的话会把概览页的 .ov-market 卡片（切走的瞬间还在显示）算成「画面已有数据」，
  // 刚露头的加载条立刻被撤掉 —— A股 空表干等好几秒却看不到条，2026-11-20 用户反馈。
  const _vid = views[name];
  if (_vid) document.body.dataset.uiMain = '#' + _vid;
  // 行情头部（指数栏 / A股 scope 胶囊 / 功能子tab）：仅行情相关视图显示
  // 顶部市场胶囊栏（A股/美股/黄金/…/数据/资讯）已下线，入口全部收进左侧「行情」组
  const MARKET_HEADER_VIEWS = ['market', 'overview', 'gold', 'us', 'detail', 'newsdata', 'news'];
  const inMarketHeader = MARKET_HEADER_VIEWS.includes(name);
  const indexBar = document.getElementById('index-bar');
  // 概览页自带三地指数卡片，顶部指数栏不再重复展示
  if (indexBar) indexBar.style.display = (!inMarketHeader || name === 'overview') ? 'none' : '';
  // A股 scope 胶囊（全量/东财自选/自选/红利股）仅在该行情视图下显示；
  // 概览已是左侧独立 tab，不再属于 A股 scope，所以这里只认 'market'
  const inAStockScopeView = name === 'market' && State.currentMarket === 'A股';
  const scopeTabs = document.getElementById('top-scope-tabs');
  if (scopeTabs) scopeTabs.style.display = inAStockScopeView ? 'flex' : 'none';
  // 功能子Tab（涨停板/热门板块/明日推荐/板块气泡）：仅 A股 行情视图显示
  const featBar = document.getElementById('market-features');
  if (featBar) featBar.style.display = inAStockScopeView ? '' : 'none';
}

export function showDetailView(symbol, name) {
  // 记录进入详情前的来源视图（detail 自身除外），供"返回"按钮回到上次点击的页面
  if (State.currentView && State.currentView !== 'detail') {
    State.previousView = State.currentView;
  }
  State.currentView = 'detail';
  showView('detail');
  document.getElementById('detail-name').textContent = name || symbol;
  document.getElementById('detail-symbol').textContent = symbol;
  State.klineDays = 90;
  State.klineMode = 'daily';
  document.querySelectorAll('#kline-range .kline-range-btn').forEach(btn => {
    btn.classList.toggle('active',
      (btn.dataset.mode || 'daily') === 'daily' && Number(btn.dataset.days) === 90);
  });
  loadAndShowKline(symbol, name, 90, 'daily');
  // 通知个股 AI 复盘面板换标的（用事件解耦，避免 nav ⇄ stock_ai 循环依赖）
  // 贵金属（hf_/nf_）没有 A股 那套财报/资金面，AI 复盘拿不到上下文只会瞎答 -> 不派发，
  // 顺手把上一次个股留下的面板收起来（持仓占位 class 也要摘，否则图会窄一截）
  const _s = String(symbol || '');
  // 贵金属（hf_/nf_）、京东积存金（Au9999）、金银比（RATIO）都没有 A股 那套财报/资金面，
  // AI 复盘拿不到上下文只会瞎答 -> 不派发，顺手把上一次个股留下的面板收起来
  if (!/^(hf_|nf_)/.test(_s) && _s !== 'Au9999' && _s !== 'jd' && _s !== 'RATIO'
      && !/-jcj$/.test(_s)) {
    const aiBtn0 = document.getElementById('stock-ai-btn');
    if (aiBtn0) aiBtn0.style.display = '';
    window.dispatchEvent(new CustomEvent('stock-detail', { detail: { symbol, name } }));
  } else {
    const ai = document.getElementById('stock-ai-panel');
    if (ai) { ai.style.display = 'none'; ai.innerHTML = ''; }
    const aiBtn = document.getElementById('stock-ai-btn');
    if (aiBtn) aiBtn.style.display = 'none';   // 贵金属/积存金没有成交流水可复盘
    const cp = document.getElementById('chart-panel');
    if (cp && cp.classList.contains('sa-open')) {
      cp.classList.remove('sa-open');
      if (State.klineChart) setTimeout(() => State.klineChart.resize(), 40);
    }
  }
}

export function closeDetailView() {
  State.selectedSymbol = null;
  if (State.klineChart) { State.klineChart.dispose(); State.klineChart = null; }
  const sp = document.getElementById('signal-panel');
  if (sp) { sp.style.display = 'none'; sp.innerHTML = ''; }
  // 返回到进入详情前的来源视图；若无记录则回退到行情
  const prev = State.previousView;
  State.previousView = null;
  if (prev === 'market') {
    // 行情视图内部还有 概览/全量/自选/东财自选 四种 scope，必须走 switchMarket 才会
    // 按 State.aStockScope 还原（switchFeature('market') 只会 showView('market')，
    // 从「A股-概览」点进持仓详情后返回会掉到空的行情表，实测过）
    switchMarket(State.currentMarket || 'A股');
  } else if (prev && prev !== 'detail') {
    switchFeature(prev);
  } else {
    switchMarket(State.currentMarket || 'A股');
  }
}

export function showIndexDetail(symbol, name) {
  State.currentView = 'detail';
  showView('detail');
  document.getElementById('detail-name').textContent = name;
  document.getElementById('detail-symbol').textContent = symbol;
  // hide signal panel — indices have no RSI/MACD context
  const sp = document.getElementById('signal-panel');
  if (sp) sp.style.display = 'none';
  State.klineDays = 90;
  State.klineMode = 'daily';
  document.querySelectorAll('#kline-range .kline-range-btn').forEach(btn => {
    btn.classList.toggle('active',
      (btn.dataset.mode || 'daily') === 'daily' && Number(btn.dataset.days) === 90);
  });
  loadAndShowKline(symbol, name, 90, 'daily');
}

export async function switchAStockScope(scope) {
  // 概览已提升为左侧独立 tab（switchFeature('overview')），不再是 A股 scope
  if (!['watchlist', 'all', 'emwatch', 'dividend', 'limit_up', 'hot_sector', 'recommend'].includes(scope)) return;
  if (State.aStockScope === scope) {
    // 再点一次当前 tab：涨停板当刷新处理（服务端 60s 缓存，重拉很便宜）；
    // 其它 scope 保持原行为，别一误触就重拉几千只行情
    if (scope === 'limit_up') showLimitUpPage(true);
    else if (scope === 'hot_sector') showHotSectorPage(true);
    else if (scope === 'recommend') showRecommendPage(true);
    return;
  }
  State.aStockScope = scope;
  State.aStockPage = 1;
  // 离开热门板块时清掉「下钻到某个板块成分股」的状态：下次进来该看到板块榜
  if (scope !== 'hot_sector') resetHotSectorDrill();
  State.searchQuery = '';
  const searchEl = document.getElementById('market-search');
  if (searchEl) searchEl.value = '';
  updateSearchClearBtn();
  updateAStockSubtabs();
  if (scope === 'limit_up') {
    // 今日涨停板：独立整页表格，但和 A 股行情表共用上面那根工具栏（搜索框 / 计数 /
    // 精简·标准·专业）。以前这里把工具栏整个藏掉，用户看到的就是「没有搜索框的另一个表」。
    stopOverviewPolling();
    closeFeaturePanel();
    _setDivPanel(false);
    _setLuPanel(true);
    showView('market');
    const tb = document.getElementById('market-toolbar');
    if (tb) tb.style.display = '';
    // 计数行不写「· 加载中…」：面板中线已有扫动条，同框两条提示（2026-11-20）
    await showLimitUpPage();
    return;
  }
  _setLuPanel(false);
  if (scope === 'dividend') {
    // 红利股是独立面板（列跟行情表完全不同），不走 loadQuotes。
    // 面板放在 #view-market 里，所以仍要 showView('market') 让视图可见。
    stopOverviewPolling();
    closeFeaturePanel();
    showView('market');
    _setDivPanel(true);
    const tb = document.getElementById('market-toolbar');
    if (tb) tb.style.display = '';       // 搜索框同样保留：红利股也要能搜
    const cnt = document.getElementById('market-count');
    if (cnt) { cnt.dataset.loadingText = ''; cnt.textContent = '红利股 · 正在筛选…'; }
    const mod = await import('./dividend.js');
    await mod.showDividend();
    return;
  }
  if (scope === 'hot_sector' || scope === 'recommend') {
    // 热门板块 / 明日推荐：和涨停板一样是整页 scope（不再开 #feature-panel 浮层），
    // 共用工具栏的搜索 / 计数 / 档位，四个整页面板互斥。
    stopOverviewPolling();
    closeFeaturePanel();
    showView('market');
    _setPagePanel(scope === 'hot_sector' ? 'hs' : 'rec');
    // closeFeaturePanel() 会把所有 .feat-btn 的 active 抹掉，而 updateAStockSubtabs()
    // 在分支之前就跑完了 → 这里补一次，进来时按钮才是亮的
    updateAStockSubtabs();
    const tb = document.getElementById('market-toolbar');
    if (tb) tb.style.display = '';
    if (scope === 'hot_sector') await showHotSectorPage();
    else await showRecommendPage();
    return;
  }
  _setDivPanel(false);
  const countEl = document.getElementById('market-count');
  if (countEl) {
    /* 行情表没有面板级扫动条，加载反馈全靠 ui-kit 那条居中进度条。
       打上 data-loading-text：条在转时这行字自动藏起来，条不露面时它照常显示。 */
    countEl.dataset.loadingText = '';
    countEl.textContent = scope === 'all' ? '正在加载全量股票...'
      : (scope === 'emwatch' ? '正在读取东财自选...' : '正在加载自选股...');
  }
  stopOverviewPolling();
  showView('market');
  const toolbar = document.getElementById('market-toolbar');
  if (toolbar) toolbar.style.display = '';
  if (scope === 'all') {
    await loadAllAStocksIfNeeded();
    await loadQuotes('A股', { scope: 'all', page: 1, pageSize: State.aStockPageSize });
  } else if (scope === 'emwatch') {
    await loadEmWatchStocks();
    await loadQuotes('A股', { scope: 'emwatch', page: 1, pageSize: State.aStockPageSize });
  } else {
    await loadWatchlistStocks();
    await loadQuotes('A股', { scope: 'watchlist' });
  }
  renderQuoteTable();
}

/** 红利面板与行情表（实时卡片/列表）互斥显示，避免两套内容叠在一起。
 *  用 view 上的 .div-mode 类 + CSS !important，而不是改行内 style：
 *  renderQuoteTable() 每次都会重设 #stock-grid / #stock-table-wrap 的 display，
 *  行内样式会被它改回去（实测过：面板只有 390px 高，上面压着 404px 的空卡片网格）。 */
/** 四个「整页表格」面板 —— 同一时刻只许一个（用户要求「同时只展示 1 个 tab」）。
 *  以前 lu/div 各自 `if (on) 关掉对方`，加第三、第四个就要两两配对，必然漏。 */
const _PAGE_PANELS = [
  { kind: 'lu', mode: 'lu-mode', id: 'limitup-panel' },
  { kind: 'div', mode: 'div-mode', id: 'dividend-panel' },
  { kind: 'hs', mode: 'hs-mode', id: 'hotsector-panel' },
  { kind: 'rec', mode: 'rec-mode', id: 'recommend-panel' },
];

/** kind: 'lu' | 'div' | 'hs' | 'rec' | null（null = 全部收起，回行情表） */
function _setPagePanel(kind) {
  const view = document.getElementById('view-market');
  _PAGE_PANELS.forEach(p => {
    const on = p.kind === kind;
    const el = document.getElementById(p.id);
    if (el) el.style.display = on ? '' : 'none';
    if (view) view.classList.toggle(p.mode, on);
  });
}

function _setDivPanel(on) { _setPagePanel(on ? 'div' : null); }

/** 涨停板整页面板：与其它三个面板/行情表互斥（同一套 .xxx-mode 类 + CSS !important）。 */
function _setLuPanel(on) { _setPagePanel(on ? 'lu' : null); }

export async function changeAStockPage(delta) {
  if (State.aStockScope !== 'all' && State.aStockScope !== 'emwatch') return;
  const totalPages = Math.max(1, Math.ceil((State.aStockTotal || State.stockList.length) / State.aStockPageSize));
  const nextPage = Math.min(Math.max(1, State.aStockPage + delta), totalPages);
  if (nextPage === State.aStockPage) return;
  State.aStockPage = nextPage;
  await loadQuotes('A股', { scope: State.aStockScope, page: nextPage, pageSize: State.aStockPageSize });
  renderQuoteTable();
}

export function doMarketSearch() {
  const searchEl = document.getElementById('market-search');
  if (searchEl) State.searchQuery = searchEl.value;
  // 东财自选就在自己那份列表里搜（889 只，够用）；别把搜索池换成全市场
  if (State.searchQuery.trim() && State.aStockScope !== 'emwatch') _ensureAllStocksLoaded();
  renderQuoteTable();
  updateSearchClearBtn();
  // 涨停板 / 红利股 也用这根搜索框（它们的表自己重画）
  _fireSearchHooks();
}

/** 工具栏的搜索/清除会同时作用于当前 tab：涨停板、红利股各注册一个钩子。 */
function _fireSearchHooks() {
  if (Array.isArray(window.__wbSearchHooks)) {
    window.__wbSearchHooks.forEach(fn => { try { fn(); } catch (_) {} });
  }
}
window.__wbSearchHooks = window.__wbSearchHooks || [];

// If searching, always search across the full stock list.
// Loads once and caches in State.allStockList.
async function _ensureAllStocksLoaded() {
  if (State.allStockListLoaded && State.allStockList.length > 0) {
    // Already loaded — if not currently in 'all' scope, use allStockList as the search pool
    if (State.aStockScope !== 'all') {
      State.stockList = State.allStockList.slice();
    }
    return;
  }
  await loadAllAStocksIfNeeded();
  // After loading, re-render with the new data
  renderQuoteTable();
  updateSearchClearBtn();
}

export function clearMarketSearch() {
  const searchEl = document.getElementById('market-search');
  if (searchEl) searchEl.value = '';
  State.searchQuery = '';
  // Restore to watchlist view if we were in watchlist scope
  if (State.aStockScope === 'watchlist') {
    loadWatchlistStocks().then(() => renderQuoteTable());
  } else if (State.aStockScope === 'emwatch') {
    loadEmWatchStocks().then(() => renderQuoteTable());
  }
  renderQuoteTable();
  updateSearchClearBtn();
  _fireSearchHooks();
}

export async function loadSingleQuoteAndShow(symbol) {
  const { loadSingleQuote } = await import('./data.js');
  const { showToast } = await import('./utils.js');
  const q = await loadSingleQuote(symbol);
  if (q) {
    const exists = State.stockList.find(s => s.symbol === symbol);
    if (!exists) State.stockList.push({ symbol: q.symbol, name: q.name });
    renderQuoteTable();
    loadAndShowKline(symbol, q.name);
  } else {
    showToast(`代码 ${symbol} 获取失败，请确认是否为A股代码`, 'error');
  }
}
