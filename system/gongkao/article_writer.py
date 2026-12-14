# -*- coding: utf-8 -*-
"""公考助手 · 文书写作（入党申请书 / 思想汇报 / 个人自传 / 转正申请书）

设计要点：
- 模型走工作台统一配置 data/setting/llm.json：优先 apps.gongkao，未分配时回落 default_provider
- 画像复用 data/gongkao/profile.json（由 server.current_profile() 传入），另接收用户临时补充素材
- 纯标准库 urllib，不引入第三方依赖，与公考助手“零依赖”保持一致
- 防编造：提示词里明确禁止使用未提供的事实，输出只保留纯文本正文

对外只暴露 options(profile, source) / generate(body, profile, source) / WriteError。
"""
import json
import os
import re
import time
import urllib.error
import urllib.request

BASE = os.path.dirname(os.path.abspath(__file__))                     # system/gongkao
ROOT = os.path.dirname(os.path.dirname(BASE))                          # gongzuotai
LLM_CFG = os.path.join(ROOT, "data", "setting", "llm.json")
APP_ID = "gongkao"

TIMEOUT = 240
RETRIES = 1

# 工作台用量埋点（system/setting/llm_usage.py）；拿不到就只当没记账
try:
    import sys as _sys
    if ROOT not in _sys.path:
        _sys.path.insert(0, ROOT)
    from system.setting.llm_usage import record_resp as _usage_record
except Exception:                                        # pragma: no cover
    _usage_record = None

WORD_PRESETS = [800, 1000, 1200, 1500, 2000, 3000]
AUDIENCES = ["敬爱的党组织：", "敬爱的党支部：", "敬爱的党总支："]

FOCUS = [
    {"id": "balanced", "name": "均衡（思想 + 工作/学习）"},
    {"id": "thought", "name": "侧重思想理论学习"},
    {"id": "work", "name": "侧重工作实绩与担当"},
    {"id": "service", "name": "侧重服务群众与志愿经历"},
    {"id": "study", "name": "侧重学习科研与专业能力"},
]

# 当前身份必须显式指定：画像里的「硕士 + 4 年工作」很容易被模型误读成
# 「工作后重返校园读研」，所以默认按在职人员写，并附上禁止性约束。
IDENTITIES = [
    {
        "id": "work",
        "name": "在职人员（已工作，非在校）",
        "rule": ("当前已参加工作、在职在岗，不是在校学生；画像中的学历、学位是已经取得的"
                 "最高学历，不代表正在校园就读。严禁出现「重返校园」「在校学习」「读研期间」"
                 "「应届毕业」等与在职身份不符的表述。"),
    },
    {
        "id": "student",
        "name": "在校学生",
        "rule": ("目前在校就读，可写课堂学习、科研和校园经历；不得虚构学校名称、导师、"
                 "奖项或具体成绩。"),
    },
    {
        "id": "fresh",
        "name": "应届毕业生",
        "rule": ("应届毕业生，刚完成学业，尚未长期工作；可写求职择业和在校积累，"
                 "不得写成已工作多年。"),
    },
    {
        "id": "service",
        "name": "基层服务项目人员",
        "rule": ("正在参加基层服务项目，可写基层服务中的具体经历；不得写成在校学生，"
                 "也不得虚构服务单位与表彰。"),
    },
    {
        "id": "other",
        "name": "其他（以补充素材为准）",
        "rule": ("身份以补充素材为准；信息不足时用「在工作中」「在学习和工作中」等中性表述，"
                 "不要自行推测是在校还是在职。"),
    },
]

IDENTITY_MAP = {i["id"]: i for i in IDENTITIES}

TYPES = [
    {
        "id": "rdsqs",
        "name": "入党申请书",
        "default_words": 1000,
        "desc": "1000 字左右，按党组织要求需本人手写。写明对党的认识、入党动机、本人基本情况与今后努力方向。",
        "structure": (
            "1. 第一行写标题「入党申请书」；\n"
            "2. 第二行写称谓「敬爱的党组织」（可加冒号）；\n"
            "3. 正文第一部分：写对党的性质、宗旨、奋斗目标等的认识和入党动机，并明确表明自己的入党愿望。"
            "写到党的指导思想时必须完整、规范，不能缺项漏项：中国共产党以马克思列宁主义、毛泽东思想、"
            "邓小平理论、「三个代表」重要思想、科学发展观、习近平新时代中国特色社会主义思想作为自己的行动指南；\n"
            "4. 正文第二部分：本人基本情况。写成长经历，以及在政治、思想、工作、作风等方面的主要表现。"
            "政治历史问题、受过何种奖励和处分，必须按【本人其他情况】中申请人填写的内容，"
            "用规范表述写成「政治历史问题：××；奖励与处分：××」，不得改动、省略或编造；\n"
            "5. 正文第三部分：对待入党的态度和决心、今后的努力方向，以及如何以实际行动争取早日加入党组织；\n"
            "6. 正文结束用「请党组织在实践中考验我」；随后另起一行写「此致」，再另起一行写「敬礼」；\n"
            "7. 最后两行分别是「申请人：XXX」和日期「X年X月X日」。"
        ),
    },
    {
        "id": "szhb",
        "name": "思想汇报",
        "default_words": 1000,
        "desc": "就一段时间内的理论学习、思想认识和工作生活情况向党组织作汇报。",
        "structure": (
            "1. 第一行写标题「思想汇报」；\n"
            "2. 第二行写称谓；\n"
            "3. 开头说明本次汇报的时间范围；\n"
            "4. 近期理论学习的收获与理解，要结合自身实际，不要写成读书笔记；\n"
            "5. 学习、工作、生活中思想认识的变化，用具体事情说明；\n"
            "6. 对照党员标准找出不足，写清改进办法；\n"
            "7. 结尾表态，请党组织继续帮助和考察；\n"
            "8. 最后两行分别是署名行和日期行。"
        ),
    },
    {
        "id": "zgs",
        "name": "个人自传",
        "default_words": 2000,
        "desc": "按时间顺序叙述成长经历与思想发展脉络，供党组织了解。",
        "structure": (
            "1. 第一行写标题「个人自传」；\n"
            "2. 按时间顺序写：家庭背景与成长环境、求学经历、工作经历、思想发展脉络；\n"
            "3. 重点写思想政治上的成长和关键节点，不要写成流水账；\n"
            "4. 实事求是，写到家庭主要成员和主要社会关系时按用户提供的信息写，没有提供就不展开；\n"
            "5. 结尾写对自身认识与今后努力方向；\n"
            "6. 最后两行分别是署名行和日期行。"
        ),
    },
    {
        "id": "zzsq",
        "name": "转正申请书",
        "default_words": 1200,
        "desc": "预备党员在预备期满时向党组织提出转为正式党员的申请。",
        "structure": (
            "1. 第一行写标题「转正申请书」；\n"
            "2. 第二行写称谓；\n"
            "3. 开头说明入党时间、预备期起止时间和预备期满的情况；\n"
            "4. 预备期内思想、工作、学习方面的表现和进步，用具体事例说明；\n"
            "5. 对照党员标准写存在的不足和改进情况；\n"
            "6. 正式提出转为中共正式党员的申请，并表明今后态度；\n"
            "7. 最后两行分别是署名行和日期行。"
        ),
    },
]

TYPE_MAP = {t["id"]: t for t in TYPES}
FOCUS_MAP = {f["id"]: f["name"] for f in FOCUS}


class WriteError(Exception):
    """写作链路的可预期错误，server 直接转成 {ok:false, detail} 返回。"""


# ---------------------------------------------------------------- 模型配置

def _load_llm_cfg():
    try:
        with open(LLM_CFG, encoding="utf-8") as f:
            cfg = json.load(f)
    except (OSError, ValueError) as e:
        raise WriteError("读取模型配置失败（data/setting/llm.json）：%s" % e)
    return cfg if isinstance(cfg, dict) else {}


def target():
    """(provider, model, provider_cfg)：apps.gongkao 优先，其次 default_provider。"""
    cfg = _load_llm_cfg()
    providers = cfg.get("providers") or {}
    assigned = (cfg.get("apps") or {}).get(APP_ID) or {}
    name = assigned.get("provider") or cfg.get("default_provider")
    prov = providers.get(name)
    if not prov:
        raise WriteError("未配置可用模型渠道，请到工作台「设置 → 模型配置」为公考助手分配")
    model = assigned.get("model") or prov.get("model")
    if not model:
        raise WriteError("渠道 %s 没有可用模型，请到「设置 → 模型配置」选一个" % name)
    return name, model, prov


def model_label():
    """给前端展示的模型信息；配置缺失时不抛错，只返回空值。"""
    try:
        name, model, _ = target()
        return {"provider": name, "model": model}
    except WriteError:
        return {"provider": "", "model": ""}


def _chat(messages, max_tokens, temperature=0.65, timeout=TIMEOUT):
    name, model, prov = target()
    url = (prov.get("base_url") or "").rstrip("/") + "/chat/completions"
    payload = {"model": model, "messages": messages,
               "temperature": temperature, "max_tokens": max_tokens}
    body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    headers = {
        "Content-Type": "application/json",
        "Authorization": "Bearer " + (prov.get("api_key") or ""),
        "Accept": "*/*",
        # 部分渠道（Cloudflare 后面）会拦 urllib 默认 UA
        "User-Agent": "gongzuotai-gongkao/1.0",
    }
    last = None
    for i in range(RETRIES + 1):
        req = urllib.request.Request(url, data=body, headers=headers, method="POST")
        try:
            _t0 = time.time()
            resp = urllib.request.urlopen(req, timeout=timeout)
            data = json.loads(resp.read().decode("utf-8", "replace"))
            if _usage_record:
                _usage_record("gongkao", name, model, data, _t0, source="article")
            choices = data.get("choices") or []
            if not choices:
                raise WriteError("模型未返回内容：%s" %
                                 json.dumps(data, ensure_ascii=False)[:300])
            msg = (choices[0] or {}).get("message") or {}
            text = msg.get("content") or ""
            if not text.strip():
                raise WriteError("模型返回了空内容，请重试或换一个模型")
            return text, name, model
        except urllib.error.HTTPError as e:
            detail = ""
            try:
                detail = e.read().decode("utf-8", "replace")[:400]
            except Exception:                                  # noqa: BLE001
                pass
            last = WriteError("模型接口 HTTP %s：%s" % (e.code, detail or e.reason))
            if e.code < 500:            # 4xx 是请求本身的问题，重试无意义
                raise last
        except WriteError:
            raise
        except Exception as e:                                  # noqa: BLE001
            last = WriteError("调用模型失败：%s: %s" % (type(e).__name__, e))
        if i < RETRIES:
            time.sleep(1.5)
    raise last


# ---------------------------------------------------------------- 画像 / 参数

def _profile_chips(p):
    """画像里对文书有用的事实，转成前端可展示的 chip + 提示词可用的文本。"""
    if not p:
        return []
    chips = []
    if p.get("gender"):
        chips.append(("性别", p["gender"]))
    if p.get("education"):
        chips.append(("学历", p["education"]))
    if p.get("degree") and p.get("degree") != "无":
        chips.append(("学位", p["degree"]))
    majors = [m for m in (p.get("major_names") or []) if m]
    if majors:
        chips.append(("专业", "、".join(majors)))
    if p.get("political"):
        chips.append(("政治面貌", p["political"]))
    if p.get("work_years"):
        chips.append(("工作年限", "%s 年" % p["work_years"]))
    if p.get("grassroots_years"):
        chips.append(("基层年限", "%s 年" % p["grassroots_years"]))
    if p.get("fresh_graduate"):
        chips.append(("身份", "应届毕业生"))
    projects = [x for x in (p.get("service_projects") or []) if x]
    if projects:
        chips.append(("基层项目", "、".join(projects)))
    cities = [x for x in (p.get("preferred_cities") or []) if x]
    if cities:
        chips.append(("意向地区", "、".join(cities)))
    cet6 = (p.get("english") or {}).get("cet6")
    if cet6:
        chips.append(("英语六级", str(cet6)))
    return [{"label": k, "value": v} for k, v in chips]


def _profile_text(p, chips):
    if not p:
        return "（未启用或尚无画像）"
    lines = ["%s：%s" % (c["label"], c["value"]) for c in chips]
    if p.get("name"):
        lines.insert(0, "画像名称：%s" % p["name"])
    return "\n".join(lines) if lines else "（画像为空）"


def _today_cn():
    t = time.localtime()
    return "%d年%d月%d日" % (t.tm_year, t.tm_mon, t.tm_mday)


# ---------------------------------------------------------------- 提示词

SYSTEM_PROMPT = (
    "你是一名熟悉中国共产党发展党员工作流程和党务文书规范的写作顾问，"
    "为申请人代写提交给党组织的文书草稿。必须严格遵守：\n"
    "1. 只使用「申请人画像」「申请人当前身份」和「申请人补充素材」中给出的事实。没有提供的经历、荣誉、数字、"
    "时间、地点、家庭成员情况一律不得编造；素材不足时用概括性表述带过。"
    "不得改动申请人的身份（在职 / 在校）、学历取得状态和工作年限。\n"
    "2. 语言朴实、真诚、具体，统一使用第一人称；避免空话套话、口号堆砌和网络用语。\n"
    "3. 只输出文章正文，不要解释、不要前言后语，不要使用 Markdown 标记"
    "（#、*、-、``` 等），不要分点编号，层次用自然段过渡。\n"
    "4. 严格按给定结构组织，篇幅控制在要求字数上下 10% 以内。\n"
    "5. 涉及党的理论表述要准确、规范，不确定的表述宁可概括，不要生造提法。"
)


def _build_prompt(typ, words, audience, applicant, focus_name, extra,
                  profile_text, use_profile, identity, political_history, awards):
    sign_name = applicant.strip() or "（此处签名）"
    paragraphs = max(3, int(round(words / 200.0)))
    per_para = max(120, int(round(float(words) / paragraphs)))
    low, high = int(words * 0.9), int(words * 1.1)
    lines = [
        "【写作任务】",
        "文体：%s" % typ["name"],
        "字数：全文必须落在 %d~%d 字之间（含标点，按去掉空白后的字符数计），超出即不合格；"
        "宁可精炼，不要凑字" % (low, high),
        "段落：共 %d 个自然段，每段约 %d 字，不要写超" % (paragraphs, per_para),
        "称谓：%s" % audience,
        "写作侧重：%s" % focus_name,
        "署名：申请人：%s；日期：%s" % (sign_name, _today_cn()),
        "",
        "【申请人当前身份】",
        "%s。%s" % (identity["name"], identity["rule"]),
        "",
    ]
    if typ["id"] in ("rdsqs", "zgs"):
        lines += [
            "【本人其他情况（申请人填写）】",
            "政治历史问题：%s" % political_history,
            "奖励与处分：%s" % awards,
            "",
        ]
    lines += [
        "【申请人画像】" if use_profile else "【申请人画像】（本次不启用）",
        profile_text,
        "",
        "【申请人补充素材】",
        (extra.strip() or "（未提供补充素材，请只用画像里的事实，不要编造具体经历）"),
        "",
        "【结构要求】",
        typ["structure"],
        "",
        "【硬性要求】",
        "- 全文必须控制在 %d~%d 字，写完请自行核对字数，超出就删减。"
        % (low, high),
        "- 身份、在校 / 在职状态、学历是否已取得，必须与【申请人当前身份】一致。",
        "- 写成完整文章，不要只写提纲；篇幅不够时补充思想认识与今后打算，不要编造事件。",
        "- 第一行是标题，第二行是称谓；最后两行分别是署名行和日期行。",
        "- 只输出文章本身。",
    ]
    if typ["id"] == "rdsqs":
        lines.insert(-1, "- 本人情况部分必须出现「政治历史问题：」和「奖励与处分：」两处规范表述。")
    return "\n".join(lines)


def _clean(text):
    """去掉模型偶尔带出的代码围栏 / Markdown 标记，保留自然段。"""
    t = (text or "").strip()
    t = re.sub(r"^```[a-zA-Z]*\s*", "", t)
    t = re.sub(r"\s*```$", "", t)
    t = re.sub(r"^\s*#{1,6}\s*", "", t, flags=re.M)
    t = t.replace("**", "").replace("__", "")
    t = re.sub(r"\n{3,}", "\n\n", t)
    return t.strip()


def _char_count(text):
    return len(re.sub(r"\s", "", text or ""))


THEORY_ITEMS = ["马克思列宁主义", "毛泽东思想", "邓小平理论", "三个代表",
                "科学发展观", "习近平新时代中国特色社会主义思想"]
THEORY_SENTENCE = ("中国共产党以马克思列宁主义、毛泽东思想、邓小平理论、「三个代表」重要思想、"
                   "科学发展观、习近平新时代中国特色社会主义思想作为自己的行动指南。")


def _missing_theory(text):
    return [x for x in THEORY_ITEMS if x not in (text or "")]


def _repair_rdsqs(text, issues, words, max_tokens):
    """入党申请书有硬性格式要求；发现缺项时做一次定点补全，失败则交给人工补。"""
    low, high = int(words * 0.9), int(words * 1.1)
    prompt = (
        "下面这篇入党申请书存在以下问题：\n%s\n\n"
        "请在保持其余内容、结构和篇幅基本不变的前提下逐条修正，"
        "不要删掉已有内容，修改后全文必须控制在 %d~%d 字，"
        "不要解释，直接输出修改后的完整文章。"
        "党的指导思想必须原样写全：%s\n\n%s"
        % ("\n".join("- " + x for x in issues), low, high, THEORY_SENTENCE, text)
    )
    fixed, provider, model = _chat(
        [{"role": "system", "content": "你是党务文书校对员，只输出修改后的全文，不做解释。"},
         {"role": "user", "content": prompt}],
        max_tokens=max_tokens, temperature=0.2,
    )
    return _clean(fixed), provider, model


def _rdsqs_issues(text, awards):
    """返回入党申请书未满足的硬性要求；没有问题时返回空列表。"""
    issues = []
    missing = _missing_theory(text)
    if missing:
        issues.append("党的指导思想缺项：%s，必须完整写全" % "、".join(missing))
    if "政治历史问题" not in text:
        issues.append("缺少「政治历史问题：」的说明，应按申请人填写的内容写入")
    if "奖励与处分" not in text:
        issues.append("缺少「奖励与处分：」的说明，应按申请人填写的内容写入")
    if awards and awards != "无":
        if re.search(r"(未受过|无任何|没有受过|从未受过|未曾受过)[^。；\n]{0,20}(奖励|处分)", text):
            issues.append("申请人的奖励与处分不是「无」，不得写成未受过奖励和处分")
    if "请党组织在实践中考验我" not in text:
        issues.append("正文结束语必须用「请党组织在实践中考验我」")
    if "此致" not in text or "敬礼" not in text:
        issues.append("结尾必须另起两行写「此致」「敬礼」")
    return issues


# ---------------------------------------------------------------- 对外接口

def options(profile, source):
    chips = _profile_chips(profile)
    return {
        "ok": True,
        "types": [{"id": t["id"], "name": t["name"], "desc": t["desc"],
                   "default_words": t["default_words"]} for t in TYPES],
        "words": WORD_PRESETS,
        "audiences": AUDIENCES,
        "focus": FOCUS,
        "identities": IDENTITIES,
        "profile": {
            "available": bool(profile) and source == "user",
            "source": source,
            "chips": chips,
        },
        "model": model_label(),
        "today": _today_cn(),
    }


def generate(body, profile, source):
    body = body or {}
    type_id = str(body.get("type") or "rdsqs")
    typ = TYPE_MAP.get(type_id)
    if not typ:
        raise WriteError("未知文体：%s" % type_id)

    try:
        words = int(body.get("words") or typ["default_words"])
    except (TypeError, ValueError):
        words = typ["default_words"]
    words = max(300, min(words, 5000))

    audience = str(body.get("audience") or AUDIENCES[0]).strip() or AUDIENCES[0]
    applicant = str(body.get("applicant") or "").strip()
    focus_id = str(body.get("focus") or "balanced")
    focus_name = FOCUS_MAP.get(focus_id, FOCUS_MAP["balanced"])
    identity_id = str(body.get("identity") or "work")
    identity = IDENTITY_MAP.get(identity_id, IDENTITY_MAP["work"])
    extra = str(body.get("extra") or "")[:4000]
    political_history = str(body.get("political_history") or "无").strip()[:300] or "无"
    awards = str(body.get("awards") or "无").strip()[:300] or "无"
    use_profile = body.get("use_profile", True) is not False

    chips = _profile_chips(profile) if use_profile else []
    profile_text = _profile_text(profile, chips) if use_profile else "（未启用）"

    prompt = _build_prompt(typ, words, audience, applicant, focus_name,
                           extra, profile_text, use_profile, identity,
                           political_history, awards)
    # 中文 1 字≈1 token，留出思考与署名余量；上限 8000 避免部分渠道拒绝
    max_tokens = min(8000, max(1200, int(words * 2.2) + 600))

    t0 = time.time()
    text, provider, model = _chat(
        [{"role": "system", "content": SYSTEM_PROMPT},
         {"role": "user", "content": prompt}],
        max_tokens=max_tokens,
    )
    text = _clean(text)
    if len(text) < 80:
        raise WriteError("模型输出过短（%d 字），请重试或换一个模型" % len(text))

    warnings = []
    if typ["id"] == "rdsqs":
        issues = _rdsqs_issues(text, awards)
        if issues:
            text, provider, model = _repair_rdsqs(text, issues, words, max_tokens)
            issues = _rdsqs_issues(text, awards)
            if issues:
                warnings.append("以下硬性要求仍未满足，请手写前修正：%s" % "；".join(issues))
        if "____" in text:
            warnings.append("文中「政治历史问题」「奖励与处分」仍有占位，请按左侧填写内容补全")

    chars = _char_count(text)
    if chars > words * 1.15:
        warnings.append("当前约 %d 字，目标 %d 字，篇幅偏长，建议手写时适当精简" % (chars, words))
    elif chars < words * 0.85:
        warnings.append("当前约 %d 字，目标 %d 字，篇幅偏短，建议补充真实经历" % (chars, words))

    return {
        "ok": True,
        "article": text,
        "type": typ["id"],
        "type_name": typ["name"],
        "words": words,
        "char_count": chars,
        "focus": focus_name,
        "identity": identity["id"],
        "identity_name": identity["name"],
        "profile_used": bool(use_profile and chips),
        "provider": provider,
        "model": model,
        "warnings": warnings,
        "elapsed_ms": int((time.time() - t0) * 1000),
        "at": time.strftime("%Y-%m-%d %H:%M:%S"),
    }
