/* 羊毛看板 · 前端逻辑
 * 分层铁律：前端只渲染接口 JSON 与交互状态，
 * **不做统计 / 聚合 / 日期比较 / 打分** —— 倒计时与优先级都由后端算好下发。
 */
const { createApp } = Vue;

const REWARD_TYPES = ['cash', 'discount', 'credit', 'points', 'token', 'gift'];
const KIND_LABELS = {
  bank: '银行', telecom: '运营商', ecom: '电商', ai: 'AI 订阅', local: '线下', other: '其他'
};
const REWARD_LABELS = {
  cash: '现金', discount: '折扣', credit: '额度', points: '积分', token: 'Token', gift: '实物'
};
const VERIFY_LABELS = { ok: '已核实', unverified: '待核实', rejected: '已失效' };
const STATUS_LABELS = {
  draft: '草稿', verified: '已确认', claimed: '已参与', done: '已到账',
  expired: '已过期', rejected: '已失效'
};
const ACTION_LABELS = {
  claim: '已参与', subscribe: '订阅', pay: '支付', redeem: '兑换', ledger: '到账'
};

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
      page: 'dash',
      pages: [
        { id: 'dash', label: '概览', icon: '📊', desc: '本月薅了多少、哪些快过期了' },
        { id: 'deals', label: '羊毛库', icon: '🧶', desc: '所有条目，可筛选可排序' },
        { id: 'drafts', label: '草稿箱', icon: '✉️', desc: '从邮件抽出来的待确认条目' },
        { id: 'ledger', label: '流水', icon: '💰', desc: '参与记录与实际到账' },
        { id: 'channels', label: '渠道', icon: '🏦', desc: '银行 / 运营商 / 电商 / AI 订阅' },
        { id: 'settings', label: '设置', icon: '⚙️', desc: '采集规则、通道状态、模型' }
      ],
      summary: {},
      deals: [],
      drafts: [],
      actions: [],
      channels: [],
      mailSources: [],
      llm: {},
      config: { source: 'imap', days: 30, limit: 30, prefer_llm: false, senders: [], keywords: [] },
      sendersText: '',
      keywordsText: '',
      filters: { q: '', status: '', channel_kind: '', sort: 'priority' },
      detail: null,
      confirmAmount: 0,
      collecting: false,
      toast: null,
      pasteOpen: false,
      pasteText: '',
      pasteBusy: false,
      rewardTypes: REWARD_TYPES
    };
  },
  computed: {
    currentPage() { return this.pages.find(p => p.id === this.page) || this.pages[0]; },
    draftCount() { return this.drafts.length; }
  },
  methods: {
    switchPage(id) {
      this.page = id;
      if (id === 'drafts') this.loadDrafts();
      if (id === 'ledger') this.loadActions();
      if (id === 'channels') this.loadChannels();
    },
    async loadAll() {
      try {
        const [s, d, dr, ch, ms, ll] = await Promise.all([
          api('/api/summary'), api('/api/deals?limit=200&sort=' + encodeURIComponent(this.filters.sort) +
            (this.filters.q ? '&q=' + encodeURIComponent(this.filters.q) : '') +
            (this.filters.status ? '&status=' + this.filters.status : '') +
            (this.filters.channel_kind ? '&channel_kind=' + this.filters.channel_kind : '')),
          api('/api/drafts'), api('/api/channels'), api('/api/mailsources'), api('/api/llm')
        ]);
        this.summary = s;
        this.deals = d.items;
        this.drafts = dr.items;
        this.channels = ch.items;
        this.mailSources = ms.items;
        this.llm = ll;
      } catch (e) { this.say('err', e.message); }
    },
    async loadDeals() {
      try {
        const q = '/api/deals?limit=200&sort=' + encodeURIComponent(this.filters.sort) +
          (this.filters.q ? '&q=' + encodeURIComponent(this.filters.q) : '') +
          (this.filters.status ? '&status=' + this.filters.status : '') +
          (this.filters.channel_kind ? '&channel_kind=' + this.filters.channel_kind : '');
        const d = await api(q);
        this.deals = d.items;
      } catch (e) { this.say('err', e.message); }
    },
    async loadDrafts() {
      try { this.drafts = (await api('/api/drafts')).items; }
      catch (e) { this.say('err', e.message); }
    },
    async loadActions() {
      try { this.actions = (await api('/api/actions')).items; }
      catch (e) { this.say('err', e.message); }
    },
    async loadChannels() {
      try { this.channels = (await api('/api/channels')).items; }
      catch (e) { this.say('err', e.message); }
    },
    async loadConfig() {
      try {
        const r = await api('/api/config');
        this.config = r.config;
        this.sendersText = (r.config.senders || []).join(', ');
        this.keywordsText = (r.config.keywords || []).join(', ');
      } catch (e) { this.say('err', e.message); }
    },
    async saveConfig() {
      const cfg = {
        source: this.config.source,
        days: Number(this.config.days) || 30,
        limit: Number(this.config.limit) || 30,
        prefer_llm: !!this.config.prefer_llm,
        senders: this.sendersText.split(',').map(s => s.trim()).filter(Boolean),
        keywords: this.keywordsText.split(',').map(s => s.trim()).filter(Boolean)
      };
      try {
        await api('/api/config', { method: 'POST', body: cfg });
        this.config = cfg;
        this.say('ok', '采集规则已保存');
      } catch (e) { this.say('err', e.message); }
    },
    async runCollect() {
      this.collecting = true;
      this.say('ok', '正在拉邮件并抽取，可能要几十秒…');
      try {
        const r = await api('/api/collect', { method: 'POST', body: {} });
        if (r.ok === false) { this.say('err', r.error || '采集失败'); }
        else {
          this.say('ok', `拉到 ${r.mails} 封，命中 ${r.hits} 封，新草稿 ${r.drafts} 条`);
          await this.loadAll();
          this.page = 'drafts';
        }
      } catch (e) { this.say('err', e.message); }
      finally { this.collecting = false; }
    },
    async scanNow() {
      try {
        const r = await api('/api/scan', { method: 'POST', body: {} });
        this.say('ok', `扫描完成：过期 ${r.result.expired} 条，新提醒 ${r.result.reminders} 条`);
        await this.loadAll();
      } catch (e) { this.say('err', e.message); }
    },
    async openDeal(id) {
      try {
        const r = await api('/api/deals/detail?id=' + id);
        this.detail = r.item;
        this.confirmAmount = 0;
      } catch (e) { this.say('err', e.message); }
    },
    async saveDetail() {
      try {
        await api('/api/deals/update?id=' + this.detail.id, { method: 'PATCH', body: this.detail });
        this.say('ok', '已保存');
        await this.loadAll();
        await this.openDeal(this.detail.id);
      } catch (e) { this.say('err', e.message); }
    },
    async verify(state) {
      try {
        await api('/api/deals/verify?id=' + this.detail.id, {
          method: 'POST',
          body: { verify_state: state, evidence_url: this.detail.evidence_url, verify_note: this.detail.verify_note }
        });
        this.say('ok', '核实状态已更新');
        await this.loadAll();
        await this.openDeal(this.detail.id);
      } catch (e) { this.say('err', e.message); }
    },
    async claim() {
      try {
        await api('/api/deals/claim?id=' + this.detail.id, { method: 'POST', body: { note: '' } });
        this.say('ok', '已标记为已参与');
        await this.loadAll();
        await this.openDeal(this.detail.id);
      } catch (e) { this.say('err', e.message); }
    },
    async confirm() {
      try {
        await api('/api/deals/confirm?id=' + this.detail.id, {
          method: 'POST', body: { amount: Number(this.confirmAmount) || 0 }
        });
        this.say('ok', '已确认到账');
        await this.loadAll();
        await this.openDeal(this.detail.id);
      } catch (e) { this.say('err', e.message); }
    },
    async removeDeal() {
      if (!confirm('确定删除这条？（可从数据库恢复）')) return;
      try {
        await api('/api/deals/delete?id=' + this.detail.id, { method: 'POST', body: {} });
        this.detail = null;
        this.say('ok', '已删除');
        await this.loadAll();
      } catch (e) { this.say('err', e.message); }
    },
    async promote(dr) {
      try {
        const r = await api('/api/drafts/promote?id=' + dr.id, { method: 'POST', body: {} });
        this.say('ok', '已入库，去「羊毛库」核实一下');
        await this.loadAll();
      } catch (e) { this.say('err', e.message); }
    },
    async reject(dr) {
      try {
        await api('/api/drafts/reject?id=' + dr.id, { method: 'POST', body: { note: '忽略' } });
        await this.loadDrafts();
      } catch (e) { this.say('err', e.message); }
    },
    openPaste() {
      this.pasteOpen = true;
      this.pasteText = this.pasteText || '';
    },
    async parsePaste(mode) {
      const text = (this.pasteText || '').trim();
      if (!text) { this.say('err', '先粘贴一段活动文本'); return; }
      this.pasteBusy = true;
      try {
        const r = await api('/api/drafts/paste', { method: 'POST', body: { text: text, mode: mode } });
        if (r.ok === false) { this.say('err', r.error || '没解析出优惠条目'); return; }
        this.say('ok', `解析出 ${r.count} 条草稿（${r.mode === 'llm' ? '模型' : '规则'}），确认一下再入库`);
        this.pasteOpen = false;
        this.pasteText = '';
        this.page = 'drafts';
        await this.loadAll();
      } catch (e) { this.say('err', e.message); }
      finally { this.pasteBusy = false; }
    },
    async newDeal() {
      this.detail = {
        id: null, title: '', channel_id: null, reward_type: 'cash', reward_amount: 0,
        reward_unit: '元', end_at: '', tags: '', reward_desc: '', eligibility: '',
        claim_url: '', note: '', evidence_url: '', verify_note: '', verify_state: 'unverified',
        status: 'draft', actions: []
      };
    },
    say(kind, text) {
      this.toast = { kind, text };
      clearTimeout(this._t);
      this._t = setTimeout(() => { this.toast = null; }, 4200);
    },
    kindLabel(k) { return KIND_LABELS[k] || k; },
    rewardLabel(t) { return REWARD_LABELS[t] || t; },
    verifyLabel(v) { return VERIFY_LABELS[v] || v; },
    statusLabel(s) { return STATUS_LABELS[s] || s; },
    actionLabel(k) { return ACTION_LABELS[k] || k; },
    moneyOf(v) {
      const n = Number(v) || 0;
      return n ? '¥' + n : '—';
    },
    // 收益显示统一走后端算好的 reward_label（原币种，不折算汇率）
    rewardOf(d) {
      return (d && d.reward_label) || '—';
    },
    fmtTime(iso) {
      if (!iso) return '';
      return String(iso).slice(0, 16).replace('T', ' ');
    },
    dotOf(days) {
      if (days === null || days === undefined) return 'off';
      if (days <= 1) return 'danger';
      if (days <= 3) return 'warn';
      return 'ok';
    },
    pctOf(v) {
      const max = Math.max.apply(null, (this.summary.by_kind || []).map(k => k.total).concat([1]));
      return Math.min(100, Math.round((Number(v) / max) * 100)) + '%';
    }
  },
  mounted() {
    this.loadAll();
    this.loadConfig();
  }
}).mount('#app');
