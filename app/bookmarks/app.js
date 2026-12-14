/* 收藏夹整理 · 前端
 *
 * 三个关键设计
 * ------------
 * 1. 左右两栏的数据其实是同一条书签的两种视图，靠 Chrome 的 guid 关联。
 *    所以「悬浮联动」不需要额外请求，只比对 guid 即可。
 * 2. 搜索不走实时过滤函数，改为一次性构建 matchGuid / matchFolder 两个 Set，
 *    渲染时 O(1) 判断。663 条书签 hover 重渲染也不会卡。
 * 3. 拖拽调整写 overrides.json（guid → 目标路径），再重跑 analyze。
 *    规则本身不动，手动调整永远优先，随时可以一键重置。
 */

const { createApp, reactive, computed, ref, nextTick, provide } = Vue;

/* ---------------- 工具 ---------------- */
async function api(path, opts = {}) {
  const res = await fetch(path, {
    method: opts.method || 'GET',
    headers: { 'Content-Type': 'application/json' },
    body: opts.body ? JSON.stringify(opts.body) : undefined,
  });
  let data;
  try {
    data = await res.json();
  } catch (e) {
    throw new Error('接口返回不是 JSON（HTTP ' + res.status + '）');
  }
  if (!data.ok && data.error) throw new Error(data.error);
  return data;
}

/** 从 URL 里取域名，做 favicon 的兜底字符 */
function hostOf(url) {
  try {
    return new URL(url).hostname.replace(/^www\./, '');
  } catch (e) {
    return '';
  }
}

function hostLetter(url) {
  const h = hostOf(url);
  return h ? h[0].toUpperCase() : '·';
}

/* old_path 形如 /书签栏/01 日常常用/搜索与门户 —— 去掉 root 名才能跟 plan_path 比较。
   两边一致 = 这条已经在 Chrome 的目标位置，无需上线。与后端 _norm_rel 保持同一套规则。 */
function normPath(p) {
  return (p || '').replace(/^\/+|\/+$/g, '')
    .replace(/^(书签栏|其他书签|移动设备书签)\//, '');
}

/* ---------------- 共享上下文 ---------------- */
const ctx = reactive({
  q: '',
  openMap: {},
  hoverGuid: '',
  selGuid: '',           // 右侧按钮列的选中项（点行选中，Esc / 再点取消）
  dragGuid: '',
  dropPath: '',
  matchGuid: null,       // Set | null（null = 没在搜索）
  matchFolder: null,     // Set | null，结构命中的文件夹（含子项命中）
  matchSelfFolder: null, // Set | null，文件夹自身名命中
  frozen: ['创作者中心', 'web', '职业规划', '项目', '量化', '节点', 'ai', '模型调用'],
  side: '',              // 当前拖拽来源
  tip: { show: false, x: 0, y: 0, guid: '', side: '' },
});

/* 跨栏滚动：防抖，避免快速划过时抖动 */
let scrollTimer = null;
function scheduleScroll(guid, side) {
  clearTimeout(scrollTimer);
  scrollTimer = setTimeout(() => {
    const target = document.querySelector(
      (side === 'left' ? '.col.right' : '.col.left')
      + ' .item[data-guid="' + guid + '"]');
    if (target) target.scrollIntoView({ block: 'center', behavior: 'smooth' });
  }, 130);
}

/* ---------------- 递归树组件 ---------------- */
const FolderNode = {
  name: 'FolderNode',
  emits: ['folder-drop'],
  props: {
    node: { type: Object, required: true },
    side: { type: String, required: true },   // 'left' | 'right'
    depth: { type: Number, default: 0 },
  },
  setup(props) {
    const key = computed(() => props.side + ':' + props.node.path);

    const open = computed(() => {
      if (ctx.q.trim() && ctx.matchFolder && ctx.matchFolder.has(props.node.path)) {
        return true;   // 搜索时自动展开命中路径
      }
      const k = key.value;
      if (k in ctx.openMap) return ctx.openMap[k];
      // 默认展开到第二层，打开就能看见书签，不用先点一堆文件夹
      return props.depth <= 1;
    });

    function toggle() {
      ctx.openMap[key.value] = !open.value;
    }

    const isFrozen = computed(() => {
      if (props.side !== 'right') return false;
      return ctx.frozen.indexOf(props.node.name) >= 0 && props.depth === 0;
    });

    const isNewFolder = computed(() =>
      props.side === 'right' && props.node.name === '新归入');

    const showSelf = computed(() => {
      if (!ctx.matchFolder) return true;
      return ctx.matchFolder.has(props.node.path);
    });

    /** 书签行是否可见：没搜索全显示；搜索时只显示命中的，
     *  或该文件夹名本身命中（此时显示它全部内容，符合「搜文件夹看全部」的直觉）。 */
    function urlVisible(c) {
      if (!ctx.matchGuid) return true;
      if (ctx.matchGuid.has(c.guid)) return true;
      return !!(ctx.matchSelfFolder && ctx.matchSelfFolder.has(props.node.path));
    }

    /* 悬浮 / 拖拽直接改共享 ctx，不走事件冒泡 ——
       Vue 的事件监听只接第一个参数，层层转发要写 (...a) => emit(...a)，容易出错。 */
    function onEnter(c) {
      ctx.hoverGuid = c.guid || '';
      ctx.tip.guid = c.guid || '';
      ctx.tip.side = props.side;
      ctx.tip.show = true;
      scheduleScroll(c.guid, props.side);
    }

    function onLeave() {
      ctx.hoverGuid = '';
      ctx.tip.show = false;
    }

    function onDragStart(c) {
      if (props.side !== 'right') return;
      ctx.dragGuid = c.guid;
      ctx.side = 'right';
    }

    function onDragEnd() {
      ctx.dragGuid = '';
      ctx.dropPath = '';
    }

    /* 点行 = 选中（给右侧按钮列用）。再点一次取消；Esc 也能取消。 */
    function onItemClick(c) {
      ctx.selGuid = (ctx.selGuid === c.guid) ? '' : c.guid;
    }

    return { ctx, open, toggle, isFrozen, isNewFolder, showSelf, urlVisible,
             onEnter, onLeave, onDragStart, onDragEnd, onItemClick,
             hostLetter, hostOf };
  },
  template: `
  <div class="folder" v-if="showSelf" :class="{fz: isFrozen}">
    <div class="frow" :class="{open: open, 'drop-on': ctx.dropPath === node.path}"
         :data-path="node.path"
         @click="toggle"
         @dragover.prevent="ctx.dropPath = node.path"
         @dragleave="ctx.dropPath === node.path && (ctx.dropPath = '')"
         @drop.prevent="$emit('folder-drop', node.path)">
      <span class="tw">▶</span>
      <span class="fname">{{ node.name }}</span>
      <span class="fcount">{{ node.count }}</span>
      <span class="tag-frozen" v-if="isFrozen">原有，只增不改</span>
      <span class="tag-new" v-if="isNewFolder">本次新增</span>
    </div>
    <div class="kids" v-if="open">
      <template v-for="c in node.children" :key="c.type === 'url' ? c.guid : c.path">
        <folder-node v-if="c.type === 'folder'" :node="c" :side="side" :depth="depth + 1"
                     @folder-drop="$emit('folder-drop', $event)"></folder-node>
        <div v-else-if="urlVisible(c)" class="item"
             :class="{hl: ctx.hoverGuid === c.guid, sel: ctx.selGuid === c.guid,
                      ovr: c.origin === 'override', draggable: side === 'right'}"
             :data-guid="c.guid"
             :draggable="side === 'right'"
             @click="onItemClick(c)"
             @mouseenter="onEnter(c)"
             @mouseleave="onLeave()"
             @dragstart="onDragStart(c)"
             @dragend="onDragEnd()">
          <span class="fav">{{ hostLetter(c.url) }}</span>
          <span class="nm">{{ c.name || hostOf(c.url) }}</span>
          <span class="url" v-if="side === 'left'">{{ hostOf(c.url) }}</span>
        </div>
      </template>
    </div>
  </div>
  `,
};

/* ---------------- 分类按钮列（左右两栏各一个，共用同一份状态） ----------------
   用 provide/inject 而不是复制两份模板：改按钮列只需改这一个组件。
   railBindings 用 reactive 包一层 —— 嵌在普通对象里的 ref/computed 在模板里不会自动
   解包（rail.data 会拿到 ref 本身），reactive 化之后才是干净的值。
   两列内容不同：右栏 = 方案分类（点击归位）；左栏 = Chrome 现有分类（点击定位）。 */
const CatRail = {
  name: 'CatRail',
  inject: ['rail'],
  props: { side: { type: String, default: 'right' } },   // 'left' | 'right'
  computed: {
    isLeft() { return this.side === 'left'; },
    cap() {
      return this.isLeft
        ? '原有分类 · 点击定位到树里'
        : '点选书签 → 点分类调整 → 点「上线」写回 Chrome';
    },
  },
  template: `
  <aside class="rail">
    <div class="rail-cap">{{ cap }}</div>

    <div class="rail-sel" v-if="rail.selInfo">
      <span class="rs-k">选中 · {{ rail.selPending ? '待上线' : '已在 Chrome' }}</span>
      <span class="rs-n">{{ rail.selInfo.name || rail.hostOf(rail.selInfo.url) }}</span>
    </div>

    <button class="rail-go" :class="{ok: rail.selInfo && !rail.selPending, dim: !rail.selInfo}"
            :disabled="rail.busy" @click="rail.goLive()"
            title="把选中这条的文件夹变更写进 Chrome（只动这一条，写前自动备份）">
      <span class="spin" v-if="rail.busy"></span>
      {{ rail.selInfo && !rail.selPending ? '✓ 已在 Chrome' : '↑ 上线到 Chrome' }}
    </button>

    <!-- 右栏：方案分类，点击 = 把选中书签归进去；悬停展开子分类 -->
    <template v-if="!isLeft">
      <div class="rail-group" v-for="t in (rail.data.summary.tops || [])" :key="t.name"
           @mouseenter="rail.railOpen = t.name"
           @mouseleave="rail.railOpen === t.name && (rail.railOpen = '')">
        <button class="rail-btn" :class="{on: rail.selTop === t.name, fz: t.frozen}"
                :title="t.name" @click="rail.quickAssign(t.name)">
          <span class="rb-name">{{ rail.shortTop(t.name) }}</span>
          <span class="rb-n">{{ t.total }}</span>
        </button>
        <div class="rail-kids" v-if="rail.railOpen === t.name && t.children && t.children.length">
          <button v-for="c in t.children" :key="c.name" class="rail-btn kid"
                  :class="{on: rail.selInfo && rail.selInfo.plan_path === t.name + '/' + c.name}"
                  :title="t.name + ' / ' + c.name"
                  @click="rail.quickAssign(t.name + '/' + c.name)">
            <span class="rb-name">{{ c.name }}</span>
            <span class="rb-n">{{ c.count }}</span>
          </button>
        </div>
      </div>
    </template>

    <!-- 左栏：Chrome 现有分类，点击 = 在树里展开并定位（不改动任何东西） -->
    <template v-else>
      <button v-for="t in rail.leftTops" :key="t.path" class="rail-btn"
              :class="{on: rail.isOldFolder(t.path)}"
              :title="t.path" @click="rail.goToFolder(t.path)">
        <span class="rb-name">{{ t.name }}</span>
        <span class="rb-n">{{ t.count }}</span>
      </button>
    </template>
  </aside>
  `,
};

/* ---------------- 主应用 ---------------- */
createApp({
  components: { FolderNode, CatRail },

  setup() {
    const loading = ref(false);
    const busy = ref(false);
    const data = ref(null);
    const state = ref({});
    const toasts = ref([]);
    const showApply = ref(false);
    const showSummary = ref(false);
    const tip = ctx.tip;   // tooltip 状态放在 ctx 里，递归组件直接写

    /* -------- toast -------- */
    function toast(msg, kind) {
      const id = Math.random();
      toasts.value.push({ id, msg, kind: kind || '' });
      setTimeout(() => {
        toasts.value = toasts.value.filter(t => t.id !== id);
      }, kind === 'err' ? 4200 : 2400);
    }

    /* -------- 搜索索引 -------- */
    function rebuildMatch() {
      const q = ctx.q.trim().toLowerCase();
      if (!q) {
        ctx.matchGuid = null;
        ctx.matchFolder = null;
        ctx.matchSelfFolder = null;
        return;
      }
      const gs = new Set();
      const fs = new Set();
      const fss = new Set();

      function walk(nodes) {
        let hit = false;
        for (const n of nodes || []) {
          if (n.type === 'url') {
            const ok = (n.name || '').toLowerCase().includes(q)
              || (n.url || '').toLowerCase().includes(q);
            if (ok) { gs.add(n.guid); hit = true; }
          } else {
            const selfHit = (n.name || '').toLowerCase().includes(q);
            const childHit = walk(n.children);
            if (selfHit) fss.add(n.path);
            if (selfHit || childHit) { fs.add(n.path); hit = true; }
          }
        }
        return hit;
      }
      if (data.value) {
        walk(data.value.tree);
        walk(data.value.plan_tree);
      }
      ctx.matchGuid = gs;
      ctx.matchFolder = fs;
      ctx.matchSelfFolder = fss;
    }

    const q = computed({
      get: () => ctx.q,
      set: (v) => { ctx.q = v; rebuildMatch(); },
    });

    const matchCount = computed(() =>
      ctx.matchGuid ? ctx.matchGuid.size : 0);

    /* -------- 加载 -------- */
    async function boot() {
      loading.value = true;
      try {
        state.value = await api('/api/state');
        try {
          data.value = await api('/api/plan');
          if (data.value && data.value.frozen) {
            ctx.frozen = data.value.frozen;
          }
          rebuildMatch();
        } catch (e) {
          /* 还没有分析结果 —— 正常，等用户点扫描 */
          data.value = null;
        }
      } catch (e) {
        toast('初始化失败：' + e.message, 'err');
      } finally {
        loading.value = false;
      }
    }

    /* -------- 扫描 + 整理 -------- */
    async function scanAndAnalyze() {
      if (busy.value) return;
      busy.value = true;
      try {
        toast('正在读取 Chrome 收藏夹…');
        const res = await api('/api/scan', { method: 'POST', body: {} });
        data.value = res;
        ctx.frozen = res.frozen || [];
        rebuildMatch();
        state.value = await api('/api/state');
        toast('整理完成：' + res.summary.total + ' 条书签', 'ok');
      } catch (e) {
        toast('扫描失败：' + e.message, 'err');
      } finally {
        busy.value = false;
      }
    }

    /* -------- 悬浮联动 -------- */
    // hover 状态由 FolderNode 直接写 ctx；这里只负责 tooltip 跟随鼠标
    function moveTip(e) {
      tip.x = e.clientX + 16;
      tip.y = e.clientY + 18;
    }

    function onLeaveCol() { tip.show = false; }

    window.addEventListener('mousemove', moveTip, { passive: true });

    /* -------- 拖拽 / 按钮列：改归位（共用一条链路） -------- */
    async function applyOverride(guid, path) {
      busy.value = true;
      try {
        await api('/api/override', { method: 'POST', body: { guid, path } });
        const res = await api('/api/analyze', { method: 'POST', body: {} });
        data.value = res;
        ctx.frozen = res.frozen || [];
        rebuildMatch();
        return true;
      } catch (e) {
        toast('移动失败：' + e.message, 'err');
        return false;
      } finally {
        busy.value = false;
      }
    }

    async function onDropped(targetPath) {
      const guid = ctx.dragGuid;
      ctx.dropPath = '';
      ctx.dragGuid = '';
      if (!guid || !targetPath) return;

      const cur = infoMap.value[guid];
      if (cur && cur.plan_path === targetPath) return;   // 原地放下，忽略

      if (await applyOverride(guid, targetPath)) {
        toast('已移动到「' + targetPath + '」', 'ok');
      }
    }

    /* -------- 右侧按钮列：选中一条 → 点分类直接归位 -------- */
    const railOpen = ref('');

    async function quickAssign(path) {
      const guid = ctx.selGuid;
      if (!guid) { toast('先点选一条书签（左右栏的行都行），再点分类'); return; }
      const cur = infoMap.value[guid];
      if (cur && cur.plan_path === path) { toast('已经在这个分类里了'); return; }
      if (await applyOverride(guid, path)) {
        toast('已归入「' + path + '」', 'ok');
        // scheduleScroll 滚的是「另一栏」，所以要让右栏滚动就传 'left'
        scheduleScroll(guid, 'left');
      }
    }

    /* -------- 确认上线：把选中这条单独写回 Chrome -------- */
    const selPending = computed(() => {
      const s = selInfo.value;
      if (!s) return false;
      return normPath(s.old_path) !== (s.plan_path || '').trim();
    });

    async function goLive() {
      const guid = ctx.selGuid;
      if (!guid) { toast('先点选一条书签，再点「上线」'); return; }
      if (!selPending.value) { toast('这条已经在 Chrome 的目标位置，无需上线'); return; }
      busy.value = true;
      try {
        const res = await api('/api/apply-one', { method: 'POST', body: { guid } });
        if (res.plan) {
          data.value = res.plan;
          ctx.frozen = res.plan.frozen || [];
          rebuildMatch();
        }
        state.value = await api('/api/state');
        const bak = (res.backup || '').split(/[\\/]/).pop();
        toast('已上线到 Chrome' + (bak ? ' · 备份 ' + bak : ''), 'ok');
      } catch (e) {
        toast('上线失败：' + e.message, 'err');
      } finally {
        busy.value = false;
      }
    }

    window.addEventListener('keydown', (e) => {
      if (e.key === 'Escape') ctx.selGuid = '';
    });

    async function resetOverrides() {
      if (!data.value || !data.value.override_count) return;
      busy.value = true;
      try {
        await api('/api/reset-overrides', { method: 'POST', body: {} });
        const res = await api('/api/analyze', { method: 'POST', body: {} });
        data.value = res;
        rebuildMatch();
        toast('已重置手动调整', 'ok');
      } catch (e) {
        toast('重置失败：' + e.message, 'err');
      } finally {
        busy.value = false;
      }
    }

    /* -------- 展开 / 收起 -------- */
    function setAllOpen(open) {
      if (!data.value) return;
      const walk = (nodes, side) => {
        for (const n of nodes || []) {
          if (n.type === 'folder') {
            ctx.openMap[side + ':' + n.path] = open;
            walk(n.children, side);
          }
        }
      };
      walk(data.value.tree, 'left');
      walk(data.value.plan_tree, 'right');
      ctx.openMap = Object.assign({}, ctx.openMap);
    }

    /* -------- 导出 -------- */
    async function exportPlan() {
      try {
        const res = await api('/api/export');
        const blob = new Blob([JSON.stringify(res, null, 2)], { type: 'application/json' });
        const a = document.createElement('a');
        a.href = URL.createObjectURL(blob);
        a.download = 'bookmarks-plan.json';
        a.click();
        setTimeout(() => URL.revokeObjectURL(a.href), 3000);
        toast('已导出 bookmarks-plan.json', 'ok');
      } catch (e) {
        toast('导出失败：' + e.message, 'err');
      }
    }

    /* -------- 写回 Chrome -------- */
    const applyResult = ref(null);

    async function applyToChrome() {
      busy.value = true;
      applyResult.value = null;
      try {
        const res = await api('/api/apply', { method: 'POST', body: { confirm: true } });
        applyResult.value = res;
        if (res.ok) {
          toast('已写回 Chrome：移动 ' + res.moved + ' 条', 'ok');
          showApply.value = false;
        } else {
          toast(res.error || '写回失败', 'err');
        }
      } catch (e) {
        toast('写回失败：' + e.message, 'err');
        applyResult.value = { ok: false, error: e.message };
      } finally {
        busy.value = false;
      }
    }

    /* -------- 派生数据 -------- */
    const infoMap = computed(() => {
      const m = {};
      if (!data.value) return m;
      for (const it of data.value.plan_items || []) {
        if (it.guid) m[it.guid] = it;
      }
      return m;
    });

    const tipInfo = computed(() => infoMap.value[tip.guid] || null);

    /* 按钮列：选中项与其当前顶层分类 */
    const selInfo = computed(() => infoMap.value[ctx.selGuid] || null);
    const selTop = computed(() => {
      const p = selInfo.value && selInfo.value.plan_path;
      return p ? p.split('/')[0] : '';
    });
    const shortTop = (n) => (n || '').replace(/^\d+\s*/, '');

    const movedCount = computed(() => {
      /* 「待上线」按 ground truth 算：Chrome 里的实际位置 ≠ 方案位置。
         不用 origin 统计 —— 那是规则来源，上线后 origin 可能仍是 added，会虚高。 */
      if (!data.value) return 0;
      return (data.value.plan_items || []).filter(it =>
        normPath(it.old_path) !== (it.plan_path || '').trim()).length;
    });

    const frozenKept = computed(() => {
      if (!data.value) return 0;
      return (data.value.summary.origin || {}).frozen || 0;
    });

    const topRows = computed(() => {
      if (!data.value) return [];
      return data.value.summary.tops || [];
    });

    const originLabel = (o) => ({
      frozen: '原位保持',
      added: '新增并入',
      new: '新分类',
      override: '手动调整',
      fallback: '未归类',
    }[o] || o);

    /* -------- 左栏分类导航：原有分类 → 在树里展开定位 -------- */
    const leftTops = computed(() => {
      if (!data.value) return [];
      const rows = [];
      for (const root of data.value.tree || []) {
        for (const c of root.children || []) {
          if (c.type === 'folder') {
            rows.push({ name: c.name, count: c.count, path: c.path });
          }
        }
      }
      return rows;
    });

    function goToFolder(path) {
      // 把这条路径上的祖先全展开（默认只展开到第 2 层，更深的要点开才看得见）
      const parts = path.replace(/^\/+/, '').split('/');
      for (let i = 1; i <= parts.length; i++) {
        ctx.openMap['left:/' + parts.slice(0, i).join('/')] = true;
      }
      ctx.openMap = Object.assign({}, ctx.openMap);
      nextTick(() => {
        const el = document.querySelector('.col.left .frow[data-path="' + path + '"]');
        if (el) el.scrollIntoView({ block: 'center', behavior: 'smooth' });
      });
    }

    /* 选中项当前在 Chrome 里的位置是否就在这个原分类下（左栏按钮高亮用） */
    function isOldFolder(path) {
      const p = (selInfo.value && selInfo.value.old_path) || '';
      return !!p && (p === path || p.startsWith(path + '/'));
    }

    const tipX = computed(() => Math.min(tip.x, window.innerWidth - 360));
    const tipY = computed(() => Math.min(tip.y, window.innerHeight - 140));

    /* 分类按钮列（CatRail）注入：左右两栏共用同一份状态 */
    provide('rail', reactive({
      selInfo, selPending, selTop, railOpen, quickAssign, goLive,
      shortTop, data, busy, hostOf,
      leftTops, goToFolder, isOldFolder,
    }));

    boot();

    return {
      ctx, loading, busy, data, state, toasts, q, matchCount,
      tip, tipInfo, tipX, tipY, infoMap,
      movedCount, frozenKept, topRows, originLabel, hostOf,
      selInfo, selTop, shortTop, railOpen, quickAssign, selPending, goLive,
      showApply, showSummary, applyResult,
      scanAndAnalyze, onLeaveCol,
      onDropped, resetOverrides,
      setAllOpen, exportPlan, applyToChrome,
    };  },
}).mount('#app');
