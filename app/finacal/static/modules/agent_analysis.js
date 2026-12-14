'use strict';

/**
 * agent_analysis.js — AI 多智能体决策（TradingAgents）
 * 发起分析 → 轮询进度 → 渲染最终决策与各环节报告。
 */

import { apiGet, apiPost } from './api.js';
import { showToast } from './utils.js';

let _agentJobId = null;
let _agentTimer = null;
let _agentRendered = false;

const SIGNAL_META = {
  Buy:        { cls: 'up',   icon: '🟢', text: '买入' },
  Overweight: { cls: 'up',   icon: '🟢', text: '增持' },
  Hold:       { cls: 'flat', icon: '🟡', text: '持有' },
  Underweight:{ cls: 'down', icon: '🔴', text: '减持' },
  Sell:       { cls: 'down', icon: '🔴', text: '卖出' },
  REVIEW:     { cls: 'flat', icon: '⚪', text: '待复核' },
};

const REPORT_LABELS = {
  market: '📊 技术面分析', fundamentals: '💰 基本面分析', news: '📰 新闻分析',
  sentiment: '💬 市场情绪', bull: '🐂 多头研究员', bear: '🐻 空头研究员',
  research_manager: '⚖️ 研究经理裁定', trader: '🧑‍💼 交易员计划',
  risk_aggressive: '🔥 激进风控', risk_neutral: '😐 中性风控',
  risk_conservative: '🛡️ 保守风控',
};

/** 初始化 AI 决策视图（重复进入只重渲染，不重建 DOM）。 */
export function initAgentAnalysisView() {
  if (!_agentRendered) {
    _agentRendered = true;
    renderShell();
  }
  // 刷新中且页面被重建过（view 内容被其它逻辑清空）时恢复轮询
  if (_agentJobId && !_agentTimer) {
    pollAgentStatus();
  }
}

/** 停止轮询（切走视图时由 switchFeature 调用）。 */
export function stopAgentPolling() {
  if (_agentTimer) { clearInterval(_agentTimer); _agentTimer = null; }
}

function renderShell() {
  const el = document.getElementById('view-agent');
  if (!el) return;
  el.innerHTML = `
    <div class="agent-toolbar">
      <span class="agent-title">🤖 AI 多智能体决策</span>
      <span class="hint-badge">TradingAgents · 分析师→研究员辩论→交易员→风控辩论→投资经理 · 支持 A股 / 港股 / 美股</span>
    </div>
    <div class="agent-form panel">
      <input type="text" id="agent-symbol" placeholder="代码：600519 / 00700 / NVDA" maxlength="12" />
      <input type="text" id="agent-name" placeholder="名称（可选）" maxlength="20" />
      <input type="date" id="agent-date" />
      <button id="agent-run-btn" class="btn-sm agent-run" onclick="startAgentAnalysis()">▶ 开始分析</button>
    </div>
    <div id="agent-progress" class="agent-progress" style="display:none;">
      <div class="panel-header"><span>🔄 分析进度</span><span id="agent-elapsed" class="hint-badge"></span></div>
      <ul class="agent-steps" id="agent-steps"></ul>
    </div>
    <div id="agent-error" class="agent-error" style="display:none;"></div>
    <div id="agent-result" class="agent-result" style="display:none;"></div>
  `;
  const dateEl = document.getElementById('agent-date');
  if (dateEl && !dateEl.value) dateEl.value = new Date().toISOString().slice(0, 10);
}

/** 发起分析（index.html inline onclick 调用）。 */
export async function startAgentAnalysis() {
  const symbolEl = document.getElementById('agent-symbol');
  const nameEl = document.getElementById('agent-name');
  const dateEl = document.getElementById('agent-date');
  const symbol = (symbolEl?.value || '').trim();
  if (!symbol) { showToast('请输入股票代码', 'error'); return; }

  const btn = document.getElementById('agent-run-btn');
  if (btn) btn.disabled = true;
  try {
    const job = await apiPost('/api/agent/analyze', {
      symbol,
      name: (nameEl?.value || '').trim(),
      date: (dateEl?.value || '').trim(),
    });
    _agentJobId = job.job_id;
    document.getElementById('agent-progress').style.display = '';
    document.getElementById('agent-error').style.display = 'none';
    document.getElementById('agent-result').style.display = 'none';
    document.getElementById('agent-steps').innerHTML = '';
    renderSteps(job.stages, job.status);
    if (_agentTimer) clearInterval(_agentTimer);
    _agentTimer = setInterval(pollAgentStatus, 3000);
  } catch (e) {
    showToast('发起分析失败：' + e.message, 'error');
    if (btn) btn.disabled = false;
  }
}

async function pollAgentStatus() {
  const el = document.getElementById('view-agent');
  if (!el || el.style.display === 'none') { stopAgentPolling(); return; }
  if (!_agentJobId) { stopAgentPolling(); return; }
  let job;
  try {
    job = await apiGet('/api/agent/status/' + _agentJobId);
  } catch (e) {
    return; // 偶发网络错误，等下一轮
  }
  renderSteps(job.stages, job.status);

  if (job.status === 'running') {
    const btn = document.getElementById('agent-run-btn');
    if (btn) btn.disabled = true;
    return;
  }

  stopAgentPolling();
  if (document.getElementById('agent-run-btn')) {
    document.getElementById('agent-run-btn').disabled = false;
  }
  if (job.status === 'error') {
    const errEl = document.getElementById('agent-error');
    errEl.style.display = '';
    errEl.textContent = '⚠ 分析失败：' + (job.error || '未知错误');
  } else if (job.status === 'done') {
    renderResult(job);
  }
}

function renderSteps(stages, status) {
  const ul = document.getElementById('agent-steps');
  if (!ul) return;
  const running = status === 'running';
  const failed = status === 'error';
  const list = stages || [];
  ul.innerHTML = list.map((s, i) => {
    const isLast = i === (list.length - 1);
    // 失败时最后环节标红；运行中最后环节高亮脉冲；其余已完成
    let state = 'done', icon = '✓';
    if (failed && isLast) { state = 'fail'; icon = '✗'; }
    else if (running && isLast) { state = 'doing'; icon = '⏳'; }
    return `<li class="agent-step ${state}">
      <span class="agent-step-icon">${icon}</span>
      <span class="agent-step-label">${s.label || s.node}</span>
      <span class="agent-step-ts">${s.ts || ''}</span>
    </li>`;
  }).join('');
  const elapsed = document.getElementById('agent-elapsed');
  if (elapsed && running) {
    elapsed.textContent = '进行中… 已完成 ' + (stages ? stages.length - 1 : 0) + ' 个环节';
  }
}

function renderResult(job) {
  const meta = SIGNAL_META[job.signal] || { cls: 'flat', icon: '⚪', text: job.signal || '—' };
  const resultEl = document.getElementById('agent-result');
  resultEl.style.display = '';

  const reportTabs = Object.keys(job.reports || {}).filter(k => REPORT_LABELS[k]);
  resultEl.innerHTML = `
    <div class="agent-decision ${meta.cls}">
      <div class="agent-decision-head">
        <span class="agent-decision-title">${meta.icon} 最终决策</span>
        <span class="agent-signal">${meta.text}</span>
        <span class="hint-badge">${job.symbol}${job.name ? ' · ' + job.name : ''} · ${job.date}</span>
      </div>
      <div class="agent-decision-body">${mdLite(job.decision)}</div>
    </div>
    ${reportTabs.length ? `
      <div class="panel">
        <div class="panel-header">
          <span>📋 各环节报告</span>
          <span class="hint-badge">${reportTabs.length} 份</span>
        </div>
        <div class="agent-reports">
          ${reportTabs.map(k => `
            <details class="agent-report"${k === 'pm_decision' ? '' : ''}>
              <summary>${REPORT_LABELS[k]}</summary>
              <div class="agent-report-body">${mdLite(job.reports[k])}</div>
            </details>`).join('')}
        </div>
      </div>` : ''}
    ${job.reports_path ? `<div class="agent-archive">完整报告已归档：${job.reports_path}</div>` : ''}
  `;
}

/** 极简 Markdown 渲染：标题/加粗/列表/换行，够看即可，不引第三方库。 */
function mdLite(text) {
  if (!text) return '';
  const esc = text
    .replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;');
  return esc
    .replace(/^### (.*)$/gm, '<div class="md-h3">$1</div>')
    .replace(/^## (.*)$/gm, '<div class="md-h2">$1</div>')
    .replace(/^# (.*)$/gm, '<div class="md-h2">$1</div>')
    .replace(/\*\*([^*]+)\*\*/g, '<b>$1</b>')
    .replace(/^\s*[-*] (.*)$/gm, '<div class="md-li">• $1</div>')
    .replace(/\n/g, '<br>');
}
