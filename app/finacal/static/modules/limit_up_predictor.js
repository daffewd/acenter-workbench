'use strict';

/**
 * 涨停预测模块：每日预测次日涨停板，D+1 自动验证准确率。
 * 走独立 /api/predict/limit_up/* 接口。
 *
 * 模型：规则初筛（连板 + 量比 + RSI + 市场热度打分）+ ML 排序（随机森林）。
 * 流程：D 日收盘后生成预测 → D+1 收盘后用实际涨停板验证 → 统计命中率。
 */

import { apiGet, apiPost } from './api.js';
import { showToast, fmt, colorClass, pctStr } from './utils.js';

let _accuracyChart = null;
let _selectedTrendIdx = null;  // 曲线上当前选中的日期索引
let _trendDates = [];          // 曲线横轴日期（结果日）
let _trendRates = [];          // 曲线命中率（含 null）
let _btChart = null;
let _trendChart = null;
let _compareChart = null;
let _compareDates = [];        // 对比图横轴日期
let _compareSeriesData = {};   // 对比图各策略序列数据 { sid: [v,...] }
let _resizeBound = false;
let _todayData = null;       // 当前展示的预测数据
let _historyRows = [];       // 当前策略的历史批次，用于预测工作区按日期显示准确率
let _todayOverlapMap = {};   // 当日各 symbol 在多少套策略中出现 { symbol: count }
let _aiDecisions = {};       // 当日各股 AI 复核结论 { symbol: {decision,confidence,reason,risk,...} }
let _aiPollTimer = null;     // AI 复核进度轮询定时器
let _aiRunning = false;      // AI 复核是否在跑（含页面打开前就已启动的那轮）
let _lastBacktest = null;    // 最近一次回测结果
let _pollingTimer = null;    // 轮询定时器
let _strategies = [];        // 策略元信息列表
let _defaultStrategy = 's1'; // 默认策略
let _chartTabBound = false;   // 对比图 tab 是否已绑定

// ─────────────────────────────────────────────
// 初始化
// ─────────────────────────────────────────────
export async function initPredictorView() {
  bindEvents();
  bindTodayXScroll();
  bindTodayFilters();
  bindTGroupFilters();
  bindAiCell();
  bindAiRunBtn();
  // 恢复/初始化卡片胶囊选中态（模块级记忆，切走再切回不重置）
  switchPredictorCard(_predictorCard || 'predict');
  // 默认预测日期填最近一个交易日
  setDefaultPredictDate();
  // 先加载策略信息（填充下拉 + 说明），再按当前策略加载数据
    await loadStrategiesInfo();
    await Promise.all([loadToday(), loadHistory(), loadStats(), loadCompare()]);
    if (!_resizeBound) {
        _resizeBound = true;
        window.addEventListener('resize', () => {
            if (_trendChart) _trendChart.resize();
            if (_accuracyChart) _accuracyChart.resize();
            if (_compareChart) _compareChart.resize();
        });
    }
    if (!_chartTabBound) {
        _chartTabBound = true;
        document.querySelectorAll('.predictor-chart-tab').forEach(btn =>
            btn.addEventListener('click', () => switchPredictorChartTab(btn.dataset.chartTab)));
    }
    // 加载 QMT 模拟实盘表现（面板已独立成 #view-qmtlive 视图，绑定+加载统一走这里）
    initQmtLiveView();
    // 命中率/图表自动刷新（后端每日收盘后自动验证，前端不能一直显示旧数字）
    startPredictorAutoRefresh();
}

// ─────────────────────────────────────────────
// QMT 实盘独立视图（#view-qmtlive，原涨停预测内「QMT 实盘」卡片）
// ─────────────────────────────────────────────
let _qmtLiveInitDone = false;
function bindQmtPanelEvents() {
  if (_qmtLiveInitDone) return;
  const refreshBtn = document.getElementById('predictor-qmt-refresh');
  if (!refreshBtn) return;   // 面板还没进 DOM（理论上不会）
  _qmtLiveInitDone = true;
  // 刷新按钮 + 自动轮询开关（面板在独立视图里，用全局查找绑定）
  refreshBtn.addEventListener('click', () => loadQmtPerformance());
  const qmtAutoPoll = document.getElementById('predictor-qmt-autopoll');
  if (qmtAutoPoll) qmtAutoPoll.addEventListener('change', e => toggleQmtAutoPoll(e.target.checked));
}

export async function initQmtLiveView() {
  const first = !_qmtLiveInitDone;
  bindQmtPanelEvents();
  // 买/卖/重置按钮绑定只做一次，避免切视图反复 addEventListener 叠加监听
  if (first) initQmtStrategyPanel();
  loadQmtStrategyDetail();
  loadQmtPerformance();
}

// ─────────────────────────────────────────────
// 命中率自动刷新
// ─────────────────────────────────────────────
// 后端每个交易日收盘后（默认 18:00）自动验证一次，日K线拉完后先复验一次。
// 但页面自己不会重新拉数据——开着页面过夜，第二天看到的还是旧命中率，
// 用户会以为"命中率不会自动更新"。这里每 5 分钟轻量刷新一次，切回页面时立即刷。
const AUTO_REFRESH_MS = 5 * 60 * 1000;
let _autoRefreshTimer = null;
let _autoRefreshBound = false;

function predictorViewVisible() {
  const el = document.getElementById('view-predictor');
  return !!el && el.style.display !== 'none' && !el.classList.contains('hidden');
}

async function refreshPredictorData() {
  if (!predictorViewVisible()) return;
  try {
    await Promise.all([loadHistory(), loadStats(), loadCompare()]);
  } catch (_) { /* 自动刷新失败静默：别为一个后台刷新弹 toast 打扰用户 */ }
}

function startPredictorAutoRefresh() {
  if (!_autoRefreshTimer) {
    _autoRefreshTimer = setInterval(refreshPredictorData, AUTO_REFRESH_MS);
  }
  if (!_autoRefreshBound) {
    _autoRefreshBound = true;
    document.addEventListener('visibilitychange', () => {
      if (!document.hidden) refreshPredictorData();
    });
  }
}

function currentStrategy() {
  const el = document.getElementById('predictor-strategy');
  return (el && el.value) || _defaultStrategy;
}

function bindEvents() {
  const root = document.getElementById('view-predictor');
  if (!root || root.dataset.bound === '1') return;
  root.dataset.bound = '1';

  root.querySelector('#predictor-generate-btn').addEventListener('click', onGenerate);
  root.querySelector('#predictor-verify-btn').addEventListener('click', onVerifyLatest);
  root.querySelector('#predictor-bt-run').addEventListener('click', onRunBacktest);
  root.querySelector('#predictor-history-refresh').addEventListener('click', loadHistory);
  const viewDate = root.querySelector('#predictor-view-date');
  const viewDateBtn = root.querySelector('#predictor-view-date-btn');
  if (viewDateBtn) viewDateBtn.addEventListener('click', () => loadToday(viewDate && viewDate.value));
  if (viewDate) viewDate.addEventListener('change', () => loadToday(viewDate.value));
  const runAllBtn = root.querySelector('#predictor-run-all');
  if (runAllBtn) runAllBtn.addEventListener('click', () => runAllStrategies());
  // 顶部「今日预测」按钮：直接加载并显示最新（今日）预测
  const todayBtn = root.querySelector('#predictor-today-btn');
  if (todayBtn) todayBtn.addEventListener('click', onShowTodayPrediction);
  // 一键下单到 QMT 模拟交易终端
  const qmtOrderBtn = root.querySelector('#predictor-qmt-order-btn');
  if (qmtOrderBtn) qmtOrderBtn.addEventListener('click', onQmtOrder);
  // 顶部入口按钮：打开「预测配置详情」弹窗
  const cfgBtn = root.querySelector('#predictor-config-btn');
  if (cfgBtn) cfgBtn.addEventListener('click', openPredictorConfig);

  // 切换策略：更新说明、策略胶囊高亮，并重载当前策略的数据
  // 弹窗内 predictor-strategy 下拉与详情头部的策略胶囊（predictor-strategy-pills）
  // 是同一个状态源，谁变了另一方都要跟着刷
  const stratSel = root.querySelector('#predictor-strategy');
  const onStrategyChange = () => {
    renderStrategyPills();
    renderStrategyLogic();
    Promise.all([loadToday(), loadHistory(), loadStats()]);
  };
  if (stratSel) {
    stratSel.addEventListener('change', onStrategyChange);
  }

  // 窗口 resize 时重绘图表
  window.addEventListener('resize', () => {
    if (_accuracyChart) _accuracyChart.resize();
    if (_btChart) _btChart.resize();
  });
}

function setDefaultPredictDate() {
  const el = document.getElementById('predictor-date');
  if (!el || el.value) return;
  // 取最近一个交易日（周一-周五，偏移到最近工作日）
  const d = new Date();
  const dow = d.getDay();
  let offset = 0;
  if (dow === 6) offset = -1;       // 周六 → 周五
  else if (dow === 0) offset = -2;  // 周日 → 周五
  if (offset) d.setDate(d.getDate() + offset);
  el.value = d.toISOString().slice(0, 10);
}

function syncPredictorDateInputs(date) {
  if (!date) return;
  const configDate = document.getElementById('predictor-date');
  const viewDate = document.getElementById('predictor-view-date');
  if (configDate && !configDate.value) configDate.value = date;
  if (viewDate) viewDate.value = date;
}

// ─────────────────────────────────────────────
// 策略信息 + 字段/逻辑说明
// ─────────────────────────────────────────────
async function loadStrategiesInfo() {
  try {
    const data = await apiGet('/api/predict/limit_up/strategies');
    if (!data) return;
    _strategies = data.strategies || [];
    _defaultStrategy = data.default_strategy || 's1';

    // 顶部模型信息徽标
    const el = document.getElementById('predictor-model-info');
    if (el) {
      const ml = data.has_sklearn ? '✓ ML 已启用' : '— 仅规则打分（未装 sklearn）';
      el.textContent = `${_strategies.length} 套策略 · Top ${data.top_k_default} · ${ml}`;
    }

    // 填充策略下拉（预测 + 回测）与详情头部的策略胶囊
    const opts = _strategies.map(s => `<option value="${s.id}">${escapeHtml(s.name)}</option>`).join('');
    const sel = document.getElementById('predictor-strategy');
    const btSel = document.getElementById('predictor-bt-strategy');
    if (sel) { sel.innerHTML = opts; sel.value = _defaultStrategy; }
    if (btSel) { btSel.innerHTML = opts; btSel.value = _defaultStrategy; }

    renderStrategyPills();
    renderStrategyLogic();
    renderFieldDocs(data.field_docs || []);
  } catch (_) { /* 静默 */ }
}

// 渲染「预测逻辑说明」：展示全部策略，当前选中项高亮
function renderStrategyLogic() {
  const body = document.getElementById('predictor-logic-body');
  const cur = currentStrategy();
  // 更新下拉旁的简介
  const sumEl = document.getElementById('predictor-strategy-summary');
  if (sumEl) {
    const s = _strategies.find(x => x.id === cur);
    sumEl.textContent = s ? s.summary : '';
  }
  if (!body) return;
  if (!_strategies.length) {
    body.innerHTML = '<div style="color:var(--text2);">暂无策略信息</div>';
    return;
  }
  body.innerHTML = _strategies.map(s => {
    const active = s.id === cur;
    const steps = (s.logic || []).map(x => `<li>${escapeHtml(x)}</li>`).join('');
    const typeTag = s.type === 'ml' ? '机器学习' : '规则';
    return `<div class="predictor-doc-card${active ? ' active' : ''}">
      <div class="predictor-doc-title">
        ${escapeHtml(s.name)}
        <span class="predictor-doc-tag">${typeTag}</span>
        ${active ? '<span class="predictor-doc-tag cur">当前</span>' : ''}
      </div>
      <div class="predictor-doc-summary">${escapeHtml(s.summary || '')}</div>
      <ol class="predictor-doc-steps">${steps}</ol>
    </div>`;
  }).join('');
}

// 渲染「数据字段说明」表
function renderFieldDocs(fields) {
  const tbody = document.querySelector('#predictor-fields-table tbody');
  if (!tbody) return;
  if (!fields.length) {
    tbody.innerHTML = '<tr><td colspan="4" style="text-align:center;color:var(--text2);">暂无字段说明</td></tr>';
    return;
  }
  tbody.innerHTML = fields.map(f => `<tr>
    <td><b>${escapeHtml(f.label || f.key)}</b><br/><span style="font-size:11px;color:var(--text2);">${escapeHtml(f.key)}</span></td>
    <td>${escapeHtml(f.label || '')}</td>
    <td><span class="hint-badge">${escapeHtml(f.source || '')}</span></td>
    <td style="font-size:12px;">${escapeHtml(f.desc || '')}</td>
  </tr>`).join('');
}

// 打开/关闭「预测逻辑说明」模态框（说明内容由 renderStrategyLogic 渲染到 modal 内）
function openPredictorLogic() {
  const m = document.getElementById('predictor-logic-modal');
  if (m) m.style.display = 'flex';
}
function closePredictorLogic() {
  const m = document.getElementById('predictor-logic-modal');
  if (m) m.style.display = 'none';
}
function openPredictorFields() {
  const m = document.getElementById('predictor-fields-modal');
  if (m) m.style.display = 'flex';
}
function closePredictorFields() {
  const m = document.getElementById('predictor-fields-modal');
  if (m) m.style.display = 'none';
}
// 打开/关闭「预测配置详情」弹窗（顶部入口按钮触发，包含策略/日期/TopK/剔除/操作按钮）
function openPredictorConfig() {
  const m = document.getElementById('predictor-config-modal');
  if (m) m.style.display = 'flex';
}
function closePredictorConfig() {
  const m = document.getElementById('predictor-config-modal');
  if (m) m.style.display = 'none';
}

// HTML inline onclick 无法访问 ES module 作用域，挂到 window 全局以生效
window.openPredictorLogic = openPredictorLogic;
window.closePredictorLogic = closePredictorLogic;
window.openPredictorFields = openPredictorFields;
window.closePredictorFields = closePredictorFields;
window.openPredictorConfig = openPredictorConfig;
window.closePredictorConfig = closePredictorConfig;

// 「板块气泡」按钮：在预测页内直接展开/收起板块气泡面板（不再跳转行情页）
let _predictorSectorLoaded = false;
async function showSectorBubblesInView() {
  const panel = document.getElementById('predictor-sector-panel');
  if (!panel) return;
  // 已展开则收起
  if (panel.style.display !== 'none') {
    panel.style.display = 'none';
    return;
  }
  panel.style.display = '';
  // 面板刚显示，echarts 容器尺寸才有效；强制重置旧 chart 实例（避免绑定到已删除元素）
  if (window.__featureState) {
    if (window.__featureState.sector && window.__featureState.sector.bubbleChart) {
      try { window.__featureState.sector.bubbleChart.dispose(); } catch (_) {}
      window.__featureState.sector.bubbleChart = null;
    }
    if (window.__featureState.sector && window.__featureState.sector.treemapChart) {
      try { window.__featureState.sector.treemapChart.dispose(); } catch (_) {}
      window.__featureState.sector.treemapChart = null;
    }
  }
  // 首次打开时初始化元数据 + 加载气泡；后续打开只刷新
  if (typeof window.initSectorBubbles === 'function') {
    await window.initSectorBubbles();
    _predictorSectorLoaded = true;
  } else if (typeof window.refreshSectorBubbles === 'function') {
    await window.refreshSectorBubbles(true);
  }
}
window.showSectorBubblesInView = showSectorBubblesInView;

// 关闭板块气泡面板
function closePredictorSectorPanel() {
  const panel = document.getElementById('predictor-sector-panel');
  if (panel) panel.style.display = 'none';
}
window.closePredictorSectorPanel = closePredictorSectorPanel;

// ── 顶部胶囊卡片切换：生成 / 今日预测 / 命中趋势(含历史统计子页) / 历史回测 / QMT 实盘 ──
let _predictorCard = 'predict';
function switchPredictorCard(key) {
  const valid = ['predict', 'gen', 'today', 'trend', 'backtest', 'stats', 'qmt'];
  if (!valid.includes(key)) return;
  // 「历史统计」已并入命中趋势卡的子 tab：旧入口兼容 → 打开趋势卡并切到该子页
  if (key === 'stats') {
    key = 'trend';
    setTimeout(() => switchPredictorChartTab('stats'), 0);
  }
  // 「QMT 实盘」已独立成左侧栏 QMT 分组下的视图：旧入口兼容 → 切换 feature
  if (key === 'qmt') {
    import('./nav.js').then(m => m.switchFeature('qmtlive')).catch(() => {});
    return;
  }
  if (key === 'gen' || key === 'today') key = 'predict';
  _predictorCard = key;
  // 只切换面板（.panel），不能匹配到胶囊按钮本身——按钮也带 data-pcard，误伤会把未激活的按钮藏掉
  document.querySelectorAll('#view-predictor .panel[data-pcard]').forEach(p => {
    p.style.display = (p.dataset.pcard === key) ? '' : 'none';
  });
  document.querySelectorAll('#predictor-caps .scope-pill').forEach(b =>
    b.classList.toggle('active', b.dataset.pcard === key));
  // 图表可能在隐藏容器里初始化过（命中趋势/策略对比/回测），切卡显示后统一校正尺寸
  requestAnimationFrame(() => {
    try { _accuracyChart && _accuracyChart.resize(); } catch (_) {}
    try { _compareChart && _compareChart.resize(); } catch (_) {}
    try { _btChart && _btChart.resize(); } catch (_) {}
    try { _trendChart && _trendChart.resize(); } catch (_) {}
    // 卡片从隐藏变可见后表格才有尺寸，同步条要跟着重量一次
    _todayXScrollSync && _todayXScrollSync();
  });
}
window.switchPredictorCard = switchPredictorCard;

// ─────────────────────────────────────────────
// 今日预测
// ─────────────────────────────────────────────
async function loadToday(selectedDate) {
  try {
    const date = selectedDate || document.getElementById('predictor-date')?.value || '';
    const dateParam = date ? `&predict_date=${encodeURIComponent(date)}` : '';
    const data = await apiGet(`/api/predict/limit_up/today?strategy=${currentStrategy()}${dateParam}`);
    _todayData = data;
    syncPredictorDateInputs(data && data.predict_date);
    if (data && data.predict_date) {
      // 重合度与 AI 复核结论是两件互不依赖的事，并行取，别串起来拖慢表格首屏
      await Promise.all([
        loadOverlapMap(data.predict_date),
        loadAiDecisions(data.predict_date),
      ]);
    }
    renderToday(data);
    renderSelectedAccuracy(data && data.predict_date);
    // 页面打开时那轮每日自动复核可能还在跑，把进度接上（不启动新任务）
    checkAiStatusOnce();
  } catch (e) {
    showToast('加载今日预测失败: ' + e.message, 'error');
  }
}

// 加载当日所有策略的预测，构建 symbol -> 出现策略数 映射（用于重合股票高亮）
async function loadOverlapMap(predictDate) {
  _todayOverlapMap = {};
  if (!_strategies || _strategies.length <= 1 || !predictDate) return;
  const dateParam = `&predict_date=${encodeURIComponent(predictDate)}`;
  try {
    const results = await Promise.all(_strategies.map(s =>
      apiGet(`/api/predict/limit_up/today?strategy=${s.id}${dateParam}`)
        .catch(() => null)
    ));
    const map = {};
    results.forEach(data => {
      if (!data || !Array.isArray(data.predictions)) return;
      data.predictions.forEach(p => {
        const sym = p && p.symbol;
        if (!sym) return;
        map[sym] = (map[sym] || 0) + 1;
      });
    });
    _todayOverlapMap = map;
  } catch (_) {
    _todayOverlapMap = {};
  }
}

// ─────────────────────────────────────────────
// 逐股 AI 决策（2026-09-18）
// 后端 core/ai_decision.py 对每只预测股做**单次调用**的独立复核（买入/观望/回避 +
// 置信度 + 依据 + 风险），与「AI多智能体决策」页那条一只票打几十次 LLM 的
// TradingAgents 流水线不是一回事——所以这里能整批并发跑，并在每天预测生成后自动触发。
// ─────────────────────────────────────────────
async function loadAiDecisions(predictDate) {
  _aiDecisions = {};
  if (!predictDate) return;
  try {
    const data = await apiGet(
      `/api/predict/limit_up/ai_decisions?predict_date=${encodeURIComponent(predictDate)}`);
    _aiDecisions = (data && typeof data === 'object') ? data : {};
  } catch (_) {
    _aiDecisions = {};   // 取不到就当全未跑，不挡表格
  }
}

// 决策 → 展示类名。买入=红、回避=绿（中国股市红涨绿跌惯例），观望=灰。
function _aiCls(decision) {
  if (decision === '买入') return 'buy';
  if (decision === '回避') return 'avoid';
  return 'hold';
}

// 依据 / 风险文本：限宽 + 最多两行截断（超出省略号），全文放 title。
// 限宽用内层 div 而不是 td 的 max-width —— table-layout:auto 下 td 的 max-width
// 经常被浏览器忽略，而内层 div 的宽度会正常参与列宽计算。
function aiClip(text, extraCls) {
  const t = (text || '').trim();
  if (!t) return '<span style="color:var(--text2);">—</span>';
  return `<div class="ai-clip${extraCls ? ' ' + extraCls : ''}" title="${escapeHtml(t)}">`
    + `${escapeHtml(t)}</div>`;
}

// AI 复核 4 列：决策徽章 / 置信度 / 依据 / 风险。
// 拆开的原因：依据和风险原先只藏在徽章 title 里，得逐行悬停才看得到，
// 而「为什么给这个结论」恰恰是这张表最该一眼扫到的信息。
function renderAiCells(p) {
  const d = _aiDecisions[p.symbol];
  if (!d) {
    return `<td class="num ai-cell"><button type="button" class="ai-run-one" data-symbol="${escapeHtml(p.symbol)}"`
      + ` title="这只票还没有 AI 复核结论，点一下单独跑（约 10~30 秒）">未跑</button></td>`
      + `<td class="num ai-cell">—</td><td class="ai-cell">—</td><td class="ai-cell">—</td>`;
  }
  const dec = d.decision || '观望';
  const cls = _aiCls(dec);
  const hasConf = !(d.confidence == null || d.confidence === '');
  const tip = [
    `AI 复核：${dec}${hasConf ? `（置信度 ${d.confidence}）` : ''}`,
    `依据：${d.reason || '—'}`,
    `风险：${d.risk || '—'}`,
    `模型：${d.model || '—'}｜${String(d.created_at || '').replace('T', ' ')}`,
    '点击徽章可重新复核这只票',
  ].join('\n');
  return `<td class="num ai-cell"><span class="ai-badge ai-${cls}"`
    + ` data-symbol="${escapeHtml(p.symbol)}" title="${escapeHtml(tip)}">${escapeHtml(dec)}</span></td>`
    + `<td class="num ai-cell"><span class="ai-conf ai-${cls}"`
    + ` title="置信度 ${hasConf ? d.confidence : '未给出'}">${hasConf ? escapeHtml(String(d.confidence)) : '—'}</span></td>`
    + `<td class="ai-cell">${aiClip(d.reason, 'ai-clip-reason')}</td>`
    + `<td class="ai-cell">${aiClip(d.risk, 'ai-clip-risk')}</td>`;
}

// 表格单元格点击委托：未跑按钮 / 已有徽章（=重新复核）都走单只补跑
let _aiCellBound = false;
function bindAiCell() {
  if (_aiCellBound) return;
  _aiCellBound = true;
  document.addEventListener('click', (e) => {
    const el = e.target.closest('.ai-run-one, .ai-badge');
    if (!el) return;
    const sym = el.dataset.symbol;
    if (!sym) return;
    e.preventDefault();
    if (_aiRunning) {
      showToast('已有 AI 复核任务在运行，等它跑完再单跑', 'error');
      return;
    }
    const pred = (_todayData && _todayData.predictions || []).find(x => x.symbol === sym);
    const label = pred && pred.name ? `${sym} ${pred.name}` : sym;
    runAiDecision({ symbols: [sym], force: true }, `开始复核 ${label}`);
  });
}

// 头部「AI复核」按钮：整批（该预测日去重后的全部个股），已有结论的跳过；
// 按住 Shift 点击 = 全部重跑（覆盖旧结论）
let _aiRunBtnBound = false;
function bindAiRunBtn() {
  const btn = document.getElementById('predictor-ai-run-btn');
  if (!btn || _aiRunBtnBound) return;
  _aiRunBtnBound = true;
  btn.addEventListener('click', (e) => {
    if (_aiRunning) return;
    const force = !!e.shiftKey;
    const dt = (_todayData && _todayData.predict_date) || null;
    if (force && !window.confirm('强制重跑会覆盖该预测日已有的 AI 结论，确认继续？')) return;
    runAiDecision(
      { predict_date: dt, force },
      force ? '开始强制重跑全部个股的 AI 复核' : '开始 AI 复核（已有结论的会自动跳过）');
  });
}

async function runAiDecision(body, tipMsg) {
  try {
    await apiPost('/api/predict/limit_up/ai_decision/run', body);
    if (tipMsg) showToast(tipMsg, 'success');
    startAiPolling();
  } catch (e) {
    showToast('AI 复核启动失败: ' + e.message, 'error');
  }
}

// 头部按钮兼进度条：跑的时候直接在上面显示 done/total，比再插一个徽章省地方；
// 撞到免费额度限流时（后端全局罚站）按钮文字会变成倒计时——否则用户只看到
// 数字长时间不动，会以为卡死了。
function renderAiRunBtn(st) {
  const btn = document.getElementById('predictor-ai-run-btn');
  if (!btn) return;
  if (st && st.running) {
    const total = st.total || 0;
    const finished = (st.done || 0) + (st.failed || 0);
    const wait = st.rate_limit_wait || 0;
    btn.disabled = true;
    btn.classList.add('running');
    btn.textContent = wait > 0
      ? `🤖 限流等待 ${Math.ceil(wait)}s`
      : (total ? `🤖 复核中 ${finished}/${total}` : '🤖 准备中…');
    btn.title = `正在逐只复核${st.predict_date ? ' ' + st.predict_date : ''}`
      + (st.current ? `\n当前：${st.current}` : '')
      + ((st.skipped || 0) ? `\n跳过已有 ${st.skipped} 只` : '')
      + ((st.failed || 0) ? `\n已失败 ${st.failed} 只` : '')
      + (wait > 0
          ? `\n⚠ 触发免费额度限流，全体暂停 ${Math.ceil(wait)} 秒（连续第 ${st.rate_limit_strikes || 0} 次）`
          : '');
  } else {
    btn.disabled = false;
    btn.classList.remove('running');
    btn.textContent = '🤖 AI复核';
    btn.title = '对该预测日全部个股逐只跑一次 AI 快评（买入/观望/回避），已有结论的自动跳过；'
      + '\n按住 Shift 点击 = 全部重跑（覆盖已有结论，耗时较长）';
  }
}

function startAiPolling() {
  if (_aiPollTimer) return;
  _aiRunning = true;
  _aiPollTimer = setInterval(pollAiStatus, 2000);
  pollAiStatus();
}

function stopAiPolling() {
  if (_aiPollTimer) { clearInterval(_aiPollTimer); _aiPollTimer = null; }
  _aiRunning = false;
  renderAiRunBtn(null);
}

async function pollAiStatus() {
  let st = null;
  try {
    st = await apiGet('/api/predict/limit_up/ai_decision/status');
  } catch (_) { return; }   // 一次取不到不打断轮询，下一轮再来
  if (!st) return;
  renderAiRunBtn(st);
  if (st.running) return;

  stopAiPolling();
  const dt = (_todayData && _todayData.predict_date) || st.predict_date;
  if (dt) {
    await loadAiDecisions(dt);
    if (_todayData && _todayData.predictions) renderToday(_todayData);
  }
  showToast(st.message || 'AI 复核完成', (st.failed ? 'error' : 'success'));
}

// 打开页面时探一次状态：若每日自动复核（预测生成后链式触发的那轮）还在跑，
// 直接把轮询接上，让用户看到进度而不是一张全「未跑」的表
async function checkAiStatusOnce() {
  if (_aiRunning) return;
  try {
    const st = await apiGet('/api/predict/limit_up/ai_decision/status');
    renderAiRunBtn(st);
    if (st && st.running) startAiPolling();
  } catch (_) {}
}

// 「今日预测」按钮：清除图表上的历史日期高亮，直接加载并显示最新（今日）预测
async function onShowTodayPrediction() {
  _selectedTrendIdx = null;
  if (_accuracyChart) _accuracyChart.setOption({ series: [{ markPoint: { data: [] } }] });
  if (_compareChart) _compareChart.setOption({ series: [{ markPoint: { data: [] } }] });
  await loadToday();
  const el = document.getElementById('predictor-today-title');
  if (el && el.scrollIntoView) el.scrollIntoView({ behavior: 'smooth', block: 'nearest' });
}

// ─────────────────────────────────────────────
// 一键下单到 QMT 模拟交易终端
// ─────────────────────────────────────────────
async function onQmtOrder() {
  // 没有预测数据时直接报错
  if (!_todayData || !_todayData.predictions || _todayData.predictions.length === 0) {
    showToast('当前无预测数据，请先生成预测', 'error');
    return;
  }
  const strategy = currentStrategy();
  const stratName = strategyName(strategy);
  const preds = _todayData.predictions;
  const topK = Math.min(5, preds.length);
  const topList = preds.slice(0, topK).map(p =>
    `${p.symbol} ${p.name || ''}`.trim()
  ).join('\n  ');

  // 二次确认（避免误点）
  const msg = [
    `确认把【${stratName}】Top-${topK} 预测股下市价买单到 QMT 模拟交易终端？`,
    '',
    '下单参数：',
    `  · 价格类型：市价单（对手价最优）`,
    `  · 每只数量：100 股`,
    `  · 预测日期：${_todayData.predict_date || '—'}`,
    `  · 目标日：${_todayData.target_date || 'D+1'}`,
    '',
    '预测股票：',
    `  ${topList}`,
    '',
    '⚠️ 即使是模拟账户，下单后也会产生真实委托到 XtItClient.exe，请确认客户端已登录。'
  ].join('\n');
  if (!window.confirm(msg)) return;

  // 调用后端
  const btn = document.getElementById('predictor-qmt-order-btn');
  const origText = btn ? btn.textContent : '';
  if (btn) { btn.disabled = true; btn.textContent = '下单中...'; }
  try {
    const d = await apiPost('/api/predict/limit_up/qmt_order', {
      strategy,
      predict_date: _todayData.predict_date || null,
      top_k: topK,
      quantity_per_stock: 100,
      confirm: true,
    }) || {};
    const nOk = d.n_ok || 0;
    const nTotal = d.n_total || 0;
    showToast(`QMT模拟下单完成：成功 ${nOk}/${nTotal}`, nOk === nTotal ? 'success' : 'warning');

    // 若有失败，弹窗展示详情
    if (d.results && d.results.some(r => !r.ok)) {
      const failList = d.results.filter(r => !r.ok)
        .map(r => `${r.symbol} ${r.name || ''}: ${r.msg}`).join('\n');
      setTimeout(() => {
        window.alert(`部分下单失败：\n\n${failList}`);
      }, 300);
    }
  } catch (e) {
    showToast('QMT模拟下单失败: ' + e.message, 'error');
  } finally {
    if (btn) { btn.disabled = false; btn.textContent = origText; }
  }
}

// 预测明细列数：排名/代码/名称/类型/重复预测/综合分/ML概率/高置信/可买性/AI决策/AI置信/AI依据/AI风险/
// 今日涨幅/连板数/量比/换手率/板块/成交量/封板/高开/振幅/RSI/距新高/5日/10日/收盘价/实际涨幅/验证结果
// 改列必须同步改 index.html 的 thead（2026-10-13：新增「可买性」列，28 → 29）
const TODAY_COLSPAN = 29;

function strategyName(id) {
  const s = _strategies.find(x => x.id === id);
  return s ? s.name : (id || '');
}

// 按周分组日期，生成 ECharts splitArea intervals（同一周的交易日共用一个背景框）
// 返回 { intervals: [{start, end, weekLabel}], weekBoundaries: [idx,...] }
function buildWeekSplitAreas(dates) {
  if (!dates || !dates.length) return { intervals: [], weekBoundaries: [] };
  // ISO 周键：年-周号（用 Date 算 ISO week）
  function isoWeekKey(d) {
    const t = new Date(Date.UTC(d.getFullYear(), d.getMonth(), d.getDate()));
    const day = t.getUTCDay() || 7;  // 周日=7
    t.setUTCDate(t.getUTCDate() + 4 - day);
    const yearStart = new Date(Date.UTC(t.getUTCFullYear(), 0, 1));
    const week = Math.ceil(((t - yearStart) / 86400000 + 1) / 7);
    return `${t.getUTCFullYear()}-W${String(week).padStart(2, '0')}`;
  }
  const intervals = [];
  const weekBoundaries = [];
  let curKey = null;
  let startIdx = 0;
  for (let i = 0; i < dates.length; i++) {
    const d = new Date(dates[i] + 'T00:00:00');
    if (isNaN(d.getTime())) continue;
    const key = isoWeekKey(d);
    if (curKey === null) {
      curKey = key;
      startIdx = i;
      weekBoundaries.push(i);
    } else if (key !== curKey) {
      // 上一周结束于 i-1
      intervals.push({ start: startIdx, end: i - 1, weekLabel: curKey });
      curKey = key;
      startIdx = i;
      weekBoundaries.push(i);
    }
  }
  // 最后一周
  if (curKey !== null) {
    intervals.push({ start: startIdx, end: dates.length - 1, weekLabel: curKey });
  }
  return { intervals, weekBoundaries };
}

// 生成 splitArea 配置项（隔周交替底色）
function weekSplitAreaOpts(dates) {
  const { intervals } = buildWeekSplitAreas(dates);
  if (!intervals.length) return { show: false };
  // ECharts splitArea.interval 语义：返回 true 表示该索引「开始一个新区域」
  // 因此在每周的开始索引（除第一周外）返回 true，让该索引归入新的一周
  const startIdxs = new Set(intervals.map(it => it.start));
  startIdxs.delete(0);  // 第一周从 0 开始，无需分割
  return {
    show: true,
    interval: (index) => startIdxs.has(index),
    areaStyle: {
      color: ['rgba(59,130,246,0.18)', 'rgba(148,163,184,0.06)'],
    },
  };
}

// 计算 predict_date 的次一交易日（跳过周六、周日），用于目标日兜底显示实际日期
function nextTradingDay(dateStr) {
  if (!dateStr) return null;
  const d = new Date(dateStr + 'T00:00:00');
  if (isNaN(d.getTime())) return null;
  do {
    d.setDate(d.getDate() + 1);
  } while (d.getDay() === 0 || d.getDay() === 6);
  const y = d.getFullYear();
  const m = String(d.getMonth() + 1).padStart(2, '0');
  const day = String(d.getDate()).padStart(2, '0');
  return `${y}-${m}-${day}`;
}

// 日期简写：'2026-07-16' → '7-16'（去掉年份，月份去前导零）
function shortDate(s) {
  if (!s || typeof s !== 'string') return '';
  const parts = s.split('-');
  if (parts.length < 3) return s;
  return `${parseInt(parts[1], 10)}-${parts[2]}`;
}

// 成交量格式化：单位「手」，超过万/亿转单位，便于阅读
function fmtVolumeHands(v) {
  if (v == null || isNaN(v)) return '—';
  const n = +v;
  if (!n) return '0';
  if (n >= 1e8) return (n / 1e8).toFixed(2) + '亿手';
  if (n >= 1e4) return (n / 1e4).toFixed(2) + '万手';
  return n.toFixed(0) + '手';
}

// 「预测详情」头部的策略切换胶囊（2026-09-15 需求）：
// 原来这一行是统计徽章串（共 N 只 / 5日摸板命中 / 高置信 / 涨跌…），全部去掉，
// 只留不同策略的胶囊 —— 点谁就看谁的预测明细，active 跟随 predictor-strategy
// （弹窗里的下拉仍是唯一状态源，胶囊是它的快捷入口，两处始终同步）。
// 胶囊文字用短名（s.name 的「策略N」段），完整名称和策略简介放 title 悬浮。
function renderStrategyPills() {
  const el = document.getElementById('predictor-strategy-pills');
  if (!el) return;
  const cur = currentStrategy();
  el.innerHTML = _strategies.map(s => {
    const short = (s.name || s.id).split(/[-—·]/)[0];
    const tip = escapeHtml(`${s.name}${s.summary ? '：' + s.summary : ''}`);
    return `<button type="button" class="scope-pill scope-pill-sm${s.id === cur ? ' active' : ''}`
      + `" data-sid="${s.id}" title="${tip}">${escapeHtml(short)}</button>`;
  }).join('');
  el.querySelectorAll('button.scope-pill').forEach(btn => {
    btn.addEventListener('click', () => {
      const sid = btn.dataset.sid;
      const sel = document.getElementById('predictor-strategy');
      if (sel && sel.value !== sid) sel.value = sid;
      renderStrategyPills();
      renderStrategyLogic();
      Promise.all([loadToday(), loadHistory(), loadStats()]);
    });
  });
}

// 目标日展示：基准日的下一个交易日（跳过周末；法定节假日无法本地判断，仅近似）。
// 库里 target_date 生成时多为 NULL（未来交易日尚未入行情库），故由前端推算展示。
function nextTradingDayStr(dateStr) {
  if (!dateStr) return '';
  const d = new Date(dateStr + 'T00:00:00');
  if (isNaN(d)) return '';
  do { d.setDate(d.getDate() + 1); } while (d.getDay() === 0 || d.getDay() === 6);
  const p = n => String(n).padStart(2, '0');
  return `${d.getFullYear()}-${p(d.getMonth() + 1)}-${p(d.getDate())}`;
}

function predictorDateBadge(predictDate) {
  const base = predictDate || '—';
  const target = nextTradingDayStr(predictDate);
  const text = target ? `预测基准日：${base} → 目标日：${target}` : `预测基准日：${base}`;
  const tip = '预测基准日 = 基于该日收盘数据生成的预测（非完成时间）；'
    + '目标日 = 预测涨停的目标交易日（基准日下一交易日，D+1）。'
    + '主验证口径为目标日起 5 个交易日内的摸板窗口。';
  return { text, tip };
}

// ── 类型过滤：北交所 / 创业板 / ST（2026-09-18）──
// 三类标的涨跌幅规则与风险偏好都不同（北交所 30%、创业板 20%、ST 5%），
// 明细表头部给三个可单独开关的「排除」chip；选择写 localStorage，跨会话保留。
const _FILTER_KEY = 'finacal.predictorTypeFilter';
const _FILTER_DEFAULTS = { bj: true, cyb: true, st: true };
const _FILTER_LABELS = { bj: '北交所', cyb: '创业板', st: 'ST' };
let _todayFilters = (() => {
  try {
    return Object.assign({}, _FILTER_DEFAULTS, JSON.parse(localStorage.getItem(_FILTER_KEY) || '{}'));
  } catch (_) { return Object.assign({}, _FILTER_DEFAULTS); }
})();

function saveTodayFilters() {
  try { localStorage.setItem(_FILTER_KEY, JSON.stringify(_todayFilters)); } catch (_) {}
}
// 该股是否命中当前排除项（复用 stockType，保证与「类型」列徽章同一口径）
function isFilteredOut(p) {
  const t = stockType(p);
  if (t === '北交所') return !!_todayFilters.bj;
  if (t === '创业板') return !!_todayFilters.cyb;
  if (t === 'ST') return !!_todayFilters.st;
  return false;
}
function activeFilterNames() {
  return Object.keys(_FILTER_DEFAULTS).filter(k => _todayFilters[k]).map(k => _FILTER_LABELS[k]);
}

// ── 可买性分组（2026-10-13）──
// 连板/封死的票次日大概率一字开盘，挂单根本成交不了，混在名单里会误导下单。
// 拆成「可买名单」（buyable + caution）和「观察名单」（unfillable）两个视图，默认可买组。
// 与「排除」chips 的区别：这里是单选视图切换（不是剔除开关），选择写 localStorage。
const _TGROUP_KEY = 'finacal.predictorTGroup';
let _todayTGroup = (() => {
  try {
    const v = localStorage.getItem(_TGROUP_KEY);
    return (v === 'buyable' || v === 'unfillable' || v === 'all') ? v : 'buyable';
  } catch (_) { return 'buyable'; }
})();
function saveTGroup() {
  try { localStorage.setItem(_TGROUP_KEY, _todayTGroup); } catch (_) {}
}
// 与后端 orderable_preds 同一口径：tradability == 'unfillable' 即观察组
function isUnfillable(p) { return p.tradability === 'unfillable'; }

function renderTGroupChips(nBuyable, nUnfill) {
  const box = document.getElementById('predictor-tgroup-filters');
  if (!box) return;
  box.querySelectorAll('.pred-filter-chip').forEach(btn => {
    btn.classList.toggle('active', btn.dataset.tgroup === _todayTGroup);
  });
  const cnt = document.getElementById('predictor-tgroup-count');
  if (cnt) {
    const total = nBuyable + nUnfill;
    cnt.textContent = total > 0 ? `可买 ${nBuyable} · 观察 ${nUnfill}` : '';
    cnt.title = total > 0
      ? `当前策略 ${total} 只：可买名单 ${nBuyable} 只（次日开盘未涨停、有机会成交）、`
        + `观察名单 ${nUnfill} 只（连板/封死，大概率买不进）`
      : '';
  }
}

let _tgroupBound = false;
function bindTGroupFilters() {
  const box = document.getElementById('predictor-tgroup-filters');
  if (!box || _tgroupBound) return;
  _tgroupBound = true;
  box.addEventListener('click', e => {
    const btn = e.target.closest('.pred-filter-chip');
    if (!btn || !btn.dataset.tgroup) return;
    if (btn.dataset.tgroup === _todayTGroup) return;   // 单选：点当前视图不重排
    _todayTGroup = btn.dataset.tgroup;
    saveTGroup();
    // 有数据立刻切换重排，没数据只同步 chip 态
    if (_todayData && _todayData.predictions) renderToday(_todayData);
    else renderTGroupChips(0, 0);
  });
  renderTGroupChips(0, 0);
}
function renderFilterChips(hidden, total) {
  const box = document.getElementById('predictor-today-filters');
  if (!box) return;
  box.querySelectorAll('.pred-filter-chip').forEach(btn => {
    btn.classList.toggle('active', !!_todayFilters[btn.dataset.filter]);
  });
  const cnt = document.getElementById('predictor-filter-count');
  if (cnt) {
    cnt.textContent = hidden > 0 ? `已排除 ${hidden} 只` : '';
    cnt.title = hidden > 0 ? `共 ${total} 只，按当前排除条件隐藏了 ${hidden} 只` : '';
  }
}
let _todayFiltersBound = false;
function bindTodayFilters() {
  const box = document.getElementById('predictor-today-filters');
  if (!box || _todayFiltersBound) return;
  _todayFiltersBound = true;
  box.addEventListener('click', e => {
    const btn = e.target.closest('.pred-filter-chip');
    if (!btn) return;
    const k = btn.dataset.filter;
    if (!(k in _FILTER_DEFAULTS)) return;
    _todayFilters[k] = !_todayFilters[k];
    saveTodayFilters();
    // 有数据就立刻按新条件重排（排名序号一并重编），没数据只同步 chip 态
    if (_todayData && _todayData.predictions) renderToday(_todayData);
    else renderFilterChips(0, 0);
  });
  renderFilterChips(0, 0);
}

// ── 顶部同步横滚条（2026-09-17）──
// 预测明细 24 列，窄窗口下右侧列会超出容器；而表格本身几十行很长，
// 容器底部那条原生横滚条得先滚到表格底才看得见 → 在表格上方常驻一条与之
// 双向同步的横滚条（index.html 的 #predictor-today-xscroll）。
let _todayXScrollBound = false;
let _todayXScrollSync = null;
function bindTodayXScroll() {
  const wrap = document.querySelector('#predictor-today-table')?.closest('.table-wrap');
  const bar = document.getElementById('predictor-today-xscroll');
  if (!wrap || !bar) return;
  if (_todayXScrollBound) { _todayXScrollSync && _todayXScrollSync(); return; }
  _todayXScrollBound = true;
  const track = bar.firstElementChild;
  let lock = false;
  const syncWidth = () => {
    const sw = wrap.scrollWidth, cw = wrap.clientWidth;
    // 只有真的溢出才显示（窄表/宽窗口下不留一根几乎拖不动的空槽）；否则复位并藏起来
    const overflow = sw - cw > 12;
    bar.style.display = overflow ? '' : 'none';
    if (track) track.style.width = Math.max(sw, cw) + 'px';
    bar.scrollLeft = Math.max(0, Math.min(wrap.scrollLeft, sw - cw));
  };
  // 双向同步：拖动上方条 → 表格滚动；表格（触控板/底部条）滚动 → 上方条跟手
  bar.addEventListener('scroll', () => {
    if (lock) return;
    lock = true; wrap.scrollLeft = bar.scrollLeft; lock = false;
  });
  wrap.addEventListener('scroll', () => {
    if (lock) return;
    lock = true; bar.scrollLeft = wrap.scrollLeft; lock = false;
  });
  window.addEventListener('resize', () => { _todayXScrollSync && _todayXScrollSync(); });
  _todayXScrollSync = syncWidth;
  syncWidth();
}

// 表格重新渲染/卡片切换后尺寸会变，下一帧再量一次
function refreshTodayXScroll() {
  requestAnimationFrame(() => { _todayXScrollSync && _todayXScrollSync(); });
}

function renderSelectedAccuracy(date) {
  const box = document.getElementById('predictor-selected-accuracy');
  if (!box) return;
  const row = (_historyRows || []).find(r => String(r.predict_date) === String(date));
  if (!row) return;
  const verified = row.verified === 1;
  const rate = verified ? row.hit_rate : row.d1_hit_rate;
  const hit = verified ? row.n_hit : row.d1_n_hit;
  const total = verified ? row.n_predicted : row.d1_n_eval;
  const state = verified ? '5 日窗口已验证' : '次日结果已回填';
  box.innerHTML = `<span class="predictor-selected-accuracy-label">${date} 命中率</span><strong>${rate == null ? '—' : (rate * 100).toFixed(2) + '%'}</strong><span>${hit == null ? state : `${hit}/${total} · ${state}`}</span>`;
}

function renderToday(data) {
  const titleEl = document.getElementById('predictor-today-title');
  const dateEl = document.getElementById('predictor-today-date');
  const tbody = document.querySelector('#predictor-today-table tbody');
  if (!data || !data.predictions || data.predictions.length === 0) {
    titleEl.textContent = '预测详情';
    if (dateEl) {
      const badge = predictorDateBadge(data && data.predict_date);
      dateEl.textContent = badge.text;
      dateEl.title = badge.tip;
    }
    tbody.innerHTML = `<tr><td colspan="${TODAY_COLSPAN}" style="text-align:center;color:var(--text2);">点击上方"生成预测"按钮</td></tr>`;
    renderFilterChips(0, 0);
    renderTGroupChips(0, 0);
    refreshTodayXScroll();
    return;
  }
  titleEl.textContent = '预测详情';
  if (dateEl) {
    const badge = predictorDateBadge(data.predict_date);
    dateEl.textContent = badge.text;
    dateEl.title = badge.tip;
  }

  // 排序：主口径（5 日窗口）已验证的按实际涨幅降序；还没走完窗口的用 D+1 当日涨幅
  // 兜底排；两者都没有的排末尾。否则刚过一天的批次整表都是「待验证」，行序还等于随机。
  const sortVal = p => (p.actual_pct != null ? p.actual_pct
    : (p.d1_pct != null ? p.d1_pct : null));
  // 两层过滤：类型排除（北交所/创业板/ST 打勾剔除）→ 可买性分组视图（可买/观察/全部）
  // （排名序号按过滤后的顺序重编，见表尾渲染的 idx + 1）
  const all = data.predictions;
  const afterType = all.filter(p => !isFilteredOut(p));
  const rows = afterType.filter(p => _todayTGroup === 'all' ? true
    : (_todayTGroup === 'unfillable' ? isUnfillable(p) : !isUnfillable(p)));
  const nBuyable = afterType.filter(p => !isUnfillable(p)).length;
  const nUnfill = afterType.length - nBuyable;
  // 排序第一关键字是「可买组在前、观察组在后」（与后端 rank 同口径），
  // 组内再按实际涨幅降序——否则「全部」视图下两组会被涨幅混在一起
  const grpOf = p => (isUnfillable(p) ? 1 : 0);
  rows.sort((a, b) => {
    const ga = grpOf(a), gb = grpOf(b);
    if (ga !== gb) return ga - gb;
    const av = sortVal(a), bv = sortVal(b);
    if (av == null && bv == null) return 0;
    if (av == null) return 1;
    if (bv == null) return -1;
    return bv - av;
  });
  renderFilterChips(all.length - afterType.length, all.length);
  renderTGroupChips(nBuyable, nUnfill);

  // 过滤后一只不剩时给明确出口，而不是留一张空表
  if (afterType.length === 0) {
    tbody.innerHTML = `<tr><td colspan="${TODAY_COLSPAN}" style="text-align:center;color:var(--text2);">`
      + `当前排除条件（${activeFilterNames().join('、')}）下没有可显示的预测股，共 ${all.length} 只全被排除`
      + `<br><span style="font-size:11.5px;">点上方的「排除」开关取消对应类型即可恢复</span></td></tr>`;
    refreshTodayXScroll();
    return;
  }
  if (rows.length === 0) {
    // 类型过滤后还有票、但当前分组视图为空：说清是「这轮没有买不进的票」还是「全买不进」
    const msg = _todayTGroup === 'unfillable'
      ? `本轮 ${nBuyable} 只预测全部可买（无连板/封死标的），观察名单为空`
      : `本轮预测全部为连板/封死（观察名单 ${nUnfill} 只），可买名单为空`;
    tbody.innerHTML = `<tr><td colspan="${TODAY_COLSPAN}" style="text-align:center;color:var(--text2);">`
      + `${msg}<br><span style="font-size:11.5px;">点上方的「名单」切换（可买 / 观察 / 全部）查看另一组</span></td></tr>`;
    refreshTodayXScroll();
    return;
  }

  // 头部统计徽章（涨/跌/平、主口径命中、D+1 摸板、市场涨停数…）已于 2026-09-15
  // 整行去掉，换成策略切换胶囊（renderStrategyPills）。排序兜底口径不受影响。

  tbody.innerHTML = rows.map((p, idx) => {
    const verifyCell = renderVerifyCell(p);
    const mlText = p.ml_prob == null ? '—' : (p.ml_prob * 100).toFixed(1) + '%';
    const hcCell = p.high_confidence
      ? '<span class="up" style="font-weight:700;" title="高置信子集：次日摸板概率达门槛，历史精度≥60%">🌟</span>'
      : '<span style="color:var(--text2);">—</span>';
    const turnover = p.turnover_rate == null ? '—' : fmt(p.turnover_rate, 2);
    const sectorText = p.sector ? escapeHtml(p.sector) : '<span style="color:var(--text2);">—</span>';
    const sealCell = p.never_opened >= 1
      ? '<span class="up">封死</span>'
      : '<span style="color:var(--text2);">开板</span>';
    // 不同策略重合预测（2026-09-15）：不再给整行涂底色，改为独立字段
    // 「重复预测」= 该股被多少套策略同时预测（含当前策略）；1=仅本策略选中，
    // ≥2 即存在重复，数字越大越值得关注（多策略共振）。
    const overlapCnt = _todayOverlapMap[p.symbol] || 0;
    const overlapCell = overlapCnt > 1
      ? `<b style="color:var(--accent);" title="该股被 ${overlapCnt} 套策略同时预测（含当前策略）">${overlapCnt}</b>`
      : `<span style="color:var(--text2);" title="仅当前策略选中">1</span>`;
    // 展示序号：按当前排序（actual_pct 降序）重新编号，避免切换策略时后端 rank 看似乱序
    return `<tr>
      <td class="num">${idx + 1}</td>
      <td><a class="stock-link" data-symbol="${p.symbol}" data-name="${escapeHtml(p.name || '')}" title="点击查看 K 线行情">${p.symbol}</a></td>
      <td><a class="stock-link" data-symbol="${p.symbol}" data-name="${escapeHtml(p.name || '')}" title="点击查看 K 线行情">${escapeHtml(p.name || '')}</a></td>
      <td>${renderStockType(p)}</td>
      <td class="num">${overlapCell}</td>
      <td class="num"><b>${fmt(p.score, 4)}</b></td>
      <td class="num">${mlText}</td>
      <td class="num">${hcCell}</td>
      <td class="num">${renderTradability(p)}</td>
      ${renderAiCells(p)}
      <td class="num ${colorClass(p.today_pct)}">${pctStr(p.today_pct)}</td>
      <td class="num">${renderConsecBoards(p.consec_boards)}</td>
      <td class="num">${fmt(p.vol_ratio, 2)}</td>
      <td class="num">${turnover}</td>
      <td style="font-size:11px;">${sectorText}</td>
      <td class="num">${fmtVolumeHands(p.today_volume)}</td>
      <td class="num">${sealCell}</td>
      <td class="num ${colorClass(p.prev_gap)}">${pctStr(p.prev_gap)}</td>
      <td class="num">${fmt(p.amplitude, 2)}</td>
      <td class="num">${fmt(p.rsi, 1)}</td>
      <td class="num ${colorClass(p.dist_to_high)}">${pctStr(p.dist_to_high)}</td>
      <td class="num ${colorClass(p.pct_5d)}">${pctStr(p.pct_5d)}</td>
      <td class="num ${colorClass(p.pct_10d)}">${pctStr(p.pct_10d)}</td>
      <td class="num">${fmt(p.close)}</td>
      ${renderActualPct(p)}
      <td class="num">${verifyCell}</td>
    </tr>`;
  }).join('');

  // 委托点击：股票代码/名称 → 跳转 K 线详情
  bindStockLinkJump();
  refreshTodayXScroll();
}

// 表格内股票代码/名称点击跳转 K 线详情（事件委托，避免重复绑定）
let _stockLinkBound = false;
function bindStockLinkJump() {
  if (_stockLinkBound) return;
  _stockLinkBound = true;
  document.addEventListener('click', (e) => {
    const a = e.target.closest('a.stock-link');
    if (!a) return;
    e.preventDefault();
    const sym = a.dataset.symbol;
    const name = a.dataset.name || sym;
    if (!sym) return;
    if (typeof window.showDetailView === 'function') {
      window.showDetailView(sym, name);
    }
  });
}

// 该日无预测明细时，显示回测统计概要（各策略命中率），标题明确带日期
function renderTodayStats(date, strategy) {
  const titleEl = document.getElementById('predictor-today-title');
  const dateEl = document.getElementById('predictor-today-date');
  const tbody = document.querySelector('#predictor-today-table tbody');
  const idx = _compareDates ? _compareDates.indexOf(date) : -1;
  titleEl.textContent = '预测详情';
  if (dateEl) {
    const badge = predictorDateBadge(date);
    dateEl.textContent = badge.text;
    dateEl.title = badge.tip;
  }
  let rows = '';
  if (idx >= 0 && _compareSeriesData) {
    for (const sid of Object.keys(_compareSeriesData)) {
      const v = (_compareSeriesData[sid] || [])[idx];
      rows += `<tr><td style="text-align:left;">${strategyName(sid)}</td>`
        + `<td class="num">${v == null ? '—' : (v * 100).toFixed(1) + '%'}</td></tr>`;
    }
  }
  const hint = rows
    ? `<tr><td colspan="${TODAY_COLSPAN}" style="text-align:center;color:var(--text2);">`
      + `该日暂无 ${strategyName(strategy)} 预测明细，仅回测统计如下</td></tr>${rows}`
    : `<tr><td colspan="${TODAY_COLSPAN}" style="text-align:center;color:var(--text2);">该日暂无预测记录</td></tr>`;
  tbody.innerHTML = hint;
  renderFilterChips(0, 0);   // 统计概要里没有股票明细，过滤计数清空
  renderTGroupChips(0, 0);
  refreshTodayXScroll();
}

function renderConsecBoards(n) {
  if (!n || n <= 0) return '—';
  return `${n}连板`;
}

// 可买性徽章（明细表「可买性」列，2026-10-13）：可买=蓝 / 谨慎=橙 / 买不进=灰。
// hover 里给出风险估计（unfill_risk）与可交易概率（p_trade），方便判断"差多少"；
// 老批次无评估字段时后端会兜底补算，仍缺的显示 —
function renderTradability(p) {
  const t = p.tradability;
  if (!t) return '<span style="color:var(--text2);" title="该批预测无可买性评估数据">—</span>';
  const risk = p.unfill_risk != null ? `风险估计 ${(p.unfill_risk * 100).toFixed(0)}%` : '';
  const pt = p.p_trade != null ? `可交易概率 ${(p.p_trade * 100).toFixed(1)}%` : '';
  const extra = [risk, pt].filter(Boolean).join('；');
  if (t === 'unfillable') {
    return `<span class="td-badge td-unfill" title="次日大概率一字板/封死（连板/封板形态），挂单无法成交${extra ? '；' + extra : ''}">买不进</span>`;
  }
  if (t === 'caution') {
    return `<span class="td-badge td-caution" title="有一定买不进风险（连板/封板偏强），建议谨慎${extra ? '；' + extra : ''}">谨慎</span>`;
  }
  return `<span class="td-badge td-buyable" title="次日开盘未涨停，存在成交机会${extra ? '；' + extra : ''}">可买</span>`;
}

// D+1 口径小标。主口径（5 日窗口摸板）没走完时明细表用次日结果兜底，必须标清口径，
// 否则「✓ 摸板」会被当成 5 日窗口的结论——两者差异很大（4.7% vs 摸板率）。
function d1Badge(title) {
  return `<span class="predictor-doc-tag" style="font-size:10px;padding:1px 4px;margin-left:3px;"`
    + ` title="${title}">D+1</span>`;
}

function renderVerifyCell(p) {
  // actual_limit_up: null/-1=5 日窗口未验证, 0=未命中, 1=命中
  if (p.actual_limit_up === 1) {
    return `<span class="up">✓ 命中 ${pctStr(p.actual_pct)}</span>`;
  }
  if (p.actual_limit_up === 0) {
    return `<span class="down">✗ ${pctStr(p.actual_pct)}</span>`;
  }
  // 5 日窗口还没走完 → 用次日摸板结果兜底，别让整列都停在「待验证」
  const tip = '5 日窗口未走完，此处是次日(D+1)摸板口径；5 日窗口口径会自动补上';
  if (p.actual_d1_touch === 1) return '<span class="up">✓ 摸板</span>' + d1Badge(tip);
  if (p.actual_d1_touch === 0) return '<span class="down">✗ 未摸板</span>' + d1Badge(tip);
  return '<span style="color:var(--text2);">待验证</span>';
}

function stockType(p) {
  const sym = (p.symbol || '').toString();
  const nm = (p.name || '').toString();
  if (nm.indexOf('退') >= 0) return '退市';
  if (nm.indexOf('ST') >= 0) return 'ST';
  if (sym.startsWith('300') || sym.startsWith('301')) return '创业板';
  if (sym.startsWith('688') || sym.startsWith('689')) return '科创板';
  if (sym.startsWith('8') || sym.startsWith('920')) return '北交所';
  if (sym.startsWith('60')) return '沪';
  if (sym.startsWith('000') || sym.startsWith('001') || sym.startsWith('002') || sym.startsWith('003')) return '深';
  return '其他';
}

const _STOCK_TYPE_COLOR = {
  '创业板': '#16a34a', '科创板': '#2563eb', 'ST': '#dc2626', '退市': '#9ca3af',
  '沪': '#0891b2', '深': '#d97706', '北交所': '#7c3aed', '其他': '#6b7280',
};

function renderStockType(p) {
  const t = stockType(p);
  const c = _STOCK_TYPE_COLOR[t] || '#6b7280';
  return `<span style="display:inline-block;padding:1px 7px;border-radius:6px;font-size:11px;color:#fff;background:${c};white-space:nowrap;">${t}</span>`;
}

// 实际涨幅列：涨=红，跌=绿；涨停(actual_limit_up=1)=红色加粗加方框
// 5 日窗口未走完时退化为 D+1 当日涨幅（带 D+1 小标）——口径不同，必须能一眼区分
function renderActualPct(p) {
  const isD1 = (p.actual_pct == null) && (p.d1_pct != null);
  const v = isD1 ? p.d1_pct : p.actual_pct;
  if (v == null) return '<td class="num" style="color:var(--text2);">—</td>';
  const txt = pctStr(v);
  const badge = isD1
    ? d1Badge('5 日窗口未走完，此处为次日(D+1)当日涨幅，不是窗口内最大涨幅')
    : '';
  if (p.actual_limit_up === 1) {
    return `<td class="num" style="color:#ef4444;font-weight:700;border:1.5px solid #ef4444;border-radius:4px;background:rgba(239,68,68,.08);">${txt}</td>`;
  }
  if (v > 0) return `<td class="num" style="color:#ef4444;">${txt}${badge}</td>`;
  if (v < 0) return `<td class="num" style="color:#10b981;">${txt}${badge}</td>`;
  return `<td class="num" style="color:var(--text2);">${txt}${badge}</td>`;
}

// ─────────────────────────────────────────────
// 进度条
// ─────────────────────────────────────────────
function showProgress(title = '任务进行中') {
  const panel = document.getElementById('predictor-progress-panel');
  document.getElementById('predictor-progress-title').textContent = title;
  updateProgress(0, '排队中...');
  panel.classList.remove('done', 'error');
  panel.style.display = '';
}

function hideProgress() {
  // 延迟隐藏，让用户看到完成状态
  setTimeout(() => {
    const panel = document.getElementById('predictor-progress-panel');
    if (panel) panel.style.display = 'none';
  }, 1200);
}

function updateProgress(pct, msg) {
  const fill = document.getElementById('predictor-progress-fill');
  const pctEl = document.getElementById('predictor-progress-pct');
  const msgEl = document.getElementById('predictor-progress-msg');
  const panel = document.getElementById('predictor-progress-panel');
  if (fill) fill.style.width = pct + '%';
  if (pctEl) pctEl.textContent = pct + '%';
  if (msgEl && msg) msgEl.textContent = msg;
  if (panel) panel.classList.remove('done', 'error');
}

function markProgressDone(msg) {
  const panel = document.getElementById('predictor-progress-panel');
  const msgEl = document.getElementById('predictor-progress-msg');
  const pctEl = document.getElementById('predictor-progress-pct');
  if (pctEl) pctEl.textContent = '100%';
  const fill = document.getElementById('predictor-progress-fill');
  if (fill) fill.style.width = '100%';
  if (msgEl && msg) msgEl.textContent = msg;
  if (panel) panel.classList.add('done');
}

function markProgressError(msg) {
  const panel = document.getElementById('predictor-progress-panel');
  const msgEl = document.getElementById('predictor-progress-msg');
  if (msgEl && msg) msgEl.textContent = msg;
  if (panel) panel.classList.add('error');
}

/**
 * 轮询任务进度直到完成。
 * @param {string} jobId
 * @param {function} onDone - 完成回调，参数为 result
 * @param {function} [onError] - 失败回调，参数为 error message
 */
function pollJob(jobId, onDone, onError) {
  if (_pollingTimer) clearInterval(_pollingTimer);
  _pollingTimer = setInterval(async () => {
    try {
      const job = await apiGet(`/api/predict/limit_up/job/${jobId}`);
      if (!job) return;
      updateProgress(job.progress || 0, job.message || '');
      if (job.status === 'done') {
        clearInterval(_pollingTimer);
        _pollingTimer = null;
        markProgressDone(job.message);
        onDone(job.result);
      } else if (job.status === 'error') {
        clearInterval(_pollingTimer);
        _pollingTimer = null;
        markProgressError(job.message || job.error || '失败');
        if (onError) onError(job.error || job.message);
      }
    } catch (_) {
      // 网络瞬时错误，继续轮询
    }
  }, 800);
}

// ─────────────────────────────────────────────
// 生成预测（异步 + 进度条）
// ─────────────────────────────────────────────
async function onGenerate() {
  const date = document.getElementById('predictor-date').value;
  const topk = parseInt(document.getElementById('predictor-topk').value, 10);
  const exDel = document.getElementById('predictor-exclude-delisted').checked;
  const exCyb = document.getElementById('predictor-exclude-cyb').checked;
  const exSt = document.getElementById('predictor-exclude-st').checked;
  if (!date) {
    showToast('请选择预测日期', 'error');
    return;
  }
  const btn = document.getElementById('predictor-generate-btn');
  btn.disabled = true;
  const oldText = btn.textContent;
  btn.textContent = '生成中...';

  showProgress('生成涨停预测');
  try {
    const data = await apiPost('/api/predict/limit_up/generate', {
      predict_date: date,
      top_k: topk || 50,
      strategy: currentStrategy(),
      exclude_delisted: exDel,
      exclude_cyb: exCyb,
      exclude_st: exSt,
    });
    pollJob(data.job_id, async (result) => {
      btn.disabled = false;
      btn.textContent = oldText;
      if (result) {
        showToast(`已生成 ${result.n_predictions} 条预测（目标日 ${result.target_date || '—'}）`, '');
        // 直接展示刚生成的预测
        _todayData = {
          predict_date: result.predict_date,
          predictions: (result.predictions || []).map(p => ({
            ...p,
            target_date: result.target_date,
            actual_limit_up: -1,
            actual_pct: null,
          })),
        };
        await loadOverlapMap(result.predict_date);
        renderToday(_todayData);
        Promise.all([loadHistory(), loadStats()]);
        // 生成成功后自动关闭配置弹窗
        closePredictorConfig();
      }
      hideProgress();
    }, (errMsg) => {
      btn.disabled = false;
      btn.textContent = oldText;
      showToast('生成预测失败: ' + errMsg, 'error');
      hideProgress();
    });
  } catch (e) {
    btn.disabled = false;
    btn.textContent = oldText;
    showToast('生成预测失败: ' + e.message, 'error');
    hideProgress();
  }
}

// ─────────────────────────────────────────────
// 验证
// ─────────────────────────────────────────────
async function onVerifyLatest() {
  const btn = document.getElementById('predictor-verify-btn');
  btn.disabled = true;
  const oldText = btn.textContent;
  btn.textContent = '验证中...';
  try {
    const data = await apiPost('/api/predict/limit_up/verify', { strategy: currentStrategy() });
    showToast(`验证完成：预测 ${data.n_predicted} 只，命中 ${data.n_hit} 只，命中率 ${(data.hit_rate * 100).toFixed(2)}%`, '');
    await Promise.all([loadToday(), loadHistory(), loadStats()]);
    closePredictorConfig();
  } catch (e) {
    showToast('验证失败: ' + e.message, 'error');
  } finally {
    btn.disabled = false;
    btn.textContent = oldText;
  }
}

// ─────────────────────────────────────────────
// 历史预测统计
// ─────────────────────────────────────────────
async function loadHistory() {
  try {
    const data = await apiGet(`/api/predict/limit_up/history?limit=60&strategy=${currentStrategy()}`);
    _historyRows = Array.isArray(data) ? data : [];
    renderHistory(_historyRows);
    renderSelectedAccuracy(_todayData && _todayData.predict_date);
  } catch (e) {
    showToast('加载历史失败: ' + e.message, 'error');
  }
}

function renderHistory(rows) {
  const tbody = document.querySelector('#predictor-history-table tbody');
  if (!rows || rows.length === 0) {
    tbody.innerHTML = '<tr><td colspan="12" style="text-align:center;color:var(--text2);">暂无历史记录</td></tr>';
    return;
  }
  tbody.innerHTML = rows.map(r => {
    const verified = r.verified === 1;
    // 命中数/命中率：优先 5 日窗口已验证值；未验证但有 D+1 数据时，用 D+1 摸板口径兜底显示
    const d1Ready = r.d1_hit_rate != null && (r.d1_n_eval || 0) > 0;
    const useD1 = !verified && d1Ready;
    let nHitText, hitRateText, hitTitle = '';
    if (verified) {
      nHitText = r.n_hit;
      hitRateText = (r.hit_rate * 100).toFixed(2) + '%';
      hitTitle = '5 个交易日窗口已验证';
    } else if (useD1) {
      nHitText = r.d1_n_hit;
      hitRateText = (r.d1_hit_rate * 100).toFixed(2) + '%';
      hitTitle = `次日(D+1)摸板口径 ${r.d1_n_hit}/${r.d1_n_eval}，5 日窗口待验证`;
    } else {
      nHitText = '—';
      hitRateText = '待验证';
    }
    const hitN = verified ? r.n_hit : r.d1_n_hit;
    const hitCls = (verified || useD1) ? (hitN > 0 ? 'up' : 'down') : '';
    // D+1 口径小标
    const d1Badge = useD1
      ? ' <span class="predictor-doc-tag" style="font-size:10px;padding:1px 5px;">D+1</span>' : '';
    // 高置信子集（双层口径）：hc_verified=1 且 n_hc>0 时展示命中统计
    const hasHc = (r.n_hc || 0) > 0;
    const hcVerified = r.hc_verified === 1 && hasHc;
    const hcText = hcVerified ? `${r.n_hc_hit}/${r.n_hc}` : (hasHc ? '待验证' : '—');
    const hcRateText = hcVerified && r.hc_hit_rate != null
      ? (r.hc_hit_rate * 100).toFixed(1) + '%' : '—';
    // 可交易口径（2026-10-13）：剔除"次日开盘即涨停买不进"样本后的命中率。
    // n_tradable/n_tradable_hit 由 verify 回填；未验证批次即使已有计数也先显示「待验证」，
    // 避免 5 日窗口没走完时 0 命中被误读成真实成绩
    const hasTrad = (r.n_tradable || 0) > 0;
    const tradReady = verified && hasTrad;
    const tradText = tradReady ? `${r.n_tradable_hit || 0}/${r.n_tradable}` : (hasTrad ? '待验证' : '—');
    const tradRateText = tradReady && r.tradeable_hit_rate != null
      ? (r.tradeable_hit_rate * 100).toFixed(1) + '%' : '—';
    const tradTitle = tradReady
      ? `可成交 ${r.n_tradable} 只中 ${r.n_tradable_hit || 0} 只摸到涨停（5 日窗口）`
      : '5 日窗口验证后可交易口径才有值';
    const verifiedAt = r.verified_at
      ? new Date(r.verified_at).toLocaleString('zh-CN', { hour12: false })
      : '—';
    return `<tr>
      <td>${r.predict_date}</td>
      <td>${r.target_date || '—'}</td>
      <td class="num">${r.n_predicted}</td>
      <td class="num ${hitCls}">${nHitText}</td>
      <td class="num"${hitTitle ? ` title="${hitTitle}"` : ''}>${hitRateText}${d1Badge}</td>
      <td class="num ${hcVerified ? (r.n_hc_hit > 0 ? 'up' : 'down') : ''}">${hcText}</td>
      <td class="num">${hcRateText}</td>
      <td class="num ${tradReady ? (r.n_tradable_hit > 0 ? 'up' : 'down') : ''}" title="${tradTitle}">${tradText}</td>
      <td class="num" title="${tradTitle}">${tradRateText}</td>
      <td class="num">${r.avg_score != null ? fmt(r.avg_score, 4) : '—'}</td>
      <td>${verifiedAt}</td>
      <td><button class="btn-sm" onclick="openInterpretModal('${r.predict_date}')">🤖 AI 解读</button></td>
    </tr>`;
  }).join('');
}

// ─────────────────────────────────────────────
// AI 复盘解读（独立历史批次，agnes-2.5-flash）
// ─────────────────────────────────────────────
async function openInterpretModal(predictDate) {
  const mask = document.getElementById('interpret-modal');
  const titleEl = document.getElementById('interpret-modal-title');
  const bodyEl = document.getElementById('interpret-modal-body');
  const btn = document.getElementById('interpret-push-btn');
  if (!mask) return;
  mask.style.display = 'flex';
  titleEl.textContent = `🤖 AI 解读 · ${predictDate}`;
  bodyEl.innerHTML = '<div class="predictor-progress-msg">解读生成中（agnes-2.5-flash）…</div>';
  if (btn) { btn.dataset.predictDate = predictDate; btn.disabled = false; btn.textContent = '📤 推送飞书'; }
  try {
    const data = await apiPost('/api/predict/limit_up/interpret', { predict_date: predictDate });
    if (!data || data.code !== 0) {
      bodyEl.innerHTML = `<div class="predictor-progress-msg" style="color:var(--down);">生成失败：${(data && data.msg) || '未知错误'}</div>`;
      return;
    }
    const interp = escapeHtml(data.data.interpretation || '（空）');
    // 简单把换行转成段落，便于阅读
    const html = interp.split('\n').map(l => l.trim() ? `<p style="margin:4px 0;line-height:1.7;">${l}</p>` : '').join('');
    bodyEl.innerHTML = html;
  } catch (e) {
    bodyEl.innerHTML = `<div class="predictor-progress-msg" style="color:var(--down);">请求失败：${escapeHtml(e.message)}</div>`;
  }
}

function closeInterpretModal() {
  const mask = document.getElementById('interpret-modal');
  if (mask) mask.style.display = 'none';
}

async function onInterpretPush() {
  const btn = document.getElementById('interpret-push-btn');
  const bodyEl = document.getElementById('interpret-modal-body');
  const predictDate = btn && btn.dataset.predictDate;
  if (!predictDate) return;
  btn.disabled = true;
  const orig = btn.textContent;
  btn.textContent = '推送中...';
  try {
    const data = await apiPost('/api/predict/limit_up/interpret', { predict_date: predictDate, push: true });
    if (data && data.code === 0) {
      showToast('AI 解读已推送飞书', 'success');
      const pushed = data.data && data.data.pushed;
      bodyEl.insertAdjacentHTML('beforeend',
        `<p style="color:var(--text3);margin-top:8px;">✅ 已推送飞书（${pushed ? '成功' : '未发送/未配置'}）</p>`);
    } else {
      showToast('推送失败：' + ((data && data.msg) || '未知'), 'error');
    }
  } catch (e) {
    showToast('推送失败：' + e.message, 'error');
  } finally {
    btn.disabled = false;
    btn.textContent = orig;
  }
}

// HTML inline onclick 无法访问 ES module 作用域，挂到 window 全局以生效
window.openInterpretModal = openInterpretModal;
window.closeInterpretModal = closeInterpretModal;
window.onInterpretPush = onInterpretPush;

// ─────────────────────────────────────────────
// 整体统计 + 准确率趋势曲线
// ─────────────────────────────────────────────
/** 图表主题色：跟随 CSS 变量（暗色模式切换后自动适配）。 */
function chartThemeColors() {
  const dark = document.documentElement.getAttribute('data-theme') === 'dark';
  const cs = getComputedStyle(document.documentElement);
  const v = name => (cs.getPropertyValue(name) || '').trim();
  return {
    text: v('--text2') || (dark ? '#94a3b8' : '#475569'),
    text3: v('--text3') || (dark ? '#64748b' : '#8e8e93'),
    split: dark ? 'rgba(84,84,88,.45)' : '#e9f1fb',
    axisLine: dark ? 'rgba(84,84,88,.65)' : '#d8e5f5',
    markLine: dark ? '#5b6b84' : '#94a9c4',
    // 周胶囊（横轴下方圈住同一周的交易日）
    capsuleStroke: dark ? '#6EA8E8' : '#378ADD',
    capsuleFill: dark ? 'rgba(110,168,232,0.10)' : 'rgba(55,138,221,0.07)',
  };
}

async function loadStats() {
  try {
    const data = await apiGet(`/api/predict/limit_up/stats?strategy=${currentStrategy()}`);
    renderOverallStats(data && data.overall, data && data.hc_overall, data && data.trade_overall);
    renderAccuracyTrend(data && data.trend);
  } catch (e) {
    // 静默
  }
}

function renderOverallStats(o, hc, trade) {
  const cards = document.querySelectorAll('#predictor-overall-stats .summary-card');
  if (!o) return;
  const vals = [
    { v: (o.overall_hit_rate * 100).toFixed(2) + '%', s: `${o.total_hit}/${o.total_predicted}` },
    hc
      ? { v: (hc.hc_hit_rate * 100).toFixed(1) + '%', s: `🌟 ${hc.total_hc_hit}/${hc.total_hc} 次日摸板` }
      : { v: '—', s: '暂无高置信数据' },
    trade
      ? { v: (trade.tradeable_hit_rate * 100).toFixed(1) + '%', s: `🎯 ${trade.total_tradable_hit}/${trade.total_tradable} 可成交样本` }
      : { v: '—', s: '暂无数据' },
    { v: o.n_days, s: '已验证' },
    { v: o.total_predicted, s: '总预测' },
    { v: o.total_hit, s: '总命中' },
  ];
  cards.forEach((card, i) => {
    if (vals[i]) {
      card.querySelector('.summary-value').textContent = vals[i].v;
      card.querySelector('.summary-sub').textContent = vals[i].s;
    }
  });
}

function renderAccuracyTrend(trend) {
  const el = document.getElementById('predictor-accuracy-chart');
  const metaEl = document.getElementById('predictor-trend-meta');
  const tc = chartThemeColors();
  if (typeof echarts === 'undefined') {
    el.innerHTML = '<div style="display:flex;align-items:center;justify-content:center;height:100%;color:var(--text2);font-size:13px;">图表库未加载（需访问 CDN）</div>';
    return;
  }
  if (!trend || trend.length === 0) {
    metaEl.textContent = '暂无数据';
    if (_accuracyChart) { _accuracyChart.clear(); }
    return;
  }
  // 横轴口径：结果日 = 预测日之后的第一个交易日。
  // 这样 9-11 这一列显示的就是 9-10 那批预测的次日命中率（结果已出），
  // 最新一列不会再是空的；当天刚生成、还没到结果日的批次直接不上图。
  // 只保留「次日口径真的有数据」的批次：早期批次是 v2 之前生成的，
  // 压根没有 actual_d1_touch，留在图上只会让左半边空一大片并误报“待次日收盘”。
  const usable = t => (t.d1_n_eval || 0) > 0 || (t.n_hc || 0) > 0 || (t.n_tradable || 0) > 0;
  const hasResultDate = trend.some(t => t.result_date);
  const rows = trend.filter(usable).filter(t => (hasResultDate ? !!t.result_date : true));
  const dates = rows.map(t => t.result_date || nextTradingDay(t.date) || t.date);
  const srcDates = rows.map(t => t.date);   // 每一列背后的「预测日」，用于 tooltip 与点击联动
  if (!dates.length) {
    metaEl.textContent = '暂无已完成验证的数据';
    if (_accuracyChart) { _accuracyChart.clear(); }
    return;
  }

  // 主名单「次日摸板率」：actual_d1_touch 就绪即刷新，不用等 5 日窗口
  const rates = rows.map(t => t.d1_hit_rate != null ? +(t.d1_hit_rate * 100).toFixed(1) : null);
  // 高置信子集曲线（hc_verified 后才有值）
  const hasHcSeries = rows.some(t => t.hc_hit_rate != null);
  const hcRates = rows.map(t => t.hc_hit_rate != null ? +(t.hc_hit_rate * 100).toFixed(1) : null);
  const hcHits = rows.map(t => t.hc_hit_rate != null
    ? `${t.n_hc_hit}/${t.n_hc}` : ((t.n_hc || 0) > 0 ? '待验证' : '—'));
  // 可交易口径曲线：剔除"次日开盘即涨停买不进"的样本后的摸板率（5 日窗口）。
  // 与上面两条 D+1 口径不同源，且要等该批 5 日窗口验证完才出点，所以曲线天然滞后
  const hasTradeSeries = rows.some(t => t.tradeable_hit_rate != null);
  const tradeRates = rows.map(t => t.tradeable_hit_rate != null ? +(t.tradeable_hit_rate * 100).toFixed(1) : null);
  const tradeHits = rows.map(t => t.tradeable_hit_rate != null
    ? `${t.n_tradable_hit || 0}/${t.n_tradable}` : ((t.n_tradable || 0) > 0 ? '待验证' : '—'));

  const nPending = rows.filter(t => t.d1_hit_rate == null).length;
  metaEl.textContent = `横轴=结果日（该日收盘后算出的命中率，对应前一交易日的预测） · 近 ${dates.length} 个交易日`
    + ` · 绿线=主名单次日摸板率 · 橙线=高置信子集次日摸板率`
    + (hasTradeSeries ? ` · 紫线=可交易命中率（5日窗口，剔除买不进）` : '')
    + (nPending ? ` · ${nPending} 天待次日收盘` : '');
  const lastD1 = [...rows].reverse().find(t => t.d1_hit_rate != null);
  if (lastD1) {
    metaEl.textContent += ` · 最新结果 ${shortDate(lastD1.result_date || lastD1.date)}（来自 ${shortDate(lastD1.date)} 的预测）`;
  }
  if (!_accuracyChart) _accuracyChart = echarts.init(el);

  _trendDates = dates;   // 横轴（结果日），selectTrendDate 里做 markPoint 坐标用
  _trendRates = rates;

  // 选中点的高亮标记（重绘时保持，挂在主曲线上）
  const markPoint = _selectedTrendIdx != null && dates[_selectedTrendIdx] != null ? {
    symbol: 'pin', symbolSize: 14, itemStyle: { color: '#16a34a' }, label: { show: false },
    data: [{ coord: [dates[_selectedTrendIdx], rates[_selectedTrendIdx] != null ? rates[_selectedTrendIdx] : 0] }],
  } : undefined;

  const series = [{
    name: '主名单 · 次日摸板率',
    type: 'line', smooth: true, data: rates,
    itemStyle: { color: '#16a34a' },
    lineStyle: { width: 2.5 },
    areaStyle: { color: 'rgba(22,163,74,0.12)' },
    markPoint,
    markLine: {
      symbol: 'none', silent: true,
      data: [{ yAxis: 20, lineStyle: { color: tc.markLine, type: 'dashed', width: 1 } }],
    },
  }];
  if (hasHcSeries) {
    series.push({
      name: '🌟高置信 · 次日',
      type: 'line', smooth: true, data: hcRates,
      itemStyle: { color: '#f59e0b' },
      lineStyle: { width: 1.5, type: 'dotted' },
      symbolSize: 5,
    });
  }
  if (hasTradeSeries) {
    series.push({
      name: '🎯可交易 · 5日窗口',
      type: 'line', smooth: true, data: tradeRates,
      itemStyle: { color: '#8b5cf6' },
      lineStyle: { width: 1.5, type: 'dashed' },
      symbolSize: 5,
    });
  }

  // 胶囊左右留白：必须真的盖过刻度文字，否则边框会从日期中间穿过去（"9-02" 被竖线切成两半）。
  // 所以按实际渲染字号量一下最宽的那个日期文字（如 "12-31"），取半宽再加 6px 余量，
  // 而不是写死 10px——写死的话 11px 字号的 "9-02" 就有约 12px 半宽，边框必然压字。
  const capPadX = (() => {
    let half = 12;   // 兜底：11px 字号下 "9-02" 约 23px 宽
    try {
      const ctx = document.createElement('canvas').getContext('2d');
      ctx.font = '11px sans-serif';   // 与 axisLabel 的 fontSize: 11 保持一致
      half = Math.max(...dates.map(d => ctx.measureText(shortDate(d)).width)) / 2;
    } catch (_) { /* 拿不到 canvas 就用兜底值 */ }
    return Math.ceil(half) + 6;
  })();

  // 同周连续交易日用胶囊圈起来（画在横轴刻度下方，周一~周五一组）。
  // 用 custom series 而不是 markArea：markArea 只能画在网格内部出不来到刻度行；
  // custom series 的 renderItem 每次渲染都会重跑，resize 后位置自动跟着更新。
  const weekCapsules = buildWeekSplitAreas(dates).intervals;
  if (weekCapsules.length) {
    series.push({
      name: '__week_capsule__',
      type: 'custom',
      silent: true,
      animation: false,
      clip: false,
      z: 2,
      data: weekCapsules.map(g => [g.start, g.end]),
      renderItem: (params, api) => {
        const p1 = api.coord([api.value(0), 0]);
        const p2 = api.coord([api.value(1), 0]);
        const x1 = Math.min(p1[0], p2[0]);
        const x2 = Math.max(p1[0], p2[0]);
        const y = p1[1] + 4;   // p1[1] = y 轴 0 值处 = 网格底边，胶囊刚好压在刻度文字上
        // 留白按刻度文字半宽算，但不超过半个刻度带宽，免得相邻两周的胶囊粘在一起
        let band = 0;
        try { band = api.size([1, 0])[0]; } catch (_) { band = 0; }
        const pad = band > 0 ? Math.max(6, Math.min(capPadX, band / 2 - 3)) : capPadX;
        return {
          type: 'rect',
          shape: { x: x1 - pad, y, width: (x2 - x1) + pad * 2, height: 20, r: 10 },
          // 填充很淡：胶囊是画在刻度文字之上的图层，填色重了会把日期压灰
          style: { fill: tc.capsuleFill, stroke: tc.capsuleStroke, lineWidth: 1 },
        };
      },
    });
  }
  // 胶囊是辅助图层，别让它混进图例
  const legendNames = series.map(s => s.name).filter(n => n !== '__week_capsule__');

  const legendShow = hasHcSeries || hasTradeSeries;
  _accuracyChart.setOption({
    tooltip: {
      trigger: 'axis',
      formatter: params => {
        const idx = params[0].dataIndex;
        const r = rows[idx] || {};
        // 用大白话把口径讲全：预测的是哪一天、当天全市场多少只涨停、
        // 我们预测几只、其中几只摸到涨停、准确率多少。
        let s = `<b>预测 ${shortDate(dates[idx])} 日数据</b>`
              + `<span style="color:#94a3b8">（${shortDate(srcDates[idx])} 收盘后生成）</span>`;
        if (r.market_limit_count != null) s += `<br/>当日全市场涨停 ${r.market_limit_count} 股`;
        s += `<br/>主名单：预测 ${r.d1_n_eval || 0} 股`;
        if (rates[idx] != null) {
          s += `，当日共 ${r.d1_n_hit} 股摸到涨停，准确率 <b>${rates[idx]}%</b>`;
        } else {
          s += `，结果未出`;
        }
        if (hasHcSeries) {
          s += `<br/>🌟 高置信子集：`
             + (hcRates[idx] != null
                ? `预测 ${r.n_hc} 股，当日共 ${r.n_hc_hit} 股摸到涨停，准确率 <b>${hcRates[idx]}%</b>`
                : hcHits[idx]);
        }
        if (hasTradeSeries) {
          // 可交易口径是 5 日窗口，比上面两条 D+1 口径晚几天才有；未验证批次给「待验证」
          s += `<br/>🎯 可交易口径（5日窗口）：`
             + (tradeRates[idx] != null
                ? `能成交 ${r.n_tradable} 股，其中 ${r.n_tradable_hit || 0} 股摸到涨停，准确率 <b>${tradeRates[idx]}%</b>`
                : tradeHits[idx]);
        }
        return s;
      },
    },
    legend: legendShow ? { top: 0, right: 10, data: legendNames, textStyle: { fontSize: 11, color: tc.text } } : undefined,
    // bottom 留够：刻度文字(~8-19px) → 周胶囊(~3-23px) → 轴名(~38-51px)
    grid: { left: 50, right: 20, top: legendShow ? 34 : 24, bottom: 68 },
    xAxis: { type: 'category', data: dates,
             // 横轴是「结果日」：该日收盘后算出的命中率，对应的是前一交易日的预测
             name: '结果日（该日收盘后算出）', nameLocation: 'middle', nameGap: 38,
             nameTextStyle: { fontSize: 11, fontWeight: 'bold', color: tc.text3 },
             axisLabel: { fontSize: 11, color: tc.text, formatter: v => shortDate(v) },
             axisLine: { lineStyle: { color: tc.axisLine } },
             splitArea: weekSplitAreaOpts(dates) },
    yAxis: {
      type: 'value', name: '命中率%', min: 0, max: 100,
      axisLabel: { formatter: '{value}%', fontSize: 11, color: tc.text },
      splitLine: { lineStyle: { color: tc.split } },
    },
    series,
  }, true);

  // 点击曲线任意位置 → 按 x 坐标定位最近的结果日，联动显示「对应预测日」的明细
  _accuracyChart.getZr().off('click');
  _accuracyChart.getZr().on('click', e => {
    const point = [e.offsetX, e.offsetY];
    if (!_accuracyChart.containPixel('grid', point)) return;
    const xIdx = _accuracyChart.convertFromPixel({ seriesIndex: 0 }, point)[0];
    const idx = Math.max(0, Math.min(dates.length - 1, Math.round(xIdx)));
    const pd = srcDates[idx];
    if (pd) selectTrendDate(pd, idx, 'accuracy');
  });
}

async function selectTrendDate(date, idx, source) {
  _selectedTrendIdx = idx;
  // 命中率趋势图高亮 / 清除
  if (_accuracyChart) {
    if (source === 'accuracy' && _trendDates[idx] != null) {
      _accuracyChart.setOption({
        series: [{
          markPoint: {
            symbol: 'pin', symbolSize: 14, itemStyle: { color: '#f59e0b' }, label: { show: false },
            data: [{ coord: [_trendDates[idx], _trendRates[idx] != null ? _trendRates[idx] : 0] }],
          },
        }],
      });
    } else {
      _accuracyChart.setOption({ series: [{ markPoint: { data: [] } }] });
    }
  }
  // 策略对比图高亮 / 清除
  if (_compareChart) {
    if (source === 'compare' && _compareDates[idx] != null) {
      const x = _compareDates[idx];
      let y = 0;
      for (const sid of Object.keys(_compareSeriesData || {})) {
        const v = (_compareSeriesData[sid] || [])[idx];
        if (v != null) { y = v; break; }
      }
      _compareChart.setOption({
        series: [{
          markPoint: {
            symbol: 'pin', symbolSize: 14, itemStyle: { color: '#f59e0b' }, label: { show: false },
            data: [{ coord: [x, y] }],
          },
        }],
      });
    } else {
      _compareChart.setOption({ series: [{ markPoint: { data: [] } }] });
    }
  }
  await loadDayPredictions(date);
}

async function loadDayPredictions(predictDate) {
  try {
    const data = await apiGet(
      `/api/predict/limit_up/today?strategy=${currentStrategy()}&predict_date=${predictDate}`);
    await loadOverlapMap(predictDate);
    const preds = (data && data.predictions) || [];
    if (preds.length > 0) {
      renderToday(data);
    renderSelectedAccuracy(data && data.predict_date);
    } else {
      // 该日无预测明细（如早期仅有回测统计的日期）→ 显示回测统计概要，带明确日期标题
      renderTodayStats(predictDate, currentStrategy());
    }
    const el = document.getElementById('predictor-today-title');
    if (el && el.scrollIntoView) el.scrollIntoView({ behavior: 'smooth', block: 'nearest' });
  } catch (e) {
    showToast(`加载 ${predictDate} 预测失败: ` + e.message, 'error');
  }
}

// ─────────────────────────────────────────────
// 回测（异步 + 进度条）
// ─────────────────────────────────────────────
async function onRunBacktest() {
  const start = document.getElementById('predictor-bt-start').value;
  const end = document.getElementById('predictor-bt-end').value;
  const topk = parseInt(document.getElementById('predictor-bt-topk').value, 10);
  const btStratEl = document.getElementById('predictor-bt-strategy');
  const btStrategy = (btStratEl && btStratEl.value) || _defaultStrategy;
  if (!start || !end) {
    showToast('请选择回测区间', 'error');
    return;
  }
  const btn = document.getElementById('predictor-bt-run');
  btn.disabled = true;
  const oldText = btn.textContent;
  btn.textContent = '回测中...';

  showProgress('历史回测');
  try {
    const data = await apiPost('/api/predict/limit_up/backtest', {
      start_date: start,
      end_date: end,
      top_k: topk || 50,
      strategy: btStrategy,
    });
    pollJob(data.job_id, (result) => {
      btn.disabled = false;
      btn.textContent = oldText;
      if (result && !result.error) {
        _lastBacktest = result;
        renderBacktest(result);
        showToast(`回测完成：${result.n_days} 天，平均命中率 ${(result.overall_hit_rate * 100).toFixed(2)}%`, '');
      } else if (result && result.error) {
        showToast(result.error, 'error');
      }
      hideProgress();
    }, (errMsg) => {
      btn.disabled = false;
      btn.textContent = oldText;
      showToast('回测失败: ' + errMsg, 'error');
      hideProgress();
    });
  } catch (e) {
    btn.disabled = false;
    btn.textContent = oldText;
    showToast('回测失败: ' + e.message, 'error');
    hideProgress();
  }
}

function renderBacktest(data) {
  // 顶部统计卡片
  const cards = document.querySelectorAll('#predictor-bt-stats .summary-card');
  const vals = [
    { v: `${data.start_date} ~ ${data.end_date}`, s: `Top ${data.top_k}` },
    { v: data.n_days, s: '预测天数' },
    { v: (data.overall_hit_rate * 100).toFixed(2) + '%', s: `日均命中 ${data.avg_daily_hit}` },
    { v: `${data.total_hit}/${data.total_predicted}`, s: '命中/预测' },
  ];
  cards.forEach((card, i) => {
    if (vals[i]) {
      card.querySelector('.summary-value').textContent = vals[i].v;
      card.querySelector('.summary-sub').textContent = vals[i].s;
    }
  });

  // 每日命中率曲线
  const el = document.getElementById('predictor-bt-chart');
  if (typeof echarts === 'undefined') {
    el.innerHTML = '<div style="display:flex;align-items:center;justify-content:center;height:100%;color:var(--text2);font-size:13px;">图表库未加载（需访问 CDN）</div>';
    return;
  }
  if (!_btChart) _btChart = echarts.init(el);
  const btc = chartThemeColors();
  const daily = data.daily_results || [];
  const dates = daily.map(d => d.predict_date);
  const rates = daily.map(d => +(d.hit_rate * 100).toFixed(2));
  const hitLabels = daily.map(d => `${d.n_hit}/${d.n_predicted}`);

  _btChart.setOption({
    tooltip: {
      trigger: 'axis',
      formatter: params => {
        const idx = params[0].dataIndex;
        return `${dates[idx]}<br/>命中率: ${rates[idx]}%<br/>命中: ${hitLabels[idx]}`;
      },
    },
    grid: { left: 50, right: 20, top: 24, bottom: 46 },
    xAxis: { type: 'category', data: dates,
             name: '预测日 D', nameLocation: 'middle', nameGap: 30,
             nameTextStyle: { fontSize: 11, fontWeight: 'bold', color: btc.text3 },
             axisLabel: { fontSize: 11, color: btc.text },
             axisLine: { lineStyle: { color: btc.axisLine } },
             splitArea: weekSplitAreaOpts(dates) },
    yAxis: {
      type: 'value', name: '命中率%', min: 0, max: 100,
      axisLabel: { formatter: '{value}%', fontSize: 11, color: btc.text },
      splitLine: { lineStyle: { color: btc.split } },
    },
    series: [{
      name: '命中率',
      type: 'bar', data: rates,
      itemStyle: { color: params => rates[params.dataIndex] >= 20 ? '#16a34a' : btc.markLine },
    }],
  }, true);

  // 明细表
  const tbody = document.querySelector('#predictor-bt-detail-table tbody');
  tbody.innerHTML = daily.slice().reverse().map(d => {
    const hitDetails = (d.details || []).filter(x => x.hit).map(x =>
      `${x.symbol}(${x.name || ''},${pctStr(x.actual_pct)})`
    ).join('、');
    return `<tr>
      <td>${d.predict_date}</td>
      <td>${d.target_date}</td>
      <td class="num">${d.n_predicted}</td>
      <td class="num up">${d.n_hit}</td>
      <td class="num">${(d.hit_rate * 100).toFixed(2)}</td>
      <td style="font-size:11px;">${escapeHtml(hitDetails) || '<span style="color:var(--text2);">—</span>'}</td>
    </tr>`;
  }).join('');
}

// ─────────────────────────────────────────────
// 策略对比曲线
// ─────────────────────────────────────────────
async function loadCompare() {
  try {
    const data = await apiGet('/api/predict/limit_up/strategy_compare?limit=180');
    renderStrategyCompare(data);
  } catch (_) { /* 静默 */ }
}

// 主题切换后重绘两图，让图表配色跟随新主题
window.addEventListener('finacal:themechange', () => {
  if (_accuracyChart && _accuracyChart.getDom() && _accuracyChart.getDom().offsetParent !== null) loadStats();
  if (_compareChart && _compareChart.getDom() && _compareChart.getDom().offsetParent !== null) loadCompare();
});

function renderStrategyCompare(data) {
  const el = document.getElementById('predictor-compare-chart');
  if (!el) return;
  if (!data || !data.dates || !data.dates.length) {
    el.innerHTML = '<div style="display:flex;align-items:center;justify-content:center;height:100%;color:var(--text2);font-size:13px;">暂无对比数据，请先运行策略回测</div>';
    return;
  }
  if (typeof echarts === 'undefined') {
    el.innerHTML = '<div style="display:flex;align-items:center;justify-content:center;height:100%;color:var(--text2);font-size:13px;">图表库未加载（需访问 CDN）</div>';
    return;
  }
  if (!_compareChart) _compareChart = echarts.init(el);
  _compareDates = data.dates || [];
  _compareSeriesData = data.series || {};
  const nameMap = {};
  (_strategies || []).forEach(s => { nameMap[s.id] = s.name; });
  const palette = ['#ef4444', '#3b82f6', '#22c55e', '#f59e0b', '#a855f7'];
  const series = (data.strategies || []).map((sid, i) => ({
    name: nameMap[sid] || sid,
    type: 'line',
    smooth: true,
    symbol: 'circle',
    symbolSize: 4,
    connectNulls: false,
    lineStyle: { width: 2, color: palette[i % palette.length] },
    itemStyle: { color: palette[i % palette.length] },
    data: (data.series && data.series[sid]) || [],
  }));
  _compareChart.setOption({
    backgroundColor: 'transparent',
    tooltip: { trigger: 'axis', valueFormatter: v => (v == null ? '—' : (v * 100).toFixed(1) + '%') },
    legend: { top: 0, textStyle: { color: tc.text } },
    grid: { left: 50, right: 18, top: 36, bottom: 70 },
    xAxis: { type: 'category', data: data.dates, boundaryGap: false,
             name: '预测日 D', nameLocation: 'middle', nameGap: 44,
             nameTextStyle: { fontSize: 10, fontWeight: 'bold', color: tc.text3 },
             axisLabel: { color: tc.text3, fontSize: 10, rotate: 45 }, axisLine: { lineStyle: { color: tc.axisLine } },
             splitArea: weekSplitAreaOpts(data.dates) },
    yAxis: { type: 'value', min: 0, max: 1,
             axisLabel: { color: tc.text3, fontSize: 10, formatter: v => (v * 100).toFixed(0) + '%' },
             splitLine: { lineStyle: { color: tc.split } } },
    series,
  }, true);

  // 点击曲线 → 识别点击的是哪条策略曲线（按 y 距离最近），切到对应策略 + 对应日期
  _compareChart.getZr().off('click');
  _compareChart.getZr().on('click', e => {
    const point = [e.offsetX, e.offsetY];
    if (!_compareChart.containPixel('grid', point)) return;
    const xIdx = _compareChart.convertFromPixel({ seriesIndex: 0 }, point)[0];
    const idx = Math.max(0, Math.min(_compareDates.length - 1, Math.round(xIdx)));
    const date = _compareDates[idx];
    if (!date) return;
    // 在 idx 这一列上，找离点击 y 最近的非 null 策略曲线
    const sids = data.strategies || [];
    let bestSid = null, bestDist = Infinity;
    for (const sid of sids) {
      const v = (data.series && data.series[sid] || [])[idx];
      if (v == null) continue;
      // 把该策略该日的值转成像素 y 坐标
      const py = _compareChart.convertToPixel({ seriesIndex: 0 }, [idx, v])[1];
      const dist = Math.abs(py - point[1]);
      if (dist < bestDist) { bestDist = dist; bestSid = sid; }
    }
    if (bestSid) {
      // 切到对应策略（下拉与策略胶囊一起刷新），再加载该日详情
      const stratSel = document.getElementById('predictor-strategy');
      if (stratSel && stratSel.value !== bestSid) stratSel.value = bestSid;
      renderStrategyPills();
      renderStrategyLogic();
    }
    selectTrendDate(date, idx, 'compare');
  });
}

function switchPredictorChartTab(tab) {
  document.querySelectorAll('.predictor-chart-tab').forEach(b =>
    b.classList.toggle('active', b.dataset.chartTab === tab));
  const acc = document.getElementById('predictor-accuracy-chart');
  const cmp = document.getElementById('predictor-compare-chart');
  const statsPane = document.getElementById('predictor-stats-pane');
  const meta = document.getElementById('predictor-trend-meta');
  // 「历史统计」子页：说明徽标（横轴=结果日…）只对趋势图有意义，一并隐藏
  if (meta) meta.style.display = (tab === 'stats') ? 'none' : '';
  if (tab === 'accuracy') {
    acc.style.display = 'block';
    cmp.style.display = 'none';
    if (statsPane) statsPane.style.display = 'none';
    if (_accuracyChart) setTimeout(() => _accuracyChart.resize(), 0);
  } else if (tab === 'compare') {
    acc.style.display = 'none';
    cmp.style.display = 'block';
    if (statsPane) statsPane.style.display = 'none';
    if (_compareChart) setTimeout(() => _compareChart.resize(), 0);
  } else if (tab === 'stats') {
    acc.style.display = 'none';
    cmp.style.display = 'none';
    if (statsPane) {
      statsPane.style.display = 'block';
      // 每次切到该页都刷新，数据与刷新按钮一致
      loadHistory();
    }
  }
}

// ─────────────────────────────────────────────
// 一键运行全部策略
// ─────────────────────────────────────────────
async function runAllStrategies() {
  const btn = document.getElementById('predictor-run-all');
  if (!btn || btn.disabled) return;
  btn.disabled = true;
  const original = btn.textContent;
  const topk = 20;
  const ed = new Date().toISOString().slice(0, 10);
  const sd = new Date(Date.now() - 180 * 86400000).toISOString().slice(0, 10);
  try {
    const list = (_strategies && _strategies.length) ? _strategies : [{ id: _defaultStrategy, name: '策略1' }];
    for (const s of list) {
      btn.textContent = `运行中：${s.name}（生成）`;
      const g = await apiPost('/api/predict/limit_up/generate', { strategy: s.id, top_k: topk });
      if (g.code !== 0) throw new Error(g.msg || '生成失败');
      await pollJob(g.data.job_id, () => {});
      btn.textContent = `运行中：${s.name}（回测）`;
      const b = await apiPost('/api/predict/limit_up/backtest', { strategy: s.id, start_date: sd, end_date: ed, top_k: topk });
      if (b.code !== 0) throw new Error(b.msg || '回测失败');
      await pollJob(b.data.job_id, () => {});
    }
    showToast('全部策略已运行（生成+回测）');
    await Promise.all([loadToday(), loadHistory(), loadStats(), loadCompare()]);
    closePredictorConfig();
  } catch (e) {
    showToast('运行出错：' + (e && e.message || e), 'error');
  } finally {
    btn.disabled = false;
    setTimeout(() => { btn.textContent = original; }, 1500);
  }
}

// ─────────────────────────────────────────────
// 工具
// ─────────────────────────────────────────────
function escapeHtml(s) {
  if (s == null) return '';
  return String(s).replace(/[&<>"']/g, c => ({
    '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;',
  }[c]));
}

// ─────────────────────────────────────────────
// QMT 模拟实盘表现（账户资金 + 持仓 + 当日委托 + 预测下单日志）
// ─────────────────────────────────────────────
let _qmtPollTimer = null;

async function loadQmtPerformance() {
  const statusEl = document.getElementById('predictor-qmt-status');
  const updatedEl = document.getElementById('predictor-qmt-updated');
  // 1) 先查连接状态
  // 后端 /api/qmt/status 在网关未启动时返回 {gateway_started:false}，
  // 网关已启动时返回 {connected, account_id, ...}（无 gateway_started 字段）
  let connected = false;
  try {
    const st = await apiGet('/api/qmt/status') || {};
    connected = !!st.connected;
    if (statusEl) {
      if (st.gateway_started === false) {
        statusEl.textContent = '网关未启动';
        statusEl.style.color = 'var(--text2)';
      } else if (connected) {
        statusEl.textContent = '已连接' + (st.account_id ? ` ${st.account_id}` : '');
        statusEl.style.color = 'var(--up)';
      } else {
        statusEl.textContent = '未连接交易通道';
        statusEl.style.color = 'var(--text2)';
      }
    }
  } catch (e) {
    if (statusEl) { statusEl.textContent = '状态查询失败'; statusEl.style.color = 'var(--down)'; }
  }
  if (!connected) {
    // 清空数据为占位
    renderQmtAccount(null);
    renderQmtPositions(null);
    renderQmtOrders(null);
    renderQmtTradeLog(null);
    if (updatedEl) updatedEl.textContent = '—';
    return;
  }
  // 2) 并行拉账户/持仓/委托/日志
  try {
    const [acc, positions, orders, logs] = await Promise.all([
      apiGet('/api/qmt/account').catch(() => null),
      apiGet('/api/qmt/positions').catch(() => null),
      apiGet('/api/qmt/orders').catch(() => null),
      apiGet('/api/qmt/trade_log').catch(() => null),
    ]);
    renderQmtAccount(acc);
    renderQmtPositions(positions);
    renderQmtOrders(orders);
    // 日志只显示 [涨停预测] 标记的
    const predLogs = (Array.isArray(logs) ? logs : []).filter(l =>
      (l.message || '').indexOf('[涨停预测]') >= 0
    ).slice(0, 20);
    renderQmtTradeLog(predLogs, orders);
    if (updatedEl) updatedEl.textContent = '更新于 ' + new Date().toLocaleTimeString('zh-CN');
  } catch (e) {
    showToast('QMT 实盘表现加载失败: ' + e.message, 'error');
  }
}

function renderQmtAccount(acc) {
  const set = (id, v) => { const el = document.getElementById(id); if (el) el.textContent = v; };
  const setSub = (id, v) => { const el = document.getElementById(id); if (el) el.textContent = v; };
  if (!acc) {
    set('predictor-qmt-total', '—'); setSub('predictor-qmt-total-sub', '未连接');
    set('predictor-qmt-available', '—'); setSub('predictor-qmt-available-sub', '—');
    set('predictor-qmt-mv', '—'); setSub('predictor-qmt-mv-sub', '—');
    set('predictor-qmt-profit', '—'); setSub('predictor-qmt-profit-sub', '—');
    set('predictor-qmt-orders-count', '—'); setSub('predictor-qmt-orders-sub', '—');
    return;
  }
  const total = +acc.total_asset || 0;
  const avail = +acc.available || 0;
  const mv = +acc.market_value || 0;
  const profit = +acc.position_profit || 0;
  set('predictor-qmt-total', '¥' + fmt(total, 2));
  setSub('predictor-qmt-total-sub', `账号 ${acc.account_id || '—'}`);
  set('predictor-qmt-available', '¥' + fmt(avail, 2));
  setSub('predictor-qmt-available-sub', `冻结 ¥${fmt(+acc.frozen || 0, 2)}`);
  set('predictor-qmt-mv', '¥' + fmt(mv, 2));
  setSub('predictor-qmt-mv-sub', mv > 0 ? '实时持仓' : '空仓');
  const profitEl = document.getElementById('predictor-qmt-profit');
  if (profitEl) {
    profitEl.textContent = (profit >= 0 ? '+' : '') + '¥' + fmt(profit, 2);
    profitEl.style.color = profit >= 0 ? 'var(--up)' : 'var(--down)';
  }
  setSub('predictor-qmt-profit-sub', mv > 0 ? `收益率 ${pctStr(profit / (mv - profit) * 100)}` : '—');
}

function renderQmtPositions(positions) {
  const tbody = document.querySelector('#predictor-qmt-positions-table tbody');
  if (!tbody) return;
  if (!positions || !positions.length) {
    tbody.innerHTML = `<tr><td colspan="7" style="text-align:center;color:var(--text2);">空仓</td></tr>`;
    return;
  }
  tbody.innerHTML = positions.map(p => {
    const sym = (p.symbol || '').replace(/\.(SH|SZ|BJ)$/i, '');
    const profit = +p.profit || 0;
    const profitCls = profit >= 0 ? 'up' : 'down';
    const profitPct = (+p.profit_pct || 0);
    return `<tr>
      <td><a class="stock-link" data-symbol="${sym}" data-name="" title="点击查看 K 线行情">${sym}</a></td>
      <td class="num">${p.volume || 0}</td>
      <td class="num">${p.can_use_volume || 0}</td>
      <td class="num">${fmt(+p.avg_price || 0, 3)}</td>
      <td class="num">${fmt(+p.market_value || 0, 2)}</td>
      <td class="num ${profitCls}">${(profit >= 0 ? '+' : '') + fmt(profit, 2)}</td>
      <td class="num ${profitCls}">${pctStr(profitPct)}</td>
    </tr>`;
  }).join('');
  bindStockLinkJump();
}

function renderQmtOrders(orders) {
  const tbody = document.querySelector('#predictor-qmt-orders-table tbody');
  const countEl = document.getElementById('predictor-qmt-orders-count');
  const subEl = document.getElementById('predictor-qmt-orders-sub');
  if (!tbody) return;
  if (!orders || !orders.length) {
    tbody.innerHTML = `<tr><td colspan="7" style="text-align:center;color:var(--text2);">无委托</td></tr>`;
    if (countEl) countEl.textContent = '0';
    if (subEl) subEl.textContent = '今日无下单';
    return;
  }
  // 状态码映射（xttrader 常见）
  const statusText = (s) => {
    const m = { 48: '已成', 49: '部成', 50: '废单', 51: '未成', 52: '已撤', 53: '部撤' };
    return m[s] || (s != null ? String(s) : '—');
  };
  tbody.innerHTML = orders.map(o => {
    const sym = (o.symbol || '').replace(/\.(SH|SZ|BJ)$/i, '');
    const sideCls = o.side === 'buy' ? 'up' : 'down';
    const sideText = o.side === 'buy' ? '买' : '卖';
    return `<tr>
      <td>${o.order_id || '—'}</td>
      <td><a class="stock-link" data-symbol="${sym}" data-name="" title="点击查看 K 线行情">${sym}</a></td>
      <td class="${sideCls}">${sideText}</td>
      <td class="num">${fmt(+o.price || 0, 3)}</td>
      <td class="num">${o.quantity || 0}</td>
      <td class="num">${o.traded || 0}</td>
      <td>${statusText(o.status)}</td>
    </tr>`;
  }).join('');
  if (countEl) countEl.textContent = String(orders.length);
  const nBuy = orders.filter(o => o.side === 'buy').length;
  const nSell = orders.length - nBuy;
  if (subEl) subEl.textContent = `买 ${nBuy} · 卖 ${nSell}`;
  bindStockLinkJump();
}

function renderQmtTradeLog(logs, orders) {
  const tbody = document.querySelector('#predictor-qmt-log-table tbody');
  if (!tbody) return;
  if (!logs || !logs.length) {
    tbody.innerHTML = `<tr><td colspan="7" style="text-align:center;color:var(--text2);">无涨停预测下单记录</td></tr>`;
    return;
  }
  // 用 orders 的成交状态回填（如果传了的话）
  const orderMap = {};
  if (orders && Array.isArray(orders)) {
    orders.forEach(o => { if (o.order_id != null) orderMap[String(o.order_id)] = o; });
  }
  tbody.innerHTML = logs.map(l => {
    const sym = (l.symbol || '').replace(/\.(SH|SZ|BJ)$/i, '');
    const sideCls = l.side === 'buy' ? 'up' : 'down';
    const sideText = l.side === 'buy' ? '买' : '卖';
    const statusCls = l.status === 'submitted' ? 'up' : 'down';
    // 去掉 [涨停预测] 前缀
    const msg = (l.message || '').replace(/^\[涨停预测\]\s*/, '');
    const amount = (+l.price || 0) * (+l.quantity || 0);
    return `<tr>
      <td>${(l.created_at || '').replace('T', ' ').slice(0, 19)}</td>
      <td><a class="stock-link" data-symbol="${sym}" data-name="" title="点击查看 K 线行情">${sym}</a></td>
      <td class="${sideCls}">${sideText}</td>
      <td class="num">${l.quantity || 0}</td>
      <td class="num">${amount > 0 ? fmt(amount, 2) : '市价'}</td>
      <td class="${statusCls}">${l.status === 'submitted' ? '已提交' : '失败'}</td>
      <td style="font-size:11px;">${escapeHtml(msg)}</td>
    </tr>`;
  }).join('');
  bindStockLinkJump();
}

function toggleQmtAutoPoll(on) {
  if (_qmtPollTimer) { clearInterval(_qmtPollTimer); _qmtPollTimer = null; }
  if (on) {
    _qmtPollTimer = setInterval(() => {
      // 只在涨停预测视图可见时刷新，避免后台浪费
      const view = document.getElementById('view-predictor');
      if (view && view.style.display !== 'none') {
        loadQmtPerformance();
        loadQmtStrategyDetail();
      }
    }, 30000);
  }
}

// ─────────────────────────────────────────────
// QMT 策略自动买卖 + 收益曲线 + 结构化交易记录
// ─────────────────────────────────────────────
let _qmtStrategyList = [];
let _qmtCurrentStrategy = 's1';

async function loadQmtStrategies() {
  // 拉涨停预测策略列表（复用 /api/predict/limit_up/strategies）
  try {
    const r = await fetch('/api/predict/limit_up/strategies');
    const j = await r.json();
    _qmtStrategyList = (j.data || j || []).map(s => s.id || s.strategy_id).filter(Boolean);
    if (!_qmtStrategyList.length) _qmtStrategyList = ['s1','s2','s3','s4','s5'];
  } catch (e) {
    _qmtStrategyList = ['s1','s2','s3','s4','s5'];
  }
  renderQmtStrategyPicker();
}

function renderQmtStrategyPicker() {
  const el = document.getElementById('predictor-qmt-strategy-picker');
  if (!el) return;
  el.innerHTML = _qmtStrategyList.map(sid => `
    <button type="button" class="sim-strategy-btn ${sid === _qmtCurrentStrategy ? 'active' : ''}"
            data-sid="${sid}" style="padding:4px 12px;font-size:13px;cursor:pointer;border:1px solid var(--border);background:${sid === _qmtCurrentStrategy ? 'var(--accent)' : 'transparent'};color:${sid === _qmtCurrentStrategy ? '#fff' : 'var(--text2)'};border-radius:14px;">${sid}</button>
  `).join('');
  el.querySelectorAll('.sim-strategy-btn').forEach(btn => {
    btn.addEventListener('click', () => {
      _qmtCurrentStrategy = btn.dataset.sid;
      renderQmtStrategyPicker();
      loadQmtStrategyDetail();
    });
  });
}

async function loadQmtStrategyDetail() {
  if (!_qmtCurrentStrategy) return;
  try {
    const r = await fetch(`/api/qmt/strategy/${_qmtCurrentStrategy}/detail`);
    const j = await r.json();
    if (j.code !== 0) throw new Error(j.msg || '加载失败');
    renderQmtStrategyDetail(j.data);
  } catch (e) {
    console.error('loadQmtStrategyDetail:', e);
  }
}

function renderQmtStrategyDetail(d) {
  const a = d.account, s = d.stats;
  const summary = document.getElementById('predictor-qmt-strategy-summary');
  if (summary) summary.style.display = '';
  const set = (id, v) => { const el = document.getElementById(id); if (el) el.textContent = v; };
  const fmtN = (v, n=2) => Number(v || 0).toLocaleString('zh-CN', {minimumFractionDigits: n, maximumFractionDigits: n});
  const sign = (v) => (v > 0 ? '+' : '') + v;
  const cls = (v) => v > 0 ? 'up' : (v < 0 ? 'down' : '');

  set('qmt-strategy-total', '¥' + fmtN(a.total_value));
  set('qmt-strategy-total-sub', `初始 ¥${fmtN(a.init_cash, 0)}`);
  const retEl = document.getElementById('qmt-strategy-return');
  if (retEl) {
    retEl.textContent = sign(a.return_pct.toFixed(2)) + '%';
    retEl.style.color = a.return_pct >= 0 ? 'var(--up)' : 'var(--down)';
  }
  set('qmt-strategy-return-sub', `¥${sign(fmtN(a.total_value - a.init_cash))}`);
  set('qmt-strategy-mv', '¥' + fmtN(a.position_value));
  set('qmt-strategy-mv-sub', a.n_positions > 0 ? `${a.n_positions} 只` : '空仓');
  const winEl = document.getElementById('qmt-strategy-winrate');
  if (winEl) {
    winEl.textContent = s.closed > 0 ? (s.win_rate * 100).toFixed(1) + '%' : '—';
    winEl.style.color = s.win_rate >= 0.5 ? 'var(--up)' : 'var(--down)';
  }
  set('qmt-strategy-winrate-sub', s.closed > 0 ? `${s.wins}/${s.closed}` : '无平仓');
  set('qmt-strategy-trades', s.n_trades);
  set('qmt-strategy-trades-sub', `${s.n_buy}买 / ${s.n_sell}卖`);

  // 运行模式徽章 + 按模式切换按钮可用性
  renderQmtModeBadge(d.mode, d.settings);

  // 渲染待买入挂单（paper 模式：D 日挂出，D+1 开盘价成交）
  renderQmtPending(d.pending || []);

  // 渲染策略持仓表
  const posTbody = document.querySelector('#predictor-qmt-positions-table tbody');
  if (posTbody) {
    if (!d.positions.length) {
      posTbody.innerHTML = `<tr><td colspan="5" style="text-align:center;color:var(--text2);">空仓</td></tr>`;
    } else {
      posTbody.innerHTML = d.positions.map(p => `
        <tr>
          <td><a class="stock-link" data-symbol="${p.symbol}" data-name="${p.name||''}" title="点击查看 K 线行情">${p.symbol}</a></td>
          <td>${p.name || ''}</td>
          <td class="num">${p.qty}</td>
          <td class="num">${(+p.buy_price).toFixed(3)}</td>
          <td class="num">${p.buy_date || ''}</td>
        </tr>`).join('');
      bindStockLinkJump();
    }
  }

  // 渲染交易记录表
  const trTbody = document.querySelector('#predictor-qmt-strategy-trades-table tbody');
  if (trTbody) {
    if (!d.trades.length) {
      trTbody.innerHTML = `<tr><td colspan="10" style="text-align:center;color:var(--text2);">无交易记录</td></tr>`;
    } else {
      trTbody.innerHTML = d.trades.map(t => {
        const isSell = t.action !== 'BUY';
        const sideCls = isSell ? 'down' : 'up';
        const sideText = isSell ? '卖' : '买';
        const pnl = t.pnl != null ? +t.pnl : null;
        const pnlPct = t.pnl_pct != null ? +t.pnl_pct : null;
        const pnlStr = (pnl != null)
          ? `<td class="num ${cls(pnl)}">${pnl >= 0 ? '+' : ''}${pnl.toFixed(2)}</td>`
          : `<td class="num" style="color:var(--text3);">—</td>`;
        const pnlPctStr = (pnlPct != null)
          ? `<td class="num ${cls(pnlPct)}">${pnlPct >= 0 ? '+' : ''}${pnlPct.toFixed(2)}%</td>`
          : `<td class="num" style="color:var(--text3);">—</td>`;
        return `<tr>
          <td>${t.date}</td>
          <td class="${sideCls}">${sideText}</td>
          <td><a class="stock-link" data-symbol="${t.symbol}" data-name="${t.name||''}" title="点击查看 K 线行情">${t.symbol}</a></td>
          <td>${t.name || ''}</td>
          <td class="num">${(+t.price).toFixed(3)}</td>
          <td class="num">${t.qty}</td>
          <td class="num">${fmtN(+t.amount)}</td>
          ${pnlStr}
          ${pnlPctStr}
          <td style="font-size:11px;color:var(--text3);">${escapeHtml(t.note || '')}</td>
        </tr>`;
      }).join('');
      bindStockLinkJump();
    }
  }

  // 渲染收益曲线
  renderQmtEquityChart(d.equity, a.init_cash);
}

// 运行模式徽章：paper=本地纸面模拟，live=QMT 真实下单
function renderQmtModeBadge(mode, settings) {
  const el = document.getElementById('predictor-qmt-mode-badge');
  const isPaper = mode !== 'live';
  if (el) {
    el.textContent = isPaper
      ? `模式 本地模拟${settings && settings.position_pct ? ` · 单只 ${settings.position_pct}%` : ''}`
      : '模式 QMT 实盘';
    el.style.color = isPaper ? 'var(--accent)' : 'var(--up)';
  }
  // 实盘按钮只在 live 模式下可用（paper 模式下没有网关，点了必然报「QMT 未连接」）
  ['predictor-qmt-buy-btn', 'predictor-qmt-sell-btn'].forEach(id => {
    const b = document.getElementById(id);
    if (!b) return;
    b.disabled = isPaper;
    b.style.opacity = isPaper ? '.45' : '1';
    b.style.cursor = isPaper ? 'not-allowed' : 'pointer';
    b.title = isPaper
      ? '当前是本地模拟模式，真实下单不可用。切到 live 模式（POST /api/qmt/strategy/settings {"mode":"live"}）后再用。'
      : b.title;
  });
}

// 待买入挂单表（paper 模式核心：今天挂、明天开盘成交）
function renderQmtPending(list) {
  const block = document.getElementById('predictor-qmt-pending-block');
  const tbody = document.querySelector('#predictor-qmt-pending-table tbody');
  const hint = document.getElementById('predictor-qmt-pending-hint');
  if (!block || !tbody) return;
  if (!list.length) {
    block.style.display = 'none';
    return;
  }
  block.style.display = '';
  if (hint) {
    hint.textContent = `（${list.length} 笔 · 下一交易日开盘价成交，未成交前不占仓位）`;
  }
  tbody.innerHTML = list.map(p => `
    <tr>
      <td><a class="stock-link" data-symbol="${p.symbol}" data-name="${escapeHtml(p.name || '')}" title="点击查看 K 线行情">${p.symbol}</a></td>
      <td>${escapeHtml(p.name || '')}</td>
      <td class="num">${p.rank || '—'}</td>
      <td class="num">${p.qty || '—'}</td>
      <td>${p.created_date || ''}</td>
    </tr>`).join('');
  bindStockLinkJump();
}

function renderQmtEquityChart(eq, initCash) {
  const el = document.getElementById('predictor-qmt-equity-chart');
  if (!el) return;
  if (!eq || eq.length < 2) {
    el.innerHTML = '<div class="empty" style="text-align:center;color:var(--text2);line-height:184px;">数据不足，至少需要 2 天</div>';
    return;
  }
  const W = 600, H = 184, PAD = 8;
  // 真实日历 x 轴：x 按「距首日实际天数」定位，周末/停牌会在曲线上自然留白
  const ymdMs = (s) => { const p = String(s).split('-'); return Date.UTC(+p[0], +p[1]-1, +p[2]); };
  const msYmd = (t) => { const d = new Date(t); const z = (n)=>String(n).padStart(2,'0'); return d.getUTCFullYear()+'-'+z(d.getUTCMonth()+1)+'-'+z(d.getUTCDate()); };
  const baseMs = ymdMs(eq[0].date);
  const lastMs = ymdMs(eq[eq.length-1].date);
  const totalDays = Math.round((lastMs - baseMs)/86400000) + 1;
  // 按真实日历补全每一天：交易日用真实权益，非交易日（周末/停牌/未跑）沿用上一日值 → 阶梯线，保证每天都有点
  const byDate = new Map();
  eq.forEach(p => byDate.set(p.date, p));
  const series = [];
  let carry = null;
  for (let k = 0; k < totalDays; k++) {
    const ds = msYmd(baseMs + k*86400000);
    const rec = byDate.get(ds);
    if (rec) carry = rec;
    const val = carry ? +carry.total_value : +eq[0].total_value;
    series.push({ date: ds, value: val, real: !!rec });
  }
  const vals = series.map(s => s.value);
  const minV = Math.min(initCash, ...vals);
  const maxV = Math.max(initCash, ...vals);
  const range = maxV - minV || 1;
  const x = (i) => PAD + i * (W - 2*PAD) / (totalDays - 1);
  const y = (v) => H - PAD - (v - minV) / range * (H - 2*PAD);
  const path = series.map((s, i) => (i === 0 ? 'M' : 'L') + x(i).toFixed(1) + ',' + y(s.value).toFixed(1)).join(' ');
  const baseY = y(initCash).toFixed(1);
  const last = eq[eq.length - 1];
  const clr = last.return_pct > 0 ? 'var(--up)' : (last.return_pct < 0 ? 'var(--down)' : 'var(--text2)');
  // 日期刻度自适应密度：标签宽约 30px 时不重叠；范围小则每天都标，始终含首/尾
  const step = Math.max(1, Math.ceil(30 / (W / totalDays)));
  const tickIdx = new Set();
  for (let i = 0; i < totalDays; i += step) tickIdx.add(i);
  tickIdx.add(totalDays - 1);
  const ticks = [...tickIdx].sort((a,b)=>a-b).map((i, k, arr) => {
    const d = series[i].date;
    const align = i === 0 ? 'transform:translateX(0);' : (i === arr.length-1 ? 'transform:translateX(-100%);' : 'transform:translateX(-50%);');
    return `<span style="position:absolute;left:${(x(i)/W*100).toFixed(2)}%;${align}white-space:nowrap;">${d.slice(5)}</span>`;
  }).join('');
  // 悬停热区：每一天一个透明圆，title 显示 日期/总资产/累计收益（非交易日注明沿用前一日）
  const dots = series.map((s, i) => {
    const retPct = (s.value / initCash - 1) * 100;
    return `<circle cx="${x(i).toFixed(1)}" cy="${y(s.value).toFixed(1)}" r="${s.real ? 7 : 4}" fill="transparent">` +
      `<title>${s.date}${s.real ? '' : '（非交易日，沿用前一日）'}  总资产 ¥${s.value.toFixed(2)}  累计收益 ${retPct >= 0 ? '+' : ''}${retPct.toFixed(2)}%</title></circle>`;
  }).join('');
  el.innerHTML = `
    <svg viewBox="0 0 ${W} ${H}" preserveAspectRatio="none" style="width:100%;height:170px;">
      <line x1="${PAD}" y1="${baseY}" x2="${W-PAD}" y2="${baseY}" stroke="var(--border)" stroke-dasharray="3,3"/>
      <path d="${path}" fill="none" stroke="${clr}" stroke-width="1.5"/>
      ${dots}
    </svg>
    <div style="position:relative;height:14px;font-size:10px;color:var(--text3);margin-top:1px;overflow:hidden;">${ticks}</div>
    <div class="legend" style="display:flex;justify-content:space-between;font-size:11px;color:var(--text2);margin-top:2px;">
      <span>起 ${eq[0].date}</span><span>讫 ${last.date}</span>
      <span>${totalDays} 天 · ${eq.length} 个交易日</span>
    </div>
  `;
}

async function onQmtPaperRun() {
  if (!_qmtCurrentStrategy) return;
  if (!confirm(`对策略 ${_qmtCurrentStrategy} 立即跑一次本地模拟闭环？\n\n流程：成交昨日挂单（今日开盘价）→ 卖出持仓（今日收盘价，T+1）→ 按今日预测挂新单 → 刷新权益。\n\n当日已跑过会自动跳过，不会重复成交。`)) return;
  const btn = document.getElementById('predictor-qmt-paper-btn');
  if (btn) { btn.disabled = true; btn.textContent = '模拟中…'; }
  try {
    const r = await fetch(`/api/qmt/strategy/${_qmtCurrentStrategy}/run_paper`, {
      method: 'POST',
      headers: {'Content-Type': 'application/json'},
      body: JSON.stringify({}),
    });
    const j = await r.json();
    if (j.code !== 0) throw new Error(j.msg || '模拟失败');
    showToast('✅ ' + j.msg, 'success');
    setTimeout(() => loadQmtStrategyDetail(), 500);
  } catch (e) {
    showToast('模拟失败：' + e.message, 'error');
  } finally {
    if (btn) { btn.disabled = false; btn.textContent = '▶ 跑一次模拟'; }
  }
}

async function onQmtStrategyBuy() {
  if (!_qmtCurrentStrategy) return;
  if (!confirm(`确认对策略 ${_qmtCurrentStrategy} 的 Top-5 预测股下市价买单？\n每只 100 股，共 5 只。`)) return;
  try {
    const r = await fetch(`/api/qmt/strategy/${_qmtCurrentStrategy}/buy`, {
      method: 'POST',
      headers: {'Content-Type': 'application/json'},
      body: JSON.stringify({confirm: true, top_k: 5, quantity_per_stock: 100}),
    });
    const j = await r.json();
    if (j.code !== 0) throw new Error(j.msg || '下单失败');
    const d = j.data;
    const okCnt = d.n_ok || 0;
    const failCnt = d.n_fail || 0;
    showToast(`✅ ${j.msg}（成功 ${okCnt}/${okCnt+failCnt}）`, 'success');
    // 刷新详情
    setTimeout(() => loadQmtStrategyDetail(), 800);
  } catch (e) {
    showToast('自动买入失败：' + e.message, 'error');
  }
}

async function onQmtStrategySell() {
  if (!_qmtCurrentStrategy) return;
  if (!confirm(`确认卖出策略 ${_qmtCurrentStrategy} 的全部持仓？`)) return;
  try {
    const r = await fetch(`/api/qmt/strategy/${_qmtCurrentStrategy}/sell`, {
      method: 'POST',
      headers: {'Content-Type': 'application/json'},
      body: JSON.stringify({confirm: true, price_mode: 'market'}),
    });
    const j = await r.json();
    if (j.code !== 0) throw new Error(j.msg || '卖出失败');
    const d = j.data;
    showToast(`✅ ${j.msg}（成功 ${d.n_ok}/${d.n_ok+d.n_fail}）`, 'success');
    setTimeout(() => loadQmtStrategyDetail(), 800);
  } catch (e) {
    showToast('自动卖出失败：' + e.message, 'error');
  }
}

async function onQmtStrategyReset() {
  if (!_qmtCurrentStrategy) return;
  if (!confirm(`确认重置策略 ${_qmtCurrentStrategy}？\n所有持仓、交易记录、权益曲线将被清空。`)) return;
  try {
    const r = await fetch(`/api/qmt/strategy/${_qmtCurrentStrategy}/reset`, {
      method: 'POST',
    });
    const j = await r.json();
    if (j.code !== 0) throw new Error(j.msg || '重置失败');
    showToast('✅ 已重置', 'success');
    loadQmtStrategyDetail();
  } catch (e) {
    showToast('重置失败：' + e.message, 'error');
  }
}

// 初始化策略面板（在视图切换到涨停预测时调用）
function initQmtStrategyPanel() {
  loadQmtStrategies();
  // 绑定按钮
  const buyBtn = document.getElementById('predictor-qmt-buy-btn');
  const sellBtn = document.getElementById('predictor-qmt-sell-btn');
  const resetBtn = document.getElementById('predictor-qmt-reset-btn');
  const paperBtn = document.getElementById('predictor-qmt-paper-btn');
  if (buyBtn) buyBtn.addEventListener('click', onQmtStrategyBuy);
  if (sellBtn) sellBtn.addEventListener('click', onQmtStrategySell);
  if (resetBtn) resetBtn.addEventListener('click', onQmtStrategyReset);
  if (paperBtn) paperBtn.addEventListener('click', onQmtPaperRun);
}
