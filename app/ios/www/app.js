'use strict';

const $ = (id) => document.getElementById(id);
const input = $('host'), testBtn = $('test'), enterBtn = $('enter');
const statusEl = $('status'), titleEl = $('status-title'), detailEl = $('status-detail');
const recentEl = $('recent');

const KEY_HOST = 'wb_ios_host';
const KEY_LIST = 'wb_ios_hosts';

/* 把用户输入收敛成 origin：接受 "192.168.1.5:58990"、"http://…/m/" 等写法 */
function normalize(raw) {
  let v = String(raw || '').trim().replace(/\s+/g, '');
  if (!v) return '';
  if (!/^https?:\/\//i.test(v)) v = 'http://' + v;
  try {
    const u = new URL(v);
    if (!u.hostname) return '';
    return u.origin;
  } catch (_) {
    return '';
  }
}

function showStatus(kind, title, detail) {
  statusEl.hidden = false;
  statusEl.className = 'status ' + kind;
  titleEl.textContent = title;
  detailEl.textContent = detail || '';
}

function loadHosts() {
  try {
    return JSON.parse(localStorage.getItem(KEY_LIST) || '[]').filter(Boolean).slice(0, 5);
  } catch (_) {
    return [];
  }
}

function remember(base) {
  const list = [base, ...loadHosts().filter((x) => x !== base)].slice(0, 5);
  localStorage.setItem(KEY_LIST, JSON.stringify(list));
  localStorage.setItem(KEY_HOST, base);
  renderChips(list);
}

function renderChips(list) {
  const hosts = list || loadHosts();
  recentEl.innerHTML = '';
  recentEl.hidden = hosts.length === 0;
  hosts.forEach((h) => {
    const b = document.createElement('button');
    b.type = 'button';
    b.className = 'chip';
    b.textContent = h.replace(/^https?:\/\//, '');
    b.addEventListener('click', () => { input.value = h; test(); });
    recentEl.appendChild(b);
  });
}

/* 只打 /api/m/ping：免口令、带 CORS，专门用来验证「工作台在不在」 */
async function ping(base) {
  const ctl = new AbortController();
  const timer = setTimeout(() => ctl.abort(), 5000);
  const t0 = performance.now();
  try {
    const r = await fetch(base + '/api/m/ping?ts=' + Date.now(), {
      method: 'GET', cache: 'no-store', signal: ctl.signal
    });
    const ms = Math.round(performance.now() - t0);
    let d = null;
    try { d = await r.json(); } catch (_) { /* 非 JSON 响应 */ }
    return { ok: r.ok && d && d.ok === true && d.app === 'workbench', ms, data: d, status: r.status };
  } finally {
    clearTimeout(timer);
  }
}

let busy = false;
async function test() {
  if (busy) return;
  const base = normalize(input.value);
  if (!base) {
    showStatus('bad', '地址格式不对', '示例：http://192.168.1.5:58990');
    return;
  }
  input.value = base;
  busy = true;
  testBtn.disabled = true;
  testBtn.textContent = '测试中…';
  showStatus('testing', '正在连接…', base);
  try {
    const res = await ping(base);
    if (res.ok) {
      remember(base);
      showStatus('ok', '连接正常', `${res.ms}ms · 工作台 v${res.data.version} · 端口 ${res.data.port}`);
    } else if (res.status === 404) {
      showStatus('bad', '连上了，但不是工作台', 'HTTP 404 · 请检查端口是否为 58990');
    } else {
      showStatus('bad', '连接失败', `HTTP ${res.status || '—'} · 请确认电脑上的工作台在运行`);
    }
  } catch (err) {
    showStatus('bad', err && err.name === 'AbortError' ? '连接超时' : '连接失败',
      '请确认手机和电脑在同一 Wi-Fi，且电脑端监听 0.0.0.0');
  } finally {
    busy = false;
    testBtn.disabled = false;
    testBtn.textContent = '测试连接';
  }
}

function enter() {
  const base = normalize(input.value);
  if (!base) {
    showStatus('bad', '地址格式不对', '示例：http://192.168.1.5:58990');
    return;
  }
  remember(base);
  location.href = base + '/m/';
}

testBtn.addEventListener('click', test);
enterBtn.addEventListener('click', enter);
input.addEventListener('keydown', (e) => {
  if (e.key === 'Enter') { e.preventDefault(); test(); }
});

input.value = localStorage.getItem(KEY_HOST) || '';
renderChips();
