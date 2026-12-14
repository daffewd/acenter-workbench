/**
 * app.js — thin entry point
 * Imports all modules and exposes functions globally for inline onclick handlers in index.html.
 */
'use strict';

// 智能轮询垫片：必须是第一个 import —— 保证在 nav.js 等任何业务模块创建定时器之前，
// 就完成对 setInterval 的托管。效果：页面不可见即暂停、长时间无操作自动降频，消除跨夜空转。
// 自检：控制台执行 window.__smartIntervalStats()
import './modules/smart_interval.js';

import { init, updateBackendStatus, showView, showDetailView, closeDetailView,
         showIndexDetail,
         switchMarket, switchFeature, switchAStockScope, changeAStockPage,
         doMarketSearch, clearMarketSearch, loadSingleQuoteAndShow } from './modules/nav.js';

import { fmt, fmtVol, showToast } from './modules/utils.js';

import { renderIndexBar, renderQuoteTable, toggleStockView, setStockViewMode, setStockTableTier, setStockBoard, addToWatchlist } from './modules/market.js';

import { renderPositionsView, submitHolding, editHolding, removeHolding,
         saveCash, batchSubmitHoldings, exportHoldings,
         loadHoldingCalendar, renderHoldingCalendar, posCalPrev, posCalNext, showCalDay } from './modules/positions.js';

import { renderKnowledgeList, doSearch, resetSearch } from './modules/knowledge.js';

import { renderAlertLog, saveAlertConfig, saveEmailConfig, refreshAlertLog,
         manualRefresh, saveTodaySnapshot, backupDb,
         refreshApiStats, renderWatchlistView, addWatchItem, removeWatchItem,
         calcSharpe, refreshScheduleStatus, toggleSchedule, runScheduleNow,
         wlSearch, wlMarketChange } from './modules/admin.js';

import { toggleFeaturePanel, closeFeaturePanel, switchRecTab, runRecommendation, refreshSectorBubbles, initSectorBubbles, refreshLimitUp } from './modules/features.js';

import { refreshSim, switchSimTab, renderSim, renderSimEquity, resetSim, selectSimStrategy } from './modules/sim.js';

import { refreshStrategies, renderStrategiesList, showStrategyDetail, closeStrategyDetail,
         runStrategyRecommendation, setCurrentStrategy,
         refreshQfqData, showQfqStatus, pauseQfqData, hideQfqProgress,
         runBacktest, openBacktestModal, closeBacktestModal,
         downloadBacktestSnapshot, fetchSelectedDateSnapshot, switchBtMode,
         openBtDatePopover, btCalPrev, btCalNext, btCalJumpToFirst, _btCalSelect,
         fetchTodaySnapshot, runHistoricalBacktest, renderBacktestResult, backtestFillIncomplete,
         getLastMonthDate, getTodayDate } from './modules/strategies.js';

import { loadNews, switchNewsRegion } from './modules/news.js';
import { initGoldView, stopGoldPolling, refreshGold, setPreciousMetal } from './modules/gold.js';
import { initAgentAnalysisView, startAgentAnalysis, stopAgentPolling } from './modules/agent_analysis.js';
import { initTasksView, runTaskJob, toggleTaskJob, repairTasksData, cancelTasksRepair, stopTasksPolling, saveTaskSettings } from './modules/tasks.js';

import { initBacktestView, setBacktestMode, addCondition, _btUpdCond, _btDelCond,
         runScreenerBacktest, runTimingBacktest, previewScreener } from './modules/backtest.js';

import { initTheme, initHotkeys } from './modules/ui.js';
import { initStockAi } from './modules/stock_ai.js';

// Expose everything globally for inline onclick handlers
Object.assign(window, {
  // nav
  init, showView, showDetailView, closeDetailView, showIndexDetail, switchMarket, switchFeature,
  switchAStockScope, changeAStockPage, doMarketSearch, clearMarketSearch, loadSingleQuoteAndShow,
  // utils
  fmt, fmtVol, showToast,
  // market
  renderIndexBar, renderQuoteTable, toggleStockView, setStockViewMode, setStockTableTier,
  setStockBoard, addToWatchlist,
  // positions
  renderPositionsView, submitHolding, editHolding, removeHolding, saveCash,
  batchSubmitHoldings, exportHoldings, loadHoldingCalendar, renderHoldingCalendar,
  posCalPrev, posCalNext, showCalDay,
  // knowledge
  renderKnowledgeList, doSearch, resetSearch,
  // admin / watchlist / schedule
  renderAlertLog, saveAlertConfig, saveEmailConfig, refreshAlertLog,
  manualRefresh, saveTodaySnapshot, backupDb, refreshApiStats,
  renderWatchlistView, addWatchItem, removeWatchItem, calcSharpe,
  refreshScheduleStatus, toggleSchedule, runScheduleNow,
  wlSearch, wlMarketChange,
  // features panel
  toggleFeaturePanel, closeFeaturePanel, switchRecTab, runRecommendation, refreshSectorBubbles, initSectorBubbles,
  refreshLimitUp,
  // sim
  refreshSim, switchSimTab, renderSim, renderSimEquity, resetSim, selectSimStrategy,
  // strategies / QFQ / backtest
  refreshStrategies, renderStrategiesList, showStrategyDetail, closeStrategyDetail,
  runStrategyRecommendation, setCurrentStrategy,
  refreshQfqData, showQfqStatus, pauseQfqData, hideQfqProgress,
  runBacktest, openBacktestModal, closeBacktestModal,
  downloadBacktestSnapshot, fetchSelectedDateSnapshot, switchBtMode,
  openBtDatePopover, btCalPrev, btCalNext, btCalJumpToFirst, _btCalSelect,
  fetchTodaySnapshot, runHistoricalBacktest, renderBacktestResult, backtestFillIncomplete,
  getLastMonthDate, getTodayDate,
  // updateBackendStatus for polling module
  updateBackendStatus,
  // news / data
  loadNews, switchNewsRegion,
  // gold
  initGoldView, stopGoldPolling, refreshGold, setPreciousMetal,
  // agent
  initAgentAnalysisView, startAgentAnalysis, stopAgentPolling,
  // tasks
  initTasksView, runTaskJob, toggleTaskJob, repairTasksData, cancelTasksRepair, stopTasksPolling, saveTaskSettings,
  // backtest
  initBacktestView, setBacktestMode, addCondition, _btUpdCond, _btDelCond,
  runScreenerBacktest, runTimingBacktest, previewScreener,
});

document.addEventListener('DOMContentLoaded', () => {
  initTheme();
  initHotkeys();
  initStockAi();
  init();
  // 加载进度条：锚定到「当前可见的那张表」的正中心。
  // 默认它在视口正中 + 铺一块整屏白板，切 tab 时会把左边栏和 tab 行一起糊掉
  // （用户看到的「全部 tab 消失了」）。左边栏 / 工具条 / 表头一律不动。
  if (window.UIProgress && UIProgress.setAnchor) {
    UIProgress.setAnchor(() => {
      const vis = sel => {
        const e = document.querySelector(sel);
        if (!e || e.offsetParent === null) return null;
        const r = e.getBoundingClientRect();
        return r.width > 120 && r.height > 40 ? e : null;
      };
      return vis('#limitup-panel .table-wrap')
          || vis('#dividend-panel .table-wrap')
          || vis('#hotsector-panel .table-wrap')
          || vis('#recommend-panel .table-wrap')
          || vis('#stock-table-wrap')
          || vis('#stock-grid')
          || null;
    });
  }
});
