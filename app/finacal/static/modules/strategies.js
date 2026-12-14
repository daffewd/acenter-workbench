'use strict';
import { StrategyState, SimState } from './state.js';
import { apiGet } from './api.js';
import { fmt, showToast } from './utils.js';
import { refreshSim } from './sim.js';

let _qfqPollTimer = null;
let _btStrategyId = null;
let _btMode = 'snapshot';
let _btCalYear = 0, _btCalMonth = 0;
let _btCalAvailable = new Set();
let _btCalSelected = '';

export async function refreshStrategies() {
  const container = document.getElementById('strategies-list');
  container.innerHTML = '<div style="text-align:center;padding:20px;color:var(--text3);" data-loading-text>加载中...</div>';
  try {
    const data = await apiGet('/api/strategies');
    StrategyState.list = data || [];
    renderStrategiesList();
  } catch (e) {
    container.innerHTML = `<div style="text-align:center;padding:20px;color:var(--down);">加载失败: ${e.message}</div>`;
  }
}

export function renderStrategiesList() {
  const container = document.getElementById('strategies-list');
  const list = StrategyState.list;
  if (!list.length) {
    container.innerHTML = '<div style="text-align:center;padding:20px;color:var(--text3);">暂无策略</div>';
    return;
  }
  const currentId = StrategyState.currentStrategyId || 1;
  container.innerHTML = `
    <table class="data-table" style="width:100%;font-size:13px;">
      <thead>
        <tr>
          <th>策略名称</th><th>策略说明</th><th class="num">交易次数</th>
          <th class="num">胜率</th><th class="num">累计收益</th><th>状态</th><th>操作</th>
        </tr>
      </thead>
      <tbody>
        ${list.map(s => {
          const stats = s.stats || {};
          const hitRate = stats.overall_hit_rate || 0;
          const totalRet = stats.total_return || 0;
          const hitCls = hitRate >= 0.5 ? 'up' : (hitRate > 0 ? '' : 'down');
          const retCls = totalRet >= 0 ? 'up' : 'down';
          const isCurrent = s.id === currentId;
          return `<tr class="${isCurrent ? 'current-strategy' : ''}" style="${isCurrent ? 'background:rgba(0,123,255,0.08);' : ''}">
            <td style="min-width:100px;"><b>${s.name}</b>${isCurrent ? '<br><span style="color:var(--accent);font-size:11px;">当前策略</span>' : ''}</td>
            <td class="strategy-desc" style="max-width:350px;">${(s.description || '—').replace(/\n/g, '<br>')}</td>
            <td class="num">${stats.total_trades || 0}</td>
            <td class="num ${hitCls}"><b>${(hitRate * 100).toFixed(1)}%</b></td>
            <td class="num ${retCls}"><b>${totalRet >= 0 ? '+' : ''}${totalRet.toFixed(2)}%</b></td>
            <td><span class="badge ${s.is_active ? '' : 'inactive'}">${s.is_active ? '启用' : '停用'}</span></td>
            <td style="white-space:nowrap;">
              <button class="btn-link" onclick="showStrategyDetail(${s.id})">详情</button>
              <button class="btn-link" onclick="openBacktestModal(${s.id}, '${(s.name || '').replace(/'/g, "\\'")}')" style="color:#27c281;">回测</button>
              ${!isCurrent ? `<button class="btn-link" onclick="setCurrentStrategy(${s.id})" style="color:var(--accent);">设为当前</button>` : ''}
            </td>
          </tr>`;
        }).join('')}
      </tbody>
    </table>
  `;
}

export async function showStrategyDetail(strategyId) {
  StrategyState.currentId = strategyId;
  const panel = document.getElementById('strategy-detail-panel');
  const title = document.getElementById('strategy-detail-title');
  const content = document.getElementById('strategy-detail-content');
  panel.style.display = 'block';
  content.innerHTML = '<div style="text-align:center;padding:20px;color:var(--text3);" data-loading-text>加载中...</div>';
  try {
    const [strategyData, recsData] = await Promise.all([
      apiGet(`/api/strategies/${strategyId}`),
      apiGet(`/api/strategies/${strategyId}/recommendations`)
    ]);
    const s = strategyData || {};
    const items = recsData.items || [];
    StrategyState.recs = items;
    title.textContent = s.name || '策略详情';
    const stats = s.stats || {};
    const weights = s.weights || {};
    content.innerHTML = `
      <div style="padding:12px 0;border-bottom:1px solid var(--border);">
        <div style="font-size:13px;color:var(--text2);margin-bottom:8px;">${s.description || '暂无描述'}</div>
        <div style="display:flex;gap:16px;font-size:12px;">
          <span>近30日交易 <b>${stats.total_trades || 0}</b> 次</span>
          <span>命中 <b>${stats.total_hits || 0}</b> 次</span>
          <span>胜率 <b>${((stats.overall_hit_rate || 0) * 100).toFixed(1)}%</b></span>
          <span>累计收益 <b>${(stats.total_return || 0).toFixed(2)}%</b></span>
        </div>
      </div>
      <div style="padding:12px 0;border-bottom:1px solid var(--border);">
        <div style="font-size:12px;color:var(--text3);margin-bottom:6px;">因子权重</div>
        <div style="display:flex;flex-wrap:wrap;gap:8px;">
          ${Object.entries(weights).map(([k, v]) => `
            <span style="font-size:11px;background:var(--bg);padding:2px 6px;border-radius:4px;">${k}: <b>${v.toFixed(1)}</b></span>
          `).join('')}
        </div>
      </div>
      <div style="padding:12px 0;">
        <div style="font-size:12px;color:var(--text3);margin-bottom:8px;">最近推荐 (${items.length} 只)</div>
        <table class="data-table" style="width:100%;font-size:12px;">
          <thead><tr><th>排名</th><th>代码</th><th>名称</th><th>基准价</th><th>现价</th><th>今日涨跌</th><th>得分</th></tr></thead>
          <tbody>
            ${items.slice(0, 20).map((it, i) => {
              const sym = it.symbol || '';
              const tag = sym.startsWith('30') || sym.startsWith('68') ? '<span style="color:#ff6b6b;font-size:10px;border:1px solid #ff6b6b;border-radius:2px;padding:0 2px;margin-left:4px;">创</span>' :
                          sym.startsWith('8') || sym.startsWith('4') ? '<span style="color:#4ecdc4;font-size:10px;border:1px solid #4ecdc4;border-radius:2px;padding:0 2px;margin-left:4px;">北</span>' : '';
              const pct = it.pct_chg;
              const pctClass = pct > 0 ? 'up' : (pct < 0 ? 'down' : '');
              const pctStr = pct != null ? (pct > 0 ? '+' : '') + pct.toFixed(2) + '%' : '—';
              return `<tr onclick="showDetailView('${it.symbol}','${it.name}')" style="cursor:pointer;">
                <td>${i + 1}</td>
                <td><code>${it.symbol}</code></td>
                <td>${it.name}${tag}</td>
                <td class="num">${fmt(it.base_price)}</td>
                <td class="num">${it.current_price != null ? fmt(it.current_price) : '—'}</td>
                <td class="num ${pctClass}"><b>${pctStr}</b></td>
                <td class="num">${fmt(it.score)}</td>
              </tr>`;
            }).join('')}
          </tbody>
        </table>
      </div>
      <div style="padding:12px 0;border-top:1px solid var(--border);">
        <div style="font-size:12px;color:var(--text3);margin-bottom:8px;">历史回测</div>
        <div style="display:flex;gap:8px;align-items:center;flex-wrap:wrap;">
          <input type="date" id="backtest-start" style="padding:4px 8px;font-size:12px;border:1px solid var(--border);border-radius:4px;" value="${getLastMonthDate()}">
          <span>至</span>
          <input type="date" id="backtest-end" style="padding:4px 8px;font-size:12px;border:1px solid var(--border);border-radius:4px;" value="${getTodayDate()}">
          <button class="btn-sm" onclick="runBacktest(${strategyId})">开始回测</button>
        </div>
        <div id="backtest-result" style="margin-top:12px;"></div>
      </div>
    `;
  } catch (e) {
    content.innerHTML = `<div style="text-align:center;padding:20px;color:var(--down);">加载失败: ${e.message}</div>`;
  }
}

export function closeStrategyDetail() {
  document.getElementById('strategy-detail-panel').style.display = 'none';
  StrategyState.currentId = null;
}

export async function runStrategyRecommendation() {
  const strategyId = StrategyState.currentId;
  if (!strategyId) return;
  if (!confirm('将拉取全量行情并生成推荐，是否继续？')) return;
  const btn = document.getElementById('strategy-run-btn');
  btn.disabled = true;
  btn.textContent = '⏳ 生成中...';
  try {
    const res = await fetch(`/api/strategies/${strategyId}/run?top=20`, { method: 'POST' });
    const j = await res.json();
    if (j.code !== 0) throw new Error(j.msg || '失败');
    alert(`✅ 完成：扫描 ${j.data.universe} 只，推荐 ${j.data.recommended} 只`);
    showStrategyDetail(strategyId);
  } catch (e) {
    alert('生成失败：' + (e.message || e));
  } finally {
    btn.disabled = false;
    btn.textContent = '▶ 生成推荐';
  }
}

export function setCurrentStrategy(strategyId) {
  StrategyState.currentStrategyId = strategyId;
  renderStrategiesList();
  SimState.tab = SimState.tab; // keep tab
  // sync FeatureState if available
}

export async function refreshQfqData() {
  if (!confirm('将补齐最新交易日的日线缺口：只请求当天缺数据的股票（通常是几十只、几十秒），\n已覆盖的一个请求都不发。是否继续？')) return;
  try {
    const r = await fetch('/api/qfq/refresh', {
      method: 'POST',
      headers: {'Content-Type': 'application/json'},
      body: JSON.stringify({mode: 'refresh', qps: 7}),
    });
    const data = await r.json();
    if (r.status === 409) {
      alert('已有数据刷新任务在运行中。');
      _showQfqProgress();
      _startQfqPolling();
      return;
    }
    if (!r.ok) { alert('启动失败：' + (data.error || r.status)); return; }
    const fmtDs = ds => ds ? (ds.includes('-') ? ds : `${ds.slice(0,4)}-${ds.slice(4,6)}-${ds.slice(6,8)}`) : '?';
    if (data.noop) {
      showToast(`✅ DB 已最新（最新日期 ${fmtDs(data.db_max_date)}），无需刷新`, 'success');
      _showQfqProgress();
      _startQfqPolling();
      return;
    }
    const sDate = fmtDs(data.target_date || data.end_date);
    const dbMax = data.db_max_date ? fmtDs(data.db_max_date) : '空';
    showToast(
      `已启动：目标日 ${sDate}，待补 ${data.total} 只（全市场 ${data.universe_total || '?'} 只）；DB 现存至 ${dbMax}（${(data.db_total_rows||0).toLocaleString()} 行）`,
      'success'
    );
    _showQfqProgress();
    _startQfqPolling();
  } catch (e) {
    alert('请求失败：' + e.message);
  }
}

export async function showQfqStatus() {
  try {
    const [rStatus, rFresh] = await Promise.all([
      fetch('/api/qfq/status').then(r => r.json()),
      fetch('/api/qfq/freshness').then(r => r.json()).catch(() => null),
    ]);
    const s = rStatus;
    const f = rFresh;
    const fmtDs = ds => { if (!ds) return '-'; if (ds.includes('-')) return ds; return `${ds.slice(0,4)}-${ds.slice(4,6)}-${ds.slice(6,8)}`; };
    const taskLines = [
      `运行中: ${s.running ? '是' : '否'}`,
      `开始: ${s.started_at || '-'}`,
      `结束: ${s.finished_at || '-'}`,
      s.last_error ? `最近错误: ${s.last_error}` : '',
    ].filter(Boolean);
    const dbLines = [
      // db_rows 后端已移除（千万级全表 COUNT 太贵），别再展示一个恒为 0 的「总行数」。
      // db_symbols 现在是「最新交易日覆盖多少只」，不是历史累计出现过的只数。
      `最新交易日覆盖: ${s.db_symbols || 0} 只`,
      `日期范围: ${fmtDs(s.db_min_date)} ~ ${fmtDs(s.db_max_date)}`,
    ];
    let freshHtml = '<div style="color:var(--text3);">（加载失败）</div>';
    if (f && f.computing && !f.buckets) {
      // 后端这条统计改成后台算 + 缓存了：按 symbol 扫完 1556 万行实测要 40~60 秒，
      // 首次没缓存时立即返回 {computing:true, message}。此时 buckets 是 undefined，
      // 若走下面的渲染会得到一张五个桶全为 0 的表 —— 用户会以为全部股票数据都缺失。
      freshHtml = `<div style="padding:10px 14px;font-size:13px;color:#d29922;background:rgba(210,153,34,0.12);border:1px solid #d29922;border-radius:6px;">⏳ ${f.message || '新鲜度统计中，稍后重试'}</div>`;
    } else if (f) {
      const b = f.buckets || {};
      const total = (f.universe_size || f.symbols_with_data || 0);
      const bucketCfg = [
        {key: 'latest',   label: '已是最新',          color: '#27c81f'},
        {key: 'lag_1_2',  label: '滞后 1-2 天',       color: '#a3c417'},
        {key: 'lag_3_5',  label: '滞后 3-5 天',       color: '#d29922'},
        {key: 'lag_6_20', label: '滞后 6-20 天',      color: '#e2603e'},
        {key: 'lag_21p',  label: '滞后 21 天以上',    color: '#ef4444'},
      ];
      const rows = bucketCfg.map(c => {
        const bd = b[c.key] || {count: 0, examples: []};
        const pct = total > 0 ? (bd.count / total * 100).toFixed(1) : '0.0';
        return `<tr>
          <td style="padding:6px 12px;">
            <span style="display:inline-block;width:8px;height:8px;border-radius:50%;background:${c.color};margin-right:6px;vertical-align:middle;"></span>
            ${c.label}
          </td>
          <td class="num" style="padding:6px 12px;color:${c.color};font-weight:bold;font-size:14px;">${bd.count}</td>
          <td class="num" style="padding:6px 12px;color:var(--text3);">${pct}%</td>
          <td style="padding:6px 12px;color:var(--text3);font-family:monospace;font-size:11px;">${
            bd.examples.length ? bd.examples.join(', ') + (bd.count > bd.examples.length ? ' …' : '') : '—'
          }</td>
        </tr>`;
      }).join('');
      const allFresh = (b.latest?.count || 0) === total && total > 0;
      const headline = allFresh
        ? `<div style="background:rgba(39,200,31,0.12);border:1px solid #27c81f;border-radius:6px;padding:10px 14px;margin-bottom:12px;font-size:13px;color:#27c81f;font-weight:bold;">✅ 全部 ${total} 只股票数据均为最新（参考 ${fmtDs(f.db_max_date)}）</div>`
        : `<div style="font-size:13px;color:var(--text2);margin-bottom:8px;">
             参考: <b style="color:var(--text);">${f.reference || fmtDs(f.db_max_date)}</b>
             · 应有 <b>${f.universe_size ?? '?'}</b> 只
             · 已覆盖 <b>${f.symbols_with_data}</b> 只
             · 已是最新 <b style="color:#27c81f;">${b.latest?.count || 0}</b> 只
           </div>`;
      const missingLine = f.symbols_missing > 0
        ? `<div style="margin-top:8px;font-size:12px;color:var(--text3);">完全缺失: <b style="color:#ef4444;">${f.symbols_missing}</b> 只${
            f.missing_examples && f.missing_examples.length
              ? `（如 ${f.missing_examples.slice(0, 8).join(', ')}${f.missing_examples.length > 8 ? ' …' : ''}）` : ''
          }</div>`
        : '';
      // stale = 缓存过期、后台正在重算，但上次结果仍可用。不标出来会让人以为
      // 刚补完数数字没动（缓存 TTL 600s，补数完成会主动作废）。
      const staleNote = (f.stale && f.computed_at)
        ? `<div style="margin-top:8px;font-size:11px;color:var(--text3);">以下为 ${f.computed_at.replace('T', ' ')} 的快照${f.computing ? '，后台正在重算…' : '，重算中'}</div>`
        : '';
      freshHtml = `
        ${headline}
        <table class="data-table" style="width:100%;font-size:12px;border-collapse:collapse;">
          <thead><tr>
            <th style="padding:6px 12px;text-align:left;">分桶</th>
            <th class="num" style="padding:6px 12px;">数量</th>
            <th class="num" style="padding:6px 12px;">占比</th>
            <th style="padding:6px 12px;text-align:left;">样例（最多 10）</th>
          </tr></thead>
          <tbody>${rows}</tbody>
        </table>
        ${missingLine}${staleNote}
      `;
    }
    _openFreshnessModal({
      title: '📊 数据状态',
      taskHtml: taskLines.map(l => `<div>${l}</div>`).join(''),
      dbHtml: dbLines.map(l => `<div>${l}</div>`).join(''),
      freshHtml,
    });
    if (s.running) { _showQfqProgress(); _startQfqPolling(); }
  } catch (e) {
    alert('查询失败：' + e.message);
  }
}

function _openFreshnessModal({title, taskHtml, dbHtml, freshHtml}) {
  let modal = document.getElementById('qfq-freshness-modal');
  if (!modal) {
    modal = document.createElement('div');
    modal.id = 'qfq-freshness-modal';
    modal.className = 'modal-mask';
    modal.innerHTML = `
      <div class="modal-box" style="max-width:780px;">
        <div class="panel-header">
          <span id="qfq-freshness-title">数据状态</span>
          <span style="margin-left:auto;">
            <button class="btn-sm" onclick="document.getElementById('qfq-freshness-modal').style.display='none'">✕ 关闭</button>
          </span>
        </div>
        <div id="qfq-freshness-body" style="padding:14px 18px;line-height:1.7;"></div>
      </div>
    `;
    document.body.appendChild(modal);
  }
  document.getElementById('qfq-freshness-title').textContent = title;
  document.getElementById('qfq-freshness-body').innerHTML = `
    <div style="margin-bottom:14px;">
      <div style="font-size:12px;color:var(--text3);margin-bottom:6px;">── 任务状态 ──</div>
      <div style="font-family:monospace;font-size:12px;">${taskHtml}</div>
    </div>
    <div style="margin-bottom:14px;">
      <div style="font-size:12px;color:var(--text3);margin-bottom:6px;">── 数据库 ──</div>
      <div style="font-family:monospace;font-size:12px;">${dbHtml}</div>
    </div>
    <div>
      <div style="font-size:12px;color:var(--text3);margin-bottom:6px;">── 新鲜度分布 ──</div>
      ${freshHtml}
    </div>
  `;
  modal.style.display = 'flex';
}

function _showQfqProgress() {
  const panel = document.getElementById('qfq-progress-panel');
  if (panel) panel.style.display = '';
}

export function hideQfqProgress() {
  const panel = document.getElementById('qfq-progress-panel');
  if (panel) panel.style.display = 'none';
}

function _renderQfqProgress(s) {
  const bar = document.getElementById('qfq-progress-bar');
  const txt = document.getElementById('qfq-progress-text');
  const badge = document.getElementById('qfq-status-badge');
  const dateRange = document.getElementById('qfq-date-range');
  const modeTag = document.getElementById('qfq-mode-tag');
  const pauseBtn = document.getElementById('qfq-pause-btn');
  if (!bar || !txt) return;
  const pct = s.total > 0 ? (s.done / s.total) * 100 : 0;
  bar.style.width = pct.toFixed(1) + '%';
  bar.style.background = s.failed > 0
    ? 'linear-gradient(90deg,#4a90e2,#e2a04a)'
    : 'linear-gradient(90deg,#4a90e2,#27c281)';
  let statusKey, statusLabel;
  if (s.running) {
    statusKey = s.cancel ? 'pausing' : 'running';
    statusLabel = s.cancel ? '暂停中…' : '运行中';
  } else if (s.cancelled) {
    statusKey = 'paused'; statusLabel = '已暂停';
  } else if (s.finished_at) {
    statusKey = 'done'; statusLabel = '已完成';
  } else {
    statusKey = 'idle'; statusLabel = '空闲';
  }
  if (badge) {
    badge.textContent = statusLabel;
    badge.dataset.state = statusKey;
    badge.style.background = {running:'var(--accent)',pausing:'#d29922',paused:'#d29922',done:'#27c281',idle:'var(--text3)'}[statusKey] || 'var(--accent)';
  }
  if (pauseBtn) { pauseBtn.disabled = !s.running || !!s.cancel; pauseBtn.textContent = s.cancel ? '⏸ 暂停中…' : '⏸ 暂停'; }
  if (dateRange) {
    const fmtDs = ds => { if (!ds) return '?'; if (ds.includes('-')) return ds; return `${ds.slice(0,4)}-${ds.slice(4,6)}-${ds.slice(6,8)}`; };
    const sDate = s.start_date || (s.running ? '未设置' : null);
    const eDate = s.end_date   || (s.running ? '未设置' : null);
    dateRange.textContent = sDate && eDate ? `${fmtDs(sDate)} ~ ${fmtDs(eDate)}` : '— ~ —';
  }
  if (modeTag) {
    const m = s.mode || (s.running ? '运行中' : '');
    modeTag.textContent = m ? `模式: ${m}` : '';
  }
  const eta = _qfqEta(s);
  const parts = [];
  parts.push(`<b style="color:var(--text);">${s.done}</b>/<b>${s.total}</b>`);
  parts.push(`<b style="color:var(--text);">${pct.toFixed(1)}%</b>`);
  parts.push(`<span style="color:#27c81f;">成功 ${s.ok}</span>`);
  if (s.skipped > 0) parts.push(`<span style="color:#d29922;">跳过 ${s.skipped}</span>`);
  if (s.failed  > 0) parts.push(`<span style="color:#ef4444;">失败 ${s.failed}</span>`);
  if (s.current)     parts.push(`当前 <code>${s.current}</code>`);
  if (eta)           parts.push(`<span style="color:var(--text3);">ETA ${eta}</span>`);
  txt.innerHTML = parts.join(' · ');
}

export async function pauseQfqData() {
  if (!confirm('暂停后当前 symbol 完成才会停止；已写入的数据保留，再点"⟳ 刷新数据"可断点续跑。确认暂停？')) return;
  try {
    const r = await fetch('/api/qfq/cancel', {method: 'POST'});
    if (!r.ok && r.status !== 409) {
      const data = await r.json().catch(() => ({}));
      alert('暂停失败：' + (data.error || r.status));
    }
  } catch (e) {
    alert('请求失败：' + e.message);
  }
}

function _qfqEta(s) {
  if (!s.running || !s.started_at || s.done <= 0) return '';
  const startedMs = Date.parse(s.started_at);
  if (isNaN(startedMs)) return '';
  const elapsed = (Date.now() - startedMs) / 1000;
  const rate = s.done / elapsed;
  if (rate <= 0) return '';
  const remain = (s.total - s.done) / rate;
  if (remain < 60) return `${Math.round(remain)}s`;
  return `${Math.floor(remain / 60)}m${Math.round(remain % 60)}s`;
}

function _startQfqPolling() {
  if (_qfqPollTimer) return;
  const tick = async () => {
    try {
      const r = await fetch('/api/qfq/status');
      const s = await r.json();
      _renderQfqProgress(s);
      if (!s.running) {
        clearInterval(_qfqPollTimer);
        _qfqPollTimer = null;
      }
    } catch (e) { /* ignore */ }
  };
  tick();
  _qfqPollTimer = setInterval(tick, 2000);
}

export async function runBacktest(strategyId) {
  const startEl = document.getElementById('backtest-start');
  const endEl = document.getElementById('backtest-end');
  const resultEl = document.getElementById('backtest-result');
  const start = (startEl.value || '').replace(/-/g, '');
  const end = (endEl.value || '').replace(/-/g, '');
  if (!start || !end) { alert('请选择日期范围'); return; }
  resultEl.innerHTML = '<div style="color:var(--text3);">回测中...</div>';
  try {
    const res = await fetch(`/api/strategies/${strategyId}/backtest`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ start_date: start, end_date: end })
    });
    const j = await res.json();
    if (j.code !== 0) throw new Error(j.msg || '失败');
    const summary = j.data.summary || {};
    const acc = summary.account || {};
    const stats = summary.stats || {};
    const ret = acc.return_pct || 0;
    const retCls = ret >= 0 ? 'up' : 'down';
    resultEl.innerHTML = `
      <div style="padding:12px;background:var(--bg);border-radius:8px;">
        <div style="display:flex;gap:16px;flex-wrap:wrap;margin-bottom:8px;">
          <span>初始资金 <b>¥${fmt(acc.init_cash, 0)}</b></span>
          <span>最终权益 <b>¥${fmt(acc.total_value)}</b></span>
          <span>累计收益 <b class="${retCls}">${ret >= 0 ? '+' : ''}${ret.toFixed(2)}%</b></span>
        </div>
        <div style="display:flex;gap:16px;flex-wrap:wrap;">
          <span>交易次数 <b>${stats.n_trades || 0}</b></span>
          <span>已平仓 <b>${stats.closed || 0}</b> 笔</span>
          <span>胜率 <b>${((stats.win_rate || 0) * 100).toFixed(1)}%</b></span>
          <span>盈利 <b class="up">${stats.wins || 0}</b> 笔，亏损 <b class="down">${stats.losses || 0}</b> 笔</span>
        </div>
      </div>
    `;
  } catch (e) {
    resultEl.innerHTML = `<div style="color:var(--down);">回测失败: ${e.message}</div>`;
  }
}

export function openBacktestModal(strategyId, strategyName) {
  _btStrategyId = strategyId;
  const modal = document.getElementById('backtest-modal');
  document.getElementById('backtest-modal-title').textContent = `📊 策略历史回测 — ${strategyName || ''}`;
  document.getElementById('bt-result').innerHTML =
    '<div style="text-align:center;color:var(--text3);padding:30px;">请设置参数后点击「开始回测」</div>';
  modal.style.display = 'flex';
  _btMode = 'snapshot';
  document.getElementById('bt-mode-snapshot')?.classList.add('active');
  document.getElementById('bt-mode-kline')?.classList.remove('active');
  _initBtCalendar();
  _updateBtDateHint();
  const holdEl = document.getElementById('bt-hold-days');
  if (holdEl) holdEl.onchange = () => _ensureBtSelectedDateHasFuture(true);
  const fetchBtn = document.getElementById('bt-fetch-selected-btn');
  if (fetchBtn) fetchBtn.disabled = false;
  setTimeout(() => {
    document.addEventListener('click', _closeBtCalOnOutside, { capture: true });
  }, 0);
}

export function closeBacktestModal() {
  document.getElementById('backtest-modal').style.display = 'none';
  document.getElementById('bt-cal-popover').style.display = 'none';
  document.removeEventListener('click', _closeBtCalOnOutside, { capture: true });
  _btStrategyId = null;
}

export function downloadBacktestSnapshot(fmt = 'csv') {
  if (_btMode === 'kline') {
    showToast('K 线模式数据量太大（每次 ~5000×N 天），暂不提供导出', 'error');
    return;
  }
  const rec = document.getElementById('bt-rec-date').value;
  const hold = parseInt(document.getElementById('bt-hold-days').value, 10);
  if (!rec) { showToast('请先选择基准日', 'error'); return; }
  const recCompact = rec.replace(/-/g, '');
  const url = `/api/snapshots/download?rec_date=${recCompact}&hold_days=${hold}&format=${fmt}`;
  const a = document.createElement('a');
  a.href = url; a.download = `snapshot_${recCompact}_${hold}d.${fmt}`;
  document.body.appendChild(a); a.click(); document.body.removeChild(a);
  showToast(`已导出 ${fmt.toUpperCase()}（仅 DB 已有数据）`, '');
}

export function fetchSelectedDateSnapshot() {
  const rec = document.getElementById('bt-rec-date').value;
  if (!rec) { showToast('请先选择日期', 'error'); return; }
  const recCompact = rec.replace(/-/g, '');
  const today = _todayCompact();
  if (recCompact !== today) {
    showToast(`只能拉取今日 (${today.slice(0,4)}-${today.slice(4,6)}-${today.slice(6,8)}) 的快照；历史日期上游 API 拿不到`, 'error');
    return;
  }
  if (!confirm(`拉取今日全 A 行情并写入 daily_snapshot？`)) return;
  showToast('正在拉取...', '');
  fetch('/api/admin/save_snapshot', { method: 'POST' })
    .then(r => r.json())
    .then(j => {
      if (j.code !== 0) throw new Error(j.msg || '拉取失败');
      _btCalAvailable.add(recCompact);
      _renderBtCalendar();
      _updateBtTriggerLabel();
      _updateBtDateHint();
      const d = j.data;
      showToast(`✅ 已写入 ${d.date}，${d.rows} 只，日历已刷新`, 'success');
    })
    .catch(e => showToast('拉取失败：' + e.message, 'error'));
}

export function switchBtMode(mode) {
  if (_btMode === mode) return;
  _btMode = mode;
  document.getElementById('bt-mode-snapshot')?.classList.toggle('active', mode === 'snapshot');
  document.getElementById('bt-mode-kline')?.classList.toggle('active', mode === 'kline');
  _initBtCalendar();
  _updateBtDateHint();
  const fetchBtn = document.getElementById('bt-fetch-selected-btn');
  if (fetchBtn) {
    fetchBtn.disabled = (mode === 'kline');
    fetchBtn.title = mode === 'kline'
      ? 'K 线模式不需要拉取，qfq_daily 已有 20 年数据'
      : '拉取当前选中的日期并写入 daily_snapshot（⚠ 仅今日有效）';
  }
}

function _todayCompact() {
  const d = new Date();
  return `${d.getFullYear()}${String(d.getMonth()+1).padStart(2,'0')}${String(d.getDate()).padStart(2,'0')}`;
}

function _btHoldDays() {
  const n = parseInt(document.getElementById('bt-hold-days')?.value || '3', 10);
  return Number.isFinite(n) && n > 0 ? n : 3;
}

function _pickBtDefaultDate(dates, holdDays = _btHoldDays()) {
  const sorted = [...dates].filter(Boolean).sort();
  if (!sorted.length) return _todayCompact();
  const idx = Math.max(0, sorted.length - holdDays - 1);
  return sorted[idx] || sorted[0];
}

function _btFutureDates(compact, limit = _btHoldDays()) {
  const sorted = [..._btCalAvailable].filter(Boolean).sort();
  return sorted.filter(d => d > compact).slice(0, limit);
}

function _ensureBtSelectedDateHasFuture(updateHint = true) {
  if (!_btCalAvailable.size) return;
  const hold = _btHoldDays();
  const current = (_btCalSelected || document.getElementById('bt-rec-date')?.value || '').replace(/-/g, '');
  const future = current ? _btFutureDates(current, hold) : [];
  if (!current || future.length < hold) {
    _btCalSelect(_pickBtDefaultDate(_btCalAvailable, hold), true);
    return;
  }
  if (updateHint) _updateBtDateHint();
}

function _writeBtDateInput(compact) {
  const el = document.getElementById('bt-rec-date');
  if (el) el.value = compact ? `${compact.slice(0,4)}-${compact.slice(4,6)}-${compact.slice(6,8)}` : '';
}

function _updateBtTriggerLabel() {
  const lab = document.getElementById('bt-date-trigger-label');
  const trig = document.getElementById('bt-date-trigger');
  if (!lab || !trig) return;
  if (!_btCalSelected) { lab.textContent = '选择基准日...'; trig.classList.remove('has-value'); return; }
  const c = _btCalSelected;
  const disp = `${c.slice(0,4)}-${c.slice(4,6)}-${c.slice(6,8)}`;
  const has = _btCalAvailable.has(_btCalSelected);
  lab.innerHTML = `${disp}${has ? '' : ' <span style="color:#d29922;font-size:10px;">（无快照）</span>'}`;
  trig.classList.add('has-value');
}

export function openBtDatePopover(ev) {
  ev.stopPropagation();
  const pop = document.getElementById('bt-cal-popover');
  const trig = document.getElementById('bt-date-trigger');
  if (!pop || !trig) return;
  if (pop.style.display === 'flex') { pop.style.display = 'none'; return; }
  const r = trig.getBoundingClientRect();
  pop.style.left = r.left + 'px';
  pop.style.top  = (r.bottom + 4) + 'px';
  pop.style.display = 'flex';
  _renderBtCalendar();
}

export function btCalPrev() {
  _btCalMonth--;
  if (_btCalMonth < 1) { _btCalMonth = 12; _btCalYear--; }
  _renderBtCalendar();
}

export function btCalNext() {
  _btCalMonth++;
  if (_btCalMonth > 12) { _btCalMonth = 1; _btCalYear++; }
  _renderBtCalendar();
}

export function btCalJumpToFirst() {
  const dates = [..._btCalAvailable].sort();
  if (!dates.length) { showToast('没有可用日期', 'error'); return; }
  const latest = dates[dates.length - 1];
  _btCalYear = parseInt(latest.slice(0,4), 10);
  _btCalMonth = parseInt(latest.slice(4,6), 10);
  _renderBtCalendar();
  _btCalSelect(latest, true);
}

function _renderBtCalendar() {
  const titleEl = document.getElementById('bt-cal-title');
  if (titleEl) titleEl.textContent = `${_btCalYear} 年 ${String(_btCalMonth).padStart(2,'0')} 月`;
  const grid = document.getElementById('bt-cal-grid');
  if (!grid) return;
  const first = new Date(_btCalYear, _btCalMonth - 1, 1);
  const firstDow = (first.getDay() + 6) % 7;
  const daysInMonth = new Date(_btCalYear, _btCalMonth, 0).getDate();
  const prevMonthDays = new Date(_btCalYear, _btCalMonth - 1, 0).getDate();
  const cells = [];
  for (let i = firstDow - 1; i >= 0; i--) cells.push(_btCalCell(_btCalYear, _btCalMonth - 1, prevMonthDays - i, true));
  for (let d = 1; d <= daysInMonth; d++) cells.push(_btCalCell(_btCalYear, _btCalMonth, d, false));
  let nxt = 1;
  while (cells.length < 42) { cells.push(_btCalCell(_btCalYear, _btCalMonth + 1, nxt, true)); nxt++; }
  grid.innerHTML = cells.join('');
  const fetchBtn = document.getElementById('bt-cal-fetch-today');
  if (fetchBtn) {
    const today = _todayCompact();
    const todayInView = (today.slice(0,4) == _btCalYear && today.slice(4,6) == String(_btCalMonth).padStart(2,'0'));
    const todayHas = _btCalAvailable.has(today);
    fetchBtn.style.display = (todayInView && !todayHas) ? '' : 'none';
  }
}

function _btCalCell(y, m, d, isOtherMonth) {
  if (m < 1) { m = 12; y--; }
  if (m > 12) { m = 1; y++; }
  const compact = `${y}${String(m).padStart(2,'0')}${String(d).padStart(2,'0')}`;
  const has = _btCalAvailable.has(compact);
  const sel = compact === _btCalSelected;
  const today = compact === _todayCompact();
  const cls = ['bt-cal-day'];
  if (isOtherMonth) cls.push('bt-cal-day-other-month');
  if (has) cls.push('bt-cal-day-available');
  if (today) cls.push('bt-cal-day-today');
  if (sel) cls.push('bt-cal-day-selected');
  return `<div class="${cls.join(' ')}" onclick="_btCalSelect('${compact}')" title="${has ? '点击选为基准日' : '该日无快照（仍可选）'}">${d}</div>`;
}

export function _btCalSelect(compact, fromJump = false) {
  _btCalSelected = compact;
  _writeBtDateInput(compact);
  _updateBtTriggerLabel();
  const pop = document.getElementById('bt-cal-popover');
  if (pop && !fromJump) pop.style.display = 'none';
  const y = parseInt(compact.slice(0,4), 10);
  const m = parseInt(compact.slice(4,6), 10);
  if (y !== _btCalYear || m !== _btCalMonth) { _btCalYear = y; _btCalMonth = m; }
  _renderBtCalendar();
  _updateBtDateHint();
}

function _closeBtCalOnOutside(e) {
  const pop = document.getElementById('bt-cal-popover');
  const trig = document.getElementById('bt-date-trigger');
  if (!pop || pop.style.display === 'none') return;
  if (pop.contains(e.target) || trig?.contains(e.target)) return;
  pop.style.display = 'none';
}

function _initBtCalendar() {
  fetch(`/api/dates?limit=5000&source=${_btMode}`)
    .then(r => r.json())
    .then(j => {
      _btCalAvailable = new Set(j.data || []);
      const dates = [..._btCalAvailable].sort();
      _btCalSelected = _pickBtDefaultDate(dates);
      _writeBtDateInput(_btCalSelected);
      _updateBtTriggerLabel();
      const y = parseInt(_btCalSelected.slice(0, 4), 10);
      const m = parseInt(_btCalSelected.slice(4, 6), 10);
      _btCalYear = y; _btCalMonth = m;
      _renderBtCalendar();
    })
    .catch(e => {
      console.error('加载可用日期失败:', e);
      const t = new Date();
      _btCalYear = t.getFullYear(); _btCalMonth = t.getMonth() + 1;
      _btCalSelected = _todayCompact();
      _writeBtDateInput(_btCalSelected);
      _updateBtTriggerLabel();
      _renderBtCalendar();
    });
}

function _updateBtDateHint() {
  const el = document.getElementById('bt-rec-date-hint');
  if (!el) return;
  const rec = document.getElementById('bt-rec-date').value;
  const hold = parseInt(document.getElementById('bt-hold-days').value, 10);
  if (!rec) { el.textContent = ''; return; }
  const recCompact = rec.replace(/-/g, '');
  const fmtDs = ds => ds ? `${ds.slice(0,4)}-${ds.slice(4,6)}-${ds.slice(6,8)}` : '?';
  fetch(`/api/dates?start=${recCompact}&limit=${hold}&source=${_btMode}`)
    .then(r => r.json())
    .then(j => {
      const dates = (j.data || []);
      if (dates.length === 0) {
        el.innerHTML = `<span style="color:#ef4444;">⚠ ${rec} 之后没有${_btMode === 'kline' ? 'K 线' : '行情快照'}</span>`;
      } else if (dates.length < hold) {
        el.innerHTML = `<span style="color:#d29922;">⚠ ${rec} 之后只有 ${dates.length} 个交易日（你要 ${hold} 个，会用所有可用）</span>`;
      } else {
        el.innerHTML = `<span style="color:#27c81f;">✓ ${rec} 起 ${hold} 个交易日齐全：${fmtDs(dates[0])} ~ ${fmtDs(dates[dates.length-1])}</span>`;
      }
    })
    .catch(() => { el.textContent = ''; });
}

export async function runHistoricalBacktest() {
  if (!_btStrategyId) { showToast('请先从策略列表选择策略', 'error'); return; }
  const recDate = document.getElementById('bt-rec-date').value;
  const holdDays = parseInt(document.getElementById('bt-hold-days').value, 10);
  const topK     = parseInt(document.getElementById('bt-top-k').value, 10);
  if (!recDate) { showToast('请选择基准日', 'error'); return; }
  if (!holdDays || holdDays < 1) { showToast('持仓天数须 >= 1', 'error'); return; }
  if (!topK || topK < 1) { showToast('Top K 须 >= 1', 'error'); return; }

  const endpoint = _btMode === 'kline'
    ? `/api/strategies/${_btStrategyId}/backtest-kline`
    : `/api/strategies/${_btStrategyId}/historical-backtest`;

  const btn = document.getElementById('bt-run-btn');
  const resultEl = document.getElementById('bt-result');
  btn.disabled = true; btn.textContent = '⏳ 回测中...';
  resultEl.innerHTML = '<div style="text-align:center;color:var(--text3);padding:20px;">回测中，请稍候...</div>';

  try {
    const res = await fetch(endpoint, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ rec_date: recDate, hold_days: holdDays, top_k: topK })
    });
    const j = await res.json();
    if (j.code !== 0) throw new Error(j.msg || '回测失败');
    renderBacktestResult(j.data);
  } catch (e) {
    resultEl.innerHTML = `<div style="color:var(--down);text-align:center;padding:20px;">回测失败: ${e.message}</div>`;
  } finally {
    btn.disabled = false; btn.textContent = '▶ 开始回测';
  }
}

export function renderBacktestResult(d) {
  const resultEl = document.getElementById('bt-result');
  if (!d || !d.recommendations || d.recommendations.length === 0) {
    resultEl.innerHTML = '<div style="text-align:center;color:var(--text3);padding:20px;">无推荐结果</div>';
    return;
  }
  let warnHtml = '';
  if (d.coverage && d.incomplete_dates && d.incomplete_dates.length) {
    const lines = d.coverage.filter(c => c.incomplete).map(c =>
      `${c.date}: ${c.n_have}/${c.base} (${(c.ratio*100).toFixed(1)}%)`).join('；');
    const dates = JSON.stringify(d.incomplete_dates);
    warnHtml = `
      <div id="bt-warn-box" style="background:#fef3c7;border:1px solid #f59e0b;border-radius:6px;padding:10px;margin-bottom:12px;font-size:12px;">
        <div style="color:#92400e;margin-bottom:6px;">
          ⚠ 检测到未来日期 K 线数据不完整：${lines}。涨幅与命中率仅在已存在数据的样本上计算，可能严重失真。
        </div>
        <button class="btn-sm" id="bt-fill-btn" onclick='backtestFillIncomplete(${dates})'>立即补全</button>
        <span id="bt-fill-status" style="margin-left:10px;color:#92400e;"></span>
      </div>`;
  }
  const summaryHtml = d.summary.map(s => {
    const hitCls = s.hit_rate >= 0.5 ? 'up' : (s.hit_rate > 0 ? '' : 'down');
    const cumCls = s.cum_pct >= 0 ? 'up' : 'down';
    return `
      <div class="bt-summary-card">
        <div class="lbl">T+${s.hold_day} · ${s.date.slice(0,4)}-${s.date.slice(4,6)}-${s.date.slice(6,8)}</div>
        <div class="val ${hitCls}">${(s.hit_rate * 100).toFixed(1)}%</div>
        <div class="lbl">命中 ${s.n_hit}/${s.n}</div>
        <div class="lbl" style="margin-top:4px;">等权组合 <span class="${cumCls}" style="font-weight:bold;">${s.cum_pct >= 0 ? '+' : ''}${s.cum_pct.toFixed(2)}%</span></div>
      </div>`;
  }).join('');
  const dayHeaders = d.trading_days.map((dt, i) => {
    const disp = `${dt.slice(0,4)}-${dt.slice(4,6)}-${dt.slice(6,8)}`;
    return `<th class="num">T+${i+1}<br><span style="font-weight:normal;font-size:10px;color:var(--text3);">${disp}</span></th>`;
  }).join('');
  const rowsHtml = d.recommendations.map((r, idx) => {
    const cells = r.actual.map(a => {
      if (a.pct == null) return '<td class="num" style="color:var(--text3);">—</td>';
      const cls = a.pct > 0 ? 'up' : (a.pct < 0 ? 'down' : '');
      const sign = a.pct > 0 ? '+' : '';
      return `<td class="num ${cls}">${sign}${a.pct.toFixed(2)}%</td>`;
    }).join('');
    return `<tr>
      <td>${idx + 1}</td>
      <td><code>${r.symbol}</code></td>
      <td>${r.name || ''}</td>
      <td class="num">${r.score.toFixed(2)}</td>
      <td class="num">${fmt(r.base_price)}</td>
      ${cells}
    </tr>`;
  }).join('');
  resultEl.innerHTML = `
    ${warnHtml}
    <div style="margin-bottom:14px;">
      <div style="font-size:12px;color:var(--text3);margin-bottom:6px;">📅 每日汇总（基准日 ${d.rec_date} → 持仓 ${d.hold_days} 日）</div>
      <div style="display:flex;flex-wrap:wrap;gap:6px;">${summaryHtml}</div>
    </div>
    <div>
      <div style="font-size:12px;color:var(--text3);margin-bottom:6px;">🎯 Top ${d.top_k} 推荐股表现</div>
      <div class="table-wrap" style="border:1px solid var(--border);border-radius:6px;max-height:380px;overflow-y:auto;">
        <table class="data-table" style="width:100%;font-size:12px;">
          <thead>
            <tr><th>#</th><th>代码</th><th>名称</th><th class="num">得分</th><th class="num">基准价</th>${dayHeaders}</tr>
          </thead>
          <tbody>${rowsHtml}</tbody>
        </table>
      </div>
    </div>
    <div style="margin-top:8px;font-size:11px;color:var(--text3);">
      数据来源：${d.data_source || 'daily_snapshot（基准日全量行情 + 之后 N 个交易日真实收盘价）'}。红色 = 上涨，绿色 = 下跌（A股惯例）。
    </div>
  `;
}

export async function backtestFillIncomplete(dates) {
  if (!Array.isArray(dates) || !dates.length) return;
  const btn = document.getElementById('bt-fill-btn');
  const statusEl = document.getElementById('bt-fill-status');
  if (btn) { btn.disabled = true; btn.textContent = '补全中...'; }
  const sorted = [...dates].sort();
  const startDate = sorted[0];
  const endDate = sorted[sorted.length - 1];
  try {
    const res = await fetch('/api/qfq/refresh', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ mode: 'backfill', start_date: startDate, end_date: endDate })
    });
    const j = await res.json();
    if (j.started) {
      statusEl.textContent = `已启动后台补全（${j.total} 只），可在「⚙ 管理」查看进度，结束后请重新回测。`;
      const poll = setInterval(async () => {
        const s = await fetch('/api/qfq/status').then(r => r.json());
        if (!s.running) {
          clearInterval(poll);
          statusEl.innerHTML = `补全完成（ok=${s.ok} skipped=${s.skipped} failed=${s.failed}）。<a href="javascript:runHistoricalBacktest()" style="color:#1d4ed8;">重新回测</a>`;
          if (btn) { btn.style.display = 'none'; }
        } else {
          statusEl.textContent = `补全中 ${s.done}/${s.total}（ok=${s.ok} fail=${s.failed}）...`;
        }
      }, 2000);
    } else if (j.noop) {
      statusEl.textContent = j.msg || '已最新，无需补全';
      if (btn) btn.disabled = false;
    } else {
      statusEl.textContent = '启动失败：' + (j.error || JSON.stringify(j));
      if (btn) btn.disabled = false;
    }
  } catch (e) {
    statusEl.textContent = '补全失败：' + e.message;
    if (btn) { btn.disabled = false; btn.textContent = '立即补全'; }
  }
}

export function fetchTodaySnapshot() {
  if (!confirm('立即拉取今日全 A 行情并写入 daily_snapshot？\n完成后该日将作为"有快照"日期显示在日历上。')) return;
  showToast('正在拉取...', '');
  fetch('/api/admin/save_snapshot', { method: 'POST' })
    .then(r => r.json())
    .then(j => {
      if (j.code !== 0) throw new Error(j.msg || '拉取失败');
      const today = _todayCompact();
      _btCalAvailable.add(today);
      _renderBtCalendar();
      _updateBtTriggerLabel();
      const d = j.data;
      showToast(`✅ 已写入 ${d.date}，${d.rows} 只`, 'success');
    })
    .catch(e => showToast('拉取失败：' + e.message, 'error'));
}

export function getLastMonthDate() {
  const d = new Date();
  d.setMonth(d.getMonth() - 1);
  return d.toISOString().slice(0, 10).replace(/-/g, '');
}

export function getTodayDate() {
  return new Date().toISOString().slice(0, 10).replace(/-/g, '');
}

// Auto-restore QFQ progress on page load
(async function _qfqAutoRestore() {
  try {
    const r = await fetch('/api/qfq/status');
    const s = await r.json();
    if (s.running) { _showQfqProgress(); _startQfqPolling(); }
  } catch (e) { /* ignore */ }
})();
