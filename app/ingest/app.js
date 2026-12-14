/* 情报采集前端。所有统计/排序/打分由后端算好，这里只渲染与筛选。 */
'use strict';

const $ = (sel, root = document) => root.querySelector(sel);
const state = { health: null, tab: 'clusters', topics: {}, digest: [], clusters: [], items: [] };

const esc = (s) => String(s == null ? '' : s).replace(/[&<>"']/g,
  (c) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]));

function fmtTime(iso) {
  if (!iso) return '';
  const s = String(iso);
  const m = s.match(/\d{4}-(\d{2})-(\d{2})[T ](\d{2}):(\d{2})/);
  return m ? `${m[1]}-${m[2]} ${m[3]}:${m[4]}` : s.slice(0, 16);
}

function topicLabel(key) {
  return state.topics[key] || key;
}

function badges(topics) {
  return (topics || []).map((t) => `<span class="badge topic">${esc(topicLabel(t))}</span>`).join('');
}

async function api(path, opt = {}) {
  const init = { method: opt.method || 'GET', headers: {} };
  if (opt.body !== undefined) {
    init.headers['Content-Type'] = 'application/json';
    init.body = JSON.stringify(opt.body);
  }
  const r = await fetch(path, init);
  const d = await r.json().catch(() => ({ ok: false, error: '响应异常' }));
  if (!r.ok) d.ok = false;
  return d;
}

function renderHealth(h) {
  state.health = h;
  const st = h.stats || {};
  $('#kpi-today').textContent = st.items_today == null ? '–' : st.items_today;
  $('#kpi-total').textContent = '累计 ' + (st.items_total || 0) + ' 条';
  $('#kpi-clusters').textContent = st.clusters || 0;
  $('#kpi-sources').textContent = (st.sources || []).length;
  $('#kpi-sources-sub').textContent = (h.sources || []).length + ' 个连接器';
  const run = h.last_run;
  if (run) {
    $('#kpi-ms').textContent = (run.ms || 0) + ' ms';
    $('#kpi-run-sub').textContent = `新增 ${run.added} / 跳过 ${run.skipped} / 新簇 ${run.clusters}`;
    $('#last-run').textContent = '最近采集 ' + fmtTime(run.finished_at) + `（${run.added} 条）`;
  } else {
    $('#kpi-ms').textContent = '–';
    $('#kpi-run-sub').textContent = '尚未运行';
    $('#last-run').textContent = '尚未采集';
  }
  if (h.config && h.config.default_topics) {
    const sel = $('#f-topic');
    const keep = sel.value;
    sel.innerHTML = '<option value="">全部主题</option>' +
      h.config.default_topics.map((t) => `<option value="${esc(t)}">${esc(topicLabel(t))}</option>`).join('');
    sel.value = keep;
  }
  renderSources(h.sources || []);
}

function renderSources(sources) {
  $('#sources').innerHTML = sources.map((s) => {
    const ok = !!s.last_ok_at && (s.consecutive_fails || 0) === 0;
    const cls = ok ? 's-ok' : (s.last_error ? 's-err' : 's-idle');
    return `<tr>
      <td>${esc(s.label)}<div class="muted">${esc(s.source)}</div></td>
      <td>${esc(s.type)}</td>
      <td><span class="dot-state ${cls}"></span>${ok ? '正常' : (s.last_error ? '失败' : '未运行')}</td>
      <td>${esc(fmtTime(s.last_ok_at) || '–')}</td>
      <td>${s.last_added || 0} / ${s.last_ms || 0}ms</td>
      <td class="err">${esc(s.last_error || '')}</td>
    </tr>`;
  }).join('') || '<tr><td colspan="6" class="empty">无连接器状态</td></tr>';
}

function digestItem(x) {
  const best = x.best || {};
  const url = best.url || '';
  const title = url
    ? `<a href="${esc(url)}" target="_blank" rel="noopener">${esc(x.title)}</a>`
    : esc(x.title);
  return `<div class="item">
    <div class="head">
      <span class="score ${x.score >= 0.82 ? 'hot' : ''}">${(x.score || 0).toFixed(2)}</span>
      <div style="flex:1">
        <div class="title">${title}</div>
        <div class="meta">
          ${badges(x.topics)}
          ${x.item_count > 1 ? `<span class="badge multi">${x.item_count} 条报道</span>` : ''}
          <span>${esc(fmtTime(best.published_at))}</span>
          <span>${esc((x.sources || []).join(' · '))}</span>
        </div>
        ${best.summary ? `<div class="summary">${esc(best.summary)}</div>` : ''}
        <div class="why">${esc(x.why)}</div>
      </div>
    </div>
  </div>`;
}

async function loadDigest() {
  const hours = $('#f-hours').value;
  const topic = $('#f-topic').value;
  const d = await api('/api/ingest/digest?hours=' + hours + '&limit=20');
  let items = d.items || [];
  if (topic) items = items.filter((x) => (x.topics || []).includes(topic));
  state.digest = items;
  $('#digest').innerHTML = items.length
    ? items.map(digestItem).join('')
    : '<div class="empty">该时段暂无满足条件的情报</div>';
}

function clusterItem(c) {
  const reps = (c.items || []).map((i) => {
    const t = i.url ? `<a href="${esc(i.url)}" target="_blank" rel="noopener">${esc(i.title)}</a>` : esc(i.title);
    return `<div class="meta" style="margin-top:4px"><span class="badge">${esc(i.source)}</span>${t}</div>`;
  }).join('');
  return `<div class="item">
    <div class="head">
      <span class="score">${(c.relevance_max || 0).toFixed(2)}</span>
      <div style="flex:1">
        <div class="title">${esc(c.title)}</div>
        <div class="meta">
          ${badges(c.topics)}
          <span class="badge multi">${c.item_count} 条</span>
          <span>${esc(fmtTime(c.last_at))}</span>
          <span>${esc((c.sources || []).join(' · '))}</span>
        </div>
        ${reps}
      </div>
    </div>
  </div>`;
}

async function loadClusters() {
  const d = await api('/api/ingest/clusters?hours=72&limit=30');
  state.clusters = d.items || [];
  $('#clusters').innerHTML = state.clusters.length
    ? state.clusters.map(clusterItem).join('')
    : '<div class="empty">暂无事件簇</div>';
}

function listItem(x) {
  const t = x.url ? `<a href="${esc(x.url)}" target="_blank" rel="noopener">${esc(x.title)}</a>` : esc(x.title);
  return `<div class="item">
    <div class="head">
      <span class="score">${(x.relevance || 0).toFixed(2)}</span>
      <div style="flex:1">
        <div class="title">${t}</div>
        <div class="meta">
          ${badges(x.topics)}
          <span>${esc(x.source)}</span>
          <span>${esc(fmtTime(x.published_at))}</span>
          ${x.summary ? `<span class="muted">${esc(x.summary.slice(0, 60))}</span>` : ''}
        </div>
      </div>
    </div>
  </div>`;
}

async function loadItems() {
  const source = $('#i-source').value;
  const limit = $('#i-limit').value;
  const d = await api(`/api/ingest/items?limit=${limit}&source=${encodeURIComponent(source)}`);
  state.items = d.items || [];
  $('#items').innerHTML = state.items.length
    ? state.items.map(listItem).join('')
    : '<div class="empty">暂无条目</div>';
  fillSourceFilter();
}

function fillSourceFilter() {
  const sel = $('#i-source');
  if (sel.dataset.filled) return;
  const sources = (state.health && state.health.stats && state.health.stats.sources) || [];
  sel.innerHTML = '<option value="">全部来源</option>' +
    sources.map((s) => `<option value="${esc(s)}">${esc(s)}</option>`).join('');
  sel.dataset.filled = '1';
}

async function doSearch() {
  const q = $('#q').value.trim();
  if (!q) { $('#search').innerHTML = '<div class="empty">输入关键词后回车</div>'; return; }
  const d = await api('/api/ingest/search?q=' + encodeURIComponent(q));
  const items = d.items || [];
  $('#search').innerHTML = items.length
    ? items.map(listItem).join('')
    : '<div class="empty">没有匹配条目</div>';
}

function renderSubs(list) {
  $('#subs').innerHTML = list.length ? list.map((s) => `
    <div class="sub-row">
      <span class="name">${esc(s.name)}</span>
      <span class="grow">${(s.topics || []).map((t) => `<span class="badge topic">${esc(topicLabel(t))}</span>`).join('')}
        ${s.keywords ? `<span class="muted">关键词：${esc(s.keywords)}</span>` : ''}
        <span class="muted">≥ ${esc(s.min_score)} · 每日 ${esc(s.max_per_day)} 条</span></span>
      <button class="link-btn" data-toggle-sub="${s.id}" data-enabled="${s.enabled ? '0' : '1'}">${s.enabled ? '暂停' : '启用'}</button>
      <button class="link-btn danger" data-del-sub="${s.id}">删除</button>
    </div>`).join('') : '<div class="empty">暂无订阅</div>';
}

async function loadSubs() {
  const d = await api('/api/ingest/subscriptions');
  const topics = $('#sub-topics');
  if (!topics.dataset.filled) {
    topics.innerHTML = Object.entries(state.topics).map(([k, v]) =>
      `<label class="chip"><input type="checkbox" value="${esc(k)}">${esc(v)}</label>`).join('');
    topics.dataset.filled = '1';
  }
  renderSubs(d.items || []);
}

async function toggleTab(tab) {
  state.tab = tab;
  document.querySelectorAll('.tab').forEach((b) => b.classList.toggle('on', b.dataset.tab === tab));
  ['clusters', 'items', 'search', 'sources'].forEach((t) => {
    $('#tab-' + t).hidden = t !== tab;
  });
  if (tab === 'clusters') await loadClusters();
  if (tab === 'items') await loadItems();
  if (tab === 'sources') await loadSubs();
}

async function runNow() {
  const btn = $('#btn-run');
  btn.disabled = true;
  btn.textContent = '采集中…';
  try {
    const d = await api('/api/ingest/run', { method: 'POST', body: { trigger: 'ui' } });
    if (!d.ok) alert(d.error || '采集失败');
    else $('#last-run').textContent = `本轮新增 ${d.added} 条，跳过 ${d.skipped}，新簇 ${d.new_clusters}，${d.ms}ms`;
  } catch (e) {
    alert('采集请求失败：' + e.message);
  } finally {
    btn.disabled = false;
    btn.textContent = '立即采集';
    await loadHealth();
    await refreshTab();
  }
}

async function refreshTab() {
  if (state.tab === 'clusters') await loadClusters();
  if (state.tab === 'items') await loadItems();
  if (state.tab === 'sources') await loadSubs();
  await loadDigest();
}

async function loadHealth() {
  const h = await api('/api/ingest/health');
  if (!h.ok) return;
  const cfgTopics = (h.config && h.config.default_topics) || [];
  // 主题中文名从后端 catalog 里拿不到时退回默认映射
  const labels = { macro: '宏观', wealth: '财富', health: '健康', career: '职业',
    city: '城市', tech: '科技', crossborder: '跨境', policy: '政策' };
  state.topics = {};
  cfgTopics.forEach((t) => { state.topics[t] = labels[t] || t; });
  $('#sub-topics').dataset.filled = '';
  $('#i-source').dataset.filled = '';
  renderHealth(h);
}

function bind() {
  document.querySelectorAll('.tab').forEach((b) => {
    b.addEventListener('click', () => toggleTab(b.dataset.tab));
  });
  $('#btn-refresh').addEventListener('click', async () => {
    await loadHealth();
    await refreshTab();
  });
  $('#btn-run').addEventListener('click', runNow);
  $('#f-hours').addEventListener('change', loadDigest);
  $('#f-topic').addEventListener('change', loadDigest);
  $('#i-source').addEventListener('change', loadItems);
  $('#i-limit').addEventListener('change', loadItems);
  $('#btn-search').addEventListener('click', doSearch);
  $('#q').addEventListener('keydown', (e) => { if (e.key === 'Enter') doSearch(); });

  $('#sub-form').addEventListener('submit', async (e) => {
    e.preventDefault();
    const topics = Array.from($('#sub-topics').querySelectorAll('input:checked')).map((x) => x.value);
    const name = $('#sub-name').value.trim();
    const keywords = $('#sub-keys').value.trim();
    if (!topics.length && !keywords) { alert('至少选择一个主题或填关键词'); return; }
    const d = await api('/api/ingest/subscriptions', {
      method: 'POST',
      body: { name: name || '订阅', topics, keywords, min_score: Number($('#sub-score').value) || 0.6 },
    });
    if (!d.ok) { alert(d.error || '添加失败'); return; }
    $('#sub-name').value = '';
    $('#sub-keys').value = '';
    $('#sub-topics').querySelectorAll('input:checked').forEach((x) => { x.checked = false; });
    await loadSubs();
  });

  $('#subs').addEventListener('click', async (e) => {
    const t = e.target;
    if (t.dataset.delSub) {
      if (!confirm('删除该订阅？')) return;
      await api(`/api/ingest/subscriptions/${t.dataset.delSub}/delete`, { method: 'POST', body: {} });
      await loadSubs();
    } else if (t.dataset.toggleSub) {
      await api(`/api/ingest/subscriptions/${t.dataset.toggleSub}/toggle`, {
        method: 'POST', body: { enabled: t.dataset.enabled === '1' },
      });
      await loadSubs();
    }
  });
}

(async () => {
  bind();
  await loadHealth();
  await loadDigest();
  await loadClusters();
})();
