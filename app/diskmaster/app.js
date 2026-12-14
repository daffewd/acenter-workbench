/* 系统大师 · Vue 3 前端
   约定：所有统计/聚合/格式化均由后端完成（bytes_fmt / pct / level 等），
   前端只渲染接口 JSON 与收集勾选交互。 */
(function () {
  "use strict";

  var api = function (path, options) {
    var opts = options || {};
    var cfg = { method: opts.method || "GET" };
    if (opts.body) {
      cfg.headers = { "Content-Type": "application/json" };
      cfg.body = JSON.stringify(opts.body);
    }
    return fetch(path, cfg).then(function (r) {
      return r.json().catch(function () { return { ok: false, error: "服务返回异常" }; });
    });
  };

  /* 侧栏导航图标：与媒体中心同款（SF Symbols 风格，统一 1.7 描边 + round 端点，图形收在 4~20 安全区） */
  var NAV_ATTRS = 'viewBox="0 0 24 24" fill="none" stroke-width="1.7" ' +
                  'stroke-linecap="round" stroke-linejoin="round"';
  var ICONS = {
    // 总览：square.grid.2x2 不等分变体
    overview: '<svg ' + NAV_ATTRS + '><rect x="4" y="4" width="7" height="7" rx="2.2"/><rect x="13" y="4" width="7" height="16" rx="2.2"/><rect x="4" y="13" width="7" height="7" rx="2.2"/></svg>',
    // 系统：显示器 + 仪表盘（内存 / CPU / 进程占用）
    system: '<svg ' + NAV_ATTRS + '><rect x="2.6" y="3.8" width="18.8" height="13.2" rx="3"/><path d="M8.6 20.4h6.8M12 17v3.4"/><path d="M7.9 12.4a4.1 4.1 0 0 1 8.2 0"/><path d="M12 12.4l2.3-2.7"/></svg>',
    // 占用：chart.pie
    categories: '<svg ' + NAV_ATTRS + '><path d="M12 3.6a8.4 8.4 0 1 0 8.4 8.4H12Z"/><path d="M15.2 3.9A8.4 8.4 0 0 1 20.1 8.8h-4.9Z"/></svg>',
    // 识别：magnifyingglass
    scan: '<svg ' + NAV_ATTRS + '><circle cx="10.8" cy="10.8" r="6.2"/><path d="m15.4 15.4 4 4"/></svg>',
    // 清理：trash
    clean: '<svg ' + NAV_ATTRS + '><path d="M4.6 7.4h14.8"/><path d="M9.4 7.4V5.6a1.2 1.2 0 0 1 1.2-1.2h2.8a1.2 1.2 0 0 1 1.2 1.2v1.8"/><path d="M6.6 7.4l.8 11a1.6 1.6 0 0 0 1.6 1.5h6a1.6 1.6 0 0 0 1.6-1.5l.8-11"/><path d="M10.4 11v5.2M13.6 11v5.2"/></svg>',
    // 设置：gearshape（八齿规整齿轮）
    settings: '<svg ' + NAV_ATTRS + '><circle cx="12" cy="12" r="3.1"/><path d="M12 3.6v2.2M12 18.2v2.2M20.4 12h-2.2M5.8 12H3.6M17.9 6.1l-1.6 1.6M7.7 16.3l-1.6 1.6M17.9 17.9l-1.6-1.6M7.7 7.7 6.1 6.1"/></svg>'
  };

  /* 每个页面的标题 / 副标题（副标题支持函数，拿得到实时数据） */
  var PAGES = {
    overview:   { label: "总览",      heading: "总览",
                  subtitle: function (vm) {
                    var t = vm.overview && vm.overview.totals;
                    return t ? ("已用 " + t.used_fmt + " · 可用 " + t.free_fmt + " · 可清理 " + (vm.overview.cleanable_fmt || "—"))
                             : "多盘符容量总览、健康评分与可用空间趋势";
                  } },
    system:     { label: "系统",      heading: "系统状态",
                  subtitle: function (vm) {
                    var s = vm.sysinfo;
                    if (!s) return "内存 / CPU / 进程占用，每 2 秒刷新一次";
                    return "内存 " + s.memory.pct + "% · CPU " + s.cpu.pct + "%（" + s.cpu.cores +
                           " 核）· 进程 " + s.process_count + " 个";
                  } },
    categories: { label: "占用",      heading: "空间占用",
                  subtitle: "按文件类型与目录下钻查看空间分布，点类别看该类最大文件" },
    scan:       { label: "识别",      heading: "智能识别",
                  subtitle: "扫描索引后识别垃圾文件、大文件、重复文件与久未访问内容" },
    clean:      { label: "清理",      heading: "安全清理",
                  subtitle: "可清理审计分 A/B/C 三档，默认移入回收站，清空后才真正释放空间" },
    settings:   { label: "设置",      heading: "设置",
                  subtitle: "扫描范围、识别阈值、清理方式与永不删除的白名单" }
  };

  var app = Vue.createApp({
    data: function () {
      return {
        tab: "overview",
        sidebarCollapsed: false,
        menus: Object.keys(PAGES).map(function (k) {
          return { key: k, label: PAGES[k].label, icon: ICONS[k] };
        }),
        // 总览
        overview: null, disks: [], allDisks: [], alerts: [],
        trendDays: 7, trend: null,
        // 系统指标（内存 / CPU / 进程占用）
        sysinfo: null, sysSort: "cpu", sysErr: "",
        // 占用
        categories: [], catPath: "", catTree: [], catSegs: [], catPrefixes: [],
        catItems: [], catItemsTitle: "",
        // 扫描
        scan: { running: false, stage: "idle", files_scanned: 0, dirs_scanned: 0, bytes_scanned_fmt: "0 B",
                skipped: 0, speed: 0, eta_sec: null, elapsed: 0 },
        scanSub: "garbage",
        // 识别
        garbage: { items: [], total: 0, total_fmt: "0 B" },
        garbageSel: {},            // 以路径为键，跨页保持勾选
        garbagePage: 1,
        garbagePageSize: 20,
        largePage: 1,
        largePageSize: 20,
        dupPage: 1,
        dupPageSize: 10,
        stalePage: 1,
        stalePageSize: 20,
        // 清理确认 / 进度弹窗
        cleanDlg: { open: false, stage: "confirm", items: 0, bytes_fmt: "0 B",
                    blocked: 0, missing: 0, total: 0, processed: 0, done: 0,
                    failed: 0, freed_fmt: "0 B", current: "", pct: 0,
                    mode: "recycle", error: "", paths: [] },
        large: { items: [], min_size_fmt: "" },
        dup: { items: [], disabled: false, total_extra_fmt: "0 B" },
        stale: { items: [], stale_days: 180 },
        // 清理 + 审计
        cleanCats: [], preview: null, history: [],
        cleanMsg: "", cleaning: false,
        recycleBin: { items: 0, bytes: 0, bytes_fmt: "" },
        audit: null, auditLoading: false, auditAt: "", auditElapsed: 0,
        auditProg: { running: false, stage: "", pct: 0, processed: 0, total: 0, current: "" },
        auditOpen: { safe: true, confirm: false, info: false },
        // 每日自动清理 A 档
        autoClean: null,
        hourOptions: (function () { var a = []; for (var i = 0; i < 24; i++) a.push(i); return a; })(),
        // 设置（与后端 DEFAULT_CONFIG 对齐，避免 loadSettings 完成前模板求值报错）
        cfg: { drives: [], large_min_mb: 500, stale_days: 180, dup_enabled: true,
               delete_mode: "recycle", warn_pct: 70, alert_pct: 85, alert_enabled: true },
        protect: [], protectInput: "", setMsg: "",
        hasIndex: false,
        _alertSent: false,
        _timer: null,
        _sysTimer: null
      };
    },

    computed: {
      pageHeading: function () { return PAGES[this.tab] ? PAGES[this.tab].heading : ""; },
      pageSubtitle: function () {
        var p = PAGES[this.tab];
        if (!p) return "";
        return typeof p.subtitle === "function" ? p.subtitle(this) : p.subtitle;
      },
      garbageSelCount: function () {
        var sel = this.garbageSel, n = 0;
        for (var k in sel) { if (sel[k]) n++; }
        return n;
      },
      garbagePages: function () {
        return Math.max(1, Math.ceil(this.garbage.items.length / this.garbagePageSize));
      },
      garbagePageItems: function () {
        var start = (this.garbagePage - 1) * this.garbagePageSize;
        return this.garbage.items.slice(start, start + this.garbagePageSize);
      },
      pageAllSel: function () {
        var sel = this.garbageSel;
        return this.garbagePageItems.length > 0 &&
               this.garbagePageItems.every(function (it) { return !!sel[it.path]; });
      },
      // 大文件 / 重复文件 / 久未访问：统一分页（列表可能上百条，整页铺开太长）
      largePages: function () {
        return Math.max(1, Math.ceil(this.large.items.length / this.largePageSize));
      },
      largePageItems: function () {
        var s = (this.largePage - 1) * this.largePageSize;
        return this.large.items.slice(s, s + this.largePageSize);
      },
      dupPages: function () {
        return Math.max(1, Math.ceil(this.dup.items.length / this.dupPageSize));
      },
      dupPageItems: function () {
        var s = (this.dupPage - 1) * this.dupPageSize;
        return this.dup.items.slice(s, s + this.dupPageSize);
      },
      stalePages: function () {
        return Math.max(1, Math.ceil(this.stale.items.length / this.stalePageSize));
      },
      stalePageItems: function () {
        var s = (this.stalePage - 1) * this.stalePageSize;
        return this.stale.items.slice(s, s + this.stalePageSize);
      },
      garbageSelectedPaths: function () {
        var sel = this.garbageSel;
        return this.garbage.items.filter(function (it) { return !!sel[it.path]; })
                                 .map(function (it) { return it.path; });
      },
      trendHasData: function () {
        return !!(this.trend && Object.keys(this.trend).length);
      },
      auditProgLabel: function () {
        var m = { discover: "发现缓存 / 日志 / 更新残留",
                  measure: "正在测量各项体积",
                  census: "实测用户目录大项",
                  done: "完成", error: "失败" };
        return m[this.auditProg.stage] || "准备中";
      },
      // 进程列表：后端已按 CPU / 内存各排好序，这里只按当前排序口径取一份
      sysProcs: function () {
        var s = this.sysinfo;
        if (!s) return [];
        return this.sysSort === "mem" ? (s.mem_processes || []) : (s.processes || []);
      },
      // 占用条按「当前列表里的最大值」等比缩放 —— 绝对占比只有 2~4%，画出来看不见
      sysMaxCpu: function () {
        var ps = (this.sysinfo && this.sysinfo.processes) || [];
        var m = 0;
        ps.forEach(function (p) { if ((p.cpu_pct || 0) > m) m = p.cpu_pct; });
        return m || 1;
      },
      sysMaxMem: function () {
        var ps = (this.sysinfo && this.sysinfo.mem_processes) || [];
        var m = 0;
        ps.forEach(function (p) { if ((p.mem_pct || 0) > m) m = p.mem_pct; });
        return m || 1;
      },
      memLevel: function () {
        var p = (this.sysinfo && this.sysinfo.memory && this.sysinfo.memory.pct) || 0;
        return p >= 90 ? "danger" : (p >= 75 ? "warn" : "ok");
      },
      cpuLevel: function () {
        var p = (this.sysinfo && this.sysinfo.cpu && this.sysinfo.cpu.pct) || 0;
        return p >= 85 ? "danger" : (p >= 60 ? "warn" : "ok");
      }
    },

    methods: {
      // ---------------------------------------------------------- 通用
      // 切换页面（侧栏点击）：顺带触发该页的懒加载，等价于原来底部标签栏里的内联调用
      setTab: function (key) {
        if (this.tab === key) return;
        this.tab = key;
        if (key === "categories") this.loadCategories();
        else if (key === "clean") this.loadClean();
        else if (key === "settings") this.loadSettings();
        else if (key === "system") this.loadSystem();
        else if (key === "overview") { this.loadOverview(); this.loadDisks(); }
        if (key === "overview") this.$nextTick(this.renderTrend.bind(this));
      },
      atimeFmt: function (t) { return t ? new Date(t * 1000).toLocaleDateString() : "-"; },
      toast: function (msg) { this.cleanMsg = msg; setTimeout(function () { this.cleanMsg = ""; }.bind(this), 3000); },

      // 勾选以路径为键：分页切换后仍然保留
      toggleOne: function (path) {
        this.garbageSel[path] = !this.garbageSel[path];
      },
      togglePageAll: function () {
        var target = !this.pageAllSel;
        var self = this;
        this.garbagePageItems.forEach(function (it) { self.garbageSel[it.path] = target; });
      },
      selectAllEverywhere: function () {
        var self = this;
        this.garbage.items.forEach(function (it) { self.garbageSel[it.path] = true; });
      },
      clearAllSel: function () {
        this.garbageSel = {};
      },
      gotoGarbagePage: function (n) {
        var p = Math.min(Math.max(1, n), this.garbagePages);
        if (p === this.garbagePage) return;
        this.garbagePage = p;
        var el = document.querySelector(".content");
        if (el) el.scrollTop = 0;
      },
      // 通用翻页：key 取 large / dup / stale
      gotoPage: function (key, n) {
        var pages = this[key + "Pages"];
        var p = Math.min(Math.max(1, n), pages);
        if (p === this[key + "Page"]) return;
        this[key + "Page"] = p;
        var el = document.querySelector(".content");
        if (el) el.scrollTop = 0;
      },

      // ---------------------------------------------------------- 总览
      loadOverview: function () {
        var self = this;
        return api("/api/overview").then(function (d) {
          if (!d.ok) return;
          self.overview = d;
          self.hasIndex = d.index && d.index.files > 0;
          self.alerts = d.alerts || [];
          if (self.alerts.length && d.alert_enabled && !self._alertSent) {
            self._alertSent = true;
            var msg = self.alerts.map(function (a) {
              return a.drive + " 使用率 " + a.usage_pct + "%（剩余 " + a.free_fmt + "）";
            }).join("；");
            try { parent.postMessage({ type: "workbench:toast", icon: "💾",
                                       title: "磁盘空间告警", msg: msg }, "*"); } catch (e) {}
          }
          if (self.tab === "overview") self.renderTrend();
        });
      },
      // ---------------------------------------------------------- 系统指标
      // 内存 / CPU / 进程占用：后端 1s 采一次，这里读快照（接口秒回）
      loadSystem: function () {
        var self = this;
        return api("/api/system?top=15").then(function (d) {
          if (d.ok) {
            self.sysinfo = d;
            self.sysErr = "";
          } else if (!self.sysinfo) {
            self.sysErr = d.error || "系统指标暂不可用";
          }
        }).catch(function () {
          if (!self.sysinfo) self.sysErr = "系统指标读取失败，请确认服务正在运行";
        });
      },
      // 进程占用条宽度（相对当前列表最大值，不是绝对占比）
      sysBarPct: function (p) {
        if (this.sysSort === "mem") {
          return Math.min(100, ((p.mem_pct || 0) / this.sysMaxMem) * 100);
        }
        return Math.min(100, ((p.cpu_pct || 0) / this.sysMaxCpu) * 100);
      },
      loadDisks: function () {
        var self = this;
        return api("/api/disks").then(function (d) {
          if (!d.ok) return;
          self.disks = d.drives;
          self.allDisks = d.drives;
        });
      },
      loadTrend: function () {
        var self = this;
        return api("/api/history?days=" + self.trendDays).then(function (d) {
          if (d.ok) {
            self.trend = d.series;
            // 等 v-show 切换后容器有尺寸再渲染
            self.$nextTick(function () { self.renderTrend(); });
          }
        });
      },
      setTrendDays: function (n) {
        this.trendDays = n; this.loadTrend();
      },
      renderTrend: function () {
        if (typeof echarts === "undefined") return;
        // 无数据：销毁旧图，留给 v-show 的空状态占位
        if (!this.trendHasData) {
          if (this._chart) { this._chart.dispose(); this._chart = null; }
          return;
        }
        var el = document.getElementById("trend-chart");
        if (!el) return;
        var self = this;
        if (this._chart) this._chart.dispose();
        var chart = echarts.init(el);
        this._chart = chart;
        var series = Object.keys(this.trend).map(function (k) {
          return {
            name: k,
            type: "line",
            smooth: true,
            symbol: "circle",
            symbolSize: 5,
            data: self.trend[k].map(function (p) {
              // 日期格式化 YYYY-MM-DD → MM-DD
              var d = (p.date || "").slice(5);
              return [d, +(p.free / 1073741824).toFixed(2)];
            })
          };
        });
        chart.setOption({
          backgroundColor: "transparent",
          tooltip: { trigger: "axis", confine: true,
                     backgroundColor: "rgba(255,255,255,0.96)",
                     textStyle: { color: "#1A1B1C", fontSize: 12 } },
          legend: { data: Object.keys(this.trend), bottom: 0, textStyle: { color: "#6B7280", fontSize: 11 } },
          grid: { left: 42, right: 14, top: 16, bottom: 34, containLabel: false },
          xAxis: { type: "category", boundaryGap: false,
                   axisLabel: { color: "#6B7280", fontSize: 10, hideOverlap: true } },
          yAxis: { type: "value", name: "可用 GB",
                   axisLabel: { color: "#6B7280", fontSize: 10 } },
          series: series
        });
      },

      // ---------------------------------------------------------- 占用
      loadCategories: function () {
        var self = this;
        var q = this.catPath ? "?path=" + encodeURIComponent(this.catPath) : "";
        return api("/api/categories" + q).then(function (d) {
          if (!d.ok) return;
          self.categories = d.categories;
          self.catTree = d.tree || [];
          if (self.catPath) {
            var rel = self.catPath.replace(/\\+$/, "").split("\\");
            self.catSegs = rel;
            self.catPrefixes = rel.map(function (_, i) {
              return rel.slice(0, i + 1).join("\\") + "\\";
            });
          } else {
            self.catSegs = []; self.catPrefixes = [];
          }
        });
      },
      enterDir: function (path) {
        this.catPath = path;
        this.catItems = [];           // 切换目录时收起上一个类别的明细
        this.loadCategories();
      },
      drillIn: function (category) {
        var self = this;
        api("/api/categories?cat=" + encodeURIComponent(category)).then(function (d) {
          if (!d.ok || !d.items || !d.items.length) { self.toast("该类别暂无明细"); return; }
          self.catItems = d.items;
          self.catItemsTitle = d.category;
        });
      },
      clearCatItems: function () { this.catItems = []; },

      // ---------------------------------------------------------- 扫描
      startScan: function (mode) {
        var self = this;
        api("/api/scan/start", { method: "POST", body: { mode: mode } }).then(function (d) {
          if (!d.ok) { self.toast(d.error || "启动失败"); return; }
          self.pollScan();
        });
      },
      cancelScan: function () {
        api("/api/scan/cancel", { method: "POST" });
      },
      pollScan: function () {
        var self = this;
        var tick = function () {
          api("/api/scan/status").then(function (d) {
            if (!d.ok) return;
            self.scan = d.scan;
            if (d.scan.running) { setTimeout(tick, 1000); }
            else {
              // 扫描完成：刷新总览 + 当前所在的识别子页数据
              self.loadOverview();
              self.refreshScanSub();
            }
          });
        };
        tick();
      },
      refreshScanSub: function () {
        if (this.scanSub === "garbage") this.loadGarbage();
        else if (this.scanSub === "large") this.loadLarge();
        else if (this.scanSub === "dup") this.loadDup();
        else if (this.scanSub === "stale") this.loadStale();
      },

      // ---------------------------------------------------------- 识别
      loadGarbage: function () {
        var self = this;
        return api("/api/garbage?limit=1000").then(function (d) {
          if (!d.ok) return;
          self.garbage = d;
          self.garbageSel = {};
          var pages = Math.max(1, Math.ceil(d.items.length / self.garbagePageSize));
          if (self.garbagePage > pages) self.garbagePage = pages;
        });
      },
      loadLarge: function () {
        var self = this;
        return api("/api/large-files?limit=100").then(function (d) {
          if (d.ok) { self.large = d; self.largePage = 1; }
        });
      },
      loadDup: function () {
        var self = this;
        return api("/api/duplicates?limit=100").then(function (d) {
          if (d.ok) { self.dup = d; self.dupPage = 1; }
        });
      },
      loadStale: function () {
        var self = this;
        return api("/api/stale?limit=200").then(function (d) {
          if (d.ok) { self.stale = d; self.stalePage = 1; }
        });
      },

      // ---------------------------------------------------------- 清理
      previewClean: function (paths, title) {
        var self = this;
        if (!paths.length) return;
        api("/api/clean/preview", { method: "POST", body: { items: paths } }).then(function (d) {
          if (!d.ok) { self.toast(d.error || "预览失败"); return; }
          d.title = title;
          d.paths = paths;
          self.preview = d;
        });
      },

      // ---------------------------------------------------------- 垃圾文件：确认 + 进度
      previewGarbage: function () {
        var self = this;
        var paths = this.garbageSelectedPaths;
        if (!paths.length) { self.toast("请先勾选要清理的项"); return; }
        api("/api/clean/preview", { method: "POST", body: { items: paths } }).then(function (d) {
          if (!d.ok) { self.toast(d.error || "预览失败"); return; }
          self.cleanDlg = {
            open: true, stage: "confirm",
            items: d.items, bytes_fmt: d.bytes_fmt,
            blocked: (d.blocked || []).length, missing: (d.missing || []).length,
            total: d.items, processed: 0, done: 0, failed: 0,
            freed_fmt: "0 B", current: "", pct: 0,
            mode: self.cfg.delete_mode || "recycle", error: "",
            paths: paths
          };
        });
      },
      runCleanJob: function (mode) {
        var self = this;
        var dlg = this.cleanDlg;
        if (!dlg.open || !dlg.paths.length) return;
        if (mode === "delete" &&
            !window.confirm("彻底删除将永久删除 " + dlg.items + " 项（" + dlg.bytes_fmt +
                            "），不会进入回收站，无法恢复。确定继续？")) return;
        dlg.stage = "progress";
        dlg.mode = mode;
        dlg.pct = 0; dlg.processed = 0; dlg.done = 0; dlg.failed = 0;
        dlg.current = ""; dlg.error = "";
        this.cleaning = true;
        api("/api/clean/execute", { method: "POST",
            body: { items: dlg.paths, mode: mode, category: "垃圾文件", job: true } }).then(function (d) {
          if (!d.ok) {
            self.cleaning = false;
            dlg.stage = "error"; dlg.error = d.error || "清理启动失败";
            return;
          }
          self.pollCleanJob();
        });
      },
      pollCleanJob: function () {
        var self = this;
        var dlg = this.cleanDlg;
        var tick = function () {
          api("/api/clean/job").then(function (d) {
            if (!d.ok || !d.job) { setTimeout(tick, 600); return; }
            var j = d.job;
            dlg.total = j.total || dlg.total;
            dlg.processed = j.processed || 0;
            dlg.done = j.done || 0;
            dlg.failed = j.failed || 0;
            dlg.pct = j.pct || 0;
            dlg.current = j.current || "";
            dlg.freed_fmt = j.freed_fmt || "0 B";
            if (j.stage === "error") {
              dlg.stage = "error"; dlg.error = j.error || "清理失败";
              self.cleaning = false; return;
            }
            if (j.running) { setTimeout(tick, 400); return; }
            dlg.pct = 100; dlg.stage = "done";
            self.cleaning = false;
            self.loadOverview(); self.loadGarbage(); self.loadClean();
          });
        };
        setTimeout(tick, 300);
      },
      closeCleanDlg: function () {
        this.cleanDlg.open = false;
        this.cleanDlg.paths = [];
      },
      toggleTier: function (k) { this.auditOpen[k] = !this.auditOpen[k]; },
      loadAudit: function (refresh) {
        var self = this;
        self.auditLoading = true;
        self.auditProg = { running: true, stage: "discover", pct: 0,
                           processed: 0, total: 0, current: "" };
        return api("/api/audit/start", { method: "POST", body: { refresh: !!refresh } }).then(function (d) {
          if (!d.ok) { self.auditLoading = false; return; }
          if (!d.async) {
            self.auditLoading = false;
            if (d.result) self.applyAudit(d.result);
            return;
          }
          self.pollAudit();
        });
      },
      pollAudit: function () {
        var self = this;
        var tick = function () {
          api("/api/audit/progress").then(function (d) {
            if (d.ok) {
              self.auditProg = { running: !!d.running, stage: d.stage, pct: d.pct || 0,
                                 processed: d.processed || 0, total: d.total || 0,
                                 current: d.current || "" };
            }
            if (d.ok && d.running) { setTimeout(tick, 400); return; }
            self.auditLoading = false;
            if (d.stage === "error") { self.toast(d.error || "检测失败"); return; }
            if (d.result) self.applyAudit(d.result);
          });
        };
        tick();
      },
      applyAudit: function (d) {
        this.audit = d;
        this.auditAt = d.scanned_at;
        this.auditElapsed = d.elapsed;
      },
      previewAuditTier: function (tier, itemId) {
        var self = this;
        api("/api/audit/preview", { method: "POST", body: { tier: tier, item_id: itemId || null } }).then(function (d) {
          if (!d.ok) { self.toast(d.error || "预览失败"); return; }
          d.title = (tier === "safe" ? "审计·A档 零风险" : "审计·B档 需确认") + (itemId ? "·单项" : "");
          d.audit = true; d.tier = tier; d.item_id = itemId || null;
          self.preview = d;
        });
      },
      previewCategory: function (c) {
        var self = this;
        api("/api/categories?cat=" + encodeURIComponent(c.category)).then(function (d) {
          if (!d.ok || !d.items || !d.items.length) { self.toast("该分类暂无明细"); return; }
          self.previewClean(d.items.map(function (x) { return x.path; }), c.label);
        });
      },
      executeClean: function (mode) {
        var self = this;
        if (!this.preview) return;
        mode = mode || this.cfg.delete_mode || "recycle";
        // 彻底删除不可恢复，执行前二次确认
        if (mode === "delete") {
          var cnt = this.preview.items || (this.preview.paths || []).length;
          if (!window.confirm("彻底删除将永久删除 " + cnt + " 项（" + (this.preview.bytes_fmt || "") +
                              "），不会进入回收站，无法恢复。确定继续？")) return;
        }
        this.cleaning = true;
        var isAudit = !!this.preview.audit;
        var url = isAudit ? "/api/audit/execute" : "/api/clean/execute";
        var body = isAudit
          ? { tier: this.preview.tier, item_id: this.preview.item_id, mode: mode }
          : { items: this.preview.paths || [], mode: mode, category: this.preview.title };
        api(url, { method: "POST", body: body }).then(function (d) {
          self.cleaning = false;
          if (!d.ok) { self.toast(d.error || "清理失败"); return; }
          var tail = d.failed.length ? "；失败 " + d.failed.length + " 项（已跳过）" : "";
          if ((d.mode || mode) === "recycle") {
            self.toast("已将 " + d.freed_items + " 项（" + (d.freed_bytes_fmt || "") +
                       "）移入回收站，清空回收站后才会真正释放空间" + tail);
          } else {
            self.toast("已清理 " + d.freed_items + " 项，释放 " + (d.freed_bytes_fmt || "") + tail);
          }
          self.preview = null;
          self.loadOverview(); self.loadClean();
        });
      },
      emptyBin: function () {
        var self = this;
        var b = this.recycleBin;
        if (!b.items) { self.toast("回收站已是空的"); return; }
        if (!window.confirm("清空回收站将永久删除其中 " + b.items + " 项（" + b.bytes_fmt +
                            "），无法恢复。确定继续？")) return;
        api("/api/recycle/empty", { method: "POST" }).then(function (d) {
          if (!d.ok) { self.toast(d.error || "清空失败"); return; }
          self.toast("已清空回收站，释放 " + (d.freed_bytes_fmt || "0 B"));
          self.loadClean();
        });
      },
      // ---------------------------------------------------------- 每日自动清理 A 档
      pad2: function (n) { return (n < 10 ? "0" : "") + n; },
      loadAutoClean: function () {
        var self = this;
        return api("/api/auto-clean").then(function (d) {
          if (d.ok) self.autoClean = d;
        });
      },
      saveAutoClean: function (patch) {
        var self = this;
        var body = patch || { hour: this.autoClean.hour, mode: this.autoClean.mode };
        api("/api/auto-clean", { method: "POST", body: body }).then(function (d) {
          if (!d.ok) { self.toast(d.error || "保存失败"); return; }
          self.autoClean = d;
          self.toast(d.enabled ? "已开启每日自动清理 A 档" : "已关闭每日自动清理");
        });
      },
      runAutoCleanNow: function () {
        var self = this;
        var mode = this.autoClean.mode === "delete" ? "彻底删除" : "移入回收站";
        if (!window.confirm("立即执行一次 A 档自动清理（" + mode + "）？")) return;
        api("/api/auto-clean/run", { method: "POST", body: {} }).then(function (d) {
          if (!d.ok) { self.toast(d.error || "启动失败"); return; }
          self.toast("已开始自动清理 A 档");
          self.pollAutoClean();
        });
      },
      pollAutoClean: function () {
        var self = this;
        var tick = function () {
          api("/api/auto-clean").then(function (d) {
            if (!d.ok) return;
            self.autoClean = d;
            if (d.running) { setTimeout(tick, 800); return; }
            self.toast(d.error ? ("自动清理失败：" + d.error)
                               : ("自动清理完成，释放 " + ((d.last_result && d.last_result.freed_fmt) || "0 B")));
            self.loadOverview(); self.loadClean();
          });
        };
        setTimeout(tick, 800);
      },
      loadClean: function () {
        var self = this;
        // 接口互不依赖，并行拉取
        Promise.all([
          api("/api/overview").then(function (d) {
            if (d.ok) self.hasIndex = d.index && d.index.files > 0;
          }),
          api("/api/categories").then(function (d) {
            if (d.ok) self.cleanCats = d.categories.filter(function (c) { return c.cleanable; });
          }),
          api("/api/clean/history").then(function (d) {
            if (d.ok) self.history = d.items;
          }),
          api("/api/recycle").then(function (d) {
            if (d.ok) self.recycleBin = d;
          }),
          self.loadAudit(false),
          self.loadAutoClean()
        ]);
      },

      // ---------------------------------------------------------- 设置
      loadSettings: function () {
        var self = this;
        Promise.all([
          api("/api/rules").then(function (d) {
            if (d.ok) {
              self.cfg = JSON.parse(JSON.stringify(d.config));
              self.cfg.drives = d.config.drives || ["C:"];
            }
          }),
          api("/api/protect").then(function (d) {
            if (d.ok) self.protect = d.protect || [];
          })
        ]);
      },
      toggleDrive: function (root) {
        var self = this;
        var norm = function (x) { return String(x || "").replace(/[\\/]+$/, "").replace(/:$/, ""); };
        var key = norm(root);
        var i = -1;
        for (var k = 0; k < this.cfg.drives.length; k++) {
          if (norm(this.cfg.drives[k]) === key) { i = k; break; }
        }
        if (i >= 0) this.cfg.drives.splice(i, 1);
        else this.cfg.drives.push(key + ":");
      },
      // 后端 config.drives 存 "C:"，/api/disks 的 root 是 "C:\\" —— 两处格式不同，
      // 直接 indexOf 永远不命中（表现为设置页扫描范围开关全是关的）。归一后比较。
      inDrives: function (root) {
        var norm = function (x) { return String(x || "").replace(/[\\/]+$/, "").replace(/:$/, ""); };
        var key = norm(root);
        return this.cfg.drives.some(function (x) { return norm(x) === key; });
      },
      saveSettings: function () {
        var self = this;
        var body = {
          drives: this.cfg.drives,
          large_min_mb: this.cfg.large_min_mb,
          stale_days: this.cfg.stale_days,
          dup_enabled: this.cfg.dup_enabled,
          delete_mode: this.cfg.delete_mode,
          warn_pct: this.cfg.warn_pct,
          alert_pct: this.cfg.alert_pct,
          alert_enabled: this.cfg.alert_enabled
        };
        api("/api/rules", { method: "POST", body: body }).then(function (d) {
          self.setMsg = d.ok ? "设置已保存" : (d.error || "保存失败");
          setTimeout(function () { self.setMsg = ""; }, 2000);
        });
      },
      addProtect: function () {
        var self = this;
        var p = this.protectInput.trim();
        if (!p) return;
        api("/api/protect/add", { method: "POST", body: { path: p } }).then(function (d) {
          if (d.ok) { self.protect = d.protect; self.protectInput = ""; }
          else self.setMsg = d.error || "添加失败";
        });
      },
      removeProtect: function (p) {
        var self = this;
        api("/api/protect/remove", { method: "POST", body: { path: p } }).then(function (d) {
          if (d.ok) self.protect = d.protect;
        });
      }
    },

    mounted: function () {
      var self = this;
      // 初始数据并行拉取（无依赖关系的接口一起发）
      Promise.all([
        this.loadOverview(),
        this.loadDisks(),
        this.loadTrend(),
        this.loadSettings(),
        this.loadGarbage(),
        this.loadAudit(),
        this.loadAutoClean(),
        this.loadSystem()
      ]);
      this._timer = setInterval(function () {
        // 仅在可见的总览页轮询；其余 tab 静态，避免空跑
        if (self.tab === "overview") {
          Promise.all([self.loadOverview(), self.loadDisks()]);
        }
      }, 10000);
      // 系统页 2s 一刷：占用率是活数字，刷新慢了就没有「监控」的意义
      this._sysTimer = setInterval(function () {
        if (self.tab === "system" || self.tab === "overview") self.loadSystem();
      }, 2000);
      // 尺寸变化时重绘趋势图
      window.addEventListener("resize", function () {
        if (self._chart) self._chart.resize();
      });
    },
    beforeUnmount: function () {
      if (this._timer) clearInterval(this._timer);
      if (this._sysTimer) clearInterval(this._sysTimer);
      if (this._chart) { this._chart.dispose(); this._chart = null; }
    }
  });

  app.mount("#app");
})();
