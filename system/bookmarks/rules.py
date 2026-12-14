# -*- coding: utf-8 -*-
"""Chrome 收藏夹归位规则引擎。

设计原则
--------
1. **纯函数 + 无 IO**：本模块只做「一条书签 → 目标文件夹」的判定，不读文件、不写文件。
   读写全部在 chrome.py / server.py。这样规则可以单独跑测试。
2. **冻结优先**：8 个用户明确要求「只能新增、不许改动」的文件夹，其下原有条目一律原位不动，
   判定顺序上先于一切规则（frozen_of 在 classify 之前短路）。
3. **规则可追溯**：每条 bookmarks 结果都带 `rule`（命中哪一类规则）和 `rule_top/rule_sub`，
   前端可以展示「为什么归到这里」，避免黑箱。

命中优先级（从高到低，顺序不可随意调整）
----------------------------------------
A   已有冻结树下的条目 → 原地不动
B0  高置信标题规则（天线建模 → 科研；招考公告 → 公务员）
B   精确覆盖表 EXACT（针对规则抓不准的具体 URL）
C   标题关键词（招聘/简历类，域名抓不到的那些站）
D   通用正则规则 R（按域名/URL 特征）
F   兜底 → 99 待整理
"""

import re
from collections import defaultdict

# ============================================================
# 冻结文件夹：用户明确要求「内容不要改，只能新增」
# ============================================================
FROZEN = ['创作者中心', 'web', '职业规划', '项目', '量化', '节点', 'ai', '模型调用']

# 原方案分类 → (冻结归属, 子文件夹)
ROUTE = {
    ('02 AI 与大模型', 'API 与密钥平台'): ('模型调用', '新归入'),
    ('02 AI 与大模型', '算力与云平台'): ('模型调用', '新归入'),
    ('02 AI 与大模型', '竞赛平台'): ('模型调用', '新归入'),
    ('02 AI 与大模型', '对话助手'): ('ai', '新归入'),
    ('02 AI 与大模型', '开发框架与工具'): ('ai', '新归入'),
    ('02 AI 与大模型', '开源项目与模型'): ('ai', '新归入'),
    ('02 AI 与大模型', '资讯与教程'): ('ai', '新归入'),
    ('03 量化投资', None): ('量化', '新归入'),
    ('06 GitHub 与代码托管', None): ('项目', '新归入'),
    ('07 求职与考编', None): ('职业规划', '新归入'),
    ('08 自媒体与创作', None): ('创作者中心', '新归入'),
    ('09 境外服务与账号', '代理与节点'): ('节点', '新归入'),
    ('09 境外服务与账号', '保号与接码'): ('节点', '新归入'),
    ('09 境外服务与账号', 'eSIM 与漫游'): ('节点', '新归入'),
    ('09 境外服务与账号', '账号与订阅'): ('节点', '新归入'),
    ('09 境外服务与账号', '社媒与娱乐'): ('web', '新归入'),
    ('09 境外服务与账号', 'Google 服务'): ('01 日常常用', '在线工具'),
}

# 新建分类（没有冻结归属的内容）
NEW_KEEP = {
    '01 日常常用': '01 日常常用',
    '04 编程开发': '02 编程开发',
    '05 科研与学术': '03 科研与学术',
    '10 娱乐与资源': '04 娱乐与资源',
    '99 待整理': '99 待整理',
}

# 新建分类的固定排序（其余冻结文件夹排在其后，按 FROZEN 顺序）
NEW_ORDER = ['01 日常常用', '02 编程开发', '03 科研与学术', '04 娱乐与资源', '99 待整理']

NEW_ADDED = '新归入'   # 往冻结文件夹里塞东西时统一用的子文件夹名

# ============================================================
# 1. 精确覆盖表
#    用于正则规则抓不准、或会被更宽松的域名规则抢先抓走的条目。
#    匹配方式：key 是 URL 子串（小写比较），命中即返回。
# ============================================================
EXACT = [
    # --- 01 日常常用 ---
    ('gitclone.com', ('06 GitHub 与代码托管', '其他仓库')),
    ('translate.google.com', ('09 境外服务与账号', 'Google 服务')),
    ('calendar.google.com', ('09 境外服务与账号', 'Google 服务')),
    ('meet.google.com', ('09 境外服务与账号', 'Google 服务')),
    ('workspace.google.com/products/voice', ('09 境外服务与账号', 'Google 服务')),
    ('open.feishu.cn', ('01 日常常用', '在线工具')),
    ('wolai.com', ('01 日常常用', '在线工具')),
    ('pdf2go.com', ('01 日常常用', '在线工具')),
    ('convertico.com', ('01 日常常用', '在线工具')),
    ('ilovepdf.com', ('01 日常常用', '在线工具')),
    ('fontmeme.com', ('01 日常常用', '在线工具')),
    ('app.xunjiepdf.com', ('01 日常常用', '在线工具')),
    ('md5jiami.51240.com', ('04 编程开发', '工具链')),
    ('cmd5.com', ('04 编程开发', '工具链')),
    ('crx.bysjb.cn', ('01 日常常用', '在线工具')),
    ('xiaoyuan.zhaopin.com', ('07 求职与考编', '招聘')),
    ('chyrlsbj.bjchy.gov.cn', ('07 求职与考编', '招聘')),
    ('cctgsc.zhiye.com', ('07 求职与考编', '招聘')),
    ('career2.successfactors.eu', ('07 求职与考编', '招聘')),
    ('www.apple.com.cn/cn-edu/shop', ('01 日常常用', '生活与政务')),
    ('402v.com', ('04 编程开发', '算法与刷题')),

    # --- 02 AI 与大模型 ---
    ('turbodesk.xfyun.cn', ('08 自媒体与创作', '创作工具')),
    ('aimedia.daniu7.cn', ('08 自媒体与创作', '创作工具')),
    ('www.swapface.org', ('08 自媒体与创作', '创作工具')),
    ('www.mindcraft.com.cn', ('02 AI 与大模型', '对话助手')),
    ('www.cursor.com', ('02 AI 与大模型', '开发框架与工具')),
    ('www.marscode.cn', ('02 AI 与大模型', '开发框架与工具')),
    ('www.lmstudio.com', ('02 AI 与大模型', '开发框架与工具')),
    ('minimaxi.com', ('02 AI 与大模型', 'API 与密钥平台')),
    ('noiz.ai', ('08 自媒体与创作', '创作工具')),
    ('reccloud.cn', ('08 自媒体与创作', '创作工具')),
    ('ittansuo.com', ('08 自媒体与创作', '创作工具')),
    ('ga.nasuyun.com', ('08 自媒体与创作', '素材与版权')),
    ('www.pexels.com', ('08 自媒体与创作', '素材与版权')),
    ('openai.com', ('02 AI 与大模型', 'API 与密钥平台')),
    ('ai.google.dev', ('02 AI 与大模型', 'API 与密钥平台')),
    ('epubit.com/bookDetails', ('02 AI 与大模型', '资讯与教程')),
    ('modelscope.csdn.net', ('02 AI 与大模型', '开源项目与模型')),
    ('wdndev.github.io', ('02 AI 与大模型', '资讯与教程')),
    ('tianchi.aliyun.com', ('02 AI 与大模型', '竞赛平台')),
    ('newqingjing.com', ('02 AI 与大模型', '竞赛平台')),
    ('pai.console.aliyun.com', ('02 AI 与大模型', '算力与云平台')),
    ('billing-cost.console.aliyun.com', ('02 AI 与大模型', '算力与云平台')),
    ('home.console.aliyun.com', ('02 AI 与大模型', '算力与云平台')),
    ('developer.amd.com.cn', ('02 AI 与大模型', '算力与云平台')),
    ('ap-southeast-2.console.aws', ('02 AI 与大模型', '算力与云平台')),
    ('signup.cloud.oracle.com', ('02 AI 与大模型', '算力与云平台')),
    ('dash.cloudflare.com', ('02 AI 与大模型', '算力与云平台')),
    ('build.nvidia.com', ('02 AI 与大模型', '算力与云平台')),

    # --- 05 科研与学术 ---
    ('scholar.google.com', ('05 科研与学术', '论文与文献')),
    ('060193.top', ('05 科研与学术', '论文与文献')),
    ('shidianguji.com', ('05 科研与学术', '论文与文献')),
    ('bilibili.com/read/cv8265559', ('05 科研与学术', '学术工具')),

    # --- 04 编程开发 ---
    ('leetcode.com', ('04 编程开发', '算法与刷题')),
    ('xpu93.com', ('04 编程开发', '算法与刷题')),
    ('search.bilibili.com', ('04 编程开发', '教程与博客')),

    # --- 08 自媒体与创作 · 微信生态 ---
    ('mp.weixin.qq.com/wxamp', ('08 自媒体与创作', '微信生态')),
    ('sticker.weixin.qq.com', ('08 自媒体与创作', '微信生态')),
    ('cloud.weixin.qq.com', ('08 自媒体与创作', '微信生态')),
    ('channels.weixin.qq.com', ('08 自媒体与创作', '微信生态')),
    ('mp.weixin.qq.com/cgi-bin/home', ('08 自媒体与创作', '微信生态')),

    # --- 03 量化投资 ---
    ('hsbc.com.hk', ('03 量化投资', '券商与开户')),
    ('emt.18.cn', ('03 量化投资', '东方财富量化')),
    ('emquant.18.cn', ('03 量化投资', '东方财富量化')),
    ('shizixi.com', ('03 量化投资', '行情数据接口')),
    ('dict.thinktrader.net', ('03 量化投资', '策略与交易框架')),
    ('180.169.107.9', ('03 量化投资', '策略与交易框架')),
    ('quantkt.com', ('03 量化投资', '策略与交易框架')),
    ('armstrongeconomics.com', ('03 量化投资', '学习与研报')),
    ('sse.com.cn', ('03 量化投资', '学习与研报')),

    # --- 01 日常常用 补充 ---
    ('feishu.cn', ('01 日常常用', '在线工具')),
    ('47.95.159.152', ('07 求职与考编', '备考资料')),
    ('tplogin.cn', ('01 日常常用', '网络与设备')),
    ('<LAN_IP>', ('01 日常常用', '网络与设备')),
    ('service.dji.com', ('01 日常常用', '网络与设备')),

    # --- 09 境外服务与账号 ---
    ('//x.com', ('09 境外服务与账号', '社媒与娱乐')),
    ('saily.com', ('09 境外服务与账号', 'eSIM 与漫游')),
    ('veepn.com', ('09 境外服务与账号', '保号与接码')),
    ('giffgaff', ('09 境外服务与账号', '保号与接码')),
    ('edt-aio-nav', ('09 境外服务与账号', '保号与接码')),
    ('planet-vpn', ('09 境外服务与账号', 'eSIM 与漫游')),
    ('freedidi.com', ('09 境外服务与账号', '保号与接码')),
    ('altstore.io', ('09 境外服务与账号', '账号与订阅')),
    ('faq.altstore.io', ('09 境外服务与账号', '账号与订阅')),
    ('udid.my', ('09 境外服务与账号', '账号与订阅')),

    # --- 02 AI · 客户端工具 ---
    ('openai.com/zh-hans-cn/codex', ('02 AI 与大模型', '开发框架与工具')),
    ('cherryai.com.cn', ('02 AI 与大模型', '开发框架与工具')),

    # --- 04 编程开发 ---
    ('leetcode.cn', ('04 编程开发', '算法与刷题')),
    ('leetcode-cn.com', ('04 编程开发', '算法与刷题')),
    ('codetop.cc', ('04 编程开发', '算法与刷题')),
    ('liaoxuefeng.com', ('04 编程开发', '教程与博客')),
    ('yiidian.com', ('04 编程开发', '教程与博客')),
    ('jb51.net', ('04 编程开发', '教程与博客')),
    ('skyofit.com', ('04 编程开发', '教程与博客')),
    ('docs.djangoproject.com', ('04 编程开发', '教程与博客')),
    ('cs.usfca.edu', ('04 编程开发', '教程与博客')),

    # --- 05 科研与学术 ---
    ('ieeexplore.ieee.org', ('05 科研与学术', '论文与文献')),
    ('cnki.net', ('05 科研与学术', '论文与文献')),
    ('xueshu.baidu.com', ('05 科研与学术', '论文与文献')),
    ('arxiv.org', ('05 科研与学术', '论文与文献')),
    ('max.book118.com', ('05 科研与学术', '论文与文献')),
    ('gfsoso.99lb.net', ('05 科研与学术', '论文与文献')),
    ('dictall.com', ('05 科研与学术', '论文与文献')),
    ('wenku.baidu.com', ('05 科研与学术', '论文与文献')),
    ('doc88.com', ('05 科研与学术', '论文与文献')),
    ('matlab.mathworks.com', ('05 科研与学术', '学术工具')),
    ('overleaf.com', ('05 科研与学术', '学术工具')),
    ('letpub.com.cn', ('05 科研与学术', '学术工具')),
    ('turnitin.com.cn', ('05 科研与学术', '学术工具')),
    ('chsi.wanfangtech.net', ('05 科研与学术', '学术工具')),
    ('patents.qizhidao.com', ('05 科研与学术', '学术工具')),
    ('mwrf.net', ('05 科研与学术', '学术工具')),
    ('daycounter.com', ('05 科研与学术', '学术工具')),
    ('em-conf.com', ('05 科研与学术', '会议与期刊')),
    ('pigai.org', ('05 科研与学术', '学术工具')),
    ('bjtu.edu.cn', ('05 科研与学术', '学校资源（北交）')),
    ('bjtu.careersky.cn', ('05 科研与学术', '学校资源（北交）')),
    ('zhixing.bjtu', ('05 科研与学术', '学校资源（北交）')),
    ('chsi.com.cn', ('05 科研与学术', '学校资源（北交）')),

    # --- 06 GitHub 与代码托管 ---
    ('gitee.com', ('06 GitHub 与代码托管', '其他仓库')),
    ('gitcode.net', ('06 GitHub 与代码托管', '其他仓库')),
    ('rahuldkjain.github.io', ('04 编程开发', '工具链')),

    # --- 07 求职与考编 ---
    ('careers.oppo.com', ('07 求职与考编', '招聘')),
    ('game.campus.163.com', ('07 求职与考编', '招聘')),
    ('job.10086.cn', ('07 求职与考编', '招聘')),
    ('cmbnt.cmbchina.com', ('07 求职与考编', '招聘')),
    ('xyz.51job.com', ('07 求职与考编', '简历')),
    ('ciweishixi.com', ('07 求职与考编', '招聘')),
    ('wondercv.com', ('07 求职与考编', '简历')),
    ('100chui.com', ('07 求职与考编', '简历')),
    ('pbcstu.cn', ('07 求职与考编', '备考资料')),

    # --- 10 娱乐与资源 ---
    ('hndegao.com', ('10 娱乐与资源', '影视视频')),
    ('tsdelong.com', ('10 娱乐与资源', '影视视频')),
    ('gamer520.com', ('10 娱乐与资源', '游戏资源')),
    ('nsthwj.cn', ('10 娱乐与资源', '游戏资源')),
    ('nsthwj.vip', ('10 娱乐与资源', '游戏资源')),
    ('4kwallpapers.com', ('10 娱乐与资源', '壁纸与素材')),
    ('haowallpaper.com', ('10 娱乐与资源', '壁纸与素材')),

    # --- 2026-11-01 补：99 待整理 桶底收敛（7 组通用规则） ---
    # 刻意「具体域名在前、宽泛正则在 R 里兜底」：EXACT 命中即返回，不会误伤别的站点。
    # 1) 邮箱：除 Gmail/QQ 之外的 webmail（原先只有 R 表里那 4 条，Outlook 漏网）
    ('outlook.live.com', ('01 日常常用', '邮箱')),
    ('outlook.office.com', ('01 日常常用', '邮箱')),
    ('outlook.com/mail', ('01 日常常用', '邮箱')),
    # 2) 影视视频：豆瓣系/在线影视发现站
    ('moovie.c2v2.com', ('10 娱乐与资源', '影视视频')),
    # 3) 设计素材：UI 风格库与界面灵感（与壁纸区分开，前者是「参考」不是「壁纸」）
    ('stylekit.top', ('10 娱乐与资源', '设计素材')),
    ('collectui.com', ('10 娱乐与资源', '设计素材')),
    # 4) 网络与设备：IP/DNS 泄漏检测、指纹浏览器、号码归属
    ('browserleaks.com', ('01 日常常用', '网络与设备')),
    ('dnsleaktest.com', ('01 日常常用', '网络与设备')),
    ('ping0.cc', ('01 日常常用', '网络与设备')),
    ('adspower', ('01 日常常用', '网络与设备')),
    ('lexmount.com', ('01 日常常用', '网络与设备')),
    ('phonevalidator.com', ('01 日常常用', '网络与设备')),
    # 5) 生活与政务：学生教育优惠导航
    ('edumails.cn', ('01 日常常用', '生活与政务')),
    # 6) 量化投资：券商 OpenAPI 文档（?spec=trade，不是 AI 那个 API 平台）
    ('openapi-docs.fosunxcz.com', ('03 量化投资', '行情数据接口')),
    # 7) 云托管 / API 中转 / AI 榜单 / logo 生成 / eSIM
    ('bot-hosting.net', ('02 AI 与大模型', '算力与云平台')),
    ('hyxware.com', ('02 AI 与大模型', 'API 与密钥平台')),
    ('arena.ai', ('02 AI 与大模型', '资讯与教程')),
    ('shopify.com/zh/tools/logo', ('08 自媒体与创作', '创作工具')),
    ('airnova.app', ('09 境外服务与账号', 'eSIM 与漫游')),
    ('cellfie.ge', ('09 境外服务与账号', 'eSIM 与漫游')),
    # 本地服务页（ESP32 代理等）：书签里指向 127.0.0.1 的都属于「身边这台设备」
    ('127.0.0.1', ('01 日常常用', '网络与设备')),
]

# ============================================================
# 2. 通用正则规则
#    注意顺序：更具体的 GitHub 仓库规则必须排在 `github\.com` 兜底规则之前。
# ============================================================
R = [
    (('02 AI 与大模型', '对话助手'), [
        r'chat\.deepseek', r'deepseek\.com', r'doubao\.com/chat', r'www\.kimi\.com',
        r'yuanbao\.tencent', r'tongyi\.aliyun\.com', r'chatgpt\.com', r'chat\.chatbot\.app',
        r'claude\.ai', r'aistudio\.google\.com/prompts', r'yiyan\.baidu\.com',
        r'manus\.im', r'chat\.antafu\.com', r'chat\.b\.ai', r'open\.bigmodel\.cn',
        r'bigmodel\.cn', r'gemini\.google',
    ]),
    (('02 AI 与大模型', 'API 与密钥平台'), [
        r'platform\.openai\.com', r'platform\.moonshot\.cn', r'platform\.agnes-ai',
        r'agnes-ai\.com', r'build\.nvidia\.com', r'bitdeer\.ai', r'openrouter\.ai',
        r'aistudio\.google\.com/api-keys', r'bailian\.console', r'console\.celeris',
        r'teamorouter\.com', r'gorouter\.app', r'open\.cherryin\.ai', r'freebuff\.com',
        r'free\.empero\.org', r'myaccount\.console\.aliyun', r'bigmodel\.cn/finance',
        r'cherryai\.com\.cn',
    ]),
    (('02 AI 与大模型', '开发框架与工具'), [
        r'langchain\.com', r'smith\.langchain\.com', r'dify\.ai', r'coze\.cn',
        r'trae\.cn', r'cursor\.sh', r'authenticator\.cursor', r'kiro\.dev',
        r'getkiro\.com', r'ollama\.com', r'neo4j\.com',
    ]),
    (('02 AI 与大模型', '开源项目与模型'), [
        r'huggingface\.co', r'modelscope\.cn', r'milvus\.io', r'feishu\.cn/wiki',
        r'github\.com/milvus-io/milvus',
    ]),
    (('02 AI 与大模型', '资讯与教程'), [
        r'zhuanlan\.zhihu\.com/p/(19556970|79109594|18968926|19614084|19891553)',
        r'mp\.weixin\.qq\.com/s/', r'agenticai-learning\.org',
        r'01\.me/2026/01/ai-agent', r'cnblogs\.com/LiShengTrip',
        r'blog\.csdn\.net/weixin_44238683', r'bilibili\.com/video/BV1X4GGziEyr',
        r'bilibili\.com/video/BV1uNk1YxEJQ', r'zhihu\.com/search\?type=content',
    ]),

    (('03 量化投资', '行情数据接口'), [
        r'tushare', r'akshare', r'alphavantage\.co', r'twelvedata\.com',
        r'currencybeacon\.com', r'docs\.itick\.org', r'alltick\.io', r'newsapi\.org',
    ]),
    (('03 量化投资', '券商与开户'), [
        r'interactivebrokers', r'schwab\.com', r'moomoo\.com', r'robinhood\.com',
        r'gate\.com/zh',
    ]),
    (('03 量化投资', '策略与交易框架'), [
        r'github\.com/(AI4Finance-Foundation/FinRL|openctp/openctp|vnpy/vnpy'
        r'|TauricResearch/TradingAgents|FeiCoder/BreadFree-Simu'
        r'|The-Swarm-Corporation/AutoHedge|NoFxAiOS/nofx|bbfamily/abu)',
    ]),
    (('03 量化投资', '学习与研报'), [
        r'zhuanlan\.zhihu\.com/p/(688296339|1998038107359040657'
        r'|1997015320444048840|1957390110170538402)',
        r'bilibili\.com/video/BV1zWypB3E9a',
    ]),

    (('04 编程开发', '小程序与微信开发'), [r'developers\.weixin\.qq\.com']),
    (('04 编程开发', '算法与刷题'), [r'nowcoder\.com', r'blog\.nowcoder\.net']),
    (('04 编程开发', '工具链'), [
        r'docs\.docker\.com', r'app\.docker\.com', r'app\.diagrams\.net', r'draw\.io',
        r'squoosh\.app', r'compress\.fiveyoboy', r'googlechromelabs\.github\.io',
        r'github\.com/settings/tokens', r'skillhub\.tencent\.com', r'clawhub\.ai',
        r'codefather\.cn',
        r'github\.com/(microsoftarchive/redis|qishibo/AnotherRedisDesktopManager)',
    ]),
    (('04 编程开发', '教程与博客'), [
        r'blog\.csdn\.net', r'cnblogs\.com', r'runoob\.com', r'yuque\.com',
        r'zhuanlan\.zhihu\.com/p/25334672',
    ]),

    (('06 GitHub 与代码托管', 'Agent 与 LLM'), [
        r'github\.com/(xingyunyang01/AIAgent|pingcy/ace-langgraph|666ghj/BettaFish'
        r'|bytedance/deer-flow|unclecode/crawl4ai|infiniflow/ragflow'
        r'|Wei-Shaw/sub2api|lincunyuan/Financial_Agent|langchain-ai/langgraph)',
    ]),
    (('06 GitHub 与代码托管', '量化与交易'), [r'github\.com/(hengxingtx/RAG_News)']),
    (('06 GitHub 与代码托管', '内容生成与爬虫'), [
        r'github\.com/(harry0703/MoneyPrinterTurbo|5ime/video_spider|Anning01/AIMedia'
        r'|YILING0013/AI_NovelGenerator|OpenAISpace/ai-trend-publish|SiyuanJia/brief'
        r'|Haojen/Helper-for-Twitter|nixuehan/rabbit)',
    ]),
    (('06 GitHub 与代码托管', '网络与代理工具'), [
        r'github\.com/(hwanz/SSR-V2ray-Trojan-vpn|strongshuai/proxy-checker'
        r'|tashfeenahmed/freellmapi|popjane/free_chatgpt_api'
        r'|xinxinshuhao-create/grok-register)',
    ]),
    (('06 GitHub 与代码托管', '学习与面试'), [
        r'github\.com/(NLP-LOVE/ML-NLP|wdndev/llm_interview_note|liguodongiot/llm-action'
        r'|wolverinn/Waking-Up|remoteintech/remote-jobs'
        r'|qishibo/AnotherRedisDesktopManager|wang-michael/rpcFramework-demo)',
    ]),
    (('06 GitHub 与代码托管', '其他仓库'), [r'github\.com']),

    (('07 求职与考编', '招聘'), [
        r'zhaopin', r'zhipin', r'liepin', r'51job', r'offcn', r'huatu', r'gwy',
        r'sydw', r'greenhouse', r'linkedin', r'gongkao', r'career', r'jobs?\.',
        r'campus', r'hrss\.', r'mohrss', r'icbc', r'abchina', r'bankcomm',
        r'chinahr', r'yingjiesheng', r'shixi',
    ]),
    (('07 求职与考编', '银行'), [r'bank', r'cmbchina', r'ccb\.com', r'boc\.cn']),

    (('08 自媒体与创作', '视频平台'), [
        r'bilibili\.com/?$', r'bilibili\.com/video', r'youtube\.com', r'ixigua\.com',
        r'channels\.weixin\.qq\.com',
    ]),
    (('08 自媒体与创作', '图文平台'), [
        r'toutiao\.com', r'baijiahao\.baidu\.com', r'xiaohongshu\.com',
        r'fanqienovel\.com', r'tophub\.today', r'dr\.jd\.com',
        r'mp\.weixin\.qq\.com/cgi-bin/home', r'arkad\.xiaohongshu', r'ark\.xiaohongshu',
        r'tutti\.so', r'zaowujuzhen\.com',
    ]),
    (('08 自媒体与创作', '创作工具'), [
        r'gamma\.app', r'canva\.cn', r'slidesgo\.com', r'logo-creator\.io',
        r'lovart\.ai', r'artlist\.io', r'jimeng\.jianying\.com', r'libary\.daniu7',
        r'jimeng', r'nano-banana',
    ]),

    (('09 境外服务与账号', '代理与节点'), [
        r'pages\.dev', r'dnshe\.com', r'free\.mayun\.us', r'ziyoufly\.com',
        r'kjgx668\.blogspot', r'loc567\.com', r'saily\.com', r'cobo626\.com',
        r'laddervpn', r'expressvpn\.com', r'protonvpn\.com', r'veepn\.com',
        r'planet-vpn', r'edt-aio-nav', r'ccwu\.cc', r'uscardforum\.com',
        r'chajianxw\.com', r'i-link', r'giffgaff',
    ]),
    (('09 境外服务与账号', '保号与接码'), [
        r'textnow\.com', r'wetalkapp\.com', r'myip\.com', r'ip\.skk\.moe',
        r'mockaddress\.com', r'applefreeid\.com', r'appi\.lol',
    ]),
    (('09 境外服务与账号', 'eSIM 与漫游'), [r'esim', r'uptodown\.com']),
    (('09 境外服务与账号', '社媒与娱乐'), [
        r'(^|\.)x\.com', r'reddit\.com', r'threads\.com', r'quora\.com',
        r'telegram\.org', r'facebook\.com', r'instagram\.com', r'tiktok\.com',
        r'line\.me',
    ]),

    (('01 日常常用', '搜索与门户'), [
        r'(^|//)(www\.)?baidu\.com/?$', r'baidu\.com/s\?', r'baidu\.com/link\?url',
        r'zhihu\.com/?$', r'workbuddy\.cn',
        # 搜索引擎结果页：标题里带具体 query，域名判断不出来
        r'google\.com/search', r'bing\.com/search', r'duckduckgo\.com/\?',
        r'so\.com/s\?', r'sogou\.com/web',
    ]),
    (('01 日常常用', '邮箱'), [
        r'mail\.163\.com', r'mail\.qq\.com', r'mail\.google\.com', r'wx\.mail\.qq\.com',
        # 2026-11-01 补：通用 webmail 特征，避免每来一个邮箱站都要手写 EXACT
        r'^https?://mail\.', r'outlook\.(live|office)\.com', r'proton\.me',
        r'mail\.(126|sina|aliyun|yandex|ru)\.',
    ]),
    (('01 日常常用', '生活与政务'), [
        r'gjj\.beijing\.gov\.cn', r'apply\.jtw\.beijing', r'zwfw\.gaj\.beijing',
        r'gaj\.beijing\.gov\.cn', r'qweather\.com', r'tplogin\.cn', r'192\.168\.1\.1',
        r'mysmth\.net', r'service\.dji\.com', r'veg001\.com', r'thepaper\.cn',
        r'edumail',
    ]),
    (('01 日常常用', '资讯社区'), [r'reddit', r'tophub', r'zhihu']),

    # ---- 2026-11-01 补：通用规则兜底（EXACT 管具体站，这里管「同一类站的后来者」）----
    # 注意顶层仍写**旧口径**：10 娱乐与资源 → 输出才会映射成 04 娱乐与资源
    (('01 日常常用', '网络与设备'), [
        r'browserleaks\.com', r'dnsleaktest\.com', r'ping0\.cc', r'ipinfo\.io',
        r'ip\.sb', r'ip138\.com', r'whatismyip', r'ipip\.net',
        r'adspower', r'lexmount', r'multilogin', r'phonevalidator',
        r'^https?://(127\.0\.0\.1|localhost)(:\d+)?(/|$)',
    ]),
    (('10 娱乐与资源', '设计素材'), [
        r'stylekit', r'collectui\.com', r'dribbble\.com', r'behance\.net',
        r'awwwards\.com', r'uisdc\.com', r'zcool\.com\.cn', r'figma\.com',
        r'uimovement', r'pinterest\.com/pin',
    ]),
    (('10 娱乐与资源', '影视视频'), [
        r'douban\.com', r'moovie\.', r'mgtv\.com', r'iqiyi\.com', r'youku\.com',
        r'v\.qq\.com/x/cover', r'm1905\.com', r'zimuku', r'subhd', r'olevod',
    ]),
]

FALLBACK = ('99 待整理', '')

# 高置信标题规则：排在域名规则之前，避免被 baidu.com / zhihu.com 之类的宽泛域名先抓走。
# 这两条是用户明确纠正过的分类错误，改动前请先确认。
# ⚠️ 这里的顶层必须写**旧口径**（05 科研与学术 / 07 求职与考编）：
#    plan_one 会拿 (top, sub) 去 ROUTE / NEW_KEEP 里查「旧分类 → 新分类」的映射，
#    写成新口径（03 科研与学术）就查不到，结果白命中、直接掉进 99 待整理。
#    实测 2026-11-01：「HFSS Waveport 计算器」「通 信天 线 建模…」两条就是被这个错位坑掉的。
TITLE_RULES = [
    (('05 科研与学术', '学术工具'),
     ['天线建模', '天线仿真', '天线设计', '通信天线', '电磁仿真', 'hfss']),
    (('07 求职与考编', '公务员'),
     ['考试录用公务员', '录用公务员', '招录公务员', '考试录用人民警察',
      '招考公告', '公开遴选', '选调生']),
]

# 标题关键词（招聘类网站常把意图写在标题里，域名看不出来）
TITLE_KW = [
    (('07 求职与考编', '简历'), ['简历']),
    (('07 求职与考编', '招聘'),
     ['招聘', '校招', '校园招聘', '笔试', '在线评测', '网申', '职位', '应聘',
      '实习', '人才', 'recruit', 'career']),
]

# 原树里已有的求职子树 → 对应的新子文件夹（保持原层级语义）
JOB_SUBTREE = [
    (r'^求职/公务员', '公务员'), (r'^求职/事业编', '事业编'),
    (r'^求职/央企国企', '央企国企'), (r'^求职/外企', '外企'),
    (r'^求职/银行', '银行'), (r'^求职/高校', '高校'),
    (r'^求职/招聘', '招聘'), (r'^求职/备考资料', '备考资料'),
    (r'^招聘/国有银行', '国有银行'), (r'^招聘$', '招聘'),
    (r'^求职$', '招聘'), (r'^简历', '简历'), (r'^新职位', '新职位'),
    (r'^应聘软件', '应聘软件'),
]


def classify(item):
    """一条书签 → (顶层分类, 子分类, 命中规则标记)。

    item 需要含: url / name / old_path
    返回 (top, sub, rule_tag)
    """
    u = (item.get('url') or '').lower()
    t = item.get('name') or ''
    old = item.get('old_path') or ''
    blob = (u + ' ' + t).lower()
    blobns = re.sub(r'\s+', '', blob)   # 去掉空白再匹配，应对「天 线」这类断字标题

    # A. 已经在原「职业规划」子树里的，沿用原层级语义
    if '/职业规划' in old:
        sub = old.split('/职业规划/', 1)[1].strip('/') if '/职业规划/' in old else ''
        for pat, target in JOB_SUBTREE:
            if re.search(pat, sub):
                return ('07 求职与考编', target, 'A:job-subtree')
        return ('07 求职与考编', '招聘', 'A:job-subtree')

    # B0. 高置信标题
    if re.search(r'^https?://(www\.)?zhihu\.com/?$', u):
        return ('01 日常常用', '资讯社区', 'B0:zhihu-home')
    for (top, sub), kws in TITLE_RULES:
        for kw in kws:
            if kw in blobns:
                return (top, sub, 'B0:title-strong')

    # B. 精确覆盖
    for key, (top, sub) in EXACT:
        if key.lower() in u:
            return (top, sub, 'B:exact')

    # C. 标题关键词
    for (top, sub), kws in TITLE_KW:
        for kw in kws:
            if kw in blob:
                return (top, sub, 'C:title-kw')

    # D. 通用规则
    for (top, sub), pats in R:
        for p in pats:
            if re.search(p, u, re.I) or re.search(p, blob, re.I):
                return (top, sub, 'D:regex')

    return (FALLBACK[0], FALLBACK[1], 'F:fallback')


def frozen_of(old_path):
    """判断条目是否落在 8 个冻结文件夹里。

    old_path 形如 '/书签栏/职业规划/求职/公务员'
    返回 (冻结文件名, 其下相对路径) 或 (None, None)
    """
    for f in FROZEN:
        pfx = '/书签栏/' + f
        if old_path == pfx or old_path.startswith(pfx + '/'):
            return f, old_path[len(pfx):].strip('/')
    return None, None


def plan_one(item):
    """对单条书签算出最终归位结果，写回 item 并返回。

    新增字段：
      old_parts / plan_parts   原始路径段 / 目标路径段（列表，不含条目本身）
      plan_path                目标路径字符串 'a/b'
      origin                   frozen | added | new | fallback
      rule_top / rule_sub      规则引擎原始判定（诊断用，便于回答「为什么归这里」）
      rule                     命中规则的标记
    """
    old_path = item.get('old_path') or ''
    top, sub, tag = classify(item)
    item['rule_top'], item['rule_sub'], item['rule'] = top, sub, tag

    fp, fsub = frozen_of(old_path)
    if fp:
        item['plan_path'] = fp + ('/' + fsub if fsub else '')
        item['origin'] = 'frozen'
        return item

    key = (top, sub)
    if key in ROUTE:
        t, s = ROUTE[key]
        item['plan_path'] = t + '/' + s
        item['origin'] = 'added'
    elif (top, None) in ROUTE:
        t, s = ROUTE[(top, None)]
        item['plan_path'] = t + '/' + s
        item['origin'] = 'added'
    elif top in NEW_KEEP:
        nt = NEW_KEEP[top]
        item['plan_path'] = nt + ('/' + sub if sub else '')
        item['origin'] = 'new'
    else:
        item['plan_path'] = '99 待整理'
        item['origin'] = 'fallback'
    return item


def top_order():
    """顶层文件夹的展示顺序：先新建分类，再冻结文件夹。"""
    return list(NEW_ORDER) + [f for f in FROZEN if f not in NEW_ORDER]


def folder_sort_key(path):
    """按 top_order 排序，再按路径字符串排序。"""
    order = top_order()
    head = path.split('/')[0]
    rank = order.index(head) if head in order else 999
    return (rank, path)


def summarize(items):
    """统计各顶层 / 子层的条目数，供前端与卡片使用。"""
    agg = defaultdict(lambda: defaultdict(int))
    origin = defaultdict(int)
    for it in items:
        parts = it['plan_path'].split('/')
        top = parts[0]
        sub = parts[1] if len(parts) > 1 else ''
        agg[top][sub or '-'] += 1
        origin[it['origin']] += 1

    rows = []

    def _row(top):
        subs = agg[top]
        rows.append({
            'name': top,
            'total': sum(subs.values()),
            'children': [{'name': k, 'count': v}
                         for k, v in sorted(subs.items(), key=lambda kv: -kv[1])],
            'frozen': top in FROZEN,
        })

    known = top_order()
    for top in known:
        if top in agg:
            _row(top)
    # 「只整理勾选的分类」模式下，未勾选的分支按原路径留在方案树里，
    # 其顶层（学习 / 工具 / ESIM …）不在 top_order 里，必须补上，否则树上有、分类列没有。
    for top in sorted(t for t in agg if t and t not in known):
        _row(top)
    return {'tops': rows, 'origin': dict(origin), 'total': len(items)}
