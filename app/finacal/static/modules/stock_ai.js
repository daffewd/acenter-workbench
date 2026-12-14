/**
 * 个股 AI 复盘面板（K 线详情页右侧浮层）。
 *
 * 数据链路：
 *   GET  /api/em/stock/trades?code=   → 东财账户分析「持仓+交易合并流水」
 *                                       （jywgmix 会话直连，不是读屏 OCR）
 *   GET  /api/em/stock/ai?code=       → 当天缓存的分析文本
 *   POST /api/em/stock/ai             → 真跑 LLM（同票同日 6h 缓存，force 可绕过）
 *
 * 打开时机：详情页顶栏「AI 复盘」按钮；标的切换靠 nav.js 派发的 'stock-detail' 事件
 * （用事件而不是 import，避免 nav ⇄ stock_ai 循环依赖）。
 */

import { apiGet, apiPost } from './api.js';

let _cur = null;          // {symbol, name}
let _trades = null;       // 交易画像缓存
let _seq = 0;             // 请求序号：切票时丢弃过期响应
let _busy = false;

const PANEL = () => document.getElementById('stock-ai-panel');
const BUTTON = () => document.getElementById('stock-ai-btn');

/** 面板开/关时让 #chart-panel 让出右侧宽度，并 resize 图表。
 *  纯浮层会把 K 线右半段（含最新价、时间轴末端）盖住，肉眼看着像图表被截断。 */
function _holdSpace(on) {
  const cp = document.getElementById('chart-panel');
  if (cp) cp.classList.toggle('sa-open', !!on);
  const dom = document.getElementById('kline-chart');
  const ec = window.echarts;
  if (dom && ec) {
    const inst = ec.getInstanceByDom(dom);
    if (inst) setTimeout(() => inst.resize(), 40);   // 等 CSS 宽度落定
  }
}

// ── 格式化 ────────────────────────────────────────────────
const _n = (v, nd = 2) => (v == null || isNaN(v))
  ? '—'
  : Number(v).toLocaleString('zh-CN', { minimumFractionDigits: nd, maximumFractionDigits: nd });
const _signed = (v, nd = 2) => (v == null || isNaN(v)) ? '—' : (v > 0 ? '+' : '') + _n(v, nd);
const _cls = v => (v == null || isNaN(v)) ? '' : (v > 0 ? 'up' : v < 0 ? 'down' : '');
const _esc = s => String(s == null ? '' : s).replace(/[&<>"']/g,
  c => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]));

const isAShare = code => /^\d{6}$/.test(code || '');

/** 兜底清洗模型可能残留的 Markdown（提示词已要求纯文本，但别指望它一定听话）。 */
function _plain(text) {
  return String(text || '')
    .replace(/^\s{0,3}#{1,6}\s*/gm, '')
    .replace(/\*\*(.+?)\*\*/g, '$1')
    .replace(/^\s*[-*]\s+/gm, '· ')
    .replace(/\n{3,}/g, '\n\n')
    .trim();
}

// ── 面板骨架 ──────────────────────────────────────────────
function _skeleton(trades) {
  const s = trades && trades.summary;
  const pos = trades && trades.position;
  if (!trades) {
    return `<div class="sa-sec sa-empty">正在读取东财历史成交…</div>`;
  }
  if (!trades.ok) {
    return `<div class="sa-sec sa-warn">读不到历史成交：${_esc(trades.msg || '未知原因')}
      <div class="sa-hint">成交数据来自东财账户分析接口，需要先在客户端打开过一次交易面板并登录。</div></div>`;
  }

  const facts = pos ? `
    <div class="sa-facts">
      <div class="sa-fact"><label>持仓</label><b>${_n(pos.qty, 0)}</b><span>股</span></div>
      <div class="sa-fact"><label>摊薄成本</label><b>${_n(pos.cost, 3)}</b></div>
      <div class="sa-fact"><label>买入均价</label><b>${_n(s.buy.avg_price, 3)}</b></div>
      <div class="sa-fact"><label>现价</label><b>${_n(pos.price, 3)}</b></div>
    </div>
    <div class="sa-line">
      <span>东财持仓盈亏</span>
      <b class="${_cls(pos.pnl)}">${_signed(pos.pnl)} 元 <i>${_signed(pos.pct)}%</i></b>
    </div>` : `
    <div class="sa-sec sa-warn">当前不在持仓列表（可能是已清仓标的），下面只看历史交易行为。</div>`;

  const pnlLine = (trades.total_pnl != null) ? `
    <div class="sa-line">
      <span>真实累计盈亏<span class="sa-tip" title="当前市值 + 累计卖出 - 累计买入 - 累计费用 + 累计分红">?</span></span>
      <b class="${_cls(trades.total_pnl)}">${_signed(trades.total_pnl)} 元</b>
    </div>` : '';

  const grid = `
    <div class="sa-sec">
      <div class="sa-sec-title">交易画像 · ${_esc(s.first_date || '—')} ~ ${_esc(s.last_date || '—')} · 共 ${trades.total} 笔</div>
      <div class="sa-kv">
        <div><span>买入</span><b>${s.buy.count} 笔 / ${_n(s.buy.qty, 0)} 股</b></div>
        <div><span>买入均价</span><b>${_n(s.buy.avg_price, 4)}</b></div>
        <div><span>卖出</span><b>${s.sell.count} 笔 / ${_n(s.sell.qty, 0)} 股</b></div>
        <div><span>卖出均价</span><b>${_n(s.sell.avg_price, 4)}</b></div>
        <div><span>累计分红</span><b>${_n(s.dividend.amount)}</b></div>
        <div><span>累计费用</span><b>${_n(s.fee_total)}</b></div>
      </div>
      ${pnlLine}
      <div class="sa-hint">东财「成本价」是摊薄成本（含历史卖出盈亏摊薄），和买入均价不是一回事。</div>
    </div>`;

  // 最近成交只列买卖，跳过「股息红利差异扣税」这类一天刷十几条的流水
  const recs = (trades.records || []).filter(r => r.kind === 'buy' || r.kind === 'sell').slice(0, 6);
  const list = recs.length ? `
    <div class="sa-sec">
      <div class="sa-sec-title">最近成交</div>
      <div class="sa-recs">
        ${recs.map(r => `<div class="sa-rec">
          <span class="sa-rec-k ${r.kind}">${r.kind === 'buy' ? '买' : '卖'}</span>
          <span class="sa-rec-d">${_esc(r.date)}</span>
          <span class="sa-rec-q">${_n(r.qty, 0)}股 @ ${_n(r.price, 3)}</span>
          <span class="sa-rec-a">${_n(r.amount)}</span>
        </div>`).join('')}
      </div>
    </div>` : '';

  return facts + grid + list;
}

function _render(html, aiHtml) {
  const el = PANEL();
  if (!el) return;
  el.innerHTML = `
    <div class="sa-head">
      <b>AI 复盘</b>
      <span class="sa-sub">${_esc(_cur ? (_cur.name || '') + ' ' + _cur.symbol : '')}</span>
      <button class="sa-close" title="关闭">×</button>
    </div>
    <div class="sa-body">${html}<div class="sa-ai">${aiHtml || ''}</div></div>`;
  el.querySelector('.sa-close').onclick = () => { el.style.display = 'none'; _holdSpace(false); };
}

function _aiBox(inner) {
  const el = PANEL();
  if (!el) return;
  const box = el.querySelector('.sa-ai');
  if (box) box.innerHTML = inner;
}

const _aiIdle = () => `<div class="sa-sec">
  <button class="sa-btn" id="sa-run">生成 AI 复盘</button>
  <div class="sa-hint">会把这 4 条持仓画像 + 历史成交流水交给模型，不涉及任何交易动作。</div>
</div>`;

// ── 主流程 ────────────────────────────────────────────────
async function loadTrades(symbol, seq) {
  _trades = null;
  _render(_skeleton(null), '');
  try {
    const d = await apiGet(`/api/em/stock/trades?code=${encodeURIComponent(symbol)}`);
    if (seq !== _seq) return;
    _trades = d || { ok: false, msg: '返回为空' };
  } catch (e) {
    if (seq !== _seq) return;
    _trades = { ok: false, msg: e.message };
  }
  _render(_skeleton(_trades), '');
  // 有缓存就直接显示，没有就等用户点
  if (_trades.ok) {
    try {
      const ai = await apiGet(`/api/em/stock/ai?code=${encodeURIComponent(symbol)}`);
      if (seq !== _seq) return;
      if (ai && ai.text) {
        _aiBox(_aiText(ai.text, ai.generated_at, true, ai.llm_provider));
        return;
      }
    } catch (e) { /* 没缓存是常态 */ }
    if (seq !== _seq) return;
    _aiBox(_aiIdle());
    _bindRun();
  } else {
    _aiBox(`<div class="sa-sec sa-warn">没有成交流水，AI 复盘暂不可用。</div>`);
  }
}

function _aiText(text, ts, cached, provider) {
  const when = ts ? new Date(ts * 1000).toLocaleString() : '';
  // 显式标出实际出字的渠道：主渠道挂了会自动降级，标出来才不会误判
  const byProv = provider ? ' · ' + _esc(provider) : '';
  return `<div class="sa-sec">
    <div class="sa-sec-title">AI 复盘${cached ? ' · 缓存' : ''}${when ? ' · ' + _esc(when) : ''}${byProv}</div>
    <div class="sa-text">${_esc(_plain(text)).replace(/\n/g, '<br>')}</div>
    <button class="sa-btn ghost" id="sa-regen">重新生成</button>
  </div>`;
}

function _bindRun() {
  const btn = document.getElementById('sa-run');
  if (btn) btn.onclick = () => runAi(false);
  const re = document.getElementById('sa-regen');
  if (re) re.onclick = () => runAi(true);
}

async function runAi(force) {
  if (_busy || !_cur) return;
  if (!isAShare(_cur.symbol)) {
    _aiBox(`<div class="sa-sec sa-warn">只支持沪深北 6 位代码（当前 ${_esc(_cur.symbol)}）。</div>`);
    return;
  }
  _busy = true;
  _aiBox(`<div class="sa-sec sa-loading"><i class="sa-spin"></i>模型正在复盘 ${_esc(_cur.name || _cur.symbol)} 的历史交易…</div>`);
  const seq = _seq;
  try {
    const j = await apiPost('/api/em/stock/ai', { code: _cur.symbol, name: _cur.name || '', force: !!force });
    if (seq !== _seq) return;
    if (!j || !j.text) throw new Error((j && (j.msg || j.message)) || '返回为空');
    _aiBox(_aiText(j.text, j.generated_at, !!j.cached, j.llm_provider)
      + (j.warn ? `<div class="sa-warn" style="margin-top:8px">${_esc(j.warn)}</div>` : ''));
    _bindRun();
  } catch (e) {
    if (seq !== _seq) return;
    // msg 后端已翻译成人话；没翻译过才套前缀
    const m = String(e.message || e);
    _aiBox(`<div class="sa-sec sa-warn">${_esc(m.startsWith('AI') || m.includes('模型接口') ? m : 'AI 分析失败：' + m)}</div>`);
  } finally {
    _busy = false;
  }
}

// ── 对外入口 ──────────────────────────────────────────────
export function initStockAi() {
  const btn = BUTTON();
  if (!btn) return;

  btn.onclick = () => {
    const el = PANEL();
    if (!el) return;
    const showing = el.style.display !== 'none';
    if (showing) { el.style.display = 'none'; _holdSpace(false); return; }
    el.style.display = '';
    _holdSpace(true);
    if (_cur) loadTrades(_cur.symbol, _seq);
  };

  window.addEventListener('stock-detail', ev => {
    const d = (ev && ev.detail) || {};
    if (!d.symbol) return;
    const same = _cur && _cur.symbol === d.symbol;
    _cur = { symbol: String(d.symbol), name: d.name || '' };
    _seq += 1;
    const el = PANEL();
    // 换票时收起面板，避免旧票的分析串到新票上
    if (el) { el.style.display = 'none'; el.innerHTML = ''; _holdSpace(false); }
    if (same && el) el.innerHTML = '';
  });
}
