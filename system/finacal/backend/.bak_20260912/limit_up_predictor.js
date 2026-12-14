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
let _trendDates = [];          // 曲线横轴日期
let _trendRates = [];          // 曲线命中率（含 null）
let _btChart = null;
let _trendChart = null;
let _compareChart = null;
let _compareDates = [];        // 对比图横轴日期
let _compareSeriesData = {};   // 对比图各策略序列数据 { sid: [v,...] }
let _resizeBound = false;
let _todayData = null;       // 当前展示的预测数据
let _todayOverlapMap = {};   // 当日各 symbol 在多少套策略中出现 { symbol: count }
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
  // 恢复/初始化卡片胶囊选中态（模块级记忆，切走再切回不重置）
  switchPredictorCard(_predictorCard || 'gen');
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
    // 加载 QMT 模拟实盘表现（不阻塞主流程）
    loadQmtPerformance();
    // 初始化策略自动买卖面板
    initQmtStrategyPanel();
    loadQmtStrategyDetail();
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
  const runAllBtn = root.querySelector('#predictor-run-all');
  if (runAllBtn) runAllBtn.addEventListener('click', () => runAllStrategies());
  // 顶部「今日预测」按钮：直接加载并显示最新（今日）预测
  const todayBtn = root.querySelector('#predictor-today-btn');
  if (todayBtn) todayBtn.addEventListener('click', onShowTodayPrediction);
  // 一键下单到 QMT 模拟交易终端
  const qmtOrderBtn = root.querySelector('#predictor-qmt-order-btn');
  if (qmtOrderBtn) qmtOrderBtn.addEventListener('click', onQmtOrder);
  // QMT 实盘表现面板：刷新按钮 + 自动轮询开关
  const qmtRefreshBtn = root.querySelector('#predictor-qmt-refresh');
  if (qmtRefreshBtn) qmtRefreshBtn.addEventListener('click', () => loadQmtPerformance());
  const qmtAutoPoll = root.querySelector('#predictor-qmt-autopoll');
  if (qmtAutoPoll) qmtAutoPoll.addEventListener('change', e => toggleQmtAutoPoll(e.target.checked));
  // 顶部入口按钮：打开「预测配置详情」弹窗
  const cfgBtn = root.querySelector('#predictor-config-btn');
  if (cfgBtn) cfgBtn.addEventListener('click', openPredictorConfig);

  // 切换策略：更新说明并重载当前策略的数据
  // 两个下拉（弹窗内 predictor-strategy + 详情面板 predictor-strategy-quick）双向同步
  const stratSel = root.querySelector('#predictor-strategy');
  const quickSel = root.querySelector('#predictor-strategy-quick');
  const onStrategyChange = () => {
    renderStrategyLogic();
    Promise.all([loadToday(), loadHistory(), loadStats()]);
  };
  if (stratSel) {
    stratSel.addEventListener('change', () => {
      if (quickSel && quickSel.value !== stratSel.value) quickSel.value = stratSel.value;
      onStrategyChange();
    });
  }
  if (quickSel) {
    quickSel.addEventListener('change', () => {
      if (stratSel && stratSel.value !== quickSel.value) stratSel.value = quickSel.value;
      onStrategyChange();
    });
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

    // 填充策略下拉（预测 + 回测 + 详情面板快捷切换）
    const opts = _strategies.map(s => `<option value="${s.id}">${escapeHtml(s.name)}</option>`).join('');
    const sel = document.getElementById('predictor-strategy');
    const btSel = document.getElementById('predictor-bt-strategy');
    const quickSel = document.getElementById('predictor-strategy-quick');
    if (sel) { sel.innerHTML = opts; sel.value = _defaultStrategy; }
    if (btSel) { btSel.innerHTML = opts; btSel.value = _defaultStrategy; }
    if (quickSel) { quickSel.innerHTML = opts; quickSel.value = _defaultStrategy; }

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

// ── 顶部胶囊卡片切换：生成 / 今日预测 / 命中趋势 / 历史回测 / 历史统计 / QMT 实盘 ──
let _predictorCard = 'gen';
function switchPredictorCard(key) {
  const valid = ['gen', 'today', 'trend', 'backtest', 'stats', 'qmt'];
  if (!valid.includes(key)) return;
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
  });
}
window.switchPredictorCard = switchPredictorCard;

// ─────────────────────────────────────────────
// 今日预测
// ─────────────────────────────────────────────
async function loadToday() {
  try {
    const data = await apiGet(`/api/predict/limit_up/today?strategy=${currentStrategy()}`);
    _todayData = data;
    if (data && data.predict_date) {
      await loadOverlapMap(data.predict_date);
    }
    renderToday(data);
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

const TODAY_COLSPAN = 23;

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

function renderToday(data) {
  const metaEl = document.getElementById('predictor-today-meta');
  const titleEl = document.getElementById('predictor-today-title');
  const dateEl = document.getElementById('predictor-today-date');
  const tbody = document.querySelector('#predictor-today-table tbody');
  const stratLabel = strategyName(currentStrategy());
  if (!data || !data.predictions || data.predictions.length === 0) {
    titleEl.textContent = '预测详情';
    if (dateEl) dateEl.textContent = '预测时间：' + (data && data.predict_date ? data.predict_date : '—');
    metaEl.textContent = `${stratLabel} · 暂无预测记录`;
    tbody.innerHTML = `<tr><td colspan="${TODAY_COLSPAN}" style="text-align:center;color:var(--text2);">点击上方"生成预测"按钮</td></tr>`;
    return;
  }
  titleEl.textContent = '预测详情';
  if (dateEl) dateEl.textContent = '预测时间：' + (data.predict_date || '—');

  // 按实际涨幅(actual_pct)降序排序，未验证(null)排末尾
  const rows = [...data.predictions].sort((a, b) => {
    const av = (a.actual_pct == null) ? null : a.actual_pct;
    const bv = (b.actual_pct == null) ? null : b.actual_pct;
    if (av == null && bv == null) return 0;
    if (av == null) return 1;
    if (bv == null) return -1;
    return bv - av;
  });

  // 统计涨/跌/平/待验证
  let up = 0, down = 0, flat = 0, pending = 0, limitUp = 0;
  for (const p of rows) {
    if (p.actual_limit_up === 1) limitUp++;
    if (p.actual_pct == null) { pending++; continue; }
    if (p.actual_pct > 0) up++;
    else if (p.actual_pct < 0) down++;
    else flat++;
  }
  const isS5 = data.strategy === 's5';
  const isDual = rows.some(p => p.prediction_objective === 'dual_v2');
  const targetLabel = isDual
    ? `未来5日摸板`
    : (data.target_date || nextTradingDay(data.predict_date) || 'D+1');
  const hitLabel = isS5 ? '反弹达标' : (isDual ? '5日摸板命中' : '命中涨停');
  const nHc = data.n_high_confidence || rows.filter(p => p.high_confidence).length;
  let stat = `共 ${rows.length} 只`;
  stat += ` · ${hitLabel} ${limitUp}`;
  // 预测成功率 = 命中 / 已验证数（待验证不计入分母）
  const verified = rows.length - pending;
  if (verified > 0) {
    stat += ` · ${isS5 ? '反弹达标率' : '预测成功率'} ${(limitUp / verified * 100).toFixed(1)}%`;
  }
  if (nHc) stat += ` · 🌟高置信 ${nHc}`;
  stat += ` · 涨 ${up}`;
  stat += ` · 跌 ${down}`;
  if (flat) stat += ` · 平 ${flat}`;
  if (pending) stat += ` · 待验证 ${pending}`;
  // 基准日（D 日）全市场涨停数 —— 来自 features_json.market_limit_count
  const d0Cnt = (data.predictions[0] && data.predictions[0].market_limit_count) || 0;
  const d0Short = shortDate(data.predict_date);
  if (d0Cnt) stat += ` · ${d0Short}涨停 ${d0Cnt}`;
  // 目标日（D+1）全市场涨停数 —— 后端在目标日数据就绪时返回；未就绪提示待数据
  const d1Cnt = data.target_market_limit_count;
  const d1Short = shortDate(data.target_date);
  if (d1Cnt != null) {
    stat += ` · ${d1Short}涨停 ${d1Cnt}`;
  } else {
    stat += ` · ${d1Short || '目标日'}涨停 待数据`;
  }
  // 加粗显示，让关键统计信息更醒目
  metaEl.style.fontWeight = '700';
  metaEl.textContent = `${stratLabel} · ${isDual ? '主口径 未来5日摸板' : '目标日 ' + targetLabel} · ${stat}`;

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
    // 不同策略重合预测：排除当前策略自己，被 ≥2 套"其他"策略选中时按重合数分级着色
    // 重合越多背景越深越红，越少越浅越蓝
    const overlapCnt = _todayOverlapMap[p.symbol] || 0;
    const otherCnt = Math.max(0, overlapCnt - 1);  // 排除当前策略
    const overlapLvl = otherCnt >= 2 ? Math.min(otherCnt, 5) : 0;
    const overlapCls = overlapLvl ? ` predictor-overlap-row predictor-overlap-${overlapLvl}` : '';
    const overlapTitle = otherCnt >= 2 ? ` title="被 ${otherCnt} 套其他策略重合预测"` : '';
    // 展示序号：按当前排序（actual_pct 降序）重新编号，避免切换策略时后端 rank 看似乱序
    return `<tr class="${overlapCls.trim()}"${overlapTitle}>
      <td class="num">${idx + 1}</td>
      <td><a class="stock-link" data-symbol="${p.symbol}" data-name="${escapeHtml(p.name || '')}" title="点击查看 K 线行情">${p.symbol}</a></td>
      <td><a class="stock-link" data-symbol="${p.symbol}" data-name="${escapeHtml(p.name || '')}" title="点击查看 K 线行情">${escapeHtml(p.name || '')}</a></td>
      <td>${renderStockType(p)}</td>
      <td class="num"><b>${fmt(p.score, 4)}</b></td>
      <td class="num">${mlText}</td>
      <td class="num">${hcCell}</td>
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
  const metaEl = document.getElementById('predictor-today-meta');
  const titleEl = document.getElementById('predictor-today-title');
  const dateEl = document.getElementById('predictor-today-date');
  const tbody = document.querySelector('#predictor-today-table tbody');
  const idx = _compareDates ? _compareDates.indexOf(date) : -1;
  titleEl.textContent = '预测详情';
  if (dateEl) dateEl.textContent = '预测时间：' + (date || '—');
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
  metaEl.textContent = `${strategyName(strategy)} · 该日无预测明细`;
}

function renderConsecBoards(n) {
  if (!n || n <= 0) return '—';
  return `${n}连板`;
}

function renderVerifyCell(p) {
  // actual_limit_up: -1=未验证, 0=未命中, 1=命中
  if (p.actual_limit_up == null || p.actual_limit_up === -1) {
    return '<span style="color:var(--text2);">待验证</span>';
  }
  if (p.actual_limit_up === 1) {
    return `<span class="up">✓ 命中 ${pctStr(p.actual_pct)}</span>`;
  }
  return `<span class="down">✗ ${pctStr(p.actual_pct)}</span>`;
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
function renderActualPct(p) {
  const v = p.actual_pct;
  const txt = pctStr(v);
  if (v == null) return `<td class="num" style="color:var(--text2);">${txt}</td>`;
  if (p.actual_limit_up === 1) {
    return `<td class="num" style="color:#ef4444;font-weight:700;border:1.5px solid #ef4444;border-radius:4px;background:rgba(239,68,68,.08);">${txt}</td>`;
  }
  if (v > 0) return `<td class="num" style="color:#ef4444;">${txt}</td>`;
  if (v < 0) return `<td class="num" style="color:#10b981;">${txt}</td>`;
  return `<td class="num" style="color:var(--text2);">${txt}</td>`;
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
    renderHistory(data || []);
  } catch (e) {
    showToast('加载历史失败: ' + e.message, 'error');
  }
}

function renderHistory(rows) {
  const tbody = document.querySelector('#predictor-history-table tbody');
  if (!rows || rows.length === 0) {
    tbody.innerHTML = '<tr><td colspan="10" style="text-align:center;color:var(--text2);">暂无历史记录</td></tr>';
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
  };
}

async function loadStats() {
  try {
    const data = await apiGet(`/api/predict/limit_up/stats?strategy=${currentStrategy()}`);
    renderOverallStats(data && data.overall, data && data.hc_overall);
    renderAccuracyTrend(data && data.trend);
  } catch (e) {
    // 静默
  }
}

function renderOverallStats(o, hc) {
  const cards = document.querySelectorAll('#predictor-overall-stats .summary-card');
  if (!o) return;
  const vals = [
    { v: (o.overall_hit_rate * 100).toFixed(2) + '%', s: `${o.total_hit}/${o.total_predicted}` },
    hc
      ? { v: (hc.hc_hit_rate * 100).toFixed(1) + '%', s: `🌟 ${hc.total_hc_hit}/${hc.total_hc} 次日摸板` }
      : { v: '—', s: '暂无高置信数据' },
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
  const nPending = trend.filter(t => t.verified === 0).length;
  metaEl.textContent = `近 ${trend.length} 天 · 绿线=D+1次日摸板率(每日刷新) · 蓝线=5日窗口验证(滞后约5交易日)`
    + (nPending ? ` · ${nPending} 天5日窗口待验证` : '');
  if (!_accuracyChart) _accuracyChart = echarts.init(el);

  const dates = trend.map(t => t.date);
  // 主名单(5日)：5 交易日窗口验证（未验证置 null）
  const rates = trend.map(t => t.hit_rate != null ? +(t.hit_rate * 100).toFixed(2) : null);
  const hits = trend.map(t => t.hit_rate != null ? `${t.n_hit}/${t.n_pred}` : '未验证');
  // 主名单 D+1 摸板率：actual_d1_touch 就绪即刷新（不等 5 日窗口）
  const hasD1Series = trend.some(t => t.d1_hit_rate != null);
  const d1Rates = trend.map(t => t.d1_hit_rate != null ? +(t.d1_hit_rate * 100).toFixed(1) : null);
  const d1Hits = trend.map(t => t.d1_hit_rate != null ? `${t.d1_n_hit}/${t.d1_n_eval}` : '待次日收盘');
  // 高置信子集曲线（双层口径，hc_verified 后才有值）
  const hasHcSeries = trend.some(t => t.hc_hit_rate != null);
  const hcRates = trend.map(t => t.hc_hit_rate != null ? +(t.hc_hit_rate * 100).toFixed(1) : null);
  const hcHits = trend.map(t => t.hc_hit_rate != null
    ? `${t.n_hc_hit}/${t.n_hc}` : ((t.n_hc || 0) > 0 ? '待验证' : '—'));
  _trendDates = dates;
  _trendRates = rates;

  // 选中点的高亮标记（重绘时保持，挂在 D+1 主曲线上）
  const markPoint = _selectedTrendIdx != null && dates[_selectedTrendIdx] != null ? {
    symbol: 'pin', symbolSize: 14, itemStyle: { color: '#16a34a' }, label: { show: false },
    data: [{ coord: [dates[_selectedTrendIdx], d1Rates[_selectedTrendIdx] != null ? d1Rates[_selectedTrendIdx] : 0] }],
  } : undefined;

  const series = [{
    name: '主名单 D+1 摸板率',
    type: 'line', smooth: true, data: d1Rates,
    itemStyle: { color: '#16a34a' },
    lineStyle: { width: 2.5 },
    areaStyle: { color: 'rgba(22,163,74,0.12)' },
    markPoint,
    markLine: {
      symbol: 'none', silent: true,
      data: [{ yAxis: 20, lineStyle: { color: tc.markLine, type: 'dashed', width: 1 } }],
    },
  }, {
    name: '主名单(5日)',
    type: 'line', smooth: true, data: rates,
    itemStyle: { color: '#2563eb' },
    lineStyle: { width: 1.5, type: 'dashed' },
    symbolSize: 4,
  }];
  if (hasHcSeries) {
    series.push({
      name: '🌟高置信(次日)',
      type: 'line', smooth: true, data: hcRates,
      itemStyle: { color: '#f59e0b' },
      lineStyle: { width: 1.5, type: 'dotted' },
      symbolSize: 5,
    });
  }

  const legendShow = hasD1Series || hasHcSeries;
  _accuracyChart.setOption({
    tooltip: {
      trigger: 'axis',
      formatter: params => {
        const idx = params[0].dataIndex;
        let s = `${dates[idx]}`;
        s += `<br/>主名单 D+1 摸板率: ${d1Rates[idx] != null ? d1Rates[idx] + '%' : (hasD1Series ? '待次日收盘' : '—')}`;
        if (d1Rates[idx] != null) s += ` (${d1Hits[idx]})`;
        s += `<br/>主名单(5日): ${rates[idx] != null ? rates[idx] + '%' : '未验证'}`;
        if (rates[idx] != null) s += ` (${hits[idx]})`;
        if (hasHcSeries) {
          s += `<br/>🌟高置信(次日): ${hcRates[idx] != null ? hcRates[idx] + '%' : hcHits[idx]}`;
        }
        return s;
      },
    },
    legend: legendShow ? { top: 0, right: 10, textStyle: { fontSize: 11, color: tc.text } } : undefined,
    grid: { left: 50, right: 20, top: legendShow ? 34 : 24, bottom: 28 },
    xAxis: { type: 'category', data: dates, axisLabel: { fontSize: 11, color: tc.text },
             axisLine: { lineStyle: { color: tc.axisLine } },
             splitArea: weekSplitAreaOpts(dates) },
    yAxis: {
      type: 'value', name: '命中率%', min: 0, max: 100,
      axisLabel: { formatter: '{value}%', fontSize: 11, color: tc.text },
      splitLine: { lineStyle: { color: tc.split } },
    },
    series,
  }, true);

  // 点击曲线任意位置 → 按 x 坐标定位最近日期，同步显示该日预测明细
  _accuracyChart.getZr().off('click');
  _accuracyChart.getZr().on('click', e => {
    const point = [e.offsetX, e.offsetY];
    if (!_accuracyChart.containPixel('grid', point)) return;
    const xIdx = _accuracyChart.convertFromPixel({ seriesIndex: 0 }, point)[0];
    const idx = Math.max(0, Math.min(dates.length - 1, Math.round(xIdx)));
    const date = dates[idx];
    if (date) selectTrendDate(date, idx, 'accuracy');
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
    grid: { left: 50, right: 20, top: 24, bottom: 28 },
    xAxis: { type: 'category', data: dates, axisLabel: { fontSize: 11, color: btc.text },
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
    grid: { left: 50, right: 18, top: 36, bottom: 56 },
    xAxis: { type: 'category', data: data.dates, boundaryGap: false,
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
      // 切到对应策略（同步两个下拉），再加载该日详情
      const stratSel = document.getElementById('predictor-strategy');
      const quickSel = document.getElementById('predictor-strategy-quick');
      if (stratSel && stratSel.value !== bestSid) stratSel.value = bestSid;
      if (quickSel && quickSel.value !== bestSid) quickSel.value = bestSid;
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
  if (tab === 'accuracy') {
    acc.style.display = 'block';
    cmp.style.display = 'none';
    if (_accuracyChart) setTimeout(() => _accuracyChart.resize(), 0);
  } else {
    acc.style.display = 'none';
    cmp.style.display = 'block';
    if (_compareChart) setTimeout(() => _compareChart.resize(), 0);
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

function renderQmtEquityChart(eq, initCash) {
  const el = document.getElementById('predictor-qmt-equity-chart');
  if (!el) return;
  if (!eq || eq.length < 2) {
    el.innerHTML = '<div class="empty" style="text-align:center;color:var(--text2);line-height:184px;">数据不足，至少需要 2 天</div>';
    return;
  }
  const W = 600, H = 184, PAD = 8;
  const vals = eq.map(p => p.total_value);
  const minV = Math.min(initCash, ...vals);
  const maxV = Math.max(initCash, ...vals);
  const range = maxV - minV || 1;
  const x = (i) => PAD + i * (W - 2*PAD) / (eq.length - 1);
  const y = (v) => H - PAD - (v - minV) / range * (H - 2*PAD);
  const path = eq.map((p, i) => (i === 0 ? 'M' : 'L') + x(i).toFixed(1) + ',' + y(p.total_value).toFixed(1)).join(' ');
  const baseY = y(initCash).toFixed(1);
  const last = eq[eq.length - 1];
  const clr = last.return_pct > 0 ? 'var(--up)' : (last.return_pct < 0 ? 'var(--down)' : 'var(--text2)');
  el.innerHTML = `
    <svg viewBox="0 0 ${W} ${H}" preserveAspectRatio="none" style="width:100%;height:170px;">
      <line x1="${PAD}" y1="${baseY}" x2="${W-PAD}" y2="${baseY}" stroke="var(--border)" stroke-dasharray="3,3"/>
      <path d="${path}" fill="none" stroke="${clr}" stroke-width="1.5"/>
    </svg>
    <div class="legend" style="display:flex;justify-content:space-between;font-size:11px;color:var(--text2);margin-top:2px;">
      <span>起 ${eq[0].date}</span><span>讫 ${last.date}</span>
      <span>${eq.length} 个数据点</span>
    </div>
  `;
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
  if (buyBtn) buyBtn.addEventListener('click', onQmtStrategyBuy);
  if (sellBtn) sellBtn.addEventListener('click', onQmtStrategySell);
  if (resetBtn) resetBtn.addEventListener('click', onQmtStrategyReset);
}
