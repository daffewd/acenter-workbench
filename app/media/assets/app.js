/* app.js —— 由 app/media/index.html 内联 <script> 拆分而来（2026-09-08）
   仅挪位置，代码内容零改动；加载顺序仍在 Vue 之后，执行时机与原内联脚本等价。
   原文件备份：app/media/index.html.bak_presplit */
// 静态数据与默认配置（纯数据 / 纯函数，无闭包依赖）
window.AppConstants = (function () {
    // 侧栏导航图标：iOS / SF Symbols 风格。
    // 要点：统一 1.7 描边 + round 端点与拐角、几何尽量简化、圆角给足（rx 2~3）、
    // 图形收在 4~20 的安全区里留呼吸感。原来那套是 Feather 风格的直角细线，
    // 尤其 settings 那个齿轮是一长串手写贝塞尔，在 20px 下糊成一团，这次换成规整的八齿齿轮。
    const NAV_SVG_ATTRS = 'class="nav-icon" viewBox="0 0 24 24" fill="none" ' +
      'stroke-width="1.7" stroke-linecap="round" stroke-linejoin="round"'
    const navIcons = {
      // 概览：square.grid.2x2 的不等分变体（大块 + 两小块），圆角矩形
      dashboard: `<svg ${NAV_SVG_ATTRS}><rect x="4" y="4" width="7" height="7" rx="2.2"/><rect x="13" y="4" width="7" height="16" rx="2.2"/><rect x="4" y="13" width="7" height="7" rx="2.2"/></svg>`,
      // 账号管理：person.crop.circle.badge.plus
      accounts: `<svg ${NAV_SVG_ATTRS}><circle cx="10" cy="8.2" r="3.4"/><path d="M4.2 19.4c.6-3.1 3-5.2 5.8-5.2 1.1 0 2.1.3 3 .9"/><path d="M18 14.4v5"/><path d="M15.5 16.9h5"/></svg>`,
      // 发现：magnifyingglass
      discovery: `<svg ${NAV_SVG_ATTRS}><circle cx="10.8" cy="10.8" r="6.2"/><path d="m15.4 15.4 4 4"/></svg>`,
      // 文章管理：doc.text
      articles: `<svg ${NAV_SVG_ATTRS}><path d="M6.5 4.5h6.6L18 9.4v10.1a1.5 1.5 0 0 1-1.5 1.5h-8a1.5 1.5 0 0 1-1.5-1.5V6a1.5 1.5 0 0 1 1.5-1.5Z"/><path d="M12.8 4.6v3.8a1 1 0 0 0 1 1h3.9"/><path d="M9.4 13.2h5.2"/><path d="M9.4 16.6h3.6"/></svg>`,
      // 素材中心：photo
      materials: `<svg ${NAV_SVG_ATTRS}><rect x="3.8" y="5.4" width="16.4" height="13.2" rx="3"/><circle cx="8.9" cy="10.2" r="1.4"/><path d="m5.2 17.4 4.3-4.3a1.4 1.4 0 0 1 2 0l1.6 1.6"/><path d="m11.6 17.4 3.1-3.1a1.4 1.4 0 0 1 2 0l2 2"/></svg>`,
      // 发帖任务：checklist
      tasks: `<svg ${NAV_SVG_ATTRS}><path d="M10.6 6.6h9"/><path d="M10.6 12h9"/><path d="M10.6 17.4h9"/><path d="m4.4 6.6 1.4 1.4 2.4-2.6"/><path d="m4.4 12 1.4 1.4 2.4-2.6"/><path d="m4.4 17.4 1.4 1.4 2.4-2.6"/></svg>`,
      // 热点挖掘：flame（单笔封闭轮廓，比原来的双层火苗在小尺寸下干净得多）
      hotspots: `<svg ${NAV_SVG_ATTRS}><path d="M12 3.4c2.7 2.5 4.1 4.7 4.1 6.6 0 1.2-.5 2.2-1.4 2.9.5-2 0-3.6-1.4-4.9.2 3.4-1.5 4.6-2.6 5.6-1 .9-1.5 1.8-1.5 2.8 0 2 1.7 3.4 3.9 3.4 3 0 5.4-2.4 5.4-5.6 0-4-2.4-7.6-6.5-10.8Z"/><path d="M10.4 8.8C7.9 11 6.6 13.3 6.6 15.6c0 2.6 1.7 4.6 4.1 5.2"/></svg>`,
      // 数据分析：chart.bar（圆角柱子）
      analytics: `<svg ${NAV_SVG_ATTRS}><path d="M4.4 19.6h15.2"/><path d="M7.6 19.6v-4.4"/><path d="M12 19.6V9.4"/><path d="M16.4 19.6v-7.2"/></svg>`,
      // 风格中心：pencil
      style: `<svg ${NAV_SVG_ATTRS}><path d="M16.2 4.8a2.4 2.4 0 0 1 3.4 3.4L8.9 18.9l-4.3 1 1-4.3Z"/><path d="m14.6 6.4 3.4 3.4"/></svg>`,
      // 选题中心：准星 / 目标
      topic: `<svg ${NAV_SVG_ATTRS}><circle cx="12" cy="12" r="8.2"/><circle cx="12" cy="12" r="3.6"/><path d="M12 2.2v3.4M12 18.4v3.4M2.2 12h3.4M18.4 12h3.4"/></svg>`,
      // 小红书收藏：bookmark（和「收藏」语义一致，单笔封闭轮廓）
      xhsFav: `<svg ${NAV_SVG_ATTRS}><path d="M6.6 4.6h10.8a1.6 1.6 0 0 1 1.6 1.6v13.2l-7-4.2-7 4.2V6.2a1.6 1.6 0 0 1 1.6-1.6Z"/></svg>`,
      // 配置中心：gearshape（八齿规整齿轮）
      settings: `<svg ${NAV_SVG_ATTRS}><circle cx="12" cy="12" r="3.1"/><path d="M12 3.6v2.2M12 18.2v2.2M20.4 12h-2.2M5.8 12H3.6M17.9 6.1l-1.6 1.6M7.7 16.3l-1.6 1.6M17.9 17.9l-1.6-1.6M7.7 7.7 6.1 6.1"/></svg>`,
    }
	
    const menus = [
	      { key: 'dashboard', label: '概览', icon: navIcons.dashboard },
	      { key: 'accounts',  label: '账号管理', icon: navIcons.accounts },
      // 2026-10-20：文章管理 + 发帖任务 合并成「发布历史」（主体仍是文章/草稿，发帖任务是它的第二个子 tab）
      { key: 'articles',  label: '发布历史', icon: navIcons.articles },
	      { key: 'hotspots',  label: '热点挖掘', icon: navIcons.hotspots },
      // 2026-11-07：把 mideadata-standalone（Midea DataFetch）整套抓取栈嵌进来，
      // 页面本体在 /mfetch（app/media/fetch），这里只放一个入口 + iframe。
      { key: 'mfetch',    label: '媒体抓取', icon: navIcons.discovery },
      // 2026-10-20：风格中心改名「发布中心」，选题中心 / 素材中心 降级成它的子 tab
      // （侧栏不再单列这两个入口，但 page 键仍兼容 —— setPage('topic'/'materials') 会落到 style 页对应 tab）
      { key: 'style',     label: '发布中心', icon: navIcons.style },
      { key: 'xhs_fav',   label: '小红书收藏', icon: navIcons.xhsFav },
      { key: 'settings',  label: '配置中心', icon: navIcons.settings },
	    ]
	
	    // 内容区大标题下的副标题：每个页面的定位说明，只用于顶部标题区
	    const PAGE_SUBTITLES = {
	      dashboard: '今天的发布、阅读与收入概览',
	      accounts: '各平台账号状态、登录与数据同步',
	      articles: '文章、草稿与发帖任务的统一流水（原文章管理 + 发帖任务）',
	      materials: '素材库与配图管理',
	      tasks: '发帖任务队列与执行进度',
	      hotspots: '热点采集、筛选与选题入队',
	      mfetch: '海外 / 国内社媒发现流抓取，带评论与媒体，抓完自动做中文摘要',
	      style: '选题、素材与发布测试',
	      topic: '选题池与内容方向管理',
	      xhs_fav: '小红书收藏内容的沉淀与再利用',
	      settings: '平台、模型与自动化规则配置',
	      analytics: '各平台数据表现与趋势分析',
	    }
	
    const riskLevels = [
      { value: 'aggressive', label: '激进' },
      { value: 'balanced', label: '均衡' },
      { value: 'safe', label: '高安全' },
    ]

    const autoEnqueuePlatforms = [
      { value: 'baijiahao', label: '百家号' },
      { value: 'weixin', label: '微信公众号' },
      { value: 'toutiao', label: '头条文章' },
      { value: 'toutiao_micro', label: '微头条' },
    ]

    const DEFAULT_FILTER_RULES = [
      { id: 'political', type: 'political', action: 'block', enabled: true, label: '禁止政策/时政/领导人相关内容' },
      { id: 'keyword_ad', type: 'keyword', action: 'block', enabled: true, label: '广告/营销关键词', values: ['广告', '抽奖', '带货', '直播'] },
      { id: 'domain_allow', type: 'domain', action: 'allow', enabled: false, label: '领域白名单（不选=不限领域）', values: [], allow_unknown: true },
    ]

    function baseStyleProfiles() {
      return {
        baijiahao: {
          label: '百家号',
          min_words: 900,
          max_words: 1100,
          tone: '客观、稳健、事实导向，避免标题党和夸张断言',
          structure: '从一个具体切面或细节切入，用事实和例子展开，结尾给一句有分量的判断，分 3~5 段，不写总结式套话',
          title_rule: '标题不超过 30 个汉字，吸引人但不夸张，不使用引号包裹',
          forbidden: 'AI、ChatGPT、GLM、模型、绝对化断言、煽动性表达',
          extra_prompt: '适合百家号图文发布，语言通俗清楚，避免攻击性和营销腔。',
        },
        weixin: {
          label: '微信公众号',
          min_words: 1100,
          max_words: 1400,
          tone: '可信、克制、有信息增量，像长期运营的公众号作者',
          structure: '用具体场景或细节开头，中段讲清原因和影响，结尾落到一个读者能共鸣的点，分 4~6 段',
          title_rule: '标题不超过 30 个汉字，有观点但不标题党，不使用引号包裹',
          forbidden: 'AI、ChatGPT、GLM、模型、夸张营销、中国领导人相关内容',
          extra_prompt: '适合手机阅读，每段不要过长；只拦截中国领导人相关新闻，民生、消费、科技、补贴等议题按事实稳健生成。',
        },
        toutiao: {
          label: '头条文章',
          min_words: 900,
          max_words: 1150,
          tone: '通俗、直接、信息流友好，但不煽动、不夸张',
          structure: '开头用一句有钩子的话切入热点，中段补背景和影响，结尾给一个直白的判断，分 4~6 段',
          title_rule: '标题不超过 30 个汉字，清楚表达看点，避免标题党',
          forbidden: 'AI、ChatGPT、GLM、模型、低俗词、极端情绪词',
          extra_prompt: '适合今日头条图文发布，短句为主，节奏清楚。',
        },
        toutiao_micro: {
          label: '微头条',
          min_words: 220,
          max_words: 360,
          tone: '像真人账号的短评：自然、克制、有结论',
          structure: '先说结论，再补充两三个背景点，分 2~4 段，可带 1~2 个相关话题标签',
          title_rule: '标题简短自然，不超过 24 个汉字',
          forbidden: 'AI、ChatGPT、GLM、模型、标题党、攻击性表达',
          extra_prompt: '不要写成完整长文章，正文不少于 200 字以满足首发声明。',
        },
      }
    }

    function defaultStylePresets() {
      const base = baseStyleProfiles()
      return {
        baijiahao: [
          {
            ...base.baijiahao,
            key: 'balanced',
            name: '稳健分析',
            description: '通用热点默认风格，信息增量优先。',
            audience: '对社会热点感兴趣的泛资讯读者',
            angle: '从最反常识或最有冲突的一个点切入',
            opening: '第一段用一句话交代事件，不故弄玄虚',
            paragraph_rule: '每段 80~160 字，3~5 段',
            ending: '结尾收束到理性观察',
            hashtag_rule: '正文不强制加话题标签',
            material_usage: '参考原帖事实和传播点，不照抄表达',
            safety_rule: '只过滤中国领导人相关新闻',
          },
          {
            ...base.baijiahao,
            key: 'practical',
            name: '实用解读',
            description: '适合政策、消费、产品类热点。',
            min_words: 800,
            max_words: 1000,
            tone: '清楚、务实、像给朋友解释一件事',
            structure: '是什么 -> 为什么被讨论 -> 对读者有什么影响 -> 可以怎么判断',
            audience: '想快速弄懂热点意义的普通读者',
            angle: '把抽象热点翻译成生活场景和判断依据',
            opening: '开头直接说明这件事为什么值得看',
            paragraph_rule: '短段落，少堆概念，每段只讲一个点',
            ending: '用一句低风险、可验证的观察收尾',
            hashtag_rule: '可不加标签',
            material_usage: '优先提炼事实、时间、对象和影响面',
            safety_rule: '不生成中国领导人相关新闻，不给投资、医疗等确定性建议',
          },
        ],
        weixin: [
          {
            ...base.weixin,
            key: 'deep_read',
            name: '深度公众号',
            description: '重视背景、节奏和观点完整度。',
            audience: '愿意读完整分析的公众号读者',
            angle: '从热点背后的变化、利益相关方和长期影响展开',
            opening: '开头先给一个具体场景或反常识观察，再进入事件',
            paragraph_rule: '4~6 段，每段 90~180 字，适合手机阅读',
            ending: '结尾留一个克制判断或行动观察',
            hashtag_rule: '不使用话题标签',
            material_usage: '学习模板结构和节奏，不复制句子',
            safety_rule: '禁止中国领导人相关新闻',
          },
          {
            ...base.weixin,
            key: 'story',
            name: '故事开场',
            description: '从人物、细节或生活场景切入。',
            min_words: 850,
            max_words: 1100,
            tone: '自然、有画面感、但保持克制和可信',
            structure: '细节开场 -> 事件展开 -> 为什么重要 -> 读者视角收束',
            audience: '喜欢故事化表达但仍需要信息量的读者',
            angle: '用一个具体细节承载观点，减少空泛议论',
            opening: '第一段必须有具体对象、时间或场景',
            paragraph_rule: '每段不超过 180 字，过长则拆段',
            ending: '用温和结论收尾，不制造恐慌',
            hashtag_rule: '不使用话题标签',
            material_usage: '可借鉴原帖的场景和叙述顺序',
            safety_rule: '不涉及中国领导人相关新闻',
          },
        ],
        toutiao: [
          {
            ...base.toutiao,
            key: 'feed_article',
            name: '信息流图文',
            description: '短句、直接、节奏清楚。',
            audience: '信息流里快速浏览热点的读者',
            angle: '直接说明看点，再给背景和影响',
            opening: '第一句话就点出热点矛盾或新信息',
            paragraph_rule: '4~6 段，短句为主，每段 60~130 字',
            ending: '最后给出普通读者能理解的判断',
            hashtag_rule: '不强制加标签',
            material_usage: '优先保留原帖中的事实、人物和数据',
            safety_rule: '过滤中国领导人相关新闻，避免低俗、攻击性表达',
          },
          {
            ...base.toutiao,
            key: 'plain_explain',
            name: '白话解释',
            description: '把复杂热点讲得更简单。',
            min_words: 600,
            max_words: 820,
            tone: '白话、直接、少术语，有解释感',
            structure: '先说结果 -> 再说原因 -> 再说影响 -> 最后说怎么看',
            audience: '希望一分钟理解热点的读者',
            angle: '把复杂背景拆成几个普通人能理解的点',
            opening: '开头直接回答这件事到底发生了什么',
            paragraph_rule: '短句短段，避免大段排比',
            ending: '结尾不反转、不悬念，清楚收束',
            hashtag_rule: '不强制加标签',
            material_usage: '只吸收事实，不照抄模板措辞',
            safety_rule: '不生成中国领导人相关新闻',
          },
        ],
        toutiao_micro: [
          {
            ...base.toutiao_micro,
            key: 'micro_opinion',
            name: '短评观点',
            description: '真人账号对热点做自然评论。',
            audience: '刷微头条的泛资讯读者',
            angle: '先给判断，再补两三个事实点',
            opening: '第一句直接给观点，不写公众号式铺垫',
            paragraph_rule: '2~4 段，总字数满足平台首发声明需要',
            ending: '结尾可抛出一个温和讨论点',
            hashtag_rule: '可带 1~2 个自然话题标签',
            material_usage: '保留原帖具体对象，不扩写成长文章',
            safety_rule: '不生成中国领导人相关新闻，不制造焦虑',
          },
          {
            ...base.toutiao_micro,
            key: 'micro_scene',
            name: '场景闲聊',
            description: '更口语、更像日常刷到热点后的评论。',
            min_words: 220,
            max_words: 330,
            tone: '口语化、轻评论、不过度拔高',
            structure: '一句场景感开头 -> 两段补充 -> 一句收尾',
            title_rule: '标题像一句自然短评，不超过 22 个汉字',
            audience: '喜欢轻松信息流评论的读者',
            angle: '从普通人的第一反应和现实影响切入',
            opening: '像真人刷到新闻后的第一句话',
            paragraph_rule: '最多 4 段，每段不超过 90 字',
            ending: '结尾留一点讨论空间',
            hashtag_rule: '最多 2 个标签，不堆关键词',
            material_usage: '不要套用公众号结构',
            safety_rule: '不生成中国领导人相关新闻',
          },
        ],
      }
    }

    function defaultSettings() {
      const styleProfiles = baseStyleProfiles()
      return {
        publish: { post_qps_limit: 1, default_risk_level: 'balanced' },
        model: {
          provider: 'ZhipuAI GLM',
          api_key: '',
          api_url: 'https://open.bigmodel.cn/api/paas/v4/chat/completions',
          current: 'GLM-4-Flash-250414',
          fallback: 'GLM-4.7-Flash',
          concurrency_limit: 2,
        },
        risk_profiles: {
          aggressive: { step_pause: [0.35, 0.9], hover_pause: [0.12, 0.28], type_pause: [0.03, 0.08], chunk_size: 28, mouse_steps: [5, 9] },
          balanced: { step_pause: [0.9, 2.2], hover_pause: [0.25, 0.55], type_pause: [0.07, 0.16], chunk_size: 18, mouse_steps: [8, 14] },
          safe: { step_pause: [2, 4.5], hover_pause: [0.45, 0.95], type_pause: [0.12, 0.28], chunk_size: 12, mouse_steps: [12, 22] },
        },
        publish_config: {
          weixin: { label: '微信公众号', paid_mode: 'paid' },
        },
        style_profiles: styleProfiles,
        style_presets: defaultStylePresets(),
        active_style_preset: {
          baijiahao: 'balanced',
          weixin: 'deep_read',
          toutiao: 'feed_article',
          toutiao_micro: 'micro_opinion',
        },
      }
    }


  return { navIcons, menus, PAGE_SUBTITLES, riskLevels, autoEnqueuePlatforms, DEFAULT_FILTER_RULES, baseStyleProfiles, defaultStylePresets, defaultSettings };
})();

/* ===== module boundary ===== */

// 通用请求与工具（纯函数，依赖 window 与 fetch）
window.AppUtils = (function () {
  const API = window.location.origin + '/api'
  window.API = API
  async function api(method, path, body, signal) {
	      const opts = { method, headers: { 'Content-Type': 'application/json' } }
	      if (body) opts.body = JSON.stringify(body)
	      if (signal) opts.signal = signal
	      const r = await fetch(API + path, opts)
      if (!r.ok) {
        const err = await r.json().catch(() => ({}))
        // 后端各模块的报错字段不统一：有的给 detail，有的（xhs_fav / xhs_github）给 msg。
        // 只认 detail 的话这些接口的错误一律显示成 "BAD REQUEST"，等于没提示。
        throw new Error(err.detail || err.msg || r.statusText)
      }
	      return r.json()
	    }

	
  return { api, API };
})();

/* ===== module boundary ===== */

const { createApp, ref, computed, onMounted, nextTick, onBeforeUnmount, watch } = Vue
const { navIcons, menus, PAGE_SUBTITLES, riskLevels, autoEnqueuePlatforms, DEFAULT_FILTER_RULES, baseStyleProfiles, defaultStylePresets, defaultSettings } = window.AppConstants
const { api, API } = window.AppUtils

createApp({
	  setup() {
	    const contentRef = ref(null)
	    const page = ref('dashboard')
	    const pageDataLoaded = new Set()
	    const pageDataLoading = new Set()
	    // 侧栏可收起：收起后只剩图标轨道（悬停出文字气泡），状态记在本地
	    const sidebarCollapsed = ref(localStorage.getItem('media.sidebarCollapsed') === '1')
	    function toggleSidebar() {
	      sidebarCollapsed.value = !sidebarCollapsed.value
	      localStorage.setItem('media.sidebarCollapsed', sidebarCollapsed.value ? '1' : '0')
	    }
	    const pageHeading = computed(() => menus.find(m => m.key === page.value)?.label || '数据分析')
	    const pageSubtitle = computed(() => PAGE_SUBTITLES[page.value] || '')
	    async function scrollContentTop() {
	      await nextTick()
	      if (contentRef.value) contentRef.value.scrollTop = 0
	      window.scrollTo({ top: 0, left: 0, behavior: 'auto' })
	    }
	    function applyHashPage() {
	      const key = (window.location.hash || '').replace('#', '')
	      if (key === 'accounts/reddit-growth') {
	        page.value = 'accounts'
	        redditGrowthMode.value = true
	        if (!redditGrowthAccount.value) {
	          redditGrowthAccount.value = accountCards.value.find(item => item.platform === 'reddit') || {
	            platform: 'reddit',
	            platform_name: 'Reddit',
	            username: '未绑定账号',
	          }
	        }
	        scrollContentTop()
	        queuePageDataLoad('accounts')
	        loadRedditGrowth(redditGrowthAccount.value?.id || '', { silent: true }).catch(e => console.warn('load reddit growth failed', e))
	        return
	      }
	      // 老书签兼容：发现已并入账号管理，#discovery 直接落到账号管理
	      if (key === 'discovery') return setPage('accounts')
	      // 老书签兼容：选题中心 / 素材中心 已并入发布中心
	      if (key === 'topic' || key === 'materials') return setPage(key)
	      // 老书签兼容：发帖任务 已并入发布历史
	      if (key === 'tasks') return setPage('tasks')
	      if (!menus.some(m => m.key === key) || page.value === key) return
	      if (key !== 'accounts') redditGrowthMode.value = false
	      page.value = key
	      scrollContentTop()
	      queuePageDataLoad(key)
	    }
	    function setPage(key, shouldLoadData = true) {
	      // 选题中心 / 素材中心已并入发布中心（style 页的子 tab）：老入口跳过来时落到对应 tab
	      if (key === 'topic' || key === 'materials') {
	        styleWorkbenchTab.value = key
	        return setPage('style', shouldLoadData)
	      }
	      // 发帖任务已并入发布历史（articles 页的第二个子 tab）
	      if (key === 'tasks') {
	        pubHistoryTab.value = 'tasks'
	        return setPage('articles', shouldLoadData)
	      }
	      if (key !== 'analytics' && !menus.some(m => m.key === key)) return   // analytics 已并入文章管理,仅作下钻视图
	      page.value = key
	      if (window.location.hash !== `#${key}`) {
	        window.location.hash = key
	      }
	      scrollContentTop()
	      if (shouldLoadData) queuePageDataLoad(key)
	    }
	    const systemStatus = ref({})
    async function loadSystemStatus() {
      try { systemStatus.value = await api('GET', '/system/status') }
      catch(e) { console.warn('load status failed', e) }
    }
    const hotspotSourceLabel = computed(() => {
      const list = systemStatus.value.hotspot_sources || []
      if (!list.length) return '微博热搜'
      return list.map(s => s.label).join(' / ')
    })
    const hotspotSourceTitle = computed(() => {
      const list = systemStatus.value.hotspot_sources || []
      return list.map(s => `${s.label}（${s.provider}）`).join('；')
    })

    // ===== 运行日志 =====
    const logs = ref([])
    const logCollapsed = ref(true)
    const logAutoScroll = ref(true)
    const logBodyRef = ref(null)
    let logSince = 0
    let logTimer = null
    let queueTimer = null
    let metricsTimer = null
    let discoveryJobTimer = null
    function logExtra(l) {
      const exclude = new Set(['id', 'ts', 'level', 'event'])
      const obj = {}
      for (const k of Object.keys(l)) if (!exclude.has(k)) obj[k] = l[k]
      try { return JSON.stringify(obj, null, 0) } catch { return String(obj) }
    }
    async function pollLogs() {
      try {
        const data = await api('GET', '/logs?since=' + logSince + '&limit=200')
        const arr = data.logs || []
        if (arr.length) {
          logSince = data.last_id || arr[arr.length - 1].id
          logs.value = (logs.value.concat(arr)).slice(-500)
          if (logAutoScroll.value && !logCollapsed.value) {
            await nextTick()
            const el = logBodyRef.value
            if (el) el.scrollTop = el.scrollHeight
          }
        } else if (data.last_id !== undefined) {
          logSince = Math.max(logSince, data.last_id)
        }
      } catch (e) { /* silent */ }
    }
    function clearLogs() { logs.value = [] }
    const accountCards = computed(() => platforms.value.map(p => {
      const bound = accounts.value.find(a => a.platform === p.value)
      return bound || {
        id: null,
        platform: p.value,
        platform_name: p.label,
        username: '未绑定账号',
        nickname: '',
        status: 'inactive',
        group: p.group || 'overseas',
        group_label: p.group_label || platformGroupLabel(p.group),
      }
    }))
    const accountGroups = computed(() => {
      const groupMeta = [
        { key: 'domestic', label: '国内平台' },
        { key: 'overseas', label: '海外平台' },
      ]
      return groupMeta.map(group => {
        const items = accountCards.value.filter(a => (a.group || platformGroup(a.platform)) === group.key)
        return {
          ...group,
          items,
          bound: items.filter(a => a.id).length,
        }
      }).filter(group => group.items.length)
    })
    const redditGrowthMode = ref(false)
    const redditGrowthAccount = ref(null)
    const redditGrowthLoading = ref(false)
    const redditGrowthSaving = ref(false)
    const redditGrowthDrafting = ref(false)
    const redditGrowthBound = computed(() => Boolean(redditGrowthAccount.value && redditGrowthAccount.value.id))
    const redditGrowthProfile = ref({
      karma: '未知',
      postKarma: '未知',
      commentKarma: '未知',
      accountAgeDays: '未知',
      activityScore: 0,
      riskLevel: 'unknown',
      todayActions: '0/0',
      removed: 0,
      syncError: '',
      updatedAt: '',
    })
    const redditGrowthPlan = ref({
      mode: 'balanced',
      model: 'GLM-4-Flash',
      topic: 'AI 工具 / 效率',
      commentStyle: '真实经验 + 轻提问',
      targetCommunities: [],
      dailyPostLimit: 1,
      dailyCommentLimit: 5,
      dailyLikeLimit: 10,
      minIntervalMinutes: 6,
      maxIntervalMinutes: 18,
    })
    const redditGrowthTargets = ref([])
    const redditGrowthTodayTasks = ref([])
    const redditGrowthQueue = ref([])
    const redditGrowthDraft = ref({
      taskId: null,
      target: '等待输入目标帖或先浏览社区',
      targetUrl: '',
      community: '',
      text: '',
    })
    const redditGrowthTrend = ref([])
    const redditGrowthRisks = ref([])
    const redditGrowthPendingCount = computed(() => redditGrowthQueue.value.filter(item => item.statusKey === 'pending_confirm').length)
    const redditGrowthRiskLabel = computed(() => {
      const level = redditGrowthProfile.value.riskLevel
      if (level === 'low') return '风险低'
      if (level === 'medium') return '风险中'
      if (level === 'high') return '风险高'
      return redditGrowthBound.value ? '待同步' : '未绑定'
    })
    const redditGrowthRiskTone = computed(() => {
      const level = redditGrowthProfile.value.riskLevel
      if (level === 'low') return 'green'
      if (level === 'medium') return 'orange'
      if (level === 'high') return 'red'
      return ''
    })

    // Reddit API 凭证状态与配置表单。Reddit 已关闭匿名 JSON 接口，
    // karma 自动同步必须带 client id/secret；没有凭证时走手动录入兜底。
    const redditCreds = ref({ configured: false, source: '', clientId: '', secretMasked: '', userAgent: '' })
    const redditCredsOpen = ref(false)
    const redditCredsTesting = ref(false)
    const redditCredsMsg = ref('')
    const redditCredsForm = ref({ clientId: '', clientSecret: '' })
    const redditManualOpen = ref(false)
    const redditManualForm = ref({ karma: '', commentKarma: '', accountAgeDays: '' })

    // ---- 数据 ----
    const accounts  = ref([])
    const articles  = ref([])
    const tasks     = ref([])
    const hotspots  = ref([])
    const materials = ref([])
    const loadingMaterials = ref(false)
    const savingMaterial = ref(false)
    const crawlingMaterials = ref(false)
    const selectedMaterialIds = ref([])
    const materialSharedTags = ref('')
    // 素材中心右上角「抓取图片」按钮控制的对话框（四个输入框都收在里面）
    const showMaterialAdd = ref(false)
    const materialUrlForm = ref({ url: '', title: '', description: '' })
    const materialCrawlForm = ref({ url: '', limit: 8 })
    const taskImageSearchOpen = ref(false)
    const searchingTaskImages = ref(false)
    const taskImageSearchContext = ref('')
    const taskImageSearchTarget = ref(null)
    const taskImageSearchForm = ref({ keyword: '', engine: 'bing', limit: 6 })
    const taskImageSearchResult = ref(null)
    const taskImageSearchAssets = computed(() => {
      const result = taskImageSearchResult.value || {}
      return (result.assets || []).filter(item => item && item.id)
    })
    const hotspotDataTab = ref('newsnow')
    const newsnowSources = ref([])
    const selectedNewsnowSource = ref('weibo')
    const newsnowHotItems = ref([])
    const fetchingNewsnowHot = ref(false)
    const newsnowMode = ref('aggregate')
    const newsnowKeyword = ref('')
    // 聚合模式（点击固定 + 悬停预览）：每个源的热榜详情缓存，sid -> {items, loading, loaded, ts, error}
    const sourceDetailCache = ref({})
    const pinnedSourceId = ref('')   // 点击固定的源
    const hoverSourceId = ref('')    // 悬停预览的源
    const displaySourceId = computed(() => hoverSourceId.value || pinnedSourceId.value)
    const displaySource = computed(() => {
      const id = displaySourceId.value
      if (!id) return null
      const s = newsnowSources.value.find(x => x.id === id)
      const c = sourceDetailCache.value[id] || { items: [], loading: false, loaded: false, error: '' }
      return {
        id,
        label: s ? s.label : id,
        icon: s ? (s.icon_url || '') : '',
        items: c.items,
        loading: c.loading,
        loaded: c.loaded,
        error: c.error || '',
        ts: c.ts || 0,
      }
    })
    const displayItems = computed(() => {
      const ds = displaySource.value
      if (!ds) return []
      const kw = newsnowKeyword.value.trim().toLowerCase()
      if (!kw) return ds.items
      return ds.items.filter(h => (h.title || '').toLowerCase().includes(kw))
    })
    const queuedDetailIds = ref([])
    const queuedDetailPlatform = ref({})
    const sourceToLocalMap = ref({})  // newsnow 原始 id(含:) -> 后端 local id
    const selectedHotspotIds = ref([])
    const batchPublishPlatform = ref('baijiahao')
    const batchPublishStyle = ref('')
    const batchQueueing = ref(false)
    const batchPlatforms = ref([])  // 批量入队目标平台（多选），空则禁用批量入队
    function toggleBatchPlatform(p) {
      const idx = batchPlatforms.value.indexOf(p)
      if (idx >= 0) batchPlatforms.value.splice(idx, 1)
      else batchPlatforms.value.push(p)
    }
    const platforms = ref([])
    const discoveryGroups = ref([
      { value: 'domestic', label: '国内平台' },
      { value: 'overseas', label: '海外平台' },
    ])
    const discoveryPlatforms = ref([])
    const discoveryGroupFilter = ref('')
	    const discoveryForm = ref({
	      platform: 'xiaohongshu',
	      risk_level: 'balanced',
		      post_limit: 20,
		      browser_mode: 'headed',
		      content_filter: 'all',
		      exclude_author_badges: [],
		      translate_foreign: false,
	    })
	    const discoveryDetailMode = ref(false)
	    const openingDiscoveryLogin = ref(false)
	    const browsingDiscovery = ref(false)
	    const analyzingDiscovery = ref(false)
	    const discoveryResult = ref(null)
		    const discoveryJob = ref(null)
    // 抓取时到底有没有用账号管理里存的那份 Cookie —— 以前这里写死「手动登录态」绿 chip，
    // 让人误以为登录态已经就位（实际 headless 模式是全新临时 profile，必然未登录）。
    const DISCOVERY_COOKIE_REASONS = {
      empty: '账号管理里还没存这个平台的 Cookie',
      invalid: '账号管理里的 Cookie 实测已失效，没注入',
      no_domain: '这个平台没有 Cookie 注入域配置',
      no_probe: '这个平台还没有 Cookie 实测规则',
      read_failed: '读已存 Cookie 失败',
      probe_error: 'Cookie 实测请求失败',
      cdp_error: '注入 Cookie 失败',
      no_pairs: 'Cookie 解析不出 name=value',
      no_page: '页面没打开，跳过注入',
    }
    const discoveryCookieChip = computed(() => {
      const inject = (discoveryJob.value && discoveryJob.value.cookie_inject) || null
      if (!inject) {
        return { text: '登录态：由浏览器决定', cls: '',
                 tip: '点「抓取」后会显示这次有没有用上账号管理里存的 Cookie' }
      }
      if (inject.ok) {
        return { text: `已注入已存 Cookie ${inject.count || 0} 项`, cls: 'green',
                 tip: `域 ${inject.domain || ''}：这次抓取带的就是账号管理里那份登录态` }
      }
      return { text: DISCOVERY_COOKIE_REASONS[inject.reason] || '未使用已存 Cookie', cls: 'orange',
               tip: '没注入就直接用浏览器自己打开的页面的登录态（headless 模式为全新临时 profile，通常是未登录）' }
    })
		    const discoveryPosts = ref([])
		    const discoveryResultsByPlatform = ref((() => {
	      try {
	        const raw = localStorage.getItem('discovery_cache_v1')
	        return raw ? JSON.parse(raw) : {}
	      } catch(_) { return {} }
	    })())
		    const discoveryExpandedPosts = ref({})
			    const discoveryAnalysis = ref(null)
			    const styleCopyPost = ref(null)
			    const activeDiscoveryAside = ref('')
    const hotspotQueue = ref([])
    // 队列里展开了报错详情的行 id
    const queueErrorOpenIds = ref([])
    function toggleQueueError(id) {
      queueErrorOpenIds.value = queueErrorOpenIds.value.includes(id)
        ? queueErrorOpenIds.value.filter(item => item !== id)
        : queueErrorOpenIds.value.concat(id)
    }
    const queueRunning = ref(false)
    const queueStopping = ref(false)
    const queueingId = ref(null)
    const selectedQueueIds = ref([])
    const batchDeletingQueue = ref(false)
    const hasQueuedHotspotTasks = computed(() => hotspotQueue.value.some(q => q.status === 'queued' || q.status === 'stopped'))
    const activeHotspotQueue = computed(() => hotspotQueue.value.filter(q => q.status !== 'success'))
    // 发布历史已并入文章管理（来源列），队列表这边改成展示全部记录 + 状态筛选，
    // 否则默认只剩非 success 的几条，看着像被限制了行数
    const queueStatusFilter = ref('all')
    const filteredHotspotQueue = computed(() => {
      const mode = queueStatusFilter.value
      const rows = hotspotQueue.value || []
      if (mode === 'all') return rows
      if (mode === 'pending') return rows.filter(q => q.status !== 'success' && q.status !== 'failed')
      return rows.filter(q => q.status === mode)
    })
    // 队列分页：一次几十条全铺开太长，选中状态按 id 记录，翻页不丢
    const queuePage = ref(1)
    const queuePageSize = ref(20)
    const queueTotalPages = computed(() =>
      Math.max(1, Math.ceil(filteredHotspotQueue.value.length / (queuePageSize.value || 20))))
    const pagedHotspotQueue = computed(() => {
      const size = queuePageSize.value || 20
      const start = (queuePage.value - 1) * size
      return filteredHotspotQueue.value.slice(start, start + size)
    })
    const queuePageWindow = computed(() => {
      const total = queueTotalPages.value
      let start = Math.max(1, queuePage.value - 2)
      let end = Math.min(total, start + 4)
      start = Math.max(1, end - 4)
      const out = []
      for (let p = start; p <= end; p++) out.push(p)
      return out
    })
    function setQueuePage(p) {
      queuePage.value = Math.min(queueTotalPages.value, Math.max(1, p))
    }
    watch(queuePageSize, () => { queuePage.value = 1 })
    watch(queueStatusFilter, () => { queuePage.value = 1 })
    // 队列会随执行变短，避免停在一个已经不存在的页码上
    watch(queueTotalPages, total => { if (queuePage.value > total) queuePage.value = total })
    const currentNewsnowSource = computed(() => newsnowSources.value.find(s => s.id === selectedNewsnowSource.value) || null)
    const analyticsDays = ref(30)
    const analyticsPlatform = ref('')
    const analyticsOverview = ref({})
    const topicAnalysis = ref(null)
    const topicLoading = ref(false)
    const topicSelectedPlatform = ref('')
    const topicTopicsPlatform = ref('')
    // 选题偏向配置：每平台 preferred/avoided/note，生成选题时后端最高优先级遵循
    const topicPrefs = ref({})
    const topicPrefsLoaded = ref(false)
    const topicPrefsPanelOpen = ref(false)
    const topicPrefsPlatform = ref('')
    const topicPrefsSaving = ref(false)
    const topicPrefInput = ref({ preferred: '', avoided: '' })
    const topicPrefPlatformList = ['weixin', 'baijiahao', 'toutiao', 'xiaohongshu', 'zhihu', 'bilibili', 'douyin', 'kuaishou']
    const topicPrefsConfiguredCount = computed(() => Object.keys(topicPrefs.value).filter(k => topicPrefs.value[k]).length)
    const analyticsPlatformRows = ref([])
    const analyticsArticles = ref([])
    const analyticsTrends = ref([])
    const analyticsSnapshots = ref([])
    const analyticsLastSync = ref('')
    const syncingAnalytics = ref(false)
    const analyticsFocusedArticleId = ref(null)
    const analyticsFocusedArticle = ref(null)
    const analyticsPlatformsOptions = [
      { value: 'baijiahao', label: '百家号' },
      { value: 'weixin', label: '微信公众号' },
      { value: 'toutiao', label: '头条文章' },
    ]
    const stylePlatforms = [
      { value: 'baijiahao', label: '百家号' },
      { value: 'weixin', label: '微信公众号' },
      { value: 'toutiao', label: '头条文章', icon: 'toutiao' },
      { value: 'toutiao_micro', label: '微头条', icon: 'toutiao' },
    ]
        const settingsTabs = [
      { value: 'publish', label: '发布配置' },
      { value: 'risk', label: '风控' },
      { value: 'model', label: '模型配置' },
      { value: 'auto_enqueue', label: '自动入队' },
      { value: 'daily_pipeline', label: '定时任务' },
      { value: 'notify', label: '通知' },
    ]
    const weixinPaidModes = [
      { value: 'paid', label: '开启付费', tag: '当前流程', desc: '自动打开付费设置，开启赠送，并在发布前调整试读段落。' },
      { value: 'free', label: '不开启付费', tag: '已支持', desc: '自动打开付费设置，选择不开启，并跳过试读线调整。' },
    ]
    const settingsForm = ref(defaultSettings())
    const savingSettings = ref(false)
    const settingsActiveTab = ref('publish')

    // ── 平台统一配置（LLM 收口）：渠道池与模型来自工作台「设置 → 模型配置」 ──
    const platformLlm = ref({ providers: [], assignment: {} })
    const platformLlmLoading = ref(false)
    const platformLlmError = ref('')
    const platformSyncing = ref(false)
    const platformSel = ref({ provider: '', model: '' })
    const platformLlmStatus = ref(null)
    const platformModels = computed(() => {
      const p = (platformLlm.value.providers || []).find(x => x.name === platformSel.value.provider)
      return (p && p.models) || []
    })
    function onPlatformProviderChange() {
      if (!platformModels.value.includes(platformSel.value.model)) {
        platformSel.value.model = platformModels.value[0] || ''
      }
    }
    async function loadPlatformLlm() {
      platformLlmLoading.value = true
      platformLlmError.value = ''
      try {
        const data = await api('GET', '/settings/platform')
        platformLlm.value = { providers: data.providers || [], assignment: data.assignment || {} }
        const a = data.assignment || {}
        platformSel.value = {
          provider: a.provider || (data.providers && data.providers[0] && data.providers[0].name) || '',
          model: a.model || '',
        }
        onPlatformProviderChange()
      } catch (e) {
        platformLlmError.value = '读取失败：' + (e.message || e)
      }
      platformLlmLoading.value = false
    }
    async function syncPlatformLlm() {
      if (!platformSel.value.provider || !platformSel.value.model || platformSyncing.value) return
      platformSyncing.value = true
      platformLlmStatus.value = { ok: null, text: '同步中…' }
      try {
        const data = await api('POST', '/settings/platform',
          { provider: platformSel.value.provider, model: platformSel.value.model })
        platformLlmStatus.value = {
          ok: !!data.ok,
          text: data.ok ? ('已同步：' + (data.msg || '成功')) : (data.error || '同步失败'),
        }
        if (data.ok) {
          await loadSettings()
          platformLlm.value.assignment = { provider: platformSel.value.provider, model: platformSel.value.model }
        }
      } catch (e) {
        platformLlmStatus.value = { ok: false, text: '同步失败：' + (e.message || e) }
      }
      platformSyncing.value = false
    }

    // 模型预设：内置常见模型配置，可一键切换
    const modelPresets = [
      { name: 'glm-4.6v', label: '智谱 GLM-4.6V（多模态）', provider: 'ZhipuAI GLM', current: 'glm-4.6v', fallback: 'GLM-4.7-Flash', api_url: 'https://open.bigmodel.cn/api/paas/v4/chat/completions', api_key: '' },
      { name: 'glm-4-flash', label: '智谱 GLM-4-Flash（免费）', provider: 'ZhipuAI GLM', current: 'GLM-4-Flash-250414', fallback: 'GLM-4.7-Flash', api_url: 'https://open.bigmodel.cn/api/paas/v4/chat/completions', api_key: '' },
      { name: 'glm-4.7-flash', label: '智谱 GLM-4.7-Flash', provider: 'ZhipuAI GLM', current: 'GLM-4.7-Flash', fallback: 'GLM-4-Flash-250414', api_url: 'https://open.bigmodel.cn/api/paas/v4/chat/completions', api_key: '' },
      { name: 'glm-4-air', label: '智谱 GLM-4-Air', provider: 'ZhipuAI GLM', current: 'glm-4-air', fallback: 'GLM-4-Flash-250414', api_url: 'https://open.bigmodel.cn/api/paas/v4/chat/completions', api_key: '' },
      { name: 'glm-4-plus', label: '智谱 GLM-4-Plus', provider: 'ZhipuAI GLM', current: 'glm-4-plus', fallback: 'GLM-4-Flash-250414', api_url: 'https://open.bigmodel.cn/api/paas/v4/chat/completions', api_key: '' },
      { name: 'deepseek-chat', label: 'DeepSeek Chat', provider: 'DeepSeek', current: 'deepseek-chat', fallback: 'deepseek-coder', api_url: 'https://api.deepseek.com/v1/chat/completions', api_key: '' },
      { name: 'qwen-plus', label: '通义千问 Plus', provider: 'Aliyun Qwen', current: 'qwen-plus', fallback: 'qwen-turbo', api_url: 'https://dashscope.aliyuncs.com/compatible-mode/v1/chat/completions', api_key: '' },
    ]
    const modelPresetSelected = ref('')
    const modelTestForm = ref({ prompt: '请用一句话介绍你自己' })
    const modelTestResult = ref(null)
    const testingModel = ref(false)
    const modelUsage = ref(null)
    const fetchingModelUsage = ref(false)
    const selectedStylePlatform = ref('baijiahao')
    const selectedStylePresetKeys = ref({})
    const styleTestForm = ref({ topic: '', template_url: '', template_text: '' })
    // 正文自动配图：0 = 不配图；图片走素材中心的搜图入库，预览里按段落位置插入
    const styleImageForm = ref({ count: 2, engine: 'bing', review: true })
    // 发布中心工作台 tab：发布测试（直接选热点生成，默认）/ 风格复制（带链接参考）
    // / 选题中心 / 素材中心（2026-10-20 从侧栏收编成子 tab，数据各自按需懒加载）
    const styleWorkbenchTab = ref('test')
    function switchStyleWorkbenchTab(tab) {
      styleWorkbenchTab.value = tab
      if (tab === 'test') {
        // 风格测试不涉及链接，清空链接相关窗体，避免残留参考影响生成
        styleTestForm.value.template_url = ''
        styleTestForm.value.template_text = ''
      }
      // 重新组装「本次生成配置」：两个 tab 注入的调节文案不同（测试模式不提参考正文），
      // 不重算的话切过来还会留着上一个 tab 的「本次调节：…贴近度…」那行
      applyStyleTuneToRunProfile()
      // 选题中心 / 素材中心原本是独立页面，切过来时才去拉自己的数据（走同一套 pageDataLoaded 去重）
      if (tab === 'topic' || tab === 'materials') {
        queuePageDataLoad(tab)
        scrollContentTop()
      }
    }
    // 生成预览按钮：提示不可点原因，点击时再校验，避免静默置灰说不清原因
    // ── 风格测试 · 简化流程：选主题（大类→细分）/ 选字数 / 选模型 / 智能配图 ──
    const styleTopicTree = ref([])
    const styleTopicCat = ref('')
    const styleTopicSub = ref('')
    const styleSubOptions = computed(() => {
      const c = (styleTopicTree.value || []).find(x => x.name === styleTopicCat.value)
      return (c && c.subs) || []
    })
    function onStyleTopicCatChange() {
      if (!styleSubOptions.value.includes(styleTopicSub.value)) styleTopicSub.value = ''
    }
    async function loadStyleTopics() {
      // 失败要往外抛：queuePageDataLoad 只有任务 reject 才不标记 loaded，下次进页才会重试；
      // 吞掉错误的话「大类下拉空了」会永远卡住（这就是线上没数据的根因）
      if (styleTopicTree.value.length) return
      try {
        const d = await api('GET', '/style/topics')
        if (d && d.ok) {
          styleTopicTree.value = d.categories || []
          return
        }
        throw new Error((d && d.error) || '接口返回异常')
      } catch (e) {
        console.warn('load style topics failed', e)
        throw new Error('选题树加载失败：' + (e.message || e))
      }
    }
    // 下拉聚焦时的兜底重试：页面加载那次失败了，点开下拉还能补一次（静默，成功即填充）
    const styleTopicsLoading = ref(false)
    async function ensureStyleTopics() {
      if (styleTopicTree.value.length || styleTopicsLoading.value) return
      styleTopicsLoading.value = true
      try { await loadStyleTopics() } catch (e) { /* 静默重试 */ }
      styleTopicsLoading.value = false
    }
    async function ensurePlatformLlm() {
      if ((platformLlm.value.providers || []).length || platformLlmLoading.value) return
      try { await loadPlatformLlm() } catch (e) { /* 静默重试 */ }
    }
    // 选字数：'' = 跟随风格预设；其余为固定档位（覆盖本次生成的 min/max_words）
    const styleWordPreset = ref('')
    const STYLE_WORD_PRESETS = {
      short: { min: 300, max: 500 },
      std: { min: 600, max: 900 },
      long: { min: 1000, max: 1500 },
      deep: { min: 1800, max: 2600 },
    }
    // 选模型：'' = 应用当前配置；value = "provider||model"（来自工作台渠道池）
    const styleModelPick = ref('')
    // 按模型聚合的生成历史（历次字数 + 平均耗时），给下拉做选型参考
    const styleModelStats = ref({ default: null, models: {} })
    let _styleModelStatsAt = 0
    async function loadStyleModelStats(force) {
      // focus 会连着触发（渠道池 + 统计），10 秒内不重复打接口
      const now = Date.now()
      if (!force && now - _styleModelStatsAt < 10000) return
      _styleModelStatsAt = now
      try {
        const d = await api('GET', '/style/model-stats')
        styleModelStats.value = { default: (d && d.default) || null, models: (d && d.models) || {} }
      } catch (e) { _styleModelStatsAt = 0 }
    }
    // 下拉后缀：3次 780/920字 均15.5s（words 已按时间倒序，最多取 4 个）
    function modelStatSuffix(value) {
      // 选项文本要尽量短：模型名放最前（窄下拉框从尾部截断，名字必须一眼看到），
      // 字数最多列最近 3 次；更细的统计在下方那行 hint 里
      const s = value ? (styleModelStats.value.models || {})[value] : styleModelStats.value.default
      if (!s || (!s.runs && !s.fails)) return ''
      const words = (s.words || []).slice(0, 3)
      const parts = []
      if (words.length) parts.push(words.join('/') + '字')
      if (s.avg_elapsed) parts.push(s.avg_elapsed + 's')
      if (s.fails) parts.push('失败' + s.fails)
      const runs = s.runs ? s.runs + '次' : ''
      return parts.length ? ' · ' + (runs ? runs + ' ' : '') + parts.join(' ') : ''
    }
    // 选中模型的完整统计（下拉里那行会被窄框截断，这里补一条不截断的说明）
    const styleModelStatHint = computed(() => {
      const v = styleModelPick.value
      const s = v ? (styleModelStats.value.models || {})[v] : styleModelStats.value.default
      if (!s || (!s.runs && !s.fails)) return ''
      const words = (s.words || []).slice(0, 6).join(' / ')
      const seg = []
      if (words) seg.push('历次 ' + words + ' 字')
      if (s.avg_words && (s.words || []).length > 1) seg.push('平均 ' + s.avg_words + ' 字')
      if (s.avg_elapsed) seg.push('平均耗时 ' + s.avg_elapsed + ' 秒')
      if (s.fails) seg.push('失败 ' + s.fails + ' 次')
      if (!seg.length) return ''
      return '共 ' + s.runs + ' 次成功生成：' + seg.join(' · ') + (s.runs > (s.words || []).length ? '（只列最近 ' + (s.words || []).length + ' 次）' : '')
    })
    const styleModelOptions = computed(() => {
      const out = []
      for (const p of (platformLlm.value.providers || [])) {
        for (const m of (p.models || [])) {
          const v = p.name + '||' + m
          out.push({ value: v, label: p.name + ' · ' + m + modelStatSuffix(v) })
        }
      }
      return out
    })
    function setStyleSmartImageOn(on) {
      if (on) {
        if (!(styleImageForm.value.count > 0)) styleImageForm.value.count = 2
      } else {
        styleImageForm.value.count = 0
      }
    }
    function toggleStyleSmartImage(e) {
      setStyleSmartImageOn(!!(e && e.target && e.target.checked))
    }
    // 本次实际生成的主题：测试 tab 优先用「大类·细分」，没选细分时回退手填主题
    // （发布队列跳转预览是直接填 styleTestForm.topic 的，不能被细分选择挡住）
    const styleEffectiveTopic = computed(() => {
      if (styleWorkbenchTab.value !== 'test') return styleTestForm.value.topic.trim()
      if (styleTopicSub.value) return styleTopicCat.value + ' · ' + styleTopicSub.value
      return styleTestForm.value.topic.trim()
    })
    const previewDisabledHint = computed(() => {
      if (testingStyle.value) return '上一次预览还在生成中，请稍候'
      if (!styleEffectiveTopic.value) {
        return styleWorkbenchTab.value === 'test'
          ? '请先选择主题的大类和细分'
          : '请先填写测试主题'
      }
      return ''
    })
    function onGeneratePreviewClick() {
      if (testingStyle.value) return showToast('上一次预览还在生成中，请稍候')
      runStyleTest()
    }
    // 风格中心：生成链路进度（轮询后端 /style/test/progress，展示真实调用链路）
    const styleTestProgress = ref(null)
    let styleProgressTimer = null
    let styleResumeMode = false
    function startStyleProgressPolling(resume) {
      stopStyleProgressPolling()
      styleResumeMode = !!resume
      const tick = async () => {
        try {
          const r = await fetch(API + '/style/test/progress')
          if (!r.ok) return
          const p = await r.json()
          styleTestProgress.value = p
          // 续跑模式下本地没有在等 HTTP 响应，得自己判断跑完并把结果取回来
          if (styleResumeMode && p && !p.running) {
            stopStyleProgressPolling()
            testingStyle.value = false
            await pullStyleTestLast()
          }
        } catch (e) {}
      }
      tick()
      styleProgressTimer = setInterval(tick, 1500)
    }
    function stopStyleProgressPolling() {
      styleResumeMode = false
      if (styleProgressTimer) { clearInterval(styleProgressTimer); styleProgressTimer = null }
    }
    // 把后端留存的最近一次结果取回来（生成途中切走时，HTTP 响应已经丢了，只能这样捞）
    async function pullStyleTestLast() {
      try {
        const r = await fetch(API + '/style/test/last')
        if (!r.ok) return false
        const d = await r.json()
        if (d && d.payload) {
          styleTestResult.value = d.payload
          styleTestResultTs.value = d.ts || 0
          showToast('已取回刚才生成的预览')
          return true
        }
        if (d && d.error) showToast('上一次生成失败：' + d.error)
      } catch (e) {}
      return false
    }
    // 切到其他应用/刷新页面再回来：后端线程还在跑，这里把进度条和结果续上
    async function resumeStyleTestIfRunning() {
      let p = null
      try {
        const r = await fetch(API + '/style/test/progress')
        if (r.ok) p = await r.json()
      } catch (e) { return }
      if (p && p.running && (p.elapsed || 0) < 600) {
        styleTestProgress.value = p
        testingStyle.value = true
        startStyleProgressPolling(true)
        return
      }
      // 没在跑：若后端那份结果比本地缓存更新（说明是我切走之后才跑完的），也取回来
      try {
        const r = await fetch(API + '/style/test/last')
        if (!r.ok) return
        const d = await r.json()
        if (d && d.payload && (d.ts || 0) > styleTestResultTs.value + 1) {
          styleTestResult.value = d.payload
          styleTestResultTs.value = d.ts || 0
        }
      } catch (e) {}
    }
    // 窗口切回来时同步一次：正在跑的续上进度，已经跑完的把结果取回来
    function onStylePageVisible() {
      if (document.hidden) return
      if (page.value !== 'style') return
      if (testingStyle.value) return
      resumeStyleTestIfRunning()
    }
    const stylePipelineSteps = [
      { key: 'check', label: '安全检查' },
      { key: 'fetch', label: '参考解析' },
      { key: 'build', label: '提示词组装' },
      { key: 'generate', label: 'AI 生成' },
      { key: 'verify', label: '字数/去重校验' },
      { key: 'rewrite', label: '改写/修正' },
      { key: 'images', label: '正文配图' },
    ]
    const stylePipelineStateMap = computed(() => {
      const p = styleTestProgress.value
      const map = {}
      const reached = new Set((p && p.steps ? p.steps : []).map(s => s.stage))
      if (reached.has('wordfix')) reached.add('rewrite')
      let cur = (p && p.stage) || ''
      if (cur === 'wordfix') cur = 'rewrite'
      for (const s of stylePipelineSteps) {
        if (!p || !p.running) { map[s.key] = reached.size ? 'done' : 'pending'; continue }
        if (cur === 'done') { map[s.key] = 'done'; continue }
        if (s.key === cur) map[s.key] = 'active'
        else if (reached.has(s.key)) map[s.key] = 'done'
        else map[s.key] = 'pending'
      }
      return map
    })
    const stylePipelineCurrentLabel = computed(() => (styleTestProgress.value && styleTestProgress.value.stage_label) || '正在连接后端...')
    // 进度条百分比：已完成步骤算满分、进行中的算半分。「改写/修正」只在字数不达标时才走，
    // 所以中途最多到 96%，真正结束（stage === 'done'）才补到 100%，避免提前显示完成。
    const stylePipelinePercent = computed(() => {
      const p = styleTestProgress.value
      if (p && p.stage === 'done') return 100
      const map = stylePipelineStateMap.value
      let score = 0
      for (const s of stylePipelineSteps) {
        if (map[s.key] === 'done') score += 1
        else if (map[s.key] === 'active') score += 0.5
      }
      if (!score) return 4          // 后端首帧进度还没回来，给一点起步量
      return Math.min(96, Math.round(score / stylePipelineSteps.length * 100))
    })
    // 风格中心：先选平台热榜，再从该榜里选具体热点填入测试主题
    const styleHotspotSourceId = ref('')
    const styleHotspotSourceList = computed(() => (newsnowSources.value || []).filter(s => s && !s.disabled))
    const styleHotspotItems = computed(() => {
      const sid = styleHotspotSourceId.value
      if (!sid) return []
      const c = sourceDetailCache.value[sid]
      return (c && Array.isArray(c.items)) ? c.items : []
    })
    const styleHotspotPlaceholder = computed(() => {
      const sid = styleHotspotSourceId.value
      if (!sid) return '请先选择平台热榜'
      const c = sourceDetailCache.value[sid]
      if (c && c.loading) return '正在拉取热榜...'
      if (c && c.error) return '拉取失败：' + c.error
      const n = styleHotspotItems.value.length
      return n ? ('选择热点 · 共 ' + n + ' 条') : '该平台暂无热榜数据'
    })
    function onStyleHotspotSourceChange(e) {
      const sid = e && e.target ? e.target.value : ''
      styleHotspotSourceId.value = sid
      if (sid) fetchSourceDetail(sid)
    }
    function onStyleHotspotPick(e) {
      const id = e && e.target ? e.target.value : ''
      if (!id) return
      const h = styleHotspotItems.value.find(x => String(x.id) === String(id))
      if (e.target) e.target.value = ''
      if (!h || !h.title) return
      styleTestForm.value.topic = h.title
    }
    const styleTestResult = ref(null)
    // 结果上方的「本次生成数据」条：耗时 / 分类 / 模型 / 轮次 / 配图（后端随 payload.meta 回来）
    const styleRunMeta = computed(() => {
      const m = styleTestResult.value && styleTestResult.value.meta
      return (m && typeof m === 'object') ? m : null
    })
    function fmtRunSeconds(s) {
      const n = Number(s || 0)
      if (!Number.isFinite(n) || n <= 0) return ''
      if (n < 60) return (n < 10 ? n.toFixed(1) : Math.round(n)) + ' 秒'
      const m = Math.floor(n / 60)
      const r = Math.round(n % 60)
      return r ? (m + ' 分 ' + r + ' 秒') : (m + ' 分钟')
    }
    // 生成链路里每个阶段的耗时：本阶段起点 = 该阶段最后一次出现，
    // 结束 = 下一阶段开始；正在跑的最后一个阶段用当前时间算（进度轮询 1.5s 一次，够准）
    function styleStepSeconds(key) {
      const steps = (styleTestProgress.value && styleTestProgress.value.steps) || []
      let idx = -1
      for (let i = steps.length - 1; i >= 0; i--) {
        if (steps[i].stage === key) { idx = i; break }
      }
      if (idx < 0) return ''
      const start = Number(steps[idx].ts || 0)
      if (!start) return ''
      const end = idx + 1 < steps.length
        ? Number(steps[idx + 1].ts || 0)
        : ((styleTestProgress.value && styleTestProgress.value.running) ? Date.now() / 1000 : 0)
      if (!end || end <= start) return ''
      const d = end - start
      return d >= 1 ? (d >= 60 ? Math.round(d) + 's' : d.toFixed(1) + 's') : ''
    }
    // 生成过程滚动日志：steps（阶段）+ notes（第 N 轮 X 字 / 不达标 / 改写…）按时间合并
    const stylePipelineLog = computed(() => {
      const p = styleTestProgress.value
      if (!p) return []
      const entries = []
      for (const s of (p.steps || [])) entries.push({ ts: Number(s.ts || 0), text: s.label || s.stage || '' })
      for (const n of (p.notes || [])) entries.push({ ts: Number(n.ts || 0), text: n.text || '' })
      entries.sort((a, b) => a.ts - b.ts)
      const fmt = ts => {
        const d = new Date(ts * 1000)
        return [d.getHours(), d.getMinutes(), d.getSeconds()].map(x => String(x).padStart(2, '0')).join(':')
      }
      return entries.filter(e => e.text).slice(-40).map((e, i) => ({
        key: 'pl-' + i + '-' + e.ts, text: '[' + fmt(e.ts) + '] ' + e.text,
      }))
    })
    const pipeLogRef = ref(null)
    watch(stylePipelineLog, async () => {
      await nextTick()
      const el = pipeLogRef.value
      if (el) el.scrollTop = el.scrollHeight
    })
    // ── 生成历史：最近 50 次预览的裁剪快照，可回放、可删、可被选题中心选为预生成内容 ──
    const styleHistory = ref([])
    const styleHistoryLoading = ref(false)
    const styleHistoryFailedCount = computed(() => (styleHistory.value || []).filter(h => h && h.failed).length)
    // 历史只在真正用到时才拉：进风格中心不预拉，展开折叠块时补一次
    function onStyleHistoryToggle(e) {
      const open = !!(e && e.target && e.target.open)
      if (open && !styleHistory.value.length) loadStyleHistory()
    }
    async function loadStyleHistory() {
      styleHistoryLoading.value = true
      try {
        const d = await api('GET', '/style/history')
        styleHistory.value = (d && d.items) || []
        loadStyleModelStats(true)
      } catch (e) { /* 静默：历史加载失败不影响主流程 */ }
      styleHistoryLoading.value = false
    }
    async function restoreStyleHistoryItem(it) {
      if (it && it.failed) {
        // 失败记录只留了原因，没有正文可回放
        return showToast('这次生成失败了' + (it.stage_label ? '（' + it.stage_label + '）' : '') + '：' + (it.error || '未知原因'))
      }
      try {
        const d = await api('GET', '/style/history/item?ts=' + it.ts)
        if (d && d.ok && d.item) {
          styleTestResult.value = d.item
          styleTestResultTs.value = d.item.ts || 0
          showStyleCompare.value = false
          showToast('已载入该条历史预览')
        } else {
          showToast((d && d.detail) || '历史条目不存在')
        }
      } catch (e) { showToast(e.message || '载入失败') }
    }
    // 入队：把这篇写好的草稿塞进发布队列，下次发布/定时任务直接发它，不再现场生成
    const styleEnqueueingTs = ref(0)
    // 行尾平台多选：勾了哪些就发到哪些。默认只有这条稿子原本的平台，
    // 想多发几个平台再点一下对应 logo（多平台共用同一篇正文，不重复调模型）
    const stylePublishPlatforms = ['baijiahao', 'weixin', 'toutiao', 'toutiao_micro']
    const histPlatformSel = ref({})   // { historyTs: ['baijiahao', 'weixin'] }
    const stylePublishingTs = ref(0)
    let stylePublishWatchTimer = null
    // 老记录只存了中文名（published_platforms），这里兜底映射成 id，才能认出是哪个 logo
    const PLATFORM_LABEL_TO_ID = {
      '百家号': 'baijiahao', '微信公众号': 'weixin', '头条文章': 'toutiao', '微头条': 'toutiao_micro',
    }
    function publishedPlatformIds(h) {
      const ids = h && h.published_platform_ids
      if (Array.isArray(ids) && ids.length) return ids
      return ((h && h.published_platforms) || []).map(l => PLATFORM_LABEL_TO_ID[l] || '').filter(Boolean)
    }
    // 已经发出去的平台：logo 变绿、不可再选，也不再算进「这次要发的平台」
    function isPlatformPublished(h, p) {
      return publishedPlatformIds(h).indexOf(p) >= 0
    }
    function histPlatformsFor(h) {
      const picked = histPlatformSel.value[h.ts]
      const base = (Array.isArray(picked) && picked.length) ? picked
        : (stylePublishPlatforms.indexOf(h.platform) >= 0 ? [h.platform] : [stylePublishPlatforms[0]])
      const pub = publishedPlatformIds(h)
      return base.filter(p => pub.indexOf(p) < 0)
    }
    function histPlatformSelected(h, p) {
      return histPlatformsFor(h).indexOf(p) >= 0
    }
    function histPlatformLabels(h) {
      const list = histPlatformsFor(h).map(p => hotspotPlatformName(p))
      return list.length ? list.join('、') : '没有可发平台（都发过了）'
    }
    function toggleHistPlatform(h, p) {
      if (isPlatformPublished(h, p)) return showToast(hotspotPlatformName(p) + ' 已经发过了，换一个平台')
      const cur = histPlatformsFor(h).slice()
      const i = cur.indexOf(p)
      if (i >= 0) {
        if (cur.length === 1) return showToast('至少留一个平台，不然没地方发')
        cur.splice(i, 1)
      } else {
        cur.push(p)
      }
      histPlatformSel.value = Object.assign({}, histPlatformSel.value, { [h.ts]: cur })
    }
    async function enqueueStyleHistoryItem(it) {
      if (!it || it.failed || it.queued_at || styleEnqueueingTs.value) return
      styleEnqueueingTs.value = it.ts
      try {
        const d = await api('POST', '/style/history/enqueue', {
          ts: it.ts, platforms: histPlatformsFor(it),
        })
        showToast((d && d.detail) || '已入队')
        await loadStyleHistory()
      } catch (e) {
        showToast(e.message || '入队失败')
      } finally {
        styleEnqueueingTs.value = 0
      }
    }
    // 立即发布：不等定时任务，马上发到勾选的平台（后端后台串行跑，进度看「发布进度」）
    async function publishNowStyleHistoryItem(it) {
      if (!it || it.failed || stylePublishingTs.value) return
      const platforms = histPlatformsFor(it).slice()
      stylePublishingTs.value = it.ts
      try {
        const d = await api('POST', '/style/history/publish-now', { ts: it.ts, platforms })
        showToast((d && d.detail) || '已开始发布')
        await loadStyleHistory()
        watchStylePublishDone()
      } catch (e) {
        showToast(e.message || '立即发布失败')
      } finally {
        stylePublishingTs.value = 0
      }
    }
    // 发布是后台线程：轻量轮询进度，跑完立刻把历史行刷成「已发布 / 失败 / 待发」
    function watchStylePublishDone() {
      if (stylePublishWatchTimer) clearInterval(stylePublishWatchTimer)
      let tries = 0
      stylePublishWatchTimer = setInterval(async () => {
        tries += 1
        let running = false
        let message = ''
        try {
          const d = await api('GET', '/daily-pipeline/progress')
          if (d && d.publish) dpPublishProgress.value = d.publish
          running = !!(d && d.publish && d.publish.running)
          message = (d && d.publish && d.publish.message) || ''
        } catch (e) { /* 网络抖一下不算结束，等下次 */ }
        if (!running || tries > 200) {
          if (stylePublishWatchTimer) { clearInterval(stylePublishWatchTimer); stylePublishWatchTimer = null }
          await loadStyleHistory()
          if (message) showToast(message)
        }
      }, 3000)
    }
    async function unqueueStyleHistoryItem(it) {
      if (!it || !it.queued_at || styleEnqueueingTs.value) return
      styleEnqueueingTs.value = it.ts
      try {
        const d = await api('POST', '/style/history/unqueue', { ts: it.ts })
        showToast((d && d.detail) || '已撤出队列')
        await loadStyleHistory()
      } catch (e) {
        showToast(e.message || '撤出失败')
      } finally {
        styleEnqueueingTs.value = 0
      }
    }
    // ── 定时发布 ──────────────────────────────────────────────────────────
    // 定个时间，到点由后端调度线程自动发（队列行先落 scheduled，到点才翻成待发）
    const styleSchedulingTs = ref(0)
    const styleScheduleDlg = ref(null)
    function pad2(n) { return String(n).padStart(2, '0') }
    function toLocalInput(d) {
      return d.getFullYear() + '-' + pad2(d.getMonth() + 1) + '-' + pad2(d.getDate())
        + 'T' + pad2(d.getHours()) + ':' + pad2(d.getMinutes())
    }
    // '2026-10-20 09:00:00' → '10-20 09:00'（按钮上只放这一小截）
    function fmtSchedShort(text) {
      const m = String(text || '').match(/^(\d{4})-(\d{2})-(\d{2})[ T](\d{2}):(\d{2})/)
      return m ? (m[2] + '-' + m[3] + ' ' + m[4] + ':' + m[5]) : String(text || '定时')
    }
    const styleScheduleMin = computed(() => toLocalInput(new Date(Date.now() + 2 * 60 * 1000)))
    const styleScheduleQuick = computed(() => {
      const out = []
      const now = new Date()
      const push = (label, d) => {
        if (d.getTime() > Date.now() + 2 * 60 * 1000) out.push({ label: label, value: toLocalInput(d) })
      }
      const night = new Date(now); night.setHours(21, 0, 0, 0)
      push('今晚 21:00', night)
      const morning = new Date(now); morning.setDate(morning.getDate() + 1); morning.setHours(8, 0, 0, 0)
      push('明早 08:00', morning)
      const noon = new Date(now); noon.setDate(noon.getDate() + 1); noon.setHours(12, 0, 0, 0)
      push('明天 12:00', noon)
      const evening = new Date(now); evening.setDate(evening.getDate() + 1); evening.setHours(20, 0, 0, 0)
      push('明晚 20:00', evening)
      return out
    })
    function openStyleSchedule(h) {
      if (!h || h.failed) return
      const plats = histPlatformsFor(h)
      let base = new Date(Date.now() + 60 * 60 * 1000)
      if (h.scheduled_at_text) {
        const d = new Date(String(h.scheduled_at_text).replace(' ', 'T'))
        if (!isNaN(d.getTime())) base = d
      }
      styleScheduleDlg.value = {
        ts: h.ts,
        title: h.title || '',
        platforms: plats,
        platformLabels: plats.map(p => hotspotPlatformName(p)).join('、') || '—',
        at: toLocalInput(base),
        scheduled: !!h.scheduled_at,
      }
    }
    function closeStyleSchedule() { styleScheduleDlg.value = null }
    async function submitStyleSchedule() {
      const dlg = styleScheduleDlg.value
      if (!dlg || !dlg.at || styleSchedulingTs.value) return
      styleSchedulingTs.value = dlg.ts
      try {
        const d = await api('POST', '/style/history/schedule', {
          ts: dlg.ts, platforms: dlg.platforms, at: dlg.at,
        })
        showToast((d && d.detail) || '已设置定时发布')
        closeStyleSchedule()
        await loadStyleHistory()
      } catch (e) {
        showToast(e.message || '定时设置失败')
      } finally {
        styleSchedulingTs.value = 0
      }
    }
    async function cancelStyleSchedule() {
      const dlg = styleScheduleDlg.value
      if (!dlg || styleSchedulingTs.value) return
      styleSchedulingTs.value = dlg.ts
      try {
        const d = await api('POST', '/style/history/schedule/cancel', { ts: dlg.ts })
        showToast((d && d.detail) || '已取消定时')
        closeStyleSchedule()
        await loadStyleHistory()
      } catch (e) {
        showToast(e.message || '取消失败')
      } finally {
        styleSchedulingTs.value = 0
      }
    }
    async function deleteStyleHistoryItem(it) {
      try {
        await api('DELETE', '/style/history', { ts: it.ts })
        await loadStyleHistory()
      } catch (e) { showToast(e.message || '删除失败') }
    }
    async function clearStyleHistory() {
      try {
        await api('DELETE', '/style/history', {})
        styleHistory.value = []
        showToast('已清空生成历史')
      } catch (e) { showToast(e.message || '清空失败') }
    }
    // ── 选题中心 · 今日定时任务方向：选大类/细分或挑一条预生成内容，成稿时优先消费 ──
    const dirPlatform = ref('baijiahao')
    const dirCat = ref('')
    const dirSub = ref('')
    const dirPregenId = ref(0)
    const dirSaving = ref(false)
    const dirList = ref({})
    const dirTasks = ref({})
    const dirPlatformOptions = computed(() => {
      const keys = Object.keys(dirTasks.value || {})
      return keys.length ? keys : ['baijiahao', 'weixin', 'toutiao', 'toutiao_micro']
    })
    const dirSubOptions = computed(() => {
      const c = (styleTopicTree.value || []).find(x => x.name === dirCat.value)
      return (c && c.subs) || []
    })
    // 预生成内容跟随上方大类/细分筛选：选了分类就只列该分类下生成的稿子，
    // 避免出现「分类选了社会民生、预生成挂的却是家居生活」的错配
    const dirPregenOptions = computed(() => {
      const cat = dirCat.value
      const sub = dirSub.value
      return (styleHistory.value || []).filter(h => {
        if (h.failed) return false          // 失败的没有正文，不能当预生成用
        const hc = h.category || ''
        const hs = h.sub || ''
        if (cat && hc !== cat) return false
        if (sub && hs !== sub) return false
        return true
      })
    })
    const dirPregenFiltered = computed(() => !!dirCat.value || !!dirSub.value)
    function _dirPregenStillValid() {
      return !dirPregenId.value || dirPregenOptions.value.some(h => h.ts === dirPregenId.value)
    }
    function onDirCatChange() {
      if (!dirSubOptions.value.includes(dirSub.value)) dirSub.value = ''
      if (!_dirPregenStillValid()) {
        dirPregenId.value = 0
        showToast('分类已切换，原预生成内容不属于该分类，已取消选择')
      }
    }
    function onDirSubChange() {
      if (!_dirPregenStillValid()) {
        dirPregenId.value = 0
        showToast('细分已切换，原预生成内容不属于该细分，已取消选择')
      }
    }
    function onDirPregenPick(h) {
      dirPregenId.value = h.ts
      // 点选预生成内容时把分类同步成它自己的分类，保证「分类」和「内容」始终一致
      if (h.category) {
        dirCat.value = h.category
        dirSub.value = dirSubOptions.value.includes(h.sub || '') ? (h.sub || '') : ''
      }
      onDirPregenChange()
    }
    function dirStateFor(p) {
      const e = (dirList.value || {})[p]
      // 用本地日期比对（后端 _dp_today 也是本地时区），不能用 toISOString 的 UTC 日期
      const d = new Date()
      const today = d.getFullYear() + '-' + String(d.getMonth() + 1).padStart(2, '0') + '-' + String(d.getDate()).padStart(2, '0')
      if (!e || e.date !== today) return null
      return e
    }
    async function loadDirectionData() {
      try {
        const d = await api('GET', '/daily-pipeline/direction')
        dirList.value = (d && d.directions) || {}
      } catch (e) { /* 静默 */ }
      if (!Object.keys(dirTasks.value || {}).length) {
        try {
          const c = await api('GET', '/daily-pipeline/config')
          dirTasks.value = (c && c.config && c.config.tasks) || {}
        } catch (e) { /* 拿不到就用兜底平台表 */ }
      }
      if (!styleTopicTree.value.length) loadStyleTopics()
      if (!styleHistory.value.length) loadStyleHistory()
    }
    function onDirPregenChange() {
      // 选了预生成内容后方向可以不填；清掉选择则恢复必填校验
      if (!_dirPregenStillValid()) dirPregenId.value = 0
    }
    async function saveDailyDirection() {
      if (!dirPlatform.value) return showToast('请选择平台')
      let pregen = null
      if (dirPregenId.value) {
        try {
          const d = await api('GET', '/style/history/item?ts=' + dirPregenId.value)
          if (d && d.ok && d.item) {
            pregen = { title: (d.item.result || {}).title, content: (d.item.result || {}).content }
          } else {
            return showToast((d && d.detail) || '预生成内容不存在，刷新历史后重试')
          }
        } catch (e) { return showToast(e.message || '读取预生成内容失败') }
      }
      if (!pregen && !dirCat.value && !dirSub.value) {
        return showToast('请选大类/细分，或挑一条预生成内容')
      }
      dirSaving.value = true
      try {
        await api('POST', '/daily-pipeline/direction', {
          platform: dirPlatform.value,
          category: dirCat.value,
          sub: dirSub.value,
          pregen,
        })
        showToast('已保存：今天该平台的定时成稿会优先用这个方向（用一次即消耗）')
        await loadDirectionData()
      } catch (e) {
        showToast(e.message || '保存失败')
      } finally {
        dirSaving.value = false
      }
    }
    async function clearDailyDirection() {
      try {
        const d = await api('DELETE', '/daily-pipeline/direction', { platform: dirPlatform.value })
        dirList.value = (d && d.directions) || {}
        showToast('已撤销该平台今天的方向')
      } catch (e) { showToast(e.message || '撤销失败') }
    }
    // 正文预览分块：把 content 按空行切段，再把配图插到它对应的段落之后
    const stylePreviewBlocks = computed(() => {
      const r = styleTestResult.value && styleTestResult.value.result
      if (!r) return []
      const paras = String(r.content || '').split(/\n{2,}/).map(s => s.trim()).filter(Boolean)
      const images = Array.isArray(r.images) ? r.images.filter(im => im && im.url) : []
      const blocks = []
      paras.forEach((text, idx) => {
        blocks.push({ type: 'p', text, key: 'sp-' + idx })
        images.forEach((img, k) => {
          if (Number(img.after_paragraph) === idx + 1) blocks.push({ type: 'img', img, key: 'si-' + idx + '-' + k })
        })
      })
      images.forEach((img, k) => {
        if (Number(img.after_paragraph) > paras.length) blocks.push({ type: 'img', img, key: 'st-' + k })
      })
      return blocks
    })
    const styleRunProfile = ref({})
    const styleReferencePost = ref({})
    const testingStyle = ref(false)
    const analyzingStyleReference = ref(false)
    const styleReferenceAnalysis = ref(null)
    const styleTuneForm = ref({
      mode: 'copy_rhythm',
      closeness: 70,
      colloquial: 65,
      opinion: 45,
      rewrite_guard: 90,
      paragraphs: 3,
      sentence_length: 'mixed',
      hashtags: 1,
      stance: 'neutral',
      extra_prompt: '',
    })
    const styleTuneModes = [
      { key: 'copy_rhythm', name: '只学节奏', desc: '贴近段落和语气，不复用句子' },
      { key: 'scene_chat', name: '场景闲聊', desc: '像真人刷到后的自然短评' },
      { key: 'opinion_hook', name: '观点钩子', desc: '开头先给判断，再补细节' },
      { key: 'story_observe', name: '故事观察', desc: '用细节推进，不写通稿腔' },
    ]
    let stylePreviewTimer = null
    const styleTestBaseline = ref(null)
    const lastRunSnapshot = ref(null)
    const showStyleCompare = ref(false)
    // 风格测试结果只存在内存里（后端不落库），切到别的应用或刷新页面就丢了。
    // 这里把最近一次结果快照写进 localStorage，回到页面时还原，避免白跑一次生成。
    const STYLE_TEST_CACHE_KEY = 'style_test_cache_v1'
    const styleTestResultTs = ref(0)
    function saveStyleTestCache() {
      try {
        if (!styleTestResult.value) {
          localStorage.removeItem(STYLE_TEST_CACHE_KEY)
          return
        }
        localStorage.setItem(STYLE_TEST_CACHE_KEY, JSON.stringify({
          topic: styleTestForm.value.topic || '',
          ts: styleTestResultTs.value || 0,
          result: styleTestResult.value,
          baseline: styleTestBaseline.value,
          snapshot: lastRunSnapshot.value,
        }))
      } catch(_) {}
    }
    function restoreStyleTestCache() {
      if (styleTestResult.value) return
      try {
        const raw = localStorage.getItem(STYLE_TEST_CACHE_KEY)
        if (!raw) return
        const cached = JSON.parse(raw)
        if (!cached || !cached.result) return
        styleTestResult.value = cached.result
        styleTestResultTs.value = cached.ts || 0
        styleTestBaseline.value = cached.baseline || null
        lastRunSnapshot.value = cached.snapshot || null
        if (cached.topic && !styleTestForm.value.topic) styleTestForm.value.topic = cached.topic
      } catch(_) {}
    }
    watch(styleTestResult, saveStyleTestCache)
    // ── 按平台排版预览：点 logo 换一套排版（字号/行高/宽度照各平台真实文章页抄） ──
    const stylePreviewPlatforms = ['baijiahao', 'weixin', 'toutiao', 'toutiao_micro']
    const previewPlatform = ref('baijiahao')
    const PREVIEW_ACCOUNT = '沧浪拾语'
    function previewAccountName() { return PREVIEW_ACCOUNT }
    // 新结果进来时默认按「这篇是为哪个平台写的」预览，用户自己点过的平台不覆盖历史结果
    watch(styleTestResult, v => {
      const p = v && v.platform
      if (p && stylePreviewPlatforms.indexOf(p) >= 0) previewPlatform.value = p
    })
    const currentPlatformStylePresets = computed(() => {
      const presets = (settingsForm.value.style_presets || {})[selectedStylePlatform.value]
      return Array.isArray(presets) ? presets : []
    })
    const activeStylePresetKey = computed(() => {
      return (settingsForm.value.active_style_preset || {})[selectedStylePlatform.value] || ''
    })
    const currentStylePresetKey = computed(() => {
      const presets = currentPlatformStylePresets.value
      const keys = presets.map(item => item.key)
      const selected = selectedStylePresetKeys.value[selectedStylePlatform.value] || activeStylePresetKey.value || keys[0] || ''
      if (selected && keys.includes(selected)) return selected
      return keys[0] || ''
    })
    const currentStyleProfile = computed(() => {
      const presets = currentPlatformStylePresets.value
      let preset = presets.find(item => item.key === currentStylePresetKey.value)
      if (!preset) {
        if (!settingsForm.value.style_presets) settingsForm.value.style_presets = {}
        if (!settingsForm.value.style_presets[selectedStylePlatform.value]) {
          settingsForm.value.style_presets[selectedStylePlatform.value] = defaultSettings().style_presets[selectedStylePlatform.value]
        }
        preset = settingsForm.value.style_presets[selectedStylePlatform.value][0]
      }
      return preset
    })
    const styleReferenceText = computed(() => {
      const tpl = styleTestResult.value?.template || {}
      return String(
        styleReferencePost.value.source_text ||
        styleReferencePost.value.full_text ||
        styleReferencePost.value.snippet ||
        tpl.source_text ||
        tpl.reference_text ||
        styleReferencePost.value.raw_text ||
        tpl.manual_text ||
        styleTestForm.value.template_text ||
        ''
      ).trim()
    })
    const styleReferenceSourceLabel = computed(() => {
      const tpl = styleTestResult.value?.template || {}
      if (styleReferencePost.value.url || styleReferencePost.value.title) return '发现原帖'
      if (tpl.source_text) return '链接原文'
      if (tpl.manual_text || styleTestForm.value.template_text) return '手动模板'
      return '等待生成'
    })
    const styleReferenceTitle = computed(() => {
      return String(styleReferencePost.value.title || styleTestForm.value.topic || '').trim()
    })
    const styleReferenceUrl = computed(() => {
      const tpl = styleTestResult.value?.template || {}
      return String(styleReferencePost.value.url || tpl.url || styleTestForm.value.template_url || '').trim()
    })
    const styleReferenceWordCount = computed(() => {
      const text = styleReferenceText.value
      if (!text) return 0
      const zh = (text.match(/[\u4e00-\u9fff]/g) || []).length
      const words = (text.replace(/[\u4e00-\u9fff]/g, ' ').match(/[A-Za-z0-9]+(?:[-'][A-Za-z0-9]+)?/g) || []).length
      return zh + words
    })
    const styleReferenceCategories = computed(() => {
      const post = styleReferencePost.value || {}
      const values = []
      if (post.community) values.push(post.community)
      if (post.author_domain) values.push(...String(post.author_domain).split(/[\/、,，|]/))
      if (post.author_badge) values.push(...String(post.author_badge).split(/[\/、,，|]/))
      if (Array.isArray(post.post_tags)) values.push(...post.post_tags)
      return [...new Set(values.map(v => String(v || '').trim()).filter(Boolean))].slice(0, 12)
    })
	    const styleReferenceMedia = computed(() => {
	      const items = Array.isArray(styleReferencePost.value.media_items) ? styleReferencePost.value.media_items : []
	      return items.filter(item => item && mediaPreviewSrc(item)).slice(0, 8)
	    })
    const styleReferenceHasMeta = computed(() => {
      const post = styleReferencePost.value || {}
      return Boolean(
        post.author || post.author_url || post.author_followers != null ||
        post.score != null || post.comments != null || post.reads != null ||
        styleReferenceWordCount.value
      )
    })
    const dashboardTaskCounts = computed(() => {
      const counts = { failed: 0, manual: 0, queued: 0, pending: 0, running: 0, success: 0 }
      for (const t of tasks.value || []) {
        if (counts[t.status] !== undefined) counts[t.status] += 1
      }
      for (const q of hotspotQueue.value || []) {
        if (counts[q.status] !== undefined) counts[q.status] += 1
      }
      return counts
    })
    const dashboardSummary = computed(() => {
      const counts = dashboardTaskCounts.value
      const failedTotal = counts.failed
      const manualTotal = counts.manual
      const queuedTotal = counts.queued + counts.pending
      // 文章篇数由 /api/articles 一并返回（stats），列表分页后前端没有全量数据可数
      const publishedArticles = articleStats.value.published || 0
      return {
        failedTotal,
        manualTotal,
        queuedTotal,
        pendingWork: failedTotal + manualTotal + queuedTotal,
        successTasks: counts.success,
        runningTasks: counts.running,
        publishedArticles,
        draftArticles: articleStats.value.draft || 0,
        lastSyncText: analyticsLastSync.value ? fmtTime(analyticsLastSync.value) : '未同步',
      }
    })
    // 概览页「昨日五项」指标：发布数量 / 阅读量 / 收入 / 点赞 / 评论（维度已改为昨日）
    const todayOverview = ref({ published_yesterday: 0, reads_yesterday: 0, income_yesterday: 0, likes_yesterday: 0, comments_yesterday: 0 })
    async function loadTodayOverview() {
      try {
        const j = await api('GET', '/overview/yesterday')
        if (j && typeof j === 'object') todayOverview.value = j
      } catch (e) {
        // 昨日指标非关键路径，加载失败静默兜底，不阻塞概览页
      }
    }
    // 「今日发布」卡：今天发布成功的任务（缩略图+摘要，标题跳平台文章链接）
    const todayPublishList = ref([])
    async function loadTodayPublish() {
      try {
        const j = await api('GET', '/publish/today')
        todayPublishList.value = (j && j.items) || []
      } catch (e) {
        todayPublishList.value = []
      }
    }
    // 手动触发平台「昨日」汇总抓取（创作者主页核心数据卡），完成后刷新概览
    const platformSummarySyncing = ref(false)
    // 后端同步结果 → 一句人话。
    // 事故背景：这两个接口返回 207（非 ok）时，前端原来直接忽略结果，
    // 用户只看到刷新图标转了一下就没了、收入还是 ¥0.00，完全不知道是没登录、
    // 数据还没结算、还是没开通流量主（「收入这个还没加载出来就关闭了」）。
    const SYNC_RESULT_LABELS = {
      toutiao: '今日头条', toutiao_micro: '头条微头条', weixin: '微信公众号', baijiahao: '百家号',
      weixin_income: '微信收入', weixin_video: '微信视频号', xiaohongshu: '小红书',
      zhihu: '知乎', bilibili: 'B站', penguin: '企鹅号', wangyi: '网易号',
    }
    // 同步结果 -> 一句能照着做的人话。三点讲究：
    // 1) 同一原因归并：微信汇总和微信收入都失败时原因是同一句，并列平台名说一次就够，
    //    原来会输出「微信公众号：xxx；微信收入：xxx」把同一句话重复两遍。
    // 2) 「平台还没结算」不算失败：头条 14:00 前核心数据卡一直是「待更新」，
    //    这不是我们抓挂了，说成「同步失败」只会让人白折腾。
    // 3) 优先用后端给的 hint（已经是给人看的一句话），没有才退回 error 码。
    function syncResultText(res) {
      const items = (res && res.results) || {}
      const pending = []
      const groups = new Map()
      Object.keys(items).forEach(k => {
        const r = items[k] || {}
        if (r.ok) return
        const label = SYNC_RESULT_LABELS[k] || k
        if (/pending|not_ready/i.test(String(r.error || ''))) { pending.push(label); return }
        const why = r.hint || r.detail || r.error || '同步失败'
        if (!groups.has(why)) groups.set(why, [])
        groups.get(why).push(label)
      })
      const parts = []
      if (pending.length) {
        parts.push(`${pending.join('、')}昨日数据平台还没结算（一般 14:00 前更新前一日），稍后再同步`)
      }
      groups.forEach((labels, why) => parts.push(`${labels.join('、')}：${why}`))
      return parts.join('；')
    }
    async function syncPlatformSummary() {
      if (platformSummarySyncing.value) return
      platformSummarySyncing.value = true
      try {
        const res = await api('POST', '/analytics/sync_platform_summary', {})
        const why = syncResultText(res)
        if (why) showToast(`同步未完全成功 —— ${why}`, 6000)
        else showToast('三个平台的昨日数据已同步')
        await loadTodayOverview()
      } catch (e) {
        showToast(`同步失败：${e.message}`, 6000)
      } finally {
        platformSummarySyncing.value = false
      }
    }
    // 概览平台行单元格：未同步的平台一律显示 '-'，不能显示 0——
    // 0 会被误读成"昨日确实是 0"，而真实情况是这一行根本没抓到数据。
    function ovCell(p, key, isMoney) {
      const unsynced = p.synced === false
      const v = p[key]
      if (key === 'income') {
        // 收入来自 platform_daily_income，与顶部「昨日收入」卡同一口径（昨日）。
        // 取不到就给 '-'，别用 0 或别的日期的数冒充；只有回退到更早的已结算日时才显示，
        // 并把实际日期标在括号里 —— 否则会和卡片差一天、看着像「两个数对不上」。
        if (v === null || v === undefined || v === '') return '-'
        const txt = '¥' + moneyFmt(v || 0)
        return (p.income_fallback && p.income_date)
          ? txt + '(' + String(p.income_date).slice(5) + ')'
          : txt
      }
      // 发布数来自本地发布队列，不依赖平台抓取，所以未同步行也照常显示
      if (key === 'published') return numFmt(v || 0)
      if (unsynced) return '-'
      if (key === 'impressions' || key === 'shares') return v ? numFmt(v) : '-'
      return numFmt(v || 0)
    }
    // 单平台行内刷新：只抓这一个平台的昨日汇总，不再三个平台一起等
    // 注意：这个接口同时会抓微信广告收入（收入一天结算一次），所以行内刷新也要
    // 把「收入没抓到」的原因说出来，不能只让刷新图标转一圈就结束。
    const platformRowSyncing = ref('')
    async function refreshPlatformRow(p) {
      if (platformRowSyncing.value) return
      platformRowSyncing.value = p.platform
      try {
        const res = await api('POST', '/analytics/sync_platform_summary', { platform: p.platform })
        const why = syncResultText(res)
        if (why) showToast(`同步未完成 —— ${why}`, 7000)
      } catch (e) {
        showToast(`同步失败：${e.message}`, 7000)
      } finally {
        try { await loadTodayOverview() } catch (e) {}
        platformRowSyncing.value = ''
      }
    }
    // 账号管理悬浮卡的操作菜单（竖排）：按平台过滤可见/可用动作
    function accountRingActions(a) {
      const syncing = accountProfileSyncing && accountProfileSyncing.value === a.platform
      const grabbing = !!(browsingDiscovery && browsingDiscovery.value
        && discoveryForm && discoveryForm.platform === a.platform && a.platform !== 'xiaohongshu')
      const acts = [
        { key: 'home', label: '打开首页' },
        { key: 'refresh_profile', label: syncing ? '获取中...' : '刷新账号信息',
          hidden: !(accountProfileSupportedFor && accountProfileSupportedFor(a)), disabled: syncing },
        { key: 'login', label: loginBtnLabel(a) },
        { key: 'creator', label: '创作中心' },
        { key: 'records', label: '发布记录' },
        { key: 'discovery', label: '发现热帖', hidden: !(hasDiscovery && hasDiscovery(a.platform)) },
        { key: 'quick_grab', label: grabbing ? '抓取中...' : '快速抓取',
          hidden: !(hasDiscovery && hasDiscovery(a.platform)), disabled: grabbing },
        { key: 'reddit_growth', label: '养号', hidden: a.platform !== 'reddit' },
      ]
      return acts.filter(x => !x.hidden)
    }
    function runAccountAction(a, key) {
      if (key === 'home') openPlatformHome(a)
      else if (key === 'refresh_profile') refreshAccountProfile(a)
      else if (key === 'login') startLogin(a)
      else if (key === 'creator') openCreatorCenter(a)
      else if (key === 'records') showAccountRecords(a)
      else if (key === 'discovery') openDiscoveryDetail(a.platform)
      else if (key === 'quick_grab') quickBrowseDiscovery(a.platform)
      else if (key === 'reddit_growth') openRedditGrowth(a)
    }
    const dashboardActionItems = computed(() => {
      const s = dashboardSummary.value
      const items = []
      if (s.failedTotal) {
        const failed = [...(hotspotQueue.value || []), ...(tasks.value || [])].find(item => item.status === 'failed')
        items.push({
          key: 'failed',
          title: '发布失败需要复查',
          meta: failed?.error_msg || failed?.article_title || failed?.hotspot_title || '查看失败任务原因和页面状态',
          count: s.failedTotal,
          tone: 'danger',
          page: 'tasks',
          action: '修复',
        })
      }
      if (s.manualTotal) {
        items.push({
          key: 'manual',
          title: '待人工确认',
          meta: '发布流程需要手动确认或平台状态检查',
          count: s.manualTotal,
          tone: 'warning',
          page: 'tasks',
          action: '处理',
        })
      }
      if (s.queuedTotal) {
        items.push({
          key: 'queued',
          title: queueRunning.value ? '队列正在执行' : '队列等待启动',
          meta: queueRunning.value ? '保持页面打开，系统会按队列依次执行' : '可进入发帖任务开启热点发布队列',
          count: s.queuedTotal,
          tone: 'info',
          page: 'tasks',
          action: '查看',
        })
      }
      if (!accounts.value.length) {
        items.push({
          key: 'accounts',
          title: '还没有绑定发布账号',
          meta: '先绑定平台账号，后续才能自动发布和抓取数据',
          count: 1,
          tone: 'warning',
          page: 'accounts',
          action: '绑定',
        })
      }
      if (!analyticsArticles.value.length) {
        items.push({
          key: 'analytics',
          title: '创作者中心数据未沉淀',
          meta: analyticsLastSync.value ? '最近同步没有识别到文章指标' : '同步后概览会展示平台和文章表现',
          count: 1,
          tone: 'info',
          page: 'analytics',
          action: '同步',
        })
      }
      return items.slice(0, 4)
    })
    // 「平台表现」只展示昨日：数据来自 /api/overview/yesterday 的 platforms（创作者主页同步）
    const dashboardYesterdayPlatforms = computed(() => {
      return [...(todayOverview.value.platforms || [])]
        .sort((a, b) => Number(b.reads || 0) - Number(a.reads || 0) || Number(b.impressions || 0) - Number(a.impressions || 0))
    })
    // 「各平台昨日数据」点击下钻：近 7 天趋势（柱状/折线，指标可切 阅读展现收入）
    const platformTrend = ref({ platform: '', open: false, loading: false, series: [], metric: 'reads', type: 'bar' })
    const trendMetricOptions = [
      { key: 'reads', label: '阅读' },
      { key: 'impressions', label: '展现' },
      { key: 'followers_delta', label: '关注' },
      { key: 'income', label: '收入' },
    ]
    async function togglePlatformTrend(p) {
      if (platformTrend.value.platform === p.platform && platformTrend.value.open) {
        platformTrend.value.open = false
        return
      }
      const keepMetric = platformTrend.value.metric || 'reads'
      const keepType = platformTrend.value.type || 'bar'
      platformTrend.value = { platform: p.platform, open: true, loading: true, series: [], metric: keepMetric, type: keepType }
      try {
        const d = await api('GET', '/platform/trend?platform=' + encodeURIComponent(p.platform) + '&days=7')
        platformTrend.value.series = (d && d.series) || []
      } catch (e) {
        platformTrend.value.series = []
      }
      platformTrend.value.loading = false
    }
    function setTrendMetric(key) {
      platformTrend.value.metric = key
    }
    // 图表几何：720x192 viewBox，绘图区 y 22..158，x 40..716，等宽槽位
    function trendGeom(i) {
      const series = platformTrend.value.series
      const metric = platformTrend.value.metric
      const s = series[i] || {}
      const v = Number(s[metric] || 0)
      const n = Math.max(1, series.length || 7)
      const slot = 676 / n
      const w = Math.min(46, Math.round(slot * 0.52))
      const max = Math.max(1, ...series.map(x => Number(x[metric] || 0)))
      const h = Math.max(2, Math.round(v / max * 124))
      const cx = Math.round(40 + slot * i + slot / 2)
      return { x: cx - Math.round(w / 2), y: 158 - h, w: w, h: h, cx: cx, ty: 158 - h - 6 }
    }
    const trendLinePoints = computed(() => {
      if (platformTrend.value.type !== 'line' || !platformTrend.value.series.length) return ''
      // 折线取柱顶高度（g.y），不能取柱底（g.y + g.h = 基线），否则整条线贴底
      return platformTrend.value.series.map((s, i) => {
        const g = trendGeom(i)
        return g.cx + ',' + g.y
      }).join(' ')
    })
    // 「最近文章表现」按数据日期倒序：先看最近发布/最近有数据的文章，而不是历史高阅读霸榜
    const dashboardTopArticles = computed(() => {
      return [...(analyticsArticles.value || [])]
        .sort((a, b) => String(b.metric_date || '').localeCompare(String(a.metric_date || ''))
          || Number(b.reads || 0) - Number(a.reads || 0))
        .slice(0, 5)
    })
    const dashboardRecentQueue = computed(() => (hotspotQueue.value || []).slice(0, 4))
    const dashboardRecentTasks = computed(() => (tasks.value || []).slice(0, Math.max(0, 6 - dashboardRecentQueue.value.length)))

    function dashboardPlatformWidth(reads) {
      const maxReads = Math.max(1, ...dashboardYesterdayPlatforms.value.map(item => Number(item.reads || 0)))
      return Math.max(6, Math.round(Number(reads || 0) / maxReads * 100)) + '%'
    }
    function findLocalArticle(id, title) {
      const target = Number(id || 0)
      if (target) {
        const found = (articles.value || []).find(a => Number(a.id) === target)
        if (found) return found
        if (articleCache.value[target]) return articleCache.value[target]
      }
      const text = String(title || '').trim()
      if (!text) return null
      return (articles.value || []).find(a => String(a.title || '').trim() === text) || null
    }
    function dashboardMetricArticle(item) {
      return findLocalArticle(item.article_id || item.matched_article_id, item.title)
    }
    async function openDashboardArticleAnalytics(item) {
      let article = dashboardMetricArticle(item)
      // 分页后手上只有当前页，热门文章可能在别的页上——按 id 单独取一次
      if (!article) article = await fetchArticleById(item.article_id || item.matched_article_id)
      if (!article) return showToast('未匹配到本地文章')
      await openArticleAnalytics(article, item.platform || '')
    }
    const filteredDiscoveryPlatforms = computed(() => {
      if (!discoveryGroupFilter.value) return discoveryPlatforms.value
      return discoveryPlatforms.value.filter(item => item.group === discoveryGroupFilter.value)
    })
	    const selectedDiscoveryPlatform = computed(() => {
	      return discoveryPlatforms.value.find(item => item.value === discoveryForm.value.platform) || null
	    })
	    const discoveryProgressSteps = computed(() => {
	      if (discoveryJob.value?.progress?.length) {
	        return discoveryJob.value.progress
	      }
	      if (discoveryResult.value?.progress?.length) {
	        return discoveryResult.value.progress
	      }
	      return [
	        { key: 'open', label: '打开页面', status: browsingDiscovery.value ? 'running' : (discoveryPosts.value.length ? 'done' : 'pending'), percent: browsingDiscovery.value ? 18 : 0 },
	        { key: 'browse', label: '真人浏览', status: browsingDiscovery.value ? 'pending' : (discoveryPosts.value.length ? 'done' : 'pending'), percent: browsingDiscovery.value ? 45 : 0 },
	        { key: 'extract', label: '提取帖子与媒体', status: discoveryPosts.value.length ? 'done' : 'pending', percent: discoveryPosts.value.length ? 82 : 0 },
	        { key: 'done', label: browsingDiscovery.value ? '进行中' : (discoveryPosts.value.length ? '完成' : '待开始'), status: browsingDiscovery.value ? 'running' : (discoveryPosts.value.length ? 'done' : 'pending'), percent: discoveryPosts.value.length ? 100 : 0 },
	      ]
	    })
	    const discoveryProgressPercent = computed(() => {
	      const steps = discoveryProgressSteps.value || []
	      const max = Math.max(0, ...steps.map(step => Number(step.percent || 0)))
	      if (browsingDiscovery.value) return Math.max(8, Math.min(99, max))
	      return discoveryPosts.value.length ? Math.max(max, 100) : max
	    })
	    const discoveryProgressLabel = computed(() => {
	      const job = discoveryJob.value || {}
	      if (browsingDiscovery.value && job.msg) {
	        const target = Number(job.target_count || discoveryForm.value.post_limit || 0)
	        const actual = Number(job.actual_count || discoveryPosts.value.length || 0)
	        return target ? `${job.msg}（${actual}/${target}）` : job.msg
	      }
	      if (browsingDiscovery.value) return '抓取中'
	      if (discoveryResult.value?.warnings?.length) return discoveryResult.value.warnings[0]
	      if (discoveryResult.value?.extract_result?.warning) return discoveryResult.value.extract_result.warning
	      if (discoveryResult.value?.translate_result?.translated_count) return '已翻译 ' + discoveryResult.value.translate_result.translated_count + ' 条'
	      if (discoveryResult.value?.browse_result?.state?.title) return discoveryResult.value.browse_result.state.title
	      return discoveryPosts.value.length ? '抓取完成' : '等待抓取'
	    })
	    const discoveryAnalysisPayload = computed(() => {
	      if (discoveryResult.value?.analysis_payload) return discoveryResult.value.analysis_payload
	      if (!discoveryPosts.value.length) return null
	      return buildDiscoveryAnalysisPayload()
	    })

    // ---- Toast ----
    const toast = ref({ show: false, msg: '' })
    function showToast(msg, ms) {
      toast.value = { show: true, msg }
      // 清掉上一个定时器：连着弹两条时，前一条的定时器会把后一条提前关掉
      clearTimeout(showToast._timer)
      showToast._timer = setTimeout(() => { toast.value.show = false },
                                   Math.max(1800, Number(ms) || 2500))
    }

    // ---- 通用请求 ----
	    function deferAppTask(task, delay = 0) {
	      const run = () => Promise.resolve().then(task).catch(e => console.warn('background task failed', e))
	      const schedule = () => {
	        if (typeof requestAnimationFrame === 'function') requestAnimationFrame(() => setTimeout(run, 0))
	        else setTimeout(run, 0)
	      }
	      if (delay > 0) setTimeout(schedule, delay)
	      else schedule()
	    }
	    async function runPageTasks(tasks, options = {}) {
	      const results = await Promise.allSettled(tasks.map(task => task()))
	      const failed = results.find(item => item.status === 'rejected')
	      if (!failed) return
	      const err = failed.reason || new Error('页面数据加载失败')
	      console.warn('page data load failed', err)
	      if (options.interactive !== false) showToast(err.message || '页面数据加载失败')
      throw err
    }
    async function loadTopicAnalysis(force = false) {
      topicLoading.value = true
      try {
        const data = await api('GET', '/topic/analyze' + (force ? '?force=1' : ''))
        topicAnalysis.value = data || {}
        const guides = (data && data.style_guide && data.style_guide.guides) || {}
        const gkeys = Object.keys(guides)
        if (!topicSelectedPlatform.value && gkeys.length) topicSelectedPlatform.value = gkeys[0]
        const plats = (data && data.platform_topics && data.platform_topics.platforms) || []
        if (!topicTopicsPlatform.value && plats.length) topicTopicsPlatform.value = plats[0].platform
      } catch (e) {
        showToast(e.message || '选题中心加载失败')
      } finally {
        topicLoading.value = false
      }
    }
    async function refreshTopicAnalysis() {
      await loadTopicAnalysis(true)
    }
    function topicPlatformName(p) {
      const m = {
        weixin: '微信公众号', baijiahao: '百家号', toutiao: '头条文章', toutiao_micro: '微头条',
        xiaohongshu: '小红书', zhihu: '知乎', bilibili: 'B站', douyin: '抖音', kuaishou: '快手',
      }
      return m[p] || p
    }
    // ── 选题偏向配置 ──────────────────────────────────────────────
    async function loadTopicPreferences() {
      try {
        const data = await api('GET', '/topic/preferences')
        topicPrefs.value = (data && data.preferences) || {}
        topicPrefsLoaded.value = true
        if (!topicPrefsPlatform.value) topicPrefsPlatform.value = 'weixin'
      } catch (e) {
        showToast(e.message || '选题偏向配置加载失败')
      }
    }
    function toggleTopicPrefsPanel() {
      topicPrefsPanelOpen.value = !topicPrefsPanelOpen.value
      if (topicPrefsPanelOpen.value && !topicPrefsLoaded.value) loadTopicPreferences()
    }
    function ensureTopicPrefCfg() {
      const p = topicPrefsPlatform.value
      if (!topicPrefs.value[p]) topicPrefs.value[p] = { preferred: [], avoided: [], note: '' }
      return topicPrefs.value[p]
    }
    const topicPrefsNote = computed({
      get: () => (topicPrefs.value[topicPrefsPlatform.value] || {}).note || '',
      set: v => { ensureTopicPrefCfg().note = v },
    })
    function addTopicPrefTag(kind) {
      const v = (topicPrefInput.value[kind] || '').trim().replace(/[，,、]/g, '')
      if (!v) return
      const cfg = ensureTopicPrefCfg()
      const other = kind === 'preferred' ? 'avoided' : 'preferred'
      if ((cfg[kind] || []).includes(v) || (cfg[other] || []).includes(v)) {
        showToast('该方向已在列表中')
        return
      }
      if ((cfg[kind] || []).length >= 8) return showToast('每个平台每个方向最多 8 个')
      cfg[kind].push(v)
      topicPrefInput.value[kind] = ''
    }
    function removeTopicPrefTag(kind, idx) {
      const cfg = topicPrefs.value[topicPrefsPlatform.value]
      if (cfg && cfg[kind]) cfg[kind].splice(idx, 1)
    }
    async function saveTopicPreferences() {
      topicPrefsSaving.value = true
      try {
        const data = await api('POST', '/topic/preferences', { preferences: topicPrefs.value })
        topicPrefs.value = (data && data.preferences) || {}
        showToast('选题偏向已保存，正在重新生成选题建议')
        topicPrefsPanelOpen.value = false
        await refreshTopicAnalysis()
      } catch (e) {
        showToast(e.message || '保存失败')
      } finally {
        topicPrefsSaving.value = false
      }
    }

    // ── 手动选题：挑热点 / 输入主题匹配 ──────────────────────────────
    // 与上面的「选题偏向」不是一回事：偏向只影响 AI 生成的建议文本，
    // 这里选中的主题会直接写进每日发布任务的 preferred_topics，自动成稿时排最前。
    const topicMode = ref('ai')
    const tmMaxSelected = 30
    // 偏好话题只支持这几个可发布平台（与后端 HOTSPOT_PUBLISH_PLATFORMS 一致）
    const tmPlatforms = [
      { value: 'baijiahao', label: '百家号' },
      { value: 'weixin', label: '微信公众号' },
      { value: 'toutiao', label: '头条文章' },
      { value: 'toutiao_micro', label: '微头条' },
    ]
    const tmPlatform = ref('baijiahao')
    const tmQuery = ref('')
    const tmMatching = ref(false)
    const tmMatches = ref([])
    const tmPool = ref([])
    const tmPoolLoading = ref(false)
    const tmPoolFilter = ref('')
    const tmSelected = ref([])
    const tmCustomTitle = ref('')
    const tmSaving = ref(false)
    const tmMatchMeta = ref({ message: '', source: '', candidates: 0 })
    const tmPreferredCounts = ref({})
    const tmPreferredLoaded = ref(false)
    const tmPlatformLabel = computed(() => (tmPlatforms.find(p => p.value === tmPlatform.value) || {}).label || tmPlatform.value)
    // 有关键词就看匹配结果，没关键词就看热点池；之上再叠一层本地标题过滤
    const tmVisible = computed(() => {
      const base = tmQuery.value ? tmMatches.value : tmPool.value
      const kw = tmPoolFilter.value.trim().toLowerCase()
      if (!kw) return base
      return base.filter(h => (h.title || '').toLowerCase().includes(kw))
    })
    function switchTopicMode(mode) {
      topicMode.value = mode
      if (mode === 'manual') {
        if (!tmPool.value.length) loadTmPool()
        if (!tmPreferredLoaded.value) loadTmPreferredCounts()
      }
    }
    function tmKeyOf(item) {
      return (item.id != null ? 'i' + item.id : '') + '|' + (item.title || '').trim()
    }
    function isTmSelected(h) {
      const k = tmKeyOf(h)
      return tmSelected.value.some(s => tmKeyOf(s) === k)
    }
    function toggleTmSelect(h) {
      const k = tmKeyOf(h)
      const idx = tmSelected.value.findIndex(s => tmKeyOf(s) === k)
      if (idx >= 0) { tmSelected.value.splice(idx, 1); return }
      if (tmSelected.value.length >= tmMaxSelected) return showToast('最多选 ' + tmMaxSelected + ' 条')
      tmSelected.value.push({ id: h.id != null ? h.id : null, title: (h.title || '').trim() })
    }
    function removeTmSelected(i) { tmSelected.value.splice(i, 1) }
    function clearTmSelected() { tmSelected.value = [] }
    function addTmCustom() {
      const t = tmCustomTitle.value.trim()
      if (!t) return
      if (tmSelected.value.some(s => (s.title || '').trim() === t)) return showToast('已在已选列表里')
      if (tmSelected.value.length >= tmMaxSelected) return showToast('最多选 ' + tmMaxSelected + ' 条')
      tmSelected.value.push({ id: null, title: t })
      tmCustomTitle.value = ''
    }
    // query 为空 → 后端只按热度回热点池；有 query → 本地 n-gram + LLM 语义匹配
    async function fetchMatchedHotspots(payload) {
      return api('POST', '/topic/match-hotspots', Object.assign({ hours: 72 }, payload))
    }
    async function loadTmPool() {
      if (tmPoolLoading.value) return
      tmPoolLoading.value = true
      try {
        const data = await fetchMatchedHotspots({ query: '', limit: 120 })
        tmPool.value = (data && data.items) || []
      } catch (e) {
        showToast(e.message || '热点池加载失败')
      } finally {
        tmPoolLoading.value = false
      }
    }
    async function matchTopics() {
      const q = tmQuery.value.trim()
      if (!q) return resetTmSearch()
      tmMatching.value = true
      try {
        const data = await fetchMatchedHotspots({ query: q, limit: 30 })
        tmMatches.value = (data && data.items) || []
        tmMatchMeta.value = {
          message: (data && data.message) || '',
          source: (data && data.source) || '',
          candidates: (data && data.candidates) || 0,
        }
      } catch (e) {
        tmMatches.value = []
        tmMatchMeta.value = { message: e.message || '匹配失败', source: '', candidates: 0 }
      } finally {
        tmMatching.value = false
      }
    }
    function resetTmSearch() {
      tmQuery.value = ''
      tmMatches.value = []
      tmMatchMeta.value = { message: '', source: '', candidates: 0 }
      if (!tmPool.value.length) loadTmPool()
    }
    async function loadTmPreferredCounts() {
      try {
        const data = await api('GET', '/daily-pipeline/config')
        const tasks = (data && data.config && data.config.tasks) || {}
        const out = {}
        Object.keys(tasks).forEach(k => { out[k] = (tasks[k].preferred_topics || []).length })
        tmPreferredCounts.value = out
        tmPreferredLoaded.value = true
      } catch (e) {
        // 只是平台 tab 上的角标，拿不到就不显示
      }
    }
    function tmCountFor(p) { return tmPreferredCounts.value[p] || 0 }
    async function saveTmToPreferred() {
      if (!tmSelected.value.length) return
      tmSaving.value = true
      try {
        const data = await api('POST', '/daily-pipeline/preferred-topics', {
          platform: tmPlatform.value,
          add: tmSelected.value.map(s => ({ id: s.id, title: s.title })),
        })
        const list = (data && data.preferred_topics) || []
        tmPreferredCounts.value[tmPlatform.value] = list.length
        const n = tmSelected.value.length
        tmSelected.value = []
        showToast('已保存 ' + n + ' 条到「' + tmPlatformLabel.value + '」偏好话题（共 ' + list.length + ' 条）')
      } catch (e) {
        showToast(e.message || '保存失败')
      } finally {
        tmSaving.value = false
      }
    }
    // 保存前先干跑一次选题：用「该平台已保存的偏好 + 当前已选」合并后的配置去预览，
    // 看到的才是保存后的真实效果（后端只读，不写库、不成稿）。
    const tmPreviewing = ref(false)
    const tmPreview = ref(null)
    watch(() => tmPlatform.value, () => { tmPreview.value = null })
    async function previewTmPick() {
      tmPreviewing.value = true
      try {
        const cur = await api('GET', '/daily-pipeline/preferred-topics?platform=' + tmPlatform.value)
        const merged = ((cur && cur.preferred_topics) || []).concat(
          tmSelected.value.map(s => ({ id: s.id, title: s.title })))
        const data = await api('POST', '/daily-pipeline/preview-pick', {
          platform: tmPlatform.value,
          preferred_topics: merged,
          use_glm_check: false,
        })
        const picked = (data && data.picked) || {}
        tmPreview.value = {
          title: picked.title || '',
          platform_label: picked.platform_label || '',
          heat_score: picked.heat_score || 0,
          pref_exact: !!picked.pref_exact,
          reason: (data && data.reason) || '',
        }
      } catch (e) {
        tmPreview.value = null
        showToast(e.message || '预览失败')
      } finally {
        tmPreviewing.value = false
      }
    }
    async function loadPageDataNow(key, options = {}) {
	      if (key === 'dashboard') {
	        await runPageTasks([
	          loadSystemStatus,
	          loadAccounts,
	          loadPlatforms,
	          loadArticles,
	          loadTasks,
	          loadHotspotQueue,
	        ], options)
	        queuePageDataLoad('dashboardAnalytics', 900, { interactive: false })
	        return
	      }
	      if (key === 'dashboardAnalytics') {
	        await loadAnalytics()
	        return
	      }
	      if (key === 'accounts') {
	        // 发现（热帖抓取）并入本 tab，平台清单也得跟着账号一起加载
	        await runPageTasks([loadAccounts, loadPlatforms, loadDiscoveryPlatforms], options)
	        return
	      }
	      if (key === 'articles') {
	        await loadArticles()
	        // 停在「发帖任务」子 tab 时进来，顺手把它那份数据也拉上
	        if (pubHistoryTab.value === 'tasks') {
	          await runPageTasks([loadTasks, loadHotspotQueue], options)
	        }
	        return
	      }
	      if (key === 'materials') {
	        await loadMaterials()
	        return
	      }
	      if (key === 'tasks') {
	        await runPageTasks([loadTasks, loadHotspotQueue, loadArticles], options)
	        return
	      }
      if (key === 'hotspots') {
        await runPageTasks([loadSettings, loadHotspots, loadHotspotQueue, loadNewsnowSources], options)
        if (!selectedNewsnowSource.value) {
          const first = newsnowSources.value.find(s => !s.disabled)
          if (first) selectedNewsnowSource.value = first.id
        }
        // 进入热点挖掘 tab：聚合模式固定首个源并预加载所有源；单源模式加载选中源
        if (newsnowMode.value === 'aggregate') {
          if (!pinnedSourceId.value) {
            const first = newsnowSources.value.find(s => !s.disabled)
            if (first) pinnedSourceId.value = first.id
          }
          preloadAllSourceDetails()
        } else if (selectedNewsnowSource.value) {
          if (!newsnowHotItems.value.length) await loadNewsnowHot()
        }
        return
      }
	      if (key === 'analytics') {
	        await runPageTasks([loadArticles, loadAnalytics], options)
	        maybeAutoSyncAnalytics()
	        return
	      }
      if (key === 'style') {
        await runPageTasks([loadSettings, loadNewsnowSources, loadStyleTopics, loadPlatformLlm, loadStyleHistory], options)
        restoreStyleTestCache()
        resumeStyleTestIfRunning()
        if (!styleHotspotSourceId.value) {
          const list = styleHotspotSourceList.value
          const first = list.find(s => s.id === pinnedSourceId.value) || list[0]
          if (first) styleHotspotSourceId.value = first.id
        }
        if (styleHotspotSourceId.value) fetchSourceDetail(styleHotspotSourceId.value)
        return
      }
      if (key === 'topic') {
        await runPageTasks([loadTopicAnalysis, loadTopicPreferences, loadDirectionData], options)
        return
      }
      if (key === 'xhs_fav') {
        await runPageTasks([loadXhsFavStatus, loadXhsFavList], options)
        return
      }
      if (key === 'settings') {
        await runPageTasks([loadSystemStatus, loadSettings, loadNewsnowSources, loadPlatformLlm, loadRiskRules], options)
      }
	    }
	    function queuePageDataLoad(key, delay = 0, options = {}) {
	      if (!key || pageDataLoaded.has(key) || pageDataLoading.has(key)) return
	      pageDataLoading.add(key)
	      deferAppTask(async () => {
	        try {
	          await loadPageDataNow(key, options)
	          pageDataLoaded.add(key)
	        } catch(e) {
	          if (options.interactive === false) console.warn(`lazy load ${key} failed`, e)
	        } finally {
	          pageDataLoading.delete(key)
	        }
	      }, delay)
	    }

	    // ---- 账号 ----
    const showAddAccount = ref(false)
    const newAccount = ref({ platform: '', nickname: '', username: '' })

    async function loadAccounts() {
      accounts.value = await api('GET', '/accounts')
      loadLoginStates()                 // cookie 判定另走一条请求，别拖慢账号列表
      loadAccountProfiles()             // 账号身份（头像/昵称/平台 id）读缓存，不碰 Chrome
      if (redditGrowthMode.value) {
        loadRedditGrowth(redditGrowthAccount.value?.id || '', { silent: true }).catch(e => console.warn('load reddit growth failed', e))
      }
    }
    // 账号身份：缓存在后端 app_settings 里，刷新才去平台页现拉
    const accountProfiles = ref({})
    const accountProfileSupported = ref([])
    const accountProfileSyncing = ref('')
    async function loadAccountProfiles() {
      try {
        const data = await api('GET', '/accounts/profiles')
        accountProfiles.value = data.profiles || {}
        accountProfileSupported.value = data.supported || []
      } catch(e) { /* 拿不到就不显示，不影响账号列表 */ }
    }
    function accountProfile(a) {
      return accountProfiles.value[a.platform] || null
    }
    function accountProfileSupportedFor(a) {
      return (accountProfileSupported.value || []).includes(a.platform)
    }
    async function refreshAccountProfile(a) {
      accountProfileSyncing.value = a.platform
      try {
        const res = await api('POST', '/accounts/profiles/refresh', { platform: a.platform })
        accountProfiles.value = res.profiles || accountProfiles.value
        const one = (res.results || [])[0] || {}
        showToast(one.ok ? `已更新 ${a.platform_name}：${one.nickname}` : (one.reason || '没取到账号信息'))
      } catch(e) { showToast(e.message) } finally {
        accountProfileSyncing.value = ''
      }
    }
    async function loadPlatforms() {
      platforms.value = await api('GET', '/accounts/platforms')
      if (redditGrowthMode.value && !redditGrowthAccount.value?.id) {
        loadRedditGrowth('', { silent: true }).catch(e => console.warn('load reddit growth failed', e))
      }
    }
    // ── 账号详情（点平台图标 → 卡片下方展开）────────────────────────────
    // 账号信息直接复用已有数据（accounts / profiles / login-center），
    // 只有 Cookie 是新接口：存 platform_cookies 表，供后续爬取使用。
    const accountDetailPlatform = ref('')
    const accountDetail = computed(() => accountCards.value.find(a => a.platform === accountDetailPlatform.value) || null)
    const accountCookieInfo = ref(null)
    const accountCookieDraft = ref('')
    const accountCookieBusy = ref(false)
    // 已存 Cookie 的读取状态：idle / loading / ok / error
    // 为什么要单独一个状态：info 为 null 既可能是「真没存」也可能是「还没读回来/读失败」，
    // 一律显示「未保存」会让用户以为数据丢了（2026-10-20 的误报就这么来的）。
    const accountCookieState = ref('idle')
    // 「测试」按钮的结果：state = pending/ok/bad/unknown，text 直接展示给用户
    const accountCookieTest = ref(null)
    function cookieTestState(valid) {
      return valid === true ? 'ok' : (valid === false ? 'bad' : 'unknown')
    }
    function selectAccountPlatform(a) {
      if (accountDetailPlatform.value === a.platform) {
        // 再点同一个平台 = 收起；但**没读成功过**的时候改成重读，
        // 否则一次请求抖动就让面板永远停在空状态，只能刷新页面才能恢复。
        if (accountCookieState.value === 'ok') {
          accountDetailPlatform.value = ''
          return
        }
        loadAccountCookie(a.platform)
        return
      }
      accountDetailPlatform.value = a.platform
      accountCookieInfo.value = null
      accountCookieDraft.value = ''
      accountCookieTest.value = null
      loadAccountCookie(a.platform)
      // 点在下面那一排海外平台时面板可能落在可视区外，滚一下（用 nearest，别把页面顶飞）
      nextTick(() => {
        const el = document.querySelector('.account-detail')
        if (el && el.scrollIntoView) el.scrollIntoView({ block: 'nearest', behavior: 'smooth' })
      })
    }
    async function loadAccountCookie(platform, retry = 1) {
      accountCookieState.value = 'loading'
      // 账号页并发请求多（各平台探测、热榜、日志轮询），浏览器连接池排满时这条能等很久；
      // 超过 15s 就判失败走 error 态，让用户能点重试，而不是无限「读取中」。
      const ctl = (typeof AbortController !== 'undefined') ? new AbortController() : null
      const timer = ctl ? setTimeout(() => ctl.abort(), 15000) : null
      try {
        const res = await api('GET', '/accounts/cookie?platform=' + encodeURIComponent(platform),
                              null, ctl ? ctl.signal : undefined)
        if (accountDetailPlatform.value !== platform) return   // 期间切了平台，别把旧结果盖上去
        accountCookieInfo.value = res
        accountCookieState.value = 'ok'
      } catch (e) {
        const aborted = e && (e.name === 'AbortError' || /abort/i.test(e.message || ''))
        if (retry > 0 && !aborted) {                           // 子应用刚重启时第一个请求容易失败，重试一次
          setTimeout(() => loadAccountCookie(platform, retry - 1), 600)
          return
        }
        if (accountDetailPlatform.value !== platform) return
        accountCookieInfo.value = null
        accountCookieState.value = 'error'
      } finally {
        if (timer) clearTimeout(timer)
      }
    }
    function retryLoadAccountCookie() {
      if (accountDetailPlatform.value) loadAccountCookie(accountDetailPlatform.value)
    }
    async function saveAccountCookie() {
      const platform = accountDetailPlatform.value
      const cookie = accountCookieDraft.value.trim()
      if (!platform) return
      if (!cookie) return showToast('先粘一段 Cookie 进来')
      accountCookieBusy.value = true
      try {
        const res = await api('POST', '/accounts/cookie', { platform, cookie })
        accountCookieInfo.value = res
        accountCookieState.value = 'ok'
        accountCookieTest.value = null      // 换了新 Cookie，旧的测试结论作废
        accountCookieDraft.value = ''
        showToast(res.msg || '已保存')
      } catch (e) { showToast(e.message) } finally {
        accountCookieBusy.value = false
      }
    }
    async function clearAccountCookie() {
      const platform = accountDetailPlatform.value
      if (!platform) return
      if (!confirm('清除这个平台已保存的 Cookie？')) return
      accountCookieBusy.value = true
      try {
        const res = await api('DELETE', '/accounts/cookie?platform=' + encodeURIComponent(platform))
        await loadAccountCookie(platform)
        showToast(res.msg || '已清除')
      } catch (e) { showToast(e.message) } finally {
        accountCookieBusy.value = false
      }
    }
    // 「测试」：拿这段 Cookie 真去请求一次平台接口，看还能不能登录
    // （关键项齐全 ≠ 还有效，web_session 这种几周就掉）
    async function testAccountCookie() {
      const platform = accountDetailPlatform.value
      if (!platform) return
      const draft = accountCookieDraft.value.trim()
      accountCookieBusy.value = true
      accountCookieTest.value = {
        state: 'pending',
        text: draft ? '正在用输入框里这段 Cookie 请求平台…' : '正在用已保存的 Cookie 请求平台…',
      }
      try {
        const res = await api('POST', '/accounts/cookie/test', { platform, cookie: draft })
        if (!res || res.ok === false) {
          accountCookieTest.value = { state: 'unknown', text: (res && res.msg) || '测试失败' }
          return
        }
        const tail = res.ms ? ` · ${res.ms}ms` : ''
        const fromSaved = res.source === 'saved' ? ' · 测的是已保存那份' : ''
        if (res.supported === false || res.valid === null || res.valid === undefined) {
          accountCookieTest.value = { state: 'unknown', text: (res.msg || '判不出来') + tail }
          return
        }
        const who = res.who ? `（${res.who}）` : ''
        accountCookieTest.value = {
          state: cookieTestState(res.valid),
          text: (res.valid ? '有效' : '已失效') + who + ' · ' + (res.msg || '') + fromSaved + tail,
        }
        showToast(res.valid ? 'Cookie 有效' : 'Cookie 已失效')
      } catch (e) {
        accountCookieTest.value = { state: 'unknown', text: e.message || '测试失败' }
      } finally {
        accountCookieBusy.value = false
      }
    }
    async function fillCookieFromBrowser() {
      const platform = accountDetailPlatform.value
      if (!platform) return
      accountCookieBusy.value = true
      try {
        const res = await api('GET', '/accounts/cookie/live?platform=' + encodeURIComponent(platform))
        if (res && res.ok && res.cookie) {
          accountCookieDraft.value = res.cookie      // 失败时别把用户已经粘了一半的内容冲掉
          showToast(`已读取 ${res.count} 项，确认后点保存`)
        } else {
          showToast((res && res.msg) || '没读到浏览器 Cookie')
        }
      } catch (e) { showToast(e.message) } finally {
        accountCookieBusy.value = false
      }
    }
    async function loadDiscoveryPlatforms() {
      try {
        const data = await api('GET', '/discovery/platforms')
        discoveryGroups.value = data.groups || discoveryGroups.value
        discoveryPlatforms.value = data.items || []
        if (!discoveryPlatforms.value.find(item => item.value === discoveryForm.value.platform)) {
          discoveryForm.value.platform = (discoveryPlatforms.value[0] || {}).value || ''
        }
      } catch(e) {
        showToast(e.message)
      }
    }
	    function stopDiscoveryJobPolling() {
	      if (discoveryJobTimer) {
	        clearTimeout(discoveryJobTimer)
	        discoveryJobTimer = null
	      }
	    }
	    function applyDiscoveryJobSnapshot(data, target) {
	      if (!data) return
	      // 有实时任务数据回来 = 看的是最新结果，不再是历史快照
	      discoverySnapshot.value = null
	      discoveryJob.value = data
	      const result = data.result || null
	      const livePosts = data.posts || result?.posts || result?.extract_result?.posts || []
	      if (Array.isArray(livePosts)) {
	        discoveryPosts.value = sortDiscoveryPosts(livePosts, target)
	      }
	      discoveryResult.value = result || {
	        ok: true,
	        platform: data.platform || target,
	        progress: data.progress || [],
	        posts: livePosts,
	        target_count: data.target_count,
	        actual_count: data.actual_count,
	        msg: data.msg,
	      }
	      if (result) discoveryResult.value = result
	    }
	    async function pollDiscoveryJob(jobId, target) {
	      if (!jobId) return
	      try {
	        const data = await api('GET', `/discovery/jobs/${encodeURIComponent(jobId)}`)
	        if (discoveryJob.value?.job_id && discoveryJob.value.job_id !== jobId) return
	        applyDiscoveryJobSnapshot(data, target)
	        if (data.status === 'done') {
	          stopDiscoveryJobPolling()
	          browsingDiscovery.value = false
	          discoveryDetailMode.value = true
	          saveCurrentDiscoveryPlatformState()
	          showToast((data.result?.warnings && data.result.warnings[0]) || data.result?.msg || data.msg || '发现流浏览抓取完成')
	          return
	        }
	        if (data.status === 'error') {
	          stopDiscoveryJobPolling()
	          browsingDiscovery.value = false
	          showToast(data.error || data.msg || '抓取失败')
	          return
	        }
	        discoveryJobTimer = setTimeout(() => pollDiscoveryJob(jobId, target), 1200)
	      } catch(e) {
	        stopDiscoveryJobPolling()
	        browsingDiscovery.value = false
	        showToast(e.message)
	      }
	    }
	    function saveCurrentDiscoveryPlatformState() {
	      const key = discoveryForm.value.platform
	      if (!key) return
	      discoveryResultsByPlatform.value = {
	        ...discoveryResultsByPlatform.value,
	        [key]: {
	          result: discoveryResult.value,
	          posts: Array.isArray(discoveryPosts.value) ? discoveryPosts.value.slice() : [],
	          analysis: discoveryAnalysis.value,
	          expanded: { ...(discoveryExpandedPosts.value || {}) },
	        },
	      }
	      persistDiscoveryCache()
	    }
	    function persistDiscoveryCache() {
	      try {
	        let snapshot = JSON.parse(JSON.stringify(discoveryResultsByPlatform.value || {}))
	        // 容量超限时，逐步移除 frame_data_url（base64 截图占空间最大）
	        let attempts = 0
	        while (attempts < 3) {
	          try {
	            localStorage.setItem('discovery_cache_v1', JSON.stringify(snapshot))
	            return
	          } catch(_) {
	            // 移除所有 frame_data_url 后重试
	            for (const k of Object.keys(snapshot)) {
	              const posts = snapshot[k]?.posts
	              if (!Array.isArray(posts)) continue
	              for (const p of posts) {
	                const items = p?.media_items
	                if (!Array.isArray(items)) continue
	                for (const m of items) {
	                  if (m?.frame_data_url) { m.frame_data_url = ''; m._frame_stripped = true }
	                }
	              }
	            }
	            attempts++
	          }
	        }
	      } catch(_) {}
	    }
	    function activateDiscoveryPlatform(platform) {
	      const target = platform || discoveryForm.value.platform
	      if (!target) return
	      if (target !== discoveryForm.value.platform) saveCurrentDiscoveryPlatformState()
	      if (target !== discoveryForm.value.platform) {
	        stopDiscoveryJobPolling()
	        browsingDiscovery.value = false
	        discoveryJob.value = null
	      }
	      discoveryForm.value.platform = target
	      const cached = discoveryResultsByPlatform.value[target]
	      discoveryResult.value = cached?.result || null
	      discoveryPosts.value = Array.isArray(cached?.posts) ? cached.posts.slice() : []
	      discoveryAnalysis.value = cached?.analysis || null
	      discoveryExpandedPosts.value = cached?.expanded ? { ...cached.expanded } : {}
	      styleCopyPost.value = null
	    }
	    function selectDiscoveryPlatform(platform) {
	      activateDiscoveryPlatform(platform)
	    }
    // 该平台在发现流里有没有配置抓取入口（没有就不给账号卡挂「发现热帖」按钮）
    function hasDiscovery(platform) {
      return discoveryPlatforms.value.some(item => item.value === platform)
    }
	    function openDiscoveryDetail(platform) {
	      selectDiscoveryPlatform(platform)
	      discoveryDetailMode.value = true
	      scrollContentTop()
	    }
	    function closeDiscoveryDetail() {
	      saveCurrentDiscoveryPlatformState()
	      discoveryDetailMode.value = false
	      styleCopyPost.value = null
	      scrollContentTop()
	    }
		    function toggleDiscoveryAside(panel) {
		      if (!['analysis', 'style', 'history'].includes(panel)) return
		      activeDiscoveryAside.value = activeDiscoveryAside.value === panel ? '' : panel
		      if (activeDiscoveryAside.value === 'history') loadDiscoveryHistory()
		    }
	    // ---- 抓取历史（后端 discovery_snapshots 表，重启不丢、每轮一份）----
	    const discoveryHistory = ref([])
	    const discoveryHistoryLoading = ref(false)
	    const discoveryHistoryPlatform = ref('all')
	    const discoveryHistoryTotal = ref(0)
	    const discoverySnapshot = ref(null)   // 当前正在回看的历史快照（null = 看最新结果）
	    async function loadDiscoveryHistory() {
	      discoveryHistoryLoading.value = true
	      try {
	        const platform = discoveryHistoryPlatform.value === 'all' ? '' : discoveryHistoryPlatform.value
	        const data = await api('GET', '/discovery/history?limit=50' + (platform ? '&platform=' + encodeURIComponent(platform) : ''))
	        discoveryHistory.value = data.items || []
	        discoveryHistoryTotal.value = data.total || 0
	      } catch(e) {
	        showToast(e.message)
	      } finally {
	        discoveryHistoryLoading.value = false
	      }
	    }
	    function openDiscoveryHistory() {
	      activeDiscoveryAside.value = 'history'
	      loadDiscoveryHistory()
	    }
	    async function openDiscoverySnapshot(item) {
	      if (!item || !item.id) return
	      try {
	        const data = await api('GET', '/discovery/history/' + item.id)
	        const snap = data.item || {}
	        discoverySnapshot.value = snap
	        discoveryPosts.value = sortDiscoveryPosts(snap.posts || [], snap.platform || discoveryForm.value.platform)
	        discoveryResult.value = {
	          ok: true,
	          snapshot: true,
	          platform: snap.platform,
	          msg: snap.msg,
	          target_count: snap.target_count,
	          actual_count: snap.actual_count,
	          shortfall: snap.shortfall,
	          filter_result: snap.filter_result || null,
	          warnings: snap.warnings || [],
	          progress: [],
	          posts: snap.posts || [],
	        }
	        discoveryAnalysis.value = null
	        styleCopyPost.value = null
	        discoveryExpandedPosts.value = {}
	        discoveryDetailMode.value = true
	        showToast('已载入 ' + (snap.created_at || '') + ' 的快照（' + discoveryPosts.value.length + ' 条）')
	      } catch(e) {
	        showToast(e.message)
	      }
	    }
	    function backToLiveDiscovery() {
	      discoverySnapshot.value = null
	      activateDiscoveryPlatform(discoveryForm.value.platform)
	    }
	    async function deleteDiscoverySnapshot(item) {
	      if (!item || !item.id) return
	      if (!window.confirm('删除这条历史快照？' + (item.created_at || '') + ' · ' + (item.post_count || 0) + ' 条')) return
	      try {
	        await api('DELETE', '/discovery/history/' + item.id)
	        if (discoverySnapshot.value && discoverySnapshot.value.id === item.id) {
	          discoverySnapshot.value = null
	          activateDiscoveryPlatform(discoveryForm.value.platform)
	        }
	        showToast('已删除')
	        loadDiscoveryHistory()
	      } catch(e) {
	        showToast(e.message)
	      }
	    }
	    async function clearDiscoveryHistory() {
	      const platform = discoveryHistoryPlatform.value === 'all' ? '' : discoveryHistoryPlatform.value
	      const label = platform ? '该平台' : '全部平台'
	      if (!window.confirm('清空' + label + '的抓取历史？此操作不可恢复')) return
	      try {
	        await api('DELETE', '/discovery/history' + (platform ? '?platform=' + encodeURIComponent(platform) : ''))
	        discoverySnapshot.value = null
	        showToast('历史已清空')
	        loadDiscoveryHistory()
	      } catch(e) {
	        showToast(e.message)
	      }
	    }
	    function discoverySnapshotLabel(snap) {
	      if (!snap) return ''
	      const bits = [snap.created_at || '']
	      if (snap.browser_mode) bits.push(snap.browser_mode === 'headed' ? '有头' : (snap.browser_mode === 'hidden' ? '隐藏' : '无头'))
	      if (snap.risk_level) bits.push('风控 ' + snap.risk_level)
	      return bits.filter(Boolean).join(' · ')
	    }
		    function discoveryPostKey(post) {
	      return String((post && (post.url || post.title || post.rank)) || '')
	    }
	    function discoveryPostText(post) {
	      if (!post) return ''
	      const main = String(post.source_text || post.snippet || '').trim()
	      const captions = Array.isArray(post.image_captions) ? post.image_captions.map(item => String(item || '').trim()).filter(Boolean) : []
	      return [main, ...captions].filter(Boolean).join('\n').trim()
	    }
	    function isDiscoveryPostExpanded(post) {
	      const key = discoveryPostKey(post)
	      return !!(key && discoveryExpandedPosts.value[key])
	    }
	    function discoveryPostCanToggle(post) {
	      return discoveryPostText(post).length > 100
	    }
		    function discoveryPostPreview(post) {
		      const text = discoveryPostText(post)
		      if (!text || isDiscoveryPostExpanded(post) || text.length <= 100) return text
		      return text.slice(0, 100).trimEnd() + '...'
		    }
		    function mediaPreviewSrc(media) {
		      if (!media) return ''
		      const isVideo = String(media.type || '').toLowerCase() === 'video'
		      const candidates = isVideo
		        ? [media.frame_data_url, media.poster, media.thumbnail_url, media.thumb_url]
		        : [media.frame_data_url, media.poster, media.url, media.thumbnail_url, media.thumb_url]
		      for (const raw of candidates) {
		        const src = String(raw || '').trim()
		        if (!src) continue
		        if (src.startsWith('data:image/')) return src
		        if (src.startsWith('blob:')) continue
		        if (/\/@[^/]+\/video\/\d+/.test(src) || /\/video\/\d+/.test(src)) continue
		        if (/\.(mp4|m3u8|mov|webm)(\?|#|$)/i.test(src)) continue
		        if (/^https?:\/\//i.test(src)) return src
		      }
		      return ''
		    }
	    function toggleDiscoveryPostExpand(post) {
	      const key = discoveryPostKey(post)
	      if (!key) return
	      discoveryExpandedPosts.value = { ...discoveryExpandedPosts.value, [key]: !discoveryExpandedPosts.value[key] }
	      saveCurrentDiscoveryPlatformState()
	    }
		    function sortDiscoveryPosts(posts, platform = '') {
		      const list = Array.isArray(posts) ? posts.slice() : []
		      if (platform === 'toutiao' || platform === 'tiktok') {
		        list.sort((a, b) =>
		          Number(b?.reads ?? -1) - Number(a?.reads ?? -1) ||
		          Number(b?.score ?? -1) - Number(a?.score ?? -1) ||
		          Number(b?.comments ?? -1) - Number(a?.comments ?? -1) ||
		          Number(b?.shares ?? -1) - Number(a?.shares ?? -1)
		        )
		        list.forEach((item, idx) => { if (item) item.rank = idx + 1 })
		      }
		      return list
	    }
	    function discoveryMetricText(value) {
	      if (value == null || value === '') return ''
	      return numFmt(value)
	    }
	    function discoveryDedupeKey(post) {
	      if (!post) return ''
	      if (post.identity_key) return String(post.identity_key)
	      if (post.url) return String(post.url).split('?')[0].replace(/\/$/, '')
	      const title = String(post.title || post.source_text || post.snippet || '').trim().slice(0, 120)
	      const author = String(post.author || '').trim()
	      return [discoveryForm.value.platform, author, title].filter(Boolean).join(':')
	    }
	    function discoveryVideoId(post) {
	      const raw = [post?.url, post?.identity_key].map(v => String(v || '')).join(' ')
	      const match = raw.match(/\/video\/(\d{8,25})|tiktok-video:[^:|]+:(\d{8,25})/i)
	      return match ? (match[1] || match[2] || '') : ''
	    }
	    function discoverySubreddit(post) {
	      const community = String(post?.community || '').trim()
	      if (/^r\//i.test(community)) return community.slice(2)
	      const url = String(post?.url || '')
	      const match = url.match(/\/r\/([^/]+)/i)
	      return match ? match[1] : ''
	    }
	    function buildDiscoveryAnalysisItem(post, index, capturedAt) {
	      const platform = post?.platform || discoveryForm.value.platform || ''
	      const score = post?.score ?? null
	      const comments = post?.comments ?? null
	      const shares = post?.shares ?? null
	      const reads = post?.reads ?? null
	      const followers = post?.author_followers ?? null
	      const item = {
	        rank: post?.rank || index + 1,
	        id: post?.identity_key || discoveryDedupeKey(post),
	        dedupe_key: discoveryDedupeKey(post),
	        platform,
	        url: post?.url || '',
	        title: post?.title || '',
	        author: post?.author || '',
	        author_id: post?.author_id || post?.author_unique_id || '',
	        author_url: post?.author_url || '',
	        community: post?.community || '',
	        created_at: post?.created_at || '',
	        captured_at: capturedAt,
	        content_type: post?.content_type || '',
	        source_text: post?.source_text || post?.snippet || post?.raw_text || '',
	        snippet: post?.snippet || '',
	        raw_text: post?.raw_text || '',
	        image_captions: Array.isArray(post?.image_captions) ? post.image_captions : [],
	        post_tags: Array.isArray(post?.post_tags) ? post.post_tags : [],
	        metrics: {
	          likes: score,
	          comments,
	          shares,
	          plays: reads,
	          reads,
	          author_followers: followers,
	        },
	        metrics_text: {
	          likes: discoveryMetricText(score),
	          comments: discoveryMetricText(comments),
	          shares: discoveryMetricText(shares),
	          plays: discoveryMetricText(reads),
	          reads: discoveryMetricText(reads),
	          author_followers: discoveryMetricText(followers),
	        },
	        media_items: (Array.isArray(post?.media_items) ? post.media_items : []).map(media => ({
	          type: media?.type || 'image',
	          url: media?.url || '',
	          poster: media?.poster || media?.thumbnail_url || media?.thumb_url || '',
	          alt: media?.alt || '',
	          caption: media?.caption || '',
	          has_frame: Boolean(media?.frame_data_url),
	        })),
	        detail_fetched: Boolean(post?.detail_fetched),
	        translation: post?.translation || '',
	        language: post?.language || post?.detected_language || '',
	      }
	      if (platform === 'reddit') {
	        item.subreddit = discoverySubreddit(post)
	        item.post_kind = post?.post_kind || post?.content_type || ''
	        item.permalink = post?.permalink || post?.url || ''
	        item.upvotes = score
	        item.comment_count = comments
	        item.is_promoted = Boolean(post?.is_promoted || post?.promoted)
	        item.detail_text_fetched = Boolean(post?.detail_fetched && item.source_text)
	      }
	      if (platform === 'tiktok') {
	        item.video_id = discoveryVideoId(post)
	        item.author_unique_id = String(post?.author_unique_id || post?.author_id || post?.author || '').replace(/^@/, '')
	        item.hashtags = item.post_tags.map(tag => String(tag || '').replace(/^#/, '')).filter(Boolean)
	        item.likes = score
	        item.comments = comments
	        item.shares = shares
	        item.plays = reads
	        item.author_followers = followers
	        item.frame_captured = item.media_items.some(media => media.has_frame)
	      }
	      return item
	    }
	    function buildDiscoveryAnalysisPayload() {
	      const result = discoveryResult.value || {}
	      const job = discoveryJob.value || {}
	      const platform = result.platform || job.platform || discoveryForm.value.platform || ''
	      const capturedAt = new Date().toISOString()
	      const target = Number(result.target_count || job.target_count || discoveryForm.value.post_limit || discoveryPosts.value.length || 0)
	      const actual = Number(result.actual_count || job.actual_count || discoveryPosts.value.length || 0)
	      return {
	        ok: result.ok !== false,
	        job_id: job.job_id || '',
	        platform,
	        platform_name: result.platform_name || selectedDiscoveryPlatform.value?.label || platform,
	        browser_mode: result.browser_mode || discoveryForm.value.browser_mode,
	        target_count: target,
	        actual_count: actual,
	        shortfall: Math.max(0, target - actual),
	        started_at: job.started_at ? new Date(job.started_at * 1000).toISOString() : null,
	        finished_at: job.finished_at ? new Date(job.finished_at * 1000).toISOString() : capturedAt,
	        duration_ms: job.started_at && job.finished_at ? Math.max(0, Math.round((job.finished_at - job.started_at) * 1000)) : null,
	        warnings: result.warnings || [],
	        filter_result: result.filter_result || {},
	        items: discoveryPosts.value.map((post, idx) => buildDiscoveryAnalysisItem(post, idx, capturedAt)),
	      }
	    }
	    function downloadDiscoveryJson() {
	      const payload = discoveryAnalysisPayload.value
	      if (!payload) return showToast('暂无可下载的 JSON')
	      const blob = new Blob([JSON.stringify(payload, null, 2)], { type: 'application/json;charset=utf-8' })
	      const url = URL.createObjectURL(blob)
	      const a = document.createElement('a')
	      const stamp = new Date().toISOString().replace(/[:.]/g, '-').slice(0, 19)
	      a.href = url
	      a.download = `discovery-${payload.platform || discoveryForm.value.platform || 'posts'}-${stamp}.json`
	      document.body.appendChild(a)
	      a.click()
	      a.remove()
	      URL.revokeObjectURL(url)
	      showToast('JSON 已生成')
	    }
	    function clearDiscoveryResults() {
	      stopDiscoveryJobPolling()
	      discoverySnapshot.value = null
	      const key = discoveryForm.value.platform
	      if (key) {
	        const next = { ...discoveryResultsByPlatform.value }
	        delete next[key]
	        discoveryResultsByPlatform.value = next
	        persistDiscoveryCache()
	      }
	      discoveryResult.value = null
	      discoveryJob.value = null
	      discoveryPosts.value = []
	      discoveryExpandedPosts.value = {}
	      discoveryAnalysis.value = null
	      styleCopyPost.value = null
	      showToast('抓取结果已清空')
	    }
    async function openDiscoveryLogin(platform = '') {
      const target = platform || discoveryForm.value.platform
      if (!target) return showToast('请选择发现平台')
      activateDiscoveryPlatform(target)
      openingDiscoveryLogin.value = true
      discoveryResult.value = null
      discoveryAnalysis.value = null
      try {
        const data = await api('POST', '/discovery/login', { platform: target })
        discoveryResult.value = data
        showToast(data.msg || '登录页已打开')
      } catch(e) {
        showToast(e.message)
      } finally {
        openingDiscoveryLogin.value = false
      }
    }
    // ── 小红书快速抓取（Spider_XHS 封装） ─────────────────────────────
    const xhsSpiderShow = ref(false)
    const xhsSpiderMode = ref('search')
    const xhsSpiderLoading = ref(false)
    const xhsSpiderStatusLoading = ref(false)
    const xhsSpiderLoginStarting = ref(false)
    const xhsSpiderStatus = ref({ checked: false, cookie_configured: false, valid: false, nickname: '', msg: '未检查' })
    const xhsSpiderNotes = ref([])
    const xhsSpiderDetail = ref(null)
    const xhsSpiderForm = ref({ query: '', limit: 10, sort: 0, noteType: 0, noteUrl: '', userUrl: '', userLimit: 10 })
    const xhsSpiderLoginQr = ref('')
    const xhsSpiderLoginMsg = ref('')
    let xhsSpiderLoginTimer = null

    const xhsSpiderStatusText = computed(() => {
      const s = xhsSpiderStatus.value
      // 没查过 ≠ 未登录。以前初值直接是 cookie_configured:false，面板一打开就先红着「未登录」，
      // 请求回来才变——看着就像 Cookie 没生效。
      if (!s.checked) return xhsSpiderStatusLoading.value ? '正在检查 Cookie…' : '未检查'
      if (!s.cookie_configured) return s.msg || '未登录'
      if (s.valid) return `已登录${s.nickname ? ' · ' + s.nickname : ''}`
      return s.msg || 'Cookie 状态未知'
    })

    function quickBrowseDiscovery(platform = '') {
      if (platform === 'xiaohongshu') { openXhsSpider(); return }
      if (platform === 'weixin') { openWxoaSpider(); return }
      browseDiscovery(platform, false)
    }
    function openXhsSpider() {
      xhsSpiderShow.value = true
      refreshXhsSpiderStatus()
    }
    function closeXhsSpider() {
      xhsSpiderShow.value = false
      stopXhsSpiderLoginPolling()
    }
    async function refreshXhsSpiderStatus() {
      xhsSpiderStatusLoading.value = true
      try {
        const data = await api('GET', '/xhs/spider/status')
        xhsSpiderStatus.value = { ...(data || {}), checked: true }
      } catch(e) {
        // 检查失败就说检查失败，不要伪装成「未登录」
        xhsSpiderStatus.value = { checked: true, cookie_configured: false, valid: false,
                                  nickname: '', msg: '检查失败：' + (e.message || '请求异常') }
      } finally {
        xhsSpiderStatusLoading.value = false
      }
    }
    async function runXhsSpiderSearch() {
      const f = xhsSpiderForm.value
      if (!f.query.trim()) return showToast('请输入搜索关键词')
      xhsSpiderLoading.value = true
      xhsSpiderDetail.value = null
      try {
        const data = await api('POST', '/xhs/spider/search', {
          query: f.query.trim(), limit: f.limit, sort: f.sort, note_type: f.noteType,
        })
        xhsSpiderNotes.value = data.notes || []
        showToast(`搜索到 ${data.total} 条笔记`)
      } catch(e) {
        showToast(e.message)
      } finally {
        xhsSpiderLoading.value = false
      }
    }
    async function runXhsSpiderNote() {
      const f = xhsSpiderForm.value
      if (!f.noteUrl.trim()) return showToast('请输入笔记链接')
      xhsSpiderLoading.value = true
      try {
        const data = await api('POST', '/xhs/spider/note', { url: f.noteUrl.trim() })
        xhsSpiderDetail.value = data.note
        showToast('笔记详情已获取')
      } catch(e) {
        showToast(e.message)
      } finally {
        xhsSpiderLoading.value = false
      }
    }
    async function runXhsSpiderUserNotes() {
      const f = xhsSpiderForm.value
      if (!f.userUrl.trim()) return showToast('请输入用户主页链接')
      xhsSpiderLoading.value = true
      xhsSpiderDetail.value = null
      try {
        const data = await api('POST', '/xhs/spider/user_notes', { url: f.userUrl.trim(), limit: f.userLimit })
        xhsSpiderNotes.value = data.notes || []
        showToast(`获取到 ${data.total} 篇笔记`)
      } catch(e) {
        showToast(e.message)
      } finally {
        xhsSpiderLoading.value = false
      }
    }
    async function openXhsSpiderNote(n) {
      if (!n || !n.url) return showToast('该笔记缺少链接')
      xhsSpiderForm.value.noteUrl = n.url
      xhsSpiderLoading.value = true
      try {
        const data = await api('POST', '/xhs/spider/note', { url: n.url })
        xhsSpiderDetail.value = data.note
      } catch(e) {
        showToast(e.message)
      } finally {
        xhsSpiderLoading.value = false
      }
    }
    async function startXhsSpiderLogin() {
      xhsSpiderLoginStarting.value = true
      try {
        const data = await api('POST', '/xhs/spider/login/start', {})
        xhsSpiderLoginQr.value = data.qr_png_b64 || ''
        xhsSpiderLoginMsg.value = data.msg || '请扫码'
        startXhsSpiderLoginPolling()
      } catch(e) {
        showToast(e.message)
      } finally {
        xhsSpiderLoginStarting.value = false
      }
    }
    function startXhsSpiderLoginPolling() {
      stopXhsSpiderLoginPolling()
      xhsSpiderLoginTimer = setInterval(async () => {
        try {
          const data = await api('GET', '/xhs/spider/login/status')
          if (data.msg && data.msg !== xhsSpiderLoginMsg.value) xhsSpiderLoginMsg.value = data.msg
          if (data.state === 'success') {
            stopXhsSpiderLoginPolling()
            xhsSpiderLoginQr.value = ''
            showToast('小红书登录成功，Cookie 已保存')
            refreshXhsSpiderStatus()
          } else if (data.state === 'expired' || data.state === 'failed') {
            stopXhsSpiderLoginPolling()
          }
        } catch(e) { /* 忽略轮询错误，等待下一轮 */ }
      }, 3000)
    }
    function stopXhsSpiderLoginPolling() {
      if (xhsSpiderLoginTimer) { clearInterval(xhsSpiderLoginTimer); xhsSpiderLoginTimer = null }
    }

    // ── 小红书收藏：只读收藏 → 补正文 → 摘要 / 周期汇总 → 推待办 ──────────
    const xhsFavMode = ref('list')            // list | digest | settings
    const xhsFavStatus = ref({ cookie_ok:false, nickname:'', cookie_msg:'未检查', total:0,
      with_desc:0, pending:0, summarized:0, last_sync_at:'', last_error:'', today_used:'0',
      config:{}, sync:{ running:false, phase:'', msg:'' } })
    const xhsFavItems = ref([])
    const xhsFavTotal = ref(0)
    const xhsFavPage = ref(1)
    const xhsFavSize = ref(24)
    const xhsFavQuery = ref('')
    const xhsFavFilter = ref('all')
    const xhsFavSort = ref('new')
    const xhsFavLoading = ref(false)
    const xhsFavSummarizing = ref(false)
    const xhsFavDetailItem = ref(null)
    const xhsFavDigest = ref(null)
    const xhsFavDigestExists = ref(false)
    const xhsFavDigestLoading = ref(false)
    const xhsFavDigestKey = ref('')
    const xhsFavSelectedTodos = ref([])
    const xhsFavPushing = ref(false)
    const xhsFavPushMsg = ref('')
    const xhsFavConfigForm = ref(null)
    const xhsFavSavingConfig = ref(false)
    const xhsFavQr = ref('')
    const xhsFavLoginMsg = ref('')
    const xhsFavLoginStarting = ref(false)
    const xhsFavCookieInput = ref('')
    const xhsFavCookieSaving = ref(false)
    const xhsFavCookieMsg = ref('')
    let xhsFavSyncTimer = null
    let xhsFavLoginTimer = null

    // ── 收藏 → GitHub 下载（后端 xhs_github.py）────────────────────────────
    const xhsGhItems = ref([])
    const xhsGhTotal = ref(0)
    const xhsGhPage = ref(1)
    const xhsGhSize = ref(30)
    const xhsGhQuery = ref('')
    const xhsGhFilter = ref('all')
    const xhsGhLoading = ref(false)
    const xhsGhStats = ref({})
    const xhsGhJob = ref({})
    const xhsGhConfigForm = ref(null)
    const xhsGhShowCfg = ref(false)
    const xhsGhSavingCfg = ref(false)
    let xhsGhTimer = null

    const xhsGhRunning = computed(() => !!(xhsGhJob.value && xhsGhJob.value.running))
    const xhsGhJobText = computed(() => {
      const j = xhsGhJob.value || {}
      const name = { scan: '扫描项目线索', resolve: '确认 GitHub 仓库', download: '下载仓库',
                     done: '完成', failed: '失败', cancelled: '已中断' }[j.phase] || j.phase || ''
      const prog = j.total ? ' ' + (j.done || 0) + '/' + j.total : ''
      return [name + prog, j.current || j.msg].filter(Boolean).join(' · ')
    })

    function xhsFavWeekKey(d) {
      const base = d ? new Date(d.getTime()) : new Date()
      const t = new Date(Date.UTC(base.getFullYear(), base.getMonth(), base.getDate()))
      const day = t.getUTCDay() || 7
      t.setUTCDate(t.getUTCDate() + 4 - day)
      const yearStart = new Date(Date.UTC(t.getUTCFullYear(), 0, 1))
      const week = Math.ceil((((t - yearStart) / 86400000) + 1) / 7)
      return t.getUTCFullYear() + '-W' + String(week).padStart(2, '0')
    }
    const xhsFavDigestLabel = computed(() => {
      const k = xhsFavDigestKey.value
      if (!k || k === xhsFavWeekKey()) return '本周'
      if (k === 'all') return '全部'
      return k
    })
    const xhsFavSyncRunning = computed(() => !!(xhsFavStatus.value.sync && xhsFavStatus.value.sync.running))
    const xhsFavSyncText = computed(() => {
      const s = xhsFavStatus.value.sync || {}
      if (!s.running) return s.msg || '空闲'
      const map = { list: '正在拉取收藏列表…', detail: '正在逐篇补正文…', summarize: '正在生成摘要…' }
      return map[s.phase] || s.msg || '同步中…'
    })
    const xhsFavStatusLine = computed(() => {
      const s = xhsFavStatus.value
      return `收藏 ${s.total || 0} · 已抓正文 ${s.with_desc || 0} · 待抓 ${s.pending || 0} · 已摘要 ${s.summarized || 0}`
    })

    async function loadXhsFavStatus() {
      try {
        xhsFavStatus.value = await api('GET', '/xhs/fav/status')
      } catch(e) { showToast(e.message) }
    }
    async function loadXhsFavList() {
      xhsFavLoading.value = true
      try {
        const qs = new URLSearchParams({
          page: xhsFavPage.value, size: xhsFavSize.value,
          q: xhsFavQuery.value, filter: xhsFavFilter.value, sort: xhsFavSort.value,
        })
        const data = await api('GET', '/xhs/fav/list?' + qs.toString())
        xhsFavItems.value = data.items || []
        xhsFavTotal.value = data.total || 0
      } catch(e) { showToast(e.message) }
      finally { xhsFavLoading.value = false }
    }
    function xhsFavReload() { xhsFavPage.value = 1; loadXhsFavList() }

    function stopXhsFavSyncPolling() {
      if (xhsFavSyncTimer) { clearInterval(xhsFavSyncTimer); xhsFavSyncTimer = null }
    }
    async function startXhsFavSync(mode) {
      try {
        await api('POST', '/xhs/fav/sync/start', { mode: mode || 'all' })
        showToast('已启动同步')
        stopXhsFavSyncPolling()
        xhsFavSyncTimer = setInterval(async () => {
          try {
            const s = await api('GET', '/xhs/fav/sync/status')
            xhsFavStatus.value.sync = s
            if (!s.running) {
              stopXhsFavSyncPolling()
              await loadXhsFavStatus()
              await loadXhsFavList()
              if (s.phase === 'failed') showToast(s.msg || '同步失败')
            }
          } catch(e) { /* 轮询错误忽略，等下一轮 */ }
        }, 2000)
      } catch(e) { showToast(e.message) }
    }
    async function cancelXhsFavSync() {
      try { await api('POST', '/xhs/fav/sync/cancel', {}) ; showToast('已请求中断') }
      catch(e) { showToast(e.message) }
    }

    // ── 收藏 → GitHub 下载 ────────────────────────────────────────────────
    async function loadXhsGhStatus() {
      try {
        const d = await api('GET', '/xhs/fav/gh/status')
        xhsGhStats.value = d.stats || {}
        xhsGhJob.value = d.job || {}
        xhsGhConfigForm.value = Object.assign({}, d.config || {})
      } catch(e) { showToast(e.message) }
    }
    async function loadXhsGhList() {
      xhsGhLoading.value = true
      try {
        const qs = new URLSearchParams({
          page: xhsGhPage.value, size: xhsGhSize.value,
          q: xhsGhQuery.value, filter: xhsGhFilter.value,
        })
        const d = await api('GET', '/xhs/fav/gh/list?' + qs.toString())
        xhsGhItems.value = d.items || []
        xhsGhTotal.value = d.total || 0
      } catch(e) { showToast(e.message) }
      finally { xhsGhLoading.value = false }
    }
    function xhsGhReload() { xhsGhPage.value = 1; loadXhsGhList() }
    function stopXhsGhPolling() { if (xhsGhTimer) { clearInterval(xhsGhTimer); xhsGhTimer = null } }
    async function startXhsGh(kind, ids) {
      try {
        const body = { kind: kind || 'pipeline' }
        if (ids && ids.length) body.ids = ids
        await api('POST', '/xhs/fav/gh/start', body)
        showToast('已启动')
        stopXhsGhPolling()
        xhsGhTimer = setInterval(async () => {
          try {
            const j = await api('GET', '/xhs/fav/gh/job')
            xhsGhJob.value = j
            if (!j.running) {
              stopXhsGhPolling()
              await loadXhsGhStatus()
              await loadXhsGhList()
              if (j.msg) showToast(j.msg)
            }
          } catch(e) { /* 轮询错误忽略 */ }
        }, 2000)
      } catch(e) { showToast(e.message) }
    }
    async function cancelXhsGh() {
      try { await api('POST', '/xhs/fav/gh/cancel', {}); showToast('已请求中断') }
      catch(e) { showToast(e.message) }
    }
    async function downloadXhsGh(it) { await startXhsGh('download', [it.id]) }
    async function resolveXhsGh(it) { await startXhsGh('resolve', [it.id]) }
    async function openXhsGhDir(it) {
      try { await api('POST', '/xhs/fav/gh/open-dir', { id: it.id }) }
      catch(e) { showToast(e.message) }
    }
    async function editXhsGh(it) {
      const v = window.prompt('填 GitHub 仓库（owner/repo）；只填项目名则重新确认，留空取消：',
                              it.full_name || it.query || '')
      if (v === null) return
      const s = String(v).trim()
      if (!s) return
      try {
        const isFull = /^[\w.-]+\/[\w.-]+$/.test(s)
        await api('POST', '/xhs/fav/gh/candidate',
                  isFull ? { id: it.id, full_name: s, query: it.query }
                         : { id: it.id, query: s })
        showToast('已更新')
        await loadXhsGhStatus(); await loadXhsGhList()
      } catch(e) { showToast(e.message) }
    }
    async function deleteXhsGh(it) {
      if (!window.confirm('删除这条候选记录？（已下载到本地的目录不受影响）')) return
      try {
        await api('POST', '/xhs/fav/gh/candidate', { id: it.id, action: 'delete' })
        showToast('已删除')
        await loadXhsGhStatus(); await loadXhsGhList()
      } catch(e) { showToast(e.message) }
    }
    async function saveXhsGhConfig() {
      xhsGhSavingCfg.value = true
      try {
        const d = await api('POST', '/xhs/fav/gh/config', xhsGhConfigForm.value || {})
        xhsGhConfigForm.value = Object.assign({}, d.config || {})
        showToast(d.msg || '已保存')
        await loadXhsGhStatus()
      } catch(e) { showToast(e.message) }
      finally { xhsGhSavingCfg.value = false }
    }
    function xhsGhStatusLabel(s) {
      return { candidate: '待确认', resolved: '待下载', ok: '已下载', failed: '失败',
               notfound: '搜不到', none: '无项目', risk: '已跳过' }[s] || s
    }
    function xhsGhNum(n) {
      n = Number(n) || 0
      return n >= 10000 ? (n / 10000).toFixed(1) + ' 万' : String(n)
    }
    async function runXhsFavSummarize() {
      xhsFavSummarizing.value = true
      try {
        const data = await api('POST', '/xhs/fav/summarize', { limit: 20 })
        showToast(data.msg || '摘要完成')
        await loadXhsFavStatus(); await loadXhsFavList()
      } catch(e) { showToast(e.message) }
      finally { xhsFavSummarizing.value = false }
    }
    async function loadXhsFavDigest() {
      try {
        const data = await api('GET', '/xhs/fav/digest?scope_key=' + encodeURIComponent(xhsFavDigestKey.value))
        xhsFavDigestExists.value = !!data.exists
        xhsFavDigest.value = data.result || null
        xhsFavSelectedTodos.value = []
        xhsFavPushMsg.value = ''
      } catch(e) { showToast(e.message) }
    }
    async function buildXhsFavDigest() {
      xhsFavDigestLoading.value = true
      try {
        const data = await api('POST', '/xhs/fav/digest', { scope_key: xhsFavDigestKey.value })
        xhsFavDigest.value = data.result
        xhsFavDigestExists.value = true
        xhsFavSelectedTodos.value = []
        showToast('汇总已生成')
      } catch(e) { showToast(e.message) }
      finally { xhsFavDigestLoading.value = false }
    }
    function toggleXhsFavTodo(t) {
      const arr = xhsFavSelectedTodos.value
      const i = arr.indexOf(t.title)
      if (i >= 0) arr.splice(i, 1); else arr.push(t.title)
    }
    async function pushXhsFavTodos() {
      const d = xhsFavDigest.value
      if (!d) return
      const items = (d.suggested_todos || []).filter(t => xhsFavSelectedTodos.value.indexOf(t.title) >= 0)
      if (!items.length) { showToast('先勾选要推送的事项'); return }
      xhsFavPushing.value = true
      try {
        const data = await api('POST', '/xhs/fav/push-todos', { items })
        xhsFavPushMsg.value = data.msg || ''
        if (data.failed && data.failed.length) {
          showToast(data.failed[0].msg || '部分推送失败')
        } else {
          showToast(data.msg || '已推送')
        }
      } catch(e) { showToast(e.message) }
      finally { xhsFavPushing.value = false }
    }
    async function saveXhsFavConfig() {
      xhsFavSavingConfig.value = true
      try {
        const data = await api('POST', '/xhs/fav/config', xhsFavConfigForm.value)
        xhsFavStatus.value.config = data.config
        showToast('已保存')
      } catch(e) { showToast(e.message) }
      finally { xhsFavSavingConfig.value = false }
    }
    async function startXhsFavLogin() {
      xhsFavLoginStarting.value = true
      try {
        const data = await api('POST', '/xhs/spider/login/start', {})
        xhsFavQr.value = data.qr_png_b64 || ''
        xhsFavLoginMsg.value = data.msg || '请用小红书 App 扫码'
        startXhsFavLoginPolling()
      } catch(e) { showToast(e.message) }
      finally { xhsFavLoginStarting.value = false }
    }
    function startXhsFavLoginPolling() {
      stopXhsFavLoginPolling()
      xhsFavLoginTimer = setInterval(async () => {
        try {
          const data = await api('GET', '/xhs/spider/login/status')
          if (data.msg) xhsFavLoginMsg.value = data.msg
          if (data.state === 'success') {
            stopXhsFavLoginPolling()
            xhsFavQr.value = ''
            showToast('小红书登录成功')
            await loadXhsFavStatus()
          } else if (data.state === 'expired' || data.state === 'failed') {
            stopXhsFavLoginPolling()
            xhsFavQr.value = ''
          }
        } catch(e) { /* 忽略轮询错误 */ }
      }, 3000)
    }
    function stopXhsFavLoginPolling() {
      if (xhsFavLoginTimer) { clearInterval(xhsFavLoginTimer); xhsFavLoginTimer = null }
    }
    // 单篇提炼弹窗
    const xhsFavInsightShow = ref(false)
    const xhsFavInsightNote = ref(null)
    const xhsFavInsight = ref(null)
    const xhsFavInsightLoading = ref(false)
    const xhsFavInsightErr = ref('')
    const xhsFavInsightPicked = ref([])
    const xhsFavInsightTitles = ref([])
    const xhsFavInsightPushing = ref(false)
    const xhsFavInsightPushMsg = ref('')

    function openXhsFavInsight(item, autoRun) {
      xhsFavInsightNote.value = item
      xhsFavInsight.value = null
      xhsFavInsightErr.value = ''
      xhsFavInsightPushMsg.value = ''
      xhsFavInsightPicked.value = []
      xhsFavInsightTitles.value = []
      xhsFavInsightShow.value = true
      if (autoRun) runXhsFavInsight(false)
    }
    function closeXhsFavInsight() { xhsFavInsightShow.value = false }
    async function runXhsFavInsight(force) {
      const n = xhsFavInsightNote.value
      if (!n) return
      xhsFavInsightLoading.value = true
      xhsFavInsightErr.value = ''
      try {
        const data = await api('POST', '/xhs/fav/note-insight', { note_id: n.note_id, force: !!force })
        const ins = data.insight || {}
        xhsFavInsight.value = ins
        const todos = ins.todos || []
        xhsFavInsightTitles.value = todos.map(t => t.title)
        xhsFavInsightPicked.value = todos.map((t, i) => i)   // 默认全选，一次就能记进待办
        if (ins.skipped) xhsFavInsightErr.value = '这篇命中风控规则，已跳过提炼'
        else if (ins.detail_warning) xhsFavInsightErr.value = ins.detail_warning + '（仅按标题提炼）'
        await loadXhsFavList()
      } catch(e) { xhsFavInsightErr.value = e.message }
      finally { xhsFavInsightLoading.value = false }
    }
    function toggleXhsFavInsightTodo(i) {
      const a = xhsFavInsightPicked.value
      const k = a.indexOf(i)
      if (k >= 0) a.splice(k, 1); else a.push(i)
    }
    async function pushXhsFavInsightTodos() {
      const n = xhsFavInsightNote.value
      const ins = xhsFavInsight.value
      if (!n || !ins) return
      const items = xhsFavInsightPicked.value.map(i => ({
        title: (xhsFavInsightTitles.value[i] || '').trim(),
        why: ((ins.todos || [])[i] || {}).why || '',
        priority: ((ins.todos || [])[i] || {}).priority || 'mid',
        note_ids: [n.note_id],
      })).filter(it => it.title)
      if (!items.length) { showToast('先勾选要记录的待办，并确保标题不为空'); return }
      xhsFavInsightPushing.value = true
      try {
        const data = await api('POST', '/xhs/fav/push-todos', { items })
        xhsFavInsightPushMsg.value = data.msg || ''
        if (data.failed && data.failed.length) showToast(data.failed[0].msg || '部分推送失败')
        else showToast(data.msg || '已记录到待办')
      } catch(e) { showToast(e.message) }
      finally { xhsFavInsightPushing.value = false }
    }
    function xhsFavInsightPriorityLabel(p) {
      return { high: '重要', mid: '一般', low: '不急' }[p] || '一般'
    }

    async function saveXhsFavCookie() {
      if (!xhsFavCookieInput.value.trim()) { showToast('先粘贴 Cookie'); return }
      xhsFavCookieSaving.value = true
      xhsFavCookieMsg.value = ''
      try {
        const data = await api('POST', '/xhs/fav/cookie', { cookie: xhsFavCookieInput.value })
        xhsFavCookieMsg.value = data.msg || ''
        if (data.valid) { xhsFavCookieInput.value = ''; showToast(data.msg || 'Cookie 已生效') }
        await loadXhsFavStatus()
      } catch(e) { showToast(e.message) }
      finally { xhsFavCookieSaving.value = false }
    }

    // ── 微信公众号快速抓取（WechatOAApis 封装） ──────────────────────
    const wxoaShow = ref(false)
    const wxoaMode = ref('quick')
    const wxoaLoading = ref(false)
    const wxoaSaving = ref(false)
    const wxoaStatus = ref({ configured: false, valid: false, msg: '未检查', token_mask: '' })
    const wxoaForm = ref({ query: '', limit: 10, token: '', cookie: '', fakeid: '', withDetail: false })
    const wxoaAccounts = ref([])
    const wxoaArticles = ref([])
    const wxoaDetail = ref(null)
    const wxoaSelectedFakeid = ref('')

    const wxoaStatusText = computed(() => {
      const s = wxoaStatus.value
      if (!s.configured) return s.msg || '未配置凭证'
      if (s.valid) return '凭证有效'
      return s.msg || '凭证无效'
    })

    function openWxoaSpider() {
      wxoaShow.value = true
      refreshWxoaStatus()
    }
    function closeWxoaSpider() {
      wxoaShow.value = false
    }
    async function refreshWxoaStatus() {
      try {
        const data = await api('GET', '/wxoa/status')
        wxoaStatus.value = data
      } catch(e) {
        wxoaStatus.value = { configured: false, valid: false, msg: e.message, token_mask: '' }
      }
    }
    async function saveWxoaCred() {
      const f = wxoaForm.value
      if (!f.token.trim() || !f.cookie.trim()) return showToast('TOKEN 与 COOKIE 均不能为空')
      wxoaSaving.value = true
      try {
        const data = await api('POST', '/wxoa/save_cred', { token: f.token.trim(), cookie: f.cookie.trim() })
        showToast(data.msg || '凭证已保存')
        refreshWxoaStatus()
      } catch(e) {
        showToast(e.message)
      } finally {
        wxoaSaving.value = false
      }
    }
    // 扫码登录（公众号后台）
    const wxoaQr = ref('')
    const wxoaLoginStarting = ref(false)
    const wxoaLoginMsg = ref('')
    let wxoaLoginTimer = null
    function stopWxoaLoginPolling() {
      if (wxoaLoginTimer) { clearInterval(wxoaLoginTimer); wxoaLoginTimer = null }
    }
    async function startWxoaLogin() {
      if (wxoaLoginStarting.value) return
      wxoaLoginStarting.value = true
      wxoaLoginMsg.value = ''
      wxoaQr.value = ''
      try {
        const data = await api('POST', '/wxoa/login/start')
        if (data.logged_in) {
          wxoaLoginMsg.value = data.msg || '已登录'
          showToast(data.msg || '已自动登录')
          refreshWxoaStatus()
          return
        }
        wxoaQr.value = data.qr || ''
        if (!wxoaQr.value) wxoaLoginMsg.value = data.msg || '登录页加载中...'
        else wxoaLoginMsg.value = '等待扫码...'
        stopWxoaLoginPolling()
        wxoaLoginTimer = setInterval(async () => {
          try {
            const st = await api('GET', '/wxoa/login/status')
            if (st.logged_in) {
              stopWxoaLoginPolling()
              wxoaQr.value = ''
              wxoaLoginMsg.value = '登录成功，已获取凭证'
              showToast('登录成功，凭证已自动保存')
              refreshWxoaStatus()
            }
          } catch(e) { /* 轮询静默 */ }
        }, 2500)
      } catch(e) {
        showToast(e.message)
      } finally {
        wxoaLoginStarting.value = false
      }
    }
    async function runWxoaQuickGrab() {
      const f = wxoaForm.value
      if (!f.query.trim()) return showToast('请输入公众号名称')
      wxoaLoading.value = true
      wxoaDetail.value = null
      wxoaAccounts.value = []
      wxoaArticles.value = []
      try {
        const data = await api('POST', '/wxoa/quick_grab', {
          query: f.query.trim(), limit: f.limit, with_detail: f.withDetail,
        })
        wxoaArticles.value = data.articles || []
        wxoaSelectedFakeid.value = data.account ? data.account.fakeid : ''
        wxoaForm.value.fakeid = wxoaSelectedFakeid.value
        if (data.detail) wxoaDetail.value = data.detail
        showToast(`已抓取「${data.account ? data.account.nickname : f.query}」${data.total} 篇文章`)
      } catch(e) {
        showToast(e.message)
      } finally {
        wxoaLoading.value = false
      }
    }
    async function runWxoaSelfGrab() {
      const f = wxoaForm.value
      wxoaLoading.value = true
      wxoaDetail.value = null
      wxoaAccounts.value = []
      wxoaArticles.value = []
      try {
        const data = await api('POST', '/wxoa/quick_grab', {
          query: f.query.trim(), limit: f.limit, with_detail: f.withDetail, self_only: true,
        })
        wxoaArticles.value = data.articles || []
        wxoaSelectedFakeid.value = ''
        wxoaForm.value.fakeid = ''
        if (data.detail) wxoaDetail.value = data.detail
        showToast(`已抓取本人公众号 ${data.total} 篇文章`)
      } catch(e) {
        showToast(e.message)
      } finally {
        wxoaLoading.value = false
      }
    }
    async function runWxoaSearch() {
      const f = wxoaForm.value
      if (!f.query.trim()) return showToast('请输入公众号名称')
      wxoaLoading.value = true
      wxoaAccounts.value = []
      try {
        const data = await api('POST', '/wxoa/search', { query: f.query.trim() })
        wxoaAccounts.value = data.accounts || []
        showToast(`找到 ${data.total} 个公众号`)
      } catch(e) {
        showToast(e.message)
      } finally {
        wxoaLoading.value = false
      }
    }
    function selectWxoaAccount(a) {
      wxoaSelectedFakeid.value = a.fakeid
      wxoaForm.value.fakeid = a.fakeid
      wxoaMode.value = 'articles'
    }
    async function runWxoaArticles() {
      const f = wxoaForm.value
      if (!f.fakeid.trim()) return showToast('请先搜索并选择公众号，或粘贴 fakeid')
      wxoaLoading.value = true
      wxoaDetail.value = null
      try {
        const data = await api('POST', '/wxoa/articles', {
          fakeid: f.fakeid.trim(), nickname: f.query.trim(), limit: f.limit,
        })
        wxoaArticles.value = data.articles || []
        showToast(`获取到 ${data.total} 篇文章`)
      } catch(e) {
        showToast(e.message)
      } finally {
        wxoaLoading.value = false
      }
    }
    async function openWxoaDetail(n) {
      if (!n || !n.url) return showToast('该文章缺少链接')
      wxoaLoading.value = true
      try {
        const data = await api('POST', '/wxoa/detail', { url: n.url })
        wxoaDetail.value = data.detail
      } catch(e) {
        showToast(e.message)
      } finally {
        wxoaLoading.value = false
      }
    }

    async function browseDiscovery(platform = '', loginFirst = false) {
      const target = platform || discoveryForm.value.platform
      if (!target) return showToast('请选择发现平台')
      activateDiscoveryPlatform(target)
      stopDiscoveryJobPolling()
      browsingDiscovery.value = true
      discoveryResult.value = null
      discoveryJob.value = null
      discoveryPosts.value = []
      discoveryExpandedPosts.value = {}
      discoveryAnalysis.value = null
      styleCopyPost.value = null
      const nextDiscoveryResults = { ...discoveryResultsByPlatform.value }
      delete nextDiscoveryResults[target]
      discoveryResultsByPlatform.value = nextDiscoveryResults
      persistDiscoveryCache()
      try {
        const payload = {
          platform: target,
          risk_level: discoveryForm.value.risk_level,
	          post_limit: discoveryForm.value.post_limit,
	          browser_mode: discoveryForm.value.browser_mode,
	          content_filter: discoveryForm.value.content_filter,
	          exclude_author_badges: discoveryForm.value.exclude_author_badges,
	          translate_foreign: discoveryForm.value.translate_foreign,
          login_first: loginFirst,
          extract: true,
        }
        const data = await api('POST', '/discovery/jobs', payload)
        discoveryJob.value = {
          ...data,
          platform: target,
          progress: data.progress || [
            { key: 'queued', label: '任务已创建', status: 'running', percent: 5 },
          ],
          posts: [],
          actual_count: 0,
          target_count: data.target_count || discoveryForm.value.post_limit,
        }
        discoveryDetailMode.value = true
        showToast(data.msg || '抓取任务已启动')
        pollDiscoveryJob(data.job_id, target)
      } catch(e) {
        stopDiscoveryJobPolling()
        browsingDiscovery.value = false
        showToast(e.message)
      }
    }
    async function analyzeDiscovery() {
      if (!discoveryPosts.value.length) return showToast('请先浏览抓取热帖')
      analyzingDiscovery.value = true
      discoveryAnalysis.value = null
      try {
        const data = await api('POST', '/discovery/analyze', {
          platform: discoveryForm.value.platform,
          posts: discoveryPosts.value,
        })
        discoveryAnalysis.value = data
        saveCurrentDiscoveryPlatformState()
        showToast(data.msg || 'AI分析完成')
      } catch(e) {
        showToast(e.message)
      } finally {
	        analyzingDiscovery.value = false
	      }
	    }
	    async function analyzeSingleDiscoveryPost(post) {
	      if (!post) return
	      discoveryAnalysis.value = null
	      analyzingDiscovery.value = true
	      try {
	        const data = await api('POST', '/discovery/analyze', {
	          platform: discoveryForm.value.platform,
	          posts: [post],
        })
        discoveryAnalysis.value = data
        saveCurrentDiscoveryPlatformState()
        showToast('单帖分析完成')
	      } catch(e) {
	        showToast(e.message)
	      } finally {
	        analyzingDiscovery.value = false
	      }
	    }
	    const styleCopySummary = computed(() => {
	      const post = styleCopyPost.value || {}
	      const title = String(post.title || '')
	      const snippet = String(post.source_text || post.snippet || post.raw_text || '')
	      const isQuestion = /[?？]$/.test(title) || /how|what|why|怎么|如何|吗|是不是/i.test(title)
	      const isListLike = /some|tips|ways|方法|清单|案例|经验/i.test(title + ' ' + snippet)
	      return {
	        title_rule: isQuestion ? '问题式标题，直接抛出痛点或真实困惑' : '场景式标题，保留具体对象和明确看点',
	        tone: '真实、口语化、有具体场景，避免营销腔和过度包装',
	        structure: isListLike ? '问题背景 -> 具体案例/清单 -> 读者可复用的建议' : '真实困扰 -> 关键细节 -> 讨论空间或观点收束',
	        opening: '开头直接进入问题，不铺垫，用一两个具体细节建立可信度',
	      }
	    })
	    function copyPostStyle(post) {
	      styleCopyPost.value = post
	      showToast('已提取帖子风格')
	    }
    function sendStyleCopyToStyleCenter() {
      const post = styleCopyPost.value
      if (!post) return showToast('请先选择帖子')
      const summary = styleCopySummary.value
      selectedStylePlatform.value = 'toutiao_micro'
      const baseRunProfile = cloneStyleProfile(currentStyleProfile.value)
      styleTuneForm.value = {
        mode: 'copy_rhythm',
        closeness: 75,
        colloquial: 70,
        opinion: 45,
        rewrite_guard: 95,
        paragraphs: 3,
        sentence_length: 'mixed',
        hashtags: 1,
        extra_prompt: '',
      }
      styleRunProfile.value = {
        ...baseRunProfile,
        title_rule: summary.title_rule || baseRunProfile.title_rule,
        tone: summary.tone || baseRunProfile.tone,
        structure: summary.structure || baseRunProfile.structure,
        opening: summary.opening || baseRunProfile.opening,
        material_usage: '严格学习左侧原帖正文的表达节奏、句式长短和口语感，只替换主题与事实，不套通用模板。',
      }
      applyStyleTuneToRunProfile(false)
      styleReferenceAnalysis.value = null
      styleReferencePost.value = {
        platform: post.platform || discoveryForm.value.platform || '',
        community: post.community || '',
        title: post.title || '',
        url: post.url || '',
        author: post.author || '',
        author_url: post.author_url || '',
        author_followers: post.author_followers,
        author_domain: post.author_domain || '',
        author_badge: post.author_badge || '',
        score: post.score,
        comments: post.comments,
        reads: post.reads,
        content_type: post.content_type || '',
        created_at: post.created_at || '',
        snippet: post.snippet || '',
        source_text: post.source_text || post.snippet || '',
        raw_text: post.raw_text || post.snippet || '',
        post_tags: Array.isArray(post.post_tags) ? post.post_tags.slice(0, 12) : [],
        media_items: Array.isArray(post.media_items) ? post.media_items.slice(0, 8) : [],
        detail_fetched: !!post.detail_fetched,
      }
      styleTestForm.value.topic = post.title || ''
      styleTestForm.value.template_url = post.url || ''
      styleTestForm.value.template_text = [
			        '来源平台：' + ((selectedDiscoveryPlatform.value || {}).label || discoveryForm.value.platform),
			        post.community ? '社区：' + post.community : '',
			        post.author ? '作者：' + post.author : '',
			        post.author_url ? '作者主页：' + post.author_url : '',
			        post.author_followers != null ? '作者粉丝：' + post.author_followers : '',
			        post.author_domain ? '作者领域：' + post.author_domain : '',
		        post.author_badge ? '作者标识：' + post.author_badge : '',
		        post.score != null ? '点赞：' + post.score : '',
		        post.comments != null ? '评论：' + post.comments : '',
		        post.reads != null ? '阅读：' + post.reads : '',
		        post.post_tags && post.post_tags.length ? '帖子标签：' + post.post_tags.join('、') : '',
		        '',
	        '原帖标题：' + (post.title || ''),
	        '',
	        '原文正文：',
	        post.source_text || post.snippet || '',
	        '',
	        '风格提取：',
	        '标题方式：' + summary.title_rule,
	        '语气：' + summary.tone,
	        '结构：' + summary.structure,
	        '开头方式：' + summary.opening,
	      ].filter(line => line !== '').join('\n')
	      styleCopyPost.value = null
	      setPage('style')
	      showToast('已发送到发布中心 · 风格复制的模板文本')
	    }
    async function addAccount() {
      if (!newAccount.value.platform || !newAccount.value.username) {
        return showToast('请填写平台和账号')
      }
      try {
        const account = await api('POST', '/accounts', newAccount.value)
        showToast('账号添加成功，正在打开登录页')
        showAddAccount.value = false
        newAccount.value = { platform: '', nickname: '', username: '' }
        await loadAccounts()
        await loginAccount(account)
      } catch(e) { showToast(e.message) }
    }
    async function loginAccount(account) {
      try {
        const res = await api('POST', `/accounts/${account.id}/login`)
        showToast(`${res.platform_name} 登录页已在 Chrome 打开`)
      } catch(e) { showToast(e.message) }
    }
    async function testBaijiahaoLogin() {
      try {
        await api('POST', '/accounts/login-test', { platform: 'baijiahao' })
        showToast('百家号登录页已在 Chrome 打开')
      } catch(e) { showToast(e.message) }
    }
    async function testWeixinLogin() {
      try {
        await api('POST', '/accounts/login-test', { platform: 'weixin' })
        showToast('公众号登录页已在 Chrome 打开，请扫码确认登录')
      } catch(e) { showToast(e.message) }
    }
    async function loginPlatformCard(account) {
      if (account.id) return loginAccount(account)
      try {
        await api('POST', '/accounts/login-test', { platform: account.platform })
        showToast(`${account.platform_name} 登录页已在 Chrome 打开`)
      } catch(e) { showToast(e.message) }
    }
    // 卡片上只留一个登录入口：能扫码的走工作台内的二维码面板（面板里本来就有
    // 「用窗口登录」兜底），不能扫码的直接开 Chrome 窗口输账密——所以不需要两个按钮。
    function startLogin(account) {
      if (QR_LOGIN_PLATFORMS.includes(account.platform)) return openQrLogin(account)
      return loginPlatformCard(account)
    }
    function loginBtnLabel(account) {
      return QR_LOGIN_PLATFORMS.includes(account.platform) ? '扫码登录' : '打开登录页'
    }

    // ── 账号卡的登录态 ───────────────────────────────────────
    // 卡片上的「已登录」不能用数据库里的 a.status：那个字段记的是发帖冷却/异常，
    // 跟浏览器里到底有没有登录 cookie 无关——所以以前登录完卡片照样显示「未登录」。
    // 这里统一用 login_center 的判定：专用 Chrome profile 里该平台的关键登录 cookie
    // 存在且未过期，才算「可直接发帖」，和账号管理的绿点是同一套规则。
    const loginStates = ref({})
    async function loadLoginStates() {
      try {
        const res = await api('GET', '/login-center/platforms')
        const map = {}
        for (const it of (res.items || [])) map[it.platform] = it
        loginStates.value = map
      } catch (e) { /* 判定服务不可用时保持原样，别把卡片状态搞乱 */ }
    }
    function accountStatusText(a) {
      if (a.status === 'cooling') return '冷却中'
      if (a.status === 'error') return '异常'
      const st = loginStates.value[a.platform]
      if (!st) return accountStatusLabel(a.status)
      return st.logged_in ? '已登录 · 可直接发帖' : '未登录'
    }
    function accountStatusClass(a) {
      if (a.status === 'cooling' || a.status === 'error') return a.status
      const st = loginStates.value[a.platform]
      return st && st.logged_in ? 'active' : ''
    }
    function accountStatusTip(a) {
      const st = loginStates.value[a.platform]
      return st ? (st.state_txt || '') : '登录态未获取'
    }

    // ── 工作台内扫码登录 ─────────────────────────────────────

    // 二维码由后端在「发帖专用 Chrome profile」的登录页里抠出来（login_center.py），
    // 所以扫完码登录态就落在发帖会用的那个 profile 里，不用切窗口找二维码。
    // 这个清单要和后端 LOGIN_QR_PLATFORMS 保持一致。
    const QR_LOGIN_PLATFORMS = ['weixin', 'xiaohongshu', 'toutiao', 'weixin_video', 'bilibili', 'zhihu']
    const qrLogin = ref({ show: false, platform: '', name: '', img: '', txt: '',
                          state_txt: '', precise: true, loading: false, logged_in: false,
                          qr_age: null, qr_valid: 300, expired: false, timer_txt: '',
                          // reason: 'account' = 用户自己在账号管理点的；'publish' = 发布时
                          // 登录失效，后端挂机等扫码，前端自动弹出（见 syncPublishLoginQr）
                          reason: 'account', wait_remain: 0 })
    let qrLoginTimer = null
    let qrFetchedAt = 0              // 上一次拿到二维码响应的本地时刻（算倒计时用）
    let qrAutoRenewAt = 0            // 自动换码节流：两次之间至少隔 10 秒
    function closeQrLogin() {
      if (qrLoginTimer) { clearInterval(qrLoginTimer); qrLoginTimer = null }
      qrLogin.value.show = false
    }
    async function openQrLogin(account, reason, wait) {
      qrLogin.value = { show: true, platform: account.platform, name: account.platform_name,
                        img: '', txt: '', state_txt: '', precise: true,
                        loading: true, logged_in: false,
                        qr_age: null, qr_valid: 300, expired: false, timer_txt: '',
                        reason: reason || 'account',
                        wait_remain: Number((wait && wait.remain) || 0) }
      await refreshQrLogin()
      if (qrLoginTimer) clearInterval(qrLoginTimer)
      // 扫码是人在手机上操作，3 秒一轮够了；登录成功即停
      qrLoginTimer = setInterval(pollQrLogin, 3000)
    }
    async function refreshQrLogin(force) {
      qrLogin.value.loading = true
      try {
        const res = await api('POST', '/login-center/qrcode',
                              { platform: qrLogin.value.platform, force: !!force })
        qrLogin.value.img = res.qrcode || ''
        qrLogin.value.txt = res.txt || ''
        qrLogin.value.state_txt = res.state_txt || ''
        qrLogin.value.precise = res.precise !== false
        qrLogin.value.logged_in = !!res.logged_in
        qrLogin.value.qr_age = (res.qr_age === null || res.qr_age === undefined) ? null : Number(res.qr_age)
        qrLogin.value.qr_valid = Number(res.qr_valid_seconds || 300)
      } catch(e) {
        qrLogin.value.img = ''
        qrLogin.value.txt = e.message
      } finally {
        qrLogin.value.loading = false
        // 后端返回的年龄是「拿回来的那一刻」的；前端按本地时间继续往下走
        qrFetchedAt = Date.now()
        updateQrTimer()
      }
    }
    // 二维码倒计时：页面在后台标签里不会自己换码，得让用户看得见还剩多久，
    // 过期就自动换一张（过期的码扫了没反应，这是「扫了好几次还让我扫」的直接原因）
    function qrRemainSeconds() {
      const age = qrLogin.value.qr_age
      if (age === null || age === undefined) return null
      const extra = qrFetchedAt ? (Date.now() - qrFetchedAt) / 1000 : 0
      return Math.max(0, Math.round(qrLogin.value.qr_valid - age - extra))
    }
    function updateQrTimer() {
      if (!qrLogin.value.show) return
      const left = qrRemainSeconds()
      if (left === null) { qrLogin.value.expired = false; qrLogin.value.timer_txt = ''; return }
      qrLogin.value.expired = left <= 0
      qrLogin.value.timer_txt = left > 0
        ? `二维码剩余约 ${left} 秒（过期自动换一张）`
        : '二维码已过期，正在换一张…'
    }
    async function pollQrLogin() {
      if (!qrLogin.value.show) return closeQrLogin()
      // 倒计时每 3 秒跟着轮询走；过期了立刻换码（过期的码扫不出登录态）
      updateQrTimer()
      if (qrLogin.value.expired && !qrLogin.value.loading && !qrLogin.value.logged_in
          && Date.now() - qrAutoRenewAt > 10000) {
        qrAutoRenewAt = Date.now()
        refreshQrLogin(true)
        return
      }
      try {
        const res = await api('GET', `/login-center/status?platform=${encodeURIComponent(qrLogin.value.platform)}`)
        qrLogin.value.state_txt = res.txt || ''
        if (res.logged_in) {
          qrLogin.value.logged_in = true
          qrLogin.value.txt = res.txt || '已登录'
          if (qrLoginTimer) { clearInterval(qrLoginTimer); qrLoginTimer = null }
          if (qrLogin.value.reason === 'publish') {
            // 后端那边 3 秒内就会探到登录态并接着把稿子发出去；这里只管把话说清楚
            showToast(`${qrLogin.value.name} 扫码成功，正在继续发布存稿…`)
            setTimeout(() => closeQrLogin(), 1200)
          } else {
            showToast(`${qrLogin.value.name} 已登录，现在可以直接发帖`)
          }
          loadAccounts && loadAccounts()
        }
      } catch(e) { /* 轮询失败不打断，下一轮再试 */ }
    }

    async function openCreatorCenter(account) {
      try {
        const res = await api('POST', '/accounts/creator-center', { platform: account.platform })
        showToast(`${res.platform_name || account.platform_name} 创作者中心已在 Chrome 打开`)
      } catch(e) { showToast(e.message) }
    }
    function showAccountRecords(account) {
      setPage('tasks')
      showToast(`已切到发布记录，可查看 ${account.platform_name} 的任务`)
    }
    function applyRedditGrowthState(data) {
      const account = data.account || accountCards.value.find(item => item.platform === 'reddit') || {
        id: null,
        platform: 'reddit',
        platform_name: 'Reddit',
        username: '未绑定账号',
        status: 'inactive',
      }
      redditGrowthAccount.value = account
      redditGrowthProfile.value = data.profile || redditGrowthProfile.value
      redditGrowthPlan.value = { ...redditGrowthPlan.value, ...(data.plan || {}) }
      redditGrowthTargets.value = data.targets || redditGrowthPlan.value.targetCommunities || []
      redditGrowthTodayTasks.value = data.todayTasks || []
      redditGrowthQueue.value = data.queue || []
      redditGrowthDraft.value = { ...redditGrowthDraft.value, ...(data.draft || {}) }
      redditGrowthTrend.value = data.trend || []
      redditGrowthRisks.value = data.risks || []
      if (data.credentials) redditCreds.value = data.credentials
    }
    async function loadRedditGrowth(accountId = '', options = {}) {
      redditGrowthLoading.value = true
      try {
        const query = accountId ? `?account_id=${encodeURIComponent(accountId)}` : ''
        const data = await api('GET', '/reddit-growth' + query)
        applyRedditGrowthState(data)
        return data
      } catch(e) {
        if (!options.silent) showToast(e.message)
        throw e
      } finally {
        redditGrowthLoading.value = false
      }
    }
    async function openRedditGrowth(account) {
      redditGrowthAccount.value = account || { platform: 'reddit', platform_name: 'Reddit', username: '未绑定账号' }
      redditGrowthMode.value = true
      if (window.location.hash !== '#accounts/reddit-growth') {
        window.location.hash = 'accounts/reddit-growth'
      }
      scrollContentTop()
      await loadRedditGrowth(account?.id || '', { silent: false }).catch(() => {})
    }
    function closeRedditGrowth() {
      redditGrowthMode.value = false
      redditGrowthAccount.value = null
      if (window.location.hash !== '#accounts') {
        window.location.hash = 'accounts'
      }
      scrollContentTop()
    }
    function redditGrowthActionLabel(type) {
      return { browse: '浏览', comment: '评论', post: '发帖', like: '点赞' }[type] || type
    }

    // ---- Reddit API 凭证：Reddit 已关闭匿名 JSON 接口，自动同步 karma 必须带凭证 ----
    function toggleRedditCreds() {
      redditCredsOpen.value = !redditCredsOpen.value
      redditCredsMsg.value = ''
      if (redditCredsOpen.value && redditCreds.value.configured && !redditCredsForm.value.clientId) {
        redditCredsForm.value.clientId = redditCreds.value.clientId || ''
      }
    }
    async function saveRedditCreds() {
      const clientId = String(redditCredsForm.value.clientId || '').trim()
      const clientSecret = String(redditCredsForm.value.clientSecret || '').trim()
      if (!clientId || !clientSecret) {
        redditCredsMsg.value = 'client id 与 client secret 都不能为空'
        return
      }
      try {
        const res = await api('PUT', '/reddit-growth/credentials', { client_id: clientId, client_secret: clientSecret })
        redditCreds.value = res.credentials || redditCreds.value
        redditCredsForm.value.clientSecret = ''
        redditCredsMsg.value = ''
        await loadRedditGrowth(redditGrowthAccount.value?.id || '', { silent: true }).catch(() => {})
        showToast('凭证已保存，karma 已重新同步')
      } catch(e) {
        redditCredsMsg.value = e.message
      }
    }
    async function testRedditCreds() {
      redditCredsTesting.value = true
      redditCredsMsg.value = ''
      try {
        const res = await api('POST', '/reddit-growth/credentials/test', {
          account_id: redditGrowthAccount.value?.id || ''
        })
        const p = res.profile || {}
        showToast(`连接成功：u/${res.username} karma ${p.karma}`)
      } catch(e) {
        redditCredsMsg.value = e.message
      } finally {
        redditCredsTesting.value = false
      }
    }
    async function clearRedditCreds() {
      try {
        const res = await api('PUT', '/reddit-growth/credentials', { clear: true })
        redditCreds.value = res.credentials || redditCreds.value
        redditCredsForm.value = { clientId: '', clientSecret: '' }
        redditCredsMsg.value = '已清除凭证。Reddit 已封禁匿名接口，建议改用手动录入 karma。'
      } catch(e) {
        redditCredsMsg.value = e.message
      }
    }
    async function saveManualKarma() {
      const payload = {
        account_id: redditGrowthAccount.value?.id || '',
        karma: redditManualForm.value.karma,
        comment_karma: redditManualForm.value.commentKarma,
      }
      const age = redditManualForm.value.accountAgeDays
      if (age !== '' && age !== null && age !== undefined) payload.account_age_days = age
      try {
        const res = await api('POST', '/reddit-growth/profile/manual', payload)
        if (res.state) applyRedditGrowthState(res.state)
        redditManualOpen.value = false
        redditCredsMsg.value = ''
        showToast('档案已保存')
      } catch(e) {
        redditCredsMsg.value = e.message
      }
    }
    async function saveRedditGrowthPlan() {
      if (!redditGrowthBound.value) throw new Error('请先在账号管理中绑定 Reddit 账号')
      const res = await api('PUT', '/reddit-growth/plan', {
        account_id: redditGrowthAccount.value.id,
        ...redditGrowthPlan.value,
      })
      redditGrowthPlan.value = { ...redditGrowthPlan.value, ...(res.plan || {}) }
      return res.plan
    }
    async function startRedditGrowthPlan() {
      redditGrowthSaving.value = true
      try {
        await saveRedditGrowthPlan()
        const res = await api('POST', '/reddit-growth/tasks/start', {
          account_id: redditGrowthAccount.value.id,
          plan: redditGrowthPlan.value,
        })
        if (res.state) applyRedditGrowthState(res.state)
        showToast('已打开 Reddit 浏览任务，互动动作需人工确认')
      } catch(e) {
        showToast(e.message)
      } finally {
        redditGrowthSaving.value = false
      }
    }
    async function generateRedditCommentDraft() {
      redditGrowthDrafting.value = true
      try {
        await saveRedditGrowthPlan()
        const res = await api('POST', '/reddit-growth/draft/comment', {
          account_id: redditGrowthAccount.value.id,
          plan: redditGrowthPlan.value,
          target: redditGrowthDraft.value.target,
          targetUrl: redditGrowthDraft.value.targetUrl,
          community: redditGrowthDraft.value.community || redditGrowthTargets.value[0]?.name,
        })
        if (res.state) applyRedditGrowthState(res.state)
        if (res.draft) redditGrowthDraft.value = { ...redditGrowthDraft.value, ...res.draft }
        showToast('已生成真实 GLM 评论草稿并写入队列')
      } catch(e) {
        showToast(e.message)
      } finally {
        redditGrowthDrafting.value = false
      }
    }
    async function saveRedditDraftToQueue() {
      redditGrowthSaving.value = true
      try {
        const res = await api('POST', '/reddit-growth/tasks', {
          account_id: redditGrowthAccount.value.id,
          type: 'comment',
          community: redditGrowthDraft.value.community || redditGrowthTargets.value[0]?.name,
          targetTitle: redditGrowthDraft.value.target,
          targetUrl: redditGrowthDraft.value.targetUrl,
          draftText: redditGrowthDraft.value.text,
        })
        if (res.state) applyRedditGrowthState(res.state)
        showToast('评论草稿已保存到真实动作队列')
      } catch(e) {
        showToast(e.message)
      } finally {
        redditGrowthSaving.value = false
      }
    }
    async function confirmRedditGrowthTask(item) {
      redditGrowthSaving.value = true
      try {
        const res = await api('POST', `/reddit-growth/tasks/${item.id}/confirm`)
        if (res.state) applyRedditGrowthState(res.state)
        showToast('已确认并打开 Reddit 页面，请人工完成动作')
      } catch(e) {
        showToast(e.message)
      } finally {
        redditGrowthSaving.value = false
      }
    }
    async function skipRedditGrowthTask(item) {
      redditGrowthSaving.value = true
      try {
        const res = await api('POST', `/reddit-growth/tasks/${item.id}/skip`)
        if (res.state) applyRedditGrowthState(res.state)
        showToast('已跳过该动作')
      } catch(e) {
        showToast(e.message)
      } finally {
        redditGrowthSaving.value = false
      }
    }
    function accountStatusLabel(status) {
      return { active: '已登录', cooling: '冷却中', error: '异常' }[status] || '未登录'
    }
    async function deleteAccount(id) {
      if (!confirm('确认删除此账号？')) return
      await api('DELETE', `/accounts/${id}`)
      showToast('已删除')
      await loadAccounts()
    }

    // ---- 文章 ----
    const showArticleForm = ref(false)
    const editingArticle = ref({ title: '', content: '', summary: '' })
    // 平台侧状态：{article_id: [{platform, platform_label, item_id, platform_status, is_draft, deleted_at}]}
    const platformPosts = ref({})
    const platformDeleteSupported = ref([])
    // 注意：platformSyncing 这个名字上面（7644 行，热榜平台同步）已经占了，
    // 同一个 setup 作用域里重名会直接 SyntaxError 把整个应用打白，所以这里叫 platformStatusSyncing
    const platformStatusSyncing = ref(false)
    const platformSyncAt = ref('')
    // 分页：服务端分页，前端只持有当前页。articleTotal 是筛选后的总数（分页条用），
    // articleStats 是整库的篇数（概览卡片用），两者不是一回事
    const articlePage = ref(1)
    const articlePageSize = ref(20)
    // 发布历史页（原「文章管理」+「发帖任务」合并）的两个子 tab：文章/草稿 是主体，发帖任务是第二个
    const pubHistoryTab = ref('articles')
    function switchPubHistoryTab(tab) {
      pubHistoryTab.value = tab === 'tasks' ? 'tasks' : 'articles'
      if (pubHistoryTab.value === 'tasks') queuePageDataLoad('tasks')
      scrollContentTop()
    }
    const articleTotal = ref(0)
    const articleStats = ref({ total: 0, published: 0, draft: 0 })
    const articleLoading = ref(false)
    // 翻过的页顺手记下来：首页概览按 id/标题反查文章时，不一定正好落在当前页
    const articleCache = ref({})
    // 过滤：平台 / 状态 / 标题关键词。状态按平台侧记录优先，没记录时退回本地 status
    const articleFilter = ref({ platform: '', status: '', keyword: '' })
    function articleStatusKey(a) {
      const posts = platformPosts.value[a.id] || []
      if (posts.length) {
        const texts = posts.map(p => platformPostStatusText(p))
        if (texts.some(t => t === '已发布')) return 'published'
        if (texts.some(t => /未通过|失败|已删除/.test(t))) return 'failed'
        if (texts.some(t => /审核|定时待发/.test(t))) return 'pending'
        return 'draft'
      }
      // 风格中心「定时发布」建的稿：队列行还是 scheduled，平台侧还没记录，
      // 不能当草稿看（后端筛选也是这个口径）
      if (a.scheduled_at) return 'pending'
      return a.status === 'published' ? 'published' : 'draft'
    }
    // 定时标志的悬浮提示：把 '2026-10-20 09:00:00' 显示成「定时发布 · 10-20 09:00」
    function schedTooltip(a) {
      const at = String(a.scheduled_at_text || a.scheduled_at || '')
      if (!at) return ''
      const m = at.match(/^(\d{4})-(\d{2})-(\d{2})[ T](\d{2}):(\d{2})/)
      if (!m) return '定时发布 · ' + at
      return `定时发布 · ${m[2]}-${m[3]} ${m[4]}:${m[5]}`
    }
    // 状态列显示：用归并后的状态（articleStatusKey），不是本地 a.status
    // 这样定时待发的文章会显示"定时待发"而不是"草稿"
    const ARTICLE_STATUS_LABELS = {
      published: '已发布',
      pending: '定时待发',
      failed: '未通过',
      draft: '草稿',
    }
    const ARTICLE_STATUS_TONES = {
      published: 'status-success',
      pending: 'status-pending',
      failed: 'status-failed',
      draft: 'status-pending',
    }
    function articleStatusLabel(a) {
      return ARTICLE_STATUS_LABELS[articleStatusKey(a)] || '草稿'
    }
    function articleStatusTone(a) {
      return ARTICLE_STATUS_TONES[articleStatusKey(a)] || 'status-pending'
    }
    // 筛选也交给服务端了（平台/状态口径和后端 article_status_key 对齐），
    // 这里只做「回到第一页 + 重新拉数据」，输入框防抖一下免得每敲一个字都发请求
    let articleFilterTimer = null
    watch(articleFilter, () => {
      clearTimeout(articleFilterTimer)
      articleFilterTimer = setTimeout(() => {
        articlePage.value = 1
        loadArticles(1)
      }, 250)
    }, { deep: true })
    // 已发布的文章顺带把数据指标显示出来（阅读/点赞/评论），来源就是数据分析那套 article_metrics
    const articleMetrics = ref({})
    const metricsSyncing = ref(false)
    const metricsSyncAt = ref('')
    async function loadArticleMetrics() {
      try {
        const data = await api('GET', '/analytics/articles?days=90')
        const map = {}
        for (const item of (data.items || [])) {
          const key = item.article_id
          if (!key) continue
          // 同一篇可能有多天/多平台的快照，取最新那条
          const prev = map[key]
          if (!prev || String(item.metric_date || '') >= String(prev.metric_date || '')) map[key] = item
        }
        articleMetrics.value = map
      } catch(e) { /* 没有指标就不显示 */ }
      // 后台同步的时间戳，界面上标一下这份数据有多新
      try {
        const st = await api('GET', '/analytics/auto-sync')
        metricsSyncAt.value = st.last_at || ''
      } catch(e) { /* 状态取不到不影响显示 */ }
    }
    async function syncArticleMetrics() {
      metricsSyncing.value = true
      try {
        const res = await api('POST', '/analytics/sync', {})
        showToast(res.msg || '数据指标已同步')
        await loadArticleMetrics()
      } catch(e) { showToast(e.message) } finally {
        metricsSyncing.value = false
      }
    }
    function articleMetric(a) {
      return articleMetrics.value[a.id] || null
    }
    // 服务端已经切好片了，articles 里就是当前页
    const articleTotalPages = computed(() =>
      Math.max(1, Math.ceil(articleTotal.value / (articlePageSize.value || 20))))
    const pagedArticles = computed(() => articles.value || [])
    // 页码按钮只显示当前页附近 5 个，两百多页全列出来没法看
    const articlePageWindow = computed(() => {
      const total = articleTotalPages.value
      let start = Math.max(1, articlePage.value - 2)
      let end = Math.min(total, start + 4)
      start = Math.max(1, end - 4)
      const out = []
      for (let p = start; p <= end; p++) out.push(p)
      return out
    })
    function setArticlePage(p) {
      const next = Math.min(articleTotalPages.value, Math.max(1, p))
      if (next === articlePage.value) return
      articlePage.value = next
      loadArticles(next)
    }
    watch(articlePageSize, () => {
      articlePage.value = 1
      loadArticles(1)
    })

    async function loadArticles(targetPage) {
      const f = articleFilter.value || {}
      const wantPage = Number(targetPage) > 0 ? Number(targetPage) : (Number(articlePage.value) || 1)
      const qs = new URLSearchParams({
        page: String(wantPage),
        page_size: String(articlePageSize.value || 20),
      })
      if (f.platform) qs.set('platform', f.platform)
      if (f.status) qs.set('status', f.status)
      if ((f.keyword || '').trim()) qs.set('keyword', f.keyword.trim())
      articleLoading.value = true
      try {
        const data = await api('GET', `/articles?${qs}`)
        articles.value = data.items || []
        articleTotal.value = Number(data.total || 0)
        // 删到最后一篇时服务端会把页码收回去，以服务端返回的为准
        articlePage.value = Number(data.page || 1)
        if (data.stats) articleStats.value = data.stats
        loadTodayOverview()
        loadTodayPublish()
        for (const a of articles.value) articleCache.value[a.id] = a
      } finally {
        articleLoading.value = false
      }
      await loadPlatformPosts()
      loadArticleMetrics()
    }
    // 手上有 id 却没有这篇（不在当前页、也没翻过）时，单独取一篇回来
    async function fetchArticleById(id) {
      if (!id) return null
      try {
        const a = await api('GET', `/articles/${id}`)
        if (a && a.id) { articleCache.value[a.id] = a; return a }
      } catch(e) { /* 可能已被删除 */ }
      return null
    }
    async function loadPlatformPosts() {
      const ids = (articles.value || []).map(a => a.id)
      if (!ids.length) { platformPosts.value = {}; return }
      try {
        const res = await api('GET', `/articles/platform-posts?ids=${ids.join(',')}`)
        platformPosts.value = res.posts || {}
        platformDeleteSupported.value = res.delete_supported || []
      } catch (e) {
        platformPosts.value = {}
      }
    }
    async function syncPlatformStatus() {
      platformStatusSyncing.value = true
      try {
        // backfill=true：把历史 hotspot_publish_queue.result_json 里的平台 item_id 回填一次
        const res = await api('POST', '/articles/sync-platform-status', { backfill: true, size: 50 })
        const stats = res.stats || {}
        const failed = (stats.platforms || []).filter(p => !p.ok)
        platformSyncAt.value = new Date().toLocaleTimeString('zh-CN', { hour12: false })
        await loadPlatformPosts()
        if (failed.length) {
          showToast(`已同步 ${stats.updated || 0} 条；${failed.map(p => p.label + '：' + (p.reason || '失败')).join('；')}`)
        } else {
          showToast(`已同步 ${stats.updated || 0} 条平台状态，新对上 ${stats.linked || 0} 篇`)
        }
      } catch (e) {
        showToast(e.message)
      } finally {
        platformStatusSyncing.value = false
      }
    }
    // 平台回的状态码五花八门（百家号 publish、头条 status_desc 中文…），统一翻成人话
    const PLATFORM_STATUS_TEXT = [
      [/^(publish|published|success|online|normal)$/i, '已发布'],
      [/^(draft|unpublish)$/i, '草稿'],
      [/^(timer|timerpublish|scheduled)$/i, '定时待发'],
      [/^(reviewing|auditing|checking|pending)$/i, '审核中'],
      [/^(reject|rejected|fail|failed|forbid)$/i, '未通过'],
      [/^(delete|deleted|withdraw)$/i, '已删除'],
    ]
    function platformPostStatusText(post) {
      if (post.deleted_at) return '已在平台删除'
      if (post.is_draft) return '草稿'
      const raw = String(post.platform_status || '').trim()
      if (!raw) return '未知'
      for (const [re, label] of PLATFORM_STATUS_TEXT) {
        if (re.test(raw)) return label
      }
      return raw
    }
    function platformPostTone(post) {
      if (post.deleted_at) return 'status-failed'
      if (post.is_draft) return 'status-pending'
      const txt = platformPostStatusText(post)
      if (/未通过|失败|违规|已删除/.test(txt)) return 'status-failed'
      if (/草稿|定时待发/.test(txt)) return 'status-pending'
      if (/审核/.test(txt)) return 'status-pending'
      return 'status-success'
    }
    function deletablePlatformPosts(articleId) {
      // 只给「有 item_id + 该平台删除接口已接入 + 还没删过」的记录出按钮，
      // 没 item_id 就不给按钮——不能拿标题去平台删，会删错
      return (platformPosts.value[articleId] || []).filter(p =>
        p.item_id && !p.deleted_at && (platformDeleteSupported.value || []).includes(p.platform))
    }
    // 点标题：记到平台链接的直接打开线上那篇，没记到的退回本地正文
    function articlePlatformUrl(article) {
      return (platformPosts.value[article.id] || []).find(p => p.url && !p.deleted_at) || null
    }
    function articleTitleHint(article) {
      const post = articlePlatformUrl(article)
      return post ? `点击打开${post.platform_label}上已发布的这篇` : '还没记到平台链接，点击查看本地正文'
    }
    function openArticleTitle(article) {
      const post = articlePlatformUrl(article)
      if (post) { window.open(post.url, '_blank'); return }
      // 没记到平台 item_id 就没法拼出平台文章页（百家号/公众号发布链路没有平台侧反查），
      // 说清楚原因再退回本地正文，别让人以为点错了
      showToast('这篇还没记到平台作品 id，先点右上角「同步平台状态」；先给你打开本地正文')
      editArticle(article)
    }
    async function deletePlatformPost(article, post) {
      const tip = `确认在【${post.platform_label}】上删除这篇作品？\n\n标题：${article.title}\nitem_id：${post.item_id}\n\n平台侧删除不可撤回，本地记录会保留。`
      if (!confirm(tip)) return
      try {
        const res = await api('POST', `/articles/${article.id}/platform-delete`, { platform: post.platform })
        showToast(res.ok ? `已在${post.platform_label}删除` : (res.reason || '删除失败'))
        await loadPlatformPosts()
      } catch (e) {
        showToast(e.message)
      }
    }
    function openNewArticle() {
      editingArticle.value = { title: '', content: '', summary: '' }
      showArticleForm.value = true
    }
    function editArticle(a) {
      editingArticle.value = { ...a }
      showArticleForm.value = true
    }
    async function saveArticle() {
      if (!editingArticle.value.title) return showToast('标题不能为空')
      try {
        if (editingArticle.value.id) {
          await api('PUT', `/articles/${editingArticle.value.id}`, editingArticle.value)
          showToast('已更新')
        } else {
          await api('POST', '/articles', editingArticle.value)
          showToast('已保存草稿')
        }
        showArticleForm.value = false
        // 新建/改完回到第一页，否则新文章（按创建时间倒序在最前）不会出现在当前页
        await loadArticles(editingArticle.value.id ? articlePage.value : 1)
      } catch(e) { showToast(e.message) }
    }
    // 点账号卡片上的平台图标 -> 在专用 Chrome 里打开该平台的消费端首页
    async function openPlatformHome(account) {
      try {
        const res = await api('POST', '/platforms/open-home', { platform: account.platform })
        showToast('已在专用浏览器打开 ' + (account.platform_name || account.platform))
      } catch (e) {
        showToast(e.message)
      }
    }

    async function deleteArticle(id) {
      if (!confirm('确认删除此文章？')) return
      await api('DELETE', `/articles/${id}`)
      await loadArticles()
      showToast('已删除')
    }

    // ---- 素材中心 ----
    async function loadMaterials() {
      loadingMaterials.value = true
      try {
        const data = await api('GET', '/materials?limit=120')
        materials.value = data.items || []
        const ids = new Set(materials.value.map(item => item.id))
        selectedMaterialIds.value = selectedMaterialIds.value.filter(id => ids.has(id))
      } catch(e) {
        showToast(e.message)
      } finally {
        loadingMaterials.value = false
      }
    }
    async function addMaterialFromUrl() {
      if (!materialUrlForm.value.url.trim()) return showToast('请输入图片 URL')
      savingMaterial.value = true
      try {
        const data = await api('POST', '/materials/from-url', {
          ...materialUrlForm.value,
          tags: materialSharedTags.value,
        })
        if (data.asset?.id && !selectedMaterialIds.value.includes(data.asset.id)) {
          selectedMaterialIds.value.unshift(data.asset.id)
        }
        materialUrlForm.value.url = ''
        materialUrlForm.value.title = ''
        await loadMaterials()
        showMaterialAdd.value = false
        showToast('素材已入库')
      } catch(e) {
        showToast(e.message)
      } finally {
        savingMaterial.value = false
      }
    }
    async function crawlMaterials() {
      if (!materialCrawlForm.value.url.trim()) return showToast('请输入网页链接')
      crawlingMaterials.value = true
      try {
        const data = await api('POST', '/materials/crawl', {
          ...materialCrawlForm.value,
          tags: materialSharedTags.value || '网页抓取',
        })
        const newIds = (data.saved || []).map(item => item.id).filter(Boolean)
        selectedMaterialIds.value = [...new Set(newIds.concat(selectedMaterialIds.value))].slice(0, 12)
        await loadMaterials()
        showMaterialAdd.value = false
        showToast(data.msg || `已抓取 ${newIds.length} 张素材`)
      } catch(e) {
        showToast(e.message)
      } finally {
        crawlingMaterials.value = false
      }
    }
    function toggleMaterialSelection(id) {
      if (selectedMaterialIds.value.includes(id)) {
        selectedMaterialIds.value = selectedMaterialIds.value.filter(item => item !== id)
      } else {
        selectedMaterialIds.value = [id].concat(selectedMaterialIds.value).slice(0, 8)
      }
    }
    async function deleteMaterial(id) {
      if (!confirm('确认删除此素材？')) return
      try {
        await api('DELETE', `/materials/${id}`)
        selectedMaterialIds.value = selectedMaterialIds.value.filter(item => item !== id)
        await loadMaterials()
        showToast('素材已删除')
      } catch(e) {
        showToast(e.message)
      }
    }
    function normalizeImageKeyword(text) {
      let s = String(text || '').replace(/^#\d+\s*/, '').trim()
      s = s.replace(/[｜|].*$/, '').replace(/\s+/g, ' ')
      s = s.replace(/^(今日头条|微信公众号|百家号|微博热搜|知乎热榜)\s*/i, '').trim()
      return s.slice(0, 80)
    }
    // 文章管理行里点「关键词找图」时，拼一个队列项形状给 openTaskImageSearch
    function articleHotspotQueueItem(a) {
      const s = a.hotspot_source || {}
      return {
        id: s.queue_id,
        article_id: a.id,
        article_title: a.title,
        hotspot_title: s.hotspot_title,
        target_platform: s.target_platform,
        target_platform_label: s.target_platform_label,
      }
    }
    function openTaskImageSearch(item, type) {
      const keyword = normalizeImageKeyword(
        type === 'queue'
          ? (item.hotspot_title || item.article_title || '')
          : (item.article_title || '')
      )
      taskImageSearchTarget.value = { type, item }
      taskImageSearchContext.value = type === 'queue'
        ? `热点队列 #${item.id} · ${item.target_platform_label || hotspotPlatformName(item.target_platform)}`
        : `发帖任务 #${item.id} · ${item.account_platform || '-'}`
      taskImageSearchForm.value.keyword = keyword
      taskImageSearchForm.value.limit = taskImageSearchForm.value.limit || 6
      taskImageSearchResult.value = null
      taskImageSearchOpen.value = true
      nextTick(() => {
        const el = contentRef.value
        if (el) el.scrollTo({ top: 0, behavior: 'smooth' })
      })
    }
    function closeTaskImageSearch() {
      taskImageSearchOpen.value = false
      taskImageSearchResult.value = null
    }
    async function runTaskImageSearch() {
      const keyword = normalizeImageKeyword(taskImageSearchForm.value.keyword)
      if (!keyword) return showToast('请输入文章关键词')
      searchingTaskImages.value = true
      try {
        const target = taskImageSearchTarget.value || {}
        const item = target.item || {}
        const data = await api('POST', '/materials/search', {
          keyword,
          engine: taskImageSearchForm.value.engine || 'google',
          limit: taskImageSearchForm.value.limit || 6,
          tags: `文章关键词,${keyword},${taskImageSearchForm.value.engine || 'google'}`,
          article_id: item.article_id || (target.type === 'task' ? item.article_id : null),
          task_id: target.type === 'task' ? item.id : null,
          queue_id: target.type === 'queue' ? item.id : null,
          context_type: target.type || 'manual',
          role: 'body',
        })
        taskImageSearchResult.value = data
        const newIds = (data.assets || []).map(item => item.id).filter(Boolean)
        selectedMaterialIds.value = [...new Set(newIds.concat(selectedMaterialIds.value))].slice(0, 12)
        await loadMaterials()
        showToast(data.msg || `已入库 ${newIds.length} 张图片`)
      } catch(e) {
        showToast(e.message)
      } finally {
        searchingTaskImages.value = false
      }
    }
    function formatBytes(value) {
      const n = Number(value || 0)
      if (!Number.isFinite(n) || n <= 0) return '0 B'
      if (n >= 1024 * 1024) return (n / 1024 / 1024).toFixed(1).replace(/\.0$/, '') + ' MB'
      if (n >= 1024) return (n / 1024).toFixed(1).replace(/\.0$/, '') + ' KB'
      return Math.round(n) + ' B'
    }

    // ---- 发布 ----
    const showPublishModal = ref(false)
    const publishTarget = ref(null)
    const publishAccountIds = ref([])
    const publishRisk = ref('balanced')

    function publishArticle(a) {
      publishTarget.value = a
      publishAccountIds.value = []
      publishRisk.value = 'balanced'
      showPublishModal.value = true
    }
    async function confirmPublish() {
      if (publishAccountIds.value.length === 0) return showToast('请至少选择一个账号')
      try {
        const res = await api('POST', '/tasks', {
          article_id: publishTarget.value.id,
          account_ids: publishAccountIds.value,
          risk_level: publishRisk.value,
        })
        showToast(`已创建 ${res.created} 个发布任务`)
        showPublishModal.value = false
        await loadTasks()
        setPage('tasks', false)
      } catch(e) { showToast(e.message) }
    }

    // ---- 任务 ----
    async function loadTasks() {
      tasks.value = await api('GET', '/tasks')
    }
    function syncQueuedFromQueue() {
      const byId = {}
      for (const q of hotspotQueue.value) {
        if (!q.hotspot_id || q.status === 'success') continue
        if (!byId[q.hotspot_id]) byId[q.hotspot_id] = []
        if (!byId[q.hotspot_id].includes(q.target_platform)) byId[q.hotspot_id].push(q.target_platform)
      }
      queuedDetailPlatform.value = byId
      queuedDetailIds.value = Object.keys(byId)
    }
    async function loadHotspotQueue() {
      const data = await api('GET', '/hotspot-queue')
      hotspotQueue.value = data.items || []
      queueRunning.value = !!data.running
      if (!queueRunning.value) queueStopping.value = false
      syncQueuedFromQueue()
    }
    watch(hotspotQueue, syncQueuedFromQueue)
    async function startHotspotQueue() {
      try {
        const data = await api('POST', '/hotspot-queue/start')
        hotspotQueue.value = data.items || hotspotQueue.value
        queueRunning.value = !!data.running
        queueStopping.value = false
        showToast(data.started ? '热点队列已开启' : (data.state === 'empty' ? '队列为空' : '队列正在执行'))
        if (queueRunning.value) setTimeout(loadHotspotQueue, 1500)
      } catch(e) { showToast(e.message) }
    }
    async function stopHotspotQueue() {
      if (!queueRunning.value && !hotspotQueue.value.some(q => q.status === 'running')) return
      queueStopping.value = true
      try {
        const data = await api('POST', '/hotspot-queue/stop')
        hotspotQueue.value = data.items || hotspotQueue.value
        queueRunning.value = !!data.running
        showToast(data.stopped ? '已请求停止，队列将暂停' : '队列当前未执行')
        setTimeout(loadHotspotQueue, 1200)
      } catch(e) {
        queueStopping.value = false
        showToast(e.message)
      }
    }
    async function deleteHotspotQueueItem(id) {
      if (!confirm('确认删除此热点队列任务？')) return
      try {
        const data = await api('DELETE', `/hotspot-queue/${id}`)
        hotspotQueue.value = data.items || []
        queueRunning.value = !!data.running
        selectedQueueIds.value = selectedQueueIds.value.filter(i => i !== id)
        showToast('已删除')
      } catch(e) { showToast(e.message) }
    }
    function toggleSelectAllQueue(ev) {
      if (ev.target.checked) {
        selectedQueueIds.value = activeHotspotQueue.value.filter(q => q.status !== 'running').map(q => q.id)
      } else {
        selectedQueueIds.value = []
      }
    }
    async function batchDeleteHotspotQueueItems() {
      const ids = [...selectedQueueIds.value]
      if (!ids.length) return
      if (!confirm('确认删除选中的 ' + ids.length + ' 个队列任务？执行中的任务会自动跳过。')) return
      batchDeletingQueue.value = true
      try {
        const data = await api('POST', '/hotspot-queue/batch', { ids })
        hotspotQueue.value = data.items || []
        queueRunning.value = !!data.running
        selectedQueueIds.value = []
        const parts = ['已删除 ' + (data.deleted || 0) + ' 条']
        if (data.skipped_running) parts.push('跳过执行中 ' + data.skipped_running + ' 条')
        showToast(parts.join('，'))
      } catch(e) {
        showToast(e.message)
      } finally {
        batchDeletingQueue.value = false
      }
    }
    async function deleteTask(id) {
      if (!confirm('确认删除此任务？')) return
      await api('DELETE', `/tasks/${id}`)
      await loadTasks()
      showToast('已删除')
    }
    async function openQueueArticle(q) {
      if (!q.article_id) return
      // 列表分页后当前页里未必有这篇，直接按 id 取，拿不到再提示
      const article = findLocalArticle(q.article_id) || await fetchArticleById(q.article_id)
      if (!article) return showToast('这篇文章已删除')
      editArticle(article)
      setPage('articles', false)
    }

    // 从发布队列跳转风格中心，预览当前热点在对应平台的生成内容
    const STYLE_PREVIEW_PLATFORMS = ['baijiahao', 'weixin', 'toutiao', 'toutiao_micro']
    function isStylePreviewSupported(platform) {
      return STYLE_PREVIEW_PLATFORMS.includes(platform)
    }
    async function previewQueueItemInStyle(q) {
      const platform = q.target_platform
      if (!isStylePreviewSupported(platform)) {
        return showToast('该平台暂不支持风格预览')
      }
      if (!settingsForm.value.style_presets) {
        try { await loadSettings() } catch (e) {}
      }
      page.value = 'style'
      await nextTick()
      switchStyleWorkbenchTab('test')
      selectStylePlatform(platform)
      if (q.style_key) selectStylePreset(q.style_key)
      styleTestForm.value.topic = q.hotspot_title || ''
      styleTestForm.value.template_url = ''
      styleTestForm.value.template_text = ''
      setTimeout(() => runStyleTest({ silent: true }), 80)
      showToast('已跳转到发布中心，正在生成该热点预览')
    }

	    // ---- 热点 ----
	    const fetchingHot = ref(false)
	    const DEFAULT_HOTSPOT_PUBLISH_PLATFORM = 'baijiahao'
    function primaryPlatform(id) {
      const eid = sourceToLocalMap.value[id] || id
      const arr = hotspotPublishPlatforms.value[eid]
      return Array.isArray(arr) && arr.length ? arr[0] : DEFAULT_HOTSPOT_PUBLISH_PLATFORM
    }
    function isPlatformSelected(id, p) {
      return isPlatformQueued(id, p)
    }
    function ensureHotspotPublishPlatforms(list) {
      for (const h of list || []) {
        const eid = sourceToLocalMap.value[h.id] || h.id
        if (!Array.isArray(hotspotPublishPlatforms.value[eid])) {
          hotspotPublishPlatforms.value[eid] = []
        }
        ensureHotspotPublishStyle(eid)
      }
    }
    function ensureHotspotPublishStyle(id, platformOverride) {
      const eid = sourceToLocalMap.value[id] || id
      const platform = platformOverride || primaryPlatform(eid)
      const presets = stylePresetsForPlatform(platform)
      const current = hotspotPublishStyles.value[eid]
      if (!current || !presets.some(item => item.key === current)) {
        hotspotPublishStyles.value[eid] = defaultStyleKeyForPlatform(platform)
      }
      return hotspotPublishStyles.value[eid] || ''
    }
    function ensureAllHotspotStyles() {
      for (const id of Object.keys(hotspotPublishPlatforms.value || {})) {
        ensureHotspotPublishStyle(id)
      }
    }
	    async function loadHotspots() {
	      hotspots.value = await api('GET', '/hotspots?limit=50')
	      ensureHotspotPublishPlatforms(hotspots.value)
	    }
	    async function loadNewsnowSources() {
	      try {
	        const data = await api('GET', '/newsnow/sources')
	        // 仅过滤掉 redirect 别名源（如 xiaohongshu -> xiaohongshu-hot）：它们与目标源
	        // name/title 完全一致，抓取时又跟随 redirect 到同一目标，前端会显示成完全重复的项。
	        // 保留真实目标源及所有真正不同的子榜单（googletrends-us/-hk、wallstreetcn-quick/-news 等）。
	        newsnowSources.value = (data.items || []).filter(s => !s.redirect)
	        if (!newsnowSources.value.find(s => s.id === selectedNewsnowSource.value && !s.disabled)) {
	          const first = newsnowSources.value.find(s => !s.disabled)
	          if (first) selectedNewsnowSource.value = first.id
	        }
        // 聚合模式：固定第一个可用源，并预加载所有源到缓存（后端已预热，命中缓存秒回）
        if (!pinnedSourceId.value) {
          const first = newsnowSources.value.find(s => !s.disabled)
          if (first) pinnedSourceId.value = first.id
        }
        preloadAllSourceDetails()
	      } catch(e) {
	        showToast(e.message)
	      }
	    }
    async function loadNewsnowHot(force) {
      fetchingNewsnowHot.value = true
      selectedHotspotIds.value = []
      try {
        if (newsnowMode.value === 'aggregate') {
          // 聚合模式：刷新即重新预加载所有源（force=1 绕过后端 12h 缓存），并刷新当前展示源
          await preloadAllSourceDetails(!!force)
          if (force && displaySourceId.value) {
            await fetchSourceDetail(displaySourceId.value, true)
          }
        } else {
          if (!selectedNewsnowSource.value) return
          const params = new URLSearchParams({ source: selectedNewsnowSource.value, limit: '30' })
          if (force) params.set('force', '1')
          const data = await api('GET', `/newsnow/hot?${params.toString()}`)
          newsnowHotItems.value = data.items || []
          ensureHotspotPublishPlatforms(newsnowHotItems.value)
        }
      } catch(e) {
        showToast(e.message)
      } finally {
        fetchingNewsnowHot.value = false
      }
    }
    function switchNewsnowMode(mode) {
      if (newsnowMode.value === mode) return
      newsnowMode.value = mode
      newsnowHotItems.value = []
      selectedHotspotIds.value = []
      if (mode === 'aggregate') {
        if (!pinnedSourceId.value) {
          const first = newsnowSources.value.find(s => !s.disabled)
          if (first) pinnedSourceId.value = first.id
        }
        preloadAllSourceDetails()
      } else if (selectedNewsnowSource.value) {
        loadNewsnowHot()
      }
    }
    // 加载（或命中缓存）某个源的热榜详情。已加载且非强制时直接命中本地缓存，瞬时返回
    async function fetchSourceDetail(sid, force) {
      const cur = sourceDetailCache.value[sid]
      if (cur && cur.loading) return
      if (cur && cur.loaded && !force) return
      sourceDetailCache.value = {
        ...sourceDetailCache.value,
        [sid]: { items: cur ? cur.items : [], loading: true, loaded: !!(cur && cur.loaded), error: '' }
      }
      try {
        const data = await api('GET', `/newsnow/hot?source=${encodeURIComponent(sid)}&limit=50${force ? '&force=1' : ''}`)
        // 优先使用后端返回的真实源数据更新时间（NewsNow updatedTime），否则回退到本地请求时间
        const rawTs = data.updated_time
        const ts = rawTs ? (typeof rawTs === 'number' ? rawTs : new Date(rawTs).getTime()) : Date.now()
        sourceDetailCache.value = {
          ...sourceDetailCache.value,
          [sid]: { items: data.items || [], loading: false, loaded: true, ts, error: '' }
        }
        ensureHotspotPublishPlatforms(data.items || [])
      } catch(e) {
        sourceDetailCache.value = {
          ...sourceDetailCache.value,
          [sid]: { items: [], loading: false, loaded: true, error: e.message || '加载失败' }
        }
      }
    }
    // 进入聚合模式时后台预加载所有可用源（后端已预热，命中 12h 缓存近乎秒回），保证悬停实时切换
    let _newsnowPreloading = false
    async function preloadAllSourceDetails(force) {
      const ids = newsnowSources.value.filter(s => !s.disabled).map(s => s.id)
      if (!ids.length || _newsnowPreloading) return
      _newsnowPreloading = true
      try {
        const queue = [...ids], limit = 8
        async function worker() {
          while (queue.length) {
            const sid = queue.shift()
            const c = sourceDetailCache.value[sid]
            if (c && c.loaded && !force) continue
            await fetchSourceDetail(sid, force)
          }
        }
        await Promise.all(Array.from({ length: Math.min(limit, ids.length) }, worker))
      } finally {
        _newsnowPreloading = false
      }
    }
    // 点击源图标：固定(pin)该源并在下方加载其详情（命中缓存则瞬时）
    function onAggregateChipClick(s) {
      if (s.disabled) return
      pinnedSourceId.value = s.id
      hoverSourceId.value = null
      fetchSourceDetail(s.id)
    }
    // 悬停源图标：实时预览该源的缓存内容（已加载则瞬时切换）
    function onAggregateChipEnter(s) {
      if (s.disabled) return
      hoverSourceId.value = s.id
      fetchSourceDetail(s.id)
    }
    // 离开源图标区：恢复显示固定(pin)的源
    function onAggregateChipsLeave() {
      hoverSourceId.value = null
    }
    function closeSourceDetail() {
      pinnedSourceId.value = ''
      hoverSourceId.value = null
      queuedDetailIds.value = []
      queuedDetailPlatform.value = {}
    }
    function isQueuedDetail(id) {
      return queuedDetailIds.value.includes(id)
    }
    async function queueDetailItem(h) {
      if (queueingId.value === h.id) return
      const platforms = (Array.isArray(hotspotPublishPlatforms.value[h.id]) && hotspotPublishPlatforms.value[h.id].length)
        ? hotspotPublishPlatforms.value[h.id]
        : [DEFAULT_HOTSPOT_PUBLISH_PLATFORM]
      for (const p of platforms) {
        await addHotspotToQueue(h, p)
      }
    }
    function isPlatformQueued(hid, p) {
      const eid = sourceToLocalMap.value[hid] || hid
      const arr = queuedDetailPlatform.value[eid]
      return Array.isArray(arr) && arr.includes(p)
    }
    function markQueuedPlatform(hid, p) {
      const eid = sourceToLocalMap.value[hid] || hid
      const arr = Array.isArray(queuedDetailPlatform.value[eid]) ? [...queuedDetailPlatform.value[eid]] : []
      if (!arr.includes(p)) arr.push(p)
      queuedDetailPlatform.value = { ...queuedDetailPlatform.value, [eid]: arr }
      if (!queuedDetailIds.value.includes(eid)) queuedDetailIds.value.push(eid)
    }
    function unmarkQueuedPlatform(hid, p) {
      const eid = sourceToLocalMap.value[hid] || hid
      const arr = Array.isArray(queuedDetailPlatform.value[eid]) ? [...queuedDetailPlatform.value[eid]] : []
      const idx = arr.indexOf(p)
      if (idx >= 0) arr.splice(idx, 1)
      queuedDetailPlatform.value = { ...queuedDetailPlatform.value, [eid]: arr }
      if (!arr.length) queuedDetailIds.value = queuedDetailIds.value.filter(id => id !== eid)
    }
    async function queueByPlatform(h, p) {
      if (queueingId.value === h.id) return
      const eid = sourceToLocalMap.value[h.id] || h.id
      if (isPlatformQueued(h.id, p)) {
        await cancelQueueByPlatform(h, p)
        const cur = Array.isArray(hotspotPublishPlatforms.value[eid]) ? [...hotspotPublishPlatforms.value[eid]] : []
        const idx = cur.indexOf(p)
        if (idx >= 0) cur.splice(idx, 1)
        hotspotPublishPlatforms.value[eid] = cur
        return
      }
      const cur = Array.isArray(hotspotPublishPlatforms.value[eid]) ? [...hotspotPublishPlatforms.value[eid]] : []
      cur.push(p)
      hotspotPublishPlatforms.value[eid] = cur
      await addHotspotToQueue(h, p)
    }
    async function cancelQueueByPlatform(h, p) {
      try {
        const local = await ensureLocalHotspot(h)
        const items = hotspotQueue.value.filter(item => String(item.hotspot_id) === String(local.id))
        const q = items.find(item => item.target_platform === p)
        if (q) {
          const data = await api('DELETE', `/hotspot-queue/${q.id}`)
          hotspotQueue.value = data.items || []
          queueRunning.value = !!data.running
        }
        unmarkQueuedPlatform(h.id, p)
        unmarkQueuedPlatform(local.id, p)
        showToast('已取消入队')
      } catch(e) { showToast(e.message) }
    }
    function selectedCountInSource(sd) {
      return sd.items.filter(h => isHotspotSelected(h.id)).length
    }
    function batchCheckClass(sd) {
      const n = sd.items.length
      const sel = selectedCountInSource(sd)
      return { on: n > 0 && sel === n, partial: sel > 0 && sel < n }
    }
    function toggleSelectAllInSource(sd) {
      const ids = sd.items.map(h => h.id)
      const allSel = ids.length > 0 && ids.every(id => selectedHotspotIds.value.includes(id))
      if (allSel) {
        selectedHotspotIds.value = selectedHotspotIds.value.filter(id => !ids.includes(id))
      } else {
        const set = new Set([...selectedHotspotIds.value, ...ids])
        selectedHotspotIds.value = [...set]
      }
    }
    async function batchQueueSourceItems(sd) {
      const items = sd.items.filter(h => selectedHotspotIds.value.includes(h.id))
      if (!items.length) return
      const platforms = batchPlatforms.value.slice()
      if (!platforms.length) { showToast('请先选择至少一个目标平台'); return }
      batchQueueing.value = true
      try {
        let ok = 0, fail = 0
        const failedTitles = []
        for (const h of items) {
          hotspotPublishPlatforms.value[h.id] = platforms
          for (const p of platforms) {
            try { await addHotspotToQueue(h, p); ok++ }
            catch(e) { fail++; failedTitles.push(h.title) }
          }
        }
        try {
          const data = await api('GET', '/hotspot-queue')
          hotspotQueue.value = data.items || hotspotQueue.value
          queueRunning.value = !!data.running
        } catch(e) {}
        if (fail === 0) {
          showToast(`成功入队 ${ok} 条`)
          selectedHotspotIds.value = []
        } else {
          showToast(`入队 ${ok} 成功 / ${fail} 失败${failedTitles.length ? '：' + failedTitles.slice(0,2).join('、') : ''}`)
        }
      } catch(e) {
        showToast(e.message)
      } finally {
        batchQueueing.value = false
      }
    }
	    function isHotspotSelected(id) {
	      return selectedHotspotIds.value.includes(id)
	    }
	    function toggleHotspotSelected(id) {
	      const idx = selectedHotspotIds.value.indexOf(id)
	      if (idx >= 0) selectedHotspotIds.value.splice(idx, 1)
	      else selectedHotspotIds.value.push(id)
	    }
	    function toggleSelectAllHotspots() {
	      if (selectedHotspotIds.value.length === newsnowHotItems.value.length && newsnowHotItems.value.length > 0) {
	        selectedHotspotIds.value = []
	      } else {
	        selectedHotspotIds.value = newsnowHotItems.value.map(h => h.id)
	      }
	    }
	    function ensureBatchStyle() {
	      const presets = stylePresetsForPlatform(batchPublishPlatform.value)
	      if (presets.length && !presets.find(p => p.key === batchPublishStyle.value)) {
	        batchPublishStyle.value = presets[0].key
	      }
	      return batchPublishStyle.value
	    }
	    function highlightKeyword(text) {
	      const kw = newsnowKeyword.value.trim()
	      if (!kw) return text
	      try {
	        const esc = kw.replace(/[.*+?^${}()|[\]\\]/g, '\\$&')
	        return text.replace(new RegExp(esc, 'gi'), m => `<mark style="background:#fef3c7;color:#92400e;padding:0 2px;border-radius:2px;">${m}</mark>`)
	      } catch(e) { return text }
	    }
	    async function batchAddToQueue() {
	      if (!selectedHotspotIds.value.length) return
	      batchQueueing.value = true
	      const platform = batchPublishPlatform.value
	      const styleKey = ensureBatchStyle()
	      const targets = newsnowHotItems.value.filter(h => selectedHotspotIds.value.includes(h.id))
	      let ok = 0, fail = 0
	      const failedTitles = []
	      try {
	        const results = await Promise.allSettled(targets.map(async h => {
	          hotspotPublishPlatforms.value[h.id] = [platform]
	          hotspotPublishStyles.value[h.id] = styleKey
	          const localHotspot = await ensureLocalHotspot(h)
	          hotspotPublishPlatforms.value[localHotspot.id] = [platform]
	          hotspotPublishStyles.value[localHotspot.id] = styleKey
	          markQueuedPlatform(h.id, platform)
	          return api('POST', `/hotspots/${localHotspot.id}/queue`, { platform, style_key: styleKey })
	        }))
	        results.forEach((r, i) => {
	          if (r.status === 'fulfilled') ok++
	          else { fail++; failedTitles.push(targets[i].title) }
	        })
	        // 刷新队列
	        try {
	          const data = await api('GET', '/hotspot-queue')
	          hotspotQueue.value = data.items || hotspotQueue.value
	          queueRunning.value = !!data.running
	        } catch(e) {}
	        if (fail === 0) {
	          showToast(`成功入队 ${ok} 条到${hotspotPlatformName(platform)} · ${stylePresetName(platform, styleKey)}`)
	          selectedHotspotIds.value = []
	        } else {
	          showToast(`入队 ${ok} 成功 / ${fail} 失败${failedTitles.length ? '：' + failedTitles.slice(0,2).join('、') : ''}`)
	        }
	      } catch(e) {
	        showToast(e.message)
	      } finally {
	        batchQueueing.value = false
	      }
	    }
	    function selectNewsnowSource(sourceId) {
	      if (selectedNewsnowSource.value === sourceId) return
	      selectedNewsnowSource.value = sourceId
	      loadNewsnowHot()
	    }
	    async function fetchHotspots() {
	      fetchingHot.value = true
      try {
        await api('POST', '/hotspots/fetch')
        showToast('热点抓取已启动，稍后刷新页面查看')
        setTimeout(async () => {
          await loadHotspots()
          fetchingHot.value = false
        }, 3000)
      } catch(e) {
        showToast(e.message)
        fetchingHot.value = false
	      }
	    }
	    async function ensureLocalHotspot(h) {
	      if (h.id && !String(h.id).includes(':')) return h
	      const source = newsnowSources.value.find(s => s.id === h.source_id)
	      const data = await api('POST', '/newsnow/import', {
	        title: h.title,
	        url: h.url,
	        heat_score: h.heat_score || 0,
	        source_id: h.source_id || selectedNewsnowSource.value,
	        source_label: h.source_label || (source && source.label) || h.platform || 'NewsNow',
	      })
      const local = data.hotspot
      sourceToLocalMap.value = { ...sourceToLocalMap.value, [h.id]: local.id }
      if (!hotspots.value.find(item => item.id === local.id)) {
	        hotspots.value = [local].concat(hotspots.value).slice(0, 80)
	      }
	      const srcPlat = Array.isArray(hotspotPublishPlatforms.value[h.id]) && hotspotPublishPlatforms.value[h.id].length
	        ? hotspotPublishPlatforms.value[h.id]
	        : [DEFAULT_HOTSPOT_PUBLISH_PLATFORM]
	      hotspotPublishPlatforms.value[local.id] = srcPlat
	      hotspotPublishStyles.value[local.id] = hotspotPublishStyles.value[h.id] || ensureHotspotPublishStyle(local.id)
	      return local
	    }
	    function hotspotToArticle(h) {
	      if (h && h.url) {
	        window.open(h.url, '_blank', 'noopener,noreferrer')
	        return
	      }
	      editingArticle.value = {
	        title: h.title,
	        content: `## ${h.title}\n\n（基于热点"${h.title}"创作）\n\n`,
	        summary: '',
	      }
	      showArticleForm.value = true
	      setPage('articles', false)
	    }
	    const publishingId = ref(null)
    const interpretingId = ref(null)
    const interpretModal = ref({ open: false, loading: false, title: '', text: '', hotspotId: null, saving: false })
	    const hotspotPublishPlatforms = ref({})
	    const hotspotPublishStyles = ref({})
	    const hotspotPublishMaxChars = ref({})
	    async function commentAndPublishHotspot(h) {
	      publishingId.value = h.id
	      const platforms = (Array.isArray(hotspotPublishPlatforms.value[h.id]) && hotspotPublishPlatforms.value[h.id].length)
	        ? hotspotPublishPlatforms.value[h.id]
	        : [DEFAULT_HOTSPOT_PUBLISH_PLATFORM]
	      try {
	        for (const platform of platforms) {
	          const styleKey = ensureHotspotPublishStyle(h.id, platform)
	          const maxChars = hotspotPublishMaxChars.value[h.id] || 0
	          const localHotspot = await ensureLocalHotspot(h)
	          hotspotPublishPlatforms.value[localHotspot.id] = platforms
	          hotspotPublishStyles.value[localHotspot.id] = styleKey
	          hotspotPublishMaxChars.value[localHotspot.id] = maxChars
	          const r = await api('POST', `/hotspots/${localHotspot.id}/comment-publish`, { platform, style_key: styleKey, max_chars: maxChars || undefined })
          showToast(r.msg || `已写入${hotspotPlatformName(platform)}编辑页`)
          markQueuedPlatform(h.id, platform)
	        }
	        await loadArticles()
	      } catch(e) { showToast(e.message) }
	      finally { publishingId.value = null }
	      }
	      async function interpretHotspot(h) {
	      interpretingId.value = h.id
	      interpretModal.value = { open: true, loading: true, title: h.title, text: '', hotspotId: h.id, saving: false }
	      try {
	        const localHotspot = await ensureLocalHotspot(h)
	        const r = await api('POST', `/hotspots/${localHotspot.id}/interpret`, { save: false })
	        interpretModal.value.text = (r.interpretation && r.interpretation.content) || '(无内容返回)'
	      } catch(e) {
	        interpretModal.value.text = '解读失败：' + (e.message || e)
	        showToast(e.message)
	      } finally {
	        interpretModal.value.loading = false
	        interpretingId.value = null
	      }
	      }
	      function closeInterpretModal() {
	      interpretModal.value.open = false
	      }
	      async function saveInterpretToArticle() {
	      const m = interpretModal.value
	      if (!m.hotspotId || !m.text) return
	      m.saving = true
	      try {
	        const r = await api('POST', `/hotspots/${m.hotspotId}/interpret`, { save: true, title: m.title, content: m.text })
	        showToast(r.msg || '已落库为文章草稿')
	        closeInterpretModal()
	        await loadArticles()
	      } catch(e) { showToast(e.message) } finally { m.saving = false }
	      }
	      async function addHotspotToQueue(h, platformOverride) {
	      queueingId.value = h.id
	      const selected = (Array.isArray(hotspotPublishPlatforms.value[h.id]) && hotspotPublishPlatforms.value[h.id].length)
	        ? hotspotPublishPlatforms.value[h.id]
	        : [DEFAULT_HOTSPOT_PUBLISH_PLATFORM]
	      const platform = platformOverride || selected[0]
	      if (!selected.includes(platform)) {
	        hotspotPublishPlatforms.value[h.id] = [...selected, platform]
	      }
	      const styleKey = ensureHotspotPublishStyle(h.id, platform)
	      const maxChars = hotspotPublishMaxChars.value[h.id] || 0
	      try {
	        const localHotspot = await ensureLocalHotspot(h)
	        hotspotPublishPlatforms.value[localHotspot.id] = hotspotPublishPlatforms.value[h.id]
	        hotspotPublishStyles.value[localHotspot.id] = styleKey
	        hotspotPublishMaxChars.value[localHotspot.id] = maxChars
	        const data = await api('POST', `/hotspots/${localHotspot.id}/queue`, { platform, style_key: styleKey, max_chars: maxChars || undefined })
	        hotspotQueue.value = data.items || hotspotQueue.value
	        queueRunning.value = !!data.running
        markQueuedPlatform(h.id, platform)
        showToast(`已加入${hotspotPlatformName(platform)}发布队列 · ${stylePresetName(platform, styleKey)}`)
      } catch(e) { showToast(e.message) }
      finally { queueingId.value = null }
    }
	    function hotspotPlatformName(p) {
	      return { baijiahao: '百家号', weixin: '微信公众号', toutiao: '头条文章', toutiao_micro: '微头条' }[p || DEFAULT_HOTSPOT_PUBLISH_PLATFORM] || p
	    }
	    function hotspotPlatformLabel(h) {
	      if (h.platform_label) return h.platform_label
	      const p = h.platform || ''
	      if (String(p).startsWith('newsnow:')) {
	        const sourceId = String(p).split(':')[1]
	        const source = newsnowSources.value.find(s => s.id === sourceId)
	        return source ? source.label : sourceId
	      }
	      return { weibo: '微博热搜', zhihu: '知乎热榜' }[p] || p
	    }

	    // ---- 数据分析 ----
		    async function loadAnalytics() {
		      const articleParam = analyticsFocusedArticleId.value ? `&article_id=${encodeURIComponent(analyticsFocusedArticleId.value)}` : ''
		      const params = `days=${analyticsDays.value}&platform=${encodeURIComponent(analyticsPlatform.value || '')}${articleParam}`
      try {
        const [overview, platformData, articleData, trendData, snapshotData] = await Promise.all([
          api('GET', `/analytics/overview?${params}`),
          api('GET', `/analytics/platforms?${params}`),
          api('GET', `/analytics/articles?${params}&limit=80`),
          api('GET', `/analytics/trends?${params}`),
          api('GET', `/analytics/snapshots?platform=${encodeURIComponent(analyticsPlatform.value || '')}&limit=12`),
        ])
        analyticsOverview.value = overview || {}
        analyticsPlatformRows.value = platformData.items || []
        analyticsArticles.value = articleData.items || []
        analyticsTrends.value = trendData.items || []
        analyticsSnapshots.value = snapshotData.items || []
        analyticsLastSync.value = overview.last_sync || ''
      } catch(e) {
	        showToast(e.message)
	      }
	    }
	    async function openArticleAnalytics(article, preferredPlatform = '') {
	      const platform = preferredPlatform || article.analytics_platform || (article.platforms || [])[0] || ''
	      if (!platform) return showToast('这篇文章还没有关联平台数据')
	      analyticsPlatform.value = platform === 'toutiao_micro' ? 'toutiao' : platform
	      analyticsFocusedArticleId.value = article.id || null
	      analyticsFocusedArticle.value = article
	      setPage('analytics', false)
	      showToast(`正在打开${platformNameForAnalytics(analyticsPlatform.value)}数据分析`)
	      await loadAnalytics()
	      showToast(`已切到${platformNameForAnalytics(analyticsPlatform.value)}数据分析：${article.title || ''}`)
	    }
	    async function changeAnalyticsPlatform() {
	      analyticsFocusedArticleId.value = null
	      analyticsFocusedArticle.value = null
	      await loadAnalytics()
	      maybeAutoSyncAnalytics()
	    }
	    async function clearArticleAnalyticsFilter() {
	      analyticsFocusedArticleId.value = null
	      analyticsFocusedArticle.value = null
	      await loadAnalytics()
	    }
    function platformNameForAnalytics(platform) {
      return (analyticsPlatformsOptions.find(p => p.value === platform) || {}).label || platform || '全部平台'
    }
    // 平台图标悬浮提示：展示该平台在对比表中的汇总数据
    function analyticsPlatformTip(platform) {
      const rows = analyticsPlatformRows.value || []
      const row = rows.find(r => r.platform === platform)
      const name = platformNameForAnalytics(platform)
      if (!row) return name + '：暂无数据'
      const parts = [
        '阅读 ' + numFmt(row.reads),
        '展现 ' + numFmt(row.impressions),
        '点赞 ' + numFmt(row.likes),
        '评论 ' + numFmt(row.comments),
        '粉丝 ' + numFmt(row.followers || row.followers_delta),
      ]
      return name + '：' + parts.join(' · ')
    }
	    async function syncAnalytics(platform = '') {
      syncingAnalytics.value = true
      try {
        const r = await fetch(API + '/analytics/sync', {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({ platform: platform || '' }),
        })
        const data = await r.json().catch(() => ({}))
        if (!r.ok && r.status !== 207) throw new Error(data.detail || '同步失败')
        const saved = data.metrics_saved || 0
        const failed = (data.errors || []).length
        showToast(failed ? `同步完成，保存 ${saved} 条，${failed} 个平台需检查` : `同步完成，保存 ${saved} 条数据`)
        await loadAnalytics()
      } catch(e) {
        showToast(e.message)
      } finally {
        syncingAnalytics.value = false
      }
    }

    // ---- 数据分析自动同步 ----
    // 进入页面 / 切换平台 / 停留期间:数据超过 30 分钟未更新就自动同步创作者中心
    const ANALYTICS_AUTO_SYNC_MS = 30 * 60 * 1000
    function analyticsAutoSyncDue() {
      if (!analyticsLastSync.value) return true
      const t = Date.parse(String(analyticsLastSync.value).replace(' ', 'T'))
      if (Number.isNaN(t)) return true
      return Date.now() - t >= ANALYTICS_AUTO_SYNC_MS
    }
    async function maybeAutoSyncAnalytics() {
      if (page.value !== 'analytics') return
      if (!analyticsAutoSyncDue()) return
      if (syncingAnalytics.value) return
      showToast('数据超过 30 分钟未同步，正在自动同步创作者中心…')
      try { await syncAnalytics(analyticsPlatform.value || '') } catch(e) { /* syncAnalytics 内部已提示 */ }
    }
    setInterval(() => { maybeAutoSyncAnalytics() }, 60 * 1000)

    // ---- 配置中心 ----
    function cloneStyleProfile(profile = {}) {
      return JSON.parse(JSON.stringify(profile || {}))
    }
    function stripStyleTuneMarker(text) {
      return String(text || '').replace(/\n?本次调节：[\s\S]*$/g, '').trim()
    }
    function styleTuneModeMeta(key = styleTuneForm.value.mode) {
      return styleTuneModes.find(item => item.key === key) || styleTuneModes[0]
    }
    function setStyleTuneMode(key) {
      styleTuneForm.value.mode = key
      applyStyleTuneToRunProfile()
    }
    function sliderLevel(value, low, high) {
      const n = Number(value || 0)
      if (n >= high) return '高'
      if (n <= low) return '低'
      return '中'
    }
    function styleTuneSentLengthLabel(value) {
      return { short: '短句为主', mixed: '长短句混合', long: '偏长句但不拖沓' }[value || 'mixed'] || '长短句混合'
    }
    function mergeStyleTuneText(baseText, tuneText) {
      const base = stripStyleTuneMarker(baseText)
      return (base ? base + '\n' : '') + '本次调节：' + tuneText
    }
    function applyStyleTuneToRunProfile() {
      if (!styleRunProfile.value || !Object.keys(styleRunProfile.value).length) {
        styleRunProfile.value = cloneStyleProfile(currentStyleProfile.value)
      }
      const mode = styleTuneModeMeta()
      const closeness = Number(styleTuneForm.value.closeness || 70)
      const colloquial = Number(styleTuneForm.value.colloquial || 60)
      const opinion = Number(styleTuneForm.value.opinion || 45)
      const rewriteGuard = Number(styleTuneForm.value.rewrite_guard || 90)
      const paragraphs = Number(styleTuneForm.value.paragraphs || 3)
      const sentenceLabel = styleTuneSentLengthLabel(styleTuneForm.value.sentence_length)
      const hashtagText = Number(styleTuneForm.value.hashtags || 0) <= 0
        ? '不强制加话题标签'
        : `最多 ${Number(styleTuneForm.value.hashtags || 0)} 个自然话题标签`
      const extra = String(styleTuneForm.value.extra_prompt || '').trim()
      // 「贴近度 / 去重强度 / 提炼参考正文」只在风格复制 tab 成立——风格测试没有参考正文，
      // 塞这些等于跟模型描述一个不存在的原文，会实际影响生成质量。两个 tab 在这里隔离。
      const useReference = styleWorkbenchTab.value === 'copy'
      const closenessText = `只抽象参考正文的段落节奏、句式密度和语气强度，贴近度 ${closeness}%，不搬运原文事实和句子`
      const noCopyText = `去重强度 ${rewriteGuard}%，不得连续复用参考正文超过 8 个汉字，不照搬原文句子、比喻、转折和收尾`
      const structureText = useReference
        ? `${mode.desc}；先提炼参考正文每段主旨，再围绕测试主题重新组织；控制为 ${paragraphs} 段`
        : `${mode.desc}；围绕测试主题自行组织；控制为 ${paragraphs} 段`
      const openingText = mode.key === 'opinion_hook'
        ? '第一句先给判断或反差点，不写新闻通稿式背景'
        : (useReference ? '第一句贴近参考正文的进入方式，但换成全新的表达' : '第一句直接切入主题，不写新闻通稿式背景')
      const extraText = useReference
        ? ['风格 copy 是学习写法，不是照抄原文；生成前先判断参考正文每段主旨和表达策略，再用新主题重写', extra].filter(Boolean).join('；')
        : extra
      styleRunProfile.value = {
        ...styleRunProfile.value,
        stance: styleTuneForm.value.stance,
        tone: mergeStyleTuneText(
          styleRunProfile.value.tone || currentStyleProfile.value.tone,
          `${mode.name}；口语化${sliderLevel(colloquial, 35, 75)}（${colloquial}%）；观点强度${sliderLevel(opinion, 35, 70)}（${opinion}%）；表达要像真人重新写`
        ),
        structure: mergeStyleTuneText(
          styleRunProfile.value.structure || currentStyleProfile.value.structure,
          structureText
        ),
        opening: mergeStyleTuneText(
          styleRunProfile.value.opening || currentStyleProfile.value.opening,
          openingText
        ),
        paragraph_rule: mergeStyleTuneText(
          styleRunProfile.value.paragraph_rule || currentStyleProfile.value.paragraph_rule,
          `${paragraphs} 段；${sentenceLabel}；每段只推进一个信息点`
        ),
        hashtag_rule: mergeStyleTuneText(styleRunProfile.value.hashtag_rule || currentStyleProfile.value.hashtag_rule, hashtagText),
        material_usage: useReference
          ? mergeStyleTuneText(styleRunProfile.value.material_usage || currentStyleProfile.value.material_usage, closenessText)
          : stripStyleTuneMarker(styleRunProfile.value.material_usage || currentStyleProfile.value.material_usage),
        forbidden: useReference
          ? mergeStyleTuneText(styleRunProfile.value.forbidden || currentStyleProfile.value.forbidden, noCopyText)
          : stripStyleTuneMarker(styleRunProfile.value.forbidden || currentStyleProfile.value.forbidden),
        extra_prompt: mergeStyleTuneText(
          styleRunProfile.value.extra_prompt || currentStyleProfile.value.extra_prompt,
          extraText
        ),
      }
    }
    function resetStyleRunProfile() {
      styleRunProfile.value = cloneStyleProfile(currentStyleProfile.value)
      applyStyleTuneToRunProfile(false)
      showToast('已重置滑杆（以当前风格为准）')
    }
    // 采集本次生成配置快照，供「对比上次」展示差异
    function captureStyleRunSnapshot() {
      return {
        platform: selectedStylePlatform.value,
        style: currentStyleProfile.value?.name || currentStylePresetKey.value,
        topic: styleTestForm.value.topic,
        stance: styleTuneForm.value.stance,
        mode: styleTuneForm.value.mode,
        closeness: styleTuneForm.value.closeness,
        colloquial: styleTuneForm.value.colloquial,
        opinion: styleTuneForm.value.opinion,
        rewrite_guard: styleTuneForm.value.rewrite_guard,
        paragraphs: styleTuneForm.value.paragraphs,
        sentence_length: styleTuneForm.value.sentence_length,
        hashtags: styleTuneForm.value.hashtags,
      }
    }
    // 把当前滑杆+文本调整固化进「当前风格」并保存到后端，使真实发布队列也生效
    async function bakeStyleRunProfile() {
      try {
        styleRunProfile.value = cloneStyleProfile(currentStyleProfile.value)
        applyStyleTuneToRunProfile(false)
        const platform = selectedStylePlatform.value
        const key = currentStylePresetKey.value
        const tuned = { ...styleRunProfile.value }
        const list = (settingsForm.value.style_presets && settingsForm.value.style_presets[platform]) || []
        const idx = list.findIndex(p => p.key === key)
        if (idx >= 0) {
          settingsForm.value.style_presets[platform][idx] = { ...list[idx], ...tuned }
        } else if (settingsForm.value.style_profiles) {
          settingsForm.value.style_profiles[platform] = { ...(settingsForm.value.style_profiles[platform] || {}), ...tuned }
        }
        await saveSettings()
        showToast('已把当前调整固化到「' + (currentStyleProfile.value?.name || '当前风格') + '」并保存')
      } catch (e) {
        showToast(e.message)
      }
    }
    function stanceLabel(s) {
      return ({ neutral: '中立', opinionated: '有观点', strong: '强观点' })[s] || s || '中立'
    }
    function selectStylePlatform(platform) {
      if (!platform) return
      selectedStylePlatform.value = platform
      styleTestResult.value = null
      styleReferenceAnalysis.value = null
      setTimeout(() => {
        styleRunProfile.value = cloneStyleProfile(currentStyleProfile.value)
        applyStyleTuneToRunProfile(false)
      }, 0)
    }
    async function loadSettings() {
      try {
        const data = await api('GET', '/settings')
        settingsForm.value = normalizeSettings(data.settings || defaultSettings())
        ensureAllHotspotStyles()
        styleRunProfile.value = cloneStyleProfile(currentStyleProfile.value)
        await loadAutoEnqueueConfig()
        loadDailyPipelineStatus(true)
      } catch(e) {
        showToast(e.message)
      }
    }
    // ---- 配置中心「风控」：选题内容风控规则（只读展示 + 命中自测）----
    // 规则写死在后端（core.py / tasks_newsnow_hotspots.py），这里只负责展示，避免用户
    // 在配置页只看到「操作拟人档位」却不知道选题会被哪些词拦。
    const riskRules = ref(null)
    const riskGroupOpen = ref({})
    const riskCollapseLimit = 24
    async function loadRiskRules() {
      try {
        riskRules.value = await api('GET', '/risk/rules')
      } catch (e) {
        riskRules.value = null
      }
    }
    function riskGroupExpanded(key) {
      return !!riskGroupOpen.value[key]
    }
    function toggleRiskGroup(key) {
      riskGroupOpen.value = { ...riskGroupOpen.value, [key]: !riskGroupOpen.value[key] }
    }
    function riskGroupItems(g) {
      const items = (g && g.block_keywords) || []
      if (items.length <= riskCollapseLimit || riskGroupExpanded(g.key)) return items
      return items.slice(0, riskCollapseLimit)
    }
    // ── 风控拦截历史：生成/入队/发布 各环节被硬拦下来的记录（后端 core.record_risk_block 落库）
    const riskBlockLog = ref([])
    const riskBlockLogLoading = ref(false)
    async function loadRiskBlockLog() {
      riskBlockLogLoading.value = true
      try {
        const d = await api('GET', '/risk/block-log?limit=100')
        riskBlockLog.value = (d && d.items) || []
      } catch (e) { /* 静默：拉不到不影响风控配置本身 */ }
      riskBlockLogLoading.value = false
    }
    async function clearRiskBlockLog() {
      if (!riskBlockLog.value.length) return
      try {
        await api('DELETE', '/risk/block-log')
        riskBlockLog.value = []
        showToast('已清空拦截历史')
      } catch (e) { showToast(e.message || '清空失败') }
    }
    const riskTestText = ref('')
    const riskChecking = ref(false)
    const riskTestResult = ref(null)
    async function runRiskCheck() {
      const text = (riskTestText.value || '').trim()
      if (!text) { riskTestResult.value = null; return }
      riskChecking.value = true
      try {
        riskTestResult.value = await api('POST', '/risk/check', { text })
      } catch (e) {
        riskTestResult.value = { blocked: false, hits: [], watch_hits: [], image_hits: [], categories: [] }
      } finally {
        riskChecking.value = false
      }
    }
    // ---- 自动入队 ----
    const autoEnqueueConfig = ref(defaultAutoEnqueueConfig())
    const autoEnqueueDomains = ref([])
    const autoEnqueueTargetList = computed(() =>
      autoEnqueuePlatforms.filter(p => (autoEnqueueConfig.value.target_platforms || []).includes(p.value))
    )
    const autoEnqueueSaving = ref(false)
    const autoEnqueueRunning = ref(false)
    const autoEnqueueProgress = ref({ done: 0, total: 0, current: '' })
    let autoEnqueuePoll = null
    const autoEnqueueResult = ref(null)
    // 统一过滤规则默认值（与后端 DEFAULT_FILTER_RULES 对齐）
    function defaultAutoEnqueueConfig() {
      const mk = (mx) => ({ enabled: true, min_heat: 0, risk_level: 'balanced', style_key: '', max_enqueue_per_run: mx })
      return {
        enabled: false,
        interval_minutes: 30,
        sources: [],
        use_glm_check: true,
        glm_on_error: 'allow',
        filter_rules: JSON.parse(JSON.stringify(DEFAULT_FILTER_RULES)),
        target_platforms: ['baijiahao', 'toutiao_micro'],
        risk_level: 'balanced',
        max_enqueue_per_run: 8,
        refresh_before_run: true,
        platforms: {
          baijiahao: mk(3),
          weixin: mk(2),
          toutiao: mk(3),
          toutiao_micro: mk(5),
        },
      }
    }
    // 规则编辑辅助
    function ruleValuesText(rule) { return (rule.values || []).join('，') }
    function setRuleValues(rule, v) { rule.values = String(v || '').split(/[，,]/).map(s => s.trim()).filter(Boolean) }
    function toggleRuleDomain(rule, value) {
      if (!Array.isArray(rule.values)) rule.values = []
      const i = rule.values.indexOf(value)
      if (i >= 0) rule.values.splice(i, 1); else rule.values.push(value)
    }
    function addFilterRule() {
      if (!Array.isArray(autoEnqueueConfig.value.filter_rules)) autoEnqueueConfig.value.filter_rules = []
      autoEnqueueConfig.value.filter_rules.push({ id: 'r' + Date.now(), type: 'keyword', action: 'block', enabled: true, label: '新规则', values: [] })
    }
    function removeFilterRule(idx) {
      autoEnqueueConfig.value.filter_rules.splice(idx, 1)
    }
    async function loadAutoEnqueueConfig() {
      try {
        const data = await api('GET', '/auto-enqueue/config')
        autoEnqueueConfig.value = Object.assign(defaultAutoEnqueueConfig(), data.config || {})
        autoEnqueueDomains.value = data.domains || []
      } catch(e) { showToast(e.message) }
    }
    async function saveAutoEnqueueConfig() {
      autoEnqueueSaving.value = true
      try {
        const res = await api('PUT', '/auto-enqueue/config', { config: autoEnqueueConfig.value })
        autoEnqueueConfig.value = Object.assign(defaultAutoEnqueueConfig(), res.config || {})
        showToast('自动入队配置已保存')
      } catch(e) { showToast(e.message) } finally { autoEnqueueSaving.value = false }
    }
    async function runAutoEnqueue() {
      if (autoEnqueueRunning.value) return
      const sourceId = displaySource.value && displaySource.value.id
      const platforms = batchPlatforms.value || []
      if (!sourceId) { showToast('请先在热点挖掘选择热榜源'); return }
      if (!platforms.length) { showToast('请先选择目标平台'); return }
      autoEnqueueRunning.value = true
      autoEnqueueResult.value = null
      autoEnqueueProgress.value = { done: 0, total: 0, current: '' }
      try {
        const r = await api('POST', '/auto-enqueue/run', { source_id: sourceId, platforms })
        if (!r.ok) { showToast(r.error || '启动失败'); autoEnqueueRunning.value = false; return }
        autoEnqueuePoll = setInterval(async () => {
          try {
            const st = await api('GET', '/auto-enqueue/run/status')
            autoEnqueueProgress.value = { done: st.done || 0, total: st.total || 0, current: st.current || '' }
            if (!st.running) {
              if (autoEnqueuePoll) { clearInterval(autoEnqueuePoll); autoEnqueuePoll = null }
              autoEnqueueRunning.value = false
              if (st.error) showToast('自动入队失败：' + st.error)
              else {
                autoEnqueueResult.value = st.result
                showToast('本轮自动入队完成，新增 ' + ((st.result && st.result.enqueued) || 0) + ' 条')
              }
            }
          } catch(e) {
            if (autoEnqueuePoll) { clearInterval(autoEnqueuePoll); autoEnqueuePoll = null }
            autoEnqueueRunning.value = false
            showToast(e.message)
          }
        }, 1000)
      } catch(e) { showToast(e.message); autoEnqueueRunning.value = false }
    }
    function toggleAutoEnqueuePlatform(value) {
      const cfg = autoEnqueueConfig.value
      const arr = cfg.target_platforms || (cfg.target_platforms = [])
      const i = arr.indexOf(value)
      if (i >= 0) arr.splice(i, 1)
      else {
        arr.push(value)
        if (!cfg.platforms[value]) cfg.platforms[value] = { enabled: true, min_heat: 0, risk_level: 'balanced', style_key: '', max_enqueue_per_run: 3 }
        cfg.platforms[value].enabled = true
      }
    }
    function toggleAutoEnqueueSource(value) {
      const cfg = autoEnqueueConfig.value
      const arr = cfg.sources || (cfg.sources = [])
      const i = arr.indexOf(value)
      if (i >= 0) arr.splice(i, 1)
      else arr.push(value)
    }
    // ---- 定时任务（原「每日流水线」，内部标识仍是 daily_pipeline）----
    // 后端默认值见 daily_pipeline.py 的 DEFAULT_DAILY_PIPELINE_CONFIG，这里保持一致，
    // 免得接口还没回来时输入框是空的、保存又把字段冲掉。
    function defaultDailyPipelineConfig() {
      return {
        enabled: false, platforms: ['baijiahao'], daily_count: 1, draft_interval_minutes: 60,
        publish_at: '20:00', min_heat: 0, use_glm_check: true, risk_level: 'balanced',
        style_key: '', refresh_before_draft: true, fallback_rejected: true, sources: [],
      }
    }
    const dailyPipelineConfig = ref(defaultDailyPipelineConfig())
    const dailyPipelineDrafts = ref([])
    const dailyPipelineRunning = ref({ drafting: false, publishing: false })
    const dailyPipelineLastDraft = ref(null)
    const dailyPipelineLastPublish = ref(null)
    const dailyPipelineLoading = ref(false)
    const dailyPipelineSaving = ref(false)
    let dailyPipelinePoll = null
    const dailyPipelineLastDetails = computed(() => {
      const pub = ((dailyPipelineLastPublish.value || {}).stats || {}).details || []
      const draft = ((dailyPipelineLastDraft.value || {}).stats || {}).details || []
      return pub.concat(draft).slice(0, 40)
    })
    // 立刻成稿 / 立刻发布的后台进度：单篇要调一次 LLM（几十秒起步），一轮可能好几分钟。
    // 后端把阶段、第几篇/共几篇、当前标题都记在内存里，这里按秒轮询问着画进度条。
    const dpDraftProgress = ref(null)
    const dpPublishProgress = ref(null)
    const dpNow = ref(Date.now())
    // 手动点过「立刻成稿/立刻发布」的，结果留在界面上直到用户自己关掉；
    // 后台调度自己跑的只留 15 秒就走，别一直占着位置。
    const dpPinned = ref(false)
    const dpDismissedAt = ref(0)
    const dpActiveProgress = computed(() => {
      const list = [dpDraftProgress.value, dpPublishProgress.value].filter(Boolean)
      const running = list.find(p => p.running)
      if (running) return running
      const done = list
        .filter(p => (p.finished_at || 0) > dpDismissedAt.value)
        .sort((a, b) => (b.finished_at || 0) - (a.finished_at || 0))[0]
      if (!done) return null
      if (dpPinned.value) return done
      return (done.finished_at || 0) * 1000 > dpNow.value - 15000 ? done : null
    })
    function dismissDpProgress() {
      const p = dpActiveProgress.value
      dpDismissedAt.value = p ? (p.finished_at || 0) : 0
      dpPinned.value = false
    }
    const dpActivePlatform = computed(() => {
      const p = dpActiveProgress.value
      return p && p.running ? (p.platform || '') : ''
    })
    // 各阶段耗时串，让用户知道时间花在哪一步（写正文最慢）
    const dpStageTrail = computed(() => {
      const p = dpActiveProgress.value
      const steps = (p && p.steps) || []
      if (!steps.length) return ''
      const arr = steps.slice(-5)
      return arr.map((s, i) => {
        const end = i + 1 < arr.length ? arr[i + 1].at : (p.elapsed || 0)
        return `${s.label} ${Math.max(0, Math.round((end || 0) - (s.at || 0)))}s`
      }).join(' · ')
    })
    // 跑完但一篇没产出（热点被规则/LLM 全滤掉、未登录被跳过）别显示成成功绿
    const dpProgressState = computed(() => {
      const p = dpActiveProgress.value
      if (!p) return ''
      if (p.running) return 'running'
      const ok = Number(p.ok) || 0
      const bad = (Number(p.failed) || 0) + (Number(p.skipped) || 0)
      return (ok === 0 && bad > 0) ? 'warn' : 'ok'
    })
    const dpProgressTitle = computed(() => {
      const p = dpActiveProgress.value
      if (!p) return ''
      const isPub = p.kind === 'publish'
      if (p.running) return isPub ? '发布进度' : '成稿进度'
      return (isPub ? '发布结束' : '成稿结束') + (dpProgressState.value === 'warn' ? '（没有产出）' : '')
    })
    const dpProgressIndexText = computed(() => {
      const p = dpActiveProgress.value
      if (!p || !p.total) return ''
      const done = Number(p.done) || 0
      const cur = p.running ? Math.min(done + 1, p.total) : done
      return `第 ${cur}/${p.total} 篇`
    })
    // 进度条会收起来，但「上一轮到底成没成、为什么没成」得留个常驻的说法
    const dpLastDraftTip = computed(() => {
      const ld = dailyPipelineLastDraft.value
      if (!ld) return ''
      const stats = ld.stats || {}
      const bad = (stats.details || []).find(d => !d.ok && d.reason)
      const head = `${fmtTime(ld.at)} 成功 ${stats.drafted || 0} · 跳过 ${stats.skipped || 0} · 失败 ${stats.failed || 0}`
      if (!bad) return head
      const who = bad.platform ? `${platformName(bad.platform)}：` : ''
      return `${head} —— ${who}${bad.reason}`
    })
    const dpProgressStatText = computed(() => {
      const p = dpActiveProgress.value
      if (!p) return ''
      const parts = []
      if (p.ok) parts.push(`成功 ${p.ok}`)
      if (p.failed) parts.push(`失败 ${p.failed}`)
      if (p.skipped) parts.push(`跳过 ${p.skipped}`)
      return parts.join(' · ')
    })
    // 每个平台一个独立定时任务：开关直接落库，详细配置走编辑弹窗
    const dailyPipelineTasks = ref([])
    const dailyPipelineTaskEdit = ref(null)
    const dailyPipelineTaskSaving = ref('')
    function openDailyPipelineTask(task) {
      dailyPipelineTaskEdit.value = Object.assign({}, task, {
        preferred_topics: Array.isArray(task.preferred_topics) ? task.preferred_topics.slice() : [],
        sources: Array.isArray(task.sources) ? task.sources.slice() : [],
      })
      loadDpSourceOptions()
      loadDpTopicCards()
    }
    // ── 热榜源选择：每个平台任务可以只在自己勾的源里选题 ──
    // 不勾 = 不限制（后端按全局轮转取源）。以前所有平台共用全局前 8 个源，
    // 名字排序把 Freebuf 顶在最前，微信公众号那一列就全是安全稿。
    const dpSourceOptions = ref([])
    const dpSourcePresets = ref([])
    const dpSourceMax = ref(12)
    const dpSourceLoading = ref(false)
    const dpSourceKeyword = ref('')
    const dpSourceOpen = ref(false)
    let _dpSourceLoaded = false
    async function loadDpSourceOptions(force) {
      if (_dpSourceLoaded && !force) return
      dpSourceLoading.value = true
      try {
        const data = await api('GET', '/daily-pipeline/sources')
        dpSourceOptions.value = data.sources || []
        dpSourcePresets.value = data.presets || []
        dpSourceMax.value = data.max || 12
        _dpSourceLoaded = true
      } catch(e) {
        dpSourceOptions.value = []
        dpSourcePresets.value = []
      } finally {
        dpSourceLoading.value = false
      }
    }
    const dpSourceSelected = computed(() => (dailyPipelineTaskEdit.value || {}).sources || [])
    const dpSourceGroups = computed(() => {
      const kw = dpSourceKeyword.value.trim().toLowerCase()
      const groups = []
      const index = {}
      ;(dpSourceOptions.value || []).forEach(s => {
        if (kw && !((s.name || '').toLowerCase().includes(kw) || (s.id || '').toLowerCase().includes(kw))) return
        const key = s.column_label || s.column || '其他'
        if (!index[key]) { index[key] = { label: key, items: [] }; groups.push(index[key]) }
        index[key].items.push(s)
      })
      return groups
    })
    // 已勾选的源名（用于「限定源」摘要）
    const dpSourceSelectedLabels = computed(() => {
      const map = {}
      ;(dpSourceOptions.value || []).forEach(s => { map[s.id] = s.name || s.id })
      return dpSourceSelected.value.map(id => map[id] || id)
    })
    function isDpSourceOn(id) { return dpSourceSelected.value.includes(id) }
    function toggleDpSource(id) {
      const edit = dailyPipelineTaskEdit.value
      if (!edit) return
      const list = (edit.sources || []).slice()
      const i = list.indexOf(id)
      if (i >= 0) list.splice(i, 1)
      else if (list.length >= dpSourceMax.value) {
        showToast(`最多选 ${dpSourceMax.value} 个热榜源，先去掉几个再勾`)
        return
      } else list.push(id)
      edit.sources = list
    }
    function isDpSourcePresetOn(preset) {
      const list = dpSourceSelected.value
      const ids = (preset || {}).sources || []
      return ids.length > 0 && ids.every(id => list.includes(id))
    }
    // 点方向：整组一起勾/一起取消。超上限时不静默截断，明确告诉用户漏了几个
    function toggleDpSourcePreset(preset) {
      const edit = dailyPipelineTaskEdit.value
      if (!edit) return
      const list = (edit.sources || []).slice()
      const ids = (preset || {}).sources || []
      if (isDpSourcePresetOn(preset)) {
        edit.sources = list.filter(id => !ids.includes(id))
        return
      }
      let skipped = 0
      ids.forEach(id => {
        if (list.includes(id)) return
        if (list.length >= dpSourceMax.value) { skipped += 1; return }
        list.push(id)
      })
      edit.sources = list
      if (skipped) showToast(`已达上限 ${dpSourceMax.value} 个源，这一组还有 ${skipped} 个没勾上`)
    }
    function clearDpSources() {
      if (dailyPipelineTaskEdit.value) dailyPipelineTaskEdit.value.sources = []
    }
    function toggleDpSourcePanel() {
      dpSourceOpen.value = !dpSourceOpen.value
      if (dpSourceOpen.value) loadDpSourceOptions()
    }
    // ── 偏好话题卡片：编辑篇数后，从近 24 小时热点里拉多于篇数的候选供勾选 ──
    const dpTopicCards = ref([])
    const dpTopicLoading = ref(false)
    // 全量候选池 + 当前批次：换一批就在池子里翻页，点了立即生效，不等抓取
    const dpTopicPool = ref([])
    const dpTopicBatch = ref(0)
    function dpTopicWant() {
      const task = dailyPipelineTaskEdit.value
      return Math.min(24, Math.max(6, ((task || {}).daily_count || 1) * 2))
    }
    async function loadDpTopicCards() {
      const task = dailyPipelineTaskEdit.value
      if (!task) return
      dpTopicLoading.value = true
      try {
        // 勾了热榜源，候选池就只从这些源里取——和后台选题同一口径。
        // 不然用户勾的是 A 源的话题，成稿时却在 B 源的池子里挑，白勾。
        const srcs = (task.sources || []).filter(Boolean)
        const url = srcs.length
          ? `/hotspots?limit=200&sources=${encodeURIComponent(srcs.join(','))}`
          : '/hotspots?limit=150'
        const items = await api('GET', url)
        const minHeat = Number(task.min_heat) || 0
        // 和后台自动选题同一口径：只看近 24 小时抓到的热点
        const since = Date.now() - 24 * 3600 * 1000
        const fresh = h => {
          const t = Date.parse((h.fetched_at || '').replace(' ', 'T'))
          return !Number.isNaN(t) && t >= since
        }
        // 同一事件常同时挂在不同热榜源，按标题去重，只留热度最高的那条
        const seen = new Set()
        dpTopicPool.value = (items || [])
          .filter(h => (h.title || '').trim() && (Number(h.heat_score) || 0) >= minHeat && fresh(h))
          .sort((a, b) => (Number(b.heat_score) || 0) - (Number(a.heat_score) || 0))
          .filter(h => {
            const key = (h.title || '').trim()
            if (seen.has(key)) return false
            seen.add(key)
            return true
          })
        dpTopicBatch.value = 0
        const want = dpTopicWant()
        dpTopicCards.value = dpTopicPool.value.slice(0, want)
      } catch(e) {
        dpTopicPool.value = []
        dpTopicCards.value = []
      } finally {
        dpTopicLoading.value = false
      }
    }
    // 换一批：池子里往后翻一页，翻到头回到第一批
    function nextDpTopicBatch() {
      const total = dpTopicPool.value.length
      if (!total || !dailyPipelineTaskEdit.value) return
      const want = dpTopicWant()
      const maxBatch = Math.max(0, Math.ceil(total / want) - 1)
      dpTopicBatch.value = dpTopicBatch.value >= maxBatch ? 0 : dpTopicBatch.value + 1
      const start = dpTopicBatch.value * want
      dpTopicCards.value = dpTopicPool.value.slice(start, start + want)
    }
    // 篇数一变，候选卡片跟着重新取一批
    watch(() => (dailyPipelineTaskEdit.value || {}).daily_count, () => {
      if (dailyPipelineTaskEdit.value) loadDpTopicCards()
    })
    // 勾/取消热榜源也重取候选池（有限定源时接口只回这些源的热点）
    watch(() => JSON.stringify((dailyPipelineTaskEdit.value || {}).sources || []), () => {
      if (dailyPipelineTaskEdit.value) loadDpTopicCards()
    })
    function isDpTopicPreferred(h) {
      const list = (dailyPipelineTaskEdit.value || {}).preferred_topics || []
      return list.some(p => (p.id != null && p.id === h.id) || (p.title && p.title === h.title))
    }
    function toggleDpTopic(h) {
      const edit = dailyPipelineTaskEdit.value
      if (!edit) return
      const list = (edit.preferred_topics || []).slice()
      const idx = list.findIndex(p => (p.id != null && p.id === h.id) || (p.title && p.title === h.title))
      if (idx >= 0) list.splice(idx, 1)
      else list.push({ id: h.id, title: h.title })
      edit.preferred_topics = list
    }
    // 通用二次确认框。这个应用里「作废存稿 / 覆盖当天稿子」是不可逆的（稿子会从待发队列里消失，
    // 而且那条热点不会再被同一平台挑中），所以动手前必须问一句——原来没有确认机制，
    // 用户点「立刻成稿」只能听天由命。
    const dpConfirm = ref(null)
    function openDpConfirm(opts) {
      dpConfirm.value = Object.assign({ title: '确认操作', okText: '确定', message: '' }, opts || {})
    }
    function dpConfirmRun() {
      const c = dpConfirm.value
      dpConfirm.value = null
      if (c && typeof c.onOk === 'function') return c.onOk()
    }
    // 运行记录 / 待发布存稿：按平台过滤后放进弹窗，不再各占一张卡片
    const dailyPipelineDetail = ref(null)
    const dailyPipelineDetailTab = ref('log')
    function openDailyPipelineDetail(task, tab) {
      dailyPipelineDetail.value = task
      dailyPipelineDetailTab.value = tab || 'log'
    }
    const dailyPipelineDetailDrafts = computed(() => {
      const platform = (dailyPipelineDetail.value || {}).platform
      if (!platform) return []
      return (dailyPipelineDrafts.value || []).filter(d => d.target_platform === platform)
    })
    const dailyPipelineDetailLogs = computed(() => {
      const platform = (dailyPipelineDetail.value || {}).platform
      if (!platform) return []
      return (dailyPipelineLastDetails.value || []).filter(d => d.platform === platform)
    })
    // 运行记录里点一条 → 关掉弹窗、跳到文章管理并打开那篇
    async function openPipelineDetailArticle(d) {
      if (!d || !d.article_id) return
      dailyPipelineDetail.value = null
      await openQueueArticle({ article_id: d.article_id })
    }

    // 点任务行下钻：看这个平台的发布历史（含已成稿）。点开才请求，不挂在 2 秒轮询上。
    const dpHistoryOpen = ref(null)
    const dpHistoryLoading = ref('')
    const dpHistoryMap = ref({})
    function dpHistoryItems(platform) {
      return dpHistoryMap.value[platform] || []
    }
    async function loadDpHistory(platform) {
      if (!platform) return
      dpHistoryLoading.value = platform
      try {
        // 每次都重新取：队列里「已成稿」随时会变成「已发布」，缓存了反而误导
        const res = await api('GET', `/daily-pipeline/history?platform=${encodeURIComponent(platform)}&limit=50`)
        dpHistoryMap.value = { ...dpHistoryMap.value, [platform]: (res && res.items) || [] }
      } catch (e) {
        showToast(e.message)
      } finally {
        if (dpHistoryLoading.value === platform) dpHistoryLoading.value = ''
      }
    }
    function toggleDpHistory(task) {
      const platform = (task || {}).platform
      if (!platform) return
      if (dpHistoryOpen.value === platform) { dpHistoryOpen.value = null; return }
      dpHistoryOpen.value = platform
      loadDpHistory(platform)
    }
    // 历史行的状态标签：把「已成稿（待发）」和「已发布」明确分开，别都写成「待发布」让人以为没发出去
    function dpHistoryLabel(s) {
      return ({
        drafted: '已成稿 · 待发', success: '已发布', failed: '发布失败',
        discarded: '已作废', running: '发布中', drafting: '成稿中',
        queued: '排队中', stopped: '已停止',
      }[s]) || (s || '未知')
    }
    function dpHistoryTone(s) {
      return ({
        drafted: 'status-pending', success: 'status-success', failed: 'status-failed',
        discarded: 'status-stopped', running: 'status-running', drafting: 'status-running',
        queued: 'status-pending', stopped: 'status-stopped',
      }[s]) || 'status-pending'
    }
    async function openDpHistoryArticle(h) {
      if (!h || !h.article_id) return
      await openQueueArticle({ article_id: h.article_id })
    }
    async function patchDailyPipelineTask(platform, patch) {
      const res = await api('POST', '/daily-pipeline/task', { platform, task: patch })
      if (res.config) dailyPipelineConfig.value = Object.assign(defaultDailyPipelineConfig(), res.config)
      await loadDailyPipelineStatus(true)
      return res
    }
    async function toggleDailyPipelineTask(task) {
      dailyPipelineTaskSaving.value = task.platform
      try {
        await patchDailyPipelineTask(task.platform, { enabled: !task.enabled })
        showToast(task.enabled ? `${task.platform_label} 定时任务已关闭` : `${task.platform_label} 定时任务已开启`)
      } catch(e) { showToast(e.message) } finally {
        dailyPipelineTaskSaving.value = ''
      }
    }
    async function saveDailyPipelineTask() {
      const edit = dailyPipelineTaskEdit.value
      if (!edit) return
      dailyPipelineSaving.value = true
      try {
        await patchDailyPipelineTask(edit.platform, {
          daily_count: edit.daily_count,
          publish_at: edit.publish_at,
          min_heat: edit.min_heat,
          risk_level: edit.risk_level,
          use_glm_check: edit.use_glm_check,
          refresh_before_draft: edit.refresh_before_draft,
          // 老配置里没有这个键，缺省按「开着」处理，别因为保存一次就把它关掉
          fallback_rejected: edit.fallback_rejected !== false,
          preferred_topics: edit.preferred_topics || [],
          // 不勾任何源 = 不限制，后端按全局轮转取源（旧行为）
          sources: edit.sources || [],
        })
        dailyPipelineTaskEdit.value = null
        showToast(`${edit.platform_label} 配置已保存`)
      } catch(e) { showToast(e.message) } finally {
        dailyPipelineSaving.value = false
      }
    }
    async function loadDailyPipelineStatus(silent = false) {
      if (!silent) dailyPipelineLoading.value = true
      try {
        const data = await api('GET', '/daily-pipeline/status')
        // 正在编辑配置时别把输入框里的内容冲掉：只有保存过或首次加载才覆盖
        if (!dailyPipelineSaving.value) {
          dailyPipelineConfig.value = Object.assign(defaultDailyPipelineConfig(), data.config || {})
        }
        dailyPipelineTasks.value = data.tasks || []
        dailyPipelineDrafts.value = data.drafts || []
        dailyPipelineRunning.value = data.running || { drafting: false, publishing: false }
        if (data.draft_progress) dpDraftProgress.value = data.draft_progress
        if (data.publish_progress) dpPublishProgress.value = data.publish_progress
        dailyPipelineLastDraft.value = data.last_draft || null
        dailyPipelineLastPublish.value = data.last_publish || null
      } catch(e) {
        if (!silent) showToast(e.message)
      } finally {
        if (!silent) dailyPipelineLoading.value = false
      }
    }
    async function runDailyPipelineDraft(platform) {
      const doRun = async (payload) => {
        try {
          const res = await api('POST', '/daily-pipeline/draft-now', payload)
          if (!res.ok) { showToast(res.error || '启动失败'); return }
          dailyPipelineRunning.value = Object.assign({}, dailyPipelineRunning.value, { drafting: true })
          // 手动点的：结果留在界面上，别自己跑掉
          dpPinned.value = true
          dpDismissedAt.value = 0
          showToast(payload.replace ? '已作废旧存稿，正在重新成稿' : '已开始成稿，攒够当天篇数就停')
          startDailyPipelinePoll()
        } catch(e) { showToast(e.message) }
      }
      // 不指定平台（顶部「立刻成稿」）：保持原样，各平台补差额
      if (!platform) return doRun({})
      const task = (dailyPipelineTasks.value || []).find(t => t.platform === platform)
      const label = (task && task.platform_label) || platform
      const pending = (dailyPipelineDrafts.value || []).filter(d => d.target_platform === platform)
      // 有存稿 → 用户多半是想「换一篇」。必须连着作废，否则待发队列先进先出，
      // 下一次发出去的还是那篇旧的，等于白换。
      if (pending.length) {
        const first = pending[0]
        const name = first.article_title || first.hotspot_title || ('任务 #' + first.id)
        return openDpConfirm({
          title: '重新成稿 · ' + label,
          message: '该平台还有 ' + pending.length + ' 篇待发存稿，最早一篇是《' + name + '》。'
                 + '\n\n确认后会先作废这些存稿，再重新选一条热点生成新稿。作废是单向的：'
                 + '这些稿子不会再被发到平台，对应的热点也不会被这个平台重复选中。',
          okText: '作废并重新成稿',
          onOk: () => doRun({ platform, force: 1, replace: true }),
        })
      }
      // 没有存稿但当天篇数已满（多半是今天已经发出去了一篇）→ 问一句要不要再要一篇
      if (task && Number((task.progress || {}).drafted_today || 0) >= Number(task.daily_count || 1)) {
        return openDpConfirm({
          title: '再成一篇 · ' + label,
          message: label + '今天已经攒够 ' + task.daily_count + ' 篇，当天配额用完了。'
                 + '\n\n要忽略配额再生成一篇吗？今天的发布时刻如果已经过了，'
                 + '新稿会留在待发队列里，等下一次发布时发出。',
          okText: '再成一篇',
          onOk: () => doRun({ platform, force: 1 }),
        })
      }
      return doRun({ platform })
    }
    // 作废单篇待发存稿（存稿弹窗里的「作废」按钮）
    async function discardDraft(d) {
      const name = d.article_title || d.hotspot_title || ('任务 #' + d.id)
      openDpConfirm({
        title: '作废这篇存稿？',
        message: '《' + name + '》会从待发列表里移除，不会再被发到平台。'
               + '\n\n文章本身还留在文章管理里，需要的话可以从那边找回。',
        okText: '作废',
        onOk: async () => {
          try {
            const res = await api('POST', '/daily-pipeline/discard-drafted', { queue_id: d.id })
            if (!res.ok) { showToast(res.error || '作废失败'); return }
            showToast('已作废这篇存稿')
            await loadDailyPipelineStatus(true)
          } catch(e) { showToast(e.message) }
        },
      })
    }
    async function runDailyPipelinePublish(platform) {
      try {
        const task = (dailyPipelineTasks.value || []).find(t => t.platform === platform)
        const res = await api('POST', '/daily-pipeline/publish-now', {
          platform: platform || '',
          limit: (task && task.daily_count) || dailyPipelineConfig.value.daily_count || 1,
        })
        if (!res.ok) { showToast(res.error || '启动失败'); return }
        dailyPipelineRunning.value = Object.assign({}, dailyPipelineRunning.value, { publishing: true })
        dpPinned.value = true
        dpDismissedAt.value = 0
        showToast('已开始发布，会把存稿逐条发出去')
        startDailyPipelinePoll()
      } catch(e) { showToast(e.message) }
    }
    // 发布时登录失效：后端会把登录页拉起来并挂机等扫码，同时往进度里挂 login_wait。
    // 不能只给一句「未登录」提示 —— 定时任务多半在没人看着的时候跑，用户第二天才发现
    // 「好几天没发出去」。这里看到 login_wait 就把二维码弹出来，扫完发布自己会续上。
    function syncPublishLoginQr(wait) {
      const q = qrLogin.value
      if (wait && wait.platform) {
        if (q.show && q.reason === 'publish' && q.platform === wait.platform) {
          q.wait_remain = Number(wait.remain || 0)
          return
        }
        if (q.show) closeQrLogin()
        openQrLogin({ platform: wait.platform, platform_name: wait.label || wait.platform },
                    'publish', wait)
        return
      }
      // 等待结束（扫完了 / 超时了）就把自动弹出来的那个关掉，别留着挡操作
      if (q.show && q.reason === 'publish') closeQrLogin()
    }
    function openPublishLoginQr() {
      const wait = (dpPublishProgress.value || {}).login_wait
      if (!wait || !wait.platform) { showToast('当前没有在等扫码'); return }
      openQrLogin({ platform: wait.platform, platform_name: wait.label || wait.platform },
                  'publish', wait)
    }
    // 进度快照：只读内存里的阶段/计数，不碰库，所以能 2 秒一次地轮询
    async function loadDailyPipelineProgress() {
      try {
        const data = await api('GET', '/daily-pipeline/progress')
        const prev = dailyPipelineRunning.value || {}
        const wasRunning = !!(prev.drafting || prev.publishing)
        dpNow.value = Date.now()
        dpDraftProgress.value = data.draft || null
        dpPublishProgress.value = data.publish || null
        syncPublishLoginQr((data.publish && data.publish.login_wait) || null)
        if (data.running) dailyPipelineRunning.value = data.running
        const nowRunning = !!(data.running && (data.running.drafting || data.running.publishing))
        if (wasRunning && !nowRunning) {
          // 刚跑完：立刻同步一次完整状态。「待发 N」和「立刻发布」按钮的可用性都看这份数据，
          // 光等下一个 10 秒周期的话，用户会以为成稿白跑了。
          await loadDailyPipelineStatus(true)
        }
      } catch(e) {}
    }
    function startDailyPipelinePoll() {
      if (dailyPipelinePoll) return
      let tick = 0
      const run = async () => {
        tick += 1
        await loadDailyPipelineProgress()
        // 进度 2 秒一次够顺；今日篇数/存稿这些统计没那么急，10 秒拉一次
        if (tick % 5 === 1) await loadDailyPipelineStatus(true)
        const running = dailyPipelineRunning.value || {}
        const onTab = page.value === 'settings' && settingsActiveTab.value === 'daily_pipeline'
        if (!running.drafting && !running.publishing && !onTab) stopDailyPipelinePoll()
      }
      dailyPipelinePoll = setInterval(run, 2000)
      run()
    }
    function stopDailyPipelinePoll() {
      if (dailyPipelinePoll) { clearInterval(dailyPipelinePoll); dailyPipelinePoll = null }
    }
    function switchSettingsTab(value) {
      settingsActiveTab.value = value
      if (value === 'notify') loadNotifyPanel()
      if (value === 'risk') loadRiskBlockLog()
      if (value === 'daily_pipeline') {
        loadDailyPipelineStatus()
        startDailyPipelinePoll()
      } else {
        const running = dailyPipelineRunning.value || {}
        if (!running.drafting && !running.publishing) stopDailyPipelinePoll()
      }
    }

    // ── 配置中心「通知」：频率 / 免打扰 / 事件开关 / 推送历史 ────────────────────
    // 数据来自工作台通知中枢（127.0.0.1:58990），媒体后端只做只读 + 白名单代理
    // （server_modules/notify_bridge.py）。这里不另存一份频率配置：推送策略是整个
    // 工作台共用的，只编辑中枢那一份 —— 否则两套限制并存，用户猜不出是哪条吃了卡片。
    const notifyPanel = ref(null)
    const notifyForm = ref(null)
    const notifyEventList = ref([])
    const notifyLog = ref([])
    const notifyLogScope = ref('media')
    const notifyLoading = ref(false)
    const notifySaving = ref(false)
    const notifyTesting = ref(false)
    const notifyLoadingLog = ref(false)
    const notifyTestMsg = ref('')
    const notifyEventOpen = ref(null)   // 当前展开下钻面板的事件 key（同一时间只展开一条）
    const notifyStatus = computed(() => (notifyPanel.value && notifyPanel.value.status) || {})
    const notifyChannelLabels = { feishu_app: '飞书自建应用', feishu_webhook: '飞书自定义机器人', local: '仅桌面通知' }

    function notifyChannelLabel(channel) {
      return notifyChannelLabels[channel] || channel || '未配置'
    }

    function applyNotifyPanel(data) {
      notifyPanel.value = data || null
      const cfg = (data && data.config) || {}
      const quiet = cfg.quiet_hours || {}
      const limit = cfg.rate_limit || {}
      notifyForm.value = {
        enabled: cfg.enabled !== false,
        quiet_enabled: quiet.enabled !== false,
        quiet_start: quiet.start || '23:00',
        quiet_end: quiet.end || '07:30',
        digest_at: quiet.digest_at || '08:00',
        per_hour: limit.per_hour ?? 12,
        per_app_per_hour: limit.per_app_per_hour ?? 8,
        dedup_seconds: limit.dedup_seconds ?? 600,
      }
      notifyEventList.value = ((data && data.events) || []).map(item => ({
        ...item,
        per_hour: item.per_hour ?? 0,
        min_interval_minutes: item.min_interval_minutes ?? 0,
      }))
    }

    function toggleNotifyEvent(key) {
      notifyEventOpen.value = notifyEventOpen.value === key ? null : key
    }

    // 行上那枚小标签：只在设了频率时出现，用来一眼看出这条事件有没有被单独限频
    function notifyEventFreqText(ev) {
      if (!ev) return ''
      const parts = []
      if (ev.per_hour > 0) parts.push('≤' + ev.per_hour + '/时')
      if (ev.min_interval_minutes > 0) parts.push('间隔≥' + ev.min_interval_minutes + '分')
      return parts.join(' · ')
    }

    async function loadNotifyPanel() {
      notifyLoading.value = true
      notifyTestMsg.value = ''
      try {
        const data = await api('GET', '/notify/panel')
        applyNotifyPanel(data)
        notifyLog.value = data.log || []
        if (!data.available) showToast(data.msg || '通知中枢没运行')
      } catch (e) {
        // 中枢没起来：表单整个不渲染，只留一张说明卡
        applyNotifyPanel(null)
        notifyLog.value = []
        notifyPanel.value = { available: false, msg: e.message }
        showToast(e.message)
      } finally {
        notifyLoading.value = false
      }
    }

    async function loadNotifyLog() {
      notifyLoadingLog.value = true
      try {
        const data = await api('GET', '/notify/log?scope=' + notifyLogScope.value + '&n=200')
        notifyLog.value = data.items || []
        if (!data.available) showToast(data.msg || '通知中枢没运行')
      } catch (e) {
        showToast(e.message)
      } finally {
        notifyLoadingLog.value = false
      }
    }

    function setNotifyLogScope(scope) {
      notifyLogScope.value = scope
      loadNotifyLog()
    }

    async function saveNotifyConfig() {
      const form = notifyForm.value
      if (!form) return
      const events = {}
      for (const item of notifyEventList.value) {
        events[item.key] = {
          enabled: !!item.enabled, level: item.level,
          per_hour: Number(item.per_hour) || 0,
          min_interval_minutes: Number(item.min_interval_minutes) || 0,
        }
      }
      notifySaving.value = true
      try {
        const res = await api('POST', '/notify/config', {
          enabled: !!form.enabled,
          quiet_hours: {
            enabled: !!form.quiet_enabled,
            start: form.quiet_start, end: form.quiet_end, digest_at: form.digest_at,
          },
          rate_limit: {
            per_hour: form.per_hour,
            per_app_per_hour: form.per_app_per_hour,
            dedup_seconds: form.dedup_seconds,
          },
          events,
        })
        // 回填服务端真正的落库值：数字会被中枢夹到范围内，前端要跟着显示真实值
        applyNotifyPanel(Object.assign({}, notifyPanel.value || {}, {
          available: true, config: res.config || {}, events: res.events || [],
        }))
        showToast(res.msg || '通知配置已保存')
        loadNotifyLog()
      } catch (e) {
        showToast(e.message)
      } finally {
        notifySaving.value = false
      }
    }

    async function testNotifyPush() {
      notifyTesting.value = true
      notifyTestMsg.value = ''
      try {
        const res = await api('POST', '/notify/test')
        notifyTestMsg.value = res.msg || '已发送'
        showToast(res.msg || '测试推送已发送')
        // 测试卡是 app=notify 投的，按「仅媒体」筛不出来；切到「全工作台」让这条流水看得见
        notifyLogScope.value = 'all'
        loadNotifyLog()
      } catch (e) {
        notifyTestMsg.value = e.message
        showToast(e.message)
      } finally {
        notifyTesting.value = false
      }
    }

    // 流水里 ok=true 是发出去了；dropped 是被策略挡下（免打扰 / 限流 / 去重 / 事件关闭）
    function notifyResultLabel(item) {
      if (!item) return '—'
      if (item.ok === true) return '已发送'
      return item.dropped ? '已拦截' : '失败'
    }
    function notifyResultReason(item) {
      if (!item || item.ok === true) return ''
      if (item.dropped) {
        const known = {
          quiet_hours: '免打扰时段，已攒到汇总时间再发',
          event_off: '该事件的开关已关闭',
          disabled: '通知中枢总开关已关闭',
        }
        return known[item.dropped] || ('被策略拦下：' + item.dropped)
      }
      return item.detail || ''
    }
    function notifyResultTone(item) {
      if (item && item.ok === true) return 'status-success'
      return item && item.dropped ? 'status-stopped' : 'status-failed'
    }

    function actionLabel(a) {
      return ({ enqueued: '入队', rejected: 'GLM拒绝', failed: '失败', drafted: '已成稿', published: '已发布',
                skipped: '跳过', deferred: '退回待发', discarded: '已作废', idle: '无需处理' })[a] || a
    }
    function platformName(p) {
      const m = { baijiahao: '百家号', weixin: '微信公众号', toutiao: '头条文章', toutiao_micro: '微头条' }
      return m[p] || p
    }
    function normalizeSettings(settings) {
      const base = defaultSettings()
      const merged = {
        publish: { ...base.publish, ...(settings.publish || {}) },
        model: { ...base.model, ...(settings.model || {}) },
        risk_profiles: { ...base.risk_profiles },
        publish_config: {
          ...base.publish_config,
          ...(settings.publish_config || {}),
        },
        style_profiles: { ...base.style_profiles },
        style_presets: {},
        active_style_preset: { ...base.active_style_preset, ...(settings.active_style_preset || {}) },
      }
      merged.publish_config.weixin = {
        ...base.publish_config.weixin,
        ...(((settings.publish_config || {}).weixin) || {}),
      }
      if (!['paid', 'free'].includes(merged.publish_config.weixin.paid_mode)) {
        merged.publish_config.weixin.paid_mode = base.publish_config.weixin.paid_mode
      }
      for (const level of riskLevels) {
        merged.risk_profiles[level.value] = {
          ...base.risk_profiles[level.value],
          ...((settings.risk_profiles || {})[level.value] || {}),
        }
      }
      for (const platform of stylePlatforms) {
        merged.style_profiles[platform.value] = {
          ...base.style_profiles[platform.value],
          ...((settings.style_profiles || {})[platform.value] || {}),
        }
        const incomingPresets = ((settings.style_presets || {})[platform.value] || [])
        const presets = Array.isArray(incomingPresets) && incomingPresets.length
          ? incomingPresets
          : [{
              ...merged.style_profiles[platform.value],
              key: merged.active_style_preset[platform.value] || (base.style_presets[platform.value] || [])[0]?.key || 'default',
              name: (base.style_presets[platform.value] || [])[0]?.name || '默认风格',
              description: '从旧版平台画像迁移生成',
            }]
        const used = new Set()
        merged.style_presets[platform.value] = presets.map((preset, idx) => {
          let key = String(preset.key || `${platform.value}_${idx + 1}`).replace(/[^a-zA-Z0-9_-]+/g, '_').replace(/^_+|_+$/g, '').toLowerCase()
          if (!key) key = `${platform.value}_${idx + 1}`
          const baseKey = key
          let n = 2
          while (used.has(key)) key = `${baseKey}_${n++}`
          used.add(key)
          return {
            ...base.style_profiles[platform.value],
            ...preset,
            key,
            name: preset.name || `风格 ${idx + 1}`,
            description: preset.description || '',
          }
        })
        const keys = merged.style_presets[platform.value].map(item => item.key)
        if (!keys.includes(merged.active_style_preset[platform.value])) {
          merged.active_style_preset[platform.value] = keys[0] || ''
        }
        const active = merged.style_presets[platform.value].find(item => item.key === merged.active_style_preset[platform.value])
        if (active) merged.style_profiles[platform.value] = { ...merged.style_profiles[platform.value], ...active }
        if (!selectedStylePresetKeys.value[platform.value]) {
          selectedStylePresetKeys.value[platform.value] = merged.active_style_preset[platform.value]
        }
      }
      return merged
    }
    async function saveSettings() {
      savingSettings.value = true
      try {
        syncStyleProfilesFromActivePresets()
        const res = await api('PUT', '/settings', { settings: settingsForm.value })
        settingsForm.value = normalizeSettings(res.settings || settingsForm.value)
        ensureAllHotspotStyles()
        await loadSystemStatus()
        showToast('配置已保存并生效')
      } catch(e) {
        showToast(e.message)
      } finally {
        savingSettings.value = false
      }
    }
    function applyModelPreset() {
      const preset = modelPresets.find(p => p.name === modelPresetSelected.value)
      if (!preset) return
      // 切换预设：保留已有 api_key（预设里 api_key 为空时不覆盖）
      settingsForm.value.model.provider = preset.provider
      settingsForm.value.model.current = preset.current
      settingsForm.value.model.fallback = preset.fallback
      settingsForm.value.model.api_url = preset.api_url
      if (preset.api_key) settingsForm.value.model.api_key = preset.api_key
      modelTestResult.value = null
      showToast('已切换到 ' + preset.label + '，记得保存配置')
    }
    async function testModelConfig() {
      testingModel.value = true
      modelTestResult.value = null
      try {
        const m = settingsForm.value.model
        const res = await api('POST', '/settings/model/test', {
          model: m.current,
          api_key: m.api_key,
          api_url: m.api_url,
          prompt: modelTestForm.value.prompt,
        })
        modelTestResult.value = res
      } catch(e) {
        modelTestResult.value = { ok: false, error: e.message }
      } finally {
        testingModel.value = false
      }
    }
    async function fetchModelUsage() {
      fetchingModelUsage.value = true
      modelUsage.value = null
      try {
        const ctrl = new AbortController()
        const timer = setTimeout(() => ctrl.abort(), 45000)
        const r = await fetch(API + '/settings/model/usage', {
          method: 'GET',
          headers: { 'Content-Type': 'application/json' },
          signal: ctrl.signal,
        })
        clearTimeout(timer)
        if (!r.ok) {
          const err = await r.json().catch(() => ({}))
          throw new Error(err.detail || r.statusText)
        }
        modelUsage.value = await r.json()
      } catch(e) {
        modelUsage.value = { ok: false, error: e.name === 'AbortError' ? '抓取超时，请稍后重试' : e.message }
      } finally {
        fetchingModelUsage.value = false
      }
    }
    function stylePresetsForPlatform(platform) {
      const p = platform || DEFAULT_HOTSPOT_PUBLISH_PLATFORM
      const presets = (settingsForm.value.style_presets || {})[p]
      return Array.isArray(presets) && presets.length ? presets : (defaultSettings().style_presets[p] || [])
    }
    function defaultStyleKeyForPlatform(platform) {
      const p = platform || DEFAULT_HOTSPOT_PUBLISH_PLATFORM
      const active = (settingsForm.value.active_style_preset || {})[p]
      const presets = stylePresetsForPlatform(p)
      if (active && presets.some(item => item.key === active)) return active
      return (presets[0] || {}).key || ''
    }
    function stylePresetName(platform, key) {
      const preset = stylePresetsForPlatform(platform).find(item => item.key === key) || stylePresetsForPlatform(platform)[0]
      return preset ? (preset.name || preset.key) : (key || '-')
    }
    function selectStylePreset(key) {
      if (!key) return
      selectedStylePresetKeys.value[selectedStylePlatform.value] = key
      styleTestResult.value = null
      setTimeout(() => {
        styleRunProfile.value = cloneStyleProfile(currentStyleProfile.value)
        applyStyleTuneToRunProfile(false)   // 与 selectStylePlatform 保持一致，否则滑杆值不会落到本次配置
      }, 0)
    }
    function setActiveStylePreset(key) {
      if (!key) return
      if (!settingsForm.value.active_style_preset) settingsForm.value.active_style_preset = {}
      settingsForm.value.active_style_preset[selectedStylePlatform.value] = key
      selectedStylePresetKeys.value[selectedStylePlatform.value] = key
      syncStyleProfilesFromActivePresets()
      ensureAllHotspotStyles()
      showToast('已设为发布使用')
    }
    async function activateAndSaveStylePreset(key) {
      if (!key) return
      if (!settingsForm.value.active_style_preset) settingsForm.value.active_style_preset = {}
      settingsForm.value.active_style_preset[selectedStylePlatform.value] = key
      selectedStylePresetKeys.value[selectedStylePlatform.value] = key
      await saveSettings()
    }
    function createStylePreset() {
      const platform = selectedStylePlatform.value
      if (!settingsForm.value.style_presets) settingsForm.value.style_presets = {}
      if (!Array.isArray(settingsForm.value.style_presets[platform])) settingsForm.value.style_presets[platform] = []
      const base = { ...(currentStyleProfile.value || baseStyleProfiles()[platform]) }
      const key = uniqueStylePresetKey(platform, `${base.key || 'style'}_copy`)
      const preset = {
        ...base,
        key,
        name: `${base.name || '新风格'}副本`,
        description: base.description || '',
      }
      settingsForm.value.style_presets[platform].push(preset)
      selectedStylePresetKeys.value[platform] = key
      styleTestResult.value = null
      showToast('已新增风格，可直接编辑并预览')
    }
    function uniqueStylePresetKey(platform, seed) {
      const used = new Set(stylePresetsForPlatform(platform).map(item => item.key))
      const cleaned = String(seed || 'style').replace(/[^a-zA-Z0-9_-]+/g, '_').replace(/^_+|_+$/g, '').toLowerCase() || 'style'
      let key = cleaned.slice(0, 36)
      let i = 2
      while (used.has(key)) key = `${cleaned.slice(0, 30)}_${i++}`
      return key
    }
    function syncStyleProfilesFromActivePresets() {
      const profiles = settingsForm.value.style_profiles || {}
      for (const platform of stylePlatforms) {
        const key = (settingsForm.value.active_style_preset || {})[platform.value] || defaultStyleKeyForPlatform(platform.value)
        const preset = stylePresetsForPlatform(platform.value).find(item => item.key === key)
        if (preset) profiles[platform.value] = { ...profiles[platform.value], ...preset }
      }
      settingsForm.value.style_profiles = profiles
    }
    function scheduleStylePreviewIfReady() {
      if (stylePreviewTimer) {
        clearTimeout(stylePreviewTimer)
        stylePreviewTimer = null
      }
    }
    function applyStyleAnalysisToRunProfile() {
      const analysis = styleReferenceAnalysis.value || {}
      const profile = analysis.style_profile || {}
      if (!styleRunProfile.value || !Object.keys(styleRunProfile.value).length) {
        styleRunProfile.value = cloneStyleProfile(currentStyleProfile.value)
      }
      const merged = { ...styleRunProfile.value }
      for (const key of ['title_rule', 'tone', 'structure', 'opening', 'paragraph_rule', 'ending', 'material_usage', 'forbidden', 'extra_prompt']) {
        if (profile[key]) merged[key] = profile[key]
      }
      const rules = Array.isArray(analysis.copy_rules) ? analysis.copy_rules.filter(Boolean).slice(0, 6) : []
      if (rules.length) {
        merged.forbidden = mergeStyleTuneText(merged.forbidden, rules.join('；'))
      }
      styleRunProfile.value = merged
      applyStyleTuneToRunProfile(false)
      if (shouldPreview) {
        showToast('已应用原文分析到本次配置')
        scheduleStylePreviewIfReady()
      }
    }
    async function analyzeStyleReference() {
      const hasReference = styleTestForm.value.template_url.trim() || styleTestForm.value.template_text.trim() || styleReferenceText.value
      if (!hasReference) return showToast('请先提供模板链接或模板文本')
      analyzingStyleReference.value = true
      try {
        const res = await api('POST', '/style/analyze-reference', {
          platform: selectedStylePlatform.value,
          template_url: styleTestForm.value.template_url,
          template_text: styleTestForm.value.template_text || styleReferenceText.value,
        })
        styleReferenceAnalysis.value = res.analysis || null
        if (res.template?.reference_text && !styleReferencePost.value.url && !styleReferencePost.value.title) {
          styleTestForm.value.template_text = res.template.reference_text
        }
        applyStyleAnalysisToRunProfile(false)
        showToast('原文分析已完成')
      } catch(e) {
        showToast(e.message)
      } finally {
        analyzingStyleReference.value = false
      }
    }
    async function runStyleTest(options = {}) {
      if (stylePreviewTimer) {
        clearTimeout(stylePreviewTimer)
        stylePreviewTimer = null
      }
      if (!styleEffectiveTopic.value.trim()) return showToast('请先选择主题（大类 → 细分）')
      // 始终基于「当前风格 + 滑杆」重建本次配置，避免左侧文本改动不生效
      styleRunProfile.value = cloneStyleProfile(currentStyleProfile.value)
      applyStyleTuneToRunProfile(false)
      testingStyle.value = true
      styleTestProgress.value = null
      startStyleProgressPolling()
      if (!styleReferencePost.value.url && !styleReferencePost.value.title) {
        styleReferencePost.value = {}
      }
      const ctrl = typeof AbortController !== 'undefined' ? new AbortController() : null
      // 一次完整生成（3 轮生成 + 最多 3 轮字数修正 + 配图）实测能到 200 秒左右，
      // 所以本地等待放到 300 秒；真超时了也会转成轮询等后端结果，不会白跑
      const timeoutId = ctrl ? setTimeout(() => ctrl.abort(), 300000) : null
      try {
        const snapshot = captureStyleRunSnapshot()
        const wp = STYLE_WORD_PRESETS[styleWordPreset.value] || null
        const [pickProv, pickModel] = styleModelPick.value ? styleModelPick.value.split('||') : ['', '']
        const res = await api('POST', '/style/test', {
          platform: selectedStylePlatform.value,
          style_key: currentStylePresetKey.value,
          profile: styleRunProfile.value,
          topic: styleEffectiveTopic.value,
          category: styleWorkbenchTab.value === 'test' ? (styleTopicCat.value || '') : '',
          sub: styleWorkbenchTab.value === 'test' ? (styleTopicSub.value || '') : '',
          template_url: styleTestForm.value.template_url,
          template_text: styleTestForm.value.template_text,
          min_words: wp ? wp.min : undefined,
          max_words: wp ? wp.max : undefined,
          provider: pickProv || undefined,
          model: pickModel || undefined,
          auto_images: (styleImageForm.value.count || 0) > 0,
          image_count: styleImageForm.value.count || 0,
          image_engine: styleImageForm.value.engine || 'bing',
          image_review: styleImageForm.value.review !== false,
        }, ctrl && ctrl.signal)
        const prevBaseline = (styleTestResult.value && styleTestResult.value.result)
          ? { result: styleTestResult.value, settings: lastRunSnapshot.value }
          : null
        styleTestResult.value = res
        styleTestResultTs.value = Date.now() / 1000
        loadStyleHistory()
        if (prevBaseline) styleTestBaseline.value = prevBaseline
        lastRunSnapshot.value = snapshot
        if (!options.silent) showToast('预览已生成')
      } catch(e) {
        if (e && e.name === 'AbortError') {
          showToast('本地等待超时（300 秒），后端还在跑，正在改为轮询等结果')
          // finally 会把 testingStyle 置回 false，所以等它执行完再接管进度轮询
          setTimeout(() => resumeStyleTestIfRunning(), 0)
        } else {
          showToast(e.message)
        }
      } finally {
        if (timeoutId) clearTimeout(timeoutId)
        stopStyleProgressPolling()
        testingStyle.value = false
        // 成功/失败都刷新历史：失败后端也会落一条（带原因），不用手动点刷新才看得到
        loadStyleHistory()
      }
    }

    // ---- 工具函数 ----
    function statusLabel(s) {
      return { pending: '待执行', queued: '排队中', running: '执行中', stopped: '已停止', success: '成功', failed: '失败', manual: '待处理', drafting: '成稿中', drafted: '待发布', scheduled: '定时待发' }[s] || s
    }
    function riskLabel(r) {
      return { aggressive: '激进', balanced: '均衡', safe: '高安全' }[r] || r
    }
    function weixinPaidModeLabel(mode) {
      return { paid: '开启付费', free: '不开启付费' }[mode] || mode
    }
    function fmtTime(t) {
      if (!t) return '-'
      const d = new Date(t)
      if (Number.isNaN(d.getTime())) return String(t)
      return d.toLocaleString('zh-CN', { hour12: false })
    }
    function numFmt(v) {
      const n = Number(v || 0)
      if (!Number.isFinite(n)) return '0'
      if (Math.abs(n) >= 100000000) return (n / 100000000).toFixed(n >= 1000000000 ? 1 : 2).replace(/\.0+$/, '') + '亿'
      if (Math.abs(n) >= 10000) return (n / 10000).toFixed(n >= 100000 ? 1 : 2).replace(/\.0+$/, '') + '万'
      return Math.round(n).toLocaleString('zh-CN')
    }
    // 金额专用：保留两位小数（numFmt 会把 0.27 取整成 0）
    function moneyFmt(v) {
      const n = Number(v || 0)
      if (!Number.isFinite(n)) return '0.00'
      return n.toLocaleString('zh-CN', { minimumFractionDigits: 2, maximumFractionDigits: 2 })
    }
    function textWordCount(text) {
      const s = String(text || '').trim()
      if (!s) return 0
      const cjk = (s.match(/[\u3400-\u9fff]/g) || []).length
      const latin = s.replace(/[\u3400-\u9fff]/g, ' ').match(/[A-Za-z0-9]+(?:[-'][A-Za-z0-9]+)*/g) || []
      return cjk + latin.length
    }
    function styleResultWordCount(result) {
      const checked = result?.word_check?.count
      if (Number.isFinite(Number(checked))) return Number(checked)
      return textWordCount(result?.result?.content)
    }
    function rateFmt(v) {
      const n = Number(v || 0)
      if (!Number.isFinite(n) || n <= 0) return '0%'
      return (n * 100).toFixed(n >= 0.1 ? 1 : 2).replace(/\.0$/, '') + '%'
    }
    function percentFmt(v) {
      const n = Number(v || 0)
      if (!Number.isFinite(n) || n <= 0) return '0%'
      return Math.min(100, n * 100).toFixed(n >= 0.1 ? 1 : 2).replace(/\.0$/, '') + '%'
    }
    function styleSimilarityRiskClass(similarity) {
      return { high: 'high', medium: 'medium', low: 'low' }[similarity?.risk || 'low'] || 'low'
    }
    function styleSimilarityRiskLabel(similarity) {
      return { high: '高风险', medium: '中风险', low: '低风险' }[similarity?.risk || 'low'] || '低风险'
    }
    function trendWidth(reads) {
      const maxReads = Math.max(1, ...analyticsTrends.value.map(item => Number(item.reads || 0)))
      const pct = Math.max(4, Math.round(Number(reads || 0) / maxReads * 100))
      return pct + '%'
    }
    function platformInitial(name) {
      return String(name || '媒').slice(0, 2).toUpperCase()
    }
    function platformGroup(p) {
      const meta = platforms.value.find(item => item.value === p)
      if (meta?.group) return meta.group
      return {
        xiaohongshu: 'domestic', toutiao: 'domestic', toutiao_micro: 'domestic', zhihu: 'domestic',
        bilibili: 'domestic', douyin: 'domestic', kuaishou: 'domestic',
        baijiahao: 'domestic', weixin: 'domestic', weixin_video: 'domestic',
        penguin: 'domestic', wangyi: 'domestic', dayu: 'domestic',
      }[p] || 'overseas'
    }
    function platformGroupLabel(group) {
      return { domestic: '国内平台', overseas: '海外平台' }[group || 'overseas'] || group || '海外平台'
    }
    function platformIcon(p) {
      // 百家号用官方方形 icon（渐变图形版，取自百家号后台 logo）
      if (p === 'baijiahao') return '/assets/platforms/baijiahao_icon.svg'
      const meta = platforms.value.find(item => item.value === p)
      if (meta && meta.icon_url && (
        String(meta.icon_url).startsWith('/assets/') ||
        String(meta.icon_url).startsWith('/newsnow-icons/')
      )) return meta.icon_url
      return {
        xiaohongshu: '/assets/platforms/xiaohongshu_hi.png',
        toutiao: '/assets/platforms/toutiao_hi.png',
        toutiao_micro: '/assets/platforms/toutiao_hi.png',
        zhihu: '/assets/platforms/zhihu_hi.png',
        bilibili: '/newsnow-icons/bilibili.png',
        douyin: '/assets/platforms/douyin.svg',
        kuaishou: '/assets/platforms/kuaishou.svg',
        baijiahao: '/assets/platforms/baijiahao_icon.svg',
        weixin: '/newsnow-icons/weixin_gzh.png',
        penguin: '/assets/platforms/penguin.ico',
        wangyi: '/assets/platforms/wangyi.svg',
        dayu: '/assets/platforms/dayu.svg',
        youtube: '/assets/platforms/youtube.svg',
        x: '/assets/platforms/x.svg',
        instagram: '/assets/platforms/instagram.svg',
        tiktok: '/assets/platforms/tiktok.svg',
        facebook: '/assets/platforms/facebook.svg',
        linkedin: '/assets/platforms/linkedin.svg',
        medium: '/assets/platforms/medium.svg',
        reddit: '/assets/platforms/reddit_hi.png',
        threads: '/newsnow-icons/threads.png',
        weixin_video: '/newsnow-icons/weixin_video.png',
      }[p] || ''
    }
    function platformColor(p) {
      return { xiaohongshu: '#ff2442', toutiao: '#e8321c', zhihu: '#0084ff', bilibili: '#fb7299',
               douyin: '#000000', kuaishou: '#ff4906',
               baijiahao: '#2932e1', weixin: '#07c160', penguin: '#1c6bef', wangyi: '#c20c0c', dayu: '#ff6900',
               youtube: '#ff0000', x: '#000000', instagram: 'linear-gradient(135deg,#f58529,#dd2a7b,#8134af,#515bd4)',
               tiktok: '#111111', facebook: '#1877f2', linkedin: '#0a66c2', medium: '#000000',
               reddit: '#ff4500', threads: '#101010', weixin_video: '#07c160' }[p] || '#888'
    }

    // 每张表的横向滚动统一走顶部这条代理滚动条（sticky 住，表格再长也看得见、拖得到），
    // 容器原生那条在底边、表格一长就被推到屏幕外，已在 CSS 里隐藏。
    // 竖向不再给表格单独设高度上限——那会和页面滚动套娃出第二条上下滚动条，跟着整页滚就好。
    let fitTableRaf = null
    let fitTableTimer = null
    function ensureHScrollProxy(wrap) {
      let proxy = wrap.previousElementSibling
      if (!proxy || !proxy.classList.contains('hscroll-proxy')) {
        proxy = document.createElement('div')
        proxy.className = 'hscroll-proxy'
        proxy.innerHTML = '<div class="hscroll-inner"></div>'
        wrap.parentNode.insertBefore(proxy, wrap)
        let syncing = false
        proxy.addEventListener('scroll', () => {
          if (syncing) return
          syncing = true; wrap.scrollLeft = proxy.scrollLeft; syncing = false
        }, { passive: true })
        wrap.addEventListener('scroll', () => {
          if (syncing) return
          syncing = true; proxy.scrollLeft = wrap.scrollLeft; syncing = false
        }, { passive: true })
      }
      const need = wrap.scrollWidth > wrap.clientWidth + 1
      proxy.style.display = need ? 'block' : 'none'
      if (need) proxy.firstElementChild.style.width = wrap.scrollWidth + 'px'
    }
    function fitTableWraps() {
      // Vue 重渲染可能把 .table-wrap 换掉，留下孤儿代理条，先清掉
      document.querySelectorAll('.hscroll-proxy').forEach(p => {
        const next = p.nextElementSibling
        if (!next || !next.classList.contains('table-wrap')) p.remove()
      })
      document.querySelectorAll('.table-wrap').forEach(ensureHScrollProxy)
    }
    function scheduleFitTableWraps() {
      if (fitTableRaf) return
      fitTableRaf = requestAnimationFrame(() => { fitTableRaf = null; fitTableWraps() })
    }

		    onMounted(() => {
		      showAddAccount.value = false
		      showArticleForm.value = false
		      showPublishModal.value = false
		      publishTarget.value = null
		      publishAccountIds.value = []
		      discoveryDetailMode.value = false
		      pollLogs()
		      window.addEventListener('hashchange', applyHashPage)
		      applyHashPage()
		      queuePageDataLoad(page.value || 'dashboard', 0, { interactive: false })
		      queuePageDataLoad('settings', 700, { interactive: false })
		      deferAppTask(pollLogs, 900)
      logTimer = setInterval(pollLogs, 5000)
      queueTimer = setInterval(() => {
        // 发帖任务现在是「发布历史」的第二个子 tab，page 恒为 articles，得看 tab
        const onTasksTab = page.value === 'articles' && pubHistoryTab.value === 'tasks'
        if (queueRunning.value || onTasksTab) loadHotspotQueue().catch(() => {})
      }, 4000)
      // 停在文章管理页时定期刷一下「数据」列：后台发布后/定时同步抓到的新指标能自己冒出来
      metricsTimer = setInterval(() => {
        if (page.value === 'articles') loadArticleMetrics().catch(() => {})
      }, 5 * 60 * 1000)
      // 窗口重新可见时对一下后端那份最新结果：有可能是在别处（或切走期间）跑完的
      document.addEventListener('visibilitychange', onStylePageVisible)
      window.addEventListener('focus', onStylePageVisible)
      nextTick(fitTableWraps)
      window.addEventListener('resize', scheduleFitTableWraps)
      // 表格是随数据/弹窗动态出现的，定时兜一下比到处埋钩子省事
      fitTableTimer = setInterval(scheduleFitTableWraps, 1500)
    })
	    onBeforeUnmount(() => {
	      if (logTimer) clearInterval(logTimer)
	      if (queueTimer) clearInterval(queueTimer)
	      if (metricsTimer) clearInterval(metricsTimer)
	      if (autoEnqueuePoll) clearInterval(autoEnqueuePoll)
	      stopDiscoveryJobPolling()
	      stopStyleProgressPolling()
	      document.removeEventListener('visibilitychange', onStylePageVisible)
	      window.removeEventListener('focus', onStylePageVisible)
	      if (fitTableTimer) clearInterval(fitTableTimer)
	      window.removeEventListener('resize', scheduleFitTableWraps)
	    })

	    return {
	      page, contentRef, menus, pageHeading, pageSubtitle, sidebarCollapsed, toggleSidebar, setPage, systemStatus, hotspotSourceLabel, hotspotSourceTitle,
	      accounts, accountCards, accountGroups, articles, tasks, hotspots, hotspotDataTab, newsnowSources, selectedNewsnowSource,
	      redditGrowthMode, redditGrowthAccount, redditGrowthProfile, redditGrowthPlan, redditGrowthTargets,
	      redditGrowthTodayTasks, redditGrowthQueue, redditGrowthDraft, redditGrowthTrend, redditGrowthRisks,
	      redditGrowthPendingCount, redditGrowthLoading, redditGrowthSaving, redditGrowthDrafting, redditGrowthBound,
	      redditGrowthRiskLabel, redditGrowthRiskTone, openRedditGrowth, closeRedditGrowth, redditGrowthActionLabel,
	      startRedditGrowthPlan, generateRedditCommentDraft, saveRedditDraftToQueue, confirmRedditGrowthTask, skipRedditGrowthTask,
      redditCreds, redditCredsOpen, redditCredsTesting, redditCredsMsg, redditCredsForm,
      redditManualOpen, redditManualForm, toggleRedditCreds, saveRedditCreds, testRedditCreds, clearRedditCreds, saveManualKarma,
	      platformLlm, platformLlmLoading, platformLlmError, platformSel, platformModels, platformLlmStatus,
	      loadPlatformLlm, onPlatformProviderChange, syncPlatformLlm,
	      newsnowHotItems, fetchingNewsnowHot, currentNewsnowSource, platforms,
	      discoveryGroups, discoveryPlatforms, discoveryGroupFilter,
	      hasDiscovery, discoveryForm, filteredDiscoveryPlatforms,
			      discoveryProgressSteps, discoveryProgressPercent, discoveryProgressLabel, discoveryAnalysisPayload,
			      selectedDiscoveryPlatform, discoveryDetailMode, openingDiscoveryLogin, browsingDiscovery, analyzingDiscovery, discoveryResult,
			      discoveryJob,
			      discoveryCookieChip,
			      discoveryPosts, discoveryAnalysis, styleCopyPost, styleCopySummary, activeDiscoveryAside,
			      discoveryHistory, discoveryHistoryLoading, discoveryHistoryPlatform, discoveryHistoryTotal,
			      discoverySnapshot, loadDiscoveryHistory, openDiscoveryHistory, openDiscoverySnapshot,
			      backToLiveDiscovery, deleteDiscoverySnapshot, clearDiscoveryHistory, discoverySnapshotLabel,
				      discoveryPostText, discoveryPostPreview, discoveryPostCanToggle, isDiscoveryPostExpanded, mediaPreviewSrc, toggleDiscoveryPostExpand,
			      loadDiscoveryPlatforms, selectDiscoveryPlatform, openDiscoveryDetail, closeDiscoveryDetail, clearDiscoveryResults,
			      openDiscoveryLogin, browseDiscovery, downloadDiscoveryJson, analyzeDiscovery, analyzeSingleDiscoveryPost, copyPostStyle, sendStyleCopyToStyleCenter,
			      quickBrowseDiscovery, xhsSpiderShow, xhsSpiderMode, xhsSpiderLoading, xhsSpiderStatusLoading, xhsSpiderLoginStarting,
			      xhsSpiderStatus, xhsSpiderStatusText, xhsSpiderNotes, xhsSpiderDetail, xhsSpiderForm, xhsSpiderLoginQr, xhsSpiderLoginMsg,
			      openXhsSpider, closeXhsSpider, refreshXhsSpiderStatus, runXhsSpiderSearch, runXhsSpiderNote, runXhsSpiderUserNotes,
			      openXhsSpiderNote, startXhsSpiderLogin,
			      xhsFavMode, xhsFavStatus, xhsFavStatusLine, xhsFavSyncText, xhsFavSyncRunning, xhsFavItems, xhsFavTotal,
			      xhsFavPage, xhsFavSize, xhsFavQuery, xhsFavFilter, xhsFavSort, xhsFavLoading, xhsFavSummarizing,
			      xhsFavDetailItem, xhsFavDigest, xhsFavDigestExists, xhsFavDigestLoading, xhsFavDigestKey,
			      xhsFavDigestLabel, xhsFavSelectedTodos, xhsFavPushing, xhsFavPushMsg,
			      xhsFavConfigForm, xhsFavSavingConfig, xhsFavQr, xhsFavLoginMsg, xhsFavLoginStarting,
			      loadXhsFavStatus, loadXhsFavList, xhsFavReload, startXhsFavSync, cancelXhsFavSync,
			      runXhsFavSummarize, loadXhsFavDigest, buildXhsFavDigest, toggleXhsFavTodo, pushXhsFavTodos,
			      saveXhsFavConfig, startXhsFavLogin, xhsFavWeekKey,
			      xhsFavCookieInput, xhsFavCookieSaving, xhsFavCookieMsg, saveXhsFavCookie,
			      xhsFavInsightShow, xhsFavInsightNote, xhsFavInsight, xhsFavInsightLoading, xhsFavInsightErr,
			      xhsFavInsightPicked, xhsFavInsightTitles, xhsFavInsightPushing, xhsFavInsightPushMsg,
			      openXhsFavInsight, closeXhsFavInsight, runXhsFavInsight, toggleXhsFavInsightTodo,
			      pushXhsFavInsightTodos, xhsFavInsightPriorityLabel,
			      xhsGhItems, xhsGhTotal, xhsGhPage, xhsGhSize, xhsGhQuery, xhsGhFilter, xhsGhLoading,
			      xhsGhStats, xhsGhJob, xhsGhRunning, xhsGhJobText, xhsGhConfigForm, xhsGhShowCfg,
			      xhsGhSavingCfg, loadXhsGhStatus, loadXhsGhList, xhsGhReload, startXhsGh,
			      cancelXhsGh, downloadXhsGh, resolveXhsGh, openXhsGhDir, editXhsGh, deleteXhsGh,
			      saveXhsGhConfig, xhsGhStatusLabel, xhsGhNum,
			      wxoaShow, wxoaMode, wxoaLoading, wxoaSaving, wxoaStatus, wxoaStatusText, wxoaForm, wxoaAccounts, wxoaArticles, wxoaDetail, wxoaSelectedFakeid,
			      wxoaQr, wxoaLoginStarting, wxoaLoginMsg,
			      openWxoaSpider, closeWxoaSpider, refreshWxoaStatus, saveWxoaCred, startWxoaLogin, stopWxoaLoginPolling,
			      runWxoaQuickGrab, runWxoaSelfGrab, runWxoaSearch, selectWxoaAccount, runWxoaArticles, openWxoaDetail,
			      toggleDiscoveryAside,
	      hotspotQueue, queueRunning, queueingId, hasQueuedHotspotTasks, selectedQueueIds, batchDeletingQueue, toggleSelectAllQueue, batchDeleteHotspotQueueItems, activeHotspotQueue, filteredHotspotQueue, queueStatusFilter, pagedHotspotQueue, queuePage, queuePageSize, queueTotalPages, queuePageWindow, setQueuePage, queueErrorOpenIds, toggleQueueError,
	      dashboardSummary, dashboardActionItems, dashboardYesterdayPlatforms, dashboardTopArticles,
      todayOverview, loadTodayOverview, syncPlatformSummary, platformSummarySyncing, todayPublishList, loadTodayPublish,
      ovCell, platformRowSyncing, refreshPlatformRow,
      accountRingActions, runAccountAction, platformTrend, togglePlatformTrend, setTrendMetric, trendMetricOptions, trendGeom, trendLinePoints,
	      dashboardRecentQueue, dashboardRecentTasks, dashboardPlatformWidth, dashboardMetricArticle, openDashboardArticleAnalytics,
	      analyticsDays, analyticsPlatform, analyticsPlatformsOptions, analyticsOverview, analyticsPlatformRows,
      analyticsPlatformTip,
	      analyticsArticles, analyticsTrends, analyticsSnapshots, analyticsLastSync, syncingAnalytics,
	      analyticsFocusedArticleId, analyticsFocusedArticle, loadAnalytics, changeAnalyticsPlatform,
	      clearArticleAnalyticsFilter, platformNameForAnalytics, syncAnalytics,
      riskLevels, settingsTabs, settingsActiveTab, switchSettingsTab, settingsForm, savingSettings, saveSettings,
      notifyPanel, notifyStatus, notifyForm, notifyEventList, notifyLog, notifyLogScope, notifyLoading, notifySaving,
      notifyTesting, notifyLoadingLog, notifyTestMsg, notifyChannelLabel, loadNotifyPanel, loadNotifyLog,
      setNotifyLogScope, saveNotifyConfig, testNotifyPush, notifyResultLabel, notifyResultReason, notifyResultTone,
      notifyEventOpen, toggleNotifyEvent, notifyEventFreqText,
      riskRules, loadRiskRules, riskGroupExpanded, toggleRiskGroup, riskGroupItems, riskCollapseLimit,
      riskBlockLog, riskBlockLogLoading, loadRiskBlockLog, clearRiskBlockLog,
      riskTestText, riskChecking, riskTestResult, runRiskCheck,
      dailyPipelineConfig, dailyPipelineDrafts, dailyPipelineRunning,
      dailyPipelineLastDraft, dailyPipelineLastPublish, dailyPipelineLastDetails,
      dailyPipelineLoading, dailyPipelineSaving,
      dailyPipelineTasks, dailyPipelineTaskEdit, dailyPipelineTaskSaving,
      openDailyPipelineTask, toggleDailyPipelineTask, saveDailyPipelineTask,
      dpTopicCards, dpTopicLoading, dpTopicPool, loadDpTopicCards, nextDpTopicBatch, isDpTopicPreferred, toggleDpTopic,
      dpSourceOptions, dpSourcePresets, dpSourceMax, dpSourceLoading, dpSourceKeyword, dpSourceOpen,
      dpSourceSelected, dpSourceSelectedLabels, dpSourceGroups,
      loadDpSourceOptions, isDpSourceOn, toggleDpSource, isDpSourcePresetOn, toggleDpSourcePreset,
      clearDpSources, toggleDpSourcePanel,
      dailyPipelineDetail, dailyPipelineDetailTab, openDailyPipelineDetail,
      dailyPipelineDetailDrafts, dailyPipelineDetailLogs, openPipelineDetailArticle,
      dpHistoryOpen, dpHistoryLoading, dpHistoryItems, loadDpHistory, toggleDpHistory,
      dpHistoryLabel, dpHistoryTone, openDpHistoryArticle,
      dpActiveProgress, dpActivePlatform, dpStageTrail, dpProgressTitle, dpProgressState,
      dpProgressIndexText, dpProgressStatText, dismissDpProgress, dpLastDraftTip,
      loadDailyPipelineStatus, loadDailyPipelineProgress,
      runDailyPipelineDraft, runDailyPipelinePublish,
      dpConfirm, openDpConfirm, dpConfirmRun, discardDraft,
      autoEnqueueConfig, autoEnqueueDomains, autoEnqueuePlatforms, autoEnqueueTargetList,
      autoEnqueueSaving, autoEnqueueRunning, autoEnqueueResult, autoEnqueueProgress,
      loadAutoEnqueueConfig, saveAutoEnqueueConfig, runAutoEnqueue, toggleAutoEnqueuePlatform, toggleAutoEnqueueSource, actionLabel, platformName, ruleValuesText, setRuleValues, toggleRuleDomain, addFilterRule, removeFilterRule,
      modelPresets, modelPresetSelected, applyModelPreset, modelTestForm, modelTestResult, testingModel, testModelConfig, modelUsage, fetchingModelUsage, fetchModelUsage,
      weixinPaidModes, weixinPaidModeLabel,
      stylePlatforms, selectedStylePlatform, currentPlatformStylePresets, activeStylePresetKey, currentStylePresetKey,
      currentStyleProfile, selectedStylePresetKeys, selectStylePreset, setActiveStylePreset, createStylePreset,
      activateAndSaveStylePreset,
      stylePresetsForPlatform, stylePresetName, styleTestForm, styleTestResult, testingStyle, runStyleTest,
      styleImageForm, stylePreviewBlocks,
      previewDisabledHint, onGeneratePreviewClick,
      styleTopicTree, styleTopicCat, styleTopicSub, styleSubOptions, onStyleTopicCatChange, loadStyleTopics,
      styleTopicsLoading, ensureStyleTopics, ensurePlatformLlm,
      styleRunMeta, fmtRunSeconds, styleStepSeconds,
      stylePipelineLog, pipeLogRef,
      styleHistory, styleHistoryLoading, styleHistoryFailedCount, onStyleHistoryToggle, loadStyleHistory, restoreStyleHistoryItem,
      styleEnqueueingTs, enqueueStyleHistoryItem, unqueueStyleHistoryItem,
      stylePublishPlatforms, histPlatformSelected, histPlatformsFor, histPlatformLabels,
      toggleHistPlatform, stylePublishingTs, publishNowStyleHistoryItem,
      publishedPlatformIds, isPlatformPublished,
      styleSchedulingTs, styleScheduleDlg, styleScheduleMin, styleScheduleQuick,
      fmtSchedShort, openStyleSchedule, closeStyleSchedule, submitStyleSchedule,
      cancelStyleSchedule,
      deleteStyleHistoryItem, clearStyleHistory,
      dirPlatform, dirCat, dirSub, dirPregenId, dirSaving, dirList, dirPlatformOptions,
      dirSubOptions, dirPregenOptions, dirPregenFiltered, onDirCatChange, onDirSubChange,
      onDirPregenPick, onDirPregenChange, dirStateFor, loadDirectionData,
      saveDailyDirection, clearDailyDirection,
      styleWordPreset, styleModelPick, styleModelOptions, modelStatSuffix, styleModelStats, styleModelStatHint, loadStyleModelStats,
      toggleStyleSmartImage, setStyleSmartImageOn, styleEffectiveTopic,
      stylePreviewPlatforms, previewPlatform, previewAccountName,
      styleTestProgress, stylePipelineSteps, stylePipelineStateMap, stylePipelineCurrentLabel, stylePipelinePercent,
      styleHotspotSourceId, styleHotspotSourceList, styleHotspotItems, styleHotspotPlaceholder,
      onStyleHotspotSourceChange, onStyleHotspotPick,
      styleWorkbenchTab, switchStyleWorkbenchTab,
      pubHistoryTab, switchPubHistoryTab,
      styleRunProfile, resetStyleRunProfile, selectStylePlatform,
      styleTuneForm, styleTuneModes, setStyleTuneMode, applyStyleTuneToRunProfile, scheduleStylePreviewIfReady,
      analyzingStyleReference, styleReferenceAnalysis, analyzeStyleReference, applyStyleAnalysisToRunProfile,
      percentFmt, styleSimilarityRiskClass, styleSimilarityRiskLabel,
      styleReferencePost, styleReferenceText, styleReferenceSourceLabel, styleReferenceTitle, styleReferenceUrl,
      styleReferenceWordCount, styleReferenceCategories, styleReferenceMedia, styleReferenceHasMeta,
      toast,
      // 日志
      logs, logCollapsed, logAutoScroll, logBodyRef, logExtra, clearLogs,
      // 账号
      showAddAccount, newAccount, addAccount, loginAccount, testBaijiahaoLogin, testWeixinLogin, deleteAccount,
      loginPlatformCard, startLogin, loginBtnLabel, openCreatorCenter, showAccountRecords, accountStatusLabel,
      loginStates, loadLoginStates, accountStatusText, accountStatusClass, accountStatusTip,
      accountProfile, accountProfileSupportedFor, accountProfileSyncing, refreshAccountProfile,
      accountDetailPlatform, accountDetail, accountCookieInfo, accountCookieDraft, accountCookieBusy,
      accountCookieTest, testAccountCookie,
      accountCookieState, retryLoadAccountCookie,
      selectAccountPlatform, saveAccountCookie, clearAccountCookie, fillCookieFromBrowser,
      qrLogin, refreshQrLogin, closeQrLogin, openPublishLoginQr,
      // 文章
	      showArticleForm, editingArticle, openNewArticle, editArticle, saveArticle, deleteArticle, openArticleAnalytics,
	      openPlatformHome,
	      platformPosts, platformStatusSyncing, platformSyncAt, syncPlatformStatus,
	      articlePage, articlePageSize, articleTotal, articleStats, articleLoading, articleTotalPages, pagedArticles, articlePageWindow, setArticlePage,
	      platformPostStatusText, platformPostTone, deletablePlatformPosts, deletePlatformPost,
	      articleTitleHint, openArticleTitle,
	      articleFilter, articleStatusKey, articleStatusLabel, articleStatusTone, schedTooltip,
	      articleMetric, syncArticleMetrics, metricsSyncing, metricsSyncAt,
	      // 素材
	      materials, loadingMaterials, savingMaterial, crawlingMaterials,
	      selectedMaterialIds, materialSharedTags, materialUrlForm, materialCrawlForm, showMaterialAdd,
	      loadMaterials, addMaterialFromUrl, crawlMaterials,
	      toggleMaterialSelection, deleteMaterial, formatBytes,
	      taskImageSearchOpen, searchingTaskImages, taskImageSearchContext, taskImageSearchForm,
	      taskImageSearchResult, taskImageSearchAssets, openTaskImageSearch, articleHotspotQueueItem, closeTaskImageSearch, runTaskImageSearch,
      // 发布
      showPublishModal, publishTarget, publishAccountIds, publishRisk, publishArticle, confirmPublish,
      // 任务
      loadHotspotQueue, startHotspotQueue, stopHotspotQueue, deleteHotspotQueueItem, openQueueArticle, previewQueueItemInStyle, isStylePreviewSupported, deleteTask,
      // 热点
      fetchingHot, fetchHotspots, hotspotToArticle, publishingId, hotspotPublishPlatforms,
      hotspotPublishStyles, ensureHotspotPublishStyle, hotspotPublishMaxChars,
      loadNewsnowHot, selectNewsnowSource, commentAndPublishHotspot, addHotspotToQueue, hotspotPlatformName, hotspotPlatformLabel,
      interpretingId, interpretModal, interpretHotspot, closeInterpretModal, saveInterpretToArticle,
	      newsnowMode, switchNewsnowMode, newsnowKeyword, sourceDetailCache, pinnedSourceId, hoverSourceId,
      displaySource, displayItems, displaySourceId, closeSourceDetail, onAggregateChipClick,
      onAggregateChipEnter, onAggregateChipsLeave, preloadAllSourceDetails, fetchSourceDetail,
      batchPlatforms, toggleBatchPlatform,
      isQueuedDetail, queueDetailItem,
      isPlatformQueued, queueByPlatform,
      primaryPlatform, isPlatformSelected,
      toggleSelectAllInSource, batchQueueSourceItems, selectedCountInSource, batchCheckClass,
	      selectedHotspotIds, isHotspotSelected, toggleHotspotSelected, toggleSelectAllHotspots,
	      batchPublishPlatform, batchPublishStyle, ensureBatchStyle, batchQueueing, batchAddToQueue,
	      highlightKeyword, DEFAULT_HOTSPOT_PUBLISH_PLATFORM,
      // 工具
      statusLabel, riskLabel, fmtTime, platformInitial, platformIcon, platformColor,
      platformGroup, platformGroupLabel,
      numFmt, moneyFmt, textWordCount, styleResultWordCount, rateFmt, trendWidth,
      // 风格中心：对比/固化
      styleTestBaseline, showStyleCompare, lastRunSnapshot,
      bakeStyleRunProfile, stanceLabel, captureStyleRunSnapshot,
      // 选题中心
      topicAnalysis, topicLoading, topicSelectedPlatform, topicTopicsPlatform,
      loadTopicAnalysis, refreshTopicAnalysis, topicPlatformName,
      // 选题偏向配置
      topicPrefs, topicPrefsPanelOpen, topicPrefsPlatform, topicPrefsSaving,
      topicPrefInput, topicPrefPlatformList, topicPrefsConfiguredCount, topicPrefsNote,
      toggleTopicPrefsPanel, addTopicPrefTag, removeTopicPrefTag, saveTopicPreferences,
      // 手动选题（挑热点 / 输入主题匹配 → 存成偏好话题）
      topicMode, switchTopicMode, tmPlatforms, tmPlatform, tmPlatformLabel, tmMaxSelected,
      tmQuery, tmMatching, tmMatches, tmPool, tmPoolLoading, tmPoolFilter,
      tmSelected, tmCustomTitle, tmSaving, tmMatchMeta, tmVisible, tmCountFor,
      loadTmPool, matchTopics, resetTmSearch, isTmSelected, toggleTmSelect,
      removeTmSelected, clearTmSelected, addTmCustom, saveTmToPreferred,
      tmPreviewing, tmPreview, previewTmPick,
    }
  }
}).mount('#app')
