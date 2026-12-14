'use strict';

/**
 * ui.js — 全局 UI 基础设施
 * 主题切换（暗色模式）/ 危险操作二次确认 / 键盘快捷键 / 数据过期提示条。
 */

const THEME_KEY = 'finacal-theme';

/** 初始化主题：读 localStorage 应用 + 绑定切换按钮。 */
export function initTheme() {
  const saved = localStorage.getItem(THEME_KEY);
  if (saved === 'dark') applyTheme('dark');
  const btn = document.getElementById('theme-toggle');
  if (btn) btn.addEventListener('click', toggleTheme);
}

function applyTheme(theme) {
  if (theme === 'dark') {
    document.documentElement.setAttribute('data-theme', 'dark');
  } else {
    document.documentElement.removeAttribute('data-theme');
  }
  const btn = document.getElementById('theme-toggle');
  if (btn) btn.textContent = theme === 'dark' ? '☀️' : '🌙';
}

function toggleTheme() {
  const next = document.documentElement.getAttribute('data-theme') === 'dark' ? 'light' : 'dark';
  applyTheme(next);
  localStorage.setItem(THEME_KEY, next);
  // 通知图表类模块重绘（limit_up_predictor 等监听此事件）
  window.dispatchEvent(new CustomEvent('finacal:themechange', { detail: { theme: next } }));
}

/**
 * 危险操作二次确认（Promise<boolean>）。
 * @param {string} msg  说明文字
 * @param {string} [title] 标题，默认「确认操作」
 * @param {string} [okText] 确认按钮文字，默认「确认执行」
 */
export function confirmAction(msg, title = '确认操作', okText = '确认执行') {
  return new Promise(resolve => {
    const mask = document.createElement('div');
    mask.className = 'confirm-mask';
    mask.innerHTML = `
      <div class="confirm-box">
        <div class="confirm-title">${title}</div>
        <div class="confirm-msg">${msg}</div>
        <div class="confirm-actions">
          <button class="btn-sm" data-act="cancel">取消</button>
          <button class="btn-sm btn-danger" data-act="ok">${okText}</button>
        </div>
      </div>`;
    const done = val => { mask.remove(); document.removeEventListener('keydown', esc); resolve(val); };
    const esc = e => { if (e.key === 'Escape') done(false); };
    mask.addEventListener('click', e => {
      if (e.target === mask) return done(false);
      const act = e.target.closest('[data-act]');
      if (act) done(act.dataset.act === 'ok');
    });
    document.addEventListener('keydown', esc);
    document.body.appendChild(mask);
  });
}

/** 键盘快捷键：数字 1-9 切换主 tab，/ 聚焦行情搜索，Esc 关确认框。 */
export function initHotkeys() {
  document.addEventListener('keydown', e => {
    // 输入类元素聚焦时不响应
    const t = e.target;
    if (t && (t.tagName === 'INPUT' || t.tagName === 'TEXTAREA' || t.tagName === 'SELECT' || t.isContentEditable)) return;
    if (e.ctrlKey || e.metaKey || e.altKey) return;

    // / 聚焦行情搜索（需在行情视图才有意义，但全局聚焦也无害）
    if (e.key === '/') {
      e.preventDefault();
      const search = document.getElementById('market-search');
      if (search) { search.focus(); search.select(); }
      return;
    }
    // 数字键 1-9 切换主功能 tab（按导航栏顺序）
    if (/^[1-9]$/.test(e.key)) {
      const tabs = [...document.querySelectorAll('.nav-tabs .nav-tab')]
        .filter(b => b.offsetParent !== null && (b.dataset.feature || b.dataset.market));
      const idx = Number(e.key) - 1;
      if (tabs[idx]) tabs[idx].click();
    }
  });
}

/**
 * 数据过期提示条：检测 qfq 最新日期是否落后于今天，落后则显示横幅。
 * @param {string} containerId 挂载容器 id
 * @param {string} latestDate  数据最新日期 YYYY-MM-DD
 * @param {Function} onRepair  点「立即补齐」的回调
 */
export function renderStaleBanner(containerId, latestDate, onRepair) {
  const el = document.getElementById(containerId);
  if (!el) return;
  const today = new Date().toISOString().slice(0, 10);
  // 周六日不提示（收盘数据停在周五属正常）
  const dow = new Date().getDay();
  if (dow === 0 || dow === 6) { el.classList.remove('show'); el.innerHTML = ''; return; }
  const stale = latestDate && latestDate < today;
  if (!stale) { el.classList.remove('show'); el.innerHTML = ''; return; }
  el.innerHTML = `⏳ 行情数据停在 <b>${latestDate}</b>，今日（${today}）数据尚未拉取
    <button onclick="__staleRepair()">⬇ 立即补齐</button>`;
  el.classList.add('show');
  window.__staleRepair = () => { if (onRepair) onRepair(); };
}
