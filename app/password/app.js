/* 密码生成器 · Vue 3 前端
   API: /api/info /api/generate /api/encrypt /api/decrypt /api/history */
(function () {
  "use strict";

  // 线条图标：与金融看板侧栏 / 页内 tab 同一套 SVG 语言
  var ICON_LOCK =
    '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.7" stroke-linecap="round" stroke-linejoin="round">' +
    '<rect x="4.6" y="10.2" width="14.8" height="9.4" rx="2.4"/>' +
    '<path d="M8.2 10.2V7.9a3.8 3.8 0 0 1 7.6 0v2.3"/>' +
    '<circle cx="12" cy="14.4" r="1.36"/><path d="M12 15.9v1.5"/></svg>';
  var ICON_UNLOCK =
    '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.7" stroke-linecap="round" stroke-linejoin="round">' +
    '<rect x="4.6" y="10.2" width="14.8" height="9.4" rx="2.4"/>' +
    '<path d="M8.2 10.2V7.9a3.8 3.8 0 0 1 7.3-1.3"/>' +
    '<circle cx="12" cy="14.4" r="1.36"/><path d="M12 15.9v1.5"/></svg>';
  var ICON_HISTORY =
    '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.7" stroke-linecap="round" stroke-linejoin="round">' +
    '<circle cx="12" cy="12.2" r="7.5"/><path d="M12 8.2v4.3l2.9 1.7"/></svg>';
  var ICON_VAULT =
    '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.7" stroke-linecap="round" stroke-linejoin="round">' +
    '<rect x="4.4" y="4.2" width="15.2" height="15.6" rx="3"/>' +
    '<path d="M8.3 8.6h7.4M8.3 12h4.8"/><circle cx="16" cy="15.6" r="1.25"/>' +
    '<path d="M16 16.9v1.1"/></svg>';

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

  Vue.createApp({
    data: function () {
      return {
        tab: "gen",
        tabs: [
          { k: "gen", label: "生成", icon: ICON_LOCK },
          { k: "vault", label: "密码本", icon: ICON_VAULT },
          { k: "dec", label: "解密", icon: ICON_UNLOCK },
          { k: "his", label: "历史", icon: ICON_HISTORY }
        ],
        info: {},

        // 生成
        key: "",
        showKey: false,
        digits: 4,
        count: 1,
        label: "",
        savePlain: true,
        digitOpts: [4, 6, 8],
        countOpts: [1, 3, 5],
        results: [],
        revealed: {},
        busy: false,

        // 解密
        cipherIn: "",
        decLabel: "",
        decPlain: null,
        decRevealed: false,

        // 历史
        items: [],
        total: 0,

        // 密码本
        vaultItems: [],
        vaultTotal: 0,
        vScene: "",
        vPin: "",
        vShowPin: false,
        vBusy: false,

        // 查看原值前置：行测验证（资料分析 4 组 + 数量关系 15 题，30 分钟全对放行）
        exam: null,
        examTarget: null,
        examAnswers: {},
        examLeft: 0,
        examLoading: false,
        examSubmitting: false,
        examResult: null,

        // 查看授权（二次验证码由手机工作台展示）
        revealFor: null,
        revealRid: "",
        revealCode: "",
        revealTtl: 0,
        revealBusy: false,
        revealErr: "",
        revealedId: 0,
        revealedPlain: "",

        toastMsg: ""
      };
    },

    computed: {
      pageTitle: function () {
        return { gen: "生成", vault: "密码本", dec: "解密", his: "历史" }[this.tab] || "生成";
      },
      pageSubtitle: function () {
        return {
          gen: "生成随机数字码并用固定密钥 AES-256-GCM 加密 · 密钥永不下盘",
          vault: "保存 4/6 位数字密码与使用场景 · 查看原值需先通过 30 分钟行测验证",
          dec: "粘贴 base64 密文与固定密钥，还原原始内容",
          his: "历史仅记录在本机，生成或解密后自动留痕"
        }[this.tab] || "";
      },
      keyLen: function () { return (this.key || "").length; },
      keyPct: function () { return Math.min(100, Math.round(this.keyLen / 24 * 100)); },
      keyLevel: function () {
        if (this.keyLen >= 20) return 3;
        if (this.keyLen >= 12) return 2;
        return 1;
      },
      keyHint: function () {
        return { 1: "偏弱，建议加长", 2: "中等", 3: "良好" }[this.keyLevel];
      },
      digitsLabel: function () {
        return this.results.length && this.results[0].plain
          ? this.results[0].plain.length + " 位数字" : "";
      },
      examTotal: function () { return (this.exam && this.exam.total) || 0; },
      answeredCount: function () {
        var n = 0;
        for (var k in this.examAnswers) {
          if (this.examAnswers[k]) n++;
        }
        return n;
      },
      examPct: function () {
        return this.examTotal ? Math.round(this.answeredCount / this.examTotal * 100) : 0;
      },
      examTimeText: function () {
        var s = Math.max(0, this.examLeft || 0);
        var m = Math.floor(s / 60);
        var r = s % 60;
        return (m < 10 ? "0" : "") + m + ":" + (r < 10 ? "0" : "") + r;
      },
      examWrongMap: function () {
        var map = {};
        var list = (this.examResult && this.examResult.wrong) || [];
        list.forEach(function (w) { map[w.qid] = w; });
        return map;
      }
    },

    methods: {
      switchTab: function (k) {
        this.cancelReveal();          // 切页就把未完成的查看请求与已展开的明文一起收起
        this.tab = k;
        if (k === "his") this.loadHistory();
        if (k === "vault") this.loadVault();
      },

      toast: function (msg) {
        var self = this;
        this.toastMsg = msg;
        clearTimeout(this._t);
        this._t = setTimeout(function () { self.toastMsg = ""; }, 1800);
      },

      copy: function (text, what) {
        var self = this;
        var done = function () { self.toast((what || "内容") + "已复制"); };
        if (navigator.clipboard && navigator.clipboard.writeText) {
          navigator.clipboard.writeText(text).then(done, function () { self._copyFallback(text, done); });
        } else {
          this._copyFallback(text, done);
        }
      },

      _copyFallback: function (text, done) {
        var ta = document.createElement("textarea");
        ta.value = text;
        ta.style.position = "fixed";
        ta.style.opacity = "0";
        document.body.appendChild(ta);
        ta.select();
        try { document.execCommand("copy"); done(); } catch (e) { /* 忽略 */ }
        document.body.removeChild(ta);
      },

      copyAll: function () {
        this.copy(this.results.map(function (r) { return r.cipher; }).join("\n"), "全部密文");
      },

      toggleReveal: function (i) {
        this.revealed = Object.assign({}, this.revealed);
        this.revealed[i] = !this.revealed[i];
      },

      // ---------------------------------------------------- 生成
      doGenerate: function () {
        if (!this.key) { this.toast("请先填写密钥"); return; }
        if (this.busy) return;
        var self = this;
        this.busy = true;
        api("/api/generate", {
          method: "POST",
          body: {
            key: this.key, digits: this.digits, count: this.count,
            label: this.label, save_plain: this.savePlain
          }
        }).then(function (r) {
          if (!r.ok) { self.toast(r.error || "生成失败"); return; }
          self.results = r.items;
          // 刚生成的内容默认可见（用户正要用），点一下可重新遮蔽
          var rev = {};
          r.items.forEach(function (_, i) { rev[i] = true; });
          self.revealed = rev;
          self.toast("已生成 " + r.count + " 条");
        }).catch(function () {
          self.toast("网络异常");
        }).then(function () { self.busy = false; });
      },

      // ---------------------------------------------------- 解密
      doDecrypt: function () {
        if (!this.key) { this.toast("请先填写密钥"); return; }
        if (!this.cipherIn.trim()) { this.toast("请粘贴密文"); return; }
        if (this.busy) return;
        var self = this;
        this.busy = true;
        this.decPlain = null;
        this.decRevealed = false;
        api("/api/decrypt", {
          method: "POST",
          body: { key: this.key, cipher: this.cipherIn, label: this.decLabel }
        }).then(function (r) {
          if (!r.ok) { self.toast(r.error || "解密失败"); return; }
          self.decPlain = r.plain;
          self.decRevealed = true;
          self.toast("解密成功");
        }).catch(function () {
          self.toast("网络异常");
        }).then(function () { self.busy = false; });
      },

      // ---------------------------------------------------- 历史
      loadHistory: function () {
        var self = this;
        api("/api/history?limit=200").then(function (r) {
          if (!r.ok) return;
          self.items = r.items;
          self.total = r.total;
        });
      },

      delItem: function (it) {
        var self = this;
        api("/api/history/" + it.id, { method: "DELETE" }).then(function () {
          self.loadHistory();
          self.toast("已删除");
        });
      },

      clearAll: function () {
        if (!window.confirm("确定清空全部历史记录？此操作不可恢复。")) return;
        var self = this;
        api("/api/history/clear", { method: "POST" }).then(function () {
          self.loadHistory();
          self.toast("已清空");
        });
      },

      // ---------------------------------------------------- 密码本
      loadVault: function () {
        var self = this;
        api("/api/vault").then(function (r) {
          if (!r.ok) { self.toast(r.error || "加载失败"); return; }
          self.vaultItems = r.items;
          self.vaultTotal = r.total;
        });
      },

      addVault: function () {
        var scene = (this.vScene || "").trim();
        var pin = (this.vPin || "").trim();
        if (!scene) { this.toast("请填写使用场景"); return; }
        if (!/^\d{4}$|^\d{6}$/.test(pin)) { this.toast("密码只能是 4 位或 6 位数字"); return; }
        if (this.vBusy) return;
        var self = this;
        this.vBusy = true;
        api("/api/vault", { method: "POST", body: { scene: scene, pin: pin } }).then(function (r) {
          if (!r.ok) { self.toast(r.error || "保存失败"); return; }
          self.vScene = "";
          self.vPin = "";
          self.vShowPin = false;
          self.toast("已加密保存");
          self.loadVault();
        }).catch(function () {
          self.toast("网络异常");
        }).then(function () { self.vBusy = false; });
      },

      deleteVault: function (it) {
        if (!window.confirm("确定删除「" + it.scene + "」这条密码记录？")) return;
        var self = this;
        api("/api/vault/" + it.id, { method: "DELETE" }).then(function (r) {
          if (!r.ok) { self.toast(r.error || "删除失败"); return; }
          if (self.revealedId === it.id) self.hideRevealed();
          if (self.revealFor && self.revealFor.id === it.id) self.cancelReveal();
          self.loadVault();
          self.toast("已删除");
        });
      },

      // ---------------------------------------------------- 行测验证（查看原值前置）
      beginExam: function (it) {
        if (!it || this.examSubmitting || this.examLoading) return;
        var self = this;
        this.examTarget = it;
        this.exam = null;
        this.examAnswers = {};
        this.examResult = null;
        this.examLoading = true;
        api("/api/vault/exam/start", { method: "POST", body: { id: it.id } }).then(function (r) {
          if (!r.ok) { self.toast(r.error || "题目加载失败"); return; }
          var n = 0;
          (r.sections || []).forEach(function (sec) {
            (sec.groups || []).forEach(function (g) {
              (g.questions || []).forEach(function (q) { n += 1; q._no = n; });
            });
          });
          self.exam = r;
          self.examLeft = r.duration || 1800;
          self.startExamTimer();
          self.$nextTick(function () {
            var el = self.$refs.examBody;
            if (el) el.scrollTop = 0;
          });
        }).catch(function () {
          self.toast("网络异常");
        }).then(function () {
          self.examLoading = false;
        });
      },

      startExamTimer: function () {
        var self = this;
        this.stopExamTimer();
        this._examTimer = setInterval(function () {
          self.examLeft = Math.max(0, self.examLeft - 1);
          if (self.examLeft <= 0) {
            self.stopExamTimer();
            if (self.exam && !self.examResult) self.submitExam(true);
          }
        }, 1000);
      },

      stopExamTimer: function () {
        if (this._examTimer) { clearInterval(this._examTimer); this._examTimer = null; }
      },

      chooseExam: function (qid, key) {
        if (!this.exam || this.examResult || this.examSubmitting) return;
        this.examAnswers[qid] = key;
      },

      examOptClass: function (q, key) {
        var yours = this.examAnswers[q.id];
        var w = this.examWrongMap[q.id];
        if (!this.examResult || !w) return yours === key ? "on" : "";
        if (key === w.answer) return "right";
        if (key === yours) return "wrong";
        return "";
      },

      submitExam: function (auto) {
        var self = this;
        if (!this.exam || this.examSubmitting || this.examResult) return;
        var missing = this.examTotal - this.answeredCount;
        if (!auto && missing > 0 &&
            !window.confirm("还有 " + missing + " 题未作答，未作答按错误计，确定交卷？")) return;
        this.examSubmitting = true;
        this.stopExamTimer();
        api("/api/vault/exam/submit", {
          method: "POST",
          body: { exam_id: this.exam.exam_id, answers: this.examAnswers }
        }).then(function (r) {
          if (!r.ok) {
            self.examResult = { passed: false, error: r.error || "交卷失败，请重新抽题" };
            return;
          }
          if (!r.passed) {
            self.examResult = {
              passed: false, correct: r.correct, total: r.total,
              wrong: r.wrong || [], detail: r.detail || "",
              recorded: r.recorded || 0, recordedWrong: r.recorded_wrong || 0
            };
            return;
          }
          // 全部答对：关闭验证卷，直接弹出手机端验证码输入框
          var item = self.examTarget;
          self.closeExam();
          self.revealFor = item;
          self.revealRid = (r.reveal || {}).rid || "";
          self.revealCode = "";
          self.revealErr = "";
          self.startRevealTimer((r.reveal || {}).ttl || 120);
          self.toast("行测验证通过，验证码已显示在手机工作台" +
            (r.recorded ? "（本次作答已记入答题记录）" : ""));
          self.$nextTick(function () {
            var el = document.getElementById("reveal-code-input");
            if (el) el.focus();
          });
        }).catch(function () {
          self.examResult = { passed: false, error: "网络异常，请重新抽题" };
        }).then(function () { self.examSubmitting = false; });
      },

      quitExam: function () {
        if (this.examResult) { this.closeExam(); return; }
        if (!window.confirm("退出后本次答题作废，需要重新抽题；确定退出？")) return;
        this.closeExam();
      },

      restartExam: function () {
        var it = this.examTarget;
        this.closeExam();
        if (it) this.beginExam(it);
      },

      closeExam: function () {
        this.stopExamTimer();
        this.exam = null;
        this.examTarget = null;
        this.examAnswers = {};
        this.examResult = null;
        this.examSubmitting = false;
      },

      // 题干/材料里的 ![图片](url) 转 <img>，其余 HTML 一律转义（题库来自公考助手）
      richText: function (s) {
        if (!s) return "";
        var esc = String(s)
          .replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;");
        esc = esc.replace(/!\[图片\]\(((?:https?:)?\/\/[^)\s]+|\/(?:bankimg|anno)\/[^)\s]+)\)/g,
          function (m, url) {
            var src = url.indexOf("//") === 0 ? "https:" + url : url;
            return '<img class="exam-img" src="' + src + '" alt="题目配图" ' +
              'referrerpolicy="no-referrer" loading="lazy">';
          });
        return esc.replace(/\[图片\]/g, '<span class="exam-img-missing">配图缺失</span>');
      },

      requestReveal: function (it, force) {
        if (!it) return;
        if (!force && this.revealFor && this.revealFor.id === it.id && this.revealTtl > 0) return;
        var self = this;
        api("/api/vault/reveal-request", { method: "POST", body: { id: it.id } }).then(function (r) {
          if (!r.ok) { self.toast(r.error || "获取验证码失败"); return; }
          self.revealFor = it;
          self.revealRid = r.rid;
          self.revealCode = "";
          self.revealErr = "";
          self.startRevealTimer(r.ttl);
          self.toast("验证码已显示在手机工作台");
          self.$nextTick(function () {
            var el = document.getElementById("reveal-code-input");
            if (el) el.focus();
          });
        });
      },

      startRevealTimer: function (ttl) {
        var self = this;
        this.stopRevealTimer();
        this.revealTtl = ttl || 0;
        this._revealTimer = setInterval(function () {
          self.revealTtl = Math.max(0, self.revealTtl - 1);
          if (self.revealTtl <= 0) self.stopRevealTimer();
        }, 1000);
      },

      stopRevealTimer: function () {
        if (this._revealTimer) { clearInterval(this._revealTimer); this._revealTimer = null; }
      },

      confirmReveal: function () {
        if (!this.revealRid || !/^\d{6}$/.test(this.revealCode) || this.revealBusy) return;
        if (this.revealTtl <= 0) { this.revealErr = "验证码已过期，请重新获取"; return; }
        var self = this;
        var item = this.revealFor;
        this.revealBusy = true;
        api("/api/vault/reveal", { method: "POST", body: { rid: this.revealRid, code: this.revealCode } })
          .then(function (r) {
            if (!r.ok) { self.revealErr = r.error || "验证失败"; return; }
            self.stopRevealTimer();
            self.revealFor = null;
            self.revealRid = "";
            self.revealCode = "";
            self.revealErr = "";
            self.revealedId = item.id;
            self.revealedPlain = r.plain;
            self.clearHideTimer();
            self._hideTimer = setTimeout(function () { self.hideRevealed(); }, 30000);
            self.toast("已验证，30 秒后自动隐藏");
          }).catch(function () {
            self.revealErr = "网络异常，请重试";
          }).then(function () { self.revealBusy = false; });
      },

      cancelReveal: function () {
        this.stopRevealTimer();
        this.revealFor = null;
        this.revealRid = "";
        this.revealCode = "";
        this.revealErr = "";
        this.hideRevealed();
      },

      hideRevealed: function () {
        this.clearHideTimer();
        this.revealedId = 0;
        this.revealedPlain = "";
      },

      clearHideTimer: function () {
        if (this._hideTimer) { clearTimeout(this._hideTimer); this._hideTimer = null; }
      }
    },

    mounted: function () {
      var self = this;
      api("/api/info").then(function (r) { if (r.ok) self.info = r; });
    }
  }).mount("#app");
})();
