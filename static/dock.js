/* ============================================================
   个人工作台前端 · dock.js
   原则：所有数据来自后端接口，前端只渲染 JSON，不做业务运算。
   接口不可达时进入“演示数据”模式（便于预览 UI）。
   ============================================================ */
'use strict';

/* ---------------- 会话过期兜底 ----------------
   工作台所有来源都要登录（鉴权网关在 server.py）。会话过期后任何 /api/* 都会
   回 401 —— 在这里统一接管：整页跳登录页并带上原地址，登录完送回来。
   只拦本页面的请求；iframe 里子应用的请求走它们自己的窗口，不经这个补丁。 */
(() => {
  const _fetch = window.fetch.bind(window);
  window.fetch = async (...args) => {
    const r = await _fetch(...args);
    if (r && r.status === 401) {
      const url = typeof args[0] === 'string' ? args[0] : (args[0] && args[0].url) || '';
      if (!url.includes('/api/auth/')) {          // 登录接口自己的 401（密码错）原样返回
        const next = encodeURIComponent(location.pathname + location.search);
        location.replace('/login?next=' + next);
      }
    }
    return r;
  };
})();

/* ---------------- 演示数据（仅后端不可用时） ---------------- */
const DEMO_APPS = [
  { id: 'control_center', name: '控制中台', icon: '🎛️', color: '#339af0', url: 'http://127.0.0.1:5900',  port: 5900,  enabled: true,  running: true,  description: '统一管理全部子项目' },
  { id: 'todo',           name: '待办事项', icon: '📝', color: '#7048e8', url: 'http://127.0.0.1:58004', port: 58004, enabled: true,  running: true,  description: '个人任务清单与提醒' },
  { id: 'media',          name: '媒体发帖平台', icon: '📣', color: '#ff6b6b', url: 'http://127.0.0.1:8899', port: 8899, enabled: false, running: false, description: '多平台自动发帖' },
  { id: 'finacal',        name: '金融看板', icon: '📈', color: '#4dabf7', url: 'http://127.0.0.1:57777', port: 57777, enabled: false, running: false, description: '行情与模拟持仓' },
  { id: 'health',         name: '健康管理', icon: '❤️', color: '#f06595', url: 'http://127.0.0.1:58002', port: 58002, enabled: false, running: false, description: '体检/运动/睡眠' },
  { id: 'housing',        name: '房价监测', icon: '🏠', color: '#f59f00', url: 'http://127.0.0.1:9001',  port: 9001,  enabled: false, running: false, description: '二手房价格走势' },
  { id: 'career',         name: '职业系统', icon: '💼', color: '#845ef7', url: 'http://127.0.0.1:57878', port: 57878, enabled: false, running: false, description: '职位信息流' },
  { id: 'assets',         name: '资产盘点', icon: '💰', color: '#0ca678', url: 'http://127.0.0.1:58001', port: 58001, enabled: false, running: false, description: '净资产报表' },
  { id: 'accounts',       name: '账号管理', icon: '🔐', color: '#4263eb', url: 'http://127.0.0.1:58003', port: 58003, enabled: false, running: false, description: '账号凭据管理' },
];
const DEMO_TODO = {
  ok: true, updated_at: '预览', db: 'todo.db',
  stats: { total: 25, open: 18, done: 7, today_due: 2, overdue: 3, high_open: 4, completion: 28 },
  recent: [
    { id: 1, title: '完成工作台 Dock 悬停放大动效', priority: 'high', due: '2026-08-28', priority_label: '高', overdue: true,  due_label: '逾期 08-28' },
    { id: 2, title: '整理个人子项目端口清单',       priority: 'mid',  due: '2026-08-29', priority_label: '中', overdue: false, due_label: '今天' },
    { id: 3, title: '复习夏普比率与最大回撤',       priority: 'mid',  due: '2026-08-30', priority_label: '中', overdue: false, due_label: '08-30' },
    { id: 4, title: '给健康看板加睡眠趋势图',       priority: 'low',  due: '',           priority_label: '低', overdue: false, due_label: '无期限' },
  ],
  goals: { total: 10, done: 4 },
  plans: [{ title: '个人工作台 v1', progress: 60 }],
  dailies: { enabled: 5, done_today: 2, items: [{ id: 1, title: '晨跑', icon: '🏃', done: true }] },
  groups: [{ grp: '默认', open_n: 8 }],
};

const state = {
  apps: [], demo: false,
  windows: {},              // id -> {el, minimized, app}
  zTop: 100, launching: {},
  launchpad: false,         // 程序坞图标的全屏应用面板是否打开
};

const $ = (s, p = document) => p.querySelector(s);
const dark = c => c; // 颜色加深由 CSS 渐变叠加完成
/* 应用图标优先级：SVG（tools/gen_icons.py 生成，128x128 满幅 squircle）> PNG（logo 图适配）> emoji。
   SVG 优先的理由：矢量图标在 Dock 放大/高分屏下不糊，且整套配色/圆角统一；
   PNG 只在没有同名 SVG 时才用（自定义 icon_id 走这条路，无需改代码）。 */
const iconId = a => (a && (a.icon_id || a.id)) || '';
const ICON_VER = '?v=9';   // 缓存破坏：改了图标样式就 bump，否则浏览器复用旧图
function fallbackIcon(img, id, emoji) {
  // 阶梯：.svg → .png → emoji（用 data-fb 记住进度，避免两者都缺时无限 404）
  const step = img.dataset.fb || '0';
  if (step === '0') { img.dataset.fb = '1'; img.src = '/static/icons/' + id + '.png' + ICON_VER; return; }
  img.outerHTML = '<span class="emoji">' + emoji + '</span>';
}
const tileArt = a => `<img class="tile-img" src="/static/icons/${iconId(a)}.svg${ICON_VER}" alt="" draggable="false"
  onerror="fallbackIcon(this,'${iconId(a)}','${a.icon}')">`;
// 应用窗口标题栏（外壳）图标：与 Dock 同源
const winArt = a => {
  const id = iconId(a);
  return `<img class="win-ico" src="/static/icons/${id}.svg${ICON_VER}" alt="" draggable="false"
    onerror="fallbackIcon(this,'${id}','${a.icon}')">`;
};
// 内建功能入口（程序坞 / 设置）固定用 SVG 图标
const builtinArt = id => `<img class="tile-img" src="/static/icons/${id}.svg${ICON_VER}" alt="" draggable="false">`;

/* ============================================================
   数据加载
   ============================================================ */
async function loadApps() {
  try {
    const r = await fetch('/api/apps', { cache: 'no-store' });
    const j = await r.json();
    state.apps = j.apps; state.demo = false;
  } catch {
    state.apps = JSON.parse(JSON.stringify(DEMO_APPS)); state.demo = true;
  }
  $('#mb-demo').classList.toggle('hidden', !state.demo);
  renderDock();
}

async function pollApps() {
  if (state.demo) return;
  try {
    const j = await (await fetch('/api/apps', { cache: 'no-store' })).json();
    // apps.json 改了（新增/删掉子应用）→ 重画 Dock，别让人以为「注册了却没出现」
    const sig = list => list.map(x => x.id).join(',');
    const idsChanged = sig(j.apps) !== sig(state.apps);
    state.apps = j.apps;
    if (idsChanged) renderDock();
    else updateDockDots();
  } catch { /* 忽略轮询失败 */ }
}

/* ============================================================
   Dock（弹跳 / 指示点 / 应用名 / Tooltip / 右键菜单）
   ============================================================ */
/* 悬停只显示名字（Tooltip），不做放大动效——常驻逐帧动画会持续触发
   强制布局，白白消耗 CPU；去掉后图标尺寸完全由 CSS 决定。 */
let dockItems = [];

/* 按应用 id 取 Dock 条目 */
const entryOf = id => dockItems.find(x => x.app && x.app.id === id);

/* 图标右上角角标（目前只有待办：未完成条数）。后端 /api/dock/badges 只做一次 COUNT */
let dockBadges = {};

/* ============================================================
   程序坞快捷方式 = 用户上次选定的列表（从 Dock 移除 / 加回）
   ------------------------------------------------------------
   Dock 现在塞了 30+ 个图标，一屏放不下也找不到常用应用。
   macOS 的做法是右键 Dock 图标 →「从程序坞移除」，应用仍在
   Launchpad 里，随时能加回来。

   存储沿用桌面卡片那套：权威副本在后端 data/setting/ui.json
   （uiPrefSet），localStorage 只是本地缓存 —— 换浏览器 /
   换入口（Chrome ↔ Edge、--app 窗口 ↔ 普通标签页）看到的是同一套。

   wb_dock_visible 是显式白名单：只有列表里的应用才进 Dock。
   刷新、重开、重启工作台都保持用户上次选的样子；后注册的新应用
   不会自动挤进来（仍在程序坞面板里，右键可加回）。
   只影响 Dock 入口，不影响应用本身与桌面卡片。
   ============================================================ */
const DOCK_HIDDEN_KEY = 'wb_dock_hidden';        // 旧版：记录「被移除」的 id，仅用于首次迁移
const DOCK_VISIBLE_KEY = 'wb_dock_visible';      // 新版：显式记录用户选中的 Dock 列表（有序）

/* Dock 列表 = 用户上次选定的「显式白名单」：
   · 移除/加回哪个应用，就写哪个，刷新/换浏览器/重启后保持原样；
   · 新注册的应用**不会自动挤进 Dock**（仍在程序坞面板里，右键即可加回）；
   · 老数据（wb_dock_hidden）在首次启动时折算成显式列表，迁移只做一次。 */
function dockVisibleIds() {
  try {
    const raw = localStorage.getItem(DOCK_VISIBLE_KEY);
    if (raw === null) return null;
    const v = JSON.parse(raw);
    return Array.isArray(v) ? v.filter(x => typeof x === 'string') : null;
  } catch { return null; }
}
function setDockVisible(ids) {
  uiPrefSet(DOCK_VISIBLE_KEY, JSON.stringify(ids));
}
function dockHiddenIds() {
  try {
    const v = JSON.parse(localStorage.getItem(DOCK_HIDDEN_KEY) || '[]');
    return Array.isArray(v) ? v.filter(x => typeof x === 'string') : [];
  } catch { return []; }
}
/* 取当前 Dock 列表；首次运行/老用户升级时按旧「隐藏名单」折算并落盘。 */
function currentDockIds() {
  const saved = dockVisibleIds();
  if (saved) return saved;
  const hidden = dockHiddenIds();
  const ids = state.apps.filter(a => !hidden.includes(a.id) && !a.internal).map(a => a.id);
  if (!state.demo) setDockVisible(ids);        // 离线示例模式不落盘，避免污染真实列表
  return ids;
}
function isDockVisible(id) { return currentDockIds().includes(id); }
/* hide=true 移出 Dock；hide=false 加回。改完立刻重画（图标数变了，Dock 要重新居中）。 */
function toggleDockHidden(id, hide) {
  if (!id) return;
  const list = currentDockIds();
  const next = hide ? list.filter(x => x !== id)
                    : (list.includes(id) ? list : list.concat([id]));
  setDockVisible(next);
  renderDock();
  const a = state.apps.find(x => x.id === id);
  toast(a ? a.icon : '🚀', a ? a.name : '程序坞',
        hide ? '已从程序坞移除，可从程序坞面板加回' : '已添加到程序坞');
}
function restoreAllDockItems() {
  const all = state.apps.filter(a => !a.internal).map(a => a.id);
  const shown = currentDockIds().filter(id => all.includes(id)).length;
  const n = all.length - shown;
  if (!n) return;
  setDockVisible(all);
  renderDock();
  toast('🚀', '程序坞', `已恢复 ${n} 个快捷方式`);
}

function renderDock() {
  const dock = $('#dock');
  dock.innerHTML = '';
  dockItems = [];

  const addItem = (a, opts = {}) => {
    const item = document.createElement('div');
    item.className = 'dock-item' + (a.running ? ' running' : '') + (a.enabled ? '' : ' disabled') +
                     (opts.builtin ? ' builtin ' + opts.builtin : '');
    item.dataset.id = a.id;
    item.innerHTML = `<div class="dock-tile">${opts.builtin ? builtinArt(a.id) : tileArt(a)}</div>` +
                     `<div class="dock-dot"></div><div class="dock-badge hidden"></div>`;
    dock.appendChild(item);
    const entry = { el: item, tile: $('.dock-tile', item), app: a };
    dockItems.push(entry);
    const idx = dockItems.length - 1;

    item.addEventListener('mouseenter', () => scheduleTooltip(idx, a));
    item.addEventListener('mouseleave', hideTooltip);
    if (opts.builtin === 'launchpad') {
      // 程序坞：点击开合，无右键菜单与运行指示点
      item.addEventListener('click', toggleLaunchpad);
      item.addEventListener('contextmenu', e => e.preventDefault());
    } else if (opts.builtin === 'settings') {
      // 设置（内建应用）：点击打开 / 聚焦窗口
      item.addEventListener('click', toggleSettings);
      item.addEventListener('contextmenu', e => e.preventDefault());
    } else {
      item.addEventListener('click', () => onDockClick(a));
      item.addEventListener('contextmenu', e => {
        e.preventDefault();
        showContextMenu(e, a, { extra: dockMenuExtra(a), anchor: 'dock' });
      });
    }
    return entry;
  };

  // Dock 最左侧固定「程序坞」（macOS Launchpad 同款位置与聚合网格图标），
  // 其右为内建「设置」（macOS 系统设置风格，含控制中台迁移来的应用启停管理）。
  addItem({ id: 'launchpad', name: '程序坞', icon: '🚀', enabled: true }, { builtin: 'launchpad' });
  addItem(SETTINGS_APP, { builtin: 'settings' });
  // Dock 严格按用户上次选定的列表渲染（有序）；被移除的应用仍在 Launchpad 里，随时能加回
  currentDockIds().forEach(id => {
    const a = state.apps.find(x => x.id === id);
    if (a && !a.internal) addItem(a);          // internal = 后台服务，不单独占 Dock 入口
  });

  updateDockDots();
  applyDockBadges(dockBadges);        // 重画后把已知角标补回去，别等下一轮轮询
}

/* Dock 图标右键菜单的「程序坞」那一段 */
function dockMenuExtra(a) {
  if (!a || !a.id) return [];
  return [{ sep: true },
          isDockVisible(a.id)
            ? { t: '从程序坞移除', fn: () => toggleDockHidden(a.id, true) }
            : { t: '添加到程序坞', fn: () => toggleDockHidden(a.id, false) }];
}

/* Dock 空白处右键：批量把移除过的快捷方式加回来。
   逐个从 Launchpad 加回太麻烦 —— 移多了要能一键复原。 */
$('#dock').addEventListener('contextmenu', e => {
  if (e.target.closest('.dock-item')) return;    // 图标自己有菜单
  e.preventDefault();
  const ids = currentDockIds();
  const n = state.apps.filter(a => !a.internal && !ids.includes(a.id)).length;
  if (!n) return;                                 // 没有移除过就不给菜单
  showContextMenu(e, { id: 'dock', name: '程序坞', icon: '🚀' }, {
    onlyExtra: true,
    anchor: 'dock',
    extra: [{ t: `恢复已移除的快捷方式（${n}）`, fn: restoreAllDockItems }],
  });
});

function applyDockBadges(map) {
  dockBadges = map || {};
  dockItems.forEach(it => {
    const el = it.el.querySelector('.dock-badge');
    if (!el) return;
    const n = Number(dockBadges[it.app.id] || 0);
    if (n > 0) {
      el.textContent = n > 99 ? '99+' : String(n);
      el.classList.remove('hidden');
    } else {
      el.textContent = '';
      el.classList.add('hidden');
    }
  });
}
async function loadDockBadges() {
  if (state.demo) return;
  try {
    const j = await (await fetch('/api/dock/badges', { cache: 'no-store' })).json();
    applyDockBadges(j.badges || {});
  } catch { /* 角标失败不影响桌面 */ }
}

function updateDockDots() {
  dockItems.forEach(it => {
    if (!it.app) return;
    const a = state.apps.find(x => x.id === it.app.id) || it.app;
    it.app = a;
    // macOS 语义：圆点 = 已在工作台打开过该应用窗口（含最小化）；关闭窗口即熄灭。
    // 服务是否在后台运行由应用卡片右上角的圆点表达，两者含义不同。
    it.el.classList.toggle('running', !!state.windows[a.id]);
    it.el.classList.toggle('disabled', !a.enabled);
  });
}

/* --- Tooltip --- */
let tooltipIdx = null, tooltipTimer = null;
function scheduleTooltip(idx, app) {
  tooltipIdx = idx;
  clearTimeout(tooltipTimer);
  tooltipTimer = setTimeout(() => {                 // 名称只在这里显示：悬停约 300ms 浮现气泡
    $('#tooltip-text').textContent = app.name + (app.enabled ? '' : '（即将上线）');
    $('#tooltip').classList.add('show');
    positionTooltip();
  }, 300);
}
function positionTooltip() {
  const it = dockItems[tooltipIdx];
  if (!it) return;
  const r = it.el.getBoundingClientRect();
  const t = $('#tooltip');
  t.style.left = (r.left + r.width / 2) + 'px';
  t.style.top = (r.top - 8) + 'px';
}
function hideTooltip() {
  tooltipIdx = null; clearTimeout(tooltipTimer);
  $('#tooltip').classList.remove('show');
}

/* --- 点击：占位提示 / 启动（弹跳直到就绪） --- */
function onDockClick(a) {
  // 应用可能被用户「从程序坞移除」——此时 Dock 里没有条目，但 Launchpad 仍要能打开它。
  // tile 只用于点击/弹跳动效，不能因为它不存在就直接 return（那会让被移除的应用彻底打不开）。
  const tile = entryOf(a.id)?.tile || null;
  if (tile) {
    tile.classList.add('clicked');
    setTimeout(() => tile.classList.remove('clicked'), 140);
  }
  if (a.hosted) {                          // 内建应用：没有独立页面，打开对应设置分区
    openBuiltinPage(a.id);
    return;
  }
  if (!a.enabled) {
    // 占位应用：轻弹一次 + 通知
    if (tile) {
      tile.classList.add('bouncing');
      tile.style.animationIterationCount = '1';
      setTimeout(() => { tile.classList.remove('bouncing'); tile.style.animationIterationCount = ''; }, 700);
    }
    toast(a.icon, a.name, '该应用尚未接入工作台，敬请期待');
    return;
  }
  if (state.windows[a.id]) {
    const w = state.windows[a.id];
    if (w.minimized) restoreWindow(a.id); else focusWindow(a.id);
    return;
  }
  launchApp(a);
}

async function launchApp(a) {
  if (state.launching[a.id]) return;
  state.launching[a.id] = true;
  const tile = entryOf(a.id)?.tile;
  tile?.classList.add('bouncing');           // macOS：弹跳直到启动完成
  try {
    if (state.demo) {
      await new Promise(r => setTimeout(r, 900));
      a.running = true; updateDockDots();
    } else {
      const r = await fetch(`/api/apps/${a.id}/launch`, { method: 'POST' });
      const j = await r.json();
      if (!j.ok) throw new Error(j.error || '启动失败');
    }
    tile?.classList.remove('bouncing');
    openWindow(a);
  } catch (e) {
    tile?.classList.remove('bouncing');
    toast(a.icon, a.name, e.message, '⚠️');
  } finally {
    state.launching[a.id] = false;
  }
}

/* ============================================================
   应用窗口（macOS 交通灯 / 拖拽 / 最小化 Genie 近似 / 最大化）
   ============================================================ */
/* 窗口从对应 Dock 图标位置缩放打开（scale-in），程序坞/设置等内建窗口复用 */
function animateWindowFromTile(w, id) {
  const tile = entryOf(id)?.el;
  if (!tile) return;
  const tr = tile.getBoundingClientRect(), wr = w.getBoundingClientRect();
  const dx = (tr.left + tr.width / 2) - (wr.left + wr.width / 2);
  const dy = (tr.top + tr.height / 2) - (wr.top + wr.height / 2);
  w.classList.add('win-open-anim');
  w.style.transform = `translate(${dx}px, ${dy}px) scale(.08)`;
  w.style.opacity = '0';
  requestAnimationFrame(() => requestAnimationFrame(() => {
    w.style.transform = 'none'; w.style.opacity = '1';
    setTimeout(() => w.classList.remove('win-open-anim'), 450);
  }));
}

// 刷新按钮的样式跟着 dock.js 走：这个按钮是这里动态插进标题栏的，
// 样式放同一个文件里，改的时候不用两处对齐（launcher 的 CSS 文件里找不到它）。
function ensureWinRefreshStyle() {
  if (document.getElementById('win-refresh-style')) return;
  const style = document.createElement('style');
  style.id = 'win-refresh-style';
  style.textContent = `
    .win-titlebar { position: relative; }
    .win-refresh {
      position: absolute; right: 10px; top: 50%; transform: translateY(-50%);
      width: 26px; height: 26px; padding: 0;
      display: flex; align-items: center; justify-content: center;
      border: none; border-radius: 50%;
      background: rgba(255,255,255,.13); color: var(--wb-win-title, rgba(255,255,255,.85));
      cursor: pointer; -webkit-app-region: no-drag;
      transition: background .15s ease, color .15s ease, transform .15s ease;
    }
    .win-refresh:hover { background: rgba(120,120,128,.2); color: #0a84ff; }
    .win-refresh:active { transform: translateY(-50%) scale(.9); }
    .win-refresh.spinning svg { animation: win-refresh-spin .7s linear; }
    @keyframes win-refresh-spin { from { transform: rotate(0) } to { transform: rotate(360deg) } }
    /* 标题栏右侧的「当前是谁」：所有子应用窗口共用一处，不在各应用里各做一套 */
    .win-who {
      position: absolute; right: 44px; top: 50%; transform: translateY(-50%);
      display: inline-flex; align-items: center; gap: 6px; height: 22px; padding: 0 9px 0 3px;
      border-radius: 11px; background: rgba(255,255,255,.13);
      font-size: 11.5px; line-height: 1; color: var(--wb-win-title, rgba(255,255,255,.85));
      /* 绝对定位 + flex + overflow 一起用时 shrink-to-fit 会把文字压成 0，必须显式按内容取宽 */
      width: max-content; max-width: 160px; white-space: nowrap; pointer-events: none;
    }
    .win-who i {
      width: 16px; height: 16px; border-radius: 50%; flex: none;
      background: var(--wb-win-title, rgba(255,255,255,.85)); color: rgba(40,40,46,.95);
      font-style: normal; font-weight: 600; font-size: 9.5px;
      display: grid; place-items: center;
    }
    .win-who span { flex: 0 0 auto; overflow: hidden; text-overflow: ellipsis; }
    .app-window.inactive .win-who { opacity: .6; }
  `;
  document.head.appendChild(style);
}

/* ---------------- 当前用户（窗口标题栏） ----------------
   身份只有一份事实源：主进程 /api/auth/me。子应用自己要显示时走各自的 /identity
   （system/_shared/wb_identity.py），这里只是窗口外壳上的一枚标识。 */
let wbMe = null;

async function loadWho() {
  if (state.demo) return;
  try {
    const d = await (await fetch('/api/auth/me', { cache: 'no-store' })).json();
    wbMe = (d && d.username) ? d : null;
  } catch (e) { wbMe = null; }
  document.querySelectorAll('.app-window').forEach(paintWho);
}

function paintWho(w) {
  const box = w.querySelector('.win-who');
  if (!box) return;
  if (!wbMe) { box.hidden = true; return; }
  const name = String(wbMe.username || '');
  const initial = Array.from(name.trim())[0] || '?';
  const last = (wbMe.last_login_at || '').replace('T', ' ');
  box.hidden = false;
  box.innerHTML = `<i>${esc(initial.toUpperCase())}</i><span>${esc(name)}</span>`;
  box.title = name + (wbMe.role === 'admin' ? '（管理员）' : '') + (last ? '\n上次登录 ' + last : '');
}

function openWindow(a) {
  ensureWinRefreshStyle();
  const layer = $('#windows-layer');
  const w = document.createElement('div');
  w.className = 'app-window';
  const W = Math.min(1150, innerWidth - 120), H = Math.min(760, innerHeight - 175);
  const n = Object.keys(state.windows).length;
  w.style.width = W + 'px'; w.style.height = H + 'px';
  w.style.left = Math.max(70, (innerWidth - W) / 2 + n * 30 - 30) + 'px';
  w.style.top = Math.max(46, (innerHeight - 110 - H) / 2 + n * 26 - 20) + 'px';
  w.innerHTML = `
    <div class="win-titlebar">
      <div class="traffic">
        <span class="tl tl-close" title="关闭"></span>
        <span class="tl tl-min" title="最小化"></span>
        <span class="tl tl-max" title="最大化"></span>
      </div>
      <div class="win-title">${winArt(a)} ${a.name}</div>
      <span class="win-who" hidden></span>
      <button class="win-refresh" title="刷新该应用（重新加载页面）" aria-label="刷新">
        <svg viewBox="0 0 20 20" width="15" height="15" fill="none" stroke="currentColor"
             stroke-width="1.7" stroke-linecap="round" stroke-linejoin="round">
          <path d="M16.2 6.6A7 7 0 1 0 17 10"/>
          <path d="M16.6 3.2v3.6h-3.6"/>
        </svg>
      </button>
    </div>
    <div class="win-body">
      <div class="win-spinner">
        <div class="ios-bar" style="--c1:${a.color || '#0a84ff'};--c2:${a.color || '#5ac8fa'}"><i></i></div>
        <div class="ios-label">${a.name}</div>
      </div>
      ${state.demo ? `<div class="win-fallback"><span class="big">${a.icon}</span>
        <span class="msg">演示模式：未连接工作台后端，无法嵌入应用界面</span>
        <span class="msg" style="font-size:12px;color:#999">运行 gongzuotai/launch.vbs 后将在此直接打开 ${a.url}</span></div>`
        : `<iframe src="${a.url}" referrerpolicy="no-referrer" allow="clipboard-write; clipboard-read"></iframe>`}
    </div>`;
  layer.appendChild(w);

  const rec = { el: w, app: a, minimized: false, maxed: false, prevRect: null };
  state.windows[a.id] = rec;
  paintWho(w);                 // 身份可能已加载好，也可能还是隐藏态（loadWho 到位后统一补）
  updateDockDots();
  focusWindow(a.id);

  // 从 Dock 图标位置打开（scale-in）
  animateWindowFromTile(w, a.id);

  // iframe 加载完成：进度条快速补满 → 淡出移除（一次性填充，不回滑）
  const iframe = $('iframe', w);
  const finishSpin = () => {
    const spinner = $('.win-spinner', w);
    if (!spinner) return;
    const bar = $('i', $('.ios-bar', w) || spinner);
    if (bar) { bar.style.animation = 'none'; bar.style.transition = 'transform .18s ease'; bar.style.transform = 'scaleX(1)'; }
    spinner.classList.add('done');
    setTimeout(() => spinner.remove(), 280);
  };
  if (iframe) iframe.addEventListener('load', finishSpin);
  else setTimeout(finishSpin, 400);

  // 标题栏右侧的刷新按钮：重新载入这个 app 的页面
  // 用改 src（带时间戳）而不是 contentWindow.location.reload()——
  // 各 app 在不同端口上，跨源访问 contentWindow.location 会直接抛异常。
  const refreshBtn = $('.win-refresh', w);
  if (refreshBtn) {
    refreshBtn.addEventListener('mousedown', (e) => e.stopPropagation());  // 别触发标题栏拖动
    refreshBtn.addEventListener('click', (e) => {
      e.stopPropagation();
      const frame = $('iframe', w);
      if (!frame) return;
      refreshBtn.classList.add('spinning');
      setTimeout(() => refreshBtn.classList.remove('spinning'), 700);
      const base = a.url;
      frame.src = base + (base.indexOf('?') >= 0 ? '&' : '?') + '_r=' + Date.now();
    });
  }

  // 交通灯
  $('.tl-close', w).addEventListener('click', e => { e.stopPropagation(); closeWindow(a.id); });
  $('.tl-min', w).addEventListener('click', e => { e.stopPropagation(); minimizeWindow(a.id); });
  $('.tl-max', w).addEventListener('click', e => { e.stopPropagation(); toggleMaximize(a.id); });
  // 拖拽 + 聚焦
  makeDraggable(w, $('.win-titlebar', w), rec);
  w.addEventListener('mousedown', () => focusWindow(a.id));
}

function focusWindow(id) {
  const rec = state.windows[id];
  if (!rec) return;
  rec.el.style.zIndex = ++state.zTop;
  state.focused = id;
  $('#mb-app').textContent = rec.app.name;
  // 非激活窗口交通灯变灰（macOS 同款）
  Object.values(state.windows).forEach(r => r.el.classList.toggle('inactive', r !== rec));
}

function makeDraggable(w, bar, rec) {
  bar.addEventListener('mousedown', e => {
    if (e.target.closest('.tl')) return;
    const sx = e.clientX, sy = e.clientY;
    const ol = parseFloat(w.style.left), ot = parseFloat(w.style.top);
    bar.classList.add('dragging');
    const move = ev => {
      if (rec.maxed) return;
      w.style.left = Math.min(innerWidth - 80, Math.max(-w.offsetWidth + 120, ol + ev.clientX - sx)) + 'px';
      w.style.top = Math.min(innerHeight - 60, Math.max(30, ot + ev.clientY - sy)) + 'px';
    };
    const up = () => { bar.classList.remove('dragging');
      removeEventListener('mousemove', move); removeEventListener('mouseup', up); };
    addEventListener('mousemove', move); addEventListener('mouseup', up);
  });
  bar.addEventListener('dblclick', e => { if (!e.target.closest('.tl')) toggleMaximize(rec.app.id); });
}

/* 最小化：窗口压扁缩向 Dock 图标（Genie 近似） */
function minimizeWindow(id) {
  const rec = state.windows[id];
  if (!rec || rec.minimized) return;
  const tile = entryOf(id)?.el;
  const wr = rec.el.getBoundingClientRect();
  let dx = 0, dy = 0;
  if (tile) {
    const tr = tile.getBoundingClientRect();
    dx = (tr.left + tr.width / 2) - (wr.left + wr.width / 2);
    dy = (tr.top + tr.height / 2) - (wr.top + wr.height / 2);
  }
  rec.el.classList.add('win-min-anim');
  rec.el.style.transformOrigin = '50% 50%';
  rec.el.style.transform = `translate(${dx}px, ${dy}px) scale(.05, .018)`;
  rec.el.style.opacity = '0';
  rec.minimized = true;
  syncFullscreenChrome();
  setTimeout(() => { rec.el.style.display = 'none'; }, 460);
}

function restoreWindow(id) {
  const rec = state.windows[id];
  if (!rec || !rec.minimized) return;
  rec.el.style.display = 'flex';
  rec.minimized = false;
  syncFullscreenChrome();
  requestAnimationFrame(() => requestAnimationFrame(() => {
    rec.el.classList.add('win-restore-anim');
    rec.el.classList.remove('win-min-anim');
    rec.el.style.transform = 'none';
    rec.el.style.opacity = '1';
    setTimeout(() => rec.el.classList.remove('win-restore-anim'), 480);
  }));
  focusWindow(id);
}

function closeWindow(id) {
  const rec = state.windows[id];
  if (!rec) return;
  if (rec.el.classList.contains('win-blackout')) endBlackout();   // 息屏退出：撤全屏、恢复菜单栏/Dock
  rec.el.classList.add('win-close-anim');
  rec.el.style.transform = 'scale(.94)'; rec.el.style.opacity = '0';
  setTimeout(() => rec.el.remove(), 300);
  delete state.windows[id];
  if (id === 'settings') {                 // 内建设置窗口：一并停掉它的状态轮询
    clearInterval(setPollTimer); setPollTimer = null;
    setBusy = {}; setPage = 'general'; setQuery = '';
    const s = $('#set-search'); if (s) s.value = '';
  }
  updateDockDots();
  syncFullscreenChrome();
  $('#mb-app').textContent = '工作台';
}

/* 全屏（绿色交通灯 / 双击标题栏）：窗口铺满整个视口，菜单栏与 Dock 自动隐藏，
   鼠标移到屏幕上/下边缘唤出（macOS 行为）；Esc 退出。 */
function fsActive() {
  return Object.values(state.windows).some(w => w.maxed && !w.minimized);
}
function syncFullscreenChrome() {
  document.body.classList.toggle('fs', fsActive());
  if (!fsActive()) document.body.classList.remove('mb-peek', 'dock-peek');
}

function toggleMaximize(id) {
  const rec = state.windows[id];
  if (!rec) return;
  rec.el.classList.add('win-resize-anim');
  if (!rec.maxed) {
    rec.prevRect = { l: rec.el.style.left, t: rec.el.style.top, w: rec.el.style.width, h: rec.el.style.height };
    // 100% 跟随视口，窗口大小变化时仍保持铺满
    Object.assign(rec.el.style, { left: '0px', top: '0px', width: '100%', height: '100%' });
    rec.el.classList.add('maxed');
    rec.maxed = true;
  } else {
    Object.assign(rec.el.style, {
      left: rec.prevRect.l, top: rec.prevRect.t,
      width: rec.prevRect.w, height: rec.prevRect.h,
    });
    rec.el.classList.remove('maxed');
    rec.maxed = false;
  }
  setTimeout(() => rec.el.classList.remove('win-resize-anim'), 400);
  syncFullscreenChrome();
}

/* 程序坞常驻显示（不再自动隐藏）。仅全屏窗口时收起菜单栏/程序坞、
   鼠标贴边唤出——不然会盖住铺满全屏的应用内容。非全屏时本监听直接返回，
   平时零开销。 */
addEventListener('mousemove', e => {
  if (!document.body.classList.contains('fs')) return;
  if (document.body.classList.contains('blackout')) return;   // 息屏中：贴边也不唤出
  document.body.classList.toggle('mb-peek', e.clientY <= 4);
  const nearBottom = e.clientY >= innerHeight - 8;
  const overDock = !!(e.target && e.target.closest && e.target.closest('#dock-area'));
  if (nearBottom || overDock) document.body.classList.add('dock-peek');
  else document.body.classList.remove('dock-peek');
});

/* 按键：息屏窗口任意键退出（焦点落在父页面时的兜底，iframe 内的按键由应用页自行监听）；
   Esc：先关程序坞面板，再退当前全屏窗口 */
addEventListener('keydown', e => {
  const fr = state.windows[state.focused];
  if (fr && fr.el.classList.contains('win-blackout')) { closeWindow(state.focused); return; }
  if (e.key !== 'Escape') return;
  if (state.launchpad) { closeLaunchpad(); return; }
  if (!fsActive()) return;
  const rec = state.windows[state.focused];
  if (rec && rec.maxed) toggleMaximize(state.focused);
});

/* 子应用 → 工作台：iframe 页面通过 postMessage 请求父窗口动作
   （息屏 app：加载即最大化 + 熄灯 win-blackout，任意按键关窗）。
   只信任来自已打开窗口里 iframe 的消息源，外部页面无法伪造。 */
addEventListener('message', ev => {
  const d = ev.data;
  if (!d || typeof d !== 'object') return;
  const rec = Object.values(state.windows).find(r => {
    const f = r.el.querySelector('iframe');
    return f && f.contentWindow === ev.source;
  });
  if (!rec) return;
  if (d.type === 'workbench:maximize' && !rec.maxed) toggleMaximize(rec.app.id);
  else if (d.type === 'workbench:blackout') startBlackout(rec);
  else if (d.type === 'workbench:close') closeWindow(rec.app.id);
  else if (d.type === 'workbench:toast') toast(d.icon || '🔔', d.title || '提示', d.msg || '');
});

/* ---------------- 息屏（整屏纯黑） ---------------- */
/* 两层保障：
   1. OS 级全屏（requestFullscreen）：连 Windows 任务栏/开始菜单一起盖住，
      只有纯黑内容铺满物理屏幕；
   2. body.blackout：菜单栏、程序坞彻底隐藏（全屏模式下鼠标贴边也不唤出），
      同时也是全屏 API 被拒（如用户激活过期）时的兜底——退回视口级铺满。
   退出：任意按键（keydown 兜底 / iframe 转发 workbench:close），或直接按 Esc
   （浏览器退全屏并吞掉按键 → fullscreenchange 里补关窗，同样是完整退出）。 */
function startBlackout(rec) {
  rec.el.classList.add('win-blackout');
  document.body.classList.add('blackout');
  document.body.classList.remove('mb-peek', 'dock-peek');
  try {
    const p = rec.el.requestFullscreen();
    if (p && p.catch) p.catch(() => {});   // 激活过期等失败：留在视口级铺满
  } catch (e) { /* 老浏览器没有该 API */ }
}
function endBlackout() {
  document.body.classList.remove('blackout');
  if (document.fullscreenElement) {
    try {
      const p = document.exitFullscreen();
      if (p && p.catch) p.catch(() => {});
    } catch (e) { /* ignore */ }
  }
}
document.addEventListener('fullscreenchange', () => {
  if (document.fullscreenElement) return;
  // 息屏中按 Esc：浏览器退出全屏但不会把按键交给页面，这里补上关窗
  const bo = Object.values(state.windows).find(r => r.el.classList.contains('win-blackout'));
  if (bo) closeWindow(bo.app.id);
});

/* ============================================================
   程序坞图标（macOS Launchpad 同款）：全屏毛玻璃 + 应用网格 + 搜索过滤
   应用列表复用 /api/apps 的 state.apps，点击行为与 Dock 完全一致。
   ============================================================ */
function renderLaunchpad() {
  const grid = $('#lp-grid');
  const q = ($('#lp-search-input').value || '').trim().toLowerCase();
  // 与 macOS 一致：程序坞面板里也包含「设置」
  const pool = [SETTINGS_APP, ...state.apps.filter(a => !a.internal)];
  const apps = pool.filter(a => !q ||
    (a.name + ' ' + a.id + ' ' + (a.description || '')).toLowerCase().includes(q));
  if (!apps.length) {
    grid.innerHTML = '<div class="lp-empty">没有找到匹配的应用</div>';
    return;
  }
  grid.innerHTML = apps.map((a, i) => `
    <div class="lp-app${a.enabled ? '' : ' disabled'}" data-id="${a.id}"
         data-builtin="${a.builtin ? '1' : ''}" style="--i:${i}">
      <div class="lp-icon">${a.builtin ? builtinArt(a.id) : tileArt(a)}</div>
      <div class="lp-name">${esc(a.name)}${a.enabled ? '' : '<i>即将上线</i>'}</div>
    </div>`).join('');
  grid.querySelectorAll('.lp-app').forEach(el => el.addEventListener('click', () => {
    closeLaunchpad();
    if (el.dataset.builtin) return toggleSettings();   // 内建设置
    const a = state.apps.find(x => x.id === el.dataset.id);
    if (a) onDockClick(a);          // 启动 / 聚焦 / 已停用的提示，逻辑与 Dock 一致
  }));
  /* 右键：macOS Launchpad 同款 —— 这里能加回/移除 Dock 快捷方式。
     被移除的应用照样出现在这个面板里（只是不进 Dock），所以这里是唯一的加回入口。 */
  grid.querySelectorAll('.lp-app').forEach(el => el.addEventListener('contextmenu', e => {
    e.preventDefault();
    if (el.dataset.builtin) return;                     // 内建「设置」不进 Dock，也就不用增删
    const a = state.apps.find(x => x.id === el.dataset.id);
    if (!a) return;
    showContextMenu(e, a, { extra: dockMenuExtra(a), after: closeLaunchpad });
  }));
}

function openLaunchpad() {
  if (state.launchpad) return;
  state.launchpad = true;
  hideTooltip();
  const input = $('#lp-search-input');
  input.value = '';
  renderLaunchpad();
  const lp = $('#launchpad');
  lp.classList.remove('hidden');
  requestAnimationFrame(() => requestAnimationFrame(() => lp.classList.add('open')));
  setTimeout(() => input.focus(), 320);
}

function closeLaunchpad() {
  if (!state.launchpad) return;
  state.launchpad = false;
  $('#launchpad').classList.remove('open');
  $('#lp-search-input').blur();
  setTimeout(() => { if (!state.launchpad) $('#launchpad').classList.add('hidden'); }, 300);
}

function toggleLaunchpad() { state.launchpad ? closeLaunchpad() : openLaunchpad(); }

$('#lp-search-input').addEventListener('input', renderLaunchpad);
$('#lp-search-input').addEventListener('keydown', e => {
  if (e.key === 'Enter') $('#lp-grid .lp-app')?.click();   // 回车打开首个搜索结果
});
/* 点击空白处关闭（搜索框与应用图标除外） */
$('#launchpad').addEventListener('click', e => {
  if (e.target.closest('.lp-app') || e.target.closest('.lp-search')) return;
  closeLaunchpad();
});

/* ============================================================
   设置（内建应用 · macOS 系统设置风格）
   - 通用：工作台信息（/api/health）+ Dock 行为开关
   - 应用管理：迁移自控制中台 —— 全部子应用的运行状态与 启动/停止/打开
   - 外观：壁纸切换
   复用既有接口（/api/apps + launch/quit/open-browser），前端只做渲染与转发。
   ============================================================ */
const SETTINGS_APP = {
  id: 'settings', name: '设置', icon: '⚙️', enabled: true, builtin: true,
  description: '工作台偏好设置与全部应用的管理',
};
let setPollTimer = null;          // 设置窗口打开期间的 /api/apps 轮询
let setBusy = {};                 // 应用 id -> 「启动中…/停止中…」
let setPage = 'general';          // 当前页：general | apps | appearance
let setQuery = '';                // 应用管理页的搜索词
let setHist = [];                 // 页面后退栈
let setFwd = [];                  // 页面前进栈

/* 跳页（带返回 / 前进历史）：macOS 系统设置的内容区左上角就有一对箭头胶囊，
   侧栏换页也能原路退回去。 */
function setGo(page) {
  if (!page) return;
  if (page !== setPage) { setHist.push(setPage); setFwd = []; setPage = page; }
  refreshSetPage();
}
function setBack() {
  if (!setHist.length) return;
  setFwd.push(setPage);
  setPage = setHist.pop();
  refreshSetPage();
}
function setForward() {
  if (!setFwd.length) return;
  setHist.push(setPage);
  setPage = setFwd.pop();
  refreshSetPage();
}
function refreshSetPage() {
  const w = state.windows.settings?.el;
  if (w) syncSetNav(w);
  renderSettingsPage();
}

function toggleSettings() {
  const rec = state.windows.settings;
  if (rec) { rec.minimized ? restoreWindow('settings') : focusWindow('settings'); return; }
  openSettingsWindow();
}

/* 内建应用（hosted）的点击去向：目前只有鉴权中心，映射到设置里的分区 */
const BUILTIN_PAGES = { authcenter: 'auth' };
function openBuiltinPage(appId) {
  const page = BUILTIN_PAGES[appId] || 'general';
  if (state.windows.settings) {
    if (state.windows.settings.minimized) restoreWindow('settings');
    else focusWindow('settings');
    setGo(page);
  } else {
    setPage = page;                 // 窗口还没开：直接以该页打开，历史从空开始
    openSettingsWindow();                // openSettingsWindow 按当前 setPage 渲染
  }
}

const SET_ICO_SVG_ATTRS = 'viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.9" stroke-linecap="round" stroke-linejoin="round"';
function setIco(bg, paths) {
  return `<span class="set-nav-ico" style="background:${bg}"><svg ${SET_ICO_SVG_ATTRS}>${paths}</svg></span>`;
}

function openSettingsWindow() {
  const layer = $('#windows-layer');
  const w = document.createElement('div');
  w.className = 'app-window settings-window';
  const W = Math.min(960, innerWidth - 120), H = Math.min(620, innerHeight - 175);
  const n = Object.keys(state.windows).length;
  w.style.width = W + 'px'; w.style.height = H + 'px';
  w.style.left = Math.max(70, (innerWidth - W) / 2 + n * 30 - 30) + 'px';
  w.style.top = Math.max(46, (innerHeight - 110 - H) / 2 + n * 26 - 20) + 'px';
  w.innerHTML = `
    <div class="win-titlebar">
      <div class="traffic">
        <span class="tl tl-close" title="关闭"></span>
        <span class="tl tl-min" title="最小化"></span>
        <span class="tl tl-max" title="最大化"></span>
      </div>
      <div class="win-title">${winArt(SETTINGS_APP)} ${SETTINGS_APP.name}</div>
    </div>
    <div class="win-body set-body">
      <aside class="set-side">
        <div class="set-search"><input id="set-search" type="text" placeholder="搜索" spellcheck="false"></div>
        <nav class="set-nav">
          <div class="set-nav-item" data-page="general">${setIco('#8e8e93','<circle cx="12" cy="12" r="3.2"/><path d="M12 2.6v2.4M12 19v2.4M4.3 4.3l1.7 1.7M18 18l1.7 1.7M2.6 12h2.4M19 12h2.4M4.3 19.7 6 18M18 6l1.7-1.7"/>')}通用</div>
          <div class="set-nav-item" data-page="auth">${setIco('#007aff','<path d="M12 2.5 4.5 5.4v5.4c0 4.6 3.2 8.9 7.5 10.2 4.3-1.3 7.5-5.6 7.5-10.2V5.4z"/><path d="m8.8 12.1 2.2 2.2 4.2-4.4"/>')}鉴权</div>
          <div class="set-nav-item" data-page="startup">${setIco('#ff9500','<path d="M4.5 16.5c-1.5 1.26-2 5-2 5s3.74-.5 5-2c.71-.84.7-2.13-.09-2.91a2.18 2.18 0 0 0-2.91-.09z"/><path d="m12 15-3-3a22 22 0 0 1 2-3.95A12.88 12.88 0 0 1 22 2c0 2.72-.78 7.5-6 11a22.35 22.35 0 0 1-4 2z"/><path d="M9 12H4s.55-3.03 2-4c1.62-1.08 5 0 5 0"/><path d="M12 15v5s3.03-.55 4-2c1.08-1.62 0-5 0-5"/>')}启动项</div>
          <div class="set-nav-item" data-page="notify">${setIco('#ff3b30','<path d="M6 8.5a6 6 0 0 1 12 0c0 6.6 2.5 8.5 2.5 8.5h-17S6 15.1 6 8.5"/><path d="M10.4 21a1.9 1.9 0 0 0 3.2 0"/>')}通知推送</div>
          <div class="set-nav-item" data-page="llm">${setIco('#5856d6','<rect x="5" y="5" width="14" height="14" rx="2.5"/><rect x="9.5" y="9.5" width="5" height="5" rx="1"/><path d="M9 2.5v2M15 2.5v2M9 19.5v2M15 19.5v2M2.5 9h2M2.5 15h2M19.5 9h2M19.5 15h2"/>')}模型配置</div>
          <div class="set-nav-item" data-page="usage">${setIco('#30b0c7','<path d="M3.5 20.5h17"/><rect x="5.4" y="11.2" width="3.8" height="6.8" rx="1.1"/><rect x="10.1" y="6.4" width="3.8" height="11.6" rx="1.1"/><rect x="14.8" y="13.8" width="3.8" height="4.2" rx="1.1"/>')}用量与额度</div>
          <div class="set-nav-item" data-page="logo">${setIco('#339af0','<rect x="3.5" y="3.5" width="17" height="17" rx="2.5"/><circle cx="9" cy="9" r="1.8"/><path d="m20.5 15.5-4-4a1.8 1.8 0 0 0-2.55 0L6.5 19"/>')}Logo 配置</div>
          <div class="set-nav-item" data-page="resources">${setIco('#34c759','<path d="M3.5 3.5v17h17"/><path d="M8 16.5v-4M12.5 16.5V8M17 16.5v-6.5"/>')}资源管理</div>
          <div class="set-nav-item" data-page="appearance">${setIco('#af52de','<path d="m9.06 11.9 8.07-8.06a2.85 2.85 0 1 1 4.03 4.03l-8.06 8.08"/><path d="M7.07 14.94c-1.66 0-3 1.35-3 3.02 0 1.33-2.5 1.52-2 2.02 1.08 1.1 2.49 2.02 4 2.02 2.2 0 4-1.8 4-4.04a3.01 3.01 0 0 0-3-3.02z"/>')}外观</div>
        </nav>
        <div class="set-side-foot">个人工作台 · 内建设置</div>
      </aside>
      <div class="set-content" id="set-content"></div>
    </div>`;
  layer.appendChild(w);

  const rec = { el: w, app: SETTINGS_APP, minimized: false, maxed: false, prevRect: null };
  state.windows.settings = rec;
  updateDockDots();
  focusWindow('settings');
  animateWindowFromTile(w, 'settings');

  $('.tl-close', w).addEventListener('click', e => { e.stopPropagation(); closeWindow('settings'); });
  $('.tl-min', w).addEventListener('click', e => { e.stopPropagation(); minimizeWindow('settings'); });
  $('.tl-max', w).addEventListener('click', e => { e.stopPropagation(); toggleMaximize('settings'); });
  makeDraggable(w, $('.win-titlebar', w), rec);
  w.addEventListener('mousedown', () => focusWindow('settings'));

  w.querySelectorAll('.set-nav-item').forEach(el => el.addEventListener('click', () => {
    setGo(el.dataset.page);
  }));
  $('#set-search', w).addEventListener('input', e => {
    setQuery = e.target.value.trim().toLowerCase();
    if (setPage === 'resources') renderResRows();      // 搜索过滤资源管理页
    if (setPage === 'startup') renderStartupRows();    // 搜索过滤启动项页
  });

  syncSetNav(w);
  renderSettingsPage();
  clearInterval(setPollTimer);
  setPollTimer = setInterval(async () => {             // 打开期间轮询应用状态（控制中台行为）
    if (!state.windows.settings || state.demo || Object.keys(setBusy).length) return;
    try {
      const j = await (await fetch('/api/apps', { cache: 'no-store' })).json();
      const changed = JSON.stringify(j.apps) !== JSON.stringify(state.apps);
      state.apps = j.apps;
      if (changed) updateDockDots();
      if (setPage === 'resources') loadResources();    // 资源管理页跟随刷新
    } catch { /* 忽略 */ }
  }, 4000);
}

function syncSetNav(w) {
  const win = w || state.windows.settings?.el;
  if (!win) return;
  win.querySelectorAll('.set-nav-item').forEach(el =>
    el.classList.toggle('active', el.dataset.page === setPage));
}

const SET_PAGE_TITLES = {
  general: '通用', auth: '鉴权', startup: '启动项', notify: '通知推送', llm: '模型配置',
  usage: '用量与额度', logo: 'Logo 配置', resources: '资源管理', appearance: '外观',
};

function renderSettingsPage() {
  const box = $('#set-content');
  if (!box || !state.windows.settings) return;
  box.onclick = null;                    // 事件委托随页面切换显式重设，避免上一页的监听残留
  box.onchange = null;
  if (setPage === 'llm') {
    box.innerHTML = settingsLlmHtml();
    loadCcLlm();
    loadLlmBench();
    loadUsageStrip();
    bindLlmBench();
  } else if (setPage === 'usage') {
    box.innerHTML = settingsUsageHtml();
    loadLlmUsage();
    bindLlmUsage(box);
  } else if (setPage === 'auth') {
    box.innerHTML = settingsAuthHtml();
    bindSettingsAuth(box);
  } else if (setPage === 'logo') {
    box.innerHTML = settingsLogoHtml();
    loadCcLogos();
  } else if (setPage === 'resources') {
    box.innerHTML = settingsResourcesHtml();
    box.onclick = onSettingsClick;                  // 委托：刷新按钮 + 行内启停图标
    loadResources();
  } else if (setPage === 'startup') {
    box.innerHTML = settingsStartupHtml();
    box.onchange = onSettingsChange;                // 委托：随工作台启动开关
    loadSettingsStartup();
  } else if (setPage === 'notify') {
    box.innerHTML = settingsNotifyHtml();
    bindSettingsNotify(box);
  } else if (setPage === 'appearance') {
    box.innerHTML = settingsAppearanceHtml();
    bindSettingsAppearance(box);
  } else {
    box.innerHTML = settingsGeneralHtml();
    bindSettingsGeneral(box);
  }
  // 页首：返回 / 前进胶囊 + 大标题（对齐 macOS 系统设置：侧栏选中项名 = 内容区标题）
  const bar = document.createElement('div');
  bar.className = 'set-nav-bar';
  const back = document.createElement('button');
  back.className = 'set-nav-btn'; back.type = 'button'; back.title = '返回上一页';
  back.textContent = '‹';
  back.disabled = !setHist.length;
  back.addEventListener('click', setBack);
  const fwd = document.createElement('button');
  fwd.className = 'set-nav-btn'; fwd.type = 'button'; fwd.title = '前进一页';
  fwd.textContent = '›';
  fwd.disabled = !setFwd.length;
  fwd.addEventListener('click', setForward);
  const t = document.createElement('div');
  t.className = 'set-page-title';
  t.textContent = SET_PAGE_TITLES[setPage] || '设置';
  bar.append(back, fwd, t);
  box.prepend(bar);
}

/* ---------------- 通用 ---------------- */
function settingsGeneralHtml() {
  return `
    ${state.demo ? '<div class="set-demo-note">演示模式：后端接口不可用，仅展示界面</div>' : ''}
    <div class="set-group-title">工作台</div>
    <div class="set-group">
      <div class="set-row"><span class="set-row-label">工作台版本</span><span class="set-row-val" data-k="version">--</span></div>
      <div class="set-row"><span class="set-row-label">服务端口</span><span class="set-row-val mono" data-k="port">--</span></div>
      <div class="set-row"><span class="set-row-label">运行状态</span><span class="set-row-val" data-k="state">--</span></div>
      <div class="set-row"><span class="set-row-label">启动时间</span><span class="set-row-val mono" data-k="started_at">--</span></div>
      <div class="set-row"><span class="set-row-label">接入应用</span><span class="set-row-val">${state.apps.filter(x => !x.hosted).length} 个</span></div>
      <div class="set-row"><span class="set-row-label">数据根目录</span><span class="set-row-val mono" data-k="root">--</span></div>
    </div>
    <div class="set-group-title">启动</div>
    <div class="set-group">
      <div class="set-row">
        <span class="set-row-label">开机自启动 <span class="dim-note" data-k="autostart-note"></span></span>
        <span class="set-row-val"><label class="set-switch"><input type="checkbox" data-k="autostart"><i></i></label></span>
      </div>
    </div>
    <div class="set-note">登录 Windows 后自动拉起工作台后端并打开窗口（写入当前用户启动项，无需管理员权限）。<br>
      子应用要不要跟着一起起，去<b>启动项</b>里逐个设。</div>
    <div class="set-group-title">程序坞</div>
    <div class="set-group">
      <div class="set-row"><span class="set-row-label">显示方式</span><span class="set-row-val dim">常驻显示</span></div>
    </div>
    <div class="set-note">外观与桌面卡片偏好存在后端 data/setting/ui.json，换浏览器 / 换入口打开都一致。</div>`;
}

async function bindSettingsGeneral(box) {
  if (state.demo) return;
  bindSettingsAutostart(box);
  try {
    const h = await (await fetch('/api/health', { cache: 'no-store' })).json();
    const fill = (k, v) => { const el = box.querySelector(`[data-k="${k}"]`); if (el) el.innerHTML = v; };
    fill('version', esc(h.version || '--'));
    fill('port', h.port ? ':' + h.port : '--');
    fill('state', '<span class="ok-txt">● 运行中</span>');
    fill('started_at', esc(h.started_at || '--'));
    fill('root', esc(h.root || '--'));
  } catch { /* 字段保持 -- */ }
}

/* 开机自启动：状态由后端读注册表（唯一权威），前端只转发开关动作 */
async function bindSettingsAutostart(box) {
  const cb = box.querySelector('[data-k="autostart"]');
  const note = box.querySelector('[data-k="autostart-note"]');
  if (!cb) return;
  let j;
  try {
    j = await (await fetch('/api/setting/autostart', { cache: 'no-store' })).json();
  } catch {
    cb.disabled = true;
    if (note) note.textContent = '（读取失败）';
    return;
  }
  if (!j.supported) {                       // 非 Windows：只读展示，不给点
    cb.disabled = true;
    if (note) note.textContent = '（仅 Windows）';
    return;
  }
  cb.checked = !!j.enabled;
  if (note) note.textContent = j.stale ? '（指向旧路径，重开一次即可修正）' : '';
  cb.addEventListener('change', async () => {
    const want = cb.checked;
    cb.disabled = true;
    if (note) note.textContent = '（保存中…）';
    try {
      const r = await (await fetch('/api/setting/autostart', {
        method: 'POST', headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ enabled: want }),
      })).json();
      if (!r.ok) throw new Error(r.error || '保存失败');
      if (note) note.textContent = '';
      toast(want ? '🚀' : '⏹', '开机自启动', want ? '已开启，下次登录自动打开工作台' : '已关闭');
    } catch (e) {
      cb.checked = !want;                   // 回滚到实际状态
      if (note) note.textContent = '';
      toast('⚠️', '设置失败', e.message || '请稍后重试');
    } finally {
      cb.disabled = false;
    }
  });
}

/* ---------------- 鉴权（用户 / 会话 / 登录记录） ----------------
   数据全部来自 /api/auth/*（system/auth）。要点：
   - 零用户引导态（overview.bootstrap=true）只在本机出现：创建第一个管理员后全面上锁
   - 最后一个启用的管理员后端拒绝停用/降级/删除，前端照实提示，不做本地判断 */
function settingsAuthHtml() {
  /* 先占位：/me 决定渲染管理员版还是普通用户版，见 loadAuthPage */
  return '<div id="auth-root"><div class="set-empty">加载中…</div></div>';
}

let authUsersCache = [];     // 用户列表缓存（会话行要找 uid）
let authBootstrapMode = false;
let authMe = {};             // /api/auth/me：当前身份 + 本机会话 sid
let authLogFilter = 'all';   // all | success | fail
let authLogLimit = 50;

async function _authApi(url, opts) {
  const r = await fetch(url, Object.assign({ headers: { 'Content-Type': 'application/json' } }, opts));
  const j = await r.json().catch(() => ({ ok: false, msg: `HTTP ${r.status}` }));
  if (!j.ok) throw new Error(j.msg || `HTTP ${r.status}`);
  return j;
}

function _goLogin() {        // 会话刚被吊销/改密 → 回登录页
  setTimeout(() => location.replace('/login?next=' + encodeURIComponent(location.pathname)), 1200);
}

/* 原始 UA 太长，列表里只留「浏览器 · 系统」 */
function _authDevice(ua) {
  const s = ua || '';
  const os = /iPhone|iPad|iPod/i.test(s) ? 'iOS'
    : /Android/i.test(s) ? 'Android'
    : /Macintosh|Mac OS X/i.test(s) ? 'macOS'
    : /Windows/i.test(s) ? 'Windows'
    : /Linux/i.test(s) ? 'Linux' : '';
  const br = /Edg\//i.test(s) ? 'Edge'
    : /OPR\//i.test(s) ? 'Opera'
    : /Firefox\//i.test(s) ? 'Firefox'
    : /Chrome\//i.test(s) ? 'Chrome'
    : /Safari\//i.test(s) ? 'Safari' : '';
  return [br, os].filter(Boolean).join(' · ') || '未知设备';
}

/* 设备类型 → 图标（后端 parse_ua 给出 desktop / phone / tablet） */
function _deviceIcon(type) {
  return type === 'phone' ? '📱' : type === 'tablet' ? '📲' : '🖥';
}

/* 站内弹窗（替代 prompt()）：返回输入值，取消 / Esc / 点遮罩都返回 null */
function authAsk({ title, desc = '', label = '', value = '', type = 'text',
                   placeholder = '', minLength = 0, confirmText = '确定', danger = false }) {
  return new Promise(resolve => {
    const mask = document.createElement('div');
    mask.className = 'auth-modal-mask';
    mask.innerHTML = `
      <div class="auth-modal" role="dialog" aria-modal="true">
        <div class="auth-modal-title">${esc(title)}</div>
        ${desc ? `<div class="auth-modal-desc">${esc(desc)}</div>` : ''}
        ${label ? `<label class="auth-modal-label">${esc(label)}</label>` : ''}
        <input class="auth-modal-input" type="${type}" value="${esc(value)}"
               placeholder="${esc(placeholder)}" autocomplete="off">
        <div class="auth-modal-msg"></div>
        <div class="auth-modal-actions">
          <button class="set-btn" data-m="cancel" type="button">取消</button>
          <button class="set-btn ${danger ? 'danger' : 'primary'}"
                  data-m="ok" type="button">${esc(confirmText)}</button>
        </div>
      </div>`;
    document.body.appendChild(mask);
    const input = mask.querySelector('.auth-modal-input');
    const msg = mask.querySelector('.auth-modal-msg');
    setTimeout(() => { input.focus(); input.select(); }, 30);
    const done = v => { mask.remove(); document.removeEventListener('keydown', onKey); resolve(v); };
    const submit = () => {
      const v = type === 'password' ? input.value : input.value.trim();
      if (minLength && v.length < minLength) {
        msg.textContent = `至少 ${minLength} 个字符`;
        return;
      }
      done(v);
    };
    const onKey = e => {
      if (e.key === 'Escape') done(null);
      if (e.key === 'Enter' && document.activeElement === input) { e.preventDefault(); submit(); }
    };
    document.addEventListener('keydown', onKey);
    mask.addEventListener('mousedown', e => { if (e.target === mask) done(null); });
    mask.querySelector('[data-m="cancel"]').onclick = () => done(null);
    mask.querySelector('[data-m="ok"]').onclick = submit;
  });
}

async function bindSettingsAuth(box) {
  box.onclick = async (e) => {
    const btn = e.target.closest('[data-action]');
    if (!btn) return;
    const act = btn.dataset.action;
    try {
      if (act === 'auth-add') return await authAddUser();
      if (act === 'auth-chpw') return await authChangeOwnPassword();
      if (act === 'auth-revoke-all') return await authRevokeAll();
      if (act === 'auth-reset') return await authResetPassword(+btn.dataset.uid, btn.dataset.name);
      if (act === 'auth-note') return await authEditNote(+btn.dataset.uid, btn.dataset.name, btn.dataset.note || '');
      if (act === 'auth-del') return await authDeleteUser(+btn.dataset.uid, btn.dataset.name);
      if (act === 'auth-kick') return await authKickSession(btn.dataset.sid);
      if (act === 'auth-dev-rename') return await authDeviceRename(
        +btn.dataset.uid, btn.dataset.device, btn.dataset.name || '');
      if (act === 'auth-dev-remove') return await authDeviceRemove(
        +btn.dataset.uid, btn.dataset.device, btn.dataset.name || '');
      if (act === 'auth-2fa-setup') return await authTotpSetup(box);
      if (act === 'auth-2fa-disable') return await authTotpDisable(box);
      if (act === 'auth-tunnel-start') return await authTunnelStart(box);
      if (act === 'auth-tunnel-stop') return await authTunnelStop(box);
      if (act === 'auth-tunnel-refresh') return await loadAuthTunnel(box);
      if (act === 'auth-tunnel-copy') {
        try {
          await navigator.clipboard.writeText(btn.dataset.url || '');
          toast('✅', '外网访问', '地址已复制');
        } catch (e) {
          toast('⚠️', '外网访问', '复制失败，请手动选中地址');
        }
        return;
      }
      if (act === 'auth-2fa-reset') return await authResetTotp(
        +btn.dataset.uid, btn.dataset.name || '', box);
      if (act === 'auth-log-filter') {
        authLogFilter = btn.dataset.filter || 'all';
        return await loadAuthLogs(box);
      }
      if (act === 'auth-logout') return await authLogout();
      if (act === 'auth-refresh') return await loadAuthPage(box);
    } catch (err) {
      toast('⚠️', '鉴权', err.message || '操作失败');
    }
  };
  box.onchange = (e) => {
    const lim = e.target.closest('#auth-log-limit');
    if (lim) { authLogLimit = +lim.value || 50; loadAuthLogs(box); return; }
    const cb = e.target.closest('[data-uid]');
    if (cb) authToggleUser(+cb.dataset.uid, cb.checked);
  };
  await loadAuthPage(box);
}

/* 角色决定页面形态：管理员看到全部管理分区，普通用户只看「我的账号 + 改密 + 登出」。
   以前普通用户进这一页会拿到一串 403「读取失败」，还白看到添加用户表单。 */
async function loadAuthPage(box) {
  const root = box.querySelector('#auth-root');
  if (!root) return;
  if (state.demo) { root.innerHTML = '<div class="set-empty">演示模式：后端接口不可用</div>'; return; }
  try {
    authMe = await (await fetch('/api/auth/me', { cache: 'no-store' })).json();
  } catch (e) {
    root.innerHTML = `<div class="set-empty">读取失败：${esc(e.message || '连接失败')}</div>`;
    return;
  }
  if (authMe.need_login || authMe.ok === false) {   // 会话刚失效（停用自己 / 被踢）
    _goLogin();
    return;
  }
  authBootstrapMode = !!authMe.bootstrap;
  if (authBootstrapMode || authMe.role === 'admin') {
    root.innerHTML = authAdminHtml();
    await Promise.all([fillAuthOverview(root), loadAuthUsers(root),
                       loadAuthSessions(root), loadAuthDevices(root), loadAuthTotp(root),
                       loadAuthTunnel(root), loadAuthLogs(root), loadAuthPending(root)]);
  } else {
    root.innerHTML = authSelfHtml();
    await loadAuthTotp(root);
  }
}

function authAdminHtml() {
  return `
    <div id="auth-banner">${authBootstrapMode ? `
      <div class="set-group auth-banner">
        <div class="auth-banner-title">🛡 还没有任何账号</div>
        <div class="auth-banner-sub">在下面创建第一个管理员账号后，所有访问（包括本机桌面）都需要
        用户名 + 密码登录。创建完成后会跳回登录页。</div>
      </div>` : ''}</div>
    <div class="set-group-title">状态</div>
    <div class="set-group">
      <div class="set-row"><span class="set-row-label">接入模式</span><span class="set-row-val" data-k="host-mode">--</span></div>
      <div class="set-row"><span class="set-row-label">账号数</span><span class="set-row-val" data-k="users">--</span></div>
      <div class="set-row"><span class="set-row-label">在线会话</span><span class="set-row-val" data-k="sessions">--</span></div>
      <div class="set-row"><span class="set-row-label">今日登录</span><span class="set-row-val" data-k="today">--</span></div>
      <div class="set-row"><span class="set-row-label">今日新设备</span><span class="set-row-val" data-k="newdevices">--</span></div>
      <div class="set-row"><span class="set-row-label">当前登录</span><span class="set-row-val" data-k="me">--</span></div>
    </div>
    <div class="auth-actions-note">
      <button class="set-btn" data-action="auth-refresh" type="button">刷新</button>
      <button class="set-btn" data-action="auth-logout" type="button">退出登录</button>
    </div>
    <div class="set-group-title">账号 <span class="dim-note">（停用或删除会立即踢掉该用户的全部会话）</span></div>
    <div class="set-group set-app-list" id="auth-users"><div class="set-empty">加载中…</div></div>
    <div class="set-group-title">添加用户 <span class="dim-note">（系统只允许一个管理员，新建账号均为普通用户）</span></div>
    <div class="set-group auth-form">
      <div class="auth-form-row">
        <input id="auth-new-name" type="text" placeholder="用户名" spellcheck="false">
        <input id="auth-new-pass" type="password" placeholder="密码（至少 6 位）">
        <input id="auth-new-note" type="text" placeholder="备注（可选）" spellcheck="false">
        <button class="set-btn primary" data-action="auth-add" type="button">添加</button>
      </div>
    </div>
    <div class="set-group-title">登录确认 <span class="dim-note">（手机在外网登录时，把下面显示的 6 位码填到手机上，2 分钟内有效）</span></div>
    <div class="set-group set-app-list" id="auth-pending"><div class="set-empty">加载中…</div></div>
    <div class="set-group-title">在线会话 <span class="dim-note">（电脑仅限本机 1 台，手机仅限 iPhone 1 台，超出自动踢掉最早登录的那台）</span></div>
    <div class="set-group set-app-list" id="auth-sessions"><div class="set-empty">加载中…</div></div>
    <div class="auth-actions-note">
      <button class="set-btn danger" data-action="auth-revoke-all" type="button">吊销全部会话</button>
      <span class="dim-note">所有设备（含本机）都要重新登录 —— 手机丢了就用它。</span>
    </div>
    <div class="set-group-title">已识别设备 <span class="dim-note">（同一浏览器多次登录 = 同一设备，可命名或移除）</span></div>
    <div class="set-group set-app-list" id="auth-devices"><div class="set-empty">加载中…</div></div>
    <div class="set-group-title">外网访问 <span class="dim-note">（手机用 4G/5G 或在外网时连工作台；关掉公网地址立即失效）</span></div>
    <div class="set-group" id="auth-tunnel"><div class="set-empty">加载中…</div></div>
    <div class="set-group-title">修改我的密码</div>
    <div class="set-group auth-form">
      <div class="auth-form-row">
        <input id="auth-old-pass" type="password" placeholder="旧密码">
        <input id="auth-new1-pass" type="password" placeholder="新密码（至少 6 位）">
        <input id="auth-new2-pass" type="password" placeholder="再输一遍新密码">
        <button class="set-btn" data-action="auth-chpw" type="button">修改</button>
      </div>
    </div>
    <div class="set-note">修改后本人所有设备都要重新登录。</div>
    <div class="set-group-title">两步验证（TOTP）<span class="dim-note">（Google / Microsoft Authenticator 等）</span></div>
    <div class="set-group" id="auth-2fa"><div class="set-empty">加载中…</div></div>
    <div class="set-group-title">登录记录 <span class="dim-note" id="auth-log-count"></span></div>
    <div class="auth-log-toolbar">
      <button class="set-btn auth-chip" data-action="auth-log-filter" data-filter="all" type="button">全部</button>
      <button class="set-btn auth-chip" data-action="auth-log-filter" data-filter="success" type="button">成功</button>
      <button class="set-btn auth-chip" data-action="auth-log-filter" data-filter="fail" type="button">失败</button>
      <span class="dim-note auth-log-tip">日志只保留最近 2000 条</span>
      <select id="auth-log-limit" title="显示条数">
        <option value="50">50 条</option>
        <option value="100">100 条</option>
        <option value="200">200 条</option>
      </select>
    </div>
    <div class="set-group set-app-list" id="auth-logins"><div class="set-empty">加载中…</div></div>`;
}

function authSelfHtml() {
  const last = authMe.last_login_at
    ? esc(authMe.last_login_at) + (authMe.last_login_ip ? ' · ' + esc(authMe.last_login_ip) : '')
    : '—';
  const rows = [
    ['用户名', esc(authMe.username || '—')],
    ['角色', authMe.role === 'admin' ? '管理员' : '普通用户'],
    ['最近登录', last],
    ['创建时间', esc(authMe.created_at || '—')],
    ['备注', esc(authMe.note || '—')],
  ];
  return `
    <div class="set-group-title">我的账号</div>
    <div class="set-group">
      ${rows.map(([k, v]) => `<div class="set-row"><span class="set-row-label">${k}</span>
        <span class="set-row-val">${v}</span></div>`).join('')}
    </div>
    <div class="set-group-title">修改我的密码</div>
    <div class="set-group auth-form">
      <div class="auth-form-row">
        <input id="auth-old-pass" type="password" placeholder="旧密码">
        <input id="auth-new1-pass" type="password" placeholder="新密码（至少 6 位）">
        <input id="auth-new2-pass" type="password" placeholder="再输一遍新密码">
        <button class="set-btn" data-action="auth-chpw" type="button">修改</button>
      </div>
    </div>
    <div class="set-note">修改后本人所有设备都要重新登录。</div>
    <div class="set-group-title">两步验证（TOTP）<span class="dim-note">（Google / Microsoft Authenticator 等）</span></div>
    <div class="set-group" id="auth-2fa"><div class="set-empty">加载中…</div></div>
    <div class="auth-actions-note">
      <button class="set-btn" data-action="auth-refresh" type="button">刷新</button>
      <button class="set-btn danger" data-action="auth-logout" type="button">退出登录</button>
    </div>
    <div class="set-note">账号与登录记录由管理员在「设置 → 鉴权」中查看。</div>`;
}

async function fillAuthOverview(root) {
  const fill = (k, v) => { const el = root.querySelector(`[data-k="${k}"]`); if (el) el.innerHTML = v; };
  try {
    const ov = await _authApi('/api/auth/admin/overview');
    fill('host-mode', ov.host_mode === 'public'
      ? '<span class="res-run ok">对外开放</span><span class="dim-note">（WiFi/局域网可访问）</span>'
      : '仅本机 <span class="dim-note">（127.0.0.1，外部连不上）</span>');
    fill('users', `${ov.users} 个`);
    fill('sessions', `${ov.sessions} 个`);
    fill('today', `<span class="ok-txt">${ov.today_logins}</span> 成功 · ${ov.today_fails || 0} 失败`);
    fill('newdevices', (ov.today_new_devices || 0)
      ? `<span class="auth-badge is-new">${ov.today_new_devices} 台</span>`
      : '0 台');
    fill('me', authMe.username
      ? `${esc(authMe.username)}（管理员）`
      : '<span class="dim-note">引导态，尚未建号</span>');
  } catch (e) {
    const banner = root.querySelector('#auth-banner');
    if (banner) banner.innerHTML = `<div class="set-empty">读取失败：${esc(e.message)}</div>`;
  }
}

async function loadAuthUsers(root) {
  const usersBox = root.querySelector('#auth-users');
  if (!usersBox) return;
  try {
    const j = await _authApi('/api/auth/admin/users');
    authUsersCache = j.users || [];
    usersBox.innerHTML = authUsersCache.map(u => {
      const isMe = u.id === authMe.id;
      const last = u.last_login_at
        ? esc(u.last_login_at) + (u.last_login_ip ? ' · ' + esc(u.last_login_ip) : '')
        : '从未';
      return `
      <div class="res-row">
        <span class="sa-icowrap auth-ava">${esc((u.username || '?')[0].toUpperCase())}</span>
        <div class="res-main">
          <div class="res-name">${esc(u.username)}
            <span class="auth-badge ${u.role === 'admin' ? 'is-admin' : ''}">${u.role === 'admin' ? '管理员' : '用户'}</span>
            ${u.totp_enabled ? '<span class="auth-badge is-me">2FA</span>' : ''}
            ${u.enabled ? '' : '<span class="res-run off">已停用</span>'}
            ${isMe ? '<span class="auth-badge is-me">当前</span>' : ''}
          </div>
          <div class="res-sub">最近登录 ${last}${u.note ? ' · ' + esc(u.note) : ''}</div>
        </div>
        <button class="set-btn" data-action="auth-note" data-uid="${u.id}"
                data-name="${esc(u.username)}" data-note="${esc(u.note || '')}" type="button">备注</button>
        ${u.totp_enabled ? `<button class="set-btn" data-action="auth-2fa-reset"
          data-uid="${u.id}" data-name="${esc(u.username)}" type="button">重置 2FA</button>` : ''}
        <button class="set-btn" data-action="auth-reset" data-uid="${u.id}"
                data-name="${esc(u.username)}" type="button">重置密码</button>
        <button class="set-btn danger" data-action="auth-del" data-uid="${u.id}"
                data-name="${esc(u.username)}" type="button">删除</button>
        <label class="set-switch" title="启用 / 停用（停用即踢下线）">
          <input type="checkbox" data-uid="${u.id}"${u.enabled ? ' checked' : ''}><i></i>
        </label>
      </div>`;
    }).join('') || '<div class="set-empty">还没有账号，在下面创建第一个</div>';
  } catch (e) {
    usersBox.innerHTML = `<div class="set-empty">读取失败：${esc(e.message)}</div>`;
  }
}

/* 登录确认：手机在外网登录时，密码通过后会在这里显示一个 6 位码，
   把它填到手机上才真正签发会话。每 3 秒刷新一次（只在该面板存在时跑）。 */
let authPendingTimer = null;

async function loadAuthPending(root) {
  const box = root.querySelector('#auth-pending');
  if (!box) return;
  try {
    const j = await _authApi('/api/auth/admin/pending');
    const items = j.items || [];
    box.innerHTML = items.map(p => {
      const dev = p.device || {};
      const kind = dev.type === 'phone' ? '手机' : dev.type === 'tablet' ? '平板'
        : dev.type === 'desktop' ? '电脑' : '';
      const meta = [kind, dev.model, dev.os, dev.browser].filter(Boolean).join(' · ');
      return `
      <div class="res-row">
        <span class="sa-icowrap auth-ava">${_deviceIcon(dev.type)}</span>
        <div class="res-main">
          <div class="res-name">${esc(p.username)}
            <span class="auth-badge">待确认</span>
            <span class="res-run warn">剩余 ${Number(p.ttl) || 0} 秒</span></div>
          <div class="res-sub">确认码 <b class="auth-code">${esc(p.code)}</b>
            · ${esc(meta || '未知设备')}<br>
            IP ${esc(p.ip || '-')} · 发起于 ${esc(new Date(p.created * 1000).toLocaleTimeString('zh-CN'))}</div>
        </div>
      </div>`;
    }).join('') || '<div class="set-empty">暂无待确认的登录</div>';
  } catch (e) {
    box.innerHTML = `<div class="set-empty">读取失败：${esc(e.message)}</div>`;
  }
  // 面板离开 DOM（切走 tab）就停掉轮询，避免后台空转
  clearInterval(authPendingTimer);
  authPendingTimer = setInterval(() => {
    if (!document.body.contains(box)) {
      clearInterval(authPendingTimer);
      authPendingTimer = null;
      return;
    }
    loadAuthPending(root);
  }, 3000);
}

async function loadAuthSessions(root) {
  const sesBox = root.querySelector('#auth-sessions');
  if (!sesBox) return;
  try {
    const j = await _authApi('/api/auth/admin/sessions');
    const usage = j.usage || {};
    const uLabels = usage.labels || {desktop: '电脑', phone: '手机', tablet: '平板'};
    const limitLine = Object.keys(usage.limits || {}).map(k =>
      `${esc(uLabels[k] || k)} ${(usage.online || {})[k] || 0}/${usage.limits[k]}`
    ).join(' · ');
    // 只列在线会话：离线会话（换设备/关页面之后）不占版面，也不代表设备真的在用
    const shown = (j.sessions || []).filter(s => s.online);
    const summary = limitLine
      ? `<div class="res-row"><div class="res-main"><div class="res-sub">
           同类型设备上限：${limitLine}（电脑仅限本机登录，手机仅限 iPhone；在线 = 最近 3 分钟有请求）</div></div></div>`
      : '';
    sesBox.innerHTML = summary + (shown.map(s => {
      const mine = !!s.sid && s.sid === authMe.session;          // 正在用这一条会话
      const sameDev = !!s.device_id && s.device_id === authMe.device;
      const typeLabel = s.device_type === 'phone' ? '手机'
        : s.device_type === 'tablet' ? '平板' : '电脑';
      return `
      <div class="res-row">
        <span class="sa-icowrap auth-ava">${_deviceIcon(s.device_type)}</span>
        <div class="res-main">
          <div class="res-name">${esc(s.username)}
            <span class="auth-badge">${esc(s.device_name || '未知设备')}</span>
            ${s.online ? '<span class="res-run ok">在线</span>'
              : '<span class="res-run off">离线</span>'}
            ${mine ? '<span class="auth-badge is-me">本机</span>'
              : sameDev ? '<span class="auth-badge is-me">本设备</span>' : ''}</div>
          <div class="res-sub">${esc([typeLabel, s.device_model, s.device_os, s.device_browser]
              .filter(Boolean).join(' · '))}<br>
            IP ${esc(s.ip || '-')} ·
            活跃 ${esc((s.last_seen_at || '-').replace('T', ' '))}<br>
            登录于 ${esc((s.created_at || '-').replace('T', ' '))}</div>
        </div>
        ${s.device_id ? `<button class="set-btn" data-action="auth-dev-rename"
          data-uid="${s.uid}" data-device="${esc(s.device_id)}" data-name="${esc(s.device_name || '')}"
          type="button">命名</button>` : ''}
        <button class="set-btn" data-action="auth-kick" data-sid="${esc(s.sid || '')}"
                type="button"${(!s.sid || mine) ? ' disabled' : ''}>踢下线</button>
      </div>`;
    }).join('') || '<div class="set-empty">当前没有在线会话</div>');
  } catch (e) {
    sesBox.innerHTML = `<div class="set-empty">读取失败：${esc(e.message)}</div>`;
  }
}

async function loadAuthDevices(root) {
  const devBox = root.querySelector('#auth-devices');
  if (!devBox) return;
  try {
    const j = await _authApi('/api/auth/admin/devices');
    devBox.innerHTML = (j.devices || []).map(d => {
      const current = !!d.device_id && d.device_id === authMe.device;
      const kind = d.type_label || (d.type === 'phone' ? '手机' : d.type === 'tablet' ? '平板' : '电脑');
      return `
      <div class="res-row">
        <span class="sa-icowrap auth-ava">${_deviceIcon(d.type)}</span>
        <div class="res-main">
          <div class="res-name">${esc(d.name)}
            ${d.online ? '<span class="res-run ok">在线</span>'
              : '<span class="res-run off">离线</span>'}
            ${current ? '<span class="auth-badge is-me">本设备</span>' : ''}
            <span class="auth-badge">${esc(d.username)}</span>
            ${d.sessions ? `<span class="res-run ok">${d.sessions} 个会话</span>` : ''}</div>
          <div class="res-sub">${esc([kind, d.model, d.os, d.browser].filter(Boolean).join(' · '))}
            · 首次 ${esc((d.first_seen_at || '-').replace('T', ' '))}
            · 最近 ${esc((d.last_seen_at || '-').replace('T', ' '))}
            · IP ${esc(d.last_ip || '-')}</div>
        </div>
        <button class="set-btn" data-action="auth-dev-rename" data-uid="${d.uid}"
                data-device="${esc(d.device_id)}" data-name="${esc(d.custom_name || '')}"
                type="button">命名</button>
        <button class="set-btn danger" data-action="auth-dev-remove" data-uid="${d.uid}"
                data-device="${esc(d.device_id)}" data-name="${esc(d.name)}"
                type="button">移除</button>
      </div>`;
    }).join('') || '<div class="set-empty">还没有识别到设备，登录一次就会出现</div>';
  } catch (e) {
    devBox.innerHTML = `<div class="set-empty">读取失败：${esc(e.message)}</div>`;
  }
}

async function loadAuthTunnel(root) {
  const box = root.querySelector('#auth-tunnel');
  if (!box) return;
  try {
    const j = await _authApi('/api/tunnel/status');
    const running = !!j.running && !!j.url;
    const provider = j.provider === 'cloudflared' ? 'Cloudflare 临时隧道（免账号）'
      : j.provider === 'ssh' ? 'localhost.run 免费隧道' : '—';
    const err = j.error
      ? `<div class="res-sub" style="color:#ff7b7b">${esc(j.error)}</div>` : '';
    box.innerHTML = `
      <div class="res-row">
        <div class="res-main">
          <div class="res-name">
            ${running ? '<span class="res-run ok">已开启</span>'
                      : '<span class="res-run off">未开启</span>'}
            <span class="auth-badge">${esc(provider)}</span>
            ${j.url && !j.ready ? '<span class="res-run off">边缘连接中</span>' : ''}</div>
          <div class="res-sub">${j.url
            ? `公网地址：<a href="${esc(j.url)}/m" target="_blank" rel="noopener">${esc(j.url)}</a><br>
               手机在 4G/5G 下打开即可登录，账号和局域网一致；关掉后地址立即失效。`
            : '开启后这里显示公网地址。只转发手机端页面（/m、/api/m/*），桌面全功能不会暴露。'}</div>
          ${err}
        </div>
        <button class="set-btn" data-action="auth-tunnel-refresh" type="button">刷新</button>
        ${j.url ? `<button class="set-btn" data-action="auth-tunnel-copy"
          data-url="${esc(j.url)}" type="button">复制</button>` : ''}
        <button class="set-btn${running ? ' danger' : ' primary'}" data-action="${
          running ? 'auth-tunnel-stop' : 'auth-tunnel-start'}" type="button">${
          running ? '关闭' : '开启'}</button>
      </div>`;
  } catch (e) {
    box.innerHTML = `<div class="set-empty">读取失败：${esc(e.message)}</div>`;
  }
}

async function authTunnelStart(root) {
  toast('🌐', '外网访问', '正在建立隧道并验证连通，最多等 70 秒…');
  try {
    const j = await _authApi('/api/tunnel/start', { method: 'POST', body: '{}' });
    toast('✅', '外网访问', j.url ? '已开启：' + j.url : (j.msg || '已开启'));
  } catch (e) {
    toast('⚠️', '外网访问', e.message || '启动失败');
  }
  await loadAuthTunnel(root);
}

async function authTunnelStop(root) {
  try {
    await _authApi('/api/tunnel/stop', { method: 'POST', body: '{}' });
    toast('✅', '外网访问', '已关闭');
  } catch (e) {
    toast('⚠️', '外网访问', e.message || '关闭失败');
  }
  await loadAuthTunnel(root);
}

async function loadAuthTotp(root) {
  const box = root.querySelector('#auth-2fa');
  if (!box) return;
  if (authBootstrapMode) {
    box.innerHTML = '<div class="set-empty">创建账号后才能为账号开启两步验证</div>';
    return;
  }
  try {
    const st = await _authApi('/api/auth/2fa');
    if (st.enabled) {
      box.innerHTML = `
      <div class="res-row">
        <span class="sa-icowrap auth-ava">🔐</span>
        <div class="res-main">
          <div class="res-name">已开启 <span class="auth-badge is-me">登录需动态验证码</span></div>
          <div class="res-sub">认证器每 30 秒生成一个 6 位验证码；换手机或手机丢失可让管理员重置。</div>
        </div>
        <button class="set-btn" data-action="auth-2fa-disable" type="button">关闭</button>
      </div>`;
    } else {
      box.innerHTML = `
      <div class="res-row">
        <span class="sa-icowrap auth-ava">🔓</span>
        <div class="res-main">
          <div class="res-name">未开启${st.pending ? ' <span class="auth-badge is-new">待验证</span>' : ''}</div>
          <div class="res-sub">开启后登录要多输一个动态码 —— 密码泄露也进不来。</div>
        </div>
        <button class="set-btn primary" data-action="auth-2fa-setup" type="button"
                data-pending="${st.pending ? '1' : ''}">${st.pending ? '继续绑定' : '开启两步验证'}</button>
      </div>`;
    }
  } catch (e) {
    // 主进程还没加载新版 auth_api 时会 404 —— 明确告诉用户重启即可，而不是「读取失败」
    box.innerHTML = '<div class="set-empty">两步验证接口暂不可用：重启工作台后生效</div>';
  }
}

/* 绑定弹窗：二维码 + 手动密钥 + 6 位验证码。返回验证码字符串，取消返回 null。 */
function authTotpBindModal(payload) {
  return new Promise(resolve => {
    const mask = document.createElement('div');
    mask.className = 'auth-modal-mask';
    mask.innerHTML = `
      <div class="auth-modal" role="dialog" aria-modal="true">
        <div class="auth-modal-title">绑定认证器</div>
        <div class="auth-modal-desc">用 Google Authenticator、Microsoft Authenticator 等 App
          扫描二维码；扫不了就手动录入下面的密钥。</div>
        <div class="auth-qr">${payload.svg || '<span class="dim-note">二维码生成失败，请手动录入密钥</span>'}</div>
        <div class="auth-secret">${esc(payload.secret_grouped || payload.secret || '')}</div>
        <label class="auth-modal-label">输入 App 生成的 6 位验证码</label>
        <input class="auth-modal-input" type="text" inputmode="numeric" maxlength="6"
               placeholder="6 位数字" autocomplete="one-time-code">
        <div class="auth-modal-msg"></div>
        <div class="auth-modal-actions">
          <button class="set-btn" data-m="cancel" type="button">取消</button>
          <button class="set-btn primary" data-m="ok" type="button">开启</button>
        </div>
      </div>`;
    document.body.appendChild(mask);
    const input = mask.querySelector('.auth-modal-input');
    const msg = mask.querySelector('.auth-modal-msg');
    setTimeout(() => input.focus(), 30);
    const done = v => { mask.remove(); document.removeEventListener('keydown', onKey); resolve(v); };
    const submit = () => {
      const v = input.value.replace(/\s+/g, '');
      if (!/^\d{6}$/.test(v)) { msg.textContent = '请输入 6 位数字验证码'; return; }
      done(v);
    };
    const onKey = e => {
      if (e.key === 'Escape') done(null);
      if (e.key === 'Enter' && document.activeElement === input) { e.preventDefault(); submit(); }
    };
    document.addEventListener('keydown', onKey);
    mask.addEventListener('mousedown', e => { if (e.target === mask) done(null); });
    mask.querySelector('[data-m="cancel"]').onclick = () => done(null);
    mask.querySelector('[data-m="ok"]').onclick = submit;
  });
}

/* 关闭弹窗：密码 + 当前动态码（两道确认）。返回 {password, code}，取消返回 null。 */
function authTotpDisableModal() {
  return new Promise(resolve => {
    const mask = document.createElement('div');
    mask.className = 'auth-modal-mask';
    mask.innerHTML = `
      <div class="auth-modal" role="dialog" aria-modal="true">
        <div class="auth-modal-title">关闭两步验证</div>
        <div class="auth-modal-desc">关闭后登录只验密码。手机丢失时请让管理员在「账号」里重置。</div>
        <label class="auth-modal-label">当前密码</label>
        <input class="auth-modal-input" type="password" placeholder="当前密码" autocomplete="off">
        <label class="auth-modal-label">认证器中的 6 位验证码</label>
        <input class="auth-modal-input" type="text" inputmode="numeric" maxlength="6"
               placeholder="6 位数字" autocomplete="one-time-code">
        <div class="auth-modal-msg"></div>
        <div class="auth-modal-actions">
          <button class="set-btn" data-m="cancel" type="button">取消</button>
          <button class="set-btn danger" data-m="ok" type="button">关闭</button>
        </div>
      </div>`;
    document.body.appendChild(mask);
    const [pwd, code] = mask.querySelectorAll('.auth-modal-input');
    const msg = mask.querySelector('.auth-modal-msg');
    setTimeout(() => pwd.focus(), 30);
    const done = v => { mask.remove(); document.removeEventListener('keydown', onKey); resolve(v); };
    const submit = () => {
      const p = pwd.value, c = code.value.replace(/\s+/g, '');
      if (!p) { msg.textContent = '请输入当前密码'; return; }
      if (!/^\d{6}$/.test(c)) { msg.textContent = '请输入 6 位数字验证码'; return; }
      done({ password: p, code: c });
    };
    const onKey = e => {
      if (e.key === 'Escape') done(null);
      if (e.key === 'Enter') { e.preventDefault(); submit(); }
    };
    document.addEventListener('keydown', onKey);
    mask.addEventListener('mousedown', e => { if (e.target === mask) done(null); });
    mask.querySelector('[data-m="cancel"]').onclick = () => done(null);
    mask.querySelector('[data-m="ok"]').onclick = submit;
  });
}

async function authTotpSetup(box) {
  const pwd = await authAsk({
    title: '开启两步验证',
    desc: '下一步会显示二维码：用认证器 App 扫码，再输入它生成的 6 位验证码完成开启。',
    label: '请输入当前密码以继续', type: 'password', placeholder: '当前密码',
    minLength: 1, confirmText: '下一步',
  });
  if (pwd === null) return;
  try {
    const payload = await _authApi('/api/auth/2fa/setup', {
      method: 'POST', body: JSON.stringify({ password: pwd }) });
    const code = await authTotpBindModal(payload);
    if (code === null) return;
    const j = await _authApi('/api/auth/2fa/enable', {
      method: 'POST', body: JSON.stringify({ code }) });
    toast('🔐', '两步验证', j.msg || '已开启');
    authMe.totp_enabled = true;
    await loadAuthPage(box);
  } catch (e) {
    toast('⚠️', '鉴权', e.message || '操作失败');
  }
}

async function authTotpDisable(box) {
  const v = await authTotpDisableModal();
  if (!v) return;
  try {
    const j = await _authApi('/api/auth/2fa/disable', {
      method: 'POST', body: JSON.stringify(v) });
    toast('🔓', '两步验证', j.msg || '已关闭');
    authMe.totp_enabled = false;
    await loadAuthPage(box);
  } catch (e) {
    toast('⚠️', '鉴权', e.message || '操作失败');
  }
}

async function authResetTotp(uid, name, box) {
  if (!confirm(`重置「${name}」的两步验证？\n该用户所有设备会被踢下线，之后登录只需密码，可重新绑定。`)) return;
  try {
    const j = await _authApi(`/api/auth/admin/users/${uid}/2fa/reset`, { method: 'POST' });
    toast('🔐', '鉴权', j.msg || '已重置');
    await loadAuthPage(box);
  } catch (e) {
    toast('⚠️', '鉴权', e.message || '操作失败');
  }
}

async function loadAuthLogs(root) {
  const logBox = root.querySelector('#auth-logins');
  root.querySelectorAll('.auth-chip').forEach(el =>
    el.classList.toggle('active', (el.dataset.filter || 'all') === authLogFilter));
  const lim = root.querySelector('#auth-log-limit');
  if (lim) lim.value = String(authLogLimit);
  if (!logBox) return;
  const countEl = root.querySelector('#auth-log-count');
  logBox.innerHTML = '<div class="set-empty">加载中…</div>';
  const q = new URLSearchParams({ limit: authLogLimit });
  if (authLogFilter === 'success') q.set('ok', '1');
  if (authLogFilter === 'fail') q.set('ok', '0');
  try {
    const j = await _authApi('/api/auth/admin/logins?' + q.toString());
    if (countEl) countEl.textContent = `（当前显示 ${j.logins.length} 条）`;
    logBox.innerHTML = (j.logins || []).map(l => `
      <div class="res-row auth-log">
        <span class="auth-log-ts">${esc((l.ts || '').replace('T', ' '))}</span>
        <div class="auth-log-who">
          <span class="auth-log-name">${esc(l.username || '-')}
            ${l.new_device ? '<span class="auth-badge is-new">新设备</span>' : ''}</span>
          <span class="auth-log-sub">${esc(l.device || '未知设备')} · ${esc(l.ip || '-')}</span>
        </div>
        <span class="res-run ${l.ok ? 'ok' : 'off'}" title="${esc(l.reason || '')}">${l.ok ? '成功' : esc(l.reason || '失败')}</span>
      </div>`).join('')
      || `<div class="set-empty">${authLogFilter === 'fail' ? '没有失败记录'
        : authLogFilter === 'success' ? '没有成功记录' : '还没有记录'}</div>`;
  } catch (e) {
    logBox.innerHTML = `<div class="set-empty">读取失败：${esc(e.message)}</div>`;
  }
}

async function authAddUser() {
  const name = $('#auth-new-name').value.trim();
  const pass = $('#auth-new-pass').value;
  const noteEl = $('#auth-new-note');
  const note = noteEl ? noteEl.value.trim() : '';
  if (!name || !pass) return toast('⚠️', '鉴权', '请填写用户名和密码');
  try {
    const j = await _authApi('/api/auth/admin/users', {
      method: 'POST', body: JSON.stringify({ username: name, password: pass, note }) });
    toast('🛡', '鉴权', `用户 ${j.user.username} 已创建`);
  } catch (e) {
    return toast('⚠️', '鉴权', e.message || '创建失败');
  }
  $('#auth-new-name').value = ''; $('#auth-new-pass').value = '';
  if (noteEl) noteEl.value = '';
  if (authBootstrapMode) {          // 第一个管理员建好 → 全面生效，回登录页重新进入
    toast('🛡', '鉴权', '管理员已创建，即将跳转登录页…');
    _goLogin();
    return;
  }
  loadAuthPage($('#set-content'));
}

async function authToggleUser(uid, want) {
  if (!want && uid === authMe.id
      && !confirm('停用自己会立即退出当前登录，确定继续？')) {
    return loadAuthPage($('#set-content'));      // 刷新以回滚开关状态
  }
  try {
    await _authApi(`/api/auth/admin/users/${uid}`, {
      method: 'PATCH', body: JSON.stringify({ enabled: want }) });
    toast(want ? '✅' : '⛔', '鉴权', want ? '已启用' : '已停用，该用户已被踢下线');
  } catch (e) {
    toast('⚠️', '鉴权', e.message || '操作失败');
  }
  loadAuthPage($('#set-content'));
}

async function authEditNote(uid, name, note) {
  const v = await authAsk({
    title: '编辑备注', desc: `用户 ${name} 的备注只有管理员能看到。`,
    label: '备注', value: note, placeholder: '例如：手机 / 客厅平板', confirmText: '保存',
  });
  if (v === null) return;
  try {
    await _authApi(`/api/auth/admin/users/${uid}`, {
      method: 'PATCH', body: JSON.stringify({ note: v }) });
    toast('📝', '鉴权', v ? '备注已保存' : '备注已清空');
  } catch (e) {
    toast('⚠️', '鉴权', e.message || '保存失败');
  }
  loadAuthPage($('#set-content'));
}

async function authResetPassword(uid, name) {
  const pass = await authAsk({
    title: '重置密码',
    desc: `将同时踢掉 ${name} 的全部会话；如果这是你本人，当前设备也会退出登录。`,
    label: '新密码（至少 6 位）', type: 'password', minLength: 6,
    confirmText: '重置', danger: true,
  });
  if (pass === null) return;
  try {
    const j = await _authApi(`/api/auth/admin/users/${uid}/password`, {
      method: 'POST', body: JSON.stringify({ password: pass }) });
    toast('🔑', '鉴权', j.msg || '密码已重置');
    if (uid === authMe.id) _goLogin();      // 自己的密码被重置 → 本机会话已失效
  } catch (e) {
    toast('⚠️', '鉴权', e.message || '重置失败');
  }
}

async function authDeleteUser(uid, name) {
  if (!confirm(`确定删除用户 ${name}？其所有会话将一并吊销。`)) return;
  try {
    await _authApi(`/api/auth/admin/users/${uid}`, { method: 'DELETE' });
    toast('🗑', '鉴权', `用户 ${name} 已删除`);
    if (uid === authMe.id) return _goLogin();      // 删掉自己 → 会话已失效
  } catch (e) {
    toast('⚠️', '鉴权', e.message || '删除失败');
  }
  loadAuthPage($('#set-content'));
}

async function authKickSession(sid) {
  if (!sid) return toast('⚠️', '鉴权', '该会话没有可用标识，请刷新列表');
  if (!confirm('踢掉这台设备的会话？它需要重新登录。')) return;
  const j = await _authApi('/api/auth/admin/sessions/revoke', {
    method: 'POST', body: JSON.stringify({ sid }) });
  toast('👢', '鉴权', j.msg || '已踢出该会话');
  loadAuthPage($('#set-content'));
}

async function authDeviceRename(uid, deviceId, current) {
  if (!deviceId) return;
  const name = await authAsk({
    title: '给设备命名',
    desc: '清空后恢复 UA 自动识别名。命名只影响显示，不改变会话。',
    label: '设备名（最多 40 字）', value: current, placeholder: '例如：我的手机 / 客厅平板',
    confirmText: '保存',
  });
  if (name === null) return;
  try {
    const j = await _authApi('/api/auth/admin/devices/rename', {
      method: 'POST', body: JSON.stringify({ uid, device_id: deviceId, name }) });
    toast('🏷', '鉴权', j.msg || '设备名已更新');
  } catch (e) {
    toast('⚠️', '鉴权', e.message || '命名失败');
  }
  loadAuthPage($('#set-content'));
}

async function authDeviceRemove(uid, deviceId, name) {
  if (!deviceId) return;
  const self = uid === authMe.id && deviceId === authMe.device;
  const tip = self
    ? `这是你当前正在用的设备。移除后本机会话立即失效、需要重新登录，确定继续？`
    : `移除设备「${name || '该设备'}」？它上面的会话会全部失效，下次登录会重新识别为新设备。`;
  if (!confirm(tip)) return;
  try {
    const j = await _authApi('/api/auth/admin/devices/remove', {
      method: 'POST', body: JSON.stringify({ uid, device_id: deviceId }) });
    toast('🧹', '鉴权', j.msg || '设备已移除');
    if (self) return _goLogin();
  } catch (e) {
    toast('⚠️', '鉴权', e.message || '移除失败');
  }
  loadAuthPage($('#set-content'));
}

async function authLogout() {
  try {
    await fetch('/api/auth/logout', { method: 'POST' });
  } catch (e) { /* 网络异常也照样回登录页，服务端会话会自然过期 */ }
  location.replace('/login');
}

async function authRevokeAll() {
  if (!confirm('吊销全部会话？所有设备（包括本机）都要重新登录。')) return;
  try {
    const j = await _authApi('/api/auth/admin/sessions/revoke', {
      method: 'POST', body: JSON.stringify({}) });
    toast('👢', '鉴权', j.msg || '已吊销全部会话');
    _goLogin();
  } catch (e) {
    toast('⚠️', '鉴权', e.message || '操作失败');
  }
}

async function authChangeOwnPassword() {
  const oldp = $('#auth-old-pass').value, n1 = $('#auth-new1-pass').value, n2 = $('#auth-new2-pass').value;
  if (!oldp || !n1) return toast('⚠️', '鉴权', '请填写旧密码和新密码');
  if (n1 !== n2) return toast('⚠️', '鉴权', '两次输入的新密码不一致');
  try {
    const j = await _authApi('/api/auth/password', {
      method: 'POST', body: JSON.stringify({ old: oldp, new: n1 }) });
    toast('🔑', '鉴权', j.msg || '密码已修改，即将跳转登录页…');
    _goLogin();
  } catch (e) {
    toast('⚠️', '鉴权', e.message || '修改失败');
  }
}

/* ---------------- 应用管理（控制中台功能迁移） ---------------- */
/* ---------------- 外观：整体配色 / 桌面壁纸库 / 桌面卡片显示 ----------------
   偏好的权威副本在后端 data/setting/ui.json，浏览器 localStorage 只是本地缓存
   （见下面的 uiPrefSet / loadUiPrefs），换浏览器 / 换入口都是同一套：
     wb_theme     配色预设 id（classic / warm / cool / dark，写 html[data-theme]）
     wb_wallpaper 壁纸 id（'builtin:<file>' 随仓库分发 | 'file:<file>' 用户上传）
     wb_wp_dim    遮罩浓度 0.35~1.00       wb_wp_blur 背景虚化 0~20px
     wb_card_hidden / wb_card_order  与桌面长按编辑共用同一份偏好
   壁纸库走后端：GET/POST /api/setting/wallpapers、/wallpapers/delete、/wallpaper/<file>。 */
const THEME_KEY = 'wb_theme';
const WP_KEY = 'wb_wallpaper';
const WP_DIM_KEY = 'wb_wp_dim';
const WP_BLUR_KEY = 'wb_wp_blur';
const WALLPAPER_TIP = 'png / jpg / gif / bmp / webp，大小不限';
const CARD_ALPHA_KEY = 'wb_card_alpha';   // %（0~100，越大越不透明），空 = 100
const CARD_ALPHA_V2_KEY = 'wb_card_alpha_v2';   // 刻度版本标记（旧版是 0~30，见 migrateCardAlpha）
const CARD_BLUR_KEY = 'wb_card_blur';     // px（0~40），空 = CARD_BLUR_DEFAULT
const CARD_STYLE_KEY = 'wb_card_style';   // 'glass' | 'paper'，空 = 'glass'（默认透明，透出壁纸）
const CARD_INK_KEY = 'wb_card_ink';       // 'dark' | 'light' | '#rrggbb'，空 = 'dark'（透明磨砂面上默认黑字）
const CARD_ALPHA_MAX = 100;
const CARD_ALPHA_MAX_V1 = 30;             // 旧刻度上限：那版滑块只叠白雾
const CARD_BLUR_MAX = 40;
const CARD_BLUR_DEFAULT = 28;
/* 卡片面的可读性下限（2026-11-10 卡片改成透明磨砂时加的）：
   滑块允许拖到 0，但 0 不能真的等于「什么都没有」—— 模糊为 0 时壁纸纹理直接压在字底下。
   白雾那个下限（12% / 白字档 55%）在 style.css 的 --wb-card-face-a 里，因为浅色字档要整块换色。 */
const CARD_BLUR_FLOOR = 12;               // blur() 下限（px）

/* 界面偏好的权威副本在后端 data/setting/ui.json（GET/POST /api/setting/ui）。
   localStorage 只当本地缓存：改一下立刻写本地（同步生效、不卡手）+ 防抖回传后端；
   启动时先拉后端覆盖本地 —— 换浏览器 / 换入口（Chrome ↔ Edge、--app 窗口 ↔ 普通标签页）
   看到的就是同一套偏好。后端不可用时退回纯本地，不阻塞任何交互。 */
const UI_PREF_KEYS = ['wb_theme', 'wb_wallpaper', 'wb_wp_dim', 'wb_wp_blur',
  'wb_card_style', 'wb_card_alpha', 'wb_card_blur', 'wb_card_ink',
  'wb_card_order', 'wb_card_hidden', 'wb_desk_tab', 'wb_hotlist_src',
  'wb_dock_visible', 'wb_dock_hidden'];
let uiPushTimer = null;
let uiPushBuf = {};

function uiLocalSet(key, val) {
  try { localStorage.setItem(key, val); } catch (e) { /* 隐私模式：只剩后端那一份 */ }
}
function uiLocalRemove(key) {
  try { localStorage.removeItem(key); } catch (e) { /* 忽略 */ }
}
/* 改一下偏好：本地立即写 + 回传后端（500ms 防抖合并，拖滑块不会狂发请求） */
function uiPrefSet(key, val) {
  uiLocalSet(key, val);
  uiPush(key, val);
}
function uiPrefRemove(key) {
  uiLocalRemove(key);
  uiPush(key, null);
}
function uiPush(key, val) {
  if (state.demo) return;                     // 后端不可用时只留本地
  uiPushBuf[key] = val;
  clearTimeout(uiPushTimer);
  uiPushTimer = setTimeout(uiFlush, 500);
}
async function uiFlush() {
  const prefs = uiPushBuf;
  uiPushBuf = {};
  if (!Object.keys(prefs).length) return;
  try {
    await fetch('/api/setting/ui', {
      method: 'POST', headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ prefs: prefs }),
    });
  } catch (e) { /* 发不出去就保持本地那份，下次启动仍可用 */ }
}
/* 关窗/刷新时把还没回传的改动兜出去（fetch 会被中断，用 sendBeacon） */
window.addEventListener('pagehide', () => {
  if (!Object.keys(uiPushBuf).length) return;
  clearTimeout(uiPushTimer);
  const body = JSON.stringify({ prefs: uiPushBuf });
  uiPushBuf = {};
  try { navigator.sendBeacon('/api/setting/ui', new Blob([body], { type: 'application/json' })); }
  catch (e) { /* 忽略 */ }
});

/* 启动时先拉后端偏好：覆盖本地；本地有、后端还没有的补传一次（老数据首次升级） */
async function loadUiPrefs() {
  let remote = null;
  try {
    const j = await (await fetch('/api/setting/ui', { cache: 'no-store' })).json();
    if (j && j.ok && j.prefs) remote = j.prefs;
  } catch (e) { /* 后端不可用：以本地为准 */ }
  if (!remote) return;
  const missing = {};
  UI_PREF_KEYS.forEach(k => {
    if (k in remote) uiLocalSet(k, String(remote[k]));
    else {
      const local = localStorage.getItem(k);
      if (local !== null) missing[k] = local;
    }
  });
  if (!Object.keys(missing).length) return;
  try {
    await fetch('/api/setting/ui', {
      method: 'POST', headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ prefs: missing }),
    });
  } catch (e) { /* 忽略 */ }
}

/* sw 四格 = [玻璃底色, 玻璃底色2, 强调色, 面板色]，与 style.css 各预设逐值对应 */
const THEME_PRESETS = [
  { id: 'classic', name: '经典', desc: '深蓝玻璃 · 冷白面板',
    sw: ['#0d1533', '#141033', '#3478f6', '#ffffff'] },
  { id: 'warm', name: '暖阳', desc: '暖褐玻璃 · 米色面板',
    sw: ['#2a1808', '#3a2410', '#e8760f', '#fffdf9'] },
  { id: 'cool', name: '冷调', desc: '深青玻璃 · 冷灰面板',
    sw: ['#071c2e', '#0a2942', '#0b9dc4', '#fbfdff'] },
  { id: 'dark', name: '暗夜', desc: '纯黑玻璃 · 深灰面板',
    sw: ['#000000', '#0b0b0e', '#0a84ff', '#1c1c1e'] },
];

let wpLib = null;                       // GET /api/setting/wallpapers 的返回

/* 兼容早期版本存的 'jpg' / 'png'（那时只有两张内置图，值不带前缀） */
function normWallpaperId(raw) {
  if (!raw) return 'builtin:wallpaper.jpg';
  if (raw.indexOf(':') >= 0) return raw;
  return 'builtin:wallpaper.' + raw;
}
function curWallpaperId() { return normWallpaperId(localStorage.getItem(WP_KEY)); }

/* 自绘 range 的填充比例（原生未填充轨道不跟主题，暗色下仍是浅灰） */
function pctOf(v, min, max) {
  return (((v - min) / (max - min)) * 100).toFixed(2);
}
function paintSlider(el) {
  if (!el) return;
  el.style.setProperty('--wp-fill', pctOf(+el.value, +el.min || 0, +el.max || 100) + '%');
}

/* 卡片质感：滑块直接控制卡片深色基底的浓度（CSS 里 --card-tint 由 --wb-card-alpha 换算）。
   0% = 最通透（.26 底色），100% = 主题给的浓度（.93~.97，近乎不透）。
   旧版滑块是 0~30% 且只叠白雾，升级时按比例换算一次，避免卡片突然变透。 */
function cardAlphaDefault() { return CARD_ALPHA_MAX; }
function migrateCardAlpha() {
  if (localStorage.getItem(CARD_ALPHA_V2_KEY)) return;
  const raw = localStorage.getItem(CARD_ALPHA_KEY);
  if (raw !== null) {
    const v = parseFloat(raw);
    if (isFinite(v) && v <= CARD_ALPHA_MAX_V1) {
      uiPrefSet(CARD_ALPHA_KEY,
        String(+(v / CARD_ALPHA_MAX_V1 * 100).toFixed(1)));
    }
  }
  localStorage.setItem(CARD_ALPHA_V2_KEY, '1');
}
function curCardAlpha() {
  migrateCardAlpha();
  const v = parseFloat(localStorage.getItem(CARD_ALPHA_KEY));
  return isFinite(v) ? Math.min(CARD_ALPHA_MAX, Math.max(0, v)) : cardAlphaDefault();
}
function curCardBlur() {
  const v = parseFloat(localStorage.getItem(CARD_BLUR_KEY));
  return isFinite(v) ? Math.min(CARD_BLUR_MAX, Math.max(0, v)) : CARD_BLUR_DEFAULT;
}
function fmtPct(v) { return String(+Number(v).toFixed(1)) + '%'; }

function applyCardGlass() {
  const rs = document.documentElement.style;
  const hasA = localStorage.getItem(CARD_ALPHA_KEY) !== null;
  const hasB = localStorage.getItem(CARD_BLUR_KEY) !== null;
  const a = curCardAlpha(), b = curCardBlur();
  if (hasA) rs.setProperty('--wb-card-alpha', String(a / 100));
  else rs.removeProperty('--wb-card-alpha');           // 交回主题默认
  if (hasB) rs.setProperty('--wb-card-blur', b + 'px');
  else rs.removeProperty('--wb-card-blur');
  // 卡片面（.widget / .card-skel / #desk-news / .gp-card 共用）的模糊读下面这个：
  //   模糊 = max(12px, 滑块) —— 下限写在这里而不是 CSS，是因为 filter 里的数学函数兼容性没底。
  //   白雾浓度不在这里算：它由 CSS 的 --wb-card-face-a 用同一份 --wb-card-alpha 换出来，
  //   因为浅色字档要把「白雾」整个换成「深玻璃」，颜色得由 data-ink 决定（CSS 侧更直观）。
  rs.setProperty('--wb-card-face-blur', Math.max(CARD_BLUR_FLOOR, b) + 'px');
  // 模糊越小，壁纸的彩色越直接穿进卡片 —— 饱和度跟着回落，免得卡内突兀地“更艳一块”
  rs.setProperty('--wb-card-sat', String(Math.round(100 + b * 2.5)) + '%');
}

/* ---------------- 卡片字色档位：深色 / 浅色 / 自定义 ----------------
   卡片面是浅色磨砂（见 style.css 的 .widget 规则），白字会糊 → 字色独立成一档。
   CSS 侧 html[data-ink="dark|light"] 只覆盖墨色与配套的线条 / 内嵌块 / 投影；
   自定义色走内联 --wb-card-fg*，并按亮度把 data-ink 设成 dark / light 挑配套色。
   和「玻璃 / 纸白」是两条正交的轴，任意组合都成立。 */
function curCardInk() {
  const v = localStorage.getItem(CARD_INK_KEY);
  if (!v) return 'dark';                                  // 空 = 深色字（浅色磨砂面）
  if (v === 'dark' || v === 'light') return v;
  return /^#[0-9a-f]{6}$/i.test(v) ? v.toLowerCase() : 'dark';
}
function inkIsPreset(v) { return v === 'dark' || v === 'light'; }
function hexRgb(hex) {
  return [1, 3, 5].map(i => parseInt(hex.slice(i, i + 2), 16));
}
function applyCardInk() {
  const root = document.documentElement, rs = root.style;
  const v = curCardInk();
  ['--wb-card-fg', '--wb-card-fg-2', '--wb-card-fg-3'].forEach(k => rs.removeProperty(k));
  if (inkIsPreset(v)) { root.dataset.ink = v; return; }
  const [r, g, b] = hexRgb(v);
  // 亮度按 WCAG 的相对亮度近似（0.2126/0.7152/0.0722）取阈值 .55：
  // 亮字配「浅色档」的白描边/黑内嵌，暗字配「深色档」的墨描边，别让线比字还跳。
  const lum = (0.2126 * r + 0.7152 * g + 0.0722 * b) / 255;
  root.dataset.ink = lum < .55 ? 'dark' : 'light';
  rs.setProperty('--wb-card-fg', v);
  rs.setProperty('--wb-card-fg-2', `rgba(${r},${g},${b},.76)`);
  rs.setProperty('--wb-card-fg-3', `rgba(${r},${g},${b},.52)`);
}

/* 卡片质感档位：两种互斥的「面」
     paper = 纸白实心（白卡 + 极细描边），锐利、层级清楚，任何壁纸上都读得清
     glass = 透明磨砂（淡白玻璃 + 模糊，和右侧快讯栏同款），透出壁纸但字不糊
   只有 glass 下那两个滑块（不透明度 / 模糊）才有意义，paper 下自动置灰。
   字色另走 applyCardInk()，两条轴互不影响。
   CSS 侧是 html[data-card="paper"] 这一层在做覆盖，这里只负责写属性。 */
const CARD_STYLES = [
  { id: 'glass', name: '透明磨砂', desc: '同右侧快讯栏 · 透出壁纸' },
  { id: 'paper', name: '纸白', desc: '实心 · 锐利 · 不透明' },
];

function curCardStyle() {
  const v = localStorage.getItem(CARD_STYLE_KEY);
  return v === 'paper' ? 'paper' : 'glass';   // 默认玻璃：卡片要透，不能挡住壁纸
}

function applyCardStyle() {
  const s = curCardStyle();
  if (s === 'glass') delete document.documentElement.dataset.card;
  else document.documentElement.dataset.card = s;
  // 纸白档下两个滑块不再置灰（那是「调不了」的元凶）：改成可拖 + 顶部提示，
  // 一拖就自动切到玻璃档（见 bindCardGlass 的 ensureGlass），调多少都立刻见效。
  const box = $('#settings-body') || document;
  const note = $('#card-glass-note', box);
  if (note) note.hidden = (s !== 'paper');
  const gridEl = $('#card-style-grid', box);
  if (gridEl) gridEl.querySelectorAll('.thm-card').forEach(c => c.classList.toggle('on', c.dataset.cstyle === s));
  const dimRow = $('#card-alpha', box);
  if (dimRow) dimRow.closest('.set-row').style.opacity = s === 'paper' ? '.7' : '';
  const blurRow = $('#card-blur', box);
  if (blurRow) blurRow.closest('.set-row').style.opacity = s === 'paper' ? '.7' : '';
}

/* 主题切换会改 --wb-glass-a（卡片底色默认值）→ 滑块显示要跟着重算 */
function syncCardGlassInputs(box) {
  const a = $('#card-alpha', box), b = $('#card-blur', box);
  if (a) {
    a.value = String(curCardAlpha());
    const av = $('#card-alpha-v', box); if (av) av.textContent = fmtPct(a.value);
    paintSlider(a);
  }
  if (b) {
    b.value = String(curCardBlur());
    const bv = $('#card-blur-v', box); if (bv) bv.textContent = b.value + 'px';
    paintSlider(b);
  }
}

function settingsAppearanceHtml() {
  const thm = localStorage.getItem(THEME_KEY) || 'classic';
  const dim = Math.round((parseFloat(localStorage.getItem(WP_DIM_KEY)) || 1) * 100);
  const blur = parseInt(localStorage.getItem(WP_BLUR_KEY), 10) || 0;
  const cardA = curCardAlpha(), cardB = curCardBlur();
  const cardStyle = curCardStyle();
  const cardInk = curCardInk();
  const inkCustom = !inkIsPreset(cardInk);
  const inkHex = inkCustom ? cardInk : '#101828';
  return `
    ${state.demo ? '<div class="set-demo-note">演示模式：后端接口不可用，仅展示界面</div>' : ''}
    <div class="set-group-title">整体配色 <span class="dim-note">（切换立即生效，存后端 data/setting/ui.json；「经典」= 原配色）</span></div>
    <div class="set-group">
      <div class="thm-grid" id="thm-grid">
        ${THEME_PRESETS.map(t => `
          <div class="thm-card${t.id === thm ? ' on' : ''}" data-thm="${t.id}" title="${esc(t.name)} · ${esc(t.desc)}">
            <span class="thm-swatch">${t.sw.map(c => `<i style="background:${c}"></i>`).join('')}</span>
            <span class="thm-info"><span class="thm-name">${esc(t.name)}</span><span class="thm-desc">${esc(t.desc)}</span></span>
          </div>`).join('')}
      </div>
    </div>

    <div class="set-group-title">桌面壁纸 <span class="dim-note">（点击即用；内置图随仓库分发，上传图存 data/setting/wallpapers）</span></div>
    <div class="set-group">
      <div class="wp-grid" id="wp-grid"><div class="set-empty wp-empty">加载中…</div></div>
      <div class="wp-actions">
        <button class="set-btn primary" id="wp-add" type="button">＋ 上传壁纸</button>
        <input type="file" id="wp-file" accept="image/png,image/jpeg,image/gif,image/bmp,image/webp" hidden>
        <span class="dim-note" id="wp-tip">${WALLPAPER_TIP}</span>
      </div>
    </div>

    <div class="set-group-title">壁纸调节</div>
    <div class="set-group">
      <div class="set-row"><span class="set-row-label">遮罩浓度</span>
        <span class="set-slider"><input type="range" id="wp-dim" min="35" max="100" step="5"
          value="${dim}" style="--wp-fill:${pctOf(dim, 35, 100)}%"><b id="wp-dim-v">${dim}%</b></span>
      </div>
      <div class="set-row"><span class="set-row-label">背景虚化</span>
        <span class="set-slider"><input type="range" id="wp-blur" min="0" max="20" step="1"
          value="${blur}" style="--wp-fill:${pctOf(blur, 0, 20)}%"><b id="wp-blur-v">${blur}px</b></span>
      </div>
    </div>

    <div class="set-group-title">卡片质感 <span class="dim-note">（「透明磨砂」= 和右侧快讯栏同款的淡白玻璃；「纸白」= 白底实心。字色是独立的一档）</span></div>
    <div class="set-group">
      <div class="thm-grid" id="card-style-grid">
        ${CARD_STYLES.map(s => `
          <div class="thm-card${s.id === cardStyle ? ' on' : ''}" data-cstyle="${s.id}"
               title="${esc(s.name)} · ${esc(s.desc)}">
            <span class="cstyle-demo ${s.id}"></span>
            <span class="thm-info"><span class="thm-name">${esc(s.name)}</span>
              <span class="thm-desc">${esc(s.desc)}</span></span>
          </div>`).join('')}
      </div>
      <div class="card-glass-note" id="card-glass-note" hidden>
        当前是「纸白」实心档（白底，不透明）。想要透明卡片有两个办法：在上面选「透明磨砂」，
        或者直接拖下面两个滑块 —— 会自动切到「透明磨砂」档。
      </div>
      <div class="set-row"><span class="set-row-label">卡片不透明度<span class="dim-note">（0 也保留 12% 薄雾，否则只剩一条边框）</span></span>
        <span class="set-slider"><input type="range" id="card-alpha" min="0" max="${CARD_ALPHA_MAX}" step="0.5"
          value="${cardA}" style="--wp-fill:${pctOf(cardA, 0, CARD_ALPHA_MAX)}%"><b id="card-alpha-v">${fmtPct(cardA)}</b></span>
      </div>
      <div class="set-row"><span class="set-row-label">卡片背景模糊<span class="dim-note">（下限 12px，再低壁纸纹理就压到字上了）</span></span>
        <span class="set-slider"><input type="range" id="card-blur" min="0" max="${CARD_BLUR_MAX}" step="1"
          value="${cardB}" style="--wp-fill:${pctOf(cardB, 0, CARD_BLUR_MAX)}%"><b id="card-blur-v">${cardB}px</b></span>
      </div>
      <div class="set-row"><span class="set-row-label">卡片字体颜色&nbsp;<span class="dim-note">（桌面卡 + 右侧快讯栏一起变）</span></span>
        <span class="ink-seg" id="card-ink">
          <button type="button" data-ink="dark" class="${cardInk === 'dark' ? 'on' : ''}">深色</button>
          <button type="button" data-ink="light" class="${cardInk === 'light' ? 'on' : ''}">浅色</button>
          <label class="ink-custom${inkCustom ? ' on' : ''}" title="自定义字色（按亮度自动配线条与内嵌块）">
            <input type="color" id="card-ink-color" value="${inkHex}"><span>自定义</span>
          </label>
        </span>
      </div>
      <div class="set-row gp-row"><span class="set-row-label">效果预览</span>
        <span class="gp-wrap" id="gp-preview"><span class="gp-card"><b>47%</b><em>完成率 · 待办 9</em></span></span>
      </div>
      <div class="set-row"><span class="set-row-label">恢复默认质感<span class="dim-note">（跟主题走）</span></span>
        <button class="set-btn" id="card-reset" type="button">恢复默认</button>
      </div>
    </div>

    <div class="set-group-title">桌面卡片 <span class="dim-note">（关闭的卡片不在桌面显示，随时可恢复；也能在桌面上长按卡片直接改）</span></div>
    <div class="set-group" id="card-toggles"><div class="set-empty">加载中…</div></div>`;
}

/* 效果预览小样：把桌面壁纸同步到 #gp-preview 上，换壁纸/换主题后也要重刷 */
function syncGlassPreview(box) {
  const gp = $('#gp-preview', box || document);
  if (!gp) return;
  const wpEl = $('#wallpaper');
  const wp = wpEl ? getComputedStyle(wpEl).backgroundImage : '';
  if (wp && wp !== 'none') gp.style.backgroundImage = wp;
}

function bindSettingsAppearance(box) {
  box.querySelectorAll('.thm-card').forEach(el => el.addEventListener('click', () => {
    uiPrefSet(THEME_KEY, el.dataset.thm);
    applyTheme();
    applyCardGlass();                    // 主题换了 → 卡片底色默认值也换了
    syncCardGlassInputs(box);
    box.querySelectorAll('.thm-card').forEach(c => c.classList.toggle('on', c === el));
    const nm = el.querySelector('.thm-name');
    toast('🎨', '整体配色', (nm ? nm.textContent : '') + ' 已应用');
  }));

  const add = $('#wp-add', box), file = $('#wp-file', box);
  if (add && file) {
    add.addEventListener('click', () => file.click());
    file.addEventListener('change', () => uploadWallpaperFile(file, box));
  }

  // 效果预览：拿当前壁纸当底，拖滑块时能直观看到卡片透不透
  syncGlassPreview(box);

  const dim = $('#wp-dim', box), blur = $('#wp-blur', box);
  if (dim) {
    paintSlider(dim);
    dim.addEventListener('input', () => {
      uiPrefSet(WP_DIM_KEY, String(+dim.value / 100));
      const b = $('#wp-dim-v', box); if (b) b.textContent = dim.value + '%';
      paintSlider(dim);
      applyWallpaper();
    });
  }
  if (blur) {
    paintSlider(blur);
    blur.addEventListener('input', () => {
      uiPrefSet(WP_BLUR_KEY, String(+blur.value));
      const b = $('#wp-blur-v', box); if (b) b.textContent = blur.value + 'px';
      paintSlider(blur);
      applyWallpaper();
    });
  }

  bindCardGlass(box);
  bindCardInk(box);
  loadWallpaperLib(box);
  renderCardToggles(box);
}

/* 卡片质感：两个滑块 + 恢复默认。改一个就立刻写 localStorage 并 applyCardGlass() */
function bindCardGlass(box) {
  // 纸白档下拖滑块 = 想要透明 → 自动切到玻璃档，不让滑块看起来「拖了没反应」
  const ensureGlass = () => {
    if (curCardStyle() !== 'paper') return;
    uiPrefSet(CARD_STYLE_KEY, 'glass');
    applyCardStyle();
    syncGlassPreview(box);
    toast('✦', '卡片质感', '已切到「玻璃」档，透明调节即时生效');
  };
  const setAlpha = v => {
    ensureGlass();
    uiPrefSet(CARD_ALPHA_KEY, String(v));
    const b = $('#card-alpha-v', box); if (b) b.textContent = fmtPct(v);
    applyCardGlass();
  };
  const setBlur = v => {
    ensureGlass();
    uiPrefSet(CARD_BLUR_KEY, String(v));
    const b = $('#card-blur-v', box); if (b) b.textContent = v + 'px';
    applyCardGlass();
  };
  const a = $('#card-alpha', box), b = $('#card-blur', box);
  if (a) {
    paintSlider(a);
    a.addEventListener('input', () => { setAlpha(+a.value); paintSlider(a); });
  }
  if (b) {
    paintSlider(b);
    b.addEventListener('input', () => { setBlur(+b.value); paintSlider(b); });
  }
  const reset = $('#card-reset', box);
  if (reset) reset.addEventListener('click', () => {
    uiPrefRemove(CARD_ALPHA_KEY);
    uiPrefRemove(CARD_BLUR_KEY);
    uiPrefRemove(CARD_STYLE_KEY);        // 「恢复默认质感（跟主题走）」= 连档位一起回默认玻璃
    uiPrefRemove(CARD_INK_KEY);          // 字色一起回默认深色
    applyCardStyle();
    applyCardGlass();
    applyCardInk();
    syncCardGlassInputs(box);
    syncCardInkInputs(box);
    toast('↺', '卡片质感', '已恢复默认（跟随当前配色）');
  });

  // 质感档位：纸白 / 玻璃
  const sgrid = $('#card-style-grid', box);
  if (sgrid) {
    sgrid.querySelectorAll('.thm-card').forEach(el => el.addEventListener('click', () => {
      uiPrefSet(CARD_STYLE_KEY, el.dataset.cstyle);
      applyCardStyle();
      syncGlassPreview(box);
      sgrid.querySelectorAll('.thm-card').forEach(c => c.classList.toggle('on', c === el));
      toast('✦', '卡片质感', el.dataset.cstyle === 'paper' ? '已切到纸白' : '已切到透明磨砂');
    }));
  }
  applyCardStyle();     // 进来先按当前档位把滑块置灰状态摆正
}

/* 卡片字色：深色 / 浅色 / 自定义取色。点一下即时生效（applyCardInk 只改 token，无需重绘桌面） */
function syncCardInkInputs(box) {
  const wrap = $('#card-ink', box || document);
  if (!wrap) return;
  const v = curCardInk();
  wrap.querySelectorAll('button[data-ink]').forEach(b => b.classList.toggle('on', b.dataset.ink === v));
  const custom = wrap.querySelector('.ink-custom');
  if (custom) custom.classList.toggle('on', !inkIsPreset(v));
  const pick = $('#card-ink-color', box || document);
  if (pick && !inkIsPreset(v)) pick.value = v;
}
function bindCardInk(box) {
  const wrap = $('#card-ink', box);
  if (!wrap) return;
  wrap.querySelectorAll('button[data-ink]').forEach(btn => btn.addEventListener('click', () => {
    uiPrefSet(CARD_INK_KEY, btn.dataset.ink);
    applyCardInk();
    syncCardInkInputs(box);
    toast('🅰', '卡片字色', btn.dataset.ink === 'dark' ? '已改成深色字' : '已改成浅色字');
  }));
  const pick = $('#card-ink-color', box);
  if (pick) pick.addEventListener('input', () => {
    uiPrefSet(CARD_INK_KEY, pick.value);
    applyCardInk();
    syncCardInkInputs(box);
  });
  syncCardInkInputs(box);
}

async function loadWallpaperLib(box) {
  const grid = $('#wp-grid', box || document);
  if (!grid) return;
  try {
    const j = await (await fetch('/api/setting/wallpapers', { cache: 'no-store' })).json();
    if (!j.ok) throw new Error(j.error || '读取失败');
    wpLib = j;
  } catch (e) {
    wpLib = null;
    grid.innerHTML = `<div class="set-empty wp-empty">壁纸库读取失败：${esc(e.message)}<br>内置壁纸仍可切换</div>`;
    return;
  }
  renderWallpaperGrid(box);
}

function renderWallpaperGrid(box) {
  const grid = $('#wp-grid', box || document);
  if (!grid) return;
  const cur = curWallpaperId();
  const items = wpLib ? [...(wpLib.builtin || []), ...(wpLib.uploaded || [])] : [];
  if (!items.length) { grid.innerHTML = '<div class="set-empty wp-empty">没有可用壁纸</div>'; return; }
  grid.innerHTML = items.map(w => `
      <div class="wp-cell${w.id === cur ? ' on' : ''}" data-wp="${esc(w.id)}"
           title="${esc(w.name)}${w.w ? ' · ' + w.w + '×' + w.h : ''}">
        <img src="${esc(w.url)}" alt="" loading="lazy">
        ${w.builtin ? '' : '<button class="wp-del" type="button" title="删除这张壁纸">✕</button>'}
        <span class="wp-name">${esc(w.name)}</span>
      </div>`).join('');

  grid.querySelectorAll('.wp-cell').forEach(cell => cell.addEventListener('click', ev => {
    if (ev.target.closest('.wp-del')) return;
    uiPrefSet(WP_KEY, cell.dataset.wp);
    applyWallpaper();
    syncGlassPreview(box);            // 换壁纸后预览小样的底色也要跟着换
    grid.querySelectorAll('.wp-cell').forEach(c => c.classList.toggle('on', c === cell));
  }));

  grid.querySelectorAll('.wp-del').forEach(btn => btn.addEventListener('click', async ev => {
    ev.stopPropagation();
    const cell = btn.closest('.wp-cell');
    const id = cell.dataset.wp;                       // 'file:wp_xxx.jpg'
    const name = id.replace(/^file:/, '');
    const label = (cell.querySelector('.wp-name') || {}).textContent || name;
    if (!confirm(`删除壁纸「${label}」？\n文件会从 data/setting/wallpapers 移除。`)) return;
    btn.disabled = true;
    try {
      const r = await (await fetch('/api/setting/wallpapers/delete', {
        method: 'POST', headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ name }),
      })).json();
      if (!r.ok) throw new Error(r.error || '删除失败');
      if (wpLib) wpLib.uploaded = (wpLib.uploaded || []).filter(w => w.id !== id);
      if (curWallpaperId() === id) { uiPrefRemove(WP_KEY); applyWallpaper(); }
      renderWallpaperGrid(box);
      toast('🗑️', '已删除壁纸', label);
    } catch (e) {
      btn.disabled = false;
      toast('⚠️', '删除失败', e.message || '请稍后重试');
    }
  }));
}

function fmtMB(bytes) {
  const mb = bytes / 1048576;
  return mb >= 1024 ? (mb / 1024).toFixed(2) + 'GB' : mb.toFixed(1) + 'MB';
}

/* 上传壁纸：不限制大小（后端分块流式落盘），所以这里只提示体积、不拦 */
async function uploadWallpaperFile(file, box) {
  const f = file.files && file.files[0];
  file.value = '';                                    // 允许连续选同一个文件
  if (!f) return;
  const add = $('#wp-add', box), tip = $('#wp-tip', box);
  if (add) add.disabled = true;
  if (tip) tip.textContent = `上传中… ${fmtMB(f.size)}`;
  try {
    const fd = new FormData();
    fd.append('file', f);
    const r = await (await fetch('/api/setting/wallpapers', { method: 'POST', body: fd })).json();
    if (!r.ok) throw new Error(r.error || '上传失败');
    uiPrefSet(WP_KEY, r.item.id);          // 上传完直接切过去
    applyWallpaper();
    await loadWallpaperLib(box);                      // 连同内置清单一并刷新
    if (tip) tip.textContent = `已上传 ${r.item.w}×${r.item.h} · ${fmtMB(r.item.size)}`;
    toast('🖼️', '壁纸已上传并应用', `${r.item.name} · ${fmtMB(r.item.size)}`);
  } catch (e) {
    if (tip) tip.textContent = WALLPAPER_TIP;
    toast('⚠️', '上传失败', e.message || '请稍后重试');
  } finally {
    if (add) add.disabled = false;
  }
}

/* 桌面卡片显示/隐藏：与桌面长按编辑共用 wb_card_hidden，改完立刻重排桌面 */
function renderCardToggles(box) {
  const host = $('#card-toggles', box || document);
  if (!host) return;
  const els = cardEls();
  const named = els.filter(el => cardIdOf(el));   // 没有 id 的（理论上不会有）不列
  if (!named.length) {
    host.innerHTML = '<div class="set-empty">桌面卡片还没加载出来（后端不可用时桌面上只有待办卡片）</div>';
    return;
  }
  const hidden = readCardPref(CARD_HIDDEN_KEY);
  host.innerHTML = named.map(el => {
    const id = cardIdOf(el);
    const title = (el.querySelector('.w-title') || {}).textContent || id;
    // 图标与 Dock / 桌面卡片同源：注册应用取它的 SVG 图标（.svg → .png → emoji 三级
    // 兜底），内建卡片（待办）用卡片自带的 .w-ico；都取不到才退回 🧩 占位
    const app = state.apps.find(a => a.id === id);
    const own = el.querySelector('.w-ico, .win-ico');
    const src = app ? `/static/icons/${iconId(app)}.svg${ICON_VER}`
                    : (own ? own.getAttribute('src') : '');
    const icon = src
      ? `<img class="win-ico" src="${esc(src)}" alt="" draggable="false"
         onerror="fallbackIcon(this,'${app ? iconId(app) : id}','${app ? app.icon : '🧩'}')">`
      : '<span style="font-size:20px">🧩</span>';
    return `
      <div class="set-row">
        <span class="sa-icowrap">${icon}</span>
        <span class="set-row-label">${esc(title)}</span>
        <span class="res-sub dim-note" style="flex:none">${esc(id)}</span>
        <label class="set-switch" title="在桌面显示这张卡片">
          <input type="checkbox" data-card="${esc(id)}"${hidden.includes(id) ? '' : ' checked'}>
          <i></i>
        </label>
      </div>`;
  }).join('');
  host.querySelectorAll('[data-card]').forEach(cb => cb.addEventListener('change', () => {
    const id = cb.dataset.card;
    const hid = readCardPref(CARD_HIDDEN_KEY);
    writeCardPref(CARD_HIDDEN_KEY,
      cb.checked ? hid.filter(x => x !== id)
                 : (hid.includes(id) ? hid : hid.concat(id)));
    applyCardLayout();
    const title = (host.querySelector(`[data-card="${id}"]`)?.closest('.set-row')
                   ?.querySelector('.set-row-label')?.textContent) || id;
    toast(cb.checked ? '👁️' : '🙈', '桌面卡片', `${title} 已${cb.checked ? '显示' : '隐藏'}`);
  }));
}

/* 应用配色预设：classic 不设 data-theme（走 :root 默认），其余写 html[data-theme] */
function applyTheme() {
  const id = localStorage.getItem(THEME_KEY) || 'classic';
  if (id === 'classic') document.documentElement.removeAttribute('data-theme');
  else document.documentElement.dataset.theme = id;
}

/* 应用壁纸偏好 + 遮罩/虚化（init 与设置页调节时调用；虚化必须小幅放大以免露边） */
function applyWallpaper() {
  const el = $('#wallpaper');
  if (!el) return;
  const id = curWallpaperId();
  let url = '/static/wallpaper.jpg';
  if (id.startsWith('builtin:')) url = '/static/' + id.slice(8);
  else if (id.startsWith('file:')) url = '/api/setting/wallpaper/' + encodeURIComponent(id.slice(5));
  el.style.backgroundImage = `url("${url}")`;
  let dim = parseFloat(localStorage.getItem(WP_DIM_KEY));
  if (!(dim >= 0.35 && dim <= 1)) dim = 1;
  let blur = parseInt(localStorage.getItem(WP_BLUR_KEY), 10);
  if (!(blur >= 0 && blur <= 20)) blur = 0;
  const rs = document.documentElement.style;
  rs.setProperty('--wb-wp-dim', String(dim));
  rs.setProperty('--wb-wp-blur', blur + 'px');
  rs.setProperty('--wb-wp-scale', blur ? String((1 + blur / 300).toFixed(3)) : '1');
}

/* ---------------- 模型配置 / Logo 配置（工作台原生，原控制中台功能已迁移） ----------------
   模型配置：data/setting/llm.json（provider / Key / 默认模型，切换即持久化）
   Logo 配置：data/setting/icons/ 图标库。后端接口 /api/setting/*，由 system/setting 提供。 */
let ccLlm = null, ccIcons = null, ccIconsCat = 'all', ccIconKw = '';
let ccProvOpen = {};                 // 展开了下钻面板的渠道（点击渠道卡片展开）

function settingsLlmHtml() {
  // ccLlm 首次渲染时还没到（pill 先藏起来，数据到了由 ccSyncDefaultPill 填）
  const provs = ccLlm?.providers || [];
  const dft = ccLlm?.default_provider || '';
  return `
    <div id="cc-usage-strip"></div>
    <div class="set-group-title cc-title-row">
      <span>渠道 <span class="dim-note">（统一 LLM 客户端 · 点渠道卡片下钻：接口地址 / 控制台 / Key / 参数 / 测速）</span></span>
      <span class="cc-title-ops">
        <span class="cc-default-pill hidden" id="cc-default-pill">
          <em>默认</em>
          <select id="cc-default-prov" data-default-prov="1" title="默认渠道（没单独分配模型的应用都用它）"></select>
          <select id="cc-default-model" data-default-model="1" title="默认模型（取自该渠道的模型清单）"></select>
        </span>
        <button class="cc-sync" data-llm-test="1" title="对当前默认模型发一次真实请求（最长等 60 秒，动态 worker 冷启会慢）">▶ 测试</button>
        <button class="cc-sync" data-llm-sync="1" title="按各渠道 GET /v1/models 同步模型清单（只增不删）">⟳ 刷新模型</button>
        <button class="cc-addprov" id="cc-add-prov" title="新增一个渠道（填 Base URL / Key / 模型）"
          data-prov-add="1">＋</button>
      </span>
    </div>
    <div class="cc-sync-out hidden" id="cc-sync-out"></div>
    <div id="cc-llm-box"><div class="set-empty">加载中…</div></div>
    ${settingsLlmSpeedHtml()}`;
}

/* 顶部「默认」胶囊：渠道下拉 + 该渠道的模型下拉（清单直接来自 /api/setting/llm）。
   渠道卡片重渲染不碰这块，所以数据到位（loadCcLlm）后单独刷一次。 */
function ccSyncDefaultPill() {
  const pill = document.getElementById('cc-default-pill');
  if (!pill || !ccLlm) return;
  const provs = ccLlm.providers || [];
  const dft = ccLlm.default_provider || '';
  const dp = provs.find(p => p.name === dft);
  const sel = pill.querySelector('#cc-default-prov');
  const msel = pill.querySelector('#cc-default-model');
  if (sel) {
    sel.innerHTML = provs.map(p =>
      `<option value="${esc(p.name)}"${p.name === dft ? ' selected' : ''}>` +
      `${esc(p.name.toUpperCase())}</option>`).join('');
  }
  const models = (dp && dp.models) || [];
  if (msel) {
    // 折叠态只显示模型名（+ 付费/未实测这种关键标记）：这个胶囊是快速切换用的，
    // 完整的「免费 · 用途 · 上下文」留给卡片里那排下拉
    const label = m => esc(m.name)
      + (m.free ? '' : ' · 付费')
      + (String(m.note || '').includes('未实测') ? ' · 未实测' : '');
    msel.innerHTML = models.length
      ? models.map(m =>
          `<option value="${esc(m.name)}"${m.name === dp.model ? ' selected' : ''}>` +
          `${label(m)}</option>`).join('')
      : '<option value="">-- 无模型 --</option>';
    msel.disabled = !models.length;
    msel.title = dp ? `默认模型（${dp.name.toUpperCase()} 的清单，共 ${models.length} 个）` : '默认模型';
  }
  pill.classList.toggle('hidden', !provs.length);
  pill.title = `默认渠道 ${dft ? dft.toUpperCase() : '--'} · 默认模型 ${dp ? (dp.model || '--') : '--'}`
    + `（没单独分配模型的应用都用它）`;
}

/* 切默认渠道（llm.json 的 default_provider）；顺带把模型下拉换成新渠道的清单 */
async function ccSetDefaultProvider(name) {
  if (!name) return;
  try {
    const j = await _ccPost('/api/setting/llm/default', { provider: name });
    if (ccLlm) ccLlm.default_provider = j.default_provider;
    ccSyncDefaultPill();
    toast('🎯', '默认渠道已切换', `${j.default_provider.toUpperCase()} · ${j.model || '--'}`, '✅');
  } catch (e) { toast('🎯', '切换失败', e.message, '⚠️'); }
}

/* 切默认模型（写默认渠道的 model 字段，卡片里的下拉同步更新） */
async function ccSetDefaultModel(model) {
  const prov = ccLlm?.default_provider;
  if (!prov || !model) return;
  try {
    const j = await _ccPost('/api/setting/llm/model', { provider: prov, model });
    const p = (ccLlm.providers || []).find(x => x.name === prov);
    if (p) p.model = model;
    renderCcLlm();                       // 卡片里的「默认模型」下拉一起同步
    toast('🤖', '默认模型已切换', `${prov.toUpperCase()} · ${j.model || model}`, '✅');
  } catch (e) {
    toast('🤖', '切换失败', e.message, '⚠️');
    loadCcLlm();                          // 失败回读真实状态
  }
}

/* 「测试」：对当前默认渠道 + 默认模型发一次真实请求（最长等 30 秒），
   验证「下拉里选中的这套组合到底能不能出字」。结果写到标题下方那条结果带。 */
async function ccTestDefault(btn) {
  const out = document.getElementById('cc-sync-out');
  const prov = ccLlm?.default_provider;
  const dp = (ccLlm?.providers || []).find(p => p.name === prov);
  if (!prov || !dp) return;
  const old = btn ? btn.textContent : '';
  const head = `${prov.toUpperCase()} · ${dp.model || '--'}`;
  if (btn) { btn.disabled = true; btn.textContent = '测试中…'; }
  if (out) {
    out.className = 'cc-sync-out pending';
    out.textContent = `正在测试 ${head}…（最长 60 秒；amd/nv 这类动态 worker 冷启就是几十秒）`;
  }
  try {
    const j = await (await fetch('/api/setting/llm/test', {
      method: 'POST', headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ provider: prov, timeout: 60 }),
    })).json();
    const lat = j.latency != null ? ` · ${j.latency} s` : '';
    if (j.ok) {
      const reply = String(j.reply || '').replace(/\s+/g, ' ').slice(0, 60);
      if (out) {
        out.className = 'cc-sync-out ok';
        out.textContent = `✅ ${prov.toUpperCase()} · ${j.model || dp.model} 正常${lat}`
          + (reply ? ` · 「${reply}」` : '');
      }
      toast('▶', '测试通过', `${prov.toUpperCase()} · ${j.model || dp.model}${lat}`, '✅');
    } else {
      if (out) {
        out.className = 'cc-sync-out err';
        out.textContent = `❌ ${head} 失败${lat}：${j.error || '未知错误'}`;
      }
      toast('▶', '测试失败', j.error || '未知错误', '⚠️');
    }
  } catch (e) {
    if (out) { out.className = 'cc-sync-out err'; out.textContent = `❌ ${head} 失败：${e.message}`; }
    toast('▶', '测试失败', e.message, '⚠️');
  }
  if (btn) { btn.disabled = false; btn.textContent = old || '▶ 测试'; }
}

/* 「刷新模型」：按渠道 GET /v1/models，把上游有、清单里没有的补进 extra_models。
   scope = '1'（全部渠道）或渠道名。只增不删——上游列表不全的渠道（bigmodel/bai）
   报 missing 但不动清单。 */
async function ccSyncModels(scope, btn) {
  const out = document.getElementById('cc-sync-out');
  const all = !scope || scope === '1';
  const label = all ? '全部渠道' : scope.toUpperCase();
  const oldTxt = btn ? btn.textContent : '';
  if (btn) { btn.disabled = true; btn.textContent = '刷新中…'; }
  if (out) {
    out.className = 'cc-sync-out pending';
    out.textContent = `正在拉取${label}的 /v1/models…`;
  }
  try {
    const j = await _ccPost('/api/setting/llm/models/sync', all ? {} : { providers: [scope] });
    const rs = j.results || [];
    const okList = rs.filter(r => r.ok);
    const addTxt = rs.filter(r => r.added.length)
      .map(r => `${r.provider} +${r.added.length}`).join('、');
    const failTxt = rs.filter(r => !r.ok).map(r => `${r.provider}：${r.error}`).join('；');
    const missList = okList.filter(r => r.missing.length);
    const skippedN = rs.reduce((a, r) => a + ((r.skipped || []).length), 0);
    const truncN = rs.reduce((a, r) => a + (r.truncated || 0), 0);
    if (out) {
      out.className = 'cc-sync-out' + (j.added_total ? ' ok' : '');
      out.textContent = `${label}：${okList.length}/${rs.length} 个渠道拉到清单`
        + (j.added_total ? ` · 新增 ${j.added_total} 个（${addTxt}），已追加到清单末尾标「未实测」`
                         : ' · 没有新模型')
        + (skippedN ? ` · 跳过 ${skippedN} 个非对话模型` : '')
        + (truncN ? ` · ${truncN} 个超出单次上限未加` : '')
        + (missList.length ? ` · 清单有、上游没吐（保留）：`
            + missList.map(r => `${r.provider} ${r.missing.length} 个`).join('、') : '')
        + (failTxt ? ` · 失败：${failTxt}` : '');
    }
    if (j.added_total) {
      toast('⟳', '模型清单已更新', `新增 ${j.added_total} 个（${addTxt}）`, '✅');
      await loadCcLlm();
    } else {
      toast('⟳', '刷新完成', failTxt ? '部分渠道拉取失败' : '没有新模型', failTxt ? '⚠️' : '✅');
    }
  } catch (e) {
    if (out) { out.className = 'cc-sync-out err'; out.textContent = '刷新失败：' + e.message; }
    toast('⟳', '刷新失败', e.message, '⚠️');
  }
  if (btn) { btn.disabled = false; btn.textContent = oldTxt || '⟳ 刷新模型'; }
}

function settingsLogoHtml() {
  return `
    <div class="set-group-title">Logo 配置 <span class="dim-note">（data/setting/icons 图标库）</span></div>
    <div id="cc-logo-box"><div class="set-empty">加载中…</div></div>`;
}

async function loadCcLlm() {
  const box = document.getElementById('cc-llm-box');
  if (!box || !state.windows.settings) return;
  try {
    const j = await (await fetch('/api/setting/llm', { cache: 'no-store' })).json();
    if (!j.ok) throw new Error(j.error || '读取失败');
    ccLlm = j;
    renderCcLlm();
  } catch (e) {
    box.innerHTML = `<div class="set-empty">读取失败：${esc(e.message)}</div>`;
  }
}

/* 渠道卡片与测速数据（/api/setting/llm/bench）合到一处渲染：
   任一接口先到都能出界面，缺数据的那半先占位，回来后重渲染。 */
function renderCcLlm() {
  const box = document.getElementById('cc-llm-box');
  if (!box || !ccLlm || !state.windows.settings) return;
  box.innerHTML = ccLlmHtml();
  ccSyncDefaultPill();                  // 顶部「默认」胶囊不随卡片重渲染，单独刷
}

function ccGroupsMap() {
  const m = {};
  (benchData?.groups || []).forEach(g => { m[g.provider] = g; });
  return m;
}

/* 模型参数胶囊：免费/付费 · 类型 · 上下文 · 最大输出
   免费/付费分开上色 —— 原来全灰，跟不可点的装饰没区别，看不出哪个是真正要花钱的 */
function ccTagRow(m) {
  if (!m) return '';
  const out = [`<span class="cc-chip ${m.free ? 'cc-chip-free' : 'cc-chip-paid'}">${m.free ? '免费' : '付费'}</span>`];
  if (m.kind) out.push(`<span class="cc-chip">${esc(m.kind)}</span>`);
  if (m.ctx_txt) out.push(`<span class="cc-chip">${esc(m.ctx_txt)}</span>`);
  if (m.out_txt) out.push(`<span class="cc-chip">${esc(m.out_txt)}</span>`);
  return out.join('');
}

/* 复制按钮（参数旁的小按钮）：text 直接进 data-copy；
   Key 走 data-copy-key，点击时才向后端要完整值，掩码版之外的明文不进页面 DOM。 */
function ccCopyBtn(text, label) {
  return `<button class="cc-copy" type="button" data-copy="${esc(text || '')}"
    data-copy-label="${esc(label || '内容')}" title="复制${esc(label || '内容')}">复制</button>`;
}

function ccCopyKeyBtn(prov) {
  return `<button class="cc-copy" type="button" data-copy-key="${esc(prov)}"
    data-copy-label="API Key" title="复制完整 API Key">复制</button>`;
}

/* 写剪贴板：工作台在 localhost（安全上下文）走 clipboard API；
   换 http 内网访问时它不可用，回退 textarea + execCommand。 */
async function ccCopyText(text, label) {
  const t = String(text ?? '');
  if (!t) { toast('📋', label || '复制', '没有可复制的内容', '⚠️'); return; }
  try {
    if (navigator.clipboard && window.isSecureContext) {
      await navigator.clipboard.writeText(t);
    } else {
      const ta = document.createElement('textarea');
      ta.value = t;
      ta.style.cssText = 'position:fixed;left:-9999px;top:0;opacity:0';
      document.body.appendChild(ta);
      ta.select();
      document.execCommand('copy');
      ta.remove();
    }
    toast('📋', label || '复制', '已复制到剪贴板', '✅');
  } catch (err) {
    toast('📋', '复制失败', err.message || '浏览器拒绝了剪贴板访问', '⚠️');
  }
}

async function ccCopyFrom(btn) {
  const label = btn.dataset.copyLabel || '内容';
  if (!btn.dataset.copyKey) { ccCopyText(btn.dataset.copy, label); return; }
  const old = btn.textContent;
  btn.disabled = true; btn.textContent = '取出…';
  try {
    const prov = encodeURIComponent(btn.dataset.copyKey);
    const j = await (await fetch(`/api/setting/llm/key?provider=${prov}`, { cache: 'no-store' })).json();
    if (!j.ok) throw new Error(j.error || '读取失败');
    await ccCopyText(j.api_key, label);
  } catch (err) {
    toast('📋', '复制失败', err.message, '⚠️');
  }
  btn.disabled = false; btn.textContent = old;
}

/* 渠道卡片：折叠行是概览，点开下钻出官网 / Key / 参数 / 连通性与该渠道各模型测速明细 */
function ccProvCard(p, g) {
  const open = !!ccProvOpen[p.name];
  const cur = (p.models || []).find(m => m.name === p.model);
  const host = (p.base_url || '').replace(/^https?:\/\//, '').replace(/\/.*$/, '');
  // 折叠行空间有限，模型名只取末段（如 deepseek-ai/xxx → xxx），全名在展开后的下拉里
  // 优先用 label：Radeon Cloud 那种快照版本号（-0731 / -1017）只上屏不参与调用
  const curLabel = (cur && (cur.label || cur.name)) || p.model || '';
  const mname = curLabel.split('/').pop() || '--';
  const logo = p.logo
    ? `<img src="${esc(p.logo)}" alt="" draggable="false">`
    : `<span class="cc-letter">${esc((p.name[0] || '?').toUpperCase())}</span>`;
  const state = !g ? ['none', '未测'] : (g.tested ? (g.last_ok ? ['ok', '正常'] : ['err', '失败']) : ['none', '未测']);
  // 未测 / 失败只留状态胶囊，不再挂一个多余的「--」占用头部空间
  const lat = g && g.tested && g.last_ok ? (g.last_txt || '') : '';
  return `
    <div class="cc-card${open ? ' open' : ''}" data-cc-card="${esc(p.name)}">
      <div class="cc-head" data-cc-toggle="${esc(p.name)}">
        <span class="cc-logo">${logo}</span>
        <div class="cc-head-main">
          <div class="cc-head-line">
            <b>${esc(p.name.toUpperCase())}</b>
            <span class="cc-chip cc-chip-model" title="${esc(p.model || '')}">${esc(mname)}</span>
          </div>
          <div class="cc-head-sub">
            ${p.console ? `<span class="cc-link" data-console="${esc(p.console)}"
              title="在系统浏览器打开 ${esc(p.name.toUpperCase())} 管理控制台">${esc(host)} ↗</span>`
              : `<span class="cc-host">${esc(host)}</span>`}
          </div>
        </div>
        <div class="cc-head-stat">
          <span class="cc-pill ${state[0]}">${state[1]}</span>
          ${lat ? `<b class="cc-lat ok">${esc(lat)}</b>` : ''}
        </div>
        <span class="cc-caret">›</span>
      </div>
      <div class="cc-body">${open ? ccProvDetail(p, cur, g) : ''}</div>
    </div>`;
}

function ccProvDetail(p, cur, g) {
  /* 展开区排成三块（连接 / 模型 / 测速明细）+ 底部操作条：
     分区标题是灰小字，字段是「标签 + 值」两列网格（标签列定宽，值列才可能对齐）；
     所有按钮沉到最下面一条 footer 里 —— 原来「刷新模型 / 编辑此渠道」浮在字段区右下，
     和上面的标签值混在一起，看着像字段的一部分。 */
  const fact = (k, v) =>
    `<div class="cc-fact"><span class="cc-fact-k">${k}</span><span class="cc-fact-v">${v}</span></div>`;
  const factWide = (k, v) =>
    `<div class="cc-fact cc-fact-wide"><span class="cc-fact-k">${k}</span><span class="cc-fact-v">${v}</span></div>`;
  return `
    <div class="cc-body-inner">
      <div class="cc-sec">连接</div>
      <div class="cc-facts">
        ${fact('接口地址', p.base_url
          ? `<span class="cc-host" title="实际请求会拼上 /chat/completions">${esc(p.base_url)}</span>`
            + ccCopyBtn(p.base_url, '接口地址')
          : '<span class="dim">--</span>')}
        ${fact('控制台', p.console
          ? `<span class="cc-link cc-fact-link" data-console="${esc(p.console)}"
              title="在系统浏览器打开管理控制台">${esc((p.console || '').replace(/^https?:\/\//, ''))} ↗</span>`
          : '<span class="dim">未配置</span>')}
        ${fact('代理', p.proxy
          ? `<span class="cc-host" title="该渠道单独走这个代理（默认直连）">${esc(p.proxy)}</span>`
          : '<span class="dim">直连</span>')}
        ${fact('API Key', p.has_custom_key
          ? `<span class="cc-key">${esc(p.api_key_masked)}</span>` + ccCopyKeyBtn(p.name)
          : '<span class="dim">未配置</span>')}
      </div>

      <div class="cc-sec">模型</div>
      <div class="cc-facts">
        ${fact('默认模型', `<select class="cc-model-select" data-prov="${esc(p.name)}">
            ${(p.models || []).map(m =>
              `<option value="${esc(m.name)}"${m.name === p.model ? ' selected' : ''}>` +
              `${esc(m.label || m.name)}</option>`).join('')}
          </select>`)}
        ${fact('参数', ccTagRow(cur) || '<span class="dim">--</span>')}
        ${factWide('说明', `<span class="dim cc-scenario" data-prov="${esc(p.name)}">${esc(cur ? cur.scenario || '--' : '--')}</span>`)}
        ${factWide('连通性', `<button class="cc-btn" data-test="${esc(p.name)}">测试一次</button>
            <span class="cc-test-result" data-result="${esc(p.name)}"></span>`)}
      </div>

      <div class="cc-sec">测速明细 <span class="cc-sec-note">${g
        ? `${esc(g.mode_txt || '')} · ${g.tested_count}/${g.model_count} 个模型已测` +
          (g.n ? ` · 平均 ${esc(g.avg_txt)} · 成功 ${g.ok}/${g.n}（${esc(g.rate_txt)}）` : '')
        : '点「开始测速」后显示'}</span></div>
      <div class="cc-bench">${g ? ccBenchRows(g) : '<div class="set-empty">尚无测速记录</div>'}</div>

      <div class="cc-foot">
        <span class="cc-foot-hint">模型清单只增不删 · 手填的模型不会被覆盖</span>
        <span class="cc-foot-ops">
          <button class="cc-btn" data-llm-sync="${esc(p.name)}"
            title="只拉这个渠道的 /v1/models，把新模型补进清单（只增不删）">⟳ 刷新模型</button>
          <button class="cc-btn primary" data-prov-edit="${esc(p.name)}"
            title="改 Base URL / Key / 模型清单">编辑此渠道</button>
        </span>
      </div>
    </div>`;
}

/* 单个渠道下各模型的测速行。
   右侧两个口径做成**分段控件**（连通 / 长文）：原来每个口径是一个带进度条的小胶囊
   再加一个圆按钮，一行三个圆纽、两条进度条，比数字本身还抢眼。
   现在一格一个口径，点哪个就重测哪个，慢/快用文字色阶表达（绿=快、橙=偏慢、红=失败）。
   进度条去掉 —— 同渠道内比相对快慢看数字就够，条长只是装饰。 */
function ccBenchRows(g) {
  return (g.models || []).map(m => {
    const seg = m.chat === false
      ? '<span class="bench-seg"><span class="seg-item none"><em>不参与测速</em></span></span>'
      : `<span class="bench-seg">${(m.cells || []).map(c => `
          <button class="seg-item${c.tested
            ? (c.last_ok ? ' lv-' + esc(c.level || 'mid') : ' err') : ' none'}"
            data-bench="${esc(c.key)}" title="${esc(c.mode_txt)} · 点一下重测"
            ${benchBusy ? 'disabled' : ''}><em>${esc(c.mode_txt)}</em><b>${
            c.tested ? esc(c.last_txt) : '未测'}</b></button>`).join('')}</span>`;
    const solo = m.chat === false ? '' : `
      <button class="cc-icon-btn" data-bench="${esc(g.provider)}|${esc(m.model)}"
        title="单独测速：${esc(m.model)}（按当前选中口径）"${benchBusy ? ' disabled' : ''}>
        <svg viewBox="0 0 24 24" width="13" height="13" fill="currentColor" aria-hidden="true">
          <path d="M13.2 2 4.6 13.4h5.2L8.7 22l8.7-11.6h-5.3z"/></svg></button>`;
    const sub = m.sum_txt || m.scenario || '';
    // 展示名（可能带快照版本号）与实际调用 id 不同时，悬停给出调用 id
    const shown = m.label || m.model;
    const nameTip = shown === m.model ? m.model : `${shown}（调用 id：${m.model}）`;
    return `
      <div class="cc-mrow${m.tested && !m.last_ok ? ' off' : ''}">
        <div class="cc-mrow-main">
          <div class="cc-mrow-l1">
            <span class="cc-mrow-name" title="${esc(nameTip)}">${esc(shown)}</span>
            ${ccCopyBtn(m.model, '模型名')}
            ${m.is_current ? '<span class="cc-tag-cur">当前</span>' : ''}
          </div>
          ${sub ? `<div class="cc-mrow-sub" title="${esc(sub)}">${esc(sub)}</div>` : ''}
        </div>
        ${seg}
        ${solo}
      </div>`;
  }).join('') || '<div class="set-empty">该渠道暂无模型</div>';
}

function ccLlmHtml() {
  const gmap = ccGroupsMap();
  const provCard = p => ccProvCard(p, gmap[p.name]);
  // 应用分配一行搞定：名称 + 渠道 + 模型 + 下发状态，9 个应用不至于拉出一屏
  const appRow = ([appId, asg]) => {
    const label = ccLlm.app_labels?.[appId] || appId;
    const prov = (ccLlm.providers || []).find(p => p.name === asg.provider) || ccLlm.providers[0];
    // 占位应用：代码里还没有 AI 调用，选了先存着，等它接了 AI 自动生效
    const pending = (ccLlm.app_pending || []).includes(appId);
    return `
      <div class="set-row cc-app${pending ? ' cc-app-pending' : ''}" data-app="${esc(appId)}">
        <span class="set-row-label"><b>${esc(label)}</b>
          <span class="prov-url">${esc(appId)}</span>${pending ? '<span class="dim-note">暂未接入 AI · 先占位</span>' : ''}</span>
        <span class="set-row-val cc-app-ctl">
          <select class="cc-app-prov" data-app="${esc(appId)}">
            ${(ccLlm.providers || []).map(p =>
              `<option value="${esc(p.name)}"${p.name === (prov?.name || asg.provider) ? ' selected' : ''}>` +
              `${esc(p.name.toUpperCase())}</option>`).join('')}
          </select>
          <select class="cc-app-model" data-app="${esc(appId)}">
            ${(prov?.models || []).map(m =>
              `<option value="${esc(m.name)}"${m.name === asg.model ? ' selected' : ''}>` +
              `${llmModelLabel(m)}</option>`).join('')}
          </select>
          <span class="dim cc-app-result" data-app="${esc(appId)}">--</span>
        </span>
      </div>`;
  };
  const order = ccLlm.app_order || [];
  const apps = Object.entries(ccLlm.apps || {}).sort(
    (a, b) => (order.indexOf(a[0]) + 1 || 99) - (order.indexOf(b[0]) + 1 || 99));
  return `<div class="cc-cards">${(ccLlm.providers || []).map(provCard).join('')}</div>` +
    `<div class="set-group-title">应用模型分配 <span class="dim-note">（每个应用可单独指定渠道与模型，选完即下发）</span></div>` +
    (apps.length ? '<div class="set-group">' + apps.map(appRow).join('') + '</div>'
                 : '<div class="set-group"><div class="set-empty">暂未接入可分配的应用</div></div>') +
    `<div class="set-note">默认 provider：${esc(ccLlm.default_provider || '--')}。` +
    `点开渠道卡片可看接口地址、控制台、Key、模型参数与该渠道各模型测速；应用模型从这里统一读取，` +
    `待办与金融看板每次调用实时读配置、媒体中心保存时热下发；标了「暂未接入 AI」的应用` +
    `目前代码里没有 AI 调用，选择先存下来，等它接了自动生效。</div>`;
}

// 模型下拉的一行标签：名字（免费/付费 · 用途 · 上下文 · 最大输出 · 备注）
// 名字优先用 label：可带上游快照版本号（如 DeepSeek-V4-Flash-0731），option 的 value 仍是真实 id
function llmModelLabel(m) {
  const bits = [m.free ? '免费' : '付费'];
  if (m.kind) bits.push(m.kind);
  if (m.ctx_txt) bits.push(m.ctx_txt);
  if (m.out_txt) bits.push(m.out_txt);
  if (m.note) bits.push(m.note);
  return `${esc(m.label || m.name)}（${esc(bits.join(' · '))}）`;
}

/* 模型配置页的事件委托：整页只在 #set-content 上挂一组监听（页面每次重渲染都会重设）。
   点击：单测 / 官网外链 / 连通性测试 / 渠道卡片下钻；变更：默认模型、应用模型分配。 */
function onLlmClick(e) {
  const usageGo = e.target.closest('[data-usage-goto]');
  if (usageGo) { setGo('usage'); return; }
  const dftTestBtn = e.target.closest('[data-llm-test]');
  if (dftTestBtn) { ccTestDefault(dftTestBtn); return; }
  const syncBtn = e.target.closest('[data-llm-sync]');
  if (syncBtn) { ccSyncModels(syncBtn.dataset.llmSync, syncBtn); return; }
  const addBtn = e.target.closest('[data-prov-add]');
  if (addBtn) { openCcProvEdit(null); return; }
  const editBtn = e.target.closest('[data-prov-edit]');
  if (editBtn) { openCcProvEdit(editBtn.dataset.provEdit); return; }
  const copyBtn = e.target.closest('[data-copy], [data-copy-key]');
  if (copyBtn) { ccCopyFrom(copyBtn); return; }
  const benchBtn = e.target.closest('[data-bench]');
  if (benchBtn) { benchOne(benchBtn.dataset.bench); return; }
  const link = e.target.closest('[data-console]');
  if (link) { ccOpenConsole(link.dataset.console); return; }
  const testBtn = e.target.closest('[data-test]');
  if (testBtn) { runConnTest(testBtn); return; }
  const head = e.target.closest('[data-cc-toggle]');
  if (head) ccToggleProv(head.dataset.ccToggle);
}

/* 点渠道卡片展开 / 收起下钻面板 */
function ccToggleProv(name) {
  ccProvOpen[name] = !ccProvOpen[name];
  renderCcLlm();
}

/* 官网 / 管理控制台：经后端在系统默认浏览器打开（带用户日常登录态） */
async function ccOpenConsole(url, name) {
  if (!url) return;
  try {
    const j = await (await fetch('/api/setting/open-console', { method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ url }) })).json();
    if (!j.ok) throw new Error(j.error || '打开失败');
    toast('🔗', name || '管理控制台', '已在系统浏览器打开', '🌐');
  } catch (err) { toast('🔗', '打开失败', err.message, '⚠️'); }
}

/* ---------------- 新增 / 编辑渠道 ----------------
   复用 Logo 编辑那套覆盖层面板（ccOpenPanel）。两条规矩：
   1) 渠道 ID 是卡片标题 + apps 里的引用键，编辑时只读，不给人改坏关联的机会；
   2) 内置渠道的模型清单写在 setting_api.py 的 PROVIDER_MODELS 里（带 free/上下文/用途元数据），
      页面上一改就会把这些元数据冲成默认值 → 内置渠道的清单框只读、保存时不提交 models。 */
function openCcProvEdit(name) {
  const p = name ? (ccLlm?.providers || []).find(x => x.name === name) : null;
  if (name && !p) return;
  const isNew = !p;
  const locked = !isNew && !p.custom;            // 内置渠道：清单只读
  const modelsTxt = p ? (p.models || []).map(m => m.name).join('\n') : '';
  const mask = ccOpenPanel(`
    <div class="cc-panel-title">${isNew ? '新增渠道' : `编辑渠道 · ${esc(p.name.toUpperCase())}`}</div>
    <div class="cc-edit-fields">
      <label>渠道 ID（同时是卡片标题，保存后不可改）
        <input id="prov-name" class="cc-input" type="text" spellcheck="false"
          value="${isNew ? '' : esc(p.name)}" placeholder="如 tokenharbor"${isNew ? '' : ' readonly'}></label>
      <label>Base URL（到 /v1 为止，别带 /chat/completions）
        <input id="prov-url" class="cc-input" type="text" spellcheck="false"
          value="${esc(p?.base_url || '')}" placeholder="https://tokenharbor.ai/v1"></label>
      <label>控制台（管理页链接，选填；留空用内置地址）
        <input id="prov-console" class="cc-input" type="text" spellcheck="false"
          value="${esc(p?.console || '')}" placeholder="https://chat.b.ai/key"></label>
      <label>代理（选填；留空=直连。只放行境内 IP 的渠道要填，如 http://127.0.0.1:7890）
        <input id="prov-proxy" class="cc-input" type="text" spellcheck="false"
          value="${esc(p?.proxy || '')}" placeholder="http://127.0.0.1:7890"></label>
      <label>API Key
        <input id="prov-key" class="cc-input" type="password" spellcheck="false" value=""
          placeholder="${isNew ? '粘贴渠道 Key'
            : `留空 = 保持原值（当前 ${esc(p.api_key_masked || '未配置')}）`}"></label>
      <label>模型清单（一行一个，第一个为默认模型）
        <textarea id="prov-models" class="cc-input cc-ta" rows="5" spellcheck="false"
          placeholder="DeepSeek V4.1 Flash&#10;MiMo V2.6 Flash"${locked ? ' readonly' : ''}>${esc(modelsTxt)}</textarea></label>
      ${locked ? `<div class="dim-note">内置渠道的模型清单写在后端代码里，这里只读；要自定义清单请新增一个渠道。</div>` : ''}
      <div class="cc-prov-test">
        <button class="set-btn" id="prov-test">测试连通</button>
        <button class="set-btn" id="prov-pull" title="按渠道 GET /v1/models 的实际清单覆盖上面的模型框">拉取模型列表</button>
        <span class="dim-note">测试用清单第一个模型实发一次请求</span>
      </div>
      <div class="cc-test-result" id="prov-test-out"></div>
    </div>
    <div class="cc-panel-foot">
      <button class="set-btn" id="prov-cancel">取消</button>
      <button class="set-btn cc-primary" id="prov-save">${isNew ? '保存并添加' : '保存'}</button>
    </div>`);
  if (!mask) return;
  const $s = s => mask.querySelector(s);
  const read = () => ({
    name: $s('#prov-name').value.trim().toLowerCase(),
    base_url: $s('#prov-url').value.trim(),
    console: $s('#prov-console').value.trim(),
    proxy: $s('#prov-proxy').value.trim(),
    api_key: $s('#prov-key').value.trim(),
    models: $s('#prov-models').value.split('\n').map(x => x.trim()).filter(Boolean),
  });
  $s('#prov-name').addEventListener('input', e => { e.target.value = e.target.value.toLowerCase(); });
  $s('#prov-cancel').addEventListener('click', ccClosePanel);

  $s('#prov-test').addEventListener('click', async () => {
    const v = read();
    const out = $s('#prov-test-out');
    const err = msg => { out.textContent = msg; out.className = 'cc-test-result err'; };
    if (!v.base_url || !v.models.length) return err('先填 Base URL 和至少一个模型名');
    if (!v.api_key && isNew) return err('新增渠道要先填 API Key');
    const btn = $s('#prov-test');
    btn.disabled = true;
    out.textContent = `测试中…（${v.models[0]}，最长等 30 秒）`;
    out.className = 'cc-test-result pending';
    try {
      const j = await _ccPost('/api/setting/llm/test', {
        provider: v.name, base_url: v.base_url, api_key: v.api_key, model: v.models[0],
        proxy: v.proxy,
      });
      out.textContent = `✅ 正常${j.latency != null ? ' · ' + j.latency + 's' : ''}` +
        `${j.model ? ' · ' + j.model : ''}${j.reply ? ' · 「' + String(j.reply).slice(0, 40) + '」' : ''}`;
      out.className = 'cc-test-result ok';
    } catch (e) { err('❌ ' + e.message); }
    btn.disabled = false;
  });

  $s('#prov-pull').addEventListener('click', async () => {
    const v = read();
    const out = $s('#prov-test-out');
    const err = msg => { out.textContent = msg; out.className = 'cc-test-result err'; };
    if (!v.base_url) return err('先填 Base URL');
    if (!v.api_key && isNew) return err('新增渠道要先填 API Key');
    const btn = $s('#prov-pull');
    btn.disabled = true;
    out.textContent = '拉取中…';
    out.className = 'cc-test-result pending';
    try {
      const j = await _ccPost('/api/setting/llm/models', {
        provider: v.name, base_url: v.base_url, api_key: v.api_key, proxy: v.proxy,
      });
      const box = $s('#prov-models');
      box.value = (j.models || []).join('\n');
      box.scrollTop = 0;
      out.textContent = `✅ 拉到 ${j.count} 个模型，已填进上面的清单（第一个会成为默认模型）`;
      out.className = 'cc-test-result ok';
    } catch (e) { err('❌ ' + e.message); }
    btn.disabled = false;
  });

  $s('#prov-save').addEventListener('click', async () => {
    const v = read();
    const btn = $s('#prov-save');
    const bad = msg => { toast('🤖', '保存失败', msg, '⚠️'); };
    if (!v.name) return bad('渠道 ID 不能为空');
    if (!v.base_url) return bad('Base URL 不能为空');
    if (!v.models.length) return bad('至少填一个模型名');
    btn.disabled = true;
    try {
      const body = { name: v.name, base_url: v.base_url, console: v.console,
                     api_key: v.api_key, proxy: v.proxy,
                     model: locked ? p.model : v.models[0] };
      if (!locked) body.models = v.models;         // 内置渠道不提交清单，保住元数据
      const j = await _ccPost('/api/setting/llm/provider', body);
      ccLlm = j;
      ccProvOpen[v.name] = true;                   // 保存后直接展开，方便接着测
      renderCcLlm();
      ccClosePanel();
      toast('🤖', '模型配置', `${j.is_new ? '已添加' : '已更新'}渠道 ${v.name.toUpperCase()}`, '✅');
    } catch (e) {
      bad(e.message);
      btn.disabled = false;
    }
  });
}

/* 连通性测试：对指定渠道发一条极短请求 */
async function runConnTest(btn) {
  const prov = btn.dataset.test;
  const box = document.getElementById('set-content');
  const out = box?.querySelector(`[data-result="${prov}"]`);
  if (!out) return;
  btn.disabled = true; out.textContent = '测试中…'; out.className = 'cc-test-result pending';
  try {
    const j = await (await fetch('/api/setting/llm/test', { method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ provider: prov }) })).json();
    if (j.ok) {
      const t = j.latency != null ? j.latency + 's' : (j.elapsed_ms != null ? Math.round(j.elapsed_ms) + 'ms' : '');
      out.textContent = `✅ 正常${t ? ' · ' + t : ''}${j.model ? ' · ' + j.model : ''}`;
      out.className = 'cc-test-result ok';
    } else {
      const msg = String(j.error || '失败');
      out.textContent = `❌ ${msg.length > 90 ? msg.slice(0, 90) + '…' : msg}`;
      out.title = msg;
      out.className = 'cc-test-result err';
    }
  } catch (err) { out.textContent = `❌ ${err.message}`; out.className = 'cc-test-result err'; }
  btn.disabled = false;
}

function onLlmChange(e) {
  const sel = e.target;
  if (sel.id === 'cc-default-prov') { ccSetDefaultProvider(sel.value); return; }
  if (sel.id === 'cc-default-model') { ccSetDefaultModel(sel.value); return; }
  if (sel.classList.contains('cc-model-select')) { saveProvModel(sel); return; }
  if (sel.classList.contains('cc-app-prov')) {
    ccSyncAppModels(sel);
    ccSaveAppAssignment(sel.dataset.app);
    return;
  }
  if (sel.classList.contains('cc-app-model')) ccSaveAppAssignment(sel.dataset.app);
}

/* 切换某渠道默认模型：成功后就地刷新卡片（当前模型胶囊、参数、说明） */
async function saveProvModel(sel) {
  const prov = sel.dataset.prov, model = sel.value;
  sel.disabled = true;
  try {
    const j = await (await fetch('/api/setting/llm/model', { method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ provider: prov, model }) })).json();
    if (!j.ok) throw new Error(j.error || '切换失败');
    const p = (ccLlm?.providers || []).find(x => x.name === prov);
    if (p) p.model = model;
    renderCcLlm();
    toast('🤖', '模型配置', `${prov} 默认模型已切换为 ${model}（已保存）`, '✅');
  } catch (err) {
    toast('🤖', '模型配置', err.message, '⚠️');
    loadCcLlm();                              // 失败时回读真实状态
  }
  sel.disabled = false;
}

/* 应用模型分配：换渠道时先按新渠道的模型清单重填模型下拉 */
function ccSyncAppModels(sel) {
  const box = document.getElementById('set-content');
  const prov = (ccLlm?.providers || []).find(p => p.name === sel.value);
  const msel = box?.querySelector(`.cc-app-model[data-app="${sel.dataset.app}"]`);
  const keep = msel?.value;
  if (msel && prov) {
    msel.innerHTML = (prov.models || []).map(m =>
      `<option value="${esc(m.name)}"${m.name === keep ? ' selected' : ''}>` +
      `${llmModelLabel(m)}</option>`).join('');
  }
}

async function ccSaveAppAssignment(appId) {
  const box = document.getElementById('set-content');
  const group = box?.querySelector(`.cc-app[data-app="${appId}"]`);
  const prov = group?.querySelector('.cc-app-prov')?.value;
  const model = group?.querySelector('.cc-app-model')?.value;
  const out = box?.querySelector(`.cc-app-result[data-app="${appId}"]`);
  if (!prov || !model) return;
  if (out) { out.textContent = '下发中…'; out.className = 'dim cc-app-result'; }
  try {
    const j = await (await fetch('/api/setting/llm/app', { method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ app: appId, provider: prov, model }) })).json();
    if (!j.ok) throw new Error(j.error || '下发失败');
    if (out) {
      out.textContent = j.msg;
      out.className = 'cc-app-result' + (j.hot_applied ? ' ok' : ' dim');
    }
    toast('🤖', '应用模型分配', `${appId} → ${prov} / ${model}：${j.msg}`,
      j.hot_applied ? '✅' : j.pending ? '📌' : '⚠️');
  } catch (err) {
    if (out) { out.textContent = err.message; out.className = 'cc-app-result err'; }
    toast('🤖', '应用模型分配', err.message, '⚠️');
  }
}

/* 单条测速：key = provider|model|mode（⚡ 单测不带 mode，用当前选中口径） */
function benchOne(key) {
  const parts = String(key).split('|');
  const prov = parts[0];
  const mode = parts.length > 2 ? parts[parts.length - 1] : benchMode;
  const model = parts.slice(1, parts.length > 2 ? -1 : undefined).join('|');
  runBench({ providers: [prov], models: [model], mode });
}

/* ---------------- 设置 · 用量与额度 ----------------
   数据：/api/setting/llm/usage（后端 system/setting/llm_usage.py 聚合 sqlite 埋点）。
   图表是手写 SVG：没有图表库，柱宽/坐标按容器实测宽度现算，文字不会被拉变形。
   口径（和页面底部的说明一致）：
     · 只算已接埋点的调用；上游没给 usage 就只记调用次数，标「未计量」，不估算 token
     · source=probe（设置页的测试/测速）单列，不进业务合计
     · 额度是人工填的上限（token 数），不是上游余额 */
let usageData = null;             // 最近一次 /api/setting/llm/usage 响应
let usageDays = 14;               // 趋势窗口：7 / 14 / 30
let usageQuotaOpen = '';          // 当前展开额度表单的渠道
let usageShowAll = false;         // 额度区是否列出「没用过也没配额度」的渠道

function fmtTok(n) {
  n = Number(n || 0);
  // 同一屏上不能「12.1K / 2037」混着来，1K 以上统一走 K（1 位小数）
  if (n >= 1e9) return (n / 1e9).toFixed(2) + 'B';
  if (n >= 1e6) return (n / 1e6).toFixed(1) + 'M';
  if (n >= 1e3) return (n / 1e3).toFixed(1) + 'K';
  return String(Math.round(n));
}

function settingsUsageHtml() {
  return '<div id="usage-root"><div class="set-empty">加载中…</div></div>';
}

async function loadLlmUsage(days) {
  if (days) usageDays = days;
  const root = document.getElementById('usage-root');
  if (!root || !state.windows.settings) return;
  try {
    const j = await (await fetch('/api/setting/llm/usage?days=' + usageDays,
                                 { cache: 'no-store' })).json();
    if (!j.ok) throw new Error(j.error || '读取失败');
    usageData = j;
    renderLlmUsage();
  } catch (e) {
    root.innerHTML = '<div class="set-empty">读取失败：' + esc(e.message) + '</div>';
  }
}

/* 模型配置页顶部那条摘要（点进去看完整图表） */
async function loadUsageStrip() {
  const box = document.getElementById('cc-usage-strip');
  if (!box) return;
  try {
    const j = await (await fetch('/api/setting/llm/usage?days=7', { cache: 'no-store' })).json();
    if (!j.ok) throw new Error(j.error || '');
    const t = (j.kpi || {}).today || {}, m = (j.kpi || {}).month || {};
    const q = (j.quotas || []).filter(x => x.configured).sort((a, b) => (b.pct || 0) - (a.pct || 0))[0];
    box.innerHTML = '<div class="usage-strip" data-usage-goto="1">'
      + '<div class="us-item"><b>' + fmtTok(t.total) + '</b><span>今日 tokens</span></div>'
      + '<div class="us-item"><b>' + fmtTok(m.total) + '</b><span>本月 tokens</span></div>'
      + '<div class="us-item"><b>' + fmtTok(m.calls) + '</b><span>本月调用</span></div>'
      + '<div class="us-item"><b>' + (q ? q.pct + '%' : '未设置') + '</b><span>'
      + (q ? '额度最紧 · ' + esc(String(q.provider).toUpperCase()) : '额度') + '</span></div>'
      + '<span class="us-more">用量与额度 ›</span></div>';
  } catch (e) {
    box.innerHTML = '';
  }
}

function renderLlmUsage() {
  const root = document.getElementById('usage-root');
  if (!root || !usageData) return;
  const d = usageData;
  const k = d.kpi || {};
  const today = k.today || {}, month = k.month || {}, win = k.window || {};
  const qt = (d.quotas || []).filter(x => x.configured).sort((a, b) => (b.pct || 0) - (a.pct || 0));
  const tight = qt[0];
  const rate = win.calls ? Math.round((win.calls - win.fail) * 100 / win.calls) : null;

  const html = [];

  /* --- KPI --- */
  html.push('<div class="set-group"><div class="usage-kpi">');
  html.push('<div class="uk"><b>' + fmtTok(today.total) + '</b><span>今日 tokens</span><em>输入 '
    + fmtTok(today.prompt) + ' · 输出 ' + fmtTok(today.completion) + '</em></div>');
  html.push('<div class="uk"><b>' + fmtTok(month.total) + '</b><span>本月 tokens</span><em>'
    + (d.days ? '近 ' + d.days + ' 天 ' + fmtTok(win.total) : '') + '</em></div>');
  html.push('<div class="uk' + (win.fail ? ' warn' : '') + '"><b>' + fmtTok(win.calls) + '</b><span>'
    + '近 ' + d.days + ' 天调用</span><em>' + (win.fail ? '失败 ' + win.fail : '成功率 ' + (rate == null ? '--' : rate + '%'))
    + (win.missing ? ' · 未计量 ' + win.missing : '') + '</em></div>');
  if (tight) {
    const cls = tight.pct >= 90 ? ' bad' : (tight.pct >= 70 ? ' warn' : '');
    html.push('<div class="uk' + cls + '"><b>' + tight.pct + '%</b><span>额度已用 · '
      + esc(String(tight.provider).toUpperCase()) + '</span><em>' + fmtTok(tight.used) + ' / '
      + fmtTok(tight.limit) + '</em></div>');
  } else {
    html.push('<div class="uk"><b>未设置</b><span>额度</span><em>在下面给渠道填上限</em></div>');
  }
  html.push('</div></div>');

  /* --- AI 任务清单 ---
     一行 = 一个用户能感知到的 AI 功能（后端 system/setting/llm_usage.py::TASKS）。
     按应用聚合只能看出「金融看板烧了多少」，看不出是哪个功能在烧 —— 这块补的就是那一层。
     「未埋点」的行照实写，不给假数字。 */
  const allTasks = d.tasks || [];
  const tasks = allTasks.filter(t => !t.unregistered);
  const extraTasks = allTasks.filter(t => t.unregistered);
  if (allTasks.length) {
    const tag = t => t.probe ? '<em class="tk-tag">探针</em>'
      : t.legacy ? '<em class="tk-tag off">历史</em>'
      : t.auto ? '<em class="tk-tag auto">自动</em>'
      : (t.instrumented === false ? '<em class="tk-tag off">未埋点</em>' : '');
    const row = (t, warn) => {
      const on = t.instrumented !== false;
      const num = !on
        ? '<span class="tk-off">未计量</span>'
        : '<b>' + (t.today || 0) + '</b> 今日<i>' + d.days + ' 天 ' + (t.calls || 0) + ' 次'
          + (t.tokens ? ' · ' + fmtTok(t.tokens) : '') + '</i>';
      const meta = !on ? { a: '尚未接埋点', b: '' }
        : (t.last_at ? { a: t.last_at, b: t.model || '' } : { a: '近 ' + d.days + ' 天', b: '没有调用' });
      return '<div class="task-row' + (on ? '' : ' off') + (warn ? ' warn' : '') + '">'
        + '<span class="tk-name" title="' + esc(t.label) + '">' + esc(t.label) + '<small>'
        + esc(t.app) + tag(t) + '</small></span>'
        + '<span class="tk-entry" title="' + esc(t.entry) + '">' + esc(t.entry) + '</span>'
        + '<span class="tk-num">' + num + '</span>'
        + '<span class="tk-meta" title="' + esc(t.model || '') + '"><i>' + esc(meta.a) + '</i>'
        + '<em>' + esc(meta.b) + '</em></span>'
        + (t.open ? '<button class="ur-set" data-task-open="' + esc(t.open) + '">打开</button>'
                  : '<span class="tk-nobtn">—</span>')
        + '</div>';
    };
    html.push('<div class="set-group-title">AI 任务 <span class="dim-note">（近 ' + d.days
      + ' 天 · 一行一个功能；带「自动」的是后台自己跑，页面上只有结果）</span></div>');
    html.push('<div class="set-group task-list">');
    tasks.forEach(t => html.push(row(t, false)));
    extraTasks.forEach(t => html.push(row(t, true)));
    html.push('<div class="task-tip">「今日」按本地日期切；任务归属靠调用点传的 '
      + '<code>source</code>，新加 AI 功能记得在 <code>llm_usage.TASKS</code> 里登记一行，'
      + '否则会落到最后那几行「未登记」里。</div>');
    html.push('</div>');
  }

  /* --- 趋势图 --- */
  html.push('<div class="set-group-title">消耗趋势 <span class="dim-note">（业务调用，不含探针）</span></div>');
  html.push('<div class="set-group">');
  html.push('<div class="usage-chart-bar"><span class="uc-title">每日 tokens</span>'
    + '<span class="usage-legend"><span><i class="in"></i>输入</span><span><i class="out"></i>输出</span></span>'
    + '<span class="usage-seg">'
    + [7, 14, 30].map(n => '<button data-usage-days="' + n + '"'
        + (n === usageDays ? ' class="on"' : '') + '>' + n + ' 天</button>').join('')
    + '</span></div>');
  html.push('<div class="usage-chart" id="usage-chart"></div>');
  html.push('</div>');

  /* --- 额度 --- */
  const byP = {};
  (d.by_provider || []).forEach(p => { byP[p.provider] = p; });
  const provNames = (d.providers || []).slice();
  (d.quotas || []).forEach(q => { if (provNames.indexOf(q.provider) < 0) provNames.push(q.provider); });
  const qmap = {};
  (d.quotas || []).forEach(q => { qmap[q.provider] = q; });
  provNames.sort((a, b) => {
    const qa = qmap[a], qb = qmap[b];
    const pa = qa && qa.configured ? (qa.pct || 0) : -1;
    const pb = qb && qb.configured ? (qb.pct || 0) : -1;
    if (pb !== pa) return pb - pa;
    return ((byP[b] || {}).total || 0) - ((byP[a] || {}).total || 0);
  });
  html.push('<div class="set-group-title">额度占用 <span class="dim-note">（按渠道 · 上限自己填，'
    + '不是上游余额）</span></div>');
  html.push('<div class="set-group" id="usage-quota-list">');
  if (!provNames.length) html.push('<div class="set-empty">llm.json 里还没有渠道</div>');
  // 只列「用过 或 配过额度」的渠道，其余折叠 —— 10 个渠道全铺开会把页面拉得很长
  const relevant = n => (qmap[n] && qmap[n].configured) || ((byP[n] || {}).total || 0) > 0;
  let shown = provNames.filter(relevant);
  if (!usageShowAll) {
    if (shown.length < 4) {                       // 太少留白，补几个没用过的进来好操作
      shown = shown.concat(provNames.filter(n => !relevant(n)))
        .slice(0, Math.min(provNames.length, 4));
      shown = provNames.filter(n => shown.indexOf(n) >= 0);
    }
  } else {
    shown = provNames;
  }
  const hiddenN = provNames.length - shown.length;
  shown.forEach(name => {
    const p = byP[name] || { total: 0, calls: 0 };
    const q = qmap[name];
    const has = !!(q && q.configured);
    const pct = has ? Math.min(100, q.pct || 0) : 0;
    const cls = !has ? '' : (pct >= 90 ? ' bad' : (pct >= 70 ? ' warn' : ' ok'));
    html.push('<div class="usage-row">'
      + '<span class="ur-name">' + esc(String(name).toUpperCase())
      + '<small>' + (q && q.period === 'day' ? '按日' : q && q.period === 'total' ? '累计'
                     : '按月') + (q && q.expire_at ? ' · ' + esc(q.expire_at) + ' 到期' : '') + '</small></span>'
      + '<span class="ur-track">' + (has ? '<i class="ur-fill' + cls + '" style="width:' + pct + '%"></i>' : '')
      + '</span>'
      + '<span class="ur-val">' + (has
          ? '<b>' + fmtTok(q.used) + '</b> <i>/ ' + fmtTok(q.limit) + '</i> · ' + q.pct + '%'
          : '已用 ' + fmtTok(p.total))
      + '</span>'
      + '<button class="ur-set' + (usageQuotaOpen === name ? ' on' : '') + '" data-quota-toggle="'
      + esc(name) + '">' + (has ? '改额度' : '设额度') + '</button>'
      + '</div>');
    if (usageQuotaOpen === name) {
      html.push('<div class="usage-form" data-quota-form="' + esc(name) + '" data-days="' + usageDays + '">'
        + '<label>额度（tokens）<input type="number" min="0" step="1000" data-q="limit_tokens" placeholder="例如 5000000" value="'
        + (q && q.limit_tokens ? q.limit_tokens : '') + '"></label>'
        + '<label>周期<select data-q="period">'
        + ['month:每月', 'day:每天', 'total:累计'].map(o => {
            const v = o.split(':')[0];
            return '<option value="' + v + '"' + ((q && q.period === v) || (!q && v === 'month') ? ' selected' : '') + '>'
              + o.split(':')[1] + '</option>';
          }).join('')
        + '</select></label>'
        + '<label>补录已用（历史）<input type="number" min="0" step="1000" data-q="used_base" value="'
        + (q && q.used_base ? q.used_base : '') + '" placeholder="0"></label>'
        + '<label>到期日<input type="date" data-q="expire_at" value="'
        + (q && q.expire_at ? esc(q.expire_at) : '') + '"></label>'
        + '<label style="grid-column:1/-1">备注<input type="text" data-q="note" maxlength="60" value="'
        + (q && q.note ? esc(q.note) : '') + '" placeholder="例如：实名认证赠送 500 万 tokens"></label>'
        + '<div class="uf-ops"><button class="set-btn primary" data-quota-save="' + esc(name) + '">保存</button>'
        + '<button class="set-btn" data-quota-clear="' + esc(name) + '">清除额度</button>'
        + ((d.consoles || {})[name]
            ? '<button class="set-btn" data-console="' + esc(d.consoles[name]) + '">上游余额 ↗</button>'
            : '')
        + '<span class="dim-note">补录 = 开始统计之前已经用掉的量，会加进「已用」一起算百分比</span></div>'
        + '</div>');
    }
  });
  if (hiddenN > 0 || usageShowAll) {
    html.push('<div class="usage-row"><button class="ur-set" data-usage-all="1" style="margin-left:auto">'
      + (usageShowAll ? '收起未使用的渠道'
                      : '还有 ' + hiddenN + ' 个渠道没用量 · 展开设置额度')
      + '</button></div>');
  }
  html.push('</div>');

  /* --- 分布 --- */
  const dist = (rows, label, nameKey) => {
    const top = rows.slice(0, 6);
    const max = Math.max(1, ...top.map(r => r.total || 0));
    const sum = rows.reduce((a, r) => a + (r.total || 0), 0) || 1;
    if (!top.length) return '<div class="set-empty">暂无数据</div>';
    return top.map(r => {
      const w = Math.max(2, Math.round((r.total || 0) * 100 / max));
      const share = Math.round((r.total || 0) * 1000 / sum) / 10;
      return '<div class="usage-row"><span class="ur-name" title="' + esc(r[nameKey] || '') + '">'
        + esc(r[nameKey] || '未知') + '<small>' + fmtTok(r.calls) + ' 次</small></span>'
        + '<span class="ur-track"><i class="ur-fill" style="width:' + w + '%"></i></span>'
        + '<span class="ur-val"><b>' + fmtTok(r.total) + '</b> <i>' + share + '%</i></span></div>';
    }).join('');
  };
  html.push('<div class="set-group-title">按应用 <span class="dim-note">（近 ' + d.days + ' 天）</span></div>');
  html.push('<div class="set-group">' + dist(d.by_app || [], 'app', 'app') + '</div>');
  html.push('<div class="set-group-title">按模型 <span class="dim-note">（近 ' + d.days + ' 天）</span></div>');
  html.push('<div class="set-group">' + dist(d.by_model || [], 'model', 'model') + '</div>');

  /* --- 最近调用 --- */
  html.push('<div class="set-group-title">最近调用 <span class="dim-note">（最多 12 条）</span></div>');
  html.push('<div class="set-group usage-recent">');
  if (!(d.recent || []).length) html.push('<div class="set-empty">暂无记录</div>');
  else {
    html.push('<div class="urc head"><span>时间</span><span>渠道</span><span>模型 / 应用</span>'
      + '<span class="num">tokens</span><span class="num">耗时</span><span>状态</span></div>');
    d.recent.forEach(r => {
      const st = !r.ok ? '<span class="fail">失败</span>'
        : (r.missing ? '<span class="na">未计量</span>' : '正常');
      html.push('<div class="urc" title="' + esc(r.err || '') + '">'
        + '<span class="mono">' + esc(r.at) + '</span>'
        + '<span>' + esc(String(r.provider || '--').toUpperCase()) + (r.probe ? ' ·探针' : '') + '</span>'
        + '<span>' + esc(r.model || '--') + ' <span class="na">· ' + esc(r.app || '--') + '</span></span>'
        + '<span class="num">' + (r.missing ? '--' : fmtTok(r.total)) + '</span>'
        + '<span class="num">' + (r.latency_ms == null ? '--'
            : (r.latency_ms / 1000).toFixed(r.latency_ms >= 10000 ? 0 : 1) + 's') + '</span>'
        + '<span>' + st + '</span></div>');
    });
  }
  html.push('</div>');

  /* --- 说明 --- */
  const probe = d.probe || { calls: 0, total: 0 };
  const ins = (d.instruments || []).map(x => '「' + x.label + '」').join('、');
  html.push('<div class="set-note usage-note">'
    + '统计口径：<b>只算已接埋点的调用</b>（' + esc(ins || '暂无') + '）。上游不返回 usage 的调用只记次数、'
    + '标「未计量」，<b>不按字数估算 token</b>。<br>'
    + '设置页的「测试 / 测速」算探针，单独计数不进业务合计（当前 ' + probe.calls + ' 次 / '
    + fmtTok(probe.total) + ' tokens）' + (d.probe ? '' : '') + '。<br>'
    + '额度是<b>人工填的上限</b>，用来盯「这个渠道还剩多少」，不是上游真实余额 —— '
    + '真实余额/资源包请点渠道卡片的「控制台」去上游查。<br>'
    + '数据落 <code>data/setting/llm_usage.db</code>，保留 180 天；流式输出（边出字边显示）的调用'
    + '暂不计量 —— 那种响应不带 usage。<br>'
    + '<button class="ur-set" data-usage-reset="1" style="margin-left:8px">清空记录</button></div>');

  root.innerHTML = html.join('');
  drawUsageChart();
}

/* 按容器实测宽度画柱状图（堆叠：底=输出，上=输入）。文字用 SVG text，不随宽度变形。 */
function drawUsageChart() {
  const box = document.getElementById('usage-chart');
  if (!box || !usageData) return;
  const series = usageData.series || [];
  const W = Math.max(280, Math.floor(box.clientWidth) - 4);
  const H = 170, padL = 36, padR = 8, padT = 12, padB = 22;
  const iw = W - padL - padR, ih = H - padT - padB;
  const maxV = Math.max(1, ...series.map(s => s.total || 0));
  // 上限取「step × 3」，step 是 1/2/5 ×10^n —— 三条网格线才会落在整数上
  // （以前的 nice=max×1.2 会出 833 / 1667 这种刻度）
  // 按「每格大概多少」取量级，而不是按总量：总量 12K 时算出 30K 的轴，柱子只占 40% 很浪费
  const mag = Math.pow(10, Math.floor(Math.log10(Math.max(1, maxV / 3))));
  let step = mag * 10;
  for (const k of [1, 2, 5, 10]) {
    const v = k * mag;
    if (v * 3 >= maxV * 1.02) { step = v; break; }
  }
  const nice = step * 3;
  const slot = iw / Math.max(1, series.length);
  const bw = Math.max(3, Math.min(28, slot * 0.56));
  const y0 = padT + ih;
  const parts = [];
  // y 轴自己的单位口径：同一根轴上不能一半「5000」一半「10.0K」
  const axisFmt = v => v >= 1e6 ? (v / 1e6).toFixed(v % 1e6 ? 1 : 0) + 'M'
    : v >= 1000 ? (v / 1000).toFixed(v % 1000 ? 1 : 0) + 'K' : String(Math.round(v));
  parts.push('<svg viewBox="0 0 ' + W + ' ' + H + '" height="' + H + '" role="img">');
  // 网格 + y 轴刻度
  for (let i = 0; i <= 3; i++) {
    const v = step * i;
    const y = y0 - ih * i / 3;
    parts.push('<line class="' + (i === 0 ? 'ubase' : 'ugrid') + '" x1="' + padL + '" x2="' + (W - padR)
      + '" y1="' + y.toFixed(1) + '" y2="' + y.toFixed(1) + '"/>');
    parts.push('<text x="' + (padL - 6) + '" y="' + (y + 3).toFixed(1)
      + '" text-anchor="end">' + axisFmt(v) + '</text>');
  }
  // x 轴刻度：均匀取点，并且**今天必须出现**（否则最后那根柱子没有日期）
  const every = Math.max(1, Math.ceil(series.length / Math.max(4, Math.floor(iw / 52))));
  const ticks = [];
  for (let i = 0; i < series.length; i += every) ticks.push(i);
  const last = series.length - 1;
  if (last >= 0 && ticks[ticks.length - 1] !== last) {
    if (last - ticks[ticks.length - 1] < every * 0.6) ticks.pop();
    ticks.push(last);
  }
  series.forEach((s, i) => {
    const cx = padL + slot * i + slot / 2;
    const hin = ih * (s.prompt || 0) / nice;
    const hout = ih * (s.completion || 0) / nice;
    const tip = s.day + ' · 合计 ' + fmtTok(s.total) + '（输入 ' + fmtTok(s.prompt)
      + ' / 输出 ' + fmtTok(s.completion) + '）· ' + s.calls + ' 次'
      + (s.missing ? '（未计量 ' + s.missing + '）' : '');
    // 输出在下（实色）、输入在上（浅色）；只有最上面那段带圆角，堆叠处不留缝
    if (hout > 0) {
      parts.push('<rect class="ubar" x="' + (cx - bw / 2).toFixed(1) + '" y="' + (y0 - hout).toFixed(1)
        + '" width="' + bw.toFixed(1) + '" height="' + hout.toFixed(1)
        + '" rx="' + (hin > 0 ? 0 : 2) + '" fill="currentColor"><title>' + esc(tip) + '</title></rect>');
    }
    if (hin > 0) {
      parts.push('<rect class="ubar" x="' + (cx - bw / 2).toFixed(1) + '" y="' + (y0 - hout - hin).toFixed(1)
        + '" width="' + bw.toFixed(1) + '" height="' + hin.toFixed(1)
        + '" rx="2" fill="currentColor" fill-opacity=".42"><title>' + esc(tip) + '</title></rect>');
    }
    if (ticks.indexOf(i) >= 0) {
      parts.push('<text x="' + cx.toFixed(1) + '" y="' + (H - 6) + '" text-anchor="middle">'
        + s.day.slice(5) + '</text>');
    }
  });
  parts.push('</svg>');
  const empty = !series.some(s => s.total || s.calls);
  box.style.color = 'var(--wb-accent)';
  box.innerHTML = empty
    ? '<div class="usage-empty">这段时间还没有业务调用记录。<br>'
      + '<b>跑一次任意已接埋点的 AI 功能</b>（桌面快讯、待办笔记分析、金融简报、媒体生成、公考文书），这里就会出图。</div>'
    : parts.join('');
}

function bindLlmUsage(box) {
  if (!box) return;
  box.onclick = async (e) => {
    const tkBtn = e.target.closest('[data-task-open]');
    if (tkBtn) {
      const u = tkBtn.dataset.taskOpen;
      if (u) window.open(u, '_blank', 'noopener');
      return;
    }

    const daysBtn = e.target.closest('[data-usage-days]');
    if (daysBtn) { await loadLlmUsage(Number(daysBtn.dataset.usageDays)); return; }

    if (e.target.closest('[data-usage-all]')) {
      usageShowAll = !usageShowAll;
      renderLlmUsage();
      return;
    }

    const conBtn = e.target.closest('[data-console]');
    if (conBtn) { ccOpenConsole(conBtn.dataset.console, '上游用量 / 余额'); return; }

    const tog = e.target.closest('[data-quota-toggle]');
    if (tog) {
      const name = tog.dataset.quotaToggle;
      usageQuotaOpen = usageQuotaOpen === name ? '' : name;
      renderLlmUsage();
      return;
    }

    const save = e.target.closest('[data-quota-save]');
    if (save) {
      const form = save.closest('.usage-form');
      const name = save.dataset.quotaSave;
      const val = k => {
        const el = form.querySelector('[data-q="' + k + '"]');
        return el ? String(el.value || '').trim() : '';
      };
      save.disabled = true;
      try {
        const j = await _ccPost('/api/setting/llm/usage/quota', {
          provider: name,
          limit_tokens: Number(val('limit_tokens') || 0),
          period: val('period') || 'month',
          used_base: Number(val('used_base') || 0),
          expire_at: val('expire_at'),
          note: val('note'),
          days: form.dataset.days || usageDays,
        });
        usageData = j;
        usageQuotaOpen = '';
        renderLlmUsage();
        toast('🎯', '额度已保存', String(name).toUpperCase(), '✅');
      } catch (err) {
        toast('🎯', '额度保存失败', err.message, '⚠️');
        save.disabled = false;
      }
      return;
    }

    const clr = e.target.closest('[data-quota-clear]');
    if (clr) {
      const name = clr.dataset.quotaClear;
      try {
        const j = await _ccPost('/api/setting/llm/usage/quota', {
          provider: name, limit_tokens: 0, period: 'month', used_base: 0, expire_at: '', note: '',
          days: usageDays,
        });
        usageData = j;
        usageQuotaOpen = '';
        renderLlmUsage();
        toast('🎯', '额度已清除', String(name).toUpperCase() + ' 不再显示额度进度', '✅');
      } catch (err) { toast('🎯', '清除失败', err.message, '⚠️'); }
      return;
    }

    if (e.target.closest('[data-usage-reset]')) {
      if (!confirm('清空全部用量记录？额度配置会保留。此操作不可撤销。')) return;
      try {
        const j = await _ccPost('/api/setting/llm/usage/reset', {});
        usageData = j;
        renderLlmUsage();
        toast('🎯', '用量记录已清空', '额度配置保留', '✅');
      } catch (err) { toast('🎯', '清空失败', err.message, '⚠️'); }
    }
  };
}

/* ---------------- 模型配置 · 响应速度详情 ----------------
   从模型配置页下钻：对每个「渠道 + 模型」发一条极短请求，统计 TTFB 与完整响应耗时。
   数据由 /api/setting/llm/bench 在后端算好（平均值 / 成功率 / 区间 / 条长），前端只渲染。 */
let benchData = null;          // GET /api/setting/llm/bench 的完整响应
let benchBusy = false;         // 测速进行中（禁止重复触发）
let benchAll = false;          // 是否测全部模型（默认只测各渠道当前模型）
let benchMode = 'short';       // 测速口径：short=连通，long=长文生成

function settingsLlmSpeedHtml() {
  return `
    <div class="set-group-title">响应速度 <span class="dim-note">（chat/completions 真实往返耗时）</span></div>
    <div class="set-group">
      <div class="set-row bench-sum">
        <span class="res-sum-item"><b id="bench-fast">--</b><span>最快</span></span>
        <span class="res-sum-item"><b id="bench-avg">--</b><span>平均</span></span>
        <span class="res-sum-item"><b id="bench-rate">--</b><span>成功率</span></span>
        <span class="res-sum-item dim-note" id="bench-at">尚无记录</span>
      </div>
      <div class="set-row bench-opts">
        <span class="set-row-label">测速</span>
        <span class="set-row-val">
          <select id="bench-mode">
            <option value="short"${benchMode === 'short' ? ' selected' : ''}>连通（一句话）</option>
            <option value="long"${benchMode === 'long' ? ' selected' : ''}>长文（约 900 字）</option>
          </select>
          <label class="bench-toggle"><input type="checkbox" id="bench-all-models"${benchAll ? ' checked' : ''}>全部模型</label>
          <button class="set-btn primary" id="bench-run"${benchBusy ? ' disabled' : ''}>开始测速</button>
          <button class="set-btn" id="bench-reset"${benchBusy ? ' disabled' : ''}>清空</button>
        </span>
      </div>
    </div>
    <div class="set-group-title">最近记录 <span class="dim-note">（保留最近 20 次）</span></div>
    <div class="set-group set-app-list" id="bench-history"><div class="set-empty">暂无</div></div>
    <div class="set-note">各渠道与模型的测速明细在上面的渠道卡片里（点开卡片下钻，⚡ 单测、⟳ 重测）。
      连通口径发一条极短请求（max_tokens=16），只看通不通和首字节；长文口径量真实生成耗时与出字速度。
      两种口径单独统计不可并比（实测连通 3 秒、长文 170 秒的渠道）。进度条越长越慢（绿=快、橙=中、红=慢），同口径内相对最慢者归一。
      数据存于 data/setting/llm_bench.json。</div>`;
}

async function loadLlmBench(extra) {
  const box = document.getElementById('set-content');
  if (!box || !state.windows.settings) return;
  try {
    const opt = extra || { cache: 'no-store' };
    const j = await (await fetch('/api/setting/llm/bench', opt)).json();
    if (!j.ok) throw new Error(j.error || '读取失败');
    benchData = j;
    renderLlmBench();
  } catch (e) {
    const hist = document.getElementById('bench-history');
    if (hist) hist.innerHTML = `<div class="set-empty">读取失败：${esc(e.message)}</div>`;
  }
}

function renderLlmBench() {
  if (!benchData) return;
  const set = (id, v) => { const el = document.getElementById(id); if (el) el.textContent = v; };
  set('bench-fast', benchData.fast_txt || '--');
  set('bench-avg', benchData.avg_txt || '--');
  set('bench-rate', benchData.rate_txt || '--');
  set('bench-at', benchData.last_at ? `最近 ${benchData.last_at}${benchData.last_mode_txt ? ' · ' + benchData.last_mode_txt : ''} · ${benchData.last_ok}/${benchData.last_count} 成功` : '尚无记录');

  const hist = document.getElementById('bench-history');
  if (hist) {
    hist.innerHTML = (benchData.history || []).map(h => `
      <div class="bench-hist">
        <b>${esc(h.at)}</b>
        <span>${esc(h.mode_txt || '')}</span>
        <span>成功 ${h.ok}/${h.count}${h.fail ? ` · 失败 ${h.fail}` : ''}</span>
        <span>平均 ${esc(h.avg_txt)}</span>
        <span>最快 ${esc(h.fast_txt)}</span>
      </div>`).join('') || '<div class="set-empty">暂无记录</div>';
  }
  renderCcLlm();     // 渠道卡片里的测速明细跟随刷新
}

function bindLlmBench() {
  const box = document.getElementById('set-content');
  if (!box || !state.windows.settings) return;

  const allBox = document.getElementById('bench-all-models');
  if (allBox) allBox.addEventListener('change', () => { benchAll = allBox.checked; });

  const modeSel = document.getElementById('bench-mode');
  if (modeSel) modeSel.addEventListener('change', () => { benchMode = modeSel.value; });

  const runBtn = document.getElementById('bench-run');
  if (runBtn) runBtn.addEventListener('click', () => runBench({}));

  const resetBtn = document.getElementById('bench-reset');
  if (resetBtn) resetBtn.addEventListener('click', async () => {
    if (benchBusy) return;
    try {
      const j = await (await fetch('/api/setting/llm/bench/reset', { method: 'POST' })).json();
      if (!j.ok) throw new Error(j.error || '清空失败');
      await loadLlmBench();
      toast('🤖', '响应速度', '测速记录已清空', '✅');
    } catch (e) { toast('🤖', '响应速度', e.message, '⚠️'); }
  });

  // 卡片与测速行会随渲染重建，页内点击/切换统一走委托（见 onLlmClick / onLlmChange）
  box.onclick = onLlmClick;
  box.onchange = onLlmChange;
}

async function runBench(opt) {
  if (benchBusy) return;
  benchBusy = true;
  const note = document.getElementById('bench-at');
  const opts = opt || {};
  if (note) note.textContent = (opts.mode || benchMode) === 'long' ? '长文测速中（每条要写约 900 字，会比较久）…' : '测速中…';
  renderCcLlm();                                   // 卡片里的 ⚡ / ⟳ 一起置灰
  const runBtn = document.getElementById('bench-run');
  if (runBtn) runBtn.disabled = true;
  try {
    const body = Object.assign({ all_models: benchAll, mode: benchMode }, opts);
    const j = await (await fetch('/api/setting/llm/bench', {
      method: 'POST', headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(body),
    })).json();
    if (!j.ok) throw new Error(j.error || '测速失败');
    benchData = j;
    renderLlmBench();
    const okN = j.last_ok, allN = j.last_count;
    toast('🤖', '响应速度', `${allN} 条测速完成 · 成功 ${okN} · 平均 ${j.avg_txt}`,
          okN === allN ? '✅' : '⚠️');
  } catch (e) {
    toast('🤖', '响应速度', e.message, '⚠️');
    if (note) note.textContent = '测速失败';
  }
  benchBusy = false;
  renderLlmBench();                                // 复位卡片里的按钮可用状态
  const runBtn2 = document.getElementById('bench-run');
  if (runBtn2) runBtn2.disabled = false;
}

async function loadCcLogos() {
  const box = document.getElementById('cc-logo-box');
  if (!box || !state.windows.settings) return;
  try {
    const j = await (await fetch('/api/setting/icons', { cache: 'no-store' })).json();
    ccIcons = j;
    box.innerHTML = ccLogosHtml();
    bindCcLogos(box);
  } catch (e) {
    box.innerHTML = `<div class="set-empty">读取失败：${esc(e.message)}</div>`;
  }
}

function ccLogosHtml() {
  const all = ccIcons.icons || [];
  const cats = ccIcons.categories || {};
  const kw = ccIconKw.toLowerCase();
  let list = all;
  if (ccIconsCat !== 'all') list = list.filter(x => x.category === ccIconsCat);
  if (kw) list = list.filter(x =>
    ((x.key || '') + ' ' + (x.label || '') + ' ' + (x.source || '')).toLowerCase().includes(kw));
  const shown = list.slice(0, 120);
  return `
    <div class="set-group">
      <div class="set-row"><span class="set-row-label">搜索</span>
        <span class="set-row-val"><input id="cc-logo-kw" class="cc-input" type="text"
          placeholder="名称 / key" value="${esc(ccIconKw)}" spellcheck="false"></span></div>
      <div class="set-row"><span class="set-row-label">分类</span>
        <span class="cc-cats">
          <span class="cc-cat${ccIconsCat === 'all' ? ' active' : ''}" data-cat="all">全部 (${all.length})</span>
          ${Object.keys(cats).map(c =>
            `<span class="cc-cat${ccIconsCat === c ? ' active' : ''}" data-cat="${esc(c)}">${esc(c)} (${cats[c]})</span>`).join('')}
        </span></div>
      <div class="set-row"><span class="set-row-label">管理</span>
        <span class="cc-cats">
          <span class="cc-cat cc-act" id="cc-ai-btn">🪄 AI 导入截图</span>
          <span class="cc-cat cc-act" id="cc-relabel-btn">🤖 AI 批量识别</span>
          <span class="cc-cat cc-act" id="cc-add-btn">➕ 手动添加</span>
        </span></div>
    </div>
    <div class="set-note">悬停图标可 ✏️ 编辑或 🗑️ 删除；shot* 条目是早期盲切的，名称大量错位——可用 🤖 AI 批量识别重命名/重分类，或重截同一张图用 🪄 导入（同名条目自动覆盖）。</div>
    ${shown.length ? `<div class="cc-logo-grid">${shown.map(x => `
      <div class="cc-logo-cell" data-key="${esc(x.key)}" title="${esc(x.key)} · ${esc(x.category || '')}">
        <img src="${esc(x.url)}" loading="lazy" alt="" draggable="false">
        <span>${esc(x.label || x.key)}</span>
        <span class="cc-cell-ops">
          <button class="cc-op" data-op="edit" data-key="${esc(x.key)}" title="编辑">✏️</button>
          <button class="cc-op" data-op="del" data-key="${esc(x.key)}" title="删除">🗑️</button>
        </span>
      </div>`).join('')}</div>` : '<div class="set-empty">无匹配图标</div>'}
    ${list.length > shown.length ? `<div class="set-note">仅显示前 ${shown.length} 个（共 ${list.length} 个），请用搜索或分类缩小范围。</div>` : ''}`;
}

async function _ccPost(url, body) {
  const j = await (await fetch(url, {
    method: 'POST', headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(body),
  })).json();
  if (!j.ok) throw new Error(j.error || '操作失败');
  return j;
}

function bindCcLogos(box) {
  const kw = $('#cc-logo-kw', box);
  if (kw) kw.addEventListener('input', () => {
    ccIconKw = kw.value.trim();
    box.innerHTML = ccLogosHtml();
    const kw2 = $('#cc-logo-kw', box);                  // 重渲染后保持输入焦点与光标位置
    kw2.focus(); kw2.setSelectionRange(kw2.value.length, kw2.value.length);
    bindCcLogos(box);
  });
  box.querySelectorAll('.cc-cat[data-cat]').forEach(el => el.addEventListener('click', () => {
    ccIconsCat = el.dataset.cat;
    box.innerHTML = ccLogosHtml();
    bindCcLogos(box);
  }));
  $('#cc-ai-btn', box)?.addEventListener('click', () => openCcAiImport());
  $('#cc-relabel-btn', box)?.addEventListener('click', () => openCcAiRelabel());
  $('#cc-add-btn', box)?.addEventListener('click', () => openCcIconEdit(null));
  // 编辑/删除（委托，重渲染不用重绑）
  box.onclick = async e => {
    const btn = e.target.closest('.cc-op');
    if (!btn) return;
    const key = btn.dataset.key;
    if (btn.dataset.op === 'edit') { openCcIconEdit(key); return; }
    if (btn.dataset.op !== 'del') return;
    const it = (ccIcons.icons || []).find(x => x.key === key);
    if (!confirm(`删除图标「${it?.label || key}」？文件也会一并删除。`)) return;
    try {
      await _ccPost('/api/setting/icons/delete', { key });
      toast('🖼️', 'Logo 配置', `已删除 ${key}`, '✅');
      loadCcLogos();
    } catch (err) { toast('🖼️', '删除失败', err.message, '⚠️'); }
  };
}

/* -------- 覆盖层面板（编辑 / AI 导入共用）：挂在 .set-content 内的绝对定位浮层 -------- */
function ccOpenPanel(html, cls) {
  ccClosePanel();
  const host = document.querySelector('#set-content');
  if (!host) return null;
  const mask = document.createElement('div');
  mask.className = 'cc-mask' + (cls ? ' ' + cls : '');
  mask.innerHTML = `<div class="cc-panel">${html}</div>`;
  host.appendChild(mask);
  mask.addEventListener('mousedown', e => { if (e.target === mask) ccClosePanel(); });
  return mask;
}

function ccClosePanel() {
  document.querySelectorAll('#set-content > .cc-mask').forEach(m => {
    if (m._onPaste) window.removeEventListener('paste', m._onPaste);
    m.remove();
  });
}

/* -------- 编辑 / 添加 -------- */
function openCcIconEdit(key) {
  const it = key ? (ccIcons.icons || []).find(x => x.key === key) : null;
  if (key && !it) return;
  const mask = ccOpenPanel(`
    <div class="cc-panel-title">${it ? '编辑图标' : '手动添加图标'}</div>
    <div class="cc-edit-grid">
      <div class="cc-edit-prev">
        <img id="cc-edit-img" src="${it ? esc(it.url) : ''}" alt="">
        <button class="set-btn" id="cc-edit-img-btn">${it ? '替换图片' : '选择图片'}</button>
        <input type="file" id="cc-edit-file" accept="image/*" hidden>
      </div>
      <div class="cc-edit-fields">
        <label>名称<input id="cc-edit-label" class="cc-input" type="text"
          value="${esc(it?.label || '')}" placeholder="如：中国银行" spellcheck="false"></label>
        <label>分类<select id="cc-edit-cat" class="cc-input">${(ccIcons.cat_list || ['其他']).map(c =>
          `<option${(it?.category || '其他') === c ? ' selected' : ''}>${esc(c)}</option>`).join('')}</select></label>
        <label>key（文件名）<input id="cc-edit-key" class="cc-input" type="text"
          value="${esc(it?.key || '')}" placeholder="留空则按名称生成" spellcheck="false" ${it ? '' : ''}></label>
        ${it ? `<div class="dim-note">原 key：${esc(it.key)}；修改后文件会同步重命名。</div>` : ''}
      </div>
    </div>
    <div class="cc-panel-foot">
      <button class="set-btn" id="cc-edit-cancel">取消</button>
      <button class="set-btn cc-primary" id="cc-edit-save">${it ? '保存' : '添加'}</button>
    </div>`);
  if (!mask) return;
  let newImg = null;                                    // 待替换的 dataURL
  const $s = s => mask.querySelector(s);
  $s('#cc-edit-cancel').addEventListener('click', ccClosePanel);
  $s('#cc-edit-img-btn').addEventListener('click', () => $s('#cc-edit-file').click());
  $s('#cc-edit-file').addEventListener('change', e => {
    const f = e.target.files[0];
    if (!f) return;
    const rd = new FileReader();
    rd.onload = () => { newImg = rd.result; $s('#cc-edit-img').src = newImg; };
    rd.readAsDataURL(f);
  });
  $s('#cc-edit-save').addEventListener('click', async () => {
    const label = $s('#cc-edit-label').value.trim();
    const category = $s('#cc-edit-cat').value.trim() || '其他';
    try {
      if (it) {
        const body = { key: it.key, label, category };
        const nk = $s('#cc-edit-key').value.trim();
        if (nk && nk !== it.key) body.new_key = nk;
        if (newImg) {                                   // 有换图时走 add(replace_key)，一次写入
          Object.assign(body, { image: newImg, replace_key: it.key });
          await _ccPost('/api/setting/icons/add', body);
        } else {
          await _ccPost('/api/setting/icons/update', body);
        }
        toast('🖼️', 'Logo 配置', `已保存 ${label || it.key}`, '✅');
      } else {
        if (!newImg) throw new Error('请先选择图片');
        await _ccPost('/api/setting/icons/add', {
          image: newImg, label, category,
          key: $s('#cc-edit-key').value.trim() || undefined,
        });
        toast('🖼️', 'Logo 配置', `已添加 ${label}`, '✅');
      }
      ccClosePanel();
      loadCcLogos();
    } catch (err) { toast('🖼️', '保存失败', err.message, '⚠️'); }
  });
}

/* -------- AI 智能导入：截图 → 视觉模型识别 → 切图 → 确认入库 -------- */
function openCcAiImport() {
  const mask = ccOpenPanel(`
    <div class="cc-panel-title">AI 导入截图</div>
    <div id="ai-step1">
      <div class="ai-drop" id="ai-drop">
        <div class="ai-drop-ico">🖼️</div>
        <div>粘贴 / 拖入 / 点击选择一张 logo 墙截图</div>
        <div class="dim-note">支持 Ctrl+V 直接粘贴；识别后可逐个改名、勾选再入库</div>
      </div>
      <input type="file" id="ai-file" accept="image/*" hidden>
    </div>
    <div id="ai-step2" hidden>
      <div class="ai-progress" id="ai-progress" hidden><div class="ai-progress-bar" id="ai-progress-bar"></div></div>
      <div class="set-note" id="ai-status">识别中…（视觉模型识别 + 切图，约 10-30 秒）</div>
      <div class="ai-cfg">
        <label>默认分类<select id="ai-cat" class="cc-input">${(ccIcons.cat_list || ['其他']).map(c =>
          `<option${c === '其他' ? ' selected' : ''}>${esc(c)}</option>`).join('')}</select></label>
        <label class="ai-ovw"><input type="checkbox" id="ai-overwrite" checked> 覆盖同名条目（重导修正）</label>
      </div>
      <div class="ai-grid" id="ai-grid"></div>
      <div class="cc-panel-foot">
        <button class="set-btn" id="ai-redo">换一张</button>
        <button class="set-btn cc-primary" id="ai-commit">导入</button>
      </div>
    </div>`);
  if (!mask) return;
  const $s = s => mask.querySelector(s);
  let sid = null;

  function pick(file) {
    if (!file || !file.type.startsWith('image/')) return;
    const rd = new FileReader();
    rd.onload = () => runImport(rd.result);
    rd.readAsDataURL(file);
  }
  $s('#ai-drop').addEventListener('click', () => $s('#ai-file').click());
  $s('#ai-file').addEventListener('change', e => pick(e.target.files[0]));
  $s('#ai-drop').addEventListener('dragover', e => { e.preventDefault(); $s('#ai-drop').classList.add('over'); });
  $s('#ai-drop').addEventListener('dragleave', () => $s('#ai-drop').classList.remove('over'));
  $s('#ai-drop').addEventListener('drop', e => {
    e.preventDefault(); $s('#ai-drop').classList.remove('over');
    pick(e.dataTransfer.files[0]);
  });
  // 面板打开期间支持 Ctrl+V 直接粘贴截图
  mask._onPaste = e => {
    const itp = [...(e.clipboardData?.items || [])].find(x => x.type.startsWith('image/'));
    if (itp) pick(itp.getAsFile());
  };
  window.addEventListener('paste', mask._onPaste);

  async function runImport(dataUrl) {
    $s('#ai-step1').hidden = true;
    $s('#ai-step2').hidden = false;
    // 识别是单次长请求：进度条渐进爬到 90%，完成后跳满；按已用秒数提示别关面板
    const bar = $s('#ai-progress'), fill = $s('#ai-progress-bar');
    bar.hidden = false; fill.style.width = '0%';
    const t0 = Date.now();
    const timer = setInterval(() => {
      const sec = Math.round((Date.now() - t0) / 1000);
      fill.style.width = Math.min(90, 8 + sec * 4) + '%';
      $s('#ai-status').textContent = `识别中… 已用 ${sec} 秒（视觉模型识别 + 切图，请勿关闭面板）`;
    }, 500);
    $s('#ai-grid').innerHTML = '';
    $s('#ai-commit').disabled = true;
    try {
      const j = await _ccPost('/api/setting/icons/ai-import', { image: dataUrl });
      sid = j.sid;
      clearInterval(timer);
      fill.style.width = '100%';
      setTimeout(() => { bar.hidden = true; }, 800);
      $s('#ai-status').textContent =
        `识别完成：${j.rows}×${j.cols} 网格，共 ${j.items.length} 个候选（${j.used.provider}/${j.used.model}）。确认名称后勾选导入：`;
      $s('#ai-grid').innerHTML = j.items.map(x => `
        <label class="ai-cell">
          <input type="checkbox" checked data-r="${x.r}" data-c="${x.c}">
          <img src="${esc(x.url)}" loading="lazy" alt="" draggable="false">
          <input class="cc-input ai-name" type="text" value="${esc(x.name)}"
            data-r="${x.r}" data-c="${x.c}" spellcheck="false">
          <span class="ai-cat">${esc(x.category || '其他')}</span>
        </label>`).join('');
      $s('#ai-commit').disabled = false;
    } catch (e) {
      clearInterval(timer);
      bar.hidden = true;
      $s('#ai-status').textContent = `识别失败：${e.message}`;
      $s('#ai-step1').hidden = false;
    }
  }
  $s('#ai-redo').addEventListener('click', () => {
    sid = null;
    $s('#ai-progress').hidden = true;
    $s('#ai-step2').hidden = true;
    $s('#ai-step1').hidden = false;
  });
  $s('#ai-commit').addEventListener('click', async () => {
    if (!sid) return;
    const items = [...$s('#ai-grid').querySelectorAll('input[type=checkbox]:checked')]
      .map(cb => {
        const name = $s(`#ai-grid .ai-name[data-r="${cb.dataset.r}"][data-c="${cb.dataset.c}"]`).value.trim();
        const cat = $s(`#ai-grid .ai-cat[data-r="${cb.dataset.r}"][data-c="${cb.dataset.c}"]`);
        return { r: +cb.dataset.r, c: +cb.dataset.c, name, category: cat ? cat.textContent.trim() : '' };
      })
      .filter(x => x.name);
    if (!items.length) { toast('🪄', 'AI 导入', '请至少勾选一个并填写名称', '⚠️'); return; }
    $s('#ai-commit').disabled = true;
    try {
      const j = await _ccPost('/api/setting/icons/ai-commit', {
        sid, category: $s('#ai-cat').value.trim() || '其他',
        overwrite: $s('#ai-overwrite').checked, items });
      toast('🪄', 'AI 导入', `已导入 ${j.count} 个图标`, '✅');
      ccClosePanel();
      ccIconsCat = 'all';
      ccIconKw = '';
      loadCcLogos();
    } catch (e) {
      toast('🪄', '导入失败', e.message, '⚠️');
      $s('#ai-commit').disabled = false;
    }
  });
}

/* -------- AI 批量识别：库内条目拼图送视觉模型 → 重命名/重分类建议 → 对比确认后应用 -------- */
function openCcAiRelabel() {
  // 范围 = 当前筛选（分类 + 搜索）命中的条目，先筛后识别避免一次送太多
  const kw = ccIconKw.toLowerCase();
  let scope = ccIcons.icons || [];
  if (ccIconsCat !== 'all') scope = scope.filter(x => x.category === ccIconsCat);
  if (kw) scope = scope.filter(x =>
    ((x.key || '') + ' ' + (x.label || '') + ' ' + (x.source || '')).toLowerCase().includes(kw));
  scope = scope.slice(0, 100);
  if (!scope.length) { toast('🤖', 'AI 批量识别', '当前筛选没有条目', '⚠️'); return; }
  const cats = ccIcons.cat_list || ['其他'];
  const catOpts = sel => cats.map(c =>
    `<option${c === sel ? ' selected' : ''}>${esc(c)}</option>`).join('');
  const mask = ccOpenPanel(`
    <div class="cc-panel-title">AI 批量识别 <span class="dim-note">（识别 ${scope.length} 个条目，可重命名+重分类）</span></div>
    <div id="rl-status" class="set-note">识别中…（拼图送视觉模型，约 30-60 秒）</div>
    <div class="rl-list" id="rl-list"></div>
    <div class="cc-panel-foot" id="rl-foot" hidden>
      <button class="set-btn" id="rl-cancel">取消</button>
      <button class="set-btn cc-primary" id="rl-apply">应用勾选项</button>
    </div>`);
  if (!mask) return;
  const $s = s => mask.querySelector(s);
  _ccPost('/api/setting/icons/ai-relabel', { keys: scope.map(x => x.key) }).then(j => {
    $s('#rl-status').textContent =
      `识别完成（${j.used.provider}/${j.used.model}）：共 ${j.total} 个，认出 ${j.known} 个。已认出的默认勾选；名称留空则只改分类：`;
    $s('#rl-list').innerHTML = j.suggestions.map(s => `
      <label class="rl-row${s.known ? '' : ' unknown'}">
        <input type="checkbox" class="rl-ck" data-key="${esc(s.key)}" ${s.known ? 'checked' : ''}>
        <img src="${esc(s.url)}" loading="lazy" alt="" draggable="false">
        <span class="rl-old" title="${esc(s.key)}">${esc(s.old_label || s.key)}</span>
        <span class="rl-arrow">→</span>
        <input class="cc-input rl-name" data-key="${esc(s.key)}" type="text"
          value="${esc(s.name)}" placeholder="认不出，留空则不改名" spellcheck="false">
        <select class="cc-input rl-cat" data-key="${esc(s.key)}">
          ${catOpts(s.known ? s.category : s.old_category)}
        </select>
      </label>`).join('');
    $s('#rl-foot').hidden = false;
  }).catch(e => { $s('#rl-status').textContent = `识别失败：${e.message}`; });
  $s('#rl-cancel').addEventListener('click', ccClosePanel);
  $s('#rl-apply').addEventListener('click', async () => {
    const apply = [...$s('#rl-list').querySelectorAll('.rl-ck:checked')].map(ck => {
      const k = ck.dataset.key;
      const q = CSS.escape(k);
      return {
        key: k,
        name: $s(`.rl-name[data-key="${q}"]`).value.trim(),
        category: $s(`.rl-cat[data-key="${q}"]`).value,
      };
    });
    if (!apply.length) { toast('🤖', 'AI 批量识别', '请至少勾选一项', '⚠️'); return; }
    $s('#rl-apply').disabled = true;
    try {
      const j = await _ccPost('/api/setting/icons/ai-relabel', { apply });
      toast('🤖', 'AI 批量识别', `已应用 ${j.count} 条`, '✅');
      ccClosePanel();
      loadCcLogos();
    } catch (e) {
      toast('🤖', '应用失败', e.message, '⚠️');
      $s('#rl-apply').disabled = false;
    }
  });
}

/* （原「启动控制中台」回退已随控制中台下线移除） */

/* （原「启动控制中台」回退已随控制中台下线移除） */

/* ---------------- 通知推送（子应用事件 → 手机） ----------------
   权威配置是 data/setting/notify.json：主进程 system/notify/config.py 每次读盘，
   所以这里保存后**不需要重启工作台**。本页只是它的编辑界面。
   接口：GET/POST /api/notify/config、/status、/log、/test、/probe、/chats，
        热点推送的状态与手动触发走 /api/notify/hotlist_status、/hotlist_run
        （主进程代理到 :58011，避免设置页跨源）。 */

/* 与 system/hotlist/newsnow_client.py 的 POPULAR_SOURCES 对齐（那边是唯一权威源）。
   配置里写了不存在的 id 不会报错，推送器拉到失败就跳过那一个源。 */
const NT_SOURCES = [
  ['weibo', '微博'], ['zhihu', '知乎'], ['baidu', '百度'], ['douyin', '抖音'],
  ['toutiao', '今日头条'], ['bilibili-hot-search', 'B站'], ['tieba', '贴吧'],
  ['ithome', 'IT之家'], ['36kr-quick', '36氪'], ['thepaper', '澎湃'],
  ['jin10', '金十'], ['xueqiu-hotstock', '雪球'], ['hupu', '虎扑'],
  ['douban', '豆瓣'], ['sspai', '少数派'], ['cls-telegraph', '财联社'],
];

const NT_EVENTS = [
  ['media.drafted', '发帖中心 · 出稿待发', '白天成稿后推审批卡片，可顺手换稿 / 提前发'],
  ['media.published', '发帖中心 · 发布结果', '到点发完之后推「成功 X / 失败 Y」'],
  ['media.login_required', '发帖中心 · 登录失效', 'error 级：不受免打扰与限流拦截，必须当场知道'],
  ['hotlist.digest', '热榜 · 热点速递', '只推新出现的条目（首次运行只建基线）'],
  ['ops.alert', '运维 · 自检告警', '应用掉线 / 服务不可用 / 死信 / 磁盘告警，按天去重不刷屏'],
  ['ops.backup', '运维 · 备份结果', '每日自动备份完成后推摘要，失败时标红'],
  ['ingest.high_score', '情报 · 高分速递', '只推新出现且相关度最高的情报，附原文链接'],
  ['auth.new_device', '鉴权 · 新设备登录', '陌生设备登录时提醒（同一设备当天只推一次）'],
];

function ntSplitList(v) {
  return String(v || '').split(/[,，\n]/).map(s => s.trim()).filter(Boolean);
}

function settingsNotifyHtml() {
  return `
    ${state.demo ? '<div class="set-demo-note">演示模式：后端接口不可用，仅展示界面</div>' : ''}
    <div class="set-group-title">通知中枢 <span class="dim-note">（把「值得你立刻知道」的事推到手机）</span></div>
    <div class="set-group">
      <div class="set-row"><span class="set-row-label">总开关</span>
        <span class="set-row-val"><label class="set-switch"><input type="checkbox" data-nk="enabled"><i></i></label></span></div>
      <div class="set-row"><span class="set-row-label">推送渠道 <span class="dim-note">（要点卡片按钮办事，必须选自建应用）</span></span>
        <span class="set-row-val"><select class="cc-input" data-nk="channel" id="nt-channel">
          <option value="local">仅桌面通知（不推到手机）</option>
          <option value="feishu_app">飞书 · 自建应用（可点按钮）</option>
          <option value="feishu_webhook">飞书 · 群机器人（只能单向通知）</option>
        </select></span></div>
      <div class="set-row"><span class="set-row-label">运行状态</span><span class="set-row-val" id="nt-state">--</span></div>
      <div class="set-row"><span class="set-row-label">手机地址 <span class="dim-note">（卡片上「看全文」跳这里；留空自动探测局域网 IP）</span></span>
        <span class="set-row-val"><input class="cc-input" type="text" data-nk="mobile_url" placeholder="http://192.168.x.x:58990/m" spellcheck="false"></span></div>
    </div>

    <div class="set-group-title">飞书凭证 <span class="dim-note">（存在 data/setting/notify.json，只在本机）</span></div>
    <div class="set-group">
      <div class="set-row"><span class="set-row-label">App ID</span>
        <span class="set-row-val"><input class="cc-input" type="text" data-nk="feishu|app_id" placeholder="cli_xxxxxxxx" spellcheck="false"></span></div>
      <div class="set-row"><span class="set-row-label">App Secret <span class="dim-note" id="nt-secret-note"></span></span>
        <span class="set-row-val"><input class="cc-input" type="text" data-nk="feishu|app_secret" placeholder="已保存则留空不改" spellcheck="false"></span></div>
      <div class="set-row"><span class="set-row-label">群 ID（chat_id）</span>
        <span class="set-row-val"><input class="cc-input" type="text" data-nk="feishu|chat_id" placeholder="oc_xxxxxxxx" spellcheck="false"></span></div>
      <div class="set-row"><span class="set-row-label">群机器人 Webhook <span class="dim-note">（仅 webhook 渠道用）</span></span>
        <span class="set-row-val"><input class="cc-input" type="text" data-nk="feishu|webhook_url" placeholder="https://open.feishu.cn/open-apis/bot/v2/hook/..." spellcheck="false"></span></div>
      <div class="set-row"><span class="set-row-label">可点击的 open_id <span class="dim-note">（逗号分隔；留空 = 不校验，仅建议在只有你的群里这么用）</span></span>
        <span class="set-row-val"><input class="cc-input" type="text" id="nt-allow" placeholder="ou_xxxxxxxx" spellcheck="false"></span></div>
      <div class="set-row"><span class="set-row-label">出站绕代理 <span class="dim-note">（本机开着 Clash 时必须开，否则飞书接口会 502）</span></span>
        <span class="set-row-val"><label class="set-switch"><input type="checkbox" data-nk="feishu|bypass_proxy"><i></i></label></span></div>
      <div class="set-row"><span class="set-row-label">操作</span>
        <span class="set-row-val nt-btns">
          <button class="set-btn primary" id="nt-save" type="button">保存</button>
          <button class="set-btn" id="nt-test" type="button">测试推送</button>
          <button class="set-btn" id="nt-btnprobe" type="button">按钮自检</button>
          <button class="set-btn" id="nt-probe" type="button">探通道</button>
          <button class="set-btn" id="nt-chats" type="button">拉群列表</button>
        </span></div>
      <div class="set-group" id="nt-out" hidden><div class="set-note" id="nt-out-txt"></div></div>
    </div>
    <div class="set-note">飞书后台要做的：<b>开发者后台建自建应用 → 开 im:message:send_as_bot → 事件与回调都选「使用长连接」→
      添加回调 card.action.trigger → 发布版本</b>。注意飞书要求<b>先让长连接跑起来</b>才能保存订阅方式，
      所以顺序是先启动 <code>system/feishu</code>（设置 → 启动项里打开随机启动）再回后台保存。
      详细步骤见 <code>docs/飞书接入操作手册.md</code>。</div>

    <div class="set-group-title">飞书桥 <span class="dim-note">（长连接 · 只负责收按钮点击；system/feishu :58013）</span></div>
    <div class="set-group">
      <div class="set-row"><span class="set-row-label">桥状态</span><span class="set-row-val" id="nt-fs-state">--</span></div>
      <div class="set-row"><span class="set-row-label">操作</span>
        <span class="set-row-val nt-btns">
          <button class="set-btn" id="nt-fs-reload" type="button">重连长连接</button>
          <button class="set-btn" id="nt-fs-sim" type="button">模拟一次点击</button>
        </span></div>
    </div>
    <div class="set-note">改完凭证点<b>重连长连接</b>。飞书规定<b>同一应用只能有一条长连接</b>（新的会把旧的踢掉），
      所以别同时开两个本服务。若发现新凭证没生效，去<b>设置 → 资源管理</b>把「飞书桥」停掉再启动（进程级重启最干净）。
      <b>模拟一次点击</b>会喂一个假的「立即发布」回调，用来确认「桥 → 白名单 → 动作 → 发帖中心」这条链路是通的（真机上点按钮走的是同一段代码）。</div>

    <div class="set-group-title">事件开关</div>
    <div class="set-group" id="nt-events"></div>

    <div class="set-group-title">免打扰与限流</div>
    <div class="set-group">
      <div class="set-row"><span class="set-row-label">启用免打扰</span>
        <span class="set-row-val"><label class="set-switch"><input type="checkbox" data-nk="quiet_hours|enabled"><i></i></label></span></div>
      <div class="set-row"><span class="set-row-label">静默时段（起 / 止）</span>
        <span class="set-row-val">
          <input class="cc-input nt-num" type="text" data-nk="quiet_hours|start" placeholder="23:00" spellcheck="false">
          <span class="dim-note">→</span>
          <input class="cc-input nt-num" type="text" data-nk="quiet_hours|end" placeholder="07:30" spellcheck="false">
        </span></div>
      <div class="set-row"><span class="set-row-label">汇总发出时刻 <span class="dim-note">（静默期攒下的事件，到这个点合成一条）</span></span>
        <span class="set-row-val"><input class="cc-input nt-num" type="text" data-nk="quiet_hours|digest_at" placeholder="08:00" spellcheck="false"></span></div>
      <div class="set-row"><span class="set-row-label">全局每小时上限 <span class="dim-note">（error 级不受此限）</span></span>
        <span class="set-row-val"><input class="cc-input nt-num" type="number" min="1" max="60" data-nk="rate_limit|per_hour"></span></div>
      <div class="set-row"><span class="set-row-label">单应用每小时上限</span>
        <span class="set-row-val"><input class="cc-input nt-num" type="number" min="1" max="60" data-nk="rate_limit|per_app_per_hour"></span></div>
      <div class="set-row"><span class="set-row-label">重复内容去重窗口（秒）</span>
        <span class="set-row-val"><input class="cc-input nt-num" type="number" min="0" max="86400" data-nk="rate_limit|dedup_seconds"></span></div>
    </div>

    <div class="set-group-title">发帖审批</div>
    <div class="set-group">
      <div class="set-row"><span class="set-row-label">审批模式</span>
        <span class="set-row-val"><select class="cc-input" data-nk="media_approval|mode">
          <option value="notify_only">知会：到点照发，卡片让你能提前干预（推荐）</option>
          <option value="gate">守门：没批准就不发（尚未实现，见方案文档 P4）</option>
        </select></span></div>
    </div>
    <div class="set-note">知会模式下，成稿后会推一张卡片，上面三个按钮分别对应发帖中心已有接口：
      <b>立即发布</b> → publish-now、<b>换一篇</b> → draft-now(force+replace)、<b>全部丢弃</b> → discard-drafted。
      不点也不影响定时发布。</div>

    <div class="set-group-title">热点推送 <span class="dim-note">（只推新出现的条目，状态在 data/hotlist/push_state.json）</span></div>
    <div class="set-group">
      <div class="set-row"><span class="set-row-label">启用热点推送</span>
        <span class="set-row-val"><label class="set-switch"><input type="checkbox" data-nk="hotlist|enabled"><i></i></label></span></div>
      <div class="set-row"><span class="set-row-label">推送状态</span><span class="set-row-val" id="nt-hot-state">--</span></div>
      <div class="set-row"><span class="set-row-label">关注的热榜源</span>
        <span class="set-row-val nt-srcs">${NT_SOURCES.map(([id, name]) =>
          `<label class="nt-src"><input type="checkbox" data-ntsrc="${id}">${esc(name)}</label>`).join('')}</span></div>
      <div class="set-row"><span class="set-row-label">关键词 <span class="dim-note">（逗号分隔；填了就只推命中这些词的条目；留空 = 推各源前几名）</span></span>
        <span class="set-row-val"><input class="cc-input nt-wide" type="text" id="nt-keywords" placeholder="AI, 新能源, 房价" spellcheck="false"></span></div>
      <div class="set-row"><span class="set-row-label">每源看前 N 条</span>
        <span class="set-row-val"><input class="cc-input nt-num" type="number" min="1" max="50" data-nk="hotlist|top_k"></span></div>
      <div class="set-row"><span class="set-row-label">一张卡最多列几条</span>
        <span class="set-row-val"><input class="cc-input nt-num" type="number" min="1" max="20" data-nk="hotlist|max_items"></span></div>
      <div class="set-row"><span class="set-row-label">轮询间隔（分钟）</span>
        <span class="set-row-val"><input class="cc-input nt-num" type="number" min="3" max="1440" data-nk="hotlist|interval_minutes"></span></div>
      <div class="set-row"><span class="set-row-label">每小时最多推</span>
        <span class="set-row-val"><input class="cc-input nt-num" type="number" min="1" max="60" data-nk="hotlist|max_per_hour"></span></div>
      <div class="set-row"><span class="set-row-label">操作</span>
        <span class="set-row-val nt-btns">
          <button class="set-btn primary" id="nt-save2" type="button">保存</button>
          <button class="set-btn" id="nt-hot-run" type="button">立即推一次</button>
        </span></div>
    </div>
    <div class="set-note">首次运行只<b>建立基线</b>、不推送 —— 否则一打开开关就会收到一张「当前热榜 TOP5」，那些内容你本来就知道。
      基线建好之后只有真正新出现的条目才会推。排序按各源原排名，<b>不按热度</b>（热度跨源量纲不可比，且解析不出时宁可为空也不编造）。</div>

    <div class="set-group-title">通知流水 <span class="dim-note">（最近 100 条；被限流 / 免打扰挡下的也会记下来，标注原因）</span></div>
    <div class="set-group" id="nt-log"><div class="set-empty">加载中…</div></div>`;
}

function ntSetValue(box, path, value) {
  const el = box.querySelector(`[data-nk="${path}"]`);
  if (!el) return;
  if (el.type === 'checkbox') el.checked = !!value;
  else el.value = value == null ? '' : value;
}

function ntCollect(box) {
  const patch = {};
  box.querySelectorAll('[data-nk]').forEach(el => {
    const path = el.dataset.nk.split('|');
    let val;
    if (el.type === 'checkbox') val = el.checked;
    else if (el.type === 'number') val = el.value === '' ? 0 : Number(el.value);
    else val = el.value.trim();
    let node = patch;
    for (let i = 0; i < path.length - 1; i++) node = (node[path[i]] = node[path[i]] || {});
    node[path[path.length - 1]] = val;
  });
  patch.feishu = patch.feishu || {};
  patch.feishu.allow_open_ids = ntSplitList($('#nt-allow', box).value);
  patch.hotlist = patch.hotlist || {};
  patch.hotlist.sources = [...box.querySelectorAll('[data-ntsrc]:checked')].map(e => e.dataset.ntsrc);
  patch.hotlist.keywords = ntSplitList($('#nt-keywords', box).value);
  return patch;
}

const NT_CHANNEL_LABEL = { local: '仅桌面通知', feishu_app: '飞书自建应用', feishu_webhook: '飞书群机器人' };

function ntRenderConfig(box, cfg) {
  ntSetValue(box, 'enabled', cfg.enabled);
  ntSetValue(box, 'channel', cfg.channel);
  ntSetValue(box, 'mobile_url', cfg.mobile_url);
  ntSetValue(box, 'quiet_hours|enabled', (cfg.quiet_hours || {}).enabled);
  ntSetValue(box, 'quiet_hours|start', (cfg.quiet_hours || {}).start);
  ntSetValue(box, 'quiet_hours|end', (cfg.quiet_hours || {}).end);
  ntSetValue(box, 'quiet_hours|digest_at', (cfg.quiet_hours || {}).digest_at);
  ntSetValue(box, 'rate_limit|per_hour', (cfg.rate_limit || {}).per_hour);
  ntSetValue(box, 'rate_limit|per_app_per_hour', (cfg.rate_limit || {}).per_app_per_hour);
  ntSetValue(box, 'rate_limit|dedup_seconds', (cfg.rate_limit || {}).dedup_seconds);
  ntSetValue(box, 'media_approval|mode', (cfg.media_approval || {}).mode);
  const fs = cfg.feishu || {};
  ntSetValue(box, 'feishu|app_id', fs.app_id);
  ntSetValue(box, 'feishu|chat_id', fs.chat_id);
  ntSetValue(box, 'feishu|webhook_url', fs.webhook_url);
  ntSetValue(box, 'feishu|bypass_proxy', fs.bypass_proxy);
  $('#nt-allow', box).value = (fs.allow_open_ids || []).join(', ');
  $('#nt-secret-note', box).textContent = fs.app_secret_set
    ? `（已保存 ${esc(fs.app_secret)}，留空表示不改）` : '（还没填）';
  const h = cfg.hotlist || {};
  ntSetValue(box, 'hotlist|enabled', h.enabled);
  ntSetValue(box, 'hotlist|top_k', h.top_k);
  ntSetValue(box, 'hotlist|max_items', h.max_items);
  ntSetValue(box, 'hotlist|interval_minutes', h.interval_minutes);
  ntSetValue(box, 'hotlist|max_per_hour', h.max_per_hour);
  $('#nt-keywords', box).value = (h.keywords || []).join(', ');
  const on = new Set(h.sources || []);
  box.querySelectorAll('[data-ntsrc]').forEach(e => { e.checked = on.has(e.dataset.ntsrc); });

  const ev = cfg.events || {};
  $('#nt-events', box).innerHTML = NT_EVENTS.map(([key, name, desc]) => {
    const it = ev[key] || { enabled: true };
    return `<div class="set-row"><span class="set-row-label">${esc(name)}
      <span class="dim-note">${esc(desc)}</span></span>
      <span class="set-row-val"><label class="set-switch">
        <input type="checkbox" data-nk="events|${key}|enabled"${it.enabled ? ' checked' : ''}><i></i></label></span></div>`;
  }).join('');
}

async function ntRenderStatus(box) {
  try {
    const j = await (await fetch('/api/notify/status', { cache: 'no-store' })).json();
    const parts = [
      `${NT_CHANNEL_LABEL[j.channel] || j.channel}`,
      j.channel_ready ? '凭证就绪' : `未就绪（${esc(j.channel_note || '')}）`,
      `队列 ${j.queue}`,
    ];
    if (j.in_quiet_hours) parts.push('免打扰中');
    if (j.parked) parts.push(`静默攒了 ${j.parked} 条`);
    parts.push(`近 1 小时已发 ${j.sent_last_hour}`);
    $('#nt-state', box).textContent = parts.join(' · ');
  } catch {
    $('#nt-state', box).textContent = '（取状态失败）';
  }
  try {
    const h = await (await fetch('/api/notify/hotlist_status', { cache: 'no-store' })).json();
    if (!h.ok) { $('#nt-hot-state', box).textContent = esc(h.msg || '热点应用未运行'); return; }
    $('#nt-hot-state', box).textContent = [
      h.enabled ? '已开启' : '未开启',
      h.seeded ? `已建基线（跟踪 ${h.tracked} 条）` : '未建基线（下次运行会先建基线）',
      `近 1 小时推了 ${h.sent_last_hour} 条`,
      h.last_round_at ? `上次 ${esc(h.last_round_at)}：${esc(h.last_result || '')}` : '还没跑过',
    ].join(' · ');
  } catch {
    $('#nt-hot-state', box).textContent = '（取热点推送状态失败）';
  }
  try {
    const f = await (await fetch('/api/notify/feishu_status', { cache: 'no-store' })).json();
    const el = $('#nt-fs-state', box);
    if (!f.running) {
      el.textContent = `未运行（${esc(f.msg || '')}）—— 去 设置 → 启动项 打开它`;
      return;
    }
    const parts = [
      f.connected ? '长连接已建立' : (f.started ? '连接中…' : '未启动'),
      f.app_id_configured ? 'App ID 已填' : '缺 App ID',
      f.secret_configured ? '密钥已填' : '缺 App Secret',
      f.allow_check ? `白名单 ${(f.allow_open_ids || []).length} 人` : '未校验白名单',
      `收回调 ${f.events || 0} 次`,
      `执行动作 ${f.actions || 0} 次`,
    ];
    if (f.last_error) parts.push(`错误：${esc(f.last_error)}`);
    el.textContent = parts.join(' · ');
  } catch {
    $('#nt-fs-state', box).textContent = '（取飞书桥状态失败）';
  }
}

async function ntRenderLog(box) {
  const host = $('#nt-log', box);
  try {
    const j = await (await fetch('/api/notify/log?n=100', { cache: 'no-store' })).json();
    const items = j.items || [];
    if (!items.length) { host.innerHTML = '<div class="set-empty">还没有通知记录</div>'; return; }
    host.innerHTML = items.map(it => {
      const bad = it.ok === false || it.dropped;
      const tag = it.dropped ? `挡下：${esc(it.dropped)}`
        : (it.rejected ? '按钮未接' : (it.ok === false ? '失败' : '已发'));
      const who = it.operator ? `${esc(it.operator)} ` : '';
      const detail = it.detail ? ` · ${esc(String(it.detail).slice(0, 120))}` : '';
      return `<div class="set-row"><span class="set-row-label">
          <span class="mono dim-note">${esc((it.at || '').replace('T', ' '))}</span>
          ${who}${esc(it.title || it.event || '')}
          <span class="dim-note">${esc(it.app || '')} · ${tag}${detail}</span></span>
        <span class="set-row-val ${bad ? '' : 'dim'}">${esc(it.channel || '')}</span></div>`;
    }).join('');
  } catch {
    host.innerHTML = '<div class="set-empty">（取日志失败）</div>';
  }
}

function ntOut(box, text, bad) {
  const wrap = $('#nt-out', box);
  wrap.hidden = false;
  const el = $('#nt-out-txt', box);
  el.textContent = text;
  el.style.color = bad ? 'var(--wb-danger)' : '';
}

async function ntPost(url, body) {
  const r = await fetch(url, {
    method: 'POST', headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(body || {}),
  });
  return await r.json().catch(() => ({ ok: false, msg: '响应不是 JSON' }));
}

function bindSettingsNotify(box) {
  const load = async () => {
    try {
      const j = await (await fetch('/api/notify/config', { cache: 'no-store' })).json();
      if (!j.ok) throw new Error(j.msg || '读取失败');
      ntRenderConfig(box, j.config || {});
    } catch (e) {
      box.insertAdjacentHTML('beforeend',
        `<div class="set-note" style="color:var(--wb-danger)">读取通知配置失败：${esc(String(e.message || e))}</div>`);
    }
    ntRenderStatus(box);
    ntRenderLog(box);
  };
  const save = async () => {
    const patch = ntCollect(box);
    const j = await ntPost('/api/notify/config', patch);
    ntOut(box, j.ok ? '已保存（即时生效，不用重启工作台）' : ('保存失败：' + (j.msg || '')), !j.ok);
    if (j.ok) {
      toast('🔔', '通知推送', '配置已保存');
      // 回填（App Secret 会变成打码串，所以重新读一次对齐显示）
      ntRenderConfig(box, j.config || {});
      ntRenderStatus(box);
    }
  };
  $('#nt-save', box).addEventListener('click', save);
  $('#nt-save2', box).addEventListener('click', save);

  $('#nt-test', box).addEventListener('click', async () => {
    ntOut(box, '发送中…');
    const j = await ntPost('/api/notify/test', { note: '来自设置页的测试推送' });
    ntOut(box, j.ok ? '已发出：' + (j.msg || '') : ('发送失败：' + (j.msg || '')), !j.ok);
    ntRenderLog(box);
  });
  $('#nt-probe', box).addEventListener('click', async () => {
    ntOut(box, '探测中…');
    const j = await ntPost('/api/notify/probe', {});
    ntOut(box, j.msg || '', !j.ok);
  });
  $('#nt-btnprobe', box).addEventListener('click', async () => {
    ntOut(box, '发送按钮自检卡…');
    const j = await ntPost('/api/notify/probe_action', {});
    ntOut(box, j.ok
      ? '已发出，去手机点那张卡上的按钮（无副作用，只回时间戳）'
      : ('发送失败：' + (j.msg || '')), !j.ok);
    ntRenderLog(box);
  });
  $('#nt-chats', box).addEventListener('click', async () => {
    ntOut(box, '拉取中…');
    try {
      const j = await (await fetch('/api/notify/chats', { cache: 'no-store' })).json();
      if (!j.ok) { ntOut(box, (j.msg || '拉取失败') + (j.hint ? '；' + j.hint : ''), true); return; }
      const items = j.items || [];
      ntOut(box, items.length
        ? ('机器人所在的群：' + items.map(c => `${esc(c.name || '(无名)')} = ${esc(c.chat_id)}`).join('　'))
        : '机器人还没被拉进任何群 —— 先在飞书里把它拉进一个群，再回来点这里。', !items.length);
    } catch (e) {
      ntOut(box, '拉取失败：' + String(e.message || e), true);
    }
  });
  $('#nt-hot-run', box).addEventListener('click', async () => {
    ntOut(box, '已在后台跑（冷启动约 50 秒）…');
    const j = await ntPost('/api/notify/hotlist_run', {});
    ntOut(box, j.ok ? '已触发，稍后刷新看推送状态' : ('触发失败：' + (j.msg || '')), !j.ok);
    setTimeout(() => { ntRenderStatus(box); ntRenderLog(box); }, 3000);
  });
  $('#nt-fs-reload', box).addEventListener('click', async () => {
    ntOut(box, '重连中…');
    const j = await ntPost('/api/notify/feishu_reload', {});
    ntOut(box, j.ok ? ('已重连长连接：' + (j.msg || 'ok')) : ('重连失败：' + (j.msg || '')), !j.ok);
    ntRenderStatus(box);
  });
  $('#nt-fs-sim', box).addEventListener('click', async () => {
    if (!confirm('这会真的调用发帖中心的「立即发布」接口（等于按下飞书卡片上的「立即发布」按钮）。\n\n确定要模拟吗？')) return;
    ntOut(box, '模拟中…');
    const j = await ntPost('/api/notify/feishu_simulate',
      { value: { app: 'media', action: 'media.approve' }, open_id: 'ou_simulate' });
    ntOut(box, j.ok ? ('模拟完成：' + (j.toast || '（无 toast）')) : ('模拟失败：' + (j.msg || '')), !j.ok);
    ntRenderStatus(box);
  });
  box.querySelectorAll('[data-nk], [data-ntsrc]').forEach(el =>
    el.addEventListener('change', () => { $('#nt-out', box).hidden = true; }));

  load();
}

/* ---------------- 资源管理（各应用存储 / 内存占用 + 启动 / 停止） ----------------
   数据由 /api/setting/resources 在后端算好：存储 = 数据文件 + 日志，内存 = 进程工作集。
   右侧图标可启动/停止服务（原应用管理页功能并入）。 */
let resData = null;

const RES_SVG = {
  start: '<svg viewBox="0 0 16 16" width="13" height="13" aria-hidden="true"><path d="M4.5 2.8v10.4L13.2 8z" fill="currentColor"/></svg>',
  stop: '<svg viewBox="0 0 16 16" width="13" height="13" aria-hidden="true"><rect x="3.6" y="3.6" width="8.8" height="8.8" rx="1.6" fill="currentColor"/></svg>',
};

/* ---------------- 启动项（子应用是否随工作台启动） ----------------
   权威数据是 app/apps.json 的 autostart 字段：后端 load_apps() 每次读盘，
   所以开关保存即生效，工作台下次启动时按它拉起。 */
function settingsStartupHtml() {
  return `
    ${state.demo ? '<div class="set-demo-note">演示模式：后端接口不可用，仅展示界面</div>' : ''}
    <div class="set-group-title">随工作台启动 <span class="dim-note">（工作台起来时一并拉起这些应用）</span></div>
    <div class="set-group">
      <div class="set-row res-sum">
        <span class="res-sum-item"><b id="startup-count">--</b><span>已设随机启动</span></span>
        <span class="res-sum-item"><b id="startup-total">--</b><span>接入应用</span></span>
      </div>
    </div>
    <div class="set-group set-app-list" id="startup-rows"><div class="set-empty">加载中…</div></div>
    <div class="set-note">开关写入 <b>app/apps.json</b> 的 <b>autostart</b> 字段（保存即生效，下次工作台启动时拉起）。<br>
      注意：这里只管「工作台启动时带起哪些子应用」；要让整个工作台随 Windows 开机自动启动，去<b>通用 → 启动 → 开机自启动</b>打开。</div>`;
}

async function loadSettingsStartup() {
  const rows = document.getElementById('startup-rows');
  if (!rows || !state.windows.settings) return;
  try {
    const j = await (await fetch('/api/apps', { cache: 'no-store' })).json();
    state.apps = j.apps || [];
    updateDockDots();
    renderStartupRows();
  } catch (e) {
    rows.innerHTML = `<div class="set-empty">读取失败：${esc(e.message)}</div>`;
  }
}

function renderStartupRows() {
  const rows = document.getElementById('startup-rows');
  if (!rows || !state.windows.settings) return;
  // hosted 内建应用（鉴权中心这类）没有进程/端口，不参与"随工作台启动"
  const pool = state.apps.filter(a => !a.hosted);
  const list = pool.filter(a => !setQuery ||
    (a.name + ' ' + a.id + ' ' + (a.description || '')).toLowerCase().includes(setQuery));
  const on = pool.filter(a => a.autostart).length;
  rows.innerHTML = list.map(a => `
        <div class="res-row">
          <span class="sa-icowrap">${winArt(a)}</span>
          <div class="res-main">
            <div class="res-name">${esc(a.name)}
              <span class="res-run ${a.running ? 'ok' : 'off'}">${a.running ? '运行中' : '未运行'}</span>
              ${a.enabled ? '' : '<span class="res-run off">未接入</span>'}
            </div>
            <div class="res-sub" title="${esc(a.description || '')}">${esc(a.description || '')}</div>
          </div>
          <span class="res-sub dim-note" style="flex:none">端口 ${a.port ?? '--'}</span>
          <label class="set-switch" title="随工作台启动">
            <input type="checkbox" data-astart data-id="${a.id}"${a.autostart ? ' checked' : ''}${a.enabled && !state.demo ? '' : ' disabled'}>
            <i></i>
          </label>
        </div>`).join('') || '<div class="set-empty">没有匹配的应用</div>';
  const cnt = document.getElementById('startup-count');
  if (cnt) cnt.textContent = `${on} 个`;
  const tot = document.getElementById('startup-total');
  if (tot) tot.textContent = `${pool.length} 个`;
}

/* 行随页面重渲染，用事件委托（change）绑在内容区上；checkbox 的 checked 在 change 前已更新 */
async function onSettingsChange(e) {
  const cb = e.target.closest('[data-astart]');
  if (!cb) return;
  const id = cb.dataset.id;
  const a = state.apps.find(x => x.id === id);
  if (!a || state.demo || cb.disabled) return;
  const want = cb.checked;
  cb.disabled = true;
  try {
    const r = await (await fetch(`/api/apps/${id}/autostart`, {
      method: 'POST', headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ enabled: want }),
    })).json();
    if (!r.ok) throw new Error(r.error || '保存失败');
    a.autostart = want;
    toast(a.icon, a.name, want ? '已设为随工作台启动' : '已取消随工作台启动', want ? '🚀' : '⏹');
  } catch (err) {
    cb.checked = !want;                             // 回滚到保存失败前的状态
    toast('⚠️', '设置失败', err.message || '请稍后重试');
  } finally {
    cb.disabled = false;
    renderStartupRows();                            // 刷新顶部计数
  }
}

function settingsResourcesHtml() {
  return `
    <div class="set-group-title">资源占用 <span class="dim-note">（内存为进程工作集，存储为数据文件 + 日志）</span></div>
    <div class="set-group">
      <div class="set-row res-sum">
        <span class="res-sum-item"><b id="res-total-mem">--</b><span>总内存</span></span>
        <span class="res-sum-item"><b id="res-total-data">--</b><span>数据存储</span></span>
        <span class="res-sum-item"><b id="res-total-log">--</b><span>日志</span></span>
        <span class="res-sum-item dim-note" id="res-apps-sum"></span>
        <button class="set-btn" id="res-refresh">刷新</button>
      </div>
    </div>
    <div class="set-group-title">资源列表 <span class="dim-note">（前端/工作台置顶，其余按内存 · ▶ 启动 · ⏹ 停止）</span></div>
    <div class="set-group set-app-list" id="res-rows"><div class="set-empty">加载中…</div></div>
    <div class="set-note">每 4 秒自动刷新；右侧图标可启动/停止服务。前端为工作台专用的浏览器窗口（独立配置目录），不含你日常浏览的标签页。</div>`;
}

function resFmt(mb) {
  if (mb == null) return '--';
  return mb >= 1024 ? (mb / 1024).toFixed(2) + ' GB' : mb + ' MB';
}

async function loadResources() {
  const rows = document.getElementById('res-rows');
  if (!rows || !state.windows.settings) return;
  try {
    const j = await (await fetch('/api/setting/resources', { cache: 'no-store' })).json();
    if (!j.ok) throw new Error(j.error || '读取失败');
    resData = j;
    const tm = document.getElementById('res-total-mem');
    if (tm) {
      tm.textContent = resFmt(j.total_mem_mb);
      document.getElementById('res-total-data').textContent = resFmt(j.total_data_mb);
      document.getElementById('res-total-log').textContent = resFmt(j.total_log_mb);
    }
    const sum = document.getElementById('res-apps-sum');
    if (sum) {
      sum.textContent = `共 ${state.apps.length} 个应用 · 运行中 ${state.apps.filter(a => a.running).length}` +
        ` · 由工作台拉起 ${state.apps.filter(a => a.managed).length} 个`;
    }
    renderResRows();
  } catch (e) {
    rows.innerHTML = `<div class="set-empty">读取失败：${esc(e.message)}</div>`;
  }
}

function renderResRows() {
  const rows = document.getElementById('res-rows');
  if (!rows || !resData) return;
  const list = resData.rows.filter(r => !setQuery ||
    (r.name + ' ' + r.id).toLowerCase().includes(setQuery));
  const maxMem = Math.max(...resData.rows.map(r => r.mem_mb), 1);
  rows.innerHTML = list.map(r => {
    const memBar = Math.round(r.mem_mb / maxMem * 100);
    // 工作台自己与前端浏览器不可在此启停；未接入的应用同样不给按钮
    const canCtl = r.id !== 'workbench' && r.id !== 'frontend' &&
      state.apps.some(x => x.id === r.id && x.enabled);
    const busy = setBusy[r.id];
    const act = !canCtl ? '' : r.running
      ? `<button class="res-act stop" data-act="stop" data-id="${r.id}" title="停止服务"${busy ? ' disabled' : ''}>${RES_SVG.stop}</button>`
      : `<button class="res-act start" data-act="start" data-id="${r.id}" title="启动服务"${busy ? ' disabled' : ''}>${RES_SVG.start}</button>`;
    return `
        <div class="res-row">
          <span class="sa-icowrap">${r.id === 'workbench'
            ? '<img class="win-ico" src="/static/icons/app-logo.png?v=2" alt="">'
            : r.id === 'frontend'
              ? '<span class="win-ico" style="display:grid;place-items:center;font-size:18px">🌐</span>'
              : winArt({ id: r.id, icon: '📦' })}</span>
          <div class="res-main">
            <div class="res-name">${esc(r.name)}
              <span class="res-run ${r.running ? 'ok' : 'off'}">${busy || (r.running ? '运行中' : '未运行')}</span>
            </div>
            <div class="res-sub">${[r.pid ? `PID ${r.pid}` : '',
              r.procs ? `${r.procs} 个进程` : '',
              r.port ? `端口 ${r.port}` : ''].filter(Boolean).join(' · ') || '—'}</div>
          </div>
          <div class="res-mem">
            <b>${resFmt(r.mem_mb)}</b>
            <div class="progbar" style="width:70px"><i style="width:${memBar}%"></i></div>
          </div>
          <div class="res-store">
            <div>数据 ${resFmt(r.data_mb)}</div>
            <div>日志 ${resFmt(r.log_mb)}</div>
          </div>
          ${act}
        </div>`;
  }).join('') || '<div class="set-empty">没有匹配的应用</div>';
}

/* 刷新 / 启停按钮用事件委托绑在内容区上：行随 4 秒轮询重建，监听不丢也不重复 */
function onSettingsClick(e) {
  const btn = e.target.closest('[data-act]');
  if (!btn) return;
  if (btn.id === 'res-refresh') return loadResources();
  if (btn.dataset.id) onResAction(btn.dataset.act, btn.dataset.id);
}

async function onResAction(act, id) {
  const a = state.apps.find(x => x.id === id);
  if (!a || state.demo || setBusy[id]) return;
  if (act !== 'start' && act !== 'stop') return;
  setBusy[id] = act === 'start' ? '启动中…' : '停止中…';
  renderResRows();
  try {
    if (act === 'start') {
      const j = await (await fetch(`/api/apps/${id}/launch`, { method: 'POST' })).json();
      toast(a.icon, a.name, j.ok ? (j.started ? '已启动' : '服务本就在运行') : (j.error || '启动失败'),
            j.ok ? '✅' : '⚠️');
    } else {
      if (state.windows[id]) closeWindow(id);       // 停止服务时一并收起它的窗口
      const j = await (await fetch(`/api/apps/${id}/quit`, { method: 'POST' })).json();
      toast(a.icon, a.name, j.message || (j.ok ? '已停止' : j.error || '停止失败'), j.ok ? '⏹' : '⚠️');
    }
  } catch (e) {
    toast(a.icon, a.name, e.message, '⚠️');
  }
  delete setBusy[id];
  await pollApps();
  updateDockDots();
  await loadResources();
}

/* ============================================================
   右键菜单 / Toast
   ============================================================ */
/* 右键菜单。
   opts.extra  —— 追加的菜单项（如 Dock 的「从程序坞移除」）
   opts.onlyExtra —— 只显示 extra，不带默认那几项（Dock 空白处右键时用）
   桌面卡片也复用这个菜单（dock.js 里 showContextMenu({...}, a)），
   所以默认那几项的行为不能动。 */
function showContextMenu(e, a, opts = {}) {
  const m = $('#context-menu');
  const items = [];
  if (!opts.onlyExtra) {
    if (a.hosted) {
      // 内建应用：没有独立服务可停、没有 URL 可在浏览器打开
      items.push({ t: '打开', fn: () => onDockClick(a) });
    } else if (a.enabled) {
      items.push({ t: '打开', fn: () => onDockClick(a) });
      items.push({ t: '在浏览器打开', fn: async () => {
        if (state.demo) return toast(a.icon, a.name, '演示模式不可用');
        await fetch(`/api/apps/${a.id}/open-browser`, { method: 'POST' }); } });
      if (a.running) items.push({ sep: true }, { t: '停止', fn: async () => {
        if (state.demo) return toast(a.icon, a.name, '演示模式不可用');
        if (state.windows[a.id]) closeWindow(a.id);      // 停止服务时一并收起它的窗口
        const j = await (await fetch(`/api/apps/${a.id}/quit`, { method: 'POST' })).json();
        toast(a.icon, a.name, j.message || (j.ok ? '已停止' : j.error || '停止失败'), j.ok ? '⏹' : '⚠️');
        pollApps();
      } });
    } else {
      items.push({ t: '即将上线', dim: true });
    }
  }
  (opts.extra || []).forEach(it => items.push(it));
  m.innerHTML = items.map((it, i) => it.sep ? '<div class="ctx-sep"></div>'
    : `<div class="ctx-item${it.dim ? ' dim' : ''}" data-i="${i}">${it.t}</div>`).join('');
  m.classList.remove('hidden');
  const mw = m.offsetWidth, mh = m.offsetHeight;
  m.style.left = Math.max(8, Math.min(e.clientX, innerWidth - mw - 8)) + 'px';
  /* Dock 里的菜单一律向上弹（macOS 同款）：贴着屏幕底边会被 Dock 压住，短菜单还会溢出屏幕 */
  const anchorRect = opts.anchor === 'dock' ? $('#dock').getBoundingClientRect() : null;
  m.style.top = anchorRect
    ? Math.max(8, anchorRect.top - mh - 6) + 'px'
    : Math.max(8, Math.min(e.clientY, innerHeight - mh - 8)) + 'px';
  m.querySelectorAll('.ctx-item:not(.dim)').forEach(el =>
    el.addEventListener('click', () => {
      m.classList.add('hidden');
      opts.after?.();                      // 点了菜单项之后要做的事（如收起程序坞面板）
      items[+el.dataset.i].fn?.();
    }));
}
addEventListener('mousedown', e => {
  if (!e.target.closest('#context-menu')) $('#context-menu').classList.add('hidden');
});

function toast(icon, title, msg, iconOverride) {
  const t = document.createElement('div');
  t.className = 'toast';
  t.innerHTML = `<span class="toast-icon">${iconOverride || icon || '🔔'}</span>
    <div><div class="toast-title">${title}</div><div class="toast-msg">${msg}</div></div>`;
  $('#toast-layer').appendChild(t);
  setTimeout(() => { t.classList.add('out'); setTimeout(() => t.remove(), 320); }, 3200);
}

/* ============================================================
   小组件（只渲染接口数据）
   ============================================================ */
/* 只做转义与渲染，不做任何统计 / 日期比较（overdue、due_label 均由后端算好） */
const esc = s => String(s ?? '').replace(/[&<>"]/g, c => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;' }[c]));

/* 待办卡（2026-10-18 改版）：方形透明 + 每行左侧勾选环，点环即完成。
   结构只渲染接口数据；overdue / due_label 全由后端算好，前端不做日期比较。 */
async function renderTodoWidget() {
  const body = $('#todo-body');
  let d;
  try {
    d = await (await fetch('/api/widgets/todo', { cache: 'no-store' })).json();
    if (!d.ok) throw new Error(d.reason || '数据不可用');
  } catch {
    d = DEMO_TODO;
    $('#mb-demo').classList.remove('hidden'); state.demo = true;
  }
  const s = d.stats;
  const sub = $('#widget-todo .w-sub');
  if (sub) sub.textContent = `${s.open} 未完成`;
  const rows = d.recent || [];
  body.innerHTML = `
    <div class="td-list">
      ${rows.map(t => `
        <div class="td-row" data-tid="${t.id}">
          <button type="button" class="td-ck${t.priority === 'high' ? ' p-high' : ''}"
                  title="点击标记完成"></button>
          <span class="td-t" title="${esc(t.title)}">${esc(t.title)}</span>
          <span class="td-d${t.overdue ? ' over' : ''}">${esc(t.due_label)}</span>
        </div>`).join('')}
      ${rows.length ? '' : '<div class="w-note">全部完成了</div>'}
    </div>
    <div class="td-ft"><span>${s.open > rows.length
        ? '还有 ' + (s.open - rows.length) + ' 条'
        : esc(d.db || 'todo.db')}</span>
      <span class="src">更新于 ${esc(d.updated_at || '')}</span></div>`;
  $('#mb-updated').textContent = '待办更新于 ' + d.updated_at;
}

/* 点环 = 完成：勾上 → 该行淡出收起 → 回读一次把后面的任务补上来。
   写库仍只由待办服务（:58004）一家做，这里走主进程的转发口 /api/m/todo/*。 */
async function toggleTodoTask(btn) {
  const row = btn.closest('.td-row');
  if (!row || !row.dataset.tid || btn.dataset.busy) return;
  if (state.demo) return toast('✅', '待办事项', '演示模式下不能改数据', '⚠️');
  btn.dataset.busy = '1';
  btn.classList.add('go');
  try {
    const r = await fetch(`/api/m/todo/tasks/${row.dataset.tid}/toggle`, { method: 'POST' });
    if (!r.ok) {
      const j = await r.json().catch(() => ({}));
      throw new Error(j.msg || j.error || ('HTTP ' + r.status));
    }
    row.classList.add('done');
    setTimeout(renderTodoWidget, 520);      // 收起动画走完再回读
  } catch (err) {
    btn.classList.remove('go');
    toast('✅', '待办事项', '标记失败：' + err.message, '⚠️');
  } finally {
    delete btn.dataset.busy;
  }
}

/* ============================================================
   其余应用大卡片 —— 完全复用待办卡片的样式骨架：
   标题栏(.w-head) + 环形图(.todo-ring) + 数字(.todo-nums) + 明细(.tr-row)
   数字 / 百分比 / 状态色全部由 /api/widgets/apps 在后端算好。
   ============================================================ */
// 行首状态点：up=涨（红）/ down=跌（绿），A 股配色习惯，与 .tn.up/.tn.down 一致
const ROW_DOT = { ok: '#30d158', warn: '#ff9f0a', danger: '#ff453a', up: '#ff5a5a', down: '#2ecc71', off: 'rgba(255,255,255,.30)' };

function ringHtml(pct, label) {
  const C = 2 * Math.PI * 38;
  return `<div class="todo-ring">
    <svg width="92" height="92">
      <circle class="ring-bg" cx="46" cy="46" r="38"></circle>
      <circle class="ring-fg" cx="46" cy="46" r="38"
        stroke-dasharray="${C}" stroke-dashoffset="${C * (1 - pct / 100)}"></circle>
    </svg>
    <div class="ring-label"><b>${pct}%</b><span>${esc(label)}</span></div>
  </div>`;
}

/* 卡片内迷你曲线（健康卡的体重曲线、网络监控卡的延迟走势）。
   不画坐标轴：数值由表头「最新值 + 区间变化」承担，曲线只表达走势。
   viewBox 固定 293×68 —— 卡片 333 宽减去左右 padding 正好 293，1:1 不用拉伸。
   tight=true：卡片里**同时**还有明细行时（网络监控卡 4 个指标 + 曲线 + 3 行），
   100px 高的 svg 会把最后一行顶出 333px 见方的卡片 → 曲线按 viewBox 比例收到 68px。 */
function sparkHtml(s, tight) {
  const vals = (s.values || []).map(Number).filter(v => isFinite(v));
  if (vals.length < 2) return '';
  const W = 293, H = 68, pad = 4;
  const lo = Math.min(...vals), hi = Math.max(...vals);
  const span = Math.max(1e-6, hi - lo);
  const X = i => pad + (W - pad * 2) * i / (vals.length - 1);
  const Y = v => pad + (H - pad * 2) * (1 - (v - lo) / span);
  const line = vals.map((v, i) => `${i ? 'L' : 'M'}${X(i).toFixed(1)},${Y(v).toFixed(1)}`).join(' ');
  const area = `${line} L${X(vals.length - 1).toFixed(1)},${H} L${X(0).toFixed(1)},${H} Z`;
  const gid = 'sp' + Math.random().toString(36).slice(2, 8);
  const color = s.color || '#f2456a';
  const last = vals[vals.length - 1];
  const dlt = last - vals[0];
  const arrow = dlt > 0 ? '↑' : dlt < 0 ? '↓' : '·';
  const unit = s.unit ? ' ' + esc(s.unit) : '';
  return `<div class="spark${tight ? ' tight' : ''}">
    <div class="spark-head"><span>${esc(s.label || '曲线')}</span>
      <b>${last.toFixed(1)}${unit}<i>${arrow}${Math.abs(dlt).toFixed(1)}</i></b></div>
    <svg viewBox="0 0 ${W} ${H}" aria-hidden="true">
      <defs><linearGradient id="${gid}" x1="0" y1="0" x2="0" y2="1">
        <stop offset="0%" stop-color="${color}" stop-opacity=".30"/>
        <stop offset="100%" stop-color="${color}" stop-opacity="0"/>
      </linearGradient></defs>
      <path d="${area}" fill="url(#${gid})"/>
      <path d="${line}" fill="none" stroke="${color}" stroke-width="2"
            stroke-linecap="round" stroke-linejoin="round"/>
      <circle cx="${X(vals.length - 1).toFixed(1)}" cy="${Y(last).toFixed(1)}" r="2.8" fill="${color}"/>
    </svg>
  </div>`;
}

/* 月度盈亏柱状图（金融看板卡底部）：
   零轴双向、涨红跌绿，X 轴 YY-MM（最多标 6 个），左侧标 max/0/min 三个刻度。
   纯 SVG 手绘 —— 22 张卡片每 60s 重建，引 echarts 太重。 */
function columnChartHtml(col) {
  const pts = (col && col.points) || [];
  if (pts.length < 2) return '';
  const W = 300, H = 148, padL = 36, padR = 3, padT = 9, padB = 16;
  const iw = W - padL - padR, ih = H - padT - padB;
  const vs = pts.map(p => Number(p.v) || 0);
  const vmax = Math.max(0, ...vs), vmin = Math.min(0, ...vs);
  const range = (vmax - vmin) || 1;
  const Y = v => padT + (vmax - v) / range * ih;
  const slot = iw / pts.length;
  // 柱宽上限压到 16、槽宽占比 0.5（柱宽:间隙 ≈ 1:1，接近东财收益页的观感）
  const bw = Math.max(3, Math.min(16, slot * 0.5));
  const y0 = Y(0);
  // 紧凑刻度：1.2万 / -2.5万 / 8,943（万位以上用「万」，否则千分位）
  const fmt = v => {
    const a = Math.abs(v);
    if (a >= 10000) return (v / 10000).toFixed(a >= 100000 ? 0 : 1) + '万';
    return String(Math.round(v)).replace(/\B(?=(\d{3})+(?!\d))/g, ',');
  };
  const gridVals = [vmax, 0, vmin].filter((v, i, arr) => arr.indexOf(v) === i);
  const grid = gridVals.map(v => {
    const y = Y(v).toFixed(1);
    return `<line class="cgrid${v === 0 ? ' zero' : ''}" x1="${padL}" y1="${y}" x2="${W - padR}" y2="${y}"/>` +
      `<text class="clab" x="${padL - 5}" y="${(Number(y) + 3).toFixed(1)}" text-anchor="end">${esc(fmt(v))}</text>`;
  }).join('');
  // 槽位够宽就每根都标（7 天时全标），点多了再抽稀到 6 个
  const step = slot >= 30 ? 1 : Math.max(1, Math.ceil(pts.length / 6));
  const last = pts.length - 1;
  const bars = pts.map((p, i) => {
    const v = Number(p.v) || 0;
    const cx = padL + slot * (i + 0.5);
    const yv = Y(v);
    const top = Math.min(yv, y0);
    const hgt = Math.max(1.3, Math.abs(y0 - yv));
    // 标签从最后一根往前对齐 —— 保证「最新月份」一定有标签
    const showLbl = (last - i) % step === 0;
    // 末根柱子的标签要往左收一点，否则「11-06」会被 SVG 右边缘切掉（点数多时槽宽只有 ~12px）
    const lx = Math.min(W - padR - 15, Math.max(padL + 8, cx));
    const lbl = showLbl
      ? `<text class="cxlab" x="${lx.toFixed(1)}" y="${H - 3}" text-anchor="middle">${esc(p.l)}</text>` : '';
    const tip = `${p.l} ${v > 0 ? '+' : ''}${v.toLocaleString('en-US')}`;
    return `<rect class="cbar ${v >= 0 ? 'up' : 'down'}" x="${(cx - bw / 2).toFixed(1)}" ` +
      `y="${top.toFixed(1)}" width="${bw.toFixed(1)}" height="${hgt.toFixed(1)}" rx="1.5">` +
      `<title>${esc(tip)}</title></rect>${lbl}`;
  }).join('');
  return `<div class="col-chart"><svg viewBox="0 0 ${W} ${H}" preserveAspectRatio="xMidYMid meet">` +
    `${grid}${bars}</svg></div>`;
}

function appCardHtml(c) {
  const d = c.data || {};
  const head = `<div class="w-head">${winArt(c)}<span class="w-title">${esc(c.name)}</span>` +
               `<span class="w-sub">${esc(d.note || '')}</span>` +
               `<span class="w-more" title="更多">⋯</span></div>`;
  if (!d.ok) {
    return `<div class="widget card-app dim" data-id="${c.id}">
      ${head}<div class="w-note big">${esc(d.note || '暂无数据')}</div></div>`;
  }
  // 指标格：数字 + （可选）细进度条 + 标签。
  // pct 存在时在数字下方画一条（云控制台 KPI 单元格的画法）：系统大师卡的
  // 磁盘/内存/CPU 都带 pct；条的颜色走 bcls，与决定数字颜色的 cls 分开。
  const nums = (d.metrics || []).map(m => {
    const bar = (m.pct === undefined || m.pct === null) ? '' :
      `<span class="tn-bar ${m.bcls || ''}"><i style="width:${Math.max(2, Math.min(100, m.pct))}%"></i></span>`;
    return `<div class="tn ${m.cls || ''}"><b>${esc(m.v)}</b>${bar}<span>${esc(m.k)}</span></div>`;
  }).join('');
  // 既没有环形图也没有指标时整块跳过（热榜卡把榜单名放到右上角副标题，卡片里不再有指标区）
  const stats = d.ring
    ? `<div class="todo-stats">${ringHtml(d.ring.pct, d.ring.label)}<div class="todo-nums">${nums}</div></div>`
    : (nums ? `<div class="todo-stats full"><div class="todo-nums">${nums}</div></div>` : '');
  const barW = b => Math.max(2, Math.min(100, b.pct));
  // barsInline（系统大师）：进度条画进对应明细行内，按行序一一对应；
  // 行数/条数对不上就退回旧的「卡片最下面独立进度条区」，避免张冠李戴。
  // bars 里允许给 null —— 表示这一行不画条（系统大师的进程行就是这种：
  // 前面几行是磁盘使用率条，后面几行是进程，没有对应的百分比条）。
  const rawBars = d.bars || [];
  const inline = !!d.barsInline && rawBars.length === (d.rows || []).length && rawBars.length > 0;
  // rowsFill（热榜卡）：明细行均分卡片剩余高度，把内容铺满卡片底部
  const rowsCls = (inline || (!!d.rowsFill && !inline)) ? ' rows-inline' : '';
  const rows = (d.rows || []).map((r, i) => {
    const b = inline ? (rawBars[i] || null) : null;
    return `
    <div class="tr-row${b ? ' has-bar' : ''}${r.u ? ' has-link' : ''}"${r.u ? ` data-url="${esc(r.u)}"` : ''}>
      <span class="tr-dot" style="background:${ROW_DOT[r.s] || c.color || '#999'}"></span>
      <span class="tr-title" title="${esc(r.l)}">${esc(r.l)}</span>
      <span class="tr-due">${esc(r.r)}</span>
      ${b ? `<span class="tr-bar" title="${esc(r.l)} ${esc(b.k || '使用率')} ${b.pct}%">` +
             `<i style="width:${barW(b)}%"></i></span>` : ''}
    </div>`;
  }).join('');
  const bars = inline ? '' : rawBars.map(b => `
    <div class="pb" title="${esc(b.k)} ${b.pct}%">
      <span class="pb-t">${esc(b.k)}</span>
      <span class="pb-bar"><i style="width:${barW(b)}%"></i></span>
    </div>`).join('');
  // columns（金融看板）：月度盈亏柱状图，替代明细行
  const cols = d.columns && (d.columns.points || []).length >= 2 ? columnChartHtml(d.columns) : '';
  // spark（健康卡 / 网络监控卡）：卡片中段的小曲线，数据不足两个点就不画。
  // 卡片同时还有明细行时收窄曲线（.spark.tight），否则最后一行会被挤出卡片。
  const sparkRows = !cols && (d.rows || []).length > 0;
  const spark = d.spark && (d.spark.values || []).length >= 2 ? sparkHtml(d.spark, sparkRows) : '';
  return `
    <div class="widget card-app" data-id="${c.id}">
      ${head}${stats}
      ${spark}
      ${cols}
      ${!cols && rows ? `<div class="todo-recent${rowsCls}">${rows}</div>` : ''}
      ${bars ? `<div class="pb-sec">${bars}</div>` : ''}
    </div>`;
}

function bindCardClick(el) {
  el.addEventListener('click', (e) => {
    if (cardsEditing) return;
    const a = state.apps.find(x => x.id === el.dataset.id);
    if (a) onDockClick(a);
  });
}

/* 热榜卡片里的帖子行 → 浏览器新标签打开原文。
   必须走**捕获阶段** + stopPropagation：卡片自身挂着「点一下打开应用」的监听，
   冒泡阶段拦不住（点帖子会变成打开热榜应用）。行的 data-url 由后端 rows[].u 下发。 */
document.addEventListener('click', e => {
  const row = e.target.closest && e.target.closest('#widget-grid .tr-row[data-url]');
  if (!row) return;
  if (typeof cardsEditing !== 'undefined' && cardsEditing) return;
  e.stopPropagation();
  e.preventDefault();
  if (row.dataset.url) window.open(row.dataset.url, '_blank', 'noopener');
}, true);

/* ---------- 卡片整屏加载：骨架占位 + 失败自愈 ----------
   /api/widgets/apps 是一次性整体响应（31 张卡的数据在各自后端聚合，冷启动实测 ~3s；
   任一张卡的数据源卡住，整个响应就一直不回）。以前这里 fail-open 得太狠：fetch 失败 /
   后端 ok:false 时 cards 是空数组，代码照样把 .card-app 全 remove → 整屏只剩 HTML 里
   写死的待办卡和右侧快讯。2026-11-07 早上就踩到这个：重启主进程后首屏刷新失败，
   桌面**一直**只有待办 + 财经快讯。现在四件事：
     1) 首屏先铺骨架卡，别让人以为「工作台就这两张卡」；
     2) fetch 加 20s 硬截止（AbortController）—— 后端卡住也不会无限等；
     3) 失败/超时**保留现有卡片**，按 3s→6s→12s→24s→30s 退避重试（成功后清零）；
     4) 首屏就失败时留一张「点击重试」占位卡，给个明确的手动出口。 */
const CARDS_RETRY_MS = [3000, 6000, 12000, 24000, 30000];
let cardsBusy = false, cardsFailTries = 0, cardsFailTimer = null;

function cardsSkeleton(show) {
  const grid = $('#widget-grid');
  if (!grid) return;
  grid.querySelectorAll('.card-skel').forEach(el => el.remove());
  if (!show) return;
  for (let i = 0; i < 5; i++) {
    const el = document.createElement('div');
    el.className = 'card-skel';
    grid.appendChild(el);
  }
}

function cardsSkeletonError(grid) {
  const el = document.createElement('div');
  el.className = 'card-skel err';
  el.innerHTML = '<span>卡片加载失败 · 点此重试</span>';
  el.addEventListener('click', () => { cardsFailTries = 0; renderAppCards(); });
  grid.appendChild(el);
}

function scheduleCardsRetry() {
  if (cardsFailTimer || cardsFailTries >= CARDS_RETRY_MS.length) return;
  const wait = CARDS_RETRY_MS[cardsFailTries++];
  cardsFailTimer = setTimeout(() => { cardsFailTimer = null; renderAppCards(); }, wait);
}

async function renderAppCards() {
  const grid = $('#widget-grid');
  if (!grid) return;
  // 编辑模式下别重建 DOM，否则拖到一半会被 60 秒的定时刷新清掉
  if (cardsEditing) return;
  if (cardsBusy) return;                    // 60s 轮询和退避重试可能撞在一起
  cardsBusy = true;
  const firstLoad = !grid.querySelector('.card-app');
  if (firstLoad) cardsSkeleton(true);
  let cards = null;
  const ac = new AbortController();
  const tid = setTimeout(() => ac.abort(), 20000);
  try {
    const r = await fetch('/api/widgets/apps', { cache: 'no-store', signal: ac.signal });
    if (r.ok) {
      const j = await r.json();
      if (j && j.ok && Array.isArray(j.cards) && j.cards.length) cards = j.cards;
    }
  } catch { /* 断网 / 超时 / 中止 → 走失败分支，绝不清空已有卡片 */ }
  clearTimeout(tid);
  cardsBusy = false;
  cardsSkeleton(false);
  // 🔴 一条都没拿到（后端重启中 / 401 / 500 / 某张卡的数据源卡死）：不能 cards=[]
  //    直接往下走（那会把旧卡片全删空），也不要静默等到 60s 后的下一轮。
  if (!cards) {
    if (firstLoad) cardsSkeletonError(grid);
    scheduleCardsRetry();
    return;
  }
  cardsFailTries = 0;
  if (cardsFailTimer) { clearTimeout(cardsFailTimer); cardsFailTimer = null; }
  // 热榜卡自动轮播用的榜单池（后端随卡片数据一起下发）
  const hl = cards.find(c => c.id === 'hotlist');
  if (hl && hl.data && hl.data.rotate && hl.data.rotate.length) hotlistRotatePool = hl.data.rotate;
  // 移除旧的卡片（保留待办 widget），再按后端数据重建
  grid.querySelectorAll('.card-app').forEach(el => el.remove());
  const frag = document.createElement('div');
  frag.innerHTML = cards.filter(c => c.id !== 'todo').map(appCardHtml).join('');
  [...frag.children].forEach(el => {
    grid.appendChild(el);
    bindCardClick(el);
    // 重建会把热榜卡还原成「综合」；轮播到过别的榜单时补一次局部刷新
    if (el.dataset.id === 'hotlist') applyHotlistPref(el);
  });
  deskApplyFilter();
  applyCardLayout();
  alignDeskHead();   // 卡片重建后列宽可能变了，顶栏跟着重新对齐一次
}

/* ---------- 热榜卡片：按固定间隔自动轮播其他榜单（只重刷这一张卡，不动整屏） ---------- */
const HOTLIST_SRC_KEY = 'wb_hotlist_src';
const HOTLIST_ROTATE_MS = 20 * 1000;      // 换榜间隔
let hotlistRotatePool = ['__all__'];      // 轮播池：综合 + 常用源（由后端下发）
let hotlistRotateTimer = null;

function hotlistPref() {
  try { return localStorage.getItem(HOTLIST_SRC_KEY) || ''; } catch (e) { return ''; }
}

function cardMetaFor(id) {
  const a = state.apps.find(x => x.id === id) || {};
  return { id: id, name: a.name || id, icon: a.icon, color: a.color };
}

async function switchHotlistSource(el, src) {
  if (!el || !el.isConnected || el.dataset.busy === '1') return;
  el.dataset.busy = '1';
  el.classList.add('busy');
  let fresh = null;
  try {
    const url = '/api/widgets/hotlist?source=' + encodeURIComponent(src);
    const j = await (await fetch(url, { cache: 'no-store' })).json();
    if (j && j.ok && j.data) {
      uiPrefSet(HOTLIST_SRC_KEY, src);
      const tmp = document.createElement('div');
      tmp.innerHTML = appCardHtml(Object.assign(cardMetaFor('hotlist'), { data: j.data }));
      fresh = tmp.firstElementChild;
    }
  } catch (e) { /* 失败就保持原样，不动卡片 */ }
  if (fresh) {
    el.replaceWith(fresh);
    bindCardClick(fresh);
    applyCardLayout();
  } else {
    el.classList.remove('busy');
    el.dataset.busy = '';
  }
}

/* 卡片重建（60s 整屏刷新）后会把热榜卡还原成「综合」，补一次局部刷新拉回当前榜单 */
function applyHotlistPref(el) {
  const src = hotlistPref();
  if (!src || src === '__all__') return;      // 服务端默认就是「综合」，不必多打一次
  switchHotlistSource(el, src);
}

function startHotlistRotation() {
  if (hotlistRotateTimer) return;
  hotlistRotateTimer = setInterval(rotateHotlistCard, HOTLIST_ROTATE_MS);
}

function rotateHotlistCard() {
  if (cardsEditing) return;
  const el = $('#widget-grid .card-app[data-id="hotlist"]');
  if (!el || el.dataset.busy === '1') return;      // 正在拉数据/编辑排序就跳过本轮
  const pool = hotlistRotatePool.length ? hotlistRotatePool : ['__all__'];
  if (pool.length < 2) return;
  const next = pool[(pool.indexOf(hotlistPref() || '__all__') + 1) % pool.length];
  switchHotlistSource(el, next);
}

/* ============================================================
   桌面卡片的长按编辑：拖动排序 + 隐藏/恢复
   排序/隐藏只存浏览器 localStorage
   ============================================================ */
const CARD_ORDER_KEY = 'wb_card_order';
const CARD_HIDDEN_KEY = 'wb_card_hidden';
let cardsEditing = false;
let cardDragEl = null;
let cardPressTimer = null;

function readCardPref(key) {
  try {
    const v = JSON.parse(localStorage.getItem(key) || '[]');
    return Array.isArray(v) ? v.filter(x => typeof x === 'string') : [];
  } catch { return []; }
}
function writeCardPref(key, list) {
  // 排序/隐藏也走后端落盘：换入口打开桌面卡片顺序、隐藏项都一致
  uiPrefSet(key, JSON.stringify(list));
}
function cardIdOf(el) {
  return el.dataset.id || (el.id === 'widget-todo' ? 'todo' : '');
}
function cardEls() {
  const grid = $('#widget-grid');
  return grid ? [...grid.querySelectorAll('.widget')] : [];
}

function applyCardLayout() {
  const grid = $('#widget-grid');
  if (!grid) return;
  const hidden = readCardPref(CARD_HIDDEN_KEY);
  const order = readCardPref(CARD_ORDER_KEY);
  const els = cardEls();
  els.forEach((el, i) => {
    const id = cardIdOf(el);
    el.classList.toggle('card-off', hidden.includes(id));
    // 没记过顺序的（比如新加的应用）排在已记录的后面，保持后端给的相对次序
    const at = order.indexOf(id);
    el.dataset.rank = String(at < 0 ? 1000 + i : at);
  });
  els.slice()
     .sort((a, b) => Number(a.dataset.rank) - Number(b.dataset.rank))
     .forEach(el => grid.appendChild(el));
  if (cardsEditing) decorateCardsForEdit();
  updateCardEditBar();
}

function persistCardOrder() {
  writeCardPref(CARD_ORDER_KEY, cardEls().map(cardIdOf).filter(Boolean));
}
function toggleCardHidden(el) {
  const id = cardIdOf(el);
  if (!id) return;
  const hidden = readCardPref(CARD_HIDDEN_KEY);
  writeCardPref(CARD_HIDDEN_KEY, hidden.includes(id) ? hidden.filter(x => x !== id) : hidden.concat(id));
  applyCardLayout();
}

function decorateCardsForEdit() {
  cardEls().forEach(el => {
    el.draggable = true;
    let badge = el.querySelector('.card-del');
    if (!badge) {
      badge = document.createElement('button');
      badge.className = 'card-del';
      badge.type = 'button';
      el.appendChild(badge);
    }
    const off = el.classList.contains('card-off');
    badge.textContent = off ? '＋' : '×';
    badge.title = off ? '恢复这张卡片' : '从桌面隐藏这张卡片';
  });
}

function enterCardEdit() {
  if (cardsEditing) return;
  cardsEditing = true;
  document.body.classList.add('cards-editing');
  deskApplyFilter();          // 编辑模式显示全部分类下的卡片
  decorateCardsForEdit();
  updateCardEditBar();
}
function exitCardEdit() {
  if (!cardsEditing) return;
  cardsEditing = false;
  document.body.classList.remove('cards-editing');
  cardEls().forEach(el => {
    el.draggable = false;
    const badge = el.querySelector('.card-del');
    if (badge) badge.remove();
  });
  updateCardEditBar();
  renderAppCards();
}

function updateCardEditBar() {
  let bar = $('#card-edit-bar');
  if (!cardsEditing) { if (bar) bar.remove(); return; }
  if (!bar) {
    bar = document.createElement('div');
    bar.id = 'card-edit-bar';
    bar.innerHTML = `<span class="ceb-tip">拖动排序 · 点角标隐藏/恢复</span>
      <button type="button" class="ceb-btn" data-act="reset">恢复默认</button>
      <button type="button" class="ceb-btn primary" data-act="done">完成</button>`;
    bar.addEventListener('click', ev => {
      const act = (ev.target.closest('.ceb-btn') || {}).dataset?.act;
      if (act === 'done') exitCardEdit();
      if (act === 'reset') {
        writeCardPref(CARD_ORDER_KEY, []);
        writeCardPref(CARD_HIDDEN_KEY, []);
        cardsEditing = false;
        document.body.classList.remove('cards-editing');
        renderAppCards();
        updateCardEditBar();
      }
    });
    document.body.appendChild(bar);
  }
  const off = cardEls().filter(el => el.classList.contains('card-off')).length;
  bar.querySelector('.ceb-tip').textContent =
    off ? `拖动排序 · 点角标隐藏/恢复 · 已隐藏 ${off} 张` : '拖动排序 · 点角标隐藏/恢复';
}

function bindCardEditing() {
  const grid = $('#widget-grid');
  if (!grid) return;

  // 长按 520ms 进入编辑；手指/鼠标移动超过 8px 视为拖页面，不算长按
  grid.addEventListener('pointerdown', ev => {
    if (cardsEditing || ev.button !== 0) return;
    const el = ev.target.closest('.widget');
    if (!el) return;
    const x0 = ev.clientX, y0 = ev.clientY;
    const cancel = e2 => {
      if (e2 && e2.type === 'pointermove' &&
          Math.abs(e2.clientX - x0) < 8 && Math.abs(e2.clientY - y0) < 8) return;
      clearTimeout(cardPressTimer);
      window.removeEventListener('pointerup', cancel);
      window.removeEventListener('pointermove', cancel);
    };
    window.addEventListener('pointerup', cancel);
    window.addEventListener('pointermove', cancel);
    cardPressTimer = setTimeout(() => { cancel(); enterCardEdit(); }, 520);
  });

  // 编辑模式下卡片不再是「打开应用」的按钮：capture 阶段就把点击吃掉
  grid.addEventListener('click', ev => {
    if (!cardsEditing) return;
    ev.preventDefault();
    ev.stopPropagation();
    const badge = ev.target.closest('.card-del');
    if (badge) toggleCardHidden(badge.closest('.widget'));
  }, true);

  grid.addEventListener('dragstart', ev => {
    if (!cardsEditing) { ev.preventDefault(); return; }
    const el = ev.target.closest('.widget');
    if (!el) return;
    cardDragEl = el;
    el.classList.add('card-dragging');
    ev.dataTransfer.effectAllowed = 'move';
    ev.dataTransfer.setData('text/plain', cardIdOf(el));
  });
  grid.addEventListener('dragover', ev => {
    if (!cardsEditing || !cardDragEl) return;
    ev.preventDefault();
    const over = ev.target.closest('.widget');
    if (!over || over === cardDragEl) return;
    const rect = over.getBoundingClientRect();
    const after = (ev.clientX - rect.left) > rect.width / 2;
    grid.insertBefore(cardDragEl, after ? over.nextSibling : over);
  });
  grid.addEventListener('drop', ev => { if (cardsEditing) ev.preventDefault(); });
  grid.addEventListener('dragend', () => {
    if (cardDragEl) cardDragEl.classList.remove('card-dragging');
    cardDragEl = null;
    persistCardOrder();
  });

  // 点桌面空白处 / Esc 退出编辑
  const desktop = $('#desktop');
  if (desktop) {
    desktop.addEventListener('click', ev => {
      if (cardsEditing && !ev.target.closest('.widget') && !ev.target.closest('#card-edit-bar')) exitCardEdit();
    });
  }
  window.addEventListener('keydown', ev => { if (ev.key === 'Escape') exitCardEdit(); });
}

/* 菜单栏时钟 + 桌面大时钟（本机 UI 元素，非业务数据） */
function tickClock() {
  const d = new Date();
  const hh = String(d.getHours()).padStart(2, '0'), mm = String(d.getMinutes()).padStart(2, '0');
  $('#mb-time').textContent = `${hh}:${mm}`;
  const wd = ['日', '一', '二', '三', '四', '五', '六'][d.getDay()];
  $('#mb-date').textContent = `${d.getMonth() + 1}月${d.getDate()}日 周${wd}`;
  const ck = $('#desk-clock'), dt = $('#desk-date');
  if (ck) ck.textContent = `${hh}:${mm}`;
  if (dt) {
    const h = d.getHours();
    dt.textContent = `${h < 6 ? '凌晨' : h < 12 ? '上午' : h < 14 ? '中午' : h < 18 ? '下午' : '晚上'} ${d.getMonth() + 1}月${d.getDate()}日 周${wd}`;
  }
}

/* ---------------- 桌面弹层（日历 / 7 天天气）----------------
   两个弹层都挂到 body 上用 fixed 定位：桌面本身是 #desktop 这个 overflow 容器里的内容，
   塞进去会被裁掉、也会被卡片层的 z-index 干扰。打开时按锚点 rect 算位置，
   窗口一变就关掉（比跟着重算省事，且不会出现弹层飘在半空）。 */
let deskPop = null;   // { el, anchor }

function closeDeskPop() {
  if (!deskPop) return;
  const { el, anchor } = deskPop;
  deskPop = null;
  el.remove();
  if (anchor) anchor.classList.remove('pop-on');
}

function placeDeskPop(el, anchor) {
  const r = anchor.getBoundingClientRect();
  const w = el.offsetWidth, h = el.offsetHeight, gap = 14;
  let left = r.left + r.width / 2 - w / 2;
  left = Math.max(12, Math.min(left, window.innerWidth - w - 12));
  let top = r.bottom + gap;
  if (top + h > window.innerHeight - 12) top = Math.max(12, r.top - h - gap);  // 下面放不下就翻到上面
  el.style.left = Math.round(left) + 'px';
  el.style.top = Math.round(top) + 'px';
}

/* 点同一个锚点 = 收起；换锚点 = 换成新的那个弹层 */
function openDeskPop(anchor, cls) {
  const same = deskPop && deskPop.anchor === anchor;
  closeDeskPop();
  if (same) return null;
  const el = document.createElement('div');
  el.className = 'desk-pop ' + (cls || '');
  document.body.appendChild(el);
  deskPop = { el, anchor };
  if (anchor) anchor.classList.add('pop-on');
  return el;
}

/* ---- 悬浮大时钟 → 当月日历 + 当天待办 ----
   日期纯本地算（不臆造农历/节假日）；待办走 /api/widgets/todo/month（只读 todo.db），
   勾选走 /api/widgets/todo/toggle/<id>，由主进程转给待办子应用去写库。 */
let calView = null;          // { y, m }，m 从 0 开始
let calSel = '';             // 选中日 'YYYY-MM-DD'
let calTasks = {};           // 'YYYY-MM-DD' → [任务]（只存当前月）
let calEvents = {};          // 'YYYY-MM-DD' → [考试节点]（国考/京考时间线）
let calMonthEvents = [];     // 只精确到「月」的节点（如「2027 年 1 月出成绩」）
let calCd = { exams: [], deadlines: [] };   // 倒计时
const calLoaded = {};        // 'YYYY-M' → 已拉过
let calSeq = 0;              // 防止慢请求回来覆盖新月份
let calOpenTimer = null;
let hoverPopTimer = null;    // 日历 / 天气两个悬浮弹层共用一个收起定时器

function hoverPopCloseLater(ms) {
  clearTimeout(hoverPopTimer);
  hoverPopTimer = setTimeout(() => { if (deskPop) closeDeskPop(); }, ms || 220);
}

function escHtml(s) {
  return String(s == null ? '' : s).replace(/[&<>"']/g,
    ch => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[ch]));
}

function isoWeekOf(d) {
  const t = new Date(Date.UTC(d.getFullYear(), d.getMonth(), d.getDate()));
  const day = t.getUTCDay() || 7;
  t.setUTCDate(t.getUTCDate() + 4 - day);
  const y0 = Date.UTC(t.getUTCFullYear(), 0, 1);
  return Math.ceil(((t - y0) / 86400000 + 1) / 7);
}

function calIso(y, m, d) {            // m 从 0 开始
  return `${y}-${String(m + 1).padStart(2, '0')}-${String(d).padStart(2, '0')}`;
}
function calCur() {
  const t = new Date();
  return calView || { y: t.getFullYear(), m: t.getMonth() };
}

async function loadCalTasks(force) {
  const c = calCur(), key = `${c.y}-${c.m + 1}`;
  if (!force && calLoaded[key]) return;
  const seq = ++calSeq;
  try {
    const j = await (await fetch(`/api/widgets/calendar/month?y=${c.y}&m=${c.m + 1}`, { cache: 'no-store' })).json();
    if (seq !== calSeq) return;                  // 期间又翻月了，这份丢掉
    if (j && j.ok) {
      calTasks = j.days || {};
      calEvents = j.events || {};
      calMonthEvents = j.month_events || [];
      if (j.countdowns) calCd = j.countdowns;
      calLoaded[key] = true;
    }
  } catch (e) { /* 待办服务没起：日历照常，只是没有待办标记 */ }
}

/* ---- 考试节点：一天可能同时压着「报名进行中 + 资格审查」，颜色只取最重的那条 ---- */
const CAL_TONE = { exam: 4, deadline: 3, start: 2, mid: 1 };

function calEvTone(evs) {
  let best = '', rank = 0;
  (evs || []).forEach(e => {
    const t = e.is_exam_day ? 'exam' : (e.is_deadline ? 'deadline' : (e.phase === 'mid' ? 'mid' : 'start'));
    if ((CAL_TONE[t] || 0) > rank) { rank = CAL_TONE[t] || 0; best = t; }
  });
  return best;
}

function calEvTime(e) {
  if (!e) return '';
  // 跨天节点的每一天都带同一条 event（date 是当天的日期）：结尾那天只写截止时刻，
  // 开头那天写「09:00 起 · 至 11-18」，中间的天写「至 xx」。
  // 直接拼 time–end_time 会让人以为 11-18 那天 09:00 才开始报名。
  const end = e.end_date && e.end_date !== e.date ? e.end_date.slice(5) : '';
  if (e.phase === 'end') return e.end_time || e.time || '';
  if (e.phase === 'start') return (e.time ? e.time + ' 起' : '') + (end ? ' · 至 ' + end : '');
  if (e.phase === 'mid') return end ? '至 ' + end : (e.time || '');
  if (e.time && e.end_time) return `${e.time}–${e.end_time}`;
  return e.time || (end ? '至 ' + end : '');
}

function calEvPhase(e) {
  return e.phase === 'start' ? '开始' : e.phase === 'end' ? '截止'
    : e.phase === 'mid' ? '进行中' : '';
}

/* 顶部倒计时：笔试天数 + 10 天内要办掉的死线（报名/缴费/准考证） */
function calCountdownHTML() {
  const ex = (calCd && calCd.exams) || [];
  const dl = (calCd && calCd.deadlines) || [];
  if (!ex.length && !dl.length) return '';
  const chips = ex.map(e => `<span class="cal-cd-ex" title="${escHtml(e.exam_short)}笔试 ${escHtml(e.date_text)}${e.sub ? ' · ' + escHtml(e.sub) : ''}">
      <i>${escHtml(e.label)}</i>${e.days === 0 ? '<b class="hot">今天</b>' : `还有 <b>${e.days}</b> 天`}
      <em>${escHtml(e.date_text)}</em></span>`).join('');
  const rows = dl.map(e => `<span class="cal-cd-dl${e.days <= 2 ? ' hot' : ''}${e.state === 'open' ? ' on' : ''}">
      ${escHtml(e.exam_short)}${escHtml(e.kind_label)} ${e.days === 0 ? '今天截止' : `剩 ${e.days} 天`}${e.time ? ' · ' + escHtml(e.time) : ''}</span>`).join('');
  return `<div class="cal-cd">${chips}${rows ? `<div class="cal-cd-row">${rows}</div>` : ''}</div>`;
}

/* 桌面日期下面那一行：距国考 / 京考笔试还有几天。
   数据同样来自公考助手的时间线（/api/widgets/exam/countdown 只读 schedules.json）。 */
async function loadExamCountdown() {
  const el = $('#desk-countdown');
  if (!el) return;
  let j = null;
  try {
    j = await (await fetch('/api/widgets/exam/countdown', { cache: 'no-store' })).json();
  } catch (e) { return; }
  const ex = (j && j.ok && j.exams) || [];
  if (!ex.length) { el.classList.add('hidden'); el.innerHTML = ''; return; }
  el.classList.remove('hidden');
  el.innerHTML = ex.map(e => `<span class="dcd-i"><i>${escHtml(e.label)}</i>${
    e.days === 0 ? '<b class="hot">今天</b>' : `<b>${e.days}</b>天`}</span>`).join('<span class="dcd-sep">·</span>');
}

/* 选中那天的待办清单（勾选框直接改任务状态）+ 那天的考试节点 */
function calDayHTML() {
  if (!calSel) return '<div class="cal-day"><div class="cal-empty">点上面的日期，看那天的待办</div></div>';
  const dt = new Date(calSel + 'T00:00:00');
  const label = `${dt.getMonth() + 1} 月 ${dt.getDate()} 日 周${WX_DOW[dt.getDay()]}`;
  const list = calTasks[calSel] || [];
  const evs = calEvents[calSel] || [];
  const openN = list.filter(x => !x.done).length;
  const nTxt = list.length ? (openN ? `${openN} 项未完成` : '全部完成')
    : (evs.length ? '只有考试节点' : '无待办');
  const rows = list.map(t => `<label class="cal-task${t.done ? ' done' : ''}" data-tid="${t.id}">
      <input type="checkbox"${t.done ? ' checked' : ''}>
      <span class="cal-task-t">${escHtml(t.title)}</span>
      ${t.priority === 'high' ? '<i class="cal-task-p">高</i>' : ''}
    </label>`).join('');
  const evRows = evs.map(e => `<div class="cal-ev-row${e.is_exam_day ? ' exam' : ''}${e.is_deadline ? ' dl' : ''}"
      title="${escHtml(e.note || e.title)}">
      <span class="cal-ev-badge">${escHtml(e.exam_short.replace(/^2027 /, ''))}${escHtml(e.kind_label)}</span>
      <span class="cal-ev-t">${escHtml(e.title)}</span>
      <span class="cal-ev-x">${escHtml(calEvTime(e))}</span>
      ${calEvPhase(e) ? `<em>${calEvPhase(e)}</em>` : ''}
    </div>`).join('');
  return `<div class="cal-day">
      <div class="cal-day-head"><span>${label}</span>
        <span class="cal-day-n${openN ? ' hot' : ''}">${nTxt}</span></div>
      ${evRows ? `<div class="cal-evs">${evRows}</div>` : ''}
      ${rows ? `<div class="cal-tasks">${rows}</div>` : (evs.length ? '' : '<div class="cal-empty">这天没有安排待办</div>')}
    </div>`;
}

/* 右侧时间线：本月有待办或考试节点的日期按时间顺序排成一条竖线，
   完成项划掉、逾期日标红、考试节点单独用红/橙底色标出来。 */
function calTimelineHTML() {
  const today = new Date();
  const todayIso = calIso(today.getFullYear(), today.getMonth(), today.getDate());
  // 「进行中」的跨天节点每天都有一条，时间线里只留开始/截止/考试当天，不然一条报名能刷 7 行
  const evShown = evs => (evs || []).filter(e => e.phase !== 'mid');
  const keys = Array.from(new Set(
    Object.keys(calTasks).filter(k => (calTasks[k] || []).length)
      .concat(Object.keys(calEvents).filter(k => evShown(calEvents[k]).length))
  )).sort();
  const total = keys.reduce((n, k) => n + (calTasks[k] || []).length, 0);
  const evTotal = keys.reduce((n, k) => n + evShown(calEvents[k]).length, 0);
  if (!keys.length) {
    return `<div class="cal-tl">
        <div class="cal-tl-hd"><span>时间线</span></div>
        <div class="cal-tl-empty">本月没有安排待办</div>
      </div>`;
  }
  const days = keys.map(iso => {
    const dt = new Date(iso + 'T00:00:00');
    const list = calTasks[iso] || [];
    const evs = calEvents[iso] || [];
    const openN = list.filter(t => !t.done).length;
    const cls = ['cal-tl-day'];
    if (iso === todayIso) cls.push('today');
    if (iso === calSel) cls.push('sel');
    if (iso < todayIso && openN) cls.push('overdue');
    if (calEvTone(evs) === 'exam') cls.push('exam');
    const evItems = evShown(evs).map(e => `<div class="cal-tl-item ev${e.is_exam_day ? ' exam' : ''}">
        <span class="cal-tl-t">${escHtml(e.exam_short.replace(/^2027 /, ''))}${escHtml(e.kind_label)} · ${escHtml(e.title)}</span>
        ${e.phase === 'mid' ? '<i class="cal-tl-p">进行中</i>' : ''}
      </div>`).join('');
    const items = list.map(t => `<div class="cal-tl-item${t.done ? ' done' : ''}">
        <span class="cal-tl-t">${escHtml(t.title)}</span>
        ${t.priority === 'high' && !t.done ? '<i class="cal-tl-p">高</i>' : ''}
      </div>`).join('');
    return `<div class="${cls.join(' ')}" data-iso="${iso}">
        <div class="cal-tl-date"><b>${dt.getMonth() + 1}/${dt.getDate()}</b><i>周${WX_DOW[dt.getDay()]}</i></div>
        ${evItems}${items}
      </div>`;
  }).join('');
  return `<div class="cal-tl">
      <div class="cal-tl-hd"><span>时间线</span><span class="cal-tl-n">待办 ${total} · 节点 ${evTotal}</span></div>
      <div class="cal-tl-list">${days}</div>
    </div>`;
}

function calRenderHTML() {
  const today = new Date();
  const cur = calCur();
  const todayIso = calIso(today.getFullYear(), today.getMonth(), today.getDate());
  const startIdx = (new Date(cur.y, cur.m, 1).getDay() + 6) % 7;   // 周一起始
  const total = new Date(cur.y, cur.m + 1, 0).getDate();
  const prevTotal = new Date(cur.y, cur.m, 0).getDate();
  const cells = [];
  for (let i = startIdx - 1; i >= 0; i--) cells.push({ d: prevTotal - i, out: true });
  for (let d = 1; d <= total; d++) cells.push({ d, out: false });
  for (let d = 1; cells.length % 7; d++) cells.push({ d, out: true });

  const body = cells.map((c, i) => {
    const we = (i % 7) >= 5 ? ' we' : '';
    if (c.out) return `<span class="cal-d out${we}">${c.d}</span>`;
    const iso = calIso(cur.y, cur.m, c.d);
    const list = calTasks[iso] || [];
    const evs = calEvents[iso] || [];
    const openN = list.filter(x => !x.done).length;
    const dot = list.length ? `<i class="cal-dot${openN ? '' : ' all-done'}"></i>` : '';
    const tone = calEvTone(evs);
    const bar = tone ? `<i class="cal-ev ${tone}"></i>` : '';
    const tip = [evs.length ? evs.map(e => `${e.exam_short.replace(/^2027 /, '')}${e.kind_label}：${e.title}`).join('\n') : '',
      list.length ? `${list.length} 项待办` : ''].filter(Boolean).join('\n');
    return `<span class="cal-d${iso === todayIso ? ' today' : ''}${we}${iso === calSel ? ' sel' : ''}${tone ? ' has-ev ev-' + tone : ''}"
      data-iso="${iso}" title="${escHtml(tip)}">${c.d}${dot}${bar}</span>`;
  }).join('');

  const dow = ['一', '二', '三', '四', '五', '六', '日']
    .map(w => `<span>${w}</span>`).join('');
  const restDays = Math.round((Date.UTC(today.getFullYear() + 1, 0, 1)
    - Date.UTC(today.getFullYear(), today.getMonth(), today.getDate())) / 86400000);

  return `<div class="pop-head">
      <span class="pop-title">${cur.y} 年 ${cur.m + 1} 月</span>
      <span class="pop-acts">
        <button class="pop-btn" data-cal="prev" title="上个月">‹</button>
        <button class="pop-btn" data-cal="today" title="回到今天">今天</button>
        <button class="pop-btn" data-cal="next" title="下个月">›</button>
      </span>
    </div>
    ${calCountdownHTML()}
    <div class="cal-body">
      <div class="cal-main">
        <div class="cal-dow">${dow}</div>
        <div class="cal-grid">${body}</div>
        ${monthEvHTML()}
        ${calDayHTML()}
      </div>
      ${calTimelineHTML()}
    </div>
    <div class="pop-foot">本周第 ${isoWeekOf(today)} 周 · 今年还剩 ${restDays} 天</div>`;
}

/* 只精确到「月」的节点（比如「2027 年 1 月出成绩」）：不进格子，放在月份下面提一句 */
function monthEvHTML() {
  if (!calMonthEvents.length) return '';
  const cur = calCur();
  const rows = calMonthEvents.filter(e => String(e.date || '').startsWith(
    `${cur.y}-${String(cur.m + 1).padStart(2, '0')}`));
  if (!rows.length) return '';
  return `<div class="cal-mo">${rows.map(e => `<span class="cal-mo-i">
      ${escHtml(e.exam_short.replace(/^2027 /, ''))}${escHtml(e.kind_label)} · ${escHtml(e.title)}
      <em>具体日期待公告</em></span>`).join('')}</div>`;
}

function calPopOpen() {
  const box = $('#desk-clock-box');
  if (!box) return;
  if (deskPop && deskPop.anchor === box) return;      // 已经开着
  const el = openDeskPop(box, 'pop-cal');
  if (!el) return;
  calView = null;
  calTasks = {};
  const t = new Date();
  calSel = calIso(t.getFullYear(), t.getMonth(), t.getDate());

  el.addEventListener('mouseenter', () => clearTimeout(hoverPopTimer));
  el.addEventListener('mouseleave', () => hoverPopCloseLater());
  const paint = () => {
    const tl = el.querySelector('.cal-tl-list');
    const st = tl ? tl.scrollTop : 0;                 // 时间线重渲染后保持滚动位置
    el.innerHTML = calRenderHTML();
    const tl2 = el.querySelector('.cal-tl-list');
    if (tl2) tl2.scrollTop = st;
    placeDeskPop(el, box);                            // 清单长短会改高度，每次都要重摆
  };

  // 事件委托挂在弹层容器上 —— 每次重渲染 innerHTML 不会丢监听
  el.addEventListener('click', ev => {
    const btn = ev.target.closest('[data-cal]');
    if (btn) {
      const k = btn.dataset.cal, base = calCur(), now = new Date();
      if (k === 'today') {
        calView = null;
        calSel = calIso(now.getFullYear(), now.getMonth(), now.getDate());
      } else {
        const d = new Date(base.y, base.m + (k === 'next' ? 1 : -1), 1);
        calView = { y: d.getFullYear(), m: d.getMonth() };
        calSel = (d.getFullYear() === now.getFullYear() && d.getMonth() === now.getMonth())
          ? calIso(now.getFullYear(), now.getMonth(), now.getDate()) : '';
      }
      calTasks = {};
      paint();
      loadCalTasks().then(() => { if (deskPop && deskPop.el === el) paint(); });
      return;
    }
    const cell = ev.target.closest('.cal-d[data-iso], .cal-tl-day[data-iso]');
    if (cell) { calSel = cell.dataset.iso; paint(); }
  });

  el.addEventListener('change', async ev => {
    const cb = ev.target.closest('.cal-task input');
    if (!cb) return;
    const row = cb.closest('.cal-task');
    const tid = row && row.dataset.tid;
    if (!tid) return;
    cb.disabled = true;
    try {
      const j = await (await fetch('/api/widgets/todo/toggle/' + tid, { method: 'POST' })).json();
      if (!j.ok) toast('⚠️', '没勾上', j.error || '待办应用没响应');
    } catch (e) {
      toast('⚠️', '没勾上', '工作台服务不可达');
    }
    await loadCalTasks(true);
    if (deskPop && deskPop.el === el) paint();
  });

  paint();
  loadCalTasks().then(() => { if (deskPop && deskPop.el === el) paint(); });
}

function bindDeskPopDismiss() {
  document.addEventListener('mousedown', ev => {
    if (!deskPop) return;
    if (ev.target.closest('.desk-pop') || ev.target.closest('#desk-clock-box')) return;
    closeDeskPop();
  });
  document.addEventListener('keydown', ev => { if (ev.key === 'Escape') closeDeskPop(); });
  window.addEventListener('resize', closeDeskPop);
}

/* 时钟 + 日期整块悬浮出日历。
   注意时钟盒里还套着天气胶囊：鼠标直接进到胶囊上时不能先去开日历（会闪一下再被换掉），
   所以延迟 90ms 再开，期间进了天气就取消。 */
function bindDeskCalendar() {
  const box = $('#desk-clock-box');
  if (!box) return;
  box.classList.add('desk-hoverable');
  box.addEventListener('mouseenter', ev => {
    const w = $('#desk-weather');
    if (w && !w.classList.contains('hidden')) {
      const b = w.getBoundingClientRect();
      if (ev.clientX >= b.left && ev.clientX <= b.right && ev.clientY >= b.top && ev.clientY <= b.bottom) return;
    }
    clearTimeout(calOpenTimer);
    calOpenTimer = setTimeout(calPopOpen, 90);
  });
  box.addEventListener('mouseleave', () => {
    clearTimeout(calOpenTimer);
    hoverPopCloseLater();
  });
  bindDeskPopDismiss();
}

/* ---------------- 桌面头部：分类 tab + 应用搜索 ---------------- */
const DESK_TAB_KEY = 'wb_desk_tab';
const DESK_TABS = [
  { id: 'all',  name: '全部' },
  { id: 'fin',  name: '金融', ids: ['finacal', 'tsp', 'assets'] },
  { id: 'news', name: '资讯', ids: ['hotlist', 'news'] },
  { id: 'work', name: '效率', ids: ['todo', 'media', 'feishu', 'accounts', 'password', 'bookmarks', 'launcher'] },
  { id: 'life', name: '生活', ids: ['health', 'weather', 'housing', 'career', 'gongkao', 'diskmaster'] },
];

function deskTab() {
  try {
    const v = localStorage.getItem(DESK_TAB_KEY);
    if (v && DESK_TABS.some(t => t.id === v)) return v;
  } catch { /* 隐私模式忽略 */ }
  return 'all';
}

function renderDeskTabs() {
  const wrap = $('#desk-tabs');
  if (!wrap) return;
  const cur = deskTab();
  wrap.innerHTML = DESK_TABS.map(t =>
    `<div class="desk-tab${t.id === cur ? ' on' : ''}" data-tab="${t.id}">${t.name}</div>`).join('');
  wrap.querySelectorAll('.desk-tab').forEach(el => el.addEventListener('click', () => {
    uiPrefSet(DESK_TAB_KEY, el.dataset.tab);
    renderDeskTabs();
    deskApplyFilter();
  }));
}

/* 按当前 tab 显示/隐藏卡片；编辑模式下全部显示（便于拖动和恢复） */
function deskApplyFilter() {
  const grid = $('#widget-grid');
  if (!grid) return;
  const def = DESK_TABS.find(t => t.id === deskTab());
  const ids = def && def.ids;
  cardEls().forEach(el => {
    el.style.display = (!cardsEditing && ids && !ids.includes(cardIdOf(el))) ? 'none' : '';
  });
}

function bindDeskSearch() {
  const input = $('#desk-search-input'), drop = $('#desk-search-drop');
  if (!input || !drop) return;
  const close = () => { drop.classList.add('hidden'); drop.innerHTML = ''; };
  const open = (a) => { const app = state.apps.find(x => x.id === a); if (app) onDockClick(app); };
  const render = () => {
    const q = input.value.trim().toLowerCase();
    if (!q) { close(); return; }
    const hits = state.apps.filter(a =>
      (a.name || '').toLowerCase().includes(q) || (a.id || '').toLowerCase().includes(q)).slice(0, 8);
    if (!hits.length) {
      drop.innerHTML = '<div class="ds-empty">没有匹配的应用</div>';
    } else {
      drop.innerHTML = hits.map(a =>
        `<div class="ds-item" data-id="${a.id}">${tileArt(a)}<span>${a.name}</span><span class="ds-dim">${a.id}</span></div>`).join('');
      drop.querySelectorAll('.ds-item').forEach(el =>
        el.addEventListener('mousedown', e => { e.preventDefault(); close(); input.value = ''; open(el.dataset.id); }));
    }
    drop.classList.remove('hidden');
  };
  input.addEventListener('input', render);
  input.addEventListener('focus', render);
  input.addEventListener('keydown', e => {
    if (e.key === 'Enter') {
      const first = drop.querySelector('.ds-item');
      if (first) { close(); input.value = ''; input.blur(); open(first.dataset.id); }
    } else if (e.key === 'Escape') { close(); input.blur(); }
  });
  document.addEventListener('mousedown', e => { if (!e.target.closest('.desk-search')) close(); });
}

/* ---------------- 强制刷新（菜单栏右上角 ↻）----------------
   打后端 /api/ui/refresh 确认服务在位 → reload。首页已改为 no-cache +
   按文件 mtime 动态注入 ?v=，所以一次 reload 就能拉到 style.css / dock.js 最新版。 */
async function forceRefreshUI() {
  const btn = $('#mb-refresh');
  if (!btn || btn.classList.contains('spin')) return;
  btn.classList.add('spin');
  try {
    const r = await fetch('/api/ui/refresh', { method: 'POST', cache: 'no-store' });
    if (!r.ok) throw new Error('bad status ' + r.status);
    setTimeout(() => location.reload(), 250);
  } catch {
    btn.classList.remove('spin');
    toast('⚠️', '刷新失败', '工作台服务不可达，请确认主进程在运行');
  }
}

/* ---------------- 顶栏与卡片区左右对齐 ----------------
   卡片是定宽 333px 的列、整体居中（justify-content:center）：窗口一放大，
   两侧就会多出空白，而顶栏还老老实实贴着 26px 边距 → 分类胶囊和搜索框跟下面第一/最后一列对不上。
   这里按「网格实际列宽之和」反推居中多出来的两侧留白，把同样的内缩加到顶栏左右。
   左右用同一个值 → 中间那列（时钟）仍然正好落在窗口正中。 */
/* 末行卡片会被程序坞挡住 —— 桌面（#desktop）是可滚动容器，而程序坞是 fixed 的。
   #widget-grid 的 padding-bottom 只有 24px，实测程序坞 77px + 距底 6px，于是滚动到底
   仍有一行卡片的底部 ~59px 藏在坞后面（网络监控卡片的「网关/代理/出口」正好在那块，
   看着就像卡片只有半截）。坞高度随图标尺寸变，所以量出来算，不写死数字。
   全屏模式下坞会自动隐藏（body.fs），这时不需要留那么多。 */
function fitDeskBottom() {
  const grid = $('#widget-grid'), area = $('#dock-area');
  if (!grid || !area) return;
  const h = area.getBoundingClientRect().height || 0;
  const dockHidden = document.body.classList.contains('fs') &&
                     !document.body.classList.contains('dock-peek');
  grid.style.paddingBottom = Math.round((dockHidden ? 0 : h) + 30) + 'px';
}

function alignDeskHead() {
  const head = $('#desk-head'), grid = $('#widget-grid');
  if (!head || !grid) return;
  fitDeskBottom();
  const cs = getComputedStyle(grid);
  const pad = parseFloat(cs.paddingLeft) || 0;
  const gap = parseFloat(cs.columnGap) || 0;
  const cols = (cs.gridTemplateColumns || '').split(' ')
    .map(v => parseFloat(v)).filter(n => n > 0);
  if (!cols.length) { head.style.paddingLeft = ''; head.style.paddingRight = ''; return; }
  const contentW = cols.reduce((a, b) => a + b, 0) + gap * (cols.length - 1);
  const avail = grid.clientWidth - pad * 2;          // 网格去掉内边距后的可用宽度
  const extra = Math.max(0, (avail - contentW) / 2);  // 居中多出来的两侧留白
  // 靠左排（justify-content:flex-start）时没有「居中留白」这回事，顶栏就贴 padding 走，
  // 否则窗口一宽顶栏会被再往里缩，跟第一列卡片对不上（2026-11-07 改 3 列左对齐时踩到）。
  const leftAligned = String(cs.justifyContent || '').indexOf('flex-start') >= 0;
  const inset = Math.round(pad + (leftAligned ? 0 : extra));
  head.style.paddingLeft = inset + 'px';
  head.style.paddingRight = inset + 'px';
  fitDeskNews();
}

/* 快讯栏高度：从它在流里的自然顶部（桌面顶 + 顶栏 + 卡片区上内边距）量到程序坞顶上沿。
   不写死数字 —— 顶栏高度会随分类胶囊换行变、坞高度随图标尺寸变（跟 fitDeskBottom 同一套理由）。
   用 offsetHeight 而不是 getBoundingClientRect：后者在桌面滚动后是负值，量出来的高度会歪。 */
function fitDeskNews() {
  const rail = $('#desk-news'), head = $('#desk-head'), desk = $('#desktop'), area = $('#dock-area');
  if (!rail || !area || getComputedStyle(rail).display === 'none') { if (rail) rail.style.maxHeight = ''; return; }
  const deskTop = desk ? desk.getBoundingClientRect().top : 30;
  const naturalTop = deskTop + (head ? head.offsetHeight : 136) + 22;   // 22 = #widget-grid 的 padding-top
  const dockTop = area.getBoundingClientRect().top || (window.innerHeight - 90);
  const h = Math.max(320, Math.round(dockTop - naturalTop - 12));
  rail.style.maxHeight = h + 'px';
}

let deskAlignTimer = null;
function scheduleAlignDeskHead() {
  clearTimeout(deskAlignTimer);
  deskAlignTimer = setTimeout(() => { alignDeskHead(); wxFit(); }, 120);
}
window.addEventListener('resize', scheduleAlignDeskHead);
// 程序坞高度是「图标尺寸 + 数量」算出来的，加载完图标才定型；坞一变就得重量快讯栏高度，
// 否则栏底会压到坞后面（实测初始化时坞还矮，算出来的 696px 比实际多 57px）。
(function watchDockSize() {
  const area = document.getElementById('dock-area');
  if (!area || typeof ResizeObserver === 'undefined') return;
  new ResizeObserver(() => fitDeskNews()).observe(area);
})();

/* ---------------- 桌面右侧快讯时间线 ----------------
   卡片改成每行 3 个之后右边空出一条竖栏，这里做成 7×24 财经快讯。
   数据：主进程 /api/desk/news（金十数据 + 东方财富快讯，服务端合并 + 45s 缓存）。
   前端只负责渲染 / 60s 轮询 / 切来源；拿不到就显示一行提示，绝不影响卡片区。 */
const RN_SRC_KEY = 'wb_news_src';
const RN_POLL_MS = 60 * 1000;
const RN_DAYS = ['周日', '周一', '周二', '周三', '周四', '周五', '周六'];
let rnTimer = null;
let rnBusy = false;

function rnSrc() {
  try {
    const v = localStorage.getItem(RN_SRC_KEY);
    if (v && ['all', 'jin10', 'eastmoney'].indexOf(v) >= 0) return v;
  } catch (e) { /* 隐私模式 */ }
  return 'all';
}

/* '11-07' → '11/07 周六'（时间线里的日期分组头） */
function rnDay(day) {
  const m = /^(\d{2})-(\d{2})$/.exec(day || '');
  if (!m) return day || '';
  const d = new Date(new Date().getFullYear(), Number(m[1]) - 1, Number(m[2]));
  const w = RN_DAYS[d.getDay()] || '';
  return `${m[1]}/${m[2]}${w ? ' ' + w : ''}`;
}

function rnItemHTML(it, showDay) {
  const link = it.url ? ` data-url="${esc(it.url)}"` : '';
  const regTxt = (it.reg === '国外' || it.reg === '国内') ? it.reg : '';
  const reg = regTxt === '国外' ? 'intl' : 'dom';
  const regTag = regTxt ? `<span class="rn-reg ${reg}">${regTxt}</span>` : '';
  return (showDay ? `<div class="rn-day">${esc(rnDay(it.day))}</div>` : '') + `
    <div class="rn-item${it.imp ? ' imp' : ''}${it.url ? ' link' : ''}"${link} title="${esc(it.text || '')}">
      <span class="rn-dot"></span>
      <div class="rn-h"><b>${esc(it.time || '--:--')}</b><em>${esc(it.source || '')}</em>${regTag}${it.imp ? '<span class="rn-tag">重要</span>' : ''}</div>
      <div class="rn-t">${esc(it.text || '')}</div>
    </div>`;
}

function rnRender(items) {
  const body = $('#rn-body');
  if (!body) return;
  if (!items || !items.length) {
    body.innerHTML = '<div class="rn-note">快讯源暂时没有返回数据</div>';
    return;
  }
  let last = '';
  body.innerHTML = items.map(it => {
    const show = !!it.day && it.day !== last;
    if (it.day) last = it.day;
    return rnItemHTML(it, show);
  }).join('');
  body.scrollTop = 0;
}

async function loadDeskNews(force) {
  if (rnBusy && !force) return;
  rnBusy = true;
  try {
    const r = await fetch('/api/desk/news?src=' + encodeURIComponent(rnSrc()) + '&limit=50',
      { cache: 'no-store' });
    const j = await r.json();
    if (!j || !j.ok) throw new Error((j && j.error) || 'bad payload');
    rnRender(j.items);
    const at = $('#rn-at');
    if (at) at.textContent = (j.stale ? '缓存 ' : '') + (j.at || '--:--');
  } catch (e) {
    const body = $('#rn-body');
    // 已经有内容就别把它擦掉（后端重启 / 网络抖一下不该清空时间线）
    if (body && !body.querySelector('.rn-item')) {
      body.innerHTML = '<div class="rn-note">快讯暂时拿不到，稍后自动重试</div>';
    }
  } finally {
    rnBusy = false;
  }
}

/* ---- AI 研判：把最近一批快讯交给模型挑重点、讲影响（后端 /api/desk/news/ai）
   缓存按「快讯指纹」算，内容没变 10 分钟内不会再调模型；前端 10 分钟看一次，
   切来源 / 点 ↻ 立即重算。折叠状态存 localStorage。 */
const RN_AI_FOLD_KEY = 'wb_news_ai_fold';
const RN_AI_POLL_MS = 10 * 60 * 1000;
let rnAiTimer = null;
let rnAiBusy = false;
let rnAiRetry = 0;

function rnAiFolded() {
  try { return localStorage.getItem(RN_AI_FOLD_KEY) === '1'; } catch (e) { return false; }
}

function rnAiApplyFold() {
  const box = $('#rn-ai');
  if (!box) return;
  box.classList.toggle('folded', rnAiFolded());
}

function rnAiHTML(j) {
  if (!j || (!j.summary && !(j.points || []).length)) {
    const msg = (j && (j.error || (j.pending ? '分析中…' : '暂时没有研判'))) || '暂时没有研判';
    return `<div class="rn-note">${esc(msg)}</div>`;
  }
  const pts = (j.points || []).map(p => {
    const regTxt = (p.reg === '国外' || p.reg === '国内') ? p.reg : '';
    const reg = regTxt === '国外' ? 'intl' : 'dom';
    const impact = p.impact === '利多' ? 'up' : (p.impact === '利空' ? 'down' : 'flat');
    return `<div class="rn-ai-pt">
      ${regTxt ? `<span class="rn-reg ${reg}">${regTxt}</span>` : ''}
      <span class="rn-ai-imp ${impact}">${esc(p.impact || '中性')}</span>
      <span class="rn-ai-t">${esc(p.text)}</span>
    </div>`;
  }).join('');
  return (j.summary ? `<div class="rn-ai-sum">${esc(j.summary)}</div>` : '') + pts;
}

async function loadNewsAI(force) {
  const box = $('#rn-ai'), bodyEl = $('#rn-ai-body'), atEl = $('#rn-ai-at');
  if (!box || !bodyEl) return;
  if (rnAiBusy) return;
  rnAiBusy = true;
  box.classList.add('busy');
  if (force && atEl) atEl.textContent = '';
  try {
    const url = '/api/desk/news/ai?src=' + encodeURIComponent(rnSrc()) + (force ? '&force=1' : '');
    const j = await (await fetch(url, { cache: 'no-store' })).json();
    bodyEl.innerHTML = rnAiHTML(j);
    if (atEl) {
      if (j.ok) atEl.textContent = (j.cached ? '缓存 · ' : '') + (j.at || '');
      else if (j.pending) atEl.textContent = '分析中';
      else atEl.textContent = '';
    }
    // 后端还在算（另一个页面先点了、或模型慢）→ 6 秒后再来一次
    if (j && j.pending && rnAiRetry < 6) {
      rnAiRetry += 1;
      clearTimeout(rnAiTimer);
      rnAiTimer = setTimeout(() => { rnAiBusy = false; loadNewsAI(false); }, 6000);
    } else {
      rnAiRetry = 0;
    }
  } catch (e) {
    // 网络抖一下就保留上一次的研判，别把格子擦成空白
    if (!bodyEl.querySelector('.rn-ai-pt') && !bodyEl.querySelector('.rn-ai-sum')) {
      bodyEl.innerHTML = '<div class="rn-note">研判拿不到，稍后自动重试</div>';
    }
  } finally {
    rnAiBusy = false;
    box.classList.remove('busy');
  }
}

function bindNewsAI() {
  const head = $('#rn-ai-h'), btn = $('#rn-ai-btn');
  if (!head) return;
  rnAiApplyFold();
  head.addEventListener('click', e => {
    if (e.target.closest('#rn-ai-btn')) return;
    try { localStorage.setItem(RN_AI_FOLD_KEY, rnAiFolded() ? '0' : '1'); } catch (err) {}
    rnAiApplyFold();
  });
  if (btn) {
    btn.addEventListener('click', e => {
      e.stopPropagation();
      if (rnAiFolded()) {
        try { localStorage.setItem(RN_AI_FOLD_KEY, '0'); } catch (err) {}
        rnAiApplyFold();
      }
      loadNewsAI(true);
    });
  }
  loadNewsAI(false);
  clearInterval(rnAiTimer);
  rnAiTimer = setInterval(() => { if (!document.hidden) loadNewsAI(false); }, RN_AI_POLL_MS);
}

function bindDeskNews() {
  const tabs = $('#rn-tabs'), body = $('#rn-body');
  if (!tabs || !body) return;
  const mark = () => tabs.querySelectorAll('.rn-tab')
    .forEach(el => el.classList.toggle('on', el.dataset.src === rnSrc()));
  mark();
  tabs.addEventListener('click', e => {
    const t = e.target.closest('.rn-tab');
    if (!t || t.dataset.src === rnSrc()) return;
    uiPrefSet(RN_SRC_KEY, t.dataset.src);
    mark();
    body.innerHTML = '<div class="rn-note">加载中…</div>';
    loadDeskNews(true);
    const aiBody = $('#rn-ai-body'), aiAt = $('#rn-ai-at');
    if (aiBody) aiBody.innerHTML = '<div class="rn-note">分析中…</div>';
    if (aiAt) aiAt.textContent = '';
    loadNewsAI(true);
  });
  // 东财条目带原文链接 → 浏览器新标签打开；金十快讯没有单条 URL，点了不跳
  body.addEventListener('click', e => {
    const it = e.target.closest('.rn-item[data-url]');
    if (!it) return;
    window.open(it.dataset.url, '_blank', 'noopener');
  });
  bindNewsAI();
  loadDeskNews(true);
  clearInterval(rnTimer);
  rnTimer = setInterval(() => { if (!document.hidden) loadDeskNews(); }, RN_POLL_MS);
  document.addEventListener('visibilitychange', () => { if (!document.hidden) loadDeskNews(); });
}

/* ---------------- 时钟右侧的北京天气 ----------------
   数据走主进程 /api/widgets/weather（它再转发本地「天气穿搭」子应用 :58010 并缓存 10 分钟）；
   拿不到就把这块藏起来，绝不让桌面因为天气服务没起而卡住或报错。 */
const WX_SVG = 'viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.7" stroke-linecap="round" stroke-linejoin="round"';
const WX_ICONS = {
  sun: `<svg ${WX_SVG}><circle cx="12" cy="12" r="4.1"/><path d="M12 2.9v2.2M12 18.9v2.2M20.1 12h-2.2M6.1 12H3.9M17.6 6.4l-1.6 1.6M8 16l-1.6 1.6M17.6 17.6 16 16M8 8 6.4 6.4"/></svg>`,
  partly: `<svg ${WX_SVG}><circle cx="9" cy="9" r="3.1"/><path d="M9 3.4v1.7M9 12.9v1.7M14.5 9h-1.7M5.2 9H3.5"/><path d="M9.6 17.4a3.4 3.4 0 0 1 .5-6.8 4.3 4.3 0 0 1 8.2 1.6 2.9 2.9 0 0 1-.5 5.2Z"/></svg>`,
  cloud: `<svg ${WX_SVG}><path d="M7.6 18.6a4.2 4.2 0 0 1-.5-8.4 5.2 5.2 0 0 1 10 1.9 3.4 3.4 0 0 1-.6 6.5Z"/></svg>`,
  rain: `<svg ${WX_SVG}><path d="M7.6 15.6a4 4 0 0 1-.5-8 5 5 0 0 1 9.6 1.8 3.2 3.2 0 0 1-.6 6.2Z"/><path d="M9 18.2 8.2 20.4M12.4 18.2l-.8 2.2M15.8 18.2l-.8 2.2"/></svg>`,
  snow: `<svg ${WX_SVG}><path d="M7.6 15a4 4 0 0 1-.5-8 5 5 0 0 1 9.6 1.8 3.2 3.2 0 0 1-.6 6.2Z"/><path d="M9 18.4v2.2M7.9 19.5h2.2M15 18.4v2.2M13.9 19.5h2.2"/></svg>`,
  thunder: `<svg ${WX_SVG}><path d="M7.6 14.8a4 4 0 0 1-.5-8 5 5 0 0 1 9.6 1.8 3.2 3.2 0 0 1-.6 6.2Z"/><path d="m12.6 17.4-2 3.2h2.6l-1.4 2.2"/></svg>`,
  fog: `<svg ${WX_SVG}><path d="M4.6 9.4h9M15.6 9.4h3.8M4.6 13h6.2M13.4 13h6M6.6 16.6h10.8"/></svg>`,
};
function wxIconFor(text) {
  const t = String(text || '');
  if (/雷/.test(t)) return WX_ICONS.thunder;
  if (/雪|冰|霰|冻/.test(t)) return WX_ICONS.snow;
  if (/雨/.test(t)) return WX_ICONS.rain;
  if (/雾|霾|沙|尘|浮尘/.test(t)) return WX_ICONS.fog;
  if (/阴/.test(t)) return WX_ICONS.cloud;
  if (/云/.test(t)) return WX_ICONS.partly;
  return WX_ICONS.sun;
}
/* 天气数据：优先走主进程 /api/widgets/weather（服务端缓存 10 分钟、直连不走代理）；
   主进程还没重启到有这个接口的版本时，退回直连本地「天气穿搭」子应用 :58010（flask-cors 已放行本站）。
   两边都拿不到就把这块藏起来。结果在 localStorage 再缓存 10 分钟，避免每次开桌面都等一次网络。 */
const WX_CACHE_KEY = 'wb_weather_cache';
const WX_TTL_MS = 10 * 60 * 1000;
const WX_CITY = '北京';

function wxNorm(obj) {
  if (!obj || obj.temp == null) return null;
  const num = v => (v == null || v === '' || isNaN(Number(v))) ? null : Math.round(Number(v));
  return {
    ok: true, city: obj.city || WX_CITY, temp: num(obj.temp), text: obj.text || '',
    min: num(obj.min), max: num(obj.max), feels: num(obj.feels),
    humidity: num(obj.humidity), wind: obj.wind || '', updated_at: obj.updated_at || '',
  };
}
function wxCacheRead() {
  try {
    const j = JSON.parse(localStorage.getItem(WX_CACHE_KEY) || 'null');
    if (j && j.at && Date.now() - j.at < WX_TTL_MS) return wxNorm(j.data);
  } catch (e) { /* 隐私模式/坏数据就忽略 */ }
  return null;
}
function wxCacheWrite(data) {
  try { localStorage.setItem(WX_CACHE_KEY, JSON.stringify({ at: Date.now(), data })); } catch (e) {}
}
async function wxFetchRemote() {
  try {
    const j = await (await fetch('/api/widgets/weather', { cache: 'no-store' })).json();
    if (j && typeof j.temp !== 'undefined') {
      if (j.ok) return wxNorm(j);
    } else {
      // 422/404 之类（主进程还是老版本）→ 走下面的直连兜底
    }
  } catch (e) { /* 老版本主进程没有这个路由，继续兜底 */ }
  try {
    const url = 'http://127.0.0.1:58010/weather?city=' + encodeURIComponent(WX_CITY);
    const raw = await (await fetch(url, { cache: 'no-store' })).json();
    const snap = (raw && raw.snapshot) || null;
    if (raw && raw.ok && snap) {
      return wxNorm({
        city: raw.city, temp: snap.temp, text: snap.text, min: snap.temp_min, max: snap.temp_max,
        feels: snap.feels_like, humidity: snap.humidity, wind: snap.wind_scale,
        updated_at: new Date().toTimeString().slice(0, 5),
      });
    }
  } catch (e) { /* 子应用没起 */ }
  return null;
}
let wxNow = null;        // 当前天气（胶囊本体）
let wxDaily = null;      // 未来 7 天预报（悬浮下拉用）

/* 胶囊保持单行，不塞图表 —— 7 天细节全部放悬浮下拉里 */
function renderWxBrief() {
  const el = $('#desk-weather');
  if (!el || !wxNow) return;
  const d = wxNow;
  const sub = [d.text, (d.min != null && d.max != null) ? `${d.min}°~${d.max}°` : '']
    .filter(Boolean).join(' ');
  el.innerHTML = `${wxIconFor(d.text)}<span class="wx-city">${d.city || WX_CITY}</span>`
    + `<span class="wx-temp">${d.temp}°</span><span class="wx-sub">${sub}</span>`;
  const tips = [];
  if (d.feels != null) tips.push(`体感 ${d.feels}°`);
  if (d.humidity != null) tips.push(`湿度 ${d.humidity}%`);
  if (d.wind) tips.push(`${d.wind} 级风`);
  if (d.updated_at) tips.push(`更新于 ${d.updated_at}`);
  el.title = tips.join(' · ');
  el.classList.remove('hidden');
  wxFit();
}

async function loadDeskWeather(force) {
  const el = $('#desk-weather');
  if (!el) return;
  let data = force ? null : wxCacheRead();
  if (!data) {
    data = await wxFetchRemote();
    if (data) wxCacheWrite(data);
  }
  if (!data) { el.classList.add('hidden'); return; }
  wxNow = data;
  renderWxBrief();
}

/* 未来 7 天（主进程 /api/widgets/weather/daily 转发 :58010 并缓存 10 分钟）。
   拿不到就静默 —— 胶囊照常显示当天，走势图和 7 天弹层不出现，不填假数据。 */
async function loadWxDaily() {
  try {
    const j = await (await fetch('/api/widgets/weather/daily?days=7', { cache: 'no-store' })).json();
    if (j && j.ok && Array.isArray(j.days) && j.days.length >= 2) {
      wxDaily = j.days.slice(0, 7);
      renderWxBrief();
    }
  } catch (e) { /* 主进程还是老版本 / 天气服务没起 */ }
  return wxDaily;
}

/* ---- 悬浮天气胶囊 → 下拉未来 7 天（每天一行，互不合并）---- */
const WX_DOW = ['日', '一', '二', '三', '四', '五', '六'];

function wxDayLabel(dateStr, idx) {
  if (idx === 0) return '今天';
  if (idx === 1) return '明天';
  const t = new Date(String(dateStr) + 'T00:00:00');
  return isNaN(t.getTime()) ? '' : '周' + WX_DOW[t.getDay()];
}

function wxMonthDay(dateStr) {
  const m = /^(\d{4})-(\d{2})-(\d{2})$/.exec(String(dateStr || ''));
  return m ? `${+m[2]}/${+m[3]}` : '';
}

/* 7 天温度曲线：最高（暖橙）和最低（冷蓝）两条折线，中间淡色面积过渡。
   内联 SVG 画，不引图表库；横轴与上面 7 行等分对齐，涨落一眼能看出来。 */
function wxTrendHTML() {
  const days = (wxDaily || []).slice(0, 7);
  const vals = days.flatMap(d => [d.min, d.max]).filter(v => v != null);
  if (vals.length < 4) return '';
  const lo = Math.min(...vals), hi = Math.max(...vals);
  const W = 328, H = 118, padL = 16, padR = 16, padT = 20, padB = 30;
  const span = Math.max(1, hi - lo);
  const n = days.length;
  const x = i => padL + i * (W - padL - padR) / Math.max(1, n - 1);
  const y = v => padT + (1 - (v - lo) / span) * (H - padT - padB);
  const hiPts = days.map((d, i) => d.max != null ? [x(i), y(d.max)] : null);
  const loPts = days.map((d, i) => d.min != null ? [x(i), y(d.min)] : null);
  const poly = pts => pts.reduce((d, p, i) => p ? d + (d ? 'L' : 'M') + p[0].toFixed(1) + ' ' + p[1].toFixed(1) : d, '');
  const area = (hiPts.every(Boolean) && loPts.every(Boolean))
    ? `<polygon points="${hiPts.concat(loPts.slice().reverse()).map(p => p[0].toFixed(1) + ',' + p[1].toFixed(1)).join(' ')}" fill="url(#wxTg)"/>`
    : '';
  const dots = pts => pts.map((p, i) => p
    ? `<circle cx="${p[0].toFixed(1)}" cy="${p[1].toFixed(1)}" r="${i === 0 ? 3 : 2.3}" fill="${i === 0 ? '#fff' : 'rgba(255,255,255,.9)'}"/>`
    : '').join('');
  const labels = (pts, color, dy) => pts.map((p, i) => p
    ? `<text x="${p[0].toFixed(1)}" y="${(p[1] + dy).toFixed(1)}" fill="${color}" font-size="10" text-anchor="middle">${dy < 0 ? days[i].max : days[i].min}°</text>`
    : '').join('');
  const xLabels = days.map((d, i) => {
    const text = wxDayLabel(d.date, i).replace('周', '');
    return `<text x="${x(i).toFixed(1)}" y="${H - 4}" fill="#fff" opacity="${i === 0 ? '.72' : '.42'}" font-size="9.5" text-anchor="middle">${text}</text>`;
  }).join('');
  return `<div class="wx-trend">
    <div class="wx-trend-hd"><span>温度趋势</span>
      <span class="wx-trend-lg"><i class="hi"></i>最高<i class="lo"></i>最低</span>
    </div>
    <svg class="wx-trend-svg" viewBox="0 0 ${W} ${H}" width="100%" height="${H}">
      <defs><linearGradient id="wxTg" x1="0" y1="0" x2="0" y2="1">
        <stop offset="0" stop-color="#ffb95e" stop-opacity=".2"/>
        <stop offset="1" stop-color="#8fd8ff" stop-opacity=".1"/>
      </linearGradient></defs>
      ${area}
      <path d="${poly(loPts)}" fill="none" stroke="#8fd8ff" stroke-width="1.6" stroke-linejoin="round" stroke-linecap="round"/>
      <path d="${poly(hiPts)}" fill="none" stroke="#ffb95e" stroke-width="1.6" stroke-linejoin="round" stroke-linecap="round"/>
      ${dots(hiPts)}${dots(loPts)}
      ${labels(hiPts, 'rgba(255,185,94,.9)', -6)}
      ${labels(loPts, 'rgba(143,216,255,.9)', 12)}
      ${xLabels}
    </svg>
  </div>`;
}

/* 7 天每天一行：星期+日期 · 图标 · 天气 · 温度区间条 · 最高/最低 · 降水概率。
   温度条按这 7 天的全局最低~最高定位，所以能直接比出哪天更冷、温差更大。 */
function wxListHTML() {
  const days = (wxDaily || []).slice(0, 7);
  const mins = days.map(d => d.min).filter(v => v != null);
  const maxs = days.map(d => d.max).filter(v => v != null);
  const lo = Math.min(...mins) - 1, hi = Math.max(...maxs) + 1;
  const span = Math.max(1, hi - lo);
  const rows = days.map((d, i) => {
    const left = d.min != null ? ((d.min - lo) / span) * 100 : 0;
    const w = (d.min != null && d.max != null) ? Math.max(5, ((d.max - d.min) / span) * 100) : 0;
    const bar = w ? `<span class="wx-bar"><i style="left:${left.toFixed(1)}%;width:${w.toFixed(1)}%"></i></span>`
      : '<span class="wx-bar"></span>';
    return `<div class="wx-row${i === 0 ? ' on' : ''}">
      <span class="wx-r-wd"><b>${wxDayLabel(d.date, i)}</b><i>${wxMonthDay(d.date)}</i></span>
      <span class="wx-r-ic">${wxIconFor(d.text)}</span>
      <span class="wx-r-tx">${d.text || '—'}</span>
      ${bar}
      <span class="wx-r-tp"><b>${d.max != null ? d.max + '°' : '—'}</b><i>${d.min != null ? d.min + '°' : '—'}</i></span>
      <span class="wx-r-pp">${d.precip ? d.precip + '%' : ''}</span>
    </div>`;
  }).join('');
  return `<div class="pop-head">
      <span class="pop-title">${(wxNow && wxNow.city) || WX_CITY} · 未来 7 天</span>
      <span class="pop-dim">${(wxNow && wxNow.text) || ''}${(wxNow && wxNow.temp != null) ? ' ' + wxNow.temp + '°' : ''}</span>
    </div>
    <div class="wx-rows">${rows}</div>
    ${wxTrendHTML()}
    <div class="pop-foot"><span class="pop-dim">温度条按这 7 天的区间对齐 · 蓝色为降水概率</span></div>`;
}

/* 悬浮展开。预报还没到（页面刚开 / 天气服务慢）先给「读取中」，别让下拉空着。 */
function wxPopOpen() {
  const anchor = $('#desk-weather');
  if (!anchor) return;
  if (deskPop && deskPop.anchor === anchor) return;      // 已经开着，别重建
  const el = openDeskPop(anchor, 'pop-wx');
  if (!el) return;
  const head = `<div class="pop-head"><span class="pop-title">${(wxNow && wxNow.city) || WX_CITY} · 未来 7 天</span></div>`;
  // 鼠标能从胶囊滑到下拉里继续看，中间那 14px 空隙靠延迟兜住
  el.addEventListener('mouseenter', () => clearTimeout(hoverPopTimer));
  el.addEventListener('mouseleave', () => hoverPopCloseLater());
  if (wxDaily && wxDaily.length >= 2) {
    el.innerHTML = wxListHTML();
    placeDeskPop(el, anchor);
    return;
  }
  el.innerHTML = `${head}<div class="pop-note">正在读取 7 天预报…</div>`;
  placeDeskPop(el, anchor);
  loadWxDaily().then(list => {
    if (!deskPop || deskPop.el !== el) return;           // 已经收起了
    el.innerHTML = (list && list.length >= 2)
      ? wxListHTML()
      : `${head}<div class="pop-note">天气服务没返回 7 天数据</div>`;
    placeDeskPop(el, anchor);
  });
}

function bindDeskWeatherPop() {
  const el = $('#desk-weather');
  if (!el) return;
  el.classList.add('desk-hoverable');
  el.addEventListener('mouseenter', () => {
    clearTimeout(calOpenTimer);        // 从时钟挪到胶囊上：日历还没开出来就别开了
    clearTimeout(hoverPopTimer);
    wxPopOpen();
  });
  el.addEventListener('mouseleave', () => hoverPopCloseLater());
}

/* 天气胶囊「塞不下就让一步」：先收成「图标+温度」，还挤就整块藏起来。
   时钟在正中间、搜索框在右下角，窗口不宽时两者之间只剩几十像素，硬塞会压住搜索框。 */
function wxFit() {
  const el = $('#desk-weather'), search = document.querySelector('.desk-search');
  if (!el || !search || el.classList.contains('hidden')) return;
  el.classList.remove('wx-compact', 'wx-off');
  const need = () => el.getBoundingClientRect().right > search.getBoundingClientRect().left - 10;
  if (need()) el.classList.add('wx-compact');
  if (need()) el.classList.add('wx-off');
}

/* ---------------- 前端自动热重载 ----------------
   工作台是常驻窗口，改完 dock.js / style.css 没人会主动刷新 → 老页面一直跑旧代码，
   表现就是「新加的交互点了没反应」，很容易被当成 bug（2026-10-22 天气胶囊踩过一次）。
   这里每 45s 用 /api/ui/refresh 拿 index/style/dock 三个文件的 mtime，
   和页面加载时的基线不一致就 reload。
   正在用的时候不打断（开着应用窗口 / 有弹层 / 编辑卡片 / 打开启动台），下一轮再看。 */
const UI_BUILD_KEY = 'wb_ui_build';

function uiBusy() {
  if (cardsEditing || deskPop) return true;
  if (document.querySelector('#windows-layer .app-window')) return true;
  const lp = $('#launchpad');
  return !!(lp && !lp.classList.contains('hidden'));
}

async function uiBuildSig() {
  const r = await fetch('/api/ui/refresh', { method: 'POST', cache: 'no-store' });
  const j = await r.json();
  const b = (j && j.build) || null;
  if (!b) return null;
  return Object.keys(b).sort().map(k => k + ':' + b[k]).join('|');
}

async function checkUiBuild(baseline) {
  let sig = null;
  try { sig = await uiBuildSig(); } catch (e) { return; }   // 服务重启中，下一轮再看
  if (!sig) return;
  let prev = null;
  try { prev = sessionStorage.getItem(UI_BUILD_KEY); } catch (e) { /* 隐私模式 */ }
  if (baseline || !prev) {
    try { sessionStorage.setItem(UI_BUILD_KEY, sig); } catch (e) {}
    return;
  }
  if (prev === sig) return;
  if (uiBusy()) return;
  try { sessionStorage.setItem(UI_BUILD_KEY, sig); } catch (e) {}
  location.reload();
}

function startUiWatch() {
  checkUiBuild(true);                                       // 本次加载的版本记为基线
  setInterval(() => checkUiBuild(false), 45000);
}

/* ---------------- 启动 ---------------- */
init();
async function init() {
  // 用户偏好：配色预设 + 壁纸 + 卡片质感（设置 → 外观里可改）
  // 权威副本在后端 data/setting/ui.json，先拉回来覆盖本地缓存，再按它应用
  await loadUiPrefs();
  applyTheme();
  applyWallpaper();
  applyCardStyle();                    // 卡片质感档位（纸白 / 玻璃）
  applyCardGlass();
  applyCardInk();                      // 卡片字色（深色 / 浅色 / 自定义）
  tickClock(); setInterval(tickClock, 1000);
  bindDeskCalendar();                  // 点大时钟/日期 → 月历
  bindDeskWeatherPop();                // 悬浮天气胶囊 → 下拉未来 7 天
  bindDeskNews();                      // 右侧财经快讯时间线（金十 / 东财）
  renderDeskTabs();
  bindDeskSearch();
  alignDeskHead();                     // 顶栏左右先跟卡片区对齐（列宽随后端卡片一起变）
  loadDeskWeather();                   // 时钟右侧的北京天气（异步，失败就藏起来）
  loadExamCountdown();                 // 日期下面一行：距国考 / 京考笔试还有几天
  setInterval(loadExamCountdown, 10 * 60 * 1000);
  loadWxDaily();                       // 未来 7 天预报（迷你走势图 + 弹层）
  setInterval(loadDeskWeather, 10 * 60 * 1000);
  setInterval(loadWxDaily, 30 * 60 * 1000);
  startUiWatch();                      // 静态文件一改就自动重载（不用手刷）
  const rb = $('#mb-refresh');
  if (rb) rb.addEventListener('click', forceRefreshUI);
  await loadApps();
  loadWho();                           // 当前用户（窗口标题栏那枚标识，失败就整枚隐藏）
  renderTodoWidget();
  renderAppCards();
  loadDockBadges();                    // Dock 图标右上角的待办数
  setInterval(pollApps, 5000);
  setInterval(loadDockBadges, 30000);
  setInterval(renderTodoWidget, 30000);
  setInterval(renderAppCards, 60000);
  startHotlistRotation();                // 热榜卡片定时换榜（无手动切换）
  // 点击待办卡片打开待办应用
  $('#widget-todo').addEventListener('click', () => {
    if (cardsEditing) return;
    const a = state.apps.find(x => x.id === 'todo'); if (a) onDockClick(a);
  });
  // 但点任务行的勾选环只标记完成，不要顺带把待办应用打开
  $('#todo-body').addEventListener('click', e => {
    const ck = e.target.closest('.td-ck');
    if (!ck) return;
    e.stopPropagation();
    if (cardsEditing) return;
    toggleTodoTask(ck);
  });
  bindCardEditing();
}


/* ============================================================
   卡片右上「⋯」→ 复用 Dock 的右键菜单（打开 / 浏览器打开 / 停止）
   用捕获阶段，抢在卡片自身的「打开应用」click 之前。
   ============================================================ */
document.addEventListener('click', e => {
  const more = e.target.closest && e.target.closest('.w-more');
  if (!more) return;
  e.stopPropagation();
  e.preventDefault();
  if (typeof cardsEditing !== 'undefined' && cardsEditing) return;
  const card = more.closest('.widget');
  const a = card && state.apps.find(x => x.id === card.dataset.id);
  if (!a) return;
  const r = more.getBoundingClientRect();
  showContextMenu({ clientX: Math.round(r.right - 8), clientY: Math.round(r.bottom + 6) }, a);
}, true);
