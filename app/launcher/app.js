/* 程序启动器 —— 原生 JS，无构建、无 CDN。
   数据只来自本机 :58015，启动动作由后端 os.startfile 完成，
   前端只传条目 id（后端不接受任意路径，避免变成「本地执行器」）。 */

const $ = (s, r = document) => r.querySelector(s);
const api = {
  list: (force) => fetch('/api/launcher/list' + (force ? '?force=1' : ''), { cache: 'no-store' }).then(r => r.json()),
  meta: () => fetch('/api/launcher/meta', { cache: 'no-store' }).then(r => r.json()),
  open: (id) => post('/api/launcher/open', { id }),
  reveal: (id) => post('/api/launcher/reveal', { id }),
  site: (id) => post('/api/launcher/site', { id }),
  copy: (id, field) => post('/api/launcher/copy', { id, field }),
  note: (id, note) => post('/api/launcher/note', { id, note }),
  config: () => fetch('/api/launcher/config', { cache: 'no-store' }).then(r => r.json()),
  saveConfig: (dirs) => post('/api/launcher/config', { dirs }),
};
function post(url, body) {
  return fetch(url, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(body || {}),
  }).then(r => r.json());
}

const state = {
  items: [],
  dirs: [],
  group: '',          // '' = 全部；否则是目录 id
  q: '',
  editing: null,      // 正在编辑用途的条目 id
};

const els = {
  nav: $('#nav'), list: $('#list'), empty: $('#empty'),
  title: $('#title'), eyebrow: $('#eyebrow'), stat: $('#stat'),
  hint: $('#foot-hint'), q: $('#q'),
  refresh: $('#btn-refresh'), modal: $('#modal'), dirs: $('#dirs'),
};

/* ---------------------------------- 工具 ---------------------------------- */
function esc(s) {
  return String(s == null ? '' : s).replace(/[&<>"']/g, c =>
    ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]));
}

let toastTimer = null;
function toast(msg) {
  const t = $('#toast');
  t.textContent = msg;
  t.hidden = false;
  requestAnimationFrame(() => t.classList.add('show'));
  clearTimeout(toastTimer);
  toastTimer = setTimeout(() => {
    t.classList.remove('show');
    setTimeout(() => { t.hidden = true; }, 200);
  }, 2200);
}

function groupName(id) {
  if (!id) return '全部';
  const d = state.dirs.find(x => x.id === id);
  return d ? d.name : '未命名目录';
}

/* -------------------------- 仓库详情小工具 -------------------------- */
const LANG_COLOR = {
  JavaScript: '#f1e05a', TypeScript: '#3178c6', Python: '#3572a5', Rust: '#dea584',
  Go: '#00add8', 'C++': '#f34b7d', C: '#555', 'C#': '#178600', Java: '#b07219',
  Vue: '#41b883', HTML: '#e34c26', CSS: '#563d7c', Shell: '#89e051', Kotlin: '#a97bff',
  Swift: '#f05138', 'Jupyter Notebook': '#da5b0b', Dart: '#00b4ab', PHP: '#4f5d95',
  Ruby: '#701516', 'Objective-C': '#438eff', Makefile: '#427819', Dockerfile: '#384d54',
};

function fmtStars(n) {
  if (n == null) return '';
  if (n >= 100000) return Math.round(n / 1000) + 'k';
  if (n >= 1000) return (n / 1000).toFixed(1).replace(/\.0$/, '') + 'k';
  return String(n);
}

function langHtml(lang) {
  if (!lang) return '';
  const c = LANG_COLOR[lang] || '#9aa0a8';
  return `<span class="lang" title="主要语言：${esc(lang)}">
    <i class="ldot" style="background:${c}"></i>${esc(lang)}</span>`;
}

/* 链接可以复制：优先 Clipboard API（iframe 里可能被权限策略拒绝），
   失败退回 textarea + execCommand —— 在跨端口 iframe 里后者反而更靠得住 */
async function copyText(text) {
  try {
    await navigator.clipboard.writeText(text);
    return true;
  } catch (e) { /* 落到兜底 */ }
  try {
    const ta = document.createElement('textarea');
    ta.value = text;
    ta.setAttribute('readonly', '');
    ta.style.cssText = 'position:fixed;top:-1000px;left:-1000px;opacity:0';
    document.body.appendChild(ta);
    ta.select();
    ta.setSelectionRange(0, text.length);
    const ok = document.execCommand('copy');
    document.body.removeChild(ta);
    return ok;
  } catch (e) {
    return false;
  }
}

/* ---------------------------------- 过滤 ---------------------------------- */
function visible() {
  const q = state.q.trim().toLowerCase();
  return state.items.filter(it => {
    if (state.group && it.group_id !== state.group) return false;
    if (!q) return true;
    const hay = [it.name, it.purpose, it.path, it.remote, it.lang,
                 (it.features || []).join(' '), (it.topics || []).join(' ')].join(' ');
    return hay.toLowerCase().includes(q);
  });
}

/* ---------------------------------- 渲染 ---------------------------------- */
function renderNav() {
  const total = state.items.length;
  const rows = [`
    <button class="nav-item${state.group ? '' : ' active'}" data-g="">
      <svg class="gi"><use href="#i-grid"/></svg><span>全部</span><em>${total}</em>
    </button>`];

  state.dirs.forEach(d => {
    const n = state.items.filter(x => x.group_id === d.id).length;
    rows.push(`
      <button class="nav-item${state.group === d.id ? ' active' : ''}${d.exists ? '' : ' miss'}"
              data-g="${esc(d.id)}">
        <svg class="gi"><use href="#i-folder"/></svg>
        <span>${esc(d.name)}</span><em>${d.exists ? n : '—'}</em>
      </button>`);
  });
  els.nav.innerHTML = rows.join('');
  els.nav.querySelectorAll('.nav-item').forEach(b => {
    b.addEventListener('click', () => {
      state.group = b.dataset.g;
      renderNav();
      renderList();
    });
  });
}

function iconHtml(it) {
  const isRepo = it.kind === 'repo';
  const letter = (it.name || '?').trim().charAt(0).toUpperCase();
  // 仓库本身没有可抠的图标（ExtractIconExW 只认 exe/lnk/dll），没挂到产物上就直接画字形，
  // 别发一个必然 404 的请求
  if (isRepo && !it.icon) {
    return `<span class="ico repo"><svg class="gi"><use href="#i-repo"/></svg></span>`;
  }
  return `<span class="ico"><img src="${esc(it.icon)}" alt="" loading="lazy"
      data-letter="${esc(letter)}" data-repo="${isRepo ? '1' : '0'}"></span>`;
}

// img 的 error 不冒泡，但捕获阶段祖先收得到 —— 用它统一兜住图标 404，
// 免得在 HTML 字符串里塞内联 onerror（引号一层套一层，改名就炸）
els.list.addEventListener('error', ev => {
  const img = ev.target;
  if (!img || img.tagName !== 'IMG') return;
  const ico = img.closest('.ico');
  if (!ico) return;
  if (img.dataset.repo === '1') {
    ico.classList.add('repo');
    ico.innerHTML = '<svg class="gi"><use href="#i-repo"/></svg>';
  } else {
    ico.innerHTML = `<span class="fallback">${esc(img.dataset.letter || '?')}</span>`;
  }
}, true);

function tagsHtml(it) {
  const out = [];
  if (it.kind === 'repo') {
    out.push('<i class="repo">仓库</i>');
    // 有产物就报产物（能直接点开），多个产物只报个数 —— 免得一行塞三四个名字
    if (it.app_count > 1) out.push(`<i>${it.app_count} 个产物</i>`);
    else if (it.app_name) {
      out.push(`<i class="${it.app_installer ? 'inst' : 'build'}">${esc(it.app_name)}</i>`);
    }
    return out.join('');
  }
  if (it.installer) out.push('<i class="inst">安装包</i>');
  if (it.kind !== 'lnk') out.push(`<i>${esc(it.kind)}</i>`);
  if (it.group) out.push(`<i>${esc(it.group)}</i>`);
  return out.join('');
}

/* 仓库行第一行：名字 + 星数 + 语言 + 仓库/产物标签 */
function repoHeadHtml(it) {
  const star = it.stars != null
    ? `<span class="star" title="${it.stars.toLocaleString()} stars">
         <svg class="gi"><use href="#i-star"/></svg>${fmtStars(it.stars)}</span>`
    : '';
  const archived = it.archived ? '<i class="arc" title="上游已归档">已归档</i>' : '';
  const gone = it.gone ? '<i class="arc" title="GitHub 上已不可访问（404 或转私有）">链接失效</i>' : '';
  return `<b class="name">${esc(it.name)}</b>${star}${langHtml(it.lang)}${archived}${gone}
    <span class="tags">${tagsHtml(it)}</span>`;
}

/* 本机路径：点文字＝在资源管理器定位，点右侧图标＝复制路径（服务端写剪贴板）。
   仓库和普通程序共用这一块 —— 路径是这个条目的「定位符」，跟 GitHub 链接同性质 */
function pathChipHtml(it) {
  if (!it.path) return '';
  return `<span class="pathlink" title="本机路径：${esc(it.path)}
点这里在资源管理器定位">
      <svg class="gi"><use href="#i-folder"/></svg>
      <span class="path">${esc(it.path)}</span>
      <button class="copyb" data-act="copypath" title="复制本机路径"><svg class="gi"><use href="#i-copy"/></svg></button>
    </span>`;
}

/* 仓库行第三行：可复制的 GitHub 链接 + 本机路径 + 功能点 */
function repoFootHtml(it) {
  const out = [];
  if (it.url) {
    out.push(`<span class="ghlink${it.gone ? ' gone' : ''}" data-act="site"
      title="${it.gone ? '仓库在 GitHub 上已不可访问：' : '在浏览器打开 '}${esc(it.url)}">
      <svg class="gi"><use href="#i-github"/></svg>
      <span class="url">${esc(it.url.replace(/^https:\/\//, ''))}</span>
      <button class="copyb" data-act="copy" title="复制链接"><svg class="gi"><use href="#i-copy"/></svg></button>
    </span>`);
  }
  if (it.path) out.push(pathChipHtml(it));
  if ((it.features || []).length) {
    out.push(`<span class="feats"><i class="flab">功能</i>${
      it.features.map(f => `<i class="chip">${esc(f)}</i>`).join('')}</span>`);
  }
  return out.length ? `<span class="l3">${out.join('')}</span>` : '';
}

function rowHtml(it) {
  if (state.editing === it.id) {
    return `<li class="row" data-id="${esc(it.id)}">
      ${iconHtml(it)}
      <span class="note-edit">
        <input type="text" value="${esc(it.note || it.purpose || '')}"
               placeholder="${it.kind === 'repo' ? '这个仓库是干什么的？回车保存' : '这个程序是干什么的？回车保存'}">
        <button class="save" data-act="save">保存</button>
        <button class="cancel" data-act="cancel">取消</button>
      </span>
    </li>`;
  }

  const isRepo = it.kind === 'repo';
  const has = !!it.purpose;
  const tag = it.purpose_src === 'manual'
    ? '<i class="tag mine">我的标注</i>'
    : (has ? `<i class="tag auto">${it.purpose_src === 'github' ? 'GitHub' : '自动'}</i>` : '');
  const purpose = has
    ? `${tag}${esc(it.purpose)}`
    : (it.missing ? '⚠️ 快捷方式指向的程序不在了' : '＋ 标注用途');

  // 仓库：有能启动的产物 → 「打开应用」；没有（或只有安装包）→ 「打开文件夹」
  const asFolder = isRepo && !it.can_launch;
  const goText = asFolder ? '打开文件夹' : (isRepo ? '打开应用' : '启动');

  const body = isRepo
    ? `<span class="meta repo-meta">
         <span class="l1">${repoHeadHtml(it)}</span>
         <span class="purpose">${purpose}</span>
         ${repoFootHtml(it)}
       </span>`
    : `<span class="meta">
         <b class="name">${esc(it.name)}</b>
         <span class="purpose">${purpose}</span>
         <span class="l3">${pathChipHtml(it)}</span>
       </span>`;

  return `<li class="row${has ? '' : ' no-purpose'}${isRepo ? ' repo' : ''}"
              data-id="${esc(it.id)}" title="${esc((has ? it.purpose + '\n' : '') + it.path)}">
    ${iconHtml(it)}
    ${body}
    ${isRepo ? '' : `<span class="tags">${tagsHtml(it)}</span>`}
    <span class="acts">
      <button class="act" data-act="note" title="标注用途"><svg class="gi"><use href="#i-pen"/></svg></button>
      <button class="act" data-act="reveal" title="在资源管理器定位"><svg class="gi"><use href="#i-reveal"/></svg></button>
      <button class="act go${asFolder ? ' folder' : ''}" data-act="open">${goText}</button>
    </span>
  </li>`;
}

function renderList() {
  const items = visible();
  const withPurpose = items.filter(x => x.purpose).length;
  const repos = items.filter(x => x.kind === 'repo');
  const totalRepos = state.items.filter(x => x.kind === 'repo').length;
  const linked = repos.filter(x => x.url).length;

  els.title.textContent = groupName(state.group);
  els.eyebrow.textContent = state.q ? '搜索结果' : 'LAUNCHER';
  els.stat.textContent = `${items.length} 个${repos.length ? `（${repos.length} 个仓库 · ${linked} 个有链接）` : ''} · ${withPurpose} 个有简介`;
  els.hint.textContent = state.items.length === totalRepos
    ? `${totalRepos} 个仓库 · ${state.items.filter(x => x.purpose).length} 个有简介`
    : `共 ${state.items.length} 个（${totalRepos} 个仓库） · ${state.items.filter(x => x.purpose).length} 个有简介`;

  els.list.innerHTML = items.map(rowHtml).join('');
  els.empty.hidden = items.length > 0;

  els.list.querySelectorAll('.row').forEach(row => {
    const id = row.dataset.id;
    const it = state.items.find(x => x.id === id);
    if (!it) return;

    row.addEventListener('click', ev => {
      if (ev.target.closest('.act') || ev.target.closest('.note-edit')
          || ev.target.closest('.ghlink') || ev.target.closest('.pathlink')) return;
      if (state.editing) return;
      launch(it);
    });

    // 仓库链接：点文字＝用系统浏览器打开，点右边的图标＝复制
    const link = row.querySelector('.ghlink');
    if (link) {
      link.addEventListener('click', ev => {
        ev.stopPropagation();
        if (ev.target.closest('.copyb')) return;   // 复制交给下面的按钮
        openSite(it);
      });
    }
    const copyBtn = row.querySelector('.ghlink .copyb');
    if (copyBtn) {
      copyBtn.addEventListener('click', async ev => {
        ev.stopPropagation();
        ev.preventDefault();
        // 先让服务端写剪贴板（iframe 里 Clipboard API 常被拒），失败再退回浏览器本地复制
        const r = await api.copy(it.id, 'url').catch(() => ({ ok: false }));
        if (r.ok) { toast('已复制链接 · ' + it.url); return; }
        const ok = await copyText(it.url || '');
        toast(ok ? '已复制链接 · ' + it.url
                 : '复制失败：' + (r.error || '请手动选中链接'));
      });
    }

    // 本机路径：点文字＝资源管理器定位，点右侧图标＝复制
    const pathLink = row.querySelector('.pathlink');
    if (pathLink) {
      pathLink.addEventListener('click', ev => {
        ev.stopPropagation();
        if (ev.target.closest('.copyb')) return;
        reveal(it);
      });
    }
    const pathCopy = row.querySelector('.pathlink .copyb');
    if (pathCopy) {
      pathCopy.addEventListener('click', async ev => {
        ev.stopPropagation();
        ev.preventDefault();
        await copyPath(it);
      });
    }
    row.querySelectorAll('.act').forEach(btn => {
      btn.addEventListener('click', ev => {
        ev.stopPropagation();
        const act = btn.dataset.act;
        if (act === 'open') launch(it);
        else if (act === 'reveal') reveal(it);
        else if (act === 'note') startEdit(it);
        else if (act === 'cancel') { state.editing = null; renderList(); }
        else if (act === 'save') {
          const input = row.querySelector('.note-edit input');
          saveNote(it, input.value, row);
        }
      });
    });

    // 没写用途的行，点「用途」那一行也能直接开始标注
    const purposeEl = row.querySelector('.purpose');
    if (purposeEl && !it.purpose) {
      purposeEl.addEventListener('click', ev => {
        ev.stopPropagation();
        startEdit(it);
      });
    }

    if (state.editing === it.id) {
      const input = row.querySelector('.note-edit input');
      if (input) {
        input.focus();
        input.select();
        input.addEventListener('keydown', e => {
          if (e.key === 'Enter') saveNote(it, input.value, row);
          else if (e.key === 'Escape') { state.editing = null; renderList(); }
        });
      }
    }
  });
}

/* ---------------------------------- 动作 ---------------------------------- */
function clearSearch() {
  state.q = '';
  els.q.value = '';
}

function startEdit(it) {
  state.editing = it.id;
  renderList();
}

async function saveNote(it, note, row) {
  row.querySelectorAll('.act').forEach(b => { b.disabled = true; });
  try {
    const r = await api.note(it.id, note);
    if (!r.ok) throw new Error(r.error || '保存失败');
    state.editing = null;
    it.note = r.note;
    if (r.note) {
      it.purpose = r.note;
      it.purpose_src = 'manual';
    } else {
      it.purpose = '';
      it.purpose_src = '';
    }
    renderList();
    toast(r.note ? '用途已保存' : '已清空用途');
  } catch (e) {
    toast('保存失败：' + e.message);
    renderList();
  }
}

async function launch(it) {
  const asFolder = it.kind === 'repo' && !it.can_launch;
  try {
    const r = await api.open(it.id);
    if (!r.ok) throw new Error(r.error || '启动失败');
    toast((asFolder ? '已打开文件夹 · ' : '已启动 · ') + (r.name || it.name));
  } catch (e) {
    toast('没能启动：' + e.message);
  }
}

async function reveal(it) {
  const r = await api.reveal(it.id).catch(() => ({ ok: false }));
  if (!r.ok) toast('定位失败');
}

/* 复制本机路径：同样优先让服务端写剪贴板（iframe 权限更稳），失败退浏览器本地 */
async function copyPath(it) {
  const p = it.path || '';
  if (!p) { toast('这个条目没有本机路径'); return; }
  const r = await api.copy(it.id, 'path').catch(() => ({ ok: false }));
  if (r.ok) { toast('已复制路径 · ' + p); return; }
  const ok = await copyText(p);
  toast(ok ? '已复制路径 · ' + p : '复制失败：' + (r.error || '请手动选中路径'));
}

async function openSite(it) {
  const r = await api.site(it.id).catch(() => ({ ok: false, error: '请求失败' }));
  if (!r.ok) toast('打不开链接：' + (r.error || '未知错误'));
  else toast('已在浏览器打开 · ' + it.remote);
}

/* 星数/简介由后端后台线程补全，这里轮询几次把结果并进列表 ——
   不重扫目录（一次 1~3 秒），只合并字段后局部重绘 */
let metaTimer = null;
let metaTicks = 0;

function scheduleMetaPoll(ticks = 15) {
  clearTimeout(metaTimer);
  metaTicks = ticks;
  metaTimer = setTimeout(pollMeta, 1200);
}

async function pollMeta() {
  if (metaTicks <= 0) return;
  metaTicks -= 1;
  const j = await api.meta().catch(() => null);
  if (!j || !j.ok) return;
  let changed = false;
  state.items.forEach(it => {
    if (it.kind !== 'repo' || !it.remote) return;
    const m = j.repos[it.remote];
    if (!m) return;
    if (m.stars != null && m.stars !== it.stars) { it.stars = m.stars; changed = true; }
    ['forks', 'lang', 'license', 'topics', 'archived'].forEach(k => {
      if (m[k] !== undefined && m[k] !== null && m[k] !== '' && m[k] !== it[k]) {
        it[k] = m[k];
        changed = true;
      }
    });
    // 简介只在「当前不是手写」时才被 GitHub 的覆盖
    if (it.purpose_src !== 'manual' && m.desc && m.desc !== it.purpose && !/={4,}/.test(m.desc)) {
      it.purpose = m.desc;
      it.purpose_src = 'github';
      changed = true;
    }
    if (changed && !(it.features || []).length && (m.topics || []).length) {
      it.features = m.topics.map(t => t.replace(/-/g, ' ')).slice(0, 5);
    }
  });
  if (changed) renderList();
  if (j.warming && metaTicks > 0) metaTimer = setTimeout(pollMeta, 2000);
}

/* ---------------------------------- 目录管理 ---------------------------------- */
async function loadDirs() {
  const j = await api.config().catch(() => null);
  if (j && j.ok) state.dirs = j.config.dirs || [];
  return state.dirs;
}

function dirRowHtml(d) {
  return `<li class="dir-row${d.enabled ? '' : ' off'}" data-id="${esc(d.id)}">
    <span class="dir-main">
      <span class="dir-name">${esc(d.name)}</span>
      <span class="dir-path">${esc(d.path)}</span>
    </span>
    ${d.exists ? `<span class="dir-badge">${d.count || 0} 个</span>`
              : '<span class="dir-badge bad">目录不存在</span>'}
    <button class="sw${d.enabled ? ' on' : ''}" data-act="toggle" title="启用/停用"></button>
    <button class="act" data-act="del" title="移除这个目录"><svg class="gi"><use href="#i-trash"/></svg></button>
  </li>`;
}

function renderDirs() {
  els.dirs.innerHTML = state.dirs.map(dirRowHtml).join('') ||
    '<li class="dim">还没有任何扫描目录</li>';
  els.dirs.querySelectorAll('.dir-row').forEach(row => {
    const id = row.dataset.id;
    row.querySelector('[data-act="toggle"]').addEventListener('click', async ev => {
      ev.stopPropagation();
      const d = state.dirs.find(x => x.id === id);
      d.enabled = !d.enabled;
      await pushDirs();
    });
    row.querySelector('[data-act="del"]').addEventListener('click', async ev => {
      ev.stopPropagation();
      const d = state.dirs.find(x => x.id === id);
      if (!confirm(`移除扫描目录「${d.name}」？\n（只是不再扫描，不会动磁盘上的文件）`)) return;
      state.dirs = state.dirs.filter(x => x.id !== id);
      if (state.group === id) state.group = '';
      await pushDirs();
    });
  });
}

async function pushDirs() {
  const payload = state.dirs.map(d => ({
    id: d.id, name: d.name, path: d.path, enabled: d.enabled,
  }));
  const r = await api.saveConfig(payload).catch(() => ({ ok: false }));
  if (!r.ok) { toast('保存失败'); return; }
  await refresh(true);
  renderDirs();
}

/* ---------------------------------- 数据 ---------------------------------- */
async function refresh(force) {
  try {
    const j = await api.list(force);
    if (!j.ok) throw new Error(j.error || '读取失败');
    state.items = j.items || [];
    state.dirs = j.dirs || state.dirs;
    renderNav();
    renderList();
    // 还有仓库的星数/简介没拿到 → 后台线程在补，轮询几次让界面自己长出来
    const lacking = (j.items || []).some(x => x.kind === 'repo' && x.remote && x.stars == null);
    if (j.pending_meta || lacking) scheduleMetaPoll(40);
  } catch (e) {
    els.list.innerHTML = '';
    els.empty.hidden = false;
    els.empty.innerHTML = `<b>读取失败</b><span>${esc(e.message)}</span>`;
  }
}

async function rescan() {
  els.refresh.classList.add('spin');
  try {
    await refresh(true);
    toast('已重新扫描');
  } finally {
    els.refresh.classList.remove('spin');
  }
}

/* ---------------------------------- 事件 ---------------------------------- */
els.q.addEventListener('input', () => {
  state.q = els.q.value;
  renderList();
});
els.q.addEventListener('keydown', e => {
  if (e.key === 'Escape') { clearSearch(); renderList(); }
});
els.refresh.addEventListener('click', rescan);

$('#btn-dirs').addEventListener('click', async () => {
  await loadDirs();
  renderDirs();
  els.modal.hidden = false;
});
$('#btn-add').addEventListener('click', async () => {
  await loadDirs();
  renderDirs();
  els.modal.hidden = false;
  setTimeout(() => $('#dir-path').focus(), 60);
});
$('#m-close').addEventListener('click', () => { els.modal.hidden = true; });
$('#m-done').addEventListener('click', () => { els.modal.hidden = true; });
els.modal.addEventListener('click', e => {
  if (e.target === els.modal) els.modal.hidden = true;
});

$('#dir-add-btn').addEventListener('click', addDir);
$('#dir-path').addEventListener('keydown', e => {
  if (e.key === 'Enter') addDir();
});

async function addDir() {
  const input = $('#dir-path');
  const path = input.value.trim();
  if (!path) { input.focus(); return; }
  state.dirs.push({ id: '', name: path.split(/[\\/]/).filter(Boolean).pop() || path,
                    path, enabled: true, exists: true });
  input.value = '';
  await pushDirs();
  toast('已添加目录，正在扫描');
}

document.addEventListener('keydown', e => {
  const mod = e.ctrlKey || e.metaKey;
  if (mod && e.key.toLowerCase() === 'k') {
    e.preventDefault();
    els.q.focus();
    els.q.select();
  }
  if (e.key === 'Escape' && !state.editing && !els.modal.hidden) els.modal.hidden = true;
});

/* ---------------------------------- 启动 ---------------------------------- */
(async function boot() {
  await loadDirs();
  await refresh(false);
})();
