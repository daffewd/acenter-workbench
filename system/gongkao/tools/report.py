# -*- coding: utf-8 -*-
"""
生成「选岗分析报告」—— 自包含 HTML（内联 CSS / 无外部依赖，可直接打开、打印成 PDF、发给别人看）。

为什么要自包含：
  这份报告是**产物**，不是日志。它要能在没有这台机器、没有这个工作台的环境里被读懂。
  所以：不引用任何外部 css/js/字体，不依赖接口，数据全部内联。

内容顺序按「老大要看得见依据」来排：
  ① 个人画像（每个字段从哪来）
  ② 筛选漏斗（每一层淘汰多少、为什么）
  ③ 硬门槛剔除（限应届/限性别 —— 最容易踩的坑）
  ④ 方法说明（分数怎么预测、房价收入比怎么算、权重怎么定）
  ⑤ 推荐岗位表（Top N，含预测分/收入/房价比/够不够分）
  ⑥ 城市对比
  ⑦ 局限与免责（哪些数不是官方的）

用法：
    python tools/report.py [画像json] [输出html] [topN]
"""
import json
import os
import re
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.abspath(os.path.join(HERE, "..", "..", ".."))
sys.path.insert(0, HERE)
import value_engine as V                                                 # noqa: E402
import match_positions as M                                              # noqa: E402

ESC = {"&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;"}


def esc(s):
    return "".join(ESC.get(c, c) for c in str(s if s is not None else ""))


def fmt(v, dash="—"):
    if v is None or v == "":
        return dash
    return str(v)


CSS = """
*{box-sizing:border-box;margin:0;padding:0}
body{background:#f5f6f8;color:#1a1b1c;font:14px/1.65 -apple-system,"PingFang SC","Microsoft YaHei",sans-serif;
     padding:28px 20px 60px;-webkit-font-smoothing:antialiased}
.wrap{max-width:1000px;margin:0 auto}
h1{font-size:26px;letter-spacing:-.6px;margin-bottom:4px}
.sub{color:#6b7280;font-size:12px;margin-bottom:22px}
h2{font-size:17px;margin:26px 0 10px;letter-spacing:-.3px;padding-left:9px;border-left:3px solid #2f6fed}
.card{background:#fff;border-radius:12px;padding:14px 16px;box-shadow:0 1px 3px rgba(0,0,0,.05);margin-bottom:10px}
.kv{display:grid;grid-template-columns:110px 1fr;gap:6px 12px;font-size:13px}
.kv dt{color:#6b7280}
.kv dd{color:#1a1b1c;word-break:break-word}
.metrics{display:flex;gap:8px;flex-wrap:wrap;margin-bottom:10px}
.m{flex:1 1 100px;background:#fff;border-radius:12px;padding:10px 13px;box-shadow:0 1px 3px rgba(0,0,0,.05)}
.m .l{font-size:11px;color:#6b7280}
.m .v{font-size:20px;font-weight:700;letter-spacing:-.4px}
.m .v.ok{color:#1a9c46}.m .v.bad{color:#e03a30}
table{width:100%;border-collapse:collapse;font-size:12.5px;background:#fff;border-radius:12px;overflow:hidden;
      box-shadow:0 1px 3px rgba(0,0,0,.05)}
th{background:#f0f1f4;text-align:left;padding:8px 9px;font-size:11.5px;color:#4b5563;font-weight:600;white-space:nowrap}
td{padding:8px 9px;border-top:1px solid #eceef1;vertical-align:middle}
tr:hover td{background:#fafbfc}
.num{font-variant-numeric:tabular-nums;text-align:right;white-space:nowrap}
.tag{display:inline-block;font-size:10.5px;padding:1px 6px;border-radius:5px;background:#eef2fe;color:#2f6fed;white-space:nowrap}
.tag.ok{background:#e6f6ec;color:#1a9c46}
.tag.warn{background:#fff2e0;color:#b26a00}
.tag.bad{background:#fdeae9;color:#d1372c}
.tag.gray{background:#f0f1f4;color:#6b7280}
.note{font-size:12px;color:#6b7280;margin:8px 2px 0;line-height:1.7}
.warnbox{background:#fff8ec;border:1px solid #f3d9a8;border-radius:10px;padding:11px 14px;font-size:12.5px;margin-bottom:10px}
.funnel div{display:flex;align-items:center;gap:10px;padding:5px 0;font-size:13px}
.funnel .n{width:66px;text-align:right;font-variant-numeric:tabular-nums;font-weight:600}
.funnel .bar{flex:1;height:7px;background:#eceef1;border-radius:4px;overflow:hidden}
.funnel .fill{display:block;height:100%;background:#2f6fed;border-radius:4px}
.funnel .fill.ok{background:#1a9c46}
.city{display:grid;grid-template-columns:70px 1fr 74px;gap:8px;align-items:center;padding:6px 0;
      border-bottom:1px solid #eceef1;font-size:13px}
.city:last-child{border-bottom:none}
.city .cbar{height:7px;background:#eceef1;border-radius:4px;overflow:hidden}
.city .cfill{display:block;height:100%;background:#2f6fed;border-radius:4px}
.city .cfill.ok{background:#1a9c46}.city .cfill.warn{background:#e8901a}.city .cfill.bad{background:#e03a30}
.foot{margin-top:30px;padding-top:14px;border-top:1px solid #e3e5e9;font-size:11.5px;color:#9ca3af;line-height:1.8}
@media print{body{background:#fff;padding:0}.card,table,.m{box-shadow:none;border:1px solid #e3e5e9}}
"""


def ratio_cls(r):
    if r is None:
        return "gray"
    if r <= 8:
        return "ok"
    if r <= 15:
        return "warn"
    return "bad"


def build(profile_path=None, topn=25):
    profile_path = profile_path or os.path.join(ROOT, "data", "gongkao", "profile.json")
    with open(profile_path, encoding="utf-8") as f:
        profile = json.load(f)

    t0 = time.time()
    res = V.run(profile, None, topn)
    p = res["profile"]
    cm = V.cost_model()
    meta = cm["_meta"]

    # ── 画像 ──
    eng = p.get("english") or {}
    cls_txt = "、".join(c["name"] for c in (res.get("classes") or [])) or "—"
    prof_rows = [
        ("学历 / 学位", "%s · %s" % (fmt(p.get("education")), fmt(p.get("degree")))),
        ("专业", "、".join(p.get("major_names") or []) or "未填"),
        ("归集到的专业类", cls_txt + "（职位按大类招录时靠这一步命中）"),
        ("政治面貌", fmt(p.get("political"))),
        ("性别", fmt(p.get("gender"))),
        ("基层工作年限", "%s 年（%s）" % (fmt(p.get("grassroots_years")),
                                     "非应届" if not p.get("fresh_graduate") else "应届")),
        ("英语", ("六级 %s 分" % eng["cet6"]) if eng.get("cet6") else "未填"),
        ("意向地区", "、".join((p.get("preferred_cities") or []) + (p.get("preferred_provinces") or [])
                             ) or "不限"),
        ("目标分", fmt(res.get("target_score"))),
    ]

    # ── 漏斗 ── 全部 → 硬条件各层 → 意向地区 → 备注门槛
    funnel_html = []
    pool = res["pool"]
    total_pool = pool["total"]
    steps = [(x["step"], x["count"]) for x in res["funnel"]]
    steps.append(("意向地区", pool["intent_count"]))
    steps.append(("备注门槛", pool["candidates"]))
    for i, (label, v) in enumerate(steps):
        pct = 100.0 * v / max(total_pool, 1)
        is_last = (i == len(steps) - 1)
        funnel_html.append(
            '<div><span class="n">%s</span><span class="bar"><span class="fill%s" '
            'style="width:%.1f%%"></span></span><span class="num">%d</span></div>'
            % (esc(label), " ok" if is_last else "", max(pct, 1.2), v))

    # ── 门槛剔除 ──
    gate_html = ""
    if res["pool"]["gate_stat"]:
        items = "".join("<li>%s × <b>%d</b></li>" % (esc(g["reason"]), g["count"])
                        for g in res["pool"]["gate_stat"])
        gate_html = """
<h2>③ 备注里的硬门槛（最容易踩的坑）</h2>
<div class="warnbox">
  <b>意向地区有 %d 个岗位，其中 %d 个卡在备注里的隐性条件上</b>，结构化列完全看不出来。
  这些岗位的「基层工作最低年限」写着「无限制」，备注里却写着「2027届高校毕业生」或「女性」。
  如果只看结构化列，会得到一份「分数很美丽、其实报不了」的推荐表。
  <ul style="margin:8px 0 0 18px">%s</ul>
</div>""" % (res["pool"]["candidates"] + res["pool"]["gated_out"],
             res["pool"]["gated_out"], items)

    # ── 推荐表 ──
    rows = []
    for i, j in enumerate(res["top"], 1):
        c = j["cost"]
        h = j["hist"]
        badge = '<span class="tag gray">无参照</span>'
        if j.get("pass") is True:
            badge = '<span class="tag ok">够 +%.0f</span>' % j["pass_margin"]
        elif j.get("pass") is False:
            badge = '<span class="tag bad">差 %.0f</span>' % abs(j["pass_margin"])
        elif (h.get("scheme") or "normal") != "normal":
            # 含专业科目岗是百分制合成，跟 130 分的目标分不是一把尺子，不能算差值
            badge = '<span class="tag warn">百分制%.1f</span>' % h["pred"] if h.get("pred") else '<span class="tag gray">百分制岗</span>'
        block = ""
        fails = [r for r in (j.get("req") or []) if r["status"] == "fail"]
        if fails:
            block = ' <span class="tag bad">✗%s</span>' % esc(fails[0]["item"])
        rows.append(
            "<tr><td class='num'>%d</td><td>%s</td><td>%s</td><td>%s</td>"
            "<td class='num'>%s</td><td class='num'>%s</td><td class='num'>%s</td>"
            "<td class='num'>%d</td><td>%s%s</td></tr>"
            % (i,
               esc(j["dept_name"]) + (("<br><span style='color:#9ca3af;font-size:11px'>"
                                       + esc(j["position_name"]) + "</span>") if j["position_name"] else ""),
               esc(c["city"] or j["work_city"]),
               "%s<br><span style='color:#9ca3af;font-size:10.5px'>%s</span>" % (
                   esc(j.get("direction_label") or "—"),
                   esc(j.get("fit_label") or "—")),
               fmt(h["pred"]),
               fmt(c["price_income_ratio"]),
               fmt(c["income"]["mid"]),
               int(j["headcount"]),
               badge, block))
    table = """
<table>
<thead><tr>
<th>#</th><th>部门 / 职位</th><th>工作地点</th><th>方向 / 对口</th>
<th class="num">预测进面分</th><th class="num">房价收入比</th><th class="num">年收入(万)</th>
<th class="num">招录</th><th>够不够分</th>
</tr></thead>
<tbody>%s</tbody></table>""" % "".join(rows)

    # ── 城市对比 ──
    cities = sorted([c for c in res["city_summary"] if c["price_income_ratio"]],
                    key=lambda x: x["price_income_ratio"])
    maxratio = max([c["price_income_ratio"] for c in cities], default=1)
    city_html = "".join(
        '<div class="city"><span>%s</span>'
        '<span class="cbar"><span class="cfill %s" style="width:%.0f%%"></span></span>'
        '<span class="num">%s 年</span></div>'
        % (esc(c["city"]), ratio_cls(c["price_income_ratio"]),
           100.0 * c["price_income_ratio"] / maxratio, c["price_income_ratio"])
        for c in cities)
    city_tbl = """
<table><thead><tr><th>城市</th><th class="num">岗位数</th><th class="num">招录人数</th>
<th class="num">预测分中位</th><th class="num">房价(元/㎡)</th><th class="num">年收入(万)</th>
<th class="num">房价收入比</th></tr></thead><tbody>"""
    for c in cities:
        rec = cm["cities"].get(c["city"]) or {}
        city_tbl += ("<tr><td>%s</td><td class='num'>%d</td><td class='num'>%d</td>"
                     "<td class='num'>%s</td><td class='num'>%s</td><td class='num'>%s</td>"
                     "<td class='num'><span class='tag %s'>%s 年</span></td></tr>"
                     % (esc(c["city"]), c["n"], c["headcount"], fmt(c["pred_median"]),
                        fmt(rec.get("price")), fmt((rec.get("income") or {}).get("mid")),
                        ratio_cls(c["price_income_ratio"]), c["price_income_ratio"]))
    city_tbl += "</tbody></table>"

    # ── 报名前必核清单：把 Top 里的 warn 门槛按条目聚合 ──
    warn_map = {}
    for j in res["top"]:
        for r in (j.get("req") or []):
            if r.get("status") != "warn":
                continue
            e = warn_map.setdefault(r.get("item") or "其他", {"need": r.get("need"), "jobs": []})
            e["jobs"].append("%s · %s（%s）" % (j.get("dept_name") or "",
                                              j.get("position_name") or "",
                                              j.get("work_city") or ""))
    check_html = ""
    if warn_map:
        lis = []
        for item, e in sorted(warn_map.items(), key=lambda kv: -len(kv[1]["jobs"])):
            shown = "、".join(e["jobs"][:6])
            more = "" if len(e["jobs"]) <= 6 else " 等 %d 个岗位" % len(e["jobs"])
            lis.append("<li><b>%s</b>：%s<br>"
                       "<span style='color:#6b7280;font-size:12px'>涉及 %d 个推荐岗 ｜ %s%s</span></li>"
                       % (esc(item), esc(e["need"] or "（见备注原文）"), len(e["jobs"]),
                          esc(shown), esc(more)))
        yrs = p.get("work_years") or p.get("grassroots_years")
        check_html = """
<h2>⑦ 报名前必核清单（模型只能标黄，认定权在用人单位）</h2>
<div class="card"><ul style="margin:0 0 0 18px;font-size:13px">%s</ul>
<div class="note">上面这些<b>不是模型能替你判断的</b>。尤其「工作经历」这一条：
你有 %s 年工作经验，但人行系统的「商业性金融机构、经济部门或相关专业工作经历」
是否认你在企业里的这段，直接决定能不能报——<b>报名前打用人单位电话问清楚</b>，别赌。
类似的还有服务期、最低服务年限、落户与随迁等，都要看备注原文。</div></div>""" % (
            "".join(lis), fmt(yrs))

    # ── 覆盖率 ──
    cov = " ".join("%s %d" % (x["label"], x["count"]) for x in res["history_coverage"])
    with_hist = sum(x["count"] for x in res["history_coverage"] if x["level"] != "none")

    # ── 方法 ──
    method = """
<h2>④ 这两个数是怎么算出来的</h2>
<div class="card">
  <dl class="kv">
    <dt>预测进面分</dt>
    <dd>按可信度分四档取值，每档在岗位上都会标明用了哪一档：<br>
      <b>L1 点对点</b>：同「部门代码 + 职位代码 + 同方向」，用 2024/2025/2026 三年实测最低进面分按 3:2:1 加权（越近越重）。<br>
      <b>L2 同口径</b>：同部门 + 同用人司局 + 同学历/政治面貌/基层年限 + 同方向，取历史中位数。<br>
      <b>L3 部门级</b>：同部门同城 → 同省同层级 → 同省（三级递退），都要求同方向。<br>
      <b>L4 跨省参照</b>：同部门全国 + 同方向中位数（专治「本省近年没招」的岗位，如通信管理局、人行金融科技岗）。<br>
      四级都没有就显示「—」，<b>不编一个看起来合理的分数</b>。
    </dd>
    <dt>为什么必须先判方向</dt>
    <dd><b>职位代码每年重编，同名岗位会换方向。</b>人行省分行的「综合业务部门一级主任科员及以下」
      同一个部门下有 5 种：经济金融 / 会计 / 法律 / 金融科技 / 数学统计，职位名称一模一样。
      只按代码对上去，2027 的「金融科技岗」会挂到 2026 的「法律岗」上（实测：宁波 116.1 分就来自法学岗，属完全错配）。
      所以每个岗位先打「方向」标签（按专业字段判定，专业不明确时看职位描述），历史分只在<b>同方向</b>内取；
      代码撞到别的方向时，卡片里会写明「已弃用，改按同方向参照」。<br>
      <b>专业能报 ≠ 工作对口</b>：税务稽查也招「电子信息类、计算机类」，但干的是稽查；
      人行「从事金融科技建设和管理」才是真的做技术。所以另给一维「工作对口」参与排序。</dd>
    <dt>分数口径分组</dt>
    <dd>证监、金融监管、公安、非通用语岗位考「行测 + 申论 + 专业科目」按比例合成，满分 100，
      实测分布 50~75 分；普通岗实测 95~150 分。<b>两者不是同一把尺子</b>，混在一起排序会把 56 分的岗位顶到第 1 名，所以分组计算。</dd>
    <dt>房价收入比</dt>
    <dd>一套 %d㎡ 的房子总价 ÷ 年收入（全包 = 到手现金 + 双边公积金 + 绩效）。
      房价口径为 <b>二手住宅挂牌均价</b>（%s，来源：%s）；
      收入为该城市一级科员转正后的全包参考区间中位，再乘以
      「中央垂管系统系数」（税务局 %.2f / 人行 %.2f / 海事 %.2f …）与「县域系数 %.2f」。
    </dd>
    <dt>综合分</dt>
    <dd>上岸难度 35 + 性价比 35 + <b>工作对口 15</b> + 城市契合 15。难度、性价比都用<b>本批候选内的分位数</b>；
      对口按「岗位方向 = 你的专业方向(科技/信息)」且「描述确实是技术工作」给满分，只满足前者的给 62 分。
      权重不是拍脑袋：你明确要求「从事金融科技的才算可报」，所以对口要能压过一点分数优势，但不能压过房价。</dd>
  </dl>
</div>""" % (meta["house_sqm"], meta["price_as_of"], esc(meta["price_source"][:60]),
             meta["central_factor"].get("国家税务总局", 1.0),
             meta["central_factor"].get("中国人民银行", 1.0),
             meta["central_factor"].get("海事", 1.0),
             meta["county_factor"]["value"])

    html = """<!DOCTYPE html>
<html lang="zh-CN"><head><meta charset="UTF-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>国考选岗分析报告 · %s</title><style>%s</style></head>
<body><div class="wrap">
<h1>国考选岗分析报告</h1>
<div class="sub">%s ｜ 生成于 %s ｜ 岗位池 %d 个（%s）｜ 历史分数线 %d 条</div>

<h2>① 个人画像</h2>
<div class="card"><dl class="kv">%s</dl></div>

<h2>② 从 %d 个岗位筛到 %d 个</h2>
<div class="metrics">
  <div class="m"><div class="l">意向地区可报</div><div class="v ok">%d</div></div>
  <div class="m"><div class="l">备注门槛剔除</div><div class="v bad">%d</div></div>
  <div class="m"><div class="l">历史分数线</div><div class="v">%d</div></div>
  <div class="m"><div class="l">有历史参照</div><div class="v">%d / %d</div></div>
</div>
<div class="card funnel">%s</div>
<div class="note">漏斗只统计结构化列可判的条件（专业 → 学历 → 学位 → 政治面貌 → 基层年限 → 服务项目）。
备注里的隐性门槛在下一节单独算。</div>
%s
<h2>⑤ 推荐岗位（Top %d）</h2>
%s
<div class="note">「预测进面分」是历史实测推出来的，不是保证线；「够不够分」按你填的目标分 %s 判断。
房价收入比 ≤ 8 年算舒服，8~15 年要还很久，> 15 年基本靠家里。</div>

<h2>⑥ 按城市对比</h2>
<div class="card">%s</div>
%s
<div class="note">房价收入比越低越舒服。注意：收入是<b>估算区间</b>，同一城市不同来源分歧较大；房价是挂牌价，实际成交通常低于挂牌。</div>

%s
%s
<h2>⑧ 局限与免责</h2>
<div class="warnbox">
  <b>这些数不是官方的，别当成承诺。</b>
  <ul style="margin:8px 0 0 18px">
    <li><b>进面分数线</b>来自公开整理的历年职位表，权威性次于官方公布，仅作趋势与相对难度参考。</li>
    <li><b>薪资</b>是公开招聘信息与网络薪酬汇总交叉核对后的估算区间，<b>没有官方公开数据</b>；同一城市不同口径能差 10 万。</li>
    <li><b>房价</b>为 %s 二手住宅挂牌均价，与成交价、新房价格都有差异；核心区显著高于全市均值。</li>
    <li><b>预测分不含当年报名人数</b>。报名人数对分数线影响很大，本工具目前拿不到实时报名数据。</li>
    <li><b>备注门槛是规则匹配</b>，可能有漏判/误判；报名前务必逐条读官方备注原文。</li>
    <li>专业匹配依赖人工整理的《专业参考目录》，与官方目录可能存在差异。</li>
  </ul>
</div>

<div class="foot">
  由工作台「公考助手」生成 ｜ 引擎：system/gongkao/tools/value_engine.py ｜
  成本表：system/gongkao/data_ref/cost_model.json（可改）｜ 用时 %.1fs<br>
  口径：房价 %s ｜ 收入 %s ｜ 报告本身不含任何外部资源，可直接打印或转发。
</div>
</div></body></html>""" % (
        esc(p.get("name") or "选岗分析"),
        CSS,
        esc(p.get("name") or "未命名画像"),
        time.strftime("%Y-%m-%d %H:%M"),
        res["pool"]["total"], esc(res["pool"].get("exam_id") or ""),
        res["pool"]["history_rows"],
        "".join("<dt>%s</dt><dd>%s</dd>" % (esc(k), esc(v)) for k, v in prof_rows),
        res["pool"]["total"], res["all_count"],
        res["all_count"], res["pool"]["gated_out"],
        res["pool"]["history_rows"],
        with_hist, res["all_count"],
        "".join(funnel_html),
        gate_html,
        len(res["top"]), table,
        fmt(res.get("target_score")),
        city_html, city_tbl,
        check_html,
        method,
        meta["price_as_of"],
        time.time() - t0,
        meta["price_as_of"], meta["income_as_of"],
    )
    return html, res


def main():
    prof = sys.argv[1] if len(sys.argv) > 1 else None
    out = sys.argv[2] if len(sys.argv) > 2 else os.path.join(ROOT, "data", "gongkao", "export",
                                                             "选岗分析报告.html")
    topn = int(sys.argv[3]) if len(sys.argv) > 3 else 25
    html, res = build(prof, topn)
    os.makedirs(os.path.dirname(out), exist_ok=True)
    # 预览面板会往 HTML 里注入 data-page-node-id，重新生成时清掉，保持产物干净可转发
    html = re.sub(r' data-page-node-id="[^"]*"', "", html)
    with open(out, "w", encoding="utf-8") as f:
        f.write(html)
    print("报告已生成：%s（%.1f KB，%d 个推荐岗位）" % (out, len(html) / 1024.0, len(res["top"])))
    return 0


if __name__ == "__main__":
    sys.exit(main())
