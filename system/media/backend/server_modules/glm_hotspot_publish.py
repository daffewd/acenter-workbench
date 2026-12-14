# -*- coding: utf-8 -*-
# Loaded by backend/server.py into the shared Flask runtime namespace.

# 多 provider LLM 对话封装，与 call_glm_chat 风格一致。
# 由 server.py 启动时经 install_into_globals 注入：
#   call_bai_chat / call_agnes_chat / chat / chat_stream / test_call 等。


def call_bai_chat(messages, model=None, temperature=0.7, max_tokens=1500, response_format=None):
    """调用 api.b.ai 生成内容（默认 deepseek-v4-flash，免费）。

    参数同 call_glm_chat，但返回模型最终回复文本（不含 reasoning）。
    """
    return chat(messages, model=model or BAI_MODEL_DEFAULT, provider="bai",
                temperature=temperature, max_tokens=max_tokens,
                response_format=response_format)


def call_agnes_chat(messages, model=None, temperature=0.7, max_tokens=1500, response_format=None):
    """调用 agnes-ai 生成内容（默认 agnes-2.5-flash）。

    参数同 call_glm_chat，返回模型最终回复文本（不含 reasoning）。
    """
    return chat(messages, model=model or AGNES_MODEL_DEFAULT, provider="agnes",
                temperature=temperature, max_tokens=max_tokens,
                response_format=response_format)

def _resolve_llm_client_provider():
    """把设置里的 provider 名映射到 llm_client 的渠道名；不认识则返回 ""（走原生 GLM 协议）。"""
    key = str(GLM_PROVIDER or "").strip().lower().replace(" ", "").replace("-", "").replace("_", "")
    aliases = {
        "agnes": "agnes", "agnesai": "agnes",
        "bai": "bai", "b.ai": "bai", "baiapi": "bai",
        "amd": "amd", "nv": "nv", "nvidia": "nv",
    }
    return aliases.get(key, "")


def call_glm_chat(messages, model=None, temperature=0.7, max_tokens=1500, response_format=None):
    """
    调用大模型生成内容。默认 provider 为 AgnesAI（agnes-2.5-flash），
    当配置 GLM_PROVIDER 含 "agnes"（不区分大小写）时委托 control_center.llm_client
    （兼容 OpenAI 协议、自带 key 与重试）；否则走原智谱 GLM 协议。

    参数:
        messages: list[dict]，对话消息列表，例如 [{"role": "user", "content": "..."}]。
        model: str，可选，模型名称，默认 GLM_DEFAULT_MODEL。
        temperature: float，可选，采样温度。
        max_tokens: int，可选，最大生成 token 数。
        response_format: dict，可选，例如 {"type": "json_object"} 强制 JSON 输出。

    返回值:
        str，模型生成的文本内容（已 strip）。

    异常:
        RuntimeError: API 返回错误状态、网络异常或响应为空时抛出。
    """
    # ── 走 control_center.llm_client 的渠道（复用其 key/重试）──────
    primary = _resolve_llm_client_provider()
    if primary:
        from llm_client import chat as _agnes_chat
        use_model = model or GLM_DEFAULT_MODEL
        # 上游偶发返回空 content（限流/拦截），一次空返回就把整篇生成打成失败太脆。
        # 先原渠道重试一次，仍为空再按配置顺序换备用渠道。
        # 备用渠道允许配多个：只配一个而它又恰好整体失效（余额耗尽/证书异常）时，
        # 等于根本没兜底，扩写会连着几轮全废。
        backups = [b.strip() for b in str(GLM_EMPTY_FALLBACK_PROVIDER or "").split(",")]
        backups = [b for b in backups if b and b != primary]
        plans = [(primary, use_model), (primary, use_model)] + [(b, None) for b in backups]
        content = ""
        for provider_name, plan_model in plans:
            if not provider_name:
                continue
            with GLM_CONCURRENCY_SEMAPHORE:
                try:
                    content = _agnes_chat(
                        messages,
                        model=plan_model,
                        provider=provider_name,
                        temperature=temperature,
                        max_tokens=max_tokens,
                        response_format=response_format,
                    )
                except Exception as exc:
                    app_log("warn", "glm.provider_failed", provider=provider_name, error=str(exc))
                    content = ""
            if str(content or "").strip():
                if provider_name != primary:
                    app_log("warn", "glm.fallback_provider_used", provider=provider_name)
                return content
            # llm_client 对空 content 不报错，直接返回 ''。不在这里拦下来的话，
            # 调用方只会看到「无法解析为 JSON，原文前 300 字：（空）」这种误导性报错。
            app_log("error", "glm.empty_content", provider=provider_name, model=plan_model or "")
        raise RuntimeError("模型返回空内容（可能是上游限流或内容被拦截），请重试")
    payload = {
        "model": model or GLM_DEFAULT_MODEL,
        "messages": messages,
        "temperature": temperature,
        "max_tokens": max_tokens,
    }
    if response_format:
        payload["response_format"] = response_format
    headers = {
        "Authorization": "Bearer " + GLM_API_KEY,
        "Content-Type": "application/json",
    }
    app_log("info", "glm.request", model=payload["model"], msg_len=sum(len(m.get("content", "")) for m in messages))
    _glm_t0 = time.time()
    with GLM_CONCURRENCY_SEMAPHORE:
        try:
            resp = requests.post(GLM_API_URL, json=payload, headers=headers, timeout=60)
        except Exception as exc:
            app_log("error", "glm.exception", error=str(exc))
            raise RuntimeError("GLM 请求异常: " + str(exc))
    if resp.status_code != 200:
        app_log("error", "glm.http_error", status=resp.status_code, body=resp.text[:300])
        raise RuntimeError("GLM 返回 HTTP " + str(resp.status_code) + ": " + resp.text[:300])
    try:
        data = resp.json()
    except Exception as exc:
        app_log("error", "glm.bad_json", error=str(exc), body=resp.text[:300])
        raise RuntimeError("GLM 响应不是 JSON: " + str(exc))
    if "error" in data and data.get("error"):
        app_log("error", "glm.api_error", error=data.get("error"))
        raise RuntimeError("GLM 错误: " + json.dumps(data["error"], ensure_ascii=False))
    try:      # 用量埋点（工作台统一收口；GLM 原生协议这条不走 llm_client.chat）
        from system.setting.llm_usage import record_resp as _usage_rec
        _usage_rec("media", str(GLM_PROVIDER or ""), payload["model"], data, _glm_t0, source="glm")
    except Exception:                                      # noqa: BLE001
        pass
    choices = data.get("choices") or []
    if not choices:
        app_log("error", "glm.no_choices", data=str(data)[:300])
        raise RuntimeError("GLM 无返回 choices: " + json.dumps(data, ensure_ascii=False)[:300])
    content = (choices[0].get("message") or {}).get("content") or ""
    content = content.strip()
    if not content:
        app_log("error", "glm.empty_content")
        raise RuntimeError("GLM 返回空内容")
    app_log("info", "glm.response", length=len(content), preview=content[:120])
    return content


def get_style_preset_profile(target_platform, style_key=None):
    platform = target_platform if target_platform in DEFAULT_STYLE_PROFILES else "baijiahao"
    presets = STYLE_PRESETS.get(platform) or []
    preferred = str(style_key or ACTIVE_STYLE_PRESET.get(platform) or "").strip()
    selected = next((p for p in presets if p.get("key") == preferred), None)
    if not selected and presets:
        selected = presets[0]
    return copy.deepcopy(selected) if selected else None


def get_style_profile(target_platform, style_key=None):
    platform = target_platform if target_platform in DEFAULT_STYLE_PROFILES else "baijiahao"
    if style_key:
        preset = get_style_preset_profile(platform, style_key)
        if preset:
            return preset
    return copy.deepcopy(STYLE_PROFILES.get(platform) or DEFAULT_STYLE_PROFILES[platform])


# 通用表达禁忌与去 AI 感（对所有生成强制生效，不依赖用户保存的风格配置）
# 2026-11-04 第一版：方向性劝告 → 可判定硬规则。
# 2026-11-05 第二版：按今日头条真实创作者的实测特征重写。抓了「罗马博识」「@慧姐科普」
# 两号共 4 篇真人长文（1023~2121 字）做对照，量化结果：
#   真人稿「我」0~5 次、量化事实 9~28 处、机构/法条 1~8 处；
#   我们上一版生成的稿子「我」14~37 次、量化事实 0~1 处、机构 0 处。
# 也就是说：上一版把「真人感」做成了「虚构生活小故事」（我妹、修鞋的老周、账本），
# 这恰恰是头条上最少见、也最容易被读者判成「编的」的写法。真人的「真」来自
# 信息量 + 敢下判断 + 直接对读者说话，不是来自文学化场景。
_ANTI_CLICHE_BLOCK = (
    "【真人写作硬规则】成稿要像这个领域里一个长期在写的人交出来的，不像模型生成的稿子。\n"
    "一、下列词句一律不许出现（出现一处即视为不合格，必须重写）：\n"
    " · 过渡套话：综上所述、总而言之、由此可见、值得注意的是、不难看出、众所周知、毋庸置疑、"
    "在这个…的时代、随着…的不断推进、从…的角度来看、对于…而言、一方面…另一方面、"
    "不仅仅是…更是、与其说…不如说、这正是…的意义所在；\n"
    " · 通稿词：引发广泛关注、备受瞩目、具有重要意义、起到了积极作用、提供了有力支撑、"
    "赋能、抓手、闭环、生态、维度、底层逻辑、赛道的下半场、高质量发展；\n"
    " · 结尾套话：这件事告诉我们、给我们的启示是、希望…越来越好、让我们共同期待、"
    "你怎么看、欢迎在评论区留言；\n"
    " · 说教句式（真人不会这么跟读者讲话，这三类最容易露馅）：\n"
    "   ①『记住这一点：…』『你要记住…』『划重点』——直接说事，不要先命令读者记住；\n"
    "   ②『真正的问题不在X，而在Y』『不在于…而在于…』『与其说…不如说』——"
    "这是议论文对偶句式，换成一句直白的判断；\n"
    "   ③『你细品』『懂的都懂』『眼睛是雪亮的』『不得不说』『说实话』『说白了』"
    "『有一说一』——这类起手式和收尾话一律不要，直接讲内容；\n"
    " · 伪查证：『我看了公开数据』『我查了资料』『据我了解』『有数据显示』"
    "『业内人士指出』——你没查就是没查，不许假装查过；\n"
    " · 排比三连（连续三个结构相同的短句）一律砍掉。\n"
    "二、结构禁令：\n"
    " · 不写小标题、不编号（一、二、三 / 1. 2. 3.），不做『总—分—总』；\n"
    " · 段落长度必须长短不齐：至少要有一段只有一两句话，也至少要有一段明显更长；\n"
    " · 不许每段都用同一种句式起头（比如整篇都以『这…』『对于…』开头）。\n"
    "三、绝不虚构（这是最重要的一条，破一次全篇作废）：\n"
    " · 不许引入任何具体的人：『我妹』『我同事老李』『楼下修鞋的老周』『我表弟』"
    "『我认识一个做招聘的朋友』『我听说有个跑外卖的小伙子』『有个朋友跟我说』——"
    "这些一律禁止。换个说法编人一样算违规，重点不是称呼，是凭空造一个角色出来；\n"
    " · 不许编造可被核对的事实：具体金额（128 元、少拿 412 元）、比例（17.3%）、"
    "公司政策、工资条、官方统计、专家原话、文件条款，一个都不许凭空写；\n"
    " · 尤其不许把『时点 + 数值』一起写：『今年一季度从 1800 涨到 2300 美元』"
    "『上个月降到 3.8%』『去年卖了 12 万台』——这类话读者一查就知道对不对，也最容易穿。"
    "你手上有确切数字才写，拿不准就只写方向（涨了、跌了不少、比前几年高出一截）。"
    "可以放心写的是长期稳定的结构性事实：计价单位（美元/盎司）、基准品种（上金所 AU99.99）、"
    "行业惯例、流程规则、部门归属——这些不随时间变，写错的风险很低；\n"
    " · 需要举例子时，只写「很多人」「不少企业」「有些地方」加一句普遍情形的描述，"
    "把重点放在『这类情况是什么样』，而不是『某个人怎么样』；\n"
    " · 拿不准的数字就写模糊口径（『少则几百，多则上千』『差不多一半』），宁可含糊也不许编。\n"
    "四、必须写到（少一项就重写）：\n"
    " · 至少 3 处实打实的信息点：可以是公开的规则/条款/流程、行业通行做法、"
    "能被人一眼验证的常识性事实、或者题目材料里给出的事实。写不出 3 处，说明这个题你不熟，"
    "就把篇幅放在把已知的讲透，绝不靠编故事凑；\n"
    " · 至少 2 句明确的判断（不是分析，是表态：值不值、该不该、亏不亏）。"
    "这两句里不许出现『可能』『也许』『或许』，也不许套用对偶句式，"
    "就一句直白的话，像跟人争论时脱口而出的那种；\n"
    " · 用「你」直接跟读者说话 2~6 次（『你要是遇上…』『你会发现…』），"
    "把话落到读者身上，不要全程第三人称旁观；\n"
    " · 「我」最多 3 次，且只能用于表明观点（『我认为』『我看』『我倾向于』）。"
    "禁止『我看了』『我查过』『我见过』『我经历过』这类暗示自己做过某件事的说法——"
    "你并没有这些经历，写出来就是编；\n"
    " · 写计量数据一律用阿拉伯数字：600 公里、20%、1.5 元一度、充 30 分钟、跑 400 公里、"
    "第 3 年。真人给数据都是这么给的，全写成『六百公里』『百分之二十』读起来像在讲道理，"
    "不像在给信息。只有口语化的约数才用中文（两三个人、十几年、一小会儿）。\n"
    "五、语感要求：\n"
    " · 用日常词，不用书面大词：能说『贵』就别写『价格高企』，能说『不好办』就别写『面临挑战』；\n"
    " · 句子长短要乱：长句可以套插入语，短句就四五个字，不要每句都二十来字；\n"
    " · 口语最多三处，同一个口语词（挺、倒是、反正、说白了、结果）全篇只能出现一次；\n"
    " · 不解释自己在写什么：不写『本文将从…展开』『接下来我们看看』『先说结论』。"
)


# 微头条 / 短评专用规则（2026-11-05 第四版）。
# 起因：老大贴了一篇真微头条（「43岁的王心凌」）做对照，发现上面那份长文规则套到短文上，
# 恰恰把短文写假了 —— 长文要「信息密度」，短评要「闲聊感」，是两个东西。
# 那篇真稿拆出来是这样：
#   标题「43岁的王心凌」7 个字，没有判断词；
#   正文 5 段，最长 60 字，最短 7 字，通篇只聊「烫头发显老」一件小事；
#   有具体画面（羊毛卷、姨味）、有主观联想（像蔡明）、有细节观察（右梳斜刘海、45 度左脸）；
#   0 个结构性事实、0 个结论式判断、0 条建议；结尾一句「你们觉得呢？」求互动。
# 对照我们上一版：话题宽、段长、句句有信息量、结尾必收束 —— 真人不会在 300 字里句句有目的，
# 句句有用恰恰是稿子的气味。所以短评单开一套规则：允许废话、允许岔开、禁止拔高。
_ANTI_CLICHE_BLOCK_MICRO = (
    "【微头条写法硬规则】你是在刷手机时随手发一条，不是写稿、不是评论员、不是分析师。\n"
    "一、这条长什么样（照做）：\n"
    " · 第一行一句很短的话，像标题又不像标题：可以就是「43 岁的王心凌」这种『谁 + 什么』，"
    "也可以是一句随口的话。不超过 20 字，不许带「这手笔够狠」「背后原因」「意味着什么」这类编辑腔；\n"
    " · 正文 4~6 段，段与段空一行。多数段落只有一两句话，允许某段只有半句，"
    "也允许一段只有一句问话；空行只能出现在句号/问号之后，一句话不许被空行劈成两段；\n"
    " · 全文 200~320 字。闲聊体容易写短，写不够就多说两句感慨或联想，别三句话就收尾；\n"
    " · 通篇只聊一件很小的事：一个造型、一句台词、一个标价、一个动作、一个表情。"
    "不要从这件事谈到行业、谈到趋势、谈到本质——一谈就假。\n"
    "二、必须有（少一项就重写）：\n"
    " · 至少一处具体到能看见的细节：发型是什么样、价签怎么写的、哪个动作别扭、哪句话刺耳。"
    "**细节只有两个来源**：一是题目/原帖里已经给出的东西，二是这类事物的常态"
    "（金店怎么标价、回收怎么扣费、水站怎么充值、这个发型挑不挑脸型）。"
    "凡是要写『谁做了什么事』——有人排队、表姐买了、邻居说了——一律不写，那是别人的经历，你没有；\n"
    " · 至少一处你自己的主观反应：「我觉得」「我看着有点」「有几个瞬间我想起…」「我是真没想到」。"
    "说错也没关系，这是闲聊不是判决；\n"
    " · 至少一处岔开的话：一句感慨、一句联想、一句半截话。真人发微头条本来就会有一两句没用的，"
    "句句有用就是稿子；\n"
    " · 结尾停在半空：一句随口的感慨，或者问一句「你们觉得呢」。不许总结，不许升华，不许给建议。\n"
    "三、绝对不许（这几条是上一版最重的毛病）：\n"
    " · 不许下结论式判断：「拼的是…」「说明…」「本质上是…」「这才是…」「换句话说…」"
    "「真正的关键在于…」——短评里出现这类句子，整段删掉重写；\n"
    " · 不许给建议和方案：「建议你…」「普通人该…」「最好别…」——你不是理财顾问也不是编辑；\n"
    " · 不许把话题拔高：从烫头发聊到审美焦虑、从金价聊到资产配置、从综艺聊到内容产业，同一个毛病；\n"
    " · 不许编当事人的原话和细节：『她自己说过喜欢装嫩』『视频里她穿的是深色舞台服』"
    "『现场观众都在喊』——你没看过就是没看过。只写题目里能确定的东西"
    "（年龄、被说成什么样、这件事本身），其余写你的反应，不写画面；\n"
    " · 不许拿自己当例子：『我想起自己上班久了也不折腾发型』『我平时也这样』"
    "——这也是编经历，跟编别人一样；\n"
    " · 不许用『要么…要么…』『人生就是这样』把一件小事拔成人生选择，一拔就变味；\n"
    " · 不许报题目里没有的具体数值：金价多少一克、票房多少亿、收视多少——"
    "题目没给你就别编，写『贵得离谱』『涨得吓人』比编一个数强得多；\n"
    " · 不许编假现场：「我昨天在店里看到」「我朋友刚买了」「我身边好多人都…」"
    "「我记得我妈年轻时…」「我小时候」「我家里那会儿」——一条都不许。"
    "拿不准就只写印象和常识（『我觉得这价有点离谱』），不写自己的记忆和亲眼所见；\n"
    " · 不许堆数据论证：数字只用于随口带出的量（43 岁、45 度、20 分钟），不用来支撑论点。\n"
    "四、语感：\n"
    " · 口语打底：挺、有点、愣是、属实、其实、反而；"
    "可以用一两个网络说法（姨味、加成、劝退、离谱），但最多两个，不许堆；"
    "『说实话』『说白了』这类口头语全篇合计最多一次；\n"
    " · 句子可以不完整、可以半截话、可以突然转一下，不用每句都通顺完整；\n"
    " · 别怕说一句没信息量的话，比如「这个我是真没想到」。"
)


# 虚构痕迹检测：模型被禁止编故事后，会换个说法继续编（「我认识一个做招聘的朋友」
# 「我听说有个跑外卖的小伙子」）。这里做一遍正则扫描，把命中的句子捞出来给前端提示，
# 让人一眼看到哪几句是编的，而不是整篇读下来才发现。
_FABRICATION_PATTERNS = (
    r"我(?:妹|哥|姐|弟弟|表弟|表哥|堂弟|同学|同事|朋友|邻居|房东|师傅|爸|妈)",
    r"我(?:还)?(?:认识|听说|见过|遇到)(?:一个|有个|一位|过)",
    r"有个(?:朋友|同事|邻居|小伙子|姑娘|大姐|大哥|师傅|老板|阿姨|亲戚)",
    r"身边(?:有|的)(?:个|一个|人|朋友|同事)",
    r"楼上|楼下(?:的)?(?:老|小)[\u4e00-\u9fa5]",
    # 2026-11-05 补充：模型被禁编人后，改为假装自己查过资料 / 记得具体时点数据。
    # 这两类比编人物更危险 —— 编人物读者只当是写作手法，编时点数据读者一查就知道是假的。
    r"我(?:看了|查了|查过|看过|翻过|了解到|专门去查)",
    r"据(?:我了解|公开数据|可靠消息|知情人士)",
    r"有数据(?:显示|表明)|业内人士(?:指出|表示)|专家表示",
    r"(?:今年|去年|前年|上个?月|上个?季度|本月|这周|最近)[^。，；\n]{0,12}?\d+(?:\.\d+)?",
    r"\d+多?(?:档|部)(?:节目|综艺|同类|剧)",
    r"砸(?:了)?几千万|花(?:了)?几千万|动辄几千万",
    # 微头条改闲聊体后，模型改从「旧事/记忆」里造具体（「我记得我妈年轻时买过条小金链子」）。
    r"我记得(?:我)?(?:妈|爸|家里|小时候|那会儿|当年|以前)",
    r"我小时候|我那会儿|我家里(?:那|当)",
    # 亲戚全家桶 + 假目击：真人写这些是因为真有这回事，模型写就是编。
    r"我(?:表姐|表妹|堂哥|堂姐|姑姑|舅舅|姨妈|小姨|叔叔|阿姨|爷爷|奶奶|姥姥|姥爷|侄|外甥)",
    r"(?:看到|看见|瞧见)(?:有人|几个人|一群人|好多人|不少人)",
    r"我(?:之前|以前|刚才)?(?:从)?(?:新闻|网上|微博|朋友圈)(?:上|里)?(?:看到|看到过|刷到)",
    r"我(?:一个|个|位|认识的|身边)(?:朋友|同事|亲戚|同学|邻居|老同学)",
    r"我(?:想起|想到|回忆)自己|我(?:自己|平时|平常|以前)也",
    r"(?:他|她)(?:自己)?(?:说过|曾说|曾表示|透露说|在采访里说)",
    r"(?:视频|照片|直播|现场)里(?:她|他|画面|镜头)",
)


def detect_fabrication(text):
    """扫出疑似虚构人物的句子，返回命中片段列表。只做提示，不阻断发布。"""
    text = str(text or "")
    hits = []
    for pat in _FABRICATION_PATTERNS:
        for m in re.finditer(pat, text):
            start = max(0, text.rfind("。", 0, m.start()) + 1)
            end = text.find("。", m.end())
            end = len(text) if end < 0 else end + 1
            snippet = text[start:end].strip()
            if snippet and snippet not in hits:
                hits.append(snippet[:80])
    return hits


def build_style_prompt(profile):
    min_words = _to_int(profile.get("min_words"), 700, 80, 5000)
    max_words = _to_int(profile.get("max_words"), 900, 100, 5000)
    if max_words < min_words:
        min_words, max_words = max_words, min_words
    parts = []
    # 人设优先：先告诉模型「谁在写」，语气和结构才有落点。
    # 只有 tone 没有身份时，模型默认滑向「平台内容编辑」，写出来必然是通稿腔。
    persona = _clean_setting_text(profile.get("persona"), "", 500)
    if persona:
        parts.append("你是谁（写的时候始终是这个人，不要切换成编辑/专家口吻）：" + persona)
    voice_habit = _clean_setting_text(profile.get("voice_habit"), "", 500)
    if voice_habit:
        parts.append("这个人的写作习惯：" + voice_habit)
    parts.extend([
        "标题规则：" + _clean_setting_text(profile.get("title_rule"), "标题不超过 30 个汉字，吸引人但不夸张", 500),
        "正文长度：%s~%s 字（必须写足下限，用具体事例、细节、对话填充，严禁提前收尾，未达下限视为失败）" % (min_words, max_words),
        "语气风格：" + _clean_setting_text(profile.get("tone"), "客观、稳健、事实导向", 700),
        "结构要求：" + _clean_setting_text(profile.get("structure"), "结构清晰，分段适合手机阅读", 900),
    ])
    forbidden = _clean_setting_text(profile.get("forbidden"), "", 700)
    if forbidden:
        parts.append("禁止出现或尽量规避：" + forbidden)
    extra_prompt = _clean_setting_text(profile.get("extra_prompt"), "", 1200)
    if extra_prompt:
        parts.append("额外要求：" + extra_prompt)
    advanced_fields = [
        ("目标读者", "audience"),
        ("选题角度", "angle"),
        ("开头方式", "opening"),
        ("段落节奏", "paragraph_rule"),
        ("结尾方式", "ending"),
        ("话题标签规则", "hashtag_rule"),
        ("参考素材使用", "material_usage"),
        ("安全边界", "safety_rule"),
    ]
    for label, key in advanced_fields:
        value = _clean_setting_text(profile.get(key), "", 900)
        if value:
            parts.append(label + "：" + value)
    stance = str(profile.get("stance") or "neutral").strip().lower()
    stance_instruction = {
        "strong": "立场表达：鲜明表达观点和态度，用词有锋芒、敢下判断，避免温吞中立的'综上所述'式收尾。",
        "opinionated": "立场表达：允许并鼓励给出明确个人判断和倾向，不要全程中立。",
        "neutral": "立场表达：保持中立稳妥，事实导向。",
    }.get(stance, "立场表达：保持中立稳妥，事实导向。")
    parts.append(stance_instruction)
    # 短评（微头条一类，字数上限 ≤400）用「闲聊体」规则；长文才用「信息密度」那套。
    # 两套规则的目标相反：长文要句句有货，短评要敢说废话 —— 混用会两头不讨好。
    parts.append(_ANTI_CLICHE_BLOCK_MICRO if max_words <= 400 else _ANTI_CLICHE_BLOCK)
    return "\n".join("- " + p for p in parts if p)


def _build_stance_persona(stance):
    """根据立场档位生成 system prompt 的人设约束，始终保留安全边界。"""
    safety = "禁止生成中国领导人相关内容；请避免违法违规、攻击性、医疗投资建议等内容。"
    if stance == "strong":
        stance_text = "可以鲜明表达立场和态度，用词有锋芒、敢下判断，但仍只基于事实、不造谣、不人身攻击、不违法违规。"
    elif stance == "opinionated":
        stance_text = "允许带有明确个人观点和判断，可以适当表达倾向，但仍基于事实、不夸大。"
    else:
        stance_text = "立场中立，事实导向，表述稳健。"
    return stance_text + safety


def _scan_json_strings(text):
    """扫出文本里所有 JSON 字符串字面量（正确处理转义）；末尾被截断未闭合的也返回。"""
    out = []
    i, n = 0, len(text)
    while i < n:
        if text[i] != '"':
            i += 1
            continue
        j, buf, closed = i + 1, [], False
        while j < n:
            ch = text[j]
            if ch == "\\" and j + 1 < n:
                buf.append(text[j:j + 2])
                j += 2
                continue
            if ch == '"':
                closed = True
                break
            buf.append(ch)
            j += 1
        out.append("".join(buf))
        i = j + 1 if closed else n
    return out


def _unescape_json_str(s):
    try:
        return json.loads('"' + s + '"')
    except Exception:
        return s.replace("\\n", "\n").replace('\\"', '"').replace("\\\\", "\\")


_ARTICLE_KEY_NAMES = {"title", "content", "analysis"}


def _salvage_article_json(text):
    """模型输出畸形时尽力抢救 title/content，避免一次几十秒的生成白跑。

    实测遇到的两种畸形：
      1. 段落被写成多个 JSON key：{"title":"T","content":"第一段","第二段","第三段"}
      2. 输出被 max_tokens 截断，最后一个字符串没有收尾引号
    做法：按出现顺序取出全部字符串字面量，丢掉 title/content/analysis 这几个键名本身，
    第一个留下来的当标题，其余按顺序用空行拼回正文。
    """
    if "{" not in text:
        return None
    parts = _scan_json_strings(text[text.index("{") + 1:])
    vals = [_unescape_json_str(p).strip() for p in parts]
    vals = [v for v in vals if v and v.lower() not in _ARTICLE_KEY_NAMES]
    if len(vals) < 2:
        return None
    title, paragraphs = vals[0], vals[1:]
    analysis = ""
    if '"analysis"' in text and len(paragraphs) > 1:
        analysis = paragraphs.pop()          # analysis 键在最后，末段归给它
    content = "\n\n".join(paragraphs).strip()
    if not content:
        return None
    return {"title": title, "content": content, "analysis": analysis}


def parse_glm_article_json(raw, context="GLM 输出"):
    text = str(raw or "").strip()
    fence_match = re.match(r"^```(?:json)?\s*([\s\S]*?)\s*```$", text, re.IGNORECASE)
    if fence_match:
        text = fence_match.group(1).strip()
    obj = None
    try:
        obj = json.loads(text)
    except Exception:
        try:
            start = text.index("{")
            end = text.rindex("}")
            obj = json.loads(text[start:end + 1])
        except Exception:
            title_m = re.search(r'(?:^|\n)\s*[#＃]?\s*(?:标题|title)\s*[:：]\s*(.+)', text, re.IGNORECASE)
            body_m = re.search(r'(?:^|\n)\s*[#＃]?\s*(?:正文|content|body)\s*[:：]\s*([\s\S]+)', text, re.IGNORECASE)
            if title_m and body_m:
                obj = {"title": title_m.group(1).strip(), "content": body_m.group(1).strip()}
            else:
                obj = _salvage_article_json(text)
                if obj:
                    app_log("warn", "glm.parse_salvaged", context=context,
                            chars=len(obj.get("content") or ""))
                else:
                    app_log("error", "glm.parse_fail", context=context, raw=str(raw or "")[:500])
                    raise RuntimeError("无法解析 %s 为 JSON\n原文前300字: %s" % (context, str(raw or "")[:300]))
    if not isinstance(obj, dict):
        raise RuntimeError("%s 不是 JSON 对象" % context)
    return obj


def _count_article_words(text):
    """
    统计正文字数（中文字符 + 英文/数字词），与风格测试路径口径保持一致。

    参数:
        text: str，正文。

    返回值:
        int，字数。
    """
    counter = globals().get("count_style_output_words")
    if callable(counter):
        try:
            return int(counter(text) or 0)
        except Exception:
            pass
    return len(re.sub(r"\s+", "", str(text or "")))


def expand_hotspot_commentary(title, content, min_words, max_words, rounds=3):
    """
    正文没写够下限时按段追加内容，直到达标或用完重试轮次。

    整篇重写常常又把长度压回去，所以只做增量追加：让模型续写若干段，
    本地拼到原文后面，既能补字数又不会丢掉已经写好的细节。

    参数:
        title: str，文章标题。
        content: str，已有正文。
        min_words: int，风格配置的字数下限。
        max_words: int，风格配置的字数上限。
        rounds: int，最多续写轮次。上游限流/超时是临时故障，某一轮失败不会提前放弃。

    返回值:
        (content, words, attempts)：补齐后的正文、最终字数、每轮尝试明细。
    """
    current = str(content or "").strip()
    before = _count_article_words(current)
    count = before
    attempts = []
    if count >= min_words:
        return current, count, attempts
    for round_index in range(1, rounds + 1):
        target = (min_words + max_words) // 2
        room = max(60, max_words - count)
        gap = max(80, min(target - count, room))
        paras = max(1, int(round(gap / 180.0)))
        system_prompt = (
            "你是中文内容续写编辑。任务是在保持原意、风格和结构的前提下补写后续段落，"
            "禁止灌水、堆砌空话或重复已有句子。禁止生成中国领导人相关内容。"
        )
        user_prompt = (
            "下面这篇点评文章正文只有 %s 字，没达到平台要求的下限 %s 字，请续写补足。\n"
            "标题：%s\n\n"
            "已有正文：\n%s\n\n"
            "续写要求：\n"
            "1) 接着已有正文的语境往下写，不重复已有内容、不重写开头；\n"
            "2) 新增 %s 个自然段，合计 %s~%s 字，用具体事例、数据、场景、人物细节填充；\n"
            "3) 保持原有语气与口语化节奏，衔接自然，看不出拼凑痕迹；\n"
            "4) 不出现 AI、ChatGPT、GLM、模型 等字眼；\n"
            "5) 直接输出续写正文纯文本，段落之间用空行分隔，不要任何解释、标题或编号。"
        ) % (count, min_words, title, current[:2500], paras, gap, gap + 60)
        try:
            raw = call_glm_chat([
                {"role": "system", "content": system_prompt},
                {"role": "user", "content": user_prompt},
            ], temperature=0.5, max_tokens=max(800, min(4000, (gap + 200) * 4)))
        except RuntimeError as exc:
            # 上游限流/超时往往只持续几秒：这里直接放弃会让正文字数永久不达标，
            # 所以记一笔、歇一下再试下一轮
            attempts.append({"round": round_index, "error": str(exc)[:160]})
            app_log("warn", "glm.expand_round_failed", round=round_index, error=str(exc)[:160])
            time.sleep(3.0)
            continue
        extra = str(raw or "").strip()
        # 模型偶尔多带一层开头标签，会当成正文写进编辑器
        extra = re.sub(r"^(?:续写|新增段落|正文|输出)[：:]\s*", "", extra).strip('"').strip("'").strip()
        added = _count_article_words(extra)
        if added < 40:
            attempts.append({"round": round_index, "added": added, "skipped": "too_short"})
            time.sleep(1.5)
            continue
        current = (current + "\n\n" + extra).strip()
        count = _count_article_words(current)
        attempts.append({"round": round_index, "added": added, "total": count})
        app_log("info", "glm.commentary_expanded", round=round_index, before=before,
                added=added, total=count, min_words=min_words)
        if count >= min_words:
            break
    return current, count, attempts


def generate_hotspot_commentary(hotspot_title, platform_label="微博热搜", target_platform="baijiahao", style_key=None, profile=None, max_chars=None, _retry=False):
    """
    基于热榜词条调用 GLM 生成可发布的点评文章（含标题与正文）。

    参数:
        hotspot_title: str，热榜原始词条。
        platform_label: str，可选，热点来源描述，用于提示词。
        target_platform: str，可选，目标发布平台。
        _retry: bool，内部用，标记这是完整性质检失败后的第二次生成，避免无限重试。

    返回值:
        dict，包含 title（不超过 30 字）和 content（800 字左右正文）字段。

    异常:
        RuntimeError: 调用 GLM 失败或解析结果失败时抛出。
    """
    if not hotspot_title or not str(hotspot_title).strip():
        raise RuntimeError("热点标题不能为空")
    hotspot_title = str(hotspot_title).strip()
    target_platform = target_platform if target_platform in DEFAULT_STYLE_PROFILES else "baijiahao"
    assert_not_political_content(hotspot_title, "热点点评生成")
    target_name = hotspot_publish_platform_name(target_platform) if "hotspot_publish_platform_name" in globals() else PLATFORM_NAMES.get(target_platform, target_platform)
    prof = profile if isinstance(profile, dict) else get_style_profile(target_platform, style_key=style_key)
    editor_role = prof.get("label") or target_name
    style_prompt = build_style_prompt(prof)
    stance = str(prof.get("stance") or "neutral").strip().lower()
    stance_persona = _build_stance_persona(stance)
    if target_platform == "toutiao_micro":
        char_limit = int(max_chars) if max_chars and int(max_chars) > 0 else 0
        char_req = ("字数控制在 " + str(char_limit) + " 字左右（含标点），不要明显超出也不要过短；"
                    if char_limit else "短小精悍，一两条即可，不必写长；")
        system_prompt = (
            "你是微头条真人短评作者。写法要像信息流里自然发出的一条短评，"
            "不是公众号文章、新闻通稿、AI总结或安全提示模板。\n" + stance_persona
        )
        user_prompt = (
            "请基于下面这条" + platform_label + "热点，写一条适合发布到微头条的中文短评。\n"
            "热点：" + hotspot_title + "\n\n"
            "平台风格配置：\n" + style_prompt + "\n\n"
            "微头条要求：\n"
            "1) 第一段直接像真人刷到热点后的反应，不写“背景是”“据了解”“建议大家”“保护信息安全，从细节做起”等模板句；\n"
            "2) 不写成长文章，不做三段式科普总结，不机械列点；\n"
            "3) 有具体对象、具体场景和一个自然观点，语气克制但有人味；\n"
            "4) 可带 0~2 个自然话题标签，不堆关键词；\n"
            "5) 不出现 AI、ChatGPT、GLM、模型 等字眼；\n"
            "6) 禁止生成中国领导人相关内容；\n"
            "7) " + char_req + "\n"
            "8) 结尾必须是一句写完整的话，以。？！收尾；话题标签只能另起一行放在正文之后，"
            "不要把半句话丢在结尾，也不要用标签代替结尾标点；\n"
            "9) 必须严格输出 JSON，且仅输出 JSON，结构为 {\"title\": \"...\", \"content\": \"...\"}，"
            "content 段落用 \\n\\n 分隔。"
        )
        temperature = 0.48
    else:
        system_prompt = (
            "你是这个领域里一个长期在写的人，不是内容编辑也不是助手。按下面这份作者人设写，"
            "靠你知道的东西和能查证的事实撑住稿子，不靠编故事：宁可写『很多人』『不少地方』，"
            "也绝不捏造具体人名、一场对话、一个数字。\n"
            + stance_persona
            + "\n不要写成通稿、科普稿或 AI 总结：不用『首先/其次/最后』，不写小标题，不写『从多方视角来看』这类空泛过渡。"
        )
        user_prompt = (
            "请基于下面这条" + platform_label + "热点，写一篇适合发布到" + target_name + "的中文点评文章。\n"
            "热点：" + hotspot_title + "\n\n"
            "平台风格配置：\n" + style_prompt + "\n\n"
            "通用要求：\n"
            "1) 必须紧扣上面这条热点展开，第一段就要点明它，所有段落、例子和细节都服务于该主题，不得跑题写无关内容或无关人物；\n"
            "2) 不出现 AI、ChatGPT、GLM、模型 等字眼；\n"
            "3) 禁止生成中国领导人相关内容；\n"
            "4) 必须严格输出 JSON，且仅输出 JSON，结构为 {\"title\": \"...\", \"content\": \"...\"}，"
            "content 段落用 \\n\\n 分隔。\n"
            "【再次强调】全文只能围绕上面『热点』这一件事展开，绝不许写共享单车、木工、邻居等无关社会现象或无关人物。"
        )
        temperature = 0.45
    # 按目标字数估算 token 上限（中文约 1 字 ≈ 1.6 token，留足余量）
    # 固定 2000 会把长文截断：实测 900 字下限的风格只能写出 600 字就停了
    if target_platform == "toutiao_micro" and max_chars and int(max_chars) > 0:
        max_tokens = int(max_chars) * 2 + 200
    else:
        profile_max_words = _to_int(prof.get("max_words"), 900, 100, 5000)
        # thinking 模型的思考 token 也占预算，给足余量（口径同 /api/style/test）
        max_tokens = max(2500, min(14000, (profile_max_words + 300) * 4 + 2000))
    raw = call_glm_chat([
        {"role": "system", "content": system_prompt},
        {"role": "user", "content": user_prompt},
    ], temperature=temperature, max_tokens=max_tokens, response_format={"type": "json_object"})
    obj = parse_glm_article_json(raw, context="热点点评生成")
    title = (obj.get("title") or "").strip().strip('"').strip("'")
    content = (obj.get("content") or "").strip()
    if isinstance(content, list):
        content = "\n\n".join(str(p).strip() for p in content if str(p).strip())
    if not title or not content:
        app_log("error", "glm.missing_field", obj=str(obj)[:300])
        raise RuntimeError("GLM 输出缺少 title/content: " + json.dumps(obj, ensure_ascii=False)[:300])
    if len(title) > 60:
        title = title[:60]
    # 字数硬校验：模型经常提前收尾，不达标的正文会被平台当低质内容限流
    if target_platform != "toutiao_micro":
        min_words = _to_int(prof.get("min_words"), 700, 80, 5000)
        max_words = _to_int(prof.get("max_words"), 900, 100, 5000)
        if max_words < min_words:
            min_words, max_words = max_words, min_words
        words = _count_article_words(content)
        if words < min_words:
            original_words = words
            content, words, attempts = expand_hotspot_commentary(title, content, min_words, max_words)
            # before / after 必须同口径（都按中文字数），拿字符数当 before 会看不出到底补了多少
            app_log("info" if words >= min_words else "warn", "glm.word_count_check",
                    before=original_words, after=words, chars=len(str(content or "")),
                    min_words=min_words, max_words=max_words, attempts=attempts)
    else:
        # 微头条不做上限校验（本来就要短），但**下限和完整性要管**：
        # 实测有一次只生成了 44 字并且断在半句「教程拍得光鲜亮丽，什么」，
        # 微头条侧又完全不校验，半句话就这么发出去了。
        micro_min = max(40, int((max_chars or 300) * 0.3))
        words = _count_article_words(content)
        # 话题标签（#xx）是提示词允许的正常收尾方式，判"结尾断句"前必须先剥掉尾部标签，
        # 否则带标签的完整稿会被整批误杀（实测 229~312 字的成品都被判成断句）。
        # 注意头条系常见「#标签#」写法（后面还挂一个井号），所以标签尾巴上的 # 也要吃掉
        tail_body = re.sub(r"(?:\s*#[^\s#]+#?)+\s*$", "", content.strip())
        if not tail_body.strip():
            tail_body = content.strip()
        truncated = not re.search(r'[。！？…”）】』」"\'.!?]$', tail_body)
        if words < micro_min or truncated:
            app_log("warn", "glm.micro_incomplete", words=words, min_words=micro_min,
                    truncated=truncated, tail=content.strip()[-16:], retry=_retry)
            # 模型偶尔写一半就收尾，重生成一次再判，别因为一次采样就把这条热点判死
            if not _retry:
                app_log("info", "glm.micro_retry", words=words, min_words=micro_min)
                return generate_hotspot_commentary(
                    hotspot_title, platform_label=platform_label, target_platform=target_platform,
                    style_key=style_key, profile=profile, max_chars=max_chars, _retry=True)
            raise RuntimeError("微头条正文不完整（%d 字%s），已中止发布" % (
                words, "、结尾断句" if truncated else ""))
    article = {"title": title, "content": content}
    assert_not_political_content(article, "热点点评生成结果")
    return article


@app.route("/api/hotspots/<int:hotspot_id>/generate", methods=["POST"])
def generate_hotspot_article(hotspot_id):
    """
    根据指定热点条目生成 GLM 点评文章并落库到 articles 表，便于后续编辑发布。

    参数:
        hotspot_id: int，hotspots 表主键。

    返回值:
        Flask JSON 响应，包含新建的 article 记录。

    异常:
        本接口不向外抛出异常；找不到热点或 GLM 调用失败时返回 JSON 错误。
    """
    with get_db() as conn:
        row = conn.execute("SELECT * FROM hotspots WHERE id=?", (hotspot_id,)).fetchone()
    if not row:
        return jsonify({"detail": "热点不存在"}), 404
    hotspot = row_to_dict(row)
    try:
        data = request.get_json(silent=True) or {}
        target_platform = data.get("platform") or "baijiahao"
        style_key = data.get("style_key") or None
        profile_override = data.get("profile")
        article = generate_hotspot_commentary(
            hotspot["title"],
            platform_label=hotspot_source_label(hotspot.get("platform")),
            target_platform=target_platform,
            style_key=style_key,
            profile=profile_override,
        )
    except RuntimeError as exc:
        status = 400 if "禁止生成或发布" in str(exc) else 500
        return jsonify({"detail": str(exc), "blocked": status == 400}), status
    # summary 存正文摘要（事故修复：之前写「热点点评 - …」元信息）
    _plain = re.sub(r"<[^>]+>", " ", article.get("content") or "")
    _plain = re.sub(r"\s+", " ", _plain).strip()
    summary = _plain[:120]
    with get_db() as conn:
        cur = conn.execute(
            "INSERT INTO articles (title, content, summary) VALUES (?,?,?)",
            (article["title"], article["content"], summary[:240])
        )
        conn.commit()
        new_row = conn.execute("SELECT * FROM articles WHERE id=?", (cur.lastrowid,)).fetchone()
    return jsonify({"ok": True, "article": row_to_dict(new_row), "hotspot": hotspot})


def generate_hotspot_interpretation(hotspot_title, platform_label="微博热搜",
                                    depth="standard", extra_context=None):
    """
    基于热榜词条调用 agnes（默认 agnes-2.5-flash）生成一段「AI 复盘解读」：
    区别于 generate_hotspot_commentary（面向发布的短评/文章），复盘解读更偏
    信息梳理与多维分析（事件脉络、影响面、不同视角、后续关注点），不做发布适配。

    参数:
        hotspot_title: str，热榜原始词条。
        platform_label: str，热点来源描述，用于提示词。
        depth: "standard" | "deep"，影响解读篇幅。
        extra_context: str，可选，额外背景信息。

    返回值:
        dict: {"title": str, "content": str}。

    异常:
        RuntimeError: 调用 agnes 失败或敏感内容拦截时抛出。
    """
    if not hotspot_title or not str(hotspot_title).strip():
        raise RuntimeError("热点标题不能为空")
    hotspot_title = str(hotspot_title).strip()
    assert_not_political_content(hotspot_title, "热点复盘解读")
    max_tokens = 2200 if depth == "deep" else 1400
    system_prompt = (
        "你是一名客观冷静的中文热点分析师，擅长把一条热搜事件拆解清楚："
        "厘清事件脉络、点明关键事实与常见误解、分析影响面与不同立场、"
        "给出后续值得关注的信号。不使用任何平台营销腔，不写 AI 模板句，"
        "不编造未经确认的信息；若信息不足，明确说明『目前公开信息有限』。"
    )
    user_prompt = (
        f"请对下面这条{platform_label}热点做一段「复盘解读」：\n"
        f"热点：{hotspot_title}\n\n"
    )
    if extra_context:
        user_prompt += f"补充背景：{extra_context}\n\n"
    user_prompt += (
        "要求：\n"
        "1) 第一段一句话概括事件核心；\n"
        "2) 用 3-5 个要点展开（事件脉络 / 关键事实与误区 / 影响面 / 不同视角 / 后续信号）；\n"
        "3) 不站队、不煽动、不预测未发生的确定性结论；\n"
        "4) 全部用简体中文，段落用换行分隔，不要海量列点嵌套。\n"
    )
    raw = call_agnes_chat([
        {"role": "system", "content": system_prompt},
        {"role": "user", "content": user_prompt},
    ], temperature=0.5, max_tokens=max_tokens)
    content = (raw or "").strip()
    if not content:
        raise RuntimeError("agnes 返回为空")
    assert_not_political_content(content, "热点复盘解读结果")
    return {"title": hotspot_title, "content": content}


@app.route("/api/hotspots/<int:hotspot_id>/interpret", methods=["POST"])
def interpret_hotspot(hotspot_id):
    """
    对指定热点生成「AI 复盘解读」（agnes-2.5-flash），可选落库到 articles 表。

    body: {platform?: str, depth?: "standard"|"deep", save?: bool,
           content?: str, title?: str}
    返回: {ok, hotspot, interpretation:{title,content}, article_id?}
    - 不传 content：实时调用 agnes 生成解读。
    - 传 content（save=true）：直接把已生成的解读落库，避免重复调用。
    """
    with get_db() as conn:
        row = conn.execute("SELECT * FROM hotspots WHERE id=?", (hotspot_id,)).fetchone()
    if not row:
        return jsonify({"detail": "热点不存在"}), 404
    hotspot = row_to_dict(row)
    try:
        data = request.get_json(silent=True) or {}
        depth = data.get("depth") or "standard"
        save = bool(data.get("save", False))
        provided_content = data.get("content")
        if save and provided_content:
            # 复用前端已生成的解读，直接落库
            result = {"title": data.get("title") or hotspot["title"],
                      "content": provided_content}
        else:
            result = generate_hotspot_interpretation(
                hotspot["title"],
                platform_label=hotspot_source_label(hotspot.get("platform")),
                depth=depth,
            )
    except RuntimeError as exc:
        status = 400 if "禁止生成或发布" in str(exc) else 500
        return jsonify({"detail": str(exc), "blocked": status == 400}), status
    article_id = None
    if save:
        summary = "热点复盘解读 - " + (hotspot.get("platform") or "") + " - " + hotspot["title"]
        with get_db() as conn:
            cur = conn.execute(
                "INSERT INTO articles (title, content, summary) VALUES (?,?,?)",
                (result["title"], result["content"], summary[:240])
            )
            conn.commit()
            article_id = cur.lastrowid
    return jsonify({"ok": True, "hotspot": hotspot,
                    "interpretation": result, "article_id": article_id})


HOTSPOT_PUBLISH_PLATFORMS = ("baijiahao", "weixin", "toutiao", "toutiao_micro")


def hotspot_publish_platform_name(platform):
    if platform == "toutiao_micro":
        return "微头条"
    return PLATFORM_NAMES.get(platform, platform)


def list_hotspot_queue_rows():
    with get_db() as conn:
        rows = conn.execute("""
            SELECT q.*,
                   h.title AS hotspot_title,
                   h.platform AS hotspot_platform,
                   h.heat_score AS hotspot_heat_score,
                   a.title AS article_title
            FROM hotspot_publish_queue q
            LEFT JOIN hotspots h ON q.hotspot_id = h.id
            LEFT JOIN articles a ON q.article_id = a.id
            ORDER BY
                CASE q.status
                    WHEN 'running' THEN 0
                    ELSE 1
                END,
                datetime(COALESCE(q.finished_at, q.started_at, q.created_at)) DESC,
                q.id DESC
        """).fetchall()
    result = []
    for row in rows:
        item = dict(row)
        item["target_platform_label"] = hotspot_publish_platform_name(item.get("target_platform"))
        item["style_label"] = style_preset_label(item.get("target_platform"), item.get("style_key"))
        raw_result = item.get("result_json")
        if raw_result:
            try:
                item["result"] = json.loads(raw_result)
            except Exception:
                item["result"] = raw_result
        else:
            item["result"] = None
        result.append(item)
    return result


def mark_hotspot_queue_status(queue_id, status, article_id=None, result=None, error_msg=None, started=False, finished=False):
    fields = ["status=?"]
    values = [status]
    now = datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    if article_id is not None:
        fields.append("article_id=?")
        values.append(article_id)
    if result is not None:
        fields.append("result_json=?")
        values.append(json.dumps(result, ensure_ascii=False))
    if error_msg is not None:
        fields.append("error_msg=?")
        values.append(str(error_msg)[:1000])
    if status in ("running", "success"):
        fields.append("error_msg=?")
        values.append(None)
    if status == "running":
        fields.append("result_json=?")
        values.append(None)
        fields.append("finished_at=?")
        values.append(None)
    if started:
        fields.append("started_at=?")
        values.append(now)
    if finished:
        fields.append("finished_at=?")
        values.append(now)
    values.append(queue_id)
    with get_db() as conn:
        conn.execute("UPDATE hotspot_publish_queue SET " + ", ".join(fields) + " WHERE id=?", values)
        conn.commit()


def start_hotspot_queue_worker():
    global _hotspot_queue_running
    with _hotspot_queue_lock:
        if _hotspot_queue_running:
            return False, "running"
        with get_db() as conn:
            count = conn.execute(
                "SELECT COUNT(*) AS c FROM hotspot_publish_queue WHERE status IN ('queued','stopped')"
            ).fetchone()["c"]
        if count <= 0:
            return False, "empty"
        _hotspot_queue_running = True
    clear_hotspot_queue_stop()
    thread = threading.Thread(target=execute_hotspot_queue_worker, daemon=True)
    thread.start()
    return True, "started"


def execute_hotspot_queue_worker():
    global _hotspot_queue_running
    app_log("info", "hotspot_queue.start")
    try:
        while True:
            if hotspot_queue_should_stop():
                app_log("info", "hotspot_queue.stop_before_next")
                break
            with get_db() as conn:
                row = conn.execute(
                    "SELECT * FROM hotspot_publish_queue WHERE status IN ('queued','stopped') ORDER BY id ASC LIMIT 1"
                ).fetchone()
            if not row:
                break
            if hotspot_queue_should_stop():
                app_log("info", "hotspot_queue.stop_before_item", queue_id=row["id"])
                break
            item = dict(row)
            queue_id = item["id"]
            app_log("info", "hotspot_queue.item_start", queue_id=queue_id, hotspot_id=item.get("hotspot_id"), platform=item.get("target_platform"))
            mark_hotspot_queue_status(queue_id, "running", started=True)
            try:
                result = run_hotspot_comment_publish(
                    item["hotspot_id"],
                    target_platform=item.get("target_platform") or "baijiahao",
                    risk_level=item.get("risk_level") or DEFAULT_RISK_LEVEL,
                    article_id=item.get("article_id"),
                    queue_id=queue_id,
                    style_key=item.get("style_key") or None,
                    max_chars=item.get("max_chars"),
                )
                if hotspot_queue_should_stop():
                    mark_hotspot_queue_status(
                        queue_id,
                        "stopped",
                        result=result,
                        error_msg="用户已停止队列，可再次开启继续",
                        finished=True,
                    )
                    app_log("info", "hotspot_queue.item_stopped", queue_id=queue_id)
                    break
                article_id = (result.get("article") or {}).get("id")
                mark_hotspot_queue_status(queue_id, "success", article_id=article_id, result=result, finished=True)
                app_log("info", "hotspot_queue.item_success", queue_id=queue_id, article_id=article_id)
            except HotspotPublishError as exc:
                payload = exc.payload or {"detail": str(exc)}
                article_id = (payload.get("article") or {}).get("id") if isinstance(payload, dict) else None
                detail = payload.get("detail") if isinstance(payload, dict) else str(exc)
                mark_hotspot_queue_status(queue_id, "failed", article_id=article_id, result=payload, error_msg=detail, finished=True)
                app_log("error", "hotspot_queue.item_failed", queue_id=queue_id, error=detail)
            except Exception as exc:
                mark_hotspot_queue_status(queue_id, "failed", error_msg=str(exc), finished=True)
                app_log("error", "hotspot_queue.item_exception", queue_id=queue_id, error=str(exc))
    finally:
        with _hotspot_queue_lock:
            _hotspot_queue_running = False
        app_log("info", "hotspot_queue.finish")


def stop_hotspot_queue_worker():
    was_running = request_hotspot_queue_stop()
    stopped_count = 0
    with get_db() as conn:
        cur = conn.execute(
            """
            UPDATE hotspot_publish_queue
            SET status='stopped',
                error_msg='用户已停止队列，可再次开启继续',
                finished_at=datetime('now','localtime')
            WHERE status='running'
            """
        )
        stopped_count = cur.rowcount or 0
        conn.commit()
    if not was_running and stopped_count <= 0:
        clear_hotspot_queue_stop()
    app_log("info", "hotspot_queue.stop_requested", running=was_running, stopped=stopped_count)
    return was_running, stopped_count


@app.route("/api/hotspot-queue", methods=["GET"])
def list_hotspot_queue():
    return jsonify({
        "running": hotspot_queue_is_running(),
        "stop_requested": hotspot_queue_should_stop(),
        "items": list_hotspot_queue_rows(),
    })


def enqueue_hotspot(hotspot_id, target_platform=None, risk_level=None, style_key=None, max_chars=None):
    """
    将指定热点加入发布队列（纯逻辑，供路由与自动入队共用）。

    返回值:
        dict，例如 {ok: True, queue_id: int} 或 {ok: False, reason: str, dup?: bool}。
    """
    target_platform = target_platform or "baijiahao"
    risk_level = risk_level or DEFAULT_RISK_LEVEL
    style_key = normalize_style_key(target_platform, style_key)
    if target_platform not in HOTSPOT_PUBLISH_PLATFORMS:
        return {"ok": False, "reason": "热点队列暂只支持百家号、微信公众号、头条文章和微头条"}
    mc = int(max_chars) if max_chars and int(max_chars) > 0 else None
    with get_db() as conn:
        # 兼容旧表：确保 max_chars 列存在（幂等）
        try:
            conn.execute("ALTER TABLE hotspot_publish_queue ADD COLUMN max_chars INTEGER")
            conn.commit()
        except Exception:
            pass
        hotspot = conn.execute("SELECT id, title FROM hotspots WHERE id=?", (hotspot_id,)).fetchone()
        if not hotspot:
            return {"ok": False, "reason": "热点不存在"}
        # 去重不能只看 hotspot_id：同一条新闻会在多个来源榜重复出现（如 bilibili 和
        # bilibili-hot-search 各一条），按 id 挡不住，结果就是同一新闻写了又写、发布完还剩草稿。
        # 所以同标题热点只要在该平台有活跃队列项（或已成功发布）都视为已入队。
        existing = conn.execute(
            "SELECT q.id FROM hotspot_publish_queue q JOIN hotspots h2 ON h2.id = q.hotspot_id"
            " WHERE (q.hotspot_id = ? OR TRIM(h2.title) = TRIM(?))"
            "   AND q.target_platform = ?"
            "   AND q.status IN ('queued','running','stopped','drafting','drafted','success')",
            (hotspot_id, hotspot["title"], target_platform),
        ).fetchone()
        if existing:
            return {"ok": False, "reason": "该热点（或同标题热点）已在该平台处理过", "queue_id": existing["id"], "dup": True}
        cur = conn.execute(
            "INSERT INTO hotspot_publish_queue (hotspot_id, target_platform, style_key, risk_level, max_chars) VALUES (?,?,?,?,?)",
            (hotspot_id, target_platform, style_key, risk_level, mc),
        )
        conn.commit()
        queue_id = cur.lastrowid
    app_log("info", "hotspot_queue.add", queue_id=queue_id, hotspot_id=hotspot_id, platform=target_platform, style_key=style_key, max_chars=mc)
    return {"ok": True, "queue_id": queue_id}


@app.route("/api/hotspots/<int:hotspot_id>/queue", methods=["POST"])
def add_hotspot_to_queue(hotspot_id):
    data = request.get_json() or {}
    result = enqueue_hotspot(
        hotspot_id,
        target_platform=data.get("platform"),
        risk_level=data.get("risk_level"),
        style_key=data.get("style_key"),
        max_chars=data.get("max_chars"),
    )
    if not result.get("ok"):
        detail = result.get("reason") or "入队失败"
        status = 404 if "不存在" in detail else 400
        return jsonify({"detail": detail}), status
    return jsonify({
        "ok": True,
        "queue_id": result["queue_id"],
        "running": hotspot_queue_is_running(),
        "items": list_hotspot_queue_rows(),
    }), 201


@app.route("/api/hotspot-queue/start", methods=["POST"])
def start_hotspot_queue():
    started, state = start_hotspot_queue_worker()
    return jsonify({
        "ok": True,
        "started": started,
        "state": state,
        "running": hotspot_queue_is_running(),
        "stop_requested": hotspot_queue_should_stop(),
        "items": list_hotspot_queue_rows(),
    })


@app.route("/api/hotspot-queue/stop", methods=["POST"])
def stop_hotspot_queue():
    was_running, stopped_count = stop_hotspot_queue_worker()
    return jsonify({
        "ok": True,
        "stopped": bool(was_running or stopped_count),
        "running": hotspot_queue_is_running(),
        "stop_requested": hotspot_queue_should_stop(),
        "stopped_count": stopped_count,
        "items": list_hotspot_queue_rows(),
    })


@app.route("/api/hotspot-queue/<int:queue_id>", methods=["DELETE"])
def delete_hotspot_queue_item(queue_id):
    with get_db() as conn:
        row = conn.execute("SELECT status FROM hotspot_publish_queue WHERE id=?", (queue_id,)).fetchone()
        if not row:
            return jsonify({"detail": "队列任务不存在"}), 404
        if row["status"] == "running":
            return jsonify({"detail": "任务执行中，暂不能删除"}), 400
        conn.execute("DELETE FROM hotspot_publish_queue WHERE id=?", (queue_id,))
        conn.commit()
    return jsonify({"ok": True, "running": hotspot_queue_is_running(), "items": list_hotspot_queue_rows()})


@app.route("/api/hotspot-queue/batch", methods=["POST"])
def batch_delete_hotspot_queue_items():
    """批量删除热点发布队列任务（跳过执行中的任务）。"""
    data = request.get_json() or {}
    ids = data.get("ids") or []
    if not isinstance(ids, list) or not ids:
        return jsonify({"detail": "ids 不能为空"}), 400
    ids = [int(i) for i in ids if isinstance(i, (int, str)) and str(i).strip().lstrip("-").isdigit()]
    if not ids:
        return jsonify({"detail": "ids 无效"}), 400
    deleted = 0
    skipped_running = 0
    not_found = 0
    with get_db() as conn:
        for qid in ids:
            row = conn.execute("SELECT status FROM hotspot_publish_queue WHERE id=?", (qid,)).fetchone()
            if not row:
                not_found += 1
                continue
            if row["status"] == "running":
                skipped_running += 1
                continue
            conn.execute("DELETE FROM hotspot_publish_queue WHERE id=?", (qid,))
            deleted += 1
        conn.commit()
    return jsonify({
        "ok": True,
        "deleted": deleted,
        "skipped_running": skipped_running,
        "not_found": not_found,
        "running": hotspot_queue_is_running(),
        "items": list_hotspot_queue_rows(),
    })


def style_preset_label(platform, style_key=None):
    preset = get_style_preset_profile(platform, style_key)
    return (preset or {}).get("name") or (style_key or "默认风格")


def normalize_style_key(platform, style_key=None):
    platform = platform if platform in DEFAULT_STYLE_PROFILES else "baijiahao"
    presets = STYLE_PRESETS.get(platform) or []
    keys = [p.get("key") for p in presets if p.get("key")]
    candidate = str(style_key or ACTIVE_STYLE_PRESET.get(platform) or "").strip()
    return candidate if candidate in keys else (keys[0] if keys else None)


# 只有百家号与微信公众号会把绑定素材当正文插图插进去，头条系不插图
BODY_IMAGE_PLATFORMS = ("baijiahao", "weixin")
# 一键发布的正文插图张数：与百家号三图封面风格对齐，再多会明显拖慢发布节奏
BODY_IMAGE_AUTO_COUNT = 3
# 第一轮没过审时，最多再用几个宽泛词补搜（每个词要搜图+下载+视觉审核，很费时）
BODY_IMAGE_RETRY_MAX = 2


def fallback_image_keywords(topic, title, used):
    """从热点标题与文章标题里拆出宽泛搜图词，跳过已经试过的。

    模型给的关键词有时过于具体（例如「灭火器 手背划痕 现场」），图库里根本没对应照片，
    严格审核会把候选全数刷掉。这里退一步用标题里的宽泛词补搜。
    """
    out = []
    for text in (topic, title):
        for chunk in re.split(r"[\s\uff0c,\u3002\u3001\uff1b;:\uff1a!\uff01?\uff1f|/]+", str(text or "")):
            chunk = chunk.strip()
            if len(chunk) < 2 or chunk in used or chunk in out:
                continue
            out.append(chunk)
    return out


def auto_body_images_for_article(article, article_row, hotspot, want=BODY_IMAGE_AUTO_COUNT):
    """
    按正文内容自动配图，并把通过审核的图绑到这篇文章上。

    插图必须跟这篇文章有关：素材库里早先人工挑的旧图、队列上带过来的历史图，
    和新生成的正文对不上，发出去就是图文不符。这里复用风格调试那套自动配图链路
    （模型读正文给出搜图关键词 → 搜图入库 → 视觉模型审核涉政/宣传物料/是否切题），
    只把过审的图绑上去。

    参数:
        article: dict，含 title 与 content。
        article_row: articles 表行，用于绑定素材。
        hotspot: dict，热点信息，主题作为配图上下文。
        want: int，期望配图张数。

    返回值:
        list，配图结果（每项含 asset_id、keyword、caption）；没配上时为空列表。

    异常:
        无；配图属于锦上添花，失败只记日志，不阻断发布。
    """
    plan_images = globals().get("plan_style_test_images")
    fetch_images = globals().get("fetch_style_test_images")
    link_assets = globals().get("link_material_assets_to_context")
    if not callable(plan_images) or not callable(fetch_images) or not callable(link_assets):
        app_log("warn", "comment_publish.auto_image_unavailable")
        return []
    topic = str((hotspot or {}).get("title") or "")
    title = str(article.get("title") or "")
    started = time.time()
    plan = []
    try:
        plan, paragraphs = plan_images(topic, {"title": title, "content": article.get("content")}, want=want)
        if not plan:
            # 模型认为全文找不到能拍成照片又对得上的场景，那就宁可不配图
            app_log("warn", "comment_publish.auto_image_plan_empty", topic=topic[:60])
            return []
        # progress=False：这是发布链路，不能往「风格调试进度」里写阶段
        images = fetch_images(plan, paragraphs=paragraphs, review=True,
                              topic=topic, title=title, progress=False) or []
    except Exception as exc:
        app_log("warn", "comment_publish.auto_image_failed", error=str(exc))
        return []
    if len(images) < want:
        # 没凑够张数：用标题里的宽泛词补搜，仍走同一套视觉审核。
        # 宁可词泛一点，也不能退回去拿素材库里的无关旧图凑数。
        used = {str(item.get("keyword") or "") for item in images}
        used.update(str(item.get("keyword") or "") for item in plan)
        quota = min(BODY_IMAGE_RETRY_MAX, want - len(images))
        extra_plan = [{"after_paragraph": 1 + idx, "keyword": kw, "caption": ""}
                      for idx, kw in enumerate(fallback_image_keywords(topic, title, used)[:quota])]
        if extra_plan:
            try:
                extra = fetch_images(extra_plan, paragraphs=paragraphs, review=True,
                                     topic=topic, title=title, progress=False) or []
            except Exception as exc:
                extra = []
                app_log("warn", "comment_publish.auto_image_retry_failed", error=str(exc))
            seen = {item.get("asset_id") for item in images}
            for item in extra:
                if item.get("asset_id") and item.get("asset_id") not in seen:
                    images.append(item)
                    seen.add(item.get("asset_id"))
            app_log("info", "comment_publish.auto_image_retry",
                    tried=[item.get("keyword") for item in extra_plan], total=len(images))
    assets = [{"id": item.get("asset_id")} for item in images if item.get("asset_id")]
    if not assets:
        app_log("warn", "comment_publish.auto_image_no_asset",
                plan=json.dumps(plan, ensure_ascii=False)[:300])
        return []
    # 绑定要写库，也可能出错；配图失败不能把已经生成好的文章和发布一起带崩
    try:
        linked = link_assets(assets, {"article_id": article_row["id"]}, role="body")
    except Exception as exc:
        app_log("warn", "comment_publish.auto_image_link_failed",
                article_id=article_row["id"], error=str(exc))
        return []
    app_log("info", "comment_publish.auto_images", article_id=article_row["id"],
            planned=len(plan), fetched=len(images), linked=linked,
            keywords=[item.get("keyword") for item in images],
            seconds=round(time.time() - started, 1))
    return images


def run_hotspot_comment_publish(hotspot_id, target_platform="baijiahao", risk_level=None, article_id=None, style_key=None, queue_id=None, max_chars=None, material_ids=None):
    """
    一键基于指定热点生成点评文章，并按目标平台自动写入发布后台。

    参数:
        hotspot_id: int，hotspots 表主键。
        target_platform: baijiahao / weixin / toutiao / toutiao_micro。
        risk_level: 风控等级。
        article_id: 已生成草稿 ID；重试队列时传入可复用草稿，避免重复生成。
        queue_id: 热点发布队列 ID，用于把队列上绑定的正文插图复制到生成文章。
        material_ids: list[int]，显式指定素材库图片 ID 作为正文插图（仅限已就绪图片素材）。

    返回值:
        dict，包含生成文章、写入校验结果和热点信息。

    异常:
        HotspotPublishError: 找不到热点、GLM 失败或写入失败时抛出，payload 可直接 JSON 返回。
    """
    with get_db() as conn:
        row = conn.execute("SELECT * FROM hotspots WHERE id=?", (hotspot_id,)).fetchone()
    if not row:
        raise HotspotPublishError("热点不存在", 404, {"detail": "热点不存在"})
    hotspot = row_to_dict(row)
    target_platform = target_platform or "baijiahao"
    risk_level = risk_level or DEFAULT_RISK_LEVEL
    if target_platform not in HOTSPOT_PUBLISH_PLATFORMS:
        raise HotspotPublishError(
            "热点一键发布暂只支持百家号、微信公众号、头条文章和微头条",
            400,
            {"detail": "热点一键发布暂只支持百家号、微信公众号、头条文章和微头条"},
        )
    target_name = hotspot_publish_platform_name(target_platform)
    style_key = normalize_style_key(target_platform, style_key)
    app_log("info", "comment_publish.start", hotspot_id=hotspot_id, title=hotspot.get("title"), platform=target_platform, style_key=style_key)
    article_row = None
    if article_id:
        with get_db() as conn:
            article_row = conn.execute("SELECT * FROM articles WHERE id=?", (article_id,)).fetchone()
        if article_row:
            article = {
                "title": article_row["title"],
                "content": article_row["content"] or "",
                "summary": article_row["summary"] or "",
            }
            app_log("info", "comment_publish.reuse_article", article_id=article_id, title=article["title"])
        else:
            app_log("warn", "comment_publish.reuse_article_missing", article_id=article_id)
    if not article_row:
        try:
            article = generate_hotspot_commentary(
                hotspot["title"],
                platform_label=hotspot_source_label(hotspot.get("platform")),
                target_platform=target_platform,
                style_key=style_key,
                max_chars=max_chars,
            )
        except RuntimeError as exc:
            app_log("error", "comment_publish.glm_fail", error=str(exc))
            status = 400 if "禁止生成或发布" in str(exc) else 500
            prefix = "" if status == 400 else "GLM 生成失败: "
            raise HotspotPublishError(prefix + str(exc), status, {"detail": prefix + str(exc), "blocked": status == 400})
        app_log("info", "comment_publish.glm_ok", title=article["title"], content_len=len(article["content"]))
        # 落库一份，便于后续追溯
        with get_db() as conn:
            # summary 存正文摘要（事故修复：之前写「热点点评 - …」元信息）
            _plain = re.sub(r"<[^>]+>", " ", article["content"] or "")
            _plain = re.sub(r"\s+", " ", _plain).strip()
            cur = conn.execute(
                "INSERT INTO articles (title, content, summary) VALUES (?,?,?)",
                (article["title"], article["content"], _plain[:120])
            )
            conn.commit()
            article_row = conn.execute("SELECT * FROM articles WHERE id=?", (cur.lastrowid,)).fetchone()
    if queue_id and article_row:
        linked = copy_queue_material_links_to_article(queue_id, article_row["id"], role="body")
        if linked:
            app_log("info", "comment_publish.materials_linked", queue_id=queue_id, article_id=article_row["id"], linked=linked)
    if article_row:
        article["id"] = article_row["id"]
        # 显式指定的素材库图片先落 link，仅接受已存在且就绪的图片，非法 ID 会被 join 查询自然过滤
        explicit_ids = []
        for raw in (material_ids or []):
            try:
                explicit_ids.append(int(raw))
            except (TypeError, ValueError):
                continue
        if explicit_ids and not queue_id:
            linked = link_material_assets_to_context([{"id": i} for i in explicit_ids], {"article_id": article_row["id"]}, role="body")
            if linked:
                app_log("info", "comment_publish.explicit_materials_linked", article_id=article_row["id"], linked=linked)
        attach_body_materials_to_article(article, article_id=article_row["id"], queue_id=queue_id)
        if not (article.get("body_materials") or []) and target_platform in BODY_IMAGE_PLATFORMS:
            # 一张绑定插图都没有：按正文内容现搜现配。
            # 不能退而拿素材库里的旧图凑数，那些图跟这篇文章无关，发出去就是图文不符。
            auto_body_images_for_article(article, article_row, hotspot)
            attach_body_materials_to_article(article, article_id=article_row["id"], queue_id=queue_id)
    if target_platform == "weixin":
        try:
            publish_result = publish_weixin_article(article, action="publish", risk_level=risk_level)
            app_log("info", "comment_publish.weixin_ok", result=publish_result.get("submit_result"))
        except RuntimeError as exc:
            app_log("error", "comment_publish.weixin_fail", error=str(exc))
            raise HotspotPublishError("写入微信公众号失败: " + str(exc), 500, {
                "detail": "写入微信公众号失败: " + str(exc),
                "hotspot": hotspot,
                "article": row_to_dict(article_row),
                "platform": target_platform,
            })
        msg = "已生成文章，并通过“内容管理-草稿箱-新的创作-文章”写入微信公众号后尝试发布"
        if (publish_result.get("submit_result") or {}).get("manual_required"):
            msg += "；当前需要人工扫码、管理员确认或页面复核"
        elif publish_result.get("ok"):
            mark_article_published(article_row["id"], source="hotspot_publish:%s" % target_platform)
            schedule_post_publish_metrics_sync(target_platform)
        return {
            "ok": True,
            "msg": msg,
            "hotspot": hotspot,
            "article": row_to_dict(article_row),
            "platform": target_platform,
            "style_key": style_key,
            "style_label": style_preset_label(target_platform, style_key),
            "publish_result": publish_result,
        }
    if target_platform == "toutiao":
        try:
            publish_result = publish_toutiao_article(article, action="publish", risk_level=risk_level)
            app_log("info", "comment_publish.toutiao_ok", result=publish_result.get("submit_result"))
        except RuntimeError as exc:
            app_log("error", "comment_publish.toutiao_fail", error=str(exc))
            raise HotspotPublishError("写入今日头条失败: " + str(exc), 500, {
                "detail": "写入今日头条失败: " + str(exc),
                "hotspot": hotspot,
                "article": row_to_dict(article_row),
                "platform": target_platform,
            })
        msg = "已生成文章，并写入今日头条发布页后尝试发布"
        if (publish_result.get("submit_result") or {}).get("manual_required"):
            msg += "；当前需要人工扫码、验证或页面复核"
        elif publish_result.get("ok"):
            mark_article_published(article_row["id"], source="hotspot_publish:%s" % target_platform)
            schedule_post_publish_metrics_sync(target_platform)
        return {
            "ok": True,
            "msg": msg,
            "hotspot": hotspot,
            "article": row_to_dict(article_row),
            "platform": target_platform,
            "style_key": style_key,
            "style_label": style_preset_label(target_platform, style_key),
            "publish_result": publish_result,
        }
    if target_platform == "toutiao_micro":
        try:
            publish_result = publish_toutiao_micro_post(article, action="publish", risk_level=risk_level)
            app_log("info", "comment_publish.toutiao_micro_ok", result=publish_result.get("submit_result"))
        except RuntimeError as exc:
            app_log("error", "comment_publish.toutiao_micro_fail", error=str(exc))
            raise HotspotPublishError("写入微头条失败: " + str(exc), 500, {
                "detail": "写入微头条失败: " + str(exc),
                "hotspot": hotspot,
                "article": row_to_dict(article_row),
                "platform": target_platform,
            })
        msg = "已生成短评，并写入微头条发布页后尝试发布"
        if (publish_result.get("submit_result") or {}).get("manual_required"):
            msg += "；当前需要人工扫码、验证或页面复核"
        elif publish_result.get("ok"):
            mark_article_published(article_row["id"], source="hotspot_publish:%s" % target_platform)
            schedule_post_publish_metrics_sync(target_platform)
        return {
            "ok": True,
            "msg": msg,
            "hotspot": hotspot,
            "article": row_to_dict(article_row),
            "platform": target_platform,
            "style_key": style_key,
            "style_label": style_preset_label(target_platform, style_key),
            "publish_result": publish_result,
        }
    # 打开百家号发文页
    try:
        open_publish_page("baijiahao")
        wait_for_chrome_debug_port(timeout=15)
        app_log("info", "comment_publish.opened_baijiahao")
    except RuntimeError as exc:
        app_log("error", "comment_publish.open_fail", error=str(exc))
        raise HotspotPublishError(
            "打开百家号发文页失败: " + str(exc),
            500,
            {"detail": "打开百家号发文页失败: " + str(exc), "article": row_to_dict(article_row), "platform": target_platform},
        )
    # 等待页面就绪后切换图文 tab，并对失败做容错
    try:
        graphic_state = click_baijiahao_graphic_tab(force_new=True)
        app_log("info", "comment_publish.graphic_tab", state=graphic_state)
    except RuntimeError as exc:
        app_log("error", "comment_publish.graphic_fail", error=str(exc))
        detail = "切换\"图文\"入口失败: " + str(exc) + "（可能页面未登录或被弹窗遮挡，请手动点击图文后重试）"
        raise HotspotPublishError(detail, 500, {
            "detail": detail,
            "article": row_to_dict(article_row),
            "platform": target_platform,
        })
    # 如果是从工作台跳转，需要等待编辑器完成跳转与水合，节奏放慢避免卡在首页
    try:
        editor_page = wait_for_baijiahao_editor(timeout=45)
        app_log("info", "comment_publish.editor_ready", url=editor_page.get("url"))
        close_extra_baijiahao_pages(editor_page, close_editor_pages=True)
    except RuntimeError as exc:
        app_log("error", "comment_publish.editor_wait_fail", error=str(exc))
        raise HotspotPublishError(
            "等待百家号编辑页失败: " + str(exc),
            500,
            {"detail": "等待百家号编辑页失败: " + str(exc), "article": row_to_dict(article_row), "platform": target_platform},
        )
    time.sleep(3.0)
    try:
        reset_state = reset_baijiahao_editor_scroll(editor_page)
        app_log("info", "comment_publish.reset_scroll", state=reset_state)
        time.sleep(1.0)
    except RuntimeError as exc:
        app_log("warn", "comment_publish.reset_scroll_failed", error=str(exc))
    try:
        fill_result = fill_baijiahao_article(article, page=editor_page)
        app_log("info", "comment_publish.fill_ok", result_keys=list(fill_result.keys()) if isinstance(fill_result, dict) else None)
    except RuntimeError as exc:
        app_log("error", "comment_publish.fill_fail", error=str(exc))
        raise HotspotPublishError(
            "写入百家号失败: " + str(exc),
            500,
            {"detail": "写入百家号失败: " + str(exc), "article": row_to_dict(article_row), "platform": target_platform},
        )
    # 正文插图：仅插入文章绑定的素材库本地图片，失败不阻断发布
    try:
        body_images = insert_baijiahao_body_material_images(editor_page, article, risk_level=risk_level)
        app_log("info", "comment_publish.body_images", result=body_images)
    except RuntimeError as exc:
        body_images = {"ok": False, "reason": str(exc)}
        app_log("warn", "comment_publish.body_images_fail", error=str(exc))
    # 封面改成「尽力而为」：拿不到封面不再中断发布。
    # 原实现封面失败即 raise 停止自动发布，导致一整篇文章白跑（正文已写、图已插），
    # 实测多次因图库搜图超时（CDP Connection timed out）整篇作废。
    # 现在降级为：记录 cover_result 并继续，让百家号按默认规则（无封面/自动取首图）走完发布。
    cover_result = {"ok": False, "reason": "未执行"}
    try:
        cover_result = select_baijiahao_ai_cover_image(article, risk_level=risk_level)
        if cover_result.get("ok"):
            app_log("info", "cover.select_ok", result=cover_result)
        else:
            app_log("warn", "cover.select_failed_continue", result=cover_result)
    except RuntimeError as exc:
        cover_result = {"ok": False, "reason": str(exc)}
        app_log("warn", "cover.select_failed_continue", error=str(exc))
    if not cover_result.get("ok"):
        # 封面失败降级：弹窗若还开着会挡住底部发布按钮（dialogOpen() 直接让发布按钮不可见），
        # 必须先关掉弹窗再继续，否则降级也发不出去。
        try:
            close_state = close_baijiahao_cover_dialog(editor_page, risk_level=risk_level)
            cover_result["dialog_closed"] = close_state.get("closed")
            app_log("warn", "cover.dialog_cleanup", state=close_state)
        except Exception as exc:
            cover_result["dialog_closed"] = False
            app_log("warn", "cover.dialog_cleanup_failed", error=str(exc)[:160])
    # 插图与封面流程会反复开关弹窗、抢焦点：点发布前再复核一次标题。
    # 标题框是 Lexical 富文本，一旦被写歪就会追加成多遍，而页面上看着正常、
    # 发出去的作品标题却是重复的，所以不一致就用真实键盘重写一遍。
    try:
        title_before_publish = read_baijiahao_editor_title(editor_page)
        if str(title_before_publish.get("text") or "").strip() != str(article["title"]).strip():
            app_log("warn", "comment_publish.title_drift_before_publish",
                    state=json.dumps(title_before_publish, ensure_ascii=False)[:300])
            title_before_publish = write_baijiahao_editor_title(editor_page, article["title"])
        fill_result["title_before_publish"] = title_before_publish
    except RuntimeError as exc:
        app_log("error", "comment_publish.title_check_failed", error=str(exc))
        raise HotspotPublishError("发布前标题校验失败，已停止自动发布: " + str(exc), 500, {
            "detail": "发布前标题校验失败，已停止自动发布: " + str(exc),
            "hotspot": hotspot,
            "article": row_to_dict(article_row),
            "platform": target_platform,
            "fill_result": fill_result,
            "body_images": body_images,
            "cover_result": cover_result,
        })
    try:
        publish_result = click_baijiahao_bottom_publish_button(fast_after_cover=True)
        app_log("info", "comment_publish.publish_ok", result=publish_result)
    except RuntimeError as exc:
        app_log("error", "comment_publish.publish_fail", error=str(exc))
        cover_state_txt = "封面已选择" if cover_result.get("ok") else "封面未选（已降级继续）"
        raise HotspotPublishError(cover_state_txt + "，但点击发布失败: " + str(exc), 500, {
            "detail": cover_state_txt + "，但点击发布失败: " + str(exc),
            "hotspot": hotspot,
            "article": row_to_dict(article_row),
            "platform": target_platform,
            "fill_result": fill_result,
            "cover_result": cover_result,
        })
    verify_result = verify_baijiahao_published(article["title"], timeout=90)
    if not verify_result.get("published"):
        app_log("error", "comment_publish.verify_failed", result=verify_result)
        detail = "点了发布但百家号作品列表里查不到这篇，判定未发布成功: " + str(verify_result.get("reason") or "")
        raise HotspotPublishError(detail, 500, {
            "detail": detail,
            "hotspot": hotspot,
            "article": row_to_dict(article_row),
            "platform": target_platform,
            "fill_result": fill_result,
            "body_images": body_images,
            "cover_result": cover_result,
            "publish_result": publish_result,
            "verify_result": verify_result,
        })
    # 核实通过就说明这篇已经落库。但**不能立刻关浏览器**：daily_pipeline 经常连着发
    # 好几篇（实测 queue 520/521/522 三连发），篇间隔不到一分钟，每篇都关就等于每篇都
    # 冷启动一次（Popen + 等端口 3~6 秒，偶发还要 wmic + taskkill + sleep 2），而且会把
    # 微信/头条正开着的页面一起关掉。改成「预约关闭」：期间只要有新的发布/打开请求就
    # 自动取消，真正空下来（默认 5 分钟）才关 —— 窗口照样不会一直挡在用户面前。
    close_result = schedule_close_chrome_browser(reason="baijiahao_publish_complete")
    mark_article_published(article_row["id"], source="hotspot_publish:baijiahao")
    schedule_post_publish_metrics_sync("baijiahao")
    return {
        "ok": True,
        "msg": ("已生成文章、写入百家号、%s、点击发布，并已在百家号作品列表核实到这篇（状态 %s）"
                % ("选择封面" if cover_result.get("ok") else "未选封面(已降级继续)", verify_result.get("status") or "未知")),
        "hotspot": hotspot,
        "article": row_to_dict(article_row),
        "platform": target_platform,
        "style_key": style_key,
        "style_label": style_preset_label(target_platform, style_key),
        "fill_result": fill_result,
        "body_images": body_images,
        "cover_result": cover_result,
        "publish_result": publish_result,
        "verify_result": verify_result,
        "close_result": close_result,
    }


_comment_publish_inflight = set()
_comment_publish_lock = threading.Lock()


@app.route("/api/hotspots/<int:hotspot_id>/comment-publish", methods=["POST"])
def comment_and_publish_hotspot(hotspot_id):
    """
    一键基于指定热点生成点评文章，并按请求平台自动写入发布后台。

    说明:
        这个接口原来没有任何并发保护。Flask 是 threaded=True，重复提交会并行跑 N 条完整链路，
        各自独立调 LLM、各自抢同一个专用 Chrome。实测 2026-09-05 11:45~11:58 被连打 49 次，
        生成了 49 篇文章、在头条后台留下一堆草稿，失败原因大多是并发流程互相踩浏览器。
        所以这里加两道闸：同一 (热点, 平台) 正在跑就拒；已有任意发布流程在跑也拒——
        浏览器只有一个，串不起来就别硬挤，直接回 409 让调用方等。
    """
    data = request.get_json() or {}
    platform = data.get("platform") or "baijiahao"
    key = (hotspot_id, platform)
    with _comment_publish_lock:
        if key in _comment_publish_inflight:
            return jsonify({"detail": "这个热点在该平台的发布流程正在跑，别重复提交",
                            "inflight": True}), 409
        if _comment_publish_inflight:
            busy = ["%s/%s" % (h, p) for h, p in sorted(_comment_publish_inflight)]
            return jsonify({"detail": "已有发布流程占用浏览器，等它跑完再来: " + ", ".join(busy),
                            "inflight": True, "busy": busy}), 409
        _comment_publish_inflight.add(key)
    try:
        result = run_hotspot_comment_publish(
            hotspot_id,
            target_platform=platform,
            risk_level=data.get("risk_level") or DEFAULT_RISK_LEVEL,
            style_key=data.get("style_key") or None,
            max_chars=data.get("max_chars"),
            material_ids=data.get("material_ids"),
        )
        return jsonify(result)
    except HotspotPublishError as exc:
        return jsonify(exc.payload), exc.status
    finally:
        with _comment_publish_lock:
            _comment_publish_inflight.discard(key)
