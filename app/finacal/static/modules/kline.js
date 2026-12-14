'use strict';
import { State } from './state.js';
import { fmt, fmtVol, showToast } from './utils.js';
import { loadKline } from './data.js';

// 信号卡默认收起（挡住左下角图表），点标题条展开/收起
let _signalCollapsed = true;
function _bindSignalToggle(panel) {
  const head = panel.querySelector('.sp-head');
  if (!head) return;
  panel.classList.toggle('collapsed', _signalCollapsed);
  head.onclick = () => {
    _signalCollapsed = !_signalCollapsed;
    panel.classList.toggle('collapsed', _signalCollapsed);
  };
}

export async function loadAndShowSignal(symbol) {
  const panel = document.getElementById('signal-panel');
  if (!panel) return;
  const market = State.currentMarket || 'A股';
  panel.style.display = 'block';
  panel.innerHTML = '<div class="sp-row"><span class="sp-label">综合信号</span><span class="sp-val" data-loading-text>加载中…</span></div>';
  _bindSignalToggle(panel);
  try {
    const r = await fetch(`/api/signal?symbol=${encodeURIComponent(symbol)}&market=${encodeURIComponent(market)}`);
    const j = await r.json();
    if (j.code !== 0 || !j.data) {
      panel.innerHTML = '<div class="sp-row"><span class="sp-label">综合信号</span><span class="sp-flat">数据不足</span></div>';
      _bindSignalToggle(panel);
      return;
    }
    const d = j.data;
    const b = d.breakdown;
    const sigText = {
      strong_buy:  '<span class="sp-up">▲▲ 强买</span>',
      buy:         '<span class="sp-up">▲ 买入</span>',
      hold:        '<span class="sp-flat">— 观望</span>',
      sell:        '<span class="sp-dn">▼ 卖出</span>',
      strong_sell: '<span class="sp-dn">▼▼ 强卖</span>',
    }[d.signal] || d.signal;
    const subSig = (s) => s > 0 ? '<span class="sp-up">+1</span>'
                       : s < 0 ? '<span class="sp-dn">-1</span>'
                       : '<span class="sp-flat">0</span>';
    const mfRaw = d.moneyflow_raw;
    const mfStr = mfRaw
      ? `${(mfRaw.netamount/1e8).toFixed(2)} 亿（占比 ${b.moneyflow.r0x_ratio}%）`
      : '<span class="sp-flat">无数据</span>';
    panel.innerHTML = `
      <div class="sp-head" title="点击展开/收起">
        <span class="sp-caret">▾</span>
        <span>综合信号</span>
        <span class="sp-score">${sigText}</span>
        <span class="sp-flat sp-score-sub">score=${d.score}</span>
      </div>
      <div class="sp-row"><span class="sp-label">RSI(14)</span><span class="sp-val">${b.rsi.value}</span>${subSig(b.rsi.signal)}</div>
      <div class="sp-row"><span class="sp-label">MACD</span><span class="sp-val">DIF=${b.macd.dif} DEA=${b.macd.dea} HIST=${b.macd.hist}</span>${subSig(b.macd.signal)}</div>
      <div class="sp-row"><span class="sp-label">MA5/20</span><span class="sp-val">${b.ma.signal>0?'多头排列':b.ma.signal<0?'空头排列':'无明显趋势'}</span>${subSig(b.ma.signal)}</div>
      <div class="sp-row"><span class="sp-label">主力资金</span><span class="sp-val">${mfStr}</span>${subSig(b.moneyflow.signal)}</div>
    `;
    _bindSignalToggle(panel);
  } catch (e) {
    panel.innerHTML = '<div class="sp-row"><span class="sp-flat">信号加载失败</span></div>';
  }
}

/* 持仓成本查表：详情页可能在用户没进过「持仓」页时打开，State.positions 还是空的，
   所以自己拉一次 /api/holdings，模块级缓存 60s（成本价不会秒变）。 */
let _posCostMap = null;
let _posCostAt = 0;
async function _loadPosCosts() {
  if (_posCostMap && Date.now() - _posCostAt < 60000) return _posCostMap;
  try {
    const r = await fetch('/api/holdings');
    const j = await r.json();
    const d = (j && j.data) || {};
    const list = Array.isArray(d) ? d : (d.holdings || []);
    const map = {};
    for (const p of list) {
      const c = Number(p && p.avg_cost);
      if (p && p.symbol && Number.isFinite(c) && c > 0) map[String(p.symbol)] = c;
    }
    _posCostMap = map;
    _posCostAt = Date.now();
    return map;
  } catch (_) {
    return _posCostMap || {};
  }
}

export async function loadAndShowKline(symbol, name, days, mode) {
  State.selectedSymbol = symbol;
  State.selectedName = name;
  /* 贵金属（hf_ 国际盘 / nf_ 国内连续 / RATIO 金银比）：只有日K（新浪期货），没有分钟线，
     也不该套 A股 那套「综合信号 / 主力资金」——面板直接藏掉，别显示「数据不足」误导。 */
  const isRatio = String(symbol || '') === 'RATIO';
  const isMetal = /^(hf_|nf_)/.test(String(symbol || '')) || isRatio;
  /* 京东积存金（Au9999）：2 日分时来自京东 quotegate，日K 从 2026-11-21 起改走
     上金所官网 Au99.99（民生 / 招行 / 工行的积存金都是拿它当基准），所以默认进日K，
     分时按钮仍然可用（只有一份 2 日序列，5 日分时没有）。 */
  const isJd = String(symbol || '') === 'Au9999' || String(symbol || '') === 'jd';
  const isSge = isJd || /^(Au99\.|Au100g|AUTD)/.test(String(symbol || ''));
  /* 银行积存金（icbc-jcj / cmbc-jcj / czb-jcj …）：只有日K（日金价聚合，历史上限约 10 个交易日），
     没有分时、没有成交量、没有流通股本 → 不套 A股 那套信号/筹码面板。 */
  const isBank = /-jcj$/.test(String(symbol || ''));
  if (isMetal || isBank) mode = 'daily';
  if (isJd && mode === 'intraday') days = 2;
  if (mode !== 'intraday') mode = 'daily';
  State.klineMode = mode;
  if (typeof days !== 'number') days = State.klineDays || 90;
  State.klineDays = days;

  const chartEl = document.getElementById('kline-chart');
  const rangeEl = document.getElementById('kline-range');
  chartEl.style.display = 'block';
  if (rangeEl) {
    // 银行积存金的数据源只保留约 10 个交易日，30日/90日/1年这些按钮点下去结果完全一样，
    // 留着就是谎报周期 -> 整条区间栏收掉，标题里已经写了「近 N 日」
    rangeEl.style.display = isBank ? 'none' : 'flex';
    rangeEl.querySelectorAll('[data-mode="intraday"]').forEach(btn => {
      btn.style.display = (isMetal || isBank) ? 'none' : '';
      // 京东只有一份 2 日分时，没有「5 日」那个口径，别让按钮谎报周期
      if (isJd && Number(btn.dataset.days) !== 1) btn.style.display = 'none';
    });
    // 积存金接上上金所日K 之后，日线按钮全部恢复（不再整体藏掉）
    rangeEl.querySelectorAll('.kline-range-btn').forEach(btn => {
      if ((btn.dataset.mode || 'daily') === 'daily') btn.style.display = '';
    });
    // 京东内部按 days=2 排版，但高亮的是「分时」那颗
    const activeDays = (isJd && mode === 'intraday') ? 1 : days;
    rangeEl.querySelectorAll('.kline-range-btn').forEach(btn => {
      // 日线按钮没有 data-mode（undefined→'daily'），分时按钮 data-mode="intraday"，
      // 两边靠 mode+days 双重匹配，避免 days=1 的分时误点亮别的按钮
      btn.classList.toggle('active',
        (btn.dataset.mode || 'daily') === mode && Number(btn.dataset.days) === activeDays);
    });
  }

  if (isMetal || isJd || isBank) {
    const sp = document.getElementById('signal-panel');
    if (sp) { sp.style.display = 'none'; sp.innerHTML = ''; }
  } else {
    loadAndShowSignal(symbol);
  }

  if (State.klineChart) State.klineChart.dispose();
  const pal = klinePal();
  State.klineChart = echarts.init(chartEl, pal.light ? null : 'dark');
  State.klineChart.showLoading({
    text: '加载K线中...', color: pal.price,
    textColor: pal.text, maskColor: pal.mask,
  });

  if (mode === 'intraday') {
    await renderIntradayKline(symbol, name, days);
    return;
  }

  const data = await loadKline(symbol, days);
  State.klineChart.hideLoading();

  // 数据源 badge
  const srcBadge = document.getElementById('kline-source');
  const srcLabel = isRatio ? '来源：伦敦金 ÷ 伦敦银 日收盘（新浪期货日K）'
    : isMetal ? '来源：新浪期货（日K）'
    : isBank ? '来源：日金价聚合 · 各家积存金自有报价日K'
    : isSge ? '来源：上金所 Au99.99 日K（银行积存金的定价基准）'
    : '来源：Sina hq.sinajs.cn';
  if (srcBadge) srcBadge.textContent = srcLabel;

  if (!data || data.length === 0) {
    if (srcBadge) srcBadge.textContent = srcLabel + '（数据源不可用）';
    State.klineChart.setOption({
      title: { text: `${name}（${symbol}）暂无K线数据`, textStyle: { color: klinePal().text, fontSize: 13 }, left: 12, top: 8 },
    });
    return;
  }

  const dates  = data.map(d => d.date);
  const ohlc   = data.map(d => [d.open, d.close, d.low, d.high]);
  const vols   = data.map(d => d.volume);
  const closes = data.map(d => d.close);
  const ma5    = calcMA(closes, 5);
  const ma10   = calcMA(closes, 10);
  const ma20   = calcMA(closes, 20);
  const ma30   = calcMA(closes, 30);
  const vma5   = calcMA(vols, 5);      // 量 MA1
  const vma10  = calcMA(vols, 10);     // 量 MA2

  /* 筹码分布（仿东财右侧红绿横柱 + 右下统计卡）。和日K 并行取，失败就当没有，
     不能让筹码接口拖垮主图。贵金属/美股/京东没有流通股本，跳过。 */
  let chip = null;
  if (!isMetal && !isJd && !isBank) {
    try {
      const r = await fetch(`/api/kline/chips?symbol=${encodeURIComponent(symbol)}`
        + `&days=${Math.max(250, data.length)}`);
      const j = await r.json();
      chip = (j && j.code === 0 && j.data && j.data.ok) ? j.data : null;
    } catch (_) { chip = null; }
  }
  const chipOk = !!(chip && chip.buckets && chip.buckets.length && chip.stats);
  const CHIP_PROFIT = pal.light ? 'rgba(229,72,77,.55)' : 'rgba(248,81,73,.55)';   // 获利：现价下方
  const CHIP_LOCKED = pal.light ? 'rgba(48,164,108,.55)' : 'rgba(63,185,80,.55)';  // 套牢：现价上方

  /* 仿东财：日K 默认画蜡烛（「收盘价」保留在图例里可以手动点开）。
     金银比是例外：比值只有「日收盘」这一个可靠口径，OHLC 里的开/高/低是按前收推出来的，
     画成蜡烛会让人以为是真成交价 —— 默认改画收盘折线。 */
  _dailyCandle = !isRatio;
  const totalBars = dates.length;
  // 顶部工具带：标题 + 图例 + 周期按钮三者互不叠（窄窗口图例自动退第二行）
  // 默认只看后段：214 根全塞进 900px 蜡烛只有 4px 宽，东财默认几十~一百多根
  const zoom0 = totalBars > 130 ? Math.round((1 - 130 / totalBars) * 100) : 0;
  /* Y 轴范围自己算，别交给 ECharts 自动：
     筹码柱/成本线用的是**全量 250 根**的价格区间（ETF 159937 一年里从 7.17 到 11.97），
     它们挂在主图 y 轴上就参与自动范围计算，而默认可见只有后 130 根（7.1~9.6），
     结果整张图被压成下半截、右侧筹码柱拉出一根到 12 的长条（2026-11-21 实测）。
     所以只按「可见那几根 K 线」的 low/high 定轴，超界的筹码/成本线交给 grid 裁剪。 */
  const yRangeOf = (s, e) => {
    const n = data.length;
    let i0 = Math.floor(n * s / 100);
    let i1 = Math.ceil(n * e / 100) - 1;
    i0 = Math.max(0, Math.min(n - 1, i0));
    i1 = Math.max(i0, Math.min(n - 1, i1));
    let lo = Infinity, hi = -Infinity;
    for (let i = i0; i <= i1; i++) {
      const l = Number(data[i].low), h = Number(data[i].high);
      if (Number.isFinite(l) && l > 0) lo = Math.min(lo, l);
      if (Number.isFinite(h) && h > 0) hi = Math.max(hi, h);
    }
    if (!Number.isFinite(lo) || !Number.isFinite(hi) || hi <= lo) return null;
    const pad = Math.max((hi - lo) * 0.08, hi * 0.003);
    /* 收成 2 位小数：原始浮点（1380.0315999999998）会让刻度标签长到超出刻度区，
       被 canvas 裁成「9999999998」这种鬼东西（2026-11-21 实测）。 */
    const r2 = v => Math.round(v * 100) / 100;
    return [r2(lo - pad), r2(hi + pad)];
  };
  const yr0 = yRangeOf(zoom0, 100);

  const DAILY_LEGEND = ['K线', '收盘价', 'MA5', 'MA10', 'MA20', 'MA30'];
  _klineTitle = `${name}（${symbol}） 日线K线 近${data.length}日`;
  const band = klineLegendBand(DAILY_LEGEND);
  const gridTop = gridTopFor(band);
  // 副图布局按实际高度算（容器 height:100%，高度随窗口浮动，写死会重叠）
  // gap 32：主图底部还要留给 x 轴时间标签 + 量轴 name，太小会和成交量轴刻度叠字
  const H = State.klineChart.getHeight() || 520;
  /* 贵金属国际盘（hf_）新浪不给成交量，全 0；照原样画出来就是一条空副图 + 一根空轴名，
     看着像坏了。没有量就只留主图，grid 直接撑到底。 */
  const hasVol = vols.some(v => Number(v) > 0);
  /* 右侧留白：有筹码柱时让出 104px 给横柱，没有就按原来的 20px */
  const R = chipOk ? 104 : 20;
  const dVolH = Math.max(60, Math.round(H * 0.18));
  const dVolTop = H - 34 - dVolH;
  const mainH = hasVol ? Math.max(120, dVolTop - 32 - gridTop)
                       : Math.max(160, H - 34 - 40 - gridTop);
  const gridsDyn = hasVol
    ? [
        { left: 60, right: R, top: gridTop, height: mainH },
        { left: 60, right: R, top: dVolTop, height: dVolH },
      ]
    : [
        { left: 60, right: R, top: gridTop, height: mainH },
      ];

  /* 均线参数行（DOM，压在 canvas 左上）：值 + 与上一根的升降箭头，颜色跟线一致 */
  const maRowEl = document.getElementById('kline-ma-row');
  if (maRowEl) maRowEl.style.top = `${gridTop + 2}px`;   // 图例折行时跟着下移，别压字
  _renderMaRow([
    { name: 'MA5', v: ma5[totalBars - 1], prev: ma5[totalBars - 2], color: pal.ma5 },
    { name: 'MA10', v: ma10[totalBars - 1], prev: ma10[totalBars - 2], color: pal.ma10 },
    { name: 'MA20', v: ma20[totalBars - 1], prev: ma20[totalBars - 2], color: pal.ma20 },
    { name: 'MA30', v: ma30[totalBars - 1], prev: ma30[totalBars - 2], color: pal.ma30 },
  ]);
  _renderChipPanel(chipOk ? chip : null);
  const cpEl = document.getElementById('chip-panel');
  if (cpEl && chipOk) cpEl.style.bottom = `${H - (gridTop + mainH) + 10}px`;

  /* 筹码横柱：用 custom series 按**像素**画（不用 bar + 反向数值轴）。
     原因：反向轴的取值域永远是整个 grid 宽，最长那根柱会从 grid 右边界一路压到
     K 线区上；而 grid.right 留给筹码的那 104px 在坐标系里压根不是「可用区域」。
     改成 renderItem 里拿 api.coord 换 y 像素、x 直接用容器宽算，柱子就老实待在
     右侧留白里，顺便能把超出当前 y 轴范围的桶丢掉（不然会画到成交量副图上）。 */
  const maxChipW = chipOk ? Math.max(...chip.buckets.map(b => b.w)) : 1;
  const chipBins = chipOk ? chip.buckets.length : 60;
  const chipBarW = Math.max(2, Math.round(mainH / chipBins * 0.66));
  const CHIP_PX = Math.max(40, R - 8);   // 最长一根柱的像素长（吃满右侧留白）
  const chipData = chipOk
    ? chip.buckets.map(b => [b.p, b.w, b.profit ? 1 : 0])
    : [];

  /* 成本参考线：
     - 筹码平均成本（灰虚线，恒定口径，没有持仓也画）；
     - 持仓成本（有录入持仓时才有；东财图里那两条「提赚价/提亏价」是它自家网格
       条件单的价位，我们没有这个概念，对应的诚实物就是「我的持仓成本」）。 */
  const posMap = await _loadPosCosts();
  const posCost = Number(posMap[String(symbol)]);
  /* 成本线只在「看得见」时画：轴现在是按可见 K 线定的，超界的线画不出来还留着 label
     （持仓成本 11.17 对现价 7.26 这种深度套牢就是典型），干脆跳过。 */
  const pLo = yr0 ? yr0[0] : Math.min(...data.map(d => Number(d.low) || Number(d.close)));
  const pHi = yr0 ? yr0[1] : Math.max(...data.map(d => Number(d.high) || Number(d.close)));
  const costMarks = [];
  const avgCost = chipOk ? Number(chip.stats.avg_cost) : NaN;
  if (Number.isFinite(avgCost) && avgCost > 0 && avgCost >= pLo && avgCost <= pHi) {
    costMarks.push({
      yAxis: avgCost,
      lineStyle: { color: pal.text, type: 'dashed', width: 1, opacity: 0.75 },
      label: {
        show: true, position: 'insideStartTop', color: pal.text, fontSize: 10,
        formatter: `平均成本 ${avgCost.toFixed(2)}`,
      },
    });
  }
  if (Number.isFinite(posCost) && posCost > 0 && posCost >= pLo && posCost <= pHi) {
    costMarks.push({
      yAxis: posCost,
      lineStyle: { color: pal.avg, type: 'dashed', width: 1, opacity: 0.9 },
      label: {
        show: true, position: 'insideStartBottom', color: pal.avg, fontSize: 10,
        formatter: `持仓成本 ${posCost.toFixed(2)}`,
      },
    });
  }

  /* 现价胶囊（仿东财右边缘那个红/绿价格标签）用 DOM 浮层画，不用 markLine：
     markLine 的 label 被 grid 裁剪到画布内（实测 distance 推到最右就直接不见了）。
     lastClose / lastBar 在这里先算好，位置在 drawLastPrice 里按像素算。 */
  const lastBar = data[data.length - 1] || {};
  const lastClose = Number(lastBar.close);

  /* x 轴三条恒定占位：0=主图、1=量（无量时也留个空位，保证索引稳定）、
     2=筹码用的假数值轴（只借 api.coord 换算价格 → y 像素，值域是假的，不显示） */
  const xAxes = [
    { type: 'category', gridIndex: 0, data: dates, axisLabel: { color: pal.axisLabel, fontSize: 11 }, axisLine: { lineStyle: { color: pal.axis } }, splitLine: { show: false } },
    hasVol
      ? { type: 'category', gridIndex: 1, data: dates, axisLabel: { show: false }, axisLine: { lineStyle: { color: pal.axis } } }
      : { type: 'category', gridIndex: 0, data: dates, show: false },
    { type: 'value', gridIndex: 0, min: 0, max: 1, show: false },
  ];

  State.klineChart.setOption({
    backgroundColor: pal.bg,
    title: {
      text: _klineTitle,
      textStyle: { color: pal.text, fontSize: 13, fontWeight: 500 },
      left: 12, top: 8,
    },
    tooltip: {
      trigger: 'axis', axisPointer: { type: 'cross' },
      backgroundColor: pal.tipBg, borderColor: pal.tipBorder,
      textStyle: { color: pal.tipText, fontSize: 12 },
      formatter: dailyTooltipFormatter,
    },
    legend: {
      data: DAILY_LEGEND,
      type: 'scroll',
      left: band.left, right: band.right, top: band.top,
      textStyle: { color: pal.text, fontSize: 12 },
      selected: isRatio ? { 'K线': false, '收盘价': true }
                         : { 'K线': true, '收盘价': false },
    },
    grid: gridsDyn,
    xAxis: xAxes,
    yAxis: [
      { ...(yr0 ? { min: yr0[0], max: yr0[1] } : { scale: true }),
        axisLabel: { color: pal.axisLabel, fontSize: 11,
          formatter: v => Number(v).toFixed(2).replace(/\B(?=(\d{3})+(?!\d))/g, ',') },
        axisLine: { lineStyle: { color: pal.axis } }, splitLine: { lineStyle: { color: pal.split } } },
      { scale: true, gridIndex: 1, name: '成交量', nameTextStyle: { color: pal.text, fontSize: 10, align: 'left' }, nameGap: 4,
        axisLabel: { color: pal.axisLabel, fontSize: 10, formatter: v => fmtVol(v) }, splitLine: { lineStyle: { color: pal.split } } },
    ].slice(0, hasVol ? 2 : 1),
    dataZoom: [
      { type: 'inside', xAxisIndex: hasVol ? [0, 1] : [0], start: zoom0, end: 100 },
      { type: 'slider', xAxisIndex: hasVol ? [0, 1] : [0], start: zoom0, end: 100, bottom: 5, height: 20, handleStyle: { color: pal.handle }, textStyle: { color: pal.axisLabel }, borderColor: pal.axis, fillerColor: pal.filler },
    ],
    series: [
      {
        name: 'K线', type: 'candlestick', data: ohlc, z: 5,
        /* 仿东财：涨=红实体、跌=绿空心（阴线 fill 透明，只留描边）。ECharts 的
           color0 设 transparent 就能空心，不需要叠 line/polygon 那套。 */
        itemStyle: {
          color: pal.up, color0: 'transparent',
          borderColor: pal.up, borderColor0: pal.down, borderWidth: 1,
        },
        markLine: costMarks.length ? {
          symbol: 'none', silent: true, animation: false,
          data: costMarks,
        } : undefined,
      },
      { name: '收盘价', type: 'line', data: closes, showSymbol: false, z: isRatio ? 7 : 4,
        lineStyle: { width: isRatio ? 2 : 1.5, color: pal.price },
        ...(isRatio ? { areaStyle: { color: pal.light ? 'rgba(9,105,218,.10)' : 'rgba(88,166,255,.10)' } } : {}) },
      { name: 'MA5',  type: 'line', data: ma5,  smooth: true, z: 6, lineStyle: { width: 1.4, color: pal.ma5 }, showSymbol: false },
      { name: 'MA10', type: 'line', data: ma10, smooth: true, z: 6, lineStyle: { width: 1.4, color: pal.ma10 }, showSymbol: false },
      { name: 'MA20', type: 'line', data: ma20, smooth: true, z: 6, lineStyle: { width: 1.4, color: pal.ma20 }, showSymbol: false },
      { name: 'MA30', type: 'line', data: ma30, smooth: true, z: 6, lineStyle: { width: 1.4, color: pal.ma30 }, showSymbol: false },
      ...(chipOk ? [{
        name: '筹码', type: 'custom', xAxisIndex: 2, yAxisIndex: 0, z: 2,
        data: chipData, silent: true, animation: false,
        renderItem: (params, api) => {
          const cy = api.coord([0, api.value(0)])[1];
          if (!Number.isFinite(cy) || cy < gridTop - 2 || cy > gridTop + mainH + 2) return null;
          const len = (api.value(1) / maxChipW) * CHIP_PX;
          if (!(len > 0.4)) return null;
          return {
            type: 'rect', silent: true,
            shape: { x: api.getWidth() - 4 - len, y: cy - chipBarW / 2, width: len, height: chipBarW },
            style: { fill: api.value(2) ? CHIP_PROFIT : CHIP_LOCKED },
          };
        },
      }] : []),
      ...(hasVol ? [{
        name: '成交量', type: 'bar', xAxisIndex: 1, yAxisIndex: 1, data: vols, z: 3,
        itemStyle: { color: params => ohlc[params.dataIndex][1] >= ohlc[params.dataIndex][0] ? 'rgba(248,81,73,.5)' : 'rgba(63,185,80,.5)' },
      }, {
        name: 'MA1', type: 'line', xAxisIndex: 1, yAxisIndex: 1, data: vma5, showSymbol: false, z: 4,
        lineStyle: { width: 1, color: pal.avg, opacity: .9 },
      }, {
        name: 'MA2', type: 'line', xAxisIndex: 1, yAxisIndex: 1, data: vma10, showSymbol: false, z: 4,
        lineStyle: { width: 1, color: pal.price, opacity: .9 },
      }] : []),
    ],
  });

  /* setOption 里的 dataZoom.start 会被上一次的选项盖回去（实测 39→0），
     显式 dispatch 一次最稳：默认只显示后段，蜡烛才够宽。 */
  if (zoom0 > 0) {
    try { State.klineChart.dispatchAction({ type: 'dataZoom', start: zoom0, end: 100 }); } catch (_) {}
  }

  /* 现价胶囊：DOM 浮层，位置按 y 轴像素算（markLine 的 label 会被 grid 裁掉，
     推到最右边就直接不画了）。缩放会重算 y 轴，所以 dataZoom 里也要重刷一次。 */
  function _paintLastPrice() {
    const el = document.getElementById('kline-last-price');
    if (!el) return;
    let py = null;
    try { py = State.klineChart.convertToPixel({ yAxisIndex: 0 }, lastClose); } catch (_) {}
    if (!Number.isFinite(py) || !Number.isFinite(lastClose)
        || py < gridTop || py > gridTop + mainH) { el.style.display = 'none'; return; }
    el.textContent = lastClose.toFixed(2);
    el.style.top = `${Math.round(py)}px`;
    el.style.background = lastClose >= Number(lastBar.open) ? pal.up : pal.down;
    el.style.display = 'block';
  }
  _paintLastPrice();

  /* 缩放后 Y 轴跟着可见区间重算（东财也是这个行为）：否则放大到几根 K 线时轴还按
     130 根的高低点铺着，蜡烛只占中间一小块。rAF 节流，拖缩放滑块不掉帧。
     注意：缩放状态读 getOption().dataZoom[].start 永远是 0（只有 setOption 传进去的那份），
     必须用事件参数里的 start/end。 */
  let _yrRaf = 0, _yrS = zoom0, _yrE = 100;
  State.klineChart.off('dataZoom');
  State.klineChart.on('dataZoom', ev => {
    const e = (ev && ev.batch && ev.batch[0]) ? ev.batch[0] : (ev || {});
    if (typeof e.start === 'number') _yrS = e.start;
    if (typeof e.end === 'number') _yrE = e.end;
    else if (typeof e.startValue === 'number' && typeof e.endValue === 'number') {
      const n = Math.max(1, data.length - 1);
      _yrS = e.startValue / n * 100;
      _yrE = e.endValue / n * 100;
    }
    if (_yrRaf) return;
    _yrRaf = requestAnimationFrame(() => {
      _yrRaf = 0;
      const c = State.klineChart;
      if (!c || (typeof c.isDisposed === 'function' && c.isDisposed())) return;
      const r = yRangeOf(_yrS, _yrE);
      if (!r) return;
      try { c.setOption({ yAxis: [{ min: r[0], max: r[1] }] }); } catch (_) {}
      _paintLastPrice();
    });
  });

  State.klineChart.off('legendselectchanged');
  State.klineChart.on('legendselectchanged', p => {
    _dailyCandle = !!(p && p.selected && p.selected['K线']);
  });

  window.addEventListener('resize', klineOnResize);
}

/* 均线参数行（仿东财：均线 MA5:xxx↑ MA10:xxx↓ MA20:xxx↓） */
function _renderMaRow(list) {
  const el = document.getElementById('kline-ma-row');
  if (!el) return;
  if (!list || !list.length) { el.style.display = 'none'; el.innerHTML = ''; return; }
  el.innerHTML = '<span class="ma-tag">均线</span>' + list.map(it => {
    const v = (it.v == null) ? '—' : Number(it.v).toFixed(2);
    let arrow = '', cls = '';
    if (it.v != null && it.prev != null) {
      if (it.v > it.prev) { arrow = '↑'; cls = 'c-up'; }
      else if (it.v < it.prev) { arrow = '↓'; cls = 'c-down'; }
      // 与昨日持平就不标箭头（东财也是，平盘画个箭头反而误导）
    }
    return `<span class="ma-item" style="color:${it.color}">${it.name}:<b>${v}</b>`
      + `<i class="ma-arrow ${cls}">${arrow}</i></span>`;
  }).join('');
  el.style.display = 'flex';
}

/* 筹码统计卡（仿东财右下角那块小卡片） */
function _renderChipPanel(chip) {
  const el = document.getElementById('chip-panel');
  if (!el) return;
  if (!chip || !chip.stats) { el.style.display = 'none'; el.innerHTML = ''; return; }
  const s = chip.stats;
  const row = (k, v, cls) => `<div class="cp-row"><span>${k}</span><span class="${cls || ''}">${v}</span></div>`;
  el.innerHTML = '<div class="cp-title">筹码分布</div>'
    + row('获利比例', `${s.profit_ratio}%`, 'c-up')
    + row('套牢比例', `${s.locked_ratio}%`, 'c-down')
    + row('平均成本', Number(s.avg_cost).toFixed(2))
    + row('90%区间', `${s.p90_low}~${s.p90_high}`)
    + row('集中度', s.concentration == null ? '—' : `${s.concentration}%`)
    + `<div class="cp-note">${chip.bars_used} 根日K估算 · 与东财数值不会逐点相同</div>`;
  el.style.display = 'block';
}

// ── 顶部工具带布局（2026-09-17 重做）──
// 图例画在 canvas 里、周期按钮是 DOM 绝对定位且背景透明，两者都在 top:8 这一条带子上。
// 老写法把图例左边界写死 300px、只把按钮宽度算进 right，窗口一窄（容器 < 1021px）
// 图例就被按钮压住 → canvas 文字和 DOM 文字叠成一团。现在左边界跟着标题实测宽度走，
// 横向放不下时整块图例退到第二行，主图 grid 同步下移。
let _klineTitle = '';           // 当前标题（用于量宽度）
let _measureCtx = null;
function _textWidth(text, font) {
  if (!_measureCtx) _measureCtx = document.createElement('canvas').getContext('2d');
  _measureCtx.font = font;
  return _measureCtx.measureText(text || '').width;
}
// ECharts 图例单项宽 ≈ itemWidth(25) + 文本 + itemGap(10)
function _legendNeedWidth(names) {
  let w = 12;
  for (const n of names) {
    const label = typeof n === 'string' ? n : (n && n.name) || '';
    w += 25 + _textWidth(label, '12px sans-serif') + 10;
  }
  return Math.ceil(w);
}
// 第二行图例占用的高度；主图 grid.top 从 GRID_TOP 起算
const LEGEND_ROW_H = 28;
const GRID_TOP = 42;
function klineLegendBand(names) {
  const rangeEl = document.getElementById('kline-range');
  const chartEl = document.getElementById('kline-chart');
  const W = (chartEl && chartEl.clientWidth) || 0;
  const reserve = rangeEl ? rangeEl.offsetWidth + 28 : 24;      // 右侧让给周期按钮
  const left = Math.max(12, Math.ceil(_textWidth(_klineTitle, '500 13px sans-serif')) + 20);
  if (W && W - left - reserve < _legendNeedWidth(names)) {
    return { left: 12, right: 24, top: 8 + LEGEND_ROW_H, wrapped: true };
  }
  return { left, right: reserve, top: 8, wrapped: false };
}
const gridTopFor = band => (band && band.wrapped ? GRID_TOP + LEGEND_ROW_H : GRID_TOP);

// 窗口尺寸变化后重新摆放图例（不然拖窄窗口又会叠字）
function relayoutKlineChrome() {
  const c = State.klineChart;
  if (!c) return;
  let opt;
  try { opt = c.getOption(); } catch (_) { return; }
  const lg = (opt.legend && opt.legend[0]) || {};
  const names = (lg.data || []).map(x => (typeof x === 'string' ? x : (x && x.name) || ''));
  if (!names.length) return;
  const band = klineLegendBand(names);
  const newTop = gridTopFor(band);
  const grids = (opt.grid || []).map((gr, i) => {
    if (i !== 0) return gr;
    const oldTop = typeof gr.top === 'number' ? gr.top : GRID_TOP;
    const oldH = typeof gr.height === 'number' ? gr.height : 200;
    return { ...gr, top: newTop, height: Math.max(120, oldH - (newTop - oldTop)) };
  });
  c.setOption({
    legend: { left: band.left, right: band.right, top: band.top },
    grid: grids,
  });
}

// resize 防抖：先 resize 再重排顶部工具带（具名函数，多次进详情页不会堆监听）
let _klineResizeTimer = null;
function klineOnResize() {
  clearTimeout(_klineResizeTimer);
  _klineResizeTimer = setTimeout(() => {
    const c = State.klineChart;
    if (!c) return;
    c.resize();
    relayoutKlineChrome();
  }, 120);
}

// K 线主题：默认跟随面板全局主题（html[data-theme]），按钮只是临时覆盖，
// 面板主题一换就清除覆盖重新跟随
let _klineThemeOverride = null;
function appThemeIsDark() {
  return document.documentElement.getAttribute('data-theme') === 'dark';
}
function klineEffectiveLight() {
  if (_klineThemeOverride !== null) return _klineThemeOverride;
  return !appThemeIsDark();
}

// 黑/白双主题调色板
function klinePal() {
  const light = klineEffectiveLight();
  return {
    light,
    bg: light ? '#ffffff' : '#161b22',
    text: light ? '#57606a' : '#8b949e',
    axisLabel: light ? '#6e7781' : '#6e7681',
    axis: light ? '#d0d7de' : '#30363d',
    split: light ? '#eaeef2' : '#21262d',
    tipBg: light ? '#ffffff' : '#1c2128',
    tipBorder: light ? '#d0d7de' : '#30363d',
    tipText: light ? '#1f2328' : '#e6edf3',
    price: light ? '#0969da' : '#58a6ff',
    up: '#f85149', down: '#3fb950',
    avg: '#e8930c', ma5: '#d29922', ma10: '#a371f7', ma20: '#2da44e',
    ma30: light ? '#1f6feb' : '#4493f8',
    handle: light ? '#c9d1d9' : '#30363d',
    filler: light ? 'rgba(9,105,218,.12)' : 'rgba(88,166,255,.1)',
    mask: light ? 'rgba(255,255,255,.6)' : 'rgba(13,17,23,.8)',
  };
}

// 按自然日分组：[{start, end}]（分钟线数据跨多日时用）
function dayGroups(data) {
  const groups = [];
  let curDate = null, cur = null;
  data.forEach((d, i) => {
    const day = (d.date || '').slice(0, 10);
    if (day !== curDate) { cur = { start: i, end: i }; groups.push(cur); curDate = day; }
    cur.end = i;
  });
  return groups;
}

// 涨停价分段（5日分时用）：以前一日收盘推算涨停价，
// 只在当日实际触及涨停时返回该日区段（画成实线，盖住一字板的零实体蜡烛细线）
function limitUpSegments(data, symbol) {
  if (!data || !data.length) return [];
  // 创业板 30x / 科创板 68x → 20%；北交所 → 30%；其余主板 → 10%
  const pct = /^(30|68)/.test(symbol) ? 0.20 : (/^(4|8[0-9]|92)/.test(symbol) ? 0.30 : 0.10);
  const groups = dayGroups(data);
  let prevClose = data[0].open || data[0].close;
  const segs = [];
  for (const g of groups) {
    const zt = +(prevClose * (1 + pct)).toFixed(2);
    let touched = false;
    for (let i = g.start; i <= g.end; i++) {
      if (data[i].high >= zt - 0.005) { touched = true; break; }
    }
    if (touched) segs.push({ zt, start: g.start, end: g.end });
    prevClose = data[g.end].close;
  }
  return segs;
}

// 日K tooltip：按当前密度（折线/蜡烛）过滤掉隐藏的 series，并格式化 OHLC
let _dailyCandle = false;
function dailyTooltipFormatter(params) {
  const arr = Array.isArray(params) ? params : [params];
  const lines = [];
  if (arr.length && arr[0].axisValue != null) lines.push(`<b>${arr[0].axisValue}</b>`);
  for (const p of arr) {
    if (p.seriesName === 'K线' && !_dailyCandle) continue;
    if (p.seriesName === '收盘价' && _dailyCandle) continue;
    let val = p.value;
    if (p.seriesName === 'K线' && Array.isArray(val)) {
      val = `开 ${val[1]} 收 ${val[2]} 低 ${val[0]} 高 ${val[3]}`;   // candlestick: [open, close, low, high]
    } else if (p.seriesName === '成交量') {
      val = fmtVol(val);
    } else if (typeof val === 'number') {
      val = val.toFixed(2);
    }
    lines.push(`${p.marker} ${p.seriesName}：${val ?? '—'}`);
  }
  return lines.join('<br/>');
}

export function calcMA(closes, n) {
  return closes.map((_, i) => {
    if (i < n - 1) return null;
    const slice = closes.slice(i - n + 1, i + 1);
    return +(slice.reduce((a, b) => a + b, 0) / n).toFixed(2);
  });
}

// ── 分时模式（2026-09-15 入口；2026-09-16 改仿东财手机版风格）──
// 主图：分时线 + 黄色均价线 + 右侧涨跌幅轴（红涨绿跌、对称刻度）+ 昨收虚线；
// 当日（1分钟）：主图 + 成交量 + RSI 三区；五日（5分钟）：仿东财五日——
// 分日断开的折线 + 日界分隔虚线 + 主图/RSI 两区（不含量）。
// 后端 /api/kline/intraday 早已存在（腾讯 ifzq.gtimg.cn），这里只是给它一个入口。
// 接口没给成交额，均价线用「收盘价累计均值」近似（真分时均价 = 累计额/累计量）。
async function renderIntradayKline(symbol, name, days) {
  const chart = State.klineChart;
  const srcBadge = document.getElementById('kline-source');
  const isJd = String(symbol || '') === 'Au9999' || String(symbol || '') === 'jd';
  const srcTxt = isJd ? '来源：京东积存金分时（近 2 个交易日）' : '来源：腾讯 ifzq.gtimg.cn 分钟线';
  /* 分时没有均线也没有筹码：把日K 那几块浮层收起来，别留着上一只股票的残影 */
  _renderMaRow(null);
  _renderChipPanel(null);
  { const lp = document.getElementById('kline-last-price'); if (lp) lp.style.display = 'none'; }
  let data = [];
  try {
    const r = await fetch(`/api/kline/intraday?symbol=${encodeURIComponent(symbol)}&days=${days}`);
    const j = await r.json();
    data = (j && j.data) || [];
  } catch (_) { /* 走下面的空数据分支 */ }
  chart.hideLoading();
  if (srcBadge) srcBadge.textContent = srcTxt;

  if (!data.length) {
    if (srcBadge) srcBadge.textContent = srcTxt + '（数据源不可用）';
    chart.setOption({
      title: { text: `${name}（${symbol}）暂无分时数据`, textStyle: { color: klinePal().text, fontSize: 13 }, left: 12, top: 8 },
    });
    return;
  }

  const pal = klinePal();
  const UP = pal.up, DOWN = pal.down, AVG = pal.avg;
  const dates  = data.map(d => (d.date || '').slice(5));   // MM-DD HH:MM，去掉年份省宽度
  const ohlc   = data.map(d => [d.open, d.close, d.low, d.high]);
  const vols   = data.map(d => d.volume);
  const closes = data.map(d => d.close);
  // 近似均价线：到当前分钟为止的收盘均值
  let acc = 0;
  const avg = closes.map((c, i) => { acc += c; return +(acc / (i + 1)).toFixed(2); });
  // 涨跌幅：以窗口首根开盘价为「昨收」近似基准（当日≈真昨收；5日=相对5天前累计）
  const base = data[0] ? (data[0].open || data[0].close) : 0;
  const pct  = closes.map(c => base ? +(((c - base) / base) * 100).toFixed(2) : 0);
  const maxPct = Math.max(0.5, ...pct.map(Math.abs));
  // 东财副图 RSI 三线
  const rsi1 = calcRSI(closes, 6), rsi2 = calcRSI(closes, 12), rsi3 = calcRSI(closes, 24);
  // 仿东财手机版：当日与五日主图都是分时折线（五日按日断开），不是蜡烛；
  // 五日不含量副图（主图+RSI 两区），当日保留量副图（三区）。
  const isFiveDay = days !== 1;
  const titleText = isJd
    ? `${name}（${symbol}） 分时（近 2 个交易日）`
    : `${name}（${symbol}） ${days === 1 ? '分时（1分钟K）' : '5日分时（5分钟K）'}`;
  // 顶部工具带：分时图例项更多（成交量/RSI1-3），窄窗口一律退第二行，别和周期按钮叠字
  const INTRA_LEGEND = isFiveDay
    ? ['分时', '均价(近似)', 'RSI1', 'RSI2', 'RSI3']
    : ['分时', '均价(近似)', '成交量', 'RSI1', 'RSI2', 'RSI3'];
  _klineTitle = titleText + ` 近${data.length}根`;
  const band = klineLegendBand(INTRA_LEGEND);
  const gridTop = gridTopFor(band);
  // 涨停价实线段：一字/触板日显式画实线（零实体蜡烛自己渲染成虚点细线看不清）
  const ztSegs = limitUpSegments(data, symbol);
  // 分日断线：每个新交易日的首根置 null，折线在日界断开（东财五日样式）
  const groups = dayGroups(data);
  const closesBrk = closes.slice();
  const avgBrk = avg.slice();
  groups.forEach((g, gi) => {
    if (gi > 0) { closesBrk[g.start] = null; avgBrk[g.start] = null; }
  });
  // 布局按实际高度算——容器 height:100% 高度随窗口浮动，写死会重叠（2026-09-16 踩过）
  // gap 32：主图 x 轴时间标签 + 副图轴 name 都要占位，太小就叠字
  const HH = chart.getHeight() || 520;
  const gap = 32;
  const gR = { left: 60, right: 64 };                       // RSI 区
  const gV = { left: 60, right: 64 };                       // 量区（仅当日）
  let gridsIntra;
  if (isFiveDay) {
    const rsiH5 = Math.max(64, Math.round(HH * 0.22));
    const rsiTop5 = HH - 34 - rsiH5;
    gridsIntra = [
      { left: 60, right: 64, top: gridTop, height: Math.max(120, rsiTop5 - gap - gridTop) },
      { ...gR, top: rsiTop5, height: rsiH5 },
    ];
  } else {
    const volH = Math.max(50, Math.round(HH * 0.15));
    const rsiH = Math.max(56, Math.round(HH * 0.17));
    const rsiTop = HH - 34 - rsiH;
    const volTop = rsiTop - gap - volH;
    gridsIntra = [
      { left: 60, right: 64, top: gridTop, height: Math.max(120, volTop - gap - gridTop) },
      { ...gV, top: volTop, height: volH },
      { ...gR, top: rsiTop, height: rsiH },
    ];
  }
  const volGridIdx = isFiveDay ? -1 : 1;
  const rsiGridIdx = isFiveDay ? 1 : 2;
  const rsiYIdx = rsiGridIdx + 1;
  const zoomX = isFiveDay ? [0, 1] : [0, 1, 2];

  chart.setOption({
    backgroundColor: pal.bg,
    title: {
      text: _klineTitle,
      textStyle: { color: pal.text, fontSize: 13, fontWeight: 500 },
      left: 12, top: 8,
    },
    tooltip: {
      trigger: 'axis', axisPointer: { type: 'cross' },
      backgroundColor: pal.tipBg, borderColor: pal.tipBorder,
      textStyle: { color: pal.tipText, fontSize: 12 },
      formatter: (params) => {
        const arr = Array.isArray(params) ? params : [params];
        const lines = [];
        if (arr.length && arr[0].axisValue != null) lines.push(`<b>${arr[0].axisValue}</b>`);
        for (const it of arr) {
          let v = it.value;
          if (it.seriesName === 'K线' && Array.isArray(v)) {
            v = `开 ${v[1]} 收 ${v[2]} 低 ${v[0]} 高 ${v[3]}`;
          } else if (it.seriesName === '成交量') {
            v = fmtVol(v);
          } else if (typeof v === 'number') {
            v = v.toFixed(2);
          }
          lines.push(`${it.marker} ${it.seriesName}：${v ?? '—'}`);
        }
        const i = arr.length ? arr[0].dataIndex : -1;
        if (i >= 0 && pct[i] != null) {
          const p = pct[i];
          lines.push(`涨跌幅：<b style="color:${p >= 0 ? UP : DOWN}">${p >= 0 ? '+' : ''}${p}%</b>`);
        }
        return lines.join('<br/>');
      },
    },
    legend: {
      data: INTRA_LEGEND,
      type: 'scroll',
      left: band.left, right: band.right, top: band.top,
      textStyle: { color: pal.text, fontSize: 12 },
    },
    grid: gridsIntra,
    xAxis: isFiveDay ? [
      { type: 'category', data: dates, axisLabel: { color: pal.axisLabel, fontSize: 10 }, axisLine: { lineStyle: { color: pal.axis } }, splitLine: { show: false } },
      { type: 'category', data: dates, gridIndex: 1, axisLabel: { show: false }, axisLine: { lineStyle: { color: pal.axis } } },
    ] : [
      { type: 'category', data: dates, axisLabel: { color: pal.axisLabel, fontSize: 10 }, axisLine: { lineStyle: { color: pal.axis } }, splitLine: { show: false } },
      { type: 'category', data: dates, gridIndex: 1, axisLabel: { show: false }, axisLine: { lineStyle: { color: pal.axis } } },
      { type: 'category', data: dates, gridIndex: 2, axisLabel: { show: false }, axisLine: { lineStyle: { color: pal.axis } } },
    ],
    yAxis: isFiveDay ? [
      { scale: true, axisLabel: { color: pal.axisLabel, fontSize: 11 }, axisLine: { lineStyle: { color: pal.axis } }, splitLine: { lineStyle: { color: pal.split } } },
      // 右侧涨跌幅轴：红涨绿跌，0 居中对称
      { gridIndex: 0, position: 'right', min: -(maxPct * 1.15), max: maxPct * 1.15,
        axisLabel: { fontSize: 10, formatter: v => v.toFixed(1) + '%', color: v => (+v > 0 ? UP : +v < 0 ? DOWN : pal.axisLabel) },
        splitLine: { show: false }, axisLine: { show: false }, axisTick: { show: false } },
      { gridIndex: 1, min: 0, max: 100, splitNumber: 2, name: 'RSI(6/12/24)', nameTextStyle: { color: pal.text, fontSize: 10, align: 'left' }, nameGap: 4,
        axisLabel: { color: pal.axisLabel, fontSize: 10 }, splitLine: { lineStyle: { color: pal.split } } },
    ] : [
      { scale: true, axisLabel: { color: pal.axisLabel, fontSize: 11 }, axisLine: { lineStyle: { color: pal.axis } }, splitLine: { lineStyle: { color: pal.split } } },
      { gridIndex: 0, position: 'right', min: -(maxPct * 1.15), max: maxPct * 1.15,
        axisLabel: { fontSize: 10, formatter: v => v.toFixed(1) + '%', color: v => (+v > 0 ? UP : +v < 0 ? DOWN : pal.axisLabel) },
        splitLine: { show: false }, axisLine: { show: false }, axisTick: { show: false } },
      { gridIndex: 1, scale: true, name: '成交量', nameTextStyle: { color: pal.text, fontSize: 10, align: 'left' }, nameGap: 4,
        axisLabel: { color: pal.axisLabel, fontSize: 10, formatter: v => fmtVol(v) }, splitLine: { show: false } },
      { gridIndex: 2, min: 0, max: 100, splitNumber: 2, name: 'RSI(6/12/24)', nameTextStyle: { color: pal.text, fontSize: 10, align: 'left' }, nameGap: 4,
        axisLabel: { color: pal.axisLabel, fontSize: 10 }, splitLine: { lineStyle: { color: pal.split } } },
    ],
    dataZoom: [
      { type: 'inside', xAxisIndex: zoomX, start: 0, end: 100 },
      { type: 'slider', xAxisIndex: zoomX, bottom: 5, height: 18, handleStyle: { color: pal.handle }, textStyle: { color: pal.axisLabel }, borderColor: pal.axis, fillerColor: pal.filler },
    ],
    series: [
      {
        name: '分时', type: 'line', data: isFiveDay ? closesBrk : closes, showSymbol: false,
        connectNulls: false,
        lineStyle: { width: 1.5, color: pal.price },
        // markLine 段必须用「两点成线」pair 写法；单 coord 点写法会让 zrender
        // 整帧渲染中断（背景/系列全不画，setOption 也不报错，2026-09-16 踩过）
        markLine: {
          symbol: 'none', silent: true, animation: false,
          data: [
            // 0% 基准虚线（昨收近似）：灰点线
            { yAxis: base, lineStyle: { color: pal.text, type: 'dotted', width: 1 },
              label: { color: pal.text, fontSize: 10, formatter: '昨收近似' } },
            // 触板日涨停线：红虚线（价格本身是实线，参考线一律虚线区分）
            ...ztSegs.map(s => [
              { coord: [s.start, s.zt], lineStyle: { color: UP, type: 'dashed', width: 1, opacity: 0.9 },
                label: { show: true, position: 'insideStartTop', color: UP, fontSize: 9, formatter: '涨停 ' + s.zt } },
              { coord: [s.end, s.zt] },
            ]),
            // 五日模式：日界分隔竖线（仿东财）。注意必须是裸对象——
            // 包成单元素数组 [ {xAxis} ]（残缺 pair）会再次触发整帧渲染中断
            ...(isFiveDay ? groups.slice(1).map(g => ({
              xAxis: g.start, lineStyle: { color: pal.axis, type: 'dashed', width: 1, opacity: 0.5 }, label: { show: false },
            })) : []),
          ],
        },
      },
      { name: '均价(近似)', type: 'line', data: isFiveDay ? avgBrk : avg, showSymbol: false, lineStyle: { width: 1.2, color: AVG } },
      ...(isFiveDay ? [] : [{
        name: '成交量', type: 'bar', xAxisIndex: 1, yAxisIndex: 2, data: vols,
        itemStyle: { color: params => closes[params.dataIndex] >= closes[Math.max(0, params.dataIndex - 1)] ? 'rgba(248,81,73,.5)' : 'rgba(63,185,80,.5)' },
      }]),
      { name: 'RSI1', type: 'line', xAxisIndex: rsiGridIdx, yAxisIndex: rsiYIdx, data: rsi1, showSymbol: false, lineStyle: { width: 1, color: AVG } },
      { name: 'RSI2', type: 'line', xAxisIndex: rsiGridIdx, yAxisIndex: rsiYIdx, data: rsi2, showSymbol: false, lineStyle: { width: 1, color: pal.price } },
      { name: 'RSI3', type: 'line', xAxisIndex: rsiGridIdx, yAxisIndex: rsiYIdx, data: rsi3, showSymbol: false, lineStyle: { width: 1, color: pal.ma10 } },
    ],
  });

  window.addEventListener('resize', klineOnResize);
}

// RSI（Wilder 平滑），与东财参数对齐：n=6/12/24
function calcRSI(closes, n) {
  const out = new Array(closes.length).fill(null);
  if (closes.length <= n) return out;
  let avgGain = 0, avgLoss = 0;
  for (let i = 1; i <= n; i++) {
    const ch = closes[i] - closes[i - 1];
    avgGain += Math.max(ch, 0);
    avgLoss += Math.max(-ch, 0);
  }
  avgGain /= n; avgLoss /= n;
  out[n] = avgLoss === 0 ? 100 : +(100 - 100 / (1 + avgGain / avgLoss)).toFixed(2);
  for (let i = n + 1; i < closes.length; i++) {
    const ch = closes[i] - closes[i - 1];
    avgGain = (avgGain * (n - 1) + Math.max(ch, 0)) / n;
    avgLoss = (avgLoss * (n - 1) + Math.max(-ch, 0)) / n;
    out[i] = avgLoss === 0 ? 100 : +(100 - 100 / (1 + avgGain / avgLoss)).toFixed(2);
  }
  return out;
}

// 黑/白背景按钮：临时覆盖面板主题（面板主题一换即恢复跟随）
(function bindKlineThemeBtn() {
  const btn = document.getElementById('kline-theme-btn');
  if (!btn) return;
  const sync = () => { btn.textContent = klineEffectiveLight() ? '夜间' : '日间'; };
  sync();
  btn.addEventListener('click', () => {
    _klineThemeOverride = !klineEffectiveLight();
    sync();
    if (State.selectedSymbol) {
      loadAndShowKline(State.selectedSymbol, State.selectedName, State.klineDays, State.klineMode);
    }
  });
  // 跟随面板主题：全局切换时清覆盖并重画
  window.addEventListener('finacal:themechange', () => {
    _klineThemeOverride = null;
    sync();
    if (State.selectedSymbol && State.klineChart) {
      loadAndShowKline(State.selectedSymbol, State.selectedName, State.klineDays, State.klineMode);
    }
  });
})();
