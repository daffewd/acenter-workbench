/* 重要事件（events）· 前端逻辑
   纯原生 JS，零依赖（与工作台其它应用一致，前端不引任何框架）。
   数据全部来自本机 :58019 后端，后端只消费第三方接口，不碰官网。 */
'use strict';

const API = '';
const $ = (sel, root) => (root || document).querySelector(sel);
const $$ = (sel, root) => Array.from((root || document).querySelectorAll(sel));

const VIEW_META = {
  dashboard: { title: '概览', sub: '今天国家公布/播出了什么，数字是多少，原文在哪' },
  xwlb: { title: '新闻联播', sub: '逐日回看，一天一期 · 来源 RSSHub 聚合' },
  metrics: { title: '指标库', sub: '宏观数据时序，每项带口径说明与核对入口' },
  calendar: { title: '发布日历', sub: '什么时候出什么数 · 只看中国' },
  sources: { title: '数据源', sub: '每个源的状态、口径与验证情况' },
  settings: { title: '设置', sub: '抓取开关、端点与缓存' },
};

const WEEK = ['周日', '周一', '周二', '周三', '周四', '周五', '周六'];

// 指标频率 → 中文标签（年度序列是世行/官方年度口径，不是月度）
const FREQ_LABEL = { month: '月度', quarter: '季度', year: '年度' };

// 取数来源 → 页面上的来源名（官方链接一律只是外链，运行时不请求）
const SOURCE_LABEL = {
  eastmoney: '东方财富数据中心',
  worldbank: '世界银行 WDI 公开 API',
  akshare: 'AKShare（转国家统计局官方机器接口）',
  statsgov: '国家统计局官方机器接口（经 AKShare）',
  announce: '官方公布数 · 第三方新闻聚合（转载官方通稿）',
};

const state = {
  view: 'dashboard',
  dash: null,
  metrics: [],
  metricCode: null,
  series: null,
  seriesMode: 'value',
  dates: [],
  xwlbDate: null,
  calDays: 30,
  syncing: false,
};

// ════════════════════════════════════════════════════════════════════════════
// 工具
// ════════════════════════════════════════════════════════════════════════════
function esc(s) {
  return String(s == null ? '' : s)
    .replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;')
    .replace(/"/g, '&quot;').replace(/'/g, '&#39;');
}

function num(v, digits) {
  if (v == null || v === '') return null;
  const n = Number(v);
  if (!isFinite(n)) return null;
  const d = digits == null ? 1 : digits;
  return n.toLocaleString('zh-CN', { minimumFractionDigits: 0, maximumFractionDigits: d });
}

function fmtValue(v, unit) {
  if (v == null) return '暂无数据';
  // 按数字自身精度显示：42432.5 → 42,432.5（不四舍五入成 42,433）
  const s = Number.isInteger(v)
    ? v.toLocaleString('zh-CN')
    : v.toLocaleString('zh-CN', { maximumFractionDigits: 2 });
  return unit ? `${s}<span class="unit">${esc(unit)}</span>` : s;
}

function fmtPct(v) {
  if (v == null) return '暂无数据';
  return `${v > 0 ? '+' : ''}${num(v, 1)}%`;
}

// 同比有两种口径：rate = 百分比；delta = 绝对增减（用指标自身单位，如人口的「万人」）
function fmtYoy(v, m) {
  if (v == null) return '暂无数据';
  if (m && m.yoy_kind === 'delta') {
    const sign = v > 0 ? '+' : '';
    return `${sign}${num(v, 0)} ${esc(m.unit || '')}`.trim();
  }
  return fmtPct(v);
}

function yoyLabel(m) {
  if (!m) return '同比';
  if (m.yoy_kind === 'delta') return m.yoy_label || '较上年增减';
  return m.yoy_label || '同比';
}

function todayStr() {
  const d = new Date();
  return `${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, '0')}-${String(d.getDate()).padStart(2, '0')}`;
}

function fmtTime(ts) {
  if (!ts) return '—';
  return String(ts).replace('T', ' ').slice(0, 16);
}

function daysBetween(a, b) {
  return Math.round((new Date(b) - new Date(a)) / 86400000);
}

function toast(msg, bad) {
  const el = $('#toast');
  el.textContent = msg;
  el.className = 'toast show' + (bad ? ' bad' : '');
  clearTimeout(el._t);
  el._t = setTimeout(() => { el.className = 'toast'; }, 3200);
}

async function api(path, opts) {
  const res = await fetch(API + path, Object.assign({ headers: { 'Content-Type': 'application/json' } }, opts || {}));
  let data;
  try { data = await res.json(); } catch (e) { throw new Error(`HTTP ${res.status}`); }
  if (!data || data.ok === false) throw new Error((data && data.error) || `HTTP ${res.status}`);
  return data.data;
}

// ════════════════════════════════════════════════════════════════════════════
// 视图切换
// ════════════════════════════════════════════════════════════════════════════
function go(view) {
  state.view = view;
  $$('.menu-item').forEach(b => b.classList.toggle('active', b.dataset.view === view));
  $$('.view').forEach(v => v.classList.toggle('active', v.id === 'view-' + view));
  const m = VIEW_META[view] || { title: '', sub: '' };
  $('#pageHeading').textContent = m.title;
  $('#pageSubtitle').textContent = m.sub;
  $('#content').scrollTop = 0;
  history.replaceState(null, '', '#' + view);
  loadView(view);
}

function loadView(view) {
  // 侧栏底部的源状态在每一页都要是对的（先刷，不阻塞本页加载）
  refreshFoot();
  if (view === 'dashboard') return loadDashboard();
  if (view === 'xwlb') return loadXwlb();
  if (view === 'metrics') return loadMetrics();
  if (view === 'calendar') return loadCalendar();
  if (view === 'sources') return loadSources();
  if (view === 'settings') return loadSettings();
}

async function refreshFoot() {
  if (state.dash) { renderFoot(state.dash); return; }
  try {
    state.dash = await api('/api/dashboard');
    renderFoot(state.dash);
  } catch (e) { /* 忽略 */ }
}

// ════════════════════════════════════════════════════════════════════════════
// 概览
// ════════════════════════════════════════════════════════════════════════════
async function loadDashboard() {
  let d;
  try {
    d = await api('/api/dashboard');
  } catch (e) {
    $('#kpiRow').innerHTML = `<div class="card"><div class="ev-empty"><b>读取失败</b>${esc(e.message)}</div></div>`;
    return;
  }
  state.dash = d;

  // 脉冲点 + 概要
  const srcs = Object.values(d.sources || {});
  const bad = srcs.filter(s => s.consecutive_fails > 0).length;
  const pulse = $('#pulse');
  pulse.className = 'dashboard-pulse' + (bad ? ' bad' : (d.freshness ? '' : ' idle'));

  const meta = [];
  meta.push(`<span>数据截至 ${esc(fmtTime(d.freshness))}</span>`);
  srcs.forEach(s => {
    const ok = s.last_ok_at && !s.stale && !s.consecutive_fails;
    meta.push(`<span><span class="ev-dot ${ok ? 'ok' : (s.consecutive_fails ? 'bad' : 'idle')}"></span>${esc(s.name.split(' · ')[1] || s.name)} ${ok ? '正常' : (s.consecutive_fails ? '异常' : '未同步')}</span>`);
  });
  $('#dashMeta').innerHTML = meta.join('');

  // KPI
  const ep = d.latest_episode;
  const kpis = [
    {
      n: ep ? ep.item_count : null, unit: '条',
      label: '最新一期新闻联播',
      sub: ep ? `${ep.d} 期` : '未更新',
    },
    {
      n: d.verified_count, unit: '项',
      label: '已准入指标',
      sub: `共 ${d.total_metrics} 项（含未验证）`,
    },
    {
      n: d.recent30_count, unit: '场',
      label: '近 30 天数据发布',
      sub: d.upcoming_total ? `未到期 ${d.upcoming_total} 场` : '暂无待发布',
    },
    {
      n: d.source_ok, unit: `/${d.source_total}`,
      label: '数据源状态',
      sub: srcs.map(s => s.name.split(' · ')[1] || s.name).join(' · '),
    },
  ];
  $('#kpiRow').innerHTML = kpis.map(k => `
    <div class="stat-card">
      <div class="stat-num">${k.n == null ? '—' : esc(String(k.n))}<small>${esc(k.unit)}</small></div>
      <div class="stat-label">${esc(k.label)}</div>
      <div class="stat-sub">${esc(k.sub)}</div>
    </div>`).join('');

  // 即将发布横幅
  const up = d.upcoming || [];
  const bar = $('#schedBar');
  if (!up.length) {
    bar.innerHTML = `
      <div class="ev-sched-label">
        <svg viewBox="0 0 24 24"><rect x="3" y="4" width="18" height="18" rx="2"></rect><path d="M16 2v4M8 2v4M3 10h18"></path></svg>
        即将发布
      </div>
      <div class="ev-sched-item"><span class="dot-none"></span>暂无待发布的数据</div>
      <div class="ev-sched-hint">来源：东方财富数据中心 · 中国</div>`;
  } else {
    const items = up.slice(0, 3).map(e => {
      const dleft = daysBetween(todayStr(), e.start_at.slice(0, 10));
      const when = e.start_at.slice(5, 16);
      const rel = dleft === 0 ? '今天' : (dleft === 1 ? '明天' : `${dleft} 天后`);
      return `<div class="ev-sched-item"><span class="gold-dot"></span>${esc(when)} · ${esc(e.name)}
        <b>（${esc(rel)}）</b></div>`;
    }).join('');
    bar.innerHTML = `
      <div class="ev-sched-label">
        <svg viewBox="0 0 24 24"><rect x="3" y="4" width="18" height="18" rx="2"></rect><path d="M16 2v4M8 2v4M3 10h18"></path></svg>
        即将发布
      </div>${items}
      <div class="ev-sched-hint">来源：东方财富数据中心 · 中国</div>`;
  }

  // 最新联播条目
  $('#latestEpSub').textContent = ep ? `${ep.d} · ${ep.item_count} 条` : '—';
  const items = d.latest_items || [];
  if (!items.length) {
    $('#latestItems').innerHTML = `<div class="ev-empty"><b>暂无数据</b>新闻联播尚未同步</div>`;
  } else {
    $('#latestItems').innerHTML = items.slice(0, 6).map(it => `
      <div class="ev-xwlb-item">
        <span class="ev-xwlb-idx">${it.seq}</span>
        <span class="ev-xwlb-title">${esc(it.title)}${it.duration ? `<span class="ev-xwlb-dur">${esc(it.duration)}</span>` : ''}</span>
        <a class="ev-xwlb-link" href="${esc(it.url)}" target="_blank" rel="noopener">原文 ↗</a>
      </div>`).join('');
  }

  // 核心指标
  const core = d.core || [];
  $('#coreStrip').innerHTML = core.length ? core.map(c => {
    const val = c.value_kind === 'level'
      ? fmtValue(c.value, c.unit)
      : (c.value == null ? '暂无数据' : `${num(c.value, 1)}${c.unit ? `<span class="unit">${esc(c.unit)}</span>` : ''}`);
    const sub = c.yoy != null
      ? `${esc(c.yoy_label || '同比')} ${fmtPct(c.yoy)}`
      : (c.value_kind === 'index' ? '制造业' : (c.value_label || ''));
    return `
      <div class="ev-metric">
        <div class="ev-metric-name">${esc(c.name)}</div>
        <div class="ev-metric-val">${val}</div>
        <div class="ev-metric-period"><span class="ev-src-dot"></span>${esc(c.period || '—')} · ${sub}</div>
      </div>`;
  }).join('') : `<div class="ev-empty"><b>暂无数据</b>尚未同步指标</div>`;

  renderStale();
  renderFoot(d);
}

function renderStale() {
  const d = state.dash;
  const host = $('#staleHost');
  if (!d) { host.innerHTML = ''; return; }
  const srcs = Object.values(d.sources || {});
  const failed = srcs.filter(s => s.consecutive_fails > 0);
  const stale = srcs.filter(s => s.stale && !s.consecutive_fails);
  if (!failed.length && !stale.length) { host.innerHTML = ''; return; }
  const parts = [];
  failed.forEach(s => {
    parts.push(`<b>${esc(s.name)}</b> 本次同步失败${s.last_error ? '：' + esc(s.last_error) : ''}`);
  });
  stale.forEach(s => {
    parts.push(`<b>${esc(s.name)}</b> 数据已 ${Math.round((s.age_seconds || 0) / 3600)} 小时未更新`);
  });
  host.innerHTML = `
    <div class="ev-stale-bar">
      <svg viewBox="0 0 24 24"><path d="M12 9v4M12 17h.01M10.3 3.9 1.8 18a2 2 0 0 0 1.7 3h17a2 2 0 0 0 1.7-3L13.7 3.9a2 2 0 0 0-3.4 0z"></path></svg>
      <span>${parts.join('；')}。页面显示的是上次成功抓取的真实数据。</span>
    </div>`;
}

function renderFoot(d) {
  const srcs = Object.values(d.sources || {});
  const ok = srcs.filter(s => s.last_ok_at && !s.consecutive_fails).length;
  const el = $('#srcFoot');
  el.textContent = `${ok}/${srcs.length} 正常`;
  el.className = ok === srcs.length ? '' : (ok === 0 ? 'bad' : 'warn');
  $('#footTime').textContent = '最近抓取 ' + fmtTime(d.freshness);
}

// ════════════════════════════════════════════════════════════════════════════
// 新闻联播
// ════════════════════════════════════════════════════════════════════════════
async function loadXwlb() {
  if (!state.dates.length) {
    try {
      const r = await api('/api/xwlb/dates?limit=20');
      state.dates = r.items || [];
    } catch (e) {
      $('#dateRail').innerHTML = `<div class="ev-empty"><b>读取失败</b>${esc(e.message)}</div>`;
      return;
    }
  }
  const rail = $('#dateRail');
  if (!state.dates.length) {
    rail.innerHTML = `<div class="ev-empty"><b>暂无数据</b>还没有联播记录</div>`;
    $('#xwlbCard').innerHTML = `<div class="ev-empty"><b>暂无数据</b>点上方「立即同步」抓一轮</div>`;
    return;
  }
  if (!state.xwlbDate) state.xwlbDate = state.dates[0].d;

  rail.innerHTML = state.dates.map(e => {
    const wd = WEEK[new Date(e.d + 'T00:00:00').getDay()];
    return `<div class="ev-date-item${e.d === state.xwlbDate ? ' active' : ''}" data-d="${esc(e.d)}">
      <span>${esc(e.d.slice(5))}</span><span class="ev-date-w">${esc(wd)}</span></div>`;
  }).join('');

  $$('.ev-date-item', rail).forEach(el => {
    el.onclick = () => { state.xwlbDate = el.dataset.d; loadXwlb(); };
  });

  await renderEpisode(state.xwlbDate);
}

async function renderEpisode(d) {
  const card = $('#xwlbCard');
  card.innerHTML = `<div class="ev-loading"><span class="ev-spinner"></span>加载中…</div>`;
  let ep;
  try {
    ep = await api('/api/xwlb?d=' + encodeURIComponent(d.replace(/-/g, '')));
  } catch (e) {
    card.innerHTML = `<div class="ev-empty"><b>读取失败</b>${esc(e.message)}</div>`;
    return;
  }
  const wd = WEEK[new Date(ep.d + 'T00:00:00').getDay()];
  const full = (ep.items || []).find(i => i.is_full);
  const normal = (ep.items || []).filter(i => !i.is_full);

  let html = `
    <div class="ev-xwlb-head">
      <span class="ev-xwlb-head-date">${esc(ep.d)}</span>
      <span class="ev-xwlb-head-meta">${esc(wd)}</span>
      <span class="ev-xwlb-head-meta">${normal.length} 条</span>
      ${ep.total_dur ? `<span class="ev-xwlb-head-meta">整期 ${esc(ep.total_dur)}</span>` : ''}
      <span class="ev-xwlb-head-meta" style="margin-left:auto;color:var(--muted)">抓取于 ${esc(fmtTime(ep.fetched_at))}</span>
    </div>`;

  if (full) {
    html += `
      <div class="ev-xwlb-full">
        <span class="ef-title">完整版 · ${esc(full.title)}</span>
        ${full.duration ? `<span class="ev-xwlb-dur">${esc(full.duration)}</span>` : ''}
        <a href="${esc(full.url)}" target="_blank" rel="noopener">看完整版 ↗</a>
      </div>`;
  }

  if (!normal.length) {
    html += `<div class="ev-empty"><b>暂无数据</b>这一期没有解析出条目</div>`;
  } else {
    html += normal.map(it => `
      <div class="ev-xwlb-item">
        <span class="ev-xwlb-idx">${it.seq}</span>
        <span class="ev-xwlb-title">${esc(it.title)}${it.duration ? `<span class="ev-xwlb-dur">${esc(it.duration)}</span>` : ''}</span>
        <a class="ev-xwlb-link" href="${esc(it.url)}" target="_blank" rel="noopener">原文 ↗</a>
      </div>`).join('');
  }

  html += `
    <div class="ev-provenance">
      <b>数据源：</b>RSSHub · /cctv/xwlb（一次返回 20 期）<br>
      <b>原始口径：</b>央视网《新闻联播》日归档页 ·
      <a href="${esc(ep.page_url)}" target="_blank" rel="noopener">去央视网核对 ↗</a>
    </div>`;

  card.innerHTML = html;
}

// ════════════════════════════════════════════════════════════════════════════
// 指标库
// ════════════════════════════════════════════════════════════════════════════
async function loadMetrics() {
  if (!state.metrics.length) {
    try {
      const r = await api('/api/metrics');
      state.metrics = r.items || [];
    } catch (e) {
      $('#metricCard').innerHTML = `<div class="ev-empty"><b>读取失败</b>${esc(e.message)}</div>`;
      return;
    }
  }
  if (!state.metrics.length) {
    $('#metricPills').innerHTML = '';
    $('#metricCard').innerHTML = `<div class="ev-empty"><b>暂无数据</b>尚未同步指标</div>`;
    return;
  }
  if (!state.metricCode) {
    const m0 = state.metrics.find(m => m.verify === 'ok') || state.metrics[0];
    state.metricCode = m0.code;
    // 累计值类（GDP/社零）默认看同比：累计值每季度重置，画出来是锯齿，没法横向比
    // （同比是绝对增减的指标除外，那条画出来没意义）
    state.seriesMode = (m0.value_kind === 'level' && m0.yoy_field && m0.yoy_kind !== 'delta') ? 'yoy' : 'value';
  }

  $('#metricPills').innerHTML = state.metrics.map(m => `
    <button class="ev-pill${m.code === state.metricCode ? ' active' : ''}${m.verify === 'unverified' ? ' unverified' : ''}"
            data-code="${esc(m.code)}">${esc(m.name)}${m.verify === 'unverified' ? ' · 未验证' : ''}</button>`).join('');
  $$('#metricPills .ev-pill').forEach(el => {
    el.onclick = () => {
      state.metricCode = el.dataset.code;
      const m = state.metrics.find(x => x.code === el.dataset.code);
      // 累计值类（GDP/社零）默认看同比：累计值每季度重置，画出来是锯齿，没法横向比
      // （同比是绝对增减的指标除外，那条画出来没意义）
      state.seriesMode = (m && m.value_kind === 'level' && m.yoy_field && m.yoy_kind !== 'delta') ? 'yoy' : 'value';
      loadMetrics();
    };
  });

  await renderMetric(state.metricCode);
}

async function renderMetric(code) {
  const card = $('#metricCard');
  card.innerHTML = `<div class="ev-loading"><span class="ev-spinner"></span>加载中…</div>`;
  let r;
  try {
    r = await api(`/api/metrics/series?code=${encodeURIComponent(code)}&limit=36`);
  } catch (e) {
    card.innerHTML = `<div class="ev-empty"><b>读取失败</b>${esc(e.message)}</div>`;
    return;
  }
  const m = r.metric, pts = r.points || [];
  const latest = pts.length ? pts[pts.length - 1] : null;
  const unverified = m.verify === 'unverified';

  // 数值 / 同比 切换（只有确实有同比序列时才显示）
  const hasYoy = pts.some(p => p.yoy != null);
  const mode = state.seriesMode === 'yoy' && hasYoy ? 'yoy' : 'value';
  const series = mode === 'yoy'
    ? pts.map(p => ({ x: p.period, y: p.yoy, text: p.period_text }))
    : pts.map(p => ({ x: p.period, y: p.value, text: p.period_text }));

  // 头部数值
  let hero;
  if (!latest) {
    hero = `<div class="ev-hero-val">暂无数据</div>`;
  } else if (m.value_kind === 'level') {
    hero = `<div class="ev-hero-val">${fmtValue(latest.value, m.unit)}</div>`;
  } else if (m.value_kind === 'index') {
    hero = `<div class="ev-hero-val">${num(latest.value, 1)}</div>`;
  } else {
    hero = `<div class="ev-hero-val">${num(latest.value, 1)}<span class="unit">${esc(m.unit || '%')}</span></div>`;
  }

  const metaBits = [];
  if (latest) {
    metaBits.push(`期次 <b>${esc(latest.period_text)}</b>`);
    if (m.yoy_field) {
      metaBits.push(`${esc(yoyLabel(m))} <b>${fmtYoy(latest.yoy, m)}</b>`);
    }
    if (m.value2_field) {
      metaBits.push(`${esc(m.value2_label || '')} <b>${latest.value2 == null ? '暂无数据' : num(latest.value2, 1)}</b>`);
    }
    metaBits.push(`发布 <b>${esc(String(latest.report_date).slice(0, 10))}</b>`);
  }

  const verifyTag = unverified
    ? `<span class="ev-tag gray">⚠ 未交叉验证</span>`
    : `<span class="ev-tag g">✓ 已交叉验证</span>`;

  // 表格
  const yoyHead = yoyLabel(m);
  const rows = [...pts].reverse().map(p => `
    <tr>
      <td>${esc(p.period_text)}</td>
      <td class="num">${p.value == null ? '—' : esc(num(p.value, m.value_kind === 'level' ? 1 : 2))}</td>
      <td class="num">${p.yoy == null ? '—' : esc(fmtYoy(p.yoy, m))}</td>
      <td>${esc(String(p.report_date).slice(0, 10))}</td>
      <td>${m.official_url ? `<a href="${esc(m.official_url)}" target="_blank" rel="noopener">核对 ↗</a>` : '—'}</td>
    </tr>`).join('');

  const chartHtml = pts.length
    ? `<div class="ev-chart-box">
         <div class="ev-chart-head">
           <span class="ev-chart-title">${mode === 'yoy'
             ? (m.yoy_kind === 'delta' ? `${esc(yoyHead)}走势（${esc(m.unit || '')}）` : '同比走势（%）')
             : '数值走势'}</span>
           ${hasYoy ? `<div class="segmented" id="chartMode">
             <button class="segment${mode === 'value' ? ' active' : ''}" data-mode="value">数值</button>
             <button class="segment${mode === 'yoy' ? ' active' : ''}" data-mode="yoy">${esc(yoyHead)}</button>
           </div>` : ''}
         </div>
         ${renderChart(series, mode)}
       </div>`
    : `<div class="ev-chart-box"><div class="ev-chart-empty"><b>暂无数据</b>该指标还没有历史数据点</div></div>`;

  const verifyLine = unverified
    ? `<span class="warn">⚠ 未与官方原文交叉验证，仅供参考</span>`
    : `<span class="ok">✓ 已与官方原文交叉验证</span>`;

  card.innerHTML = `
    <div class="card-title">
      <span>${esc(m.name)} ${verifyTag}</span>
      <span class="ct-sub">${esc(FREQ_LABEL[m.freq] || m.freq || '')} · ${esc(m.report_name)}</span>
    </div>
    <div class="ev-metric-hero">
      ${hero}
      <div class="ev-hero-meta">${metaBits.join(' &nbsp;·&nbsp; ')}</div>
      <div class="ev-hero-note">${esc(m.value_label || '')}${m.unit ? ' · ' + esc(m.unit) : ''}<br>
        ${pts.length} 期历史（最多显示 36 期）</div>
    </div>
    ${chartHtml}
    <div class="card-title" style="margin-top:18px"><span>期次表</span><span class="ct-sub">期次 | 数值 | ${esc(yoyHead)} | 发布日 | 核对</span></div>
    <table class="ev-table">
      <thead><tr><th>期次</th><th style="text-align:right">数值</th><th style="text-align:right">${esc(yoyHead)}</th><th>发布日</th><th>核对</th></tr></thead>
      <tbody>${rows || '<tr><td colspan="5">暂无数据</td></tr>'}</tbody>
    </table>
    <div class="ev-provenance">
      <b>数据源：</b>${esc(SOURCE_LABEL[m.source] || '第三方接口')} · <code>${esc(m.report_name)}</code> · 字段 <code>${esc(m.value_field)}</code>${m.yoy_field ? ` / <code>${esc(m.yoy_field)}</code>` : ''}<br>
      <b>原始口径：</b>${esc(m.org_note || '—')} · ${verifyLine}${m.verify_note ? '（' + esc(m.verify_note) + '）' : ''}<br>
      <b>核对入口：</b>${m.official_url ? `<a href="${esc(m.official_url)}" target="_blank" rel="noopener">去官方页面核对 ↗</a>` : '—'}
    </div>`;

  $$('#chartMode .segment').forEach(el => {
    el.onclick = () => { state.seriesMode = el.dataset.mode; renderMetric(code); };
  });
}

// 手写 SVG 折线图（不引 ECharts）
function niceTicks(min, max, count) {
  const span = max - min;
  if (!(span > 0)) return [min, min + 1];
  const raw = span / count;
  const mag = Math.pow(10, Math.floor(Math.log10(raw)));
  const norm = raw / mag;
  let step;
  if (norm <= 1) step = 1;
  else if (norm <= 2) step = 2;
  else if (norm <= 2.5) step = 2.5;
  else if (norm <= 5) step = 5;
  else step = 10;
  step *= mag;
  const lo = Math.floor(min / step) * step;
  const hi = Math.ceil(max / step) * step;
  const out = [];
  for (let v = lo; v <= hi + step * 1e-9; v += step) out.push(Math.round(v / step) * step);
  return out;
}

function renderChart(series, mode) {
  const W = 720, H = 190, PADL = 52, PADR = 14, PADT = 12, PADB = 26;
  const pts = series.filter(p => p.y != null);
  if (pts.length < 2) {
    return `<div class="ev-chart-empty"><b>数据点不足</b>至少要 2 期才能画线</div>`;
  }
  const ys = pts.map(p => p.y);
  let lo = Math.min(...ys), hi = Math.max(...ys);
  if (lo === hi) { lo -= 1; hi += 1; }
  const ticks = niceTicks(lo, hi, 4);
  const min = ticks[0], max = ticks[ticks.length - 1];

  const n = pts.length;
  const xAt = i => PADL + (n === 1 ? 0 : (i * (W - PADL - PADR)) / (n - 1));
  const yAt = v => PADT + (1 - (v - min) / (max - min)) * (H - PADT - PADB);

  // 网格 + Y 轴刻度（取整到 1/2/2.5/5 × 10^k，别出现 1,545,416 这种刻度）
  let grid = '';
  ticks.forEach(v => {
    const y = yAt(v);
    grid += `<line class="grid-line" x1="${PADL}" y1="${y.toFixed(1)}" x2="${W - PADR}" y2="${y.toFixed(1)}"></line>`;
    grid += `<text class="axis-text" x="${PADL - 8}" y="${(y + 3.5).toFixed(1)}" text-anchor="end">${esc(num(v, Math.abs(v) < 10 ? 2 : 0))}</text>`;
  });

  // X 轴标签（首/中/尾，避免挤在一起）
  const idxs = n <= 4 ? pts.map((_, i) => i) : [0, Math.floor((n - 1) / 2), n - 1];
  idxs.forEach(i => {
    const x = xAt(i);
    grid += `<text class="axis-text" x="${x.toFixed(1)}" y="${H - 8}" text-anchor="${i === 0 ? 'start' : (i === n - 1 ? 'end' : 'middle')}">${esc(pts[i].x)}</text>`;
  });

  const coords = pts.map((p, i) => [xAt(i), yAt(p.y)]);
  const line = coords.map((c, i) => `${i ? 'L' : 'M'}${c[0].toFixed(1)},${c[1].toFixed(1)}`).join(' ');
  const area = `${line} L${coords[n - 1][0].toFixed(1)},${(H - PADB).toFixed(1)} L${coords[0][0].toFixed(1)},${(H - PADB).toFixed(1)} Z`;

  const dots = coords.map((c, i) => {
    const isLast = i === n - 1;
    const title = `${pts[i].text}：${num(pts[i].y, 2)}${mode === 'yoy' ? '%' : ''}`;
    return `<circle class="series-dot${isLast ? ' last' : ''}" cx="${c[0].toFixed(1)}" cy="${c[1].toFixed(1)}" r="${isLast ? 4 : 2.6}"><title>${esc(title)}</title></circle>`;
  }).join('');

  return `<svg class="ev-chart-svg" viewBox="0 0 ${W} ${H}" preserveAspectRatio="none" role="img" aria-label="走势图">
    ${grid}
    <path class="series-area" d="${area}"></path>
    <path class="series-line" d="${line}"></path>
    ${dots}
  </svg>`;
}

// ════════════════════════════════════════════════════════════════════════════
// 发布日历
// ════════════════════════════════════════════════════════════════════════════
async function loadCalendar() {
  const card = $('#calCard');
  card.innerHTML = `<div class="ev-loading"><span class="ev-spinner"></span>加载中…</div>`;
  let r;
  try {
    r = await api(`/api/calendar?days=${state.calDays}`);
  } catch (e) {
    card.innerHTML = `<div class="ev-empty"><b>读取失败</b>${esc(e.message)}</div>`;
    return;
  }
  const items = r.items || [];
  const today = todayStr();
  const nowStamp = new Date().toISOString().slice(0, 16).replace('T', ' ');

  const upcoming = items.filter(e => e.start_at >= nowStamp);
  const past = items.filter(e => e.start_at < nowStamp);

  // 分组：今天 / 本周 / 更远
  const groups = { today: [], week: [], later: [] };
  const weekEnd = new Date(Date.now() + 7 * 86400000).toISOString().slice(0, 10);
  upcoming.forEach(e => {
    const d = e.start_at.slice(0, 10);
    if (d === today) groups.today.push(e);
    else if (d <= weekEnd) groups.week.push(e);
    else groups.later.push(e);
  });

  const row = e => `
    <div class="ev-cal-row">
      <span class="ev-cal-when">${esc(e.start_at.slice(5, 10))} ${esc(e.start_at.slice(11, 16))}</span>
      <span class="ev-cal-name">${esc(e.name)}</span>
      <span class="ev-tag ${e.fe_type === '经济数据' ? 'm' : 'o'}">${esc(e.fe_type || '数据')}</span>
    </div>`;

  let html = '';
  if (!upcoming.length && !past.length) {
    html = `<div class="ev-empty"><b>暂无数据</b>日历里还没有中国的发布安排</div>`;
  } else {
    if (groups.today.length) {
      html += `<div class="ev-cal-group"><div class="ev-cal-group-title">今天 <span class="n">${groups.today.length} 项</span></div>${groups.today.map(row).join('')}</div>`;
    }
    if (groups.week.length) {
      html += `<div class="ev-cal-group"><div class="ev-cal-group-title">本周 <span class="n">${groups.week.length} 项</span></div>${groups.week.map(row).join('')}</div>`;
    }
    if (groups.later.length) {
      html += `<div class="ev-cal-group"><div class="ev-cal-group-title">更远 <span class="n">${groups.later.length} 项</span></div>${groups.later.map(row).join('')}</div>`;
    }
    if (past.length) {
      html += `<details class="ev-cal-group"><summary class="ev-cal-group-title" style="cursor:pointer">已发布 <span class="n">${past.length} 项（点击展开）</span></summary>
        ${past.slice().reverse().map(row).join('')}</details>`;
    }
  }
  $('#calHint').textContent = `只显示 CITY=中国，不含境外数据 · 共 ${items.length} 条`;
  card.innerHTML = html;
}

// ════════════════════════════════════════════════════════════════════════════
// 数据源
// ════════════════════════════════════════════════════════════════════════════
async function loadSources() {
  let r;
  try {
    r = await api('/api/sources');
  } catch (e) {
    $('#srcTable').innerHTML = `<div class="ev-empty"><b>读取失败</b>${esc(e.message)}</div>`;
    return;
  }
  const srcs = r.sources || [];
  $('#srcTable').innerHTML = `
    <table class="ev-src-table">
      <thead><tr><th>源</th><th>端点</th><th>状态</th><th>上次成功</th><th>上次错误</th><th>说明</th></tr></thead>
      <tbody>${srcs.map(s => {
        const ok = s.last_ok_at && !s.consecutive_fails;
        const st = ok
          ? `<span class="ev-dot ok"></span>正常`
          : (s.consecutive_fails ? `<span class="ev-dot bad"></span>失败 ${s.consecutive_fails} 次` : `<span class="ev-dot idle"></span>未同步`);
        return `<tr>
          <td><b>${esc(s.name)}</b><br><span style="color:var(--muted);font-size:11.5px">${esc(s.host)}</span></td>
          <td class="mono">${esc(s.endpoint)}</td>
          <td>${st}${s.cooling ? '<br><span class="ev-tag gray">冷却中</span>' : ''}${s.stale ? '<br><span class="ev-tag o">数据陈旧</span>' : ''}</td>
          <td>${esc(fmtTime(s.last_ok_at))}</td>
          <td style="color:var(--danger)">${s.last_error ? esc(s.last_error) : '—'}</td>
          <td style="color:var(--text-soft)">${esc(s.desc)}</td>
        </tr>`;
      }).join('')}</tbody>
    </table>`;

  // 口径与验证情况（含已剔除）
  let m = [];
  try { m = (await api('/api/metrics')).items || []; } catch (e) { /* 忽略 */ }
  const rejected = r.rejected || [];
  const verifyRow = (x, rej) => `
    <tr>
      <td><b>${esc(x.name)}</b><br><span class="mono">${esc(x.report_name || '')}</span></td>
      <td>${rej ? '<span class="ev-tag r">已剔除</span>' : (x.verify === 'ok' ? '<span class="ev-tag g">已验证</span>' : '<span class="ev-tag gray">未验证</span>')}</td>
      <td style="color:var(--text-soft)">${esc(x.verify_note || '—')}</td>
      <td>${x.official_url ? `<a href="${esc(x.official_url)}" target="_blank" rel="noopener">核对 ↗</a>` : '—'}</td>
    </tr>`;
  $('#verifyTable').innerHTML = `
    <table class="ev-src-table">
      <thead><tr><th>指标</th><th>准入状态</th><th>验证情况</th><th>核对入口</th></tr></thead>
      <tbody>${m.map(x => verifyRow(x, false)).join('')}${rejected.map(x => verifyRow(x, true)).join('')}</tbody>
    </table>
    <div class="ev-provenance">
      <b>准入规则：</b>每个数值字段必须先与同一期官方原文比对，数字对得上才进指标库。
      已剔除的口径保留在表里，是为了让人看见「为什么没有它」，而不是悄悄消失。
    </div>`;
}

// ════════════════════════════════════════════════════════════════════════════
// 设置
// ════════════════════════════════════════════════════════════════════════════
async function loadSettings() {
  try {
    const s = await api('/api/settings');
    $('#setEndpoint').value = s.rsshub_endpoint || '';
    $('#setInterval').value = s.sync_interval_minutes || 30;
    $('#setAuto').checked = !!s.auto_sync;
  } catch (e) {
    toast('读取设置失败：' + e.message, true);
  }
}

// ════════════════════════════════════════════════════════════════════════════
// 同步
// ════════════════════════════════════════════════════════════════════════════
async function doSync(force) {
  if (state.syncing) return;
  state.syncing = true;
  const btn = $('#btnSync');
  btn.disabled = true;
  btn.innerHTML = '<span class="ev-spinner" style="border-top-color:#fff"></span>同步中…';
  try {
    const r = await api('/api/sync?src=all' + (force ? '&force=1' : ''), { method: 'POST' });
    if (!r.started) { toast(r.reason || '已有同步在跑'); }
    else { toast('同步已启动，稍后自动刷新'); }
    await pollSync();
  } catch (e) {
    toast('同步失败：' + e.message, true);
  } finally {
    state.syncing = false;
    btn.disabled = false;
    btn.innerHTML = '<svg viewBox="0 0 24 24"><path d="M21 12a9 9 0 1 1-2.64-6.36"></path><path d="M21 3v6h-6"></path></svg>立即同步';
  }
}

async function pollSync() {
  for (let i = 0; i < 40; i++) {
    await new Promise(r => setTimeout(r, 1500));
    let s;
    try { s = await api('/api/sources'); } catch (e) { continue; }
    if (!s.syncing) {
      state.metrics = []; state.dates = [];
      await loadView(state.view);
      toast('同步完成');
      return;
    }
  }
  toast('同步仍在进行，稍后刷新');
}

// ════════════════════════════════════════════════════════════════════════════
// 搜索
// ════════════════════════════════════════════════════════════════════════════
async function doSearch(q) {
  q = (q || '').trim();
  if (!q) { toast('输入关键词再搜'); return; }
  let r;
  try { r = await api('/api/search?q=' + encodeURIComponent(q)); } catch (e) {
    toast('搜索失败：' + e.message, true); return;
  }
  const items = r.items || [], metrics = r.metrics || [];
  let html = '';
  if (metrics.length) {
    html += `<div class="card-title"><span>指标</span><span class="ct-sub">${metrics.length} 项</span></div>`;
    html += `<table class="ev-table"><thead><tr><th>指标</th><th>状态</th><th>口径</th></tr></thead><tbody>${
      metrics.map(m => `<tr><td>${esc(m.name)}</td><td>${m.verify === 'ok' ? '<span class="ev-tag g">已验证</span>' : '<span class="ev-tag gray">未验证</span>'}</td><td>${esc(m.verify_note || '')}</td></tr>`).join('')
    }</tbody></table>`;
  }
  if (items.length) {
    html += `<div class="card-title" style="margin-top:16px"><span>新闻联播条目</span><span class="ct-sub">${items.length} 条</span></div>`;
    html += items.map(it => `
      <div class="ev-xwlb-item">
        <span class="ev-xwlb-idx">${esc(it.date.slice(5))}</span>
        <span class="ev-xwlb-title">${esc(it.title)}${it.duration ? `<span class="ev-xwlb-dur">${esc(it.duration)}</span>` : ''}</span>
        <a class="ev-xwlb-link" href="${esc(it.url)}" target="_blank" rel="noopener">原文 ↗</a>
      </div>`).join('');
  }
  if (!html) html = `<div class="ev-empty"><b>没有找到</b>换个关键词试试</div>`;

  // 搜索结果固定落在概览页顶部（切页时不会丢）
  go('dashboard');
  const host = $('#view-dashboard');
  const old = $('#searchResult');
  if (old) old.remove();
  const box = document.createElement('div');
  box.className = 'card';
  box.id = 'searchResult';
  box.innerHTML = `<div class="card-title"><span>搜索「${esc(q)}」</span>
    <span class="ct-sub"><button class="btn btn-sm" id="btnCloseSearch">关闭</button></span></div>${html}`;
  host.insertBefore(box, host.firstChild);
  $('#btnCloseSearch').onclick = () => box.remove();
  box.scrollIntoView({ behavior: 'smooth', block: 'start' });
}

// ════════════════════════════════════════════════════════════════════════════
// 事件绑定
// ════════════════════════════════════════════════════════════════════════════
function bind() {
  $('#nav').addEventListener('click', e => {
    const btn = e.target.closest('.menu-item');
    if (btn) go(btn.dataset.view);
  });
  document.addEventListener('click', e => {
    const g = e.target.closest('[data-goto]');
    if (g) go(g.dataset.goto);
  });

  $('#btnCollapse').onclick = () => {
    const sb = $('#sidebar');
    sb.classList.toggle('is-collapsed');
    $('#collapseIcon').classList.toggle('flip', sb.classList.contains('is-collapsed'));
  };

  $('#btnSync').onclick = () => doSync(true);

  $('#btnSearchJump').onclick = () => {
    const inp = $('#globalSearch');
    inp.focus();
    inp.select();
  };

  const si = $('#globalSearch');
  si.addEventListener('keydown', e => {
    if (e.key === 'Enter') {
      e.preventDefault();
      doSearch(si.value);
    }
  });
  si.addEventListener('search', () => { if (si.value.trim()) doSearch(si.value); });

  $('#calRange').addEventListener('click', e => {
    const b = e.target.closest('.segment');
    if (!b) return;
    $$('#calRange .segment').forEach(x => x.classList.toggle('active', x === b));
    state.calDays = parseInt(b.dataset.days, 10) || 30;
    loadCalendar();
  });

  $('#btnSaveSettings').onclick = async () => {
    try {
      await api('/api/settings', {
        method: 'POST',
        body: JSON.stringify({
          rsshub_endpoint: $('#setEndpoint').value,
          sync_interval_minutes: parseInt($('#setInterval').value, 10),
          auto_sync: $('#setAuto').checked,
        }),
      });
      toast('设置已保存');
    } catch (e) { toast('保存失败：' + e.message, true); }
  };

  $('#btnClearCache').onclick = async () => {
    if (!confirm('清空本地缓存？下次同步会重新抓一遍联播 / 指标 / 日历。')) return;
    try {
      await api('/api/cache/clear', { method: 'POST' });
      state.metrics = []; state.dates = []; state.dash = null;
      toast('缓存已清空');
      loadView(state.view);
    } catch (e) { toast('清空失败：' + e.message, true); }
  };
}

// ════════════════════════════════════════════════════════════════════════════
// 启动
// ════════════════════════════════════════════════════════════════════════════
(async function init() {
  bind();
  const hash = (location.hash || '').replace('#', '');
  go(VIEW_META[hash] ? hash : 'dashboard');
})();
