/* 公考助手 · 岗位详情面板（点击岗位卡展开的 tab 容器）
   ─────────────────────────────────────────────────────────────────────
   为什么单独一个文件：这段要同时被「推荐 / 性价比 / 浏览」三处复用，
   复制三份必然走样（改一处忘两处）。

   两个关键点，改之前先读：
   1) 明细**按需拉取**：/api/match 与 /api/value 的列表只带年度聚合
      （exam / n / median / min / max），几百个岗位每个都带几百个历史点的话
      接口会长到几 MB。展开这张卡时才 POST /api/history 取逐条明细。
   2) 每个历史点都带 source_file + sheet：悬浮和表格都要能追到
      「这个分到底出自哪份表的哪个部门的哪个职位」——这是这个页面的立身之本。
      算不出来的（无历史参照）就明说「无」，不编。 */
(function () {
  "use strict";

  var DIM = { city: "城市契合", chance: "机会指标", fit: "学历适配", attr: "岗位属性" };
  var LVL = { L1: "点对点", L2: "同口径", L3: "部门级", L4: "跨省参照", none: "无参照" };
  var LVL_CLS = { L1: "ok", L2: "purple", L3: "plain", L4: "warn", none: "" };
  var REQ_CLS = { pass: "ok", fail: "danger", warn: "warn", unknown: "plain" };
  var REQ_ICON = { pass: "✓", fail: "✗", warn: "!", unknown: "?" };

  function num(v) {
    return v == null || v === "" ? null : Number(v);
  }

  window.GKJobDetail = {
    props: {
      job: { type: Object, required: true },
      mode: { type: String, default: "value" },
      target: { type: Number, default: 0 }
    },

    data: function () {
      return {
        tab: "",
        detail: null,
        loading: false,
        err: "",
        hover: null,
        openYears: {},
        enroll: null,
        enrollLoading: false,
        copied: ""
      };
    },

    computed: {
      hist: function () { return (this.detail && this.detail.hist) || this.job.hist || null; },
      cost: function () { return (this.detail && this.detail.cost) || this.job.cost || null; },
      req: function () { return (this.detail && this.detail.req) || this.job.req || []; },
      series: function () { return (this.hist && this.hist.series) || []; },
      // 「你的专业可报」条数：后端 _pack 给的 mine_n（逐条比对专业栏是否含用户专业）
      mineN: function () { return (this.hist && this.hist.mine_n) || 0; },
      sampleN: function () { return (this.hist && this.hist.sample_total) || 0; },
      // 国考职位表里有 phone1/phone2/phone3 三格电话（有的岗位分属不同处室），合并成一行显示
      phones: function () {
        var j = this.job || {};
        var out = [];
        ["phone1", "phone2", "phone3"].forEach(function (k) {
          var v = String(j[k] == null ? "" : j[k]).trim();
          if (v && v !== "无" && out.indexOf(v) < 0) out.push(v);
        });
        return out.join(" / ");
      },
      // 原表里「单位网站」大量是「无」，别把「无」渲染成一个链接；
      // 还有 「www.pbc.gov.cn」 这种没写协议的，不补 https:// 会变成相对路径跳到本站 404
      site: function () {
        var v = String((this.job && (this.job.dept_website || this.job.website)) || "").trim();
        if (v === "无" || v === "—" || !v) return "";
        if (!/^https?:\/\//i.test(v)) v = "https://" + v.replace(/^\/+/, "");
        return v;
      },

      tabs: function () {
        var out = [{ k: "score", label: "历年分数线" }, { k: "cost", label: "收入房价比" }];
        if (this.dims.length) out.push({ k: "dim", label: "得分构成" });
        // 门槛核验常驻：结构化条件可能一条都核不出来，但「备注原文」里常藏一票否决项
        out.push({ k: "req", label: "门槛核验" });
        if (this.insight) out.push({ k: "unit", label: "单位与职级" });
        out.push({ k: "code", label: "代码与报名" });
        return out;
      },
      defaultTab: function () {
        // 固定落在「历年分数线」：明细是异步拉的，先乐观显示这一页，
        // 免得加载完再跳 tab（实测会闪一下）。没有历史数据时面板自己会说明原因。
        return "score";
      },
      activeTab: function () {
        var ks = this.tabs.map(function (t) { return t.k; });
        return ks.indexOf(this.tab) >= 0 ? this.tab : this.defaultTab;
      },

      insight: function () { return (this.detail && this.detail.job && this.detail.job.insight) || this.job.insight || null; },

      levelName: function () { return LVL[(this.hist && this.hist.level) || "none"]; },
      levelCls: function () { return LVL_CLS[(this.hist && this.hist.level) || "none"]; },
      schemeLabel: function () {
        if (this.detail && this.detail.scheme_label) return this.detail.scheme_label;
        if (!this.hist) return "—";
        return this.hist.scheme === "mixed" ? "行测+申论+专业科目（合成分）" : "行测+申论";
      },
      targetLine: function () {
        var t = this.target || (this.detail && this.detail.target_score) || 0;
        if (!t || !this.hist || this.hist.scheme !== "normal") return null;
        return t;
      },
      margin: function () {
        if (this.detail && this.detail.pass_margin != null) return this.detail.pass_margin;
        return this.job.pass_margin == null ? null : this.job.pass_margin;
      },
      srcFiles: function () {
        var st = this.detail && this.detail.history_stats;
        if (!st || !st.files) return [];
        return st.files.map(function (f) { return f.file; });
      },

      /* 得分构成：match 用 parts（score 0~100 / weight 满分），value 用四个 *_score */
      dims: function () {
        var j = this.job, out = [], i, p;
        if (j.parts && j.parts.length) {
          for (i = 0; i < j.parts.length; i++) {
            p = j.parts[i];
            out.push({
              name: DIM[p.dim] || p.dim, score: p.score, weight: p.weight,
              contrib: (p.score * p.weight / 100).toFixed(1), why: p.why || ""
            });
          }
          return out;
        }
        if (j.chance_score != null) {
          var rows = [
            ["上岸难度", j.chance_score, 35], ["性价比", j.value_score, 35],
            ["工作对口", j.fit_score, 15], ["城市契合", j.city_score, 15]
          ];
          for (i = 0; i < rows.length; i++) {
            out.push({
              name: rows[i][0], score: rows[i][1], weight: rows[i][2],
              contrib: (rows[i][1] * rows[i][2] / 100).toFixed(1), why: ""
            });
          }
          return out;
        }
        return out;
      },

      /* 折线图几何：viewBox 固定 1100×250，宽度由 CSS 撑满，百分比定位 tooltip 才准。
         别把 W 调小：卡片宽 1270px 时 svg 会整体放大，680 宽的 viewBox 会被拉到 400px 高、字号也跟着放大。 */
      chart: function () {
        var S = this.series, i, j, s, ps, v;
        if (!S || !S.length) return null;
        var W = 1100, H = 250, L = 52, R = 22, T = 20, B = 40;
        var vals = [];
        for (i = 0; i < S.length; i++) {
          s = S[i]; ps = s.points || [];
          if (ps.length) { for (j = 0; j < ps.length; j++) vals.push(ps[j].score); }
          else { vals.push(s.min); vals.push(s.max); }
          vals.push(s.median);
        }
        var tg = this.targetLine;
        if (tg) vals.push(tg);
        var lo = Math.min.apply(null, vals), hi = Math.max.apply(null, vals);
        var pad = Math.max(2, (hi - lo) * 0.12);
        lo = Math.floor(lo - pad); hi = Math.ceil(hi + pad);
        if (hi - lo < 8) { hi += 4; lo -= 4; }
        var plotW = W - L - R, plotH = H - T - B;
        var band = plotW / S.length;
        var yOf = function (x) { return T + (hi - x) / (hi - lo) * plotH; };

        var ticks = [], step = (hi - lo) / 4;
        for (i = 0; i <= 4; i++) {
          v = lo + step * i;
          ticks.push({ v: Math.round(v * 10) / 10, y: yOf(v) });
        }

        var groups = [];
        for (i = 0; i < S.length; i++) {
          s = S[i];
          // 按分数升序排：散点从左往右就是由低到高，肉眼扫一眼就知道分布，不会横竖交叉乱跳
          var ps = (s.points || []).slice().sort(function (a, b) { return (a.score || 0) - (b.score || 0); });
          /* 散点簇宽要**封顶**。以前是 band*0.68：只有 2 个年度时 band≈513 → 簇宽 349px，
             同一年的 3 条记录被摊到 cx±174，最右边那条贴着画布右边缘，看着像「多出一个年份」。
             封顶 110 后，任意年度数量下都只在年份刻度附近一小撮。 */
          var cx = L + band * (i + 0.5), span = Math.min(band * 0.62, 110), dots = [];
          for (j = 0; j < ps.length; j++) {
            dots.push({
              p: ps[j],
              x: cx + (ps.length === 1 ? 0 : (span * (j / (ps.length - 1)) - span / 2)),
              y: yOf(ps[j].score),
              r: ps.length > 24 ? 2.6 : (ps.length > 8 ? 3.2 : 4)
            });
          }
          groups.push({
            exam: s.exam, short: String(s.exam).replace("国考", ""), n: s.n,
            median: s.median, min: s.min, max: s.max, cx: cx, my: yOf(s.median),
            yMin: yOf(s.max), yMax: yOf(s.min), dots: dots
          });
        }
        var line = groups.map(function (g, k) {
          return (k ? "L" : "M") + g.cx.toFixed(1) + " " + g.my.toFixed(1);
        }).join(" ");

        return {
          W: W, H: H, L: L, R: R, T: T, B: B, plotH: plotH,
          ticks: ticks, groups: groups, line: line,
          target: tg ? { v: tg, y: yOf(tg) } : null
        };
      },

      tipStyle: function () {
        var c = this.chart;
        if (!this.hover || !c) return { display: "none" };
        var xp = this.hover.x / c.W * 100, yp = this.hover.y / c.H * 100;
        var tx = xp > 58 ? "-100%" : (xp < 20 ? "0%" : "-50%");
        return { left: xp + "%", top: yp + "%", transform: "translate(" + tx + ", -114%)" };
      },

      yearRows: function () {
        var S = this.series, out = [];
        for (var i = 0; i < S.length; i++) {
          var pts = (S[i].points || []).slice().sort(function (a, b) { return b.score - a.score; });
          out.push({ exam: S[i].exam, n: S[i].n, median: S[i].median,
                     min: S[i].min, max: S[i].max, pts: pts });
        }
        return out;
      },

      ratioPct: function () {
        var r = this.cost && this.cost.price_income_ratio;
        if (r == null) return 0;
        return Math.max(2, Math.min(100, Math.round(r / 60 * 100)));
      },
      ratioCls: function () {
        var r = this.cost && this.cost.price_income_ratio;
        if (r == null) return "";
        return r <= 15 ? "ok" : (r <= 30 ? "warn" : "danger");
      }
    },

    watch: {
      activeTab: function (k) {
        if (k === "code") this.loadEnroll();
      },
      "job.uid": function () {
        this.detail = null; this.tab = ""; this.hover = null;
        this.openYears = {}; this.enroll = null;
        this.load();
      }
    },

    mounted: function () {
      this.load();
      if (this.activeTab === "code") this.loadEnroll();
    },

    methods: {
      load: function () {
        var self = this;
        if (this.detail || this.loading) return;
        this.loading = true;
        this.err = "";
        return fetch("/api/history", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ job: this.job, target_score: this.target || 0 })
        }).then(function (r) { return r.json(); }).then(function (d) {
          self.loading = false;
          if (!d || !d.ok) { self.err = (d && d.detail) || "取明细失败"; return; }
          self.detail = d;
        }).catch(function (e) {
          self.loading = false;
          self.err = "取明细失败：" + (e && e.message ? e.message : e);
        });
      },

      loadEnroll: function () {
        var self = this;
        if (this.enroll || this.enrollLoading || !this.job.job_code) return;
        if (this.job.enroll) { this.enroll = this.job.enroll; return; }
        this.enrollLoading = true;
        var qs = "code=" + encodeURIComponent(this.job.job_code || "")
          + "&dept=" + encodeURIComponent(this.job.dept_name || "")
          + "&name=" + encodeURIComponent(this.job.position_name || "");
        fetch("/api/enroll?" + qs).then(function (r) { return r.json(); })
          .then(function (d) {
            self.enrollLoading = false;
            self.enroll = d || { ok: false, detail: "查询失败" };
          })
          .catch(function () {
            self.enrollLoading = false;
            self.enroll = { ok: false, detail: "网络请求失败" };
          });
      },

      copy: function (text, key) {
        var self = this;
        if (!text) return;
        var done = function () {
          self.copied = key;
          setTimeout(function () { if (self.copied === key) self.copied = ""; }, 1500);
        };
        if (navigator.clipboard && navigator.clipboard.writeText) {
          navigator.clipboard.writeText(text).then(done, function () { self.fallbackCopy(text, done); });
        } else {
          this.fallbackCopy(text, done);
        }
      },
      fallbackCopy: function (text, done) {
        var ta = document.createElement("textarea");
        ta.value = text;
        ta.style.position = "fixed";
        ta.style.opacity = "0";
        document.body.appendChild(ta);
        ta.select();
        try { document.execCommand("copy"); } catch (e) { /* 老浏览器兜底 */ }
        document.body.removeChild(ta);
        done();
      },

      visiblePoints: function (y) {
        if (this.openYears[y.exam] || y.pts.length <= 6) return y.pts;
        return y.pts.slice(0, 6);
      },
      toggleYear: function (exam) {
        this.openYears[exam] = !this.openYears[exam];
      },

      reqCls: function (s) { return REQ_CLS[s] || "plain"; },
      reqIcon: function (s) { return REQ_ICON[s] || "·"; },
      dirCls: function (d) { return d === "tech" ? "purple" : "plain"; },
      years: function (n) { return n == null ? "—" : n + " 年"; },
      wan: function (v) { return v == null ? "—" : v + " 万"; }
    },

    template: [
      '<div class="dt" @click.stop>',
      '  <div class="dt-tabs">',
      '    <button type="button" class="dt-tab" v-for="t in tabs" :key="t.k"',
      '            :class="{ on: activeTab === t.k }" @click="tab = t.k">{{ t.label }}</button>',
      '    <span class="dt-grow"></span>',
      '    <button type="button" class="dt-close" title="收起" @click="$emit(\'close\')">收起</button>',
      '  </div>',

      '  <div class="dt-loading" v-if="loading"><span class="spin"></span>正在取历年明细…</div>',
      '  <div class="dt-note danger" v-if="err">{{ err }}</div>',

      /* ---------------- 历年分数线 ---------------- */
      '  <div class="dt-panel" v-if="activeTab === \'score\'">',
      '    <div class="dt-kpi">',
      '      <div class="dt-kpi-item">',
      '        <div class="dt-kpi-label">预测进面分</div>',
      '        <div class="dt-kpi-value">{{ (hist && hist.pred) || "—" }}</div>',
      '        <div class="dt-kpi-sub"><span class="tag" :class="levelCls">{{ levelName }}</span></div>',
      '      </div>',
      '      <div class="dt-kpi-item" v-if="margin != null">',
      '        <div class="dt-kpi-label">对目标 {{ target || (detail && detail.target_score) }} 分</div>',
      '        <div class="dt-kpi-value" :class="margin >= 0 ? \'ok\' : \'danger\'">',
      '          {{ margin >= 0 ? "+" : "" }}{{ margin }}',
      '        </div>',
      '        <div class="dt-kpi-sub">{{ margin >= 0 ? "够分" : "还差 " + Math.abs(margin) + " 分" }}</div>',
      '      </div>',
      '      <div class="dt-kpi-item">',
      '        <div class="dt-kpi-label">取样记录</div>',
      '        <div class="dt-kpi-value">{{ (hist && hist.sample_total) || 0 }}</div>',
      '        <div class="dt-kpi-sub">条 · {{ series.length }} 个年度</div>',
      '      </div>',
      // 「你的专业可报」单列一格：方向只是分数可比性的代理，报名资格才是硬的。
      // 老大原话「我是信息与通信工程，必须能报」—— 所以要把「我能报几条」直接摆在 KPI 上。
      '      <div class="dt-kpi-item">',
      '        <div class="dt-kpi-label">你的专业可报</div>',
      '        <div class="dt-kpi-value" :class="mineN === sampleN ? \'ok\' : (mineN ? \'\' : \'danger\')">{{ mineN }}</div>',
      '        <div class="dt-kpi-sub">/ {{ sampleN }} 条专业栏含你的专业</div>',
      '      </div>',
      '      <div class="dt-kpi-item">',
      '        <div class="dt-kpi-label">分数口径</div>',
      '        <div class="dt-kpi-value sm">{{ schemeLabel }}</div>',
      '        <div class="dt-kpi-sub">不同口径不混算</div>',
      '      </div>',
      '    </div>',

      '    <div class="dt-note" v-if="hist">{{ hist.src }}</div>',
      '    <div class="dt-note warn" v-if="hist && hist.note">⚠ {{ hist.note }}</div>',
      '    <div class="dt-note" v-if="hist && !series.length">这个岗位在近 3 年里没有任何同方向的历史进面记录，所以不预测分数 —— 没有数据就不编。</div>',

      '    <div class="dt-chart-wrap" v-if="chart" @mouseleave="hover = null">',
      '      <svg class="dt-chart" :viewBox="\'0 0 \' + chart.W + \' \' + chart.H">',
      '        <g class="dt-grid">',
      '          <line v-for="t in chart.ticks" :key="\'g\' + t.v" :x1="chart.L" :x2="chart.W - chart.R" :y1="t.y" :y2="t.y"/>',
      '          <text v-for="t in chart.ticks" :key="\'y\' + t.v" :x="chart.L - 8" :y="t.y + 3.5" text-anchor="end">{{ t.v }}</text>',
      '        </g>',
      '        <line v-if="chart.target" class="dt-tline" :x1="chart.L" :x2="chart.W - chart.R" :y1="chart.target.y" :y2="chart.target.y"/>',
      '        <text v-if="chart.target" class="dt-tlabel" :x="chart.W - chart.R" :y="chart.target.y - 6" text-anchor="end">你的目标 {{ chart.target.v }}</text>',
      // 每个年度一根淡竖线：把「同一年的那簇散点」钉在刻度上，否则年度少的时候
      // 散点横着摊开、最左那条会落在两个年份标签之间，看着像多出一个年份。
      '        <g class="dt-vgrid">',
      '          <line v-for="g in chart.groups" :key="\'v\' + g.exam" :x1="g.cx" :x2="g.cx" :y1="chart.T" :y2="chart.H - chart.B"/>',
      '        </g>',
      '        <path class="dt-path" :d="chart.line"/>',
      '        <g v-for="g in chart.groups" :key="g.exam">',
      '          <line class="dt-whisker" :x1="g.cx" :x2="g.cx" :y1="g.yMin" :y2="g.yMax"/>',
      '          <circle v-for="(d, k) in g.dots" :key="k" class="dt-dot"',
      '                  :class="{ hot: hover && hover.key === g.exam + \'-\' + k }"',
      '                  :cx="d.x" :cy="d.y" :r="d.r"',
      '                  @mouseenter="hover = { key: g.exam + \'-\' + k, kind: \'pt\', x: d.x, y: d.y, p: d.p, g: g }"/>',
      '        </g>',
      '        <g v-for="g in chart.groups" :key="\'m\' + g.exam">',
      '          <circle class="dt-median" :cx="g.cx" :cy="g.my" r="5"',
      '                  @mouseenter="hover = { key: \'med-\' + g.exam, kind: \'med\', x: g.cx, y: g.my, g: g }"/>',
      '          <text class="dt-xlabel" :x="g.cx" :y="chart.H - 18" text-anchor="middle">{{ g.short }}</text>',
      '          <text class="dt-xsub" :x="g.cx" :y="chart.H - 6" text-anchor="middle">n={{ g.n }}</text>',
      '        </g>',
      '      </svg>',

      '      <div class="dt-tip" v-if="hover" :style="tipStyle">',
      '        <template v-if="hover.kind === \'pt\'">',
      '          <div class="dt-tip-head"><b>{{ hover.g.exam }} · {{ hover.p.score }} 分</b>',
      '            <span class="tag mini" :class="dirCls(hover.p.dir)">{{ hover.p.dir_label }}</span></div>',
      '          <div class="dt-tip-row">{{ hover.p.dept }}<template v-if="hover.p.agency"> · {{ hover.p.agency }}</template></div>',
      '          <div class="dt-tip-row dim">{{ hover.p.name }}</div>',
      '          <div class="dt-tip-row"><span class="tag mini" :class="hover.p.mine ? \'purple\' : \'plain\'">',
      '            {{ hover.p.mine ? "你的专业可报" : "专业栏不含你的专业" }}</span>',
      '            <span v-if="hover.p.mine" class="dt-mine-why">{{ hover.p.mine_why }}</span></div>',
      '          <div class="dt-tip-row kv"><i>专业</i>{{ hover.p.major || "（该表未填）" }}</div>',
      '          <div class="dt-tip-row kv"><i>描述</i>{{ hover.p.desc || "（该表未填）" }}</div>',
      '          <div class="dt-tip-row">{{ hover.p.city }} · {{ hover.p.lvl }} · {{ hover.p.attr }}</div>',
      '          <div class="dt-tip-row mono">部门代码 {{ hover.p.dc }} ｜ 职位代码 {{ hover.p.jc }}</div>',
      '          <div class="dt-tip-src">来源：{{ hover.p.file }}<template v-if="hover.p.sheet"> · {{ hover.p.sheet }}</template></div>',
      '        </template>',
      '        <template v-else>',
      '          <div class="dt-tip-head"><b>{{ hover.g.exam }} 中位 {{ hover.g.median }} 分</b></div>',
      '          <div class="dt-tip-row">{{ hover.g.n }} 条同口径记录，区间 {{ hover.g.min }} ~ {{ hover.g.max }}</div>',
      '          <div class="dt-tip-row dim">折线连的是各年度中位数；竖线是当年最低~最高</div>',
      '          <div class="dt-tip-src">来源见下方逐条明细</div>',
      '        </template>',
      '      </div>',
      '    </div>',

      '    <div class="dt-years" v-if="yearRows.length">',
      '      <div class="dt-note">',
      '        <b>怎么核对</b>：① 看<b>专业</b>栏里有没有你的专业 —— 有「<span class="tag mini purple">可报</span>」标记的，就是你能报的岗；',
      '        ② 职位名往往一模一样（人行一堆「综合业务部门一级主任科员及以下」），靠<b>工作描述</b>区分方向；',
      '        ③ 方向标签只影响「分数可比性」，不影响你能不能报 —— 方向不同但专业栏含你专业的记录<b>也会保留并标记</b>。',
      '        觉得哪条对不上，直接告诉我。',
      '      </div>',
      '      <div class="dt-year" v-for="y in yearRows" :key="y.exam">',
      '        <div class="dt-year-head">',
      '          <span class="dt-year-name">{{ y.exam }}</span>',
      '          <span class="tag plain">{{ y.n }} 条</span>',
      '          <span class="dt-year-med">中位 <b>{{ y.median }}</b></span>',
      '          <span class="dt-year-range">{{ y.min }} ~ {{ y.max }}</span>',
      '        </div>',
      '        <div class="dt-row dt-row-head">',
      '          <span>分数</span><span>机构 · 职位 ／ 专业 ／ 工作描述</span><span>城市 · 层级</span><span>来源</span>',
      '        </div>',
      '        <div class="dt-row" v-for="(p, k) in visiblePoints(y)" :key="k">',
      '          <span class="dt-score">{{ p.score }}%</span>',
      '          <span class="dt-org">',
      '            <span class="dt-org-top"><b>{{ p.dept }}</b><template v-if="p.agency"> · {{ p.agency }}</template>',
      '              <span class="tag mini" :class="dirCls(p.dir)">{{ p.dir_label || "未判" }}</span>',
      '              <span class="tag mini" :class="p.mine ? \'purple\' : \'plain\'">{{ p.mine ? "可报" : "专业不符" }}</span></span>',
      '            <em>{{ p.name }}</em>',
      '            <span class="dt-kv"><i>专业</i>{{ p.major || "（该表未填专业）" }}</span>',
      '            <span class="dt-kv"><i>描述</i>{{ p.desc || "（该表未填描述）" }}</span>',
      '          </span>',
      '          <span class="dt-city">{{ p.city }}<em>{{ p.lvl }} · {{ p.attr }}</em><em>{{ p.dc }} / {{ p.jc }}</em></span>',
      '          <span class="dt-srccell">{{ p.sheet || "—" }}<em>{{ p.file }}</em></span>',
      '        </div>',
      '        <button type="button" class="dt-more" v-if="y.pts.length > 6" @click="toggleYear(y.exam)">',
      '          {{ openYears[y.exam] ? "收起" : "展开全部 " + y.pts.length + " 条" }}',
      '        </button>',
      '      </div>',
      '      <div class="dt-note dim" v-if="srcFiles.length">',
      '        数据来源：{{ srcFiles.join("；") }}（共 {{ detail.history_stats.total }} 条，已剔除 0 分无效记录）',
      '      </div>',
      '    </div>',
      '  </div>',

      /* ---------------- 收入房价比 ---------------- */
      '  <div class="dt-panel" v-if="activeTab === \'cost\'">',
      '    <div class="dt-kpi" v-if="cost">',
      '      <div class="dt-kpi-item">',
      '        <div class="dt-kpi-label">净房价收入比</div>',
      '        <div class="dt-kpi-value" :class="ratioCls">{{ cost.price_income_ratio }}</div>',
      '        <div class="dt-kpi-sub">年 · 越小越舒服</div>',
      '      </div>',
      '      <div class="dt-kpi-item">',
      '        <div class="dt-kpi-label">毛口径（参考）</div>',
      '        <div class="dt-kpi-value sm">{{ cost.price_income_ratio_gross }}</div>',
      '        <div class="dt-kpi-sub">年 · 不扣生活成本</div>',
      '      </div>',
      '      <div class="dt-kpi-item">',
      '        <div class="dt-kpi-label">净结余 / 年</div>',
      '        <div class="dt-kpi-value sm">{{ wan(cost.net_income) }}</div>',
      '        <div class="dt-kpi-sub">可买 {{ cost.sqm_per_year }} ㎡</div>',
      '      </div>',
      '      <div class="dt-kpi-item">',
      '        <div class="dt-kpi-label">全包收入</div>',
      '        <div class="dt-kpi-value sm">{{ wan(cost.income && cost.income.mid) }}</div>',
      '        <div class="dt-kpi-sub">到手现金 {{ wan(cost.income_cash) }}</div>',
      '      </div>',
      '    </div>',

      '    <div class="dt-ratio" v-if="cost && cost.price_income_ratio != null">',
      '      <div class="dt-ratio-track"><span class="dt-ratio-fill" :class="ratioCls" :style="{ width: ratioPct + \'%\' }"></span></div>',
      '      <div class="dt-ratio-legend"><span>0</span><span>15 年 · 可控</span><span>30 年 · 偏紧</span><span>60 年+</span></div>',
      '    </div>',

      '    <div class="dt-block" v-if="cost">',
      '      <div class="dt-block-h">钱的算法（净可支配收入口径）</div>',
      '      <div class="dt-line">房价 <b>{{ cost.price }}</b> 元/㎡（{{ cost.price_note }}）；一套 {{ cost.house_sqm }}㎡ ＝ <b>{{ cost.house_total_wan }} 万</b></div>',
      '      <div class="dt-line">全包收入 {{ cost.income_raw && cost.income_raw.mid }} 万 × 中央垂管系数 {{ cost.central_factor }}（{{ cost.central_sys }}）<template v-if="cost.county"> × 县域系数 {{ cost.county_factor }}</template> ＝ {{ cost.income && cost.income.mid }} 万</div>',
      '      <div class="dt-line">到手现金：{{ cost.income && cost.income.mid }} 万 × {{ cost.cash_ratio }} ＝ {{ cost.income_cash }} 万（公积金等非现金部分先剔除）</div>',
      '      <div class="dt-line">生活成本：房租 {{ cost.living && cost.living.rent_psm }} 元/㎡ × {{ cost.living && cost.living.rent_area_sqm }}㎡ × 12 ＝ {{ cost.living && cost.living.rent_year_wan }} 万 ＋ 餐饮 {{ cost.living && cost.living.food_wan }} 万 ＋ 交通 {{ cost.living && cost.living.transport_wan }} 万 ＋ 其他必需 {{ cost.living && cost.living.other_wan }} 万 ＝ {{ cost.living && cost.living.total_wan }} 万</div>',
      '      <div class="dt-line">净可支配：{{ cost.income_cash }} 万 − {{ cost.living && cost.living.total_wan }} 万 ＝ <b>{{ cost.net_income }} 万</b></div>',
      '      <div class="dt-line"><b>{{ cost.house_total_wan }} 万 ÷ {{ cost.net_income }} 万 ＝ {{ cost.price_income_ratio }} 年</b>（毛收入口径 {{ cost.price_income_ratio_gross }} 年）</div>',
      '      <div class="dt-line dim">依据：{{ cost.basis }}</div>',
      '      <div class="dt-line dim">置信度：{{ cost.confidence }}</div>',
      '      <div class="dt-links" v-if="cost.sources">',
      '        <a :href="cost.sources.price.url" target="_blank" rel="noopener" @click.stop>房价：{{ cost.sources.price.name }}</a>',
      '        <a :href="cost.sources.price_check.url" target="_blank" rel="noopener" @click.stop>交叉核对：{{ cost.sources.price_check.name }}</a>',
      '        <a :href="cost.sources.income.url" target="_blank" rel="noopener" @click.stop>收入：{{ cost.sources.income.name }}</a>',
      '        <a :href="cost.sources.living.url" target="_blank" rel="noopener" @click.stop>生活成本：{{ cost.sources.living.name }}</a>',
      '        <a :href="cost.sources.rent.url" target="_blank" rel="noopener" @click.stop>房租：{{ cost.sources.rent.name }}</a>',
      '      </div>',
      '    </div>',
      '    <div class="dt-note" v-else>该岗位所在城市没有成本模型，算不出房价收入比 —— 不填假数字。</div>',
      '  </div>',

      /* ---------------- 得分构成 ---------------- */
      '  <div class="dt-panel" v-if="activeTab === \'dim\'">',
      '    <div class="dt-block">',
      '      <div class="dt-block-h">四维匹配度（左侧是这一项的匹配度，右侧是加权后贡献）</div>',
      '      <div class="dim-row" v-for="d in dims" :key="d.name">',
      '        <span class="dim-name">{{ d.name }}</span>',
      '        <span class="dim-bar"><span class="dim-fill" :style="{ width: d.score + \'%\' }"></span></span>',
      '        <span class="dim-score">{{ d.contrib }}<span style="color:var(--dim);font-weight:400">/{{ d.weight }}</span></span>',
      '      </div>',
      '      <div class="dt-line" v-for="d in dims" :key="d.name + \'w\'" v-show="d.why">· {{ d.why }}</div>',
      '      <div class="dt-line dim" v-if="job.total != null">匹配度 {{ job.total }}%（四维加权，只在同一份画像内可比）</div>',
      '    </div>',
      '  </div>',

      /* ---------------- 门槛核验 ---------------- */
      '  <div class="dt-panel" v-if="activeTab === \'req\'">',
      '    <div class="dt-block">',
      '      <div class="dt-block-h">逐条核验（✓ 满足 / ✗ 不满足 / ! 待核实）</div>',
      '      <div class="dt-line" v-for="r in req" :key="r.item">',
      '        <span class="tag" :class="reqCls(r.status)" style="margin-right:6px;">{{ reqIcon(r.status) }} {{ r.item }}</span>',
      '        需要 {{ r.need }}，你是 {{ r.you }} —— {{ r.why }}',
      '      </div>',
      '      <div class="dt-line dim" v-if="!req.length">没有可机械核验的条件项。</div>',
      '    </div>',
      '    <div class="dt-block" v-if="job.remark">',
      '      <div class="dt-block-h">备注原文（一票否决项常藏在这里）</div>',
      '      <div class="dt-line">{{ job.remark }}</div>',
      '    </div>',
      '  </div>',

      /* ---------------- 单位与职级 ---------------- */
      '  <div class="dt-panel" v-if="activeTab === \'unit\'">',
      '    <div class="dt-block" v-if="insight">',
      '      <div class="dt-block-h">单位与职级（依据 + 可核查链接）</div>',
      '      <div class="ui-row" v-for="it in insight.items" :key="it.key">',
      '        <div class="ui-head">',
      '          <span class="ui-name">{{ it.name }}</span>',
      '          <span class="tag plain" v-if="it.tag">{{ it.tag }}</span>',
      '          <span class="ui-value">{{ it.value }}</span>',
      '        </div>',
      '        <div class="ui-basis">依据：{{ it.basis }}</div>',
      '        <div class="ui-links" v-if="it.links && it.links.length">',
      '          <a v-for="l in it.links" :key="l.url" :href="l.url" target="_blank" rel="noopener" @click.stop>{{ l.name }}</a>',
      '        </div>',
      '      </div>',
      '    </div>',
      '  </div>',

      /* ---------------- 代码与报名 ---------------- */
      '  <div class="dt-panel" v-if="activeTab === \'code\'">',
      '    <div class="dt-block">',
      '      <div class="dt-block-h">代码（报名系统里按它搜）</div>',
      '      <div class="code-row">',
      '        <span class="code-item" v-if="job.dept_code">单位代码 <b>{{ job.dept_code }}</b>',
      '          <button type="button" class="copy-btn" @click.stop="copy(job.dept_code, \'dept\')">{{ copied === "dept" ? "已复制" : "复制" }}</button>',
      '        </span>',
      '        <span class="code-item" v-if="job.job_code">职位代码 <b>{{ job.job_code }}</b>',
      '          <button type="button" class="copy-btn" @click.stop="copy(job.job_code, \'job\')">{{ copied === "job" ? "已复制" : "复制" }}</button>',
      '        </span>',
      '      </div>',
      '      <div class="dt-line dim">{{ job.org_level }} · 进面比例 {{ job.interview_ratio }} · {{ job.exam_category }} · 招 {{ job.headcount }} 人</div>',
      '    </div>',

      '    <div class="dt-block">',
      '      <div class="dt-block-h">工作地点与联系方式（原表字段）</div>',
      '      <div class="dt-line" v-if="job.work_city">工作地点：{{ job.work_city }}</div>',
      '      <div class="dt-line" v-if="job.hukou_city && job.hukou_city !== \'无限制\'">户籍要求：{{ job.hukou_city }}</div>',
      '      <div class="dt-line" v-if="phones">咨询电话：{{ phones }}</div>',
      '      <div class="dt-line" v-if="site">单位网站：<a :href="site" target="_blank" rel="noopener" @click.stop>{{ site }}</a></div>',
      '      <div class="dt-line dim" v-if="!phones && !site">原表这两格填的是「无」</div>',
      '    </div>',

      '    <div class="dt-block">',
      '      <div class="dt-block-h">当前报名（粉笔职位库）</div>',
      '      <div class="dt-loading" v-if="enrollLoading"><span class="spin"></span>查询中…</div>',
      '      <template v-else-if="enroll && enroll.matched">',
      '        <div class="dt-line"><b>{{ enroll.approved_label || "过审" }} {{ enroll.approved }} 人</b>',
      '          <template v-if="enroll.ratio"> · 报录比 {{ enroll.ratio }}:1</template>',
      '          · 招 {{ enroll.employ }} 人',
      '        </div>',
      '        <div class="dt-line dim">更新于 {{ enroll.as_of }} ·',
      '          <a :href="enroll.source_url" target="_blank" rel="noopener" @click.stop>粉笔职位库</a>',
      '        </div>',
      '      </template>',
      '      <div class="dt-line dim" v-else-if="enroll">{{ enroll.detail || "粉笔未收录该职位" }}</div>',
      '      <button type="button" class="btn small" v-if="!job.job_code" disabled>无职位代码，无法查</button>',
      '    </div>',
      '  </div>',
      '</div>'
    ].join("\n")
  };
})();
