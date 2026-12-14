'use strict';
/**
 * 表头菜单（筛选 / 字段说明 / 升序 / 降序）—— A 股行情表与今日涨停板共用。
 *
 * 2026-11-17 从 market.js 里抽出来：原来菜单和 `_A_COLS` / `_lastRows` / `_setSort`
 * 绑死，涨停板想用同款菜单只能另写一份，两套迟早会走形。
 * 现在这个模块只管「弹菜单 + 收集用户意图」，数据、排序、筛选规则由调用方通过回调提供。
 *
 * 调用方式：
 *   openThMenu(th, {
 *     id: 'industry',                 // 列 id（同一个 id 再点一次 = 收起）
 *     label: '行业',
 *     tip: '……',                      // 「?」展开的说明
 *     hint: '页内排序/筛选',            // 标题右边的小字
 *     numeric: false,                 // 决定筛选面板是勾选列表还是条件输入
 *     values: Map<string, count>,     // 该列在已加载行里的取值分布（非数值列用）
 *     curDir: -1 | 0 | 1,             // 当前排序方向，用来点亮升/降按钮
 *     curFilter: {mode, ...} | null,  // 当前筛选，用来回显
 *     onSort(dir),                    // dir: -1 升序 / 1 降序
 *     onFilter(filter | null),        // filter: {mode:'vals',vals:Set} | {mode:'num',op,v} | {mode:'txt',v}
 *   })
 */

// 图标：漏斗（筛选）/ 问号 / 上三角（升序）/ 下三角（降序）。
// 用 SVG 不用字符：⏷ ▽ 这类字形在不同字体下大小差一半，四个按钮看着不齐。
const _ICO = {
  funnel: '<svg viewBox="0 0 16 16" width="13" height="13" aria-hidden="true">'
    + '<path d="M1.9 2.3h12.2a.55.55 0 0 1 .42.9l-4.63 5.5v4.63a.55.55 0 0 1-.8.49'
    + 'l-2.4-1.2a.55.55 0 0 1-.31-.49V8.7L1.48 3.2a.55.55 0 0 1 .42-.9z" fill="currentColor"/></svg>',
  up: '<svg viewBox="0 0 16 16" width="12" height="12" aria-hidden="true">'
    + '<path d="M8 3.3l5 6.2a.42.42 0 0 1-.33.68H3.33A.42.42 0 0 1 3 9.5z" fill="currentColor"/></svg>',
  down: '<svg viewBox="0 0 16 16" width="12" height="12" aria-hidden="true">'
    + '<path d="M8 12.7l-5-6.2a.42.42 0 0 1 .33-.68h9.34a.42.42 0 0 1 .33.68z" fill="currentColor"/></svg>',
};

let _menu = null;

export function closeThMenu() {
  if (_menu) { _menu.remove(); _menu = null; }
}

/** 筛选面板：取值少（≤30）给勾选列表，数值列和取值多的给条件输入。 */
function _panelHTML(o) {
  const cur = o.curFilter || null;
  const entries = [...(o.values || new Map()).entries()];
  if (!o.numeric && entries.length && entries.length <= 30) {
    const items = entries.sort((a, b) => b[1] - a[1]).map(([v, n]) => {
      const on = cur && cur.mode === 'vals' && cur.vals.has(v);
      return `<label class="thm-ck"><input type="checkbox" value="${String(v).replace(/"/g, '&quot;')}"`
        + `${on ? ' checked' : ''}><span>${v}</span><i>${n}</i></label>`;
    }).join('');
    return `<div class="thm-vals">${items}</div>
      <div class="thm-acts"><button class="thm-ok" data-act="apply-vals">确定</button>
      <button class="thm-clr" data-act="clear">清除</button></div>`;
  }
  if (o.numeric) {
    const op = cur && cur.mode === 'num' ? cur.op : '>=';
    const v = cur && cur.mode === 'num' ? cur.v : '';
    return `<div class="thm-num">
        <select class="thm-op">${['>=', '<=', '>', '<', '='].map(x =>
          `<option${x === op ? ' selected' : ''}>${x}</option>`).join('')}</select>
        <input class="thm-in" type="number" step="any" value="${v}" placeholder="数值">
      </div>
      <div class="thm-acts"><button class="thm-ok" data-act="apply-num">确定</button>
      <button class="thm-clr" data-act="clear">清除</button></div>`;
  }
  return `<div class="thm-num"><input class="thm-in thm-in-wide" type="text"
      value="${cur && cur.mode === 'txt' ? cur.v : ''}" placeholder="包含…"></div>
    <div class="thm-acts"><button class="thm-ok" data-act="apply-txt">确定</button>
    <button class="thm-clr" data-act="clear">清除</button></div>`;
}

/**
 * 点表头 → 底下弹一个菜单：筛选 / 说明 / 升序 / 降序。
 * 位置用 fixed 算：表格是横向滚动容器，用绝对定位会跟着滚跑偏。
 */
export function openThMenu(th, o) {
  const same = _menu && _menu.dataset.col === o.id;
  closeThMenu();
  if (same) return;                       // 再点同一列 = 收起

  const curDir = o.curDir || 0;
  const el = document.createElement('div');
  el.className = 'th-menu';
  el.dataset.col = o.id;
  el.innerHTML = `
    <div class="thm-title">${o.label}
      <span class="thm-hint">${o.hint || ''}</span>
      <span class="thm-x" data-act="close">×</span>
    </div>
    <div class="thm-row">
      <button class="thm-ico${o.curFilter ? ' on' : ''}" data-act="filter" title="筛选">${_ICO.funnel}</button>
      <button class="thm-ico" data-act="help" title="字段说明">?</button>
      <button class="thm-ico${curDir === -1 ? ' on' : ''}" data-act="sort" data-dir="-1" title="升序">${_ICO.up}</button>
      <button class="thm-ico${curDir === 1 ? ' on' : ''}" data-act="sort" data-dir="1" title="降序">${_ICO.down}</button>
    </div>
    <div class="thm-tip"></div>
    <div class="thm-panel" hidden></div>`;
  document.body.appendChild(el);

  // 定位：贴表头左边缘，往下 4px；右边/下边越界就往回收
  const r = th.getBoundingClientRect();
  const w = el.offsetWidth || 200;
  const h = el.offsetHeight || 120;
  const left = Math.min(r.left, window.innerWidth - w - 8);
  let top = r.bottom + 4;
  if (top + h > window.innerHeight - 8) top = Math.max(8, r.top - h - 4);
  el.style.left = Math.max(8, left) + 'px';
  el.style.top = top + 'px';

  const panel = el.querySelector('.thm-panel');
  const showPanel = (html) => { panel.innerHTML = html; panel.hidden = false; };
  const emitSort = (dir) => { closeThMenu(); if (typeof o.onSort === 'function') o.onSort(dir); };
  const emitFilter = (f) => { closeThMenu(); if (typeof o.onFilter === 'function') o.onFilter(f); };

  el.addEventListener('click', (ev) => {
    const btn = ev.target.closest('[data-act]');
    if (!btn) return;
    const act = btn.dataset.act;
    if (act === 'close') { closeThMenu(); return; }
    if (act === 'sort') { emitSort(Number(btn.dataset.dir)); return; }
    if (act === 'help') {
      const tip = el.querySelector('.thm-tip');
      tip.textContent = tip.textContent ? '' : (o.tip || '暂无说明');
      tip.classList.toggle('on', !!tip.textContent);
      return;
    }
    if (act === 'filter') { showPanel(_panelHTML({ ...o, curFilter: o.curFilter })); return; }
    if (act === 'clear') { emitFilter(null); return; }
    if (act === 'apply-vals') {
      const picked = [...panel.querySelectorAll('input[type=checkbox]:checked')].map(i => i.value);
      emitFilter(picked.length ? { mode: 'vals', vals: new Set(picked) } : null);
      return;
    }
    if (act === 'apply-num') {
      const op = panel.querySelector('.thm-op').value;
      const raw = panel.querySelector('.thm-in').value.trim();
      const n = Number(raw);
      emitFilter((raw === '' || isNaN(n)) ? null : { mode: 'num', op, v: n });
      return;
    }
    if (act === 'apply-txt') {
      const raw = panel.querySelector('.thm-in').value.trim();
      emitFilter(raw ? { mode: 'txt', v: raw } : null);
    }
  });

  _menu = el;
}

// 点别处就收起（否则会飘在别的地方）；点表头本身不算外点，交给表头自己的 click 处理
document.addEventListener('mousedown', (ev) => {
  if (!_menu) return;
  if (_menu.contains(ev.target)) return;
  if (ev.target.closest && ev.target.closest('th')) return;
  closeThMenu();
}, true);
document.addEventListener('keydown', (ev) => { if (ev.key === 'Escape') closeThMenu(); });
// 窗口尺寸变了菜单会错位，直接收掉
window.addEventListener('resize', () => closeThMenu());
