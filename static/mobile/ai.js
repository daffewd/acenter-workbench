/* 电脑端 AI 对话 · 手机版
   通过工作台的 /api/m/ai/* 访问本机三款 Chromium 应用（CDP 中继）：
     apps      端口 / 是否打开了会话
     history   当前会话最近消息（电脑端会临时向上翻页补历史）
     send      写入输入框并发送，返回电脑端是否已看到这条消息
   这里只做展示与输入，真正的读写在 system/ai_relay.py。 */
'use strict';

const $ = (sel, root = document) => root.querySelector(sel);
const logEl = $('#log');
const statusEl = $('#status');
const segEl = $('#seg');
const form = $('#form');
const input = $('#text');
const sendBtn = $('#send');

const FALLBACK = [
  { id: 'workbuddy', name: 'WorkBuddy' },
  { id: 'qoder', name: 'Qoder CN' },
  { id: 'minimax', name: 'MiniMax' },
];

const state = {
  apps: [],
  app: new URLSearchParams(location.search).get('app') || 'workbuddy',
  history: null,
  loading: false,
  sending: false,
  started: false,
};

const esc = (s) => String(s == null ? '' : s).replace(/[&<>"']/g,
  (c) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]));

let toastTimer = 0;
function toast(msg) {
  const el = $('#toast');
  el.textContent = msg;
  el.hidden = false;
  clearTimeout(toastTimer);
  toastTimer = setTimeout(() => { el.hidden = true; }, 2200);
}

async function api(path, method = 'GET', body) {
  const opt = { method, headers: {} };
  if (body !== undefined) {
    opt.headers['Content-Type'] = 'application/json';
    opt.body = JSON.stringify(body);
  }
  const r = await fetch(path, opt);
  if (r.status === 401) {
    location.replace('/m/login?next=' + encodeURIComponent(location.pathname + location.search));
    throw new Error('unauthorized');
  }
  return r.json().catch(() => ({ ok: false, msg: '响应异常' }));
}

function meta() {
  return state.apps.find((a) => a.id === state.app) || {};
}

function renderSeg() {
  const list = state.apps.length ? state.apps : FALLBACK;
  segEl.innerHTML = list.map((a) => `
    <button data-app="${esc(a.id)}" class="${state.app === a.id ? 'on' : ''}">${esc(a.name)}</button>`).join('');
}

function renderStatus() {
  const a = meta();
  if (!state.apps.length) { statusEl.innerHTML = '连接中…'; return; }
  if (!a.id) { statusEl.innerHTML = '<span class="off">未知应用</span>'; return; }
  if (!a.running) {
    /* 应用没开调试端口：手机上点一下就能让电脑把它拉起来（多花一次等待） */
    statusEl.innerHTML = `<span class="off">未运行</span> · <button class="ai-launch" data-launch="${esc(a.id)}">在电脑上启动 ${esc(a.name)}</button>`;
  } else if (!a.session) {
    statusEl.innerHTML = `已连接 · 在电脑上打开 ${esc(a.name)} 的一个会话，这里就能看到`;
  } else {
    /* Qoder 的标题是一整条 qoder-cn-app://… 地址，WorkBuddy 的标题可能就是应用名；
       这两种都不往状态栏里铺，统一显示「已连接 · 应用名」。 */
    const t = String(a.title || '').replace(/&amp;/g, '&').trim();
    const short = t && t !== a.name && !/:\/\//.test(t) && t.length <= 30;
    statusEl.textContent = short ? `${a.name} · ${t}` : `已连接 · ${a.name}`;
  }
}

function renderLog() {
  const h = state.history;
  if (!h) {
    logEl.innerHTML = `<div class="ai-empty">${
      state.loading ? '读取对话中…' : '还没有数据，点右上角刷新'}</div>`;
    return;
  }
  if (!h.ok) {
    logEl.innerHTML = `<div class="ai-empty">
      <b>${h.code === 'not_running' ? '应用没在运行' : '读不到这段对话'}</b>
      ${esc(h.msg || '')}
      <div class="mini">${h.code === 'not_running'
        ? '在电脑上启动应用即可；需以调试端口启动（工作台启动脚本已带参数）。'
        : '请先在电脑上打开一个会话，再回到这里刷新。'}</div>
    </div>`;
    return;
  }
  const msgs = h.messages || [];
  if (!msgs.length) {
    logEl.innerHTML = `<div class="ai-empty"><b>当前会话还没有消息</b>在下面输入，会发到电脑端这个对话框。</div>`;
    return;
  }
  logEl.innerHTML = msgs.map((m) => `
    <div class="ai-msg ${m.role === 'user' ? 'user' : 'bot'}">${esc(m.text)}</div>`).join('');
}

function atBottom() {
  return logEl.scrollHeight - logEl.scrollTop - logEl.clientHeight < 70;
}

function toBottom() {
  logEl.scrollTop = logEl.scrollHeight;
}

async function loadApps() {
  try {
    const d = await api('/api/m/ai/apps');
    if (d.ok && Array.isArray(d.apps)) state.apps = d.apps;
  } catch (e) { /* 保留上次状态 */ }
  renderSeg();
  renderStatus();
}

async function loadHistory(forceBottom) {
  const keep = !forceBottom && atBottom();
  if (!state.started) state.loading = true;
  try {
    const d = await api(`/api/m/ai/history?app=${encodeURIComponent(state.app)}&limit=40`);
    state.history = d;
  } catch (e) {
    state.history = { ok: false, msg: '网络错误' };
  }
  state.loading = false;
  state.started = true;
  renderLog();
  if (keep || forceBottom) toBottom();
}

async function refresh() {
  await loadApps();
  await loadHistory();
}

async function switchApp(id) {
  if (state.app === id) return;
  state.app = id;
  state.history = null;
  state.started = false;
  state.loading = true;
  const u = new URL(location.href);
  u.searchParams.set('app', id);
  history.replaceState(null, '', u);
  renderSeg();
  renderStatus();
  renderLog();
  await loadHistory(true);
}

async function send() {
  const text = input.value.trim();
  if (!text || state.sending) return;
  state.sending = true;
  sendBtn.disabled = true;
  sendBtn.textContent = '发送中';
  try {
    const d = await api('/api/m/ai/send', 'POST', { app: state.app, text });
    if (!d.ok) {
      toast(d.msg || '发送失败');
      if (d.code === 'not_running' || d.code === 'no_session') {
        await loadApps();
        renderStatus();
      }
      return;
    }
    input.value = '';
    autoGrow();
    await loadHistory(true);
    if (!d.verified) toast('已写入电脑端，等待消息出现');
  } catch (e) {
    toast('发送失败');
  } finally {
    state.sending = false;
    sendBtn.disabled = false;
    sendBtn.textContent = '发送';
  }
}

function autoGrow() {
  input.style.height = 'auto';
  input.style.height = Math.min(input.scrollHeight, 120) + 'px';
}

segEl.addEventListener('click', (e) => {
  const b = e.target.closest('[data-app]');
  if (b) switchApp(b.dataset.app);
});

statusEl.addEventListener('click', async (e) => {
  const b = e.target.closest('[data-launch]');
  if (!b) return;
  b.disabled = true;
  b.textContent = '启动中…';
  const d = await api('/api/m/ai/launch', 'POST', { app: b.dataset.launch });
  if (!d.ok) toast(d.msg || '启动失败');
  await loadApps();
  await loadHistory(true);
});

form.addEventListener('submit', (e) => {
  e.preventDefault();
  send();
});

input.addEventListener('keydown', (e) => {
  if (e.key === 'Enter' && !e.shiftKey) {
    e.preventDefault();
    send();
  }
});
input.addEventListener('input', autoGrow);

$('#btn-back').addEventListener('click', () => { location.href = '/m/?tab=app'; });
$('#btn-refresh').addEventListener('click', async () => {
  toast('刷新中');
  await refresh();
});

document.addEventListener('visibilitychange', () => {
  if (document.visibilityState === 'visible') refresh();
});

/* 轮询：电脑端 AI 还在输出时，手机上能自己长出新消息。
   走蜂窝/隧道时每次请求都要 1s 上下，间隔太密整页会一直「在转」，8 秒足够。 */
setInterval(() => {
  if (document.visibilityState === 'visible' && !state.sending && !state.loading) {
    loadHistory();
  }
}, 8000);

(async function start() {
  renderSeg();
  renderStatus();
  renderLog();
  await refresh();
  loadHistory(true);
})();
