/* 金融助手 Vue3 前端 —— 复刻 finacal 行情 tab，全新组件化，不依赖 ui-kit.js */
'use strict';

const { createApp, ref, reactive, computed, onMounted, watch, nextTick } = Vue;

// ---------- 列定义（复刻原 _A_COLS / QCOLS，按 lite/std/pro 分档） ----------
// 复刻原 market.js 的 _A_COLS 22 列（lite 12 / std 18 / pro 22）
// 列顺序与原版一致：代码 名称 板块 行业 类型 性质 最新价 涨跌幅 涨跌额 今开 最高 最低
//                   成交量 成交额 振幅 换手率 量比 市盈率TTM 近7日 总市值 流通市值 市净率
const A_COLS = [
  { key: 'symbol', label: '代码', cls: 'q-code', lv: 0, kind: 'acode' },
  { key: 'name', label: '名称', cls: 'q-name', lv: 0, kind: 'aname' },
  { key: 'board', label: '板块', lv: 0, kind: 'aboard', menu: 1 },
  { key: 'industry', label: '行业', lv: 1, kind: 'aindustry' },
  { key: 'kind', label: '类型', lv: 1, kind: 'akind' },
  { key: 'tpos', label: '性质', lv: 1, kind: 'atpos' },
  { key: 'price', label: '最新价', lv: 0, num: 1, kind: 'aprice' },
  { key: 'change_pct', label: '涨跌幅', lv: 0, num: 1, kind: 'apct' },
  { key: 'change_amt', label: '涨跌额', lv: 0, num: 1, kind: 'achg' },
  { key: 'open', label: '今开', lv: 1, num: 1, kind: 'anum' },
  { key: 'high', label: '最高', lv: 1, num: 1, kind: 'anum' },
  { key: 'low', label: '最低', lv: 1, num: 1, kind: 'anum' },
  { key: 'volume', label: '成交量', lv: 0, num: 1, kind: 'alots' },
  { key: 'amount', label: '成交额', lv: 0, num: 1, kind: 'abig' },
  { key: 'amplitude', label: '振幅', lv: 2, num: 1, kind: 'aamp' },
  { key: 'turnover_rate', label: '换手率', lv: 0, num: 1, kind: 'aturn' },
  { key: 'vol_ratio', label: '量比', lv: 0, num: 1, kind: 'avr' },
  { key: 'pe', label: '市盈率TTM', lv: 0, num: 1, kind: 'ape' },
  { key: 'd7', label: '近7日', lv: 0, num: 1, kind: 'ad7' },
  { key: 'mkt_cap', label: '总市值', lv: 2, num: 1, kind: 'abig' },
  { key: 'circ_mc', label: '流通市值', lv: 2, num: 1, kind: 'abig' },
  { key: 'pb', label: '市净率', lv: 2, num: 1, kind: 'anum' },
];
// ── A股 列单元格辅助（复刻原 market.js 的 _A_COLS 渲染口径）──
const BOARD_TXT = { sh: '沪', sz: '深', cyb: '创', kcb: '科', bj: '北', sh_fund: '沪基', sz_fund: '深基' };
const BOARD_FULL = { sh: '沪市主板', sz: '深市主板', cyb: '创业板', kcb: '科创板', bj: '北交所',
                     sh_fund: '上交所场内基金/ETF', sz_fund: '深交所场内基金/ETF', other: '其他' };
const KIND_TXT = { stock: '股', etf: 'ETF', lof: 'LOF' };
const KIND_FULL = { stock: '股票', etf: '场内 ETF', lof: 'LOF / 场外转场内基金' };

/** 代码 → 板块（与后端 data_service.board_of 同一套规则） */
function boardOf(code) {
  const c = String(code || '');
  if (c.startsWith('688') || c.startsWith('689')) return 'kcb';
  if (c.startsWith('300') || c.startsWith('301')) return 'cyb';
  if (c.startsWith('6')) return 'sh';
  if (c.startsWith('000') || c.startsWith('001') || c.startsWith('002') || c.startsWith('003')) return 'sz';
  if (c.startsWith('5')) return 'sh_fund';
  if (c.startsWith('15') || c.startsWith('16') || c.startsWith('18')) return 'sz_fund';
  if (c.startsWith('8') || c.startsWith('4') || c.startsWith('92')) return 'bj';
  return 'other';
}
/** 代码段 → 股票 / ETF / LOF（不需要请求，纯前缀判定） */
function kindOf(code) {
  const c = String(code || '');
  if (c.startsWith('159')) return 'etf';
  if (c.startsWith('51') || c.startsWith('52') || c.startsWith('56') || c.startsWith('58')) return 'etf';
  if (c.startsWith('50') || c.startsWith('15') || c.startsWith('16') || c.startsWith('17') || c.startsWith('18')) return 'lof';
  return 'stock';
}
/** 股 → 手（1 手 = 100 股），再按万/亿缩写 */
function lotsTxt(v) {
  if (v == null || isNaN(v)) return '—';
  const lots = Number(v) / 100;
  if (lots >= 1e8) return (lots / 1e8).toFixed(2) + '亿手';
  if (lots >= 1e4) return (lots / 1e4).toFixed(2) + '万手';
  return Math.round(lots).toLocaleString() + '手';
}
/** 元 → 万/亿（成交额、市值共用） */
function bigTxt(v, unit) {
  if (v == null || isNaN(v)) return '—';
  const n = Number(v);
  if (n >= 1e8) return (n / 1e8).toFixed(2) + '亿' + (unit || '');
  if (n >= 1e4) return (n / 1e4).toFixed(2) + '万' + (unit || '');
  return Math.round(n).toLocaleString() + (unit || '');
}
/** 振幅：接口没给就 (高−低)/昨收 自己算 */
function ampOf(r) {
  if (r.amplitude != null) return Number(r.amplitude);
  if (r.high != null && r.low != null && r.prev_close) return (r.high - r.low) / r.prev_close * 100;
  return null;
}

// 🔴 key 必须用后端字段名：/api/us/quotes 回的是 change_pct / change_amt / volume / rsi14，
// 早前写成 pct / chg / vol / rsi 会让这四列整列显示「—」（数据其实有）。
const US_COLS = [
  { key: 'symbol', label: '代码', cls: 'q-code', lv: 0 },
  { key: 'name', label: '名称', cls: 'q-name', lv: 0 },
  { key: 'industry', label: '行业', lv: 0 },
  { key: 'price', label: '最新价', lv: 0, num: 1, dec: 2 },
  { key: 'change_pct', label: '涨跌幅', lv: 0, num: 1, pct: 1 },
  { key: 'change_amt', label: '涨跌额', lv: 0, num: 1, sign: 1 },
  { key: 'open', label: '开盘', lv: 1, num: 1, dec: 2 },
  { key: 'high', label: '最高', lv: 1, num: 1, dec: 2 },
  { key: 'low', label: '最低', lv: 1, num: 1, dec: 2 },
  { key: 'volume', label: '成交量', lv: 1, num: 1, vol: 1 },
  { key: 'amount', label: '成交额', lv: 1, num: 1, money: 1 },
  { key: 'amplitude', label: '振幅', lv: 2, num: 1, plainPct: 1 },
  { key: 'mcap', label: '市值', lv: 2, num: 1, money: 1 },
  { key: 'pe', label: 'PE', lv: 2, num: 1 },
  { key: 'rsi14', label: 'RSI', lv: 2, num: 1, dec: 1 },
];
// 期货专用列（复刻原 market.js 的 _FUT_HEAD_HTML 12 列）：
// A股的「换手率 / 量比 / 市盈率 / 市净率」对期货没有对应概念，换成期货真实有的
// 持仓量 / 单位 / 板块 / 交易所 / 行情时间。涨跌幅口径 = 最新价 ÷ 昨结算（后端算好）。
const FUTURES_COLS = [
  { key: 'symbol', label: '代码', cls: 'q-code', lv: 0, futCode: 1 },
  { key: 'name', label: '名称', cls: 'q-name', lv: 0 },
  { key: 'price', label: '最新价', lv: 0, num: 1, futPrice: 1 },
  { key: 'change_pct', label: '涨跌幅', lv: 0, num: 1, pct: 1 },
  { key: 'change_amt', label: '涨跌额', lv: 0, num: 1, futChg: 1 },
  { key: 'volume', label: '成交量', lv: 0, num: 1, vol: 1 },
  { key: 'open_interest', label: '持仓量', lv: 0, num: 1, vol: 1 },
  { key: 'amount', label: '成交额', lv: 0, num: 1, futAmt: 1 },
  { key: 'unit', label: '单位', lv: 1, cls: 'fut-dim' },
  { key: 'board', label: '板块', lv: 1, cls: 'fut-dim' },
  { key: 'exchange', label: '交易所', lv: 1, cls: 'fut-dim' },
  { key: 'fut_time', label: '行情时间', lv: 1, num: 1, cls: 'fut-dim' },
];

// ---------- A股 四个整页 scope 的列（复刻原 features.js / dividend.js）----------
// 涨停板：封板时间 / 连板 / 开板次数 是本页独有，其余复用行情表口径
const LU_COLS = [
  { key: 'symbol', label: '代码', cls: 'q-code' },
  { key: 'name', label: '名称', cls: 'q-name' },
  { key: 'board', label: '板块', kind: 'board' },
  { key: 'fbt', label: '封板时间', kind: 'fbtTime' },
  { key: 'zbc', label: '连板', num: 1, kind: 'zbc' },
  { key: 'open_count', label: '开板次数', num: 1, kind: 'dim0' },
  { key: 'price', label: '最新价', num: 1, kind: 'price2', dir: 1 },
  { key: 'change_pct', label: '涨跌幅', num: 1, kind: 'pct', dir: 1 },
  { key: 'volume', label: '成交量', num: 1, kind: 'vol' },
  { key: 'amount', label: '成交额', num: 1, kind: 'vol' },
  { key: 'turnover_rate', label: '换手率', num: 1, kind: 'plainPct' },
  { key: 'mkt_cap', label: '总市值', num: 1, kind: 'yi' },
];
// 红利股：股息率 / 股息档 / 评级 三列是同一件事的三层判断，挨着放
const DIV_COLS = [
  { key: 'symbol', label: '代码', cls: 'q-code' },
  { key: 'name', label: '名称', cls: 'q-name' },
  { key: 'industry', label: '行业', kind: 'dim' },
  { key: 'price', label: '最新价', num: 1, kind: 'price2', dir: 1 },
  { key: 'change_pct', label: '涨跌幅', num: 1, kind: 'pct', dir: 1 },
  { key: 'yld', label: '股息率', num: 1, kind: 'divYield' },
  { key: 'band', label: '股息档', kind: 'divBand' },
  { key: 'tag', label: '评级', kind: 'divTag' },
  { key: 'roe', label: 'ROE', num: 1, kind: 'divRoe' },
  { key: 'pe', label: '市盈率', num: 1 },
  { key: 'pb', label: '市净率', num: 1 },
  { key: 'amount', label: '成交额', num: 1, kind: 'vol' },
  { key: 'score', label: '评分', num: 1, kind: 'score' },
];
// 热门板块：维度是板块不是个股，没有开高低/换手/PE
const HS_COLS = [
  { key: '_rank', label: '排名', num: 1, kind: 'dim' },
  { key: 'name', label: '板块', kind: 'strong' },
  { key: 'symbol', label: '板块代码', kind: 'dim' },
  { key: 'index', label: '指数', num: 1 },
  { key: 'change_pct', label: '涨跌幅', num: 1, kind: 'pct', dir: 1 },
  { key: 'turnover', label: '成交额', num: 1, kind: 'vol' },
  { key: 'updown', label: '上涨/下跌', num: 1, kind: 'hsUpdown' },
  { key: 'uprate', label: '上涨占比', num: 1, kind: 'hsUprate' },
  { key: 'leader_name', label: '领涨股', kind: 'leader' },
  { key: 'leader_pct', label: '领涨涨幅', num: 1, kind: 'pct', dir: 1 },
];
// 明日推荐：多因子综合分排名
// 因子键 → 中文名（后端 factors_json 里是英文键，直接摊在表格里一行英文很糊）
const FACTOR_CN = {
  momentum: '动量', turnover: '换手', amplitude: '振幅', breakout: '突破',
  liquidity: '流动', sector: '板块', trend: '趋势', value: '估值', vol_ratio: '量比',
};
const REC_COLS = [
  { key: 'rank', label: '排名', num: 1, kind: 'recRank' },
  { key: 'symbol', label: '代码', cls: 'q-code' },
  { key: 'name', label: '名称', cls: 'q-name' },
  { key: 'rec_date', label: '推荐日期', kind: 'recDate' },
  { key: 'current_price', label: '现价', num: 1, kind: 'price2' },
  { key: 'base_price', label: '基准价', num: 1, kind: 'price2dim' },
  { key: 'pct_chg', label: '推荐后涨跌', num: 1, kind: 'pct', dir: 1 },
  { key: 'score', label: '综合分', num: 1, kind: 'recScore' },
  { key: 'factors', label: '核心因子', kind: 'recFactors' },
];
const REC_EVAL_COLS = [
  { key: 'date', label: '日期', kind: 'date' },
  { key: 'n', label: '推荐数', num: 1 },
  { key: 'hits', label: '命中数', num: 1 },
  { key: 'hit_rate', label: '命中率', num: 1, kind: 'hitRate' },
  { key: 'avg_pct', label: '平均涨幅', num: 1, kind: 'pct', dir: 1 },
];
const REC_FACTOR_COLS = [
  { key: 'factor', label: '因子', kind: 'strong' },
  { key: 'weight', label: '权重', num: 1, kind: 'weight' },
  { key: 'ic', label: 'IC（近30日）', num: 1, kind: 'ic' },
];

const LEVEL_MAX = { lite: 0, std: 1, pro: 2 };

createApp({
  setup() {
    const theme = ref(localStorage.getItem('fh_theme') || (matchMedia('(prefers-color-scheme: dark)').matches ? 'dark' : 'light'));
    const clock = ref('');
    const markets = [
      { id: 'A股', label: 'A股' }, { id: '美股', label: '美股' },
      { id: 'gold', label: '贵金属' }, { id: 'futures', label: '期货' },
    ];
    const market = ref('A股');
    const scopes = {
      'A股': [ { id: 'all', label: '全部' }, { id: 'emwatch', label: '东财自选' },
               { id: 'limit_up', label: '今日涨停板' }, { id: 'dividend', label: '红利股' },
               { id: 'hot_sector', label: '热门板块' }, { id: 'recommend', label: '明日推荐' },
               { id: 'sector_bubbles', label: '板块气泡' } ],
      '美股': [ { id: 'all', label: '全部' }, { id: 'uswatch', label: '自选' } ],
      'futures': [ { id: 'all', label: '全部' } ],
    };
    // 侧栏导航：完整复刻原 finacal 分组结构。muted=未接入模块，明确标注不编造。
    const sideNav = reactive([
      { id: 'quote', label: '行情', icon: 'chart', open: true, items: [
        { id: 'overview', label: '概览' }, { id: 'A股', label: 'A股' }, { id: '美股', label: '美股' },
        { id: 'gold', label: '贵金属' }, { id: 'futures', label: '期货' },
        { id: 'news', label: '资讯', muted: true }, { id: 'data', label: '数据', muted: true },
      ]},
      { id: 'account', label: '账号', icon: 'user', open: false, items: [
        { id: 'account', label: '账户总览' },
      ]},
      { id: 'qmt', label: 'QMT', icon: 'terminal', open: false, items: [
        { id: 'qmtsim', label: 'QMT模拟' }, { id: 'qmtquote', label: 'QMT行情' },
      ]},
      { id: 'em', label: '东财', icon: 'em', open: false, items: [
        { id: 'emsim', label: '东财仿真' }, { id: 'emwatch', label: '东财自选' },
        { id: 'empos', label: '东财持仓' }, { id: 'emprofit', label: '东财收益' },
      ]},
      { id: 'fx', label: '星财富', icon: 'star', open: false, items: [
        { id: 'fxpos', label: '星财富持仓' }, { id: 'fxwatch', label: '星财富自选' },
        { id: 'fxsim', label: '星财富仿真' }, { id: 'fxprofit', label: '星财富收益' },
      ]},
      { id: 'strategy', label: '策略', icon: 'strategy', open: false, items: [
        { id: 'predictor', label: '涨停预测' }, { id: 'paper', label: '本地模拟' },
        { id: 'paperlive', label: '模拟实盘' }, { id: 'picker', label: '选股' },
        { id: 'optimize', label: '策略优化' },
      ]},
      { id: 'legacy', label: '旧功能', icon: 'tools', open: false, items: [
        { id: 'legacy', label: '旧功能', muted: true }, { id: 'ai', label: 'AI决策', muted: true },
        { id: 'center', label: '数据中心', muted: true }, { id: 'cron', label: '定时任务', muted: true },
        { id: 'quant', label: '量化面板', muted: true }, { id: 'admin', label: '管理', muted: true },
      ]},
    ]);
    const allNavItems = sideNav.flatMap(g => g.items);
    const view = ref('overview');
    const sideFold = ref(false);
    const currentNavLabel = computed(() => (allNavItems.find(n => n.id === view.value) || {}).label || '行情');

    // ===== 子 tab 面板定义（配置驱动，一套模板渲染所有账号/QMT/东财/星财富/策略页） =====
    // 字段：title/sub/api/stub(未接入说明)/source；kpis(顶部卡)；blocks(kv 对象表 / table 数组表 / groups 分组)
    // fmt 取值：num2/num3/pct/money/sign/raw/date；clsDir=按值涨红跌绿
    const PANELS = {
      account: { title: '账户总览', sub: '东财与 QMT 账户实时状态',
        api: '/api/account/realtime', source: '数据来源：finacal /api/account/realtime · 本地快照',
        blocks: [
          { title: '东财账户', kv: true, fields: [
            { k: 'em.state', t: '状态', fmt: 'raw' }, { k: 'em.today_profit', t: '今日盈亏', fmt: 'money', dir: 1 },
            { k: 'em.total_profit', t: '累计盈亏', fmt: 'money', dir: 1 }, { k: 'em.total_rate', t: '累计收益率', fmt: 'pct', dir: 1 },
            { k: 'em.month_profit', t: '本月盈亏', fmt: 'money', dir: 1 }, { k: 'em.snap_date', t: '快照日期', fmt: 'raw' },
            { k: 'em.source', t: '数据', fmt: 'raw' }, { k: 'em.msg', t: '说明', fmt: 'raw' },
          ]},
          { title: 'QMT 账户', kv: true, fields: [
            { k: 'qmt.state', t: '状态', fmt: 'raw' }, { k: 'qmt.account_id', t: '账号', fmt: 'raw' },
            { k: 'qmt.msg', t: '说明', fmt: 'raw' },
          ]},
        ]},
      qmtsim: { title: 'QMT 模拟', sub: '本地 miniQMT 模拟交易账户 · 收益文件与成交（依赖 QMT 网关）',
        api: '/api/qmt/profit/api/status',
        source: '数据来源：QMT 本地收益文件 qmt_daily/ · 网关未启动或未登录时为空',
        alert: d => (d.files ? '' : 'QMT 收益文件一个都没有 —— 说明 miniQMT 从未成功登录并跑过交易日。'
          + '先启动 QMT 网关（scripts/start_gw.py）并在客户端完成极简模式登录，收盘后才会生成当日收益文件。'),
        kpis: [
          { t: '收益文件数', k: 'files', fmt: 'raw' }, { t: '起始日期', k: 'first', fmt: 'raw' },
          { t: '最新日期', k: 'last', fmt: 'raw' }, { t: '转账记录', k: 'transfers', fmt: 'raw' },
        ],
        blocks: [{ title: '收益文件状态', kv: true, fields: [
          { k: 'files', t: '文件数', fmt: 'raw' }, { k: 'first', t: '起始日期', fmt: 'raw' },
          { k: 'last', t: '最新日期', fmt: 'raw' }, { k: 'bytes', t: '字节数', fmt: 'raw' },
          { k: 'transfers', t: '转账记录', fmt: 'raw' }, { k: 'partial', t: '当日部分写入', fmt: 'bool' },
          { k: 'stale', t: '数据滞后', fmt: 'bool' }, { k: 'today_file', t: '今日文件已生成', fmt: 'bool' },
          { k: 'dir', t: '目录', fmt: 'raw' },
        ]}]},
      qmtquote: { title: 'QMT 行情', sub: 'QMT 账户与行情网关（依赖本地 miniQMT / xtquant）',
        api: '/api/qmt/status',
        source: '数据来源：QMT 网关 · 网关未启动时账户/持仓接口不可用',
        alert: d => (d.connected ? '' : (d.last_error || '网关未启动，请先运行 scripts/start_gw.py 启动网关')),
        kpis: [
          { t: '网关状态', k: 'connected', fmt: 'yn' },
          { t: '网关进程', k: 'gateway_started', fmt: 'yn' },
        ],
        blocks: [{ title: '网关状态', kv: true, fields: [
          { k: 'connected', t: '已连上网关', fmt: 'bool' },
          { k: 'gateway_started', t: '网关进程已起', fmt: 'bool' },
          { k: 'last_error', t: '最近错误', fmt: 'raw' },
        ]}]},
      emsim: { title: '东财仿真', sub: '东财掘金仿真盘（emt_gateway 本地网关）',
        api: '/api/emt/status',
        source: '数据来源：东财掘金仿真网关 emt_gateway · 网关未启动时账户/持仓接口 503',
        alert: d => (d.connected ? '' : (d.hint || d.last_error || '仿真网关未启动')),
        kpis: [
          { t: '网关状态', k: 'connected', fmt: 'yn' },
          { t: '网关进程', k: 'gateway_started', fmt: 'yn' },
        ],
        blocks: [{ title: '网关状态', kv: true, fields: [
          { k: 'connected', t: '已连上网关', fmt: 'bool' },
          { k: 'gateway_started', t: '网关进程已起', fmt: 'bool' },
          { k: 'last_error', t: '最近错误', fmt: 'raw' },
          { k: 'hint', t: '启动方式', fmt: 'raw' },
        ]}]},
      emwatch: { title: '东财自选', sub: '东财自选分组与成分（本地客户端配置文件）',
        api: '/api/em/watchlist', source: '数据来源：东财客户端配置 · 本地缓存快照',
        kpis: [
          { t: '分组数', k: 'group_count', fmt: 'raw' }, { t: '自选总数', k: 'stock_total', fmt: 'raw' },
        ],
        blocks: [{ title: '自选分组', path: 'groups', groups: true }]},
      empos: { title: '东财持仓', sub: '东财持仓（客户端读屏 OCR 快照）',
        api: '/api/em/positions', source: '数据来源：东财客户端读屏 OCR · 价格为实时叠加',
        kpis: [
          { t: '持仓只数', k: 'live_count', fmt: 'raw' }, { t: '抓取时间', k: 'grabbed_at', fmt: 'raw' },
          { t: '备注', k: 'note', fmt: 'raw' },
        ],
        blocks: [{ title: '持仓明细', path: 'positions', table: true, cols: [
          { k: 'name', t: '名称' }, { k: 'code', t: '代码' }, { k: 'cost', t: '成本', fmt: 'num3' },
          { k: 'price', t: '现价', fmt: 'num3' }, { k: 'pct', t: '涨跌幅', fmt: 'pct', dir: 1 },
          { k: 'mkt_value', t: '市值', fmt: 'money' }, { k: 'pnl', t: '盈亏', fmt: 'money', dir: 1 },
        ]}]},
      emprofit: { title: '东财收益', sub: '东财账户收益统计（本地缓存）',
        api: '/api/em/profit/api/stats', source: '数据来源：东财收益本地库 · 缓存可能滞后',
        kpis: [
          { t: '统计日期', k: 'date', fmt: 'raw' },
        ],
        blocks: [
          { title: '资产', kv: true, fields: [
            { k: 'asset.asset', t: '总资产', fmt: 'money' }, { k: 'asset.profit', t: '累计盈亏', fmt: 'money', dir: 1 },
            { k: 'asset.net_transfer', t: '净转入', fmt: 'money' }, { k: 'asset.otc_asset', t: '理财资产', fmt: 'money' },
          ]},
          { title: '持仓统计', kv: true, fields: [
            { k: 'position.profit', t: '持仓盈亏', fmt: 'money', dir: 1 }, { k: 'position.win_rate', t: '胜率', fmt: 'pct' },
            { k: 'position.trades_num', t: '交易次数', fmt: 'raw' }, { k: 'position.avg_hold_days', t: '平均持有天数', fmt: 'num2' },
            { k: 'position.gain_num', t: '盈利次数', fmt: 'raw' }, { k: 'position.loss_profit', t: '亏损额', fmt: 'money', dir: 1 },
          ]},
          { title: '排名', kv: true, fields: [
            { k: 'rank.defeat_rate', t: '击败比例', fmt: 'pct' }, { k: 'rank.gain_rate', t: '收益率', fmt: 'pct', dir: 1 },
          ]},
        ]},
      fxpos: { title: '星财富持仓', sub: '星财富证券账户持仓（只读接入）',
        api: '/api/fx/holdings', source: '数据来源：星财富开放接口（只读）· 缓存快照',
        kpis: [
          { t: '持仓市值', k: 'sum.mktValue', fmt: 'money' }, { t: '累计盈亏', k: 'sum.pnl', fmt: 'money', dir: 1 },
          { t: '当日盈亏', k: 'sum.dayPnl', fmt: 'money', dir: 1 },
        ],
        blocks: [{ title: '持仓明细', path: 'holdings', table: true, cols: [
          { k: 'name', t: '名称' }, { k: 'code', t: '代码' }, { k: 'qty', t: '数量', fmt: 'raw' },
          { k: 'price', t: '现价', fmt: 'num3' }, { k: 'avgCost', t: '成本', fmt: 'num3' },
          { k: 'pnlPct', t: '盈亏%', fmt: 'pct', dir: 1 }, { k: 'dayPct', t: '当日%', fmt: 'pct', dir: 1 },
          { k: 'mktValue', t: '市值', fmt: 'money' }, { k: 'currency', t: '币种' },
        ]}]},
      fxwatch: { title: '星财富自选', sub: '星财富行情自选列表（只读接入）',
        api: '/api/fx/quotes', source: '数据来源：星财富开放接口（只读）· 缓存快照',
        blocks: [{ title: '行情', path: 'quotes', table: true, cols: [
          { k: 'name', t: '名称' }, { k: 'code', t: '代码' }, { k: 'price', t: '现价', fmt: 'num3' },
          { k: 'chgPct', t: '涨跌幅', fmt: 'pct', dir: 1 }, { k: 'chgVal', t: '涨跌额', fmt: 'num3', dir: 1 },
          { k: 'open', t: '开盘', fmt: 'num3' }, { k: 'high', t: '最高', fmt: 'num3' }, { k: 'low', t: '最低', fmt: 'num3' },
          { k: 'currency', t: '币种' },
        ]}]},
      fxsim: { title: '星财富仿真', sub: '星财富仿真 / 实盘子账户列表',
        api: '/api/fx/sim', source: '数据来源：星财富开放接口（只读）',
        blocks: [
          { title: '仿真账户', path: 'sim', table: true, cols: [
            { k: 'name', t: '名称' }, { k: 'subAccountId', t: '子账户' }, { k: 'openDate', t: '开户日' }, { k: 'status', t: '状态', fmt: 'raw' },
          ]},
          { title: '实盘账户', path: 'real', table: true, cols: [
            { k: 'name', t: '名称' }, { k: 'subAccountId', t: '子账户' }, { k: 'openDate', t: '开户日' }, { k: 'status', t: '状态', fmt: 'raw' },
          ]},
        ]},
      fxprofit: { title: '星财富收益', sub: '星财富账户资产概览与持仓汇总',
        api: '/api/fx/summary', source: '数据来源：星财富开放接口（只读）',
        kpis: [
          { t: '账户', k: 'assets.accountName', fmt: 'raw' }, { t: '币种', k: 'assets.currency', fmt: 'raw' },
          { t: '可用资金', k: 'assets.purchasingPower', fmt: 'money' },
        ],
        blocks: [
          { title: '资金', kv: true, fields: [
            { k: 'assets.ledger', t: '账面资产', fmt: 'money' }, { k: 'assets.settled', t: '已结算', fmt: 'money' },
            { k: 'assets.frozen', t: '冻结', fmt: 'money' }, { k: 'assets.cashPower', t: '现金购买力', fmt: 'money' },
          ]},
          { title: '持仓汇总', kv: true, fields: [
            { k: 'holdings.sum.mktValue', t: '持仓市值', fmt: 'money' }, { k: 'holdings.sum.pnl', t: '盈亏', fmt: 'money', dir: 1 },
            { k: 'holdings.sum.dayPnl', t: '当日盈亏', fmt: 'money', dir: 1 }, { k: 'holdings.total', t: '持仓数', fmt: 'raw' },
          ]},
        ]},
      predictor: { title: '涨停预测', sub: '涨停板预测 · 当日候选与历史命中率',
        api: '/api/predict/limit_up/today', source: '数据来源：本地涨停预测模型 · 每日盘前生成',
        kpis: [
          { t: '预测日', k: 'predict_date', fmt: 'raw' }, { t: '候选数', k: 'n_buyable', fmt: 'raw' },
          { t: '高置信', k: 'n_high_confidence', fmt: 'raw' }, { t: '策略', k: 'strategy', fmt: 'raw' },
        ],
        blocks: [{ title: '预测明细', path: 'predictions', table: true, cols: [
          { k: 'name', t: '名称' }, { k: 'symbol', t: '代码' }, { k: 'close', t: '收盘', fmt: 'num2' },
          { k: 'hc_prob', t: '高置信概率', fmt: 'pct' }, { k: 'consec_boards', t: '连板', fmt: 'raw' },
          { k: 'high_confidence', t: '高置信', fmt: 'raw' },
        ]}]},
      paper: { title: '本地模拟', sub: '涨停预测策略回测统计',
        api: '/api/predict/limit_up/stats', source: '数据来源：本地预测模型历史回测',
        blocks: [
          { title: '总体命中', kv: true, fields: [
            { k: 'overall.n_days', t: '回测天数', fmt: 'raw' }, { k: 'overall.total_predicted', t: '预测总数', fmt: 'raw' },
            { k: 'overall.overall_hit_rate', t: '命中率', fmt: 'pct' },
          ]},
          { title: '可交易命中', kv: true, fields: [
            { k: 'trade_overall.total_tradable', t: '可交易数', fmt: 'raw' }, { k: 'trade_overall.tradeable_hit_rate', t: '命中率', fmt: 'pct' },
            { k: 'hc_overall.total_hc', t: '高置信数', fmt: 'raw' }, { k: 'hc_overall.hc_hit_rate', t: '高置信命中率', fmt: 'pct' },
          ]},
          { title: '近年趋势', path: 'trend', table: true, cols: [
            { k: 'date', t: '日期' }, { k: 'n_pred', t: '预测', fmt: 'raw' }, { k: 'hit_rate', t: '命中率', fmt: 'pct' },
            { k: 'n_tradable', t: '可交易', fmt: 'raw' }, { k: 'tradeable_hit_rate', t: '可交易命中', fmt: 'pct' },
          ]},
        ]},
      paperlive: { title: '模拟实盘', sub: '本地模拟盘账户 · 持仓与交易',
        api: '/api/paper/summary', source: '数据来源：本地模拟盘引擎',
        kpis: [
          { t: '总资产', k: 'account.total_value', fmt: 'money' }, { t: '收益率', k: 'account.return_pct', fmt: 'pct', dir: 1 },
          { t: '持仓数', k: 'account.n_positions', fmt: 'raw' },
        ],
        blocks: [
          { title: '交易统计', kv: true, fields: [
            { k: 'stats.n_trades', t: '交易次数', fmt: 'raw' }, { k: 'stats.win_rate', t: '胜率', fmt: 'pct' },
            { k: 'stats.realized_pnl', t: '已实现盈亏', fmt: 'money', dir: 1 }, { k: 'stats.max_drawdown', t: '最大回撤', fmt: 'pct' },
          ]},
          { title: '持仓', path: 'positions', table: true, cols: [
            { k: 'name', t: '名称' }, { k: 'symbol', t: '代码' }, { k: 'qty', t: '数量', fmt: 'raw' },
            { k: 'avg_cost', t: '成本', fmt: 'num3' }, { k: 'current_price', t: '现价', fmt: 'num3' },
            { k: 'pnl_pct', t: '盈亏%', fmt: 'pct', dir: 1 }, { k: 'market_value', t: '市值', fmt: 'money' },
          ]},
        ]},
      picker: { title: '选股', sub: '选股策略与历史回测运行',
        api: '/api/picker/runs', source: '数据来源：本地选股引擎',
        blocks: [{ title: '历史运行', path: '', table: true, cols: [
          { k: 'strategy_name', t: '策略' }, { k: 'start_date', t: '起始' }, { k: 'end_date', t: '结束' },
          { k: 'return_pct', t: '收益率', fmt: 'pct', dir: 1 }, { k: 'sharpe', t: '夏普', fmt: 'num2' },
          { k: 'max_drawdown', t: '最大回撤', fmt: 'pct' }, { k: 'win_rate', t: '胜率', fmt: 'pct' },
          { k: 'run_at', t: '运行时间' },
        ]}]},
      optimize: { title: '策略优化', sub: '多策略命中率对比',
        api: '/api/predict/limit_up/strategy_compare', source: '数据来源：本地预测模型多策略回测',
        blocks: [{ title: '策略列表', path: 'strategies', table: true, cols: [{ k: '', t: '策略ID' }]}]},
      legacy: { title: '旧功能', sub: '旧版功能模块', stub: '旧功能（持仓/自选/策略/回测/模拟）已在原 finacal 中下线，本页不再复刻。' },
      ai: { title: 'AI决策', sub: 'AI 决策模块', stub: 'AI 决策属于原 finacal 独立模块，需要 LLM 与本地数据联动，未在本复刻版接入。' },
      center: { title: '数据中心', sub: '数据中心', stub: '数据中心属于原 finacal 独立模块，本复刻版未接入。' },
      cron: { title: '定时任务', sub: '定时任务', stub: '定时任务由工作台调度器管理，本复刻版未接入。' },
      quant: { title: '量化面板', sub: '量化面板', stub: '量化面板属于原 finacal 独立模块，本复刻版未接入。' },
      admin: { title: '管理', sub: '管理', stub: '账户与系统管理属于原 finacal 独立模块，本复刻版未接入。' },
    };
    const panelDef = computed(() => PANELS[view.value] || { title: currentNavLabel.value, sub: '', blocks: [] });
    const panelData = ref(null);
    const panelLoading = ref(false);
    // ===== 资讯页 / 数据页 =====
    const newsRegion = ref('all');
    const newsFeed = ref([]);
    const newsFlash = ref([]);
    const newsLoading = ref(false);
    const NEWS_REGIONS = [{ id: 'all', label: '全部' }, { id: 'cn', label: '国内' }, { id: 'intl', label: '国际' }];
    const board = ref(null);        // /api/news/finance 财经数据板
    const dataSources = ref([]);    // /api/data_sources 数据源状态
    const boardLoading = ref(false);
    // 资讯卡片：来源标签配色 + 渲染
    function newsSrcClass(name) {
      if (/同花顺/.test(name)) return 'src-ths';
      if (/东方财富|东财/.test(name)) return 'src-em';
      if (/CNBC/i.test(name)) return 'src-cnbc';
      if (/MarketWatch|MW/i.test(name)) return 'src-mw';
      return 'src-other';
    }
    function plainText(s) { return String(s || '').replace(/<[^>]+>/g, '').replace(/\s+/g, ' ').trim(); }
    async function loadNewsFeed() {
      newsLoading.value = true; error.value = '';
      try {
        // 接口 region 取值是 cn / intl（不是中文）
        const q = newsRegion.value === 'all' ? '' : ('?region=' + newsRegion.value);
        const feed = await api('/api/news/feed' + (q ? q + '&size=40' : '?size=40'));
        newsFeed.value = Array.isArray(feed) ? feed : (feed.items || []);
      } catch (e) { error.value = '资讯加载失败：' + e.message; newsFeed.value = []; }
      finally { newsLoading.value = false; }
      // 快讯单独拉，失败不影响主列表
      try { const fl = await api('/api/news/flash'); newsFlash.value = Array.isArray(fl) ? fl : (fl.items || []); }
      catch (e) { newsFlash.value = []; }
    }
    function switchNewsRegion(id) { newsRegion.value = id; loadNewsFeed(); }
    async function loadDataBoard() {
      boardLoading.value = true; error.value = '';
      const [fin, ds] = await Promise.all([
        api('/api/news/finance').catch(() => null),
        api('/api/data_sources').catch(() => null),
      ]);
      board.value = fin || null;
      dataSources.value = Array.isArray(ds) ? ds : (ds && ds.items) || [];
      boardLoading.value = false;
    }
    // 数据板分组（指数）
    const boardGroups = computed(() => {
      const mk = (board.value && board.value.markets) || {};
      const cn = mk.cn || [], ov = mk.overseas || [];
      return [
        { id: 'cn', label: 'A股', items: cn },
        { id: 'hk', label: '港股', items: ov.filter(x => x.region === 'hk') },
        { id: 'us', label: '美股', items: ov.filter(x => x.region === 'us') },
      ];
    });
    const panelAlertText = computed(() => {
      if (!panelDef.value.alert || !panelData.value) return '';
      return panelDef.value.alert(panelData.value);
    });
    const scope = ref('all');
    const indexGroups = ref([]);          // 上半：A股 / 港股 / 美股 三组指数卡片
    const depthMarkets = [
      { id: 'cn', label: 'A股', sub: '沪深两市 · 不含北交所' },
      { id: 'hk', label: '港股', sub: '恒生 / 恒生科技 / 国企' },
      { id: 'us', label: '美股', sub: '道指 / 纳指 / 标普' },
    ];
    const depth = reactive({ cn: {}, hk: {}, us: {} });
    const snapshotAt = ref('');
    const idxDetail = reactive({ open: false, name: '', date: '', price: 0, change_pct: 0, amount: 0, volume: 0, series: [], rangePct: 0 });
    const emPositions = ref([]);
    const portfolioCols = ref([]);
    const portfolioNote = ref('');
    const indices = ref([]);
    const rows = ref([]);
    // ---------- A股 四个整页 scope 状态 ----------
    const limitUp = ref([]);
    const luFetchedAt = ref('');
    const hotSectors = ref([]);
    const hsOpen = ref('');            // 展开成分股的板块代码（手风琴，一次只开一个）
    const hsCons = ref([]);
    const hsConsLoading = ref(false);
    const divData = ref(null);         // /api/em/dividend 整包（rows/bands/params/count）
    const divBand = ref('all');        // 股息率档位筛选：all / ge5 / ge4 / ge3 / lt3
    const recView = ref('today');      // today / eval / factors
    const recData = reactive({ today: null, eval: null, factors: null });
    // 每个面板自己的排序状态（原版这些页都有表头排序，默认值也不同）
    const featSort = reactive({
      lu: { k: 'fbt', dir: 1 },        // 涨停：封板时间升序（越早封越强）
      hs: { k: 'change_pct', dir: -1 },// 板块：涨幅降序
      div: { k: 'score', dir: -1 },    // 红利：评分降序
      rec: { k: 'rank', dir: 1 },      // 推荐：排名升序
    });
    function featSortBy(panel, k) {
      const s = featSort[panel];
      if (!s) return;
      if (s.k === k) s.dir = -s.dir; else { s.k = k; s.dir = 1; }
    }

    // ---------- A股 顶部指数条（工作台卡片样式）----------
    const idxStrip = ref([]);          // /api/indices 的 4 个指数
    const mktAmount = ref(null);       // 两市成交额（亿），来自 overview depth 的 breadth.amount
    // ---------- A股 表格补字段：行业/类型/性质（/api/quotes/sectors）+ 近7日（/api/quotes/range）----------
    const sectorsMap = reactive({});   // code -> {board, ftype, ind, ind_full}
    const range7 = reactive({});       // code -> 近7日涨幅
    // ---------- 表头菜单：页内筛选 + 板块服务端筛选 ----------
    const thMenu = reactive({ open: false, col: null, x: 0, y: 0, values: [] });
    const colFilters = reactive({});   // colKey -> [允许的显示文本]
    const srvBoard = ref('all');       // 板块服务端筛选 sh/sz/cyb/kcb/bj
    // ══════════ 星财富四页（复刻原 finacal fx_views.js：持仓 / 自选 / 仿真 / 收益）══════════
    // 数据源：/api/fx/holdings（13 列原样）· /api/fx/quotes（官方行情）·
    //        /api/fx/sim + /api/fx/assets?sub= + /api/fx/holdings?sub=（模拟子账户）·
    //        /api/fx/summary（资金汇总 + 持仓 + 折 HKD 总额）
    // 频率：进页面拉一次 + 手动刷新；券商硬限 90 次/分，5 秒内不重复强制刷新。
    const fxPos = ref(null);        const fxPosLoading = ref(false);   const fxPosOpen = ref('');
    const fxWatch = ref(null);      const fxWatchLoading = ref(false);  const fxWatchInput = ref('');
    const fxWatchHint = ref('');
    const fxSim = ref(null);        const fxSimLoading = ref(false);
    const fxSimDetail = reactive({});
    const fxProfit = ref(null);     const fxProfitLoading = ref(false);
    let fxGuardAt = 0;

    const FX_MKT_TXT = { hk: 'HK', us: 'US', mf: '基金', cn: 'CN' };
    /** 星财富报价小数位：<10 给 4 位（货币基金净值），其余 2 位 */
    const fxDp = p => (Number(p) < 10 ? 4 : 2);
    /** 千分位；给 dp 就固定小数位，缺值一律 — */
    function fxNum(v, dp) {
      if (v == null || v === '' || Number.isNaN(Number(v))) return '—';
      const n = Number(v);
      const d = dp == null ? 2 : dp;
      return n.toLocaleString('zh-CN', { minimumFractionDigits: d, maximumFractionDigits: d });
    }
    /** 成交量/成交额这类大数：≥1亿给「亿」、≥1万给「万」（原版 fmtBig 同口径） */
    function fxBig(v) {
      if (v == null || v === '') return '—';
      const n = Number(v);
      if (!isFinite(n)) return '—';
      if (Math.abs(n) >= 1e8) return (n / 1e8).toFixed(2) + '亿';
      if (Math.abs(n) >= 1e4) return (n / 1e4).toFixed(2) + '万';
      return n.toFixed(0);
    }
    function fxSgn(v, dp) {
      if (v == null || Number.isNaN(Number(v))) return '—';
      return (Number(v) > 0 ? '+' : '') + fxNum(v, dp);
    }
    /** 金额列的单位后缀：单币种标出来，混币种标「原币」（与原版 curBadge 同口径） */
    function fxCurBadge(rows) {
      const set = new Set((rows || []).map(r => String(r.currency || '').toUpperCase()).filter(Boolean));
      if (!set.size) return '';
      if (set.size === 1) return ' (' + [...set][0] + ')';
      return ' (原币)';
    }
    /** 该标的能不能看 K 线：美股裸代码能；A股 6 位能；港股/货币基金取不到 → 空串 */
    function fxKlineSym(r) {
      const mkt = String(r.mkt || '').toLowerCase();
      const sc = String(r.stockCode || '').trim().toUpperCase();
      if (!sc) return '';
      if (mkt === 'us') return sc;
      if (/^\d{6}$/.test(sc) && /^[603]/.test(sc)) return sc;
      return '';
    }
    function fxNoKlineWhy(r) {
      const mkt = String(r.mkt || '').toLowerCase();
      if (mkt === 'mf') return '货币/债券基金按净值计价，没有日 K 线';
      if (mkt === 'hk') return '港股 K 线暂未接入（get_kline 不支持 hk 前缀）';
      return '该标的没有可用的 K 线数据';
    }
    /** 单只持仓的下钻明细：全部按数量×价推算，推算不出的写 null（模板显示 —） */
    function fxPosDetail(r, sum, multiCur) {
      const qty = typeof r.qty === 'number' ? r.qty : null;
      const avail = typeof r.avail === 'number' ? r.avail : null;
      const cost = typeof r.avgCost === 'number' ? r.avgCost : null;
      const price = typeof r.price === 'number' ? r.price : null;
      const close = typeof r.closePrice === 'number' ? r.closePrice : null;
      const costMv = (qty != null && cost != null) ? qty * cost : null;
      // 最新市值优先用券商返回值（可能带估值/汇率口径），数量×现价只作对照
      const nowMv = typeof r.mktValue === 'number' ? r.mktValue
        : ((qty != null && price != null) ? qty * price : null);
      const nowMvCalc = (qty != null && price != null) ? qty * price : null;
      return {
        costMv, nowMv, nowMvCalc,
        unitDiff: (price != null && cost != null) ? price - cost : null,
        floatCal: (nowMv != null && costMv != null) ? nowMv - costMv : null,
        dayCal: (price != null && close != null && qty != null) ? (price - close) * qty : null,
        share: (!multiCur && nowMv != null && (sum || {}).mktValue) ? (nowMv / sum.mktValue) * 100 : null,
        availPct: (avail != null && qty) ? (avail / qty) * 100 : null,
        dp: fxDp(price),
      };
    }

    const fxPosMulti = computed(() => {
      const set = new Set((((fxPos.value || {}).holdings) || [])
        .map(r => String(r.currency || '').toUpperCase()).filter(Boolean));
      return set.size > 1;
    });
    const fxPosSum = computed(() => ((fxPos.value || {}).sum) || {});
    /** 下钻底部的口径说明：只在真的对不上时出，不无脑堆提示 */
    function fxPosNotes(r) {
      const d = fxPosDetail(r, fxPosSum.value, fxPosMulti.value);
      const out = [];
      if (fxPosMulti.value) {
        out.push('该账户多币种持仓：市值/盈亏是各币种原币直接相加、未折算汇率，所以「占持仓市值」不给数字。');
      }
      if (d.floatCal != null && typeof r.pnl === 'number') {
        const gap = Math.abs(d.floatCal - r.pnl);
        if (gap > Math.max(1, Math.abs(r.pnl) * 0.01)) {
          out.push(`券商浮动盈亏 ${fxSgn(r.pnl)}，按「最新市值 − 成本市值」推算 ${fxSgn(d.floatCal)}（差 ${fxNum(gap)}）；券商口径可能含费用/汇率，以其为准。`);
        }
      }
      if (d.nowMvCalc != null && d.nowMv != null
          && Math.abs(d.nowMvCalc - d.nowMv) > Math.max(0.01, Math.abs(d.nowMv) * 0.002)) {
        out.push(`券商最新市值 ${fxNum(d.nowMv)}，按「数量 × 现价」为 ${fxNum(d.nowMvCalc)}（差 ${fxNum(d.nowMv - d.nowMvCalc)}），市值列以券商为准。`);
      }
      if (r.closePrice == null) out.push('券商未给昨收价，当日盈亏 / 当日% 算不出来。');
      if (!fxKlineSym(r)) out.push(`${fxNoKlineWhy(r)}，因此不提供「看 K 线」。`);
      return out;
    }

    async function loadFxPos(force) {
      if (force && Date.now() - fxGuardAt < 5000) return;
      if (force) fxGuardAt = Date.now();
      fxPosLoading.value = true; error.value = '';
      try {
        fxPos.value = await api('/api/fx/holdings' + (force ? '?force=1' : '')) || null;
      } catch (e) { fxPos.value = null; error.value = '星财富持仓加载失败：' + e.message; }
      finally { fxPosLoading.value = false; }
    }
    function toggleFxPos(code) { fxPosOpen.value = fxPosOpen.value === code ? '' : code; }

    async function loadFxWatch(force) {
      if (force && Date.now() - fxGuardAt < 5000) return;
      if (force) fxGuardAt = Date.now();
      fxWatchLoading.value = true; error.value = '';
      try {
        fxWatch.value = await api('/api/fx/quotes' + (force ? '?force=1' : '')) || null;
      } catch (e) { fxWatch.value = null; error.value = '星财富行情加载失败：' + e.message; }
      finally { fxWatchLoading.value = false; }
    }
    /** "HK.00700" / "00700.HK" → hk00700（与原版 normCode 同口径） */
    function normFxCode(raw) {
      const t = String(raw || '').trim().replace(/\s+/g, '');
      if (!t) return '';
      const m = t.match(/^([A-Za-z]{2})[.\-_]?([A-Za-z0-9]+)$/);
      if (m) return m[1].toLowerCase() + m[2].toUpperCase();
      return t;
    }
    async function fxPost(path, body) {
      return api(path, {
        method: 'POST', headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify(body || {}),
      });
    }
    async function addFxWatch() {
      const code = normFxCode(fxWatchInput.value);
      if (!code) { fxWatchHint.value = '请输入代码，如 hk00700 / usAAPL'; return; }
      if (!/^(hk|us|sh|sz)\w+$/i.test(code)) {
        fxWatchHint.value = `「${String(fxWatchInput.value).trim()}」格式不对：应为 市场代码 + 标的，如 hk00700、usAAPL`;
        return;
      }
      fxWatchHint.value = '添加中…';
      try {
        const r = await fxPost('/api/fx/watchlist/add', { code });
        if (r && r.ok === false) { fxWatchHint.value = r.error || '添加失败'; return; }
        fxWatchInput.value = '';
        fxWatchHint.value = (r && r.already) ? `${code} 已在自选里` : `已添加 ${code}`;
        await loadFxWatch(false);
      } catch (e) { fxWatchHint.value = '添加失败：' + e.message; }
    }
    async function delFxWatch(code) {
      if (!code) return;
      fxWatchHint.value = '移除中…';
      try {
        const r = await fxPost('/api/fx/watchlist/remove', { code });
        if (r && r.ok === false) { fxWatchHint.value = r.error || '删除失败'; return; }
        fxWatchHint.value = `已移除 ${code}`;
        await loadFxWatch(false);
      } catch (e) { fxWatchHint.value = '删除失败：' + e.message; }
    }

    /** 模拟子账户的某一块（assets / holdings）——模板里少写两层括号 */
    function fxSimPart(sub, key) {
      const box = fxSimDetail[sub && sub.subAccountId] || {};
      return box[key] || null;
    }
    async function loadFxSim(force) {
      if (force && Date.now() - fxGuardAt < 5000) return;
      if (force) fxGuardAt = Date.now();
      fxSimLoading.value = true; error.value = '';
      try {
        const d = await api('/api/fx/sim' + (force ? '?force=1' : ''));
        fxSim.value = d || null;
        Object.keys(fxSimDetail).forEach(k => { delete fxSimDetail[k]; });
        // 每个模拟子账户两个请求（资金缓存 120s / 持仓 60s），串行避免打爆限流
        for (const sub of ((d && d.sim) || [])) {
          const sid = sub.subAccountId;
          const [a, h] = await Promise.all([
            api('/api/fx/assets?sub=' + encodeURIComponent(sid)).catch(() => null),
            api('/api/fx/holdings?sub=' + encodeURIComponent(sid)).catch(() => null),
          ]);
          fxSimDetail[sid] = { assets: a, holdings: h };
        }
      } catch (e) { fxSim.value = null; error.value = '星财富仿真加载失败：' + e.message; }
      finally { fxSimLoading.value = false; }
    }
    async function createFxSim() {
      const have = ((fxSim.value && fxSim.value.sim) || []).length;
      const tip = `新建一个券商侧的「模拟」子账户？${have ? `\n\n你已有 ${have} 个模拟子账户，再建会多出一个。` : ''}`
        + '\n\n· 只影响模拟盘，不动真实资金\n· id 会记进本地配置\n· 本工作台不下单，建了只用于观测';
      if (!window.confirm(tip)) return;
      fxSimLoading.value = true;
      try {
        const r = await fxPost('/api/fx/sim/create', {});
        if (r && r.ok === false) { error.value = r.error || '创建模拟子账户失败'; return; }
        await loadFxSim(true);
      } catch (e) { error.value = '创建模拟子账户失败：' + e.message; }
      finally { fxSimLoading.value = false; }
    }

    async function loadFxProfit(force) {
      if (force && Date.now() - fxGuardAt < 5000) return;
      if (force) fxGuardAt = Date.now();
      fxProfitLoading.value = true; error.value = '';
      try {
        fxProfit.value = await api('/api/fx/summary' + (force ? '?force=1' : '')) || null;
      } catch (e) { fxProfit.value = null; error.value = '星财富收益加载失败：' + e.message; }
      finally { fxProfitLoading.value = false; }
    }
    /** 贡献占比：分母为 0（当日盈亏恰好打平）时不给百分比，避免 Infinity */
    function fxShareOf(v) {
      const c = fxProfitCalc.value;
      const day = c && c.dayHkd;
      if (v == null || !c || !c.dayOk || day == null || day === 0) return '—';
      return fxSgn(Number(v) / Number(day) * 100, 1) + '%';
    }
    /** 汇率表：只认券商资金汇总 breakdown 的 fxToHKD（唯一可信来源），离岸/在岸互兜底 */
    function fxRateMap(d) {
      const m = { HKD: 1 };
      for (const b of (((d || {}).assets || {}).breakdown || [])) {
        const c = String(b.currency || '').toUpperCase();
        const r = Number(b.fxToHKD);
        if (c && isFinite(r) && r) m[c] = r;
      }
      if (!m.CNY && m.CNH) m.CNY = m.CNH;
      if (!m.CNH && m.CNY) m.CNH = m.CNY;
      return m;
    }
    function fxToHkd(v, cur, rmap) {
      if (v === null || v === undefined) return null;
      const n = Number(v);
      if (!isFinite(n)) return null;
      const r = rmap[String(cur || 'HKD').toUpperCase()];
      return r ? n * r : null;
    }
    /** 星财富收益页的全部推算：任一票缺昨收价/缺汇率 → 该合计直接 null，不拿部分和冒充总额 */
    const fxProfitCalc = computed(() => {
      const d = fxProfit.value || {};
      const assets = d.assets || {};
      const hold = d.holdings || {};
      const total = d.total || {};
      const pnl = d.pnl || {};
      const rows = (hold.holdings || []);
      const rmap = fxRateMap(d);
      let dayHkd = 0, dayOk = rows.length > 0, missPrice = 0;
      const missRate = [];
      for (const h of rows) {
        if (h.dayPnl === null || h.dayPnl === undefined) { missPrice += 1; dayOk = false; continue; }
        const v = fxToHkd(h.dayPnl, h.currency, rmap);
        if (v === null) { const c = String(h.currency || 'HKD').toUpperCase(); if (!missRate.includes(c)) missRate.push(c); dayOk = false; continue; }
        dayHkd += v;
      }
      let floatHkd = 0, floatOk = rows.length > 0;
      for (const h of rows) {
        if (h.pnl === null || h.pnl === undefined) { floatOk = false; break; }
        const v = fxToHkd(h.pnl, h.currency, rmap);
        if (v === null) { floatOk = false; break; }
        floatHkd += v;
      }
      const mktHkd = total.mktHkd != null ? Number(total.mktHkd) : null;
      const dayPctHkd = (dayOk && mktHkd != null && (mktHkd - dayHkd)) ? (dayHkd / (mktHkd - dayHkd)) * 100 : null;
      // 贡献表：先逐票折 HKD，再按折后金额降序（排序依据与贡献占比用同一个数）
      const contrib = rows.map(r => ({ ...r, _dayHkd: fxToHkd(r.dayPnl, r.currency, rmap) }))
        .sort((a, b) => {
          if (a._dayHkd === null && b._dayHkd === null) return 0;
          if (a._dayHkd === null) return 1;
          if (b._dayHkd === null) return -1;
          return b._dayHkd - a._dayHkd;
        });
      const curRows = (assets.breakdown || []).map(b => {
        const cur = String(b.currency || '').toUpperCase();
        return { cur, ledger: b.ledger, power: b.power, rate: rmap[cur], hkd: fxToHkd(b.ledger, cur, rmap) };
      });
      const curTotalHkd = (curRows.length && curRows.every(r => r.hkd !== null))
        ? curRows.reduce((a, r) => a + r.hkd, 0) : null;
      return {
        assets, hold, total, pnl, rows, contrib, rmap, curRows, curTotalHkd,
        dayHkd: dayOk ? dayHkd : null, dayOk, dayPctHkd, missPrice, missRate,
        floatHkd: floatOk ? floatHkd : null, floatOk,
      };
    });

    // ══════════ 账号总览 / 东财四页（复刻原 finacal account + em.js）══════════
    // 数据源：/api/account/realtime（东财+QMT 实盘状态）、/api/em/watchlist（26 组自选）、
    //        /api/em/positions（客户端读屏持仓 + 实时价覆盖）、/api/em/profit/api/{stats,series,yearly}
    const acct = ref(null);          const acctStat = ref(null);
    const acctLoading = ref(false);
    const emwGroups = ref([]);       const emwKey = ref('');
    const emwLoading = ref(false);   const emwKw = ref('');
    const emPos = ref(null);         const emPosLoading = ref(false);
    const emPosOpen = ref('');       const emPosErr = ref('');
    const empStats = ref(null);      const empSeries = ref([]);
    const empGran = ref('M');        const empMode = ref('profit');
    const empView = ref('curve');    const empLoading = ref(false);
    const empNote = ref('');
    const bridgeSt = ref({ emt: null, qmt: null });

    // 时间戳规范化：东财/星财富混着「秒」和「毫秒」，>1e11 当毫秒
    function tsDate(sec) {
      if (!sec) return null;
      const n = Number(sec);
      if (!isFinite(n) || n <= 0) return null;
      return new Date(n > 1e11 ? n : n * 1000);
    }
    /** 秒/毫秒时间戳 → 「12月8日 14:30」；今天只写时分秒 */
    function tsLabel(sec) {
      const d = tsDate(sec);
      if (!d) return '—';
      const now = new Date();
      const hm = d.toLocaleTimeString('zh-CN', { hour12: false });
      const sameDay = d.getFullYear() === now.getFullYear()
        && d.getMonth() === now.getMonth() && d.getDate() === now.getDate();
      if (sameDay) return hm;
      const y = d.getFullYear() === now.getFullYear() ? '' : d.getFullYear() + '年';
      return `${y}${d.getMonth() + 1}月${d.getDate()}日 ${hm}`;
    }
    /** 距今多少天（今天 = 0） */
    function ageDays(sec) {
      const d = tsDate(sec);
      if (!d) return 0;
      return Math.max(0, Math.floor((Date.now() - d.getTime()) / 86400000));
    }
    /** '202612' → '2026年12月'；认不出就原样返回 */
    function monthTxt(m) {
      const t = String(m || '').trim();
      const mm = t.match(/^(\d{4})(\d{2})$/);
      return mm ? `${mm[1]}年${Number(mm[2])}月` : (t || '—');
    }
    function money2(v) {
      if (v == null || Number.isNaN(Number(v))) return '—';
      return Number(v).toLocaleString('zh-CN', { minimumFractionDigits: 2, maximumFractionDigits: 2 });
    }
    function signedMoney(v) {
      if (v == null || Number.isNaN(Number(v))) return '—';
      const n = Number(v);
      return (n > 0 ? '+' : '') + money2(n);
    }
    function numN(v, d) {
      if (v == null || Number.isNaN(Number(v))) return '—';
      return Number(v).toLocaleString('zh-CN', { minimumFractionDigits: d, maximumFractionDigits: d });
    }

    async function loadAccountView() {
      acctLoading.value = true; error.value = '';
      try {
        const [d, st] = await Promise.all([
          api('/api/account/realtime'),
          api('/api/em/profit/api/stats').catch(() => null),
        ]);
        acct.value = (d && d.data) || d || null;
        // 🔴 api() 已经把 {code,data} 解包成 data，这里不能再取 .data（否则永远 null → 总资产显示 —）
        acctStat.value = st || null;
        await nextTick();
        drawAcctChart();
        loadBridgeStatus();
      } catch (e) { acct.value = null; error.value = '账户数据加载失败：' + e.message; }
      finally { acctLoading.value = false; }
    }
    /** 东财 em.days 月度日序列 → 柱状图（正红负绿，零虚线） */
    function drawAcctChart() {
      const el = document.getElementById('acct-chart');
      if (!el || !window.echarts) return;
      if (!window._fhAcct || window._fhAcct.getDom() !== el) {
        if (window._fhAcct) window._fhAcct.dispose();
        window._fhAcct = echarts.init(el);
      }
      const days = ((acct.value && acct.value.em && acct.value.em.days) || []).slice();
      const cs = getComputedStyle(document.documentElement);
      const col = k => cs.getPropertyValue(k).trim();
      if (!days.length) {
        window._fhAcct.clear();
        window._fhAcct.setOption({
          title: { text: '本月暂无每日盈亏数据', left: 'center', top: 'middle',
                   textStyle: { color: col('--text3'), fontSize: 12, fontWeight: 400 } },
        });
        return;
      }
      window._fhAcct.setOption({
        animation: false,
        grid: { left: 56, right: 18, top: 18, bottom: 34 },
        tooltip: {
          trigger: 'axis', backgroundColor: 'rgba(20,24,34,.9)', borderWidth: 0,
          textStyle: { color: '#fff', fontSize: 11 },
          formatter: ps => {
            const p = ps[0]; const v = Number(p.value);
            return `${p.name}<br/>盈亏 <b>${(v > 0 ? '+' : '') + money2(v)}</b> 元`;
          },
        },
        xAxis: {
          type: 'category', data: days.map(x => String(x.date || '').slice(5)),
          axisLabel: { color: col('--text3'), fontSize: 10 },
          axisLine: { lineStyle: { color: col('--border') } }, axisTick: { show: false },
        },
        yAxis: {
          type: 'value', axisLabel: { color: col('--text3'), fontSize: 10, formatter: v => (v / 1000) + 'k' },
          splitLine: { lineStyle: { color: col('--border') } },
        },
        series: [{
          type: 'bar', barMaxWidth: 26,
          data: days.map(x => ({
            value: Number(x.profit) || 0,
            itemStyle: { color: (Number(x.profit) || 0) >= 0 ? col('--up') : col('--down'), borderRadius: 3 },
          })),
          label: {
            show: days.length <= 12, position: 'top', fontSize: 9, color: col('--text3'),
            formatter: p => { const v = Number(p.value); return (v > 0 ? '+' : '') + Math.round(v); },
          },
        }],
      });
    }
    /** 本月每日盈亏热力条：一天一格，红涨绿跌，hover 看日期与金额（原版 acct-heat 同款） */
    const emHeat = computed(() => (((acct.value || {}).em || {}).days || []).map(d => {
      const v = typeof d.profit === 'number' ? d.profit : 0;
      return { date: d.date, profit: v, cls: v > 0 ? 'win' : (v < 0 ? 'loss' : 'flat') };
    }));
    /** QMT 卡：连不上但手上有「上次已知」资产时，灰显给数并标明非实时（绝不冒充实时值） */
    const qmtView = computed(() => {
      const q = (acct.value || {}).qmt || {};
      const lk = q.last_known || null;
      return {
        ok: !!q.ok, state: q.state, msg: q.msg, accountId: q.account_id || (lk && lk.account_id) || '',
        lk,
        total: lk ? lk.total_asset : null,
        cash: lk ? lk.cash : null,
        mv: lk ? lk.market_value : null,
        floatPnl: lk ? lk.float_profit : null,
        count: lk ? lk.position_count : null,
        asofText: lk ? (lk.asof_text || tsLabel(lk.asof)) : '',
        source: lk ? lk.source_label : '',
        note: lk ? lk.note : '',
      };
    });

    async function loadEmWatch(force) {
      emwLoading.value = true; error.value = '';
      try {
        const d = await api('/api/em/watchlist');
        const data = (d && d.data) || d || {};
        emwGroups.value = data.groups || [];
        if (!emwKey.value || force === 'reset') {
          const first = emwGroups.value.find(g => (g.stocks || []).length) || emwGroups.value[0];
          emwKey.value = first ? first.key : '';
        }
      } catch (e) { emwGroups.value = []; error.value = '东财自选加载失败：' + e.message; }
      finally { emwLoading.value = false; }
    }
    async function loadEmPositionsView() {
      emPosLoading.value = true; emPosErr.value = ''; error.value = '';
      try {
        const d = await api('/api/em/positions');
        emPos.value = (d && d.data) || d || null;
        if (!emPos.value || !(emPos.value.positions || []).length) {
          emPosErr.value = '后端缓存里没有持仓行（可在原 finacal「东财持仓」页点一次「抓取持仓」）';
        }
      } catch (e) { emPos.value = null; error.value = '持仓加载失败：' + e.message; }
      finally { emPosLoading.value = false; }
    }
    function toggleEmPos(code) { emPosOpen.value = emPosOpen.value === code ? '' : code; }
    /** 单只持仓的推算明细：成本市值 / 最新市值 / 浮动盈亏 / 每股价差 / 占比 / 冻结。
        客户端读屏只给 数量/可用/成本价/最新价，其余一律按这两组数推算；缺一个就是 null（模板显示 —）。 */
    function posDetail(r) {
      const qty = typeof r.qty === 'number' ? r.qty : null;
      const avail = typeof r.avail === 'number' ? r.avail : null;
      const cost = typeof r.cost === 'number' ? r.cost : null;
      const price = typeof r.price === 'number' ? r.price : null;
      const rows = (emPos.value && emPos.value.positions) || [];
      const sumWith = f => rows.reduce((a, x) => {
        const v = f(x); return a + (typeof v === 'number' && isFinite(v) ? v : 0);
      }, 0);
      const totNow = sumWith(x => (typeof x.qty === 'number' && typeof x.price === 'number') ? x.qty * x.price : null);
      const totCost = sumWith(x => (typeof x.qty === 'number' && typeof x.cost === 'number') ? x.qty * x.cost : null);
      const costMv = (qty != null && cost != null) ? qty * cost : null;
      const nowMv = (qty != null && price != null) ? qty * price : null;
      return {
        costMv, nowMv,
        floatPnl: (costMv != null && nowMv != null) ? nowMv - costMv : null,
        unitDiff: (cost != null && price != null) ? price - cost : null,
        nowShare: (nowMv != null && totNow > 0) ? nowMv / totNow * 100 : null,
        costShare: (costMv != null && totCost > 0) ? costMv / totCost * 100 : null,
        frozen: (qty != null && avail != null) ? qty - avail : null,
        totNow,
      };
    }
    /** 分数（0.7307）→ 百分比文本。东财的 win_rate / defeat_rate 都是分数，不是百分数。 */
    /** 后端状态码 → 中文标签（ok/error/stale…） */
    function stateTxt(v) {
      if (!v) return '—';
      const m = { ok: '正常', error: '异常', stale: '数据滞后', no_gateway: '网关未连',
        connected: '已连接', disconnected: '未连接', logged_out: '未登录', offline: '离线' };
      return m[String(v)] || String(v);
    }
    function fracPct(v, d) {
      if (v == null || Number.isNaN(Number(v))) return '—';
      return (Number(v) * 100).toFixed(d == null ? 2 : d) + '%';
    }
    async function loadEmProfit() {
      empLoading.value = true; error.value = '';
      const mode = empMode.value === 'profit' ? 'profit' : empMode.value;
      try {
        const [st, se] = await Promise.all([
          api('/api/em/profit/api/stats'),
          api(`/api/em/profit/api/series?grain=${empGran.value}&mode=${mode}`),
        ]);
        empStats.value = st || null;
        const sd = se || {};   // api() 已解包，别再取 .data
        empSeries.value = sd.points || [];
        empNote.value = sd.note || '';
        await nextTick();
        drawEmpChart();
      } catch (e) { error.value = '收益数据加载失败：' + e.message; empSeries.value = []; }
      finally { empLoading.value = false; }
    }
    function switchEmpMode(m) {
      if (empMode.value === m) return;
      empMode.value = m;
      // 收益率口径只有日/周/月有意义；资产口径按粒度为「资产曲线」
      loadEmProfit();
    }
    function switchEmpGran(g) {
      if (empGran.value === g) return;
      empGran.value = g;
      loadEmProfit();
    }
    function switchEmpView(v) {
      empView.value = v;
      nextTick(() => drawEmpChart());
    }
    /** 收益图：曲线（面积）/ 柱状两种；纵轴按口径切换（元 / % / 元资产） */
    function drawEmpChart() {
      const el = document.getElementById('emp-chart');
      if (!el || !window.echarts) return;
      if (!window._fhEmp || window._fhEmp.getDom() !== el) {
        if (window._fhEmp) window._fhEmp.dispose();
        window._fhEmp = echarts.init(el);
      }
      const cs = getComputedStyle(document.documentElement);
      const col = k => cs.getPropertyValue(k).trim();
      const pts = empSeries.value || [];
      if (!pts.length) {
        window._fhEmp.clear();
        window._fhEmp.setOption({
          title: { text: '暂无收益序列（东财登录态失效时只有本地快照）', left: 'center', top: 'middle',
                   textStyle: { color: col('--text3'), fontSize: 12, fontWeight: 400 } },
        });
        return;
      }
      const gran = empGran.value;
      const xs = pts.map(p => {
        if (gran === 'W' && p.span) return String(p.span).split('~')[0];   // 周显示当周起始日
        return String(p.d || '');
      });
      const isRate = empMode.value === 'profitrate';
      const isAsset = empMode.value === 'asset';
      // 值：盈亏=当期收益；收益率=当期收益率；资产=资产
      const val = p => {
        if (isRate) return Number(p.period_rate != null ? p.period_rate : p.rate) * 100 || 0;
        if (isAsset) return Number(p.asset) || 0;
        return Number(p.profit) || 0;
      };
      const vals = pts.map(val);
      let series;
      if (isAsset) {
        series = [{
          type: 'line', smooth: false, symbol: 'none', data: vals,
          lineStyle: { width: 1.6, color: col('--accent') },
          areaStyle: { color: col('--accent'), opacity: 0.10 },
        }];
      } else if (empView.value === 'bar') {
        series = [{
          type: 'bar', barMaxWidth: gran === 'D' ? 10 : 22, data: vals.map(v => ({
            value: v,
            itemStyle: { color: (isRate ? v >= 0 : v >= 0) ? col('--up') : col('--down'), borderRadius: 2 },
          })),
        }];
      } else {
        const up = col('--up');
        series = [
          { type: 'line', smooth: false, symbol: 'none', data: vals.map(v => Math.max(v, 0)),
            lineStyle: { width: 0 }, areaStyle: { color: up, opacity: 0.55 }, stack: 'a', silent: true },
          { type: 'line', smooth: false, symbol: 'none', data: vals.map(v => Math.min(v, 0)),
            lineStyle: { width: 0 }, areaStyle: { color: col('--down'), opacity: 0.55 }, stack: 'b', silent: true },
          { type: 'line', smooth: false, symbol: 'none', data: vals,
            lineStyle: { width: 1.4, color: col('--accent') }, z: 3 },
        ];
      }
      window._fhEmp.setOption({
        animation: false,
        grid: { left: 62, right: 20, top: 20, bottom: 40 },
        tooltip: {
          trigger: 'axis', backgroundColor: 'rgba(20,24,34,.9)', borderWidth: 0,
          textStyle: { color: '#fff', fontSize: 11 },
          formatter: ps => {
            const idx = ps[0].dataIndex; const p = pts[idx];
            const head = `<b>${p.d}</b>`;
            if (isAsset) return `${head}<br/>资产 ${money2(p.asset)}<br/>持仓市值 ${money2(p.mktval)}`;
            if (isRate) {
              const pr = (Number(p.period_rate) * 100).toFixed(2);
              const cr = (Number(p.rate) * 100).toFixed(2);
              return `${head}<br/>当期收益率 <b>${pr}%</b><br/>累计收益率 ${cr}%`;
            }
            return `${head}<br/>当期盈亏 <b>${signedMoney(p.profit)}</b><br/>累计盈亏 ${signedMoney(p.cum_profit)}`;
          },
        },
        xAxis: {
          type: 'category', data: xs, boundaryGap: empView.value === 'bar' && !isAsset,
          axisLabel: { color: col('--text3'), fontSize: 10,
            formatter: v => String(v).replace(/^\d{4}-/, '') },
          axisLine: { lineStyle: { color: col('--border') } }, axisTick: { show: false },
        },
        yAxis: {
          type: 'value',
          axisLabel: { color: col('--text3'), fontSize: 10,
            formatter: v => isRate ? v + '%' : (Math.abs(v) >= 10000 ? (v / 10000).toFixed(1) + '万' : v) },
          splitLine: { lineStyle: { color: col('--border') } },
        },
        series,
      });
    }
    /** 东财网关 / QMT 网关状态：仿真与 QMT 页的空态要用真实状态，不能瞎写 */
    async function loadBridgeStatus() {
      try {
        const d = await api('/api/emt/status');
        bridgeSt.value.emt = (d && d.data) || d || null;
      } catch (_) { bridgeSt.value.emt = null; }
      try {
        const q = await api('/api/qmt/status');
        bridgeSt.value.qmt = (q && q.data) || q || null;
      } catch (_) { bridgeSt.value.qmt = null; }
    }
    // 东财自选：当前分组 + 关键字过滤 + 排序
    const emwCur = computed(() => (emwGroups.value || []).find(g => g.key === emwKey.value) || null);
    const emwRows = computed(() => {
      const g = emwCur.value;
      if (!g) return [];
      let out = (g.stocks || []).slice();
      const kw = emwKw.value.trim().toLowerCase();
      if (kw) out = out.filter(s => [s.code, s.name].some(x => String(x || '').toLowerCase().includes(kw)));
      return out;
    });
    // 东财持仓：汇总（盈亏合计 / 比例合计 / 实时覆盖只数）
    const emPosSum = computed(() => {
      const j = emPos.value || {};
      const rows = j.positions || [];
      const pnl = rows.reduce((a, r) => a + (typeof r.pnl === 'number' ? r.pnl : 0), 0);
      const pct = rows.reduce((a, r) => a + (typeof r.pct === 'number' ? r.pct : 0), 0);
      const liveN = rows.filter(r => r.live).length;
      return { n: rows.length, pnl, pct, liveN, rows };
    });

    // ---------- A股 表格 / 卡片 两种显示 ----------
    // 原版有「卡片墙」：每只一张卡，带板块角标 + 30 日迷你 K 线。行数一多逐只画图会很重，
    // 所以只给当前页（≤60 只）批量拉 /api/kline/bars，缓存住不重复请求。
    // 「卡片视图」开关已随工具栏一起从界面移除（对齐原版 finacal），这里固定表格视图；
    // 顺手清掉老的持久化标记 —— 否则以前切过卡片墙的人会永远停在卡片页、又找不到切回来的按钮。
    const stockView = ref('table');
    try { localStorage.removeItem('fh_stock_view'); } catch (_) {}
    const cardBars = reactive({});     // code -> [{date, close}]
    // ---------- 板块气泡（/api/sectors/aggregate）----------
    const bubble = reactive({
      meta: [], items: [], category: 'all', sort: 'heat', limit: 60,
      loading: false, sel: null, cons: [], consLoading: false, consErr: '',
    });
    // 贵金属：一次拉全 dashboard，切 tab 不再发请求（复刻原 finacal gold.js）
    const goldData = ref(null);
    const goldMetal = ref('gold');
    const goldMetals = computed(() => (goldData.value && Array.isArray(goldData.value.metals)) ? goldData.value.metals : []);
    const goldCur = computed(() => goldMetals.value.find(m => m.key === goldMetal.value) || goldMetals.value[0] || null);
    // 卡片：国际现货 + 国际期货 + 国内期货 + 国内现货（黄金有京东 Au9999 + 六家银行积存金）
    const goldCards = computed(() => {
      const m = goldCur.value;
      if (!m) return [];
      const intl = [m.intl_spot, m.intl_fut].filter(Boolean);
      const spots = (m.cn_spots && m.cn_spots.length) ? m.cn_spots : (m.cn_spot ? [m.cn_spot] : []);
      return intl.concat([m.cn_fut].concat(spots).filter(Boolean));
    });
    const goldTs = computed(() => {
      const t = goldData.value && goldData.value.ts;
      return t ? new Date(t * 1000).toLocaleTimeString('zh-CN', { hour12: false }) : '';
    });
    const goldRatio = computed(() => (goldData.value && goldData.value.gold_silver_ratio) || 0);
    const watchlist = ref([]);
    const keyword = ref('');
    const sortKey = ref('pct');
    const sortOrder = ref('desc');
    const colsLevel = ref('pro');   // 原版固定 pro 22 列（用户要求「字段少的也补上」）
    const page = ref(1);
    const pageSize = ref(60);
    const listTotal = ref(null);
    const pages = computed(() => Math.max(1, Math.ceil((listTotal.value || 0) / pageSize.value)));
    const updatedAt = ref('');
    const loading = ref(false);
    const error = ref('');
    const upstreamOk = ref(false);
    const upstreamDown = ref(false);   // 代理回 502 + upstream_down：上游 finacal 没在监听
    const watchOnly = ref(false);
    // 中央进度条：busy = 任一数据源加载中；progressPct 渐进逼近 90%，结束时冲 100%
    const ovLoading = ref(false);
    const progressPct = ref(0);
    let progTimer = null;
    function progStart() {
      clearInterval(progTimer);
      progressPct.value = 6;
      progTimer = setInterval(() => {
        const v = progressPct.value;
        if (v < 89) progressPct.value = v + (90 - v) * 0.09;
      }, 180);
    }
    function progStop() {
      clearInterval(progTimer); progTimer = null;
      progressPct.value = 100;
      setTimeout(() => { progressPct.value = 0; }, 320);
    }
    // 中央进度条状态：任一数据源加载中即 busy（放在 loading/panelLoading/ovLoading 全部声明之后）
    const busy = computed(() => loading.value || panelLoading.value || ovLoading.value || newsLoading.value
      || boardLoading.value || acctLoading.value || emwLoading.value || emPosLoading.value || empLoading.value
      || fxPosLoading.value || fxWatchLoading.value || fxSimLoading.value || fxProfitLoading.value);
    watch(busy, on => { on ? progStart() : progStop(); });

    const detail = reactive({ open: false, symbol: '', name: '', price: '', pct: 0, days: 30, bars: [], labels: [], ma5: [], ma10: [] });
    const klineRanges = [
      { label: '分时', days: 1 }, { label: '5日', days: 5 }, { label: '30日', days: 30 },
      { label: '90日', days: 90 }, { label: '半年', days: 180 }, { label: '1年', days: 365 }, { label: '3年', days: 1095 },
    ];

    // ---------- 工具 ----------
    function fmt(v) {
      if (v === null || v === undefined || v === '' || Number.isNaN(Number(v))) return '—';
      const n = Number(v);
      return Math.abs(n) >= 1000 ? n.toFixed(2) : n.toFixed(3);
    }
    function pct(v) {
      if (v === null || v === undefined || v === '' || Number.isNaN(Number(v))) return '—';
      const n = Number(v);
      return (n > 0 ? '+' : '') + n.toFixed(2) + '%';
    }
    // 'YYYY-MM-DD' 距今天数（今天=0）；解析不出来返回 null
    function daysBetween(ds) {
      const m = /^(\d{4})-(\d{2})-(\d{2})/.exec(String(ds || ''));
      if (!m) return null;
      const t = new Date(+m[1], +m[2] - 1, +m[3]);
      const today = new Date(); today.setHours(0, 0, 0, 0);
      return Math.round((today - t) / 86400000);
    }

    // ---------- A股 22 列单元格（v-html 渲染，口径对齐原 market.js 的 _A_COLS）----------
    // 价格一律 2 位小数（A股 报价精度），fmt() 的 3 位小数只给贵金属以外的通用场景用。
    function p2(v) {
      if (v === null || v === undefined || v === '' || Number.isNaN(Number(v))) return '—';
      return Number(v).toFixed(2);
    }
    function cellHtml(r, c) {
      const dim = v => '<span class="q-dim">' + esc(v) + '</span>';
      const tint = v => (Number(v) > 0 ? 'up' : Number(v) < 0 ? 'down' : 'flat');
      if (!c.kind) {
        const t = cellText(r, c);
        if (c.cls === 'q-code') return '<code class="q-code">' + esc(t) + '</code>';
        // 美股/通用表格：最新价按当日涨跌着色，涨跌幅/涨跌额按自身正负着色
        if (c.key === 'price') return '<span class="' + tint(r.change_pct) + '">' + esc(t) + '</span>';
        if (c.key === 'change_pct' || c.key === 'change_amt') {
          return '<span class="' + tint(r[c.key]) + '">' + esc(t) + '</span>';
        }
        return esc(t);
      }
      switch (c.kind) {
        case 'acode': return '<code class="q-code">' + esc(r.symbol) + '</code>';
        case 'aname': {
          const n = r.name || '—';
          const cls = /ST/i.test(n) ? ' st' : (String(n).includes('退') ? ' del' : '');
          return '<span class="q-name' + cls + '" title="' + esc(n) + '">' + esc(n) + '</span>';
        }
        case 'aboard': {
          const b = r.board || boardOf(r.symbol);
          if (!b || b === 'other') return dim('—');
          return '<span class="q-board b-' + esc(b) + '" title="' + esc(BOARD_FULL[b] || b) + '">'
            + esc(BOARD_TXT[b] || '—') + '</span>';
        }
        case 'aindustry': {
          const sv = sectorsMap[r.symbol];
          if (sv === undefined) return dim('…');
          if (!sv || !sv.ind) return '<span class="q-dim" title="东财 F10 没有该证券的行业（ETF/基金、B 股常见）">—</span>';
          return '<span class="q-ind" title="' + esc(sv.ind_full || sv.ind) + '">' + esc(sv.ind) + '</span>';
        }
        case 'akind': {
          const kk = kindOf(r.symbol);
          return '<span class="q-kind k-' + kk + '" title="' + esc(KIND_FULL[kk]) + '">' + KIND_TXT[kk] + '</span>';
        }
        case 'atpos': {
          const kk = kindOf(r.symbol);
          if (kk === 'stock') return '<span class="q-tpos t-p1" title="A股股票·当日买入次日可卖">T+1</span>';
          const sv = sectorsMap[r.symbol];
          if (sv === undefined) return dim('…');
          const ft = (sv && sv.ftype) || '';
          if (!ft) return '<span class="q-dim" title="没取到基金类型，无法判断 T+0/T+1">—</span>';
          const t0 = /货币|固收|债券|海外|QDII|商品|黄金|其他/.test(ft);
          return '<span class="q-tpos t-' + (t0 ? 'p0' : 'p1') + '" title="' + esc(ft)
            + (t0 ? '·当日可回转' : '·当日买入次日可卖') + '">' + (t0 ? 'T+0' : 'T+1') + '</span>';
        }
        case 'aprice': return '<span class="' + tint(r.change_pct) + '">' + esc(p2(r.price)) + '</span>';
        case 'apct': return '<span class="' + tint(r.change_pct) + '">' + esc(pct(r.change_pct)) + '</span>';
        case 'achg': {
          const v = r.change_amt != null ? Number(r.change_amt)
            : (r.price != null && r.prev_close ? Number(r.price) - Number(r.prev_close) : null);
          if (v == null || Number.isNaN(v)) return dim('—');
          return '<span class="' + tint(v) + '">' + (v > 0 ? '+' : '') + esc(v.toFixed(2)) + '</span>';
        }
        case 'anum': return esc(p2(r[c.key]));
        case 'alots': return esc(lotsTxt(r.volume));
        case 'abig': return dim(bigTxt(r[c.key]));
        case 'aamp': { const v = ampOf(r); return v == null ? dim('—') : dim(Number(v).toFixed(2) + '%'); }
        case 'aturn': return r.turnover_rate == null ? dim('—') : dim(Number(r.turnover_rate).toFixed(2) + '%');
        case 'avr': {
          const v = r.vol_ratio;
          if (v == null) return dim('—');
          const cls = Number(v) >= 1.5 ? 'up' : (Number(v) < 0.8 ? 'down' : 'q-dim');
          return '<span class="' + cls + '">' + Number(v).toFixed(2) + '</span>';
        }
        case 'ape':
          if (r.pe == null) return dim('—');
          return Number(r.pe) <= 0 ? '<span class="q-loss">亏损</span>' : dim(Number(r.pe).toFixed(2));
        case 'ad7': {
          const v = range7[r.symbol];
          if (v === undefined) return dim('…');
          if (v === null) return '<span class="q-dim" title="新股/数据不足">—</span>';
          return '<span class="' + tint(v) + '">' + (Number(v) > 0 ? '+' : '') + Number(v).toFixed(2) + '%</span>';
        }
        default: return esc(cellText(r, c));
      }
    }
    // 贵金属价格一律 2 位小数（3 位小数对 797 元/克 这种价格太啰嗦）
    function gfmt(v) {
      if (v === null || v === undefined || v === '' || Number.isNaN(Number(v))) return '—';
      return Number(v).toFixed(2);
    }
    // nf_ 的时间是 HHMMSS（023000）→ 02:30；京东那种已是字符串，原样返回
    function gtime(t) {
      if (!t) return '';
      return /^\d{6}$/.test(String(t)) ? `${String(t).slice(0, 2)}:${String(t).slice(2, 4)}` : String(t);
    }
    function chgClass(v) {
      const n = Number(v);
      return n > 0 ? 'up' : n < 0 ? 'down' : 'flat';
    }
    function fmtMoney(v) {
      const n = Number(v);
      if (!n || Number.isNaN(n)) return '—';
      if (n >= 1e8) return (n / 1e8).toFixed(2) + '亿';
      if (n >= 1e4) return (n / 1e4).toFixed(1) + '万';
      return n.toFixed(0);
    }
    function fmtVol(v) {
      const n = Number(v);
      if (!n || Number.isNaN(n)) return '—';
      if (n >= 1e8) return (n / 1e8).toFixed(2) + '亿';
      if (n >= 1e4) return (n / 1e4).toFixed(1) + '万';
      return String(n);
    }

    // 东财成分股接口（eastmoney:region:BKxxxx 这类大板块）会长时间不返回，
    // 必须给超时，否则右侧永远停在「正在拉成分股…」。
    async function apiWithTimeout(path, ms) {
      const ctrl = new AbortController();
      const tid = setTimeout(() => ctrl.abort(), ms || 20000);
      try { return await api(path, { signal: ctrl.signal }); }
      finally { clearTimeout(tid); }
    }
    async function api(path, opts) {
      const res = await fetch(path, opts);
      const json = await res.json().catch(() => ({}));
      if (!res.ok) {
        // 502 + upstream_down = 上游 finacal 端口没起（冷启/重启窗口），不是这条接口的错。
        // 统一提示 + 全局「启动中」横幅，别把 WinError 那串贴到每个面板的横幅上。
        if (json.upstream_down) {
          upstreamDown.value = true;
          upstreamOk.value = false;
          throw new Error('行情数据源启动中…');
        }
        throw new Error(json.detail || json.msg || ('HTTP ' + res.status));
      }
      if (json.code !== undefined && json.code !== 0) throw new Error(json.msg || '接口错误');
      if (upstreamDown.value) upstreamDown.value = false;   // 有接口 200 就说明上游活了
      return json.data !== undefined ? json.data : json;
    }

    // ---------- 列与数据 ----------
    const columns = computed(() => {
      const base = market.value === '美股' ? US_COLS : market.value === 'futures' ? FUTURES_COLS : A_COLS;
      const max = LEVEL_MAX[colsLevel.value];
      return base.filter(c => c.lv <= max);
    });
    // 整页表格只有 A股全部 / 东财自选 / 美股自选。四个 feature scope 走自己的面板
    const isTableScope = computed(() => ['all', 'emwatch', 'uswatch'].includes(scope.value));
    const scopesForMarket = computed(() => scopes[market.value] || []);
    // 期货：板块筛选（客户端过滤，数据一次拉全 63 个连续合约）+ 顶部四大股指期货
    const futBoard = ref('all');
    const futBoards = computed(() => {
      if (market.value !== 'futures') return [];
      const out = [];
      rows.value.forEach(r => { if (r.board && !out.includes(r.board)) out.push(r.board); });
      return out;
    });
    const futLeaders = computed(() => {
      if (market.value !== 'futures') return [];
      const g = rows.value.filter(r => r.board === '股指' && /连续/.test(String(r.name || '')));
      return (g.length ? g : rows.value).slice(0, 4);
    });
    const filteredRows = computed(() => {
      let out = rows.value.slice();
      if (market.value === 'futures' && futBoard.value !== 'all') out = out.filter(r => r.board === futBoard.value);
      // 表头菜单选出来的页内筛选（值勾选）
      if (market.value === 'A股') {
        const keys = Object.keys(colFilters);
        if (keys.length) {
          out = out.filter(r => keys.every(k => {
            const c = A_COLS.find(x => x.key === k);
            const t = c ? aCellText(r, c) : String(r[k] == null ? '—' : r[k]);
            return (colFilters[k] || []).includes(t);
          }));
        }
      }
      if (watchOnly.value) {
        const set = new Set(watchlist.value.map(w => w.symbol));
        out = out.filter(r => set.has(r.symbol));
      }
      const kw = keyword.value.toLowerCase();
      if (kw) {
        out = out.filter(r => [r.symbol, r.name, r.board, r.industry, (sectorsMap[r.symbol] || {}).ind]
          .some(x => String(x || '').toLowerCase().includes(kw)));
      }
      // 服务端已排序；页内列（板块/行业/类型/性质/振幅/量比/近7日）按当前方向就地排
      if (market.value === 'A股' && A_LOCAL_SORT.has(sortKey.value)) {
        const dir = sortOrder.value === 'desc' ? -1 : 1;
        out = out.slice().sort((a, b) => {
          const va = aLocalSortVal(a, sortKey.value), vb = aLocalSortVal(b, sortKey.value);
          if (va == null && vb == null) return 0;
          if (va == null) return 1;
          if (vb == null) return -1;
          if (typeof va === 'number' && typeof vb === 'number') return (va - vb) * dir;
          return String(va).localeCompare(String(vb)) * dir;
        });
      }
      return out;
    });

    // ---------- A股 四个整页 scope 的展示数据 ----------
    const FEATURE_SCOPE_IDS = ['limit_up', 'dividend', 'hot_sector', 'recommend', 'sector_bubbles'];
    const isFeatureScope = computed(() => market.value === 'A股' && FEATURE_SCOPE_IDS.includes(scope.value));
    function _kwHit(r) {
      const kw = keyword.value.trim().toLowerCase();
      if (!kw) return true;
      return [r.symbol, r.name, r.industry, r.board].some(x => String(x || '').toLowerCase().includes(kw));
    }
    function _sortList(list, s, valFn) {
      const get = valFn || (it => it[s.k]);
      return list.slice().sort((a, b) => {
        const va = get(a), vb = get(b);
        if (va == null && vb == null) return 0;
        if (va == null) return 1;
        if (vb == null) return -1;
        if (typeof va === 'number' && typeof vb === 'number') return (va - vb) * s.dir;
        return String(va).localeCompare(String(vb)) * s.dir;
      });
    }
    // 涨停板统计口径：总数 / 最高连板 / 一字板（09:25 集合竞价封死且没开板）/ 开板过
    const luStats = computed(() => {
      const all = limitUp.value;
      const maxZbc = all.reduce((m, it) => Math.max(m, Number(it.zbc || 0) || 1), 0);
      const yizi = all.filter(it => {
        const t = String(it.fbt || '').replace(/:/g, '');
        return t && Number(t) <= 93000 && !Number(it.open_count || 0);
      }).length;
      const opened = all.filter(it => Number(it.open_count || 0) > 0).length;
      return { total: all.length, maxZbc, yizi, opened };
    });
    const luRows = computed(() => _sortList(limitUp.value.filter(_kwHit), featSort.lu));
    const hsRows = computed(() => {
      const list = hotSectors.value.filter(_kwHit).map((it, i) => ({ ...it, _rank: i + 1 }));
      return _sortList(list, featSort.hs, it => featSortVal(it, featSort.hs.k));
    });
    // 股息率分档（原版口径：≥5 / ≥4 / ≥3 / <3）
    function divBandOf(y) {
      if (y == null || y === '') return null;
      const n = Number(y);
      if (Number.isNaN(n)) return null;
      if (n >= 5) return { label: '≥5%', rank: 4, cls: 'b5' };
      if (n >= 4) return { label: '≥4%', rank: 3, cls: 'b4' };
      if (n >= 3) return { label: '≥3%', rank: 2, cls: 'b3' };
      return { label: '<3%', rank: 1, cls: 'b0' };
    }
    const divBands = computed(() => {
      const rows = (divData.value && divData.value.rows) || [];
      return {
        ge5: rows.filter(r => Number(r.yld || r.yield) >= 5).length,
        ge4: rows.filter(r => Number(r.yld || r.yield) >= 4).length,
        ge3: rows.filter(r => Number(r.yld || r.yield) >= 3).length,
        pref: rows.filter(r => r.tag === '优选').length,
        watch: rows.filter(r => r.tag === '可关注').length,
        total: rows.length,
      };
    });
    const divRows = computed(() => {
      const rows = ((divData.value && divData.value.rows) || []).map(r => {
        const y = r.yld != null ? r.yld : r.yield;
        return { ...r, yld: y, band: y };   // band 列拿的是同一个股息率值
      });
      const band = divBand.value;
      let out = rows.filter(r => {
        if (!_kwHit(r)) return false;
        const y = Number(r.yld);
        if (band === 'all') return true;
        if (Number.isNaN(y)) return false;
        if (band === 'ge5') return y >= 5;
        if (band === 'ge4') return y >= 4;
        if (band === 'ge3') return y >= 3;
        if (band === 'lt3') return y < 3;
        return true;
      });
      return _sortList(out, featSort.div, it => featSortVal(it, featSort.div.k));
    });
    const recItems = computed(() => {
      const d = recData.today || {};
      // 推荐是「按期」生成的：一批 20 只共用同一个生成日（接口只回整期的 date / predicted_for），
      // 但表格要按行显示「哪天推的」，所以在这里把期号挂到每一行。
      const items = (d.items || [])
        .map(it => ({ ...it, rec_date: d.date || null, predict_for: d.predicted_for || null }))
        .filter(_kwHit);
      return _sortList(items, featSort.rec);
    });
    // 这期推荐距今多少天（>3 天就基本没参考价值了：推荐是为 T+1 服务的）
    const recStaleDays = computed(() => {
      const d = String((recData.today || {}).date || '');
      if (d.length !== 8) return null;
      const t = new Date(+d.slice(0, 4), +d.slice(4, 6) - 1, +d.slice(6, 8));
      const today = new Date(); today.setHours(0, 0, 0, 0);
      return Math.round((today - t) / 86400000);
    });
    // 综合分是期内相对量（一期 20 只常挤在 61~68），固定分母看不出强弱 → 按本期 min~max 归一化
    const recScoreRange = computed(() => {
      const v = (recItems.value || []).map(r => Number(r.score)).filter(n => !Number.isNaN(n));
      if (!v.length) return { min: 0, max: 100 };
      return { min: Math.min(...v), max: Math.max(...v) };
    });
    const recEval = computed(() => {
      const d = recData.eval || {};
      return { daily: d.daily || [], summary: d.summary || {} };
    });
    const recFactors = computed(() => {
      const d = recData.factors || {};
      const cur = d.current || {};
      const hist = d.history || [];
      const latest = hist.length ? hist[0].version : null;
      const icMap = {};
      hist.filter(h => h.version === latest).forEach(h => { icMap[h.factor] = h.ic; });
      const keys = Object.keys(cur);
      const maxW = Math.max(1, ...keys.map(k => Number(cur[k]) || 0));
      return keys.map(k => ({ factor: k, weight: Number(cur[k]) || 0, wPct: (Number(cur[k]) || 0) / maxW * 100, ic: icMap[k] }));
    });

    function cellText(r, c) {
      // 期货的几列要按行算（小数位取 digits、时间要拼 date+time），先处理
      if (c.key === 'fut_time') return futTimeLabel(r);
      if (c.futCode) return String(r.symbol || '').replace(/^nf_/, '');
      if (c.futPrice) { const n = Number(r.price); return Number.isNaN(n) ? '—' : n.toFixed(futDec(r)); }
      if (c.futChg) {
        if (r.price == null || r.prev_close == null) return '—';
        const a = Number(r.price) - Number(r.prev_close);
        return (a > 0 ? '+' : '') + a.toFixed(futDec(r));
      }
      if (c.futAmt) return (r.no_amount || r.amount == null) ? '—' : fmtVol(r.amount);
      const v = r[c.key];
      if (v === null || v === undefined || v === '') return '—';
      if (c.money) return fmtMoney(v);
      if (c.vol) return fmtVol(v);
      if (c.plainPct) return Number(v).toFixed(2) + '%';
      if (c.sign) { const n = Number(v); return (n > 0 ? '+' : '') + n.toFixed(2); }
      if (c.dec != null) return Number(v).toFixed(c.dec);
      if (c.pct) return pct(v);
      if (c.num) return fmt(v);
      return v;
    }
    // 期货价格小数位：优先用后端给的原始报价小数位（digits），拿不到再按量级兜
    function futDec(r) {
      const digits = r && r.digits;
      if (digits != null && !Number.isNaN(Number(digits))) return Number(digits);
      const v = Math.abs(Number(r && r.price) || 0);
      if (v >= 1000) return 0;
      if (v >= 200) return 2;
      return 3;
    }
    // 新浪两种布局时间格式不一：商品是 HHMMSS（023000），中金所是 HH:MM:SS
    function futTimeLabel(r) {
      const s = String((r && r.time) || '');
      const t = /^\d{6}$/.test(s) ? `${s.slice(0, 2)}:${s.slice(2, 4)}` : s.slice(0, 5);
      const d = r && r.date ? String(r.date).slice(5) : '';
      return [d, t].filter(Boolean).join(' ') || '—';
    }
    function cellClass(r, c) {
      const cls = [];
      if (c.cls) cls.push(c.cls);
      if (c.num) cls.push('num');
      // 期货的最新价/涨跌额按涨跌幅定色（接口没有 change_amt 字段，得自己算）
      const dirVal = (c.futPrice || c.futChg)
        ? (r.change_pct != null ? Number(r.change_pct) : NaN)
        : Number(r[c.key]);
      if (['change_pct', 'pct', 'change_amt', 'chg'].includes(c.key) && !Number.isNaN(Number(r[c.key]))) {
        const n = Number(r[c.key]);
        cls.push(n > 0 ? 'up' : n < 0 ? 'down' : 'flat');
        // 原版 pro 档也只是文字变色，不给整格刷底（曾误加 cell-up，整列红底）
      } else if ((c.futPrice || c.futChg) && !Number.isNaN(dirVal)) {
        cls.push(dirVal > 0 ? 'up' : dirVal < 0 ? 'down' : 'flat');
      }
      return cls.filter(Boolean).join(' ');
    }
    // ---------- 四个整页 scope 的单元格渲染（返回 HTML 片段，与原版同一个口径）----------
    function esc(v) {
      return String(v == null ? '' : v).replace(/[&<>"']/g, c => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]));
    }
    function boardText(b) {
      const s = String(b || '').toLowerCase();
      if (s === 'sh') return '沪';
      if (s === 'sz') return '深';
      if (s === 'bj') return '北';
      return b ? String(b) : '—';
    }
    function featCell(r, c) {
      const v = r[c.key];
      switch (c.kind) {
        case 'board': return `<span class="q-dim">${esc(boardText(v))}</span>`;
        case 'dim': return v == null || v === '' ? '<span class="q-dim">—</span>' : `<span class="q-dim">${esc(v)}</span>`;
        case 'plainPct': return v == null || v === '' ? '—' : Number(v).toFixed(2) + '%';
        case 'dim0': { const n = Number(v || 0); return n ? String(n) : '<span class="q-dim">0</span>'; }
        case 'dimn': return v == null ? '—' : `<span class="q-dim">${fmt(v)}</span>`;
        case 'strong': return `<b>${esc(v)}</b>`;
        case 'fbtTime': return v ? `<span class="lu-fbt">${esc(v)}</span>` : '<span class="q-dim">—</span>';
        case 'zbc': { const n = Number(v || 0) || 1; return `<span class="lu-zbc${n >= 2 ? ' multi' : ''}">${n}</span>`; }
        case 'vol': return `<span class="q-dim">${fmtVol(v)}</span>`;
        case 'yi': { const n = Number(v); return n ? (n / 1e8).toFixed(1) + '亿' : '—'; }
        case 'date': return v ? `${String(v).slice(0, 4)}-${String(v).slice(4, 6)}-${String(v).slice(6, 8)}` : '—';
        case 'hitRate': { const n = Number(v); return `<span class="${n >= 0.5 ? 'up' : 'down'}">${(n * 100).toFixed(1)}%</span>`; }
        case 'weight': return Number(v).toFixed(3);
        case 'ic': { if (v == null) return '<span class="q-dim">—</span>'; const n = Number(v); return `<span class="${n > 0 ? 'up' : n < 0 ? 'down' : ''}">${n.toFixed(3)}</span>`; }
        case 'divYield': {
          if (v == null || v === '') return '<span class="q-dim">—</span>';
          return `<span class="div-yield">${Number(v).toFixed(2)}%</span>`;
        }
        case 'divBand': {
          const b = divBandOf(v);
          return b ? `<span class="div-band ${b.cls}">${b.label}</span>` : '<span class="q-dim">—</span>';
        }
        case 'divTag': {
          if (!v) return '<span class="q-dim">—</span>';
          const cls = v === '优选' ? 'p' : v === '可关注' ? 'w' : '';
          return `<span class="div-tag ${cls}">${esc(v)}</span>`;
        }
        case 'divRoe': return v == null ? '—' : `<span class="q-dim">${Number(v).toFixed(2)}%</span>`;
        case 'score': return `<span class="div-score">${Number(v || 0).toFixed(1)}</span>`;
        case 'recRank': {
          const n = Number(v || 0);
          const cls = n >= 1 && n <= 3 ? ' r' + n : '';
          return `<span class="rec-rank${cls}">${n || '—'}</span>`;
        }
        case 'recDate': {
          if (!v) return '<span class="q-dim">—</span>';
          const s = String(v);
          const ds = s.slice(0, 4) + '-' + s.slice(4, 6) + '-' + s.slice(6, 8);
          const age = daysBetween(ds);
          const stale = age != null && age > 3;
          const pf = r.predict_for ? String(r.predict_for).slice(4, 6) + '-' + String(r.predict_for).slice(6, 8) : '';
          const tip = stale ? `这期推荐生成于 ${age} 天前，早已过期（推荐只对次日有效）`
                            : (pf ? `推荐用于次日 ${pf}` : '');
          // 一期 20 只共用同一个生成日，行内只留日期 + T+1 小标，别再重复「xx 天前」（表头已有）
          return `<span class="rec-date${stale ? ' stale' : ''}" title="${esc(tip)}">${ds}<i>T+1</i></span>`;
        }
        case 'price2': return v == null || v === '' ? '—' : Number(v).toFixed(2);
        case 'price2dim': return v == null || v === '' ? '—' : `<span class="q-dim">${Number(v).toFixed(2)}</span>`;
        case 'recScore': {
          // 综合分不是涨跌，不套红/绿；用一条本期归一化的条表示期内强弱
          const n = Number(v || 0);
          const { min, max } = recScoreRange.value;
          const span = Math.max(0.01, max - min);
          const w = 16 + Math.max(0, Math.min(1, (n - min) / span)) * 84;
          return `<span class="rec-score" title="本期 ${min.toFixed(2)} ~ ${max.toFixed(2)}"><i style="width:${w.toFixed(1)}%"></i><b>${n.toFixed(2)}</b></span>`;
        }
        case 'hsUpdown': return `<span class="up">${Number(r.up_count || 0)}</span> / <span class="down">${Number(r.down_count || 0)}</span>`;
        case 'hsUprate': {
          const u = Number(r.up_count || 0), dn = Number(r.down_count || 0);
          if (!(u + dn)) return '<span class="q-dim">—</span>';
          const p = u / (u + dn) * 100;
          return `<span class="${p >= 70 ? 'up' : p <= 30 ? 'down' : ''}">${p.toFixed(0)}%</span>`;
        }
        case 'leader': {
          if (!r.leader_name) return '<span class="q-dim">—</span>';
          return `<span class="feat-leader">${esc(r.leader_name)}<span class="q-dim">${esc(r.leader_symbol)}</span></span>`;
        }
        case 'recFactors': {
          const f = r.factors || {};
          const sorted = Object.entries(f).sort((a, b) => Number(b[1]) - Number(a[1]));
          const chips = sorted.slice(0, 3).map(([k, val]) => {
            const n = Number(val) || 0;
            const lv = n >= 90 ? ' hi' : n < 70 ? ' lo' : '';
            return `<span class="rec-fac2${lv}" title="${esc(k)} ${n.toFixed(0)}"><em>${esc(FACTOR_CN[k] || k)}</em><b>${n.toFixed(0)}</b></span>`;
          }).join('');
          const rest = sorted.slice(3)
            .map(([k, val]) => (FACTOR_CN[k] || k) + ' ' + (Number(val) || 0).toFixed(0)).join(' · ');
          return chips + (rest ? `<span class="rec-fac-more" title="${esc(rest)}">+${sorted.length - 3}</span>` : '');
        }
        default: break;
      }
      // 通用：涨跌幅 / 普通数值 / 文本
      if (v === null || v === undefined || v === '') return '—';
      if (c.kind === 'pct' || c.pct) return `<span class="${chgClass(v)}">${pct(v)}</span>`;
      if (c.num) return fmt(v);
      return esc(v);
    }
    // 排序取值：股息档/评级这种非数值列要换算成可比的数字
    function featSortVal(r, k) {
      if (k === 'band') { const b = divBandOf(r.yld != null ? r.yld : r.yield); return b ? b.rank : null; }
      if (k === 'tag') { const t = r.tag; return t === '优选' ? 3 : t === '可关注' ? 2 : 1; }
      if (k === 'updown') return Number(r.up_count || 0);
      if (k === 'uprate') { const u = Number(r.up_count || 0), d = Number(r.down_count || 0); return (u + d) ? u / (u + d) : null; }
      const v = r[k];
      return (typeof v === 'string') ? v : (v == null ? null : Number(v));
    }

    // ---------- A股 单元格渲染（复刻原 _boardCell / _indCell / _kindCell / _tposCell 等）----------
    // 板块：优先用 sectors 接口给的 board（sh/sz/cyb/kcb/bj），拿不到按代码前缀推
    function rowBoard(r) {
      const s = sectorsMap[r.symbol];
      if (s && s.board) return s.board;
      const c = String(r.symbol || '');
      if (/^68[89]/.test(c)) return 'kcb';
      if (/^(30[01])/.test(c)) return 'cyb';
      if (/^(60|9)/.test(c)) return 'sh';
      if (/^(00|20)/.test(c)) return 'sz';
      if (/^(8|4|92)/.test(c)) return 'bj';
      if (/^(51|52|56|58|15|16|17|18|50)/.test(c)) return /^5/.test(c) ? 'sh' : 'sz';
      return r.board || '';
    }
    const BOARD_LABEL = { sh: '沪', sz: '深', cyb: '创', kcb: '科', bj: '北' };
    function rowKind(r) {
      const c = String(r.symbol || '');
      const ft = (sectorsMap[r.symbol] || {}).ftype || '';
      if (/^(51|52|56|58|159)/.test(c)) return 'ETF';
      if (/^(50|15|16|17|18)/.test(c)) return 'LOF';
      if (ft && /基金|ETF|LOF/.test(ft)) return '基金';
      return '股票';
    }
    function tposOf(r) {
      const c = String(r.symbol || '');
      const ft = (sectorsMap[r.symbol] || {}).ftype || '';
      if (!/^(5|1[5-8])/.test(c)) return { text: 'T+1', tip: 'A股股票一律 T+1' };
      const t0 = /货币|债券|固收|跨境|海外|QDII|黄金|商品/.test(ft);
      return t0 ? { text: 'T+0', tip: `场内基金（${ft || '该类型'}）支持 T+0` }
                : { text: 'T+1', tip: `场内基金（${ft || '股票型'}）为 T+1` };
    }
    const _lots = v => {
      if (v == null || Number.isNaN(Number(v))) return '—';
      const lots = Number(v) / 100;
      if (lots >= 1e8) return (lots / 1e8).toFixed(2) + '亿手';
      if (lots >= 1e4) return (lots / 1e4).toFixed(1) + '万手';
      return Math.round(lots).toLocaleString() + '手';
    };
    const _big = v => {
      if (v == null || Number.isNaN(Number(v))) return '—';
      const n = Number(v);
      if (n >= 1e8) return (n / 1e8).toFixed(2) + '亿';
      if (n >= 1e4) return (n / 1e4).toFixed(2) + '万';
      return Math.round(n).toLocaleString();
    };
    function ampOf(r) {
      if (r.amplitude != null) return r.amplitude;
      if (r.high != null && r.low != null && Number(r.prev_close)) {
        return (Number(r.high) - Number(r.low)) / Number(r.prev_close) * 100;
      }
      return null;
    }
    function aCellText(r, c) {
      switch (c.kind) {
        case 'acode': return String(r.symbol || '');
        case 'aname': return String(r.name || '—');
        case 'aboard': return BOARD_LABEL[rowBoard(r)] || '—';
        case 'aindustry': return (sectorsMap[r.symbol] || {}).ind || '—';
        case 'akind': return rowKind(r);
        case 'atpos': return tposOf(r).text;
        case 'aprice': return fmt(r.price);
        case 'apct': return pct(r.change_pct);
        case 'achg': {
          const v = r.change_amt != null ? r.change_amt
            : ((r.price != null && r.prev_close != null) ? Number(r.price) - Number(r.prev_close) : null);
          return v == null ? '—' : (v > 0 ? '+' : '') + fmt(v);
        }
        case 'anum': return fmt(r[c.key]);
        case 'alots': return _lots(r.volume);
        case 'abig': return _big(r[c.key]);
        case 'aamp': { const v = ampOf(r); return v == null ? '—' : Number(v).toFixed(2) + '%'; }
        case 'aturn': return r.turnover_rate == null ? '—' : Number(r.turnover_rate).toFixed(2) + '%';
        case 'avr': return r.vol_ratio == null ? '—' : Number(r.vol_ratio).toFixed(2);
        case 'ape': return r.pe == null ? '—' : (Number(r.pe) <= 0 ? '亏损' : Number(r.pe).toFixed(2));
        case 'ad7': {
          const v = range7[r.symbol];
          if (v == null) return '—';
          return pct(v);
        }
        default: return r[c.key] == null ? '—' : String(r[c.key]);
      }
    }
    // 单元格 HTML（带颜色/样式），A股 专用；其他市场仍走 cellText 纯文本
    function aCell(r, c) {
      const t = esc(aCellText(r, c));
      switch (c.kind) {
        case 'acode': return `<code class="q-code">${t}</code>`;
        case 'aname': {
          const nm = String(r.name || '');
          const cls = /ST/i.test(nm) ? ' st' : (nm.includes('退') ? ' del' : '');
          return `<span class="q-name${cls}">${t}</span>`;
        }
        case 'aboard': return `<span class="q-dim">${t}</span>`;
        case 'aindustry': {
          const full = (sectorsMap[r.symbol] || {}).ind_full || '';
          return `<span class="q-dim" title="${esc(full)}">${t}</span>`;
        }
        case 'akind': return `<span class="q-dim">${t}</span>`;
        case 'atpos': return `<span class="q-dim" title="${esc(tposOf(r).tip)}">${t}</span>`;
        case 'aprice': return `<span class="${chgClass(r.change_pct)}">${t}</span>`;
        case 'apct': return `<span class="${chgClass(r.change_pct)}">${t}</span>`;
        case 'achg': {
          const v = r.change_amt != null ? r.change_amt
            : ((r.price != null && r.prev_close != null) ? Number(r.price) - Number(r.prev_close) : null);
          return `<span class="${chgClass(v)}">${t}</span>`;
        }
        case 'aamp': case 'aturn': case 'anum': case 'abig': return `<span class="q-dim">${t}</span>`;
        case 'avr': {
          const v = Number(r.vol_ratio);
          const cls = v >= 1.5 ? 'up' : (v < 0.8 ? 'down' : 'q-dim');
          return `<span class="${cls}">${t}</span>`;
        }
        case 'ape': return Number(r.pe) <= 0 ? '<span class="q-loss">亏损</span>' : `<span class="q-dim">${t}</span>`;
        case 'ad7': {
          const v = range7[r.symbol];
          return v == null ? '<span class="q-dim">—</span>' : `<span class="${chgClass(v)}">${t}</span>`;
        }
        default: return t;
      }
    }
    // 表里统一入口：A股 走 aCell（带样式），美股/期货走转义后的纯文本
    function tdHtml(r, c) {
      if (market.value === 'A股') return aCell(r, c);
      return esc(cellText(r, c));
    }

    // ---------- 表头菜单 ----------
    const SRV_BOARDS = [
      { id: 'all', label: '全部 A 股' }, { id: 'sh', label: '沪主板' }, { id: 'sz', label: '深主板' },
      { id: 'cyb', label: '创业板' }, { id: 'kcb', label: '科创板' }, { id: 'bj', label: '北交所' },
    ];
    function openThMenu(c, ev) {
      if (thMenu.open && thMenu.col && thMenu.col.key === c.key) { thMenu.open = false; return; }
      const counts = {};
      filteredRowsRaw().forEach(r => {
        const t = c.kind ? aCellText(r, c) : String(r[c.key] == null ? '—' : r[c.key]);
        counts[t] = (counts[t] || 0) + 1;
      });
      const values = Object.entries(counts).sort((a, b) => b[1] - a[1]).slice(0, 30)
        .map(([v, n]) => ({ v, n, on: (colFilters[c.key] || []).includes(v) }));
      thMenu.col = c; thMenu.values = values;
      const rect = ev && ev.currentTarget ? ev.currentTarget.getBoundingClientRect() : { left: 200, bottom: 120 };
      thMenu.x = Math.round(rect.left); thMenu.y = Math.round(rect.bottom + 4);
      thMenu.open = true;
    }
    function toggleColFilter(v) {
      const k = thMenu.col && thMenu.col.key;
      if (!k) return;
      const cur = new Set(colFilters[k] || []);
      if (cur.has(v)) cur.delete(v); else cur.add(v);
      if (cur.size) colFilters[k] = [...cur]; else delete colFilters[k];
      thMenu.values.forEach(x => { if (x.v === v) x.on = cur.has(v); });
    }
    function clearColFilter() {
      if (thMenu.col) delete colFilters[thMenu.col.key];
      Object.keys(colFilters).forEach(k => delete colFilters[k]);
      thMenu.values.forEach(x => { x.on = false; });
    }
    // 原始行（未套页内筛选），供菜单统计用
    function filteredRowsRaw() { return rows.value; }

    function isWatch(symbol) { return watchlist.value.some(w => w.symbol === symbol); }

    async function toggleWatch(r) {
      try {
        if (isWatch(r.symbol)) {
          await api('/api/watchlist?symbol=' + encodeURIComponent(r.symbol) + '&market=' + encodeURIComponent(market.value === '美股' ? '美股' : 'A股'), { method: 'DELETE' });
          watchlist.value = watchlist.value.filter(w => w.symbol !== r.symbol);
        } else {
          await api('/api/watchlist', { method: 'POST', headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({ symbol: r.symbol, market: market.value === '美股' ? '美股' : 'A股', name: r.name || '' }) });
          watchlist.value.push({ symbol: r.symbol, market: market.value, name: r.name || '' });
        }
      } catch (e) { error.value = '自选股操作失败：' + e.message; }
    }

    // ---------- 概览页 ----------
    function shortDate(d) { return d ? String(d).slice(5).replace('-', '-') : ''; }
    function shortName(n) { return n ? String(n).replace('指数', '').slice(0, 4) : ''; }
    function fmt2(v) { const n = Number(v); return Number.isNaN(n) ? '—' : n.toFixed(2); }
    function fmtAmount(v) {
      const n = Number(v);
      if (!n || Number.isNaN(n)) return '—';
      if (n >= 1e8) return (n / 1e8).toFixed(2) + '亿元';
      if (n >= 1e4) return (n / 1e4).toFixed(1) + '万元';
      return n.toFixed(0);
    }
    function sparkPoints(ix, W, H) {
      const series = ix.series || ix.spark || [];
      const vals = series.map(p => Number(typeof p === 'object' ? (p.c !== undefined ? p.c : p) : p)).filter(n => !Number.isNaN(n));
      if (vals.length < 2) return '';
      const w = W || 200, h = H || 44;
      const lo = Math.min.apply(null, vals), hi = Math.max.apply(null, vals);
      const span = hi - lo || 1;
      return vals.map((v, i) => ((i * w / (vals.length - 1)).toFixed(1)) + ',' + ((h - 4 - (v - lo) / span * (h - 10)).toFixed(1))).join(' ');
    }
    function sparkColor(ix) {
      const n = Number(ix.change_pct);
      // A股惯例：涨用红、跌用绿（原概览页也是红涨绿跌）
      if (n > 0) return 'var(--up)';
      if (n < 0) return 'var(--down)';
      return 'var(--flat)';
    }
    function breadthPct(b, key) {
      const total = Number(b.sample || ((b.up || 0) + (b.flat || 0) + (b.down || 0)));
      if (!total) return 0;
      return Math.round(Number(b[key] || 0) * 100 / total);
    }
    function ratio(b) {
      if (!b || !b.up || !b.down) return '—';
      return (Number(b.up) / Number(b.down)).toFixed(2) + ' : 1';
    }
    function fmtYi(v) {
      const n = Number(v);
      return Number.isNaN(n) ? '—' : n.toFixed(1);
    }
    function sparkBars(ix, W, H) {
      const series = ix.series || [];
      const vals = series.map(p => Number(p.v || 0)).filter(n => !Number.isNaN(n));
      if (vals.length < 2) return '';
      const hi = Math.max.apply(null, vals) || 1;
      const w = (W || 200) / vals.length;
      return vals.map((v, i) => ((i * w + w / 2)).toFixed(1) + ',' + ((H || 44) - v / hi * 12).toFixed(1)).join(' ');
    }
    function openIndexDetail(ix) {
      idxDetail.open = true;
      idxDetail.name = ix.name || ''; idxDetail.date = ix.date || '';
      idxDetail.price = ix.price; idxDetail.change_pct = ix.change_pct;
      idxDetail.amount = ix.amount; idxDetail.volume = ix.volume;
      idxDetail.series = ix.series || [];
      const cs = idxDetail.series.map(p => Number(p.c)).filter(n => !Number.isNaN(n));
      idxDetail.rangePct = cs.length > 1 ? (cs[cs.length - 1] - cs[0]) / cs[0] * 100 : 0;
    }
    const usBest = computed(() => {
      const s = (depth.us || {}).up || [];
      return s.length ? s.reduce((a, b) => Number(b.change_pct) > Number(a.change_pct) ? b : a) : null;
    });
    const usWorst = computed(() => {
      const s = (depth.us || {}).down || [];
      return s.length ? s.reduce((a, b) => Number(b.change_pct) < Number(a.change_pct) ? b : a) : null;
    });
    // ---------- 持仓（复刻原 finacal：东财 A股 + 星财富港美股，折人民币） ----------
    const allHoldings = ref([]);        // 统一行结构
    const holdingsByMarket = reactive({ cn: [], hk: [], us: [] });
    const pfAna = reactive({ cn: [], hk: [], us: [] });
    const MK_LABEL = { cn: '东财 A股', hk: '港股 / 其他', us: '美股' };
    const CCY_PREFIX = { USD: 'US$', HKD: 'HK$', CNH: 'CNH ', CNY: '' };

    function fxRates(summary) {
      const r = ((summary || {}).total || {}).rates || {};
      const cnyHkd = Number(r.CNYHKD) || 1.16781502;
      const usdHkd = Number(r.USDHKD) || 7.8446806;
      return { hkd2cny: 1 / cnyHkd, usd2cny: usdHkd / cnyHkd };
    }
    function fxRows(fxData, rates) {
      const list = ((fxData || {}).holdings || []);
      return list.map(h => {
        const cur = h.currency || 'HKD';
        const mkt = h.mkt === 'us' ? 'us' : (h.mkt === 'hk' ? 'hk' : 'mf');
        const toCny = v => {
          if (typeof v !== 'number') return null;
          if (cur === 'USD') return v * rates.usd2cny;
          if (cur === 'CNH' || cur === 'CNY') return v;
          return v * rates.hkd2cny;
        };
        const mktval = toCny(h.mktValue), pnl = toCny(h.pnl);
        return {
          market: mkt, code: String(h.code || ''), name: h.name || '', isCN: false,
          qty: typeof h.qty === 'number' ? h.qty : null,
          cost: typeof h.avgCost === 'number' ? h.avgCost : null,
          price: typeof h.price === 'number' ? h.price : null,
          mktval, pnl, invested: (mktval != null && pnl != null) ? mktval - pnl : null,
          pct: typeof h.pnlPct === 'number' ? h.pnlPct : null,
          dayPnl: toCny(h.dayPnl), cur, curPrefix: CCY_PREFIX[cur] || cur + ' ',
          rawMktval: typeof h.mktValue === 'number' ? h.mktValue : null,
          rawPnl: typeof h.pnl === 'number' ? h.pnl : null,
          rawDay: typeof h.dayPnl === 'number' ? h.dayPnl : null,
        };
      });
    }
    function emRows(positions) {
      return (positions || []).map(p => {
        const qty = typeof p.qty === 'number' ? p.qty : null;
        const price = typeof p.price === 'number' ? p.price : null;
        const cost = typeof p.cost === 'number' ? p.cost : null;
        const pnl = typeof p.pnl === 'number' ? p.pnl : null;
        return {
          market: 'cn', code: String(p.code || ''), name: p.name || '', isCN: true,
          qty, price, cost, pnl,
          mktval: p.mkt_value != null ? Number(p.mkt_value) : ((qty != null && price != null) ? qty * price : null),
          invested: (qty != null && cost != null) ? qty * cost : null,
          pct: typeof p.pct === 'number' ? p.pct : null,
          dayPnl: typeof p.live_chg === 'number' ? p.live_chg : null,
          cur: 'CNY', curPrefix: '',
        };
      });
    }
    function rawTxt(r, key, sign) {
      const raw = r['raw' + key];
      if (raw == null) return '';
      const v = Number(raw);
      return (r.curPrefix || '') + ((sign && v > 0) ? '+' : '') + v.toFixed(2);
    }
    async function loadPortfolio() {
      portfolioNote.value = '';
      // 四接口并发：东财持仓 / 星财富持仓 / 星财富汇率 / 东财当日收益
      const [emD, fxD, sumD, rtD] = await Promise.all([
        api('/api/em/positions').catch(() => null),
        api('/api/fx/holdings').catch(() => null),
        api('/api/fx/summary').catch(() => null),
        api('/api/account/realtime').catch(() => null),
      ]);
      const cnRows = emRows(emD && emD.positions);
      const rates = fxRates(sumD);
      const fRows = fxRows(fxD, rates);
      const stockRows = cnRows.concat(fRows.filter(r => r.market !== 'mf'));
      // 数据源已知与否则靠接口是否返回数组判断（真空仓显示 0，未取到显示 —）
      const cnKnown = !!(emD && Array.isArray(emD.positions));
      const fxKnown = !!(fxD && Array.isArray(fxD.holdings));
      // 港美股当日盈亏只有单一币种才合计，混币种不硬加
      const sumGroup = (list, known, raw) => {
        const n = list.length;
        const mktval = list.reduce((a, r) => a + (r.mktval || 0), 0);
        const pnl = list.reduce((a, r) => a + (r.pnl || 0), 0);
        let day = list.some(r => r.dayPnl != null) ? list.reduce((a, r) => a + (r.dayPnl || 0), 0) : null;
        let rawVal = '', rawPnl = '', rawDay = '', curPrefix = '';
        if (raw && n) {
          const sameCur = list.every(r => r.cur === list[0].cur);
          if (sameCur) {
            curPrefix = list[0].curPrefix || '';
            const rm = list.reduce((a, r) => a + (r.rawMktval || 0), 0);
            const rp = list.reduce((a, r) => a + (r.rawPnl || 0), 0);
            const rd = list.some(r => r.rawDay != null) ? list.reduce((a, r) => a + (r.rawDay || 0), 0) : null;
            rawVal = rm.toFixed(2); rawPnl = (rp > 0 ? '+' : '') + rp.toFixed(2);
            rawDay = rd == null ? '' : (rd > 0 ? '+' : '') + rd.toFixed(2);
          }
        }
        return { n, mktval, pnl, day, rawVal, rawPnl, rawDay, curPrefix, known };
      };
      const sCn = sumGroup(cnRows, cnKnown, false);
      const sHk = sumGroup(fRows.filter(r => r.market === 'hk'), fxKnown, true);
      const sUs = sumGroup(fRows.filter(r => r.market === 'us'), fxKnown, true);
      // A股当日盈亏用账户级收益快照校正（持仓行没有昨收）
      const rtEm = (rtD && rtD.em) || {};
      if (sCn.n && typeof rtEm.today_profit === 'number') sCn.day = rtEm.today_profit;

      const totalMkt = stockRows.reduce((a, r) => a + (r.mktval || 0), 0);
      const share = r => (totalMkt && r.mktval != null) ? r.mktval / totalMkt * 100 : null;
      stockRows.forEach(r => { r.sharePct = share(r); });
      const shareAll = s => totalMkt ? (s.mktval / totalMkt * 100).toFixed(1) + '%' : '—';

      allHoldings.value = stockRows;
      Object.keys(holdingsByMarket).forEach(k => { holdingsByMarket[k] = []; });
      Object.keys(pfAna).forEach(k => { pfAna[k] = []; });
      ['cn', 'hk', 'us'].forEach(m => {
        holdingsByMarket[m] = stockRows.filter(r => r.market === m).sort((a, b) => (b.mktval || 0) - (a.mktval || 0));
        pfAna[m] = stockRows.filter(r => r.market === m);
      });
      const mkCol = (id, s) => ({
        id, label: MK_LABEL[id], count: s.n, known: s.known, value: s.mktval, pnl: s.pnl, today: s.day,
        rawVal: s.rawVal, rawPnl: s.rawPnl, rawDay: s.rawDay, curPrefix: s.curPrefix,
        mktvAll: s.n ? s.mktval : null, shareAll: shareAll(s),
      });
      portfolioCols.value = [mkCol('cn', sCn), mkCol('hk', sHk), mkCol('us', sUs)];
      const stale = emD && emD.stale;
      const grabbed = emD && emD.grabbed_at ? new Date(emD.grabbed_at * 1000).toLocaleString('zh-CN', { hour12: false }) : '';
      portfolioNote.value = (stale && grabbed ? '缓存抓取于 ' + grabbed : '') || (emD && emD.note) || '东财 A股 · 星财富港美股';
    }
    // ---------- 通用子 tab 面板渲染 ----------
    const QUOTE_VIEWS = ['A股', '美股', 'futures'];
    const isQuoteView = computed(() => QUOTE_VIEWS.includes(view.value));
    function getPath(obj, path) {
      if (!path) return obj;
      return String(path).split('.').reduce((o, k) => (o == null ? undefined : o[k]), obj);
    }
    function autoFmt(v) {
      if (v === null || v === undefined || v === '') return '—';
      if (typeof v === 'boolean') return v ? '是' : '否';
      if (Array.isArray(v)) return v.length + ' 项';
      if (typeof v === 'object') return JSON.stringify(v).slice(0, 60);
      return String(v);
    }
    function fmtBy(v, kind) {
      if (v === null || v === undefined || v === '' || Number.isNaN(Number(v))) return autoFmt(v);
      if (kind === 'pct') return pct(v);
      if (kind === 'money') return fmtMoney(v);
      if (kind === 'num2') return Number(v).toFixed(2);
      if (kind === 'num3') return Number(v).toFixed(3);
      if (kind === 'bool') return v ? '是' : '否';
      if (kind === 'yn') return v ? '已连接' : '未连接';
      return String(v);
    }
    function kvFmt(f, v) { return fmtBy(v, f.fmt); }
    function kvClass(f, v) {
      if (!f.dir) return '';
      return chgClass(v);
    }
    function cellFmt(r, c) { return fmtBy(getPath(r, c.k), c.fmt); }
    function cellDir(r, c) { return c.dir ? chgClass(getPath(r, c.k)) : ''; }
    const panelKpis = computed(() => {
      const def = panelDef.value;
      if (!def.kpis || !panelData.value) return [];
      return def.kpis.map(k => {
        const v = getPath(panelData.value, k.k);
        return { label: k.t, value: fmtBy(v, k.fmt), cls: k.dir ? chgClass(v) : '' };
      });
    });
    async function loadPanel() {
      const def = panelDef.value;
      panelData.value = null;
      error.value = '';
      if (!def.api) return;
      panelLoading.value = true;
      try { panelData.value = await api(def.api); }
      catch (e) { error.value = '数据加载失败：' + e.message; panelData.value = null; }
      finally { panelLoading.value = false; }
    }
    function goView(id) {
      view.value = id;
      error.value = '';
      panelData.value = null;
      if (id === 'overview') { loadOverview(); return; }
      if (id === 'news') { newsFeed.value = []; loadNewsFeed(); return; }
      if (id === 'data') { board.value = null; loadDataBoard(); return; }
      if (id === 'gold') { market.value = 'gold'; goldData.value = null; loadGold(); return; }
      if (id === 'account') { acct.value = null; loadAccountView(); return; }
      if (id === 'emwatch') { emwKey.value = ''; loadEmWatch('reset'); return; }
      if (id === 'empos') { emPos.value = null; emPosOpen.value = ''; loadEmPositionsView(); return; }
      if (id === 'emprofit') { empStats.value = null; loadEmProfit(); return; }
      if (id === 'fxpos') { fxPos.value = null; fxPosOpen.value = ''; loadFxPos(); return; }
      if (id === 'fxwatch') { fxWatch.value = null; fxWatchHint.value = ''; loadFxWatch(); return; }
      if (id === 'fxsim') { fxSim.value = null; loadFxSim(); return; }
      if (id === 'fxprofit') { fxProfit.value = null; loadFxProfit(); return; }
      if (id === 'emsim' || id === 'qmtsim' || id === 'qmtquote') { loadBridgeStatus(); loadPanel(); return; }
      if (isQuoteView.value) {
        market.value = id === 'futures' ? 'futures' : id;
        scope.value = 'all'; page.value = 1; keyword.value = '';
        futBoard.value = 'all';
        rows.value = []; limitUp.value = []; hotSectors.value = [];
        if (market.value === 'A股' || market.value === '美股') loadIndexStrip();
        loadQuotes();
        return;
      }
      // 其余均为子 tab 面板（含 stub 模块）
      loadPanel();
    }
    async function loadOverview() {
      error.value = '';
      ovLoading.value = !indexGroups.value.length;   // 首屏才出中央进度条，刷新不闪烁
      try { await _loadOverviewInner(); } finally { ovLoading.value = false; }
    }
    async function _loadOverviewInner() {
      // 有缓存先画（秒开），新值到了再覆盖
      const snap = localStorage.getItem('fh_overview_snap');
      if (snap) {
        try {
          const s = JSON.parse(snap);
          if (s.indexGroups) indexGroups.value = s.indexGroups;
          if (s.depth) Object.keys(s.depth).forEach(k => { depth[k] = s.depth[k]; });
          snapshotAt.value = s.at || '';
        } catch (e) { /* 坏快照忽略 */ }
      }
      try {
        const payload = await api('/api/news/finance');   // 顶层 {ok,cached,data:{markets:{cn,overseas}}}
        const m = (payload && payload.markets) || {};
        const cn = m.cn || [];
        const overseas = m.overseas || [];
        indexGroups.value = [
          { id: 'cn', label: 'A股', items: cn },
          { id: 'hk', label: '港股', items: overseas.filter(x => x.region === 'hk') },
          { id: 'us', label: '美股', items: overseas.filter(x => x.region === 'us') },
        ];
      } catch (e) { error.value = '指数概览加载失败：' + e.message; indexGroups.value = []; }
      // 三列深度面板：三个市场并发取，单个失败不影响其他
      await Promise.all(depthMarkets.map(async m => {
        try { const d = await api('/api/overview/depth?market=' + m.id); depth[m.id] = d || {}; }
        catch (e) { if (!Object.keys(depth[m.id] || {}).length) depth[m.id] = {}; }
      }));
      snapshotAt.value = '';
      try {
        localStorage.setItem('fh_overview_snap', JSON.stringify({
          at: new Date().toLocaleTimeString('zh-CN', { hour12: false }),
          indexGroups: indexGroups.value, depth: { cn: depth.cn, hk: depth.hk, us: depth.us },
        }));
      } catch (e) { /* 存储满忽略 */ }
    }

    // ---------- 加载 ----------
    async function loadIndices() {
      try { indices.value = await api('/api/indices'); } catch (e) { /* 指数非关键 */ }
    }
    async function loadWatchlist() {
      try { watchlist.value = await api('/api/watchlist') || []; } catch (e) { watchlist.value = []; }
    }
    async function loadQuotes() {
      loading.value = true; error.value = ''; rows.value = []; listTotal.value = null;
      try {
        const orderParam = sortOrder.value === 'asc' ? 'asc' : 'desc';
        // 后端认的市场名是「期货」，前端内部用 'futures' 作视图 id
        const mktParam = market.value === 'futures' ? '期货' : market.value;
        let path;
        if (market.value === '美股') {
          path = `/api/us/quotes?scope=all&page=${page.value}&page_size=${pageSize.value}&sort=${encodeURIComponent(sortKey.value)}&order=${orderParam}`;
        } else {
          const srvSort = (market.value === 'A股') ? (A_SRV_SORT[sortKey.value] || 'pct') : sortKey.value;
          path = `/api/quotes?market=${encodeURIComponent(mktParam)}&scope=${encodeURIComponent(scope.value)}&page=${page.value}&page_size=${pageSize.value}&sort=${encodeURIComponent(srvSort)}&order=${orderParam}`;
        }
        const d = await api(path);
        // 两种返回口径：A股/美股是 {items,total}，期货/港股/现货是扁平数组
        const list = Array.isArray(d) ? d : ((d && d.items) || []);
        rows.value = list;
        listTotal.value = (!Array.isArray(d) && d && d.total !== undefined) ? d.total : list.length;
        updatedAt.value = (d && d.ts ? String(d.ts).slice(11, 19) : '') || new Date().toLocaleTimeString('zh-CN');
        if (market.value === 'A股' && list.length) {
          loadQuoteExtras(list.map(r => String(r.symbol)));
          if (stockView.value === 'card') loadCardBars();
        }
      } catch (e) { error.value = '行情加载失败：' + e.message; }
      finally { loading.value = false; }
    }
    // 行业 / 类型 / 性质（/api/quotes/sectors）+ 近7日（/api/quotes/range）都是按当前页代码批量补，
    // 全市场 5000+ 只算不起，只在当前页（≤120 只）补，后端也做了上限。
    async function loadQuoteExtras(codes) {
      const needSec = codes.filter(c => sectorsMap[c] === undefined);
      for (let i = 0; i < needSec.length; i += 200) {
        const batch = needSec.slice(i, i + 200);
        try {
          const d = await api('/api/quotes/sectors?codes=' + encodeURIComponent(batch.join(',')));
          if (d) Object.assign(sectorsMap, d);
        } catch (_) { /* 拿不到就显示 —，不反复重试 */ }
        batch.forEach(c => { if (sectorsMap[c] === undefined) sectorsMap[c] = null; });
      }
      const needR7 = codes.filter(c => range7[c] === undefined);
      for (let i = 0; i < needR7.length; i += 100) {
        const batch = needR7.slice(i, i + 100);
        try {
          const d = await api('/api/quotes/range?codes=' + encodeURIComponent(batch.join(',')) + '&days=7');
          if (d) Object.assign(range7, d);
        } catch (_) { /* 同上 */ }
        batch.forEach(c => { if (range7[c] === undefined) range7[c] = null; });
      }
    }
    async function loadIndexStrip() {
      // 顶部公共指数栏：原版 #index-bar 是 A股/美股 共用一条（A股 上证/深证/创业板/恒生，
      // 美股 道指/纳指/标普500），切市场时换成对应那组，位置始终在最上面。
      if (market.value === '美股') {
        try {
          const d = await api('/api/us/indices');
          idxStrip.value = Array.isArray(d) ? d : ((d && d.items) || []);
        } catch (_) { idxStrip.value = []; }
        mktAmount.value = null;
        return;
      }
      try {
        const d = await api('/api/indices');
        idxStrip.value = Array.isArray(d) ? d : [];
      } catch (_) { idxStrip.value = []; }
      // 两市成交额：overview depth 的 breadth.amount（亿），服务端有缓存
      try {
        const dep = await api('/api/overview/depth?market=cn');
        const b = (dep && dep.data && dep.data.breadth) || (dep && dep.breadth) || null;
        mktAmount.value = b && b.amount != null ? b.amount : null;
      } catch (_) { mktAmount.value = null; }
    }
    // ---------- 板块气泡 ----------
    async function loadBubbleMeta() {
      if (bubble.meta.length) return;
      try {
        const d = await api('/api/sectors/meta?category=all');
        bubble.meta = (d && d.categories) ? d.categories : [];
      } catch (_) { bubble.meta = []; }
    }
    async function loadBubble() {
      bubble.loading = true; error.value = '';
      await loadBubbleMeta();
      try {
        const d = await api(`/api/sectors/aggregate?category=${encodeURIComponent(bubble.category)}`
          + `&sort=${encodeURIComponent(bubble.sort)}&limit=${bubble.limit}`);
        bubble.items = (d && d.items) || [];
        bubble.ts = (d && d.ts) || null;
        bubble.sel = null; bubble.cons = [];
        await nextTick();
        drawBubbleChart();
        // 打开就选成交额最大的那个，右侧直接有成分股（原版也是先选 items[0]）
        // 只有「自带 constituent_codes」的板块才自动选中：东财板块没有这个字段，
        // 成分股接口一次要 10s 上下、还常常回空 —— 自动拉会把首屏卡成转圈。
        const top = bubble.items.find(it => Array.isArray(it.constituent_codes) && it.constituent_codes.length);
        if (top) pickBubble(top);
      } catch (e) { error.value = '板块气泡加载失败：' + e.message; bubble.items = []; }
      finally { bubble.loading = false; }
    }
    function drawBubbleChart() {
      const el = document.getElementById('bubble-chart');
      if (!el || !window.echarts) return;
      if (!window._fhBubble || window._fhBubble.getDom() !== el) {
        if (window._fhBubble) window._fhBubble.dispose();
        window._fhBubble = echarts.init(el);
      }
      const items = bubble.items;
      const maxTurn = Math.max(...items.map(it => Number(it.turnover) || 0), 1);
      const colorOf = pct => {
        if (pct > 3) return '#e64545'; if (pct > 0) return '#f0855a';
        if (pct < -3) return '#1aab6a'; if (pct < 0) return '#4ec38a';
        return '#5b8def';
      };
      const axisColor = getComputedStyle(document.documentElement).getPropertyValue('--text3').trim() || '#8a93a0';
      const splitColor = getComputedStyle(document.documentElement).getPropertyValue('--border').trim() || '#e6e9ef';
      window._fhBubble.setOption({
        animation: false,
        grid: { left: 56, right: 44, top: 34, bottom: 46 },
        tooltip: {
          backgroundColor: 'rgba(20,24,34,.9)', borderWidth: 0, textStyle: { color: '#fff', fontSize: 11 },
          formatter: p => {
            const d = p.data.raw;
            return `<b>${d.name}</b><br/>分类：${d.category_label || ''}<br/>热度：${Number(d.heat || 0).toFixed(1)}`
              + `<br/>成交额：${_big(d.turnover)}<br/>涨跌幅：${pct(d.change_pct)}`
              + `<br/>上涨/下跌：${d.up_count || 0}/${d.down_count || 0}<br/>点击查看成分股`;
          },
        },
        xAxis: {
          type: 'value', name: '阶段涨跌幅', nameLocation: 'middle', nameGap: 28,
          nameTextStyle: { color: axisColor, fontSize: 10 },
          axisLabel: { formatter: v => v + '%', color: axisColor, fontSize: 10 },
          splitLine: { lineStyle: { color: splitColor } },
        },
        yAxis: {
          type: 'value', name: '综合热度', min: 0, max: 100, nameTextStyle: { color: axisColor, fontSize: 10 },
          axisLabel: { color: axisColor, fontSize: 10 }, splitLine: { lineStyle: { color: splitColor } },
        },
        series: [{
          type: 'scatter',
          data: [...items].sort((a, b) => (b.turnover || 0) - (a.turnover || 0)).map((it, idx) => ({
            name: it.name,
            value: [Number(it.stage_pct != null ? it.stage_pct : it.change_pct) || 0, Number(it.heat) || 0, Number(it.turnover) || 0],
            raw: it,
            // 只常显成交额最大那一个的名字，其余悬停看（全标会叠成一团）
            label: { show: idx === 0, position: 'top', distance: 3 },
          })),
          symbolSize: v => 10 + Math.sqrt((v[2] || 0) / maxTurn) * 40,
          itemStyle: {
            color: p => colorOf(Number(p.data.raw.change_pct) || 0),
            opacity: 0.75, borderColor: 'rgba(255,255,255,.3)', borderWidth: 1,
          },
          label: { show: true, formatter: p => p.data.raw.name, color: axisColor, fontSize: 9.5 },
          labelLayout: { hideOverlap: true },
          emphasis: {
            itemStyle: { opacity: 1 },
            label: { show: true, formatter: p => p.data.raw.name, color: axisColor, fontSize: 10 },
          },
        }],
      });
      window._fhBubble.off('click');
      window._fhBubble.on('click', p => {
        const raw = p && p.data && p.data.raw;
        if (raw) pickBubble(raw);
      });
    }
    async function pickBubble(raw) {
      bubble.sel = raw; bubble.cons = []; bubble.consErr = ''; bubble.consLoading = true;
      try {
        const sid = raw.id || raw.code;
        const d = await apiWithTimeout('/api/sectors/constituents?sector_id=' + encodeURIComponent(sid), 25000);
        bubble.cons = (d && d.items) || [];
        if (bubble.cons.length) bubble.cons.sort((a, b) => Number(b.change_pct) - Number(a.change_pct));
        else bubble.consErr = (d && d.provider === 'finacal_local')
          ? '本地快照没有该板块的成分股明细' : '东财成分股接口本轮返回空（个别板块会这样）· 换一个板块或稍后重试';
      } catch (e) {
        bubble.cons = [];
        bubble.consErr = /abort/i.test(String(e && e.name)) || /aborted/i.test(String(e && e.message))
          ? '成分股接口超时（东财大板块要几十秒）· 稍后点「↻ 刷新」重试，或换小一点的板块'
          : '成分股加载失败：' + (e && e.message ? e.message : e);
      }
      finally { bubble.consLoading = false; }
    }

    // ---------- 指数条 / 气泡页的展示计算 ----------
    const bubbleCatLabel = computed(() => {
      const c = bubble.meta.find(x => x.id === bubble.category);
      return c ? c.label : (bubble.category || '全部板块');
    });
    // 汇总当前气泡集合的资金流与涨跌家数（板块级，不与个股混算）
    const bubbleFlow = computed(() => {
      const list = bubble.items || [];
      return {
        net: list.reduce((a, it) => a + (Number(it.net_inflow) || 0), 0),
        up: list.reduce((a, it) => a + (Number(it.up_count) || 0), 0),
        down: list.reduce((a, it) => a + (Number(it.down_count) || 0), 0),
      };
    });
    const bubbleTs = computed(() => {
      const t = bubble.ts;
      if (!t) return '';
      return new Date(t * 1000).toLocaleTimeString('zh-CN', { hour12: false }).slice(0, 5) + ' 聚合';
    });
    /** 卡片头板块角标（与表格「板块」列同一套 id） */
    function cardBoard(r) {
      const b = r.board || boardOf(r.symbol);
      return (b && b !== 'other') ? b : '';
    }
    /** 涨跌额文本（接口没给就自己算） */
    function chgAmtTxt(r) {
      const v = r.change_amt != null ? Number(r.change_amt)
        : (r.price != null && r.prev_close ? Number(r.price) - Number(r.prev_close) : null);
      if (v == null || Number.isNaN(v)) return '—';
      return (v > 0 ? '+' : '') + v.toFixed(2);
    }
    async function loadCardBars() {
      const codes = filteredRows.value.slice(0, pageSize.value).map(r => String(r.symbol))
        .filter(c => !cardBars[c]);
      for (let i = 0; i < codes.length; i += 20) {
        const batch = codes.slice(i, i + 20);
        try {
          const d = await api('/api/kline/bars?codes=' + encodeURIComponent(batch.join(',')) + '&days=30');
          batch.forEach(c => {
            const bars = d && d[c];
            cardBars[c] = Array.isArray(bars) && bars.length
              ? bars.map(b => [b.date, Number(b.close)]) : null;
          });
        } catch (_) { batch.forEach(c => { cardBars[c] = null; }); }
      }
      await nextTick();
      drawCardSparks();
    }
    function drawCardSparks() {
      if (!window.echarts || stockView.value !== 'card') return;
      if (window._fhCardCharts) { window._fhCardCharts.forEach(c => c.dispose()); }
      const charts = [];
      document.querySelectorAll('.stock-card .sc-spark').forEach(el => {
        const card = el.closest('.stock-card');
        const code = card && card.dataset.symbol;
        const bars = code ? cardBars[code] : null;
        if (!bars || bars.length < 2) {
          el.innerHTML = '<span class="sc-nochart">暂无 K 线</span>';
          return;
        }
        const first = bars[0][1], last = bars[bars.length - 1][1];
        const up = last >= first;
        const col = up ? getComputedStyle(document.documentElement).getPropertyValue('--up').trim() || '#e64545'
                       : getComputedStyle(document.documentElement).getPropertyValue('--down').trim() || '#1aab6a';
        const inst = echarts.init(el);
        inst.setOption({
          animation: false,
          grid: { left: 2, right: 2, top: 6, bottom: 2 },
          xAxis: { type: 'category', show: false, data: bars.map(b => b[0]), boundaryGap: false },
          yAxis: { type: 'value', show: false, scale: true, min: v => v.min, max: v => v.max },
          series: [{
            type: 'line', data: bars.map(b => b[1]), smooth: false, symbol: 'none',
            lineStyle: { width: 1.4, color: col },
            areaStyle: { color: col, opacity: 0.08 },
          }],
        });
        charts.push(inst);
      });
      window._fhCardCharts = charts;
    }
    function toggleStockView() {
      stockView.value = stockView.value === 'card' ? 'table' : 'card';
      try { localStorage.setItem('fh_stock_view', stockView.value); } catch (_) {}
      if (stockView.value === 'card') loadCardBars();
    }
    /** 元 → 亿/万（板块成交额、资金净流入） */
    function amtYi(v) {
      if (v == null || Number.isNaN(Number(v))) return '—';
      const n = Number(v);
      if (Math.abs(n) >= 1e8) return (n / 1e8).toFixed(2) + '亿';
      if (Math.abs(n) >= 1e4) return (n / 1e4).toFixed(2) + '万';
      return n.toFixed(0);
    }
    /** 指数点位：统一 2 位小数 */
    function fmtIdx(v) {
      return v == null || Number.isNaN(Number(v)) ? '—' : Number(v).toFixed(2);
    }
    /** 两市成交额：后端 breadth.amount 已经是「亿」，别再除一次 */
    function mktAmtTxt(v) {
      return v == null || Number.isNaN(Number(v)) ? '—' : Number(v).toFixed(0) + ' 亿';
    }
    async function loadFeature() {
      if (scope.value === 'sector_bubbles') { loadBubble(); return; }
      loading.value = true; error.value = '';
      try {
        if (scope.value === 'limit_up') await loadLimitUp();
        else if (scope.value === 'hot_sector') await loadHotSectors();
        else if (scope.value === 'dividend') await loadDividend();
        else if (scope.value === 'recommend') await loadRecommend();
      } catch (e) { error.value = '数据加载失败：' + e.message; }
      finally { loading.value = false; }
    }
    async function loadLimitUp() {
      const d = await api('/api/limit_up');
      limitUp.value = Array.isArray(d) ? d : ((d && d.items) || []);
      luFetchedAt.value = new Date().toLocaleTimeString('zh-CN', { hour12: false });
    }
    async function loadHotSectors() {
      const d = await api('/api/hot_sectors');
      hotSectors.value = Array.isArray(d) ? d : ((d && d.items) || []);
      hsOpen.value = ''; hsCons.value = [];
    }
    async function loadDividend() {
      const d = await api('/api/em/dividend');
      divData.value = (d && d.rows) ? d : null;
    }
    async function loadRecommend() {
      if (recView.value === 'today') recData.today = await api('/api/recommendations');
      else if (recView.value === 'eval') recData.eval = await api('/api/recommendations/eval?days=30');
      else recData.factors = await api('/api/recommendations/factors');
    }
    function recSetView(v) {
      if (!['today', 'eval', 'factors'].includes(v) || recView.value === v) return;
      recView.value = v;
      loadRecommend();
    }
    // 板块行 → 展开/收起该板块成分股（手风琴，一次只开一个）
    async function toggleHsRow(s) {
      const key = String(s.symbol || '');
      if (hsOpen.value === key) { hsOpen.value = ''; hsCons.value = []; return; }
      hsOpen.value = key; hsCons.value = []; hsConsLoading.value = true;
      try {
        const d = await apiWithTimeout('/api/sectors/constituents?sector_id=' + encodeURIComponent(key), 25000);
        hsCons.value = (d && (d.items || Array.isArray(d) ? (d.items || d) : [])) || [];
      } catch (e) { hsCons.value = []; }
      finally { hsConsLoading.value = false; }
    }
    async function loadGold() {
      loading.value = true; error.value = '';
      try {
        const d = await api('/api/gold/dashboard');
        goldData.value = (d && d.metals) ? d : null;
        if (!goldMetals.value.length && !goldData.value) throw new Error('接口未返回 metals');
        const keys = goldMetals.value.map(m => m.key);
        if (keys.length && !keys.includes(goldMetal.value)) goldMetal.value = keys[0];
        await nextTick();
        drawGoldSparks();
      } catch (e) { error.value = '贵金属数据加载失败：' + e.message; }
      finally { loading.value = false; }
    }
    // 切金属 tab：不发请求，只重画（与后端 20s 缓存错开）
    async function switchMetal(key) {
      if (!key || key === goldMetal.value) return;
      goldMetal.value = key;
      disposeGoldSparks();
      await nextTick();
      drawGoldSparks();
    }
    // ---------- 卡片迷你分时线（复刻原版 _loadSparks / _drawSpark）----------
    let _goldSparks = [];
    let _goldSeq = 0;
    function disposeGoldSparks() {
      _goldSparks.forEach(c => { try { c.dispose(); } catch (_) {} });
      _goldSparks = [];
    }
    function _drawGoldSpark(el, points, pct) {
      if (!el || !window.echarts || !points || points.length < 2) return;
      const up = (pct || 0) > 0;
      const color = (pct || 0) > 0 ? '#e64545' : ((pct || 0) < 0 ? '#1aab6a' : '#8a93a0');
      const prices = points.map(p => p[1]);
      const base = prices[0];
      const inst = echarts.init(el);
      inst.setOption({
        animation: false,
        grid: { left: 0, right: 0, top: 4, bottom: 2 },
        xAxis: { type: 'category', show: false, boundaryGap: false, data: points.map((_, i) => i) },
        yAxis: { type: 'value', show: false, scale: true },
        tooltip: {
          trigger: 'axis', confine: true,
          backgroundColor: 'rgba(20,24,34,.88)', borderWidth: 0,
          textStyle: { color: '#fff', fontSize: 11 },
          formatter: ps => (ps && ps[0] ? `${points[ps[0].dataIndex][0]}　${fmt(ps[0].data)}` : ''),
        },
        series: [{
          type: 'line', data: prices, symbol: 'none', smooth: false,
          lineStyle: { width: 1.4, color },
          areaStyle: { color: { type: 'linear', x: 0, y: 0, x2: 0, y2: 1, colorStops: [
            { offset: 0, color: up ? 'rgba(226,59,82,.18)' : 'rgba(18,163,106,.18)' },
            { offset: 1, color: 'rgba(0,0,0,0)' },
          ] } },
          markLine: { silent: true, symbol: 'none', lineStyle: { color, type: 'dashed', width: 1, opacity: .45 }, label: { show: false }, data: [{ yAxis: base }] },
        }],
      });
      _goldSparks.push(inst);
    }
    async function drawGoldSparks() {
      disposeGoldSparks();
      const cards = goldCards.value;
      if (!cards.length) return;
      const seq = ++_goldSeq;
      // 京东积存金 Au9999：分时在 dashboard 的 jd_gold.series 里，本地直接画，省一次请求
      const jd = goldData.value && goldData.value.jd_gold;
      if (jd && Array.isArray(jd.series) && jd.series.length > 1) {
        const pts = jd.series.slice(-240).map(p => [p.t, p.price]);
        const spot0 = cards.find(c => String(c.symbol || '') === 'Au9999') || {};
        document.querySelectorAll('.gold-spark[data-spark="Au9999"]')
          .forEach(el => _drawGoldSpark(el, pts, spot0.change_pct));
      }
      const codes = cards.map(q => String(q.symbol || ''))
        .filter(c => /^(hf_|nf_)/.test(c) || /-jcj$/.test(c));
      if (goldCur.value && goldCur.value.key === 'silver') codes.push('RATIO');
      if (!codes.length) return;
      let d;
      try { d = await api('/api/gold/spark?codes=' + encodeURIComponent(codes.join(','))); }
      catch (_) { return; }
      if (seq !== _goldSeq) return;
      const map = (d && d.data) ? d.data : d;
      codes.forEach(code => {
        const item = map && map[code];
        const pts = item && item.points;
        if (!pts || pts.length < 2) return;
        const el = document.querySelector(`.gold-spark[data-spark="${CSS.escape(code)}"]`);
        if (!el) return;
        let pct = 0;
        if (code === 'RATIO') pct = pts[pts.length - 1][1] - pts[0][1];
        else { const q = cards.find(c => String(c.symbol || '') === code); pct = q ? q.change_pct : 0; }
        _drawGoldSpark(el, pts, pct);
      });
    }
    // 贵金属点开详情：hf_/nf_/Au9999/*-jcj 都有日 K，走同一套 K 线弹窗
    function openMetal(code, name) {
      const sym = String(code || '');
      const canDetail = /^(hf_|nf_)/.test(sym) || sym === 'Au9999' || /-jcj$/.test(sym) || sym === 'RATIO';
      if (canDetail) openKline(sym, name || sym);
    }
    function loadAll() {
      error.value = '';
      loadIndices(); loadWatchlist();
      if (view.value === 'overview') { loadOverview(); return; }
      if (view.value === 'news') { loadNewsFeed(); return; }
      if (view.value === 'data') { loadDataBoard(); return; }
      if (view.value === 'gold') { loadGold(); return; }
      if (view.value === 'account') { loadAccountView(); return; }
      if (view.value === 'emwatch') { loadEmWatch(); return; }
      if (view.value === 'empos') { loadEmPositionsView(); return; }
      if (view.value === 'emprofit') { loadEmProfit(); return; }
      if (view.value === 'fxpos') { loadFxPos(); return; }
      if (view.value === 'fxwatch') { loadFxWatch(); return; }
      if (view.value === 'fxsim') { loadFxSim(); return; }
      if (view.value === 'fxprofit') { loadFxProfit(); return; }
      if (isQuoteView.value) {
        // 指数栏是页面最顶部的公共条，A股/美股 任何子页（含涨停板/红利/气泡）都要有
        if (market.value === 'A股' || market.value === '美股') loadIndexStrip();
        if (isTableScope.value) loadQuotes();
        else loadFeature();
        return;
      }
      loadPanel();
    }
    function switchMarket(m) {
      market.value = m; scope.value = 'all'; page.value = 1; keyword.value = '';
      rows.value = []; limitUp.value = []; hotSectors.value = [];
      loadAll();
    }
    function switchScope(s) {
      if (scope.value === s && ['limit_up', 'hot_sector', 'dividend', 'recommend', 'sector_bubbles'].includes(s)) {
        loadFeature();      // 再点一次当前 tab = 刷新（原版行为）
        return;
      }
      scope.value = s; page.value = 1; rows.value = []; keyword.value = '';
      hsOpen.value = ''; hsCons.value = [];
      if (s === 'recommend' && !recData.today) recView.value = 'today';
      loadAll();
    }
    function reload() { page.value = 1; loadAll(); }
    function toggleOrder() { sortOrder.value = sortOrder.value === 'desc' ? 'asc' : 'desc'; reload(); }
    // A股 列 key → 后端 _SINA_SORT 的列 id（两套命名不同，传错后端会静默按默认序返回）
    const A_SRV_SORT = {
      symbol: 'code', name: 'name', price: 'price', change_pct: 'pct', change_amt: 'chg',
      open: 'open', high: 'high', low: 'low', volume: 'vol', amount: 'amount',
      turnover_rate: 'turn', pe: 'pe', mkt_cap: 'mcap', circ_mc: 'fmcap', pb: 'pb',
    };
    // 只能页内排的列：板块/行业/类型/性质/振幅/量比/近7日（后端排行接口没这些字段）
    const A_LOCAL_SORT = new Set(['board', 'industry', 'kind', 'tpos', 'amplitude', 'vol_ratio', 'd7']);
    function aLocalSortVal(r, k) {
      switch (k) {
        case 'board': return BOARD_FULL[r.board || boardOf(r.symbol)] || '';
        case 'industry': { const sv = sectorsMap[r.symbol]; return (sv && sv.ind) || null; }
        case 'kind': return KIND_TXT[kindOf(r.symbol)];
        case 'tpos': return kindOf(r.symbol) === 'stock' ? 'T+1' : null;
        case 'amplitude': return ampOf(r);
        case 'vol_ratio': return r.vol_ratio == null ? null : Number(r.vol_ratio);
        case 'd7': { const v = range7[r.symbol]; return typeof v === 'number' ? v : null; }
        default: return r[k] == null ? null : r[k];
      }
    }
    function sortBy(k) {
      if (sortKey.value === k) toggleOrder();
      else {
        sortKey.value = k; sortOrder.value = 'desc';
        // 本地列不需要重拉整页（数据已经在手上），直接翻转排序即可
        if (!(market.value === 'A股' && A_LOCAL_SORT.has(k))) reload();
      }
    }
    function goPage(p) { page.value = p; loadAll(); }
    let searchTimer = null;
    function onSearch() {
      clearTimeout(searchTimer);
      searchTimer = setTimeout(() => { page.value = 1; }, 200); // 仅前端过滤，重置页码即可
    }
    function toggleWatchOnly() { watchOnly.value = !watchOnly.value; }

    // ---------- K线 ----------
    async function openKline(symbol, name) {
      if (!symbol) return;
      detail.open = true; detail.symbol = symbol; detail.name = name || symbol;
      detail.days = 30; detail.price = ''; detail.pct = 0;
      await loadKline();
    }
    async function loadKline() {
      if (!detail.symbol) return;
      try {
        const url = detail.days <= 5
          ? `/api/kline/intraday?symbol=${encodeURIComponent(detail.symbol)}&days=${detail.days}`
          : `/api/kline?symbol=${encodeURIComponent(detail.symbol)}&days=${detail.days}`;
        const bars = await api(url) || [];
        detail.bars = bars;
        detail.labels = bars.map(b => String(b.date || '').slice(5, 16));
        const closes = bars.map(b => Number(b.close));
        if (closes.length) {
          detail.price = fmt(closes[closes.length - 1]);
          const first = closes[0];
          detail.pct = first ? (closes[closes.length - 1] - first) / first * 100 : 0;
        }
        detail.ma5 = closes.map((_, i) => i < 4 ? null : closes.slice(i - 4, i + 1).reduce((a, b) => a + b, 0) / 5);
        detail.ma10 = closes.map((_, i) => i < 9 ? null : closes.slice(i - 9, i + 1).reduce((a, b) => a + b, 0) / 10);
        await nextTick(); drawKline();
      } catch (e) { error.value = 'K线加载失败：' + e.message; }
    }
    function drawKline() {
      const el = document.getElementById('kline-chart');
      if (!el || !window.echarts) return;
      if (!window._fhChart || window._fhChart.getDom() !== el) {
        if (window._fhChart) window._fhChart.dispose();
        window._fhChart = echarts.init(el, theme.value === 'dark' ? 'dark' : null);
      }
      const bars = detail.bars;
      const up = getComputedStyle(document.documentElement).getPropertyValue('--up').trim() || '#e64545';
      const down = getComputedStyle(document.documentElement).getPropertyValue('--down').trim() || '#1aab6a';
      const body = bars.map(b => [Number(b.open), Number(b.close), Number(b.low), Number(b.high)]);
      window._fhChart.setOption({
        animation: false,
        grid: [{ left: 55, right: 16, top: 24, height: '58%' }, { left: 55, right: 16, top: '76%', height: '16%' }],
        xAxis: [
          { type: 'category', data: detail.labels, gridIndex: 0, axisLabel: { show: false } },
          { type: 'category', data: detail.labels, gridIndex: 1 },
        ],
        yAxis: [
          { scale: true, gridIndex: 0, splitLine: { lineStyle: { opacity: .15 } } },
          { scale: true, gridIndex: 1, splitLine: { show: false } },
        ],
        series: [
          { type: 'candlestick', data: body, xAxisIndex: 0, yAxisIndex: 0,
            itemStyle: { color: up, color0: down, borderColor: up, borderColor0: down } },
          { type: 'line', data: detail.ma5, xAxisIndex: 0, yAxisIndex: 0, smooth: true, showSymbol: false, lineStyle: { width: 1, color: '#f5a623' }, name: 'MA5' },
          { type: 'line', data: detail.ma10, xAxisIndex: 0, yAxisIndex: 0, smooth: true, showSymbol: false, lineStyle: { width: 1, color: '#2f6fed' }, name: 'MA10' },
          { type: 'bar', data: bars.map(b => ({ value: Number(b.volume), itemStyle: { color: Number(b.close) >= Number(b.open) ? up : down } })), xAxisIndex: 1, yAxisIndex: 1 },
        ],
      }, true);
    }

    function toggleTheme() {
      theme.value = theme.value === 'dark' ? 'light' : 'dark';
      localStorage.setItem('fh_theme', theme.value);
      applyTheme(); if (detail.open) nextTick(drawKline);
    }
    function applyTheme() { document.documentElement.dataset.theme = theme.value; }

    watch(theme, () => { if (window._fhChart) window._fhChart.dispose(); window._fhChart = null; });

    onMounted(() => {
      applyTheme();
      clock.value = new Date().toLocaleTimeString('zh-CN', { hour12: false });
      setInterval(() => { clock.value = new Date().toLocaleTimeString('zh-CN', { hour12: false }); }, 1000);
      // 探活（直读 /api/health 的 body，503 也带 upstream_ok，用 api() 会先抛掉）
      const probe = (autoReload) => {
        fetch('/api/health').then(r => r.json()).then(d => {
          const ok = !!d.upstream_ok;
          const wasOk = upstreamOk.value;
          upstreamOk.value = ok;
          upstreamDown.value = !ok;
          // 从「没起来」恢复到「起来了」：自动把首屏没拉到的那几块补上
          if (ok && !wasOk && autoReload) { loadAll(); loadPortfolio(); if (view.value === 'overview') loadOverview(); }
        }).catch(() => { upstreamOk.value = false; });
      };
      probe(false);
      loadAll(); loadPortfolio();
      // 5s 一次：下游服务冷启只要十几秒，之前 30s 一次会让人盯着报错干等
      setInterval(() => probe(true), 5000);
      setInterval(() => { if (view.value === 'overview') { loadOverview(); loadPortfolio(); } }, 30000);
    });

    return {
      theme, clock, sideNav, view, sideFold, currentNavLabel, market, scope, scopesForMarket,
      indexGroups, depthMarkets, depth, rows, snapshotAt, idxDetail,
      emPositions, portfolioCols, portfolioNote, usBest, usWorst, allHoldings, holdingsByMarket, pfAna,
      shortDate, shortName, fmt2, fmtAmount, fmtYi, ratio, sparkPoints, sparkBars, sparkColor, breadthPct,
      openIndexDetail, goView, loadOverview, loadPortfolio,
      isQuoteView, panelDef, panelData, panelLoading, panelKpis, panelAlertText, loadPanel,
      futBoard, futBoards, futLeaders,
      getPath, kvFmt, kvClass, cellFmt, cellDir,
      newsRegion, newsFeed, newsFlash, newsLoading, NEWS_REGIONS, switchNewsRegion, newsSrcClass, plainText,
      board, dataSources, boardLoading, boardGroups, loadDataBoard,
      indices,
      limitUp, hotSectors, watchlist,
      isFeatureScope, LU_COLS, DIV_COLS, HS_COLS, REC_COLS, REC_EVAL_COLS, REC_FACTOR_COLS,
      featSort, featSortBy, featCell, featSortVal, luStats, luRows, hsRows,
      divData, divBand, divBands, divRows, divBandOf, luFetchedAt,
      hsOpen, hsCons, hsConsLoading, toggleHsRow,
      idxStrip, mktAmount, loadIndexStrip, cellHtml, p2, amtYi, fmtIdx, mktAmtTxt,
      stockView, toggleStockView, cardBoard, chgAmtTxt, cardBars, boardOf, BOARD_TXT,
      acct, acctStat, acctLoading, loadAccountView, tsLabel, ageDays, money2, signedMoney, numN,
      emHeat, qmtView,
      posDetail, fracPct, stateTxt, monthTxt,
      emwGroups, emwKey, emwLoading, emwKw, emwCur, emwRows, loadEmWatch,
      emPos, emPosLoading, emPosErr, emPosOpen, emPosSum, loadEmPositionsView, toggleEmPos,
      empStats, empSeries, empGran, empMode, empView, empLoading, empNote, loadEmProfit,
      switchEmpMode, switchEmpGran, switchEmpView, bridgeSt, loadBridgeStatus,
      fxPos, fxPosLoading, fxPosOpen, loadFxPos, toggleFxPos, fxPosDetail, fxDp, fxNum, fxSgn, fxBig,
      fxPosMulti, fxPosSum, fxPosNotes,
      fxWatch, fxWatchLoading, fxWatchInput, fxWatchHint, loadFxWatch, addFxWatch, delFxWatch,
      fxSim, fxSimLoading, fxSimDetail, loadFxSim, createFxSim, fxSimPart,
      fxProfit, fxProfitLoading, loadFxProfit, fxProfitCalc, fxCurBadge, fxKlineSym, fxNoKlineWhy, fxShareOf,
      FX_MKT_TXT,
      bubble, loadBubble, pickBubble, bubbleCatLabel, bubbleFlow, bubbleTs,
      recView, recData, recSetView, recItems, recStaleDays, recEval, recFactors, loadFeature,
      goldData, goldMetal, goldMetals, goldCur, goldCards, goldTs, goldRatio,
      switchMetal, openMetal, gfmt, gtime,
      keyword, sortKey, sortOrder, colsLevel, page, pages, listTotal, updatedAt,
      loading, error, upstreamOk, upstreamDown, watchOnly, columns, isTableScope, filteredRows, busy, progressPct,
      detail, klineRanges,
      fmt, pct, chgClass, fmtVol, fmtMoney, cellText, cellClass, isWatch, toggleWatch,
      loadAll, switchMarket, switchScope, reload, toggleOrder, sortBy, goPage, onSearch,
      toggleWatchOnly, openKline, loadKline, toggleTheme,
    };
  },
}).mount('#app');
