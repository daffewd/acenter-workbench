/* 公考助手 · 考试时间线（国考页 / 省考页顶部共用）
   数据来自 GET /api/schedule?exam=guokao|bj|tj|sd|js|zj（后端算好每个节点的状态与倒计时），
   这里只负责画：横线串节点，日期在上、事件在下。已过的节点压暗，进行中的节点亮起来，
   没开始的第一个节点标 next。换年度只改 data/gongkao/schedules.json，这个文件不用动。 */
(function () {
  "use strict";

  window.GKExamTimeline = {
    props: {
      data: { type: Object, default: null }
    },

    computed: {
      d: function () {
        var v = this.data;
        return v && v.ok && v.items && v.items.length ? v : null;
      }
    },

    template: [
      '<div class="tl" v-if="d">',
      '  <div class="tl-head">',
      '    <div class="tl-head-l">',
      '      <span class="tl-chip">{{ d.short }}</span>',
      '      <span class="tl-name" :title="d.name">{{ d.name }}</span>',
      '    </div>',
      '    <div class="tl-head-r">',
      '      <span class="tl-cd" v-for="b in d.badges" :key="b.text" :class="\'cd-\' + b.kind">{{ b.text }}</span>',
      '      <a class="tl-go" v-for="l in (d.links || [])" :key="l.url" :href="l.url"',
      '         target="_blank" rel="noopener noreferrer" :class="{ main: l.kind === \'register\' }"',
      '         :title="l.note || l.name">{{ l.name }} ↗</a>',
      '      <a class="tl-src" v-if="d.source && d.source.url" :href="d.source.url"',
      '         target="_blank" rel="noopener noreferrer" :title="d.source.name || \'公告原文\'">公告原文 ↗</a>',
      '    </div>',
      '  </div>',
      '  <div class="tl-track">',
      '    <div class="tl-item" v-for="(e, i) in d.items" :key="i + \'-\' + e.title"',
      '         :class="[\'k-\' + e.kind, \'st-\' + e.state]">',
      '      <div class="tl-when">',
      '        <b>{{ e.md }}</b>',
      '        <span v-if="e.time">{{ e.time }}</span>',
      '        <span v-else-if="e.weekday">{{ e.weekday }}</span>',
      '      </div>',
      '      <div class="tl-node"><i class="tl-dot"></i></div>',
      '      <div class="tl-info">',
      '        <div class="tl-t">{{ e.title }}</div>',
      '        <div class="tl-span" v-if="e.span">{{ e.span }}</div>',
      '        <div class="tl-note" v-if="e.note" :title="e.note">{{ e.note }}</div>',
      '      </div>',
      '    </div>',
      '  </div>',
      '</div>'
    ].join("\n")
  };
})();
