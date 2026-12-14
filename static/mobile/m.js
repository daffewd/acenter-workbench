/* 移动端工作台前端。
   约定与桌面一致：所有统计 / 日期文案 / 连续天数都由后端算好，这里只渲染。
   数据来源：
     GET  /api/m/todo/bootstrap   待办全量（任务/计划/打卡/笔记，由待办服务提供）
     GET  /api/m/bootstrap        其余应用的只读指标卡（工作台只读各库聚合）
   写操作全部转发到待办服务，工作台自身不写任何库。 */
'use strict';

const $ = (sel, root = document) => root.querySelector(sel);
const view = $('#view');

/* tab: today / task / app（agent 走独立页面）
   sub: 二级页（notes = 笔记列表）；remote 为全屏遥控页 */
const state = {
  tab: 'today', sub: null, taskSeg: 'task',
  todo: null, cards: null, online: true, showDone: false, remote: null, username: '',
  /* 应用详情（sub='app'）：appId 当前应用，app 详情数据，appAt 数据时间 */
  appId: null, app: null, appAt: '', appLoading: false, pwDigits: 6, pwReveals: [],
  /* 首页壁纸：空 = 用内置默认图；有值 = 用户上传的图片地址 */
  wallUrl: '',
};

const esc = (s) => String(s == null ? '' : s).replace(/[&<>"']/g,
  (c) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]));

/* 2026-11-13 → 11月13日 */
const fmtDate = (s) => {
  const m = /^(\d{4})-(\d{2})-(\d{2})$/.exec(String(s || ''));
  return m ? `${Number(m[2])}月${Number(m[3])}日` : String(s || '');
};

/* ---------------------------------------------------------------- 首页壁纸
   默认壁纸：深墨绿底 + 薄荷/金色极光辉光 + 细同心圆，跟白底薄荷绿的页面语言一致。
   用户可以在首页右上角换成相册里的照片（存在电脑上，见 /api/m/wallpaper）。 */
const HERO_ART = `<svg class="hero-art" viewBox="0 0 390 336" preserveAspectRatio="xMidYMid slice" aria-hidden="true">
  <defs>
    <linearGradient id="hwBase" x1="0" y1="0" x2="1" y2="1">
      <stop offset="0" stop-color="#0e2a2a"/>
      <stop offset=".52" stop-color="#143a3c"/>
      <stop offset="1" stop-color="#0a1b24"/>
    </linearGradient>
    <radialGradient id="hwMint" cx=".5" cy=".5" r=".5">
      <stop offset="0" stop-color="#5cf0bb" stop-opacity=".50"/>
      <stop offset=".58" stop-color="#2fbf9a" stop-opacity=".16"/>
      <stop offset="1" stop-color="#2fbf9a" stop-opacity="0"/>
    </radialGradient>
    <radialGradient id="hwGold" cx=".5" cy=".5" r=".5">
      <stop offset="0" stop-color="#ffd27d" stop-opacity=".34"/>
      <stop offset="1" stop-color="#ffd27d" stop-opacity="0"/>
    </radialGradient>
    <linearGradient id="hwVeil" x1="0" y1="0" x2="0" y2="1">
      <stop offset="0" stop-color="#04161b" stop-opacity=".38"/>
      <stop offset=".42" stop-color="#04161b" stop-opacity="0"/>
      <stop offset="1" stop-color="#03121a" stop-opacity=".66"/>
    </linearGradient>
  </defs>
  <rect width="390" height="336" fill="url(#hwBase)"/>
  <ellipse cx="74" cy="52" rx="152" ry="128" fill="url(#hwMint)"/>
  <ellipse cx="338" cy="226" rx="170" ry="142" fill="url(#hwGold)"/>
  <g fill="none" stroke="#a9f4d5" stroke-width="1">
    <circle cx="322" cy="84" r="58" opacity=".26"/>
    <circle cx="322" cy="84" r="86" opacity=".16"/>
    <circle cx="322" cy="84" r="116" opacity=".09"/>
  </g>
  <g fill="#e7fff4" opacity=".55">
    <circle cx="58" cy="126" r="1.5"/>
    <circle cx="112" cy="96" r="1.1"/>
    <circle cx="168" cy="132" r="1.3"/>
    <circle cx="248" cy="70" r="1"/>
    <circle cx="352" cy="140" r="1.4"/>
  </g>
  <rect width="390" height="336" fill="url(#hwVeil)"/>
</svg>`;

const ICON_BELL = `<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><path d="M18 9a6 6 0 1 0-12 0c0 4.2-1.7 5.4-1.7 5.4h15.4S18 13.2 18 9Z"/><path d="M10.2 18.8a2.1 2.1 0 0 0 3.6 0"/></svg>`;
const ICON_REFRESH = `<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.9" stroke-linecap="round" stroke-linejoin="round"><path d="M20 12a8 8 0 1 1-2.6-5.9"/><path d="M20 4.4v4.2h-4.2"/></svg>`;
const ICON_WALL = `<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><rect x="3.2" y="4.6" width="17.6" height="14.8" rx="3.2"/><circle cx="9" cy="10.2" r="1.7"/><path d="M4.6 16.8l4.4-4.1a1.8 1.8 0 0 1 2.4.05l3.1 3M14.2 15.4l1.9-1.7a1.8 1.8 0 0 1 2.4.05l1.4 1.3"/></svg>`;

let toastTimer = 0;
function toast(msg) {
  const el = $('#toast');
  el.textContent = msg;
  el.hidden = false;
  clearTimeout(toastTimer);
  toastTimer = setTimeout(() => { el.hidden = true; }, 2000);
}

function banner(msg) {
  const el = $('#banner');
  if (!msg) { el.hidden = true; el.textContent = ''; return; }
  el.textContent = msg;
  el.hidden = false;
}

/* ---------------------------------------------------------------- Action Sheet
   替掉浏览器原生 confirm()：原生弹窗在 WebView 里渲染成「桌面浏览器方框」，
   按钮是系统灰白矩形，和整个 iOS 界面完全不是一套东西 —— 这是「一眼看出是网页」
   的最强信号。这里按 iOS 的底部动作表重做一个。 */
function actionSheet(opts) {
  return new Promise((resolve) => {
    const mask = document.createElement('div');
    mask.className = 'as-mask';

    const wrap = document.createElement('div');
    wrap.className = 'as-wrap';

    const grp = document.createElement('div');
    grp.className = 'as-grp';
    if (opts.title) {
      const t = document.createElement('div');
      t.className = 'as-title';
      t.textContent = opts.title;
      grp.appendChild(t);
    }
    (opts.actions || []).forEach((a) => {
      const b = document.createElement('button');
      b.type = 'button';
      b.textContent = a.label;
      if (a.danger) b.classList.add('as-danger');
      /* run：在点击事件的同步栈里直接执行（iOS 要求 file input 的 click
         必须发生在用户手势的同一个调用栈，隔着 Promise 微任务会被静默拦掉） */
      b.addEventListener('click', () => {
        if (a.run) { close(null); a.run(); return; }
        close(a.value);
      });
      grp.appendChild(b);
    });

    const cancelGrp = document.createElement('div');
    cancelGrp.className = 'as-grp as-cancel';
    const cancel = document.createElement('button');
    cancel.type = 'button';
    cancel.textContent = opts.cancelText || '取消';
    cancel.addEventListener('click', () => close(null));
    cancelGrp.appendChild(cancel);

    wrap.appendChild(grp);
    wrap.appendChild(cancelGrp);
    mask.appendChild(wrap);
    document.body.appendChild(mask);

    // 点遮罩空白处 = 取消
    mask.addEventListener('click', (e) => { if (e.target === mask) close(null); });

    let closed = false;
    function close(v) {
      if (closed) return;
      closed = true;
      mask.classList.add('as-out');
      setTimeout(() => mask.remove(), 200);
      resolve(v);
    }
  });
}

/* 危险操作确认（删除类） */
async function confirmDestructive(title, detail, okLabel) {
  const v = await actionSheet({
    title: detail ? title + '\n' + detail : title,
    actions: [{ label: okLabel || '删除', value: true, danger: true }],
  });
  return v === true;
}

/* 状态栏样式跟着明暗走：深色时用 black-translucent（内容延伸到状态栏下、白字），
   浅色时用 default。原生 App 里这段 meta 不生效（由 iOS 端管），Web Clip 走这条。 */
function syncStatusBar() {
  if (!window.matchMedia) return;
  const dark = window.matchMedia('(prefers-color-scheme: dark)').matches;
  const st = document.querySelector('meta[name="apple-mobile-web-app-status-bar-style"]');
  if (st) st.setAttribute('content', dark ? 'black-translucent' : 'default');
  const th = document.querySelector('meta[name="theme-color"]');
  if (th) th.setAttribute('content', dark ? '#000000' : '#ffffff');
}
if (window.matchMedia) {
  const mq = window.matchMedia('(prefers-color-scheme: dark)');
  if (mq.addEventListener) mq.addEventListener('change', syncStatusBar);
  else if (mq.addListener) mq.addListener(syncStatusBar);   /* 老 Safari */
}

/* ---------------------------------------------------------------- 接口 */
async function api(path, method = 'GET', body) {
  const opt = { method, headers: {} };
  if (body !== undefined) {
    opt.headers['Content-Type'] = 'application/json';
    opt.body = JSON.stringify(body);
  }
  const r = await fetch(path, opt);
  if (r.status === 401) { location.replace('/m/login'); throw new Error('unauthorized'); }
  const d = await r.json().catch(() => ({ ok: false, msg: '响应异常' }));
  if (!r.ok && !d.msg) d.msg = '请求失败 ' + r.status;
  return { status: r.status, data: d };
}

/* 本地快照：走蜂窝 / 外网时一次请求要 1 秒上下，先用上次的数据把首屏画出来，
   再在后台拉新的替换。只有第一次安装是最慢的，之后打开基本是秒开。
   快照只是缓存，不参与任何写操作，过期或结构变了也只是退回「等待加载」。 */
const SNAP_KEY = 'wb_m_snap_v1';
function snapGet(k) {
  try {
    const all = JSON.parse(localStorage.getItem(SNAP_KEY) || '{}');
    return all[k] || null;
  } catch (e) { return null; }
}
function snapSet(k, v) {
  try {
    const all = JSON.parse(localStorage.getItem(SNAP_KEY) || '{}');
    all[k] = v;
    localStorage.setItem(SNAP_KEY, JSON.stringify(all));
  } catch (e) { /* 隐私模式 / 配额满：忽略 */ }
}

async function loadTodo() {
  try {
    const { status, data } = await api('/api/m/todo/bootstrap');
    if (status === 503) { state.online = false; banner(data.msg); return; }
    state.online = true;
    state.todo = data;
    snapSet('todo', data);
    banner('');
  } catch (e) {
    state.online = false;
    if (!state.todo) banner('连不上工作台，请确认电脑在线');
  }
}

async function loadApps() {
  try {
    const { data } = await api('/api/m/bootstrap');
    state.cards = data.cards || [];
    snapSet('cards', state.cards);
  } catch (e) { if (!state.cards) state.cards = []; }
}

/* 首页打招呼用的用户名（与网页同一套 wb_session，不额外发凭证） */
async function loadUser() {
  try {
    const { data } = await api('/api/m/v2/session');
    if (data && data.username) state.username = data.username;
  } catch (e) { /* 401 已由 api() 统一跳登录 */ }
}

/* ---------------------------------------------------------------- 首页壁纸
   壁纸存在电脑上（data/mobile/wallpaper.*），手机只持有带版本号的地址。
   上传前先在本地 canvas 缩到 ≤1600px，手机原图 8MB 也不会把隧道撑爆。 */
async function loadWall() {
  try {
    const { data } = await api('/api/m/wallpaper');
    state.wallUrl = (data && data.url) || '';
  } catch (e) { state.wallUrl = ''; }
}

function shrinkImage(file, maxSide, quality) {
  return new Promise((resolve, reject) => {
    const objUrl = URL.createObjectURL(file);
    const img = new Image();
    img.decoding = 'async';
    img.onload = () => {
      try {
        const scale = Math.min(1, maxSide / Math.max(img.width, img.height));
        const w = Math.max(1, Math.round(img.width * scale));
        const h = Math.max(1, Math.round(img.height * scale));
        const cv = document.createElement('canvas');
        cv.width = w; cv.height = h;
        const ctx = cv.getContext('2d');
        if (!ctx) throw new Error('canvas');
        /* JPEG 没有透明通道：先铺首页底色，透明 PNG 不会变黑块 */
        ctx.fillStyle = '#0e2a2a';
        ctx.fillRect(0, 0, w, h);
        ctx.drawImage(img, 0, 0, w, h);
        resolve(cv.toDataURL('image/jpeg', quality));
      } catch (e) { reject(e); } finally { URL.revokeObjectURL(objUrl); }
    };
    img.onerror = () => { URL.revokeObjectURL(objUrl); reject(new Error('decode')); };
    img.src = objUrl;
  });
}

async function uploadWall(file) {
  if (!file) { toast('请选择图片'); return; }
  /* 部分安卓文件管理器给的 type 是空的 / application/octet-stream，按扩展名兜底 */
  const isImg = /^image\//.test(file.type || '')
    || /\.(jpe?g|png|webp|gif|bmp|hei[cf])$/i.test(file.name || '');
  if (!isImg) { toast('请选择图片'); return; }
  /* 手机原图太大时先拦住：解码 48MP 照片可能直接把 WebView 内存打爆 */
  if (file.size > 25 * 1024 * 1024) {
    toast('图片太大，请先在相册里裁剪或压缩再试');
    return;
  }
  toast('正在处理图片…');
  let dataUrl;
  try {
    dataUrl = await shrinkImage(file, 1600, 0.85);
  } catch (e) {
    /* HEIC 在部分 WebView 里解不了（Safari 走相册上传一般会自动转 JPEG） */
    toast(/hei[cf]/i.test(file.type || '') || /\.hei[cf]$/i.test(file.name || '')
      ? 'HEIC 照片读不出来，请在相册里另存为 JPG 再试'
      : '这张图读不出来，换一张试试');
    return;
  }
  toast('正在上传壁纸…');
  const { data } = await api('/api/m/wallpaper', 'POST', { data: dataUrl });
  if (!data.ok) { toast(data.msg || '壁纸保存失败'); return; }
  state.wallUrl = data.url || '';
  render();
  toast('壁纸已更新');
}

/* 隐藏的相册入口只建一次：display:none 的 file input 在部分 WebView 里
   点不开，这里用「屏幕外 + opacity:0」保持可点击；value 置空才能重复选同一张。 */
let wallFileInput = null;
function pickWallpaper() {
  if (!wallFileInput) {
    const inp = document.createElement('input');
    inp.type = 'file';
    inp.accept = 'image/*';
    inp.style.cssText = 'position:fixed;left:-9999px;top:0;width:1px;height:1px;opacity:0';
    inp.addEventListener('change', () => {
      const f = inp.files && inp.files[0];
      inp.value = '';
      if (f) uploadWall(f);
    });
    document.body.appendChild(inp);
    wallFileInput = inp;
  }
  wallFileInput.value = '';
  wallFileInput.click();
}

/* 写操作统一入口：成功后按需重载待办数据并重绘 */
async function write(path, method, body, reload = true) {
  const { data } = await api(path, method, body);
  if (!data.ok) { toast(data.msg || '操作失败'); return null; }
  if (data.msg) toast(data.msg);
  if (reload) { await loadTodo(); render(); }
  return data;
}

/* ---------------------------------------------------------------- 首页 hero */
function hero() {
  const d = state.todo;
  const s = (d && d.stats) || {};
  const n = (v) => (v == null ? '–' : v);
  const name = state.username || '我的工作台';
  const date = d && d.today ? fmtDate(d.today) : '';
  return `<section class="hero${state.wallUrl ? ' has-photo' : ''}">
    ${state.wallUrl ? `<img class="hero-art hero-photo" src="${esc(state.wallUrl)}" alt="">` : HERO_ART}
    <div class="hero-top">
      <div class="avatar">${esc(name.slice(0, 1).toUpperCase())}</div>
      <div class="hero-id">
        <span class="hi">Hi, 欢迎回来${date ? ' · ' + esc(date) : ''}</span>
        <b>${esc(name)}</b>
      </div>
      <button class="hero-bell wall" id="btn-wall" aria-label="更换壁纸">${ICON_WALL}</button>
      <button class="hero-bell" id="btn-refresh" aria-label="刷新">
        ${ICON_BELL}${(s.overdue || 0) > 0 ? '<span class="nd"></span>' : ''}
      </button>
    </div>
    <div class="hero-cards">
      <div class="hcard"><span class="ic">📋</span><div><div class="k">未完成</div><div class="v">${n(s.open)} 项</div></div></div>
      <div class="hcard"><span class="ic">⏰</span><div><div class="k">今日到期</div><div class="v">${n(s.today_due)} 项</div></div></div>
      <div class="hcard"><span class="ic">⚠️</span><div><div class="k">已逾期</div><div class="v">${n(s.overdue)} 项</div></div></div>
      <div class="hcard"><span class="ic">🎯</span><div><div class="k">完成率</div><div class="v">${n(s.completion)}%</div></div></div>
    </div>
  </section>`;
}

/* 非首页 tab 的页头：日期小字 + 大标题 + 圆形刷新。
   二级页（笔记列表 / 遥控）在最左侧多一个返回按钮。 */
function pageHead(title, opts = {}) {
  const d = state.todo;
  const kick = opts.kick != null ? opts.kick : (d && d.today ? fmtDate(d.today) : '工作台');
  return `<header class="pagehead${opts.back ? ' has-back' : ''}">
    ${opts.back ? '<button class="round-btn back" id="btn-back" aria-label="返回">‹</button>' : ''}
    <div class="grow">
      <div class="kick">${esc(kick)}</div>
      <h1>${esc(title)}</h1>
    </div>
    ${opts.noRefresh ? '' : `<button class="round-btn" id="btn-refresh" aria-label="刷新">${ICON_REFRESH}</button>`}
  </header>`;
}

/* ---------------------------------------------------------------- 待办 */
function taskRow(t, opts = {}) {
  const due = t.overdue
    ? `<span class="pill bad">${esc(t.due_label)}</span>`
    : (t.due_label && t.due_label !== '无期限' ? `<span class="pill">${esc(t.due_label)}</span>` : '');
  const sub = [
    t.priority !== 'low' ? t.priority_label : '',
    t.grp && t.grp !== '默认' ? t.grp : '',
  ].filter(Boolean).join(' · ');
  return `<div class="row ${t.done ? 'done' : ''}">
    <button class="ricon pri-${esc(t.priority || 'low')} ${t.done ? 'on' : ''}"
            data-toggle="${t.id}" aria-label="完成">
      <span class="cb">✓</span>
    </button>
    <div class="grow" data-task="${t.id}">
      <div class="t">${esc(t.title)}</div>
      ${sub ? `<div class="s">${esc(sub)}</div>` : ''}
    </div>
    ${due}
    ${opts.compact ? '' : `<button class="del" data-del-task="${t.id}" aria-label="删除">✕</button>`}
  </div>`;
}

/* 任务 / 习惯 分段（原「打卡」tab 并进来） */
function segControl() {
  const seg = state.taskSeg;
  return `<div class="seg">
    <button class="${seg === 'task' ? 'on' : ''}" data-seg="task">任务</button>
    <button class="${seg === 'habit' ? 'on' : ''}" data-seg="habit">习惯</button>
  </div>`;
}

function renderTask() {
  const d = state.todo;
  const open = d ? (d.tasks || []).filter((t) => !t.done) : [];
  const done = d ? (d.tasks || []).filter((t) => t.done) : [];
  const plans = d ? (d.plans || []) : [];
  const body = state.taskSeg === 'habit' ? renderHabitBody() : `
  <section class="sec">
    <h2 class="sec-h">快速添加</h2>
    <div class="panel addrow">
      <input id="new-task" placeholder="要做什么？" enterkeyhint="done">
      <button class="addbtn" id="add-task" aria-label="添加">＋</button>
    </div>
  </section>

  <section class="sec">
    <h2 class="sec-h">未完成<span class="count">${open.length}</span></h2>
    <div class="panel list">${
      !d ? `<div class="empty">${state.online ? '加载中…' : '待办服务未运行'}</div>`
        : open.length ? open.map((t) => taskRow(t)).join('')
        : '<div class="empty"><span class="big">🎉</span>全部完成了，去休息一下吧</div>'
    }</div>
  </section>

  ${plans.length ? `<section class="sec">
    <h2 class="sec-h">计划进度</h2>
    <div class="panel bars">${plans.map((p) => `<div class="bar-item">
        <div class="k"><span>${esc(p.title)}</span><span>${p.progress}%</span></div>
        <div class="track"><div class="fill" style="width:${p.progress}%"></div></div>
      </div>`).join('')}</div>
  </section>` : ''}

  <section class="sec">
    <h2 class="sec-h">已完成<span class="count">${done.length}</span>
      <button class="more" data-show-done="1">${state.showDone ? '收起' : '查看'}</button>
    </h2>
    ${state.showDone
      ? `<div class="panel list">${done.length ? done.map((t) => taskRow(t)).join('')
          : '<div class="empty">还没有完成的任务</div>'}</div>`
      : ''}
  </section>

  <div class="pagefoot">数据来自电脑端工作台${d && d.today ? ' · ' + esc(d.today) : ''}</div>`;
  return `${pageHead('待办')}${segControl()}${body}`;
}

/* ---------------------------------------------------------------- 习惯（原打卡） */
function dailyRow(x) {
  return `<div class="row">
    <span class="ricon gold">${esc(x.icon || '✅')}</span>
    <div class="grow" data-checkin="${x.id}">
      <div class="t">${esc(x.title)}</div>
      <div class="s">${x.today_done ? '今天已完成' : '点一下签到'}</div>
    </div>
    ${x.streak ? `<span class="pill">🔥 ${x.streak} 天</span>` : ''}
    <button class="donebtn ${x.today_done ? 'on' : ''}" data-checkin="${x.id}" aria-label="签到">✓</button>
  </div>`;
}

function enabledDailies() {
  return (state.todo && (state.todo.dailies || []).filter((x) => x.enabled)) || [];
}

function renderHabitBody() {
  const d = state.todo;
  if (!d) {
    return `<section class="sec"><div class="panel list">
      <div class="empty">${state.online ? '加载中…' : '待办服务未运行'}</div>
    </div></section>`;
  }
  const items = enabledDailies();
  const hit = items.filter((x) => x.today_done).length;
  return `
  <section class="sec">
    <div class="panel statrow">
      <div class="ok"><b>${d.daily_done_today}</b><span>今日已打</span></div>
      <div><b>${items.length}</b><span>打卡项</span></div>
      <div><b>${(d.goals || []).length}</b><span>目标</span></div>
    </div>
  </section>

  <section class="sec">
    <h2 class="sec-h">点一下即签到<span class="count">${hit}/${items.length}</span></h2>
    <div class="panel list">${items.length ? items.map(dailyRow).join('')
      : '<div class="empty"><span class="big">🌱</span>还没有打卡项，去电脑上添加</div>'}</div>
  </section>`;
}

/* ---------------------------------------------------------------- 今日（默认落地页）
   聚合：待办前 3 条 + 习惯进度 + 最近笔记 + 应用速览 + 助手入口。
   写操作与其它页完全一致（复用 data-toggle / data-checkin）。 */
function habitStrip() {
  const items = enabledDailies();
  if (!items.length) return '<div class="empty">还没有习惯项，去电脑上添加</div>';
  return `<div class="habits">${items.map((x) => `
    <button class="habit ${x.today_done ? 'on' : ''}" data-checkin="${x.id}">
      <span class="hi">${esc(x.icon || '✅')}</span>
      <span class="ht">${esc(x.title)}</span>
      <span class="hs">${x.today_done ? '今日已签' : (x.streak ? '🔥 ' + x.streak + ' 天' : '签到')}</span>
    </button>`).join('')}</div>`;
}

function appGlance() {
  const cards = state.cards || [];
  if (!cards.length) return '<div class="empty">暂无已接入的应用</div>';
  return cards.slice(0, 3).map((a) => {
    const ms = ((a.data || {}).metrics || []).filter(Boolean);
    const m = ms[0];
    return `<div class="row" data-open-app="${esc(a.id)}">
      <span class="ricon ${a.running ? 'mint' : 'blue'}">${esc(a.icon)}</span>
      <div class="grow">
        <div class="t">${esc(a.name)}</div>
        <div class="s">${a.running ? '运行中' : '未运行'}${m ? ' · ' + esc(m.k) + ' ' + esc(m.v) : ''}</div>
      </div>
      <span class="chev">›</span>
    </div>`;
  }).join('');
}

function renderToday() {
  const d = state.todo;
  const tasks = d ? (d.tasks || []).filter((t) => !t.done) : [];
  /* 逾期 / 今天到期的排前面，最多露 3 条 */
  const rank = (t) => (t.overdue ? 0 : 1);
  const today = tasks.slice().sort((a, b) => rank(a) - rank(b)).slice(0, 3);
  const notes = d ? (d.notes || []).slice(0, 3) : [];
  const items = enabledDailies();
  const hit = items.filter((x) => x.today_done).length;

  return `${hero()}

  <section class="sec">
    <h2 class="sec-h">今日待办<span class="count">${tasks.length}</span>
      <button class="more" data-goto="task">全部 ›</button>
    </h2>
    <div class="panel list">${
      !d ? `<div class="empty">${state.online ? '加载中…' : '待办服务未运行'}</div>`
        : today.length ? today.map((t) => taskRow(t, { compact: true })).join('')
        : '<div class="empty"><span class="big">🎉</span>今天没有待办了</div>'
    }</div>
  </section>

  <section class="sec">
    <h2 class="sec-h">习惯<span class="count">${hit}/${items.length}</span>
      <button class="more" data-goto="habit">管理 ›</button>
    </h2>
    ${habitStrip()}
  </section>

  <section class="sec">
    <h2 class="sec-h">最近笔记
      <button class="more" data-goto="notes">更多 ›</button>
    </h2>
    <div class="panel list">${notes.length ? notes.map(noteRow).join('')
      : '<div class="empty"><span class="big">🗒️</span>还没有笔记</div>'}</div>
  </section>

  <section class="sec">
    <h2 class="sec-h">应用速览
      <button class="more" data-goto="app">全部 ›</button>
    </h2>
    <div class="panel list">${appGlance()}</div>
  </section>

  <section class="sec">
    <h2 class="sec-h">助手摘要</h2>
    <button class="panel pad agent-entry" data-goto="agent">
      <span class="ricon mint">✨</span>
      <div class="grow">
        <div class="t">让助手总结我今天</div>
        <div class="s">待办 · 资产 · 健康 · 资讯，一句话说清</div>
      </div>
      <span class="chev">›</span>
    </button>
  </section>

  <div class="pagefoot">数据来自电脑端工作台${d && d.today ? ' · ' + esc(d.today) : ''}</div>`;
}

/* ---------------------------------------------------------------- 笔记 */
function noteRow(n) {
  return `<div class="row" data-note="${n.id}">
    <span class="ricon ${n.pinned ? 'gold' : 'blue'}">${n.pinned ? '📌' : '📝'}</span>
    <div class="grow">
      <div class="t">${esc(n.display_title)}${n.has_ai ? ' ✨' : ''}</div>
      <div class="s">${esc(n.preview)}</div>
    </div>
    <span class="time">${esc(n.time_label)}</span>
  </div>`;
}

/* 笔记列表：二级页，从今日「最近笔记 › 更多」进入，返回回今日 */
function renderNotes() {
  const d = state.todo;
  const back = `${pageHead('笔记', { back: true })}`;
  if (!d) {
    return `${back}<section class="sec"><div class="panel list">
      <div class="empty">${state.online ? '加载中…' : '待办服务未运行'}</div>
    </div></section>`;
  }
  const notes = d.notes || [];
  return `${back}
  <section class="sec">
    <button class="bigbtn" id="new-note">＋ 新建笔记</button>
  </section>

  <section class="sec">
    <h2 class="sec-h">全部笔记<span class="count">${notes.length}</span></h2>
    <div class="panel list">${notes.length ? notes.map(noteRow).join('')
      : '<div class="empty"><span class="big">🗒️</span>还没有笔记</div>'}</div>
  </section>`;
}

/* ---------------------------------------------------------------- 应用 */
/* 分组顺序与设计文档一致；不在表里的应用落到「其他」，
   以后 apps.json 新加应用也不会被藏起来。 */
const APP_GROUPS = [
  { k: '金融', ids: ['finacal', 'tsp', 'assets', 'gongkao'] },
  { k: '生活', ids: ['health', 'weather', 'housing', 'events'] },
  { k: '效率', ids: ['media', 'hotlist', 'news', 'career', 'bookmarks', 'launcher'] },
  { k: '设备', ids: ['diskmaster', 'netmon', 'netguard', 'tvremote', 'gktv',
                    'black', 'password', 'accounts', 'feishu', 'authcenter'] },
];
const APP_GROUP_OF = {};
APP_GROUPS.forEach((g) => g.ids.forEach((id) => { APP_GROUP_OF[id] = g.k; }));

function appCard(a) {
  const c = a.data || {};
  /* 个别应用的卡片数据里会混进 null 条目（数据源缺项），过滤掉免得整页渲染中断 */
  /* 列表卡只放摘要（指标 + 2 行明细），完整 rows/bars/note 留给详情页，
     否则 25 个应用连成一万多像素的长列表，翻起来毫无意义 */
  const ms = (c.metrics || []).filter(Boolean).slice(0, 4);
  const rw = (c.rows || []).filter(Boolean).slice(0, 2);
  return `<article class="appcard" data-open-app="${esc(a.id)}">
    <div class="app-h">
      <span class="ricon ${a.running ? 'mint' : 'blue'}">${esc(a.icon)}</span>
      <div class="grow">
        <div class="nm">${esc(a.name)}</div>
        <div class="st">${a.running ? '运行中' : '未运行'}</div>
      </div>
      <span class="dot ${a.running ? 'on' : ''}"></span>
      <span class="chev">›</span>
    </div>
    ${ms.length ? `<div class="metrics">${ms.map((m) => `
      <div class="${esc(m.cls || '')}"><b>${esc(m.v)}</b><span>${esc(m.k)}</span></div>`).join('')}</div>` : ''}
    ${rw.length ? `<div class="rows">${rw.map((r) => `<div class="row">
        <div class="grow"><div class="t">${esc(r.l)}</div></div>
        <div class="r ${esc(r.s || '')}">${esc(r.r || '')}</div>
      </div>`).join('')}</div>` : ''}
  </article>`;
}

function renderApp() {
  if (state.cards === null) {
    return `${pageHead('应用')}
      <section class="sec"><div class="panel list"><div class="empty">加载中…</div></div></section>`;
  }
  if (!state.cards.length) {
    return `${pageHead('应用')}
      <section class="sec"><div class="panel list"><div class="empty">暂无已接入的应用</div></div></section>`;
  }
  const known = new Set();
  const groups = APP_GROUPS.map((g) => {
    const items = state.cards.filter((a) => g.ids.includes(a.id));
    g.ids.forEach((id) => known.add(id));
    return { k: g.k, items };
  });
  const rest = state.cards.filter((a) => !known.has(a.id));
  if (rest.length) groups.push({ k: '其他', items: rest });
  return `${pageHead('应用')}` + aiShortcut() + groups.filter((g) => g.items.length).map((g) => `
    <div class="appgroup">
      <h2 class="appgroup-h">${esc(g.k)}<span>${g.items.length}</span></h2>
      ${g.items.map(appCard).join('')}
    </div>`).join('');
}

/* 电脑端 AI 接力：这三款是外部安装的桌面程序（不在 apps.json），单独入口 */
function aiShortcut() {
  const apps = [['workbuddy', 'WorkBuddy'], ['qoder', 'Qoder CN'], ['minimax', 'MiniMax Code']];
  return `<section class="sec"><h2 class="sec-h">电脑端 AI<span class="count">手机接力</span></h2>
    <div class="panel list">${apps.map(([id, name]) => `<a class="row" href="/m/ai.html?app=${id}">
      <span class="ricon blue">AI</span>
      <div class="grow"><div class="t">${name}</div></div>
      <span class="chev">›</span>
    </a>`).join('')}</div>
    <div class="detail-note">查看电脑端当前对话，手机上输入，电脑同步执行</div>
  </section>`;
}

/* ---------------------------------------------------------------- 应用详情（二级）
   统一骨架：运行状态 → 指标 → 图表 → 明细 → 进度 → 脚注 → 操作。
   数据来自 /api/m/app/{id}（后端复用桌面 card_data），前端不做业务计算。 */

/* 局域网判定：公网走 Cloudflare 隧道只代理 /m 与 /api/m，子应用端口不可达，
   「在电脑打开」只在局域网内出现。 */
function isLan() {
  const h = location.hostname;
  return h === 'localhost' || h === '127.0.0.1' || h === '::1'
    || /^10\./.test(h) || /^192\.168\./.test(h) || /^172\.(1[6-9]|2\d|3[01])\./.test(h);
}

/* 零轴双向柱状图：金融看板近 30 天每日盈亏（红涨绿跌） */
function columnsBlock(col) {
  const pts = (col.points || []).filter((p) => p && p.v != null);
  if (pts.length < 2) return '';
  const max = Math.max(...pts.map((p) => Math.abs(Number(p.v) || 0)), 1);
  const cells = pts.map((p) => {
    const v = Number(p.v) || 0;
    const h = Math.max(3, Math.round(Math.abs(v) * 100 / max));
    const bar = `<i style="height:${h}%"></i>`;
    return `<div class="c"><div class="up">${v > 0 ? bar : ''}</div>
      <div class="dn">${v < 0 ? bar : ''}</div></div>`;
  }).join('');
  const first = pts[0].l || '';
  const last = pts[pts.length - 1].l || '';
  return `<section class="sec">
    <h2 class="sec-h">近 ${pts.length} 天盈亏</h2>
    <div class="panel"><div class="cols">${cells}</div>
      <div class="cols-x"><span>${esc(first)}</span><span>${esc(last)}</span></div></div>
  </section>`;
}

/* 迷你折线（健康体重曲线等），内联 SVG，不引图表库 */
function sparkBlock(sp) {
  const vals = (sp.values || []).map(Number).filter((v) => !isNaN(v));
  if (vals.length < 2) return '';
  const w = 320, h = 88, pad = 6;
  const min = Math.min(...vals), max = Math.max(...vals), span = (max - min) || 1;
  const pts = vals.map((v, i) => {
    const x = pad + i * (w - 2 * pad) / (vals.length - 1);
    const y = pad + (max - v) / span * (h - 2 * pad);
    return `${x.toFixed(1)},${y.toFixed(1)}`;
  }).join(' ');
  const area = `${pad},${h - pad} ${pts} ${w - pad},${h - pad}`;
  const dates = sp.dates || [];
  return `<section class="sec">
    <h2 class="sec-h">${esc(sp.label || '趋势')}</h2>
    <div class="panel pad sparkbox">
      <svg viewBox="0 0 ${w} ${h}" preserveAspectRatio="none" aria-hidden="true">
        <polygon points="${area}" fill="var(--app-mint)" opacity=".5"/>
        <polyline points="${pts}" fill="none" stroke="var(--app-mint-ink)"
                  stroke-width="2" stroke-linejoin="round" stroke-linecap="round"/>
      </svg>
      <div class="spark-x"><span>${esc(dates[0] || '')}</span>
        <span>${min.toFixed(1)} ~ ${max.toFixed(1)} ${esc(sp.unit || '')}</span>
        <span>${esc(dates[dates.length - 1] || '')}</span></div>
    </div>
  </section>`;
}

function sessionList(app) {
  const ss = app.sessions || [];
  if (!ss.length) {
    return `<section class="sec"><h2 class="sec-h">在线设备<span class="count">0</span></h2>
      <div class="panel list"><div class="empty">当前没有在线设备</div></div></section>`;
  }
  return `<section class="sec"><h2 class="sec-h">在线设备<span class="count">${ss.length}</span></h2>
    <div class="panel list">${ss.map((s) => {
      const ic = s.type === 'phone' ? '📱' : (s.type === 'tablet' ? '📲' : '💻');
      const sub = [s.model || s.os, s.last].filter(Boolean).join(' · ');
      return `<div class="row">
        <span class="ricon ${s.online ? 'mint' : 'blue'}">${ic}</span>
        <div class="grow">
          <div class="t">${esc(s.name)}${s.self ? ' · 本机' : ''}</div>
          <div class="s">${esc(sub)}</div>
        </div>
        ${s.self ? '<span class="pill plain">当前</span>'
          : `<button class="kickbtn" data-revoke="${esc(s.sid)}">吊销</button>`}
      </div>`;
    }).join('')}</div></section>`;
}

/* 密码查看授权：电脑端点「查看原值」后，验证码自动以弹窗推到手机上，
   不管当前停在哪个页签；密码本页里的「查看授权」列表仍然保留。 */
let pwRevealTimer = 0;
const pwAlertSeen = new Set();     /* 已提示并关闭过的请求，不再重复弹 */
let pwAlertRid = '';
let pwAlertTicker = 0;

function pwRevealsHtml() {
  const items = state.pwReveals || [];
  if (!items.length) {
    return '<div class="pw-hint">电脑端申请查看密码本原值时，这里会显示 6 位验证码。</div>';
  }
  return items.map((r) => `<div class="pw-reveal">
    <div class="pw-reveal-h"><b>${esc(r.scene)}</b><span>${esc(r.masked || '****')}</span></div>
    <div class="pw-reveal-code">${esc(r.code)}</div>
    <div class="pw-reveal-meta">电脑端正在请求查看 · <b>${Number(r.ttl) || 0}</b> 秒后失效</div>
  </div>`).join('');
}

function paintPwReveals() {
  const box = $('#pw-reveals');
  if (box) box.innerHTML = pwRevealsHtml();
}

function closePwAlert() {
  if (pwAlertRid) pwAlertSeen.add(pwAlertRid);
  pwAlertRid = '';
  if (pwAlertTicker) { clearInterval(pwAlertTicker); pwAlertTicker = 0; }
  const el = $('#pw-alert');
  if (el) el.remove();
}

function showPwAlert(item) {
  const old = $('#pw-alert');
  if (old) old.remove();
  if (pwAlertTicker) { clearInterval(pwAlertTicker); pwAlertTicker = 0; }
  pwAlertRid = item.rid;

  const left = Math.max(0, Number(item.ttl) || 0);
  const mask = document.createElement('div');
  mask.className = 'pw-alert-mask';
  mask.id = 'pw-alert';
  mask.innerHTML = `<div class="pw-alert-card" role="dialog" aria-modal="true">
      <div class="pw-alert-kicker">电脑端请求查看密码</div>
      <div class="pw-alert-scene">${esc(item.scene || '密码本')}<span>${esc(item.masked || '****')}</span></div>
      <div class="pw-alert-code">${esc(item.code)}</div>
      <div class="pw-alert-meta"><b id="pw-alert-ttl">${left}</b> 秒后失效 · 把它输入到电脑上的弹窗</div>
      <div class="pw-alert-acts">
        <button type="button" class="pw-alert-copy">复制验证码</button>
        <button type="button" class="pw-alert-ok">知道了</button>
      </div>
    </div>`;
  document.body.appendChild(mask);

  const ttlEl = $('#pw-alert-ttl', mask);
  pwAlertTicker = setInterval(() => {
    if (!ttlEl) return;
    const next = Math.max(0, Number(ttlEl.textContent) - 1);
    ttlEl.textContent = next;
    if (next <= 0) { clearInterval(pwAlertTicker); pwAlertTicker = 0; }
  }, 1000);

  $('.pw-alert-copy', mask).addEventListener('click', () => {
    const code = String(item.code || '');
    if (navigator.clipboard && navigator.clipboard.writeText) {
      navigator.clipboard.writeText(code).then(() => toast('验证码已复制'), () => toast(code));
    } else {
      toast(code);
    }
  });
  $('.pw-alert-ok', mask).addEventListener('click', closePwAlert);
}

async function loadPwReveals() {
  try {
    const { data } = await api('/api/m/app/password/reveals');
    if (!data.ok) return;
    const items = data.items || [];
    state.pwReveals = items;
    paintPwReveals();
    /* 新请求（还没提示过、也不是当前弹窗）→ 直接弹出来 */
    const fresh = items.filter((r) => r.rid && !pwAlertSeen.has(r.rid) && r.rid !== pwAlertRid);
    if (fresh.length) showPwAlert(fresh[fresh.length - 1]);
  } catch (e) { /* 网络抖动忽略，下一轮再试 */ }
}

function stopPwRevealPoll() {
  if (pwRevealTimer) { clearInterval(pwRevealTimer); pwRevealTimer = 0; }
}

/* 全局轮询：不依赖当前页签，手机在任何页面都能收到验证码 */
function startPwRevealPoll() {
  if (pwRevealTimer) return;
  loadPwReveals();
  pwRevealTimer = setInterval(() => {
    if (document.visibilityState !== 'visible') return;
    loadPwReveals();
  }, 8000);
}

function syncPwRevealPoll() {
  paintPwReveals();
}


function passwordBox() {
  const digits = state.pwDigits || 6;
  return `<section class="sec">
    <h2 class="sec-h">查看授权</h2>
    <div class="panel pad" id="pw-reveals">${pwRevealsHtml()}</div>
  </section>
  <section class="sec">
    <h2 class="sec-h">生成随机码</h2>
    <div class="panel pad pwbox">
      <input id="pw-key" type="password" placeholder="输入密钥（仅本次使用，不落库）"
             autocomplete="new-password" autocapitalize="off">
      <div class="pw-digits">
        ${[4, 6, 8].map((n) => `<button class="${digits === n ? 'on' : ''}"
          data-pw-digit="${n}">${n} 位</button>`).join('')}
        <button class="pwgo" data-pw-gen="1">生成并加密</button>
      </div>
      <div class="pw-out" id="pw-out">生成后显示数字码与密文，同时写入电脑端历史。</div>
    </div>
  </section>`;
}

/* ---------------------------------------------------------------- 明细区块（P2）
   后端 /api/m/app/{id} 的 extra 字段：金融/媒体/健康/磁盘四块的真实明细。
   只做展示，金额与大小只格式化，不做业务计算。 */
const fmtSize = (n) => {
  n = Number(n) || 0;
  const u = ['B', 'KB', 'MB', 'GB', 'TB'];
  let i = 0;
  while (n >= 1024 && i < u.length - 1) { n /= 1024; i += 1; }
  return (n >= 100 ? Math.round(n) : n.toFixed(1)) + u[i];
};
const fmtMoney = (n) => {
  n = Number(n) || 0;
  if (Math.abs(n) >= 1e8) return (n / 1e8).toFixed(2) + ' 亿';
  if (Math.abs(n) >= 1e4) return (n / 1e4).toFixed(1) + ' 万';
  return n.toFixed(0);
};
const ACTION_CN = { buy: '买入', sell: '卖出', BUY: '买入', SELL: '卖出' };

function extraFinacal(ex) {
  const acc = ex.account;
  const pos = ex.positions || [];
  const tr = ex.trades || [];
  const pred = ex.predictions || [];
  return `
  ${acc ? `<section class="sec"><h2 class="sec-h">模拟账户</h2>
    <div class="panel metrics big">
      <div><b>${fmtMoney(acc.cash)}</b><span>可用现金</span></div>
      <div><b>${fmtMoney(acc.init)}</b><span>初始资金</span></div>
      <div><b>${pos.length}</b><span>持仓</span></div>
    </div></section>` : ''}
  ${pos.length ? `<section class="sec"><h2 class="sec-h">持仓<span class="count">${pos.length}</span></h2>
    <div class="panel list rows">${pos.map((p) => `<div class="row">
      <div class="grow"><div class="t">${esc(p.name || p.symbol)}</div>
      <div class="s">${esc(String(p.symbol))} · ${p.qty} 股</div></div>
      <div class="r">成本 ${(Number(p.avg_cost) || 0).toFixed(2)}</div>
    </div>`).join('')}</div></section>` : ''}
  ${tr.length ? `<section class="sec"><h2 class="sec-h">最近成交<span class="count">${tr.length}</span></h2>
    <div class="panel list rows">${tr.map((t) => {
      const pnl = Number(t.pnl);
      const cls = pnl > 0 ? 'up' : (pnl < 0 ? 'down' : '');
      const pnlTxt = t.pnl == null ? '' : ` · ${pnl > 0 ? '+' : ''}${pnl.toFixed(0)}`;
      return `<div class="row">
        <div class="grow"><div class="t">${esc(t.name || t.symbol)}</div>
        <div class="s">${esc(String(t.trade_date || '').slice(5))} · ${esc(ACTION_CN[t.action] || t.action)} ${t.qty} 股</div></div>
        <div class="r ${cls}">${(Number(t.price) || 0).toFixed(2)}${pnlTxt}</div>
      </div>`;
    }).join('')}</div></section>` : ''}
  ${pred.length ? `<section class="sec"><h2 class="sec-h">涨停预测<span class="count">${esc(String(ex.predict_date || '').slice(5))}</span></h2>
    <div class="panel list rows">${pred.map((p) => `<div class="row">
      <div class="grow"><div class="t">${esc(p.name || p.symbol)}</div>
      <div class="s">${esc(String(p.symbol))} · 排名 ${p.rank}</div></div>
      <div class="r">${(Number(p.score) || 0).toFixed(3)}</div>
    </div>`).join('')}</div></section>` : ''}`;
}

function extraMedia(ex) {
  const arts = ex.articles || [];
  if (!arts.length) return '';
  return `<section class="sec"><h2 class="sec-h">最近文章<span class="count">${arts.length}</span></h2>
    <div class="panel list rows">${arts.map((a) => `<div class="row tappable" data-article="${esc(a.id)}">
      <div class="grow"><div class="t">${esc(a.title)}</div>
      <div class="s">${esc(String(a.created_at || '').slice(5, 10))} · ${a.status === 'published' ? '已发布' : '草稿'}</div></div>
      <span class="chev">›</span>
    </div>`).join('')}</div></section>
    <div class="detail-note">已发布 ${ex.published} 篇 · 草稿 ${ex.draft} 篇</div>`;
}

function extraHealth(ex) {
  const rec = ex.records || [];
  if (!rec.length) return '';
  return `<section class="sec"><h2 class="sec-h">最新记录</h2>
    <div class="panel list rows">${rec.map((r) => `<div class="row">
      <div class="grow"><div class="t">${esc(r.k)}</div></div>
      <div class="r">${esc(String(r.v))}${r.unit ? ' ' + esc(r.unit) : ''} · ${esc(String(r.date).slice(5))}</div>
    </div>`).join('')}</div></section>`;
}

function extraDisk(ex) {
  const cats = ex.categories || [];
  const files = ex.files || [];
  const run = ex.run;
  const total = cats.reduce((s, c) => s + (Number(c.bytes) || 0), 0);
  /* 与 system/diskmaster/classifier.py 的 CATEGORY_LABELS 同一套口径 */
  const CN = { system: '系统与程序', userdata: '用户数据', cache: '应用缓存',
               temp: '临时文件', recycle: '回收站', log: '日志',
               update: '系统更新残留', installer: '安装包/压缩包',
               swap: '休眠/页面文件', other: '其他' };
  return `
  ${cats.length ? `<section class="sec"><h2 class="sec-h">分类占用</h2>
    <div class="panel bars">${cats.map((c) => `<div class="bar-item">
      <div class="k"><span>${esc(CN[c.cat] || c.cat)} · ${fmtSize(c.bytes)}</span>
      <span>${Number(c.files).toLocaleString()} 个</span></div>
      <div class="track"><div class="fill" style="width:${total ? Math.round(c.bytes * 100 / total) : 0}%"></div></div>
    </div>`).join('')}</div></section>` : ''}
  ${files.length ? `<section class="sec"><h2 class="sec-h">最大文件<span class="count">${files.length}</span></h2>
    <div class="panel list rows">${files.map((f) => {
      const name = String(f.path || '').split(/[\\/]/).pop();
      return `<div class="row">
        <div class="grow"><div class="t">${esc(name)}</div>
        <div class="s">${esc(f.path)}</div></div>
        <div class="r">${fmtSize(f.size)}</div>
      </div>`;
    }).join('')}</div></section>` : ''}
  ${run ? `<div class="detail-note">上次扫描 ${esc(run.drive || '')} · ${
      run.mode === 'full' ? '全量' : '增量'} · ${Number(run.n_files || 0).toLocaleString()} 个文件 · ${
      fmtSize(run.n_bytes)}${run.finished_at ? ' · ' + new Date(run.finished_at * 1000).toLocaleDateString('zh-CN') : ''}</div>` : ''}`;
}

function extraBlocks(app) {
  const ex = app.extra || {};
  if (app.id === 'finacal' && ex.account !== undefined) return extraFinacal(ex);
  if (app.id === 'media' && ex.articles) return extraMedia(ex);
  if (app.id === 'health' && ex.records) return extraHealth(ex);
  if (app.id === 'diskmaster' && ex.categories) return extraDisk(ex);
  return '';
}

/* 各应用独有的操作区：只下放设计文档里明确的写操作，其余如实标「待接接口」 */
function appActions(app) {
  if (app.id === 'gongkao') {
    return `<section class="sec"><button class="bigbtn" data-gk-open="1">打开手机版公考助手</button>
      <div class="detail-note">推荐岗位 · 岗位检索 · 随机练习 · 错题本 · 考试时间线（与电脑端共用同一份数据）</div>
    </section>`;
  }
  if (app.id === 'tvremote') {
    return `<section class="sec"><button class="bigbtn" data-remote-open="1">打开遥控面板</button></section>`;
  }
  if (app.id === 'password') return passwordBox();
  if (app.id === 'authcenter') return sessionList(app);
  if (app.id === 'black') {
    return `<section class="sec"><div class="tipbox">熄屏是电脑上的整屏遮罩，需要在电脑端点击（待接接口）。</div></section>`;
  }
  if (app.id === 'gktv') {
    return `<section class="sec"><div class="tipbox">投屏开关依赖电脑上的 ADB 环境，移动端暂只读（待接接口）。</div></section>`;
  }
  return '';
}

function renderAppDetail() {
  const app = state.app;
  if (!app) {
    const tip = state.appLoading ? '加载中…' : '加载失败，点右上角刷新重试';
    return `${pageHead('应用', { back: true, kick: '应用详情' })}
      <section class="sec"><div class="panel list"><div class="empty">${tip}</div></div></section>`;
  }
  const c = app.data || {};
  const ex = app.extra || {};
  const ms = (c.metrics || []).filter(Boolean);
  /* 媒体卡片 rows 是「今天已发布」的短列表，已有最近文章明细时不重复列一遍 */
  const rw = (app.id === 'media' && (ex.articles || []).length)
    ? [] : (c.rows || []).filter(Boolean);
  const bars = (c.bars || []).filter(Boolean);
  /* 健康卡片 spark 只取 14 点，明细里有全量体重曲线时用全量 */
  const spark = (ex.series && (ex.series.values || []).length >= 2) ? ex.series : c.spark;
  /* ring（环形占比）在手机上没有圆环组件，退化成同款进度条；
     已经有同名 bar 的应用（如房价监测同时给了 bars）就不重复加 */
  if (c.ring && c.ring.pct != null) {
    const label = c.ring.label || '完成度';
    if (!bars.some((b) => b.k === label)) bars.unshift({ k: label, pct: c.ring.pct });
  }
  const kick = `${APP_GROUP_OF[app.id] || '应用'} · ${app.running ? '运行中' : '未运行'}`;
  const url = app.port ? `http://${location.hostname}:${app.port}` : '';
  return `${pageHead(app.name, { back: true, kick })}
  ${!app.running && !app.hosted ? `<section class="sec"><div class="panel pad offbox">
      <div class="t">${esc(app.name)} 当前未运行</div>
      <div class="s">启动由电脑上的工作台完成，通常几秒钟。</div>
      <button class="bigbtn" data-launch-app="${esc(app.id)}">启动应用</button>
    </div></section>` : ''}
  ${ms.length ? `<section class="sec"><div class="panel metrics big">${ms.map((m) => `
    <div class="${esc(m.cls || '')}"><b>${esc(m.v)}</b><span>${esc(m.k)}</span></div>`).join('')}</div></section>` : ''}
  ${c.columns ? columnsBlock(c.columns) : ''}
  ${spark ? sparkBlock(spark) : ''}
  ${rw.length ? `<section class="sec"><h2 class="sec-h">明细<span class="count">${rw.length}</span></h2>
    <div class="panel list rows">${rw.map((r) => {
      const tappable = r.id ? ' tappable' : '';
      const attr = r.id ? ` data-article="${esc(r.id)}"` : '';
      const chev = r.id ? '<span class="chev">›</span>' : '';
      return `<div class="row${tappable}"${attr}>
        <div class="grow"><div class="t">${esc(r.l)}</div></div>
        <div class="r ${esc(r.s || '')}">${esc(r.r || '')}</div>${chev}
      </div>`;
    }).join('')}</div></section>` : ''}
  ${bars.length ? `<section class="sec"><h2 class="sec-h">进度</h2>
    <div class="panel bars">${bars.map((b) => `
      <div class="bar-item"><div class="k"><span>${esc(b.k)}</span><span>${b.pct}%</span></div>
      <div class="track"><div class="fill" style="width:${b.pct}%"></div></div></div>`).join('')}</div>
  </section>` : ''}
  ${c.note ? `<div class="detail-note">${esc(c.note)}</div>` : ''}
  ${extraBlocks(app)}
  ${appActions(app)}
  <section class="sec detail-actions">
    <button class="bigbtn" data-refresh-app="1">刷新数据</button>
    ${url && isLan() ? `<a class="ghostbtn" href="${esc(url)}" target="_blank" rel="noopener">在电脑打开</a>` : ''}
  </section>
  <div class="pagefoot">数据来自电脑端工作台${state.appAt ? ' · ' + esc(state.appAt) : ''}</div>`;
}

async function loadAppDetail() {
  const id = state.appId;
  if (!id) return;
  state.appLoading = true;
  try {
    const { data } = await api('/api/m/app/' + encodeURIComponent(id));
    /* 用户可能已经点了别的应用，晚到的响应不能覆盖当前页 */
    if (state.appId !== id) return;
    state.appLoading = false;
    if (!data.ok) { toast(data.msg || '加载失败'); render(); return; }
    state.app = data.app;
    state.appAt = data.updated_at || '';
    /* 详情里的运行状态回写给列表卡片，返回应用页时立刻是最新的 */
    const card = (state.cards || []).find((a) => a.id === id);
    if (card) { card.running = data.app.running; card.data = data.app.data; }
  } catch (e) {
    if (state.appId !== id) return;
    state.appLoading = false;
    render();
    return;
  }
  render();
}

function openApp(id) {
  state.sub = 'app';
  state.appId = id;
  state.app = null;
  state.appLoading = true;
  window.scrollTo(0, 0);
  render();
  loadAppDetail();
}

/* ---------------------------------------------------------------- 电视遥控 */
/* 走 /api/m/tvremote/* 代理（子应用只听 127.0.0.1，手机直连不到）。
   遥控页只渲染一次，之后靠 updateRemoteHead() 改文字 —— 重绘会把按钮换掉，
   手指还没离开就点空了。 */
let rmTimer = 0;
let rmPowerAt = 0;          // 电源二次确认
let rmHoldDelay = 0, rmHoldTimer = 0;

function renderRemote() {
  const r = state.remote;
  const on = !!(r && r.connected);
  return `${pageHead('控制电视', { back: true, kick: '助手 · 快捷指令' })}
  <div class="rm-status ${on ? 'on' : 'off'}">
    <span class="rm-dot"></span>
    <span class="rm-line" id="rm-line">${r ? (on ? esc(r.focus_label || '已连接') : '电视未连接') : '连接中…'}</span>
    <span class="rm-vol" id="rm-vol">${r && r.volume != null ? '音量 ' + r.volume + (r.muted ? ' 静音' : '') : ''}</span>
  </div>

  <div class="rm-pwrow">
    <button class="rm-pw" data-rmkey="power"><i></i>电源</button>
    <button class="rm-mini" data-rmaction="home">回桌面</button>
  </div>

  <div class="rm-dpad">
    <button class="rm-dir up"    data-rmkey="up">▲</button>
    <button class="rm-dir left"  data-rmkey="left">◀</button>
    <button class="rm-ok"        data-rmkey="ok">OK</button>
    <button class="rm-dir right" data-rmkey="right">▶</button>
    <button class="rm-dir down"  data-rmkey="down">▼</button>
  </div>

  <div class="rm-row3">
    <button data-rmkey="back">返回</button>
    <button data-rmkey="home">主页</button>
    <button data-rmkey="menu">菜单</button>
  </div>

  <div class="rm-row3">
    <button data-rmkey="prev">上一</button>
    <button data-rmkey="play_pause">播放</button>
    <button data-rmkey="next">下一</button>
  </div>

  <div class="rm-two">
    <div class="rm-stack">
      <button data-rmkey="vol_up">音量 ＋</button>
      <button class="sm" data-rmkey="mute">静音</button>
      <button data-rmkey="vol_down">音量 －</button>
    </div>
    <div class="rm-stack">
      <button data-rmkey="ch_up">频道 ＋</button>
      <button class="sm" data-rmaction="sources">信号源</button>
      <button data-rmkey="ch_down">频道 －</button>
    </div>
  </div>

  <div class="rm-shot">
    <button data-rmshot="1">抓取电视画面</button>
    <div class="rm-shotbox" id="rm-shotbox"></div>
  </div>

  <p class="rm-tip">按住方向键可连发 · 关机后 ADB 会断，只能拿实体遥控器唤醒</p>`;
}

function updateRemoteHead() {
  const r = state.remote;
  if (!r) return;
  const box = $('.rm-status'), line = $('#rm-line'), vol = $('#rm-vol');
  if (!box || !line) return;
  box.classList.toggle('on', !!r.connected);
  box.classList.toggle('off', !r.connected);
  line.textContent = r.connected ? (r.focus_label || '已连接') : '电视未连接';
  if (vol) vol.textContent = r.volume != null ? '音量 ' + r.volume + (r.muted ? ' 静音' : '') : '';
}

async function loadRemote() {
  try {
    const { data } = await api('/api/m/tvremote/status');
    state.remote = data;
  } catch (e) {
    state.remote = { connected: false, focus_label: '连不上工作台' };
  }
  updateRemoteHead();
}

function startRemotePoll() {
  stopRemotePoll();
  rmTimer = setInterval(loadRemote, 4000);
}
function stopRemotePoll() { clearInterval(rmTimer); rmTimer = 0; }

function pressRemote(key, btn, silent) {
  if (key === 'power') {
    const now = Date.now();
    if (now - rmPowerAt < 2600) { rmPowerAt = 0; }
    else {
      rmPowerAt = now;
      toast('再点一次确认关机（之后遥控会失效）');
      return;
    }
  }
  if (!silent && btn) { btn.classList.add('hit'); setTimeout(() => btn.classList.remove('hit'), 130); }
  // 音量/静音先本地算一下，4s 轮询回来再以真实值校正 ——
  // 否则按完要等一轮才看到数字变，会以为没生效。
  const r = state.remote;
  if (r) {
    if (key === 'vol_up' || key === 'vol_down') {
      if (r.volume != null) r.volume = Math.max(0, Math.min(100, r.volume + (key === 'vol_up' ? 1 : -1)));
    } else if (key === 'mute') {
      r.muted = !r.muted;
    }
    updateRemoteHead();
  }
  api('/api/m/tvremote/key', 'POST', { key }).then(({ data }) => {
    if (!data.ok) toast(data.error || data.msg || '按键失败');
  }).catch(() => toast('连不上工作台'));
}

function actionRemote(name) {
  api('/api/m/tvremote/action', 'POST', { action: name }).then(({ data }) => {
    if (!data.ok) toast(data.error || data.msg || '操作失败');
  }).catch(() => toast('连不上工作台'));
}

async function shotRemote() {
  const box = $('#rm-shotbox');
  if (!box) return;
  box.innerHTML = '<span class="rm-wait">正在从电视抓取，约 20 秒…</span>';
  const { data } = await api('/api/m/tvremote/shot', 'POST', {});
  if (!data.ok) { box.innerHTML = '<span class="rm-wait">触发失败</span>'; return; }
  const t0 = Date.now();
  while (Date.now() - t0 < 70000) {
    await new Promise((r) => setTimeout(r, 2000));
    let s;
    try { s = (await api('/api/m/tvremote/status')).data.shot; } catch (e) { continue; }
    if (!s) continue;
    if (s.state === 'ok' && s.ts) {
      box.innerHTML = `<img src="/api/m/tvremote/shot?t=${s.ts}" alt="电视画面">`;
      toast('画面已更新');
      return;
    }
    if (s.state === 'error') { box.innerHTML = '<span class="rm-wait">抓取失败：' + esc(s.error || '') + '</span>'; return; }
  }
  box.innerHTML = '<span class="rm-wait">抓取超时</span>';
}

/* ---------------------------------------------------------------- 渲染 */
function render() {
  /* 遥控是助手进来的全屏页：隐藏底栏，返回回助手 */
  document.body.classList.toggle('no-tab', state.tab === 'remote');
  if (state.sub === 'app') { view.innerHTML = renderAppDetail(); syncPwRevealPoll(); return; }
  if (state.sub === 'notes') { view.innerHTML = renderNotes(); syncPwRevealPoll(); return; }
  const html = { today: renderToday, task: renderTask, app: renderApp, remote: renderRemote }[state.tab];
  view.innerHTML = (html || renderToday)();
  syncPwRevealPoll();
  const bar = $('#tabbar');
  if (bar) [...bar.children].forEach((x) => x.classList.toggle('on', x.dataset.tab === state.tab));
}

/* ---------------------------------------------------------------- 笔记编辑面板 */
let editing = null;      // 当前编辑的笔记（新建时为 {id:0}）

function openNote(id) {
  if (!state.todo) { toast('待办服务未连接'); return; }
  const n = id ? (state.todo.notes || []).find((x) => x.id === id) : { id: 0, title: '', content: '', ai_result: '' };
  if (!n) return;
  editing = n;
  const sheet = $('#sheet');
  sheet.innerHTML = `
    <div class="sheet-h">
      <button id="n-cancel">取消</button>
      <span class="mid">${n.id ? '编辑笔记' : '新建笔记'}</span>
      <button id="n-save"><b>保存</b></button>
    </div>
    <div class="sheet-b">
      <input class="title" id="n-title" placeholder="标题（可留空）" value="${esc(n.title)}">
      <textarea id="n-content" placeholder="写点什么…">${esc(n.content)}</textarea>
      ${n.id ? `<div class="ai-row">
        <button data-ai="summary">AI 摘要</button>
        <button data-ai="todo">提取待办</button>
        <button data-ai="polish">润色</button>
      </div>` : ''}
      ${n.ai_result ? `<div class="ai-box" id="n-ai">${esc(n.ai_result)}</div>` : ''}
      ${n.id ? `<button id="n-del" class="delnote">删除这篇笔记</button>` : ''}
    </div>`;
  sheet.hidden = false;
}

function closeNote() { editing = null; $('#sheet').hidden = true; $('#sheet').innerHTML = ''; }

$('#sheet').addEventListener('click', async (e) => {
  const t = e.target.closest('button');
  if (!t) return;
  if (t.id === 'n-cancel') { closeNote(); return; }
  if (t.id === 'n-save') {
    const body = { title: $('#n-title').value.trim(), content: $('#n-content').value };
    if (!body.title && !body.content.trim()) { toast('内容不能为空'); return; }
    t.disabled = true;
    const d = editing.id
      ? await write(`/api/m/todo/notes/${editing.id}`, 'PATCH', body)
      : await write('/api/m/todo/notes', 'POST', body);
    t.disabled = false;
    if (d) closeNote();
    return;
  }
  if (t.id === 'n-del') {
    if (!await confirmDestructive('删除笔记', '删除后无法恢复，确定删除这篇笔记？')) return;
    if (await write(`/api/m/todo/notes/${editing.id}`, 'DELETE')) closeNote();
    return;
  }
  const mode = t.dataset.ai;
  if (mode) {
    // 先落盘当前编辑内容，再让后端按「设置 → 模型配置」的渠道分析
    const label = t.textContent;
    t.disabled = true; t.textContent = '分析中…';
    await api(`/api/m/todo/notes/${editing.id}`, 'PATCH',
      { title: $('#n-title').value.trim(), content: $('#n-content').value });
    const { data } = await api(`/api/m/todo/notes/${editing.id}/analyze`, 'POST', { mode });
    t.disabled = false; t.textContent = label;
    if (!data.ok) { toast(data.msg || '分析失败'); return; }
    await loadTodo(); render();
    const id = editing.id;
    closeNote(); openNote(id);
  }
});

/* ---------------------------------------------------------------- 交互 */
/* 切一级 tab：清掉二级页、回到顶部、按需拉数据 */
async function goTab(tab, seg) {
  state.tab = tab;
  state.sub = null;
  state.appId = null;
  state.app = null;
  if (seg) state.taskSeg = seg;
  window.scrollTo(0, 0);
  render();
  if (tab === 'app' && state.cards === null) { await loadApps(); render(); }
  if (tab === 'remote') {
    await loadRemote();
    updateRemoteHead();
    startRemotePoll();
  } else {
    stopRemotePoll();     // 切走就停，别让手机在后台一直发请求
  }
}

window.addEventListener('pagehide', stopPwRevealPoll);

view.addEventListener('click', async (e) => {
  const el = e.target.closest('[data-toggle],[data-checkin],[data-note],[data-del-task],[data-show-done],[data-task],[data-rmkey],[data-rmaction],[data-rmshot],[data-article],[data-seg],[data-goto],[data-open-app],[data-refresh-app],[data-remote-open],[data-launch-app],[data-revoke],[data-pw-digit],[data-pw-gen],[data-gk-open]');
  if (!el) return;
  const d = el.dataset;
  if (d.seg) { state.taskSeg = d.seg; render(); return; }
  if (d.goto) {
    const g = d.goto;
    if (g === 'agent') { location.href = '/m/agent'; return; }
    if (g === 'notes') { state.sub = 'notes'; window.scrollTo(0, 0); render(); return; }
    if (g === 'habit') { await goTab('task', 'habit'); return; }
    await goTab(g);
    return;
  }
  /* 文章行比整张卡片更具体，先判 data-article */
  if (d.article) { location.href = '/m/article?id=' + encodeURIComponent(d.article); return; }
  if (d.openApp) { openApp(d.openApp); return; }
  if (d.gkOpen) { location.href = '/m/gongkao.html'; return; }
  if (d.refreshApp) { await loadAppDetail(); toast('已刷新'); return; }
  if (d.remoteOpen) { location.href = '/m/?tab=remote'; return; }
  if (d.launchApp) {
    const name = state.app ? state.app.name : '应用';
    const v = await actionSheet({ title: `启动「${name}」？`, actions: [{ label: '启动', value: true }] });
    if (v !== true) return;
    el.disabled = true;
    const { data } = await api(`/api/m/app/${encodeURIComponent(d.launchApp)}/launch`, 'POST', {});
    if (!data.ok) { el.disabled = false; toast(data.error || data.msg || '启动失败'); return; }
    toast('已启动');
    await loadAppDetail();
    return;
  }
  if (d.revoke) {
    if (!await confirmDestructive('吊销会话', '该设备会立即退出登录，确定吊销？', '吊销')) return;
    const { data } = await api('/api/m/app/authcenter/revoke', 'POST', { sid: d.revoke });
    if (!data.ok) return void toast(data.msg || '操作失败');
    toast('已吊销该会话');
    await loadAppDetail();
    return;
  }
  if (d.pwDigit) {
    state.pwDigits = Number(d.pwDigit);
    const box = el.closest('.pw-digits');
    if (box) [...box.querySelectorAll('[data-pw-digit]')].forEach((b) => b.classList.toggle('on', b === el));
    return;
  }
  if (d.pwGen) {
    const input = $('#pw-key');
    const key = input ? input.value.trim() : '';
    if (!key) return void toast('请先输入密钥');
    const out = $('#pw-out');
    el.disabled = true;
    const { data } = await api('/api/m/app/password/generate', 'POST',
      { key, digits: state.pwDigits || 6 });
    el.disabled = false;
    const item = (data.items || [])[0];
    if (!data.ok || !item) { if (out) out.textContent = data.msg || '生成失败'; return; }
    if (out) {
      out.innerHTML = `<div class="pw-line"><b>${esc(item.plain)}</b><span>数字码</span></div>
        <div class="pw-line cipher"><b>${esc(item.cipher)}</b><span>密文</span></div>
        <div class="pw-hint">已写入电脑端历史 · 密钥只在本次请求中使用</div>`;
    }
    toast('已生成');
    return;
  }
  if (d.rmkey) return void pressRemote(d.rmkey, el);
  if (d.rmaction) return void actionRemote(d.rmaction);
  if (d.rmshot) return void shotRemote();
  if (d.toggle) return void write(`/api/m/todo/tasks/${d.toggle}/toggle`, 'POST', undefined);
  if (d.checkin) return void write(`/api/m/todo/dailies/${d.checkin}/checkin`, 'POST', undefined);
  if (d.delTask) {
    if (await confirmDestructive('删除任务', '确定删除这条任务？')) write(`/api/m/todo/tasks/${d.delTask}`, 'DELETE');
    return;
  }
  if (d.note) return void openNote(Number(d.note));
  if (d.showDone) { state.showDone = !state.showDone; render(); return; }
});

view.addEventListener('keydown', (e) => {
  if (e.target.id === 'new-task' && e.key === 'Enter') addTask();
});

view.addEventListener('click', (e) => {
  if (e.target.id === 'add-task') addTask();
  if (e.target.id === 'new-note') openNote(0);
});

/* 遥控方向键长按连发（手机上长按不会触发 click，所以用 touch 事件单开一条路） */
function stopRmHold() {
  clearTimeout(rmHoldDelay);
  clearInterval(rmHoldTimer);
  rmHoldDelay = rmHoldTimer = 0;
}
view.addEventListener('touchstart', (e) => {
  const b = e.target.closest('[data-rmkey]');
  if (!b) return;
  const k = b.dataset.rmkey;
  if (!['up', 'down', 'left', 'right'].includes(k)) return;
  stopRmHold();
  rmHoldDelay = setTimeout(() => {
    rmHoldTimer = setInterval(() => pressRemote(k, b, true), 300);
  }, 550);
}, { passive: true });
// 注意别监听 touchmove 来停连发：手指按住时几像素抖动就会触发，长按会一直被打断
['touchend', 'touchcancel'].forEach((ev) =>
  view.addEventListener(ev, stopRmHold, { passive: true }));

async function addTask() {
  const input = $('#new-task');
  const title = input.value.trim();
  if (!title) return;
  input.disabled = true;
  const d = await write('/api/m/todo/tasks', 'POST', { title });
  input.disabled = false;
  if (!d) { input.focus(); return; }
  // render() 已重绘，重新取一次元素并聚焦，方便连续录入
  const next = $('#new-task');
  if (next) { next.value = ''; next.focus(); }
}

$('#tabbar').addEventListener('click', async (e) => {
  const b = e.target.closest('button');
  if (!b) return;
  if (b.dataset.tab === 'agent') { location.href = '/m/agent'; return; }
  await goTab(b.dataset.tab);
});

/* 返回按钮：遥控回助手，其余二级页回上一级 */
document.addEventListener('click', (e) => {
  if (!e.target.closest('#btn-back')) return;
  if (state.tab === 'remote') { location.href = '/m/agent'; return; }
  if (state.sub) {
    state.sub = null;
    state.appId = null;
    state.app = null;
    window.scrollTo(0, 0);
    render();
    return;
  }
  goTab('today');
});

/* 壁纸按钮：相册选图 / 恢复默认（只有换过图才给恢复项）
   选图走 run（同步触发 input.click()），不要改成 await 后再点，iOS 会当非手势拦截。 */
document.addEventListener('click', async (e) => {
  if (!e.target.closest('#btn-wall')) return;
  const v = await actionSheet({
    title: '首页壁纸',
    actions: [
      { label: '从相册选择', run: pickWallpaper },
      ...(state.wallUrl ? [{ label: '恢复默认壁纸', value: 'reset', danger: true }] : []),
    ],
  });
  if (v !== 'reset') return;
  const { data } = await api('/api/m/wallpaper', 'DELETE');
  if (!data.ok) { toast(data.msg || '恢复失败'); return; }
  state.wallUrl = '';
  render();
  toast('已恢复默认壁纸');
});

/* 刷新按钮在 hero / 页头里，随 tab 重绘 —— 用事件委托，不重复绑定 */
document.addEventListener('click', async (e) => {
  const btn = e.target.closest('#btn-refresh');
  if (!btn || btn.classList.contains('spin')) return;
  btn.classList.add('spin');
  if (state.sub === 'app') { await loadAppDetail(); toast('已刷新'); return; }
  if (state.tab === 'app') await loadApps();
  else if (state.tab === 'remote') await loadRemote();
  else {
    await loadTodo();
    if (state.tab === 'today') await loadApps();
  }
  render();
  toast('已刷新');
});

/* 从后台切回时刷新（手机上常驻页面，数据容易过期） */
document.addEventListener('visibilitychange', async () => {
  if (document.visibilityState !== 'visible') { stopRemotePoll(); return; }
  loadPwReveals();          /* 回到前台立刻补一次，验证码不延迟 */
  if ($('#sheet').hidden === false) return;
  await loadTodo();
  if (state.tab === 'remote') {
    await loadRemote();
    updateRemoteHead();
    startRemotePoll();
    return;
  }
  if (state.tab !== 'app') render();
});

(async function start() {
  syncStatusBar();
  const q = new URLSearchParams(location.search);
  if (q.get('tab') === 'remote') state.tab = 'remote';
  /* 先用上次的快照画一屏（外网/蜂窝下省掉 1 秒白等），后台再拉最新的替换 */
  state.todo = snapGet('todo');
  state.cards = snapGet('cards') || null;
  if (state.todo) render();
  await Promise.all([loadTodo(), loadUser(), loadWall()]);
  render();
  startPwRevealPoll();
  if (state.tab === 'remote') {
    await loadRemote();
    updateRemoteHead();
    startRemotePoll();
    return;
  }
  /* 应用速览晚一步补：先让首屏出来，别被 /api/m/bootstrap 拖住 */
  if (state.tab === 'today' && !state.sub) {
    await loadApps();
    if (state.tab === 'today' && !state.sub) render();
  }
})();
