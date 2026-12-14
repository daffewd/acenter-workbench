'use strict';

/**
 * 贵金属看板（2026-11-20 由「黄金」扩成「贵金属」）。
 *
 * 顶部按金属分 tab（黄金 / 白银 / 铂金 / 钯金），每个 tab 里四块数据：
 *   国际现货（伦敦金 / 伦敦银 / 国际铂钯）
 *   国际期货（COMEX 金 / 银，铂钯没有）
 *   国内期货（沪金 / 沪银 / 铂 / 钯 连续合约）
 *   国内现货（只有黄金有：京东积存金 Au9999）
 * 再往下是该金属的 A 股 ETF / LOF 与关联股票。
 *
 * 数据一次拉全（/api/gold/dashboard 返回 metals[]），切 tab 不再发请求。
 *
 * 2026-11-21：顶部摘要挪到页面最上面的公共指数栏（#index-bar，和 A股 / 美股 同一条），
 * 显示「国际金价 / 国内金价 / 汇率 / 金银比」四项。原来的
 * 「🏅 贵金属 + 隐含汇率 + 金银比」工具条整条撤掉 —— 那三项数字已经搬到指数栏，
 * 留在页内就是同一组数据出现两遍；工具条只剩「更新时间 + 刷新」，并到金属 tab 那一行。
 */

import { apiGet } from './api.js';
import { fmt, colorClass, pctStr } from './utils.js';

let _timer = null;
let _sparks = [];       // 当前 tab 所有卡片的迷你曲线实例
let _data = null;       // 最近一次接口返回
let _metal = 'gold';    // 当前 tab
let _shelled = false;   // 骨架是否已建（轮询时只重绘 body，避免 tab 闪一下）
let _seq = 0;           // 渲染序号：异步拉曲线的回调回来时靠它判断「还是不是这一屏」

/** 初始化贵金属看板并启动轮询。 */
export async function initGoldView() {
  // 顶部指数栏是公共的，进页面前它可能还留着上一个市场（A股 / 美股）的指数。
  // 先贴上贵金属的占位，免得先看到 1~2 秒别人的指数再跳成金价。
  const bar = document.getElementById('index-bar');
  if (bar && bar.dataset.owner !== 'gold') {
    bar.dataset.owner = 'gold';
    bar.innerHTML = '<div class="idx-item" style="color:var(--text3)">贵金属加载中…</div>';
  }
  await refreshGold();
  if (_timer) clearInterval(_timer);
  _timer = setInterval(refreshGold, 30000);   // 与后端 20s 缓存错开
}

/** 停止轮询（切走视图时调用）。 */
export function stopGoldPolling() {
  if (_timer) { clearInterval(_timer); _timer = null; }
  _disposeSparks();
}

function _disposeSparks() {
  _sparks.forEach(c => { try { c.dispose(); } catch (_) { /* 已销毁 */ } });
  _sparks = [];
}

/** 切金属 tab（inline onclick 用，已挂到 window）。 */
export function setPreciousMetal(key) {
  if (!key || key === _metal) return;
  _metal = key;
  _disposeSparks();
  _renderTabs();
  _renderBody();
}

/** 拉数据并渲染。 */
export async function refreshGold() {
  const el = document.getElementById('view-gold');
  if (!el || el.style.display === 'none') return;
  try {
    _data = await apiGet('/api/gold/dashboard');
    _render();
  } catch (e) {
    _shelled = false;
    el.innerHTML = `<div class="gold-error">⚠ 贵金属数据加载失败：${esc(e.message || e)}</div>`;
  }
}

// ── 渲染 ────────────────────────────────────────────────────────────────────
function _metals() {
  return (_data && Array.isArray(_data.metals) && _data.metals) || [];
}

function _cur() {
  const list = _metals();
  return list.find(m => m.key === _metal) || list[0] || null;
}

function _render() {
  const el = document.getElementById('view-gold');
  if (!el) return;
  if (!_shelled || !document.getElementById('gold-tabs')) {
    /* 页面内只剩两行：金属 tab（黄金 / 白银 / 铂金 / 钯金）+ 卡片区。
       原来的「🏅 贵金属 + 隐含汇率 + 金银比」工具条已经撤掉 —— 那三项数字
       搬到页面最上面的公共指数栏（#index-bar）去了，留在页内就是同一组数据出现两遍。
       「更新时间 + 刷新」并到金属 tab 那一行右侧，不单独占一行。 */
    el.innerHTML = `
      <div class="gold-head">
        <div class="pm-tabs" id="gold-tabs"></div>
        <div class="gold-head-right">
          <span class="gold-ts" id="gold-ts"></span>
          <button class="btn-sm" onclick="refreshGold()">⟳ 刷新</button>
        </div>
      </div>
      <div class="gold-body" id="gold-body"></div>
    `;
    _shelled = true;
  }
  _renderTabs();
  _renderBody();
  _renderIndexBar();

  const ts = document.getElementById('gold-ts');
  if (ts && _data && _data.ts) {
    ts.textContent = '更新于 ' + new Date(_data.ts * 1000)
      .toLocaleTimeString('zh-CN', { hour12: false });
  }
}

/** 顶部公共指数栏（#index-bar，和 A股 / 美股 共用同一条 DOM）。
 *  贵金属页把这条栏占下来，显示「国际金价 / 国内金价 / 汇率 / 金银比」。
 *  这里原本显示的是美股指数 —— 贵金属页跟美股没关系，留着只会误导。
 *  bar.dataset.owner = 'gold' 是给 market.js 的 renderIndexBar() 看的：
 *  A股 那边的 30s 轮询会无条件重画这条栏，贵金属页必须让它无条件让路。 */
function _renderIndexBar() {
  const bar = document.getElementById('index-bar');
  if (!bar) return;
  bar.dataset.owner = 'gold';
  const gold = _metals().find(m => m.key === 'gold');
  const intl = gold && gold.intl_spot;
  const cn = gold && (gold.cn_fut || gold.cn_spot);
  const fx = _data && _data.implied_usd_cny;
  const ratio = _data && _data.gold_silver_ratio;

  const items = [];
  // 国际金价取伦敦金（现货，美元/盎司），国内金价取沪金连续（元/克）
  if (intl) items.push(_idxQuote('国际金价', intl, `${intl.name || '伦敦金（现货）'} · ${intl.unit || '美元/盎司'}`));
  if (cn) items.push(_idxQuote('国内金价', cn, `${cn.name || '沪金连续'} · ${cn.unit || '元/克'}`));
  if (fx) {
    items.push(`<div class="idx-item" title="京东积存金(元/克) ÷ 纽约黄金(美元/盎司) × 31.1035 反推出来的隐含汇率">
      <span class="idx-name">汇率</span>
      <span class="idx-price">${fmt(fx, 3)}</span>
      <span class="idx-unit">元/美元</span>
    </div>`);
  }
  if (ratio) {
    items.push(`<div class="idx-item" style="cursor:pointer;" title="伦敦金 ÷ 伦敦银（国际现货口径）· 点击看金银比日K"
      onclick="openMetalDetail('RATIO','金银比 · 金/银')">
      <span class="idx-name">金银比</span>
      <span class="idx-price">${fmt(ratio, 2)}</span>
      <span class="idx-unit">倍</span>
    </div>`);
  }
  bar.innerHTML = items.length
    ? items.join('')
    : '<div class="idx-item" style="color:var(--text3)">贵金属数据暂不可用</div>';
}

/** 指数栏里带涨跌的一项：名称 + 现价（涨跌色） + 单位 + 涨跌幅。
 *  hf_ / nf_ / Au9999 / *-jcj（银行积存金）都有日 K，能点进详情页；其余只做展示。 */
function _idxQuote(name, q, tip) {
  const cls = colorClass(q.change_pct);
  const sym = String(q.symbol || '');
  const canDetail = /^(hf_|nf_)/.test(sym) || sym === 'Au9999' || /-jcj$/.test(sym);
  const click = canDetail
    ? ` style="cursor:pointer;" onclick="openMetalDetail('${sym}','${esc(q.name || name)}')"`
    : '';
  return `<div class="idx-item"${click} title="${esc(tip)}">
    <span class="idx-name">${esc(name)}</span>
    <span class="idx-price ${cls}">${q.price != null ? fmt(q.price) : '—'}</span>
    <span class="idx-unit">${esc(q.unit || '')}</span>
    <span class="idx-chg ${cls}">${pctStr(q.change_pct)}</span>
  </div>`;
}

function _renderTabs() {
  const box = document.getElementById('gold-tabs');
  if (!box) return;
  const list = _metals();
  if (!list.length) { box.innerHTML = ''; return; }
  if (!list.some(m => m.key === _metal)) _metal = list[0].key;
  box.innerHTML = list.map(m =>
    `<button class="scope-pill${m.key === _metal ? ' active' : ''}"
             onclick="setPreciousMetal('${m.key}')">${m.icon || ''} ${esc(m.label)}</button>`
  ).join('');
}

function _renderBody() {
  const box = document.getElementById('gold-body');
  if (!box) return;
  const m = _cur();
  if (!m) { box.innerHTML = '<div class="gold-card-empty">暂无数据</div>'; return; }

  const intl = [m.intl_spot, m.intl_fut].filter(Boolean);
  /* 国内现货：沪金主连 + 京东积存金 Au9999 + 六家银行积存金（工行/民生/浙商/兴业/中信/广发）。
     银行那几张是各家自己的买卖报价（日金价聚合，1~2 分钟一跳），不是 Au99.99 换算出来的。 */
  const spots = (m.cn_spots && m.cn_spots.length) ? m.cn_spots : (m.cn_spot ? [m.cn_spot] : []);
  const cn = [m.cn_fut].concat(spots).filter(Boolean);
  /* 国际 / 国内合成同一栅格：铂、钯只有 2 张卡，分行放会各占一整行、卡片里空一大片 */
  const cards = intl.concat(cn);

  box.innerHTML = `
    ${cards.length ? `<div class="gold-grid">${cards.map(q => _card(q)).join('')}${
      m.key === 'silver' ? _ratioCard() : ''}</div>` : ''}
    ${m.cn_notice ? `<div class="gold-notice">ℹ️ ${esc(m.cn_notice)}</div>` : ''}
    <div class="gold-section">
      <div class="panel">
        <div class="panel-header">
          <span>📊 A股 ${esc(m.label)} ETF / LOF</span>
          <span class="hint-badge">${m.etfs.length} 只</span>
        </div>
        <div class="table-wrap" style="border:none;border-radius:0;">
          ${_table(m.etfs, `${m.label}没有对应的场内 ETF / LOF`)}
        </div>
      </div>
      <div class="panel">
        <div class="panel-header">
          <span>⛏ 关联股票（${esc(m.label)}产业链）</span>
          <span class="hint-badge">${m.stocks.length} 只</span>
        </div>
        <div class="table-wrap" style="border:none;border-radius:0;">
          ${_table(m.stocks, '暂无关联标的')}
        </div>
      </div>
    </div>
  `;

  // 点卡片 → 股票那套详情页（K 线 + 区间切换，走 /api/kline 的贵金属分流）
  box.querySelectorAll('.gold-card.is-click').forEach(el => {
    el.addEventListener('click', () => openMetalDetail(el.dataset.metal, el.dataset.mname));
  });
  // ETF / 关联股票行 → 同一套详情页（A股 代码，/api/kline 原生支持）
  box.querySelectorAll('.gold-section tbody tr.is-click').forEach(tr => {
    tr.addEventListener('click', () => {
      if (tr.dataset.symbol && window.showDetailView) {
        window.showDetailView(tr.dataset.symbol, tr.dataset.name || tr.dataset.symbol);
      }
    });
  });
  _loadSparks(cards, m);
}

/** 打开贵金属详情（外部也可以是代码直接调）。 */
export function openMetalDetail(code, name) {
  if (!code || !window.showDetailView) return;
  window.showDetailView(code, name || code);
}

/** nf_ 的时间是 HHMMSS（023000）→ 02:30；京东那种已经是字符串，原样返回。 */
function _fmtTime(t) {
  if (!t) return '';
  return /^\d{6}$/.test(t) ? `${t.slice(0, 2)}:${t.slice(2, 4)}` : t;
}

function _ratioCard() {
  const v = _data && _data.gold_silver_ratio;
  if (!v) return '';
  /* 可点：进详情页看金银比日K（后端 /api/kline?symbol=RATIO 用伦敦金/银日收盘相除算出来） */
  return `
    <div class="gold-card is-click" data-metal="RATIO" data-mname="金银比 · 金/银"
         title="点击查看金银比日K（伦敦金收盘 ÷ 伦敦银收盘，按交易日对齐）">
      <div class="gold-card-head">
        <span class="gold-card-title">金银比 · 金 / 银</span>
        <span class="gold-card-unit">倍</span>
      </div>
      <div class="gold-card-price">${fmt(v, 2)}</div>
      <div class="gold-card-change">1 盎司黄金 = ${fmt(v, 1)} 盎司白银</div>
      <div class="gold-card-meta"><span>伦敦现货口径</span>
        <span class="gold-card-time">越高说明银相对越便宜</span></div>
      <div class="gold-spark" data-spark="RATIO"></div>
    </div>`;
}

function _card(q) {
  const cls = colorClass(q.change_pct);
  const chg = (q.price != null && q.prev_close != null) ? q.price - q.prev_close : null;
  const code = String(q.symbol || '');
  /* hf_ / nf_ 有日K；Au9999（上金所日K）、*-jcj（各家积存金日K）同样能进详情 */
  const canDetail = /^(hf_|nf_)/.test(code) || code === 'Au9999' || /-jcj$/.test(code);
  const meta = [
    q.prev_close != null ? `昨收 ${fmt(q.prev_close)}` : '',
    q.high ? `高 ${fmt(q.high)}` : '',
    q.low ? `低 ${fmt(q.low)}` : '',
    q.spread != null ? `点差 ${fmt(q.spread)}` : '',
    q.volume ? `成交 ${fmt(q.volume, 0)} 手` : '',
  ].filter(Boolean).map(t => `<span>${t}</span>`).join('');
  /* basis：留下这个「基准」角标能力，但当前后端不再产生 basis 卡 ——
     银行积存金（工行/民生/浙商…）点差无公开接口，拿 Au99.99 顶上去就是假数据，
     2026-11-21 已被实测打脸（工行 767.05 / 民生 759.85 / 浙商 756.03 vs 基准 755.01）。
     以后真要接真实报价，务必是新数据源，不能再走 basis 这条路。 */
  const badge = q.basis ? '<span class="gold-card-badge" title="'
    + esc(q.note || '按上金所 Au99.99 报价，不含该行点差') + '">基准</span>' : '';
  const tip = (q.basis ? `${q.note || '按上金所 Au99.99 报价，不含该行点差'}\n` : '')
    + `点击查看 ${q.name || code} 日K`;

  return `
    <div class="gold-card${canDetail ? ' is-click' : ''}"
         ${canDetail ? `data-metal="${esc(code)}" data-mname="${esc(q.name || code)}"
         title="${esc(tip)}"` : ''}>
      <div class="gold-card-head">
        <span class="gold-card-title">${esc(q.name || '—')}${badge}</span>
        <span class="gold-card-unit">${esc(q.unit || '')}</span>
      </div>
      <div class="gold-card-price ${cls}">${q.price != null ? fmt(q.price) : '—'}</div>
      <div class="gold-card-change ${cls}">
        ${chg != null ? `${chg >= 0 ? '+' : ''}${fmt(chg)} (${pctStr(q.change_pct).replace('+', '')})` : pctStr(q.change_pct)}
      </div>
      <div class="gold-card-meta">
        ${meta}
        <span class="gold-card-time">${esc(_fmtTime(q.time))}</span>
      </div>
      <div class="gold-spark" data-spark="${esc(code)}"></div>
    </div>
  `;
}

function _table(items, emptyText) {
  if (!items || !items.length) {
    return `<div class="gold-card-empty">${esc(emptyText)}</div>`;
  }
  const rows = items.map(it => {
    const cls = colorClass(it.change_pct);
    const sym = String(it.symbol || '');
    return `<tr class="is-click" data-symbol="${esc(sym)}" data-name="${esc(it.name || sym)}"
                title="点击查看 ${esc(it.name || sym)} 详情曲线">
      <td><code>${esc(sym)}</code></td>
      <td>${esc(it.name || '')}</td>
      <td class="num ${cls}">${it.price != null ? fmt(it.price) : '—'}</td>
      <td class="num ${cls}">${pctStr(it.change_pct)}</td>
      <td class="num">${esc(it.unit || '')}</td>
    </tr>`;
  }).join('');
  return `
    <table class="quote-table small">
      <thead><tr>
        <th>代码</th><th>名称</th>
        <th class="num">最新价</th><th class="num">涨跌幅</th><th class="num">单位</th>
      </tr></thead>
      <tbody>${rows}</tbody>
    </table>
  `;
}

/** 拉当前 tab 所有卡片的分时曲线并逐张画上。
 *
 *  京东积存金(Au9999)不走 /api/gold/spark —— 它的分时在 dashboard 的 jd_gold.series 里，
 *  直接本地画，省一次请求。
 */
async function _loadSparks(cards, metal) {
  _disposeSparks();
  if (!cards || !cards.length) return;
  const seq = ++_seq;

  // 积存金：本地已有（跨 2 日分时，尾部截断，跟接口口径一致）。
  // 现在只有「京东积存金 Au9999」一张卡，颜色用卡片自己的涨跌幅。
  const jd = (_data && _data.jd_gold) || null;
  if (jd && Array.isArray(jd.series) && jd.series.length > 1) {
    const pts = jd.series.slice(-240).map(p => [p.t, p.price]);
    const spot0 = cards.find(c => String(c.symbol || '') === 'Au9999') || {};
    document.querySelectorAll('.gold-spark[data-spark="Au9999"]')
      .forEach(el => _drawSpark(el, pts, spot0.change_pct));
  }

  const codes = cards.map(q => String(q.symbol || ''))
    .filter(c => /^(hf_|nf_)/.test(c) || /-jcj$/.test(c));
  // 金银比卡（只有白银 tab 有）：曲线是后端算出来的「金 ÷ 银」，走同一个 spark 接口
  if (metal && metal.key === 'silver') codes.push('RATIO');
  if (!codes.length) return;
  let d;
  try {
    d = await apiGet('/api/gold/spark?codes=' + encodeURIComponent(codes.join(',')));
  } catch (_) { return; }          // 拉不到就不画线，卡片其余信息照旧
  if (seq !== _seq) return;        // 期间切了 tab / 又刷新了，别画到旧 DOM 上
  codes.forEach(code => {
    const item = d && d[code];
    const pts = item && item.points;
    if (!pts || pts.length < 2) return;
    const el = document.querySelector(`.gold-spark[data-spark="${code}"]`);
    if (!el) return;
    let pct = 0;
    if (code === 'RATIO') {
      // 金银比没有「涨跌幅」语义，按首尾比一下决定颜色：比值走高=金相对贵
      pct = pts[pts.length - 1][1] - pts[0][1];
    } else {
      const q = cards.find(c => String(c.symbol || '') === code);
      pct = q ? q.change_pct : 0;
    }
    _drawSpark(el, pts, pct);
  });
}

/** 画一条迷你分时线：涨红跌绿（跟 A股 习惯一致），首尾价格各标一个小点。 */
function _drawSpark(el, points, pct) {
  if (!el || typeof echarts === 'undefined' || !points || points.length < 2) return;
  const up = (pct || 0) > 0;
  const color = (pct || 0) > 0 ? '#e23b52' : ((pct || 0) < 0 ? '#12a36a' : '#8a94a6');
  const prices = points.map(p => p[1]);
  const base = prices[0];
  const inst = echarts.init(el);
  inst.setOption({
    animation: false,
    grid: { left: 0, right: 0, top: 4, bottom: 2 },
    xAxis: { type: 'category', show: false, boundaryGap: false, data: points.map((_, i) => i) },
    yAxis: { type: 'value', show: false, scale: true },
    tooltip: {
      trigger: 'axis', confine: true,
      backgroundColor: 'rgba(20,24,34,.88)', borderWidth: 0,
      textStyle: { color: '#fff', fontSize: 11 },
      formatter: ps => (ps && ps[0] ? `${points[ps[0].dataIndex][0]}　${fmt(ps[0].data)}` : ''),
    },
    series: [{
      type: 'line', data: prices,
      symbol: 'none', smooth: false,
      lineStyle: { width: 1.4, color },
      areaStyle: {
        color: {
          type: 'linear', x: 0, y: 0, x2: 0, y2: 1,
          colorStops: [
            { offset: 0, color: up ? 'rgba(226,59,82,.18)' : 'rgba(18,163,106,.18)' },
            { offset: 1, color: 'rgba(0,0,0,0)' },
          ],
        },
      },
      markLine: {
        silent: true, symbol: 'none',
        lineStyle: { color, type: 'dashed', width: 1, opacity: .45 },
        label: { show: false }, data: [{ yAxis: base }],
      },
    }],
  });
  _sparks.push(inst);
}

function esc(s) {
  return String(s == null ? '' : s).replace(/[&<>"']/g, c =>
    ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]));
}

// inline onclick 入口
window.setPreciousMetal = setPreciousMetal;
window.openMetalDetail = openMetalDetail;
