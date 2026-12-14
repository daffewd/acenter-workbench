'use strict';

export const State = {
  currentMarket: 'A股',
  currentView: 'market',
  previousView: null,   // 进入详情视图前的来源视图，供"返回"按钮回到上次点击的页面
  selectedSymbol: null,
  selectedName: null,
  quotes: {},
  indices: [],
  klineCache: {},
  stockList: [],
  allStockList: [],
  // 自选股代码集合。不能拿 stockList 判断「是否已加自选」——
  // 全量模式下 stockList 是 5000+ 只的全名单，会导致每张卡片都当成已加自选。
  watchCodes: [],
  stockData: {},
  searchQuery: '',
  // 概览已从 A股 scope 提升为左侧独立 tab；A股 scope 只剩 all/emwatch/dividend，
  // 默认落「全量 A 股」（原来默认 overview，那颗胶囊已删除）
  aStockScope: 'all',
  aStockPage: 1,
  aStockPageSize: 50,
  aStockTotal: 0,
  // 全市场排序（服务端做）：字段名 = 表格列 id，空串 = 新浪默认序（代码升序）
  // 2026-11-24：默认改成涨跌幅降序 —— 进 A股 先看涨得最猛的。
  // 原来默认代码升序，首屏永远是一串 000001 起的深市票，等于没排序。
  aStockSort: 'pct',
  aStockOrder: 'desc',
  aStockBoard: 'all',     // all / sh / sz / cyb / kcb / bj
  range7: {},             // code -> 近 7 日涨幅（后端当日缓存，前端只管展示）
  // code -> {ind, ind_full, board, region}（东财数据中心，服务端缓存一周）。
  // 「行业」列靠它填；ETF/基金没有行业，取不到就保持空，别编。
  sectors: {},
  allStockListLoaded: false,
  positions: [],
  transactions: [],
  knowledge: [],
  alertLog: [],
  tradeSide: 'buy',
  klineChart: null,
  assetChart: null,
  pollTimer: null,
  pollCount: 0,
  backendOnline: false,
  quotesTs: 0,        // 后端返回行情时的时间戳（unix 秒）
  quotesOk: false,    // 最近一次行情拉取是否成功
};

export const FeatureState = {
  open: false,
  tab: 'limit_up',
  currentStrategyId: 1,
  recTab: 'today',
  active: null,
  cache: { limit_up: null, hot_sectors: null, sector_bubbles: null, recommend: null },
  sector: {
    meta: null,
    category: 'all',
    sort: 'heat',
    limit: 80,
    items: [],
    selected: null,
    bubbleChart: null,
    treemapChart: null,
    // 板块气泡图前端参数级缓存：key = `${category}|${sort}|${limit}`，value = { data, ts }
    // TTL 3 小时；refreshSectorBubbles(force=true) 强制跳过
    aggregateCache: {},
    aggregateCacheTtl: 3 * 60 * 60 * 1000,
  },
};

export const StrategyState = {
  list: [],
  currentId: null,
  recs: [],
  currentStrategyId: 1,
};

export const SimState = { tab: 'compare', strategies: [], currentStrategy: 's1', strategyList: [] };
