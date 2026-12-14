'use strict';
// finacal 内嵌 Tick Stock Panel (TSP)
// 以 iframe 形式加载独立运行的 TSP 服务（由工作台 apps.json 以子应用拉起，默认 3018）。
// 同源(127.0.0.1)下 cookie/鉴权正常；改地址只需改下方 TSP_URL（或设 window.TSP_URL）。

const TSP_URL = (window.TSP_URL || 'http://127.0.0.1:3018');
const HEALTH_URL = TSP_URL.replace(/\/+$/, '') + '/health';

let _inited = false;

function removeOfflineHint() {
  const h = document.getElementById('tsp-offline-hint');
  if (h) h.remove();
}

function showOfflineHint(wrap) {
  removeOfflineHint();
  const hint = document.createElement('div');
  hint.id = 'tsp-offline-hint';
  hint.style.cssText =
    'position:absolute;left:50%;top:16px;transform:translateX(-50%);z-index:5;' +
    'font-size:13px;color:#9aa4b2;background:rgba(20,24,33,.9);padding:6px 12px;border-radius:8px;';
  hint.textContent = 'TSP 服务未启动（' + TSP_URL + '），请先在工作台启动 TSP 子应用。'
    + '启动后切走再切回本页会自动重连。';
  wrap.appendChild(hint);
  wrap.dataset.tspOffline = '1';
}

// 跨源 iframe 读不到 contentWindow，只能问 TSP 自己的 /health（该接口带 Access-Control-Allow-Origin: *)
function checkTspHealth(wrap) {
  const ctrl = new AbortController();
  const timer = setTimeout(() => ctrl.abort(), 3000);
  fetch(HEALTH_URL, { signal: ctrl.signal, cache: 'no-store' })
    .then(r => {
      if (!r.ok) throw new Error('http ' + r.status);
      // 之前提示过「未启动」，现在活了 → 收掉提示并重载 iframe（它停在错误页上）
      if (wrap.dataset.tspOffline) {
        delete wrap.dataset.tspOffline;
        removeOfflineHint();
        const f = wrap.querySelector('iframe');
        if (f) f.src = TSP_URL;
      } else {
        removeOfflineHint();
      }
    })
    .catch(() => { showOfflineHint(wrap); })
    .finally(() => clearTimeout(timer));
}

export function initTspView() {
  const wrap = document.getElementById('tsp-frame-wrap');
  if (!wrap) return;
  if (_inited) {          // 再次进入本 tab 时复查一次，服务起来了自动恢复，不用刷新页面
    checkTspHealth(wrap);
    return;
  }
  _inited = true;

  wrap.innerHTML = '';
  removeOfflineHint();

  const frame = document.createElement('iframe');
  frame.src = TSP_URL;
  frame.setAttribute('referrerpolicy', 'no-referrer');
  frame.setAttribute('title', 'Tick Stock 量化面板');
  frame.setAttribute('allow', 'clipboard-read; clipboard-write');
  frame.style.cssText = 'width:100%;height:100%;border:0;display:block;background:#0b0e14;';
  frame.addEventListener('load', removeOfflineHint);
  wrap.appendChild(frame);

  // 用 /health 判定，而不是去读 contentWindow —— 跨源时后者必抛，
  // 旧代码在 catch 里无条件挂提示，导致 TSP 正常运行时也一直显示「未启动」。
  setTimeout(() => checkTspHealth(wrap), 1200);
}
