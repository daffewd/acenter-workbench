/* 公考助手 · 模考成绩曲线（纯手写 SVG，不引第三方图表库）
   数据来自 /api/study/mocks 的 items（每套含 score / avgScore / date / createdTime），
   横轴按时间从左到右，实线是我的分数，虚线是全场平均，最近一场用实心大点标出来。
   只有 1 套模考时不出图（一个点没有趋势可言），由调用方 v-if 控制。 */
(function () {
  "use strict";

  window.GKScoreTrend = {
    props: {
      items: { type: Array, default: function () { return []; } },
      current: { type: String, default: "" },
      height: { type: Number, default: 180 }
    },

    computed: {
      series: function () {
        var list = (this.items || []).filter(function (m) {
          return m && typeof m.score === "number";
        });
        list.sort(function (a, b) { return (a.createdTime || 0) - (b.createdTime || 0); });
        return list;
      },

      chart: function () {
        var s = this.series;
        if (s.length < 2) return null;

        var W = 760, H = this.height, L = 54, R = 24, T = 22, B = 28;
        var hiV = 0, loV = 100;
        s.forEach(function (m) {
          hiV = Math.max(hiV, m.score, m.avgScore || 0);
          loV = Math.min(loV, m.score, typeof m.avgScore === "number" ? m.avgScore : m.score);
        });
        var lo = Math.max(0, Math.floor((loV - 4) / 10) * 10);
        var hi = Math.min(100, Math.ceil((hiV + 4) / 10) * 10);
        if (hi - lo < 20) { lo = Math.max(0, lo - 10); hi = Math.min(100, hi + 10); }
        var step = (hi - lo) > 50 ? 20 : 10;

        var innerW = W - L - R, innerH = H - T - B;
        var x = function (i) {
          return L + (s.length === 1 ? innerW / 2 : innerW * i / (s.length - 1));
        };
        var y = function (v) { return T + innerH * (1 - (v - lo) / (hi - lo)); };

        var ticks = [];
        for (var v = lo; v <= hi + 0.01; v += step) ticks.push({ v: v, y: Math.round(y(v) * 10) / 10 });

        var dots = s.map(function (m, i) {
          var hasAvg = typeof m.avgScore === "number";
          // 首尾的点贴着边，标签改成外扩对齐，否则会压到 Y 轴刻度或画到框外
          var first = i === 0, last = i === s.length - 1;
          return {
            x: Math.round(x(i) * 10) / 10, y: Math.round(y(m.score) * 10) / 10,
            v: m.score, date: String(m.date || "").slice(5),
            avg: hasAvg ? Math.round(m.avgScore * 10) / 10 : null,
            ay: hasAvg ? Math.round(y(m.avgScore) * 10) / 10 : null,
            cur: m.id === this.current, name: m.name || "",
            ta: first ? "start" : (last ? "end" : "middle"),
            ld: first ? -6 : (last ? 6 : 0),
            lv: first ? 2 : (last ? -2 : 0)
          };
        }, this);

        return {
          w: W, h: H, lo: lo, hi: hi,
          left: L, right: W - R, base: T + innerH,
          line: dots.map(function (d) { return d.x + "," + d.y; }).join(" "),
          avgLine: dots.filter(function (d) { return d.ay !== null; })
            .map(function (d) { return d.x + "," + d.ay; }).join(" "),
          hasAvg: dots.some(function (d) { return d.ay !== null; }),
          dots: dots, ticks: ticks
        };
      }
    },

    template: [
      '<div class="chart-box" v-if="chart">',
      '  <div class="chart-legend">',
      '    <span class="lg mine"><i></i>我的分数</span>',
      '    <span class="lg avg" v-if="chart.hasAvg"><i></i>全场平均</span>',
      '    <span class="chart-note">共 {{ series.length }} 套 · 从左到右按时间</span>',
      '  </div>',
      '  <svg class="chart-svg" :viewBox="\'0 0 \' + chart.w + \' \' + chart.h" role="img">',
      '    <g>',
      '      <line v-for="t in chart.ticks" :key="\'g\' + t.v" :x1="chart.left" :x2="chart.right"',
      '            :y1="t.y" :y2="t.y" class="ch-grid"></line>',
      '      <text v-for="t in chart.ticks" :key="\'t\' + t.v" :x="chart.left - 8" :y="t.y + 4"',
      '            class="ch-ax" text-anchor="end">{{ t.v }}</text>',
      '    </g>',
      '    <polyline v-if="chart.hasAvg" :points="chart.avgLine" class="ch-avg"></polyline>',
      '    <polyline :points="chart.line" class="ch-line"></polyline>',
      '    <g v-for="d in chart.dots" :key="d.date + d.v">',
      '      <circle :cx="d.x" :cy="d.y" :r="d.cur ? 5 : 3.4" class="ch-dot" :class="{ cur: d.cur }">',
      '        <title>{{ d.name }} · {{ d.v }} 分{{ d.avg !== null ? \'（全场平均 \' + d.avg + \'）\' : \'\' }}</title>',
      '      </circle>',
      '      <text :x="d.x + d.lv" :y="d.y - (d.cur ? 11 : 9)" class="ch-val" :class="{ cur: d.cur }"',
      '            :text-anchor="d.ta">{{ d.v }}</text>',
      '      <text :x="d.x + d.ld" :y="chart.base + 17" class="ch-ax" :text-anchor="d.ta">{{ d.date }}</text>',
      '    </g>',
      '  </svg>',
      '</div>'
    ].join("\n")
  };
})();
