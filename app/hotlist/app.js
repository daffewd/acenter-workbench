/* 热榜聚合 · 只读热榜浏览（Vue 3，本页自托管）
   数据流：前端 → /api/newsnow/* → 本应用自带的 NewsNow 实例（:5174）→ 各平台
   本页不做任何写入 / 发布动作。 */
(function () {
  'use strict';
  const { createApp, ref, computed, onMounted } = Vue;

  const THEME_KEY = 'hotlist_theme';
  const LAST_KEY = 'hotlist_last_source';
  const SIDEBAR_KEY = 'hotlist_sidebar_collapsed';

  function api(path, opts) {
    return fetch(path, opts).then(function (r) {
      const ct = r.headers.get('content-type') || '';
      return (ct.indexOf('json') >= 0 ? r.json() : r.text()).then(function (data) {
        if (!r.ok) {
          const msg = (data && (data.detail || data.error)) || ('HTTP ' + r.status);
          throw new Error(msg);
        }
        return data;
      });
    });
  }

  createApp({
    setup() {
      /* ---------- 主题 ---------- */
      const saved = localStorage.getItem(THEME_KEY);
      const prefersDark = window.matchMedia && window.matchMedia('(prefers-color-scheme: dark)').matches;
      const theme = ref(saved || (prefersDark ? 'dark' : 'light'));
      function applyTheme() { document.documentElement.dataset.theme = theme.value; }
      function toggleTheme() {
        theme.value = theme.value === 'dark' ? 'light' : 'dark';
        localStorage.setItem(THEME_KEY, theme.value);
        applyTheme();
      }

      /* ---------- 状态 ---------- */
      const sources = ref([]);
      const popular = ref([]);
      const status = ref({});
      const showAlias = ref(false);
      const mode = ref('single');
      // 侧栏收起态（和媒体中心一样记在本地，收起后只剩 72px 图标轨）
      const sidebarCollapsed = ref(localStorage.getItem(SIDEBAR_KEY) === '1');
      function toggleSidebar() {
        sidebarCollapsed.value = !sidebarCollapsed.value;
        localStorage.setItem(SIDEBAR_KEY, sidebarCollapsed.value ? '1' : '0');
      }
      const keyword = ref('');
      const pinnedId = ref('');
      const hoverId = ref('');
      const items = ref([]);
      const updated = ref(0);
      const loading = ref(false);
      const merging = ref(false);
      const mergeInfo = ref(null);
      const pick = ref([]);
      const sortMode = ref('rank');
      const toast = ref('');
      const booting = ref(false);
      const waited = ref(0);
      const kicking = ref(false);
      const localCache = {};        // sid -> 单源热榜响应
      let pollTimer = null;

      function say(msg) {
        toast.value = msg;
        clearTimeout(say._t);
        say._t = setTimeout(function () { toast.value = ''; }, 2200);
      }

      /* ---------- 派生 ---------- */
      // 外壳的大标题跟着当前模式走（侧栏两项就是这两个页面）
      const pageHeading = computed(function () {
        return mode.value === 'merge' ? '多源聚合' : '单源热榜';
      });
      const pageSubtitle = computed(function () {
        return mode.value === 'merge'
          ? '勾选多个源合并去重，按名次均衡或热度排序，关键词可过滤'
          : '选一个热榜源，悬停即时预览、点击固定，右上角可刷新';
      });
      const visibleSources = computed(function () {
        return (sources.value || []).filter(function (s) { return showAlias.value || !s.redirect; });
      });
      const groupedSources = computed(function () {
        const order = ['china', 'tech', 'finance', 'sports', 'world'];
        const map = {};
        visibleSources.value.forEach(function (s) {
          const c = s.column || 'china';
          (map[c] = map[c] || []).push(s);
        });
        return order.filter(function (c) { return map[c] && map[c].length; })
          .map(function (c) { return { id: c, label: (map[c][0].column_label || c), items: map[c] }; });
      });
      const plainIds = computed(function () {
        return visibleSources.value.filter(function (s) { return !s.disabled; }).map(function (s) { return s.id; });
      });
      const activeId = computed(function () { return hoverId.value || pinnedId.value; });
      const curSource = computed(function () {
        return visibleSources.value.concat(sources.value).find(function (s) { return s.id === activeId.value; }) || null;
      });
      const shown = computed(function () {
        const kw = keyword.value.trim().toLowerCase();
        if (!kw) return items.value;
        return items.value.filter(function (h) { return String(h.title || '').toLowerCase().indexOf(kw) >= 0; });
      });
      const listTitle = computed(function () {
        if (mode.value === 'merge') {
          return '多源聚合 · ' + (sortMode.value === 'rank' ? '按名次均衡' : '按热度');
        }
        return curSource.value ? curSource.value.label : '热榜';
      });
      const mergeMeta = computed(function () {
        const m = mergeInfo.value;
        if (!m) return '';
        const extra = (m.sources_failed && m.sources_failed.length)
          ? ' · 失败 ' + m.sources_failed.length + ' 源' : '';
        return '合并 ' + (m.sources_requested || []).length + ' 源 · 去重后 ' + m.count + ' 条' + extra;
      });
      const updatedLabel = computed(function () {
        if (!updated.value) return '';
        const d = typeof updated.value === 'number' ? new Date(updated.value) : new Date(updated.value);
        if (isNaN(d.getTime())) return '';
        return d.toLocaleTimeString('zh-CN', { hour: '2-digit', minute: '2-digit' });
      });
      const statusApiBase = computed(function () {
        return status.value && status.value.api_base ? ('NewsNow ' + status.value.api_base) : 'NewsNow';
      });
      const newsnowPort = computed(function () {
        const b = status.value && status.value.api_base || '';
        const m = /:(\d+)/.exec(b);
        return m ? m[1] : '5174';
      });
      const srcText = computed(function () {
        if (booting.value) return status.value && status.value.starting ? '数据源编译中' : '数据源启动中';
        if (status.value && status.value.server_running) return '数据源就绪';
        return '数据源未就绪';
      });
      const bootHint = computed(function () {
        const s = status.value || {};
        if (s.starting) {
          return '自带 NewsNow 实例（:' + newsnowPort.value + '）正在首次编译，约需 1 分钟，就绪后自动加载。';
        }
        return '自带 NewsNow 实例（:' + newsnowPort.value + '）正在拉起，就绪后自动加载。';
      });
      const srcClass = computed(function () {
        if (booting.value) return 'warn';
        return (status.value && status.value.server_running) ? 'ok' : 'err';
      });
      const srcTitle = computed(function () {
        const s = status.value || {};
        return [s.api_base || '', s.fallback_api_base ? ('兜底 ' + s.fallback_api_base) : '',
                s.newsnow_dir || ''].filter(Boolean).join('  |  ');
      });
      const emptyHint = computed(function () {
        return mode.value === 'merge'
          ? '选择要合并的源后点「合并查看」'
          : '在上方点击一个热榜源，查看它的热榜内容';
      });

      /* ---------- 高亮 / 展示 ---------- */
      function segments(text) {
        const t = String(text == null ? '' : text);
        const kw = keyword.value.trim();
        if (!kw) return [{ text: t, hit: false }];
        const lower = t.toLowerCase(), k = kw.toLowerCase();
        const out = [];
        let i = 0;
        for (;;) {
          const j = lower.indexOf(k, i);
          if (j < 0) { out.push({ text: t.slice(i), hit: false }); break; }
          if (j > i) out.push({ text: t.slice(i, j), hit: false });
          out.push({ text: t.slice(j, j + k.length), hit: true });
          i = j + k.length;
        }
        return out;
      }
      function rankClass(r) { return r >= 1 && r <= 3 ? ('r' + r) : ''; }
      function onIconError(e) { e.target.style.visibility = 'hidden'; }

      /* ---------- 剪贴板（iframe 里 clipboard API 可能被拦，带兜底） ---------- */
      function copyText(text) {
        const done = function () { say('已复制到剪贴板'); };
        if (navigator.clipboard && navigator.clipboard.writeText) {
          navigator.clipboard.writeText(text).then(done, function () { fallback(text, done); });
        } else { fallback(text, done); }
      }
      function fallback(text, done) {
        try {
          const ta = document.createElement('textarea');
          ta.value = text;
          ta.style.position = 'fixed'; ta.style.opacity = '0';
          document.body.appendChild(ta);
          ta.select();
          document.execCommand('copy');
          document.body.removeChild(ta);
          done();
        } catch (e) { say('复制失败，请手动选择文本'); }
      }
      function copyOne(h) { copyText(h.title); }
      function copyAll() { copyText(shown.value.map(function (h) { return h.title; }).join('\n')); }

      /* ---------- 数据加载 ---------- */
      function loadStatus() {
        return api('/api/newsnow/status').then(function (d) { status.value = d; return d; })
          .catch(function () { status.value = {}; return {}; });
      }

      function loadSources() {
        return api('/api/newsnow/sources').then(function (d) {
          sources.value = d.items || [];
          popular.value = (d.popular || []).filter(function (id) {
            return sources.value.some(function (s) { return s.id === id; });
          });
          if (!pinnedId.value) {
            const last = localStorage.getItem(LAST_KEY);
            const ok = sources.value.find(function (s) { return s.id === last && !s.disabled; });
            // 默认选中「常用源」里的第一个（微博）：按 column+名字排序时 ASCII 名（如 Freebuf）
            // 会排在中文名之前，直接取第一个会把冷门源当默认页，观感很差。
            const popId = (d.popular || [])[0];
            const pop = popId && sources.value.find(function (s) { return s.id === popId && !s.disabled; });
            const first = ok || pop || sources.value.find(function (s) { return !s.disabled && !s.redirect; });
            if (first) pinnedId.value = first.id;
          }
          return d;
        });
      }

      function applyCache(sid) {
        const d = localCache[sid];
        if (!d) return false;
        items.value = d.items || [];
        updated.value = d.updated_time || 0;
        mergeInfo.value = null;
        return true;
      }

      function showSource(sid, force) {
        if (!sid) return Promise.resolve();
        localCache[sid] = localCache[sid] || null;
        if (!force && applyCache(sid)) return Promise.resolve();
        loading.value = true;
        return api('/api/newsnow/hot?source=' + encodeURIComponent(sid) + '&limit=50' + (force ? '&force=1' : ''))
          .then(function (d) {
            localCache[sid] = d;
            if (force || activeId.value === sid) applyCache(sid);
          })
          .catch(function (e) { say('加载失败：' + e.message); })
          .finally(function () { loading.value = false; });
      }

      function pin(sid) {
        pinnedId.value = sid;
        localStorage.setItem(LAST_KEY, sid);
        hoverId.value = '';
        showSource(sid);
      }

      // 榜单列里点一项：单源=固定，聚合=勾选/取消。
      // 窄窗下榜单列是抽屉，单源选完自动收起（聚合要连着勾，留着）
      const sourcePanelOpen = ref(false);
      function pickSource(s) {
        if (!s || s.disabled) return;
        if (mode.value === 'single') pin(s.id); else togglePick(s.id);
        if (mode.value === 'single' && window.innerWidth <= 920) sourcePanelOpen.value = false;
      }

      function refresh() {
        if (mode.value === 'merge') return doMerge(true);
        return showSource(activeId.value, true);
      }

      function doMerge(force) {
        if (!pick.value.length) return Promise.resolve();
        merging.value = true;
        const qs = 'sources=' + encodeURIComponent(pick.value.join(','))
          + '&limit=30&sort=' + sortMode.value
          + '&keyword=' + encodeURIComponent(keyword.value.trim())
          + (force ? '&force=1' : '');
        return api('/api/newsnow/hot/batch?' + qs)
          .then(function (d) {
            items.value = d.items || [];
            mergeInfo.value = d;
            updated.value = Date.now();
            if (d.sources_failed && d.sources_failed.length) {
              say(d.sources_failed.length + ' 个源拉取失败，已跳过');
            }
          })
          .catch(function (e) { say('合并失败：' + e.message); })
          .finally(function () { merging.value = false; });
      }

      function setMode(m) {
        if (mode.value === m) return;
        mode.value = m;
        mergeInfo.value = null;
        if (m === 'merge') {
          items.value = [];
          if (!pick.value.length && popular.value.length) pick.value = popular.value.slice(0, 12);
        } else {
          items.value = [];
          if (pinnedId.value) showSource(pinnedId.value);
        }
      }

      function togglePick(id) {
        const i = pick.value.indexOf(id);
        if (i >= 0) pick.value.splice(i, 1); else pick.value.push(id);
      }
      function pickSet(ids) { pick.value = (ids || []).slice(); }

      /* ---------- 启动 / 轮询数据源就绪 ---------- */
      function kick() {
        kicking.value = true;
        api('/api/newsnow/warmup', { method: 'POST' })
          .then(function (d) { if (d && d.status) status.value = d.status; })
          .catch(function () {})
          .finally(function () { kicking.value = false; });
      }

      function startPoll() {
        booting.value = true;
        waited.value = 0;
        clearInterval(pollTimer);
        pollTimer = setInterval(function () {
          waited.value += 3;
          loadStatus().then(function (s) {
            if (s && s.server_running) {
              clearInterval(pollTimer);
              pollTimer = null;
              booting.value = false;
              loadSources().then(function () { showSource(pinnedId.value); });
            }
          });
        }, 3000);
      }

      function boot() {
        applyTheme();
        loadStatus().then(function (s) {
          // 注意顺序：pinnedId 是 loadSources() 里才定的，必须等它 resolve 再拉首个源，
          // 否则 showSource('') 直接返回、首屏永远是空的（实测踩过）。
          loadSources().then(function () {
            if (s && s.server_running) showSource(pinnedId.value);
            else { startPoll(); kick(); }
          });
        });
      }

      onMounted(boot);

      return {
        theme, toggleTheme, status, sources, popular, visibleSources, groupedSources, plainIds,
        showAlias, mode, sidebarCollapsed, toggleSidebar, pageHeading, pageSubtitle,
        sourcePanelOpen, pickSource,
        keyword, pinnedId, hoverId, activeId, curSource, items, updated,
        loading, merging, mergeInfo, pick, sortMode, toast, booting, waited, kicking,
        shown, listTitle, mergeMeta, updatedLabel, statusApiBase, newsnowPort,
        srcText, srcClass, srcTitle, emptyHint, bootHint, localCache,
        segments, rankClass, onIconError, copyOne, copyAll,
        pin, refresh, doMerge, setMode, togglePick, pickSet, kick,
      };
    },
  }).mount('#app');
})();
