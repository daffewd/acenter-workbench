'use strict';
import { State } from './state.js';
import { apiGet } from './api.js';

export async function loadIndices() {
  try {
    State.indices = await apiGet('/api/indices');
  } catch (e) {
    console.error('loadIndices error:', e);
    State.indices = [];
  }
}

// 行情请求序号：点表头排序 / 切板块 / 翻页都会重拉，慢的那个响应不能盖掉新的
// （实测过：按涨幅升序点完再切创业板，升序的响应后到，把创业板的数据整个顶掉）
let _quoteSeq = 0;

export async function loadQuotes(market, options = {}) {
  const mySeq = ++_quoteSeq;
  const append = !!options.append;         // 无限滚动：把新一页接在后面，而不是替换
  try {
    let url = `/api/quotes?market=${encodeURIComponent(market)}`;
    if (market === 'A股') {
      const scope = options.scope || State.aStockScope || 'watchlist';
      const page = options.page || State.aStockPage || 1;
      const pageSize = options.pageSize || State.aStockPageSize || 50;
      url += `&scope=${encodeURIComponent(scope)}&page=${page}&page_size=${pageSize}`;
      // 全量走服务端排序（新浪排行通道）：只有 scope=all 认这几个参数
      if (scope === 'all') {
        url += `&sort=${encodeURIComponent(State.aStockSort || '')}`
             + `&order=${encodeURIComponent(State.aStockOrder || 'desc')}`
             + `&board=${encodeURIComponent(State.aStockBoard || 'all')}`;
      }
    }
    const data = await apiGet(url);
    if (mySeq !== _quoteSeq) return;      // 已被更新的请求取代，丢弃
    let items = Array.isArray(data) ? data : (data.items || []);
    if (append) {
      // 翻页接续：按代码去重，避免两次请求边界重叠出现重复行
      const seen = new Set((State.quotes[market] || []).map(q => q.symbol));
      items = (State.quotes[market] || []).concat(items.filter(q => !seen.has(q.symbol)));
    }
    State.quotes[market] = items;
    if (market === 'A股' && data && !Array.isArray(data)) {
      State.aStockTotal = data.total || items.length;
      State.aStockPage = data.page || State.aStockPage;
      State.aStockPageSize = data.page_size || State.aStockPageSize;
    }
    for (const q of items) {
      State.stockData[q.symbol] = q;
    }
    // 东财自选/自选列表只有代码，行情回来了顺手补名字（搜索、懒加载卡片要用）
    if (State.stockList.length) {
      const byName = {};
      for (const q of items) if (q.name) byName[q.symbol] = q.name;
      for (const s of State.stockList) {
        if (!s.name && byName[s.symbol]) s.name = byName[s.symbol];
      }
    }
    State.backendOnline = true;
    State.quotesOk = true;
    // 记录后端行情时间戳（用于前端"实时/延迟"状态判断）
    const ts = (!Array.isArray(data) && data && data.ts) ? data.ts : Math.floor(Date.now() / 1000);
    State.quotesTs = ts;
  } catch (e) {
    if (mySeq !== _quoteSeq) return;
    console.error('loadQuotes error:', e);
    State.quotes[market] = [];
    State.backendOnline = false;
    State.quotesOk = false;
  }
}

const KLINE_CACHE_TTL = 60 * 1000;

export async function loadKline(symbol, days = 30) {
  const key = `${symbol}_${days}`;
  const cached = State.klineCache[key];
  if (cached && (Date.now() - cached.ts) < KLINE_CACHE_TTL) return cached.data;
  try {
    const data = await apiGet(`/api/kline?symbol=${symbol}&days=${days}`);
    State.klineCache[key] = { data: data || [], ts: Date.now() };
    return State.klineCache[key].data;
  } catch (e) {
    console.error('loadKline error:', e);
    return [];
  }
}

/** 批量日线：卡片墙一屏 30~50 只，逐只打 /api/kline 会变成几十次上游请求。
 *  这里一次请求取一整屏，结果写回同一个 klineCache，之后 loadKline() 直接命中缓存。
 *  返回真正拿到数据的代码集合（失败的代码不写缓存，留给 loadKline 单独兜底）。 */
export async function loadKlineBatch(codes, days = 30) {
  const todo = (codes || []).filter(c => {
    if (!c) return false;
    const hit = State.klineCache[`${c}_${days}`];
    return !hit || (Date.now() - hit.ts) >= KLINE_CACHE_TTL;
  });
  if (!todo.length) return new Set();
  const got = new Set();
  try {
    const d = await apiGet(`/api/kline/bars?codes=${todo.join(',')}&days=${days}`);
    const ts = Date.now();
    for (const c of todo) {
      const bars = d && d[c];
      if (Array.isArray(bars) && bars.length) {
        State.klineCache[`${c}_${days}`] = { data: bars, ts };
        got.add(c);
      }
    }
  } catch (e) {
    console.error('loadKlineBatch error:', e);
  }
  return got;
}

export async function loadPositions() {
  try {
    State.positions = await apiGet('/api/holdings');
  } catch (e) {
    console.error('loadPositions error:', e);
    State.positions = null;
  }
}

export async function loadTransactions() {
  try {
    State.transactions = await apiGet('/api/transactions') || [];
  } catch (e) {
    console.error('loadTransactions error:', e);
    State.transactions = [];
  }
}

export async function loadKnowledge(q = '') {
  try {
    State.knowledge = await apiGet(`/api/knowledge?q=${encodeURIComponent(q)}`) || [];
  } catch (e) {
    console.error('loadKnowledge error:', e);
    State.knowledge = [];
  }
}

export async function loadAlertLog() {
  try {
    State.alertLog = await apiGet('/api/admin/alert_log') || [];
  } catch (e) {
    console.error('loadAlertLog error:', e);
    State.alertLog = [];
  }
}

export async function loadStockList(market) {
  try {
    State.stockList = await apiGet(`/api/stocklist?market=${encodeURIComponent(market)}`) || [];
  } catch (e) {
    console.error('loadStockList error:', e);
    State.stockList = [];
  }
  if (market === 'A股') {
    try {
      const wl = await apiGet('/api/watchlist');
      const aStocks = wl.filter(w => w.market === 'A股');
      State.watchCodes = aStocks.map(w => w.symbol);
      const existing = new Set(State.stockList.map(s => s.symbol));
      for (const w of aStocks) {
        if (!existing.has(w.symbol)) {
          State.stockList.push({ symbol: w.symbol, name: w.name });
          existing.add(w.symbol);
        }
      }
    } catch (e) { /* ignore */ }
  }
}

export async function loadWatchlistStocks() {
  try {
    const wl = await apiGet('/api/watchlist');
    State.stockList = (wl || [])
      .filter(w => w.market === 'A股')
      .map(w => ({ symbol: w.symbol, name: w.name }));
    State.watchCodes = State.stockList.map(s => s.symbol);
  } catch (e) {
    console.error('loadWatchlistStocks error:', e);
    State.stockList = [];
    State.watchCodes = [];
  }
}

// 东财自选（客户端账号下那份，A 股部分）：只取代码，名称/行情由 loadQuotes 补
export async function loadEmWatchStocks() {
  try {
    const d = await apiGet('/api/em/watchlist/codes');
    State.stockList = ((d && d.codes) || []).map(c => ({ symbol: c, name: '' }));
    State.emWatchTotal = (d && d.total) || State.stockList.length;
  } catch (e) {
    console.error('loadEmWatchStocks error:', e);
    State.stockList = [];
    State.emWatchTotal = 0;
  }
}

export async function loadAllAStocksIfNeeded() {
  if (!State.allStockListLoaded || State.allStockList.length === 0) {
    await loadStockList('A股');
    State.allStockList = State.stockList.slice();
    State.allStockListLoaded = true;
  } else {
    State.stockList = State.allStockList.slice();
  }
}

export async function loadSingleQuote(symbol) {
  try {
    const data = await apiGet(`/api/quote/single?symbol=${symbol}`);
    State.stockData[symbol] = data;
    return data;
  } catch (e) {
    console.error('loadSingleQuote error:', e);
    return null;
  }
}

/**
 * 按代码补一小批「整行」行情（搜索结果专用）。
 *
 * 场景：全量 A 股 5579 只只加载了前 50 行，行情在 State.stockData 里；
 * 搜 600519 时命中项没有行情，表格会渲染出一行只有代码+名称、价格全是「—」。
 * 这里走 /api/quotes?scope=codes，后端复用 fetch_quote_rows —— 字段和表格一行完全一致
 * （不同于 /api/quote/single，那个只有价/涨跌/开高低/量，成交额换手PE市值全是缺的）。
 *
 * @param {string[]} codes 6 位 A 股代码
 * @returns {Promise<number>} 成功补到的行数
 */
export async function loadQuotesByCodes(codes) {
  const list = (codes || []).map(c => String(c || '').trim())
    .filter(c => /^\d{6}$/.test(c));
  if (!list.length) return 0;
  try {
    const data = await apiGet(`/api/quotes?market=${encodeURIComponent('A股')}`
      + `&scope=codes&codes=${list.join(',')}`);
    const items = (data && data.items) || [];
    let ok = 0;
    for (const q of items) {
      if (!q || !q.symbol) continue;
      State.stockData[q.symbol] = q;
      if (q.price) ok++;
    }
    return ok;
  } catch (e) {
    console.error('loadQuotesByCodes error:', e);
    return 0;
  }
}

/**
 * 近 N 个交易日涨幅：只按传入的代码算，后端 16 路并发拉日 K + 当日缓存。
 * 后端单次最多 120 个代码，这里按 100 一批串行发，避免滚动加载几千行时后面全成「—」。
 * 全市场算不起，所以这列只支持页内排序 —— 表头标「页内」。
 */
export async function loadRange7(codes, days = 7) {
  const fresh = (codes || []).filter(c => c && State.range7[c] === undefined);
  if (!fresh.length) return State.range7;
  for (let i = 0; i < fresh.length; i += 100) {
    const batch = fresh.slice(i, i + 100);
    try {
      const d = await apiGet(`/api/quotes/range?codes=${batch.join(',')}&days=${days}`);
      if (d) Object.assign(State.range7, d);
    } catch (e) {
      /* 这批失败就留空，下面统一记 null 免得反复重试 */
    }
    // 服务端没回的（新股/停牌/拉不到）记 null，前端显示「—」
    batch.forEach(c => { if (State.range7[c] === undefined) State.range7[c] = null; });
  }
  return State.range7;
}

/**
 * 批量取行业 / 板块 / 地域（东财数据中心，服务端缓存一周）。
 *
 * 「板块」列走代码前缀就够了，但用户自选里常混 ETF、且部分口径要「行业」——
 * 这些只有东财的 F10 基础资料里有（EM2016 三级行业 + SECURITY_TYPE + PROVINCE）。
 * 一次最多 200 个代码，前端按 200 一批发，结果并进 State.sectors。
 *
 * @param {string[]} codes 证券代码
 * @returns {Promise<Object>} State.sectors
 */
export async function loadSectors(codes) {
  const fresh = (codes || []).filter(c => c && State.sectors[c] === undefined);
  if (!fresh.length) return State.sectors;
  for (let i = 0; i < fresh.length; i += 200) {
    const batch = fresh.slice(i, i + 200);
    try {
      const d = await apiGet(`/api/quotes/sectors?codes=${batch.join(',')}`);
      if (d) Object.assign(State.sectors, d);
    } catch (e) {
      /* 这批失败就留空 */
    }
    // 东财没有的（ETF/基金/B股）记 null，免得滚动时反复重试
    batch.forEach(c => { if (State.sectors[c] === undefined) State.sectors[c] = null; });
  }
  return State.sectors;
}

export async function loadWatchlist() {
  try {
    return await apiGet('/api/watchlist');
  } catch (e) {
    return [];
  }
}
