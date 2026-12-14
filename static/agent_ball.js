/* 个人智能体悬浮球（工作台桌面右下角）
 *
 * 交互：点击球 → 展开对话面板；鼠标离开（未在思考、输入框没有待发送内容）→ 收起重变成球。
 * 数据走主进程代理 /api/agent/chat（同源 + 复用登录态），不直接跨源请求 :58022。
 * 会话 id 存在 sessionStorage，刷新页面后仍能接着上一轮聊。
 */
(function () {
  if (window.__agentBubbleLoaded) return;       // 防止重复注入（脚本被二次加载）
  window.__agentBubbleLoaded = true;

  const CHAT_URL = '/api/agent/chat';
  const ICON = '/static/icons/agent.svg?v=10';
  const SID_KEY = 'wb_agent_sid';

  let sid = '';
  try { sid = sessionStorage.getItem(SID_KEY) || ''; } catch (e) { /* 隐私模式忽略 */ }
  let opened = false;
  let streaming = false;
  let hideTimer = null;
  let panel = null;
  let msgs = null;
  let input = null;

  /* ---------------- 样式：浅色对话卡片；球本身仍是玻璃质感 ---------------- */
  const style = document.createElement('style');
  style.textContent = `
#agent-bubble{position:fixed;left:0;top:0;z-index:790;width:56px;height:56px;pointer-events:none;}
.ab-ball{pointer-events:auto;width:56px;height:56px;padding:0;border-radius:50%;cursor:grab;
  touch-action:none;user-select:none;
  display:grid;place-items:center;border:1px solid rgba(255,255,255,.30);
  background:linear-gradient(160deg,rgba(255,255,255,.30),rgba(255,255,255,.10));
  -webkit-backdrop-filter:blur(18px) saturate(165%);backdrop-filter:blur(18px) saturate(165%);
  box-shadow:0 10px 26px rgba(0,0,0,.34),inset 0 1px 0 rgba(255,255,255,.38);
  transition:transform .16s ease,box-shadow .16s ease;}
.ab-ball:hover{transform:translateY(-2px) scale(1.04);box-shadow:0 16px 34px rgba(0,0,0,.40),inset 0 1px 0 rgba(255,255,255,.4);}
.ab-ball:active{cursor:grabbing;transform:scale(.96);}
.ab-ball img{width:44px;height:44px;border-radius:50%;display:block;pointer-events:none;
  object-fit:cover;box-shadow:0 4px 12px rgba(0,0,0,.28);}
.ab-ball[hidden]{display:none;}
.ab-panel{position:absolute;right:0;bottom:66px;pointer-events:auto;
  --ab-text:#101828;--ab-dim:#475467;--ab-soft:rgba(255,255,255,.62);--ab-line:rgba(16,24,40,.10);
  width:360px;max-height:min(540px,64vh);display:flex;flex-direction:column;
  overflow:hidden;border-radius:22px;border:1px solid rgba(255,255,255,.52);
  background:rgba(255,255,255,.66);color:var(--ab-text);
  -webkit-backdrop-filter:blur(30px) saturate(175%);backdrop-filter:blur(30px) saturate(175%);
  -webkit-font-smoothing:antialiased;-moz-osx-font-smoothing:grayscale;
  box-shadow:0 24px 64px rgba(8,16,36,.34),inset 0 1px 0 rgba(255,255,255,.55);
  transform-origin:100% 100%;animation:ab-in .18s ease-out;}
.ab-panel.ab-flip{right:auto;left:0;transform-origin:0 100%;}
.ab-panel.ab-below{bottom:auto;top:66px;transform-origin:100% 0;}
.ab-panel.ab-flip.ab-below{transform-origin:0 0;}
.ab-panel[hidden]{display:none;}
@keyframes ab-in{from{opacity:0;transform:translateY(10px) scale(.96);}to{opacity:1;transform:none;}}
.ab-head{display:flex;align-items:center;gap:10px;padding:12px 12px 10px;
  border-bottom:1px solid var(--ab-line);background:rgba(255,255,255,.18);}
.ab-avatar{width:32px;height:32px;border-radius:50%;flex:none;object-fit:cover;
  box-shadow:0 2px 8px rgba(8,16,36,.18);}
.ab-title{flex:1;min-width:0;line-height:1.25;}
.ab-title b{display:block;font-size:14.5px;font-weight:600;color:var(--ab-text);}
.ab-title span{display:block;font-size:11.5px;color:var(--ab-dim);white-space:nowrap;overflow:hidden;text-overflow:ellipsis;}
.ab-iconbtn{flex:none;border:0;background:transparent;color:var(--ab-dim);cursor:pointer;
  width:28px;height:28px;border-radius:8px;font-size:15px;line-height:1;}
.ab-iconbtn:hover{background:rgba(16,24,40,.07);color:var(--ab-text);}
.ab-msgs{flex:1;min-height:190px;overflow-y:auto;padding:14px 14px 8px;display:flex;flex-direction:column;gap:12px;
  background:rgba(255,255,255,.16);}
.ab-msgs::-webkit-scrollbar{width:4px;}
.ab-msgs::-webkit-scrollbar-thumb{background:rgba(16,24,40,.18);border-radius:2px;}
.ab-hi{font-size:13px;color:var(--ab-dim);}
.ab-chips{display:flex;flex-wrap:wrap;gap:6px;}
.ab-chips button{border:1px solid rgba(16,24,40,.12);background:rgba(255,255,255,.60);color:#344054;
  font-size:12px;padding:5px 9px;border-radius:999px;cursor:pointer;}
.ab-chips button:hover{color:var(--wb-accent);border-color:rgba(52,120,246,.45);background:rgba(255,255,255,.85);}
.ab-msg{display:flex;gap:8px;align-items:flex-start;}
.ab-msg.me{justify-content:flex-end;}
.ab-ava{flex:none;width:22px;height:22px;border-radius:50%;display:grid;place-items:center;
  font-size:11px;background:rgba(16,24,40,.08);color:var(--ab-dim);}
.ab-msg.me .ab-ava{order:2;}
.ab-body{min-width:0;display:flex;flex-direction:column;align-items:flex-start;gap:5px;}
.ab-msg.me .ab-body{align-items:flex-end;}
.ab-bubble{max-width:262px;padding:9px 11px;border-radius:12px;font-size:13.5px;line-height:1.58;
  white-space:pre-wrap;word-break:break-word;background:rgba(255,255,255,.80);
  border:1px solid rgba(255,255,255,.72);color:var(--ab-text);
  box-shadow:0 1px 2px rgba(8,16,36,.05);}
.ab-bubble strong{font-weight:600;}
.ab-bubble code{font-family:ui-monospace,Consolas,monospace;font-size:12px;padding:1px 4px;
  border-radius:4px;background:rgba(52,120,246,.10);}
.ab-msg.me .ab-bubble{background:var(--wb-accent);border-color:transparent;color:#fff;
  box-shadow:0 2px 8px rgba(52,120,246,.26);}
.ab-msg.me .ab-bubble code{background:rgba(255,255,255,.22);}
.ab-think{width:100%;max-width:262px;border:1px solid rgba(16,24,40,.10);border-radius:11px;
  background:rgba(255,255,255,.58);overflow:hidden;}
.ab-think summary{list-style:none;cursor:pointer;display:flex;align-items:center;gap:6px;
  padding:6px 9px;font-size:11.5px;color:#344054;user-select:none;}
.ab-think summary::-webkit-details-marker{display:none;}
.ab-think summary::before{content:'›';font-size:14px;line-height:1;color:#667085;
  display:inline-block;transition:transform .15s ease;}
.ab-think[open] summary::before{transform:rotate(90deg);}
.ab-think-flag{margin-left:auto;font-size:10px;padding:1px 6px;border-radius:999px;
  background:rgba(16,24,40,.07);color:#475467;}
.ab-think-body{padding:0 9px 8px;font-size:11.5px;line-height:1.6;color:#475467;
  max-height:150px;overflow-y:auto;white-space:pre-wrap;word-break:break-word;}
.ab-think-body::-webkit-scrollbar{width:3px;}
.ab-think-body::-webkit-scrollbar-thumb{background:rgba(16,24,40,.16);border-radius:2px;}
.ab-tl{display:block;}
.ab-tl+.ab-tl{margin-top:5px;}
.ab-think-k{color:#1d2939;font-weight:600;}
.ab-meta{display:flex;flex-wrap:wrap;gap:4px;}
.ab-tag{font-size:10px;line-height:1;padding:3px 7px;border-radius:999px;
  background:rgba(255,255,255,.58);color:#475467;border:1px solid rgba(16,24,40,.10);}
.ab-form{display:flex;gap:8px;padding:10px 12px;border-top:1px solid var(--ab-line);
  background:rgba(255,255,255,.18);}
.ab-form input{flex:1;min-width:0;border:1px solid rgba(16,24,40,.14);border-radius:10px;padding:9px 11px;
  font-size:13.5px;background:rgba(255,255,255,.72);color:var(--ab-text);outline:none;}
.ab-form input::placeholder{color:#667085;}
.ab-form input:focus{border-color:var(--wb-accent);background:rgba(255,255,255,.92);
  box-shadow:0 0 0 3px rgba(52,120,246,.14);}
.ab-form button{flex:none;width:38px;height:38px;border:0;border-radius:50%;padding:0;
  font-size:16px;line-height:1;display:grid;place-items:center;cursor:pointer;
  background:var(--wb-accent);color:#fff;box-shadow:0 4px 12px rgba(52,120,246,.32);}
.ab-form button:hover:not(:disabled){background:var(--wb-accent-hover);}
.ab-form button:disabled{opacity:.55;cursor:default;}
.ab-foot{padding:0 12px 10px;font-size:11px;color:#475467;background:rgba(255,255,255,.18);}
@media (max-width:520px){.ab-panel{width:min(360px,calc(100vw - 28px));}}
`;
  document.head.appendChild(style);

  /* ---------------- DOM ---------------- */
  const root = document.createElement('div');
  root.id = 'agent-bubble';
  root.innerHTML = `
    <div class="ab-panel" hidden>
      <div class="ab-head">
        <img class="ab-avatar" src="${ICON}" alt="">
        <div class="ab-title"><b>个人智能体</b><span>读走 DataHub · 写操作先审批</span></div>
        <button class="ab-iconbtn" data-act="new" title="新会话">＋</button>
        <button class="ab-iconbtn" data-act="close" title="收起">×</button>
      </div>
      <div class="ab-msgs">
        <div class="ab-hi">今天想先看哪一块？</div>
        <div class="ab-chips">
          <button data-q="今天待办情况怎么样？">今日待办</button>
          <button data-q="我的净资产和配置风险怎么样？">资产体检</button>
          <button data-q="最近健康数据有什么变化？">健康</button>
          <button data-q="哪些应用没在跑？">应用状态</button>
        </div>
      </div>
      <form class="ab-form">
        <input maxlength="500" placeholder="问点什么，例如：今天待办" autocomplete="off">
        <button type="submit" aria-label="发送" title="发送">↑</button>
      </form>
      <div class="ab-foot">只读聚合 · 写入会进入「待批准」，不会直接改数据</div>
    </div>
    <button class="ab-ball" type="button" aria-label="打开个人智能体">
      <img src="${ICON}" alt="">
    </button>`;
  document.body.appendChild(root);

  panel = root.querySelector('.ab-panel');
  msgs = root.querySelector('.ab-msgs');
  input = root.querySelector('.ab-form input');
  const sendBtn = root.querySelector('.ab-form button');
  const ball = root.querySelector('.ab-ball');

  /* ---------------- 位置 / 拖拽 ---------------- */
  const POS_KEY = 'wb_agent_ball_pos';
  const BALL = 56;
  let pos = { x: window.innerWidth - 22 - BALL, y: window.innerHeight - 92 - BALL };
  try {
    const saved = JSON.parse(localStorage.getItem(POS_KEY) || 'null');
    if (saved && Number.isFinite(saved.x) && Number.isFinite(saved.y)) pos = saved;
  } catch (e) { /* 忽略坏数据 */ }
  function clampPos(x, y) {
    return {
      x: Math.min(Math.max(8, x), Math.max(8, window.innerWidth - BALL - 8)),
      y: Math.min(Math.max(8, y), Math.max(8, window.innerHeight - BALL - 8)),
    };
  }
  function applyPos() {
    root.style.left = pos.x + 'px';
    root.style.top = pos.y + 'px';
  }
  // 球在左半屏时面板朝右展开，在上半屏时面板朝下展开，避免出屏
  function placePanel() {
    if (!opened) return;
    panel.classList.toggle('ab-flip', pos.x + BALL / 2 < window.innerWidth / 2);
    panel.classList.toggle('ab-below', pos.y < 340);
  }
  applyPos();

  /* ---------------- 展开 / 收起 ---------------- */
  function setOpen(next) {
    opened = next;
    panel.hidden = !next;
    if (next) {
      placePanel();
      requestAnimationFrame(() => msgs.scrollTop = msgs.scrollHeight);
    }
  }
  function scheduleHide() {
    clearTimeout(hideTimer);
    hideTimer = setTimeout(() => {
      if (streaming) return;                       // 正在等回复，别把面板收走
      setOpen(false);
    }, 600);
  }
  function inRect(el, x, y) {
    const r = el.getBoundingClientRect();
    return x >= r.left && x <= r.right && y >= r.top && y <= r.bottom;
  }
  // 容器本身 pointer-events:none，mouseleave 不一定触发，这里按坐标判断更稳。
  let lastPt = null;
  function overBubble() {
    if (!lastPt) return false;
    return inRect(panel, lastPt.x, lastPt.y) || inRect(ball, lastPt.x, lastPt.y);
  }
  document.addEventListener('mousemove', (e) => {
    lastPt = { x: e.clientX, y: e.clientY };
    if (!opened) { clearTimeout(hideTimer); return; }
    if (overBubble()) clearTimeout(hideTimer);
    else scheduleHide();
  });
  // 鼠标直接移出窗口 / 切到别的窗口时不会再收到 mousemove，这里补两条兜底
  document.addEventListener('mouseleave', () => { if (opened) scheduleHide(); });
  window.addEventListener('mouseout', (e) => {
    if (opened && !e.relatedTarget && !e.toElement) scheduleHide();
  });
  window.addEventListener('blur', () => { if (opened) scheduleHide(); });
  panel.addEventListener('mouseenter', () => clearTimeout(hideTimer));
  panel.addEventListener('mouseleave', () => { lastPt = null; scheduleHide(); });
  ball.addEventListener('mouseleave', () => scheduleHide());

  /* 鼠标放到球上就自动展开；球可拖动，拖完记住位置 */
  let drag = null;
  ball.addEventListener('mouseenter', () => {
    clearTimeout(hideTimer);
    if (!drag && !opened) setOpen(true);
  });
  ball.addEventListener('pointerdown', (e) => {
    if (e.button !== 0) return;
    drag = { sx: e.clientX, sy: e.clientY, ox: pos.x, oy: pos.y, moved: false };
    try { ball.setPointerCapture(e.pointerId); } catch (err) { /* 老浏览器忽略 */ }
  });
  ball.addEventListener('pointermove', (e) => {
    if (!drag) return;
    const dx = e.clientX - drag.sx, dy = e.clientY - drag.sy;
    if (!drag.moved && Math.abs(dx) + Math.abs(dy) > 4) {
      drag.moved = true;
      if (opened) setOpen(false);                  // 拖的时候不弹面板，免得挡手
    }
    if (!drag.moved) return;
    pos = clampPos(drag.ox + dx, drag.oy + dy);
    applyPos();
  });
  function endDrag(e) {
    if (!drag) return;
    const moved = drag.moved;
    drag = null;
    try { ball.releasePointerCapture(e.pointerId); } catch (err) { /* ignore */ }
    if (moved) {
      try { localStorage.setItem(POS_KEY, JSON.stringify(pos)); } catch (err) { /* ignore */ }
    } else if (!opened) {
      setOpen(true);                               // 没拖动 = 点击（触屏/无 hover 场景）
      input.focus();
    }
  }
  ball.addEventListener('pointerup', endDrag);
  ball.addEventListener('pointercancel', endDrag);
  window.addEventListener('resize', () => {
    pos = clampPos(pos.x, pos.y);
    applyPos();
    placePanel();
  });
  root.querySelector('[data-act="close"]').addEventListener('click', () => setOpen(false));
  root.querySelector('[data-act="new"]').addEventListener('click', () => {
    sid = '';
    try { sessionStorage.removeItem(SID_KEY); } catch (e) { /* ignore */ }
    msgs.innerHTML = `<div class="ab-hi">新会话。数据仍走同一套指标，历史可在智能体应用里查看。</div>`;
  });
  document.addEventListener('keydown', (e) => {
    if (e.key === 'Escape' && opened) setOpen(false);
  });

  /* ---------------- 对话 ---------------- */
  function bubble(role, text) {
    const wrap = document.createElement('div');
    wrap.className = 'ab-msg' + (role === 'user' ? ' me' : '');
    wrap.innerHTML = `<div class="ab-ava">${role === 'user' ? '我' : 'AI'}</div>
      <div class="ab-body"><div class="ab-bubble"></div></div>`;
    wrap.querySelector('.ab-bubble').textContent = text;
    msgs.appendChild(wrap);
    msgs.scrollTop = msgs.scrollHeight;
    return wrap;
  }

  const ACTION_NAME = { read: '读取', write: '写入', chat: '闲聊' };

  // 轻量 Markdown：只处理标题、加粗、行内代码；先转义再替换，避免模型输出里的 HTML 生效
  function formatReply(el, text) {
    const esc = String(text || '').replace(/[&<>"']/g, (c) => (
      { '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]));
    el.innerHTML = esc
      .replace(/^#{1,6}\s+(.+)$/gm, '<strong>$1</strong>')
      .replace(/\*\*([^*\n]+)\*\*/g, '<strong>$1</strong>')
      .replace(/`([^`\n]+)`/g, '<code>$1</code>');
  }

  // 思考过程：命中模型的 reasoning 时展示模型原文，否则至少把路由/工具调用链列出来
  function renderThinking(wrap, d) {
    const body = wrap.querySelector('.ab-body');
    const intent = d.intent || {};
    const reasoning = String(d.reasoning || '').trim();
    const lines = [];
    if (intent.domain || intent.action) {
      const conf = typeof intent.confidence === 'number'
        ? ` · 置信度 ${Math.round(intent.confidence * 100)}%` : '';
      const src = intent.source === 'llm' ? '模型' : '规则';
      lines.push(['意图', `${d.route_label || intent.domain || '综合'} · ${ACTION_NAME[intent.action] || '读取'} · ${src}${conf}`]);
    } else if (d.route_label) {
      lines.push(['路由', d.route_label]);
    }
    if (intent.reason) lines.push(['判断', intent.reason]);
    (d.steps || []).forEach((s) => {
      lines.push(['工具', `${s.name} · ${s.ok ? 'ok' : 'fail'}${s.ms ? ' · ' + s.ms + 'ms' : ''}`]);
    });
    const used = Object.entries(d.used || {});
    used.slice(0, 8).forEach(([name, u]) => {
      lines.push(['数据', `${name} · ${u && u.ok ? 'ok' : 'fail'}${u && u.as_of ? ' · ' + u.as_of : ''}`]);
    });
    if (used.length > 8) lines.push(['数据', `另有 ${used.length - 8} 项`]);
    if ((d.approvals || []).length) {
      lines.push(['审批', `${d.approvals.length} 条待批准`]);
    }
    if (!reasoning && !lines.length) return;

    const box = document.createElement('details');
    box.className = 'ab-think';
    box.open = true;                       // 默认展开，用户明确要看思考链
    const summary = document.createElement('summary');
    summary.textContent = '思考过程';
    const flag = document.createElement('span');
    flag.className = 'ab-think-flag';
    flag.textContent = reasoning ? '模型思考' : '调用链';
    summary.appendChild(flag);
    box.appendChild(summary);
    const content = document.createElement('div');
    content.className = 'ab-think-body';
    if (reasoning) {
      const row = document.createElement('div');
      row.className = 'ab-tl';
      const key = document.createElement('span');
      key.className = 'ab-think-k';
      key.textContent = '思考：';
      row.append(key, document.createTextNode(reasoning));
      content.appendChild(row);
    }
    lines.forEach(([k, v]) => {
      const row = document.createElement('div');
      row.className = 'ab-tl';
      const key = document.createElement('span');
      key.className = 'ab-think-k';
      key.textContent = k + '：';
      row.append(key, document.createTextNode(v));
      content.appendChild(row);
    });
    box.appendChild(content);
    body.insertBefore(box, body.querySelector('.ab-bubble'));
  }

  function renderMeta(wrap, d) {
    const tags = [];
    if (d.route_label) tags.push(d.route_label);
    if ((d.steps || []).length) tags.push(`${d.steps.length} 个工具`);
    if ((d.approvals || []).length) tags.push(`${d.approvals.length} 个待批准`);
    if (!tags.length) return;
    const meta = document.createElement('div');
    meta.className = 'ab-meta';
    tags.forEach((t) => {
      const span = document.createElement('span');
      span.className = 'ab-tag';
      span.textContent = t;
      meta.appendChild(span);
    });
    wrap.querySelector('.ab-body').appendChild(meta);
  }

  async function send(text) {
    text = (text || '').trim();
    if (!text || streaming) return;
    if (!opened) setOpen(true);
    const chips = msgs.querySelector('.ab-chips');
    if (chips) chips.remove();
    bubble('user', text);
    input.value = '';
    const wrap = bubble('bot', '思考中…');
    const target = wrap.querySelector('.ab-bubble');
    streaming = true;
    sendBtn.disabled = true;
    try {
      const r = await fetch(CHAT_URL, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ message: text, session_id: sid }),
      });
      if (r.status === 401) {
        target.textContent = '登录已过期，请刷新工作台页面后再试。';
        return;
      }
      const d = await r.json().catch(() => ({ ok: false, error: '返回不是 JSON' }));
      if (!d.ok) {
        target.textContent = '出错了：' + (d.error || '未知错误');
        return;
      }
      sid = d.session_id || sid;
      try { sessionStorage.setItem(SID_KEY, sid); } catch (e) { /* ignore */ }
      formatReply(target, d.reply || '（没有内容）');
      renderThinking(wrap, d);
      renderMeta(wrap, d);
    } catch (e) {
      target.textContent = '请求失败：' + e;
    } finally {
      streaming = false;
      sendBtn.disabled = false;
      msgs.scrollTop = msgs.scrollHeight;
      // 等回复期间鼠标可能已经离开了，那时 scheduleHide 会被跳过；结束后补判一次
      if (opened && !overBubble()) scheduleHide();
    }
  }

  root.querySelector('.ab-form').addEventListener('submit', (e) => {
    e.preventDefault();
    send(input.value);
  });
  root.querySelector('.ab-chips').addEventListener('click', (e) => {
    const btn = e.target.closest('[data-q]');
    if (btn) send(btn.dataset.q);
  });
})();
