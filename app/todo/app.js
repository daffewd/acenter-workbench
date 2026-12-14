/* 待办事项 · Vue 3 前端逻辑
   前端由待办独立服务（:58004）直接托管，接口同源相对路径；
   统计与文案由后端算好，这里只做渲染与转发操作。 */
'use strict';

const { createApp } = Vue;

/* 每个模块一套强调色，注入到 --accent / --accent-deep / --accent-soft：
   accent = 图标与细线；deep = 实底胶囊（配白字，对比度达标）；soft = 浅色底与高亮环。 */
const THEMES = {
  tasks:   { accent: '#2f6bff', deep: '#1c4ed8', soft: '#eaf0ff' },   // 蓝 · 任务
  notes:   { accent: '#d08a10', deep: '#96600a', soft: '#fdf4e0' },   // 琥珀 · 笔记
  goals:   { accent: '#12a05c', deep: '#0a7444', soft: '#e6f6ee' },   // 绿 · 目标
  plans:   { accent: '#7c5cff', deep: '#5836dd', soft: '#f1edff' },   // 紫 · 计划
  dailies: { accent: '#e2603a', deep: '#b5401d', soft: '#fdeee7' },   // 橙红 · 打卡
  trips:   { accent: '#0d9488', deep: '#0a7a70', soft: '#e2f6f3' },   // 青 · 旅游
  timeline:{ accent: '#5b6b8c', deep: '#3d4a66', soft: '#eef1f7' },   // 石板灰蓝 · 时间线
};
const FALLBACK_THEME = { accent: '#6b6f77', deep: '#3f4248', soft: '#f0f0f2' };

/* 城市 → IATA 三字码：只用来拼机票查询链接，认不出就不生成链接（不猜）。
   用城市码（BJS/SHA/TYO/SEL/OSA）而不是具体机场码，查询结果才覆盖同城所有机场。 */
const AIR_CODES = {
  深圳: 'SZX', 香港: 'HKG', 广州: 'CAN', 澳门: 'MFM', 珠海: 'ZUH', 汕头: 'SWA',
  上海: 'SHA', 北京: 'BJS', 成都: 'CTU', 杭州: 'HGH', 南京: 'NKG', 武汉: 'WUH',
  西安: 'SIA', 重庆: 'CKG', 厦门: 'XMN', 青岛: 'TAO', 天津: 'TSN', 长沙: 'CSX',
  昆明: 'KMG', 三亚: 'SYX', 桂林: 'KWL', 乌鲁木齐: 'URC', 沈阳: 'SHE', 大连: 'DLC',
  郑州: 'CGO', 济南: 'TNA', 福州: 'FOC', 合肥: 'HFE', 南昌: 'KHN', 贵阳: 'KWE',
  南宁: 'NNG', 太原: 'TYN', 兰州: 'LHW', 哈尔滨: 'HRB', 长春: 'CGQ',
  台北: 'TPE', 高雄: 'KHH', 东京: 'TYO', 大阪: 'OSA', 札幌: 'SPK', 冲绳: 'OKA',
  首尔: 'SEL', 釜山: 'PUS', 曼谷: 'BKK', 清迈: 'CNX', 普吉: 'HKT',
  新加坡: 'SIN', 吉隆坡: 'KUL', 河内: 'HAN', 胡志明: 'SGN', 马尼拉: 'MNL',
  巴厘岛: 'DPS', 迪拜: 'DXB', 伦敦: 'LON', 巴黎: 'PAR', 罗马: 'ROM',
  悉尼: 'SYD', 墨尔本: 'MEL', 纽约: 'NYC', 洛杉矶: 'LAX', 旧金山: 'SFO',
};

/* 币种符号：前端只做显示，金额一律按行程原币记，不换算汇率 */
const CUR_SYM = {
  CNY: '¥', HKD: 'HK$', MOP: 'MOP$', TWD: 'NT$', USD: '$', JPY: '¥',
  EUR: '€', THB: '฿', SGD: 'S$', GBP: '£', KRW: '₩', MYR: 'RM', AUD: 'A$',
};

/* 任务节点（递归组件，模板见 index.html 的 #tpl-task-node）：
   一行任务 + 下钻面板；面板里的子任务仍是 task-node，所以能一层层往下钻。
   动作与展开状态都复用根实例（$root），不逐层透传。 */
const TaskNode = {
  name: 'task-node',
  props: { node: { type: Object, required: true }, depth: { type: Number, default: 0 } },
  computed: {
    /* 勾选框形状按层级区分：顶层圆 → 子任务圆角方 → 更深层级方角，避免每级都长一个样 */
    ckCls() {
      return [this.node.done ? 'done' : this.$root.ckClass(this.node),
              this.depth > 0 ? 'sm' : '',
              this.depth === 1 ? 'lv1' : (this.depth > 1 ? 'lv2' : '')];
    },
  },
  template: '#tpl-task-node',
};

async function api(path, method = 'GET', body) {
  const r = await fetch(path, {
    method,
    headers: body ? { 'Content-Type': 'application/json' } : {},
    body: body ? JSON.stringify(body) : undefined,
  });
  const j = await r.json().catch(() => ({ ok: false, msg: '响应异常' }));
  if (!j.ok) throw new Error(j.msg || '操作失败');
  return j;
}

/* 附件块（参考链接 + 图片）：同一个组件铺在任务 / 目标 / KR / 计划 / 季度 / 笔记 / 打卡上。
   compact = 只露一个小胶囊，点开是浮层（KR、季度、打卡这种一行放不下的位置用）。 */
const AttachBox = {
  name: 'attach-box',
  props: {
    node: { type: Object, required: true },
    otype: { type: String, required: true },
    oid: { type: [Number, String], required: true },
    compact: { type: Boolean, default: false },
  },
  data() { return { open: false, draft: null, pvTimer: null }; },
  computed: {
    linksN() { return (this.node.links || []).length; },
    imgsN() { return this.node.img_n || (this.node.images || []).length; },
    total() { return this.linksN + this.imgsN; },
  },
  mounted() { document.addEventListener('click', this.onDocClick); },
  unmounted() { document.removeEventListener('click', this.onDocClick); },
  methods: {
    onDocClick(e) {                       // 浮层点到外面就收起来
      if (this.open && this.$el && !this.$el.contains(e.target)) this.open = false;
    },
    toggle() {
      if (!this.compact) return;
      this.open = !this.open;
      if (this.open) this.$root.setPasteTarget(this.node, this.otype, this.oid);
    },
    openForm() {
      this.draft = { url: '', note: '', at: '', label: '', axis: false };
      if (this.compact) this.open = true;
      this.$root.setPasteTarget(this.node, this.otype, this.oid);
      this.$nextTick(() => {
        const el = this.$el.querySelector('.lf-url');
        if (el) el.focus();
      });
    },
    preview() {
      const d = this.draft;
      if (!d) return;
      clearTimeout(this.pvTimer);
      if (!d.note.trim() && !d.at) { d.label = ''; d.axis = false; return; }
      this.pvTimer = setTimeout(async () => {
        try {
          const j = await api('/time/preview', 'POST', { text: d.note, at: d.at });
          d.axis = !!j.axis;
          d.label = j.axis
            ? `会排进时间轴 · ${j.at_label}${j.note_text ? ' · ' + j.note_text : ''}`
            : '说明里没认出时间节点，会当成普通链接';
        } catch (e) { d.label = ''; }
      }, 320);
    },
    async save() {
      const d = this.draft;
      if (!d.url.trim()) { this.$root.showToast('先把链接填上'); return; }
      try {
        const j = await api(`/files/${this.otype}/${this.oid}/links`, 'POST',
                            { url: d.url, note: d.note, at: d.at });
        this.$root.applyFiles(this.node, j);
        this.draft = null;
        this.$root.showToast(j.links_timed.length ? '已加进时间轴' : '已添加链接');
      } catch (e) { this.$root.showToast(e.message); }
    },
  },
  template: '#tpl-attach',
};

// TaskNode 的模板里也用了 <attach-box>：子组件的模板只认自己 components 里注册的，
// 根实例上的局部注册管不到它，所以这里必须单独挂一次（否则标签原样留在 DOM 里）。
TaskNode.components = { AttachBox };

/* 行程详情面板（模板见 #tpl-trip-panel）：
   明细走 GET /trips/<id> 懒加载，缓存在 $root.tripDetail；这里只管呈现与转手动作。
   「哪天」的选中态存在 $root.tripSel，卡片收起再展开不会跳回全程。 */
const TripPanel = {
  name: 'trip-panel',
  props: { t: { type: Object, required: true } },
  data() {
    return {
      draft: {},                    // day_index → 快速添加输入框内容
      newTask: '', newTaskDue: '',
      newGrp: '证件', newCheck: '',
      openTask: true, openBudget: false, openCheck: false, openFly: false,
      fly: { from: '', to: '', d1: '', d2: '' },
      /* 静态地图（后端出图 + 缓存，key 不进前端） */
      map: null,            // /map/day/<id> 的返回
      imgErr: '',           // 图片本身加载失败
      mapW: 244,            // 图片宽度（按右栏实际宽度取档）
      _mapSig: '',          // 避免同参数重复请求
      keyDraft: '', keySaving: false, keyMsg: '',   // 没配 key 时直接在占位里填
    };
  },
  computed: {
    d() { return this.$root.tripDetail[this.t.id] || null; },
    sel() { return this.$root.tripSel[this.t.id] || 0; },
    days() { return this.d ? this.d.days : []; },
    /* 全程 = 所有天；选了某天就只铺那一天 */
    shown() {
      if (!this.d) return [];
      return this.sel ? this.d.days.filter(x => x.day_index === this.sel) : this.d.days;
    },
    /* 右栏「这一天」：只看当前范围（全程 / 某一天）里有地点的条目 */
    stops() {
      const out = [];
      this.shown.forEach(x => (x.items || []).forEach(it => {
        if (it.place) out.push(it);
      }));
      return out;
    },
    rangeMinutes() { return this.stops.reduce((s, it) => s + (it.minutes || 0), 0); },
    rangeCost() { return this.stops.reduce((s, it) => s + (it.cost || 0), 0); },
    rangeLabel() {
      if (!this.d) return '';
      if (!this.sel) return `${this.d.day_count} 天 · ${this.d.date_label}`;
      const x = this.d.days.filter(k => k.day_index === this.sel)[0];
      return x ? `D${x.day_index} · ${x.date.slice(5)} ${x.weekday}` : `D${this.sel}`;
    },
    /* 「在地图里打开」搜什么：第一个站点 + 目的地，比只搜城市更接近真实落点 */
    mapQuery() {
      const p = this.stops[0];
      return p ? `${p.place} ${this.t.dest || ''}`.trim() : (this.t.dest || this.t.title);
    },
    /* ---- 静态图三态：有图 / 要 key / 出错 ---- */
    mapImg() {
      return (!this.imgErr && this.map && this.map.img) ? this.map.img : '';
    },
    mapNeedKey() {
      return !!(this.map && this.map.need_key);
    },
    mapErr() {
      if (this.imgErr) return this.imgErr;
      if (!this.map || this.map.ok || this.map.need_key) return '';
      return this.map.msg || '地图出图失败';
    },
    /* 错误后面那行小字：腾讯的原始 status/message，出问题时能直接拿去查 */
    mapDetail() {
      return (this.map && !this.map.ok && !this.map.need_key) ? (this.map.detail || '') : '';
    },
    /* 额度小字：让「今天打了多少」一眼可见，不用去翻日志 */
    quotaLine() {
      const u = this.map && this.map.usage && this.map.usage.items;
      if (!u || this.mapNeedKey) return '';
      const s = u.staticmap || {}, g = u.suggestion || {};
      return `今日额度 静态图 ${s.used || 0}/${s.limit || 0} · 地点 ${g.used || 0}/${g.limit || 0}`;
    },
    /* 清单按组折叠：组的顺序跟常量走，常量里没有的组（旧数据/手改的）接在后面 */
    checkGroups() {
      if (!this.d) return [];
      const order = this.$root.checkGroupOpts;
      const map = {};
      (this.d.checklist || []).forEach(c => {
        const g = c.grp || '其他';
        if (!map[g]) map[g] = { g, items: [], open: 0 };
        map[g].items.push(c);
        if (!c.done) map[g].open++;
      });
      return order.filter(g => map[g]).map(g => map[g])
        .concat(Object.keys(map).filter(g => order.indexOf(g) < 0).map(g => map[g]));
    },
  },
  watch: {
    /* 换了行程（同一个组件复用）→ 机票查询的默认条件跟着换，别把上一趟的城市带过来 */
    't.id'() { this.resetFly(); this.map = null; this._mapSig = ''; },
    sel() { this.loadMap(); },
    d() { this.loadMap(); },
  },
  created() { this.resetFly(); },
  mounted() {
    this.loadTripDetailMap();
    this._onResize = () => this.pickMapW();
    window.addEventListener('resize', this._onResize);
  },
  unmounted() { window.removeEventListener('resize', this._onResize); },
  methods: {
    /* 图片宽度按右栏实际宽度取三档（244 / 320 / 480）：换档才重新出图，
       不至于拖一下窗口就把额度刷掉一轮 */
    pickMapW() {
      const el = this.$refs.side;
      const cw = el ? el.clientWidth - 24 : 244;
      const w = cw <= 262 ? 244 : (cw <= 372 ? 320 : 480);
      if (w !== this.mapW) { this.mapW = w; this.loadMap(); }
    },
    async loadTripDetailMap() {
      await this.$root.loadTripDetail(this.t.id);
      await this.$nextTick();
      this.pickMapW();
      this.loadMap();
    },
    /* 静态图：同一天同尺寸命中后端缓存，就不会真的打腾讯接口 */
    async loadMap(force) {
      if (!this.d) return;
      const sig = [this.t.id, this.sel, this.mapW,
                   (this.d.items || []).map(i => i.id + '~' + (i.place || '')).join('|')].join('#');
      if (!force && sig === this._mapSig) return;
      this._mapSig = sig;
      try {
        const r = await fetch(`/map/day/${this.t.id}?day=${this.sel || 0}`
                              + `&w=${this.mapW}&h=252` + (force ? '&force=1' : ''));
        const j = await r.json();
        this.imgErr = '';
        this.map = j;
      } catch (e) {
        this.map = { ok: false, msg: '地图接口不可用：' + e.message };
      }
    },
    onMapError() { this.imgErr = '地图图片加载失败'; },
    /* 没配 key 时的就地填写：存进 data/setting/map.json，key 只走服务端，不出现在前端 */
    async saveKey() {
      const k = (this.keyDraft || '').trim();
      if (!k || this.keySaving) return;
      this.keySaving = true; this.keyMsg = '';
      try {
        const r = await fetch('/map/config', {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({ key: k }),
        });
        const j = await r.json();
        if (!j.ok) throw new Error(j.msg || '保存失败');
        this.map = null; this._mapSig = ''; this.imgErr = '';
        await this.loadMap(true);
        const m = this.map || {};
        if (m.ok) { this.keyDraft = ''; this.keyMsg = ''; }
        else this.keyMsg = m.msg || 'key 已存，但出图失败';
      } catch (e) {
        this.keyMsg = '保存失败：' + e.message;
      } finally { this.keySaving = false; }
    },
    resetFly() {
      const t = this.t;
      this.$root.airCode(t.dest);      // 预热：让输入框的 datalist 匹配逻辑先跑一遍
      this.fly = { from: '深圳', to: t.dest || '', d1: t.start_date || '', d2: t.end_date || '' };
    },
    async addItem(n) {
      const v = (this.draft[n] || '').trim();
      if (!v) return;
      if (await this.$root.quickAddItem(this.t, n, v)) this.draft[n] = '';
    },
    async addTask() {
      const v = this.newTask.trim();
      if (!v) return;
      if (await this.$root.addTripTask(this.t, v, this.newTaskDue)) {
        this.newTask = ''; this.newTaskDue = '';
      }
    },
    async addCheck() {
      const v = this.newCheck.trim();
      if (!v) return;
      if (await this.$root.addCheck(this.t, this.newGrp, v)) this.newCheck = '';
    },
  },
  template: '#tpl-trip-panel',
};
TripPanel.components = { AttachBox };

createApp({
  components: { TaskNode, AttachBox, TripPanel },

  data() {
    return {
      loading: true,
      me: null,              // 工作台登录身份（GET /identity；null = 未登录或取不到）
      today: '',
      stats: { open: 0, today_due: 0, overdue: 0, completion: 0 },
      groups: [], tasks: [], goals: [], plans: [], dailies: [],
      dailyDoneToday: 0,
      notes: [], query: '',
      /* ---------- 旅游 ---------- */
      trips: [],             // 行程摘要（明细在 tripDetail 里懒加载）
      tripDetail: {},        // tripId → 详情（GET /trips/<id> 的结果）
      tripOpen: {},          // tripId → 卡片是否展开
      tripSel: {},           // tripId → 选中的天（0 = 全程）
      currencies: ['CNY', 'HKD', 'MOP', 'TWD', 'USD', 'JPY', 'EUR', 'THB', 'SGD', 'GBP'],
      tripStatusOpts: [
        { k: 'idea', label: '构想' }, { k: 'planning', label: '规划中' },
        { k: 'fixed', label: '已定档' }, { k: 'ongoing', label: '进行中' },
        { k: 'done', label: '已结束' },
      ],
      tripKindOpts: [
        { k: 'sight', label: '景点' }, { k: 'food', label: '餐饮' },
        { k: 'trans', label: '交通' }, { k: 'hotel', label: '住宿' },
        { k: 'shop', label: '购物' }, { k: 'act', label: '活动' },
        { k: 'other', label: '其他' },
      ],
      checkGroupOpts: ['证件', '衣物', '电子', '药品', '其他'],
      airCities: ['深圳', '香港', '广州', '上海', '北京', '成都', '杭州', '南京', '武汉',
                  '西安', '重庆', '厦门', '青岛', '天津', '长沙', '昆明', '三亚', '澳门',
                  '台北', '东京', '首尔', '曼谷', '新加坡', '大阪'],
      ai: { ready: false, provider: '', model: '', hint: '未读取到模型配置' },
      editor: null,          // 笔记编辑器 {id,title,content,pinned,ai_result,ai_model,ai_at}
      editorOrig: '',        // 打开时的 标题+正文 快照，用于判断是否有改动
      saving: false,
      aiBusy: '',            // 正在分析的模式 key
      aiModes: [
        { k: 'summary', label: '要点概要' },
        { k: 'todo', label: '提取待办' },
        { k: 'polish', label: '整理润色' },
      ],
      tab: 'tasks',
      /* 时间线（跨对象按日期汇总，数据全来自已有表，不新增录入） */
      tline: null,            // {today, items, counts, kinds, undated, range, ...}
      tlineLoading: false,
      tlineKind: '',          // ''=全部；task/goal/kr/plan/trip/link
      tlineScope: 'all',      // all / future / past
      tlineErr: '',
      tabs: [
        { k: 'tasks',   label: '任务', color: THEMES.tasks.accent },
        { k: 'timeline',label: '时间线', color: THEMES.timeline.accent },
        { k: 'notes',   label: '笔记', color: THEMES.notes.accent },
        { k: 'goals',   label: '目标', color: THEMES.goals.accent },
        { k: 'plans',   label: '计划', color: THEMES.plans.accent },
        { k: 'trips',   label: '旅游', color: THEMES.trips.accent },
        { k: 'dailies', label: '打卡', color: THEMES.dailies.accent },
      ],
      sideTab: 'overview',                // 右栏：概览 / 分组
      doneOpen: false,                    // 已完成区是否展开
      prios: [
        { k: 'high', label: '高' }, { k: 'mid', label: '中' }, { k: 'low', label: '低' },
      ],
      repeatOpts: [
        { k: '', label: '不重复' }, { k: 'daily', label: '每天' },
        { k: 'weekly', label: '每周' }, { k: 'monthly', label: '每月' },
        { k: 'yearly', label: '每年' },
      ],
      weekDays: [
        { v: 1, label: '一' }, { v: 2, label: '二' }, { v: 3, label: '三' }, { v: 4, label: '四' },
        { v: 5, label: '五' }, { v: 6, label: '六' }, { v: 7, label: '日' },
      ],
      /* 「每月」的常用间隔快捷：季度 = 每 3 个月，半年 = 每 6 个月 */
      quarterPresets: [
        { n: 3, label: '季度', tip: '每 3 个月一次' },
        { n: 6, label: '半年', tip: '每 6 个月一次' },
      ],
      repeatPreview: { label: '', next: '' },   // 「下次哪天」由后端算（/repeat/preview）
      repeatSeq: 0,
      grpFilter: 'all',
      expanded: {},                       // goal id -> 是否展开
      tOpen: {},                          // task id -> 是否下钻展开（详情 + 子任务）
      tlMode: {},                         // task id -> 子任务视图：true 时间线 / false 列表（空 = 有时间段就时间线）
      sheet: null,                        // {kind, title, form}
      toastMsg: '', toastTimer: null,
      /* 参考链接 / 图片 */
      viewer: null,           // 图片大图查看 {url, title}
      dragKey: '',            // 正在拖图片进来的附件块（otype:oid，高亮用）
      dragId: 0,              // 正在拖的任务 id（空 = 没在拖）
      dropId: 0,              // 当前悬停的目标任务 id（高亮「会成为它的子任务」）
      dropRoot: false,        // 是否悬在底部「移回顶层」区
      pasteTarget: null,      // Ctrl+V 粘贴截图的目标 {node, otype, oid}
      /* 进度条拖拽 */
      pgId: 0,                // 正在拖进度条的任务 id
      pgVal: 0,               // 拖拽中的临时进度（松手才落库）
      pgLastId: 0, pgLastT: 0,   // 上一次按下的任务/时间，用于识别双击
      pgSkip: false,          // 这一次按下属于双击的第二下 → 不提交（交给 pgClear）
      /* 行内改截止日：dueEditId = 正在编辑的任务 id，dueDraft = 输入框里的值 */
      dueEditId: 0,
      dueDraft: '',
    };
  },

  computed: {
    /* 侧栏底部身份：一律取工作台登录态（GET /identity）。
       取不到就显示「未登录」占位 —— 不写死名字，也不猜。 */
    meAvatar() {
      const n = (this.me && this.me.username) || '';
      return n ? Array.from(n.trim())[0].toUpperCase() : '?';
    },
    meName() { return (this.me && this.me.username) || '未登录'; },
    meSub() {
      if (!this.me) return '本地工作台';
      return (this.me.role === 'admin' ? '管理员' : '成员') + ' · 本地工作台';
    },
    meTip() {
      if (!this.me) return '未取到工作台登录态（直接打开本应用或会话已过期）';
      const t = (this.me.last_login_at || '').replace('T', ' ');
      return this.me.username + (this.me.role === 'admin' ? '（管理员）' : '')
        + (t ? '\n上次登录 ' + t : '');
    },
    accentStyle() {
      const t = THEMES[this.tab] || FALLBACK_THEME;
      return { '--accent': t.accent, '--accent-deep': t.deep, '--accent-soft': t.soft };
    },
    /* 任务弹窗里的参考链接草稿（保存时才落库，取消就整份丢） */
    linkRows() {
      return (this.sheet && this.sheet.form && this.sheet.form.links) || [];
    },
    linkCount() {
      return this.linkRows.filter(l => String(l.url || '').trim()).length;
    },
    navSub() {
      if (this.tab === 'tasks') return `${this.stats.open} 条进行中 · 完成率 ${this.stats.completion}%`;
      if (this.tab === 'timeline') {
        const d = this.tline;
        if (!d) return '任务 / 目标 / 行程 按日期铺成一条轴';
        return `今天 ${d.today_count} 条 · 逾期 ${d.overdue_count} 条 · 共 ${d.total} 个节点`;
      }
      if (this.tab === 'notes') {
        if (!this.notes.length) return '记想法、会议、灵感';
        return `${this.notes.length} 篇笔记 · ${this.ai.ready ? this.ai.model : 'AI 未配置'}`;
      }
      if (this.tab === 'goals') {
        const done = this.goals.filter(g => g.done).length;
        return `${done}/${this.goals.length} 个目标已达成`;
      }
      if (this.tab === 'plans') {
        const avg = this.plans.length
          ? Math.round(this.plans.reduce((s, p) => s + p.progress, 0) / this.plans.length) : 0;
        return `${this.plans.length} 个计划 · 平均 ${avg}%`;
      }
      if (this.tab === 'trips') {
        const n = this.trips.filter(t => t.status !== 'done').length;
        const next = this.trips.filter(t => t.countdown && t.today_day === 0)[0];
        return next ? `${n} 个行程 · ${next.title} ${next.countdown}` : `${n} 个行程`;
      }
      return `${this.dailies.length} 个习惯 · 今日 ${this.dailyDoneToday}/${this.dailies.length}`;
    },
    /* ---- 顶部 / 侧栏文案 ---- */
    pageTitle() {
      return { tasks: '今日任务', timeline: '时间线', notes: '笔记', goals: '目标',
               plans: '计划', trips: '旅游规划', dailies: '每日打卡' }[this.tab] || '';
    },
    eyebrow() {
      const m = { tasks: 'TASKS', timeline: 'TIMELINE', notes: 'NOTES', goals: 'GOALS',
                  plans: 'PLANS', trips: 'TRIPS', dailies: 'HABITS' };
      return `${m[this.tab] || ''} · ${this.today}`;
    },
    addLabel() {
      return { tasks: '新建任务', timeline: '新建任务', notes: '写笔记', goals: '新建目标',
               plans: '新建计划', trips: '新建行程', dailies: '新增打卡' }[this.tab] || '新建';
    },
    searchPlaceholder() {
      return { tasks: '搜索任务标题或备注', timeline: '搜索标题（任务 / 目标 / 行程）',
               notes: '搜索笔记标题与正文', goals: '搜索目标', plans: '搜索计划',
               trips: '搜索行程或目的地', dailies: '搜索打卡项' }[this.tab] || '搜索';
    },
    openCount() { return this.tasks.filter(t => !t.done).length; },
    planAvg() {
      return this.plans.length
        ? Math.round(this.plans.reduce((s, p) => s + p.progress, 0) / this.plans.length) : 0;
    },

    /* ---- 右栏 ---- */
    progress() {
      if (this.tab === 'tasks') return this.stats.completion;
      if (this.tab === 'plans') return this.planAvg;
      if (this.tab === 'dailies') return this.dailyPct;
      if (this.tab === 'goals') {
        return this.goals.length
          ? Math.round(this.goals.filter(g => g.done).length * 100 / this.goals.length) : 0;
      }
      if (this.tab === 'trips') {
        const b = this.trips.reduce((s, t) => s + (t.item_total || 0) + (t.task_total || 0), 0);
        const a = this.trips.reduce((s, t) => s + (t.item_done || 0) + (t.task_done || 0), 0);
        return b ? Math.round(a * 100 / b) : 0;
      }
      return null;
    },
    overview() {
      const o = [];
      if (this.tab === 'tasks') {
        o.push({ k: '进行中', v: this.stats.open });
        o.push({ k: '今日到期', v: this.stats.today_due, tone: 'warn' });
        o.push({ k: '已逾期', v: this.stats.overdue, tone: 'bad' });
        o.push({ k: '完成率', v: this.stats.completion + '%', tone: 'ok' });
        o.push({ k: '分组', v: this.groups.length });
      } else if (this.tab === 'notes') {
        o.push({ k: '笔记总数', v: this.notes.length });
        o.push({ k: '已置顶', v: this.notes.filter(n => n.pinned).length });
        o.push({ k: '已做 AI 分析', v: this.notes.filter(n => n.has_ai).length });
        o.push({ k: '模型', v: this.ai.ready ? (this.ai.model || '已就绪') : '未配置' });
      } else if (this.tab === 'goals') {
        const done = this.goals.filter(g => g.done).length;
        o.push({ k: '目标总数', v: this.goals.length });
        o.push({ k: '已达成', v: done, tone: 'ok' });
        o.push({ k: '进行中', v: this.goals.length - done });
        o.push({ k: '关联任务', v: this.goals.reduce((s, g) => s + (g.child_total || 0), 0) });
      } else if (this.tab === 'plans') {
        o.push({ k: '计划总数', v: this.plans.length });
        o.push({ k: '平均进度', v: this.planAvg + '%' });
        o.push({ k: '已完成', v: this.plans.filter(p => p.progress >= 100).length });
      } else if (this.tab === 'trips') {
        const sum = f => this.trips.reduce((s, t) => s + (t[f] || 0), 0);
        o.push({ k: '行程', v: this.trips.length });
        o.push({ k: '进行中', v: this.trips.filter(t => t.status !== 'done').length });
        o.push({ k: '行程条目', v: `${sum('item_done')}/${sum('item_total')}` });
        o.push({ k: '待办', v: `${sum('task_done')}/${sum('task_total')}` });
        const nk = sum('check_open');
        o.push({ k: '清单未勾', v: nk, tone: nk ? 'warn' : 'ok' });
      } else {
        o.push({ k: '打卡项', v: this.dailies.length });
        o.push({ k: '今日完成', v: this.dailyDoneToday });
        o.push({ k: '今日完成率', v: this.dailyPct + '%', tone: this.dailyPct >= 100 ? 'ok' : '' });
        o.push({ k: '最长连续',
                 v: this.dailies.reduce((m, d) => Math.max(m, d.streak || 0), 0) + ' 天' });
      }
      return o;
    },

    /* ---- 列表（统一带搜索 + 任务排除已完成） ---- */
    filteredTasks() {
      const q = this.query.trim().toLowerCase();
      return this.tasks.filter(t => !t.done
        && (this.grpFilter === 'all' || t.grp === this.grpFilter)
        && (!q || (t.title || '').toLowerCase().includes(q)
               || (t.note || '').toLowerCase().includes(q)));
    },
    filteredGoals() {
      const q = this.query.trim().toLowerCase();
      return this.goals.filter(g => !q || (g.title || '').toLowerCase().includes(q));
    },
    filteredPlans() {
      const q = this.query.trim().toLowerCase();
      return this.plans.filter(p => !q || (p.title || '').toLowerCase().includes(q));
    },
    filteredTrips() {
      const q = this.query.trim().toLowerCase();
      if (!q) return this.trips;
      return this.trips.filter(t => (t.title || '').toLowerCase().includes(q)
                                  || (t.dest || '').toLowerCase().includes(q));
    },
    filteredDailies() {
      const q = this.query.trim().toLowerCase();
      return this.dailies.filter(d => !q || (d.title || '').toLowerCase().includes(q));
    },
    doneTasks() { return this.tasks.filter(t => t.done); },
    doneCount() { return this.doneTasks.length; },
    dailyPct() {
      return this.dailies.length ? Math.round(this.dailyDoneToday * 100 / this.dailies.length) : 0;
    },
    filteredNotes() {
      const q = this.query.trim().toLowerCase();
      if (!q) return this.notes;
      return this.notes.filter(n =>
        (n.display_title || '').toLowerCase().includes(q) ||
        (n.content || '').toLowerCase().includes(q));
    },
    /* ---- 时间线 ---- */
    // 先按「范围 + 搜索」筛一遍，再数每一类有几条 —— 胶囊上的数字要跟着范围变，
    // 不能直接拿后端的总数（否则选「只看过去」时胶囊还写着 42）。
    tlineBase() {
      const d = this.tline;
      if (!d) return [];
      let items = d.items || [];
      if (this.tlineScope === 'future') items = items.filter(x => x.date >= d.today);
      else if (this.tlineScope === 'past') items = items.filter(x => x.date < d.today);
      const q = this.query.trim().toLowerCase();
      if (q) {
        items = items.filter(x => (x.title || '').toLowerCase().includes(q) ||
                                  (x.sub || '').toLowerCase().includes(q));
      }
      return items;
    },
    tlineCounts() {
      const by = {};
      this.tlineBase.forEach(x => { by[x.kind] = (by[x.kind] || 0) + 1; });
      return { all: this.tlineBase.length, byKind: by };
    },
    // 「全部」之外的可用类型：当前范围里还有条目的才列出来，避免一排 0
    tlineKindRows() {
      const defs = (this.tline && this.tline.kinds) || [];
      const by = this.tlineCounts.byKind;
      return defs.filter(k => by[k.k]).map(k => ({ k: k.k, label: k.label, n: by[k.k] }));
    },
    tlineItems() {
      if (!this.tline) return [];
      const kind = this.tlineKind;
      return kind ? this.tlineBase.filter(x => x.kind === kind) : this.tlineBase;
    },
    // 按月分组 + 在「今天」第一条之前插一条分隔线（跨月的今天也要插）
    tlineGroups() {
      const d = this.tline;
      if (!d) return [];
      const today = d.today;
      const groups = [];
      let cur = null, passedToday = false;
      this.tlineItems.forEach(it => {
        const key = String(it.date || '').slice(0, 7);
        if (!cur || cur.key !== key) {
          cur = { key: key, label: this.monthLabel(key), items: [] };
          groups.push(cur);
        }
        const row = Object.assign({}, it, { is_today: it.date === today });
        if (!passedToday && it.date >= today) { row.divider = '今天'; passedToday = true; }
        cur.items.push(row);
      });
      return groups;
    },
    tlineSpan() {
      const r = (this.tline && this.tline.range) || {};
      if (!r.min) return '—';
      return r.min.slice(0, 7) + ' ~ ' + r.max.slice(0, 7);
    },
    editorDirty() {
      return !!this.editor && this.snapshot(this.editor) !== this.editorOrig;
    },    editorState() {
      if (this.saving) return '保存中…';
      if (!this.editor) return '';
      if (this.editorDirty) return '未保存';
      return this.editor.id ? '已保存' : '新笔记';
    },
    /* 定时任务：单位文案 + 明细区是否展开 */
    repeatUnit() {
      const f = this.sheet && this.sheet.form && this.sheet.form.repeat;
      return { daily: '天', weekly: '周', monthly: '个月', yearly: '年' }[f && f.f] || '次';
    },
  },

  /* 弹窗里定时任务的任何改动都回后端问一句「下次哪天」（算法只留后端一份） */
  watch: {
    'sheet.form.repeat': { deep: true, handler() { this.previewRepeat(); } },
    'sheet.form.due'() { this.previewRepeat(); },
    // 换范围后原来选中的类型可能一条都没有了 → 自动退回「全部」，别留一个空列表
    tlineScope() {
      if (this.tlineKind && !this.tlineCounts.byKind[this.tlineKind]) this.tlineKind = '';
    },
  },

  created() {
    // 任务行拖拽用 pointer 事件自己实现（不用 HTML5 drag）：原生拖拽会被 Vue 的重渲染打断，
    // 也跟着浏览器的 DnD 实现飘；pointer 版本鼠标/触摸都一样，落点用 elementFromPoint 自己算。
    this._pd = null;                       // {id, x, y, moved}
    this._pdMove = this.onRowPointerMove.bind(this);
    this._pdUp = this.onRowPointerUp.bind(this);
  },

  methods: {
    /* 身份（对接工作台登录态）：失败不弹提示，静默降级成「未登录」。
       后端会带 wb_session 去问主进程 /api/auth/me，本服务不另存账号。 */
    async loadIdentity() {
      try {
        const j = await api('/identity');
        this.me = j.user || null;
      } catch (e) { this.me = null; }
    },

    /* ---------- 数据 ---------- */
    async reload() {
      const j = await api('/bootstrap');      this.today = j.today;
      this.stats = j.stats;
      this.groups = j.groups;
      this.tasks = j.tasks;
      this.goals = j.goals;
      this.plans = j.plans;
      // 计划的分组由 p.krs 现算：后端返回的 groups 是另一份对象，拖动滑块时两边会不同步
      this.plans.forEach(p => this.planSync(p));
      this.dailies = j.dailies;
      this.dailyDoneToday = j.daily_done_today;
      this.notes = j.notes || [];
      this.trips = j.trips || [];
      if (j.ai) this.ai = j.ai;
    },
    async refresh() {
      try {
        await this.reload();
        if (this.tab === 'timeline') await this.loadTimeline(true);   // 勾完任务回到时间线，节点状态要跟着变
      } catch (e) { this.showToast(e.message); }
    },
    async doRefresh() {
      await this.refresh();
      this.showToast('已刷新');
    },
    switchTab(k) {
      if (k !== this.tab) this.query = '';
      this.tab = k;
      const m = document.querySelector('.main');
      if (m) m.scrollTop = 0;
      if (k === 'timeline') this.loadTimeline();
    },

    /* ---------- 时间线 ----------
       一次把「有日期的对象」全捞回来（任务/目标/KR/计划KR/行程/节点链接），
       筛选与分组都在前端做 —— 数据量几百条，不值得为切筛选再打一次接口。 */
    async loadTimeline(force) {
      if (this.tlineLoading) return;
      if (this.tline && !force) return;
      this.tlineLoading = true;
      this.tlineErr = '';
      try {
        const j = await api('/timeline?limit=800');
        if (j && j.ok) this.tline = j;
        else this.tlineErr = (j && (j.msg || j.err)) || '时间线读取失败';
      } catch (e) {
        this.tlineErr = e.message || '时间线读取失败';
      } finally {
        this.tlineLoading = false;
      }
    },
    monthLabel(key) {
      if (!key) return '未定日期';
      const p = String(key).split('-');
      if (p.length < 2) return key;
      const t = this.tline && this.tline.today ? String(this.tline.today).slice(0, 7) : '';
      return `${p[0]} 年 ${parseInt(p[1], 10)} 月` + (key === t ? ' · 本月' : '');
    },
    setTlineKind(k) { this.tlineKind = (this.tlineKind === k ? '' : k); },
    gotoRef(it) {
      if (!it || !it.tab) return;
      this.switchTab(it.tab);
      if (it.kind === 'task' && it.ref_id) this.tOpen[it.ref_id] = true;
      if (it.kind === 'goal' && it.ref_id) this.expanded[it.ref_id] = true;
      if (it.kind === 'link' && it.extra && it.extra.url) {
        window.open(it.extra.url, '_blank', 'noopener');
      }
      this.showToast(`已切到「${{ tasks: '任务', goals: '目标', plans: '计划', trips: '旅游' }[it.tab] || it.tab}」`);
    },
    jumpGroup(g) { this.grpFilter = g; this.switchTab('tasks'); },
    countGroup(g) { return this.tasks.filter(t => !t.done && t.grp === g).length; },
    badge(k) {
      if (k === 'tasks') return this.tasks.filter(t => !t.done).length;
      if (k === 'timeline') return this.tline ? this.tline.today_count : 0;
      if (k === 'notes') return this.notes.length;
      if (k === 'goals') return this.goals.filter(g => !g.done).length;
      if (k === 'plans') return this.plans.length;
      if (k === 'trips') return this.trips.filter(t => t.status !== 'done').length;
      if (k === 'dailies') return this.dailies.filter(d => !d.today_done).length;
      return 0;
    },
    /* ---------- 任务 ---------- */
    ckClass(t) {
      return { done: t.done, 'p-high': !t.done && t.priority === 'high',
               'p-mid': !t.done && t.priority === 'mid' };
    },
    toggleTaskOpen(id) {
      if (this._suppressClick) { this._suppressClick = false; return; }   // 刚拖完，别顺手展开
      this.tOpen[id] = !this.tOpen[id];
      if (this.tOpen[id]) this.setPasteTarget(this.findTask(id), 'task', id);
    },
    async toggleTask(t) {
      t.done = !t.done;                                   // 乐观更新
      try {
        const j = await api(`/tasks/${t.id}/toggle`, 'POST');
        t.done = j.done;
        if (j.next) this.showToast(`已完成 · 下次 ${j.next.due.slice(5)}（${j.next.label}）`);
        else if (j.reverted) this.showToast(`已撤销 · 收回了续出的 ${j.reverted} 条任务`);
        await this.refresh();
        if (t.trip_id) this.loadTripDetail(t.trip_id, true);   // 行程面板里的勾选也要跟着变
      } catch (e) { t.done = !t.done; this.showToast(e.message); }
    },
    /* 🔔 单条提醒开关：点亮后这条任务到期时单独推一张飞书卡给我。
       后端在点亮的瞬间就同步发一张「已开启」的卡，所以这里能如实告诉用户
       到底发没发出去（飞书没配好 / 网络不通都会如实回来说，不假装成功）。 */
    async toggleBell(node) {
      if (this._bellBusy === node.id) return;              // 连点别发两张卡
      this._bellBusy = node.id;
      const want = !node.notify;
      node.notify = want;                                  // 乐观更新，铃铛先亮
      try {
        const j = await api(`/tasks/${node.id}/notify`, 'POST', { on: want });
        node.notify = !!j.notify;
        this.showToast(j.msg || (node.notify ? '已开启提醒' : '已关闭提醒'));
      } catch (e) {
        node.notify = !want;                               // 回滚，铃铛灭掉
        this.showToast(e.message);
      } finally {
        this._bellBusy = null;
      }
    },

    /* 定时任务置灰 / 恢复：点 🔁 那个标签切换。
       置灰后这条不算逾期（后端 overdue / 概览计数一起改），也不会再自动续出下一条；
       规则本身不删，再点一下原样恢复。 */
    async toggleRepeatOff(node) {
      if (!node.repeat_label) return;
      if (this._repBusy === node.id) return;
      this._repBusy = node.id;
      const want = !node.repeat_off;
      node.repeat_off = want;                              // 乐观更新，标签先灰
      try {
        await api(`/tasks/${node.id}`, 'PATCH', { repeat_off: want });
        await this.refresh();
        this.showToast(want ? `已取消定时「${node.repeat_label}」，不再算逾期` : '已恢复定时');
      } catch (e) {
        node.repeat_off = !want;                           // 回滚
        this.showToast(e.message);
      } finally {
        this._repBusy = null;
      }
    },

    /* ---------- 子任务两种视图：要么整块列表，要么整块时间线，不混着来 ----------
       时间线：全部子任务都进（有备注时间段的按 span 起止排，没 span 的按截止日垫后），
       绿点=已完成 / 蓝点=进行中 / 灰点=未完成；列表：全部走原来的 task-node 行。 */
    tlKids(node) {                          // 时间线排序用的 key：有 span 用开始时间，没有就按截止日
      const key = (c) => (c.span && c.span.start) || (c.due ? c.due + ' 23:59' : '9999-12-31 00:00');
      return (node.children || []).slice()
        .sort((a, b) => (key(a) < key(b) ? -1 : key(a) > key(b) ? 1 : a.id - b.id));
    },
    tlHas(node) { return (node.children || []).some(c => c.span); },   // 有时间段才值得切时间线
    tlOn(node) {                            // 没手动切过 → 有时间段就默认时间线
      const m = this.tlMode[node.id];
      return m === undefined ? this.tlHas(node) : !!m;
    },
    tlToggle(node) { this.tlMode[node.id] = !this.tlOn(node); },
    tlRest(node) {                          // 时间线模式：一条都不留给列表（原来会把没 span 的混在下面）
      const kids = node.children || [];
      return this.tlOn(node) ? [] : kids;
    },
    /* 时间线三色：灰未完成 / 蓝进行中（span 区间含当下）/ 绿已完成。和后端 span.phase 同源 */
    tlPhase(c) {
      if (c.done) return 'done';
      if (c.span && c.span.phase === 'doing') return 'doing';
      return 'todo';
    },
    tlPhaseText(c) {
      return { done: '已完成', doing: '进行中', todo: '未完成' }[this.tlPhase(c)];
    },
    /* 时间线里的时间列：有备注时间段显示区间，没有就退回截止日（不再空着） */
    tlTime(c) {
      if (c.span) return c.span.label;
      return c.due ? c.due.slice(5) : '无时间';
    },
    phaseText(node) {
      return { done: '已完成', doing: '进行中', todo: '未完成' }[(node.span || {}).phase] || '';
    },
    async clearDone() {
      try {
        const j = await api('/tasks/clear-done', 'POST');
        this.showToast(j.msg);
        await this.refresh();
      } catch (e) { this.showToast(e.message); }
    },

    /* ---------- 复制 ---------- */
    clip(s, n = 14) { return s.length > n ? s.slice(0, n) + '…' : s; },
    async copyTask(t) {
      const text = (t && t.title ? String(t.title) : '').trim();
      if (!text) { this.showToast('这条任务没有内容'); return; }
      let ok = false;
      try {                                   // 安全上下文（localhost/https）优先用异步剪贴板
        if (navigator.clipboard && window.isSecureContext) {
          await navigator.clipboard.writeText(text);
          ok = true;
        }
      } catch (e) { ok = false; }
      if (!ok) ok = this._copyLegacy(text);    // 局域网 IP 访问等非安全上下文走兜底
      this.showToast(ok ? `已复制：${this.clip(text)}` : '复制失败，请长按选中手动复制');
    },
    _copyLegacy(text) {
      try {
        const ta = document.createElement('textarea');
        ta.value = text;
        ta.setAttribute('readonly', '');
        ta.style.cssText = 'position:fixed;top:0;left:0;width:1px;height:1px;opacity:0;';
        document.body.appendChild(ta);
        ta.select();
        ta.setSelectionRange(0, ta.value.length);
        const ok = document.execCommand('copy');
        document.body.removeChild(ta);
        return ok;
      } catch (e) { return false; }
    },

    openAdd() {
      if (this.tab === 'tasks' || this.tab === 'timeline') this.openTaskAdd();
      else if (this.tab === 'notes') this.openNoteAdd();
      else if (this.tab === 'goals') this.openGoalAdd();
      else if (this.tab === 'plans') this.openPlanAdd();
      else if (this.tab === 'trips') this.openTripAdd();
      else this.openDailyAdd();
    },
    openTaskAdd() {
      this.sheet = { kind: 'task', title: '新建任务',
        form: { title: '', grp: this.grpFilter === 'all' ? '默认' : this.grpFilter,
                priority: 'mid', due: '', note: '', repeat: this.blankRepeat(),
                links: [this.blankLink()], _orig: [] } };
    },
    openSubTaskAdd(t) {
      // 子任务沿用父任务的分组与优先级，可再改
      this.sheet = { kind: 'task', title: `添加子任务 → ${t.title}`,
        form: { title: '', grp: t.grp, priority: t.priority, due: '', note: '',
                repeat: this.blankRepeat(), task_id: t.id,
                links: [this.blankLink()], _orig: [] } };
    },
    openTaskEdit(t) {
      const links = (t.links || []).map(f => ({
        key: 'e' + f.id, id: f.id, url: f.url,
        // 后端没填标题时会拿域名兜底，这里还原成「空」才不会把域名当成用户写的标题
        title: f.title && f.title !== f.host ? f.title : '',
        note: f.note || '', at: f.at || '',
        autoTitle: !(f.title && f.title !== f.host),
        orig: { url: f.url, title: f.title && f.title !== f.host ? f.title : '' },
      }));
      if (!links.some(l => !String(l.url || '').trim())) links.push(this.blankLink());
      this.sheet = { kind: 'task', title: '编辑任务',
        form: { id: t.id, title: t.title, grp: t.grp, priority: t.priority,
                due: t.due || '', note: t.note || '', repeat: this.blankRepeat(t.repeat),
                links, _orig: links.map(l => l.id).filter(Boolean) } };
    },
    async saveTask() {
      const f = this.sheet.form;
      // 表单里的 links 只是草稿，任务保存后再同步到 files 表（取消就整份丢掉）
      if (f.id) await api(`/tasks/${f.id}`, 'PATCH', f);
      else {
        const j = await api('/tasks', 'POST', f);
        f.id = j.id;
      }
      await this.syncTaskLinks(f);
      this.closeSheet();
      await this.refresh();
    },

    /* ---------- 任务弹窗里的参考链接（可多条 + 智能识别） ---------- */
    blankLink(url = '', title = '') {
      return { key: 'n' + Date.now().toString(36) + Math.random().toString(36).slice(2, 6),
               id: 0, url, title, note: '', at: '', orig: null, autoTitle: !title };
    },
    addLinkRow(url = '', title = '') {
      if (!this.sheet.form.links) this.sheet.form.links = [];
      const row = this.blankLink(url, title);
      this.sheet.form.links.push(row);
      return row;
    },
    delLinkRow(i) {
      const rows = this.sheet.form.links || [];
      rows.splice(i, 1);
      if (!rows.length) this.addLinkRow();      // 至少留一行空的，不然没地方粘
    },
    onLinkInput(i) {
      // 最后一行一有内容就再挂一行空的，边贴边加，不用每次点「添加链接」
      const rows = this.sheet.form.links || [];
      if (i === rows.length - 1 && String(rows[i].url || '').trim()) this.addLinkRow();
    },
    fullUrl(u) {
      let s = String(u || '').trim().replace(/^[<「『（(]+/, '');
      if (!s) return '';
      if (!/^[a-zA-Z][\w+.-]*:\/\//.test(s)) s = 'https://' + s;
      return s;
    },
    /* 从一段文字里挑网址：带协议的 / www. 开头 / 裸域名（认常见后缀）。
       两轮扫：先吃带协议的，把命中的字符挖成空格，再在剩下的文字里找裸域名，
       这样「一个链接 + 一句裸域名」混着贴也不会漏。 */
    extractUrls(text) {
      const t = String(text || '');
      const hits = [];
      const chars = t.split('');
      const proto = /(?:https?:\/\/|www\.)[^\s<>"'`，。；、：（）【】\[\]{}]+/gi;
      let m;
      while ((m = proto.exec(t))) {
        hits.push({ s: m[0], i: m.index });
        for (let k = m.index; k < m.index + m[0].length; k++) chars[k] = ' ';
      }
      const bare = /\b[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?(?:\.[a-z0-9-]{1,63})*\.(?:com|cn|net|org|hk|io|gov|edu|co|me|top|xyz|ai|app|dev|info|tv|cc)\b(?:\/[^\s<>"'`，。；、：（）【】\[\]{}]*)?/gi;
      const rest = chars.join('');
      while ((m = bare.exec(rest))) hits.push({ s: m[0], i: m.index });
      hits.sort((a, b) => a.i - b.i);
      const out = [];
      hits.forEach(h => {
        const u = this.fullUrl(String(h.s).replace(/[.,;:!?、。；，：）)】\]}>"'`]+$/, ''));
        if (u && u.length > 10 && !out.includes(u)) out.push(u);
      });
      return out;
    },
    guessTitle(u) {
      try {
        const U = new URL(this.fullUrl(u));
        const host = U.hostname.replace(/^www\./, '');
        const seg = (U.pathname.split('/').filter(Boolean).pop() || '')
          .replace(/\.(html?|php|aspx?|jsp)$/i, '');
        if (!seg) return host;
        let s = seg;
        try { s = decodeURIComponent(seg); } catch (e) { /* 解不开就用原样 */ }
        s = s.replace(/[-_]+/g, ' ').trim().slice(0, 40);
        return s ? `${host} · ${s}` : host;
      } catch (e) { return ''; }
    },
    tidyLink(l) {
      const u = String(l.url || '').trim();
      const prev = (l.orig && l.orig.url) || '';
      l.url = u ? this.fullUrl(u) : '';
      if (!l.url) { l.title = ''; return; }
      // 地址跟打开时不一样 = 用户改了地址，旧标题已经对不上，重算；
      // 地址没动就只在标题空着时补一个
      const changed = prev && this.fullUrl(prev) !== l.url;
      if (changed || l.autoTitle) l.title = this.guessTitle(l.url);
    },
    onTitleInput(l) { l.autoTitle = false; },
    onLinkPaste(ev, i) {
      const text = (ev.clipboardData && ev.clipboardData.getData('text')) || '';
      const urls = this.extractUrls(text);
      if (!urls.length) return;                 // 没认出网址 → 走默认粘贴
      ev.preventDefault();
      const rows = this.sheet.form.links || [];
      const have = new Set(rows.map(r => this.fullUrl(r.url)).filter(Boolean));
      const fresh = urls.filter(u => !have.has(u));
      if (!fresh.length) { this.showToast('这些链接已经加过了'); return; }
      let k = 0;
      const cur = rows[i];
      if (cur && !String(cur.url || '').trim()) {
        cur.url = fresh[k++];
        if (!String(cur.title || '').trim()) cur.title = this.guessTitle(cur.url);
      }
      for (; k < fresh.length; k++) this.addLinkRow(fresh[k], this.guessTitle(fresh[k]));
      if (!(this.sheet.form.links || []).some(r => !String(r.url || '').trim())) this.addLinkRow();
      this.showToast(fresh.length > 1 ? `认出 ${fresh.length} 条链接` : '已认出链接');
    },
    /* 把草稿同步进 files 表：新增 POST、改地址 = 删了重建（后端 PATCH 不动 url）、删掉的行 DELETE */
    async syncTaskLinks(f) {
      const tid = f.id;
      if (!tid) return;
      const keep = new Set(), seenUrl = new Set();
      try {
        for (const r of (f.links || [])) {
          const url = this.fullUrl(r.url);
          if (!url || seenUrl.has(url)) continue;
          seenUrl.add(url);
          const title = String(r.title || '').trim();
          const origUrl = (r.orig && r.orig.url) || '';
          const origTitle = (r.orig && r.orig.title) || '';
          if (r.id) {
            keep.add(r.id);
            if (url !== origUrl) {
              await api(`/files/${r.id}`, 'DELETE');
              await api(`/files/task/${tid}/links`, 'POST', { url, title, note: r.note || '' });
            } else if (title !== origTitle) {
              await api(`/files/${r.id}`, 'PATCH', { title });
            }
            continue;
          }
          await api(`/files/task/${tid}/links`, 'POST', { url, title, note: r.note || '' });
        }
        for (const id of (f._orig || [])) {
          if (!keep.has(id)) await api(`/files/${id}`, 'DELETE');
        }
      } catch (e) {
        this.showToast('链接没存全：' + e.message);
      }
    },

    /* ---------- 定时任务 ---------- */
    blankRepeat(rule) {
      const r = rule || {};
      return { f: r.f || '', n: r.n || 1,
               byday: Array.isArray(r.byday) ? r.byday.slice() : [],
               md: typeof r.md === 'number' ? r.md : 0,
               until: r.until || '' };
    },
    /* 日期字符串 → ISO 周几（1=周一 … 7=周日），算不出来给 1 */
    isoWeekday(dateStr) {
      const [y, m, d] = String(dateStr || '').split('-').map(Number);
      if (!y || !m || !d) return 1;
      return ((new Date(y, m - 1, d).getDay() + 6) % 7) + 1;
    },
    setRepeatFreq(k) {
      const f = this.sheet.form.repeat;
      if (f.f === k) return;                       // 取消重复用「不重复」，不靠再点一次
      f.f = k;
      if (!k) { f.n = 1; f.byday = []; f.md = 0; f.until = ''; return; }
      // 定时任务要有基准日：截止日期空着就先填今天，第一次到期就从今天算
      if (!this.sheet.form.due) this.sheet.form.due = this.today;
      const due = this.sheet.form.due;
      f.n = f.n || 1;
      if (k === 'weekly' && !f.byday.length) f.byday = [this.isoWeekday(due)];
      if (k === 'monthly' && !f.md) f.md = Number(String(due).slice(8, 10)) || 1;
      if (k !== 'weekly') f.byday = [];
      if (k !== 'monthly') f.md = 0;
      // 小窗口里弹窗本来就在滚动：选中频率后把刚展开的明细滚进可视区
      this.$nextTick(() => {
        const el = document.querySelector('.modal .rep-line');
        if (el && el.scrollIntoView) el.scrollIntoView({ block: 'nearest' });
      });
    },
    /* 间隔步进器：每 − 1 ＋ 个月（1~365，够「每 3 个月」「每 2 周」这种） */
    bumpRepeatN(d) {
      const f = this.sheet.form.repeat;
      const cur = Number(f.n) || 1;
      f.n = Math.min(365, Math.max(1, cur + d));
    },
    fixRepeatN() {
      const f = this.sheet.form.repeat;
      const n = Math.round(Number(f.n));
      f.n = Number.isFinite(n) ? Math.min(365, Math.max(1, n)) : 1;
    },
    toggleRepeatDay(d) {
      const f = this.sheet.form.repeat;
      const i = f.byday.indexOf(d);
      if (i >= 0) {
        if (f.byday.length === 1) return;          // 至少留一天，否则这条规则没有意义
        f.byday.splice(i, 1);
      } else {
        f.byday.push(d);
        f.byday.sort((a, b) => a - b);
      }
    },
    setMonthEnd() {
      const f = this.sheet.form.repeat;
      f.md = f.md === -1 ? 1 : -1;                 // 再点一次回到「指定日」
    },
    async previewRepeat() {
      const form = this.sheet && this.sheet.form;
      const f = form && form.repeat;
      const seq = ++this.repeatSeq;
      if (!f || !f.f) { this.repeatPreview = { label: '', next: '' }; return; }
      try {
        const j = await api('/repeat/preview', 'POST', { repeat: f, due: form.due || '' });
        if (seq === this.repeatSeq) this.repeatPreview = { label: j.label || '', next: j.next || '' };
      } catch (e) { /* 预览失败不影响保存 */ }
    },
    async delTask(t) {
      try {
        await api(`/tasks/${t.id}`, 'DELETE');
        await this.refresh();
      } catch (e) { this.showToast(e.message); }
    },
    async delTaskFromSheet() {
      try {
        await api(`/tasks/${this.sheet.form.id}`, 'DELETE');
        this.closeSheet();
        await this.refresh();
      } catch (e) { this.showToast(e.message); }
    },

    /* ---------- OKR：目标 KR / 计划 KR ---------- */
    /* 拖动滑条时先在本地按同一口径（权重加权平均）算父级进度，松手再落库刷新 */
    krAvg(items) {
      if (!items || !items.length) return 0;
      let tw = 0, got = 0;
      items.forEach(k => {
        const w = Math.max(1, Number(k.weight) || 1);
        tw += w;
        got += w * Math.max(0, Math.min(100, Number(k.progress) || 0));
      });
      return tw ? Math.round(got / tw) : 0;
    },
    krSet(k, v) {
      k.progress = Math.max(0, Math.min(100, Math.round(Number(v) || 0)));
      k.done = k.progress >= 100;
    },
    goalSync(g) {
      g.kr_total = g.krs.length;
      g.kr_done = g.krs.filter(k => k.progress >= 100).length;
      g.progress = g.done ? 100 : this.krAvg(g.krs);
      const nxt = g.krs.find(k => k.progress < 100);
      g.next_kr = nxt ? nxt.title : '';
    },
    planSync(p) {
      const qs = p.quarters || [];
      p.auto_src = p.krs.length ? 'kr' : (qs.length ? 'quarter' : '');
      p.auto = !!p.auto_src;
      if (p.auto_src === 'kr') p.progress = this.krAvg(p.krs);
      else if (p.auto_src === 'quarter') p.progress = this.krAvg(qs);
      const groups = [];
      p.krs.forEach(k => {
        const key = (k.objective || '').trim();
        let g = groups.find(x => x.objective === key);
        if (!g) { g = { objective: key, items: [] }; groups.push(g); }
        g.items.push(k);
      });
      groups.forEach(g => { g.pct = this.krAvg(g.items); });
      p.groups = groups;
    },
    onGoalKRInput(g, k, v) { this.krSet(k, v); this.goalSync(g); },
    async commitGoalKR(g, k) {
      try {
        await api(`/goal-krs/${k.id}`, 'PATCH', { progress: k.progress });
        await this.refresh();
      } catch (e) { this.showToast(e.message); await this.refresh(); }
    },
    async toggleGoalKR(g, k) {
      this.krSet(k, k.progress >= 100 ? 0 : 100);
      this.goalSync(g);
      await this.commitGoalKR(g, k);
    },
    async addGoalKR(g) {
      const title = (g._kr || '').trim();
      if (!title) return;
      try {
        await api(`/goals/${g.id}/krs`, 'POST', { title, due: g._krDue || '', progress: 0 });
        g._kr = '';
        g._krDue = '';
        await this.refresh();
      } catch (e) { this.showToast(e.message); }
    },
    async delGoalKR(g, k) {
      try {
        await api(`/goal-krs/${k.id}`, 'DELETE');
        await this.refresh();
      } catch (e) { this.showToast(e.message); }
    },
    onPlanKRInput(p, k, v) { this.krSet(k, v); this.planSync(p); },
    async commitPlanKR(p, k) {
      try {
        await api(`/plan-krs/${k.id}`, 'PATCH', { progress: k.progress });
        await this.refresh();
      } catch (e) { this.showToast(e.message); await this.refresh(); }
    },
    async togglePlanKR(p, k) {
      this.krSet(k, k.progress >= 100 ? 0 : 100);
      this.planSync(p);
      await this.commitPlanKR(p, k);
    },
    async addPlanKR(p) {
      const title = (p._kr || '').trim();
      if (!title) return;
      try {
        await api(`/plans/${p.id}/krs`, 'POST',
                  { title, objective: (p._objective || '').trim(), progress: 0 });
        p._kr = '';
        await this.refresh();
      } catch (e) { this.showToast(e.message); }
    },
    async delPlanKR(p, k) {
      try {
        await api(`/plan-krs/${k.id}`, 'DELETE');
        await this.refresh();
      } catch (e) { this.showToast(e.message); }
    },

    /* ---------- KR 权重（1→2→3 循环，参与总进度加权） ---------- */
    bumpWeight(k) {
      const w = Number(k.weight) || 1;
      k.weight = w >= 3 ? 1 : w + 1;
      return k.weight;
    },
    async bumpGoalKRWeight(g, k) {
      const w = this.bumpWeight(k);
      this.goalSync(g);
      try {
        await api(`/goal-krs/${k.id}`, 'PATCH', { weight: w });
        await this.refresh();
      } catch (e) { this.showToast(e.message); await this.refresh(); }
    },
    async bumpPlanKRWeight(p, k) {
      const w = this.bumpWeight(k);
      this.planSync(p);
      try {
        await api(`/plan-krs/${k.id}`, 'PATCH', { weight: w });
        await this.refresh();
      } catch (e) { this.showToast(e.message); await this.refresh(); }
    },

    /* ---------- 计划季度拆解 ---------- */
    async addQuarter(p) {
      try {
        const j = await api(`/plans/${p.id}/quarters`, 'POST', {});
        this.showToast(`已添加 ${j.quarter}`);
        await this.refresh();
      } catch (e) { this.showToast(e.message); }
    },
    onQuarterInput(p, q, v) {
      q.progress = Math.max(0, Math.min(100, Math.round(Number(v) || 0)));
      q.done = q.progress >= 100;
      this.planSync(p);
    },
    async commitQuarter(p, q) {
      try {
        await api(`/plan-quarters/${q.id}`, 'PATCH', { progress: q.progress });
        await this.refresh();
      } catch (e) { this.showToast(e.message); await this.refresh(); }
    },
    async saveQuarter(p, q) {
      try {
        await api(`/plan-quarters/${q.id}`, 'PATCH', { summary: q.summary || '' });
        await this.refresh();
      } catch (e) { this.showToast(e.message); }
    },
    async delQuarter(p, q) {
      try {
        await api(`/plan-quarters/${q.id}`, 'DELETE');
        await this.refresh();
      } catch (e) { this.showToast(e.message); }
    },

    /* ---------- 目标 ---------- */
    toggleExpand(id) { this.expanded[id] = !this.expanded[id]; },
    async toggleGoal(g) {
      g.done = !g.done;
      try {
        await api(`/goals/${g.id}`, 'PATCH', { done: g.done });
        await this.refresh();
      } catch (e) { g.done = !g.done; this.showToast(e.message); }
    },
    openGoalAdd() {
      this.sheet = { kind: 'goal', title: '新建目标',
        form: { title: '', expect_date: '' } };
    },
    openGoalTaskAdd(g) {
      this.sheet = { kind: 'task', title: `关联任务 → ${g.title}`,
        form: { title: '', grp: '默认', priority: 'mid', due: '', note: '',
                repeat: this.blankRepeat(), goal_id: g.id } };
    },
    openGoalEdit(g) {
      this.sheet = { kind: 'goal', title: '编辑目标',
        form: { id: g.id, title: g.title, expect_date: g.expect_date || '' } };
    },
    async saveGoal() {
      const f = this.sheet.form;
      let newId = 0;
      if (f.id) await api(`/goals/${f.id}`, 'PATCH', f);
      else newId = (await api('/goals', 'POST', f)).id;
      this.closeSheet();
      await this.refresh();
      if (newId) this.expanded[newId] = true;     // 新建后直接展开，顺手就能拆 KR
    },
    async delGoal(g) {
      try {
        const j = await api(`/goals/${g.id}`, 'DELETE');
        this.showToast(j.msg);
        await this.refresh();
      } catch (e) { this.showToast(e.message); }
    },
    async delGoalFromSheet() {
      await this.delGoal({ id: this.sheet.form.id });
      this.closeSheet();
    },

    /* ---------- 计划 ---------- */
    openPlanAdd() {
      this.sheet = { kind: 'plan', title: '新建计划',
        form: { title: '', progress: 0 } };
    },
    openPlanEdit(p) {
      this.sheet = { kind: 'plan', title: '编辑计划',
        form: { id: p.id, title: p.title, progress: p.progress } };
    },
    async savePlan() {
      const f = this.sheet.form;
      if (f.id) await api(`/plans/${f.id}`, 'PATCH', f);
      else await api('/plans', 'POST', f);
      this.closeSheet();
      await this.refresh();
    },
    async setPlanProgress(p, v) {
      const old = p.progress;
      p.progress = Number(v);
      try {
        await api(`/plans/${p.id}`, 'PATCH', { progress: p.progress });
      } catch (e) { p.progress = old; this.showToast(e.message); }
    },
    async delPlan(p) {
      try {
        await api(`/plans/${p.id}`, 'DELETE');
        await this.refresh();
      } catch (e) { this.showToast(e.message); }
    },
    async delPlanFromSheet() {
      await this.delPlan({ id: this.sheet.form.id });
      this.closeSheet();
    },

    /* ---------- 打卡 ---------- */
    openDailyAdd() {
      this.sheet = { kind: 'daily', title: '新建打卡',
        form: { title: '', icon: '🔁' } };
    },
    async saveDaily() {
      await api('/dailies', 'POST', this.sheet.form);
      this.closeSheet();
      await this.refresh();
    },
    async checkin(d) {
      d.today_done = !d.today_done;                        // 乐观更新
      try {
        const j = await api(`/dailies/${d.id}/checkin`, 'POST');
        d.today_done = j.done;
        d.streak = j.streak;
        this.dailyDoneToday = j.done_today;
      } catch (e) { d.today_done = !d.today_done; this.showToast(e.message); }
    },
    async delDailyAsk(d) {
      // iOS 风格确认：连点两次标题删除（第一次提示）
      if (this._delArm === d.id) {
        this._delArm = null;
        try {
          await api(`/dailies/${d.id}`, 'DELETE');
          this.showToast('已删除');
          await this.refresh();
        } catch (e) { this.showToast(e.message); }
      } else {
        this._delArm = d.id;
        this.showToast(`再点一次「${d.title}」确认删除`);
        clearTimeout(this._delTimer);
        this._delTimer = setTimeout(() => { this._delArm = null; }, 2500);
      }
    },

    /* ---------- 笔记（备忘录式：进入即编辑，退出即保存） ---------- */
    snapshot(e) { return `${e.title || ''}\u0000${e.content || ''}`; },
    openNoteAdd() {
      this.editor = { id: 0, title: '', content: '', pinned: false,
                      ai_result: '', ai_model: '', ai_at: '',
                      links: [], links_timed: [], links_plain: [], images: [], file_n: 0, img_n: 0 };
      this.editorOrig = this.snapshot(this.editor);
    },
    openNote(n) {
      this.editor = { id: n.id, title: n.title || '', content: n.content || '',
                      pinned: !!n.pinned, ai_result: n.ai_result || '',
                      ai_model: n.ai_model || '', ai_at: n.ai_at || '',
                      links: n.links || [], links_timed: n.links_timed || [],
                      links_plain: n.links_plain || [], images: n.images || [],
                      file_n: n.file_n || 0, img_n: n.img_n || 0 };
      this.editorOrig = this.snapshot(this.editor);
    },
    async closeNote() {
      if (this.editorDirty) await this.saveNote();
      this.editor = null;
      this.aiBusy = '';
    },
    async doneNote() {
      // 点「完成」：先落库，再退回列表（保存失败则留在编辑器）
      if (this.saving) return;
      if (this.editorDirty) {
        await this.saveNote();
        if (this.editorDirty) return;
        this.showToast('已保存');
      }
      this.editor = null;
      this.aiBusy = '';
    },
    async saveNote() {
      const e = this.editor;
      if (!e) return;
      if (!e.title.trim() && !e.content.trim()) {     // 空笔记不落库
        this.editor = null;
        return;
      }
      this.saving = true;
      try {
        const body = { title: e.title, content: e.content };
        const j = e.id ? await api(`/notes/${e.id}`, 'PATCH', body)
                       : await api('/notes', 'POST', body);
        e.id = j.note.id;
        this.editorOrig = this.snapshot(e);
        await this.refresh();
      } catch (err) { this.showToast(err.message); } finally { this.saving = false; }
    },
    async togglePin() {
      const e = this.editor;
      if (!e || !e.id) return;
      try {
        await api(`/notes/${e.id}`, 'PATCH', { pinned: !e.pinned });
        e.pinned = !e.pinned;
        this.showToast(e.pinned ? '已置顶' : '已取消置顶');
        await this.refresh();
      } catch (err) { this.showToast(err.message); }
    },
    async delNote() {
      const e = this.editor;
      if (!e) return;
      if (!e.id) { this.editor = null; return; }
      if (this._delNoteArm !== e.id) {                // 连点两次确认，避免误删长文
        this._delNoteArm = e.id;
        this.showToast('再点一次 🗑 确认删除');
        clearTimeout(this._delNoteTimer);
        this._delNoteTimer = setTimeout(() => { this._delNoteArm = null; }, 2500);
        return;
      }
      this._delNoteArm = null;
      try {
        await api(`/notes/${e.id}`, 'DELETE');
        this.editor = null;
        this.showToast('已删除');
        await this.refresh();
      } catch (err) { this.showToast(err.message); }
    },
    async analyze(mode) {
      const e = this.editor;
      if (!e || !e.id || this.aiBusy || !this.ai.ready) return;
      if (this.editorDirty) await this.saveNote();    // 先落库，保证分析的是当前内容
      this.aiBusy = mode;
      try {
        const j = await api(`/notes/${e.id}/analyze`, 'POST', { mode });
        e.ai_result = j.note.ai_result;
        e.ai_model = j.note.ai_model;
        e.ai_at = j.note.ai_at;
        await this.refresh();
      } catch (err) { this.showToast(err.message); } finally { this.aiBusy = ''; }
    },

    /* ---------- 旅游 ----------
       数据分两层：/bootstrap 只给行程摘要（卡片用），点开才 GET /trips/<id> 拉明细。
       行程里的「条目」是行程本身（几点去哪），「待办」是 tasks 表里挂了 trip_id 的任务 —— 
       两者不合并，免得同一个东西两处记、两处改。 */
    _pad2(n) { return String(n).length < 2 ? '0' + n : String(n); },
    _plusDays(iso, n) {
      if (!iso) return '';
      const d = new Date(iso + 'T00:00:00');
      if (isNaN(d.getTime())) return iso;
      d.setDate(d.getDate() + n);
      return `${d.getFullYear()}-${this._pad2(d.getMonth() + 1)}-${this._pad2(d.getDate())}`;
    },
    curSym(cur) { return CUR_SYM[cur] || (cur ? cur + ' ' : ''); },
    fmtMoney(v) {
      const n = Number(v || 0);
      if (!isFinite(n)) return '0';
      return (Math.round(n * 100) / 100)
        .toLocaleString('zh-CN', { maximumFractionDigits: 2 });
    },
    fmtDur(m) {
      const n = Math.max(0, Math.round(Number(m) || 0));
      if (n < 60) return n + ' 分';
      const h = Math.floor(n / 60), r = n % 60;
      return r ? `${h} 小时 ${r} 分` : `${h} 小时`;
    },
    /* 汇总数字用的短格式：右栏一格只有 80px 宽，「13 小时 58 分」会被挤成两行 */
    fmtDurShort(m) {
      const n = Math.max(0, Math.round(Number(m) || 0));
      if (n < 60) return n + ' 分';
      return Math.round(n / 60) + ' 小时';
    },
    /* 卡片上的细进度条：行程条目 + 待办的完成率（两者都是「这趟要干的事」） */
    tripPct(t) {
      if (!t) return 0;
      if (t.status === 'done') return 100;
      const b = (t.item_total || 0) + (t.task_total || 0);
      if (!b) return 0;
      return Math.round(((t.item_done || 0) + (t.task_done || 0)) * 100 / b);
    },
    /* 城市 → 三字码：直接填码也认，认不出返回空串（调用处据此隐藏链接，不硬拼） */
    airCode(name) {
      const s = String(name || '').trim();
      if (!s) return '';
      if (/^[A-Za-z]{3}$/.test(s)) return s.toUpperCase();
      const k = s.replace(/(特别行政区|国际机场|机场|市)$/g, '').trim();
      if (!k) return '';
      if (AIR_CODES[k]) return AIR_CODES[k];
      if (k.length >= 2) {
        for (const c in AIR_CODES) {
          if (c.indexOf(k) === 0 || k.indexOf(c) === 0) return AIR_CODES[c];
        }
      }
      return '';
    },
    /* 机票查询入口：只拼链接，不抓价。携程的 oneway-出发-到达?depdate= 是可复用的查询地址。
       去程/返程各拼一条（返程把起降对调）。 */
    flightUrl(f, dir) {
      if (!f) return '';
      const a = this.airCode(f.from), b = this.airCode(f.to);
      if (!a || !b || a === b) return '';
      const back = dir === 'back';
      const date = back ? (f.d2 || f.d1) : f.d1;
      if (!date) return '';
      const from = (back ? b : a).toLowerCase(), to = (back ? a : b).toLowerCase();
      return `https://flights.ctrip.com/online/list/oneway-${from}-${to}`
           + `?depdate=${date}&cabin=y_s&adult=1`;
    },
    /* 地点 → 地图搜索：走高德的 URI 入口（免 key，合规来源），只跳转不内嵌瓦片 */
    mapUrl(q) {
      const s = String(q || '').trim();
      if (!s) return '';
      return 'https://uri.amap.com/search?keyword=' + encodeURIComponent(s);
    },
    async copyPlain(text) {
      const s = String(text || '');
      if (!s) return false;
      try {
        if (navigator.clipboard && window.isSecureContext) {
          await navigator.clipboard.writeText(s);
          return true;
        }
      } catch (e) { /* 落到兜底 */ }
      return this._copyLegacy(s);
    },
    async copyFlight(f) {
      const a = this.airCode(f.from), b = this.airCode(f.to);
      if (!a || !b) { this.showToast('城市认不出三字码，先填 szx / hkg 这样的码'); return; }
      const lines = [`${f.from}(${a}) → ${f.to}(${b})`];
      if (f.d1) lines.push('去程 ' + f.d1);
      if (f.d2) lines.push('返程 ' + f.d2);
      const u1 = this.flightUrl(f, 'go'), u2 = this.flightUrl(f, 'back');
      if (u1) lines.push('携程去程 ' + u1);
      if (u2) lines.push('携程返程 ' + u2);
      const ok = await this.copyPlain(lines.join('\n'));
      this.showToast(ok ? '查询条件已复制' : '复制失败，手动选中吧');
    },

    /* ---- 行程摘要与明细的同步 ---- */
    /* 明细接口（条目/预算/清单的增删改）都会回整份 trip，直接回填，
       摘要字段取自同一个 _trip_summary_row，所以列表计数不会落后一版。 */
    applyTrip(dt) {
      if (!dt) return;
      this.tripDetail[dt.id] = dt;
      const sum = Object.assign({}, dt);
      ['days', 'items', 'budget', 'checklist', 'tasks'].forEach(k => { delete sum[k]; });
      const i = this.trips.findIndex(x => x.id === dt.id);
      if (i >= 0) this.trips.splice(i, 1, sum);
      else this.trips.push(sum);
    },
    async loadTripDetail(id, force) {
      if (!force && this.tripDetail[id]) return this.tripDetail[id];
      try {
        const j = await api(`/trips/${id}`);
        this.tripDetail[id] = j.trip;
        return j.trip;
      } catch (e) { this.showToast(e.message); return null; }
    },
    toggleTrip(t) {
      const on = !this.tripOpen[t.id];
      this.tripOpen[t.id] = on;
      if (on) {
        if (this.tripSel[t.id] === undefined) this.tripSel[t.id] = 0;
        this.loadTripDetail(t.id);
      }
    },
    setTripDay(id, n) { this.tripSel[id] = n; },

    /* ---- 行程本身 ---- */
    openTripAdd() {
      const t0 = this.today || '';
      this.sheet = { kind: 'trip', title: '新建行程', form: {
        title: '', dest: '', people: 1,
        start_date: t0, end_date: this._plusDays(t0, 2),
        currency: 'CNY', status: 'planning', note: '',
      } };
    },
    openTripEdit(t) {
      this.sheet = { kind: 'trip', title: '编辑行程', form: {
        id: t.id, title: t.title, dest: t.dest || '', people: t.people || 1,
        start_date: t.start_date || '', end_date: t.end_date || '',
        currency: t.currency || 'CNY', status: t.status || 'planning',
        note: t.note || '',
      } };
    },
    async saveTrip() {
      const f = this.sheet.form;
      const j = f.id ? await api(`/trips/${f.id}`, 'PATCH', f)
                     : await api('/trips', 'POST', f);
      this.closeSheet();
      await this.refresh();
      if (!f.id && j.id) {                      // 新建完直接摊开，省一次点击
        this.tripOpen[j.id] = true;
        this.tripSel[j.id] = 0;
        await this.loadTripDetail(j.id, true);
      } else if (f.id) {
        await this.loadTripDetail(f.id, true);
      }
      this.showToast(j.msg || '已保存');
    },
    /* 删除行程是连点两次确认（跟笔记一致）；任务不删，只解绑 */
    async delTrip(t) {
      if (this._delTripArm !== t.id) {
        this._delTripArm = t.id;
        this.showToast('再点一次 🗑 确认删除（行程里的待办会保留）');
        clearTimeout(this._delTripTimer);
        this._delTripTimer = setTimeout(() => { this._delTripArm = null; }, 2600);
        return;
      }
      this._delTripArm = null;
      try {
        const j = await api(`/trips/${t.id}`, 'DELETE');
        delete this.tripDetail[t.id];
        delete this.tripOpen[t.id];
        delete this.tripSel[t.id];
        await this.refresh();
        this.showToast(j.msg || '已删除');
      } catch (e) { this.showToast(e.message); }
    },
    async saveTripDay(id, n, title) {
      try {
        const j = await api(`/trips/${id}/days/${n}`, 'PATCH', { title: String(title || '').trim() });
        this.applyTrip(j.trip);
      } catch (e) { this.showToast(e.message); }
    },

    /* ---- 行程条目 ---- */
    async quickAddItem(t, day, title) {
      const s = String(title || '').trim();
      if (!s) return false;
      try {
        const j = await api(`/trips/${t.id}/items`, 'POST',
                            { title: s, day_index: day, kind: 'sight' });
        this.applyTrip(j.trip);
        this.showToast('已加到 D' + day);
        return true;
      } catch (e) { this.showToast(e.message); return false; }
    },
    openItemEdit(t, it) {
      this.sheet = { kind: 'trip_item', title: '编辑行程条目', trip: t,
        days: Array.from({ length: t.day_count || 1 }, (_, i) => i + 1),
        form: {
          id: it.id, title: it.title, day_index: it.day_index, time: it.time || '',
          kind: it.kind || 'sight', status: it.status || 'idea',
          place: it.place || '', minutes: it.minutes || 0,
          cost: it.cost || 0, note: it.note || '',
        } };
    },
    async saveItem() {
      const f = this.sheet.form, t = this.sheet.trip;
      const j = f.id ? await api(`/trip-items/${f.id}`, 'PATCH', f)
                     : await api(`/trips/${t.id}/items`, 'POST', f);
      this.applyTrip(j.trip);
      this.closeSheet();
      this.showToast(j.msg || '已保存');
    },
    async delItem(t, it) {
      if (this._delItemArm !== it.id) {
        this._delItemArm = it.id;
        this.showToast('再点一次确认删掉这条');
        clearTimeout(this._delItemTimer);
        this._delItemTimer = setTimeout(() => { this._delItemArm = null; }, 2600);
        return;
      }
      this._delItemArm = null;
      try {
        const j = await api(`/trip-items/${it.id}`, 'DELETE');
        this.applyTrip(j.trip);
      } catch (e) { this.showToast(e.message); }
    },

    /* ---- 行程里的待办（就是挂了 trip_id 的普通任务） ---- */
    async addTripTask(t, title, due) {
      const s = String(title || '').trim();
      if (!s) return false;
      try {
        await api('/tasks', 'POST', { title: s, grp: '个人', priority: 'mid',
                                      due: due || '', trip_id: t.id });
        await this.refresh();
        await this.loadTripDetail(t.id, true);
        this.showToast('已加待办');
        return true;
      } catch (e) { this.showToast(e.message); return false; }
    },
    async unlinkTripTask(t, k) {
      try {
        await api(`/tasks/${k.id}`, 'PATCH', { trip_id: 0 });
        await this.refresh();
        await this.loadTripDetail(t.id, true);
        this.showToast('已从行程移除，任务还在「任务」里');
      } catch (e) { this.showToast(e.message); }
    },

    /* ---- 行前清单 ---- */
    async toggleCheck(t, c, done) {
      c.done = !!done;                              // 先动，失败再回滚
      try {
        const j = await api(`/trip-checklist/${c.id}`, 'PATCH', { done: done ? 1 : 0 });
        this.applyTrip(j.trip);
      } catch (e) { c.done = !done; this.showToast(e.message); }
    },
    async addCheck(t, grp, title) {
      const s = String(title || '').trim();
      if (!s) return false;
      try {
        const j = await api(`/trips/${t.id}/checklist`, 'POST', { grp: grp || '其他', title: s });
        this.applyTrip(j.trip);
        return true;
      } catch (e) { this.showToast(e.message); return false; }
    },
    async delCheck(t, c) {
      try {
        const j = await api(`/trip-checklist/${c.id}`, 'DELETE');
        this.applyTrip(j.trip);
      } catch (e) { this.showToast(e.message); }
    },

    /* ---- 预算（6 类整组提交，少发请求） ---- */
    async saveBudget(t, d) {
      if (!d || !d.budget) return;
      try {
        const rows = d.budget.map(b => ({ category: b.category, plan: b.plan, actual: b.actual }));
        const j = await api(`/trips/${t.id}/budget`, 'PUT', { rows });
        this.applyTrip(j.trip);
        this.showToast('预算已存');
      } catch (e) { this.showToast(e.message); }
    },

    /* ---------- Sheet / Toast ---------- */
    closeSheet() { this.sheet = null; },
    async delFromSheet() {
      const k = this.sheet && this.sheet.kind;
      if (k === 'task') await this.delTaskFromSheet();
      else if (k === 'goal') await this.delGoalFromSheet();
      else if (k === 'plan') await this.delPlanFromSheet();
      else if (k === 'trip') {
        const id = this.sheet.form.id, t = this.trips.filter(x => x.id === id)[0];
        if (t) await this.delTrip(t);
      } else if (k === 'trip_item') {
        const it = this.sheet.form, tr = this.sheet.trip;
        try {                                          // 弹窗里的删除一次到位，不再二次确认
          const j = await api(`/trip-items/${it.id}`, 'DELETE');
          this.applyTrip(j.trip);
          this.closeSheet();
          this.showToast('已删除');
        } catch (e) { this.showToast(e.message); }
        if (tr) this.tripSel[tr.id] = this.tripSel[tr.id] || 0;
      }
    },
    async saveSheet() {
      try {
        if (this.sheet.kind === 'task') await this.saveTask();
        else if (this.sheet.kind === 'goal') await this.saveGoal();
        else if (this.sheet.kind === 'plan') await this.savePlan();
        else if (this.sheet.kind === 'daily') await this.saveDaily();
        else if (this.sheet.kind === 'trip') await this.saveTrip();
        else if (this.sheet.kind === 'trip_item') await this.saveItem();
      } catch (e) { this.showToast(e.message); }
    },
    /* ---------- 任务拖拽：把一个任务拖进另一个 → 变成子任务（任意层级） ---------- */
    /* 只用 pointer 事件：不依赖浏览器原生 DnD（它会被重渲染打断 / 在部分环境下不发 drop） */
    onRowPointerDown(node, ev) {
      if (ev.button != null && ev.button !== 0) return;          // 只认左键
      // 点在控件上（勾选框 / 进度条 / 操作按钮 / 附件块 / 链接 / 输入框）就不启动拖拽
      if (ev.target.closest && ev.target.closest(
            'button, a, input, textarea, select, .pg-bar, .attach, .lf, .tl, .imgs, .act-row, .viewer')) return;
      this._pd = { id: node.id, x: ev.clientX, y: ev.clientY, moved: false };
      document.addEventListener('pointermove', this._pdMove);
      document.addEventListener('pointerup', this._pdUp);
      document.addEventListener('pointercancel', this._pdUp);
    },
    onRowPointerMove(ev) {
      const pd = this._pd;
      if (!pd) return;
      if (!pd.moved) {
        if (Math.hypot(ev.clientX - pd.x, ev.clientY - pd.y) < 6) return;   // 6px 内当点击
        pd.moved = true;
        this.dragId = pd.id;
        document.body.classList.add('rowing');
        const s = window.getSelection();
        if (s) s.removeAllRanges();          // 别把标题当文字选中
      }
      ev.preventDefault();
      // 落点自己算：行 → 高亮「成为它的子任务」；空白投放区 → 移回顶层
      const el = document.elementFromPoint(ev.clientX, ev.clientY);
      const rowEl = el && el.closest ? el.closest('.row') : null;
      const node = rowEl ? this.findTask(Number(rowEl.dataset.id)) : null;
      if (node && this.canDropInto(node)) {
        this.dropId = node.id; this.dropRoot = false;
      } else if (el && el.closest && el.closest('.drop-root')) {
        this.dropId = 0; this.dropRoot = true;
      } else {
        this.dropId = 0; this.dropRoot = false;
      }
    },
    async onRowPointerUp(ev) {
      document.removeEventListener('pointermove', this._pdMove);
      document.removeEventListener('pointerup', this._pdUp);
      document.removeEventListener('pointercancel', this._pdUp);
      document.body.classList.remove('rowing');
      const pd = this._pd;
      this._pd = null;
      if (!pd) return;
      if (!pd.moved) return;                  // 没动就是普通点击，交给行自己的 click
      // 拖完会跟一个 click（把任务展开），这里吃掉它
      this._suppressClick = true;
      setTimeout(() => { this._suppressClick = false; }, 400);
      const dropId = this.dropId, root = this.dropRoot;
      // 松手位置：落在不放行的行上（比如自己的子孙）给一句解释，否则静默
      const el = ev && ev.clientX != null ? document.elementFromPoint(ev.clientX, ev.clientY) : null;
      const rowEl = el && el.closest ? el.closest('.row') : null;
      const overId = rowEl ? Number(rowEl.dataset.id) : 0;
      this.dragId = 0; this.dropId = 0; this.dropRoot = false;
      this.pasteTarget = null;                // 拖完别让 Ctrl+V 误贴到旧目标
      if (root) await this.moveTaskInto(pd.id, 0);
      else if (dropId) await this.moveTaskInto(pd.id, dropId);
      else if (overId && overId !== pd.id) this.showToast('不能挂到自己的子任务下面');
    },
    canDropInto(node) {
      if (!this.dragId || !node || node.id === this.dragId) return false;
      const src = this.findTask(this.dragId);
      if (!src) return false;
      // 挂到自己的子孙上会成环，整棵子树从此取不出来 → 直接不允许
      return !this.hasDescendant(src, node.id);
    },
    hasDescendant(node, id) {
      return (node.children || []).some(c => c.id === id || this.hasDescendant(c, id));
    },
    async moveTaskInto(tid, parentId) {
      try {
        const j = await api(`/tasks/${tid}/move`, 'POST', { parent_id: parentId });
        if (parentId) this.tOpen[parentId] = true;   // 展开新父级，直接看见结果
        await this.refresh();
        this.showToast(j.msg || '已移动');
      } catch (e) { this.showToast(e.message); }
    },

    /* ---------- 进度条：点 / 拖直接改（落 progress_manual） ---------- */
    /* 交互约定：点哪儿设哪儿、拖动实时跟手、松手才落库；双击清掉手填值回到自动算 */
    /* 事件阶段：只用后端算好的真实字段（done / overdue / due_label / progress），前端不另起一套判断。
       顺序即优先级：已完成 > 已逾期 > 今日到期 > 进行中（有进度） > 未开始。 */
    stageOf(node) {
      if (node.done) return { k: 'done', t: '已完成' };
      if (node.overdue) return { k: 'over', t: '已逾期' };
      if (node.due_label === '今天') return { k: 'today', t: '今日到期' };
      if ((node.progress || 0) > 0) return { k: 'doing', t: '进行中' };
      return { k: 'todo', t: '未开始' };
    },
    /* 截止日只留日期：「逾期 12-06」的「逾期」已由阶段列表达，否则这列宽度会飘、进度条对不齐。
       无期限 → 空串（宽度靠 .due 的定宽撑住，不能塌掉）。
       已完成的：后端把 due_label 清空成 ""，这里退回 due —— 否则完成的行看着「没有时间」。 */
    dueShort(node) {
      const t = node.due_label || '';
      if (t === '无期限') return '';
      if (t) return t.replace(/^逾期\s*/, '');
      return node.due ? node.due.slice(5) : '';
    },
    /* 下一阶段：这条任务走到哪儿了之后该干什么 —— 只显示「阶段名 + 截止日」，不再挂「下一阶段」四个字的标签。
       取法：未完成子任务里**还没到期**的、期限最近的那个（正在进行的自然排第一）；
       全都过期了才退回「最近过期的那条」并染红（rn-past），别拿蓝色假装未来。
       京考这种「报名没打勾但笔试已做完」的，要显示的也是后面还没到的「成绩查询」，不是翻旧账。
       时间口径：有 span 用 span.end，否则用 due；只到「日」，不显示几点。全做完了返回 null。 */
    nextStage(node) {
      if (node.done) return null;                       // 已完成的任务没有「下一阶段」（也免得被删除线划过）
      const kids = (node.children || []).filter(c => !c.done);
      if (!kids.length) return null;
      const d = new Date();
      const p2 = (n) => String(n).padStart(2, '0');
      const now = `${d.getFullYear()}-${p2(d.getMonth() + 1)}-${p2(d.getDate())} `
                + `${p2(d.getHours())}:${p2(d.getMinutes())}`;
      const endOf = (c) => (c.span && c.span.end) || (c.due ? c.due + ' 23:59' : '');
      const timed = kids.map((c) => ({ c, end: endOf(c) }))
        .filter((i) => i.end)
        .sort((a, b) => (a.end < b.end ? -1 : a.end > b.end ? 1 : a.c.id - b.c.id));
      let hit = timed.find((i) => i.end >= now);
      let past = false;
      if (!hit) {
        if (timed.length) { hit = timed[timed.length - 1]; past = true; }  // 全过期：最近过期那条
        else hit = { c: kids[0], end: '' };                               // 一条带时间的都没有
      }
      const day = (hit.end || '').slice(0, 10);
      const when = !day ? '' : (day.slice(0, 4) === String(d.getFullYear()) ? day.slice(5) : day);
      return { t: hit.c.title, when, past };
    },

    /* 行内改截止日：点日期 → 就地换成日期输入框（同宽同位，不弹窗），改完 PATCH 落库。
       清空 = 无期限；没改动 / 按 Esc / 提交后又触发 blur，都直接跳过，不会打空请求。 */
    editDue(node) {
      this.dueEditId = node.id;
      this.dueDraft = node.due || '';
      this.$nextTick(() => {
        const el = document.querySelector('.due-in');
        if (!el) return;
        el.focus();
        if (el.showPicker) { try { el.showPicker(); } catch (e) { /* 无手势授权时忽略 */ } }
      });
    },
    async saveDue(node) {
      if (this.dueEditId !== node.id) return;          // 已经提交过 / 不是这一行
      const due = (this.dueDraft || '').slice(0, 10);
      this.dueEditId = 0;
      if (due === (node.due || '')) return;            // 没改，别发请求
      try {
        await api(`/tasks/${node.id}`, 'PATCH', { due });
        await this.refresh();
        this.showToast(due ? `截止日已改为 ${due.slice(5)}` : '已设为无期限');
      } catch (e) { this.showToast(e.message); }
    },
    cancelDue() { this.dueEditId = 0; this.dueDraft = ''; },

    pgShow(node) {
      return node.id === this.pgId ? this.pgVal : node.progress;
    },
    pgTip(node) {
      const v = this.pgShow(node);
      if (node.progress_manual != null) {
        return `总进度 ${v}%（手填）· 自动算是 ${node.progress_auto}% · 双击恢复自动`;
      }
      if (node.child_total) {
        return `总进度 ${v}%：已完成 ${node.leaf_done}/${node.leaf_total} 个末级任务 · 按住拖动可手填`;
      }
      return `总进度 ${v}%${node.done ? '（已完成）' : ''} · 按住拖动可手填，双击恢复自动`;
    },
    pgStart(node, ev) {
      if (ev.button != null && ev.button !== 0) return;      // 只认左键
      const el = ev.currentTarget;
      const rect = el.getBoundingClientRect();
      const calc = (x) => {
        const raw = ((x - rect.left) / rect.width) * 100;
        return Math.max(0, Math.min(100, Math.round(raw / 5) * 5));   // 吸附 5%
      };
      // 双击的第二下不提交（否则「设置 X% → 清空」两个请求会打架）
      const now = Date.now();
      this.pgSkip = this.pgLastId === node.id && now - this.pgLastT < 320;
      this.pgLastId = node.id; this.pgLastT = now;
      this.pgId = node.id;
      this.pgVal = calc(ev.clientX);
      if (el.setPointerCapture && ev.pointerId != null) {
        try { el.setPointerCapture(ev.pointerId); } catch (e) { /* 捕获失败不影响 */ }
      }
      const move = (e) => { this.pgVal = calc(e.clientX); };
      const up = () => {
        window.removeEventListener('pointermove', move);
        window.removeEventListener('pointerup', up);
        window.removeEventListener('pointercancel', up);
        this.pgCommit(node);
      };
      window.addEventListener('pointermove', move);
      window.addEventListener('pointerup', up);
      window.addEventListener('pointercancel', up);
    },
    async pgCommit(node) {
      const v = this.pgVal, skip = this.pgSkip;
      this.pgSkip = false;
      if (skip) { this.pgId = 0; this.pgVal = 0; return; }    // 等 dblclick 去清空
      try {
        const j = await api(`/tasks/${node.id}/progress`, 'POST', { progress: v });
        await this.refresh();
        this.showToast(j.msg || `进度已设为 ${v}%`);
      } catch (e) { this.showToast(e.message); }
      this.pgId = 0; this.pgVal = 0;
    },
    async pgClear(node) {
      try {
        const j = await api(`/tasks/${node.id}/progress`, 'POST', { progress: null });
        await this.refresh();
        this.showToast(j.msg || '已恢复自动进度');
      } catch (e) { this.showToast(e.message); }
    },

    /* ---------- 参考链接 / 图片（任务 / 目标 / KR / 计划 / 季度 / 笔记 / 打卡 通用） ---------- */
    /* 时间节点解析全在后端（/time/preview 只做回显），前端不复制第二套正则 */
    setPasteTarget(node, otype, oid) { this.pasteTarget = { node, otype, oid }; },
    findOwner(otype, oid) {
      if (otype === 'task') return this.findTask(oid);
      if (otype === 'note') {
        if (this.editor && this.editor.id === oid) return this.editor;
        return this.notes.find(n => n.id === oid) || null;
      }
      if (otype === 'goal') return this.goals.find(g => g.id === oid) || null;
      if (otype === 'plan') return this.plans.find(p => p.id === oid) || null;
      if (otype === 'daily') return this.dailies.find(d => d.id === oid) || null;
      if (otype === 'goal_kr') {
        for (const g of this.goals) {
          const k = (g.krs || []).find(x => x.id === oid);
          if (k) return k;
        }
      }
      if (otype === 'plan_kr') {
        for (const p of this.plans) {
          const k = (p.krs || []).find(x => x.id === oid);
          if (k) return k;
        }
      }
      if (otype === 'plan_quarter') {
        for (const p of this.plans) {
          const q = (p.quarters || []).find(x => x.id === oid);
          if (q) return q;
        }
      }
      return null;
    },
    applyFiles(node, j) {
      node.links = j.links || [];
      node.links_timed = j.links_timed || [];
      node.links_plain = j.links_plain || [];
      node.images = j.images || [];
      node.file_n = j.file_n || 0;
      node.img_n = j.img_n || 0;
    },
    async delFile(node, f) {
      try {
        const j = await api(`/files/${f.id}`, 'DELETE');
        this.applyFiles(node, j);
      } catch (e) { this.showToast(e.message); }
    },
    /* 三个入口（选文件 / 拖拽 / 粘贴）共用同一个上传 */
    pickImage(node, otype, oid) {
      const inp = document.createElement('input');
      inp.type = 'file';
      inp.accept = 'image/*';
      inp.onchange = () => {
        const f = inp.files && inp.files[0];
        if (f) this.uploadImage(node, f, otype, oid);
      };
      inp.click();
    },
    async uploadImage(node, file, otype, oid) {
      if (!file || !String(file.type).startsWith('image/')) {
        this.showToast('这不是图片文件');
        return;
      }
      const fd = new FormData();
      fd.append('file', file, file.name || 'image.png');
      this.showToast('图片上传中…');
      try {
        const r = await fetch(`/files/${otype}/${oid}/images`, { method: 'POST', body: fd });
        const j = await r.json().catch(() => ({ ok: false, msg: '上传失败' }));
        if (!j.ok) throw new Error(j.msg || '上传失败');
        this.applyFiles(node, j);
        this.showToast('图片已加上');
      } catch (e) { this.showToast(e.message); }
    },
    dropImages(node, ev, otype, oid) {
      this.dragKey = '';
      const dt = ev.dataTransfer;
      if (!dt) return;
      const files = [...(dt.files || [])].filter(f => String(f.type).startsWith('image/'));
      if (!files.length) { this.showToast('拖进来的是文件，不是图片'); return; }
      files.slice(0, 9).forEach(f => this.uploadImage(node, f, otype, oid));
    },
    onPaste(ev) {
      const t = this.pasteTarget;
      if (!t) return;
      if (t.otype === 'task' && !this.tOpen[t.oid]) return;   // 任务面板收起来了就不接
      const items = [...((ev.clipboardData && ev.clipboardData.items) || [])];
      const imgs = items.filter(it => String(it.type).startsWith('image/'));
      if (!imgs.length) return;                               // 粘文字不拦
      const node = this.findOwner(t.otype, t.oid) || t.node;
      if (!node) return;
      ev.preventDefault();
      imgs.forEach(it => {
        const f = it.getAsFile();
        if (f) this.uploadImage(node, f, t.otype, t.oid);
      });
    },
    findTask(id, list) {
      const arr = list || this.tasks;
      for (const t of arr) {
        if (t.id === id) return t;
        const hit = t.children && t.children.length ? this.findTask(id, t.children) : null;
        if (hit) return hit;
      }
      return null;
    },
    viewImage(f) { this.viewer = { url: f.url, title: f.title }; },

    showToast(msg) {
      this.toastMsg = msg;
      clearTimeout(this.toastTimer);
      this.toastTimer = setTimeout(() => { this.toastMsg = ''; }, 2200);
    },
  },

  async mounted() {
    document.addEventListener('paste', this.onPaste);
    this.loadIdentity();          // 不 await：身份是装饰，别拖慢主数据
    try {
      await this.reload();
      this.loadTimeline();          // 预取一次：侧栏「时间线」角标要能显示今天几条
    } catch (e) {
      this.showToast('加载失败：' + e.message);
    } finally {
      this.loading = false;
    }
  },
}).mount('#app');
