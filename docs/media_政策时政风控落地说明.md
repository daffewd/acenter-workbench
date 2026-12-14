# media 政策/时政/领导人发布硬拦截 — 落地说明

> 对应指令：**「禁止发布评论政策相关的，media 的风控还是得改一下」**
> 澄清结论：① "评论政策相关的" = **政策/时政话题**（非 Reddit 平台政策、非两者都禁）；② 改动落点 = **配置中心-风控 tab 可见，且对全媒体生效**（复用 media 现有 `filter_rules` 风控体系，覆盖全部发布链路）。

---

## 1. 背景与判断

media 的风控体系 `filter_rules`（`autoEnqueueConfig.filter_rules`）原本就支持 `political` 类型规则，走 `assert_not_political_content` 做**硬拦截**。但原实现只覆盖"中国领导人"关键词，没有覆盖**政策/时政/军事/外交**等话题 —— 这正是用户指出的缺口。

既有发布链路里，以下入口**已经调用** `assert_not_political_content`（只拦领导人）：

- 热点自动入队标题（`auto_enqueue_hotspots.py`）
- 发现热帖分析（`discovery.py`）
- 热点点评生成 / 复盘解读（`glm_hotspot_publish.py`）
- 微信公众号文章 / 配图 / 摘要（`weixin.py`、`routes_accounts_articles.py`）
- 今日头条文章 / 微头条（`toutiao.py`）
- NewsNow 风格分析 / 调试（`tasks_newsnow_hotspots.py`）
- 发布任务执行（`core.py` 内部）

→ **最小改动原则**：把"政策/时政"词表扩展进 `detect_political_terms`，上述所有既有链路**自动**获得政策/时政拦截能力，无需逐处改代码，即实现"全媒体生效"。

唯一完全没接这层拦截的入口是 **`reddit_growth.py` 的评论草稿**（生成后存 `pending_confirm` 等人工确认，属"发布前"链路），需显式加闸门。

---

## 2. 改动清单

### 2.1 `system/media/backend/server_modules/core.py`
- 新增 `POLICY_TOPIC_KEYWORDS`：40+ 词，覆盖 `政治 / 时政 / 政策 / 国务院 / 中央政府 / 政协 / 两会 / 反腐 / 政治体制 / 政治改革 / 军委 / 解放军 / 军队 / 军事 / 武警 / 外交 / 台海 / 南海 / 主权 / 中美关系 / 中印关系` 等。
- 新增 `POLICY_TOPIC_PATTERNS`：3 条正则（政策文件 / 两会 / 反腐）。
- `detect_political_terms` 循环内追加对上述词表+正则的命中收集（去重、保序）。
- 新增非抛异常闸门 `media_policy_blocked(text, context="内容")` → `(blocked, reason)`：命中返回 `(True, 原因)` 并写 `app_log("warn", "media_policy_blocked", ...)`；未命中 `(False, "")`。与既有抛异常的 `assert_not_political_content` 并存，供"返回 400 而非抛 500"的入口使用。
- `assert_not_political_content` 文案改为 **"禁止生成或发布政策/时政/领导人相关内容"**（原"中国领导人相关内容"已不准确）。

### 2.2 路由 400 判定子串同步（关键、防回归）
原 `assert_not_political_content` 抛出的 `RuntimeError` 文案含固定串"禁止生成或发布中国领导人相关内容"，以下 4 个文件的 11 处用它区分 **400（合规拦截）vs 500（真错误）**：

- `discovery.py`（2 处）
- `glm_hotspot_publish.py`（4 处）
- `routes_accounts_articles.py`（1 处）
- `tasks_newsnow_hotspots.py`（4 处）

若只改 `core.py` 文案而不改这些判定，政策/时政命中会被误判为 500。已将判定子串统一改为稳定前缀 **"禁止生成或发布"**（新文案仍包含它），400 拦截判定保持不变。

### 2.3 `system/media/backend/server_modules/reddit_growth.py`（补全网唯一缺口）
- 评论草稿生成提示词加约束：严禁生成涉及政策/时政/政治/政府/领导人/军事/外交等敏感话题；若目标帖子属此类，直接输出 `{"comment":"", "reason":"该话题不适宜评论"}`。
- 生成后闸门（约 :1017）：`parsed` 后调 `media_policy_blocked(comment, "Reddit 评论草稿")`，命中即 `return 400 + {"blocked": True}`。
- 手动存草稿 `reddit_growth_save_task`（约 :1063）：`task_type in ("comment","post")` 时校验 `draftText`，命中即 `return 400 + {"blocked": True}`。

### 2.4 风控 tab 可见性（前端 + 后端默认值）
- `app/media/assets/app.js:60` 与 `system/media/backend/server_modules/auto_enqueue_hotspots.py:53` 的 `political` 规则 `label` 均由"过滤政治敏感内容"改为 **"禁止政策/时政/领导人相关内容"**。
- `app/media/index.html:1847` 风控 tab `political` 类型提示文案改为：**"命中政策/时政/领导人相关内容即排除（全媒体发布前统一拦截，使用系统内置词库）"**。

---

## 3. 验证结果

| 项 | 结果 |
|---|---|
| 桩测试（6 组样本 + 单字"政治"边界） | ✅ 全过：`正常商业评论` 不拦截；`政策/时政/领导人/军事/反腐` + 单字"政治" 全部 `blocked=True`（`MEDIA POLICY GATE TEST OK`） |
| 新文案含稳定前缀"禁止生成或发布" | ✅ 路由 400 判定不破 |
| 7 文件 `py_compile` | ✅ 全过（core / discovery / glm_hotspot_publish / routes_accounts_articles / tasks_newsnow / reddit_growth / auto_enqueue_hotspots） |
| `node --check app.js` | ✅ 通过 |
| 前后端 `political` label 一致性 | ✅ 一致 |

> 桩测试用"模拟 server exec 环境"方式：`server_modules/*.py` 无 import 头、靠 `server.py` 的 `exec(code, globals())` 继承全局命名空间，故测试需构造含 `os/re/flask/copy/...` 的命名空间再 `exec(src, ns)`。验证后临时脚本已清理。

---

## 4. 生效须知 & 遗留

- **未重启**：media 后端改动需**重启 `server.py`** 才生效（与 finacal 同理）。重启后全媒体发布链路即带政策/时政硬拦截。
- 风控 tab 的 `political` 规则默认 `enabled: true`，在配置中心-风控 tab 可见、可开关；词库为系统内置（`detect_political_terms` 内），不随规则增删变化，规则只是"是否启用内置政治/时政词库拦截"的开关。
- 若后续要扩展/收紧词表，只改 `core.py` 的 `POLICY_TOPIC_KEYWORDS` / `POLICY_TOPIC_PATTERNS` 即可，前端与配置中心无需动。
- 配套：此前 `bai_llm_load_failed` 注入 bug 已修，Reddit 评论草稿等 AI 生成链路在 media 重启后可正常工作（需 Reddit client_credentials 凭证）。
