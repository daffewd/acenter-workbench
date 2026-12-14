'use strict';

/**
 * QMT 模块：独立的实盘行情与交易页面。
 * 与现有 finacal 行情系统完全隔离，所有数据走 /api/qmt/* 接口。
 */

import { apiGet, apiPost } from './api.js';
import { showToast, fmt, fmtVol } from './utils.js';

// 内部状态
let _polling = null;
let _klineChart = null;
let _currentSymbol = null;
let _currentName = null;
let _currentPeriod = '1d';  // '1d' / '1m' / '5m' / '15m' / '30m' / '60m'

// ─────────────────────────────────────────────
// 初始化
// ─────────────────────────────────────────────

export async function initQmtView() {
  bindEvents();
  initQmtIncome();          // 实盘收益（每日本地快照）—— 不依赖网关状态，先渲染出来
  refreshBridge();          // 下单通道探针（内置策略桥在不在跑）
  await refreshStatus();
  // 如果网关未启动，自动启动一次
  const statusEl = document.getElementById('qmt-status-text');
  if (statusEl && !statusEl.dataset.autoStarted) {
    statusEl.dataset.autoStarted = '1';
    try {
      const data = await apiGet('/api/qmt/status');
      if (data && !data.gateway_started) {
        await apiPost('/api/qmt/start', {});
        await refreshStatus();
      }
    } catch (e) { /* 忽略，用户可手动重试 */ }
  }
}

function bindEvents() {
  const root = document.getElementById('view-qmt');
  if (!root || root.dataset.bound === '1') return;
  root.dataset.bound = '1';

  // 「QMT 连接」条已独立成 #view-qmtaccount（账号 tab），按钮绑定移至 bindAccountEvents
  bindAccountEvents();
  root.querySelector('#qmt-refresh-quotes').addEventListener('click', () => loadQuotes(true));
  root.querySelector('#qmt-query-account').addEventListener('click', onQueryAccount);
  root.querySelector('#qmt-query-positions').addEventListener('click', onQueryPositions);
  root.querySelector('#qmt-query-orders').addEventListener('click', onQueryOrders);
  root.querySelector('#qmt-query-log').addEventListener('click', onQueryTradeLog);
  root.querySelector('#qmt-place-order').addEventListener('click', onPlaceOrder);
  root.querySelector('#qmt-symbol-input').addEventListener('keydown', (e) => {
    if (e.key === 'Enter') loadQuotes(true);
  });
  // 周期切换
  root.querySelectorAll('.qmt-period-btn').forEach(btn => {
    btn.addEventListener('click', () => {
      root.querySelectorAll('.qmt-period-btn').forEach(b => b.classList.remove('active'));
      btn.classList.add('active');
      _currentPeriod = btn.dataset.period;
      if (_currentSymbol) {
        loadKline(_currentSymbol, _currentName);
      }
    });
  });
}

// ─────────────────────────────────────────────
// 状态
// ─────────────────────────────────────────────

// 「账号」视图（#view-qmtaccount）的连接按钮绑定（面板已从 #view-qmt 搬出，用全局查找）
let _accountBound = false;
function bindAccountEvents() {
  if (_accountBound) return;
  const startBtn = document.getElementById('qmt-start-btn');
  if (!startBtn) return;
  _accountBound = true;
  startBtn.addEventListener('click', onStart);
  document.getElementById('qmt-connect-btn').addEventListener('click', onConnect);
}

// 「账号」tab 独立入口：加载交易终端 / 东方财富启动器 + 顶部两块实盘收益
// 东财自选已迁到独立「东财自选」tab（static/modules/em.js）
export async function initQmtAccountView() {
  bindAccountEvents();
  loadTerminalLaunchers();
  startLauncherPoll();
  initAccountIncome();
}

// ─────────────────────────────────────────────
// 账号页「实盘收益」：QMT / 东财 两块
// 数据源 GET /api/account/realtime（routes/account.py 聚合，只读，不触发抓取）
// 口径差异写在每块的脚注里 —— 拿不到就说拿不到，不拿别的字段顶替。
// ─────────────────────────────────────────────

const _ACCT_EM_PERIODS = ['本周', '本月', '今年', '近一年', '至今'];
let _acctEmPeriod = '';        // '' = 自动挑第一个有数据的周期
let _acctEmData = null;
let _acctTimer = null;

export function initAccountIncome() {
  const refresh = document.getElementById('acct-income-refresh');
  if (refresh && refresh.dataset.bound !== '1') {
    refresh.dataset.bound = '1';
    refresh.addEventListener('click', async () => {
      refresh.disabled = true;
      // force=1：绕过 em_store 的失败冷却（默认 10 分钟）立刻重打一次东财。
      // 不然在客户端重新登录后点「刷新」还是看到旧快照，得等冷却过期。
      await loadAccountIncome(true);
      refresh.disabled = false;
    });
  }
  // 整块东财卡可点 → 打开「东财收益」页（收益日历 + 每日贡献）
  const emCard = document.getElementById('acct-em-card');
  if (emCard && emCard.dataset.bound !== '1') {
    emCard.dataset.bound = '1';
    emCard.classList.add('clickable');
    emCard.addEventListener('click', () => {
      import('./nav.js').then(m => m.switchFeature('emprofit')).catch(() => {});
    });
  }
  // QMT 卡 → QMT 行情页（账户/持仓/委托都在那儿）
  const qmtCard = document.getElementById('acct-qmt-card');
  if (qmtCard && qmtCard.dataset.bound !== '1') {
    qmtCard.dataset.bound = '1';
    qmtCard.classList.add('clickable');
    qmtCard.addEventListener('click', () => {
      import('./nav.js').then(m => m.switchFeature('qmt')).catch(() => {});
    });
  }
  loadAccountIncome();
  // 30s 轮询：只在账号页可见时才查（网关/登录状态随时可能变）
  if (!_acctTimer) {
    _acctTimer = setInterval(() => {
      const el = document.getElementById('view-qmtaccount');
      if (el && el.offsetParent !== null) loadAccountIncome();
    }, 30000);
  }
}

async function loadAccountIncome(force = false) {
  const qmtBody = document.getElementById('acct-qmt-body');
  const emBody = document.getElementById('acct-em-body');
  if (!qmtBody || !emBody) return;
  try {
    const j = await apiGet('/api/account/realtime' + (force ? '?force=1' : ''));
    renderAcctQmt((j && j.qmt) || {});
    _acctEmData = (j && j.em) || {};
    renderAcctEm();
  } catch (e) {
    _setAcctBadge('acct-qmt-badge', 'err', '接口异常');
    _setAcctBadge('acct-em-badge', 'err', '接口异常');
    _setEmAuth({ ok: false, msg: '接口异常：' + e.message });
    qmtBody.innerHTML = `<div class="acct-income-empty">读取失败：${e.message}</div>`;
    emBody.innerHTML = `<div class="acct-income-empty">读取失败：${e.message}</div>`;
  }
}

/* 东财客户端登录态：只有接口真取到当天数据（未过期）才算「有效」。
   cookie 在库里但服务端会话过期时，后端会把 stale 置 true，这里就显示失效。 */
function _setEmAuth(d) {
  const el = document.getElementById('acct-em-auth');
  if (!el) return;
  const ok = !!(d && d.ok && !d.stale);
  el.className = 'acct-em-auth ' + (ok ? 'ok' : 'err');
  el.textContent = ok ? '登录态有效' : '登录态失效';
  el.title = ok
    ? '东财客户端登录态可用：cookie 与服务端会话均有效'
    : `东财客户端登录态不可用${d && d.msg ? '：' + d.msg : '（客户端未登录 / cookie 失效，需在客户端打开一次「收益分析」页）'}`;
}

function _setAcctBadge(id, cls, text) {
  const el = document.getElementById(id);
  if (!el) return;
  el.className = 'acct-income-badge' + (cls ? ' ' + cls : '');
  el.textContent = text;
}

function _money(v, digits = 2) {
  if (typeof v !== 'number' || !isFinite(v)) return '—';
  return v.toLocaleString('zh-CN', { minimumFractionDigits: digits, maximumFractionDigits: digits });
}

function _signed(v, digits = 2) {
  if (typeof v !== 'number' || !isFinite(v)) return '—';
  return (v > 0 ? '+' : (v < 0 ? '-' : '')) + _money(Math.abs(v), digits);
}

function _trendCls(v) {
  return (typeof v === 'number' && v !== 0) ? (v > 0 ? 'up' : 'down') : '';
}

function _hms(ts) {
  if (!ts) return '—';
  const d = new Date(ts * 1000);
  const pad = n => String(n).padStart(2, '0');
  return `${pad(d.getMonth() + 1)}-${pad(d.getDate())} ${pad(d.getHours())}:${pad(d.getMinutes())}`;
}

function _metric(k, v, { cls = '', sub = '', big = false } = {}) {
  return `<div class="acct-income-metric">
    <div class="k">${k}</div>
    <div class="v${big ? ' big' : ''} ${cls}">${v}</div>
    ${sub ? `<div class="s">${sub}</div>` : ''}
  </div>`;
}

// 本月交易日热力条：一天一格，红涨绿跌，hover 看日期与金额（完整日历在「东财收益」页）
function _acctHeat(days) {
  if (!Array.isArray(days) || !days.length) return '';
  const cells = days.map(d => {
    const p = d.profit;
    const cls = (typeof p === 'number' && p !== 0) ? (p > 0 ? 'win' : 'loss') : 'flat';
    const tip = `${d.date} ${typeof p === 'number' ? (p > 0 ? '+' : '') + p.toFixed(2) : '0.00'}`;
    return `<i class="acct-heat-cell ${cls}" title="${tip}"></i>`;
  }).join('');
  return `<div class="acct-heat">
    <span class="acct-heat-label">本月日盈亏</span>
    <span class="acct-heat-cells">${cells}</span>
  </div>`;
}

function renderAcctQmt(d) {
  const body = document.getElementById('acct-qmt-body');
  if (!body) return;
  if (!d.ok) {
    const map = {
      no_gateway: ['warn', '网关未启动'],
      no_client: ['warn', '未连接'],
      error: ['err', '查询失败'],
    };
    const [cls, txt] = map[d.state] || ['err', '不可用'];
    const lk = d.last_known;
    // 连不上但手上有「上次已知」资产 → 灰显给个数，别留一片空白。
    // 每一格都写清「非实时 / 上次已知」，不当实时值用。
    if (lk && typeof lk.total_asset === 'number') {
      const when = lk.asof_text || _hms(lk.asof) || '—';
      // 副标只放「月-日 时:分」，整串带年份在窄列里会折成两行
      const shortWhen = String(when).replace(/^\d{4}-/, '');
      const cnt = (typeof lk.position_count === 'number') ? lk.position_count : null;
      const cntSub = cnt === 0 ? '空仓' : (cnt == null ? '上次已知' : cnt + ' 只');
      _setAcctBadge('acct-qmt-badge', 'warn',
        '未连接 · 上次已知' + (lk.account_id ? ' · ' + lk.account_id : ''));
      body.innerHTML = `<div class="acct-income-metrics">
        ${_metric('总资产（元）', _money(lk.total_asset), { big: true, sub: '非实时 · ' + shortWhen })}
        ${_metric('可用资金', _money(lk.cash), { sub: '上次已知' })}
        ${_metric('持仓市值', _money(lk.market_value), { sub: cntSub })}
        ${_metric('持仓浮盈', _signed(lk.float_profit), { cls: _trendCls(lk.float_profit), sub: '成本基准' })}
      </div>
      <div class="acct-income-foot">
        未能实时读取：${d.msg || txt} · 来源 ${lk.source_label || '—'} · 更新于 ${when}<br>
        上面是上次核对的资产，<b>不是实时值</b>；当日盈亏/累计收益要等实时通道打通才可信，此处不填。
      </div>`;
      return;
    }
    _setAcctBadge('acct-qmt-badge', cls, txt + (d.account_id ? ' · ' + d.account_id : ''));
    body.innerHTML = `<div class="acct-income-empty">
      <b>拉不到 QMT 实盘数据</b>：${d.msg || '未知原因'}<br>
      读取前提是「QMT 客户端已登录交易账号 + 网关在线」：在下方「交易终端」点 <b>QMT 实盘</b> 启动客户端并登录，
      再点本卡右上「刷新」。客户端没登录时不编数字。
    </div>`;
    return;
  }
  _setAcctBadge('acct-qmt-badge', 'ok', '已连接' + (d.account_id ? ' · ' + d.account_id : ''));
  const daySub = d.day_profit != null
    ? `相对 ${d.day_profit_base} 资产`
    : '需昨日快照，明日起可用';
  const cumSub = d.cum_profit != null
    ? `自 ${d.since} 首次记录`
    : '需历史快照积累';
  const floatSub = d.float_profit != null
    ? `成本基准 · ${typeof d.float_profit_pct === 'number' ? (d.float_profit_pct > 0 ? '+' : '') + d.float_profit_pct.toFixed(2) + '%' : '—'}`
    : (d.positions_error ? '持仓查询失败' : '空仓');
  body.innerHTML = `<div class="acct-income-metrics">
    ${_metric('总资产（元）', _money(d.total_asset), { big: true })}
    ${_metric('当日盈亏', _signed(d.day_profit), { big: true, cls: _trendCls(d.day_profit), sub: daySub })}
    ${_metric('累计收益', _signed(d.cum_profit), { cls: _trendCls(d.cum_profit), sub: cumSub })}
    ${_metric('持仓浮盈', _signed(d.float_profit), { cls: _trendCls(d.float_profit), sub: floatSub })}
  </div>
  <div class="acct-income-foot">
    持仓市值 ${_money(d.market_value)} · 可用资金 ${_money(d.cash)} · 持仓 ${d.position_count} 只
    · 快照 ${d.snap_days || 0} 天 · 更新于 ${_hms(d.asof)}<br>
    当日/累计收益 = 每日资产快照差分（xtquant 资产接口不返回收益字段，故不臆造）
  </div>`;
}

function renderAcctEm() {
  const body = document.getElementById('acct-em-body');
  const pills = document.getElementById('acct-em-pills');
  const d = _acctEmData || {};
  _setEmAuth(d);

  // ── 路径 A：结构化数据（api = 直连接口 / store = 本地每日快照） ──
  if (d.ok && (d.source === 'api' || d.source === 'store')) {
    const isStore = d.source === 'store';
    if (pills) pills.innerHTML = '';
    _setAcctBadge('acct-em-badge', d.stale ? 'warn' : 'ok',
      d.stale ? '快照过期' : (isStore ? '本地快照' : '接口直连'));
    const mLabel = d.month ? `${Number(d.month.slice(0, 4))}年${Number(d.month.slice(4, 6))}月` : '本月';
    // 🔴 快照不是**今天**的时候，「当日收益」这一格必须留空（—）。
    // 把 11-06 那天的盈亏摆在「当日收益」上，哪怕小字标了日期，看着就是
    // 「今天亏了 1990」—— 那是编数。宁可空着，也不拿旧快照顶当日。
    const _todayStr = new Date().toLocaleDateString('sv-SE');
    const dayIsToday = !d.snap_date || d.snap_date === _todayStr;
    const dayProfit = dayIsToday ? d.today_profit : null;
    const daySub = !dayIsToday ? `今日无数据（截至 ${d.snap_date}）`
      : (d.today_profit == null ? '今晚结算后才有' : '今日实时');
    const asOf = dayIsToday ? '' : ` · 截至 ${d.snap_date}`;
    const win = `${d.win_days || 0} 涨 / ${d.loss_days || 0} 跌`;
    const contrib = (d.contrib || []).filter(x => Math.abs(x.profit || 0) > 0).slice(0, 3);
    const contribTxt = contrib.length
      ? contrib.map(x => `<span class="${_trendCls(x.profit)}">${x.name || x.code} ${_signed(x.profit)}</span>`).join(' · ')
      : (dayIsToday ? '当日无明细' : '无明细');
    body.innerHTML = `<div class="acct-income-metrics">
      ${_metric('本月收益', _signed(d.month_profit), { big: true, cls: _trendCls(d.month_profit), sub: `${mLabel} · ${d.trading_days || 0} 个交易日${asOf}` })}
      ${_metric('当日收益', _signed(dayProfit), { big: true, cls: _trendCls(dayProfit), sub: daySub })}
      ${_metric('累计收益', _signed(d.total_profit), { cls: _trendCls(d.total_profit), sub: (d.start_date ? `自 ${d.start_date}` : '') + asOf })}
      ${_metric('累计收益率', typeof d.total_rate === 'number' ? `${d.total_rate > 0 ? '+' : ''}${d.total_rate.toFixed(2)}%` : '—', { cls: _trendCls(d.total_rate), sub: '本金基准' + asOf })}
    </div>
    ${_acctHeat(d.days)}
    <div class="acct-income-foot">
      本月 ${win} · ${dayIsToday ? '当日贡献' : '快照日贡献'}：${contribTxt}<br>
      ${isStore
        ? `本地每日快照${d.snap_date ? '（' + d.snap_date + '）' : ''} · 与桌面卡片同源，不抓屏`
        : '直连 jywgmix.18.cn 收益分析接口（读客户端登录态，不抓屏）'} · 更新于 ${_hms(d.asof)}
      ${d.stale && d.msg ? `<br><span style="color:var(--text3);">没刷新的原因：${d.msg}</span>` : ''}
    </div>`;
    return;
  }

  // ── 路径 B：回落读屏 OCR 缓存 ──
  if (!d.ok) {
    _setAcctBadge('acct-em-badge', d.state === 'empty' ? 'warn' : 'err',
      d.state === 'empty' ? '暂无数据' : '读取失败');
    if (pills) pills.innerHTML = '';
    body.innerHTML = `<div class="acct-income-empty">
      <b>拉不到东财收益</b>：${d.msg || ''}<br>
      接口要「客户端已登录」+ 同用户进程（读它 CEF 里的登录 cookie）。在客户端重新登录后再点右上「刷新」。
    </div>`;
    return;
  }
  const periods = d.periods || {};
  const avail = _ACCT_EM_PERIODS.filter(p => periods[p]);
  if (!_acctEmPeriod || !periods[_acctEmPeriod]) _acctEmPeriod = avail[0] || _ACCT_EM_PERIODS[0];
  const cur = periods[_acctEmPeriod];

  if (pills) {
    pills.innerHTML = _ACCT_EM_PERIODS.map(p => {
      const has = !!periods[p];
      return `<button class="qmt-period-btn${p === _acctEmPeriod ? ' active' : ''}${has ? '' : ' is-off'}"
        data-p="${p}" title="${has ? '' : '该周期未解析到数据'}">${p}</button>`;
    }).join('');
    pills.querySelectorAll('button').forEach(b => b.addEventListener('click', () => {
      _acctEmPeriod = b.dataset.p;
      renderAcctEm();
    }));
  }

  _setAcctBadge('acct-em-badge', d.stale ? 'warn' : 'ok',
    d.stale ? '数据已过期' : '缓存有效');

  const pct = v => (typeof v === 'number' ? `${v > 0 ? '+' : ''}${v.toFixed(2)}%` : '—');
  // OCR 缓存的过期天数按实际算（以前硬编码「已超 1 天」，实际可能已经十天半个月）
  const _ageDays = ts => {
    if (!ts) return 0;
    return Math.max(0, Math.floor((Date.now() / 1000 - ts) / 86400));
  };
  const age = _ageDays(d.grabbed_at);
  if (!cur) {
    body.innerHTML = `<div class="acct-income-empty">「${_acctEmPeriod}」这个周期没有数据。</div>`;
    return;
  }
  body.innerHTML = `<div class="acct-income-metrics">
    ${_metric(`${_acctEmPeriod}收益率`, pct(cur.rate), { big: true, cls: _trendCls(cur.rate) })}
    ${_metric('总收益（元）', _signed(cur.total), { big: true, cls: _trendCls(cur.total) })}
    ${_metric('跑赢上证指数', pct(cur.vs_sh), { cls: _trendCls(cur.vs_sh) })}
    ${_metric('战胜投资者', pct(cur.beat_investors))}
  </div>
  <div class="acct-income-foot">
    交易胜率 ${pct(cur.win_rate)} · 清仓 ${cur.closed != null ? cur.closed : '—'} 次 · 抓取于 ${_hms(d.grabbed_at)}
    ${age >= 1 ? ` · <b>已超 ${age} 天</b>` : (d.stale ? ' · <b>已过期</b>' : '')}<br>
    ${d.note || '客户端「收益分析」页读屏 OCR'}
    ${d.msg ? `<br><span style="color:var(--text3);">回落原因：${d.msg}</span>` : ''}
  </div>`;
}

// ─────────────────────────────────────────────
// 交易终端启动器（QMT/PTrade 模拟、实盘）
// ─────────────────────────────────────────────

const _LAUNCH_ICON = '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"'
  + ' stroke-linecap="round" stroke-linejoin="round">'
  + '<path d="M5 4.6v14.8L19 12 5 4.6Z" fill="currentColor" stroke="none"/></svg>';

// 终端 logo：直接用本机已装客户端自带的图标（tools/extract_exe_icon.py 从 exe 资源里抽的），
// 比通用播放三角好认。没配到 logo 的终端回落到 _LAUNCH_ICON。
const _LAUNCH_LOGO = {
  qmt_sim: 'static/img/terminal-qmt.png',
  qmt_live: 'static/img/terminal-qmt.png',
  ptrade_sim: 'static/img/terminal-ptrade.png',
  ptrade_live: 'static/img/terminal-ptrade.png',
  em_client: 'static/img/terminal-em.png',
  em_juejin: 'static/img/terminal-juejin.png',
  emc_client: 'static/img/terminal-emc.png',
  emtfast: 'static/img/terminal-em.png',
};

// EMT 极速柜台没有独立桌面程序：作为「东方财富」第 4 张卡片，点击展开极速柜台面板
const _EMT_CARD = {
  id: 'emtfast', name: 'EMT 极速柜台', group: '东方财富',
  exists: true, running: false, emt: true,
};

// 启动器分组 → 各自的网格容器（与 index.html 中 #view-qmtaccount 的面板一一对应）
const _LAUNCH_GRIDS = [
  { group: '交易终端', gid: 'qmt-launcher-grid' },
  { group: '东方财富', gid: 'em-launcher-grid' },
];

let _launcherSig = '';        // 上次渲染的状态指纹，避免轮询时无谓重绘
let _launcherTimer = null;

async function loadTerminalLaunchers() {
  const grids = _LAUNCH_GRIDS
    .map(g => ({ ...g, el: document.getElementById(g.gid) }))
    .filter(g => g.el);
  if (!grids.length) return;
  let items = [];
  try {
    // apiGet 已解包 {code,data}，返回的就是数组本身
    items = (await apiGet('/api/terminal/launchers')) || [];
  } catch (e) {
    grids.forEach(g => { g.el.innerHTML = '<div style="color:var(--text3);font-size:12px;">启动器列表加载失败</div>'; });
    return;
  }
  // 状态没变就不重绘，免得 5 秒一次的轮询把 hover 效果打断
  const sig = items.map(t => `${t.id}:${t.exists}:${t.running}`).join('|');
  if (sig === _launcherSig && grids.every(g => g.el.children.length)) return;
  _launcherSig = sig;

  // 同一 exe 被多个条目共用（PTrade 模拟/实盘是同一个客户端，登录时选站点）：
  // 只让第一个条目亮「运行中」+ 绿点，后续条目显示「同一客户端已启动」，
  // 否则看起来像同时登录了两个程序。
  const firstByExe = {};
  items.forEach(t => { if (t.exe && !(t.exe in firstByExe)) firstByExe[t.exe] = t.id; });
  const nameOf = id => (items.find(x => x.id === id) || {}).name || '';

  const cardHtml = t => {
    const cls = t.exists ? 'terminal-launcher' : 'terminal-launcher disabled';
    const running = !!t.running && t.exists;
    const shared = running && firstByExe[t.exe] !== t.id;
    const status = t.emt
      ? '点击打开面板'
      : (!t.exists
        ? '未配置路径'
        : (shared ? '同一客户端已启动' : (running ? '运行中' : '未运行 · 点击启动')));
    const logo = _LAUNCH_LOGO[t.id];
    const icon = logo
      ? `<span class="tl-icon has-logo"><img src="${logo}" alt="" loading="lazy"></span>`
      : `<span class="tl-icon">${_LAUNCH_ICON}</span>`;
    // 右上角绿点：只有真的检测到进程在跑才亮（共用客户端的后续条目不亮）
    const dot = (running && !shared) ? '<span class="tl-dot" title="进程运行中"></span>' : '';
    // 悬浮提示：显示启动的是哪个程序 + 完整 exe 路径
    const tip = t.emt
      ? '打开东财 EMT 极速柜台面板（C API 直连交易柜台）'
      : (!t.exists
        ? '路径未配置，可编辑 backend/data/terminal_launchers.json'
        : (shared
          ? `${t.name}（与「${nameOf(firstByExe[t.exe])}」共用同一客户端，登录时选站点）\n${t.exe}`
          : `启动 ${t.name}\n${t.exe}`));
    return `<div class="${cls}" data-tid="${t.id}" title="${tip}">
      ${dot}${icon}
      <span><div class="tl-name">${t.name}</div><div class="tl-status${running ? ' running' : ''}">${status}</div></span>
    </div>`;
  };

  grids.forEach(g => {
    // 没带 group 的旧数据一律归入「交易终端」
    const list = items.filter(t => (t.group || '交易终端') === g.group);
    // 东方财富补第 4 张 EMT 卡片，与上方「交易终端」一样一行 4 个、等宽
    if (g.group === '东方财富') list.push(_EMT_CARD);
    g.el.innerHTML = list.map(cardHtml).join('');
    if (!g.el.dataset.clickBound) {
      g.el.dataset.clickBound = '1';
      g.el.addEventListener('click', onLauncherClick);
    }
  });
}

// 启动时后台预取启动器列表，打开账号页即可立即显示卡片（避免面板先空一会儿）
export function prefetchTerminalLaunchers() {
  return loadTerminalLaunchers();
}

// 轮询运行状态：终端是用户在桌面自己开关的，不轮询的话绿点永远不会变。
// 只在卡片可见时发请求，切走了就空转一次不查。
function startLauncherPoll() {
  if (_launcherTimer) return;
  _launcherTimer = setInterval(() => {
    const visible = _LAUNCH_GRIDS.some(g => {
      const el = document.getElementById(g.gid);
      return el && el.offsetParent !== null;
    });
    if (visible) loadTerminalLaunchers();
  }, 5000);
}

async function onLauncherClick(e) {
  const card = e.target.closest('.terminal-launcher');
  if (!card || card.classList.contains('disabled')) {
    if (card) showToast('未配置该终端的 exe 路径（backend/data/terminal_launchers.json）', 'error');
    return;
  }
  // EMT 极速柜台卡片：不是启动桌面程序，而是展开/收起柜台面板
  if (card.dataset.tid === 'emtfast') {
    const m = await import('./emtfast.js');
    m.toggleEmtFastPanel();
    return;
  }
  try {
    const j = await apiPost('/api/terminal/launch', { id: card.dataset.tid });
    showToast(j.msg || '已发送启动指令');
    setTimeout(loadTerminalLaunchers, 2500);
  } catch (err) {
    showToast('启动失败: ' + err.message, 'error');
  }
}

export async function refreshStatus() {
  const el = document.getElementById('qmt-status-text');
  // 「QMT 连接」卡片已从账号页移除：状态元素不存在时静默跳过（网关在进 QMT行情 时自启）
  if (!el) return;
  const btnConnect = document.getElementById('qmt-connect-btn');
  try {
    const data = await apiGet('/api/qmt/status');
    const gw = data.gateway_started ? '已启动' : '未启动';
    // 网关未启动 = 红色错误；交易未连接 = 灰色中性（看行情不需要交易通道）
    const gwCls = data.gateway_started ? 'ok' : 'err';
    const connCls = data.connected ? 'ok' : 'warn';
    const connText = data.connected ? '交易已连接' : '交易未连接';
    const acc = data.account_id ? ` (${data.account_id})` : '';
    el.innerHTML = `<span class="qmt-badge ${gwCls}">网关 ${gw}</span>` +
                   `<span class="qmt-badge ${connCls}">${connText}${acc}</span>`;
    btnConnect.disabled = !data.gateway_started;
    if (data.last_error) {
      el.innerHTML += `<span class="qmt-err">${data.last_error}</span>`;
    }
  } catch (e) {
    el.innerHTML = `<span class="qmt-badge err">状态查询失败</span>`;
  }
}

async function onStart() {
  showToast('正在启动 QMT 网关...');
  try {
    await apiPost('/api/qmt/start', {});
    showToast('网关已启动');
    await refreshStatus();
  } catch (e) {
    showToast('启动失败: ' + e.message);
  }
}

async function onConnect() {
  const accountId = document.getElementById('qmt-account-input').value.trim();
  showToast('正在连接 QMT 客户端...');
  try {
    await apiPost('/api/qmt/connect', { account_id: accountId });
    showToast('已连接');
    await refreshStatus();
  } catch (e) {
    showToast('连接失败: ' + e.message);
  }
}

// ─────────────────────────────────────────────
// 行情
// ─────────────────────────────────────────────

export async function loadQuotes(manual = false) {
  const input = document.getElementById('qmt-symbol-input').value.trim();
  if (!input) {
    if (manual) showToast('请输入股票代码');
    return;
  }
  const symbols = input.split(/[,，\s]+/).filter(Boolean);
  const tbody = document.querySelector('#qmt-quotes-table tbody');
  tbody.innerHTML = '<tr data-loading-text><td colspan="7" class="hint">加载中...</td></tr>';
  try {
    const data = await apiGet('/api/qmt/quotes?symbols=' + encodeURIComponent(symbols.join(',')));
    const rows = Object.values(data || {});
    if (!rows.length) {
      tbody.innerHTML = '<tr><td colspan="7" class="hint">无数据</td></tr>';
      return;
    }
    tbody.innerHTML = rows.map(r => {
      const pctClass = r.change_pct > 0 ? 'up' : (r.change_pct < 0 ? 'down' : '');
      const pctSign = r.change_pct > 0 ? '+' : '';
      return `<tr>
        <td>${r.symbol}</td>
        <td>${r.name || '-'}</td>
        <td>${fmt(r.price)}</td>
        <td class="${pctClass}">${pctSign}${r.change_pct.toFixed(2)}%</td>
        <td>${fmt(r.open)}</td>
        <td>${fmt(r.high)} / ${fmt(r.low)}</td>
        <td>${fmtVol(r.volume)}</td>
      </tr>`;
    }).join('');
    // 点击行加载 K 线
    tbody.querySelectorAll('tr').forEach((tr, i) => {
      tr.style.cursor = 'pointer';
      tr.onclick = () => loadKline(rows[i].symbol, rows[i].name);
    });
  } catch (e) {
    tbody.innerHTML = `<tr><td colspan="7" class="hint err">${e.message}</td></tr>`;
  }
}

async function loadKline(symbol, name) {
  _currentSymbol = symbol;
  _currentName = name;
  const chartEl = document.getElementById('qmt-kline-chart');
  const titleEl = document.getElementById('qmt-kline-title');
  const periodLabel = {
    '1d': '日K线', '1m': '1分钟', '5m': '5分钟',
    '15m': '15分钟', '30m': '30分钟', '60m': '60分钟',
  }[_currentPeriod] || _currentPeriod;
  titleEl.textContent = `${name || symbol} ${periodLabel}（前复权）`;
  if (!_klineChart) {
    _klineChart = echarts.init(chartEl);
    window.addEventListener('resize', () => _klineChart && _klineChart.resize());
  }
  _klineChart.showLoading();
  try {
    let bars;
    if (_currentPeriod === '1d') {
      bars = await apiGet(`/api/qmt/kline?symbol=${symbol}&days=60`);
      bars = (bars || []).map(b => ({ ...b, time: b.date }));
    } else {
      // 分时：1日只看当日，多日时拉 5 天保证有数据
      const days = _currentPeriod === '1m' ? 1 : 3;
      bars = await apiGet(`/api/qmt/kline_min?symbol=${symbol}&period=${_currentPeriod}&days=${days}`);
    }
    if (!bars || !bars.length) {
      _klineChart.hideLoading();
      _klineChart.setOption({ title: { text: '无数据', left: 'center', top: 'middle' } }, true);
      return;
    }
    const times = bars.map(b => b.time);
    const ohlc = bars.map(b => [b.open, b.close, b.low, b.high]);
    const volumes = bars.map(b => b.volume);
    _klineChart.hideLoading();
    _klineChart.setOption({
      tooltip: { trigger: 'axis', axisPointer: { type: 'cross' } },
      legend: { data: ['K线', '成交量'], top: 0 },
      grid: [
        { left: '8%', right: '5%', top: 30, height: '55%' },
        { left: '8%', right: '5%', top: '72%', height: '18%' },
      ],
      xAxis: [
        { type: 'category', data: times, scale: true, boundaryGap: false,
          axisLine: { onZero: false }, splitLine: { show: false }, min: 'dataMin', max: 'dataMax' },
        { type: 'category', gridIndex: 1, data: times, scale: true, boundaryGap: false,
          axisLabel: { show: false } },
      ],
      yAxis: [
        { scale: true, splitArea: { show: true } },
        { gridIndex: 1, splitNumber: 2 },
      ],
      series: [
        { name: 'K线', type: 'candlestick', data: ohlc,
          itemStyle: { color: '#ef4444', color0: '#22c55e', borderColor: '#ef4444', borderColor0: '#22c55e' } },
        { name: '成交量', type: 'bar', xAxisIndex: 1, yAxisIndex: 1, data: volumes,
          itemStyle: { color: '#94a3b8' } },
      ],
    }, true);
  } catch (e) {
    _klineChart.hideLoading();
    showToast('K线加载失败: ' + e.message);
  }
}

// ─────────────────────────────────────────────
// 账户与持仓
// ─────────────────────────────────────────────

async function onQueryAccount() {
  const el = document.getElementById('qmt-account-info');
  el.innerHTML = '';
  try {
    const data = await apiGet('/api/qmt/account');
    const profitClass = data.position_profit >= 0 ? 'up' : 'down';
    const profitSign = data.position_profit >= 0 ? '+' : '';
    el.innerHTML = `
      <div class="summary-card">
        <div class="summary-label">总资产</div>
        <div class="summary-value">${fmt(data.total_asset)}</div>
      </div>
      <div class="summary-card">
        <div class="summary-label">可用资金</div>
        <div class="summary-value">${fmt(data.available)}</div>
      </div>
      <div class="summary-card">
        <div class="summary-label">持仓市值</div>
        <div class="summary-value">${fmt(data.market_value)}</div>
      </div>
      <div class="summary-card">
        <div class="summary-label">冻结资金</div>
        <div class="summary-value">${fmt(data.frozen)}</div>
      </div>
      <div class="summary-card">
        <div class="summary-label">持仓盈亏</div>
        <div class="summary-value ${profitClass}">${profitSign}${fmt(data.position_profit)}</div>
        <div class="summary-sub">账户 ${data.account_id || '-'}</div>
      </div>`;
  } catch (e) {
    el.innerHTML = `<div class="qmt-empty">${e.message}（请先点「连接 QMT」）</div>`;
  }
}

async function onQueryPositions() {
  const tbody = document.querySelector('#qmt-positions-table tbody');
  tbody.innerHTML = '<tr><td colspan="6" class="hint">查询中...</td></tr>';
  try {
    const data = await apiGet('/api/qmt/positions');
    if (!data || !data.length) {
      tbody.innerHTML = '<tr><td colspan="6" class="hint">无持仓</td></tr>';
      return;
    }
    tbody.innerHTML = data.map(p => {
      const pctClass = p.profit >= 0 ? 'up' : 'down';
      return `<tr>
        <td>${p.symbol}</td>
        <td>${p.volume}</td>
        <td>${p.can_use_volume}</td>
        <td>${fmt(p.avg_price)}</td>
        <td>${fmt(p.market_value)}</td>
        <td class="${pctClass}">${fmt(p.profit)} (${p.profit_pct.toFixed(2)}%)</td>
      </tr>`;
    }).join('');
  } catch (e) {
    tbody.innerHTML = `<tr><td colspan="6" class="hint err">${e.message}</td></tr>`;
  }
}

async function onQueryOrders() {
  const tbody = document.querySelector('#qmt-orders-table tbody');
  tbody.innerHTML = '<tr><td colspan="7" class="hint">查询中...</td></tr>';
  try {
    const data = await apiGet('/api/qmt/orders');
    if (!data || !data.length) {
      tbody.innerHTML = '<tr><td colspan="7" class="hint">无委托</td></tr>';
      return;
    }
    tbody.innerHTML = data.map(o => `
      <tr>
        <td>${o.order_id}</td>
        <td>${o.symbol}</td>
        <td class="${o.side === 'buy' ? 'up' : 'down'}">${o.side === 'buy' ? '买入' : '卖出'}</td>
        <td>${fmt(o.price)}</td>
        <td>${o.quantity}</td>
        <td>${o.traded}</td>
        <td>${o.status}</td>
      </tr>`).join('');
  } catch (e) {
    tbody.innerHTML = `<tr><td colspan="7" class="hint err">${e.message}</td></tr>`;
  }
}

async function onQueryTradeLog() {
  const tbody = document.querySelector('#qmt-log-table tbody');
  tbody.innerHTML = '<tr><td colspan="7" class="hint">查询中...</td></tr>';
  try {
    const data = await apiGet('/api/qmt/trade_log');
    if (!data || !data.length) {
      tbody.innerHTML = '<tr><td colspan="7" class="hint">无记录</td></tr>';
      return;
    }
    tbody.innerHTML = data.map(l => `
      <tr>
        <td>${l.created_at || ''}</td>
        <td>${l.symbol}</td>
        <td class="${l.side === 'buy' ? 'up' : 'down'}">${l.side === 'buy' ? '买入' : '卖出'}</td>
        <td>${fmt(l.price)}</td>
        <td>${l.quantity}</td>
        <td>${fmt(l.amount)}</td>
        <td>${l.status} ${l.message || ''}</td>
      </tr>`).join('');
  } catch (e) {
    tbody.innerHTML = `<tr><td colspan="7" class="hint err">${e.message}</td></tr>`;
  }
}

// ─────────────────────────────────────────────
// 下单
// ─────────────────────────────────────────────

async function onPlaceOrder() {
  const symbol = document.getElementById('qmt-order-symbol').value.trim();
  const side = document.getElementById('qmt-order-side').value;
  const price = parseFloat(document.getElementById('qmt-order-price').value);
  const quantity = parseInt(document.getElementById('qmt-order-quantity').value);
  const orderType = document.getElementById('qmt-order-type').value;
  const confirm = document.getElementById('qmt-order-confirm').checked;

  if (!symbol) return showToast('请输入代码');
  if (!side) return showToast('请选择方向');
  if (!price || price <= 0) return showToast('请输入价格');
  if (!quantity || quantity <= 0) return showToast('请输入数量');
  if (quantity % 100 !== 0) return showToast('数量必须是 100 的整数倍');
  if (!confirm) return showToast('请勾选"确认实盘下单"');

  const amount = price * quantity;
  if (!window.confirm(`确认实盘${side === 'buy' ? '买入' : '卖出'} ${symbol} ${quantity}股 @ ${price}，金额 ${amount.toFixed(2)} 元？`)) {
    return;
  }

  // 通道 1：xtquant（网关 + miniQMT 权限）。本账户没有 miniQMT 权限，
  // 常态是失败；失败后不弹错，直接退到通道 2，并在 toast 里说清走的是哪条。
  let firstErr = '';
  try {
    const data = await apiPost('/api/qmt/place_order', {
      symbol, side, price, quantity, order_type: orderType, confirm: true
    });
    showToast(`下单成功（xtquant），订单号: ${data.order_id}`);
    setTimeout(onQueryOrders, 1000);
    setTimeout(onQueryTradeLog, 1000);
    return;
  } catch (e) {
    firstErr = e.message || '未知错误';
  }

  // 通道 2：QMT 内置策略文件桥（策略跑在客户端进程里，绕开 miniQMT 权限）。
  // 只是「入队」，真正下单在策略的 5s 定时器里发生，所以必须等 ack，不能报成功。
  try {
    const r = await apiPost('/api/qmt/bridge/order', {
      symbol, side, price, qty: quantity, confirm: true
    });
    const id = r.req_id || '';
    if (r.bridge_alive) {
      showToast(`已入队内置策略桥 ${id}，约 5s 内执行（xtquant 不可用：${firstErr}）`);
      setTimeout(() => pollBridgeAck(id), 4000);
    } else {
      showToast(`已入队 ${id}，但内置策略没在跑 —— 先到 QMT 里运行 wb_qmt_pump.py`);
    }
    refreshBridge();
  } catch (e2) {
    showToast(`下单失败 —— xtquant: ${firstErr} / 桥接: ${e2.message}`);
  }
}

// 轮询一条桥接单的回执，拿到结果就弹一次 toast（成功/失败都要说清）
async function pollBridgeAck(reqId, tries = 0) {
  try {
    const d = await apiGet('/api/qmt/bridge/state');
    const ack = (d.acks || []).find(x => x.id === reqId);
    if (ack) {
      showToast(ack.ok ? `桥接成交已提交：${ack.detail}` : `桥接下单失败：${ack.detail}`);
      refreshBridge();
      setTimeout(onQueryOrders, 800);
      return;
    }
    const p = (d.pending || []).find(x => x.id === reqId);
    if (p && p.expired) {
      showToast(`桥接单 ${reqId} 已过期未执行（策略没跑或已停）`);
      refreshBridge();
      return;
    }
  } catch (e) { /* 忽略，下一轮再试 */ }
  if (tries < 4) setTimeout(() => pollBridgeAck(reqId, tries + 1), 3000);
}

// 下单通道状态：内置策略桥在不在跑 + 队列 + 最近回执
async function refreshBridge() {
  const el = document.getElementById('qmt-bridge-text');
  if (!el) return;
  const wrap = document.getElementById('qmt-bridge-line');
  try {
    const d = await apiGet('/api/qmt/bridge/state');
    const parts = [];
    if (d.alive) {
      const age = (d.live_age_sec != null) ? `${d.live_age_sec}s 前心跳` : '在线';
      parts.push(`内置策略桥 在线（${age}）`);
      if (wrap) wrap.dataset.state = 'on';
    } else {
      parts.push('内置策略桥 未运行');
      if (wrap) wrap.dataset.state = 'off';
    }
    if (d.pending && d.pending.length) parts.push(`待执行 ${d.pending.length} 单`);
    const a = (d.acks || [])[0];
    if (a) parts.push(`最近 ${a.id} ${a.ok ? '成功' : '失败'}`);
    el.textContent = parts.join(' · ');
    el.title = d.alive ? '' : (d.hint || '');
  } catch (e) {
    el.textContent = '状态读取失败：' + e.message;
    if (wrap) wrap.dataset.state = 'err';
  }
}

// ─────────────────────────────────────────────
// QMT模拟：真实模拟盘接入控制台（客户端 / 网关 / 连接 / 模式 / 账户）
//   与「策略 → 本地模拟」（#view-qmtlive，纯本地日K撮合）是两套东西：
//   这里接入的是 QMT 客户端的模拟账号，成交由券商模拟柜台撮合。
// ─────────────────────────────────────────────

let _simBound = false;
let _simTimer = null;
let _simAutoLoaded = false;   // 连接成功后自动拉一次账户，之后交给手动刷新

export async function initQmtSimView() {
  bindQmtSimEvents();
  await refreshQmtSimState();
  startQmtSimPoll();
}

function bindQmtSimEvents() {
  if (_simBound) return;
  const root = document.getElementById('view-qmtsim');
  if (!root) return;
  _simBound = true;
  const on = (id, fn) => {
    const el = document.getElementById(id);
    if (el) el.addEventListener('click', fn);
  };
  on('qmtsim-refresh', () => refreshQmtSimState(true));
  on('qmtsim-bringup', onQmtSimBringup);
  on('qmtsim-launch-client', onQmtSimLaunchClient);
  on('qmtsim-start-gw', onQmtSimStartGateway);
  on('qmtsim-connect', onQmtSimConnect);
  on('qmtsim-load-account', () => loadQmtSimAccount(true));
  on('qmtsim-mode-live', () => onQmtSimSwitchMode('live'));
  on('qmtsim-mode-paper', () => onQmtSimSwitchMode('paper'));
}

// 状态徽章：文字 + 颜色（hint-badge 本身是胶囊样式，只改文字与前景色）
function _simBadge(id, text, color) {
  const el = document.getElementById(id);
  if (!el) return;
  el.textContent = text;
  if (color) el.style.color = color;
}

function _simText(id, html) {
  const el = document.getElementById(id);
  if (el) el.innerHTML = html;
}

export async function refreshQmtSimState(manual = false) {
  let d = null;
  try {
    d = await apiGet('/api/qmt/sim/state');
  } catch (e) {
    _simBadge('qmtsim-badge', '状态查询失败', 'var(--down)');
    if (manual) showToast('状态查询失败: ' + e.message, 'error');
    return null;
  }
  const t = d.terminal || {};
  const cli = !!t.running, gw = !!d.gateway_started, conn = !!d.connected;

  _simBadge('qmtsim-badge',
    conn ? '已接入' : (gw ? '网关已起 · 未连接' : (cli ? '客户端已起 · 网关未起' : '未接入')),
    conn ? 'var(--success)' : 'var(--text2)');

  // ① 客户端
  _simBadge('qmtsim-client-badge',
    cli ? '运行中' : (t.exists ? '未运行' : '未配置'),
    cli ? 'var(--success)' : 'var(--text3)');
  _simText('qmtsim-client-info',
    `${t.name || 'QMT 模拟'}<br>${cli ? '进程在跑（登录态由客户端自己记住）' : '进程未启动'}`
    + (t.exists ? '' : '<br><span style="color:var(--down)">exe 路径未配置：backend/data/terminal_launchers.json</span>')
    + `<br><span style="color:var(--text3)">${t.exe || ''}</span>`);

  // ② 网关
  _simBadge('qmtsim-gw-badge', gw ? '运行中' : '未启动',
    gw ? 'var(--success)' : 'var(--text3)');
  _simText('qmtsim-gw-info',
    `TCP 57800 · qmt_gateway 子进程<br>${gw ? '行情与下单都可转发' : '未启动（行情/下单都拿不到 → 曲线会走本地兜底）'}`
    + (d.last_error ? `<br><span style="color:var(--down)">${d.last_error}</span>` : ''));

  // ③ 连接
  _simBadge('qmtsim-conn-badge', conn ? '已连接' : '未连接',
    conn ? 'var(--success)' : 'var(--text3)');
  _simText('qmtsim-conn-info',
    `交易账号 ${d.account_id ? d.account_id : '（留空自动取客户端登录账号）'}<br>`
    + (conn ? '资金/持仓/委托均可查' : '客户端需先登录，再点「连接」'));

  // 模式
  const live = d.mode === 'live';
  _simBadge('qmtsim-mode-badge',
    live ? 'live · 真实下单到 QMT 模拟账号' : 'paper · 本地日K撮合（默认）',
    live ? 'var(--up)' : 'var(--accent)');

  if (conn && !_simAutoLoaded) {
    _simAutoLoaded = true;
    loadQmtSimAccount();
  }
  return d;
}

// 轮询：只在本视图可见时查，切走了不空转
function startQmtSimPoll() {
  if (_simTimer) return;
  _simTimer = setInterval(() => {
    const el = document.getElementById('view-qmtsim');
    if (el && el.offsetParent !== null) refreshQmtSimState();
  }, 5000);
}

// 一键接入：拉起客户端 → 起网关 → 连接，并把分步结果贴在页面上
async function onQmtSimBringup() {
  const btn = document.getElementById('qmtsim-bringup');
  if (btn) { btn.disabled = true; btn.textContent = '接入中…（等客户端登录，最多 150 秒）'; }
  _simText('qmtsim-steps', '<span style="color:var(--text3)">① 拉起客户端 → ② 起网关 → ③ 连接，请稍候…</span>');
  try {
    const r = await apiPost('/api/qmt/sim/bringup', {});
    renderQmtSimSteps(r);
    await refreshQmtSimState(true);
    if (r && r.ok) {
      showToast('已接入 QMT 模拟盘');
    } else {
      showToast('接入未完成：' + ((r && r.msg) || '未知原因'), 'error');
    }
  } catch (e) {
    _simText('qmtsim-steps', `<span style="color:var(--down)">接入请求失败：${e.message}</span>`);
    showToast('接入失败: ' + e.message, 'error');
  } finally {
    if (btn) { btn.disabled = false; btn.textContent = '⚡ 一键接入'; }
  }
}

function renderQmtSimSteps(r) {
  const steps = (r && r.steps) || [];
  if (!steps.length) {
    _simText('qmtsim-steps', '<span style="color:var(--text3)">无分步信息</span>');
    return;
  }
  const icon = ok => ok
    ? '<span style="color:var(--success)">✔</span>'
    : '<span style="color:var(--down)">✘</span>';
  const name = { client: '客户端', gateway: '网关', connect: '连接' };
  _simText('qmtsim-steps', steps.map(s =>
    `${icon(s.ok)} ${name[s.step] || s.step}：${s.msg || ''}`).join('<br>')
    + (r && r.ok
      ? '<br><span style="color:var(--success)">✔ 接入完成</span>'
      : '<br><span style="color:var(--text3)">客户端没登录时连接会失败：先在客户端完成登录，再点「一键接入」或「连接」。</span>'));
}

async function onQmtSimLaunchClient() {
  try {
    const d = await apiPost('/api/terminal/launch', { id: 'qmt_sim' });
    showToast(d && d.launched ? '正在启动 QMT 模拟客户端，登录后点「连接」' : '客户端已在运行');
    setTimeout(() => refreshQmtSimState(true), 2500);
  } catch (e) {
    showToast('启动失败: ' + e.message, 'error');
  }
}

async function onQmtSimStartGateway() {
  try {
    await apiPost('/api/qmt/start', {});
    showToast('网关已启动');
    await refreshQmtSimState(true);
  } catch (e) {
    showToast('网关启动失败: ' + e.message, 'error');
  }
}

async function onQmtSimConnect() {
  const input = document.getElementById('qmtsim-account-input');
  const accountId = input ? input.value.trim() : '';
  showToast('正在连接 QMT 客户端…');
  try {
    await apiPost('/api/qmt/connect', { account_id: accountId });
    showToast('已连接');
    _simAutoLoaded = false;
    await refreshQmtSimState(true);
  } catch (e) {
    showToast('连接失败: ' + e.message, 'error');
  }
}

async function onQmtSimSwitchMode(mode) {
  const live = mode === 'live';
  if (live && !window.confirm(
    '切到 live（真实下单）：定时任务会把真实订单下到 QMT 模拟账号\n'
    + '（每交易日 09:35 按预测买入 / 14:55 卖出全部持仓）。\n\n'
    + '需要 QMT 模拟客户端已登录、网关在线（可用本页「一键接入」）。\n\n确定切换？')) {
    return;
  }
  try {
    await apiPost('/api/qmt/strategy/settings', { mode });
    showToast(live ? '已切到 live（真实下单）' : '已切回 paper（本地模拟）');
    await refreshQmtSimState(true);
  } catch (e) {
    showToast('切换失败: ' + e.message, 'error');
  }
}

async function loadQmtSimAccount(manual = false) {
  const sum = document.getElementById('qmtsim-account-summary');
  const ptb = document.querySelector('#qmtsim-positions-table tbody');
  const otb = document.querySelector('#qmtsim-orders-table tbody');
  const meta = document.getElementById('qmtsim-account-meta');
  if (meta) meta.textContent = '读取中…';

  try {
    const a = await apiGet('/api/qmt/account');
    const cls = a.position_profit >= 0 ? 'up' : 'down';
    const sign = a.position_profit >= 0 ? '+' : '';
    if (sum) {
      sum.innerHTML = `
        <div class="summary-card"><div class="summary-label">总资产</div>
          <div class="summary-value">${fmt(a.total_asset)}</div></div>
        <div class="summary-card"><div class="summary-label">可用资金</div>
          <div class="summary-value">${fmt(a.available)}</div></div>
        <div class="summary-card"><div class="summary-label">持仓市值</div>
          <div class="summary-value">${fmt(a.market_value)}</div></div>
        <div class="summary-card"><div class="summary-label">冻结资金</div>
          <div class="summary-value">${fmt(a.frozen)}</div></div>
        <div class="summary-card"><div class="summary-label">持仓盈亏</div>
          <div class="summary-value ${cls}">${sign}${fmt(a.position_profit)}</div>
          <div class="summary-sub">账户 ${a.account_id || '-'}</div></div>`;
    }
    if (meta) meta.textContent = '账号 ' + (a.account_id || '-');
  } catch (e) {
    if (sum) {
      sum.innerHTML = `<div style="color:var(--text3);font-size:12px;">账户未连接：${e.message}</div>`;
    }
    if (meta) meta.textContent = '未连接';
  }

  if (ptb) {
    try {
      const list = await apiGet('/api/qmt/positions');
      ptb.innerHTML = (!list || !list.length)
        ? '<tr><td colspan="6" style="text-align:center;color:var(--text2);">无持仓</td></tr>'
        : list.map(p => {
          const cls = p.profit >= 0 ? 'up' : 'down';
          const pct = (typeof p.profit_pct === 'number') ? p.profit_pct.toFixed(2) : '-';
          return `<tr><td>${p.symbol}</td><td class="num">${p.volume}</td>
            <td class="num">${p.can_use_volume}</td><td class="num">${fmt(p.avg_price)}</td>
            <td class="num">${fmt(p.market_value)}</td>
            <td class="num ${cls}">${fmt(p.profit)} (${pct}%)</td></tr>`;
        }).join('');
    } catch (e) {
      ptb.innerHTML = `<tr><td colspan="6" style="text-align:center;color:var(--text3);">${e.message}</td></tr>`;
    }
  }

  if (otb) {
    try {
      const list = await apiGet('/api/qmt/orders');
      otb.innerHTML = (!list || !list.length)
        ? '<tr><td colspan="7" style="text-align:center;color:var(--text2);">无委托</td></tr>'
        : list.map(o => `<tr><td>${o.order_id}</td><td>${o.symbol}</td>
            <td class="${o.side === 'buy' ? 'up' : 'down'}">${o.side === 'buy' ? '买入' : '卖出'}</td>
            <td class="num">${fmt(o.price)}</td><td class="num">${o.quantity}</td>
            <td class="num">${o.traded}</td><td>${o.status}</td></tr>`).join('');
    } catch (e) {
      otb.innerHTML = `<tr><td colspan="7" style="text-align:center;color:var(--text3);">${e.message}</td></tr>`;
    }
  }

  if (manual) showToast('账户已刷新');
}

// ─────────────────────────────────────────────
// 实盘收益（core/qmt_store 的每日本地快照）
//
// QMT 的 XtAsset 没有收益字段，收益只能靠「每日总资产差分」算：
//   当日盈亏 = 今日总资产 − 上一快照总资产 − 当日出入金
// 所以这个页面本质上是「资产曲线 + 差分」，不是券商给的官方收益。
// ─────────────────────────────────────────────

const QMT_UNITS = [['W', '本周'], ['M', '本月'], ['Y', '今年'], ['P1Y', '近一年'], ['ALL', '全部']];
const QMT_MODES = [['asset', '总资产'], ['profit', '每日盈亏'], ['cum', '累计收益']];

let _qmtUnit = 'ALL';
let _qmtMode = 'asset';
let _qmtIncChart = null;
let _qmtMonChart = null;
let _qmtIncBound = false;

const _qvar = (n, fb) => {
  const v = getComputedStyle(document.documentElement).getPropertyValue(n).trim();
  return v || fb;
};

function _qSeg(el, items, active, onPick) {
  if (!el) return;
  el.innerHTML = items.map(([v, t]) =>
    `<button class="qmt-period-btn${v === active ? ' active' : ''}" data-v="${v}">${t}</button>`).join('');
  el.querySelectorAll('button').forEach(b => {
    b.addEventListener('click', () => { if (b.dataset.v !== active) onPick(b.dataset.v); });
  });
}

export function initQmtIncome() {
  const panel = document.getElementById('qmt-income-panel');
  if (!panel) return;

  if (!_qmtIncBound) {
    _qmtIncBound = true;
    const btn = document.getElementById('qmt-income-refresh');
    if (btn) btn.addEventListener('click', () => loadQmtIncome(true));
    const tbtn = document.getElementById('qmt-income-transfer');
    if (tbtn) tbtn.addEventListener('click', openQmtTransfer);
    window.addEventListener('resize', () => {
      if (_qmtIncChart) _qmtIncChart.resize();
      if (_qmtMonChart) _qmtMonChart.resize();
    });
  }

  const bindUnits = () => _qSeg(document.getElementById('qmt-income-units'), QMT_UNITS, _qmtUnit, v => {
    _qmtUnit = v; bindUnits(); loadQmtIncomeTrend();
  });
  const bindModes = () => _qSeg(document.getElementById('qmt-income-modes'), QMT_MODES, _qmtMode, v => {
    _qmtMode = v; bindModes(); loadQmtIncomeTrend();
  });
  bindUnits();
  bindModes();

  loadQmtIncome(false);
}

async function loadQmtIncome(force) {
  const meta = document.getElementById('qmt-income-meta');
  const btn = document.getElementById('qmt-income-refresh');
  if (force) {
    if (btn) { btn.disabled = true; btn.textContent = '同步中…'; }
    if (meta) meta.textContent = '正在读 QMT 网关并重建今日快照…';
  }
  try {
    if (force) await apiGet('/api/qmt/profit/api?refresh=1');
    const cur = (await apiGet('/api/qmt/profit/api')) || {};
    renderQmtIncomeKpi(cur);
    await loadQmtIncomeTrend();
    await loadQmtIncomeMonthly();
  } catch (e) {
    if (meta) meta.textContent = '读取失败：' + e.message;
  } finally {
    if (force && btn) { btn.disabled = false; btn.textContent = '刷新'; }
  }
}

// 金额统一走文件顶部已有的 _money(v, digits)，这里只固定「不带小数」
const _amt = (v) => _money(v, 0);

function _pct(v, digits = 2) {
  if (v === null || v === undefined || isNaN(v)) return '—';
  return (v * 100).toFixed(digits) + '%';
}

function renderQmtIncomeKpi(cur) {
  const box = document.getElementById('qmt-income-kpi');
  const meta = document.getElementById('qmt-income-meta');
  if (!box) return;

  if (!cur.ok) {
    const msg = cur.msg || 'QMT 没有取到账户数据';
    // 没数据时也把 4 个格子摆出来（全 —），布局不塌；原因写在 meta 里
    box.innerHTML = ['今日盈亏(元)', '累计收益', '总资产', '持仓浮盈']
      .map(k => `<div class="em-kpi"><div class="k">${k}</div><div class="v">—</div></div>`).join('');
    if (meta) {
      if (msg.indexOf('未连接') >= 0 || msg.indexOf('登录') >= 0) {
        meta.textContent = 'QMT 客户端未登录交易账号 —— 打开 MiniQMT 登录后点「刷新」；之后每天收盘会自动记一个点';
      } else if (msg.indexOf('网关') >= 0) {
        meta.textContent = 'QMT 网关没起来 —— 在「QMT 行情」页会自动拉起，或点「刷新」重试';
      } else {
        meta.textContent = msg;
      }
    }
    return;
  }

  const cls = v => (v === null || v === undefined || isNaN(v)) ? '' : (v > 0 ? 'up' : (v < 0 ? 'down' : ''));
  const items = [
    ['今日盈亏(元)', _amt(cur.day_profit), cls(cur.day_profit), cur.prev_date ? `对比 ${cur.prev_date}` : ''],
    ['累计收益', _pct(cur.cum_rate), cls(cur.cum_profit), cur.cum_profit !== null && cur.cum_profit !== undefined ? `${_amt(cur.cum_profit)}元` : ''],
    ['总资产', _amt(cur.total_asset), '', cur.market_value !== null && cur.market_value !== undefined ? `持仓 ${_amt(cur.market_value)}` : ''],
    ['持仓浮盈', _amt(cur.float_profit), cls(cur.float_profit), cur.float_profit_pct !== null && cur.float_profit_pct !== undefined ? `${cur.float_profit_pct.toFixed(2)}%` : ''],
  ];
  box.innerHTML = items.map(([k, v, c, s]) =>
    `<div class="em-kpi"><div class="k">${k}</div><div class="v ${c}">${v}</div>` +
    `<div class="s">${s || '&nbsp;'}</div></div>`).join('');

  if (meta) {
    const bits = [];
    if (cur.date) bits.push(`${cur.partial ? '盘中' : '快照'} ${cur.date}`);
    if (cur.since) bits.push(`累计自 ${cur.since}（${cur.snap_days} 个交易日）`);
    if (cur.stale) bits.push('⚠️ 拿的是旧快照');
    if (cur.account_id) bits.push(`账户 ${cur.account_id}`);
    meta.textContent = bits.join(' · ') || '每日本地快照';
  }
}

async function loadQmtIncomeTrend() {
  const box = document.getElementById('qmt-income-chart');
  const foot = document.getElementById('qmt-income-foot');
  if (!box) return;
  try {
    const d = (await apiGet(`/api/qmt/profit/api/trend?unit=${_qmtUnit}&mode=${_qmtMode}`)) || {};
    renderQmtIncomeTrend(d, box, foot);
  } catch (e) {
    box.innerHTML = `<div class="em-chart-empty">${e.message}</div>`;
    if (foot) foot.textContent = '—';
  }
}

function renderQmtIncomeTrend(d, box, foot) {
  const pts = d.points || [];
  if (!pts.length) {
    box.innerHTML = '<div class="em-chart-empty">还没有快照数据 —— 打开 QMT 登录后，每天收盘会自动记一个点</div>';
    if (foot) foot.textContent = '0 个点';
    return;
  }
  if (typeof echarts === 'undefined') {
    box.innerHTML = '<div class="em-chart-empty">图表库没加载（static/vendor/echarts.min.js）</div>';
    return;
  }
  if (box.querySelector('.em-chart-empty')) box.innerHTML = '';
  if (!_qmtIncChart || _qmtIncChart.isDisposed?.()) _qmtIncChart = echarts.init(box);

  const up = _qvar('--up', '#e23b52'), down = _qvar('--down', '#12a36a');
  const accent = _qvar('--accent', '#2563eb'), t3 = _qvar('--text3', '#7890aa');
  const bd = _qvar('--border', '#d8e5f5');

  const xs = pts.map(p => p.d);
  const vals = pts.map(p => p.v);
  const name = { asset: '总资产', profit: '每日盈亏', cum: '累计收益' }[_qmtMode];
  const isPnl = _qmtMode !== 'asset';

  _qmtIncChart.setOption({
    animation: false,
    grid: { left: 62, right: 18, top: 28, bottom: 30 },
    tooltip: { trigger: 'axis', valueFormatter: v => _amt(v) },
    xAxis: {
      type: 'category', data: xs, boundaryGap: isPnl,
      axisLabel: { color: t3, fontSize: 11, formatter: v => String(v).slice(5) },
      axisLine: { lineStyle: { color: bd } },
    },
    yAxis: {
      type: 'value',
      // 资产 / 累计收益不从 0 起（20 万的账户在 0~25 万里看，波动会被压成一条直线）
      scale: !isPnl,
      axisLabel: { color: t3, fontSize: 11, formatter: v => _amt(v) },
      splitLine: { lineStyle: { color: bd, type: 'dashed', opacity: 0.5 } },
    },
    series: isPnl ? [{
      name, type: 'bar', data: vals,
      itemStyle: { color: p => (p.value >= 0 ? up : down) },
    }] : [{
      name, type: 'line', data: vals, showSymbol: false, smooth: true,
      lineStyle: { width: 2, color: accent },
      areaStyle: { color: accent, opacity: 0.12 },
    }],
  }, true);

  if (foot) {
    const last = pts[pts.length - 1];
    foot.textContent = `${name} · ${pts.length} 个点 · 最新 ${last.d} = ${_amt(last.v)}`;
  }
}

async function loadQmtIncomeMonthly() {
  const box = document.getElementById('qmt-income-month-chart');
  const tbody = document.querySelector('#qmt-income-year-table tbody');
  if (!box) return;
  let months = [], years = [];
  try {
    months = ((await apiGet('/api/qmt/profit/api/monthly')) || {}).months || [];
    years = ((await apiGet('/api/qmt/profit/api/yearly')) || {}).years || [];
  } catch (e) {
    box.innerHTML = `<div class="em-chart-empty">${e.message}</div>`;
    return;
  }

  if (!months.length) {
    box.innerHTML = '<div class="em-chart-empty">至少要有两个交易日的快照才能算月度收益</div>';
    if (tbody) tbody.innerHTML = '<tr><td colspan="6" style="text-align:center;color:var(--text3);">暂无数据</td></tr>';
    return;
  }
  if (typeof echarts === 'undefined') {
    box.innerHTML = '<div class="em-chart-empty">图表库没加载</div>';
    return;
  }
  if (box.querySelector('.em-chart-empty')) box.innerHTML = '';
  if (!_qmtMonChart || _qmtMonChart.isDisposed?.()) _qmtMonChart = echarts.init(box);

  const up = _qvar('--up', '#e23b52'), down = _qvar('--down', '#12a36a');
  const accent = _qvar('--accent', '#2563eb'), t3 = _qvar('--text3', '#7890aa');
  const bd = _qvar('--border', '#d8e5f5');

  _qmtMonChart.setOption({
    animation: false,
    grid: { left: 62, right: 52, top: 36, bottom: 30 },
    legend: { top: 4, right: 8, itemGap: 14, textStyle: { color: t3, fontSize: 11 } },
    tooltip: { trigger: 'axis' },
    xAxis: {
      type: 'category', data: months.map(m => m.month),
      axisLabel: { color: t3, fontSize: 11, formatter: v => String(v).slice(2) },
      axisLine: { lineStyle: { color: bd } },
    },
    yAxis: [
      { type: 'value', name: '', axisLabel: { color: t3, fontSize: 11, formatter: v => _amt(v) },
        splitLine: { lineStyle: { color: bd, type: 'dashed', opacity: 0.5 } } },
      { type: 'value', axisLabel: { color: t3, fontSize: 11, formatter: v => (v * 100).toFixed(0) + '%' },
        splitLine: { show: false } },
    ],
    series: [
      { name: '月盈亏', type: 'bar', data: months.map(m => m.profit),
        itemStyle: { color: p => (p.value >= 0 ? up : down) } },
      { name: '月收益率', type: 'line', yAxisIndex: 1, data: months.map(m => m.rate),
        showSymbol: true, symbolSize: 5, lineStyle: { width: 1.6, color: accent },
        itemStyle: { color: accent } },
    ],
  }, true);

  if (tbody) {
    tbody.innerHTML = years.map(a => {
      const c = a.profit >= 0 ? 'up' : 'down';
      const best = a.best ? `${a.best.date.slice(5)} ${_amt(a.best.profit)}` : '—';
      const worst = a.worst ? `${a.worst.date.slice(5)} ${_amt(a.worst.profit)}` : '—';
      return `<tr><td>${a.year}</td>
        <td class="num ${c}">${_amt(a.profit)}</td>
        <td class="num ${c}">${_pct(a.rate)}</td>
        <td class="num">${a.up} / ${a.down}</td>
        <td>${best}</td><td>${worst}</td></tr>`;
    }).join('') || '<tr><td colspan="6" style="text-align:center;color:var(--text3);">暂无数据</td></tr>';
  }
}

// 登记出入金：不登记的话，转进 QMT 的钱会被算成当日盈利
async function openQmtTransfer() {
  const today = new Date().toISOString().slice(0, 10);
  const date = window.prompt('出入金日期（YYYY-MM-DD）', today);
  if (!date) return;
  const amount = window.prompt('金额（元）：转入填正数，转出填负数', '');
  if (!amount) return;
  const note = window.prompt('备注（可留空）', '') || '';
  try {
    const r = await apiPost('/api/qmt/profit/transfers', { date, amount: Number(amount), note });
    showToast(r.msg || '已登记');
    loadQmtIncome(false);
  } catch (e) {
    showToast('登记失败：' + e.message);
  }
}

