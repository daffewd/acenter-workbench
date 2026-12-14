# -*- coding: utf-8 -*-
"""LLM 辅助：把涨停预测结构化数据交给大模型生成自然语言解读。

独立于 Flask，供 routes.limit_up_predictor（预测清单/正确率推送）与
routes.llm（/api/llm/interpret）共用。底层调用 backend/llm_client.py
（读工作台 data/setting/llm.json 的 apps.finacal，渠道与模型在设置页统一分配）。
"""
from llm_client import chat, chat_chain, current_target

DEFAULT_TOP_K = 15
DEFAULT_MAX_TOKENS = 1800
DEFAULT_TEMPERATURE = 0.6


def build_interpret_prompt(predict_date, target_date, summary):
    """把预测结构化数据拼成给大模型的解读提示词。

    summary: list[{"strategy": "s1", "stocks":[{"symbol","name","score"}]}]
    """
    lines = []
    lines.append(f"你是 A 股涨停板策略分析师。以下是 {predict_date} 生成的涨停预测"
                 f"（目标交易日 {target_date or '未知'}）。")
    lines.append(f"共 {len(summary)} 个策略，每个策略前排标的信息如下（score 为模型综合得分）：\n")
    for item in summary:
        lines.append(f"【策略 {item['strategy']}】")
        for st in item["stocks"]:
            name = st.get("name") or ""
            lines.append(f"  {st['symbol']} {name} (score={st['score']})")
        lines.append("")
    lines.append("请基于上述数据，用简体中文给出一段专业、客观的解读，包含：")
    lines.append("1) 当日预测整体情绪与资金倾向；")
    lines.append("2) 各策略前排标的的共性特征（板块/题材/形态）；")
    lines.append("3) 值得重点关注的标的（综合多策略重合度与得分）；")
    lines.append("4) 风险提示（非投资建议）。")
    lines.append("控制在 400 字以内，分点清晰。")
    return "\n".join(lines)


def interpret_predictions(conn, predict_date, provider=None,
                          model=None, top_k=DEFAULT_TOP_K,
                          max_tokens=DEFAULT_MAX_TOKENS, temperature=DEFAULT_TEMPERATURE):
    """对指定预测批次生成 AI 解读文本。异常由调用方捕获处理。

    Args:
        conn: sqlite 连接
        predict_date: 预测批次日期（str）
        provider/model: LLM 渠道与模型；不传则用设置页为金融看板分配的那一组
        top_k: 每个策略取前排数量
        max_tokens: 生成长度上限
    Returns:
        str: 模型生成的简体中文解读（已 strip）
    """
    if not provider or not model:
        cur_prov, cur_model, _ = current_target()
        provider = provider or cur_prov
        model = model or cur_model
    target_row = conn.execute(
        "SELECT target_date FROM limit_up_predictions WHERE predict_date=? "
        "ORDER BY target_date LIMIT 1", (predict_date,)).fetchone()
    target_date = target_row[0] if target_row else None

    summary = []
    for sid in ("s1", "s2", "s3", "s4", "s5"):
        rows = conn.execute(
            "SELECT symbol, name, score FROM limit_up_predictions "
            "WHERE predict_date=? AND strategy=? ORDER BY score DESC LIMIT ?",
            (predict_date, sid, top_k)).fetchall()
        if rows:
            summary.append({"strategy": sid, "stocks": [
                {"symbol": r[0], "name": r[1], "score": round(r[2], 3)} for r in rows
            ]})
    if not summary:
        raise RuntimeError("该批次无预测记录，无法解读")

    prompt = build_interpret_prompt(predict_date, target_date, summary)
    return chat([{"role": "user", "content": prompt}],
                model=model, provider=provider, source="interpret",
                temperature=temperature, max_tokens=max_tokens).strip()


# ════════════════════════════════════════════════════════════
# 个股持仓复盘：结合「东财真实成交流水」让模型做行为复盘
# ════════════════════════════════════════════════════════════

STOCK_MAX_TOKENS = 4000       # 🔴 推理模型会先烧 reasoning：实测 1400 里 831 是 reasoning，
                              # 正文到 1400 就 finish_reason=length 被截成半句话
STOCK_RETRY_TOKENS = 6500     # 首次疑似截断时加预算重来一次
STOCK_TEMPERATURE = 0.4
RECENT_TRADES = 12
_DISCLAIMER = '不构成投资建议'
LAST_PROVIDER = ''            # 上一次 analyze_stock 实际生效的渠道（排障/回显用）


def _money(v, nd=2):
    if v is None:
        return '—'
    return '{:,.{nd}f}'.format(v, nd=nd)


def _signed(v, nd=2):
    if v is None:
        return '—'
    return ('+' if v > 0 else '') + '{:,.{nd}f}'.format(v, nd=nd)


def build_stock_prompt(ctx, name=''):
    """把 analyze_context 的结果拼成「持仓复盘」提示词。

    🔴 必须把三个口径写清楚，否则模型会把东财的摊薄成本当成买入均价，
    直接照 -43% 得出「深度套牢」的错误结论（601288 实测就是这样）。
    """
    s = ctx.get('summary') or {}
    pos = ctx.get('position') or {}
    b, sl = s.get('buy') or {}, s.get('sell') or {}
    code = ctx.get('code') or ''
    label = ('%s %s' % (code, name)).strip()

    L = []
    L.append('你是 A 股持仓复盘分析师。下面是这位用户在东方财富账户里**这一只股票的真实历史成交**，'
             '请基于数据做行为复盘与持仓判断。')
    L.append('')
    L.append('【标的】%s' % label)
    if pos:
        L.append('【当前持仓】%s 股；东财显示成本价 %s 元 —— ⚠️ 这是**摊薄成本**'
                 '（已把历史卖出的盈亏摊到剩余持仓上），**不等于**买入均价 %s 元。'
                 % (_money(pos.get('qty'), 0), _money(pos.get('cost'), 3),
                    _money(b.get('avg_price'), 4)))
        L.append('    现价 %s 元，持仓市值 %s 元；东财显示持仓盈亏 %s 元（%s%%）'
                 % (_money(pos.get('price'), 3), _money(ctx.get('mkt_value'), 2),
                    _signed(pos.get('pnl')), _money(pos.get('pct'), 2)))
    else:
        L.append('【当前持仓】无（该标的当前不在持仓列表里，可能是已清仓的标的）')

    L.append('【历史交易概况】%s ~ %s，共 %s 笔流水；%s'
             % (s.get('first_date') or '—', s.get('last_date') or '—',
                s.get('total_count') or ctx.get('total') or 0, s.get('pattern') or ''))
    L.append('    买入 %s 笔 / %s 股，成交额 %s 元，买入均价 %s，费用 %s 元'
             % (b.get('count', 0), _money(b.get('qty'), 0), _money(b.get('amount')),
                _money(b.get('avg_price'), 4), _money(b.get('fee'))))
    L.append('    卖出 %s 笔 / %s 股，成交额 %s 元，卖出均价 %s，费用 %s 元'
             % (sl.get('count', 0), _money(sl.get('qty'), 0), _money(sl.get('amount')),
                _money(sl.get('avg_price'), 4), _money(sl.get('fee'))))
    L.append('    累计分红 %s 元；累计费用 %s 元'
             % (_money((s.get('dividend') or {}).get('amount')),
                _money(s.get('fee_total'))))
    if ctx.get('realized_est') is not None:
        L.append('    已实现盈亏（估算）= 卖出额 - 卖出股数×买入均价 - 卖出费用 = %s 元'
                 % _signed(ctx['realized_est']))
    if ctx.get('total_pnl') is not None:
        L.append('    现金流口径的真实累计盈亏（当前市值 + 累计卖出 - 累计买入 - 费用 + 分红）= %s 元'
                 % _signed(ctx['total_pnl']))

    # 只挑买卖成交给模型看：股息红利差异扣税一天能刷十几条，会把真正的手速/节奏淹没
    recs = [r for r in (ctx.get('records') or [])
            if r.get('kind') in ('buy', 'sell')][:RECENT_TRADES]
    if recs:
        L.append('【最近 %d 笔买卖成交】（时间 类型 数量 成交价 金额）' % len(recs))
        for r in recs:
            L.append('    %s %s  %s  %s股  %s  %s元'
                     % (r.get('date'), r.get('time') or '', r.get('kind_name') or '',
                        _money(r.get('qty'), 0), _money(r.get('price'), 3),
                        _money(r.get('amount'))))

    L.append('')
    L.append('请输出以下四部分，简体中文、分点、不用表格，全文 380 字以内：')
    L.append('1) 交易行为复盘：买卖节奏、是否追高或割肉、加减仓与价格的关系、持股周期长短；')
    L.append('2) 当前处境：把「摊薄成本 / 买入均价 / 现价」三个数说清，指出真实盈亏结构'
             '（已实现 vs 浮动），不要只用东财那一个百分比下结论；')
    L.append('3) 后续 2-3 个具体方案，每个都要写清触发条件（价格或仓位）与理由；')
    L.append('4) 风险提示。')
    L.append('硬性要求：')
    L.append('- 只使用上面给出的数据。**没有提供 K 线/技术指标就不要谈形态、均线、金叉死叉**；')
    L.append('- **不要引用未给出的基本面数据**（股息率、市盈率、市净率、业绩、行业排名等一律不许出现），'
             '也不许编造消息面；')
    L.append('- 纯文本输出：不要用 Markdown 标题（#）、加粗（**）、表格、代码块；'
             '分段用「1) 2) 3)」编号或短横线；')
    L.append('- 结尾单独一行写「以上不构成投资建议」。')
    return '\n'.join(L)


def analyze_stock(ctx, name='', provider=None, model=None,
                  max_tokens=STOCK_MAX_TOKENS, temperature=STOCK_TEMPERATURE):
    """对单只股票的持仓+成交画像生成复盘分析。异常由调用方捕获。

    两个坑都在这里处理：
    1) 截断：`chat()` 不暴露 finish_reason，改用「有没有落到免责声明」判断——
       提示词强制结尾写「以上不构成投资建议」，缺这句基本就是 max_tokens 用完了，
       加预算重跑，别把半句话丢给前端。
    2) 渠道级故障：上游可能整段 TLS EOF（不是单次抖动），走 chat_chain() 的
       渠道链逐个试，全挂才抛。显式指定 provider 时退化为单渠道行为。
    """
    global LAST_PROVIDER
    prompt = build_stock_prompt(ctx, name=name)
    msgs = [{"role": "user", "content": prompt}]

    if provider:
        if not model:
            _, model, _ = current_target()
        text = chat(msgs, model=model, provider=provider,
                    temperature=temperature, max_tokens=max_tokens).strip()
        if _DISCLAIMER not in text:
            text2 = chat(msgs, model=model, provider=provider,
                         temperature=temperature,
                         max_tokens=max(max_tokens, STOCK_RETRY_TOKENS)).strip()
            if len(text2) > len(text):
                text = text2
        return text

    last = None
    for budget in (max_tokens, max(max_tokens, STOCK_RETRY_TOKENS)):
        try:
            text, used = chat_chain(
                msgs, temperature=temperature, max_tokens=budget,
                validate=lambda t: _DISCLAIMER in t, source="stock_ai")
            LAST_PROVIDER = used
            return text
        except Exception as e:
            last = e
    raise last


# ════════════════════════════════════════════════════════════
# 持仓逐票「AI 简评」：技术面 + 资金面 + 交易画像 → 表格里的一行结论
# ════════════════════════════════════════════════════════════
# 为什么要单独一套提示词，而不是复用 analyze_stock：
#   长复盘要 380 字四段，塞不进「持仓明细」表格；而简评需要技术面/资金面
#   这两个长复盘里没有的维度。两边输入不同、输出形态不同，硬合并只会两头不讨好。

BRIEF_MAX_TOKENS = 1600       # 正文只 150 字，但推理模型先烧 reasoning，留够余量
BRIEF_RETRY_TOKENS = 3200
BRIEF_TEMPERATURE = 0.3
BRIEF_LINES = ('判断', '关键', '动作')


def build_brief_prompt(ctx, name=''):
    """拼「一行 AI 观点」提示词：恰好三行（判断/关键/动作），合计 ≤150 字。

    缺什么数据就明说「未提供」，并在要求里禁止模型就缺失维度发表判断——
    否则它会自动脑补「股息率高」「行业景气」这类没给过的信息。
    """
    s = ctx.get('summary') or {}
    pos = ctx.get('position') or {}
    b, sl = s.get('buy') or {}, s.get('sell') or {}
    t = ctx.get('tech') or {}
    f = ctx.get('flow') or {}
    code = ctx.get('code') or ''
    label = ('%s %s' % (code, name)).strip()

    L = []
    L.append('你是 A 股持仓顾问，正在给「持仓明细」表格里的一行填 AI 观点。')
    L.append('请把交易行为、技术位置、资金动向三个视角合起来看，只输出表格里那一小段正文。')
    L.append('')
    L.append('【标的】%s' % label)

    if pos:
        L.append('【持仓】%s 股；摊薄成本 %s 元（东财口径，含历史卖出盈亏摊薄）；'
                 '真实买入均价 %s 元；现价 %s 元；持仓市值 %s 元'
                 % (_money(pos.get('qty'), 0), _money(pos.get('cost'), 3),
                    _money(b.get('avg_price'), 4), _money(pos.get('price'), 3),
                    _money(ctx.get('mkt_value'), 2)))
        L.append('    东财显示持仓盈亏 %s 元（%s%%）——按摊薄成本算的，会夸大亏损，'
                 '判断真实盈亏请看下面的现金流口径'
                 % (_signed(pos.get('pnl')), _money(pos.get('pct'), 2)))
    else:
        L.append('【持仓】当前不在持仓列表（可能已清仓）')

    L.append('【交易画像】%s ~ %s，共 %s 笔；%s'
             % (s.get('first_date') or '—', s.get('last_date') or '—',
                s.get('total_count') or ctx.get('total') or 0, s.get('pattern') or ''))
    L.append('    买入 %s 笔，均价 %s；卖出 %s 笔，均价 %s'
             % (b.get('count', 0), _money(b.get('avg_price'), 4),
                sl.get('count', 0), _money(sl.get('avg_price'), 4)))
    if ctx.get('realized_est') is not None:
        L.append('    已实现盈亏约 %s 元（历史卖出已落袋的部分）' % _signed(ctx['realized_est']))
    if ctx.get('total_pnl') is not None:
        L.append('    现金流口径真实累计盈亏 %s 元（= 当前市值 + 累计卖出 - 累计买入 - 费用 + 分红）'
                 % _signed(ctx['total_pnl']))

    if t:
        L.append('【技术面】%s 收盘（%s 根日线）：现价 %s；MA5 %s / MA10 %s / MA20 %s / MA60 %s；'
                 '现价偏离 MA20 %s%%；60 日区间 %s~%s，当前处于区间 %s%% 分位；'
                 '距 60 日高点 %s%%；近 5 日 %s%%，近 20 日 %s%%；5/20 日量比 %s；'
                 '20 日年化波动率 %s%%'
                 % (t.get('end_date') or '—', t.get('bars') or 0, _money(t.get('last'), 3),
                    _money(t.get('ma5'), 3), _money(t.get('ma10'), 3),
                    _money(t.get('ma20'), 3), _money(t.get('ma60'), 3),
                    _signed(t.get('ma20_gap')), _money(t.get('low60'), 3),
                    _money(t.get('high60'), 3), _money(t.get('pos60'), 0),
                    _signed(t.get('dd_from_high')), _signed(t.get('chg5')),
                    _signed(t.get('chg20')), _money(t.get('vol_ratio'), 2),
                    _money(t.get('vol_ann'), 1)))
    else:
        L.append('【技术面】未提供（取不到 K 线）——不要谈均线、形态、支撑压力')

    if f:
        # 只给净额：新浪这个接口的 netamount 与 r0_in-r0_out 口径并不一致
        # （实测 601288 净额为正是但大单流入<流出），两个数同时给模型会推歪。
        L.append('【资金面】主力资金净额 %s 元（正=净买入，负=净卖出）'
                 % _signed(f.get('netamount')))
    else:
        L.append('【资金面】未提供——不要谈主力进出')

    L.append('')
    L.append('输出要求（务必逐条满足）：')
    L.append('1) 恰好三行，每行以固定前缀开头，前缀后不要加序号或冒号以外的符号：')
    L.append('   判断：一句话定性——现在处在什么位置、这笔持仓的真实性质；')
    L.append('   关键：最该看的一个理由，必须引用上面给过的具体数字；')
    L.append('   动作：一个可执行动作 + 触发条件（价格或仓位），不写模棱两可的话。')
    L.append('2) 三行必须连续，中间不要空行；合计不超过 120 字，宁可短不要超。')
    L.append('3) 纯文本：不要 Markdown、不要加粗、不要表格、不要项目符号，也不要写免责声明'
             '（表格单元格里没地方放）。')
    L.append('4) 只用上面给出的数据。没有给的基本面（股息率/市盈率/业绩/行业排名）和消息面一律不许出现；')
    L.append('   技术面或资金面写着「未提供」时，就不要对那个维度下判断。')
    return '\n'.join(L)


def _brief_ok(text):
    """简评是否可用：三行齐全且以「判断/关键/动作」开头（缺行基本就是被截断）。"""
    lines = [x.strip() for x in (text or '').splitlines() if x.strip()]
    if len(lines) < 3:
        return False
    for i, key in enumerate(BRIEF_LINES):
        if not lines[i].startswith(key):
            return False
    return True


def analyze_brief(ctx, name=''):
    """生成表格用的一行 AI 观点，返回 (text, provider)。

    和 analyze_stock 一样走渠道链（上游是渠道级故障，不是单次抖动），
    并用「三行齐不齐」判截断：缺行就加预算重来一次。
    """
    prompt = build_brief_prompt(ctx, name=name)
    msgs = [{"role": "user", "content": prompt}]
    last = None
    for budget in (BRIEF_MAX_TOKENS, BRIEF_RETRY_TOKENS):
        try:
            text, used = chat_chain(msgs, temperature=BRIEF_TEMPERATURE,
                                    max_tokens=budget, validate=_brief_ok,
                                    source="brief")
            return text.strip(), used
        except Exception as e:
            last = e
    raise last


# ── 红利股「有没有适合买的」整体判断 ────────────────────────────────────
# 输入是一张筛选表（东财选股器口径），输出是四行固定结构。
# 为什么不逐票出一段：一张表 40 只票，逐票烧 token 又没人看；用户要的是
# 「这堆红利股里现在有没有值得动手的」，属于组合层面的取舍。
DIV_MAX_TOKENS = 2000
DIV_RETRY_TOKENS = 4000
DIV_TEMPERATURE = 0.35
DIV_LINES = ('结论', '首选', '回避')      # 校验用：缺这几行说明被截断了


def build_dividend_prompt(rows, params=None, day=''):
    """把红利筛选结果拼成提示词。rows 需含 code/name/yield/pe/roe/cap 等。"""
    p = params or {}
    L = []
    L.append('你是 A 股红利策略分析师。下面是按股息率筛出来的一批股票（数据来自东财选股器），')
    L.append('请判断：现在这个时点，这里面有没有「适合买」的，并说明理由。')
    L.append('')
    L.append('【筛选条件】股息率 ≥ %s%%；总市值 ≥ %s 亿；ROE ≥ %s%%；0 < 动态PE < %s'
             % (p.get('min_yield', '—'), p.get('min_cap_yi', '—'),
                p.get('min_roe', '—'), p.get('max_pe', '—')))
    if day:
        L.append('【数据日期】%s（行情/估值口径为当日快照）' % day)
    L.append('')
    L.append('【候选表】序号 | 代码 名称 | 股息率% | 动态PE | ROE% | 总市值(亿) | 行业 | '
             '本地评分 | 近20日% | 60日位置% | 标记')
    for i, r in enumerate(rows, 1):
        L.append('%d | %s %s | %s | %s | %s | %s | %s | %s | %s | %s | %s'
                 % (i, r.get('code') or '', r.get('name') or '',
                    _money(r.get('yield'), 2), _money(r.get('pe'), 1),
                    _money(r.get('roe'), 1), _money(r.get('cap'), 0),
                    r.get('industry') or '—', _money(r.get('score'), 1),
                    _signed(r.get('chg20')) if r.get('chg20') is not None else '未取到',
                    _money(r.get('pos60'), 0) if r.get('pos60') is not None else '未取到',
                    '、'.join(r.get('flags') or []) or '—'))
    L.append('')
    L.append('【口径说明（必须遵守，别自己脑补）】')
    L.append('1) 股息率是东财「最新股息率」，即最近 12 个月每股分红 ÷ 当前股价的静态口径，'
             '不区分是否含一次性特别分红 —— 你无法判断这一点，所以遇到明显偏高的要提示用户去核实。')
    L.append('2) 只有股息率/PE/ROE/市值/行业/涨跌/区间位置这些字段；没有市净率、没有财报明细、'
             '没有分红连续性历史、没有公告和新闻。缺的维度一律不许编造（不要写「连续 10 年分红」'
             '「负债率低」「行业景气回升」这类没给的结论）。')
    L.append('3) 股息率高有三种可能：真分红、股价跌出来的（分母变小）、一次性特别分红。'
             '「近20日%」为负且幅度大、或标记里有「近月走弱」，要先怀疑第二种；'
             '「60日高位」说明短期不便宜，追高风险。')
    L.append('')
    L.append('输出要求：')
    L.append('1) 恰好四行，每行以固定前缀开头：')
    L.append('   结论：现在有没有适合买的（明确说「有」或「没有」），整体贵不贵，一句话定性；')
    L.append('   首选：1~2 只，写成「代码 名称」+ 为什么（必须引用表里的具体数字），'
             '并给一个可观察的买入条件或仓位建议；')
    L.append('   次选：1~2 只作为备选，一句话理由；')
    L.append('   回避：最该躲的 1~2 只或一类，说清高股息陷阱的具体风险。')
    L.append('2) 四行连续，不要空行、不要 Markdown、不要表格。合计 320 字以内。')
    L.append('3) 不写免责声明、不写「建议咨询专业人士」。数字保留原表精度，不要四舍五入成「约 5%」。')
    return '\n'.join(L)


def _div_ok(text):
    """四行结构是否完整：结论/首选/回避 三个前缀必须按序出现。"""
    lines = [x.strip() for x in (text or '').splitlines() if x.strip()]
    if len(lines) < 3:
        return False
    idx = 0
    for key in DIV_LINES:
        while idx < len(lines) and not lines[idx].startswith(key):
            idx += 1
        if idx >= len(lines):
            return False
        idx += 1
    return True


def analyze_dividend(rows, params=None, day=''):
    """对红利候选表做一次组合层面的「值不值得买」判断，返回 (text, provider)。"""
    prompt = build_dividend_prompt(rows, params=params, day=day)
    msgs = [{"role": "user", "content": prompt}]
    last = None
    for budget in (DIV_MAX_TOKENS, DIV_RETRY_TOKENS):
        try:
            text, used = chat_chain(msgs, temperature=DIV_TEMPERATURE,
                                    max_tokens=budget, validate=_div_ok,
                                    source="dividend")
            return text.strip(), used
        except Exception as e:
            last = e
    raise last
