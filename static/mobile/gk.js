/* 公考助手 · 手机版
   和 /m/ 主页面同一套视觉令牌与组件类（theme.css + m.css），这里只做业务渲染。
   数据全部来自电脑端工作台的 /api/m/gongkao/*（详情见 server.py 同名注释）：
     summary    概览（本地文件，服务没起也能看）
     recommend  上次匹配的推荐岗位（分页）
     jobs       岗位检索（转发公考服务）
     study/*    随机练习 / 判分 / 错题本 / 统计（转发公考服务）
     schedule   考试时间线（转发公考服务）
   写操作只有「答题」「移出错题本」，与电脑端走同一份 state.json。 */
'use strict';

const $ = (sel, root = document) => root.querySelector(sel);
const view = $('#view');

const state = {
  seg: 'home',
  summary: null,
  rec: null, recPage: 1, recOpen: '',
  searchQ: '', search: null, searchPage: 1, searchTried: false,
  stats: null, wrong: null, wrongOpen: '',
  quiz: null,
  sched: null, schedExam: 'guokao',
  offline: false,
  loading: false,
};

const esc = (s) => String(s == null ? '' : s).replace(/[&<>"']/g,
  (c) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]));

const fmt = (n) => Number(n || 0).toLocaleString('zh-CN');

/* 题库题干/解析里会有 ![图片](url)（抓取时补回来的真题图），转成真图片；其余按纯文本。
   相对路径（/bankimg、/anno）由工作台转发，手机才能看到图。 */
function assetUrl(url) {
  if (/^https?:\/\//.test(url)) return url;
  return '/api/m/gkasset' + url;
}

function richText(s) {
  return esc(s || '')
    .replace(/!\[图片\]\(((?:https?:\/\/|\/)[^\s)]+)\)/g,
      (m, url) => `<img class="gk-img" src="${assetUrl(url)}" alt="题目图片" loading="lazy">`)
    .replace(/\n/g, '<br>');
}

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
  const d = await r.json().catch(() => ({ ok: false, msg: '响应异常' }));
  if (!r.ok && !d.msg) d.msg = '请求失败 ' + r.status;
  return { status: r.status, data: d };
}

/* ---------------------------------------------------------------- 骨架 */
const SEGS = [
  { k: 'home', t: '概览' },
  { k: 'rec', t: '推荐' },
  { k: 'jobs', t: '岗位' },
  { k: 'study', t: '学习' },
  { k: 'sched', t: '时间线' },
];

function pageHead(title, kick) {
  return `<header class="pagehead has-back">
    <button class="round-btn back" id="btn-back" aria-label="返回">‹</button>
    <div class="grow">
      <div class="kick">${esc(kick)}</div>
      <h1>${esc(title)}</h1>
    </div>
    <button class="round-btn" id="btn-refresh" aria-label="刷新">
      <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.9" stroke-linecap="round" stroke-linejoin="round"><path d="M20 12a8 8 0 1 1-2.6-5.9"/><path d="M20 4.4v4.2h-4.2"/></svg>
    </button>
  </header>`;
}

function segBar() {
  return `<div class="seg gk-seg">${SEGS.map((s) => `
    <button class="${state.seg === s.k ? 'on' : ''}" data-seg="${s.k}">${s.t}</button>`).join('')}</div>`;
}

function offlineBox(text) {
  return `<section class="sec"><div class="panel pad offbox">
    <div class="t">${esc(text || '公考助手未运行')}</div>
    <div class="s">学习、岗位检索与时间线需要电脑上的公考服务在线。</div>
    <button class="bigbtn" data-launch="1">启动公考助手</button>
  </div></section>`;
}

function metricRow(items) {
  return `<section class="sec"><div class="panel metrics big">${items.map((m) => `
    <div class="${esc(m.cls || '')}"><b>${esc(m.v)}</b><span>${esc(m.k)}</span></div>`).join('')}</div></section>`;
}

/* ---------------------------------------------------------------- 概览 */
function homeBody() {
  const s = state.summary;
  if (!s) {
    return `<section class="sec"><div class="panel list"><div class="empty">${
      state.loading ? '加载中…' : '加载失败，点右上角刷新重试'}</div></div></section>`;
  }
  const p = s.positions || {};
  const m = s.match;
  const st = s.study;
  const ex = s.exam;
  return `
  ${metricRow([
    { k: '岗位池', v: fmt(p.total) },
    { k: '招录人数', v: fmt(p.headcount) },
    { k: '可报岗', v: m ? fmt(m.candidate_count) : '—', cls: m ? 'ok' : '' },
    { k: '最高分', v: m ? Number(m.max_score || 0).toFixed(1) : '—' },
  ])}
  <section class="sec"><div class="panel pad">
    <div class="gk-line"><span>${esc(p.exam || '职位表')}</span><span>${
      p.cangong ? '已剔除参公 ' + fmt(p.cangong) + ' 岗' : ''}</span></div>
    <div class="gk-line"><span>上次匹配</span><span>${m ? esc(m.at || '') : '还没跑过'}</span></div>
    ${m ? `<div class="gk-line"><span>候选 / 可报</span><span>${fmt(m.candidate_count)} · 平均 ${
      Number(m.avg_score || 0).toFixed(1)}</span></div>` : ''}
    <button class="bigbtn gk-mt" data-seg="rec">${m ? '查看推荐岗位' : '查看选岗说明'}</button>
  </div></section>
  ${st ? `<section class="sec"><h2 class="sec-h">今日学习</h2>
    <div class="panel metrics big">${[
      { k: '已答', v: fmt((st.today || {}).answered) },
      { k: '正确率', v: ((st.today || {}).accuracy || 0) + '%' },
      { k: '错题', v: fmt(st.wrong), cls: st.wrong ? 'warn' : '' },
      { k: '题库', v: fmt(st.questions) },
    ].map((x) => `<div class="${x.cls || ''}"><b>${esc(x.v)}</b><span>${x.k}</span></div>`).join('')}</div>
    <button class="bigbtn gk-mt" data-seg="study">去练习</button>
  </section>` : offlineBox('公考助手未运行')}
  ${ex && ex.next ? `<section class="sec"><h2 class="sec-h">下一个节点<span class="count">${esc(ex.short || '')}</span></h2>
    <div class="panel pad">
      <div class="gk-next"><b>${esc(ex.next.title || '')}</b>
        <span>${esc(ex.next.md || '')}${ex.next.time ? ' ' + esc(ex.next.time) : ''}${
          ex.next.days >= 0 ? ' · ' + ex.next.days + ' 天后' : ''}</span></div>
      ${ex.next.note ? `<div class="gk-note">${esc(ex.next.note)}</div>` : ''}
      ${(ex.badges || []).length ? `<div class="gk-pills">${ex.badges.map((b) =>
        `<span class="gk-pill ${esc(b.kind || '')}">${esc(b.text)}</span>`).join('')}</div>` : ''}
      <button class="ghostbtn gk-mt" data-seg="sched">查看完整时间线</button>
    </div>
  </section>` : ''}
  <div class="pagefoot">数据来自电脑端公考助手${p.exam ? ' · ' + esc(p.exam) : ''}</div>`;
}

/* ---------------------------------------------------------------- 推荐岗位 */
function recItem(it) {
  const open = state.recOpen === it.uid;
  return `<div class="gk-card${open ? ' open' : ''}">
    <button class="gk-card-h" data-rec="${esc(it.uid)}">
      <div class="grow">
        <div class="gk-t">${esc(it.dept)}</div>
        <div class="gk-s">${esc(it.position)}</div>
        <div class="gk-s">${esc(it.city)} · 招 ${fmt(it.headcount)} 人${it.ratio ? ' · ' + esc(it.ratio) : ''}</div>
      </div>
      <div class="gk-score"><b>${Number(it.total || 0).toFixed(1)}</b><span>匹配</span></div>
    </button>
    ${open ? `<div class="gk-detail">
      ${it.brief ? `<div class="gk-note">${esc(it.brief)}</div>` : ''}
      <div class="gk-kv"><span>学历</span><b>${esc(it.education || '不限')}</b></div>
      <div class="gk-kv"><span>政治面貌</span><b>${esc(it.political || '不限')}</b></div>
      <div class="gk-kv"><span>基层年限</span><b>${esc(it.grassroots || '不限')}</b></div>
      <div class="gk-kv"><span>考试类别</span><b>${esc(it.category || '—')}</b></div>
      ${it.why ? `<div class="gk-kv"><span>匹配理由</span><b>${esc(it.why)}</b></div>` : ''}
      ${it.major ? `<div class="gk-kv col"><span>专业要求</span><b>${esc(it.major)}</b></div>` : ''}
      ${it.remark ? `<div class="gk-kv col"><span>备注</span><b>${esc(it.remark)}</b></div>` : ''}
      ${it.phone ? `<div class="gk-kv"><span>咨询电话</span><b>${esc(it.phone)}</b></div>` : ''}
      ${it.website ? `<div class="gk-kv"><span>单位网站</span><b>${esc(it.website)}</b></div>` : ''}
      <div class="gk-kv"><span>职位代码</span><b>${esc(it.job_code)}</b></div>
    </div>` : ''}
  </div>`;
}

function recBody() {
  const r = state.rec;
  if (!r) {
    return `<section class="sec"><div class="panel list"><div class="empty">${
      state.loading ? '加载中…' : '还没有匹配结果'}</div></div></section>`;
  }
  if (!r.ok) {
    return `<section class="sec"><div class="panel pad offbox">
      <div class="t">${esc(r.msg || '没有推荐结果')}</div>
      <div class="s">在电脑端「公考助手 → 选岗」里跑一次匹配，这里就能看到。</div>
      <button class="ghostbtn" data-back="1">返回工作台</button></div></section>`;
  }
  return `
  <div class="gk-sum">${esc(r.at || '上次匹配')} · 候选 ${fmt(r.candidate_count)} · 最高 ${
    Number(r.max_score || 0).toFixed(1)} 分${r.truncated ? ' · 仅缓存前 10 条' : ''}</div>
  ${r.items.length ? r.items.map(recItem).join('')
    : `<section class="sec"><div class="panel list"><div class="empty">没有可报岗位</div></div></section>`}
  ${pager(r.page, r.pages, 'rec')}
  <div class="pagefoot">按城市 / 上岸概率 / 学历 / 岗位属性综合打分 · 只读缓存</div>`;
}

function pager(page, pages, kind) {
  if (!pages || pages <= 1) return '';
  return `<div class="gk-pager">
    <button class="ghostbtn" data-pager="${kind}" data-page="${page - 1}" ${page <= 1 ? 'disabled' : ''}>上一页</button>
    <span>${page} / ${pages}</span>
    <button class="ghostbtn" data-pager="${kind}" data-page="${page + 1}" ${page >= pages ? 'disabled' : ''}>下一页</button>
  </div>`;
}

/* ---------------------------------------------------------------- 岗位检索 */
function jobItem(it) {
  return `<div class="gk-card">
    <div class="gk-card-h static">
      <div class="grow">
        <div class="gk-t">${esc(it.dept_name)}</div>
        <div class="gk-s">${esc(it.position_name)}</div>
        <div class="gk-s">${esc(it.work_city || '')} · 招 ${fmt(it.headcount)} 人 · ${esc(it.education || '学历不限')}</div>
      </div>
      <div class="gk-score"><b>${esc(it.job_code || '')}</b><span>职位代码</span></div>
    </div>
  </div>`;
}

function jobsBody() {
  const r = state.search;
  const head = `<div class="gk-search">
    <input id="gk-q" type="search" placeholder="部门 / 职位 / 专业 / 职位代码" value="${esc(state.searchQ)}">
    <button data-search="1">搜索</button>
  </div>`;
  if (!r) {
    return `${head}<section class="sec"><div class="panel list"><div class="empty">${
      state.loading ? '搜索中…' : '输入关键词，搜国考职位表（1.8 万个岗位）'}</div></div></section>`;
  }
  if (!r.ok) {
    return `${head}${state.offline ? offlineBox(r.msg) : `<section class="sec"><div class="panel list">
      <div class="empty">${esc(r.msg || '搜索失败')}</div></div></section>`}`;
  }
  return `${head}
  <div class="gk-sum">共 ${fmt(r.total)} 个岗位 · 第 ${r.page} / ${r.pages || 1} 页</div>
  ${r.items.length ? r.items.map(jobItem).join('')
    : `<section class="sec"><div class="panel list"><div class="empty">没有匹配的岗位</div></div></section>`}
  ${pager(r.page, r.pages, 'jobs')}`;
}

/* ---------------------------------------------------------------- 学习 */
function quizBox() {
  const q = state.quiz;
  if (!q) {
    return `<section class="sec"><button class="bigbtn" data-quiz-pick="1">随机抽一题</button></section>`;
  }
  if (q.loading) {
    return `<section class="sec"><div class="panel list"><div class="empty">抽题中…</div></div></section>`;
  }
  if (q.error) {
    return `<section class="sec"><div class="panel pad offbox">
      <div class="t">${esc(q.error)}</div>
      <button class="bigbtn" data-quiz-pick="1">再试一次</button></div></section>`;
  }
  const item = q.q || {};
  const res = q.result;
  const answer = res ? (res.answer || '') : '';
  const choice = res ? (res.choice || '') : '';
  return `<section class="sec"><div class="panel pad qcard">
    <div class="qmeta">${esc(item.module || '')}${item.year ? ' · ' + esc(item.year) : ''}${
      item.knowledge ? ' · ' + esc(item.knowledge) : ''}</div>
    ${item.material ? `<div class="qmat">${richText(item.material)}</div>` : ''}
    <div class="qstem">${richText(item.stem)}</div>
    <div class="qopts">${(item.options || []).map((o) => {
      let cls = '';
      if (res) {
        if (o.key === answer) cls = 'right';
        else if (o.key === choice) cls = 'wrong';
      }
      return `<button class="qopt ${cls}" data-quiz-opt="${esc(o.key)}" ${res ? 'disabled' : ''}>
        <span class="k">${esc(o.key)}</span><span class="x">${richText(o.text)}</span></button>`;
    }).join('')}</div>
    ${res ? `<div class="qres ${res.correct ? 'ok' : 'bad'}">
      <b>${res.correct ? '回答正确' : '回答错误'}</b>
      <span>正确答案 ${esc(answer)}${res.correct ? '' : ' · 你选了 ' + esc(choice)}</span>
    </div>
    ${res.explanation ? `<div class="qexp">${richText(res.explanation)}</div>` : ''}
    <div class="qbar">
      <span>今日 ${fmt((res.today || {}).answered)} 题 · 正确率 ${(res.today || {}).accuracy || 0}%</span>
      <button class="ghostbtn sm" data-quiz-pick="1">下一题</button>
    </div>` : ''}
  </div></section>`;
}

function wrongItem(w) {
  const open = state.wrongOpen === w.id;
  return `<div class="gk-card${open ? ' open' : ''}">
    <button class="gk-card-h" data-wrong="${esc(w.id)}">
      <div class="grow">
        <div class="gk-s clamp2">${richText(w.stem).replace(/<img[^>]*>/g, '[图片]')}</div>
        <div class="gk-s">${esc(w.module || '')}${w.year ? ' · ' + esc(w.year) : ''} · 错 ${w.count || 1} 次${
          w.last_ts ? ' · ' + esc(w.last_ts) : ''}</div>
      </div>
      <span class="chev">›</span>
    </button>
    ${open ? `<div class="gk-detail">
      <div class="qopts">${(w.options || []).map((o) => `<div class="qopt static${
        o.key === w.answer ? ' right' : (o.key === w.your_answer ? ' wrong' : '')}">
        <span class="k">${esc(o.key)}</span><span class="x">${richText(o.text)}</span></div>`).join('')}</div>
      ${w.explanation ? `<div class="qexp">${richText(w.explanation)}</div>` : ''}
      <button class="ghostbtn sm" data-wrong-del="${esc(w.id)}">移出错题本</button>
    </div>` : ''}
  </div>`;
}

function studyBody() {
  const st = state.stats;
  if (!st) {
    if (state.offline) return offlineBox('公考助手未运行');
    return `<section class="sec"><div class="panel list"><div class="empty">
      ${state.loading ? '加载中…' : '学习数据不可用'}</div></div></section>`;
  }
  const mods = (st.modules || []).filter((m) => m.answered > 0).slice(0, 8);
  return `
  ${metricRow([
    { k: '今日已答', v: fmt((st.today || {}).answered) },
    { k: '今日正确率', v: ((st.today || {}).accuracy || 0) + '%' },
    { k: '连续天数', v: fmt(st.streak) },
    { k: '未消灭错题', v: fmt(st.wrong), cls: st.wrong ? 'warn' : '' },
  ])}
  <section class="sec"><h2 class="sec-h">随机练习</h2></section>
  ${quizBox()}
  ${mods.length ? `<section class="sec"><h2 class="sec-h">模块正确率</h2>
    <div class="panel bars">${mods.map((m) => `<div class="bar-item">
      <div class="k"><span>${esc(m.module)} · ${fmt(m.answered)} 题</span><span>${m.accuracy}%</span></div>
      <div class="track"><div class="fill" style="width:${m.accuracy}%"></div></div></div>`).join('')}</div>
  </section>` : ''}
  <section class="sec"><h2 class="sec-h">错题本<span class="count">${(state.wrong || []).length}</span></h2>
    ${(state.wrong || []).length ? `<div class="gk-list">${state.wrong.map(wrongItem).join('')}</div>`
      : `<div class="panel list"><div class="empty"><span class="big">✅</span>没有待复盘的错题</div></div>`}
  </section>
  <div class="pagefoot">累计 ${fmt((st.total || {}).answered)} 题 · 正确率 ${(st.total || {}).accuracy || 0}%${
    st.reads ? ' · 已读资料 ' + fmt(st.reads) : ''}</div>`;
}

/* ---------------------------------------------------------------- 时间线 */
const EXAMS = [
  { code: 'guokao', name: '国考' },
  { code: 'bj', name: '京考' },
  { code: 'tj', name: '天津' },
  { code: 'sd', name: '山东' },
  { code: 'js', name: '江苏' },
  { code: 'zj', name: '浙江' },
];
const KIND_CN = {
  announce: '公告', register: '报名', review: '资格审查', pay: '缴费',
  ticket: '准考证', subject: '专业科目', written: '笔试', score: '成绩', other: '其他',
};
const STATE_CN = { past: '已结束', now: '进行中', next: '即将开始', future: '未开始' };

function schedBody() {
  const r = state.sched;
  const tabs = `<div class="seg gk-seg gk-exams">${EXAMS.map((e) => `
    <button class="${state.schedExam === e.code ? 'on' : ''}" data-exam="${e.code}">${e.name}</button>`).join('')}</div>`;
  if (!r) {
    return `${tabs}<section class="sec"><div class="panel list"><div class="empty">${
      state.loading ? '加载中…' : '暂无数据'}</div></div></section>`;
  }
  if (!r.ok) {
    return `${tabs}${state.offline ? offlineBox(r.detail || r.msg) : `<section class="sec"><div class="panel list">
      <div class="empty">${esc(r.detail || r.msg || '没有时间线数据')}</div></div></section>`}`;
  }
  return `${tabs}
  <div class="gk-sum">${esc(r.name || '')}${r.updated ? ' · 更新于 ' + esc(r.updated) : ''}</div>
  ${(r.badges || []).length ? `<div class="sec"><div class="gk-pills">${r.badges.map((b) =>
    `<span class="gk-pill ${esc(b.kind || '')}">${esc(b.text)}</span>`).join('')}</div></div>` : ''}
  <section class="sec"><div class="panel list">${(r.items || []).map((it) => `
    <div class="gk-tl ${esc(it.state || '')}">
      <div class="gk-tl-d"><b>${esc(it.md || '')}</b><span>${esc(it.weekday || '')}</span></div>
      <div class="grow">
        <div class="gk-t">${esc(KIND_CN[it.kind] || it.kind || '节点')} · ${esc(it.title || '')}</div>
        ${it.span ? `<div class="gk-s">${esc(it.span)}${it.end_time ? ' ' + esc(it.end_time) : ''}</div>` : ''}
        ${it.note ? `<div class="gk-s">${esc(it.note)}</div>` : ''}
      </div>
      <span class="gk-state ${esc(it.state || '')}">${esc(STATE_CN[it.state] || '')}</span>
    </div>`).join('')}</div></section>
  ${(r.links || []).length ? `<section class="sec"><h2 class="sec-h">官方入口</h2>
    <div class="panel list">${r.links.map((l) => `<a class="row" href="${esc(l.url || '#')}" target="_blank" rel="noopener">
      <div class="grow"><div class="t">${esc(l.name || l.title || '链接')}</div></div><span class="chev">›</span></a>`).join('')}</div>
  </section>` : ''}
  <div class="pagefoot">节点按公告原文录入 · 具体以官方通知为准</div>`;
}

/* ---------------------------------------------------------------- 数据加载 */
async function loadSummary() {
  state.loading = true;
  try {
    const { data } = await api('/api/m/gongkao/summary');
    state.summary = data.ok ? data : null;
    state.offline = !(data && data.running);
  } catch (e) {
    state.summary = null;
    state.offline = true;
  }
  state.loading = false;
}

async function loadRec(page) {
  state.recPage = Math.max(1, page || 1);
  state.loading = true;
  try {
    const { data } = await api('/api/m/gongkao/recommend?page=' + state.recPage + '&size=10');
    state.rec = data;
  } catch (e) {
    state.rec = { ok: false, msg: '加载失败' };
  }
  state.loading = false;
}

async function loadJobs(page) {
  state.searchPage = Math.max(1, page || 1);
  state.loading = true;
  state.searchTried = true;
  try {
    const q = encodeURIComponent(state.searchQ);
    const { status, data } = await api(`/api/m/gongkao/jobs?q=${q}&page=${state.searchPage}&size=10`);
    state.offline = status === 503;
    state.search = data;
  } catch (e) {
    state.search = { ok: false, msg: '搜索失败' };
  }
  state.loading = false;
}

async function loadStudy() {
  state.loading = true;
  try {
    const [st, wr] = await Promise.all([
      api('/api/m/gongkao/study/stats?days=14'),
      api('/api/m/gongkao/study/wrong'),
    ]);
    state.offline = st.status === 503 || wr.status === 503;
    state.stats = (st.data && st.data.ok) ? st.data : null;
    state.wrong = (wr.data && wr.data.ok) ? (wr.data.items || []) : null;
  } catch (e) {
    state.stats = null;
    state.wrong = null;
  }
  state.loading = false;
}

async function loadSched(code) {
  state.schedExam = code || state.schedExam;
  state.loading = true;
  state.sched = null;
  try {
    const { status, data } = await api('/api/m/gongkao/schedule?exam=' + encodeURIComponent(state.schedExam));
    state.offline = status === 503;
    state.sched = data;
  } catch (e) {
    state.sched = { ok: false, detail: '加载失败' };
  }
  state.loading = false;
}

async function loadSeg(seg) {
  state.seg = seg;
  window.scrollTo(0, 0);
  render();
  if (seg === 'home') await loadSummary();
  else if (seg === 'rec') await loadRec(1);
  else if (seg === 'jobs') {
    if (state.searchTried) await loadJobs(state.searchPage);
  } else if (seg === 'study') await loadStudy();
  else if (seg === 'sched') await loadSched(state.schedExam);
  if (state.seg === seg) render();
}

/* ---------------------------------------------------------------- 渲染 */
function render() {
  const body = {
    home: homeBody, rec: recBody, jobs: jobsBody, study: studyBody, sched: schedBody,
  }[state.seg] || homeBody;
  const kick = state.seg === 'home' ? '工作台 · 手机版' : '公考助手 · 手机版';
  view.innerHTML = `${pageHead('公考助手', kick)}${segBar()}${body()}`;
}

/* ---------------------------------------------------------------- 交互 */
view.addEventListener('click', async (e) => {
  const seg = e.target.closest('[data-seg]');
  if (seg) { await loadSeg(seg.dataset.seg); return; }

  const page = e.target.closest('[data-pager]');
  if (page) {
    const n = Number(page.dataset.page || 1);
    if (page.dataset.pager === 'rec') { await loadRec(n); render(); }
    else { await loadJobs(n); render(); }
    return;
  }

  const rec = e.target.closest('[data-rec]');
  if (rec) {
    const uid = rec.dataset.rec;
    state.recOpen = state.recOpen === uid ? '' : uid;
    render();
    return;
  }

  if (e.target.closest('[data-search]')) {
    const input = $('#gk-q');
    state.searchQ = input ? input.value.trim() : '';
    await loadJobs(1);
    render();
    return;
  }

  if (e.target.closest('[data-quiz-pick]')) {
    await pickQuiz();
    return;
  }

  const opt = e.target.closest('[data-quiz-opt]');
  if (opt) { await answerQuiz(opt.dataset.quizOpt); return; }

  const wrong = e.target.closest('[data-wrong]');
  if (wrong) {
    state.wrongOpen = state.wrongOpen === wrong.dataset.wrong ? '' : wrong.dataset.wrong;
    render();
    return;
  }

  const del = e.target.closest('[data-wrong-del]');
  if (del) {
    del.disabled = true;
    const { data } = await api('/api/m/gongkao/study/wrong/remove', 'POST', { id: del.dataset.wrongDel });
    if (!data.ok) { del.disabled = false; toast(data.msg || '操作失败'); return; }
    state.wrong = (state.wrong || []).filter((x) => x.id !== del.dataset.wrongDel);
    state.wrongOpen = '';
    render();
    toast('已移出错题本');
    return;
  }

  const exam = e.target.closest('[data-exam]');
  if (exam) { await loadSched(exam.dataset.exam); render(); return; }

  if (e.target.closest('[data-launch]')) {
    const el = e.target.closest('[data-launch]');
    el.disabled = true;
    el.textContent = '启动中…';
    const { data } = await api('/api/m/app/gongkao/launch', 'POST', {});
    if (!data.ok) {
      el.disabled = false;
      el.textContent = '启动公考助手';
      toast(data.error || data.msg || '启动失败');
      return;
    }
    toast('正在启动，稍后自动刷新');
    setTimeout(async () => {
      await reload();
      toast('已刷新');
    }, 2500);
    return;
  }
});

view.addEventListener('keydown', (e) => {
  if (e.target.id === 'gk-q' && e.key === 'Enter') {
    state.searchQ = e.target.value.trim();
    loadJobs(1).then(render);
  }
});

document.addEventListener('click', async (e) => {
  if (e.target.closest('#btn-back')) { location.href = '/m/?tab=app'; return; }
  if (e.target.closest('#btn-refresh')) {
    const btn = e.target.closest('#btn-refresh');
    btn.classList.add('spin');
    await reload();
    btn.classList.remove('spin');
    toast('已刷新');
  }
});

async function reload() {
  await loadSeg(state.seg);
}

async function pickQuiz() {
  state.quiz = { loading: true };
  render();
  try {
    const { status, data } = await api('/api/m/gongkao/study/quiz');
    if (status === 503) {
      state.offline = true;
      state.quiz = { error: data.msg || '公考助手未运行' };
    } else if (!data.ok) {
      state.quiz = { error: data.msg || data.detail || '抽题失败，先同步题库' };
    } else {
      state.quiz = { q: data.question, pool: data.pool, result: null };
    }
  } catch (e) {
    state.quiz = { error: '抽题失败' };
  }
  render();
}

async function answerQuiz(key) {
  const q = state.quiz && state.quiz.q;
  if (!q || (state.quiz.result)) return;
  try {
    const { data } = await api('/api/m/gongkao/study/answer', 'POST', { id: q.id, choice: key });
    if (!data.ok) { toast(data.msg || '提交失败'); return; }
    state.quiz.result = data;
    if (state.summary && state.summary.study) {
      state.summary.study.today = data.today || state.summary.study.today;
      state.summary.study.wrong = data.wrong_count != null ? data.wrong_count : state.summary.study.wrong;
    }
    if (state.stats && data.today) state.stats.today = data.today;
    render();
  } catch (e) {
    toast('提交失败');
  }
}

(async function start() {
  const q = new URLSearchParams(location.search);
  const seg = q.get('seg');
  state.seg = SEGS.some((s) => s.k === seg) ? seg : 'home';
  render();
  await loadSeg(state.seg);
})();
