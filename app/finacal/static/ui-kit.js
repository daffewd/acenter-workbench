/* ══════════════════════════════════════════════════════════════════════════
   ui-kit.js —— 加载进度条（配合 ui-kit.css 使用，三端共用）
   ──────────────────────────────────────────────────────────────────────────
   规则只有一条，但必须抓住：
     **画面里没有数据的时候才显示进度条；画面有数据的时候绝不显示。**
   不是「页面渲染过一次就退休」——空表格 / 空列表同样属于「没数据」，
   那种时候正该有条在转。判断依据是「内容区现在有没有实质数据」
   （文字量阈值），每次请求开始时重新判断，不是一次性的开关。

   于是：
     · 首屏白屏、切到空视图、接口慢还没回 → 有条
     · 刷新有数据的列表 / 轮询 / 后台同步    → 没有条

   为什么丝滑（之前的坑，别再改回去）：
     1. 宽度用 requestAnimationFrame 每帧推，CSS 上不挂 transition。
        setInterval + transition 会让每次新目标打断上一次过渡，看着一顿一顿。
     2. 延迟 250ms 才露面：三端都有几十毫秒就回来的接口，立刻显示会一闪一闪。
     3. 露面后至少停 400ms 再收。
     4. 一旦画面有了数据，立刻硬退场（80ms），不和内容同框。

   把本文件放在 <head>（三个应用都是）：
     要赶在业务脚本发请求之前挂上拦截，更要赶在浏览器解析那份 20 万字的 index.html
     之前开始计时 —— 否则「白屏那 2 秒」里既没有条也没有画面，用户就会问「进度条呢？」。
   整个文件包在 try 里，出错最多是没有进度条，不影响业务。
   ══════════════════════════════════════════════════════════════════════════ */
(function () {
  'use strict';
  try {
    if (window.__uiKitProgressReady) return;
    window.__uiKitProgressReady = true;

    var el = null, bar = null;
    var active = 0;                 /* 并发请求计数 */
    var revealTries = 0;            /* reveal 因「有旧数据」推迟的次数（见 reveal 注释） */
    var val = 0;                    /* 当前百分比 */
    var raf = 0, lastTs = 0;
    var showTimer = null;           /* 延迟露面的定时器 */
    var hideTimer = null;           /* 淡出后重置的定时器 */
    var watchTimer = null;          /* 内容探测定时器 */
    var showing = false;            /* 条此刻是否可见 */
    var shownAt = 0;                /* 露面时间戳，用于最短停留 */
    var bootPending = false;        /* 首屏那次 begin 是否还欠一个 end */
    var suppressed = false;         /* 面板自绘条接管中（见 UIProgress.suppress） */

    var SHOW_DELAY = 120;           /* 小于这个时长就回来的请求不显示（太快会闪） */
    var HARD_LIMIT = 15000;         /* 兜底：条最多转 15 秒（接口真的挂了也别无限转） */

    /* 锚点：默认条固定在视口正中。子应用可以传一个「返回元素」的函数，
       让条贴着那块区域的中心出现（金融看板要求「进度条放表格区域的中间，
       左边栏和字段名上面不用动」，见 setAnchor）。 */
    var anchorFn = null;
    function place() {
      if (!el) return;
      if (!anchorFn) {
        el.style.left = '50%'; el.style.top = '50%';
        return;
      }
      var t = null;
      try { t = anchorFn(); } catch (_) { t = null; }
      var r = t && t.getBoundingClientRect ? t.getBoundingClientRect() : null;
      if (!r || r.width < 40 || r.height < 20) {   /* 锚点没铺开就退回视口中心 */
        el.style.left = '50%'; el.style.top = '50%';
        return;
      }
      el.style.left = Math.round(r.left + r.width / 2) + 'px';
      el.style.top = Math.round(r.top + r.height / 2) + 'px';
    }

    /* 主内容区：三端都是 .main（不含侧栏）；可用 <body data-ui-main="…"> 覆盖 */
    function mainEl() {
      var sel = (document.body && document.body.dataset && document.body.dataset.uiMain) || '.main';
      return document.querySelector(sel) || document.querySelector('.content') || document.body;
    }

    /* 「画面里已经有数据」的判定。
       不能用文字量 —— 空表格光表头列名就有几十上百字，照样是「没数据」。
       改看真实的数据载体：
         · 表格行里 td 数量 > 1（空态行是 colspan 合并成 1 个 td 的）
         · 列表卡片（岗位卡 / 分组卡 / 概览卡 / 平台行）存在
       并且必须是可见的（多个视图叠在 DOM 里，隐藏的不能算）。 */
    function visible(el) {
      return !!el && (el.offsetParent !== null || el.getClientRects().length > 0);
    }

    /* 节点里是不是「真的填了东西」。
       金融看板首屏会先铺一层占位卡：「上证指数——深证成指——创业板指」，
       字数是够的，但一个数字都没有 —— 那不是数据，是骨架。
       判定：带数字就算有值；纯文字要有 18 个字以上（够长才可能是真内容）。 */
    function hasValue(node) {
      var t = (node.innerText || '').replace(/\s+/g, '');
      if (t.length < 4) return false;
      if (/\d/.test(t)) return true;
      return t.replace(/[—–\-·.。:：/|,，、()（）]/g, '').length >= 18;
    }

    function pageHasData() {
      var m = mainEl();
      if (!m) return false;

      /* 1) 表格：真实数据行 —— td 数量 > 1（空态行是 colspan 合并成一个 td），
         并且真的带了值（骨架行是空壳）。 */
      var rows = m.querySelectorAll('table tbody tr');
      for (var i = 0; i < rows.length; i++) {
        if (!visible(rows[i])) continue;
        if (rows[i].querySelectorAll('td').length > 1 && hasValue(rows[i])) return true;
      }

      /* 2) 列表 / 卡片条目（金融看板首屏是 .ov-market / .ov-mk 指数与市场卡）。
         同样要求带值 —— 公考首屏会先把空壳卡片渲染出来，
         只数节点数量的话会在「还是白屏」的时候就误判成有数据，进度条就不露面了。 */
      var cards = m.querySelectorAll('.job-card, .group-card, .ov-card, .ov-market, .ov-mk, .ov-pc, .opl-row, .acct-income-card, .fx-card');
      for (var j = 0; j < cards.length; j++) {
        if (!visible(cards[j])) continue;
        if (hasValue(cards[j])) return true;
      }

      /* 3) 图表：详情页 K 线是 echarts 的 canvas，DOM 里既没有数据行也没有卡片文字，
         只靠 1/2 会被判成「没数据」，于是图都画完了进度条还挂在下面（2026-11-21 老大截图）。
         画布铺开（>20px）就说明图已经在了 —— 这时 echarts 自己的 showLoading 也够用。 */
      var cvs = m.querySelectorAll('canvas');
      for (var k = 0; k < cvs.length; k++) {
        if (!visible(cvs[k])) continue;
        if (cvs[k].width > 20 && cvs[k].height > 20) return true;
      }

      /* 4) 兜底：文字量很大 **并且** 子节点足够多，才算内容铺开。
         之前只卡 800 字 —— 公考那种一屏几十个面板的静态骨架轻松破 800，
         于是首屏被误判成「已有数据」，进度条永远不露面（用户就问过「进度条呢？」）。 */
      var len = (m.innerText || '').replace(/\s+/g, '').length;
      if (len > 3000 && m.querySelectorAll('*').length >= 20) return true;

      return false;
    }

    /* 调试用：说清「有数据」到底是命中了哪一条规则。
       排查「进度条为什么不出现」时直接调 UIProgress.why()，别再靠猜。 */
    function whyData() {
      var m = mainEl(); if (!m) return 'no-main';
      var rows = m.querySelectorAll('table tbody tr');
      for (var i = 0; i < rows.length; i++) {
        if (!visible(rows[i])) continue;
        if (rows[i].querySelectorAll('td').length > 1 && hasValue(rows[i])) {
          return 'row:' + (rows[i].innerText || '').replace(/\s+/g, '').slice(0, 20);
        }
      }
      var cards = m.querySelectorAll('.job-card, .group-card, .ov-card, .ov-market, .ov-mk, .ov-pc, .opl-row, .acct-income-card, .fx-card');
      for (var j = 0; j < cards.length; j++) {
        if (!visible(cards[j])) continue;
        if (hasValue(cards[j])) {
          return 'card.' + String(cards[j].className).split(' ')[0] + ':' +
                 (cards[j].innerText || '').replace(/\s+/g, '').slice(0, 20);
        }
      }
      var len = (m.innerText || '').replace(/\s+/g, '').length;
      if (len > 3000 && m.querySelectorAll('*').length >= 20) return 'bulk:' + len;
      return 'none(txt=' + len + ',cards=' + cards.length + ',rows=' + rows.length + ')';
    }

    function ensure() {
      if (el && el.isConnected) return true;
      if (!document.body) return false;
      el = document.createElement('div');
      el.className = 'ui-progress';
      bar = document.createElement('i');
      el.appendChild(bar);
      document.body.appendChild(el);
      return true;
    }

    /* 统一时间基准：performance.now() 和 Date.now() 差着 1.7 万亿，
       混用会让「已显示多久」直接算成天文数字，条刚出来就超时退场。 */
    function perfNow() {
      return (window.performance && performance.now) ? performance.now() : Date.now();
    }

    function paint() {
      if (bar) bar.style.width = (val < 100 ? val.toFixed(2) : 100) + '%';
    }

    /* 每帧按真实经过的毫秒数做指数逼近：掉帧时单帧步长自动变大，
       机器卡不会让进度变慢，也不会出现台阶。 */
    function frame(now) {
      var dt = lastTs ? Math.min(now - lastTs, 64) : 16;
      lastTs = now;
      /* 每帧跟着锚点走：切 tab / 展开行会改表格区域的大小，条得跟着回正中心 */
      place();
      if (val < 89.5) {
        var k = 1 - Math.pow(0.5, dt / 800);
        val += (90 - val) * k;
        if (val > 89.5) val = 89.5;
        paint();
      }
      raf = requestAnimationFrame(frame);
    }

    /* 硬退场：画面已经有数据了，不给它慢慢淡出叠在内容上的机会。
       淡出压到 80ms（约 5 帧），肉眼基本看不到它和内容同框。 */
    function hardStop() {
      var quick = (perfNow() - shownAt) < 160;   /* 刚露面就结束：连淡出都省掉，别闪一下 */
      showing = false;
      clearTimeout(showTimer); showTimer = null;
      clearTimeout(hideTimer); hideTimer = null;
      clearTimeout(watchTimer); watchTimer = null;
      cancelAnimationFrame(raf); raf = 0;
      if (!el) return;
      bar.style.transition = 'width .08s linear';
      val = 100;
      paint();
      el.style.transition = quick ? 'none' : 'opacity .08s linear';
      el.classList.remove('is-on');
      /* 条退了，页面上那些「加载中…」文字还回来（它们只是被条顶掉了，没被删） */
      if (document.body) document.body.classList.remove('wb-loading');
      hideTimer = setTimeout(function () {
        if (!el) return;
        el.classList.remove('is-done');
        el.style.transition = '';
        bar.style.transition = 'none';
        val = 0;
        paint();
      }, quick ? 0 : 100);
    }

    /* 露面期间盯着画面：一旦填上数据就立刻退场；
       一直空着就一直转（最多 HARD_LIMIT），这才是「加载中」该有的样子。 */
    function watch() {
      if (!showing) return;
      if (pageHasData()) { hardStop(); return; }
      if (perfNow() - shownAt > HARD_LIMIT) { hardStop(); return; }
      watchTimer = setTimeout(watch, 80);
    }

    /* 🔴 「有数据就放弃」只能算一次采样，不能一次判死（2026-11-20 改）。
       切 scope 的真实时序是：发请求 → 同一帧里把旧行清空。reveal 可能正好抢在
       清空之前那一瞬，看到旧数据就放弃，接下来整段空表等待再也没有条。
       这里改成最多复查 REVEAL_RETRY 次（每次 150ms）：旧数据真被清掉了就出条，
       一直是真数据（纯刷新，本来就不该出条）就安静放弃。 */
    var REVEAL_RETRY = 8;
    function reveal() {
      showTimer = null;
      /* 面板自己挂着加载条（涨停板 / 热门板块 / 明日推荐 / 红利 / 美股面板）：
         全局条一律不露面，否则两条并排在表格中间。 */
      if (suppressed) return;
      /* 延迟期间数据可能已经回来了 —— 那就不该再露面 */
      if (pageHasData()) {
        if (revealTries < REVEAL_RETRY) {
          revealTries++;
          showTimer = setTimeout(reveal, 150);
        } else {
          revealTries = 0;
        }
        return;
      }
      revealTries = 0;
      /* 本脚本在 <head> 里，120ms 时 body 可能还没建出来：等它，别放弃这一次 */
      if (!ensure()) { showTimer = setTimeout(reveal, 60); return; }
      cancelAnimationFrame(raf);
      lastTs = 0;
      val = 3;
      shownAt = perfNow();
      showing = true;
      el.classList.add('is-on');
      el.classList.remove('is-done');
      /* 🔴 有进度条就不再写「加载中…」（2026-11-20 老大要求：一屏只留一条提示）。
         页面上凡是标了 data-loading-text 的元素，条在转的期间一律 visibility:hidden；
         条没露面（纯刷新 / 有旧数据）时它们照常显示 —— 不会出现「什么反馈都没有」。
         用 class 而不是直接改元素，是为了让任何模块都能低成本接入。 */
      if (document.body) document.body.classList.add('wb-loading');
      bar.style.transition = 'none';
      paint();
      place();
      raf = requestAnimationFrame(frame);
      clearTimeout(watchTimer);
      watch();
    }

    function begin() {
      active++;
      /* 并发请求：不重复安排计时。但如果当前既没在转、也没有待触发的 timer
         （前一次已因「有旧数据」放弃），就得补一次 —— 否则一个长请求占着
         active，后面所有 begin 都被挡，表格清空后干等也永远不会出条。 */
      if (active > 1) {
        if (!showing && !showTimer) {
          revealTries = 0;
          showTimer = setTimeout(reveal, SHOW_DELAY);
        }
        return;
      }
      /* 🔴 这里**不能**因为「当前画面有数据」就 return（2026-11-20 改）。
         切市场 / 切 scope 是「先清空表格再拉数」，判定的这一瞬旧数据还在表里，
         一旦在这里放弃，接下来整段空表等待就永远没有条 —— 用户看到的就是
         「空白表格转半天，一条进度都没有」。真正的判定放到 reveal()：
         那时表格已清空 → 出条；数据还在（纯刷新、不需要条）→ 不露面。 */
      if (showing) return;            /* 已经在转了，别重开计时 */
      clearTimeout(hideTimer);
      clearTimeout(showTimer);
      revealTries = 0;
      showTimer = setTimeout(reveal, SHOW_DELAY);
    }

    function end() {
      if (active > 0) active--;
      if (active > 0) return;

      /* 还没露面就结束了 —— 短请求，干脆不显示 */
      if (showTimer) {
        clearTimeout(showTimer);
        showTimer = null;
        return;
      }
      if (!showing) return;

      /* 画面已经填上数据：不等最短停留，立刻退场 */
      if (pageHasData()) { hardStop(); return; }

      /* 请求结束了、画面却还空着（接口返回空 / 还在分批渲染）：
         不急着收，交给 watch 继续盯 —— 数据一到就退，一直空就转到上限。
         这正是「表格空着、进度条却在转」想要的表现。 */
    }

    /* ── 1. 首屏 ── */
    if (document.readyState === 'loading') {
      bootPending = true;
      begin();
    } else if (!pageHasData()) {
      /* 脚本晚于 load 执行、画面又还是空的，也算首屏 */
      bootPending = true;
      begin();
    }
    window.addEventListener('load', function () {
      if (bootPending) { bootPending = false; end(); }
    });

    /* ── 2. fetch ── */
    var _fetch = window.fetch;
    if (typeof _fetch === 'function') {
      window.fetch = function () {
        begin();
        var p = _fetch.apply(this, arguments);
        if (p && typeof p.then === 'function') {
          p.then(function (r) { end(); return r; }, function (e) { end(); throw e; });
        } else {
          end();
        }
        return p;
      };
    }

    /* ── 3. XMLHttpRequest ── */
    var XP = window.XMLHttpRequest;
    if (XP && XP.prototype) {
      var _open = XP.prototype.open;
      var _send = XP.prototype.send;
      XP.prototype.open = function () {
        try { this.__uiKit = true; } catch (_) {}
        return _open.apply(this, arguments);
      };
      XP.prototype.send = function () {
        if (this.__uiKit) {
          try { this.addEventListener('loadend', end); } catch (_) {}
          begin();
        }
        return _send.apply(this, arguments);
      };
    }

    /* ── 4. 对外接口（手动控制 / 调试） ── */
    window.UIProgress = {
      begin: begin,
      end: end,
      isShowing: function () { return showing; },
      /* 还有请求在飞（含还没到露面延迟的）——渲染空态前先问一句：
         有请求在跑就别写「暂无数据」，那是「还没回来」不是「真的没有」（2026-11-21）。 */
      busy: function () { return active > 0; },
      hasData: function () { return pageHasData(); },
      why: whyData,
      /* 把条锚定到某块区域的中心：传 () => element（每次露面/每帧都会重新取，
         元素换了、变大小了都跟着走）。传 null 恢复「视口正中」。 */
      setAnchor: function (fn) { anchorFn = typeof fn === 'function' ? fn : null; place(); },
      /* 面板自绘加载条接管时的「压制」开关（2026-11-20）：
         整页表格（涨停板 / 热门板块 / 明日推荐 / 红利 / 美股三个面板）自己挂了一条
         扫动条，如果全局条也露面就是两条并排。以前靠 end() 压，但 end() 是在请求发出
         **之前**调的 —— 120ms 后 reveal 照样起来。改成真压制：suppressed 期间 reveal 直接放弃。 */
      suppress: function (on) {
        suppressed = !!on;
        if (suppressed) {
          if (showTimer) { clearTimeout(showTimer); showTimer = null; }
          if (showing) hardStop();
          return;
        }
        /* 面板条撤了：如果还有请求在飞、画面又是空的，把全局条补回来 */
        if (active > 0 && !pageHasData()) {
          revealTries = 0;
          clearTimeout(showTimer);
          showTimer = setTimeout(reveal, SHOW_DELAY);
        }
      }
    };
  } catch (e) {
    /* 进度条是锦上添花，任何异常都不该拖垮页面 */
    if (window.console && console.warn) console.warn('[ui-kit]', e);
  }
})();
