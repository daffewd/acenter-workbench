# media · reddit_growth 真正"做起来"——落地说明

> 日期：2026-09-08
> 配套：本次优化把 reddit_growth 从"死功能"变成"可用功能"。原 5 张表全 0 行不是代码缺口，
> 而是 Reddit 接口封锁导致无数据可取。本文说明根因、改动与启用方式。

## 1. 为什么之前是"死"的

- reddit_growth 后端（779 行 / 7 路由）、前端（94 处引用）、绑定路径（`POST /api/accounts` 支持 reddit）**全部已实现**。
- 真实阻塞：
  1. `accounts` 表 0 行 —— 工作台从未绑定 Reddit 账号（前端"绑定"入口通畅，只是没做过）。
  2. **Reddit 自 2023 起关闭匿名 JSON 接口**：实测 `about.json` 用泛化 UA / 描述性 UA / 完整浏览器 UA 均 403；`old.reddit.com` 返回 0 字节。无无需凭证的取数路径。

## 2. 解决路径

走 **OAuth client_credentials grant**（reddit 官方支持的应用级令牌，只需应用凭证，无需用户授权跳转）：
1. 在 https://www.reddit.com/prefs/apps 创建一个 **script** 类型 app → 拿到 `client id` / `client secret`。
2. 服务端用这两样换 `app-only token`，带 `Authorization: bearer` 调 `oauth.reddit.com/user/{u}/about` 取 karma。

## 3. 改动文件清单

| 文件 | 改动 |
|---|---|
| `system/media/backend/server_modules/reddit_growth.py`（779→1114 行） | 凭证读取、token 换取（进程内缓存+续期）、OAuth 优先抓取、字段兜底、4 个新路由、state 透传 `credentials` |
| `app/media/index.html` | reddit 面板加"API 凭证配置"表单 + 手动录入 karma 入口 |
| `app/media/assets/app.js` | 对应 ref / 方法（`toggleRedditCreds` `saveRedditCreds` `testRedditCreds` `clearRedditCreds` `saveManualKarma`） |
| `app/media/assets/smart_interval.js` | （上一轮）智能轮询垫片，已挂上 |

### 新增 API

- `GET /api/reddit-growth/credentials` —— 读状态（secret 不回明文，只回掩码）
- `PUT /api/reddit-growth/credentials` —— 保存 `{client_id, client_secret}`；`{clear:true}` 清除
- `POST /api/reddit-growth/credentials/test` —— 用当前凭证实拉一次指定用户名验证
- `POST /api/reddit-growth/profile/manual` —— 无凭证时手动录入 karma 兜底

### 两种使用方式（无需凭证也能用）

- **带凭证（自动同步）**：配置上面 2 个路由，karma 每日随面板加载自动刷新。
- **无凭证（手动兜底）**：面板点"手动录入"填 Total/Comment Karma，看板与风险评分立即有数据。

## 4. 启用步骤（三选一）

**方式 A：环境变量（推荐，不入库）**
在 media 服务启动环境设：
```
REDDIT_CLIENT_ID=你的client_id
REDDIT_CLIENT_SECRET=你的client_secret
REDDIT_USER_AGENT=python:workbench-media-reddit-growth:v1.0 (by /u/你的名)
```

**方式 B：面板配置**
1. 绑定 Reddit 账号（账号管理 → 海外平台 → Reddit）
2. reddit 面板点"配置" → 填 client id / secret → "保存并同步"
3. 点"测试连接"确认返回 karma

**方式 C：手动兜底**
不配凭证，点"手动录入"填 karma 即可让功能运转。

最后**重启 media 后端**（:58005 / 实际由后端 server.py 跑）使代码生效。

## 5. 验证结果

- OAuth 链路桩测试 18 项全过（凭证读取 / token 换取 / 缓存 / 失效续期 / 限速 / 字段兜底）。
- profile 异常桩测试 7 项全过（403/429/网络异常/null 字段/正常/空 data/无用户名）。
- 真实 `import server` 冒烟：11 条 reddit 路由全部注册；凭证 CRUD、secret 掩码、错误分支 400/200 全部正确；模块 exec 无异常。

## 6. 已知环境债（顺带暴露，非本次范围）

media `server.py` 从 `system/finacal/backend/llm_client.py` 注入 LLM 客户端时报
`cannot import name 'install_into_globals'`，导致 `bai_llm_load_failed`——**所有 AI 生成
（Reddit 评论草稿、预测 AI 解读）会 500**。建议单独修 `llm_client.py` 的接口或 `server.py` 的注入方式。
