/* 食品安全助手 · 前端逻辑
 * 分层铁律：前端只渲染接口 JSON 与交互状态，
 * **不做统计 / 聚合 / 百分比 / 风险判定** —— 全部由后端算好下发。
 */
const { createApp } = Vue;

async function api(path, options = {}) {
  const opt = Object.assign({ headers: { 'Content-Type': 'application/json' } }, options);
  if (opt.body && typeof opt.body !== 'string') {
    opt.body = JSON.stringify(opt.body);
    opt.method = opt.method || 'POST';
  }
  const resp = await fetch(path, opt);
  let data = {};
  try { data = await resp.json(); } catch (e) { /* 非 JSON 响应 */ }
  if (!resp.ok || data.ok === false) {
    throw new Error(data.error || ('请求失败 ' + resp.status));
  }
  return data;
}

createApp({
  data() {
    return {
      page: 'scan',
      pages: [
        { id: 'scan', label: '识别', icon: '🍽️', desc: '上传食物照片，自动识别配料并算出营养与风险' },
        { id: 'nutrition', label: '营养查询', icon: '📊', desc: '按名称查成分库，换算克重与占每日参考摄入量' },
        { id: 'news', label: '安全资讯', icon: '📰', desc: '聚合食品安全新闻，可加关注词盯特定品类' },
        { id: 'records', label: '记录', icon: '🗂', desc: '识别历史与每日摄入累计' }
      ],
      health: {},
      dri: {},
      /* 识别 */
      preview: '',
      dragOver: false,
      scanning: false,
      result: null,
      hint: '',
      /* 营养 */
      nutriQuery: '',
      nutriGrams: '100',
      nutriSuggest: [],
      nutriResult: null,
      /* 资讯 */
      newsItems: [],
      newsSources: [],
      newsFetched: 0,
      newsQuery: '',
      newsLoading: false,
      watchlist: [],
      watchInput: '',
      /* 记录 */
      history: [],
      stats: { days: [] },
      toast: null,
      toastTimer: null
    };
  },
  computed: {
    currentPage() { return this.pages.find(p => p.id === this.page) || this.pages[0]; }
  },
  mounted() {
    this.loadHealth();
    this.loadDri();
    window.addEventListener('paste', this.onPaste);
  },
  beforeUnmount() {
    window.removeEventListener('paste', this.onPaste);
  },
  methods: {
    /* ── 通用 ─────────────────────────────────────────── */
    fmt(v) {
      if (v === null || v === undefined || v === '') return '—';
      const n = Number(v);
      if (!isFinite(n)) return '—';
      return Math.round(n * 10) / 10;
    },
    pctText(p) {
      if (p === null || p === undefined) return '—';
      return Math.round(p) + '%';
    },
    fmtTime(ts) {
      if (!ts) return '';
      if (typeof ts === 'number') {
        const d = new Date(ts * 1000);
        return d.toLocaleString('zh-CN', { month: '2-digit', day: '2-digit', hour: '2-digit', minute: '2-digit' });
      }
      return String(ts).replace('T', ' ').slice(0, 16);
    },
    sourceLabel(s) {
      return s === 'db' ? '成分库' : (s === 'llm' ? '模型估算' : '未知');
    },
    catClass(c) {
      const map = { '抽检通报': 'a', '召回预警': 'b', '标准法规': 'c', '食源性疾病': 'd',
                   '监管执法': 'e', '消费提示': 'f', '行业动态': 'g' };
      return map[c] || 'g';
    },
    riskLabel(risks) {
      const list = risks || [];
      if (!list.length) return '无风险';
      if (list.some(r => r.level === 'high')) return '高风险';
      if (list.some(r => r.level === 'mid')) return '中风险';
      return '轻微';
    },
    riskLevelClass(risks) {
      const list = risks || [];
      if (!list.length) return 'ok';
      if (list.some(r => r.level === 'high')) return 'st.rejected';
      if (list.some(r => r.level === 'mid')) return 'st.warn';
      return 'st.verified';
    },
    toastMsg(text, kind) {
      this.toast = { text, kind: kind || 'info' };
      if (this.toastTimer) clearTimeout(this.toastTimer);
      this.toastTimer = setTimeout(() => { this.toast = null; }, 4200);
    },
    switchPage(id) {
      this.page = id;
      if (id === 'news') { this.loadNews(); this.loadWatchlist(); }
      if (id === 'records') { this.loadHistory(); this.loadStats(); }
    },

    /* ── 健康 / DRI ──────────────────────────────────── */
    async loadHealth() {
      try { this.health = await api('/api/health'); } catch (e) { this.health = {}; }
    },
    async loadDri() {
      try {
        const d = await api('/api/dri');
        this.dri = d.dri || {};
      } catch (e) { this.dri = {}; }
    },

    /* ── 识别 ─────────────────────────────────────────── */
    pickFile() {
      if (!this.scanning && this.$refs.fileInput) this.$refs.fileInput.click();
    },
    onFile(ev) {
      const f = ev.target.files && ev.target.files[0];
      if (f) this.readFile(f);
      ev.target.value = '';
    },
    onDrop(ev) {
      this.dragOver = false;
      const f = ev.dataTransfer.files && ev.dataTransfer.files[0];
      if (f) this.readFile(f);
    },
    onPaste(ev) {
      const items = (ev.clipboardData && ev.clipboardData.items) || [];
      for (const it of items) {
        if (it.type && it.type.startsWith('image/')) {
          const f = it.getAsFile();
          if (f) { this.readFile(f); break; }
        }
      }
    },
    readFile(file) {
      if (!file.type || !file.type.startsWith('image/')) {
        this.toastMsg('请选择图片文件', 'error');
        return;
      }
      if (file.size > 16 * 1024 * 1024) {
        this.toastMsg('图片超过 16MB，请压缩后再传', 'error');
        return;
      }
      const reader = new FileReader();
      reader.onload = () => {
        this.preview = reader.result;
        this.analyze(this.preview);
      };
      reader.readAsDataURL(file);
    },
    async analyze(dataUrl) {
      if (!dataUrl) return;
      this.scanning = true;
      this.result = null;
      try {
        const r = await api('/api/analyze', { body: { image: dataUrl, hint: this.hint } });
        this.result = r;
        if (r.ok && r.is_food === false) this.toastMsg('没认出食物，换个角度再试', 'warn');
        else if (r.ok) this.toastMsg('识别完成', 'ok');
        this.loadHealth();
      } catch (e) {
        this.toastMsg(e.message || '识别失败', 'error');
      } finally {
        this.scanning = false;
      }
    },

    /* ── 营养查询 ─────────────────────────────────────── */
    async lookupNutrition() {
      const q = (this.nutriQuery || '').trim();
      if (!q) return;
      try {
        const grams = Math.max(1, Number(this.nutriGrams) || 100);
        this.nutriResult = await api('/api/nutrition?q=' + encodeURIComponent(q) + '&grams=' + grams);
      } catch (e) {
        this.nutriResult = { ok: false, query: q, error: e.message };
      }
      this.loadSuggest(q);
    },
    async loadSuggest(q) {
      try {
        const r = await api('/api/nutrition/search?q=' + encodeURIComponent(q) + '&limit=10');
        this.nutriSuggest = r.matches || [];
      } catch (e) { this.nutriSuggest = []; }
    },
    pickSuggestion(name) {
      this.nutriQuery = name;
      this.lookupNutrition();
    },

    /* ── 资讯 ─────────────────────────────────────────── */
    async loadNews(force) {
      this.newsLoading = true;
      try {
        const q = encodeURIComponent((this.newsQuery || '').trim());
        const r = await api('/api/news?q=' + q + (force ? '&refresh=1' : ''));
        this.newsItems = r.items || [];
        this.newsSources = r.sources || [];
        this.newsFetched = r.fetched_at || 0;
      } catch (e) {
        this.toastMsg(e.message || '新闻拉取失败', 'error');
      } finally {
        this.newsLoading = false;
      }
    },
    refreshNews() { this.loadNews(true); },
    openNews(n) {
      if (n.url) window.open(n.url, '_blank', 'noopener');
    },
    async loadWatchlist() {
      try {
        const r = await api('/api/news/watchlist');
        this.watchlist = r.watchlist || [];
      } catch (e) { this.watchlist = []; }
    },
    async addWatch() {
      const kw = (this.watchInput || '').trim();
      if (!kw) return;
      try {
        const r = await api('/api/news/watch', { body: { keyword: kw } });
        this.watchlist = r.watchlist || [];
        this.watchInput = '';
        this.toastMsg('已关注「' + kw + '」', 'ok');
      } catch (e) { this.toastMsg(e.message, 'error'); }
    },
    async removeWatch(w) {
      try {
        const r = await api('/api/news/watch/delete?id=' + w.id);
        this.watchlist = r.watchlist || [];
      } catch (e) { this.toastMsg(e.message, 'error'); }
    },

    /* ── 记录 ─────────────────────────────────────────── */
    async loadHistory() {
      try {
        const r = await api('/api/history?limit=100');
        this.history = r.items || [];
      } catch (e) { this.history = []; }
    },
    async loadStats() {
      try {
        const r = await api('/api/stats');
        this.stats = r || { days: [] };
      } catch (e) { this.stats = { days: [] }; }
    },
    async removeScan(h) {
      try {
        await api('/api/scan/delete?id=' + h.id);
        this.loadHistory();
        this.loadStats();
        this.toastMsg('已删除', 'ok');
      } catch (e) { this.toastMsg(e.message, 'error'); }
    },
    openScan(h) {
      this.page = 'records';
      this.result = {
        ok: true, is_food: true,
        dish: { name: h.dish_name, cuisine: h.cuisine, confidence: h.confidence,
                description: h.note || '', notes: '' },
        visible_issues: [],
        items: h.items || [], totals: h.totals || {}, dri: h.dri || {},
        risks: h.risks || [], advice: h.advice || [], allergens: h.allergens || [],
        completeness: h.completeness || 0,
        image_url: h.image_url || '',
        model: { provider: h.provider, model: h.model },
        elapsed_ms: h.elapsed_ms || 0
      };
      this.preview = h.image_url || '';
    }
  }
}).mount('#app');
