'use strict';

let _region = 'all';

// tab='data' 由独立的「数据」视图调用；不传则加载资讯快讯流
export async function loadNews(tab) {
  if (tab === 'data') {
    _loadFinanceBoard(true);
  } else {
    _loadFeed();
  }
}

const _plain = s => (s || '').replace(/<[^>]+>/g, '').replace(/\s+/g, ' ').trim();

function _renderAnalysis(a) {
  if (!a) return '';
  const sentimentClass = a.sentiment === '看多' ? 'bull' : a.sentiment === '看空' ? 'bear' : 'neutral';
  const parts = [];
  if (a.sentiment && a.sentiment !== '中性') {
    parts.push(`<span class="news-sentiment ${sentimentClass}">${a.sentiment}</span>`);
  }
  if (a.sectors && a.sectors.length) {
    parts.push(`<span class="news-sectors">板块：${a.sectors.join(' / ')}</span>`);
  }
  if (a.suggestion) {
    parts.push(`<span class="news-suggestion">${a.suggestion}</span>`);
  }
  if (!parts.length) return '';
  return `<div class="news-analysis">${parts.join('')}</div>`;
}

function _sourceClass(name) {
  if (/同花顺/.test(name)) return 'src-ths';
  if (/东方财富/.test(name)) return 'src-em';
  if (/CNBC/i.test(name)) return 'src-cnbc';
  if (/MarketWatch/i.test(name)) return 'src-mw';
  return 'src-other';
}

function renderNewsList(data) {
  const el = document.getElementById('news-list');
  if (!el) return;
  if (!data.length) { el.innerHTML = '<div class="news-empty">暂无资讯</div>'; return; }
  el.innerHTML = data.map(item => {
    const region = item.region === '国际' ? '国际' : '国内';
    const src = item.author_name || item.source || '';
    return `
    <article class="news-card">
      <div class="news-card-top">
        <span class="news-source-tag ${_sourceClass(src)}">${src}</span>
        <span class="news-region-tag ${region === '国际' ? 'intl' : 'cn'}">${region}</span>
        <span class="news-time">${item.publish_date || item.date || ''}</span>
      </div>
      <div class="news-title">${item.title || ''}</div>
      ${item.summary ? `<div class="news-summary">${_plain(item.summary)}</div>` : ''}
      ${_renderAnalysis(item.analysis)}
      ${item.url ? `<a class="news-link" href="${item.url}" target="_blank" rel="noopener">阅读原文 →</a>` : ''}
    </article>`;
  }).join('');
}

async function _loadFeed() {
  const el = document.getElementById('news-list');
  if (!el) return;
  el.innerHTML = '<div class="news-loading" data-loading-text>加载中…</div>';
  try {
    const json = await fetch(`/api/news/feed?region=${_region}&size=40`).then(r => r.json());
    if (!json.ok) {
      el.innerHTML = `<div class="news-error">${json.error || '加载失败'}</div>`;
      return;
    }
    renderNewsList(json.data || []);
  } catch (e) {
    el.innerHTML = `<div class="news-error">请求失败：${e.message}</div>`;
  }
}

const _yi = n => (n == null ? '—' : (n / 1e8).toFixed(1) + ' 亿');
const _wanYi = n => (n == null ? '—' : (n / 1e12).toFixed(2) + ' 万亿');
const _signed = (n, fmt) => (n == null ? '—' : (n >= 0 ? '+' : '') + fmt(n));
const _esc = s => String(s == null ? '' : s).replace(/[&<>"]/g,
  c => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;' }[c]));
const _num = (n, d = 2) => (n == null || isNaN(n) ? '—'
  : Number(n).toLocaleString('zh-CN', { minimumFractionDigits: d, maximumFractionDigits: d }));
const _pct = n => (n == null || isNaN(n) ? '—' : (n >= 0 ? '+' : '') + n.toFixed(2) + '%');
const _big = n => {
  if (n == null || isNaN(n)) return '—';
  if (n >= 1e12) return (n / 1e12).toFixed(2) + ' 万亿';
  if (n >= 1e8) return (n / 1e8).toFixed(2) + ' 亿';
  if (n >= 1e4) return (n / 1e4).toFixed(1) + ' 万';
  return String(Math.round(n));
};

let _sparkId = 0;
const _sparkColor = cls => (cls === 'up' ? '#e04040' : cls === 'down' ? '#2e8b57' : '#4a7dff');

// 迷你走势图：收盘价折线 + 可选成交量柱（纯 SVG，无需图表库）
// opts: { w, h, vh } 用于详情弹窗的大图
function _spark(series, cls, withVolume, opts) {
  const pts = (series || []).filter(p => p && p.c != null);
  if (pts.length < 2) return '<div class="nfb-empty">暂无走势</div>';
  const W = (opts && opts.w) || 320;
  const H = (opts && opts.h) || 52;
  const VH = (opts && opts.vh) || 16;
  const vals = pts.map(p => p.c);
  const min = Math.min(...vals), max = Math.max(...vals);
  const span = (max - min) || (Math.abs(max) || 1);
  const X = i => (i / (pts.length - 1)) * W;
  const Y = v => H - ((v - min) / span) * (H - 8) - 4;
  const line = pts.map((p, i) => `${i ? 'L' : 'M'}${X(i).toFixed(1)},${Y(p.c).toFixed(1)}`).join(' ');
  const gid = 'spark' + (++_sparkId);
  const color = _sparkColor(cls);

  let volSvg = '';
  if (withVolume) {
    const vmax = Math.max(...pts.map(p => p.v || 0)) || 1;
    const bw = W / pts.length;
    const bars = pts.map((p, i) => {
      const h = ((p.v || 0) / vmax) * VH;
      return `<rect x="${(i * bw).toFixed(1)}" y="${(VH - h).toFixed(1)}" width="${Math.max(bw * 0.6, 0.7).toFixed(1)}" height="${h.toFixed(1)}" rx=".5"></rect>`;
    }).join('');
    volSvg = `<svg class="nfb-vbars ${cls}" viewBox="0 0 ${W} ${VH}" preserveAspectRatio="none" aria-hidden="true">${bars}</svg>`;
  }

  return `<svg class="nfb-spark ${cls}" viewBox="0 0 ${W} ${H}" preserveAspectRatio="none" aria-hidden="true">
      <defs><linearGradient id="${gid}" x1="0" y1="0" x2="0" y2="1">
        <stop offset="0%" stop-color="${color}" stop-opacity=".22"/>
        <stop offset="100%" stop-color="${color}" stop-opacity="0"/>
      </linearGradient></defs>
      <path d="${line} L${W},${H} L0,${H} Z" fill="url(#${gid})"></path>
      <path d="${line}" fill="none" stroke="${color}" stroke-width="1.5"
            vector-effect="non-scaling-stroke" stroke-linejoin="round" stroke-linecap="round"></path>
    </svg>${volSvg}`;
}

function _nfbSection(title, hint, bodyHtml, gridCls) {
  return `<section class="nfb-section">
    <div class="nfb-section-head"><span>${title}</span><span class="nfb-section-hint">${hint}</span></div>
    <div class="nfb-section-body ${gridCls}">${bodyHtml}</div>
  </section>`;
}

function _indexCard(it, key) {
  const cls = it.change_pct == null ? 'neutral' : (it.change_pct >= 0 ? 'up' : 'down');
  const unit = it.region === 'hk' ? '港元' : '元';
  const meta = it.amount
    ? `成交额 ${_big(it.amount)}${unit}`
    : `成交量 ${_big(it.volume)}股`;
  return `<div class="nfb-card nfb-index nfb-clickable" role="button" tabindex="0"
       onclick="openNfbDetail('${key}')" onkeydown="if(event.key==='Enter')openNfbDetail('${key}')">
    <div class="nfb-index-head">
      <span class="nfb-index-name">${_esc(it.name)}</span>
      <span class="nfb-index-region">${_esc(it.region_label || '')}</span>
      <span class="nfb-index-date">${(it.date || '').slice(5)}</span>
    </div>
    <div class="nfb-index-main">
      <span class="nfb-index-price">${_num(it.price)}</span>
      <span class="nfb-val ${cls}">${_pct(it.change_pct)}</span>
    </div>
    <div class="nfb-index-meta">${meta}</div>
    <div class="nfb-chart">${_spark(it.series, cls, true)}</div>
  </div>`;
}

function _indexGrid(list, grp) {
  if (!list.length) return '<div class="nfb-empty">暂无行情数据</div>';
  return list.map((it, i) => _indexCard(it, `${grp}:${i}`)).join('');
}

function _fedGrid(fed) {
  const cards = [];
  const e = fed.effr || {};
  if (e.latest != null) {
    const target = (e.target_from != null && e.target_to != null)
      ? `${_num(e.target_from)}% – ${_num(e.target_to)}%` : '—';
    cards.push(`<div class="nfb-card nfb-clickable" role="button" tabindex="0"
      onclick="openNfbDetail('effr')" onkeydown="if(event.key==='Enter')openNfbDetail('effr')">
      <div class="nfb-head"><span>${e.label || '联邦基金有效利率'}</span><span class="nfb-date">${e.date || ''}</span></div>
      <div class="nfb-main">${_num(e.latest)}<span class="nfb-unit">%</span></div>
      <div class="nfb-sub">目标区间 ${target} · 近 6 个月</div>
      <div class="nfb-chart">${_spark(e.series, 'neutral', false)}</div>
    </div>`);
  }
  const u = fed.ust || {};
  if (u.d10 != null) {
    const bp = u.spread == null ? '—' : Math.round(u.spread * 100) + 'bp';
    cards.push(`<div class="nfb-card nfb-clickable" role="button" tabindex="0"
      onclick="openNfbDetail('ust')" onkeydown="if(event.key==='Enter')openNfbDetail('ust')">
      <div class="nfb-head"><span>${u.label || '美国国债收益率'}（10Y）</span><span class="nfb-date">${u.date || ''}</span></div>
      <div class="nfb-main">${_num(u.d10)}<span class="nfb-unit">%</span></div>
      <div class="nfb-sub">2Y ${_num(u.d2)}% · 30Y ${_num(u.d30)}% · 10Y-2Y ${bp}</div>
      <div class="nfb-chart">${_spark(u.series, 'neutral', false)}</div>
    </div>`);
  }
  return cards.join('') || '<div class="nfb-empty">暂无美联储数据</div>';
}

let _boardData = null;

async function _loadFinanceBoard(force) {
  const el = document.getElementById('news-finance-board');
  if (!el) return;
  if (!force && el.dataset.loaded) return;
  el.innerHTML = '<div class="news-loading" data-loading-text>金融数据加载中…</div>';
  try {
    const json = await fetch('/api/news/finance').then(r => r.json());
    if (!json.ok) throw new Error(json.error || '加载失败');
    _boardData = json.data || {};
    el.innerHTML = _financeBoardHtml(_boardData);
    el.dataset.loaded = '1';
  } catch (e) {
    el.innerHTML = `<div class="news-error">金融数据获取失败：${e.message}</div>`;
  }
}

function _fundCards(d) {
  const m = d.margin || {};
  const lhb = d.lhb || {};
  const reports = d.reports || [];

  const marginDelta = m.delta;
  const deltaCls = marginDelta == null ? '' : (marginDelta >= 0 ? 'up' : 'down');
  const lhbRows = (lhb.items || []).map(it => `
    <div class="nfb-row">
      <span class="nfb-name">${_esc(it.name)}</span>
      <span class="nfb-code">${_esc(it.code)}</span>
      <span class="nfb-val ${it.net >= 0 ? 'up' : 'down'}">${_signed(it.net, _yi)}</span>
    </div>`).join('') || '<div class="nfb-empty">暂无龙虎榜数据</div>';

  const reportRows = reports.map(r => `
    <div class="nfb-row nfb-report">
      <span class="nfb-name">${_esc(r.stock)}</span>
      <span class="nfb-report-title" title="${_esc(r.title)}">${_esc(r.title)}</span>
      <span class="nfb-org">${_esc(r.org)}</span>
    </div>`).join('') || '<div class="nfb-empty">暂无研报</div>';

  return `
    <div class="nfb-card">
      <div class="nfb-head"><span>两融余额</span><span class="nfb-date">${m.date || ''}</span></div>
      <div class="nfb-main">${_wanYi(m.total)}</div>
      <div class="nfb-sub">较前日 <span class="${deltaCls}">${_signed(marginDelta, _yi)}</span> · 融资净买入 <span class="${(m.rzjme || 0) >= 0 ? 'up' : 'down'}">${_signed(m.rzjme, _yi)}</span></div>
    </div>
    <div class="nfb-card">
      <div class="nfb-head"><span>龙虎榜净买入</span><span class="nfb-date">${lhb.date || ''}</span></div>
      ${lhbRows}
    </div>
    <div class="nfb-card">
      <div class="nfb-head"><span>机构研报</span><span class="nfb-date">近 7 天</span></div>
      ${reportRows}
    </div>`;
}

function _financeBoardHtml(d) {
  const mk = d.markets || {};
  return [
    _nfbSection('国内 · A股', '点击卡片查看详情', _indexGrid(mk.cn || [], 'cn'), 'nfb-index-grid'),
    _nfbSection('海外 · 港股 & 美股', '点击卡片查看详情', _indexGrid(mk.overseas || [], 'ov'), 'nfb-index-grid'),
    _nfbSection('美联储 · 美债', '政策利率与国债收益率', _fedGrid(d.fed || {}), 'nfb-two'),
    _nfbSection('资金与机构', '两融 · 龙虎榜 · 研报', _fundCards(d), 'nfb-two'),
    '<div class="nfb-source">数据来源：东方财富 / 腾讯行情 · 纽约联储（EFFR）· 美国财政部（国债收益率）</div>',
  ].join('');
}

/** 概览页复用同一套指数卡片（含点击详情弹窗），方形卡按 A股/港股/美股 分三列，
 *  列位置与下方「市场深度」三列逐列对齐；每列内两列并排（宽屏一行最多 6 张）。
 *  _boardData 用合并写入，避免把数据tab已加载的 fed / 两融 / 研报 覆盖掉。 */
export function renderFinanceIndexBoard(root, data) {
  if (!root) return;
  _boardData = Object.assign({}, _boardData || {}, data || {});
  const mk = _boardData.markets || {};
  const cn = (mk.cn || []).map((it, i) => [it, `cn:${i}`]);
  const ov = (mk.overseas || []).map((it, i) => [it, `ov:${i}`]);
  const col = (title, cards) => `<section class="nfb-section">
    <div class="nfb-section-head"><span>${title}</span><span class="nfb-section-hint">${cards.length} 个指数</span></div>
    <div class="ov-idx-grid">${cards.length
      ? cards.map(([it, key]) => _indexCard(it, key)).join('')
      : '<div class="nfb-empty">暂无行情数据</div>'}</div>
  </section>`;
  root.innerHTML = col('A股', cn)
    + col('港股', ov.filter(([it]) => it.region === 'hk'))
    + col('美股', ov.filter(([it]) => it.region === 'us'));
}

export function switchNewsRegion(region) {
  _region = region;
  document.querySelectorAll('.nsf-btn').forEach(b =>
    b.classList.toggle('active', b.dataset.region === region)
  );
  _loadFeed();
}

// ── 数据卡详情弹窗 ──────────────────────────────
function _detailTable(series, opts) {
  const rows = (series || []).filter(p => p && p.c != null);
  const recent = rows.slice(-12).reverse();
  const head = opts.index
    ? '<tr><th>日期</th><th>收盘</th><th>涨跌幅</th><th>成交量</th><th>成交额</th></tr>'
    : '<tr><th>日期</th><th>数值</th><th>日变化</th></tr>';
  const body = recent.map(p => {
    const i = rows.indexOf(p);
    const prev = i > 0 ? rows[i - 1].c : null;
    const diff = prev == null ? null : p.c - prev;
    const cls = diff == null ? '' : (diff >= 0 ? 'up' : 'down');
    if (opts.index) {
      const chg = prev ? (diff / prev) * 100 : null;
      return `<tr><td>${p.d}</td><td>${_num(p.c)}</td><td class="${cls}">${_pct(chg)}</td>
        <td>${_big(p.v)}</td><td>${p.a ? _big(p.a) + (opts.moneyUnit || '元') : '—'}</td></tr>`;
    }
    const txt = diff == null ? '—'
      : (diff >= 0 ? '+' : '') + diff.toFixed(2) + (opts.unit || '');
    return `<tr><td>${p.d}</td><td>${_num(p.c)}${opts.unit || ''}</td><td class="${cls}">${txt}</td></tr>`;
  }).join('');
  return `<table class="nfb-detail-table">${head}${body}</table>`;
}

export function openNfbDetail(key) {
  const d = _boardData;
  if (!d) return;
  let title = '', valueHtml = '', stats = '', series = [], cls = 'neutral';
  let isIndex = false, unit = '%', moneyUnit = '元', note = '';

  if (key === 'effr') {
    const e = (d.fed || {}).effr || {};
    if (e.latest == null) return;
    title = e.label || '联邦基金有效利率';
    valueHtml = `${_num(e.latest)}<span class="nfb-unit">%</span>`;
    stats = `目标区间 ${_num(e.target_from)}% – ${_num(e.target_to)}% · 最新日期 ${e.date || '—'}`;
    series = e.series || [];
    note = '数据来源：纽约联储（EFFR 有效联邦基金利率） · 近 6 个月';
  } else if (key === 'ust') {
    const u = (d.fed || {}).ust || {};
    if (u.d10 == null) return;
    title = `${u.label || '美国国债收益率'}（10Y）`;
    valueHtml = `${_num(u.d10)}<span class="nfb-unit">%</span>`;
    stats = `2Y ${_num(u.d2)}% · 30Y ${_num(u.d30)}% · 10Y-2Y ${Math.round((u.spread || 0) * 100)}bp · ${u.date || ''}`;
    series = u.series || [];
    note = '数据来源：美国财政部每日国债收益率曲线 · 近 60 个交易日';
  } else {
    const [grp, idx] = String(key).split(':');
    const arr = (d.markets || {})[grp === 'cn' ? 'cn' : 'overseas'] || [];
    const it = arr[Number(idx)];
    if (!it) return;
    isIndex = true;
    cls = it.change_pct == null ? 'neutral' : (it.change_pct >= 0 ? 'up' : 'down');
    title = `${it.name}（${it.region_label || ''}）`;
    moneyUnit = it.region === 'hk' ? '港元' : '元';
    valueHtml = `${_num(it.price)}<span class="nfb-val ${cls}" style="font-size:16px;margin-left:10px;">${_pct(it.change_pct)}</span>`;
    const first = (it.series || [])[0];
    const span = first && first.c ? ((it.price - first.c) / first.c) * 100 : null;
    stats = `成交额 ${it.amount ? _big(it.amount) + moneyUnit : '—'} · 成交量 ${_big(it.volume)} · 区间涨跌 ${_pct(span)}`;
    series = it.series || [];
    note = `数据来源：${it.source || '东方财富行情'}（日线） · 近 60 个交易日`;
  }

  const body = document.getElementById('nfb-detail-body');
  const modal = document.getElementById('nfb-detail-modal');
  if (!body || !modal) return;
  document.getElementById('nfb-detail-title').textContent = title;
  document.getElementById('nfb-detail-sub').textContent = '';
  body.innerHTML = `
    <div class="nfb-detail-head">
      <div class="nfb-main">${valueHtml}</div>
      <div class="nfb-detail-meta">${stats}</div>
    </div>
    <div class="nfb-detail-chart">
      ${_spark(series, cls, isIndex, { w: 820, h: 180, vh: 46 })}
    </div>
    ${_detailTable(series, { index: isIndex, unit, moneyUnit })}
    <div class="nfb-detail-note">${note}</div>`;
  modal.style.display = 'flex';
}

export function closeNfbDetail() {
  const modal = document.getElementById('nfb-detail-modal');
  if (modal) modal.style.display = 'none';
}

document.getElementById('nfb-detail-modal')?.addEventListener('click', e => {
  if (e.target.id === 'nfb-detail-modal') closeNfbDetail();
});
document.addEventListener('keydown', e => {
  if (e.key === 'Escape') closeNfbDetail();
});

// 地域筛选改用事件委托，避免依赖内联 onclick 的全局作用域
document.addEventListener('click', e => {
  const regionBtn = e.target.closest('.nsf-btn');
  if (regionBtn) switchNewsRegion(regionBtn.dataset.region);
});

// 同时挂到 window，兼容其他模块与内联调用的旧用法
window.loadNews = loadNews;
window.switchNewsRegion = switchNewsRegion;
window.openNfbDetail = openNfbDetail;
window.closeNfbDetail = closeNfbDetail;
