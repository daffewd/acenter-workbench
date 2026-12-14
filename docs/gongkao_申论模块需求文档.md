# 公考助手 · 申论模块需求与落地说明

> 版本 v1（2026-11-02）｜应用：`gongkao`（:58014）｜代码：`system/gongkao/shenlun_engine.py` + `tools/sync_shenlun.py` + `app/gongkao/`

---

## 1. 目标与范围

备考页解决的是**行测选择题**（题库判分、错题本、正确率）。申论是主观题，判分逻辑不同，需要的不是题库刷题，而是三件事：

| 需求 | 落地方式 |
|---|---|
| 有话可写（素材与语料） | 抓人民日报评论版、人民网评、半月谈评论，按主题归类，抽可摘句 |
| 会写（题型方法） | 五大题型答题框架 + 15 类公文文种 + 规范表达词库 |
| 写得对（真题与批改） | 275 套申论真题（含参考答案）+ 本地作答稿 + LLM 按采分点批改 |

**不在范围内**：申论自动打分排名、押题预测、范文代写（范文只收录公开媒体评论原文，不生成）。

---

## 2. 数据源

### 2.1 评论素材

| 源 | 地址 | 栏目 | 抓取口径 |
|---|---|---|---|
| 人民日报评论版 | `paper.people.com.cn/rmrb/pc/layout/YYYYMM/DD/node_05.html` | 人民时评、人民论坛、评论员观察、金台随笔、微观、人民锐评、暖闻热评、现场评论、连线评论员… | 按日期回溯，先确认版名含「评论」再抓（周末常无评论版，自动跳过）；标题尾括号即栏目名 |
| 人民网评 | `opinion.people.com.cn/GB/223228/index.html` | 壹时评、人民网评 | 观点频道列表页，摘 n1/ 详情页 |
| 半月谈评论 | `www.banyuetan.org/byt/banyuetanpinglun/index.html` | 半月谈评论 | 只认 `/pl/detail/`（该列表页混着全站要闻，必须按路径过滤） |

**正文抽取规则**（`extract_paras`）：
1. 先删 `<script>/<style>`（含不闭合残余，否则页面统计脚本会混进正文）
2. 定位正文容器（`rm_txt_con` / `article` / `content` / `TRS_Editor`），截到 `foot|share|comment|related` 之前
3. **只取 `<p>` 标签**——正文的天然载体，导航/按钮都在 div 里
4. 逐段过滤：少于 14 字、纯按钮词、含 JS 特征（`content +=`、`innerHTML`、`document.`）、含 URL、报纸日期行、无中文 → 丢弃
5. 全文少于 200 字视为抓取失败，不入库

**主题打标**：15 个申论常考主题（基层治理/乡村振兴/科技创新/数字经济/生态文明/文化自信/民生保障/法治建设/营商环境/青年成长/公共服务/改革开放/党的建设/消费内需/安全发展），关键词命中即打标，每篇最多 4 个。

**可摘句**：只收「能直接化用进分论点」的议论句——长度 18–72 字、不是新闻式开头（最近/近日/据悉…）、且命中议论结构（既要…又要 / 不仅…更 / 关键在于 / 意味着 / 必须…）或是引述（指出/强调+引号）。每篇最多 5 条。

### 2.2 申论真题

| 项 | 值 |
|---|---|
| 仓库 | `ProfessorZhi/gwy-zhenti`（Markdown 结构化题库，人和 AI 都可读） |
| 清单 | `catalog/manifest.jsonl`（1683 卷，其中申论 944 卷） |
| 抓取范围 | 国考全量 + 2023–2026 各省考（本次入库 275 卷 / 1028 题） |
| 镜像 | 依次尝试 ghfast.top → gh-proxy.com → jsDelivr → raw.githubusercontent |
| 单卷结构 | YAML frontmatter（考试/地区/年份/卷型/来源） + `## 给定材料`（`### 材料 N`） + `## 题目`（`### 第 N 题` + 题干 + 关联材料 + 作答要求 + `<details>` 参考答案） |

**题型判定顺序**（`classify_question`，只有五大题型，无「其他」）：

1. 文章写作 —— 自拟题目/写一篇作文/策论文/议论文/联系实际
2. 贯彻执行 —— 拟写/拟定/起草/发言材料/宣传稿/信息专报/内容要点/提纲/倡议书…
3. 综合分析 —— 谈谈…理解/认识/看法、如何理解、含义/内涵、评析、之间的关系
4. 归纳概括（前置判定）—— 题干含「概括/概述/归纳/梳理/提炼/总结」且未要求「提出对策」
5. 提出对策 —— 对策/建议/措施/如何解决
6. 兜底 → 归纳概括

本次分布：归纳概括 326 / 文章写作 250 / 贯彻执行 237 / 提出对策 125 / 综合分析 90。

---

## 3. 数据模型

存储目录 `data/gongkao/shenlun/`：

### `essays.jsonl`

| 字段 | 说明 |
|---|---|
| id | `rmrb:<content_id>` / `people:<cXXX-XXXX>` / `byt:<mid>` |
| source / column / page | 人民日报·人民时评·评论 / 人民网·壹时评 / 半月谈·半月谈评论 |
| title / date / url | 标题（已剥离栏目后缀）、发布日期、原文链接 |
| paragraphs[] | 正文段落 |
| chars | 正文字数 |
| themes[] | 主题标签 |
| quotes[] | 可摘句 |

### `questions.jsonl`

| 字段 | 说明 |
|---|---|
| id | `<paper_id>#<题号>` |
| paper_id / paper_title / area / year / paper_type | 卷宗归属 |
| no / type | 题号 / 五大题型 |
| stem / requirement | 题干 / 作答要求（含分值与字数） |
| materials / material_nos | 关联到的给定资料原文（≤12000 字） |
| answer / answer_note | 参考答案 / 固定标注「来自公开题库整理，非官方答案」 |

### `papers.json`
卷索引：`{id, title, area, year, paper_type, question_count, material_count, has_answer, source_url, question_ids[]}`

### `drafts.json`
我的作答：`{ "<qid>": {text, chars, updated_at} }` —— 只存本地，不外发。

---

## 4. 接口

| 方法 | 路径 | 说明 |
|---|---|---|
| GET | `/api/shenlun/status` | 素材/真题/作答统计 + 上次同步 |
| GET | `/api/shenlun/essays?source=&column=&theme=&q=&page=&size=` | 素材列表（分页） |
| GET | `/api/shenlun/essay?id=` | 正文 + 可摘句 + 同主题 + 上下篇 |
| GET | `/api/shenlun/themes` | 主题分布 |
| GET | `/api/shenlun/quotes?theme=&page=` | 金句汇总 |
| GET | `/api/shenlun/papers?year=&area=&q=` | 卷列表 + 年份/地区分布 |
| GET | `/api/shenlun/paper?id=` | 单卷题目清单（不含答案） |
| GET | `/api/shenlun/question?id=&answer=0\|1` | 单题（材料/题干/要求/参考答案/草稿） |
| GET | `/api/shenlun/quiz?type=&year=&area=` | 随机抽题（不含答案） |
| GET | `/api/shenlun/types` | 题型方法库 + 规范表达 |
| GET | `/api/shenlun/drafts` | 作答列表 |
| POST | `/api/shenlun/draft` | 保存草稿（`{id, text}`，text 空即删除） |
| POST | `/api/shenlun/review` | LLM 批改（`{id, text}`） |
| GET/POST | `/api/shenlun/sync` | 同步任务状态 / 启动（后台子进程） |

**批改提示词约束**：给模型题干 + 要求 + 材料节选 + 参考答案 + 考生作答，要求输出「估分 / 采分点命中（引用考生原话）/ 主要问题 ≤3 条 / 可套用的修改建议 / 总评」；硬性要求**不得编造材料外内容**，且参考答案非标准答案，考生答案成立但不同时必须认可。

---

## 5. 前端

顶级菜单新增「申论」（位于「备考」之后），五个子标签：

| 子标签 | 内容 |
|---|---|
| 概览 | 四项指标（素材/真题/题目/作答）+ 数据来源与同步 + 主题分布（点击即筛素材）+ 最新评论 |
| 素材 | 来源/栏目/主题三重筛选 + 全文搜索 + 左列表右阅读器 + 可摘句 + 同主题 |
| 金句 | 跨文章摘句卡片，带出处与主题，点标题回原文 |
| 真题 | 卷卡片列表（年份/地区筛选）→ 卷内做题：左题目列表 + 右题干/材料/作答框/参考答案/批改结果 |
| 题型 | 五大题型：答题步骤 / 常见丢分点 / 结构模板 / 公文文种；底部规范表达词库 |

样式沿用备考页的 `study-split / material-item / reader-*` 组件，新增 `sl-*` 前缀类；窄窗口（≤1240px / ≤1080px）自动收窄左栏。

---

## 6. 诚实性约定（不可破）

1. 评论素材只收录公开原文，**不改写、不生成**；正文里出现 URL/脚本片段的一律丢弃。
2. 真题参考答案一律标注「来自公开题库整理，非官方答案」，前端卷头和题目区双重提示。
3. 题型方法库标注「公开考试方法论整理，不等同于官方评分标准」。
4. 抓不到就显示空态并提示同步，**不用示例数据填充**。
5. 作答稿只写本地 `drafts.json`，批改时才把题干与作答发给模型（走工作台 LLM 收口）。

---

## 7. 验收口径

| 项 | 标准 | 实测 |
|---|---|---|
| 素材入库 | ≥100 篇，正文无脚本/导航残留 | 112 篇，可疑段落 0，平均 1761 字 |
| 真题入库 | ≥200 卷 / ≥800 题，五类题型无「其他」 | 275 卷 / 1028 题，五类齐全 |
| 题型分类 | 抽样人工核对无明显错判 | 国考副省级 5 题分类全部正确 |
| 批改链路 | 返回估分 + 逐条采分点 + 引用考生原话 | 通过，amd/DeepSeek-V4-Flash，约 106s |
| 草稿 | 保存/读回/清空 | 通过 |
| 页面 | 五子标签渲染正常，窄窗口不破版 | 通过（1440 / 1080） |

---

## 8. 维护手册

```bash
# 全量同步（评论 15 天 + 真题 2023-2026），约 7 分钟
env -u HTTP_PROXY -u HTTPS_PROXY python system/gongkao/tools/sync_shenlun.py

# 只同步评论（约 15 秒）
python system/gongkao/tools/sync_shenlun.py --essay-days 15 --skip-papers

# 只同步真题
python system/gongkao/tools/sync_shenlun.py --skip-essays --papers-years 2024,2025,2026

# 改了题型规则：只重算分类，不重下（秒级）
python system/gongkao/tools/sync_shenlun.py --reclassify-only

# 改了主题/金句规则：只重算标签，不重下
python system/gongkao/tools/sync_shenlun.py --rerender-only
```

前端「概览 → 立即同步 / 只同步素材」走 `POST /api/shenlun/sync`（后台子进程，日志写 `data/gongkao/shenlun/sync.log`）。

---

## 9. 待办

| 优先级 | 事项 | 说明 |
|---|---|---|
| P1 | 真题按卷限时模式 | 当前逐题做，缺整套计时与交卷 |
| P1 | 批改结果落盘 | 现在刷新即丢，应存进 drafts.json 的子字段 |
| P2 | 素材与真题联动 | 读某篇评论时推荐「同主题近年真题题目」 |
| P2 | 我的作答页 | 已有 `GET /api/shenlun/drafts`，前端未做入口 |
| P3 | 公文文种模板扩充 | 现 8 类，可补通报/纪要/调研报告正文范例 |
