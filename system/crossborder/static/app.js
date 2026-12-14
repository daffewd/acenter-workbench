/* 跨境中心前端：只渲染与提交表单，口径全部由后端计算。 */
'use strict';

const $ = (s) => document.querySelector(s);
const view = $('#view');
const drawer = $('#drawer');
const drawerBody = $('#drawer-body');

const KIND_LABEL = {
  residency: '身份/居留', bank: '银行账户', broker: '海外券商',
  tax: '税务申报', remittance: '汇款', renewal: '续签/维护',
};
const CASE_STATUS = {
  draft: '草稿', researching: '调研中', eligibility_checked: '已初筛',
  materials_in_progress: '材料准备', ready_for_user_action: '待本人操作',
  submitted_by_user: '本人已提交', pending_decision: '等待审批',
  approved: '已获批', rejected: '未通过', active: '生效中',
  renewal_due: '待续签', closed: '已关闭',
};
const DOC_STATUS = { missing: '缺失', collected: '已收集', verified: '已核验', expired: '已过期' };
const TIER_LABEL = { T0: 'T0 官方', T1: 'T1 监管', T2: 'T2 机构', T3: 'T3 顾问', T4: 'T4 社媒线索' };
const POLICY_STATUS = { lead: '线索', verified: '已核实', disputed: '有冲突', stale: '已过期' };
const ASSET_KIND = { sim: '实体 SIM', esim: 'eSIM', fixed_exit: '固定出口', proxy: '代理', dns: 'DNS', backup_line: '备用线路' };

const state = { tab: 'overview', detailId: 0 };

const esc = (v) => String(v == null ? '' : v).replace(/[&<>"']/g,
  (c) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]));

function toast(msg) {
  let el = $('#toast');
  if (!el) {
    el = document.createElement('div');
    el.id = 'toast';
    el.style.cssText = 'position:fixed;left:50%;bottom:32px;transform:translateX(-50%);background:#1d2129;color:#fff;padding:9px 16px;border-radius:8px;font-size:14px;z-index:30;opacity:0;transition:opacity .2s';
    document.body.appendChild(el);
  }
  el.textContent = msg;
  el.style.opacity = '1';
  clearTimeout(el._t);
  el._t = setTimeout(() => { el.style.opacity = '0'; }, 2200);
}

async function api(path, method = 'GET', body) {
  const opt = { method, headers: {} };
  if (body !== undefined) {
    opt.headers['Content-Type'] = 'application/json';
    opt.body = JSON.stringify(body);
  }
  const r = await fetch(path, opt);
  const d = await r.json().catch(() => ({ ok: false, msg: '响应异常' }));
  if (!r.ok && !d.msg) d.msg = '请求失败 ' + r.status;
  return d;
}

const chip = (cls, text) => `<span class="chip ${cls}">${esc(text)}</span>`;
const bar = (pct) => `<div class="bar"><i style="width:${Math.max(0, Math.min(100, pct))}%"></i></div>`;

/* ---------------------------------------------------------------- 总览 */
async function renderOverview() {
  const o = await api('/api/cb/overview');
  if (!o.ok) return `<div class="empty">${esc(o.msg)}</div>`;
  const live = (o.cases || []).filter((c) => c.status !== 'closed');
  return `
  <div class="grid">
    <div class="kpi"><b>${live.length}</b><span>进行中案件</span></div>
    <div class="kpi ${o.docs_attention ? 'warn' : 'ok'}"><b>${o.docs_attention}</b><span>材料缺失 / 过期</span></div>
    <div class="kpi"><b>${(o.appointments || []).length}</b><span>未来 30 天预约</span></div>
    <div class="kpi ${(o.renewals || []).length ? 'warn' : 'ok'}"><b>${(o.renewals || []).length}</b><span>30 天内网络续费</span></div>
  </div>

  <div class="card" style="margin-top:14px">
    <h3>案件进度</h3>
    ${(o.cases || []).length ? `<table><thead><tr><th>案件</th><th>阶段</th><th>进度</th><th>目标日期</th></tr></thead><tbody>
      ${o.cases.map((c) => `<tr>
        <td><b>${esc(c.title)}</b><div class="mini">${esc(KIND_LABEL[c.kind] || c.kind)} · ${esc(CASE_STATUS[c.status] || c.status)}</div></td>
        <td>${esc(c.current_stage || '—')}</td>
        <td>${bar(c.progress || 0)}</td>
        <td>${esc(c.target_date || '—')}</td>
      </tr>`).join('')}
    </tbody></table>` : '<div class="empty">还没有案件，去「案件」页新建。</div>'}
  </div>

  <div class="card">
    <h3>政策动态（仅已核实 / 有冲突）</h3>
    ${(o.policy || []).length ? `<table><thead><tr><th>话题</th><th>结论</th><th>来源</th><th>状态</th></tr></thead><tbody>
      ${o.policy.map((p) => `<tr>
        <td>${esc(p.topic)}</td>
        <td>${esc(p.claim)}</td>
        <td>${chip(p.source_tier.toLowerCase(), p.source_tier)}<a href="${esc(p.source_url)}" target="_blank" rel="noreferrer">原文</a></td>
        <td>${chip(p.status === 'verified' ? 'ok' : 'warn', POLICY_STATUS[p.status])}</td>
      </tr>`).join('')}
    </tbody></table>` : '<div class="empty">暂无已核实政策。</div>'}
  </div>

  <div class="card">
    <h3>近期提醒</h3>
    ${(o.appointments || []).length ? `<div class="mini" style="margin-bottom:6px">预约</div>
      <table><tbody>${o.appointments.map((a) => `<tr><td>${esc(a.scheduled_at)}</td><td>${esc(a.kind)}</td><td>${esc(a.location)}</td></tr>`).join('')}</tbody></table>` : ''}
    ${(o.renewals || []).length ? `<div class="mini" style="margin:10px 0 6px">续费</div>
      <table><tbody>${o.renewals.map((a) => `<tr><td>${esc(a.renewal_on)}</td><td>${esc(ASSET_KIND[a.kind] || a.kind)} ${esc(a.provider)}</td><td>${esc(a.currency)} ${a.cost}</td></tr>`).join('')}</tbody></table>` : ''}
    ${!(o.appointments || []).length && !(o.renewals || []).length ? '<div class="empty">暂无到期事项。</div>' : ''}
  </div>`;
}

/* ---------------------------------------------------------------- 案件 */
async function renderCases() {
  $('#head-actions').innerHTML = `<button class="btn primary" id="new-case">＋ 新建案件</button>`;
  $('#new-case').onclick = toggleCaseForm;
  const d = await api('/api/cb/cases');
  if (!d.ok) return `<div class="empty">${esc(d.msg)}</div>`;
  return `
  <div id="case-form" hidden>
    <div class="card">
      <h3>新建案件</h3>
      <form class="form" id="f-case">
        <label>类型
          <select name="kind">
            <option value="residency">身份 / 居留</option>
            <option value="bank">银行账户</option>
            <option value="broker">海外券商</option>
            <option value="tax">税务申报</option>
            <option value="remittance">汇款</option>
            <option value="renewal">续签 / 维护</option>
          </select>
        </label>
        <label>辖区<input name="jurisdiction" value="HK"></label>
        <label>标题<input name="title" required placeholder="如：香港 TTPS 申请"></label>
        <label>目标日期<input name="target_date" type="date"></label>
        <label class="full">备注<textarea name="note" placeholder="可留空"></textarea></label>
        <div class="full row">
          <button class="btn primary" type="submit">创建</button>
          <span class="mini">身份/银行案件会自动生成阶段模板；创建后由你本人推进关键步骤。</span>
        </div>
      </form>
    </div>
  </div>

  <div class="card">
    <h3>全部案件</h3>
    ${(d.items || []).length ? `<table><thead><tr><th>案件</th><th>当前阶段</th><th>进度</th><th>状态</th><th></th></tr></thead><tbody>
      ${d.items.map((c) => `<tr>
        <td><b>${esc(c.title)}</b><div class="mini">${esc(KIND_LABEL[c.kind] || c.kind)} · ${esc(c.jurisdiction)}</div></td>
        <td>${esc(c.current_stage || '—')}</td>
        <td>${bar(c.progress)}</td>
        <td>${chip(c.status === 'closed' ? 't2' : 't1', CASE_STATUS[c.status] || c.status)}</td>
        <td><button class="btn sm" data-case="${c.id}">看详情</button></td>
      </tr>`).join('')}
    </tbody></table>` : '<div class="empty">还没有案件。</div>'}
  </div>`;
}

function bindCaseForm() {
  const f = $('#f-case');
  if (!f || f._bound) return;
  f._bound = true;
  f.onsubmit = async (e) => {
    e.preventDefault();
    const body = Object.fromEntries(new FormData(f).entries());
    const d = await api('/api/cb/cases', 'POST', body);
    if (!d.ok) return toast(d.msg);
    toast('已创建');
    renderTab();
  };
}

function toggleCaseForm() {
  const box = $('#case-form');
  if (box) box.hidden = !box.hidden;
}

function bindCaseRows() {
  view.querySelectorAll('[data-case]').forEach((b) => {
    b.onclick = () => openCase(+b.dataset.case);
  });
}

/* ---------------------------------------------------------------- 案件详情 */
async function openCase(id) {
  const d = await api('/api/cb/cases/' + id);
  if (!d.ok) return toast(d.msg);
  state.detailId = id;
  const c = d.item;
  drawerBody.innerHTML = `
  <h3>${esc(c.title)}</h3>
  <div class="mini" style="margin-bottom:10px">${esc(KIND_LABEL[c.kind] || c.kind)} · ${esc(c.jurisdiction)} · ${esc(CASE_STATUS[c.status] || c.status)} · 目标 ${esc(c.target_date || '未设')}</div>

  <div class="sec">
    <h4>阶段</h4>
    ${c.stages.length ? c.stages.map((s) => `<div class="stage">
      <span class="dot ${s.status}"></span>
      <div class="nm">${esc(s.name)}
        <small>${s.status === 'done' ? '已完成 ' + esc((s.done_at || '').slice(0, 10)) : s.status === 'doing' ? '进行中' : '待开始'}${s.actor ? ' · ' + esc(s.actor) : ''}</small>
      </div>
      ${s.status === 'doing' ? `<button class="btn sm" data-adv="${esc(s.key)}">本人已完成</button>` : ''}
    </div>`).join('') : '<div class="empty">无阶段模板</div>'}
    <div class="mini" style="margin-top:8px">「本人已完成」只表示你手动标记节点；系统不会代提交。</div>
  </div>

  <div class="sec">
    <h4>材料清单（只记状态，不存文件）</h4>
    ${c.documents.length ? `<table><thead><tr><th>材料</th><th>状态</th><th>有效期</th></tr></thead><tbody>
      ${c.documents.map((x) => `<tr><td>${esc(x.doc_type)}</td>
        <td><select data-doc-status="${x.id}">${Object.entries(DOC_STATUS).map(([k, v]) => `<option value="${k}" ${x.status === k ? 'selected' : ''}>${v}</option>`).join('')}</select></td>
        <td>${esc(x.expires_on || '—')}</td></tr>`).join('')}
    </tbody></table>` : '<div class="empty">暂无材料记录</div>'}
    <form class="form" id="f-doc" style="margin-top:10px">
      <label>材料名称<input name="doc_type" required placeholder="如：在职证明"></label>
      <label>状态<select name="status">${Object.entries(DOC_STATUS).map(([k, v]) => `<option value="${k}">${v}</option>`).join('')}</select></label>
      <label>有效期至<input name="expires_on" type="date"></label>
      <div class="full"><button class="btn sm" type="submit">添加材料状态</button></div>
    </form>
  </div>

  <div class="sec">
    <h4>预约</h4>
    ${c.appointments.length ? `<table><tbody>${c.appointments.map((a) => `<tr><td>${esc(a.scheduled_at)}</td><td>${esc(a.kind)}</td><td>${esc(a.location)}</td></tr>`).join('')}</tbody></table>` : '<div class="empty">暂无预约</div>'}
    <form class="form" id="f-appt" style="margin-top:10px">
      <label>时间<input name="scheduled_at" type="datetime-local" required></label>
      <label>类型<input name="kind" value="visit" placeholder="visit / call"></label>
      <label>地点<input name="location" placeholder="网点/线上"></label>
      <div class="full"><button class="btn sm" type="submit">添加预约</button></div>
    </form>
  </div>

  <div class="sec">
    <h4>费用</h4>
    ${c.costs.length ? `<table><tbody>${c.costs.map((x) => `<tr><td>${esc(x.item)}</td><td>${esc(x.currency)} ${x.amount}</td><td>${esc(x.status)}</td></tr>`).join('')}</tbody></table>` : '<div class="empty">暂无费用</div>'}
    <form class="form" id="f-cost" style="margin-top:10px">
      <label>项目<input name="item" required placeholder="如：顾问费"></label>
      <label>金额<input name="amount" type="number" step="0.01" value="0"></label>
      <label>币种<input name="currency" value="HKD"></label>
      <div class="full"><button class="btn sm" type="submit">记一笔</button></div>
    </form>
  </div>`;

  drawer.classList.add('open');

  drawerBody.querySelectorAll('[data-adv]').forEach((b) => {
    b.onclick = async () => {
      const key = b.dataset.adv;
      if (!confirm('确认该阶段已由你本人完成？系统只记录节点，不代提交。')) return;
      const r = await api(`/api/cb/cases/${id}/stages/${key}/advance`, 'POST', { actor: 'user' });
      if (!r.ok) return toast(r.msg);
      openCase(id);
      renderTab();
    };
  });

  drawerBody.querySelectorAll('[data-doc-status]').forEach((sel) => {
    sel.onchange = async () => {
      const doc = c.documents.find((x) => x.id === +sel.dataset.docStatus);
      const r = await api('/api/cb/documents', 'POST', {
        id: doc.id, case_id: id, doc_type: doc.doc_type, status: sel.value,
        expires_on: doc.expires_on || '', vault_ref: doc.vault_ref || '',
      });
      if (!r.ok) toast(r.msg); else toast('已更新');
      openCase(id);
    };
  });

  $('#f-doc').onsubmit = async (e) => {
    e.preventDefault();
    const body = Object.fromEntries(new FormData(e.target).entries());
    body.case_id = id;
    const r = await api('/api/cb/documents', 'POST', body);
    if (!r.ok) return toast(r.msg);
    openCase(id); renderTab();
  };
  $('#f-appt').onsubmit = async (e) => {
    e.preventDefault();
    const body = Object.fromEntries(new FormData(e.target).entries());
    body.case_id = id;
    const r = await api('/api/cb/appointments', 'POST', body);
    if (!r.ok) return toast(r.msg);
    openCase(id); renderTab();
  };
  $('#f-cost').onsubmit = async (e) => {
    e.preventDefault();
    const body = Object.fromEntries(new FormData(e.target).entries());
    body.case_id = id;
    const r = await api('/api/cb/costs', 'POST', body);
    if (!r.ok) return toast(r.msg);
    openCase(id); renderTab();
  };
}

/* ---------------------------------------------------------------- 政策 */
async function renderPolicy() {
  $('#head-actions').innerHTML = `<button class="btn primary" id="new-policy">＋ 录入线索</button>`;
  $('#new-policy').onclick = () => { const b = $('#policy-form'); if (b) b.hidden = !b.hidden; };
  const d = await api('/api/cb/policy/feed?limit=200');
  if (!d.ok) return `<div class="empty">${esc(d.msg)}</div>`;
  return `
  <div class="verify">来源分级：T0 官方 / T1 监管 > T2 机构 > T3 顾问 > T4 社媒线索。T4 只能停留在「线索」，必须用官方链接核实后才能采信。</div>

  <div id="policy-form" hidden>
    <div class="card" style="margin-top:12px">
      <h3>录入政策线索</h3>
      <form class="form" id="f-policy">
        <label>辖区<input name="jurisdiction" value="HK"></label>
        <label>话题<input name="topic" required placeholder="如：TTPS 配额"></label>
        <label>来源等级<select name="source_tier">${Object.entries(TIER_LABEL).map(([k, v]) => `<option value="${k}" ${k === 'T4' ? 'selected' : ''}>${v}</option>`).join('')}</select></label>
        <label>来源链接<input name="source_url" required placeholder="https://"></label>
        <label>发布日期<input name="published_at" type="date"></label>
        <label>生效日期<input name="effective_at" type="date"></label>
        <label class="full">结论 / 说法<textarea name="claim" required placeholder="原文要点，不要加工成结论"></textarea></label>
        <div class="full row"><button class="btn primary" type="submit">保存</button>
          <span class="mini">非 T0/T1 一律按线索保存，不会进入案件依据。</span></div>
      </form>
    </div>
  </div>

  <div class="card">
    <h3>政策流 <span class="mini">${(d.items || []).length} 条</span></h3>
    ${(d.items || []).length ? `<table><thead><tr><th>话题 / 说法</th><th>来源</th><th>状态</th><th></th></tr></thead><tbody>
      ${d.items.map((p) => `<tr>
        <td><b>${esc(p.topic)}</b><div class="mini">${esc(p.jurisdiction)} · ${esc(p.published_at || p.fetched_at.slice(0, 10))}</div><div>${esc(p.claim)}</div></td>
        <td>${chip(p.source_tier.toLowerCase(), p.source_tier)}<a href="${esc(p.source_url)}" target="_blank" rel="noreferrer">打开</a></td>
        <td>${chip(p.status === 'verified' ? 'ok' : p.status === 'disputed' ? 'bad' : 'warn', POLICY_STATUS[p.status])}</td>
        <td>${p.status === 'lead' ? `<button class="btn sm" data-verify="${p.id}">官方核实</button>` : ''}</td>
      </tr>`).join('')}
    </tbody></table>` : '<div class="empty">暂无条目。</div>'}
  </div>`;

  /* 表单绑定在返回后由 bindPolicy 调用 */
}

function bindPolicy() {
  const f = $('#f-policy');
  if (f) f.onsubmit = async (e) => {
    e.preventDefault();
    const body = Object.fromEntries(new FormData(f).entries());
    body.official = false;
    const r = await api('/api/cb/policy', 'POST', body);
    if (!r.ok) return toast(r.msg);
    toast('已保存为' + (r.status === 'verified' ? '已核实' : '线索'));
    renderTab();
  };
  view.querySelectorAll('[data-verify]').forEach((b) => {
    b.onclick = async () => {
      const url = prompt('官方原文链接（T0/T1）：');
      if (!url) return;
      const tier = prompt('来源等级：T0 或 T1', 'T0');
      if (tier !== 'T0' && tier !== 'T1') return toast('只能使用 T0/T1 核实');
      const r = await api(`/api/cb/policy/${b.dataset.verify}/verify`, 'POST', { source_url: url, source_tier: tier });
      if (!r.ok) return toast(r.msg);
      toast('已核实');
      renderTab();
    };
  });
}

/* ---------------------------------------------------------------- 网络 */
async function renderNetwork() {
  $('#head-actions').innerHTML = `
    <button class="btn primary" id="new-asset">＋ 新增资产</button>
    <button class="btn" id="run-check">线路体检</button>`;
  $('#new-asset').onclick = () => { const b = $('#asset-form'); if (b) b.hidden = !b.hidden; };
  $('#run-check').onclick = runCheck;
  const [d, checks] = await Promise.all([
    api('/api/cb/network/assets'),
    api('/api/cb/network/checks?days=7'),
  ]);
  if (!d.ok) return `<div class="empty">${esc(d.msg)}</div>`;
  return `
  <div class="verify">资产台账只存号码/IP 后 4 位。敏感站点（政府、银行、券商）应走合规固定出口；本系统不提供住宅代理伪装所在地。</div>

  <div id="asset-form" hidden>
    <div class="card" style="margin-top:12px">
      <h3>新增网络资产</h3>
      <form class="form" id="f-asset">
        <label>类型<select name="kind">${Object.entries(ASSET_KIND).map(([k, v]) => `<option value="${k}">${v}</option>`).join('')}</select></label>
        <label>服务商<input name="provider" placeholder="运营商 / 云厂商"></label>
        <label>归属地<input name="jurisdiction" value="HK"></label>
        <label>号码 / IP 后 4 位<input name="identifier_tail" maxlength="8" placeholder="只填后 4 位"></label>
        <label>套餐<input name="plan" placeholder="如：30GB/月"></label>
        <label>月费<input name="cost" type="number" step="0.01" value="0"></label>
        <label>币种<input name="currency" value="CNY"></label>
        <label>到期日<input name="renewal_on" type="date"></label>
        <label>绑定用途<input name="bound_services" placeholder="收验证码 / 银行访问"></label>
        <label class="full row" style="flex-direction:row;align-items:center;gap:8px"><input type="checkbox" name="compliant_exit" style="width:auto"> 合规固定出口（仅 fixed_exit 勾选）</label>
        <div class="full"><button class="btn primary" type="submit">保存</button></div>
      </form>
    </div>
  </div>

  <div class="card">
    <h3>资产台账 <span class="mini">${(d.items || []).length} 项</span></h3>
    ${(d.items || []).length ? `<table><thead><tr><th>类型</th><th>服务商</th><th>归属</th><th>标识</th><th>费用</th><th>到期</th><th>状态</th></tr></thead><tbody>
      ${d.items.map((a) => `<tr>
        <td>${esc(ASSET_KIND[a.kind] || a.kind)}</td>
        <td>${esc(a.provider)}<div class="mini">${esc(a.plan)}</div></td>
        <td>${esc(a.jurisdiction)}</td>
        <td>${esc(a.identifier_tail)}</td>
        <td>${esc(a.currency)} ${a.cost}</td>
        <td>${esc(a.renewal_on || '—')}</td>
        <td>${chip(a.status === 'active' ? 'ok' : 'warn', a.status)}${a.compliant_exit ? chip('t1', '合规出口') : ''}</td>
      </tr>`).join('')}
    </tbody></table>` : '<div class="empty">还没有资产记录。</div>'}
  </div>

  <div class="card">
    <h3>近 7 天体检</h3>
    ${(checks.items || []).length ? `<table><thead><tr><th>时间</th><th>目标</th><th>结果</th><th>延迟</th></tr></thead><tbody>
      ${checks.items.slice(0, 60).map((x) => `<tr>
        <td>${esc(x.checked_at.slice(5, 16))}</td>
        <td class="mini">${esc(x.target_url)}</td>
        <td>${chip(x.ok ? 'ok' : 'bad', x.ok ? '可达' : '失败')}</td>
        <td>${x.latency_ms} ms</td>
      </tr>`).join('')}
    </tbody></table>` : '<div class="empty">还没有体检记录。</div>'}
  </div>`;
}

function bindNetwork() {
  const f = $('#f-asset');
  if (f) f.onsubmit = async (e) => {
    e.preventDefault();
    const body = Object.fromEntries(new FormData(f).entries());
    body.compliant_exit = !!f.compliant_exit.checked;
    const r = await api('/api/cb/network/assets', 'POST', body);
    if (!r.ok) return toast(r.msg);
    toast('已保存');
    renderTab();
  };
}

async function runCheck() {
  toast('体检中，最多约 15 秒…');
  const r = await api('/api/cb/network/check', 'POST', { target_group: 'hk_gov' });
  if (!r.ok) return toast(r.msg);
  const ok = r.results.filter((x) => x.ok).length;
  toast(`hk_gov：${ok}/${r.results.length} 可达`);
  renderTab();
}

/* ---------------------------------------------------------------- 路由 */
function setHead(title, sub) {
  $('#title').textContent = title;
  $('#subtitle').textContent = sub;
  $('#head-actions').innerHTML = '';
}

async function renderTab() {
  const tab = state.tab;
  view.innerHTML = '<div class="empty">加载中…</div>';
  if (tab === 'overview') {
    setHead('总览', '身份、银行、政策、网络一屏掌握');
    view.innerHTML = await renderOverview();
  } else if (tab === 'cases') {
    setHead('案件', '阶段跟踪与材料状态；关键步骤由你本人完成');
    view.innerHTML = await renderCases();
    bindCaseForm();
    bindCaseRows();
  } else if (tab === 'policy') {
    setHead('政策', '官方优先，社媒只做线索');
    view.innerHTML = await renderPolicy();
    bindPolicy();
  } else {
    setHead('网络', '境外 SIM/eSIM、固定出口、线路体检与续费');
    view.innerHTML = await renderNetwork();
    bindNetwork();
  }
}

document.querySelectorAll('#nav button').forEach((b) => {
  b.onclick = () => {
    state.tab = b.dataset.tab;
    document.querySelectorAll('#nav button').forEach((x) => x.classList.toggle('on', x === b));
    renderTab();
  };
});

$('#drawer-close').onclick = () => drawer.classList.remove('open');

renderTab();
