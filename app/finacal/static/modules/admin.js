'use strict';
import { State } from './state.js';
import { apiGet, apiPost, apiDelete } from './api.js';
import { fmt, colorClass, pctStr, showToast } from './utils.js';
import { loadAlertLog, loadQuotes, loadKlineBatch } from './data.js';
import { renderQuoteTable } from './market.js';
import { loadIndices } from './data.js';
import { renderIndexBar } from './market.js';
import { loadWatchlistStocks, loadAllAStocksIfNeeded, loadEmWatchStocks } from './data.js';
import { now } from './utils.js';
import { renderWatchSparkline } from './market.js';

export function renderAlertLog() {
  const tbody = document.getElementById('alert-tbody');
  const data = State.alertLog || [];
  if (!data.length) {
    tbody.innerHTML = '<tr><td colspan="6" style="text-align:center;color:var(--text3);padding:16px">暂无告警记录</td></tr>';
    return;
  }
  tbody.innerHTML = data.map(a => {
    const cls = a.alert_type === 'up' ? 'up' : 'down';
    const label = a.alert_type === 'up' ? '▲ 上涨' : '▼ 下跌';
    const sentBadge = a.sent
      ? '<span class="badge-online">已发送</span>'
      : '<span class="badge-offline">发送失败</span>';
    return `<tr>
      <td style="color:var(--text2);font-size:12px">${a.created_at || ''}</td>
      <td>${a.name}<code style="font-size:11px;color:var(--text3);margin-left:5px">${a.symbol}</code></td>
      <td><span class="signal-badge signal-${a.alert_type === 'up' ? 'buy' : 'sell'}">${label}</span></td>
      <td class="num ${cls}">${fmt(a.price)}</td>
      <td class="num ${cls}">${pctStr(a.change_pct)}</td>
      <td>${sentBadge}</td>
    </tr>`;
  }).join('');
}

export async function saveAlertConfig(e) {
  e.preventDefault();
  try {
    await apiPost('/api/admin/config', {
      alert_up_pct: parseFloat(document.getElementById('cfg-up').value),
      alert_down_pct: parseFloat(document.getElementById('cfg-down').value),
      alert_cooldown_min: parseInt(document.getElementById('cfg-cooldown').value),
    });
    showToast('告警配置已保存', 'success');
  } catch (err) {
    showToast(err.message, 'error');
  }
}

export async function saveEmailConfig(e) {
  e.preventDefault();
  try {
    await apiPost('/api/admin/config', {
      smtp_host: document.getElementById('cfg-smtp-host').value,
      smtp_port: parseInt(document.getElementById('cfg-smtp-port').value),
      smtp_user: document.getElementById('cfg-smtp-user').value,
      smtp_pass: document.getElementById('cfg-smtp-pass').value,
      email: document.getElementById('cfg-email').value,
    });
    showToast('邮件配置已保存', 'success');
  } catch (err) {
    showToast(err.message, 'error');
  }
}

export async function refreshAlertLog() {
  await loadAlertLog();
  renderAlertLog();
  showToast('已刷新告警日志');
}

export async function manualRefresh() {
  if (State.currentMarket === 'A股') {
    if (State.aStockScope === 'watchlist') {
      await loadWatchlistStocks();
      await loadQuotes('A股', { scope: 'watchlist' });
    } else if (State.aStockScope === 'emwatch') {
      await loadEmWatchStocks();
      await loadQuotes('A股', { scope: 'emwatch', page: State.aStockPage, pageSize: State.aStockPageSize });
    } else {
      await loadAllAStocksIfNeeded();
      await loadQuotes('A股', { scope: 'all', page: State.aStockPage, pageSize: State.aStockPageSize });
    }
  } else {
    await loadQuotes(State.currentMarket);
  }
  renderQuoteTable();
  await loadIndices();
  renderIndexBar();
  showToast('已手动刷新行情');
}

export async function saveTodaySnapshot() {
  if (!confirm('将拉取全 A 股（约 5500 只）实时行情并写入 daily_snapshot 表。\n完成后即可在「策略 → 回测」里选今日为基准日。是否继续？')) return;
  const btn = event?.target;
  if (btn) { btn.disabled = true; btn.textContent = '⏳ 拉取中...'; }
  showToast('正在拉取全 A 行情并保存到 daily_snapshot…', '');
  try {
    const r = await fetch('/api/admin/save_snapshot', { method: 'POST' });
    const j = await r.json();
    if (j.code !== 0) throw new Error(j.msg || '保存失败');
    const d = j.data;
    const fmtDs = ds => `${ds.slice(0,4)}-${ds.slice(4,6)}-${ds.slice(6,8)}`;
    showToast(`✅ 已写入 daily_snapshot: ${fmtDs(d.date)}，${d.rows} 只 / ${d.sectors} 个板块`, 'success');
  } catch (e) {
    showToast('保存失败：' + e.message, 'error');
  } finally {
    if (btn) { btn.disabled = false; btn.textContent = '💾 保存今日快照到 DB'; }
  }
}

export function backupDb() {
  showToast('数据库备份功能开发中');
}

export function isTradeTime() {
  const d = new Date();
  if (d.getDay() === 0 || d.getDay() === 6) return false;
  const t = d.getHours() * 100 + d.getMinutes();
  return (t >= 930 && t <= 1130) || (t >= 1300 && t <= 1500);
}

export function startPolling(updateBackendStatus) {
  const dot = document.getElementById('status-dot');
  dot.classList.add('live');

  const tick = async () => {
    if (State.currentView === 'market') {
      if (State.currentMarket === 'A股') {
        if (State.aStockScope === 'watchlist') {
          await loadWatchlistStocks();
          await loadQuotes('A股', { scope: 'watchlist' });
        } else if (State.aStockScope === 'emwatch') {
          await loadQuotes('A股', { scope: 'emwatch', page: State.aStockPage, pageSize: State.aStockPageSize });
        } else {
          await loadQuotes('A股', { scope: 'all', page: State.aStockPage, pageSize: State.aStockPageSize });
        }
      } else {
        await loadQuotes(State.currentMarket);
      }
      renderQuoteTable();
      await loadIndices();
      renderIndexBar();
    }
    State.pollCount++;
    document.getElementById('status-text').textContent = `更新 ${State.pollCount} 次 ${now()}`;
    updateBackendStatus();
    if (State.pollCount % 10 === 1) refreshApiStats();
    const interval = isTradeTime() ? 5000 : 30000;
    State.pollTimer = setTimeout(tick, interval);
  };
  State.pollTimer = setTimeout(tick, 2000);
  setTimeout(refreshApiStats, 3000);
}

export async function refreshApiStats() {
  try {
    const data = await apiGet('/api/stats');
    const el = document.getElementById('api-stats');
    if (!el) return;
    const failBadge = data.fail_today > 0
      ? ` <span style="color:var(--down)">失败${data.fail_today}</span>` : '';
    const staleHint = data.last_fail_ago !== null && data.last_fail_ago < 120
      ? ' ⚠️缓存数据' : '';
    el.innerHTML = `今日调用 <b>${data.total_today}</b> 次${failBadge} · 近1分钟 <b>${data.per_min}</b> 次${staleHint}`;
    el.title = `今日外部API调用 ${data.total_today} 次（失败 ${data.fail_today}）\n近1分钟 ${data.per_min} 次 / 近5分钟 ${data.per_5min} 次`;
  } catch (e) { /* ignore */ }
}

export async function refreshScheduleStatus() {
  try {
    const r = await fetch('/api/admin/schedule');
    const j = await r.json();
    const s = j.data || {};
    document.getElementById('sched-enabled').checked = !!s.enabled;
    const fmtIso = iso => iso ? iso.replace('T', ' ').slice(0, 19) : '-';
    const statusColor = {
      ok: '#27c81f', fail: '#ef4444',
      skipped_weekend: '#aaa', skipped_holiday: '#aaa', skipped_already_today: '#aaa'
    }[s.last_status] || 'var(--text2)';
    document.getElementById('sched-status').innerHTML = `
      <div>状态: <b style="color:${s.enabled ? '#27c81f' : 'var(--text3)'};">${s.enabled ? '✓ 已启用' : '○ 未启用'}</b></div>
      <div>调度时间: <b>每天 ${String(s.scheduled_hour).padStart(2,'0')}:${String(s.scheduled_minute).padStart(2,'0')}</b>（仅周一至周五）</div>
      <div>下次运行: <b>${fmtIso(s.next_run)}</b></div>
      <div>上次运行: ${fmtIso(s.last_run)}
        <span style="color:${statusColor};">[${s.last_status || '—'}]</span>
        ${s.last_message ? `<span style="color:var(--text3);">· ${s.last_message}</span>` : ''}
        ${s.last_rows ? `<span style="color:var(--text3);">（${s.last_rows} 只）</span>` : ''}
      </div>
    `;
  } catch (e) {
    document.getElementById('sched-status').innerHTML =
      `<span style="color:#ef4444;">加载失败: ${e.message}</span>`;
  }
}

export async function toggleSchedule(enabled) {
  try {
    const r = await fetch('/api/admin/schedule', {
      method: 'POST', headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ enabled })
    });
    const j = await r.json();
    if (j.code !== 0) { showToast('操作失败：' + j.msg, 'error'); return; }
    showToast(enabled ? '✅ 已启用每日自动拉快照' : '已停用', enabled ? 'success' : '');
    refreshScheduleStatus();
  } catch (e) {
    showToast('操作失败：' + e.message, 'error');
  }
}

export async function runScheduleNow() {
  if (!confirm('立即执行一次"每日拉快照"任务？\n（用于测试或临时补拉）')) return;
  showToast('正在执行...', '');
  try {
    await fetch('/api/admin/schedule', {
      method: 'POST', headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ action: 'run_now' })
    });
    showToast('已触发，几秒后刷新状态查看结果', '');
    setTimeout(refreshScheduleStatus, 3000);
  } catch (e) {
    showToast('触发失败：' + e.message, 'error');
  }
}

export async function renderWatchlistView() {
  const tbody = document.getElementById('watchlist-tbody');
  const cnt = document.getElementById('wl-count');
  if (!tbody) return;
  tbody.innerHTML = '<tr data-loading-text><td colspan="8" class="hint-text" style="padding:16px;text-align:center;">加载中…</td></tr>';
  try {
    const list = await apiGet('/api/watchlist');
    if (cnt) cnt.textContent = `共 ${list.length} 只`;
    if (!list.length) {
      tbody.innerHTML = '<tr><td colspan="8" class="hint-text" style="padding:16px;text-align:center;">暂无自选，添加你关注的股票</td></tr>';
      return;
    }

    const markets = [...new Set(list.map(w => w.market))];
    await Promise.all(markets.map(m => {
      if (!State.quotes[m] || !State.quotes[m].length) {
        return m === 'A股' ? loadQuotes(m, { scope: 'watchlist' }) : loadQuotes(m);
      }
      return null;
    }));

    const quoteOf = (w) => {
      const arr = State.quotes[w.market] || [];
      return arr.find(q => q.symbol === w.symbol);
    };

    tbody.innerHTML = list.map(w => {
      const q = quoteOf(w);
      const price = q ? fmt(q.price) : '<span class="hint-text">—</span>';
      const cls = q ? colorClass(q.change_pct) : '';
      const pct = q ? `<span class="${cls}">${pctStr(q.change_pct)}</span>` : '<span class="hint-text">—</span>';
      return `
        <tr data-symbol="${w.symbol}">
          <td><span class="market-badge">${w.market}</span></td>
          <td><code>${w.symbol}</code></td>
          <td><b>${w.name || ''}</b></td>
          <td class="num ${cls}">${price}</td>
          <td class="num">${pct}</td>
          <td><div class="wl-spark" id="wl-spark-${w.symbol}" style="width:120px;height:32px;"></div></td>
          <td>${w.enabled ? '<span class="up">启用</span>' : '<span class="sp-flat">已停</span>'}</td>
          <td><button class="btn-link-danger" onclick="removeWatchItem('${w.symbol}')">移除</button></td>
        </tr>
      `;
    }).join('');

    // 逐行单独打 /api/kline 时 11 只自选要排 2~5 秒（每只一次上游请求）；
    // 先整屏批量取一次写进 klineCache，再逐行画就全是本地缓存。
    try { await loadKlineBatch(list.map(w => w.symbol), 30); } catch (_) { /* 漏的行走单只兜底 */ }
    list.forEach(w => renderWatchSparkline(w));
  } catch (e) {
    tbody.innerHTML = `<tr><td colspan="8" class="hint-text" style="padding:16px;text-align:center;color:var(--down);">加载失败：${e.message}</td></tr>`;
  }
}

export async function addWatchItem() {
  const market = document.getElementById('wl-market').value;
  const symbol = document.getElementById('wl-symbol').value.trim();
  const name = document.getElementById('wl-name').value.trim();
  if (!symbol) { showToast('请先从搜索结果中选择股票', 'error'); return; }
  try {
    const data = await apiPost('/api/watchlist', { symbol, market, name });
    showToast(`已添加：${data.name}（${data.symbol}）`, 'success');
    document.getElementById('wl-symbol').value = '';
    document.getElementById('wl-name').value = '';
    document.getElementById('wl-search').value = '';
    document.getElementById('wl-suggest').style.display = 'none';
    await renderWatchlistView();
  } catch (e) {
    showToast(`添加失败：${e.message}`, 'error');
  }
}

let _wlStockList = [];
let _wlSearchTimer = null;

export async function wlMarketChange() {
  _wlStockList = [];
  document.getElementById('wl-suggest').style.display = 'none';
}

export async function wlSearch(q) {
  clearTimeout(_wlSearchTimer);
  const suggest = document.getElementById('wl-suggest');
  if (!q || q.length < 1) { suggest.style.display = 'none'; return; }
  _wlSearchTimer = setTimeout(async () => {
    const market = document.getElementById('wl-market').value;
    if (!_wlStockList.length) {
      try {
        const d = await apiGet(`/api/stocklist?market=${encodeURIComponent(market)}`);
        _wlStockList = Array.isArray(d) ? d : [];
      } catch (_) { _wlStockList = []; }
    }
    const lower = q.toLowerCase();
    const matches = _wlStockList.filter(s =>
      s.symbol.includes(lower) || (s.name && s.name.includes(q))
    ).slice(0, 8);
    if (!matches.length) { suggest.style.display = 'none'; return; }
    suggest.innerHTML = matches.map(s =>
      `<div class="wl-suggest-item" data-symbol="${s.symbol}" data-name="${s.name || ''}">${s.name || ''} <code>${s.symbol}</code></div>`
    ).join('');
    suggest.style.display = '';
    suggest.querySelectorAll('.wl-suggest-item').forEach(el => {
      el.addEventListener('mousedown', e => {
        e.preventDefault();
        document.getElementById('wl-symbol').value = el.dataset.symbol;
        document.getElementById('wl-name').value = el.dataset.name;
        document.getElementById('wl-search').value = `${el.dataset.name} ${el.dataset.symbol}`;
        suggest.style.display = 'none';
      });
    });
  }, 200);
}



export async function removeWatchItem(symbol) {
  if (!confirm(`确认移除 ${symbol}？`)) return;
  try {
    await apiDelete(`/api/watchlist?symbol=${encodeURIComponent(symbol)}`);
    showToast('已移除', 'success');
    await renderWatchlistView();
  } catch (e) {
    showToast(`移除失败：${e.message}`, 'error');
  }
}

export async function calcSharpe() {
  const symbol = document.getElementById('sharpe-symbol').value.trim();
  if (!symbol) { showToast('请输入股票代码', 'error'); return; }
  const el = document.getElementById('sharpe-result');
  el.innerHTML = '<p class="hint-text">计算中...</p>';
  try {
    const data = await apiGet(`/api/sharpe?symbol=${encodeURIComponent(symbol)}`);
    const sharpeColor = data.sharpe > 2 ? 'var(--down)' : data.sharpe > 1 ? 'var(--accent)' : 'var(--up)';
    const sharpeLabel = data.sharpe > 2 ? '优秀' : data.sharpe > 1 ? '良好' : data.sharpe > 0 ? '一般' : '较差';
    el.innerHTML = `
      <div class="sharpe-card">
        <div class="sharpe-row"><span>股票代码</span><span>${data.symbol}</span></div>
        <div class="sharpe-row"><span>年化夏普比率</span><span style="color:${sharpeColor}">${data.sharpe}（${sharpeLabel}）</span></div>
        <div class="sharpe-row"><span>年化收益率</span><span class="${parseFloat(data.annual_return) >= 0 ? 'up' : 'down'}">${data.annual_return}%</span></div>
        <div class="sharpe-row"><span>年化波动率</span><span>${data.annual_volatility}%</span></div>
        <div class="sharpe-row"><span>计算期</span><span style="color:var(--text3)">${data.period_days} 个交易日</span></div>
      </div>
    `;
  } catch (err) {
    el.innerHTML = `<p class="hint-text">计算失败：${err.message}</p>`;
  }
}
