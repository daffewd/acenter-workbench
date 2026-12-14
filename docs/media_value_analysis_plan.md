# media「价值分析 / 选题中心」开发方案

> 状态：方案阶段（未实现）。目标：在 media 工作台新增一个「选题中心」tab，作为多平台内容运营的"策略参谋"——
> 告诉运营者**各平台适合发什么主题、怎么写、怎么快速变现**，并**基于本账号历史发布与数据给出优化方向**。

---

## 1. 目标与范围

### 1.1 四大分析模块
| 模块 | 解决的问题 | 主要输入 |
|------|-----------|---------|
| A. 平台选题建议 | 各平台适合发什么样的主题 | 平台画像 + 少量聚合数据 + LLM 平台知识 |
| B. 文章风格指南 | 怎么写（标题/结构/语气/配图/字数） | 目标平台 + 账号历史高互动特征（可选） |
| C. 变现路径 | 怎么快速变现、各平台怎么选 | 平台变现机制知识 + 账号体量/收入结构 |
| D. 我的优化方向 | 基于历史发布与数据的个性化诊断 | `article_metrics` / `platform_daily_metrics` / `platform_daily_income` 聚合 |

### 1.2 非目标（明确不做什么）
- 不替代现有「热点发现 / 自动生成 / 草稿」流程，而是建立在已有数据与 LLM 之上的**上游策略层**。
- 不做选题的自动抓取与自动发文；只产出"建议 + 示例"，用户可一键带入现有生成流程（P2）。

---

## 2. 架构总览

完全沿用现有 media 的"巨石拆分"约定（与 `analytics.py` / `risk_rules.py` 一致）：

- **后端新模块**：`system/media/backend/server_modules/value_analysis.py`
  - 在 `server.py` 的 `_SERVER_MODULES` 元组（server.py:77）**末尾追加** `"value_analysis.py"`，随 `exec` 进入共享 Flask 命名空间，用 `@app.route(...)` 直接注册路由。
  - 复用共享命名空间里的：`call_glm_chat`（b.ai 免费模型）、`analytics.py` 的查询函数、`_get_db()`、风控 `detect_risk_terms`。
- **前端新 tab**：`选题中心`
  - `app.js` 的 `menus` 数组（app.js:35）新增 `{key:'topic', label:'选题中心', icon:<svg>}`，排在 `analytics` 之后。
  - `loadPageDataNow`（app.js:1452）新增 `if (key === 'topic')` 分支加载数据。
  - `index.html` 新增 `<template v-if="page === 'topic'">` 区块（与 `dashboard`/`analytics` 同级）。
  - `style.css` 视情新增 `.topic-*` 样式（优先复用现有 `.card` / `.metric-sub` / `.rate-pill`）。
- **数据缓存**：SQLite `media_publisher.db` 新增 `topic_center_analysis` 表，结果缓存 **TTL 12h**（与概览"每 12 小时刷新一次"保持一致）。

---

## 3. 数据基础（已有，直接复用）

| 表 | 字段（相关） | 用于 |
|----|------------|------|
| `article_metrics` | platform, metric_date, reads/likes/comments/shares, income, title(可选) | 历史单篇表现、按主题/平台/时段聚合 |
| `platform_daily_metrics` | platform, metric_date, impressions/reads/likes/comments/shares | 每日趋势、平台活跃度 |
| `platform_daily_income` | platform, income_date, income | 变现结构、收入趋势 |
| `articles` | id, title, content, summary, status, created_at | 已发主题语料（topic 文本） |

> ⚠️ **数据置信度已知问题**：概览曾出现"未同步"平台行（头条 14:00 前缺昨日数据）；`article_metrics` 是逐篇同步、可能有缺口。
> 因此所有分析结论必须标注**数据日期 / 样本量 / 置信度**，样本不足时降级为"通用平台建议"，不臆造数字。

---

## 4. 后端 API 设计

### 4.1 总入口（推荐）
```
GET /api/topic/analyze?force=0
```
- 一次返回四大模块 JSON（前端分卡渲染，减少请求数）。
- 内部调用 4 个分析函数；`force=1` 跳过缓存重新生成。

### 4.2 可独立调用的子接口（便于 P2 交互）
```
GET /api/topic/platform-topics        # 模块 A：各平台适合主题
GET /api/topic/style-guide?platform=  # 模块 B：指定平台风格指南
GET /api/topic/monetization           # 模块 C：变现路径矩阵
GET /api/topic/optimize               # 模块 D：本账号优化诊断
```

### 4.3 缓存机制
- 新表 `topic_center_analysis(analysis_type, platform, payload_hash, result_json, generated_at)`。
- `GET` 命中且 `generated_at` 在 12h 内 → 直接返回；否则跑 LLM 生成并 upsert。
- 缓存键 = `analysis_type + platform`（optimize/platform-topics 为全局，platform 存 NULL）。

### 4.4 风控与安全
- LLM 产出的"选题示例 / 标题示例"须经 `detect_risk_terms` 扫描，命中政治/色情/暴力等则**剔除或标注**（`risk_note`），不阻止返回。
- `assert_not_political_content` 不适用（这里是建议文本，非待发内容），但示例不得出现违规词。

### 4.5 成本控制
- LLM 只生成"建议框架与示例"，聚合统计在本地 SQL 完成；prompt 强制 `response_format=json_object`。
- 12h 缓存 + 限频（如单用户每分钟 ≤ 2 次重新生成），避免 b.ai 额度抖动。

---

## 5. 前端设计

### 5.1 菜单与布局
- 侧栏新增 `选题中心`（icon 复用现有 `nav-icon` SVG 结构）。
- 页面顶部：刷新按钮 + "每 12 小时刷新一次"提示（与概览一致），刷新中显示 loading。
- 四张卡片，沿用 `.card` 容器：

**模块 A · 平台选题建议**
- 平台胶囊切换（微信 / 百家号 / 头条 / 小红书 / 知乎 …）。
- 每平台列出 `topics[]`：主题名 + 适合理由 + 选题示例标题 + 风险提示。

**模块 B · 文章风格指南**
- 平台下拉选择。
- 结构化展示：标题公式、开头钩子、正文结构模板、语气、建议字数、配图建议。

**模块 C · 变现路径**
- 矩阵：平台 × 变现方式（流量主 / 赞赏 / 付费专栏 / 带货 / 星图 / 接单 …）。
- 每行标注门槛、预估收益区间、对本账号的优先级（高/中/低）。

**模块 D · 我的优化方向**
- 数据诊断卡：最佳主题 Top3、最佳发布时段、收入结构占比。
- 行动项 `actions[3]`：结合 strengths / gaps 给出可执行建议（如"头条增加财经类频次""百家号配图改用正文实拍"）。

### 5.2 数据加载
- `loadPageDataNow('topic')` → `GET /api/topic/analyze` → 写入 `topicAnalysis` 响应式对象，前端分卡读取。
- `refreshTopicAnalysis(force=true)`：带 loading 调 `force=1`，完成 `reload`。

---

## 6. LLM 提示词要点（规划，非实现）

- **platform-topics**：系统"你是多平台内容策略专家"；输入=平台名 + 近 30 天聚合指标（阅读/互动/收入，如有）+ 账号已发主题；输出 `json:{topics:[{theme,why_fit,example_title,risk_note}]}`。
- **style-guide**：输入=平台 + 账号历史高互动文章特征（可选）；输出 `json:{title_formula,opening,hook,structure,tone,length,cover_tip}`。
- **monetization**：以"平台变现机制"相对固定的知识为主，LLM 组织成结构化清单，并按账号体量给优先级（避免每次重复生成基础平台知识 → P1 抽成静态知识表）。
- **optimize**：输入=本账号 `article_metrics` 按主题/平台/时段分组统计的 Top/Bottom + 收入结构；输出 `json:{strengths,gaps,actions:[3]}`。

> 输出统一做 JSON Schema 校验；字段缺失时前端降级展示，不崩。

---

## 7. 数据置信度与降级策略

- `optimize` 样本不足（< N 篇或关键平台未同步）→ 返回"样本不足，请先多发文并在概览同步数据"，**不臆造**。
- `platform-topics` / `style-guide` 缺数据时退化为"通用平台知识"，并标注"通用建议（非基于你的数据）"。
- 所有卡片右上角显示"数据截至 YYYY-MM-DD · 置信度：高/中/低"。

---

## 8. 实施阶段

### P0（MVP，可独立交付）
- [ ] 后端 `value_analysis.py`：`/api/topic/analyze` + 4 子函数 + 缓存表。
- [ ] `server.py` 注册模块；`init_db` 建 `topic_center_analysis` 表。
- [ ] 前端 `topic` tab 四卡（文本/JSON 为主，无复杂图表）。
- [ ] 重启 media，浏览器验证四卡有内容、刷新/缓存生效。

### P1（数据真实化 + 降本）
- [ ] `optimize` 接入真实 SQL 聚合（按主题/平台/时段分组统计 Top/Bottom）。
- [ ] 平台画像/变现机制抽成静态知识表（`topic_platform_knowledge.json` 或 DB 表），减少 LLM 重复生成基础内容。
- [ ] 与概览"未同步"联动：optimize 卡提示先同步缺失平台。

### P2（交互增强）
- [ ] 点"选题示例标题"一键带入「热点生成 / 草稿」流程（复用 `glm_hotspot_publish` 入口）。
- [ ] 按主题筛选历史表现可视化（ECharts 小图：主题 × 平均阅读/收入）。
- [ ] 行动项可"应用为自动生成约束"（写入 `auto_enqueue` 配置）。

---

## 9. 风险与注意

1. **LLM 输出必须结构化 + 风控扫描**，防止违规示例流出。
2. **成本**：b.ai 免费模型仍有频限，12h 缓存 + 限频是硬要求。
3. **数据口径**：已知"未同步"缺口，结论须标注日期/置信度，避免误导运营决策。
4. **解耦**：不改动 `overview` / `analytics` 既有接口，新模块独立，回滚只删 `_SERVER_MODULES` 一项 + 表。
5. **字段关联**：`article_metrics` 与 `articles` 未必有干净外键，optimize 聚合以 `article_metrics(metric_date, platform)` 为主，`articles` 仅作主题语料补充（P1 再细化关联）。

---

## 10. 涉及文件清单（预估）

| 类型 | 文件 | 改动 |
|------|------|------|
| 新增 | `system/media/backend/server_modules/value_analysis.py` | 四大分析函数 + 4 路由 + 缓存读写 |
| 改动 | `system/media/backend/server.py` | `_SERVER_MODULES` 末尾追加模块名 |
| 改动 | `system/media/backend/server_modules/core.py`（或 `init_db` 所在） | 建 `topic_center_analysis` 表 |
| 新增(可选 P1) | `system/media/backend/data/topic_platform_knowledge.json` | 平台画像/变现静态知识 |
| 改动 | `system/media/frontend/assets/app.js` | `menus` + `loadPageDataNow` + `topicAnalysis` 状态 + 刷新函数 |
| 改动 | `system/media/frontend/index.html` | `<template v-if="page==='topic'">` 四卡 |
| 改动 | `system/media/frontend/assets/style.css` | `.topic-*` 样式（按需） |
| 部署 | 同步到 `personal/media/app/...` 运行副本 + 重启 58005 | 同既有"对齐"流程 |

---

## 11. 验收口径（P0）

- 侧栏出现「选题中心」，点击进入四卡均有内容。
- 四卡数据来自真实 LLM +（若有）真实聚合；缺数据时显示"通用建议/样本不足"降级文案。
- 首次生成后 12h 内重复进入走缓存（接口响应 < 200ms）；`force=1` 可强制刷新。
- 刷新按钮显示 loading，且顶部提示"每 12 小时刷新一次"。
- 选题/标题示例不出现政治/色情等违规词（风控扫描生效）。
